"""战斗设置识别与单次切换。只有显式传入可写控制器的 ensure_simple 可以点击。"""
from modules.recovery import clicks, incidents, retrying
from contextlib import contextmanager
from dataclasses import dataclass
import math

from modules.control.vision import position, vision

# 以 1920×1080 为基准。公开设置页左列约在 x=240，右列约在 x=1600。
# 仅限制分栏，纵向跟随“操作模式选择”滚动，避开上方图文介绍中的重复模式名。
HEADER = (0, 0, 500, 230)
LEFT = (65, 150, 780, 1050)
RIGHT = (1200, 150, 1880, 1050)
MODES = ("经典模式", "简化模式")
# 国服 PC 1.0.0.31 是四字标签，早期公开截图是六字标签。
ROWS = ("操作模式", "操作模式选择")
SWITCHES = ("辅助化解", "进攻辅助", "自动释放处决", "自动释放大招", "自动释放切人")

# 仅供公共识字在同一小框中纠正缺字。两个模式同时登记，不能只拿期望值校对。
vision.ocr_review.register_terms((*MODES,*SWITCHES))
# 补读接口的 minimum 含等号。恰好 60 分仍需补读，不能把高于 60 的读数再卡到 61 或 65。
TEXT_MIN=math.nextafter(vision.PAGE_SCORE,1.)


def local_text(frame,names,region,*,exact_only=False):
    """只查本模块已核版式的普通文字。保留弱同名冲突，点击仍由调用方核同一行和真实边界。"""
    labels=vision.measured_labels(frame,region)
    hits=[item for item in labels if item.text in names]
    if len(hits)==1 and not vision.PAGE_SCORE<hits[0].confidence<=1:
        # 已看到具体的模式或状态时，不允许用另一个可选值替换它。
        hits=[vision.ocr_review.measured(frame,hits[0],(hits[0].text,),TEXT_MIN)]
    elif not hits and not exact_only:
        # measured 只对字形接近且有实测框的项复读，最终仍须读出完整原文。
        for item in labels:
            checked=vision.ocr_review.measured(frame,item,names,TEXT_MIN)
            if checked.text in names:
                hits.append(checked)
    if len(hits)!=1 or not vision.PAGE_SCORE<hits[0].confidence<=1:
        return None
    x,y,r,b=hits[0].bounds
    left,top,right,bottom=vision.text_area(region)
    return hits[0] if left<x<r<right and top<y<b<bottom else None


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


@contextmanager
def report_failures(ctx):
    """在原步骤撤销前向公共层交故障。保留原异常给上层判路，不重取图、不重发。"""
    from modules.control import desktop
    from modules.recovery import restart
    try:
        yield
    except (desktop.Stopped,desktop.Obscured,desktop.FocusChange,desktop.InputPending,restart.PlayError):
        # 急停和接管优先松手。玩法已确认的错误由 restart.fail 在抛出时提交。
        raise
    except Exception as error:
        # 临按的首张拒绝图由输入看护提交，不能用业务图替换。其余只取同一阶段和送达号的原帧。
        if not getattr(error,"_maid_scene_token",None):
            incidents.signal(ctx,"exception",error=error,can_repeat=False)
        raise


class ReadScope:
    """只保留本步来处、账号对象和送达次序，不保存画面或输入许可。"""

    def __init__(self,ctx):
        self.game,self.epoch=ctx.game,ctx.focus_epoch
        self.task,self.phase,self.sent=ctx.task_id,ctx.phase,ctx.delivered
        self.owner=getattr(ctx,"energy_session",None)
        self.account=getattr(self.owner,"key",None)

    def moved(self,ctx):
        return ctx.game is not self.game or ctx.focus_epoch!=self.epoch

    def check(self,ctx,frame=None,*,sent=None):
        """纯平移只允许在原窗取得新帧后重认。禁止把原图混入新代次或继承旧落点。"""
        if (ctx.focus_pending.is_set() or ctx.phase!=self.phase or ctx.task_id!=self.task
                or ctx.delivered!=(self.sent if sent is None else sent)
                or getattr(ctx,"energy_session",None) is not self.owner
                or getattr(self.owner,"key",None)!=self.account or _identity(ctx) is None):
            raise retrying.FrameChanged("战斗核对期间账号、步骤或送达顺序变化")
        if self.moved(ctx):
            # 未取新图时只能判断下一次观察能否继续，绝不能凭它确认输入或沿用任何旧图。
            verify=ctx.same_read_scope if frame is None else ctx.same_window_after_shift
            if not verify(self.game,self.epoch):
                raise retrying.FrameChanged("原窗口连续性不明，未沿用旧画面或动作")
        if frame is not None and (frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch):
            raise retrying.FrameChanged("战斗核对画面已失效，未使用旧帧")


