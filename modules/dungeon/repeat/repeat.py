"""按本次计划逐局挑战。同一行优先领两份，成功回执只推进本行实际份数。"""
import time
from contextlib import contextmanager
from modules.dungeon import click_result, locating, reading
from modules.recovery import clicks
from modules.recovery import incidents, retrying

from modules.control.vision import vision
from modules.combat import combat
from modules.management.energy import energy
from modules.session.navigation import field
from modules.dungeon.repeat import offer, supplies
from modules.recovery import frame_wait
from modules.management.resources import receipts
from modules.dungeon.repeat.quota import Quota
from modules.recovery import menu_recovery


def validate(plan, *, stage="实战锻炼"):
    """从界面本次确认的副本、单价、保留量和次数创建独立预算。只允许固定单价。"""
    if not isinstance(plan, tuple) or len(plan) != 3 or type(plan[0]) is not int or plan[0] != 30:
        raise ValueError("连续刷本每份单价须为 30 点")
    return Quota(plan[1], plan[2],stage=stage)


def training_label(frame):
    """在待办同一行定位历练按钮，首帧、临按和补点共用同一识别依据。"""
    return energy.training_control(frame)


def _tab_sample(frame, page=None):
    """返回待办页名、候选按钮和已读整页。局部命中时不推断画面里还有其他入口。"""
    if page is None:
        # 先看当前待办的两行标题与对应页签，局部未命中才在同一张图读全页。
        if energy.training_header(frame):
            return "历练",None,None
        if energy.roam_tabs(frame):
            return "城中漫游",training_label(frame),None
        page=vision.recognized(frame)
    page=energy.navigation(page)
    title=energy.agenda_title(page)
    if not title and page.only(("待办事项",),(65,20,245,65)) and energy.roam_tabs(frame):
        return "城中漫游",training_label(frame),None
    if title in ("作战范式","希尔伯特旅馆","假想实验"):
        return title,field.target(page,"training",frame),page
    return title,training_label(frame) if title=="城中漫游" else None,page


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


def _open_agenda(ctx):
    """接管本次待办入口的回读，未发移位由公共导航重定位，不把许可遗留给其他页签。"""
    from modules.session.navigation import panels
    with click_result.sending(ctx):
        turn=panels.wait_click(ctx,"agenda")
    if vars(ctx).get("_agenda_pending") is turn:
        ctx._agenda_pending=None
    return turn,time.monotonic()


