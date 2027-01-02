"""检查当前 Windows 会话、活动桌面、系统时钟和任务期间的 F9。"""
import ctypes as ct
from ctypes import wintypes as wt
import os
import threading
import time
from functools import lru_cache

# 一秒无采样时，暂停输入并检查本轮急停监听。时钟回退和休眠仍需停止。
SLEEP_DRIFT_MS=100
MAX_GAP_MS=1000
# 只在没有按住或托管按键时等待原监听恢复，沿用公共补查期限。
IDLE_RESYNC_MS=30000
# WTS_INFO_CLASS.WTSSessionInfoEx、WTS_CURRENT_SESSION 及 WTSActive 的 SDK 数值。
WTS_INFO_EX=25
CURRENT=0xffffffff
ACTIVE=0
UNLOCKED=1


# 只在便携启动器启动的界面进程中保留一个只读等待句柄，随进程一同释放。
_launcher=None
_launcher_events=None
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
    global _launcher,_launcher_events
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
        # 只在绑定时加载等待接口，临按短锁内不触发模块加载。
        import win32event
        _launcher_events=win32event
        _launcher=link
        if not launcher_alive():
            raise RuntimeError("启动器已退出")
    except Exception as exc:
        raise RuntimeError("无法核实启动器，已停止") from exc


def launcher_alive():
    """核实本机原启动器与已绑定的分身本地看护。"""
    if desk is not None and not desk.alive():
        return False
    return _launcher_running()


def display_connected():
    """界面刷新只检查启动器与独立监听。此状态不授予接单、切窗、按键或新执行段权限。"""
    lease=desk
    return _launcher_running() if lease is None else still_listening(lease)


def launcher_alive_now(lease,*,evidence=None):
    """即时核对原启动器、原分身绑定和本地执行段。松键锁内不得等待或访问主端。"""
    if desk is not lease:
        cause="原分身绑定已变化"
    elif not _launcher_running():
        cause="启动器退出或句柄检查失败"
    elif lease is not None and lease.alive_now(evidence=evidence) is not True:
        return False
    elif desk is not lease:
        cause="检查期间分身绑定已变化"
    else:
        return True
    if evidence is not None:
        evidence.append((cause,None,None,False))
    return False


def still_listening(lease):
    """确认原分身仍在本地独占 F9 且父包尚在。此检查本身不授予输入。"""
    return (lease is not None and desk is lease and lease.listening()
            and _launcher_running() and desk is lease)


def _launcher_running():
    """仅零超时核实当前进程的原便携启动器句柄。"""
    if _launcher is None:
        return True
    try:
        return _launcher_events.WaitForSingleObject(_launcher,0)==_launcher_events.WAIT_TIMEOUT
    except Exception:
        return False


class ReviewOutsideClock(Exception):
    """退出计时锁，先处理已到达的热键和切窗消息，再发布本轮采样。"""


class Clock:
    """比较累计开机时间与不含睡眠的工作时间，首次异常在本轮锁存。"""

    def __init__(self):
        """创建空基准。新任务重新采样，不继承上次唤醒前的输入资格。"""
        self.prior=None
        self.offset=None
        self.problem=None
        self.peak_ms=0
        self.rejected=0
        self.max_span_ms=0
        self.clock_back=False
        self.lock=threading.Lock()

    def feed(self,uptime=None,working=None,*,idle_check=None):
        """无参数时在同一把锁内完成采样和判定，避免两线程交错倒序。启动看护可传现成的毫秒读数。"""
        with self.lock:
            if self.problem:
                return self.problem
            if uptime is None and working is None:
                uptime,working=counters(self)
            if self.prior is not None:
                elapsed=uptime-self.prior[0]
                if elapsed>self.peak_ms:
                    self.peak_ms=elapsed
                if elapsed<0 or working<self.prior[1]:
                    self.clock_back=True
                    self.problem="watchdog"
                elif abs((uptime-working)-self.offset)>SLEEP_DRIFT_MS:
                    self.problem="sleep"
                elif elapsed>MAX_GAP_MS:
                    # 只在双时钟连续时允许空手补查，不能把休眠或倒退当成普通调度延迟。
                    if elapsed>IDLE_RESYNC_MS or idle_check is None or not idle_check(elapsed):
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
    library=ct.WinDLL(name,use_last_error=True)
    if name=="user32":
        library.OpenInputDesktop.restype=library.GetThreadDesktop.restype=wt.HANDLE
    return library


