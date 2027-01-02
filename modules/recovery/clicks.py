"""统一的点击登记、结果确认和补点资格。不能直接发键，不能用发送回执代替界面变化。"""
from contextlib import contextmanager
from dataclasses import dataclass
import time
import weakref

from modules.recovery import incidents,run_trace

# 右上空位的四步只改变界面或当前选择，最后的开始才改变派遣进度。
ESTATE_NAVIGATION=frozenset(("estate_overview","estate_choose","estate_pick","estate_return"))
ESTATE_CHOICES=ESTATE_NAVIGATION | {"estate_first_start"}
_DAILY_RELOCATABLE=ESTATE_CHOICES | {"monthly_claim","monthly_close","estate_claim","estate_assist",
                                    "estate_dispatch","assist_close","pass_notice_close","mail_claim","stage_claim","dismiss"}

# 这些步骤依赖业务结果。普通翻页只核实原控件；这里还须证明本次动作确实没有生效。
# 分类用于选择证据，不以按钮名称、后缀或一次鼠标回报永久否决重新定位。
_RESULT_STEPS=frozenset((
    # 领取和原回执的关闭各自核实，无条件重复会错领下一笔。
    "monthly_claim","monthly_close","daily_claim","mail_claim","estate_claim",
    "estate_assist","estate_dispatch","estate_first_start","pass_experience","pass_items","stage_claim",
    # 资源或局内进度用对应的业务凭据，不能借普通翻页的许可。
    "reward_claim","refill_confirm","case_claim","coffee_start","coffee_claim","coffee_end",
    "vine_balance","vine_tutorial","vine_submit",
    # 入场、战斗和异常恢复依赖原关、同一提示或战斗状态。
    "enter","disconnect","practice_unpaid","book_again","case_party","coffee_recover",
    "revive","story_skip","combat_tool","hero_fight","gear_fight","book_fight"))
_RESULT_NEXT=("vine_report","vine_finish","vine_skip","vine_leave_offer")
_KINDS=frozenset(("open","tab","next","select","dismiss","exit"))


@dataclass
class _Action:
    game:object
    task:str
    epoch:int
    phase:str
    point:tuple|None  # 制作翻页使用空格，没有鼠标坐标。
    before:int
    restricted:bool
    sent_at:float=0.
    retries:int=0
    requested:bool=False
    finished:bool=False
    failed:bool=False
    uncertain:bool=False
    # 最终看护放行、进入系统调用前置真。系统调用本身异常时 delivered 仍可能没有递增。
    attempted:bool=False
    guide:tuple|None=None
    # 只保留本杯的步骤、目标和一笔首发关系，不保留识图帧。归还时核对的是对象身份。
    coffee_key:tuple|None=None
    ticket:object=None
    retry_of:object=None
    withdrawn:int=0
    panel_key:tuple|None=None
    store_order:bool=False
    store_gate:tuple|None=None
    simple_option:bool=False
    navigation:tuple|None=None
    observe_only:bool=False
    # 仅普通局部导航按下回报后记录基准客户区位置、物理偏移、实测框交集。原 point 继续代表请求。
    nav_landing:tuple|None=None


@contextmanager
def mode_row(ctx,row):
    """只标记设置页展开经典模式下拉的动作。选项切换和真实战斗没有这份资格。"""
    if (ctx.phase!="battle" or not row or row.text!="经典模式" or ctx._frame is None
            or vars(ctx).get("_combat") is not None or vars(ctx).get("_settings_row") is not None):
        raise RuntimeError("战斗设置入口与本次模式不符")
    ctx._settings_row=(ctx._frame,(row.x,row.y))
    try:
        yield
    finally:
        ctx._settings_row=None


def _simple_return(ctx):
    """只有专用的展示页或已经结清的左侧返回按钮，才可在原页确认后再试。"""
    from modules.recovery import menu_recovery
    if not menu_recovery.returning(ctx):
        return False
    state=vars(ctx)
    if ctx.phase=="book_exit":
        # 只认强绑定的“战败退出”。普通成功页、再战与领取均不借用此补点许可。
        return bool(state.get("_defeat_exit") and state["_defeat_exit"][0] is ctx._frame
                    and state["_defeat_exit"][5].text=="退出历练")
    if ctx.phase in ("coffee_shop_exit","vine_exit",*_RESULT_NEXT):
        return True
    if ctx.phase=="coffee_failure":
        ticket=state.get("_failed_coffee_ticket")
        if state.get("_stranded_failure") or state.get("_failed_coffee_balance") is None:
            return False
    elif ctx.phase=="coffee_report":
        ticket=state.get("_coffee_delivered")
    else:
        return False
    return bool(ticket and getattr(ctx,"ledger",None) and ticket.owner==ctx.ledger.owner
                and getattr(ctx,"energy_session",None) and ticket.owner==ctx.energy_session.key)


def _guide_proof(ctx,point):
    """只有已登记本局的教学关闭可绕过普通在途票据限制，不能将教学资格交给开局、领奖或交杯。"""
    state=vars(ctx)
    ticket=state.get("coffee_ticket")
    frame=state.get("_frame")
    opened=state.get("_coffee_opened")
    if (ctx.phase!="coffee_intro" or frame is None or frame.flags.writeable
            or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set()
            or ctx.task_id not in ("coffee","peak","fast","daily_plan")
            or ticket is None or ticket is not state.get("_payment") or state.get("_sent") is not True
            or not opened or opened[0] is not ticket or not ctx.same_window_after_shift(opened[1],state.get("_quote_epoch"))
            or not state.get("ledger") or not state.get("run_record")
            or ticket.owner!=ctx.ledger.owner or set(ctx.run_record.pending)!={ticket.stamp}
            or tuple(ctx.ledger.pending())!=(ticket,)
            or any(state.get(k) is not None for k in ("_reward_quote","_coffee_choice","_brewing","_coffee_delivered",
                                                       "_coffee_claim_point","_monthly","_coffee_ending","cost_token"))):
        return None
    from modules.control.vision import vision
    from modules.coffee import coffee_menu
    page=coffee_menu.menu_page(vision.recognized(frame),frame)
    note=coffee_menu._guide(page,frame)
    identity=coffee_menu._guide_id(page,note)
    if (not identity or page.without_controls(note[1]).blocking_notice()
            or point is not None and (note[1].x,note[1].y)!=point):
        return None
    return id(ticket),identity


