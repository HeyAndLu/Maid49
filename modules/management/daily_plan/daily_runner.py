"""日常计划的单窗口编排。先做任务，再领取免费项目，最后核实足迹五档。"""
import time

from modules.recovery import incidents, menu_recovery
from modules.daily_rewards import chores
from modules.daily_rewards.click_result import exhausted_read, observed_step
from modules.management.resources import energy_clock
from modules.daily_rewards import footprints
from modules.management.resources import receipts
from modules.dungeon.repeat import repeat
from modules.management.daily_plan import sequence
from modules.session.navigation import menu_return
from modules.management.daily_plan.daily_plan import COST, Plan


def validate(plan,settings):
    """启动之前核对固定日常范围，活动接手、行程、单独领取和其他步骤不能混入。"""
    if (type(plan) is not Plan or not settings.footprints or settings.resume or settings.level is not None
            or settings.build_deck or settings.vine_focus or settings.vine_level is not None or settings.tutorial_clues):
        raise ValueError("日常计划须确认活跃和足迹，只能使用本次列明的副本精力")
    if plan.has_hotel and settings.profile!=energy_clock.AUTO:
        raise ValueError("旅馆按账号保存周分和进度，请开启识别 UID")


def _hotel_visit(ctx,plan,row,limit,keep,*,resume):
    """原日常控制器在主菜单或首行历练页交接旅馆，付款许可仍限本次分配。"""
    from modules.hotel import dispatch as hotel
    from modules.management.orchestration import tasks
    from modules.hotel.hotel_camera import HotelController
    if (type(ctx) is not HotelController or ctx.task_id!="daily_plan" or not ctx._menu_owner
            or ctx._menu_owner!=ctx.cycle_owner or energy_clock.owner_mode(ctx._menu_owner)!=energy_clock.AUTO
            or ctx.energy_session.plan is not plan or not menu_recovery._ready(ctx)):
        raise RuntimeError("旅馆未接到本次日常的原号主菜单")
    receipts.require_settled(ctx)
    receipts.check_day(ctx)
    j=vars(ctx).get("journal")
    if j is not None and (j.active or j.pending or j.broken or j.deferred()):
        raise RuntimeError("上个旅馆步骤未结，先检查原任务")
    session=ctx.energy_session
    weekly=row is None
    if weekly:
        if not plan.hotel_weekly or limit and (not plan.hotel_energy or
                limit>plan.spend_limit-plan.maximum-session.hotel_extra):
            raise ValueError("超出本号补分时的体力分配")
        theme,level,books="辉煌岁月",4 if limit else 1,""
    else:
        current,left=session._allocated_row()
        if row is not current or not row.hotel or not 0<limit<=left:
            raise ValueError("当前旅馆关卡与收到的分配不一致")
        theme,book=row.hotel
        level,books=row.tier,book+"|"+row.other_book
    if limit and (not ctx.paid or not session.payment or not session.last or session.last.pending
                  or not ctx._menu_owner==session.key==ctx.ledger.owner or keep<session.reserve):
        raise RuntimeError("旅馆未绑定本单体力记录或原账号")
    order=tasks.Settings(profile=energy_clock.AUTO,auto_monthly=False,focus_game=ctx.auto_focus,
                         hotel_mode="单局",hotel_weekly=weekly,hotel_weekly_claim=weekly,
                         hotel_theme=theme,hotel_level=level,hotel_books=books,
                         hotel_continue=resume,hotel_lead=plan.hotel_lead,hotel_claim_energy=bool(limit),
                         hotel_budget=limit,hotel_reserve=keep if limit else 0)
    # 不复用任何上一局的局内判定。只在原单已回厅且无在途动作时释放变量。
    state=vars(ctx)
    for name in tuple(state):
        if name.startswith("hotel_"):
            state.pop(name)
    old=ctx.task_id,ctx.phase,ctx.paid,ctx.auto_monthly,ctx.story_allowed,ctx._opening_menu,ctx.claim_attempted
    previous_note=state.get("note")
    ctx._daily_hotel_row=row
    source=state.pop("_daily_hotel_training",None)
    ctx.hotel_from_training=row is not None and row is source
    ctx.hotel_confirmed=order.hotel_mode
    ctx.hotel_continue=order.hotel_continue
    ctx.task_id,ctx.phase="hotel","hotel"
    # 普通副本票据已结清。旅馆只使用本次行的预算和 Journal 实收，不取得普通副本领取资格。
    # 已由 require_settled 核清前笔。只隔离普通领取的历史标志，原单、送达记录和已结金额原样保留。
    ctx.paid=ctx.auto_monthly=ctx.story_allowed=ctx.claim_attempted=False
    ctx._opening_menu=True
    try:
        result=hotel.run(ctx,order)
        if not ctx.hotel_done_without_entry:
            menu_return.handoff(ctx)
        ctx.check()
        ctx._daily_at_menu=True
    except Exception as error:
        if getattr(ctx,"hotel_claims",None):
            incidents.signal(ctx,"receipt",error=error,pending=True,can_repeat=False)
            ctx._menu_preserved="旅馆已出现实收，未完成交接，保留原单不重刷"
        raise
    finally:
        ctx.task_id,ctx.phase,ctx.paid,ctx.auto_monthly,ctx.story_allowed,ctx._opening_menu,ctx.claim_attempted=old
        state.pop("_daily_hotel_row",None)
        if previous_note is None:
            state.pop("note",None)
        else:
            ctx.note=previous_note
    claims=tuple(ctx.hotel_claims)
    spent=session.credit_hotel(ctx,row,claims) if claims else 0
    if row is not None:
        ctx.log(result)
    return result,spent


