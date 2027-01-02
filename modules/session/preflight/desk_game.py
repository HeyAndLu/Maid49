"""阿芙共用的官方游戏入口。核对原安装与本次执行桌面，前台和分身绝不互相代发操作。"""
from modules.recovery import clicks, retrying
import ctypes as ct
import hashlib
import os
from pathlib import Path
import subprocess
import time
import winreg

from modules.control import desktop
from modules.control.vision import vision
from modules.background import desk_lease
from modules.session.preflight import game_launcher as official
from modules.control import safety, session_guard

# 名称和层级来自国服安装器及其卸载项。允许另外选安装根，不固定某台机器的盘符。
_UNINSTALL=r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
_CLIENT=Path("SilverPalace")/"Binaries"/"Win64"/"SilverPalaceClient-Win64-Shipping.exe"
_BRIDGE="SilverPalaceClient.exe"
_PUBLISHER="上海乐元素世界科技有限公司"


def installation(paths):
    """校验本次主界面指定的两个可选位置。只接受固定盘官方入口或游戏根目录，正式启动时另验签。"""
    if not isinstance(paths,(tuple,list)) or len(paths)!=2:
        raise ValueError("安装位置不完整")
    for item in paths:
        if item is not None and (type(item) is not str or not 1<=len(item)<=1024 or "\0" in item):
            raise ValueError("请选择本机原安装目录")
    launcher,folder=tuple(Path(p) if p else None for p in paths)
    if launcher is not None:
        official._local(launcher,official._BOOT)
    if folder is not None:
        official._local(folder/_BRIDGE,_BRIDGE)
        official._local(folder/_CLIENT,desktop.PROCESS)
    return launcher,folder


def _detect(stop):
    """只读当前用户与本机两种注册表视图，精确匹配白银之城。无记录时再看固定盘的默认安装目录。"""
    choices=set()
    for hive in (winreg.HKEY_LOCAL_MACHINE,winreg.HKEY_CURRENT_USER):
        for view in (winreg.KEY_WOW64_64KEY,winreg.KEY_WOW64_32KEY):
            official._check(stop)
            try:
                with winreg.OpenKey(hive,_UNINSTALL,0,winreg.KEY_READ|view) as root:
                    for index in range(winreg.QueryInfoKey(root)[0]):
                        official._check(stop)
                        try:
                            sub=winreg.EnumKey(root,index)
                            with winreg.OpenKey(root,sub,0,winreg.KEY_READ|view) as item:
                                if winreg.QueryValueEx(item,"DisplayName")[0]!="白银之城":
                                    continue
                                folder,kind=winreg.QueryValueEx(item,"InstallLocation")
                                if kind==winreg.REG_SZ and isinstance(folder,str):
                                    candidate=Path(folder)/official._BOOT
                                    if (candidate.is_absolute() and len(candidate.drive)==2
                                            and official._KERNEL.GetDriveTypeW(candidate.anchor)==3
                                            and candidate.is_file()):
                                        choices.add(candidate)
                        except OSError:
                            continue
            except OSError:
                continue
    if not choices:
        for drive in os.listdrives():
            official._check(stop)
            path=Path(drive)/"SilverPalaceLauncherCN"/official._BOOT
            if official._KERNEL.GetDriveTypeW(drive)==3 and path.is_file():
                choices.add(path)
    if len(choices)!=1:
        raise RuntimeError("无法确定唯一安装目录，请在分身工具页选择官方 Launcher.exe")
    return choices.pop()


def available(stop):
    """主端启动前只检查进程冲突，不关游戏、不结束托盘启动器，也不读取账号。"""
    games,panels=official._running(stop,cold=True,host_probe=True)
    if games or panels:
        raise RuntimeError("主桌面已有游戏或官方启动器。请连同托盘一起正常退出，或选「只开桌面」。")


def _signature(path,expected,stop,*,digest=False):
    """核对没有版本资源的引导器和游戏本体。只锁本机文件，返回身份和可选的 SHA-256。"""
    with official._locked(path,expected) as src:
        before=official._meta(os.fstat(src.fileno()))
        if not all(before[1:]) or before!=official._meta(path.stat()):
            raise RuntimeError(official._CHANGED)
        if official._publisher(path,official.msvcrt.get_osfhandle(src.fileno()))!=_PUBLISHER:
            raise RuntimeError("游戏文件的官方签名未通过核对，请用原启动器检查安装")
        result=None
        if digest:
            sha=hashlib.sha256()
            src.seek(0)
            while chunk:=src.read(1024*1024):  # 每兆字节都能响应 F9，保持与安全页的文件摘要一致。
                official._check(stop)
                sha.update(chunk)
            result=sha.hexdigest()
        if before!=official._meta(os.fstat(src.fileno())) or before!=official._meta(path.stat()):
            raise RuntimeError(official._CHANGED)
        official._check(stop)
        return before,result


