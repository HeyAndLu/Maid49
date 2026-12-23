"""长时日常和桌面分身共用的一次性官方启动流程，不保存启动器路径或登录资料。"""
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

import desktop
import vision
from devtools import input_release, run_history, safety, session_guard, desk_lease
from devtools.input_guard import MODIFIERS
from engine.vine_focus import input_stamp


# 国服官方快捷方式只指向根入口，真正显示窗口的是同根四段数字版本目录下的程序。
_BOOT = "Launcher.exe"
_PANEL = "SilverPalaceLauncherCN.exe"
_VERSION = re.compile(r"[0-9]{1,5}(?:\.[0-9]{1,5}){3}")
_SELECT = "请先打开白银之城官方启动器，或手动选择其安装目录中的 Launcher.exe"
_CHANGED = "官方启动器或客户端已变化，请本人核实后重新开始"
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

    def check_desktop(self):
        """复核准备时的桌面类型和会话。主桌面检查实际控制台，子桌面继续检查原有独立许可。"""
        if self.console is None:
            if session_guard.desk is None or desk_lease.is_console():
                raise RuntimeError("没有本次分身授权")
            session_guard.desk.check()
        elif (session_guard.desk is not None or not desk_lease.is_console()
              or self.console!=desk_lease._session(os.getpid())):
            raise RuntimeError("本轮前台启动桌面已变化，未切换执行位置")


def _check_liveness(stop):
    """检查传入的停止事件和便携入口，失效时抛出停止异常。只读检查不读取键盘状态。"""
    if stop.is_set() or not session_guard.launcher_alive():
        stop.set()
        raise desktop.Stopped("已取消本轮游戏启动")


def _check(stop):
    """在执行游戏启动的桌面检查 F9、停止事件和便携入口，已撤销时抛出急停异常。"""
    if desktop.USER.GetAsyncKeyState(desktop.wc.VK_F9) & 0x8001:
        session_guard.mark_f9(stop)
        raise desktop.Stopped(desktop.STOP_MESSAGES["f9"])
    _check_liveness(stop)


class _Entry(ct.Structure):
    """Windows PROCESSENTRY32W。只取进程名、进程号和父进程号，堆地址随指针宽度对齐。"""
    _fields_ = [("size", wt.DWORD), ("usage", wt.DWORD), ("pid", wt.DWORD),
                ("heap", ct.c_size_t), ("module", wt.DWORD), ("threads", wt.DWORD),
                ("parent", wt.DWORD), ("priority", wt.LONG), ("flags", wt.DWORD),
                ("exe", wt.WCHAR * 260)]


class _PanelTransition(RuntimeError):
    """官方入口唤起已运行的启动器时，可能瞬间出现两个同名进程。期间禁止选择或输入。"""


class _BridgePending(RuntimeError):
    """官方引导程序已在运行。只允许等它交接给原游戏，不能另外发出启动请求。"""

    def __init__(self,pid):
        """记录同一会话中已见的引导进程及创建时刻，传递给只读交接，不记录路径到日志。"""
        super().__init__("游戏引导进程仍在运行，未重复启动")
        self.pid=pid
        self.image=_image(pid)


class _DeskInput(RuntimeError):
    """分身里刚有操作，废弃尚未按下的启动器证据，只能回到原窗重新读取。"""


# 两个启动器读图间隔。分身里有人操作时先让出这段时间，避免与玩家拖动鼠标竞争。
_DESK_QUIET=.5


class _ButtonChanged(RuntimeError):
    """仅限原窗口内实际按下之前的按钮笔画变化。返回启动器的双帧取证，不重放点击。"""


