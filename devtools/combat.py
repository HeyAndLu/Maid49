"""战斗设置识别与单次切换。只有显式传入可写控制器的 ensure_simple 可以点击。"""
from dataclasses import dataclass

import vision

# 以 1920×1080 为基准。公开设置页左列约在 x=240，右列约在 x=1600。
# 仅限制分栏，纵向跟随“操作模式选择”滚动，避开上方图文介绍中的重复模式名。
HEADER = (0, 0, 500, 230)
LEFT = (65, 150, 780, 1050)
RIGHT = (1200, 150, 1880, 1050)
MODES = ("经典模式", "简化模式")
# 国服 PC 1.0.0.31 是四字标签，早期公开截图是六字标签。
ROWS = ("操作模式", "操作模式选择")
SWITCHES = ("辅助化解", "进攻辅助", "自动释放处决", "自动释放大招", "自动释放切人")


@dataclass(repr=False)
class _SettingsCheck:
    """只存放在本轮控制器上。记录核实时的窗口、账号会话、当时的本机代号及配队开关结果。"""
    window:tuple
    session:object
    owner:str|None
    precision:bool


def _identity(ctx):
    """返回当前游戏进程和窗口编号。绑定不完整时返回空，不能用来复用设置。"""
    game=getattr(ctx,"game",None)
    key=(getattr(game,"pid",None),getattr(game,"hwnd",None))
    return key if all(type(value) is int and value>0 for value in key) else None


def reset_session(ctx):
    """清除当前控制器的战斗设置，断线后或玩家主动检查时必须从头核对。"""
    ctx._combat_settings=None


def _cached(ctx):
    """返回本轮仍然有效的设置记录。窗口、账号会话或已有身份失效时立即作废。"""
    check=getattr(ctx,"_combat_settings",None)
    if check is None:
        return None
    session=getattr(ctx,"energy_session",None)
    owner=getattr(session,"key",None)
    if check.window!=_identity(ctx) or check.session is not session:
        reset_session(ctx)
        return None
    if check.owner!=owner:
        # 周本可能先在主菜单核实设置，到了选阶页才首次看到编号。只允许同一会话补齐首个身份。
        # 先前核实的账号消失或改变时绝不沿用。本记录既不替代账号识别，也不能用于授权消费。
        if check.owner is None and owner and owner==getattr(session,"_first_key",None):
            check.owner=owner
        else:
            reset_session(ctx)
            return None
    return check


def precise(ctx):
    """仅正式配队模式要求关闭自动切人和自动大招，不从快捷模式推断该状态。"""
    from devtools import profiles
    option=getattr(ctx,"battle",None)
    return isinstance(option,profiles.Battle) and option.style==profiles.TEAM


def confirmed(ctx):
    """检查本轮是否已经核实简化模式。配队轮切还须确认自动切人和自动大招已关闭。"""
    check=_cached(ctx)
    return check is not None and (not precise(ctx) or check.precision)


def remember(ctx, *, precision=False):
    """记录当前控制器核实的模式。仅同一绑定下已核实的配队开关可以在本轮继续复用。"""
    window=_identity(ctx)
    if window is None:
        reset_session(ctx)
        return
    previous=_cached(ctx)
    session=getattr(ctx,"energy_session",None)
    checked=precision or (previous is not None and previous.precision)
    ctx._combat_settings=_SettingsCheck(window,session,getattr(session,"key",None),checked)


def battle_header(page):
    """国服 PC 标题为小字号上下两行。战斗降到 0.61 分时额外要求同列的设置标题。"""
    if page.exact(("战斗",),HEADER):
        return True
    return bool(page.only(("设置",), (76, 31, 169, 65)) and
                sum(t.text == "战斗" and 83 <= t.x <= 169 and 67 <= t.y <= 100 and t.confidence>vision.PAGE_SCORE
                    for t in page.labels) == 1)


def mode_row(page):
    """从一帧文字中返回战斗设置行的当前模式标签。页面不明或候选冲突时返回空。"""
    try:
        page.safe()
    except RuntimeError:
        return None
    # 两种模式的下方开关不同，只看操作模式与同行的唯一名称。菜单展开时可能出现多个值。
    if not battle_header(page):
        return None
    row = page.only(ROWS, LEFT)
    if not row:
        return None
    values = [label for label in page.labels if label.text.endswith("模式")
              and RIGHT[0] <= label.x <= RIGHT[2] and RIGHT[1] <= label.y <= RIGHT[3]]
    # 即使另一候选分数低也拒绝。同行误差不超过 20 像素，远小于样本行距约 116 像素。
    current = page.only(MODES, RIGHT)
    if len(values) != 1 or not current or abs(row.y - current.y) > 20:
        return None
    return current


