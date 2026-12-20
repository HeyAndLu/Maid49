"""从 1080p 客户区画面读取咖啡工坊。所有操作均交给带前台检查和 F9 急停的上下文。"""

from dataclasses import dataclass
import re
import time

import cv2
import numpy as np

import vision
from devtools import receipts


# 沿用国服 1080p 原价签的两个余额区域及双读置信门限。扣款核对也必须读到完整的 /300。
_WALLET=((1629,37,1723,84),(1630,44,1722,79))
_TOPICS={"daily":"coffee","peak":"peak","fast":"fast"}


def _funds(words):
    """只返回同一帧两个裁剪框都可信、相同且不超过 300 的完整行程值，其他返回空。"""
    if len(words)!=2 or words[0][0]!=words[1][0] or any(not .71<=q<=1 for _,q in words):
        return None
    total=re.fullmatch(r"(0|[1-9][0-9]{0,2})/300",words[0][0])
    return int(total[1]) if total and int(total[1])<=300 else None


# 与导航、现场识别和任务回执共用的页面名称。锁定原因直接取自本机的峰值页。
# 简中 1080p 实机依次切换七关核对。只用于说明和整趟额度上限，开局必须重读原关本次价签。
OBSERVED_PRICES=(4,4,6,6,15,15,20)
DAILY_LEVELS=len(OBSERVED_PRICES)
MAX_BUDGET=sum(OBSERVED_PRICES)
ADVANCE="自动推关"
DAILY = "日常营业"
PEAK = "峰值营业"
PEAK_LOCKED = "峰值营业 · 需要通关经典模式"
REWARD = "营业奖励待领取"


def _check_plan(mode, level, resume):
    """校验营业模式、从 1 开始的关卡和接手开关。合法时无返回值，冲突时拒绝执行。"""
    if mode not in ("daily", "peak", "fast") or type(resume) is not bool:
        raise ValueError("咖啡营业模式或接手开关不正确")
    if level is not None and (type(level) is not int or not 1 <= level <= 7
                              or mode != "daily" or resume):
        raise ValueError("仅新开日常营业可指定第 1 至 7 关")
    if mode == "fast" and resume:
        raise ValueError("五杯速刷须从第一杯开始计数，不能接手")


def level_index(levels, mode, level=None):
    """按已开放各关星数、模式和可选关号返回列表下标。全部有星且未指定时返回空。"""
    _check_plan(mode, level, False)
    if mode == "peak":
        raise ValueError("峰值营业没有日常选关列表")
    # 锁定之后的关卡不属于列表。模糊星数不能按尚未通关处理。
    if not levels or len(levels) > 7 or any(type(n) is not int or not 0 <= n <= 3 for n in levels):
        raise RuntimeError("没有读清已开放关卡和星数，未开局")
    if mode == "fast":
        level = 7
    if level is not None:
        if level > len(levels):
            raise RuntimeError(f"第 {level} 关未解锁，未开局")
        return level - 1
    return next((i for i, stars in enumerate(levels) if stars == 0), None)


def _valid(frame):
    """检查传入值是否为 1080p 三通道标准截图，返回布尔值。禁止在缩放错位时发出输入。"""
    return isinstance(frame, np.ndarray) and frame.shape == (1080, 1920, 3) and frame.dtype == np.uint8


def _read(frame, boxes):
    """按绝对像素矩形列表裁下单行文字，返回与矩形一一对应的文字与分数，漏读时返回空元组。"""
    images = [frame[t:b, l:r] for l, t, r, b in boxes]
    words, _ = vision.reader().text_recognizer(images)
    if words is None or len(words) != len(boxes):
        return ()
    return tuple((s.strip(), float(q)) for s, q in words)


def _quote(frame, peak):
    """从同一张截图的两枚行程票中读取价格与余额。peak 选择右侧峰值栏，否则查日常标题栏。"""
    if not _valid(frame):
        return None
    # 同帧右上角 46 像素行程票缩成 30 像素，在对应标题栏内寻找唯一一张小票。
    # 票的图案在脱敏实拍上相关系数约 .86。第二个相似图形会使价签归属不明。
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    icon = cv2.resize(gray[39:85, 1582:1628], (30, 30), interpolation=cv2.INTER_AREA)
    if icon.std() < 25:
        return None
    l, t, r, b = (1710, 286, 1830, 344) if peak else (724, 232, 1234, 285)
    scores = cv2.matchTemplate(gray[t:b, l:r], icon, cv2.TM_CCOEFF_NORMED)
    _, score, _, (dx, dy) = cv2.minMaxLoc(scores)
    if score < .76:
        return None
    scores[max(dy - 12, 0):dy + 13, max(dx - 12, 0):dx + 13] = 0
    if scores.max() >= .72:
        return None
    # 票心右侧统计完整字形宽度。首关一位数，实机第七关 20 的笔画占第 3 至 26 列。
    # 先判断位数再裁切，不能因为左半段像 2 就把 20 当作 2 点。尾部还有高亮时整次不采信。
    x, y = l + dx + 15, t + dy + 15
    strokes = (gray[y - 13:y + 14, x + 14:x + 60] > 155).sum(axis=0)
    seen = np.flatnonzero(strokes >= 2)
    if not len(seen) or seen[0] > 7 or seen[-1] - seen[0] < 3 or strokes.max() < 7:
        return None
    if seen[-1]<=15:
        # 单字实测约 .499，沿用两套原有小框与最低分。位数冲突不得回退。
        digits,confidence=1,.45
        price = ((x+14, y-18, x+34, y+17), (x+16, y-14, x+33, y+17)) if peak else (
            (x+16, y-18, x+33, y+19), (x+15, y-18, x+36, y+19))
    elif 20<=seen[-1]<=29 and seen[-1]-seen[0]>=17:
        # 双字 15、20 实机复核。第五关窄框高 30 时截断字缘，保留 33 像素后两框得分均约 .66。
        # 必须左右均有独立的高笔画，杜绝光标或图标边缘补位。
        if strokes[:14].max()<7 or strokes[15:30].max()<7:
            return None
        digits,confidence=2,.60
        price=((x+14,y-18,x+48,y+19),(x+15,y-16,x+47,y+17))
    else:
        return None
    words=_read(frame,(*_WALLET,*price))
    total=_funds(words[:2])
    if total is None or len(words)!=4 or any(not confidence<=q<=1 for _,q in words[2:]):
        return None
    cost=words[2][0]
    if cost!=words[3][0] or len(cost)!=digits or not re.fullmatch(r"[1-9][0-9]?",cost):
        return None
    return int(cost),total


def daily_quote(frame):
    """读取日常标题旁的标价，返回（行程点数，余额）或空。读取本身不授予开局权限。"""
    return _quote(frame, False)


def peak_quote(frame):
    """读取峰值右侧标价，返回（行程点数，余额）或空。锁定页面的报价也仅供查看。"""
    return _quote(frame, True)


# 首次教学的整句和第二张的正文关键词来自自采教学画面与调用方。标题与正文必须分属两个区域。
GUIDES = {DAILY: "通过左侧的订单需求，正确添加配料，制作出令顾客满意的咖啡。", "特殊小游戏": "特殊步骤"}
# 峰值右栏的三行玩法说明会出现购买、兑换。逐行看位置与文意，不要求淡入中的三行同时读全。
_DESCRIPTION = (
    ("在传声管咖啡厅，购买部分饮品（基本为当季新品）可获得积", 412),
    ("分，用于兑换传声管咖啡厅的特色茶具。但在某些时间段，会", 442),
    ("特许购买所有饮品都能获得积分，因此许多顾客会特意挑这个", 470),
)
# 国服「首关」「满行程」「峰值锁定」标题中心分别为 (160,66)、(180,124)、(422,124)。
# 对照四种宽度，标题留 61 像素半宽可剔除左侧标点，页签留 58 像素可把遮挡时的残字识别为缺项。
_TABS = ((99,43,221,89), (122,104,238,144), (364,104,480,144))
_DIALOG = ("是否", "重置", "取消", "确认", "补充", "消耗", "结算", "领取", "放弃", "暂停", "退出", "失败")