def _running(stop,*,cold=False,watch=None,host_probe=False,bridges=None):
    """按本次启动类型和看护检查进程，返回游戏与启动器的父进程表。host_probe 只供主端展开前查冲突。"""
    # 主端只枚举进程，不能让别的应用刚按过的 F9 取消分身。真正启动及所有子端检查仍用本桌面 F9。
    check=_check_liveness if host_probe and cold and watch is None and session_guard.desk is None else _check
    check(stop)
    # 主端复用已断开的本机子会话时，允许那个桌面的原进程留给子端复核。其他会话仍是冲突。
    resume_session=None
    if check is _check_liveness:
        from devtools import desk_bus
        resume_session=desk_bus.current_child()
    _KERNEL.CreateToolhelp32Snapshot.restype = wt.HANDLE
    snap = _KERNEL.CreateToolhelp32Snapshot(2, 0)  # TH32CS_SNAPPROCESS
    if snap == ct.c_void_p(-1).value:
        raise RuntimeError("无法检查游戏进程")
    games, panels = {}, {}
    try:
        row = _Entry()
        row.size = ct.sizeof(row)
        valid = _KERNEL.Process32FirstW(wt.HANDLE(snap), ct.byref(row))
        while valid:
            check(stop)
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
                raise _BridgePending(row.pid)
            if name=="silverpalaceclient.exe" and watch is not None:
                # 任一启动方式看到引导进程后只等本体。它不能替代游戏文件、进程与窗口核验。
                watch.bridge_seen=True
            if name=="silverpalaceclient.exe" and watch is not None and watch.cold is not None:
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
    if len(games)>1:
        raise RuntimeError("发现多个客户端，未启动游戏")
    if len(panels)>1:
        raise _PanelTransition("官方启动器尚未稳定，未选取任何进程")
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
    game.verify(False)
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
    with _pair(boot, panel, stop) as files:
        found = safety.client(game)
        if (found.digest != prefs.approved or found.identity[2] != birth
                or _running(stop) != (games, panels) or panels and _image(pid) != (panel, started)):
            raise RuntimeError(_CHANGED)
        binding = Binding(boot, panel, files, client, prefs.approved, found.identity)
    _check(stop)
    log("已核实本轮官方启动器与游戏版本，关闭助手后不保留入口")
    return binding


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

    def __init__(self,stop,cold=None):
        """绑定停止事件和可选的本次分身启动凭据。两分钟总时限包含等待按键松开。"""
        self.stop = stop
        self.done = threading.Event()
        self.ready = threading.Event()
        self.target = None
        self.cold=cold
        self.lease=session_guard.desk if cold is not None else None
        self.ticket=self.lease.view_proof()[0] if self.lease is not None else None
        self.focus_changed=threading.Event()
        self.panel_identity=None
        self.bridge_seen=False
        self.bridge_id=None
        # 主桌面刚确认的本轮和分身等键鼠短暂松开。无人值守的长期唤醒保留十五秒空闲条件。
        self.quiet=_DESK_QUIET if cold is not None else 15
        self.stamp=None
        self.until = time.monotonic() + 120
        self.pulse = 0.
        self.reason = "cancelled"
        self.thread = threading.Thread(target=self.run, daemon=True)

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

    def run(self):
        """单独注册 F9，看护输入桌面、睡眠和前台通知。只置停止标记，不切窗口。"""
        hot = session_guard.Hotkey(self.changed,stop=self.stop)
        clock = session_guard.Clock()
        try:
            hot.open()
            while not self.done.is_set() and not self.stop.is_set():
                if hot.pressed() or desktop.USER.GetAsyncKeyState(desktop.wc.VK_F9) & 0x8001:
                    self.fail("f9")
                    break
                issue = clock.feed(*session_guard.counters())
                if issue or not session_guard.unlocked() or not session_guard.launcher_alive():
                    self.fail(issue or "locked")
                    break
                self.pulse = time.monotonic()
                if self.pulse >= self.until:
                    self.fail("watchdog")
                    break
                self.ready.set()
                self.done.wait(.025)  # 急停轮询间隔 25 毫秒，不受文字识别和文件核验阻塞。
        except Exception:
            self.fail("watchdog" if self.ready.is_set() else "hotkey")
        finally:
            try:
                hot.close()
            except Exception:
                self.fail("hotkey")
            finally:
                # 即便退出时注销热键失败，也要让等待中的任务收到停止信号。
                self.ready.set()

    def _desk_idle(self):
        """依本次启动类型等键鼠松开。临按冲突先退出托管再重读。"""
        while True:
            self.check(passive=True)
            if session_guard.desk is not self.lease or self.lease is not None and self.lease.view_proof()[0]!=self.ticket:
                raise desktop.Stopped("本次分身执行段已变")
            info=input_stamp()
            if not info:
                raise RuntimeError("无法核对启动器输入状态")
            if self.target is not None:
                if self.focus_changed.is_set() or _busy() or info[0]!=self.stamp:
                    raise _DeskInput("刚有操作，启动器按钮尚未按下")
                return
            # 还没有目标时可以等待，不能在按键托管锁中等待或重新授权。
            if not _busy() and (info[0]==self.stamp or info[1]>=self.quiet):
                self.stamp=info[0]
                return
            self.stop.wait(.025)  # 与独立看护的轮询间隔一致，保留 F9 和任务总限。

    def check(self,*,passive=False):
        """默认检查全部输入条件。只读等待已启动的客户端时仍核对 F9、心跳、锁屏和原入口。"""
        if self.stop.is_set():
            raise desktop.Stopped(desktop.STOP_MESSAGES[self.reason])
        _check(self.stop)
        if self.cold is not None:
            self.cold.check_desktop()
        if time.monotonic() >= self.until:
            raise RuntimeError("启动游戏超时，请本人查看官方启动器")
        if not self.thread.is_alive() or time.monotonic() - self.pulse > session_guard.MAX_GAP_MS / 1000:
            raise desktop.Stopped(desktop.STOP_MESSAGES["watchdog"])
        if not passive:
            self._desk_idle()
        _check(self.stop)

    def ready_client(self,game):
        """接收本轮新游戏快照。仅在前台与输入都稳定时返回真，其余时间不点击，沿用启动总时限。"""
        self.check(passive=True)
        info=input_stamp()
        if not info or self.target is not None:
            raise RuntimeError("无法确认启动交接时的桌面状态")
        # 不刷新点击前的授权时间戳，也不触碰其他窗口。有人操作只占用原本的启动等待时间。
        if _busy() or info[0]!=self.stamp and info[1]<self.quiet or _GUI.IsIconic(game.hwnd):
            return False
        # 校验客户端摘要期间可能切走。只接住这一次前台变化，不吞掉停机、锁屏或身份异常。
        try:
            game.verify()
        except desktop.FocusLost:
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