def _holding_navigation(ctx,point):
    """仅绑定原店查看和收起动作。由临按看护核过的实测槽号，不给买卖、刷新签发补点。"""
    mark=vars(ctx).get("_vine_store")
    if not mark or ctx.phase!="vine_shop" or ctx.task_id!="vine":
        return None
    from modules.vine.strategy.holdings import Action
    image,button,order,epoch,sent=mark
    if (not isinstance(order,Action) or order.kind not in ("查看知情者","收起知情者")
            or button.text!=order.kind or order.point!=point or point!=(button.x,button.y)
            or image is not ctx._frame or epoch!=ctx.focus_epoch or sent!=ctx.delivered
            or order.deal is not None):
        return None
    return (order.kind,order.identity,order.name,order.index,order.count,order.capacity,order.balance)


def _simple_option(ctx,point=None):
    """只认当前完整画面的经典模式原行及展开的简化模式选项，不借用页签、滚轮或实战凭据。"""
    state=vars(ctx)
    if (ctx.phase!="battle" or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set()
            or any(state.get(k) is not None for k in ("_combat","_settings_row","_local_nav"))
            or state.get("_precision_read") is ctx._frame):
        return False
    from modules.control.vision import vision
    current=vision.recent(ctx)
    if not current or not current[1].has("简化模式"):
        return False
    from modules.combat import combat
    option=combat.expanded_mode(vision.clear_navigation(current[1]))
    return bool(option and option.bounds and (point is None or point==(option.x,option.y)))


def _restricted(ctx,point=None,*,guide=None,simple_option=False,panel_key=None):
    """根据落点使用的实际凭据分类，不能由调用方自报一个无风险按钮绕过。"""
    s=vars(ctx)
    if ctx.phase in _RESULT_STEPS:
        return True
    if ctx.phase=="coffee_intro" and guide is not None:
        return False
    if ctx.phase=="battle":
        # 同一阶段代号也用于战斗。只有本帧已定位的设置页签、模式行或轮切设置可申请重新定位。
        nav=s.get("_local_nav")
        mode=s.get("_settings_row")
        frame=s.get("_frame")
        if (frame is None or s.get("_combat") is not None or not (
                nav and nav[0] is frame and nav[1]=="battle" and nav[2]==point
                or mode and mode[0] is frame and mode[1]==point
                or s.get("_precision_read") is frame or simple_option)):
            return True
    if (s.get("_return_intent") is not None or ctx.phase in
            ("coffee_failure","coffee_report","coffee_shop_exit","vine_exit","vine_result",*_RESULT_NEXT)):
        if not _simple_return(ctx):
            return True
    if ctx.phase=="coffee_play":
        order=s.get("_coffee_choice")
        # 两种工序的空格都只允许在同一顾客、同一订单和同一勾选仍在时申请一次。
        if not order or s.get("_coffee_delivered") is not None or s.get("_brewing") is not None:
            return True
        if s.get("_payment") is not s.get("coffee_ticket"):
            return True
        return order[1] not in ("咖啡豆","配料")
    if s.get("_vine_store") is not None and panel_key is None:
        return True
    if any(s.get(k) is not None for k in ("_monthly","_reward_quote","_reward_delivery","_hand_step",
           "_vine_submit","_stage_reward","_coffee_ending","_case_party","_stranded_failure",
           "_dungeon_entry","_pass_claim","_daily_row","cost_token")):
        return True
    return bool(s.get("_payment") is not None or s.get("coffee_ticket") is not None
                or getattr(s.get("run_record"),"pending",None))


def delivery_unknown(ctx):
    """已进入系统而无回报，或动作被中断且没有可靠后继。计数未增加不证明未发。"""
    state=vars(ctx)
    action=state.get("_last_click")
    # 看护在收费动作交系统前把 False 改为 None。没有该字段的普通动作仍按自身回报判断。
    return bool(state.get("_sent",False) is None or action and not action.finished
                and (action.uncertain or action.attempted and not action.sent_at))


def pending_store(ctx):
    """商店临时证明在发送后就会撤销。仍未核到结果的交易只挡恢复，不把查阅或收起算作买卖。"""
    act=vars(ctx).get("_last_click")
    return bool(act and act.store_order and not act.finished and (act.attempted or act.sent_at or act.uncertain))


def unsent(ctx,action):
    """只证明本次左键没有交给系统。不能据此点击、续期、改票、补点或跳过原业务核验。"""
    watch=vars(ctx).get("_watch")
    return bool(action is not None and action is vars(ctx).get("_last_click")
                and action.task==ctx.task_id and action.phase==ctx.phase and action.before==ctx.delivered
                and vars(ctx).get("_sent",False) is not None
                and not (action.attempted or action.sent_at or action.uncertain or action.finished
                         or action.retries or action.requested or ctx._committing or ctx.stop.is_set())
                and watch and watch.ctx is ctx and watch.armed.is_set() and watch.held is not None
                and not watch.held.active and watch.release_error is None
                and ctx.same_read_scope(action.game,action.epoch))


def reported_unsent_motion(ctx,error):
    """只合并同一异常、同一笔未送达的临按变页。送达或看护状态变化后照常上报。"""
    mark=vars(error).get("_reported_unsent_motion")
    if mark is None:
        return False
    action=mark()
    if action and action.phase=="enter":
        at=vars(error).get("_entry_rejected_at")
        if at is None or at!=vars(ctx).get("_trace_frames"):
            return False
    return bool(unsent(ctx,action) and not ctx._watch.held.channel_failed
                and action.game is ctx.game and action.epoch==ctx.focus_epoch)


# 所有模块在交接时只看尚未处理完的原单。_sent=True 表示某笔曾送达，
# 它会留到整轮结束，不能单独拿来阻止之后的导航。
_OPEN_ACTIONS=("_payment","cost_token","_reward_quote","coffee_ticket","_monthly",
               "_reward_success","_reward_delivery")


def unsettled(ctx):
    """只核在途回执和送达不明的操作。成功页缓存不能被算成未结账。"""
    state=vars(ctx)
    ledger=state.get("ledger")
    pending=getattr(state.get("run_record"),"pending",None)
    if delivery_unknown(ctx) or pending_store(ctx) or pending or ledger is not None and ledger.pending():
        return True
    if (state.get("_sent") or state.get("claim_attempted")) and (ledger is None or pending is None):
        return True
    return (getattr(state.get("energy_session"),"_pending_ticket",None) is not None
            or any(state.get(key) is not None for key in _OPEN_ACTIONS))


