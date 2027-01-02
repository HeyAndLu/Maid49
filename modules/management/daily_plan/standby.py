"""只在本次打开助手期间保留的长期运行安排。待机不采集画面，不注册系统计划任务。"""
from __future__ import annotations
import win32event
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, time as day_time, timedelta
import time

from modules.control import desktop
from modules.management.daily_plan import daily_plan as dp
from modules.management.resources import energy_clock as ec
from modules.session.preflight import full_daily
from modules.session.preflight import game_launcher
from modules.combat import profiles
from modules.management.resources import receipts
from modules.management.daily_plan import routine_cycle
from modules.management.orchestration import live_messages, run_history
from modules.control import session_guard
from modules.weekly import weekly_plan
from modules import registry


@dataclass(frozen=True,slots=True,repr=False)
class Wait:
    """保存玩家确认的跨日计划与当日已核实结果。只在内存中保留，换日不沿用余项或用药授权。"""
    binding:game_launcher.Binding
    template:dp.Plan
    settings:object
    style:profiles.Battle
    outcome:routine_cycle.Outcome
    due:int
    reset:int
    created:int
    # 随本轮确认有效，关闭助手或取消长期计划即失效，不写入配置文件。
    finish_stuck:bool=False

    def description(self):
        """给出国服时区的下次启动时间和原因，供待机期间展示。"""
        when=datetime.fromtimestamp(self.due,ec.ZONE).strftime("%m-%d %H:%M")
        reason="新一天" if self.due==self.reset else f"体力到 {self.outcome.target}"
        return f"{when} 再开 · {reason}"

    def next_order(self,now):
        """返回同日余项或跨日完整计划，第三项是首次确认的游戏日。错过整天、校时回退均停止。"""
        day=ec.day(now)
        if now<self.due or now<self.created:
            raise RuntimeError("时间尚未到达或系统时钟改变，未启动游戏")
        if day==self.outcome.day+timedelta(days=1):
            return self.template,None,day
        if day==self.outcome.day and self.outcome.remaining_plan and self.due<self.reset:
            return self.outcome.remaining_plan,day,day
        raise RuntimeError("已错过本轮日期，请重新确认计划")


def _queued(binding,template,settings,style,outcome,*,after_manual=False,finish_stuck=False):
    """用同号回执计算下次启动。after_manual 表示刚插入手动任务，可重新安排已到体力线的余项。"""
    now=int(time.time())
    if (not outcome.account or outcome.day!=ec.day(now) or settings.profile not in ec.TRACKED
            or settings.required_profile is not None or not settings.focus_game):
        raise RuntimeError("账号、游戏日或启动设置不符，未安排自动启动")
    ec.verify_slot(settings.profile,outcome.account)
    reset=int(datetime.combine(outcome.day+timedelta(days=1),day_time(4),tzinfo=ec.ZONE).timestamp())
    due=reset
    if outcome.remaining_plan is not None:
        r=outcome.reading
        if (not isinstance(r,ec.Reading) or r.pending or r.stamp>now or ec.day(r.stamp)!=outcome.day
                or not 0<outcome.target<=ec.MAX_ENERGY
                or not outcome.remaining_plan.cases and outcome.target!=outcome.remaining_plan.next_target
                or outcome.remaining_plan.stabilizers or outcome.remaining_plan.travel!="off"):
            raise RuntimeError("缺少可靠的同号体力记录或续跑安排，未进入等待")
        # 本轮有余项且实读已经足够，通常是奖励失效或任务未进入。避免反复关启游戏。
        if r.value>=outcome.target and not after_manual:
            raise RuntimeError("体力已足够但仍有未完成任务，请核对记录")
        # 手动任务期间体力可能已回够。只重新安排待机，不在手动操作后直接接管前台。
        # 给关窗和玩家取消留一分钟。正式续跑仍会核对账号、余项和游戏实读余额。
        due=min(reset,max(now+60,r.window(outcome.target)[1]))
    # 等待只继承已经验证的游戏归属。下一次自动唤醒不继承一次性切换登录记录的权限。
    if settings.switch_id:
        settings=replace(settings,switch_id="")
    return Wait(binding,replace(template,stabilizers=0),settings,style,outcome,due,reset,now,finish_stuck)


