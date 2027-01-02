"""红藤点击回执。发送仍使用原控制器，留图和一次补点的裁定均由公共层执行。"""
from contextlib import contextmanager
from dataclasses import dataclass
import time

from modules.recovery import clicks, restart
from modules.vine import reading


def _reported_motion(ctx,error,sent):
    """只有原动作还未尝试且本轮已记下同一异常，才合并向上转报。新图上的新异常仍单列。"""
    from modules.recovery import failure_scene
    if ctx.delivered!=sent or not clicks.unsent(ctx,vars(ctx).get("_last_click")):
        return False
    note=failure_scene.recorded(error)
    return bool(note and note.run is getattr(ctx.run_record,"_scene_run",None)
                and note.code in ("motion","blocked","nav_pointer"))


def returned(ctx,act):
    """只认原控制器已登记的唯一送达与已松手。结果仍待查，绝不据此重发。"""
    watch=vars(ctx).get("_watch")
    return bool(act and act.task==ctx.task_id and act.before+1==ctx.delivered and act.sent_at
                and not ctx._committing and not ctx.stop.is_set() and watch and watch.held
                and not watch.held.active and not watch.held.channel_failed and watch.release_error is None)


def crown_released(ctx,act,bound):
    """只认本次双冠已按下且已松开。中断标记只允许同窗纯平移后观察，绝不为下一次拖动出证。"""
    game,task,phase,epoch,sent,owner,cycle=bound
    if (not returned(ctx,act) or not act.attempted or act is not vars(ctx).get("_last_click") or act.before!=sent
            or act.retries or act.requested or act.finished or act.game is not game or act.epoch!=epoch
            or act.phase!=phase or ctx.phase!=phase or task!="vine" or task!=ctx.task_id
            or owner!=vars(ctx).get("_menu_owner") or cycle!=vars(ctx).get("cycle_owner")
            or ctx.focus_pending.is_set() or not ctx.same_read_scope(game,epoch)):
        return False
    mark=vars(ctx).get("_crown_interrupted")
    if not act.uncertain and mark is None:
        return True
    return bool(mark and mark[0] is act and mark[1]==sent and ctx.focus_epoch!=epoch)


@contextmanager
def sending(ctx,*,pending=False,crown=False):
    """仅包住一次真实输入。拒绝和松键异常在这里留首次证据，保护异常继续向上传递。"""
    sent=ctx.delivered
    epoch=ctx.focus_epoch
    gesture=reading.scope(ctx) if crown else None
    try:
        if time.monotonic()>=reading.deadline(ctx):
            raise RuntimeError("红藤当前步骤已到期，未发送")
        yield
        if ctx.delivered!=sent+1:
            raise RuntimeError("红藤输入没有唯一回执，未再次发送")
        if crown:
            if not crown_released(ctx,vars(ctx).get("_last_click"),gesture):
                raise RuntimeError("双冠拖动的原窗、按下或松键未核实，保留现场")
        elif epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
            # Controller.click 可能在送达后、停顿期间失焦。先让调用者登记待核动作，再由看护恢复。
            act=vars(ctx).get("_last_click")
            if (not returned(ctx,act) or act.before!=sent or act.phase!=ctx.phase
                    or not any(vars(ctx).get(key) is not None for key in (
                        "_hand_step","_vine_submit","_vine_store","_vine_turn_target","_vine_speed_target"))
                    and act.uncertain):
                raise RuntimeError("红藤输入或松键结果不明，未再次发送")
    except Exception as exc:
        # 这里只报告原错误。急停、账号、遮挡、权限等保护都不能变成重开许可。
        from modules.control import screen_guard
        rejected=isinstance(exc,screen_guard.NavChanged) and ctx.delivered==sent
        if not rejected or not _reported_motion(ctx,exc,sent):
            clicks.failed(ctx,"motion" if rejected else "blocked",error=exc,
                          pending=not rejected and (pending or ctx.delivered!=sent),sent_count=ctx.delivered-sent)
        raise


def unsent(ctx,bound):
    """仅用于看护显式撤销临按的分支。送达计数相同也不能盖过不确定标志或未清支付。"""
    ctx.check()
    act=vars(ctx).get("_last_click")
    return (reading.same_scope(ctx,bound) and not ctx.focus_pending.is_set()
            and not vars(ctx).get("_committing") and vars(ctx).get("_payment") is None
            and vars(ctx).get("_sent",False) is not None and not clicks.pending_store(ctx)
            and (not vars(ctx).get("_sent") or ctx.phase=="vine_exit" and vars(ctx).get("_vine_settled_exit")
                 and ctx.ledger and not ctx.ledger.pending()) and not vars(ctx).get("cost_token")
            and not (act and act.before==bound[4] and (act.attempted or act.sent_at or act.uncertain or act.retries or act.requested)))


