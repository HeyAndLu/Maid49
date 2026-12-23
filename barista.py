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
# 本局已确认失败和余额未变，正常退出游戏结算页。供单局结果和界面共同识别。
UNMET = "营业未达标，行程未扣，不再重开"
# 结算动画中常先看见“重新挑战”或领取按钮。此标记只允许等新帧，不能用来授权领取或退出。
SETTLING = "营业结算正在显示"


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


def _menu_titles(words):
    """同一帧固定的工坊标题与两个页签均须存在。允许一字误差，不为开局、数值或退出提供证据。"""
    return len(words)==3 and all(vision.page_word(word,q,(name,))
                                  for (word,q),name in zip(words,("咖啡工坊",DAILY,PEAK)))


def menu_label(frame):
    """同时读原图标题、两个页签和开始文字，返回日常开始按钮。仅用于识别，绝不自行点击。"""
    if not _tab(frame, False):
        return None
    # 本机两张报价图的开始按钮中心均为 (1666, 933)，两侧各保留 66 像素以包含四个字。
    words = _read(frame, (*_TABS, (1600, 908, 1732, 958)))
    if len(words)==4 and _menu_titles(words[:3]) and words[-1][0]=="开始制作" and words[-1][1]>=.65:
        return vision.Label("开始制作", 1666, 933, words[-1][1])
    return None


def peak_tab(page,frame,*,from_daily=False):
    """只核实顶栏的峰值页签。位置沿用实测中心 (422,124)，切换时还需日常列表和开始按钮。"""
    tabs=[t for t in page.labels if 330<=t.x<=520 and 94<=t.y<=154
          and (t.text in (PEAK,DAILY) or vision.tab_word(t,(PEAK,DAILY)))]
    if len(tabs)!=1:
        return None
    tab=tabs[0]
    if tab.text!=PEAK and vision.tab_word(tab,(PEAK,DAILY))!=PEAK:
        return None
    if from_daily and (abs(tab.x-422)>=16 or abs(tab.y-124)>=14
                       or any(t is not tab and t.text==PEAK for t in page.labels)):
        return None
    if tab.confidence<=vision.PAGE_SCORE and not _menu_titles(_read(frame,_TABS)):
        return None
    return vision.Label(PEAK,tab.x,tab.y,tab.confidence)


def peak_page(page, frame):
    """组合峰值页签、标题、历史营收和奖励四处位置证据，返回是否为峰值列表。"""
    if not (_tab(frame, True) and page.only(("咖啡工坊",), (75, 26, 252, 103))
            and page.only((DAILY,), (105, 94, 261, 157)) and page.only((PEAK,), (1275, 206, 1493, 287))
            and page.only(("历史最高营收额",), (1253, 343, 1475, 405))
            and page.only(("营业奖励",), (1249, 520, 1430, 590))):
        return False
    # 国服峰值已开放时，白色选中页签的整页识别约 .63，三处固定裁切均约 .79。仅补读该行，
    # 仍要求标题和两页签文字完整且唯一，不降低开始按钮、行程价签或消费确认的阈值。
    return bool(peak_tab(page,frame))


def daily_tab(page, frame):
    """从峰值营业列表返回日常营业。只返回当前帧双重核对到的页签，不点击也不进入制作。"""
    if not _valid(frame):
        return None
    clean = menu_page(page, frame).safe()
    if not peak_state(clean, frame):
        return None
    button = clean.only((DAILY,), (105,94,261,157))
    words = _read(frame, _TABS)
    if button and _menu_titles(words):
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


def guide_loading(page):
    """只在教学标题和底部原位确定同框时允许等正文。没有完整说明时不给点击资格。"""
    buttons=[t for t in page.labels if t.text=="确定"]
    return bool(len(buttons)==1 and abs(buttons[0].x-960)<=15 and abs(buttons[0].y-1011)<=12
                and page.safe().only(tuple(GUIDES),(532,147,735,209))
                and not page.has(*_DIALOG,"价格","行程","协议","登录"))


def _guide_title(page):
    """只认实拍教学框的唯一标题。原文低分时仍交给窄框复读，不把正文或按钮改写成标题。"""
    found=[]
    for t in page.labels:
        if 532<=t.x<=735 and 147<=t.y<=209:
            name=t.text if t.text in GUIDES else vision.page_word(t.text,t.confidence,tuple(GUIDES))
            if name:
                found.append(vision.Label(name,t.x,t.y,t.confidence))
    return found[0] if len(found)==1 else None