def _tab(frame, peak):
    """检查日常、峰值页签的一亮一暗关系。peak 指定期待高亮的一端，返回是否吻合。"""
    if not _valid(frame):
        return False
    # 选中页签白底约占 88%，未选中页签黑底。对调后沿用相同限制，弹窗暗罩不算选中。
    daily = np.mean(frame[100:144, 100:251, 1] > 181)
    busy = np.mean(frame[99:145, 332:511, 1] > 181)
    return bool(busy > .72 and daily < .12 if peak else daily > .72 and busy < .12)


def _row(i):
    """将从零开始的行号换成点击中心纵坐标，七行之间相隔 320/3 像素。"""
    return round(248 + 320 * i / 3)


def _border(frame, i):
    """按行号读取卡片上、下两条白边。两侧各有至少一条连续亮线才算高亮。"""
    y = _row(i)
    return all((frame[y+a:y+b, 260:345, 1] > 222).mean(axis=1).max() > .82
               for a, b in ((-49, -42), (44, 52)))


def highlighted(frame, levels):
    """从已开放的行中寻找唯一高亮下标。无高亮、重复、错页或高亮落在锁定行均返回空。"""
    if not levels or not _tab(frame, False):
        return None
    marked = [i for i in range(7) if _border(frame, i)]
    return marked[0] if len(marked) == 1 and marked[0] < len(levels) else None


def inspect_levels(frame):
    """读取连续解锁的日常关卡星数。锁定行须有暗底和白锁，星数或顺序不明时返回空元组。"""
    if not _tab(frame, False):
        return ()
    opened = []
    locked = False
    for i in range(7):
        y = _row(i)
        # 避开标题和右侧勋章，锁定灰底实测约 105，开放米色约 215。
        light = frame[y-16:y+31, 300:335, 1]
        if (light > 165).mean() < .90:
            lock = frame[y-16:y+17, 410:437, 1]
            if (not 70 <= np.median(light) <= 140
                    or not .30 <= (lock > 175).mean() <= .79 or _border(frame, i)):
                return ()
            locked = True
            continue
        if locked:
            return ()
        # 三枚图案的浅色轮廓约 152，未得星时没有大片深色。排除纯白遮挡和空图案。
        earned = []
        for x in (98, 133, 168):
            icon = frame[y+10:y+35, x-12:x+12, 1]
            if (icon < 110).mean() > .18 and (icon > 150).mean() > .12:
                earned.append(True)
            elif (icon < 110).mean() < .06 and .11 < (icon < 173).mean() < .78:
                earned.append(False)
            else:
                return ()
        opened.append(sum(earned))
    return tuple(opened)


def menu_label(frame):
    """同时读原图标题、两个页签和开始文字，返回日常开始按钮。仅用于识别，绝不自行点击。"""
    if not _tab(frame, False):
        return None
    # 本机两张报价图的开始按钮中心均为 (1666, 933)，两侧各保留 66 像素以包含四个字。
    words = _read(frame, (*_TABS, (1600, 908, 1732, 958)))
    if (tuple(w for w, _ in words) == ("咖啡工坊", DAILY, PEAK, "开始制作")
            and all(q >= .65 for _, q in words)):
        return vision.Label("开始制作", 1666, 933, words[-1][1])
    return None


def peak_page(page, frame):
    """组合峰值页签、标题、历史营收和奖励四处位置证据，返回是否为峰值列表。"""
    if not (_tab(frame, True) and page.only(("咖啡工坊",), (75, 26, 252, 103))
            and page.only((DAILY,), (105, 94, 261, 157)) and page.only((PEAK,), (1275, 206, 1493, 287))
            and page.only(("历史最高营收额",), (1253, 343, 1475, 405))
            and page.only(("营业奖励",), (1249, 520, 1430, 590))):
        return False
    # 国服峰值已开放时，白色选中页签的整页识别约 .63，三处固定裁切均约 .79。仅补读该行，
    # 仍要求标题和两页签文字完整且唯一，不降低开始按钮、行程价签或消费确认的阈值。
    tab=[t for t in page.labels if t.text==PEAK and 330<=t.x<=520 and 94<=t.y<=154]
    if len(tab)!=1:
        return False
    if page.only((PEAK,), (330,94,520,154)):
        return True
    words=_read(frame,_TABS)
    return tuple(t for t,_ in words)==("咖啡工坊",DAILY,PEAK) and all(q>=.65 for _,q in words)


def daily_tab(page, frame):
    """从峰值营业列表返回日常营业。只返回当前帧双重核对到的页签，不点击也不进入制作。"""
    if not _valid(frame):
        return None
    clean = menu_page(page, frame).safe()
    if not peak_state(clean, frame):
        return None
    button = clean.only((DAILY,), (105,94,261,157))
    words = _read(frame, _TABS)
    if (button and tuple(t for t,_ in words) == ("咖啡工坊", DAILY, PEAK)
            and all(confidence >= .65 for _,confidence in words)):
        return button
    return None


def _peak_start(frame, label):
    """在峰值按钮中心再读一次文字；整页识别结果与实际局部像素必须同时成立。"""
    if not label or not _tab(frame, True):
        return False
    # 国服峰值已开放时实机中心约为 (1645, 940)，从实际文字重心截取整行。
    x, y = label.x, label.y
    words = _read(frame, ((x-49, y-22, x+52, y+22),))
    return bool(words and words[0][0] == label.text and words[0][1] >= .65)


def peak_state(page, frame):
    """读取已清理说明文字的峰值列表，只有明确锁定或明确可开始才返回状态名称。"""
    if not peak_page(page, frame) or page.safe().has(*_DIALOG, "确定"):
        return None
    locked = page.only(("需要通关经典模式",), (1500, 898, 1780, 986))
    start = page.only(("开始制作", "开始营业"), (1530, 897, 1770, 982))
    # 锁定栏为暗红色，和可点击的按钮完全不同。不要根据「未识别锁定」推断已开放。
    strip = frame[926:955, 1490:1544].astype(np.int16)
    red = np.mean(strip[:, :, 2] - strip[:, :, 1] > 28)
    if locked and not start and red > .70:
        return PEAK_LOCKED
    if not locked and red < .08 and not page.has("需要通关", "未解锁") and _peak_start(frame, start):
        return PEAK
    return None


def _guide(page, frame):
    """从首次教学画面核对标题、独立正文、底部按钮两种裁剪，返回标题和按钮或空。"""
    if not _valid(frame) or page.safe().has(*_DIALOG, "价格", "行程"):
        return None
    titles = [t for t in page.labels if t.text in GUIDES and 532 <= t.x <= 735 and 147 <= t.y <= 209]
    if len(titles) != 1:
        return None
    title = titles[0]
    if not any(GUIDES[title.text] in t.text and 626 < t.x < 1293 and 705 < t.y < 889
               and t.confidence >= .65 for t in page.labels):
        return None
    # 只恢复漏识别的底部教学按钮，别处已有「确定」或多个同名候选时不得改写。
    buttons = [t for t in page.labels if t.text == "确定"]
    if len(buttons) > 1 or any(abs(t.x-960) > 15 or abs(t.y-1011) > 12 for t in buttons):
        return None
    words = _read(frame, ((924, 992, 995, 1036), (928, 994, 994, 1033)))
    if not words or not all(w == "确定" and q >= .65 for w, q in words):
        return None
    # 首屏整页的标题分数只有 .602，局部读到 .659 才能作为导航的标题。
    if title.confidence < .65:
        check = _read(frame, ((541, 152, 702, 201),))
        if not check or check[0][0] != title.text or not check[0][1] >= .65:
            return None
        title = vision.Label(title.text, title.x, title.y, check[0][1])
    return title, vision.Label("确定", 960, 1011, min(q for _, q in words))


