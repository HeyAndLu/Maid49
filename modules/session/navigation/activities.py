"""从城市到咖啡、红藤的完整导航。选关预览和实际开始分开，预览没有开局或领取分支。"""
from modules.recovery import clicks, incidents, retrying
from modules.vine.navigation import (_room_title, _lobby_title, room_text)
from modules.coffee.navigation import (_coffee_titles)
from contextlib import nullcontext
from dataclasses import dataclass, replace
import time

from modules.coffee import barista as coffee
from modules.control import desktop
from modules.control.vision import position, vision
from modules.session.navigation import activity_marks, affairs
from modules.recovery import menu_recovery
from modules.vine.strategy import vine_ui


@dataclass(frozen=True)
class View:
    """一帧入口判定。标志含已知状态，目标只允许导航按钮；关卡页同时保留经核实的档位。"""
    tag:str
    button:vision.Label|None=None
    levels:tuple=()
    selected:int|None=None
    room:vine_ui.Room|None=None
    # 仅是本帧的营业列表读数。预览、查余额或切换关卡均不据此签发开局许可。
    quote:tuple|None=None
    # 邻牌核实的只是可查看的列表。两帧可以依据不同线索，但角色编号必须一致，不能据此开局。
    by_columns:bool=False
    level_name:str=""
    guide_id:tuple=()
    # 只供红藤现有展示同步。余额不参与同页比较，也不能签发开局或领取许可。
    travel:int|None=None

    def same(self,other):
        """只比较两张完整页面各自确认的区域和状态。坐标使用新帧，页面比较不要求浮字静止。"""
        if (other is None or self.level_name!=other.level_name or self.guide_id!=other.guide_id or
                (self.tag,self.levels,self.selected,self.quote)!=(other.tag,other.levels,other.selected,other.quote)):
            return False
        if self.room:
            # room 已核对角色、固定右下唯一开始或继续按钮。这里只比较列表，不能授权按下开局。
            if (not other.room or self.room.chapter!=other.room.chapter
                    or self.room.total!=other.room.total or self.room.progress!=other.room.progress
                    or self.room.available!=other.room.available or self.room.cleared!=other.room.cleared
                    or self.room.start.text!=other.room.start.text):
                return False
        elif other.room:
            return False
        # 各自须通过 _view 对同一标题、同一目标区域的识别。实际输入之前仍查本帧控件和看护。
        return bool(other.button and self.button.text==other.button.text) if self.button else other.button is None


def _vine_room_view(page,room):
    """沿用同一帧核准的完整包厢列表，另判教学和行程，不重读金框、锁及角色。"""
    try:
        hint=vine_ui.instruction(page)
    except vine_ui.Moving:
        return None
    from modules.management.energy import energy, travel_clock
    return View("关卡说明" if hint else "包厢列表",hint,selected=room.selected,room=room,
                travel=energy.available(page,travel_clock.CAPACITY))


def _view(kind,page,frame,*,chapter=0):
    """按目标游戏读取单帧列表或教学。已在局内、费用弹窗和标题缺失都不能当作起点。"""
    if kind in ("coffee","peak"):
        if page.has("确定"):
            from modules.coffee import coffee_menu
            note=coffee_menu._guide(page,frame)
            identity=coffee_menu._guide_id(page,note)
            if identity:
                return View("说明·"+identity[0],note[1],guide_id=identity)
        if coffee.guide_loading(page):
            return None
        if page.has("确定","重置","确认","消耗","退出","暂停","结算","放弃","领取","选择咖啡豆","点击空白"):
            raise RuntimeError("咖啡工坊尚有其他交互，未开始")
        if _coffee_titles(page) or page.has("咖啡工坊","开始制作"):
            # inspect_levels 自核日常亮签并缓存整列。_listing 与切页目标均会复核 menu_label。
            if coffee.inspect_levels(frame):
                if kind=="peak":
                    button=affairs.target(page,"coffee_to_peak",frame)
                    return View("切到峰值",button) if button else None
                try:
                    # 左栏先亮时仍须核实右侧同名详情。开局由营业模块另取原票。
                    checked=coffee._listing(page,frame,"daily",view_only=True)
                except coffee.ListingMoving:
                    return None
                return View("营业列表",levels=checked.levels,selected=checked.selected,
                            quote=checked.quote,level_name=checked.name)
            if kind=="coffee":
                # daily_tab 已核实峰值详情和选中态，不在外层重复读一遍。
                button=affairs.target(page,"coffee_to_daily",frame)
                return View("切到日常",button) if button else None
            if state:=coffee.peak_state(page,frame):
                return View(state,quote=coffee.peak_quote(frame))
        return None
    # 已发角色挑战后，难度说明可能叠在关卡选择页上。只让完整、排他的专用层先接管。
    if vine_ui.guide_topic(page)=="难度":
        button=vine_ui.guide(page,frame)
        return View("包厢说明",button) if button else None
    if _room_title(page):
        room=vine_ui.room(page,frame)
        if room:
            return _vine_room_view(page,room)
    else:
        from modules.vine import vine_series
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


def _entry_blocked(kind,page,frame):
    """只排除本动作已核实标题、正文、实际按钮的说明层，其余弹窗和资源词完整保留。"""
    if not page.check_update().blocking_notice():
        return False
    button=None
    if kind in ("coffee","peak") and page.has("确定"):
        button=coffee.introduction(page,frame)
    elif kind=="vine" and vine_ui.guide_topic(page)=="难度":
        button=vine_ui.guide(page,frame)
    return not button or not button.bounds or page.without_controls(button).safe().blocking_notice()


def _leave_other(ctx,kind,initial):
    """只退出另一活动的空闲列表。每一层核对一次，最后等到完整探索画面，加载中不按任何键。"""
    from modules.session.navigation import field
    from modules.dungeon import gear, gear_survey
    from modules.combat import lineup
    page,frame=initial
    # 行装轮查结束会留下最后一张地图。仅退出确认过的行装详情，不点该页的快速移动或追踪。
    if state:=gear.current_map(page,frame):
        nav=gear_survey.Navigation(ctx)
        gear_survey._confirm(nav,state)
        initial=gear_survey._back(nav,state)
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
        from modules.coffee import coffee_targets
        return coffee_targets.return_city(ctx)
    # 竞秘角色退回爵区实测含约 20 秒加载界面。仅观察 HUD，绝不向加载界面发送交互。
    # 加载期间只轮询，黑帧返回很快，不能用 105 次探测替代实际经过的秒数。
    deadline=min(ctx.end,time.monotonic()+120)
    misses=0
    loading=False
    while time.monotonic()<deadline:
        ctx.check()
        try:
            frame=retrying.observe(ctx)
            if frame is not None and vision.loading_card(frame,"重归白银城"):
                if not loading:
                    ctx.log("红藤大厅已退出，正在加载白银城")
                    loading=True
                ctx.wait(.35)
                continue
            data=affairs._scan(ctx,frame,observe_only=True) if frame is not None else None
        except vision.TimedOverlay as error:
            # 有确切遮挡要留现场，不能把它算成普通暗场，也不缩短原加载时限。
            incidents.signal(ctx,"read",error=error)
            data=None
        if data and data[0].world():
            clicks.confirm(ctx,frame=data[1])
            return data
        if not data or not data[0].labels or not data[0].has("Alt","功能轮盘","冲刺","缓行"):
            ctx.wait(.09)
            continue
        # 只在末段仍缺探索证据时补读，保留原有的两分钟总限。
        if not misses and time.monotonic()<deadline-12:
            ctx.wait(.09)
            continue
        misses+=1
        if not retrying.wait_retry(ctx,misses,deadline=deadline,frame=data[1]):
            break
    clicks.failed(ctx,"timeout")
    raise RuntimeError("退出活动后尚未回到城市，未打开其他菜单")