def _guide(page, frame):
    """从首次教学画面核对标题、独立正文、底部按钮两种裁剪，返回标题和按钮或空。"""
    if not _valid(frame) or page.safe().has(*_DIALOG, "价格", "行程"):
        return None
    title=_guide_title(page)
    if not title:
        return None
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
    # 首屏整页的标题实测仅 .602。低分原文或错字都需另一裁剪，加上独立正文和两处确定原文。
    if not page.exact((title.text,),(532,147,735,209)):
        check = _read(frame, ((541, 152, 702, 201),))
        if not check or vision.page_word(*check[0],tuple(GUIDES))!=title.text:
            return None
        title = vision.Label(title.text,title.x,title.y,check[0][1])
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
    if _guide_title(page):
        found = _guide(page, frame)
        if found:
            title, button = found
            keep = tuple(t for t in page.labels if t.text != "确定"
                         and not ((t.x,t.y)==(title.x,title.y) and (t.text==title.text
                                  or vision.page_word(t.text,t.confidence,tuple(GUIDES))==title.text)))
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
    """按当前阶段读取新画面。普通暗帧最多五次，已知转场沿用原等待上限；急停和权限错误直接传回。"""
    # 标准截图的明确定义见 desktop.normalize。最多观察约 2.4 秒，全程不补发点击。
    limit=33 if transition else 5
    for attempt in range(limit):
        ctx.check()
        try:
            frame=ctx.frame()
            break
        except RuntimeError as exc:
            if attempt+1==limit or not vision.dark_frame(exc):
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
        if (len(result)==4 and any((result[k][0] in ("牛奶打发","牛奶打") and result[k][1]>.57)
                                   or vision.page_word(*result[k],("牛奶打发",)) for k in (0,2,3))
                and re.fullmatch(r"[0-9][:：][0-5][0-9]",result[1][0])):
            return vision.Page((vision.Label("牛奶打发",97,878),))
    # 根据国服首单固定货架核对页签和订单阶段；弹窗遮挡时不采用本快速路径。
    # 下一步的右侧文字可能被鼠标盖住。豆子与配料步骤先分出两个标题，再核对计时器。
    boxes=((1438,144,1594,187),(1437,372,1496,412),(1645,971,1721,1007),(914,27,1007,77))
    data=vision.words_at(frame,*boxes)
    if not data:
        return None
    if vision.page_word(*data[0],("基础配料选择",)) and data[1][0]=="糖浆":
        data[0]=("基础配料选择",data[0][1])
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
        if not vision.clear_frame(frame):
            # 结算与暂停确认都可能盖在计时器上。先分离弹层，不能复用下方货架或把它当成一帧黑屏。
            ctx._coffee_panel=None
            page=vision.recognized(frame).safe()
            if _paused(page) or page.has("营业失败","营业完成","营业结束","领取奖励","确定"):
                return page,frame
            raise vision.TimedOverlay("制作台被临时面板遮挡，等待新帧")
        if (saved and saved[0]==ctx.focus_epoch and _same_counter(saved[1],frame)):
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
            or not page.only((DAILY,), (80, 92, 252, 164)) or not peak_tab(page,frame)):
        raise ListingMoving("未核实日常营业列表和高亮关卡，未开局")
    y = _row(selected)
    labels = [t for t in page.labels if 88 <= t.x <= 330 and y-36 <= t.y <= y+2
              and len(t.text) >= 3 and t.confidence >= .65]
    if len(labels) != 1 or not page.exact((labels[0].text,), (542, 213, 1085, 293)):
        raise ListingMoving("列表与详情中的关名不同，未开局")
    return _Listing(DAILY, button, daily_quote(frame), levels, selected)


def _fresh(ctx, frame, button, shot):
    """临点击再取新帧，检查按钮、标题、报价及弹窗区域。没有输入，返回已复核的截图。"""
    epoch=ctx.focus_epoch
    for attempt in range(vision.MAX_RETRIES+1):
        if attempt:
            vision.wait_retry(ctx,attempt)
        if ctx.focus_epoch!=epoch or ctx.focus_pending.is_set():
            raise RuntimeError("营业菜单已切窗，请重新核对关卡")
        try:
            fresh=_fresh_once(ctx,frame,button,shot)
        except (ListingMoving,vision.FrameChanged,vision.TimedOverlay):
            if attempt==vision.MAX_RETRIES:
                raise
            continue
        if ctx.focus_epoch!=epoch or ctx.frame_epoch!=epoch or fresh is not ctx._frame:
            raise RuntimeError("营业菜单复核期间已切窗，未点击")
        return fresh


def _fresh_once(ctx,frame,button,shot):
    """在一张新帧中核对原列表。缺字段可补读，已读到不同档位、星数或报价必须拒绝。"""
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
        levels=inspect_levels(fresh)
        selected=highlighted(fresh,levels) if levels else None
        quote=daily_quote(fresh)
        if (levels and levels!=shot.levels or selected is not None and selected!=shot.selected
                or quote is not None and shot.quote is not None and quote!=shot.quote):
            raise RuntimeError("日常营业关卡或报价变化，未点击")
        if not menu_label(fresh) or not levels or selected is None or quote is None:
            raise ListingMoving("日常营业关名、星数或报价尚未齐全，未点击")
    else:
        quote=peak_quote(fresh)
        if quote is not None and quote!=shot.quote:
            raise RuntimeError("峰值营业报价变化，未点击")
        if not _peak_start(fresh,button) or quote is None:
            raise ListingMoving("峰值营业按钮与报价尚未齐全，未点击")
    if ctx.phase=="coffee_start":
        # 这里还没有消耗一次授权、开票或移动鼠标。用与输入看护一致的同帧列表检查，
        # 让关名、开始按钮漏字在开票前按组补齐，避免开票后才因整页缺字中断。
        page=menu_page(vision.recognized(fresh),fresh).safe()
        complete=_listing(page,fresh,"peak" if shot.tag==PEAK else "daily")
        if complete.tag==PEAK_LOCKED:
            raise RuntimeError("峰值营业已锁定，未开局")
        if not complete.quote or not complete.button:
            raise ListingMoving("营业列表与实价尚未全部显示，未开局")
        if not shot.agrees(complete):
            raise RuntimeError("营业模式、关名或报价有变化，未开局")
    ctx.check()
    return fresh