def introduction(page, frame):
    """传入首次教学页及同帧截图，返回经局部复核的唯一确认按钮，失败时返回空。"""
    result = _guide(page, frame)
    return result[1] if result else None


def peak_description(label):
    """判断一个标签是否属于峰值页右栏的长说明。短操作按钮、中央弹窗从不匹配。"""
    # 1080p 实拍排版中心 x=1568，行距约 29。只接受原句或至少 14 字的原句片段，容许换行裁剪。
    text=re.sub(r"[^\u4e00-\u9fff]","",label.text)
    if len(text)<14 or not 1410<=label.x<=1735:
        return False
    return any(abs(label.y-y)<=11 and text in re.sub(r"[^\u4e00-\u9fff]","",line)
               for line,y in _DESCRIPTION)


def menu_page(page, frame):
    """对导航传入的整页识别作窄范围修正。其他页面、额外提示、重复文字均原样保留。"""
    if page.has("购买", "兑换") and peak_page(page, frame):
        # 动画中部分行仍在出现。只丢弃属于右侧解释的那一行，其他消费关键词仍交给安全检查。
        return vision.Page(tuple(t for t in page.labels if not peak_description(t)))
    if any(t.text in GUIDES and 147 <= t.y <= 209 for t in page.labels):
        found = _guide(page, frame)
        if found:
            title, button = found
            keep = tuple(t for t in page.labels if t.text != "确定"
                         and not (t.text == title.text and (t.x, t.y) == (title.x, title.y)))
            return vision.Page((*keep, title, button))
    return page


def describe(frame,observed=None):
    """只读标准截图，允许复用同一帧的整页文字，返回可确认的咖啡页面名称或空。"""
    if not _valid(frame):
        return None
    page = menu_page(vision.scan(frame) if observed is None else observed, frame)
    if page.has("竞秘", "桌边服务"):
        return None
    if peak_page(page, frame):
        return peak_state(page, frame)
    if menu_label(frame) and inspect_levels(frame) and not page.has(*_DIALOG, "确定"):
        return DAILY
    # 只有咖啡结果与共享领奖文本同时出现，才把该页交给营业报告。领取动作从未开放。
    if page.has("营业完成", "营业结束", "营业评分", "营业评价"):
        return _finish(page)
    if page.has("暂停营业", "营业暂停") and page.has("结束营业"):
        return "营业暂停"
    if page.has(*_DIALOG, "确定", "重开", "行程不足", "规则说明"):
        return None
    return _stage(page)


@dataclass(frozen=True)
class _Listing:
    """一次列表观察。包含模式、按钮、行程标价与余额、解锁星级和当前高亮下标。"""
    tag: str
    button: vision.Label | None = None
    quote: tuple | None = None
    levels: tuple = ()
    selected: int | None = None

    def agrees(self, other):
        """比较两帧关键读数和按钮小范围漂移，返回能否继续同一项操作。"""
        return bool(other and (self.tag, self.quote, self.levels, self.selected) ==
                    (other.tag, other.quote, other.levels, other.selected)
                    and self.button and self.button.near(other.button))


def _read_frame(ctx, *, transition=False):
    """获取经过尺寸与亮度检查的原帧。只有刚提交过的转场允许短暂黑屏，提交前复核、失焦和急停绝不重试。"""
    # 标准截图的明确定义见 desktop.normalize。最多观察约 2.4 秒，全程不补发点击。
    for attempt in range(33):
        ctx.check()
        try:
            frame=ctx.frame()
            break
        except RuntimeError as exc:
            if not transition or attempt==32 or str(exc)!="截图为空或过暗，未执行操作":
                raise
            ctx.wait(.075)
    if not _valid(frame):
        raise RuntimeError("咖啡工坊未读到标准画面，未继续操作")
    return frame


