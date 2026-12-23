"""阿芙共用的官方游戏入口。核对原安装与本次执行桌面，前台和分身绝不互相代发操作。"""
import ctypes as ct
import hashlib
import os
from pathlib import Path
import subprocess
import time
import winreg

import desktop
import vision
from devtools import desk_lease,game_launcher as official,safety,session_guard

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
    if len(matches)!=1 or desktop.gui.IsIconic(matches[0].hwnd) and not (allow_iconic and console is not None):
        raise RuntimeError("未找到唯一可见游戏主窗，请查看原游戏")
    game=matches[0]
    if desktop.input_mismatch(game):
        raise RuntimeError("游戏与执行器权限不匹配或无法核实")
    if min(game.size)<=0 and not (allow_iconic and console is not None and desktop.gui.IsIconic(game.hwnd)):
        raise WindowPending("游戏正在建立客户区")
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
            or _visible_game(watch.stop,game.pid,console=binding.console)!=game
            or frame!=gui.GetWindowRect(game.hwnd) or gui.GetForegroundWindow()!=game.hwnd
            or not gui.IsWindowEnabled(game.hwnd)):
        raise RuntimeError("适配前游戏原窗口发生变化，已保留现场")
    current=official.input_stamp()
    if not current or current[0]!=mark[0] or official._busy():
        return False
    official._permit(binding,watch.stop)
    watch.check(passive=True)
    # 只请求一次，不抢前台、不覆盖置顶层次。调用后由主循环等同句柄的真实客户区和稳定性回读。
    gui.SetWindowPos(game.hwnd,0,left+(right-left-w)//2,top+(bottom-top-h)//2,w,h,
                     desktop.wc.SWP_NOACTIVATE|desktop.wc.SWP_NOZORDER|desktop.wc.SWP_ASYNCWINDOWPOS)
    return True


def inspect_window(stop):
    """核同会话、路径、发行签名、已确认摘要、进程创建时间和窗口。返回内存快照，供状态展示和单次关窗。"""
    with desktop.exclusive():
        games,_=_stable_processes(stop)
        if len(games)!=1:
            raise RuntimeError("分身中没有唯一的游戏进程")
        pid=next(iter(games))
        original=official._image(pid)
        for number in range(vision.MAX_RETRIES+1):
            try:
                game=_visible_game(stop,pid)
                break
            except WindowPending:
                if number>=vision.MAX_RETRIES:
                    raise
                stop.wait(number)
                official._check(stop)
                if official._image(pid)!=original:
                    raise RuntimeError("分身游戏进程已经变化，未操作")
        path,created=official._image(pid)
        if (path,created)!=original:
            raise RuntimeError("分身游戏进程已经变化，未操作")
        if tuple(s.casefold() for s in path.parts[-4:])!=tuple(s.casefold() for s in _CLIENT.parts):
            raise RuntimeError("当前进程不是原安装目录的游戏主程序")
        meta,digest=_signature(path,desktop.PROCESS,stop,digest=True)
        if (digest!=safety.load().approved or official._image(pid)!=(path,created)
                or _visible_game(stop,pid)!=game or not session_guard.unlocked()):
            raise RuntimeError("核对中游戏窗口或版本已变化")
        return game,path,created,meta,digest,time.monotonic()