def _current(ctx,mode):
    """静止列表在开票之前渐进补读。实价、开局按钮和关名始终按原条件核实。"""
    for attempt in range(vision.MAX_RETRIES+1):
        if attempt:
            vision.wait_retry(ctx,attempt)
        try:
            page,frame=_read_page(ctx,transition=True)
            shot=_listing(page,frame,mode)
            if shot.tag!=PEAK_LOCKED and not shot.quote:
                raise ListingMoving("关卡列表仍缺少本关报价，未开局")
            return shot,frame
        except (ListingMoving,vision.TimedOverlay):
            if attempt==vision.MAX_RETRIES:
                raise


def _listing_route(ctx,mode,read):
    """开票前的只读和切行操作。只有重新进入工坊才可重新选择，调用方的开票、开局绝不放入回调。"""
    from devtools import activities,menu_recovery
    returning=False
    def visit():
        nonlocal returning
        if returning:
            activities.prepare(ctx,"peak" if mode=="peak" else "coffee")
        try:
            return read(returning)
        except (ListingMoving,vision.FrameChanged,vision.TimedOverlay) as exc:
            returning=True
            raise menu_recovery.Unreadable(str(exc)) from exc
    return menu_recovery.route(ctx,visit)


def select(ctx,mode,level=None):
    """只选择本次指定关或首个零星关。没有开票时，原地补读失败才允许按相同参数重新进入。"""
    return _listing_route(ctx,mode,lambda returning:_select(ctx,mode,level))


def _select(ctx,mode,level):
    """打开已解锁的指定关，或首个未得星关卡。只选关，返回此关的实际报价与星数；无目标返回空。"""
    from devtools import screen_guard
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
    before=ctx.delivered
    for attempt in range(vision.MAX_RETRIES+1):
        if attempt:
            vision.wait_retry(ctx,attempt)
            again,frame=_current(ctx,mode)
            if not shot.agrees(again):
                raise RuntimeError("重新选关时原高亮、报价或星级已变，未开局")
            _fresh(ctx,frame,mark,again)
        ctx._coffee_row=(shot.levels,shot.selected,target)
        try:
            ctx.click(mark.x,mark.y)
            break
        except (screen_guard.NavChanged,screen_guard.FrameUnclear,vision.TimedOverlay) as exc:
            ctx.check()
            if ctx.delivered!=before:
                raise
            if attempt==vision.MAX_RETRIES:
                raise ListingMoving("选关临按时列表一直在变化，尚未开局") from exc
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
    raise ListingMoving("所选营业关卡或价格未显示，未重复点击")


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
    def verify(returning):
        if returning:
            # 自动推关也固定刚才的同一关，不能在退层后跳去另一个零星关。
            again=_select(ctx,mode,target+1 if mode=="daily" else None)
            if not shot.agrees(again):
                raise RuntimeError("重新进入工坊后原关或单价变化，未开局")
        current,frame=_current(ctx,mode)
        if not shot.agrees(current):
            raise RuntimeError("营业模式、关卡、价格或余额变化，未开局")
        ctx.phase = "coffee_start"
        _fresh(ctx, frame, current.button, current)
        return current
    current=_listing_route(ctx,mode,verify)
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
    ctx._coffee_failed_closed=None
    ctx._fast_perfect=(mode=="fast" and target==6 and current.levels[target]==3)
    ctx._coffee_chain=0
    ctx._coffee_score=None
    ctx.log(f"已点击一次开始，票价 {cost} 点行程，开局前余额 {shot.quote[1]}/300")
    return None


