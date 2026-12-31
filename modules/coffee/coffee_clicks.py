"""咖啡点击的输入回执与复核。只保存本次原订单的小块指纹，公共层唯一授予一次补点资格。"""
import time
from dataclasses import dataclass
from functools import wraps
from modules.recovery import clicks, incidents, restart, retrying
from modules.control.vision import vision


def coffee_entry(operation):
    """咖啡三种业务入口共用公共故障处理。未知异常保留原因，绝不能变成玩法失败重开。"""
    @wraps(operation)
    def guarded(ctx,*args,**kwargs):
        from modules.control import desktop
        try:
            return operation(ctx,*args,**kwargs)
        except (desktop.Stopped,desktop.FocusChange,desktop.InputPending,restart.PlayError):
            raise
        except Exception as error:
            # 公共层按原异常类型决定是否允许断线诊断。不能把未知故障包装成可恢复的运行错误。
            # 保护层也会在异常后置停。由公共入口决定是否只记文字，不能因清理先置停而吞掉故障。
            pending=bool(vars(ctx).get("_payment") or vars(ctx).get("coffee_ticket") or clicks.delivery_unknown(ctx))
            incidents.signal(ctx,"exception",error=error,pending=pending,can_repeat=False)
            raise
    return guarded


def send(ctx,point):
    """交回原控制器做临按和焦点检查。已发不明或保护拒绝直接上抛。"""
    before=ctx.delivered
    prior=vars(ctx).get("_last_click")
    try:
        if point is None:
            choice=vars(ctx).get("_coffee_choice")
            if ctx.phase!="coffee_play" or not choice or choice[3] is not None:
                raise RuntimeError("缺少本杯选齐记录，未按空格")
            # 低帧率分身偶发漏掉 60 毫秒的空格。只给本杯切页额外留出采样时间。
            ctx.key("space",.10)
        else:
            ctx.click(*point)
    except RuntimeError as exc:
        # delivery 建立前撤销的请求不属于上一击，不能把上一击改记为本次失败。
        if vars(ctx).get("_last_click") is prior:
            incidents.signal(ctx,"blocked",error=exc,pending=ctx.delivered!=before,can_repeat=False)
        else:
            clicks.failed(ctx,"blocked",error=exc,pending=ctx.delivered!=before or clicks.delivery_unknown(ctx))
        raise
    if ctx.delivered!=before+1:
        clicks.failed(ctx,"blocked",pending=True)
        raise RuntimeError("点击回执数量异常，已保留现场")


def confirm_press(ctx,frame,phase):
    """只结清指定步骤刚刚实发的点击。迟到首发已确认后，不可再次消费同一回执。"""
    ctx.check()
    action=vars(ctx).get("_last_click")
    if (not action or action.phase!=phase or action.finished or action.uncertain
            or frame is None or frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch
            or not clicks.confirm(ctx,frame=frame)):
        clicks.failed(ctx,"receipt",frame=frame,pending=True,can_repeat=False)
        raise RuntimeError("咖啡点击与本步结果凭据不连续，保留现场，未重复操作")


def same_window(ctx,game,epoch):
    """仅对已经发出的输入和只读观察使用原窗连续性。移动前的识别、坐标和点击许可不延续。"""
    if ctx.focus_pending.is_set() or ctx.stop.is_set():
        return False
    return (ctx.game is game and ctx.focus_epoch==epoch or ctx.same_window_after_shift(game,epoch))


def record_round(ctx,ticket,game,epoch,sent):
    """只保留实际开局后的归属，后续纯平移须由控制器证明，并重新核验本号。"""
    ctx._coffee_scope=(ticket,game,epoch,ctx.task_id,ctx.energy_session,ctx.ledger,ctx.run_record,sent)


