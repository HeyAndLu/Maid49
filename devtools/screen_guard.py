"""动作前最后一道画面检查。只接受已实现的界面或同帧有效的战斗判定，不能用截图时间代替识别。"""
from dataclasses import dataclass
import time

import cv2
import numpy as np

import vision
from devtools import receipts


# 普通页面沿用控制器五秒上限。战斗根据决策与采集延迟调整，计时咖啡单独处理。
MAX_AGE=5.
FIGHT_AGE=.19
TIMED_AGE=.25
PAID=frozenset(("coffee_start","coffee_claim","reward_claim","case_claim","vine_balance","refill_confirm"))
COMBAT=frozenset(("battle","hero_fight","gear_fight"))
# 这些点击已由业务模块给出唯一页面和文字落点。背景动画变化时仍可重新定位同一个按钮。
LINKS=frozenset(("book_exit","hero_list","gear_list","hero_card","hero_travel","roam"))
# 仅普通菜单和免费领取。计时战斗、付费、移动等操作仍各自读取需要的局部状态。
STATIONARY=vision.NAVIGATION | LINKS | {"daily_claim","mail_claim","estate_claim","estate_assist",
    "estate_dispatch","dismiss",
    "books","supplies","book_enter","hero_enter","material_enter","gear_enter","teleport","gear_map","material_list"}

# 只对无费用、未按下的静态导航重建证明。没有旧按钮的业务、月卡、按住拖动、实时动作由各自流程复查。
RECHECKABLE=vision.NAVIGATION | {"refill_cancel","travel_cancel","travel_info","refill_open","bindings_back"}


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


def renewable(ctx):
    """给定原控制器，判断能否撤回未送出的导航，用新画面重新核实。这里不授予输入许可。"""
    state=vars(ctx)
    return ((ctx.phase in RECHECKABLE or pending_transfer(ctx)) and _navigation_clear(ctx)
            and not ctx.stop.is_set() and ctx._frame is not None and ctx._watch is not None
            and ctx._watch.held is not None and not ctx._watch.held.active
            and all(state.get(k) is None for k in ("_payment","cost_token","_monthly","_combat","_brewing",
                                                    "_tier_choice","_vine_turn_target","_vine_room_target")))


def entering(ctx):
    """已登录标题和断线返回各自有一条限次重读路径。仅检查上下文，不据此点击。"""
    return bool(ctx.phase=="enter" and ("_reentry_epoch" in vars(ctx) or vars(ctx).get("_city_series")
                or ctx.task_id=="preflight" and "_title_cursor" in vars(ctx)))


class OrderChanged(RuntimeError):
    """按下之前发现咖啡订单移位。丢弃旧证据，只重读页面，不重复已经发出的动作。"""


class BrewMoving(OrderChanged):
    """计时指针偏离或刻度短暂模糊。只在按键尚未发出时丢弃证据，回到当前步骤重读。"""


class CombatChanged(RuntimeError):
    """战斗已建立但按下前目标消失。只撤销未发出的动作，下一帧交回原战斗识别器。"""


class SeekChanged(RuntimeError):
    """寻路标记在输入前消失或换位。撤销本次移动意图，交回已有双帧定位循环。"""


class SeekRefocus(SeekChanged):
    """尚未移动就被切窗或人工按键打断，本次不占用定位偏移次数。"""


@dataclass(frozen=True,eq=False)
class Proof:
    """本次动作绑定的阶段、具体帧、类型以及实际识别出的唯一落点或空值。"""
    phase:str
    frame:np.ndarray
    kind:str
    target:tuple|None=None
    # 局内教学和说明单独约束文字与位置，不允许拿它们替代精力或行程的消费目标。
    control:vision.Label|None=None


class NavChanged(CombatChanged):
    """导航尚未按下时目标变化，仅允许重新定位原按钮。"""


class TransferChanged(NavChanged):
    """地图快速移动尚未按下，交还给同一关卡重新读取名称、按钮和本帧落点。"""


class TitleChanged(NavChanged):
    """登录后的标题在按下前发生变化。沿用导航撤销流程，丢弃本帧和按下许可。"""

    def __init__(self,message,*,button=False):
        """保留变化原因。button 表示已看见开始按钮，此后即使渐暗也不能改为点击空白标题。"""
        super().__init__(message)
        self.button=button


class CounterChanged(NavChanged):
    """只在到达咖啡柜台或红藤牌桌且尚未发键时使用。原活动可重新定位，不能重放已发输入。"""


class LessonChanged(CombatChanged):
    """教学翻页动画或人工协同使旧按钮失效。仅用于丢弃本次未发点击。"""


class FrameUnclear(RuntimeError):
    """当前帧没有证明预期控件。只有按下前的同目标复查可以短暂补读，不能代替授权或输入。"""


def _require(value):
    """缺少任一必要条件就拒绝该帧。保留独立类型供尚未发出输入的同目标复查。"""
    if not value:
        raise FrameUnclear("未核实当前操作界面或动作已过期")


def _paid(ctx,page,frame):
    """费用确认页必须和本次未消费的点击授权、同账号凭据和当前画面再次吻合。"""
    if ctx.phase=="coffee_start":
        # 峰值页的规则介绍含兑换字样。沿用开局列表对该固定说明行的识别，保留弹窗与按钮提示。
        import barista
        page=barista.menu_page(page,frame)
    page.safe()
    # 历练确认面板本身有一条固定的“请确认是否领取”。仅排除这一个原位、唯一的说明，
    # 仍把原页交给单价与余额验证，覆盖在上面的同名或额外确认按钮不会被豁免。
    message=page.only(("可消耗精力领取对应奖励，请确认是否领取",),(605,342,945,406)) if ctx.phase=="reward_claim" else None
    checked=vision.Page(tuple(t for t in page.labels if t is not message)) if message else page
    _require(not _overlay(checked))
    token=vars(ctx).get("_payment")
    # 尚未按下的历练和营业费用先用本轮报价核对屏幕。实际按下前由输入看护同步登记。
    quoted=ctx.phase in ("reward_claim","coffee_start") and vars(ctx).get("_reward_quote") is token
    _require(ctx.paid and isinstance(token,receipts.Ticket) and token.owner and ctx.ledger.owner==token.owner
             and (quoted or token in ctx.ledger.pending()) and not vars(ctx).get("_sent"))
    if ctx.phase=="coffee_claim":
        from devtools import coffee_targets
        return coffee_targets.confirm_offer(ctx,page,frame)
    if ctx.phase=="coffee_start":
        from devtools import daily_coffee
        _require(token.name in receipts.COFFEE and token is vars(ctx).get("coffee_ticket"))
        _require(daily_coffee.check(ctx,token) if ctx.task_id=="daily_plan" else token.name==ctx.task_id)
        mode=next(key for key,value in barista._TOPICS.items() if value==token.name)
        try:
            shot=barista._listing(page,frame,mode)
        except barista.ListingMoving as exc:
            raise FrameUnclear("咖啡列表有缺字，未发送开局") from exc
        if shot.quote is None:
            raise FrameUnclear("营业报价尚未复核，未按开局")
        # 本轮选中的列表同时绑定解锁星级。自动推关在核价后变成已有星，即使同价同关也要停止。
        original=vars(ctx).get("_coffee_listing")
        if not isinstance(original,barista._Listing) or not original.agrees(shot):
            raise RuntimeError("营业档位、星数或已有报价发生变化，未按开局")
        _require(shot.quote==(token.cost,token.before) and shot.button and
                 (token.level is None if mode=="peak" else shot.selected is not None and shot.selected+1==token.level))
        button=shot.button
    elif ctx.phase=="vine_balance":
        from devtools import vine_reward
        _require(token.name in receipts.VINE_COSTS)
        button=vine_reward.offer(page,frame,token.cost)
        _require(button and vine_reward.balance(frame)==token.before)
    else:
        from devtools import supplies
        _require(token.name in receipts.PAID and token.cost in (30,60))
        # 复用单选圆点、两行价格、按钮及余额检测。此时配额已置为待核对，不能再次调用 begin。
        result=supplies.confirmed_reward(page,frame,token.before,token.cost)
        _require(result and result[0].text=="领取奖励" and result[1]==token.before)
        button=result[0]
    return button.x,button.y


def refresh_quote(ctx,point):
    """对已核号但尚未登记且未按下的报价重新读图。只比较原票与原位置，不生成新报价或重发消费。"""
    token=vars(ctx).get("_reward_quote")
    if (not isinstance(token,receipts.Ticket) or token is not vars(ctx).get("_payment")
            or vars(ctx).get("_sent") is not False or ctx._committing or ctx._watch.held.active
            or token in ctx.ledger.pending() or token.owner!=ctx.energy_session.key or token.owner!=ctx.ledger.owner
            or ctx.focus_epoch!=vars(ctx).get("_quote_epoch") or ctx.focus_pending.is_set()):
        raise RuntimeError("报价已变或本次费用可能已经发出，没有重复提交")
    epoch=ctx.focus_epoch
    def matches(frame):
        """当前双帧必须与同一张票在同一前台代次下逐项吻合。短暂缺字不采信，明确的费用冲突直接拒绝。"""
        if (ctx.focus_epoch!=epoch or ctx.frame_epoch!=epoch or vars(ctx).get("_reward_quote") is not token
                or token is not vars(ctx).get("_payment") or vars(ctx).get("_sent") is not False):
            raise RuntimeError("报价后前台或发送状态已变，不重复提交")
        if ctx.phase=="case_claim":
            from devtools import case_review
            return True if case_review.claim_point(ctx,frame)==point else None
        if ctx.phase=="refill_confirm":
            from devtools import refill
            return True if point==refill.CONFIRM and refill.permitted(ctx,frame) else None
        if ctx.phase not in ("reward_claim","coffee_start"):
            raise RuntimeError("当前步骤不能重新核对该报价")
        try:
            target=_paid(ctx,vision.recognized(frame),frame)
        except FrameUnclear:
            return None
        return True if target==point else None
    if not vision.steady_value(ctx,matches):
        raise RuntimeError("多次未确认原报价与同一按钮，没有重复提交")
    receipts.check_day(ctx,token)


def _overlay(page):
    """专用确认页先核对明确的业务提示，其他页面共用中心弹窗的否决检查。"""
    return page.blocking_notice()


GUIDED={"vine_guide":"包厢教学说明","vine_tutorial":"教学线索","reward_select":"选择奖励份数"}


def _guided(ctx,page,frame):
    """核实只允许点选指定位置的动作。选项与真正扣费按钮使用独立的凭据。"""
    page.check_update()
    if ctx.phase=="reward_select":
        from devtools import supplies
        button=supplies.option(ctx,page,frame)
        _require(button)
        return button
    from engine import tutorial,vine_ui
    _require(not _overlay(page))
    if ctx.phase=="vine_guide":
        # 发牌后教学可能连播。同位置的“确定”不能用于另一个主题，普通确认框也不能借此分支放行。
        expected=vars(ctx).get("_vine_guide_expected")
        _require(ctx.task_id=="vine" and expected and expected[0] in vine_ui.GUIDES)
        button=vine_ui.guide(page,frame)
        if not button or vine_ui.guide_topic(page)!=expected[0] or not expected[1].near(button):
            raise NavChanged("红藤教学发生变化，未点击")
        # 只允许两次核实过的原落点，不让第三帧的轻微偏移替换已经绑定的坐标。
        return expected[1]
    else:
        # 不通过普通商店的宽泛标题放行购买，逐项复用原版价格、图标、位置、顺序和总额度。
        permit=vars(ctx).get("_lesson")
        item=tutorial.prompt(page)
        _require(isinstance(permit,tutorial.Clues) and permit.enabled and item in tutorial.ORDER
                 and permit.pending==item and tutorial.ORDER.index(item)>permit.last
                 and 0<=permit.spent<=tutorial.CAP-int(vine_ui.LESSON_ITEMS[item][1]))
        button=vine_ui.lesson_item(page,frame,item)
    _require(button)
    return button