class WindowPending(RuntimeError):
    """新进程还在创建窗口。只允许同一进程在原启动时限内重新枚举。"""


def _visible_game(stop,pid,*,console=None,allow_iconic=False):
    """只读原游戏的可见窗口与实际客户区。允许报告异形尺寸，绝不将它交给截图或键鼠控制器。"""
    lease=session_guard.desk
    if not desktop.physical_pixels():
        raise RuntimeError("游戏窗口缩放未核实")
    if console is not None:
        if lease is not None or not desk_lease.is_console() or desk_lease._session(os.getpid())!=console:
            raise RuntimeError("前台游戏所在桌面发生变化")
    elif lease is None or desk_lease.is_console():
        raise RuntimeError("只能在已接入的分身内核对游戏窗口")
    else:
        lease.check()
    official._check(stop)
    desk_lease.require_here(pid)
    if desktop.game_pids()!={pid}:
        raise RuntimeError("原游戏已退出或存在多个实例")
    matches=[]

    def collect(hwnd,_):
        """仅收集本桌面、指定进程、已知标题的虚幻游戏主窗。其他应用不读取标题。"""
        try:
            if (desktop.gui.IsWindowVisible(hwnd) and desktop.gui.GetClassName(hwnd)=="UnrealWindow"
                    and desktop.win32process.GetWindowThreadProcessId(hwnd)[1]==pid
                    and desktop.gui.GetWindowText(hwnd).strip() in ("SilverPalace","白银之城","Silver Palace")):
                matches.append(desktop.Game.inspect(hwnd))
        except desktop.pywintypes.error as error:
            if error.winerror!=1400 or desktop.gui.IsWindow(hwnd):
                raise

    desktop.gui.EnumWindows(collect,None)
    if not matches:
        raise WindowPending("游戏主窗口尚未显示")
    # 只为允许观察或还原的任务冻结原进程和句柄，不把最小化的占位客户区交给读图或输入。
    if len(matches)!=1 or desktop.gui.IsIconic(matches[0].hwnd) and not allow_iconic:
        raise RuntimeError("未找到唯一可见游戏主窗，请查看原游戏")
    game=matches[0]
    if desktop.input_mismatch(game):
        raise RuntimeError("游戏与执行器权限不匹配或无法核实")
    if min(game.size)<=0 and not (allow_iconic and desktop.gui.IsIconic(game.hwnd)):
        raise WindowPending("游戏正在建立客户区")
    # 两条冷启动路径共用此处。首次见到合格客户区就截止，等焦点、本人操作和后续核验不扣时。
    if game.size==desktop.SIZE and (opening:=getattr(stop,"_maid49_client_start",None)) is not None:
        del stop._maid49_client_start
        start,original_pid,created=opening
        stop._maid49_client_wait=start,(original_pid,game.hwnd,created),desk_lease._ticks()
    return game


