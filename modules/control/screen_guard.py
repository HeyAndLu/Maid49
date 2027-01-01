"""动作前最后一道画面检查。只接受已实现的界面或同帧有效的战斗判定，不能用截图时间代替识别。"""
from modules.combat import revival
from modules.recovery import clicks, retrying, restart
from modules.dungeon.guard import (_choice_page)
from modules.dungeon.repeat.guard import _seek_prompt, _confirm_seek
from modules.session.launcher.guard import _confirm_enter
from modules.combat.guard import (_fight)
from modules.vine.guard import (_cards, _vine_lobby, _vine_turn)
from modules.coffee.guard import (_at_counter, _brew)
from modules.control.evidence import OrderChanged, BrewMoving, CombatChanged, SeekChanged, SeekRefocus, RewardInView, Proof, CombatProof, NavChanged, TransferChanged, TitleChanged, CounterChanged, LessonChanged, FrameUnclear, _require, _overlay, COMBAT, entering
from dataclasses import dataclass
import time

import numpy as np

from modules.control.vision import position, vision
from modules.management.resources import receipts


# 仅供查找候选。进入前还须通过原关、档位、报价和按钮实际范围的独立复核。
ENTRY_BOX=(1490,956,1810,1025)
# 静态查找和退层每步至多 30 秒。仍用另取的新帧核实当前目标，不能拿旧图补点。
STATIC_NAVIGATION=30.
# 红藤和咖啡的地图均有专属目标、原窗输入看护和按下前独立的地图复核。
ACTIVITY_TRAVEL=frozenset(("coffee_travel","vine_travel"))
PAID=frozenset(("coffee_start","coffee_claim","reward_claim","case_claim","vine_balance","refill_confirm"))
# 国服峰值计时结束后的两层版式。第一层空白继续，第二层只有左侧减号，领取另走原收费阶段。
PEAK_STEPS={"成绩继续":(960,926),"减少份数":(796,524)}
# 这些点击已由业务模块给出唯一页面和文字落点。背景动画变化时仍可重新定位同一个按钮。
LINKS=frozenset(("book_exit","hero_list","gear_list","hero_card","hero_travel","roam"))
# 仅普通菜单和免费领取。计时战斗、付费、移动等操作仍各自读取需要的局部状态。
STATIONARY=vision.NAVIGATION | LINKS | {"daily_claim","mail_claim","estate_claim","estate_assist",
    "estate_dispatch","dismiss",
    "books","supplies","book_enter","hero_enter","material_enter","gear_enter","teleport","gear_map","material_list"} | clicks.ESTATE_CHOICES

# 只对无费用、未按下的静态导航重建证明。没有旧按钮的业务、月卡、按住拖动、实时动作由各自流程复查。
RECHECKABLE=vision.NAVIGATION | {"refill_pick","refill_abort","refill_cancel","travel_cancel","travel_info","refill_open","bindings","bindings_back"}


def _navigation_clear(ctx):
    """仅判断当前未发导航能否重读。前项已领取不等于本项有待核操作，整单的领取历史始终保留。"""
    data=vars(ctx)
    if any(data.get(k) is not None for k in ("_payment","_reward_quote","cost_token","_monthly",
                                              "_reward_delivery","_reward_success","_reward_result","_again","_dungeon_entry")):
        return False
    if not ctx.claim_attempted and not data.get("_sent"):
        return True
    # 只在当前执行器能同时证明历史记录及本轮账本都没有在途操作时，恢复普通入口的重读资格。
    history,ledger=data.get("run_record"),data.get("ledger")
    return (history is not None and not history.pending and isinstance(ledger,receipts.Ledger)
            and not ledger.pending() and not data.get("_reward_opened"))


def pending_transfer(ctx):
    """仅判断能否撤销未送出的快速移动。原关卡、窗口、阶段和发送计数必须仍与本次传送一致。"""
    data=vars(ctx)
    pending=data.get("_map_pending")
    travel=data.get("_travel_read")
    return bool(pending and travel and ctx.phase in ("hero_travel","teleport","gear_map")
                and pending==(ctx.game.hwnd,ctx.game.pid,ctx.phase,travel[2],ctx.delivered)
                and _navigation_clear(ctx) and data.get("_tier_choice") is None)


_LIST_WHEELS=frozenset(("gear_catalog","material_list","bindings_scroll","lower","upper"))


def renewable(ctx):
    """给定原控制器，判断能否撤回未送出的导航，用新画面重新核实。这里不授予输入许可。"""
    state=vars(ctx)
    # 列表的滚轮可重读本格。标有原卡的购买或前往请求不能借用这条通路。
    wheel=(ctx.phase in _LIST_WHEELS
           and state.get("_gear_card") is None and state.get("_material_target") is None
           and ctx._watch is not None and ctx._watch.pending_click() is None)
    return ((ctx.phase in RECHECKABLE or wheel or pending_transfer(ctx)) and _navigation_clear(ctx)
            and not ctx.stop.is_set() and ctx._frame is not None and ctx._watch is not None
            and ctx._watch.held is not None and not ctx._watch.held.active
            and all(state.get(k) is None for k in ("_payment","cost_token","_monthly","_combat","_brewing",
                                                    "_tier_choice","_vine_turn_target","_vine_room_target")))


def _paid(ctx,page,frame,*,requested=None):
    """费用确认页必须和本次未消费的点击授权、同账号凭据和当前画面再次吻合。"""
    if ctx.phase=="coffee_start":
        # 峰值页的规则介绍含兑换字样。沿用开局列表对该固定说明行的识别，保留弹窗与按钮提示。
        from modules.coffee import barista
        page=barista.menu_page(page,frame)
    page.safe()
    # 排除说明必须先核实本帧正文、两行实价、选态和按钮。其他同名控件及额外弹窗仍会否决。
    checked=page
    if ctx.phase=="reward_claim":
        from modules.dungeon.repeat import supplies
        checked=supplies.checked_quote(ctx,page,frame)
    if _overlay(checked):
        raise vision.ResourcePrompt("报价被其他提示遮挡，未确认费用")
    token=vars(ctx).get("_payment")
    # 尚未按下的历练和营业费用先用本轮报价核对屏幕。实际按下前由输入看护同步登记。
    quoted=ctx.phase in ("reward_claim","coffee_start","vine_balance")
    if (not ctx.paid or not isinstance(token,receipts.Ticket) or not token.owner
            or ctx.ledger.owner!=token.owner or ctx.energy_session.key!=token.owner or vars(ctx).get("_sent") is not False
            or (quoted and (vars(ctx).get("_reward_quote") is not token or token in ctx.ledger.pending()))
            or (not quoted and not any(t is token for t in ctx.ledger.pending()))):
        raise RuntimeError("原费用凭据或发送状态已变，未按下")
    if ctx.phase=="coffee_claim":
        from modules.coffee import barista, coffee_targets
        # 咖啡工坊在原奖励页核实单份、实价、布局及行程。日常只认 1/1，峰值需已减到 1 份。
        original=vars(ctx).get("_coffee_original")
        if (token.name not in receipts.COFFEE or token is not vars(ctx).get("coffee_ticket")
                or not isinstance(original,barista._Listing)
                or not original.quote or original.quote[0]!=token.cost
                or (original.tag,original.selected)!=((barista.PEAK,None) if token.name=="peak" else
                                                       (barista.DAILY,token.level-1))
                or vars(ctx).get("_peak_adjust") is not None or vars(ctx).get("_coffee_prepared") is not None
                or vars(ctx).get("_coffee_delivered") is not None or vars(ctx).get("_coffee_result") is not None):
            raise RuntimeError("本局营业的领取机会或账号已变化，未提交")
        # 仅接受咖啡工坊本帧实价及实测按钮重新核准的请求。若返回另一个位置，必须撤销原动作。
        point=coffee_targets.confirm_offer(ctx,page,frame)
        locked=vars(ctx).get("_coffee_claim_point")
        if not locked or point!=(locked.x,locked.y):
            raise NavChanged("本次领取按钮已移位，撤销旧落点，重新核实原报价")
        current=vars(ctx).get("_coffee_before")
        if type(current) is not int or not token.cost<=current<=300:
            raise RuntimeError("本次奖励页的实读行程不足或未核实，未领取")
        return point
    if ctx.phase=="coffee_start":
        from modules.coffee import daily_coffee
        if (token.name not in receipts.COFFEE or token is not vars(ctx).get("coffee_ticket")
                or ctx.focus_epoch!=vars(ctx).get("_quote_epoch") or ctx.focus_pending.is_set()):
            raise RuntimeError("本次营业凭据已失效，未按开局")
        allowed=daily_coffee.check(ctx,token) if ctx.task_id=="daily_plan" else token.name==ctx.task_id
        if not allowed:
            raise RuntimeError("营业任务已变化，未按开局")
        mode=next(key for key,value in barista._TOPICS.items() if value==token.name)
        try:
            shot=barista._listing(page,frame,mode)
        except barista.ListingMoving as exc:
            raise FrameUnclear("咖啡列表有缺字，未发送开局") from exc
        if shot.quote is None:
            raise FrameUnclear("营业报价尚未复核，未按开局")
        # 保持同一关、模式、星级、单价及按钮。行程独立按本帧核足额，不和上一张列表的余额比相等。
        original=vars(ctx).get("_coffee_listing")
        if not isinstance(original,barista._Listing) or not original.agrees(shot):
            raise RuntimeError("营业模式、关卡、星数或单价改变，未按开局")
        same_level=token.level is None if mode=="peak" else shot.selected is not None and shot.selected+1==token.level
        price,current=shot.quote
        if (not same_level or price!=token.cost or type(current) is not int or not price<=current<=300):
            raise RuntimeError("营业关卡、单价不符或当前实读行程不足，未按开局")
        # 关号、星数、价格和账号已独立核实。字心漂移时只允许原点仍在本帧实测文字内。
        button=shot.button
        if not button or not button.bounds or not _covers(button,(button.x,button.y)):
            raise FrameUnclear("未取得本次营业完整按钮，撤销旧落点，重新核实本关")
        requested=requested if requested is not None else (original.button.x,original.button.y)
        if (button.text!=original.button.text or not _covers(original.button,requested)
                or not _covers(button,requested)):
            raise NavChanged("开始按钮已移出原点，撤回未登记的原关开局")
        return requested
    elif ctx.phase=="vine_balance":
        from modules.vine import vine_reward
        if (ctx.task_id not in ("vine","vine_reward") or token.name not in receipts.VINE_COSTS
                or ctx.claim_attempted or ctx.ledger.pending() or ctx.focus_epoch!=vars(ctx).get("_quote_epoch")):
            raise RuntimeError("竞秘任务、账号或报价已变，未领取")
        button=vine_reward.offer(page,frame,token.cost)
        balance=vine_reward.balance(frame)
        if balance is not None and balance!=token.before:
            raise RuntimeError("竞秘本次行程实读发生变化，未领取")
        if not button or balance is None:
            raise NavChanged("竞秘原报价尚未读清，未登记或领取")
    else:
        from modules.dungeon.repeat import supplies
        if token.name not in receipts.PAID or token.cost not in (30,60):
            raise RuntimeError("原奖励凭据不符，未按领取")
        chosen=supplies.selected_amount(frame)
        if chosen is not None and chosen!=token.cost:
            raise RuntimeError("已选份数与原报价不符，未按领取")
        # 复用单选圆点、两行价格、按钮及余额检测。此时配额已置为待核对，不能再次调用 begin。
        result=supplies.confirmed_reward(page,frame,token.before,token.cost)
        _require(result and result[0].text=="领取奖励" and result[1]==token.before)
        button=result[0]
    if requested is not None:
        if not _retained(button,requested):
            raise NavChanged("原点已离开本次报价按钮，重新定位本笔未发操作")
        return requested
    return button.x,button.y


def _peak_control(ctx,frame,*,point):
    """只认咖啡工坊从给定画面读回的本次峰值步骤。缺字撤回原动作，不在控制层推算数量或金额。"""
    from modules.coffee import coffee_targets
    state=vars(ctx)
    mark=state.get("_peak_adjust")
    ticket=state.get("coffee_ticket")
    opened=state.get("_coffee_opened")
    if (not mark or ctx.phase!="coffee_play" or ctx.task_id!="peak" or not ctx.paid
            or not isinstance(ticket,receipts.Ticket) or ticket.name!="peak" or ticket.level is not None
            or state.get("_payment") is not ticket or state.get("_sent") is not True
            or not opened or opened[0] is not ticket or opened[1] is not ctx.game
            or ticket.owner!=ctx.ledger.owner or ticket.owner!=ctx.energy_session.key
            or not any(t is ticket for t in ctx.ledger.pending()) or not coffee_targets._unclaimed(ctx)
            or state.get("_quote_epoch")!=ctx.focus_epoch or ctx.frame_epoch!=ctx.focus_epoch
            or ctx.focus_pending.is_set() or ctx._committing or ctx._watch.held.active
            or any(state.get(k) is not None for k in ("_coffee_choice","_brewing","_combat","_monthly","_return_intent"))):
        raise RuntimeError("峰值步骤与本局原票、窗口或未领取状态不符，未操作")
    try:
        button=coffee_targets.peak_button(ctx,frame,point=point)
    except (FrameUnclear,vision.TimedOverlay) as error:
        raise NavChanged("峰值成绩或份数暂未核实，未点击") from error
    if not button:
        raise NavChanged("峰值成绩或份数已经变化，未点击")
    if (not isinstance(button,vision.Label) or button.text not in PEAK_STEPS
            or not position.near(button.x,button.y,*PEAK_STEPS[button.text])
            or state.get("_peak_adjust") is not mark or state.get("coffee_ticket") is not ticket):
        raise RuntimeError("峰值步骤不是本次成绩继续或减号，未操作")
    return button


def _failed_coffee_exit(ctx,frame):
    """仅核本次已结清且未领的原局。失败页只能证明左侧退出，不能产生付款、退款或重开凭据。"""
    from modules.coffee import coffee_targets
    state=vars(ctx)
    ticket=state.get("_failed_coffee_ticket")
    if (not isinstance(ticket,receipts.Ticket) or ticket.name not in receipts.COFFEE
            or ticket.owner!=ctx.ledger.owner or ticket.owner!=ctx.energy_session.key
            or ctx.task_id not in (ticket.name,"daily_plan") or not ctx.paid
            or ticket in ctx.ledger.pending() or ticket.stamp in (getattr(state.get("run_record"),"pending",None) or ())
            or ctx.focus_epoch!=state.get("_quote_epoch") or ctx.focus_pending.is_set()
            or state.get("_failed_coffee_balance") is None or not coffee_targets._unclaimed(ctx)
            or any(state.get(k) is not None for k in ("_stranded_failure","coffee_ticket","_payment","_coffee_opened"))):
        raise RuntimeError("本次营业失败票、账号或领取状态不符，未退出")
    page=vision.recognized(frame).safe()
    if not coffee_targets._zero_failure(page,frame):
        return None
    # 游戏行程可以在失败页自行恢复。当前数值只作画面证据，不和开局或旧记录比较。
    value=coffee_targets.balance(frame)
    return coffee_targets.failed(page) if type(value) is int and 0<=value<=300 else None


def _fixed_quote(ctx,frame,*,requested=None):
    """周本和稳定剂共用同一判别顺序。原判据失败后，只把仍然读不清的数值交给重读。"""
    if ctx.phase=="case_claim":
        from modules.weekly import case_review
        state=vars(ctx)
        until=state.get("_case_claim_deadline")
        if (until is None or time.monotonic()>=until or not state.get("_case_claim_point")
                or requested is not None and requested!=state["_case_claim_point"]
                or not case_review._uncommitted(ctx,state.get("case_entry"),state.get("_payment"))):
            raise RuntimeError("周本原报价、定位时限或本次领取资格已失效，未按下")
        # 完整原票和同价但按钮移开由 claim_point 明确撤权。缺字才进入原预算内补读。
        # claim_point 内的严格报价核对包含本帧完整弹窗区，只排除已确认的专用说明。
        target=case_review.claim_point(ctx,frame)
    elif ctx.phase=="refill_confirm":
        from modules.dungeon.repeat import refill
        # 先核同层标题、单瓶正文和左右按钮，再用本帧实际精力及库存核原报价。
        # 明确自然恢复的 Requote 原样交还原业务，不能被缺字补读覆盖。
        quantity=refill.quantity(frame)
        label=quantity[1] if quantity else None
        if label and not refill.permitted(ctx,frame):
            label=None
        target=(label.x,label.y) if label else None
        if label and requested is not None:
            if not _covers(label,requested):
                raise NavChanged("稳定剂原点已离开同一实测确认按钮，未用药")
            target=requested
        if target is None and quantity:
            raise RuntimeError("补充库存或授权已变，未按确认")
    else:
        raise RuntimeError("当前步骤不使用固定费用按钮")
    _require(target is not None)
    return target


def refresh_quote(ctx,point):
    """对已核号但尚未登记且未按下的报价重新读图。只比较原票与原位置，不生成新报价或重发消费。"""
    token=vars(ctx).get("_reward_quote")
    scope=vars(ctx).get("_quote_scope")

    def withdraw_shift():
        """只把同窗平移导致的旧报价交回副本。撤票、核号和重读原价仍由原业务在原时限内负责。"""
        state=vars(ctx)
        if ctx.phase=="coffee_start":
            # 保留本次真实开局意图和原单，撤回前再核对尚未登记、未交系统。旧图不能送给新位置。
            intent=state.get("_coffee_intent")
            act=state.get("_last_click")
            deadline=state.get("_coffee_payment_deadline")
            if (intent and intent.phase==ctx.phase and intent.task==ctx.task_id and intent.delivered==ctx.delivered
                    and intent.ticket is token and token is state.get("coffee_ticket") and intent.point==point
                    and intent.listing is state.get("_coffee_listing") and intent.epoch!=ctx.focus_epoch
                    and deadline and time.monotonic()<deadline and ctx.same_read_scope(intent.game,intent.epoch)
                    and isinstance(scope,receipts._QuoteScope) and state.get("_quote_scope") is scope
                    and scope.unissued(ctx,token) and (act is intent.previous or clicks.unsent(ctx,act))):
                if ctx._frame is None or ctx.frame_epoch!=ctx.focus_epoch:
                    for fresh in retrying.samples(ctx,deadline=deadline,observe_only=True):
                        if fresh is not None and fresh is ctx._frame and ctx.frame_epoch==ctx.focus_epoch:
                            break
                if (ctx.same_window_after_shift(intent.game,intent.epoch) and scope.unissued(ctx,token)
                        and intent is state.get("_coffee_intent") and time.monotonic()<deadline):
                    raise NavChanged("原窗移动，撤回未发开局，交给原单重新核价")
            return
        if ctx.phase=="vine_balance":
            # 原票取自 vine_quote。沿用业务的未发判据，旧报价只能撤销，不能给新坐标授权。
            from modules.vine import vine_reward
            if (isinstance(token,receipts.Ticket) and token.name in receipts.VINE_COSTS
                    and isinstance(scope,receipts._QuoteScope) and state.get("_quote_scope") is scope
                    and scope.epoch==state.get("_quote_epoch") and scope.epoch!=ctx.focus_epoch
                    and ctx.game is not scope.game and not state.get("cost_token")
                    and ctx.task_id in ("vine","vine_reward") and time.monotonic()<ctx.end
                    and vine_reward._unsubmitted(ctx,token,scope.sent,scope.prior_click,scope.game,scope.epoch)):
                raise NavChanged("红藤原窗平移，交回本笔未发领取重新核号和报价")
            return
        if (ctx.phase not in ("reward_claim","refill_confirm","case_claim") or not isinstance(token,receipts.Ticket)
                or not isinstance(scope,receipts._QuoteScope) or state.get("_quote_scope") is not scope
                or scope.phase!=ctx.phase or ctx.focus_epoch==state.get("_quote_epoch")
                or not scope.unissued(ctx,token)):
            return
        if ctx.phase=="case_claim":
            # 周本可在同一票下重新核号。第二次平移比较最近未发请求，不能要求仍是首次报价的代次。
            request=state.get("_case_request")
            if (token.name=="case_run" and request and scope.case(ctx,token)
                    and request[1:]==(state.get("_quote_epoch"),ctx.phase,ctx.delivered)
                    and ctx.game is not request[0] and ctx.same_read_scope(*request[:2])
                    and state.get("_case_claim_point")==point):
                raise NavChanged("周本重读报价时原窗口移动，重新核实本次未发请求")
            return
        if scope.epoch!=state.get("_quote_epoch") or ctx.game is scope.game:
            return
        action=state.get("_last_click")
        # 过期帧重取可能发生在点击登记之前，也可能发生在按下已被撤回之后。
        if (action is not None and (action.uncertain or action.requested or action.before==ctx.delivered
                and not (clicks.unsent(ctx,action) and ctx._watch.unreserved_payment()))):
            return
        if (ctx.phase=="refill_confirm" and token.name=="refill"
                or ctx.phase=="reward_claim" and token.name in ("single","repeat")):
            from modules.dungeon.click_result import Requote
            raise Requote("重读报价期间原窗口平移，未提交本次费用",ctx._frame)

    withdraw_shift()
    if (not isinstance(token,receipts.Ticket) or token is not vars(ctx).get("_payment")
            or vars(ctx).get("_sent") is not False or ctx._committing or ctx._watch.held.active
            or token in ctx.ledger.pending() or token.owner!=ctx.energy_session.key or token.owner!=ctx.ledger.owner
            or ctx.focus_epoch!=vars(ctx).get("_quote_epoch") or ctx.focus_pending.is_set()):
        raise RuntimeError("报价已变或本次费用可能已经发出，没有重复提交")
    game,phase,epoch,sent=ctx.game,ctx.phase,ctx.focus_epoch,ctx.delivered

    def check_scope():
        """报价只能沿用初读的原窗口、原账户、同一张未登记票和同一次未发动作。"""
        withdraw_shift()
        if (ctx.game!=game or ctx.phase!=phase or ctx.delivered!=sent
                or ctx.focus_epoch!=epoch or ctx.frame_epoch!=epoch or ctx.focus_pending.is_set()
                or ctx._committing or ctx._watch.held.active or vars(ctx).get("_reward_quote") is not token
                or vars(ctx).get("_payment") is not token or vars(ctx).get("_sent") is not False
                or token.owner!=ctx.energy_session.key or token.owner!=ctx.ledger.owner):
            raise RuntimeError("报价后前台、账号或发送状态已变，不重复提交")

    def matches(frame):
        """只补读缺失的报价。已辨明的不同金额、库存或落点不能当作缺字。"""
        check_scope()
        try:
            if phase in ("case_claim","refill_confirm"):
                target=_fixed_quote(ctx,frame,requested=point)
            elif phase in ("reward_claim","coffee_start","vine_balance"):
                target=_paid(ctx,vision.recognized(frame),frame,requested=point)
            else:
                raise RuntimeError("当前环节不能再次核对该报价")
            if target!=point:
                raise NavChanged("报价按钮已移位，撤销旧落点，未按下")
        except (FrameUnclear,vision.TimedOverlay) as exc:
            ctx._watch.note_block("motion",frame,exc,click=True)
            return None
        except RuntimeError as exc:
            ctx._watch.note_block("blocked",frame,exc,click=True)
            raise
        return True

    # steady_value 已含五轮延迟，成功必须是同一票价的连续两帧。
    if not retrying.steady_value(ctx,matches):
        withdraw_shift()
        raise RuntimeError("多次未确认原报价与同一按钮，没有重复提交")
    check_scope()
    if token in ctx.ledger.pending():
        raise RuntimeError("报价已登记，未重复提交")
    receipts.check_day(ctx,token)


GUIDED={"vine_guide":"包厢教学说明","vine_tutorial":"教学线索","reward_select":"选择奖励份数"}


def _guided(ctx,page,frame):
    """核实只允许点选指定位置的动作。选项与真正扣费按钮使用独立的凭据。"""
    page.check_update()
    if ctx.phase=="reward_select":
        from modules.dungeon.repeat import supplies
        button=supplies.option(ctx,page,frame)
        _require(button)
        if supplies.checked_quote(ctx,page,frame).safe().blocking_notice():
            raise vision.ResourcePrompt("奖励选择上还有其他提示，未切换份数")
        return button
    from modules.vine.strategy import tutorial, vine_ui
    if ctx.phase=="vine_guide":
        # 发牌后教学可能连播。同位置的“确定”不能用于另一个主题，普通确认框也不能借此分支放行。
        expected=vars(ctx).get("_vine_guide_expected")
        _require(ctx.task_id=="vine" and expected and expected[0] in vine_ui.GUIDES)
        button=vine_ui.guide(page,frame)
        if (not button or vine_ui.guide_topic(page)!=expected[0]
                or not vine_ui.same_control("包厢说明",expected[1],button)):
            raise NavChanged("红藤教学发生变化，未点击")
        # 与 guide 共用本帧标题和导航核实过的价签范围，其他支付、遮挡和未知提示仍保留。
        _require(not _overlay(vine_ui.shop_content(page).without_controls(button).safe()))
        return expected[1]
    if _overlay(page):
        raise vision.ResourcePrompt("教学商品上有其他提示，未购买")
    permit=vars(ctx).get("_lesson")
    item=tutorial.prompt(page)
    if (not isinstance(permit,tutorial.Clues) or not permit.enabled or permit.pending not in tutorial.ORDER
            or item is not None and permit.pending!=item or tutorial.ORDER.index(permit.pending)<=permit.last
            or not 0<=permit.spent<=tutorial.CAP-int(vine_ui.LESSON_ITEMS[permit.pending][1])):
        raise RuntimeError("原教学商品、顺序或线索额度已经变化，未购买")
    _require(item)
    button=vine_ui.lesson_item(page,frame,item)
    _require(button)
    return button