def _cards(page,frame,phase):
    """复用牌局已有的回合、牌桌、商店和包厢锚点；购买标签仅允许出现在局内商店的固定位置。"""
    import vine
    from engine import vine_ui
    # 教学说明出现后不会沿用被盖住的普通牌桌。只有独立的已核对引导状态能处理它。
    if vine_ui.guide_topic(page):
        return None
    if phase=="vine_exit" and page.vine_result() and page.has("退出","重新挑战"):
        return "牌局退出"
    if vine_ui.shop_heading(page):
        from engine import table_fields
        normalized=vine_ui.shop_labels(page,frame)
        if vine_ui.shop_transition(normalized):
            return None
        vine_ui.shop_content(normalized).safe()
        if (not page.has("充值","支付","领取奖励","空闲行程")
                and normalized.exact(("桌边服务",),(435,206,590,287))
                and normalized.exact(("下一回合",),table_fields.NEXT_ROUND)):
            return "桌边服务"
    if phase=="vine_select" and vine_ui.room_title(page) and page.has("当前进度","继续游戏"):
        return "竞秘续局" if vine_ui.ongoing_room(page,frame) else None
    if (page.has("竞秘规则","红藤秘弈","红藤秘奔","开始竞秘") or vine_ui.lobby_title(page)
            or vine_ui.room_title(page) or page.only(("秘密交易",),(105,940,235,1015))):
        if vine_ui.room(page,frame) or vine_ui.opponent(vine_ui.lobby_page(page,frame),frame):
            return "竞秘入口"
        # 入口缺少关卡页或大厅原位标记时不得按旧式三档文字放行，等待当前角色和完整列表。
    if phase in ("vine","vine_hand","vine_submit","vine_score") and (vine_ui.lesson(page) or vine_ui.directed(page,frame)):
        return "竞秘教学"
    if page.has("回合","对手得分","出牌","弃牌","胜利奖励","竞秘成功","竞秘失败","红藤尽头","结算"):
        if vine_ui.final_choice(page) or vine_ui.report(page):
            return "竞秘结算"
        kind,_=vine.decision(page)
        if kind not in ("等待","结算"):
            return kind
        if page.has("出牌") and page.has("弃牌") and page.has("知情者","回合","对手得分"):
            return "牌桌"
    return None


def _vine_lobby(ctx,page,frame):
    """按 ctx 的原角色、目标和按钮复核同一页 page 与帧 frame。只返回大厅动作类型，不能签发开局或消费。"""
    from devtools import activities,vine_series
    order=vars(ctx).get("vine_lobby_order")
    _require(ctx.task_id in ("vine","vine_preview") and order)
    current,target,button=order
    _require(current in vine_series.DECKS and target in vine_series.DECKS)
    # 风险提示直接交回正式保护。仅未按下之前的角色、解锁状态和入口动画允许原地重读。
    if page.safe().blocking_notice() or page.has("是否","取消","放弃","消耗","退出","领取","结算","确认"):
        raise RuntimeError("红藤出现未确认的弹窗")
    if ctx.phase=="vine_chapter":
        _require(current!=target)
        # 切卡前不仅要认得原编号，还须仍能证明原大厅的挑战或已锁条件，防止把半张动画当作可选卡。
        source=activities._view("vine",page,frame,chapter=current)
        if (not source or source.tag not in ("牌组挑战","角色条件")
                or source.selected!=current or source.by_columns):
            raise NavChanged("原角色尚未稳定，未点击")
        try:
            step=vine_series.next_card(page,frame,target,inspect=ctx.task_id=="vine_preview")
        except vine_series.LockedRole as error:
            # 在按下前才看见锁，取消动作，让大厅按最新卡片报告锁定原因。
            raise NavChanged("目标卡出现锁，未点击") from error
        if not step or step[0]!=current or step[2]!=target or not button.near(step[1]):
            raise NavChanged("角色、目标卡或解锁进度变化，未点击")
        return f"竞秘角色{button.x}"
    _require(ctx.phase=="vine_intro" and current==target and button.text=="挑战")
    item=activities._view("vine",page,frame,chapter=target)
    if not item or item.tag!="牌组挑战" or item.selected!=target or not button.near(item.button):
        raise NavChanged("已展开角色或挑战入口变化，未点击")
    return "红藤大厅挑战"


def classify(ctx,page,frame):
    """按当前任务阶段和整页证据分类。无正向依据时抛错，不从通用确认或残留背景恢复。"""
    from devtools import field,recovery
    phase=ctx.phase
    page.check_update()
    # 历史记录仍能显示旧版的重启阶段，但本版不给该阶段或游戏启动器任何操作权限。
    import desktop
    _require(type(ctx.game) is desktop.Game and phase in recovery.STAGES and phase not in ("other","update_restart","field_tab"))
    if phase in GUIDED:
        _guided(ctx,page,frame)
        return GUIDED[phase]
    if phase in PAID:
        _paid(ctx,page,frame)
        return "消费确认"
    if phase in ("estate_claim","estate_assist","estate_dispatch","assist_close","estate_back"):
        from devtools import estate
        _require(not _overlay(page))
        if phase in ("estate_dispatch","assist_close"):
            _require(estate.current_report(ctx,page,frame))
            return "协助报告" if phase=="estate_dispatch" else "关闭协助报告"
        info=estate.read(page,frame)
        _require(info and (phase=="estate_back" or (info.assist if phase=="estate_assist" else info.ready)))
        return phase
    if phase=="vine_chapter" or phase=="vine_intro" and vars(ctx).get("vine_lobby_order") is not None:
        return _vine_lobby(ctx,page,frame)
    if phase in ("disconnect","enter","vine_leave_offer","vine_finish","vine_skip","vine_report","vine_exit"):
        if phase=="enter" and "_title_cursor" in vars(ctx):
            if vars(ctx).get("_title_wake") is not None:
                if not field.title_wake_allowed(ctx,page,frame):
                    # 移动前的新帧也会碰上标题动画。只撤回本次未按下的许可，原来的双帧入口负责重新判定。
                    _require(not field.title_blocked(page))
                    raise TitleChanged("移动前标题或菜单未齐，尚未按下")
            elif not field.target(page,phase,frame):
                _require(not field.title_blocked(page))
                raise TitleChanged("开始按钮正在渐变，尚未按下",button=True)
            return phase
        # 已知错误码和专用确认必须由旧模块精确识别，不能让任意同名的「确定」通过。
        _require(field.target(page,phase,frame))
        return phase
    if phase in ("coffee_intro","peak_intro","coffee_back","coffee_select","peak_select"):
        # 入口与最终按下共享峰值说明过滤，避免返回时又把右栏的固定说明当交易。
        import barista
        page=barista.menu_page(page,frame)
    if phase in ("coffee_intro","peak_intro","vine_intro"):
        from devtools import activities
        page.safe()
        item=activities._view(phase.split("_")[0],page,frame)
        _require(item and item.button and not page.has("重新登录","是否","取消","放弃","充值","支付","使用道具"))
        return "活动说明"
    if phase=="coffee_report":
        from devtools import coffee_series
        from devtools import daily_coffee
        _require((ctx.task_id in ("coffee","fast","peak") or daily_coffee.active(ctx)) and coffee_series.return_button(page))
        return "营业返回列表"
    if phase=="coffee_end" and page.has("结束经营","退出经营"):
        import barista
        _require(barista._exit_button(page,page.has("结束经营")))
        return "营业结束"
    if phase=="revive":
        # 1080p 战败页的固定培养建议标题就是“提示”。仅排除已核实四个培养入口和复苏的原位标题。
        _require(recovery.revive_button(page))
        # 提示是装饰标题，无须满足点击阈值，但同位置或异处多一条提示仍当作叠加信息。
        titles=[t for t in page.labels if t.text=="提示" and 913<=t.x<=1008 and 286<=t.y<=332]
        hint=titles[0] if len(titles)==1 else None
        _require(not _overlay(vision.Page(tuple(t for t in page.labels if t is not hint))))
        return phase
    _require(not _overlay(page))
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
        from devtools import passbook
        if phase=="pass_back":
            _require(passbook.returnable(page,frame))
            return "侦探行令"
        if page.only(("侦探行令",),(99,25,219,65)):
            _require(passbook.read(page,frame))
            return "侦探行令"
    if phase in ("stage_claim","stage_back"):
        from devtools import stages
        _require(stages.read(page,frame))
        return "阶段计划"
    if phase in ("coffee_select","coffee_play","coffee_end","peak_select"):
        import barista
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
        from devtools.quota import Quota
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
        if phase=="menu" and not page.world():
            # 咖啡室内“抓取”常受灯光干扰，入口与按下共用同一个右侧快捷键读法。
            from devtools import affairs
            page=affairs._counter_shortcuts(page,frame)
        _require(page.world())
        return "城市"
    if phase in ("coffee_walk","coffee_open","vine_walk","vine_open"):
        # 不允许失去店员、标记或同名交互时退回普通探索。原帧和真正按下前都要重新识别。
        anchor=vars(ctx).get("_activity_anchor")
        if (not anchor or anchor[0]!=phase or anchor[2]!=ctx.focus_epoch or ctx.focus_pending.is_set()
                or not anchor[1].near(field.target(page,phase,frame))):
            raise CounterChanged("活动入口已变化，重新核实同一地点")
        return phase
    if phase in ("hero_walk","hero_open"):
        # 探索状态本身不足以授权移动。必须核实本关标题、动作目的和唯一交互。
        if not field.target(page,phase,frame):
            raise NavChanged("英雄沙漏名称或提示有变化，未按键")
        return phase
    if phase=="seek":
        # 城市探索画面不代表可以任意移动。战后只接受独立的白色标记或可验证的 F 交互。
        from devtools import beacon
        _require(page.safe().world() and not page.has("开启历练","击败所有敌人","挑战失败","放弃奖励",
                                                      "对话","挑战中","暂停","取消","消耗","历练成功"))
        if beacon.prompt(frame,page):
            return "奖励交互"
        _require(not page.has("领取奖励") and beacon.locate(frame))
        return "奖励标记"
    if phase=="agenda":
        _require(page.main_menu())
        return "主菜单"
    if phase=="agenda_back":
        # 返回键只能关闭历练顶层，不能用其他页面的菜单作为兜底。
        from devtools import energy
        _require(energy.agenda_title(page)=="历练" and field.target(page,phase,frame))
        return phase
    if phase=="training":
        # 展开待办的过渡帧可能已经切到历练，点击该页签仍然落在同一位置。
        from devtools import energy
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
        from devtools import supplies
        # 未开通的副本仅放行一次 Esc。与已打开的领奖、消费和原场重进互斥。
        _require((ctx.task_id=="field" and not vars(ctx).get("paid")
                  or ctx.task_id in ("hero","books","gear","sequence","repeat","single","daily_plan","hero_preview","book_preview"))
                 and not any(vars(ctx).get(k) for k in ("_payment","cost_token","_reward_opened","_replay_stage"))
                 and supplies.guidance_map(page,vars(ctx).get("_guidance_name"),frame))
        return "材料地图返回"
    if phase in ("gear_map","gear_back"):
        # 地图轮查也可退出只有「前往、追踪」的未开通详情。该页只允许返回键。
        from devtools import gear
        state=gear.current_map(page,frame)
        _require(state and (phase=="gear_back" or state.ready))
        return "行装返回" if phase=="gear_back" else "行装地图"
    if phase in ("book_enter","hero_enter","gear_enter","material_enter"):
        _require(page.only(("进入历练",),(1490,956,1810,1025)) and
                 any("阶" in t.text and 1430<=t.x<=1695 and 96<=t.y<=155 for t in page.labels))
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
    from devtools import combat,gear,material_cards
    if (combat.battle_header(page) and page.has("简化模式","经典模式")
            and (page.has("操作模式","战斗模式","辅助化解","进攻辅助")
                 or page.heading(*combat.ROWS,region=combat.LEFT))):
        return "战斗设置"
    if phase=="party":
        # 搭档页底部实测是“快速编队”和“已启用”，需与原有四列职业框判定同时成立。
        from devtools import lineup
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
    raise RuntimeError("当前界面未识别，未继续输入")


def _map_info(page):
    """实测地图右侧预览只作页名佐证，传送仍须原名、目标位置和快速移动按钮。"""
    return (page.has("奖励预览","可获得奖励","历练地点","消耗精力")
            or page.heading("奖励预览","可获得奖励",region=(1310,670,1830,970)))


def _fight(ctx,frame):
    """必须是本帧的战斗阅读器及已建立的倒计时、目标模板。动画、冻结和菜单不获得快速通道。"""
    from devtools import duel
    proof=vars(ctx).get("_combat")
    if not proof or proof[0] is not ctx._frame or ctx.phase not in COMBAT:
        return False
    reader=proof[1]
    # 即便计时图标已被盖住，也先识别弹窗。每张画面只走一次此检查。
    try:
        vision.check_timed_panel(frame)
    except vision.TimedOverlay as exc:
        # 战斗临按只看见了轮廓，撤销尚未发出的动作。实际弹窗须在停手后由原场重新识别。
        raise CombatChanged("中央遮挡，未发出本次战斗按键") from exc
    # 发送与决策共用同一组特征，避免决策已放行的动作又被单个时钟图标挡掉。
    if not isinstance(reader,duel.Reader) or not reader.parts or not reader.visible(frame):
        return False
    return (np.count_nonzero(duel.detail(frame,duel.CLOCK)>22)>=52 and
            time.monotonic()-reader.changed<.75 and reader.digits is not None)


def _at_counter(frame):
    """核对国服营业台和倒计时，过滤结算、加载和提示遮挡。"""
    import barista
    return barista._counter(frame) is not None