@lru_cache(maxsize=1)
def _clock_readers():
    """仅对两项无等待的计数读取保留 GIL。消息、会话及其他系统调用仍可让出执行权。"""
    # x64 统一调用约定。两次读开机计数之间避免因 WinDLL 反复释放、重取 GIL 被识图线程挤占。
    kernel=ct.PyDLL("kernel32") if ct.sizeof(ct.c_void_p)==8 else _system("kernel32")
    tick=kernel.GetTickCount64
    tick.argtypes=()
    tick.restype=ct.c_uint64
    query=kernel.QueryUnbiasedInterruptTime
    query.argtypes=(ct.POINTER(ct.c_uint64),)
    query.restype=wt.BOOL
    return tick,query


class ProbeError(OSError):
    """系统查询失败只提供固定分类，诊断不读取异常原文或系统返回内容。"""
    labels={"work":"无法核实系统工作时间","pair":"连续三次未取得同步工作时钟",
            "session":"无法核实当前会话","length":"系统会话数据长度异常","level":"不支持的会话格式"}

    def __init__(self,code):
        self.code=code
        super().__init__(self.labels[code])


def counters(clock=None):
    """用开机时钟包住工作时钟采样，返回同一时刻的两种毫秒数。"""
    tick,query=_clock_readers()
    work=ct.c_uint64()
    pointer=ct.byref(work)
    # 识别线程占用处理器时，两次系统调用之间可能被抢占。超过两个系统刻度的样本
    # 不参与休眠判断。重取不会更新旧基线，真实休眠仍会在下一个完整样本上被发现。
    for _ in range(3):
        start=tick()
        if not query(pointer):
            raise ProbeError("work")
        end=tick()
        span=end-start
        if clock is not None and abs(span)>clock.max_span_ms:
            clock.max_span_ms=abs(span)
        if 0<=span<=32:
            return (start+end)//2,work.value//10000
        if clock is not None:
            clock.rejected+=1
    raise ProbeError("pair")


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
        raise ProbeError("session")
    try:
        # 本包限定 x64。WTSINFOEXW 的 Level 后有 4 字节对齐，随后为会话 ID、状态和标志。
        if ct.sizeof(ct.c_void_p)!=8 or not pointer.value or length.value<20:
            raise ProbeError("length")
        header=ct.cast(pointer,ct.POINTER(ct.c_uint32))
        if header[0]!=1:
            raise ProbeError("level")
        return header[3],header[4]
    finally:
        wts.WTSFreeMemory(pointer)


def unlocked():
    """只比较输入桌面和线程桌面，不切换、不记录名称。锁屏、远程断开和查询失败均禁止输入。"""
    user=_system("user32")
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


class HotkeyRegistrationError(RuntimeError):
    """只保留系统返回的错误号，区分 F9 已被占用和其他注册失败。"""

    def __init__(self,code):
        self.code=code
        super().__init__(f"无法注册 F9（Windows {code}）")


def _register(user):
    """为调用线程建立消息队列，独占登记 F9。其他程序已占用时拒绝启动，不撤销他人的注册。"""
    user.PeekMessageW(ct.byref(wt.MSG()),None,0,0,0)
    if desk is not None:
        # 分身已由常驻的本地监听线程独占 F9。必须健康，不能重复注册或降级成普通轮询。
        desk.check()
        return
    ct.set_last_error(0)
    if not user.RegisterHotKey(None,_F9_ID,_NO_REPEAT,_F9):
        raise HotkeyRegistrationError(ct.get_last_error())


def mark_f9(stop):
    """把真正的热键来源记在本轮共享事件上。只置位，切换窗口和执行段均不得清除。"""
    stop._maid49_f9=True
    stop.set()
    if desk is not None:
        desk.cancel("子桌面 F9")


