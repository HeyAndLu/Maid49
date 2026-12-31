"""红藤牌桌倍速。每轮只在首次完整牌桌上核对，同号连续牌局可复用。"""
import unicodedata
from modules.recovery import incidents, restart
from modules.vine import click_result, reading
from dataclasses import dataclass

from modules.control.vision import vision
from modules.vine import geometry
from modules.vine.strategy import vine_ui


@dataclass(frozen=True,repr=False)
class _SpeedTarget:
    """一次未发左键的原档、原回合和落点，不给其他牌桌操作借用。"""
    source:object
    bound:tuple
    state:object
    turn:tuple
    speed:float
    button:vision.Label


@dataclass(repr=False)
class _SpeedCheck:
    """保存本轮窗口和账号绑定，以及是否已核对、是否未读清、是否已给过一次教学后补读机会。"""
    key:tuple
    checked:bool=False
    unread:bool=False
    deferred:bool=False
    missed_hand:tuple|None=None


def reset(ctx):
    """清除当前控制器的倍速记录。断线后不能沿用上一次登录的动画设置。"""
    ctx._vine_speed_check=None


def _state(ctx):
    """按本轮窗口和已有的账号绑定返回检查状态，绑定不足时不得发出切速操作。"""
    game=getattr(ctx,"game",None)
    window=getattr(game,"pid",None),getattr(game,"hwnd",None)
    if not all(type(n) is int and n>0 for n in window):
        reset(ctx)
        return None
    # 普通局不额外读号。若本轮已为行程核账或构筑存档识别账号，身份变化后重新检查。
    session=getattr(ctx,"energy_session",None)
    book=getattr(ctx,"vine_book",None)
    key=(window,session,getattr(session,"key",None),getattr(book,"owner",None))
    state=getattr(ctx,"_vine_speed_check",None)
    if state is None or state.key!=key:
        state=ctx._vine_speed_check=_SpeedCheck(key)
    return state


def read(frame):
    """只读倍速的公共入口。"""
    return speed_target(frame)[0]


_SPEED_BOX=(191,50,219,68)
_SPEEDS={"1.0x":1,"1.5x":1.5,"2.0x":2}


def _speed_label(page):
    """在全局容差内取唯一、完整的实测角标。读数和落点来自同一文字框。"""
    if page is None:
        return None,None
    values=[]
    for label in page.labels:
        if not label.bounds or not geometry.inside(label,_SPEED_BOX):
            continue
        word=unicodedata.normalize("NFKC","".join(label.text.split())).lower().replace("×","x")
        # 同帧整页能读到 2.0x，局部可能漏掉小数点读成 20x。仅归并这个已达标的档位，不点切速。
        if word=="20x":
            word="2.0x"
        if word in _SPEEDS and vision.PAGE_SCORE<label.confidence<=1:
            values.append((_SPEEDS[word],label))
    if len(values)!=1:
        return None,None
    speed,label=values[0]
    return speed,vision.Label("倍速",label.x,label.y,label.confidence,bounds=label.bounds)


def speed_target(frame):
    """优先用本帧已有的完整读数。缺角标时再局部读一次，避免把同一小字反复裁切。"""
    if frame is None or frame.shape[:2]!=(1080,1920):
        return None,None
    speed,button=_speed_label(vision.frame_page(frame))
    if speed is not None:
        return speed,button
    return _speed_label(geometry.sections(frame,(_SPEED_BOX,)))


def _active(page):
    """仅接收普通牌桌，排除教学、结算、付费、换店和待确认操作。"""
    return (vine_ui.table_view(page) is not None and page.vine()
            and not page.has("点击","引导","结算","确认","取消","行程","桌边服务","领取",
                             "消耗","回合开始","放弃","重试","退出","竞秘成功"))