def _brew(ctx,frame):
    """只在同一计时步骤内复用已核实的标题与空格提示。指针和火候必须仍在本阶段。"""
    import barista
    from devtools import coffee_targets
    stage,base=ctx._brewing
    if ctx.phase!="coffee_play" or stage not in ("加热","奶泡"):
        return False
    # 只比较不该动的步骤文字。动态滑条上有指针、金光和进度动画，整条相减会误报换页。
    try:
        vision.check_timed_panel(frame)
    except vision.TimedOverlay as exc:
        # 尚未发送空格，撤销这一帧的许可。明确的系统或资源提示不在此捕获。
        raise BrewMoving("计时区域有遮挡，未触发本次输入") from exc
    if base is not frame and not vision.same_feature(base,frame,(41,858,149,903),.62):
        raise BrewMoving("步骤文字过渡，重新对准")
    if stage=="加热":
        try:
            before,_=barista._temperature(base)
            current,_=barista._temperature(frame)
        except coffee_targets.HeatMoving as exc:
            raise BrewMoving("等待火候刻度稳定") from exc
        if abs(current-before)>5:
            raise BrewMoving("火候目标已经移动，重读本步")
    else:
        try:
            origin,width,_=barista._pointer(base)
            target,margin,tip=barista._pointer(frame)
        except RuntimeError as exc:
            if not any(t in str(exc) for t in ("指针尚未稳定","目标条缺失")):
                raise
            raise BrewMoving("重新等候奶泡指针") from exc
        # 金色区两端有扫光，容许中心和半宽各差 5 像素。发出前指针仍须落在留边后的区间内。
        ring=barista._foam_ring(frame)
        if (ring is None or ring>=94 or abs(origin-target)>5 or abs(width-margin)>5
                or abs(tip-target)>margin):
            raise BrewMoving("指针错过当前窗口，等下一次经过")
    return True


def account_move(ctx):
    """只在输入前判断 ctx 是否仍在核号导航。仅用于撤销还未按下的意图，不能作为输入许可。"""
    state=vars(ctx)
    marker=state.get("_account_move")
    return bool(marker and state.get("_account_pages") is True and marker[0] is ctx._frame
                and marker[1]==ctx.phase and ctx.phase in ("menu","agenda","training","roam","daily_back","agenda_back","pass_back")
                and ctx.task_id in ("daily_plan","energy_read","preflight") and not ctx.claim_attempted
                and not state.get("_sent") and all(state.get(key) is None for key in
                    ("_payment","cost_token","_monthly","_brewing","_combat")))


def expired(kind,*,ctx=None):
    """过期的实时意图交回有界观察循环。可选 ctx 只允许撤回核号导航，付费点击不能重发。"""
    # 仅在首次启动的未按下阶段丢弃过期标题。重连、消费和已发点击都不能借此取得第二次许可。
    if kind in ("enter","进城连点") and ctx is not None and entering(ctx):
        raise TitleChanged("开始页原帧已过期，尚未按下")
    if kind=="行令免费领取":
        raise FrameUnclear("行令一键收取凭据已过期，尚未发送")
    if ctx is not None and vars(ctx).get("_return_intent"):
        from devtools import menu_recovery
        if menu_recovery.returning(ctx):
            raise NavChanged("本次退出还未按下，重新核对原结算")
    if ctx is not None and account_move(ctx):
        raise NavChanged("核号导航画面已过期，未按下")
    if kind in ("逐层返回","行令切页","行录道具回执","确认本手","核实原店","营业暂歇","营业续做","五杯后退出",
                "每日营业确认","咖啡暂停","退出工坊","营业失败退出","营业返回列表","暂停页操作"):
        raise NavChanged("返回或切页凭据已过期，重新核实当前页")
    if kind=="红藤大厅挑战" or isinstance(kind,str) and kind.startswith("竞秘角色"):
        raise NavChanged("红藤大厅读数过期，未按下")
    if kind in ("红藤回合导航","包厢教学说明"):
        raise NavChanged("回合或教学按钮已过期，未点击")
    if kind in ("跳过剧情","确认跳过剧情"):
        raise NavChanged("剧情按钮已变化，等下一帧")
    if kind=="实战":
        raise CombatChanged("本帧战斗动作已过期")
    if kind=="计时制作":
        raise BrewMoving("计时制作画面已过期，重新观察本步")
    if kind in ("咖啡选料","咖啡下一步"):
        raise OrderChanged("订单画面已过期，未选料或提交")
    if kind in ("coffee_walk","coffee_open","vine_walk","vine_open"):
        raise CounterChanged("活动画面过期，未按键")
    if kind in ("局部导航","行装返回","手牌选择","材料沙漏前进","hero_walk","开启沙漏"):
        raise NavChanged("入口画面已过期，重新定位同一按钮")
    if kind in ("奖励标记","奖励交互","寻找视角","俯仰回正","周本原地转镜","周本光环","周本退步","周本交互"):
        raise SeekChanged("本次寻路方向已过期")
    if ctx is not None and renewable(ctx):
        # 松键托管尚未真正按下。先由托管撤销登记，退出锁后才可补帧，绝不延长旧凭据。
        raise FrameUnclear("菜单凭据已过期，尚未发送")
    raise RuntimeError("当前动作已过期，未发送")


def fight_age(ctx,elapsed=None):
    """传入本帧实际采集与判断时长时更新平滑值，返回决策和按下共用的新鲜度上限（秒）。"""
    # 一次决策和按下前复读各占一次取画面开销。平滑近几帧，单次卡顿不会放行旧推荐键。
    # 下限沿用原 190 毫秒，不主动等待。上限 360 毫秒，始终短于计时冻结判定的一半。
    cost=vars(ctx).get("_fight_cost",.06)
    if elapsed is not None and 0<=elapsed<=.5:
        cost=cost*.75+elapsed*.25
        ctx._fight_cost=cost
    return min(.36,max(FIGHT_AGE,2*cost+.05))


def _fresh(ctx,kind):
    """用截屏时刻计算动作有效期。只有实际过期的动态帧能回到重新观察分支。"""
    limit=fight_age(ctx) if kind=="实战" else TIMED_AGE if kind=="计时制作" else MAX_AGE
    age=time.monotonic()-ctx.last_frame
    _require(ctx.last_frame and age>=0)
    if age>limit:
        expired(kind,ctx=ctx)


def _navigation_panel(frame,phase):
    """普通页沿用遮挡检测。核对历练左栏时，只有实读同序行装卡才允许按列表规则再判一次。"""
    if phase in ("gear_list","hero_list","supplies"):
        from devtools import energy
        energy.check_agenda_panel(frame)
    else:
        vision.check_timed_panel(frame)


