"""同一便携包的分身连接。主端只投递查看器按钮，子端只能使用已经核实的本轮管道。"""
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import time

from modules.control import desktop
from modules.background import desk_lease
from modules.session.preflight import game_launcher
from modules.control import session_guard

# 入口、解释器和查看器摘要由同一构建过程取得。清单只用于识别拆包混用，不能代替来源信任。
_ROOT=Path(sys.executable).parent.parent
_VIEWER=_ROOT/"桌面分身.exe"
_INSTANCE=None
_ENTRY=None
reader_notice=""  # 本进程只接入一次。仅给两端展示预载结果，不保留异常对象或文件名。


class AlreadyRunning(RuntimeError):
    """本人手动打开同桌面已有的助手，只给出提示。未投递和握手失败仍须报告错误。"""


# 前四个按钮与 ATTACH 自动复位。其他为手动复位的状态，编号与 Afu.cs 一一对应。
(SHOW,BACK,STOP,EXIT,LINKED,ONLINE,BUSY,GAME,ATTENTION,UNSAFE,FRAME,ATTACH,JOINING,AVAILABLE,
 PARKED,REPORT,ISSUED,RECONNECT)=range(18)
# 第 18 项开始只传固定原因。标题、日志、异常原文和用户资料不会跨窗口读取。
REASON_BASE=18
# 与原生 Afu.Category 的 18 个位置对应，身份和事件通道与真实终态分别显示。
REASONS=("分身 F9","原查看器进程已退出","主页停止","原连接身份已失效","桌面锁定或切换","分身画面不可用或执行段状态异常",
         "授权桌面或登录状态已变化","任务通信中断","分身界面停止","子端看护终止","分身接入超时",
         "权限或身份未通过","连接未完成","执行端断开","查看连接结束","执行端已退出",
         "桌面未连接","分身接入异常")
ABORT=REASON_BASE+len(REASONS)
LOGIN_PENDING=ABORT+1
# 每单一次的新置底请求和本轮连续置底证明，分别对应查看器的自动和手动复位事件。
PREPARE_BACK=LOGIN_PENDING+1
PARK_RUN=PREPARE_BACK+1
# 仅查看器到本次主界面的自动复位请求。未列入快捷操作，不能从命令行直接注销。
ASK_LOGOFF=PARK_RUN+1
# 专用断开请求自动复位，查看器的独立释放证明保持到本进程收走。
LEAVE_FOR_LOGOFF=ASK_LOGOFF+1
LEFT_FOR_LOGOFF=LEAVE_FOR_LOGOFF+1
# 查看器已拒绝本次专用断开，自动复位后可继续正常轮询原任务。
LEAVE_DENIED=LEFT_FOR_LOGOFF+1
# 手动复位，只反映主界面有任务在途，不是执行许可或新的控制命令。
HOST_RUNNING=LEAVE_DENIED+1
# 前台切换只申请断开空闲查看器。两项都自动复位，不能与普通关窗或注销许可混用。
SWITCH_FRONT=HOST_RUNNING+1
SWITCH_DENIED=SWITCH_FRONT+1
REJOIN_FAILED=SWITCH_DENIED+1  # 独立的接回异常通知，只消费一次，不携带身份或任务。
# 与查看器 Afu 对齐。显式退出不附带会话号，进行中、已发送和确认注销三种结果分别保留。
EXIT_WITH_LOGOFF=REJOIN_FAILED+1
AUTO_CLOSING=EXIT_WITH_LOGOFF+1
AUTO_SENT=AUTO_CLOSING+1
AUTO_GONE=AUTO_SENT+1
EXIT_DECLINED=AUTO_GONE+1  # 只消费一次，必须有回执或确实撤回未消费事件才恢复接单。