def _arrive(ctx,kind,initial,*,skip_at_hub=None):
    """在目标柜台直接交互，或经固定事务卡进入活动地图。只走一次实测步长，绝不靠连按 F 寻路。"""
    initial=_leave_other(ctx,kind,initial)
    page,frame=initial
    op,walk=kind+"_open",kind+"_walk"
    options=(op,walk)
    here=any(affairs.target(page,name,frame) for name in options)
    if not here:
        # 当前位置已有目标场景的交互提示却没有通过校验，不能通过重传绕过。
        names=affairs.VINE_NAMES if kind=="vine" else ("咖啡工坊",)
        if (kind=="coffee" and affairs.counter_hint(page,frame)
                or page.world() and any(t.text in names and position.inside(t.x,t.y,(982,474,1431,650)) for t in page.labels)):
            # 到了柜台但白色交互键与名称不同步。只在原处等双帧，不能按猜测的 F 或再次传送。
            ctx.log("已见活动名称，在原处核对交互键")
            here=True
        else:
            travel=affairs.map_page(ctx,kind,initial=initial,skip_at_hub=skip_at_hub)
            if travel is None:
                return False
            label=affairs.target(travel[0],kind+"_travel",travel[1])
            affairs.send(ctx,kind+"_travel",label,travel)
            if kind=="coffee":
                ctx.log("快速移动已发出，等待室内画面和咖啡机标记")
    # 实机咖啡进门含读条已达 33 秒，给慢盘和首次加载留出两分钟。读到目标就立即前进，不固定等待。
    before=ctx.delivered
    try:
        action,button,data=affairs.wait(ctx,options,initial=initial if here else None,timeout=12 if here else 120)
        prompt=affairs.send(ctx,action,button,data,return_prompt=action==walk)
        if action==walk:
            action,button,data=affairs.wait(ctx,(op,),initial=prompt)
            affairs.send(ctx,action,button,data)
    except menu_recovery.Unreadable as error:
        if here and ctx.delivered==before:
            raise
        # 快传或 W 已发。不能因下一阶段仍在淡入让 route 从菜单再发同一段。
        clicks.failed(ctx,"read",error=error,pending=True)
        raise RuntimeError("已发出活动移动请求，尚未核实交互，未重复传送或前进") from error
    ctx.log("已核实活动名称与交互位置，等待列表")
    return True


def _listing(ctx,kind,previous=None,*,target=0,observe_only=False):
    """只在寻找红藤列表的首帧尝试预设坐标。复核帧始终整页读，确保不会忽略弹窗和引导。"""
    if kind!="vine" or previous is not None:
        return affairs._scan(ctx,observe_only=observe_only)
    from modules.combat import duel
    frame=retrying.observe(ctx) if observe_only else duel.sample(ctx)
    if frame is None:
        return None
    if target:
        # 角色刚切走时，先看编号小框。这里只决定何时值得整页识别，不提供落点。
        from modules.vine import vine_series
        if not vine_series.unfolding(frame,target):
            return None
        return affairs._scan(ctx,frame)
    page=vine_ui.room_candidate(frame)
    ctx.check()
    # 候选仅能产生“包厢列表”，没有导航按钮。第一次没认出来就查同一帧整页，不再多取一帧。
    return (page,frame) if page else affairs._scan(ctx,frame)


def _quote_gap(ctx,frame,*,peak,attempt):
    """只诊断本帧已经失败的报价。缺项代码不提供单价、余额或开局许可。"""
    from modules.coffee import coffee_modes
    try:
        issue=coffee_modes.quote_issue(frame,peak=peak)
    except (desktop.Stopped,desktop.FocusChange):
        raise
    except Exception as error:
        clicks.failed(ctx,"coffee_quote",frame=frame,error=error,attempt=attempt,
                      expected="营业列表",observed="营业列表",quote_read=False)
        raise
    reason,details={
        "wallet":("已定位票券，未读清当前行程余额",{"ticket_found":True,"wallet_read":False}),
        "icon":("未核实唯一的行程图标和关卡票券",{"ticket_found":False}),
        "digits":("行程余额和票券已核实，未读清完整票价",{"wallet_read":True,"ticket_found":True}),
        "ok":("同帧复查可读，仍须新帧核对完整报价",{"wallet_read":True,"ticket_found":True}),
    }.get(issue,("本帧未能核实票价和行程",{}))
    if attempt<=retrying.MAX_RETRIES:
        details.update(attempt=attempt,limit=retrying.MAX_RETRIES)
    clicks.failed(ctx,"coffee_quote",frame=frame,expected="营业列表",observed="营业列表",
                  quote_read=False,**details)
    prefix=("已到工坊列表，正在补读票价和行程" if not attempt else
            "工坊列表 · 等待选关显示完整" if attempt>retrying.MAX_RETRIES else
            f"工坊列表 · 第 {attempt}/{retrying.MAX_RETRIES} 次补读")
    ctx.log(prefix+" · "+reason)
    return reason


# 未传选择意图和明确选首个零星关（None）不同，不能用预算或价格猜玩家指定的关号。
_NO_SELECTION=object()


def _without_quote(ctx,view,level):
    """只交回已核实的空闲列表，返回用途说明。目标关仍由营业模块重认、核价和开票。"""
    if (view.tag!="营业列表" or not view.level_name or type(view.selected) is not int
            or not 0<=view.selected<len(view.levels) or view.button is not None):
        return None
    if ctx.task_id=="travel_read" and not ctx.paid:
        return "只交回列表核对当前行程"
    if ctx.task_id=="fast":
        # 第一张图出现锁行时仍沿用原补读流程，不能在诊断旧行报价时先抛出未解锁。
        if len(view.levels)<coffee.DAILY_LEVELS:
            return None
        target=coffee.level_index(view.levels,"fast")
    elif ctx.task_id=="coffee" and level is not _NO_SELECTION:
        if type(level) is int and level>len(view.levels):
            return None
        target=coffee.level_index(view.levels,"daily",level)
        if target is None:
            return "仅供复核已开放关卡均已得星"
    else:
        return None
    if target!=view.selected:
        return f"仅供切到第 {target+1} 关，目标关另核实价"
    return None


def _balance_view(ctx,current,previous):
    """只读当前行程时，其他关的星数不影响余额。同关高亮、详情和有值的报价仍要一致。"""
    return bool(ctx.task_id=="travel_read" and not ctx.paid and current and previous
                and not vars(ctx).get("_payment")
                and current.tag==previous.tag=="营业列表"
                and current.button is None and previous.button is None
                and current.level_name and current.level_name==previous.level_name
                and type(current.selected) is int and type(previous.selected) is int
                and current.selected==previous.selected
                and 0<=current.selected<min(len(current.levels),len(previous.levels))
                and not (current.quote and previous.quote and current.quote!=previous.quote))


