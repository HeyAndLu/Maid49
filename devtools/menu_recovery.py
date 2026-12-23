"""仅在原地重读已失败时分层返回主菜单。恢复同一个入口，不重放已送达的业务动作。"""
import time

import vision


# 每次任务最多两轮主菜单纠错。每次最多经过活动详情、列表、动向、城市等六层，防止来回切页。
LIMIT=2
MAX_BACK=6
# 只取国服 1080p 已有导航的页名、交互、菜单、提示、地图与战斗目标区。账号和聊天不参与。
_ZONES=((44,13,340,206),(42,209,410,327),(1360,15,1814,132),(472,430,649,520),
        (365,546,870,648),(627,337,1355,716),(1350,728,1854,1043),(711,897,1269,1031))
# 当前步骤尚有未决效果时不自动退层。此前已结清的操作由本轮账本及执行记录共同证明，不清除领取历史。
_PENDING=("_payment","cost_token","_reward_quote","_reward_delivery","_reward_result","_reward_success",
          "_monthly","_again","_dungeon_entry","_tier_choice","_combat","_brewing","_coffee_choice",
          "coffee_ticket","_stage_reward","_account_move","_map_pending","_hand_step","_vine_turn_target",
          "_pass_claim","_pass_turn","_pass_receipt","_pass_notice","_daily_row","_coffee_recovery","_return_intent","_coffee_ending")


class Unreadable(RuntimeError):
    """导航层已完成原地多次观察，仍无法确认目标。只有显式包住的无消费导航段可接此异常。"""


_RESULT_ACTIONS=frozenset(("coffee_end","coffee_report","coffee_failure","coffee_shop_exit",
                           "vine_result","vine_finish","vine_report","vine_skip","vine_exit","vine_leave_offer",
                           "case_exit"))


def returning(ctx):
    """只认本轮明确交给 try_exit、还没有按下且没有换帧的动作，不能把普通领取当成退出。"""
    mark=vars(ctx).get("_return_intent")
    return bool(mark and ctx.phase in _RESULT_ACTIONS and mark[0] is ctx._frame and mark[1]==ctx.phase
                and mark[2]==ctx.frame_epoch==ctx.focus_epoch and mark[3]==ctx.delivered)


def try_exit(ctx,point):
    """只发送一次已验明的退出或展示页按钮。仅临按落空返回假，由原场景重新辨页，绝不在这里重放坐标。"""
    from devtools import screen_guard
    ctx.check()
    if ctx.phase not in _RESULT_ACTIONS or ctx._committing or vars(ctx).get("_return_intent"):
        raise RuntimeError("当前步骤不允许按结算返回按钮")
    before=ctx.delivered
    ctx._return_intent=(ctx._frame,ctx.phase,ctx.frame_epoch,before)
    try:
        ctx.click(*point)
    except (screen_guard.FrameUnclear,screen_guard.NavChanged,vision.TimedOverlay,vision.FrameChanged):
        ctx.check()
        if (ctx.delivered!=before or ctx._committing or ctx._watch is None or ctx._watch.held is None
                or ctx._watch.held.active or ctx.focus_pending.is_set()):
            raise
        return False
    finally:
        ctx._return_intent=None
    if ctx.delivered!=before+1:
        raise RuntimeError("未核实返回按钮的发送结果，未重复操作")
    return True


def _ready(ctx):
    """核实仍属于本次控制器、未持键、无在途操作；只提供观察和返回资格，绝不授权领取或开局。"""
    state=vars(ctx)
    watch=state.get("_watch")
    record=state.get("run_record")
    ledger=state.get("ledger")
    return bool(ctx.writable and not ctx.stop.is_set() and watch is not None and watch.held is not None
                and not watch.held.active and not ctx._committing and not ctx.focus_pending.is_set()
                and not state.get("_account_pages") and not state.get("_reconnecting")
                and not state.get("_reward_opened") and not state.get("case_started")
                and not state.get("vine_focus") and not state.get("vine_focus_requested")
                and record is not None and not record.pending
                and (ledger is None or not ledger.pending())
                and (ledger is not None or not ctx.claim_attempted)
                and all(state.get(k) is None for k in _PENDING))