# Windows 允许收到本人点击的前台程序把焦点交给指定的窗口。只传当前查看器的 PID，
# 不广播授权、不使用永久置顶，也不模拟按键。跨线程恢复最小化窗口由系统异步完成。
_allow_front=desk_lease._api(desk_lease._user,"AllowSetForegroundWindow",desk_lease.w.BOOL,desk_lease.w.DWORD)
# 两个会话各自在自己的桌面调用，参数为本端核实的窗口句柄，返回值只表示系统是否接受请求。
request_foreground=desk_lease._api(desk_lease._user,"SetForegroundWindow",desk_lease.w.BOOL,desk_lease.w.HWND)
_show_async=desk_lease._api(desk_lease._user,"ShowWindowAsync",desk_lease.w.BOOL,desk_lease.w.HWND,desk_lease.c.c_int)


def _verify(file,expected):
    """校验已用只读共享模式锁住的程序。错误包、残缺包与替换文件均拒绝跨会话启动。"""
    if hashlib.file_digest(file,"sha256").hexdigest()!=expected:
        raise RuntimeError("分身组件不配套，请将同一个完整候选包解压到新目录")


@contextmanager
def _bundle():
    """核对真实调用者、解释器、控制器和程序目录。只在原便携入口且由本人提升时才开放。"""
    if not session_guard.portable():
        raise RuntimeError("请从完整包的 49号女仆.exe 打开桌面分身")
    if desktop.elevated(os.getpid()) is not True:
        raise RuntimeError("请退出阿芙，右键 49号女仆.exe 选择「以管理员身份运行」")
    launcher=_ROOT/"49号女仆.exe"
    python=_ROOT/"运行环境"/"pythonw.exe"
    if (game_launcher._image(os.getppid())[0]!=launcher or Path(sys.executable)!=python
            or Path(__file__).parent!=_ROOT/"程序"/"modules"/"background"):
        raise RuntimeError("本次阿芙入口与便携目录不一致")
    desk_lease.require_here(os.getppid())
    with (game_launcher._locked(launcher,launcher.name) as entry,
          game_launcher._locked(python,python.name) as runtime,
          game_launcher._locked(_VIEWER,_VIEWER.name) as viewer,
          game_launcher._locked(_ROOT/"程序"/"分身校验.txt","分身校验.txt") as manifest):
        # 三个十六进制摘要分别占 64 字节并各带一个 LF，一个也不能多。
        checks=manifest.read(196)
        if len(checks)!=195 or checks[-1:]!=b"\n" or checks.count(b"\n")!=3:
            raise RuntimeError("缺少本批完整分身校验值")
        for file,expected in zip((entry,runtime,viewer),checks.decode("ascii").splitlines(),strict=True):
            _verify(file,expected)
        yield


_ACTIONS=("view","park","stop","exit","check","background","inspect","close")
_BUTTONS={}


def _action_name(action):
    """以当前解压目录区分可见主界面快捷操作。事件只能投递本版固定操作，不能携带数据。"""
    label=hashlib.sha256(str(_ROOT).casefold().encode("utf-8")).hexdigest()[:32]
    return "Local\\Maid49.Control."+label+"."+action


def login_options():
    """只打开同包系统登录设置。输入和保存交给 Windows 组件，Python 不接收凭据或账户名。"""
    with _bundle():
        if not desk_lease.is_console() or not session_guard.unlocked():
            raise RuntimeError("请回到本机主桌面后再设置自动登录")
        return subprocess.Popen([str(_VIEWER),"--login"],cwd=str(_ROOT),shell=False)


def activation():
    """分身的系统操作失败统一交主入口报告。只记录本地脱敏文字，禁止按已投递返回。"""
    try:
        return _activation()
    except Exception as exc:
        desk_lease.startup_error(exc)
        if isinstance(exc,RuntimeError):
            raise
        raise RuntimeError("分身快捷操作未确认送达，请检查本包入口和权限。") from exc