def fit_opened(game,binding,created,watch):
    """只在新启动的原窗口稳定退到实测尺寸时请求一次改大小。既有窗口及游戏配置不动。"""
    if watch.cold is not binding or game.size!=(1600,1000) or not session_guard.unlocked():
        return False
    binding.check_desktop()
    watch.check(passive=True)
    # 不跨显示器、不改窗口样式。用实测的客户区与外框差，给标题栏和边缘预留对应的物理像素。
    api,gui=desktop.win32api,desktop.gui
    monitors=api.EnumDisplayMonitors()
    if len(monitors)!=1 or gui.GetForegroundWindow()!=game.hwnd:
        return False
    left,top,right,bottom=api.GetMonitorInfo(monitors[0][0])["Work"]
    frame=gui.GetWindowRect(game.hwnd)
    w=desktop.SIZE[0]+frame[2]-frame[0]-game.size[0]
    h=desktop.SIZE[1]+frame[3]-frame[1]-game.size[1]
    if not (desktop.SIZE[0]<=w<=right-left and desktop.SIZE[1]<=h<=bottom-top):
        return False
    # 玩家正在分身里拖动或刚点击时，等主循环重新读取尺寸，不让一次点击取消游戏启动。
    mark=official.input_stamp()
    if not mark or official._busy() or mark[1]<official._DESK_QUIET:
        return False
    official._permit(binding,watch.stop)
    meta,digest=_signature(binding.client,desktop.PROCESS,watch.stop,digest=True)
    if (digest!=binding.approved or meta!=binding.metadata or created<=binding.after
            or official._image(game.pid)!=(binding.client,created)
            or not gui.IsWindowEnabled(game.hwnd)):
        raise RuntimeError("适配前游戏原窗口发生变化，已保留现场")
    latest=_visible_game(watch.stop,game.pid,console=binding.console)
    if (latest.pid,latest.hwnd,latest.size)!=(game.pid,game.hwnd,game.size):
        raise RuntimeError("适配前原游戏窗口或尺寸已变化，未操作")
    if latest.origin!=game.origin:
        # 还没提交尺寸请求，丢弃旧外框，让原启动循环在同一截止前测量新位置。
        return False
    official._permit(binding,watch.stop)
    watch.check(passive=True)
    # 核许可和版本期间仍可能有人拖动。只在确认原句柄和客户区不变时撤回未送达的定位。
    latest=desktop.Game.inspect(game.hwnd)
    if (latest.pid,latest.hwnd,latest.size)!=(game.pid,game.hwnd,game.size):
        raise RuntimeError("适配前原游戏窗口或尺寸已变化，未操作")
    if latest.origin!=game.origin or frame!=gui.GetWindowRect(game.hwnd):
        return False
    current=official.input_stamp()
    if (not current or current[0]!=mark[0] or official._busy()
            or gui.GetForegroundWindow()!=game.hwnd or not gui.IsWindowEnabled(game.hwnd)):
        return False
    official._check(watch.stop)
    # 只请求一次，不抢前台、不覆盖置顶层次。调用后由主循环等同句柄的真实客户区和稳定性回读。
    gui.SetWindowPos(game.hwnd,0,left+(right-left-w)//2,top+(bottom-top-h)//2,w,h,
                     desktop.wc.SWP_NOACTIVATE|desktop.wc.SWP_NOZORDER|desktop.wc.SWP_ASYNCWINDOWPOS)
    return True


def _same_client(stop,original):
    """仅允许同一分身主窗改变原点。进程创建时间和原文件由核图、关窗各自复验。"""
    current=_visible_game(stop,original.pid)
    if (current.pid,current.hwnd,current.size)!=(original.pid,original.hwnd,original.size):
        raise RuntimeError("分身游戏窗口、进程或尺寸已变化")
    return current


def inspect_window(stop):
    """核同会话、路径、发行签名、已确认摘要、进程创建时间和窗口。返回内存快照，供状态展示和单次关窗。"""
    with desktop.exclusive():
        games,_=_stable_processes(stop)
        if len(games)!=1:
            raise RuntimeError("分身中没有唯一的游戏进程")
        pid=next(iter(games))
        original=official._image(pid)
        for number in range(retrying.MAX_RETRIES+1):
            try:
                game=_visible_game(stop,pid)
                break
            except WindowPending:
                delay=retrying.retry_delay(number+1)
                if delay is None:
                    raise
                official._wait_checked(stop,delay)
                if official._image(pid)!=original:
                    raise RuntimeError("分身游戏进程已经变化，未操作")
        path,created=official._image(pid)
        if (path,created)!=original:
            raise RuntimeError("分身游戏进程已经变化，未操作")
        if tuple(s.casefold() for s in path.parts[-4:])!=tuple(s.casefold() for s in _CLIENT.parts):
            raise RuntimeError("当前进程不是原安装目录的游戏主程序")
        meta,digest=_signature(path,desktop.PROCESS,stop,digest=True)
        # 摘要期间允许平移。先核同一实例和文件，再用新原点复核一次稳定位置。
        current=_same_client(stop,game)
        for number in range(retrying.MAX_RETRIES+1):
            official._check(stop)
            if (digest!=safety.load().approved or official._image(pid)!=original
                    or official._meta(path.stat())!=meta or not session_guard.unlocked()):
                raise RuntimeError("核对中游戏实例或版本已变化")
            if current!=game:
                official._wait_checked(stop,.1)
            latest=_same_client(stop,game)
            if current==latest:
                return latest,path,created,meta,digest,time.monotonic()
            current=latest
            delay=retrying.retry_delay(number+1)
            if delay is not None:
                official._wait_checked(stop,delay)
        raise RuntimeError("核对中分身原窗口仍在移动，请稍后重试")