def _read_list_quote(ctx,kind,initial,frame,deadline,*,coffee_level=_NO_SELECTION):
    """已在营业列表，专门复核同一模式的现场报价。此阶段没有输入或重新导航路径。"""
    peak=kind=="peak"
    preview=ctx.task_id==("peak_preview" if peak else "coffee_preview")
    # 已看见完整列表，前一次导航已完成。注销它的补点资格，价格失败只属于这次读数。
    clicks.confirm(ctx,frame=frame)
    reason=_quote_gap(ctx,frame,peak=peak,attempt=0)
    scope=(ctx.game.pid,ctx.game.hwnd,ctx.game.size,ctx.phase,ctx.task_id,ctx.delivered)
    game,epoch=ctx.game,ctx.focus_epoch
    owner=menu_recovery._scope(ctx)
    usage="仅供预览" if preview else None
    if kind=="coffee" and not preview:
        usage=_without_quote(ctx,initial,coffee_level)
    # 每轮只比较新位置的相邻两张完整列表。空报价不流向原关开局或今日行程预算。
    for number in range(1,retrying.MAX_RETRIES+1):
        if not retrying.wait_retry(ctx,number,deadline=deadline,report=False):
            break
        previous=None
        stamp=ctx.game,ctx.focus_epoch
        for adjacent in range(2):
            if adjacent:
                if time.monotonic()+.035>=deadline:
                    break
                ctx.wait(.035)
            ctx.check()
            if (scope!=(ctx.game.pid,ctx.game.hwnd,ctx.game.size,ctx.phase,ctx.task_id,ctx.delivered)
                    or not ctx.same_read_scope(game,epoch)):
                incidents.signal(ctx,"blocked",expected="营业列表")
                raise RuntimeError("工坊列表补读期间原窗口、任务或投递发生变化，未开局")
            data=None
            try:
                data=_listing(ctx,kind,observe_only=True)
                current=_view(kind,*data) if data else None
                if current and current.tag==initial.tag and data[0].blocking_notice():
                    raise vision.TimedOverlay("营业列表仍有其他提示")
            except menu_recovery.Unreadable as error:
                # 明确到过列表后，未知遮层和误读不能触发原入口的整段导航回退。
                incidents.signal(ctx,"read",frame=data[1] if data else ctx._frame,error=error,attempt=number)
                raise RuntimeError("工坊列表补读期间页面变化，未开局或重走导航") from error
            except vision.TimedOverlay as error:
                incidents.signal(ctx,"read",frame=data[1] if data else None,error=error,attempt=number)
                ctx.log(f"工坊列表 · 第 {number} 次补读遇到短暂遮挡，未发输入")
                break
            ctx.check()
            image=data[1] if data else None
            if (scope!=(ctx.game.pid,ctx.game.hwnd,ctx.game.size,ctx.phase,ctx.task_id,ctx.delivered)
                    or not ctx.same_read_scope(game,epoch)):
                incidents.signal(ctx,"blocked",frame=image,expected="营业列表")
                raise RuntimeError("工坊列表补读期间原窗口、任务或投递发生变化，未开局")
            if (not current or current.tag!=initial.tag or current.button or image is not ctx._frame
                    or stamp!=(ctx.game,ctx.focus_epoch) or ctx.frame_epoch!=ctx.focus_epoch
                    or ctx.focus_pending.is_set() or time.monotonic()>=deadline):
                incidents.signal(ctx,"read",frame=image,attempt=number,expected="营业列表")
                ctx.log(f"工坊列表 · 第 {number} 次补读未确认同一列表，未重走导航")
                break
            if (not _balance_view(ctx,current,initial) and
                    (current.selected,current.levels,current.level_name)!=(initial.selected,initial.levels,initial.level_name)):
                incidents.signal(ctx,"unstable",frame=image,attempt=number,expected="营业列表")
                reason="关名、开放行或高亮与原列表不符"
                ctx.log(f"工坊列表 · 第 {number} 次补读 · "+reason)
                break
            if not current.quote:
                reason=_quote_gap(ctx,image,peak=peak,attempt=number)
                if not usage:
                    break
            if usage and (not current.quote or previous is not None and not previous.quote):
                # 两帧之一缺价仅交回列表。不能拼出报价，两笔完整但冲突的报价仍交 same 否决。
                if previous is not None:
                    previous=replace(previous,quote=None)
                    current=replace(current,quote=None)
                if not preview and (owner!=menu_recovery._scope(ctx) or not menu_recovery._ready(ctx)
                        or ctx.task_id=="travel_read" and ctx.paid):
                    incidents.signal(ctx,"blocked",frame=image,expected="营业列表")
                    raise RuntimeError("空闲列表的任务、归属或在途状态已变化，未交接")
            if previous is None:
                previous=current
                if current.quote:
                    ctx.log(f"工坊列表 · 第 {number} 次补读已见完整报价，正在核对同关高亮和行程")
                continue
            if not current.same(previous) and not _balance_view(ctx,current,previous):
                incidents.signal(ctx,"unstable",frame=image,attempt=number,expected="营业列表")
                reason="票价、行程或关卡选中态未稳定"
                ctx.log(f"工坊列表 · 第 {number} 次补读 · "+reason)
                break
            ctx.check()
            if (image is not ctx._frame or stamp!=(ctx.game,ctx.focus_epoch)
                    or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set()):
                incidents.signal(ctx,"motion",frame=image,expected="营业列表")
                break
            clicks.confirm(ctx,frame=image)
            ctx.log(f"工坊列表 · 第 {number} 次补读"+("已核实票价和当前行程" if current.quote else
                                                  usage+"，价格未读清，未开局"))
            return current,image
    # route 只接 Unreadable。已经看见目标列表时不得把价格缺读降级为迷路再退回菜单。
    raise RuntimeError("已到工坊列表，"+reason+"，未开局或重走导航")


def _scope(ctx):
    """一个连续判定只使用同一游戏快照、焦点代次、送达序号和任务。"""
    return ctx.game,ctx.focus_epoch,ctx.delivered,ctx.task_id


def _current(ctx,stamp,frame):
    """取帧后、交还列表或输入前均检查归属。看护刚恢复原窗也必须再拍，旧图不能作证。"""
    ctx.check()
    return bool(frame is not None and frame is ctx._frame and stamp[0] is ctx.game
                and stamp==_scope(ctx) and ctx.frame_epoch==ctx.focus_epoch and not ctx.focus_pending.is_set())


def _send_vine_lobby(ctx,current,target,button):
    """未发返回假，已发待观察返回真。仅同窗原动作的已核销画面可返回首帧 View，仍须新帧核实。"""
    from modules.vine import click_result,reading,vine_series
    game,epoch,sent,task=_scope(ctx)
    owner=vars(ctx).get("_menu_owner"),vars(ctx).get("cycle_owner")
    phase="vine_intro" if current==target else "vine_chapter"
    try:
        prior=vars(ctx).get("_last_click")
        result,arrival=vine_series.send_lobby(ctx,current,target,button)
        action=vars(ctx).get("_last_click")
        if not result and (ctx.delivered!=sent or action is not prior and not clicks.unsent(ctx,action)):
            clicks.failed(ctx,"receipt",pending=True)
            raise RuntimeError("红藤大厅动作未确认撤销，未重复点击")
        if not arrival:
            return result
        frame,observed=arrival
        # 只继承这次首发后核销的不可写全图。平移、失焦、补点或归属变更均走原观察流程。
        if (not click_result.returned(ctx,action) or not action.finished or not action.attempted
                or action.uncertain or action.before!=sent or action.retries or action.phase!=phase
                or action.game is not game or action.epoch!=epoch or frame is not ctx._frame):
            return True
        page=vision.frame_page(frame)
        if page is None:
            return True
        # 沿用列表入口的遮挡、当前帧和原窗检查。复用原全图识别，页面被修正时重新取证。
        try:
            data=affairs._scan(ctx,frame,observe_only=True)
        except vision.TimedOverlay as error:
            clicks.failed(ctx,"read",frame=frame,error=error)
            return True
        until=reading.deadline(ctx)
        if (not data or data[0] is not page or ctx.game is not game or ctx.focus_epoch!=epoch
                or ctx.phase!=phase or ctx.task_id!=task or ctx.delivered!=sent+1
                or action is not vars(ctx).get("_last_click")
                or owner!=(vars(ctx).get("_menu_owner"),vars(ctx).get("cycle_owner"))
                or not action.sent_at<=ctx.last_frame<=time.monotonic()<until):
            return True
        if current!=target:
            return observed
        item=_vine_room_view(page,observed)
        return item if item and item.tag=="包厢列表" else True
    except RuntimeError as error:
        # 两个上游入口尚无独立的“已发待观察”异常。仅精确接这两个出口，任何其它拒绝原样上抛。
        if type(error) is not RuntimeError or str(error) not in (
                "点击后未核实下一页，操作结果不明","红藤角色导航出现未确认提示"):
            raise
        ctx.check()
        act=vars(ctx).get("_last_click")
        if (not click_result.returned(ctx,act) or not act.attempted or not act.failed or act.uncertain
                or act.finished or act.requested or act.retries not in (0,1) or act.before!=sent+act.retries
                or task!=ctx.task_id or task not in ("vine","vine_preview") or ctx.phase!=phase or act.phase!=phase
                or not ctx.same_read_scope(game,epoch) or not ctx.same_read_scope(act.game,act.epoch)
                or owner!=(vars(ctx).get("_menu_owner"),vars(ctx).get("cycle_owner"))
                or ctx.claim_attempted or vars(ctx).get("_payment") is not None
                or vars(ctx).get("_reward_quote") is not None or getattr(ctx.run_record,"pending",None)
                or ctx.ledger and ctx.ledger.pending()):
            raise
        frame=ctx._frame
        page=vision.recognized(frame).safe() if frame is not None and ctx.frame_epoch==ctx.focus_epoch else None
        guide=bool(current==target and page and vine_ui.difficulty_pending(page))
        if str(error)=="红藤角色导航出现未确认提示" and not guide:
            raise
        if page and (page.blocking_notice() and not guide or
                     page.has("登录","验证","是否","取消","消耗","领取","支付","放弃","充值","确认")):
            raise
        ctx.log("红藤难度说明正在展开，只等完整正文" if guide else "红藤已发送，沿用原时限等待角色或列表，不重复点击")
        return True


