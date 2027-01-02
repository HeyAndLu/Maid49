"""仅在原地重读已失败时分层返回主菜单。恢复同一个入口，不重放已送达的业务动作。"""
from modules.recovery import clicks, incidents, retrying
import time

from modules.control.vision import position,vision


# 每次任务最多两轮主菜单纠错。每次最多经过活动详情、列表、动向、城市等六层，防止来回切页。
LIMIT=2
MAX_BACK=6
# 仅开局明确续玩时返回。保留原页不等于已经观察到主菜单，调用方另核同号登记。
KEPT_HOTEL=object()
# 寻奖已确认原场交互未生效且补按用尽。保留所有离场复核，只不再交还同一个 F。
_SEEK_EXIT=object()
# 不要求靠近的单场可以交回白标，由原场判据验证相邻两帧，不授权 F。
STILL_REWARD=object()
# 只取国服 1080p 已有导航的页名、交互、菜单、提示、地图与战斗目标区。账号和聊天不参与。
_ZONES=((44,13,340,206),(42,209,410,327),(1360,15,1814,132),(472,430,649,520),
        (365,546,870,648),(627,337,1355,716),(1350,728,1854,1043),(711,897,1269,1031))
_HUD=tuple(vision.text_area(b) for b in ((1768,49,1907,162),(1707,874,1907,1065)))
# 当前步骤尚有未决效果时不自动退层。此前已结清的操作由本轮账本及执行记录共同证明，不清除领取历史。
_PENDING=("_tier_choice","_combat","_brewing","_coffee_choice",
          "_stage_reward","_account_move","_map_pending","_hand_step","_vine_turn_target",
          "_vine_store","_vine_submit",
          "_pass_claim","_pass_turn","_pass_receipt","_pass_notice","_daily_row","_coffee_recovery","_return_intent","_coffee_ending")


class TravelUnavailable(RuntimeError):
    """同名地图仅可追踪且已经安全退回。调用者可跳过这一行，不能据此换本消费。"""


class Unreadable(RuntimeError):
    """导航层已完成原地多次观察，仍无法确认目标。只有显式包住的无消费导航段可接此异常。"""


_RESULT_ACTIONS=frozenset(("coffee_end","coffee_report","coffee_failure","coffee_shop_exit",
                           "vine_result","vine_finish","vine_report","vine_skip","vine_exit","vine_leave_offer",
                           "case_exit","book_exit"))


def returning(ctx):
    """只认本轮明确交给 try_exit、还没有按下且没有换帧的动作，不能把普通领取当成退出。"""
    mark=vars(ctx).get("_return_intent")
    return bool(mark and ctx.phase in _RESULT_ACTIONS and mark[0] is ctx._frame and mark[1]==ctx.phase
                and mark[2]==ctx.frame_epoch==ctx.focus_epoch and mark[3]==ctx.delivered)


def try_exit(ctx,point):
    """只发送一次已验明的退出或展示页按钮。仅临按落空返回假，由原场景重新辨页，绝不在这里重放坐标。"""
    from modules.control import screen_guard
    image,game,epoch,phase,before=ctx._frame,ctx.game,ctx.focus_epoch,ctx.phase,ctx.delivered
    ctx.check()
    if (phase not in _RESULT_ACTIONS or ctx.phase!=phase or ctx.delivered!=before
            or ctx._committing or vars(ctx).get("_return_intent") or clicks.delivery_unknown(ctx)
            or clicks.pending_store(ctx) or not ctx.same_read_scope(game,epoch)):
        incidents.signal(ctx,"blocked",frame=image,action="退出")
        raise RuntimeError("当前步骤不允许按结算返回按钮")
    if image is None or image is not ctx._frame or ctx.frame_epoch!=epoch or ctx.focus_epoch!=epoch:
        # 检查中原窗平移，旧点不能与新帧重新拼成返回动作。原业务自行复查当前结果和实际按钮。
        incidents.signal(ctx,"motion",frame=image,action="退出",sent_count=0)
        return False
    previous=vars(ctx).get("_last_click")
    ctx._return_intent=(image,phase,epoch,before)
    try:
        ctx.click(*point)
    except (screen_guard.FrameUnclear,screen_guard.NavChanged,vision.TimedOverlay,retrying.FrameChanged) as exc:
        action=vars(ctx).get("_last_click")
        # 系统调用已开始但尚未返回时，计数可能没有增加。不能仅凭计数相等判断为未发。
        unknown=(action is not None and action is not previous
                 and (action.attempted or action.sent_at or action.uncertain))
        clicks.failed(ctx,"blocked" if unknown or ctx.delivered!=before else "motion",error=exc,action="退出")
        ctx.check()
        if (unknown or ctx.delivered!=before or ctx._committing or ctx._watch is None or ctx._watch.held is None
                or ctx._watch.held.active or ctx._watch.release_error is not None or ctx.focus_pending.is_set()
                or ctx.phase!=phase or not ctx.same_read_scope(game,epoch)):
            raise
        return False
    finally:
        ctx._return_intent=None
    if ctx.delivered!=before+1:
        clicks.failed(ctx,"blocked",action="退出")
        raise RuntimeError("未核实返回按钮的发送结果，未重复操作")
    return True


def _ready(ctx,*,stranded=False):
    """核实仍属于本次控制器、未持键、无在途操作；只提供观察和返回资格，绝不授权领取或开局。"""
    state=vars(ctx)
    watch=state.get("_watch")
    record=state.get("run_record")
    journal=state.get("journal")
    return bool(ctx.writable and not ctx.stop.is_set() and watch is not None and watch.held is not None
                and watch.ctx is ctx and watch.armed.is_set() and clicks.navigation_clear(ctx)
                and watch.release_error is None and not watch.held.channel_failed
                and not watch.held.active and not ctx._committing and not ctx.focus_pending.is_set()
                and not state.get("_account_pages") and not state.get("_reconnecting")
                and not state.get("_menu_denied") and not state.get("_menu_preserved")
                and not state.get("case_started")
                and not state.get("vine_focus") and not state.get("vine_focus_requested")
                and record is not None and not getattr(state.get("_last_click"),"requested",False)
                and not (journal is not None and (journal.active or journal.pending or journal.broken or journal.pending_send
                    or journal.deferred() or journal.interposed or journal.relocation))
                and all(state.get(k) is None or (stranded and k=="_return_intent" and returning(ctx))
                        for k in _PENDING))


def _scope(ctx):
    """冻结窗口、任务、进度与本轮账号。允许导航产生新帧，禁止入场、换号或扣费后再用原入口。"""
    state=vars(ctx)
    session=state.get("energy_session")
    ledger=state.get("ledger")
    return (ctx.game.hwnd,ctx.game.pid,ctx.game.size,id(state.get("_watch")),ctx.task_id,id(ctx.run_record),id(ledger),id(session),
            getattr(ledger,"owner",None),getattr(session,"key",None),getattr(session,"completed",None),
            state.get("_menu_owner"),state.get("_menu_window"),
            state.get("last_dungeon"),state.get("party_stage"),state.get("_sent"),ctx.claim_attempted,
            state.get("stabilizers_used",0),state.get("_replay_stage"))


def stranded_exit(frame,outcome):
    """重接只认两类无领取按钮的终页。失败要零道具，已领奖要经营评分、获得道具和左右双钮。"""
    from modules.coffee import coffee_targets,coffee_series
    if frame is None or not vision.clear_frame(frame):
        return None
    if outcome=="旧局营业已领":
        return coffee_series.collected(frame,peak=False)
    # failure_button 已在同一帧核实零道具、失败标题和唯一退出。不要再调用一次 stranded_failure。
    if outcome=="旧局营业失败":
        return coffee_targets.failure_button(frame)
    return None


def allow_stranded(ctx,frame):
    """兼容原看护的布尔判据。需要落点时可直接用同一次复核返回的控件。"""
    return stranded_control(ctx,frame) is not None


def stranded_control(ctx,frame):
    """开局重接时只允许本次原窗口、已核实终页的左侧退出。绝不签发开局或领奖许可。"""
    state=vars(ctx)
    marker=state.get("_stranded_failure")
    if (not marker or ctx.phase!="coffee_failure" or not state.get("_opening_menu")
            or ctx.claim_attempted or not _ready(ctx,stranded=True) or state.get("_sent") or frame is None
            or state.get("_coffee_opened") or state.get("_coffee_delivered") or state.get("_failed_coffee_ticket")
            or marker[0] is not ctx._frame or marker[1]!=ctx.focus_epoch or ctx.frame_epoch!=ctx.focus_epoch
            or marker[2]!=ctx.delivered or marker[3]!=_scope(ctx) or ctx.focus_pending.is_set()):
        return None
    # 不重建老执行器的票，始终复核最初那一种终页。
    return stranded_exit(frame,marker[4]) if len(marker)==5 else None


def _leave_stranded(ctx,origin,outcome):
    """由相同终页、连续原窗和临按帧共同确认一次无费用退出。"""
    sent=ctx.delivered
    original,first_epoch=ctx.game,ctx.focus_epoch
    if not _ready(ctx) or ctx.claim_attempted or _scope(ctx)!=origin:
        raise RuntimeError("原局存在未结操作，未退出")
    ctx.log("上局已领取，复核双按钮和左侧退出，不点重新挑战" if outcome=="旧局营业已领"
            else "已看到上局营业失败，复核零道具及左侧退出，不点重新挑战")
    initial=ctx._frame
    frame=None
    until=retrying.static_window(ctx)
    for attempt in retrying.observations(ctx,retrying.MAX_RETRIES+1,until):
        if 0<attempt<=retrying.MAX_RETRIES and not retrying.wait_retry(ctx,attempt,deadline=until,frame=frame):
            break
        ctx.check()
        if (not _ready(ctx) or ctx.claim_attempted or _scope(ctx)!=origin or ctx.delivered!=sent
                or not ctx.same_read_scope(original,first_epoch)):
            raise RuntimeError("原局窗口、账号或输入已变，未退出")
        # 只有看护证实的原窗平移能接续。两张图必须来自同一位置代次，移动或缺字就重取整组。
        epoch=ctx.focus_epoch
        seed=initial if not attempt and epoch==first_epoch and initial is ctx._frame else None
        count=0
        for frame in retrying.samples(ctx,attempts=2,pause=.10,notify_after=2,observe_only=True,
                                      initial=seed,deadline=until):
            if (not ctx.same_read_scope(original,first_epoch) or ctx.delivered!=sent
                    or not _ready(ctx) or ctx.claim_attempted or _scope(ctx)!=origin):
                raise RuntimeError("退出前原局状态改变，未继续")
            if (frame is None or frame is not ctx._frame or ctx.frame_epoch!=epoch or ctx.focus_epoch!=epoch
                    or not (button:=stranded_exit(frame,outcome))):
                break
            ctx.check()
            if epoch!=ctx.focus_epoch or frame is not ctx._frame or ctx.focus_pending.is_set():
                break
            count+=1
        if time.monotonic()>=until:
            break
        if count<2:
            incidents.signal(ctx,"wrong_view",frame=frame,expected="结算",matches=count,expected_marks=2)
            continue
        ctx.phase="coffee_failure"
        ctx._stranded_failure=(frame,epoch,sent,origin,outcome)
        try:
            # 复用第二张终页的实测按钮。准备和临按仍由看护分别核实原终页与新图。
            if try_exit(ctx,(button.x,button.y)):
                break
        except Exception as error:
            if not ctx.stop.is_set():
                incidents.signal(ctx,"exception",error=error,action="退出")
            raise
        finally:
            ctx._stranded_failure=None
            ctx.phase="menu_return"
        if ctx.delivered!=sent:
            raise RuntimeError("退出已发出或不明，未重复操作")
    else:
        raise RuntimeError("连续复核仍未确认同一营业终页，未点退出")
    if ctx.delivered!=sent+1:
        raise RuntimeError("旧局退出未确认，未重复操作")
    ctx.log("旧局左侧退出已发出，等待原窗口的营业列表")
    # 主菜单分支不接受不明页。只在确认列表后才允许继续原有层级返回。
    for fresh in retrying.samples(ctx,observe_only=True,notify_after=2,static=True):
        if (not ctx.same_read_scope(original,first_epoch) or ctx.delivered!=sent+1
                or _scope(ctx)!=origin or not _ready(ctx) or ctx.claim_attempted):
            break
        if (fresh is not None and fresh is ctx._frame and ctx.frame_epoch==ctx.focus_epoch
                and _observe(fresh,None,False,opening=True,ctx=ctx)=="咖啡列表"):
            ctx.check()
            # 只用发送之后、当前代次的原窗新图结清。迟到的旧图不能批准下一层 Esc。
            if (fresh is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch or not _ready(ctx)
                    or not ctx.same_window_after_shift(original,first_epoch) or _scope(ctx)!=origin
                    or not clicks.confirm(ctx,frame=fresh)):
                clicks.failed(ctx,"wrong_view",frame=fresh,expected="营业列表",action="退出")
                continue
            ctx.log("已核实营业列表，本次退出没有领取或重开")
            return
    raise RuntimeError("旧局退出已发出，尚未确认营业列表，未继续")