def _activation():
    """处理本次固定动作。只在同一权限、同一本地桌面复用已打开的主界面。"""
    global _ENTRY
    action=os.environ.pop("MAID49_DESK_ACTION","")
    delivery=os.environ.pop("MAID49_DESK_DELIVERY","")
    if _ENTRY is not None:
        raise RuntimeError("本次分身入口已经处理")
    if delivery:
        # 自动投递不能唤起已有实例或转成手动接入。先从进程环境收回，不传给后续子进程。
        if (not desk_lease.valid_delivery(delivery) or action or sys.argv[1:] or
                not session_guard.portable() or desk_lease.is_console() or desktop.elevated(os.getpid()) is not True):
            raise RuntimeError("本次分身投递的来源、入口或桌面不符")
        _ENTRY=(delivery,False)
        return ""
    if not action:
        _ENTRY=(None,False)
        # 在子桌面再次打开同目录的管理员入口，只请求显示已有阿芙，绝不申请第二个执行段。
        if session_guard.portable() and not desk_lease.is_console() and desktop.elevated(os.getpid()) is True:
            try:
                event=desktop.win32event.OpenEvent(2,False,_action_name("child-show"))
            except desktop.pywintypes.error as exc:
                if exc.winerror!=2:
                    raise RuntimeError("未能核实本桌面的原阿芙窗口") from exc
            else:
                try:
                    desktop.win32event.SetEvent(event)
                finally:
                    event.Close()
                return None
        return ""
    if not session_guard.portable() or not desk_lease.is_console() or desktop.elevated(os.getpid()) is not True:
        raise RuntimeError("请在主桌面以管理员身份运行本包的分身快捷操作")
    if action=="--login-background":
        # 此独立快捷入口没有 Tk 消息循环，也不持有任务或输入许可。只等本人打开的设置进程退出。
        # 主界面按钮仍由 Host._login_result 异步回读，不在界面线程等待。
        process=login_options()
        try:
            code=process.wait()
        except Exception as exc:
            desk_lease.startup_error(exc)
        else:
            if code==0:
                return None
            desk_lease.startup_error(RuntimeError("分身登录设置未确认"))
        # 与 main.EXIT_DESK_NOTICE 同步。设置窗自行显示状态，不再弹第二个迟到的无主提示。
        raise SystemExit(79)
    active={"--"+key+"-background":key for key in _ACTIONS if key!="background"}
    active.update({"--background":"background","--resume-background":"background","--resume-inspect":"inspect"})
    if action not in active:
        raise RuntimeError("不支持的分身操作")
    try:
        # EVENT_MODIFY_STATE。只唤起同目录中已由管理员入口登记的那项按钮。
        handle=desktop.win32event.OpenEvent(2,False,_action_name(active[action]))
    except desktop.pywintypes.error as exc:
        if exc.winerror==2 and (active[action]=="background" or action=="--resume-inspect"):
            _ENTRY=(None,True)
            return action
        raise RuntimeError("本包的后台主界面尚未打开，未发送操作") from exc
    try:
        desktop.win32event.SetEvent(handle)
    finally:
        handle.Close()
    return None


def shortcuts(started):
    """登记本包主端按钮。退出操作只对以后台快捷入口专门打开的实例有效，保护平时编辑的计划。"""
    if not session_guard.portable() or desktop.elevated(os.getpid()) is not True:
        return
    for key in _ACTIONS:
        if key in ("exit","close") and not started:
            continue
        event=desktop.win32event.CreateEvent(None,False,False,_action_name(key))
        if desktop.win32api.GetLastError()==183:
            event.Close()
            raise RuntimeError("分身按钮已被占用，请检查旧包")
        _BUTTONS[key]=event


def local_button():
    """在分身登记本包的本地显示事件。已有同名对象时不接管，仍可通过原查看器按钮显示。"""
    event=desktop.win32event.CreateEvent(None,False,False,_action_name("child-show"))
    if desktop.win32api.GetLastError()==183:
        event.Close()
        return None
    return event