def _lobby(ctx,kind,*,first=None,chapter=0,gate=None,partial=False,coffee_level=_NO_SELECTION):
    """仅无副作用的原标签或独立说明可申请一次翻页重读。列表仍需双帧一致。"""
    seen=set()
    old=None
    old_scope=None
    origin=(ctx.game.pid,ctx.game.hwnd,ctx.game.size,ctx.task_id)
    outgoing=None
    retried=set()
    left_source=False
    started=time.monotonic()
    from modules.management.orchestration import feedback
    from modules.control.evidence import NavChanged
    # 到过哪张牌、哪次点击还没有回读，只在本次访问内保留。切窗只清帧，不清已发送标记。
    pending=expected=0
    guide_wait=False
    next_full=0.
    reported=False
    if kind=="vine":
        ctx.vine_chapter_id=0
    # 普通静态入口与公共菜单共用 30 秒，红藤角色原有的 45/90 秒观察不缩短。
    # 6 秒未推进只提示一次，仍在原地读帧。短暂转场约每 90 毫秒看一次，长等待降到每 300 毫秒。
    # 时间只按真实导航推进重新计算。六张角色之间单向移动，另给原有的八段说明与切页留足帧数。
    choosing=kind=="vine" and bool(chapter)
    limit=45 if choosing else affairs.static_limit()
    misses=0

    def reread(frame,code="read",error=None):
        """同一入口的空帧、局部缺字与不稳定共用五轮。只有实际翻页、送达才另计。"""
        nonlocal misses
        misses+=1
        clicks.failed(ctx,code,frame=frame,error=error,attempt=misses)
        end=min(ctx.end,started+(2*limit if pending else limit))
        return affairs.wait_read(ctx,misses,static=not choosing,deadline=end,report=False)

    frames_per_step=int((2*limit if choosing else limit)/.035)+2
    for i in range((14 if choosing else 8)*frames_per_step):
        try:
            ctx.check()
            if origin!=(ctx.game.pid,ctx.game.hwnd,ctx.game.size,ctx.task_id):
                raise RuntimeError("活动入口的原窗口或任务已变化，未继续")
            stamp=_scope(ctx)
            if old_scope and (stamp!=old_scope or stamp[0] is not old_scope[0]):
                old=None
                # 已送达的角色、挑战和页面名仍在，旧按钮和报价不能给下一帧补点资格。
                if outgoing:
                    left_source=True
                    outgoing=None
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
            probe=pending if not misses and old is None and time.monotonic()<next_full else 0
            if pending and not probe:
                next_full=time.monotonic()+1.
            repeat=False
            data=None
            try:
                data=first if (i==0 and first and first[1] is ctx._frame and ctx.frame_epoch==stamp[1]) else _listing(ctx,kind,old,target=probe,
                                                           observe_only=bool(misses or seen or pending or guide_wait))
                if (kind=="vine" and data and data[0].blocking_notice()
                        and not (vine_ui.guide_topic(data[0])=="难度" and (
                            vine_ui.difficulty_pending(data[0]) or vine_ui.guide(data[0],data[1])))):
                    clicks.failed(ctx,"blocked",frame=data[1])
                    raise RuntimeError("红藤大厅有未确认的其他提示，停止导航")
                item=_view(kind,*data,chapter=chapter) if data else None
                if kind=="vine" and data and not item and vine_ui.difficulty_pending(data[0]):
                    if not guide_wait:
                        clicks.failed(ctx,"read",frame=data[1],title_found=True,target_valid=False)
                    guide_wait=True
                if kind=="vine" and item and item.room and choosing and (
                        pending or "牌组挑战" in seen and item.room.chapter!=chapter):
                    clicks.failed(ctx,"wrong_view",frame=data[1],pending=True)
                    raise RuntimeError("红藤未确认原角色的挑战结果，保留当前列表")
            except vision.TimedOverlay as error:
                left_source=True
                old=None
                if choosing and not misses and (pending or "牌组挑战" in seen or "回到大厅" in seen) and (
                        elapsed<(2*limit if pending else limit)-12):
                    clicks.failed(ctx,"read",frame=data[1] if data else ctx._frame,error=error)
                    ctx.wait(.30)
                    continue
                if not reread(data[1] if data else ctx._frame,error=error):
                    break
                continue
            frame=data[1] if data else None
            if data and not _current(ctx,stamp,frame):
                old=outgoing=None
                left_source=True
                continue
            old_scope=stamp
            if outgoing and (not item or not item.same(outgoing)):
                left_source=True
            # 角色转场可能非常慢。正常等待不消耗补读次数，开始补读后不再回到短轮询。
            # 六秒是慢机提示点。刚投递的切牌、挑战或返回大厅仍按原 45/90 秒等目标层。
            changing=choosing and (pending or "牌组挑战" in seen or
                                   "回到大厅" in seen and "已见大厅" not in seen)
            settling=not (misses or (partial and i==0)) and (
                elapsed<(6 if choosing else 1.6) or changing and elapsed<(2*limit if pending else limit)-12)
            if not item:
                old=None
                if settling or (not misses and choosing and not data and
                                elapsed<(2*limit if pending else limit)-12):
                    ctx.wait(.09 if elapsed<6 else .30)
                elif not reread(frame):
                    break
                continue
            if kind in ("coffee","peak") and item.tag in ("营业列表",coffee.PEAK) and not item.quote:
                return _read_list_quote(ctx,kind,item,frame,min(ctx.end,time.monotonic()+limit),coffee_level=coffee_level)
            if choosing and "牌组挑战" in seen and item and item.tag in ("牌组挑战","角色条件"):
                # 已按挑战，此时仅等列表或进入说明，不能把残留大厅或其他角色页当成空列表。
                old=None
                if settling:
                    ctx.wait(.10)
                elif not reread(frame):
                    break
                continue
            if choosing and "牌组挑战" not in seen:
                # 不复点旧卡，不跨过未经确认的中间角色。目标不符或动画仍在时只取新帧。
                # 已实际进入所选关卡列表时，独立检查列表本身。不要求退回大厅重走一遍。
                arrived=bool(item and item.room and not item.button and item.room.chapter==chapter)
                if (item and item.tag=="牌组挑战" and not item.selected
                        or expected and not arrived and (not item or item.tag not in ("牌组挑战","角色条件")
                                                         or item.selected!=expected)):
                    old=None
                    if settling:
                        ctx.wait(.09)
                    elif not reread(frame):
                        break
                    continue
            # 实机从包厢退回角色厅时，旧列表还能连续出现两帧。在看见角色厅之前只等画面，
            # 不能把残留的原角色当成新选择失败，也不能重按一次 Esc。
            if kind=="vine" and "回到大厅" in seen and "已见大厅" not in seen:
                if not item or item.tag not in ("牌组挑战","角色条件"):
                    old=None
                    if settling:
                        ctx.wait(.08)
                    elif not reread(frame):
                        break
                    continue
                if item.same(old):
                    seen.add("已见大厅")
            stable_item=item.same(old) or _balance_view(ctx,item,old)
            if old and not stable_item and not settling:
                # 切页出现新标题时另外取一对相邻帧，不能把旧标题或旧报价拼到新页。
                if item.tag==old.tag:
                    old=item
                    if not reread(frame,"unstable"):
                        break
                    continue
            if outgoing and item and stable_item and item.same(outgoing) and elapsed>=1.6:
                # 普通页签和有独立标题的说明层才可以重新定位。角色切换及挑战请求要等待原目标。
                tab=item.tag.startswith("切到")
                intro=item.tag.startswith("说明·")
                page,frame=data
                # 已核实的说明页仅排除本帧这一枚“确定”，旁边的同名按钮和收费弹层仍否决。
                rest=page.without_controls(item.button) if intro and item.button else page
                if (not left_source and not choosing and (tab or intro) and item.button and item.tag not in retried
                        and not rest.blocking_notice() and not rest.dialog()
                        and not page.has("消耗","购买","支付","领取","重置","登录","验证","更新")
                        and frame is ctx._frame and ctx.frame_epoch==ctx.focus_epoch):
                    clicks.failed(ctx,"same_page",frame=frame,same_page=True)
                    try:
                        next_data=affairs._scan(ctx,observe_only=True)
                        new=_view(kind,*next_data,chapter=chapter) if next_data else None
                    except vision.TimedOverlay as error:
                        old=outgoing=None
                        left_source=True
                        if not reread(getattr(ctx,"_frame",None),"read",error):
                            break
                        continue
                    if not new or not _current(ctx,stamp,next_data[1]):
                        old=outgoing=None
                        left_source=True
                        if not reread(next_data[1] if next_data else None,"read"):
                            break
                        continue
                    if not item.same(new):
                        # 原点击迟到的翻页结果。留给下一轮核实，不能把新页控件当成原按钮。
                        old=new
                        left_source=True
                        continue
                    rest=next_data[0].without_controls(new.button) if intro else next_data[0]
                    if (not new.button or rest.dialog() or rest.blocking_notice()
                            or next_data[0].has("消耗","购买","支付","领取","重置","登录","验证","更新")):
                        clicks.failed(ctx,"wrong_view",frame=next_data[1])
                        raise RuntimeError("补点前活动标题或控件已变化")
                    retried.add(item.tag)
                    repeat=True
                    item,data=new,next_data
                    page,frame=data
                elif not choosing and item.tag in seen and (tab or intro):
                    # 遮挡或平移已经撤掉补点资格，原动作仍可能稍后完成，只等结果。
                    outgoing=None
                    clicks.failed(ctx,"same_page",frame=frame,same_page=True,can_repeat=False)
            if item.tag in seen and not repeat and not settling:
                old=None
                if not reread(frame,"same_page"):
                    break
                continue
            if (repeat or item.tag not in seen) and (item.same(old) if repeat else stable_item):
                # 角色只在大厅切换。指定了别的角色而起点在关卡选择时，先返回大厅，不能点开始。
                if outgoing and item.tag!=outgoing.tag and not pending:
                    if item.button or kind=="vine":
                        clicks.confirm(ctx,frame=data[1])
                    outgoing=None
                    misses=0
                if kind=="vine" and (item.tag in ("牌组挑战","角色条件") or item.room and not item.button):
                    from modules.vine import vine_series
                    page,frame=data
                    # 锁定页可查看条件或切到其他角色。无论是否预览，绝不从该页进入开局。
                    if item.tag=="角色条件" and chapter in (0,item.selected):
                        raise vine_series.LockedRole(vine_series.lock_text(item.selected,item.levels[0]))
                    if item.room:
                        # 两帧列表已核对编号与选中行，不再由单帧整页文字改写已确认角色。
                        number=item.room.chapter
                        if chapter and number!=chapter:
                            if item.room.progress:
                                clicks.failed(ctx,"blocked",frame=frame)
                                raise RuntimeError("当前角色有未结束的牌局，已保留进度")
                            if "牌组挑战" in seen or "回到大厅" in seen:
                                clicks.failed(ctx,"wrong_view",frame=frame)
                                raise RuntimeError("红藤关卡角色与目标不符，没有开局")
                            from modules.session.navigation import field
                            # 退回键可能在按住时失焦。只有托管按下后才登记已发送。
                            sent=ctx.delivered
                            try:
                                field.step(ctx,"vine_room_back")
                            finally:
                                # 临按前失焦可回到原列表再核。按下后失焦只能等大厅，不得再次发送 Esc。
                                if ctx.delivered!=sent:
                                    seen.add("回到大厅")
                                    misses=0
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
                            if current!=pending:
                                clicks.failed(ctx,"wrong_view",frame=frame)
                                raise RuntimeError("未取得已发出的角色回读，停止切换")
                            clicks.confirm(ctx,frame=frame)
                            outgoing=None
                            if not (item.by_columns or old.by_columns):
                                ctx.log(f"红藤角色 · 已展开 {current:02d}")
                                feedback.detail(ctx,"vl_open")
                            # 已从旧牌到达目标，开始这一页的观察期限。expected 仍限制为刚核实的角色。
                            pending=0
                            started=time.monotonic()
                            misses=0
                            reported=False
                        if current!=chapter:
                            marker=vine_series.next_card(page,frame,chapter,inspect=ctx.task_id=="vine_preview")
                            if not marker or marker[0]!=current or not marker[1]:
                                old=None
                                if not reread(frame):
                                    break
                                continue
                            _,button,target=marker
                            # 每次只允许朝选定角色靠近一步，发出后必须确认这个实际目标。
                            if abs(target-chapter)>=abs(current-chapter):
                                clicks.failed(ctx,"wrong_view",frame=frame)
                                raise RuntimeError("红藤切换方向未核实，未点角色")
                            sent=ctx.delivered
                            try:
                                changed=_send_vine_lobby(ctx,current,target,button)
                            finally:
                                # 点下后才失焦时要保留切换目标。切回时只看展开结果，不能重复切牌。
                                if ctx.delivered!=sent:
                                    outgoing=item
                                    pending=expected=target
                                    started=getattr(vars(ctx).get('_last_click'),'sent_at',0) or time.monotonic()
                                    misses=0
                            if not changed:
                                old=None
                                if not reread(getattr(ctx,"_frame",None),"motion"):
                                    break
                                continue
                            next_full=started+1.
                            reported=False
                            old=changed if isinstance(changed,View) else None
                            if old:
                                old_scope=_scope(ctx)
                            continue
                        if item.by_columns or old.by_columns:
                            ctx.log("红藤角色 · 右侧依次是 03、04、05，进入列表核实阿芙")
                            feedback.detail(ctx,"vl_columns")
                if not item.button:
                    # 咖啡只把本次页面的实读报价交还调用方。主动查行程由查询入口自行处理。
                    if not _current(ctx,stamp,data[1]):
                        old=None
                        continue
                    if kind=="vine" and item.travel is not None and item.travel==old.travel:
                        # 只同步同一对列表均实读一致的余额，缺可选读数不再推翻已核实的关卡。
                        from modules.management.energy import travel_clock
                        travel_clock.observe(ctx,item.travel)
                        if not _current(ctx,stamp,data[1]):
                            old=None
                            continue
                    clicks.confirm(ctx,frame=data[1])
                    return item,data[1]
                # 唯一可点击对象来自 _view 的教学或牌组分支。开局按钮只保存在 room.start，不能走此路径。
                if item.tag not in ("说明·日常营业","说明·特殊小游戏","关卡说明","包厢说明","牌组挑战","切到峰值","切到日常"):
                    clicks.failed(ctx,"wrong_view",frame=data[1])
                    raise RuntimeError("未识别活动入口，停止导航")
                # 指定角色时看护会在按下前独立重读角色与挑战，不再为按钮轮廓额外制造一张未识别帧。
                if not (choosing and item.tag=="牌组挑战"):
                    try:
                        # 普通导航须在独立新页重新读出同名按钮，用新页坐标交给控制器。
                        latest=affairs._scan(ctx,observe_only=True)
                        live=_view(kind,*latest,chapter=chapter) if latest else None
                        if not live or not live.same(item) or not live.button:
                            raise retrying.FrameChanged("活动入口已切换，未沿用旧位置")
                        item,data=live,latest
                    except (retrying.FrameChanged,vision.TimedOverlay) as error:
                        if repeat:
                            outgoing=None
                            left_source=True
                        old=None
                        if not reread(getattr(ctx,"_frame",None),"motion",error):
                            break
                        continue
                if not _current(ctx,stamp,data[1]):
                    old=None
                    if repeat:
                        outgoing=None
                        left_source=True
                    continue
                sent=ctx.delivered
                prior=vars(ctx).get("_last_click")
                opened=None
                try:
                    if choosing and item.tag=="牌组挑战":
                        opened=_send_vine_lobby(ctx,item.selected,chapter,item.button)
                        if not opened:
                            if ctx.delivered!=sent:
                                clicks.failed(ctx,"blocked")
                                raise RuntimeError("挑战已发送但结果不明，未重发")
                            old=None
                            if not reread(getattr(ctx,"_frame",None),"motion"):
                                break
                            continue
                    else:
                        ctx.phase=kind+"_intro"
                        if repeat:
                            remaining=(data[0].without_controls(item.button) if item.tag.startswith("说明·")
                                       else data[0])
                            if (remaining.safe().blocking_notice()
                                    or remaining.has("消耗","购买","支付","领取","重置","登录","验证","更新")):
                                clicks.failed(ctx,"blocked",frame=data[1])
                                raise RuntimeError("活动入口已被其他提示遮挡")
                            if not clicks.retry_once(ctx,data[1],kind="tab" if item.tag.startswith("切到") else "dismiss",
                                                     same_page=True,same_target=True,unchanged=True):
                                # 补点资格已撤，仍在原时限内只读原点击的结果。
                                old=outgoing=None
                                left_source=True
                                continue
                        ctx.click(item.button.x,item.button.y)
                        if ctx.delivered!=sent+1:
                            clicks.failed(ctx,"blocked")
                            raise RuntimeError("活动说明点击回执不唯一，停止导航")
                except (NavChanged,retrying.FrameChanged) as error:
                    # 临按判定帧由公共看护在撤权前登记。只有确实未发的原意图可重定位。
                    action=vars(ctx).get("_last_click")
                    if (repeat and ctx.delivered==sent and action is not prior
                            and (not action or action.uncertain or action.attempted or action.sent_at)):
                        clicks.failed(ctx,"receipt",error=error,pending=True)
                        raise
                    if (choosing and item.tag=="牌组挑战" or ctx.delivered not in (sent,sent+1)
                            or ctx.delivered==sent and not repeat and
                            (action is prior or not clicks.unsent(ctx,action))):
                        clicks.failed(ctx,"blocked",error=error)
                        raise
                    old=None
                    if ctx.delivered==sent+1 or repeat:
                        clicks.failed(ctx,"motion",error=error)
                        left_source=True
                        outgoing=None
                    elif not reread(None,"motion",error):
                        break
                    continue
                finally:
                    if repeat:
                        clicks.cancel_retry(ctx)
                    if ctx.delivered!=sent:
                        # 进入列表、切页和说明均只认实际按下的一次，恢复时保留已经发送的页面名。
                        old_scope=_scope(ctx)
                        left_source=(old is None or ctx.game is not stamp[0] or ctx.focus_epoch!=stamp[1])
                        outgoing=None if left_source else item
                        seen.add(item.tag)
                        started=time.monotonic()
                        if choosing and item.tag=="牌组挑战":
                            started=getattr(vars(ctx).get('_last_click'),'sent_at',0) or started
                        misses=0
                ctx.log("活动导航 · "+item.tag)
                reported=False
                item=opened if isinstance(opened,View) else None
            old=item
            # 连续漏读时不满速整页扫描。原有普通说明和相邻两帧的等待粒度保持不变。
            ctx.wait(.30 if choosing and elapsed>=6 and item is None else .035)
        except menu_recovery.Unreadable as error:
            if not (seen or pending or guide_wait or expected):
                raise
            clicks.failed(ctx,"read",error=error,expected="关卡列表")
            raise RuntimeError("已进入活动切页或说明，保留原目标，未重走入口") from error
        except desktop.FocusChange:
            left_source=True
            if gate is None:
                raise
            from modules.vine.strategy import vine_focus
            started+=vine_focus.resume_lobby(ctx,gate)
            old=old_scope=outgoing=None
            next_full=0.
            ctx.phase="vine_navigation"
    clicks.failed(ctx,"timeout",expected="关卡列表")
    if guide_wait:
        raise RuntimeError("红藤难度说明或其后列表尚未读齐，保留当前页，未重走挑战")
    if "牌组挑战" in seen:
        # 不论是否指定角色，已经按过挑战都不能因退层重建状态而补按。
        raise RuntimeError("红藤挑战后未核实关卡列表，没有开局")
    if choosing:
        feedback.detail(ctx,"vl_limit")
        if pending:
            raise RuntimeError("红藤切卡后仍未核实展开，未重复点击")
    if seen or expected:
        raise RuntimeError("活动入口已发送，未核实下一页，保留现场不重复导航")
    if choosing:
        raise menu_recovery.Unreadable("红藤角色与挑战入口仍未核实，没有开局")
    if kind in ("coffee","peak"):
        raise menu_recovery.Unreadable("尚未确认工坊营业列表、同关高亮和详情，未开局")
    raise menu_recovery.Unreadable("未核实活动关卡列表，未开局或重复输入")


