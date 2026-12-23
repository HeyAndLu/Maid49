"""按本次计划逐局挑战。同一行优先领两份，成功回执只推进本行实际份数。"""
import time

import vision
from devtools import beacon, combat, energy, field, supplies, frame_wait, receipts
from devtools.quota import Quota
from devtools import menu_recovery


def validate(plan, *, stage="实战锻炼"):
    """从界面本次确认的副本、单价、保留量和次数创建独立预算。只允许固定单价。"""
    if not isinstance(plan, tuple) or len(plan) != 3 or type(plan[0]) is not int or plan[0] != 30:
        raise ValueError("连续刷本每份单价须为 30 点")
    return Quota(plan[1], plan[2],stage=stage)


def _tab_sample(frame, page=None):
    """返回待办页名、候选按钮和已读整页。局部命中时不推断画面里还有其他入口。"""
    if page is None:
        # 进入待办后背景还在运动，先用三个固定框。失败时在同一张图上读全页，排除弹窗。
        if energy.training_header(frame):
            return "历练",None,None
        if energy.roam_tabs(frame):
            return "城中漫游",vision.Label("历练",*energy.TAB_POINT),None
        page=vision.scan(frame)
    page=energy.navigation(page)
    title=energy.agenda_title(page)
    if not title and page.only(("待办事项",),(65,20,245,65)) and energy.roam_tabs(frame):
        return "城中漫游",vision.Label("历练",*energy.TAB_POINT),None
    if title in ("作战范式","希尔伯特旅馆","假想实验"):
        return title,field.target(page,"training",frame),page
    return title,energy.training_tab(frame,page) if title=="城中漫游" else None,page


def _shortcut_origin(page):
    """快捷键后只承认完整主菜单或空闲城市。过渡标题、弹窗和残留任务画面都不作为回退依据。"""
    if page is None or page.has("待办事项") and not page.main_menu():
        return None
    vision.clear_navigation(page)
    if page.main_menu() and not page.world():
        return "主菜单"
    if page.world() and not page.main_menu() and not page.indoors():
        return "城市"
    return None


def _after_claim(ctx):
    """只给已成功退出副本、正在核账的同一份日常收据使用 F2 入口，不能放宽余额或消费判据。"""
    data=vars(ctx)
    token=data.get("cost_token")
    return (data.get("task_id")=="daily_plan" and getattr(ctx,"phase",None)=="reconcile"
            and data.get("paid") is True and data.get("_sent") is True
            and isinstance(token,receipts.Ticket) and token.name=="repeat" and bool(token.owner)
            and token is data.get("_payment") and token.owner==getattr(data.get("ledger"),"owner",None))


def open_training(ctx,*,sync=True):
    """只在读取历练入口失败时回菜单。调用方的同一份精力和计划预算不因导航重新计算。"""
    return menu_recovery.route(ctx,lambda:_open_training(ctx,sync=sync))