def normal_close(snapshot,stop):
    """仅向原窗投递一次正常关窗请求。本人确认框不动，原窗销毁后按开关核实残留。"""
    if snapshot is None:
        raise RuntimeError("请先核对一次分身窗口")
    game,path,created,meta,digest,stamp=snapshot
    # 两分钟只用于核对窗口与发出一次请求之间的有效期，任何其他操作都会丢弃快照。
    expires=stamp+120
    def require_current():
        """签名核验和等待空闲均占用同一两分钟，提交前不可重置有效期。"""
        if not stamp<=time.monotonic()<expires:
            raise RuntimeError("窗口核对已过期，请重新核对")
    require_current()
    with desktop.exclusive():
        official._check(stop)
        prefs=safety.load()
        prefs.require(False)
        if prefs.approved!=digest or _signature(path,desktop.PROCESS,stop,digest=True)!=(meta,digest):
            raise RuntimeError("游戏文件或版本许可已变化，未关闭")
        rights=desktop.wc.SYNCHRONIZE|desktop.wc.PROCESS_QUERY_LIMITED_INFORMATION
        target=desktop.win32api.OpenProcess(rights,False,game.pid)
        try:
            from modules.session.lifecycle import exit_cleanup
            game=_same_client(stop,game)
            seen=exit_cleanup.capture(game)
            # 已明确确认的正常关窗要另核对两秒连续空闲。按键与点击只重置倒计时，窗口、身份变化仍拦截。
            limit=time.monotonic()+20  # 沿用手动切回原窗口的等待预算，避免持续操作时突然关窗。
            if session_guard.creation_time(target)!=created:
                raise RuntimeError("原游戏进程已变化，保留当前窗口")
            mark=None
            while True:
                official._check(stop)
                require_current()
                if time.monotonic()>=limit:
                    raise RuntimeError("未等到原游戏窗口连续空闲，未关闭")
                # 连续空闲须在同一位置完成。平移后重新计两秒，沿用原关窗许可、窗口和总时限。
                current=desktop.Game.inspect(game.hwnd)
                if current!=game:
                    game=_same_client(stop,game)
                    mark=None
                info=official.input_stamp()
                if desktop.gui.GetForegroundWindow()!=game.hwnd or not info or official._busy():
                    mark=None
                elif mark is None or mark!=info[0]:
                    mark=info[0]
                    due=time.monotonic()+2
                elif time.monotonic()>=due:
                    if (not session_guard.unlocked() or official._image(game.pid)!=(path,created)
                            or official._meta(path.stat())!=meta or session_guard.creation_time(target)!=created
                            or desktop.win32event.WaitForSingleObject(target,0)!=desktop.win32event.WAIT_TIMEOUT
                            or safety.load()!=prefs):
                        raise RuntimeError("关闭前的原实例或文件已变化，未发出请求")
                    current=_same_client(stop,game)
                    if current!=game:
                        game=current
                        mark=None
                        continue
                    latest=official.input_stamp()
                    if (desktop.gui.GetForegroundWindow()!=game.hwnd or not latest
                            or latest[0]!=mark or official._busy()):
                        raise RuntimeError("关闭前的前台或输入状态已变化，未发出请求")
                    official._check(stop)
                    require_current()
                    if time.monotonic()>=limit:
                        raise RuntimeError("关闭核实超时，未发出请求")
                    break
                stop.wait(.04)
            desktop.gui.PostMessage(game.hwnd,desktop.wc.WM_CLOSE,0,0)
            # 每 100 毫秒核对原对象；正常退出可持续数十秒。窗口消失不代表进程已经结束。
            until=time.monotonic()+75
            while time.monotonic()<until:
                official._check(stop)
                result=desktop.win32event.WaitForSingleObject(target,100)
                if result==desktop.win32event.WAIT_OBJECT_0:
                    return "分身游戏已正常退出，原桌面和官方启动器保留。"
                if result!=desktop.win32event.WAIT_TIMEOUT:
                    break
                if seen is not None and not desktop.gui.IsWindow(game.hwnd):
                    outcome=exit_cleanup.follow(seen,target,stop)
                    seen=None
                    if outcome==exit_cleanup.RELEASED:
                        return "已清理分身游戏退出后的原进程，桌面和官方启动器保留。"
                    if outcome==exit_cleanup.NORMAL:
                        return "分身游戏已正常退出，原桌面和官方启动器保留。"
            raise RuntimeError("已发送一次关闭请求，未确认进程退出。请查看分身中的提示。")
        finally:
            target.Close()


