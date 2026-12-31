"""阿芙独立子桌面协议 v5。只用本机接口，不发送游戏输入。

一次核实原查看器与本次登录。接单、执行段和热键在分身管理，主页仅下单、看进度和主动停止。
消息静默、主页关闭和进度管道失联都不改变已接任务。真实撤销、锁屏与本地 F9 仍立即生效。
"""
from __future__ import annotations

import ctypes as c
from ctypes import wintypes as w
import os
from pathlib import Path
import struct
import threading
import time
from collections import deque
from contextlib import contextmanager

if os.name != "nt" or c.sizeof(c.c_void_p) != 8:
    raise OSError("需要 Windows 和 64 位 Python")

# 仅用系统目录下的 API。逐项声明句柄类型，避免 x64 句柄被默认 int 截断。
_kernel = c.WinDLL("kernel32.dll", use_last_error=True)
_user = c.WinDLL("user32.dll", use_last_error=True)
_adv = c.WinDLL("advapi32.dll", use_last_error=True)
_wts = c.WinDLL("wtsapi32.dll", use_last_error=True)
_PTR = c.c_void_p
_DWORDP = c.POINTER(w.DWORD)
_INVALID = _PTR(-1).value


def _api(lib, name, result, *args):
    """按 Windows SDK 声明函数名、返回类型和参数类型，返回已定型的调用入口。"""
    f = getattr(lib, name)
    f.restype, f.argtypes = result, args
    return f