def mark_lease_stopped(stop,lease):
    """热键、任务和子端界面按本地看护首因标记。本人停止和正常收尾仍是原来的取消。"""
    if lease is not None and lease.f9_requested:
        mark_f9(stop)
        return
    if not stop.is_set() and lease is not None and lease.reason not in (
            "主桌面已停止","子端请求停止","子端停止","查看器备用停止","子桌面 F9"):
        stop._maid49_entry_lost=True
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

    def running(self):
        """短时调度延迟和线程退出分开判断。仅有线程存活不授予输入。"""
        return (self._ready.is_set() and self._error is None and not self._done.is_set()
                and self._thread.is_alive())

    def _healthy(self):
        """最近一秒内处理过本轮急停消息才算正常。"""
        return self.running() and time.monotonic()-self._pulse<=MAX_GAP_MS/1000

    def _run(self):
        """仅本线程操作自己的热键与消息队列。即使工作线程在识别或交接中，也能锁存短按。"""
        global _owner
        try:
            user=_system("user32")
            lease=desk
            _register(user)
            try:
                while True:
                    _pump(user,self.stop,owns=True)
                    # 先锁存真实 F9。分身短按也可能已被本地监听线程接收，不能记成普通取消。
                    if user.GetAsyncKeyState(_F9)&0x8001:
                        mark_f9(self.stop)
                    # 整轮急停只查原分身的本地监听。执行段间不发键，具体输入另核本段许可。
                    if not self.stop.is_set() and (lease is not desk or lease is not None and not lease.listening()):
                        mark_lease_stopped(self.stop,lease)
                    self._pulse=time.monotonic()
                    if not self._ready.is_set():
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
            if isinstance(self._error,HotkeyRegistrationError):
                raise self._error
            message="急停看护退出或 F9 注销未确认" if self._pulse else "无法注册 F9 或启动急停看护"
            raise RuntimeError(message) from self._error


def idle_monitor(watch):
    """前台和分身共用原来的急停监听。分身另外核实自己的本地连接。"""
    hot=watch.emergency
    lease=watch.lease
    if watch.done.is_set() or watch.stop.is_set():
        return False
    if hot is not None and (hot.stop is not watch.stop or not hot.running()):
        return False
    if lease is not None:
        return still_listening(lease)
    return hot is not None and hot is _owner and launcher_alive_now(None)


def wait_idle_update(watch,owner,deadline):
    """空手时才等待本地监听恢复。看护线程只等急停线程，业务线程要等两者。绝不重置脉冲或时钟。"""
    stop,lease,hot=watch.stop,watch.lease,watch.emergency
    probe=_system("user32")
    if (lease is not None and lease.f9_requested or probe.GetAsyncKeyState(_F9)&0x8001):
        if not getattr(stop,"_maid49_f9",False):
            mark_f9(stop)
        return 0,"F9 已生效"
    if stop.is_set() or watch.done.is_set():
        return 0,"原任务已停止"
    if owner is not watch and (hot is None or owner is not hot):
        return 0,"非本轮看护"
    start=time.monotonic()
    first=watch.pulse
    urgent=hot._pulse if hot is not None else None
    if not first or hot is not None and not urgent:
        return 0,"尚无本地采样"
    oldest=min(first,urgent) if urgent else first
    # 监控线程独立守住急停，直到执行线程通知收尾。只有业务线程负责报告原任务截止。
    limit=oldest+IDLE_RESYNC_MS/1000
    until=min(deadline,limit) if owner is watch else limit
    gap=0
    while True:
        if (lease is not None and lease.f9_requested) or probe.GetAsyncKeyState(_F9)&0x8001:
            if not getattr(stop,"_maid49_f9",False):
                mark_f9(stop)
            reason="F9 已生效"
            break
        if stop.is_set() or watch.done.is_set():
            reason="原任务已停止"
            break
        if not launcher_alive_now(lease):
            mark_lease_stopped(stop,lease)
            reason="原入口或分身连接已撤销"
            break
        if not watch.thread or not watch.thread.is_alive():
            reason="输入看护已退出"
            break
        if not watch._idle_desk():
            reason="当前不满足空手补查条件"
            break
        now=time.monotonic()
        if now>=until:
            if owner is watch and deadline<=limit:
                gap=None
                reason="原业务期限已到"
            else:
                reason="空手补查超时"
            break
        # 调度回来后核实真实脉冲，不因错过某一次短轮询就停掉已健康的线程。
        if ((owner is not watch or now-watch.pulse<=MAX_GAP_MS/1000)
                and (hot is None or hot._healthy())):
            gap=max(1,round((now-oldest)*1000))
            reason="本轮空手补查已恢复"
            break
        stop.wait(min(.015,until-now))  # 沿用本地急停 15 毫秒轮询，主界面不参与。
    end=time.monotonic()
    def age(now,stamp):
        return str(max(0,round((now-stamp)*1000))) if stamp else "未启用"
    status=(f"{reason} · 输入监视 {age(start,first)}→{age(end,watch.pulse)} 毫秒"
            f" · 整轮急停 {age(start,urgent)}→{age(end,hot._pulse if hot else None)} 毫秒"
            f" · 实等 {round((end-start)*1000)} 毫秒")
    return gap,status