def _scope(ctx):
    """冻结窗口、任务、进度与本轮账号。允许导航产生新帧，禁止入场、换号或扣费后再用原入口。"""
    state=vars(ctx)
    session=state.get("energy_session")
    ledger=state.get("ledger")
    return (ctx.game.hwnd,ctx.game.pid,ctx.task_id,id(ctx.run_record),id(ledger),id(session),
            getattr(ledger,"owner",None),getattr(session,"key",None),getattr(session,"completed",None),
            state.get("last_dungeon"),state.get("party_stage"),state.get("_sent"),ctx.claim_attempted,
            state.get("stabilizers_used",0),state.get("_replay_stage"))


def _layer(frame,stage,seek):
    """输入当前帧、同一副本名和战后标志，返回已辨明的页面类别。未知页、弹窗、战斗均无按键资格。"""
    from devtools import beacon,energy,field,gear,panels,supplies,tiers
    world=vision.exploration(frame)
    page=vision.sections(frame,_ZONES,world).check_update()
    if not seek:
        from devtools import chores
        if chores.mail_hint(page):
            # 返回也要求同一组邮箱锚点。不能让正文触发通用导航，亦不能拿背景邮箱关闭其他弹窗。
            inbox=chores._safe(chores.mail_page(frame,expected=True))
            return "邮件" if inbox.local_mail() and field.target(inbox,"mail_back",frame) else None
    # 只接续已有的离店询问。它和局内弃单同名，必须先验明正文及两个按钮，不能再按一次 Esc。
    if not seek and page.has("结束经营","是否退出咖啡工坊"):
        from devtools import coffee_targets
        if coffee_targets.shop_exit(frame):
            return "工坊离店确认"
        return None
    if page.blocking_notice() or page.battle_objective() or page.has("是否","确认","取消","暂停","放弃","重新挑战","挑战失败",
            "历练成功","战斗失败","战斗结算","退出战斗","点击空白","已获得","交谈","对话","重新登录",
            "正在加载","进入战斗","领取行程","选择奖励","结束经营","开始制作中","接手对局","继续对局"):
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
    if not seek and page.only(("待办事项",),(65,20,245,65)):
        energy.navigation(page).safe()
        energy.check_agenda_panel(frame)
        header=vision.fixed_page(frame,(panels.TODO[:4],(86,64,279,106)))
        if header.only(("待办事项",),(65,20,245,65)) and not page.has("领取奖励","进入历练","已获得"):
            tab=page.only(("历练","城中漫游","作战范式","假想实验","希尔伯特旅馆"),(65,66,275,125))
            if tab:
                return "待办"
        return None
    if not seek and page.only(("侦探行令",),(99,25,219,65)):
        from devtools import passbook
        full=vision.sections(frame,passbook.PASS_AREAS)
        return "行令" if passbook.returnable(full,frame) else None
    # 规则层是居中浮窗，按空白画面筛选之前核对标题和整段说明，不能把下面的列表当作返回层。
    if not seek and not world and (page.has("咖啡工坊","规则说明") or
            vision.fixed_page(frame,((593,302,818,375),)).has("咖啡工坊规则说明")):
        details=vision.recognized(frame).check_update()
        if details.has("咖啡工坊规则说明"):
            if (not details.blocking_notice() and not details.has("领取","放弃","支付","退出经营","重新挑战")
                    and field.target(details,"coffee_info_back",frame)):
                return "工坊规则"
            return None
    if not vision.clear_frame(frame):
        return None
    if not seek and not world and not page.main_menu():
        # 工坊退出回到室内时没有跳跃和召唤马匹。只接纳右侧完整室内快捷栏，不用外景键位猜页面。
        from devtools import affairs
        indoor=affairs._counter_shortcuts(vision.sections(frame,((1768,49,1907,162),(1707,874,1907,1065))),frame)
        if indoor.indoors():
            page=vision.Page(page.labels+indoor.labels).safe()
            if not page.has("领取","消耗","暂停","战斗中","挑战中","退出经营","结算") and not page.dialog():
                return "室内探索"
            return None
    if world:
        page.safe()
        if seek and (page.has("开启历练","交谈","对话","暂停","历练成功","消耗","是否")
                     or len(beacon.page_pairs(frame))>1):
            return None
        if not page.world() or page.has("消耗","战斗中","挑战中","进入历练","放弃","领取"):
            if seek and page.has("领取奖励") and beacon.interaction(frame):
                return "原奖励"
            return None
        # 迟到交互优先交回本场寻奖。仅靠疑似键帽不得用 Esc 误关正在展开的领奖页。
        if seek:
            if beacon.interaction(frame):
                return "原奖励"
            if beacon._possible_reward(frame) or page.has("进入历练"):
                return None
        if field.target(page,"menu",frame) and not page.main_menu():
            return "探索"
        return None
    if page.main_menu() and page.safe().main_menu() and not page.has("领取奖励","进入历练"):
        return "主菜单"
    if seek:
        return None
    # 其他列表只在明确读到定位标题时扩大同一页的识别。已有对局、商品、通用弹窗均不借用返回资格。
    if not page.heading("设置","图像","战斗","城中动向","万能事务","邮件","雀鸟邮政","邮件箱","收件箱","侦探行令","阶段计划",
                        "城市地产","咖啡工坊","日常营业","峰值营业","红藤秘弈","红藤秘奔","关卡选择","相关活动地点"):
        return None
    full=vision.recognized(frame).check_update()
    if full.has("咖啡工坊","峰值营业"):
        import barista
        full=barista.menu_page(full,frame)
    if full.blocking_notice() or full.has("是否","确认","取消","放弃","已获得","暂停","领取奖励","进入历练",
                                         "挑战失败","点击空白","重新挑战","退出登录","继续对局","结束经营"):
        return None
    if full.only(("侦探行令",),(99,25,219,65)):
        from devtools import passbook
        return "行令" if passbook.returnable(full,frame) else None
    if full.only(("阶段计划",),(90,30,235,100)):
        from devtools import stages
        return "阶段" if stages.read(full,frame) else None
    if full.local_mail():
        from devtools import chores
        inbox=chores._safe(chores.mail_page(frame,full,expected=True))
        return "邮件" if field.target(inbox,"mail_back",frame) else None
    if full.only(("城市地产",),(90,28,243,102)):
        from devtools import estate
        return "地产" if estate.read(full,frame) else None
    if full.safe().graphics() or panels._simple_settings(frame):
        return "设置"
    for action,title in (("hub_back","城中动向"),("affairs_back","万能事务"),("affairs_map_back","活动地图"),
                         ("coffee_back","咖啡列表"),("vine_room_back","包厢列表"),("vine_lobby_back","红藤大厅")):
        if field.target(full,action,frame):
            return title
    return None