def normal_close(snapshot,stop):
    """仅关闭最近核实的分身游戏。只向原窗口投递一次正常关窗请求，确认框交给本人，不强退或补发。"""
    if snapshot is None:
        raise RuntimeError("请先核对一次分身窗口")
    game,path,created,meta,digest,stamp=snapshot
    # 两分钟只用于核对窗口与发出一次请求之间的有效期，任何其他操作都会丢弃快照。
    if not 0<=time.monotonic()-stamp<=120:
        raise RuntimeError("窗口核对已过期，请重新核对")
    with desktop.exclusive():
        official._check(stop)
        prefs=safety.load()
        prefs.require(False)
        if prefs.approved!=digest or _signature(path,desktop.PROCESS,stop,digest=True)!=(meta,digest):
            raise RuntimeError("游戏文件或版本许可已变化，未关闭")
        rights=desktop.wc.SYNCHRONIZE|desktop.wc.PROCESS_QUERY_LIMITED_INFORMATION
        target=desktop.win32api.OpenProcess(rights,False,game.pid)
        try:
            # 已明确确认的正常关窗要另核对两秒连续空闲。按键与点击只重置倒计时，窗口、身份变化仍拦截。
            limit=time.monotonic()+20  # 沿用手动切回原窗口的等待预算，避免持续操作时突然关窗。
            if session_guard.creation_time(target)!=created:
                raise RuntimeError("原游戏进程已变化，保留当前窗口")
            mark=None
            while True:
                official._check(stop)
                if time.monotonic()>=limit:
                    raise RuntimeError("未等到原游戏窗口连续空闲，未关闭")
                info=official.input_stamp()
                if desktop.gui.GetForegroundWindow()!=game.hwnd or not info or official._busy():
                    mark=None
                elif mark is None or mark!=info[0]:
                    mark=info[0]
                    due=time.monotonic()+2
                elif time.monotonic()>=due:
                    break
                stop.wait(.04)
            latest=official.input_stamp()
            if (not session_guard.unlocked() or official._image(game.pid)!=(path,created)
                    or game!=_visible_game(stop,game.pid) or desktop.gui.GetForegroundWindow()!=game.hwnd
                    or desktop.win32event.WaitForSingleObject(target,0)!=desktop.win32event.WAIT_TIMEOUT
                    or safety.load()!=prefs or not latest or latest[0]!=mark or official._busy()):
                raise RuntimeError("关闭前的原窗口状态已变化，未发出请求")
            official._check(stop)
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
            raise RuntimeError("已发送一次关闭请求，未确认进程退出。请查看分身中的提示。")
        finally:
            target.Close()


def _current(stop,path,game_id,approved):
    """只认现有的同桌面唯一窗口，路径、权限、尺寸和已确认版本必须同时一致。仅核实，不切前台。"""
    desk_lease.require_here(game_id)
    original=official._image(game_id)
    if original[0]!=path:
        raise RuntimeError("现有游戏与所选安装目录不一致，未接管")
    game=desktop.locate_ready(stop,game_id)
    found=safety.client(game)
    if (game.size!=desktop.SIZE or desktop.input_mismatch(game) or found.digest!=approved
            or official._image(game_id)!=original or set(_stable_processes(stop)[0])!={game.pid}
            or not session_guard.unlocked()):
        raise RuntimeError("请核对分身中的游戏版本、权限和 1920×1080 客户区")
    official._check(stop)
    return game


def confirm_picture(game,stop,log):
    """仅在明确启动后检查同一前台客户区两次。既有后台窗口只核实归属，不抢焦点、不截其他程序。"""
    official._check(stop)
    if desktop.gui.GetForegroundWindow()!=game.hwnd:
        # 只等系统把刚打开的游戏带到前台，焦点尚未交回时不取图、不抢焦点。
        for seconds in (0,1,2,3):
            stop.wait(seconds)
            official._check(stop)
            game.verify(False)
            if desktop.gui.GetForegroundWindow()==game.hwnd:
                break
        else:
            return False
    with desktop.exclusive():
        # 只读控制器不抢焦点。失焦作废当前样本，按 F9、权限或原窗口身份变化仍立即交回。
        reader=desktop.Controller(game,stop,log,writable=False,timeout=18)
        reader._picture_only=True
        import vision
        start=time.monotonic()
        passed=0
        # 两处 384×216 局部取自 1080p 中央和右下内容区，避开左下身份区与窗口边缘。
        boxes=((768,432,1152,648),(1344,702,1728,918))
        while time.monotonic()-start<17:
            official._check(stop)
            try:
                reader.check()
                # 连续两帧有纹理才读取完整遮罩客户区。使用同一个只读控制器，不嵌套另一个停止来源。
                visible=any(reader._strip(box,(384,216))[::8,::8].std()>=3 for box in boxes)
                passed=passed+1 if visible else 0
                if passed>=2:
                    frame=reader._pixels()
                    reader.check()
                    official._check(stop)
                    return frame.shape[:2]==(1080,1920)
            except (desktop.FocusLost,desktop.Obscured):
                reader._check_stop()
                passed=0
            except RuntimeError as error:
                if not vision.dark_frame(error):
                    raise
                passed=0
            stop.wait(.30)
    raise RuntimeError("已找到分身游戏窗口，但未读到可用画面。请检查黑屏、遮挡或远程会话兼容性")