def _clear(account):
    """核对本次交接的自动账号和数据来源。只有本轮正常返回、身份明确时才允许安排关窗。"""
    if ec.owner_mode(account) is None:
        raise RuntimeError("没有确认当前档案，保留游戏窗口")
    # 这里只检查记录类型。重新启动前另与本次保存的方式比对。
    from modules.management.resources import state_paths
    state_paths.confirm_source()


def _windows_gone(game):
    """只接受原窗口确实销毁且同进程没有其他可见窗口。最小化、隐藏和确认弹窗都不算已退出。"""
    if desktop.gui.IsWindow(game.hwnd):
        return False
    visible=[]
    def inspect(hwnd,unused):
        """枚举顶层窗口，记录同一进程的可见窗口，不向桌面或游戏发送输入。"""
        if (desktop.gui.IsWindowVisible(hwnd)
                and desktop.win32process.GetWindowThreadProcessId(hwnd)[1]==game.pid):
            visible.append(hwnd)
        return True
    desktop.gui.EnumWindows(inspect,None)
    return not visible and not desktop.gui.IsWindow(game.hwnd)


def _finish_stuck(binding,game,handle,account,since,stop,log):
    """窗口已连续消失两分钟才可进入。按持有的进程句柄复核原实例，最多结束一次，绝不波及启动器。"""
    game_launcher.verify(binding,stop)
    birth=session_guard.creation_time(handle)
    if (game_launcher._image(game.pid)!=(binding.client,birth) or not _windows_gone(game)
            or time.monotonic()-since<=STUCK_SECONDS or desktop.game_pids()!={game.pid}):
        raise RuntimeError("关窗后的游戏身份或画面有变化，未强制结束")
    _clear(account)
    # 只在最后一刻申请原游戏的结束权限，正常等待只保留不可继承的查询句柄。
    rights=desktop.wc.PROCESS_TERMINATE|desktop.wc.PROCESS_QUERY_LIMITED_INFORMATION
    target=desktop.win32api.OpenProcess(rights,False,game.pid)
    try:
        if (session_guard.creation_time(target)!=birth or not session_guard.unlocked()
                or not _windows_gone(game) or desktop.game_pids()!={game.pid}):
            raise RuntimeError("退出前核对未通过，不处理其他进程")
        # 只在玩家空闲时实施本轮已确认的动作。F9、取消任务或启动器退出均优先。
        stamp=game_launcher._idle(starting=True)
        _clear(account)
        if not _running(handle):
            return
        if (not _windows_gone(game) or desktop.game_pids()!={game.pid} or not session_guard.unlocked()
                or game_launcher._idle()!=stamp):
            raise RuntimeError("出现新窗口、输入或锁屏，已取消强制结束")
        game_launcher._check(stop)
        # ERROR_PROCESS_ABORTED (1067) 表示非正常退出，不能让外部调用方把它当作正常保存成功。
        from modules.session.lifecycle import client_exit
        if not client_exit.terminate_once(target,(binding.client,birth)):
            if _running(handle):
                raise RuntimeError("未能结束原游戏进程，请本人查看")
            return
        log("已请求结束残留游戏，正在核实退出")
    finally:
        target.Close()


def _running(handle):
    """以原生句柄查询退出信号。错误不能被解释为已退出，不能仅凭进程号判断。"""
    state=win32event.WaitForSingleObject(handle,0)
    if state not in (win32event.WAIT_TIMEOUT,win32event.WAIT_OBJECT_0):
        raise RuntimeError("无法核对游戏退出状态")
    return state==win32event.WAIT_TIMEOUT


# 仅长期运行可选。主窗口消失后至少等两分钟，正常退出不受本开关影响。
STUCK_SECONDS=120
# 国服本机曾在处理残留后立即重开，只有标题没有开始入口。留出实机重开成功时的 18 秒，
# 只影响同一轮刚结束残留又要立即拉起的情况，不延迟自然退出、按时唤起或手动已开的游戏。
REOPEN_GAP=18


