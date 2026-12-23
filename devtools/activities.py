"""从城市到咖啡、红藤的完整导航。选关预览和实际开始分开，预览没有开局或领取分支。"""
from contextlib import nullcontext
from dataclasses import dataclass
import time

import barista as coffee
import desktop
import vision
from devtools import affairs,menu_recovery
from engine import vine_ui


@dataclass(frozen=True)
class View:
    """一帧入口判定。标志含已知状态，目标只允许导航按钮；关卡页同时保留经核实的档位。"""
    tag:str
    button:vision.Label|None=None
    levels:tuple=()
    selected:int|None=None
    room:vine_ui.Room|None=None
    # 仅供营业列表预览。价格与余额缺失都不能推断免费，更不能作为开局许可。
    quote:tuple|None=None
    # 邻牌核实的只是可查看的列表。两帧可以依据不同线索，但角色编号必须一致，不能据此开局。
    by_columns:bool=False

    def same(self,other):
        """比较两次读数，忽略文字置信度本身的微小变化。每个位置、解锁和高亮状态仍要匹配。"""
        if other is None or (self.tag,self.levels,self.selected,self.quote)!=(other.tag,other.levels,other.selected,other.quote):
            return False
        if self.room:
            if (not other.room or self.room.chapter!=other.room.chapter
                    or self.room.total!=other.room.total or self.room.progress!=other.room.progress or self.room.available!=other.room.available or self.room.cleared!=other.room.cleared
                    or not self.room.start.near(other.room.start)):
                return False
        elif other.room:
            return False
        return self.button.near(other.button) if self.button else other.button is None


def _coffee_titles(page):
    """仅认固定位置的工坊名称和营业页签；返回页面线索，开局仍需核实开始键、档位和实际报价。"""
    return bool(page.has("日常营业","峰值营业") or page.only(("咖啡工坊",),(75,26,252,103))
                and (page.only(("日常营业",),(80,92,252,164)) or page.only(("峰值营业",),(330,94,520,154))))


def _room_title(page):
    """包厢列表左上标题可容错，需另以角色和开放行数证明目标。"""
    return vine_ui.room_title(page)


def _lobby_title(page):
    """用左下角的大厅导航标题引导补读。不能由这条线索直接获得挑战或消费许可。"""
    return bool(page.has("秘密交易","红藤漫游") or page.only(("秘密交易",),(105,940,235,1015))
                or page.only(("红藤漫游",),(87,831,223,912)))


def _view(kind,page,frame,*,chapter=0):
    """按目标游戏读取单帧列表或教学。已在局内、费用弹窗和标题缺失都不能当作起点。"""
    if kind in ("coffee","peak"):
        if page.has("确定") and (button:=coffee.introduction(page,frame)):
            heading=page.only(tuple(coffee.GUIDES),(532,147,735,209))
            return View("说明·"+heading.text,button) if heading else None
        if coffee.guide_loading(page):
            return None
        if page.has("确定","重置","确认","消耗","退出","暂停","结算","放弃","领取","选择咖啡豆","点击空白"):
            raise RuntimeError("咖啡工坊尚有其他交互，未开始")
        if _coffee_titles(page):
            if (page.only(("咖啡工坊",),(75,26,252,103))
                    and page.only(("日常营业",),(80,92,252,164)) and coffee.peak_tab(page,frame)
                    and coffee.menu_label(frame)):
                levels=coffee.inspect_levels(frame)
                if levels:
                    if kind=="peak":
                        button=affairs.target(page,"coffee_to_peak",frame)
                        return View("切到峰值",button) if button else None
                    # 左栏高亮会先于右栏价签变化。预览也要读到同名详情，不能把上一关价格报给下一关。
                    try:
                        checked=coffee._listing(page,frame,"daily")
                    except coffee.ListingMoving:
                        return None
                    return View("营业列表",levels=checked.levels,selected=checked.selected,quote=checked.quote)
            if (state:=coffee.peak_state(page,frame)):
                if kind=="coffee":
                    button=affairs.target(page,"coffee_to_daily",frame)
                    return View("切到日常",button) if button else None
                return View(state,quote=coffee.peak_quote(frame))
        return None
    if _room_title(page):
        room=vine_ui.room(page,frame)
        if room:
            try:
                hint=vine_ui.instruction(page)
            except vine_ui.Moving:
                return None
            return View("关卡说明" if hint else "包厢列表",hint,selected=room.selected,room=room)
    elif page.has("-难度") and (button:=vine_ui.guide(page,frame)):
        return View("包厢说明",button)
    else:
        from devtools import vine_series
        if chapter or _lobby_title(page) or vine_ui.lobby_title(page):
            page=vine_ui.lobby_page(page,frame)
        if not _lobby_title(page) or page.blocking_notice():
            return None
        if button:=vine_ui.opponent(page,frame):
            # 普通入口未指定角色时保留原逻辑。指定角色时，连续两帧必须是同一角色和同一按钮。
            if not chapter:
                return View("牌组挑战",button)
            number,by_columns=vine_series.lobby_role(page,frame,chapter)
            return View("牌组挑战",button,selected=number,by_columns=by_columns)
        if locked:=vine_series.requirement(page,frame):
            return View("角色条件",selected=locked[0],levels=(locked[1],))
    return None


