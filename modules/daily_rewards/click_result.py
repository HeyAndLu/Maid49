"""为日常动作限定异常上报范围，发送、存图和补点资格全部交公共层。"""
import time
from contextlib import contextmanager
from functools import wraps
from modules.control.vision import vision
from modules.management.resources import receipts
from modules.recovery import clicks, incidents, retrying


def exhausted_read(ctx,error,origin):
    """只识别公共菜单纠错用尽的无在途读失败。交接仍由下一项或收尾重新核实原窗主菜单。"""
    from modules.recovery import menu_recovery
    # route 在累计两次退层后用 RuntimeError 包装本次 Unreadable。其他普通异常不靠文案猜测。
    if (type(error) is not RuntimeError or type(error.__cause__) is not menu_recovery.Unreadable
            or getattr(ctx.stop,"_maid49_menu_returns",0)<menu_recovery.LIMIT
            or incidents.stopping(error) is not None or incidents.pending_failure(ctx,error)):
        return False
    ctx.check()
    if menu_recovery._scope(ctx)!=origin or not menu_recovery._ready(ctx):
        return False
    receipts.require_settled(ctx)
    return True


def observed_step(operation):
    """原业务边界先交公共层留证，保留异常类型供上层判断，不在这里恢复或重放。"""
    @wraps(operation)
    def guarded(ctx,*args,**kwargs):
        from modules.control import desktop
        try:
            return operation(ctx,*args,**kwargs)
        except (desktop.Stopped,desktop.InputPending,desktop.Obscured):
            raise
        except Exception as error:
            # 无显式判定帧时，由公共层核同一步、代次和送达计数，不另取画面。
            incidents.signal(ctx,"exception",frame=getattr(error,"frame",None),error=error,
                             pending=bool(getattr(vars(ctx).get("run_record"),"pending",None)))
            raise
    return guarded


@contextmanager
def checking(ctx):
    """只覆盖一次输入到业务回读之间的异常，保护异常原样抛出，不授予重发权限。"""
    original=vars(ctx).get("_frame")
    try:
        yield
    except Exception as error:
        # 已获普通补点许可但业务在再次发送前终止，不能让下一动作继承旧许可。
        try:
            if not ctx.stop.is_set() and not ctx._committing:
                frame=getattr(error,"frame",None)
                if frame is None and vars(ctx).get("_frame") is not original:
                    frame=vars(ctx).get("_frame")
                clicks.failed(ctx,"daily",frame=frame,error=error)
        finally:
            clicks.cancel_retry(ctx)
        raise


def relocate(ctx,kind,locate):
    """迟到的切页或第三帧不再匹配时，立即注销尚未使用的普通补点许可。"""
    original=vars(ctx).get("_last_click")
    target=None
    try:
        target=_relocate(ctx,kind,locate)
        return target
    finally:
        if target is None and original is vars(ctx).get("_last_click"):
            clicks.cancel_retry(ctx)


def _relocate(ctx,kind,locate):
    """只给普通控件使用。两次原页证据后申请一次许可，再以第三张新帧读出同一控件。"""
    # 入口动画沿用活动导航的 1.45 秒宽限，首次读到目标、遮挡或未知就交原业务等待器。
    epoch,phase,sent=ctx.focus_epoch,ctx.phase,ctx.delivered
    started=time.monotonic()
    ctx.wait(.30)
    # 这是一组原页判定。未知、转场或遮挡均撤销补点，交调用方按目标页重读。
    # 一般只取三帧。原分身真的发生空手补查时，旧图不计入判断，余下次数只补新图。
    phase_index=0
    original=vars(ctx).get("_last_click")
    boundary=clicks.retry_boundary(ctx)
    attempts=retrying.MAX_RETRIES+1
    sequence=retrying.samples(ctx,attempts=attempts,pause=.12,notify_after=attempts,observe_only=True)
    for frame in sequence:
        if (frame is None or frame is not ctx._frame or ctx.phase!=phase or ctx.delivered!=sent
                or ctx.focus_pending.is_set() or ctx.focus_epoch!=epoch or ctx.frame_epoch!=epoch):
            clicks.failed(ctx,"read",frame=frame)
            return None
        try:
            target=locate(frame)
        except vision.TimedOverlay as error:
            clicks.failed(ctx,"read",frame=frame,error=error)
            return None
        if target is None:
            return None
        ctx.check()
        if (frame is not ctx._frame or ctx.focus_epoch!=epoch or ctx.focus_pending.is_set()
                or ctx.delivered!=sent or ctx.phase!=phase):
            clicks.failed(ctx,"motion",frame=frame)
            return None
        fresh=clicks.retry_boundary(ctx)
        if fresh!=boundary:
            if not clicks.restart_observation(ctx,original,boundary):
                return None
            phase_index=0
            boundary=fresh
        if not clicks.retry_frame_current(ctx,frame):
            continue
        if phase_index==0:
            # 1.45 秒包含首读耗时，已经过了转场时段就直接取下一张。
            left=started+1.45-time.monotonic()
            if left>0:
                ctx.wait(left)
        elif phase_index==1:
            if clicks.retry_once(ctx,frame,kind=kind,same_page=True,same_target=True,unchanged=True) is not True:
                if not clicks.retry_frame_current(ctx,frame):
                    continue
                return None
        else:
            return target
        phase_index+=1
    ctx.log("补点所需的新画面不足，回到原步骤核对结果，未再次点击")
    return None


