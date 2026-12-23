"""检查当前 Windows 会话、活动桌面、系统时钟和任务期间的 F9。"""
import ctypes as ct
from ctypes import wintypes as wt
import os
import threading
import time
from functools import lru_cache

# Windows 计数器通常有 10 至 16 毫秒量化误差，预留约 6 个刻度。看护间断一秒即失效。
SLEEP_DRIFT_MS=100
MAX_GAP_MS=1000
# WTS_INFO_CLASS.WTSSessionInfoEx、WTS_CURRENT_SESSION 及 WTSActive 的 SDK 数值。
WTS_INFO_EX=25
CURRENT=0xffffffff
ACTIVE=0
UNLOCKED=1


# 只在便携启动器启动的界面进程中保留一个只读等待句柄，随进程一同释放。
_launcher=None
# 只有经过便携入口、管理员权限、主端路径和实名管道核对的分身才设置此引用。
# 一旦绑定永不降级。撤销后必须由本人重新从主桌面发起。
desk=None


def portable():
    """判断是否由本包的便携入口启动，源码运行没有跨桌面投递能力。"""
    return _launcher is not None and launcher_alive()


def creation_time(handle):
    """用已打开的 Windows 进程句柄读创建时刻，返回自系统文件时间纪元起的 100 纳秒数。"""
    times=(ct.c_ulonglong*4)()
    if not _system("kernel32").GetProcessTimes(ct.c_void_p(int(handle)),*(ct.byref(times,i*8) for i in range(4))):
        raise OSError("无法确认进程创建时刻")
    return times[0]


def bind_launcher():
    """只绑定实际创建本窗口的便携入口，不向后续进程传递标志。源码直启不绑定调用方终端。"""
    import win32api
    import win32con as wc
    global _launcher
    raw=os.environ.pop("MAID49_LAUNCHER_PID",None)
    if raw is None:
        return
    pid=os.getppid()
    if _launcher is not None or pid<=0 or raw!=str(pid):
        raise RuntimeError("无法核对启动器身份，未开放操作")
    try:
        link=win32api.OpenProcess(wc.SYNCHRONIZE|wc.PROCESS_QUERY_LIMITED_INFORMATION,False,pid)
        # 启动初期原父进程退出且进程号恰被复用时，新进程一定晚于当前助手。
        if creation_time(link)>creation_time(win32api.GetCurrentProcess()):
            raise RuntimeError("启动器进程已变化")
        _launcher=link
        if not launcher_alive():
            raise RuntimeError("启动器已退出")
    except Exception as exc:
        raise RuntimeError("无法核实启动器，已停止") from exc


def launcher_alive():
    """核实实际启动器仍在运行。已接入的子端还须持续持有这一轮的主端许可。"""
    if desk is not None and not desk.alive():
        return False
    if _launcher is None:
        return True
    import win32event
    try:
        return win32event.WaitForSingleObject(_launcher,0)==win32event.WAIT_TIMEOUT
    except Exception:
        return False


class Clock:
    """比较累计开机时间与不含睡眠的工作时间，首次异常在本轮锁存。"""

    def __init__(self):
        """创建空基准。新任务重新采样，不继承上次唤醒前的输入资格。"""
        self.prior=None
        self.offset=None
        self.problem=None
        self.lock=threading.Lock()

    def feed(self,uptime,working):
        """输入两个以毫秒为单位的系统读数，返回停机代号或空值。"""
        with self.lock:
            if self.problem:
                return self.problem
            if self.prior is not None:
                elapsed=uptime-self.prior[0]
                if elapsed<0 or working<self.prior[1]:
                    self.problem="watchdog"
                elif abs((uptime-working)-self.offset)>SLEEP_DRIFT_MS:
                    self.problem="sleep"
                elif elapsed>MAX_GAP_MS:
                    self.problem="watchdog"
            else:
                self.offset=uptime-working
            self.prior=(uptime,working)
            return self.problem


@lru_cache(maxsize=3)
def _system(name):
    """按固定系统组件名复用三个接口实例，避免每次看护轮询都重新加载系统库。"""
    if name not in ("kernel32","wtsapi32","user32"):
        raise ValueError("未登记的系统组件")
    return ct.WinDLL(name,use_last_error=True)


