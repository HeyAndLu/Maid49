"""前台启动前的残留处理，以及两端共用的进程、原安装和关窗结果复核。"""
from contextlib import contextmanager
import ctypes as ct
from ctypes import wintypes as wt
import os
import time

from modules.control import desktop
from modules.session.preflight import desk_game
from modules.background import desk_lease
from modules.session.preflight import game_launcher as official
from modules.management.daily_plan import routine_cycle
from modules.management.orchestration import run_history
from modules.control import safety, session_guard
from modules.management.daily_plan import standby


# 沿用长期关窗的两分钟与重开间隔。另给 60 秒让加载、签名复核和最近的桌面操作结束。
# 等到上限仍有活动，只报告现场，超时本身绝不授权结束进程。
_OBSERVE=standby.STUCK_SECONDS
_GRACE=60
_POLL=.5
# GetProcessIoCounters 返回 IO_COUNTERS 的六个 ULONGLONG，分别是读、写、其他操作次数与字节数。
_COUNTERS=ct.c_ulonglong*6
_CHANGED="前台残留核对不一致，已保留游戏"
_ACTIVE="游戏进程仍有活动或窗口，未强制结束"
_NOT_GONE="尚未确认旧游戏和引导退出，未重复启动"


# 仅在 desktop.exclusive 内使用。启动前、玩家退出和长期关窗共享单个已发标记。
_LAST_REQUEST=None


class _ClientGone(RuntimeError):
    """仅代表直接查询时原客户端已经不在，仍须另核原句柄和当前实例列表。"""


def _client_image(pid):
    try:
        return official._image(pid)
    except (OSError,desktop.pywintypes.error) as error:
        if getattr(error,"winerror",None) not in (87,1168):
            raise
        raise _ClientGone(_CHANGED) from error


def terminate_once(target,identity):
    """发出前再次比对原句柄的创建时间。只标记实际请求，不给超时或查询异常第二次机会。"""
    global _LAST_REQUEST
    if session_guard.creation_time(target)!=identity[1] or identity==_LAST_REQUEST:
        raise RuntimeError("游戏实例变化或已提交过结束请求，未重复处理")
    _LAST_REQUEST=identity
    return bool(official._KERNEL.TerminateProcess(wt.HANDLE(int(target)),1067))


def _check(stop,day):
    """只认本次手动提交、本机解锁的控制台、原有急停看护和同一游戏日。"""
    official._check(stop)
    routine_cycle._guard(stop,day)
    if (session_guard.desk is not None or not desk_lease.is_console() or not session_guard.unlocked()
            or not session_guard.emergency_ready(stop)):
        raise desktop.Stopped("前台任务或桌面状态已变，未继续启动")


def _windows(pid):
    """只读当前桌面的顶层窗口。主窗含最小化，隐藏主窗、弹窗和其他可见窗口都禁止强退。"""
    present=protected=local=False

    def collect(hwnd,_):
        """仅记录指定进程在本桌面的窗口状态，不读取其他窗口的标题或内容。"""
        nonlocal present,protected,local
        try:
            if official._window_pid(hwnd)!=pid:
                return True
            local=True
            main=desktop.gui.GetClassName(hwnd)=="UnrealWindow"
            visible=desktop.gui.IsWindowVisible(hwnd)
            present|=bool(main and (visible or desktop.gui.IsIconic(hwnd)))
            protected|=bool(main or visible or desktop.gui.IsIconic(hwnd))
        except desktop.pywintypes.error as exc:
            if exc.winerror!=1400 or desktop.gui.IsWindow(hwnd):
                raise
            # 枚举中的同进程窗口销毁也算有变化，不能拿这一次的空列表作结束依据。
            protected=True
        return True

    desktop.gui.EnumWindows(collect,None)
    # 不能从别的 Win32 桌面枚举到进程的辅助窗口，缺少同桌面证据时只可观察自然退出。
    return present,protected or not local


@contextmanager
def _handle(pid,*,finish=False,allow_gone=False):
    """只在最后一次操作时请求结束权。所有等待都使用原对象的可同步查询句柄。"""
    rights=desktop.wc.PROCESS_QUERY_LIMITED_INFORMATION|desktop.wc.SYNCHRONIZE
    if finish:
        rights|=desktop.wc.PROCESS_TERMINATE
    try:
        handle=desktop.win32api.OpenProcess(rights,False,pid)
    except (OSError,desktop.pywintypes.error) as error:
        # 只处理枚举后、取得只读句柄前自然退出的竞态。权限异常、其他实例或结束请求不能据此报成功。
        if finish or not allow_gone or getattr(error,"winerror",None) not in (87,1168) or desktop.game_pids():
            raise
        yield None
        return
    try:
        yield handle
    finally:
        handle.Close()