_process = _api(_kernel, "GetCurrentProcess", w.HANDLE)
_open = _api(_kernel, "OpenProcess", w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
_close = _api(_kernel, "CloseHandle", w.BOOL, w.HANDLE)
_event_create = _api(_kernel, "CreateEventW", w.HANDLE, _PTR, w.BOOL, w.BOOL, w.LPCWSTR)
_event_wait = _api(_kernel, "WaitForSingleObject", w.DWORD, w.HANDLE, w.DWORD)
_image = _api(_kernel, "QueryFullProcessImageNameW", w.BOOL, w.HANDLE, w.DWORD, w.LPWSTR, _DWORDP)
_pid_session = _api(_kernel, "ProcessIdToSessionId", w.BOOL, w.DWORD, _DWORDP)
_console = _api(_kernel, "WTSGetActiveConsoleSessionId", w.DWORD)
_ticks = _api(_kernel, "GetTickCount64", c.c_ulonglong)
_foreground = _api(_user, "GetForegroundWindow", w.HWND)
_token = _api(_adv, "OpenProcessToken", w.BOOL, w.HANDLE, w.DWORD, c.POINTER(w.HANDLE))
_token_info = _api(_adv, "GetTokenInformation", w.BOOL, w.HANDLE, c.c_int, _PTR, w.DWORD, _DWORDP)
_sid_text = _api(_adv, "ConvertSidToStringSidW", w.BOOL, _PTR, c.POINTER(w.LPWSTR))
_free = _api(_kernel, "LocalFree", _PTR, _PTR)
_connect = _api(_kernel, "CreateFileW", w.HANDLE, w.LPCWSTR, w.DWORD, w.DWORD, _PTR,
                w.DWORD, w.DWORD, w.HANDLE)
_host_pid = _api(_kernel, "GetNamedPipeServerProcessId", w.BOOL, w.HANDLE, _DWORDP)
_host_session = _api(_kernel, "GetNamedPipeServerSessionId", w.BOOL, w.HANDLE, _DWORDP)
_peek = _api(_kernel, "PeekNamedPipe", w.BOOL, w.HANDLE, _PTR, w.DWORD, _DWORDP, _DWORDP, _DWORDP)
_read = _api(_kernel, "ReadFile", w.BOOL, w.HANDLE, _PTR, w.DWORD, _DWORDP, _PTR)
_write = _api(_kernel, "WriteFile", w.BOOL, w.HANDLE, _PTR, w.DWORD, _DWORDP, _PTR)
_pipe_mode = _api(_kernel, "SetNamedPipeHandleState", w.BOOL, w.HANDLE, _DWORDP, _DWORDP, _DWORDP)
_register = _api(_user, "RegisterHotKey", w.BOOL, w.HWND, c.c_int, w.UINT, w.UINT)
_unregister = _api(_user, "UnregisterHotKey", w.BOOL, w.HWND, c.c_int)
_message = _api(_user, "PeekMessageW", w.BOOL, _PTR, w.HWND, w.UINT, w.UINT, w.UINT)
_key = _api(_user, "GetAsyncKeyState", c.c_short, c.c_int)
_input = _api(_user, "OpenInputDesktop", w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
_desktop = _api(_user, "GetThreadDesktop", w.HANDLE, w.DWORD)
_thread_id = _api(_kernel, "GetCurrentThreadId", w.DWORD)
_object = _api(_user, "GetUserObjectInformationW", w.BOOL, w.HANDLE, c.c_int, _PTR, w.DWORD, _DWORDP)
_close_desktop = _api(_user, "CloseDesktop", w.BOOL, w.HANDLE)
_info = _api(_wts, "WTSQuerySessionInformationW", w.BOOL, w.HANDLE, w.DWORD, c.c_int,
             c.POINTER(_PTR), _DWORDP)
_free_info = _api(_wts, "WTSFreeMemory", None, _PTR)

# 与 Channel.cs 一致。只有首次握手带启动方式。此后仅有主页变化、显示、切回和停止等事件。
_PACKET=struct.Struct("<BBQI")
_BUTTON_MS=750  # 只作废过期的本人显示和切回点击，不限制任务和游戏按键。
_DESKTOP_WAIT_MS=40000
_DRAIN=4096//_PACKET.size  # 单轮最多读完整的管道缓冲，保留短按热键处理机会。
_F9, _HOTKEY_ID, _WM_HOTKEY = 0x78, 0x4321, 0x0312
# 与 Channel.cs 共用的等待编号。高位区别于执行段标记，低五位区分相邻的手动切回请求。
_FOCUS_FIRST, _FOCUS_LAST, _FOCUS_END = 0x60, 0x7F, 0x5A
_OFFER_INTERVAL = 1500  # 毫秒。与原窗口激活冷却一致，系统暂拒时只重新显示按钮，绝不自动重放。


class Stopped(RuntimeError):
    """本轮许可不可用，调用方必须收尾，禁止捕获后继续动作。"""


class OtherDesktop(Stopped):
    """已查明进程属于另一桌面。只供主界面区分空闲状态，执行器仍按 Stopped 拒绝接管。"""


def _require(ok):
    """系统调用返回失败时立即保留 Windows 错误码，避免把错误当成空闲。"""
    if not ok:
        raise c.WinError(c.get_last_error())


def _sid(process):
    """从进程令牌读取 SID 用于本机比较；不读取或持久保存账户信息。"""
    token, length = w.HANDLE(), w.DWORD()
    _require(_token(process, 0x0008, c.byref(token)))  # TOKEN_QUERY
    try:
        _token_info(token, 1, None, 0, c.byref(length))  # TokenUser，先查长度。
        if not 0 < length.value < 65536:
            raise Stopped("用户令牌长度异常")
        raw = c.create_string_buffer(length.value)
        _require(_token_info(token, 1, raw, len(raw), c.byref(length)))
        text = w.LPWSTR()
        _require(_sid_text(_PTR.from_buffer(raw), c.byref(text)))
        try:
            return text.value
        finally:
            _free(c.cast(text, _PTR))
    finally:
        _close(token)


def _session(pid):
    """按进程号读取本机实际会话编号。"""
    value = w.DWORD()
    _require(_pid_session(pid, c.byref(value)))
    return value.value


def is_console():
    """只认可本机活动控制台为主端，不能把普通远程会话当成主端。"""
    here=_session(os.getpid())
    return here not in (0,0xffffffff) and here==_console()


def require_here(pid):
    """逐个核对游戏、引导器和窗口的真实进程会话。进程消失或查不到归属也不能放行。"""
    if _session(pid)!=_session(os.getpid()):
        raise OtherDesktop("白银之城或官方启动器在另一个桌面，请先在原桌面正常退出，包括托盘图标")


def _desktop_name(handle):
    """读取指定桌面的 UOI_NAME=2，名称只用于和当前输入桌面比较。"""
    name, used = c.create_unicode_buffer(256), w.DWORD()
    _require(_object(handle, 2, name, c.sizeof(name), c.byref(used)))
    return name.value


def _unlocked(session,*,stamp=False):
    """核对当前会话活动且已解锁。冷启动另取同次登录时间，只作内存比较。"""
    p, length = _PTR(), w.DWORD()
    _require(_info(None, session, 25, c.byref(p), c.byref(length)))  # WTSSessionInfoEx
    try:
        # WTSINFOEXW 在 x64 的 Level 后对齐至 8 字节，然后是会话、状态与锁定标志。
        if not p.value or length.value < 20:
            return False
        if struct.unpack("<I4xIII", c.string_at(p, 20)) != (1, session, 0, 1):
            return False
        if stamp:
            # 与 native/Windows.cs BoundChild.LoginStamp 的 x64 结构一致。跳过中间的账号字段。
            if length.value<176:
                return False
            login=c.c_int64.from_address(p.value+168).value
            return login if login>0 else False
        return True
    finally:
        _free_info(p)


def _input_ready(owner=None):
    """核对输入桌面。若在看护线程等候，还须确认原入口线程也在同一桌面。"""
    handle = _input(0, False, 1)  # DESKTOP_READOBJECTS
    if not handle:
        return False
    try:
        name = _desktop_name(handle)
        return (bool(name) and name == _desktop_name(_desktop(_thread_id()))
                and (owner is None or name == _desktop_name(_desktop(owner))))
    finally:
        _close_desktop(handle)


def _interactive(session):
    """运行中的锁屏、桌面切换或状态未知仍立即撤销，不借用启动等待。"""
    return _unlocked(session) and _input_ready()


def _verify_host(pipe, parent, viewer, user):
    """按内核返回的会话、进程、用户和完整控制器路径校验本机服务端。"""
    session, pid = w.DWORD(), w.DWORD()
    _require(_host_session(pipe, c.byref(session)))
    _require(_host_pid(pipe, c.byref(pid)))
    if session.value != parent or _session(pid.value) != parent:
        raise Stopped("管道服务端不在本机主桌面")
    proc = _open(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    _require(proc)
    try:
        image, n = c.create_unicode_buffer(32768), w.DWORD(32768)
        _require(_image(proc, 0, image, c.byref(n)))
        if _sid(proc) != user or Path(image.value).resolve(strict=True) != viewer:
            raise Stopped("主桌面控制器路径或用户不匹配")
        return pid.value
    finally:
        _close(proc)


def _send(pipe, mark):
    """只发送协议规定的单字节握手或释放确认。"""
    n = w.DWORD()
    _require(_write(pipe, c.byref(c.c_ubyte(mark)), 1, c.byref(n), None))
    if n.value != 1:
        raise Stopped("管道写入不完整")


def read_due(number,*,deadline=None):
    """初读失败后从第 1 轮计时。deadline 和返回值均为系统毫秒，超次或赶不上原期限返回空。"""
    # 与控制器共用重读间隔。首轮 0 秒有效，只算到期时刻，界面和看护照常轮询。
    from modules.recovery import retrying
    seconds=retrying.retry_delay(number)
    if seconds is None:
        return None
    due=_ticks()+seconds*1000
    return due if deadline is None or due<deadline else None


def startup_error(error):
    """没有可用界面或正在收尾时，由公共层记录本端首错，不转发显示行。"""
    from modules.recovery import clicks,failure_scene
    # attach 和主入口可能收到同一个异常。只认已写成的正文，不用异常文本、时间或图片可用性猜测。
    note=failure_scene.recorded(error)
    if note is None or note.code!="channel":
        clicks.channel_failed(error,lambda text: None)


def connect_existing(name,*,until=None):
    """只在尚未写入请求且本机管道正忙时重开同名管道。等待不占游戏输入，收到 F9 立刻撤销。"""
    end=_ticks()+2200 if until is None else until
    failures=0
    while _ticks()<end:
        if _key(_F9)&0x8000:
            raise Stopped("分身 F9")
        pipe=_connect(name,0xc0000000,0,None,3,0x110000,None)
        if pipe!=_INVALID or c.get_last_error()!=231:  # ERROR_PIPE_BUSY 之外的结果原样交回。
            return pipe
        if not failures:
            startup_error(c.WinError(231))
        failures+=1
        when=read_due(failures,deadline=end)
        if when is None:
            break
        while _ticks()<when:
            if _key(_F9)&0x8000:
                raise Stopped("分身 F9")
            time.sleep(.025)
    raise Stopped("分身连接仍在使用，未重复申请接入")


def valid_delivery(value):
    """与本包启动器一致，仅接受本轮 Guid 的小写 N 格式。编号只分流，不代替握手或本机鉴权。"""
    return type(value) is str and len(value)==32 and value!="0"*32 and all(c in "0123456789abcdef" for c in value)


class DesktopLease:
    """只适用于子会话的单次许可。调用方依然负责自己的游戏身份、前台和松键检查。"""

    def __init__(self, viewer, *, own_f9=True,request_entry=None,delivery=None):
        """viewer 为主端程序绝对路径。只有主动打开同包入口且没有现成通道时才调用一次 request_entry。"""
        viewer = Path(viewer)
        self.session = _session(os.getpid())
        self.parent = _console()
        if not viewer.is_absolute() or str(viewer).startswith("\\\\") or not viewer.is_file():
            raise Stopped("需要控制器的本机绝对路径")
        if self.parent in (0, 0xffffffff, self.session) or self.session in (0,0xffffffff):
            raise Stopped("请在已连接的独立子桌面运行")
        self._cold_login=None
        self._login=_unlocked(self.session,stamp=True)
        self._parent_login=_unlocked(self.parent,stamp=True)
        if not self._login or not self._parent_login:
            raise Stopped("本次子会话尚未解锁或登录归属未核实")
        if delivery is not None:
            if not valid_delivery(delivery) or request_entry is not None:
                raise Stopped("本次分身投递来源不符")
            if not _input_ready():
                # 欢迎页期间系统已启动外壳，但输入桌面尚未交回。此时只能核对本轮原管道。
                self._cold_login=self._login
                self._cold_thread=_thread_id()
        elif not _input_ready():
            raise Stopped("请在已连接的独立子桌面运行")
        user = _sid(_process())
        name = rf"\\.\pipe\Maid49.Desk.v5.{user}.{self.session}"
        if delivery is not None:
            name+="."+delivery
        # GENERIC_READ|WRITE、OPEN_EXISTING、SECURITY_SQOS_PRESENT|SECURITY_IDENTIFICATION。
        # 仅凭编号不可接入，仍逐项核对原桌面、程序和登录代次。
        self._pipe = connect_existing(name)
        if delivery is None and self._pipe==_INVALID and c.get_last_error()==2 and request_entry is not None:
            # 仅在原通道尚未建立时申请一次。回执只代表查看器收到了申请，不能替代任何身份和操作许可。
            request_entry(self.parent,user)
            until=_ticks()+2200
            while _ticks()<until:
                self._pipe=connect_existing(name,until=until)
                if self._pipe!=_INVALID or c.get_last_error()!=2:
                    break
                # 每 40 毫秒复核一次，等待期间没有可执行任务，也不会启动第二个进程。
                time.sleep(.04)
        _require(self._pipe != _INVALID)
        self._ready = threading.Event()
        self._stop = threading.Event()
        self._sync = threading.RLock()
        # 管道只交换状态事件。收发不等待对端响应，持键路径不碰管道。
        self._focus_lock=threading.Lock()
        self._closing=self._watch_done=False
        self._cancel_lock=threading.Lock()  # 取消不等待状态上报或焦点回执。
        self._accepted=0  # 只记录本轮接入，接收后不再续期。
        self._owner_event=0
        self._linked=False
        self._stop_only=False  # 展示异常后仍可接收原查看器明确发出的停止。
        self._display_error=None
        self._events=deque()
        self._out_lock=threading.Lock()
        self._busy=False
        self._required=0
        self._sequence = 0
        self._review_after_release=None
        self._focus_seq = 0
        self._offer = self._offered_at = self._clicked_at = 0
        self._last_focus_click=0  # 即使本次切回等待已结束，旧的显示回调也不能再交焦。
        self._mode = None
        self._active = threading.Lock()
        self.unsafe = False
        self.reason = ""
        self._sent = False
        self._failure=None
        self._hotkey_error=None
        self._late_f9=False
        self._fallback_stop=None
        self._thread = threading.Thread(target=self._watch, args=(own_f9,), daemon=True,
                                        name="Maid49.Lease")
        try:
            self.main_pid=None
            # 一次性显示请求只面向当前分身的原窗口，不具备启动游戏或接单权限。
            self._reveal=None
            self.viewer_pid=_verify_host(self._pipe, self.parent, viewer.resolve(strict=True), user)
            # 正常停止仍走原管道。只在停止被堵住时，原查看器才可触发本轮专用的备用停止。
            # 事件由本端独占创建。前一轮遗留或重名时不接入，不对外提供启动或派单能力。
            name=rf"Global\Maid49.DeskStop.v5.{self.session}.{self.viewer_pid}.{os.getpid()}"
            c.set_last_error(0)
            self._fallback_stop=_event_create(None,True,False,name)
            _require(self._fallback_stop)
            if c.get_last_error()==183:  # ERROR_ALREADY_EXISTS
                raise Stopped("本轮备用停止标记冲突，未激活连接")
            # 字节管道一次写一枚状态字，缓冲占满只保留未写出的事件，不能堵住 UI、执行段或 F9。
            _require(_pipe_mode(self._pipe,c.byref(w.DWORD(1)),None,None))  # PIPE_NOWAIT
            self._thread.start()
            if not self._ready.wait(6.5+(_DESKTOP_WAIT_MS/1000 if self._cold_login else 0)):
                raise Stopped("握手超时")
            if self._stop.is_set() and not self._accepted:
                # 尚未发过许可的失败沿原调用栈只交一次。热键注销失败仍由 close 独立报告。
                with self._cancel_lock:
                    error,self._failure=self._failure,None
                if error is not None:
                    raise Stopped(self.reason) from error
            self.check()
        except BaseException:
            self.close()
            raise

    def cancel(self, why="子端停止", *, error=None):
        """先锁存首次停止与原异常。看护线程和松键锁内均不写诊断。"""
        with self._cancel_lock:
            # 原查看器已要求退出后，业务端仍可能先于热键线程锁存真实短按。
            if why=="子桌面 F9":
                self._late_f9=True
            if not self._stop.is_set():
                self.reason = why
                self._failure=error
                self._stop.set()

    def report_failure(self):
        """撤权后由界面或退出路径取走一次原始错误，仅在本端交公共层脱敏。"""
        with self._cancel_lock:
            error,self._failure=self._failure,None
            hotkey,self._hotkey_error=self._hotkey_error,None
        for failure in (error,hotkey):
            if failure is not None:
                startup_error(failure)

    @property
    def boot(self):
        """一键启动只来自首次握手的固定模式。工具页在第一次显示后只消费一次。"""
        return self._mode==0x12

    @property
    def f9_requested(self):
        """快查和管道线程共用一次性急停信号，已有其他撤权首因时不改写它。"""
        return self._late_f9 and self.reason in ("","子桌面 F9")

    def listening(self):
        """本地看护正常且本轮未收到停止。主页、查看器绘制和进度回执不参与此判断。"""
        return bool(self._accepted and self._ready.is_set() and self._thread.is_alive()
                    and not self._stop.is_set() and not self._late_f9)

    @property
    def connected_to_viewer(self):
        """仅说明能否接收新的外部请求。已有任务由分身继续。"""
        return self._linked and self.listening()

    def take_display_error(self):
        """首次实际失联交分身界面留证；不在热键线程写盘。"""
        with self._out_lock:
            error,self._display_error=self._display_error,None
            return error

    def finished_offline(self):
        """只有看护管道确实关闭且最后一单已结束，才允许收起脱离查看器的空闲执行端。"""
        return bool(self._accepted and not self._linked and not self._busy
                    and not self._active.locked() and not self._required)

    def alive_now(self,*,evidence=None):
        """输入前只核本地看护、撤销与 F9。完整窗口与桌面复核仍由输入看护执行。"""
        if not self._accepted:
            cause="分身尚未完成接入"
        elif not self._thread.is_alive():
            cause="分身监听已退出"
        elif self._stop.is_set():
            cause="原许可已撤销"
        elif self._late_f9 or _key(_F9)&0x8000:
            self._late_f9=True
            cause="子桌面 F9"
        elif self._required and not self._active.locked():
            cause="分身执行段状态异常"
        elif self._stop.is_set() or self._late_f9:
            cause="本地停止已生效"
        else:
            return True
        if evidence is not None:
            evidence.append((cause,None,None,False))
        return False

    def alive(self):
        """供现有按键看护在每次输入前复核。失效时返回假，不能回到普通桌面模式。"""
        try:
            self.check()
            return True
        except Stopped:
            return False

    def _display_lost(self,error,*,stop_only=False):
        """展示异常只关新单。报告队列积压时保留入站停止，真实断管才结束管道监听。"""
        with self._out_lock:
            self._stop_only=stop_only
            if self._linked:
                self._linked=False
                self.main_pid=None
                self._events.clear()
                self._display_error=error
        with self._focus_lock:
            self._reveal=None
            self._clicked_at=0

    def _publish(self,limit=32):
        """单写者只报告真实发生过的阶段。无可写空间就让出，不用空消息探活。"""
        with self._out_lock:
            for _ in range(min(limit,len(self._events))):
                n=w.DWORD()
                _require(_write(self._pipe,c.byref(c.c_ubyte(self._events[0])),1,c.byref(n),None))
                if not n.value:
                    break
                if n.value!=1:
                    raise Stopped("管道写入不完整")
                self._events.popleft()

    def phase(self,mark):
        """只通知状态，不向主端申请执行。空闲和忙碌覆盖同一计划的多个步骤。"""
        if (mark not in (0x49,0x47,0x45,0x53,0x46,0x57,0x58,0x5B,0x5C,_FOCUS_END)
                and not _FOCUS_FIRST<=mark<=_FOCUS_LAST and not 128<=mark<=255):
            raise ValueError("未知桌面阶段")
        self.check()
        with self._out_lock:
            if mark in (0x5B,0x5C):
                self._busy=mark==0x5B
            if not self._linked:
                return
            if len(self._events)<4096:
                self._events.append(mark)
                return
            # 出站积压不能屏蔽本人停止；没有完整状态也不能报告可注销。
            self._stop_only=True
            self._linked=False
            self.main_pid=None
            self._events.clear()
            self._display_error=BufferError("分身状态转发已积压，任务留在本地执行")

    @contextmanager
    def protected(self):
        """本地串行划分执行段。进入和离开只上报各一次，均不等查看器回传。"""
        if not self._active.acquire(False):
            raise Stopped("已有分身操作")
        try:
            self.check()
            self._sequence+=1
            self._required=0x80|(self._sequence%128)
            self.phase(self._required)
            yield
        finally:
            self._required=0
            try:
                if self.alive_now():
                    self.phase(0x49)
            finally:
                self._active.release()

    def segment(self):
        """仅读出当前本地执行段代次，不发通道消息。真实补查仍走 view_proof。"""
        return (self._required,self._sequence) if self._required and self._active.locked() else None

    def review_local(self):
        """仅在已经收回原方向键时请求一次本地消息检查，不依赖主页或查看器回包。"""
        done=threading.Event()
        self._review_after_release=done
        return done

    def view_proof(self):
        """原段编号和本地代次。序号回绕时，旧的任务栏操作仍不能借用新一段。"""
        self.check()
        if not self._required or not self._active.locked():
            raise Stopped("没有正在执行的分身任务段")
        return self._required,self._sequence

    def _offer_focus(self):
        """持有本轮同步锁时申请一次工具栏按钮。原执行段编号不变，尚无回执前不能申请前台。"""
        self.check()
        with self._focus_lock:
            if not self._required or not self._active.locked() or self._offer:
                raise Stopped("分身执行段尚未就绪，未开放切回")
            self._focus_seq=(self._focus_seq+1)%(_FOCUS_LAST-_FOCUS_FIRST+1)
            self._offer=_FOCUS_FIRST+self._focus_seq
            self._offered_at=_ticks()
            self._clicked_at=0
        self.phase(self._offer)

    def _take_focus_click(self):
        """仅返回本人本次暂停时发出的切回点击。原请求过期时让界面换号重显。"""
        with self._sync:
            self.check()
            with self._focus_lock:
                if not self._clicked_at:
                    return False
                age=_ticks()-self._clicked_at
                expired=bool(self._offer and age>_BUTTON_MS)
                if self._offer:
                    self._offer=0
                    if not expired:
                        return 0<=age<=_BUTTON_MS
            if age>=_OFFER_INTERVAL:
                self._offer_focus()
        if expired:
            # 报告过期的单次本人请求。不会撤销原任务或自动重发。
            startup_error(TimeoutError("手动切回请求已过期，等待本人重新点击"))
        return False

    @contextmanager
    def focus_button(self):
        """仅在已松键的暂停段显示手动切回按钮，交给任务一个读取点击的函数。退出时撤销未用请求。"""
        try:
            with self._sync:
                self._offer_focus()
            yield self._take_focus_click
        finally:
            with self._sync:
                with self._focus_lock:
                    self._offer=self._offered_at=self._clicked_at=0
                if self.alive():
                    self.phase(_FOCUS_END)

    def take_reveal(self):
        """取走一次显示请求的原时刻和分身前台。窗口句柄只留本地。"""
        with self._focus_lock:
            request,self._reveal=self._reveal,None
            return request

    def reveal_current(self,stamp):
        """只处理仍新鲜且没有被后续切回操作替代的显示请求。"""
        return self.connected_to_viewer and 0<=_ticks()-stamp<=_BUTTON_MS and stamp>self._last_focus_click

    def _event(self,kind,ticket,stamp,main_pid,now):
        """接入只发生一次。后续事件可以更新展示对象或回应本人点击，不能续发或改动执行段。"""
        if not stamp or stamp>now:
            raise Stopped("控制事件顺序或内容异常")
        if self._mode is None:
            if kind not in (0x11,0x12) or ticket:
                raise Stopped("接入握手不完整")
            self._mode=kind
            self._accepted=self._owner_event=stamp
            self.main_pid=main_pid
            self._linked=True
            return
        if kind==0x14 and not ticket:
            if stamp<self._owner_event:
                raise Stopped("控制事件顺序或内容异常")
            self._owner_event=stamp
            self.main_pid=main_pid
            return
        if kind==0x13 and not ticket:
            if now-stamp<=_BUTTON_MS:
                source=_foreground() or 0
                with self._focus_lock:
                    if stamp>self._last_focus_click:
                        self._reveal=stamp,source
            return
        if _FOCUS_FIRST<=kind<=_FOCUS_LAST:
            with self._focus_lock:
                if (kind==self._offer and not self._clicked_at and stamp>=self._offered_at
                        and self._required and ticket==self._required and not self._stop.is_set()):
                    # 过期回显也传给 _take_focus_click 撤下旧编号，不能据此申请前台。
                    self._reveal=None
                    self._last_focus_click=self._clicked_at=stamp
            return
        raise Stopped("控制事件顺序或内容异常")


    def _wait_input(self,check_f9):
        """只等本次登录的本地输入桌面，尚未交接任务。"""
        until=_ticks()+_DESKTOP_WAIT_MS
        available=w.DWORD()
        while not self._stop.is_set() and _ticks()<until:
            check_f9()
            if _console()!=self.parent or _unlocked(self.session,stamp=True)!=self._cold_login:
                raise Stopped("等待期间子桌面锁定、登录或会话已变化")
            ready=_input_ready(self._cold_thread)
            # 查看器停止会关闭这条连接。此时尚未发送 Hello，不能有预先到达的许可。
            _require(_peek(self._pipe,None,0,None,c.byref(available),None))
            if available.value:
                raise Stopped("分身握手前收到意外数据")
            if ready:
                if _ticks()<until and not self._stop.is_set():
                    return
                break
            # 与原看护共用 150 毫秒桌面复核节拍。期间每 10 毫秒仍收本线程热键。
            due=min(until,_ticks()+150)
            while _ticks()<due and not self._stop.is_set():
                check_f9()
                self._stop.wait(.010)
        raise Stopped("本次子桌面未及时就绪，未取得执行许可")

    def _watch(self, own_f9):
        """在分身内核原登录、桌面和独占 F9。查看器只在发来事件时参与。"""
        hooked = False
        try:
            if own_f9:
                hooked = bool(_register(None, _HOTKEY_ID, 0x4000, _F9))  # MOD_NOREPEAT
                if not hooked:
                    raise Stopped("子桌面 F9 已被占用")
            msg = w.MSG()  # 专属消息线程只取 WM_HOTKEY，核实编号后才按 F9 处理。

            def check_f9():
                if self._late_f9 or _key(_F9) & 0x8000 or (hooked and _message(c.byref(msg), None, _WM_HOTKEY, _WM_HOTKEY, 1)
                                          and msg.wParam == _HOTKEY_ID):
                    raise Stopped("子桌面 F9")
                # 只看本机事件是否已置位。无超时续权和进度依赖，不能凭此回报正常注销。
                state=_event_wait(self._fallback_stop,0)
                if state==0:
                    raise Stopped("查看器备用停止")
                _require(state==258)  # WAIT_TIMEOUT 表示尚未触发。

            if self._cold_login:
                self._wait_input(check_f9)
            check_f9()
            if self._stop.is_set():
                return
            _send(self._pipe, 0x52)
            start, next_check = _ticks(), 0
            buf, available, n = c.create_string_buffer(_PACKET.size*_DRAIN), w.DWORD(), w.DWORD()
            fragment=bytearray()  # 字节管道可能分次交付同一事件。缓存最多保留不足一帧的尾部。
            while not self._stop.is_set():
                review=self._review_after_release
                check_f9()
                now=_ticks()
                if not self._accepted and now-start>6000:
                    raise Stopped("分身控制通道未能建立")
                if review is not None or now>=next_check:
                    # 桌面状态来自分身所在的 Windows 登录，不能用主页是否打开或消息到达时间替代。
                    if (_console()!=self.parent or _unlocked(self.session,stamp=True)!=self._login
                            or _unlocked(self.parent,stamp=True)!=self._parent_login
                            or not _input_ready()):
                        raise Stopped("桌面已锁定或发生切换")
                    next_check=now+150
                if self._accepted and not (self._linked or self._stop_only):
                    if review is not None:
                        # 断管前的全零残片可能是停止包的前半段，不能当作已排空。
                        if fragment and not any(fragment):
                            raise Stopped("本地补查时停止消息不完整")
                        check_f9()
                        review.set()
                        if self._review_after_release is review:
                            self._review_after_release=None
                    self._stop.wait(.010)
                    continue
                try:
                    _require(_peek(self._pipe,None,0,None,c.byref(available),None))
                    if available.value:
                        size=min(len(buf)-len(fragment),available.value)
                        _require(_read(self._pipe,buf,size,c.byref(n),None))
                        if not n.value:
                            raise ConnectionError("控制事件连接已关闭")
                        fragment.extend(buf.raw[:n.value])
                        full=len(fragment)//_PACKET.size*_PACKET.size
                        events=tuple(_PACKET.iter_unpack(fragment[:full]))
                        del fragment[:full]
                        check_f9()
                        # 明确停止优先于同批内的显示、切回与主页变化。
                        if (0,0,0,0) in events:
                            raise Stopped("主桌面已停止")
                        received=_ticks()
                        if not self._stop_only:
                            for packet in events:
                                try:
                                    self._event(*packet,received)
                                except Stopped as exc:
                                    if not self._accepted:
                                        raise
                                    # 接入后的无效显示事件不改变当前任务。保留原管道明确停止的能力。
                                    self._display_lost(exc,stop_only=True)
                                    break
                        if self._accepted and not self._ready.is_set():
                            self._ready.set()
                    # 已排入的停止帧先处理。只给本轮已有的本地收步请求一个答复，
                    # 未收到任何控制消息也能完成，不向主桌面请求续期。
                    if review is not None and not fragment:
                        if available.value:
                            # 展示事件处理期间可能又排入停止包。只在有入站数据的补查末尾复查一次。
                            _require(_peek(self._pipe,None,0,None,c.byref(available),None))
                        if not available.value:
                            check_f9()
                            review.set()
                            if self._review_after_release is review:
                                self._review_after_release=None
                    if self._events:
                        self._publish()
                except OSError as exc:
                    if not self._accepted:
                        raise
                    # 控制管道已断时本地 F9 与桌面检查仍继续。已接任务按原快照运行到空闲。
                    self._display_lost(exc)
                self._stop.wait(.010)
        except Stopped as exc:
            expected=str(exc) in ("子桌面 F9","主桌面已停止","查看器备用停止")
            self.cancel(str(exc),error=None if expected else exc)
        except Exception as exc:
            self.cancel("分身控制通道已断开",error=exc)
        finally:
            self.cancel("看护线程已退出")
            if hooked and not _unregister(None, _HOTKEY_ID):
                self.unsafe=True
                with self._cancel_lock:
                    self._hotkey_error=RuntimeError("分身热键注销未确认")
            if hooked and self.reason=="主桌面已停止" and not self.unsafe:
                # 停止帧与短按同到时，热键可能已排队。仍保留首因，但不能回报可注销的自然释放。
                try:
                    last=w.MSG()
                    if (_key(_F9)&0x8000 or
                            (_message(c.byref(last),None,_WM_HOTKEY,_WM_HOTKEY,1) and last.wParam==_HOTKEY_ID)):
                        self._late_f9=True
                except Exception as exc:
                    self.unsafe=True
                    with self._cancel_lock:
                        self._hotkey_error=exc
            self._ready.set()
            with self._sync:
                self._watch_done=True
                if self._closing:
                    self._close_pipe()

    def check(self):
        """只核本地接入、F9 与撤销。没有定时续期，也不等任何远端回应。"""
        if self.alive_now():
            return
        if self._late_f9:
            self.cancel("子桌面 F9")
        elif not self._stop.is_set():
            self.cancel("分身执行段状态异常" if self._required and not self._active.locked() else "看护线程已退出")
        raise Stopped(self.reason)


    def wait(self, seconds):
        """按秒进行可中断等待；停止时抛出 Stopped。"""
        self.check()
        if not isinstance(seconds, (int, float)) or not 0 <= seconds <= threading.TIMEOUT_MAX:
            raise ValueError("等待必须是有效的非负秒数")
        self._stop.wait(seconds)
        self.check()

    def released(self):
        """仅在应用实际完成松键和队列清理后调用一次。条件不足返回假，写入异常交调用方按原因留证。"""
        self.cancel()
        if self._thread.is_alive():
            self._thread.join(.5)
        with self._sync:
            if (self._sent or not self._accepted or not self._linked or not self._pipe or self._thread.is_alive()
                    or self._active.locked() or self.unsafe):
                return False
            self._sent = True
            # 与 Channel.Result 一一对应。这些固定字节只替代已清理的回执，不额外写第二帧。
            # 未完成松键、收尾或热键注销时不能报告释放。
            result={
                "子桌面 F9":0x30,
                "桌面已锁定或发生切换":0x31,
                "控制事件顺序或内容异常":0x38,"接入握手不完整":0x38,
                "分身执行段状态异常":0x33,"子端请求停止":0x35,
                "分身控制通道已断开":0x36,"看护线程已退出":0x37,
                # 只有原查看器的停止帧可以应答自然退出。未知停机仍须收尾，不能授权注销。
                "主桌面已停止":0x43,"子端停止":0x35,"查看器备用停止":0x35,
            }.get(self.reason,0x37)
            if result==0x43 and self._late_f9:
                result=0x30
            # 先按序送完确实发生的状态，尤其是停止到达前刚接单的忙碌位。
            if self._events:
                self._publish(limit=4096)
                if self._events:
                    return False
            _send(self._pipe,result)
            return True

    def _close_pipe(self):
        """只在最后一个读者离开后关闭。避免旧线程醒来时误用已回收的句柄。"""
        if self._pipe:
            _close(self._pipe)
            self._pipe=None
        if self._fallback_stop:
            _close(self._fallback_stop)
            self._fallback_stop=None

    def close(self):
        """停止本轮并释放管道。未调用 released 时关闭不冒充已清理。"""
        self.cancel()
        if self._thread.is_alive():
            self._thread.join(0.5)
        with self._sync:
            self._closing=True
            if self._watch_done or not self._thread.is_alive():
                self._close_pipe()
        self.report_failure()

    def __enter__(self):
        """上下文入口只返回本次许可。"""
        return self

    def __exit__(self, kind, value, traceback):
        """退出上下文关闭句柄；业务异常照常抛给外层处理。"""
        self.close()
