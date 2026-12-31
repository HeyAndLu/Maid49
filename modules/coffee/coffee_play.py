"""单局制作流程及接手已有订单时的阶段恢复。"""
from modules.recovery import clicks, incidents, restart, retrying
from modules.coffee.coffee_clicks import Press, ReadChecks, confirm_press, send, material, repeat_withdrawn, sync_round, same_window

import time
from modules.control.vision import vision,position
from modules.coffee import coffee_station as station

from modules.coffee.coffee_modes import (
    REWARD,
    SETTLING,
)
from modules.coffee.coffee_menu import (
    guide_loading,
    _guide,
    _guide_id,
    menu_page,
)
from modules.coffee.coffee_counter import (
    _bean_caption,
    _counter,
    _workbench,
    _finish,
    _stage,
    _paused,
)
from modules.coffee.coffee_brewing import (
    _heat,
    _foam,
)
from modules.coffee.coffee_recipe import (
    OrderTurn,
    RecipeMoving,
    _first_card,
    _locked_card,
    _same_card,
    same_second,
    _marks,
    marks_seen,
    _recipe,
    _click_order,
)
from modules.coffee.coffee_result import (
    _after_five,
)


def _play(ctx, mode, resume):
    """仅本次开局进入公共重开。无开局票的接手局只做原有制作，不取得退出或重开权限。"""
    from modules.coffee import coffee_round
    ctx._coffee_direct_mix=False
    try:
        if resume:
            return _make(ctx,mode,True)
        return coffee_round.run(ctx,mode,lambda: _make(ctx,mode,False))
    finally:
        ctx._coffee_direct_mix=False
        ctx._coffee_unknown_second=None
        ctx._coffee_round_deadline=None
        ctx._coffee_original=None


def _turn_evidence(ctx,turn,frame,order,cup,sent_count,*,selected=None):
    """同一工位、首单四格和勾选均未变化，才允许申请原杯的空格重试。"""
    wanted,checked=order
    stage=turn.stage
    if selected is None:
        selected=_marks(frame,stage)
    details=turn.readings(frame)
    details.update(expected=stage,observed=stage,advanced=True,same_page=True,cup=cup,
                   selected=len(selected),wanted=len(wanted),sent_count=sent_count,
                   checked=bool((wanted or stage=="配料") and selected==checked==frozenset(wanted)))
    # 选齐时已经核实了每一件材料，首单内容与实际勾选一致时无需把同一瓶糖浆再分类。
    # 空配料也有已确认的首单和当前货架，不将读不出的勾选当作空。
    details["recipe_same"]=details["order_same"] and selected==checked
    return details


