"""长时日常专用。只从本次核实的官方入口正常开一次游戏，不保存启动器路径或登录资料。"""
from contextlib import contextmanager
import ctypes as ct
from ctypes import wintypes as wt
from dataclasses import dataclass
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
from devtools import input_release, run_history, safety, session_guard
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


@dataclass(frozen=True, slots=True, repr=False)
class Binding:
    """仅由 prepare 生成。两个入口的路径、身份与摘要以及本人已确认的客户端只留在内存中。"""
    boot: Path
    panel: Path
    files: tuple
    client: Path
    approved: str
    original: tuple


def _check(stop):
    """检查本轮停止事件、F9 和便携入口，已撤销时抛出急停异常。"""
    if desktop.USER.GetAsyncKeyState(desktop.wc.VK_F9) & 0x8001:
        session_guard.mark_f9(stop)
        raise desktop.Stopped(desktop.STOP_MESSAGES["f9"])
    if stop.is_set() or not session_guard.launcher_alive():
        stop.set()
        raise desktop.Stopped("已取消本轮游戏启动")


class _Entry(ct.Structure):
    """Windows PROCESSENTRY32W。只取进程名、进程号和父进程号，堆地址随指针宽度对齐。"""
    _fields_ = [("size", wt.DWORD), ("usage", wt.DWORD), ("pid", wt.DWORD),
                ("heap", ct.c_size_t), ("module", wt.DWORD), ("threads", wt.DWORD),
                ("parent", wt.DWORD), ("priority", wt.LONG), ("flags", wt.DWORD),
                ("exe", wt.WCHAR * 260)]


class _PanelTransition(RuntimeError):
    """官方入口唤起已运行的启动器时，可能瞬间出现两个同名进程。期间禁止选择或输入。"""


def _running(stop):
    """一次快照返回客户端和官方窗口进程各自的父进程表。枚举不完整时绝不按空表处理。"""
    _check(stop)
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
            _check(stop)
            name = row.exe.casefold()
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
    if (prefs.approved != binding.approved or _meta(binding.client.stat()) != binding.original[3:]
            or not session_guard.unlocked()):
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

    def __init__(self, stop):
        """绑定本轮停止事件。最多等两分钟，包含身份检查、启动器绘制和游戏加载。"""
        self.stop = stop
        self.done = threading.Event()
        self.ready = threading.Event()
        self.target = None
        self.stamp = _idle(starting=True)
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
        """识别按钮期间切出再切回同样停止，避免沿用切换前的画面。"""
        if self.target is not None and hwnd != self.target:
            self.fail("focus_lost")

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

    def check(self,*,passive=False):
        """默认检查全部输入条件。只读等待已启动的客户端时仍核对 F9、心跳、锁屏和原入口。"""
        if self.stop.is_set():
            raise desktop.Stopped(desktop.STOP_MESSAGES[self.reason])
        _check(self.stop)
        if time.monotonic() >= self.until:
            raise RuntimeError("启动游戏超时，请本人查看官方启动器")
        if not self.thread.is_alive() or time.monotonic() - self.pulse > session_guard.MAX_GAP_MS / 1000:
            raise desktop.Stopped(desktop.STOP_MESSAGES["watchdog"])
        if (not passive or self.target is not None) and _idle() != self.stamp:
            self.fail("interference")
            raise desktop.Stopped(desktop.STOP_MESSAGES["interference"])
        _check(self.stop)

    def ready_client(self,game):
        """接收本轮新游戏快照。仅在前台与输入都稳定时返回真，其余时间不点击，沿用启动总时限。"""
        self.check(passive=True)
        info=input_stamp()
        if not info or self.target is not None:
            raise RuntimeError("无法确认启动交接时的桌面状态")
        # 不刷新点击前的授权时间戳，也不触碰其他窗口。有人操作只占用原本的启动等待时间。
        if _busy() or info[0]!=self.stamp and info[1]<15 or _GUI.IsIconic(game.hwnd):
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