def _shop_prompt(frame):
    """只用于离店询问的指针避让。真实退出必须另由 shop_exit 核实四个实测控件。"""
    from modules.recovery import ocr_review
    areas=((884,393,1034,443),(767,504,1158,557),(751,617,825,664))
    expected=("结束经营","是否退出咖啡工坊？","返回")
    view=vision.sections(frame,(position.expand((568,298,1350,780)),)).check_update()
    if view.has("确认","取消","放弃","领取","日常营业关卡","消耗","支付","购买","验证","重置","重新"):
        return False
    # 各自沿原框找完整文字。不能让原框里仍可读的背景字跳过同名消歧。
    if not any(t.bounds and position.inside(t.x,t.y,area) and ocr_review._close(t.text.replace("?","？"),name)
               for t in view.labels for name,area in zip(expected[:2],areas[:2])):
        return False
    # 仅在确有离店线索时做该面板的安全核验，避免把无关页面的营业说明当成支付提示。
    view.safe()
    matched=[]
    for name,area in zip(expected,areas):
        names=(name,name.replace("？","?"))
        def candidates(labels):
            found=[]
            for item in labels:
                if item.bounds and position.inside(item.x,item.y,area):
                    hit=ocr_review.measured(frame,item,names,minimum=vision.PAGE_SCORE)
                    if hit.text in names:
                        found.append(hit)
            return found
        hits=candidates(view.labels)
        if not hits:
            hits=candidates(vision.measured_labels(frame,area))
        if len(hits)!=1 or not vision.PAGE_SCORE<hits[0].confidence<=1:
            return False
        matched.append(hits[0])
    return matched[0].y<matched[1].y<matched[2].y


def _plain_marker(frame,page,name,area):
    """只供判页和指针避让的精确原文。低分同名也参与消歧，不能交给点击或支付。"""
    def candidates(labels):
        return [w for w in labels if w.bounds and w.text==name and position.inside(w.x,w.y,area)]
    hits=candidates(page.labels)
    if not hits:
        hits=candidates(vision.measured_labels(frame,area))
    if len(hits)==1:
        from modules.recovery import ocr_review
        word=ocr_review.measured(frame,hits[0],(name,),minimum=vision.PAGE_SCORE)
        if vision.PAGE_SCORE<word.confidence<=1:
            return word
    return None


def _clear_room_pointer(ctx,frame):
    """已在空闲红藤列表但行号被鼠标遮住时，只避让一次，按键仍须在新帧核实全部行。"""
    from modules.vine.strategy import vine_ui
    key=(ctx.game,ctx.focus_epoch,ctx.delivered)
    if (ctx.phase!="menu_return" or not _ready(ctx) or not vars(ctx).get("_opening_menu")
            or vars(ctx).get("_room_parked")==key):
        return False
    def confirmed(image):
        if (image is None or image is not ctx._frame or key!=(ctx.game,ctx.focus_epoch,ctx.delivered)
                or ctx.frame_epoch!=ctx.focus_epoch or not _ready(ctx)):
            return False
        p=vision.recognized(image).check_update()
        return bool(vine_ui.room_title(p) and not p.safe().blocking_notice()
                    and not p.has("进行中","继续游戏","当前进度","领取","放弃","确认","取消","消耗","是否","退出")
                    and p.only(("常规回合数",),(1445,165,1610,224))
                    and _plain_marker(image,p,"开始竞秘",(1530,946,1810,1022))
                    and p.only(("竞秘奖励",),(1447,743,1595,834)))
    if not confirmed(frame):
        return False
    incidents.signal(ctx,"read",frame=frame,expected="关卡列表")
    ctx.wait(.08)
    fresh=retrying.observe(ctx)
    if not confirmed(fresh):
        return False
    ctx._room_pointer_proof=(fresh,*key)
    try:
        if not ctx.park_shop_prompt(ctx._room_pointer_proof):
            return False
        ctx._room_parked=key
        ctx.log("红藤选关 · 已移开左侧列表上的指针，重新识别高亮、勾选和锁定")
        ctx.wait(.18)
        return True
    finally:
        ctx._room_pointer_proof=None


def clear_shop_pointer(ctx,frame):
    """实机中游戏指针曾独立回到退出文字。只移动一次，之后仍要重新读齐四项并走完整点击保护。"""
    ctx.check()
    key=(ctx.game,ctx.focus_epoch,ctx.delivered)
    if (frame is None or frame is not ctx._frame or ctx.phase not in ("menu_return","coffee_back","coffee_shop_exit")
            or ctx.frame_epoch!=ctx.focus_epoch or not _ready(ctx) or vars(ctx).get("_shop_parked")==key
            or not _shop_prompt(frame)):
        return False
    incidents.signal(ctx,"wrong_view",frame=frame,action="退出",expected="工坊离店确认")
    ctx.wait(.09)
    fresh=retrying.observe(ctx)
    if (fresh is None or fresh is not ctx._frame or not _ready(ctx) or key!=(ctx.game,ctx.focus_epoch,ctx.delivered)
            or ctx.frame_epoch!=ctx.focus_epoch or not _shop_prompt(fresh)):
        return False
    ctx._shop_pointer_proof=(fresh,*key)
    try:
        if not ctx.park_shop_prompt(ctx._shop_pointer_proof):
            return False
        ctx._shop_parked=key
        ctx.log("离店提示已核实，已移开可能遮字的指针，重新识别退出按钮")
        ctx.wait(.16)
        return True
    finally:
        ctx._shop_pointer_proof=None


def _daily_list(frame):
    """退层只需工坊标题、两种页签、选中状态和无上层提示。星数、关卡行与开局报价不决定 Esc。"""
    from modules.coffee import coffee_menu
    if not vision.clear_frame(frame) or not coffee_menu._tab(frame,False):
        return False
    if not coffee_menu._tabs_readable(frame,coffee_menu._menu_words(frame)[:3]):
        return False
    zones=vision.sections(frame,(vision.text_area((72,25,520,167)),
        position.expand((550,305,1383,755)),position.expand((682,860,1315,1030)),position.expand((1490,860,1850,988)))).safe()
    return bool(not zones.blocking_notice() and not zones.has(
        "取消","是否","确认","放弃","暂停","重新挑战","领取","离开","退出","使用","已获得","断开","规则说明","点击空白"))


def _peak_list(frame,page=None):
    """只允许从实际峰值营业页签退出。先核实标题与说明栏，背景长句不代表购买提示。"""
    from modules.coffee import barista
    if frame is None or not vision.clear_frame(frame):
        return False
    page=page or vision.recognized(frame).check_update()
    # peak_page 在本帧核明暗页签、工坊标题、峰值栏、历史营收和奖励栏。开局的红锁、
    # 开始按钮与可用性另由 peak_state 判断，不能阻止从已核实且无遮的列表返回。
    if not barista.peak_page(page,frame):
        return False
    clean=barista.menu_page(page,frame).safe()
    return not exit_blocked(clean) and not clean.has(*barista._DIALOG,"确定","规则说明")


def defeat_button(frame):
    """实机失败页中央红色标题、左退出、右重试。右侧有价格，只用于分辨本页。"""
    if frame is None or not vision.clear_frame(frame):
        return None
    from modules.dungeon import locating
    from modules.session.navigation import field
    from modules.combat import duel
    # 1920×1080 客户区。普通本成功页的两侧按键与重案失败页同列，文字和动作资格相互独立。
    title,left,right=field.RESULT_BOXES
    page=vision.sections(frame,tuple(vision.text_area(b) for b in
                         ((738,156,1182,362),left,right,(420,365,1490,880)))).check_update()
    if page.has("是否","取消","确认","确定","购买","支付","购买体力","复苏","放弃奖励","领取奖励","已获得",
                "历练成功","挑战成功","暂停中","返回战斗","重新登录","点击空白","选择奖励"):
        return None
    head=locating.page_label(page,duel.FAILURES,title,frame=frame)
    leave=locating.page_label(page,("退出历练",),left,frame=frame)
    retry=locating.page_label(page,("重试","重新挑战"),right,frame=frame)
    if (not head or not leave or not retry or not leave.x<head.x<retry.x
            or leave.bounds[2]>=retry.bounds[0] or max(leave.bounds[1],retry.bounds[1])>=min(leave.bounds[3],retry.bounds[3])):
        return None
    # 战败页的提示小标题紧跟结果，下方普通建议与中屏确认框分开处理。
    # 弱字局部复核可能返回新对象。按原图唯一检测框豁免已验右钮，保留异位同名弹窗。
    hints=[t for t in page.labels if t.text=="提示" and t.bounds and t.y>head.y
           and position.inside(t.x,t.y,(812,273,1108,347))]
    rest=page.without_controls(retry,*hints) if len(hints)==1 else page.without_controls(retry)
    if rest.blocking_notice() or vision.login_reward_days(frame) is not None:
        return None
    return leave