# 首帧作比较基准，再以 0.9 秒为间隔复查十二次。两端进度与报告共用同一份分母。
SAMPLE_COUNT=13


def sample_title(index):
    """按当前正在检查的组号生成两端共用的短标题。组号不代表该组画面已读到。"""
    return f"正在核实游戏画面 · 第 {index} / {SAMPLE_COUNT} 组"


def motion(game,stop,log,*,sampled):
    """按明确请求比较同一游戏的两处局部画面。回调只报告组号，返回可读和变化计数，始终不留图。"""
    # 中部与右侧分别覆盖场景和环境动画，避开底部账号区与窗口边框。只保留上一帧的缩小副本。
    boxes=((600,340,1120,640),(1250,530,1700,830))
    previous=None
    changed=readable=0
    start=time.monotonic()
    log("正在比较分身内的局部画面。可继续使用主桌面，查看分身也不会中断任务。")
    with desktop.exclusive():
        reader=desktop.Controller(game,stop,log,writable=False,timeout=20)
        reader._picture_only=True
        # 13 组样本间约 0.9 秒，粗测连续变化而非实时帧率。每小段都重新核实停止和同一窗口。
        for index in range(SAMPLE_COUNT):
            due=start+index*.9
            while time.monotonic()<due:
                reader.check(False)
                stop.wait(min(.05,max(0,due-time.monotonic())))
            # 到了本组的真实采样时间才更新进度。当前帧即使被遮挡，也只在报告中计作不可读。
            sampled(index+1)
            try:
                reader.check()
                desk_lease.require_here(game.pid)
                sample=tuple(reader._strip(box,(96,54))[:,:,:3].astype("int16") for box in boxes)
                reader.check()
            except (desktop.FocusLost,desktop.Obscured):
                # 采样中短暂失焦不计作可读，也不把窗口回来后的第一张与切换前一张相比较。
                reader._check_stop()
                previous=None
                continue
            # 至少一处有可分辨纹理；多于 1% 的像素变化超过 8 级才计入，避免单像素噪声。
            if any(float(part.std())>=3 for part in sample):
                readable+=1
                if previous is not None and any(float((abs(a-b).max(axis=2)>8).mean())>.01
                                                for a,b in zip(sample,previous)):
                    changed+=1
                previous=sample
            else:
                previous=None
    seconds=round(time.monotonic()-start)
    hint="观察到持续变化" if readable>=11 and changed>=8 else "画面变化不足，需核实当前场景"
    return f"1920×1080 · {seconds} 秒，{readable}/{SAMPLE_COUNT} 组可读，{changed}/{SAMPLE_COUNT-1} 次画面变化。{hint}。"


def reopen_binding(binding,stop):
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
                                meta,stamp.value,bridge,bridge_meta)


def open_game(stop,log,chosen=None,game_dir=None,*,panel_only=False,verify_pid=None):
    """只在已配对的子端处理本次点击。可选只打开正版启动器，绝不按登录、更新、领取或消费。"""
    lease=session_guard.desk
    if lease is None or desk_lease.is_console():
        raise RuntimeError("只有接入分身的阿芙能使用这里的游戏入口")
    lease.check()
    return _open_checked(stop,log,chosen,game_dir,panel_only=panel_only,verify_pid=verify_pid,console=None)


def for_task(stop,log,notify,key,settings,locations,*,day):
    """在本地玩家已确认的任务内准备新游戏。现有游戏按原入口接手，接局、核对奖励绝不另开。"""
    from devtools import job_catalog,routine_cycle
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
        from devtools import client_exit
        if not client_exit.prepare(stop,log,notify,next(iter(games)),locations,day):
            return None
        routine_cycle._guard(stop,day)
    # 路径来自本次主界面或本地分身界面，只保存在当前进程。新任务不能据此打开另一个 Windows 会话。
    chosen,folder=installation(locations)
    if session_guard.desk is not None:
        game=open_game(stop,log,chosen,folder)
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
    for number in range(vision.MAX_RETRIES+1):
        official._check(stop)
        try:
            return official._running(stop,cold=cold,bridges=bridges)
        except official._PanelTransition:
            if number==vision.MAX_RETRIES:
                raise
            if number:
                stop.wait(number)