def requested(*,stop_errors=None):
    """取本帧最多一项操作。停止和退出优先，同时出现时废弃启动请求。"""
    selected=error=None
    for key in ("stop","exit","view","park","inspect","close","check","background"):
        event=_BUTTONS.get(key)
        if event is None:
            continue
        try:
            result=desktop.win32event.WaitForSingleObject(event,0)
            if result not in (desktop.win32event.WAIT_OBJECT_0,desktop.win32event.WAIT_TIMEOUT):
                raise RuntimeError("分身快捷操作状态未核实")
            if result==desktop.win32event.WAIT_OBJECT_0 and selected is None:
                selected=key
        except Exception as exc:
            if error is None:
                error=exc
    if error is not None:
        # 已消费的停止不能因另一个按钮异常而丢失。其余请求一律不留待下次执行。
        if selected!="stop":
            raise error
        # 原端尚待松键。将首错交本轮调用者，停机后再经公共层落盘。
        if stop_errors is not None:
            stop_errors.append(error)
        else:
            desk_lease.startup_error(error)
    return selected


def attach():
    """仅手动打开已有实例属于正常提示。系统调用或本轮许可失败必须保留失败状态。"""
    try:
        return _attach()
    except AlreadyRunning:
        raise
    except Exception as exc:
        desk_lease.startup_error(exc)
        if isinstance(exc,RuntimeError):
            raise
        raise RuntimeError("无法核实本桌面的助手入口，未取得运行许可。") from exc


def _attach():
    """图形入口只在实际控制台外握手。每个会话仅开一份本候选，投错会话也不能变成第二个主端。"""
    global _INSTANCE,_ENTRY,reader_notice
    entry,_ENTRY=_ENTRY,None
    if entry is None:
        raise RuntimeError("本次分身入口无效或已撤销")
    delivery,shortcut=entry
    if delivery and (desk_lease.is_console() or not session_guard.portable()):
        raise RuntimeError("本次投递不属于当前分身桌面")
    if shortcut and not desk_lease.is_console():
        raise RuntimeError("分身快捷操作只能从主桌面接入")
    if session_guard.portable():
        _INSTANCE=desktop.win32event.CreateMutex(None,False,r"Local\Maid49.Desktop.Gui.2")
        if desktop.win32api.GetLastError()==183:  # ERROR_ALREADY_EXISTS
            if delivery or shortcut:
                raise RuntimeError("本次分身请求未送达，原助手不受影响")
            raise AlreadyRunning("本桌面已打开阿芙，请在任务栏查看原窗口")
    if desk_lease.is_console():
        if delivery:
            raise RuntimeError("本次分身投递不能转为主桌面入口")
        try:
            return _find_home()
        except (OSError,RuntimeError,ValueError,desktop.pywintypes.error) as exc:
            raise RuntimeError("未能接回已有分身。请用同一目录的管理员入口重新打开，原分身不会被停止。") from exc
    try:
        with _bundle():
            # 首次识别会加载推理运行库，提前到握手前以加快分身首读。
            from modules.control.vision import vision
            try:
                vision.reader()
            except (desktop.Stopped,desk_lease.Stopped):
                raise
            except Exception as error:
                # 预载仅为减少首读耗时。版本、窗口等查询不需要识字，不能把模型异常报成握手失败。
                # 全部小框经公共 v6 主读。预载失败不跳过首次实际读字和原业务校验。
                desk_lease.startup_error(error)
                reader_notice="分身识字预载未完成，窗口和版本仍可核对。需要读字时将重新加载本包识别器。"
            session_guard.desk=desk_lease.DesktopLease(_VIEWER,own_f9=True,delivery=delivery,
                                                      request_entry=None if delivery else _direct_entry)
    except (OSError,RuntimeError,ValueError,desktop.pywintypes.error) as exc:
        raise RuntimeError("分身握手未通过。请在主桌面重新接入，同一包的两端都需要管理员权限。") from exc


class _Attached:
    """重新打开主页时仅持有已核实查看器的查询句柄，兼容启动对象的退出状态读取。"""

    def __init__(self,pid):
        """绑定内核所指进程，防止进程号复用。只要查询与等待权限，不持有终止权限。"""
        self.pid=pid
        self.returncode=None
        self.handle=desktop.win32api.OpenProcess(0x101000,False,pid)

    def poll(self):
        """非阻塞地检查原进程，确认退出后读取真实退出码供注销流程核实。"""
        if self.returncode is None and desktop.win32event.WaitForSingleObject(self.handle,0)==0:
            code=desk_lease.w.DWORD()
            get_code=desk_lease._api(desk_lease._kernel,"GetExitCodeProcess",desk_lease.w.BOOL,
                                     desk_lease.w.HANDLE,desk_lease._DWORDP)
            desk_lease._require(get_code(int(self.handle),desk_lease.c.byref(code)))
            self.returncode=code.value
        return self.returncode

    def close(self):
        """仅释放本主页的查询句柄，原查看器继续独立运行。"""
        self.handle.Close()


