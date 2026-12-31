"""同一原关只交公共层一个重开预算。授权、开局占位、失败清账及实际领取各用独立证据。"""
from modules.recovery import clicks, restart, incidents
from modules.coffee import coffee_targets
from modules.coffee.coffee_selection import _start, select
from modules.coffee.coffee_modes import _TOPICS, UNMET
from modules.coffee.coffee_clicks import ReadChecks


def _opened(ctx,mode,ticket):
    from modules.coffee.coffee_clicks import sync_round
    sync_round(ctx)
    coffee_targets.authorize(ctx,ticket)
    if (ticket.name!=_TOPICS[mode] or ctx._sent is not True or ctx._quote_epoch!=ctx.focus_epoch
            or ticket is not ctx.coffee_ticket or vars(ctx).get("_failed_coffee_ticket") is not None):
        raise RuntimeError("原局营业凭据或前台已变化，未继续")


def _wait_result(ctx,mode):
    """已核实仍在限时工位、且未发起领取时，不再操作材料。仅等本局自然结算，沿用原票和原时限。"""
    import time
    from modules.coffee import coffee_station as station, coffee_locate as locate
    from modules.coffee.coffee_counter import _counter, _stage, _finish
    from modules.coffee.coffee_modes import REWARD
    from modules.control.vision import vision
    from modules.management.resources import receipts
    from modules.recovery import retrying

    frame=vars(ctx).get("_frame")
    ticket=vars(ctx).get("coffee_ticket")
    end=vars(ctx).get("_coffee_round_deadline")
    if (mode not in ("daily","fast") or frame is None or not ticket or not end or ctx.phase!="coffee_play"
            or not coffee_targets._unclaimed(ctx)):
        return None
    _opened(ctx,mode,ticket)
    # 末帧可能已是终页。两种日常版式都先交回原票，不能先用透出的旧货架进入退出流程。
    frame=vars(ctx).get("_frame")
    if frame is None or ctx.frame_epoch!=ctx.focus_epoch:
        return None
    page=vision.recognized(frame).safe()
    if coffee_targets.failed(page):
        restart.fail(ctx,"coffee_failed",frame=frame,observed="结算")
    if page.has("营业完成") and not page.blocking_notice() and _finish(page)==REWARD:
        return coffee_targets.claim(ctx,page,frame)
    # 工位已确认但无法无损退出时只等真实结果。五杯不在此产生提前结束资格。
    if page.blocking_notice() or page.has("暂停中","退出经营","确认","取消","是否"):
        return None
    bench=_counter(frame)
    kind=_stage(bench) if bench else None
    if kind not in ("咖啡豆","配料","奶泡","加热"):
        return None
    if kind in ("咖啡豆","配料") and coffee_targets.pause_allowed(ctx,frame):
        ctx.log(f"{kind} · 原局未领奖且仍可暂停，交公共纠错退出重开")
        return None
    # _counter 已由标题与倒计时核实工位。具体秒数只用于缩短观察，不是本局继续只读的前提。
    until=min(ctx.end,end)
    timer=station.timer(frame)
    if timer:
        mins,secs=map(int,timer.replace("：",":").split(":"))
        until=min(until,time.monotonic()+mins*60+secs+24)
    ctx.log(f"{kind}工位没有安全退出证据，只看本局工序与结算，恢复可暂停时立即转公共退出")
    while time.monotonic()<until:
        ctx.wait(.55)
        fresh=retrying.observe(ctx)
        _opened(ctx,mode,ticket)
        receipts.check_day(ctx,ticket)
        if not coffee_targets._unclaimed(ctx):
            raise RuntimeError("核实本局结算期间出现领取请求，停止重开")
        if fresh is None or fresh is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
            continue
        # 计时未归零且没有同帧终局标题时只观察。不能用透出的时钟盖过已到达的终页。
        clock=station.timer(fresh)
        if clock and clock not in ("0:00","0：00") and coffee_targets.pause_allowed(ctx,fresh):
            ctx.log("选料工序已恢复，交公共纠错退出重开")
            return None
        if (clock and clock not in ("0:00","0：00") and not locate.local_text(
                fresh,("营业完成","营业失败","营业结束"),(879,169,1041,232))):
            continue
        page=vision.recognized(fresh).check_update()
        if coffee_targets.failed(page):
            ctx.log("已看到本局营业失败，交给公共纠错核实零道具、退出和原关")
            restart.fail(ctx,"coffee_failed",frame=fresh,observed="结算")
        if _finish(page)==REWARD:
            # 达标页不是失败。交还原票的正式结算，不能另开一局。
            return coffee_targets.claim(ctx,page,fresh)
        if page.has("营业完成","营业失败"):
            continue
        if page.safe().blocking_notice() or page.has("继续制作","退出经营","是否","确认","取消"):
            raise RuntimeError("等待营业结果期间出现其他提示，保留原局")
    raise RuntimeError("原局计时结束后未核实营业结果，保留原票")