def _finish(page):
    """只读取营业结果，返回停留提示。奖励、失败、重置和补充页面都没有可执行操作。"""
    if page.has("竞秘","桌边服务","重置","重新开始"):
        raise RuntimeError("遇到重置或其他活动，未再次操作")
    if page.has("营业失败"):
        # 失败页必须由 failed 按完整布局核实。标题先于其它元素出现时不能借用成功页。
        return SETTLING
    if page.has("营业完成") and page.has("经营评分","获得道具"):
        if page.has("领取奖励"):
            return REWARD
        return "营业完成"
    if page.has("失败"):
        raise RuntimeError("遇到失败、重置或其他活动，未再次操作")
    if page.has("重新挑战","跳过并退出") and not page.has("营业完成","营业结束"):
        return SETTLING
    if page.has("领取奖励", "领取全部", "领取行程", "立即领取"):
        if not page.has("营业完成","营业结束","营业评分","营业评价"):
            return SETTLING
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
    from devtools import coffee_targets,screen_guard
    try:
        target, _ = _temperature(frame)
    except (coffee_targets.HeatMoving,vision.TimedOverlay) as exc:
        # 这里还没按空格。只退回制作循环对准新刻度，按下后的异常由托管器先松开。
        raise screen_guard.BrewMoving("火候目标正在显现，未按空格") from exc
    ctx.log(f"火候控制 · 目标 {target}")
    ctx.check()
    deadline = time.monotonic() + 4
    with ctx.hold("space"):
        for _ in range(220):
            ctx.check()
            if time.monotonic() > deadline:
                break
            try:
                picture=ctx.frame()
                vision.check_timed_panel(picture)
            except RuntimeError as exc:
                if not (vision.dark_frame(exc) or isinstance(exc,vision.TimedOverlay)):
                    raise
                # 空格已经按下，画面中断时必须立即离开托管区松开。外层只读后继阶段，不补第二次加热。
                return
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
    # 空格已按过，无论读数是否完整都交还外层等下一步。不能从头再加热或错过结算。
    ctx.log("火候读数未确认，已松开空格，等本局下一步")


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
    from devtools import coffee_targets,screen_guard
    # 一次通常推进半圈。允许多轮追踪，按键至多四次，未发出的瞄准不占用按键次数。
    until=time.monotonic()+14
    missed=0
    last_press=0.0
    next_result=0.
    previous=None
    pressed=0
    while time.monotonic()<until:
        ctx.check()
        frame=next(vision.samples(ctx,attempts=1))
        if frame is None:
            ctx.wait(.035)
            continue
        ring=_foam_ring(frame)
        if ring is None or ring>=94:
            # 环线与标题可能同时掉字。打发尚未按键也可能已到营业时间，最多每 0.4 秒读一次后继页。
            if pressed and ring is not None:
                return
            if time.monotonic()>=next_result:
                next_result=time.monotonic()+.4
                shown=vision.scan(frame).safe()
                if _paused(shown):
                    if pressed:
                        return
                    raise screen_guard.BrewMoving("奶泡阶段出现暂停，重新核对本局")
                result=_finish(shown)
                if (coffee_targets.failed(shown) or result and result!=SETTLING
                        or pressed and not result and _stage(shown) in ("咖啡豆","配料","加热")):
                    return
            ctx.wait(.035)
            continue
        if previous is not None:
            # 读到进度增加后直接追下一轮指针。若动画后仍未变化，复读同一进度和步骤再瞄准。
            if ring<previous+12 and time.monotonic()-last_press<1.1:
                ctx.wait(.035)
                continue
            detected=_counter(frame) or vision.scan(frame).safe()
            if _paused(detected):
                return
            end=_finish(detected)
            if end==SETTLING:
                if coffee_targets.failed(detected):
                    return
                ctx.wait(.035)
                continue
            if end or _stage(detected)!="奶泡":
                if end or _stage(detected) is not None:
                    return
                ctx.wait(.035)
                continue
            if ring<previous+12:
                follow=next(vision.samples(ctx,attempts=1))
                another=_foam_ring(follow) if follow is not None else None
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
            if not isinstance(exc,vision.TimedOverlay) and not any(t in str(exc) for t in ("指针尚未稳定","目标条缺失")):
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
    if not pressed:
        raise screen_guard.BrewMoving("未找到奶泡时机，未输入，回到原步骤重读")
    ctx.log("牛奶打发进度未确认，已松键，等待切步或本局结算")


class RecipeMoving(RuntimeError):
    """材料图案、对勾与按钮处于过渡。仅退回原订单复核，不能代替失焦、急停或资源提示。"""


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
        raise RecipeMoving(f"材料匹配未分清，最高 {score:.2f}、其次 {results[1][0]:.2f}")
    return x,y


def _marks(frame,stage):
    """返回当前货架的全部实读对勾。1080p 实测三列，咖啡豆两排、配料三排，右上角绿色亮点为勾。"""
    rows=(264,490) if stage=="咖啡豆" else (264,490,716)
    # 沿用原 18 像素方框的亮点阈值，既看订单要求的格子，也看同排可能残留的其它勾。
    return frozenset((x,y) for x in (1507,1652,1797) for y in rows
                     if np.count_nonzero(frame[y-49:y-31,x+33:x+51,1]>145)>=25)


def _mix_in_second(ctx,sample):
    """仅在本局日常营业中，用核过的九张货架图识别无杯型的订单。返回分类，不返回旧落点。"""
    # 第 1、3 关均实见豆袋后直接跟配料。按本局实际货架判断，不根据关号假定杯型。
    ticket=vars(ctx).get("coffee_ticket")
    saved=vars(ctx).get("_coffee_mix_tiles")
    if (ticket is None or ticket.name!="coffee" or not saved or saved[0]!=ctx.focus_epoch
            or len(saved[1])!=9 or sample.std()<16):
        return False
    # 只在现有杯型行无唯一匹配时使用。沿用原菜单的四个图标倍率，并要求比基础匹配更大的领先幅度。
    tiles=[cv2.resize(sample,None,fx=s,fy=s) for s in (1.26,1.30,1.34,1.38)]
    scores=sorted((max(cv2.minMaxLoc(cv2.matchTemplate(area,tile,cv2.TM_CCOEFF_NORMED))[1]
                       for tile in tiles) for area in saved[1]),reverse=True)
    return scores[0]>=.72 and scores[0]-scores[1]>=.10