def sync_round(ctx):
    """只接续本次已经送达的营业或领取。查询账号在持键和提交之外，绝不挪用旧报价。"""
    state=vars(ctx)
    scope=state.get("_coffee_scope")
    if not scope:
        return False
    ticket,game,epoch,task,session,ledger,run,sent=scope
    if game is ctx.game and epoch==ctx.focus_epoch:
        return False
    # 同一控制器可能已完成上一轮并开始签发新票，旧范围不能为下一局续期。
    if ticket is not state.get("coffee_ticket") and ticket is not state.get("_coffee_delivered") and not any(
            state.get(key) is ticket for key in ("_failed_coffee_ticket","_coffee_failed_closed")):
        return False
    if ctx._frame is None and not ctx._committing and not ctx._watch.held.active:
        retrying.observe(ctx)
    if (not same_window(ctx,game,epoch) or ctx._committing or ctx._watch.held.active
            or state.get("_sent") is not True or state.get("_reward_quote") is not None
            or state.get("_coffee_claim_point") is not None or ctx.task_id!=task or not ctx.paid
            or ctx.delivered<sent or ctx.energy_session is not session or ctx.ledger is not ledger
            or ctx.run_record is not run or not ticket.owner or ticket.owner!=ledger.owner or session.key!=ticket.owner):
        raise RuntimeError("原局窗口、送达凭据或账号不连续，未沿用旧动作")
    pending=ticket is state.get("coffee_ticket")
    if (pending and (state.get("_payment") is not ticket or tuple(ledger.pending())!=(ticket,)
                     or ticket.stamp not in run.pending)
            or not pending and (state.get("_payment") is not None or ledger.pending() or run.pending)):
        raise RuntimeError("窗口移动后本局待核状态变化，未继续营业")
    from modules.management.resources import receipts
    receipts.check_day(ctx,ticket)
    current,now,count=ctx.game,ctx.focus_epoch,ctx.delivered
    if (session.verify_account(ctx)!=ticket.owner or ctx.game is not current or ctx.focus_epoch!=now
            or ctx.delivered!=count or ctx.focus_pending.is_set() or ctx.frame_epoch!=now
            or scope is not state.get("_coffee_scope") or not ctx.same_window_after_shift(game,epoch)):
        raise RuntimeError("原窗口移动后未核实同一账号，已保留本局")
    # 只更新送达后的观察范围。下一步仍由新帧核对步骤、订单、单价和控件。
    if pending and state.get("_coffee_delivered") is not ticket:
        opened=state.get("_coffee_opened")
        if not opened or opened[0] is not ticket or opened[1] is not game or state.get("_quote_epoch")!=epoch:
            raise RuntimeError("原营业开局凭据缺失，未继续")
        ctx._coffee_opened=ticket,current
    if pending and state.get("_coffee_delivered") is ticket and not receipts.coffee_delivery(ctx,ticket):
        raise RuntimeError("移动前的原领取缺少送达依据，已保留原票")
    # _coffee_epoch 保留实际领取代次，跨代次继续观察须由收据层查原点击，不能改写它绕过核验。
    ctx._quote_epoch=now
    ctx._coffee_panel=ctx._coffee_mix_tiles=None
    ctx._coffee_parts={}
    clicks.cancel_retry(ctx)
    record_round(ctx,ticket,current,now,sent)
    return True


@dataclass(frozen=True)
class PaymentIntent:
    """仅在同一次 click 的调用栈内存在，供登记后的独立复核比对。自身不授予输入。"""
    ticket:object
    task:str
    phase:str
    point:tuple
    game:object
    epoch:int
    delivered:int
    ledger:object
    session:object
    record:object
    listing:object
    claim:object
    peak:object
    daily:object
    previous:object
    frame:object