def classify(ctx,page,frame):
    """按当前任务阶段和整页证据分类。无正向依据时抛错，不从通用确认或残留背景恢复。"""
    from modules.session.navigation import field
    from modules.recovery import supervisor as recovery
    phase=ctx.phase
    page.check_update()
    # 历史记录仍能显示旧版的重启阶段，但本版不给该阶段或游戏启动器任何操作权限。
    from modules.control import desktop
    _require(type(ctx.game) is desktop.Game and phase in recovery.STAGES and phase not in ("other","update_restart","field_tab"))
    if phase in GUIDED:
        _guided(ctx,page,frame)
        return GUIDED[phase]
    if phase in PAID:
        _paid(ctx,page,frame)
        return "消费确认"
    if phase in ("estate_claim","estate_assist","estate_dispatch","assist_close","estate_back"):
        from modules.daily_rewards import estate
        if phase in ("estate_dispatch","assist_close"):
            # received 已按原行、标题、金额及实际关闭控件检查其余遮挡，派遣还须证明免费。
            _require(estate.current_report(ctx,page,frame))
            return "协助报告" if phase=="estate_dispatch" else "关闭协助报告"
        if _overlay(page):
            raise vision.ResourcePrompt("地产操作被提示遮挡，未继续")
        if phase=="estate_back":
            _require(estate.returnable(page,frame))
        else:
            info=estate.read(page,frame,side=phase)
            _require(info and (info.assist if phase=="estate_assist" else info.ready))
        return phase
    if phase=="vine_chapter" or phase=="vine_intro" and vars(ctx).get("vine_lobby_order") is not None:
        return _vine_lobby(ctx,page,frame)
    if phase=="vine_exit":
        from modules.vine import vine_reward
        _require(vine_reward.exit_for(ctx,page,frame))
        return phase
    if phase in ("disconnect","enter","vine_leave_offer","vine_finish","vine_skip","vine_report"):
        if phase=="enter" and "_title_cursor" in vars(ctx):
            if vars(ctx).get("_title_wake") is not None:
                if not field.title_wake_allowed(ctx,page,frame):
                    # 移动前的新帧也会碰上标题动画。只撤回本次未按下的许可，原来的双帧入口负责重新判定。
                    _require(not field.title_blocked(page))
                    raise TitleChanged("移动前右侧登录菜单未齐，尚未按下")
            elif not field.target(page,phase,frame):
                _require(not field.title_blocked(page))
                raise TitleChanged("开始按钮正在渐变，尚未按下",button=True)
            return phase
        # 已知错误码和专用确认必须由旧模块精确识别，不能让任意同名的「确定」通过。
        _require(field.target(page,phase,frame))
        return phase
    if phase in ("coffee_intro","peak_intro","coffee_back","coffee_select","peak_select"):
        # 入口与最终按下共享峰值说明过滤，避免返回时又把右栏的固定说明当交易。
        from modules.coffee import barista
        page=barista.menu_page(page,frame)
    if phase in ("coffee_intro","peak_intro","vine_intro"):
        from modules.session.navigation import activities
        page.safe()
        item=activities._view(phase.split("_")[0],page,frame)
        _require(item and item.button and not page.has("重新登录","是否","取消","放弃","充值","支付","使用道具"))
        if phase=="vine_intro" and activities._entry_blocked("vine",page,frame):
            raise vision.ResourcePrompt("红藤专用说明以外还有其他提示，未操作")
        if phase in ("coffee_intro","peak_intro") and item.button.text=="确定":
            from modules.coffee import coffee_menu
            note=coffee_menu._guide(page,frame)
            _require(note and coffee_menu._guide_id(page,note) and not page.without_controls(note[1]).blocking_notice())
        return "活动说明"
    if phase=="coffee_report":
        _require(_coffee_return(ctx,frame))
        return "营业返回列表"
    if phase=="coffee_end" and page.has("结束经营","退出经营"):
        from modules.coffee import barista
        _require(barista._exit_button(page,page.has("结束经营"),frame=frame))
        return "营业结束"
    if phase=="revive":
        # 1080p 战败页的固定培养建议标题就是“提示”。仅排除已核实四个培养入口和复苏的原位标题。
        _require(revival.revive_button(page))
        # 提示是装饰标题，无须满足点击阈值，但同位置或异处多一条提示仍当作叠加信息。
        titles=[t for t in page.labels if t.text=="提示" and position.inside(t.x,t.y,(913,286,1008,332))]
        hint=titles[0] if len(titles)==1 else None
        _require(not _overlay(page.without_controls(hint)))
        return phase
    if (vars(ctx).get("task_id")=="vine" and phase in ("vine","vine_hand","vine_submit","vine_score")
            and vars(ctx).get("_payment") is None and _vine_step(page,frame,"竞秘教学")):
        # 印章专页及购买、抽取说明须先由当回合牌面、正文和实际控件交叉核验。
        return "竞秘教学"
    if _overlay(page):
        raise vision.ResourcePrompt("当前页面出现其他提示，未继续操作")
    if phase in ACTIVITY_TRAVEL:
        # 同一活动必须有左右地名、奖励预览和唯一实测按钮。缺字交还原地图，不能落到普通传送。
        _require(field.target(page,phase,frame,ctx=ctx))
        return phase
    if phase in ("vine_room_back","vine_lobby_back"):
        # 退出锁定角色时没有挑战按钮，必须核对真实条件。未结束的牌局不能作为普通列表退出。
        _require(field.target(page,phase,frame))
        return phase
    if phase.startswith("vine") or vars(ctx).get("task_id") in ("vine","vine_reward","vine_preview"):
        if kind:=_cards(page,frame,phase):
            return kind
        if phase in ("vine_select","vine_result","vine_submit","vine_score","vine_shop","vine_hand","vine_restore","vine_exit"):
            raise RuntimeError("已离开本局牌面或结算，未继续操作")
    if phase.startswith("pass_") or phase=="passbook":
        from modules.daily_rewards import passbook
        if phase=="pass_back":
            _require(passbook.returnable(page,frame))
            return "侦探行令"
        if page.only(("侦探行令",),(99,25,219,65)):
            _require(passbook.read(page,frame))
            return "侦探行令"
    if phase in ("stage_claim","stage_back"):
        from modules.daily_rewards import stages
        if phase=="stage_claim":
            bound=vars(ctx).get("_stage_reward")
            _require(bound and ctx.claim_attempted and bound[4].text=="领取"
                     and stages.reward_target(ctx,page,frame))
        else:
            _require(stages.returnable(page,frame))
        return "阶段计划"
    if phase in ("coffee_select","coffee_play","coffee_end","peak_select"):
        from modules.coffee import barista
        page.safe()
        if phase in ("coffee_play","coffee_end"):
            _require(barista._stage(page))
            return "制作步骤"
        # menu_page 返回的是校正后的页面对象，不能把对象本身当作营业列表成立的证据。
        if phase=="peak_select":
            _require(barista.peak_page(page,frame))
        else:
            _require(barista.menu_label(frame) and barista.highlighted(frame,barista.inspect_levels(frame)) is not None)
        return "营业列表"
    page.safe()
    # 已有模块的唯一操作需要通过自身的复核。失败不能拿背景里的常驻快捷键替代。
    if phase in ("daily_claim","mail_claim"):
        _require(page.daily() if phase=="daily_claim" else page.mail())
        return phase
    if phase=="book_again":
        # 再战只接受刚刚结清且还有份数的同一行，独立单场或未结清时禁止再战。
        from modules.dungeon.repeat.quota import Quota
        quota=vars(ctx).get("_again")
        _require(isinstance(quota,Quota) and quota.tier and not quota.pending and ctx.paid
                 and 0<quota.completed<quota.planned and not vars(ctx).get("_payment"))
    if phase in ("dismiss","book_exit","book_again"):
        _require(field.target(page,phase,frame))
        return phase
    if page.has("请确认是否","放弃奖励","确认退出","补充精力","领取行程","确认跳过","重新挑战"):
        raise RuntimeError("出现未授权的确认或领取弹窗")
    if phase in ("bindings","bindings_scroll","bindings_back"):
        # 键鼠页入口只接受图像设置首页，不使用通用菜单作为这次点击的证据。
        _require(field.target(page,phase,frame))
        return phase
    if phase in ("menu","todo"):
        world=page.world()
        if phase=="menu" and not world:
            # 咖啡室内“抓取”常受灯光干扰，入口与按下共用同一个右侧快捷键读法。
            from modules.session.navigation import affairs
            world=affairs._counter_shortcuts(page,frame).world()
        _require(world)
        return "城市"
    if phase in ("coffee_walk","coffee_open","vine_walk","vine_open"):
        from modules.session.navigation import affairs
        anchor=vars(ctx).get("_activity_anchor")
        if (not anchor or anchor[0]!=phase or not isinstance(anchor[1],affairs.ActivityTarget)
                or anchor[1].action!=phase or ctx.game!=vars(ctx).get("_guard_game")
                or anchor[2]!=ctx.focus_epoch or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set()):
            raise CounterChanged("原活动或窗口已变化，未按键")
        # 这四个动作只发 W 或 F。固定框中心与浮字实读中心不能比较成鼠标落点。
        # 每帧由原活动的区域判据重认目标，走近时排除交互，按 F 则必须同时看见对应键帽和唯一名称。
        current=field.target(page,phase,frame)
        if not isinstance(current,affairs.ActivityTarget) or current.action!=phase or not current.near(anchor[1]):
            raise CounterChanged("活动入口已变化，重新核实同一地点")
        return phase
    if phase in ("hero_walk","hero_open"):
        # 探索状态本身不足以授权移动。必须核实本关标题、动作目的和唯一交互。
        if not field.target(page,phase,frame):
            raise NavChanged("英雄沙漏名称或提示有变化，未按键")
        return phase
    if phase=="seek":
        # 城市探索画面不代表可以任意移动。战后只接受独立的白色标记或可验证的 F 交互。
        from modules.dungeon.repeat import beacon
        _require(page.world() and not page.conversation_prompt()
                 and not page.has("开启历练","击败所有敌人","挑战失败","放弃奖励","挑战中","暂停","取消","消耗","历练成功"))
        if beacon.prompt(frame,page):
            return "奖励交互"
        _require(not page.has("领取奖励") and beacon.locate(frame))
        return "奖励标记"
    if phase=="agenda":
        _require(page.main_menu())
        return "主菜单"
    if phase=="agenda_back":
        # 返回键只能关闭历练顶层，不能用其他页面的菜单作为兜底。
        from modules.management.energy import energy
        _require(energy.agenda_title(page)=="历练" and field.target(page,phase,frame))
        return phase
    if phase=="training":
        # 展开待办的过渡帧可能已经切到历练，点击该页签仍然落在同一位置。
        from modules.management.energy import energy
        title=energy.agenda_title(page)
        _require(title=="历练" or title=="城中漫游" and energy.training_tab(frame,page)
                 or not title and page.only(("待办事项",),(65,20,245,65)) and energy.roam_tabs(frame)
                 or title in ("作战范式","希尔伯特旅馆","假想实验") and field.target(page,"training",frame))
        return "待办"
    # 一阶的「进入历练」也会命中通用入口；点左栏时只按原关卡的选阶证据分类，防止和右侧入场混用。
    if phase in field.ACTIONS and phase not in ("battle","hero_fight","gear_fight") and not vars(ctx).get("_tier_choice"):
        if field.target(page,phase,frame):
            return phase
    # 为每个仍可能发生选阶或传送的入口限定页面。不能拿探索快捷键或主菜单当作这一操作的确认。
    if phase=="material_back":
        from modules.dungeon.repeat import supplies
        # 未开通的副本仅放行一次 Esc。与已打开的领奖、消费和原场重进互斥。
        _require((ctx.task_id=="field" and not vars(ctx).get("paid")
                  or ctx.task_id in ("hero","books","gear","sequence","repeat","single","daily_plan","hero_preview","book_preview"))
                 and not any(vars(ctx).get(k) for k in ("_payment","cost_token","_reward_opened","_replay_stage"))
                 and supplies.guidance_map(page,vars(ctx).get("_guidance_name"),frame))
        return "材料地图返回"
    if phase in ("gear_map","gear_back"):
        # 地图轮查也可退出只有「前往、追踪」的未开通详情。该页只允许返回键。
        from modules.dungeon import gear
        state=gear.current_map(page,frame)
        _require(state and (phase=="gear_back" or state.ready))
        return "行装返回" if phase=="gear_back" else "行装地图"
    if phase=="material_enter" and vars(ctx).get("_case_leave") is not None:
        from modules.weekly import case_review
        _require(not page.blocking_notice() and case_review.settled_exit_page(ctx,frame))
        return "周本结清返回"
    if phase in ("book_enter","hero_enter","gear_enter","material_enter"):
        _require(page.only(("进入历练",),(1490,956,1810,1025)) and
                 any("阶" in t.text and position.inside(t.x,t.y,(1430,96,1695,155)) for t in page.labels))
        return "历练选阶"
    if phase in ("teleport","hero_travel"):
        _require(page.only(("快速移动",),(1455,915,1790,1035)) and _map_info(page))
        return "历练地图"
    if phase in ("hero_fight","gear_fight"):
        raise RuntimeError("本帧未确认限时战斗，已停止操作")
    # 允许已校验的传送、切页及反向导航，仍须有具体页面，不能只靠任务名。
    if page.main_menu():
        return "主菜单"
    if page.world():
        return "探索"
    if page.obtained():
        return "免费回执"
    if page.mail():
        return "邮件"
    if page.graphics():
        return "图像"
    if page.only(("待办事项",),(65,20,245,65)) and page.only(("城中漫游","作战范式","历练"),(65,66,245,125)):
        return "待办"
    if (page.only(("城中动向",),(80,32,220,102)) and page.has("地产")
            and (page.has("内幕交换") or page.heading("内幕交换"))):
        return "城中动向"
    from modules.combat import combat
    from modules.dungeon import gear, material_cards
    if (combat.battle_header(page) and page.has("简化模式","经典模式")
            and (page.has("操作模式","战斗模式","辅助化解","进攻辅助")
                 or page.heading(*combat.ROWS,region=combat.LEFT))):
        return "战斗设置"
    if phase=="party":
        # 搭档页底部实测是“快速编队”和“已启用”，需与原有四列职业框判定同时成立。
        from modules.combat import lineup
        if lineup.inspect(frame):
            return "搭档"
    if page.has("进入历练") and (page.has("敌方情报","奖励预览") or page.heading("奖励预览",region=(1380,275,1720,847))) and page.has("阶"):
        return "历练选阶"
    if page.only(("快速移动",),(1455,915,1790,1035)) and _map_info(page):
        return "历练地图"
    if (page.has("前往") and page.has(*gear.NAMES,*material_cards.DESTINATIONS)
            and (page.has("行装整顿","潜质探索","日常筹备","历练")
                 or page.heading("行装整顿","潜质探索","日常筹备","手法积累","重案回顾","历练",region=(65,55,466,840)))):
        return "副本列表"
    if page.has("地图") and page.has("地区探索","地图标记","图例","快捷传送","追踪") and page.has("缩放","返回","地图详情"):
        return "地图"
    if (phase in RECHECKABLE or phase in _LIST_WHEELS) and renewable(ctx):
        vision.clear_navigation(page)
        raise FrameUnclear("普通导航目标暂未读清，未按下")
    raise RuntimeError("当前界面未识别，未继续输入")


def _map_info(page):
    """实测地图右侧预览只作页名佐证，传送仍须原名、目标位置和快速移动按钮。"""
    return (page.has("奖励预览","可获得奖励","历练地点","消耗精力")
            or page.heading("奖励预览","可获得奖励",region=(1310,670,1830,970)))


def account_move(ctx):
    """只在输入前判断 ctx 是否仍在核号导航。仅用于撤销还未按下的意图，不能作为输入许可。"""
    state=vars(ctx)
    marker=state.get("_account_move")
    return bool(marker and state.get("_account_pages") is True and marker[0] is ctx._frame
                and marker[1]==ctx.phase and ctx.phase in ("menu","agenda","training","roam","daily_back","agenda_back","pass_back")
                and ctx.task_id in ("daily_plan","energy_read","preflight") and not ctx.claim_attempted
                and not state.get("_sent") and all(state.get(key) is None for key in
                    ("_payment","cost_token","_monthly","_brewing","_combat")))


# 只用于撤销临按。是否能重定位仍由公共未发证明及各自原票、原意图决定。
LOCAL_TARGETS=frozenset(("practice_unpaid","vine_select","vine_tutorial","monthly_claim","monthly_close",
                         "mail_claim","stage_claim","dismiss","pass_notice_close","estate_claim","estate_assist",
                         "estate_dispatch","assist_close")) | clicks.ESTATE_CHOICES | ACTIVITY_TRAVEL


def table_intent(ctx):
    """只辨认由牌局持有、不能沿用通用旧坐标的动作。返回真只收回权限，绝不代表已发或可补发。"""
    state=vars(ctx)
    return state.get("task_id")=="vine" and any(state.get(name) is not None for name in (
        "_vine_submit","_vine_store","_hand_step","_vine_panel_target","_vine_speed_target",
        "_vine_turn_target","_vine_guide_expected"))


def local_relocation(ctx):
    """只允许退回本次明确未发的业务意图。凭据、页面和新落点必须由原步骤重新核实。"""
    if ctx.phase not in LOCAL_TARGETS:
        return False
    if clicks.daily_relocation(ctx):
        return True
    state=vars(ctx)
    act=state.get("_last_click")
    if not clicks.unsent(ctx,act) or state.get("_payment") is not None or state.get("cost_token") is not None:
        return False
    if ctx.phase=="practice_unpaid":
        return bool(not ctx.paid and ctx.task_id in ("hero","books","gear","sequence") and act.restricted)
    if ctx.phase in ACTIVITY_TRAVEL:
        # 这里仅能退还未发送的导航。地图落点、当前地名和实际后继仍由原活动确认。
        return bool(act.point is not None and state.get("_menu_mark") is None and _navigation_clear(ctx)
                    and not getattr(ctx.run_record,"pending",None) and not (state.get("ledger") and ctx.ledger.pending()))
    if ctx.task_id=="vine":
        return bool(ctx.phase=="vine_select" and state.get("_vine_room_target")
                    or ctx.phase=="vine_tutorial" and state.get("_lesson") and act.restricted)
    return False


def reobserve(kind,*,ctx):
    """原动作或看护代次实际变化，按业务类型交回重读。耗时本身不构成变化。"""
    if kind=="教学翻页":
        raise LessonChanged("教学页凭据已失效，重新识别本页，未点击")
    if ctx is not None and local_relocation(ctx):
        raise NavChanged("本次原控件已失效，撤销未发请求，交原步骤重读")
    if (ctx is not None and ctx.phase in LOCAL_TARGETS and ctx._committing
            and (ctx.phase!="vine_select" or vars(ctx).get("_vine_room_target") is not None)):
        # 托管已经应答，尚不能使用未发判据。先退出准备阶段，再由看护核实能否交回业务。
        raise FrameUnclear("本次临按对象变化，撤销按下许可")
    # 仅在首次启动的未按下阶段丢弃过期标题。重连、消费和已发点击都不能借此取得第二次许可。
    if kind in ("enter","进城连点") and ctx is not None and entering(ctx):
        raise TitleChanged("开始页原帧已失效，尚未按下")
    if (ctx is not None and ctx.phase in ("book_enter","hero_enter","gear_enter","material_enter")
            and vars(ctx).get("_dungeon_entry") is not None and not vars(ctx).get("_tier_choice")
            and not ctx._committing and not ctx.focus_pending.is_set()
            and not any(vars(ctx).get(k) for k in ("_payment","cost_token","_reward_quote"))):
        # 选阶后的入场请求可能遇到页面变化。只撤回许可，原关、原阶、未送达
        # 和剩余额度由 panels._enter 和业务入口再次确认，禁止借此补点任何费用或已发出的进本。
        raise NavChanged("入场凭据已失效，原步骤重新核实同一关卡、档位与进入按钮")
    if kind=="行令免费领取":
        raise FrameUnclear("行令一键收取凭据已失效，尚未发送")
    if kind=="周本备战" and ctx is not None and ctx.phase=="case_party":
        raise FrameUnclear("原开战许可已失效，尚未按下")
    if kind in ("轮切设置","轮切设置返回","搭档返回"):
        raise NavChanged("配队页本次操作凭据已失效，重读当前设置或原队伍")
    if kind=="峰值结算调整":
        raise NavChanged("峰值步骤已失效，重新核实当前层和份数")
    if kind in ("消费确认","稳定剂") and ctx is not None and ctx.phase in PAID:
        # 只能交回未登记的本次报价，或尚未冻结机会的本局单份领取。登记后只能等原票结果。
        if ctx._watch.unreserved_payment():
            raise NavChanged("原报价或领取按钮已失效，撤回未发请求，重新核实原票")
    if ctx is not None and vars(ctx).get("_return_intent"):
        from modules.recovery import menu_recovery
        if menu_recovery.returning(ctx):
            raise NavChanged("本次退出还未按下，重新核对原结算")
    if ctx is not None and account_move(ctx):
        raise NavChanged("核号导航画面已失效，未按下")
    if kind in ("逐层返回","行令切页","行录道具回执","确认本手","核实原店","营业暂歇","营业续做","五杯后退出",
                "每日营业确认","咖啡暂停","退出工坊","营业失败退出","营业返回列表","暂停页操作"):
        raise NavChanged("返回或切页凭据已失效，重新核实当前页")
    if kind=="红藤大厅挑战" or isinstance(kind,str) and kind.startswith("竞秘角色"):
        raise NavChanged("红藤大厅凭据已变化，未按下")
    if kind in ("红藤回合导航","包厢教学说明","红藤倍速","红藤查阅"):
        raise NavChanged("回合或教学按钮已失效，未点击")
    if kind in ("跳过剧情","确认跳过剧情"):
        raise NavChanged("剧情按钮已变化，等下一帧")
    if kind=="实战":
        raise CombatChanged("本帧战斗依据已变化")
    if kind=="计时制作":
        raise BrewMoving("计时制作画面已失效，重新观察本步")
    if kind in ("咖啡选料","咖啡下一步"):
        raise OrderChanged("订单画面已失效，未选料或提交")
    if kind in ("coffee_walk","coffee_open","vine_walk","vine_open"):
        raise CounterChanged("活动画面变化，未按键")
    if kind in ("旅馆导航","双冠教学","局部导航","行装返回","材料地图返回","手牌选择","材料沙漏前进","hero_walk","hero_open","开启沙漏"):
        raise NavChanged("入口画面已失效，重新定位同一按钮")
    if kind in ("奖励标记","奖励交互","寻找视角","俯仰回正","周本原地转镜","周本光环","周本退步","周本交互"):
        raise SeekChanged("本次寻路方向已失效")
    if ctx is not None and renewable(ctx):
        # 松键托管尚未真正按下。先由托管撤销登记，退出锁后才可补帧，绝不延长旧凭据。
        raise FrameUnclear("菜单凭据已失效，尚未发送")
    raise RuntimeError("当前动作已失效，未发送")


