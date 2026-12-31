"""副本按钮的业务回读。只接受新图，由原控制器和公共点击层决定是否允许输入。"""
from contextlib import contextmanager
from contextvars import ContextVar
import time

from modules.control.evidence import NavChanged
from modules.control.vision import vision
from modules.recovery import clicks, incidents, retrying


# 成功页看护只向业务传入图像和步骤。实点和只读复核仅绑定这一次同步临按。
_RESULT_POINT=ContextVar("dungeon_result_point",default=None)


class AdmissionReview:
    """同一笔免费入场的后继观察。页面和按钮由各原业务重认，点击仍由公共层执行。"""

    def __init__(self,ctx,locate,bind):
        from modules.recovery import menu_recovery
        self.owner=menu_recovery._scope(ctx)
        self.prior=vars(ctx).get("_last_click")
        self.locate=locate
        self.bind=bind
        self.first=None
        self.done=False
        self.gaps=0
        self.probe_at=0.

    def observe(self,ctx,frame,deadline):
        """复用原流程回读帧。过场或换窗即撤销，响应期后连续两次核实才申请一次。"""
        from modules.recovery import menu_recovery
        if self.done:
            return False
        prior=self.prior
        if (frame is None or frame is not ctx._frame or not prior or prior is not vars(ctx).get("_last_click")
                or prior.game is not ctx.game or prior.task!=ctx.task_id or prior.epoch!=ctx.focus_epoch
                or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set() or not prior.sent_at
                or prior.retries or prior.finished or prior.before+1!=ctx.delivered or clicks.delivery_unknown(ctx)
                or time.monotonic()>=deadline or menu_recovery._scope(ctx)!=self.owner):
            self.done=True
            return False
        # 复用普通退层的 1.2 秒响应期。按采集时刻判断，慢识字不能让过渡帧合格。
        if ctx.last_frame<max(prior.sent_at+1.2,self.probe_at) or frame is self.first:
            return False
        try:
            target=self.locate(frame)
        except vision.TimedOverlay as error:
            clicks.failed(ctx,"read",frame=frame,error=error)
            self.first=None
            return False
        except Exception as error:
            if not ctx.stop.is_set():
                clicks.failed(ctx,"blocked" if isinstance(error,RuntimeError) else "exception",frame=frame,error=error)
            raise
        if not target:
            # False 表示已见其它状态或原条件作废。None 只是这一张没有读全。
            # 让战斗判页先接当前帧，偶发缺字只清连续证据，不丢掉后续原页重定位机会。
            self.first=None
            self.gaps+=1
            self.done=target is False or self.gaps>=retrying.MAX_RETRIES
            self.probe_at=time.monotonic()+.18
            return False
        if self.first is None:
            self.first=frame
            return False
        self.done=True
        self.first=None
        ctx.check()
        if (frame is not ctx._frame or menu_recovery._scope(ctx)!=self.owner or time.monotonic()>=deadline
                or prior is not vars(ctx).get("_last_click") or prior.epoch!=ctx.focus_epoch):
            return False
        # 观察者已进入战斗等待阶段。只在本次同步调用内还原原动作阶段和新的临按凭据。
        phase=ctx.phase
        ctx.phase=prior.phase
        try:
            with self.bind(ctx,frame,target,deadline) as (point,check):
                def verify(image):
                    return bool(time.monotonic()<deadline and ctx.phase==prior.phase
                                and menu_recovery._scope(ctx)==self.owner and check(image))
                sent=clicks.retry_missed(ctx,frame,point,prior=prior,verify=verify)
                if ctx.delivered!=prior.before+1+int(sent):
                    clicks.failed(ctx,"receipt",pending=True)
                    raise RuntimeError("原入场或补点的送达记录不符，保留现场")
                return sent
        finally:
            ctx.phase=phase


def checked_entry(ctx,image,point):
    """复用输入看护刚在独立新图上通过的原关、原阶、报价及真实控件复核，避免再识别整页。"""
    mark=vars(ctx).get("_entry_review")
    if not mark:
        return False
    proof,request,action,where,game,epoch,sent,order,offer,latest,_=mark
    return bool(request is vars(ctx).get("_dungeon_entry") and request and request[0] is ctx._frame
                and proof is ctx._watch.proof and proof.frame is ctx._frame and proof.phase==ctx.phase
                and action is vars(ctx).get("_last_click") and clicks.missed_retry(ctx,action)
                and where==point==vars(ctx).get("_dungeon_entry_point") and game is ctx.game
                and epoch==ctx.frame_epoch==ctx.focus_epoch and sent==ctx.delivered
                and order is vars(ctx).get("_case_request") and offer is vars(ctx).get("case_entry")
                and latest is image is ctx._watch.review_frame and image is not ctx._frame)