def _leave_other(ctx,kind,initial):
    """只退出另一活动的空闲列表。每一层核对一次，最后等到完整探索画面，加载中不按任何键。"""
    from devtools import field,gear,gear_survey,lineup
    page,frame=initial
    # 行装轮查结束会留下最后一张地图。仅退出确认过的行装详情，不点该页的快速移动或追踪。
    if state:=gear.current_map(page,frame):
        nav=gear_survey.Navigation(ctx)
        gear_survey._confirm(nav,state)
        initial=gear_survey._back(nav)
        page,frame=initial
    if field.target(page,"agenda_back"):
        return lineup.leave_training(ctx,page)
    steps=()
    if kind=="vine" and _coffee_titles(page) and (page.has("咖啡工坊") or page.only(("咖啡工坊",),(75,26,252,103))):
        steps=("coffee_back",)
    if kind=="coffee" and (page.has(*vine_ui.NAMES) or page.only(vine_ui.NAMES,(74,25,226,94))):
        if _room_title(page):
            steps=("vine_room_back","vine_lobby_back")
        elif _lobby_title(page):
            steps=("vine_lobby_back",)
    if not steps:
        return initial
    for name in steps:
        target,button,data=affairs.wait(ctx,(name,),initial=initial)
        affairs.send(ctx,target,button,data)
        initial=None
    if steps==("coffee_back",):
        from devtools import coffee_targets
        return coffee_targets.return_city(ctx)
    # 竞秘角色退回爵区实测含约 20 秒加载界面。仅观察 HUD，绝不向加载界面发送交互。
    # 加载期间只轮询，黑帧返回很快，不能用 105 次探测替代实际经过的秒数。
    deadline=time.monotonic()+120
    while time.monotonic()<deadline:
        ctx.check()
        data=affairs._scan(ctx)
        if data and data[0].world():
            return data
        ctx.wait(.09)
    raise RuntimeError("退出活动后尚未回到城市，未打开其他菜单")