def _vine_turn(ctx,frame,expected,button):
    """对传入帧核实红藤免费换页的类别和同一按钮，无返回值。只允许撤回尚未按下的导航。"""
    import desktop
    import vine
    from engine import vine_ui
    # 不接受手牌、商店购买、教学、开局、领奖、报价或跨任务借用。输入层原有的前台和时效检查照常执行。
    _require(type(ctx.game) is desktop.Game and ctx.task_id=="vine"
             and ctx.phase in ("vine_select","vine_score","vine_hand","vine_shop","vine_restore")
             and expected in vine.TURN_PAGES and isinstance(button,vision.Label)
             and not ctx._committing and vars(ctx).get("_payment") is None
             and vars(ctx).get("_hand_step") is None and vars(ctx).get("_vine_room_target") is None)
    page=vision.recognized(frame)
    page.check_update()
    if vine_ui.guide_topic(page):
        raise NavChanged("回合提示已变化，未点击")
    if _overlay(page):
        from devtools import feedback
        feedback.detail(ctx,"vt_prompt")
        raise vine.TablePrompt("红藤出现未确认的弹窗")
    # 与两张观察帧共用入场、教程和结算的排除顺序，防止一处认作回合按钮、另一处认作商店商品。
    try:
        kind,current=vine._lobby(page,None,frame=frame,chapter=ctx.vine_chapter_id)
    except (vine.TablePrompt,vision.ResourcePrompt):
        # 输入看护必须撤销危险动作。提前保留固定原因，避免被通用看护提示覆盖。
        from devtools import feedback
        feedback.detail(ctx,"vt_prompt")
        raise
    except vine_ui.Moving as exc:
        raise NavChanged("回合控件暂时不清楚，未点击") from exc
    if kind!=expected or not button.near(current):
        raise NavChanged("回合页面或落点已变化，未点击")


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
    if ctx.phase=="enter" and vars(ctx).get("_city_series"):
        from devtools import recovery
        if not recovery.entry_active(ctx):
            raise TitleChanged("本次进城点击已经失效")
        target=recovery.ENTER_POINT
        kind="进城连点"
    elif ctx.phase=="menu_return":
        from devtools import menu_recovery
        if not menu_recovery.verify_escape(ctx,frame,fresh=False):
            raise NavChanged("返回前页面已变化，重新取证")
        kind="逐层返回"
    elif ctx.phase in ("pass_chronicle","pass_book"):
        from devtools import passbook
        mark=vars(ctx).get("_pass_turn")
        if not mark or mark[0] is not frame or mark[1]!=ctx.phase or mark[2]!=ctx.focus_epoch:
            raise NavChanged("行令切页的原帧已变化，未按下")
        target=passbook.tab_point(ctx.phase)
        kind="行令切页"
    elif ctx.phase=="pass_notice_close":
        from devtools import passbook
        if not passbook.notice_current(ctx):
            raise NavChanged("行录道具画面已变化，未按下")
        target=passbook.ITEM_OK
        kind="行录道具回执"
    elif ctx.phase in ("pass_experience","pass_items"):
        from devtools import passbook
        mark=vars(ctx).get("_pass_claim")
        _require(mark and ctx.claim_attempted and passbook.same_claim(ctx,frame,mark[2]))
        target=mark[2]
        kind="行令免费领取"
    elif vars(ctx).get("_combat") is not None:
        # 角色切换或受击动画也会发生在本帧第一次验证前。和发送前的同类漏帧统一取消动作。
        from devtools import duel
        source,reader=ctx._combat
        _require(source is frame and ctx.phase in COMBAT and isinstance(reader,duel.Reader))
        # 战斗阅读器已在同一只读对象上完整检查过一次。输入前的新截图仍须独立检查。
        seen=not frame.flags.writeable and reader.accepted is frame and time.monotonic()-reader.changed<.75
        if not seen and not _fight(ctx,frame):
            raise CombatChanged("战斗标记暂时不可见，重新观察")
        kind="实战"
    elif ctx.phase=="combat_tool":
        # 独立工具不借用指定副本的计时证明。只有双帧确认目标后才会产生一次战斗授权。
        from devtools import combat_tool
        combat_tool.verify(ctx,frame)
        kind="实战"
    elif ctx.phase=="story_skip":
        # 只认本轮剧情识别器的当前帧，不借用教学、支付或其他导航目标。
        from devtools import story_skip
        target=story_skip.target(ctx,frame)
        if target is None:
            raise NavChanged("跳过按钮刚变化，重新识别")
        kind="跳过剧情" if target==story_skip.CENTER else "确认跳过剧情"
    elif ctx.phase in ("monthly_claim","monthly_close"):
        # 月卡有自己的帧、窗口和落点，不能借前一页留下的局部导航或教学许可。
        from devtools import monthly
        target=monthly.target(ctx,frame)
        _require(target is not None)
        kind="当日月卡领取" if ctx.phase=="monthly_claim" else "月卡回执关闭"
    elif vars(ctx).get("_vine_turn_target") is not None:
        # 绑定新一对画面的末帧与真实文字位置。消费、发牌和进入包厢不能产生这份凭据。
        source,expected,control=ctx._vine_turn_target
        _require(source is frame)
        _vine_turn(ctx,frame,expected,control)
        kind="红藤回合导航"
    elif vars(ctx).get("_vine_room_target") is not None:
        # 目标包括实际角色、难度和文字。最后一帧即使仍显示同位置的开始按钮也不能改打其他牌组。
        from engine import vine_ui
        chapter,control,selection=ctx._vine_room_target
        room=vine_ui.room(vision.recognized(frame),frame)
        _require(ctx.phase=="vine_select" and room and (not chapter or room.chapter==chapter))
        wanted=vine_ui.wanted_room(selection,room)
        _require(wanted and wanted<=room.available)
        if control.text.startswith("难度"):
            _require(not room.progress and control.text=="难度"+vine_ui.DIFFICULTIES[wanted-1]
                     and (control.x,control.y)==(164,vine_ui.center(wanted)))
        else:
            _require(room.selected==wanted and control.near(room.start))
        kind="竞秘包厢"
    elif ctx.phase=="travel_cancel":
        from devtools import travel_clock
        _require(ctx.task_id=="travel_read" and not ctx.paid and travel_clock.cancel_visible(frame))
        control=vision.Label("取消",*travel_clock.CANCEL)
        kind="取消行程补充"
    elif ctx.phase=="travel_info":
        from devtools import travel_clock
        _require(travel_clock.icon_visible(ctx,frame))
        control=vision.Label("空闲行程",*travel_clock.ICON)
        kind="行程信息"
    elif ctx.phase=="coffee_select":
        # 只在已读清的关卡之间换行，禁止命中右侧开始营业。开局另走独立费用凭据。
        import barista
        row=vars(ctx).get("_coffee_row")
        _require(row and not vars(ctx).get("_payment"))
        levels,selected,wanted=row
        _require(0<=wanted<len(levels) and selected!=wanted and barista.highlighted(frame,levels)==selected)
        control=vision.Label("营业关卡",230,barista._row(wanted))
        kind="营业列表"
    elif vars(ctx).get("_hand_step") is not None:
        # 牌型、分数和按钮在本手开始与提交时读取。中间至多五张牌，只继承刚核对过的牌列。
        source,cards,chosen,index=ctx._hand_step
        _require(ctx.phase=="vine_submit" and ctx.task_id=="vine" and source is frame
                 and 5<=len(cards)<=12 and 1<=index<=len(cards) and index not in chosen
                 and len(chosen)<5 and not vars(ctx).get("_payment"))
        card=cards[index-1]
        target=card["x"],card["y"]
        _require(250<=target[0]<=1670 and 734<=target[1]<=995)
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
            _require(ctx.phase=="vine_shop" and shop[1].text in ("购买","更换"))
            source,button,_,epoch,sent=shop
            kind="核实原店"
        if source is not frame or epoch!=ctx.focus_epoch or sent!=ctx.delivered:
            raise NavChanged("本局页面有变化，未按下")
        target=(button.x,button.y)
    elif ctx.phase in ("teleport","hero_travel","gear_map") and (travel:=vars(ctx).get("_travel_read")) and travel[0] is frame:
        # 只复用本帧、当前关卡的实际入口。采用按钮坐标约束，导航不占用消费发送标志。
        from devtools import supplies
        button=supplies.teleport(travel[1],stage=travel[2])
        _require(button)
        target=(button.x,button.y)
        kind="快速移动"
    elif vars(ctx).get("_local_nav") is not None:
        from devtools import panels
        source,phase,target=ctx._local_nav
        if source is not frame or phase!=ctx.phase or phase not in panels.PANELS:
            raise NavChanged("导航窗口已变，重新读当前入口")
        _navigation_panel(frame,phase)
        kind="局部导航"
    elif ctx.phase=="lesson_card":
        # 教学页只允许下一张或已明确标出的关闭控件。右侧失效时不能退回上一张或触发退出副本。
        card=vision.lesson_card(frame)
        _require(card and card[1] and not vars(ctx).get("_payment"))
        target=card[1]
        kind="教学翻页"
    elif ctx.phase=="battle" and vars(ctx).get("_precision_read") is frame:
        # 开关位置与当前文字已由 precision 在本帧读出，滚动中标题保持原位。
        kind="轮切设置"
    elif ctx.phase=="party_back":
        # 搭档页已取得四个名字。按 Esc 不需要动画恰好处于同一帧，也不必再次识别全部姓名。
        from devtools import lineup
        _require(vars(ctx).get("_party_read") is frame or lineup.inspect(frame))
        kind="搭档返回"
    elif ctx.phase in ("pause_settings","pause_resume","pause_return"):
        # 只允许继续或从退出确认框退回本局。自动纠错没有退出战斗的动作。
        from devtools import duel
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
        from devtools import duel
        _require(duel.practice_ready(ctx,frame))
        kind="暂停单场"
    elif ctx.phase=="case_practice_leave":
        from devtools import case_review
        _require(case_review.practice_exit_ready(ctx,frame))
        kind="周本试战离场询问"
    elif ctx.phase=="book_walk" and vars(ctx).get("_book_step"):
        # 仅本次同名沙漏或刚传送的四米路标可签发前进许可，不回退到通用探索页。
        _book_motion(ctx,frame,frame)
        kind="材料沙漏前进"
    elif ctx.phase in ("material_walk","gear_gate") and vision.exploration(frame):
        # 移动方向由本次落点决定。只在探索栏仍可见时允许短步，重新读整页既慢又受场景亮度影响。
        vision.check_timed_panel(frame)
        kind="靠近沙漏"
    elif ctx.phase=="case_exit":
        from devtools import case_review
        _require(case_review.exit_allowed(ctx,frame))
        target=(959,989)
        kind="周本掉落"
    elif ctx.phase=="case_claim":
        # 单份周本和普通双份同为 60，必须用自己的整行与空白第二行证据。
        from devtools import case_review
        target=case_review.claim_point(ctx,frame)
        _require(target)
        kind="消费确认"
    elif ctx.phase=="case_open":
        from devtools import case_review
        _require(ctx.task_id=="case_run" and ctx.paid and not ctx.claim_attempted
                 and not vars(ctx).get("_reward_opened") and not vars(ctx).get("_payment"))
        if not case_review.completed(frame) or not case_review.prompt(frame):
            raise SeekChanged("周本完成标记或领取提示暂时缺失，未按 F")
        kind="周本交互"
    elif ctx.phase=="case_seek":
        from devtools import case_review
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
            if not case_review._on_field(ctx,frame) or case_review.prompt(frame) or not case_review.light(frame):
                raise SeekChanged("周本目标或交互已变化，重新定位")
            kind="周本光环"
    elif ctx.phase in ("case_party","case_party_back"):
        # 周本出战队伍独立于城市队伍，只允许一次开始，绝不点击左边的快速编队。
        from devtools import case_review
        _require(case_review.ready(ctx,frame))
        if ctx.phase=="case_party":
            target=(1717,990)
        kind="周本备战"
    elif ctx.phase=="gate_key":
        # 沙漏已由目标副本模块定位，按 F 只要求原位的开启历练，不再检查单个 F 的颜色。
        from devtools import gear
        if not gear.opening_text(frame):
            raise NavChanged("沙漏提示正在变化，未按 F")
        kind="开启沙漏"
    elif ctx.phase=="refill_confirm":
        # 与领取共享按下前落盘流程，只按日常确认瓶数或连续刷本明确的库存保留量使用稳定剂。
        from devtools import refill
        _require(refill.permitted(ctx,frame))
        target=refill.CONFIRM
        kind="稳定剂"
    elif ctx.phase=="practice_unpaid":
        # 仅单场遇到低精力提示可以确认，领取、补充和放弃奖励均没有这行正文。
        from devtools import panels
        _require(not ctx.paid and ctx.task_id in ("hero","books","gear","sequence") and panels.practice_offer(frame))
        control=vision.Label("确认",*panels.PRACTICE_POINT)
        kind="无奖励挑战"
    elif ctx.phase=="refill_cancel":
        # 退回历练只允许左侧取消键，不会触碰右侧确认按钮。
        from devtools import refill
        _require(refill.can_cancel(frame))
        control=vision.Label("取消",*refill.CANCEL)
        kind="补充预览"
    elif ctx.phase=="refill_open":
        # 历练精力框与加号同一行，打开预览不携带消费凭据。
        from devtools import energy
        _require(energy.followup(frame) is not None)
        control=vision.Label("补充精力",*energy.REFILL_BUTTON)
        kind="历练精力"
    elif ctx.phase=="coffee_recover":
        from devtools import coffee_targets
        if not coffee_targets.check_recovery(ctx,frame,fresh=False):
            raise NavChanged("本局暂停凭据已变化，未操作")
        control=ctx._coffee_recovery[4]
        kind="营业暂歇" if control is None else "营业续做"
    elif ctx.phase=="coffee_shop_exit":
        from devtools import coffee_targets
        button=coffee_targets.shop_exit(frame)
        _require(button)
        control=vision.Label("退出",*button)
        kind="退出工坊"
    elif ctx.phase=="coffee_failure":
        from devtools import coffee_targets
        failed=vars(ctx).get("_failed_coffee_ticket")
        _require(failed and failed.owner==ctx.ledger.owner==ctx.energy_session.key
                 and ctx.focus_epoch==ctx._quote_epoch and vars(ctx).get("coffee_ticket") is None
                 and vars(ctx).get("_payment") is None and coffee_targets.failed(vision.recognized(frame).safe()))
        control=vision.Label("退出",*coffee_targets.LEAVE)
        kind="营业失败退出"
    elif ctx.phase=="coffee_report":
        from devtools import coffee_series,daily_coffee
        control=coffee_series.collected(frame)
        delivered=vars(ctx).get("_coffee_delivered")
        _require(delivered and delivered.owner==ctx.ledger.owner==ctx.energy_session.key
                 and (ctx.task_id==delivered.name or daily_coffee.active(ctx))
                 and control and ctx.paid and vars(ctx).get("coffee_ticket") is None and vars(ctx).get("_payment") is None)
        kind="营业返回列表"
    elif ctx.phase=="coffee_end":
        import barista
        from devtools import coffee_targets
        if barista.ending_allowed(ctx,"确认"):
            closed=coffee_targets.closing_page(frame)
            _require(closed)
            control=barista._exit_button(closed,True)
            _require(control)
            kind="每日营业确认"
        elif barista.ending_allowed(ctx,"暂停"):
            counter=barista._counter(frame)
            _require(vision.clear_frame(frame) and counter and coffee_targets.streak(ctx,counter,frame))
            kind="咖啡暂停"
        else:
            _require(barista.ending_allowed(ctx,"退出"))
            control=barista._exit_button(vision.scan(frame).safe(),False)
            _require(control)
            kind="五杯后退出"
    elif ctx.phase=="coffee_play" and vars(ctx).get("_coffee_choice") is not None:
        # 下单只接受刚刚在同一账号窗口核过的帧，输入前另读局部标志。
        source,stage,order,missing,epoch=ctx._coffee_choice
        _require(source is frame and epoch==ctx.focus_epoch and stage in ("咖啡豆","配料"))
        try:
            vision.check_timed_panel(frame)
        except vision.TimedOverlay as exc:
            raise OrderChanged("材料架正在变化，未点击") from exc
        kind="咖啡选料" if missing is not None else "咖啡下一步"
        if missing is not None:
            control=vision.Label(stage,*missing)
    elif ctx.phase=="coffee_play" and vars(ctx).get("_brewing") is None and _at_counter(frame):
        kind="制作步骤"
    elif vars(ctx).get("_brewing") is not None:
        _require(_brew(ctx,frame))
        kind="计时制作"
    elif vars(ctx).get("_menu_mark") is not None:
        # 普通菜单的页面和目标都来自刚才的同一帧，落点严格限定为其预设位置。
        from devtools import activity_marks
        source,phase,control=ctx._menu_mark
        _require(source is frame and phase==ctx.phase and phase in activity_marks.FIXED)
        vision.check_timed_panel(frame)
        if phase=="affairs":
            # 原标记保留文字中心供切回后重新读。实际只允许点中央棋子左侧的同一条黑色横栏。
            index,items=activity_marks.PLAN[phase]
            x,y,_,_,names=items[index]
            _require(control.text in names and (control.x,control.y)==(x,y))
            control=vision.Label(control.text,*activity_marks.AFFAIRS_POINT)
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
        from devtools import beacon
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
            from devtools import chores
            mail=vars(ctx).get("_mail_read")
            page=(mail[1] if mail and mail[0] is frame and not frame.flags.writeable
                  else chores.mail_page(frame,expected=True,ctx=ctx))
            chores._safe(page)
            _require(page.mail())
        else:
            page=cached[1] if cached and cached[0] is frame else vision.recognized(frame)
        if ctx.phase in ("training","roam"):
            from devtools import energy
            page=energy.navigation(page)
        if ctx.phase=="dismiss":
            from devtools import chores,passbook
            page=passbook.receipt_page(ctx,frame,page) if vars(ctx).get("_pass_receipt") else chores.gift_title(frame,page)
            chores._target(chores._View(frame,page),"dismiss")
        if ctx.phase=="vine_skip":
            # 复打有三个按钮，首通为两个。把当前帧识别到的左键绑定到具体落点，二者不互换。
            from devtools import field
            control=field.target(page,"vine_skip",frame)
            _require(control)
            kind=ctx.phase
        elif ctx.phase in PAID:
            target=_paid(ctx,page,frame)
            kind="消费确认"
        elif ctx.phase in GUIDED:
            control=_guided(ctx,page,frame)
            kind=GUIDED[ctx.phase]
        else:
            kind=classify(ctx,page,frame)
        # 仅复用已通过本页识别的客户区帧。采样不附加截屏，也不能拖延输入的时效复核。
        try:
            from devtools import feedback
            feedback.observe(ctx,frame,page)
        except Exception:
            pass
    _fresh(ctx,kind)
    return Proof(ctx.phase,frame,kind,target,control)


def _button_visible(base,fresh,point):
    """对比同一位置的文字轮廓，忽略背景、人物、动画和整体亮度。键盘步骤没有按钮。"""
    if not point:
        return False
    x,y=point
    box=(max(0,x-60),max(0,y-22),min(1920,x+60),min(1080,y+22))
    return vision.same_feature(base,fresh,box,.45)