def needs_review_frame(ctx,kind):
    """这些静态控件需要同一窗口的独立临按图，耗时不影响结果。"""
    # 活动地点定位与免费菜单共用静态观察上限。真正发送前仍核实新帧的同名地点与按钮。
    if (ctx.phase in ACTIVITY_TRAVEL and kind==ctx.phase and
            all(vars(ctx).get(k) is None for k in
                ("_payment","_reward_quote","cost_token","_monthly","_combat","_brewing","_dungeon_entry"))):
        return True
    if ctx.phase=="menu_return" and kind=="逐层返回":
        return True
    # 这些静态页按前均重取当前帧，核原页、层级或对应控件。探索开菜单、实战、领用及进本不借用。
    if ((ctx.phase in clicks.ESTATE_NAVIGATION or ctx.phase in (
                      "agenda","training","roam","settings","bindings","bindings_back","daily_back","mail_back",
                      "agenda_back","hub_back","estate_back","stage_back","pass_back","postal",
                      "coffee_info","coffee_info_read","coffee_info_back","affairs_back","coffee_back",
                      "vine_room_back","vine_lobby_back","gear_back","material_back","party_back"))
            and not any(vars(ctx).get(key) is not None for key in
                        ("_payment","_reward_quote","cost_token","_monthly","_combat","_brewing","_dungeon_entry"))):
        return True
    if (ctx.phase=="battle" and kind in ("轮切设置返回","轮切设置")
            and vars(ctx).get("_precision_read") is not None and ctx._precision_read is ctx._frame
            and vars(ctx).get("_combat") is None and vars(ctx).get("_payment") is None):
        return True
    # 主菜单的文字入口也要经过活动图标和临按新帧两层复核。以本次同阶段的菜单标记为准。
    mark=vars(ctx).get("_menu_mark")
    if (mark and mark[0] is ctx._frame and mark[1]==ctx.phase and ctx.phase in vision.NAVIGATION
            and kind==ctx.phase):
        return True
    # 大厅只查原角色与目标角色或对应挑战入口。不包括开局、牌桌回合、商店或结算。
    if (ctx.phase in ("vine_chapter","vine_intro") and vars(ctx).get("vine_lobby_order")
            and vars(ctx).get("task_id") in ("vine","vine_preview") and not ctx.claim_attempted
            and vars(ctx).get("_payment") is None and vars(ctx).get("cost_token") is None
            and (kind=="红藤大厅挑战" or isinstance(kind,str) and kind.startswith("竞秘角色"))):
        return True
    if (ctx.phase in ("pass_chronicle","pass_book") and kind=="行令切页"
            or vars(ctx).get("_local_nav") is not None and kind=="局部导航"):
        return True
    if ctx.phase.startswith("hotel_") and kind=="旅馆导航":
        action=vars(ctx).get("hotel_action")
        # 静态页统一按操作类型判定，新增的免费重塑等不再依赖这里另列动作名前缀。
        if action and action.phase==ctx.phase and action.static_panel:
            return True
    return False



def _entry_capture(ctx,kind):
    """核对临按画面仍属于本次进本或战败退出请求。"""
    state=vars(ctx)
    mark=state.get("_entry_review")
    if not mark:
        return None
    proof,request,action,point,game,epoch,sent,order,offer,fresh,began=mark
    if kind=="战败退出":
        from modules.recovery import menu_recovery
        # 控件已在独立新图上验证。按下锁里只比较原动作和同一场的内存状态，不查盘、不再识图。
        valid=(request is state.get("_defeat_exit") and request[1:3]==(epoch,sent)
               and request[3]==menu_recovery._scope(ctx) and request[4] is state.get("_round_owner")
               and request[5] is proof.control and proof.target==point and menu_recovery.returning(ctx)
               and order is state.get("_return_intent") and not state.get("_reward_opened")
               and (not ctx.claim_attempted or state.get("_dungeon_defeat") and state["_dungeon_defeat"][0] is request[4]))
    else:
        valid=(request is state.get("_dungeon_entry") and point==state.get("_dungeon_entry_point")
               and order is state.get("_case_request") and (order is None or point==state.get("_case_entry_point")))
    if (valid and proof is ctx._watch.proof and proof.kind==kind and proof.frame is request[0] is ctx._frame
            and proof.phase==ctx.phase and action is not None and action is ctx._watch.pending_click() and action.point==point
            and not action.attempted and ctx.game is game and epoch==ctx.frame_epoch==ctx.focus_epoch and not ctx.focus_pending.is_set()
            and ctx.delivered==sent and offer is state.get("case_entry")
            and not any(state.get(k) is not None for k in ("_payment","cost_token","_reward_quote","_tier_choice"))
            and fresh is ctx._watch.review_frame and fresh is not proof.frame and ctx.last_frame<=began<=time.monotonic()):
        return began
    raise NavChanged("临按的关卡、窗口或请求已变化，撤销本次进出操作")


def _pass_capture(ctx):
    """行令临按图只可用于本次未发的同一张免费票。"""
    state=vars(ctx)
    item=state.get("_pass_review")
    if item is None:
        return None
    proof,mark,action,game,fresh,began=item
    if (proof is ctx._watch.proof and proof.frame is ctx._frame and proof.phase==ctx.phase
            and mark and mark is state.get("_pass_claim") and ctx.claim_attempted
            and mark[1]==ctx.phase and mark[3]==ctx.delivered and mark[5]==ctx.frame_epoch==ctx.focus_epoch
            and ctx.game is game and mark[6].ticket is mark[4] and mark[6].same_run(ctx)
            and any(ticket is mark[4] for ticket in ctx.ledger.pending())
            and action is not None and action is ctx._watch.pending_click() and not action.attempted
            and action.point==mark[2]==proof.target and action.restricted
            and (not action.retries or clicks.missed_retry(ctx,action))
            and fresh is ctx._watch.review_frame and fresh is not proof.frame and not fresh.flags.writeable
            and ctx.last_frame<=began<=time.monotonic()):
        return began
    raise FrameUnclear("行令免费领取的原票或临按画面已失效，未发送")


def _fresh(ctx,kind):
    """同一次观察可用到目标、窗口、动作或看护状态发生变化。"""
    if not ctx.last_frame or ctx.last_frame<ctx._watch.idle_valid_after:
        reobserve(kind,ctx=ctx)
    if kind in ("历练选阶","战败退出"):
        _entry_capture(ctx,kind)
    elif kind=="行令免费领取":
        _pass_capture(ctx)
    elif kind=="核实原店" and ctx.phase=="vine_shop":
        checked=vars(ctx).get("_vine_leave_review")
        if checked:
            mark,fresh,acquired,game,epoch,sent=checked
            if (not mark or mark is not vars(ctx).get("_vine_leave") or fresh is not ctx._watch.review_frame
                    or fresh is ctx._frame or fresh.flags.writeable or ctx.game is not game
                    or ctx.focus_epoch!=ctx.frame_epoch or ctx.focus_epoch!=epoch or ctx.focus_pending.is_set()
                    or ctx.delivered!=sent or not ctx.last_frame<=acquired<=time.monotonic()):
                raise NavChanged("离店临按帧或原回合意图已失效，未点击")


def _navigation_panel(frame,phase):
    """按当前页已确认的操作与上层提示复核，不把行装卡边框当作弹窗。"""
    if phase in ("gear_list","hero_list","supplies"):
        from modules.management.energy import energy
        energy.check_agenda_panel(frame)
    else:
        vision.require_frame(frame)


def _gift_page(ctx,frame,page,point):
    """只核本次已送达的原票和未发送的关闭。后台同名控件由原业务逐项认领，不能豁免其他弹窗。"""
    from modules.daily_rewards import chores,passbook
    scope=vars(ctx).get("_daily_gift")
    close=getattr(scope,"gift_close",None)
    action=ctx._watch.pending_click()
    if (not scope or not chores._gift_source(ctx,scope)
            or close is not None and not (clicks.missed_retry(ctx,action) and action.retry_of is close)):
        raise RuntimeError("发奖层与本次已发的原领取不符，未关闭")
    if vars(ctx).get("_pass_receipt"):
        page=passbook.receipt_page(ctx,frame,page)
    else:
        page=chores.gift_title(frame,page,ctx=ctx,scope=scope)
    if page.safe().blocking_notice() or page.has("删除","放弃","是否","确定","进入历练","选择奖励",
                                                 "重新挑战","扣除","花费","付费","￥","¥"):
        raise vision.ResourcePrompt("奖励提示上还有其他选择，未关闭")
    _require(chores._complete_gift(page) and page.obtained())
    expected=chores._target(chores._View(frame,page),"dismiss")
    if not _on_label(frame,expected,point,chores.GIFT_BOXES[1]):
        raise NavChanged("已获得提示的原点已移出关闭文字，未点击")
    return page


def _same_mail_claim(ctx,point,current,fresh):
    """原邮箱和新帧分别核过批量入口与亮态，不能把另一版入口、删除或单封按钮当作原领取点。"""
    from modules.daily_rewards import chores, routine
    source=vars(ctx).get("_mail_read")
    if not source or point is None or not ctx.claim_attempted:
        raise RuntimeError("缺少邮件原领取记录，未按下")
    original,old=chores._state(source[0],"mail",source[1])
    identity,selected=chores._state(fresh,"mail",current)
    _require(old and selected)
    if (identity!=original
            or chores._mail_identity(source[1],old)!=chores._mail_identity(current,selected)):
        if clicks.missed_retry(ctx,ctx._watch.pending_click()):
            raise NavChanged("原批量按钮或收件箱已变，撤销补点")
        raise RuntimeError("邮件批量操作或原落点已变，未按下")
    if any(_covers(t,point) and t.text in ("删除已读","删除") for p in (source[1],current) for t in p.labels):
        raise NavChanged("批量领取原点与删除按钮重叠，未点击")
    if not _on_label(source[0],old,point,(321,958,436,1014) if source[1].local_mail() else routine.FOOTER):
        raise NavChanged("原点不在原邮箱的实测批量领取文字内，未按下")
    if current.local_mail():
        _require(selected.text=="领取全部")
    elif old.text not in routine.BULK:
        raise RuntimeError("不是原批量领取操作，未按下")
    # 两次 _state 已核实唯一附件按钮、亮态和删除冲突。落点必须仍在本帧领取原文内。
    if not _on_label(fresh,selected,point,(321,958,436,1014) if current.local_mail() else routine.FOOTER):
        raise NavChanged("原点已离开邮件批量按钮，未按下")
    _require(chores.enabled(fresh,selected))


def _store_point(mark):
    """原货位由四格布局、实测图标、价签和商品共同定位。不能借相邻同价按钮。"""
    from modules.vine.strategy import market
    source,button,store,_,_=mark
    from modules.vine.strategy import holdings
    if isinstance(store,holdings.Action):
        _require(button.text==store.kind and button.text in ("查看知情者","收起知情者","出售知情者"))
        point=button.x,button.y
        if not holdings.verify(source,store,point):
            raise NavChanged("当前持有栏已变化，未操作知情者")
        return point
    shelf,item,price,_=store
    if item is None:
        _require(button.text=="更换" and price is not None)
    else:
        _require(button.text=="购买" and price is None and item in shelf.stock)
    point=button.x,button.y
    if not market.same_store(source,store,point=point):
        raise NavChanged("当前货架的原格、价格或按钮已变，未按下")
    return point


def _coffee_return(ctx,frame):
    """两层看护均按本次已核账票种检查到账布局，不接受另一营业模式的同名退出。"""
    from modules.coffee import coffee_series,daily_coffee
    ticket=vars(ctx).get("_coffee_delivered")
    if (not isinstance(ticket,receipts.Ticket) or ticket.name not in receipts.COFFEE
            or not ctx.paid or ticket.owner!=ctx.ledger.owner or ticket.owner!=ctx.energy_session.key
            or not (ctx.task_id==ticket.name or daily_coffee.active(ctx))
            or vars(ctx).get("coffee_ticket") is not None or vars(ctx).get("_payment") is not None
            or not receipts.coffee_settled(ctx,ticket)):
        raise RuntimeError("本笔营业退出缺少同号到账凭据")
    return coffee_series.collected(frame,peak=ticket.name=="peak")


def _case_ready(ctx,frame):
    """原周本判据拥有最终许可。失败只在同帧区分漏读和明确换人，不用其他名单重建。"""
    from modules.weekly import case_review
    ready,seen=case_review.ready_evidence(ctx,frame)
    if ready:
        return
    if ctx.phase=="case_party":
        mark=vars(ctx).get("_case_party")
        if (not mark or seen and (len(seen)!=4
                or any(name and name!=expected for name,expected in zip(seen,mark[1])))):
            raise RuntimeError("周本备战与原四人队伍或授权不符，未开始战斗")

    raise FrameUnclear("周本备战画面尚未读全，未按下")


@dataclass(frozen=True,eq=False,kw_only=True)
class _CaseRingProof(Proof):
    """保存原图已核准的唯一环心和宽度，分段转镜不反复分析原图。"""
    marker:tuple


@dataclass(frozen=True,eq=False,kw_only=True)
class _PracticeProof(Proof):
    """无奖励声明只为这一笔确认保留入场时限，不借用任务总时限。"""
    request:object
    click:object


_DAILY_ACTIONS=frozenset(("pass_notice_close","estate_claim","estate_assist","estate_dispatch","assist_close")) | clicks.ESTATE_CHOICES


@dataclass(frozen=True,eq=False,kw_only=True)
class _DailyProof(Proof):
    """只绑定本次未发的行录确认或地产目标。按前复核图可平移，原身份、票和请求点不能换。"""
    scope:object
    click:object
    origin:object
    rows:object
    notice:object
    choice:object=None

    def bound(self,ctx):
        state=vars(ctx)
        action=self.click
        if (not action or action is not ctx._watch.pending_click() or action.point!=self.target
                or action.game is not ctx.game or action.attempted or action.requested or self.frame is not ctx._frame
                or ctx.phase!=self.phase or not self.scope.same_run(ctx) or ctx.stop.is_set()
                or state.get("_monthly") is not None or state.get("_reward_quote") is not None):
            return False
        if self.phase in clicks.ESTATE_CHOICES:
            # 同一动作首发和补点共用原票。锁内只核对象和状态，核图在锁外完成。
            if (self.choice is None or self.choice is not state.get("_estate_choice")
                    or self.choice.scope is not self.scope or self.choice.phase!=self.phase
                    or self.choice.frame is not self.frame or self.choice.button is not self.control
                    or self.scope.claim_changed or self.scope.issued is not action.retry_of
                    or action.retries and not clicks.missed_retry(ctx,action)):
                return False
            pending=ctx.ledger.pending()
            ticket=self.scope.ticket
            if self.phase in clicks.ESTATE_NAVIGATION:
                return not action.restricted and ticket is None and not pending and not self.scope.record.pending
            return bool(action.restricted and ctx.claim_attempted and ticket and ticket.name=="estate_dispatch"
                        and len(pending)==1 and pending[0] is ticket and self.scope.record.pending=={ticket.stamp})
        if self.phase=="pass_notice_close":
            from modules.daily_rewards import passbook
            return (self.notice is state.get("_pass_notice") and self.scope is state.get("_pass_scope")
                    and self.notice[4]==self.target and (not action.retries or clicks.missed_retry(ctx,action))
                    and passbook.notice_current(ctx))
        if self.phase in ("estate_dispatch","assist_close"):
            if (not self.origin or self.origin is not state.get("_assist_origin") or not self.origin.same_run(ctx)
                    or self.rows is not state.get("_assist_rows") or not self.rows):
                return False
        pending=ctx.ledger.pending() if ctx.ledger is not None else ()
        if self.phase=="assist_close":
            return not pending and action.retries in (0,1)
        retry=clicks.missed_retry(ctx,action)
        if not ctx.claim_attempted or not action.restricted or (action.retries and not retry):
            return False
        if self.phase=="estate_claim":
            # 本轮原笔的送达标记只有对应的补点可以沿用，上次启动历史不代表当前冷却。
            return not pending and getattr(ctx.stop,"_maid49_income_issued",False)==retry
        return (self.phase in ("estate_assist","estate_dispatch") and len(pending)==1
                and pending[0] is self.scope.ticket and self.scope.ticket.name==self.phase)


def _vacancy_proof(ctx,frame):
    """只接收地产模块本帧冻结的目标，普通选择不借报告的派遣权限。"""
    from modules.daily_rewards.estate_vacancy import Choice
    from modules.daily_rewards.click_result import ClaimScope
    choice=vars(ctx).get("_estate_choice")
    click=ctx._watch.pending_click()
    if (ctx.task_id not in ("estate","sequence","daily_plan") or ctx.phase not in clicks.ESTATE_CHOICES
            or not isinstance(choice,Choice) or not isinstance(choice.scope,ClaimScope)
            or ctx.ledger is None or ctx.run_record is None or not click or click.point is None):
        raise RuntimeError("空位协助缺少本次原任务、目标或操作记录，未点击")
    vision.require_frame(frame)
    button=choice.button
    if (not isinstance(button,vision.Label) or (button.x,button.y)!=click.point
            or not _retained(button,click.point) or choice.frame is not frame):
        raise NavChanged("空位协助目标已移动，重新核实原项目")
    proof=_DailyProof(ctx.phase,frame,ctx.phase,click.point,button,scope=choice.scope,click=click,
                      origin=None,rows=None,notice=None,choice=choice)
    if not proof.bound(ctx):
        raise RuntimeError("空位协助的原窗口、账号或本次操作已变化，未点击")
    _fresh(ctx,proof.kind)
    return proof


def _notice_at(frame,point):
    """右侧黑钮的原点偏离文字中心，须按本帧完整布局平移右钮，再排除金钮和其他文字。"""
    from modules.daily_rewards import locate,passbook
    page=vision.sections(frame,passbook.PASS_AREAS)
    target=passbook.notice_point(frame,page)
    if not target or point is None:
        return False
    # 右钮横向范围来自 passbook.ITEM_OK 上方的实测记录。纵向只用实测文字及同帧黑底内沿。
    dx,dy=target[0]-passbook.ITEM_OK[0],target[1]-passbook.ITEM_OK[1]
    ok=locate.one(page,frame,("确认",),(1090,955,1166,999))
    if (not ok or not ok.bounds or not 980+dx<=point[0]<1276+dx
            or any(locate.covers(t,point) and not ok.same_detection(t) for t in page.labels)):
        return False
    if _covers(ok,point):
        return True
    # notice_point 已在本帧逐项核过确认原文和文字两侧黑底。不要把悬停指针的颜色当作按钮状态。
    y=point[1]
    return ok.bounds[1]<=y<ok.bounds[3] or 966+dy<=y<987+dy


def _estate_at(ctx,frame,point):
    """按当前页重新实测对应按钮。报告必须保留原奖励行，免费派遣必须仍无金额或货币图标。"""
    from modules.daily_rewards import estate,locate
    page=vision.recognized(frame)
    phase=ctx.phase
    if phase in ("estate_dispatch","assist_close"):
        item=estate.received(page,frame)
        _require(item)
        if (item.rows!=vars(ctx).get("_assist_rows") or not estate._matches_input(ctx,item)
                or phase=="estate_dispatch" and not item.free):
            if clicks.missed_retry(ctx,ctx._watch.pending_click()) and item.rows==vars(ctx).get("_assist_rows"):
                raise NavChanged("原报告不再有免费协助入口，撤销本次补点")
            raise RuntimeError("协助报告奖励行或免费派遣状态已变化，未点击")
    else:
        if clicks.missed_retry(ctx,ctx._watch.pending_click()):
            # 原点击回执可能在移入按钮后才到。此时只撤销补点，不改变原票。
            if page.has("协助报告","一键协助","已获得"):
                raise NavChanged("原领取已有回执，撤销补点")
            item=estate.read(page,frame,side=phase)
            if not item or not estate._matches_input(ctx,item):
                raise NavChanged("地产原领取状态已经变化，撤销补点")
        else:
            item=estate._observe(ctx,side=phase)(page,frame)
        _require(item)
        if not (item.ready if phase=="estate_claim" else item.assist):
            raise RuntimeError("原地产目标已经不可领取，未再次操作")
    actual=estate._point(item,phase)
    if not actual or point is None:
        return False
    if phase=="estate_assist":
        # _assist 已核同帧红点、提示、蓝色圆钮和附加金额。只使用其直径 58 的实测内圈。
        return (point[0]-actual[0])**2+(point[1]-actual[1])**2<=29**2
    if phase=="estate_claim":
        button=item.claim_label if not frame.flags.writeable else estate.income_label(page,frame)
        return bool(button and _covers(button,actual) and _covers(button,point))
    name,area={
               "estate_dispatch":("一键协助",(1160,968,1275,1011)),
               "assist_close":("关闭",(661,968,751,1011))}[phase]
    button=locate.one(page,frame,(name,),area)
    # 报告行和免费状态已核实。分区与整页字心可不同，但两点都必须落在唯一实测按钮内。
    return bool(button and _covers(button,actual) and _covers(button,point))


def _daily_proof(ctx,frame,kind,target):
    """只复核原票、原协助报告或同轮普通收益发送记录，不另开一笔。"""
    from modules.daily_rewards.click_result import ClaimScope
    state=vars(ctx)
    click=ctx._watch.pending_click()
    if not click or click.point is None:
        raise RuntimeError("日常控件没有对应的本次点击请求")
    if ctx.phase=="pass_notice_close":
        scope=state.get("_pass_scope")
        if click.point!=ctx._pass_notice[4] or not scope:
            raise NavChanged("本次行录回执已移开，未点确认")
    else:
        token=None
        if ctx.phase in ("estate_assist","estate_dispatch"):
            pending=ctx.ledger.pending() if ctx.ledger is not None else ()
            if len(pending)!=1 or pending[0].name!=ctx.phase:
                raise RuntimeError("地产协助操作缺少唯一原票，未点击")
            token=pending[0]
        scope=ClaimScope(ctx,token)
    if target!=click.point and not (_notice_at(frame,click.point) if ctx.phase=="pass_notice_close"
                                    else _estate_at(ctx,frame,click.point)):
        raise NavChanged("日常原点已移出实测目标，未点击")
    proof=_DailyProof(ctx.phase,frame,kind,click.point,scope=scope,click=click,
                      origin=state.get("_assist_origin"),rows=state.get("_assist_rows"),notice=state.get("_pass_notice"))
    if not proof.bound(ctx):
        raise RuntimeError("日常原任务、账号、回执或本次点击已经变化，未操作")
    return proof


@dataclass(frozen=True,eq=False,kw_only=True)
class _PrecisionExit(Proof):
    """原开关回读只授权同一控制器的一次 Esc，不能用于菜单、滚轮或选项点击。"""
    controller:object
    binding:tuple
    plan:object
    limit:float

    def bound(self,ctx):
        """仅核对本次意图与送达数。exit_bound 不取图、不读盘，不延续失效代次。"""
        from modules.combat import precision
        state=vars(ctx)
        return bool(ctx is self.controller and ctx.phase==self.phase=="battle" and ctx.writable
                    and self.plan is state.get("battle") and self.binding is state.get("_precision_exit")
                    and self.binding[0] is self.frame and self.frame is ctx._frame
                    and self.limit==state.get("_precision_exit_deadline") and time.monotonic()<min(self.limit,ctx.end)
                    and ctx._watch.ctx is ctx and not ctx._watch.held.active and not ctx.stop.is_set()
                    and self.target is None and self.control is None
                    and all(state.get(k) is None for k in ("_local_nav","_menu_mark","_settings_row",
                            "_payment","_monthly","cost_token","_reward_quote","_combat","_precision_scroll",
                            "_precision_target","_brewing"))
                    and precision.exit_bound(ctx,self.frame))


def _precision_exit(ctx,frame):
    from modules.combat import combat,precision
    mark=vars(ctx).get("_precision_exit")
    limit=vars(ctx).get("_precision_exit_deadline")
    if not isinstance(limit,(int,float)) or not time.monotonic()<limit:
        raise NavChanged("缺少本次配队退出的有效截止时间，未按 Esc")
    if not combat.precise(ctx) or not precision.exit_bound(ctx,frame):
        raise NavChanged("配队设置未核实同一任务和两项关闭状态，未按 Esc")
    proof=_PrecisionExit(ctx.phase,frame,"轮切设置返回",controller=ctx,binding=mark,plan=ctx.battle,
                         limit=limit)
    if not proof.bound(ctx):
        raise NavChanged("配队返回凭据已变化，未按 Esc")
    return proof


@dataclass(frozen=True,eq=False,kw_only=True)
class _CrownProof(Proof):
    """只绑定本次教学原点与终点。按下后不再读图，仅允许本次托管左键沿原列移动。"""
    end:tuple
    game:object
    epoch:int
    sent:int


def _room_number_area(room,number):
    """由本帧实测行中心还原罗马数字内区。半开边界取自 vine_ui._row，避开锁和相邻难度。"""
    if not 1<=number<=room.available:
        return None
    x,y=room.row_point(number)
    return x-25,y-21,x+26,y+22


def _room_number_covers(room,number,point):
    box=_room_number_area(room,number)
    return bool(point and box and box[0]<=point[0]<box[2] and box[1]<=point[1]<box[3])


def _vine_step(page,frame,kind):
    """教学、说明和进入难度页各有自己的标志，不能凭“竞秘入口”向开始或继续借点击许可。"""
    from modules.vine.strategy import vine_ui
    if kind=="竞秘教学":
        # 与业务共用当回合专用判据。只在核清实际印章按钮或完整教学句后排除该项。
        return vine_ui.teaching_step(page,frame)
    if page.safe().blocking_notice():
        return None
    if kind=="竞秘入口":
        if vine_ui.room_title(page):
            label=vine_ui.instruction(page)
            return ("关卡说明",label) if label else None
        label=vine_ui.opponent(vine_ui.lobby_page(page,frame),frame)
        return ("进入难度页",label) if label else None
    return None