def _recipe(ctx, frame, stage):
    """按首个订单的横向槽位查当前步骤的材料和勾选。返回目标格及已勾选集合，不操作输入。"""
    wanted=[]
    # 左侧订单每个槽间隔约 101 像素，豆子必选，杯型和其余配料按真实订单识别。
    # 先限定本步骤的槽位。配料列不能因为前一阶段的豆子图案短暂缺失就提前读成空单。
    gap=False
    # 上一步确认没有杯型且第二格是配料时，从第二格读。切页后仍要在当前货架重新定位。
    second=vars(ctx).get("_coffee_second_mix") if stage=="配料" else None
    if second is not None:
        # 工坊背景在转动。明暗改变时复核同一格的图案边缘，仍须在当前货架独立匹配材料。
        visible=frame[237:295,273:329]
        if (second[0]!=ctx.focus_epoch or
                (cv2.absdiff(second[1],visible).mean()>=7
                 and not vision.same_feature(second[1],visible,(0,0,56,58),.90))):
            raise RecipeMoving("第二格配料正在切换，等待原单稳定")
    for slot in (range(2) if stage=="咖啡豆" else range(1 if second is not None else 2,4)):
        ctx.check()
        x=200+slot*101
        image=frame[237:295,x-28:x+28]
        if image.std()<16 or slot>=2 and np.count_nonzero(image.max(axis=2)>112)<34:
            gap=True
            continue
        if gap:
            raise RecipeMoving("订单中间有空格，暂不选择材料")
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
        except RecipeMoving as exc:
            # 杯型匹配失败才检查配料。此处只能跳过杯型，豆子勾选和下一步亮起仍须另行核实。
            if stage=="咖啡豆" and slot==1 and len(wanted)==1 and _mix_in_second(ctx,image):
                continue
            raise RecipeMoving(f"第 {slot+1} 格未确认 · {exc}") from exc
        if hit in wanted:
            raise RecipeMoving("材料槽重复，未提交订单")
        wanted.append(hit)
    if not wanted and stage=="咖啡豆":
        raise RecipeMoving("没有读到订单所需的咖啡材料，未点击")
    if not wanted and stage=="配料":
        # 无配料也须看到订单首格和可用的下一步。_click_order 会在另一帧重读两处并核对原单。
        if frame[237:295,172:228].std()<16 or not _next_lit(frame):
            raise RecipeMoving("订单或空配料步骤尚未显示完整")
    selected=_marks(frame,stage)
    # 每个卡片右上角是独立圆形勾选区，未选中为黑色。仅允许已确认订单中的选中项。
    if not selected.issubset(wanted):
        raise RecipeMoving("货架有其它勾选，等待原订单稳定，未代为修改")
    return tuple(wanted),selected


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
    if not vision.same_feature(frame,current,(160,238,537,300),.80) or _recipe(ctx,current,stage)!=order:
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
            or missing is None and (set(wanted)!=marked or not _next_lit(fresh))):
        return False
    vision.check_timed_panel(fresh)
    if not _same_counter(base,fresh):
        page=_counter(fresh)
        if not page or _stage(page)!=stage:
            return False
    # 落点前不再重复匹配整排货架，只核对本张订单的图样和选中标记。
    if not vision.same_feature(base,fresh,(160,238,537,300),.80):
        return False
    return _marks(fresh,stage)==marked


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


def ending_allowed(ctx,step):
    """五杯速刷的三段动作只认可本局第七关三星、连续五单和当前一步。普通暂停没有确认弃单权限。"""
    from devtools import coffee_targets
    mark=vars(ctx).get("_coffee_ending")
    if (not mark or ctx.phase!="coffee_end" or mark[0] is not vars(ctx).get("coffee_ticket")
            or mark[0].name!="fast" or mark[0].level!=7 or not vars(ctx).get("_fast_perfect")
            or vars(ctx).get("_coffee_chain",0)<5 or mark[1]!=ctx.focus_epoch or mark[1]!=ctx.frame_epoch
            or mark[2]!=step or mark[3]!=ctx.delivered or time.monotonic()>=mark[4]
            or vars(ctx).get("_sent") is not True or ctx.focus_pending.is_set() or ctx.stop.is_set()):
        return False
    coffee_targets.authorize(ctx,mark[0])
    return True


def _after_five(ctx, frame, deadline):
    """第五份订单提交且第六杯已出现后才暂停，一次结束、一次确认，然后只看结算。"""
    # 门钮只依赖制作台与已完成的五次交单，不需要猜测正在移入的第六张菜单。
    from devtools import coffee_targets,menu_recovery,screen_guard
    epoch=ctx.focus_epoch
    score=coffee_targets.revenue(frame)
    def observe(*,submitted=False):
        # 已确认结束后只看结果。没到确认时如有暂停就退回本局，绝不从头再跑一遍结束流程。
        ctx.phase="coffee_play"
        return _wait_coffee_result(ctx,deadline,ending=submitted)
    # 只重读第六杯。暂时没看清时不重复交单、累计连击或按 Esc，若已经结算就交回本局。
    for fresh in vision.samples(ctx,observe_only=True,deadline=deadline):
        if time.monotonic()>=deadline or epoch!=ctx.focus_epoch:
            return _wait_coffee_result(ctx,deadline)
        if not vision.clear_frame(fresh):
            continue
        check=_counter(fresh) or menu_page(vision.recognized(fresh),fresh).safe()
        if _paused(check) or _finish(check):
            return _wait_coffee_result(ctx,deadline)
        if (score is not None and coffee_targets.revenue(fresh)==score and coffee_targets.streak(ctx,check,fresh)
                and fresh is ctx._frame and epoch==ctx.frame_epoch==ctx.focus_epoch):
            before=ctx.delivered
            ctx.phase="coffee_end"
            ctx._coffee_ending=(ctx.coffee_ticket,epoch,"暂停",before,deadline)
            try:
                ctx.key("esc",.06)
            except (screen_guard.FrameUnclear,screen_guard.NavChanged,vision.TimedOverlay):
                ctx.check()
                if ctx.delivered!=before:
                    raise
                ctx.phase="coffee_play"
                continue
            finally:
                ctx._coffee_ending=None
            if ctx.delivered!=before+1:
                raise RuntimeError("五杯后暂停未核实，不重复按 Esc")
            break
    else:
        return _wait_coffee_result(ctx,deadline)
    # 先核实暂停页，再核实结束询问。每层仅未发送时重读，已经结算直接交还原领取逻辑。
    for step in ("退出","确认"):
        ctx.check()
        until = min(deadline,time.monotonic()+12)
        changes=0
        for _ in range(162):
            ctx.check()
            if time.monotonic()>=until or epoch!=ctx.focus_epoch:
                return observe()
            ctx.wait(.075)
            frame=vision.observe(ctx)
            if frame is None:
                continue
            page=coffee_targets.closing_page(frame) or menu_page(vision.recognized(frame),frame).safe()
            if time.monotonic()>=until:
                return observe()
            if coffee_targets.failed(page):
                if coffee_targets.settle_failure(ctx,frame):
                    coffee_targets.exit_failure(ctx)
                    return UNMET
                raise RuntimeError("营业未达标，未核实行程余额，不自动重开")
            if result := _finish(page):
                if result==REWARD:
                    return coffee_targets.claim(ctx,page,frame)
                continue
            button = _exit_button(page, step=="确认")
            if button is None:
                continue
            ctx.wait(.075)
            fresh=vision.observe(ctx)
            if fresh is None or epoch!=ctx.focus_epoch:
                continue
            fresh_page=coffee_targets.closing_page(fresh) or vision.recognized(fresh).safe()
            if fresh_page.has("营业失败","营业完成","营业结束"):
                continue
            current=_exit_button(fresh_page,step=="确认")
            if not button.near(current):
                continue
            ctx._coffee_ending=(ctx.coffee_ticket,epoch,step,ctx.delivered,until)
            try:
                if menu_recovery.try_exit(ctx,(current.x,current.y)):
                    break
            finally:
                ctx._coffee_ending=None
            changes+=1
            if not vision.wait_retry(ctx,changes,deadline=until):
                return observe()
        else:
            return observe()
    return observe(submitted=True)