def _wait_exit(binding,game,handle,account,stop,log,*,finish_stuck,history,seen=None):
    """跟踪一次正常关窗的结果。原窗口仍在最多等九十秒，消失后另给完整的两分钟清理时间。"""
    start=time.monotonic()
    gone=sent=None
    reported=warned=quiet_notice=False
    while True:
        full_daily.check_stop(stop)
        now=time.monotonic()
        if not _running(handle):
            if desktop.game_pids():
                raise RuntimeError("出现了其他游戏进程，不再接管")
            if sent is not None:
                stop._maid49_reopen_at=now+REOPEN_GAP
            log("游戏已关闭，助手保留在桌面")
            return
        # 强制结束是异步请求，再等最多十五秒确认原对象退出，绝不重复发送。
        if sent is not None:
            if now-sent>=15:
                raise RuntimeError("尚未核实原进程退出，未再次启动游戏")
        elif gone is None:
            if _windows_gone(game):
                gone=time.monotonic()
                history.stage("exit_background")
                log("游戏窗口已关，正在等后台退出")
                if seen is not None:
                    from modules.session.lifecycle import exit_cleanup
                    history.stage("exit_check")
                    result=exit_cleanup.follow(seen,handle,stop,account=account)
                    if result==exit_cleanup.RELEASED:
                        history.stage("exit_finish")
                        sent=time.monotonic()
                        log(result)
                    # 已启用快速核验时，即使保留原进程也不得绕过活动检查再按旧路径强退。
                    finish_stuck=False
            elif now-start>=90:
                raise RuntimeError("游戏窗口仍在，请本人查看退出提示")
        elif not _windows_gone(game):
            raise RuntimeError("游戏又出现窗口，已停止退出处理")
        elif now-gone>STUCK_SECONDS:
            if not finish_stuck:
                raise RuntimeError("游戏关窗两分钟后仍在后台，请先结束原进程再运行")
            # 这里只等尚未作出的退出决定。桌面临时有输入时先让出时间，再从头核对窗口与进程。
            # 锁屏、失去入口和 F9 立即退出，持续忙碌一分钟也交还现场。最终核验开始后不重试。
            game_launcher._check(stop)
            stamp=game_launcher.input_stamp()
            if not stamp or not session_guard.unlocked():
                raise RuntimeError("无法核实桌面空闲或已锁屏，保留原进程")
            if stamp[1]<15:
                if now-gone>STUCK_SECONDS+60:
                    raise RuntimeError("桌面仍在使用，保留后台游戏进程")
                if not quiet_notice:
                    history.stage("exit_idle")
                    log(live_messages.EXIT_IDLE)
                    quiet_notice=True
                stop.wait(.3)
                continue
            try:
                history.stage("exit_check")
                _finish_stuck(binding,game,handle,account,gone,stop,log)
                history.stage("exit_finish")
            except (desktop.Stopped,desktop.Obscured,desktop.InputPending):
                raise
            except (OSError,RuntimeError,desktop.pywintypes.error) as error:
                # 可能恰好正常退出。只根据原句柄的退出信号收尾，原进程仍在时上报错误。
                full_daily.check_stop(stop)
                history.scene(error,log,stop,kind="执行异常")
                if _running(handle):
                    raise
            sent=time.monotonic()
        elif not reported and now-gone>=20:
            # 正常退出本机有过约二十秒的收尾。慢时提示进度，不重复发关闭消息。
            reported=True
            log("游戏仍在后台清理，助手会继续等")
        elif finish_stuck and not warned and now-gone>=STUCK_SECONDS-10:
            warned=True
            log(live_messages.EXIT_RECHECK)
        stop.wait(.3)  # 外层急停事件可立即唤醒，不占用主界面或连续扫描画面。


def _quiet_exit(game,process,account,stop,log,identity):
    """关窗请求发出前只等原前台游戏重新连续空闲三秒。玩家再操作就重新计时，最多等一分钟。"""
    deadline=time.monotonic()+60
    stamp=None
    reported=False
    while time.monotonic()<deadline:
        full_daily.check_stop(stop)
        game_launcher._check(stop)
        if not session_guard.unlocked() or not _running(process):
            raise RuntimeError("原游戏或桌面状态变化，未发出关窗请求")
        try:
            game.verify(False)
        except desktop.Stopped:
            raise
        except RuntimeError:
            # 只重新绑定同一实例。拖动结束后重新计完整的三秒空闲，不能沿用移动前的计时。
            if desktop.Game.inspect(game.hwnd)==game:
                raise
            game=routine_cycle.current_game(game,identity,stop,log)
            stamp=None
            continue
        info=game_launcher.input_stamp()
        front=desktop.gui.GetForegroundWindow()==game.hwnd
        if not info or game_launcher._busy() or not front:
            stamp=None
        elif info[0]!=stamp:
            stamp=info[0]
            due=time.monotonic()+3
        elif time.monotonic()>=due:
            _clear(account)
            checked=routine_cycle.current_game(game,identity,stop,log)
            if checked!=game:
                game,stamp=checked,None
                continue
            latest=game_launcher.input_stamp()
            if (latest and latest[0]==stamp and not game_launcher._busy() and session_guard.unlocked()
                    and _running(process) and desktop.gui.GetForegroundWindow()==game.hwnd):
                try:
                    game.verify()
                except desktop.Stopped:
                    raise
                except RuntimeError:
                    if desktop.Game.inspect(game.hwnd)==game:
                        raise
                    game=routine_cycle.current_game(game,identity,stop,log)
                    stamp=None
                    continue
                full_daily.check_stop(stop)
                return game
            stamp=None
        if not reported and time.monotonic()>deadline-56:
            log("游戏仍在操作或切窗，等原窗口连续空闲三秒再正常关闭。按 F9 可取消。")
            reported=True
        stop.wait(.04)
    raise RuntimeError("一分钟内未等到原游戏窗口连续空闲，保留游戏，未发送关闭请求")