def _current(stop,path,game_id,approved,metadata,log,*,observed=None):
    """只接回原窗口。按本单选择主动还原或等本人切回，完整摘要期间只接受同窗平移。"""
    desk_lease.require_here(game_id)
    original=official._image(game_id)
    if observed is not None and original!=observed:
        raise RuntimeError("核实安装期间原游戏实例已变化，未接管")
    if original[0]!=path:
        raise RuntimeError("现有游戏与所选安装目录不一致，未接管")
    pending=getattr(stop,"_maid49_restore_window",None)
    if pending is not None:
        # 只在核过安装位置、版本与原进程后还原本次收到的最小化窗口。绝不拿占位原点绘图或发键。
        window,identity,auto=pending
        if (session_guard.desk is None or desk_lease.is_console() or window.pid!=game_id
                or identity!=(game_id,window.hwnd,original[1],*metadata)
                or getattr(stop,"_maid49_window_identity",None) not in (None,identity)):
            raise RuntimeError("最小化游戏的原进程或文件已变化，未交接")
        stop._maid49_window_identity=identity
        if auto:
            log("已核对原游戏，正在还原最小化窗口。F9 可停止")
        elif desktop.gui.IsIconic(window.hwnd):
            # 只观察本人还原，不沿用占位尺寸，也不因任务默认值替主端决定自动切回。
            log("请在 20 秒内从分身任务栏切回原游戏。F9 可停止")
            until=time.monotonic()+20
            while desktop.gui.IsIconic(window.hwnd):
                official._check(stop)
                if time.monotonic()>=until:
                    raise RuntimeError("等待手动还原原游戏超时，未激活窗口")
                stop.wait(.05)
        official._check(stop)
        initial=desktop.locate_ready(stop,game_id,restore=auto,expected_game=window,restore_log=log)
        stop._maid49_restore_window=None
    else:
        initial=desktop.locate_ready(stop,game_id)
    expected=game_id,initial.hwnd,original[1],*metadata
    bound=getattr(stop,"_maid49_window_identity",None)
    if initial.pid!=game_id or initial.size!=desktop.SIZE or bound is not None and bound!=expected:
        raise RuntimeError("原游戏进程、窗口、文件或尺寸不符，未继续核对")
    for game in official._client_windows(initial,stop,log):
        found=official._read_client(game,stop,original,metadata,approved)
        if found is None:
            continue
        prefs=safety.load()
        prefs.require(False)
        if (prefs.approved!=approved or found.identity!=expected or set(_stable_processes(stop)[0])!={game_id}
                or desktop.input_mismatch(game) or official._image(game_id)!=original
                or official._meta(path.stat())!=metadata or not session_guard.unlocked()):
            raise RuntimeError("请核对分身中的游戏版本、权限和 1920×1080 客户区")
        official._check(stop)
        latest=desktop.Game.inspect(initial.hwnd)
        if (latest.pid,latest.hwnd,latest.size)!=(game_id,initial.hwnd,initial.size):
            raise RuntimeError("原游戏窗口身份或尺寸已变化，未接管")
        if latest==game:
            try:
                game.verify(False)
            except desktop.WindowMoved:
                continue
            return game
    raise RuntimeError("原游戏窗口仍在移动，未交接旧位置")


def reopen_binding(binding,stop,*,handoff_focus=False):
    """把长期计划的原安装证据重新核准为本次分身冷启动。不修改保存的路径、版本、原计划或额度。"""
    lease=session_guard.desk
    if lease is None or desk_lease.is_console() or not isinstance(binding,official.Binding):
        raise RuntimeError("未核实分身原安装，未启动")
    lease.check()
    official._permit(binding,stop)
    # 只接受相对位置完全吻合的原游戏及其官方引导程序。新一轮独立验签，不能借用上轮进程许可。
    base=binding.client.parents[len(_CLIENT.parts)-1]
    if base/_CLIENT!=binding.client:
        raise RuntimeError(official._CHANGED)
    bridge=base/_BRIDGE
    bridge_meta,_=_signature(bridge,_BRIDGE,stop)
    meta,digest=_signature(binding.client,desktop.PROCESS,stop,digest=True)
    if meta!=binding.metadata or digest!=binding.approved or official._running(stop,cold=True)[0]:
        raise RuntimeError("计划中的原游戏已变化或重新打开，未重复启动")
    stamp=ct.c_ulonglong()
    official._KERNEL.GetSystemTimeAsFileTime(ct.byref(stamp))
    lease.check()
    if session_guard.desk is not lease or stamp.value<=binding.after:
        raise RuntimeError("分身或本轮开始时刻无法核实，未启动")
    return official.ColdBinding(binding.boot,binding.panel,binding.files,binding.client,binding.approved,
                                meta,stamp.value,bridge,bridge_meta,handoff_focus=handoff_focus is True)