def counters():
    """用开机时钟包住工作时钟采样，返回同一时刻的两种毫秒数。"""
    kernel=_system("kernel32")
    kernel.GetTickCount64.restype=ct.c_uint64
    work=ct.c_uint64()
    # 识别线程占用处理器时，两次系统调用之间可能被抢占。超过两个系统刻度的样本
    # 不参与休眠判断。重取不会更新旧基线，真实休眠仍会在下一个完整样本上被发现。
    for _ in range(3):
        start=kernel.GetTickCount64()
        if not kernel.QueryUnbiasedInterruptTime(ct.byref(work)):
            raise OSError("无法核实系统工作时间")
        end=kernel.GetTickCount64()
        if 0<=end-start<=32:
            return (start+end)//2,work.value//10000
    raise OSError("连续三次未取得同步工作时钟")


def interactive(state,flags,thread_name,input_name):
    """仅接受已连接、已解锁、当前线程与输入桌面名称一致的会话。"""
    return (type(state) is int and state==ACTIVE and type(flags) is int and flags==UNLOCKED
            and type(thread_name) is str and bool(thread_name) and thread_name==input_name)


def _session():
    """读取当前会话的连接和锁定标志，不读取用户名、终端名称或其他会话。"""
    wts=_system("wtsapi32")
    pointer=ct.c_void_p()
    length=wt.DWORD()
    if not wts.WTSQuerySessionInformationW(None,wt.DWORD(CURRENT),WTS_INFO_EX,ct.byref(pointer),ct.byref(length)):
        raise OSError("无法核实当前会话")
    try:
        # 本包限定 x64。WTSINFOEXW 的 Level 后有 4 字节对齐，随后为会话 ID、状态和标志。
        if ct.sizeof(ct.c_void_p)!=8 or not pointer.value or length.value<20:
            raise OSError("系统会话数据长度异常")
        header=ct.cast(pointer,ct.POINTER(ct.c_uint32))
        if header[0]!=1:
            raise OSError("不支持的会话格式")
        return header[3],header[4]
    finally:
        wts.WTSFreeMemory(pointer)


def unlocked():
    """只比较输入桌面和线程桌面，不切换、不记录名称。锁屏、远程断开和查询失败均禁止输入。"""
    user=_system("user32")
    user.OpenInputDesktop.restype=wt.HANDLE
    user.GetThreadDesktop.restype=wt.HANDLE
    handle=user.OpenInputDesktop(0,False,1)  # DESKTOP_READOBJECTS，不要求切换桌面的权限。
    if not handle:
        return False
    def name(desktop):
        """通过 UOI_NAME 取临时名称，缓冲不足返回空，不保存任何桌面标识。"""
        buf=ct.create_unicode_buffer(256)
        used=wt.DWORD()
        if not desktop or not user.GetUserObjectInformationW(wt.HANDLE(desktop),2,buf,ct.sizeof(buf),ct.byref(used)):
            return None
        return buf.value
    try:
        own=user.GetThreadDesktop(ct.windll.kernel32.GetCurrentThreadId())
        return interactive(*_session(),name(own),name(handle))
    finally:
        user.CloseDesktop(wt.HANDLE(handle))


# Windows 快捷键编号只在本线程有效。0x78 是 F9，0x4000 禁止长按重复投递。
_F9_ID=0x490
_F9=0x78
_NO_REPEAT=0x4000
_owner_lock=threading.Lock()
_owner=None


def emergency_ready(stop):
    """确认这次前台任务仍持有原急停线程，不能借其他任务的 F9 看护实施残留处理。"""
    with _owner_lock:
        return bool(_owner is not None and _owner.stop is stop and not stop.is_set() and _owner._healthy())


def _register(user):
    """为调用线程建立消息队列，独占登记 F9。其他程序已占用时拒绝启动，不撤销他人的注册。"""
    user.PeekMessageW(ct.byref(wt.MSG()),None,0,0,0)
    if desk is not None:
        # 分身已由常驻的本轮管道线程独占 F9。必须健康，不能重复注册或降级成普通轮询。
        desk.check()
        return
    if not user.RegisterHotKey(None,_F9_ID,_NO_REPEAT,_F9):
        raise RuntimeError("无法注册 F9")