def _close(binding,game,account,stop,log,*,identity,finish_stuck=False,notify=None):
    """完成核账后正常关窗。快速核验和单次长期计划的两分钟选项分别取证，不叠加请求。"""
    if type(finish_stuck) is not bool:
        raise ValueError("退出设置无效，保留游戏窗口")
    # 和日常主体分别记录终态，退出失败时反馈能指到实际中断处，不能沿用“日常已完成”。
    with desktop.exclusive(),run_history.managed("standby_close",True,False,notify,log,stop) as (_,history):
        history.stage("exit_confirm")
        _clear(account)
        game_launcher.verify(binding,stop)
        game=routine_cycle.current_game(game,identity,stop,log)
        # 在正常关闭前绑定原对象，等待过程中不靠同名程序或重新使用的进程号选择目标。
        rights=desktop.wc.SYNCHRONIZE|desktop.wc.PROCESS_QUERY_LIMITED_INFORMATION
        process=desktop.win32api.OpenProcess(rights,False,game.pid)
        try:
            created=session_guard.creation_time(process)
            if created!=identity[2] or game_launcher._image(game.pid)!=(binding.client,created):
                raise RuntimeError("游戏实例已变化，未关闭")
            # 从这里起只跟踪原进程的退出回执。提前收起依附旧窗口的进度条，
            # 不让它把正常销毁误报为失焦。下一个实例由正式预检重新交接。
            if notify is not None:
                notify("window",None)
            log("本轮已核对，3 秒后正常关闭游戏。按 F9 可取消。")
            from modules.session.lifecycle import exit_cleanup
            seen=exit_cleanup.capture(game)
            game=_quiet_exit(game,process,account,stop,log,identity)
            game_launcher._check(stop)
            desktop.gui.PostMessage(game.hwnd,desktop.wc.WM_CLOSE,0,0)
            history.stage("exit_request")
            _wait_exit(binding,game,process,account,stop,log,finish_stuck=finish_stuck,history=history,seen=seen)
        finally:
            process.Close()
        # _wait_exit 仅在原句柄已退出且无其他实例时返回。异常、换绑及未执行关闭均不释放。
        # 等待中本人另开游戏并明确插入任务时，仍由新一轮预检核实窗口、文件与原账号。
        if identity is not None and getattr(stop,"_maid49_window_identity",None)==identity:
            vars(stop).pop("_maid49_window_identity",None)


def _open(waiting,stop,log,*,day,manual=False,notify=None):
    """按本轮确认的游戏日 day 从绑定的官方入口启动一次，返回原窗口。手动任务会先等玩家松开键鼠。"""
    return reopen(waiting.binding,waiting.outcome.account,waiting.settings,stop,log,
                  day=day,manual=manual,notify=notify)