def decide(first, second, *, attempted=False):
    """比较相邻两帧。调用方传入本次任务是否已尝试过，返回建议，不授权点击或进本。"""
    previous, current = mode_row(first), mode_row(second)
    if not current or not current.near(previous):
        return "停止"
    if current.text == "简化模式":
        return "已切换到简化模式" if attempted else "保持简化模式"
    # 切换没有生效时终止，不能再发一次切换指令。
    return "停止" if attempted else "尝试选择简化模式"


def menu_option(page, previous, wanted="简化模式"):
    """核对展开菜单的当前项和目标项。仅返回指定的另一种模式，锁定或不明确时拒绝。"""
    page.safe()
    if page.has("未解锁", "无法切换", "不可用", "已锁定", "确认", "取消"):
        return None
    if not battle_header(page):
        return None
    row = page.only(ROWS, LEFT)
    if not row or abs(row.y - previous.y) > 20 or wanted not in MODES or previous.text == wanted:
        return None
    # 说明区域也有模式名，仅允许原选框相邻的右侧菜单，拒绝重复和低分的候选。
    labels = [t for t in page.labels if t.text in MODES and t.x >= RIGHT[0]]
    candidates = [t for t in labels if t.text == wanted]
    if len(candidates) != 1 or not any(previous.near(t) for t in labels):
        return None
    option = candidates[0]
    if row.text == "操作模式":
        # 实机展开菜单在当前行下保留两项，依次位于下方 88、162 像素，允许 16 像素浮动。
        ordered = sorted(labels, key=lambda item: item.y)
        if len(ordered) != 3 or not previous.near(ordered[0]):
            return None
        for item, name, dy in zip(ordered[1:], MODES, (88, 162)):
            if (item.text != name or abs(item.x-previous.x) > 18
                    or abs(item.y-previous.y-dy) > 16 or item.confidence < .65):
                return None
    # 间隔覆盖约半行至两行多，防止误认原行或相距过远的其他选项。
    if (option.confidence >= .65 and abs(option.x-previous.x) < 230
            and 40 <= abs(option.y-previous.y) <= 285 and 80 < option.y < 1050):
        return option
    return None


def ensure_simple(ctx):
    """供独立任务使用。仅尝试一次，返回面向用户的中文说明。"""
    # 用户显式点击切换时允许重新核对，不依赖本次运行的历史设置。
    reset_session(ctx)
    if _identity(ctx):
        # 明确请求单独检查时，从城市或菜单使用相同的快速设置流程，并顺路读取两个辅助项。
        # 已停在滚动过的设置页时则保留原按行识别和双帧判定。
        from devtools import panels,field
        page,frame=panels.start(ctx)
        if page.world() or page.main_menu():
            if page.world():
                menu=field.target(page,"menu",frame)
                if not menu or page.has("对话","交谈") or not panels.verify(ctx,frame,menu,"menu"):
                    raise RuntimeError("未核实打开设置的空闲画面，已停止")
                ctx.key("esc",.06)
            changed=panels.simple(ctx)
            return "已切换到简化模式，原为经典模式" if changed else "保持简化模式，没有更改设置"
        # 从红藤结算回城时，右下角键帽与动作名称可能连读。只在 F 和活动名完整的牌桌旁
        # 单独核验第二帧，不把这种特例推广为一般探索画面，也不按 F 再进一局。
        from devtools import affairs
        desk=affairs.target(page,"vine_open",frame)
        if desk and not page.has("结算","暂停","挑战中","放弃","确定"):
            epoch=ctx.focus_epoch
            for new_frame in vision.samples(ctx,observe_only=True):
                if epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
                    raise RuntimeError("核实牌桌期间切窗，原目标已失效")
                if not vision.clear_frame(new_frame):
                    continue
                try:
                    fresh=panels.scene(new_frame,gate=False)
                except vision.TimedOverlay:
                    continue
                if fresh.blocking_notice() or fresh.has("结算","暂停","挑战中","放弃","确定","确认","取消"):
                    raise RuntimeError("牌桌旁出现其他交互，未打开菜单")
                if (desk.near(affairs.target(fresh,"vine_open",new_frame))
                        and panels.verify(ctx,frame,desk,"menu",fresh=new_frame)):
                    break
            else:
                raise RuntimeError("多次未读清原牌桌旁的探索界面，未打开菜单")
            ctx.check()
            if epoch!=ctx.focus_epoch or ctx.focus_pending.is_set() or new_frame is not ctx._frame:
                raise RuntimeError("牌桌旁的探索界面发生变化，未打开菜单")
            ctx.key("esc",.06)
            changed=panels.simple(ctx)
            return "已切换到简化模式，原为经典模式" if changed else "保持简化模式，没有更改设置"
    changed=select_simple(ctx)
    remember(ctx)
    return "已切换到简化模式，原为经典模式" if changed else "保持简化模式，没有更改设置"