def mark_f9(stop):
    """把真正的热键来源记在本轮共享事件上。只置位，切换窗口和执行段均不得清除。"""
    stop._maid49_f9=True
    if desk is not None:
        desk.cancel("子桌面 F9")
    stop.set()


def _pump(user,stop,*,owns):
    """只处理当前线程的通知，返回是否收到本线程登记的 F9。异常退出和消息堆积另报监视故障。"""
    msg=wt.MSG()
    pressed=False
    # 一次最多分发 64 条。WM_QUIT 不是玩家按下 F9，不能用急停提示掩盖看护线程异常。
    for _ in range(64):
        if not user.PeekMessageW(ct.byref(msg),None,0,0,1):
            return pressed
        if msg.message==0x0012:
            raise RuntimeError("输入监视收到退出消息")
        if owns and msg.message==0x0312 and msg.wParam==_F9_ID:
            pressed=True
            if stop is not None:
                mark_f9(stop)
            continue
        user.TranslateMessage(ct.byref(msg))
        user.DispatchMessageW(ct.byref(msg))
    raise RuntimeError("输入监视消息积压")


def _unregister(user,stop):
    """在登记线程先停止接收新热键，再排空已经投递的短按。任何注销故障都要报告。"""
    if desk is not None:
        _pump(user,stop,owns=False)
        return
    removed=user.UnregisterHotKey(None,_F9_ID)
    _pump(user,stop,owns=True)
    if not removed:
        raise RuntimeError("未确认 F9 已注销")


class Emergency:
    """一轮任务独占一次 F9 注册，跨越登录、各执行段及重启等待。此线程不持有任何输入许可。"""

    def __init__(self,stop):
        """stop 必须是传给全部执行段的同一个停止事件。每次新任务另建实例，不重置旧事件。"""
        self.stop=stop
        self._ready=threading.Event()
        self._done=threading.Event()
        self._error=None
        self._pulse=0.
        self._thread=threading.Thread(target=self._run,name="整轮急停",daemon=True)

    @property
    def pressed(self):
        """只在本轮确实识别到 F9 时返回真，按钮取消、权限变化和看护故障不会伪装成按键。"""
        return bool(getattr(self.stop,"_maid49_f9",False))

    def start(self):
        """在第一项预检前调用，等到首轮消息和按键检查完成才返回。未就绪时不允许后续输入。"""
        global _owner
        with _owner_lock:
            if _owner is not None or self._done.is_set() or self.stop.is_set():
                raise RuntimeError("无法注册 F9，任务已停止或已有看护")
            _owner=self
            try:
                self._thread.start()
            except BaseException:
                _owner=None
                self.stop.set()
                raise
        # 沿用输入看护三秒启动上限。短按发生在初始化期间时，第一轮检查就会锁存停止。
        if not self._ready.wait(3.) or not self._healthy():
            self.stop.set()
            self.close()
            raise RuntimeError("无法注册 F9 或启动急停看护")
        if self.stop.is_set():
            self.close()
            raise RuntimeError("已按 F9 停止" if self.pressed else "已取消本轮任务")

    def _healthy(self):
        """核实本轮线程已就绪并在一秒看护时限内处理过消息。已撤销的看护不能被新执行段复用。"""
        return (self._ready.is_set() and self._error is None and not self._done.is_set()
                and self._thread.is_alive() and time.monotonic()-self._pulse<=MAX_GAP_MS/1000)

    def _run(self):
        """仅本线程操作自己的热键与消息队列。即使工作线程在识别或交接中，也能锁存短按。"""
        global _owner
        try:
            user=_system("user32")
            _register(user)
            try:
                while True:
                    _pump(user,self.stop,owns=True)
                    if desk is not None and not desk.alive():
                        self.stop.set()
                    # 兼顾按住修饰键和游戏捕获鼠标的情况。只读取 F9，保留各输入段原来的同步检查。
                    if user.GetAsyncKeyState(_F9)&0x8001:
                        mark_f9(self.stop)
                    self._pulse=time.monotonic()
                    self._ready.set()
                    # 沿用输入看护的 15 毫秒轮询周期。直到外层收尾才注销，中途绝不重置 stop。
                    if self._done.wait(.015):
                        break
            finally:
                _unregister(user,self.stop)
        except BaseException as exc:
            self._error=exc
            self.stop.set()
        finally:
            with _owner_lock:
                if _owner is self:
                    _owner=None
            self._ready.set()

    def close(self):
        """在所有执行段退出后调用，等待原线程确认注销和消息排空。重复调用不会再次注销。"""
        self._done.set()
        if self._thread.ident is None:
            return
        # 退出等待与游戏启动看护一致，给两秒回收线程。超时保持停止标记并禁止当作成功结束。
        self._thread.join(2.)
        if self._thread.is_alive() or self._error is not None:
            self.stop.set()
            if desk is not None:
                # 上层可能只显示原有的错误提示，跨桌面的释放回执仍须独立锁存失败。
                desk.unsafe=True
                desk.cancel("分身急停线程退出未确认")
            message="急停看护退出或 F9 注销未确认" if self._pulse else "无法注册 F9 或启动急停看护"
            raise RuntimeError(message) from self._error