class _RelocateClaim(RuntimeError):
    """公共控制器已撤销按下许可。仅返回原业务重建同一张尚未发送的免费票。"""


def _owners(ctx):
    session=vars(ctx).get("energy_session")
    return (getattr(ctx.ledger,"owner",None),getattr(session,"key",None),
            vars(ctx).get("_menu_owner"),vars(ctx).get("cycle_owner"))


class ClaimScope:
    """冻结领取的原窗口、任务、账号和票。允许已核实的原窗平移，不携带任何坐标或报价。"""

    def __init__(self,ctx,ticket):
        self.game,self.epoch=ctx.game,ctx.focus_epoch
        self.task,self.ledger,self.ticket=ctx.task_id,ctx.ledger,ticket
        self.record=ctx.run_record
        self.session=vars(ctx).get("energy_session")
        self.owners=_owners(ctx)
        self.controller,self.stop,self.watch=ctx,ctx.stop,ctx._watch
        self.issued=self.gift_close=None
        self.showing_card=False
        self.card_continue=None
        self.miss_sample=None
        self.claim_changed=False

    @property
    def gift_source(self):
        """保留最初领取动作。若中间展示过卡面，关闭到账页要承接实际送达的「继续」。"""
        return self.card_continue or self.issued

    def same_context(self,ctx):
        """只用于判断是否仍能重读原任务。平移后还没有新帧时，不授予输入许可。"""
        return (self.controller is ctx and self.stop is ctx.stop and self.watch is ctx._watch
                and ctx.same_read_scope(self.game,self.epoch) and self.task==ctx.task_id
                and self.ledger is ctx.ledger and self.owners==_owners(ctx) and self.record is ctx.run_record
                and self.session is vars(ctx).get("energy_session") and not vars(ctx).get("_payment")
                and not vars(ctx).get("cost_token"))

    def same_run(self,ctx):
        """只核实原执行范围。已结清的协助报告仍须辨认原号，这里不签发按钮或新票。"""
        return (self.same_context(ctx) and ctx._frame is not None and ctx.frame_epoch==ctx.focus_epoch
                and ctx.same_window_after_shift(self.game,self.epoch))

    def require(self,ctx,frame):
        """只能在新画面已取得时复核。明确失焦、换号、换票或用户接管一律撤销。"""
        ctx.check()
        if (frame is None or frame is not ctx._frame or not self.same_run(ctx)
                or not any(item is self.ticket for item in self.ledger.pending())):
            clicks.failed(ctx,"receipt",frame=frame,pending=True)
            raise RuntimeError("原领取窗口、账号或待核记录已变，未继续操作")
        receipts.check_day(ctx,self.ticket)

    def require_input(self,ctx,frame):
        """领取、派遣和关闭各自只接受原来那一张票。未建票的月卡和普通收益只许空账。"""
        pending=self.ledger.pending() if self.ledger is not None else ()
        # 公共 receipts._register 同步登记运行记录。无票步骤不得继承另一笔操作的占位。
        stamps={self.ticket.stamp} if self.ticket is not None else set()
        if (frame is None or frame is not ctx._frame or not self.same_run(ctx)
                or self.record is not None and self.record.pending!=stamps
                or getattr(self.session,"_pending_ticket",None) is not None
                or vars(ctx).get("_reward_quote") is not None or ctx._committing or ctx._watch.held.active
                or (self.ticket is None and pending) or (self.ticket is not None and
                    (len(pending)!=1 or pending[0] is not self.ticket))):
            clicks.failed(ctx,"receipt",frame=frame,pending=True)
            raise RuntimeError("日常输入的原执行器、账号或待核票已变化，未操作")
        receipts.check_day(ctx,self.ticket)