def _route_origin(kind,page,frame):
    """已在上层排除两个活动列表。这里只判读实际可继续的导航起点。"""
    from modules.session.navigation import field
    from modules.dungeon import gear
    if page.world() or field.menu_title(page) or field.target(page,"agenda_back") or gear.current_map(page,frame):
        return True
    key="coffee" if kind=="peak" else kind
    if key=="coffee" and affairs.counter_hint(page,frame):
        return True
    # 事务页邻卡尚未显示时只引导原地补读；操作仍须完整实测四卡、所属列和目标。
    if activity_marks.probe(frame,(key+"_card",)):
        return True
    return any(affairs.target(page,label,frame) for label in
               ("activity_hub","affairs",key+"_card",key+"_travel",key+"_walk",key+"_open"))


def prepare(ctx,kind,*,chapter=0,coffee_level=_NO_SELECTION,skip_at_hub=None):
    """只恢复玩家选定的活动入口和原角色。开局、营业中、已开牌局及各自的领取不在回调内。"""
    return menu_recovery.route(ctx,lambda:_prepare(ctx,kind,chapter=chapter,coffee_level=coffee_level,
                                                   skip_at_hub=skip_at_hub))


def _prepare(ctx,kind,*,chapter=0,coffee_level=_NO_SELECTION,skip_at_hub=None):
    """将明确要求开始或预览的一项任务导航到本游戏的列表，接手现有进度时不能调用。"""
    if kind not in ("coffee","vine","peak"):
        raise ValueError("只支持咖啡工坊和红藤秘弈")
    ctx.phase=kind+"_navigation"
    # 只在普通红藤读入口和核对大厅时等待原窗口。主动寻路、地图传送和按 F 不自动重放。
    from modules.vine.strategy import vine_focus
    with (vine_focus.lobby_window(ctx) if kind=="vine" else nullcontext()) as gate:
        # 初始读图被切窗中断不计为漏帧，恢复后不复用中断前的候选。
        misses=0
        while misses<=retrying.MAX_RETRIES:
            try:
                ctx.check()
                if misses and not retrying.wait_retry(ctx,misses,deadline=ctx.end,report=False):
                    raise menu_recovery.Unreadable("活动起点超过观察时限，未操作")
                first=_listing(ctx,kind,observe_only=bool(misses))
                if not first:
                    incidents.signal(ctx,"read",attempt=misses+1)
                    misses+=1
                    continue
                page,frame=first
                if kind=="vine" and vine_ui.difficulty_pending(page):
                    # 残缺说明不能判作已到达的列表，也不能转去城市重新挑战。
                    partial=True
                    break
                if _entry_blocked(kind,page,frame):
                    clicks.failed(ctx,"blocked",frame=frame)
                    raise RuntimeError("活动起点有其他提示，未操作")
                # 切活动时起点可能仍在另一项。补读大厅不发按键，退出仍需核实完整角色或锁定条件。
                if page.has(*vine_ui.NAMES) or _lobby_title(page):
                    page=vine_ui.lobby_page(page,frame)
                    first=page,frame
                vine_page=(_room_title(page) or _lobby_title(page) or page.has("红藤秘弈-难度","红藤秘奔-难度"))
                coffee_title=_coffee_titles(page)
                coffee_page=(coffee_title or page.has("特殊小游戏")
                             or page.heading("特殊小游戏",region=(532,147,735,209)))
                partial=not vine_page and page.only(vine_ui.NAMES,(74,25,226,94))
                # 整页面漏掉页签时，局部已核实的营业列表直接交 _lobby 本帧复查。
                # 只有工坊名和开始字样则继续在原页等候，不能据此开局或切页。
                if (kind in ("coffee","peak") and not coffee_title
                        and page.has("咖啡工坊","开始制作") and coffee.menu_label(frame)):
                    partial=True
                    break
                if (not coffee_page and
                        page.only(("咖啡工坊",),(75,26,252,103)) and
                        activity_marks.plain_label(page,("开始制作","开始营业"),(1530,897,1770,982),frame=frame)):
                    partial=True
                    if kind in ("coffee","peak"):
                        clicks.failed(ctx,"read",frame=frame)
                        break
                if page.labels and not partial and (vine_page or coffee_page or _route_origin(kind,page,frame)):
                    break
                clicks.failed(ctx,"wrong_view",frame=frame,attempt=misses+1)
                misses+=1
            except vision.TimedOverlay as error:
                clicks.failed(ctx,"read",error=error,attempt=misses+1)
                misses+=1
            except desktop.FocusChange:
                if gate is None:
                    raise
                vine_focus.resume_lobby(ctx,gate)
        else:
            incidents.signal(ctx,"route")
            raise menu_recovery.Unreadable("连续六帧未识别出城市、列表或活动入口，未操作")
        # 个别入口漏掉交易文字时，漫游与活动名共同出现仅允许留在原地识别，不直接从地图重走。
        if partial or (vine_page if kind=="vine" else coffee_page):
            return _lobby(ctx,kind,first=first,chapter=chapter,gate=gate,partial=partial,coffee_level=coffee_level)
    if not _arrive(ctx,"coffee" if kind=="peak" else kind,first,skip_at_hub=skip_at_hub):
        return None,None
    try:
        with (vine_focus.lobby_window(ctx) if kind=="vine" else nullcontext()) as gate:
            return _lobby(ctx,kind,chapter=chapter,gate=gate,coffee_level=coffee_level)
    except menu_recovery.Unreadable as error:
        # 已发送 F 之后只等列表，一次交互不能退成未到店并再次导航。
        clicks.failed(ctx,"read",error=error,expected="关卡列表",pending=True)
        raise RuntimeError("活动交互已发送，列表未读清，未再传送或按交互键") from error


