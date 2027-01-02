"""只负责精力和行程的非消费入口与取消。由业务提供原页、原控件和到达页的识别依据。"""
from modules.recovery import clicks, incidents, retrying, run_trace
from modules.management.resources import receipts
from modules.control import screen_guard
from modules.control.vision import vision


def operate(ctx,point,source,*,kind,original,result,locate,owner=None,known_balance=None):
    """只允许原业务给本次原控件重定位。结果清楚立即返回，复点仍须公共一次性许可。"""
    game,epoch,phase=ctx.game,ctx.focus_epoch,ctx.phase
    session=vars(ctx).get("energy_session")
    task,user=ctx.task_id,getattr(session,"key",None)

    def check(*,observing=False,preparing=False):
        """已发后可跟随原窗平移观察结果，旧代次不能授权补点。"""
        ctx.check()
        same=ctx.game is game and ctx.focus_epoch==epoch
        if not same and (observing and sent>initial or preparing and sent==initial):
            same=ctx.same_read_scope(game,epoch)
        if (not same or ctx.focus_pending.is_set()
                or ctx.task_id!=task or vars(ctx).get("energy_session") is not session
                or getattr(session,"key",None)!=user
                or ctx.phase!=phase or ctx.delivered!=sent):
            if sent>initial and sent==ctx.delivered and not ctx.focus_pending.is_set() and ctx.focus_epoch==epoch:
                clicks.failed(ctx,"blocked")
            raise RuntimeError("核对点击结果时窗口、阶段或输入发生变化，未再按下")

    def matches(frame):
        """先核原页和未生效，再找本帧唯一控件。取消、纸券和加号各自重验，不比较旧位置背景。"""
        nonlocal point
        if not original(frame):
            return False
        fresh=locate(frame)
        if fresh is None:
            return False
        point=fresh
        return True

    def read_result(*,test_original=True):
        """列表已核同帧双份余额和报价。只有余额未知或跨恢复点发生变化时再看相邻帧。"""
        frame=retrying.observe(ctx)
        check(observing=True)
        if frame is None or frame is not ctx._frame or not ctx.same_window_after_shift(game,epoch):
            return None,None,False
        first_game,first_epoch=ctx.game,ctx.focus_epoch
        try:
            value=result(frame)
            if value is None:
                return frame,None,test_original and first_game is game and first_epoch==epoch and matches(frame)
            if kind=="open" or (known_balance is not None and value==known_balance):
                return confirmed(frame,value)
            # 补核发生变化的余额，缺字或不一致时整组作废，下一轮重新取证。
            ctx.wait(.24)
            frame=retrying.observe(ctx)
            check(observing=True)
            if ctx.game is not first_game or ctx.focus_epoch!=first_epoch:
                return frame,None,False
            second=result(frame) if frame is not None and frame is ctx._frame else None
            if second==value:
                return confirmed(frame,value)
            clicks.failed(ctx,"read" if second is None else "unstable",frame=frame)
        except vision.TimedOverlay as error:
            clicks.failed(ctx,"wrong_view",frame=frame,error=error)
        except vision.ResourcePrompt as error:
            # 收费、登录和明确的确认提示不能作为短遮挡放行。
            clicks.failed(ctx,"blocked",frame=frame,error=error)
            raise
        return frame,None,False

    def confirmed(frame,value):
        """包括补点复核期间才到达的结果，只按当前送达记录结清。"""
        check(observing=True)
        if frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
            # 读到后继至确认之间发生纯平移。作废旧帧和补点资格，只用本轮剩余次数观察原单。
            clicks.failed(ctx,"motion",frame=frame)
            return None,None,False
        if not clicks.confirm(ctx,frame=frame):
            clicks.failed(ctx,"wrong_view",frame=frame)
            raise RuntimeError("没有确认同一窗口的本次点击，未继续")
        return frame,value,False

    def wait_result(until):
        """已失去补点资格。仅在本次面板观察窗口内等迟到结果，绝不查找原按钮或重新输入。"""
        for _ in retrying.observations(ctx,0,until):
            check(observing=True)
            frame,value,_=read_result(test_original=False)
            if value is not None:
                return frame,value
        raise retrying.FrameChanged("资源面板后继仍未读清，保留已发动作，未再次点击")

    def send(attempt,basis):
        """只重建看护明确拒绝且未发生按下的原意图。已经申请过补点的动作不能重新领额度。"""
        nonlocal point,game,epoch
        outer=vars(ctx).get("_read_budget")
        budget=outer if outer is not None else [0]
        ctx._read_budget=budget
        try:
            for _ in range(retrying.MAX_RETRIES+1):
                check(preparing=not attempt)
                if ctx.game is game and ctx.focus_epoch==epoch and basis is ctx._frame and ctx.frame_epoch==epoch:
                    previous=vars(ctx).get("_last_click")
                    run_trace.event(ctx,"资源控件复核",{"实测横坐标":point[0],"实测纵坐标":point[1],
                                    "原号已绑定":user is not None,"补点":bool(attempt),"重定位次数":budget[0]},origin=True)
                    try:
                        ctx.click(*point)
                        return
                    except (screen_guard.NavChanged,screen_guard.FrameUnclear):
                        act=vars(ctx).get("_last_click")
                        # 临按未找到新控件时也可能抛 FrameUnclear。只接本次明确未交系统的首发。
                        if (attempt or act is previous or not clicks.unsent(ctx,act)
                                or act.phase!=phase or act.task!=task or act.before!=sent or ctx.focus_pending.is_set()):
                            raise
                elif attempt:
                    raise retrying.FrameChanged("补点前实际取景已变，撤回原许可")
                else:
                    # 在创建点击前已经发生平移。只延续原任务的只读范围，绝不向旧点发出第一下。
                    run_trace.event(ctx,"资源控件重新取景",{"已送达":False,"重定位次数":budget[0]},origin=True)
                receipts.require_settled(ctx)
                if phase=="refill_open":
                    ctx._refill_opening=None
                while retrying.wait_retry(ctx,budget[0]+1,deadline=ctx.end,report=False):
                    frame=retrying.observe(ctx)
                    if frame is None:
                        continue
                    if ctx.game is not game or ctx.focus_epoch!=epoch:
                        # 只保留任务归属。新位置须重新取得原号、原页面和控件，不能续用旧点。
                        if (not ctx.same_window_after_shift(game,epoch) or ctx.delivered!=sent
                                or ctx.phase!=phase or ctx.task_id!=task or ctx.energy_session is not session):
                            raise retrying.FrameChanged("操作前原窗口或任务已经变化，未按下")
                        game,epoch=ctx.game,ctx.focus_epoch
                    check()
                    if user is not None:
                        if session.verify_account(ctx)!=user:
                            incidents.signal(ctx,"uid",frame=ctx._frame)
                            raise RuntimeError("重定位前未核实同一账号，未按下")
                        # 已核准本轮原号时核验只读绑定，复用刚刚取得的本页帧。
                        # 核号另取过图则需重新取得面板，不能把核号图直接当成操作依据。
                        if frame is not ctx._frame:
                            frame=retrying.observe(ctx)
                        check(preparing=True)
                    if frame is None or frame is not ctx._frame or ctx.frame_epoch!=epoch or ctx.game is not game:
                        continue
                    try:
                        # 原始点击还没有临按前余额。由完整原页定位器重验，不能套用已发送的回读条件。
                        current=locate(frame) if phase!="travel_info" or original(frame) else None
                    except vision.TimedOverlay as exc:
                        incidents.signal(ctx,"wrong_view",frame=frame,error=exc)
                        continue
                    if current is None:
                        incidents.signal(ctx,"read",frame=frame,target_valid=False,attempt=budget[0])
                        continue
                    check(preparing=True)
                    if ctx.game is not game or ctx.focus_epoch!=epoch or ctx._frame is not frame:
                        continue
                    receipts.require_settled(ctx)
                    basis,point=frame,current
                    break
                else:
                    raise retrying.FrameChanged("原资源控件仍未读清，未按下")
            raise retrying.FrameChanged("本次资源控件重定位额度已用完，未按下")
        finally:
            ctx._read_budget=outer

    if (source is None or source is not ctx._frame or point is None or ctx.frame_epoch!=epoch or ctx.focus_pending.is_set()
            or (owner is not None and owner!=user)):
        incidents.signal(ctx,"wrong_view",frame=source)
        raise RuntimeError("原页或原账号发生变化，未输入")
    initial=sent=ctx.delivered
    # 先等过渡，再读结果。只有首次点击连续留在原页，才可能进入第二次。
    for attempt in range(2):
        requested=vars(ctx).get("_last_click") if attempt else None
        try:
            if attempt:
                receipts.require_settled(ctx)
                if user is None or ctx.energy_session.verify_account(ctx)!=user:
                    clicks.failed(ctx,"uid")
                    raise RuntimeError("补点前没有确认原账号，未继续")
                check(observing=True)
                # 公共许可只对一次有效。重新检查原控件后还要经过控制器移动及临按复核。
                current,value,unchanged=read_result()
                if value is not None:
                    return current,value
                if requested is None or requested is not vars(ctx).get("_last_click") or not requested.requested:
                    clicks.failed(ctx,"motion",frame=current)
                    raise RuntimeError("原点击的补点许可已变化，未按下")
                if not unchanged:
                    # cancel_retry 会把原点击关票。等待迟到回执期间只观察，留到 finally 统一撤销。
                    clicks.failed(ctx,"motion",frame=current)
                    return wait_result(until)
                receipts.require_settled(ctx)
            # 已发送的异常由公共 delivery 记录，业务不把它降级为按钮缺字。
            before=sent
            send(attempt,current if attempt else source)
        finally:
            # 核号、回读或停止发生在进入 delivery 之前时，也不能留下可跨步复用的补点请求。
            if requested is not None and requested is vars(ctx).get("_last_click") and requested.requested:
                clicks.cancel_retry(ctx)
        if ctx.delivered!=before+1:
            clicks.failed(ctx,"blocked")
            raise RuntimeError("没有核实本次点击的唯一送达记录，未再发出")
        sent+=1
        check(observing=True)
        until=retrying.static_window(ctx)
        # 初读前给原面板淡入淡出时间。等待与每轮取图都在松键之后，不重走点击或导航。
        # 精力和行程窗在松开 0.40 秒时实测都只有底板。打开时等文字淡入，关闭时仍走快读。
        # 实机精力窗 0.72 秒时两键还在淡入，避免把半透明按钮交给整套补读。
        ctx.wait((.92 if phase=="refill_open" else .72) if kind=="open" else .40)
        frame,value,unchanged=read_result(test_original=not attempt and user is not None)
        if value is None:
            clicks.failed(ctx,"same_page" if unchanged else "read",frame=frame)
            number=0
            for number in retrying.read_rounds(ctx,deadline=ctx.end,frame=frame,report=False):
                frame,value,valid=read_result(test_original=unchanged)
                # 任一帧出现其他页面、暗场或半份结果，就永久撤销本次补点资格。
                unchanged=unchanged and valid
                if value is not None:
                    break
            else:
                # 阶段时限提前截断时不再申请输入。即使读清原控件也要有两次独立证据。
                if not unchanged or attempt or number!=retrying.MAX_RETRIES:
                    return wait_result(until)
        if value is not None:
            return frame,value
        check()
        receipts.require_settled(ctx)
        check()
        if clicks.retry_once(ctx,frame,kind=kind,same_page=unchanged,
                             same_target=unchanged,unchanged=unchanged) is not True:
            raise RuntimeError("未获准重新点击，保留当前页面")