def target_for(proof,point):
    """核对已登记的点击位置。未指定目标的普通动作继续交由原业务模块核对。"""
    if point is not None:
        _require(type(point) is tuple and len(point)==2 and all(type(n) is int or isinstance(n,np.integer) for n in point)
                 and 0<=point[0]<1920 and 0<=point[1]<1080)
    if proof.target is not None:
        _require(point is not None and max(abs(a-b) for a,b in zip(proof.target,point))<=8)
    if proof.phase in ("monthly_claim","monthly_close"):
        _require(point is not None and point==proof.target)
    if proof.control is not None:
        _require(point==(proof.control.x,proof.control.y))
    if proof.kind=="红藤大厅挑战":
        # 与大厅挑战双框的实测中心一致，不能移到关卡列表的「开始竞秘」位置。
        _require(proof.phase=="vine_intro" and point==(1680,948))
    if proof.phase=="vine_chapter":
        from devtools import vine_series
        _require(point==(71,531) and proof.kind=="竞秘角色71" or
                 any(point==(x,y-300) and proof.kind==f"竞秘角色{x}" for x,y in vine_series.COLUMNS))
    if proof.phase=="vine_report":
        _require(point and 863<=point[0]<=1051 and 981<=point[1]<=1027)
    if proof.phase=="vine_exit":
        _require(point and abs(point[0]-706)<24 and abs(point[1]-990)<15)
    if proof.phase=="vine_finish":
        _require(point and 582<point[0]<821 and 936<point[1]<1005)
    if proof.phase=="vine_skip":
        _require(point in ((706,990),(620,990)) and proof.control is not None)
    if proof.phase=="vine_leave_offer":
        # 败局后的三按钮布局只允许左侧退出，不把相邻重开或领取当作同一动作。
        _require(point==(627,990))
    if proof.kind=="竞秘续局":
        # 旧局页左侧是结束本局，续局只接受已核实的右侧按钮文字范围。
        _require(point and 1705<=point[0]<=1856 and 961<=point[1]<=1023)
    if proof.phase=="enter":
        _require(point==(960,763))
    if proof.phase=="bindings":
        from devtools import field
        _require(point==field.KEYBOARD_TAB)
    if proof.phase=="bindings_scroll":
        from devtools import field
        _require(point==field.KEYBOARD_SCROLL)
    if proof.phase=="bindings_back":
        _require(point is None)
    if proof.phase=="agenda":
        # 主菜单四张功能卡里只允许待办一张，不能把同一菜单的凭据挪给别的入口。
        _require(point and abs(point[0]-558)<=8 and abs(point[1]-482)<=8)
    if proof.phase=="training":
        from devtools import energy
        _require(point==energy.TAB_POINT)
    if proof.phase in ("estate_claim","estate_assist","estate_dispatch","assist_close"):
        from devtools import estate
        # 收益、领取、派遣和左侧关闭各有唯一位置，关闭不取得任何派遣权限。
        button={"estate_claim":estate.CLAIM,"estate_assist":estate.ASSIST,
                "estate_dispatch":estate.DISPATCH,"assist_close":estate.CLOSE}[proof.phase]
        _require(point==(button.x,button.y))


def _confirm_enter(ctx,fresh,point):
    """已登录首页的首次整页判断来自 prove。按下前只读开始文字、标题和右侧菜单。"""
    from devtools import field
    _require(point==(960,763))
    # 标题动画和正常开始使用同一落点。指针状态变化需要新的证据，不能复用唤醒许可。
    from devtools import story_skip

    def confirm_cursor():
        """就在按下前检查本次预检的指针状态、原焦点和第二步时限，变化时不发送。"""
        if "_title_cursor" in vars(ctx):
            if vars(ctx).get("_title_epoch")!=ctx.focus_epoch:
                raise TitleChanged("标题页焦点已变化，尚未按下")
            if story_skip.clickable()!=ctx._title_cursor:
                raise TitleChanged("标题页指针状态已改变，尚未按下")

    if vars(ctx).get("_title_wake") is not None:
        # 原帧已做整页核对。临按再读同一页的右栏、标题和中央区域，拒绝动画期间出现的新对话框。
        vision.check_timed_panel(fresh)
        page=vision.sections(fresh,[(1755,211,1917,625),(360,171,1561,921),(1774,893,1917,1040)])
        if not field.title_wake_allowed(ctx,page,fresh):
            # 两次标题确认后，临按裁片仍可能不全。局部有明确风险绝不能靠换识别方式绕过。
            _require(not field.title_blocked(page))
            # 只有中文标题及英文小字所在的两条窄带允许漏字。其他中央文字可能来自新弹窗或正在出现的按钮。
            # 边界沿用 field.signed_title 的国服 1080p 标定。局部证据不全时不借用任何旧帧的字或坐标。
            if any(360<=t.x<=1560 and 171<=t.y<=920 and not (
                    908<=t.x<=1012 and 472<=t.y<=522 or 852<=t.x<=1068 and 551<=t.y<=568)
                   for t in page.labels):
                raise TitleChanged("标题中央出现新内容，未点击",button=field.start_words(fresh)=="CLICKTOSTART")
            ctx.check()
            # 同一帧最多再按原整页布局识别一次。完整菜单、标题笔画、中央空白仍须同时成立。
            full=vision.recognized(fresh)
            if not field.title_wake_allowed(ctx,full,fresh):
                _require(not field.title_blocked(full))
                raise TitleChanged("临按复核仍缺标题或菜单，未点击")
            ctx.log("开始页局部文字不全，已用本帧完整标题和菜单核实")
        confirm_cursor()
        return
    for attempt in range(5):
        if attempt:
            ctx.wait(.085)
            try:
                fresh=ctx._pixels()
            except RuntimeError as exc:
                if not vision.dark_frame(exc):
                    raise
                # 英文按钮复查中途黑场不得再借用上一张，也不能按唤醒处理。
                if entering(ctx):
                    raise TitleChanged("开始按钮复查遇到暗场，未按下",button=True) from exc
                raise
        vision.check_timed_panel(fresh)
        # 本机 1.0.0.33 标题四段纯白文字占比约 16%～24%，只认字形区域，不比较人物动画。
        mark=fresh[434:551,770:1150].min(axis=2)>220
        if (all(.10<part.mean()<.33 for part in np.hsplit(mark,4))
                and field.start_words(fresh)=="CLICKTOSTART"
                and vision.same_feature(ctx._frame,fresh,(1800,221,1918,612),.42)):
            confirm_cursor()
            return
    if entering(ctx):
        # 看见过完整按钮后，只能重读按钮，不能改点空白标题。先丢弃旧许可，再由原来的次数和时限约束。
        _require(not field.title_blocked(vision.recognized(fresh)))
        raise TitleChanged("开始字样暂时消失，尚未按下",button=True)
    raise RuntimeError("开始页目标已改变，未点击")


def _confirm_city(fresh,latest):
    """沙漏落点会滚动背景。只检查探索快捷键和是否有新弹窗。"""
    vision.check_timed_panel(latest)
    _require(vision.exploration(latest))


def _confirm_hero_gate(phase,page,fresh,latest):
    """手法沙漏前进检查本次标题和探索栏，按 F 则只核对唯一的开启交互。"""
    from devtools import field,gear
    _require(field.target(page,phase,fresh) and phase in ("hero_walk","hero_open"))
    _require(gear.opening_text(latest)==(phase=="hero_open"))
    _confirm_city(fresh,latest)


def _book_motion(ctx,source,current):
    """核实材料沙漏的前进意图和最新观察。传送来源、焦点或交互变化时等待业务层重读。"""
    from devtools import panels,field,beacon,gear
    original,epoch,trip=ctx._book_step
    if source is not original or epoch!=ctx.focus_epoch or epoch!=ctx.frame_epoch:
        raise NavChanged("沙漏观察已失效，未前进")
    try:
        if trip is not None:
            valid=(trip is vars(ctx).get("_travel_read") and trip[2]==panels.BOOK and panels.book_marker(current))
        else:
            vision.check_timed_panel(current)
            page=panels.regions(current,"hourglass")
            valid=(field.target(page,"book_walk") and not beacon._key_visible(current)
                   and not gear.opening_text(current))
    except vision.TimedOverlay as exc:
        if entering(ctx):
            raise TitleChanged("进城画面被遮挡，未继续点击") from exc
        raise NavChanged("沙漏前出现遮挡，未前进") from exc
    if not valid:
        raise NavChanged("沙漏或交互提示变化，重新观察")


def _seek_prompt(frame):
    """在原帧核实奖励提示，只有尚未判清的中央轮廓可交回寻路预算，明确弹窗照常拦截。"""
    from devtools import beacon
    try:
        vision.check_timed_panel(frame)
        return beacon.interaction(frame)
    except vision.TimedOverlay as exc:
        raise SeekChanged("奖励交互暂时遮挡，未按键") from exc


def _confirm_seek(proof,fresh,point,moving):
    """在战后转向、短步或交互之前重查画面。镜头移动会改变背景，改用新帧的探索栏和奖励图标。"""
    from devtools import beacon
    _require(point is None)
    vision.check_timed_panel(fresh)
    if proof.kind in ("寻找视角","俯仰回正"):
        _require(moving)
        if not vision.exploration(fresh) or proof.kind=="寻找视角" and beacon.interaction(fresh):
            raise SeekChanged("发现新提示，停止转镜重新识别")
        # 只在寻找丢失的白标时截断大转向。绕障本来就看得见白标，仍可按原方向小转。
        if proof.kind=="寻找视角" and not beacon.locate(proof.frame) and beacon.locate(fresh):
            raise SeekChanged("已找回白标，重新对准")
        return
    if proof.kind=="奖励交互":
        # 真正按 F 之前必须重新读两个裁剪框，移动和开启奖励不能互借凭据。
        _require(not moving)
        if not beacon.interaction(fresh):
            raise SeekChanged("奖励文字暂时消失，未按 F")
        return
    _require(proof.kind=="奖励标记")
    hud=vision.exploration(fresh)
    if not hud or not hud.world() or beacon.interaction(fresh):
        # 快捷栏被特效遮住或刚进入 F 的范围，取消步行，不能借用移动许可交互。
        raise SeekChanged("探索提示变化，重新观察")
    current=beacon.locate(fresh)
    if not current:
        raise SeekChanged("暂时失去奖励标记，原地重新定位")
    # 转向时图标自然会位移，步行前偏离旧目标超过其小图定位误差时重新计算方向。
    previous=beacon.locate(proof.frame)
    # 目标已转到画面中央或越过中线，撤销剩余角度。只读下一帧，再决定是否需要细调。
    # 从屏外进入有米数的实标时立即刹车。外圈背向标志的横坐标会先增大，不以单次增大反向。
    if moving and previous and not previous.meters and current.meters:
        raise SeekChanged("奖励距离已可读，先核实位置")
    if moving and previous and not current.meters and abs(current.x-356)<118:
        # 背后箭头可能几乎不横移。光圈转到画面中央即截断大转向，让上层重看两帧再决定走路。
        aligned=beacon.ring_center(fresh,current)
        if aligned is not None and abs(aligned-356)<=46:
            raise SeekChanged("光圈已转入视野，重新定位")
    if moving and previous and abs(previous.x-360)>56 and (
            abs(current.x-360)<=46 or (current.x-360)*(previous.x-360)<0):
        raise SeekChanged("标记已接近中心，重读方向")
    if not moving:
        if not previous or not previous.close(current,radius=9):
            raise SeekChanged("奖励标记发生位移，取消这一步")


def _choice_page(ctx,frame,point):
    """从原画面和目标行复核关名、当前选中行及可选难度，返回可供点击看护复用的局部识别结果。"""
    from devtools import tiers
    name,tier,requested,before=ctx._tier_choice
    # 坐标与 tiers.select 同源。周本的选阶列表偏移由 centers 统一提供。
    _require(point==(176,tiers.centers(name)[tier-1]) and before.choose(requested)==tier)
    vision.check_timed_panel(frame)
    page=tiers.entry_page(frame,name)
    state=tiers.inspect(frame,page,name)
    # 不把光标悬停造成的缺字误作切号或换关。未能复核时让上层补读，不发鼠标事件。
    _require(state and state.selected==before.selected and tier in state.available)
    if not requested:
        _require(state==before)
    return page


def restore_tier(ctx,point):
    """仅在左键尚未按下就失焦时恢复选阶证据。原关名、选中行和目标档位均须重新读清。"""
    # 只读补帧，切窗后不得使用刚才的关卡或落点。真正按下仍需独立核图。
    for fresh in vision.samples(ctx,observe_only=True):
        try:
            _require(fresh is not None)
            page=_choice_page(ctx,fresh,point)
            ctx.check()
            _require(fresh is ctx._frame and ctx.frame_epoch==ctx.focus_epoch and not ctx.focus_pending.is_set())
        except (FrameUnclear,vision.TimedOverlay):
            continue
        ctx._tier_read=(fresh,page)
        return
    raise FrameUnclear("原关卡和选阶多次核实仍未一致，未按下")