def run_hotel_row(ctx,plan,row):
    """按冻结的体力安排执行当前两本启示。每场先结真实回执，再判断是否还有下一场。"""
    session=ctx.energy_session
    first=session.completed
    while True:
        ctx.check()
        current,left=session._allocated_row()
        if current is not row:
            return
        # 首行已在历练页。之后只有体力不足且有本次用药许可才从菜单再进历练。
        training=vars(ctx).get("_daily_hotel_training") is row
        balance=session.last.value
        if (not training and balance-session.reserve<60 and
                plan.stabilizers>vars(ctx).get("stabilizers_used",0) and
                not vars(ctx).get("_daily_stock_closed") and
                vars(ctx).get("_daily_initial_stock",plan.stabilizers)>vars(ctx).get("stabilizers_used",0)):
            balance=repeat._list_balance(ctx)
            if balance is None:
                return
            ctx._daily_at_menu=False
            ctx._daily_hotel_training=row
            training=True
        if training:
            balance=repeat._daily_supply(ctx,plan,balance)
            ctx.phase="hotel"
        budget=min(left,balance-session.reserve)//60*60
        if budget<60:
            vars(ctx).pop("_daily_hotel_training",None)
            return
        _,spent=_hotel_visit(ctx,plan,row,budget,session.reserve,
                             resume=plan.hotel_continue and session.completed==first)
        if ctx.hotel_skipped:
            if session.completed==first:
                session.skip_unavailable(ctx,row.stage)
            return
        if not spent:
            return


def _weekly_hotel(ctx,plan,*,free_only=False):
    """由旅馆统一判断本周满分和领奖回执。未完固定任务优先于可选的周分附加领取。"""
    from modules.weekly import weekly_plan
    from modules.hotel import dispatch as hotel
    session=ctx.energy_session
    if (vars(ctx).get("_daily_at_menu") and ctx._menu_owner==session.key==ctx.ledger.owner
            and hotel.weekly_settled(ctx,plan)):
        return hotel.WEEK_DONE
    resume=plan.hotel_continue
    while True:
        ctx.check()
        keep=session.reserve
        limit=0
        if (not free_only and plan.hotel_energy and session.last and not session.last.pending
                and session._allocated_row()[0] is None):
            missing=plan.unfinished(session.completed,skipped=session.skipped,held=session.held)
            keep+=missing.maximum if missing else 0
            limit=max(0,min(plan.spend_limit-plan.maximum-session.hotel_extra,session.last.value-keep))//60*60
        result,spent=_hotel_visit(ctx,plan,None,limit,keep,resume=resume)
        if (ctx.hotel_week==(weekly_plan.HOTEL_LIMIT,weekly_plan.HOTEL_LIMIT) or ctx.hotel_done_without_entry):
            return result
        if ctx.hotel_skipped:
            if not limit:
                return result
            free_only=True
        elif not spent:
            return result
        resume=False


