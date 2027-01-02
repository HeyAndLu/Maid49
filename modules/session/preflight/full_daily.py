"""正式计划和可配置试跑共用的登录、窗口和领取记录核对。"""
from contextlib import contextmanager
from modules.session.launcher import city_entry
from modules.recovery import incidents, retrying
from modules.control import desktop
from modules.control.vision import position, vision
from modules.session.navigation import field
from modules.combat import duel
from modules.session.preflight import hot_update, arrival
from modules.daily_rewards import monthly
from modules.management.resources import receipts
from modules.recovery import menu_recovery
from modules.management.orchestration import run_history
from modules.management.orchestration import task_timing


def check_stop(stop):
    """在阶段之间检查 F9 和停止标志，防止切换控制器时漏掉短按或重复启动。"""
    if desktop.USER.GetAsyncKeyState(desktop.wc.VK_F9)&0x8001:
        from modules.control import session_guard
        session_guard.mark_f9(stop)
    if stop.is_set():
        raise desktop.Stopped("完整日常已停止，没有继续下一项")


def _handoff(stop,log,settings,task_key,pid,bound_game,original):
    """既有分身窗口只约束本次原窗。冷启动独立验一次性凭据，两者都不能越过正式预检。"""
    from modules.control import safety
    scene=getattr(stop,"_maid49_scene_window",None)
    opened=getattr(stop,"_maid49_opened",None)
    fresh=opened is not None
    if fresh:
        if (scene is not None or bound_game is None
                or (opened.pid,opened.hwnd,opened.size)!=(bound_game.pid,bound_game.hwnd,bound_game.size)):
            raise RuntimeError("冷启动交接与原窗口不一致，未转入已有窗口任务")
        expected=opened
        identity=getattr(stop,"_maid49_opened_identity",None)
    else:
        expected=bound_game or original or (scene[0] if scene else None)
        identity=scene[1] if scene else None
    if (scene is not None or fresh) and (not identity or identity[:2]!=(pid,expected.hwnd)
            or scene is not None and getattr(stop,"_maid49_window_identity",None) not in (None,identity)):
        raise RuntimeError("原游戏交接身份不一致，未继续")
    allow=settings.focus_game and not (task_key or "").startswith("vine")
    for attempt in range(retrying.MAX_RETRIES+1):
        check_stop(stop)
        try:
            game=desktop.locate_ready(stop,pid,restore=settings.focus_game,expected_game=expected)
            if expected is None:
                expected=game
            if identity is not None:
                if (game.size!=expected.size or safety.client(game,hash_file=False).identity!=identity):
                    raise RuntimeError("原游戏实例、文件或客户区已变化，未接管")
                # 长期等待沿用急停事件。只有本次启动器新交出的原窗和完整实例核验能替换上轮身份。
                stop._maid49_window_identity=identity
            if game!=expected:
                game=desktop.rebind_game(expected,game,stop,log,allow=allow)
            if original is not None or fresh and not settings.focus_game and game!=expected:
                game.verify()
            if fresh:
                stop._maid49_opened=stop._maid49_opened_identity=None
            return game,fresh
        except desktop.WindowMoved as error:
            # 只延续已绑定的同一窗口。禁止在重读中另选进程或借平移请求前台。
            from modules.recovery import clicks
            from modules.session.preflight import game_launcher
            if not attempt:
                clicks.channel_failed(error,log)
            delay=retrying.retry_delay(attempt+1)
            if expected is None or delay is None:
                raise
            game_launcher._wait_checked(stop,delay)
    raise RuntimeError("未能核实本次原游戏窗口")


@contextmanager
def _preflight_issues(history,log,stop):
    """预检早于任务分发。沿用本次记录的现场，在 managed 释放看护之前交公共层，绝不重跑。"""
    try:
        yield
    except desktop.Stopped:
        raise
    except Exception as error:
        if not stop.is_set():
            try:
                incidents.report(history,"exception",log,stop,error=error,frame=getattr(error,"frame",None),
                                 origin="modules/session/preflight/full_daily.py · prepare_game")
            except Exception:
                # 诊断自身不可用时仍须交还原故障和松键流程。
                history._feedback_warning=True
        raise