def missed(ctx,scope,frame,prior=None):
    """仅在业务已重新认出领前目标、尚未出现成功迹象时调用，复用等待器已有的图。
    与本文件普通控件的 0.30+1.15 秒过场宽限相同。只给疑似漏点的旧页补证，
    第一张图已是奖励、冷却或下一页面时根本不走这个分支。
    """
    act=scope.issued if prior is None else prior
    if (not act or act is not vars(ctx).get("_last_click") or act.retries or act.finished
            or act.observe_only or act.uncertain or not act.sent_at or not act.attempted
            or act is scope.issued and scope.claim_changed
            or not scope.same_run(ctx) or not clicks.observed_on(ctx,act,frame)):
        scope.miss_sample=None
        return False
    # 一次空手补查前后的两帧不能拼成两次未生效证据。原票仍可核账。
    boundary=clicks.retry_boundary(ctx)
    if not clicks.retry_frame_current(ctx,frame):
        scope.miss_sample=None
        return False
    prev=scope.miss_sample
    scope.miss_sample=(act,frame,boundary)
    if not prev or prev[0] is not act or prev[2]!=boundary:
        if not act.failed:
            clicks.failed(ctx,"same_page",frame=frame,same_page=True,target_valid=True)
        return False
    return prev[1] is not frame and ctx.last_frame-act.sent_at>=1.45


def retry_claim(ctx,scope,frame,point,*,verify,mark=None,prior=None):
    """同一领取、派遣或关闭动作复用原记录，不会重建第二笔。调用方负责识别本笔未生效。"""
    act=scope.issued if prior is None else prior
    if (not act or act.phase!=ctx.phase or act is not vars(ctx).get("_last_click")
            or not scope.miss_sample or scope.miss_sample[0] is not act or scope.miss_sample[1] is not frame
            or scope.miss_sample[2]!=clicks.retry_boundary(ctx)
            or act is scope.issued and scope.claim_changed):
        return False
    scope.require_input(ctx,frame)
    attr=_MARKS[act.phase]
    previous=vars(ctx).get(attr) if attr else None
    if attr and mark is not None:
        setattr(ctx,attr,mark)
    try:
        def current(image):
            return scope.same_run(ctx) and (not attr or mark is None or vars(ctx).get(attr) is mark) and verify(image)
        if not clicks.retry_missed(ctx,frame,point,prior=act,verify=current,ticket=scope.ticket):
            return False
        if act is scope.issued:
            scope.issued=ctx._last_click
        elif act is scope.gift_close:
            scope.gift_close=ctx._last_click
        return True
    finally:
        scope.miss_sample=None
        if attr and mark is not None and vars(ctx).get(attr) is mark:
            setattr(ctx,attr,previous)


def cancel_point(ctx,mark,expected,point):
    """只在控制器明确未发送时撤下旧点，退出原输入调用栈后再取证。"""
    if (not mark or expected is None or point!=expected or mark[3]!=ctx.delivered
            or not any(item is mark[4] for item in ctx.ledger.pending())
            or ctx._committing or ctx._watch.held.active):
        clicks.failed(ctx,"receipt",pending=True)
        raise RuntimeError("原领取动作或待核记录已经变化，未再次进入")
    raise _RelocateClaim("原免费领取尚未发送，重新核实同一目标")


_MARKS={"daily_claim":"_daily_row","pass_items":"_pass_claim","pass_experience":"_pass_claim",
        "mail_claim":"_mail_read","stage_claim":"_stage_reward","pass_notice_close":"_pass_notice",
        "monthly_claim":"_monthly","monthly_close":"_monthly","dismiss":"_daily_gift",
        "estate_claim":None,"estate_assist":None,"estate_dispatch":"_assist_origin","assist_close":"_assist_origin",
        **dict.fromkeys(clicks.ESTATE_CHOICES,"_estate_choice")}