def _defeat_available(ctx):
    """只在开局前的旧失败页，或公共重开绑定的同号原场失败页退出。"""
    state=vars(ctx)
    if state.get("_dungeon_defeat"):
        from modules.dungeon.repeat import dungeon_recovery
        return dungeon_recovery.defeat_allowed(ctx)
    if ctx.claim_attempted or state.get("_sent") or state.get("_reward_opened"):
        return False
    if ctx.task_id=="preflight":
        return bool(state.get("_opening_menu") and not state.get("_round_owner") and _ready(ctx,stranded=True))
    bound=state.get("_round_owner")
    entry=state.get("case_entry")
    return bool(ctx.task_id=="case_run" and ctx.paid and bound and bound.task==ctx.task_id
                and state.get("case_started") and entry and bound.target==(entry.name,entry.tier)==state.get("last_dungeon")
                and bound.run is ctx.run_record and bound.ledger is ctx.ledger and bound.session is ctx.energy_session
                and bound.owner==ctx.ledger.owner==ctx.energy_session.key and not ctx.run_record.pending
                and ctx.energy_session._pending_ticket is None and not ctx.ledger.pending()
                and not state.get("_case_received") and not state.get("_monthly")
                and all(state.get(k) is None for k in ("_payment","_reward_quote","_reward_success",
                                                      "_reward_delivery","_reward_result","cost_token")))


def defeat_control(ctx):
    """只能返回这一次退出请求绑定的左边实测文字，不给重试按钮签发输入。"""
    mark=vars(ctx).get("_defeat_exit")
    if (not mark or ctx.phase!="book_exit" or not returning(ctx) or mark[0] is not ctx._frame
            or mark[1]!=ctx.focus_epoch or mark[2]!=ctx.delivered or mark[3]!=_scope(ctx)
            or mark[4] is not vars(ctx).get("_round_owner") or not _defeat_available(ctx)):
        return None
    return mark[5]


def leave_defeat(ctx):
    """明确战败后只点左侧退出。等同一窗口的真实落点，不改收据、账号、进度和重开次数。"""
    from modules.session.preflight import arrival
    from modules.control import screen_guard
    phase=ctx.phase
    owner=vars(ctx).get("_round_owner")
    origin=_scope(ctx)
    before=ctx.delivered
    start=ctx.game,ctx.focus_epoch
    def current():
        ctx.check()
        if (_scope(ctx)!=origin or not _defeat_available(ctx) or owner is not vars(ctx).get("_round_owner")
                or not ctx.same_read_scope(*start) or clicks.delivery_unknown(ctx)):
            raise RuntimeError("战败退出期间原窗口、任务或领取状态变化，未继续")

    def exit_left(frame,button):
        ctx._defeat_exit=(frame,ctx.focus_epoch,ctx.delivered,origin,owner,button)
        try:
            return try_exit(ctx,(button.x,button.y))
        finally:
            ctx._defeat_exit=None
            vars(ctx).pop("_entry_review",None)

    current()
    ctx.phase="book_exit"
    try:
        for frame in retrying.samples(ctx,initial=ctx._frame,observe_only=True,static=True):
            current()
            if ctx.delivered!=before:
                raise RuntimeError("战败退出已尝试，不重复操作")
            button=defeat_button(frame)
            if not button or frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
                incidents.signal(ctx,"read",frame=frame,expected="结算",action="退出")
                continue
            if exit_left(frame,button):
                ctx.log("战斗失败 · 已点左侧退出历练，正在确认返回页")
                break
        else:
            raise Unreadable("没有读清战败页的退出入口，未点重试")
        wait=retrying.LoadingWindow(ctx,"重归白银城",seconds=30)
        sent_at=time.monotonic()
        left_page=False
        while time.monotonic()<wait.deadline:
            ctx.wait(.25)
            frame=retrying.observe(ctx)
            current()
            if frame is None or frame is not ctx._frame or ctx.focus_epoch!=ctx.frame_epoch:
                left_page=True
                continue
            if wait.reading(frame):
                left_page=True
                continue
            if not left_page and ctx.delivered==before+1 and sent_at+1.2<=ctx.last_frame:
                still=defeat_button(frame)
                if (still and screen_guard._retained(still,(button.x,button.y))
                        and clicks.retry_once(ctx,frame,kind="exit",same_page=True,same_target=True,unchanged=True)):
                    try:
                        exit_left(frame,still)
                    finally:
                        clicks.cancel_retry(ctx)
                    left_page=True
                    continue
            full=vision.recognized(frame).check_update()
            if (arrival.main_menu(frame,full) and not arrival.menu_blocker(frame,full)
                    or arrival.has_alt(frame,full) and not full.blocking_notice()
                    or full.has("待办事项") and _training_list(frame) or _opening_preview(frame)):
                current()
                if (frame is ctx._frame and ctx.frame_epoch==ctx.focus_epoch
                        and ctx.delivered in (before+1,before+2) and clicks.confirm(ctx,frame=frame)):
                    ctx.log("已从战败页退出，未点右侧重试")
                    return frame
            if not full.has("退出历练"):
                left_page=True
        clicks.failed(ctx,"timeout",frame=frame,action="退出")
        raise Unreadable("战败退出已发送，未确认原游戏的返回页")
    except Exception as error:
        if not ctx.stop.is_set():
            incidents.signal(ctx,"exception",error=error,action="退出")
        raise
    finally:
        ctx.phase=phase


def _finished_exit(frame):
    """只认有标题和两个实测按钮的历练成功页。不能在这里领取、再战或更改历史收据。"""
    from modules.dungeon.repeat import supplies
    if frame is None or not vision.clear_frame(frame):
        return None
    page=supplies.result_page(frame,expanded=True)
    if (page.blocking_notice() or page.has("确认","取消","领取奖励","放弃奖励","重新挑战","已获得",
                                         "选择奖励","使用道具","立即购买","补充","是否","点击空白")):
        return None
    leave=supplies.result_button(frame,page,"book_exit")
    # 右钮只是本页的佐证。不能用再战操作的凭据否决左侧退出，也不能把右钮交给看护。
    from modules.session.navigation import field
    again=_plain_marker(frame,page,field.RESULT_POINTS["book_again"].text,field.RESULT_BOXES[2])
    if (not leave or not leave.bounds or not again or leave.bounds[2]>again.bounds[0]
            or max(leave.bounds[1],again.bounds[1])>=min(leave.bounds[3],again.bounds[3])):
        return None
    return leave


def _leave_finished(ctx,origin):
    """只退出原窗口的已完成结算页。原执行器的待核账目保留，不能凭本次返回结清。"""
    from modules.session.preflight import arrival
    sent=ctx.delivered
    ctx.phase="book_exit"
    try:
        for frame in retrying.samples(ctx,observe_only=True,static=True):
            if not _ready(ctx) or origin!=_scope(ctx) or ctx.delivered!=sent or ctx.focus_pending.is_set():
                raise RuntimeError("结算返回期间原任务、账号或窗口发生变化")
            target=_finished_exit(frame)
            if not target or frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
                incidents.signal(ctx,"read",frame=frame)
                continue
            if try_exit(ctx,(target.x,target.y)):
                ctx.log("原历练成功页已点退出，等待城市场景，不点再来一次，不改原收据")
                break
        else:
            raise Unreadable("未核实原历练退出按钮，保留现场")
        until=retrying.static_window(ctx)
        while time.monotonic()<until:
            ctx.wait(.28)
            frame=retrying.observe(ctx)
            if frame is None or ctx.frame_epoch!=ctx.focus_epoch:
                continue
            if vision.exploration(frame) or arrival.verified_menu(frame):
                ctx.check()
                if (_ready(ctx) and origin==_scope(ctx) and ctx.delivered==sent+1 and frame is ctx._frame
                        and clicks.confirm(ctx,frame=frame)):
                    return frame
                clicks.failed(ctx,"wrong_view",frame=frame,action="退出")
        clicks.failed(ctx,"timeout",action="退出")
        raise Unreadable("已请求退出原结算，未确认回城，未重复点击")
    except Exception as error:
        if not ctx.stop.is_set():
            incidents.signal(ctx,"exception",error=error,action="退出")
        raise
    finally:
        ctx.phase="menu_return"


def _roam_layer(frame):
    """只能确认可离开的漫游顶层，任务领取、足迹与退出确认均无输入资格。"""
    from modules.daily_rewards import chores
    from modules.management.energy import energy
    from modules.session.navigation import field
    full=chores._safe(vision.recognized(frame))
    energy.check_agenda_panel(frame)
    if (not field.target(full,"daily_back",frame) or full.battle_objective() or full.conversation_prompt()
            or full.main_menu() or full.world() or vision.lesson_card(frame)
            or full.has("点击空白","是否","选择奖励","进入历练","已获得","暂停","放弃","重新挑战","挑战失败",
                        "历练成功","战斗失败","战斗结算","退出战斗","重新登录","正在加载","进入战斗",
                        "领取行程","结束经营","开始制作中","接手对局","继续对局")):
        return None
    return "城中漫游"


def exit_blocked(page):
    """完整页面上的任务或弹层仍然优先。返回键不能代替确认、退出或领取。"""
    return page.blocking_notice() or page.has("是否","确认","取消","放弃","已获得","暂停","领取奖励","进入历练",
                                              "挑战失败","点击空白","重新挑战","退出登录","继续对局","结束经营")


def _vine_idle(frame,expected=None):
    """红藤页头已有依据时，核当前完整列表及遮挡。进行中的局面不走空闲页退层。"""
    from modules.session.navigation import field
    page=vision.recognized(frame).check_update()
    if (exit_blocked(page) or page.battle_objective() or page.conversation_prompt()
            or page.has("正在加载","当前进度","继续游戏","接手对局","退出战斗","领取行程","选择奖励")):
        return None
    for action,name in (("vine_room_back","包厢列表"),("vine_lobby_back","红藤大厅")):
        if (expected is None or name==expected) and field.target(page,action,frame):
            return name
    return None


def _opening_city(frame):
    """返回当前已核层级。明确城市或菜单被遮挡时返回 None，无此场景证据返回空串。"""
    from modules.dungeon.repeat import beacon
    from modules.session.preflight import arrival
    # 进城完成帧直接复用。临按 Esc 时只复查右上键帽与遮挡、战斗、交互，不重复扫描城市。
    menu=arrival.main_menu(frame)
    if menu:
        return None if arrival.menu_blocker(frame) else "主菜单"
    if arrival.has_alt(frame):
        if not vision.clear_frame(frame) or vision.login_reward_days(frame) is not None or vision.lesson_card(frame):
            return None
        page=vision.sections(frame,tuple(position.expand(box) for box in (
            (40,190,465,345),(420,210,1490,903),(680,905,1280,1029)))).safe()
        if (page.blocking_notice() or page.has("确认","取消","选择奖励","进入历练","消耗","已获得",
                "是否","放弃","战斗中","挑战中","挑战失败","历练成功","暂停","重新挑战","退出战斗")):
            return None
        if page.battle_objective(opening_alt=True) or page.conversation_prompt(opening_alt=True):
            return None
        if page.has("领取奖励"):
            # 独立寻路停在光圈前。这里只让探索中的同一条 F 提示通过开菜单复核，费用页绝不按键。
            world=vision.exploration(frame)
            if (not world or not beacon.prompt(frame,vision.Page((*world.labels,*page.labels)))
                    or page.has("支付","补充精力","再来一次","单份","双份","放弃奖励","点击空白区域")):
                return None
        return "探索"
    return ""