@dataclass(frozen=True,repr=False)
class RecheckedPoint:
    """重定位另取了相邻复核帧时，落点必须明确属于该末帧。"""
    frame:object
    x:int
    y:int


def once(ctx,x,y,*,pending=False,relocate=None,until=None):
    """看护明确未按下才可重新取证。每次由同一业务重建本帧身份和落点，最多一次送达。"""
    from modules.control import screen_guard
    def send(point):
        source=ctx._frame
        epoch=ctx.frame_epoch
        with sending(ctx,pending=pending):
            ctx.check()
            if source is None or source is not ctx._frame or epoch!=ctx.focus_epoch:
                raise screen_guard.NavChanged("临按原帧已失效，未按下")
            ctx.click(*point)
    if relocate is None:
        send((x,y))
        return
    step=reading.Step(ctx,until=until)
    try:
        send((x,y))
        return
    except screen_guard.NavChanged as error:
        if not unsent(ctx,step.bound):
            raise
        clicks.failed(ctx,"motion",error=error,sent_count=0,first_x=x,first_y=y)
    for frame in step.after(ctx._frame):
        if frame is None or not unsent(ctx,step.bound) or frame is not ctx._frame:
            continue
        epoch=ctx.frame_epoch
        point=relocate(frame)
        if isinstance(point,RecheckedPoint):
            if (point.frame is None or point.frame is frame or point.frame is not ctx._frame
                    or ctx.frame_epoch!=epoch or epoch!=ctx.focus_epoch):
                continue
            step.frame=frame=point.frame
            point=(point.x,point.y)
        if not point or not step.check() or ctx._frame is not frame:
            continue
        try:
            send(point)
            return
        except screen_guard.NavChanged as error:
            if not unsent(ctx,step.bound):
                raise
            clicks.failed(ctx,"motion",error=error,sent_count=0,first_x=x,first_y=y,
                          next_x=point[0],next_y=point[1],offset_x=point[0]-x,offset_y=point[1]-y)
    raise screen_guard.NavChanged("未按下，原步骤在限定补读内仍未重新定位")


def go_back(ctx,button,inspect,*,kind="exit"):
    """回到公共退出看护。临按未送才可返回 False，送达后需本页专属证据。"""
    from modules.recovery import menu_recovery
    def send(frame,target):
        try:
            return menu_recovery.try_exit(ctx,(target.x,target.y))
        except Exception as exc:
            clicks.failed(ctx,"blocked",error=exc,expected="结算")
            raise
    return ordinary(ctx,button,kind,inspect,send)


def ordinary(ctx,button,action,inspect,send,*,playing=False,control_kind=None):
    """普通导航。inspect 只读，返回真表示目标页、空值表示证据不足、按钮表示完整原页。
    仅在未发离店的重定位中，False 表示已核实详情遮挡，交回商店。已发不会走这条路径。
    完整目标页一经查实即返回。只有连续复核原目标且动画观察期已过才允许申请补点。
    任何证据断裂均使本次重复资格失效。两次发送都由 send 重新建立控制器绑定。
    """
    try:
        return _ordinary(ctx,button,action,inspect,send,playing=playing,control_kind=control_kind)
    finally:
        # 已批准但因窗口变化、迟到回读等原因未使用的补点不能流到下一操作。
        clicks.cancel_retry(ctx)


def _turn_fade(kind,frame,elapsed):
    """已送达的免费导航短时等待过场。只允许等新帧，不据此判断成功或补点。"""
    # 回合横幅和牌型表关闭都有短时叠画。任何一步已出现后继就直接由 inspect 确认。
    span={"下一回合":4.5,"回合开始":2.0,"查看牌型":1.0,"收起牌型":1.0,
          "展开包厢":2.6,"选择难度":2.6,"结算常规回合":3.7,"返回角色页":3.2}.get(kind,0.)
    if elapsed>=span:
        return False
    from modules.control.vision import vision
    page=vision.frame_page(frame)
    # 进入第 5 回合时底部提示先亮，左边的回合标题仍在淡入。只等后继，不确认也不点空白。
    if (page is None or page.blocking_notice() or page.has("确认","取消","提示","网络","登录","领取",
            "行程","购买","消耗","放弃","结算","失败","教学","退出","充值","下一回合")
            or kind!="下一回合" and page.has("点击空白处继续")):
        return False
    if kind=="展开包厢":
        # 红蔷薇实机右侧已显示难度 VIII，左栏仍只画出七行。仅等列表展开，不能据此选关。
        from modules.vine.strategy import vine_ui
        return vine_ui.room_title(page)
    # 已送达且未命中原控件和明确异常，沿用本次动画时限。过场里出现残留字也不算翻页失败。
    return True