def prove_speed(ctx,frame):
    """出证及按前复核都从传入帧独立读同一回合与原档，返回仍在实测字框内的原点。"""
    from modules.vine.table import status, counters
    from modules.vine.strategy.table_fields import ChangingTable, ConflictingTable
    intent=vars(ctx).get("_vine_speed_target")
    if (not isinstance(intent,_SpeedTarget) or frame is None or ctx.task_id!="vine"
            or ctx.phase!="vine_hand" or intent.source is not ctx._frame or ctx.game is not intent.bound[0]
            or reading.scope(ctx)!=intent.bound or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set()
            or vars(ctx).get("_vine_speed_check") is not intent.state or intent.speed not in (1,1.5)
            or ctx.claim_attempted or vars(ctx).get("_payment") is not None
            or any(vars(ctx).get(k) is not None for k in ("_hand_step","_vine_submit","_vine_store","_vine_turn_target",
                                                           "_vine_panel_target"))):
        return None
    try:
        view=vision.recognized(frame)
        if view.blocking_notice() or not _active(view):
            ctx._watch.note_block("motion",frame,click=True,expected="牌局",sent_count=0)
            return None
        if status(counters(view,frame))!=intent.turn:
            ctx._watch.note_block("motion",frame,click=True,expected="牌局",sent_count=0)
            return None
        speed,current=speed_target(frame)
    except (ChangingTable,ConflictingTable,vine_ui.Moving) as exc:
        ctx._watch.note_block("motion",frame,exc,click=True,expected="牌局",sent_count=0)
        return None
    except Exception as exc:
        ctx._watch.note_block("exception",frame,exc,click=True,expected="牌局")
        raise
    old=intent.button
    if (speed==intent.speed and old.bounds and current and current.bounds
            and geometry.at_target(current,old.x,old.y) and _state(ctx) is intent.state):
        return old
    ctx._watch.note_block("motion",frame,click=True,expected="牌局",sent_count=0)
    return None


def after_guide(ctx):
    """仅释放被首次图文教学打断且从未点过的检查。已确认过二倍或已切速的窗口保持原样。"""
    state=_state(ctx)
    if state and state.checked and state.unread and not state.deferred:
        state.checked=state.unread=False
        state.deferred=True
        ctx.log("首次倍速核对被教学遮住，等牌桌恢复后再核实一次")