class Hotkey:
    """每段独自监听前台变化。同一轮复用外层急停线程，命令行单独运行时仍自行登记 F9。"""

    def __init__(self,changed,*,stop=None):
        """changed 接收前台句柄。只有 stop 与外层为同一事件，才允许复用正在运行的看护。"""
        self.changed=changed
        self.stop=stop
        self.owner=None
        self.hook=None
        self.callback=None
        self.user=_system("user32")
        self.registered=False

    def open(self):
        """本段建立前台通知并核对整轮 F9，看护独立运行时自行注册。任一步失败均停止。"""
        user=self.user
        with _owner_lock:
            self.owner=_owner
        if self.owner is None:
            _register(user)
            self.registered=True
        else:
            if self.stop is not self.owner.stop or not self.owner._healthy() or self.stop.is_set():
                raise RuntimeError("无法复用本轮 F9 看护")
            # WinEvent 仍在本阶段的线程分发，外层不替它处理切窗、松键和前台复查。
            user.PeekMessageW(ct.byref(wt.MSG()),None,0,0,0)
        signature=ct.WINFUNCTYPE(None,wt.HANDLE,wt.DWORD,wt.HWND,wt.LONG,wt.LONG,wt.DWORD,wt.DWORD)
        def notify(hook,kind,hwnd,object_id,child,thread,tick):
            """只转交前台句柄，忽略其他窗口属性。回调异常按未知窗口停止。"""
            try:
                self.changed(hwnd or 0)
            except Exception:
                self.changed(0)
        self.callback=signature(notify)
        user.SetWinEventHook.restype=wt.HANDLE
        # EVENT_SYSTEM_FOREGROUND = 3，WINEVENT_OUTOFCONTEXT = 0。系统在本线程分发，无游戏内代码。
        self.hook=user.SetWinEventHook(3,3,None,self.callback,0,0,0)
        if not self.hook:
            raise RuntimeError("无法登记前台切换通知")

    def pressed(self):
        """处理本线程的前台通知，返回本轮 F9 状态。外层线程消失不能降级为仅轮询键态。"""
        local=_pump(self.user,self.stop,owns=self.registered)
        if desk is not None and not desk.alive():
            if self.stop is not None:
                self.stop.set()
            return desk.reason=="子桌面 F9"
        if self.owner is None:
            return local
        if not self.owner._healthy():
            raise RuntimeError("整轮急停看护已失效")
        return self.owner.pressed

    def close(self):
        """在原线程释放前台通知和 F9，应用闲置时不保留全局快捷键。"""
        try:
            try:
                if self.hook:
                    if not self.user.UnhookWinEvent(wt.HANDLE(self.hook)):
                        raise RuntimeError("前台监视注销未确认")
                    self.hook=None
            finally:
                if self.registered:
                    self.registered=False
                    _unregister(self.user,self.stop)
        except BaseException:
            # 子线程的异常不会自动转给调用方。先阻断下一段，原线程仍收到详细清理失败。
            if desk is not None:
                desk.unsafe=True
                desk.cancel("分身焦点看护退出未确认")
            if self.stop is not None:
                self.stop.set()
            raise