def _opening_preview(frame,stage=None):
    """只用于开局退出未开战的历练页。识别本页真实名称，不把退层依据传给之后的入场任务。"""
    from modules.dungeon import tiers
    page=vision.frame_page(frame)
    # 进入历练的独立控件才说明可能处于选阶页。别把日常已经读取的整页当成选阶证据。
    if page is None:
        if not vision.local_label(frame,("进入历练",),(1490,956,1810,1025),heading=True):
            return None
        page=vision.recognized(frame)
    elif not page.has("进入历练"):
        return None
    if _navigation_blocked(page) or vision.lesson_card(frame):
        return None
    name=tiers.preview_name(page.safe(),frame)
    if not name or stage and stage!=name or not vision.clear_frame(frame):
        return None
    return name


def _training_list(frame):
    """Esc 只复核待办、历练双标题与上层提示。返回时不重新读已核实的余额。"""
    from modules.management.energy import energy
    if not energy.training_header(frame):
        return False
    dialog=vision.sections(frame,(position.expand((636,384,1295,785)),)).check_update()
    return not dialog.blocking_notice() and not dialog.has("是否","确认","取消","支付","购买","精力补充","放弃","已获得")


_COFFEE_TASKS=("coffee","coffee_preview","fast","peak","peak_preview","coffee_peak")
_COFFEE_LISTS=("咖啡列表","峰值营业列表")
# 实机退地产后 1.827 秒仍在转场，4.059 秒才交给棋盘。此处只限最早补按，不延迟后继。
_RETRY_ESCAPE={"城中漫游":1.2,"地产":4.1,"城中动向":4.1}
_HUB_TITLE=(80,32,220,102)  # 与 affairs.target 的棋盘标题区域一致。


def _estate_head(frame):
    """共享本次退层的实测页头，转场只读定位，按键另验整层。"""
    page=vision.frame_page(frame)
    return page if page is not None else vision.sections(frame,(vision.text_area(_ZONES[0]),))


def _estate_route(frame):
    """地产与棋盘共用左上页头。空串继续辨页，明确遮挡只等新帧，不能凭标题发送 Esc。"""
    from modules.daily_rewards import estate
    from modules.session.navigation import field
    head=_estate_head(frame)
    if head.only(("城市地产",),estate.TITLE):
        # 里程碑的购买率有专门的原文排除规则。必须用原页核实双标题、确认层和协助报告。
        full=vision.recognized(frame)
        if estate.returnable(full,frame) and not _navigation_blocked(full) and not vision.lesson_card(frame):
            return "地产"
        return None
    if not head.only(("城中动向",),_HUB_TITLE):
        return ""
    full=vision.frame_page(frame)
    if full is None:
        # 与 activity_marks._entry_clear 共用同帧提示区，覆盖中央入口、侧方棋子和提示。
        # 另保留退层时必查的任务、顶部和底部区域，不扫信箱、工坊或战斗结算。
        center=vision.measured_labels(frame,(420,210,1490,900))
        edges=vision.sections(frame,tuple(position.expand(zone) for zone in (*_ZONES[1:3],*_ZONES[-2:])))
        full=vision.Page((*head.labels,*center,*edges.labels))
    if not full.only(("万能事务",),(864,372,1056,441)):
        # 万能事务子页也有左上城中动向，不能借它退出棋盘。
        return ""
    if (not vision.clear_frame(frame) or _navigation_blocked(full) or full.has("进入历练")
            or full.main_menu() or vision.lesson_card(frame)):
        return None
    return "城中动向" if field.target(full,"hub_back",frame) else ""


def _expected(frame,task,prior,*,opening=True):
    """先复核本层和直接后继。未命中才扩大，空串代表继续查，None 代表已有遮挡证据。"""
    if prior in ("地产","城中动向") or (prior is None and task in ("estate","estate_preview")):
        layer=_estate_route(frame)
        if layer!="":
            return layer
    if prior=="城中漫游":
        from modules.session.navigation import panels
        # 同帧标题由 agenda_header 复用。仍在原页时只核上层和实际子页，不遍历其他活动。
        if panels.agenda_header(frame)[1]=="城中漫游":
            return _roam_layer(frame)
    if prior is None and task in ("energy_read","daily_plan","repeat","hotel") and _training_list(frame):
        return "历练列表"
    if opening and (task=="hotel" or prior in ("旅馆详情","旅馆大厅","旅馆待办","旅馆每周报酬")):
        from modules.hotel import hotel_city
        # 每周报酬可能盖在大厅上。先核上层，不把大厅背景当成本次返回的结果。
        if prior in ("旅馆详情","旅馆每周报酬"):
            if layer:=hotel_city.idle_layer(frame):
                return layer
        header=vision.sections(frame,(vision.text_area((42,20,372,109)),))
        if header.heading("待办事项") and hotel_city.card(frame):
            return "旅馆待办"
        if prior not in ("旅馆详情","旅馆每周报酬") and header.heading("希尔伯特旅馆") and not header.has("待办事项"):
            if layer:=hotel_city.idle_layer(frame):
                return layer
    if task in ("vine","vine_preview") or prior=="包厢列表":
        if found:=_vine_idle(frame):
            return found
    if task in _COFFEE_TASKS or prior=="工坊规则":
        # 真实任务代号为 peak / fast。先找对应页签，识别失败仍查同一工坊的另一页。
        peak=task in ("peak","peak_preview","coffee_peak")
        if peak and _peak_list(frame):
            return "峰值营业列表"
        if _daily_list(frame):
            return "咖啡列表"
        if not peak and _peak_list(frame):
            return "峰值营业列表"
    return _opening_city(frame) if opening else ""


def _opening_samples(ctx,initial,deadline):
    """同一层只用一段静态观察时限。由调用处在首次实际缺项时留原图。"""
    yield from retrying.samples(ctx,initial=initial,observe_only=True,deadline=deadline,static=True,notify_after=0)


def _navigation_blocked(page):
    """退层通用遮挡和未结束交互。整页回城结果与分区读数使用相同判据。"""
    return (page.blocking_notice() or page.battle_objective() or page.conversation_prompt() or
            page.has("是否","确认","取消","暂停","放弃","重新挑战","挑战失败",
            "历练成功","战斗失败","战斗结算","退出战斗","点击空白","已获得","重新登录",
            "正在加载","进入战斗","领取行程","选择奖励","结束经营","开始制作中","接手对局","继续对局"))


def _coffee_city(page,frame):
    """只接本次离店返回的探索整页。临按仍由 verify_escape 在新图独立核实同一层。"""
    from modules.session.navigation import field
    page.safe()
    if (not vision.clear_frame(frame) or _navigation_blocked(page) or page.main_menu()
            or page.has("消耗","战斗中","挑战中","进入历练","领取","退出经营","结算","咖啡工坊规则说明")
            or not page.world()):
        return None
    # 与 _layer 保持同一分流。室内抓取经柜台补读才成立时，不能借用室外菜单标记。
    if vision.exploration(frame):
        return "探索" if field.target(page,"menu",frame) else ""
    return "室内探索" if page.indoors() else ""


def _seek_layer(frame,seek):
    """原场战后只区分所在层和能否打开菜单。看见宝箱或模糊 F 行不等于已经领过。"""
    from modules.dungeon.repeat import beacon
    from modules.session.navigation import field

    # 复用寻奖原有的探索栏、交互区、战斗目标和报价区。临按仍在新图核实，不认旧画面。
    page=beacon.seek_page(frame)
    if (not page.world() or page.main_menu() or _navigation_blocked(page)
            or page.has(*beacon._CONFLICTS,"战斗中","挑战中","再来一次","单份","双份","获取奖励","倍奖励")
            or not vision.clear_frame(frame)):
        return None
    # 只允许探索交互行上的领取字样。异位按钮、报价或其他弹窗仍须保留。
    if any("领取" in row.text and not position.inside(row.x,row.y,beacon._REWARD_BOX) for row in page.labels):
        return None
    if seek is not _SEEK_EXIT:
        try:
            label=beacon.interaction(frame)
        except beacon.PromptDrift:
            # 原场已按轮次补读，交互字不完整只撤销 F，不撤销探索页的菜单键。
            label=None
        if label or seek is STILL_REWARD and beacon.locate(frame):
            return "原奖励"
    return "探索" if field.target(page,"menu",frame) else None