def _confirm_crowns(ctx,proof,point,moving,pixels):
    """原图和临按图须同为五回合的蓝金顺序。按下后只检查已核准的垂直路径，不重放拖动。"""
    from modules.control import desktop
    from modules.vine.strategy import vine_ui
    if (ctx.game is not proof.game or proof.epoch!=ctx.frame_epoch or ctx.focus_epoch!=proof.epoch
            or ctx.focus_pending.is_set() or vars(ctx).get("_payment") is not None):
        raise NavChanged("教学顺序的窗口或原凭据已变化")
    if ctx._watch.held.active:
        _require(moving and ctx.delivered==proof.sent+1 and not ctx._committing
                 and set(ctx._watch.held.keys)=={desktop.wc.VK_LBUTTON}
                 and point[0]==proof.target[0]==proof.end[0] and proof.target[1]<=point[1]<=proof.end[1])
        return
    _require(point==proof.target and ctx.delivered==proof.sent)
    fresh=pixels()
    step=_vine_step(vision.recognized(fresh),fresh,"竞秘教学")
    order,points=vine_ui.crowns(fresh,legacy=not hasattr(ctx,"reorder_crowns_at"))
    if not step or step[0]!="教学·调整顺序" or order!="蓝金" or points!=(proof.target,proof.end):
        raise NavChanged("双冠教学或起止位置已变化，未拖动")
    _fresh(ctx,proof.kind)


# 只读入口、切页或查看搭档可申请单次补点。入场、购买、确认及改变存档的动作始终独立核账。
HOTEL_NAV_RETRY=True
_HOTEL_LINEUP=frozenset({'join_lead_back'} | {f'join_lead_{kind}_{slot}'
                         for kind in ('drop','add','focus') for slot in (1,2,3,4)})
_HOTEL_REVERSIBLE=frozenset(("city_item","city_tab","city_card","browse_open","theme","tier","wish_open","partners"))

def hotel_preview(name):
    """只重选尚未选中的增益与遗物，确认或领取不属于预选。"""
    return (isinstance(name,str) and name.startswith(("pick_","bless_","relic_"))
            and not name.startswith("relic_accept_"))


def hotel_reversible(name):
    """普通导航和仅查看商品详情可补点。购买、消费和登记绝不走这里。"""
    if name in _HOTEL_LINEUP:
        # 入住前的可逆换位仍由当次头像、槽位和实测加减号判原样，登记不属于此类。
        return True
    if name in _HOTEL_REVERSIBLE:
        return True
    fields=name.split('_',3) if isinstance(name,str) else ()
    return bool(len(fields)==4 and fields[0]=='goods' and fields[1].isdecimal()
                and fields[2].isdecimal() and fields[3])



@dataclass(frozen=True,eq=False,kw_only=True)
class _HotelProof(Proof):
    """旅馆一次动作的输入凭据。journal 只比对内存对象与原序号，不能读盘或重建原动作。"""
    action:object
    mode:str
    binding:tuple
    owner:object
    game:object
    epoch:int
    delivered:int
    journal:object
    serial:int
    pending:object
    receipt:object
    click:object
    retry_id:tuple|None

    def click_bound(self,ctx):
        """公共点击资格只给原登记的同一个可逆导航，不能把待确认的购买改作普通点击。"""
        from modules.control import desktop
        retry=vars(ctx).get("hotel_retrying")
        action=self.action
        if action.code!=desktop.wc.VK_LBUTTON or self.target is None:
            return self.click is None and retry is None and self.retry_id is None
        click=self.click
        if (click is None or click is not ctx._watch.pending_click() or click.requested
                or click.point!=self.target or click.before!=self.delivered or click.uncertain or click.sent_at):
            return False
        if self.retry_id is None:
            return (retry is None and click.retries==0 and not ctx.hotel_sent
                    and self.pending==action.name and self.receipt is None)
        receipt=self.receipt
        return bool(HOTEL_NAV_RETRY and retry is action and action is ctx.hotel_action
                    and action.kind=="旅馆导航" and (hotel_reversible(action.name) or hotel_preview(action.name))
                    and not ctx.hotel_sent and not click.restricted and click.retries==1
                    and self.pending==action.name and receipt is self.journal.pending_send
                    and isinstance(receipt,dict) and receipt.get("step")==action.name
                    and type(receipt.get("n")) is int and receipt.get("state")=="发出"
                    and self.retry_id is vars(ctx).get("hotel_click_id")
                    and self.retry_id==(action.name,receipt["n"],self.delivered)
                    and not self.journal.deferred() and not self.journal.interposed)

    def bound(self,ctx):
        """供临按与托管握手后共用。仅核对内存状态，不调用识别器或个人数据存储。"""
        state=vars(ctx)
        journal=self.journal
        action=self.action
        return (ctx.task_id=="hotel" and ctx.writable and self.frame is ctx._frame
                and self.action is ctx.hotel_action and self.phase==ctx.phase==action.phase
                and self.epoch==ctx.hotel_action_epoch and self.binding is state.get("hotel_bound")
                and self.mode==state.get("hotel_mode")==state.get("hotel_permit") and state.get("hotel_used") is True
                and not state.get("_menu_denied") and not state.get("_menu_preserved")
                and action.kind==self.kind and action.point==self.target
                and ctx.game is self.game and ctx.game==state.get("_guard_game")
                and state.get("_menu_window")==(ctx.game.pid,ctx.game.hwnd)
                and self.owner and self.owner==state.get("_menu_owner")==state.get("cycle_owner")
                and self.epoch==ctx.frame_epoch==ctx.focus_epoch and not ctx.focus_pending.is_set()
                and self.delivered==ctx.delivered and journal is state.get("journal") and not journal.broken
                and self.serial==journal.seq and self.pending==journal.pending and self.receipt is journal.pending_send
                and self.click_bound(ctx)
                and not ctx.paid and not ctx.claim_attempted and not state.get("_sent")
                and not state.get("auto_monthly") and not state.get("story_allowed")
                and all(state.get(k) is None for k in ("_payment","cost_token","_monthly","_reward_quote",
                        "_combat","_brewing","_peak_adjust","coffee_ticket","_reward_delivery")))


def _hotel_proof(ctx,frame):
    """只从本轮核号后显式启动的旅馆子控制器取证，不替普通控制器增发任何权限。"""
    from modules.control import desktop
    from modules.hotel.hotel_actions import Action, validate
    from modules.hotel.hotel_camera import HotelController
    state=vars(ctx)
    action=getattr(ctx,"hotel_action",None)
    journal=state.get("journal")
    if (ctx.task_id!="hotel" or type(ctx) is not HotelController or type(ctx.game) is not desktop.Game
            or not isinstance(action,Action) or ctx.phase!=action.phase or journal is None
            or action.kind not in ("旅馆导航","实战") or not state.get("_opening_menu")):
        raise RuntimeError("旅馆专用控制器、核号或动作凭据不符，未操作")
    click=ctx._watch.pending_click() if action.point is not None and action.code==desktop.wc.VK_LBUTTON else None
    proof=_HotelProof(ctx.phase,frame,action.kind,action.point,action=action,owner=state.get("_menu_owner"),
                      mode=ctx.hotel_mode,binding=ctx.hotel_bound,
                      game=ctx.game,epoch=ctx.focus_epoch,delivered=ctx.delivered,journal=journal,
                      serial=journal.seq,pending=journal.pending,receipt=journal.pending_send,click=click,
                      retry_id=state.get("hotel_click_id") if state.get("hotel_retrying") is not None else None)
    # bound 已包含原点、送达序号及公共补点凭据，实读前后分别确认一次。
    if not proof.bound(ctx):
        raise RuntimeError("旅馆原动作、账号或窗口已变化，未操作")
    if validate(ctx,frame) is not action or not proof.bound(ctx):
        raise RuntimeError("旅馆原动作、账号或窗口已变化，未操作")
    _fresh(ctx,action.kind)
    return proof


def _hotel_confirm(ctx,proof,point,moving,pixels):
    """普通切页在按下前核新帧。相对转向和悬停不能转换为点击或战斗按键。"""
    from modules.hotel.hotel_actions import validate
    if not isinstance(proof,_HotelProof) or point!=proof.target or not proof.bound(ctx):
        raise RuntimeError("原旅馆目标或本次画面已变化，未继续")
    action=proof.action
    if proof.kind=="实战":
        # 该帧已由 Encounter 选招，validate 只认这一帧的绑定。没有落点，不取第二张图。
        if (moving or point is not None or proof.frame.flags.writeable or proof.frame is not ctx.hotel_last_frame
                or ctx.focus_epoch!=ctx.hotel_epoch):
            raise CombatChanged("旅馆战斗帧或原窗已变化，撤销本次按键")
        return
    elif proof.phase.startswith("hotel_course_"):
        from modules.control import desktop
        from modules.hotel.hotel_motion import Route
        # 这是同一已发前进中的水平修正。校验对象、方向键、原准备行、前台代次及本次独立新帧。
        token=getattr(ctx,"hotel_course",None)
        if not token or not moving or point is not None or action.code!=-1:
            raise SeekChanged("缺少本段巡路校正依据")
        route,prior,requested,epoch,began,delta,segments=token
        held=set(ctx._watch.held.keys)
        if (type(route) is not Route or route.ctx is not ctx or route.epoch!=ctx.focus_epoch
                or action is not requested or action.name!=f"course_{route.index}"
                or not ctx.hotel_sent or not ctx.journal.active or ctx.journal.pending!=prior.name
                or prior.name!=f"walk_{route.index}_{route.door.name}" or prior.code!=desktop.KEYS["forward"]
                or ctx.journal.pending_send or not ctx.hotel_window_ok() or ctx.focus_epoch!=epoch
                or time.monotonic()>=route.deadline
                or desktop.KEYS["forward"] not in held or held-{desktop.KEYS["forward"],desktop.KEYS["dodge"]}
                or not ctx._watch.held.active or ctx._watch.held.channel_failed
                or ctx._watch.release_error is not None or ctx.camera_segments!=segments
                or type(delta) is not int or not 0<abs(delta)<=120):
            raise SeekChanged("原房走向或微调窗口已变化")
    elif proof.phase=="hotel_door_view":
        # 原地找门仍然必须松键，不能把大角度搜索当作连续前进中的小角度修正。
        if (not moving or point is not None or action.code!=-1 or ctx._watch.held.active
                or not ctx.hotel_turn_at or ctx.focus_epoch!=ctx.hotel_turn_epoch
                or not ctx.journal.active or ctx.journal.pending):
            raise SeekChanged("旅馆转镜的房间、方向或窗口已变化")
    else:
        if action.code==-1 and not moving and not proof.phase.startswith(("hotel_view_","hotel_shelf_")):
            raise NavChanged("旅馆悬停只允许移动指针")
        if not ctx.hotel_window_ok():
            raise RuntimeError("旅馆原窗口不符，未操作")
    # 可逆静态导航已经在原图定位过实测目标。移动时不再取一张中间图，
    # 移到以后仍以新图重新验证本次动作。战斗、悬停、滚轮、提交和领取均不进此分支。
    if (moving and proof.kind=="旅馆导航" and point is not None and proof.click is not None
            and action.static_panel and hotel_reversible(action.name)):
        _fresh(ctx,proof.kind)
        return

    fresh=pixels()
    if fresh is proof.frame:
        raise NavChanged("旅馆临按依据已撤销，未发出原动作")
    if validate(ctx,fresh) is not action or not proof.bound(ctx):
        raise NavChanged("旅馆临按依据已撤销，未发出原动作")
    _fresh(ctx,proof.kind)