def ensure(ctx,page,frame):
    """首次完整牌桌核实二倍，返回是否因切速或新遮罩而需丢弃原图。"""
    state=_state(ctx)
    if state is None or state.checked:
        return False
    ctx.check()
    if not _active(page):
        return False
    from modules.control import screen_guard
    from modules.vine.table import status, counters
    from modules.vine.strategy.table_fields import ChangingTable, ConflictingTable
    original=status(page)
    if state.missed_hand==original:
        return False
    # 已读清的 2 倍速无需按按钮。用本手完整牌桌上唯一的倍速标志即可结束检查。
    if (_speed_label(page)[0]==2 and frame is ctx._frame
            and ctx.frame_epoch==ctx.focus_epoch and not page.blocking_notice() and not vine_ui.guide_topic(page)):
        state.checked=True
        state.unread=False
        ctx.log("本手已读到红藤 2 倍速，沿用当前设置")
        return False
    button=None
    measured=None

    def on_table(image):
        """仍在原回合才读角标。完整的新回合或已变分数不能当作角标漏读。"""
        nonlocal button,measured
        if _state(ctx) is not state:
            incidents.signal(ctx,"blocked",frame=image)
            raise RuntimeError("红藤窗口或账号发生变化，未继续切速")
        # require_view、普通导航首发和重定位可能传入同一张只读帧。只复用这次送达前的完整核验。
        if (measured and image is measured[0] and image is ctx._frame and not image.flags.writeable
                and ctx.frame_epoch==ctx.focus_epoch and not ctx.focus_pending.is_set()
                and ctx.game is measured[1][0] and reading.scope(ctx)==measured[1]):
            button=measured[3]
            return measured[2]
        measured=None
        view=vision.recognized(image).check_update()
        # 复核途中出现完整教学时不再取倍速落点，也不能把教学当成已切速的回执。
        if vine_ui.guide_topic(view) and vine_ui.guide(view,image):
            return None
        if view.blocking_notice():
            incidents.signal(ctx,"blocked",frame=image)
            raise RuntimeError("倍速核对时出现未确认的提示")
        if not _active(view):
            return None
        try:
            actual=status(counters(view,image))
        except (ChangingTable,ConflictingTable,vine_ui.Moving) as exc:
            # 倍速核对中的单帧读数冲突不代表换局。已发切速仍由普通导航回读，不能另发。
            incidents.signal(ctx,"read",frame=image,error=exc,expected="牌局")
            return None
        if actual!=original:
            restart.fail(ctx,"wrong_view",frame=image,expected="牌局")
        speed,button=speed_target(image)
        if speed and button:
            measured=image,reading.scope(ctx),speed,button
        return speed

    # 允许 1→2 或 1→1.5→2，每个新档位重新取得一组连续证据。读不清时保留当前速度。
    state.checked=True
    confirmed=None
    for change in range(2):
        check=reading.Step(ctx)
        for image in check.frames(initial=frame):
            if image is None:
                continue
            view=vision.recognized(image)
            if vine_ui.guide_topic(view):
                # 先排除真实风险。读到商店背景或过场同样要退回主流程重新判页。
                vine_ui.table_view(view)
                if not change:
                    state.unread=True
                    after_guide(ctx)
                return True
            value=on_table(image)
            if not value:
                # 倍速只是动画偏好。留首个缺字画面，下一手用自然出现的新帧重读，不为角标阻塞出牌。
                if not state.unread:
                    incidents.signal(ctx,"read",frame=image,expected="牌局",marker_found=False,
                                     region_x=191,region_y=50,region_w=28,region_h=18)
                    ctx.log("倍速角标暂未读清，保持原速出牌，下一手再看")
                state.checked=False
                state.unread=True
                state.missed_hand=original
                return bool(change or image is not frame or not check.check())
            if confirmed is not None and value!=confirmed:
                incidents.signal(ctx,"unstable",frame=image)
                return True
            if value==2:
                state.unread=False
                ctx.log("本次运行已核实红藤 2 倍速，后续牌局直接复用")
                return bool(change or image is not frame or not check.check())
            # 同一手的清楚读数已足够设置意图，临按守卫会在真实新帧上检查回合与原档。
            if image is ctx._frame and button and check.check():
                break
        else:
            if not change:
                state.checked=False
                state.unread=True
                state.missed_hand=original
            ctx.log("本次未读清红藤倍速，保持当前速度继续")
            return True

        def inspect(image):
            nonlocal confirmed
            now=on_table(image)
            if now and now>value:
                if confirmed is not None and confirmed!=now:
                    restart.fail(ctx,"unstable",frame=image,expected="牌局")
                confirmed=now
                return True
            return button if now==value else None

        def send(image,control):
            # 两次发送机会都独立建立凭据。补点只可来自 ordinary 对公共 retry_once 的一次批准。
            if image is not ctx._frame or on_table(image)!=value or not button:
                raise screen_guard.NavChanged("倍速或牌桌已变化，未点击旧角标")
            target=button
            ctx._vine_speed_target=_SpeedTarget(image,reading.scope(ctx),state,original,value,target)
            try:
                click_result.once(ctx,target.x,target.y)
            finally:
                ctx._vine_speed_target=None
            return True

        confirmed=None
        bound=reading.scope(ctx)
        try:
            if not click_result.ordinary(ctx,button,"select",inspect,send,playing=True):
                return True
        except screen_guard.NavChanged as exc:
            if not click_result.unsent(ctx,bound):
                raise
            # 普通重定位已用完且这一次确未发送。放弃旧帧，下一手只按新读到的实际档位判断。
            incidents.signal(ctx,"motion",frame=ctx._frame,error=exc,expected="牌局",sent_count=0)
            state.checked=False
            state.unread=True
            state.missed_hand=original
            return True
        frame=ctx._frame
        if confirmed==2:
            ctx.log("已回读红藤 2 倍速")
            return True
        if confirmed!=1.5:
            restart.fail(ctx,"unstable",frame=frame,expected="牌局")
    return True