def send_payment(ctx,point):
    """原开局/领取只发一次。明确未按下且原票尚未提交时，锁外重新核号、定位和临按。"""
    from modules.control import screen_guard
    from modules.coffee import coffee_targets
    ticket=ctx.coffee_ticket
    task,phase,sent=ctx.task_id,ctx.phase,ctx.delivered
    game,epoch=ctx.game,ctx.focus_epoch
    ledger,session=ctx.ledger,ctx.energy_session
    outer=vars(ctx).get("_read_budget")
    budget=outer if outer is not None else [0]
    ctx._read_budget=budget
    deadline=min(ctx.end,time.monotonic()+24)
    def verify():
        ctx.check()
        if (ctx.delivered!=sent or ctx.phase!=phase or ctx.task_id!=task or ctx._committing
                or ctx._watch.held.active or not ctx.paid or ctx.focus_pending.is_set()
                or not same_window(ctx,game,epoch) or ctx._sent is not False
                or ctx.ledger is not ledger or ctx.energy_session is not session
                or ticket is not ctx.coffee_ticket or ticket is not ctx._payment
                or ticket.owner!=ledger.owner or ticket.owner!=session.key or ctx.stop.is_set()):
            raise RuntimeError("原票、窗口、账号或输入记录已变，未重新提交")
        if phase=="coffee_start":
            if vars(ctx).get("_reward_quote") is not ticket or ledger.pending():
                raise RuntimeError("开局已登记或签发状态不清，不再申请开局")
        elif (phase!="coffee_claim" or vars(ctx).get("_reward_quote") is not None
              or vars(ctx).get("_coffee_delivered") is not None or vars(ctx).get("_coffee_result") is not None
              or vars(ctx).get("_coffee_prepared") is not None
              or not vars(ctx).get("_coffee_opened") or ctx._coffee_opened[0] is not ticket
              or not any(t is ticket for t in ledger.pending())):
            raise RuntimeError("领取已准备提交或原局状态不明，不再申请领取")
    try:
        for _ in range(retrying.MAX_RETRIES+1):
            verify()
            if time.monotonic()>=deadline:
                break
            prior=vars(ctx).get("_last_click")
            if (vars(ctx).get("_coffee_intent") is not None
                    or vars(ctx).get("_coffee_payment_deadline") is not None):
                raise RuntimeError("已有本次营业按下请求，未再次提交")
            source=ctx._coffee_listing if phase=="coffee_start" else ctx._coffee_original
            ctx._coffee_intent=PaymentIntent(ticket,task,phase,point,ctx.game,ctx.focus_epoch,sent,
                    ledger,session,ctx.run_record,source,vars(ctx).get("_coffee_claim_point"),
                    vars(ctx).get("_peak_one"),vars(ctx).get("_daily_coffee"),prior,ctx._frame)
            # 看护的慢登记复核只能消耗这次请求的剩余时间，不能从复核时刻重新计时。
            ctx._coffee_payment_deadline=deadline
            try:
                try:
                    ctx.click(*point)
                finally:
                    ctx._coffee_intent=ctx._coffee_payment_deadline=None
            except screen_guard.NavChanged as error:
                # 只接受控制器明确撤销。送达数不变仍需查看这次意图和预留状态，不能推定未发。
                action=vars(ctx).get("_last_click")
                if (action is prior and phase!="coffee_start" or action is not prior and
                        (not action or action.phase!=phase or action.task!=task or action.before!=sent
                         or action.point!=point or action.attempted or action.sent_at or action.uncertain or action.retries
                         or action.finished or action.requested or not action.restricted)):
                    raise
                if action is prior:
                    # 开局 refresh_quote 可能在进入 delivery 前就撤销。此时没有本次左键的临按图。
                    incidents.signal(ctx,"motion",error=error,sent_count=0,can_repeat=False)
                else:
                    original=getattr(ctx._watch,"review_frame",None)
                    clicks.failed(ctx,"motion",frame=original,error=error,sent_count=0,pending=phase=="coffee_claim")
                verify()
                if not retrying.wait_retry(ctx,budget[0]+1,deadline=deadline,report=False):
                    break
                verify()
                point=coffee_targets.relocate_payment(ctx,point,verify=verify,deadline=deadline)
                verify()
                continue
            if ctx.delivered!=sent+1 or ctx._sent is not True:
                clicks.failed(ctx,"receipt",pending=True)
                raise RuntimeError("咖啡本次左键送达数或托管回报不符，保留原票")
            return
        raise RuntimeError("咖啡原按钮未在同一意图的限时内重新定位，未重复提交")
    finally:
        ctx._read_budget=outer