def prove(ctx):
    """验证当前帧。高频输入只走已建立的目标跟踪，其他画面复用同一帧的最近一次完整识别。"""
    # 已移除的更新确认与开发页签一并拒绝，不能拿旧阶段名申请新动作。
    _require(ctx.phase not in ("update_restart","field_tab"))
    frame=ctx._frame
    _require(isinstance(frame,np.ndarray) and frame.shape==(1080,1920,3))
    target=control=None
    # 已准备好的消费收据只能进入对应的确认分支。不得在尚未发送时改用导航或计时动作。
    if vars(ctx).get("_payment") is not None and not vars(ctx).get("_sent"):
        _require(ctx.phase in PAID and vars(ctx).get("_combat") is None and vars(ctx).get("_brewing") is None)
    if ctx.phase in clicks.ESTATE_CHOICES or vars(ctx).get("_estate_choice") is not None:
        return _vacancy_proof(ctx,frame)
    if ctx.phase.startswith("hotel_"):
        return _hotel_proof(ctx,frame)
    if ctx.phase=="battle" and vars(ctx).get("_precision_exit") is not None:
        return _precision_exit(ctx,frame)
    if vars(ctx).get("_peak_adjust") is not None:
        # 专用标记存在时禁止落入普通制作、材料选择、桌面按键或费用确认。
        request=ctx._watch.pending_click()
        _require(request and request.point is not None)
        control=_peak_control(ctx,frame,point=request.point)
        target=request.point
        kind="峰值结算调整"
    elif ctx.phase=="enter" and vars(ctx).get("_city_series"):
        from modules.session.launcher import city_entry
        if not city_entry.entry_active(ctx):
            raise TitleChanged("本次进城点击已经失效")
        target=city_entry.entry_point(ctx)
        _require(target is not None)
        kind="进城连点"
    elif ctx.phase=="book_exit" and vars(ctx).get("_defeat_exit") is not None:
        from modules.recovery import menu_recovery
        control=menu_recovery.defeat_control(ctx)
        if not control or control.text!="退出历练" or not control.bounds:
            raise NavChanged("战败退出的原控件已失效，未操作")
        target=(control.x,control.y)
        kind="战败退出"
    elif ctx.phase=="menu_return":
        from modules.recovery import menu_recovery
        if not menu_recovery.verify_escape(ctx,frame,fresh=False):
            raise NavChanged("返回前页面已变化，重新取证")
        if ctx._menu_escape[4]=="旅馆详情":
            from modules.hotel.hotel_checkout import back_button
            target=back_button(frame)
            if not target:
                raise NavChanged("旅馆返回图标未定位，不使用原点")
        kind="逐层返回"
    elif ctx.phase in ("pass_chronicle","pass_book"):
        from modules.daily_rewards import passbook
        mark=vars(ctx).get("_pass_turn")
        if not mark or mark[0] is not frame or mark[1]!=ctx.phase or mark[2]!=ctx.focus_epoch:
            raise NavChanged("行令切页的原帧已变化，未按下")
        target=passbook.tab_point(ctx.phase,frame)
        _require(target is not None)
        kind="行令切页"
    elif ctx.phase=="pass_notice_close":
        from modules.daily_rewards import passbook
        if not passbook.notice_current(ctx):
            raise NavChanged("行录道具画面已变化，未按下")
        target=passbook.notice_point(frame)
        if target is None:
            raise NavChanged("当前行录回执未核实，未点确认")
        kind="行录道具回执"
    elif ctx.phase in ("pass_experience","pass_items"):
        from modules.daily_rewards import passbook
        mark=vars(ctx).get("_pass_claim")
        _require(mark and ctx.claim_attempted and passbook.same_claim(ctx,frame,mark[2]))
        target=mark[2]
        kind="行令免费领取"
    elif vars(ctx).get("_combat") is not None:
        # 角色切换或受击动画也会发生在本帧第一次验证前。和发送前的同类漏帧统一取消动作。
        from modules.combat import duel
        from modules.control import desktop
        binding=ctx._combat
        source,reader=binding
        if source is not frame or ctx.phase not in COMBAT or not isinstance(reader,duel.Reader):
            raise CombatChanged("战斗来源已变化，原指令作废")
        intent=reader.intent
        if not intent or intent[0] is not frame:
            raise CombatChanged("战斗指令不属于本次判定帧，未发出")
        action=intent[1]
        if action in ("strike","charge_strike","parry","lock"):
            code={"strike":desktop.wc.VK_LBUTTON,"charge_strike":desktop.wc.VK_LBUTTON,
                  "parry":desktop.wc.VK_RBUTTON,"lock":desktop.wc.VK_MBUTTON}[action]
        elif action in ("slot1","slot2","slot3","slot4","skill","charge_skill","ultimate","dodge","interact","forward"):
            code=desktop.KEYS["skill" if action=="charge_skill" else action]
        else:
            raise RuntimeError("本次战斗动作没有对应的受控按键")
        # 数据来自这一次 Reader.see，同一只读图只出一招。换人和蓄力目标仍核对原计划。
        sight,target_slot,origin,self_cost=intent[2:]
        if frame.flags.writeable or reader.accepted is not frame or not isinstance(sight,duel.Sight):
            raise CombatChanged("战斗判定已失效，按新图重新选招")
        if action.startswith("slot") and (not sight.slot or sight.slot!=origin or sight.slot==target_slot
                                           or action!="slot"+str(target_slot)):
            raise CombatChanged("换人源槽或目标不属于本拍")
        if action=="interact" and sight.cue!="interact":
            raise CombatChanged("本拍未见战斗红圈")
        if action in ("skill","ultimate","charge_strike","charge_skill"):
            if not sight.slot or target_slot not in (None,sight.slot):
                raise CombatChanged("本拍技能与原角色不符")
            if (action in ("skill","charge_skill") and not sight.skill or action=="ultimate" and not sight.ultimate):
                raise CombatChanged("本拍技能未就绪")
            if action.startswith("charge_") and target_slot!=sight.slot:
                raise CombatChanged("本拍蓄力角色不符")
            if action=="charge_skill" and (not sight.full or self_cost!=(sight.slot==reader.healer_slot)
                    or self_cost and (sight.life is None or sight.life<.58 or sight.injecting
                                      or sight.injectors is None or sight.injectors<.98 or reader.hold_hint is None)):
                raise CombatChanged("本拍资源或蓄力条件不足")
        proof=CombatProof(ctx.phase,frame,"实战",binding=binding,intent=intent,game=ctx.game,
                          epoch=ctx.frame_epoch,sent=ctx.delivered,code=code,
                          until=ctx.end)
        if not proof.bound(ctx,time.monotonic()):
            raise CombatChanged("战斗目标、窗口或动作已变化，未发出")
        return proof
    elif ctx.phase=="combat_tool":
        # 独立工具不借用指定副本的计时证明。只有双帧确认目标后才会产生一次战斗授权。
        from modules.combat import combat_tool
        combat_tool.verify(ctx,frame)
        kind="实战"
    elif ctx.phase=="story_skip":
        # 只认本轮剧情识别器的当前帧，不借用教学、支付或其他导航目标。
        from modules.management.tools import story_skip
        target=story_skip.target(ctx,frame)
        if target is None:
            raise NavChanged("跳过按钮刚变化，重新识别")
        kind="跳过剧情" if story_skip.is_icon(target) else "确认跳过剧情"
    elif ctx.phase in ("monthly_claim","monthly_close"):
        # 月卡有自己的帧、窗口和落点，不能借前一页留下的局部导航或教学许可。
        from modules.daily_rewards import monthly
        target=monthly.target(ctx,frame)
        _require(target is not None)
        kind="当日月卡领取" if ctx.phase=="monthly_claim" else "月卡回执关闭"
    elif vars(ctx).get("_vine_panel_target") is not None:
        from modules.vine.strategy import level_panel
        control=level_panel.target(ctx,frame)
        if not control or not _covers(control,(control.x,control.y)):
            raise NavChanged("本手牌型查阅目标已变化，未点击")
        target=control.x,control.y
        kind="红藤查阅"
    elif vars(ctx).get("_vine_speed_target") is not None:
        from modules.vine.strategy import vine_speed
        control=vine_speed.prove_speed(ctx,frame)
        if not control or control.text!="倍速" or not _covers(control,(control.x,control.y)):
            raise NavChanged("本回合实际倍速或按钮已改变，未点击")
        target=control.x,control.y
        kind="红藤倍速"
    elif vars(ctx).get("_vine_turn_target") is not None:
        # 绑定新一对画面的末帧与真实文字位置。消费、发牌和进入包厢不能产生这份凭据。
        source,expected,control=ctx._vine_turn_target
        _require(source is frame)
        _vine_turn(ctx,frame,expected,control)
        kind="红藤回合导航"
    elif vars(ctx).get("_vine_room_target") is not None:
        # 目标包括实际角色、难度和文字。最后一帧即使仍显示同位置的开始按钮也不能改打其他牌组。
        from modules.vine.strategy import vine_ui
        chapter,control,selection=ctx._vine_room_target
        room_page=vision.recognized(frame)
        if room_page.blocking_notice():
            raise vision.ResourcePrompt("竞秘包厢还有其他提示，未操作")
        room=vine_ui.room(room_page,frame)
        _require(ctx.phase=="vine_select" and room and (not chapter or room.chapter==chapter))
        wanted=vine_ui.wanted_room(selection,room)
        _require(wanted and wanted<=room.available)
        if control.text.startswith("难度"):
            _require(not room.progress and control.text=="难度"+vine_ui.DIFFICULTIES[wanted-1])
            if room.selected==wanted or not _room_number_covers(room,wanted,(control.x,control.y)):
                raise NavChanged("难度已经选中或原点已移出目标行，未切换")
        else:
            if room.selected!=wanted or room.start.text!=control.text:
                raise RuntimeError("原角色、难度或竞秘开始类型不符，未开局")
            if not vine_ui.same_control("开始竞秘",control,room.start):
                raise NavChanged("原竞秘按钮已离开请求点，未按下")
        kind="竞秘包厢"
    elif ctx.phase=="travel_cancel":
        from modules.management.energy import travel_clock
        _require(ctx.task_id=="travel_read" and not ctx.paid)
        cancel=travel_clock.cancel_point(frame)
        _require(cancel is not None)
        control=vision.Label("取消",*cancel)
        kind="取消行程补充"
    elif ctx.phase=="travel_info":
        from modules.management.energy import travel_clock
        icon=travel_clock.icon_point(ctx,frame)
        _require(icon is not None)
        control=vision.Label("空闲行程",*icon)
        kind="行程信息"
    elif ctx.phase=="coffee_select":
        # 只在已读清的关卡之间换行，禁止命中右侧开始营业。开局另走独立费用凭据。
        from modules.coffee import barista,coffee_menu
        row=vars(ctx).get("_coffee_row")
        _require(row and not vars(ctx).get("_payment"))
        levels,selected,wanted=row
        _require(0<=wanted<len(levels) and selected!=wanted and barista.highlighted(frame,levels)==selected)
        request=ctx._watch.pending_click()
        _require(request and barista.menu_label(frame) and barista.inspect_levels(frame)==levels)
        if not coffee_menu.row_covers(frame,wanted,request.point):
            raise NavChanged("营业关卡原点已移出实测目标行，未选关")
        control=vision.Label("营业关卡",*request.point)
        kind="营业列表"
    elif vars(ctx).get("_hand_step") is not None:
        # 原手决策与本次待选牌共用一份状态。临按独立核对完整牌桌，不能用某一图块代替。
        source,cards,chosen,index=ctx._hand_step
        original=vars(ctx).get("_vine_hand_proof")
        _require(original and original[0] is ctx._hand_step)
        _require(ctx.phase=="vine_submit" and ctx.task_id=="vine" and source is frame
                 and 5<=len(cards)<=12 and 1<=index<=len(cards) and index not in chosen
                 and len(chosen)<5 and not vars(ctx).get("_payment"))
        card=cards[index-1]
        target=card["x"],card["y"]
        _require(position.inside(*target,(250,734,1670,995)) and card.get("press") is True
                 and sum(bool(c.get("press")) for c in cards)==1)
        kind="手牌选择"
    elif vars(ctx).get("_vine_submit") is not None or vars(ctx).get("_vine_store") is not None:
        # 仅同一局内已核实的操作能取得本帧左键资格。商店与出牌绝不能使用同位轮廓的通用路径。
        submit=vars(ctx).get("_vine_submit")
        shop=vars(ctx).get("_vine_store")
        _require(ctx.task_id=="vine" and not vars(ctx).get("_payment") and bool(submit)!=bool(shop))
        if submit:
            _require(ctx.phase=="vine_submit" and submit[4].text in ("出牌","弃牌"))
            source,button,sent,epoch=submit[0],submit[4],submit[5],submit[6]
            kind="确认本手"
        else:
            _require(ctx.phase=="vine_shop" and shop[1].text in ("购买","更换","查看知情者","收起知情者","出售知情者"))
            source,button,_,epoch,sent=shop
            from modules.vine.strategy import vine_ui
            try:
                _store_point(shop)
            except vine_ui.Moving as error:
                raise NavChanged("原店仍在变化，未移动鼠标") from error
            kind="核实原店"
        if source is not frame or epoch!=ctx.focus_epoch or sent!=ctx.delivered:
            raise NavChanged("本局页面有变化，未按下")
        target=(button.x,button.y)
    elif ctx.phase in ("teleport","hero_travel","gear_map") and (travel:=vars(ctx).get("_travel_read")) and travel[0] is frame:
        # 只复用本帧、当前关卡的实际入口。采用按钮坐标约束，导航不占用消费发送标志。
        from modules.dungeon.repeat import supplies
        button=supplies.teleport(travel[1],stage=travel[2])
        _require(button)
        target=(button.x,button.y)
        kind="快速移动"
    elif vars(ctx).get("_local_nav") is not None:
        from modules.session.navigation import panels
        source,phase,target=ctx._local_nav
        if source is not frame or phase!=ctx.phase or phase not in panels.PANELS:
            raise NavChanged("导航窗口已变，重新读当前入口")
        _navigation_panel(frame,phase)
        direct=_local_destination(frame,phase,target)
        if not direct:
            raise NavChanged("导航请求已离开当前实际目标，未移动鼠标")
        if target is not None:
            control=direct
        kind="局部导航"
    elif ctx.phase=="lesson_card":
        # 教学页只允许下一张或已明确标出的关闭控件。右侧失效时不能退回上一张或触发退出副本。
        card=vision.lesson_card(frame)
        _require(card and card[1] and not vars(ctx).get("_payment"))
        target=card[1]
        kind="教学翻页"
    elif ctx.phase=="battle" and vars(ctx).get("_precision_read") is frame:
        # 开关位置与当前文字已由 precision 在本帧读出。滚轮另须在新帧核实标题和实测模式。
        kind="轮切设置"
    elif ctx.phase=="party_back":
        # 只承接 lineup._party_return 本轮实读的启用页，不能以无绑定的四个职业框代替。
        ticket=vars(ctx).get("_party_expected")
        if not ticket or vars(ctx).get("_party_read") is not frame:
            raise retrying.FrameChanged("搭档返回缺少本轮原队凭据，未按 Esc")
        ticket[0].check(ctx,frame)
        kind="搭档返回"
    elif ctx.phase in ("pause_settings","pause_resume","pause_return"):
        # 只允许继续或从退出确认框退回本局。自动纠错没有退出战斗的动作。
        from modules.combat import duel
        cached=vars(ctx).get("_pause_read")
        page=cached[1] if cached and cached[0] is frame else vision.recognized(frame).safe()
        if ctx.phase=="pause_settings":
            _require(page.has("暂停中") and not page.has("取消","确认","是否"))
            control=page.only(("设置",),(1580,955,1720,1020))
        else:
            phase,control=duel.resume_target(page)
            _require(phase==ctx.phase)
        _require(control)
        kind="暂停页操作"
    elif ctx.phase=="pause_practice":
        # 已识别的普通单场可暂停，不能借助暂停许可直接退出或确认结算。
        from modules.combat import duel
        _require(duel.practice_ready(ctx,frame))
        kind="暂停单场"
    elif ctx.phase=="case_practice_leave":
        from modules.weekly import case_review
        _require(case_review.practice_exit_ready(ctx,frame))
        kind="周本试战离场询问"
    elif ctx.phase=="book_walk" and vars(ctx).get("_book_step"):
        # 仅本次同名沙漏或刚传送的四米路标可签发前进许可，不回退到通用探索页。
        _book_motion(ctx,frame,frame)
        kind="材料沙漏前进"
    elif ctx.phase in ("material_walk","gear_gate") and vision.exploration(frame):
        # 移动方向由本次落点决定。只在探索栏仍可见时允许短步，重新读整页既慢又受场景亮度影响。
        vision.require_frame(frame)
        kind="靠近沙漏"
    elif ctx.phase=="case_exit":
        from modules.weekly import case_review
        target=case_review.exit_point(ctx,frame)
        _require(target is not None and target==vars(ctx).get("_case_exit_point"))
        kind="周本掉落"
    elif ctx.phase=="case_claim":
        # 单份周本和普通双份同为 60，必须用自己的整行与空白第二行证据。
        click=ctx._watch.pending_click()
        target=_fixed_quote(ctx,frame,requested=click.point if click else None)
        kind="消费确认"
    elif ctx.phase=="case_open":
        from modules.weekly import case_review
        _require(ctx.task_id=="case_run" and ctx.paid and not ctx.claim_attempted
                 and not vars(ctx).get("_reward_opened") and not vars(ctx).get("_payment"))
        if not case_review.completed(frame) or not case_review.prompt(frame):
            raise SeekChanged("周本完成标记或领取提示暂时缺失，未按 F")
        kind="周本交互"
    elif ctx.phase=="case_seek":
        from modules.weekly import case_review
        if vars(ctx).get("_case_back") is frame:
            # 已经贴近才允许后退重新取景，退步与前进不共用动作凭据。
            if not case_review.close_view(ctx,frame):
                raise SeekChanged("近景已变化，重新定位")
            kind="周本退步"
        elif vars(ctx).get("_case_camera") is frame:
            # 镜头请求和行走使用不同凭据。转镜只能用于已完成、未领取的本场。
            # 转镜前一刻出现交互或光环属于定位进展，交还给寻路模块，不再按旧方向转动。
            _require(ctx.task_id=="case_run" and ctx.paid and not ctx.claim_attempted and not vars(ctx).get("_payment"))
            if not case_review.can_scan(ctx,frame) or case_review.light(frame):
                raise SeekChanged("周本视角变化，重新查找")
            kind="周本原地转镜"
        else:
            _require(ctx.task_id=="case_run" and ctx.paid and not ctx.claim_attempted and not vars(ctx).get("_payment"))
            if (not case_review._on_field(ctx,frame) or case_review.prompt(frame)
                    or not (ring:=case_review.light(frame))):
                raise SeekChanged("周本目标或交互已变化，重新定位")
            kind="周本光环"
    elif ctx.phase in ("case_party","case_party_back"):
        # 周本出战队伍独立于城市队伍，只允许一次开始，绝不点击左边的快速编队。
        _case_ready(ctx,frame)
        if ctx.phase=="case_party":
            target=vars(ctx).get("_case_party_point")
            _require(target is not None)
        kind="周本备战"
    elif ctx.phase=="gate_key":
        # 沙漏已由目标副本模块定位，按 F 只要求原位的开启历练，不再检查单个 F 的颜色。
        from modules.dungeon import gear
        if not gear.opening_text(frame):
            raise NavChanged("沙漏提示正在变化，未按 F")
        kind="开启沙漏"
    elif ctx.phase=="refill_confirm":
        # 与领取共享按下前落盘流程，只按日常确认瓶数或连续刷本明确的库存保留量使用稳定剂。
        click=ctx._watch.pending_click()
        target=_fixed_quote(ctx,frame,requested=click.point if click else None)
        kind="稳定剂"
    elif ctx.phase=="practice_unpaid":
        # 仅单场遇到低精力提示可以确认，领取、补充和放弃奖励均没有这行正文。
        from modules.session.navigation import panels
        action=ctx._watch.pending_click()
        if (not action or action.point is None or not (clicks.unsent(ctx,action) or clicks.missed_retry(ctx,action)) or not action.restricted
                or ctx.paid or ctx.task_id not in ("hero","books","gear","sequence")
                or vars(ctx).get("_payment") is not None or vars(ctx).get("cost_token") is not None):
            raise RuntimeError("没有本次无奖励挑战的未发操作，未确认")
        request=panels.practice_request(ctx,action)
        actual=panels.practice_point(frame,point=action.point)
        if actual is None:
            raise NavChanged("无奖励声明或右侧确认已变化，未按下")
        _fresh(ctx,"无奖励挑战")
        return _PracticeProof(ctx.phase,frame,"无奖励挑战",actual,vision.Label("确认",*actual),
                              request=request,click=action)
    elif ctx.phase in ("refill_pick","refill_abort","refill_received"):
        from modules.dungeon.repeat import refill
        control=refill.layer_control(ctx,frame)
        _require(control is not None)
        kind={"refill_pick":"选择稳定剂","refill_abort":"取消兑换","refill_received":"体力到账"}[ctx.phase]
    elif ctx.phase=="refill_cancel":
        # 退回历练只允许左侧取消键，不会触碰右侧确认按钮。
        from modules.dungeon.repeat import refill
        control=refill.control(frame)
        _require(control and control.text=="取消")
        kind="补充预览"
    elif ctx.phase=="refill_open":
        # 历练精力框与加号同一行，打开预览不携带消费凭据。
        from modules.management.energy import energy
        icon=energy.refill_point(frame)
        _require(icon is not None)
        control=vision.Label("补充精力",*icon)
        kind="历练精力"
    elif ctx.phase=="coffee_recover":
        from modules.coffee import coffee_targets
        if not coffee_targets.check_recovery(ctx,frame,fresh=False):
            raise NavChanged("本局暂停凭据已变化，未操作")
        control=ctx._coffee_recovery[4]
        kind="营业暂歇" if control is None else "营业续做"
    elif ctx.phase=="coffee_shop_exit":
        from modules.coffee import coffee_targets
        request=ctx._watch.pending_click()
        _require(request and request.point is not None)
        button=coffee_targets.shop_exit(frame,point=request.point)
        if not button:
            raise NavChanged("离店原页或本次退出位置已变化，未点击")
        control=vision.Label("退出",*button)
        kind="退出工坊"
    elif ctx.phase=="coffee_failure":
        from modules.coffee import coffee_targets
        if vars(ctx).get("_stranded_failure") is not None:
            # 旧局只允许专用的一次性退出。不能拿本轮失败票、余额或通用确认作为替代证据。
            from modules.recovery import menu_recovery
            _require(not ctx._committing and not ctx._watch.held.active
                     and vars(ctx).get("_payment") is None
                     and vars(ctx).get("coffee_ticket") is None)
            control=menu_recovery.stranded_control(ctx,frame)
            _require(control is not None)
            outcome=ctx._stranded_failure[4]
            kind=outcome+"退出"
        else:
            control=_failed_coffee_exit(ctx,frame)
            kind="营业失败退出"
        _require(control and control.text=="退出" and position.near(control.x,control.y,*coffee_targets.LEAVE))
    elif ctx.phase=="coffee_report":
        control=_coffee_return(ctx,frame)
        _require(control and control.text=="退出")
        kind="营业返回列表"
    elif ctx.phase=="coffee_end":
        from modules.coffee import barista
        from modules.coffee import coffee_targets
        if barista.ending_allowed(ctx,"确认"):
            closed=coffee_targets.closing_page(frame)
            _require(closed)
            control=barista._exit_button(closed,True,frame=frame)
            _require(control)
            kind="每日营业确认"
        elif barista.ending_allowed(ctx,"暂停"):
            counter=barista._counter(frame)
            _require(vision.clear_frame(frame) and counter and coffee_targets.streak(ctx,counter,frame))
            kind="咖啡暂停"
        else:
            _require(barista.ending_allowed(ctx,"退出"))
            control=barista._exit_button(vision.scan(frame).safe(),False,frame=frame)
            _require(control)
            kind="五杯后退出"
    elif ctx.phase=="coffee_play" and vars(ctx).get("_coffee_choice") is not None:
        # missing 仅标识缺料的逻辑格。选料才定位实测货格，材料齐后直接空格。
        from modules.coffee import coffee_recipe
        source,stage,order,missing,epoch=ctx._coffee_choice
        _require(source is frame and epoch==ctx.focus_epoch and stage in ("咖啡豆","配料"))
        try:
            vision.require_frame(frame)
        except vision.TimedOverlay as exc:
            raise OrderChanged("材料架正在变化，未点击") from exc
        kind="咖啡选料" if missing is not None else "咖啡下一步"
        if missing is None:
            if set(order[0])!=order[1] or vars(ctx).get("_brewing") is not None:
                raise OrderChanged("选料尚未齐全或正在计时，未按空格")
            target=control=None
        else:
            target=coffee_recipe.choice_point(ctx,frame)
            if target is None:
                raise OrderChanged("订单原格尚未定位，未点击")
            control=vision.Label(stage,*target)
    elif ctx.phase=="coffee_play" and vars(ctx).get("_brewing") is None and _at_counter(frame):
        kind="制作步骤"
    elif vars(ctx).get("_brewing") is not None:
        _require(_brew(ctx,frame))
        kind="计时制作"
    elif vars(ctx).get("_menu_mark") is not None:
        # 地标与实际落点分开。棋盘点黑栏，咖啡卡按同卡名称条换算内区，其他入口由本帧对应文字定位。
        from modules.session.navigation import activity_marks
        source,phase,mark=ctx._menu_mark
        _require(source is frame and phase==ctx.phase and phase in activity_marks.FIXED)
        index,items=activity_marks.PLAN[phase]
        _,_,_,_,names=items[index]
        _require(mark and mark.text in names)
        if phase=="coffee_card":
            from modules.session.navigation import affairs
            _require(affairs.target(vision.recognized(source),phase,source))
        actual=activity_marks.control_point(source,phase,mark)
        request=ctx._watch.pending_click()
        if actual is None or request is not None and actual!=request.point:
            # control_point 已优先保留仍在实测字框内的原点。移出时只撤权，外层按整页重新定位。
            raise NavChanged("菜单目标位置尚未核实或已移开，重新读取")
        control=vision.Label(mark.text,*actual)
        kind=phase
    elif ctx.phase=="seek" and vars(ctx).get("_seek_camera") is frame:
        # 仅授权原地转镜。输入层只接受“奖励标记”走路或“奖励交互”按 F，本分支不能发按键。
        _require(not vars(ctx).get("_payment") and not vars(ctx).get("cost_token") and vision.exploration(frame))
        kind="俯仰回正" if vars(ctx).get("_pitch_return") else "寻找视角"
    elif ctx.phase=="seek" and vars(ctx).get("_seek_prompt") is frame:
        # “领取奖励”只允许 F 打开选择页，实际领取必须另有预算和本轮报价。
        if not _seek_prompt(frame):
            raise SeekChanged("交互栏变化，重新观察")
        kind="奖励交互"
    elif ctx.phase=="seek" and vars(ctx).get("_seek_marker") is frame and not frame.flags.writeable:
        # 寻路已经识别过本张图的唯一白标。只在快照仍为探索、无 F 交互时复用，发送前仍核对新图。
        from modules.dungeon.repeat import beacon
        if _seek_prompt(frame) or not vision.exploration(frame) or not beacon.locate(frame):
            raise SeekChanged("奖励标记正在变化，重新定位")
        kind="奖励标记"
    else:
        # 业务已在同一张图上读过价签或成功页，直接使用原结果，不让移动鼠标再跑一遍文字识别。
        cached=vars(ctx).get("_reward_panel") if ctx.phase in ("reward_select","reward_claim") else (
            vars(ctx).get("_reward_result") if ctx.phase in ("book_exit","book_again") else None)
        if ctx.phase in ("daily_claim","daily_back","training"):
            cached=vars(ctx).get("_daily_panel")
        if ctx.phase in ("material_list","material_back"):
            cached=vars(ctx).get("_material_read")
        if ctx.phase=="books":
            cached=vars(ctx).get("_list_read")
        if ctx.phase in ("book_enter","hero_enter","gear_enter","material_enter"):
            cached=vars(ctx).get("_tier_read")
        if ctx.phase in ("gear_catalog","gear_map","gear_back"):
            cached=vars(ctx).get("_gear_read")
        if ctx.phase in ("mail_claim","mail_back"):
            from modules.daily_rewards import chores
            mail=vars(ctx).get("_mail_read")
            page=(mail[1] if mail and mail[0] is frame and not frame.flags.writeable
                  else chores.mail_page(frame,expected=True,ctx=ctx))
            chores._safe(page)
            _require(page.mail())
        else:
            page=cached[1] if cached and cached[0] is frame else vision.recognized(frame)
        if ctx.phase in ("training","roam"):
            from modules.management.energy import energy
            page=energy.navigation(page)
        if ctx.phase=="dismiss":
            request=ctx._watch.pending_click()
            _require(request and request.point is not None)
            target=request.point
            page=_gift_page(ctx,frame,page,target)
        if ctx.phase in ("vine_skip","vine_exit","vine_leave_offer","vine_report","vine_finish"):
            # 每种结算页各读自己的退出或跳过，不让同位置的相邻动作借用本帧落点。
            if ctx.phase=="vine_exit":
                from modules.vine import vine_reward
                control=vine_reward.exit_for(ctx,page,frame)
            else:
                from modules.session.navigation import field
                control=field.target(page,ctx.phase,frame)
            _require(control)
            kind=ctx.phase
        elif ctx.phase in PAID:
            click=ctx._watch.pending_click()
            target=_paid(ctx,page,frame,requested=click.point if click else None)
            kind="消费确认"
        elif ctx.phase in GUIDED:
            control=_guided(ctx,page,frame)
            kind=GUIDED[ctx.phase]
        else:
            kind=classify(ctx,page,frame)
            if ctx.phase=="enter":
                from modules.session.launcher import city_entry
                target=city_entry.entry_point(ctx)
                if target is None:
                    raise TitleChanged("开始页原帧或实际位置已失效，未点击")
            if (ctx.phase in PAGE_CLICKS or ctx.phase in ("disconnect","bindings","book_again","book_exit")
                    or kind=="活动说明" or ctx.phase=="battle" and kind=="战斗设置"):
                control=_page_button(ctx,page,frame,kind)
                _require(control)
            if kind in ("竞秘教学","竞秘入口"):
                from modules.vine.strategy import vine_ui
                step=_vine_step(page,frame,kind)
                if step and step[0]=="教学·调整顺序":
                    order,points=vine_ui.crowns(frame,legacy=not hasattr(ctx,"reorder_crowns_at"))
                    _require(ctx.task_id=="vine" and not vars(ctx).get("_payment") and order=="蓝金" and points
                             and points[0][0]==points[1][0] and points[1][1]-points[0][1]==78)
                    _fresh(ctx,"双冠教学")
                    return _CrownProof(ctx.phase,frame,"双冠教学",points[0],end=points[1],
                                       game=ctx.game,epoch=ctx.focus_epoch,sent=ctx.delivered)
                if step:
                    control=step[1]
            if ctx.phase=="party" and kind=="主菜单":
                from modules.combat import lineup
                control=lineup.party_button(page,frame)
                _require(control)
            if ctx.phase=="vine_chapter" or kind=="红藤大厅挑战":
                # _vine_lobby 已按角色编号、锁和目标卡重新计算原订单，不能再拿名义列坐标否决。
                control=ctx.vine_lobby_order[2]
            if kind=="竞秘续局":
                from modules.vine.strategy import vine_ui
                room=vine_ui.ongoing_room(page,frame)
                _require(room and room.start and room.progress)
                control=room.start
            if ctx.phase in ("estate_claim","estate_assist","estate_dispatch","assist_close"):
                from modules.daily_rewards import estate
                target=estate.action_point(frame,ctx.phase)
                _require(target is not None)
            if ctx.phase=="stage_claim":
                button=ctx._stage_reward[4]
                target=button.x,button.y
        # 仅复用已通过本页识别的客户区帧。采样不附加截屏，也不能拖延输入的时效复核。
        from modules.control import desktop
        try:
            from modules.management.orchestration import feedback
            if not ctx._committing and not ctx._watch.held.active:
                feedback.observe(ctx,frame,page)
        except (desktop.Stopped,desktop.InputPending,desktop.FocusChange,restart.PlayError):
            raise
        except Exception as error:
            # 可选的反馈采样失败不作为业务判断，也不能留下上一页的反馈图。
            history=vars(ctx).get("run_record")
            if history is not None:
                history._feedback_image=None
                history._feedback_warning=True
            ctx._watch.note_block("exception",frame,error,text_only=True)
    _fresh(ctx,kind)
    if ctx.phase in _DAILY_ACTIONS:
        return _daily_proof(ctx,frame,kind,target)
    if kind=="周本光环":
        return _CaseRingProof(ctx.phase,frame,kind,marker=ring)
    return Proof(ctx.phase,frame,kind,target,control)



def _covers(label,point):
    """只接受检测到的真实文字框，不将预设采样框或其中心当作实测范围。"""
    if not label or not label.bounds or point is None:
        return False
    left,top,right,bottom=label.bounds
    return left<=point[0]<right and top<=point[1]<bottom


def _at_text(frame,point,name,area):
    """页面和操作身份已核实后，检查原落点是否仍在该区唯一、完整、精确同名的文字内。"""
    return _covers(vision.local_label(frame,(name,),area),point)


def _on_label(frame,label,point,area):
    """所属页面已核实。实测框可证明原点仍在控件内，固定采样标签必须补读完整文字。"""
    if not label or point is None:
        return False
    if label.bounds is not None:
        return _covers(label,point)
    return _at_text(frame,point,label.text,area)


def _retained(label,point):
    """复用业务已确认的实测目标。文字要覆盖原点，图形没有文字边界时只认重新定位的实际中心。"""
    return bool(label and point is not None and (_covers(label,point) if label.bounds is not None
                else label.sample is None and (label.x,label.y)==point))


def _roam_hit(label,point):
    """待办入场时页签整排下移。按实际页签内侧复核，原点离开按钮仍须重定位。"""
    # 实拍 1080p 页签约 260×48，文字中心起于 y222 而后移到 y240。
    # 文字横向仍按实测范围，纵向取该文字所在按钮中间的 42 像素，不借用全局搜索半径。
    if label.text!="城中漫游" or not label.bounds or label.sample is not None:
        return False
    left,_,right,_=label.bounds
    return left<=point[0]<right and abs(point[1]-label.y)<=21


def _local_destination(frame,phase,point):
    """返回本帧已核实且覆盖原请求的控件。价格、关名、列及选中态仍由 panels.match 判定。"""
    from modules.session.navigation import panels
    direct=panels.match(frame,phase)
    if phase=="back":
        return direct if point is None and direct and direct.text=="简化模式" else None
    return direct if _retained(direct,point) else None


def _mode_button(ctx,page):
    """已在战斗设置时先分清展开原行与改选。与滚轮、图像设置顶部页签和实际战斗分开。"""
    from modules.combat import combat
    page=vision.clear_navigation(page)
    if page.has("未解锁","无法切换","不可用","已锁定","确认","取消"):
        return None
    if vars(ctx).get("_settings_row") is not None:
        current=combat.mode_row(page)
        return current if current and current.text=="经典模式" else None
    return combat.expanded_mode(page)


def _same_intro(phase,before,fresh,current,*,original=None):
    """判断是否同一层说明。确定按钮的实测区域可以相同，教学标题、正文或角色变化则不能沿用。"""
    from modules.session.navigation import activities
    from modules.coffee import coffee_menu
    topic=phase.split("_")[0]
    views=[]
    if original is None:
        original=vision.recognized(before)
    for image,page in ((before,original),(fresh,current)):
        if topic in ("coffee","peak"):
            page=coffee_menu.menu_page(page,image)
        view=activities._view(topic,page.safe(),image)
        if not view or not view.button:
            return False
        identity=None
        if topic in ("coffee","peak") and view.button.text=="确定":
            identity=coffee_menu._guide_id(page,coffee_menu._guide(page,image))
            if not identity:
                return False
        views.append((view,identity))
    return views[0][0].same(views[1][0]) and views[0][1]==views[1][1]


def _page_button(ctx,page,frame,kind):
    """复用本帧的专属目标。没有所属页、同名冲突或目标缺失时，不能把背景纹理当作落点。"""
    from modules.session.navigation import field
    phase=ctx.phase
    if phase=="revive":
        return revival.revive_button(page)
    if phase=="battle" and kind=="战斗设置":
        return _mode_button(ctx,page)
    if kind=="活动说明":
        from modules.session.navigation import activities
        if phase in ("coffee_intro","peak_intro"):
            from modules.coffee import coffee_menu
            page=coffee_menu.menu_page(page,frame)
        item=activities._view(phase.split("_")[0],page,frame)
        return item.button if item else None
    if phase in ("book_exit","book_again"):
        from modules.dungeon.repeat import supplies
        return supplies.result_button(frame,page,phase)
    return field.target(page,phase,frame)


# 以下均为有明确控件的鼠标动作。独立的 W/F、Esc、滚轮以及已绑定的开局和消费不在此表。
PAGE_CLICKS=frozenset(("books","preview","revive","postal","roam","coffee_info","coffee_guide",
                       "coffee_to_peak","coffee_to_daily","coffee_travel","vine_travel","vine_tip","vine_pass",
                       "vine_first","vine_lesson_seal","vine_lesson_lager","vine_lesson_crown","vine_lesson_moon"))