def _layer(frame,stage,seek,*,opening=False,checked_city=False,checked_coffee=False):
    """输入当前帧、同一副本名和战后标志，返回已辨明的页面类别。未知页、弹窗、战斗均无按键资格。"""
    from modules.management.energy import energy
    from modules.session.navigation import field
    from modules.dungeon import gear
    from modules.session.navigation import panels
    from modules.dungeon.repeat import supplies
    from modules.dungeon import tiers
    if not seek:
        # 邮箱已有独立的完整页眉、容量和底栏。上下两次临按核对都先走本页检查，避免在长信上
        # 依次查工坊、城市和战斗，导致尚未按下就超过画面有效期。漏字时仍走下面的扩区定位。
        from modules.daily_rewards import chores
        from modules.daily_rewards import stages
        current=vision.frame_page(frame)
        if current is not None and current.daily():
            return _roam_layer(frame)
        # 没有整页结果才在公共导航页头找待办与漫游，不依赖领取流程的局部框。
        header_boxes=tuple(row[:4] for row in panels.PANELS["training"][0][:2])
        head=vision.fixed_page(frame,(*chores.MAIL_HEADER,stages.TITLE,*header_boxes))
        # 共用一次取字，但其他页面的标题框会同时扫中“邮件”。只把邮箱自己的四个框交回邮箱。
        # 临按仍用新画面查容量、底栏、弹窗及账号，不能用收件箱标题代替领取或删除凭据。
        mail_head=vision.Page(tuple(t for t in head.labels if t.sample in chores.MAIL_HEADER),source=head.source)
        if mail_head.local_mail() and mail_head.only(("删除已读",),chores.MAIL_DELETE):
            inbox=chores._safe(chores.mail_page(frame,header=mail_head,expected=True))
            return "邮件" if inbox.local_mail() and field.target(inbox,"mail_back",frame) else None
        if opening:
            # 在旅馆详情时先按左上两行缩小页面范围，直接复核本层，不遍历所有其他活动。
            area=vision.text_area((42,20,372,109))
            header=vision.sections(frame,(area,))
            if header.heading("希尔伯特旅馆") and not header.has("待办事项"):
                from modules.hotel import hotel_city
                if layer:=hotel_city.idle_layer(frame):
                    return layer
        if opening and head.has("待办事项","希尔伯特旅馆") and panels.agenda_header(frame)[1]=="希尔伯特旅馆":
            from modules.hotel import hotel_city
            if hotel_city.card(frame):
                return "旅馆待办"
        if head.has("关卡选择","红藤秘弈","红藤秘奔"):
            # 页头来自本帧，漏字时仍查原有扩区分支，不把一个局部字样当作 Esc 资格。
            if title:=_vine_idle(frame):
                return title
        if head.has("侦探行令","行录","纪事"):
            from modules.daily_rewards import passbook
            if passbook.active(frame) in (0,1):
                return "行令" if passbook.returnable(passbook.panel(frame),frame) else None
        if head.has("城市地产"):
            from modules.daily_rewards import estate
            full=vision.recognized(frame).check_update()
            if full.only(("城市地产",),estate.TITLE):
                return "地产" if estate.returnable(full,frame) else None
        if head.has("设置","图像","战斗"):
            full=vision.recognized(frame).check_update()
            if full.safe().graphics() and not exit_blocked(full):
                return "设置"
            if full.has("操作模式") and full.only(("设置",),(76,31,169,65)) and not exit_blocked(full):
                from modules.combat import combat
                if combat.expanded_mode(full):
                    return "模式下拉"
                if combat.mode_row(full):
                    return "设置"
        # 上一项收尾或跨功能重进都可能落在历练列表。用当前双标题和遮挡判断，复用同帧结果。
        if head.has("待办事项","历练") and _training_list(frame):
            return "历练列表"
        if head.has("待办事项") and head.has("城中漫游"):
            # 原地先复核真实子页和整页风险，不在待办已明确时重复遍历与本页无关的玩法。
            _,tab=panels.agenda_header(frame)
            if tab=="城中漫游":
                return _roam_layer(frame)
        if any(t.text=="阶段计划" and t.sample==stages.TITLE for t in head.labels):
            full=vision.recognized(frame).check_update()
            if full.only(("阶段计划",),stages.TITLE):
                return "阶段" if stages.returnable(full,frame) else None
    if opening and not seek:
        # 旧局终态只从中央上方的标题和两个底部按钮定位，不把一般的“确认”当作失败。
        footer=vision.fixed_page(frame,((880,170,1042,225),(650,958,762,1020),(1142,958,1292,1020),
                                        (1220,957,1378,1022),(544,959,700,1022)))
        # 只有一个标题不能排除平移后的领奖区。旧终页至少要有同帧标题和关键按钮。
        if not (footer.has("营业完成","营业失败") and footer.has("领取奖励","退出","重新挑战")):
            # 标题中心在最外侧时给完整字形留白，额外区域不能提供新的标题或按钮位置。
            areas=((800,170,1120,270),(544,958,1378,1022))
            words=vision.sections(frame,tuple(vision.text_area(area) for area in areas))
            footer=vision.Page(tuple(w for w in words.labels if any(position.inside(w.x,w.y,a) for a in areas)))
        if footer.has("战斗失败","挑战失败","历练失败","重试") and defeat_button(frame):
            return "历练失败页"
        if footer.has("退出历练","再来一次","历练成功") and _finished_exit(frame):
            return "历练终页"
        # 上局成功页与失败页均有“重新挑战”。先认齐成功标题和领奖区，只报告，不代领、弃奖或重开。
        if footer.has("营业完成") and footer.has("领取奖励"):
            from modules.coffee import coffee_targets
            actual=vision.recognized(frame).check_update()
            if (_plain_marker(frame,actual,"营业完成",coffee_targets._REPORT_HEAD[0][1])
                    and not actual.blocking_notice() and coffee_targets._claim_layout(actual,frame)):
                return "上局未领奖"
            # 固定小框或单个领奖字样只是线索。等待完整同页证据，不能据此中止或执行退出。
            return None
        if footer.has("营业完成") and stranded_exit(frame,"旧局营业已领"):
            return "旧局营业已领"
        if footer.has("营业失败") or footer.has("重新挑战") and footer.has("退出"):
            from modules.coffee import coffee_targets
            if coffee_targets.stranded_failure(frame):
                return "旧局营业失败"
            return None
    if not seek and not checked_coffee and _daily_list(frame):
        return "咖啡列表"
    if opening and not checked_city:
        city=_opening_city(frame)
        if city!="":
            return city
    world=None if opening else vision.exploration(frame)
    if seek and world:
        return _seek_layer(frame,seek)
    # 快路均未确认时一次识别扩展区。无关标题出现也不能截断其他控件和遮挡检查。
    regions=tuple(vision.text_area(zone) for zone in _ZONES[:3])
    regions+=tuple(position.expand(zone) for zone in _ZONES[3:])
    page=vision.sections(frame,regions,world).check_update()
    if not seek:
        from modules.daily_rewards import chores
        if chores.mail_hint(page):
            # 返回也要求同一组邮箱锚点。不能让正文触发通用导航，亦不能拿背景邮箱关闭其他弹窗。
            inbox=chores._safe(chores.mail_page(frame,expected=True))
            return "邮件" if inbox.local_mail() and field.target(inbox,"mail_back",frame) else None
    # 只接续已有的离店询问。它和局内弃单同名，必须先验明正文及两个按钮，不能再按一次 Esc。
    if (opening and not seek and not world and not page.has("待办事项","放弃","确认","是否","取消","领取")
            and page.has("每周报酬","功绩进度","会员特权","希尔伯特旅馆","规则说明","层级")):
        from modules.hotel.hotel_city import idle_layer
        if layer:=idle_layer(frame):
            return layer
    if not seek and page.has("结束经营","是否退出咖啡工坊"):
        from modules.coffee import coffee_targets
        if coffee_targets.shop_exit(frame):
            return "工坊离店确认"
        return None
    if _navigation_blocked(page):
        return None
    # 选择页只允许与本行同名、已展开等阶且尚未入场的预览。地图只退本行，不点前往、追踪或传送。
    if stage and not seek and page.has("进入历练"):
        page.safe()
        view=tiers.entry_page(frame,stage)
        if view and view.has("进入历练") and tiers.inspect(frame,view,stage) and vision.clear_frame(frame):
            return "选阶"
        return None
    if stage and not seek and page.has("快速移动","追踪"):
        page.safe()
        detail=gear.clean_page(panels.regions(frame,"map"))
        if detail and vision.clear_frame(frame) and (supplies.teleport(detail,stage=stage)
                or panels._no_travel(detail,frame)==stage):
            return "副本地图"
        return None
    # 待办卡片的边缘可能像弹窗。用原有的历练专用遮挡判据，不给背景同名按钮返回权限。
    # 局部拼图可能把最上方的标题与下排页签裁开。只在实测页眉内补读，避免用背后的菜单作为否决。
    agenda=not seek and (page.only(("待办事项",),(65,20,245,65)) or
            not world and not page.main_menu() and vision.local_label(frame,("待办事项",),(65,20,245,65),heading=True))
    if agenda:
        energy.navigation(page).safe()
        energy.check_agenda_panel(frame)
        # 与 menu_identity 使用同一个标题归属判据，不能再按常驻页签的候选数否决当前子页。
        _,tab=panels.agenda_header(frame)
        if tab and not page.has("进入历练","已获得"):
            if tab=="城中漫游":
                return _roam_layer(frame)
            if opening and tab=="希尔伯特旅馆":
                from modules.hotel import hotel_city
                if hotel_city.card(frame):
                    return "旅馆待办"
            if not page.has("领取奖励"):
                return "待办"
        return None
    if not seek and page.only(("侦探行令",),(99,25,219,65)):
        from modules.daily_rewards import passbook
        full=passbook.panel(frame)
        return "行令" if passbook.returnable(full,frame) else None
    # 规则层是居中浮窗，按空白画面筛选之前核对标题和整段说明，不能把下面的列表当作返回层。
    if not seek and not world and (page.has("咖啡工坊","规则说明") or
            vision.local_label(frame,("咖啡工坊规则说明",),(593,302,818,375),heading=True)):
        details=vision.recognized(frame).check_update()
        if details.heading("咖啡工坊规则说明",region=(593,302,818,375)):
            if (not details.blocking_notice() and not details.has("领取","放弃","支付","退出经营","重新挑战")
                    and field.target(details,"coffee_info_back",frame)):
                return "工坊规则"
            return None
    if not vision.clear_frame(frame):
        return None
    if not opening and not seek and not world and not page.main_menu():
        # 工坊退出回到室内时没有跳跃和召唤马匹。只接纳右侧完整室内快捷栏，不用外景键位猜页面。
        from modules.session.navigation import affairs
        indoor=affairs._counter_shortcuts(vision.sections(frame,_HUD),frame)
        if indoor.indoors():
            page=vision.Page(page.labels+indoor.labels).safe()
            if not page.has("领取","消耗","暂停","战斗中","挑战中","退出经营","结算") and not page.dialog():
                return "室内探索"
            return None
    if world:
        page.safe()
        if not page.world() or page.has("消耗","战斗中","挑战中","进入历练","放弃","领取"):
            return None
        if field.target(page,"menu",frame) and not page.main_menu():
            return "探索"
        return None
    if page.main_menu() and not page.safe().has("领取奖励","进入历练"):
        return "主菜单"
    if seek:
        return None
    # 其他列表只在明确读到定位标题时扩大同一页的识别。已有对局、商品、通用弹窗均不借用返回资格。
    # 设置与图像、工坊与营业页签可以同时存在。这里仅决定是否补查当前页，不能要求所有标题合计只出现一项。
    headings=("设置","图像","战斗","城中动向","万能事务","邮件","雀鸟邮政","邮件箱","收件箱","侦探行令","阶段计划",
              "城市地产","咖啡工坊","日常营业","峰值营业","红藤秘弈","红藤秘奔","关卡选择","相关活动地点")
    # 这里只判断是否值得核实整页。标题可同时出现在说明或菜单中，真正的唯一性由各自实测区判断。
    if not any(vision.page_word(w.text,w.confidence,headings) for w in page.labels):
        return None
    full=vision.recognized(frame).check_update()
    if full.has("咖啡工坊","峰值营业") or full.heading("咖啡工坊",region=(75,26,252,103)):
        from modules.coffee import barista
        if not checked_coffee and _peak_list(frame,full):
            return "峰值营业列表"
        full=barista.menu_page(full,frame)
    # 阶段页顶部「领取奖励」属于页内控件。和快速识别、任务收尾走同一套退出判断。
    if full.only(("阶段计划",),stages.TITLE):
        return "阶段" if stages.returnable(full,frame) else None
    if exit_blocked(full):
        return None
    if full.only(("侦探行令",),(99,25,219,65)):
        from modules.daily_rewards import passbook
        return "行令" if passbook.returnable(full,frame) else None
    if full.local_mail():
        from modules.daily_rewards import chores
        inbox=chores._safe(chores.mail_page(frame,full,expected=True))
        return "邮件" if field.target(inbox,"mail_back",frame) else None
    if full.only(("城市地产",),(90,28,243,102)):
        from modules.daily_rewards import estate
        return "地产" if estate.returnable(full,frame) else None
    if full.safe().graphics() or full.has("设置","操作模式") and panels._simple_settings(frame):
        return "设置"
    if full.has("操作模式") and full.only(("设置",),(76,31,169,65)):
        from modules.combat import combat
        if combat.expanded_mode(full):
            return "模式下拉"
        if combat.mode_row(full):
            return "设置"
    for action,title in (("hub_back","城中动向"),("affairs_back","万能事务"),("affairs_map_back","活动地图"),
                         ("coffee_back","咖啡列表"),("vine_room_back","包厢列表"),("vine_lobby_back","红藤大厅")):
        if field.target(full,action,frame):
            return title
    return None