@dataclass(frozen=True)
class Press:
    """原焦点、任务、输入序号和本局绑定。只用于复核，不替代临按保护。"""
    start:tuple
    at:float
    epoch:int
    ticket:object

    @classmethod
    def before(cls,ctx):
        ctx.check()
        return cls((ctx.game,ctx.task_id,ctx.delivered),time.monotonic(),ctx.focus_epoch,vars(ctx).get("coffee_ticket"))

    def verify(self,ctx,frame):
        ctx.check()
        if (frame is None or frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch
                or not same_window(ctx,self.start[0],self.epoch)
                or self.start[1:]!=(ctx.task_id,ctx.delivered-1)
                or self.ticket is not vars(ctx).get("coffee_ticket")):
            clicks.failed(ctx,"blocked",frame=frame,pending=True)
            raise RuntimeError("原窗口、任务或输入凭据变化，未重复点击")

    def repeat_navigation(self,ctx,frame,kind,point,deadline):
        """只补一次普通导航。首发迟到导致补点撤销时沿用首发序号和原截止时间。"""
        from modules.control import screen_guard
        from modules.recovery import menu_recovery
        prior=vars(ctx).get("_last_click")
        self.repeat(ctx,frame,kind)
        try:
            next_press=Press.before(ctx)
            if time.monotonic()>=deadline:
                raise RuntimeError("导航已到原截止时间，未发送补点")
            if kind=="exit":
                if menu_recovery.try_exit(ctx,point):
                    return next_press
                clicks.failed(ctx,"motion",action="退出")
            else:
                try:
                    send(ctx,point)
                except (screen_guard.NavChanged,screen_guard.FrameUnclear,vision.TimedOverlay,retrying.FrameChanged):
                    if not clicks.restore_navigation_observation(ctx,prior,deadline=deadline):
                        raise
                    return self
                return next_press
            if not clicks.restore_navigation_observation(ctx,prior,deadline=deadline):
                raise RuntimeError("返回临按已变化且原凭据不连续，未继续发送")
            return self
        finally:
            clicks.cancel_retry(ctx)

    def repeat(self,ctx,frame,kind,*,details=None):
        """调用方须先确认原控件双帧稳定，按钮仍可用且结果未发生。"""
        self.verify(ctx,frame)
        if self.ticket is not None:
            from modules.coffee import coffee_targets
            coffee_targets.authorize(ctx,self.ticket)
        if clicks.retry_once(ctx,frame,kind=kind,same_page=True,same_target=True,unchanged=True) is not True:
            if ctx.phase=="coffee_play" and vars(ctx).get("_round_owner"):
                restart.fail(ctx,"coffee_marks",frame=frame,**(details or {}))
            raise RuntimeError("公共层未许可补点，已保留现场")
        try:
            self.verify(ctx,frame)
        except Exception:
            clicks.cancel_retry(ctx)
            raise