def target_for(proof,point):
    """核对已登记的点击位置。未指定目标的普通动作继续交由原业务模块核对。"""
    if point is not None:
        _require(type(point) is tuple and len(point)==2 and all(type(n) is int or isinstance(n,np.integer) for n in point)
                 and 0<=point[0]<1920 and 0<=point[1]<1080)
    if isinstance(proof,_DailyProof) and (point is None or point!=proof.target):
        raise NavChanged("日常请求与实际目标不符，未点击")
    if isinstance(proof,_PrecisionExit):
        if point is not None:
            raise NavChanged("配队返回不授予鼠标落点")
        return
    if isinstance(proof,_CrownProof):
        _require(point is not None and point[0]==proof.target[0] and proof.target[1]<=point[1]<=proof.end[1])
        return
    if isinstance(proof,_HotelProof):
        _require(point==proof.target)
        return
    if proof.kind=="咖啡下一步" and (point is not None or proof.target is not None):
        raise OrderChanged("制作翻页只接受空格，不使用鼠标落点")
    if proof.kind=="咖啡选料" and (point is None or point!=proof.target):
        raise OrderChanged("本杯的材料格已经变化，撤销旧点")
    if proof.phase in PAID and point!=proof.target:
        raise NavChanged("实测费用按钮已移位，撤销未发请求，交原业务重新定位")
    if proof.kind in ("红藤倍速","峰值结算调整") and point!=proof.target:
        raise NavChanged("原步骤实测目标已移动，撤销本次未发请求")
    if proof.target is not None or proof.kind=="局部导航":
        # 已登记的是物理请求，不以识别容差或按钮外的任意邻点代替。
        _require(point==proof.target)
    if proof.phase in ("monthly_claim","monthly_close","lesson_card","case_party","stage_claim"):
        _require(point is not None and point==proof.target)
    # 局部导航的原点在 prove 已核实为本框内部，以上仍须与原请求相同，不再强求字框中心相等。
    if proof.control is not None and proof.kind!="局部导航":
        if (proof.phase in PAGE_CLICKS or proof.phase in ("reward_select","book_exit","book_again",
                "refill_pick","refill_abort","refill_received","refill_cancel","vine_tutorial","bindings","party","disconnect","pause_settings",
                "pause_resume","pause_return") or proof.kind in ("竞秘续局","活动说明")
                or proof.phase=="battle" and proof.kind=="战斗设置"):
            # 原请求不能改变。整页与分区的字框中心会抖动，核实落点在当前同名控件内，临按再读。
            # 原票、报价与固定动作的物理请求仍由上面的独立比较和各功能判据约束。
            if not _retained(proof.control,point):
                raise NavChanged("原点未落在本次同一目标上，重新核实原控件")
        elif proof.kind!="峰值结算调整" and (proof.control.x,proof.control.y)!=point:
            if proof.phase in ("travel_cancel","travel_info","refill_open"):
                raise NavChanged("目标控件已移动，重新核实当前落点")
            raise RuntimeError("请求落点与已核实的实际控件不符，未按下")
    if proof.kind=="峰值结算调整":
        _require(proof.phase=="coffee_play" and proof.control and point is not None
                 and point==proof.target and proof.control.text in PEAK_STEPS
                 and position.near(*point,*PEAK_STEPS[proof.control.text]))
    if proof.kind=="红藤大厅挑战":
        _require(proof.phase=="vine_intro" and proof.control and proof.control.text=="挑战")
    if proof.phase=="vine_chapter":
        _require(proof.control and proof.kind==f"竞秘角色{proof.control.x}")
    if proof.phase in ("vine_report","vine_exit","vine_finish","vine_skip","vine_leave_offer"):
        # 仅校验本次已登记的实测按钮。真正的页面角色、左右顺序和文字由 field.target 逐页核实。
        names={"vine_report":("点击空白处继续",),"vine_finish":("结算",),"vine_skip":("跳过","跳过并退出"),
               "vine_leave_offer":("退出",),"vine_exit":("退出",)}
        _require(proof.control and proof.control.text in names[proof.phase] and point is not None)
    if proof.kind=="竞秘续局":
        _require(proof.control and proof.control.text=="继续游戏" and point is not None)
    if proof.phase=="enter":
        _require(point is not None and point==proof.target)
    if proof.phase=="bindings":
        _require(proof.control and point is not None)
    if proof.phase=="bindings_scroll":
        from modules.session.navigation import field
        _require(point==field.KEYBOARD_SCROLL)
    if proof.phase=="bindings_back":
        _require(point is None)
    if proof.phase in ("agenda","training") and proof.kind!="局部导航":
        if not _local_destination(proof.frame,proof.phase,point):
            raise NavChanged("待办或历练页签已变化，重新识别当前按钮")
    if proof.phase in ("estate_claim","estate_assist","estate_dispatch","assist_close"):
        # 四种动作只能使用所属页面提交的实际点，不共用同位置按钮。
        _require(point is not None and proof.target==point)


def _confirm_link(ctx,proof,point,fresh):
    """普通链接只能复用业务模块自己的可操作位置。未登记动作不能借页标题、背景或搜寻区取得许可。"""
    from modules.session.navigation import field
    vision.require_frame(fresh)
    original=vision.frame_page(proof.frame)
    page=vision.recognized(fresh)
    if classify(ctx,page,fresh)!=proof.kind:
        raise NavChanged("原页面已变化，撤回本次点击")
    previous=field.target(original if original is not None else vision.recognized(proof.frame),proof.phase,proof.frame)
    current=field.target(page,proof.phase,fresh)
    if (not previous or not current or previous.text!=current.text
            or not _retained(previous,point) or not _retained(current,point)):
        raise NavChanged("原目标或本帧实测位置已变化，未点击")


def _confirm_city(fresh,latest):
    """沙漏落点会滚动背景。只检查探索快捷键和是否有新弹窗。"""
    vision.require_frame(latest)
    _require(vision.exploration(latest))


def _confirm_hero_gate(phase,page,fresh,latest):
    """手法沙漏前进检查本次标题和探索栏，按 F 则只核对唯一的开启交互。"""
    from modules.dungeon import gear
    # 取 latest 前 classify 已在 fresh 逐项核实 field.target。此处只让最新帧决定交互是否仍在。
    _require(phase in ("hero_walk","hero_open"))
    _require(gear.opening_text(latest)==(phase=="hero_open"))
    _confirm_city(fresh,latest)


def _book_motion(ctx,source,current):
    """核实材料沙漏的前进意图和最新观察。传送来源、焦点或交互变化时等待业务层重读。"""
    from modules.session.navigation import panels, field
    from modules.dungeon.repeat import beacon
    from modules.dungeon import gear
    original,epoch,trip=ctx._book_step
    if source is not original or epoch!=ctx.focus_epoch or epoch!=ctx.frame_epoch:
        raise NavChanged("沙漏观察已失效，未前进")
    try:
        if trip is not None:
            valid=(trip is vars(ctx).get("_travel_read") and trip[2]==panels.BOOK and panels.book_marker(current))
        else:
            vision.require_frame(current)
            page=panels.regions(current,"hourglass")
            valid=(field.target(page,"book_walk") and not beacon._key_visible(current)
                   and not gear.opening_text(current))
    except vision.TimedOverlay as exc:
        if entering(ctx):
            raise TitleChanged("进城画面被遮挡，未继续点击") from exc
        raise NavChanged("沙漏前出现遮挡，未前进") from exc
    if not valid:
        raise NavChanged("沙漏或交互提示变化，重新观察")


def restore_tier(ctx,point):
    """仅在左键尚未按下就失焦时恢复选阶证据。原关名、选中行和目标档位均须重新读清。"""
    choice=vars(ctx).get("_tier_choice")
    game,phase,epoch,sent=ctx.game,ctx.phase,ctx.focus_epoch,ctx.delivered

    def bound():
        ctx.check()
        if (not choice or vars(ctx).get("_tier_choice") is not choice or ctx.game!=game
                or ctx.phase!=phase or ctx.focus_epoch!=epoch or ctx.delivered!=sent
                or ctx.focus_pending.is_set() or ctx._committing or ctx._watch.held.active):
            raise retrying.FrameChanged("选阶期间原窗口、目标或输入已变化，未按下")

    bound()
    name,tier,requested,before=choice
    if point!=before.point(tier) or before.choose(requested)!=tier:
        raise RuntimeError("原选阶目标不符，未重读或按下")
    # 样本生成器已按初读及五轮延迟取图。首次失败由这里在原帧上记录，禁止叠加第二次计时。
    for fresh in retrying.samples(ctx,observe_only=True,notify_after=None,deadline=ctx.end):
        bound()
        try:
            _require(fresh is not None)
            page=_choice_page(ctx,fresh,point)
        except (FrameUnclear,vision.TimedOverlay) as exc:
            ctx._watch.note_block("motion",fresh,exc,click=True)
            continue
        bound()
        if fresh is not ctx._frame or ctx.frame_epoch!=epoch:
            raise retrying.FrameChanged("选阶画面已失效，未按下")
        ctx._tier_read=(fresh,page)
        return
    raise FrameUnclear("原关卡和选阶多次核实仍未一致，未按下")


def _confirm_dungeon(ctx,proof,point,latest):
    """用临按采集器传入的最新帧核对原副本与选阶，失败时撤销未发出的操作。"""
    from modules.dungeon.repeat import supplies
    from modules.dungeon import tiers
    _,stage,tier,quota=ctx._dungeon_entry
    vision.require_frame(latest)
    # 周本必须再读一次本周次数和精力，不允许复用普通材料本的同位置按钮或快速路径。
    from modules.dungeon import material_cards
    if stage in material_cards.CASES:
        from modules.weekly import case_review
        offer=vars(ctx).get("case_entry")
        _require(quota is None and point==vars(ctx).get("_case_entry_point")
                 and case_review.verify_entry(ctx,latest,offer)
                 and (stage,tier)==(offer.name,offer.tier))
        return
    # 固定行亮度会在整列平移时命中相邻档。即使同窗未变也由选阶模块重认实际行与报价。
    page=tiers.entry_page(latest,stage)
    chosen=tiers.inspect(latest,page,stage)
    if chosen and (chosen.selected!=tier or tier not in chosen.available):
        raise RuntimeError("已识别的档位或开放状态与原关不符，未进入历练")
    button=chosen and supplies.entrance(latest,page,stage=stage,tier=tier,quota=quota)
    if not button or button.text!="进入历练":
        raise FrameUnclear("尚未读全原副本与选阶证据，未进入历练")
    if not _on_label(latest,button,point,ENTRY_BOX):
        raise NavChanged("进入历练已离开原落点，撤回本次进入")


def _read_control(ctx,proof,point,*,moving):
    """记录本轮末次实际判定帧。异常继续交还原来的类型转换与撤权路径。"""
    from modules.control import desktop
    # 局部引用只跟随这次复核，绝不改写业务原帧、动作时钟或焦点代次。
    observed=proof.frame if isinstance(proof,Proof) else None
    ctx._watch.review_frame=observed

    def pixels():
        nonlocal observed
        observed=None
        ctx._watch.review_frame=None
        # 旅馆专用诊断路径核实本次窗口代次，且不替换原证明帧。
        started=time.monotonic()
        try:
            observed=ctx.diagnostic_frame() if isinstance(proof,_HotelProof) else ctx._pixels()
        except RuntimeError as error:
            # 暗帧只能留作本次诊断。即使要等松键才能上报，也不得让后来的一帧替代它。
            history=vars(ctx).get("run_record")
            frames=getattr(history,"_scene_frames",None)
            if vision.dark_frame(error) and frames and getattr(history,"_scene_controller",None) is ctx:
                sample=frames[-1]
                if (sample.diagnostic_only and sample.at>=started and sample.game is ctx.game
                        and sample.phase==ctx.phase and sample.epoch==ctx.focus_epoch and sample.delivered==ctx.delivered):
                    observed=sample.image
            raise
        # 采集与遮号已经完成。仅本次独立临按帧内可复用只读识别结果，不能延续业务帧的时限。
        observed.setflags(write=False)
        ctx._watch.review_frame=observed
        return observed

    try:
        result=_confirm_once(ctx,proof,point,moving=moving,pixels=pixels)
        if (not moving and point is not None and vars(ctx).get("_missed_target") is not None
                and observed is proof.frame):
            # 部分首击已用业务图完成定位。仅补点缺少新图时取一次，已有临按图的路径不多截。
            pixels()
        return result
    except (desktop.Stopped,desktop.InputPending,desktop.FocusChange,restart.PlayError,RewardInView):
        # 正常找到目标仍按 SeekChanged 撤销输入许可，交回寻路重取新帧，不作故障留图。
        raise
    except Exception as error:
        # 只记录已进入临按而被撤销的真实意图。普通工序采样、等指针经过并不进入这里。
        details={}
        if isinstance(proof,Proof):
            first=proof.target
            if first is None and proof.control is not None:
                first=(proof.control.x,proof.control.y)
            if first is not None:
                details.update(first_x=int(first[0]),first_y=int(first[1]))
            if proof.control is not None and getattr(proof.control,"bounds",None):
                l,t,r,b=proof.control.bounds
                details.update(region_x=int(l),region_y=int(t),region_w=int(r-l),region_h=int(b-t))
            if proof.control is not None:
                details["probe_only"]=getattr(proof.control,"bounds",None) is None and getattr(proof.control,"sample",None) is not None
        if isinstance(point,tuple) and len(point)==2 and all(isinstance(n,(int,np.integer)) for n in point):
            details.setdefault("first_x",int(point[0]))
            details.setdefault("first_y",int(point[1]))
        # 双冠后续分段属于已经送达的同一次按下。中断只查手势结果，不把它记成零次发送。
        dragging=isinstance(proof,_CrownProof) and ctx.delivered==proof.sent+1
        details.update(target_valid=False,sent_count=int(dragging))
        if dragging:
            details["pending"]=True
        if dragging or isinstance(error,vision.ResourcePrompt) and not isinstance(error,vision.TimedOverlay):
            reason="blocked"
        elif (getattr(proof,"kind",None)=="实战"
                and (type(error) is CombatChanged or isinstance(error,(FrameUnclear,vision.TimedOverlay))
                     or vision.dark_frame(error))):
            reason="battle"
        elif isinstance(error,(FrameUnclear,CombatChanged,SeekChanged,OrderChanged,vision.TimedOverlay)) or vision.dark_frame(error):
            reason="motion"
        else:
            reason="exception"
        frame=observed if observed is not None else desktop._NO_CAPTURE
        ctx._watch.note_block(reason,frame,error,click=point is not None,releasing=dragging,**details)
        raise


def confirm(ctx,proof,point,*,moving=False):
    """一次凭据仅核实一次。漏读先撤回许可，锁外重建；实时意图仍由原观察循环处理。"""
    try:
        return _read_control(ctx,proof,point,moving=moving)
    except vision.TimedOverlay as exc:
        if proof.kind=="实战":
            raise CombatChanged("战斗画面暂时被遮挡，撤销未发决定，重新判断") from exc
        if isinstance(proof,_PrecisionExit) or proof.phase=="party_back":
            raise NavChanged("配队页面暂时被遮挡，撤回本次返回键") from exc
        if proof.phase in ("menu_return","pass_chronicle","pass_book","pass_notice_close","coffee_recover"):
            raise NavChanged("返回或切页时有临时遮挡，未发送") from exc
        # 只认未定性的几何轮廓。明确的资源或本人验证提示不属于此异常，不能重试。
        if proof.phase in ACTIVITY_TRAVEL:
            raise NavChanged("活动地图暂时被遮挡，重新定位本次未发的传送") from exc
        if proof.phase in ("case_seek","case_open","seek"):
            raise SeekChanged("寻奖时画面暂时遮挡，重新观察") from exc
        if (proof.phase in STATIONARY or proof.phase in RECHECKABLE
                or proof.phase in ("stage_claim","assist_close","coffee_claim","reward_select","book_again","case_party")
                or proof.kind=="行令免费领取"):
            raise FrameUnclear("原操作暂时被遮挡，未按下") from exc
        raise
    except RuntimeError as exc:
        if not vision.dark_frame(exc) or not isinstance(proof,Proof):
            raise
        if proof.phase=="story_skip":
            raise NavChanged("剧情临按画面暂暗，撤回未发操作") from exc
        if isinstance(proof,(_DailyProof,_PrecisionExit)) or proof.phase=="party_back":
            raise NavChanged("当前页面暂暗，撤回未发送的操作") from exc
        if proof.kind=="峰值结算调整":
            raise NavChanged("峰值结算页暂暗，未点击") from exc
        # 动态定位或计时步骤不能继续等旧落点。外层重新计算下一次意图。
        if entering(ctx):
            raise TitleChanged("开始页复核遇到暗帧，未按下",button="_title_wake" not in vars(ctx)) from exc
        if proof.kind=="实战":
            raise CombatChanged("实战画面暂暗，重读战况") from exc
        if proof.kind=="计时制作":
            raise BrewMoving("制作画面暂暗，重新定位指针") from exc
        if proof.kind in ("咖啡选料","咖啡下一步"):
            raise OrderChanged("订单画面暂暗，重新核实本杯") from exc
        if proof.phase in ("case_seek","case_open","seek"):
            raise SeekChanged("寻找目标时画面暂暗，撤回旧方向") from exc
        if proof.phase=="lesson_card":
            raise LessonChanged("教学画面暂暗，重读步骤") from exc
        if proof.phase in ACTIVITY_TRAVEL:
            raise NavChanged("活动地图暂暗，补读同一地点") from exc
        if proof.phase in ("coffee_walk","coffee_open","vine_walk","vine_open"):
            raise CounterChanged("活动目标暂时消失，重新定位") from exc
        if proof.kind in ("局部导航","材料沙漏前进","开启沙漏","手牌选择","红藤回合导航","红藤查阅","红藤倍速","包厢教学说明","逐层返回","行令切页","行录道具回执","确认本手","核实原店"):
            raise NavChanged("临按画面暂暗，重新定位") from exc
        raise FrameUnclear("目标暂时不可见，正在重新取帧") from exc


