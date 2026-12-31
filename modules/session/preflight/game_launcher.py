"""长时日常和桌面分身共用的一次性官方启动流程，不保存启动器路径或登录资料。"""
from modules.recovery import clicks, incidents, retrying, run_trace
from contextlib import contextmanager
import ctypes as ct
from ctypes import wintypes as wt
from dataclasses import dataclass, replace
import hashlib
import msvcrt
import ntpath
import os
from pathlib import Path
import re
import stat
import subprocess
import threading
import time
from uuid import UUID

from modules.control import desktop
from modules.control.vision import position, vision
from modules.control import input_release
from modules.management.orchestration import run_history
from modules.control import safety, session_guard
from modules.background import desk_lease
from modules.session.preflight import arrival, startup_window
from modules.control.input_guard import MODIFIERS
from modules.vine.strategy.vine_focus import input_stamp


# 国服官方快捷方式只指向根入口，真正显示窗口的是同根四段数字版本目录下的程序。
_BOOT = "Launcher.exe"
_PANEL = "SilverPalaceLauncherCN.exe"
_VERSION = re.compile(r"[0-9]{1,5}(?:\.[0-9]{1,5}){3}")
_SELECT = "请先打开白银之城官方启动器，或手动选择其安装目录中的 Launcher.exe"
_CHANGED = "官方启动器或客户端已变化，请本人核实后重新开始"
# 面板、引导和启动按钮共用原两分钟。仅见到唯一的正式客户端后另计窗口等待。
_LAUNCH_SECONDS=120
_CLIENT_TIMEOUT="等待游戏启动超时，原游戏窗口仍未就绪，未重复启动"
_GUI = desktop.gui
_KERNEL = ct.WinDLL("kernel32", use_last_error=True)
# 仅读取当前输入桌面的 Windows 桌面窗口。按 HWND 位宽取值，不能用固定进程号认定重启后的桌面。
_SHELL_WINDOW=ct.WinDLL("user32",use_last_error=True).GetShellWindow
_SHELL_WINDOW.argtypes=()
_SHELL_WINDOW.restype=wt.HWND
# 当前打包的 win32gui 未导出此函数。按 Windows 的 HWND 签名查询组件是否另有活动弹窗。
_ACTIVE_POPUP=ct.WinDLL("user32",use_last_error=True).GetLastActivePopup
_ACTIVE_POPUP.argtypes=(wt.HWND,)
_ACTIVE_POPUP.restype=wt.HWND


@dataclass(frozen=True, slots=True, repr=False)
class Binding:
    """仅由 prepare 生成。两个入口的路径、身份与摘要以及本人已确认的客户端只留在内存中。"""
    boot: Path
    panel: Path
    files: tuple
    client: Path
    approved: str
    original: tuple

    @property
    def metadata(self):
        """返回原游戏实测的文件身份，不依赖当前路径再次推断。"""
        return self.original[3:]

    @property
    def after(self):
        """重开时必须晚于原进程的创建时间。"""
        return self.original[2]


@dataclass(frozen=True,slots=True,repr=False)
class ColdBinding:
    """没有旧游戏进程时的真实文件证据。独立记录核实时刻，不伪造原进程或窗口。"""
    boot: Path
    panel: Path
    files: tuple
    client: Path
    approved: str
    metadata: tuple
    after: int
    bridge: Path
    bridge_meta: tuple
    # 仅用户主动发起的主桌面新任务携带本机控制台会话号。分身始终依赖真实连接，不得回落到主桌面。
    console: int | None=None
    # 自动拉起官方面板与接手新游戏分开。手动切回的任务不申请激活新游戏。
    focus: bool=True
    # 只允许本单已勾选自动切回的分身任务交给正式控制器求焦。工具和单独启动不继承。
    handoff_focus: bool=False

    def check_desktop(self):
        """复核准备时的桌面类型和会话。主桌面检查实际控制台，子桌面继续检查原有独立许可。"""
        if self.console is None:
            if session_guard.desk is None or desk_lease.is_console():
                raise RuntimeError("没有本次分身授权")
            session_guard.desk.check()
        elif (session_guard.desk is not None or not desk_lease.is_console()
              or self.console!=desk_lease._session(os.getpid())):
            raise RuntimeError("本轮前台启动桌面已变化，未切换执行位置")


def _stop_key(stop,lease,reason="cancelled"):
    """保留本轮最先确认的故障和真实 F9 来源。主页停止与同单备用停止均属于本人撤销。"""
    if getattr(stop,"_maid49_f9",False) or lease is not None and lease.f9_requested:
        return "f9"
    if reason not in ("cancelled","entry_lost"):
        return reason
    if lease is not None and lease.reason in ("主桌面已停止","子端请求停止","子端停止","查看器备用停止"):
        return "cancelled"
    if getattr(stop,"_maid49_focus_fault",False):
        return "watchdog"
    if getattr(stop,"_maid49_entry_lost",False) or lease is not None and lease.reason:
        return "entry_lost"
    return reason


def _check_liveness(stop):
    """只读预查不读取主桌面键盘。子端撤权依据本地原许可归因。"""
    cancelled=stop.is_set()
    if cancelled or not session_guard.launcher_alive():
        key=_stop_key(stop,session_guard.desk,"cancelled" if cancelled else "entry_lost")
        if key=="f9":
            if not getattr(stop,"_maid49_f9",False):
                session_guard.mark_f9(stop)
        else:
            if key=="entry_lost":
                stop._maid49_entry_lost=True
            stop.set()
        raise desktop.Stopped(desktop.STOP_MESSAGES[key])


def _check(stop):
    """在执行游戏启动的桌面检查 F9、停止事件和便携入口，已撤销时抛出急停异常。"""
    if desktop.USER.GetAsyncKeyState(desktop.wc.VK_F9) & 0x8001:
        session_guard.mark_f9(stop)
        raise desktop.Stopped(desktop.STOP_MESSAGES["f9"])
    _check_liveness(stop)


def _wait_checked(stop,seconds):
    """独立热键看护尚未建立时也分段检查 F9，沿用调用处本轮退避时间。"""
    end=time.monotonic()+seconds
    while True:
        _check(stop)
        left=end-time.monotonic()
        if left<=0:
            return
        stop.wait(min(.05,left))


class _Entry(ct.Structure):
    """Windows PROCESSENTRY32W。只取进程名、进程号和父进程号，堆地址随指针宽度对齐。"""
    _fields_ = [("size", wt.DWORD), ("usage", wt.DWORD), ("pid", wt.DWORD),
                ("heap", ct.c_size_t), ("module", wt.DWORD), ("threads", wt.DWORD),
                ("parent", wt.DWORD), ("priority", wt.LONG), ("flags", wt.DWORD),
                ("exe", wt.WCHAR * 260)]


class _PanelTransition(RuntimeError):
    """官方入口唤起已运行的启动器时，可能瞬间出现两个同名进程。期间禁止选择或输入。"""
    client=None


class _BridgePending(RuntimeError):
    """官方引导程序已在运行。只允许等它交接给原游戏，不能另外发出启动请求。"""

    def __init__(self,pid):
        """记录同一会话中已见的引导进程及创建时刻，传递给只读交接，不记录路径到日志。"""
        super().__init__("游戏引导进程仍在运行，未重复启动")
        self.pid=pid
        self.image=_image(pid)
        self.client=None  # 同次枚举也已见到本体时，由交接方绑定原实例。


class _DeskInput(RuntimeError):
    """启动器临按依据已失效。只带判定时已有的布尔值，不保留按键、位置或窗口内容。"""

    def __init__(self,message,**facts):
        super().__init__(message)
        self.facts=facts


# 分身里有人操作时等键鼠松开再找原面板，避免与玩家拖动鼠标竞争。
_DESK_QUIET=.5


class _ButtonChanged(RuntimeError):
    """仅限原窗口内实际按下之前的按钮笔画变化。返回启动器的双帧取证，不重放点击。"""


def _running(stop,*,cold=False,watch=None,host_probe=False,bridges=None,observe_panels=False):
    """按本次启动类型和看护检查进程，返回游戏与启动器的父进程表。host_probe 只供主端展开前查冲突。"""
    # 主端只枚举进程，不能让别的应用刚按过的 F9 取消分身。真正启动及所有子端检查仍用本桌面 F9。
    check=_check_liveness if host_probe and cold and watch is None and session_guard.desk is None else _check
    check(stop)
    # 主端复用已断开的本机子会话时，允许那个桌面的原进程留给子端复核。其他会话仍是冲突。
    resume_session=None
    if check is _check_liveness:
        from modules.background import desk_bus
        resume_session=desk_bus.current_child()
    _KERNEL.CreateToolhelp32Snapshot.restype = wt.HANDLE
    snap = _KERNEL.CreateToolhelp32Snapshot(2, 0)  # TH32CS_SNAPPROCESS
    if snap == ct.c_void_p(-1).value:
        raise RuntimeError("无法检查游戏进程")
    games, panels = {}, {}
    cold_bridge=None
    try:
        row = _Entry()
        row.size = ct.sizeof(row)
        valid = _KERNEL.Process32FirstW(wt.HANDLE(snap), ct.byref(row))
        # 常见快照含数百个无关进程。逐条响应已锁存的停止，按本地看护的 15 毫秒节拍查热键和许可。
        probe_at=time.monotonic()+.015
        while valid:
            if stop.is_set() or time.monotonic()>=probe_at:
                check(stop)
                probe_at=time.monotonic()+.015
            name = row.exe.casefold()
            # 不能只枚举本桌面再把其他会话误当空闲。跨会话的引导器也可能转发启动请求。
            if name in (desktop.PROCESS,_PANEL.casefold(),"silverpalaceclient.exe"):
                if resume_session is not None and desk_lease._session(row.pid)==resume_session:
                    valid=_KERNEL.Process32NextW(wt.HANDLE(snap),ct.byref(row))
                    continue
                desk_lease.require_here(row.pid)
            if name=="silverpalaceclient.exe" and bridges is not None:
                # 启动请求的第一次枚举就保留原引导。验签耗时期间它可能先退出，不能把短空档当作可启动。
                pending=_BridgePending(row.pid)
                if bridges and (pending.pid!=bridges[0].pid or pending.image!=bridges[0].image):
                    raise RuntimeError("游戏引导进程变化或不唯一，未重复启动")
                if not bridges:
                    bridges.append(pending)
            if cold and name=="silverpalaceclient.exe" and bridges is None:
                # 不因枚举顺序先看到引导就提前退出。保留同一份快照中已经出现的游戏实例。
                if cold_bridge is not None:
                    raise RuntimeError("官方引导程序不唯一，未继续启动")
                cold_bridge=_BridgePending(row.pid)
            if name=="silverpalaceclient.exe" and watch is not None:
                # 任一启动方式看到引导进程后只等本体。它不能替代游戏文件、进程与窗口核验。
                watch.bridge_seen=True
            if name=="silverpalaceclient.exe" and cold_bridge is None and watch is not None and watch.cold is not None:
                image=_image(row.pid)
                # 早于任务的引导只允许是本单预先核实的同一实例，后续游戏仍须严格晚于该引导。
                if (image[0]!=watch.cold.bridge
                        or image[1]<=watch.cold.after and watch.bridge_id!=(row.pid,image[1])
                        or not _bridge_unchanged(image[0],watch.cold.bridge_meta)
                        or watch.bridge_id is not None and watch.bridge_id!=(row.pid,image[1])):
                    raise RuntimeError("本次游戏引导程序身份不符，未继续")
                watch.bridge_id=(row.pid,image[1])
            if name == desktop.PROCESS:
                games[row.pid] = row.parent
            elif name == _PANEL.casefold():
                panels[row.pid] = row.parent
            valid = _KERNEL.Process32NextW(wt.HANDLE(snap), ct.byref(row))
        if ct.get_last_error() != 18:  # ERROR_NO_MORE_FILES 表示正常枚举结束。
            raise RuntimeError("未完整检查游戏进程")
    finally:
        _KERNEL.CloseHandle(wt.HANDLE(snap))
    check(stop)
    if len(games)>1:
        raise RuntimeError("发现多个客户端，未启动游戏")
    if watch is not None:
        # 临按、任务栏、可选配置和等待主循环都可能先看到本体。首个实例一经核实，
        # 后面只可复核同一创建时刻和映像；不能只记“不再点”，却接走随后新开的同名游戏。
        if games:
            watch.bridge_seen=True
            pid=next(iter(games))
            current=(pid,_image(pid))
            with watch.client_lock:
                if watch.client_id is not None and watch.client_id!=current:
                    raise RuntimeError("交接期间原游戏实例已变化，未接管其他游戏")
                watch.client_id=current
        elif watch.client_id is not None:
            raise RuntimeError("游戏启动后已退出，本轮不再启动")
    if cold_bridge is not None:
        if games:
            pid=next(iter(games))
            cold_bridge.client=watch.client_id if watch is not None else (pid,_image(pid))
        raise cold_bridge
    if len(panels)>1 and not (observe_panels and watch is not None):
        error=_PanelTransition("官方启动器尚未稳定，未选取任何进程")
        if games:
            # 双面板使这一轮无法返回正常列表，但已见游戏的事实不能随异常丢失。
            pid=next(iter(games))
            error.client=watch.client_id if watch is not None else (pid,_image(pid))
        raise error
    return games, panels