class EmergencyUnavailable(RuntimeError):
    """原热键监视退出或未在空手补查中恢复。"""


class Hotkey:
    """每段独自监听前台变化。同一轮复用外层急停线程，命令行单独运行时仍自行登记 F9。"""

    def __init__(self,changed,*,stop=None):
        """changed 接收前台句柄。只有 stop 与外层为同一事件，才允许复用正在运行的看护。"""
        self.changed=changed
        self.stop=stop
        self.owner=None
        self.hook=None
        self.callback=None
        self.callback_error=None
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
            """原生回调不能向 Python 调用者直接抛错。先撤销输入，再由消息线程报告首错。"""
            if self.callback_error is not None:
                return
            try:
                self.changed(hwnd or 0)
            except BaseException as error:
                self.callback_error=error
                if self.stop is not None and not self.stop.is_set():
                    self.stop._maid49_focus_fault=True
                    self.stop.set()
        self.callback=signature(notify)
        user.SetWinEventHook.restype=wt.HANDLE
        # EVENT_SYSTEM_FOREGROUND = 3，WINEVENT_OUTOFCONTEXT = 0。系统在本线程分发，无游戏内代码。
        self.hook=user.SetWinEventHook(3,3,None,self.callback,0,0,0)
        if not self.hook:
            raise RuntimeError("无法登记前台切换通知")

    def _check_callback(self):
        error=self.callback_error
        if error is not None:
            self.callback_error=None
            raise RuntimeError("前台通知处理异常，已停止输入") from error

    def pressed(self,*,check_lease=True,refresh=None,closing=None):
        """先处理前台及 F9。输入看护在 _sample 核本地许可，同一轮无需再查一次。"""
        local=_pump(self.user,self.stop,owns=self.registered)
        self._check_callback()
        if check_lease and desk is not None and not desk.alive():
            pressed=desk.f9_requested
            if self.stop is not None:
                mark_lease_stopped(self.stop,desk)
            return pressed
        if self.owner is None:
            return local
        if self.owner.pressed:
            return True
        if not self.owner._healthy():
            if not (refresh and refresh(self.owner)):
                if self.stop.is_set() or closing is not None and closing.is_set():
                    return self.owner.pressed
                raise EmergencyUnavailable("整轮急停看护已失效")
            # 仅在前台通知的登记线程分发等待期间的失焦和急停，先于本次采样对外生效。
            _pump(self.user,self.stop,owns=self.registered)
            self._check_callback()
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
                self._check_callback()
        except BaseException:
            # 子线程的异常不会自动转给调用方。先阻断下一段，原线程仍收到详细清理失败。
            if desk is not None:
                desk.unsafe=True
                desk.cancel("分身焦点看护退出未确认")
            if self.stop is not None:
                self.stop.set()
            raise