def _confirm_once(ctx,proof,point,*,moving,pixels):
    """按本步骤和原帧的落点复核最新画面。失败不能放行，只有完整通过才回到输入看护。"""
    # 鼠标移动与真正按下均不能使用旧版更新按钮的证明。
    _require(ctx.phase not in ("update_restart","field_tab") and isinstance(proof,Proof) and proof.frame is ctx._frame and proof.phase==ctx.phase)
    _fresh(ctx,proof.kind)
    try:
        target_for(proof,point)
    except FrameUnclear as exc:
        # 已证明的控件与请求坐标矛盾。不能把坐标错误交给缺字重试重新授权。
        raise RuntimeError("落点与原控件不符，未发出输入") from exc
    if isinstance(proof,CombatProof):
        # 仅 _play_pointer 本次回正可走移动校验，不签发按下许可。转向、工具及任意落点不复用它。
        if ((moving and (vars(ctx).get("_combat_recenter") is not proof or ctx.phase=="combat_tool"))
                or point is not None or not proof.bound(ctx,time.monotonic())):
            raise CombatChanged("实战指令已变化，撤销未发按键")
        # 普通战斗按当前帧出招，鼠标离窗回正仍单独取证，移动本身绝不签发按下许可。
        if not moving:
            if proof.frame.flags.writeable or ctx._watch.review_frame is not proof.frame:
                raise CombatChanged("战斗原图已变化，撤销本次按键")
            return
        fresh=pixels()
        if (fresh is proof.frame or not proof.bound(ctx,time.monotonic()) or not _fight(ctx,fresh)
                or not proof.bound(ctx,time.monotonic())):
            raise CombatChanged("战斗回正期间目标已变化，重新判招")
        return
    if ctx.phase in COMBAT and (proof.kind=="实战" or vars(ctx).get("_combat") is not None):
        raise CombatChanged("缺少本次独立实战凭据，未按下")
    if isinstance(proof,_CrownProof):
        return _confirm_crowns(ctx,proof,point,moving,pixels)
    if proof.phase.startswith("hotel_"):
        return _hotel_confirm(ctx,proof,point,moving,pixels)
    if (proof.phase=="coffee_play" and point is not None
            and proof.kind not in ("咖啡选料","咖啡下一步","峰值结算调整")):
        raise RuntimeError("未绑定当前订单或结算步骤，未点击制作台")
    if proof.kind=="峰值结算调整" or vars(ctx).get("_peak_adjust") is not None:
        if proof.kind!="峰值结算调整" or vars(ctx).get("_peak_adjust") is None:
            raise NavChanged("原峰值步骤已撤销，未点击")
        # 鼠标移向目标前、悬停后都独立获取当前帧。不能拿成绩页的许可点下一层，也不能连续减份数。
        fresh=pixels()
        button=_peak_control(ctx,fresh,point=point)
        if (fresh is proof.frame or button.text!=proof.control.text or point!=proof.target
                or proof.frame is not ctx._frame):
            raise NavChanged("峰值结算目标或原帧已改变，未点击")
        _fresh(ctx,proof.kind)
        return
    if proof.kind=="进城连点":
        from modules.session.launcher import city_entry
        if point!=city_entry.entry_point(ctx) or not city_entry.entry_active(ctx):
            raise TitleChanged("原进城操作已失效")
        if not moving:
            from modules.session.preflight import arrival
            # 只否决确实出现的新交互。正在淡出的英文、黑屏和无字过场不影响已确认的五击组。
            fresh=pixels()
            if (not city_entry.entry_active(ctx) or not vision.clear_frame(fresh)
                    or arrival.has_alt(fresh) or arrival.main_menu(fresh)
                    or vision.login_reward_days(fresh) is not None or vision.lesson_card(fresh)):
                raise TitleChanged("进城时出现其他面板或原窗口已变化")
        return
    if proof.kind=="战败退出":
        from modules.recovery import menu_recovery
        _require(proof.phase=="book_exit" and proof.control is not None and proof.target==point
                 and menu_recovery.defeat_control(ctx) is proof.control)
        if not moving:
            state=vars(ctx)
            original=(proof,ctx._defeat_exit,state.get("_last_click"),point,ctx.game,ctx.focus_epoch,
                      ctx.delivered,state.get("_return_intent"),state.get("case_entry"))
            began=time.monotonic()
            fresh=pixels()
            live=menu_recovery.defeat_button(fresh)
            if (fresh is proof.frame or ctx._watch.review_frame is not fresh or not _covers(live,point)
                    or menu_recovery.defeat_control(ctx) is not proof.control):
                raise NavChanged("战败页已变化或退出位置移动，未按下")
            ctx._entry_review=(*original,fresh,began)
            _fresh(ctx,proof.kind)
        return
    if proof.kind=="逐层返回":
        from modules.recovery import menu_recovery
        if proof.target is not None:
            _require(point==proof.target and ctx._menu_escape and ctx._menu_escape[4]=="旅馆详情")
        else:
            _require(point is None and not moving)
        fresh=pixels()
        if (fresh is proof.frame or not menu_recovery.verify_escape(ctx,fresh,fresh=True)
                or ctx._watch.review_frame is not fresh):
            raise NavChanged("退层前页面已变化，重新核实层级")
        if point is not None:
            from modules.hotel.hotel_checkout import back_button
            if not back_button(fresh,contains=point):
                raise NavChanged("原落点已不在返回图标内，重新定位")
        _fresh(ctx,proof.kind)
        return
    if proof.phase=="pass_back":
        # 核号与收尾都只能从同一页签按 Esc。用新帧复核整张列表，不能只比对左上角标题。
        from modules.daily_rewards import passbook
        _require(not moving and point is None and proof.kind=="侦探行令")
        current=pixels()
        _require(passbook.active(current)==passbook.active(proof.frame)
                 and passbook.returnable(passbook.panel(current),current))
        _fresh(ctx,proof.kind)
        return
    if isinstance(proof,_DailyProof):
        if not proof.bound(ctx) or point!=proof.target:
            raise RuntimeError("日常原页、同号原票或本次操作已变化，未点击")
        if not moving:
            fresh=pixels()
            if fresh is proof.frame or not proof.bound(ctx):
                raise RuntimeError("原操作缺少本次独立临按凭据，未点击")
            if proof.choice is not None:
                # 原页、行、选中态和免费资格由同一目标一次复核，补点沿用这张临按图。
                vision.require_frame(fresh)
                current=proof.choice.target_on(ctx,fresh)
                same=isinstance(current,vision.Label) and _retained(current,point)
            else:
                same=(_notice_at(fresh,point) if proof.phase=="pass_notice_close" else _estate_at(ctx,fresh,point))
            if not proof.bound(ctx):
                raise RuntimeError("复核时日常账号或原票已变，未点击")
            if not same:
                raise NavChanged("原点已移出同一日常控件，撤销未发请求")
            _fresh(ctx,proof.kind)
        return
    if proof.phase in _DAILY_ACTIONS:
        raise RuntimeError("缺少本次行录或地产专用凭据，未操作")
    if proof.kind=="行令切页":
        from modules.daily_rewards import passbook
        _require(point is not None and point==proof.target)
        if not moving:
            try:
                if not passbook.same_tab(ctx,pixels()):
                    raise NavChanged("行令切页前金圈或目标变化，未点击")
            except vision.ResourcePrompt:
                from modules.management.orchestration import feedback
                feedback.detail(ctx,"pass_notice")
                raise
        _fresh(ctx,proof.kind)
        return

    if proof.phase=="daily_claim":
        from modules.daily_rewards import chores
        _require(point is not None and ctx.claim_attempted)
        if not moving:
            _require(chores.same_reward(ctx,point))
            _fresh(ctx,proof.kind)
        return

    if proof.phase=="combat_tool":
        # 独立战斗工具在 observe 时已判过模式、角色与目标，只查本次开关及不可变意图。
        from modules.combat import combat_tool
        combat_tool.verify(ctx,proof.frame)
        if moving or point is not None or proof.kind!="实战" or ctx._watch.review_frame is not proof.frame:
            raise CombatChanged("独立战斗当前帧不符，等下一帧")
        return
    if proof.phase=="story_skip":
        from modules.management.tools import story_skip
        if (point!=proof.target or proof.kind not in ("跳过剧情","确认跳过剧情")
                or not story_skip.confirm(ctx,point,moving=moving,pixels=pixels)):
            raise NavChanged("按钮淡出或被遮挡，按新帧重读")
        _fresh(ctx,proof.kind)
        return
    if proof.phase=="coffee_card" and vars(ctx).get("_menu_mark") is not None:
        from modules.session.navigation import activity_marks
        _require(proof.control and proof.kind=="coffee_card" and point is not None)
        if not moving:
            if not activity_marks.coffee_cards_unchanged(proof.frame,pixels(),point):
                raise FrameUnclear("咖啡卡片正在变化，重新核实页面，未按下")
            _fresh(ctx,proof.kind)
        return
    if proof.phase=="affairs" and vars(ctx).get("_menu_mark") is not None:
        # 只在移动前批准落点。真正按下前重读棋盘标题和三个棋子，菜单淡入时只补图，不重复点击。
        from modules.session.navigation import activity_marks
        _require(proof.control and proof.kind=="affairs" and point is not None)
        if not moving:
            try:
                board=pixels()
            except RuntimeError as exc:
                # 只把截图器识别出的瞬时暗帧交给原地补读。焦点、急停、异常弹窗和设备失败照原路径处理。
                if not vision.dark_frame(exc):
                    raise
                raise FrameUnclear("城中动向仍在淡入，重新核实未按下的入口") from exc
            _require(activity_marks.affairs_bar(board,point=point))
            _fresh(ctx,proof.kind)
        return
    if vars(ctx).get("_menu_mark") is not None:
        from modules.session.navigation import activity_marks
        source,phase,mark=ctx._menu_mark
        _require(source is proof.frame and phase==proof.phase==proof.kind and phase in activity_marks.FIXED
                 and proof.control and proof.control.text==mark.text and point is not None)
        if not moving:
            fresh=pixels()
            if activity_marks.control_point(fresh,phase,mark)!=point:
                raise NavChanged("菜单入口已移开，撤销旧点并重新定位")
            _fresh(ctx,proof.kind)
        return
    if proof.phase in ("pass_experience","pass_items","stage_claim"):
        # 免费奖励也不能靠按钮轮廓或页面标题放行。实际按下前独立确认页签、上限、锁和原卡片。
        _require(point is not None and ctx.claim_attempted)
        if proof.phase=="stage_claim":
            bound=vars(ctx).get("_stage_reward")
            if (not bound or point!=(bound[4].x,bound[4].y) or bound[4].text!="领取"
                    or len(pending:=ctx.ledger.pending())!=1 or pending[0].name!="stages"):
                raise RuntimeError("阶段奖励的原领取点或登记已变化，未按下")
        if moving:
            return
        if proof.kind=="行令免费领取":
            request=(proof,vars(ctx).get("_pass_claim"),ctx._watch.pending_click(),ctx.game)
            began=time.monotonic()
        fresh=pixels()
        if proof.phase=="stage_claim":
            from modules.daily_rewards import stages
            page=vision.scan(fresh)
            if clicks.missed_retry(ctx,ctx._watch.pending_click()) and page.has("已获得","点击空白"):
                raise NavChanged("阶段奖励已经出现，撤销补点")
            page.safe()
            if _overlay(page):
                raise vision.ResourcePrompt("阶段目标上出现其他提示，未按领取")
            # 同列、同任务、同进度、同红点。字心有偏移时，reward_target 会在原落点双框重读“领取”。
            _require(bound is vars(ctx).get("_stage_reward") and stages.reward_target(ctx,page,fresh))
        else:
            from modules.daily_rewards import passbook
            _require(proof.kind=="行令免费领取" and point==proof.target and passbook.same_claim(ctx,fresh,point))
            ctx._pass_review=(*request,fresh,began)
        _fresh(ctx,proof.kind)
        return
    if (proof.phase in PAGE_CLICKS or proof.kind=="活动说明"
            or proof.phase=="battle" and proof.kind=="战斗设置"):
        _require(proof.control and point is not None)
        if not moving:
            original=vision.frame_page(proof.frame) if proof.kind=="活动说明" else None
            fresh=pixels()
            if proof.kind!="活动说明" and proof.phase not in ("revive","roam","vine_tip","vine_pass","vine_first",
                                    "vine_lesson_seal","vine_lesson_lager","vine_lesson_crown","vine_lesson_moon"):
                vision.require_frame(fresh)
            if proof.phase=="roam":
                _navigation_panel(fresh,proof.phase)
            began=time.monotonic() if proof.phase in ACTIVITY_TRAVEL else None
            page=vision.recognized(fresh)
            if began is not None:
                from modules.recovery import run_trace
                run_trace.event(ctx,"流程",{"具体阶段":"快速移动 · 悬停后新帧",
                    "检查结果":f"本帧识图 {(time.monotonic()-began)*1000:.1f} 毫秒"})
            if proof.phase=="roam":
                from modules.management.energy import energy
                page=energy.navigation(page)
            if (classify(ctx,page,fresh)!=proof.kind or proof.kind=="活动说明"
                    and not _same_intro(proof.phase,proof.frame,fresh,page,original=original)):
                raise NavChanged("原页面、说明正文或活动目标已变化，撤回旧落点")
            current=_page_button(ctx,page,fresh,proof.kind)
            if not current or current.text!=proof.control.text:
                raise NavChanged("原控件已改变，未按下，重新定位")
            if not _retained(current,point) and not (
                    proof.phase=="roam" and _roam_hit(current,point)):
                raise NavChanged("原控件已移动，未按下，重新定位")
            _fresh(ctx,proof.kind)
        return
    if proof.phase in ("bindings_scroll","lower","upper"):
        # 这三种滚轮落在列表内。设置标题及右栏模式是判页证据，不能要求滚轮落在字框中。
        from modules.session.navigation import field
        from modules.combat import combat
        _require(point is not None and proof.kind==proof.phase and ctx._watch.pending_click() is None)
        original=None
        if proof.phase=="bindings_scroll":
            _require(point==field.KEYBOARD_SCROLL)
        else:
            original=combat.mode_row(vision.recognized(proof.frame))
            _require(original and point==(520,original.y))
        if not moving:
            fresh=pixels()
            page=vision.clear_navigation(vision.recognized(fresh))
            current=field.target(page,proof.phase,fresh)
            _require(current)
            if proof.phase!="bindings_scroll" and not combat.same_mode_row(original,current):
                raise NavChanged("操作模式行变化，未滚动")
            _fresh(ctx,proof.kind)
        return
    if proof.phase=="bindings":
        from modules.session.navigation import field
        _require(proof.control and point is not None)
        if not moving:
            fresh=pixels()
            button=field.target(vision.recognized(fresh),proof.phase,fresh)
            if not button or not _retained(button,point):
                raise NavChanged("键鼠页签已变化，未点击")
            _fresh(ctx,proof.kind)
        return
    if proof.phase=="disconnect":
        # 断线与更新提示可能共用同一位置的确认按钮。悬停后再以新帧核实四行正文和错误码。
        from modules.session.navigation import field
        from modules.session.preflight import hot_update
        _require(proof.kind=="disconnect" and point is not None)
        if moving:
            return
        fresh=pixels()
        page=vision.scan(fresh)
        hot_update.check(page)
        button=field.target(page,"disconnect",fresh)
        # 错误码与整段原文由 field.target 验证。只能按实测确认文字，不能借用同位置的更新按钮。
        _require(button and proof.control and button.text==proof.control.text=="确认" and _covers(button,point))
        _fresh(ctx,proof.kind)
        return
    if proof.phase in ("monthly_claim","monthly_close"):
        from modules.daily_rewards import monthly
        if not moving:
            # 光标悬停后重新采样，前一页已消失时绝不点击同坐标的控件。
            _require(monthly.target(ctx,pixels())==point)
            _fresh(ctx,proof.kind)
        return
    if proof.phase=="case_exit":
        from modules.weekly import case_review
        _require(point is not None and point==proof.target==vars(ctx).get("_case_exit_point"))
        if not moving:
            _require(case_review.exit_point(ctx,pixels())==point)
        return
    if proof.phase in ("case_claim","refill_confirm"):
        if point is None or point!=proof.target:
            raise NavChanged("本次费用按钮已移位，未提交")
        if not moving:
            if _fixed_quote(ctx,pixels(),requested=point)!=point:
                raise NavChanged("临按时原点已不在费用按钮内，未提交")
            _fresh(ctx,proof.kind)
        return
    if proof.kind=="周本交互":
        from modules.weekly import case_review
        _require(point is None and not moving)
        latest=pixels()
        vision.require_frame(latest)
        # F 尚未发出。火光暂时遮字只撤销本帧，不终止整轮。最后再核对一遍交互栏唯一性。
        if not case_review.interaction(latest):
            raise SeekChanged("周本领奖提示有变化，未按 F")
        return
    if proof.kind=="周本退步":
        from modules.weekly import case_review
        _require(point is None and not moving and vars(ctx).get("_case_back") is proof.frame)
        latest=pixels()
        vision.require_frame(latest)
        if not case_review.close_view(ctx,latest):
            raise SeekChanged("已离开近景，取消退步")
        return
    if proof.kind in ("周本原地转镜","周本光环"):
        from modules.weekly import case_review
        _require(point is None)
        scanning=proof.kind=="周本原地转镜"
        if scanning:
            _require(moving and vars(ctx).get("_case_camera") is proof.frame)
        else:
            _require(isinstance(proof,_CaseRingProof))
        latest=pixels()
        vision.require_frame(latest)
        if moving:
            case_review.check_turn(ctx,latest,None if scanning else proof.marker)
            return
        # 前进仍须最新同一光环对准且交互栏为空，不能从停转信号获得走动资格。
        if not case_review._on_field(ctx,latest) or case_review.prompt(latest):
            raise SeekChanged("周本完成标志或交互栏变化，重新确认")
        marker=case_review.light(latest)
        if (not marker or not case_review._aligned(marker) or not case_review._near(proof.marker,marker)
                or case_review.possible_prompt(latest)):
            raise SeekChanged("周本光环或交互已变化，重读后再靠近")
        return
    if proof.kind=="周本结清返回":
        from modules.weekly import case_review
        _require(proof.phase=="material_enter" and point is None and not moving
                 and case_review.settled_exit_page(ctx,pixels()))
        _fresh(ctx,proof.kind)
        return
    if proof.kind=="周本备战":
        _require((proof.phase=="case_party" and point is not None
                  and point==proof.target==vars(ctx).get("_case_party_point"))
                 or (proof.phase=="case_party_back" and point is None and not moving))
        if not moving:
            _case_ready(ctx,pixels())
            _fresh(ctx,proof.kind)
        return
    if proof.phase=="enter" and moving:
        # 鼠标定位无点击，按下前再读动态的开始文字。
        return
    if vars(ctx).get("_tier_choice") is not None:
        # 只有选阶模块建立的临时记录能使用这个分支。移到左栏以后再次读当前选中行。
        _require(proof.phase in ("book_enter","hero_enter","gear_enter","material_enter")
                 and proof.kind=="历练选阶" and point is not None)
        if not moving:
            _choice_page(ctx,pixels(),point)
            _fresh(ctx,proof.kind)
        return
    if vars(ctx).get("_dungeon_entry") is not None:
        # 仅用于选好档位后的进入键。左侧手动选阶仍走原流程，切窗不能沿用当前按钮的相同外观。
        if (proof.phase not in ("book_enter","hero_enter","gear_enter","material_enter")
                or point is None or point!=vars(ctx).get("_dungeon_entry_point")
                or not position.inside(*point,ENTRY_BOX)):
            raise RuntimeError("原进本阶段或进入按钮落点不符，未进入历练")
        # panels._enter 已在这张原图上定位并绑定原点。移动不再反查同一文字，临按只读独立新帧。
        if ctx._dungeon_entry[0] is not proof.frame:
            raise NavChanged("原选阶图已失效，重新定位进入历练")
        if not moving:
            # 原帧负责选阶。临按独立重取并完整复核同关、同阶和同一按钮，各自按采集时刻计龄。
            # 原读数和复核各需约 3 秒，不把两次识别的时间都算到最新一张图上。
            state=vars(ctx)
            original=(proof,ctx._dungeon_entry,state.get("_last_click"),point,ctx.game,ctx.focus_epoch,
                      ctx.delivered,state.get("_case_request"),state.get("case_entry"))
            began=time.monotonic()
            latest=pixels()
            _confirm_dungeon(ctx,proof,point,latest)
            ctx._entry_review=(*original,latest,began)
            _fresh(ctx,proof.kind)
        return
    if proof.kind=="红藤查阅" or vars(ctx).get("_vine_panel_target") is not None:
        from modules.vine.strategy import level_panel
        mark=vars(ctx).get("_vine_panel_target")
        if (proof.kind!="红藤查阅" or not mark or point!=proof.target or not proof.control
                or mark.source is not proof.frame or mark.button is not proof.control):
            raise NavChanged("牌型查阅与当前牌桌不符")
        # 只在真正按下前复核独立新图。移动阶段重读整页会消耗原图时效，且不能给下次按下签发许可。
        if moving:
            return
        acquired=time.monotonic()
        fresh=pixels()
        actual=level_panel.target(ctx,fresh)
        if (fresh is proof.frame or not actual or not _covers(actual,point)
                or actual.text!=proof.control.text or mark is not vars(ctx).get("_vine_panel_target")):
            raise NavChanged("本手或查阅面板已改变，未操作")
        ctx._vine_panel_review=mark,fresh,acquired
        _fresh(ctx,proof.kind)
        return
    if proof.kind=="红藤倍速" or vars(ctx).get("_vine_speed_target") is not None:
        from modules.vine.strategy import vine_speed
        intent=vars(ctx).get("_vine_speed_target")
        if (proof.kind!="红藤倍速" or intent is None or proof.target!=point or not point
                or not proof.control or proof.control.text!="倍速"):
            raise NavChanged("红藤倍速未绑定当前控制器，未按下")
        if moving:
            return
        fresh=pixels()
        actual=vine_speed.prove_speed(ctx,fresh)
        if (fresh is proof.frame or not actual or actual.text!="倍速" or (actual.x,actual.y)!=point
                or not _covers(actual,point) or intent is not vars(ctx).get("_vine_speed_target")):
            raise NavChanged("原回合、速度或实际倍速区域已变化，未点击")
        _fresh(ctx,proof.kind)
        return
    if proof.phase in ("vine_exit","vine_leave_offer","vine_skip","vine_report","vine_finish"):
        from modules.session.navigation import field
        from modules.vine import geometry
        _require(not ctx._committing and not ctx._watch.held.active and proof.kind==proof.phase
                 and proof.control and point==(proof.control.x,proof.control.y))
        if not moving:
            # 先用同帧缓存保留胜负，取新图后不回扫旧页。
            if proof.phase=="vine_report":
                from modules.vine.strategy import vine_ui
                before=vine_ui.chart_title(vision.recognized(proof.frame))
            fresh=pixels()
            page=vision.recognized(fresh)
            if proof.phase=="vine_report":
                # 「点击空白处继续」在统计页淡入时向上浮动。点空白无需旧点压在新字框内。
                if page.blocking_notice():
                    raise vision.ResourcePrompt("统计页出现其他提示，未继续")
                state=vine_ui.chart_navigation(page)
                if not state or not before or before.text!=state[0]:
                    raise NavChanged("本局统计胜负或继续提示已变化，未翻页")
                if not vine_ui.same_control("vine_report",proof.control,state[1]):
                    raise NavChanged("统计页底部继续区域已变化，未翻页")
            else:
                if proof.phase=="vine_exit":
                    from modules.vine import vine_reward
                    button=vine_reward.exit_for(ctx,page,fresh)
                else:
                    button=field.target(page,proof.phase,fresh)
                if not button or button.text!=proof.control.text or not geometry.at_target(button,*point):
                    raise NavChanged("红藤结算层或左侧目标变化，未点击")
            _fresh(ctx,proof.kind)
        return
    if proof.kind in ("竞秘教学","竞秘入口") and point is not None:
        _require(proof.control)
        if not moving:
            before=_vine_step(vision.recognized(proof.frame),proof.frame,proof.kind)
            if not before:
                raise NavChanged("教学或入口原帧已失效，未按下")
            fresh=pixels()
            current=_vine_step(vision.recognized(fresh),fresh,proof.kind)
            if (not current or before[0]!=current[0] or not current[1]
                    or current[1].text!=proof.control.text or not _retained(current[1],point)):
                raise NavChanged("原教学、角色入口或关卡说明已变化，未按下")
            _fresh(ctx,proof.kind)
        return
    if proof.kind=="竞秘续局":
        from modules.vine.strategy import vine_ui
        _require(proof.phase=="vine_select" and proof.control and point is not None)
        if not moving:
            before=vine_ui.ongoing_room(vision.recognized(proof.frame),proof.frame)
            if not before:
                raise NavChanged("续局原角色、档位或进度未核实，未点击")
            fresh=pixels()
            now=vine_ui.ongoing_room(vision.recognized(fresh),fresh)
            if (not now or (before.chapter,before.selected,before.progress)!=
                    (now.chapter,now.selected,now.progress) or not vine_ui.same_observation("开始竞秘",proof.control,now.start)
                    or not _covers(now.start,point)):
                raise NavChanged("续局角色、档位、进度或按钮已变化，未点击")
            _fresh(ctx,proof.kind)
        return
    if proof.kind=="红藤回合导航":
        # 鼠标悬停不产生按下许可。真正按下前复核新画面，允许扫光换位，禁止透过确认框。
        mark=ctx._vine_turn_target
        source,expected,button=mark
        _require(source is proof.frame and proof.control is button and point==(button.x,button.y))
        if not moving:
            leaving=expected=="下一回合" and ctx.phase=="vine_shop"
            if leaving:
                game,epoch,sent=ctx.game,ctx.focus_epoch,ctx.delivered
                acquired=time.monotonic()
            try:
                fresh=pixels()
            except RuntimeError as exc:
                if not vision.dark_frame(exc):
                    raise
                raise NavChanged("回合过场暂时无图，未点击") from exc
            _vine_turn(ctx,fresh,expected,button)
            if leaving:
                ctx._vine_leave_review=mark,fresh,acquired,game,epoch,sent
            _fresh(ctx,proof.kind)
        return
    if proof.kind=="竞秘包厢":
        if not moving:
            from modules.vine.strategy import vine_ui
            chapter,control,selection=ctx._vine_room_target
            _require(control is proof.control)
            # 先用仍属于业务原帧的整页结果。读取临按新图后原页缓存会失效，不应再扫一遍旧画面。
            original=vine_ui.room(vision.recognized(proof.frame),proof.frame)
            if not original:
                raise NavChanged("竞秘包厢原帧未读全，撤回本次未发请求")
            fresh=pixels()
            vision.require_frame(fresh)
            page=vision.recognized(fresh)
            if page.blocking_notice():
                raise vision.ResourcePrompt("竞秘包厢收到其他提示，未按下")
            room=vine_ui.room(page,fresh)
            if not room:
                raise NavChanged("竞秘原页暂未读全，撤回本次未发请求")
            if (chapter and chapter!=room.chapter or original.chapter!=room.chapter
                    or original.progress!=room.progress or original.total!=room.total
                    or original.cleared!=room.cleared or original.available!=room.available
                    or room.selected>room.available or original.start.text!=room.start.text):
                raise RuntimeError("竞秘角色、可用行或原局进度已变化，未点击")
            if control.text.startswith("难度"):
                number=vine_ui.DIFFICULTIES.index(control.text[2:])+1
                if room.selected==number:
                    raise NavChanged("目标难度已经高亮，未重复点击")
                if (room.progress or original.selected!=room.selected or number!=vine_ui.wanted_room(selection,room)
                        or not _room_number_covers(room,number,point)):
                    raise NavChanged("包厢高亮或难度原点已变化，未切换")
                # 只把两帧都属于这一未选难度的内区交给输入看护。开始或续局绝不走此分支。
                a,b=_room_number_area(original,number),_room_number_area(room,number)
                _fresh(ctx,proof.kind)
                return fresh,(max(a[0],b[0]),max(a[1],b[1]),min(a[2],b[2]),min(a[3],b[3]))
            else:
                # 同一个高亮行也可能从开始变为继续，禁止使用另一类入口。
                if (original.selected!=room.selected or room.selected!=vine_ui.wanted_room(selection,room)
                        or control.text!=room.start.text):
                    raise RuntimeError("竞秘原档或开局类型已变化，未点击")
                if not vine_ui.same_control("开始竞秘",control,room.start):
                    raise NavChanged("原点已离开本次开始或继续按钮，未按下")
            _fresh(ctx,proof.kind)
        return
    if proof.phase=="travel_cancel":
        from modules.management.energy import travel_clock
        _require(proof.control and proof.control.text=="取消")
        if not moving:
            if point is None or point!=travel_clock.cancel_point(pixels(),requested=point):
                raise NavChanged("取消按钮已移动，未点击")
            _fresh(ctx,proof.kind)
        return
    if proof.phase=="travel_info":
        from modules.management.energy import travel_clock
        _require(proof.control and proof.control.text=="空闲行程")
        if not moving:
            if point is None or point!=travel_clock.icon_point(ctx,pixels(),requested=point):
                raise NavChanged("行程图标已变化，未点击")
            _fresh(ctx,proof.kind)
        return
    if proof.phase=="coffee_select":
        if not moving:
            from modules.coffee import barista,coffee_menu
            levels,selected,wanted=ctx._coffee_row
            fresh=pixels()
            vision.require_frame(fresh)
            # 目标行的亮度可随鼠标悬停改变。按当前列表重算同一行及锁位、星数与高亮，不比插画。
            _require(barista.menu_label(fresh) and barista.inspect_levels(fresh)==levels)
            if barista.highlighted(fresh,levels)!=selected:
                raise NavChanged("营业关卡高亮变化，重新读取原列表")
            if not coffee_menu.row_covers(fresh,wanted,point):
                raise NavChanged("本次营业目标行已移出原点，未选关")
            _fresh(ctx,proof.kind)
        return
    if proof.kind in ("咖啡选料","咖啡下一步"):
        from modules.coffee import coffee_recipe
        mark=vars(ctx).get("_coffee_choice")
        if (not mark or mark[0] is not proof.frame or mark[4]!=ctx.focus_epoch or point!=proof.target
                or (mark[3] is None)!=(proof.kind=="咖啡下一步")):
            raise OrderChanged("本杯或原订单步骤已变化，未点击")
        try:
            # 移动前和按下前各取一次新图。check_choice 在同一张图核原单、勾选、首客和计时状态。
            fresh=pixels()
            if (fresh is proof.frame or not coffee_recipe.check_choice(ctx,proof.frame,fresh,point)
                    or vars(ctx).get("_coffee_choice") is not mark):
                raise OrderChanged("原订单、工序或勾选已变化，未输入")
        except RuntimeError as exc:
            if vision.dark_frame(exc) or isinstance(exc,vision.TimedOverlay):
                raise OrderChanged("材料架被短暂遮挡，未点击") from exc
            raise
        _fresh(ctx,proof.kind)
        return
    if proof.kind in ("五杯后退出","每日营业确认"):
        if not moving:
            from modules.coffee import barista
            from modules.coffee import coffee_targets
            fresh=pixels()
            confirm=proof.kind=="每日营业确认"
            _require(barista.ending_allowed(ctx,"确认" if confirm else "退出"))
            view=coffee_targets.closing_page(fresh) if confirm else vision.scan(fresh).safe()
            _require(view and barista._same_exit(proof.control,barista._exit_button(view,confirm,frame=fresh),confirm))
            _fresh(ctx,proof.kind)
        return
    if proof.kind=="咖啡暂停":
        from modules.coffee import barista
        from modules.coffee import coffee_targets
        _require(point is None and not moving and barista.ending_allowed(ctx,"暂停"))
        fresh=pixels()
        counter=barista._counter(fresh)
        _require(vision.clear_frame(fresh) and counter and coffee_targets.streak(ctx,counter,fresh))
        _fresh(ctx,proof.kind)
        return
    if proof.phase=="coffee_recover":
        from modules.coffee import coffee_targets
        _require((proof.control is None)==(point is None) and (point is not None or not moving))
        if not moving:
            if not coffee_targets.check_recovery(ctx,pixels(),fresh=True):
                raise NavChanged("咖啡暂停状态已变化，重新核对原局")
            _fresh(ctx,proof.kind)
        return
    if proof.phase=="coffee_shop_exit":
        from modules.coffee import coffee_targets
        _require(proof.control and proof.control.text=="退出" and point is not None)
        if not moving:
            if coffee_targets.shop_exit(pixels(),point=point)!=point:
                raise NavChanged("离店问句或实测退出按钮已变化，重新核实原页")
            _fresh(ctx,proof.kind)
        return
    if proof.phase=="coffee_failure":
        from modules.coffee import coffee_targets
        _require(proof.control and proof.control.text=="退出" and point==(proof.control.x,proof.control.y))
        if proof.kind in ("旧局营业失败退出","旧局营业已领退出"):
            from modules.recovery import menu_recovery
            _require(not ctx._committing and not ctx._watch.held.active
                     and vars(ctx).get("_stranded_failure") is not None)
            if not moving:
                from modules.coffee import coffee_series
                fresh=pixels()
                _require(vars(ctx).get("_payment") is None and vars(ctx).get("coffee_ticket") is None)
                visible=menu_recovery.stranded_control(ctx,fresh)
                _require(visible is not None and proof.kind==ctx._stranded_failure[4]+"退出"
                         and coffee_series.same_return(proof.control,visible))
                _fresh(ctx,proof.kind)
            return
        _require(proof.kind=="营业失败退出" and vars(ctx).get("_stranded_failure") is None)
        if not moving:
            from modules.coffee import coffee_series
            fresh=pixels()
            _require(coffee_series.same_return(proof.control,_failed_coffee_exit(ctx,fresh),failed=True))
            _fresh(ctx,proof.kind)
        return
    if proof.phase=="coffee_report":
        if not moving:
            from modules.coffee import coffee_series
            if not coffee_series.same_return(proof.control,_coffee_return(ctx,pixels())):
                raise NavChanged("本笔到账页退出目标已变化，未点击")
            _fresh(ctx,proof.kind)
        return
    if proof.kind in ("确认本手","核实原店"):
        _require(point is not None and point==proof.target)
        if not moving:
            acquired=time.monotonic()
            fresh=pixels()
            if proof.kind=="确认本手":
                from modules.vine import vine
                if not vine.same_submission(ctx,fresh,point):
                    raise NavChanged("出牌前仍未核实本手，未提交")
            else:
                from modules.vine.strategy import market, vine_ui
                mark=ctx._vine_store
                try:
                    # 购买重核唯一货格、价签、图标和钱包；更换重核四格及更换价。扫光不替代或否决原单。
                    matches=(mark and mark[0] is ctx._frame and mark[3]==ctx.focus_epoch and mark[4]==ctx.delivered
                             and point==(mark[1].x,mark[1].y) and market.same_store(fresh,mark[2],point=point)
                             and mark is vars(ctx).get("_vine_store"))
                except vine_ui.Moving as error:
                    raise NavChanged("原店正在变化，未发送本次操作") from error
                if not matches:
                    raise NavChanged("货架、原价或知情者栏仍在变化，未发送本次操作")
                mark[2].capture=fresh,acquired
            _fresh(ctx,proof.kind)
        return
    if proof.kind=="手牌选择":
        if not moving:
            from modules.vine.strategy.submission import same_hand
            step=ctx._hand_step
            original=vars(ctx).get("_vine_hand_proof")
            source,cards,chosen,index=step
            # 移到新牌时可短暂倾斜。在同一次尚未发送的临按里等它稳定，不停车再移回同一格。
            # 每张补帧都重核回合、分数、次数、手牌和抬牌集合。出现明确变化立即撤销。
            accepted=False
            until=time.monotonic()+.38
            for turn in range(4):
                if turn:
                    if time.monotonic()>=until:
                        break
                    ctx.wait(.025)
                fresh=pixels()
                if (source is not proof.frame or fresh is source or not original or original[0] is not step
                        or not cards[index-1].get("press") or point!=(cards[index-1]["x"],cards[index-1]["y"])):
                    break
                # 边沁悬停只改变了当前卡的倾角。前面几帧只确认整手牌列，
                # 不在扭斜的中间图上重复遍历所有横边。末帧或下一轮重定位仍做完整搜索。
                current=same_hand(ctx,fresh,hovering=turn<3)
                if current is not None:
                    accepted=current
                    break
            if (not accepted or step is not vars(ctx).get("_hand_step")
                    or original is not vars(ctx).get("_vine_hand_proof")):
                raise NavChanged("原手、回合、已抬牌或实测点已变化，未选牌")
            _fresh(ctx,proof.kind)
        return
    if proof.kind=="快速移动":
        _require(point==proof.target)
        if not moving:
            fresh=pixels()
            # 相同的金色按钮也可能属于另一关。标题或按钮任一变化，必须在新帧上重读原名称及唯一落点。
            try:
                vision.require_frame(fresh)
            except vision.TimedOverlay as exc:
                raise FrameUnclear("快速移动暂时被遮挡，未按下") from exc
            from modules.session.navigation import panels
            from modules.dungeon.repeat import supplies
            source,page,stage=ctx._travel_read
            original=supplies.teleport(page,stage=stage)
            observed=panels.transfer_target(fresh,stage)
            _require(source is proof.frame and original and point==(original.x,original.y))
            if (not observed or original.text!=observed[1].text or original.text!="快速移动"
                    or not _on_label(fresh,observed[1],point,(1455,915,1790,1035))):
                raise TransferChanged("同名地图或快速移动按钮已变化，重新定位")
            _fresh(ctx,proof.kind)
        return
    if proof.kind=="局部导航":
        if not moving:
            fresh=pixels()
            _navigation_panel(fresh,proof.phase)
            # 设置标题在切换其他页签时仍然存在。Esc 也要重读本次操作模式，不能单看左上纹理。
            direct=_local_destination(fresh,proof.phase,point)
            if not direct:
                raise NavChanged("当前栏目或实际目标已变化，撤销本次操作，重新定位")
            _fresh(ctx,proof.kind)
            if point is not None:
                return fresh,direct
        return
    if proof.phase=="lesson_card":
        # target_for 已逐点核对原按钮。临按必须仍在同一页且同一按钮可用，不额外取帧。
        if not moving:
            fresh=pixels()
            if (fresh is proof.frame or not vision.same_lesson(proof.frame,fresh)
                    or not vision.lesson_covers(fresh,point)):
                raise LessonChanged("教学页或实际翻页按钮已变化，重新定位")
            _fresh(ctx,proof.kind)
        return
    if isinstance(proof,_PrecisionExit):
        from modules.combat import precision
        if moving or point is not None or not proof.bound(ctx):
            raise NavChanged("原返回步骤已撤销，未按 Esc")
        fresh=pixels()
        if not precision.same_exit(ctx,proof.frame,fresh) or not proof.bound(ctx):
            raise NavChanged("战斗设置页、简化模式或两项关闭状态已变化，未按 Esc")
        _fresh(ctx,proof.kind)
        return
    if proof.kind=="轮切设置":
        from modules.combat import precision
        if vars(ctx).get("_precision_exit") is not None:
            raise NavChanged("轮切设置已切换到返回步骤，撤销原滚轮或开关许可")
        switch=vars(ctx).get("_precision_target")
        if switch is not None:
            _require(switch[0] is proof.frame and point is not None and point==switch[3])
        else:
            # 设置滚轮是物理落点，不可借滚动许可切换选项。
            _require(point in (None,(940,743)))
        if not moving:
            fresh=pixels()
            vision.require_frame(fresh)
            if switch is not None:
                if not precision.same_switch(ctx,proof.frame,fresh,point):
                    raise NavChanged("轮切设置行或原选项已变化，未点击")
            else:
                if not precision.same_scroll(ctx,proof.frame,fresh):
                    raise NavChanged("轮切设置页、实测简化模式或本轮滚动凭据已变化，未滚动")
            _fresh(ctx,proof.kind)
        return
    if proof.phase in ("coffee_info_read","coffee_info_back"):
        # 说明页只滚轮或 Esc。标题笔画随动画变化时，同帧核实规则标题、正文段落与提示冲突。
        if not moving:
            _require(point==((953,561) if proof.phase=="coffee_info_read" else None))
            fresh=pixels()
            from modules.session.navigation import field
            page=vision.recognized(fresh)
            _require(field.target(page,proof.phase,fresh) and not page.blocking_notice())
            _fresh(ctx,proof.kind)
        return
    if proof.phase=="coffee_back":
        # 按本帧业务判据核对同一列表、模式和遮挡。规则与暂停层下也可见列表标题。
        _require(not moving and point is None and proof.kind=="coffee_back")
        from modules.session.navigation import field
        previous=field.target(vision.recognized(proof.frame),proof.phase,proof.frame)
        fresh=pixels()
        page=vision.recognized(fresh)
        current=field.target(page,proof.phase,fresh)
        _require(previous and current and previous.text==current.text and not page.blocking_notice())
        _fresh(ctx,proof.kind)
        return
    if proof.kind in ("行装返回","材料地图返回"):
        # 引导地图只允许未开通返回。行装轮查还允许从已开通的同名地图返回，两者均只发 Esc。
        _require(not moving and point is None and
                 proof.phase==("gear_back" if proof.kind=="行装返回" else "material_back"))
        fresh=pixels()
        vision.require_frame(fresh)
        expected=vars(ctx).get("_guidance_name")
        if any(vars(ctx).get(k) for k in ("_payment","cost_token","_reward_opened","_replay_stage")):
            raise NavChanged("上一操作仍待核对，未返回地图")
        if proof.phase=="gear_back" and ctx.task_id in ("gear_map","gear_survey") and not expected:
            from modules.dungeon import gear
            source=vars(ctx).get("_gear_read")
            _require(source and source[0] is proof.frame)
            original=gear.current_map(source[1],proof.frame)
            page=gear.map_page(fresh)
            current=gear.current_map(page,fresh)
            if (not original or not current or page.blocking_notice()
                    or page.has("点击空白","暂停中","确认","取消","是否")
                    or (original.name,original.ready)!=(current.name,current.ready)):
                raise NavChanged("行装轮查的同名详情或开通状态变化，未返回")
        else:
            from modules.session.navigation import panels
            page=panels.regions(fresh,"map")
            if not expected or page.blocking_notice() or panels._no_travel(page,fresh)!=expected:
                raise NavChanged("地图详情仍在变化，重新读原关卡")
        _fresh(ctx,proof.kind)
        return
    if proof.phase=="gear_catalog":
        # 行装与其他列表共用页眉。滚轮复核当前卡列，左键另核原卡和前往内区。
        if not moving:
            fresh=pixels()
            click=ctx._watch.pending_click()
            if point==(1137,520) and click is None and vars(ctx).get("_gear_card") is None:
                from modules.dungeon import gear
                _require(gear.cards(gear.list_page(fresh)))
                vision.clear_navigation(vision.sections(fresh,(position.expand((465,270,1455,858)),)))
                _fresh(ctx,proof.kind)
            else:
                from modules.dungeon import gear
                card=vars(ctx).get("_gear_card")
                if not click or click.point!=point or not card or point!=(card.x,card.y):
                    raise NavChanged("行装目标已变化，重新读同名卡片")
                # 业务双向匹配关名和本列前往，判断实际文字是否覆盖原点。不按列中心差额拒绝。
                if not gear.verify_card(fresh,card):
                    raise NavChanged("行装列表仍在移动，重新读同名卡片与本列前往")
                _fresh(ctx,proof.kind)
        return
    if proof.phase=="material_list":
        # 材料列表滚动时卡片边框会刚好围住中心，不能把战斗中的遮挡检测套用到列表。
        # 左栏和选中色带不随右侧列表翻动，逐格核对，不取新卡片的点击许可。
        if not moving:
            fresh=pixels()
            from modules.dungeon import material_cards
            # 材料滚轮由 panel=True 明确传入 None。移到滚轮中心的左键仍须核对本卡。
            click=ctx._watch.pending_click()
            if point is not None:
                # same_choice 重认同名栏目、选中状态与原目标，并分别限制左栏标题和卡内前往的落点内沿。
                choice=vars(ctx).get("_material_target")
                if not click or click.point!=point or not choice or not material_cards.same_choice(fresh,choice,point):
                    raise NavChanged("材料入口尚在滑动，重新识别同名分类或卡片")
                _fresh(ctx,proof.kind)
            elif click is not None or vars(ctx).get("_material_target") is not None:
                raise NavChanged("材料列表的点击与滚轮凭据冲突，未操作")
            else:
                page=material_cards.list_page(fresh,material_cards.POTENTIAL[-1])
                tab=material_cards.category(fresh,page,"潜质探索")
                _require(not page.blocking_notice() and tab and material_cards._active(fresh,tab) is True)
                _fresh(ctx,proof.kind)
        return
    if proof.phase=="party" and proof.kind=="主菜单":
        from modules.combat import lineup
        _require(point is not None and proof.control and proof.control.text=="搭档")
        if not moving:
            fresh=pixels()
            page=vision.clear_navigation(vision.recognized(fresh))
            if page.blocking_notice() or not _covers(lineup.party_button(page,fresh),point):
                raise NavChanged("搭档入口已移开，未点击")
            _fresh(ctx,proof.kind)
        return
    if proof.phase=="party_back":
        from modules.combat import lineup
        _require(point is None and not moving and proof.kind=="搭档返回")
        fresh=pixels()
        vision.require_frame(fresh)
        # 页脚未变不能证明仍是原队。业务按实读槽逐一比对，明确冲突与危险层继续上抛。
        if not lineup.same_active(ctx,proof.frame,fresh):
            raise NavChanged("搭档返回前未看清原队，撤回本次 Esc")
        _fresh(ctx,proof.kind)
        return
    if proof.phase in ("pause_settings","pause_resume","pause_return"):
        if moving:
            return
        try:
            current=pixels()
        except RuntimeError as exc:
            if proof.phase!="pause_settings" and vision.dark_frame(exc):
                raise CombatChanged("暂停页正在切换，未按下返回按钮") from exc
            raise
        if proof.phase=="pause_settings":
            page=vision.recognized(current).safe()
            button=page.only(("设置",),(1580,955,1720,1020))
            if (not page.has("暂停中") or page.has("取消","确认","是否") or page.blocking_notice()
                    or not _on_label(current,button,point,(1580,955,1720,1020))):
                raise NavChanged("暂停页的设置入口已变化，重新定位")
        else:
            from modules.combat import duel
            view=duel.pause_page(current) or vision.sections(current,duel.PAUSE_AREAS)
            phase,button=duel.resume_target(view)
            if (phase!=proof.phase or not proof.control or not button or proof.control.text!=button.text
                    or not _covers(button,point)):
                raise CombatChanged("暂停提示或实际落点已变化，重新核对返回战斗或继续")
        _fresh(ctx,proof.kind)
        return
    if proof.phase=="pause_practice":
        from modules.combat import duel
        _require(not point and not moving and duel.practice_ready(ctx,pixels()))
        return
    if proof.phase=="case_practice_leave":
        from modules.weekly import case_review
        _require(point is None and not moving and case_review.practice_exit_ready(ctx,pixels()))
        return
    if proof.kind=="靠近沙漏":
        _require(point is None and vision.exploration(pixels()))
        return
    if proof.phase=="gate_key":
        from modules.dungeon import gear
        _require(not point and not moving and proof.kind=="开启沙漏")
        if not gear.opening_text(pixels()):
            raise NavChanged("按下前沙漏提示已消失，未按 F")
        return
    if proof.phase=="practice_unpaid":
        action=ctx._watch.pending_click()
        if (not isinstance(proof,_PracticeProof) or action is not proof.click
                or not proof.request.current(ctx,action) or not time.monotonic()<proof.request.until):
            raise NavChanged("无奖励挑战的原请求已撤销或入场已到时，未按下")
        if not moving:
            from modules.session.navigation import panels
            if (not action or point is None or action.point!=point or not (clicks.unsent(ctx,action) or clicks.missed_retry(ctx,action))
                    or not action.restricted or ctx.paid or ctx.task_id not in ("hero","books","gear","sequence")
                    or vars(ctx).get("_payment") is not None or vars(ctx).get("cost_token") is not None):
                raise RuntimeError("无奖励挑战的原未发凭据已失效，未按下")
            if panels.practice_point(pixels(),point=point)!=point:
                raise NavChanged("无奖励面板或确认位置已变化，撤回未发请求")
            _fresh(ctx,proof.kind)
        return
    if proof.phase in ("refill_pick","refill_abort","refill_received"):
        if not moving:
            from modules.dungeon.repeat import refill
            live=refill.layer_control(ctx,pixels())
            if not live or live.text!=proof.control.text or not _covers(live,point):
                raise NavChanged("体力补充的当前页面或控件已变化，重新定位")
        return
    if proof.phase=="refill_cancel":
        if not moving:
            from modules.dungeon.repeat import refill
            fresh=pixels()
            button=refill.control(fresh)
            if button and not _covers(button,point):
                raise NavChanged("补充预览取消键已移开，未点击")
            _require(_covers(button,point))
        return
    if proof.phase=="refill_open":
        # 只确认同一处 240 上限的精力读数，忽略角色与菜单动画。
        if not moving:
            from modules.management.energy import energy
            fresh=pixels()
            current=energy.followup(fresh)
            actual=energy.refill_point(fresh,requested=point)
            if actual is not None and point!=actual:
                raise NavChanged("本次补充入口已离开原点，重新核实精力栏")
            _require(current is not None and point is not None and actual==point)
            # 这里本来就会再读一次。把左键前的最新值交给补充计划，避免跨自然恢复临界点多用一瓶。
            ctx._refill_opening=(ctx.game,ctx.frame_epoch,current)
        return
    # 普通导航按当前操作核页。页眉透过其他面板时不能沿用原动作。
    if proof.phase in STATIONARY and proof.phase!="book_exit":
        if moving:
            return
        if point or proof.phase.endswith("_back") or proof.phase in ("menu","todo","back"):
            fresh=pixels()
            if proof.phase in ("vine_room_back","vine_lobby_back"):
                _require(point is None and classify(ctx,vision.recognized(fresh),fresh)==proof.phase)
                return
            if proof.phase=="dismiss":
                _gift_page(ctx,fresh,vision.recognized(fresh),point)
                _fresh(ctx,proof.kind)
                return
            if proof.phase in ("mail_claim","mail_back"):
                from modules.daily_rewards import chores
                from modules.session.navigation import field
                try:
                    current=chores._safe(chores.mail_page(fresh,expected=True,ctx=ctx))
                    _require(current.mail())
                    if proof.phase=="mail_back":
                        _require(field.target(current,"mail_back",fresh))
                    else:
                        _same_mail_claim(ctx,point,current,fresh)
                        _fresh(ctx,proof.kind)
                except (vision.TimedOverlay,chores._Fading) as exc:
                    raise FrameUnclear("邮箱按钮正在变化，重新核对原处") from exc
                return
            if proof.phase in ("agenda","training","settings","hero_list","gear_list","hero_card","supplies"):
                _navigation_panel(fresh,proof.phase)
                if not _local_destination(fresh,proof.phase,point):
                    raise NavChanged("原菜单目标已经变化，重新定位")
                _fresh(ctx,proof.kind)
                return
            if point is not None:
                _confirm_link(ctx,proof,point,fresh)
                _fresh(ctx,proof.kind)
                return
            # 新取帧还没有整页缓存。require_frame 本身不做识别，不能用透出的页眉代替本页或弹窗核对。
            if proof.phase in vision.NAVIGATION:
                page=vision.recognized(fresh)
                _require(classify(ctx,page,fresh)==proof.kind)
                _fresh(ctx,proof.kind)
                return
    if proof.phase in ("book_exit","book_again"):
        # 左退出与右再战必须按本次同名实测按钮。新帧重核成功页和剩余计划，而非只比较旧裁框。
        from modules.dungeon.repeat import supplies
        _require(proof.control and point is not None)
        if not moving:
            fresh=pixels()
            page=supplies.result_page(fresh,expanded=True)
            current=supplies.result_button(fresh,page,proof.phase)
            if (page.blocking_notice() or classify(ctx,page,fresh)!=proof.kind or not current
                    or current.text!=proof.control.text or not current.bounds):
                raise FrameUnclear("历练成功页或对应退出、再战按钮尚未核实，未按下")
            if not _covers(current,point):
                raise NavChanged("同一成功页的原按钮已移离旧点，撤销未发请求")
            _fresh(ctx,proof.kind)
        return
    if proof.phase in ("reward_select","reward_claim"):
        from modules.dungeon.repeat import supplies
        if moving:
            return
        original=supplies.selected_amount(proof.frame)
        if not original:
            raise FrameUnclear("奖励原帧缺少选中行，未按下")
        fresh=pixels()
        # 先重读原页，再按本帧完整两行、实价、余额、选中态与原预算核对。只重读，不连点。
        # 同一张独立临按图查验中屏遮挡，不能只在两个价签的窄行中查找额外控件。
        panel=supplies.checked_quote(ctx,vision.recognized(fresh),fresh).safe()
        if panel.blocking_notice():
            raise vision.ResourcePrompt("原奖励页面上还有其他提示，未按下")
        amount=ctx.reward_option[1] if proof.phase=="reward_select" else ctx._payment.cost
        chosen=supplies.selected_amount(fresh)
        if chosen and chosen!=original:
            raise RuntimeError("奖励选中份数已变，未继续操作")
        if not chosen or chosen!=original or not supplies.recheck_offer(ctx,proof.frame,fresh):
            raise FrameUnclear("原奖励行、份数或实价尚未复核，未按下")
        # 旧点仍在当前目标内才允许补选，不能使用旧行的新中心为另一处点击授权。
        from modules.dungeon.repeat import offer
        current=offer.read(fresh).button(amount)
        if current and not _retained(current,point):
            raise NavChanged("原报价按钮已离开实际落点，撤回本次未发请求")
        _require(current is not None and point is not None)
        _fresh(ctx,proof.kind)
        return
    if proof.phase=="vine_chapter" or proof.kind=="红藤大厅挑战":
        # 上一角色和阿芙的挑战键位置相同。实际按下前再看角色本身，不能仅凭按钮轮廓通过。
        # 移动前已有原帧证明。独立临按图和角色订单只在真正申请左键时核实。
        if moving:
            return
        fresh=pixels()
        vision.require_frame(fresh)
        if _vine_lobby(ctx,vision.recognized(fresh),fresh)!=proof.kind:
            raise NavChanged("大厅目标变化，未点击")
    elif proof.phase=="enter":
        _require(proof.kind=="enter")
        _confirm_enter(ctx,pixels(),point)
    elif proof.phase in ("coffee_walk","coffee_open","vine_walk","vine_open"):
        # 活动只允许键盘单步，必须仍为原动作。不能由通用按钮的局部轮廓替代最后的活动复核。
        _require(not moving and point is None and proof.kind==proof.phase)
        fresh=pixels()
        _require(classify(ctx,vision.recognized(fresh),fresh)==proof.phase)
    elif proof.kind=="材料沙漏前进":
        _require(not moving and point is None and proof.phase=="book_walk")
        _book_motion(ctx,proof.frame,pixels())
    elif proof.phase in ("hero_walk","hero_open"):
        # 只针对键盘的单一步骤。两张整页都必须肯定是同一动作，最后再确认场景动态变化未替换交互。
        _require(not moving and point is None and proof.kind==proof.phase)
        fresh=pixels()
        page=vision.scan(fresh)
        _require(classify(ctx,page,fresh)==proof.phase)
        latest=pixels()
        try:
            _confirm_hero_gate(proof.phase,page,fresh,latest)
        except FrameUnclear as exc:
            # 尚未向系统发键，返回原沙漏重新区分前进与交互，不能沿用本帧的键。
            raise NavChanged("临按前交互已变化，重新观察原沙漏") from exc
    elif proof.phase=="seek":
        try:
            _confirm_seek(proof,pixels(),point,moving)
        except vision.TimedOverlay as exc:
            raise SeekChanged("奖励点暂时遮挡，取消旧方向") from exc
    elif proof.kind=="计时制作":
        _require(_brew(ctx,pixels()))
    else:
        # 实测点重新匹配本次操作。没有实际按钮证据时，页面相同也不能授予点击。
        # 鼠标移动不触发动作，不在此处再次扫描页面。费用与教学保留各自的实价或图层确认。
        if moving:
            return
        fresh=pixels()
        if proof.target is not None:
            button=_paid(ctx,vision.recognized(fresh),fresh,requested=point)
            if button!=proof.target:
                raise NavChanged("原报价按钮已移位，撤销本次未发操作")
        elif proof.control is not None:
            current=_guided(ctx,vision.recognized(fresh),fresh)
            # 说明已在 _guided 对实读按钮执行 same_control，返回绑定主题的原落点。交易仍核原格。
            if proof.phase=="vine_tutorial" and current and current.text==proof.control.text:
                if not _retained(current,point):
                    raise NavChanged("同一教学商品已移位，撤销未发请求，重新核实原格")
            else:
                _require(current is proof.control if proof.phase=="vine_guide"
                         else current and current.text==proof.control.text and _retained(current,point))
        elif point is not None:
            _confirm_link(ctx,proof,point,fresh)
        else:
            # 无鼠标落点的按键仍须重认原动作。
            _require(classify(ctx,vision.recognized(fresh),fresh)==proof.kind)
    _fresh(ctx,proof.kind)