def _image(pid):
    """用系统有限查询权限返回该进程的映像路径和创建时刻，不取命令行或进程内容。"""
    proc = desktop.win32api.OpenProcess(desktop.wc.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    try:
        name = ct.create_unicode_buffer(32768)  # Windows 扩展映像路径的宽字符上限。
        length = wt.DWORD(len(name))
        if not _KERNEL.QueryFullProcessImageNameW(wt.HANDLE(int(proc)), 0, name, ct.byref(length)):
            raise RuntimeError("无法核实启动程序身份")
        return Path(name.value), session_guard.creation_time(proc)
    finally:
        proc.Close()


def _local(path, expected):
    """只接受固定盘上同名普通文件，逐层拒绝设备路径、重解析点、别名和目录跳转。"""
    if (not path.is_absolute() or not re.fullmatch(r"[A-Za-z]:", path.drive)
            or path.name.casefold() != expected.casefold() or ".." in path.parts
            or ntpath.isreserved(path) or _KERNEL.GetDriveTypeW(path.anchor) != 3):  # DRIVE_FIXED
        raise RuntimeError(_SELECT)
    for item in (*reversed(path.parents), path):
        if item.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise RuntimeError(_SELECT)
    if path.resolve(strict=True) != path or not path.is_file():
        raise RuntimeError(_SELECT)


class _File(ct.Structure):
    """Windows WINTRUST_FILE_INFO，签名校验与摘要读取使用同一个只读句柄。"""
    _fields_ = [("size", wt.DWORD), ("path", wt.LPCWSTR), ("handle", wt.HANDLE), ("subject", ct.c_void_p)]


class _Trust(ct.Structure):
    """Windows WINTRUST_DATA。联合体只使用文件指针，不请求任何系统交互。"""
    _fields_ = [("size", wt.DWORD), ("policy", ct.c_void_p), ("sip", ct.c_void_p),
                ("ui", wt.DWORD), ("revocation", wt.DWORD), ("choice", wt.DWORD),
                ("file", ct.POINTER(_File)), ("action", wt.DWORD), ("state", wt.HANDLE),
                ("url", wt.LPCWSTR), ("flags", wt.DWORD), ("context", wt.DWORD), ("settings", ct.c_void_p)]


class _Certificate(ct.Structure):
    """只读 CRYPT_PROVIDER_CERT 开头两个字段，从系统已通过的签名链取得签名者证书。"""
    _fields_ = [("size", wt.DWORD), ("cert", ct.c_void_p)]


def _publisher(path, handle):
    """由系统核验本地 Authenticode 签名并返回签名者名称。无界面、仅本机缓存，不在线查询。"""
    trust = ct.WinDLL("wintrust")
    # WINTRUST_ACTION_GENERIC_VERIFY_V2，文件签名策略。WTD_UI_NONE=2、WTD_CHOICE_FILE=1。
    action = ct.create_string_buffer(UUID("00AAC56B-CD44-11D0-8CC2-00C04FC295EE").bytes_le)
    file = _File(ct.sizeof(_File), str(path), handle, None)
    data = _Trust(size=ct.sizeof(_Trust), ui=2, choice=1, file=ct.pointer(file), action=1,
                  flags=0x1000)  # WTD_CACHE_ONLY_URL_RETRIEVAL。只在本机验证，无法建立信任链就停。
    call = (wt.HWND(-1), ct.byref(action), ct.byref(data))
    try:
        if trust.WinVerifyTrust(*call) != 0 or not data.state:
            raise RuntimeError("官方启动器签名未通过本机验证")
        # 读取主签名者的叶证书，不比较时间戳签名者，也不把发布者写进日志。
        trust.WTHelperProvDataFromStateData.restype = ct.c_void_p
        trust.WTHelperGetProvSignerFromChain.restype = ct.c_void_p
        trust.WTHelperGetProvCertFromChain.restype = ct.POINTER(_Certificate)
        chain = trust.WTHelperProvDataFromStateData(wt.HANDLE(data.state))
        signer = chain and trust.WTHelperGetProvSignerFromChain(ct.c_void_p(chain), 0, False, 0)
        leaf = signer and trust.WTHelperGetProvCertFromChain(ct.c_void_p(signer), 0)
        title = ct.create_unicode_buffer(512)  # 只接受能完整放进此缓冲区的发布者显示名。
        if not leaf or not leaf.contents.cert:
            raise RuntimeError("无法读取官方启动器签名者")
        # CERT_NAME_SIMPLE_DISPLAY_TYPE=4，默认取证书主体。只比较同次绑定的两份正式文件。
        count = ct.WinDLL("crypt32").CertGetNameStringW(
            ct.c_void_p(leaf.contents.cert), 4, 0, None, title, len(title))
        if not 1 < count < len(title) or not title.value.strip():
            raise RuntimeError("无法确认官方启动器发布者")
        return title.value
    finally:
        data.action = 2  # WTD_STATEACTION_CLOSE，释放本轮证书和策略状态。
        trust.WinVerifyTrust(*call)


@contextmanager
def _locked(path, expected):
    """对已核实的本地程序持有只读共享句柄，核验和正常创建进程期间禁止替换及改写。"""
    _local(path, expected)
    _KERNEL.CreateFileW.restype = wt.HANDLE
    # GENERIC_READ、FILE_SHARE_READ、OPEN_EXISTING。绝不创建文件或修改访问控制。
    handle = _KERNEL.CreateFileW(str(path), wt.DWORD(0x80000000), 1, None, 3, 0, None)
    if handle == ct.c_void_p(-1).value:
        raise RuntimeError("官方启动器正在变化或不可访问")
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        _KERNEL.CloseHandle(wt.HANDLE(handle))
        raise
    with os.fdopen(fd, "rb") as src:
        yield src


def _meta(info):
    """返回文件标识、长度与最后修改时刻，忽略普通读取导致的访问时间变化。"""
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _bridge_unchanged(path,metadata):
    """核对已验签引导器的固定盘路径、文件标识、长度与最后写入时间，不访问进程内存。"""
    _local(path,"SilverPalaceClient.exe")
    return _meta(path.stat())==metadata


def _fingerprint(path, src, stop):
    """对同一只读文件核对签名、版本和实际字节，分块响应停止，返回内存比较值。"""
    before = _meta(os.fstat(src.fileno()))
    if not all(before[1:]) or _meta(path.stat()) != before:
        raise RuntimeError(_CHANGED)
    publisher = _publisher(path, msvcrt.get_osfhandle(src.fileno()))
    version = desktop.win32api.GetFileVersionInfo(str(path), "\\")
    # 固定版本资源由已签名的文件提供。两个程序各有版本号，不要求引导器版本等于窗口版本。
    numbers = version["FileVersionMS"], version["FileVersionLS"]
    if not any(numbers):
        raise RuntimeError("未核实启动器文件版本")
    sha = hashlib.sha256()
    src.seek(0)
    while chunk := src.read(1024 * 1024):  # 每读取一兆字节检查一次急停。
        _check(stop)
        sha.update(chunk)
    if _meta(os.fstat(src.fileno())) != before or _meta(path.stat()) != before:
        raise RuntimeError(_CHANGED)
    return publisher, numbers, before, sha.digest()


@contextmanager
def _pair(boot, panel, stop):
    """仅认可同一安装根和签名者的两份程序。在调用者退出前保留两个文件的只读锁。"""
    _check(stop)
    if panel.parent.parent != boot.parent or not _VERSION.fullmatch(panel.parent.name):
        raise RuntimeError(_SELECT)
    with _locked(boot, _BOOT) as entry, _locked(panel, _PANEL) as window:
        a, b = _fingerprint(boot, entry, stop), _fingerprint(panel, window, stop)
        # 国服两个入口的签名者已分别对照发行商证书。仅同名文件或两份任意有效签名不能授权启动。
        if a[0] != b[0] or a[0] != "上海乐元素世界科技有限公司":
            raise RuntimeError("无法确认白银之城国服官方启动器的签名者")
        _check(stop)
        yield a, b


def _manual(boot, stop):
    """窗口进程已退出时只允许本人手选根入口，版本目录不唯一时不猜最新版本。"""
    _local(boot, _BOOT)
    choices = []
    for folder in boot.parent.iterdir():
        _check(stop)
        if _VERSION.fullmatch(folder.name):
            if folder.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise RuntimeError(_SELECT)
            if (folder / _PANEL).is_file():
                choices.append(folder / _PANEL)
    if len(choices) != 1:
        raise RuntimeError("无法确定唯一版本，请先手动打开官方启动器")
    return choices[0]


def prepare(game, stop, log, *, chosen=None):
    """第一轮前从本次游戏窗口和运行中的官方启动器绑定。chosen 只接收刚手选的本机入口。"""
    _check(stop)
    prefs = safety.load()
    prefs.require(False)
    try:
        game.verify(False)
    except desktop.WindowMoved as error:
        # 只接原句柄的平移。摘要循环仍会复核同一实例、尺寸和完整文件。
        clicks.channel_failed(error,log)
        current=desktop.Game.inspect(game.hwnd)
        game=desktop.verify_handoff(game,current,stop,log,allow=True,foreground=False)
    games, panels = _running(stop)
    if set(games) != {game.pid} or desktop.input_mismatch(game):
        raise RuntimeError("无法核实本次游戏窗口或权限")
    client, birth = _image(game.pid)
    _local(client, desktop.PROCESS)
    boot = Path(chosen) if chosen else None
    if panels:
        # 中间引导进程可能已退出。若父进程就是窗口程序，核实创建顺序，其他情况要求唯一签名实例。
        pid = next(iter(panels))
        panel, started = _image(pid)
        if games[game.pid] == pid and started >= birth:
            raise RuntimeError(_SELECT)
        if boot is None:
            boot = panel.parent.parent / _BOOT
    elif boot is not None:
        panel = _manual(boot, stop)
    else:
        raise RuntimeError(_SELECT)
    metadata=_meta(client.stat())
    with _pair(boot, panel, stop) as files:
        for current in _client_windows(game,stop,log):
            found=_read_client(current,stop,(client,birth),metadata,prefs.approved)
            if found is None:
                continue
            if (_running(stop)!=(games,panels) or panels and _image(pid)!=(panel,started)
                    or safety.load()!=prefs):
                raise RuntimeError(_CHANGED)
            binding=Binding(boot,panel,files,client,prefs.approved,found.identity)
            break
        else:
            raise RuntimeError("原窗口仍在移动，未建立启动凭据")
    _check(stop)
    log("已核实本轮官方启动器与游戏版本，关闭助手后不保留入口")
    return binding


def _client_windows(initial,stop,log):
    """已有原窗的摘要重读顺序。调用方只有在确认平移时才请求下一个快照，绝不换窗。"""
    for number in range(retrying.MAX_RETRIES+1):
        if number==1:
            log("核对版本时原窗位置已变化，正在重新核实，未另开游戏。")
        if number:
            due=time.monotonic()+retrying.retry_delay(number)
            while time.monotonic()<due:
                _check(stop)
                stop.wait(min(.05,max(0,due-time.monotonic())))
        _check(stop)
        game=desktop.Game.inspect(initial.hwnd) if number else initial
        if (game.pid,game.hwnd,game.size)!=(initial.pid,initial.hwnd,initial.size):
            raise RuntimeError("重新核对时原游戏身份或尺寸已变化")
        yield game


def _read_client(game,stop,image,metadata,approved):
    """在完整摘要前后核原进程和文件。仅当原窗口平移打断核验时返回空，由原观察循环重读。"""
    path,created=image
    expected=game.pid,game.hwnd,created,*metadata

    def check_original():
        _check(stop)
        if (game.size!=desktop.SIZE or desktop.input_mismatch(game) or not session_guard.unlocked()
                or _image(game.pid)!=image or _meta(path.stat())!=metadata):
            raise RuntimeError(_CHANGED)

    check_original()
    try:
        client=safety.client(game)
    except desktop.WindowMoved:
        # 只在公共核窗确认原点变化后重查原文件。版本、权限、租约或身份异常一律原样上抛。
        check_original()
        if not desktop.gui.IsWindow(game.hwnd) or desktop.gui.IsIconic(game.hwnd):
            raise
        latest=desktop.Game.inspect(game.hwnd)
        if ((latest.pid,latest.hwnd,latest.size)!=(game.pid,game.hwnd,game.size)
                or not desktop.gui.IsWindowVisible(game.hwnd)
                or desktop.gui.GetClassName(game.hwnd)!="UnrealWindow"
                or desktop.gui.GetWindowText(game.hwnd).strip() not in ("SilverPalace","白银之城","Silver Palace")):
            raise
        # WindowMoved 已经证明发生过平移，即使又移回原点也需完整重读，不能继承旧摘要。
        prefs=safety.load()
        prefs.require(False)
        if prefs.approved!=approved:
            raise RuntimeError(_CHANGED)
        return None
    if client.digest!=approved or client.identity!=expected:
        raise RuntimeError(_CHANGED)
    check_original()
    return client


def _permit(binding, stop):
    """重新读取输入许可并复核原客户端文件，不凭路径、历史配置或版本目录单独放行。"""
    _check(stop)
    prefs = safety.load()
    prefs.require(False)
    _local(binding.client, desktop.PROCESS)
    if (prefs.approved != binding.approved or _meta(binding.client.stat()) != binding.metadata
            or not session_guard.unlocked()):
        raise RuntimeError(_CHANGED)
    if isinstance(binding,ColdBinding):
        binding.check_desktop()
        if not _bridge_unchanged(binding.bridge,binding.bridge_meta):
            raise RuntimeError(_CHANGED)


def verify(binding, stop):
    """一轮成功后、正常关游戏前复核启动条件。无返回值，遇到变化抛错并让调用方保留现场。"""
    _permit(binding, stop)
    with _pair(binding.boot, binding.panel, stop) as files:
        games, panels = _running(stop)
        if (files != binding.files or len(games) != 1
                or _image(next(iter(games)))[0] != binding.client
                or panels and _image(next(iter(panels)))[0] != binding.panel):
            raise RuntimeError(_CHANGED)
        _check(stop)


def _client_deadline(binding,stop,log,launcher_until,client):
    """调用方已锁定唯一新进程、映像和创建时刻。只计一次原窗等待，不等片头或着色器结束。"""
    from modules.session.preflight import hot_update
    _permit(binding,stop)
    # 首次启动实测约 88 秒才出现片头。沿用进城的普通加载时限，窗口达标即交接。
    now=time.monotonic()
    if now>=launcher_until:
        raise RuntimeError("等待游戏启动超时，未在时限内核实原客户端，未重复启动")
    # 仅已接单的分身正式任务有本轮回调。原进程一经核定，不因晚到窗口或重连再次起算。
    start_wait=getattr(stop,"_maid49_start_wait",None)
    if start_wait is not None:
        del stop._maid49_start_wait
        pid,image=client
        stop._maid49_client_start=start_wait(),pid,image[1]
    log("已核实本次游戏进程，等待原窗口稳定，不会重复启动。")
    return now+hot_update.NORMAL


def _defer_focus(binding,game):
    """仅让本单正式控制器稍后申请原游戏前台。这里只核窗口条件，不取图或申请切换。"""
    if (not isinstance(binding,ColdBinding) or binding.console is not None or binding.handoff_focus is not True
            or binding.focus is not True or game.size!=desktop.SIZE or session_guard.desk is None):
        return False
    hwnd=game.hwnd
    front=_GUI.GetForegroundWindow()
    if (front==hwnd or _GUI.IsIconic(hwnd) or not _GUI.IsWindowEnabled(hwnd)
            or _ACTIVE_POPUP(hwnd)!=hwnd or not session_guard.unlocked()):
        return False
    # 同进程的附属窗仍要等原游戏恢复。其他前台只影响之后能否操作，不妨碍只读核实本次游戏。
    # 正式控制器在输入前按当下桌面、标题、遮挡和弹窗重新判断。这里不申请、截图或签发点击。
    return not front or _window_pid(front)!=game.pid


def _busy():
    """只核对冲突的修饰键和鼠标键是否仍被按住。调用者按启动前或只读等待阶段决定是否中止。"""
    return any(desktop.USER.GetAsyncKeyState(key) & 0x8000 for key in MODIFIERS)


def _idle(*, starting=False):
    """仅取上次输入刻度和按住状态，不读取键入内容。首次唤起前按长时日常要求空闲至少十五秒。"""
    stamp = input_stamp()
    # 普通键鼠活动只看全局输入时间；另查现有看护规定的修饰键及鼠标键，防止拖拽或组合点击。
    if not stamp or starting and stamp[1] < 15 or _busy():
        raise desktop.Stopped(desktop.STOP_MESSAGES["interference"])
    return stamp[0]


class _Watch:
    """启动阶段独立看护。只有确认启动器窗口到发出一次点击之间才要求前台始终为它。"""

    def __init__(self,stop,cold=None,*,log=None):
        """绑定停止事件和启动凭据。等待启动器时包含按键松开，游戏窗口只在确认原进程后单独计时。"""
        self.stop = stop
        self.done = threading.Event()
        self.ready = threading.Event()
        self.target = None
        self.cold=cold
        self.lease=session_guard.desk if cold is not None else None
        self.ticket=self.lease.view_proof() if self.lease is not None else None
        self.focus_changed=threading.Event()
        self.panel_identity=None
        self.early_restore=None
        self.bridge_seen=False
        self.bridge_id=None
        self.client_id=None
        self.client_lock=threading.Lock()
        # 主桌面刚确认的本轮和分身等键鼠短暂松开。无人值守的长期唤醒保留十五秒空闲条件。
        self.quiet=_DESK_QUIET if cold is not None else 15
        self.stamp=None
        self.until = time.monotonic()+_LAUNCH_SECONDS
        self.client_until=None
        self.pulse = 0.
        self.clock = session_guard.Clock()
        self.emergency = None
        self.armed = threading.Event()
        self.resynced = 0
        self.wait_note=""
        self.scans = 0
        self.focus_reads=0
        self.focus_presses=0
        self.waiting_focus=False
        self.client_focus=False
        self.reason = "cancelled"
        self.failure=None
        self.log=log
        self.reported=set()
        self.thread = threading.Thread(target=self.run, daemon=True)

    def report_once(self,step,error):
        """启动线程只报本次交接各步骤第一次系统错误，热键看护不调用此方法。"""
        if self.log is not None and step not in self.reported:
            self.reported.add(step)
            stage=step[0] if isinstance(step,tuple) else "panel_front" if step=="复用面板" else "launcher_client"
            clicks.channel_failed(error,self.log,stage=stage)

    def fail(self, reason):
        """锁存本阶段停机原因，不自动清除外层停止事件。"""
        if not self.stop.is_set():
            self.reason = reason
            self.stop.set()

    def changed(self, hwnd):
        """焦点变化撤回旧按钮。分身只等同一原窗，不从看护线程发起任何切换。"""
        if self.target is not None and hwnd!=self.target:
            # 只撤销临按证明。原窗口还在时允许等候，不切到其他应用发键。
            self.focus_changed.set()

    def _idle_desk(self):
        """未托管鼠标时沿用本轮急停看护。分身还需核对原执行段。"""
        if self.armed.is_set() or not session_guard.idle_monitor(self):
            return False
        if self.lease is None:
            return True
        try:
            return self.lease.view_proof()==self.ticket
        except desk_lease.Stopped:
            session_guard.mark_lease_stopped(self.stop,self.lease)
            return False

    def _pulse_ready(self):
        """单独启动由原分身监听 F9。外层另有整轮看护时，两条线程都必须健康。"""
        return (self.thread.is_alive() and time.monotonic()-self.pulse<=session_guard.MAX_GAP_MS/1000
                and (self.emergency is None or self.emergency._healthy()))

    def _invalidate(self,elapsed):
        """补采样不续期。移除等待前的按钮依据，由原窗口新图重定位。"""
        self.resynced=max(self.resynced,elapsed)
        if self.target is not None:
            self.focus_changed.set()

    def _timeout(self):
        """根据实际等候项区分可见面板失焦、开始按钮、原游戏窗口，不能凭超时推断登录失败。"""
        if self.client_until is not None:
            return "新游戏前台未就绪" if self.client_focus else _CLIENT_TIMEOUT
        if self.waiting_focus and not self.bridge_seen:
            return "启动器前台未就绪"
        return "官方启动器尚未稳定，未重复启动"

    def _wait_pulse(self,owner):
        """与正式输入共用空手补查。只有真实客户端出现后才切换到交接期限。"""
        elapsed,self.wait_note=session_guard.wait_idle_update(self,owner,self.client_until or self.until)
        if elapsed is None:
            _check(self.stop)
            raise RuntimeError(self._timeout())
        if elapsed:
            self._invalidate(elapsed)
        return bool(elapsed)

    def _idle_clock(self,elapsed):
        """由公共双时钟排除睡眠、倒序和超时。空手且原本地执行段有效才允许重新取景。"""
        if not self._idle_desk():
            return False
        if self.emergency is not None and not self.emergency._healthy():
            raise session_guard.ReviewOutsideClock()
        self._invalidate(elapsed)
        return True

    def trace(self,history):
        """在启动线程写一次脱敏收尾。即使尚未绑定游戏画面也能区分桌面、看护与急停。"""
        reason=_stop_key(self.stop,self.lease,self.reason) if self.stop.is_set() else None
        status=desktop.STOP_MESSAGES[reason] if reason else "启动看护收尾"
        note=(f"{status} · 按钮读图 {self.scans} 次 · 采样最长 {self.clock.peak_ms} 毫秒"
              f" · 空手补查 {self.resynced} 毫秒 · 拒收跨时样本 {self.clock.rejected} 次")
        if self.focus_reads or self.focus_presses:
            note+=f" · 取焦读图 {self.focus_reads} 次 · 上沿取焦 {self.focus_presses} 次"
        if self.wait_note:
            note+=" · "+self.wait_note
        run_trace.put(history,"输入保护",{"检查结果":note})
        if self.log and (self.resynced or reason in ("watchdog","locked","sleep","entry_lost")):
            self.log(note)

    def run(self):
        """单独注册 F9，看护输入桌面、睡眠和前台通知。只置停止标记，不切窗口。"""
        hot=None
        try:
            hot=session_guard.Hotkey(self.changed,stop=self.stop)
            hot.open()
            self.emergency=hot.owner
            while not self.done.is_set() and not self.stop.is_set():
                # 每轮只查一次分身许可，先保留 F9 及本地撤销的准确来源。
                if (hot.pressed(check_lease=False,refresh=self._wait_pulse,closing=self.done)
                        or desktop.USER.GetAsyncKeyState(desktop.wc.VK_F9) & 0x8001):
                    self.reason="f9"
                    if not getattr(self.stop,"_maid49_f9",False):
                        session_guard.mark_f9(self.stop)
                    break
                if self.done.is_set() or self.stop.is_set():
                    break
                if not session_guard.launcher_alive():
                    reason=_stop_key(self.stop,self.lease,"entry_lost")
                    if reason=="f9":
                        session_guard.mark_f9(self.stop)
                    self.fail(reason)
                    break
                try:
                    issue=self.clock.feed(idle_check=self._idle_clock)
                except session_guard.ReviewOutsideClock:
                    continue
                if issue or not session_guard.unlocked():
                    if (self.lease is not None and self.lease.f9_requested
                            or desktop.USER.GetAsyncKeyState(desktop.wc.VK_F9)&0x8001):
                        session_guard.mark_f9(self.stop)
                    self.fail(issue or "locked")
                    break
                self.pulse = time.monotonic()
                # 业务截止只由 check 报告。看护在实际收尾前持续响应 F9，不把加载超时写成监视中断。
                self.ready.set()
                self.done.wait(.025)  # 急停轮询间隔 25 毫秒，不受文字识别和文件核验阻塞。
        except Exception as error:
            self.fail("watchdog" if self.ready.is_set() else "hotkey")
            # 先锁停，热键线程不等诊断写盘。由启动线程在松键后报告第一个真实异常。
            self.failure=error
        finally:
            try:
                if hot is not None:
                    hot.close()
            except Exception as error:
                self.fail("hotkey")
                if self.failure is None:
                    self.failure=error
            finally:
                # 即便退出时注销热键失败，也要让等待中的任务收到停止信号。
                self.ready.set()

    def _desk_idle(self):
        """依本次启动类型等键鼠松开。临按冲突先退出托管再重读。"""
        # 调用方已在本轮首查核实桌面和看护。只有真的等过键鼠松开，才再检查一次。
        while True:
            if session_guard.desk is not self.lease or self.lease is not None and self.lease.view_proof()!=self.ticket:
                raise desktop.Stopped("本次分身执行段已变")
            info=input_stamp()
            if not info:
                raise RuntimeError("无法核对启动器输入状态")
            if self.target is not None:
                lost=self.focus_changed.is_set()
                busy=None if lost else _busy()
                changed=info[0]!=self.stamp
                if lost or busy or changed:
                    raise _DeskInput("启动器临按状态变化，未按下",panel_focus_lost=lost,
                                     panel_busy=busy,panel_input_changed=changed)
                return
            # 还没有目标时可以等待，不能在按键托管锁中等待或重新授权。
            if not _busy() and (info[0]==self.stamp or info[1]>=self.quiet):
                self.stamp=info[0]
                return
            self.stop.wait(.025)  # 与独立看护的轮询间隔一致，保留 F9 和任务总限。
            self.check(passive=True)

    def check(self,*,passive=False):
        """默认检查全部输入条件。只读等待已启动的客户端时仍核对 F9、本地看护、锁屏和原入口。"""
        if self.stop.is_set():
            raise desktop.Stopped(desktop.STOP_MESSAGES[_stop_key(self.stop,self.lease,self.reason)])
        _check(self.stop)
        if self.cold is not None:
            self.cold.check_desktop()
        if not self._pulse_ready() and not self._wait_pulse(self):
            self.fail("watchdog")
            reason=_stop_key(self.stop,self.lease,self.reason)
            raise desktop.Stopped(desktop.STOP_MESSAGES[reason])
        if passive and self.client_until is not None:
            if time.monotonic()>=self.client_until:
                raise RuntimeError(self._timeout())
        elif time.monotonic()>=self.until:
            raise RuntimeError(self._timeout())
        if not passive:
            self._desk_idle()
        _check(self.stop)

    def ready_client(self,game):
        """核实本次原窗和输入空闲。只给已允许切回的分身任务保留由控制器取得前台的机会。"""
        self.check(passive=True)
        info=input_stamp()
        if not info or self.target is not None:
            raise RuntimeError("无法确认启动交接时的桌面状态")
        # 不刷新点击前的授权时间戳，也不触碰其他窗口。有人操作只占用原本的启动等待时间。
        if _busy() or info[0]!=self.stamp and info[1]<self.quiet or _GUI.IsIconic(game.hwnd):
            return False
        # 摘要前后切走或原窗平移时，仅等原进程、原句柄稳定，绝不重发启动。
        try:
            game.verify(foreground=not _defer_focus(self.cold,game))
        except (desktop.FocusLost,desktop.WindowMoved):
            return False
        latest=input_stamp()
        if not latest:
            raise RuntimeError("无法确认启动交接时的桌面状态")
        return latest[0]==info[0] and not _busy()


# 官方启动器原生页面的风险提示。即使同时看见开始游戏，也绝不处理更新、登录或其他确认。
_BLOCK = ("更新", "下载", "安装", "修复游戏", "登录", "同意", "扫码", "验证", "确认", "取消",
          "支付", "购买", "重新启动", "继续游戏", "实名", "协议", "重试", "密码", "授权", "二维码")


def _panel_clear(window,point=None):
    """返回启动器九处实测位置是否都属于原窗口。只看窗口归属，不截屏，临按时再加入具体落点。"""
    # 基于 1080p 归一位置，四边内缩 12 像素以避开边框，中心与四边十字点共同排查遮挡。
    points = [window.point(x, y) for x in (12, 960, 1908) for y in (12, 540, 1068)]
    if point is not None:
        points.append(point)
    return all(_GUI.WindowFromPoint(pos)==window.hwnd for pos in points)


def _window(watch, window, identity, point=None, *, focus_from=None):
    """开始游戏必须由原面板占焦。只有分身在已核实的原桌面占焦时才可读图、点面板上沿取焦。"""
    watch.check()
    hwnd = window.hwnd
    w, h = window.size
    # 已知国服原生启动器布局允许窄边框，最小宽 960，归一化后使用同一套按钮范围。
    if (not _GUI.IsWindow(hwnd) or _GUI.GetWindowText(hwnd).strip()!="白银之城"
            or _GUI.GetClassName(hwnd)!="Qt693QWindowOwnDCIcon" or _image(window.pid)!=identity
            or desktop.input_mismatch(window) or not _GUI.IsWindowEnabled(hwnd) or _ACTIVE_POPUP(hwnd)!=hwnd):
        raise RuntimeError("官方启动器身份、权限或可用状态已变化，未操作")
    # 已确认同一窗口后，短暂失焦、布局抖动和遮挡只作废旧证据。重读仍需逐项核实原身份。
    current=desktop.Game.inspect(hwnd)
    if current.pid!=window.pid:
        raise RuntimeError(_CHANGED)
    if focus_from is not None and (not focus_from or watch.cold is None or watch.cold.console is not None
            or watch.lease is None or watch.target!=focus_from or watch.panel_identity!=(hwnd,identity)
            or not _outside_panel(focus_from,window)):
        raise _DeskInput("启动器取焦前的桌面已变化，未按下",panel_target_clear=False)
    expected=hwnd if focus_from is None else focus_from
    if (not _GUI.IsWindowVisible(hwnd) or _GUI.IsIconic(hwnd) or _GUI.GetForegroundWindow()!=expected
            or current!=window or w<960 or h<=0 or not 1.70<=w/h<=1.82 or not _panel_clear(window,point)):
        raise _DeskInput("启动器原窗口位置或遮挡发生变化，未按下",panel_window_ready=False)


def _frame(watch, window, identity, *, focus_from=None):
    """只读无遮挡的原启动器客户区，取焦用的画面不得带入正式启动。"""
    _window(watch, window, identity,focus_from=focus_from)
    x, y = window.origin
    w, h = window.size
    rgb = desktop.ImageGrab.grab((x, y, x+w, y+h), all_screens=True)
    _window(watch, window, identity,focus_from=focus_from)
    cv = desktop.cv2
    image = cv.resize(cv.cvtColor(desktop.np.asarray(rgb), cv.COLOR_RGB2BGR), desktop.SIZE)
    l,t,r,b=position.UID_MASK
    image[t:b,l:r]=0
    return image


def _button(frame,*,clear_at=None):
    """仅返回已知右下范围内全页唯一的完整原文，空白绘制帧可以短暂等待。"""
    page = vision.scan(frame)
    # 启动器的公告栏可常驻，不能按“公告”字样拦截；同窗的实际通用对话框仍须否决。
    if page.has(*_BLOCK) or page.dialog():
        raise RuntimeError("出现更新、身份验证或待处理对话框，请本人处理")
    if not page.labels:
        return None
    if clear_at is not None:
        # 取焦落点只用上沿空白区。若这一帧有实际文字或控件提示挡住，保留原页面，不借用识字结果点按钮。
        x,y=clear_at
        for label in page.labels:
            if label.bounds:
                l,t,r,b=label.bounds
                if l<=x<r and t<=y<b:
                    return None
    # 必须是同一官方窗口唯一的原文。裁剪或复制的固定中心没有点击资格。
    area=(1300,760,1900,1050)
    if page.text.count("开始游戏")>1:
        raise RuntimeError("发现多个开始游戏按钮，未点击")
    found=[item for item in page.labels if item.text=="开始游戏" and position.inside(item.x,item.y,area)]
    if len(found)==1 and found[0].bounds and vision.PAGE_SCORE<found[0].confidence<=1:
        # 全页快读也不能用贴边的残框签发位置。边缘缺笔时仍交同帧局部复核。
        item=found[0]
        l,t,r,b=item.bounds
        if 0<l<=item.x<r<frame.shape[1] and 0<t<=item.y<b<frame.shape[0]:
            return item
    if len(found)>1 or not found and page.text.count("开始游戏"):
        return None
    measured=arrival.scene_label(frame,("开始游戏",),area)
    if found and (not measured or not measured.same_detection(found[0])):
        return None
    return measured


def _scan_button(watch,window,identity):
    """一次只读一张原窗图。首帧找位置，悬停帧核实实际落点及新出现的弹窗。"""
    frame=_frame(watch,window,identity)
    watch.scans+=1
    return _button(frame)


def _click(watch, window, identity, binding, button, *, focus_from=None):
    """取焦和开始共用输入托管。上沿只做取焦，开始只按前台实测按钮，绝不复用取焦帧。"""
    gaining=focus_from is not None
    if gaining!=(button is None) or gaining and (not focus_from or binding is not watch.cold
            or binding.console is not None or watch.lease is None or watch.bridge_seen):
        raise RuntimeError("原启动器操作和分身窗口不匹配，未执行")
    # 国服原面板实测上沿约 47% 宽、4.6% 高位于图标和右侧工具之间。按客户区换算，不用桌面绝对坐标。
    x,y=(900,50) if gaining else (button.x,button.y)
    point=window.point(x,y)
    expected=focus_from if gaining else window.hwnd

    def still_waiting():
        """启动器可能自行进游戏。已见引导或本体后只等原实例，不能再点击。"""
        games,panels=_launch_snapshot(watch)
        if games or watch.bridge_seen:
            watch.target=None
            raise _ButtonChanged("游戏已开始启动，未按启动器")
        if len(panels)>1:
            raise _DeskInput("开始前原面板正在交接，尚未按下",panel_window_ready=False)
        if set(panels)!={window.pid}:
            raise RuntimeError("启动状态已变化，未点击开始游戏")

    def confirm(code):
        """悬停帧已确认，托管后防止进程、遮挡或鼠标位置变化。"""
        still_waiting()
        _window(watch, window, identity, point,focus_from=focus_from)
        if code!=desktop.wc.VK_LBUTTON:
            raise desktop.Stopped(desktop.STOP_MESSAGES["interference"])
        watch.check()

    def before_emit(code,permit):
        """托管短锁内只作即时核实。原段由 protected 持有，窗口移动或停止时撤回未发的点击。"""
        if watch.stop.is_set() or watch.done.is_set():
            raise input_release.PressStopped(_stop_key(watch.stop,watch.lease,watch.reason))
        if not session_guard.launcher_alive_now(watch.lease):
            raise input_release.PressStopped(_stop_key(watch.stop,watch.lease,"entry_lost"))
        if not watch._pulse_ready():
            raise input_release.PressStopped("watchdog")
        if not relay.alive():
            raise input_release.PressStopped("release")
        if (code!=desktop.wc.VK_LBUTTON or watch.target!=expected or watch.focus_changed.is_set() or _busy()
                or _GUI.GetForegroundWindow()!=expected or _GUI.WindowFromPoint(point)!=window.hwnd
                or desktop.win32api.GetCursorPos()!=point or desktop.Game.inspect(window.hwnd)!=window
                or not _GUI.IsWindowEnabled(window.hwnd) or _ACTIVE_POPUP(window.hwnd)!=window.hwnd
                or time.monotonic()>=watch.until):
            raise _DeskInput("启动器临按已变化，未按下",panel_target_clear=False)

        # 核窗期间可能发生短按、接管或切窗。压在最后检查输入刻度，离开短锁再锁存停止来源。
        stamp=input_stamp()
        if (desktop.USER.GetAsyncKeyState(desktop.wc.VK_F9)&0x8001
                or watch.lease is not None and watch.lease.f9_requested):
            raise input_release.PressStopped("f9")
        if watch.stop.is_set() or watch.done.is_set():
            raise input_release.PressStopped(_stop_key(watch.stop,watch.lease,watch.reason))
        if watch.focus_changed.is_set() or not stamp or stamp[0]!=watch.stamp:
            raise _DeskInput("临按前输入位置或焦点已变化，未按下",panel_input_changed=True)

    def stopped(reason):
        """托管锁外先记录未发送的首因。随后若撤销回执缺失，仍单独报告松键故障。"""
        if reason=="f9" and not getattr(watch.stop,"_maid49_f9",False):
            session_guard.mark_f9(watch.stop)
        watch.fail(reason)

    release_error=None
    def failed(error=None):
        """托管或松键失败时锁存停机，不重放任何按下事件。"""
        nonlocal release_error
        if error is not None and release_error is None:
            release_error=error
        watch.fail("release")

    try:
        relay = input_release.Relay()
        try:
            held = input_release.Ownership(relay, confirm, failed, before_emit=before_emit)
            held.on_stopped=stopped
            _permit(binding, watch.stop)
            still_waiting()
            _window(watch, window, identity, point,focus_from=focus_from)
            try:
                desktop.win32api.SetCursorPos(point)
            except desktop.pywintypes.error as exc:
                watch.check()
                raise _DeskInput("启动器指针尚未定位，未按下",panel_pointer_ready=False) from exc
            # 自己移动后只更新这次定位的时间。分身同时有人移动或按住鼠标就让出按钮，不发送。
            mark=input_stamp()
            busy=_busy() if mark else None
            if not mark or busy or desktop.win32api.GetCursorPos()!=point:
                raise _DeskInput("指针定位未通过，未按启动器",panel_pointer_ready=False,panel_busy=busy)
            watch.stamp=mark[0]
            watch.stop.wait(.04)  # 与普通点击一致，留一帧给悬停绘制。
            if gaining:
                frame=_frame(watch,window,identity,focus_from=focus_from)
                watch.focus_reads+=1
                if not _button(frame,clear_at=(x,y)):
                    raise _ButtonChanged("原面板尚未绘制完成或上沿有文字，未点取焦")
            else:
                latest=_scan_button(watch,window,identity)
                if not latest or latest.text!=button.text or not latest.bounds:
                    raise _ButtonChanged("开始游戏按钮已变化，未操作")
                left,top,right,bottom=latest.bounds
                if not (left<=x<right and top<=y<bottom):
                    raise _ButtonChanged("启动器按钮已经移动，未按原位置")
            watch.check()
            watch.armed.set()
            try:
                with held.press(desktop.wc.VK_LBUTTON):
                    watch.stop.wait(.045)  # 同普通点击的 45 毫秒，停止时立即进入托管松开。
                    # 取焦会切换前台，启动会隐藏面板。松开前撤掉原来的输入目标。
                    watch.target = None
                if gaining:
                    watch.focus_presses+=1
                # 有修饰键按住只等桌面重新空闲，不把这次输入当成后续交接的许可。
                released=input_stamp()
                if not released:
                    raise RuntimeError("无法确认启动交接时的桌面状态")
                watch.stamp=None if _busy() else released[0]
            except input_release.PressStopped as error:
                # 首因已在托管撤销前由 stopped 锁存，不能重新尝试。
                raise desktop.Stopped(desktop.STOP_MESSAGES[error.reason]) from error
            finally:
                held.release_all()
                watch.armed.clear()
        finally:
            relay.close()
    except input_release.RelayCloseError as exc:
        failed()
        raise desktop.ReleaseUnconfirmed("release") from exc
    finally:
        if release_error is not None:
            raise desktop.ReleaseUnconfirmed("release") from release_error


def _window_pid(hwnd):
    """只把窗口枚举时已经消失的临时句柄视为未找到。绑定原窗的变化仍由调用方核实。"""
    if not hwnd:
        return None
    try:
        return desktop.win32process.GetWindowThreadProcessId(hwnd)[1]
    except desktop.pywintypes.error as error:
        if error.winerror!=1400 or _GUI.IsWindow(hwnd):
            raise
        return None


def _main_panel(pid,*,restore=False):
    """查唯一可见主面板。只在复用已运行进程时允许找唯一隐藏主窗用于还原，不能据此点击。"""
    matches=[]
    hidden=[]
    def find(hwnd,unused):
        """按国服标题、窗口类和进程共同筛选。只登记候选，不向枚举到的窗口发消息。"""
        try:
            if (_window_pid(hwnd)==pid
                    and _GUI.GetClassName(hwnd)=="Qt693QWindowOwnDCIcon" and _GUI.GetWindowText(hwnd).strip()=="白银之城"):
                if _GUI.IsWindowVisible(hwnd):
                    matches.append(hwnd)
                elif restore:
                    hidden.append(hwnd)
        except desktop.pywintypes.error as error:
            if error.winerror!=1400 or _GUI.IsWindow(hwnd):
                raise
        return True
    _GUI.EnumWindows(find,None)
    if not matches:
        return hidden[0] if len(hidden)==1 else None
    if len(matches)!=1:
        raise RuntimeError("发现多个启动器窗口，未选择")
    return matches[0]


def _launch_snapshot(watch):
    """只供启动交接观察。保留全部面板，切窗及点击仍必须证明只有原进程，本体出现时优先交接。"""
    return _running(watch.stop,watch=watch,observe_panels=True)


def _still_waiting(watch,panels):
    """启动准备中再次查询原面板。已见官方引导或游戏时只等本体，即使随后消失也不再唤起。"""
    watch.check()
    games,current=_launch_snapshot(watch)
    if games or watch.bridge_seen:
        watch.bridge_seen=True
        return False
    return current==panels


def _queue_front(hwnd,watch,stage,*,restore=False):
    """向本次已核实的原窗异步请求恢复或置前。返回值只表示系统受理，前台仍由主循环确认。"""
    watch.check(passive=True)
    if restore:
        from modules.background import desk_link
        if not desk_link._show_async(hwnd,desktop.wc.SW_RESTORE):
            watch.report_once((stage,"恢复最小化"),OSError("系统未接受原窗口恢复请求"))
            return False
        return True
    # 分身内复用尚未绘制完的启动器时，同步置前会等对方处理消息，拖住超时和松键回执。
    # 仅申请普通前列。目标属于独立输入队列，不附加线程、不挪动窗口，也不设永久置顶。
    flags=desktop.wc.SWP_NOSIZE|desktop.wc.SWP_NOMOVE|desktop.wc.SWP_NOOWNERZORDER|desktop.wc.SWP_ASYNCWINDOWPOS
    try:
        _GUI.SetWindowPos(hwnd,desktop.wc.HWND_TOP,0,0,0,0,flags)
    except desktop.pywintypes.error as error:
        watch.report_once((stage,"申请前列"),error)
        return False
    return True


def _reuse(binding,panels,watch):
    """只激活唯一已核实的可见主窗。返回真表示本次已有原窗或已启动，不得再次拉起入口。"""
    if not panels:
        return False
    pid,=panels
    identity=_image(pid)
    if identity[0]!=binding.panel:
        raise RuntimeError(_CHANGED)
    hwnd=_main_panel(pid,restore=True)
    if not hwnd:
        # 已有官方进程但主窗尚未创建，只等待绘制，不另开快捷入口。
        return True
    watch.check()
    waiting=_still_waiting(watch,panels)
    if not waiting:
        return True
    if (not _GUI.IsWindowEnabled(hwnd) or _ACTIVE_POPUP(hwnd)!=hwnd or _image(pid)!=identity
            or desktop.win32process.GetWindowThreadProcessId(hwnd)[1]!=pid):
        raise RuntimeError("启动器有其他窗口等待处理，保留现场")
    # 复用的是刚核实的唯一主窗。三种启动路径都保留同一份身份，允许原点变化。
    if watch.panel_identity is not None and watch.panel_identity!=(hwnd,identity):
        raise RuntimeError("复用期间原启动器窗口已更换，未继续")
    if not _GUI.IsWindowVisible(hwnd):
        # 隐藏窗口只可申请显示。后续依据实际可见面板重新绑定，托盘启动不能导致再次开进程。
        if watch.early_restore!=(hwnd,identity) and not desktop.input_mismatch(desktop.Game.inspect(hwnd)):
            if _queue_front(hwnd,watch,"panel_front",restore=True):
                watch.early_restore=(hwnd,identity)
        return True
    watch.panel_identity=(hwnd,identity)
    if watch.cold is not None and watch.cold.console is not None:
        # 主桌面的原窗激活由前台恢复循环负责。
        return True
    iconic=_GUI.IsIconic(hwnd)
    if not iconic and watch.cold is None and _GUI.GetForegroundWindow()!=hwnd:
        # 普通待机重开没有分身的分轮唤回。保留一次前台申请，被系统拒绝才走异步前列请求。
        watch.check()
        try:
            _GUI.SetForegroundWindow(hwnd)
        except desktop.pywintypes.error as error:
            watch.report_once("复用面板",error)
        if (_GUI.GetForegroundWindow()==hwnd or not _still_waiting(watch,panels)
                or _image(pid)!=identity or _main_panel(pid)!=hwnd or not _GUI.IsWindowEnabled(hwnd)
                or _ACTIVE_POPUP(hwnd)!=hwnd or _GUI.IsIconic(hwnd)):
            return True
    if iconic or _GUI.GetForegroundWindow()!=hwnd:
        # _main_panel 已确认主窗可见。最小化时只请求还原，不再同步要求显示同一窗口。
        if iconic and watch.early_restore==(hwnd,identity):
            return True
        if _queue_front(hwnd,watch,"panel_front",restore=iconic):
            if iconic:
                watch.early_restore=(hwnd,identity)
            if watch.log is not None:
                watch.log("已请求还原原启动器，等待窗口就绪。" if iconic else
                          "已请求原启动器置前，正在核实实际窗口。")
    return True


_HIDDEN_FOCUS="其他程序的隐藏窗口占焦"


def _focus_state(hwnd):
    """按原前台句柄返回安全的桌面进程号和固定提示。其他程序只分类，不披露标题、路径或账号。"""
    changed=(0,"前台正在切换")
    try:
        if _GUI.GetForegroundWindow()!=hwnd:
            return changed
        shell=_SHELL_WINDOW()
        if not shell:
            return 0,"桌面尚未就绪"
        pid=desktop.win32process.GetWindowThreadProcessId(shell)[1]
        if not pid:
            return changed
        if not hwnd:
            # Windows 切换时可能暂时没有活动窗口。只允许申请切回，绝不据此认定启动器已获焦。
            return pid,"没有活动窗口"
        owner=desktop.win32process.GetWindowThreadProcessId(hwnd)[1]
        kind=_GUI.GetClassName(hwnd)
        if owner==pid:
            # 兼容系统桌面、任务栏和已实见的资源管理器外壳，排除文件夹、对话框及开始菜单。
            if kind in ("BaseGui","Progman","WorkerW","Shell_TrayWnd"):
                return pid,"系统桌面占焦"
            return 0,"资源管理器的其他窗口占焦"
        if kind=="#32770":
            return 0,"有对话框等待处理"
        if owner==os.getpid():
            return 0,"分身执行端占焦"
        if not _GUI.IsWindowVisible(hwnd):
            return 0,_HIDDEN_FOCUS
        if _GUI.IsIconic(hwnd):
            return 0,"其他程序的最小化窗口占焦"
        # 仅分类本机实际出现的组件。切换的目标始终是已核实的启动器，不向这些组件发消息。
        try:
            name=_image(owner)[0].name.casefold()
        except (OSError,RuntimeError,desktop.pywintypes.error):
            return 0,"前台程序身份未确认"
        if name in ("todowidget.exe","codex-minibar.exe"):
            # 同名不代表浮窗。排除等待处理的子窗、不可用窗口及有活动弹窗的组件。
            if (_GUI.GetWindow(hwnd,desktop.wc.GW_OWNER) or not _GUI.IsWindowEnabled(hwnd)
                    or _ACTIVE_POPUP(hwnd)!=hwnd):
                return 0,"桌面小组件有待处理窗口"
            return pid,"桌面小组件占焦"
        if name in ("textinputhost.exe","iflyinput.exe","chsime.exe"):
            return 0,"输入法窗口占焦"
        if name in ("searchapp.exe","startmenuexperiencehost.exe","sihost.exe"):
            return 0,"系统菜单占焦"
        return 0,"其他程序窗口占焦"
    except desktop.pywintypes.error:
        # 旧窗口销毁时重新等下一帧，不向消失的窗口发消息。
        return changed


def _restore_waiting_panel(binding,panels,watch,foreground,first,bound,log):
    """分身原入口长时间没有显示时，只对受信原面板申请一次异步还原。返回是否已经发过请求。"""
    if (not foreground or watch.cold is not binding or binding.console is not None or watch.lease is None
            or watch.target is not None or watch.bridge_seen or len(panels)!=1 or not first):
        return False
    pid,identity=first
    if pid not in panels or identity[0]!=binding.panel or _image(pid)!=identity:
        return False
    hwnd=_main_panel(pid,restore=True)
    if (not hwnd or bound is not None and bound!=(hwnd,identity)
            or watch.panel_identity is not None and watch.panel_identity!=(hwnd,identity)):
        return False
    from modules.background import desk_link
    stamp=watch.stamp
    _permit(binding,watch.stop)
    if (not _still_waiting(watch,panels) or _image(pid)!=identity or _main_panel(pid,restore=True)!=hwnd
            or desktop.input_mismatch(desktop.Game.inspect(hwnd)) or not _GUI.IsWindowEnabled(hwnd)
            or _ACTIVE_POPUP(hwnd)!=hwnd):
        return False
    # 前面的等候或核验过程中可能已切换窗口。临发只复查原隐藏前台、许可和输入，取消不明请求。
    if (watch.bridge_seen or watch.target is not None or not session_guard.launcher_alive_now(watch.lease)
            or _focus_state(foreground)[1]!=_HIDDEN_FOCUS or watch.stamp!=stamp or _busy()):
        return False
    _check(watch.stop)
    if session_guard.desk is not watch.lease or watch.lease.view_proof()!=watch.ticket:
        raise desktop.Stopped("本次分身执行段已变")
    info=input_stamp()
    if (not info or info[0]!=stamp or _GUI.GetForegroundWindow()!=foreground
            or _GUI.IsWindowVisible(foreground) or watch.stop.is_set() or watch.lease.f9_requested
            or not watch._pulse_ready() or time.monotonic()>=watch.until):
        return False
    watch.panel_identity=(hwnd,identity)
    if desk_link._show_async(hwnd,desktop.wc.SW_RESTORE):
        log("已请求还原原启动器，等待窗口就绪。")
    else:
        watch.report_once(("panel_front","还原显示"),OSError("未能送达原面板还原请求"))
    return True


def _shell_front(hwnd):
    """只有原前台未变化且桌面可供切回时才允许请求，不能将临时空句柄当成实际启动器。"""
    return bool(_focus_state(hwnd)[0])


def _outside_panel(foreground,panel):
    """对浮窗补查边界，只允许原启动器客户区外的桌面组件占焦，不移动、关闭或点击该组件。"""
    shell,reason=_focus_state(foreground)
    if not shell:
        return False
    if reason!="桌面小组件占焦":
        return True
    # 九点检查未必能发现悬在按钮旁的小组件，补核实原组件的整个窗口矩形。
    left,top,right,bottom=_GUI.GetWindowRect(foreground)
    x,y=panel.origin
    w,h=panel.size
    return (right>left and bottom>top and
            (right<=x or bottom<=y or left>=x+w or top>=y+h))


def _clear_panel(binding,panels,watch,foreground):
    """在已知的分身桌面占焦状态下验证原始面板、身份和覆盖点。返回同窗快照与创建信息，不合格时返回空。"""
    if (watch.cold is not binding or watch.target is not None or watch.bridge_seen or len(panels)!=1
            or not _shell_front(foreground)):
        return
    watch.check()
    pid,=panels
    identity=_image(pid)
    if identity[0]!=binding.panel:
        raise RuntimeError(_CHANGED)
    hwnd=_main_panel(pid)
    if not hwnd or not _GUI.IsWindowEnabled(hwnd) or _GUI.IsIconic(hwnd):
        return
    if watch.panel_identity is not None and watch.panel_identity!=(hwnd,identity):
        raise RuntimeError("申请切回时原启动器已变化，未继续")
    panel=desktop.Game.inspect(hwnd)
    # 和实际截屏使用同一最小宽度、宽高比与覆盖点。绘制未完时不能取得点击许可。
    w,h=panel.size
    if (panel.pid!=pid or w<960 or h<=0 or not 1.70<=w/h<=1.82 or
            desktop.input_mismatch(panel) or not _panel_clear(panel)):
        return
    _permit(binding,watch.stop)
    if (not _still_waiting(watch,panels) or _image(pid)!=identity or _main_panel(pid)!=hwnd or
            not _GUI.IsWindowEnabled(hwnd) or _GUI.IsIconic(hwnd) or desktop.Game.inspect(hwnd)!=panel
            or not _outside_panel(foreground,panel) or not _panel_clear(panel)):
        return
    watch.check()
    return panel,identity


def _activate_panel(binding,panels,watch,foreground):
    """仅在原分身桌面或不相交组件占焦时，尝试以可见的官方面板上沿恢复原窗口。"""
    if (not foreground or binding.console is not None or watch.lease is None
            or watch.cold is not binding or watch.target is not None or len(panels)!=1):
        return False
    verified=_clear_panel(binding,panels,watch,foreground)
    if not verified:
        return False
    window,identity=verified
    watch.panel_identity=(window.hwnd,identity)
    watch.focus_changed.clear()
    # 桌面只作为前台稳定性的观察对象。指针落点从准备到临按始终核对为原启动器，不操作桌面组件。
    watch.target=foreground
    try:
        _click(watch,window,identity,binding,None,focus_from=foreground)
    finally:
        watch.target=None
    return True


def _settle_switch(watch,verified,lease,proof,issued,log):
    """仅接受系统已送达的切回结果。原窗、本地执行段、输入空闲都要保持一致。"""
    panel,identity=verified
    # 任务栏切换可能产生输入时间变化。给系统切换窗口的时间，再核对原窗及原段。
    mark=None
    while True:
        watch.check(passive=True)
        if (session_guard.desk is not lease or lease.view_proof()!=proof or watch.target is not None
                or watch.cold is None or watch.done.is_set()):
            raise desktop.Stopped("分身执行段已变化，未点击开始游戏")
        now=desk_lease._ticks()
        stamp=input_stamp()
        if not stamp:
            raise desktop.Stopped("未核实分身输入状态，未点击开始游戏")
        if now-issued<500:
            watch.stop.wait(.025)
            continue
        if mark is None and stamp[0]==watch.stamp:
            # 未改变输入时刻也要等外层按实际前台复核。
            watch.check()
            return
        if mark is None:
            log("分身输入时间有变化，正在核对原启动器。")
        mark=stamp[0]
        # 切回后每次只认原始进程与主窗。任何新游戏引导都交给上层被动等待，不能再点开始。
        games,panels=_launch_snapshot(watch)
        if games or watch.bridge_seen:
            watch.bridge_seen=True
            return
        if len(panels)>1:
            # 已提交的系统切换仍保留回执。不要再作第二次申请。
            return
        if (set(panels)!={panel.pid} or _image(panel.pid)!=identity or _main_panel(panel.pid)!=panel.hwnd
                or not _GUI.IsWindowEnabled(panel.hwnd) or _GUI.IsIconic(panel.hwnd)):
            raise RuntimeError("等待切回时原启动器已变化，未点击开始游戏")
        latest_panel=desktop.Game.inspect(panel.hwnd)
        if (latest_panel.pid!=panel.pid or latest_panel.size!=panel.size
                or _ACTIVE_POPUP(panel.hwnd)!=panel.hwnd or desktop.input_mismatch(latest_panel)):
            raise RuntimeError("启动器窗口、权限或弹层变化，未点击开始游戏")
        # 已提交的切换绝不重发。只更新遮挡检查的原点，后续仍须重新取两张按钮图。
        panel=latest_panel
        # 允许系统异步切回两秒。之后必须一直是同一启动器，无法确认时不接受变化的输入时间。
        if now-issued>=2000 and (_GUI.GetForegroundWindow()!=panel.hwnd or not _panel_clear(panel)):
            # 系统可能只闪动任务栏。仍在原桌面且原面板无遮挡时由外层从新图取焦，不继承这次输入刻度。
            if _outside_panel(_GUI.GetForegroundWindow(),panel) and _panel_clear(panel):
                return
            raise desktop.FocusLost("未能核对任务栏切回后的原窗口，未点击开始游戏")
        if not _busy() and stamp[1]>=_DESK_QUIET:
            watch.check(passive=True)
            if lease.view_proof()!=proof:
                raise desktop.Stopped("分身执行段已变化，未点击开始游戏")
            latest=input_stamp()
            if not latest or latest[0]!=mark or _busy():
                watch.stop.wait(.025)
                continue
            watch.stamp=mark
            watch.check()
            return
        watch.stop.wait(.15)  # 等原窗口完成切换，不影响独立急停。


def _running_button(binding,panels,watch,foreground,log,*,notice=True):
    """在分身桌面或无干扰的浮窗占焦时请求一次系统切换。返回待重新验焦的窗口，未申请则返回空。"""
    from modules.session.preflight import launcher_switch
    verified=_clear_panel(binding,panels,watch,foreground)
    shell,reason=_focus_state(foreground)
    if not verified or not shell:
        if notice:
            log("未申请任务栏切回，"+(reason if not shell else "原启动器可见状态尚未确认")+"。")
        return None
    # 同一次未提交的补查只允许核对原窗口。_clear_panel 已重新比对之前绑定的主窗和进程。
    watch.panel_identity=(verified[0].hwnd,verified[1])
    # 取系统实际安装目录，防止凭同名进程或外部传入路径判断外壳身份。260 为常规系统目录缓冲长度。
    folder=ct.create_unicode_buffer(260)
    if not 0<_KERNEL.GetSystemWindowsDirectoryW(folder,len(folder))<len(folder):
        return None
    source=_image(shell)
    if source[0]!=Path(folder.value)/"explorer.exe":
        return None
    # 外壳进程和实际占焦进程可能不同。只用后者固定原现场，切换始终由前者的唯一运行项发起。
    occupant=desktop.win32process.GetWindowThreadProcessId(foreground)[1] if foreground else None
    prior=_image(occupant) if occupant else None

    def unchanged():
        """提交前要求原前台、进程创建时刻及面板外浮窗边界均未变化。"""
        return (_focus_state(foreground)==(shell,reason) and _image(shell)==source
                and (not occupant or (desktop.win32process.GetWindowThreadProcessId(foreground)[1]==occupant
                                     and _image(occupant)==prior)) and _outside_panel(foreground,verified[0]))

    def authorize():
        """查询完唯一运行项才交回原启动线程，再验本次许可、系统外壳、启动器、按键和引导状态。"""
        session_guard.desk.check()
        return unchanged() and _clear_panel(binding,panels,watch,foreground)==verified

    def eligible():
        """最后一次读原面板和引导状态。可以锁存已经启动，但不能据此重新获得点击资格。"""
        panel,identity=verified
        if (watch.done.is_set() or watch.bridge_seen or watch.target is not None
                or watch.stop.is_set() or not session_guard.unlocked()
                or _launch_snapshot(watch)!=({},panels) or watch.bridge_seen):
            return False
        stamp=input_stamp()
        return (stamp and stamp[0]==watch.stamp and not _busy() and unchanged()
                and _main_panel(panel.pid)==panel.hwnd and _image(panel.pid)==identity
                and _GUI.IsWindowEnabled(panel.hwnd) and not _GUI.IsIconic(panel.hwnd)
                and _ACTIVE_POPUP(panel.hwnd)==panel.hwnd and desktop.Game.inspect(panel.hwnd)==panel
                and not desktop.input_mismatch(panel) and _panel_clear(panel) and time.monotonic()<watch.until)

    lease=session_guard.desk
    proof=lease.view_proof()
    receipt=launcher_switch.request(shell,watch.stop,watch.check,authorize,eligible,log=log)
    if receipt:
        log("已申请切回分身任务栏中唯一运行的官方启动器。等待实际前台，不会重复切换。")
        _settle_switch(watch,verified,lease,proof,receipt[0],log)
        return verified
    if notice:
        log("分身任务栏未确认唯一运行窗口，未点击开始游戏。")
    return None


def _console_taskbar(binding,panels,watch,panel,identity,log):
    """主端普通激活多次未获焦时，只申请一次系统任务栏中唯一的已运行启动器。绝不按屏幕坐标。"""
    from modules.session.preflight import launcher_switch
    shell=_SHELL_WINDOW()
    if not shell or watch.lease is not None or binding.console is None:
        return False
    explorer=_window_pid(shell)
    folder=ct.create_unicode_buffer(260)
    if not explorer or not 0<_KERNEL.GetSystemWindowsDirectoryW(folder,len(folder))<len(folder):
        return False
    shell_image=_image(explorer)
    if shell_image[0]!=Path(folder.value)/"explorer.exe":
        return False
    occupant=_GUI.GetForegroundWindow()
    stamp=input_stamp()
    if not stamp or stamp[1]<1.5 or occupant==panel.hwnd or _window_pid(occupant)==panel.pid:
        return False

    def eligible():
        """查询线程没有点击权。交给系统前再比对桌面、输入、窗口、进程和启动状态。"""
        mark=input_stamp()
        return (watch.cold is binding and watch.lease is None and not watch.done.is_set()
                and watch.target is None and not watch.bridge_seen and not watch.stop.is_set()
                and session_guard.unlocked() and not _busy() and mark and mark[0]==stamp[0]
                and _GUI.GetForegroundWindow()==occupant and _SHELL_WINDOW()==shell
                and _window_pid(shell)==explorer and _image(explorer)==shell_image
                and _main_panel(panel.pid)==panel.hwnd and _image(panel.pid)==identity
                and _GUI.IsWindowEnabled(panel.hwnd) and _ACTIVE_POPUP(panel.hwnd)==panel.hwnd
                and not _GUI.IsIconic(panel.hwnd) and desktop.Game.inspect(panel.hwnd)==panel
                and not desktop.input_mismatch(panel)
                and _launch_snapshot(watch)==({},panels) and not watch.bridge_seen
                and time.monotonic()<watch.until)

    def authorize():
        """唯一按钮已找到，回原看护线程核实文件和当前授权。没有焦点时绝不点击开始游戏。"""
        watch.check()
        _permit(binding,watch.stop)
        return _still_waiting(watch,panels) and eligible()

    return bool(launcher_switch.request(explorer,watch.stop,lambda:watch.check(passive=True),
                                       authorize,eligible,console=binding.console,log=log))


class _Front:
    """一次本机启动的焦点重查。面板与游戏分开计时，开始按钮发送后不会再调回面板。"""

    def __init__(self,watch,history,log):
        self.watch,self.history,self.log=watch,history,log
        self.active=watch.cold is not None and watch.cold.console is not None
        self.stage=None
        self.taskbar=False
        self.panel=watch.panel_identity
        self.due=0.
        self.attempts=0

    def ready(self,stage):
        """回到原窗后的判断必须来自新画面。清除本次失焦的节奏，不重置任务栏提交标记。"""
        if self.stage is not None:
            self.history.stage(stage)
            self.stage=None
            self.attempts=0
            self.due=0.

    def recover(self,binding,*,panels=None,game=None,identity=None,pinned=None):
        """只申请恢复已核实窗口。每次返回后由主循环重查真实焦点、遮挡和进程，不能凭系统回值放行。"""
        watch=self.watch
        if not self.active or watch.target is not None or watch.cold is not binding:
            return
        client=game is not None
        if not client and (watch.bridge_seen or not panels):
            return
        stage="client_front" if client else "panel_front"
        now=time.monotonic()
        if self.stage!=stage:
            self.stage=stage
            self.history.stage(stage)
            self.due=now
            self.attempts=0
            if client:
                self.log("正在恢复本次游戏窗口，未向其他应用输入。" if binding.focus else "已启动游戏，等待手动切回原窗口。")
            else:
                self.log("正在恢复官方启动器，等待原窗口无遮挡。F9 可停止。")
        if now>=(watch.client_until or watch.until)-1:
            raise RuntimeError("新游戏前台未就绪" if client else "启动器前台未就绪")
        if now<self.due or client and not binding.focus:
            return
        mark=input_stamp()
        if not mark or mark[1]<_DESK_QUIET or _busy() or not session_guard.emergency_ready(watch.stop):
            return
        watch.check(passive=True)
        _permit(binding,watch.stop)
        if client:
            hwnd,pid=game.hwnd,game.pid
            if (_image(pid)!=identity or identity[0]!=binding.client or identity[1]<=binding.after
                    or desktop.game_pids()!={pid} or _GUI.GetClassName(hwnd)!="UnrealWindow"
                    or _GUI.GetWindowText(hwnd).strip() not in ("SilverPalace","白银之城","Silver Palace")):
                raise RuntimeError(_CHANGED)
            window=game
        else:
            pid,=panels
            hwnd=_main_panel(pid)
            if not hwnd:
                return  # 还没出现可用的主窗，不消耗激活次数。
            identity=_image(pid)
            if (identity[0]!=binding.panel or pinned is not None and pinned!=(hwnd,identity)
                    or self.panel is not None and self.panel!=(hwnd,identity)):
                raise RuntimeError(_CHANGED)
            if not _still_waiting(watch,panels):
                return
            window=desktop.Game.inspect(hwnd)
            # 过渡小窗不能占用恢复次数，也不能把它绑定为后续可点击的主窗。
            w,h=window.size
            if not _GUI.IsIconic(hwnd) and (w<960 or h<=0 or not 1.70<=w/h<=1.82):
                return
            self.panel=(hwnd,identity)
        if (_window_pid(hwnd)!=pid or not _GUI.IsWindowVisible(hwnd) or desktop.input_mismatch(window)
                or not _GUI.IsWindowEnabled(hwnd) or _ACTIVE_POPUP(hwnd)!=hwnd):
            return
        if not client and self.attempts>=5 and not self.taskbar and mark[1]>=1.5 and _GUI.GetForegroundWindow()!=hwnd:
            self.taskbar=True
            if _console_taskbar(binding,panels,watch,window,identity,self.log):
                self.log("已请任务栏切回唯一的官方启动器，正在核实前台。")
                self.due=time.monotonic()+5
                return
        latest=input_stamp()
        if (not latest or latest[0]!=mark[0] or _busy() or _image(pid)!=identity or _window_pid(hwnd)!=pid
                or _ACTIVE_POPUP(hwnd)!=hwnd or not _GUI.IsWindowEnabled(hwnd)
                or not client and (watch.bridge_seen or _main_panel(pid)!=hwnd)):
            return
        watch.check(passive=True)
        # 普通恢复按立即、1、2、3、4 秒重试，此后每五秒最多一次，不续本阶段时限。
        self.attempts+=1
        self.due=time.monotonic()+min(self.attempts,5)
        if _GUI.IsIconic(hwnd):
            _queue_front(hwnd,watch,stage,restore=True)
            return
        try:
            _GUI.SetForegroundWindow(hwnd)
        except desktop.pywintypes.error as error:
            # 系统可能拒绝本次切换，仍用下一帧的真实前台决定，不重复上报同阶段。
            watch.report_once((stage,"申请前台"),error)
        if _GUI.GetForegroundWindow()==hwnd and _panel_clear(window):
            return
        watch.check(passive=True)
        mark_after=input_stamp()
        if (not mark_after or mark_after[0]!=mark[0] or _busy() or _window_pid(hwnd)!=pid
                or _image(pid)!=identity or _ACTIVE_POPUP(hwnd)!=hwnd
                or _GUI.IsIconic(hwnd) or not _GUI.IsWindowEnabled(hwnd)):
            return
        _queue_front(hwnd,watch,stage)


def _wait_game(binding, watch, log, history):
    """启动交接只有脱敏的文字记录。保留原停止类型、释放保护和一次提交限制。"""
    try:
        return _observe_launch(binding,watch,log,history)
    except Exception as error:
        # 普通失败由外层 managed 在原启动记录中留首报。未进入记录、停机及松键告警保留原兜底。
        trace=getattr(history,"_trace",None)
        if (not isinstance(history,run_history.Run) or history._ended or not trace or trace["closed"]
                or trace["broken"] or trace["lost"] or watch.stop.is_set()
                or isinstance(error,desktop.Stopped) or desktop.release_warning(error)):
            clicks.channel_failed(error,log)
        raise



def _observe_launch(binding, watch, log, history):
    """官方入口可自行开游戏。只在尚无游戏时识别按钮，启动一旦发生就永不返回点击路径。"""
    front=_Front(watch,history,log)
    seen = None
    client_window = None
    clicked = False
    window = identity = None
    rendering=None
    misses=0
    delay=None

    def button_notice(error):
        """原启动记录按阶段和原因保留首份文字。重复的临按变化仍在时间线中保留调用栈。"""
        code="launcher_input" if isinstance(error,_DeskInput) else "launcher_button"
        try:
            incidents.report(history,code,log,watch.stop,error=error,text_only=True,
                             origin="modules/session/preflight/game_launcher.py · _observe_launch",
                             values={**getattr(error,"facts",{}),"attempted":False,"pressed":False})
        except desktop.Stopped:
            raise
        except Exception:
            # 诊断写入故障由原任务统一提示，不能据此恢复过期按钮或跳过原窗复核。
            history._feedback_warning=True

    def unreadable(error):
        """启动器没有游戏控制器。只记录脱敏文字，下一轮先排除官方已自行启动。"""
        nonlocal rendering,misses,delay
        if not misses:
            button_notice(error)
            log("启动器按钮尚未核实，分轮重读原窗口，未发送启动。")
        rendering=rendering or time.monotonic()
        misses+=1
        delay=retrying.retry_delay(misses)
        if delay is None:
            # 局部补读用尽后仍可能正在绘制。只等原窗口新布局，不新增发送次数或延长截止。
            delay=1.
            if misses==retrying.MAX_RETRIES+1:
                log("原窗口按钮尚未就绪，剩余绘制时间内只等新画面，未发启动。")

    # 冷启动最初几秒可能先报窗口可见，随后才完成绘制和登录组件就绪。此时只查窗口，不设输入目标。
    pending=None
    ready_since=None
    display_since=None
    display_notice=False
    # 本机新会话在启动器打开后第 3、6 秒仍有登录组件启动，前 7 秒观察焦点，不凭首帧开始操作。
    settle_desktop=time.monotonic()+7
    quiet_notice=False
    resizing=None
    adapted=False
    stable_since=None
    previous=None
    # 仅在未点过按钮、未见过游戏引导器或游戏时尝试恢复同一个已核实的启动器。
    focus_since=None
    focus_attempt=0
    first_panel=None
    restore_check=22.
    restore_misses=0
    # 第 8 秒起仅查任务栏上已运行的原面板。不能用再启动一个进程来替代窗口切回。
    switch_reads=0
    switch_due=8.
    focus_notice=transition_notice=False
    switch_target=None
    # 原面板已经可见但未获焦时，先走实测上沿取焦。系统已接到的请求不重发。
    # 点击后至少等一秒，仍是原桌面、原面板且无引导才有一次补点机会。
    title_due=7.
    title_misses=0
    title_origin=None
    client_shape=None
    # 每轮先等至下一次轮询或本阶段截止。统一由下方 check 先核急停与本地看护，再报告实际超时阶段。
    while True:
        if delay is None:
            remaining=(watch.client_until or watch.until)-time.monotonic()
            if remaining>0:
                watch.stop.wait(min(.25,remaining))
        else:
            # 等待仍受原绘制、总时限和独立急停约束。每次均先查游戏是否已启动。
            watch.check(passive=True)
            remaining=min(watch.until,rendering+20)-time.monotonic()
            if delay and remaining>0:
                watch.stop.wait(min(delay,remaining))
            delay=None
        # 发出一次启动或观察到真实新进程后，等待期间不再向启动器发出任何操作。
        # 分身按钮的精确复查放在下方的可重读区，先查本体，防止玩家已启动时再按。
        watch.check(passive=True)
        games,panels=_launch_snapshot(watch)
        if not games and len(panels)>1:
            # 官方进程交接期间没有点击对象。只清理局部绘制状态，保留原游戏、原窗口、已发动作及阶段总限。
            watch.target=None
            ready_since=display_since=rendering=None
            misses=0
            if not transition_notice:
                transition_notice=True
                incidents.report(history,"panel_front",log,watch.stop,text_only=True,
                                 origin="modules/session/preflight/game_launcher.py · _observe_launch")
                log("官方启动器正在交接，等唯一原面板或客户端，不另开进程。")
            continue
        if games:
            watch.target = None
            pid = next(iter(games))
            image = watch.client_id[1]
            if (image[0] != binding.client or image[1] <= binding.after
                    or seen is not None and seen != (pid, image)):
                raise RuntimeError(_CHANGED)
            seen = pid, image
            if watch.client_until is None:
                # 仅游戏本体可切换阶段。换窗、平移、窗口暂缺都不重置计时，原实例消失由 _running 拒绝。
                watch.client_until=_client_deadline(binding,watch.stop,log,watch.until,seen)
                history.stage("launcher_client")
            try:
                if watch.cold is not None:
                    # 先读取原窗口真实客户区。不能把已经显示的 16:10 窗口当作主窗还没创建。
                    from modules.session.preflight import desk_game
                    game=desk_game._visible_game(watch.stop,pid,console=watch.cold.console,
                                                 allow_iconic=front.active)
                else:
                    game = desktop.locate(expected_pid=pid, stop=watch.stop)
            except desktop.Stopped:
                raise
            except RuntimeError as exc:
                # 分身明确区分尚未显示的窗口与多实例、权限或会话错误，后者不能拖到普通超时。
                if watch.cold is not None and not isinstance(exc,(desk_game.WindowPending,desktop.WindowMoved)):
                    raise
                # 普通计划新开时，locate 也会用 RuntimeError 报告片头临时尺寸。沿用原观察上限，
                # 只复查已锁定的同一实例；仍须重新核实唯一窗口、权限、完整尺寸与签名才可交接。
                if watch.cold is None and not isinstance(exc,(desktop.WindowPending,desktop.WindowMoved)):
                    watch.report_once("启动窗口",exc)
                previous=stable_since=None
                continue
            # 首次见到可交接的客户区后固定句柄。等桌面空闲时原窗口可移动，
            # 但即使同一个进程另开了窗口，也不能沿用旧窗口的交接许可。
            if client_window is not None and client_window!=game.hwnd:
                raise RuntimeError("原游戏窗口已变化，未接管其他窗口")
            if watch.cold is not None and game.size!=client_shape:
                client_shape=game.size
                log(f"游戏客户区 {game.size[0]}×{game.size[1]}，等待窗口稳定。")
            watch.client_focus=(_GUI.GetForegroundWindow()!=game.hwnd and not _defer_focus(binding,game)
                                or front.active and _GUI.IsIconic(game.hwnd))
            if watch.client_focus:
                previous=stable_since=None
                if front.active:
                    front.recover(binding,game=game,identity=image)
                continue
            if front.active:
                front.ready("launcher_client")
            client_window=game.hwnd
            if watch.cold is not None and game!=previous:
                previous=game
                stable_since=time.monotonic()
            if watch.cold is None and game.size!=desktop.SIZE:
                # 长期计划重启时，locate 也可能返回临时的 16:9 小窗。只等原句柄恢复实测尺寸，
                # 不把临时片头当作文件变化，也不借用新任务的改尺寸许可。
                if resizing is None:
                    resizing=time.monotonic()
                    log("等待计划原游戏窗口完成尺寸调整，未重复启动。")
                if time.monotonic()-resizing>=15:
                    raise RuntimeError("计划原游戏客户区仍非 1920×1080，未交接")
                continue
            if watch.cold is not None and game.size!=desktop.SIZE:
                # 首次加载可短暂显示小窗。原窗口稳定 5 秒后只纠正实测回退尺寸；其他大小不强行适配。
                if resizing is None:
                    resizing=time.monotonic()
                    log("游戏窗口正在调整，等待 1920×1080 客户区。")
                if not adapted and game.size==(1600,1000) and time.monotonic()-stable_since>=5:
                    # 窗口暂未就绪时仍可再核实。仅在真正提交过尺寸请求时禁止再次调整。
                    adapted=desk_game.fit_opened(game,binding,image[1],watch)
                    if adapted:
                        resizing=time.monotonic()
                        log("已请求适配新窗口，正在回读真实客户区。")
                if time.monotonic()-resizing>=15:
                    raise RuntimeError(f"游戏客户区仍为 {game.size[0]}×{game.size[1]}。请检查游戏窗口模式，再核实画面。")
                continue
            if watch.cold is not None and time.monotonic()-stable_since<4:
                # 片头曾先出现临时 1080p 窗口，再切到实际客户区。短暂达标不交给后续控制器。
                continue
            if not watch.ready_client(game):
                if not quiet_notice:
                    history.stage("launcher_idle")
                    log("已发现新游戏，等桌面空闲后核对原窗口。按 F9 可取消。")
                    quiet_notice=True
                continue
            _permit(binding, watch.stop)
            client=_read_client(game,watch.stop,image,binding.metadata,binding.approved)
            if client is None:
                # 原进程已看见，回去只等原窗稳定。seen 和 client_window 不能清空，禁止重发启动。
                previous=stable_since=None
                log("原游戏窗口在版本核实时移动，重新等原窗稳定，未重发启动。")
                continue
            if (game.size != desktop.SIZE or desktop.input_mismatch(game) or client.digest != binding.approved
                    or client.identity[2] != image[1] or client.identity[3:] != binding.metadata
                    or _launch_snapshot(watch)[0] != games):
                raise RuntimeError(_CHANGED)
            if not watch.ready_client(game):
                continue
            history.stage("launcher_client")
            # 交接时还要核实创建时刻和文件身份，避免仅凭可能复用的窗口句柄接受另一实例。
            watch.stop._maid49_opened_identity=client.identity
            return game
        if seen is not None:
            raise RuntimeError("游戏启动后已退出，本轮不再启动")
        if clicked or watch.bridge_seen:
            watch.target=None
            continue
        if not panels:
            if window is not None:
                raise RuntimeError("启动器窗口已退出")
            continue
        pid = next(iter(panels))
        panel_image=_image(pid)
        if panel_image[0]!=binding.panel:
            raise RuntimeError(_CHANGED)
        if first_panel is None:
            first_panel=(pid,panel_image)
        hwnd = _GUI.GetForegroundWindow()
        watch.waiting_focus=_window_pid(hwnd)!=pid
        if title_origin is not None and hwnd!=title_origin:
            # 已经获焦或换成了另一前台，原取焦动作不能再视作未生效。
            title_due=None
        if watch.waiting_focus:
            ready_since=None
            if front.active:
                # 切去其他程序后撤回旧按钮与采样。曾经看见过窗口也要重新申请原窗口前台。
                if window is not None:
                    pending=(window.hwnd,identity)
                if pending is not None and (not _GUI.IsWindow(pending[0]) or _image(pid)!=pending[1]):
                    raise RuntimeError("原启动器窗口变化，未点击开始游戏")
                watch.target=None
                window=identity=display_since=None
                front.recover(binding,panels=panels,pinned=pending)
                continue
            reason=None
            if window is not None:
                if not _GUI.IsWindow(window.hwnd) or _image(pid)!=identity:
                    raise desktop.FocusLost(desktop.STOP_MESSAGES["focus_lost"])
                watch.target=None
                if watch.cold is None:
                    continue
                reason=_focus_state(hwnd)
                if not reason[0] and reason[1]!=_HIDDEN_FOCUS:
                    continue
                # 读过首帧后失焦也走原窗恢复。撤销旧按钮，保留首次核实的身份。
                pending=watch.panel_identity=(window.hwnd,identity)
                window=identity=display_since=None
            if watch.cold is not None:
                # 取焦等待不能消耗读图时限。临按已撤时 window 可能为空，仍按绑定的原面板丢弃旧绘制时间。
                if pending is not None and (rendering is not None or display_since is not None):
                    reason=reason or _focus_state(hwnd)
                    if reason[0] or reason[1]==_HIDDEN_FOCUS:
                        rendering=display_since=None
                        misses=0
                if focus_since is None:
                    focus_since=time.monotonic()
                    log("正在核实分身内的原启动器，"+_focus_state(hwnd)[1]+"。")
                elapsed=time.monotonic()-focus_since
                if switch_target is not None:
                    # 可能已经执行的任务栏动作不能再发，甚至不能再唤起快捷入口。原窗口发生替换也不重新选取。
                    panel,original=switch_target
                    if panel.pid!=pid or _image(pid)!=original or not _GUI.IsWindow(panel.hwnd):
                        raise RuntimeError("等待切回时原启动器已变化，未点击开始游戏")
                if title_due is not None and elapsed>=title_due and hwnd and _shell_front(hwnd):
                    try:
                        sent=_activate_panel(binding,panels,watch,hwnd)
                    except (_DeskInput,_ButtonChanged) as error:
                        watch.check(passive=True)
                        if watch.bridge_seen or watch.client_id is not None:
                            continue
                        button_notice(error)
                        sent=False
                    spent=time.monotonic()-focus_since
                    if sent:
                        log("已轻点原启动器上沿，等待核实前台。未点击开始游戏。")
                        title_misses=0
                        title_origin=hwnd
                        next_check=spent+max(1.,desktop.USER.GetDoubleClickTime()/1000+.15)
                        title_due=next_check if watch.focus_presses<2 else None
                        # 先读上沿取焦结果，再考虑现有的系统任务栏切换。
                        if switch_due is not None:
                            switch_due=max(switch_due,next_check)
                        continue
                    title_misses+=1
                    retry=retrying.retry_delay(title_misses)
                    title_due=None if retry is None else spent+retry
                if switch_target is not None:
                    # 系统已接收任务栏请求，允许从新画面核实上沿。禁止重复向任务栏提交或重开入口。
                    continue
                # 首次展开后给系统两秒布置窗口。第 2、5 秒只唤回原面板，不点按钮或向别的窗口发键。
                if focus_attempt<2 and elapsed>=(2,5)[focus_attempt]:
                    # 识字过程中失焦可能已跨过两个时点。只做当前一次，不在相邻两轮补发过时请求。
                    focus_attempt=2 if elapsed>=5 else 1
                    watch.check()
                    _permit(binding,watch.stop)
                    # 复用前已在 _reuse 内查过引导进程和原面板，避免连续枚举两次。
                    _reuse(binding,panels,watch)
                    continue
                elif switch_due is not None and elapsed>=switch_due and _shell_front(hwnd):
                    # 仅在未交给系统时补查唯一运行项。request 在调用前锁存提交，回执迟到也不重发。
                    switch_target=_running_button(binding,panels,watch,hwnd,log,notice=not switch_reads)
                    if switch_target is not None and title_origin is None:
                        title_due=time.monotonic()-focus_since+2.
                    if switch_target is None:
                        switch_reads+=1
                        pause=retrying.retry_delay(switch_reads)
                        switch_due=None if pause is None else time.monotonic()-focus_since+pause
                # 前台仍被隐藏窗口占用时，仅尝试一次异步还原。缺少原面板只读补查，总时限不变。
                if (restore_check is not None and elapsed>=restore_check and switch_target is None
                        and not watch.bridge_seen and not watch.focus_presses):
                    restore_check=elapsed+1.
                    if hwnd and not _GUI.IsWindowVisible(hwnd) and _focus_state(hwnd)[1]==_HIDDEN_FOCUS:
                        if _restore_waiting_panel(binding,panels,watch,hwnd,first_panel,pending,log):
                            restore_check=None
                            continue
                        restore_misses+=1
                        pause=retrying.retry_delay(restore_misses)
                        restore_check=None if pause is None else time.monotonic()-focus_since+pause
                if not focus_notice and elapsed>=22 and switch_target is None and not watch.bridge_seen:
                    focus_notice=True
                    log("分身内"+_focus_state(hwnd)[1]+"，继续等待原官方启动器回到前台，F9 可停止。")
                    # 只记录本次原面板的固定状态，不保存桌面、进程路径、标题或账号。
                    original=_main_panel(pid,restore=True)
                    status=("尚未取得唯一原面板" if not original else
                            "原面板隐藏" if not _GUI.IsWindowVisible(original) else
                            "原面板最小化" if _GUI.IsIconic(original) else "原面板可见")
                    run_trace.put(history,"流程",{"具体阶段":"启动器取焦等待",
                        "检查结果":f"{status} · 取焦 {watch.focus_presses} 次 · 按钮识读 {watch.scans} 次"})
            continue
        # 绘制时限只约束原面板占焦后的识字。取焦有自己的节奏，整次启动始终共用原始总时限。
        if rendering is not None and time.monotonic()>=rendering+20:
            raise RuntimeError("启动器开始游戏按钮连续核对失败，未发送启动，请本人查看")
        if window is None:
            if watch.cold is not None:
                # 实测首次启动两秒内曾有一帧被遮挡，登录浮窗也可能在四秒后才出现。先看原窗、再等稳定。
                now=time.monotonic()
                current=desktop.Game.inspect(hwnd)
                original=_image(pid)
                if original[0]!=binding.panel or current.pid!=pid:
                    raise RuntimeError(_CHANGED)
                main=_main_panel(pid)
                if (front.active and main is None and pending is None and front.panel is None
                        and now<settle_desktop):
                    # 正在绘制主面板时只观察。没有识别到国服主窗前，不能把过渡窗当成可操作的目标。
                    ready_since=None
                    continue
                if main!=hwnd or _ACTIVE_POPUP(hwnd)!=hwnd:
                    raise RuntimeError("启动器有其他窗口等待处理，未点击开始游戏")
                if pending is None:
                    pending=(hwnd,original)
                if (hwnd,original)!=pending or front.panel is not None and front.panel!=pending:
                    raise RuntimeError("启动器主窗已更换，未点击开始游戏")
                w,h=current.size
                layout=w>=960 and h>0 and 1.70<=w/h<=1.82
                iconic=_GUI.IsIconic(hwnd)
                clear=layout and not iconic and _panel_clear(current)
                if front.active and (iconic or layout and not clear):
                    ready_since=display_since=None
                    front.recover(binding,panels=panels,pinned=pending)
                    continue
                if (not _GUI.IsWindowEnabled(hwnd) or iconic or desktop.input_mismatch(current)):
                    raise RuntimeError("启动器状态或权限待确认，未点击开始游戏")
                if not clear:
                    # 只在任何输入和按钮识别之前补读。沿用原来 20 秒绘制上限，不移动遮挡窗口。
                    display_since=display_since or now
                    ready_since=None
                    if not display_notice:
                        log("正在等官方启动器绘制完成和遮挡消失，尚未点击。")
                        display_notice=True
                    if now-display_since>=20:
                        raise desktop.Obscured("启动器持续被遮挡或布局不稳定，未点击开始游戏")
                    continue
                display_since=None
                front.ready("launcher_wait")
                # 连续 1 秒至少四个识别间隔。位置或尺寸变动时舍弃旧快照，原总超时与 F9 始终生效。
                if not ready_since or ready_since[0]!=current:
                    ready_since=(current,now)
                    continue
                if now-ready_since[1]<1 or now<settle_desktop:
                    continue
                watch.check()
                if _GUI.GetForegroundWindow()!=hwnd:
                    ready_since=None
                    continue
            if switch_target is not None:
                panel,original=switch_target
                if hwnd!=panel.hwnd or pid!=panel.pid or _image(pid)!=original or _main_panel(pid)!=hwnd:
                    raise RuntimeError("切回的不是原官方窗口，未点击开始游戏")
                log("已核实分身原启动器取得焦点，开始重新识别按钮。")
            window, identity = desktop.Game.inspect(hwnd), _image(pid)
            # 等待桌面空闲期间面板可能被替换。不得把新读到的进程身份反过来当作原窗。
            if (window.pid!=pid or identity[0]!=binding.panel or _main_panel(pid)!=hwnd
                    or pending is not None and (hwnd,identity)!=pending
                    or watch.panel_identity is not None and (hwnd,identity)!=watch.panel_identity
                    or front.panel is not None and (hwnd,identity)!=front.panel):
                raise RuntimeError("启动器不是已核实的原主窗，未点击开始游戏")
        if watch.target is None:
            watch.check()
            watch.focus_changed.clear()
            watch.target=window.hwnd
        try:
            first = _scan_button(watch,window,identity)
            if not first:
                # 只读等待同一官方窗口完成绘制。遇到登录、更新或验证由 _button 直接交还。
                unreadable(_ButtonChanged("开始游戏按钮未读清"))
                continue
            if rendering is not None and time.monotonic()>=rendering+20:
                raise RuntimeError("启动器按钮重读超过绘制时限，未发送启动")
            try:
                _click(watch, window, identity, binding, first)
            except _ButtonChanged as error:
                # 托管器在实际发送前撤掉许可。实际键鼠已发、释放失败和陌生窗口不会进入此分支。
                watch.check(passive=True)
                if not watch.bridge_seen and watch.client_id is None:
                    unreadable(error)
                continue
        except _DeskInput as error:
            # 该异常只能发生在发出点击前。重新读同一 HWND 的新布局，不能沿用被拖动前的坐标。
            watch.target=None
            button_notice(error)
            watch.check(passive=True)
            if (not _GUI.IsWindow(window.hwnd) or _image(pid)!=identity or
                    desktop.win32process.GetWindowThreadProcessId(window.hwnd)[1]!=pid):
                raise RuntimeError(_CHANGED)
            if watch.cold is not None:
                pending=(window.hwnd,identity)
                watch.panel_identity=pending
                window=ready_since=None
            else:
                window=desktop.Game.inspect(window.hwnd)
            continue
        clicked = True
        history.stage("launcher_client")
        log("已点击一次开始游戏，等待新的前台游戏窗口")


def _prepare_window(binding,panels,watch,log):
    """在同一启动锁内处理两端的新开、计划重启。只开面板、已有游戏或引导均绕开此处。"""
    try:
        enabled=startup_window.preference()
    except (OSError,ValueError) as error:
        clicks.channel_failed(error,log)
        log("无法读取固定 1080p 偏好，保留游戏设置，仍核实实际窗口。")
        return
    if not enabled:
        return

    def ready():
        """写入前再核实原桌面、版本和进程。若玩家抢先启动，只交给原来的等待逻辑。"""
        watch.check(passive=True)
        _permit(binding,watch.stop)
        games,current=_running(watch.stop,watch=watch)
        if games or watch.bridge_seen:
            watch.bridge_seen=True
            return False
        if current!=panels:
            raise _PanelTransition("保存窗口设置前启动器发生变化，未重复启动")
        watch.check(passive=True)
        return True

    # 只有文件尚未写入且明确遇到共享冲突时才重试。首轮立即补读，随后间隔 1、2、3、4 秒。
    for attempt in range(retrying.MAX_RETRIES+1):
        if attempt:
            delay=retrying.retry_delay(attempt)
            if delay is None or time.monotonic()+delay>=watch.until:
                return
            watch.stop.wait(delay)
        if not ready():
            return
        try:
            changed=startup_window.apply(binding.client,ready)
        except startup_window.Busy as error:
            if attempt<retrying.MAX_RETRIES:
                if attempt==0:
                    clicks.channel_failed(error,log)
                    log("游戏正在保存显示设置，等待后重新核对。")
                continue
            log("显示设置仍被占用，保留原值，继续核实实际游戏窗口。")
        except startup_window.Unavailable as error:
            clicks.channel_failed(error,log)
            log("未能核实游戏窗口配置，保留原值。请检查游戏内的 1920×1080 窗口设置。")
        else:
            if changed is not None:
                log("已写入 1920×1080 窗口设置，启动后将核实实际尺寸。" if changed else
                    "已确认游戏配置为 1920×1080 窗口，无需改写。")
        return


def _settle_new_desktop(watch,history,log):
    """只错开新分身登录时的程序集中启动。已有窗口、已就绪桌面及主桌面不等。"""
    if watch.cold is None or watch.cold.console is not None or watch.lease is None:
        return
    # 在分身创建后 13～16 秒启动，原进程出现但未显示面板。
    # 分开执行成功。以外壳进程的实际年龄扣除已过时间，等待仍包含在本次总时限内。
    shell=_SHELL_WINDOW()
    pid=_window_pid(shell)
    if not pid:
        return
    try:
        started=_image(pid)[1]
    except (OSError,RuntimeError,desktop.pywintypes.error) as error:
        watch.report_once(("panel_front","读取桌面就绪时间"),error)
        return
    now=ct.c_ulonglong()
    _KERNEL.GetSystemTimeAsFileTime(ct.byref(now))
    age=(now.value-started)/10_000_000
    if not 0<=age<30:
        return
    begin=time.monotonic()
    end=min(begin+(30-age),watch.until)
    log("新分身正在完成登录，随后自动打开官方启动器。F9 可停止。")
    while (left:=end-time.monotonic())>0:
        watch.check(passive=True)
        if watch.bridge_seen or _SHELL_WINDOW()!=shell:
            break
        games,panels=_launch_snapshot(watch)
        if games or panels or watch.bridge_seen:
            break
        watch.stop.wait(min(.5,left))
    watch.check()
    run_trace.put(history,"流程",{"具体阶段":"等待新分身完成登录",
        "检查结果":f"外壳已运行 {age:.1f} 秒 · 本次错开启动 {(time.monotonic()-begin):.1f} 秒"})


def launch(binding, stop, log, *, notify=None, pending=None):
    """只交接已核实的新游戏原窗。pending 表示原引导已有启动请求，始终禁止唤起面板或点击按钮。"""
    _check(stop)
    if pending is not None:
        if (not isinstance(binding,ColdBinding) or binding.console is None or pending.image[0]!=binding.bridge
                or not _bridge_unchanged(binding.bridge,binding.bridge_meta)):
            raise RuntimeError("正在运行的引导程序与原安装不符，未重复启动")
        binding=replace(binding,after=pending.image[1])
    # 只保存启动阶段和耗时。启动器路径、窗口标题与账号信息不写入反馈。
    with desktop.exclusive(),run_history.managed("standby_open",True,False,notify,log,stop) as (_,history):
        history.stage("launcher_verify")
        cold=binding if isinstance(binding,ColdBinding) else None
        if cold is not None:
            cold.check_desktop()
            log("分身已接入，正在核实原启动器。分身内按 F9 可停。" if cold.console is None else
                "前台任务正在核实官方启动器，按 F9 可停止。")
        watch=_Watch(stop,cold,log=log)
        if pending is not None:
            watch.bridge_seen=True
            watch.bridge_id=(pending.pid,pending.image[1])
            watch.client_id=pending.client
        watch.thread.start()
        try:
            if not watch.ready.wait(2):  # 看护启动最多等两秒，未就绪绝不发起程序。
                raise desktop.Stopped(desktop.STOP_MESSAGES["hotkey"])
            watch.check()
            if not desktop.DPI_READY or not desktop.physical_pixels():
                raise RuntimeError("未核实系统缩放，停止启动")
            _permit(binding, stop)
            with _pair(binding.boot, binding.panel, stop) as files:
                games, panels = _running(stop,cold=cold is not None and pending is None,watch=watch)
                if (files != binding.files or games and pending is None
                        or panels and _image(next(iter(panels)))[0] != binding.panel):
                    raise RuntimeError("游戏仍在运行或官方入口已变化，未重复启动")
                watch.check()
                if not watch.bridge_seen and pending is None and not games:
                    _prepare_window(binding,panels,watch,log)
                    watch.check()
                # 正常退出游戏后官方主窗常会自行出现。复用时不重复启动根入口。
                if watch.bridge_seen:
                    log("官方引导程序已在启动，只等待核实游戏本体。")
                elif _reuse(binding,panels,watch):
                    log("已发现游戏启动，等待核实游戏本体。" if watch.bridge_seen else
                        "已复用当前官方启动器，等待开始游戏按钮")
                else:
                    watch.check()
                    _settle_new_desktop(watch,history,log)
                    # 复用检查期间可能已自动启动。最后一刻重查，已有游戏、引导或新面板时不再启动根入口。
                    started,latest=_launch_snapshot(watch)
                    if started or watch.bridge_seen or latest or panels:
                        watch.bridge_seen=bool(started or watch.bridge_seen)
                        log("官方启动状态已变化，等待核实原程序。")
                    else:
                        watch.check(passive=True)
                        subprocess.Popen([str(binding.boot), "--from-shortcut"], cwd=str(binding.boot.parent), shell=False)
                        log("已调用一次官方启动器，等待游戏或开始游戏按钮")
                history.stage("launcher_wait")
                game = _wait_game(binding, watch, log, history)
        except (OSError, desktop.pywintypes.error) as exc:
            raise RuntimeError("无法正常启动或核实官方程序，请本人查看权限、验证或更新提示") from exc
        finally:
            watch.done.set()
            watch.thread.join(2)  # 保证离开互斥区前释放本阶段热键，不与下一轮看护重叠。
            if watch.thread.is_alive():
                stop.set()
                if session_guard.desk is not None:
                    session_guard.desk.unsafe=True
                    session_guard.desk.cancel("分身启动看护退出未确认")
                raise desktop.Stopped("启动看护未正常退出，已取消后续任务")
            try:
                watch.trace(history)
            except Exception as error:
                # 诊断错误走公共留证，不能掩盖已锁存的急停、松键或原启动异常。
                clicks.channel_failed(error,log)
            if watch.failure is not None:
                clicks.channel_failed(watch.failure,log)
                watch.failure=None
        _check(stop)
        # 客户端初现时可先画出厂商标志，再展示资源进度。只把本次核验的真实窗口交给首次启动检查。
        stop._maid49_opened=game
        stop._maid49_boot=binding.boot
        return game