def _open_training(ctx,*,sync=True):
    """从城市、主菜单或待办打开历练。sync 只允许独立刷新时顺路同步漫游，补读返回时不重做概览。"""
    from devtools import duel
    # 短暂黑屏和刚进城时尚未出现的菜单都可以等。不能以未知页面为起点。
    recent=vision.recent(ctx)
    # 免费刷新刚进城时，室内快捷键常比人物和小地图晚出现。与菜单导航共用最多六帧的观察预算。
    for start in vision.samples(ctx,initial=recent[0] if recent and energy.agenda_title(energy.navigation(recent[1])) else None):
        if start is None:
            continue
        page=energy.navigation(vision.recognized(start))
        if _free_read(ctx) and page.has("日常营业","峰值营业") and not page.world():
            # 旧版行程更新可能留在工坊列表。真实列表才可返回，制作、结算与补充弹窗全部保留。
            from devtools import affairs,travel_clock
            if affairs.target(page,"coffee_back",start):
                page,start=travel_clock.leave_listing(ctx,(page,start))
                page=energy.navigation(page)
        try:
            if (energy.agenda_title(page) or page.world() or page.main_menu()
                    or page.only(("待办事项",),(65,20,245,65)) and energy.roam_tabs(start)):
                break
        except vision.TimedOverlay:
            continue
    else:
        raise menu_recovery.Unreadable("未确认城中漫游、历练或主菜单，未输入")
    # 免费更新已实测待办为 F2。日常每一局结算退出并确认空闲城市后，也可省去主菜单这一步。
    # 先冻结入口条件，后面的按钮会改变阶段代号。其他流程仍保留原先的操作顺序。
    direct=(_free_read(ctx) and not page.indoors()) or _after_claim(ctx) or vars(ctx).get("reward_returned") is True
    if page.world() and not direct:
        field.step(ctx,"menu")
        page=frame_wait.wait_for(ctx,lambda p:p.main_menu(),"主菜单",missing=menu_recovery.Unreadable)
    opened=page.world() or page.main_menu()
    if opened:
        field.step(ctx,"todo" if page.world() else "agenda")
        # 游戏按键已发出。第一帧只等短暂展开，识别未命中仍会继续看新画面。
        ctx.wait(.24)
    # 最多一次菜单备用路径，仅当新画面连续两次证实仍在原地。不会再进入收费或奖励确认。
    shortcut=page.world() and direct
    last_origin=None
    overview=sync and _free_read(ctx) and vars(ctx).get("energy_session") is not None
    # 头三张图给展开动画快速采样，后续五次按递增间隔重新核对。快捷键已经发出，不能补发。
    for attempt in range(3+vision.MAX_RETRIES):
        ctx.check()
        if attempt>=3:
            if not vision.wait_retry(ctx,attempt-2):
                break
        elif attempt:
            ctx.wait(.085)
        if not opened and not attempt:
            # 起点已是漫游或历练时直接利用这一张图。既不再按 F2，也不再扫同一张整页。
            frame=start
            observed=page
        else:
            frame=duel.sample(ctx)
            if frame is None:
                last_origin=None
                continue
            observed=None
        try:
            title,button,observed=_tab_sample(frame,observed)
        except vision.TimedOverlay:
            last_origin=None
            continue
        if title or button:
            # 已经看见待办就不再开菜单，即使动画中又出现城市场景。
            shortcut=False
        if shortcut and attempt<=4:
            # 给切换页签留至少三个观察机会。连续两个新画面确认仍在原处才走菜单，不重按 F2。
            origin=_shortcut_origin(observed)
            if origin and origin==last_origin:
                shortcut=False
                ctx.check()
                ctx.log("待办快捷键未打开页面，改从主菜单进入")
                if origin=="城市":
                    field.step(ctx,"menu")
                    frame_wait.wait_for(ctx,lambda p:p.main_menu(),"主菜单",missing=menu_recovery.Unreadable)
                field.step(ctx,"agenda")
                ctx.wait(.24)
                continue
            last_origin=origin
        if overview and title in ("城中漫游","历练","作战范式","希尔伯特旅馆","假想实验"):
            # 仅独立更新时顺路核对活跃和足迹。补读后重新确认当前页签，不拿旧帧执行点击。
            from devtools import chores
            overview=False
            if chores.sync_overview(ctx,frame,observed,title):
                continue
        if title=="历练":
            return
        if not button:
            continue
        # 本帧三处局部文字都通过时，沿用固定导航的证据，不让低分的整页标题覆盖小框结论。
        # 只有移动前被打断才能重新观察，按下后只等目标页，不能再次点页签或任何奖励行。
        ctx.phase="training"
        ctx.check()
        if title=="城中漫游" and observed is None:
            from devtools import screen_guard
            ctx._local_nav=(frame,"training",energy.TAB_POINT)
            try:
                ctx.click(*energy.TAB_POINT)
            except screen_guard.NavChanged:
                continue
            finally:
                ctx._local_nav=None
        else:
            ctx.click(*energy.TAB_POINT)
        frame_wait.wait_for(ctx,lambda p:energy.agenda_title(p)=="历练","历练页",missing=menu_recovery.Unreadable)
        return
    raise menu_recovery.Unreadable("未确认城中漫游或历练页，未切换页签")

def _free_read(ctx):
    """仅独立读数且没有消费或悬账才可使用免费任务的局部快速路径。"""
    return (vars(ctx).get("task_id")=="energy_read" and not vars(ctx).get("paid")
            and vars(ctx).get("cost_token") is None and not vars(ctx).get("_payment"))