def _repeat_turn(ctx,gate,base,order,cup,sent_count,first,checks,submitted):
    """返回这次实际补发的凭据，假为仅观察后继，空值为公共层已恢复原首发、须重新取证。"""
    from modules.coffee import coffee_targets
    from modules.control import screen_guard

    def eligible(proof):
        return all(proof[k] for k in ("order_same","recipe_same","checked"))

    source=base.stage
    previous=eligible(first)
    details=first
    current=ctx._frame
    different=None
    ready=False
    # 首个滞留帧已在外层留证。完整页面核对耗时较长，短组只取两帧，缺证再走公共等待。
    limit=2
    while not ready:
        waited=False
        for current in retrying.samples(ctx,attempts=limit,pause=.10,notify_after=limit,observe_only=True):
            details=None
            if ctx.focus_epoch!=base.epoch and ctx.same_read_scope(gate.start[0],base.epoch):
                # 旧翻页已经发过。暗帧先按本步骤的剩余次数补读，不向新代次转让补点许可。
                checks.verify(ctx)
                return False
            if (ctx.focus_pending.is_set() or ctx.focus_epoch!=base.epoch or ctx.phase!="coffee_play"
                    or vars(ctx).get("coffee_ticket") is not gate.ticket
                    or (ctx.game,ctx.focus_epoch,ctx.task_id,ctx.delivered-1)!=gate.start):
                clicks.failed(ctx,"blocked",frame=current,pending=True)
                raise RuntimeError("下一步回读时原窗口、票据或输入发生变化，未再次输入")
            if current is None:
                previous=False
                different=None
                continue
            if current is not ctx._frame or ctx.frame_epoch!=base.epoch:
                clicks.failed(ctx,"blocked",frame=current,pending=True)
                raise RuntimeError("下一步回读帧已过期，未再次输入")
            observed=vision.recognized(current).safe()
            if coffee_targets.failed(observed):
                restart.fail(ctx,"coffee_failed",frame=current,observed="结算")
            if _paused(observed):
                restart.fail(ctx,"coffee_pause",frame=current,paused=True)
            if _finish(observed) or station.timer(current) in ("0:00","0：00"):
                return False
            if observed.has("确定") and (guide_loading(observed) or _guide(observed,current)):
                # 翻页已触发特殊工序教学，交原教学入口识别，不把合规教学当作陌生弹窗。
                return False
            if observed.blocking_notice() or observed.has("领取","是否","重开","补充","消耗","确定","购买","支付"):
                incidents.signal(ctx,"blocked",frame=current)
                raise RuntimeError("翻页期间出现额外提示，未再次输入")
            page=_counter(current) if vision.clear_frame(current) else None
            stage=_stage(page) if page else None
            if stage and stage!=source:
                # 原翻页已经生效。交回外层处理，防止空格落到下一道工序。
                return False
            if stage is None:
                previous=False
                different=None
                continue
            try:
                details=_turn_evidence(ctx,base,current,order,cup,sent_count)
            except RecipeMoving as exc:
                checks.wait(ctx,"coffee_marks",current,error=exc,expected=source,cup=cup,
                            sent_count=sent_count,wanted=len(order[0]),target_valid=False)
                previous=False
                different=None
                waited=True
                break
            if not details["order_same"]:
                # 一帧头像遮挡不判断换人；两帧明确是另一张订单时彻底撤销补点。
                card=_first_card(current)
                if different is not None and _same_card(different,card):
                    if source=="配料":
                        # 新顾客先出现、旧货架后退场。撤销旧杯补按，仍由新工作台证明换单。
                        return False
                    clicks.failed(ctx,"coffee_marks",frame=current,**details)
                    restart.fail(ctx,"coffee_marks",frame=current,**details)
                different=card.copy()
            else:
                different=None
            if previous and eligible(details):
                ready=True
                break
            previous=eligible(details)
        if waited:
            # 本帧缺勾选已经登记并消耗一次重读，不能再以缺步骤重复占用同一份预算。
            continue
        if not ready:
            if details is None:
                checks.wait(ctx,"coffee_transition",current,expected=source,cup=cup,sent_count=sent_count)
            else:
                checks.wait(ctx,"coffee_marks",current,**details)
            previous=False
    if (ctx._frame is not current or ctx.focus_pending.is_set() or ctx.frame_epoch!=base.epoch
            or ctx.focus_epoch!=base.epoch or ctx.phase!="coffee_play"):
        clicks.failed(ctx,"blocked",frame=current,pending=True)
        raise RuntimeError("翻页证据已过期，未再次发送")
    if time.monotonic()>=checks.deadline:
        restart.fail(ctx,"timeout",frame=current,**details)
    if source=="配料" and submitted is not None and submitted[1] is not None:
        # 只在原配料页滞留且订单外观相同的罕见情形消歧。营业额缺读不会挡住正常制作。
        before_income=coffee_targets.revenue(submitted[1])
        current_income=coffee_targets.revenue(current)
        if before_income is not None and current_income is not None and current_income>before_income:
            return False
    if gate.ticket is not None:
        coffee_targets.authorize(ctx,gate.ticket)
    prior=vars(ctx).get("_last_click")
    if gate.allow_repeat(ctx,current,order_same=True,checked=True) is not True:
        clicks.failed(ctx,"coffee_next",frame=current,**details)
        restart.fail(ctx,"coffee_next",frame=current,**details)
    delivered=ctx.delivered
    try:
        resent=Press.before(ctx)
        target=_click_order(ctx,page,current,source,order,missing=None,cup=cup,sent_count=sent_count,
                            repeat=True,turn=base,checks=checks)
        if target is None:
            return False
    except (screen_guard.OrderChanged,screen_guard.FrameUnclear,RecipeMoving,vision.TimedOverlay,retrying.FrameChanged) as exc:
        if not repeat_withdrawn(ctx,prior,delivered):
            incidents.signal(ctx,"blocked",error=exc,pending=True)
            raise
        # 迟到切页已在上面的正常返回中处理。临按异常必须先消耗本步骤同一份补读额度。
        if isinstance(exc,RecipeMoving):
            details.update(exc.details)
        withdrawn=vars(ctx).get("_last_click")
        used=checks.number
        checks.wait(ctx,"coffee_next",vars(ctx).get("_frame"),error=exc,**details)
        if (checks.number>used and time.monotonic()<checks.deadline
                and withdrawn is not prior and vars(ctx).get("_last_click") is withdrawn
                and gate.used and gate.phase==ctx.phase=="coffee_play" and prior.coffee_key==(source,None)
                and gate.ticket is vars(ctx).get("coffee_ticket") and vars(ctx).get("_payment") is gate.ticket
                and ctx.game is gate.start[0] and base.epoch==gate.order_epoch==ctx.focus_epoch
                and gate.start[1:]==(ctx.focus_epoch,ctx.task_id,ctx.delivered-1) and ctx.delivered==delivered
                and clicks.restore_unissued(ctx,prior) is True):
            # 公共层只恢复首发观察。保留翻页首发序号，不能跨订单、跨代次或挪给另一道工序。
            gate.used=False
            ctx._coffee_parts={}
            return None
        return False
    if ctx.delivered!=delivered+1:
        clicks.failed(ctx,"blocked",pending=True)
        raise RuntimeError("翻页补点回执不明，未继续输入")
    ctx.log(f"{source} · 原单及勾选未变，已补按一次空格，等待下一道工序")
    return resent