def _observe(frame,stage,seek,*,opening=False,ctx=None,prior=None):
    """只把过渡轮廓和正在漂移的交互视为缺帧，明确的费用、本人验证或其他运行错误继续上抛。"""
    from modules.dungeon.repeat import beacon
    try:
        if ctx is not None and not seek:
            task=vars(ctx).get("navigation_task") or ctx.task_id
            likely=_expected(frame,task,prior,opening=opening)
            if likely!="":
                return likely
            # 快路已在本帧核过城市和本活动两张列表。扩区仍可找其它页面和不同的完整控件证据。
            return _layer(frame,stage,seek,opening=opening,checked_city=opening,
                          checked_coffee=task in _COFFEE_TASKS or prior=="工坊规则")
        return _layer(frame,stage,seek,opening=opening)
    except (beacon.PromptDrift,vision.TimedOverlay) as error:
        # 临按有看护保留实际拒绝帧。只读路径在任何避让、补帧之前先记录当前缺项。
        if ctx is not None:
            incidents.signal(ctx,"read",frame=frame,error=error,expected="主菜单")
        return None


def verify_escape(ctx,frame,*,fresh):
    """由看护在准备和按下前分别调用，只为本次原窗口同一层的 Esc 返回真。"""
    mark=vars(ctx).get("_menu_escape")
    if (not mark or ctx.phase!="menu_return" or not _ready(ctx) or ctx._frame is not mark[0]
            or ctx.focus_epoch!=mark[1] or ctx.frame_epoch!=mark[1] or ctx.delivered!=mark[2]
            or _scope(ctx)!=mark[3] or mark[4] in (None,"主菜单","原奖励","工坊离店确认","旧局营业失败","旧局营业已领","上局未领奖","历练终页","历练失败页")):
        return False
    if mark[7] and not vars(ctx).get("_opening_menu"):
        return False
    if fresh and mark[4]=="探索" and mark[7] and not mark[6]:
        return _opening_city(frame)=="探索"
    if fresh and mark[4]=="选阶" and mark[7] and not mark[6] and mark[5]:
        if _opening_preview(frame,mark[5])==mark[5]:
            return True
        # 组页文字漏字时交原有关卡、亮行和遮挡判断。不把其他关卡当成前一页。
        return _observe(frame,mark[5],False,opening=True)==mark[4]
    if fresh and mark[4]=="历练列表" and not mark[6]:
        return _training_list(frame)
    if fresh and mark[4]=="旅馆待办" and mark[7] and not mark[6]:
        from modules.hotel import hotel_city
        return bool(hotel_city.card(frame))
    if fresh and mark[4] in ("旅馆每周报酬","旅馆大厅","旅馆详情") and mark[7] and not mark[6]:
        from modules.hotel.hotel_city import idle_layer
        if mark[4]=="旅馆大厅" and idle_layer(frame,"旅馆每周报酬"):
            return False
        return idle_layer(frame,mark[4])==mark[4]
    if fresh and mark[4] in ("包厢列表","红藤大厅") and not mark[6]:
        # 在同一原窗的新帧核实已认出的页面，不重复遍历其他功能，避免识别耗时超过按键时效。
        return _vine_idle(frame,mark[4])==mark[4]
    if fresh and mark[4]=="峰值营业列表" and not mark[6]:
        return _peak_list(frame)
    if fresh and mark[4]=="咖啡列表" and not mark[6]:
        # 临按只复核本帧列表页签、选中状态和遮挡，不重跑无关邮件及设置分流。
        return _daily_list(frame)
    if fresh and not mark[6]:
        if mark[4] in ("地产","城中动向"):
            layer=_estate_route(frame)
            if layer=="" and len(mark)==8:
                # 首次可按原路径扩区。补按须新帧明确重认原页头和控件，不能靠旧图或其他标题。
                layer=_observe(frame,mark[5],False,opening=mark[7])
            return layer==mark[4] and (len(mark)==8 or time.monotonic()<mark[8])
        if mark[4]=="城中漫游":
            # 补按看护独立取新帧。识别期间原观察期限耗尽，也不能沿用旧页发键。
            return _roam_layer(frame)==mark[4] and (len(mark)==8 or time.monotonic()<mark[8])
        if mark[4]=="邮件":
            from modules.daily_rewards import chores
            from modules.session.navigation import field
            inbox=chores._safe(chores.mail_page(frame,expected=True))
            return bool(inbox.local_mail() and field.target(inbox,"mail_back",frame))
    return (_observe(frame,mark[5],mark[6],opening=mark[7])==mark[4] if fresh else frame is mark[0])


def _menu_transition(ctx,layer,sent_at,deadline):
    """已松开 Esc 后只看实际后继和提示。旧层或转场都不授权重发。"""
    from modules.session.preflight import arrival
    if layer in ("探索","室内探索"):
        # 战后从白标处开菜单，背景还在虚化时 F 行的“领取”会短暂残留。
        # 只观察两排菜单的淡入，不在过场扫任意确认词。后继仍由 changed 核实菜单和实际遮挡。
        remaining=min(deadline-time.monotonic(),.85)
        if remaining<=0:
            return None
        # 马车旁的背景虚化时也可能连续两帧静止。确认菜单已出现再交给原判断。
        # 局部读数按帧复用，到原时限仍走原有补读，不增加按键。
        ready=retrying.region_settled((364,420,872,647),ready=arrival.main_menu)
        return retrying.after_fade(ctx,seconds=remaining,ready=ready)
    estate_path=layer in ("地产","城中动向")
    end=min(deadline,sent_at+_RETRY_ESCAPE[layer] if estate_path else time.monotonic()+.85)
    epoch=ctx.focus_epoch
    frame=None
    while time.monotonic()<end:
        frame=retrying.observe(ctx)
        if ctx.focus_epoch!=epoch or ctx.focus_pending.is_set():
            return None
        if frame is not None:
            if estate_path:
                # 地产通常回到棋盘，也可能直接回城或菜单。标题只缩短等待，完整核实仍交给 _observe。
                if layer=="地产" and _estate_head(frame).only(("城中动向",),_HUB_TITLE):
                    return frame
            if (estate_path or layer in ("选阶","红藤大厅")) and arrival.has_alt(frame):
                return frame
            if arrival.main_menu(frame):
                return frame
            # 遇到可见对话先交回正式判据。本函数不触发任何通用确认。
            prompt=vision.sections(frame,(position.expand((642,472,1288,697)),))
            if prompt.has("确认","取消","购买","支付","放弃","领取","验证","登录","断开","是否"):
                return frame
        ctx.wait(.08)
    # 首帧若在淡入时截取，识别结束已过就绪期，不把旧图交给纠错重复判断。
    if ctx.focus_epoch!=epoch or ctx.focus_pending.is_set() or time.monotonic()>=deadline:
        return None
    if layer=="包厢列表":
        # 从包厢回阿芙等角色页时，挑战按钮已显示，右侧的人物卡仍在翻转。
        # 只用这一区域的运动决定何时读整页，禁止将它当成可以再按 Esc 的依据。
        left=min(deadline,sent_at+2.6)-time.monotonic()
        if left>0:
            return retrying.after_fade(ctx,seconds=left,
                                       ready=retrying.region_settled((1120,166,1760,800),first=frame))
    return retrying.observe(ctx)