def _startup_progress(frame,page):
    """整个首屏和同帧补读共用版本、登录与资源检查，不能因右侧菜单仍在就忽略验证提示。"""
    progress=hot_update.check(page,allow_progress=True,frame=frame)
    if (page.has("验证码","扫码登录","尚未登录","请先登录","验证身份","登录验证","选择服务器")
            or any(t.text in ("登录","立即登录","重新登录","账号登录","登录账号") for t in page.labels)):
        raise vision.ManualNotice("出现登录或验证提示，已保留原页面，请本人处理")
    return progress


def _startup_view(frame,page,*,opening):
    """返回本帧的资源进度、是否交进城观察、是否已在城内。观察线索不签发输入许可。"""
    if page is None:
        return None,False,False
    progress=_startup_progress(frame,page)
    if progress is not None:
        return progress,True,False
    if field.login_menu(page) or opening and hot_update.compiling(page):
        return None,True,False
    if arrival.main_menu(frame,page) or arrival.has_alt(frame,page):
        return None,False,True
    if (not opening or page.blocking_notice() or page.has("待办事项","进入历练","日常营业",
            "暂停中","领取奖励","已获得")):
        return None,False,False
    # 分身先开游戏、后单独更新时没有本次启动凭据。原窗未认出业务页才补右栏和资源带。
    # 合并同帧全部风险提示，仍只由 hot_update 承认真实进度，单独的百分数不延长等待。
    view=vision.sections(frame,(vision.text_area((1780,245,1919,1040)),
                         position.expand((682,856,1238,1016))),base=page)
    progress=_startup_progress(frame,view)
    if progress is not None:
        return progress,True,False
    if field.title_blocked(view):
        return None,False,False
    loading=hot_update.compiling(view) or any(
        t.text.rstrip(".。…") in ("加载中","正在加载") for t in view.labels)
    return None,loading or field.title_hint(view),False


def prepare_game(stop,log,settings,wait,*,kinds,on_update=None,bound_game=None,expected_account=None,
           task_key="daily_plan",task_plan=None):
    """按本次设置和前台等待时限检查已打开的唯一游戏，返回供执行段复核的原窗口。

    stop 与后续任务共享急停和月卡标记。kinds 指定本轮账目。on_update 只接收进度。
    bound_game 和 expected_account 用来锁定计划衔接时的窗口与账号，不替代界面实读。
    task_key 和 task_plan 指向用户确认的原任务及清单，预检不能扩大该任务的领取或导航范围。
    """
    from modules.session.account import profiles as account_profiles, vault, switching
    if settings.switch_id:
        if task_key not in account_profiles.BOUND_JOBS:
            raise ValueError("账号绑定只用于今日计划和主动切换。")
        expected_account=vault.target(stop,settings,expected_account)
    def prepare(window):
        return _prepare_bound(stop,log,settings,wait,kinds=kinds,on_update=on_update,bound_game=window,
                              expected_account=expected_account,task_key=task_key,task_plan=task_plan)
    result=prepare(bound_game)
    if isinstance(result,switching.ReturnToTitle):
        if (result.owner==getattr(stop,"_maid49_rotation_first",None)
                and result.owner in getattr(stop,"_maid49_rotation_candidates",())):
            raise switching.PreferCurrent(result.game,result.owner)
        opened=switching.return_to_title(result,stop,log,settings,on_update)
        result=prepare(opened)
        if isinstance(result,switching.ReturnToTitle):
            raise RuntimeError("本轮已返回过标题页，不重复退出游戏。")
    if hasattr(stop,"_maid49_rotation_first"):
        stop._maid49_rotation_window=result
    return result


