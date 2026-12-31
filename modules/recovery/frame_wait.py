"""回城、结算和日常导航共用的前台读屏与有限等待。"""
import time
from modules.recovery import incidents, retrying, run_trace
from modules.control.vision import vision


def _page(frame,phase):
    page=vision.recognized(frame)
    if phase=="training":
        # 从旅馆切到历练后可能短暂保留旧卡片。只在待办导航阶段过滤已核实的静态说明。
        from modules.management.energy import energy
        page=energy.navigation(page)
    return page.safe()


def read(ctx,*,observe_only=False):
    """通过当前控制器读取一帧，返回已经排除登录、付费和补充弹窗的页面。"""
    previous=ctx._frame
    frame=None
    try:
        frame=ctx._fresh_frame(observe_only=True) if observe_only else ctx.frame()
        return _page(frame,ctx.phase)
    except Exception as error:
        from modules.control import desktop
        stopped=incidents.stopping(error)
        if stopped is not None:
            raise stopped
        if not ctx.stop.is_set() and not isinstance(error,(desktop.FocusChange,desktop.InputPending)):
            code="read" if isinstance(error,vision.TimedOverlay) or vision.dark_frame(error) else "exception"
            source=frame if frame is not None else incidents.capture_source(ctx,previous,error)
            incidents.signal(ctx,code,frame=source,error=error)
        raise


def _local_successor(frame,page,description,*,regional=False):
    """整页漏字时只补同一张图的两排标题或探索快捷栏，不借局部文字清除整页风险。"""
    from modules.session.preflight import arrival
    if page.blocking_notice() or page.has("确认","取消","放弃","已获得","领取奖励","历练成功","进入战斗","是否"):
        return None
    if description in ("主菜单","主菜单或城市"):
        if regional:
            from modules.session.navigation import panels
            labels=panels.regions(frame,"agenda")
            if labels.blocking_notice():
                return None
            if not labels.main_menu():
                labels=None
        else:
            labels=arrival.menu_labels(frame)
        if labels is not None:
            return None if arrival.menu_blocker(frame,page) else labels
        if description=="主菜单或城市" and not page.battle_objective() and not page.conversation_prompt():
            return vision.exploration(frame)
    elif description=="历练页":
        from modules.management.energy import energy
        if energy._agenda_name(page) is None:
            energy.check_agenda_panel(frame)
            if regional:
                from modules.session.navigation import panels
                return panels.regions(frame,"training")
            return energy._agenda_header(frame,"历练")
    return None


def wait_for(ctx, match, description, attempts=8,*,missing=RuntimeError):
    """普通菜单按静态观察时限补帧。显式次数和结算、战后等待保留原预算，不重进原业务。"""
    # 普通切页默认三帧就绪观察，最后五次按 0/1/2/3/4 秒重读。异常类型仅控制交给谁处理。
    later=.45+.35/(attempts-1) if attempts>1 else .45
    first_retry=max(1,attempts-retrying.MAX_RETRIES)
    started=time.monotonic()
    deadline=retrying.static_window(ctx) if attempts==8 and ctx.phase in vision.NAVIGATION else None
    ordinary=attempts==8 and description in ("主菜单","主菜单或城市","历练页")
    scope=None
    rounds=None
    reads=0
    frame=None
    reread=False
    for index in retrying.observations(ctx,attempts,deadline):
        if deadline is not None and time.monotonic()>=deadline:
            break
        if first_retry<=index<attempts:
            if rounds is None:
                rounds=retrying.read_rounds(ctx,deadline=deadline,frame=frame)
            if next(rounds,None) is None:
                break
        elif index<first_retry:
            ctx.wait(.10 if index==0 and attempts>1 else later)
        reads+=1
        # 黑帧只消耗当前观察机会。急停、失焦和其他识别错误直接向上传递，等待期间不重发动作。
        frame=None
        scope=(ctx.phase,ctx.focus_epoch,ctx.delivered)
        try:
            page=read(ctx,observe_only=reread or index>=first_retry)
            frame=ctx._frame
            if not reread and index<first_retry:
                scope=(ctx.phase,ctx.focus_epoch,ctx.delivered)
            ctx.check()
            if scope[0]!=ctx.phase or scope[2]!=ctx.delivered:
                raise retrying.FrameChanged("页面观察期间原步骤或输入改变，未采用旧画面")
            if frame is None or frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
                continue
            matched=match(page)
            if not matched and ordinary:
                # 不再等待整页 OCR 给出另一份相同结果。仍用原 match 检验补到的本页后继。
                local=_local_successor(frame,page,description)
                if local is not None and match(local.safe()):
                    page,matched=local,True
        except Exception as exc:
            from modules.control import desktop
            if isinstance(exc,(desktop.Stopped,desktop.FocusChange,desktop.InputPending)):
                raise
            # 采集及识图异常由 read 原地上报。这里只补报 match 和局部判定自身的异常。
            transient=vision.dark_frame(exc) or isinstance(exc,vision.TimedOverlay)
            if frame is not None:
                incidents.signal(ctx,"read" if transient else "exception",frame=frame,error=exc)
            from modules.recovery import supervisor
            if not supervisor.can_observe(retrying._observer(ctx),exc):
                raise
            if not reread:
                run_trace.event(retrying._observer(ctx),"识别恢复",{"检查结果":"原步骤只读补查，不重发"},origin=True)
            reread=True
            ctx.check()
            if scope[0]!=ctx.phase or scope[2]!=ctx.delivered:
                raise retrying.FrameChanged("补读期间原步骤或动作已变，不再观察原目标") from exc
            continue
        # 识别期间可能短暂切走，回到原游戏后要用新帧确认，不能把旧页面作为下一步入口。
        ctx.check()
        if scope[0]!=ctx.phase or scope[2]!=ctx.delivered:
            incidents.signal(ctx,"blocked",frame=frame)
            raise retrying.FrameChanged("等候页面期间原步骤或动作改变，未采用旧画面")
        # 取图在静态窗口内，识别耗时不能否决已确认的后继。任务总时限仍由 check 把关。
        if (matched and frame is ctx._frame and scope[1]==ctx.focus_epoch==ctx.frame_epoch
                and not ctx.focus_pending.is_set()):
            return page
    budget={"budget_ms":max(0,round((deadline-started)*1000))} if deadline is not None else {"limit":attempts}
    incidents.signal(ctx,"timeout",frame=frame,attempt=reads,**budget)
    if (ordinary and deadline is not None and scope is not None and vars(ctx).get("_read_budget") is None
            and (ctx.phase,ctx.delivered)==(scope[0],scope[2])):
        # 只在普通静态观察结束后换一次分区证据，不延长临按、战后或显式次数的时限。
        def successor(image):
            full=_page(image,ctx.phase)
            if match(full):
                return full
            local=_local_successor(image,full,description,regional=True)
            return local if local is not None and match(local.safe()) else None
        step=(ctx.task_id,ctx.phase,ctx.delivered,description)
        found=retrying.relocate(ctx,"普通切页",step,successor)
        if found:
            return found[0]
    raise missing("未确认" + description + "，保留原动作交回当前步骤")