def _window(watch, window, identity, point=None):
    """复核前台国服 Qt 窗口、创建时刻、权限、角点和按钮归属。不激活或还原任何窗口。"""
    watch.check()
    hwnd = window.hwnd
    w, h = window.size
    # 已知国服原生启动器布局允许窄边框，最小宽 960，归一化后使用同一套按钮范围。
    if (not _GUI.IsWindowVisible(hwnd) or _GUI.IsIconic(hwnd) or not _GUI.IsWindowEnabled(hwnd)
            or _GUI.GetForegroundWindow() != hwnd or _GUI.GetWindowText(hwnd).strip() != "白银之城"
            or _GUI.GetClassName(hwnd) != "Qt693QWindowOwnDCIcon"
            or desktop.Game.inspect(hwnd) != window or _image(window.pid) != identity
            or desktop.input_mismatch(window) or w < 960 or h <= 0 or not 1.70 <= w / h <= 1.82):
        raise RuntimeError("官方启动器前台、布局或权限已变化")
    # 以 1080p 画面四周内缩 12 像素，避开透明边缘，同时检查中心和实际落点。
    points = [window.point(x, y) for x in (12, 960, 1908) for y in (12, 540, 1068)]
    if point is not None:
        points.append(point)
    if any(_GUI.WindowFromPoint(pos) != hwnd for pos in points):
        raise desktop.Obscured("启动器被遮挡，停止启动")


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
        games, panels = _running(watch.stop)
        if games or set(panels) != {window.pid}:
            raise RuntimeError("启动状态已变化，未点击开始游戏")
        fresh = _frame(watch, window, identity)
        if not vision.same_feature(frame, fresh, box):
            raise RuntimeError("开始游戏按钮已变化，未操作")
        _window(watch, window, identity, point)
        if code is not None and (code != desktop.wc.VK_LBUTTON or desktop.win32api.GetCursorPos() != point):
            raise desktop.Stopped(desktop.STOP_MESSAGES["interference"])
        if _GUI.GetForegroundWindow() != window.hwnd or _GUI.WindowFromPoint(point) != window.hwnd:
            raise desktop.Obscured("按钮已被遮挡，停止启动")
        watch.check()

    def failed(error=None):
        """托管或松键失败时锁存停机，不重放任何按下事件。"""
        watch.fail("release")

    try:
        relay = input_release.Relay()
        try:
            held = input_release.Ownership(relay, confirm, failed)
            _permit(binding, watch.stop)
            confirm()
            desktop.win32api.SetCursorPos(point)
            # 仅在本次定位与松开后重取输入刻度。等待期间新的操作仍会取消授权。
            watch.stamp = _idle()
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


def _reuse(binding,panels,watch):
    """仅激活唯一签名已核实的可见主窗。没有可见窗口时返回 False，留给官方入口正常唤起。"""
    if not panels:
        return False
    pid,=panels
    identity=_image(pid)
    if identity[0]!=binding.panel:
        raise RuntimeError(_CHANGED)
    matches=[]
    def find(hwnd,unused):
        """按国服标题、窗口类和进程共同筛选。只登记候选，不向枚举到的窗口发消息。"""
        if (_GUI.IsWindowVisible(hwnd) and desktop.win32process.GetWindowThreadProcessId(hwnd)[1]==pid
                and _GUI.GetClassName(hwnd)=="Qt693QWindowOwnDCIcon" and _GUI.GetWindowText(hwnd).strip()=="白银之城"):
            matches.append(hwnd)
        return True
    _GUI.EnumWindows(find,None)
    if not matches:
        return False
    if len(matches)!=1:
        raise RuntimeError("发现多个启动器窗口，未选择")
    hwnd,=matches
    watch.check()
    if (not _GUI.IsWindowEnabled(hwnd) or _image(pid)!=identity or _running(watch.stop)!=({},panels)
            or desktop.win32process.GetWindowThreadProcessId(hwnd)[1]!=pid):
        raise RuntimeError("启动器有其他窗口等待处理，保留现场")
    if _GUI.IsIconic(hwnd):
        _GUI.ShowWindow(hwnd,desktop.wc.SW_RESTORE)
    if _GUI.GetForegroundWindow()!=hwnd:
        watch.check()
        try:
            _GUI.SetForegroundWindow(hwnd)
        except desktop.pywintypes.error:
            # 系统暂拒切窗时只请求原窗口到前台。输入前 _window 仍会复核遮挡和身份。
            watch.check()
            if _image(pid)==identity and desktop.win32process.GetWindowThreadProcessId(hwnd)[1]==pid:
                desktop.USER.BringWindowToTop(hwnd)
    return True