class ReadChecks:
    """同一步限时复核。已发送的静态回执可以用剩余时间只读观察，绝不延长输入许可。"""

    def __init__(self,ctx,deadline=None,*,observe_result=False):
        self.origin=Press.before(ctx)
        self.phase=ctx.phase
        self.deadline=min(ctx.end,deadline) if deadline is not None else ctx.end
        self.number=0
        self.observations=(retrying.observations(ctx,0,self.deadline)
                           if observe_result and deadline is not None else None)

    def _delay(self,ctx):
        self.number+=1
        if self.number<=retrying.MAX_RETRIES:
            if retrying.wait_retry(ctx,self.number,deadline=self.deadline,report=False):
                return True
            if self.observations is None:
                return False
            # 剩余时间装不下下一次完整退避。只允许观察结果，不再进入本次补点分支。
            self.number=retrying.MAX_RETRIES+1
        return self.observations is not None and next(self.observations,None) is not None

    def verify(self,ctx):
        ctx.check()
        mark=self.origin
        if mark.epoch!=ctx.focus_epoch or mark.start[0] is not ctx.game:
            # 纯平移后先取本代画面。黑帧只耗这一步剩余的公共次数，不拿旧图核窗或另起五轮。
            while (ctx._frame is None or ctx.frame_epoch!=ctx.focus_epoch):
                if (not ctx.same_read_scope(mark.start[0],mark.epoch) or ctx._committing or ctx._watch.held.active
                        or mark.start[1:]!=(ctx.task_id,ctx.delivered) or self.phase!=ctx.phase
                        or mark.ticket is not vars(ctx).get("coffee_ticket") or time.monotonic()>=self.deadline):
                    break
                fresh=retrying.observe(ctx)
                if fresh is not None and fresh is ctx._frame and ctx.frame_epoch==ctx.focus_epoch:
                    break
                clicks.failed(ctx,"motion",frame=fresh,target_valid=False)
                if not self._delay(ctx):
                    raise RuntimeError("移动后没有核实原窗口的新画面，未沿用旧位置")
        if (ctx.phase!=self.phase or not same_window(ctx,mark.start[0],mark.epoch)
                or mark.start[1:]!=(ctx.task_id,ctx.delivered)
                or mark.ticket is not vars(ctx).get("coffee_ticket") or ctx._committing):
            clicks.failed(ctx,"blocked",pending=True)
            raise RuntimeError("咖啡复核期间原窗口、票据或已发输入变化，未继续")
        if mark.epoch!=ctx.focus_epoch or mark.start[0] is not ctx.game:
            sync_round(ctx)
            self.origin=Press((ctx.game,ctx.task_id,ctx.delivered),mark.at,ctx.focus_epoch,mark.ticket)

    def reread(self,ctx,code,frame,*,error=None,reported=False,**details):
        """短动画结束才留首个判断帧。按公共节奏立即、1、2、3、4 秒取新画面。"""
        if not reported:
            clicks.failed(ctx,code,frame=frame,error=error,**details)
        self.verify(ctx)
        if not self._delay(ctx):
            return False
        self.verify(ctx)
        ctx._coffee_panel=None
        return True

    def wait(self,ctx,code,frame,*,error=None,**details):
        """只在独立玩法内把耗尽交公共退出。菜单、收据与退出使用 reread 交还原有保护。"""
        # 先登记触发缺读的实际帧。片尾观察可能换帧，不得让下一张截图顶替该判定。
        clicks.failed(ctx,code,frame=frame,error=error,**details)
        if ctx.task_id=="peak" and self.phase=="coffee_play" and not isinstance(error,vision.ResourcePrompt):
            from modules.coffee import coffee_peak
            self.verify(ctx)
            if coffee_peak.watch(ctx,frame,missing=True,deadline=self.deadline):
                return
        if not self.reread(ctx,code,frame,error=error,reported=True,**details):
            restart.fail(ctx,code,frame=frame,error=error,**details)


def repeat_withdrawn(ctx,prior,delivered):
    """只判断补点临按被撤销后能否继续观察首发结果。绝不恢复旧许可或签发下一次点击。"""
    ctx.check()
    action=vars(ctx).get("_last_click")
    if (not prior or ctx.delivered!=delivered or ctx._committing or ctx._watch.held.active
            or not ctx.same_read_scope(prior.game,prior.epoch) or prior.before+1!=delivered
            or not prior.sent_at or prior.uncertain or prior.task!=ctx.task_id or prior.phase!=ctx.phase):
        return False
    # 取证阶段即撤销时，尚未进入 delivery。已进入时必须是同一次未交系统的补点。
    return bool(action is prior or action and action.before==delivered and action.retries==1
                and action.phase==prior.phase and action.task==prior.task
                and not (action.attempted or action.sent_at or action.uncertain or action.requested))


