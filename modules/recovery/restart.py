"""独立玩法统一退出重开及获准的同号旅馆旧档结束。绝不重启客户端或重派整项任务。"""
from dataclasses import dataclass,field,replace
import time

from modules.recovery import clicks,incidents,run_trace

# 自动推关只重开本次新开的明确战败局。无法接手的同号旧档由 retire_hotel 独立核实。
HOTEL_RESTART=True
# 仅表示已核实失败并退出。调用方须将此专用标志转成未达标，不可当作通关或付款。
CLOSED_FAILURE=object()


class OriginalReward(RuntimeError):
    """普通副本退出途中已接回原场。单场只到达，连刷只打开报价，均不代表领取或结账。"""

    def __init__(self,ctx,result):
        super().__init__(result)
        self.owner=vars(ctx).get("_round_owner")
        self.panel=vars(ctx).get("_reward_panel")
        self.action=vars(ctx).get("_last_click")
        self.result=result


class PlayError(RuntimeError):
    """已经过玩法判据确认的本局错误。通用异常、输入保护和不明消费均没有重开资格。"""
    code=""
    round_token=None
    pending=False
    delivery_unknown=False


def note_pending(owner,error):
    """把明确的在途判定传给同一异常的外层，不把业务状态寄托在日志是否启用上。"""
    if isinstance(error,PlayError):
        error.pending=True
    elif isinstance(owner,_Bound):
        try:
            error._maid_pending_round=owner.token
        except (AttributeError,TypeError):
            # 第三方异常拒绝自定义属性时不把它转换成可重开的玩法错误。
            raise error


def fail(ctx,code,*,frame=None,error=None,**values):
    """在玩法第一次判断本局错误的那一行调用。先留判定帧，再向本局外层交还控制。"""
    from modules.control import desktop
    from modules.control.vision import vision
    stopped=incidents.stopping(error)
    if stopped is not None:
        raise stopped
    ctx._check_stop()
    if type(code) is not str or code not in incidents.REASONS:
        incidents.signal(ctx,"exception",frame=frame,error=error)
        raise ValueError("未登记的本局异常原因") from error
    # 保护、未知错误及旧局异常被包装后仍不能改签本局重开。保留明确上报的新增待核事实。
    if isinstance(error,PlayError):
        error.pending|=bool(code=="receipt" or values.get("pending"))
        error.delivery_unknown|=bool(values.get("delivery_unknown") or clicks.delivery_unknown(ctx))
        raise error
    if error is not None and any(
            not isinstance(item,RuntimeError) or isinstance(item,(
                desktop.Obscured,desktop.WindowMoved,vision.ResourcePrompt,PlayError))
            for item in incidents.causes(error,context=True)):
        incidents.signal(ctx,"exception",frame=frame,error=error,**values)
        raise error
    owner=vars(ctx).get("_round_owner")
    failure=PlayError(incidents.REASONS[code])
    failure.code=code
    failure.round_token=owner.token if isinstance(owner,_Bound) else None
    failure.delivery_unknown=bool(values.get("delivery_unknown") or clicks.delivery_unknown(ctx))
    failure.pending=bool(code=="receipt" or values.get("pending") or failure.delivery_unknown
                         or incidents.pending_failure(ctx,error)
                         or failure.round_token is not None
                         and getattr(error,"_maid_pending_round",None) is failure.round_token)
    if failure.pending:
        values["pending"]=True
    # 旅馆可能完成回厅才再次抛出此异常。原始战败与后来回厅不能共用判定图。
    incidents.signal(ctx,code,frame=frame,error=error if error is not None else failure,**values)
    if error is not None:
        failure._maid_first_incident=getattr(error,"_maid_first_incident",None)
    ctx.check()
    raise failure from error


@dataclass(frozen=True)
class _Bound:
    game:object
    epoch:int
    task:str
    owner:object
    session:object
    ledger:object
    run:object
    watch:object
    target:tuple
    token:object=field(default_factory=object)