def reset_session(ctx):
    """清除当前控制器的战斗设置，断线后或玩家主动检查时必须从头核对。"""
    ctx._combat_settings=None
    if "_precision_exit" in vars(ctx):
        ctx._precision_exit=None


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
    from modules.combat import profiles
    option=getattr(ctx,"battle",None)
    return isinstance(option,profiles.Battle) and option.style==profiles.TEAM


def confirmed(ctx):
    """检查本轮是否已经核实简化模式。配队轮切还须确认自动切人和自动大招已关闭。"""
    check=_cached(ctx)
    return check is not None and (not precise(ctx) or check.precision)


def remember(ctx, *, precision=False):
    """记录当前控制器核实的模式。仅同一绑定下已核实的配队开关可以在本轮继续复用。"""
    if "_precision_exit" in vars(ctx):
        ctx._precision_exit=None
    window=_identity(ctx)
    if window is None:
        reset_session(ctx)
        return
    previous=_cached(ctx)
    session=getattr(ctx,"energy_session",None)
    checked=precision or (previous is not None and previous.precision)
    ctx._combat_settings=_SettingsCheck(window,session,getattr(session,"key",None),checked)


def battle_header(page):
    """普通战斗标题沿用公共页名门槛。多项时只用同列设置标题和下一行互证。"""
    if page.exact(("战斗",),HEADER):
        return True
    settings=page.only(("设置",),(76,31,169,65))
    weak=[t for t in page.labels if t.text=="战斗" and vision.literal_score(t.text,t.confidence)
          and position.inside(t.x,t.y,(83,67,169,100))]
    if not settings or len(weak)!=1:
        return False
    title=weak[0]
    if settings.bounds and title.bounds:
        # 同列两行按实际文字的水平重叠消歧，只有固定采样时才参考原图的标题间距。
        return (settings.y<title.y and settings.bounds[3]<=title.bounds[1]
                and max(settings.bounds[0],title.bounds[0])<min(settings.bounds[2],title.bounds[2]))
    return bool(0<title.y-settings.y<90 and abs(settings.x-title.x)<100)


def _row_label(page):
    labels=[v for v in page.labels if position.inside(v.x,v.y,LEFT)
            and vision.page_word(v.text,v.confidence,ROWS)]
    if len(labels)!=1:
        return None
    return page.only(ROWS,LEFT)


def _same_line(a,b):
    """两列按同一行核实。原设置行距约 97，展开后最短 74，不能把相邻选项当作原行。"""
    if not a or not b:
        return False
    if a.sample and b.bounds:
        return a.sample[1]<=b.y<a.sample[3] or abs(a.y-b.y)<37
    if b.sample and a.bounds:
        return b.sample[1]<=a.y<b.sample[3] or abs(a.y-b.y)<37
    if a.bounds and b.bounds:
        top,bottom=max(a.bounds[1],b.bounds[1]),min(a.bounds[3],b.bounds[3])
        if 2*(bottom-top)>=min(a.bounds[3]-a.bounds[1],b.bounds[3]-b.bounds[1]):
            return True
    return abs(a.y-b.y)<37


def mode_row(page):
    """从一帧文字中返回战斗设置行的当前模式标签。页面不明或候选冲突时返回空。"""
    # 登录、付费和更新保护须传给实际入口，不能被操作模式缺字的重读吞掉。
    page.safe()
    # 两种模式的下方开关不同，只看操作模式与同行的唯一名称。菜单展开时可能出现多个值。
    if not battle_header(page):
        return None
    row = _row_label(page)
    if not row:
        return None
    values = [label for label in page.labels if label.text.endswith("模式")
              and position.inside(label.x,label.y,RIGHT)
              and (label.text in MODES or _same_line(row,label))]
    # 即使另一候选分数低也拒绝。两列分别在扩展区查找，再按同行关系核对。
    if len(values)!=1:
        return None
    current=values[0]
    # MODES 是本页读数，不是全局页名。已核战斗标题、操作模式和同行唯一值，不再经 only 提高门槛。
    if (current.text not in MODES or not vision.PAGE_SCORE<current.confidence<=1
            or not _same_line(row,current)):
        return None
    return current