def _prepare_bound(stop,log,settings,wait,*,kinds,on_update,bound_game,expected_account,task_key,task_plan):
    """预检只交接本次实读的角色。原角色需要返回标题时，先退出输入看护，再复用正常关窗。"""
    from modules.session.account import switching
    # 仅按本次勾选判断是否涉及消费，不从历史领取记录推算新任务的权限。
    paid=bool(receipts.CHARGES.intersection(kinds))
    # 本人手动切回仅在首次交接前等候。收据核对和所有游戏输入仍在查看器确认只读后进行。
    manual=(stop,log,wait) if not settings.focus_game and bound_game is None else None
    with (desktop.exclusive(manual_start=manual) as original,
          run_history.managed("preflight",True,paid,on_update,log,stop) as (prefs,history),
          _preflight_issues(history,log,stop)):
        from modules.management.resources import energy_clock
        energy_clock.check_mode(settings.profile,prefs)
        energy_clock.verify_slot(energy_clock.mode(prefs),expected_account)
        history.stage("foreground")
        check_stop(stop)
        receipts.Ledger().require_clear(kinds,preflight=True)
        existing=desktop.game_pids()
        if not existing:
            raise RuntimeError("请先手动打开游戏并进入城市，再开始任务")
        if len(existing)!=1:
            raise RuntimeError("有多个游戏进程，未接管任何窗口")
        # 首次构造 RapidOCR 时看护线程曾 1219 毫秒得不到调度。先在已注册 F9、
        # 尚未取得游戏焦点和输入资格时完成这一进程仅一次的初始化，再从原窗口取新图。
        # 缺少独立急停时沿用原先的守护启动路径。绝不延长一秒看护线或重置急停。
        from modules.control import session_guard
        import time
        if not vision.reader.cache_info().currsize and session_guard.emergency_ready(stop):
            check_stop(stop)
            before_model=time.monotonic()
            log('正在载入本地识字模型，F9 可停止')
            vision.reader()
            check_stop(stop)
            log(f'识字引擎预载 {round((time.monotonic()-before_model)*1000)} 毫秒 · 尚未申请游戏焦点')
        # 不能把玩家新开的窗口当作原任务。一旦进程变化，只允许玩家重新发起。
        check_stop(stop)
        game,freshly_opened=_handoff(stop,log,settings,task_key,next(iter(existing)),bound_game,original)
        if existing!={game.pid}:
            raise RuntimeError("游戏进程已经变化，未继续原任务")
        check_stop(stop)
        if desktop.input_mismatch(game):
            raise RuntimeError("助手与游戏权限不匹配，未开始日常")
        if settings.focus_game and getattr(stop,"_maid49_manual",None) is None:
            game=desktop.fit_game(game,stop,prefs,log)
        ctx=desktop.Controller(game,stop,log,writable=True,timeout=hot_update.START_LIMIT)
        ctx.run_record=history
        history.bind_scene(ctx)
        ctx.preferences=prefs
        ctx.paid=paid
        ctx.task_id="preflight"
        # 保留业务名作只读判页排序。输入、授权和回执仍使用原预检任务身份。
        ctx.navigation_task=task_key
        from modules.management.orchestration import job_catalog
        # 接手对局、复苏、原地领奖等必须保留原现场，不能按菜单键离开。
        ctx._opening_menu=not job_catalog.needs_scene(task_key,settings)
        # 如果登录后直接弹出月卡，在领取页先复核原账号。识别不了编号则不代领。
        ctx.cycle_owner=expected_account
        ctx.auto_monthly=monthly.enabled(task_key,settings,task_plan)
        ctx.auto_focus=settings.focus_game
        switching.bind(ctx,settings)
        # 输入看护从申请焦点开始工作。刚拉起的原窗口可能在取得前台的第一帧就发生平移，
        # 让看护从此刻起按原进程、原句柄、原尺寸复核，不能等第一次截屏之后才允许补读。
        ctx._loading=freshly_opened
        if settings.focus_game:
            ctx.request_focus()
        ctx.focus(wait)
        game=ctx.game
        if settings.focus_game and on_update is not None:
            on_update("focused",game.hwnd)
        # 资源校验可能比整个日常更久。进城前就展示已验证窗口外的进度，不等日常第一步。
        if prefs.show_progress and on_update is not None:
            on_update("window",game)
        task_timing.mark("login_screen")
        # 先拦截本帧的更新和身份验证。仅明确的资源检查进度可以等待，绝不点确认或换进程。
        # 进入页面识别后再验一次控制器代次。核对期间移窗只补新证据，
        # 不重复执行首帧可能涉及月卡或教学的正常入口。
        before_read=ctx.delivered
        initial_tick=time.monotonic()
        first=duel.sample(ctx)
        sampled=time.monotonic()
        for attempt in range(retrying.MAX_RETRIES+1):
            if attempt:
                if not retrying.wait_retry(ctx,attempt,deadline=ctx.end,report=False):
                    raise RuntimeError("接管画面核实时限已到，未执行进城")
                first=retrying.observe(ctx)
            page=vision.recognized(first) if first is not None else None
            if attempt==0:
                scanned=time.monotonic()
                watch=getattr(ctx,'_watch',None)
                if getattr(getattr(watch,'clock',None),'peak_ms',None) is not None and not ctx.stop.is_set():
                    log(f'首屏取图 {round((sampled-initial_tick)*1000)} 毫秒 · 整页取字 {round((scanned-sampled)*1000)} 毫秒 · '
                        f'看护最大采样间隔 {watch.clock.peak_ms} 毫秒')
            signed=switching.at_entry(ctx,first,page)
            if signed is not None:
                first=signed
                page=vision.recognized(first)
                before_read=ctx.delivered
            progress,waiting,already_in=_startup_view(first,page,opening=ctx._opening_menu)
            ctx.check()
            if first is not None and (first is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch
                                      or ctx.focus_pending.is_set()):
                incidents.signal(ctx,"motion",frame=first)
                continue
            # 有启动线索就交原有加载观察。空帧仍用原额度补读，不拿上一帧的菜单拼当前页。
            if freshly_opened or waiting or already_in:
                break
            if page is not None and (not ctx._opening_menu or page.labels):
                break
            incidents.signal(ctx,"read",frame=first,attempt=attempt+1)
            if attempt==retrying.MAX_RETRIES:
                break
        else:
            raise retrying.FrameChanged("原窗位置持续变化，未使用旧画面进城")

        def wait_for_city(frame,progress):
            """只在尚未派发的开局调用。标题双帧、按前确认和已发送去重仍统一在进城控制器。"""
            if not ctx._opening_menu:
                raise RuntimeError("本次操作需要原游戏现场，未执行进城")
            if progress==hot_update.RECHECK:
                incidents.signal(ctx,"read",frame=frame)
            log("已核实游戏窗口，等待已登录开始页或城市场景")
            ctx._loading=True
            try:
                city_entry.return_to_city(ctx,dismiss=False,progress_seen=progress is not None,enter_task=task_key)
            finally:
                ctx._loading=False

        dispatched=(freshly_opened and not already_in) or page is None or waiting
        if dispatched:
            wait_for_city(first,progress)
        else:
            ctx._loading=False
        if ctx._opening_menu:
            # 自动核号由本轮偏好决定。部分免费任务没有概览档案，也应在换页前读原角标。
            if already_in or dispatched:
                # 城市界面已交接，定位和后续业务恢复使用普通的报错留图。
                history._private_login=False
            switching.prefer_current(ctx)
            initial_owner=None
            proof=None
            if energy_clock.mode(prefs)==energy_clock.AUTO:
                proof=energy_clock._AccountRead()
                initial_owner=energy_clock.identify(ctx,corner_only=True,evidence=proof)
                if (initial_owner and expected_account not in (None,initial_owner)
                        and (not vars(ctx).get("_switch_choice") or vars(ctx).get("_login_done"))):
                    incidents.signal(ctx,"uid",text_only=True)
                    if settings.switch_id:
                        raise vision.ManualNotice("当前 UID 与所选角色不同，未执行日常。")
                    raise RuntimeError("启动原窗账号与计划归属不符")
                if initial_owner:
                    # 后续若遇到换日卡，月卡专用核验也须对照已经实读的归属。
                    ctx.cycle_owner=initial_owner
                    proof=None
                elif (not dispatched and not already_in and proof.seen is None and not proof.disputed
                        and not ctx.claim_attempted and ctx.delivered==before_read):
                    # 角标小框观察期间标题可能才到。只补一张新图，不能拿无编号本身当进城依据。
                    # 保留原来的待办核号标记和冲突证据，不再从头读一轮角标。
                    late=retrying.observe(ctx)
                    if late is not None:
                        progress,waiting,_=_startup_view(late,vision.recognized(late),opening=True)
                        ctx.check()
                        if (waiting and late is ctx._frame and ctx.frame_epoch==ctx.focus_epoch
                                and not ctx.focus_pending.is_set()):
                            wait_for_city(late,progress)
            # 从当前画面回主菜单只作功能交接。左下角仍不清楚时，交原待办核实。
            stage={"hero":settings.method_stage,"hero_preview":settings.method_stage,
                   "books":settings.material_stage,"book_preview":settings.material_stage,
                   "gear":settings.gear_stage,"gear_preview":settings.gear_stage,
                   "case_preview":settings.case_stage,"case_run":settings.case_stage,
                   "repeat":settings.repeat_stage}.get(task_key)
            # 原房优先并且逐帧判断。首帧缺字时与主菜单共用同一观察时限，未确认退层前不给 Esc。
            continuing=task_key=="hotel" and settings.hotel_continue and settings.profile==energy_clock.AUTO
            ctx.keep_weekly=task_key=="hotel" and settings.hotel_weekly and settings.profile==energy_clock.AUTO
            opening=menu_recovery.to_menu(ctx,stage=stage,opening=True,keep_hotel=continuing)
            local_choice=opening is menu_recovery.KEPT_HOTEL
            if local_choice and not initial_owner:
                incidents.signal(ctx,"uid_blank")
                raise RuntimeError("续订原页未核准当前号，保留原房现场")
            if not opening:
                incidents.signal(ctx,"back",expected="主菜单")
                raise RuntimeError("接管时尚未确认主菜单，未交接任务")
            if vars(ctx).get("_uid_needs_agenda"):
                initial_owner=energy_clock.identify(ctx,warmup=True,startup=True,evidence=proof)
                if not initial_owner:
                    raise energy_clock.AccountUnreadable("左下角和待办均未读清当前账号")
                ctx.cycle_owner=initial_owner
            moving=switching.handover(ctx,initial_owner)
            if moving is not None:
                return moving
            # 只留下同轮匿名归属。
            proof=None
            log("已核实原窗旅馆现场，交同号续玩检查" if local_choice else "已核实游戏主菜单，准备交给本次任务")
        ctx.check()
        if game!=ctx.game:
            game=ctx.game
            if prefs.show_progress and on_update is not None:
                on_update("window",game)
        if expected_account is not None:
            # 校验等待计划原档案，不从历史体力恢复账号。
            # 仅待机时玩家手动插入的免费行程刷新允许复核白底棋盘。月卡和其他预检不获得该能力。
            ctx._travel_preflight=(task_key=="travel_read" and not paid and not ctx.auto_monthly and task_plan is None)
            try:
                # 等待恢复、周本后续跑的日常也必须按原账号核对。周本本身仍从原入口接手。
                probe=task_key in ("daily_plan","energy_read") and "case_run" not in kinds
                owner=energy_clock.identify(ctx,warmup=True,startup=probe)
                if owner is None and probe:
                    incidents.signal(ctx,"uid_blank")
                    raise energy_clock.AccountUnreadable("多次核对仍未读清账号编号")
                if owner!=expected_account:
                    incidents.signal(ctx,"uid" if owner else "uid_blank")
                    if settings.switch_id and owner:
                        raise vision.ManualNotice("当前 UID 与所选角色不同，未执行日常。")
                    raise RuntimeError("重新进入后账号不符或无法核对，未领取或消费")
            finally:
                ctx._travel_preflight=False
            if settings.switch_id:
                stop._maid49_switch_verified=settings.switch_id
                history._private_login=False
            if ctx.auto_monthly:
                ctx.guard_login_reward()
        # 核号及换日交接也可能使控制器更新原窗位置。只通知变化，不重走核号、领取或导航。
        ctx.check()
        if game!=ctx.game and prefs.show_progress and on_update is not None:
            on_update("window",ctx.game)
        return ctx.game
