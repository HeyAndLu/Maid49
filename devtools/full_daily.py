"""正式计划和可配置试跑共用的登录、窗口和领取记录核对。"""
import desktop
import vision
from devtools import duel,hot_update,monthly,receipts,recovery,run_history,task_timing


def _alive(stop):
    """在阶段之间检查 F9 和停止标志，防止切换控制器时漏掉短按或重复启动。"""
    if desktop.USER.GetAsyncKeyState(desktop.wc.VK_F9)&0x8001:
        from devtools import session_guard
        session_guard.mark_f9(stop)
    if stop.is_set():
        raise desktop.Stopped("完整日常已停止，没有继续下一项")


def _start(stop,log,settings,wait,*,kinds,on_update=None,bound_game=None,expected_account=None,
           task_key="daily_plan",task_plan=None):
    """按本次设置和前台等待时限检查已打开的唯一游戏，返回供执行段复核的原窗口。

    stop 与后续任务共享急停和月卡标记。kinds 指定本轮账目。on_update 只接收进度。
    bound_game 和 expected_account 用来锁定计划衔接时的窗口与账号，不替代界面实读。
    task_key 和 task_plan 指向用户确认的原任务及清单，预检不能扩大该任务的领取或导航范围。
    """
    # 启动检查独立记账。未处理的旧收据必须在申请焦点及任何游戏输入之前拦下。
    paid=bool(receipts.CHARGES.intersection(kinds))
    with desktop.exclusive(),run_history.managed("preflight",True,paid,on_update,log,stop) as (prefs,history):
        history.stage("foreground")
        _alive(stop)
        receipts.Ledger().require_clear(kinds,preflight=True)
        existing=desktop.game_pids()
        if not existing:
            raise RuntimeError("请先手动打开游戏并进入城市，再开始任务")
        if len(existing)!=1:
            raise RuntimeError("有多个游戏进程，未接管任何窗口")
        # 不能把玩家新开的窗口当作原任务。一旦进程变化，只允许玩家重新发起。
        _alive(stop)
        game=desktop.locate(restore=settings.focus_game,stop=stop,expected_pid=next(iter(existing)),expected_game=bound_game)
        freshly_opened=bound_game is not None and getattr(stop,"_maid49_opened",None)==bound_game
        if freshly_opened:
            # 只在启动器交接到第一帧之间允许原客户区平移。进程创建时刻、文件、窗口句柄
            # 和尺寸必须全部吻合，其他执行段仍严格按原快照检查，不能借位置变化换绑游戏。
            from devtools import safety
            if (game.size!=bound_game.size or (not settings.focus_game and game!=bound_game)
                    or safety.client(game,hash_file=False).identity!=getattr(stop,"_maid49_opened_identity",None)):
                raise RuntimeError("启动交接时游戏实例或客户区已变化，未接管")
            stop._maid49_opened=None
            stop._maid49_opened_identity=None
        elif bound_game is not None and bound_game!=game:
            raise RuntimeError("本次绑定的游戏已变，未登录或操作")
        if existing!={game.pid}:
            raise RuntimeError("游戏进程已经变化，未继续原任务")
        _alive(stop)
        if desktop.input_mismatch(game):
            raise RuntimeError("助手与游戏权限不匹配，未开始日常")
        if settings.focus_game and getattr(stop,"_maid49_manual",None) is None:
            game=desktop.fit_game(game,stop,prefs,log)
        ctx=desktop.Controller(game,stop,log,writable=True,timeout=hot_update.START_LIMIT)
        ctx.run_record=history
        ctx.preferences=prefs
        ctx.paid=paid
        ctx.task_id="preflight"
        # 如果登录后直接弹出月卡，在领取页先复核原账号。识别不了编号则不代领。
        ctx.cycle_owner=expected_account
        ctx.auto_monthly=monthly.enabled(task_key,settings,task_plan)
        ctx.auto_focus=settings.focus_game
        # 输入看护从申请焦点开始工作。刚拉起的原窗口可能在取得前台的第一帧就发生平移，
        # 让看护从此刻起按原进程、原句柄、原尺寸复核，不能等第一次截屏之后才允许补读。
        ctx._loading=freshly_opened
        if settings.focus_game:
            ctx.request_focus()
        ctx.focus(wait)
        if settings.focus_game and on_update is not None:
            on_update("focused",game.hwnd)
        # 资源校验可能比整个日常更久。进城前就展示已验证窗口外的进度，不等日常第一步。
        if prefs.show_progress and on_update is not None:
            on_update("window",game)
        task_timing.mark("login_screen")
        # 先拦截本帧的更新和身份验证。仅明确的资源检查进度可以等待，绝不点确认或换进程。
        first=duel.sample(ctx)
        page=vision.scan(first) if first is not None else None
        progress=hot_update.check(page,allow_progress=True) if page is not None else None
        # 只有本轮官方入口刚拉起的同一窗口可能还在片头。这个标记只使用一次，
        # 未识别的片头允许等候，仍需由恢复流程独立核准已登录开始页后才可输入。
        if freshly_opened or page is None or progress is not None or page.at_start():
            log("已核实游戏窗口，等待已登录开始页或城市场景")
            ctx._loading=True
            recovery.return_to_city(ctx,dismiss=False)
            log("已连续核实两帧城市场景")
        ctx._loading=False
        ctx.check()
        if game!=ctx.game:
            game=ctx.game
            if prefs.show_progress and on_update is not None:
                on_update("window",game)
        if expected_account is not None:
            from contextlib import closing
            from devtools import energy_clock
            # 仅待机时玩家手动插入的免费行程刷新允许复核白底棋盘。月卡和其他预检不获得该能力。
            ctx._travel_preflight=(task_key=="travel_read" and not paid and not ctx.auto_monthly and task_plan is None)
            try:
                with closing(energy_clock.Book()) as book:
                    if energy_clock.identify(ctx,book,warmup=True)!=expected_account:
                        raise RuntimeError("重新进入后账号不符或无法核对，未领取或消费")
            finally:
                ctx._travel_preflight=False
            if ctx.auto_monthly:
                ctx.guard_login_reward()
        # 含普通副本时提前定位待办。周本优先时仍从主城或菜单开始。
        if task_key=="daily_plan" and paid and "repeat" in kinds and "case_run" not in kinds:
            from devtools import chores
            latest=vision.recent(ctx)
            if latest and isinstance(latest[1],vision.Page):
                chores.prepare_account_page(ctx,latest[1])
            ctx.check()
        return game