def same_mode_row(previous,current,*,changed=False):
    """比较已经核过标题、左列和唯一右值的模式行。只认同一栏的同行，不提供点击坐标。"""
    if not previous or not current or previous.text not in MODES or current.text not in MODES:
        return False
    if changed:
        if (previous.text,current.text)!=MODES:
            return False
    elif previous.text!=current.text:
        return False
    # 每帧先独立确认左栏和唯一右值，两张图可以在允许范围的相反两端。点击只用新图。
    return all(position.inside(label.x,label.y,RIGHT) for label in (previous,current))


def decide(first, second, *, attempted=False):
    """比较相邻两帧。调用方传入本次任务是否已尝试过，返回建议，不授权点击或进本。"""
    previous, current = mode_row(first), mode_row(second)
    if not same_mode_row(previous,current):
        return "停止"
    if current.text == "简化模式":
        return "已切换到简化模式" if attempted else "保持简化模式"
    # 只有新模式可以判成功。旧值不证明选项还在，更不能直接授权补点。
    return "停止" if attempted else "尝试选择简化模式"


def expanded_mode(page):
    """识别选项展开时的同一模式行，只返回明确的简化模式，不把两次经典模式当作两个入口。"""
    row=_row_label(page)
    if not row or not battle_header(page):
        return None
    parents=[t for t in page.labels if t.text=="经典模式" and t.bounds
             and position.inside(t.x,t.y,RIGHT) and _same_line(row,t)]
    return menu_option(page,parents[0]) if len(parents)==1 else None


def menu_option(page, previous, wanted="简化模式"):
    """核对展开菜单的当前项和目标项。仅返回指定的另一种模式，锁定或不明确时拒绝。"""
    page.safe()
    if page.has("未解锁", "无法切换", "不可用", "已锁定", "确认", "取消"):
        return None
    if not battle_header(page):
        return None
    row = _row_label(page)
    if not row or not previous or wanted not in MODES or previous.text==wanted:
        return None
    # 先在当前帧找到左列对应的原行，再按该行测量菜单间距。固定框中心只供认行。
    labels=[t for t in page.labels if t.text in MODES and position.inside(t.x,t.y,RIGHT)]
    originals=[t for t in labels if t.text==previous.text and _same_line(row,t)]
    candidates=[t for t in labels if t.text==wanted]
    if len(originals)!=1 or len(candidates)!=1 or not same_mode_row(previous,originals[0]):
        return None
    anchor=originals[0]
    option=candidates[0]
    if row.text=="操作模式":
        # 实测下方两项依次距原行 88、162 像素。只允许影像中同列、顺序一致的完整菜单。
        ordered=sorted(labels,key=lambda item:item.y)
        if len(ordered)!=3 or ordered[0] is not anchor:
            return None
        # 两行必须属于同一个展开栏。按实际字框宽度和菜单项间隔验证，不比较旧帧的中心。
        first,second=ordered[1:]
        if (first.text,second.text)!=MODES or not all(vision.PAGE_SCORE<t.confidence<=1 for t in ordered):
            return None
        if not (48<=first.y-anchor.y<=128 and 42<=second.y-first.y<=112):
            return None
        for item in (first,second):
            if not item.bounds or not anchor.bounds:
                return None
            if min(item.bounds[2],anchor.bounds[2])<=max(item.bounds[0],anchor.bounds[0]):
                return None
    if (vision.PAGE_SCORE<option.confidence<=1 and vision.PAGE_SCORE<anchor.confidence<=1
            and option.bounds and anchor.bounds
            and abs(option.x-anchor.x)<230 and 40<=abs(option.y-anchor.y)<=285):
        return option
    return None


def ensure_simple(ctx):
    """供独立任务核对简化模式，只有完整的原控件证据可以申请一次补点。"""
    with report_failures(ctx):
        return _ensure_simple(ctx)