def _open_training(ctx,*,sync=True):
    """从城市、主菜单或待办打开历练。sync 只允许独立刷新时顺路同步漫游，补读返回时不重做概览。"""
    # 短暂黑屏和刚进城时尚未出现的菜单都可以等。不能以未知页面为起点。
    recent=vision.recent(ctx)
    for start in retrying.samples(ctx,observe_only=True,initial=recent[0] if recent else None):
        if start is None:
            continue
        try:
            page=energy.navigation(vision.recognized(start))
        except vision.TimedOverlay as error:
            incidents.signal(ctx,"read",frame=start,error=error)
            continue
        if _free_read(ctx) and page.has("日常营业","峰值营业") and not page.world():
            # 旧版行程更新可能留在工坊列表。真实列表才可返回，制作、结算与补充弹窗全部保留。
            from modules.session.navigation import affairs
            from modules.management.energy import travel_clock
            if affairs.target(page,"coffee_back",start):
                page,start=travel_clock.leave_listing(ctx,(page,start))
                page=energy.navigation(page)
        try:
            if (energy.agenda_title(page) or page.world() or page.main_menu()
                    or page.only(("待办事项",),(65,20,245,65)) and energy.roam_tabs(start)):
                break
        except vision.TimedOverlay:
            incidents.signal(ctx,"read",frame=start)
            continue
    else:
        incidents.signal(ctx,"wrong_view")
        raise menu_recovery.Unreadable("未确认城中漫游、历练或主菜单，未输入")
    # 免费更新已实测待办为 F2。日常每一局结算退出并确认空闲城市后，也可省去主菜单这一步。
    # 先冻结入口条件，后面的按钮会改变阶段代号。其他流程仍保留原先的操作顺序。
    direct=(_free_read(ctx) and not page.indoors()) or _after_claim(ctx) or vars(ctx).get("reward_returned") is True
    if page.world() and not direct:
        with click_result.outcome(ctx,"wrong_view") as outcome:
            field.step(ctx,"menu")
            page=frame_wait.wait_for(ctx,lambda p:p.main_menu(),"主菜单",missing=menu_recovery.Unreadable)
            outcome.confirm(getattr(ctx,"_frame",None))
    opened=page.world() or page.main_menu()
    agenda=None
    if opened:
        if page.world():
            with click_result.sending(ctx):
                field.step(ctx,"todo")
        else:
            agenda=_open_agenda(ctx)
        # 游戏按键已发出。第一帧只等短暂展开，识别未命中仍会继续看新画面。
        ctx.wait(.24)
    # 最多一次菜单备用路径，仅当新画面连续两次证实仍在原地。不会再进入收费或奖励确认。
    shortcut=page.world() and direct
    last_origin=None
    overview=sync and _free_read(ctx) and vars(ctx).get("energy_session") is not None
    overview_read=None
    misses=0
    frame=None
    # 允许一次相邻帧确认原快捷入口，以及概览同步后的新一页。缺字直接走公共轮次。
    for attempt in range(3+retrying.MAX_RETRIES):
        ctx.check()
        if misses and not retrying.wait_retry(ctx,misses,frame=frame):
            break
        if not misses and attempt and overview_read is None:
            ctx.wait(.085)
        sampled_at=time.monotonic()
        # 漫游概览已核过当前新帧。只接同一不可写整页，换帧、失焦或已发新动作仍重新取图。
        saved,overview_read=overview_read,None
        if (saved and saved[0] is ctx._frame and saved[2]==ctx.focus_epoch==ctx.frame_epoch
                and saved[3]==ctx.delivered and saved[4] is ctx.game and not ctx.focus_pending.is_set()
                and not saved[0].flags.writeable):
            frame,observed=saved[:2]
        elif not opened and not attempt:
            # 起点已是漫游或历练时直接利用这一张图。既不再按 F2，也不再扫同一张整页。
            frame=start
            observed=page
        else:
            frame=retrying.observe(ctx)
            if frame is None:
                misses+=1
                last_origin=None
                shortcut=False
                continue
            observed=None
        try:
            title,button,observed=_tab_sample(frame,observed)
        except vision.TimedOverlay:
            incidents.signal(ctx,"read",frame=frame)
            misses+=1
            shortcut=False
            last_origin=None
            continue
        if title or button:
            agenda=None  # 已到达待办，不再提交上一层入口
            if opened:
                clicks.confirm(ctx,frame=frame)
                opened=False
            # 已经看见待办就不再开菜单，即使动画中又出现城市场景。
            shortcut=False
        if shortcut and not misses:
            # 给切换页签留至少三个观察机会。连续两个新画面确认仍在原处才走菜单，不重按 F2。
            origin=_shortcut_origin(observed)
            if origin and origin==last_origin:
                clicks.failed(ctx,"same_page",frame=frame,same_page=True,can_repeat=False)
                shortcut=False
                ctx.check()
                ctx.log("待办快捷键未打开页面，改从主菜单进入")
                if origin=="城市":
                    with click_result.outcome(ctx) as outcome:
                        field.step(ctx,"menu")
                        frame_wait.wait_for(ctx,lambda p:p.main_menu(),"主菜单",missing=menu_recovery.Unreadable)
                        outcome.confirm(ctx._frame)
                agenda=_open_agenda(ctx)
                opened=True
                misses=0
                ctx.wait(.24)
                continue
            last_origin=origin
            if origin:
                continue
            shortcut=False
        # 取图后整屏识字有时接近两秒，不能把过渡前的旧菜单误作等候后仍在原页。
        if agenda and sampled_at-agenda[1]<1.5 and not title and not button:
            continue
        if agenda and sampled_at-agenda[1]>=1.5:
            # 与 panels.wait_click 的待办后继一致。只有原菜单及待办实测控件都在才申请一次。
            from modules.session.account import menu_identity
            from modules.session.navigation import panels
            turn,started=agenda
            agenda=None
            try:
                unchanged=(turn and observed and _shortcut_origin(observed)=="主菜单"
                           and menu_identity._menu(frame) and not menu_identity._agenda(frame)
                           and panels.match(frame,"agenda"))
            except vision.TimedOverlay as error:
                # 未确认原页未生效时只等原请求的后继，不生成第二次资格。
                clicks.failed(ctx,"read",frame=frame,error=error)
                misses+=1
                continue
            if unchanged:
                sent=ctx.delivered
                with click_result.sending(ctx):
                    panels.repeat_agenda(ctx,turn,frame,min(ctx.end,started+8))
                if ctx.delivered==sent+1:
                    misses=0
                    ctx.wait(.24)
                    continue
                if ctx.delivered!=sent:
                    clicks.failed(ctx,"receipt",pending=True)
                    raise RuntimeError("待办补点送达状态不明，未继续切页")
        if overview and title in ("城中漫游","历练","作战范式","希尔伯特旅馆","假想实验"):
            # 仅独立更新时顺路核对活跃和足迹。原入口帧作废，按概览后的当前画面重新判页。
            from modules.daily_rewards import chores
            overview=False
            if chores.sync_overview(ctx,frame,observed,title):
                misses=0
                recent=vision.recent(ctx)
                if recent and recent[0] is not frame and ctx.frame_epoch==ctx.focus_epoch:
                    overview_read=(*recent,ctx.focus_epoch,ctx.delivered,ctx.game)
                continue
        if title=="历练":
            return
        if not button:
            if title and not misses:
                ctx.log("待办 · 已确认"+title+"，未定位到唯一的历练页签，补读当前页")
            misses+=1
            continue
        # 本帧漫游页名和历练页签都已定位。沿用局部入口，按下前只需核实原点还在该按钮内。
        # 页签补点只认同一来源的未选中标签，快捷方式和弹窗不共享补点资格。
        ctx.phase="training"
        ctx.check()
        delivered=ctx.delivered
        prior=vars(ctx).get("_last_click")
        from modules.control.evidence import NavChanged
        local=title=="城中漫游" and observed is None
        if local:
            ctx._local_nav=(frame,"training",(button.x,button.y))
        try:
            with click_result.sending(ctx):
                ctx.click(button.x,button.y)
        except NavChanged:
            if not click_result.unissued_click(ctx,delivered,(button.x,button.y),prior=prior):
                raise
            misses+=1
            continue
        finally:
            if local:
                ctx._local_nav=None
        reached=None
        def arrived(image):
            nonlocal reached
            if energy.training_header(image):
                reached=image
                return True
            return False
        def same_tab(image):
            nonlocal reached
            page=vision.recognized(image)
            if not page or page.blocking_notice():
                return False
            other,control,_=_tab_sample(image,page)
            if other=="历练":
                reached=image
                return False
            # 局部与展开页都可确认同一个历练标签。仍须看原页未切换、固定页签行及唯一目标。
            if observed is None and not energy.roam_tabs(image):
                return False
            if (other==title and locating.measured(control) and control.text==button.text
                    and not energy.training_header(image) and not page.has("取消","购买","领取奖励","确认","是否")):
                return control
            return None

        with click_result.outcome(ctx) as outcome:
            if retry:=click_result.retry_target(ctx,"tab",same_tab,arrived=arrived):
                fresh,target=retry
                ctx._local_nav=(fresh,"training",(target.x,target.y)) if observed is None else None
                try:
                    ctx.click(target.x,target.y)
                finally:
                    ctx._local_nav=None
            ctx.check()
            if reached is None or reached is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
                frame_wait.wait_for(ctx,lambda p:energy.agenda_title(p)=="历练","历练页",missing=RuntimeError)
            outcome.confirm(ctx._frame)
        return
    if opened:
        clicks.failed(ctx,"wrong_view")
        raise RuntimeError("待办已发出但落点未知，未重复打开")
    incidents.signal(ctx,"wrong_view")
    raise menu_recovery.Unreadable("未确认城中漫游或历练页，未切换页签")

def _free_read(ctx):
    """仅独立读数且没有消费或悬账才可使用免费任务的局部快速路径。"""
    return (vars(ctx).get("task_id")=="energy_read" and not vars(ctx).get("paid")
            and vars(ctx).get("cost_token") is None and not vars(ctx).get("_payment"))


