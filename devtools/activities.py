"""从城市到咖啡、红藤的完整导航。选关预览和实际开始分开，预览没有开局或领取分支。"""
from dataclasses import dataclass
import time

import barista as coffee
import vision
from devtools import affairs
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


def _view(kind,page,frame):
    """按目标游戏读取单帧列表或教学。已在局内、费用弹窗和标题缺失都不能当作起点。"""
    if kind in ("coffee","peak"):
        if page.has("确定") and (button:=coffee.introduction(page,frame)):
            heading=page.only(tuple(coffee.GUIDES),(532,147,735,209))
            return View("说明·"+heading.text,button)
        if page.has("确定","重置","确认","消耗","退出","暂停","结算","放弃","领取","选择咖啡豆","点击空白"):
            raise RuntimeError("咖啡工坊尚有其他交互，未开始")
        if page.has("日常营业","峰值营业"):
            if (page.only(("咖啡工坊",),(75,26,252,103))
                    and page.only(("日常营业",),(80,92,252,164)) and page.has("峰值营业")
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
    if page.has("关卡选择"):
        room=vine_ui.room(page,frame)
        if room:
            hint=vine_ui.instruction(page)
            return View("关卡说明" if hint else "包厢列表",hint,selected=room.selected,room=room)
    elif page.has("-难度") and (button:=vine_ui.guide(page,frame)):
        return View("包厢说明",button)
    elif page.has("秘密交易") and (button:=vine_ui.opponent(page,frame)):
        return View("牌组挑战",button)
    elif page.has("秘密交易"):
        from devtools import vine_series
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
    if kind=="vine" and page.has("咖啡工坊") and page.has("日常营业","峰值营业"):
        steps=("coffee_back",)
    if kind=="coffee" and page.has(*vine_ui.NAMES):
        if page.has("关卡选择"):
            steps=("vine_room_back","vine_lobby_back")
        elif page.has("秘密交易"):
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
            raise RuntimeError("活动旁有未读清的交互选项，未按 F 或重新传送")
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


def _listing(ctx,kind,previous=None):
    """只在寻找红藤列表的首帧尝试预设坐标。复核帧始终整页读，确保不会忽略弹窗和引导。"""
    if kind!="vine" or previous is not None:
        return affairs._scan(ctx)
    from devtools import duel
    frame=duel.sample(ctx)
    if frame is None:
        return None
    page=vine_ui.room_candidate(frame)
    ctx.check()
    # 候选仅能产生“包厢列表”，没有导航按钮。第一次没认出来就查同一帧整页，不再多取一帧。
    return (page,frame) if page else affairs._scan(ctx,frame)


def _lobby(ctx,kind,*,first=None,chapter=0):
    """每个说明页或入口各点一次，其他页面只读。返回双帧核实的列表和第二帧原图。"""
    seen=set()
    old=None
    started=time.monotonic()
    if kind=="vine":
        ctx.vine_chapter_id=0
    # 最多经过角色页、图文引导与选择说明。每步最多读 15 秒，帧上限同时限制离线模拟。
    # 下方只允许七种不重复的说明或切页动作，连同末次等待至多八段。正常超时仍按每段十五秒计算。
    for i in range(8*(int(15/.035)+2)):
        ctx.check()
        if time.monotonic()-started>15:
            break
        data=first if i==0 and first else _listing(ctx,kind,old)
        item=_view(kind,*data) if data else None
        # 实机从包厢退回角色厅时，旧列表还能连续出现两帧。在看见角色厅之前只等画面，
        # 不能把残留的原角色当成新选择失败，也不能重按一次 Esc。等待沿用本段 15 秒总上限。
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
                            raise RuntimeError("角色编号未和目标对应，没有开局")
                        from devtools import field
                        field.step(ctx,"vine_room_back")
                        seen.add("回到大厅")
                        started=time.monotonic()
                        old=None
                        continue
                    ctx.vine_chapter_id=number or vars(ctx).get("vine_chapter_id",0)
                elif chapter:
                    if vine_series.select(ctx,page,frame,chapter,already="已切换" in seen):
                        seen.add("已切换")
                        started=time.monotonic()
                        old=None
                        continue
                    ctx.vine_chapter_id=chapter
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
                return item,data[1]
            # 唯一可点击对象来自 _view 的教学或牌组分支。开局按钮只保存在 room.start，不能走此路径。
            if item.tag not in ("说明·日常营业","说明·特殊小游戏","关卡说明","包厢说明","牌组挑战","切到峰值","切到日常"):
                raise RuntimeError("未识别活动入口，停止导航")
            try:
                vision.unchanged(ctx,data[1],item.button)
            except vision.FrameChanged:
                old=None
                ctx.wait(.045)
                continue
            ctx.check()
            ctx.phase=kind+"_intro"
            ctx.click(item.button.x,item.button.y)
            ctx.log("活动导航 · "+item.tag)
            seen.add(item.tag)
            item=None
            started=time.monotonic()
        old=item
        ctx.wait(.035)
    raise RuntimeError("未核实活动关卡列表，未开局或重复输入")


def prepare(ctx,kind,*,chapter=0):
    """将明确要求开始或预览的一项任务导航到本游戏的列表，接手现有进度时不能调用。"""
    if kind not in ("coffee","vine","peak"):
        raise ValueError("只支持咖啡工坊和红藤秘弈")
    ctx.phase=kind+"_navigation"
    # 活动入口偶尔先绘制背景。等待有效画面，不借重试重新传送、进入柜台或开始一局。
    for index in range(3):
        ctx.check()
        if index:
            ctx.wait(.085)
        first=_listing(ctx,kind)
        if not first:
            continue
        page,frame=first
        if page.check_update().blocking_notice():
            raise RuntimeError("活动起点有其他提示，未操作")
        if page.labels:
            break
    else:
        raise RuntimeError("活动起点不清晰，未操作")
    inside=(page.has("关卡选择","秘密交易","红藤秘弈-难度","红藤秘奔-难度") if kind=="vine" else
            page.has("日常营业","峰值营业","特殊小游戏"))
    if not inside:
        _arrive(ctx,"coffee" if kind=="peak" else kind,first)
        first=None
    return _lobby(ctx,kind,first=first,chapter=chapter)


def room_text(room):
    """将实际当前档、已解锁上限、实测的绿色通关勾数量格式化，不猜测锁定原因。"""
    names=vine_ui.DIFFICULTIES
    progress=f" · 原局 {room.progress[0]}/{room.progress[1]}" if room.progress else ""
    return f"红藤秘弈 · 已选 {names[room.selected-1]} · 已开放 {room.available}/{room.total} · 已通关 {room.cleared}/{room.total}"+progress


def _choose(ctx,kind,view,frame,button,wanted):
    """只允许切换一次目标行。落点未变化且重新读取的解锁范围、关卡与选中项都一致才算成功。"""
    before=vision.unchanged(ctx,frame,button)
    if kind=="vine":
        # 双帧比对和整页复核已通过。最后一帧直接读八行，减少按钮复查到输入之间的延迟。
        state=vine_ui.read_rows(before,view.room.start)
        if not state or (state.chapter,state.selected,state.available,state.cleared)!=(
                view.room.chapter,view.room.selected,view.room.available,view.room.cleared) or view.room.progress:
            raise RuntimeError("包厢选择已经变化，未切换")
    elif (kind!="coffee" or not coffee.menu_label(before) or coffee.inspect_levels(before)!=view.levels
          or view.selected is None or coffee.highlighted(before,view.levels)!=view.selected):
        raise RuntimeError("营业列表已经变化，未切换")
    ctx.phase=kind+"_select"
    ctx.check()
    # 预览和正式选关使用同一份单次行定位证据。它只允许变更左栏，不能代替开局或报价凭据。
    if kind=="coffee":
        ctx._coffee_row=(view.levels,view.selected,wanted)
    else:
        difficulty=vine_ui.DIFFICULTIES[wanted-1]
        ctx._vine_room_target=(view.room.chapter,vision.Label("难度"+difficulty,button.x,button.y),difficulty)
    try:
        ctx.click(button.x,button.y)
    finally:
        if kind=="coffee":
            ctx._coffee_row=None
        else:
            ctx._vine_room_target=None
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