def _choose(ctx,kind,view,frame,wanted,*,repeated=False,deadline=None):
    """选择已开放的预览行。点击穿透改变高亮时，重读原角色列表，已有目标高亮则只核对结果。"""
    from modules.control import screen_guard
    if kind not in ("coffee","vine") or view.selected is None or (
            kind=="vine" and (view.room is None or view.room.progress)):
        raise RuntimeError("不是原空闲列表，未切换")
    ctx.phase=kind+"_select"
    sent=ctx.delivered
    issued=False
    # 原列表只固定任务、已开放行和角色。平移后丢弃其按钮、报价与高亮，从新图独立重建。
    original_game,original_epoch,_,task=_scope(ctx)
    sampling=original_game,original_epoch
    baseline=frame is ctx._frame and ctx.frame_epoch==original_epoch and not ctx.focus_pending.is_set()
    def observed(image,delivered):
        """必须先有新帧，才可按公共证明延续同一任务。真实失焦或换窗不能沿用这次选择。"""
        nonlocal sampling
        ctx.check()
        if ctx.task_id!=task or ctx.delivered!=delivered:
            clicks.failed(ctx,"blocked",frame=image)
            raise RuntimeError("预览选择期间任务或投递已变化，停止切换")
        if (image is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set()):
            return None
        if not ctx.same_window_after_shift(original_game,original_epoch):
            clicks.failed(ctx,"blocked",frame=image)
            raise RuntimeError("没有核实同一原窗的连续性，停止预览")
        shifted=sampling[0] is not ctx.game or sampling[1]!=ctx.focus_epoch
        sampling=ctx.game,ctx.focus_epoch
        return shifted

    def same_list(item):
        return item.levels==view.levels and (not view.room or bool(item.room and not item.room.progress
                and (item.room.chapter,item.room.available,item.room.cleared,item.room.total)==
                    (view.room.chapter,view.room.available,view.room.cleared,view.room.total)))
    for attempt in range(1 if repeated else retrying.MAX_RETRIES+1):
        ctx.check()
        if (deadline is not None and time.monotonic()>=deadline or
                attempt and not retrying.wait_retry(ctx,attempt,deadline=deadline or ctx.end,report=False)):
            clicks.failed(ctx,"timeout")
            raise RuntimeError("预览选择超过原观察时限，未重新选择")
        try:
            data=_listing(ctx,kind,view,observe_only=True)
            if not data:
                incidents.signal(ctx,"read")
                continue
            page,fresh=data
            checked=_view(kind,page,fresh)
        except vision.TimedOverlay as error:
            clicks.failed(ctx,"read",error=error)
            continue
        shifted=observed(fresh,sent)
        if shifted is None:
            baseline=False
            continue
        if shifted:
            baseline=False
        if not checked or checked.tag!=view.tag or checked.selected is None:
            incidents.signal(ctx,"read",frame=fresh)
            continue
        if not same_list(checked):
            clicks.failed(ctx,"wrong_view",frame=fresh)
            raise RuntimeError("预览的角色、进度或开放行数变化，未切换")
        if not baseline:
            if repeated:
                clicks.failed(ctx,"motion",frame=fresh)
                return None
            view,frame=checked,fresh
            baseline=True
            ctx.log("原窗口位置已变，已按新画面重建列表，继续核实原目标")
            continue
        if checked.selected==wanted:
            ctx.log("目标关卡已经选中，直接核对结果")
            break
        if repeated and (not checked.same(view) or page.dialog() or page.blocking_notice()
                         or page.has("登录","扫码","验证","购买","领取","充值","确认消耗")):
            clicks.failed(ctx,"wrong_view",frame=fresh)
            raise RuntimeError("补点前预览状态变化，停止选择")
        if checked.selected!=view.selected:
            # 用户点了其他已开放行。仅在相同角色或营业列表内用新高亮重建比较帧。
            incidents.signal(ctx,"unstable",frame=fresh)
            view,frame=checked,fresh
            continue
        if kind=="coffee" and view.quote and checked.quote!=view.quote:
            if not checked.quote:
                _quote_gap(ctx,fresh,peak=False,attempt=attempt)
                if ctx.task_id!="coffee_preview" or repeated:
                    continue
            else:
                clicks.failed(ctx,"wrong_view",frame=fresh)
                raise RuntimeError("营业报价变化，未继续选择")
        # 按本次整列识别的行距、开放状态及唯一高亮重新求落点。左侧行号与右侧开始分离。
        point=None
        if kind=="coffee":
            # _view 已在 fresh 核实唯一高亮及同名详情。临按仍按新帧核行及点位。
            if 0<=wanted<len(checked.levels):
                point=coffee.row_point(fresh,wanted)
        elif checked.room and 1<=wanted<=checked.room.available:
            point=checked.room.row_point(wanted)
        if not point:
            clicks.failed(ctx,"motion",frame=fresh)
            continue
        ctx.check()
        if deadline is not None and time.monotonic()>=deadline:
            clicks.failed(ctx,"timeout",frame=fresh)
            raise RuntimeError("预览选择超过原观察时限，未重新选择")
        if observed(fresh,sent) is not False:
            # 重建前先丢失效落点。每次补点许可只在取得它的同一代次有效。
            baseline=False
            clicks.failed(ctx,"motion",frame=fresh)
            continue
        x,y=point
        if kind=="coffee":
            ctx._coffee_row=(view.levels,checked.selected,wanted)
        else:
            difficulty=vine_ui.DIFFICULTIES[wanted-1]
            ctx._vine_room_target=(view.room.chapter,vision.Label("难度"+difficulty,x,y),difficulty)
        ctx._selection_preview=True
        prior=vars(ctx).get("_last_click")
        try:
            ctx.click(x,y)
            issued=True
            if ctx.delivered!=sent+1:
                clicks.failed(ctx,"blocked")
                raise RuntimeError("目标行点击回执不唯一，停止切换")
            break
        except (screen_guard.NavChanged,retrying.FrameChanged) as error:
            clicks.failed(ctx,"motion",error=error)
            if ctx.delivered==sent+1:
                issued=True
                break
            action=vars(ctx).get("_last_click")
            if (repeated and ctx.delivered==sent and action is not prior and action
                    and action.retries==1 and action.before==sent and action.point==(x,y)
                    and not (action.attempted or action.uncertain or action.sent_at)):
                # 已用掉一次资格，临按尚未交系统。外层只看原高亮结果，不再取得补点。
                ctx.check()
                return None
            if (ctx.delivered!=sent or repeated or action is prior or not clicks.unsent(ctx,action)
                    or action.point!=(x,y)):
                raise
            frame=fresh
        finally:
            ctx._selection_preview=False
            ctx._coffee_row=ctx._vine_room_target=None
    else:
        incidents.signal(ctx,"unstable")
        if repeated:
            # 临补前还没登记新输入，交还原观察者，沿用它的截止和补读次数。
            return None
        raise RuntimeError("预览关卡未稳定，未继续选择或开局")
    # 选择以后只读取列表，不允许在过场时点击任何说明或绕回主菜单。
    previous=None
    original_until=time.monotonic()+1.6
    source_only=issued
    # 预览只延长选择后的核实期限，补点仍受本次原意图与公共点击时限约束。
    window=affairs.static_limit()
    deadline=min(ctx.end,time.monotonic()+window) if deadline is None else min(ctx.end,deadline)
    misses=0
    # 原观察期包含补点和后续取证。正常切换与相邻帧核实仍保持短间隔。
    for _ in range(int(window/.035)+2):
        ctx.check()
        if time.monotonic()>deadline:
            break
        if ctx.task_id!=task or ctx.delivered!=sent+int(issued):
            clicks.failed(ctx,"blocked")
            raise RuntimeError("关卡选择回读的任务或投递已变化")
        if sampling[0] is not ctx.game or sampling[1]!=ctx.focus_epoch:
            previous=None
            source_only=False
        try:
            data=_listing(ctx,kind,previous,observe_only=True)
            current=_view(kind,*data) if data else None
        except vision.TimedOverlay as error:
            clicks.failed(ctx,"read",error=error)
            data=current=None
            obscured=True
        else:
            obscured=False
        if data:
            shifted=observed(data[1],sent+int(issued))
            if shifted is not False:
                previous=None
                source_only=False
                if shifted is None:
                    continue
                ctx.log("原窗已平移，只按新画面核实关卡选中结果，不补发")
        now=time.monotonic()
        if now>=deadline:
            break
        if source_only and (not current or not view.same(current)):
            source_only=False
        # 只读预览无需开局报价。必须已读到当前目标高亮和同名详情。
        no_price=kind=="coffee" and current and current.tag==view.tag and not current.quote
        preview_row=bool(no_price and ctx.task_id=="coffee_preview" and current.selected==wanted
                         and current.level_name and same_list(current))
        if preview_row and (not previous or previous.quote or previous.selected!=wanted):
            _quote_gap(ctx,data[1],peak=False,attempt=misses)
        missing_price=no_price and not preview_row
        if (kind=="coffee" and ctx.task_id=="coffee_preview" and previous and current
                and current.selected==wanted and current.level_name and same_list(current)
                and previous.selected==wanted and (not previous.quote or not current.quote)):
            # 仅预览目标行且缺一份报价时保留无价结果。来源页和补点仍按原有完整状态比较。
            previous=replace(previous,quote=None)
            current=replace(current,quote=None)
        if (obscured or missing_price or (misses or now>=original_until) and
                (not current or current.tag!=view.tag or current.selected!=wanted and not source_only
                 or previous and not current.same(previous))):
            if missing_price:
                _quote_gap(ctx,data[1],peak=False,attempt=misses)
            elif not obscured:
                clicks.failed(ctx,"read" if not current else "unstable",
                              frame=data[1] if data else None)
            # 换关的新高亮及同名详情首先出现时，保留它作为下一对的首帧。
            # 过场、冲突或原列表变化均不能给补点提供资格。
            previous=(current if not obscured and not missing_price and current
                      and current.tag==view.tag and current.selected==wanted and same_list(current) else None)
            misses+=1
            if not affairs.wait_read(ctx,misses,deadline=deadline,report=False):
                break
            continue
        if current and current.tag==view.tag and current.selected==wanted and current.same(previous):
            if not same_list(current):
                clicks.failed(ctx,"wrong_view",frame=data[1])
                raise RuntimeError("关卡开放状态变化，未开局")
            if observed(data[1],sent+int(issued)) is not False:
                previous=None
                source_only=False
                continue
            if time.monotonic()>=deadline:
                break
            if issued or repeated:
                clicks.confirm(ctx,frame=data[1])
            return current
        if (issued and source_only and current and current.same(previous) and current.same(view)
                and time.monotonic()>=original_until and current.selected!=wanted):
            # 仅预览高亮行。入口状态、角色、开放行、余量、旧高亮和行按钮均未改变才进入公共判断。
            page,image=data
            ctx.check()
            if observed(image,sent+1) is not False:
                previous=None
                source_only=False
                continue
            if (not repeated and view.selected!=wanted and image is ctx._frame and ctx.frame_epoch==ctx.focus_epoch
                    and not page.dialog() and not page.blocking_notice()
                    and not page.has("购买","确定消耗","领取") and not vars(ctx).get("_payment")
                    and (kind=="coffee" and 0<=wanted<len(current.levels)
                         or kind=="vine" and current.room and not current.room.progress
                         and 1<=wanted<=current.room.available)):
                if clicks.retry_once(ctx,image,kind="select",same_page=True,same_target=True,unchanged=True):
                    # 只允许再走一轮完整识别与原列表看护。复点后继续按两张结果帧核对。
                    try:
                        result=_choose(ctx,kind,current,image,wanted,repeated=True,deadline=deadline)
                        if result is not None:
                            return result
                    finally:
                        clicks.cancel_retry(ctx)
            else:
                clicks.failed(ctx,"same_page",frame=image,same_page=True,can_repeat=False)
            source_only=False
            previous=None
            continue
        previous=current
        ctx.wait(.035)
    clicks.failed(ctx,"timeout",expected="关卡列表")
    raise RuntimeError("未能核实所选关卡，停止预览")


