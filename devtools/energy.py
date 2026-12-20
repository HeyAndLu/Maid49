"""从传入的画面和标签定位页签、读取精力、计算预算并核对扣减。模块不截屏、不操作游戏。"""

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    # 运行时只读取传入的标签，计算预算时无需加载视觉库。
    from vision import Page


# tasks.report 将上限 240 判作精力，300 判作空闲行程。后者只读，不能并入精力预算。
MAX_ENERGY = 240
# 普通本和重案回顾的选阶页右上角。第三框上下各收窄，补足低精力时贴近左侧图标的数字。
ENTRY_BALANCE=((1625,41,1724,84),(1624,40,1724,85),(1623,43,1725,83))
# 1920×1080 实测。游戏会保留上次悬停的光标，点页签图案左侧可避开「历」字。
TAB_POINT = (628, 240)
# 国服 1920×1080 历练右上角精力数字后的圆形加号。此按钮只展示补充方式。
REFILL_BUTTON = (1682, 61)


def open_refill(ctx):
    """从实际历练页打开补充弹窗，返回打开前的余额。此处不选择物品或确认兑换。"""
    import vision
    ctx.phase="refill_open"
    for frame in vision.samples(ctx,attempts=6,pause=.08):
        if frame is not None and followup(frame) is not None:
            # 由输入看护把实际按下前最后一次读数带回来，不复用移动前的旧值。
            ctx._refill_opening=None
            ctx.click(*REFILL_BUTTON)
            latest=ctx._refill_opening
            if latest is None or latest[0] is not ctx.game:
                raise RuntimeError("没有核实本次补充窗口的精力，未确认稳定剂")
            return latest[2]
    raise RuntimeError("没有读到历练页的精力，未打开补充面板")


_TRAVEL_CAPACITY = 300
# 同 report 的右上角范围和圆形加号写法，兼容 vision.scan 归一化之前的全角斜杠。
_READING = re.compile(r"(\d{1,3})[/／](240|300)(?:[（(]?[+＋][）)]?)?")
# 1.0.0.33 实机有时只读到圆形加号的左半边。它仅提示重读数字，不能用于通用预算或行程。
_LEFT_EDGE = re.compile(r"([0-9]{1,3})[/／](240)[（(]")
# 预算取决于完整数字，保守地要求整行识别分数至少 0.80，低分时不给出余额。
_MIN_CONFIDENCE = 0.80
# 历练右上角余额，避开左图案和右侧加号。实机满精力时旧框约 0.799，保留数字上下边缘后约 0.874。
BALANCE_BOX = (1568,42,1665,83)
# 第二个实测区域上下略窄，两侧略宽，完整保留分子、斜线和分母，不含右侧加号。
CHECK_BOX = (1567,44,1667,82)


def navigation(page):
    """仅在待办页签切换时剥离旅馆卡片上的固定文字。其余资源、登录和确认提示原样保留。"""
    import vision
    # 1920×1080 国服待办实读：旅馆名称在左上角，下方积分兑换只是一张卡片的进度标签。
    # 同时要求待办标题、同页房名、漫游和历练两枚页签，不能用这条规则进入旅馆或操作兑换。
    if (page.only(("待办事项",),(65,20,245,65)) and page.only(("希尔伯特旅馆",),(65,61,272,125))
            and any(t.text.endswith("城中漫游") and 300<t.x<470 and abs(t.y-240)<22 for t in page.labels)
            and any(t.text.endswith("历练") and 610<t.x<728 and abs(t.y-240)<22 for t in page.labels)):
        return vision.Page(tuple(t for t in page.labels if not
                           (t.text=="积分兑换" and 370<=t.x<=484 and 740<=t.y<=800)))
    return page


def agenda_title(page):
    """从待办左上角读取唯一的当前页名，过渡帧返回空，有危险提示时立即停止。"""
    if page.safe().blocking_notice() or page.has("取消", "确认", "放弃", "领取奖励", "进入历练",
                                        "点击空白", "挑战失败", "暂停中", "已获得"):
        raise RuntimeError("读取精力时出现其他操作提示")
    # 沿用待办返回键的标题区域。下方三个常驻页签均不参与判定。
    if not page.only(("待办事项",), (65, 20, 245, 65)):
        return None
    title = page.only(("城中漫游", "历练", "作战范式","希尔伯特旅馆","假想实验"), (65, 66, 275, 125))
    return title.text if title else None