def _ensure_simple(ctx):
    # 用户显式点击切换时允许重新核对，不依赖本次运行的历史设置。
    reset_session(ctx)
    if _identity(ctx):
        # 明确请求单独检查时，从城市或菜单使用相同的快速设置流程，并顺路读取两个辅助项。
        # 已停在滚动过的设置页时则保留原按行识别和双帧判定。
        from modules.session.navigation import panels, field
        page,frame=panels.start(ctx)
        if page.world() or page.main_menu():
            if page.world():
                menu=None
                def idle(image):
                    nonlocal menu
                    view=vision.clear_navigation(panels.scene(image,gate=False))
                    if view.conversation_prompt() or view.has("挑战中","暂停中","放弃","确认","取消") or view.battle_objective():
                        raise RuntimeError("探索界面仍有交互，未打开设置")
                    menu=field.target(view,"menu",image) if view.world() else None
                    return menu

                if page.conversation_prompt():
                    incidents.signal(ctx,"blocked",frame=frame)
                    raise RuntimeError("探索界面存在对话，未打开设置")
                frame=retrying.require_view(ctx,idle,"设置前的探索快捷栏",initial=frame)
                if not panels.verify(ctx,frame,menu,"menu"):
                    incidents.signal(ctx,"wrong_view",frame=ctx._frame)
                    raise RuntimeError("未核实打开设置的空闲画面，已停止")
                ctx.key("esc",.06)
            changed=panels.simple(ctx)
            return "已切换到简化模式，原为经典模式" if changed else "保持简化模式，没有更改设置"
        # 从红藤结算回城时，右下角键帽与动作名称可能连读。只在 F 和活动名完整的牌桌旁
        # 单独核验第二帧，不把这种特例推广为一般探索画面，也不按 F 再进一局。
        from modules.session.navigation import affairs
        desk=affairs.target(page,"vine_open",frame)
        if desk and not page.has("结算","暂停","挑战中","放弃","确定"):
            scope=ReadScope(ctx)
            epoch=scope.epoch
            for new_frame in retrying.samples(ctx,observe_only=True):
                if not vision.clear_frame(new_frame):
                    continue
                scope.check(ctx,new_frame)
                try:
                    fresh=panels.scene(new_frame,gate=False)
                except vision.TimedOverlay as error:
                    incidents.signal(ctx,"read",frame=new_frame,error=error)
                    continue
                if fresh.blocking_notice() or fresh.has("结算","暂停","挑战中","放弃","确定","确认","取消"):
                    incidents.signal(ctx,"blocked",frame=new_frame)
                    raise RuntimeError("牌桌旁出现其他交互，未打开菜单")
                # 这里只打开菜单。两帧均由活动入口核实唯一交互行、F 键及双框牌桌名。
                fresh_desk=affairs.target(fresh,"vine_open",new_frame)
                if epoch!=ctx.focus_epoch or desk is None:
                    # 平移后两帧都要重认牌桌。旧帧不再参与快捷栏验证。
                    epoch=ctx.focus_epoch
                    frame,desk=new_frame,fresh_desk
                    continue
                if (fresh_desk and desk.text in affairs.VINE_NAMES and fresh_desk.text in affairs.VINE_NAMES
                        and panels.verify(ctx,frame,fresh_desk,"menu",fresh=new_frame)):
                    ctx.check()
                    if epoch!=ctx.focus_epoch:
                        desk=None
                        continue
                    scope.check(ctx,new_frame)
                    break
            else:
                incidents.signal(ctx,"timeout")
                raise RuntimeError("多次未读清原牌桌旁的探索界面，未打开菜单")
            ctx.key("esc",.06)
            changed=panels.simple(ctx)
            return "已切换到简化模式，原为经典模式" if changed else "保持简化模式，没有更改设置"
    changed=select_simple(ctx)
    remember(ctx)
    return "已切换到简化模式，原为经典模式" if changed else "保持简化模式，没有更改设置"