def _window(watch, window, identity, point=None):
    """复核前台国服 Qt 窗口、创建时刻、权限、角点和按钮归属。不激活或还原任何窗口。"""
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
    if (not _GUI.IsWindowVisible(hwnd) or _GUI.IsIconic(hwnd) or _GUI.GetForegroundWindow()!=hwnd
            or current!=window or w<960 or h<=0 or not 1.70<=w/h<=1.82 or not _panel_clear(window,point)):
        raise _DeskInput("启动器原窗口位置或遮挡发生变化，未按下")


def _frame(watch, window, identity):
    """只抓本次原生前台窗口的客户区，归一化到 1080p，按项目规则屏蔽左下身份区。"""
    _window(watch, window, identity)
    x, y = window.origin
    w, h = window.size
    rgb = desktop.ImageGrab.grab((x, y, x+w, y+h), all_screens=True)
    _window(watch, window, identity)
    cv = desktop.cv2
    image = cv.resize(cv.cvtColor(desktop.np.asarray(rgb), cv.COLOR_RGB2BGR), desktop.SIZE)
    image[1035:, :420] = 0
    return image


def _button(frame):
    """仅返回已知右下范围内全页唯一的高置信完整文字，空白绘制帧可以短暂等待。"""
    page = vision.scan(frame)
    if page.has(*_BLOCK):
        raise RuntimeError("出现更新或身份验证页面，请本人处理")
    if not page.labels:
        return None
    button = page.only(("开始游戏",), (1300, 760, 1900, 1050))
    # 启动器先画背景再绘制按钮，只有半帧时重新读取。多个同名入口不能靠坐标猜。
    if page.text.count("开始游戏")>1:
        raise RuntimeError("发现多个开始游戏按钮，未点击")
    return button if page.text.count("开始游戏")==1 else None


def _click(watch, window, identity, binding, button, frame):
    """用项目独立松键进程托管唯一一次左键。移动前和按下前都回读原位笔画及窗口归属。"""
    point = window.point(button.x, button.y)
    x, y = button.x, button.y
    # 与普通按钮的即时核对一致，检查中心左右 72、上下 24 个基准像素内的文字笔画。
    box = (x-72, y-24, min(1920, x+73), min(1080, y+25))

    def confirm(code=None):
        """移动前 code 为空，左键登记后再核对悬停落点及同一按钮，不在这里重试。"""
        games, panels = _running(watch.stop,watch=watch)
        if games or watch.bridge_seen:
            # 官方入口自行启动时终止这一对尚未发出的证据，等待循环只核对新游戏，不得再按。
            watch.bridge_seen=True
            watch.target=None
            raise _ButtonChanged("游戏已开始启动，未按启动器")
        if set(panels) != {window.pid}:
            raise RuntimeError("启动状态已变化，未点击开始游戏")
        fresh = _frame(watch, window, identity)
        if not vision.same_feature(frame, fresh, box):
            raise _ButtonChanged("开始游戏按钮已变化，未操作")
        _window(watch, window, identity, point)
        if code is not None and (code != desktop.wc.VK_LBUTTON or desktop.win32api.GetCursorPos() != point):
            if code==desktop.wc.VK_LBUTTON:
                raise _DeskInput("指针已移动，未按旧位置")
            raise desktop.Stopped(desktop.STOP_MESSAGES["interference"])
        if _GUI.GetForegroundWindow()!=window.hwnd or _GUI.WindowFromPoint(point)!=window.hwnd:
            raise _DeskInput("启动器临按落点被挡住，未发送")
        watch.check()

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
            held = input_release.Ownership(relay, confirm, failed)
            _permit(binding, watch.stop)
            confirm()
            try:
                desktop.win32api.SetCursorPos(point)
            except desktop.pywintypes.error as exc:
                watch.check()
                raise _DeskInput("启动器指针尚未定位，未按下") from exc
            # 自己移动后只更新这次定位的时间。分身同时有人移动或按住鼠标就让出按钮，不发送。
            mark=input_stamp()
            if not mark or _busy() or desktop.win32api.GetCursorPos()!=point:
                raise _DeskInput("鼠标正在操作，未按启动器")
            watch.stamp=mark[0]
            watch.stop.wait(.04)  # 留一帧给按钮悬停绘制，真正按下前由 confirm 再核实。
            try:
                with held.press(desktop.wc.VK_LBUTTON):
                    watch.stop.wait(.045)  # 同普通点击的 45 毫秒，停止时立即进入托管松开。
                    # 松开可立即触发官方窗口隐藏，此后只能等待新游戏，不能再移动或按下。
                    watch.target = None
                # 松开之后不再操作启动器。若恰好有人按住修饰键，只等桌面重新空闲，
                # 不让这次输入成为后续交接的许可，也绝不借此补点“开始游戏”。
                released=input_stamp()
                if not released:
                    raise RuntimeError("无法确认启动交接时的桌面状态")
                watch.stamp=None if _busy() else released[0]
            finally:
                held.release_all()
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