def to_menu(ctx,*,stage=None,seek=False,mail_only=False,opening=False,handoff=False,keep_hotel=False,
            prompt_exhausted=False):
    """开局从当前帧进菜单，不占业务纠错次数。普通纠错仍最多两轮，寻奖途中找回奖励返回假。"""
    if handoff and (opening or seek or mail_only or not vars(ctx).get("_menu_owner")
                    or vars(ctx).get("_menu_window")!=(ctx.game.pid,ctx.game.hwnd)
                    or vars(ctx).get("_menu_preserved")):
        raise RuntimeError("当前不具备正常的主菜单交接条件")
    if opening and (not vars(ctx).get("_opening_menu") or seek or mail_only):
        raise RuntimeError("未取得开局返回主菜单的条件")
    from modules.management.orchestration import feedback
    from modules.control import screen_guard
    from modules.session.navigation import panels
    ctx.check()
    if not _ready(ctx):
        raise RuntimeError("当前有在途操作或未核实的状态，未执行主菜单纠错")
    if seek and prompt_exhausted:
        seek=_SEEK_EXIT
    count=getattr(ctx.stop,"_maid49_menu_returns",0)
    started=False
    origin=_scope(ctx)
    phase=ctx.phase
    seen=set()
    prior=None
    sent_at=0.
    back_retry=False
    escape_origin=None
    changes=0
    final_read=False
    coffee_arrival=None
    coffee_menu=False
    released_no=None

    def after_monthly(error):
        """只在本轮正常 Esc 松开后交给正式月卡入口。成功后从落点重认，废弃所有旧退层资格。"""
        nonlocal released_no,initial,prior,escape_origin,back_retry,coffee_arrival,coffee_menu,deadline,changes
        if (released_no is None or opening or mail_only or seek or _scope(ctx)!=origin
                or not panels.collect_monthly_on_return(ctx,error,delivered=released_no)):
            return False
        released_no=prior=escape_origin=coffee_arrival=None
        back_retry=coffee_menu=False
        seen.clear()
        changes=0
        deadline=retrying.static_window(ctx)
        initial=ctx._frame if ctx.can_reuse(ctx._frame) else None
        return True

    def same_escape(frame):
        """只认首次 Esc 正常松开后的同窗同层新图。以取帧时刻计算响应期，不能把慢识别算作等待。"""
        return (escape_origin is not None and ctx.game is escape_origin[0] and ctx.phase=="menu_return"
                and ctx.frame_epoch==ctx.focus_epoch==escape_origin[1] and ctx.delivered==escape_origin[2]
                and prior==escape_origin[3] and frame is not None and frame is ctx._frame
                and sent_at+_RETRY_ESCAPE[prior]<=ctx.last_frame
                and time.monotonic()<deadline)

    def resume_layer(frame):
        if opening and not seen and vars(ctx).get("navigation_task")=="hotel" and (keep_hotel or vars(ctx).get("keep_weekly")):
            from modules.session.preflight import arrival
            if arrival.main_menu(frame):
                return ""
            if vars(ctx).get("keep_weekly"):
                from modules.hotel.hotel_lobby import weekly_site
                if weekly_site(frame) in ("周报","实收候选","大厅"):
                    return KEPT_HOTEL
            if not keep_hotel:
                return ""
            from modules.hotel.hotel_city import resume_site
            site=resume_site(frame,ctx)
            if site is None:
                return None
            if any(site):
                return KEPT_HOTEL
        return ""
    deadline=retrying.static_window(ctx)
    initial=ctx._frame if opening and ctx.can_reuse(ctx._frame) else None
    try:
        ctx.phase="menu_return"
        # 六次退层后仍需一次到达核验。额外次数只供真正未按下时重新定位，不增加返回层数。
        while len(seen)<=MAX_BACK and (final_read or time.monotonic()<deadline):
            ctx.check()
            if not _ready(ctx) or _scope(ctx)!=origin:
                raise RuntimeError("主菜单纠错时原窗口、任务或账目已变，未继续")
            def changed(frame):
                """优先认后继。只有仍可核实原操作的同一层能交回补按判断。"""
                nonlocal escape_origin,stage
                site=resume_layer(frame)
                if site!="":
                    return site
                if opening and (not seen or seen=={"历练失败页"}) and not seek:
                    # 今日计划没有单关参数。从选阶接手时只绑定这次退层所见的实际副本。
                    full=vision.frame_page(frame)
                    if (not seen and full is not None and full.has("战斗失败","历练失败","挑战失败")
                            and defeat_button(frame)):
                        return "历练失败页"
                    if (full is not None and full.has("进入历练") or
                            stage or vars(ctx).get("navigation_task") in ("daily_plan","repeat")):
                        actual=_opening_preview(frame,stage)
                        if actual:
                            stage=actual
                            return "选阶"
                if handoff or (opening or seek) and "探索" in seen:
                    from modules.session.preflight import arrival
                    # 已从城市送达 Esc 后只等同一窗口的菜单，不得再退一层或重按关掉它。
                    identified=arrival.main_menu(frame)
                    menu_only=coffee_menu or (opening or seek) and "探索" in seen
                    if not identified and menu_only:
                        local=vision.sections(frame,(vision.text_area((364,420,872,647)),))
                        identified=local.main_menu()
                    if identified or coffee_menu:
                        # 菜单缺行时也要识别验证、费用和实收提示，不能只看后方两排文字。
                        reason=arrival.menu_blocker(frame)
                        if reason:
                            incidents.signal(ctx,"blocked",frame=frame,expected="主菜单",
                                             observed=reason,menu_ready=bool(identified),blocked_notice=True)
                            return None
                        return "主菜单" if identified else None
                    if menu_only:
                        return None
                if opening and not seen and vars(ctx).get("navigation_task")=="energy_read" and vars(ctx).get("cycle_owner"):
                    from modules.dungeon.repeat import refill
                    if refill.preview_title(frame):
                        return "精力预览" if refill.can_cancel(frame) else None
                # 原页未能定位打开菜单的标记时，同帧扩大识读。明确遮挡返回 None，只能补新帧。
                layer=""
                if coffee_arrival is not None and frame is coffee_arrival[1]:
                    layer=_coffee_city(coffee_arrival[0],frame)
                if layer=="":
                    layer=_observe(frame,stage,seek,opening=opening,ctx=ctx,prior=prior)
                if layer and layer!=prior:
                    # 一旦看到另一层，哪怕它以前出现过，也不能再补刚才的 Esc。
                    escape_origin=None
                if layer in _RETRY_ESCAPE and prior==layer and same_escape(frame):
                    return layer
                if (layer=="旅馆详情" and layer==prior and not back_retry and opening
                        and time.monotonic()-sent_at>=1.2):
                    from modules.hotel.hotel_city import detail_back
                    if detail_back(frame):
                        return layer
                if layer is None and opening and not seen and not ctx.claim_attempted:
                    if not _clear_room_pointer(ctx,frame):
                        clear_shop_pointer(ctx,frame)
                return layer if layer not in seen else None
            if final_read:
                # 临按补读已用尽，只查实际终点，不能再给某一层发送 Esc 或重复退层。
                layer=None
            elif opening:
                # 进城见到 Alt 即结束观察。只发一次菜单键，之后只等主菜单，绝不再按一次关掉它。
                layer=None
                for read_index,frame in enumerate(_opening_samples(ctx,initial,deadline)):
                    if frame is None or frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
                        continue
                    try:
                        layer=changed(frame)
                    except Exception as error:
                        # 此处仍持有发生错误的业务帧。外层看到的步骤可能已更换，不能再猜一张图。
                        if not ctx.stop.is_set():
                            incidents.signal(ctx,"exception",frame=frame,error=error,expected="主菜单")
                        raise
                    ctx.check()
                    if frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
                        layer=None
                        continue
                    if layer:
                        break
                    if read_index in (0,retrying.MAX_RETRIES):
                        from modules.recovery import overlay
                        from modules.session.preflight import arrival
                        # 明确界面会在前面返回。辨不出页面才记录缺项，矩形不作任何动作依据。
                        info=arrival.menu_evidence(frame)
                        incidents.signal(ctx,"read",frame=frame,expected="主菜单",**info)
                        if not info["menu_ready"]:
                            overlay.diagnose(ctx,frame,"主菜单")
                initial=None
            else:
                # 完整探索和原场交互由临按看护再取新图。结算和询问保留双帧。
                def settled(found):
                    # 仅离店已核实的同一张整页可直接交给临按看护。换图后仍按原规则核对探索。
                    if (coffee_arrival is not None and ctx._frame is coffee_arrival[1]
                            and found in ("探索","室内探索")):
                        return True
                    return found=="主菜单" or (seek and found in ("原奖励","探索")) or (not seek and found in (
                        "待办","城中漫游","历练列表","邮件","阶段","行令","地产","设置","模式下拉",
                        "咖啡列表","峰值营业列表","工坊规则","红藤大厅","包厢列表","城中动向","万能事务"))
                try:
                    layer=retrying.steady_value(ctx,changed,initial=initial,settled=settled,static_until=deadline)
                except vision.MonthlyArrival as error:
                    if not after_monthly(error):
                        raise
                    continue
                if handoff and prior in _COFFEE_LISTS and layer in ("探索","室内探索"):
                    how="复用离店帧" if coffee_arrival is not None and ctx._frame is coffee_arrival[1] else "新帧复核"
                    ctx.log(f"咖啡退层 · {how}确认{layer}，距列表返回 {time.monotonic()-sent_at:.2f} 秒")
                coffee_arrival=None
                initial=None
            if layer is None and not seek and _ready(ctx) and _scope(ctx)==origin:
                # 同一层只换一次证据。用完整页的两排文字与遮挡核实终点，不再尝试原 Esc 或任意退出。
                from modules.session.preflight import arrival
                incidents.signal(ctx,"back",frame=ctx._frame,expected="主菜单")
                def arrived(image):
                    site=resume_layer(image)
                    if site!="":
                        return site
                    if prior is None and _training_list(image):
                        return "历练列表"
                    page=vision.recognized(image).check_update()
                    if page.main_menu() and not arrival.menu_blocker(image,page):
                        return "主菜单"
                    return None
                located=retrying.relocate(ctx,"逐层返回",(ctx.task_id,ctx.delivered,prior),arrived)
                if located:
                    layer=located[0]
            if layer is None or not _ready(ctx) or _scope(ctx)!=origin:
                incidents.signal(ctx,"back",expected="主菜单")
                raise RuntimeError("主菜单纠错未确认可返回的页面，未继续按 Esc")
            if layer is KEPT_HOTEL:
                return KEPT_HOTEL
            if prior=="旅馆详情" and layer in ("旅馆大厅","旅馆每周报酬"):
                if not clicks.confirm(ctx,frame=ctx._frame):
                    clicks.failed(ctx,"unstable",frame=ctx._frame,action="退出")
                    if time.monotonic()<deadline:
                        ctx.wait(min(.10,max(0.,deadline-time.monotonic())))
                        continue
                    raise Unreadable("未核实同一次详情返回的后继画面，未重复操作")
            # 邮件交接只可退出已确认的收件箱。若原 Esc 已让游戏回城，不再多按一次打开菜单。
            if mail_only and layer not in ("邮件","探索","主菜单"):
                raise RuntimeError("当前已离开邮箱，未向其他页面发送返回")
            if layer=="原奖励":
                return False
            if layer=="上局未领奖":
                incidents.signal(ctx,"coffee_previous",frame=ctx._frame,expected="主菜单",observed="结算")
                ctx.log("上局营业完成，仍有可领取的奖励。本次未点击领取、跳过或重新挑战")
                raise RuntimeError("请先处理上局咖啡奖励，未开始新一局")
            if layer=="精力预览":
                from modules.dungeon.repeat import refill
                seen.add(layer)
                initial=refill.close_preview(ctx)
                deadline=retrying.static_window(ctx)
                continue
            if layer=="历练失败页":
                if not opening or seen or ctx.claim_attempted or not _ready(ctx):
                    raise Unreadable("未核实关卡失败后的退出条件，未按重试")
                seen.add(layer)
                initial=leave_defeat(ctx)
                deadline=retrying.static_window(ctx)
                continue
            if layer=="历练终页":
                if not opening or seek or mail_only or handoff or seen or ctx.claim_attempted or not _ready(ctx):
                    raise RuntimeError("原结算不属于本次只退出路径，未操作")
                seen.add(layer)
                initial=_leave_finished(ctx,origin)
                deadline=retrying.static_window(ctx)
                continue
            if layer in ("旧局营业失败","旧局营业已领"):
                if not opening or seek or mail_only or handoff or layer in seen:
                    raise RuntimeError("不是可安全接手的旧局终页")
                if layer=="旧局营业失败":
                    incidents.signal(ctx,"coffee_failed",frame=ctx._frame,expected="营业列表",observed="结算")
                seen.add(layer)
                _leave_stranded(ctx,origin,layer)
                initial=ctx._frame
                deadline=retrying.static_window(ctx)
                continue
            # 原地找回 F 不占菜单次数。只有确定要退层或已经回到菜单，才占用这一趟的恢复机会。
            if (opening or handoff) and layer=="主菜单":
                verified=ctx._frame
                ctx.check()
                if not _ready(ctx) or _scope(ctx)!=origin:
                    raise RuntimeError("主菜单交接期间任务或原号已变化，未接续")
                if (verified is None or verified is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch):
                    # 最后一次检查也可能完成纯平移。只重读终点，不能用移位前的识别交接或重按 Esc。
                    from modules.session.preflight import arrival
                    retrying.require_view(ctx,lambda image:arrival.main_menu(image) and not arrival.menu_blocker(image),
                                          "原窗主菜单",static_until=deadline)
                    if not _ready(ctx) or _scope(ctx)!=origin:
                        raise RuntimeError("重读主菜单时任务或原号已变化，未接续")
                if coffee_menu:
                    ctx.log(f"咖啡退层 · 已识别主菜单，距探索返回 {time.monotonic()-sent_at:.2f} 秒")
                return True
            if (opening or handoff) and layer=="工坊离店确认":
                # 本帧已由 shop_exit 复核问句和四个实测控件。指针避让的三行读数不再二次否决。
                if (not opening or handoff or seen or ctx.claim_attempted or vars(ctx).get("_sent")
                        or not _ready(ctx)):
                    raise RuntimeError("遇到未核实的离店询问，未操作")
                ctx.log("确认是工坊列表的离店提示，复核两侧按钮后返回主菜单")
            # 寻奖的重进次数已由 restart.run 按本场限制，不能再被其他导航的退层次数耗尽。
            if not opening and not handoff and not seek and not started:
                if count>=LIMIT:
                    feedback.detail(ctx,"menu_limit")
                    raise RuntimeError("已从主菜单纠错两次，仍未完成当前项，未再次重试")
                ctx.stop._maid49_menu_returns=count+1
                feedback.detail(ctx,"menu_first" if not count else "menu_second")
                ctx.log(f"主菜单纠错 · 第 {count+1}/{LIMIT} 次，逐层核实返回，不重复领取")
                started=True
            if layer=="主菜单" or mail_only and layer=="探索":
                # 重新尝试会沿用当前账号和同一笔上限，不能跨角色、换号或用未知身份重发。
                session=vars(ctx).get("energy_session")
                if not seek and not mail_only and vars(ctx).get("_menu_owner"):
                    from modules.session.preflight import identity_gate
                    identity_gate.verify_menu_owner(ctx)
                elif not seek and session and session.key:
                    from modules.management.resources import energy_clock
                    owner=session.key
                    if session.profile in energy_clock.TRACKED and session.verify_account(ctx)!=owner:
                        raise RuntimeError("返回主菜单后原账号未通过核对")
                if not _ready(ctx) or _scope(ctx)!=origin:
                    raise RuntimeError("主菜单纠错时任务状态发生变化，未接续")
                feedback.detail(ctx,"menu_ready")
                ctx.log("已核实邮箱返回，继续下一项" if mail_only else "已核实主菜单，重新尝试当前未完成项")
                return True
            if len(seen)>=MAX_BACK and layer not in seen:
                break
            if layer=="工坊离店确认":
                from modules.coffee import coffee_targets
                seen.add(layer)
                coffee_targets.return_city(ctx)
                ctx.phase="menu_return"
                deadline=retrying.static_window(ctx)
                continue
            sent=ctx.delivered
            original_click=None
            repeat_escape=layer in _RETRY_ESCAPE and prior==layer
            if repeat_escape:
                # Esc 不生成鼠标回执。直接报原帧，不能把上次切页点击当成本次返回或消耗其补点机会。
                frame=ctx._frame
                incidents.signal(ctx,"same_page",frame=frame,expected="主菜单",action="退出",
                                 same_page=True,can_repeat=True,sent_count=1)
                ctx.check()
                if not same_escape(frame) or not _ready(ctx) or _scope(ctx)!=origin:
                    escape_origin=None
                    continue
            key_origin=(ctx.game,ctx.focus_epoch,sent+1,layer) if layer in _RETRY_ESCAPE and not repeat_escape else None
            mark=(ctx._frame,ctx.focus_epoch,sent,origin,layer,stage,seek,opening)
            ctx._menu_escape=mark+(deadline,) if repeat_escape else mark
            try:
                if layer=="旅馆详情":
                    # 中按 Esc 后原详情始终未变。使用本页实测返回图标，临按再核当前箭头。
                    from modules.hotel.hotel_checkout import back_button
                    point=back_button(ctx._frame)
                    if not point:
                        raise screen_guard.NavChanged("原旅馆详情的返回图标已变化")
                    if prior==layer:
                        if back_retry or not clicks.retry_once(ctx,ctx._frame,kind="exit",
                                same_page=True,same_target=True,unchanged=True):
                            # 本轮不能补点也要给已发按钮留下回读时间，不能把首发直接判作失败。
                            back_retry=True
                            continue
                        original_click=vars(ctx).get("_last_click")
                    ctx.log("旅馆详情 · 已定位右上返回箭头，回大厅")
                    ctx.click(*point)
                    if original_click is not None:
                        back_retry=True
                else:
                    # 补按沿用战斗设置的 120 毫秒短按，仍由公共看护响应急停并松键。
                    ctx.key("esc",.12 if repeat_escape else .075)
            except screen_guard.NavChanged as exc:
                issued=ctx.delivered!=sent or clicks.delivery_unknown(ctx)
                incidents.signal(ctx,"blocked" if issued else "motion",error=exc,attempt=changes+1)
                # 已发后仍抛错时不能把计数增加等同于成功，也不能再次按键。
                if issued:
                    raise
                if original_click is not None and not clicks.withdraw_detail(ctx,original_click):
                    raise
                changes+=1
                # 上方已将同一次撤销和原图交给公共纠错。这里只记补读次序，不再另报一次缺图。
                if not retrying.wait_retry(ctx,changes,deadline=deadline,report=False):
                    if seek:
                        raise RuntimeError("寻奖返回临按时页面持续变化，未继续") from exc
                    final_read=True
                continue
            finally:
                ctx._menu_escape=None
            if ctx.delivered!=sent+1:
                raise RuntimeError("主菜单纠错未能确认本次按键，未重复操作")
            # 仅首次发出并正常松开后建立资格。补按已发或走到新层后不再恢复该资格。
            released_no=sent+1 if layer!="旅馆详情" else None
            escape_origin=key_origin
            seen.add(layer)
            # 两次 Esc 的来源不同。仅列表离店后从探索送达的这一次，只读等菜单，不能回头重发。
            coffee_menu=handoff and prior in _COFFEE_LISTS and layer in ("探索","室内探索")
            prior=layer
            sent_at=time.monotonic()
            if coffee_menu:
                ctx.log(f"咖啡退层 · {layer}已发送一次 Esc，等待主菜单")
            if layer in ("地产","城中动向"):
                from modules.recovery import run_trace
                run_trace.event(ctx,"步骤",{"来源":layer,"是否补点":repeat_escape,"检查结果":"Esc 已松开，等待后继"},origin=True)
            if repeat_escape:
                ctx.log(f"{layer} · 两帧仍在原页，已补按一次 Esc，正在核实返回结果")
            else:
                deadline=min(ctx.end,sent_at+screen_guard.STATIC_NAVIGATION)
            changes=0
            feedback.detail(ctx,"menu_back")
            ctx.wait(.22)
            if not (mail_only or seek) and layer in ("探索","室内探索","城中漫游","待办","邮件","阶段","设置","地产","城中动向","选阶","行令","历练列表","包厢列表","红藤大厅"):
                try:
                    initial=_menu_transition(ctx,layer,sent_at,deadline)
                except vision.MonthlyArrival as error:
                    if not after_monthly(error):
                        raise
                    continue
            if layer in _COFFEE_LISTS:
                # 离店本身仍由工坊核实对话、退出送达和结果。只在正常收尾接回已核实的原窗整页。
                from modules.coffee import coffee_targets
                coffee_arrival=coffee_targets.return_city(ctx)
                ctx.phase="menu_return"
                deadline=retrying.static_window(ctx)
                if handoff and coffee_arrival is not None and ctx.can_reuse(coffee_arrival[1]) and not ctx._frame.flags.writeable:
                    initial=ctx._frame
                else:
                    coffee_arrival=None
            elif layer=="红藤大厅":
                # 读盘可能超过一分钟。看到进度时不用逐帧扫菜单，仍按原总时限等到真实后继。
                from modules.session.navigation import affairs
                loading=False
                until=min(ctx.end,time.monotonic()+120)
                while time.monotonic()<until:
                    ctx.wait(.35)
                    frame=retrying.observe(ctx)
                    if frame is not None and vision.loading_card(frame,"重归白银城"):
                        if not loading:
                            ctx.log("红藤大厅已退出，正在加载白银城")
                            loading=True
                        continue
                    if opening:
                        from modules.session.preflight import arrival
                        if frame is not None and (arrival.has_alt(frame) or arrival.main_menu(frame)):
                            initial=frame
                            break
                        continue
                    if frame is not None and (vision.exploration(frame) or vision.sections(frame,(vision.text_area((364,420,872,647)),)).main_menu()
                            or affairs._counter_shortcuts(vision.sections(frame,_HUD),frame).indoors()):
                        initial=frame
                        break
                else:
                    incidents.signal(ctx,"timeout",expected="主菜单")
                    raise RuntimeError("已发出大厅退出，尚未核实回城或主菜单，未重复按键")
                # 两分钟回城加载属于上一段。回城有实读依据后，再给新页独立观察时间。
                deadline=retrying.static_window(ctx)
        incidents.signal(ctx,"timeout" if time.monotonic()>=deadline else "back",expected="主菜单")
        raise RuntimeError("主菜单纠错达到观察时限或返回层数上限，未继续按 Esc")
    except Exception as error:
        if not ctx.stop.is_set():
            incidents.signal(ctx,"exception",error=error,expected="主菜单")
        raise
    finally:
        ctx._menu_escape=None
        ctx.phase=phase


