"""Windows 10/11 x64 阿芙子桌面协作协议 v4。只用 Python 标准库，不发送键鼠输入。

创建 DesktopLease 前由本人在主端开放一次接入。应用每次动作前调用 check()，
长等待用 wait()。停止后由应用撤销队列、释放自己的输入，再显式调用 released()。
"""
from __future__ import annotations

import ctypes as c
from ctypes import wintypes as w
import os
from pathlib import Path
import struct
import threading
import time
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
_image = _api(_kernel, "QueryFullProcessImageNameW", w.BOOL, w.HANDLE, w.DWORD, w.LPWSTR, _DWORDP)
_pid_session = _api(_kernel, "ProcessIdToSessionId", w.BOOL, w.DWORD, _DWORDP)
_console = _api(_kernel, "WTSGetActiveConsoleSessionId", w.DWORD)
_ticks = _api(_kernel, "GetTickCount64", c.c_ulonglong)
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

# 与 Channel.cs 同步。字节类型、执行段编号、开机毫秒和已核实主端进程号，均使用小端。
_PACKET = struct.Struct("<BBQI")
_LIMIT_MS = 750  # 仍只允许 750 毫秒以内的原始心跳授权输入，绝不使用本地时间续期。
# 查看器每 100 毫秒发送一帧。晚到时最多再核实两个发送周期，期间没有执行许可。
_RECHECK_MS = 200
_DRAIN = 32  # 512 字节的管道可容纳 36 帧。最多合读 32 帧，异常积压一律拒绝。
_F9, _HOTKEY_ID, _WM_HOTKEY = 0x78, 0x4321, 0x0312
# 与 Channel.cs 共用的等待编号。高位区别于执行段标记，低五位区分相邻的手动切回请求。
_FOCUS_FIRST, _FOCUS_LAST, _FOCUS_END = 0x60, 0x7F, 0x5A
_OFFER_INTERVAL = 1500  # 毫秒。与原窗口激活冷却一致，系统暂拒时只重新显示按钮，绝不自动重放。


class Stopped(RuntimeError):
    """本轮许可不可用，调用方必须收尾，禁止捕获后继续动作。"""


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
        raise Stopped("白银之城或官方启动器在另一个桌面，请先在原桌面正常退出，包括托盘图标")


def _desktop_name(handle):
    """读取指定桌面的 UOI_NAME=2，名称只用于和当前输入桌面比较。"""
    name, used = c.create_unicode_buffer(256), w.DWORD()
    _require(_object(handle, 2, name, c.sizeof(name), c.byref(used)))
    return name.value


def _interactive(session):
    """仅在调用方的 WTS 会话活动、解锁且属于当前输入桌面时返回真。"""
    p, length = _PTR(), w.DWORD()
    _require(_info(None, session, 25, c.byref(p), c.byref(length)))  # WTSSessionInfoEx
    try:
        # WTSINFOEXW 在 x64 的 Level 后对齐至 8 字节，然后是会话、状态与锁定标志。
        if not p.value or length.value < 20:
            return False
        if struct.unpack("<I4xIII", c.string_at(p, 20)) != (1, session, 0, 1):
            return False
    finally:
        _free_info(p)
    handle = _input(0, False, 1)  # DESKTOP_READOBJECTS
    if not handle:
        return False
    try:
        name = _desktop_name(handle)
        return bool(name) and name == _desktop_name(_desktop(_thread_id()))
    finally:
        _close_desktop(handle)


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


def connect_existing(name,*,until=None):
    """只在尚未写入请求且本机管道正忙时重开同名管道。等待不占游戏输入，收到 F9 立刻撤销。"""
    # 首次直连与重接均采用原握手 2.2 秒时限，短于另一次正式握手的六秒上限。
    end=_ticks()+2200 if until is None else until
    for delay in (0,0,1000,2000):
        when=_ticks()+delay
        if when>=end:
            break
        while _ticks()<when:
            if _key(_F9)&0x8000:
                raise Stopped("子桌面 F9")
            time.sleep(.025)
        if _ticks()>=end:
            break
        pipe=_connect(name,0xc0000000,0,None,3,0x110000,None)
        if pipe!=_INVALID or c.get_last_error()!=231:  # ERROR_PIPE_BUSY 之外的结果原样交回。
            return pipe
    raise Stopped("分身连接仍在使用，未重复申请接入")