def in_flight(ctx):
    """交接前还要避开未结束的入场、再战或领奖界面，这些页面本身不是欠账。"""
    state=vars(ctx)
    return unsettled(ctx) or any(state.get(k) is not None for k in ("_reward_result","_again","_dungeon_entry"))


def navigation_clear(ctx):
    """普通导航只受本步尚未结清的操作影响；窗口、急停与实际目标由输入看护核实。"""
    state=vars(ctx)
    return not (state.get("_reward_opened") or getattr(state.get("vine_book"),"change_pending",False)
                or in_flight(ctx))


def daily_relocation(ctx):
    """仅供看护把未发的日常请求退回原业务。月卡提交前后分开，领后绝不重走领取。"""
    state=vars(ctx)
    action=state.get("_last_click")
    if (ctx.phase not in _DAILY_RELOCATABLE or not unsent(ctx,action)
            or state.get("_payment") is not None or state.get("cost_token") is not None):
        return False
    card=state.get("_monthly")
    if ctx.phase in ("monthly_claim","monthly_close"):
        if (not card or not action.restricted or card.closed or not state.get("auto_monthly")
                or not getattr(ctx.stop,"monthly_attempted",False)):
            return False
        if ctx.phase=="monthly_claim":
            return bool(action.point==card.claim and card.ticket is None and not ctx.claim_attempted)
        return bool(action.point==card.close and card.ticket and card.ticket.name=="monthly" and ctx.claim_attempted)
    if card or state.get("_reward_quote") is not None:
        return False
    if ctx.phase in ESTATE_CHOICES:
        # 这里只退还未发的意图。平移会清空旧帧，重读后仍要以原作用域和新点申请输入。
        choice=state.get("_estate_choice")
        if not choice or choice.phase!=ctx.phase or not choice.scope.same_context(ctx):
            return False
        ticket=choice.scope.ticket
        if ctx.phase in ESTATE_NAVIGATION:
            return ticket is None and not action.restricted
        return bool(action.restricted and ctx.claim_attempted and ticket and ticket.name=="estate_dispatch")
    if ctx.phase=="dismiss":
        # 发奖层下面的领取已经发出。只撤销尚未按下的关闭，不撤销原领取，不借新图重新申请原票。
        scope=state.get("_daily_gift")
        issued=getattr(scope,"gift_source",None)
        ledger=state.get("ledger")
        pending=ledger.pending() if ledger else ()
        return bool(issued and issued.attempted and issued.sent_at and issued.restricted and not issued.uncertain
                    and issued.task==ctx.task_id and issued.before+1==ctx.delivered and ctx.claim_attempted
                    and ctx.same_read_scope(issued.game,issued.epoch) and scope.controller is ctx
                    and scope.watch is ctx._watch and scope.stop is ctx.stop and scope.ledger is ledger
                    and not getattr(scope,"gift_close",None) and len(pending)==1 and pending[0] is scope.ticket)
    if ctx.phase in ("mail_claim","stage_claim"):
        mark=state.get("_mail_read" if ctx.phase=="mail_claim" else "_stage_reward")
        return bool(mark and action.restricted and ctx.claim_attempted)
    if ctx.phase in ("pass_notice_close","assist_close"):
        return bool(state.get("_pass_notice") if ctx.phase=="pass_notice_close" else state.get("_assist_origin"))
    return bool(action.restricted and ctx.claim_attempted
                and (ctx.phase!="estate_claim" or not getattr(ctx.stop,"_maid49_income_issued",False)))


def _bound(ctx,act):
    return bool(act and ctx.game is act.game and ctx.task_id==act.task
                and ctx.focus_epoch==act.epoch and not ctx.focus_pending.is_set()
                and ctx.delivered==act.before+1 and act.sent_at and not ctx.stop.is_set())


_COFFEE_NAV=("coffee_select","coffee_intro","coffee_failure","coffee_report","coffee_shop_exit")


def _navigation(ctx):
    """只绑定普通展示页原关或原票。不把送达号、坐标或营业任务名当作结果。"""
    phase=ctx.phase
    if phase not in _COFFEE_NAV:
        return None
    s=vars(ctx)
    if phase=="coffee_select":
        row=s.get("_coffee_row")
        return (phase,*row) if row is not None else None
    if phase=="coffee_shop_exit":
        return (phase,id(s.get("energy_session")),id(s.get("ledger")))
    ticket=s.get({"coffee_intro":"coffee_ticket","coffee_report":"_coffee_delivered",
                  "coffee_failure":"_failed_coffee_ticket"}[phase])
    return (phase,id(ticket)) if ticket is not None else None