def send_current(ctx,issue,*,relocate=True):
    """只处理看护明确撤销的首次按下。定位缺字、临按移动与控制器内部重建共用五轮预算。"""
    from modules.control.evidence import FrameUnclear,NavChanged
    scope=ReadScope(ctx)
    outer=vars(ctx).get("_read_budget")
    budget=outer if outer is not None else [0]
    ctx._read_budget=budget
    try:
        for _ in range(retrying.MAX_RETRIES+1):
            ctx.check()
            scope.check(ctx)
            if not relocate and scope.moved(ctx):
                raise retrying.FrameChanged("补点许可已因移动作废，未再次按下")
            previous=vars(ctx).get("_last_click")
            try:
                return issue()
            except (NavChanged,FrameUnclear,retrying.FrameChanged) as error:
                action=vars(ctx).get("_last_click")
                if action is previous:
                    incidents.signal(ctx,"motion",error=error,can_repeat=False)
                    raise
                clicks.failed(ctx,"motion",error=error,can_repeat=False)
                # 仅当前点击凭据可证明没有送达。普通补点已领过资格也不得在此重建成另一击。
                if (not relocate or not clicks.unsent(ctx,action)
                        or action.before!=scope.sent or action.phase!=scope.phase or action.task!=scope.task
                        or not clicks.navigation_clear(ctx)):
                    raise
                # 只恢复明确未发的意图。下一轮从原业务重新认页、找同一目标、申请全新临按证明。
                scope.check(ctx)
                if not retrying.wait_retry(ctx,budget[0]+1,deadline=ctx.end,report=False):
                    raise
        raise retrying.FrameChanged("原目标定位额度已用尽，未发出点击")
    finally:
        ctx._read_budget=outer


def click_result(ctx,kind,send,read):
    """一次普通设置或搭档入口。read 返回结果及其判定帧，只有原控件稳定未变才返回空结果。"""
    scope=ReadScope(ctx)
    sent=scope.sent

    def check():
        ctx.check()
        scope.check(ctx,sent=sent)

    phase=ctx.phase
    ticket=None
    for attempt in (1,2):
        previous=vars(ctx).get("_last_click")
        failure="blocked"
        try:
            check()
            if attempt==2 and (ctx.phase!=phase or not ticket or ticket is not vars(ctx).get("_last_click")
                               or not ticket.requested):
                raise RuntimeError("补点前阶段或原操作已变，已停止")
            late=send_current(ctx,lambda:send(check),relocate=attempt==1)
            if late is not None:
                # 只接已发原击的迟到结果。用户手动换页或首次未发不能冒充操作成功。
                value,frame=late
                check()
                scope.check(ctx,frame,sent=sent)
                if (attempt!=2 or value is None or ticket is not vars(ctx).get("_last_click")
                        or not ticket.requested or not clicks.confirm(ctx,frame=frame)):
                    raise retrying.FrameChanged("原目标已变化，未向新页补点")
                return value
            phase=ctx.phase
            sent+=1
            check()
            failure="wrong_view"
            value,frame=read()
            failure="unstable"
            check()
            if frame is None or frame is not ctx._frame or ctx.phase!=phase:
                raise RuntimeError("点击结果缺少原窗口的新画面")
            scope.check(ctx,frame,sent=sent)
            if value is not None:
                if not clicks.confirm(ctx,frame=frame):
                    raise RuntimeError("新画面与本次点击不匹配，已停止")
                return value
        except Exception as error:
            # 只登记本次失败。急停、遮挡、登录、保护拒绝等保持原异常并原样上抛。
            if ticket or previous is not vars(ctx).get("_last_click"):
                clicks.failed(ctx,failure,frame=getattr(ctx,"_frame",None),error=error)
            else:
                # 业务检查在登记首击前失败，不能把上一动作标成失败或改写它的尝试次数。
                incidents.signal(ctx,failure,frame=getattr(ctx,"_frame",None),error=error)
            if ticket and ticket is vars(ctx).get("_last_click") and ticket.requested:
                clicks.cancel_retry(ctx)
            raise
        ticket=vars(ctx).get("_last_click")
        if (attempt==2 or not ticket or ticket.epoch!=ctx.focus_epoch or ticket.game is not ctx.game):
            # 平移前的送达记录可以核实成功，但原页图和补点资格不得延续。
            clicks.failed(ctx,"same_page",frame=frame,same_page=True,can_repeat=False)
            break
        # 只有连续多帧已核实原控件可用且原值不变，才会到达这里。授权后重新走原控制器。
        try:
            allowed=clicks.retry_once(ctx,frame,kind=kind,same_page=True,same_target=True,unchanged=True)
        except Exception as error:
            clicks.failed(ctx,"blocked",frame=frame,error=error)
            raise
        if allowed is not True:
            # 公共层负责记录原页判定并保留拒绝原因，禁止换阶段或绕开保护申请第二次。
            break
    raise RuntimeError("原控件仍未生效，已停止本次操作")