@contextmanager
def repeat_button(button,review):
    """再战补点仍须在看护重读结果页时核对原行余额和点位。"""
    point=button.x,button.y
    binding=_RESULT_POINT.set(("book_again",button.text,point,review))
    try:
        yield point
    finally:
        _RESULT_POINT.reset(binding)


class BalanceGone(NavChanged):
    """再战按下前完整余额已经退场。只有确定未发送，才允许交回原成功页另核退出。"""


def verify_result_point(phase,button,frame):
    """目标已在本帧完整重认时区分移位和缺读。此检查只撤销旧点，不签发输入。"""
    from modules.control.evidence import NavChanged
    from modules.dungeon import locating
    pending=_RESULT_POINT.get()
    if (pending and pending[0]==phase and locating.measured(button) and button.text==pending[1]
            and not locating.contains(button,pending[2])):
        error=NavChanged("同一结算控件已移出原落点，撤销未发输入")
        error.frame=frame
        raise error
    if pending and pending[0]==phase=="book_again" and button.text==pending[1]:
        pending[3](frame)



class Outcome:
    """绑定发出本次动作的控制器，轮查代理沿用实际输入来源。"""

    def __init__(self,ctx,code):
        self.source=vars(ctx).get("_source",ctx)
        self.code=code
        self.closed=False

    def confirm(self,frame):
        if frame is None or self.closed:
            return
        # 同一证据可已由被调用的共享导航层核实，不能把其确认重复记成失败。
        active=vars(self.source).get("_last_click")
        if active is None or getattr(active,"finished",False):
            self.closed=True
            return
        self.closed=clicks.confirm(self.source,frame=frame) is True
        if not self.closed:
            self.fail(frame)

    def fail(self,frame=None,error=None):
        if not self.closed:
            if frame is None:
                frame=getattr(error,"frame",None)
            clicks.failed(self.source,self.code,frame=frame,error=error)
            self.closed=True


@contextmanager
def outcome(ctx,code="wrong_view"):
    """绑定一次发送及其只读回执。任何保护拒绝或读取异常都原样抛出，绝不由此发第二次。"""
    result=Outcome(ctx,code)
    try:
        yield result
    except Exception as error:
        result.fail(error=error)
        raise
    else:
        if not result.closed:
            result.fail()


def unissued_click(ctx,sent,point,*,prior):
    """只核对已经交给看护、本次尚未按下的原点。送达数未变化本身不能证明未尝试。"""
    source=vars(ctx).get("_source",ctx)
    source.check()
    action=vars(source).get("_last_click")
    return bool(action is not prior and source.delivered==sent and not source.focus_pending.is_set()
                and clicks.unsent(source,action) and action.point==point)