def _start(ctx,point):
    """登记鼠标动作或咖啡制作空格，重试只属于原动作。"""
    old=vars(ctx).get("_last_click")
    if vars(ctx).get("_sent",False) is None or old and not old.finished and old.attempted and not old.sent_at:
        # 系统按下没有返回。已明确送达的切窗另由原业务核实松键和后继，绝不续用补点许可。
        raise RuntimeError("上一笔点击送达不明，保留原动作核实，未发送新点击")
    if pending_store(ctx):
        raise RuntimeError("上笔店内交易仍待核实，未用新点击覆盖原单")
    if point is None:
        selected=vars(ctx).get("_coffee_choice")
        if (ctx.phase!="coffee_play" or not selected or selected[0] is not ctx._frame
                or selected[1] not in ("咖啡豆","配料") or selected[3] is not None):
            raise RuntimeError("未绑定完成选料的制作工序，未登记空格")
    else:
        point=tuple(map(int,point))
    guide=_guide_proof(ctx,point) if ctx.phase=="coffee_intro" else None
    choice=vars(ctx).get("_coffee_choice") if ctx.phase=="coffee_play" else None
    key=(choice[1],choice[3]) if choice else None
    ticket=vars(ctx).get("coffee_ticket") if choice else None
    retries=0
    navigation=_navigation(ctx)
    panel_key=_holding_navigation(ctx,point)
    simple_option=_simple_option(ctx,point)
    # 查看/收起和交易的区别已由本次按钮、实物、原单与送达序号核实，只用这一份分类。
    restricted=_restricted(ctx,point,guide=guide,simple_option=simple_option,panel_key=panel_key)
    retry=vars(ctx).get("_missed_target")
    if retry is not None:
        # 仅允许已核实失败的那一次点击继续，不能把已撤销的请求变成另一个首次点击。
        if (not retry.applies(ctx,old,point) or old.requested or old.retries or old.uncertain
                or old.finished or not _verified_frame(ctx,old,retry.frame) or not _bound(ctx,old)
                or old.store_order or old.restricted!=restricted or old.panel_key!=panel_key
                or old.coffee_key!=key or old.ticket is not ticket or old.navigation!=navigation):
            raise RuntimeError("补点对应的任务、原单或实际目标已变，交回原步骤核实")
        retries=1
    elif old and old.requested:
        old.requested=False
        # 当前动作由原业务重新定位，坐标随文字框移动。更换步骤或失去证据时不能改记成新的首次点击。
        if (old.finished or old.phase!=ctx.phase or not _bound(ctx,old) or old.uncertain or old.restricted
                or old.guide!=guide or old.simple_option!=simple_option or old.retries
                or old.observe_only or old.navigation!=navigation
                or restricted
                or old.coffee_key!=key or old.ticket is not ticket or old.panel_key!=panel_key
                or not _verified_frame(ctx,old,ctx._frame)):
            old.finished=True
            raise RuntimeError("补点前原窗口或点击条件已经变化，未再次按下")
        retries=1
    act=_Action(ctx.game,ctx.task_id,ctx.focus_epoch,ctx.phase,point,ctx.delivered,
                restricted,retries=retries,guide=guide,
                simple_option=simple_option,navigation=navigation,
                coffee_key=key,ticket=ticket,retry_of=old if retries and (retry is not None or choice or navigation
                    or vars(ctx).get("_menu_mark") is not None or ctx.phase=="lesson_card"
                    or ctx.phase=="assist_close"
                    or ctx.phase=="menu_return" and vars(ctx).get("_menu_escape") and ctx._menu_escape[4]=="旅馆详情") else None,
                panel_key=panel_key,store_order=ctx.task_id=="vine" and (
                    ctx.phase=="vine_shop" and vars(ctx).get("_vine_store") is not None and panel_key is None
                    or ctx.phase=="vine_tutorial" and vars(ctx).get("_lesson") is not None))
    gate=vars(ctx).get("vine_focus")
    if act.store_order and act.phase=="vine_shop" and gate is not None:
        act.store_gate=(gate,gate.generation)
    ctx._click_observation=None
    ctx._last_click=act
    return act


@contextmanager
def delivery(ctx,point):
    """进入临按检查前登记，退出原松键保护区后再上报。按下前失败和送达后异常分别处理。"""
    try:
        act=_start(ctx,point)
    except Exception as error:
        # 还没有新登记，不能把原来的一笔当作本次未发的动作。
        if not ctx.stop.is_set():
            incidents.signal(ctx,"blocked",error=error)
        raise
    try:
        yield act
    except Exception as error:
        act.uncertain=bool(act.attempted or act.uncertain or ctx.delivered!=act.before
                           or vars(ctx).get("_sent",False) is None)
        if not ctx.stop.is_set() and not ctx._committing and not reported_unsent_motion(ctx,error):
            failed(ctx,"blocked" if act.uncertain else "motion",error=error)
        raise


def delivered(act):
    """仅在看护确认按下后打时间戳。热路径不截屏、不写盘、不持有任何游戏锁。"""
    if act is not None:
        act.sent_at=time.monotonic()


def restore_unissued(ctx,prior):
    """仅恢复选料或同杯工序首发的观察状态。未交系统的补点不能吞掉机会，也不能自动续发。"""
    from modules.recovery import retrying
    ctx.check()
    state=vars(ctx)
    act=state.get("_last_click")
    watch=state.get("_watch")
    if (not prior or not act or act.retry_of is not prior or ctx.phase!="coffee_play"
            or prior.phase!=ctx.phase or act.phase!=ctx.phase or ctx.task_id!=act.task
            or not _bound(ctx,prior) or prior.game is not ctx.game or act.game is not ctx.game
            or act.epoch!=ctx.focus_epoch or act.before!=ctx.delivered or act.retries!=1
            or prior.retries or not prior.attempted or not act.failed or prior.withdrawn>=retrying.MAX_RETRIES
            or prior.restricted or act.restricted or prior.uncertain or prior.requested or prior.finished
            or act.attempted or act.sent_at or act.uncertain or act.requested or act.finished
            or not prior.coffee_key or prior.coffee_key!=act.coffee_key
            or prior.coffee_key[0] not in ("咖啡豆","配料")
            or act.ticket is not prior.ticket or prior.ticket is not state.get("coffee_ticket")
            or state.get("_payment") is not prior.ticket or time.monotonic()>=ctx.end
            or not ctx.writable or ctx._committing or not watch or watch.ctx is not ctx
            or not watch.armed.is_set() or watch.held is None or watch.held.active or watch.release_error is not None
            or any(state.get(k) is not None for k in ("_coffee_choice","_coffee_delivered","_brewing",
                                                       "_coffee_ending","_monthly","cost_token"))):
        return False
    # 旧动作和旧观察都作废。调用者仍须在原时限内读新图、重验原订单和结果、重新申请公共许可。
    act.finished=True
    prior.withdrawn+=1
    ctx._last_click=prior
    ctx._click_observation=None
    run_trace.event(ctx,"取消补点",{"本步编号":act.before+1,"已送达":False,"是否补点":True},origin=True)
    ctx.log("补点在按下前已撤销，先用新画面核实原点击和订单")
    return True


def _withdraw_lesson(ctx,prior):
    """教学补点未发时归还首发观察。"""
    return _restore_observation(ctx,prior,"lesson_card")


def withdraw_detail(ctx,prior):
    """只归还已核实的原详情返回。未发补点的旧落点和申请全部失效。"""
    mark=vars(ctx).get("_menu_escape")
    if not mark or mark[4]!="旅馆详情" or not mark[7] or not vars(ctx).get("_opening_menu"):
        return False
    return _restore_observation(ctx,prior,"menu_return")