def _arrive(ctx,kind,initial):
    """在目标柜台直接交互，或经固定事务卡进入活动地图。只走一次实测步长，绝不靠连按 F 寻路。"""
    initial=_leave_other(ctx,kind,initial)
    page,frame=initial
    op,walk=kind+"_open",kind+"_walk"
    options=(op,walk)
    here=any(affairs.target(page,name,frame) for name in options)
    if not here:
        # 当前位置已有目标场景的交互提示却没有通过校验，不能通过重传绕过。
        names=affairs.VINE_NAMES if kind=="vine" else ("咖啡工坊",)
        if page.world() and any(t.text in names and 982<t.x<1431 and 474<t.y<650 for t in page.labels):
            # 到了柜台但白色交互键与名称不同步。只在原处等双帧，不能按猜测的 F 或再次传送。
            ctx.log("已见活动名称，在原处核对交互键")
            here=True
        else:
            travel=affairs.map_page(ctx,kind,initial=initial)
            label=affairs.target(travel[0],kind+"_travel",travel[1])
            affairs.send(ctx,kind+"_travel",label,travel)
    # 实机咖啡进门含读条已达 33 秒，给慢盘和首次加载留出两分钟。读到目标就立即前进，不固定等待。
    action,button,data=affairs.wait(ctx,options,initial=initial if here else None,timeout=12 if here else 120)
    affairs.send(ctx,action,button,data)
    if action==walk:
        action,button,data=affairs.wait(ctx,(op,))
        affairs.send(ctx,action,button,data)
    ctx.log("已核实活动名称与交互位置，等待列表")


def _listing(ctx,kind,previous=None,*,target=0):
    """只在寻找红藤列表的首帧尝试预设坐标。复核帧始终整页读，确保不会忽略弹窗和引导。"""
    if kind!="vine" or previous is not None:
        return affairs._scan(ctx)
    from devtools import duel
    frame=duel.sample(ctx)
    if frame is None:
        return None
    if target:
        # 角色刚切走时，先看编号小框。这里只决定何时值得整页识别，不提供落点。
        from devtools import vine_series
        if not vine_series.unfolding(frame,target):
            return None
        return affairs._scan(ctx,frame)
    page=vine_ui.room_candidate(frame)
    ctx.check()
    # 候选仅能产生“包厢列表”，没有导航按钮。第一次没认出来就查同一帧整页，不再多取一帧。
    return (page,frame) if page else affairs._scan(ctx,frame)