@observed_step
def run(ctx,plan):
    """从已核号主菜单开始，末次漫游复核后由执行器收尾。返回本轮实际精力和足迹结果。"""
    from modules.management.orchestration import run_history, task_timing
    def publish(kind,data):
        """发送阶段编号或已核实的活跃表，不从输出文字猜测任务状态。"""
        notify=vars(ctx).get("on_update")
        if notify is not None:
            notify(kind,data)

    ctx.check()
    started=energy_clock.day(int(time.time()))
    publish("phase",1)
    if plan.cases:
        raise ValueError("周本必须先逐次核对，再执行普通计划")
    receipts.require_settled(ctx)
    if not plan.rows:
        from modules.weekly import weekly_plan
        weekly_done=plan.hotel_weekly and weekly_plan.hotel_week(
            ctx._menu_owner,book=ctx.energy_session.book)==weekly_plan.HOTEL_LIMIT
        if not plan.hotel_energy or weekly_done or not plan.spend_limit:
            result=[]
            if plan.hotel_weekly:
                publish("phase",2)
                result.append(_weekly_hotel(ctx,plan,free_only=True))
            task_timing.mark("free_finish")
            return _free(ctx,plan,started,result or ["本轮不刷普通副本"],publish)
    # 本次已明确安排普通本时先顺路只读设置，避免进历练、退回设置、再进历练。
    # 经典模式仍在实际有可分配体力时再改，配队、旅馆和纯免费任务不提前调整任何开关。
    if plan.rows and not plan.rows[0].hotel and vars(ctx).get("_menu_owner"):
        from modules.combat import combat, profiles
        from modules.session.navigation import panels
        if ctx.battle.style==profiles.FAST and not combat.confirmed(ctx):
            menu_recovery.route(ctx,lambda:panels._open_battle(ctx,inspect_only=True))
    origin=menu_recovery._scope(ctx)
    gap_owner=None
    try:
        before=_opening_balance(ctx,plan,started)
    except RuntimeError as error:
        session=vars(ctx).get("energy_session")
        if (not exhausted_read(ctx,error,origin) or session is None or session.plan is not plan
                or not session.key or session.key!=ctx.ledger.owner or session.last is not None
                or session.completed or session.allocated or session.skipped or session.held):
            raise
        gap_owner=session.key
    if gap_owner is not None:
        # 不把缺读当零余额，不分配、不用药、不新建余项。只在同号菜单安全交接后继续原勾选。
        menu_return.handoff(ctx)
        run_history.mark_skipped(ctx)
        publish("daily_balance_gap",gap_owner)
        task_timing.mark("free_finish")
        warnings=["本次体力未读清，未用药或执行消耗安排"]
        if plan.hotel_weekly:
            warnings.append(_weekly_hotel(ctx,plan,free_only=True))
        return _free(ctx,plan,started,warnings,publish)
    ctx.check()
    count,after=0,before
    publish("phase",2)
    receipts.require_settled(ctx)
    assigned=ctx.energy_session.freeze_daily_rows(ctx,plan,before)
    if assigned:
        ctx.phase="hotel" if assigned[0].hotel else "repeat"
        count,after=repeat.mixed(ctx,plan,before)
    elif plan.rows:
        ctx.log("现有体力不足本行所需，继续后续免费任务")
    # 只有结清最后一笔才可退出。余额、成本或目标不明确的异常沿原路径中止，不能假装是无精力。
    ctx.check()
    receipts.require_settled(ctx)
    if not vars(ctx).get("_daily_at_menu"):
        menu_return.handoff(ctx)
    session=vars(ctx).get("energy_session")
    result=[]
    if plan.hotel_weekly:
        result.append(_weekly_hotel(ctx,plan))
        if session.last:
            after=session.last.value
    task_timing.mark("free_finish")
    # 单次历练常只有成功回执，mixed 正确地把未实读的领后值留空。展示同次已结清的
    # 计算结果，不把它传回分配、收费或时钟，不为一句提示额外进出待办。
    receipt=session.last
    if (receipt and receipt.by_receipt and not receipt.pending and
            (after==receipt.value or after is None and count>0 and count==session.completed)):
        balance_note=f"按回执计算的领后体力 {receipt.value}/240，未计随后自然恢复"
    else:
        balance_note=f"体力 {after}/240" if after is not None else "体力余额待刷新"
    result.append(f"实际消耗 {count*COST+session.hotel_extra} 点 · {balance_note}")
    skipped=session.skipped if session is not None else ()
    if skipped:
        # 仅账本已排除的原关算跳过，不借用已领取份数。
        run_history.mark_skipped(ctx)
        result.append("目标未开放或不可直达，本轮跳过"+"、".join(skipped)+"，未扣这些副本的体力")
    held=session.held
    if (held>sum(row.amount for row in assigned if row.stage in skipped)
            or session.reserve!=plan.reserve+held or count!=session.completed):
        incidents.signal(ctx,"receipt",frame=ctx._frame)
        raise RuntimeError("实领份数或跳过保留量与本轮分配不符，未转入后续安排")
    missing=plan.unfinished(count,skipped=skipped,held=held)
    if missing and energy_clock.day(int(time.time()))==started:
        run_history.mark_remaining(ctx)
        detail="、".join(f"{row.stage} {row.challenges} 次（{row.amount} 点）" for row in missing.rows)
        result.append(f"等待恢复 · 尚余 {detail}，续跑前请重新确认")
    return _free(ctx,plan,started,result,publish,held=held)