def _current_window(ctx,bound):
    """纯平移会清空旧帧。只在原控制器已松键时补一组只读新图，不带回任何点击许可。"""
    if not ctx.same_read_scope(bound.game,bound.epoch):
        return False
    if ctx.same_window_after_shift(bound.game,bound.epoch):
        return True
    if (ctx._committing or not ctx._watch or not ctx._watch.held or ctx._watch.held.active
            or not ctx._watch.armed.is_set() or ctx.task_id!=bound.task or ctx.run_record is not bound.run
            or vars(ctx).get("_menu_owner")!=bound.owner or ctx.stop.is_set()):
        return False
    from modules.recovery import retrying
    sent,phase=ctx.delivered,ctx.phase
    for frame in retrying.samples(ctx,deadline=ctx.end,observe_only=True):
        if ctx.delivered!=sent or ctx.phase!=phase or not ctx.same_read_scope(bound.game,bound.epoch):
            return False
        if (frame is not None and frame is ctx._frame and ctx.frame_epoch==ctx.focus_epoch
                and ctx.same_window_after_shift(bound.game,bound.epoch)):
            return True
    return False


def _check(ctx,bound,*,clear):
    """重新确认原窗口、同一前台代次和任务。退出前只允许未领奖的原咖啡开局凭据尚在。"""
    ctx.check()
    state=vars(ctx)
    from modules.management.resources import receipts
    from modules.control import session_guard
    if (ctx.stop.is_set() or not ctx.writable or not session_guard.unlocked()
            or not ctx._watch or ctx._watch is not bound.watch or ctx._watch.ctx is not ctx or not ctx._watch.armed.is_set()
            or ctx._watch.held is None or ctx._watch.held.active or state.get("_round_owner") is not bound
            or ctx._watch.release_error is not None or ctx._watch.held.channel_failed
            or ctx._committing or clicks.delivery_unknown(ctx) or not _current_window(ctx,bound)
            or ctx.focus_pending.is_set() or ctx.task_id!=bound.task
            or ctx.run_record is not bound.run or ctx.run_record is None
            or state.get("_menu_denied") or state.get("_menu_preserved") or state.get("_reconnecting")
            or state.get("_monthly") or state.get("_account_pages") or state.get("cost_token") is not None
            or state.get("energy_session") is not bound.session or state.get("ledger") is not bound.ledger
            or not bound.owner or state.get("_menu_owner")!=bound.owner
            or any(value not in (None,bound.owner) for value in (
                state.get("cycle_owner"),getattr(bound.session,"key",None),getattr(bound.ledger,"owner",None)))
            or time.monotonic()>=ctx.end):
        raise RuntimeError("原局窗口、任务或账号已变化，保留现场，未重开")
    # 原窗平移后只使用新位置的已核实窗口，仍由下面的本局账本与回厅判据决定能否重开。
    ctx.game.verify()
    if ctx._cover() is not None:
        raise RuntimeError("原游戏已被遮挡，未重开")
    receipts.check_day(ctx)
    ticket=state.get("coffee_ticket")
    pending=tuple(bound.ledger.pending()) if bound.ledger else ()
    pending_run=set(bound.run.pending)
    if not clear and ticket is not None:
        # 开局登记并不代表已领取。只允许退出适配器验证本次未领奖的开局，不在这里清账。
        opened=state.get("_coffee_opened")
        if (not isinstance(ticket,receipts.Ticket) or ticket.name not in receipts.COFFEE
                or len(bound.target)!=5 or bound.target[1:4]!=(ticket.name,ticket.level,ticket.cost)
                or getattr(bound.session,"_pending_ticket",None) is not None
                or ticket.owner!=bound.owner or not opened or opened[0] is not ticket
                or not ctx.same_window_after_shift(opened[1],state.get("_quote_epoch"))
                or state.get("_coffee_delivered") is not None or state.get("_payment") is not ticket
                or state.get("_sent") is not True or pending!=(ticket,) or pending_run!={ticket.stamp}):
            raise RuntimeError("存在无法确认的营业记录，未退出或重开")
    elif (pending or pending_run or ticket is not None or state.get("_payment") is not None
          or getattr(bound.session,"_pending_ticket",None) is not None):
        raise RuntimeError("有操作仍待核对，不重开")
    if (clicks.pending_store(ctx) or getattr(state.get("vine_book"),"change_pending",False)
            or any(state.get(k) is not None for k in ("_reward_quote","_reward_result","_reward_success","_reward_delivery",
            "_vine_store","_vine_submit","_hand_step","_coffee_choice","_brewing","_map_pending","_return_intent"))):
        raise RuntimeError("有未结束的交互，未重开")