def _lobby(ctx,kind,*,first=None,chapter=0,gate=None):
    """每个说明页或入口各点一次，其他页面只读。返回双帧核实的列表和第二帧原图。"""
    seen=set()
    old=None
    started=time.monotonic()
    from devtools import feedback
    # 到过哪张牌、哪次点击还没有回读，只在本次访问内保留。切窗只清帧，不清已发送标记。
    pending=expected=0
    no_price=0
    next_full=0.
    reported=False
    if kind=="vine":
        ctx.vine_chapter_id=0
    # 原有普通入口每段 15 秒。指定红藤角色时给慢机三段观察时间，点过卡后最多再留一倍给动画。
    # 6 秒未推进只提示一次，仍在原地读帧。短暂转场约每 90 毫秒看一次，长等待降到每 300 毫秒。
    # 时间只按真实导航推进重新计算。六张角色之间单向移动，另给原有的八段说明与切页留足帧数。
    choosing=kind=="vine" and bool(chapter)
    limit=45 if choosing else 15
    frames_per_step=int((2*limit if choosing else limit)/.035)+2
    for i in range((14 if choosing else 8)*frames_per_step):
        try:
            ctx.check()
            elapsed=time.monotonic()-started
            if elapsed>(2*limit if pending else limit):
                break
            if choosing and not reported and elapsed>=6:
                # 慢帧只提示一次，三种进度分开说，不能把已经点击写成已经选好或已开局。
                if pending:
                    ctx.log(f"红藤角色 · 正在核对 {pending:02d}，不会再点刚才那张牌")
                    feedback.detail(ctx,"vl_wait")
                elif "牌组挑战" in seen:
                    ctx.log("红藤 · 等待关卡列表，未重复点挑战")
                    feedback.detail(ctx,"vl_list")
                else:
                    ctx.log("红藤 · 正在重读角色编号、解锁进度和挑战入口")
                    feedback.detail(ctx,"vl_read")
                reported=True
            # 点卡后的短暂动画先找小块，每秒至少完整看一次，姓名能读到而编号被挡也能接上。
            probe=pending if old is None and time.monotonic()<next_full else 0
            if pending and not probe:
                next_full=time.monotonic()+1.
            data=first if i==0 and first else _listing(ctx,kind,old,target=probe)
            item=_view(kind,*data,chapter=chapter) if data else None
            if item is not None and item.tag in ("营业列表",coffee.PEAK) and not item.quote:
                # 两张空报价不算核实。预览允许六张连续完整列表后显示“价格未读清”，
                # 实际营业和更新行程仍须在原阶段时限内读到完整报价，不能用缓存代替。
                no_price+=1
                if no_price<6 or ctx.task_id not in ("coffee_preview","peak_preview"):
                    old=None
                    ctx.wait(.10)
                    continue
            else:
                no_price=0
            if choosing and "牌组挑战" in seen and item and item.tag in ("牌组挑战","角色条件"):
                # 已按挑战，此时仅等列表或进入说明，不能把残留大厅或其他角色页当成空列表。
                old=None
                ctx.wait(.10)
                continue
            if choosing and "牌组挑战" not in seen:
                # 不复点旧卡，不跨过未经确认的中间角色。目标不符或动画仍在时只取新帧。
                # 已实际进入所选关卡列表时，独立检查列表本身。不要求退回大厅重走一遍。
                arrived=bool(item and item.room and not item.button and item.room.chapter==chapter)
                if (item and item.tag=="牌组挑战" and not item.selected
                        or expected and not arrived and (not item or item.tag not in ("牌组挑战","角色条件")
                                                         or item.selected!=expected)):
                    old=None
                    ctx.wait(.09 if elapsed<6 else .30)
                    continue
            # 实机从包厢退回角色厅时，旧列表还能连续出现两帧。在看见角色厅之前只等画面，
            # 不能把残留的原角色当成新选择失败，也不能重按一次 Esc。
            if kind=="vine" and "回到大厅" in seen and "已见大厅" not in seen:
                if not item or item.tag not in ("牌组挑战","角色条件"):
                    old=None
                    ctx.wait(.08)
                    continue
                if item.same(old):
                    seen.add("已见大厅")
            if item and item.tag not in seen and item.same(old):
                # 角色只在大厅切换。指定了别的角色而起点在关卡选择时，先返回大厅，不能点开始。
                if kind=="vine" and (item.tag in ("牌组挑战","角色条件") or item.room and not item.button):
                    from devtools import vine_series
                    page,frame=data
                    # 锁定页可查看条件或切到其他角色。无论是否预览，绝不从该页进入开局。
                    if item.tag=="角色条件" and chapter in (0,item.selected):
                        raise vine_series.LockedRole(vine_series.lock_text(item.selected,item.levels[0]))
                    if item.room:
                        # 两帧列表已核对编号与选中行，不再由单帧整页文字改写已确认角色。
                        number=item.room.chapter
                        if chapter and number!=chapter:
                            if item.room.progress:
                                raise RuntimeError("当前角色有未结束的牌局，已保留进度")
                            if "牌组挑战" in seen or "回到大厅" in seen:
                                raise RuntimeError("红藤关卡角色与目标不符，没有开局")
                            from devtools import field
                            # 退回键可能在按住时失焦。只有托管按下后才登记已发送。
                            sent=ctx.delivered
                            try:
                                field.step(ctx,"vine_room_back")
                            finally:
                                # 临按前失焦可回到原列表再核。按下后失焦只能等大厅，不得再次发送 Esc。
                                if ctx.delivered!=sent:
                                    seen.add("回到大厅")
                            reported=False
                            started=time.monotonic()
                            old=None
                            continue
                        ctx.vine_chapter_id=number or vars(ctx).get("vine_chapter_id",0)
                        if chapter:
                            feedback.detail(ctx,"vl_room")
                            ctx.log(f"红藤关卡 · 已在列表核实 {number:02d}，已通关 {item.room.cleared}/{item.room.total}")
                    elif chapter and "牌组挑战" not in seen:
                        current=item.selected
                        if pending:
                            if not (item.by_columns or old.by_columns):
                                ctx.log(f"红藤角色 · 已展开 {current:02d}")
                                feedback.detail(ctx,"vl_open")
                            # 已从旧牌到达目标，开始这一页的观察期限。expected 仍限制为刚核实的角色。
                            pending=0
                            started=time.monotonic()
                            reported=False
                        if current!=chapter:
                            marker=vine_series.next_card(page,frame,chapter,inspect=ctx.task_id=="vine_preview")
                            if not marker or marker[0]!=current or not marker[1]:
                                old=None
                                ctx.wait(.09)
                                continue
                            _,button,target=marker
                            # 每次只允许朝选定角色靠近一步，发出后必须确认这个实际目标。
                            if abs(target-chapter)>=abs(current-chapter):
                                raise RuntimeError("红藤切换方向未核实，未点角色")
                            sent=ctx.delivered
                            try:
                                changed=vine_series.send_lobby(ctx,current,target,button)
                            finally:
                                # 点下后才失焦时要保留切换目标。切回时只看展开结果，不能重复切牌。
                                if ctx.delivered!=sent:
                                    pending=expected=target
                                    started=time.monotonic()
                            if not changed:
                                old=None
                                ctx.wait(.09)
                                continue
                            next_full=started+1.
                            reported=False
                            old=None
                            continue
                        if item.by_columns or old.by_columns:
                            ctx.log("红藤角色 · 右侧依次是 03、04、05，进入列表核实阿芙")
                            feedback.detail(ctx,"vl_columns")
                if not item.button:
                    # 列表的关卡、选中态和报价已连续两帧相同，只更新这次识别出的账号。
                    from devtools import travel_clock
                    if item.quote:
                        # 独立更新会立即核对本轮报价并写入，避免同一帧重复验号和写入两次。
                        if ctx.task_id!="travel_read":
                            travel_clock.observe(ctx,item.quote[1])
                    elif kind=="vine":
                        from devtools import energy
                        amount=energy.available(data[0],travel_clock.CAPACITY)
                        if amount is not None:
                            again=_listing(ctx,kind,item)
                            if again and item.same(_view(kind,*again)) and energy.available(again[0],travel_clock.CAPACITY)==amount:
                                travel_clock.observe(ctx,amount)
                                data=again
                    # 最后一轮读数或余额确认期间也可能失焦，交还列表前先确认原窗口仍在。
                    if gate is not None:
                        ctx.check()
                    return item,data[1]
                # 唯一可点击对象来自 _view 的教学或牌组分支。开局按钮只保存在 room.start，不能走此路径。
                if item.tag not in ("说明·日常营业","说明·特殊小游戏","关卡说明","包厢说明","牌组挑战","切到峰值","切到日常"):
                    raise RuntimeError("未识别活动入口，停止导航")
                # 指定角色时看护会在按下前独立重读角色与挑战，不再为按钮轮廓额外制造一张未识别帧。
                if not (choosing and item.tag=="牌组挑战"):
                    try:
                        vision.unchanged(ctx,data[1],item.button)
                    except vision.FrameChanged:
                        old=None
                        ctx.wait(.045)
                        continue
                ctx.check()
                sent=ctx.delivered
                try:
                    if choosing and item.tag=="牌组挑战":
                        if not vine_series.send_lobby(ctx,item.selected,chapter,item.button):
                            old=None
                            ctx.wait(.09)
                            continue
                    else:
                        ctx.phase=kind+"_intro"
                        ctx.click(item.button.x,item.button.y)
                finally:
                    if ctx.delivered!=sent:
                        # 进入列表、切页和说明均只认实际按下的一次，恢复时保留已经发送的页面名。
                        seen.add(item.tag)
                        started=time.monotonic()
                ctx.log("活动导航 · "+item.tag)
                reported=False
                item=None
            old=item
            # 连续漏读时不满速整页扫描。原有普通说明和相邻两帧的等待粒度保持不变。
            ctx.wait(.30 if choosing and elapsed>=6 and item is None else .035)
        except desktop.FocusChange:
            if gate is None:
                raise
            from engine import vine_focus
            started+=vine_focus.resume_lobby(ctx,gate)
            old=None
            next_full=0.
            ctx.phase="vine_navigation"
    if "牌组挑战" in seen:
        # 不论是否指定角色，已经按过挑战都不能因退层重建状态而补按。
        raise RuntimeError("红藤挑战后未核实关卡列表，没有开局")
    if choosing:
        feedback.detail(ctx,"vl_limit")
        if pending:
            raise RuntimeError("红藤切卡后仍未核实展开，未重复点击")
        raise menu_recovery.Unreadable("红藤角色与挑战入口仍未核实，没有开局")
    raise menu_recovery.Unreadable("未核实活动关卡列表，未开局或重复输入")