def route(ctx,operation,*,stage=None):
    """只重试显式登记的导航片段 operation，沿用原参数和控制器。战斗、结算与整单执行不得作为回调。"""
    from modules.recovery import restart
    if vars(ctx).get("_opening_route") or vars(ctx).get("run_record") is None:
        return operation()
    phase=ctx.phase
    origin=_scope(ctx)
    ctx._opening_route=True
    try:
        for _ in range(LIMIT+1):
            ctx.check()
            sent=ctx.delivered
            try:
                return operation()
            except (Unreadable,retrying.FrameChanged,vision.TimedOverlay) as error:
                from modules.control import desktop
                stopped=incidents.stopping(error)
                if stopped is not None:
                    raise stopped
                # 等候动画和确定未发的导航仍可恢复。人工确认、真实资源询问及失焦不能改包成普通缺字。
                if any(isinstance(item,(desktop.Obscured,desktop.FocusChange,desktop.WindowMoved,vision.ResourcePrompt))
                       and not isinstance(item,vision.TimedOverlay) for item in incidents.causes(error,context=True)):
                    raise
                # 只给显式登记的普通入口接回未发定位。已下发、临按托管和业务专用步骤仍由原回读处理。
                if not isinstance(error,Unreadable) and (
                        ctx.phase not in vision.NAVIGATION or ctx.phase=="book_exit" or ctx.delivered!=sent
                        or any(isinstance(item,desktop.InputPending) for item in incidents.causes(error,context=True))):
                    raise
                incidents.signal(ctx,"route",error=error,expected="主菜单")
                ctx.check()
                if incidents.pending_failure(ctx,error) or _scope(ctx)!=origin or not _ready(ctx):
                    raise
                if getattr(ctx.stop,"_maid49_menu_returns",0)>=LIMIT:
                    from modules.management.orchestration import feedback
                    feedback.detail(ctx,"menu_limit")
                    raise RuntimeError(f"已从主菜单纠错两次，仍未完成当前项 · {error}") from error
                ctx.log("原地多次识别仍未确认入口，正尝试返回主菜单")
                if to_menu(ctx,stage=stage) is not True:
                    raise RuntimeError("未确认回到主菜单，未再次进入原入口") from error
                # 保持本轮真实账号、已完成数、目标和剩余额度。绝不调用任务调度器或新建支付会话。
                if _scope(ctx)!=origin or not _ready(ctx):
                    raise RuntimeError("返回主菜单后原任务状态已经变化，未重新执行") from error
                ctx.phase=phase
        raise RuntimeError("已从主菜单纠错两次，仍未完成当前项")
    except (restart.OriginalReward,TravelUnavailable):
        # 原场接回或同名地图已确认不可直达，交给任务层接续或单列跳过。
        raise
    except Exception as error:
        if not ctx.stop.is_set():
            incidents.signal(ctx,"exception",error=error)
        raise
    finally:
        ctx._opening_route=False