def _restore_observation(ctx,prior,phase):
    """原点击已发、补点尚未交系统时，只能重新观察原点击，不能在这里再次点击。"""
    from modules.recovery import retrying
    act=vars(ctx).get("_last_click")
    watch=vars(ctx).get("_watch")
    if (not prior or not act or act.retry_of is not prior or act.retries!=1 or not act.failed
            or ctx.phase!=phase or prior.phase!=ctx.phase or act.phase!=ctx.phase
            or act.task!=ctx.task_id or prior.task!=ctx.task_id or act.before!=ctx.delivered
            or prior.before+1!=ctx.delivered or not prior.sent_at or not prior.attempted
            or prior.retries or prior.withdrawn>=retrying.MAX_RETRIES
            or act.attempted or act.sent_at or ctx.stop.is_set() or ctx._committing
            or any(a.uncertain or a.requested or a.finished or a.restricted for a in (act,prior))
            or not watch or watch.ctx is not ctx or not watch.armed.is_set() or not watch.held or watch.held.active
            or watch.release_error is not None or watch.held.channel_failed or delivery_unknown(ctx)
            or not ctx.same_read_scope(prior.game,prior.epoch)):
        return False
    act.finished=True
    prior.withdrawn+=1
    ctx._last_click=prior
    ctx._click_observation=None
    run_trace.event(ctx,"取消补点",{"本步编号":act.before+1,"已送达":False,"是否补点":True},origin=True)
    return True


def restore_navigation_observation(ctx,prior,*,deadline):
    """补点尚未交系统时回到原点击，只等已有结果。无论登记前后，都不能再次请求补点。"""
    ctx.check()
    if not prior or ctx.phase not in _COFFEE_NAV or not prior.navigation or prior.navigation!=_navigation(ctx):
        return False
    return _observe_first(ctx,prior,deadline)


def withdraw_menu(ctx,prior):
    """普通菜单的补点确认没按下时，归还首击的只读回执。不能以此确认已切页。"""
    from modules.session.navigation import activity_marks
    ctx.check()
    if (ctx.phase not in activity_marks.FIXED and ctx.phase!="assist_close" or not prior or prior.navigation is not None
            or vars(ctx).get("_missed_target") is not None):
        return False
    return _observe_first(ctx,prior,ctx.end)


def _observe_first(ctx,prior,deadline):
    """复用原点击的任务、窗口、输入序号和撤销上限。不续期，不再申请第二次补点。"""
    s=vars(ctx)
    act=s.get("_last_click")
    if (not act or prior.phase!=ctx.phase
            or prior.finished or prior.restricted or prior.uncertain or prior.retries or prior.observe_only
            or not prior.attempted or not _bound(ctx,prior) or delivery_unknown(ctx)
            or ctx._committing or time.monotonic()>=min(deadline,ctx.end)):
        return False
    if act is prior:
        # 进入 delivery 前后继已出现。回收尚未消费的许可，仍保留首发记录。
        watch=s.get("_watch")
        if (not prior.requested or not watch or watch.ctx is not ctx or not watch.armed.is_set()
                or not watch.held or watch.held.active or watch.held.channel_failed
                or watch.release_error is not None or not ctx.same_read_scope(prior.game,prior.epoch)):
            return False
        prior.requested=False
        prior.withdrawn+=1
        ctx._click_observation=None
        run_trace.event(ctx,"取消补点",{"本步编号":prior.before+2,"已送达":False,"是否补点":True},origin=True)
    elif (act.navigation!=prior.navigation or act.game is not prior.game or act.epoch!=prior.epoch
          or not _restore_observation(ctx,prior,ctx.phase)):
        return False
    prior.observe_only=True
    return True


def cancel_retry(ctx):
    """原页迟到生效、换单或步骤中止时撤销尚未消费的补点。不能清账或重置同一步的重试额度。"""
    act=vars(ctx).get("_last_click")
    if not act or not act.requested:
        return False
    act.requested=False
    act.finished=True
    ctx._click_observation=None
    run_trace.event(ctx,"取消补点",{"本步编号":act.before+1,"已送达":bool(act.sent_at)},origin=True)
    return True


def _resumed_store(ctx,act):
    """仅核销已送达的原交易。牌桌先恢复原窗原号并实读同店收据，不给切回后补点资格。"""
    if (not act.store_gate or act.phase!=ctx.phase or act.phase!="vine_shop" or not act.store_order
            or not act.attempted or not act.restricted or act.retries or act.requested or act.panel_key):
        return False
    gate,generation=act.store_gate
    state=vars(ctx)
    watch=state.get("_watch")
    return bool(gate is state.get("vine_focus") and gate.generation>generation and not gate.pending.is_set()
                and gate.game is ctx.game and gate.run is ctx.run_record and gate.owner
                and gate.session is state.get("energy_session") and gate.book is state.get("vine_book")
                and all(owner in (None,gate.owner) for owner in (state.get("_menu_owner"),state.get("cycle_owner"),
                        getattr(gate.book,"owner",None),getattr(state.get("ledger"),"owner",None)))
                and (act.game.pid,act.game.hwnd,act.game.size)==(ctx.game.pid,ctx.game.hwnd,ctx.game.size)
                and not ctx.paid and not ctx.claim_attempted and not ctx._committing
                and watch and watch.ctx is ctx and watch.armed.is_set() and watch.held and not watch.held.active
                and watch.release_error is None and not watch.held.channel_failed)


def confirm_resumed_store(ctx,act,frame,gate):
    """原店先独立核实本单实物和收支。只允许本次切回后唯一原动作的新回执结清，不签发补点。"""
    if (not act or act is not vars(ctx).get("_last_click") or act.finished or not act.sent_at
            or act.task!=ctx.task_id or act.before+1!=ctx.delivered or act.epoch==ctx.focus_epoch
            or gate is None or gate is not vars(ctx).get("vine_focus") or ctx.stop.is_set()
            or ctx.focus_pending.is_set() or frame is None or frame is not ctx._frame
            or ctx.frame_epoch!=ctx.focus_epoch or vars(ctx).get("_sent",False) is None
            or not _resumed_store(ctx,act)):
        return False
    proof=vars(ctx).get("_click_observation")
    if (not proof or proof[0] is not frame or proof[1:3]!=(ctx.focus_epoch,ctx.delivered)
            or proof[3]<act.sent_at or proof[4] is not ctx.game):
        return False
    act.uncertain=False
    return _confirmed(ctx,act)