def _training_value(ctx):
    """传入当前控制器，返回历练页实读体力。只读当前画面，不记账、不点加号。"""
    recent=vision.recent(ctx)
    def reading(frame):
        """同一张图读到冲突时作废整组。后续只重读历练页标题和右上角的实际精力。"""
        if recent and frame is recent[0]:
            energy.check_agenda_panel(frame)
            return energy.training_balance(*recent)
        return energy.followup(frame)
    current=vision.steady_value(ctx,reading,initial=recent[0] if recent else None)
    if current is None:
        raise menu_recovery.Unreadable("未读清历练页右上角的精力数字，未记账")
    ctx.check()
    return current


def balance(ctx,*,opening=False):
    """读取当前历练页并返回体力。opening 仅供正式日常开局，独立刷新可在查看时钟前重新核号。"""
    from devtools import energy_clock
    def refresh():
        """首轮只读当前页；发生菜单纠错才重新打开历练，不重新做漫游、分配或补充。"""
        nonlocal first
        if not first:
            open_training(ctx,sync=False)
            ctx.phase="energy_meter"
        first=False
        return _training_value(ctx)
    first=True
    current=menu_recovery.route(ctx,refresh)
    # 这里只做计划分配和恢复时间记录。真正的单价、剩余份数由领奖页的报价决定。
    ctx.check()
    if opening:
        # 在原有双帧核对上允许一次换页补读。若原读数过期，直接交给日常开局重取，绝不回传旧值。
        ctx.energy_session.read(ctx,current,opening=opening)
    elif _free_read(ctx) and vars(ctx).get("energy_session") is not None:
        # 只由独立刷新校时。日常、周本、连刷与领后复核仍只读原余额，绝不额外打开面板。
        from devtools import refill
        try:
            current,clock=refill.read_clock(ctx,current)
        except energy_clock.ReadBalanceAgain:
            # 原先能读体力、编号难辨时，查看时钟前会尝试换页。返回后只读一次新余额，不重开预览。
            from devtools import feedback
            ctx.check()
            feedback.detail(ctx,"ac_clock")
            ctx.phase="training"
            open_training(ctx,sync=False)
            ctx.phase="energy_meter"
            current,clock=_training_value(ctx),None
        ctx.energy_session.read(ctx,current,clock=clock)
    else:
        energy_clock.observe(ctx,current,pending=vars(ctx).get("cost_token") is not None)
    return current


def _leave_training(ctx):
    """历练余额已读时直接沿用左上方标题，Esc 后等城市或主菜单。"""
    from devtools import duel,panels
    ctx.phase = "agenda_back"
    free = _free_read(ctx)
    recent=vision.recent(ctx)
    if not recent or energy.agenda_title(recent[1])!="历练":
        for frame in vision.samples(ctx):
            try:
                if frame is not None and energy.training_header(frame):
                    break
            except vision.TimedOverlay:
                continue
        else:
            raise RuntimeError("没有读到历练页，未返回")
    ctx.check()
    ctx.key("esc", .075)
    if free:
        # 免费读数到此已结束，返回后的固定快捷键或菜单只用于报告成功，不能给下一步授权。
        ctx.wait(.22)
        frame=duel.sample(ctx)
        if vision.clear_frame(frame):
            result=vision.exploration(frame) or panels.fixed(frame,"agenda")
            ctx.check()
            if result and (result.main_menu() or result.world()):
                return result
    return frame_wait.wait_for(ctx, lambda p: p.main_menu() or p.world(), "主菜单或城市")


def _from_menu(ctx,page):
    """从队伍页或历练退回的入口核实一次简化模式，沿菜单直接去历练，不重复开关待办。"""
    from devtools import panels
    if page.world():
        field.step(ctx,"menu")
    elif not page.main_menu():
        raise RuntimeError("需要从城市或主菜单确认本轮战斗设置")
    changed=panels.simple(ctx)
    panels.wait_click(ctx,"agenda")
    panels.wait_click(ctx,"training")
    panels.wait_page(ctx,lambda p:field.target(p,"agenda_back"),"历练页",region="materials")
    return changed


def prepare(ctx):
    """已核实的窗口直接沿用，首次进本才离开历练检查简化模式。"""
    if combat.confirmed(ctx):
        ctx.log("本轮已确认战斗设置，直接使用当前历练页")
        return False
    return _from_menu(ctx,_leave_training(ctx))