def _reply(pipe,size):
    """启动阶段只读固定字节数，最多等待两秒。先查可读长度，避免阻塞在对方不完整的答复上。"""
    win=desk_lease
    amount=win.w.DWORD()
    until=win._ticks()+2000
    failures=0
    due=0
    while win._ticks()<until:
        if win._key(win._F9)&0x8000:
            raise win.Stopped("分身 F9")
        if win._ticks()<due:
            time.sleep(.012)
            continue
        if not win._peek(pipe,None,0,None,win.c.byref(amount),None):
            # 请求已发。仅在未消费回执、同一句柄暂忙时重查长度，绝不重写握手字节。
            error=win.c.WinError(win.c.get_last_error())
            if not failures:
                win.startup_error(error)
            if error.winerror not in (21,121,170,231,1237,1460):
                raise error
            failures+=1
            due=win.read_due(failures,deadline=until)
            if due is None:
                raise error
            continue
        failures=0
        if amount.value==size:
            data=win.c.create_string_buffer(size)
            if not win._read(pipe,data,size,win.c.byref(amount),None):
                error=win.c.WinError(win.c.get_last_error())
                win.startup_error(error)
                raise error
            if amount.value==size:
                return data.raw
            break
        if amount.value>size:
            break
        time.sleep(.012)  # 只在创建窗口前的握手阶段等待，不占用任何游戏输入线程。
    error=RuntimeError("原分身未返回完整的接回确认")
    if not failures:
        win.startup_error(error)
    raise error


def _direct_entry(parent,user):
    """本人已在分身运行同包程序时，仅申请本进程的显示接入。不得取得主页事件或发送任务。"""
    win=desk_lease
    name=rf"\\.\pipe\Maid49.Rejoin.v1.{user}.{parent}"
    pipe=win.connect_existing(name)
    win._require(pipe!=win._INVALID)
    try:
        pid=win._verify_host(pipe,parent,_VIEWER.resolve(strict=True),user)
        if desktop.elevated(pid) is not True or not session_guard.unlocked():
            raise RuntimeError("无法确认本包查看器的权限或分身桌面")
        win._send(pipe,0x65)
        if _reply(pipe,1)!=b"\x66":
            raise RuntimeError("查看器暂未接受本次分身接入")
        win._send(pipe,0x67)
    finally:
        win._close(pipe)


def _find_home():
    """仅在本机控制台启动时定位原查看器。有不同包占用、权限不符或响应异常时不得另起执行端。"""
    win=desk_lease
    if not session_guard.portable():
        return None
    user=win._sid(win._process())
    session=win._console()
    name=rf"\\.\pipe\Maid49.Rejoin.v1.{user}.{session}"
    # 与子端共享原 2.2 秒期限，只补读还没送过接入请求的同名忙管道。
    pipe=win.connect_existing(name)
    if pipe==win._INVALID:
        if win.c.get_last_error()==2:
            return None  # 首次启动时没有独立查看器。
        raise win.c.WinError(win.c.get_last_error())
    try:
        with _bundle():
            pid=win._verify_host(pipe,session,_VIEWER.resolve(strict=True),user)
            if desktop.elevated(pid) is not True or not session_guard.unlocked():
                raise RuntimeError("无法确认原查看器的权限或桌面")
            return Viewer.rejoin(pipe,pid)
    finally:
        win._close(pipe)