def _wait_bridge(stop,log,binding,pending):
    """官方引导已先于本单运行，只观察同安装路径、同会话的新客户端。引导消失或超时也不补发启动。"""
    path,created=pending.image
    if path!=binding.bridge or not official._bridge_unchanged(path,binding.bridge_meta):
        raise RuntimeError("正在运行的引导程序与原安装不符，未重复启动")
    log("官方引导已经运行，等待同一安装目录的游戏窗口，不重复启动")
    until=time.monotonic()+120  # 与正式启动等待相同，兼容首次着色器编译。
    fixed=None
    handle=last=stable_since=None
    with desktop.exclusive():
        while time.monotonic()<until:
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
                try:
                    game=_visible_game(stop,pid,console=binding.console)
                except WindowPending:
                    game=None
                if game and handle is not None and game.hwnd!=handle:
                    raise RuntimeError("引导交接期间原游戏窗口变化，未重新选择")
                if game and game.size==desktop.SIZE and desktop.gui.GetForegroundWindow()==game.hwnd:
                    handle=game.hwnd
                    if last!=game:
                        last,stable_since=game,time.monotonic()
                    # 与正式冷启动一致，等待临时片头窗口过渡，不把首张 1080p 窗口交给执行器。
                    mark=official.input_stamp()
                    if (time.monotonic()-stable_since<4 or not mark or mark[1]<official._DESK_QUIET or official._busy()):
                        stop.wait(.25)
                        continue
                    official._permit(binding,stop)
                    checked=safety.client(game)
                    current,_=_stable_processes(stop,bridges=[pending])
                    if (checked.digest!=binding.approved or checked.identity[2]!=image[1]
                            or checked.identity[3:]!=binding.metadata or official._image(pid)!=image
                            or set(current)!={pid} or not session_guard.unlocked()):
                        raise RuntimeError("交接时当前游戏文件或窗口发生变化，未接管")
                    latest=official.input_stamp()
                    if (not latest or mark[0]!=latest[0] or official._busy()
                            or desktop.gui.GetForegroundWindow()!=handle):
                        last=stable_since=None
                        continue
                    game.verify()
                    stop._maid49_opened=game
                    stop._maid49_opened_identity=checked.identity
                    stop._maid49_boot=binding.boot
                    return game
                last=stable_since=None
            elif fixed:
                raise RuntimeError("游戏启动后已退出，未重复启动")
            stop.wait(.25)
    raise RuntimeError("等待游戏启动超时，未重复启动")


def _open_checked(stop,log,chosen,game_dir,*,panel_only,verify_pid,console,notify=None,focus=True):
    """两端共用签名、版本和唯一启动入口。不得把本机控制台当作失去许可后的替代执行端。"""
    lease=session_guard.desk
    bridges=[]
    games,panels=_stable_processes(stop,bridges=bridges)
    if verify_pid is not None and set(games)!={verify_pid}:
        raise RuntimeError("原分身游戏已退出或发生变化，本次只核实画面，不另开游戏")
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
        return _current(stop,client,next(iter(games)),prefs.approved)
    stamp=ct.c_ulonglong()
    official._KERNEL.GetSystemTimeAsFileTime(ct.byref(stamp))
    binding=official.ColdBinding(boot,panel,files,client,prefs.approved,meta,stamp.value,bridge,bridge_meta,console,focus)
    binding.check_desktop()
    # 共用原有双帧、按钮笔画、前台、独立松键进程和限时看护，不另写坐标点击器。
    try:
        latest=_stable_processes(stop,cold=True,bridges=bridges)
        if bridges:
            raise bridges[0]
        if latest[0]:
            # 本人或官方面板先拉起了游戏。只接已经核实的那个进程，不能再调用启动器。
            return _current(stop,client,next(iter(latest[0])),prefs.approved)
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
    game.verify()
    binding.check_desktop()
    if game.size!=desktop.SIZE or lease is not None and not lease.alive():
        raise RuntimeError("本轮游戏窗口不再符合当前桌面要求")
    return game