def _ordinary(ctx,button,action,inspect,send,*,playing,control_kind):
    owner=vars(ctx).get("_menu_owner")
    task=ctx.task_id
    settled=vars(ctx).get("_vine_settled_exit") if ctx.phase=="vine_exit" else None
    # 手动胜局领取没有菜单交接。只有 exit_for 已验证的本次结清身份能补充原号约束。
    receipt_owner=settled.token.owner if settled else None
    # 显式接手的普通牌桌也可能没有菜单交接。只认本次在桌上核过号、尚未被中断的等待器。
    gate=vars(ctx).get("vine_focus") if task=="vine" and not owner and not settled else None
    table_owner=getattr(gate,"owner",None)
    identity=owner or receipt_owner or table_owner
    account=vars(ctx).get("cycle_owner")
    def same_owner():
        return (ctx.task_id==task and owner==vars(ctx).get("_menu_owner")
                and (not table_owner or gate is vars(ctx).get("vine_focus") and gate.owner==table_owner
                     and gate.game is ctx.game and not gate.pending.is_set() and gate.run is ctx.run_record
                     and gate.session is vars(ctx).get("energy_session") and gate.book is vars(ctx).get("vine_book")
                     and getattr(gate.session,"key",None) in (None,table_owner)
                     and getattr(gate.book,"owner",None) in (None,table_owner))
                and account==vars(ctx).get("cycle_owner") and (not settled or
                    settled is vars(ctx).get("_vine_settled_exit") and receipt_owner==ctx.ledger.owner
                    and receipt_owner==ctx.energy_session.key and owner in (None,receipt_owner)))
    game,epoch,phase=ctx.game,ctx.focus_epoch,ctx.phase
    # 结算送达后先放胜利横幅，跳过行程奖励后先翻回列表。观察期间禁止重新发出原操作。
    fade_kind=control_kind if playing else {"vine_finish":"结算常规回合","vine_skip":"返回角色页"}.get(phase)
    if phase=="vine_intro" and action=="open" and not playing:
        fade_kind="展开包厢"
    if phase=="vine_select" and action=="select" and button.text.startswith("难度"):
        fade_kind="选择难度"
    sent=ctx.delivered
    # 已发普通点击与尚未按下的意图分开处理，补点不得重新申请未发重试。
    from modules.control import screen_guard
    source=ctx._frame
    from modules.vine.strategy import vine_ui
    from modules.vine.table import same_navigation
    frame=ctx._frame
    for attempt in (0,1):
        ctx.check()
        if (ctx.phase!=phase or not same_owner() or ctx.delivered!=sent+attempt or ctx.focus_pending.is_set()
                or not ctx.same_read_scope(game,epoch)):
            clicks.failed(ctx,"blocked",frame=frame)
            raise RuntimeError("导航所属窗口或操作已变，保留现场")
        bound=reading.scope(ctx)
        previous=vars(ctx).get("_last_click")
        try:
            if (ctx.game is not game or ctx.focus_epoch!=epoch or ctx.frame_epoch!=epoch
                    or frame is None or frame is not ctx._frame):
                raise screen_guard.NavChanged("本次原点已失效，先在当前窗口重新核实")
            accepted=send(frame,button)
        except screen_guard.NavChanged as exc:
            if not _reported_motion(ctx,exc,sent):
                clicks.failed(ctx,"motion",error=exc,frame=frame,pending=ctx.delivered!=sent)
            if attempt or not unsent(ctx,bound):
                raise
            accepted=False
            relocation=reading.Step(ctx)
            # 输入端已留临按原图。指针让位后先取新图，不能把发送前的旧图再当成一次漏读。
            for fresh in relocation.frames():
                if fresh is None:
                    continue
                target=inspect(fresh)
                # 识别期间可能刚完成平移，上一代的到达页同样不能作证。
                if not relocation.check() or fresh is not ctx._frame or not same_owner():
                    continue
                if target is True:
                    return True
                if target is False and control_kind=="下一回合" and unsent(ctx,bound):
                    return False
                if (not same_navigation(control_kind or phase,button,target)
                        or not unsent(ctx,bound) or ctx._frame is not fresh):
                    continue
                source=frame=fresh
                # 本次未发且已完整重读，后续回执只相对本帧记账。
                game,epoch=ctx.game,ctx.focus_epoch
                button=target
                try:
                    accepted=send(frame,button)
                except screen_guard.NavChanged as error:
                    if not _reported_motion(ctx,error,sent):
                        clicks.failed(ctx,"motion",error=error,pending=ctx.delivered!=sent)
                    if not unsent(ctx,bound):
                        raise
                    continue
                if accepted:
                    break
            if not accepted:
                raise
        except Exception as exc:
            clicks.failed(ctx,"blocked",error=exc,pending=ctx.delivered!=sent+attempt)
            raise
        if not accepted:
            # 退出看护已在临按原帧记录本次未发。不要再把早一帧的业务画面记成另一次故障。
            current=vars(ctx).get("_last_click")
            if current is None or current is previous or not current.failed or current.before!=sent+attempt:
                clicks.failed(ctx,"motion",frame=frame)
            if not attempt and unsent(ctx,bound):
                return False
            raise RuntimeError("未核实本次导航，禁止继续点击")
        began=time.monotonic()
        # 角色展开或结算加载可能超过普通按钮扫光时间，按公共轮次和本阶段截止取新证据。
        step=reading.Step(ctx,pending=True)
        # 只有从发送起一直可见的原按钮才允许申请补点。读数一旦断开，后续只找结果。
        steady=True
        requested=False
        permitted=False
        for frame in step.watch():
            same=0
            while frame is not None:
                shifted=ctx.game is not game or ctx.focus_epoch!=epoch
                if (not same_owner() or shifted and not ctx.same_window_after_shift(game,epoch)
                        or ctx.phase!=phase or ctx.delivered!=sent+attempt+1):
                    clicks.failed(ctx,"blocked",frame=frame,pending=True)
                    raise RuntimeError("导航回读期间发生切窗或其他输入，禁止补点")
                if shifted:
                    # 已发动作仍可用当前页核实结果。移动前后的按钮不能拼成“原点未生效”。
                    steady=False
                    requested=False
                    # 原代次不能再按。这里只撤销本地意图，先留住原点击供平移后只读 confirm。
                    # 公共 cancel_retry 会封存原动作，故在 ordinary 的 finally 统一收回未用许可。
                try:
                    evidence=inspect(frame)
                except Exception as exc:
                    clicks.failed(ctx,"wrong_view",frame=frame,error=exc)
                    raise
                if not step.check() or frame is not ctx._frame:
                    break
                if evidence is True:
                    if not clicks.confirm(ctx,frame=frame):
                        clicks.failed(ctx,"receipt",frame=frame,pending=True)
                        raise RuntimeError("导航结果未能对应本次送达，未补点")
                    return True
                if evidence is None and fade_kind and _turn_fade(fade_kind,frame,time.monotonic()-began):
                    # 原按钮已消失，立即撤销重复资格。新帧一旦能确认则直接返回，不等完整时限。
                    if steady:
                        ctx.log(f"{fade_kind} · 已进入过场，等新画面，不重复点击")
                        steady=False
                        requested=False
                        # 仅观察后继页，退出时由 ordinary 收回未使用的公共资格。
                    frame=step.take(.08)
                    continue
                if (steady and vine_ui.same_observation(control_kind or phase,button,evidence)
                        and vine_ui.aligned_text(source,button,frame,evidence)):
                    if requested:
                        # 公共批准后刚取的这一帧仍须是原控件。迟到的成功回读优先于补点。
                        permitted=True
                        button=evidence
                        break
                    same+=1
                    if time.monotonic()-began>=2.2 and same>=3:
                        if (not attempt and identity and account in (None,identity) and same_owner()
                                and clicks.retry_once(ctx,frame,kind=action,same_page=True,
                                                      same_target=True,unchanged=True) is True):
                            requested=True
                            frame=step.take()
                            continue
                        # 没有补点额度不代表动作失败。保留原击，余下公共轮次只等迟到的结果。
                        clicks.failed(ctx,"same_page",frame=frame,same_page=True,can_repeat=False)
                        steady=False
                        break
                else:
                    break
                frame=step.take(.15)
            if permitted:
                break
            steady=False
        if not permitted:
            clicks.failed(ctx,"wrong_view",frame=step.frame,pending=True)
            if playing:
                restart.fail(ctx,"wrong_view",frame=step.frame,pending=True)
            raise RuntimeError("点击后未核实下一页，操作结果不明")
    raise RuntimeError("普通操作补点额度已经用完")