def run(ctx, quota, *, tier=None, refill_keep=None, threshold_mode=False):
    """在控制器 ctx 上执行 quota 指定的副本和 tier 难度，返回已核账份数与余额。

    refill_keep 为本次须保留的体力药瓶数，None 表示不补充。threshold_mode 启用开战阈值，默认按原次数。
    """
    from devtools import daily_plan,refill,tiers
    if not isinstance(quota, Quota) or quota.planned is not None:
        raise ValueError("请重新确认本次连刷的停止条件")
    # 阈值模式的上限来自一条满精力。外层用开战线减去单份费用作为保留量，原命令行仍用次数预算。
    if type(threshold_mode) is not bool or threshold_mode and (
            ctx.task_id!="repeat" or not ctx.paid or quota.limit!=daily_plan.MAX_RUNS
            or quota.reserve+daily_plan.COST>energy.MAX_ENERGY):
        raise ValueError("请检查连刷的体力停止条件")
    stock_plan=None
    if refill_keep is not None:
        # 在任何导航前排除错误的参数和日常计划。None 档位仍按各副本原有默认规则处理。
        refill.check_repeat(ctx,quota,refill_keep)
        stock_plan=refill.RepeatStock(refill_keep,threshold_mode)
        if tier is not None:
            tiers.validate(tier)
    open_training(ctx)
    current = balance(ctx)
    if threshold_mode:
        return _by_threshold(ctx,quota,current,tier,stock_plan)
    prepared=False
    if refill_keep is not None and refill.useful(quota,current,refill.MAX_BOTTLES):
        # remaining 首次调用就冻结份数，故先确认阵容及简化模式，再用历练页的新读数逐瓶核算。
        # 满足预算或无法无溢出地增加整份时跳过面板。补充只在首场之前进行，出战后不再追加。
        ctx.log(f"当前精力 {current}/240，连刷上限 {quota.limit} 份，核对稳定剂库存并保留 {refill_keep} 瓶")
        prepare_team(ctx,quota.stage)
        ctx.check()
        current=refill.apply_repeat(ctx,quota,stock_plan,current,0)
        ctx.phase="repeat"
        prepared=True
    if not quota.remaining(current):
        detail=f"使用稳定剂 {vars(ctx).get('stabilizers_used',0)} 瓶，未进本" if prepared else "未改设置或进本"
        return f"当前精力 {current}/240，保留 {quota.reserve} 点后可打 0 次，{detail}"
    source="补充核对后精力" if prepared else "初始精力"
    ctx.log(f"{source} {current}/240，本次最多 {quota.planned} 份，保留 {quota.reserve} 点")
    # 补充前已检查的模式只在失效后重查。导航期间只允许缩减次数，不能借自然恢复扩充授权。
    if not prepared or not combat.confirmed(ctx):
        prepare(ctx)
    if vars(ctx).get("paid") is not True:
        current = balance(ctx)
    current=_play(ctx,quota,current,tier)
    # 仅展示确实结清的用药次数。库存仍以游戏显示为准，不把预估余量作为本次结果。
    summary=f"已核账 {quota.completed} 份，消耗 {quota.spent} 点，按奖励回执剩余 {current}/240"
    if refill_keep is not None:
        summary+=f"，使用稳定剂 {vars(ctx).get('stabilizers_used',0)} 瓶"
    return summary