def _dismiss(ctx,page,note):
    """旧教学仅原页可补一次。计时结束时交回实际终页，不在结果层尝试关闭教学。"""
    from modules.coffee import coffee_peak,coffee_targets

    def terminal(view):
        # 教学、疑似确认及陌生弹窗均不算结算。这里只交接观察帧，不提供领取或退出依据。
        if (_paused(view) or view.blocking_notice() or view.has("确定","是否","取消","竞秘","重置","重新开始")):
            return False
        return bool(coffee_targets.failed(view)
                    or ctx.task_id=="peak" and coffee_peak._ended(view)
                    or view.has("营业完成","营业结束") and _finish(view)==REWARD)

    original=_guide_id(page,note)
    if original is None:
        restart.fail(ctx,"coffee_transition",frame=ctx._frame,expected="制作步骤")
    from modules.control import screen_guard
    until=min(ctx.end,vars(ctx).get("_coffee_round_deadline") or ctx.end,
              time.monotonic()+screen_guard.STATIC_NAVIGATION)
    checks=ReadChecks(ctx,until)
    current=note
    while time.monotonic()<until:
        if current is None:
            frame=retrying.observe(ctx)
            checks.verify(ctx)
            if frame is None or frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
                checks.wait(ctx,"motion",frame,sent_count=0)
                continue
            view=menu_page(vision.recognized(frame),frame).safe()
            current=_guide(view,frame)
            if not current:
                if terminal(view):
                    return view,frame
                if view.blocking_notice() and not guide_loading(view):
                    raise RuntimeError("教学出现其它提示，未使用旧位置")
                checks.wait(ctx,"coffee_transition",frame,sent_count=0)
                continue
            if _guide_id(view,current)!=original:
                incidents.signal(ctx,"wrong_view",frame=frame,sent_count=0)
                raise RuntimeError("原教学标题或正文已变化，未重新发送")
        mark=Press.before(ctx)
        ok=current[1]
        prior=vars(ctx).get("_last_click")
        try:
            send(ctx,(ok.x,ok.y))
        except (screen_guard.NavChanged,screen_guard.FrameUnclear,retrying.FrameChanged) as exc:
            action=vars(ctx).get("_last_click")
            if action is prior or not clicks.unsent(ctx,action) or action.point!=(ok.x,ok.y):
                raise
            checks.wait(ctx,"motion",getattr(ctx._watch,"review_frame",None),error=exc,sent_count=0)
            current=None
            continue
        break
    else:
        restart.fail(ctx,"coffee_transition",expected="制作步骤",sent_count=0)
    repeated=False
    checks=ReadChecks(ctx,until,observe_result=True)
    while time.monotonic()<until:
        ctx.wait(.1)
        for index in range(2):
            frame=retrying.observe(ctx)
            if frame is None:
                if time.monotonic()-mark.at>=1.5:
                    checks.wait(ctx,"coffee_transition",frame,expected="制作步骤")
                break
            mark.verify(ctx,frame)
            if sync_round(ctx):
                break
            view=menu_page(vision.recognized(frame),frame).safe()
            if _paused(view):
                restart.fail(ctx,"coffee_pause",frame=frame,paused=True)
            current=_guide(view,frame)
            key=_guide_id(view,current)
            if not key and guide_loading(view):
                # 标题和按钮先于正文出现时只观察，不凭残页豁免遮挡或生成补点资格。
                if time.monotonic()-mark.at>=1.5:
                    checks.wait(ctx,"coffee_transition",frame,expected="制作步骤")
                break
            if not key and terminal(view):
                confirm_press(ctx,frame,"coffee_intro")
                return view,frame
            checked=view.without_controls(current[1]) if key else view
            if checked.blocking_notice() or checked.has("是否","购买","支付","补充","消耗","领取","确定"):
                clicks.failed(ctx,"blocked",frame=frame)
                raise RuntimeError("教学期间出现其他提示，未补点")
            if (key and key[0]!=original[0] or not current and _stage(view)):
                confirm_press(ctx,frame,"coffee_intro")
                return
            if key and key!=original:
                clicks.failed(ctx,"wrong_view",frame=frame)
                raise RuntimeError("同名教学的正文已变化，未沿用原页许可")
            if time.monotonic()-mark.at<1.5:
                break
            if not key:
                checks.wait(ctx,"coffee_transition",frame,expected="制作步骤")
                break
            # 补点后的原教学可能正在淡出。只等新页，不重签、不因 1.5 秒过去而误判本局失败。
            if repeated or checks.number>retrying.MAX_RETRIES:
                checks.wait(ctx,"coffee_transition",frame,expected="制作步骤",same_page=True,can_repeat=False)
                break
            if not index:
                clicks.failed(ctx,"same_page",frame=frame,same_page=True)
                ctx.wait(.075)
                continue
            if mark.epoch!=ctx.focus_epoch:
                checks.wait(ctx,"motion",frame,expected="制作步骤",can_repeat=False)
                break
            if time.monotonic()>=until:
                restart.fail(ctx,"coffee_transition",frame=frame,expected="制作步骤")
            # 本帧再次完整验证同一教学。此时才申请许可，只把当前已验证的按钮交回控制器。
            mark=mark.repeat_navigation(ctx,frame,"dismiss",(current[1].x,current[1].y),until)
            checks=ReadChecks(ctx,until,observe_result=True)
            repeated=True
    clicks.failed(ctx,"timeout")
    restart.fail(ctx,"coffee_transition",expected="制作步骤")


def _confirm_choice(ctx,frame,stage,missing=None):
    """勾选或后继步骤已核实。只核销仍在等待的本杯点击，不给已撤销的补点虚构回执。"""
    ctx.check()
    action=vars(ctx).get("_last_click")
    if (not action or action.phase!="coffee_play" or action.task!=ctx.task_id
            or action.coffee_key!=(stage,missing) or action.ticket is not vars(ctx).get("coffee_ticket")
            or action.uncertain or not same_window(ctx,action.game,action.epoch)):
        clicks.failed(ctx,"receipt",frame=frame,pending=True,can_repeat=False)
        raise RuntimeError("制作回读不属于本杯原步骤，未继续")
    if action.finished and action.sent_at and action.before+1==ctx.delivered:
        # 首发迟到时 cancel_retry 已撤权。过场前已核销的交杯也没有第二份回执。
        return
    first=action.retry_of
    if (first and action.failed and not action.attempted and not action.sent_at and not action.uncertain
            and action.before==ctx.delivered==first.before+1 and first.sent_at and not first.uncertain
            and first.coffee_key==action.coffee_key and first.ticket is action.ticket
            and first.task==ctx.task_id and same_window(ctx,first.game,first.epoch)):
        # 补点在交系统前撤销。只观察已发首笔的真实结果，不再申请输入。
        return
    confirm_press(ctx,frame,"coffee_play")