def preview(ctx,kind,*,level=None,room=None,chapter=0):
    """只导航和选关。level 从 1 开始，room 是 I 至 VIII；预览不继承领取或开局选项。"""
    if kind=="vine":
        if level is not None or room is not None and room not in vine_ui.ROOM_CHOICES:
            raise ValueError("包厢预览只能指定最高已解锁、I 至 VIII 或沿用当前")
    elif kind=="coffee" and room is None:
        coffee._check_plan("daily",level,False)
        # 预览只报告现有结算，不从其他执行器接管旧局，不点「跳过并退出」或「重新挑战」。
        from modules.coffee import coffee_targets
        if report:=coffee_targets.preview_report(ctx):
            ctx._menu_preserved="预览遇到已有营业报告，未领取或退出"
            return report
    elif kind=="peak" and room is None and level is None:
        view,_=prepare(ctx,"peak")
        price=(f"标价 {view.quote[0]} 点行程 · 当前 {view.quote[1]}/300" if view.quote else "行程标价未读清")
        return view.tag+" · "+price+" · 未开始制作"
    else:
        raise ValueError("预览活动或档位不匹配")
    from modules.vine import vine_series
    try:
        view,frame=prepare(ctx,kind,chapter=chapter)
    except vine_series.LockedRole as locked:
        return str(locked)
    if kind=="vine":
        selected=view.room
        if selected.progress:
            ctx._menu_preserved="竞秘选关遇到进行中的原局"
            return room_text(selected)+" · 已保留原局，未点击继续或结算"
        wanted=vine_ui.wanted_room(room,selected)
        if wanted is None:
            return room_text(selected)+" · 本角色已通关，未重玩"
        if wanted>selected.available:
            raise RuntimeError(f"包厢 {room} 未解锁。"+room_text(selected)+"，未开局")
        if wanted!=selected.selected:
            selected=_choose(ctx,kind,view,frame,wanted).room
        limit=vine_ui.regular_rounds(ctx._frame)
        info=f" · 常规回合 {limit}" if limit else " · 常规回合待牌桌确认"
        return vine_ui.CHAPTERS[vars(ctx).get("vine_chapter_id",0)]+" · "+room_text(selected)+info+" · 未开局"
    if view.tag!="营业列表":
        raise RuntimeError("请切到日常营业页，未开始制作")
    target=coffee.level_index(view.levels,"daily",level)
    if target is None:
        return f"日常营业 · 已识别 {len(view.levels)} 关，均有星，未重玩"
    if target!=view.selected:
        view=_choose(ctx,kind,view,frame,target)
    price=(f"标价 {view.quote[0]} 点行程 · 当前 {view.quote[1]}/300" if view.quote else "行程标价未读清")
    return f"日常营业 · 已选第 {target+1} 关 · {view.levels[target]} 星 · 已开放 {len(view.levels)}/7 · {price} · 未开始制作"