def _activity(handle):
    """联合比较进程累计 CPU 周期和 I/O，不读取内存、命令行、文档、键鼠内容或游戏画面。"""
    cycles=ct.c_ulonglong()
    counters=_COUNTERS()
    proc=wt.HANDLE(int(handle))
    if (not official._KERNEL.QueryProcessCycleTime(proc,ct.byref(cycles))
            or not official._KERNEL.GetProcessIoCounters(proc,ct.byref(counters)) or not cycles.value):
        raise RuntimeError(_CHANGED)
    return cycles.value,tuple(counters)


def _instance(pid,handle,identity):
    """复查进程创建时间、实际路径与登录用户。进程名相同不能替代进程身份。"""
    desk_lease.require_here(pid)
    if (session_guard.creation_time(handle)!=identity[1] or _client_image(pid)!=identity
            or desk_lease._sid(int(handle))!=desk_lease._sid(desk_lease._process())):
        raise RuntimeError(_CHANGED)


def _chain(stop,pid):
    """核对唯一游戏及其引导、面板，绑定 PID 和创建时刻。没有引导的旧实例不作强制处理。"""
    bridges=[]
    games,panels=official._running(stop,bridges=bridges)
    if not games:
        raise _ClientGone(_CHANGED)
    if set(games)!={pid}:
        raise RuntimeError(_CHANGED)
    if len(bridges)!=1 or bridges[0].pid!=games[pid]:
        return None
    panel=next(iter(panels),None)
    return (bridges[0].pid,bridges[0].image),(panel,official._image(panel) if panel else None)


def _installation(stop,locations,identity,chain):
    """按用户选择或已签名的原面板回溯安装目录。重验入口、面板、引导器及已确认客户端。"""
    chosen,folder=desk_game.installation(locations)
    (_,bridge),(_,panel)=chain
    boot=chosen or (panel[0].parent.parent/official._BOOT if panel else desk_game._detect(stop))
    window=panel[0] if panel else official._manual(boot,stop)
    base=folder or boot.parent/"Silver Palace"
    client=base/desk_game._CLIENT
    if (client!=identity[0] or bridge[0]!=base/desk_game._BRIDGE or bridge[1]>=identity[1]):
        raise RuntimeError(_CHANGED)
    with official._pair(boot,window,stop) as files:
        bridge_meta,_=desk_game._signature(bridge[0],desk_game._BRIDGE,stop)
        meta,digest=desk_game._signature(client,desktop.PROCESS,stop,digest=True)
        prefs=safety.load()
        prefs.require(False)
        if digest!=prefs.approved:
            raise RuntimeError(official._CHANGED)
        return official.ColdBinding(boot,window,files,client,digest,meta,identity[1],bridge[0],bridge_meta,
                                    desk_lease._session(os.getpid()) if session_guard.desk is None else None)


def _finish(stop,day,log,history,pid,handle,identity,chain,locations,baseline,since):
    """最终核准仍无窗口且活动计数没变的那个客户端。发出一次后仅按原句柄核对退出。"""
    history.stage("client_check")
    binding=_installation(stop,locations,identity,chain)
    _check(stop,day)
    if not standby._running(handle):
        return False
    if (history.pending or time.monotonic()-since<_OBSERVE or _chain(stop,pid)!=chain
            or getattr(stop,"_maid49_client_end",False)):
        raise RuntimeError(_CHANGED)
    _instance(pid,handle,identity)
    # 查询阶段不持有终止权限。核对签名期间如果本人切回游戏、界面恢复或进程继续工作，立即放弃。
    quiet=official.input_stamp()
    if not quiet or quiet[1]<15 or official._busy():
        return None
    with _handle(pid,finish=True) as target:
        _instance(pid,target,identity)
        official._permit(binding,stop)
        if _chain(stop,pid)!=chain:
            raise RuntimeError(_CHANGED)
        _check(stop,day)
        # 最后取样放在较慢的身份核对之后。读图恢复或再次活动时退回观察，不能据旧样本强退。
        stamp=official.input_stamp()
        if (not stamp or stamp[0]!=quiet[0] or official._busy() or any(_windows(pid))
                or not standby._running(handle) or _activity(target)!=baseline):
            return None
        official._check(stop)
        stop._maid49_client_end=True
        if not terminate_once(target,identity):
            if not standby._running(handle):
                return False
            raise RuntimeError("未能结束原游戏进程，请本人查看")
    history.stage("exit_finish")
    log("已请求结束无窗口的旧游戏，正在核实退出")
    end=time.monotonic()+15
    while standby._running(handle):
        _check(stop,day)
        if time.monotonic()>=end:
            raise RuntimeError(_NOT_GONE)
        stop.wait(.1)
    return True


