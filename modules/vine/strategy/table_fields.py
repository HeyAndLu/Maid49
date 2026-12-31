"""从国服 1920×1080 牌桌样本标定按钮与记分栏。只读文字和位置，不产生输入。"""
import re
import unicodedata
from modules.control.vision import position, vision
from modules.vine.geometry import inside


def _window(x, y, dx, dy):
    """把实测文字中心及允许的水平、垂直漂移转换为识别框，点击仍须取当前帧唯一文字。"""
    return x-dx, y-dy, x+dx, y+dy


# 开发样本「红藤倍速」「普通双发悬停」「弃牌末五」中，左右按钮离牌盘中轴各 268 像素，
# 次数与标题同框，文字中心纵坐标在 692～694。留出半个字高的偏移，避开上方牌型预览。
_AXIS = 960
_PLAY_Y = 693
PLAY = _window(_AXIS+268, _PLAY_Y, 63, 23)
DROP = _window(_AXIS-268, _PLAY_Y, 63, 23)
# 与牌桌首读和接手核对共用双位张数搜索区，避免复核把边缘完整读数裁掉。
SIZE = (911,983,1011,1028)
# 「普通桌边二」「普通七店」「普通桌边三」八张不同商店的按钮中心都在 (1206,968)。
NEXT_ROUND = _window(1206, 968, 76, 25)
# 「秘弈普通入口」挑战和项目独立包厢读数器的开始按钮不共用范围，避免点到下方通关进度。
CHALLENGE = _window(1682, 948, 92, 20)
START = _window(1668, 990, 107, 24)

# 三张不同回合的实机分数居中于头像下方，冒号和后续数字被单独分割时，数字居中于标题右侧。
# 完整文字和单独分数同时出现时要求一致。两边分列，不从左右栏之间或回合行取数。
_SCORE_X = {"我方": 1574, "对方": 1802}
_DIGITS = re.compile(r"[0-9]{1,8}|[0-9]{1,3}(?:,[0-9]{3}){1,2}")
_SIZE = re.compile(r"([0-9]{1,2})/([0-9]{1,2})")


class ConflictingTable(RuntimeError):
    """计数、分栏或回合互相冲突。仅未产生输入的观察阶段可丢弃此帧，绝不能拿它选牌。"""


class ChangingTable(RuntimeError):
    """读数仍在变化，调用方仅在未发送动作时可以重新取帧。"""


class Settling(ChangingTable):
    """可见本回合已结束，等待计分横幅。该状态本身不是读数异常。"""


def clean(label):
    """将文字识别结果统一为半角，剔除字符间空白，不修改原始标签。"""
    return "".join(unicodedata.normalize("NFKC", label.text).split())


def check_size(page, observed):
    """核对中轴下方的已发张数和容量，允许旧版只显示手牌图像。拒绝矛盾、低分或非法的计数。"""
    found=set()
    for label in page.labels:
        # 计数区域中心约为 (960,1006)。兼容 12/12 的两位宽度和识别框中心偏差。
        if not inside(label,SIZE):
            continue
        word=clean(label)
        if "/" not in word:
            continue
        parsed=_SIZE.fullmatch(word)
        if parsed is None or not vision.PAGE_SCORE<label.confidence<=1:
            raise ChangingTable("等待手牌计数完整显示")
        found.add(tuple(map(int,parsed.groups())))
    if found:
        count,capacity=next(iter(found))
        if len(found)!=1 or not 5<=count==observed<=capacity<=12:
            raise ChangingTable("手牌容量与实际牌列不一致，未动牌")


def scores(page):
    """从我方与对方同一帧的标签分组，返回我方累计分和本回合目标，禁止沿用历史分数。"""
    seen={name:set() for name in _SCORE_X}
    def same_row(a,b):
        # 两份文字都须有实测框。同行以文字主体交叠为据，整体平移不影响判定。
        if not a.bounds or not b.bounds:
            return False
        _,top,_,bottom=a.bounds
        _,other,_,end=b.bounds
        return 2*(min(bottom,end)-max(top,other))>=min(bottom-top,end-other)>0

    def column(label,name):
        x=_SCORE_X[name]
        return inside(label,(x-5,139,x+90,175))

    def linked(title,value):
        if title.x>=value.x or not same_row(title,value):
            return False
        # 原中心距 146 会随千位分隔和框宽改变。用实测字高容纳冒号及留白，不能跨过另一列。
        l,t,r,b=title.bounds
        gap=value.bounds[0]-r
        if not -(b-t)//2<=gap<=2*(b-t) and value.x-title.x>146:
            return False
        return not any(title.x<other.x<value.x and same_row(other,value)
                       and clean(other).rstrip(":") in ("我方","对方","我方得分","对方得分")
                       for other in page.labels)

    # 无前缀时，两栏必须同排、互不覆盖且能够用同一横向位移归位。单独数字没有定栏资格。
    isolated=sorted((t for t in page.labels if re.fullmatch(r"[0-9,]+",clean(t))
                     and any(column(t,name) for name in _SCORE_X)),key=lambda t:t.x)
    paired=False
    if len(isolated)==2:
        left,right=isolated
        # 每栏的数字中心原区为头像中线 -5 至 +90。两个可行的整排位移区间须有交集。
        shifts=[t.x-x for t,x in zip(isolated,_SCORE_X.values())]
        paired=(same_row(left,right) and left.bounds[2]<=right.bounds[0]
                and max(-position.RADIUS,max(shifts)-90)<=min(position.RADIUS,min(shifts)+5))
    for field in page.labels:
        word=clean(field)
        full=re.fullmatch(r"(我方|对方)(?:得分)?:?([0-9,]+)",word)
        if full:
            name, amount=full.groups()
            x=_SCORE_X[name]
            if not inside(field,(x-90,139,x+90,175)):
                raise ChangingTable("计分标题与所属栏不一致")
        elif re.fullmatch(r"[0-9,]+",word):
            anchors=[k for k,x in _SCORE_X.items() if column(field,k) and any(
                clean(t).rstrip(":") in (k,k+"得分") and vision.PAGE_SCORE<t.confidence<=1
                and inside(t,(x-90,139,x+5,175)) and linked(t,field)
                for t in page.labels)]
            if len(anchors)>1:
                raise ChangingTable("分数栏归属不唯一")
            if paired and (field is left or field is right):
                name="我方" if field is left else "对方"
                if anchors and anchors[0]!=name:
                    raise ConflictingTable("分数字段与所属栏不一致")
            elif anchors:
                name=anchors[0]
            else:
                continue
            amount=word
        else:
            continue
        if not vision.PAGE_SCORE<field.confidence<=1:
            raise ChangingTable("等待分数文字清晰")
        if not _DIGITS.fullmatch(amount):
            raise ChangingTable("牌局分数格式不完整")
        seen[name].add(int(amount.replace(",","")))
    if any(len(values)>1 for values in seen.values()):
        raise ConflictingTable("分数栏的两种读法不一致")
    if not all(seen.values()):
        raise ChangingTable("等待我方及对方分数同屏")
    return next(iter(seen["我方"])),next(iter(seen["对方"]))