def reopen(binding,account,settings,stop,log,*,day,manual=False,notify=None):
    """已正常关闭原实例，长期派单和玩家主动切号共用同一次官方启动。"""
    routine_cycle._guard(stop,day)
    _clear(account)
    if desktop.game_pids():
        raise RuntimeError("已有游戏在运行，不自动接管，请手动开始本轮")
    # 两种等待重叠计时。进入启动器前仍会最终核实空闲，不能补点或跳过校验。
    ready=getattr(stop,"_maid49_reopen_at",0.)
    cooling=ready>time.monotonic()
    if manual or cooling:
        log("原游戏刚退出，等官方启动器就绪。按 F9 可取消。" if cooling else
            "将用官方启动器打开游戏，请暂时松开键鼠。按 F9 可取消。")
        # 沿用处理残留时的一分钟空闲等待上限。原先只等二十秒，确认后第六秒再动一下
        # 鼠标就凑不满所需的十五秒。键鼠尚未松开时只等待，不先进入启动流程。
        limit=time.monotonic()+max(60,REOPEN_GAP)
        while time.monotonic()<limit:
            routine_cycle._guard(stop,day)
            game_launcher._check(stop)
            info=game_launcher.input_stamp()
            if not info or not session_guard.unlocked():
                raise RuntimeError("无法核实桌面空闲或已锁屏，未启动游戏")
            if time.monotonic()>=ready and info[1]>=15 and not game_launcher._busy():
                break
            stop.wait(.08)
        else:
            raise RuntimeError("等待桌面空闲超时，未启动游戏")
        if time.monotonic()<ready or desktop.game_pids():
            raise RuntimeError("启动条件发生变化，未重复启动游戏")
        _clear(account)
    routine_cycle._guard(stop,day)
    from modules.control import safety
    ec.check_mode(settings.profile,safety.load())
    ec.verify_slot(settings.profile,account)
    # 长期计划保存的是原进程证据，必须在子端给本轮重新核实引导程序，才能走与主页一致的分身启动路径。
    if session_guard.desk is not None:
        from modules.session.preflight import desk_game
        binding=desk_game.reopen_binding(binding,stop,handoff_focus=bool(settings.switch_id and settings.focus_game))
        routine_cycle._guard(stop,day)
    game=game_launcher.launch(binding,stop,log,notify=notify)
    full_daily.check_stop(stop)
    return game


@contextmanager
def _order_scope(stop,log):
    """每次明确派单或唤醒只进入一次。原看护可复用，已核号凭据不能跨同日同窗的两次运行。"""
    # 在启动预检前作废旧凭据。周本、普通副本、换关和免费项都在同一个 yield 内交接。
    vars(stop).pop("_maid49_checked_owner",None)
    vars(stop).pop("_maid49_requested_account",None)
    vars(stop).pop("_maid49_switch_verified",None)
    vars(stop).pop("_maid49_switch_windows",None)
    vars(stop).pop("_maid49_switch_reopened",None)
    try:
        yield
    except (desktop.Stopped,desktop.Obscured,desktop.InputPending):
        raise
    except Exception as error:
        # 已有控制器原判定图时不追加另一条无图通道故障。编排自身的异常只报脱敏文字。
        if not stop.is_set() and not getattr(error,"_maid_scene_token",None):
            registry.report_error(error,log)
        raise
    finally:
        # 正常结束、切回等待、接管和 F9 均不留核号缓存。原账号约束、当日月卡防重与待核票独立保留。
        vars(stop).pop("_maid49_checked_owner",None)
        vars(stop).pop("_maid49_requested_account",None)
        vars(stop).pop("_maid49_switch_verified",None)
        vars(stop).pop("_maid49_switch_windows",None)
        vars(stop).pop("_maid49_switch_reopened",None)


def daily(plan,settings,style,stop,log,notify,*,long=False,waiting=None,scheduled=False,authorized_day=None,finish_stuck=False):
    """执行一次明确确认的日常或已经排好的唤醒。返回中文结果及可选的下一轮等待对象。"""
    with _order_scope(stop,log):
        return _daily(plan,settings,style,stop,log,notify,long=long,waiting=waiting,scheduled=scheduled,
                      authorized_day=authorized_day,finish_stuck=finish_stuck)