def retire_hotel(ctx,goal,leave):
    """同号无法接手的旧档只可结束一次。原任务负责选新目标，此处不补登记、不重放任务。"""
    from modules.hotel.hotel_routes import Goal,active_goal
    from modules.hotel.hotel_lobby import weekly_pending
    from modules.hotel.hotel_session import insist,report
    from modules.hotel.hotel_counter import unsettled
    from modules.hotel.hotel_incentive import TAKE,CLOSE
    state=vars(ctx)
    journal=state.get("journal")
    ctx.check()
    insist(isinstance(goal,Goal) and state.get("hotel_retire_goal")==goal and callable(leave)
           and ctx.task_id=="hotel" and not state.get("hotel_retire_used") and not state.get("_round_owner")
           and journal and journal.storage and journal.storage.ctx is ctx and not weekly_pending(journal),
           "没有本次已核实的旧档终止许可，或上一步仍在办理")
    bound=_Bound(ctx.game,ctx.focus_epoch,ctx.task_id,state.get("_menu_owner"),state.get("energy_session"),
                 state.get("ledger"),ctx.run_record,state.get("_watch"),(goal.theme,goal.index))
    entry,rounds=journal.entry,journal.rounds
    original,marker=journal.active,journal.seq

    def check(*,ended=False):
        """在每次独立动作前复查原执行器及账目。仅原局本身可以保持活跃，任何未核单都不能放行。"""
        _check(ctx,bound,clear=True)
        insist(state.get("hotel_retire_goal")==goal and ctx.hotel_window_ok() and ctx.hotel_used
               and ctx.hotel_mode==ctx.hotel_permit and ctx.hotel_mode in ("单局","自动推关")
               and not state.get("hotel_books_only") and not ctx.paid and not ctx.claim_attempted
               and ctx.journal is journal and journal.entry is entry and journal.rounds==rounds
               and journal.active==(original and not ended) and not journal.broken
               and not journal.pending and not journal.pending_send and not journal.deferred()
               and not journal.interposed and not journal.relocation and not journal.observing_rejoin
               and not state.get("hotel_action") and not state.get("hotel_retrying"),
               "旧档、原号或账单发生变化，未继续终止或重开")

    ctx._round_owner=bound
    try:
        check()
        if original:
            insist(entry and journal.begin<=journal.loaded and active_goal(journal)==goal
                   and not journal.issued("checkout") and not journal.issued("settle"),
                   "旧档登记或已发退房与本次目标不符")
            # 已见商品但未核清招待券、已见实收但未核实回房时，pending 可能暂为空。
            rooms={int(r["step"].split("_",2)[1]) for r in journal.history[journal.begin:]
                   if r["state"]=="确认" and r["step"].startswith("buy_")}
            take=journal.origin(TAKE)
            close=journal.receipt(CLOSE)
            insist(not any(unsettled(journal,i) for i in rooms) and
                   (not take or close and close["n"]>take["n"]),"旧档订单或住宿激励实收未核清")
        prior=journal.prior
        insist(not (prior and prior["step"].startswith("retire_") and
                    not prior["result"].startswith("旧档已终止 · ")),"上次终止还没有明确后继，禁止重发")
        ctx.hotel_retire_used=True
        run_trace.event(ctx,"重开",{"本局状态":"已核同号旧档无法接手，查终止入口","类型":"hotel"},origin=True)
        insist(leave(check) is True,"旧档退出未核实，禁止新开")
        check(ended=True)
        records=[r for r in journal.history[marker:] if r["step"].startswith("retire_")]
        sent=[r["step"] for r in records if r["state"]=="发出"]
        insist(sent and sent[0]=="retire_open" and len(sent)==len(set(sent))
               and records[-1]["state"]=="确认" and records[-1]["step"]==sent[-1]
               and records[-1]["result"] in (f"旧档已终止 · {goal.label} · {s}" for s in ("大厅","可登记"))
               and state.get("hotel_lobby_round")==rounds,"未核清本次旧档唯一终止和回厅记录")
        ctx.hotel_retired_goal=goal
        run_trace.event(ctx,"重开",{"本局状态":"同号旧档已结清并回厅，交回原任务","类型":"hotel"},origin=True)
        return True
    except Exception as error:
        # 与普通战败共用停止、原帧诊断和资源保护，未知错误始终不转换成新开许可。
        report(ctx,error)
        raise
    finally:
        ctx._round_owner=None
        ctx.hotel_retire_goal=None