def _training_value(ctx,*,fresh=False,opened=False):
    """返回历练页实读体力和取数现场。平移后的再次核实只接受当前页新图。"""
    recent=None if fresh else vision.recent(ctx)
    missed_header=False
    expanded=0
    def probe(frame):
        """完整数字冲突只作废本组，缺标题换取景，领后不再次打开待办。"""
        nonlocal missed_header,expanded
        if recent and frame is recent[0]:
            energy.check_agenda_panel(frame)
            value=energy.training_balance(*recent)
        else:
            # 普通缺字先补标题，不重复扫整页。连续缺标题才换取景，仍要两张独立图的完整同值。
            if energy.training_header(frame):
                value=energy.local_meter(frame)
            elif missed_header and expanded<2:
                expanded+=1
                page=energy.navigation(vision.recognized(frame))
                value=energy.training_balance(frame,page)
            else:
                missed_header=True
                return None
        return (value,(frame,ctx.game,ctx.frame_epoch)) if value is not None else None
    first=recent[0] if recent else None
    if (first is None and opened and not fresh and ctx._frame is not None
            and ctx.frame_epoch==ctx.focus_epoch and not ctx.focus_pending.is_set()):
        # 开局刚靠局部标题确定历练页。原图只作第一张读数，不代替下一张独立余额复核。
        first=ctx._frame
    current=reading.confirmed(ctx,probe,initial=first,same=lambda a,b:a[0]==b[0],deadline=ctx.end)
    if current is None:
        incidents.signal(ctx,"wrong_view")
        raise menu_recovery.Unreadable("未读清历练页右上角的精力数字，未记账")
    return current


def balance(ctx,*,opening=False,continuation=False,clock_sync=True):
    """开局沿用菜单纠错，续刷已核实列表后只补读余额，缺读交回本行保留余项。"""
    from modules.management.resources import energy_clock
    def refresh():
        """首轮只读当前页；发生菜单纠错才重新打开历练，不重新做漫游、分配或补充。"""
        nonlocal first
        if not first:
            open_training(ctx,sync=False)
            ctx.phase="energy_meter"
        first=False
        with supplies.quote_budget(ctx,budget):
            return _training_value(ctx,opened=opening and not continuation)
    first=True
    budget=vars(ctx).get("_read_budget")
    if budget is None:
        budget=[0]
    current,source=refresh() if continuation else menu_recovery.route(ctx,refresh)
    # 这里只做计划分配和恢复时间记录。真正的单价、剩余份数由领奖页的报价决定。
    ctx.check()
    if (opening and vars(ctx).get("cost_token") is not None
            or (opening or ctx.paid) and vars(ctx).get("energy_session") is None):
        incidents.signal(ctx,"receipt",frame=source[0])
        raise RuntimeError("未核实本次开局或余额记录归属，未继续分配")
    if vars(ctx).get("cost_token") is not None:
        # 已发操作只走原票回读，不使用普通余额的平移补读接口。
        energy_clock.observe(ctx,current,pending=True)
        return current
    if vars(ctx).get("energy_session") is None:
        return current
    clock=None
    if clock_sync and not opening and _free_read(ctx) and ctx._frame is source[0]:
        # 只由独立刷新校时。日常、周本、连刷与领后复核仍只读原余额，绝不额外打开面板。
        from modules.dungeon.repeat import refill
        try:
            # 这里仅是独立体力更新。加号定位、打开后的观察和取消是不同动作，
            # 不让之前读余额用掉的次数挤掉新页面的首次补读。原余额入账仍用原计数。
            current,clock=refill.read_clock(ctx,current)
            source=(ctx._frame,ctx.game,ctx.frame_epoch)
        except energy_clock.ReadBalanceAgain as error:
            incidents.signal(ctx,"read",frame=source[0],error=error)
            # 原先能读体力、编号难辨时，查看时钟前会尝试换页。返回后只读一次新余额，不重开预览。
            from modules.management.orchestration import feedback
            ctx.check()
            if not reading.relocated(ctx,source[1],source[2]):
                feedback.detail(ctx,"ac_clock")
                ctx.phase="training"
                open_training(ctx,sync=False)
                ctx.phase="energy_meter"
                with supplies.quote_budget(ctx,budget):
                    current,source=_training_value(ctx,fresh=True)
    with supplies.quote_budget(ctx,budget):
        return reading.record_balance(ctx,(current,source),lambda:_training_value(ctx,fresh=True),
                                      opening=opening,clock=clock)[0]


def _leave_training(ctx):
    """读数和配队沿用同一个历练出口。直接交回原窗后继，不再另等一次主菜单或城市。"""
    from modules.combat import lineup
    page,_=lineup.leave_training(ctx)
    return page



def _from_menu(ctx,page):
    """从队伍页或历练退回的入口核实一次简化模式，沿菜单直接去历练，不重复开关待办。"""
    from modules.session.navigation import panels
    if not page.main_menu():
        if not page.world():
            incidents.signal(ctx,"wrong_view")
            raise RuntimeError("需要从城市或主菜单确认本轮战斗设置")
        with click_result.sending(ctx):
            # 历练快速回读只给出探索栏。把本帧补全给 field.step 共用，临按仍由看护另取新图。
            frame=ctx._frame
            if (frame is not None and ctx.frame_epoch==ctx.focus_epoch and not ctx.focus_pending.is_set()
                    and vision.frame_page(frame) is None and vision.exploration(frame) is page):
                vision.recognized(frame)
            field.step(ctx,"menu")
        panels.wait_page(ctx,lambda p:p.main_menu(),"主菜单",region="agenda",missing=RuntimeError)
    changed=panels.simple(ctx)
    with click_result.outcome(ctx) as outcome:
        panels.wait_click(ctx,"agenda")
        panels.wait_click(ctx,"training")
        panels.wait_page(ctx,lambda p:field.target(p,"agenda_back"),"历练页",region="materials")
        outcome.confirm(ctx._frame)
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
    from modules.management.daily_plan import daily_plan
    from modules.dungeon.repeat import refill
    from modules.dungeon import tiers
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
    summary=f"已领取 {quota.completed} 份，消耗 {quota.spent} 点，{_balance_text(current)}"
    if refill_keep is not None:
        summary+=f"，使用稳定剂 {vars(ctx).get('stabilizers_used',0)} 瓶"
    return summary


def _balance_text(current):
    """没有领后实读就只说明回执，不能显示预计数或伪造零余额。"""
    return "领后余额未实读" if current is None else f"实读精力 {current}/240"