def confirm(ctx,frame=None):
    """功能以新画面证明动作成功后注销本次资格。不能用此返回值批准任何输入。"""
    act=vars(ctx).get("_last_click")
    if (not act or act.finished or frame is None or frame is not ctx._frame or vars(ctx).get("_sent",False) is None
            or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set() or ctx.stop.is_set()):
        return False
    if not _bound(ctx,act):
        # 平移或已由牌桌核清的同店收据只可确认原点击。补点仍要通过 _bound，不能沿用旧许可。
        if act.store_order and not ctx.same_window_after_shift(act.game,act.epoch):
            return confirm_resumed_store(ctx,act,frame,vars(ctx).get("vine_focus"))
        proof=vars(ctx).get("_click_observation")
        if (not act.sent_at or act.task!=ctx.task_id or act.before+1!=ctx.delivered
                or not proof or proof[0] is not frame or proof[1]!=ctx.focus_epoch
                or proof[2]!=ctx.delivered or proof[3]<act.sent_at or proof[4] is not ctx.game
                or not ctx.same_window_after_shift(act.game,act.epoch)):
            return False
    elif not _verified_frame(ctx,act,frame):
        return False
    if act.uncertain:
        watch=vars(ctx).get("_watch")
        if (not act.attempted or not act.sent_at or ctx._committing or not watch or watch.ctx is not ctx
                or not watch.held or watch.held.active or watch.held.channel_failed or watch.release_error is not None):
            return False
    return _confirmed(ctx,act)


def _confirmed(ctx,act):
    """两个核销入口共用收尾。常规票据是否真正到账由业务独立验证。"""
    run_trace.event(ctx,"结果确认",{"本步编号":act.before+1,"是否补点":bool(act.retries),
                    "已发至当前毫秒":max(0,int(1000*(time.monotonic()-act.sent_at))) if act.sent_at else 0},origin=True)
    act.finished=True
    act.requested=False
    ctx._click_observation=None
    return True


def failed(ctx,code="same_page",*,frame=None,error=None,**details):
    """失败入口本身不重发。包括费用、到账不明和只能由玩法退出重开的动作。"""
    state=vars(ctx)
    act=state.get("_last_click")
    # 关联本局、同一异常的未清事实，不依赖是否允许写日志。
    owner=state.get("_round_owner")
    if owner is not None and isinstance(error,Exception) and details.get("pending") is True:
        from modules.recovery import restart
        restart.note_pending(owner,error)
    if act and not act.finished:
        act.failed=True
        run_trace.event(ctx,"点击未确认",{"本步编号":act.before+1,"受限动作":bool(act.restricted),
                        "原因":incidents.REASONS.get(code,"未确认")},origin=True)
        if state.get("_sent",False) is None or act.attempted and not act.sent_at:
            # 系统调用抛错没有成功回报。不能把送达数字写成零，让排查者误判为可以再发。
            details.pop("sent_count",None)
            details["delivery_unknown"]=True
        else:
            details.setdefault("sent_count",max(0,min(1,ctx.delivered-act.before)))
        details.setdefault("attempt",act.retries+1)
        details.setdefault("elapsed_ms",int(1000*(time.monotonic()-act.sent_at)) if act.sent_at else 0)
        details.setdefault("action","点击")
    incidents.signal(ctx,code,frame=frame,error=error,**details)
    # 首击可能在临按复核时撤回，后续点击也可能在原帧定位时已到期。只沿用这一笔已留证的拒绝。
    if (act and act.task=="preflight" and act.phase=="enter" and act.restricted
            and code in ("motion","blocked") and frame is not None and unsent(ctx,act)
            and (frame is ctx._frame or frame is ctx._watch.review_frame)
            and "_reentry_epoch" not in state and (state.get("_title_wake")==ctx.focus_epoch
                                                  or state.get("_city_series") is not None)
            and details.get("target_valid") is False and details.get("sent_count")==0
            and not details.get("pending") and not details.get("delivery_unknown")):
        from modules.control.evidence import TitleChanged
        from modules.recovery import failure_scene
        note=failure_scene.recorded(error)
        history=state.get("run_record")
        if (type(error) is TitleChanged and note and note.code==code and history is not None
                and note.run is history._scene_run and note.number==history._scene_seq and not history.pending
                and "_entry_rejected_at" not in vars(error)):
            error._entry_rejected_at=state.get("_trace_frames")
            error._reported_unsent_motion=weakref.ref(act)
    # 输入看护若已明确交回同一笔未发请求的原图，移鼠标前过期也不重复生成三个仅文字现场。
    if (code=="motion" and isinstance(error,Exception) and act and not act.restricted
            and unsent(ctx,act) and frame is not None and (frame is ctx._frame or frame is ctx._watch.review_frame)
            and details.get("target_valid") is False and details.get("sent_count")==0
            and not details.get("pending") and not details.get("delivery_unknown")):
        from modules.control.evidence import NavChanged
        from modules.recovery import failure_scene
        if isinstance(error,NavChanged) and failure_scene.recorded(error):
            vars(error)["_reported_unsent_motion"]=weakref.ref(act)
    # 只有本次未发导航的临按拒绝才能由后续两层沿用。另一帧再次偏移应单独上报。
    if (code=="nav_pointer" and act and not act.restricted and unsent(ctx,act)
            and frame is not None and frame is ctx._watch.review_frame
            and details.get("sent_count")==0 and not details.get("delivery_unknown")
            and not details.get("pending") and getattr(error,"_nav_offset",None) is not None):
        from modules.recovery import failure_scene
        history=state.get("run_record")
        # 启用留证却没有写成首报时，保留上层兜底。隐私拒图仍有首报正文和索引。
        if (failure_scene.recorded(error)
                or getattr(history,"_prefs",None) is not None and not failure_scene.enabled(history)):
            vars(error)["_reported_unsent_motion"]=weakref.ref(act)
    # 旅馆对白的看护已交出临按原帧。只在原拒绝记录后标记，不持有画面或动作上下文。
    if (code=="motion" and act and act.task=="hotel" and act.phase.startswith(
            ("hotel_talk_fast_","hotel_talk_free_","hotel_event_end_fast_"))
            and frame is not None and frame is state.get("hotel_judgment_frame")
            and details.get("target_valid") is False and details.get("sent_count")==0
            and not details.get("pending") and not details.get("delivery_unknown") and unsent(ctx,act)):
        from modules.control.evidence import NavChanged
        if type(error) is NavChanged:
            vars(error)["_reported_unsent_motion"]=weakref.ref(act)
    return False