def _by_threshold(ctx,quota,current,tier,stock_plan):
    """按控制器 ctx、首段预算 quota、余额 current、选阶 tier 和可选库存计划 stock_plan 连刷，返回结算摘要。"""
    from devtools import daily_plan,refill
    # 每份开战前至少有单价和保留量之和。双倍按同一保留线核算，第二份也要达到开战条件。
    threshold=quota.reserve+daily_plan.COST
    game=ctx.game
    session=ctx.energy_session
    owner=session.key
    total=0
    # 每段至少核账一份。即使库存框读到合法最大值，循环也有上界，首次读清后再收紧到实际可用库存。
    ceiling=daily_plan.MAX_RUNS+refill.MAX_KEEP*(refill.GAIN//daily_plan.COST)
    for _ in range(ceiling):
        ctx.check()
        if (ctx.game is not game or ctx.energy_session is not session or not owner
                or session.key!=owner or ctx.ledger.owner!=owner or session.completed!=total
                or session.plan is not None or ctx.party_stage!=quota.stage):
            raise RuntimeError("原游戏、账号、副本或累计份数不符，停止连刷")
        if current<threshold:
            # 体力达到开战线时完全不看药箱。无药可用或每种补法都无法无溢出地够一份时结束。
            if stock_plan is None or stock_plan.available==0:
                break
            if not refill.useful(quota,current,refill.MAX_BOTTLES):
                ctx.log("无法在体力不超过 240 点的前提下补到开战线，停止连刷")
                break
            prepare_team(ctx,quota.stage)
            current=refill.apply_repeat(ctx,quota,stock_plan,current,total)
            ctx.phase="repeat"
            if current<threshold:
                break
        # 每段独立冻结当前可支付的整份数。自然恢复或库存改变都不能提高首次读库存时锁定的总上限。
        if stock_plan is not None:
            left=stock_plan.limit-total
            if left<=0:
                break
            if left<quota.limit:
                quota=Quota(quota.reserve,left,stage=quota.stage)
        if not quota.remaining(current):
            break
        prepare_team(ctx,quota.stage)
        ctx.phase="repeat"
        ctx.log(f"连刷已核账 {total} 份，当前体力 {current}/240，低于 {threshold} 点时检查能否继续")
        current=_play(ctx,quota,current,tier)
        ctx.check()
        # 最后一次领取必须已结清，成功页点退出并确认回城。缺凭据、失焦或中断一律不得派生下一段。
        total+=quota.completed
        if (not quota.tier or quota.pending or quota.completed!=quota.planned or session.completed!=total
                or vars(ctx).get("reward_returned") is not True
                or any(vars(ctx).get(key) is not None for key in ("_again","_payment","cost_token","_reward_quote"))):
            raise RuntimeError("未核实连刷本段全部回执或返回城市，停止续刷")
        if stock_plan is None or stock_plan.available==0:
            break
        if stock_plan.initial is not None and total>=stock_plan.limit:
            break
        # 复用已确认回城后的待办入口，读实数时再双帧验号。下一段传入首次实选阶，不能重新选最高阶。
        ctx.ledger.require_clear(("repeat","refill"))
        open_training(ctx)
        # 只有真实退城、再次核实历练、同号和最后收据都结清后，前一段的开页标志才能结束。
        if (vars(ctx).get("_sent") is not True or not _row_clear(ctx) or ctx.ledger.owner!=owner
                or session.key!=owner or session.completed!=total or quota.pending):
            raise RuntimeError("上一段奖励仍待核对，未继续连刷")
        ctx._reward_opened=False
        ctx.reward_returned=False
        ctx.phase="energy_meter"
        current=balance(ctx)
        tier=quota.tier
        quota=Quota(quota.reserve,daily_plan.MAX_RUNS,stage=quota.stage)
    # 汇总只用各段结清的份数和瓶数，不把体力药恢复值混入每日消耗统计。
    source="按回执剩余体力" if vars(ctx).get("reward_returned") else "历练页体力"
    summary=f"已核账 {total} 份，消耗 {total*daily_plan.COST} 点，{source} {current}/240"
    if stock_plan is not None:
        summary+=f"，使用体力药 {stock_plan.used} 瓶"
    return summary


def prepare_team(ctx,stage):
    """从历练为首个副本确认当前阵容和战斗设置。保持在历练页，不花精力或使用物品。"""
    from devtools import lineup,profiles
    # 补充精力之前也复用这一步，避免阵容无法识别却提前消耗物品。
    ctx.party_stage=stage
    if ctx.battle.style==profiles.TEAM and ctx.formation is None:
        ctx.formation=lineup.prepare(ctx,ctx.battle)
        # 自动读队通常已回城市或菜单。在这里直接核对设置，少进出一次历练。
        page=vision.recognized(ctx._frame).safe()
        if not combat.confirmed(ctx) and (page.world() or page.main_menu()):
            _from_menu(ctx,page)
        else:
            open_training(ctx)
            prepare(ctx)
    elif not combat.confirmed(ctx):
        prepare(ctx)


def _row_clear(ctx):
    """检查今日计划 ctx 是否没有在途报价、领取、回执或再战，返回布尔值，不清理任何凭据。"""
    state=vars(ctx)
    return (state.get("run_record") is not None and not ctx.run_record.pending
            and not any(state.get(key) is not None for key in
                        ("_payment","cost_token","_reward_quote","_reward_delivery","_reward_success",
                         "_reward_result","_again","_replay_stage","_dungeon_entry")))


def _row_marker(ctx):
    """记录当前行出发前的入场与消费状态，返回可与地图退回后直接比较的只读标记。"""
    state=vars(ctx)
    return (state.get("last_dungeon"),state.get("_sent"),ctx.claim_attempted,state.get("stabilizers_used",0))


def mixed(ctx,plan,observed):
    """从历练页执行 plan，以 observed 冻结本轮总额度，返回真实已领份数及余额。"""
    from devtools import daily_plan,panels
    if type(plan) is not daily_plan.Plan:
        raise ValueError("必须先确认本次日常计划")
    ctx.check()
    rows=plan.allocate(observed)
    ctx.log(f"本次精力 {observed}/240，保留 {plan.reserve} 点 · "+plan.describe(observed))
    if not rows:
        return 0,observed
    prepare_team(ctx,rows[0].stage)
    current=observed if vars(ctx).get("paid") is True else balance(ctx)
    completed=0
    # 固定初始余额能支付的次数。若准备期间余额下降，此处一次截短，不能等后续恢复再扩充。
    left=energy.budget(current,daily_plan.COST,plan.reserve,sum(row.runs for row in rows))
    # 只遍历首次实际分配的行。若准备期间余额下降，先按相同顺序缩减。
    # 跳过行的体力留在账号内，不把它转到未获分配的关卡，也不增加后行份数。
    for position,row in enumerate(rows,1):
        ctx.check()
        count=min(row.runs,left)
        if not count:
            break
        # left 是尚未分配的份数，已发消费只由 quota、completed 和回执单独计算。
        left-=count
        ctx.party_stage=row.stage
        quota=Quota(plan.reserve,count,stage=row.stage)
        if not quota.remaining(current):
            break
        ctx.log(f"精力计划 {position}/{len(plan.rows)} · {row.stage} · 本段最多 {count} 份")
        before=_row_marker(ctx)
        try:
            current=_play(ctx,quota,current,row.tier)
        except panels.TravelUnavailable:
            # 仅同名地图双帧确认、已经安全退出且本行未入场，才可排除这一行。临时识别失败原样上抛。
            ctx.check()
            session=vars(ctx).get("energy_session")
            if (ctx.task_id!="daily_plan" or not ctx.paid or session is None or session.plan is not plan
                    or ctx.phase not in ("material_back","gear_back") or ctx.party_stage!=row.stage
                    or quota.tier is not None or quota.pending or quota.completed or session.completed!=completed
                    or vars(ctx).get("_reward_opened") or before!=_row_marker(ctx) or not _row_clear(ctx)):
                raise
            # 地图可能退到城市、主菜单或历练。统一回到可读号的历练页，末行也能沿原路径退出收免费项。
            ctx.ledger.require_clear(tuple(receipts.CHARGES))
            ctx.phase="training"
            open_training(ctx)
            ctx.check()
            if before!=_row_marker(ctx) or not _row_clear(ctx):
                raise
            session.skip_unavailable(ctx,row.stage)
            ctx.log(f"跳过{row.stage} · 地图未开通快速移动，本行未进本、未扣体力")
            ctx.phase="repeat"
            continue
        ctx.check()
        if quota.pending or vars(ctx).get("cost_token") is not None:
            raise RuntimeError("上一笔精力尚未核对，不切换副本")
        completed+=quota.completed
        if quota.completed!=count:
            # 当前行没有全部满足时立即结束，不能把它的额度转送到后面的其他关卡。
            break
    return completed,current


def _result_action(ctx,quota,current):
    """按剩余预算选择成功页固定按钮，返回是否已经点击再战。"""
    from devtools import duel
    # 这里只接受已经核账的同一场。结果页标题没有副本名，不能靠它把下一行或待核凭据变成再战许可。
    if (vars(ctx).get("last_dungeon")!=(quota.stage,quota.tier) or not quota.completed or quota.pending
            or any(vars(ctx).get(key) is not None for key in ("_payment","_reward_quote","cost_token","_again"))):
        raise RuntimeError("原副本、档位或本轮核账状态不符，未操作结算页")
    again=quota.remaining(current)>0
    phase="book_again" if again else "book_exit"
    cached=vars(ctx).get("_reward_result")
    # 成功标题、退出和再来一次不一定同时出现。给按钮三秒淡入，每 80 毫秒只补读同一张结算页。
    timeout,interval=3.,.08
    end=time.monotonic()+timeout
    for attempt in range(int(timeout/interval)+2):
        ctx.check()
        if attempt:
            ctx.wait(interval)
        if time.monotonic()>=end:
            break
        if not attempt and cached and cached[0] is ctx._frame and ctx.frame_epoch==ctx.focus_epoch:
            frame,page=cached
        else:
            frame=duel.sample(ctx)
            if frame is None:
                continue
            # 每五帧扩大一次固定框，兼容按钮滑入。不得用可见的另一个按钮替代本行预定的操作。
            page=supplies.result_page(frame,expanded=attempt%5==2)
        if page.safe().blocking_notice():
            raise RuntimeError("结算页出现其他操作提示，已保留成功记录")
        button=field.target(page,phase)
        ctx.check()
        if not button or frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
            continue
        ctx._reward_result=(frame,page)
        ctx.phase=phase
        ctx._again=quota if again else None
        sent=False
        try:
            ctx.click(button.x,button.y)
            sent=True
        finally:
            ctx._reward_result=None
            # 只有正常返回的唯一一次点击才能把再战交给下一轮。中断时保留原核账，不补点也不重新进本。
            if not sent:
                ctx._again=None
        return again
    raise RuntimeError("尚未看到结算按钮，保留成功记录，未重新传送")


def _receive(ctx,quota):
    """按本行剩余份数领一次。实机收到成功页后直接记账，下一场不再从历练页单独查询精力。"""
    from devtools import task_timing,energy_clock
    supplies.single(ctx, quota=quota)
    token=vars(ctx).get("cost_token")
    if vars(ctx).get("paid") is True:
        # 只有本轮已发出的一次领取和完整「历练成功」回执才到达此处。无回执或失焦仍保留锁。
        if (not isinstance(token,receipts.Ticket) or token.name!="repeat" or token is not vars(ctx).get("_payment")
                or vars(ctx).get("_sent") is not True or not quota.pending or not quota.tier
                or quota.due!=token.before-token.cost or token not in ctx.ledger.pending()):
            raise RuntimeError("本次领取凭据不符，不重发")
        current=quota.due
        task_timing.mark("settle_balance")
        receipts.finish(ctx,token,current,settle_plan=True)
        quota.settle(current)
        ctx.cost_token=None
        ctx.log(f"成功领取 {token.cost//30} 份，本行累计 {quota.completed} 份，消耗 {token.cost} 点，按回执剩余 {current}/240")
        task_timing.mark("finish_round")
        if _result_action(ctx,quota,current):
            ctx.log("同一副本还有份数，已点再来一次")
            return current
        ctx.phase="reconcile"
        frame_wait.wait_for(ctx,lambda p:p.world() and not p.has("历练成功","领取奖励"),"返回城市",24)
        # 后续免费日常、另一行副本和阈值续段共用这一处收尾。实际回到城市、同号且本轮无待核后才结束旧 F。
        session=ctx.energy_session
        if (ctx._sent is not True or not _row_clear(ctx) or quota.pending or not session.key
                or session.key!=ctx.ledger.owner or not session.completed or not session.last or session.last.pending):
            raise RuntimeError("回城后上场奖励仍待核对，未重进或领取")
        ctx.ledger.require_clear(("repeat",))
        ctx._reward_opened=False
        ctx.reward_returned=True
        return current
    # 兼容无实机消费凭据的旧调用，不授予再战。
    field.step(ctx, "book_exit")
    ctx.phase = "reconcile"
    frame_wait.wait_for(ctx, lambda p: p.world() and not p.has("历练成功", "领取奖励"),
                    "退出历练后返回城市", 24)
    open_training(ctx)
    ctx.phase = "reconcile"
    current = balance(ctx)
    task_timing.mark("settle_balance")
    quota.settle(current)
    # 精确相差 30 点才可结束之前的待核对记录。写回失败也不进入下一场。
    from devtools import energy_clock
    # 先提交余额、剩余计划和周常，再结束本次动作。缺结果不重放，余额以下次刷新为准。
    energy_clock.observe(ctx,current,settled=True)
    receipts.finish(ctx,vars(ctx).get("cost_token"),current)
    ctx.cost_token=None
    task_timing.mark("finish_round")
    ctx.log(f"第 {quota.completed} 局核账通过，累计 {quota.spent} 点，现有 {current}/240")
    return current


def _play(ctx,quota,current,tier):
    """从历练页开始，逐场运行同一副本并精确核账，返回已结清的最后余额。"""
    from devtools import task_timing
    try:
        for index in range(quota.planned):
            ctx.check()
            if quota.remaining(current) == 0:
                break
            # 同行再战直接进入战斗。只有换到下一行时才重新打开历练。
            again=vars(ctx).get("_again") is quota
            if not again and vars(ctx).get("reward_returned") is True:
                open_training(ctx)
                if vars(ctx).get("_reward_opened") or not _row_clear(ctx):
                    raise RuntimeError("上一行奖励仍待核对，未切换副本")
                ctx.reward_returned=False
            # 单局从确定有预算开始，核账和持久化都完成才能记作结束。计时不作为结算依据。
            task_timing.mark("begin_round")
            from devtools import tiers,panels,gear,material_cards
            # 最高档只在首局解析一次。后续以已核对的具体档位为准，不随解锁而变更。
            selected=quota.tier if quota.tier is not None else tier
            label=tiers.title(1 if selected is None else selected)
            ctx.log(f"{quota.stage}{label} · 第 {quota.completed+1}/{quota.planned} 份，精力 {current}/240")
            if again:
                from devtools import duel
                # 沿用刚完成的关卡和档位，只消费一次再战标记，不能因动画超时回去重新传送。
                ctx._again=None
                ctx._reward_opened=False
                ctx.gear_stage=quota.stage if quota.stage in gear.NAMES else None
                ctx.material_stage=quota.stage if not ctx.gear_stage and quota.stage not in (panels.HERO,panels.BOOK) else None
                try:
                    # 手法六本再战继续走首领策略，保留首次选定的具体本名和档位。
                    done,result=duel.run(ctx,boss=bool(ctx.gear_stage or quota.stage in material_cards.METHODS))
                finally:
                    ctx.gear_stage=ctx.material_stage=None
                if not done or not result or "失败" in result:
                    raise RuntimeError("再战未完成，未领取")
                ctx.log(result)
            elif quota.stage in gear.NAMES:
                ctx.log(gear.run(ctx,quota.stage,quota=quota,tier=selected if selected is not None else 0))
            elif quota.stage==panels.HERO:
                from devtools import hero
                ctx.log(hero.run(ctx,quota=quota,tier=selected))
            elif quota.stage!=panels.BOOK:
                # 其余日常筹备和潜质探索均以完整材料名导航，不得回退到默认实战锻炼。
                from devtools import materials
                ctx.log(materials.run(ctx,quota.stage,quota=quota,tier=selected if selected is not None else 0))
            else:
                ctx.log(supplies.run(ctx, quota=quota,tier=selected))
            # 未指定难度或要求选最高阶时也须取得本局实际档位，不能把偏好当成已核实的难度。
            if quota.tier is None or (selected and quota.tier!=selected):
                raise RuntimeError("未核实本轮的副本难度，没有领取")
            # 首场、原地再战和实战锻炼共用战后核实。仅出过手或返回探索页不能触发转向、重打或领取。
            from devtools import dungeon_recovery
            ctx.log(dungeon_recovery.after_win(ctx,quota.stage,quota.tier,quota=quota))
            current=_receive(ctx,quota)
        # 连刷结束保留简化模式，避免下一次任务重新切换或误用已经失效的确认结果。
        return current
    finally:
        # 此处只写日志。F9、失焦、弹窗、识别失败等中断都不再发送键鼠。
        if quota.pending and vars(ctx).get("_reward_quote") is not None:
            ctx.log("领取在按下前取消，未发送领取按键")
        elif quota.pending:
            ctx.log("本局可能已扣款，尚未核账。请先检查精力和结算，勿重复领取")