def open_game(stop,log,chosen=None,game_dir=None,*,panel_only=False,verify_pid=None,handoff_focus=False):
    """只在已配对的子端处理本次点击。可选只打开正版启动器，绝不按登录、更新、领取或消费。"""
    lease=session_guard.desk
    if lease is None or desk_lease.is_console():
        raise RuntimeError("只有接入分身的阿芙能使用这里的游戏入口")
    lease.check()
    return _open_checked(stop,log,chosen,game_dir,panel_only=panel_only,verify_pid=verify_pid,console=None,
                         handoff_focus=handoff_focus is True and not panel_only and verify_pid is None)


def for_task(stop,log,notify,key,settings,locations,*,day):
    """在本地玩家已确认的任务内准备新游戏。现有游戏按原入口接手，接局、核对奖励绝不另开。"""
    from modules.management.orchestration import job_catalog
    from modules.management.daily_plan import routine_cycle
    official._check(stop)
    if job_catalog.needs_scene(key,settings):
        return None
    games=desktop.game_pids()
    if len(games)>1:
        raise RuntimeError("发现多个客户端，未启动游戏")
    if games:
        # 只有本机新任务能清理上次退出后留下的进程。远端和接局绝不凭进程号代为关窗。
        if session_guard.desk is not None or not desk_lease.is_console():
            return None
        from modules.session.lifecycle import client_exit
        if not client_exit.prepare(stop,log,notify,next(iter(games)),locations,day):
            return None
        routine_cycle._guard(stop,day)
    # 路径来自本次主界面或本地分身界面，只保存在当前进程。新任务不能据此打开另一个 Windows 会话。
    chosen,folder=installation(locations)
    if session_guard.desk is not None:
        game=open_game(stop,log,chosen,folder,handoff_focus=settings.focus_game)
    else:
        if not desk_lease.is_console() or not session_guard.unlocked():
            raise RuntimeError("当前不是已解锁的本机前台桌面，未启动游戏")
        console=desk_lease._session(os.getpid())
        log("前台没有游戏，正在核对官方启动器和原安装目录")
        game=_open_checked(stop,log,chosen,folder,panel_only=False,verify_pid=None,console=console,
                           notify=notify,focus=settings.focus_game)
    official._check(stop)
    if game is None or game!=getattr(stop,"_maid49_opened",None):
        # 查安装期间游戏恰好已由玩家打开时，只走既有窗口预检，不把旧进程标成新启动。
        return None
    return game,stop._maid49_opened_identity,stop._maid49_boot


def _stable_processes(stop,*,cold=False,bridges=None):
    """遇到启动器交接中的双进程时仅重查进程，首个重查立即进行。真实跨桌面、权限和多开错误原样传递。"""
    seen=None
    for number in range(retrying.MAX_RETRIES+1):
        official._check(stop)
        try:
            games,panels=official._running(stop,cold=cold,bridges=bridges)
        except official._PanelTransition as error:
            if seen is not None and error.client!=seen:
                raise RuntimeError("双面板交接时原游戏已变化，未重新启动") from error
            seen=error.client
            delay=retrying.retry_delay(number+1)
            if delay is None:
                raise
            if delay:
                official._wait_checked(stop,delay)
            continue
        if seen is not None and (set(games)!={seen[0]} or official._image(seen[0])!=seen[1]):
            raise RuntimeError("双面板交接时原游戏已退出或更换，未重新启动")
        return games,panels