def _origin(kind,page,frame):
    """只接受后续能重新核实的游戏入口。零星字幕、角色名和转场残字不再结束起点补读。"""
    from devtools import field,gear
    if (_coffee_titles(page) or _room_title(page) or _lobby_title(page)
            or page.has("红藤秘弈-难度","红藤秘奔-难度","特殊小游戏")
            or page.heading("特殊小游戏",region=(532,147,735,209))):
        return True
    if page.world() or page.main_menu() or field.target(page,"agenda_back") or gear.current_map(page,frame):
        return True
    key="coffee" if kind=="peak" else kind
    return any(affairs.target(page,label,frame) for label in
               ("activity_hub","affairs",key+"_card",key+"_travel",key+"_walk",key+"_open"))


def prepare(ctx,kind,*,chapter=0):
    """只恢复玩家选定的活动入口和原角色。开局、营业中、已开牌局及各自的领取不在回调内。"""
    return menu_recovery.route(ctx,lambda:_prepare(ctx,kind,chapter=chapter))


def _prepare(ctx,kind,*,chapter=0):
    """将明确要求开始或预览的一项任务导航到本游戏的列表，接手现有进度时不能调用。"""
    if kind not in ("coffee","vine","peak"):
        raise ValueError("只支持咖啡工坊和红藤秘弈")
    ctx.phase=kind+"_navigation"
    # 只在普通红藤读入口和核对大厅时等待原窗口。主动寻路、地图传送和按 F 不自动重放。
    from engine import vine_focus
    with (vine_focus.lobby_window(ctx) if kind=="vine" else nullcontext()) as gate:
        # 初始读图被切窗中断不计为漏帧，恢复后不复用中断前的候选。
        misses=0
        while misses<6:
            try:
                ctx.check()
                if misses:
                    vision.wait_retry(ctx,misses)
                first=_listing(ctx,kind)
                if not first:
                    misses+=1
                    continue
                page,frame=first
                if page.check_update().blocking_notice():
                    raise RuntimeError("活动起点有其他提示，未操作")
                # 切活动时起点可能仍在另一项。补读大厅不发按键，退出仍需核实完整角色或锁定条件。
                if page.has(*vine_ui.NAMES) or _lobby_title(page):
                    page=vine_ui.lobby_page(page,frame)
                    first=page,frame
                partial=(page.only(vine_ui.NAMES,(74,25,226,94)) and not (_room_title(page) or _lobby_title(page)
                         or page.has("红藤秘弈-难度","红藤秘奔-难度")))
                # 咖啡预览后，两个页签偶尔一起漏读。同帧左上工坊名与右下开局按钮只用于判定原地等待。
                # 这两块沿用营业列表的标题与按钮实测区域，缺页签仍不能取得开局、退出或地图导航许可。
                if (not _coffee_titles(page) and not page.has("特殊小游戏")
                        and not page.heading("特殊小游戏",region=(532,147,735,209)) and
                        page.only(("咖啡工坊",),(75,26,252,103)) and
                        page.only(("开始制作","开始营业"),(1530,897,1770,982))):
                    if kind in ("coffee","peak"):
                        return _lobby(ctx,kind,first=first,chapter=chapter,gate=gate)
                    partial=True
                if page.labels and not partial and _origin(kind,page,frame):
                    break
                misses+=1
            except desktop.FocusChange:
                if gate is None:
                    raise
                vine_focus.resume_lobby(ctx,gate)
        else:
            raise menu_recovery.Unreadable("连续六帧未识别出城市、列表或活动入口，未操作")
        # 个别入口漏掉交易文字时，漫游与活动名共同出现仅允许留在原地识别，不直接从地图重走。
        inside=((_room_title(page) or _lobby_title(page) or page.has("红藤秘弈-难度","红藤秘奔-难度"))
                if kind=="vine" else _coffee_titles(page) or page.has("特殊小游戏")
                or page.heading("特殊小游戏",region=(532,147,735,209)))
        if inside:
            return _lobby(ctx,kind,first=first,chapter=chapter,gate=gate)
    _arrive(ctx,"coffee" if kind=="peak" else kind,first)
    with (vine_focus.lobby_window(ctx) if kind=="vine" else nullcontext()) as gate:
        return _lobby(ctx,kind,chapter=chapter,gate=gate)