def _daily(plan,settings,style,stop,log,notify,*,long,waiting,scheduled,authorized_day,finish_stuck):
    now=int(time.time())
    if type(finish_stuck) is not bool or finish_stuck and not long:
        raise ValueError("处理残留进程只能用于已确认的长期计划")
    expected=day=None
    game=binding=None
    template=plan
    # 前台与分身都只认刚由本轮启动器核实的原窗口和文件身份，不把上一次的绑定交给待机计划。
    if not scheduled and not waiting:
        game=getattr(stop,"_maid49_opened",None)
    if scheduled:
        if not long or not isinstance(waiting,Wait):
            raise RuntimeError("自动启动缺少已确认的计划")
        # 界面已按派发单检查过消费范围。线程跨四点时不能把余项换成另一份完整计划。
        order,day,scheduled_day=waiting.next_order(now)
        if scheduled_day!=authorized_day or order!=plan:
            raise RuntimeError("等待派发期间日期或原计划已变化，未启动游戏")
        finish_stuck=waiting.finish_stuck
        template,settings,style=waiting.template,waiting.settings,waiting.style
        binding,expected=waiting.binding,waiting.outcome.account
        ec.verify_slot(settings.profile,expected)
        game=_open(waiting,stop,log,day=authorized_day,notify=notify)
    elif long:
        if settings.profile not in ec.TRACKED or settings.required_profile or not settings.focus_game:
            raise ValueError("长期运行需要有效的账号记录方式、完整计划和自动切回游戏")
        # 更新等待中的计划时，玩家可能已手动打开游戏。无论谁启动，都必须重新实读原号。
        if waiting:
            expected=waiting.outcome.account
            ec.verify_slot(settings.profile,expected)
            if settings.plan_owner not in (None,expected):
                raise ValueError("原等待和当前计划属于不同账号，请重新选择。")
        # 首次可以从刚启动的游戏建立长期绑定。已有等待计划仍只复用原安装和同号交接。
        if waiting and not desktop.game_pids():
            game=_open(waiting,stop,log,day=authorized_day,manual=True,notify=notify)
            binding=waiting.binding
        else:
            game=desktop.locate(restore=True,stop=stop,expected_game=game)
            # 冷启动后面板进程可能已自动退出。仅将同次验证的入口交回 prepare 独立重验，不能由目录猜选。
            chosen=getattr(stop,"_maid49_boot",None) if game==getattr(stop,"_maid49_opened",None) else None
            binding=game_launcher.prepare(game,stop,log,chosen=chosen)
    if authorized_day!=ec.day(int(time.time())):
        raise RuntimeError("已换游戏日，停止原计划")
    # 长期看护复用同一个停止事件，月卡去重只在原游戏日有效。
    if getattr(stop,"monthly_attempted",False) and getattr(stop,"monthly_day",authorized_day)<authorized_day:
        stop.monthly_attempted=False
    stop._maid49_day=authorized_day
    try:
        outcome=routine_cycle.run(plan,settings,stop,log,notify,style=style,bound_game=game,
                                  expected_account=expected,expected_day=day,
                                  prior=waiting.outcome if day is not None else None)
    finally:
        stop._maid49_day=None
    if not long:
        return outcome.summary,None
    full_daily.check_stop(stop)
    next_run=_queued(binding,template,settings,style,outcome,finish_stuck=finish_stuck)
    _close(binding,outcome.game,outcome.account,stop,log,identity=getattr(stop,"_maid49_window_identity",None),
           finish_stuck=finish_stuck,notify=notify)
    return outcome.summary,next_run


def _after_case(outcome,entry):
    """按原计划和手动周本结束时的同号选阶读数重算等待目标，返回新的轮次结果，不产生领取操作。"""
    pending=outcome.remaining_plan
    if pending is None or not pending.cases:
        return outcome
    # 选阶后会先上报本号体力，再上报同一帧的周次数。只用结算后核过的两项安排下次启动。
    reading=outcome.reading
    if not reading or reading.pending or reading.value!=entry.energy:
        raise RuntimeError("手动周本次数和体力读数不符，请重新核对计划")
    if weekly_plan.remaining(pending.cases,outcome.account,entry.remaining):
        return outcome
    if not pending.rows:
        # 当日只剩周本且已经满足，不能再为一份周本体力重启游戏。
        return replace(outcome,remaining_plan=None,target=0)
    # 周本优先时普通固定行尚未进过历练，没有单独落库。保留原每周目标供唤醒时复核、
    # 抵扣已领次数，只把等待体力改为普通固定份数与保留线的合计。
    return replace(outcome,target=pending.next_target)


def manual(waiting,key,settings,stop,log,notify,run,*,plan=None,authorized_day):
    """在本轮等待中执行一次手动任务。按 key、settings 和已确认的 plan 核对许可，返回结果与新等待。"""
    if not waiting:
        with _order_scope(stop,log):
            routine_cycle._guard(stop,authorized_day)
            # 冷启动和执行器创建前也可能出错。只在本次执行结束后释放，不污染下一次选择。
            stop._maid49_day=authorized_day
            try:
                return run(None),None
            finally:
                stop._maid49_day=None
    with _order_scope(stop,log):
        return _manual(waiting,key,settings,stop,log,notify,run,plan=plan,authorized_day=authorized_day)