def _confirm_dungeon(ctx,proof,point):
    """输入为当前控制器、本次按下的画面凭据和固定进本点。核对目标或撤销未发出的操作。"""
    from devtools import panels,supplies,tiers
    source,stage,tier,quota=ctx._dungeon_entry
    latest=ctx._pixels()
    vision.check_timed_panel(latest)
    # 周本必须再读一次本周次数和精力，不允许复用普通材料本的同位置按钮或快速路径。
    from devtools import material_cards
    if stage in material_cards.CASES:
        from devtools import case_review
        offer=vars(ctx).get("case_entry")
        _require(quota is None and case_review.verify_entry(ctx,latest,offer)
                 and (stage,tier)==(offer.name,offer.tier))
        _fresh(ctx,proof.kind)
        return
    # 正常未切窗只比较已确认的右上标题、选中行和进入文字，人物和背景不参与。
    row=tiers.CENTERS[tier-1]
    if (proof.frame is source and np.median(latest[row-21:row+22,54:302:3])>118
            and vision.same_feature(source,latest,(1430,96,1695,155),.50)
            and _button_visible(source,latest,point)):
        return
    # 切回时 proof.frame 已更新。即使新页也有“进入历练”，仍需原本名、阶数、高亮与报价。
    # 关名和档位有一帧暂缺时走同一入口的局部补读，禁止依据原按钮相似度跨关复用。
    page=tiers.entry_page(latest,stage)
    chosen=tiers.inspect(latest,page,stage)
    if (not chosen or chosen.selected!=tier or tier not in chosen.available
            or not supplies.entrance(latest,page,stage=stage,tier=tier,quota=quota)):
        raise FrameUnclear("当前副本或阶数与选择不符，未进入历练")
    _fresh(ctx,proof.kind)


def _observe_once(ctx,proof,point,*,moving):
    """执行一次原有临按复核。只将截图器的暗帧交还对应观察循环，其他异常原样传回。"""
    try:
        return _confirm_once(ctx,proof,point,moving=moving)
    except vision.TimedOverlay as exc:
        if proof.phase in ("menu_return","pass_chronicle","pass_book","pass_notice_close","coffee_recover"):
            raise NavChanged("返回或切页时有临时遮挡，未发送") from exc
        # 只认未定性的几何轮廓。明确的资源或本人验证提示不属于此异常，不能重试。
        if proof.phase in ("case_seek","case_open","seek"):
            raise SeekChanged("寻奖时画面暂时遮挡，重新观察") from exc
        if proof.phase in STATIONARY or proof.phase in RECHECKABLE or proof.kind=="行令免费领取":
            raise FrameUnclear("原操作暂时被遮挡，未按下") from exc
        raise
    except RuntimeError as exc:
        if not vision.dark_frame(exc) or not isinstance(proof,Proof):
            raise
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
        if proof.phase in ("coffee_walk","coffee_open","vine_walk","vine_open"):
            raise CounterChanged("活动目标暂时消失，重新定位") from exc
        if proof.kind in ("局部导航","材料沙漏前进","开启沙漏","手牌选择","红藤回合导航","逐层返回","行令切页","行录道具回执","确认本手","核实原店"):
            raise NavChanged("临按画面暂暗，重新定位") from exc
        raise FrameUnclear("目标暂时不可见，正在重新取帧") from exc


def confirm(ctx,proof,point,*,moving=False):
    """给同一目标的输入前复查补帧。参数是原控制器、凭据、落点和移动标志，无返回值。"""
    # 入口和落点必须已在本帧证明。只有图像条件临时不成立时再查，最多补四帧。
    # 按键、托管和记账都在本函数以外。不能在这里重新执行点击、移动、战斗、计时或发放报价。
    if (not isinstance(proof,Proof) or proof.kind in ("实战","计时制作","周本光环","周本原地转镜")
            or proof.phase in ("seek","case_seek","case_open","coffee_play","vine_submit")):
        return _observe_once(ctx,proof,point,moving=moving)
    epoch=ctx.focus_epoch
    for attempt in range(5):
        try:
            return _observe_once(ctx,proof,point,moving=moving)
        except FrameUnclear as error:
            # 不延长原帧期限，不改目标。只要用户、前台、票据或按键状态变了就交还相应的保护流程。
            if attempt==1:
                ctx.log("控件正在变化，核对同一位置后继续")
            # 营业领取沿用开局票据。只有明确还没有提交、且本次开局和原窗口仍绑定才可补读。
            opened=vars(ctx).get("_coffee_opened")
            claim_read=(proof.phase=="coffee_claim" and bool(opened) and opened[0] is vars(ctx).get("_payment")
                        and opened[1] is ctx.game and vars(ctx).get("_coffee_delivered") is None
                        and vars(ctx).get("_sent") is False and vars(ctx).get("_coffee_epoch")==epoch)
            if (proof.frame is not ctx._frame or proof.phase!=ctx.phase
                    or ctx.focus_epoch!=epoch or ctx.focus_pending.is_set()
                    or vars(ctx).get("_committing") or ctx._watch.held.active
                    or proof.phase in PAID and not claim_read and (vars(ctx).get("_sent")
                        or vars(ctx).get("_payment") is not vars(ctx).get("_reward_quote"))
                    or time.monotonic()-ctx.last_frame>=MAX_AGE-.5):
                raise
            if attempt>=4:
                # 多轮同目标复核失败，保留具体的阶段，禁止再次使用这份凭据。
                raise FrameUnclear("同一控件连续五帧未确认，未按下") from error
            # 不把同一份五秒画面许可延长到下一轮。普通导航可在锁外重新申请，费用不复用过期凭据。
            if not vision.wait_retry(ctx,attempt+1,deadline=ctx.last_frame+MAX_AGE-.5):
                raise FrameUnclear("当前画面有效期不足，尚未按下") from error
            ctx._watch.check_epoch()
            if (ctx.focus_epoch!=epoch or proof.frame is not ctx._frame or proof.phase!=ctx.phase):
                raise
            ctx._watch.verify(identity=False)