def room_text(room):
    """将实际当前档、已解锁上限、实测的绿色通关勾数量格式化，不猜测锁定原因。"""
    names=vine_ui.DIFFICULTIES
    progress=f" · 原局 {room.progress[0]}/{room.progress[1]}" if room.progress else ""
    return f"红藤秘弈 · 已选 {names[room.selected-1]} · 已开放 {room.available}/{room.total} · 已通关 {room.cleared}/{room.total}"+progress


def _choose(ctx,kind,view,frame,button,wanted):
    """选择已开放的预览行。点击穿透改变高亮时，重读原角色列表，已有目标高亮则只核对结果。"""
    from devtools import screen_guard
    if kind not in ("coffee","vine") or view.selected is None or (
            kind=="vine" and (view.room is None or view.room.progress)):
        raise RuntimeError("不是原空闲列表，未切换")
    ctx.phase=kind+"_select"
    sent=ctx.delivered
    # 目标与已开放范围由原计划确定，不从玩家新选中的行推测目标。仅复核未发出的选择。
    for attempt in range(6):
        ctx.check()
        if attempt:
            vision.wait_retry(ctx,attempt)
        data=_listing(ctx,kind,view)
        if not data:
            continue
        page,fresh=data
        checked=_view(kind,page,fresh)
        if not checked or checked.tag!=view.tag or checked.selected is None:
            continue
        if checked.levels!=view.levels or (view.room and (not checked.room or checked.room.progress or
                (checked.room.chapter,checked.room.available,checked.room.cleared,checked.room.total)!=
                (view.room.chapter,view.room.available,view.room.cleared,view.room.total))):
            raise RuntimeError("预览的角色、进度或开放行数变化，未切换")
        if checked.selected==wanted:
            ctx.log("目标关卡已经选中，直接核对结果")
            break
        if checked.selected!=view.selected:
            # 用户点了其他已开放行。仅在相同角色或营业列表内用新高亮重建比较帧。
            view,frame=checked,fresh
            continue
        if kind=="coffee" and view.quote and checked.quote!=view.quote:
            if not checked.quote:
                continue
            raise RuntimeError("营业报价变化，未继续选择")
        x,y=button.x,button.y
        if not vision.same_feature(frame,fresh,(x-72,y-24,x+73,y+25),.48):
            frame=fresh
            continue
        ctx.check()
        if ctx.frame_epoch!=ctx.focus_epoch or fresh is not ctx._frame:
            continue
        if kind=="coffee":
            ctx._coffee_row=(view.levels,checked.selected,wanted)
        else:
            difficulty=vine_ui.DIFFICULTIES[wanted-1]
            ctx._vine_room_target=(view.room.chapter,vision.Label("难度"+difficulty,x,y),difficulty)
        ctx._selection_preview=True
        try:
            ctx.click(x,y)
            break
        except screen_guard.NavChanged:
            if ctx.delivered!=sent:
                raise
            frame=fresh
        finally:
            ctx._selection_preview=False
            ctx._coffee_row=ctx._vine_room_target=None
    else:
        raise RuntimeError("预览关卡连续六次未稳定，未点击或开局")
    # 选择以后只读取列表，不允许在过场时点击任何说明或绕回主菜单。
    previous=None
    deadline=time.monotonic()+7
    # 切换后每次至少等 35 毫秒，空帧不能让七秒观察期提前结束。
    for _ in range(int(7/.035)+2):
        ctx.check()
        if time.monotonic()>deadline:
            break
        data=_listing(ctx,kind,previous)
        current=_view(kind,*data) if data else None
        if kind=="coffee" and current and not current.quote and time.monotonic()<deadline-1:
            # 切换后先等关名、白色选中和价格。预览末秒仍可显示未读清，不能用它开局。
            previous=None
            ctx.wait(.08)
            continue
        if current and current.tag==view.tag and current.selected==wanted and current.same(previous):
            if current.levels!=view.levels or (view.room and (not current.room or current.room.progress or
                    (current.room.chapter,current.room.available,current.room.cleared)!=(
                    view.room.chapter,view.room.available,view.room.cleared))):
                raise RuntimeError("关卡开放状态变化，未开局")
            return current
        previous=current
        ctx.wait(.035)
    raise RuntimeError("未读到所选关卡，未重复点击或开局")