def _opening_balance(ctx,plan,started):
    """只在第一笔分配前补读历练。核号换页后重取当前余额，不继承预估值。"""
    ctx.phase="training"
    repeat.open_training(ctx,sync=False)
    ctx.phase="energy_meter"
    try:
        return repeat.balance(ctx,opening=True)
    except energy_clock.ReadBalanceAgain:
        # 只重取第一笔仍未写账的体力，不重跑计划、活跃查询或任何领取。第二次必须在当前页核实同号。
        from modules.management.orchestration import feedback
        ctx.check()
        if energy_clock.day(int(time.time()))!=started:
            incidents.signal(ctx,"terminal")
            raise RuntimeError("核对体力期间游戏日已变化，未执行旧计划")
        receipts.require_settled(ctx)
        try:
            ctx.ledger.require_clear(receipts.preflight_topics("daily_plan",plan))
        except (RuntimeError,OSError) as error:
            incidents.signal(ctx,"receipt",error=error)
            raise
        feedback.detail(ctx,"ac_meter")
        ctx.log("账号已核实，回到历练重新读取体力")
        ctx.phase="training"
        repeat.open_training(ctx,sync=False)
        ctx.phase="energy_meter"
        return repeat.balance(ctx)


def _free(ctx,plan,started,result,publish,*,held=0):
    """执行计划的免费项，返回结果。held 为地图不可达而保留的体力，不能计入已花费用。"""
    from modules.management.orchestration import run_history
    ctx.log(" · ".join(result))
    # 地产领取本身会产生任务进度。邮件、阶段与行令处理结束后再取漫游任务分。
    ctx.activity_result=None
    previous=None
    missed=[]
    publish("phase",3)
    for key in plan.steps:
        ctx.check()
        if key=="daily":
            publish("phase",4)
        if previous is not None:
            sequence.handoff(ctx,previous,key)
        ctx.phase=key
        message=sequence.free_item(ctx,key,marks=key=="daily")
        ctx.check()
        receipts.require_settled(ctx)
        ctx.log(message)
        # 只有已核实的安全跳过才继续下一项，回执待核和急停沿用运行器原处理。
        if message.startswith("跳过"):
            run_history.mark_skipped(ctx)
            missed.append(key)
            result.append(message)
        previous=key
    # 当前分不够仍有价值，必须给出明确缺口；不能拿开局读数或「当前没亮灯」代替末次回读。
    final=ctx.activity_result
    if not isinstance(final,footprints.Meter) or final.ready or final.score>=footprints.GOAL and not final.complete:
        incidents.signal(ctx,"daily")
        raise RuntimeError("活跃或足迹尚待核对，未确认本次领取结果")
    if energy_clock.day(int(time.time()))!=started:
        result.append("跨过凌晨 4 点，以下为新游戏日读数，上一日余项不再续排")
    # 第一轮确实读到不足 100 才进入补活跃。主动清空和补活跃互斥，每天单号分别有到账保护。
    if (energy_clock.day(int(time.time()))==started
            and (plan.travel=="drain" or plan.travel=="boost" and final.score<footprints.GOAL)):
        from modules.coffee import daily_coffee
        ctx.check()
        receipts.require_settled(ctx)
        message,played=daily_coffee.run(ctx,plan.travel,started)
        receipts.require_settled(ctx)
        result.append(message)
        ctx.log(message)
        ctx.check()
        if (failed:=vars(ctx).get("_coffee_failed_closed")) is not None:
            run_history.mark_skipped(ctx)
            publish("coffee_unmet",(failed.owner,failed.level))
        if energy_clock.day(int(time.time()))!=started:
            incidents.signal(ctx,"terminal")
            raise RuntimeError("营业期间跨过凌晨四点，未追加其他任务")
        # 同一日已实领五档，营业后不再进待办。未达标、记录改变或未结营业仍走原复查。
        if played and final.complete and ctx.activity_result is final and failed is None:
            ctx.log("本轮营业前已实读足迹 5/5，直接回主菜单，活跃沿用营业前读数")
        elif played or ctx.activity_result is not final or failed is not None:
            # 回到漫游页复核活跃及五档奖励，读数不增加也不再进入咖啡。
            previous=final
            menu_return.handoff(ctx)
            ctx.phase="daily"
            ctx.activity_result=None
            ctx.log(chores.run(ctx,"daily",footprints=True))
            receipts.require_settled(ctx)
            final=ctx.activity_result
            if (not isinstance(final,footprints.Meter) or final.ready or final.score<previous.score
                    or not set(previous.opened)<=set(final.opened) or final.score>=footprints.GOAL and not final.complete):
                incidents.signal(ctx,"daily")
                raise RuntimeError("营业后的活跃或领取记录有变化，请核对当前账号")
    # 只在最后一次足迹回读后标记，避免把营业补足前的分数写成最终余项。
    if not final.complete:
        run_history.mark_remaining(ctx)
    # 当天接续的终态要保留早先跳过的项目。round_result 仍只报本段实领和本段跳过。
    if getattr(ctx.stop,"_maid49_daily_prior_skips",False) is True:
        run_history.mark_skipped(ctx)
    if vars(ctx).get("energy_session") is None:
        publish("activity",final)
    # 此消息只用于给本轮任务定结论。界面显示仍由带账号归属的同步消息负责。
    publish("activity_result",final)
    # 编排器只采纳执行器成功返回的同号结算，不从日志文本推断是否跑完副本。
    session=vars(ctx).get("energy_session")
    if session is not None:
        # 跳过的关名单列给编排器，不借用已领份数，也不靠解析日志决定是否唤醒。
        publish("round_result",(session.key,session.completed,session.last,started,final.complete,
                                session.skipped,held,tuple(missed)))
    result.append(final.describe())
    if not final.complete:
        result.append("本轮到这里，剩余活跃等下次日常")
    return "\n".join(result)