def claim_click(ctx,scope,point,rebuild,*,frame=None,deadline=None,valid=None,prepare=None,rounds=0):
    """只重建看护明确未交给系统的同一请求。既有票、控制器和首次输入共用原剩余时限与五轮额度。

    rebuild 返回业务身份、本帧新点和临按标记。函数成功时返回已用的重读轮数。
    普通关闭补点只由外层 relocate 申请。补点撤销、提交不明或已登记月卡都不能变成新请求。
    """
    from modules.control import desktop,screen_guard
    phase,sent=ctx.phase,ctx.delivered
    attr=_MARKS[phase]
    mark=vars(ctx).get(attr) if attr else None
    legacy=phase in ("daily_claim","pass_items","pass_experience")
    monthly=phase in ("monthly_claim","monthly_close")
    navigation=phase in clicks.ESTATE_NAVIGATION or phase=="assist_close"
    deadline=ctx.end if deadline is None else min(ctx.end,deadline)
    frame=ctx._frame if frame is None else frame
    epoch=ctx.frame_epoch
    refused=None
    outer=vars(ctx).get("_read_budget")
    budget=outer if outer is not None else [rounds]
    ctx._read_budget=budget

    def check():
        ctx.check()
        if (ctx.phase!=phase or ctx.delivered!=sent or not scope.same_context(ctx)
                or ctx._committing or not ctx._watch or ctx._watch.held.active or time.monotonic()>=deadline
                or scope.issued is not None and phase not in ("dismiss","pass_notice_close","monthly_close")
                or getattr(vars(ctx).get("_last_click"),"requested",False)
                or attr and (mark is None or vars(ctx).get(attr) is not mark)
                or legacy and (mark[3]!=sent or mark[4] is not scope.ticket or mark[6] is not scope)
                or phase in clicks.ESTATE_CHOICES and mark.scope is not scope
                or not ctx.claim_attempted and phase!="monthly_claim" and not navigation
                or refused is not None and not clicks.unsent(ctx,refused)
                or valid is not None and not valid()):
            clicks.failed(ctx,"receipt",pending=True)
            raise RuntimeError("日常原步骤、发送状态或授权已变化，未再次操作")

    try:
        for attempt in range(retrying.MAX_RETRIES+1):
            used=budget[0]
            check()
            if (frame is not None and frame is ctx._frame and epoch==ctx.frame_epoch==ctx.focus_epoch
                    and (not legacy or mark[5]==epoch)):
                scope.require_input(ctx,frame)
                prior=vars(ctx).get("_last_click")
                try:
                    ctx.click(*point)
                except (_RelocateClaim,screen_guard.NavChanged) as error:
                    act=vars(ctx).get("_last_click")
                    if (act is prior or not clicks.unsent(ctx,act) or act.point!=point
                            or legacy and not act.restricted
                            or not legacy and not clicks.daily_relocation(ctx)):
                        raise
                    refused=act
                    # 使用看护实际拒绝的帧，不能拿随后取得的画面替代首错。
                    clicks.failed(ctx,"motion",frame=getattr(error,"frame",None),error=error,pending=not navigation)
                    check()
                else:
                    act=vars(ctx).get("_last_click")
                    if (ctx.delivered!=sent+1 or act is prior or not act or act.before!=sent
                            or not act.attempted or not act.sent_at or act.uncertain or act.phase!=phase
                            or act.point!=point or act.task!=scope.task or act.retries):
                        clicks.failed(ctx,"receipt",pending=True)
                        raise RuntimeError("日常动作发送状态不明，未重复操作")
                    if phase not in ("dismiss","pass_notice_close","assist_close","monthly_close"):
                        scope.issued=act
                    return budget[0]
            elif frame is not None:
                clicks.failed(ctx,"motion",frame=frame,pending=not navigation)
            if attempt==retrying.MAX_RETRIES:
                break
            if budget[0]==used and not retrying.wait_retry(ctx,1,deadline=deadline,report=False):
                break
            frame=None
            previous=None
            if prepare is not None:
                prepare()
                check()
            # 关闭和普通选项在未发时只重定位本次按钮，实际派遣仍沿用本次原票。
            for image in retrying.samples(ctx,attempts=1 if navigation else 2,pause=.10,notify_after=2,
                                           observe_only=not monthly,deadline=deadline):
                check()
                if image is None or image is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
                    clicks.failed(ctx,"read",frame=image,pending=not navigation)
                    break
                scope.require_input(ctx,image)
                try:
                    result=rebuild(image)
                except (desktop.Stopped,desktop.InputPending,desktop.Obscured):
                    raise
                except vision.TimedOverlay as error:
                    clicks.failed(ctx,"read",frame=image,error=error,pending=not navigation)
                    break
                except RuntimeError as error:
                    clicks.failed(ctx,"blocked",frame=image,error=error,pending=not navigation)
                    raise
                except Exception as error:
                    # 解析原目标失败时仍持有判定帧。临时绑定撤销后不能另取新图充当现场。
                    clicks.failed(ctx,"exception",frame=image,error=error,pending=scope.ticket is not None)
                    raise
                check()
                if not result or image is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
                    clicks.failed(ctx,"read",frame=image,pending=not navigation)
                    break
                identity,target,updated=result
                if previous is None and not navigation:
                    previous=(ctx.focus_epoch,identity)
                    continue
                if previous is not None and previous!=(ctx.focus_epoch,identity):
                    clicks.failed(ctx,"motion",frame=image,pending=True)
                    break
                scope.require_input(ctx,image)
                frame,epoch,point=image,ctx.frame_epoch,target
                if attr:
                    mark=updated
                    setattr(ctx,attr,mark)
        clicks.failed(ctx,"timeout",pending=not navigation)
        raise RuntimeError("日常原目标多次未核实，未重复操作")
    finally:
        ctx._read_budget=outer