def preview(ctx,kind,*,level=None,room=None,chapter=0):
    """只导航和选关。level 从 1 开始，room 是 I 至 VIII；预览不继承领取或开局选项。"""
    if kind=="vine":
        if level is not None or room is not None and room not in vine_ui.ROOM_CHOICES:
            raise ValueError("包厢预览只能指定最高已解锁、I 至 VIII 或沿用当前")
    elif kind=="coffee" and room is None:
        coffee._check_plan("daily",level,False)
        # 预览只报告现有结算，不从其他执行器接管旧局，不点「跳过并退出」或「重新挑战」。
        from devtools import coffee_targets
        if report:=coffee_targets.preview_report(ctx):
            return report
    elif kind=="peak" and room is None and level is None:
        view,_=prepare(ctx,"peak")
        price=(f"标价 {view.quote[0]} 点行程 · 当前 {view.quote[1]}/300" if view.quote else "行程标价未读清")
        return view.tag+" · "+price+" · 未开始制作"
    else:
        raise ValueError("预览活动或档位不匹配")
    from devtools import vine_series
    try:
        view,frame=prepare(ctx,kind,chapter=chapter)
    except vine_series.LockedRole as locked:
        return str(locked)
    if kind=="vine":
        selected=view.room
        wanted=vine_ui.wanted_room(room,selected)
        if wanted is None:
            return room_text(selected)+" · 本角色已通关，未重玩"
        if wanted>selected.available:
            raise RuntimeError(f"包厢 {room} 未解锁。"+room_text(selected)+"，未开局")
        if selected.progress:
            return room_text(selected)+" · 已保留原局，未点击继续或结算"
        if wanted!=selected.selected:
            # 只取左侧罗马数字行中心。与右下开始按钮相隔约 1500 像素。
            button=vision.Label("包厢 "+room,164,vine_ui.center(wanted))
            selected=_choose(ctx,kind,view,frame,button,wanted).room
        return vine_ui.CHAPTERS[vars(ctx).get("vine_chapter_id",0)]+" · "+room_text(selected)+" · 未开局"
    if view.tag!="营业列表":
        raise RuntimeError("请切到日常营业页，未开始制作")
    target=coffee.level_index(view.levels,"daily",level)
    if target is None:
        return f"日常营业 · 已识别 {len(view.levels)} 关，均有星，未重玩"
    if target!=view.selected:
        button=vision.Label("营业关卡",230,coffee._row(target))
        view=_choose(ctx,kind,view,frame,button,target)
    price=(f"标价 {view.quote[0]} 点行程 · 当前 {view.quote[1]}/300" if view.quote else "行程标价未读清")
    return f"日常营业 · 已选第 {target+1} 关 · {view.levels[target]} 星 · 已开放 {len(view.levels)}/7 · {price} · 未开始制作"