def _wait_bridge(stop,log,binding,pending):
    """官方引导已先于本单运行，只观察同安装路径、同会话的新客户端。引导消失或超时也不补发启动。"""
    path,created=pending.image
    if path!=binding.bridge or not official._bridge_unchanged(path,binding.bridge_meta):
        raise RuntimeError("正在运行的引导程序与原安装不符，未重复启动")
    log("官方引导已经运行，等待同一安装目录的游戏窗口，不重复启动")
    until=time.monotonic()+official._LAUNCH_SECONDS
    client_until=None
    fixed=pending.client
    handle=last=stable_since=None
    with desktop.exclusive():
        while time.monotonic()<(client_until or until):
            official._check(stop)
            binding.check_desktop()
            if not session_guard.unlocked():
                raise RuntimeError("启动交接时桌面已锁定，未继续")
            games,panels=_stable_processes(stop,bridges=[pending])
            if panels and official._image(next(iter(panels)))[0]!=binding.panel:
                raise RuntimeError("启动交接时官方面板发生变化，未继续")
            if games:
                pid,=games
                image=official._image(pid)
                if image[0]!=binding.client or image[1]<=created or fixed and fixed!=(pid,image):
                    raise RuntimeError("引导后的游戏身份或时间不符，未操作")
                fixed=pid,image
                if client_until is None:
                    client_until=official._client_deadline(binding,stop,log,until,fixed)
                try:
                    game=_visible_game(stop,pid,console=binding.console)
                except WindowPending:
                    game=None
                if game and handle is not None and game.hwnd!=handle:
                    raise RuntimeError("引导交接期间原游戏窗口变化，未重新选择")
                if (game and game.size==desktop.SIZE and
                        (desktop.gui.GetForegroundWindow()==game.hwnd or official._defer_focus(binding,game))):
                    handle=game.hwnd
                    if last!=game:
                        last,stable_since=game,time.monotonic()
                    # 与正式冷启动一致，等待临时片头窗口过渡，不把首张 1080p 窗口交给执行器。
                    mark=official.input_stamp()
                    if (time.monotonic()-stable_since<4 or not mark or mark[1]<official._DESK_QUIET or official._busy()):
                        official._wait_checked(stop,.25)
                        continue
                    official._permit(binding,stop)
                    checked=official._read_client(game,stop,image,binding.metadata,binding.approved)
                    if checked is None:
                        # 继续本次原窗观察，保留固定句柄与原进程，不续时或重发启动。
                        last=stable_since=None
                        log("引导后的原窗口在核对版本时移动，重新等待稳定。")
                        continue
                    current,_=_stable_processes(stop,bridges=[pending])
                    if (checked.digest!=binding.approved or checked.identity[2]!=image[1]
                            or checked.identity[3:]!=binding.metadata or official._image(pid)!=image
                            or set(current)!={pid} or not session_guard.unlocked()):
                        raise RuntimeError("交接时当前游戏文件或窗口发生变化，未接管")
                    latest=official.input_stamp()
                    if not latest or mark[0]!=latest[0] or official._busy():
                        last=stable_since=None
                        continue
                    try:
                        game.verify(foreground=not official._defer_focus(binding,game))
                    except desktop.FocusLost:
                        last=stable_since=None
                        continue
                    except desktop.WindowMoved as error:
                        clicks.channel_failed(error,log)
                        last=stable_since=None
                        continue
                    official._check(stop)
                    if time.monotonic()>=client_until:
                        break
                    stop._maid49_opened=game
                    stop._maid49_opened_identity=checked.identity
                    stop._maid49_boot=binding.boot
                    return game
                last=stable_since=None
            elif fixed:
                raise RuntimeError("游戏启动后已退出，未重复启动")
            official._wait_checked(stop,.25)
    official._check(stop)
    raise RuntimeError(official._CLIENT_TIMEOUT if client_until is not None else "等待游戏启动超时，未重复启动")