def _observe(frame,stage,seek):
    """只把过渡轮廓和正在漂移的交互视为缺帧，明确的费用、本人验证或其他运行错误继续上抛。"""
    from devtools import beacon
    try:
        return _layer(frame,stage,seek)
    except (beacon.PromptDrift,vision.TimedOverlay):
        return None


def verify_escape(ctx,frame,*,fresh):
    """由看护在准备和按下前分别调用，只为本次原窗口同一层的 Esc 返回真。"""
    mark=vars(ctx).get("_menu_escape")
    if (not mark or ctx.phase!="menu_return" or not _ready(ctx) or ctx._frame is not mark[0]
            or ctx.focus_epoch!=mark[1] or ctx.frame_epoch!=mark[1] or ctx.delivered!=mark[2]
            or _scope(ctx)!=mark[3] or mark[4] in (None,"主菜单","原奖励","工坊离店确认")):
        return False
    return (_observe(frame,mark[5],mark[6])==mark[4] if fresh else frame is mark[0])


def to_menu(ctx,*,stage=None,seek=False,mail_only=False):
    """从已知页面逐层退回。到主菜单返回真，途中找回本场奖励返回假。一次任务共享两次上限。"""
    from devtools import feedback,screen_guard,panels
    ctx.check()
    if not _ready(ctx):
        raise RuntimeError("当前有在途操作或未核实的状态，未执行主菜单纠错")
    count=getattr(ctx.stop,"_maid49_menu_returns",0)
    started=False
    origin=_scope(ctx)
    phase=ctx.phase
    seen=set()
    changes=0
    try:
        ctx.phase="menu_return"
        # 六次退层后仍需一次到达核验。额外次数只供真正未按下时重新定位，不增加返回层数。
        for _ in range(MAX_BACK+1+vision.MAX_RETRIES):
            ctx.check()
            if not _ready(ctx) or _scope(ctx)!=origin:
                raise RuntimeError("主菜单纠错时原窗口、任务或账目已变，未继续")
            def changed(frame):
                """只接受与已退出页面不同的新层。原页滞留仅等待，不连按 Esc。"""
                layer=_observe(frame,stage,seek)
                return layer if layer not in seen else None
            layer=vision.steady_value(ctx,changed)
            if layer is None or not _ready(ctx) or _scope(ctx)!=origin:
                raise RuntimeError("主菜单纠错未确认可返回的页面，未继续按 Esc")
            # 邮件交接只可退出已确认的收件箱。若原 Esc 已让游戏回城，不再多按一次打开菜单。
            if mail_only and layer not in ("邮件","探索","主菜单"):
                raise RuntimeError("当前已离开邮箱，未向其他页面发送返回")
            if layer=="原奖励":
                return False
            # 原地找回 F 不占菜单次数。只有确定要退层或已经回到菜单，才占用这一趟的恢复机会。
            if not started:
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
                if not seek and session and session.key:
                    from devtools import energy_clock
                    owner=session.key
                    if session.profile==energy_clock.AUTO and session.verify_account(ctx)!=owner:
                        raise RuntimeError("返回主菜单后原账号未通过核对")
                if not _ready(ctx) or _scope(ctx)!=origin:
                    raise RuntimeError("主菜单纠错时任务状态发生变化，未接续")
                feedback.detail(ctx,"menu_ready")
                ctx.log("已核实邮箱返回，继续下一项" if mail_only else "已核实主菜单，重新尝试当前未完成项")
                return True
            if len(seen)>=MAX_BACK:
                break
            if layer=="工坊离店确认":
                from devtools import coffee_targets
                seen.add(layer)
                coffee_targets.return_city(ctx)
                ctx.phase="menu_return"
                continue
            sent=ctx.delivered
            ctx._menu_escape=(ctx._frame,ctx.focus_epoch,sent,origin,layer,stage,seek)
            try:
                ctx.key("esc",.075)
            except screen_guard.NavChanged:
                # 恰在临按时换页只废弃这一层的证据，已发过的动作不能再按。
                if ctx.delivered==sent:
                    changes+=1
                    if not vision.wait_retry(ctx,changes):
                        raise RuntimeError("主菜单纠错临按时页面持续变化，未继续") from None
                    continue
            finally:
                ctx._menu_escape=None
            if ctx.delivered!=sent+1:
                raise RuntimeError("主菜单纠错未能确认本次按键，未重复操作")
            seen.add(layer)
            changes=0
            feedback.detail(ctx,"menu_back")
            ctx.wait(.22)
            if layer=="咖啡列表":
                # 沿用仅识别“是否退出咖啡工坊”的已有流程，不能确认结束经营或退出正在制作的订单。
                from devtools import coffee_targets
                coffee_targets.return_city(ctx)
                ctx.phase="menu_return"
            elif layer=="红藤大厅":
                # 大厅回城实测约二十秒，按活动原有两分钟的加载时限只观察，不重发退出。
                from devtools import affairs
                until=time.monotonic()+120
                while time.monotonic()<until:
                    ctx.wait(.35)
                    frame=vision.observe(ctx)
                    if frame is not None and (vision.exploration(frame) or vision.fixed_page(frame,panels.BOXES["agenda"][:3]).main_menu()
                            or affairs._counter_shortcuts(vision.sections(frame,((1768,49,1907,162),(1707,874,1907,1065))),frame).indoors()):
                        break
        raise RuntimeError("主菜单纠错达到返回层数上限，未继续按 Esc")
    finally:
        ctx._menu_escape=None
        ctx.phase=phase