def training_tab(frame, page):
    """根据左上角的待办与漫游标题返回历练固定落点。鼠标遮字或图案发光都不影响页签位置。"""
    import vision
    if frame is not None and frame.shape==(1080,1920,3) and agenda_title(page)=="城中漫游":
        return vision.Label("历练", *TAB_POINT)
    return None


def roam_tabs(frame):
    """在真实待办页上复读两行标题和历练文字。三处均符合时返回本帧小区页面，否则返回空。"""
    import vision
    from devtools import panels
    # 国服漫游页扫光经过时，整页“城中漫游”曾落到 0.648，小框仍有 0.76。
    # 三块沿用 1080p 导航定义，通过 Page.only 保留 0.65 阈值，禁止把右侧的“前往”用作切页。
    if getattr(frame,"shape",None)!=(1080,1920,3):
        return None
    rows,_=panels.PANELS["training"]
    if any(frame[t:b,l:r].std()<8 for l,t,r,b,_ in rows):
        return None
    page=vision.fixed_page(frame,tuple(box[:4] for box in rows))
    if agenda_title(page)!="城中漫游" or not page.only(("历练",),(655,218,727,259)):
        return None
    # 局部证据只允许打开历练页，不能据此领任务或确认任何弹窗。
    vision.check_timed_panel(frame)
    return page


def _readings(page, capacity):
    """逐行返回右上角指定资源的完整数字和置信度，供核账及普通识别共用。"""
    for label in page.labels:
        # 与 tasks.report 对齐，并排除超出 1920×1080 基准画面的中心坐标。
        if not (1150 <= label.x < 1920 and 0 <= label.y <= 145):
            continue
        match = _READING.fullmatch(label.text)
        if match is None or int(match[2]) != capacity:
            continue

        yield int(match[1]), label.confidence


def available(page: "Page", capacity: int = MAX_ENERGY) -> int | None:
    """读取 page 右上角指定上限的余额，缺失、冲突、不可信或类型未知时返回 None。"""
    if type(capacity) is not int or capacity not in (MAX_ENERGY, _TRAVEL_CAPACITY):
        return None
    balance = None
    for value, confidence in _readings(page, capacity):
        # 同种资源的所有匹配行都要可信且一致，不能按标签顺序或高分覆盖矛盾值。
        if not (_MIN_CONFIDENCE <= confidence <= 1.0) or value > capacity:
            return None
        if balance is not None and value != balance:
            return None
        balance = value
    return balance


def training_balance(frame, page):
    """仅核对当前历练页，漏读可等下一帧，同帧冲突则直接中止。"""
    if agenda_title(page) != "历练":
        return None
    values={value for value, _ in _readings(page, MAX_ENERGY)}
    values.update(int(m[1]) for t in page.labels if abs(t.x-1634)<=30 and abs(t.y-62)<=24
                  and (m:=_LEFT_EDGE.fullmatch(t.text)))
    if len(values) > 1:
        raise RuntimeError("同一帧精力读数冲突，未记账")
    return on_page(frame, page, strict=True)


def check_agenda_panel(frame):
    """区分居中确认框与横排行装卡。仅供待办导航和读数使用，战斗、收费等场景仍用原遮挡检测。"""
    import vision
    try:
        vision.check_timed_panel(frame)
    except vision.ResourcePrompt:
        # 实机行装卡的上下边、左右边也会围住中心。标题、栏目和至少两列同序卡名及前往按钮缺一不可。
        # 两列是横滑过程中仍能确认排列方向的下限。未知尺寸或只有中央遮挡时保留原来的拦截。
        from devtools import panels,gear
        if getattr(frame,"shape",None)!=(1080,1920,3) or len(gear.cards(panels.regions(frame,"gear_cards")))<2:
            raise
        # 中间框覆盖确认与取消区。再次排除登录、消费、任务确认及遮挡，绝不从卡片推断消费许可。
        center=vision.sections(frame,((559,336,1368,782),)).safe()
        if (center.blocking_notice() or center.has("确定","取消","确认","继续","是否","领取","消耗","购买",
                                                    "使用","放弃","补充","重试","返回登录","点击空白","前往登录")):
            raise