def _make(ctx,mode,resume):
    from modules.control import screen_guard
    from modules.management.orchestration import feedback
    from modules.coffee import coffee_targets
    from modules.coffee import coffee_peak
    ctx._coffee_panel=None
    ctx._coffee_parts={}
    # 图片仅为本局当前前台代次的九个材料小框，不保存屏幕、订单或用户数据。
    ctx._coffee_mix_tiles=ctx._coffee_second_mix=None
    stage,wanted=None,()
    pinned=frozenset()
    sent = set()
    advanced = False
    gate=base=None
    pending=None
    submitted=handoff=locked=None
    opening=not resume
    arrival_at=settling_at=None
    # 配料提交只记一次杯数。提前结束只看新订单和实际增收。
    cups = 0
    number = 1
    # 实时上限用秒计算。快机器读满十四帧可能不到一秒，不能让动画未结束就触发失败。
    progress=time.monotonic()
    deadline=min(ctx.end,progress+360)
    ctx._coffee_round_deadline=deadline
    checks=ReadChecks(ctx,min(deadline,progress+55))
    guides=set()
    guide_after_turn=None
    guide_result=None

    def entering(image):
        """仅在开局缺少操作区时确认倒计时已出现，货架完整不另读时钟。"""
        nonlocal arrival_at
        if not opening or stage is not None:
            return False
        if arrival_at is None and station.timer(image):
            arrival_at=ctx.last_frame
        return arrival_at is not None and ctx.last_frame-arrival_at<2

    def confirm_turn(image):
        """教学会独立增加送达数。只延续已核实的翻页或交杯，实际后继仍由新工位或终页证明。"""
        if guide_after_turn is not None:
            guide_after_turn.verify(ctx)
            if image is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
                clicks.failed(ctx,"motion",frame=image,pending=True,can_repeat=False)
                raise RuntimeError("教学后的工位已变化，未再次提交")
            return
        if stage=="配料":
            handoff.verify(ctx,image)
        _confirm_choice(ctx,image,stage)

    # 已发输入及订单身份只用于核对后继，不得沿用上一个窗口位置的坐标和临按证据。
    window,epoch=ctx.game,ctx.focus_epoch
    frame=None
    gauge_missing=False
    while time.monotonic()<deadline:
        ctx.check()
        elapsed=time.monotonic()-progress
        if elapsed>(55 if stage is None else 15):
            code="coffee_next" if advanced else "coffee_stall"
            details=dict(expected=stage or "制作步骤",cup=number,advanced=advanced,
                         elapsed_ms=int(elapsed*1000),sent_count=len(sent),selected=len(pinned),
                         wanted=len(wanted),pending=opening)
            if gauge_missing:
                details.update(title_found=True,target_valid=False)
                incidents.signal(ctx,code,frame=frame,**details)
            else:
                clicks.failed(ctx,code,frame=frame,**details)
            restart.fail(ctx,code,frame=frame,**details)
        gauge_missing=False
        # 交杯可能直返选豆，也可能先经过一次加热或多次打发。动作都确认发出后才等换杯。
        changing=advanced and stage in ("配料","加热","奶泡")
        unbound=stage=="咖啡豆" and not sent and not pinned and pending is None and locked is None
        if checks.number:
            checks.verify(ctx)
        try:
            result_frame,guide_result=guide_result,None
            if result_frame and result_frame[1] is ctx._frame and ctx.frame_epoch==ctx.focus_epoch:
                page,frame=result_frame
            else:
                page,frame=_workbench(ctx,advanced or not resume and stage is None,
                                      changing_cup=changing or unbound and submitted is not None,
                                      submitted=submitted,review=bool(checks.number),opening=opening)
        except RuntimeError as exc:
            # 这里只在取图，未发送操作。几何遮挡或暂时暗帧不授予输入，实名、费用、急停仍传给上层。
            if not (vision.dark_frame(exc) or isinstance(exc,vision.TimedOverlay)):
                raise
            ctx._coffee_panel=None
            frame=vars(ctx).get("_frame")
            if stage in (None,"咖啡豆","配料") and time.monotonic()-progress>=(12 if not stage else 4):
                checks.wait(ctx,"coffee_transition",vars(ctx).get("_frame"),error=exc,expected=stage,cup=number,
                            selected=len(pinned),wanted=len(wanted),sent_count=len(sent))
                continue
            ctx.wait(.055)
            continue
        if window is not ctx.game or epoch!=ctx.focus_epoch:
            if not same_window(ctx,window,epoch):
                raise RuntimeError("制作期间失去原窗口，未续用本杯订单")
            sync_round(ctx)
            window,epoch=ctx.game,ctx.focus_epoch
            # 已回读的选料只保留原单和本次送达序号，退出时必须按新工位重新核勾和实物。
            ctx._coffee_panel=ctx._coffee_mix_tiles=None
            ctx._coffee_parts={}
            gate=base=None
            if pending:
                press,point,prior,identity,_=pending
                pending=press,point,prior,identity,True
            continue
        if page is None:
            if opening and frame is not None and coffee_targets.workshop_loading(frame):
                ctx.wait(.15)
                continue
            # 成品点赞、空行与订单上移均不是输入失败，沿用订单不稳定的四秒上限。
            if ctx.last_frame-progress>=(12 if opening else 4) and not entering(frame):
                details=dict(expected=stage or "咖啡豆",cup=cups+1,sent_count=len(sent),wanted=len(wanted),
                             advanced=advanced,elapsed_ms=int((time.monotonic()-progress)*1000))
                try:
                    details["selected"]=len(_marks(frame,stage if stage in ("咖啡豆","配料") else "咖啡豆"))
                except RecipeMoving:
                    # 不能把勾选区缺失写成零勾。仍用当前原图走订单补读，保留已发动作数量。
                    details["target_valid"]=False
                checks.wait(ctx,"coffee_order",frame,**details)
                continue
            ctx.wait(.055)
            continue
        if _paused(page):
            clicks.failed(ctx,"coffee_pause",frame=frame,paused=True,expected=stage or "制作步骤")
            restart.fail(ctx,"coffee_pause",frame=frame,paused=True,expected=stage or "制作步骤")
        if coffee_targets.failed(page):
            clicks.failed(ctx,"coffee_failed",frame=frame,observed="结算",pending=True,cup=cups)
            restart.fail(ctx,"coffee_failed",frame=frame,cup=cups,observed="结算")
        if mode=="peak" and not resume:
            coffee_peak.watch(ctx,frame,page)
        if result := _finish(page):
            # 分数和按钮分批出现，结算从首次出现结算标题计时，不沿用末杯的提交时间。
            if settling_at is None:
                settling_at=ctx.last_frame
            if result==REWARD and advanced and stage=="配料":
                confirm_turn(frame)
            if result==SETTLING:
                if ctx.last_frame-settling_at>=4:
                    checks.wait(ctx,"coffee_transition",frame,expected="结算",cup=number)
                    continue
                ctx.wait(.09)
                continue
            if result==REWARD:
                if mode=="peak" and not resume:
                    # 整页漏读标题时也先走峰值单份判据，不能让默认多份进入日常领取路径。
                    return coffee_peak.settle(ctx,ctx.coffee_ticket)
                return coffee_targets.claim(ctx,page,frame)
            if page.has("营业完成") and vars(ctx).get("coffee_ticket"):
                # 标题早于按钮出现。完整报价未出现前只等待，不把动画当成已领取。
                if ctx.last_frame-settling_at>=4:
                    checks.wait(ctx,"coffee_transition",frame,expected="结算",cup=number)
                    continue
                ctx.wait(.09)
                continue
            return result + " · 未领取"
        # 开局票据尚在时通用教学会主动回避。仅处理咖啡自身已知的两种说明，标题相同不补点。
        if page.has("确定") and (note:=_guide(page,frame)):
            title=note[0]
            if opening:
                confirm_press(ctx,frame,"coffee_start")
                opening=False
            if title.text in guides:
                clicks.failed(ctx,"same_page",frame=frame,same_page=True)
                restart.fail(ctx,"coffee_transition",frame=frame,expected="制作步骤")
            after_turn=advanced and stage in ("咖啡豆","配料")
            if after_turn:
                # 首次专用教学说明原页已变化，先收回旧页点击资格，再登记教学自己的输入。
                confirm_turn(frame)
                gate=base=None
            ctx.phase="coffee_intro"
            guide_result=_dismiss(ctx,page,note)
            guides.add(title.text)
            if guide_result is None:
                ctx.log("咖啡教学 · 已关闭"+title.text)
            ctx.phase="coffee_play"
            progress=time.monotonic()
            checks=ReadChecks(ctx,min(deadline,progress+(55 if stage is None else 15)))
            if after_turn:
                guide_after_turn=checks
            if guide_result is not None:
                continue
            ctx.wait(.08)
            continue
        if guide_loading(page):
            if time.monotonic()-progress>=4:
                checks.wait(ctx,"coffee_transition",frame,expected="制作步骤",cup=number)
                continue
            ctx.wait(.10)
            continue
        current = _stage(page)
        if current is None:
            if page.has("开始制作", "开始营业") and stage is not None:
                restart.fail(ctx,"coffee_transition",frame=frame,expected="制作步骤")
            if (mode=="peak" and stage and not resume
                    and coffee_peak.watch(ctx,frame,page,missing=True,deadline=checks.deadline)):
                continue
            # 第 3 关末杯托盘演出超过 5 秒。确认交杯后允许正常演出，出现订单、工序或结算即接管。
            quiet=8 if changing and submitted is not None else 5 if resume or stage else 12
            if stage not in ("加热","奶泡") and ctx.last_frame-progress>quiet and not entering(frame):
                checks.wait(ctx,"coffee_transition",frame,expected=stage or "制作步骤",cup=number,
                            selected=len(pinned),wanted=len(wanted),sent_count=len(sent))
                continue
            ctx.wait(.075)
            continue
        if mode=="peak" and not resume:
            ctx._peak_board=ctx.coffee_ticket
            # 局部识别的工序页可能只有标题，缺少文字标签时按本帧独立定位的倒计时交接。
            zero=any(vision.decimal_text(t.text) in ("0:00","0：00")
                     and position.inside(t.x,t.y,(890,17,1030,91)) for t in page.labels)
            if zero or not coffee_peak._clock(page) and station.timer(frame) in ("0:00","0：00"):
                coffee_peak.watch(ctx,frame,page,missing=True,deadline=checks.deadline)
                ctx.wait(.06)
                continue
        if current in ("咖啡豆","配料") and station.timer(frame) in ("0:00","0：00"):
            # 最后一秒的货架可以透过结束演出。只等待实际后继，不把空格交到结算页。
            ctx.wait(.09)
            continue
        if current != stage:
            # 第五杯翻页后 423 ms，右侧已换配料，左下仍在播选豆动画。
            # 先等左下旧页退场。此时尚未确认切页，不清勾选、换单或消费补点许可。
            if current=="配料" and _bean_caption(frame):
                if time.monotonic()-progress>=2.4:
                    details=dict(expected="配料",observed="咖啡豆",cup=number,advanced=advanced,
                                 selected=len(pinned),wanted=len(wanted),sent_count=len(sent))
                    checks.wait(ctx,"coffee_transition",frame,**details)
                    continue
                ctx._coffee_panel=None
                ctx.wait(.06)
                continue
            # 已从交杯进入计时工序，不能因配料标题短暂回显再交一次原杯。
            back_to_mix=(current=="配料" and stage in ("加热","奶泡") and handoff is not None)
            if ((stage and not advanced) or back_to_mix
                    or mode=="fast" and current=="配料" and stage!="咖啡豆"):
                # 步骤标题偶尔先于操作区出现。撤销本帧而不清空已选材料、不重算杯数、不延长原截止。
                if time.monotonic()-progress>2.4 and stage:
                    details=dict(expected=stage,observed=current,cup=number,advanced=advanced,
                                 selected=len(pinned),wanted=len(wanted),sent_count=len(sent))
                    if not back_to_mix and (stage in ("加热","奶泡") or current in ("加热","奶泡")):
                        restart.fail(ctx,"coffee_transition",frame=frame,**details)
                    checks.wait(ctx,"coffee_transition",frame,**details)
                    continue
                ctx._coffee_panel=None
                ctx.wait(.09)
                continue
            if changing and current=="咖啡豆" and handoff is not None:
                # 加热或打发会追加输入，但不会新交一单，也不能跨窗口或旧票认领新顾客。
                if (not same_window(ctx,handoff.start[0],handoff.epoch) or ctx.frame_epoch!=ctx.focus_epoch
                        or handoff.ticket is not vars(ctx).get("coffee_ticket")
                        or handoff.start[1]!=ctx.task_id or ctx.delivered<=handoff.start[2]):
                    clicks.failed(ctx,"blocked",frame=frame,pending=True)
                    raise RuntimeError("换杯时原局或交杯凭据变化，未选择新材料")
            if advanced and stage=="配料" and current in ("加热","奶泡","咖啡豆"):
                confirm_turn(frame)
                # 特殊教学只属刚交的这一杯，不能在下一杯翻页时再核销上一次教学的送达号。
                guide_after_turn=None
            if opening:
                confirm_press(ctx,frame,"coffee_start")
                opening=False
            if (mode=="fast" and current=="咖啡豆" and changing and handoff is not None
                    and vars(ctx).get("_fast_perfect") and coffee_targets.note_cup(ctx,frame,cups,handoff=handoff)):
                ctx.log("本局已完成五杯并出现新订单，进入营业结束流程")
                return _after_five(ctx,frame,deadline)
            if advanced and stage=="咖啡豆" and current=="配料":
                confirm_turn(frame)
            guide_after_turn=None
            # 接手若直接落在配料台，第二格没有上一页的杯型证据，按实际首单从第二格独立核起。
            ctx._coffee_direct_mix=bool(resume and stage is None and current=="配料")
            ctx._coffee_unknown_second=None
            if stage!="咖啡豆" or current!="配料":
                ctx._coffee_second_mix=None
                locked=None
            stage, wanted, sent, advanced = current, (), set(), False
            # 勾选只属于当前货架。确认换页或换杯后，新步骤从空勾选开始核对。
            pinned=frozenset()
            gate=base=None
            pending=None
            ctx._coffee_parts={}
            if ctx._coffee_panel and ctx._coffee_panel[1] is not frame:
                ctx._coffee_panel=None
            # 用户明确启用诊断截图时，才把可识别的标题和按钮交给脱敏模块。
            if stage in ("咖啡豆","配料") and getattr(ctx.preferences,"save_feedback_image",False):
                feedback.observe(ctx,frame,page)
            progress=time.monotonic()
            checks=ReadChecks(ctx,min(deadline,progress+15))
            number=cups+1 if stage in ("咖啡豆","配料") else max(1,cups)
            ctx.log(f"咖啡制作 · 第 {number} 杯 · {stage}")
        if advanced:
            # 已按空格只记录输入。给交单动画留出既有转场时间，再用本帧独立标题确认滞留。
            # 原工序、原订单和勾选不变时才申请一次补按。
            if stage in ("咖啡豆","配料") and time.monotonic()-progress>=2.4:
                actual=_counter(frame)
                if actual and _stage(actual)==stage:
                    try:
                        checked=_marks(frame,stage)
                        if station.order_move(frame) is None:
                            raise RecipeMoving("翻页时首单位置未核实")
                    except RecipeMoving as exc:
                        checks.wait(ctx,"coffee_marks",frame,error=exc,expected=stage,cup=number,
                                    advanced=True,sent_count=len(sent),wanted=len(wanted),target_valid=False)
                        continue
                    evidence=dict(expected=stage,observed=stage,advanced=True,same_page=True,
                                  cup=number,selected=len(checked),wanted=len(wanted),sent_count=len(sent),
                                  elapsed_ms=int((time.monotonic()-progress)*1000))
                    same_turn=(base is not None and stage==base.stage and base.epoch==ctx.focus_epoch==ctx.frame_epoch
                           and frame is ctx._frame and not ctx.focus_pending.is_set())
                    if same_turn and gate is not None:
                        evidence.update(_turn_evidence(ctx,base,frame,(wanted,pinned),number,len(sent),
                                                       selected=checked))
                        clicks.failed(ctx,"coffee_next",frame=frame,**evidence)
                        outcome=_repeat_turn(ctx,gate,base,(wanted,pinned),number,len(sent),evidence,checks,submitted)
                        if outcome is None:
                            # 原请求未交系统。保留同一 gate、首单和计时，从下一张工作台画面重新核验。
                            continue
                        gate=None
                        if outcome:
                            if stage=="配料":
                                # 仅把换单核对移到最后一次实际送达。提交的杯数、订单和配料快照不变。
                                handoff=outcome
                            progress=time.monotonic()
                            checks=ReadChecks(ctx,min(deadline,progress+15))
                        # 补按前可能已切换工序或到达结算。原帧已作废，交回主循环重认后继。
                        continue
                    # 已补过一次、焦点变化或工序证据不足时，只读真实后继。
                    checks.wait(ctx,"coffee_next",frame,**evidence)
                    continue
            ctx.wait(.055)
            continue
        if stage in ("加热", "奶泡"):
            # 本轮工作台已经排除结算、暂停并核实工序。打发循环自行取实时帧；
            # 加热只更新仪表，临按仍以原工序图比对标题、目标高度和峰值计时。
            source=frame
            latest=retrying.observe(ctx) if stage=="加热" else frame
            frame=latest
            if (latest is None or latest is not ctx._frame or epoch!=ctx.focus_epoch
                    or ctx.frame_epoch!=epoch or window is not ctx.game or ctx.focus_pending.is_set()):
                ctx.wait(.035)
                continue
            before=ctx.delivered
            ctx._brewing=(stage,source)
            try:
                if stage == "加热":
                    _heat(ctx, latest)
                else:
                    # 与教学结束共用一次性结算帧。只交接已见的原页，失效后仍重新取图核对。
                    guide_result=_foam(ctx, latest)
            except screen_guard.BrewMoving as exc:
                # 正常错过亮区只继续采样。已交系统的空格不得重新进入本次瞄准。
                if ctx.delivered!=before:
                    incidents.signal(ctx,"blocked",frame=latest,error=exc,expected=stage,cup=number,pending=True)
                    raise
                gauge_missing=True
                now=time.monotonic()
                if now>=min(deadline,progress+15):
                    code="timeout" if now>=deadline else "coffee_stall"
                    facts=dict(expected=stage,cup=number,elapsed_ms=int((now-progress)*1000),sent_count=0,
                               title_found=True,target_valid=False)
                    incidents.signal(ctx,code,frame=latest,error=exc,**facts)
                    restart.fail(ctx,code,frame=latest,error=exc,**facts)
                ctx.wait(.025)
                continue
            finally:
                ctx._brewing=None
            progress,advanced=time.monotonic(),True
            checks=ReadChecks(ctx,min(deadline,progress+15))
            continue
        if station.order_move(frame) is None:
            if time.monotonic()-progress<1.25:
                ctx.wait(.055)
                continue
            checks.wait(ctx,"coffee_order",frame,expected=stage,cup=number,target_valid=False,
                        sent_count=len(sent),wanted=len(wanted))
            continue
        if locked is not None and not _locked_card(locked,frame):
            # 已选材料或按过空格后，不能将别人的相同配方接到原杯，也不能更新补点依据。
            if time.monotonic()-progress<1.25:
                ctx.wait(.055)
                continue
            details=dict(expected=stage,cup=number,wanted=len(wanted),sent_count=len(sent),
                         order_same=False,**marks_seen(frame,stage))
            # 头像遮挡或整排浮动只否决本帧。保留原单和已发记录，不能由单帧不相似推断换客。
            checks.wait(ctx,"coffee_marks",frame,**details)
            continue
        # 纯平移后，锁定的顾客和完整首单已经由上方核实。第二格仍需在新帧重测，
        # 失去图案时只等待当前订单重现，不把旧代次的图片变成下一单的凭据。
        second=vars(ctx).get("_coffee_second_mix")
        if stage=="配料" and second and second[0]!=ctx.focus_epoch:
            slot=station.slot(frame,1)
            if locked is None or not same_second(frame,second[1],slot):
                checks.wait(ctx,"coffee_order",frame,expected=stage,cup=number,slot=2,
                            sent_count=len(sent),wanted=len(wanted),target_valid=False)
                continue
            ctx._coffee_second_mix=ctx.focus_epoch,slot.copy()
        try:
            order=_recipe(ctx,frame,stage,cup=number,sent_count=len(sent),prior=wanted if sent or pinned else None,
                          settling=time.monotonic()-progress<1.25,same_order=locked is not None)
        except RecipeMoving as exc:
            # 换页时货架和材料格并非同时出现。只取新样本，不刷新顾客、不撤销已发操作。
            details=dict(expected=stage,cup=number,wanted=len(wanted),sent_count=len(sent))
            # 这次异常本身可能就是勾选区残缺。不得在异常分支再次解读同一块残图。
            if "target_valid" not in exc.details:
                details.update(marks_seen(frame,stage))
            details.update(exc.details)
            if time.monotonic()-progress>4:
                checks.wait(ctx,"coffee_order",frame,error=exc,**details)
                continue
            ctx.wait(.045)
            continue
        items, checked = order
        if pending:
            press,point,prior,identity,repeated=pending
            if checked==prior[1].union((point,)) and items==prior[0]:
                press.verify(ctx,frame)
                _confirm_choice(ctx,frame,stage,point)
                pending=None
            # 只从实际发出后计勾选动画。临按前等货架的时间不消耗这段回读窗口。
            elif time.monotonic()-progress>=(.65 if stage=="咖啡豆" and not repeated and order==prior else 1.25):
                # 原单原格仍未勾时，提前开始取新帧确认。迟到生效由 material 接续，不能直接连点。
                if repeated or order!=prior:
                    details=dict(expected=stage,cup=number,selected=len(checked),wanted=len(items),
                                 sent_count=len(sent),order_same=items==prior[0])
                    if items==prior[0] and checked.issubset(prior[1]):
                        checks.wait(ctx,"coffee_marks",frame,**details)
                        continue
                    clicks.failed(ctx,"coffee_marks",frame=frame,**details)
                    restart.fail(ctx,"coffee_marks",frame=frame,**details)
                next_press=Press.before(ctx)
                repeated_now=material(ctx,frame,stage,prior,point,identity,press,
                                      cup=number,sent_count=len(sent),checks=checks)
                if repeated_now is None:
                    pending=(press,point,prior,identity,True)
                elif repeated_now:
                    pending=(next_press,point,prior,identity,True)
                    progress=time.monotonic()
                    checks=ReadChecks(ctx,min(deadline,progress+15))
                ctx.wait(.06)
                continue
            else:
                ctx.wait(.055)
                continue
        if wanted==items and not pinned.issubset(checked) and time.monotonic()-progress<1.25:
            # 同一订单的勾选动画可能闪暗。保留上一帧已确认的勾，不重新选择材料。
            ctx.wait(.055)
            continue
        if not pinned.issubset(checked) or wanted and wanted != items and (sent or checked or pinned):
            details=dict(expected=stage,cup=number,selected=len(checked),wanted=len(items),
                         sent_count=len(sent),order_same=wanted==items)
            if wanted==items and checked.issubset(pinned):
                checks.wait(ctx,"coffee_marks",frame,**details)
                continue
            clicks.failed(ctx,"coffee_marks",frame=frame,**details)
            restart.fail(ctx,"coffee_marks",frame=frame,**details)
        # 未点击、未勾选时允许按完整的新帧纠正首帧漏格。已有选择后只接受原订单。
        wanted = items
        pinned=checked
        missing = next((xy for xy in wanted if xy not in checked), None)
        # 这里只等本杯已点材料的勾选。空格无需另找屏幕控件。
        if not sent.issubset(checked):
            # 正常勾选动画仅观察。补点许可只在上方同一材料的专属分支判定。
            if time.monotonic()-progress>=2.4:
                checks.wait(ctx,"coffee_marks",frame,expected=stage,
                            cup=number,selected=len(checked),wanted=len(wanted),sent_count=len(sent))
                continue
            ctx.wait(.055)
            continue
        if stage in ("咖啡豆","配料") and missing is None:
            # 只给本次实际按下的原杯建凭据。接手不会继承旧输入，也不取得任何领取资格。
            base=OrderTurn(_first_card(frame).copy(),ctx.focus_epoch,stage)
            gate=retrying.NextPage(ctx)
        mark=Press.before(ctx)
        delivered=ctx.delivered
        prior_action=vars(ctx).get("_last_click")
        prepared=[]
        try:
            button = _click_order(ctx,page,frame,stage,order,missing,cup=number,sent_count=len(sent),turn=base,
                                  checks=checks,prepared=prepared)
        except (screen_guard.OrderChanged,screen_guard.FrameUnclear,RecipeMoving,vision.TimedOverlay,retrying.FrameChanged) as exc:
            details=dict(expected=stage,cup=number,selected=len(checked),wanted=len(items),
                         sent_count=len(sent),pending=ctx.delivered!=delivered)
            if isinstance(exc,RecipeMoving):
                details.update(exc.details)
            action=vars(ctx).get("_last_click")
            if (ctx.delivered!=delivered or action is not prior_action and not clicks.unsent(ctx,action)
                    or isinstance(exc,retrying.FrameChanged) and action is prior_action):
                clicks.failed(ctx,"blocked",error=exc,pending=True)
                raise
            # 尚无勾选也从未发送的首选可以是顾客上移的过渡图。下一轮仍须重取连续一致的首单。
            if (stage=="咖啡豆" and missing is not None and not sent and not checked
                    and not pinned and pending is None and locked is None):
                wanted=()
                ctx._coffee_parts={}
            elif locked is None:
                locked=_first_card(frame).copy()
            gate=base=None
            checks.wait(ctx,"motion",vars(ctx).get("_frame"),error=exc,**details)
            continue
        if button is None:
            # 新杯尚未操作时允许丢弃动画首帧，重新取证。原时限、交杯证明与已发动作均不重置。
            if stage=="咖啡豆" and not sent and not checked and not pinned and pending is None:
                wanted=()
                ctx._coffee_parts={}
                latest=vars(ctx).get("_frame")
                latest_page=_counter(latest) if latest is not None and vision.clear_frame(latest) else None
                if time.monotonic()-progress>=4 and latest_page and _stage(latest_page)=="咖啡豆":
                    checks.wait(ctx,"coffee_order",latest,expected=stage,cup=number,
                                wanted=len(items),sent_count=0,**marks_seen(latest,stage))
                else:
                    ctx.wait(.055)
            gate=base=None
            ctx._coffee_panel=None
            continue
        if ctx.delivered!=delivered+1:
            clicks.failed(ctx,"blocked",pending=True,sent_count=len(sent),expected=stage)
            raise RuntimeError("本次选料或翻页输入回执不明，未再次发送")
        # 后继只取本次按下前的就绪图与代次。丢弃更早的动画候选图，不从旧帧取得新落点。
        ready,ready_epoch=prepared.pop()
        if gate is not None and missing is None:
            gate.sent(ctx)
        # 仅从最终就绪帧提取一次。原单锁与待回读动作都只比较这份快照，不修改它。
        card=base.card if gate is not None else _first_card(ready).copy()
        if missing is not None:
            binding=(card,ready_epoch)
            pending=(mark,missing,order,binding,False)
        if locked is None:
            locked=card
        if stage=="咖啡豆":
            submitted=handoff=None
        sent.add(button)
        advanced = missing is None
        if advanced and stage=="咖啡豆":
            # 同一帧确认原单与实际提交的材料。豆子单选且第二格已识别为配料时保留该格证据。
            ctx._coffee_second_mix=None
            sample=station.slot(ready,1)
            # 就绪帧的 _recipe 已排除杯型且只接受有配料证据的非空第二格。切页仍须在新货架重认。
            if sample is not None and len(wanted)==1 and sample.std()>=16:
                ctx._coffee_second_mix=(ready_epoch,sample.copy())
                saved=ctx._coffee_mix_tiles
                feedback.detail(ctx,"brew_mix" if saved and saved[0]==ready_epoch else "brew_first_mix")
                ctx.log("已确认第二格为配料，切到配料页重新核实")
        if advanced and stage == "配料":
            # 普通换单按头像与配方判断。只在两单外观相同的情况下，用交杯原帧消除歧义。
            submitted,handoff=(card,ready),mark
            # 仅在订单与全部勾选通过、空格已经实际送达后记住图案。坐标和倍率与 _match 相同。
            tiles=[station.cell(ready,x,y) for y in (264,490,716) for x in (1507,1652,1797)]
            ctx._coffee_mix_tiles=((ready_epoch,tuple(tile.copy() for tile in tiles))
                                   if all(tile is not None for tile in tiles) else None)
            ctx._coffee_second_mix=None
            cups += 1
        progress=time.monotonic()
        checks=ReadChecks(ctx,min(deadline,progress+15))
        ctx.wait(.018 if not advanced else .045)
    details=dict(expected=stage or "制作步骤",cup=number,advanced=advanced,
                 selected=len(pinned),wanted=len(wanted),sent_count=len(sent))
    if gauge_missing:
        details.update(title_found=True,target_valid=False)
        incidents.signal(ctx,"timeout",frame=frame,**details)
    else:
        clicks.failed(ctx,"timeout",frame=frame,**details)
    restart.fail(ctx,"timeout",frame=frame,**details)