def _hotel_ready(ctx,original,target,*,returned):
    """只允许本人本次选中的自动推关，原号、原档、原分段账必须全部一致。"""
    state=vars(ctx)
    goal=state.get("hotel_goal")
    journal=state.get("journal")
    if (ctx.task_id!="hotel" or state.get("hotel_mode")!="自动推关" or state.get("hotel_permit")!="自动推关"
            or state.get("hotel_pushing") is not True or state.get("hotel_used") is not True
            or not goal or (goal.theme,goal.index)!=target or state.get("hotel_target")!=goal.index
            or journal is None or journal is not original or journal.broken or journal.active
            or journal.pending or journal.pending_send or journal.deferred() or journal.interposed or journal.relocation
            or getattr(ctx,"hotel_action",None) is not None or state.get("hotel_retrying") is not None
            or ctx.paid or ctx.claim_attempted or not ctx.hotel_window_ok()
            or returned and state.get("hotel_lobby_round")!=journal.rounds):
        raise RuntimeError("旅馆未核实同一推关目标、回厅或原局记录，未追加登记")


def _last_coffee(ctx,bound,first,second,finish_failure):
    """重开后仅结清明确的第二局失败。核实同号、同目标和新旧票，绝不再发开局。"""
    from modules.management.resources import receipts
    _check(ctx,bound,clear=False)
    state=vars(ctx)
    if (not isinstance(first,receipts.Ticket) or not isinstance(second,receipts.Ticket)
            or first is second or second.stamp<=first.stamp or state.get("coffee_ticket") is not second
            or len(bound.target)!=5 or bound.target[1:4]!=(second.name,second.level,second.cost)
            or first.owner!=second.owner or second.owner!=bound.owner
            or (first.name,first.level,first.cost)!=(second.name,second.level,second.cost)
            or state.get("_coffee_failed_closed") is not None
            or any(state.get(k) is not None for k in ("_coffee_prepared","_coffee_refresh","_coffee_result",
                                                       "_coffee_before","_coffee_claim_point","_failed_coffee_ticket"))):
        raise RuntimeError("本次重开的票、关卡或领取状态未核实，未继续操作")
    receipts.check_day(ctx,second)
    # 回调仅复核零道具失败页、原账号和余额，退出回原列表。不能从暂停、结算或制作台推断失败。
    if finish_failure(second) is not True:
        raise RuntimeError("本局失败回执或原关列表尚未核实，未再重开")
    _check(ctx,bound,clear=True)
    if (state.get("_coffee_failed_closed") is not second or state.get("_failed_coffee_ticket") is not None
            or state.get("_coffee_delivered") is not None or state.get("_coffee_prepared") is not None):
        raise RuntimeError("未收到重开后这一局的失败退出凭据，停止后续营业")
    bound.run._coffee_unmet=True
    run_trace.event(ctx,"重开",{"本局状态":"重开后未达标，已核实本局未领并回到列表","类型":"coffee"},origin=True)
    return CLOSED_FAILURE