def training_header(frame):
    """只核对待办顶层的两行固定标题，供免费返回候选使用，真正按下前仍要检查整页。"""
    import vision
    from devtools import panels
    check_agenda_panel(frame)
    boxes = (panels.TODO, panels.TRAIN)
    if any(frame[t:b,l:r].std() < 8 for l,t,r,b,_ in boxes):
        return False
    rows, _ = vision.reader().text_recognizer([frame[t:b,l:r] for l,t,r,b,_ in boxes])
    return len(rows) == 2 and all(word.strip() == box[4] and .65 <= score <= 1
                                  for (word,score),box in zip(rows,boxes))


def followup(frame):
    """读左上两个标题与右上唯一的精力数字框，缺字交给下一帧。加号和图标都在框外。"""
    import vision
    from devtools import panels
    check_agenda_panel(frame)
    words=vision.words_at(frame,panels.TODO[:4],panels.TRAIN[:4],BALANCE_BOX)
    if len(words)!=3 or [s for s,q in words[:2] if q>=.58]!=["待办事项","历练"]:
        return None
    return _meter_value(*words[2])


def _meter_value(text,score):
    """只收带有 /240 上限且数字在范围内的读数，避免与行程的 /300 混用。"""
    match=re.fullmatch(r"(0|[1-9][0-9]{0,2})[/／]240[（(+＋）)]{0,3}",text.strip())
    if not match or score<.72 or int(match[1])>MAX_ENERGY:
        return None
    return int(match[1])


def entry_balance(rows):
    """传入同一帧选阶页的三个读数。要求两处高置信且没有相互矛盾的合法余额。"""
    if len(rows)!=len(ENTRY_BALANCE):
        return None
    valid=[]
    strong=[]
    for text,score in rows:
        match=re.fullmatch(r"(0|[1-9][0-9]{0,2})/240",text)
        if not match:
            continue
        number=int(match[1])
        if number>MAX_ENERGY:
            return None
        valid.append(number)
        if score>=.80:
            strong.append(number)
    return strong[0] if len(strong)>=2 and len(set(valid))==1 else None


def _valid_amount(value: int, minimum: int = 0) -> bool:
    """判断 value 是否为 minimum 到日常精力上限之间的整数，布尔值不能当作点数。"""
    return type(value) is int and minimum <= value <= MAX_ENERGY


def on_page(frame, page, *, strict=False):
    """使用已识别的精力。有加号干扰或低分时，只补读一个固定数字框。"""
    direct=available(page)
    if direct is not None or not page.only(("历练",),(65,66,245,125)):
        return direct
    import vision
    rows=vision.words_at(frame,BALANCE_BOX)
    current=_meter_value(*rows[0]) if rows else None
    if strict and current is not None:
        # 本页还可能有别的数字，只有同一精力框的明确矛盾才需要重新观察。
        if any(value!=current and score>=.72 for value,score in _readings(page,MAX_ENERGY)):
            return None
    return current


def budget(before: int, cost: int, reserve: int, limit: int) -> int:
    """根据当前精力、单次成本、保留点数和次数上限，返回最多可完整支付的挑战次数。"""
    # 单次至少消耗一点精力。保留点数可以超过当前余额，此时没有可用预算。
    if not _valid_amount(before) or not _valid_amount(reserve):
        raise ValueError(f"当前精力和保留点数必须是 0 到 {MAX_ENERGY} 的整数")
    if not _valid_amount(cost, 1):
        raise ValueError(f"单次成本必须是 1 到 {MAX_ENERGY} 的整数")
    # 次数与精力单位不同，只有非负整数才可作为用户授予的次数上限。
    if type(limit) is not int or limit < 0:
        raise ValueError("挑战次数上限必须是非负整数")

    # 先扣除保留点数，向下取整只计入可完整支付的场次。
    return min(limit, max(0, before - reserve) // cost)


def reconcile(before: int, after: int, cost: int) -> bool:
    """核对前后精力和单次成本，只有实际扣减与预计成本完全一致时才返回真。"""
    # 缺失、越界或混入布尔值的读数都不能用于核账，也不补算可能发生的恢复。
    return (
        _valid_amount(before)
        and _valid_amount(after)
        and _valid_amount(cost, 1)
        and before - after == cost
    )