def _main_panel(pid):
    """只在指定官方面板进程内找唯一可见国服主窗口。没有主窗时返回空，不选取弹窗。"""
    matches=[]
    def find(hwnd,unused):
        """按国服标题、窗口类和进程共同筛选。只登记候选，不向枚举到的窗口发消息。"""
        try:
            if (_GUI.IsWindowVisible(hwnd) and _window_pid(hwnd)==pid
                    and _GUI.GetClassName(hwnd)=="Qt693QWindowOwnDCIcon" and _GUI.GetWindowText(hwnd).strip()=="白银之城"):
                matches.append(hwnd)
        except desktop.pywintypes.error as error:
            if error.winerror!=1400 or _GUI.IsWindow(hwnd):
                raise
        return True
    _GUI.EnumWindows(find,None)
    if not matches:
        return None
    if len(matches)!=1:
        raise RuntimeError("发现多个启动器窗口，未选择")
    return matches[0]


def _still_waiting(watch,panels):
    """启动准备中再次查询原面板。已见官方引导或游戏时只等本体，即使随后消失也不再唤起。"""
    watch.check()
    games,current=_running(watch.stop,watch=watch)
    if games or watch.bridge_seen:
        watch.bridge_seen=True
        return False
    return current==panels


def _reuse(binding,panels,watch):
    """只激活唯一已核实的可见主窗。返回真表示本次已有原窗或已启动，不得再次拉起入口。"""
    if not panels:
        return False
    pid,=panels
    identity=_image(pid)
    if identity[0]!=binding.panel:
        raise RuntimeError(_CHANGED)
    hwnd=_main_panel(pid)
    if not hwnd:
        return False
    watch.check()
    waiting=_still_waiting(watch,panels)
    if watch.bridge_seen:
        return True
    if (not waiting or not _GUI.IsWindowEnabled(hwnd) or _ACTIVE_POPUP(hwnd)!=hwnd or _image(pid)!=identity
            or desktop.win32process.GetWindowThreadProcessId(hwnd)[1]!=pid):
        raise RuntimeError("启动器有其他窗口等待处理，保留现场")
    if watch.cold is not None and watch.cold.console is not None:
        # 本机由同一恢复循环等待窗口稳定，避免这里先同步请求一次，再从头重复计次。
        watch.panel_identity=(hwnd,identity)
        return True
    if _GUI.IsIconic(hwnd):
        _GUI.ShowWindow(hwnd,desktop.wc.SW_RESTORE)
    elif watch.cold is not None and _GUI.GetForegroundWindow()!=hwnd:
        # 断开再接回后面板可见却未激活。只在本机分身内对本轮唯一官方主窗请求正常显示。
        _GUI.ShowWindow(hwnd,desktop.wc.SW_SHOW)
    if _GUI.GetForegroundWindow()!=hwnd:
        watch.check()
        try:
            _GUI.SetForegroundWindow(hwnd)
        except desktop.pywintypes.error:
            # Windows 可能拒绝或延迟切换。统一按实际前台回读判断，不把调用返回当作获得焦点。
            pass
        if _GUI.GetForegroundWindow()!=hwnd:
            watch.check()
            if (_still_waiting(watch,panels) and _image(pid)==identity and _main_panel(pid)==hwnd
                    and _GUI.IsWindowEnabled(hwnd) and not _GUI.IsIconic(hwnd)):
                desktop.USER.BringWindowToTop(hwnd)
    return True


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
            return 0,"其他程序的隐藏窗口占焦"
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
    if (watch.cold is not binding or watch.target is not None or watch.bridge_seen or not panels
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
    panel=desktop.Game.inspect(hwnd)
    # 和启动器实际截屏前使用同一最小宽度、宽高比与覆盖点。面板启动绘制期间只等待，不点空白处。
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


def _request_panel(binding,panels,watch,foreground,log):
    """先向系统申请显示已核实的官方主窗，不发送按键、移动鼠标或操作其它程序。"""
    verified=_clear_panel(binding,panels,watch,foreground)
    if not verified:
        return
    hwnd=verified[0].hwnd
    # HWND_TOP 仅申请进入普通窗口前列，保留位置、大小和所有者层次。异步提交防止等待外部窗口卡住看护。
    # 请求后仍需回到主循环核实真实前台。这里不使用置顶样式，也不会移动用户的其他窗口。
    flags=desktop.wc.SWP_NOSIZE|desktop.wc.SWP_NOMOVE|desktop.wc.SWP_NOOWNERZORDER|desktop.wc.SWP_ASYNCWINDOWPOS
    try:
        _GUI.SetWindowPos(hwnd,desktop.wc.HWND_TOP,0,0,0,0,flags)
    except desktop.pywintypes.error:
        log("系统未接受启动器显示请求，等原窗口自行获得焦点。")
    else:
        log("已请求显示分身内原启动器。尚未点击开始游戏。")


def _settle_switch(watch,verified,lease,proof,issued,log):
    """只读核对系统切回的结果。原窗、执行段编号和提交刻度都匹配且重新空闲后才接受新输入基线。"""
    panel,identity=verified
    ticket,prior=proof
    # 任务栏切换可能产生输入时间变化。先等半秒，再校验同一窗口和新心跳。
    # 玩家在这期间操作也只撤回旧证据，专门的切换请求只提交一次。
    mark=None
    while True:
        watch.check(passive=True)
        current,pulse=lease.view_proof()
        if (session_guard.desk is not lease or current!=ticket or watch.target is not None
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
            # 系统没有产生输入变化时仍按原规则等切回，绝不放宽后续看护。
            watch.check()
            return
        if mark is None:
            log("分身输入时间有变化，正在核对原启动器。")
        mark=stamp[0]
        # 切回后每次只认原始进程与主窗。任何新游戏引导都交给上层被动等待，不能再点开始。
        games,panels=_running(watch.stop,watch=watch)
        if games or watch.bridge_seen:
            watch.bridge_seen=True
            return
        if (set(panels)!={panel.pid} or _image(panel.pid)!=identity or _main_panel(panel.pid)!=panel.hwnd
                or desktop.Game.inspect(panel.hwnd)!=panel or not _GUI.IsWindowEnabled(panel.hwnd)
                or _GUI.IsIconic(panel.hwnd)):
            raise RuntimeError("等待切回时原启动器已变化，未点击开始游戏")
        # 允许系统异步切回两秒。之后必须一直是同一启动器，无法确认时不接受变化的输入时间。
        if now-issued>=2000 and (_GUI.GetForegroundWindow()!=panel.hwnd or not _panel_clear(panel)):
            raise desktop.FocusLost("未能核对任务栏切回后的原窗口，未点击开始游戏")
        if not _busy() and stamp[1]>=_DESK_QUIET and pulse>prior and pulse>issued:
            watch.check(passive=True)
            if lease.view_proof()[0]!=ticket:
                raise desktop.Stopped("分身执行段已变化，未点击开始游戏")
            latest=input_stamp()
            if not latest or latest[0]!=mark or _busy():
                watch.stop.wait(.025)
                continue
            watch.stamp=mark
            watch.check()
            return
        watch.stop.wait(.15)  # 每次心跳间隔复核一次，不影响独立的 25 毫秒急停线程。


def _running_button(binding,panels,watch,foreground,log):
    """在分身桌面或无干扰的浮窗占焦时请求一次系统切换。返回待重新验焦的窗口，未申请则返回空。"""
    from devtools import launcher_switch
    verified=_clear_panel(binding,panels,watch,foreground)
    shell,reason=_focus_state(foreground)
    if not verified or not shell:
        log("未申请任务栏切回，"+(reason if not shell else "原启动器可见状态尚未确认")+"。")
        return None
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
        """仅在交接的最后一刻使用。核实原来的一对窗口、输入时间和看护，不在查询线程修改启动状态。"""
        panel,_=verified
        stamp=input_stamp()
        return (not watch.done.is_set() and not watch.bridge_seen and watch.target is None
                and stamp and stamp[0]==watch.stamp and not _busy()
                and unchanged() and _panel_clear(panel)
                and _GUI.IsWindowEnabled(panel.hwnd) and not _GUI.IsIconic(panel.hwnd)
                and desktop.win32process.GetWindowThreadProcessId(panel.hwnd)[1]==panel.pid)

    lease=session_guard.desk
    proof=lease.view_proof()
    receipt=launcher_switch.request(shell,watch.stop,watch.check,authorize,eligible)
    if receipt:
        log("已申请切回分身任务栏中唯一运行的官方启动器。等待实际前台，不会重复切换。")
        _settle_switch(watch,verified,lease,proof,receipt[0],log)
        return verified
    log("分身任务栏未确认唯一运行窗口，未点击开始游戏。")
    return None


def _console_taskbar(binding,panels,watch,panel,identity):
    """主端普通激活多次未获焦时，只申请一次系统任务栏中唯一的已运行启动器。绝不按屏幕坐标。"""
    from devtools import launcher_switch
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
                and _running(watch.stop,cold=True)==({},panels))

    def authorize():
        """唯一按钮已找到，回原看护线程核实文件和当前授权。没有焦点时绝不点击开始游戏。"""
        watch.check()
        _permit(binding,watch.stop)
        return _still_waiting(watch,panels) and eligible()

    return bool(launcher_switch.request(explorer,watch.stop,lambda:watch.check(passive=True),
                                       authorize,eligible,console=binding.console))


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
        if now>=watch.until-1:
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
            if _console_taskbar(binding,panels,watch,window,identity):
                self.log("已请任务栏切回唯一的官方启动器，正在核实前台。")
                self.due=time.monotonic()+5
                return
        latest=input_stamp()
        if (not latest or latest[0]!=mark[0] or _busy() or _image(pid)!=identity or _window_pid(hwnd)!=pid
                or _ACTIVE_POPUP(hwnd)!=hwnd or not _GUI.IsWindowEnabled(hwnd)
                or not client and (watch.bridge_seen or _main_panel(pid)!=hwnd)):
            return
        watch.check(passive=True)
        # 普通恢复按立即、1、2、3、4 秒重试，此后每五秒最多一次，全部包含在原两分钟内。
        self.attempts+=1
        self.due=time.monotonic()+min(self.attempts,5)
        if _GUI.IsIconic(hwnd):
            from devtools import desk_link
            desk_link._show_async(hwnd,desktop.wc.SW_RESTORE)
            return
        try:
            _GUI.SetForegroundWindow(hwnd)
        except desktop.pywintypes.error:
            pass  # 系统可能拒绝本次切换，必须用下一帧的真实前台决定。
        if _GUI.GetForegroundWindow()==hwnd and _panel_clear(window):
            return
        watch.check(passive=True)
        mark_after=input_stamp()
        if (not mark_after or mark_after[0]!=mark[0] or _busy() or _window_pid(hwnd)!=pid
                or _image(pid)!=identity or _ACTIVE_POPUP(hwnd)!=hwnd
                or _GUI.IsIconic(hwnd) or not _GUI.IsWindowEnabled(hwnd)):
            return
        # 只申请正常窗口前列，不移动其他程序、不设永久置顶、不模拟 Alt 或鼠标点击。
        flags=desktop.wc.SWP_NOSIZE|desktop.wc.SWP_NOMOVE|desktop.wc.SWP_NOOWNERZORDER|desktop.wc.SWP_ASYNCWINDOWPOS
        try:
            _GUI.SetWindowPos(hwnd,desktop.wc.HWND_TOP,0,0,0,0,flags)
        except desktop.pywintypes.error:
            watch.check(passive=True)


def _wait_game(binding, watch, log, history):
    """官方入口可自行开游戏。只在尚无游戏时识别按钮，启动一旦发生就永不返回点击路径。"""
    front=_Front(watch,history,log)
    seen = None
    client_window = None
    clicked = False
    window = identity = None
    rendering = None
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
    # 资源管理器在前、面板可见时，分别在官方快捷入口唤回前后各核对一次，不重复打开进程。
    shell_attempt=0
    # 观察到系统切换约需 62 秒。提交后单独等至多 72 秒，仍包含在原来的 120 秒总限内。
    switch_tried=False
    switch_target=switch_until=None
    # 复用托盘入口可能有很短的双进程交接。最多等八秒，两者并存期间无法取得点击许可。
    settle_until=time.monotonic()+8
    while time.monotonic() < watch.until:
        watch.stop.wait(.25)  # 两次独立读帧间隔至少四分之一秒。
        # 发出一次启动或观察到真实新进程后，等待期间不再向启动器发出任何操作。
        # 分身按钮的精确复查放在下方的可重读区，先查本体，防止玩家已启动时再按。
        watch.check(passive=True)
        try:
            games, panels = _running(watch.stop,watch=watch)
        except _PanelTransition:
            if clicked or seen or window is not None or time.monotonic()>=settle_until:
                raise
            continue
        if games:
            if seen is None:
                history.stage("launcher_client")
            watch.target = None
            pid = next(iter(games))
            image = _image(pid)
            if (image[0] != binding.client or image[1] <= binding.after
                    or seen is not None and seen != (pid, image)):
                raise RuntimeError(_CHANGED)
            seen = pid, image
            try:
                if watch.cold is not None:
                    # 先读取原窗口真实客户区。不能把已经显示的 16:10 窗口当作主窗还没创建。
                    from devtools import desk_game
                    game=desk_game._visible_game(watch.stop,pid,console=watch.cold.console,
                                                 allow_iconic=front.active)
                else:
                    game = desktop.locate(expected_pid=pid, stop=watch.stop)
            except desktop.Stopped:
                raise
            except RuntimeError as exc:
                # 分身明确区分尚未显示的窗口与多实例、权限或会话错误，后者不能拖到普通超时。
                if watch.cold is not None and not isinstance(exc,desk_game.WindowPending):
                    raise
                continue
            # 首次见到有效的前台客户区后固定句柄。等桌面空闲时原窗口可移动，
            # 但即使同一个进程另开了窗口，也不能沿用旧窗口的交接许可。
            if client_window is not None and client_window!=game.hwnd:
                raise RuntimeError("原游戏窗口已变化，未接管其他窗口")
            if (_GUI.GetForegroundWindow()!=game.hwnd or front.active and _GUI.IsIconic(game.hwnd)):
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
                log(f"游戏客户区 {game.size[0]}×{game.size[1]}，等待窗口稳定。")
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
            client = safety.client(game)
            if (game.size != desktop.SIZE or desktop.input_mismatch(game) or client.digest != binding.approved
                    or client.identity[2] != image[1] or client.identity[3:] != binding.metadata
                    or _running(watch.stop,watch=watch)[0] != games):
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
        if _image(pid)[0] != binding.panel:
            raise RuntimeError(_CHANGED)
        hwnd = _GUI.GetForegroundWindow()
        if _window_pid(hwnd)!=pid:
            ready_since=None
            if front.active:
                # 切去其他程序后撤回旧按钮与采样。曾经看见过窗口也要重新申请原窗口前台。
                if window is not None:
                    pending=(window.hwnd,identity)
                if pending is not None and (not _GUI.IsWindow(pending[0]) or _image(pid)!=pending[1]):
                    raise RuntimeError("原启动器窗口变化，未点击开始游戏")
                watch.target=None
                window=identity=rendering=display_since=None
                front.recover(binding,panels=panels,pinned=pending)
                continue
            if window is not None:
                if _GUI.IsWindow(window.hwnd) and _image(pid)==identity:
                    # 保留原句柄，不在玩家切窗期间另开程序。回来时必须重新读取两帧。
                    watch.target=None
                    rendering=None
                    continue
                raise desktop.FocusLost(desktop.STOP_MESSAGES["focus_lost"])
            if watch.cold is not None:
                if focus_since is None:
                    focus_since=time.monotonic()
                    log("正在核实分身内的原启动器，"+_focus_state(hwnd)[1]+"。")
                elapsed=time.monotonic()-focus_since
                if switch_target is not None:
                    # 可能已经执行的任务栏动作不能再发，甚至不能再唤起快捷入口。原窗口发生替换也不重新选取。
                    panel,original=switch_target
                    if panel.pid!=pid or _image(pid)!=original or not _GUI.IsWindow(panel.hwnd):
                        raise RuntimeError("等待切回时原启动器已变化，未点击开始游戏")
                    if time.monotonic()>=switch_until:
                        raise RuntimeError("系统未切回原启动器，未重复切换或点击开始游戏")
                    continue
                # 首次展开后给系统两秒布置窗口。第 2、5 秒只唤回原面板，不点按钮或向别的窗口发键。
                if focus_attempt<2 and elapsed>=(2,5)[focus_attempt]:
                    focus_attempt+=1
                    watch.check()
                    _permit(binding,watch.stop)
                    if _still_waiting(watch,panels):
                        _reuse(binding,panels,watch)
                elif shell_attempt<2 and elapsed>=(6.5,14)[shell_attempt] and _shell_front(hwnd):
                    # 本机实见普通唤回后资源管理器仍居前。只在未点击阶段申请，禁止改系统前台策略或模拟按键。
                    shell_attempt+=1
                    _request_panel(binding,panels,watch,hwnd,log)
                elif focus_attempt==2 and elapsed>=8:
                    # 已有可见面板但正常激活仍未成功时，调用一次官方快捷入口，让官方启动器自行切回。
                    # 进程或窗口发生变化时失效。任一游戏进程出现都会封住这条唤起路径。
                    focus_attempt+=1
                    watch.check()
                    _permit(binding,watch.stop)
                    if (_still_waiting(watch,panels) and _reuse(binding,panels,watch) and not watch.bridge_seen
                            and _image(pid)[0]==binding.panel and _still_waiting(watch,panels)):
                        watch.check()
                        if _GUI.GetForegroundWindow()==hwnd:
                            subprocess.Popen([str(binding.boot), "--from-shortcut"], cwd=str(binding.boot.parent), shell=False)
                            settle_until=time.monotonic()+8
                            log("已请官方入口唤回原面板，尚未点击开始游戏。")
                elif not switch_tried and elapsed>=16 and _shell_front(hwnd):
                    # 已先尝试原生显示和官方唤回。最后只用系统已运行列表中的确定项目，不搜索通用桌面。
                    switch_tried=True
                    switch_target=_running_button(binding,panels,watch,hwnd,log)
                    if switch_target is not None:
                        switch_until=min(watch.until,time.monotonic()+72)
                elif elapsed>=22:
                    raise RuntimeError("分身内"+_focus_state(hwnd)[1]+"，未点击开始游戏。请查看原启动器。")
            continue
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
                if front.active and (_GUI.IsIconic(hwnd) or w>=960 and h>0 and 1.70<=w/h<=1.82
                                     and not _panel_clear(current)):
                    ready_since=display_since=None
                    front.recover(binding,panels=panels,pinned=pending)
                    continue
                if (not _GUI.IsWindowEnabled(hwnd) or _GUI.IsIconic(hwnd) or desktop.input_mismatch(current)):
                    raise RuntimeError("启动器状态或权限待确认，未点击开始游戏")
                if w<960 or h<=0 or not 1.70<=w/h<=1.82 or not _panel_clear(current):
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
        if watch.target is None:
            watch.check()
            watch.focus_changed.clear()
            watch.target=window.hwnd
        try:
            first = _button(_frame(watch, window, identity))
            if not first:
                # 只读等待同一官方窗口完成绘制。遇到登录、更新或验证由 _button 直接交还。
                rendering=rendering or time.monotonic()
                if time.monotonic()-rendering>=20:
                    raise RuntimeError("启动器未显示可核实的开始游戏按钮，请本人查看")
                continue
            watch.stop.wait(.25)
            started, _ = _running(watch.stop,watch=watch)
            if started:
                # 两次识别间官方程序可能已自行拉起游戏。哪怕随后退出，也不得重新尝试点击。
                new_pid = next(iter(started))
                seen = new_pid, _image(new_pid)
                watch.target = None
                continue
            if watch.bridge_seen:
                watch.target=None
                continue
            second = _frame(watch, window, identity)
            latest = _button(second)
            if not latest or not first.near(latest):
                # 未发出点击，短暂变形只使本对证据失效。下一轮仍核对相同进程和前台。
                rendering=rendering or time.monotonic()
                if time.monotonic()-rendering>=20:
                    raise RuntimeError("启动器按钮位置始终不稳定，未点击")
                continue
            try:
                _click(watch, window, identity, binding, latest, second)
            except _ButtonChanged:
                # 托管器在实际发送前撤掉许可。实际键鼠已发、释放失败和陌生窗口不会进入此分支。
                watch.check(passive=True)
                if not watch.bridge_seen:
                    rendering=rendering or time.monotonic()
                    if time.monotonic()-rendering>=20:
                        raise RuntimeError("启动器悬停后按钮持续变化，未点击")
                continue
        except _DeskInput:
            # 该异常只能发生在发出点击前。重新读同一 HWND 的新布局，不能沿用被拖动前的坐标。
            watch.target=None
            watch.check(passive=True)
            if (not _GUI.IsWindow(window.hwnd) or _image(pid)!=identity or
                    desktop.win32process.GetWindowThreadProcessId(window.hwnd)[1]!=pid):
                raise RuntimeError(_CHANGED)
            if watch.cold is not None:
                pending=(window.hwnd,identity)
                window=ready_since=None
            else:
                window=desktop.Game.inspect(window.hwnd)
            rendering=None
            continue
        clicked = True
        history.stage("launcher_client")
        log("已点击一次开始游戏，等待新的前台游戏窗口")
    raise RuntimeError("启动游戏超时，请本人检查官方启动器")


def launch(binding, stop, log, *, notify=None, pending=None):
    """只返回已核实的新前台游戏。pending 表示原引导已有启动请求，始终禁止唤起面板或点击按钮。"""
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
        watch=_Watch(stop,cold)
        if pending is not None:
            watch.bridge_seen=True
            watch.bridge_id=(pending.pid,pending.image[1])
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
                # 正常退出游戏后官方主窗常会自行出现。复用时不重复启动根入口。
                if watch.bridge_seen:
                    log("官方引导程序已在启动，只等待核实游戏本体。")
                elif _reuse(binding,panels,watch):
                    log("已发现游戏启动，等待核实游戏本体。" if watch.bridge_seen else
                        "已复用当前官方启动器，等待开始游戏按钮")
                else:
                    watch.check()
                    # 复用检查期间可能已自动启动。最后一刻重查，已有游戏、引导或新面板时不再启动根入口。
                    started,latest=_running(stop,watch=watch)
                    if started or watch.bridge_seen or latest!=panels:
                        watch.bridge_seen=bool(started or watch.bridge_seen)
                        log("官方启动状态已变化，等待核实原程序。")
                    else:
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
        _check(stop)
        # 客户端初现时可先画出厂商标志，再展示资源进度。只把本次核验的真实窗口交给首次启动检查。
        stop._maid49_opened=game
        stop._maid49_boot=binding.boot
        return game