def _new_start(ctx,mode,original,listing):
    """失败页已核实未扣点且返回原列表。按原关重新取价，原票和单次报价均不能作为新票。"""
    from modules.coffee import daily_coffee
    from modules.management.resources import receipts
    ctx.check()
    receipts.check_day(ctx,original)
    receipts.require_settled(ctx)
    ctx.ledger.require_clear(receipts.COFFEE)
    bound=vars(ctx).get("_round_owner")
    from modules.coffee.coffee_clicks import sync_round
    sync_round(ctx)
    if (not bound or not ctx.same_window_after_shift(bound.game,bound.epoch) or ctx.task_id!=bound.task
            or vars(ctx).get("_coffee_failed_closed") is not original or vars(ctx).get("coffee_cost") is not None
            or ctx.coffee_ticket is not None or ctx._payment is not None or ctx.ledger.pending()
            or ctx.energy_session.verify_account(ctx)!=original.owner or ctx.ledger.owner!=original.owner):
        raise RuntimeError("原局退出回执、账号或行程占用已变化，未重开")
    # 核号时移动只允许延续已经结清的上一局，随后仍需从列表重取全部原关证据。
    sync_round(ctx)
    if (not ctx.same_window_after_shift(bound.game,bound.epoch) or ctx.focus_pending.is_set()
            or ctx.focus_epoch!=ctx._quote_epoch or vars(ctx).get("_coffee_failed_closed") is not original):
        raise RuntimeError("未重新核准原窗失败回执，未重开")
    level=original.level if mode=="daily" else None
    shot=select(ctx,mode,level)
    if (not shot or shot.tag!=listing.tag or shot.levels!=listing.levels or shot.selected!=listing.selected
            or shot.name!=listing.name or not shot.quote or shot.quote[0]!=original.cost
            or shot.quote[1]<original.cost):
        incidents.signal(ctx,"wrong_view",expected="营业列表",level=original.level)
        raise RuntimeError("未核实原营业模式、原关、星级、单价和当前可用行程，未重开")
    if ctx.task_id=="daily_plan":
        daily_coffee.reserve_again(ctx,original,shot)
    # 失败收据已闭合，原单局额度尚未消费。只为同一个目标按原价重新走签发与临按保护。
    ctx.coffee_cost=original.cost
    try:
        reason=_start(ctx,mode,level,original.cost,selected=shot)
    finally:
        ctx.coffee_cost=None
    fresh=ctx.coffee_ticket
    if (reason or not fresh or fresh is original or fresh.stamp<=original.stamp
            or (fresh.owner,fresh.name,fresh.level,fresh.cost)!=
               (original.owner,original.name,original.level,original.cost)):
        raise RuntimeError("同关新票与原目标不一致，未继续制作")
    _opened(ctx,mode,fresh)
    return True