def _confirm_once(ctx,proof,point,*,moving=False):
    """按本步骤和原帧的落点复核最新画面。失败不能放行，只有完整通过才回到输入看护。"""
    # 鼠标移动与真正按下均不能使用旧版更新按钮的证明。
    _require(ctx.phase not in ("update_restart","field_tab") and isinstance(proof,Proof) and proof.frame is ctx._frame and proof.phase==ctx.phase)
    _fresh(ctx,proof.kind)
    target_for(proof,point)
    if proof.kind=="进城连点":
        from devtools import recovery
        if point!=recovery.ENTER_POINT or not recovery.entry_active(ctx):
            raise TitleChanged("原进城操作已失效")
        if not moving:
            # 只否决确实出现的新交互。正在淡出的英文、黑屏和无字过场不影响已确认的五击组。
            fresh=ctx._pixels()
            if (not recovery.entry_active(ctx) or not vision.clear_frame(fresh)
                    or vision.login_reward_days(fresh) is not None or vision.lesson_card(fresh)):
                raise TitleChanged("进城时出现其他面板或原窗口已变化")
        return
    if proof.kind=="逐层返回":
        from devtools import menu_recovery
        _require(point is None and not moving)
        if not menu_recovery.verify_escape(ctx,ctx._pixels(),fresh=True):
            raise NavChanged("按 Esc 前页面已变化，重新核实层级")
        _fresh(ctx,proof.kind)
        return
    if proof.phase=="pass_back":
        # 核号与收尾都只能从同一页签按 Esc。用新帧复核整张列表，不能只比对左上角标题。
        from devtools import passbook
        _require(not moving and point is None and proof.kind=="侦探行令")
        current=ctx._pixels()
        _require(passbook.active(current)==passbook.active(proof.frame)
                 and passbook.returnable(vision.sections(current,passbook.PASS_AREAS),current))
        _fresh(ctx,proof.kind)
        return
    if proof.kind=="行录道具回执":
        from devtools import passbook
        _require(point==proof.target==passbook.ITEM_OK)
        if not passbook.notice_current(ctx) or not moving and not passbook.item_notice(ctx._pixels()):
            raise NavChanged("行录道具或确认位置变化，未点击")
        _fresh(ctx,proof.kind)
        return
    if proof.kind=="行令切页":
        from devtools import passbook
        _require(point==proof.target==passbook.tab_point(proof.phase))
        if not moving:
            try:
                if not passbook.same_tab(ctx,ctx._pixels()):
                    raise NavChanged("行令切页前金圈或目标变化，未点击")
            except vision.ResourcePrompt:
                from devtools import feedback
                feedback.detail(ctx,"pass_notice")
                raise
        _fresh(ctx,proof.kind)
        return
    if proof.phase in ("estate_dispatch","assist_close"):
        # 临按时重新读本次报告与原奖励行。右侧扫光或出现新金额时不得只凭按钮轮廓放行。
        if not moving:
            from devtools import estate
            current=ctx._pixels()
            _require(estate.current_report(ctx,vision.recognized(current),current))
        return
    if proof.phase=="daily_claim":
        from devtools import chores
        _require(point is not None and ctx.claim_attempted)
        if not moving:
            _require(chores.same_reward(ctx,ctx._pixels(),point))
            _fresh(ctx,proof.kind)
        return
    if proof.phase in ("estate_claim","estate_assist"):
        from devtools import estate
        # 原收益与协助是两个不同动作。临按前复核原目标仍可领，避免页面还在而状态已变时按旧按钮。
        if not moving:
            fresh=ctx._pixels()
            info=estate._observe(ctx)(vision.recognized(fresh),fresh)
            _require(info and (info.ready if proof.phase=="estate_claim" else info.assist))
            _fresh(ctx,proof.kind)
        return
    if proof.phase=="combat_tool":
        # 再看一次目标、角色状态和战斗模式。任何剧情、菜单、鼠标解锁均撤销这一帧。
        from devtools import combat_tool
        fight=combat_tool.verify(ctx,proof.frame)
        if moving or point is not None or proof.kind!="实战" or not fight.confirm(ctx,proof):
            raise CombatChanged("已离开实战，等下一帧")
        _fresh(ctx,proof.kind)
        return
    if proof.phase=="story_skip":
        from devtools import story_skip
        if (point!=proof.target or proof.kind not in ("跳过剧情","确认跳过剧情")
                or not story_skip.confirm(ctx,point,moving=moving)):
            raise NavChanged("按钮淡出或被遮挡，按新帧重读")
        _fresh(ctx,proof.kind)
        return
    if proof.phase=="affairs" and vars(ctx).get("_menu_mark") is not None:
        # 只在移动前批准落点。真正按下前重读棋盘标题和三个棋子，菜单淡入时只补图，不重复点击。
        from devtools import activity_marks
        _require(proof.control and proof.kind=="affairs" and point==activity_marks.AFFAIRS_POINT)
        if not moving:
            try:
                board=ctx._pixels()
            except RuntimeError as exc:
                # 只把截图器识别出的瞬时暗帧交给原地补读。焦点、急停、异常弹窗和设备失败照原路径处理。
                if not vision.dark_frame(exc):
                    raise
                raise FrameUnclear("城中动向仍在淡入，重新核实未按下的入口") from exc
            _require(activity_marks.hub(board) and activity_marks.affairs_bar(board))
            _fresh(ctx,proof.kind)
        return
    if proof.phase in ("pass_experience","pass_items","stage_claim"):
        # 免费奖励也不能靠按钮轮廓或页面标题放行。实际按下前独立确认页签、上限、锁和原卡片。
        _require(point is not None and ctx.claim_attempted)
        if moving:
            return
        fresh=ctx._pixels()
        if proof.phase=="stage_claim":
            from devtools import stages
            page=vision.scan(fresh)
            _require(not _overlay(page))
            button=stages.reward_target(ctx,page,fresh)
            _require(button and abs(button.x-point[0])<=8 and abs(button.y-point[1])<=8)
        else:
            from devtools import passbook
            _require(proof.kind=="行令免费领取" and point==proof.target and passbook.same_claim(ctx,fresh,point))
        _fresh(ctx,proof.kind)
        return
    if proof.phase=="disconnect":
        # 断线与更新提示可能共用同一位置的确认按钮。悬停后再以新帧核实四行正文和错误码。
        from devtools import field,hot_update
        _require(proof.kind=="disconnect" and point is not None)
        if moving:
            return
        fresh=ctx._pixels()
        page=vision.scan(fresh)
        hot_update.check(page)
        button=field.target(page,"disconnect",fresh)
        # 与其他明确注册的按钮一致，中心最多容许 8 像素识别偏差。
        _require(button and abs(button.x-point[0])<=8 and abs(button.y-point[1])<=8)
        _fresh(ctx,proof.kind)
        return
    if proof.phase in ("monthly_claim","monthly_close"):
        from devtools import monthly
        if not moving:
            # 光标悬停后重新采样，前一页已消失时绝不点击同坐标的控件。
            _require(monthly.target(ctx,ctx._pixels())==point)
            _fresh(ctx,proof.kind)
        return
    if proof.phase=="case_exit":
        from devtools import case_review
        _require(point==proof.target==(959,989))
        if not moving:
            _require(case_review.exit_allowed(ctx,ctx._pixels()))
        return
    if proof.phase=="case_claim":
        from devtools import case_review
        _require(point is not None and point==proof.target)
        if not moving:
            _require(case_review.claim_point(ctx,ctx._pixels())==point)
            _fresh(ctx,proof.kind)
        return
    if proof.kind=="周本交互":
        from devtools import case_review
        _require(point is None and not moving)
        latest=ctx._pixels()
        vision.check_timed_panel(latest)
        # F 尚未发出。火光暂时遮字只撤销本帧，不终止整轮。最后再核对一遍交互栏唯一性。
        if not case_review.interaction(latest):
            raise SeekChanged("周本领奖提示有变化，未按 F")
        return
    if proof.kind=="周本退步":
        from devtools import case_review
        _require(point is None and not moving and vars(ctx).get("_case_back") is proof.frame)
        latest=ctx._pixels()
        vision.check_timed_panel(latest)
        if not case_review.close_view(ctx,latest):
            raise SeekChanged("已离开近景，取消退步")
        return
    if proof.kind=="周本原地转镜":
        from devtools import case_review
        # 看护只准相对鼠标移动。不允许带入按键或点击。光环进入画面就终止剩下的转动。
        _require(point is None and moving and vars(ctx).get("_case_camera") is proof.frame)
        latest=ctx._pixels()
        vision.check_timed_panel(latest)
        if not case_review.can_scan(ctx,latest) or case_review.light(latest):
            raise SeekChanged("周本视角变化，重新查找")
        return
    if proof.kind=="周本光环":
        from devtools import case_review
        _require(point is None)
        latest=ctx._pixels()
        vision.check_timed_panel(latest)
        # 视角移动时完成标题可能短暂淡出，或已进入交互范围。只撤销本次短步或转镜，
        # 不给过期画面许可，交还本场的有界寻路循环重新读取。窗口、安全和弹窗检查仍在前面。
        if not case_review.completed(latest) or case_review.prompt(latest):
            raise SeekChanged("周本完成标志或交互栏变化，重新确认")
        if not moving:
            marker=case_review.light(latest)
            if (not marker or abs(marker[0]-925)>160 or not case_review._near(case_review.light(proof.frame),marker)
                    or case_review.possible_prompt(latest)):
                raise SeekChanged("周本光环或交互已变化，重读后再靠近")
        return
    if proof.kind=="周本备战":
        from devtools import case_review
        _require((proof.phase=="case_party" and point==(1717,990))
                 or (proof.phase=="case_party_back" and point is None and not moving))
        if not moving:
            _require(case_review.ready(ctx,ctx._pixels()))
        return
    if proof.phase=="enter" and moving:
        # 鼠标定位无点击，按下前再读动态的开始文字。
        return
    if vars(ctx).get("_tier_choice") is not None:
        # 只有选阶模块建立的临时记录能使用这个分支。移到左栏以后再次读当前选中行。
        _require(proof.phase in ("book_enter","hero_enter","gear_enter","material_enter")
                 and proof.kind=="历练选阶" and point is not None)
        if not moving:
            _choice_page(ctx,ctx._pixels(),point)
            _fresh(ctx,proof.kind)
        return
    if vars(ctx).get("_dungeon_entry") is not None:
        # 仅用于选好档位后的进入键。左侧手动选阶仍走原流程，切窗不能沿用当前按钮的相同外观。
        _require(proof.phase in ("book_enter","hero_enter","gear_enter","material_enter")
                 and point==(1650,990))
        if not moving:
            _confirm_dungeon(ctx,proof,point)
        return
    if proof.phase=="vine_skip":
        # 跳过行程报价并非教学。只在当前布局的左侧跳过按钮仍存在时允许一次点击。
        if not moving:
            from engine import vine_ui
            fresh=ctx._pixels()
            left=vine_ui.skip_button(vision.recognized(fresh),fresh)
            _require(left and (left.x,left.y)==point)
            _fresh(ctx,proof.kind)
        return
    if proof.kind=="红藤回合导航":
        # 鼠标悬停不产生按下许可。真正按下前复核新画面，允许扫光换位，禁止透过确认框。
        source,expected,button=ctx._vine_turn_target
        _require(source is proof.frame and proof.control is button and point==(button.x,button.y))
        if not moving:
            try:
                fresh=ctx._pixels()
            except RuntimeError as exc:
                if not vision.dark_frame(exc):
                    raise
                raise NavChanged("回合过场暂时无图，未点击") from exc
            _vine_turn(ctx,fresh,expected,button)
            _fresh(ctx,proof.kind)
        return
    if proof.kind=="竞秘包厢":
        if not moving:
            from engine import vine_ui
            chapter,control,selection=ctx._vine_room_target
            fresh=ctx._pixels()
            vision.check_timed_panel(fresh)
            rows=vine_ui.read_rows(fresh,None)
            _require(rows and (not chapter or rows.chapter==chapter) and _button_visible(proof.frame,fresh,point))
            # 关卡行只看数字、锁和勾。开始/继续还要求原档位仍被选中，换档要求该行仍已解锁。
            if control.text.startswith("难度"):
                number=vine_ui.DIFFICULTIES.index(control.text[2:])+1
                _require(number<=rows.available and point==(164,vine_ui.center(number)))
                if vars(ctx).get("_selection_preview") and rows.selected==number:
                    raise NavChanged("预览目标已经高亮，未重复点击")
            else:
                _require(rows.selected==vine_ui.wanted_room(selection,rows))
            _fresh(ctx,proof.kind)
        return
    if proof.phase=="travel_cancel":
        from devtools import travel_clock
        _require(point==travel_clock.CANCEL)
        if not moving:
            _require(travel_clock.cancel_visible(ctx._pixels()))
            _fresh(ctx,proof.kind)
        return
    if proof.phase=="travel_info":
        from devtools import travel_clock
        _require(point==travel_clock.ICON)
        if not moving:
            _require(travel_clock.icon_visible(ctx,ctx._pixels()))
            _fresh(ctx,proof.kind)
        return
    if proof.phase=="coffee_select":
        if not moving:
            import barista
            levels,selected,wanted=ctx._coffee_row
            fresh=ctx._pixels()
            vision.check_timed_panel(fresh)
            # 目标行的亮度可随鼠标悬停改变。复用四个固定小框以及锁位、星数与高亮，不比插画。
            if vars(ctx).get("_selection_preview") and barista.highlighted(fresh,levels)!=selected:
                raise NavChanged("营业关卡高亮变化，重新读取原列表")
            _require(point==(230,barista._row(wanted)) and barista.menu_label(fresh)
                     and barista.inspect_levels(fresh)==levels and barista.highlighted(fresh,levels)==selected)
            _fresh(ctx,proof.kind)
        return
    if proof.kind in ("咖啡选料","咖啡下一步"):
        if not moving:
            import barista
            try:
                valid=barista.check_choice(ctx,proof.frame,ctx._pixels(),point)
            except RuntimeError as exc:
                if vision.dark_frame(exc) or isinstance(exc,vision.TimedOverlay):
                    raise OrderChanged("材料架被短暂遮挡，未点击") from exc
                raise
            if not valid:
                raise OrderChanged("订单已移动，重新核对")
            _fresh(ctx,proof.kind)
        return
    if proof.kind in ("五杯后退出","每日营业确认"):
        if not moving:
            import barista
            from devtools import coffee_targets
            fresh=ctx._pixels()
            confirm=proof.kind=="每日营业确认"
            _require(barista.ending_allowed(ctx,"确认" if confirm else "退出"))
            view=coffee_targets.closing_page(fresh) if confirm else vision.scan(fresh).safe()
            _require(view and proof.control and proof.control.near(barista._exit_button(view,confirm)))
            _fresh(ctx,proof.kind)
        return
    if proof.kind=="咖啡暂停":
        import barista
        from devtools import coffee_targets
        _require(point is None and not moving and barista.ending_allowed(ctx,"暂停"))
        fresh=ctx._pixels()
        counter=barista._counter(fresh)
        _require(vision.clear_frame(fresh) and counter and coffee_targets.streak(ctx,counter,fresh))
        _fresh(ctx,proof.kind)
        return
    if proof.phase=="coffee_recover":
        from devtools import coffee_targets
        _require((proof.control is None)==(point is None) and (point is not None or not moving))
        if not moving:
            if not coffee_targets.check_recovery(ctx,ctx._pixels(),fresh=True):
                raise NavChanged("咖啡暂停状态已变化，重新核对原局")
            _fresh(ctx,proof.kind)
        return
    if proof.phase=="coffee_shop_exit":
        from devtools import coffee_targets
        _require(point==(1132,641) and proof.control)
        if not moving:
            _require(point==coffee_targets.shop_exit(ctx._pixels()))
            _fresh(ctx,proof.kind)
        return
    if proof.phase=="coffee_failure":
        from devtools import coffee_targets
        _require(point==coffee_targets.LEAVE and proof.control)
        if not moving:
            fresh=ctx._pixels()
            _require(ctx.focus_epoch==ctx._quote_epoch and proof.control.near(coffee_targets.failed(vision.scan(fresh).safe()))
                     and coffee_targets.balance(fresh)==ctx._failed_coffee_balance)
            _fresh(ctx,proof.kind)
        return
    if proof.phase=="coffee_report":
        if not moving:
            from devtools import coffee_series
            _require(proof.control and proof.control.near(coffee_series.collected(ctx._pixels())))
            _fresh(ctx,proof.kind)
        return
    if proof.kind in ("确认本手","核实原店"):
        _require(point is not None and point==proof.target)
        if not moving:
            fresh=ctx._pixels()
            if proof.kind=="确认本手":
                import vine
                if not vine.same_submission(ctx,fresh,point):
                    raise NavChanged("出牌前仍未核实本手，未提交")
            else:
                from engine import market,vine_ui
                mark=ctx._vine_store
                try:
                    matches=(mark[0] is ctx._frame and mark[3]==ctx.focus_epoch and mark[4]==ctx.delivered
                             and _button_visible(proof.frame,fresh,point) and market.same_store(fresh,mark[2]))
                except vine_ui.Moving:
                    matches=False
                if not matches:
                    raise NavChanged("货架或原价仍在变化，未购买或更换")
            _fresh(ctx,proof.kind)
        return
    if proof.kind=="手牌选择":
        if not moving:
            import vine
            source,cards,chosen,index=ctx._hand_step
            fresh=ctx._pixels()
            # 回合标志和手牌数量在选牌时不变。可见其一并且整手牌序、牌角与抬牌情况未变即可。
            visible=(vision.same_feature(source,fresh,(1618,54,1760,115),.43)
                     or vision.same_feature(source,fresh,(920,985,1004,1028),.43))
            if not visible or vine.selected_cards(fresh,cards)!=chosen:
                raise NavChanged("发牌或浮层遮住手牌，保留当前选择")
        return
    if proof.kind=="快速移动":
        if not moving:
            fresh=ctx._pixels()
            # 相同的金色按钮也可能属于另一关。标题或按钮任一变化，必须在新帧上重读原名称及唯一落点。
            try:
                vision.check_timed_panel(fresh)
            except vision.TimedOverlay as exc:
                raise FrameUnclear("快速移动暂时被遮挡，未按下") from exc
            if (not vision.same_feature(proof.frame,fresh,(1390,35,1585,100))
                    or not _button_visible(proof.frame,fresh,point)):
                from devtools import panels,supplies
                # 标题框沿用普通历练地图，八像素漂移沿用 Label.near。缺字只否决当前凭据。
                observed=panels.transfer_target(fresh,ctx._travel_read[2])
                _require(observed and observed[1].near(supplies.teleport(ctx._travel_read[1],stage=ctx._travel_read[2])))
        return
    if proof.kind=="局部导航":
        if not moving:
            fresh=ctx._pixels()
            _navigation_panel(fresh,proof.phase)
            # 固定设置图标按下前只核对同页标题，按钮扫光不影响操作。
            if proof.phase=="battle":
                visible=vision.same_feature(proof.frame,fresh,(69,38,205,115),.43)
            elif point is None:
                visible=vision.same_feature(proof.frame,fresh,(69,36,207,114),.43)
            else:
                visible=_button_visible(proof.frame,fresh,point)
            if not visible:
                from devtools import panels
                if not panels.match(fresh,proof.phase):
                    raise NavChanged("入口暂不可见，正在重新定位")
        return
    if proof.phase=="lesson_card":
        if not moving:
            old=vision.lesson_card(proof.frame)
            current=vision.lesson_card(ctx._pixels())
            if not (old and current and abs(old[0]-current[0])<6 and current[1]==point):
                # 卡片自行淡出或被用户翻过时只撤销尚未按下的点击，将新画面交还当前任务。
                raise LessonChanged("教学已变化，重新识别")
        return
    if proof.kind=="轮切设置":
        from devtools import precision
        if point is not None:
            _require(point==(940,743) or point[0]==precision.X and point[1] in
                     {y-d for y in vars(ctx).get("_precision_rows",precision.ROWS)[-2:] for d in (0,94)})
        if not moving:
            fresh=ctx._pixels()
            vision.check_timed_panel(fresh)
            _require(vision.same_feature(proof.frame,fresh,(89,60,181,105)))
            if point is not None:
                _require(_button_visible(proof.frame,fresh,point))
        return
    if proof.phase in ("coffee_info_read","coffee_info_back"):
        # 规则本身就是中央面板，读取时只对照固定标题笔画。此处只允许说明内的滚轮与 Esc。
        if not moving:
            _require(point==((953,561) if proof.phase=="coffee_info_read" else None))
            _require(vision.same_feature(proof.frame,ctx._pixels(),(568,307,825,366),.50))
        return
    if proof.phase=="coffee_back":
        # 返回只发 Esc。已按当前列表核实后只检查工坊标题和当前高亮页签，避免动画期间重扫两遍。
        _require(not moving and point is None and proof.kind=="coffee_back")
        fresh=ctx._pixels()
        vision.check_timed_panel(fresh)
        _require(vision.same_feature(proof.frame,fresh,(105,43,224,89),.48)
                 and vision.same_feature(proof.frame,fresh,(109,97,494,153),.48))
        return
    if proof.kind in ("行装返回","材料地图返回"):
        # 返回只会发一次 Esc。地图标记随时间闪烁，按下前只比右栏标题和底部操作栏的字形。
        _require(not moving and point is None and
                 proof.phase==("gear_back" if proof.kind=="行装返回" else "material_back"))
        fresh=ctx._pixels()
        vision.check_timed_panel(fresh)
        if not (vision.same_feature(proof.frame,fresh,(1388,33,1612,99),.43)
                and vision.same_feature(proof.frame,fresh,(1436,957,1810,1027),.43)):
            raise NavChanged("行装详情仍在变化，重新读当前地图")
        return
    if proof.phase=="gear_catalog":
        # 行装滑动只看固定的历练标题，卡名与前往由行装模块在滑动结束后同帧配对。
        if not moving:
            fresh=ctx._pixels()
            if point==(1137,520):
                _require(vision.same_feature(proof.frame,fresh,(78,29,220,115),.45))
            else:
                from devtools import gear,panels
                card=vars(ctx).get("_gear_card")
                visible=gear.cards(panels.regions(fresh,"gear_cards"))
                if (not card or point!=(card.x,card.y) or not _button_visible(proof.frame,fresh,point)
                        or not (any(c.name==card.name and abs(c.x-card.x)<=8 and abs(c.y-card.y)<=8 for c in visible)
                                or gear.verify_card(fresh,card))):
                    raise NavChanged("行装列表仍在移动，重新读同名卡片")
        return
    if proof.phase=="material_list":
        # 材料列表滚动时卡片边框会刚好围住中心，不能把战斗中的遮挡检测套用到列表。
        # 滚轮只关心固定的历练标题，左键另看同名分类或目标卡片自己的“前往”。
        if not moving:
            fresh=ctx._pixels()
            _require(vision.same_feature(proof.frame,fresh,(78,29,220,115),.45))
            if point is not None and point!=(941,551):
                from devtools import material_cards
                if (not _button_visible(proof.frame,fresh,point)
                        or not material_cards.same_choice(fresh,vars(ctx).get("_material_target"),point)):
                    raise NavChanged("材料入口尚在滑动，重新识别同名分类或卡片")
        return
    if proof.phase=="party_back":
        from devtools import lineup
        _require(point is None and not moving)
        fresh=ctx._pixels()
        vision.check_timed_panel(fresh)
        # 两枚底部固定按钮都在时可返回，局部模型闪动不干扰。
        _require(all(vision.same_feature(proof.frame,fresh,box[:4]) for box in lineup.HEADER[1:]))
        return
    if proof.phase in ("pause_settings","pause_resume","pause_return"):
        if moving:
            return
        try:
            current=ctx._pixels()
        except RuntimeError as exc:
            if proof.phase!="pause_settings" and vision.dark_frame(exc):
                raise CombatChanged("暂停页正在切换，未按下返回按钮") from exc
            raise
        if proof.phase!="pause_settings":
            from devtools import duel
            view=duel.pause_page(current) or vision.sections(current,duel.PAUSE_AREAS)
            phase,button=duel.resume_target(view)
            if phase!=proof.phase or not proof.control or not proof.control.near(button):
                raise CombatChanged("暂停提示已经变化，重新核对返回战斗或继续")
        if not _button_visible(proof.frame,current,point):
            if proof.phase=="pause_settings":
                raise RuntimeError("暂停页的设置入口已变化")
            raise CombatChanged("暂停已经结束，重新观察")
        return
    if proof.phase=="pause_practice":
        from devtools import duel
        _require(not point and not moving and duel.practice_ready(ctx,ctx._pixels()))
        return
    if proof.phase=="case_practice_leave":
        from devtools import case_review
        _require(point is None and not moving and case_review.practice_exit_ready(ctx,ctx._pixels()))
        return
    if proof.kind=="靠近沙漏":
        _require(point is None and vision.exploration(ctx._pixels()))
        return
    if proof.phase=="gate_key":
        from devtools import gear
        _require(not point and not moving and proof.kind=="开启沙漏")
        if not gear.opening_text(ctx._pixels()):
            raise NavChanged("按下前沙漏提示已消失，未按 F")
        return
    if proof.phase=="refill_confirm":
        if not moving:
            from devtools import refill
            _require(refill.permitted(ctx,ctx._pixels()))
        return
    if proof.phase=="practice_unpaid":
        if not moving:
            from devtools import panels
            _require(panels.practice_offer(ctx._pixels()))
        return
    if proof.phase=="refill_cancel":
        if not moving:
            from devtools import refill
            _require(refill.can_cancel(ctx._pixels()))
        return
    if proof.phase=="refill_open":
        # 只确认同一处 240 上限的精力读数，忽略角色与菜单动画。
        if not moving:
            from devtools import energy
            current=energy.followup(ctx._pixels())
            _require(current is not None)
            # 这里本来就会再读一次。把左键前的最新值交给补充计划，避免跨自然恢复临界点多用一瓶。
            ctx._refill_opening=(ctx.game,ctx.frame_epoch,current)
        return
    # 只移动指针时无需再截一次图，实际按下前对照按钮的小块边缘。页面、任务、位置已由 prove 确认。
    if proof.phase in STATIONARY and proof.phase!="book_exit":
        if moving:
            return
        if point or proof.phase.endswith("_back") or proof.phase in ("menu","todo","back"):
            if point:
                x,y=point
                box=(max(0,x-54),max(0,y-19),min(1920,x+54),min(1080,y+19))
            elif proof.phase in ("menu","todo"):
                # 功能轮盘文字处不受人物待机、沙漏动画等影响。
                box=(1721,1017,1840,1055)
            else:
                box=(75,27,245,109)
            fresh=ctx._pixels()
            if proof.phase in ("vine_room_back","vine_lobby_back"):
                _require(point is None and classify(ctx,vision.recognized(fresh),fresh)==proof.phase)
                return
            if proof.phase=="dismiss":
                # 关闭提示坐标容易在淡出时落回下层。真正按下前同时复核标题、关闭原文和正确落点。
                from devtools import chores,passbook
                current=vision.recognized(fresh)
                current=(passbook.receipt_page(ctx,fresh,current) if vars(ctx).get("_pass_receipt")
                         else chores.gift_title(fresh,current))
                _require(current.safe().obtained())
                expected=chores._target(chores._View(fresh,current),"dismiss")
                _require(abs(x-expected.x)<=42 and abs(y-expected.y)<=16 and not current.blocking_notice())
                return
            if proof.phase in ("mail_claim","mail_back"):
                from devtools import chores,field
                try:
                    current=chores._safe(chores.mail_page(fresh,expected=True,ctx=ctx))
                    _require(current.mail())
                    if proof.phase=="mail_back":
                        _require(field.target(current,"mail_back",fresh))
                    else:
                        _,selected=chores._state(fresh,"mail",current)
                        _require(selected and (selected.x,selected.y)==point)
                except (vision.TimedOverlay,chores._Fading) as exc:
                    raise FrameUnclear("邮箱按钮正在变化，重新核对原处") from exc
                return
            if vision.same_feature(proof.frame,fresh,box,.48):
                if proof.phase in ("training","roam","agenda_back"):
                    # 待办页签和返回也可能从行装卡起步。卡片仍须通过标题、同列落点与中心遮挡核验。
                    from devtools import energy
                    energy.check_agenda_panel(fresh)
                elif proof.phase not in ("estate_dispatch","dismiss"):
                    vision.check_timed_panel(fresh)
                return
            # 普通导航在局部特征消失后仅补认原操作，绝不因背景动画持续而反复检查全屏差异。
            if proof.phase in vision.NAVIGATION and proof.phase!="book_exit":
                _require(classify(ctx,vision.recognized(fresh),fresh)==proof.kind)
                return
    if proof.phase in ("reward_select","reward_claim","book_exit","book_again"):
        # 指针移动不会点击，真正按下时只看小块特征。悬停导致的整行变色无需再作判断。
        from devtools import supplies,field
        button=field.RESULT_POINTS.get(proof.phase)
        if button:
            _require(point==(button.x,button.y))
        if moving:
            return
        for attempt in range(3):
            if attempt:
                ctx.wait(.04)
            fresh=ctx._pixels()
            if button:
                box=field.RESULT_BOXES[1 if proof.phase=="book_exit" else 2]
                if vision.same_feature(proof.frame,fresh,box,.5):
                    return
            else:
                # 当前按钮和选中点必须对应刚才的报价，行内鼠标图案不参与判断。
                amount=ctx.reward_option[1] if proof.phase=="reward_select" else ctx._payment.cost
                chosen=supplies.selected_amount(fresh)
                if (chosen and chosen==supplies.selected_amount(proof.frame)
                        and supplies.same_offer(proof.frame,fresh,amount)):
                    return
                # 当前领取面板进场会缓慢上移。第二、三帧若无法重合，只承认同一份数的完整实价复读。
                if attempt and supplies.recheck_offer(ctx,proof.frame,fresh):
                    _fresh(ctx,proof.kind)
                    return
        raise FrameUnclear("领奖页已变化，未按下")
    fresh=ctx._pixels()
    observed=time.monotonic()
    if proof.phase=="vine_chapter" or proof.kind=="红藤大厅挑战":
        # 上一角色和阿芙的挑战键位置相同。实际按下前再看角色本身，不能仅凭按钮轮廓通过。
        # 移动前已有完整原帧证明，不给这次移动发放点击许可。
        vision.check_timed_panel(fresh)
        if not moving and _vine_lobby(ctx,vision.recognized(fresh),fresh)!=proof.kind:
            raise NavChanged("大厅目标变化，未点击")
    elif proof.phase=="enter":
        _require(proof.kind=="enter")
        _confirm_enter(ctx,fresh,point)
    elif proof.phase in ("coffee_walk","coffee_open","vine_walk","vine_open"):
        # 活动只允许键盘单步，必须仍为原动作。不能由通用按钮的局部轮廓替代最后的活动复核。
        _require(not moving and point is None and proof.kind==proof.phase)
        _require(classify(ctx,vision.recognized(fresh),fresh)==proof.phase)
    elif proof.kind=="材料沙漏前进":
        _require(not moving and point is None and proof.phase=="book_walk")
        _book_motion(ctx,proof.frame,fresh)
    elif proof.phase in ("hero_walk","hero_open"):
        # 只针对键盘的单一步骤。两张整页都必须肯定是同一动作，最后再确认场景动态变化未替换交互。
        _require(not moving and point is None and proof.kind==proof.phase)
        page=vision.scan(fresh)
        _require(classify(ctx,page,fresh)==proof.phase)
        latest=ctx._pixels()
        try:
            _confirm_hero_gate(proof.phase,page,fresh,latest)
        except FrameUnclear as exc:
            # 只退回没有发出的移动。F 由独立入口检查，原帧、方向和按键凭据都不能复用。
            if proof.phase=="hero_walk":
                raise NavChanged("靠近前交互已变化，重新观察沙漏") from exc
            raise
    elif proof.phase=="seek":
        try:
            _confirm_seek(proof,fresh,point,moving)
        except vision.TimedOverlay as exc:
            raise SeekChanged("奖励点暂时遮挡，取消旧方向") from exc
    elif proof.kind=="实战":
        # 仅取消尚未发送的这一次动作。弹窗、改版、失焦、超时仍走停机逻辑。
        if not _fight(ctx,fresh):
            raise CombatChanged("战斗目标已改变，未发出本次按键")
    elif proof.kind=="计时制作":
        _require(_brew(ctx,fresh))
    else:
        # 业务已经识别页面。普通按钮只看原位图文的特征，光效暂时遮字时补读同一目标。
        # 鼠标移动不触发动作，不在此处再次扫描页面。费用与教学保留各自的实价或图层确认。
        if moving:
            return
        if proof.target is not None:
            button=_paid(ctx,vision.recognized(fresh),fresh)
            _require(max(abs(a-b) for a,b in zip(button,proof.target))<=8)
        elif proof.control is not None:
            _require(proof.control.near(_guided(ctx,vision.recognized(fresh),fresh)))
        elif _button_visible(proof.frame,fresh,point):
            vision.check_timed_panel(fresh)
        else:
            # 只有目标轮廓被遮挡或动作没有鼠标落点才需要重新分类，人物和菜单动画不再直接触发停机。
            _require(classify(ctx,vision.recognized(fresh),fresh)==proof.kind)
    _fresh(ctx,proof.kind)