def _by_threshold(ctx,quota,current,tier,stock_plan):
    """按控制器 ctx、首段预算 quota、余额 current、选阶 tier 和可选库存计划 stock_plan 连刷，返回结算摘要。"""
    from modules.management.daily_plan import daily_plan
    from modules.dungeon.repeat import refill
    # 每份开战前至少有单价和保留量之和。双倍按同一保留线核算，第二份也要达到开战条件。
    threshold=quota.reserve+daily_plan.COST
    game,epoch=ctx.game,ctx.focus_epoch
    session=ctx.energy_session
    task=ctx.task_id
    owner=session.key
    total=0
    # 每段至少核账一份。即使库存框读到合法最大值，循环也有上界，首次读清后再收紧到实际可用库存。
    ceiling=daily_plan.MAX_RUNS+refill.MAX_KEEP*(refill.GAIN//daily_plan.COST)
    for _ in range(ceiling):
        ctx.check()
        moved=ctx.game is not game
        if (moved and not reading.relocated(ctx,game,epoch) or ctx.task_id!=task or ctx.energy_session is not session or not owner
                or session.key!=owner or ctx.ledger.owner!=owner or session.completed!=total
                or session.plan is not None or ctx.party_stage!=quota.stage):
            incidents.signal(ctx,"wrong_view")
            raise RuntimeError("原游戏、账号、副本或累计份数不符，停止连刷")
        if moved:
            game,epoch=ctx.game,ctx.focus_epoch
            current=_list_balance(ctx)
            if current is None:
                break
            if ctx.game is not game:
                continue
        prepared=False
        if current<threshold:
            # 体力达到开战线时完全不看药箱。无药可用或每种补法都无法无溢出地够一份时结束。
            if stock_plan is None or stock_plan.available==0:
                break
            if not refill.useful(quota,current,refill.MAX_BOTTLES):
                ctx.log("无法在体力不超过 240 点的前提下补到开战线，停止连刷")
                break
            prepare_team(ctx,quota.stage)
            prepared=True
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
        if not prepared or not combat.confirmed(ctx):
            prepare_team(ctx,quota.stage)
        ctx.phase="repeat"
        ctx.log(f"连刷已核账 {total} 份，当前体力 {current}/240，低于 {threshold} 点时检查能否继续")
        current=_play(ctx,quota,current,tier)
        ctx.check()
        # 最后一次领取必须已结清，成功页点退出并确认回城。缺凭据、失焦或中断一律不得派生下一段。
        total+=quota.completed
        if (not quota.tier or quota.pending or not 0<quota.completed<=quota.planned or session.completed!=total
                or not _row_clear(ctx) or ctx.ledger.pending()
                or quota.completed==quota.planned and vars(ctx).get("reward_returned") is not True
                or any(vars(ctx).get(key) is not None for key in ("_again","_payment","cost_token","_reward_quote"))):
            incidents.signal(ctx,"wrong_view")
            raise RuntimeError("未核实连刷本段全部回执或返回城市，停止续刷")
        if quota.completed<quota.planned:
            ctx.log("上一笔已领，未确认本段余量足够，保留余项，未补药或重进")
            break
        if stock_plan is None or stock_plan.available==0:
            break
        if stock_plan.initial is not None and total>=stock_plan.limit:
            break
        # 复用已确认回城后的待办入口，读实数时再双帧验号。下一段传入首次实选阶，不能重新选最高阶。
        ctx.ledger.require_clear(("repeat","refill"))
        # 只有真实退城、再次核实历练、同号和最后收据都结清后，前一段的开页标志才能结束。
        if (vars(ctx).get("_sent") is not True or not _row_clear(ctx) or ctx.ledger.owner!=owner
                or session.key!=owner or session.completed!=total or quota.pending):
            incidents.signal(ctx,"receipt")
            raise RuntimeError("上一段奖励仍待核对，未继续连刷")
        current=_list_balance(ctx)
        if current is None:
            break
        tier=quota.tier
        quota=Quota(quota.reserve,daily_plan.MAX_RUNS,stage=quota.stage)
    # 汇总只用各段结清的份数和瓶数，不把体力药恢复值混入每日消耗统计。
    summary=f"已领取 {total} 份，消耗 {total*daily_plan.COST} 点，{_balance_text(current)}"
    if stock_plan is not None:
        summary+=f"，使用体力药 {stock_plan.used} 瓶"
    return summary


def prepare_team(ctx,stage):
    """从历练为首个副本确认当前阵容和战斗设置。保持在历练页，不花精力或使用物品。"""
    from modules.combat import lineup, profiles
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
    else:
        prepare(ctx)


def _row_clear(ctx,*,settled=None):
    """检查今日计划 ctx 是否没有在途报价、领取、回执或再战，返回布尔值，不清理任何凭据。"""
    state=vars(ctx)
    return (state.get("run_record") is not None and not ctx.run_record.pending and state.get("_reward_result") is settled
            and not any(state.get(key) is not None for key in
                        ("_payment","cost_token","_reward_quote","_reward_delivery","_reward_success",
                         "_again","_replay_stage","_dungeon_entry")))


def _row_marker(ctx):
    """记录当前行出发前的入场与消费状态，返回可与地图退回后直接比较的只读标记。"""
    state=vars(ctx)
    return (state.get("last_dungeon"),state.get("_sent"),ctx.claim_attempted,state.get("stabilizers_used",0))


def _daily_supply(ctx,plan,current):
    """已在历练页。仅按原行未完成的份额用药，结清后再把真实体力交给下一段。"""
    from modules.dungeon.repeat import refill
    used=vars(ctx).get("stabilizers_used",0)
    if (plan.stabilizers>used and not vars(ctx).get("_daily_stock_closed") and
            vars(ctx).get("_daily_initial_stock",used+1)>used):
        current=refill.apply(ctx,plan,current)
        receipts.require_settled(ctx)
    return current


def mixed(ctx,plan,observed):
    """按本轮已确认的队列分段挑战。新段只续未完成次数，单段只用实际可支付的余额。"""
    from modules.management.daily_plan import daily_plan
    from modules.session.navigation import panels,menu_return
    if type(plan) is not daily_plan.Plan:
        raise ValueError("必须先确认本次日常计划")
    ctx.check()
    session=vars(ctx).get("energy_session") if vars(ctx).get("paid") is True else None
    if vars(ctx).get("paid") is True and (not session or session.plan is not plan or not session.allocated
            or not session.key or session.key!=ctx.ledger.owner or session.completed or session.skipped or session.held):
        incidents.signal(ctx,"receipt",frame=ctx._frame)
        raise RuntimeError("本轮日常未冻结相同分配或已有实领份数，未重新分配")
    rows=session.allocated if session is not None else plan.allocate(observed)
    ctx.log(f"当前体力 {observed}/240，保留 {plan.reserve} 点 · 本轮计划 "+" → ".join(
            f"{r.stage} {r.challenges} 次" for r in rows))
    if not rows:
        return 0,observed
    if not rows[0].hotel:
        prepare_team(ctx,rows[0].stage)
    current=observed if vars(ctx).get("paid") is True else balance(ctx)
    completed=0
    for position,row in enumerate(rows,1):
        ctx.check()
        if position>1:
            if not vars(ctx).get("_daily_at_menu"):
                menu_return.handoff(ctx)
            ctx._daily_at_menu=True
            if not row.hotel:
                current=_list_balance(ctx)
                if current is None:
                    break
                ctx._daily_at_menu=False
                if rows[position-2].hotel:
                    prepare_team(ctx,row.stage)
        ctx.party_stage=row.stage
        reserve=session.reserve if session else plan.reserve
        if session is not None and (session is not ctx.energy_session or session.key!=ctx.ledger.owner
                or session.plan is not plan or session.allocated!=rows or reserve!=plan.reserve+session.held
                or session.completed!=completed or session._allocated_row()[0] is not row):
            incidents.signal(ctx,"receipt",frame=ctx._frame)
            raise RuntimeError("当前副本、账号或实领记录与本轮计划不符")
        if row.hotel:
            from modules.management.daily_plan.daily_runner import run_hotel_row
            if session is None:
                raise RuntimeError("启示行的本次体力安排尚未冻结")
            if position==1:
                ctx._daily_hotel_training=row
            ctx.log(f"副本安排 {position}/{len(plan.rows)} · {row.describe()}")
            run_hotel_row(ctx,plan,row)
            current=session.last.value
            completed=session.completed
            if session._allocated_row()[0] is row:
                break
            continue
        left=row.runs
        tier=row.tier
        while left:
            ctx.check()
            if session:
                current=_daily_supply(ctx,plan,current)
            count=energy.budget(current,daily_plan.COST,reserve,left)
            if not count:
                return completed,current
            ctx.phase="repeat"
            quota=Quota(reserve,count,stage=row.stage)
            quota.remaining(current)
            ctx.log(f"副本安排 {position}/{len(plan.rows)} · {row.stage} · 剩余 {left} 次，本段 {count} 次")
            before=_row_marker(ctx)
            try:
                current=_play(ctx,quota,current,tier)
            except panels.TravelUnavailable:
                # 只允许跳过未开打的整行，已结清前段的原行不能再当作尚未到达。
                ctx.check()
                if (ctx.task_id!="daily_plan" or not ctx.paid or session is None or session is not ctx.energy_session
                        or session.plan is not plan or left!=row.runs
                        or ctx.phase not in ("material_back","gear_back") or ctx.party_stage!=row.stage
                        or quota.tier is not None or quota.pending or quota.completed or session.completed!=completed
                        or vars(ctx).get("_reward_opened") or before!=_row_marker(ctx) or not _row_clear(ctx)):
                    raise
                ctx.ledger.require_clear(tuple(receipts.CHARGES))
                ctx.phase="training"
                open_training(ctx)
                ctx.check()
                if before!=_row_marker(ctx) or not _row_clear(ctx):
                    raise
                session.skip_unavailable(ctx,row.stage)
                ctx.log(f"跳过{row.stage} · 地图未开通快速移动，本行未进本、未扣体力")
                ctx.phase="repeat"
                break
            ctx.check()
            completed+=quota.completed
            if (quota.pending or vars(ctx).get("cost_token") is not None
                    or session and session.completed!=completed):
                incidents.signal(ctx,"receipt")
                raise RuntimeError("上一笔体力尚未核对，不切换副本")
            if quota.completed!=count:
                return completed,current
            left-=count
            if left:
                # 只在本行还有未领次数时重新读历练。下一段沿用首局实选阶数。
                if session is None or session._allocated_row()!=(row,left*daily_plan.COST):
                    incidents.signal(ctx,"receipt")
                    raise RuntimeError("当前行余量与原单不一致")
                tier=quota.tier
                current=_list_balance(ctx)
                if current is None:
                    return completed,None
    return completed,current


def _row_clear_after_again(ctx,quota):
    """只接受唯一一次已结清的同关再战。返回错误不得授权回到选阶页。"""
    return bool(vars(ctx).get("_again") is quota and vars(ctx).get("last_dungeon")== (quota.stage,quota.tier)
                and vars(ctx).get("_payment") is None and vars(ctx).get("cost_token") is None
                and vars(ctx).get("_reward_quote") is None and not ctx.run_record.pending and not ctx.ledger.pending()
                and ctx.energy_session.key==ctx.ledger.owner and ctx.ledger.owner)


def _watch_again(ctx,quota,current):
    """只在上一笔已实收、原成功页余额仍相同且本行有余量时补点再战，绝不回到领奖。"""
    from modules.session.navigation import panels
    budget=panels._book_budget(quota)
    session=ctx.energy_session
    closed=ctx.ledger._closed_charge
    def valid():
        return (ctx.paid and ctx.energy_session is session and ctx.ledger._closed_charge is closed
                and closed and closed[1]=="settled" and not session._pending_ticket
                and panels._book_budget(quota)==budget and not quota.pending and quota.preview(current)>0
                and vars(ctx).get("last_dungeon")==(quota.stage,quota.tier)
                and not vars(ctx).get("_payment") and not vars(ctx).get("cost_token")
                and not vars(ctx).get("_reward_quote") and not ctx.run_record.pending and not ctx.ledger.pending())

    def balance_same(image):
        value,conflict,present=offer.result_balance(image)
        return bool(not conflict and present and value==current)

    def locate(image):
        if not valid():
            return False
        page=supplies.result_page(image,expanded=True)
        button=supplies.result_button(image,page,"book_again")
        if not button:
            return None
        value,conflict,present=offer.result_balance(image)
        if conflict or (present and value is not None and value!=current):
            return False
        return (button,page) if present and value==current else None

    @contextmanager
    def bind(controller,frame,target,deadline):
        button,page=target
        if not _row_clear(controller):
            raise retrying.FrameChanged("再战前原行或已结清状态变化，未补点")
        controller._again=quota
        controller._reward_result=(frame,page)
        verified=frame
        def review(image):
            nonlocal verified
            if not valid() or not _row_clear_after_again(controller,quota):
                raise retrying.FrameChanged("再战临按原行或账目变化，未补点")
            if image is not verified:
                if not balance_same(image):
                    raise retrying.FrameChanged("再战临按未核实原实收余额，未补点")
                verified=image
        try:
            with click_result.repeat_button(button,review) as point:
                def verify(image):
                    # result_button 同步调用 review，余额和原落点只认同一张临按图。
                    return bool(verified is image and image is ctx._watch.review_frame
                                and _row_clear_after_again(controller,quota))
                yield point,verify
        finally:
            controller._reward_result=controller._again=None

    ctx._admission_review=click_result.AdmissionReview(ctx,locate,bind)


def _result_action(ctx,quota,current):
    """余额在临按时退场且再战确未发送，才可用剩余重读额度从新图另核纯退出。"""
    game,epoch,task,sent=ctx.game,ctx.focus_epoch,ctx.task_id,ctx.delivered
    session,ledger=ctx.energy_session,ctx.ledger
    owner=session.key
    original=vars(ctx).get("_last_click")
    with supplies.quote_budget(ctx):
        result=_press_result(ctx,quota,current)
        if result is not None:
            return result
        ctx.check()
        action=vars(ctx).get("_last_click")
        planning=action is original and action and action.phase=="reward_claim" and action.finished
        if (ctx.phase!="book_again" or ctx.task_id!=task or ctx.delivered!=sent
                or not ctx.same_read_scope(game,epoch) or ctx.energy_session is not session or ctx.ledger is not ledger
                or not owner or owner!=session.key or ledger.owner!=owner or not _row_clear(ctx) or ledger.pending()
                or not (planning or clicks.unsent(ctx,action))):
            incidents.signal(ctx,"blocked")
            raise RuntimeError("再战撤销后未核实原任务及送达状态，未退出")
        ctx.log("临按时余额已退场，再战未发送，重新核实退出按钮")
        return _press_result(ctx,quota,None)


def _press_result(ctx,quota,current):
    """按剩余预算定位成功页本次可用的实测按钮，返回是否已经点击再战。"""
    # 这里只接受已经核账的同一场。结果页标题没有副本名，不能靠它把下一行或待核凭据变成再战许可。
    if (vars(ctx).get("last_dungeon")!=(quota.stage,quota.tier) or not quota.completed or quota.pending
            or any(vars(ctx).get(key) is not None for key in ("_payment","_reward_quote","cost_token","_again"))):
        incidents.signal(ctx,"receipt")
        raise RuntimeError("原副本、档位或本轮核账状态不符，未操作结算页")
    again=current is not None and quota.remaining(current)>0
    phase="book_again" if again else "book_exit"
    cached=vars(ctx).get("_reward_result")
    # 成功标题和出口可能先后淡入。沿用公共渐进补读，未读到按钮不得重发领取。
    initial=cached[0] if cached and cached[0] is ctx._frame and ctx.frame_epoch==ctx.focus_epoch else None
    last_exit=None
    def probe(frame,*,planning=False):
        nonlocal last_exit
        last_exit=None
        page=cached[1] if frame is initial else supplies.result_page(frame,expanded=True)
        if page.safe().blocking_notice():
            incidents.signal(ctx,"blocked",frame=frame)
            raise RuntimeError("结算页出现其他操作提示，已保留成功记录")
        button=supplies.result_button(frame,page,phase)
        success=page.has("历练成功")
        if again and (button or planning or success):
            value,conflict,present=offer.result_balance(frame)
            if conflict or value is not None and value!=current:
                incidents.signal(ctx,"unstable",frame=frame)
                raise RuntimeError("领后实读余额发生变化，保留成功记录，未发再战")
            if value is None:
                # 定位期间也可能先丢失再战按钮、再退场余额。残字不能作为退场证据。
                exit_button=supplies.result_button(frame,page,"book_exit") if not present else None
                if exit_button and not planning:
                    error=click_result.BalanceGone("重定位时再战余额已退场，撤销未发请求")
                    error.frame=frame
                    raise error
                return (exit_button,page,frame) if exit_button else None
            if planning and not button:
                # 按钮可能稍后出现。先用完本次只读额度，最后只可采信仍在当前帧的同场出口。
                last_exit=(page,frame)
        reading.evidence(ctx,frame,"结算",field.RESULT_BOXES[1 if phase=="book_exit" else 2],
                         target=button,title_found=success,target_valid=bool(button),
                         missing=None if button else "结算页缺少对应的退出或再战控件")
        return (button,page,frame) if button else None

    found=reading.confirmed(ctx,lambda image:probe(image,planning=True),initial=initial)
    if not found and last_exit:
        ctx.check()
        page,frame=last_exit
        if frame is ctx._frame and ctx.frame_epoch==ctx.focus_epoch and not ctx.focus_pending.is_set():
            leave=supplies.result_button(frame,page,"book_exit")
            if leave:
                found=leave,page,frame
    if not found:
        incidents.signal(ctx,"timeout")
        raise RuntimeError("尚未看到结算按钮，保留成功记录，未重新传送")
    button,page,frame=found
    if again and button.text==field.RESULT_POINTS["book_exit"].text:
        ctx.log("本场已结清，再战依据不完整，先退出历练，续刷前从列表重新读取")
        phase,again,current="book_exit",False,None
    if (quota.pending or vars(ctx).get("last_dungeon")!=(quota.stage,quota.tier)
            or (current is not None and quota.preview(current)>0)!=again
            or not _row_clear(ctx,settled=cached) or ctx.ledger.pending()):
        incidents.signal(ctx,"receipt",frame=frame)
        raise RuntimeError("补读期间本行或核账状态有变化，未操作结算页")
    ctx._reward_result=(frame,page)
    ctx.phase=phase
    ctx._again=quota if again else None
    delivered=ctx.delivered
    sent=False
    verified=frame
    def review_again(image):
        # 看护会在同一张临按图中多处调用 result_button，已核实的同一对象只读一次。
        nonlocal verified
        if image is verified:
            return
        if image is None or not _row_clear_after_again(ctx,quota) or quota.pending:
            raise RuntimeError("再战临按前原行或核销状态已变，未继续")
        value,conflict,present=offer.result_balance(image)
        if conflict or value is not None and value!=current:
            incidents.signal(ctx,"unstable",frame=image)
            raise RuntimeError("再战临按余额与本次结清值不一致，未按下")
        if value is None:
            from modules.control.evidence import NavChanged
            error=(NavChanged if present else click_result.BalanceGone)("再战临按余额不完整，撤销本次未发请求")
            error.frame=image
            raise error
        if quota.preview(value)<=0:
            raise RuntimeError("再战临按已无可用份数，未按下")
        verified=image

    def locate(image):
        nonlocal verified
        if (vars(ctx).get("last_dungeon")!=(quota.stage,quota.tier) or quota.pending
                or vars(ctx).get("_again") is not (quota if again else None)
                or (current is not None and quota.preview(current)>0)!=again):
            incidents.signal(ctx,"receipt",frame=image)
            raise RuntimeError("本次副本或份数变化，未操作结算页")
        found_now=found if image is frame else probe(image)
        if found_now and found_now[0].text==button.text:
            verified=image
            ctx._reward_result=(image,found_now[1])
            return found_now[0]
        return None
    try:
        with click_result.sending(ctx,"wrong_view"):
            if not click_result.issue(ctx,locate,initial=frame,review_again=review_again):
                return None
        if ctx.delivered!=delivered+1:
            clicks.failed(ctx,"receipt",pending=True)
            raise RuntimeError("结算按钮的投递次数不明，未继续再战或退出")
        sent=True
    finally:
        ctx._reward_result=None
        # 只有正常返回的唯一一次点击才能把再战交给下一轮。中断时保留原核账，不补点也不重新进本。
        if not sent:
            ctx._again=None
    # 退出沿原导航处理。再战的未生效证据只从紧接本次的战斗入场观察取得。
    if again:
        _watch_again(ctx,quota,current)
    else:
        def still_settled(image):
            if (not _row_clear(ctx) or quota.pending or ctx.ledger.pending()
                    or vars(ctx).get("last_dungeon")!=(quota.stage,quota.tier) or vars(ctx).get("_again") is not None):
                return False
            current_page=supplies.result_page(image,expanded=True)
            if current_page.safe().blocking_notice() or current_page.has("是否","确认","购买","补充","取消","领取奖励"):
                return False
            current_button=supplies.result_button(image,current_page,phase)
            if locating.measured(current_button) and current_button.text==button.text=="退出历练":
                return current_button,current_page
            return None

        def arrived(image):
            # 仅已结清的退出使用。探索快捷键先筛掉载入帧，背景透出时仍须排除成功页与交互。
            return bool(vision.exploration(image) and _returned_city(vision.recognized(image)))
        with click_result.sending(ctx,"wrong_view"):
            retry=click_result.retry_target(ctx,"exit",still_settled,arrived=arrived)
            if retry:
                fresh,(target,current_page)=retry
                ctx._reward_result=(fresh,current_page)
                try:
                    ctx.click(target.x,target.y)
                finally:
                    ctx._reward_result=None
    return again


def _returned_city(page):
    """本次已退出后才能交回城市。成功页淡出时不借底层快捷键提前收尾。"""
    return (page.safe().world() and not page.blocking_notice()
            and not page.has("历练成功","领取奖励","退出历练","再来一次"))


def _receive(ctx,quota):
    """只结算当前原票。实读核差和成功回执分开处理，缺余额只退出，不发再战。"""
    from modules.management.orchestration import task_timing
    session=vars(ctx).get("energy_session")
    completed=getattr(session,"completed",None)
    receipt_budget=vars(ctx).get("_read_budget") or [0]
    current=supplies.single(ctx,quota=quota,receipt_budget=receipt_budget)
    token=vars(ctx).get("cost_token")
    if vars(ctx).get("paid") is True:
        cached=vars(ctx).get("_reward_result")
        if (not isinstance(token,receipts.Ticket) or token.name!="repeat" or token is not vars(ctx).get("_payment")
                or vars(ctx).get("_sent") is not True or not quota.tier or not quota.matches(token.before,token.cost)
                or vars(ctx).get("_reward_success") is not token
                or not cached or cached[0] is not ctx._frame
                or vars(ctx).get("last_dungeon")!=(quota.stage,quota.tier)
                or not session or ctx.energy_session is not session or session.completed!=completed
                or not token.owner or session.key!=token.owner or token.owner!=ctx.ledger.owner
                or token not in ctx.ledger.pending() or ctx.phase!="reward_claim"):
            incidents.signal(ctx,"receipt",pending=True)
            raise RuntimeError("本次领取凭据不符，不重发")
        task_timing.mark("settle_balance")
        if current is not None and not energy.reconcile(token.before,current,token.cost):
            incidents.signal(ctx,"receipt",frame=cached[0],pending=True)
            raise RuntimeError("领后实读扣差不符，保留本次收据")
        try:
            # 窗口平移后仅沿用这一次结账实际核验的成功页，不能拿旧帧或任意新缓存交给退出。
            cached=supplies.finish_claim(ctx,token,current,settle_plan=True,receipt_budget=receipt_budget)
        finally:
            # 事务提交后通知界面或检查急停也可能抛出。只同步公共层已结清的同一笔，不在这里撤票或输入。
            closed=ctx.ledger._closed_charge
            if (closed and closed[0] is token and closed[1]==("received" if current is None else "settled")
                    and session.completed==completed+token.cost//30 and session._pending_ticket is None
                    and vars(ctx).get("_payment") is None and vars(ctx).get("cost_token") is None
                    and quota.matches(token.before,token.cost)):
                if current is None:
                    quota.received(token.before,token.cost)
                else:
                    quota.settle(current)
        if (quota.pending or session.completed!=completed+token.cost//30
                or not _row_clear(ctx,settled=cached) or ctx.ledger.pending()):
            incidents.signal(ctx,"receipt",frame=cached[0])
            raise RuntimeError("成功回执与本行实领份数尚未同步，停止后续操作")
        ctx.log(f"成功领取 {token.cost//30} 份，本行累计 {quota.completed} 份，消耗 {token.cost} 点，{_balance_text(current)}")
        task_timing.mark("finish_round")
        if _result_action(ctx,quota,current):
            ctx.log("同一副本还有份数，已点再来一次")
            return current
        ctx.phase="reconcile"
        with click_result.outcome(ctx,"wrong_view") as outcome:
            ctx.check()
            recent=vision.recent(ctx)
            if not (recent and _returned_city(recent[1]) and clicks.confirm(ctx,frame=recent[0])):
                frame_wait.wait_for(ctx,_returned_city,"返回城市",24)
            outcome.confirm(ctx._frame)
        # 后续免费日常、另一行副本和阈值续段共用这一处收尾。实际回到城市、同号且本轮无待核后才结束旧 F。
        session=ctx.energy_session
        if (ctx._sent is not True or not _row_clear(ctx) or quota.pending or not session.key
                or session.key!=ctx.ledger.owner or not session.completed or not session.last or session.last.pending):
            incidents.signal(ctx,"receipt")
            raise RuntimeError("回城后上场奖励仍待核对，未重进或领取")
        ctx.ledger.require_clear(("repeat",))
        ctx._reward_opened=False
        ctx.reward_returned=True
        return current
    # 兼容无实机消费凭据的旧调用，不授予再战。
    with click_result.outcome(ctx,"receipt") as outcome:
        field.step(ctx, "book_exit")
        ctx.phase = "reconcile"
        frame_wait.wait_for(ctx, lambda p: p.world() and not p.has("历练成功", "领取奖励"),
                        "退出历练后返回城市", 24)
        outcome.confirm(getattr(ctx,"_frame",None))
    open_training(ctx)
    ctx.phase = "reconcile"
    current = balance(ctx)
    task_timing.mark("settle_balance")
    quota.settle(current)
    # 精确相差 30 点才可结束之前的待核对记录。写回失败也不进入下一场。
    from modules.management.resources import energy_clock
    # 先提交余额、剩余计划和周常，再结束本次动作。缺结果不重放，余额以下次刷新为准。
    energy_clock.observe(ctx,current,settled=True)
    receipts.finish(ctx,vars(ctx).get("cost_token"),current)
    ctx.cost_token=None
    task_timing.mark("finish_round")
    ctx.log(f"第 {quota.completed} 局核账通过，累计 {quota.spent} 点，现有 {current}/240")
    return current


def _list_balance(ctx):
    """回历练再读当前体力。原回执已结清，读不清时保留余项，不重算或追加额度。"""
    session=ctx.energy_session
    ledger=ctx.ledger
    owner=session.key
    task=ctx.task_id
    game,epoch=ctx.game,ctx.focus_epoch
    if (vars(ctx).get("_reward_opened") or not _row_clear(ctx) or ledger.pending()
            or not owner or owner!=ledger.owner):
        incidents.signal(ctx,"receipt")
        raise RuntimeError("上一笔奖励仍待核对，未切换副本")
    try:
        ctx.phase="training"
        open_training(ctx)
        ctx.reward_returned=False
        ctx.phase="energy_meter"
        current=balance(ctx,continuation=True)
    except menu_recovery.Unreadable as error:
        incidents.signal(ctx,"read",frame=getattr(error,"frame",None),error=error)
        ctx.log("历练页当前精力未读清，保留已领取记录和剩余份额，未继续挑战")
        return None
    ctx.check()
    if (not _row_clear(ctx) or ctx.ledger is not ledger or ledger.pending()
            or ctx.energy_session is not session or session.key!=owner or ledger.owner!=owner
            or ctx.task_id!=task or ctx.game is not game and not ctx.same_window_after_shift(game,epoch)):
        incidents.signal(ctx,"receipt")
        raise RuntimeError("复读期间账号或收据有变化，未继续挑战")
    ctx.phase="repeat"
    return current



def _play(ctx,quota,current,tier):
    """单行只扣实领份数，继续前必须有实读精力，返回最后实读或 None。"""
    from modules.management.orchestration import task_timing
    try:
        for index in range(quota.planned):
            ctx.check()
            if not quota.unclaimed:
                break
            again=vars(ctx).get("_again") is quota
            if not again and vars(ctx).get("reward_returned") is True:
                current=_list_balance(ctx)
            if current is None or not quota.remaining(current):
                break
            # 单局从确定有预算开始，核账和持久化都完成才能记作结束。计时不作为结算依据。
            task_timing.mark("begin_round")
            from modules.dungeon.repeat import dungeon_recovery
            from modules.dungeon import tiers
            from modules.session.navigation import panels
            from modules.dungeon import gear, material_cards
            # 最高档只在首局解析一次。后续以已核对的具体档位为准，不随解锁而变更。
            selected=quota.tier if quota.tier is not None else tier
            label=tiers.title(1 if selected is None else selected)
            ctx.log(f"{quota.stage}{label} · 第 {quota.completed+1}/{quota.planned} 份，精力 {current}/240")
            if again:
                # 沿用刚完成的关卡和档位，只消费一次再战标记，不能因动画超时回去重新传送。
                if (not _row_clear_after_again(ctx,quota) or quota.pending or not quota.tier):
                    clicks.failed(ctx,"receipt",pending=True)
                    raise RuntimeError("再战已发但来源或账款已经变化，未补发再战")
                ctx._again=None
                ctx._reward_opened=False
                ctx.gear_stage=quota.stage if quota.stage in gear.NAMES else None
                ctx.material_stage=quota.stage if not ctx.gear_stage and quota.stage not in (panels.HERO,panels.BOOK) else None
                try:
                    done,result=dungeon_recovery.fight(ctx,boss=bool(ctx.gear_stage or quota.stage in material_cards.METHODS))
                finally:
                    ctx.gear_stage=ctx.material_stage=None
                ctx.log(result)
            elif quota.stage in gear.NAMES:
                ctx.log(gear.run(ctx,quota.stage,quota=quota,tier=selected if selected is not None else 0))
            elif quota.stage==panels.HERO:
                from modules.dungeon import hero
                ctx.log(hero.run(ctx,quota=quota,tier=selected))
            elif quota.stage!=panels.BOOK:
                # 其余日常筹备和潜质探索均以完整材料名导航，不得回退到默认实战锻炼。
                from modules.dungeon import materials
                ctx.log(materials.run(ctx,quota.stage,quota=quota,tier=selected if selected is not None else 0))
            else:
                ctx.log(supplies.run(ctx, quota=quota,tier=selected))
            # 未指定难度或要求选最高阶时也须取得本局实际档位，不能把偏好当成已核实的难度。
            if quota.tier is None or (selected and quota.tier!=selected):
                incidents.signal(ctx,"wrong_view")
                raise RuntimeError("未核实本轮的副本难度，没有领取")
            # 首场、原地再战和实战锻炼共用战后核实。仅出过手或返回探索页不能触发转向、重打或领取。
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