def run(ctx,mode,make):
    """接手局不进入此处。只在原窗口内按本轮票据运行一局，退出与重开顺序由公共层控制。"""
    from modules.coffee.coffee_result import leave_failed_round,DailyResult
    from modules.coffee import coffee_peak
    ticket=ctx.coffee_ticket
    _opened(ctx,mode,ticket)
    listing=ctx._coffee_original
    target=(mode,ticket.name,ticket.level,ticket.cost,tuple(listing.levels))

    def play():
        ctx.phase="coffee_play"
        ctx._peak_board=None
        try:
            return make()
        except coffee_peak.Finished as event:
            current=event.args[0]
            _opened(ctx,mode,current)
            return coffee_peak.settle(ctx,current)
        except restart.PlayError as error:
            # 已明确失败直接交公共层核实零道具。送达不明不得被观察分支转成正常领取。
            owner=vars(ctx).get("_round_owner")
            if (not owner or error.round_token is not owner.token or error.delivery_unknown
                    or clicks.delivery_unknown(ctx) or not coffee_targets._unclaimed(ctx)
                    or error.code not in ("coffee_next","coffee_transition","coffee_marks","coffee_stall",
                                         "coffee_order","coffee_revenue","motion","timeout")):
                raise
            settled=_wait_result(ctx,mode)
            if settled is not None:
                return settled
            # 最后一帧恰好已结算时不进入退出。只处理本次峰值原票，保护异常仍上抛。
            if mode=="peak" and ctx.phase=="coffee_play" and vars(ctx).get("_frame") is not None:
                from modules.control.vision import vision
                if coffee_peak._ended(vision.recognized(ctx._frame).safe()):
                    _opened(ctx,mode,ctx.coffee_ticket)
                    return coffee_peak.settle(ctx,ctx.coffee_ticket)
            raise
        except RuntimeError as exc:
            # 保留保护、切窗、F9 和费用异常的原始类型。它们没有玩法重开许可。
            ctx._check_stop()
            incidents.signal(ctx,"blocked",frame=vars(ctx).get("_frame"),error=exc,
                             pending=ctx.coffee_ticket is not None,can_repeat=False)
            raise

    def leave():
        _opened(ctx,mode,ticket)
        try:
            balance=leave_failed_round(ctx,ticket)
        except RuntimeError as exc:
            clicks.failed(ctx,"back",error=exc,action="退出",pending=ctx.coffee_ticket is not None)
            raise
        return (balance is not None and vars(ctx).get("_coffee_failed_closed") is ticket
                and ctx.coffee_ticket is None and ctx._payment is None
                and ticket not in ctx.ledger.pending() and ticket.stamp not in ctx.run_record.pending)

    def reopen():
        return _new_start(ctx,mode,ticket,listing)

    def finish_failure(second):
        """用公共层开局时锁定的第二张票结清末局。这里只认失败终页，不再从制作台发 Esc。"""
        if (second is ticket or second is not ctx.coffee_ticket or ctx.phase not in ("coffee_play","coffee_end")
                or not coffee_targets._unclaimed(ctx)):
            return False
        _opened(ctx,mode,second)
        current=ctx._coffee_original
        if (current.levels!=listing.levels or current.name!=listing.name or current.selected!=listing.selected
                or current.tag!=listing.tag):
            return False
        checks=ReadChecks(ctx,ctx._coffee_round_deadline)
        checks.verify(ctx)
        frame=ctx._frame
        if not coffee_targets.settle_failure(ctx,frame,checks=checks):
            incidents.signal(ctx,"receipt",frame=vars(ctx).get("_frame"),pending=True,expected="结算")
            return False
        if vars(ctx).get("_failed_coffee_ticket") is not second:
            return False
        return coffee_targets.exit_failure(ctx,settled=checks) is not None

    try:
        result=restart.run(ctx,"coffee",target=target,play=play,leave=leave,reopen=reopen,
                           finish_failure=finish_failure)
        return UNMET if result is restart.CLOSED_FAILURE else result
    except DailyResult as event:
        from modules.control.vision import vision
        current,frame,epoch=event.args
        if (mode not in ("daily","fast") or current is not ticket or not coffee_targets._unclaimed(ctx)
                or frame is not ctx._frame or epoch!=ctx.frame_epoch or epoch!=ctx.focus_epoch
                or ctx.focus_pending.is_set() or ctx.phase not in ("coffee_play","coffee_end")):
            raise RuntimeError("异常退出后达标页已变化，保留原局，不重开或领取") from event
        _opened(ctx,mode,ticket)
        ctx.log("已确认本局达标，取消重开，按原关、原票和当前报价核实结算")
        return coffee_targets.claim(ctx,vision.recognized(frame).safe(),frame)
    except coffee_peak.Finished as event:
        # 退出回调首次看到成绩时立即中断重开。此前没有发过退出或领取，仍须核验原票。
        if mode!="peak" or event.args[0] is not ticket:
            raise RuntimeError("迟到的峰值成绩与原票不符，未继续") from event
        _opened(ctx,mode,ticket)
        return coffee_peak.settle(ctx,ticket)
    finally:
        clicks.cancel_retry(ctx)
        ctx._peak_board=None