def _wait_game(binding, watch, log, history):
    """官方入口可自行开游戏。只在尚无游戏时识别按钮，启动一旦发生就永不返回点击路径。"""
    seen = None
    client_window = None
    clicked = False
    window = identity = None
    rendering = None
    quiet_notice=False
    # 复用托盘入口可能有很短的双进程交接。最多等八秒，两者并存期间无法取得点击许可。
    settle_until=time.monotonic()+8
    while time.monotonic() < watch.until:
        watch.stop.wait(.25)  # 两次独立读帧间隔至少四分之一秒。
        # 发出一次启动或观察到真实新进程后，等待期间不再向启动器发出任何操作。
        watch.check(passive=clicked or seen is not None)
        try:
            games, panels = _running(watch.stop)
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
            if (image[0] != binding.client or image[1] <= binding.original[2]
                    or seen is not None and seen != (pid, image)):
                raise RuntimeError(_CHANGED)
            seen = pid, image
            try:
                game = desktop.locate(expected_pid=pid, stop=watch.stop)
            except desktop.Stopped:
                raise
            except RuntimeError:
                continue  # 初始加载期间游戏主窗口可尚未创建，此后不再识别或触碰启动器。
            # 首次见到有效的前台客户区后固定句柄。等桌面空闲时原窗口可移动，
            # 但即使同一个进程另开了窗口，也不能沿用旧窗口的交接许可。
            if client_window is not None and client_window!=game.hwnd:
                raise RuntimeError("原游戏窗口已变化，未接管其他窗口")
            if _GUI.GetForegroundWindow() != game.hwnd:
                continue
            client_window=game.hwnd
            if not watch.ready_client(game):
                if not quiet_notice:
                    history.stage("launcher_idle")
                    log("已发现新游戏，等桌面空闲后核对原窗口。按 F9 可取消。")
                    quiet_notice=True
                continue
            _permit(binding, watch.stop)
            client = safety.client(game)
            if (game.size != desktop.SIZE or desktop.input_mismatch(game) or client.digest != binding.approved
                    or client.identity[2] != image[1] or client.identity[3:] != binding.original[3:]
                    or _running(watch.stop)[0] != games):
                raise RuntimeError(_CHANGED)
            if not watch.ready_client(game):
                continue
            history.stage("launcher_client")
            # 交接时还要核实创建时刻和文件身份，避免仅凭可能复用的窗口句柄接受另一实例。
            watch.stop._maid49_opened_identity=client.identity
            return game
        if seen is not None:
            raise RuntimeError("游戏启动后已退出，本轮不再启动")
        if clicked:
            continue
        if not panels:
            if window is not None:
                raise RuntimeError("启动器窗口已退出")
            continue
        pid = next(iter(panels))
        if _image(pid)[0] != binding.panel:
            raise RuntimeError(_CHANGED)
        hwnd = _GUI.GetForegroundWindow()
        if not hwnd or desktop.win32process.GetWindowThreadProcessId(hwnd)[1] != pid:
            if window is not None:
                raise desktop.FocusLost(desktop.STOP_MESSAGES["focus_lost"])
            continue
        if window is None:
            window, identity = desktop.Game.inspect(hwnd), _image(pid)
            watch.target = hwnd
        first = _button(_frame(watch, window, identity))
        if not first:
            # 只读等待同一官方窗口完成绘制。遇到登录、更新或验证由 _button 直接交还。
            rendering=rendering or time.monotonic()
            if time.monotonic()-rendering>=20:
                raise RuntimeError("启动器未显示可核实的开始游戏按钮，请本人查看")
            continue
        watch.stop.wait(.25)
        started, _ = _running(watch.stop)
        if started:
            # 两次识别间官方程序可能已自行拉起游戏。哪怕随后退出，也不得重新尝试点击。
            new_pid = next(iter(started))
            seen = new_pid, _image(new_pid)
            watch.target = None
            continue
        second = _frame(watch, window, identity)
        latest = _button(second)
        if not latest or not first.near(latest):
            # 未发出点击，短暂变形只使本对证据失效。下一轮仍核对相同进程和前台。
            rendering=rendering or time.monotonic()
            if time.monotonic()-rendering>=20:
                raise RuntimeError("启动器按钮位置始终不稳定，未点击")
            continue
        _click(watch, window, identity, binding, latest, second)
        clicked = True
        history.stage("launcher_client")
        log("已点击一次开始游戏，等待新的前台游戏窗口")
    raise RuntimeError("启动游戏超时，请本人检查官方启动器")


def launch(binding, stop, log, *, notify=None):
    """新一轮前在外层交还互斥锁和 F9 后调用一次。仅返回已核实的新前台游戏，不进入游戏或核号。"""
    _check(stop)
    # 只保存启动阶段和耗时。启动器路径、窗口标题与账号信息不写入反馈。
    with desktop.exclusive(),run_history.managed("standby_open",True,False,notify,log,stop) as (_,history):
        history.stage("launcher_verify")
        watch = _Watch(stop)
        watch.thread.start()
        try:
            if not watch.ready.wait(2):  # 看护启动最多等两秒，未就绪绝不发起程序。
                raise desktop.Stopped(desktop.STOP_MESSAGES["hotkey"])
            watch.check()
            if not desktop.DPI_READY or not desktop.physical_pixels():
                raise RuntimeError("未核实系统缩放，停止启动")
            _permit(binding, stop)
            with _pair(binding.boot, binding.panel, stop) as files:
                games, panels = _running(stop)
                if (files != binding.files or games
                        or panels and _image(next(iter(panels)))[0] != binding.panel):
                    raise RuntimeError("游戏仍在运行或官方入口已变化，未重复启动")
                watch.check()
                # 正常退出游戏后官方主窗常会自行出现。复用时不重复启动根入口。
                if _reuse(binding,panels,watch):
                    log("已复用当前官方启动器，等待开始游戏按钮")
                else:
                    watch.check()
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
                raise desktop.Stopped("启动看护未正常退出，已取消后续任务")
        _check(stop)
        # 客户端初现时可先画出厂商标志，再展示资源进度。只把本次核验的真实窗口交给首次启动检查。
        stop._maid49_opened=game
        return game