def _wait_coffee_result(ctx,deadline,*,ending=False):
    """在原局制作读图超时后只观察至原截止时间，返回本局核实的结算结果，不开新局或补发材料。"""
    from devtools import coffee_targets,feedback
    ticket=vars(ctx).get("coffee_ticket")
    # 仅持有本次原窗开局凭据的控制器能等到结算。接手局、开局不明和已提交领取均无此权限。
    if not ticket or vars(ctx).get("_sent") is not True or ctx.phase!="coffee_play":
        raise RuntimeError("咖啡营业画面没有及时更新，未重复输入")
    coffee_targets.authorize(ctx,ticket)
    ctx._coffee_panel=None
    ctx._coffee_parts={}
    if ending:
        ctx.log("五杯结束确认已发出，等待本局结算")
    else:
        ctx.log("制作步骤多次未读清，不重复点材料。保留本局，等待游戏结算")
        feedback.detail(ctx,"brew_wait")
    # 使用已验证的国服营业台顶部倒计时和营业完成标题框。计时中仅做小框读取，不依赖得分推定胜负。
    # 最后能辨认的画面之后给出与普通制作阶段相同的 15 秒过场预算。时钟停止也不超过原局 6 分钟。
    last_seen=time.monotonic()
    while time.monotonic()<min(deadline,last_seen+15):
        ctx.check()
        ctx.wait(.35)
        frame=next(vision.samples(ctx,attempts=1))
        if frame is None:
            continue
        # 局部识别器可能在淡入时返回不完整的行数，缺字时转完整画面判断，不能拆包报错。
        rows=vision.words_at(frame,(914,27,1007,77),(873,164,1050,236))
        timer,title=rows if len(rows)==2 else (("",0),("",0))
        if (timer[1]>=.55 and re.fullmatch(r"[0-9][:：][0-5][0-9]",timer[0])
                and title[0] not in ("营业完成","营业失败","营业结束")):
            # 有中心遮罩须整页核对，不能把对话框后的倒计时当成正在营业。
            try:
                vision.check_timed_panel(frame)
            except vision.TimedOverlay:
                pass
            else:
                # 暂停菜单靠左，计时器与中心可能仍露出。只在等待结果时补读左上角。
                if not vision.fixed_page(frame,((99,56,288,156),)).has("暂停中"):
                    last_seen=time.monotonic()
                    continue
        page=menu_page(vision.recognized(frame),frame).safe()
        if _paused(page):
            if not ending and coffee_targets.repair(ctx,frame,deadline):
                last_seen=time.monotonic()
            continue
        if page.blocking_notice() or page.has("请确认","是否结束","取消","放弃","补充","行程不足"):
            raise RuntimeError("等待营业结算时出现其他提示，未按领取")
        ctx.check()
        # 只把同一局的结果交给原来的双帧报价、余额、账号与临按检查。失败也只认完整失败页。
        if coffee_targets.failed(page):
            if coffee_targets.settle_failure(ctx,frame):
                coffee_targets.exit_failure(ctx)
                return UNMET
            raise RuntimeError("营业未达标，未核实行程余额，不自动重开")
        result=_finish(page)
        if result==REWARD:
            feedback.detail(ctx,"brew_finish")
            return coffee_targets.claim(ctx,page,frame)
        if result:
            # 标题可能早于报价和按钮出现。保持本局，不把过场送回制作台识别器。
            continue
        if _stage(page) is not None:
            last_seen=time.monotonic()
    raise RuntimeError("等待本局营业结果超时，未重开或点击领取")