def run(ctx,game,*,target,play,leave,reopen,finish_failure=None):
    """运行一局。首次明确玩法错误可退出并同关新开一次，第二次绝不再开。

    play 只运行已开局的场次。leave 和 reopen 完成后须严格返回 True。
    普通副本在离场或原关传送后接回本场时，用 OriginalReward 中止导航，直接交回本场结果。
    仅咖啡可传入 finish_failure(第二张票)，重开后确证失败并退出才返回 CLOSED_FAILURE。
    重开资格在本次调用内消耗，不因重新进入页面而更新总时间、预算、计数或原有手动接管状态。
    """
    if (game not in ("coffee","vine","dungeon","weekly","hotel") or type(target) is not tuple or not target
            or finish_failure is not None and (game!="coffee" or not callable(finish_failure))
            or not all(callable(fn) for fn in (play,leave,reopen)) or vars(ctx).get("_round_owner") is not None):
        raise ValueError("独立玩法的原关卡或重开流程不完整")
    ctx.check()
    state=vars(ctx)
    first=state.get("coffee_ticket") if game=="coffee" else None
    journal=state.get("journal") if game=="hotel" else None
    if (game=="hotel")!=(ctx.task_id=="hotel"):
        raise ValueError("旅馆重开入口与任务不一致")
    if game=="hotel":
        _hotel_ready(ctx,journal,target,returned=False)
    bound=_Bound(ctx.game,ctx.focus_epoch,ctx.task_id,state.get("_menu_owner"),state.get("energy_session"),
                 state.get("ledger"),ctx.run_record,state.get("_watch"),target)
    ctx._round_owner=bound
    try:
        try:
            return play()
        except PlayError as error:
            stopped=incidents.stopping(error)
            if stopped is not None:
                raise stopped
            # 仅接受本次 fail 交回的判定。旅馆先核实真实回厅，咖啡允许核销未领开局票。
            # 牌局的交易/进度未清、送达不明和未知异常不能转为退出或重开资格。
            if (error.round_token is not bound.token or error.code not in incidents.REASONS
                    or error.code in ("exception","unclassified","terminal","channel","receipt","blocked",
                                      "uid","uid_blank","disconnected")
                    or error.pending and game not in ("coffee","hotel") or error.delivery_unknown):
                incidents.signal(ctx,"receipt" if error.pending else "blocked",error=error,pending=error.pending)
                raise
            _check(ctx,bound,clear=False)
            if game=="coffee" and (first is None or state.get("coffee_ticket") is not first):
                raise RuntimeError("营业原局开局凭据已变，未退出或重开")
            if game=="hotel":
                _hotel_ready(ctx,journal,bound.target,returned=True)
                retired=state.get("hotel_retired_goal")
                if retired and (retired.theme,retired.index)==bound.target:
                    # 推关调用者按 False 记录本档战败，已结清的这一局不阻断其他主题。
                    ctx.log("当前目标已从旧档重开一次，本次战败不再追加")
                    return False
            run_trace.event(ctx,"重开",{"本局状态":"核实安全退出和原局未领状态","类型":game},origin=True)
            ctx.log("寻奖未完成，先核实本场提示和安全退出入口" if game=="dungeon" and error.code=="dungeon_return"
                    else "本局已报错，核实安全退出入口，不在局内继续尝试")
            if leave() is not True:
                raise RuntimeError("未核实原局已退出，未重新开局")
            _check(ctx,bound,clear=True)
            if game=="hotel":
                _hotel_ready(ctx,journal,bound.target,returned=True)
            run_trace.event(ctx,"重开",{"本局状态":"原局已退出且已结清","类型":game},origin=True)
            ctx.log("已核实退出和原局记录，只重新进入本次原目标一次")
            if reopen() is not True:
                raise RuntimeError("未确认同一目标的新局，未重复操作")
            if game=="hotel":
                _hotel_ready(ctx,journal,bound.target,returned=False)
        # 固定第二张票再进入新一局，不能在错误发生后从可变状态猜测归属。
        second=state.get("coffee_ticket") if game=="coffee" else None
        _check(ctx,bound,clear=game!="coffee")
        if game=="coffee" and (second is None or second is first or second.stamp<=first.stamp):
            raise RuntimeError("未核实重新进入的本次营业新票，未继续")
        # 第二局沿用同一个原目标和时限，只换异常归属。迟到的第一局错误不能结清第二张票。
        bound=replace(bound,token=object())
        ctx._round_owner=bound
        try:
            return play()
        except PlayError as error:
            stopped=incidents.stopping(error)
            if stopped is not None:
                raise stopped
            if (game=="coffee" and error.round_token is bound.token and error.code=="coffee_failed"
                    and not error.delivery_unknown and finish_failure is not None):
                return _last_coffee(ctx,bound,first,second,finish_failure)
            run_trace.event(ctx,"重开",{"本局状态":"已重开一次，停止追加","类型":game},origin=True)
            ctx.log("同一目标重开后再次报错，已经保留本轮记录，停止追加开局")
            raise
    except OriginalReward as recovered:
        # 报价仍须由领取流程核实价格和余额。严禁把原场报价当作重开成功，再跑一场战斗。
        if (game!="dungeon" or recovered.owner is not bound or state.get("last_dungeon")!=bound.target
                or bool(state.get("_reward_opened"))!=ctx.paid or (recovered.panel is not None)!=ctx.paid
                or recovered.panel is not state.get("_reward_panel")):
            incidents.signal(ctx,"blocked",error=recovered)
            raise RuntimeError("原场奖励或所属场次已变化，未领取或重开") from recovered
        _check(ctx,bound,clear=True)
        run_trace.event(ctx,"重开",{"本局状态":"找回原场奖励，未重打","类型":game},origin=True)
        return recovered.result
    except Exception as error:
        if ctx.stop.is_set() or isinstance(error,PlayError):
            raise
        # 咖啡的迟到成绩由原票结算，不能把正常交接写成新故障。
        if game=="coffee":
            from modules.coffee import coffee_peak,coffee_result
            if isinstance(error,(coffee_result.DailyResult,coffee_peak.Finished)):
                raise
        incidents.signal(ctx,"exception",error=error)
        raise
    finally:
        ctx._round_owner=None