def _manual(waiting,key,settings,stop,log,notify,run,*,plan,authorized_day):
    routine_cycle._guard(stop,authorized_day)
    last=waiting.outcome
    routine_cycle._guard(stop,last.day)
    owner=waiting.outcome.account
    ec.verify_slot(settings.profile or ec.AUTO,owner)
    if settings.profile in ec.MANUAL:
        raise ValueError("长期等待时请使用自动账号，或按 F9 结束等待")
    # 启动检查本身可以处理月卡，必须先按这一次确认的任务收窄权限。预览、接手及
    # 未给出确认清单的组合任务不能借用今日计划的开关。
    kinds=receipts.preflight_topics(key,() if key=="sequence" and plan is None else plan,settings.footprints,
                          resume=settings.resume,refill_keep=settings.refill_keep)
    routine_cycle._clear(owner,kinds)
    fresh=None
    if not desktop.game_pids():
        from modules.management.orchestration import job_catalog
        if job_catalog.needs_scene(key,settings):
            raise RuntimeError("接手任务需要原游戏画面，请先手动打开游戏")
        fresh=_open(waiting,stop,log,day=last.day,manual=True,notify=notify)
    case_entry=case_reading=None
    def receive(kind,value):
        """读取手动任务实际的同号体力，传回主窗口并修正下轮估算。不以本地倒计时替代实读。"""
        nonlocal last,case_entry,case_reading
        if kind in ("dashboard","case","travel","energy"):
            account=value if kind=="travel" else value[0]
            if account is not None and account!=owner:
                raise RuntimeError("等待期间发现其他账号，取消原计划")
            if kind=="energy":
                # 每次新读数撤销上一个选阶配对。仅接纳本次手动任务、原号刚上报的体力。
                case_entry=None
                case_reading=value[1] if account==owner else None
                if case_reading is not None:
                    last=replace(last,reading=case_reading)
            if kind=="case" and key in ("case_run","case_preview"):
                # 本次没有相应体力时，不能用等待开始前的旧余额凑成同一帧。
                case_entry=value[1] if account==owner and case_reading is not None else None
                case_reading=None
        notify(kind,value)
    # 等待启动器期间可能已跨四点。预检及正式输入共享原日的临按检查，不能到扣费后才发现换日。
    routine_cycle._guard(stop,last.day)
    stop._maid49_day=last.day
    try:
        expected=full_daily.prepare_game(stop,log,settings,20,kinds=kinds,on_update=notify,
                                   bound_game=fresh,expected_account=owner,task_key=key,task_plan=plan)
        routine_cycle._guard(stop,last.day)
        # 手动周本也只能操作刚核好的窗口，不能假冒周本编排的自动重试。
        identity=getattr(stop,"_maid49_window_identity",None)
        stop._maid49_manual=expected
        stop._maid49_owner=owner
        text=run((expected,receive))
    finally:
        stop._maid49_manual=None
        stop._maid49_owner=None
        stop._maid49_day=None
    full_daily.check_stop(stop)
    _clear(owner)
    if ec.day(int(time.time()))!=last.day:
        raise RuntimeError("手动任务已完成，游戏日有变化。请重新确认今日计划")
    # 手动任务未另起游戏时也要确认原实例，避免把换窗后的读数带回等待队列。
    expected=routine_cycle.current_game(expected,identity,stop,log)
    last=replace(last,game=expected)
    if case_entry is not None:
        last=_after_case(last,case_entry)
    elif key in ("case_run","case_preview") and last.remaining_plan and last.remaining_plan.cases:
        log("手动周本未收到同次体力与次数，不按原余额抵扣周本目标，唤醒时重新核实")
    update=_queued(waiting.binding,waiting.template,waiting.settings,waiting.style,last,after_manual=True,
                   finish_stuck=waiting.finish_stuck)
    if fresh and key in ("repeat","case_run","energy_read","travel_read","coffee","fast","peak"):
        _close(waiting.binding,expected,owner,stop,log,identity=identity,
               finish_stuck=waiting.finish_stuck,notify=notify)
    return text,update