def _verified_frame(ctx,act,frame):
    """同时绑定实际的输入次序与原窗口。证据开关只影响存储，不影响是否允许重试。"""
    proof=vars(ctx).get("_click_observation")
    return bool(frame is not None and frame is ctx._frame and ctx.frame_epoch==ctx.focus_epoch
                and proof and proof[0] is frame and proof[1]==act.epoch
                and proof[2]==ctx.delivered and proof[3]>=act.sent_at and proof[4] is ctx.game)


def retry_boundary(ctx):
    """本次空手补查后允许用于判断是否补点的最早取景时刻。"""
    return getattr(vars(ctx).get("_watch"),"idle_valid_after",0.)


def restart_observation(ctx,act,previous):
    """撤回跨越补查的未用许可。仅限同一个尚未补按的普通动作，原送达、回执和额度不变。"""
    if (not act or act is not vars(ctx).get("_last_click") or previous>=retry_boundary(ctx)
            or not _bound(ctx,act) or act.phase!=ctx.phase or not act.sent_at or ctx.delivered!=act.before+1
            or act.retries or act.finished or act.restricted or act.uncertain or act.observe_only
            or ctx._committing or ctx.stop.is_set()):
        return False
    if act.requested:
        act.requested=False
    run_trace.event(ctx,"取消补点",{"本步编号":act.before+1,"已送达":True,
                    "检查结果":"空手补查，作废旧图。原点击不重发，先重读实际页面"})
    return True


def retry_frame_current(ctx,frame):
    """仅核对补点时效。恢复前已发的原动作仍能核账，但旧图不授予第二次点击。"""
    floor=retry_boundary(ctx)
    if not floor:
        return True
    sample=vars(ctx).get("_click_observation")
    return bool(sample and sample[0] is frame and sample[3]>=floor and ctx.last_frame>=floor)


def observed_on(ctx,act,frame):
    """只核实来自同一次输入后的有效新图，当前阶段可处于等待回执，不代表获得点击许可。"""
    return bool(_bound(ctx,act) and _verified_frame(ctx,act,frame))


def observed(ctx,frame):
    """在实际取图后登记当前图对象。仅保存最近一次引用，不能从图本身构造送达凭证。"""
    act=vars(ctx).get("_last_click")
    if act and act.sent_at and not act.finished:
        ctx._click_observation=(frame,ctx.focus_epoch,ctx.delivered,time.monotonic(),ctx.game)


@dataclass
class _RetryTarget:
    """只在本次重定位的调用栈上保留原图、新点和结果依据，松键后立即释放。"""
    prior:_Action
    frame:object
    point:tuple
    verify:object
    ledger:object
    ticket:object
    session:object
    record:object
    owner:tuple
    reviewed:object=None

    def applies(self,ctx,prior,point):
        s=vars(ctx)
        return bool(prior is self.prior and point==self.point and ctx.phase==prior.phase
                    and self.ledger is s.get("ledger") and self.session is s.get("energy_session")
                    and self.record is s.get("run_record") and self.owner==_owners(ctx)
                    and ctx._frame is self.frame and ctx.frame_epoch==prior.epoch
                    and s.get("_sent",False) is not None and not s.get("cost_token")
                    and s.get("_reward_quote") is None and s.get("_reward_delivery") is None
                    and not s.get("_stranded_failure") and not s.get("_menu_denied")
                    and not s.get("_menu_preserved") and not ctx.stop.is_set())

    def same_receipt(self,ctx):
        """只接收原未结清的免费票。已开局的咖啡仅复核打开退出提示，不能结算或扣点。"""
        pending=self.ledger.pending() if self.ledger is not None else ()
        ticket=self.ticket
        if getattr(self.record,"pending",None) and (
                ticket is None or self.record.pending!={ticket.stamp}):
            return False
        payment=vars(ctx).get("_payment")
        if ticket is None:
            if ctx.phase=="vine_submit" and (not vars(ctx).get("_hand_step") or vars(ctx).get("_vine_submit") is not None):
                return False
            return not pending and payment is None
        if len(pending)!=1 or pending[0] is not ticket:
            return False
        if payment is not None:
            ending=vars(ctx).get("_coffee_ending")
            return bool(ctx.phase=="coffee_end" and vars(ctx).get("_sent") is True
                        and ticket is payment is vars(ctx).get("coffee_ticket") and ending
                        and ending[0] is ticket and ending[2]=="退出" and ending[3]==ctx.delivered)
        from modules.management.resources import receipts
        return ticket.name not in receipts.CHARGES


def _owners(ctx):
    s=vars(ctx)
    return (getattr(s.get("ledger"),"owner",None),getattr(s.get("energy_session"),"key",None),
            s.get("_menu_owner"),s.get("cycle_owner"))


def retry_unissued(ctx):
    """仅在补点请求仍未交给系统时撤销旧意图。画面过期也可以撤销，不能据此再次按下。"""
    retry=vars(ctx).get("_missed_target")
    act=vars(ctx).get("_last_click")
    return bool(retry and act and act.retry_of is retry.prior and act.retries==1
                and act.before==ctx.delivered and not (act.attempted or act.sent_at or act.uncertain)
                and not ctx._committing and not ctx.stop.is_set() and not ctx._watch.held.active)


def missed_retry(ctx,act):
    """临按共用的内存检查。不得把原点击当成未发送，也不把通用重试改成领取许可。"""
    retry=vars(ctx).get("_missed_target")
    return bool(retry and act and act is vars(ctx).get("_last_click")
                and act.retries==1 and act.before==ctx.delivered and act.phase==ctx.phase
                and not (act.attempted or act.uncertain or act.sent_at or act.finished or act.requested)
                and retry.applies(ctx,act.retry_of,act.point) and _bound(ctx,retry.prior))


def review_retry(ctx,frame):
    """原业务临按核验通过之后复用它刚取的新图。回执已到、来源已变或重定位失效时撤销。"""
    retry=vars(ctx).get("_missed_target")
    if retry is None:
        return
    from modules.control.evidence import NavChanged
    if (frame is None or frame is retry.frame or not missed_retry(ctx,ctx._watch.pending_click())
            or not retry.same_receipt(ctx) or retry.verify(frame) is not True):
        raise NavChanged("原点击已经生效或目标变化，取消补点，重读原步骤")
    retry.reviewed=frame