def material(ctx,frame,stage,order,point,base,mark,*,cup=None,sent_count=None,checks=None):
    """真为补点已送达，假为留在首发回读，空值为本杯不再申请补点。"""
    from modules.control import screen_guard
    from modules.coffee.coffee_recipe import _recipe, _click_order, RecipeMoving, _first_card, _same_card
    from modules.coffee.coffee_counter import _stage, _counter
    mark.verify(ctx,frame)
    wanted,checked=order
    original,epoch=base
    checks=checks or ReadChecks(ctx)
    details=dict(expected=stage,cup=cup,sent_count=sent_count,selected=len(checked),wanted=len(wanted))
    # 保留首张未见勾选的原图，即使下一帧已生效也能对时。
    clicks.failed(ctx,"same_page",frame=frame,same_page=True,order_same=True,**details)
    # 已等过勾选动画，立即读新帧确认同单原格，最后由公共入口授权一次补点。
    fresh=retrying.observe(ctx)
    if fresh is None:
        checks.wait(ctx,"coffee_transition",fresh,**details)
        return False
    mark.verify(ctx,fresh)
    if epoch!=ctx.focus_epoch:
        # 已选动作只读后继，不向移动后的新窗口位置移交旧补点权限。
        sync_round(ctx)
        return False
    # 货架双标题、计时、首单与勾选均在时先用局部依据；只有工位缺失才读整页找弹窗。
    counter=_counter(fresh) if vision.clear_frame(fresh) else None
    if not counter:
        page=vision.recognized(fresh).safe()
        if page.has("营业失败","营业完成","营业结束","暂停中"):
            return False
        if page.blocking_notice() or page.has("领取","是否","支付","购买","消耗","补充","重开"):
            clicks.failed(ctx,"blocked",frame=fresh,pending=True)
            raise RuntimeError("选料回读时出现额外提示，未补点")
        checks.wait(ctx,"coffee_transition",fresh,**details)
        return False
    if _stage(counter)!=stage:
        return False
    try:
        listing=_recipe(ctx,fresh,stage,cup=cup,sent_count=sent_count,prior=wanted,settling=True)
        current_card=_first_card(fresh)
    except RecipeMoving as exc:
        checks.wait(ctx,"coffee_order",fresh,error=exc,**{**details,**exc.details})
        return False
    same=_same_card(original,current_card)
    # 头像弱读不能证明换客，也不能授予补点。保留原单首发，用剩余次数重读原顾客与勾选。
    if not same and listing[0]==wanted and listing[1] in (checked,checked.union((point,))):
        checks.wait(ctx,"coffee_order",fresh,order_same=False,**details)
        return None if point in listing[1] else False  # 已见目标勾选，只读后继，不能再补。
    if same and listing[0]==wanted and listing[1]==checked.union((point,)):
        # 首发已经出现勾选。撤销补点资格，交外层按原配方核实并结清唯一一次回执。
        # 下一帧扫光使对勾变暗时也只能等待，不能再为这格申请补点。
        return None
    if (listing!=order or point not in wanted or point in checked
            or epoch!=ctx.focus_epoch or not same):
        details=dict(expected=stage,cup=cup,sent_count=sent_count,selected=len(listing[1]),
                     wanted=len(listing[0]),order_same=same and listing[0]==wanted)
        clicks.failed(ctx,"coffee_marks",frame=fresh,**details)
        restart.fail(ctx,"coffee_marks",frame=fresh,**details)
    details=dict(expected=stage,cup=cup,sent_count=sent_count,selected=len(checked),wanted=len(wanted),order_same=True)
    if time.monotonic()>=checks.deadline:
        restart.fail(ctx,"timeout",frame=fresh,**details)
    prior=vars(ctx).get("_last_click")
    mark.repeat(ctx,fresh,"select",details=details)
    delivered=ctx.delivered
    try:
        target=_click_order(ctx,counter,fresh,stage,order,point,cup=cup,sent_count=sent_count,
                            repeat=True,checks=checks,material_base=base)
        if target is None:
            # 迟到勾选或已经切页，原授权已撤销。交还制作循环读结果，不能再申请一次。
            return None
    except (screen_guard.OrderChanged,screen_guard.FrameUnclear,RecipeMoving,vision.TimedOverlay,retrying.FrameChanged) as exc:
        if isinstance(exc,RecipeMoving):
            details.update(exc.details)
        if not repeat_withdrawn(ctx,prior,delivered):
            clicks.failed(ctx,"blocked",error=exc,pending=True,**details)
            raise
        withdrawn=vars(ctx).get("_last_click")
        used=checks.number
        checks.wait(ctx,"coffee_marks",vars(ctx).get("_frame"),error=exc,**details)
        # 只有进入 delivery 后证实未交系统的补点才可退回首发观察。峰值终局抢占等待时不恢复。
        if (checks.number>used and time.monotonic()<checks.deadline
                and withdrawn is not prior and vars(ctx).get("_last_click") is withdrawn
                and ctx.game is mark.start[0] and ctx.focus_epoch==mark.epoch==epoch
                and mark.start[1:]==(ctx.task_id,ctx.delivered-1) and ctx.delivered==delivered
                and mark.ticket is vars(ctx).get("coffee_ticket") and prior.coffee_key==(stage,point)
                and point in wanted and point not in checked
                and clicks.restore_unissued(ctx,prior) is True):
            # 保留 pending 中的原格和顾客。外层重取完整订单与勾选，再走公共授权。
            ctx._coffee_parts={}
            return False
        return None
    return True