class DesktopLease:
    """只适用于子会话的单次许可。调用方依然负责自己的游戏身份、前台和松键检查。"""

    def __init__(self, viewer, *, own_f9=True,request_entry=None):
        """viewer 为主端程序绝对路径。只有主动打开同包入口且没有现成通道时才调用一次 request_entry。"""
        viewer = Path(viewer)
        self.session = _session(os.getpid())
        self.parent = _console()
        if not viewer.is_absolute() or str(viewer).startswith("\\\\") or not viewer.is_file():
            raise Stopped("需要控制器的本机绝对路径")
        if self.parent in (0, 0xffffffff, self.session) or not _interactive(self.session):
            raise Stopped("请在已连接的独立子桌面运行")
        user = _sid(_process())
        name = rf"\\.\pipe\Maid49.Desk.v4.{user}.{self.session}"
        # GENERIC_READ|WRITE、OPEN_EXISTING、SECURITY_SQOS_PRESENT|SECURITY_IDENTIFICATION。
        # 不让另一端以客户端身份执行操作。若同包已在线，直接按原方式握手。
        self._pipe = connect_existing(name)
        if self._pipe==_INVALID and c.get_last_error()==2 and request_entry is not None:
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
        self._cancel_lock=threading.Lock()  # 取消不与上报阶段、等候心跳或焦点回执互相等待。
        self._last = 0  # 仅保存用于授权的最新完整帧。先读它再采时，避免不同线程采样颠倒。
        self._seen=0  # 已校验的最新发送刻度，旧帧即使未用于授权也不得重新出现。
        self._delay=None  # 每次只留最近一次发生积压的时间间隔，不记录输入或窗口内容。
        self._ticket = 0
        self._confirmed = 0
        self._required = 0
        self._sequence = 0
        self._focus_seq = 0
        self._offer = self._offered_at = self._clicked_at = 0
        self._mode = None
        self._active = threading.Lock()
        self.unsafe = False
        self.reason = ""
        self._sent = False
        self._thread = threading.Thread(target=self._watch, args=(own_f9,), daemon=True,
                                        name="Maid49.Lease")
        try:
            self.main_pid=None
            # 一次性显示请求只面向当前分身的原窗口，不具备启动游戏或接单权限。
            self.reveal=threading.Event()
            self.viewer_pid=_verify_host(self._pipe, self.parent, viewer.resolve(strict=True), user)
            self._thread.start()
            if not self._ready.wait(6.5):
                raise Stopped("握手超时")
            self.check()
        except BaseException:
            self.close()
            raise

    def cancel(self, why="子端停止"):
        """锁存首次停止原因，不重置已停止的许可。"""
        with self._cancel_lock:
            if not self._stop.is_set():
                self.reason = why
                self._stop.set()

    @property
    def boot(self):
        """一键启动只来自首次握手的固定模式。工具页在第一次显示后只消费一次。"""
        return self._mode==0x12

    def alive(self):
        """供现有按键看护在每次输入前复核。失效时返回假，不能回到普通桌面模式。"""
        try:
            self.check()
            return True
        except Stopped:
            return False

    def phase(self,mark):
        """上报一次固定阶段或执行段编号，不允许附带任意命令。写入失败立即撤销。"""
        # 0x57 仅在原游戏进程确认退出后上报，不能混用窗口异常 0x58 或执行端释放回执。
        if (mark not in (0x49,0x47,0x45,0x53,0x46,0x57,0x58,0x5B,0x5C,_FOCUS_END)
                and not _FOCUS_FIRST<=mark<=_FOCUS_LAST and not 128<=mark<=255):
            raise ValueError("未知桌面阶段")
        with self._sync:
            self.check()
            try:
                _send(self._pipe,mark)
            except (OSError,Stopped) as exc:
                self.cancel("无法报告分身状态")
                raise Stopped(self.reason) from exc

    @contextmanager
    def protected(self):
        """串行执行本次任务，等待主端确认同编号的新心跳。远程桌面的原生输入始终可用。"""
        if not self._active.acquire(False):
            raise Stopped("已有分身操作")
        try:
            self._sequence=(self._sequence+1)%128  # 最高位预留，低七位循环区分相邻执行段。
            ticket=0x80|self._sequence
            self._ticket=ticket
            self.phase(ticket)
            limit=_ticks()+2500  # 允许约十六次主界面刷新，失联仍由 750 毫秒心跳提前终止。
            while self._confirmed!=ticket:
                if _ticks()>=limit:
                    self.cancel("查看器未确认本次执行段")
                self.wait(.01)
            self._required=ticket
            self.check()
            yield
        finally:
            self._required=0
            self._ticket=0
            try:
                if self.alive():
                    self.phase(0x49)
            finally:
                self._active.release()

    def view_proof(self):
        """返回正在生效的执行段编号和最新心跳刻度，供任务栏切换前后复核，绝不刷新许可。"""
        with self._sync:
            self.check()
            if not self._required or self._required!=self._confirmed or self._ticket!=self._required:
                raise Stopped("本次分身执行段未确认")
            return self._required,self._last

    def _offer_focus(self):
        """持有本轮同步锁时申请一次工具栏按钮。原执行段编号不变，尚无回执前不能申请前台。"""
        self.check()
        if not self._required or self._required!=self._confirmed or self._offer:
            raise Stopped("分身执行段尚未就绪，未开放切回")
        self._focus_seq=(self._focus_seq+1)%(_FOCUS_LAST-_FOCUS_FIRST+1)
        self._offer=_FOCUS_FIRST+self._focus_seq
        self._offered_at=_ticks()
        self._clicked_at=0
        self.phase(self._offer)

    def _take_focus_click(self):
        """仅返回一次本人针对当前暂停的点击。旧心跳和被占用时未及时处理的点击均作废。"""
        with self._sync:
            self.check()
            if not self._clicked_at:
                return False
            age=_ticks()-self._clicked_at
            if self._offer:
                self._offer=0
                return 0<=age<=_LIMIT_MS
            if age>=_OFFER_INTERVAL:
                self._offer_focus()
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
                self._offer=self._offered_at=self._clicked_at=0
                if self.alive():
                    self.phase(_FOCUS_END)

    def _pulse(self,kind,ticket,stamp,main_pid,*,publish):
        """按发送顺序逐帧验来源、类型和执行编号。仅允许本批最后一帧更新输入许可。"""
        if kind==0:
            raise Stopped("主桌面已停止")
        now=_ticks()
        if stamp<=self._seen or stamp>now:
            raise Stopped("心跳内容或时间无效")
        self._seen=stamp
        if self._required and ticket!=self._required:
            raise Stopped("主桌面执行段确认已中断")
        fresh=now-stamp<=_LIMIT_MS
        if _FOCUS_FIRST<=kind<=_FOCUS_LAST:
            # 只接受本次弹出的按钮，晚到的旧编号不产生切窗操作。握手阶段不能用请求号冒充启动模式。
            with self._sync:
                if self._mode is None:
                    raise Stopped("分身握手尚未完成")
                if (fresh and kind==self._offer and not self._clicked_at and stamp>=self._offered_at
                        and self._required and ticket==self._required==self._ticket):
                    self._clicked_at=stamp
        elif kind==0x13 and self._mode is not None:
            # 只唤起已核验的本端界面，不授权输入。上方仍对运行中的原执行编号逐帧核对。
            if fresh:
                self.reveal.set()
        elif kind in (0x11,0x12) and self._mode in (None,kind):
            self._mode=kind
        else:
            raise Stopped("心跳内容或时间无效")
        # 旧心跳只作顺序和身份核查，不能提前唤醒等待方。批尾晚到时继续等下一份真实心跳。
        if not publish or not fresh:
            return
        # 只有这条已经验证的查看器通道可以变更任务提交者。零表示主页已关，独立执行许可不变。
        # 只有通过时间、模式和执行段检查的最后一帧才更新，旧帧不得让旧主页重新接入。
        self.main_pid=main_pid
        if self._last and now-self._last>_LIMIT_MS:
            self._delay=(now-self._last,now-stamp)
        self._confirmed=ticket if ticket==self._ticket else 0
        self._last=stamp
        self._ready.set()

    def delay_notice(self):
        """取出一次积压后恢复的提示，只用于主界面显示，不授予任何执行权限。"""
        delay=self._delay
        if delay is None:
            return None
        self._delay=None
        return f"分身已收到新心跳 · 间隔 {delay[0]} 毫秒 · 新帧延迟 {delay[1]} 毫秒"

    def _watch(self, own_f9):
        """同一线程注册、轮询和释放热键，拒绝错序、超时、断开和陈旧心跳。"""
        hooked = False
        try:
            if own_f9:
                hooked = bool(_register(None, _HOTKEY_ID, 0x4000, _F9))  # MOD_NOREPEAT
                if not hooked:
                    raise Stopped("子桌面 F9 已被占用")
            _send(self._pipe, 0x52)
            start, next_check = _ticks(), 0
            buf, available, n = c.create_string_buffer(_PACKET.size*_DRAIN), w.DWORD(), w.DWORD()
            msg = w.MSG()  # 专属消息线程只取 WM_HOTKEY，核实编号后才按 F9 处理。
            while not self._stop.is_set():
                if _key(_F9) & 0x8000 or (hooked and _message(c.byref(msg), None, _WM_HOTKEY, _WM_HOTKEY, 1)
                                          and msg.wParam == _HOTKEY_ID):
                    raise Stopped("子桌面 F9")
                now = _ticks()
                if not self._last and now - start > 6000:
                    raise Stopped("主桌面没有送达许可")
                if now >= next_check:
                    if _console() != self.parent or not _interactive(self.session):
                        raise Stopped("桌面已锁定或发生切换")
                    next_check = now + 150
                _require(_peek(self._pipe, None, 0, None, c.byref(available), None))
                if available.value < _PACKET.size:
                    # 先读管道再判超时。切图时线程短暂迟到，队列里可能同时已有多份心跳或停止。
                    if self._last and _ticks()-self._last>_LIMIT_MS+_RECHECK_MS:
                        raise Stopped("主桌面心跳中断")
                    self._stop.wait(.010)
                    continue
                count=available.value//_PACKET.size
                if count>_DRAIN:
                    raise Stopped("心跳积压超过上限")
                size=count*_PACKET.size
                _require(_read(self._pipe,buf,size,c.byref(n),None))
                if n.value!=size:
                    raise Stopped("心跳帧不完整")
                # 字节管道只取已到齐的固定帧。任何一个停止都否决整批，不得被后到的正常心跳覆盖。
                data=buf.raw[:size]
                if 0 in data[::_PACKET.size]:
                    raise Stopped("主桌面已停止")
                for index,packet in enumerate(_PACKET.iter_unpack(data),1):
                    self._pulse(*packet,publish=index==count)
        except Stopped as exc:
            self.cancel(str(exc))
        except Exception:
            self.cancel("主桌面通信中断")
        finally:
            self.cancel("看护线程已退出")
            if hooked and not _unregister(None, _HOTKEY_ID):
                self.unsafe=True
            self._ready.set()

    def check(self):
        """执行前先固定最后一份已验心跳，再读系统时钟。短暂迟到只能等新帧，不能放行旧帧。"""
        last=self._last
        if last and 0<=_ticks()-last<=_LIMIT_MS and not self._stop.is_set():
            return
        # 看护单独读管道和 F9。切图卡顿后可能是执行线程先醒，最多给接收线程两个发送周期。
        # 每次等待都可被停止事件立即唤醒。早已过时的帧即使刚从队列取出，也不能重新授权。
        for _ in range(_RECHECK_MS//10):
            if self._stop.is_set():
                raise Stopped(self.reason)
            if not self._thread.is_alive() or _key(_F9)&0x8000:
                self.cancel("子桌面 F9" if self._thread.is_alive() else "看护线程已退出")
                break
            self._stop.wait(.010)
            last=self._last
            if last and 0<=_ticks()-last<=_LIMIT_MS and not self._stop.is_set():
                return
        self.cancel("许可已过期")
        raise Stopped(self.reason)

    def wait(self, seconds):
        """按秒进行可中断等待；停止时抛出 Stopped。"""
        self.check()
        if not isinstance(seconds, (int, float)) or not 0 <= seconds <= threading.TIMEOUT_MAX:
            raise ValueError("等待必须是有效的非负秒数")
        self._stop.wait(seconds)
        self.check()

    def released(self):
        """仅在应用实际完成松键和队列清理后调用一次，返回是否发出回执。"""
        self.cancel()
        if self._thread.is_alive():
            self._thread.join(.5)
        with self._sync:
            if (self._sent or not self._last or not self._pipe or self._thread.is_alive()
                    or self._active.locked() or self.unsafe):
                return False
            self._sent = True
            try:
                # 与 Channel.Result 一一对应。这些固定字节只替代已清理的回执，不额外写第二帧。
                # 上面的未收尾、未松键、心跳线程未退出等分支绝不进入此处。
                result={
                    "子桌面 F9":0x30,
                    "桌面已锁定或发生切换":0x31,
                    "主桌面心跳中断":0x32,"心跳内容或时间无效":0x38,"许可已过期":0x39,
                    "心跳积压超过上限":0x3A,
                    "主桌面执行段确认已中断":0x33,"查看器未确认本次执行段":0x33,
                    "子端请求停止":0x35,
                    "主桌面通信中断":0x36,"心跳帧不完整":0x36,"无法报告分身状态":0x36,
                    "分身状态未送达":0x36,"看护线程已退出":0x37,
                }.get(self.reason,0x43)
                _send(self._pipe,result)
                return True
            except (OSError, Stopped):
                return False

    def close(self):
        """停止本轮并释放管道。未调用 released 时关闭不冒充已清理。"""
        self.cancel()
        if self._thread.is_alive():
            self._thread.join(0.5)
        with self._sync:
            if self._pipe:
                _close(self._pipe)
                self._pipe = None

    def __enter__(self):
        """上下文入口只返回本次许可。"""
        return self

    def __exit__(self, kind, value, traceback):
        """退出上下文关闭句柄；业务异常照常抛给外层处理。"""
        self.close()