def _settle(stop,day,log,history,bridge,forced):
    """旧游戏退出后等对应的引导自行退出。若新实例已出现，交给现有窗口路径，绝不补发启动。"""
    history.stage("client_release")
    now=time.monotonic()
    ready=now+(standby.REOPEN_GAP if forced else 0)
    end=now+30
    log("原游戏刚退出，等官方启动器就绪。按 F9 可取消。")
    while time.monotonic()<end:
        _check(stop,day)
        found=[]
        games,_=desk_game._stable_processes(stop,bridges=found)
        if games:
            return False
        if found and bridge is None:
            bridge=(found[0].pid,found[0].image)
        elif found and (found[0].pid,found[0].image)!=bridge:
            # 新引导不能当成旧残留。外层的正常引导交接只观察新窗口，不二次启动。
            return True
        if not found and time.monotonic()>=ready:
            return True
        stop.wait(.25)
    raise RuntimeError(_NOT_GONE)


def _observe(stop,day,log,history,pid,handle,identity,locations):
    """观察原实例。有窗返回空，退出返回原引导及是否发过结束请求。全程不抢焦点、不向游戏发消息。"""
    history.stage("client_wait")
    log("发现游戏进程，正在等原主窗或正常退出。持续无窗口且无活动两分钟才核对残留。")
    started=time.monotonic()
    last=started
    since=baseline=chain=None
    forced=False
    notice=started+15
    bridge=None
    while standby._running(handle):
        _check(stop,day)
        present,blocked=_windows(pid)
        if present:
            log("原游戏窗口已出现，继续核对原窗口")
            return None
        now=time.monotonic()
        if now-started>_OBSERVE+_GRACE:
            raise RuntimeError(_ACTIVE)
        # 轮询有大段空缺时不累计睡眠、系统停顿或桌面切换时间。
        if now-last>2 or blocked:
            since=baseline=chain=None
        last=now
        if not blocked:
            current=_activity(handle)
            if baseline!=current:
                since,baseline,chain=now,current,None
            if chain is None:
                try:
                    chain=_chain(stop,pid)
                except official._PanelTransition:
                    chain=None
                if chain is None:
                    # 无完整引导链时只等主窗或自然退出，实际会话冲突和急停继续上抛。
                    since=baseline=None
                else:
                    bridge=chain[0]
            if since is not None and now-since>=_OBSERVE:
                quiet=official.input_stamp()
                if quiet and quiet[1]>=15 and not official._busy():
                    forced=_finish(stop,day,log,history,pid,handle,identity,chain,locations,baseline,since)
                    if forced is not None:
                        break
                    # 签名复核期间活动或窗口变动，重新累计连续无窗时间。
                    since=baseline=chain=None
                    history.stage("client_wait")
                    continue
                history.stage("exit_idle")
        if now>=notice:
            notice=now+30
            if since is not None and now-since>=_OBSERVE:
                log("等待桌面空闲后核实旧游戏，按 F9 可取消。")
            else:
                log("仍在等原游戏主窗或退出，未重复启动。F9 可停止。")
        stop.wait(_POLL)
    return bridge,bool(forced)


def prepare(stop,log,notify,pid,locations,day):
    """仅供前台主动发起的新任务调用。真表示原进程已退出，可按正常流程重新查安装和引导。"""
    _check(stop,day)
    if _windows(pid)[0]:
        return False
    with desktop.exclusive(),run_history.managed("preflight",True,False,notify,log,stop) as (_,history):
        _check(stop,day)
        current=desktop.game_pids()
        if not current:
            return _settle(stop,day,log,history,None,False)
        if current!={pid}:
            raise RuntimeError(_CHANGED)
        with _handle(pid,allow_gone=True) as handle:
            if handle is None:
                _check(stop,day)
                return _settle(stop,day,log,history,None,False)
            try:
                identity=_client_image(pid)
                _instance(pid,handle,identity)
                result=_observe(stop,day,log,history,pid,handle,identity,locations)
            except _ClientGone:
                # 只承接查询原客户端时的退出竞态。签名、授权、回调等其他错误交 managed，
                # 不能因为进程随后自然退出就当作核实成功并放行重启。
                _check(stop,day)
                if getattr(stop,"_maid49_client_end",False) or standby._running(handle) or desktop.game_pids():
                    raise
                result=None,False
            if result is None:
                return False
            if standby._running(handle):
                raise RuntimeError(_NOT_GONE)
        return _settle(stop,day,log,history,*result)
