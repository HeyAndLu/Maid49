"""副本的只读判据与相邻帧交接。等待次数、间隔、窗口检查和首错记录交给公共模块。"""
import time
from contextlib import contextmanager

from modules.control.vision import vision
from modules.recovery import clicks, incidents, retrying


def evidence(ctx,frame,expected,box,*,target=None,missing=None,**facts):
    """只给公共诊断传标志与实测几何量。缺项先留触发帧，文案由调用处固定，不写识别原文。"""
    from modules.control.vision import position
    from modules.recovery import run_trace
    source=vars(ctx).get("_source",ctx)
    l,t,r,b=position.expand(box)
    data=dict(expected=expected,region_x=l,region_y=t,region_w=r-l,region_h=b-t,
              first_x=(box[0]+box[2])//2,first_y=(box[1]+box[3])//2,probe_only=True,**facts)
    if target is not None:
        data.update(next_x=int(target.x),next_y=int(target.y),next_score=int(1000*target.confidence),
                    offset_x=int(target.x)-data["first_x"],offset_y=int(target.y)-data["first_y"])
    if missing:
        incidents.signal(source,"read",frame=frame,**data)
        source.log("副本复核 · "+missing+"，保留当前页，未追加输入")
    else:
        run_trace.observation(source,**data)



def relocated(ctx,previous,epoch):
    """同窗平移或自动切回只延续观察。控制器作废旧帧，调用方从新图重新定位。"""
    source=vars(ctx).get("_source",ctx)
    state=vars(source)
    watch=state.get("_watch")
    current=source.game
    # 原地切回时可能仍是同一个 Game，只以控制器核准的换代链判定，不靠对象地址变化。
    if (not previous or source.focus_epoch==epoch or not watch or watch.ctx is not source or watch.held.active
            or source._committing or state.get("_reward_quote") is not None
            or not source.same_read_scope(previous,epoch)):
        return False
    ticket=state.get("_payment")
    if ticket is None:
        if (state.get("cost_token") is not None or state.get("_reward_delivery") is not None
                or getattr(state.get("run_record"),"pending",None)):
            return False
    # 带票只保留已有的移窗回执路径，不让失焦新增签发、重发或核销资格。
    elif (current is previous or state.get("_sent") is not True or ticket.name not in ("repeat","single","refill")
          or ticket.owner!=source.energy_session.key or ticket.owner!=source.ledger.owner
          or ticket not in source.ledger.pending()):
        return False
    # 本次只许可读取，换代前的帧全部作废。已发收据另在拿到新帧后核对投递凭据。
    return True



def confirmed(ctx,probe,*,initial=None,deadline=None,same=None,pause=.10,code="read",
              ready=None,failed=False,count=2,waiting=None,handoff=None,transition_until=None):
    """probe 只读一帧并返回业务证据，None 表示缺字。same 要求同轮连续 count 帧通过，返回最后证据。

    ready 用于单帧已满足的独立证据。failed 表示调用方已记录初读失败，直接开始公共补读。
    waiting 只标记当前可证实的正常过场。已知结束时刻可传 transition_until，不重置原任务期限。
    正常过场不消耗缺读轮次。实际缺读仍在发生的第一帧上报。
    handoff 仅限两份有效证据之间的已知过渡。第二帧作新起点，最多再读一帧，仍需相邻同态。
    已识别的冲突、账号与收据保护由判据直接抛出。首轮使用给定现场或新帧，后续轮次只取观察帧。
    """
    source=vars(ctx).get("_source",ctx)
    game=source.game
    payment=vars(source).get("_payment")
    account=vars(source).get("energy_session")
    owner=getattr(account,"key",None)
    scope=(source.task_id,ctx.phase,ctx.delivered)
    epoch=ctx.focus_epoch
    ledger=vars(source).get("ledger")
    original_owner=getattr(ledger,"owner",None)
    frame=None

    def check_scope():
        nonlocal game,epoch
        ctx.check()
        if (scope!=(source.task_id,ctx.phase,ctx.delivered) or ctx.focus_pending.is_set()
                or vars(source).get("_payment") is not payment or vars(source).get("energy_session") is not account
                or getattr(account,"key",None)!=owner or vars(source).get("ledger") is not ledger
                or getattr(ledger,"owner",None)!=original_owner):
            incidents.signal(source,"motion",frame=frame)
            raise retrying.FrameChanged("副本复核期间账号、凭据或步骤已变，已作废读数")
        if source.game is game and ctx.focus_epoch==epoch:
            return True
        if relocated(source,game,epoch):
            game,epoch=source.game,ctx.focus_epoch
            return False
        incidents.signal(source,"motion",frame=frame)
        raise retrying.FrameChanged("副本复核期间窗口或前台代次已变，已作废读数")

    # 普通静态页按公共次数和任务时限补读，只有动态步骤另传动作截止。
    reported=failed
    for attempt in range(1 if failed else 0,retrying.MAX_RETRIES+1):
        if not check_scope():
            initial=None
        if attempt and not retrying.wait_retry(source,attempt,deadline=deadline,report=False):
            return None
        previous=error=None
        changed=False
        transition=False
        follow=count==2 and handoff is not None
        index=0
        required=count+int(follow) if same is not None else 1
        while index<required:
            if deadline is not None and time.monotonic()+(pause if index else 0)>=deadline:
                return None
            if index:
                ctx.wait(pause)
            frame=None
            if not check_scope():
                initial=None
                if index:
                    break
            try:
                # 调用方交接的旧帧若已被新观察替换，直接取本步新图，不把过期引用计作一次缺读。
                reuse=(not attempt and not index and initial is not None and initial is ctx._frame
                       and ctx.frame_epoch==epoch)
                frame=initial if reuse else retrying.observe(ctx)
                if not check_scope():
                    # 旧帧只留作本次异常现场，下一次观察不能使用。
                    initial=None
                    break
                if frame is None or frame is not ctx._frame or ctx.frame_epoch!=epoch:
                    break
                value=probe(frame)
                # 交互提示、价签或领取动画正在交替时，在同一首读里短轮询。
                # 不拼接跨过场的两张凭据，也不把动画记作一次延迟重试。
                if value is None and waiting is not None and (not index or transition_until is not None):
                    # 已确认回血横幅等过场时，沿用调用方的原观察窗口。旧版每四帧
                    # 扣掉一次公共重试，横幅未消失就开始整秒等待。其余业务仍只短读四次。
                    window=min(transition_until,ctx.end) if transition_until is not None else None
                    polls=4 if window is None else max(0,int((window-time.monotonic())/.09)+1)
                    for _ in range(polls):
                        if (frame is None or frame is not ctx._frame
                                or window is not None and time.monotonic()>=window
                                or deadline is not None and time.monotonic()+.09>=deadline
                                or not waiting(frame)):
                            break
                        if not check_scope():
                            initial=None
                            break
                        # 第二帧被回血提示挡住时丢弃上一帧。新的相邻证据从遮挡过后起算。
                        if index:
                            index=0
                            previous=initial=None
                        ctx.wait(.09)
                        frame=retrying.observe(ctx)
                        if not check_scope() or frame is None or frame is not ctx._frame or ctx.frame_epoch!=epoch:
                            initial=None
                            break
                        value=probe(frame)
                        if value is not None:
                            break
                if not check_scope():
                    initial=None
                    break
                if value is None or frame is not ctx._frame:
                    transition=bool(transition_until is None and value is None and frame is not None
                                    and frame is ctx._frame and waiting and waiting(frame))
                    break
                if deadline is not None and time.monotonic()>=deadline:
                    return None
                if same is None or ready is not None and ready(value):
                    return value
                if index:
                    if not same(previous,value):
                        if follow and index==1 and handoff(previous,value):
                            previous=value
                            index+=1
                            continue
                        changed=True
                        break
                    if index>=count-1:
                        return value
                previous=value
                index+=1
            except vision.TimedOverlay as exc:
                error=exc
                break
            except Exception as exc:
                if not source.stop.is_set():
                    scene=getattr(exc,"frame",None)
                    incidents.signal(source,"exception",frame=scene if scene is not None else frame,error=exc)
                raise
        if not reported and not transition:
            reported=True
            if code=="receipt":
                clicks.failed(source,code,frame=frame,error=error,pending=True,limit=retrying.MAX_RETRIES)
            else:
                incidents.signal(source,"unstable" if changed else code,frame=frame,error=error,
                                 attempt=1,limit=retrying.MAX_RETRIES)
    return None


def record_balance(ctx,sample,reread,*,opening=False,clock=None):
    """普通余额与实读帧一起交接。原窗平移只重读原页，不重开导航、时钟或补充面板。"""
    from modules.management.resources import energy_clock, receipts
    from modules.dungeon.repeat import supplies
    session=ctx.energy_session
    task,phase,sent=ctx.task_id,ctx.phase,ctx.delivered
    deadline=ctx.end
    with supplies.quote_budget(ctx) as budget:
        while True:
            value,(frame,game,epoch)=sample[:2]
            try:
                if opening or clock is not None:
                    session.read(ctx,value,opening=opening,clock=clock,source=sample[1])
                else:
                    energy_clock.observe(ctx,value,source=sample[1])
                return sample
            except energy_clock.ReadBalanceAgain as error:
                ctx.check()
                # 开局核号主动换页仍交给日常原入口。只有控制器确认的同窗换代能在这里重读。
                if not relocated(ctx,game,epoch):
                    raise
                incidents.signal(ctx,"motion",frame=frame,error=error)
                receipts.require_settled(ctx)
                owner=session.key
                if (not owner or owner!=session._first_key or ctx.energy_session is not session
                        or (task,phase,sent)!=(ctx.task_id,ctx.phase,ctx.delivered)
                        or not retrying.wait_retry(ctx,budget[0]+1,deadline=deadline,report=False)):
                    raise retrying.FrameChanged("复核余额的原任务、账号或重读额度已失效") from error
            # 仅复核已确认的原号。时钟与上次的读数同时作废，开局也不再申请换页。
            opening,clock=False,None
            sample=reread()
            ctx.check()
            receipts.require_settled(ctx)
            if (not sample or ctx.energy_session is not session or session.key!=owner
                    or (task,phase,sent)!=(ctx.task_id,ctx.phase,ctx.delivered)
                    or not ctx.same_read_scope(game,epoch)):
                incidents.signal(ctx,"motion",frame=ctx._frame)
                raise retrying.FrameChanged("未核实原窗口、原账号和同页新余额，未继续")


@contextmanager
def travel_result(ctx):
    """快传或靠近已送达后，原地补读耗尽不能再交给整段菜单导航重放。"""
    from modules.recovery import menu_recovery
    sent=ctx.delivered
    try:
        yield
    except menu_recovery.Unreadable as error:
        if ctx.delivered==sent:
            raise
        clicks.failed(ctx,"read",frame=getattr(error,"frame",None),error=error,
                      sent_count=ctx.delivered-sent)
        raise RuntimeError("已发出传送或靠近，原落点未核实，不重传或补走") from error


def navigation(ctx,page,frame):
    """材料和行装进菜单前只补读原页入口。仍须由原分支完整复核菜单和战斗设置。"""
    from modules.session.navigation import field, panels
    source=vars(ctx).get("_source",ctx)
    world=page.world()
    if page.main_menu() or not world and not page.has("待办事项","历练","城中漫游"):
        return page,frame

    def probe(image):
        current=page if image is frame else panels.scene(image,gate=True)
        if (current.safe().blocking_notice() or current.has("确认","取消","放弃","挑战失败","进入历练","交谈","对话")
                or current.battle_objective()):
            incidents.signal(source,"wrong_view",frame=image)
            raise RuntimeError("菜单入口存在其他操作，未继续导航")
        if world:
            valid=current.world() and field.target(current,"menu",image)
        else:
            valid=(field.target(current,"agenda_back") or field.target(current,"training")
                   or field.target(current,"training",image))
        return (current,image) if valid else None

    found=confirmed(ctx,probe,initial=frame)
    if not found:
        from modules.recovery import menu_recovery
        raise menu_recovery.Unreadable("未读清原探索或待办入口，未按键")
    return found