def retry_control(ctx,kind,match,*,failed_frame=None,arrived=None):
    """只给普通入口用。动画后新双帧都要认出同一可用控件，拒绝暗场、错页、弹窗及目标替换。"""
    source=vars(ctx).get("_source",ctx)
    if kind not in ("open","tab","select","dismiss","exit"):
        raise ValueError("该操作没有普通控件补点资格")
    # 在读图期间一旦换窗、换动作或目标已失效，就不能把许可带给其他操作。
    action=vars(source).get("_last_click")
    if (action is None or action.finished or action.restricted or action.uncertain or action.retries or action.requested
            or not action.sent_at or action.before+1!=source.delivered or source.focus_pending.is_set()
            or action.phase!=source.phase or action.epoch!=source.focus_epoch or action.game!=source.game
            or action.task!=source.task_id):
        return None
    epoch=source.focus_epoch
    sent=source.delivered
    # 初次补读只核实状态，不给保护拒绝、已变化的页面第二次机会。
    verified=0
    frame=None
    if failed_frame is not None:
        clicks.failed(source,"same_page",frame=failed_frame,same_page=True,can_repeat=False)
    else:
        # 已有明确后继就结束补点检查。早帧不能证明原操作失败，更不能作为补点的两帧之一。
        started=time.monotonic()
        if arrived is not None:
            ctx.wait(.12)
            first=retrying.observe(source)
            if (first is None or first is not source._frame or source.frame_epoch!=epoch
                    or source.focus_epoch!=epoch or source.focus_pending.is_set() or source.delivered!=sent
                    or vars(source).get("_last_click") is not action or source.phase!=action.phase):
                clicks.failed(source,"read" if first is None else "motion",frame=first)
                return None
            try:
                if arrived(first):
                    return None
            except vision.TimedOverlay as error:
                clicks.failed(source,"read",frame=first,error=error)
                return None
            except Exception as error:
                clicks.failed(source,"wrong_view",frame=first,error=error)
                raise
        remaining=.65-(time.monotonic()-started)
        if remaining>0:
            ctx.wait(remaining)
    # 未取得两张有效证据时，保留原业务等待窗口，不签发补点。
    for frame in retrying.samples(source,attempts=2,pause=.12,notify_after=2,observe_only=True):
        if frame is None:
            clicks.failed(source,"read",frame=frame)
            return None
        if (frame is not source._frame or source.frame_epoch!=epoch or source.focus_epoch!=epoch
                or source.focus_pending.is_set() or source.delivered!=sent):
            clicks.failed(source,"motion",frame=frame)
            return None
        try:
            matches=match(frame)
        except vision.TimedOverlay as error:
            clicks.failed(source,"read",frame=frame,error=error)
            return None
        except Exception as error:
            clicks.failed(source,"wrong_view",frame=frame,error=error)
            raise
        if matches is not True:
            return None
        source.check()
        if not verified and failed_frame is None:
            clicks.failed(source,"same_page",frame=frame,same_page=True,can_repeat=False)
        verified+=1
    if verified!=2 or vars(source).get("_last_click") is not action:
        return None
    ready=False
    try:
        if not clicks.retry_once(source,frame,kind=kind,same_page=True,same_target=True,unchanged=True):
            return None
        # 登记首图可能耗时。授权之后仍由原输入看护重查帧、焦点和允许的按钮。
        source.check()
        if vars(source).get("_last_click") is not action or not action.requested:
            return None
        if (frame is not source._frame or source.frame_epoch!=epoch or source.focus_epoch!=epoch
                or source.delivered!=sent or source.focus_pending.is_set() or source.phase!=action.phase):
            clicks.failed(source,"motion",frame=frame)
            return None
        if action.point is None:
            clicks.failed(source,"blocked",frame=frame)
            return None
        ready=True
        return frame
    finally:
        if not ready and vars(source).get("_last_click") is action and action.requested:
            clicks.cancel_retry(source)


def retry_target(ctx,kind,locate,*,failed_frame=None,arrived=None):
    """locate 逐帧核对原页、原目标和未生效状态。只返回公共层批准的最后一帧与该帧目标。"""
    target=None
    def match(frame):
        nonlocal target
        target=locate(frame)
        return bool(target)
    fresh=retry_control(ctx,kind,match,failed_frame=failed_frame,arrived=arrived)
    return (fresh,target) if fresh is not None else None



class Requote(NavChanged):
    """报价尚未登记时退回原业务。只有原业务核实未发状态后才可重建，不能用作补点许可。"""

    def __init__(self,message,frame,*,recovered=None):
        super().__init__(message)
        self.frame=frame
        # 自然恢复只能否决旧的低额报价，补药仍须从新图重读同一瓶的精力和库存。
        self.recovered=recovered