def _open_checked(stop,log,chosen,game_dir,*,panel_only,verify_pid,console,notify=None,focus=True,handoff_focus=False):
    """两端共用签名、版本和唯一启动入口。不得把本机控制台当作失去许可后的替代执行端。"""
    lease=session_guard.desk
    bridges=[]
    games,panels=_stable_processes(stop,bridges=bridges)
    if verify_pid is not None and set(games)!={verify_pid}:
        raise RuntimeError("原分身游戏已退出或发生变化，本次只核实画面，不另开游戏")
    # 验签和摘要耗时期间进程号可能复用。已见本体先锁住映像及创建时刻，禁止交给后来者。
    observed=official._image(next(iter(games))) if games and not panel_only else None
    if panels:
        panel=official._image(next(iter(panels)))[0]
        boot=Path(chosen) if chosen else panel.parent.parent/official._BOOT
    else:
        boot=Path(chosen) if chosen else _detect(stop)
        panel=official._manual(boot,stop)
    with official._pair(boot,panel,stop) as files:
        if panel_only:
            # 仅在玩家明确按下「只开启动器」后调用一次。不会识别或点击其中的任何按钮。
            with desktop.exclusive():
                if bridges or any(official._running(stop,cold=True)):
                    raise RuntimeError("已有游戏或官方启动器，请在分身中查看现有窗口")
                official._check(stop)
                subprocess.Popen([str(boot),"--from-shortcut"],cwd=str(boot.parent),shell=False)
                return None
    prefs=safety.load()
    prefs.require(False)
    base=Path(game_dir) if game_dir else boot.parent/"Silver Palace"
    client=base/_CLIENT
    bridge=base/_BRIDGE
    if not client.is_file() or not bridge.is_file():
        raise RuntimeError("未找到游戏本体，请选包含 SilverPalaceClient.exe 的原游戏目录")
    log("正在核实游戏签名、文件摘要和桌面归属")
    bridge_meta,_=_signature(bridge,_BRIDGE,stop)
    meta,actual=_signature(client,desktop.PROCESS,stop,digest=True)
    if actual!=prefs.approved:
        raise RuntimeError("游戏版本有变化，请本人启动游戏后在「安全与隐私」重新确认")
    if games:
        return _current(stop,client,next(iter(games)),prefs.approved,meta,log,observed=observed)
    stamp=ct.c_ulonglong()
    official._KERNEL.GetSystemTimeAsFileTime(ct.byref(stamp))
    binding=official.ColdBinding(boot,panel,files,client,prefs.approved,meta,stamp.value,bridge,bridge_meta,
                                 console,focus,handoff_focus=handoff_focus)
    binding.check_desktop()
    # 共用原有双帧、按钮笔画、前台、独立松键进程和限时看护，不另写坐标点击器。
    try:
        latest=_stable_processes(stop,cold=True,bridges=bridges)
        if bridges:
            if latest[0]:
                pid=next(iter(latest[0]))
                bridges[0].client=(pid,official._image(pid))
            raise bridges[0]
        if latest[0]:
            # 本人或官方面板先拉起了游戏。只接已经核实的那个进程，不能再调用启动器。
            return _current(stop,client,next(iter(latest[0])),prefs.approved,meta,log)
        if latest[1]!=panels:
            raise RuntimeError("启动状态已变化，未重复打开游戏")
        game=official.launch(binding,stop,log,notify=notify)
    except official._BridgePending as pending:
        # 前台已有引导时也需恢复同一新游戏的焦点。先封住所有启动入口，再沿用新窗口核实。
        if console is not None:
            game=official.launch(binding,stop,log,notify=notify,pending=pending)
        else:
            game=_wait_bridge(stop,log,binding,pending)
    desk_lease.require_here(game.pid)
    # 最后一次交接仍可能移窗。只在完整的新进程凭据成立后更新原点，不重走启动流程。
    try:
        deferred=official._defer_focus(binding,game)
        game.verify(foreground=not deferred)
    except desktop.WindowMoved as error:
        clicks.channel_failed(error,log)
        identity=getattr(stop,"_maid49_opened_identity",None)
        if game is not getattr(stop,"_maid49_opened",None) or not identity:
            raise
        for number in range(1,retrying.MAX_RETRIES+1):
            official._wait_checked(stop,retrying.retry_delay(number))
            latest=desktop.Game.inspect(game.hwnd)
            if (latest.pid,latest.hwnd,latest.size)!=(game.pid,game.hwnd,game.size):
                raise
            try:
                latest.verify(foreground=not official._defer_focus(binding,latest))
                if safety.client(latest,hash_file=False).identity!=identity:
                    raise RuntimeError("交接时原游戏身份已变化，未继续") from error
                deferred=official._defer_focus(binding,latest)
                latest.verify(foreground=not deferred)
            except desktop.WindowMoved:
                continue
            stop._maid49_opened=game=latest
            break
        else:
            raise
    binding.check_desktop()
    if game.size!=desktop.SIZE or lease is not None and not lease.alive():
        raise RuntimeError("本轮游戏窗口不再符合当前桌面要求")
    if deferred:
        log("分身原游戏窗口和版本已核实，交给本次任务自动切回，取得前台后再核对画面。")
    return game