def read_transition(ctx,identify,delay,*,regions,ready=None):
    """结果有据即交接。早期动画缺字不作未生效证明，补点前须有末两张原控件及整页复核。"""
    scope=ReadScope(ctx)
    ctx.wait(delay)
    first=retrying.after_fade(ctx,ready=ready,seconds=2.6 if ready else 1.65)
    last=None
    stable=False
    for number,frame in enumerate(retrying.samples(ctx,initial=first,observe_only=True,deadline=ctx.end)):
        stable=False
        if frame is None:
            last=None
            continue
        scope.check(ctx,frame)
        try:
            page=vision.clear_navigation(vision.sections(frame,regions))
            if page.has("未解锁","无法切换","确认","取消","不可用","已锁定","确定","放弃"):
                raise RuntimeError("出现其他提示，原控件已失效")
            state=identify(page,frame)
        except vision.TimedOverlay as error:
            last=None
            clicks.failed(ctx,"read",frame=frame,error=error)
            continue
        ctx.check()
        if frame is not ctx._frame and scope.moved(ctx):
            last=None
            continue
        scope.check(ctx,frame)
        if state is True:
            return (page,frame),frame
        if state is False:
            if last is None:
                clicks.failed(ctx,"same_page",frame=frame,same_page=True,target_same=True,can_repeat=False)
            stable=last is not None and last is not frame
            last=frame
        else:
            last=None
            clicks.failed(ctx,"read",frame=frame)
    # 保留完整的迟到观察期。中途时限或预算用尽不发补点，跨代次也不能沿用。
    if stable and number==retrying.MAX_RETRIES and not scope.moved(ctx):
        # 补点还须用同一帧整页核实无异地同名项、无新弹窗。少任一证据即放弃资格。
        page=vision.clear_navigation(vision.recognized(frame))
        if not page.has("确认","取消","不可用","已锁定","未解锁","无法切换") and identify(page,frame) is False:
            return None,frame
    raise RuntimeError("点击后未确认目标页或原控件，已停止")