def select_simple(ctx):
    """从探索、菜单或战斗设置页确认简化模式，只有本次实际切换并复查成功才返回真。"""
    def observe(*,opened=None,attempted=False):
        """连续确认同一导航页或模式行。opened 为展开前的模式；切换后只看结果，不再次选项。"""
        first=None
        epoch=ctx.focus_epoch
        for frame in vision.pairs(ctx,pause=.15):
            if frame is None or epoch!=ctx.focus_epoch or ctx.frame_epoch!=epoch:
                epoch=ctx.focus_epoch
                first=None
                continue
            second=vision.recognized(frame).safe()
            if second.has("未解锁","无法切换","确认","取消"):
                raise RuntimeError("战斗设置出现其他提示，未继续选择")
            if first is not None:
                if opened is not None:
                    option=menu_option(second,opened)
                    valid=option and option.near(menu_option(first,opened))
                else:
                    valid=decide(first,second,attempted=attempted)!="停止"
                    if not attempted:
                        valid=valid or any(check(first) and check(second) for check in
                                           (vision.Page.world,vision.Page.main_menu,vision.Page.graphics))
                if valid:
                    ctx.check()
                    if epoch==ctx.focus_epoch and not ctx.focus_pending.is_set() and frame is ctx._frame:
                        return first,second,frame
                    first=None
                    continue
            first=second
        raise RuntimeError("战斗设置多次双帧核对仍未确认同一页面或操作模式，未重复操作")

    before, after, frame = observe()
    # 兼容从大世界或主菜单直接启动，每一段都要求连续两帧识别一致，最多经过三次导航。
    from devtools import field
    for check, action in ((vision.Page.world, "menu"), (vision.Page.main_menu, "settings"),
                          (vision.Page.graphics, "battle")):
        if check(before) and check(after):
            field.step(ctx, action)
            # 打开主菜单时卡片有淡入动画，过早读取首帧可能漏掉“阶段计划”。
            ctx.wait(1.6)
            before, after, frame = observe()
    choice = decide(before, after)
    if choice == "保持简化模式":
        return False
    if choice != "尝试选择简化模式" or after.has("未解锁", "无法切换", "确认", "取消"):
        raise RuntimeError("未找到稳定可用的操作模式选择行，未点击")
    previous = mode_row(after)
    vision.unchanged(ctx, frame, previous,progressive=True)
    ctx.click(previous.x, previous.y)
    ctx.wait(.55)

    before, after, frame = observe(opened=previous)
    option = menu_option(after, previous)
    if not option or not option.near(menu_option(before, previous)):
        raise RuntimeError("无法确认简化模式下拉选项，已停止，未点击选项")
    vision.unchanged(ctx, frame, option,progressive=True)
    ctx.click(option.x, option.y)
    ctx.wait(.75)

    before, after, _ = observe(attempted=True)
    result = decide(before, after, attempted=True)
    if result != "已切换到简化模式":
        raise RuntimeError("切换后未能确认简化模式，不重复操作，请检查设置")
    return True


def agree(readings):
    """将同一个开关的两次不同裁剪读数转为开、关或未知。"""
    # 本机 RapidOCR 的 decode 在分母多计一个补零项，单字最高约 0.5。
    # 暂用两次均达到 0.42 且一致作为离线报告标准，实机需另行校准。
    if len(readings) == 2 and all(t in ("开", "关") and s >= .42 for t, s in readings):
        if readings[0][0] == readings[1][0]:
            return readings[0][0]
    return "未知"


def read_switches(frame, page, current):
    """输入标准画面、文字页和已核对的模式标签，仅返回当前可见辅助项的读数。"""
    # 整页文字检测易漏掉单字。横向沿用模式值的中心，纵向由每行项目名确定。
    rows = []
    patches = []
    for name in SWITCHES:
        label = page.only((name,), LEFT)
        if label and label.y > current.y:
            rows.append(name)
            x, y = current.x, label.y
            # 公开图片中单字约 26 像素宽。分别留 9 和 13 像素余量，避开相邻箭头。
            for radius in (22, 26):
                patches.append(frame[y-radius:y+radius, x-radius:x+radius])
    if not patches:
        return {}
    readings, _ = vision.reader().text_recognizer(patches)
    return {name: agree(readings[2*i:2*i+2]) for i, name in enumerate(rows)}