def _counter(frame):
    """读制作台页签和右下角按钮。三处互证后返回页对象，不在制作中时交还正常识别。"""
    from devtools import coffee_targets
    guided=coffee_targets.heat_page(frame)
    if guided:
        return guided
    # 牛奶打发和布粉使用同一条竖槽。左下的真实步骤名与上方倒计时共同确认。
    if (frame[310:756:4,1271:1286:3,:].max(axis=2)<65).mean()>.64:
        result=vision.words_at(frame,(38,856,160,902),(910,26,1009,78),(42,862,154,897),(44,860,141,897))
        if (len(result)==4 and any(result[k][0] in ("牛奶打发","牛奶打") and result[k][1]>.57 for k in (0,2,3))
                and re.fullmatch(r"[0-9][:：][0-5][0-9]",result[1][0])):
            return vision.Page((vision.Label("牛奶打发",97,878),))
    # 根据国服首单固定货架核对页签和订单阶段；弹窗遮挡时不采用本快速路径。
    # 下一步的右侧文字可能被鼠标盖住。豆子与配料步骤先分出两个标题，再核对计时器。
    boxes=((1438,144,1594,187),(1437,372,1496,412),(1645,971,1721,1007),(914,27,1007,77))
    data=vision.words_at(frame,*boxes)
    if not data:
        return None
    if data[0][0] not in ("咖啡豆","基础配料选择"):
        crop=(1438,145,1518,187)
        data=[*vision.words_at(frame,crop),*data[1:]]
        boxes=(crop,*boxes[1:])
    if (len(data)!=4 or [v for v,q in data[:2]] not in (["咖啡豆","杯型"],["基础配料选择","糖浆"])
            or min(q for v,q in data[:2])<.52 or not re.fullmatch(r"[0-9][:：][0-5][0-9]",data[3][0])):
        return None
    if data[2][0]!="下一步" or data[2][1]<.49:
        if not _next_lit(frame) or not any(word=="下一步" and q>=.49 for word,q in
                 vision.words_at(frame,(1638,965,1728,1013),(1646,973,1720,1005))):
            return None
        data[2]=("下一步",1.0)
    return vision.Page(tuple(vision.Label(v,(a+c)//2,(b+d)//2) for (v,q),(a,b,c,d) in zip(data,boxes)))


def _same_counter(base,fresh):
    """只比较当前制作的货架标题、第二行标题、空格按钮及顶部计时器。变化时回到文字识别。"""
    # 不跨账号、关卡或失焦缓存。中央遮挡、淡出、下一步消失时不能沿用上一帧的步骤。
    if not _next_lit(fresh) or not _next_lit(base):
        return False
    return (vision.same_feature(base,fresh,(1435,144,1607,188),.93)
            and vision.same_feature(base,fresh,(1435,370,1520,414),.91)
            and vision.same_feature(base,fresh,(1583,971,1645,1010),.72)
            and vision.same_feature(base,fresh,(905,29,976,77),.56))


def _workbench(ctx,transition):
    """快速等待下一步。每次换页先找局部标志，正常动画时不反复做整屏文字识别。"""
    # 交单动画实测约两秒，过短会让全屏检测反复挡住下一单。教学和结果页最多等约半秒再走常规读取。
    until=time.monotonic()+(.49 if transition else .15)
    saved=vars(ctx).get("_coffee_panel")
    while True:
        frame=_read_frame(ctx,transition=transition)
        if (saved and saved[0]==ctx.focus_epoch and _same_counter(saved[1],frame)):
            vision.check_timed_panel(frame)
            return saved[2],frame
        if page:=_counter(frame):
            if _stage(page) in ("咖啡豆","配料"):
                ctx._coffee_panel=(ctx.focus_epoch,frame,page)
            else:
                ctx._coffee_panel=None
            return page,frame
        if time.monotonic()>=until:
            return menu_page(vision.scan(frame),frame).safe(),frame
        ctx.wait(.025)

def _read_page(ctx, *, transition=False, ready=None):
    """读取并检查菜单。可选局部条件只用来跳过转场，条件不满足返回空页面，不能据此操作。"""
    frame=_read_frame(ctx,transition=transition)
    if ready is not None and not ready(frame):
        ctx.check()
        return None,frame
    from devtools import coffee_targets
    local=(_counter(frame) if ctx.phase=="coffee_play" else
           coffee_targets.closing_page(frame) if ctx.phase=="coffee_end" else None)
    page=local or menu_page(vision.scan(frame),frame).safe()
    ctx.check()
    return page, frame


class ListingMoving(RuntimeError):
    """营业列表正处于淡入或切换。仅允许补读，不允许补点关卡或开局。"""


def _listing(page, frame, mode):
    """从经过安全检查的整页与图片读取指定模式的当前选择和报价，返回同帧记录。"""
    if page.has(*_DIALOG, "确定", "规则说明", "挑战失败", "点击空白"):
        raise RuntimeError("咖啡工坊有尚未结束的交互，未开局")
    if mode == "peak":
        state = peak_state(page, frame)
        if state == PEAK_LOCKED:
            return _Listing(state)
        if state != PEAK:
            raise ListingMoving("没有核实峰值营业页和开始按钮，未开局")
        start = page.only(("开始制作", "开始营业"), (1530, 897, 1770, 982))
        return _Listing(PEAK, start, peak_quote(frame))

    # 文字、亮框与右侧关名必须指向同一关，禁止在切关动画中拿上一关的报价开下一关。
    button = menu_label(frame)
    levels = inspect_levels(frame)
    selected = highlighted(frame, levels)
    if (button is None or not button.near(page.only(("开始制作",), (1572, 876, 1760, 994)))
            or selected is None or not page.only(("咖啡工坊",), (75, 26, 252, 103))
            or not page.only((DAILY,), (80, 92, 252, 164)) or not page.has(PEAK)):
        raise ListingMoving("未核实日常营业列表和高亮关卡，未开局")
    y = _row(selected)
    labels = [t for t in page.labels if 88 <= t.x <= 330 and y-36 <= t.y <= y+2
              and len(t.text) >= 3 and t.confidence >= .65]
    if len(labels) != 1 or not page.only((labels[0].text,), (542, 213, 1085, 293)):
        raise ListingMoving("列表与详情中的关名不同，未开局")
    return _Listing(DAILY, button, daily_quote(frame), levels, selected)


def _fresh(ctx, frame, button, shot):
    """临点击再取新帧，检查按钮、标题、报价及弹窗区域。没有输入，返回已复核的截图。"""
    ctx.check()
    fresh = vision.unchanged(ctx, frame, button)
    ctx.check()
    # 角色和饮品会动，价签、关名及所选行才是开局依据。遮挡只核对弹窗特征，
    # 不再要求中间整块插画在两帧间保持相同。遇到长边时补读中央文字排除背景框。
    try:
        vision.check_timed_panel(fresh)
    except vision.ResourcePrompt:
        center=vision.sections(fresh,((560,305,1412,808),)).safe()
        if center.blocking_notice() or center.has(*_DIALOG,"确定","重新登录","支付","购买","使用道具"):
            raise
    header=(1240,205,1515,282) if shot.tag==PEAK else (547,217,903,291)
    if not vision.same_feature(frame,fresh,header,.46):
        raise ListingMoving("营业标题仍在变化，未点击")
    if shot.tag == DAILY:
        if (not menu_label(fresh) or inspect_levels(fresh) != shot.levels
                or highlighted(fresh, shot.levels) != shot.selected or daily_quote(fresh) != shot.quote):
            raise RuntimeError("日常营业关卡或报价变化，未点击")
    elif not _peak_start(fresh, button) or peak_quote(fresh) != shot.quote:
        raise RuntimeError("峰值营业页面或报价变化，未点击")
    ctx.check()
    return fresh


def _current(ctx,mode):
    """读取一份完整营业列表，淡入时最多补读三帧。遇到确认、购买或错误窗口立即交回调用方。"""
    for attempt in range(4):
        page,frame=_read_page(ctx,transition=bool(attempt))
        try:
            shot=_listing(page,frame,mode)
            if shot.tag!=PEAK_LOCKED and not shot.quote and attempt<3:
                ctx.wait(.08)
                continue
            return shot,frame
        except ListingMoving:
            if attempt==3:
                raise
            ctx.wait(.08)


def select(ctx,mode,level=None):
    """打开已解锁的指定关，或首个未得星关卡。只选关，返回此关的实际报价与星数；无目标返回空。"""
    shot,frame=_current(ctx,mode)
    if mode=="peak":
        return shot
    target=level_index(shot.levels,mode,level)
    if target is None:
        return None
    if shot.selected==target:
        return shot
    # 左侧目标行独立于右侧的开始按钮。仍是原来一组关卡才切换，点击一次后只等目标高亮。
    mark=vision.Label("营业关卡",230,_row(target))
    ctx.phase="coffee_select"
    _fresh(ctx,frame,mark,shot)
    # 选关只授权这一次左侧行切换。输入层只读列表标题、星数与原高亮，开局价格由下一步单独核对。
    ctx._coffee_row=(shot.levels,shot.selected,target)
    try:
        ctx.click(mark.x,mark.y)
    finally:
        ctx._coffee_row=None
    def chosen(frame):
        """先看七行中唯一的目标高亮，右侧标题、星级与报价仍须在同帧完整核实。"""
        return highlighted(frame,shot.levels)==target

    deadline=time.monotonic()+8
    poll=0
    while time.monotonic()<deadline:
        ctx.wait(.08)
        # 第一帧和每三个样本中的一帧保留完整弹窗检查，其余缺少目标高亮时只补读原位置。
        page,frame=_read_page(ctx,transition=True,ready=chosen if poll%3 else None)
        poll+=1
        if page is None:
            continue
        if page.has(*_DIALOG,"确定"):
            raise RuntimeError("切换营业关卡遇到弹窗，未开局")
        if highlighted(frame,shot.levels)!=target:
            continue
        try:
            current=_listing(page,frame,mode)
        except ListingMoving:
            # 实机切换常先移动左栏边框，右侧关卡标题稍晚。等待两处指向同一项。
            continue
        if current.levels!=shot.levels:
            raise RuntimeError("关卡开放状态已变，未开局")
        if current.selected==target and current.quote:
            return current
    raise RuntimeError("所选营业关卡或价格未显示，未重复点击")


def _start(ctx, mode, level, cost, *, selected=None):
    """读取指定模式和关卡，按单次授权 cost 最多开局一次。连推可传入刚选中的列表，仍须核实实际单价。"""
    shot=selected if selected is not None else select(ctx,mode,level)
    if shot is None:
        return "日常营业 · 已开放关卡均有星，未重玩，未开局"
    if shot.tag==PEAK_LOCKED:
        return PEAK_LOCKED+" · 未开局"
    target=shot.selected
    if mode!="peak" and (target is None or level_index(shot.levels,mode,level)!=target):
        raise RuntimeError("选中关卡与本次营业不符，未开局")
    if mode=="daily" and selected is not None and shot.levels[target]!=0:
        # 自动推关仍只开零星关。今日计划允许复打，但必须来自独立的本号本日计划，
        # 下方签发和落点提交还会各核对一次模式、关号、实价和剩余行程。
        from devtools import daily_coffee
        if not daily_coffee.active(ctx):
            raise RuntimeError("推关目标已得星，未重复开局")
    # 操作授权与金额是两件事。余额、单次票价或关卡任何一项不确定都没有开始权限。
    if not shot.quote or shot.quote[0] != cost or shot.quote[1] < cost:
        raise RuntimeError("行程报价未读清、与本次确认金额不同或余额不足，未开局")
    ctx.wait(.055)
    current,frame=_current(ctx,mode)
    if not shot.agrees(current):
        raise RuntimeError("营业模式、关卡、价格或余额变化，未开局")
    ctx.phase = "coffee_start"
    _fresh(ctx, frame, current.button, current)
    if type(ctx.coffee_cost) is not int or ctx.coffee_cost != cost:
        raise RuntimeError("本次确认金额已改变，未开局")
    # 先用掉单次授权，再核对账号和标价。实际输入在按下前写账本并读回，结果不明时禁止重发。
    ctx.coffee_cost = None
    ctx.coffee_ticket=receipts.begin(ctx,_TOPICS[mode],shot.quote[1],amount=cost,
                                      level=None if target is None else target+1)
    # 连推和自动选关依据零星关卡，人工指定允许重玩。保留本次完整星数，落点复读仍须完全相同。
    ctx._coffee_listing=current
    try:
        ctx.check()
        ctx.click(current.button.x,current.button.y)
    finally:
        ctx._coffee_listing=None
    # 速刷与单局、今日计划共用同一条新开局路径。只记本次落点核实过的第七关三星，
    # 其他关号与模式当场清除这个条件，不能由上局获得提前结束的权限。
    # 本轮开局许可与结算收据分离。只有成功发出开局操作的原执行器可以自动领取。
    ctx._coffee_opened=(ctx.coffee_ticket,ctx.game)
    ctx._coffee_delivered=None
    ctx._fast_perfect=(mode=="fast" and target==6 and current.levels[target]==3)
    ctx._coffee_chain=0
    ctx._coffee_score=None
    ctx.log(f"已点击一次开始，票价 {cost} 点行程，开局前余额 {shot.quote[1]}/300")
    return None


def _finish(page):
    """只读取营业结果，返回停留提示。奖励、失败、重置和补充页面都没有可执行操作。"""
    if page.has("营业完成") and page.has("经营评分","获得道具"):
        if page.has("领取奖励"):
            return REWARD
        return "营业完成"
    if page.has("失败", "重置", "重新开始", "重新挑战", "竞秘", "桌边服务"):
        raise RuntimeError("遇到失败、重置或其他活动，未再次操作")
    if page.has("领取奖励", "领取全部", "领取行程", "立即领取"):
        if not page.has("营业完成","营业结束","营业评分","营业评价"):
            raise RuntimeError("未确认咖啡营业结算标题，未操作领取按钮")
        return REWARD
    if page.has("营业完成", "营业结束") and page.has("营业评分", "营收额", "营业评价"):
        return "营业完成"
    return None


def _stage(page):
    """根据独立标题和按钮识别订单步骤，返回中文阶段或空。不能靠单个「下一步」判定。"""
    if page.has(*_DIALOG, "确定", "重开", "行程不足", "规则说明"):
        raise RuntimeError("制作中遇到确认、退出或资源提示，未继续")
    # 本项目的 1080p 操作约定中，制作选项位于右半屏，下一步在右下角。
    # 国服营业台在右侧直接使用“咖啡豆”“杯型”作标题，左下角给出当前步骤。
    beans = page.only(("选择咖啡豆", "添加咖啡豆","咖啡豆"), (1260, 55, 1880, 236))
    mix = page.only(("选择配料", "添加配料", "选择调料","配料","基础配料选择"), (1260, 55, 1880, 236))
    # 计时操作必须同时有专用标题和空格提示，不能凭红色或金色图案向其他程序发空格。
    if page.only(("精确火候",),(1300,298,1468,780)) and not (beans or mix):
        return "加热"
    if (page.only(("布粉",),(36,855,131,907))
            and page.only(("火候控制",),(1630,981,1820,1050)) and not (beans or mix)):
        return "加热"
    if page.only(("牛奶打发",),(32,850,170,910)) and not (beans or mix):
        return "奶泡"
    hot = page.only(("加热", "咖啡加热", "控制火候", "加热咖啡"), (544, 40, 1816, 410))
    milk = page.only(("制作奶泡", "打奶泡", "拉花", "咖啡拉花"), (544, 40, 1816, 410))
    if sum(bool(t) for t in (beans, mix, hot, milk)) != 1:
        return None
    if (hot or milk) and page.only(("空格", "空格键", "按住空格", "按下空格", "Space", "SPACE"),
                                  (525, 712, 1845, 1054)):
        return "加热" if hot else "奶泡"
    if bool(beans) != bool(mix) and page.only(("下一步",), (1525, 944, 1720, 1022)):
        return "咖啡豆" if beans else "配料"
    return None


def _band(mask, low, high):
    """传入纵向逐行布尔值及允许的像素厚度区间，返回唯一连续段的起止，不确定则报错。"""
    changes = np.flatnonzero(np.diff(np.r_[False, mask, False]))
    if len(changes) != 2 or not low <= changes[1] - changes[0] <= high:
        raise RuntimeError("目标条缺失或不唯一，停止操作")
    return int(changes[0]), int(changes[1])


def _temperature(frame):
    """读取火候仪表的亮横线及红色刻度纵坐标，返回相对目标高度和当前高度。"""
    if not _valid(frame):
        raise RuntimeError("火候画面无效")
    from devtools import coffee_targets
    return coffee_targets.heat_level(frame)


def _heat(ctx, frame):
    """按实机第三步的进度条控制火候，最多 4 秒或 220 帧。动作出错时由持键上下文松开。"""
    target, _ = _temperature(frame)
    ctx.log(f"火候控制 · 目标 {target}")
    ctx.check()
    deadline = time.monotonic() + 4
    with ctx.hold("space"):
        for _ in range(220):
            ctx.check()
            if time.monotonic() > deadline:
                break
            picture=ctx.frame()
            vision.check_timed_panel(picture)
            # 火焰盖住刻度后，继续使用同一轮的首帧目标，只追踪从底部向上填充的进度。
            band=picture[287:788,1268:1289].astype(np.int16)
            marked=np.flatnonzero((band.max(axis=2)>92).sum(axis=1)>=14)
            if not len(marked) or marked[-1]<456:
                ctx.wait(.012)
                continue
            blank=np.flatnonzero((band.max(axis=2)<80).sum(axis=1)>=12)
            now=287+int(blank[-1]) if len(blank) else 287
            if now-target<=26:
                return
            ctx.wait(.012)
    raise RuntimeError("未在时限内读到合适火候，已停止加热")


def _pointer(frame):
    """读取奶泡金条和右指三角形。返回相对纵坐标、允许的中心偏差与箭头尖位置。"""
    if not _valid(frame):
        raise RuntimeError("奶泡画面无效")
    # 只在无中央遮挡的实时时刻读取指针，不能从弹窗后方读取金条。
    vision.check_timed_panel(frame)
    # 金条在 x=1280 左右，白箭头在其左边。长度和轮廓约束排除文字、圆点与多条仪表。
    # 国服 1080p 实读，亮金滑块 BGR 约 138/207/239，深金外沿约 91/135/166。
    # 只从右半条取中心区，左侧指针掠过时不会切断目标。
    b,g,r=cv2.split(frame[273:795,1279:1293].astype(np.int16))
    gold=((r>200)&(g>163)&(r-g>12)&(g-b>43)).sum(axis=1)>=9
    t,btm=_band(gold,22,88)
    # 指针尖端穿过槽的黑色左边缘。窄竖条能排除动画背景及左侧同色装饰。
    light=(frame[283:786,1259:1268,1]>222).sum(axis=1)
    points=np.flatnonzero(light>=6)+10
    if not len(points) or points[-1]-points[0]>30:
        raise RuntimeError("奶泡指针尚未稳定，未按键")
    return (t+btm)//2,max(6,(btm-t)//2-3),int(np.median(points))


def _foam_ring(frame):
    """按 1080p 奶壶徽记的外环读取亮弧占比，若黑底已消失则返回 None。"""
    # 实机圆心约 (1384,798)，半径 49 到 55。排除中间金色图标和半透明外缘。
    if np.mean(frame[760:837,1348:1420,:].max(axis=2)<75)<.43:
        return None
    a=np.arange(72)*np.pi/36
    r=np.arange(50,55)[:,None]
    zone=frame[np.rint(798-r*np.cos(a)).astype(int),np.rint(1384+r*np.sin(a)).astype(int)]
    return int(np.count_nonzero((zone[:,:,1]>191).sum(axis=0)>=3)*100/72)


def _foam(ctx, frame):
    """打发只在指针进入亮区时点按。环增量与仍在打发的步骤文字同时成立，才允许下一次。"""
    from devtools import screen_guard
    # 一次通常推进半圈。允许多轮追踪，按键至多四次，未发出的瞄准不占用按键次数。
    until=time.monotonic()+14
    missed=0
    last_press=0.0
    previous=None
    pressed=0
    while time.monotonic()<until:
        ctx.check()
        frame=ctx.frame()
        ring=_foam_ring(frame)
        if ring is None or ring>=94:
            if pressed and (ring is not None or _stage(_counter(frame) or vision.scan(frame))!="奶泡"):
                return
            ctx.wait(.035)
            continue
        if previous is not None:
            # 读到进度增加后直接追下一轮指针。若动画后仍未变化，复读同一进度和步骤再瞄准。
            if ring<previous+12 and time.monotonic()-last_press<1.1:
                ctx.wait(.035)
                continue
            detected=_counter(frame) or vision.scan(frame)
            if _stage(detected)!="奶泡":
                if _stage(detected) is not None or _finish(detected):
                    return
                ctx.wait(.035)
                continue
            if ring<previous+12:
                another=_foam_ring(ctx.frame())
                if another is None or abs(another-ring)>3:
                    continue
                ctx.log(f"牛奶打发仍为 {ring}% · 再对准一次")
            else:
                ctx.log(f"牛奶打发进度 {ring}% · 继续对准金色区域")
            previous=None
            continue
        try:
            target,allowance,tip=_pointer(frame)
        except RuntimeError as exc:
            if not any(t in str(exc) for t in ("指针尚未稳定","目标条缺失")):
                raise
            ctx.wait(.025)
            continue
        if abs(tip-target)>max(6,allowance//2):
            ctx.wait(.012)
            continue
        if pressed>=4:
            break
        ctx._brewing=("奶泡",frame)
        try:
            ctx.key("space",.045)
        except screen_guard.BrewMoving:
            # 看护在按下之前否决的旧窗口不计作一次操作，绑定下一张图继续瞄准。
            missed+=1
            if missed==1:
                ctx.log("奶泡指针已移动 · 等下一次经过")
            ctx.wait(.012)
            continue
        last_press=time.monotonic()
        pressed+=1
        previous=ring
        ctx.log(f"牛奶打发 · 第 {pressed} 次命中窗口，按前进度 {ring}%")
        ctx.wait(.24)
    raise RuntimeError("牛奶打发进度未确认，已松键")


def _match(frame, sample, row=None):
    """在当前帧的货架内比较订单图案。row 限制豆子和杯型行，成功返回格子中心。"""
    # 同一订单进入首位会短暂上浮。先定位材料中心，再按格子比较，避免把圆框误当成糖浆。
    tiles=[cv2.resize(sample,None,fx=s,fy=s) for s in (1.26,1.30,1.34,1.38)]
    results=[]
    for x in (1507,1652,1797):
        for y in ((row,) if row else (264,490,716)):
            area=frame[y-77:y+72,x-61:x+61]
            score=max(cv2.minMaxLoc(cv2.matchTemplate(area,tile,cv2.TM_CCOEFF_NORMED))[1] for tile in tiles)
            results.append((score,x,y))
    results.sort(reverse=True)
    score,x,y=results[0]
    # 三种糖浆共用细颈玻璃瓶。外轮廓相同，以瓶中央液体的饱和色区分香草、榛果和焦糖。
    if row is None and y==490 and score>.75:
        def syrup(tile):
            """返回中央饱和液体占比最高的色类。颜色过少或相近时返回 None。"""
            h,s,v=cv2.split(cv2.cvtColor(tile,cv2.COLOR_BGR2HSV))
            ok=(s>123)&(v>110)
            groups=[int(np.sum(ok&m)) for m in ((h>=88)&(h<=124),(h>=17)&(h<38),(h<=13)|(h>=172))]
            a,b=sorted(groups)[-2:]
            return groups.index(b) if b>=20 and b>2*a else None
        group=syrup(sample[14:,19:37])
        if group is not None:
            col=(1507,1652,1797)[group]
            if (syrup(frame[467:522,col-10:col+11])==group
                    and any(s>.72 and sx==col and sy==490 for s,sx,sy in results)):
                return col,490
    if score<.67 or score-results[1][0]<.08:
        raise RuntimeError(f"材料匹配未分清，最高 {score:.2f}、其次 {results[1][0]:.2f}")
    return x,y


def _recipe(ctx, frame, stage):
    """按首个订单的横向槽位查当前步骤的材料和勾选。返回目标格及已勾选集合，不操作输入。"""
    wanted=[]
    # 左侧订单每个槽间隔约 101 像素，豆子必选，杯型和其余配料按真实订单识别。
    for slot in range(4):
        ctx.check()
        x=200+slot*101
        image=frame[237:295,x-28:x+28]
        if image.std()<16 or slot>=2 and np.count_nonzero(image.max(axis=2)>112)<34:
            break
        if stage=="咖啡豆" and slot>1:
            break
        if stage!="咖啡豆" and slot<2:
            continue
        try:
            # 同一张订单内复用已核过的材料，仅限订单图案和目标格未变。换步骤、失焦或换单重新识别。
            cache=vars(ctx).get("_coffee_parts")
            entry=cache.get(slot) if cache is not None else None
            hit=None
            if entry and entry[0]==ctx.focus_epoch and entry[1]==stage and cv2.absdiff(entry[2],image).mean()<3.5:
                sx,sy=entry[3]
                if cv2.absdiff(entry[4],frame[sy+58:sy+85,sx-51:sx+51]).mean()<7:
                    hit=entry[3]
            if hit is None:
                hit=_match(frame,image,264 if stage=="咖啡豆" and slot==0 else 490 if stage=="咖啡豆" else None)
                if cache is not None:
                    sx,sy=hit
                    cache[slot]=(ctx.focus_epoch,stage,image.copy(),hit,frame[sy+58:sy+85,sx-51:sx+51].copy())
        except RuntimeError as exc:
            raise RuntimeError(f"第 {slot+1} 格未确认 · {exc}") from exc
        if hit in wanted:
            raise RuntimeError("材料槽重复，未提交订单")
        wanted.append(hit)
    if not wanted and stage=="咖啡豆":
        raise RuntimeError("没有读到订单所需的咖啡材料，未点击")
    selected=set()
    # 每个卡片右上角是独立圆形勾选区，未选中为黑色。仅允许已确认订单中的选中项。
    for x in (1507,1652,1797):
        for y in ((264,490) if stage=="咖啡豆" else (264,490,716)):
            patch=frame[y-49:y-31,x+33:x+51]
            if np.count_nonzero(patch[:,:,1]>145)>=25:
                if (x,y) in wanted:
                    selected.add((x,y))
                elif not any(yy==y for xx,yy in wanted):
                    raise RuntimeError("材料架有其他已选材料，未代为修改")
    return tuple(wanted),frozenset(selected)


def _next_lit(frame):
    """核对制作台下一步按钮的两侧描边和空格提示，避开鼠标悬停时遮挡的文字。"""
    # 下一步右侧菱形和左侧空格键框不在落点；两处均有米白描边才提交。
    left=frame[975:1007,1583:1643,1]
    right=frame[963:1012,1762:1819,1]
    return bool((left>160).sum()>=22 and (right>160).sum()>=22)


def _click_order(ctx,page,frame,stage,order,missing):
    """点材料前复读订单和勾选。齐全后点击右侧空白处翻页，避免遮住下一步。"""
    current=ctx.frame()
    if not _same_counter(frame,current):
        next_page=_counter(current)
        if not next_page or _stage(next_page)!=stage:
            raise RuntimeError("步骤正在切换，未输入")
    vision.check_timed_panel(current)
    if _recipe(ctx,current,stage)!=order:
        raise RuntimeError("订单或勾选状态已经变化，未点击")
    if missing is None and not (_next_lit(frame) and _next_lit(current)):
        raise RuntimeError("没有核实下一步按钮已经可用")
    ctx._coffee_choice=(current,stage,order,missing,ctx.focus_epoch)
    try:
        if missing is None:
            ctx.click(1752,989)
        else:
            ctx.click(*missing)
    finally:
        ctx._coffee_choice=None
    return missing if missing is not None else (1752,989)


def check_choice(ctx,base,fresh,point):
    """按下瞬间核对原始货架、订单与勾选。只点击一项待选材料，或全部选中后的下一步。"""
    source,stage,order,missing,epoch=ctx._coffee_choice
    wanted,marked=order
    if (base is not source or epoch!=ctx.focus_epoch or ctx.focus_pending.is_set() or point!=(missing if missing is not None else (1752,989))
            or missing is not None and (missing not in wanted or missing in marked)
            or missing is None and set(wanted)!=marked):
        return False
    vision.check_timed_panel(fresh)
    if not _same_counter(base,fresh):
        page=_counter(fresh)
        if not page or _stage(page)!=stage:
            return False
    # 落点前不再重复匹配整排货架，只核对本张订单的图样和选中标记。
    if not vision.same_feature(base,fresh,(160,238,537,300),.80):
        return False
    for x,y in wanted:
        patch=fresh[y-49:y-31,x+33:x+51]
        if bool(np.count_nonzero(patch[:,:,1]>145)>=25)!=((x,y) in marked):
            return False
    return True


def _exit_button(page, confirm):
    """从五杯后的暂停页或结束营业专用对话框中取唯一目标，严禁复用通用确认按钮。"""
    if page.has("行程", "消耗", "购买", "补充", "支付", "放弃奖励", "领取", "重置", "重新"):
        raise RuntimeError("结束营业出现额外费用或其他提示，未继续")
    if (not confirm and any(t.text=="暂停中" and t.confidence>.54 and 99<t.x<288 and 56<t.y<156 for t in page.labels)
            and page.only(("继续制作",),(117,855,281,941)) and not page.has("是否","确认","取消")):
        return page.only(("退出经营",),(120,947,280,1022))
    if confirm:
        # 暂停中的日常营业和离开工坊共用标题，正文与三个落点必须互相区分。
        if (page.only(("结束经营",),(884,388,1039,452))
                and page.only(("是否结束当前的日常营业关卡？","是否结束当前的日常营业关卡?"),(786,489,1131,563))
                and page.only(("取消",),(736,596,843,686)) and not page.has("继续制作","咖啡工坊")):
            buttons=[t for t in page.labels if t.text=="确认" and t.confidence>.53 and 1105<t.x<1159 and 622<t.y<660]
            return buttons[0] if len(buttons)==1 else None
    return None


def _after_five(ctx, frame):
    """第五份订单提交且第六杯已出现后才暂停，一次结束、一次确认，然后只看结算。"""
    # 门钮只依赖制作台与已完成的五次交单，不需要猜测正在移入的第六张菜单。
    from devtools import coffee_targets
    check,fresh=_read_page(ctx)
    if (_stage(check)!="咖啡豆" or coffee_targets.revenue(fresh)!=coffee_targets.revenue(frame)
            or not coffee_targets.streak(ctx,check,fresh)):
        raise RuntimeError("五杯后营业台或营收变化，未结束")
    ctx.phase = "coffee_end"
    ctx.check()
    ctx.key("esc", .06)
    # 三段依次等暂停、确认、结算。每段至多 12 帧，任何一步延迟都不重发上一动作。
    for step in range(3):
        ctx.check()
        deadline = time.monotonic() + 8
        for _ in range(12):
            ctx.check()
            if time.monotonic() > deadline:
                raise RuntimeError("等待结束营业超时，未补点")
            ctx.wait(.075)
            page, frame = _read_page(ctx,transition=True)
            if result := _finish(page):
                if result==REWARD:
                    from devtools import coffee_targets
                    return coffee_targets.claim(ctx,page,frame)
                continue
            if step == 2:
                continue
            button = _exit_button(page, step == 1)
            if button is None:
                continue
            check, _ = _read_page(ctx)
            if not button.near(_exit_button(check, step == 1)):
                # 两次看见的按钮不一致，只等动画完成后再核对，当前步骤还没有发送输入。
                ctx.wait(.05)
                continue
            ctx.check()
            ctx.click(button.x, button.y)
            break
        else:
            raise RuntimeError("未看到下一步结束营业画面，未重复操作")


def _play(ctx, mode, resume):
    """从制作中或刚点开始的画面继续一局。每个材料及每阶段提交仅发一次，超时或未知状态即停。"""
    from devtools import screen_guard,feedback
    ctx._coffee_panel=None
    ctx._coffee_parts={}
    stage,wanted=None,()
    sent = set()
    advanced = False
    # 只在「配料」提交成功后计入一杯，停在同页的多帧永远不会增加次数。
    cups = 0
    # 实时上限用秒计算。快机器读满十四帧可能不到一秒，不能让动画未结束就触发失败。
    progress=time.monotonic()
    deadline=progress+360
    guides=set()
    while time.monotonic()<deadline:
        ctx.check()
        if time.monotonic()-progress>(55 if stage is None else 15):
            break
        page, frame = _workbench(ctx,advanced or not resume and stage is None)
        if page.has("营业失败"):
            from devtools import coffee_targets
            if coffee_targets.failed(page):
                if coffee_targets.settle_failure(ctx,frame):
                    coffee_targets.exit_failure(ctx)
                    return "营业未达标，行程未扣，不再重开"
                raise RuntimeError("营业未达标，已停止。请核对结算余额，不自动重开")
        if result := _finish(page):
            from devtools import coffee_targets
            if result==REWARD:
                return coffee_targets.claim(ctx,page,frame)
            if page.has("营业完成") and vars(ctx).get("coffee_ticket"):
                # 标题早于按钮出现。完整报价未出现前只等待，不把动画当成已领取。
                ctx.wait(.09)
                continue
            return result + " · 未领取"
        # 开局票据尚在时通用教学会主动回避。仅处理咖啡自身已知的两种说明，标题相同不补点。
        if page.has("确定") and (note:=_guide(page,frame)):
            title,ok=note
            if title.text not in guides:
                ctx.phase="coffee_intro"
                ctx.click(ok.x,ok.y)
                guides.add(title.text)
                ctx.log("咖啡教学 · 已关闭"+title.text)
                ctx.phase="coffee_play"
                progress=time.monotonic()
            ctx.wait(.08)
            continue
        current = _stage(page)
        if current is None:
            if resume and stage is None or page.has("开始制作", "开始营业") and stage is not None:
                raise RuntimeError("接手需要在制作中，未重新开始")
            ctx.wait(.075)
            continue
        if current != stage:
            if stage and not advanced:
                raise RuntimeError("材料未核实完毕却已跳到下一阶段，未继续")
            if mode == "fast" and current == "配料" and stage != "咖啡豆":
                raise RuntimeError("五杯速刷没有从咖啡豆开始，停止计数")
            if mode=="fast" and current=="咖啡豆" and vars(ctx).get("_fast_perfect"):
                # 只拿每一杯完成并换到下张订单后的营收计数。进入下一杯前重新读取第一单位置。
                from devtools import coffee_targets
                coffee_targets.note_cup(ctx,frame,cups)
                page,frame=_read_page(ctx)
                if _stage(page)!=current:
                    raise RuntimeError("交单后画面已变化，未开始下一杯")
                if cups>=5 and coffee_targets.streak(ctx,page,frame):
                    return _after_five(ctx,frame)
                if cups==5:
                    ctx.log("连续交单尚未核实，继续营业")
            stage, wanted, sent, advanced = current, (), set(), False
            ctx._coffee_parts={}
            # 用户明确启用诊断截图时，才把可识别的标题和按钮交给脱敏模块。
            if stage in ("咖啡豆","配料") and getattr(ctx.preferences,"save_feedback_image",False):
                feedback.observe(ctx,frame,page)
            progress=time.monotonic()
            number=cups+1 if stage in ("咖啡豆","配料") else max(1,cups)
            ctx.log(f"咖啡制作 · 第 {number} 杯 · {stage}")
        if advanced:
            ctx.wait(.055)
            continue
        if stage in ("加热", "奶泡"):
            # 确认文本和计时图形属于同一个步骤，再交给逐帧测量。旧步骤滞留时只观察。
            current_page, latest = _read_page(ctx)
            verified=_stage(current_page)
            if verified is None and time.monotonic()-progress<6:
                ctx.wait(.04)
                continue
            if verified!=stage:
                raise RuntimeError("计时步骤已经改变，未按键")
            # 只为本次刚核实标题及空格提示的计时步骤提供快速核对。任何异常都立即撤销。
            # 识别完整步骤后，只在当前帧上寻找竖槽。无有效槽时不按空格。
            latest=ctx.frame()
            ctx._brewing=(stage,latest)
            try:
                if stage == "加热":
                    _heat(ctx, latest)
                else:
                    _foam(ctx, latest)
            except screen_guard.BrewMoving:
                # 只会在空格还没有按下时到达这里。重新识别火候刻度，不重放加热动作。
                ctx.wait(.025)
                continue
            finally:
                ctx._brewing=None
            progress,advanced=time.monotonic(),True
            continue
        try:
            order=_recipe(ctx,frame,stage)
        except RuntimeError:
            # 订单切换有滑动过程，未发键时只补看同一小块，时限仍由外层检查。
            if not sent and time.monotonic()-progress<3.5:
                ctx.wait(.045)
                continue
            raise
        items, checked = order
        if wanted and wanted != items:
            raise RuntimeError("步骤未变但订单图案发生变化，未继续")
        wanted = items
        missing = next((xy for xy in wanted if xy not in checked), None)
        # 订单已勾满且按钮仍灰时只等待，继续使用上方的次数和时限约束。
        if missing in sent and missing is not None or missing is None and not _next_lit(frame):
            ctx.wait(.055)
            continue
        try:
            button = _click_order(ctx, page, frame, stage, order, missing)
        except screen_guard.OrderChanged:
            # 保护层已在实际按下前否决。仅限当前订单窗口，向后等新画面，保留已发出的材料集合。
            ctx._coffee_panel=None
            if time.monotonic()-progress>4:
                raise
            ctx.wait(.035)
            continue
        except RuntimeError as exc:
            # 悬停和步骤切换可能使按钮稍晚亮起，仅未提交任何输入时重新读屏。
            if str(exc) in ("没有核实下一步按钮已经可用","步骤正在切换，未输入","订单或勾选状态已经变化，未点击") and time.monotonic()-progress<4:
                ctx.wait(.09)
                continue
            raise
        sent.add(button)
        advanced = missing is None
        if advanced and stage == "配料":
            cups += 1
        progress=time.monotonic()
        ctx.wait(.018 if not advanced else .045)
    raise RuntimeError("咖啡营业画面没有及时更新，未重复输入")


def run(ctx, mode, *, level=None, resume=False):
    """运行一局或接手现有订单。由 ctx 提供授权金额及安全输入，返回不含账号信息的状态。"""
    _check_plan(mode, level, resume)
    cost = getattr(ctx, "coffee_cost", None)
    if resume:
        if cost is not None:
            raise ValueError("接手只能继续制作，不能携带开局行程")
    else:
        if not receipts.valid_price(cost):
            raise ValueError("需单独确认本局准确的行程点数，未开始制作")
        result = _start(ctx, mode, level, cost)
        if result:
            return result
    ctx.check()
    ctx.phase = "coffee_play"
    result=_play(ctx, mode, resume)
    # 完成真实领取才从左侧退出。未付、失败及只接手的玩家保留原界面。
    delivered=vars(ctx).get("_coffee_delivered")
    if not resume and mode!="peak" and delivered and vars(ctx).get("coffee_ticket") is None:
        from devtools import coffee_series
        if not coffee_series._back_to_list(ctx,delivered.level):
            raise RuntimeError("营业奖励已核账，尚未确认返回关卡列表")
    if vars(ctx).get("coffee_ticket") is not None and "待核对" not in result:
        return result+" · 开局行程待核对，已锁定同账号行程消费"
    return result


def self_check():
    """用匿名内存画布模拟七张解锁卡和一张错页，返回选关、亮框和未知标价保护是否正常。"""
    frame = np.zeros((1080, 1920, 3), np.uint8)
    # 先取没有票和亮框的空图，避免识别器误把未知价格当作免费。
    if inspect_levels(frame) or daily_quote(frame) is not None or peak_quote(frame) is not None:
        return False
    frame[100:144, 100:251] = 255
    for i in range(7):
        # 前两关均通过，其余未得星。第三关为唯一白边，七关都已解锁。
        y = round(248 + 106.67 * i)
        frame[y-40:y+42, 80:356] = 207
        for x in (98, 133, 168):
            frame[y+10:y+23, x-12:x+12] = 61 if i < 2 else 152
    frame[415:418, 239:364] = 239
    frame[508:511, 239:364] = 239
    levels = inspect_levels(frame)
    return bool(levels == (3, 3, 0, 0, 0, 0, 0) and highlighted(frame, levels) == 2
                and level_index(levels, "daily") == 2 and level_index(levels, "fast") == 6)