def select_simple(ctx):
    """从探索、菜单或战斗设置页确认简化模式，只有本次实际切换并复查成功才返回真。"""
    from modules.session.navigation import field, panels

    def observe(*,leaving_world=False):
        """导航只需一帧完整页证据，实际发送前仍重新获取按钮并核对。"""
        for image in retrying.samples(ctx,observe_only=True,deadline=ctx.end):
            if image is None:
                continue
            try:
                page=vision.clear_navigation(vision.recognized(image))
            except vision.TimedOverlay as error:
                incidents.signal(ctx,"read",frame=image,error=error)
                continue
            if page.has("未解锁","无法切换","确认","取消"):
                incidents.signal(ctx,"blocked",frame=image)
                raise RuntimeError("战斗设置出现其他提示，未继续选择")
            if (page.world() and not leaving_world) or page.main_menu() or page.graphics() or mode_row(page):
                ctx.check()
                if image is ctx._frame and ctx.frame_epoch==ctx.focus_epoch and not ctx.focus_pending.is_set():
                    return page,image
        incidents.signal(ctx,"timeout")
        raise RuntimeError("未确认设置入口或操作模式，未继续输入")

    after,frame=observe()
    if after.world():
        field.step(ctx,"menu")
        # 只在仍是探索页时等菜单，不为已出现的设置入口固定等待 1.6 秒。
        after,frame=observe(leaving_world=True)

    if after.main_menu() or after.graphics():
        # 与日常入口共用导航的真实齿轮、局部战斗页签、原页补点和结果收据。
        # 此处不要在外层再套一次 click_result，否则同一击会申请两次额度。
        if after.main_menu():
            panels.wait_click(ctx,"settings")
        panels.wait_click(ctx,"battle")
        after,frame=panels.wait_page(ctx,mode_row,"操作模式",region="mode")
    previous=mode_row(after)
    if not previous or after.has("未解锁","无法切换","确认","取消"):
        incidents.signal(ctx,"wrong_view",frame=frame)
        raise RuntimeError("未找到唯一可用的操作模式行，未点击")
    if previous.text=="简化模式":
        return False
    ctx.phase="battle"

    def switch(option=None):
        """只对原行或原菜单的同名选项申请补点。收起后仍是旧值则结果不清。"""
        target=option or previous
        def identify(page,image):
            if page.has("未解锁","无法切换","确认","取消","不可用","已锁定"):
                raise RuntimeError("操作模式存在锁定或其他提示，已停止")
            current=mode_row(page)
            opened=menu_option(page,previous)
            if option is None and opened:
                # 展开后右列有三个模式名，mode_row 要求唯一值，此时必须依靠展开版式。
                return True
            entries=[label for label in page.labels if position.inside(label.x,label.y,RIGHT) and label.text in MODES]
            if option is not None and not opened and len(entries)==1 and current and current.text==MODES[1]:
                return True if same_mode_row(previous,current,changed=True) else None
            if option is not None:
                return False if same_mode_row(option,opened) else None
            # 展开动画中可能仍能看到旧模式。右列必须只有原行一项，且按钮仍在原位。
            return False if len(entries)==1 and same_mode_row(previous,current) else None

        def send(check):
            latest=state=None
            def same(image):
                nonlocal latest,state
                latest=vision.clear_navigation(vision.recognized(image))
                state=identify(latest,image)
                return state is not None
            # 临按前只以本帧实测目标签发。若原击刚刚生效，将目标页交回原回执。
            fresh=retrying.require_view(ctx,same,"原操作模式及同列菜单项")
            check()
            if fresh is not ctx._frame:
                raise retrying.FrameChanged("设置定位画面已失效，未发送")
            if state is True:
                return (latest,fresh),fresh
            button=menu_option(latest,previous) if option is not None else mode_row(latest)
            if not same_mode_row(target,button) or not button.bounds or state is not False:
                raise RuntimeError("操作模式临按目标已变，未发送")
            if option is None:
                # 仅已核实的经典模式原行具备普通展开资格。切换选项不继承此凭据。
                with clicks.mode_row(ctx,button):
                    ctx.click(button.x,button.y)
            else:
                ctx.click(button.x,button.y)

        # 标题、左侧名称、右侧模式与中央弹窗。展开时必须同时看见原行和下方选项。
        zones=tuple(vision.text_area(box) for box in ((0,0,LEFT[2],LEFT[3]),RIGHT,(465,270,1199,858)))
        return click_result(ctx,"select" if option else "open",send,
                            lambda:read_transition(ctx,identify,.75 if option else .55,regions=zones))

    after,frame=switch()
    option=menu_option(after,previous)
    if not option:
        incidents.signal(ctx,"unstable",frame=frame)
        raise RuntimeError("无法确认简化模式下拉选项，未点击选项")
    switch(option)
    return True


def agree(readings):
    """将同一个开关的两次不同裁剪读数转为开、关或未知。"""
    # 本机 RapidOCR 的 decode 在分母多计一个补零项，单字最高约 0.5。
    # 暂用两次均达到 0.42 且一致作为离线报告标准，实机需另行校准。
    if readings is not None and len(readings) == 2 and all(t in ("开", "关") and s >= .42 for t, s in readings):
        if readings[0][0] == readings[1][0]:
            return readings[0][0]
    return "未知"


def read_switches(frame, page, current):
    """输入标准画面、文字页和已核对的模式标签，仅返回当前可见辅助项的读数。"""
    from modules.combat import precision
    gray=precision._surface(frame)
    # 模式值只提供列提示。辅助项与可点击项共用字形和所属行核对，这里不给出任何动作凭据。
    if not current or not current.bounds:
        current=local_text(frame,MODES,(1550,370,1710,570))
    if not current:
        return {}
    result={}
    for name in SWITCHES:
        matches=[t for t in page.labels if t.text==name and position.inside(t.x,t.y,LEFT)]
        if len(matches)>1:
            continue
        label=matches[0] if matches else None
        if not label or not label.bounds or not vision.PAGE_SCORE<label.confidence<=1:
            label=local_text(frame,(name,),(65,150,780,1035))
        if not label or label.y<=current.y:
            continue
        x,y=current.x,label.y
        # 列提示出边时仍以左名和实测笔画复核，words_at 对越界取景只返回空读数。
        pair=vision.words_at(frame,(x-22,y-22,x+22,y+22),(x-26,y-26,x+26,y+26))
        known={word for word,q in pair if word in ("开","关") and q>=.42}
        hit=precision._glyph(frame,gray,x,y,agree(pair)) if len(known)<=1 else None
        result[name]=hit[0] if hit and (not known or hit[0] in known) else "未知"
    return result