def issue(ctx,locate,*,initial=None,ticket=None,review_again=None):
    """原页重定位，送达后返回 True。仅临按余额消失且明确未发的再战返回 False，不清票或代点。"""
    from modules.control.evidence import FrameUnclear
    from modules.dungeon import locating, reading
    state=vars(ctx)
    game,phase,epoch,sent,task=ctx.game,ctx.phase,ctx.focus_epoch,ctx.delivered,ctx.task_id
    ledger,session=state.get("ledger"),state.get("energy_session")
    owner=getattr(session,"key",None)
    ledger_owner=getattr(ledger,"owner",None)
    charged=phase in ("refill_confirm","reward_claim")
    if phase=="book_again" and not callable(review_again):
        raise ValueError("再战必须绑定本次结清后的余额复核")
    if phase not in ("refill_cancel","reward_select","book_exit","book_again") and not charged:
        raise ValueError("不是本模块可重定位的原操作")
    frame=ctx._frame

    def unissued():
        if (ctx.phase!=phase or ctx.task_id!=task or ctx.delivered!=sent or getattr(ledger,"owner",None)!=ledger_owner
                or ctx.focus_pending.is_set() or ctx._committing or ctx._watch.held.active
                or state.get("ledger") is not ledger or state.get("energy_session") is not session
                or getattr(session,"key",None)!=owner or getattr(ctx.run_record,"pending",None)
                or ledger and ledger.pending() or state.get("_payment") is not ticket
                or state.get("_reward_quote") is not ticket):
            return False
        if charged and state.get("_quote_epoch")!=ctx.focus_epoch:
            scope=state.get("_quote_scope")
            if (ticket and scope and scope.phase==phase and scope.epoch==state.get("_quote_epoch")
                    and ctx.game is not scope.game and scope.unissued(ctx,ticket)):
                raise Requote("本次报价后原窗平移，撤销未发送的原位置",frame)
            return False
        if ctx.game is not game or ctx.focus_epoch!=epoch:
            return not charged and ticket is None and reading.relocated(ctx,game,epoch)
        if not charged:
            return ticket is None and state.get("cost_token") is None
        return bool(ticket and ctx.paid and ticket.owner and ticket.owner==ledger.owner==owner
                    and state.get("_sent") is False and state.get("_quote_epoch")==epoch
                    and state.get("_reward_delivery") is None and state.get("_reward_success") is None)

    refused=None
    original=state.get("_last_click")
    submitted=False
    for attempt in range(retrying.MAX_RETRIES+1):
        ctx.check()
        if not unissued():
            incidents.signal(ctx,"receipt",frame=ctx._frame,pending=True)
            raise RuntimeError("原步骤、报价或投递状态已经变化，未重发输入")
        if attempt and not retrying.wait_retry(ctx,attempt,report=False):
            break
        if not charged and ctx.game is not game:
            if not unissued():
                raise RuntimeError("原窗或未发步骤未获核准，未操作")
            # 这里只继承本步意图，原图和临按许可丢弃，业务层从新图重查。
            game,epoch=ctx.game,ctx.focus_epoch
            initial=None
        frame=initial if not attempt and initial is not None and initial is ctx._frame else retrying.observe(ctx)
        try:
            target=locate(frame) if frame is not None and frame is ctx._frame and ctx.frame_epoch==epoch else None
        except BalanceGone as error:
            # 第一次临按可能只看到移位或残字，下一张重定位图才证实余额整栏退场。
            # 只退还本次明确未发的再战，退出必须由调用者另核，不复用原按钮或旧点击。
            ctx.check()
            # 第一次取点前也可能刚好平移，此时本步从未调用 click，不能借上一笔领取作未发证据。
            planning=not submitted and state.get("_last_click") is original
            if (phase!="book_again" or not (planning or refused is not None and clicks.unsent(ctx,refused))
                    or not ctx.same_read_scope(game,epoch) or not unissued() or frame is not ctx._frame
                    or ctx.frame_epoch!=epoch or ctx.focus_epoch!=epoch):
                raise
            clicks.failed(ctx,"motion",frame=frame,error=error)
            return False
        except vision.TimedOverlay as error:
            incidents.signal(ctx,"read",frame=frame,error=error,attempt=attempt+1,limit=retrying.MAX_RETRIES)
            continue
        except vision.ResourcePrompt as error:
            incidents.signal(ctx,"blocked",frame=frame,error=error,blocked_notice=True)
            raise
        if not locating.measured(target):
            incidents.signal(ctx,"read",frame=frame,attempt=attempt+1,limit=retrying.MAX_RETRIES)
            continue
        ctx.check()
        if not charged and ctx.game is not game and unissued():
            continue
        if not unissued() or frame is not ctx._frame:
            incidents.signal(ctx,"motion",frame=frame)
            raise RuntimeError("临按前原凭据已失效，未发送")
        prior=state.get("_last_click")
        if prior is not None and prior.requested:
            raise RuntimeError("普通补点须使用原许可，不能转交其他输入")
        binding=None
        if phase in ("book_exit","book_again"):
            binding=_RESULT_POINT.set((phase,target.text,(target.x,target.y),review_again))
        try:
            submitted=True
            ctx.click(target.x,target.y)
            return True
        except Requote:
            raise
        except (NavChanged,FrameUnclear) as error:
            ctx.check()
            action=state.get("_last_click")
            if (action is not prior and (not clicks.unsent(ctx,action) or action.before!=sent
                    or not ctx.same_read_scope(game,epoch) or action.point!=(target.x,target.y))
                    or not unissued()):
                raise
            clicks.failed(ctx,"motion",frame=getattr(error,"frame",None),error=error)
            if phase=="book_again" and action is not prior:
                refused=action
                if isinstance(error,BalanceGone):
                    return False
        finally:
            if binding is not None:
                _RESULT_POINT.reset(binding)
    raise RuntimeError("未核实原操作的新位置，未按下")



@contextmanager
def sending(ctx,code="wrong_view"):
    """等待业务层更晚的回执。仅登记发送异常，无发送成功即确认的捷径。"""
    try:
        yield
    except Exception as error:
        reason="motion" if isinstance(error,NavChanged) else code
        clicks.failed(vars(ctx).get("_source",ctx),reason,frame=getattr(error,"frame",None),error=error)
        raise