class Viewer:
    """在主桌面发起或接回独立查看器。释放本端事件不影响查看器、分身和游戏。"""

    def __init__(self,boot,*,resume=None,assistant=False):
        """按本次明确点击区分完整启动和只开桌面。系统随机编号用于隔离相邻两次打开。"""
        self.events=[]
        self.process=None
        nonce=os.urandom(16).hex()
        self.nonce=nonce
        try:
            with _bundle():
                if not desk_lease.is_console() or not session_guard.unlocked():
                    raise RuntimeError("请回到本机主桌面再打开分身")
                for index in range(EXIT_DECLINED+1):
                    name=rf"Local\Maid49.Desk.{nonce}.{index}"
                    manual=index>=LINKED and index not in (ATTACH,ABORT,PREPARE_BACK,ASK_LOGOFF,LEAVE_FOR_LOGOFF,
                                                          LEAVE_DENIED,SWITCH_FRONT,SWITCH_DENIED,REJOIN_FAILED,EXIT_WITH_LOGOFF,EXIT_DECLINED)
                    event=desktop.win32event.CreateEvent(None,manual,False,name)
                    exists=desktop.win32api.GetLastError()==183
                    self.events.append(event)
                    if exists:
                        raise RuntimeError("本次分身控制事件发生冲突，请重新打开")
                # 调用固定程序，不经过外壳，不传游戏路径、账号、任务或消费参数。
                # 「打开分身」同时显示分身阿芙。「只开桌面」仍保留完全空闲的 Windows 桌面。
                mode="--maid" if boot else "--assistant" if assistant else "--view"
                if boot and resume is not None:
                    mode="--resume="+str(resume)
                self.process=subprocess.Popen([str(_VIEWER),mode,
                                               str(os.getpid()),nonce],cwd=str(_ROOT),shell=False)
        except BaseException:
            self.dispose()
            raise

    @classmethod
    def rejoin(cls,pipe,pid):
        """核实对端后索取原事件组。全部打开并由查看器确认后才向上层提供按钮，不发启动或继续命令。"""
        view=cls.__new__(cls)
        view.events=[]
        view.process=_Attached(pid)
        try:
            desk_lease._send(pipe,0x61)
            raw=_reply(pipe,32)
            if any(b not in b"0123456789abcdef" for b in raw):
                raise RuntimeError("原分身编号不完整")
            view.nonce=raw.decode("ascii")
            for index in range(EXIT_DECLINED+1):
                name=rf"Local\Maid49.Desk.{view.nonce}.{index}"
                # SYNCHRONIZE | EVENT_MODIFY_STATE，事件由原查看器持有，接回时禁止创建替代事件。
                view.events.append(desktop.win32event.OpenEvent(0x100002,False,name))
            desk_lease._send(pipe,0x62)
            if _reply(pipe,1)!=b"\x63" or view.process.poll() is not None:
                raise RuntimeError("原分身已退出或接回失败")
            desk_lease._send(pipe,0x64)
            return view
        except BaseException:
            view.dispose()
            raise

    def button(self,index):
        """只能发出本轮的查看、置底、停止或退出。返回时不假设对方已经执行成功。"""
        if index not in (SHOW,BACK,STOP,EXIT,ATTACH,ABORT,LEAVE_FOR_LOGOFF,SWITCH_FRONT,EXIT_WITH_LOGOFF):
            raise ValueError("未知分身按钮")
        desktop.win32event.SetEvent(self.events[index])

    def show_from(self,source,*,activate):
        """只在本人点击的主页仍在前台时移交焦点。已到前台返回真，尚需回读返回假，已切走返回空。"""
        process=self.process
        gui=desktop.gui
        if process is None or process.poll() is not None:
            return None
        pid=process.pid

        def belongs(hwnd):
            """仅识别本轮进程的可见无主窗，排除托盘、登录弹窗及其它程序。"""
            try:
                return (gui.IsWindowVisible(hwnd) and desktop.win32process.GetWindowThreadProcessId(hwnd)[1]==pid
                        and not gui.GetWindow(hwnd,desktop.wc.GW_OWNER)
                        and gui.GetWindowText(hwnd).startswith("桌面分身  ·  "))
            except desktop.pywintypes.error:
                # 枚举期间别的窗口可以关闭，跳过这个已消失的句柄。
                return False

        foreground=gui.GetForegroundWindow()
        if foreground and belongs(foreground) and not gui.IsIconic(foreground):
            return True
        if foreground!=source or not source or not gui.IsWindowEnabled(source):
            return None
        if not activate:
            return False
        found=[]

        def collect(hwnd,unused):
            """只记录同一查看器的顶层句柄，不读取或保存无关程序的窗口内容。"""
            if belongs(hwnd):
                found.append(hwnd)
            return True

        gui.EnumWindows(collect,None)
        if len(found)!=1:
            return False
        target=found[0]
        if (not gui.IsWindowEnabled(target) or not belongs(target) or process.poll() is not None
                or gui.GetForegroundWindow()!=source):
            return None
        # 在按钮回调里直接交接，同时让查看器的下一次界面刷新也能完成恢复。普通最大化窗口保持原状。
        _allow_front(pid)
        if gui.IsIconic(target):
            # 仅异步还原，不能在本人已经切走后由旧消息强制激活。
            _show_async(target,desktop.wc.SW_SHOWNOACTIVATE)
        if not gui.IsIconic(target) and gui.GetForegroundWindow()==source:
            request_foreground(target)
        # SetForegroundWindow 返回时对方可能还未处理激活消息，下一帧以实际前台句柄为准。
        return False

    def running(self,active):
        """同步主界面的在途状态，跨任务间隙保留关窗置底和禁止注销，收尾后撤回。"""
        mark=desktop.win32event.SetEvent if active else desktop.win32event.ResetEvent
        mark(self.events[HOST_RUNNING])
        if not active:
            # 同一界面线程不再为这单发接入或自动置底，不能把迟到的请求留给下一单。
            desktop.win32event.ResetEvent(self.events[ATTACH])
            desktop.win32event.ResetEvent(self.events[PREPARE_BACK])

    def prepare_back(self):
        """先撤下上一轮证明，再请本轮查看器置底。不重发任务或模拟按键。"""
        desktop.win32event.ResetEvent(self.events[PARK_RUN])
        desktop.win32event.SetEvent(self.events[PREPARE_BACK])

    def state(self,index):
        """不阻塞窗口线程，按 Windows 事件回读对应阶段。"""
        answer=desktop.win32event.WaitForSingleObject(self.events[index],0)
        if answer not in (desktop.win32event.WAIT_OBJECT_0,desktop.win32event.WAIT_TIMEOUT):
            raise RuntimeError("无法回读分身状态")
        return answer==desktop.win32event.WAIT_OBJECT_0

    def receipt(self):
        """同一份终态返回原因、提示、收尾是否异常和是否发过许可。确认收到后不能再读旧许可位。"""
        if not self.state(REPORT):
            return None
        matches=[reason for offset,reason in enumerate(REASONS) if self.state(REASON_BASE+offset)]
        issued,unsafe=self.state(ISSUED),self.state(UNSAFE)
        # 收回在途位和未消费的接入后再确认终态。下一次本人发起的新单才能重新置位。
        self.running(False)
        desktop.win32event.ResetEvent(self.events[REPORT])
        if len(matches)!=1:
            return "停止原因未确认","请在分身查看本轮收尾。",True,issued
        if unsafe:
            detail="收尾未确认，请核对键鼠或本次启动记录。" if issued else "本轮未发出执行许可，请核对启动和收尾记录。"
        else:
            detail="执行端已确认释放。" if issued else "本轮未发出执行许可。"
        return matches[0],detail,unsafe,issued

    def dispose(self):
        """仅关闭本次主页持有的本地句柄，重新打开后重新核对查看器身份。"""
        errors=[]
        events,self.events=self.events,[]
        for event in events:
            try:
                event.Close()
            except Exception as error:
                errors.append(error)
        if isinstance(self.process,_Attached):
            proc,self.process=self.process,None
            try:
                proc.close()
            except Exception as error:
                errors.append(error)
        if errors:
            raise ExceptionGroup("分身本端句柄回收未确认",errors)