def retry_missed(ctx,frame,point,*,prior,verify,ticket=None):
    """由业务在有明确未生效证据的原页调用。原票、新图、临按复核均齐才给同一目标补一次。"""
    from modules.control import evidence
    from modules.recovery import retrying
    ctx.check()
    s=vars(ctx)
    if (not prior or prior is not s.get("_last_click") or not prior.attempted or not prior.point
            or not prior.sent_at or prior.retries or prior.finished or prior.requested or prior.observe_only
            or prior.uncertain or prior.store_order or prior.phase!=ctx.phase or not callable(verify) or not point
            or not ctx.writable or ctx._committing or s.get("_missed_target") or delivery_unknown(ctx)
            or not _bound(ctx,prior) or not _verified_frame(ctx,prior,frame) or not retry_frame_current(ctx,frame)):
        return False
    watch=s.get("_watch")
    if (not watch or watch.ctx is not ctx or not watch.armed.is_set() or not watch.held or watch.held.active
            or watch.held.channel_failed or watch.release_error is not None):
        return False
    target=_RetryTarget(prior,frame,tuple(map(int,point)),verify,s.get("ledger"),ticket,
                        s.get("energy_session"),s.get("run_record"),_owners(ctx))
    if not target.applies(ctx,prior,target.point) or not target.same_receipt(ctx):
        return False
    if not prior.failed:
        failed(ctx,"same_page",frame=frame,same_page=True,can_repeat=True)
    ctx.check()
    if not retry_frame_current(ctx,frame):
        return False
    run_trace.event(ctx,"补点许可",{"本步编号":prior.before+1,"检查结果":True,"同页证据":True,
                    "原控件一致":True,"未见生效":True},origin=True)
    ctx.log("原操作未生效 · 已重新定位，按下前再看实际结果，最多补一次")
    s["_missed_target"]=target
    try:
        try:
            ctx.click(*target.point)
        except (evidence.NavChanged,retrying.FrameChanged) as error:
            # 迟到回执作废新请求，保留首击给业务核销。送达不明或急停必须向上交还。
            act=s.get("_last_click")
            if (not act or act.retry_of is not prior or act.attempted or act.sent_at or act.uncertain
                    or ctx.delivered!=prior.before+1 or ctx._committing or watch.held.active
                    or watch.release_error is not None or watch.held.channel_failed or ctx.stop.is_set()):
                raise
            ctx.check()
            act.finished=True
            prior.observe_only=True
            ctx._last_click=prior
            ctx._click_observation=None
            run_trace.event(ctx,"取消补点",{"本步编号":act.before+1,"已送达":False,"是否补点":True},origin=True)
            return False
        act=s.get("_last_click")
        if (not act or act.retry_of is not prior or act.retries!=1 or act.before!=prior.before+1
                or not act.attempted or not act.sent_at or act.uncertain or ctx.delivered!=act.before+1):
            failed(ctx,"receipt",pending=True)
            raise RuntimeError("补点后的发送结果不明，保留原操作待核实")
        prior.finished=True
        return True
    finally:
        s.pop("_missed_target",None)


def retry_once(ctx,frame,*,kind,same_page,same_target,unchanged):
    """确认仍在同一页面、同一可用控件且操作未生效后，仅给原有输入看护一次重新验证机会。"""
    ctx.check()
    s=vars(ctx)
    act=s.get("_last_click")
    same=bool(same_page is True and same_target is True and unchanged is True)
    ordinary=bool(ctx.writable and not ctx._committing and not delivery_unknown(ctx)
                  and _bound(ctx,act) and act.phase==ctx.phase
                  and not act.finished and not act.uncertain and not act.restricted and not act.requested
                  and not act.observe_only and act.retries==0 and kind in _KINDS and _verified_frame(ctx,act,frame)
                  and retry_frame_current(ctx,frame)
                  and not s.get("_reconnecting") and not s.get("_menu_denied")
                  and not s.get("_menu_preserved") and not s.get("_monthly")
                  and not s.get("_stranded_failure") and not s.get("cost_token"))
    if ordinary and act.simple_option:
        ordinary=kind=="select" and _simple_option(ctx)
    if ordinary and act.panel_key:
        # 查看与收起必须对应原面板。和所有普通动作一起在下方核一次待核记录及原账。
        ordinary=bool(ctx.phase==act.phase=="vine_shop"
                      and kind==("open" if act.panel_key[0]=="查看知情者" else "dismiss"))
    if ordinary and act.phase=="coffee_play":
        ordinary=bool(act.coffee_key and act.coffee_key[0] in ("咖啡豆","配料")
                      and kind==("next" if act.coffee_key[1] is None else "select")
                      and ctx.phase=="coffee_play" and not s.get("_coffee_delivered")
                      and act.ticket is s.get("coffee_ticket") is s.get("_payment"))
    elif ordinary and act.guide is not None:
        ordinary=kind=="dismiss" and ctx.phase=="coffee_intro" and _guide_proof(ctx,None)==act.guide
    elif ordinary:
        required={"coffee_failure":"exit","coffee_report":"exit","coffee_shop_exit":"exit","book_exit":"exit",
                  "vine_exit":"exit",**{phase:"next" for phase in _RESULT_NEXT}}.get(act.phase)
        ordinary=(not required or kind==required) and (not getattr(ctx.run_record,"pending",None) and s.get("_payment") is None
                  and s.get("coffee_ticket") is None and (not s.get("ledger") or not ctx.ledger.pending()))
    allowed=bool(ordinary and same)
    failed(ctx,"coffee_next" if kind=="next" and act and act.phase=="coffee_play" else "same_page",
           frame=frame,same_page=same_page,can_repeat=allowed,action="下一步" if kind=="next" else "点击")
    ctx.check()
    allowed=bool(allowed and _bound(ctx,act) and s.get("_last_click") is act and act.phase==ctx.phase
                 and not act.finished and not act.requested and not act.uncertain
                 and not ctx._committing and _verified_frame(ctx,act,frame) and retry_frame_current(ctx,frame))
    run_trace.event(ctx,"补点许可",{"检查结果":allowed,"同页证据":same_page is True,
                    "原控件一致":same_target is True,"未见生效":unchanged is True},origin=True)
    if not allowed:
        return False
    act.requested=True
    try:
        ctx.log("点击未生效 · 已确认原页和原控件，重新核实后最多补点一次")
    except Exception:
        cancel_retry(ctx)
        raise
    return True


def channel_failed(error,log,*,stage=None):
    """未绑定游戏控制器的启动器或分身问题只记本地安全文字。"""
    return incidents.channel_error(error,log,stage=stage)