def route(ctx,operation,*,stage=None):
    """只重试显式登记的导航片段 operation，沿用原参数和控制器。战斗、结算与整单执行不得作为回调。"""
    if vars(ctx).get("_opening_route") or vars(ctx).get("run_record") is None:
        return operation()
    phase=ctx.phase
    origin=_scope(ctx)
    ctx._opening_route=True
    try:
        for _ in range(LIMIT+1):
            ctx.check()
            try:
                return operation()
            except Unreadable as error:
                ctx.check()
                if _scope(ctx)!=origin or not _ready(ctx):
                    raise
                if getattr(ctx.stop,"_maid49_menu_returns",0)>=LIMIT:
                    from devtools import feedback
                    feedback.detail(ctx,"menu_limit")
                    raise RuntimeError(f"已从主菜单纠错两次，仍未完成当前项 · {error}") from error
                ctx.log("原地多次识别仍未确认入口，正尝试返回主菜单")
                to_menu(ctx,stage=stage)
                # 保持本轮真实账号、已完成数、目标和剩余额度。绝不调用任务调度器或新建支付会话。
                if _scope(ctx)!=origin or not _ready(ctx):
                    raise RuntimeError("返回主菜单后原任务状态已经变化，未重新执行") from error
                ctx.phase=phase
        raise RuntimeError("已从主菜单纠错两次，仍未完成当前项")
    finally:
        ctx._opening_route=False