def _paused(page):
    """标志只供补读。真正操作还要重新核实完整布局、同局凭据和临按新帧。"""
    return page.has("暂停中","继续制作","退出经营","结束经营","是否结束当前")


def _play(ctx, mode, resume):
    """继续本局制作。未选料时可重新读首单，已选材料不重复提交，结算始终受本局凭据约束。"""
    from devtools import screen_guard,feedback,coffee_targets
    ctx._coffee_repaired=set()
    ctx._coffee_drift=0
    ctx._coffee_panel=None
    ctx._coffee_parts={}
    # 图片仅为本局当前前台代次的九个材料小框，不保存屏幕、订单或用户数据。
    ctx._coffee_mix_tiles=ctx._coffee_second_mix=None
    stage,wanted=None,()
    pinned=frozenset()
    sent = set()
    advanced = False
    # 只在「配料」提交成功后计入一杯，停在同页的多帧永远不会增加次数。
    cups = 0
    # 实时上限用秒计算。快机器读满十四帧可能不到一秒，不能让动画未结束就触发失败。
    progress=time.monotonic()
    deadline=progress+360
    guides=set()
    # 四秒提示一次，十五秒后按本步是否已发送操作区分继续读首单或只看结算。
    reported=False
    watching=False
    last_miss=""
    while time.monotonic()<deadline:
        ctx.check()
        elapsed=time.monotonic()-progress
        if stage in ("咖啡豆","配料") and elapsed>=4 and not reported:
            reported=True
            feedback.detail(ctx,"brew_read")
            ctx.log("咖啡制作 · "+(last_miss or "正在重新核对当前订单和对勾")+"，已选材料不会再点")
        if elapsed>(55 if stage is None else 15):
            ticket=vars(ctx).get("coffee_ticket")
            if resume or not ticket or ctx.phase!="coffee_play":
                break
            if (stage!="咖啡豆" or ticket.name!="coffee" or advanced or sent or pinned
                    or vars(ctx).get("_sent") is not True):
                return _wait_coffee_result(ctx,deadline)
            # 顾客超时会换单。仅当前选豆步骤一次都没有发出、也没读到勾时继续看首单。
            # 仍在原局六分钟截止内，缓慢取新帧，不清空已发集合，不用旧订单代点。
            if not watching:
                from devtools import coffee_targets
                coffee_targets.authorize(ctx,ticket)
                watching=True
                ctx._coffee_panel=None
                ctx._coffee_parts={}
                feedback.detail(ctx,"brew_orders")
                ctx.log("咖啡制作 · 尚未选料，继续核对首单，换单后可继续制作")
            ctx.wait(.25)
            if time.monotonic()>=deadline:
                break
        try:
            page, frame = _workbench(ctx,advanced or not resume and stage is None)
        except RuntimeError as exc:
            # 这里只在取图，未发送操作。几何遮挡或暂时暗帧不授予输入，实名、费用、急停仍传给上层。
            if not (vision.dark_frame(exc) or isinstance(exc,vision.TimedOverlay)):
                raise
            ctx._coffee_panel=None
            ctx.wait(.055)
            continue
        if _paused(page) and not resume:
            if coffee_targets.repair(ctx,frame,deadline):
                progress=time.monotonic()
            ctx._coffee_panel=None
            ctx.wait(.10)
            continue
        if page.has("营业失败"):
            from devtools import coffee_targets
            if coffee_targets.failed(page):
                if coffee_targets.settle_failure(ctx,frame):
                    coffee_targets.exit_failure(ctx)
                    return UNMET
                raise RuntimeError("营业未达标，已停止。请核对结算余额，不自动重开")
        if result := _finish(page):
            from devtools import coffee_targets
            if result==SETTLING:
                ctx.wait(.09)
                continue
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
        if guide_loading(page):
            ctx.wait(.10)
            continue
        current = _stage(page)
        if current is None:
            if (resume and stage is None and time.monotonic()-progress>5
                    or page.has("开始制作", "开始营业") and stage is not None):
                raise RuntimeError("接手需要在制作中，未重新开始")
            ctx.wait(.075)
            continue
        if ctx._coffee_repaired:
            # 确认原制作台已经恢复后才解除同层防重，订单、勾选、交单和总截止时间都保留。
            ctx._coffee_repaired.clear()
            ctx._coffee_drift=0
        if current != stage:
            if stage and not advanced or mode=="fast" and current=="配料" and stage!="咖啡豆":
                # 步骤标题偶尔先于操作区出现。撤销本帧而不清空已选材料、不重算杯数、不延长原截止。
                # 未能回到原步骤时，由循环顶部在本场凭据有效的前提下转为只等结算。
                ctx._coffee_panel=None
                ctx.wait(.09)
                continue
            if mode=="fast" and current=="咖啡豆" and vars(ctx).get("_fast_perfect"):
                # 只拿每一杯完成并换到下张订单后的营收计数。进入下一杯前重新读取第一单位置。
                from devtools import coffee_targets
                coffee_targets.note_cup(ctx,frame,cups)
                # 本杯只记一次营收。交单动画缺字时保留杯数，复核同一订单；到结算则交原结算逻辑。
                for frame in vision.samples(ctx,observe_only=True,deadline=deadline):
                    if frame is None:
                        continue
                    page=_counter(frame) or menu_page(vision.recognized(frame),frame).safe()
                    if time.monotonic()>=deadline:
                        raise RuntimeError("营业制作超时，未继续点选材料")
                    if _paused(page) or _finish(page) or page.has("营业失败") or _stage(page)==current:
                        break
                else:
                    return _wait_coffee_result(ctx,deadline)
                if _paused(page) or _finish(page) or page.has("营业失败"):
                    continue
                if cups>=5 and coffee_targets.streak(ctx,page,frame):
                    return _after_five(ctx,frame,deadline)
                if cups==5:
                    ctx.log("连续交单尚未核实，继续营业")
            stage, wanted, sent, advanced = current, (), set(), False
            reported=False
            watching=False
            last_miss=""
            pinned=frozenset()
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
            try:
                current_page, latest = _read_page(ctx)
            except RuntimeError as exc:
                if not (vision.dark_frame(exc) or isinstance(exc,vision.TimedOverlay)):
                    raise
                ctx.wait(.04)
                continue
            if _paused(current_page) or _finish(current_page):
                # 从计时页直接到结算时不再输入空格，下一帧沿用本局结算与失败分支。
                ctx._coffee_panel=None
                ctx.wait(.04)
                continue
            verified=_stage(current_page)
            if verified is None and time.monotonic()-progress<6:
                ctx.wait(.04)
                continue
            if verified!=stage:
                ctx._coffee_panel=None
                ctx.wait(.06)
                continue
            # 只为本次刚核实标题及空格提示的计时步骤提供快速核对。任何异常都立即撤销。
            # 识别完整步骤后，只在当前帧上寻找竖槽。无有效槽时不按空格。
            latest=next(vision.samples(ctx,attempts=1))
            if latest is None:
                ctx.wait(.035)
                continue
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
        except RecipeMoving as exc:
            # 未选料也要先读完这一帧，顾客正好换成可识别的新单时无需暂停。
            last_miss=str(exc)
            ctx._coffee_parts={}
            if (watching and stage=="咖啡豆" and not (advanced or pinned or sent)
                    and time.monotonic()-progress>15 and coffee_targets.repair(ctx,frame,deadline,refresh=True)):
                progress=time.monotonic()
                continue
            ctx.wait(.12 if reported else .045)
            continue
        last_miss=""
        items, checked = order
        if not pinned.issubset(checked) or wanted and wanted != items and (sent or checked or pinned):
            ctx._coffee_parts={}
            ctx.wait(.12 if reported else .055)
            continue
        # 未点击、未勾选时允许用两张完整的新帧纠正首帧漏格。已有选择后只接受原订单。
        wanted = items
        pinned=checked
        missing = next((xy for xy in wanted if xy not in checked), None)
        # 订单已勾满且按钮仍灰时只等待，继续使用上方的次数和时限约束。
        if not sent.issubset(checked) or missing in sent and missing is not None or missing is None and not _next_lit(frame):
            ctx.wait(.055)
            continue
        delivered=ctx.delivered
        try:
            button = _click_order(ctx, page, frame, stage, order, missing)
        except (screen_guard.OrderChanged,RecipeMoving,vision.TimedOverlay):
            # 保护层已在实际按下前否决。仅限当前订单窗口，向后等新画面，保留已发出的材料集合。
            ctx._coffee_panel=None
            if not sent and not checked:
                wanted=()
                ctx._coffee_parts={}
            if ctx.delivered!=delivered:
                raise
            ctx.wait(.12 if reported else .035)
            continue
        except RuntimeError as exc:
            # 悬停和步骤切换可能使按钮稍晚亮起，仅未提交任何输入时重新读屏。
            if (ctx.delivered==delivered and (vision.dark_frame(exc) or str(exc) in
                    ("没有核实下一步按钮已经可用","步骤正在切换，未输入","订单或勾选状态已经变化，未点击"))
                    and time.monotonic()<deadline):
                if not sent and not checked:
                    wanted=()
                    ctx._coffee_parts={}
                ctx.wait(.09)
                continue
            raise
        sent.add(button)
        watching=False
        advanced = missing is None
        if advanced and stage=="咖啡豆":
            # 同一帧确认原单与实际提交的材料。豆子单选且第二格已识别为配料时保留该格证据。
            ctx._coffee_second_mix=None
            sample=frame[237:295,273:329]
            if len(wanted)==1 and _mix_in_second(ctx,sample):
                ctx._coffee_second_mix=(ctx.focus_epoch,sample.copy())
                feedback.detail(ctx,"brew_mix")
                ctx.log("已确认第二格为配料，切到配料页重新核实")
        if advanced and stage == "配料":
            # 仅在订单与全部勾选通过、下一步已经实际提交后记住图案。坐标和倍率与 _match 相同。
            ctx._coffee_mix_tiles=(ctx.focus_epoch,tuple(frame[y-77:y+72,x-61:x+61].copy()
                                       for y in (264,490,716) for x in (1507,1652,1797)))
            ctx._coffee_second_mix=None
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
    # 成功局只在真实领取后按左侧退出。失败局由专用流程核对，接手局不使用本次凭据。
    delivered=vars(ctx).get("_coffee_delivered")
    if not resume and delivered and vars(ctx).get("coffee_ticket") is None:
        from devtools import coffee_series
        if not coffee_series._back_to_list(ctx,delivered.level):
            raise RuntimeError("营业奖励已核账，尚未确认返回关卡列表")
    if vars(ctx).get("coffee_ticket") is not None and "下次刷新" not in result:
        return result+" · 未重复操作，行程以下次刷新为准"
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
