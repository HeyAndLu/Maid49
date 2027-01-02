"""白银之城专用桌面接口。只在用户选择执行后允许向已核实的前台客户区输入。"""
from modules.recovery import clicks, incidents, retrying, run_trace
import ctypes as ct
import os
import threading
import time
from contextlib import contextmanager,ExitStack
from dataclasses import dataclass

import win32api
import win32con as wc
import win32gui as gui
import win32process
import win32security
import win32event
import pywintypes

USER = ct.windll.user32
from modules.control.vision.pixel_space import physical_pixels
from modules.control.input_release import KEYS
from modules.control import session_guard
from modules.management.orchestration import task_timing
from modules.background import desk_lease

# 必须在创建第一个窗口前设置坐标模式，失败时只允许离线检查。
DPI_READY = physical_pixels()

import cv2
import numpy as np
from modules.control.vision import position
from PIL import ImageGrab
try:
    # 使用已安装的 MSS 仅截取屏幕中已确认的可见客户区，每次用完释放设备上下文。
    from mss import MSS
    from mss.exception import ScreenShotError
except ImportError:
    MSS=None
    ScreenShotError=OSError

# 所有页面逻辑都使用存档模板的客户区坐标。窗口边框不参与缩放。
SIZE = (position.WIDTH, position.HEIGHT)
# incidents 对 None 会尝试取当前业务帧。采集器自身无图时明确禁止关联上一张或回退后的图。
_NO_CAPTURE=object()
PROCESS = "silverpalaceclient-win64-shipping.exe"
# 按键白名单与释放进程共用同一份常量，不开放文本输入、剪贴板或任意后台窗口操作。
cv2.setNumThreads(2)


class Stopped(RuntimeError):
    """操作者要求立即停下，与识别失败分开报告。"""


class FocusLost(Stopped):
    """原游戏失焦且没有可用的局内暂停，终止这次执行。"""


class FocusChange(Exception):
    """通知红藤主循环放弃当前帧。它不是识别错误，普通重读和故障恢复不能吞掉它。"""


class WalkReleased(RuntimeError):
    """本次托管行走已撤回。只能由建立该笔登记的持键上下文核实结果。"""

    def __init__(self,token):
        super().__init__("方向键已收回，待原分身完成空手复核")
        self.token=token


class InputPending(Exception):
    """输入尚未发出，要求先退出按键托管锁，再等原窗口和人工按键恢复。"""


class RefreshInput(InputPending):
    """普通界面证据缺失或已改变。只供尚未进入系统发送的动作，须在托管锁外重取画面。"""


def note_focus_loss(ctx):
    """标记原窗口离开前台。看护先撤销输入，任务线程再恢复，绝不在通知线程里等待窗口。"""
    gate=vars(ctx).get("vine_focus")
    if gate is not None and not ctx.claim_attempted and not ctx.stop.is_set() and ctx._watch is not None:
        # 手动和自动续打都先撤销旧帧及持键。真正等候和可选的前台申请只在牌局线程内进行。
        ctx._watch.pause_focus()
        return True
    if ((vars(ctx).get("auto_focus") or vars(ctx).get("story_wait") is True or session_guard.desk is not None)
            and ctx.writable and type(ctx.game) is Game
            and not ctx.stop.is_set() and vars(ctx).get("_watch") is not None):
        ctx._watch.pause_focus()
        return True
    latch_stop(ctx,"focus_lost")
    return False


class Obscured(RuntimeError):
    """客户区被其他窗口遮挡或落在可见区域之外。不能再次请求切回，也不能继续按键。"""


# 只保留第一个触发原因，避免监视线程和输入检查同时打断时互相覆盖。
_STOP_LOCK=threading.Lock()
STOP_MESSAGES={"hotkey":"无法注册 F9 或前台通知，未启用输入","f9":"已按 F9 停止", "focus_lost":"游戏已失去焦点，已停止",
               "new_day":"已跨游戏日，旧任务已停止，请先核对已经发出的动作",
               "entry_lost":"便携启动器或原分身连接已失效，已停止","cancelled":"已按要求停止","sleep":"检测到休眠或唤醒，已停止",
               "locked":"检测到锁屏或输入桌面变化，已停止","watchdog":"输入监视中断，已停止",
               "release":"按键释放进程异常，已停止","build_changed":"客户端版本或身份变化，已停止",
               "manual_check":"出现更新或身份验证页面，请手动处理并核对上次操作，已停止",
               "occluded":"画面被遮挡，已停止","unknown":"本次按键、位置或授权与已核实的目标不符，未发送",
               "interference":"无法安全确认本次输入状态，已保留现场","permission":"无法确认输入权限，已停止"}
# 急停只说明已撤销后续输入许可。清理失败必须另外提醒，不能仅显示“已停止”。
RELEASE_WARNING="松键或看护退出未获确认，请立即检查键鼠状态。"


class ReleaseUnconfirmed(Stopped):
    """表示收尾失败，保留首次停机的固定代号。原异常仅留在异常链，不拼入玩家消息。"""

    def __init__(self,reason,*,pending=False):
        """仅接收已有停止代号和是否仍待核对，不保存回执、账号、异常原文或窗口信息。"""
        if session_guard.desk is not None:
            # 收尾失败不得通过后续重试改写成成功回执，保留人工核对标志。
            session_guard.desk.unsafe=True
            session_guard.desk.cancel("分身松键未确认")
        self.reason=reason if type(reason) is str and reason in STOP_MESSAGES else "release"
        self.pending=pending is True
        super().__init__(self.message())

    def message(self):
        """组合固定原因和检查事项，任何收尾警告均不得隐藏尚未核对的回执。"""
        receipt="另有操作结果未读清，本次不会重复提交。" if self.pending else ""
        return STOP_MESSAGES[self.reason]+"。"+RELEASE_WARNING+receipt


def release_warning(error):
    """从运行或清理异常中提取固定警告。没有松键告警时返回空值，供界面和命令行独立处理。"""
    # 结束通知、关闭互斥量等还可能再抛异常。两条异常链均回溯，防止后一个异常掩盖释放告警。
    # 同一异常只检查一次，避免异常对象相互引用时循环。无需读取任何原始异常消息。
    pending=[error]
    seen=set()
    while pending:
        item=pending.pop()
        if not isinstance(item,BaseException) or id(item) in seen:
            continue
        seen.add(id(item))
        if isinstance(item,ReleaseUnconfirmed):
            return item.message()
        if isinstance(item,BaseExceptionGroup):
            pending.extend(item.exceptions)
        pending.extend((item.__context__,item.__cause__))
    return None


def latch_stop(ctx, reason):
    """在前台检查或 F9 监视线程中原子地锁存当前任务的首个停止原因。"""
    with _STOP_LOCK:
        if not ctx.stop.is_set():
            ctx.stop_reason=reason if reason in STOP_MESSAGES else "cancelled"
            # 控制器同步轮询可能先于全局消息读到 F9。把来源一起传给后续执行段，不需要复用旧控制器。
            if reason=="f9":
                session_guard.mark_f9(ctx.stop)
            else:
                ctx.stop.set()


def stop_event(ctx):
    """返回可安全写入本地日志的枚举。界面发出的取消事件没有按键来源。"""
    reason=getattr(ctx,"stop_reason",None)
    if reason in STOP_MESSAGES:
        return reason
    # 整轮看护只持有停止事件。若它先收到短按，控制器尚未写入局部原因，仍需区分 F9 与按钮取消。
    if getattr(ctx.stop,"_maid49_f9",False):
        return "f9"
    if getattr(ctx.stop,"_maid49_entry_lost",False):
        return "entry_lost"
    return "watchdog" if getattr(ctx.stop,"_maid49_focus_fault",False) else "cancelled"


def game_pids():
    """从 Windows 进程快照按完整文件名筛选游戏本体，返回进程号集合。"""
    # 不打开游戏进程。PROCESSENTRY32W 的字段按 Windows SDK 的定义排列。
    from ctypes import wintypes as wt

    class Entry(ct.Structure):
        """Toolhelp 快照中的一条记录，堆地址随系统指针宽度变化。"""
        _fields_ = [
            ("size", wt.DWORD), ("usage", wt.DWORD), ("pid", wt.DWORD),
            ("heap", ct.c_size_t), ("module", wt.DWORD), ("threads", wt.DWORD),
            ("parent", wt.DWORD), ("priority", wt.LONG), ("flags", wt.DWORD),
            ("exe", wt.WCHAR * 260),
        ]

    kernel = ct.WinDLL("kernel32", use_last_error=True)
    kernel.CreateToolhelp32Snapshot.restype = wt.HANDLE
    snap = kernel.CreateToolhelp32Snapshot(2, 0)  # TH32CS_SNAPPROCESS
    if snap == ct.c_void_p(-1).value:
        raise ct.WinError(ct.get_last_error())
    handle = wt.HANDLE(snap)
    try:
        entry = Entry()
        entry.size = ct.sizeof(entry)
        valid = kernel.Process32FirstW(handle, ct.byref(entry))
        found = set()
        while valid:
            if entry.exe.lower() == PROCESS:
                desk_lease.require_here(entry.pid)
                found.add(entry.pid)
            valid = kernel.Process32NextW(handle, ct.byref(entry))
        if ct.get_last_error()!=18:  # ERROR_NO_MORE_FILES，枚举中断时禁止按空闲处理。
            raise RuntimeError("未能完整确认游戏会话")
        return found
    finally:
        kernel.CloseHandle(handle)


def normalize(frame):
    """将 16:9 的 BGR 图像缩放到模板大小，拒绝过小、异形或空白的截图。"""
    height, width = frame.shape[:2]
    # 低于 720p 时牌面字形损失太多。比例容差只容纳窗口边界的像素取整。
    if height < 720 or abs(width - height * 16 / 9) > 2:
        raise RuntimeError(f"画面为 {width}×{height}，请使用 16:9，至少 1280×720")
    # 阴暗地图仍有真实图案。快读只决定是否需要全图查空，只有三个通道全图完全相同才算单色帧。
    sample=frame[::16,::16]
    if not (sample!=sample[0,0]).any():
        color=tuple(map(int,frame[0,0]))
        if cv2.countNonZero(cv2.inRange(frame,color,color))==width*height:
            raise RuntimeError("截图为单色空帧，等待新画面")
    if (width, height) != SIZE:
        frame = cv2.resize(frame, SIZE, interpolation=cv2.INTER_AREA if width > 1920 else cv2.INTER_LINEAR)
    return frame


class WindowMoved(RuntimeError):
    """只表示同一游戏窗口、进程和客户区尺寸下的原点改变。调用者必须重新核实身份与当前画面。"""


@dataclass(frozen=True)
class Game:
    """一次任务绑定的游戏窗口及客户区快照，防止运行中切到其他实例。"""
    hwnd: int
    pid: int
    origin: tuple
    size: tuple

    @classmethod
    def inspect(cls, hwnd):
        """读取窗口的进程号、客户区左上角和宽高，返回不可变快照。"""
        return cls(hwnd, win32process.GetWindowThreadProcessId(hwnd)[1],
                   gui.ClientToScreen(hwnd, (0, 0)), gui.GetClientRect(hwnd)[2:])

    def verify(self, foreground=True):
        """核对窗口身份、尺寸和可见性，输入或截屏前额外核对前台。"""
        desk_lease.require_here(self.pid)
        if (not gui.IsWindow(self.hwnd) or not gui.IsWindowVisible(self.hwnd) or gui.IsIconic(self.hwnd)
                or gui.GetClassName(self.hwnd) != "UnrealWindow"
                or gui.GetWindowText(self.hwnd).strip() not in ("SilverPalace", "白银之城", "Silver Palace")):
            raise RuntimeError("游戏已关闭、最小化或所在窗口有变，请重新检测")
        current=Game.inspect(self.hwnd)
        if (current.pid,current.hwnd,current.size)!=(self.pid,self.hwnd,self.size):
            raise RuntimeError("原游戏窗口、进程或尺寸已经改变，未继续输入")
        if foreground and gui.GetForegroundWindow() != self.hwnd:
            raise FocusLost(STOP_MESSAGES["focus_lost"])
        if current.origin!=self.origin:
            raise WindowMoved("原游戏窗口位置已变化，重新核实位置后再读取")
        width, height = self.size
        if height < 720 or abs(width - height * 16 / 9) > 2:
            raise RuntimeError(f"客户区为 {width}×{height}，请使用 16:9，至少 1280×720")

    def point(self, x, y):
        """将模板坐标转换成屏幕物理像素，禁止越界和负索引。"""
        return position.physical_point(self.origin,self.size,x,y)


class WindowPending(RuntimeError):
    """仅指已知游戏进程的主窗还未建好。窗口冲突、权限变化与失去原窗口使用原有错误。"""

    def __init__(self,message,hwnd=None):
        """首次看见窗口就保留句柄，禁止在后续等待中改为另一个窗口。"""
        super().__init__(message)
        self.hwnd=hwnd


def _focus_desktop(game):
    """本进程与目标必须在同一会话。分身仅处理自己的子桌面，禁止请求主控制台窗口。"""
    desk_lease.require_here(game.pid)
    if session_guard.desk is not None and desk_lease.is_console():
        raise Stopped("分身已不在原桌面，未切换窗口")


_shell_window=ct.WinDLL("user32",use_last_error=True).GetShellWindow
_shell_window.argtypes=()
_shell_window.restype=ct.c_void_p


def _shell_surface(hwnd):
    """只接受本桌面外壳自身或同一外壳进程的普通桌面和任务栏，不把它的对话框算在内。"""
    shell=_shell_window()
    if not shell or not hwnd:
        return False
    if hwnd==shell:
        return True
    kind=gui.GetClassName(hwnd)
    if kind=="BaseGui" and session_guard.desk is not None:
        # 与分身官方入口共用的系统桌面类。只认本机实际外壳进程，不放行附属窗或菜单。
        from modules.session.preflight.game_launcher import _ACTIVE_POPUP
        if not gui.IsWindowEnabled(hwnd) or gui.GetWindow(hwnd,wc.GW_OWNER) or _ACTIVE_POPUP(hwnd)!=hwnd:
            return False
    elif kind not in ("Progman","WorkerW","Shell_TrayWnd","Shell_SecondaryTrayWnd"):
        return False
    return win32process.GetWindowThreadProcessId(shell)[1]==win32process.GetWindowThreadProcessId(hwnd)[1]


def _can_raise(hwnd,*,switching=False,original=None):
    """仅允许越过普通窗口。系统对话框、菜单、游戏自带弹窗及置顶层留给本人处理。"""
    try:
        # WindowFromPoint 可能给出子控件。保护判断要看所属顶层，不能只看按钮自身的标志。
        for _ in range(16):
            if not hwnd or not gui.IsWindow(hwnd):
                return False
            if switching and _shell_surface(hwnd):
                return True
            if not gui.IsWindowEnabled(hwnd):
                return False
            if not gui.GetWindowLong(hwnd,wc.GWL_STYLE)&wc.WS_CHILD:
                break
            hwnd=gui.GetParent(hwnd)
        else:
            return False
        kind=gui.GetClassName(hwnd)
        if (kind in ("#32770","#32768","TaskSwitcherWnd","MultitaskingViewFrame")
                or gui.GetWindowLong(hwnd,wc.GWL_EXSTYLE)&wc.WS_EX_TOPMOST):
            return False
        owner=gui.GetWindow(hwnd,wc.GW_OWNER)
        if not owner:
            return True
        # 分身最小化后，前台可以是普通附属窗口。只允许向已绑定的原游戏申请切回。
        # 真实遮挡仍由原规则拦截。拒绝游戏自身的弹窗、上级被禁用的模态框及系统菜单。
        if not switching or original is None or session_guard.desk is None:
            return False
        for _ in range(16):
            if (owner==original or not gui.IsWindow(owner) or not gui.IsWindowEnabled(owner)
                    or gui.GetClassName(owner) in ("#32770","#32768","TaskSwitcherWnd","MultitaskingViewFrame")):
                return False
            owner=gui.GetWindow(owner,wc.GW_OWNER)
            if not owner:
                return True
        return False
    except pywintypes.error as exc:
        if exc.winerror==1400 and not gui.IsWindow(hwnd):
            return False
        raise


def _free_caption_front(front,hwnd):
    """只为分身原游戏标题栏判定是否可继续核实。遮挡由实际命中判断，绝不操作占焦窗口。"""
    if session_guard.desk is None or not front or front==hwnd:
        return False
    try:
        from modules.session.preflight.game_launcher import _ACTIVE_POPUP
        if (not gui.IsWindow(front) or not gui.IsWindowEnabled(front) or _ACTIVE_POPUP(front)!=front
                or not gui.IsWindow(hwnd) or gui.IsIconic(hwnd) or not gui.IsWindowVisible(hwnd)
                or gui.GetClassName(front) in ("#32770","#32768","TaskSwitcherWnd","MultitaskingViewFrame")
                or gui.GetWindow(front,wc.GW_OWNER) or gui.GetWindowLong(front,wc.GWL_STYLE)&wc.WS_CHILD
                or win32process.GetWindowThreadProcessId(front)[1]==win32process.GetWindowThreadProcessId(hwnd)[1]):
            return False
        # 透明或已收起的小窗外框可能覆盖全桌面。调用者还要检查游戏客户区遮挡，按前再核实 HTCAPTION。
        return bool(not gui.IsWindowVisible(front) or gui.IsIconic(front)
                    or gui.GetWindowLong(front,wc.GWL_EXSTYLE)&wc.WS_EX_TOPMOST)
    except pywintypes.error as error:
        if error.winerror==1400 and not gui.IsWindow(front):
            return False
        raise


def _title_hit(hwnd,point):
    """以屏幕坐标向原游戏核对非客户区。只认 HTCAPTION，标题按钮、客户区和超时均不点。"""
    x,y=point
    if not (-32768<=x<32768 and -32768<=y<32768) or gui.WindowFromPoint(point)!=hwnd:
        return False
    # WM_NCHITTEST 的两个坐标分别按有符号 16 位装入 LPARAM。限制等待，避免失焦时被卡住。
    result=ct.c_size_t()
    packed=(x&65535)|((y&65535)<<16)
    ok=USER.SendMessageTimeoutW(ct.c_void_p(hwnd),0x84,0,ct.c_ssize_t(packed),0x22,35,ct.byref(result))
    return bool(ok and result.value==2 and gui.WindowFromPoint(point)==hwnd)


def _title_point(game,stop):
    """只从原客户区上沿和实测外框之间找普通标题栏，避开图标和窗口按钮。"""
    hwnd=game.hwnd
    left,outer,right,_=gui.GetWindowRect(hwnd)
    x,y=game.origin
    width=game.size[0]
    if outer>=y or left>x or right<x+width or (gui.GetWindowLong(hwnd,wc.GWL_STYLE)&wc.WS_CAPTION)!=wc.WS_CAPTION:
        return None
    for center in (width//2,width//3,width*2//3):
        if stop.is_set():
            return None
        point=(x+center,outer+(y-outer)*3//5)
        if _title_hit(hwnd,point):
            return point
    return None


def _restore_original(game,stop,identity):
    """只向已核准的最小化原窗投递还原。真实尺寸与前台状态另行回读。"""
    from modules.control import safety
    from modules.control.input_guard import MODIFIERS
    from modules.session.preflight.game_launcher import _ACTIVE_POPUP
    hwnd=game.hwnd
    _focus_desktop(game)
    if session_guard.desk is None and getattr(stop,"_maid49_scene_window",None) is not None:
        raise Stopped("分身窗口的原许可已失效，未还原")
    if identity is not None:
        if session_guard.desk is not None:
            safety.before_restore(game,identity)
        else:
            # 普通桌面的最小化坐标是占位值，仍须核对原进程创建时间及文件身份。
            def same():
                if (not gui.IsWindow(hwnd) or win32process.GetWindowThreadProcessId(hwnd)[1]!=game.pid
                        or gui.GetClassName(hwnd)!="UnrealWindow"):
                    raise RuntimeError("待还原的原窗口身份有变")
            if safety._read_client(game,False,same).identity!=identity:
                raise RuntimeError("待还原的原窗口或文件已变化")
    if not session_guard.launcher_alive():
        raise Stopped(STOP_MESSAGES["entry_lost"])
    if USER.GetAsyncKeyState(wc.VK_F9)&0x8001:
        if stop is not None:
            session_guard.mark_f9(stop)
        raise Stopped(STOP_MESSAGES["f9"])
    if stop is None or stop.is_set():
        raise Stopped(STOP_MESSAGES["cancelled"])
    if not gui.IsIconic(hwnd):
        return
    if (not gui.IsWindowEnabled(hwnd) or not gui.IsWindowVisible(hwnd)
            or win32process.GetWindowThreadProcessId(hwnd)[1]!=game.pid or gui.GetClassName(hwnd)!="UnrealWindow"):
        raise RuntimeError("最小化的游戏窗口状态有变，未还原")
    front=gui.GetForegroundWindow()
    # 不把三种等待折成同一个错误。只写固定分类，不记窗口标题或用户按下的具体按键。
    if _ACTIVE_POPUP(hwnd)!=hwnd:
        raise WindowPending("游戏原窗仍有关联弹窗",hwnd)
    if front and front!=hwnd and not _can_raise(front,switching=True,original=hwnd):
        if not gui.IsWindow(front):
            raise WindowPending("还原前窗口状态已变化",hwnd)
        if not gui.IsWindowEnabled(front):
            raise WindowPending("还原时前台暂未启用",hwnd)
        if gui.GetClassName(front) in ("#32770","#32768","TaskSwitcherWnd","MultitaskingViewFrame"):
            raise WindowPending("还原时前台有系统菜单或对话框",hwnd)
        if not gui.IsWindowVisible(front):
            raise WindowPending("还原时前台仍指向隐藏窗口",hwnd)
        if gui.GetWindowLong(front,wc.GWL_EXSTYLE)&wc.WS_EX_TOPMOST:
            raise WindowPending("还原时前台仍有置顶窗口",hwnd)
        owner=gui.GetWindow(front,wc.GW_OWNER)
        if owner==hwnd:
            raise WindowPending("游戏原窗仍有关联弹窗",hwnd)
        if owner and not gui.IsWindowEnabled(owner):
            raise WindowPending("还原时附属窗口的上级已禁用",hwnd)
        raise WindowPending("还原时前台有附属窗口",hwnd)
    if any(USER.GetAsyncKeyState(k)&0x8000 for k in MODIFIERS):
        raise WindowPending("还原时鼠标按键或修饰键未松开",hwnd)
    if stop.is_set():
        raise Stopped(STOP_MESSAGES["cancelled"])
    if gui.GetForegroundWindow()!=front:
        raise WindowPending("还原前窗口状态已变化",hwnd)
    if not USER.ShowWindowAsync(ct.c_void_p(hwnd),wc.SW_RESTORE):
        raise WindowPending("原游戏窗口暂未接受还原请求",hwnd)


def locate_ready(stop,pid,*,restore=False,expected_game=None,restore_log=None):
    """接已有的同一游戏进程。只等主窗和非空客户区，不触发启动，不换 PID、启动时间或窗口。"""
    from modules.session.preflight import game_launcher
    from modules.control.vision import vision
    original=game_launcher._image(pid)
    handle=expected_game.hwnd if expected_game is not None else None
    for attempt in range(retrying.MAX_RETRIES+1):
        end=time.monotonic()+max(0,attempt-1)
        while time.monotonic()<end:
            game_launcher._check(stop)
            stop.wait(min(.05,max(0.,end-time.monotonic())))
        game_launcher._check(stop)
        if game_pids()!={pid} or game_launcher._image(pid)!=original:
            raise RuntimeError("等待主窗时原游戏进程发生变化，未继续接管")
        try:
            game=locate(expected_pid=pid,stop=stop,restore=restore,expected_game=expected_game)
        except WindowPending as error:
            if restore and restore_log is not None and attempt==0:
                from modules.control import safety
                clicks.channel_failed(error,restore_log)
                restore_log("正在重试还原原游戏 · "+safety.error_text(error))
            if handle is not None and (not gui.IsWindow(handle) or error.hwnd not in (None,handle)):
                raise RuntimeError("等待主窗时原窗口发生变化，未重新选择") from error
            if error.hwnd is not None:
                handle=error.hwnd
            if attempt==retrying.MAX_RETRIES:
                raise
            continue
        if ((handle is not None and game.hwnd!=handle) or game_launcher._image(pid)!=original
                or game_pids()!={pid}):
            raise RuntimeError("核实主窗时原游戏进程或窗口发生变化")
        return game


def locate(*,restore=False,stop=None,expected_game=None,expected_pid=None,observe_minimized=False):
    """返回唯一游戏窗口。仅开启聚焦且有本轮停止信号时允许还原，分段交接先比对原进程与句柄。"""
    # GUI 和启动任务的工作线程可能采用不同的 DPI 上下文，当前线程要在枚举前独立核对。
    if not DPI_READY or not physical_pixels():
        raise RuntimeError("系统缩放模式未确认，已禁用游戏操作")
    pids = game_pids()
    candidates = []

    def collect(hwnd, _):
        """枚举本桌面可见的虚幻引擎游戏窗口，跳过枚举中已关闭的窗口。"""
        try:
            if (gui.IsWindowVisible(hwnd) and gui.GetClassName(hwnd) == "UnrealWindow"
                    and win32process.GetWindowThreadProcessId(hwnd)[1] in pids):
                candidates.append(Game.inspect(hwnd))
        except pywintypes.error as error:
            if error.winerror!=1400 or gui.IsWindow(hwnd):
                raise

    gui.EnumWindows(collect, None)
    if not candidates:
        raise WindowPending("本桌面没有可见的游戏窗口。请进入游戏，启动器不能用于识别。")
    if len(candidates) != 1:
        raise RuntimeError("检测到多个游戏窗口，无法确定唯一目标")
    game = candidates[0]
    # 接手仅能继续原场景，不能因原进程退出后只剩另一扇窗口而切换。主动刷新也沿用本次原窗。
    scene=getattr(stop,"_maid49_scene_window",None)
    if scene is not None and (game.pid,game.hwnd)!=(scene[0].pid,scene[0].hwnd):
        raise RuntimeError("分身原局窗口已变化，未请求还原")
    target=getattr(stop,"_maid49_read_window",None)
    if target is not None and (game.pid,game.hwnd)!=target[:2]:
        raise RuntimeError("分身内的原游戏窗口已变化，未请求还原")
    # 最小化窗口的位置是系统占位值，先比句柄和进程，正常还原后再由调用方比对位置和尺寸。
    if (expected_pid is not None and game.pid!=expected_pid or expected_game is not None
            and (game.hwnd,game.pid)!=(expected_game.hwnd,expected_game.pid)):
        raise RuntimeError("原游戏进程或窗口已变化，未请求还原")
    if observe_minimized and not restore and gui.IsIconic(game.hwnd):
        # 仅给空闲页眉区分最小化。不能返回占位客户区，亦不触碰窗口。
        raise WindowPending("游戏已最小化",game.hwnd)
    if restore and gui.IsIconic(game.hwnd):
        # 最小化时客户区原点是系统占位值，必须还原后重新取得尺寸，不沿用占位坐标。
        if (len(pids)!=1 or gui.GetWindowText(game.hwnd).strip() not in ("SilverPalace","白银之城","Silver Palace")
                or input_mismatch(game) or not session_guard.unlocked()
                or win32process.GetWindowThreadProcessId(game.hwnd)[1]!=game.pid):
            raise RuntimeError("无法核实最小化的游戏窗口，未还原")
        identity=scene[1] if scene is not None else getattr(stop,"_maid49_window_identity",None)
        _restore_original(game,stop,identity)
        # 异步还原成功只代表系统接单。响应 F9，原窗口尚处于最小化时不能使用占位坐标。
        deadline=time.monotonic()+1.5
        while gui.IsIconic(game.hwnd):
            if USER.GetAsyncKeyState(wc.VK_F9)&0x8001:
                session_guard.mark_f9(stop)
            if stop.is_set() or not session_guard.launcher_alive():
                raise Stopped("已取消还原游戏窗口")
            if time.monotonic()>=deadline:
                raise WindowPending("正在等待原游戏窗口还原",game.hwnd)
            stop.wait(.02)
        restored=Game.inspect(game.hwnd)
        if restored.pid!=game.pid:
            raise RuntimeError("还原期间游戏进程已改变")
        game=restored
    if min(game.size)<=0 and not gui.IsIconic(game.hwnd):
        raise WindowPending("游戏窗口正在建立客户区，尚未就绪",game.hwnd)
    if target is not None and target[2]!=game.size:
        raise RuntimeError("分身内游戏尺寸已变化，未执行本次刷新")
    # 枚举与末次核身之间可能发生同窗平移。只读快查及界面线程由调用者自己处理 WindowMoved，
    # 正在交接的任务在原停止事件和原身份下限时等稳定，不能换绑后来出现的唯一窗口。
    for attempt in range(2):
        try:
            if scene is not None:
                from modules.control import safety
                if (session_guard.desk is None or game.size!=scene[0].size
                        or safety.client(game,hash_file=False).identity!=scene[1]):
                    raise RuntimeError("交接时原游戏进程、窗口或尺寸已变化，未继续")
            game.verify(False)
            return game
        except WindowMoved:
            if attempt or stop is None or not getattr(stop,"_maid49_window_identity",None):
                raise
            latest=Game.inspect(game.hwnd)
            game=rebind_game(game,latest,stop,lambda text:None,allow=bool(restore))
    raise WindowMoved("交接期间原窗口仍在移动")


def rebind_game(previous,current,stop,log,*,allow,deadline=None):
    """交接时仅接受原客户区整体平移。没有按键或截图权限，稳定后交给新控制器重新识别。"""
    if type(previous) is not Game or type(current) is not Game:
        raise RuntimeError("没有原游戏窗口，未继续交接")
    if previous==current:
        return current
    from modules.control import safety
    # 普通前台已核准的等比例窗口也可只平移。尺寸变化仍由 same_window 拒绝，
    # Game.verify 复核比例和最小高度。分身仍沿用原 1080p 契约。
    if stop is None or (previous.size!=SIZE and
            (session_guard.desk is not None or not getattr(stop,"_maid49_window_identity",None))):
        raise RuntimeError("缺少原窗口交接依据，未继续操作")
    # 关闭自动切回只禁止主动切前台。原窗一直在前台的平移可以在绑定身份后重新测量。
    passive=not allow
    if passive and (not getattr(stop,"_maid49_window_identity",None)
                    or gui.GetForegroundWindow()!=previous.hwnd or gui.IsIconic(previous.hwnd)):
        raise RuntimeError("原窗口不在前台或缺少原实例凭据，未自动切回")
    def same_window(candidate):
        """位置变化不等于进程、窗口、尺寸或当前桌面变化。"""
        return (candidate.hwnd,candidate.pid,candidate.size)==(previous.hwnd,previous.pid,previous.size)
    # 与正常聚焦使用相同的前台交接时间。拖动时只读系统窗口属性，不截图、不碰用户按键。
    limit=time.monotonic()+20
    if deadline is not None:
        limit=min(limit,deadline)
    keys=(wc.VK_LBUTTON,wc.VK_RBUTTON,wc.VK_MBUTTON)
    def cancelled():
        if USER.GetAsyncKeyState(wc.VK_F9)&0x8001:
            session_guard.mark_f9(stop)
        if stop.is_set():
            raise Stopped(STOP_MESSAGES["f9" if getattr(stop,"_maid49_f9",False) else "cancelled"])
        if not session_guard.unlocked() or not session_guard.launcher_alive():
            raise Stopped("桌面或运行器状态已变化，未继续交接")
        if passive and (gui.GetForegroundWindow()!=previous.hwnd or gui.IsIconic(previous.hwnd)):
            raise FocusLost(STOP_MESSAGES["focus_lost"])
    if not same_window(current):
        raise RuntimeError("游戏进程、窗口或客户区尺寸已变化，未接管")
    log("原游戏窗口移动，等待拖动结束并核实新位置。F9 可停止")
    while time.monotonic()<limit:
        cancelled()
        if not gui.IsWindow(previous.hwnd) or not gui.IsWindowVisible(previous.hwnd):
            raise RuntimeError("原游戏窗口已关闭或不可见，未继续交接")
        if gui.IsIconic(previous.hwnd) or any(USER.GetAsyncKeyState(k)&0x8000 for k in keys):
            stop.wait(.04)
            continue
        current=Game.inspect(previous.hwnd)
        if not same_window(current):
            raise RuntimeError("原游戏进程或客户区尺寸已变化，未继续交接")
        stop.wait(.10)
        cancelled()
        if current!=Game.inspect(previous.hwnd) or any(USER.GetAsyncKeyState(k)&0x8000 for k in keys):
            continue
        try:
            if game_pids()!={current.pid} or input_mismatch(current):
                raise RuntimeError("原游戏窗口不唯一或输入权限发生变化")
            seal=safety.Seal(current,safety.load())
            old=getattr(stop,"_maid49_window_identity",None)
            if old is not None and old!=seal.identity:
                raise RuntimeError("原游戏实例或文件已变化，未继续交接")
            seal.verify(current)
        except WindowMoved:
            # 只接同一窗口的原点变化。权限、身份或版本冲突即使与拖动同时发生，也不能重试掩盖。
            continue
        cancelled()
        if any(USER.GetAsyncKeyState(k)&0x8000 for k in keys):
            continue
        log("已确认是同一游戏窗口，按新位置重新识别页面")
        return current
    raise RuntimeError("原窗口仍在移动或最小化，交接超时，未使用旧坐标")


def verify_handoff(previous,current,stop,log,*,allow,foreground):
    """交接前最后一次验窗和位置共用二十秒预算。仅平移可重新测量，不能另选进程或自行切窗。"""
    limit=time.monotonic()+20
    while time.monotonic()<limit:
        if USER.GetAsyncKeyState(wc.VK_F9)&0x8001:
            session_guard.mark_f9(stop)
        if stop.is_set() or not session_guard.launcher_alive():
            raise Stopped("任务已取消，未继续窗口交接")
        try:
            current=rebind_game(previous,current,stop,log,allow=allow,deadline=limit)
            current.verify(foreground)
            return current
        except WindowMoved:
            stop.wait(.05)
            current=Game.inspect(previous.hwnd)
    raise WindowMoved("交接时原游戏仍在移动，未使用旧位置")


def fit_game(game,stop,prefs,log):
    """在允许自动切回的任务开始时把越界客户区移回原屏。只变位置，返回复核后的新窗口快照。"""
    # 不干预完整可见的窗口，也不擅自调整跨屏摆放。坐标为物理像素，支持负原点。
    x,y=game.origin
    width,height=game.size
    screens=[win32api.GetMonitorInfo(h) for h,_,_ in win32api.EnumDisplayMonitors()]
    def inside(point,area):
        """按 Windows 左闭右开坐标判断一个物理点是否在此屏。"""
        u,v=point
        a,b,c,d=area
        return a<=u<c and b<=v<d
    corners=((x,y),(x+width-1,y),(x,y+height-1),(x+width-1,y+height-1))
    if all(any(inside(point,s["Monitor"]) for s in screens) for point in corners):
        return game
    # 只在原窗口中心所在屏幕能容纳整个含边框窗口时回正。不移动别的窗口，不切换显示器。
    homes=[s["Work"] for s in screens if inside((x+width//2,y+height//2),s["Monitor"])]
    if len(homes)!=1 or game.size!=SIZE:
        raise Obscured("游戏超出屏幕，请将完整的 1920 × 1080 客户区移回桌面")
    a,b,c,d=homes[0]
    left,top,right,bottom=gui.GetWindowRect(game.hwnd)
    if right-left>c-a or bottom-top>d-b:
        raise Obscured("工作区放不下整个游戏窗口，请调整游戏位置")
    nx=min(max(a,left),c-(right-left))
    ny=min(max(b,top),d-(bottom-top))
    # 越界时先验明版本、原窗口和输入权限。只读、手动拖动或停止状态不能改变窗口。
    from modules.control import safety
    if not getattr(_scope,"active",False) or stop is None or stop.is_set():
        raise Stopped(STOP_MESSAGES["cancelled"])
    seal=safety.Seal(game,prefs)
    game.verify(False)
    if (game_pids()!={game.pid} or input_mismatch(game) or not session_guard.unlocked()
            or not session_guard.launcher_alive() or gui.GetWindowRect(game.hwnd)!=(left,top,right,bottom)
            or any(USER.GetAsyncKeyState(key)&0x8000 for key in (wc.VK_LBUTTON,wc.VK_RBUTTON))):
        raise Obscured("游戏窗口正在变化，未调整位置")
    if USER.GetAsyncKeyState(wc.VK_F9)&0x8001:
        session_guard.mark_f9(stop)
    if stop.is_set():
        raise Stopped(STOP_MESSAGES["cancelled"])
    # 保持尺寸、层次和焦点不变。只有操作系统回读的位移与预期完全一致才交给后续识别。
    gui.SetWindowPos(game.hwnd,0,nx,ny,0,0,wc.SWP_NOSIZE|wc.SWP_NOZORDER|wc.SWP_NOACTIVATE)
    latest=Game.inspect(game.hwnd)
    latest.verify(False)
    if (latest.pid!=game.pid or latest.size!=game.size or latest.origin!=(x+nx-left,y+ny-top)
            or not all(inside(latest.point(px,py),homes[0]) for px,py in ((0,0),(1919,1079)))):
        raise Obscured("游戏窗口位置未稳定，未使用移动前的画面")
    seal.verify(latest)
    log("已将超出屏幕的游戏移回可见区域")
    return latest


def elevated(pid):
    """查询给定进程是否已提升权限，只读取 Windows 提供的布尔值，查询失败返回未知。"""
    try:
        # 最低查询权限足够检查 TokenElevation，不访问进程内存或保存任何句柄。
        process = win32api.OpenProcess(wc.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        try:
            query = win32security.OpenProcessToken(process, win32security.TOKEN_QUERY)
            try:
                return bool(win32security.GetTokenInformation(query, win32security.TokenElevation))
            finally:
                query.Close()
        finally:
            process.Close()
    except pywintypes.error:
        return None


# 界面与输入检查使用相同的白名单。查询失败和已确认权限不足分别显示，避免无依据地申请提权。
INPUT_LEVELS=frozenset(("normal","both_admin","helper_admin"))


def input_level(game):
    """只读本次绑定的两端权限。返回固定状态码，既不保存进程号也不请求系统权限。"""
    target,source=elevated(game.pid),elevated(os.getpid())
    if type(target) is not bool or type(source) is not bool:
        return "unknown"
    if target:
        return "both_admin" if source else "game_admin"
    return "helper_admin" if source else "normal"


def input_mismatch(game):
    """键鼠任务在独立的最新检查中确认权限。不能把界面上一次成功的状态用于输入。"""
    return input_level(game) not in INPUT_LEVELS


# 互斥锁与输入看护绑定到实际工作线程，严禁由别的工作线程借用同一控制器。
_scope=threading.local()


def protect(ctx):
    """为独占任务准备一次看护。只绑定已定位的游戏本体，预加载期间不切前台、不发键。"""
    from modules.control import input_guard
    from modules.control import safety
    if not getattr(_scope,"active",False) or not ctx.writable or type(ctx.game) is not Game:
        raise RuntimeError("输入必须在运行器互斥区内准备")
    if getattr(ctx,"preferences",None) is None:
        ctx.preferences=safety.load()
    if not hasattr(ctx,"paid"):
        ctx.paid=False
    ctx.preferences.require(ctx.paid)
    watch=_scope.watch
    if watch is None:
        watch=_scope.watch=input_guard.Watch(ctx)
        watch.start()
    if watch.ctx is not ctx or getattr(ctx,"_watch",None) is not watch or getattr(ctx,"_guard_game",None)!=ctx.game:
        # 首次授权前窗口可能已被拖动。此处还没有本轮可用的按下凭据。
        if (ctx.auto_focus and ctx._watch is None and not str(vars(ctx).get("task_id","")).startswith("vine")):
            # 枚举后到看护核签前也可能最小化。只在空手交接时还原，不能把占位坐标拿去核签。
            if gui.IsIconic(ctx.game.hwnd):
                if watch.held.active or ctx._committing:
                    raise InputPending("等待松键和提交结束后再还原原窗口")
                watch.verify(foreground=False)
                current=locate(restore=True,stop=ctx.stop,expected_game=ctx.game)
            else:
                current=Game.inspect(ctx.game.hwnd)
            ctx.game=rebind_game(ctx.game,current,ctx.stop,ctx.log,allow=True)
        watch.attach(ctx)
        ctx._guard_game=ctx.game
        scene=getattr(ctx.stop,"_maid49_scene_window",None)
        if scene is not None and (watch.seal is None or scene[1]!=watch.seal.identity or
                                  (ctx.game.pid,ctx.game.hwnd,ctx.game.size)!=(scene[0].pid,scene[0].hwnd,scene[0].size)):
            watch.fail("build_changed")
        if watch.seal is not None:
            ctx.stop._maid49_window_identity=watch.seal.identity
    return watch


def finish_protection():
    """在互斥区收回许可。有停止信号时返回其首因，松键或看护退出未确认时抛专用异常。"""
    watch=getattr(_scope,"watch",None)
    if watch is not None:
        # 先移出作用域，防止日志错误或最外层 finally 再次对同一个管道发命令。
        _scope.watch=None
        try:
            watch.close()
        except Exception as exc:
            # 即使先前已经按 F9 或失焦，也要独立传出清理结果。保留异常链供本机排障。
            latch_stop(watch.ctx,"release")
            history=getattr(watch.ctx,"run_record",None)
            pending=bool(getattr(history,"pending",None))
            raise ReleaseUnconfirmed(stop_event(watch.ctx),pending=pending) from exc
        if watch.stop.is_set():
            return stop_event(watch.ctx)
    return None


def _wait_desk_game(stop,log,seconds):
    """在分身内等本人手动切回原游戏，返回核实过的窗口快照。stop、log 和 seconds 沿用本轮停止事件、日志与等待秒数。"""
    # 本阶段持有两把互斥锁，尚未开放程序输入。只读取窗口归属和停止状态，禁止切窗、截图和操作游戏。
    from modules.control import safety
    scene=getattr(stop,"_maid49_scene_window",None)
    game=scene[0] if scene is not None else locate(stop=stop)
    original=game
    bound=getattr(stop,"_maid49_window_identity",None)
    if scene is not None:
        if bound is not None and bound!=scene[1]:
            raise RuntimeError("分身手动切回的原窗口身份已变化")
        bound=scene[1]
    if input_mismatch(game):
        raise RuntimeError("分身游戏窗口权限不匹配，未接管")
    deadline=time.monotonic()+seconds
    prompted=False
    while time.monotonic()<deadline:
        if USER.GetAsyncKeyState(wc.VK_F9)&0x8001:
            session_guard.mark_f9(stop)
        if stop.is_set() or not session_guard.launcher_alive():
            raise Stopped("已取消分身内的手动切回")
        if gui.IsIconic(game.hwnd):
            # 手动切回期间不还原最小化窗口。已有身份时仍复核实例，等待沿用原截止时间。
            if bound is not None:
                safety.before_restore(game,bound)
            if not prompted:
                log(f"请在 {seconds} 秒内从分身任务栏切回原游戏。之后仍可直接操作。")
                prompted=True
            stop.wait(.05)
            continue
        try:
            game.verify(False)
            if bound is None:
                bound=safety.client(game,hash_file=False).identity
            if gui.GetForegroundWindow()==game.hwnd:
                if any(USER.GetAsyncKeyState(k)&0x8000 for k in (wc.VK_LBUTTON,wc.VK_RBUTTON,wc.VK_MBUTTON)):
                    stop.wait(.05)
                    continue
                if (input_mismatch(game) or game_pids()!={game.pid}
                        or safety.client(game,hash_file=False).identity!=bound
                        or getattr(stop,"_maid49_window_identity",None) not in (None,bound)):
                    raise RuntimeError("分身原游戏的进程、文件或权限已变化，未继续")
                game.verify()
                # 只保存本轮原窗的身份。正式执行仍须核对版本摘要、可见页面和本号。
                stop._maid49_window_identity=bound
                return game
        except WindowMoved:
            # 允许本人在手动切回前拖动原窗。此时不主动切回，也不沿用旧坐标。
            latest=Game.inspect(original.hwnd)
            if (latest.pid,latest.size)!=(original.pid,original.size):
                raise RuntimeError("分身原游戏的进程或客户区已变化") from None
            game=latest
            stop.wait(.05)
            continue
        if not prompted:
            log(f"请在 {seconds} 秒内从分身任务栏切回原游戏。之后仍可直接操作。")
            prompted=True
        # 与 Controller.focus 的 50 毫秒轮询一致，停止事件能立即打断等待。
        stop.wait(.05)
    raise RuntimeError("等待分身内的原游戏回到前台超时，未操作")


@contextmanager
def exclusive(*,manual_start=None):
    """互斥执行一段任务。manual_start 仅传入需要手动切回的 (停止事件、日志、秒数)，返回本次分身原窗或空。"""
    with ExitStack() as stack:
        for name in (r"Local\SilverDesk.Player.01",r"Global\Maid49.Player.Desk.v2"):
            lock=win32event.CreateMutex(None,False,name)
            exists=win32api.GetLastError()==183  # ERROR_ALREADY_EXISTS
            stack.callback(lock.Close)
            if exists:
                raise RuntimeError("已有运行中的任务，请先停止它")
        original=None
        if session_guard.desk is not None:
            # 先确认手动切回的原游戏，取得同一次执行编号后再验原窗口。查看器一直允许操作。
            if manual_start is not None:
                original=_wait_desk_game(*manual_start)
            stack.enter_context(session_guard.desk.protected())
            if original is not None:
                stop,log,_=manual_start
                original=verify_handoff(original,Game.inspect(original.hwnd),stop,log,allow=False,foreground=True)
        elif not desk_lease.is_console():
            raise Stopped("请从主桌面阿芙的工具页接入分身")
        _scope.active=True
        _scope.watch=None
        try:
            yield original
        finally:
            _scope.active=False
            # 正式任务已在记录最终状态之前主动收尾。单步入口或更早抛错的路径由这里兜底。
            finish_protection()


class Controller:
    """绑定窗口和急停信号。输入序号只用于核实送达、诊断与防重。"""

    def __init__(self, game, stop, log, writable=False, timeout=900):
        """执行时限由当前任务安排决定，默认只读 15 分钟。"""
        self.game, self.stop, self.log = game, stop, log
        self.writable = writable
        self._watch=None
        # 自动切回只由实际可写任务启用，预览和只读识别绝不抢前台。
        self.auto_focus=False
        # 同次启动的显式申请和后续轮询共用尝试次数，红藤专有等待器自行掌握主动切回许可。
        self.begin_focus_recovery()
        self.focus_pending=threading.Event()
        self.focus_epoch=0
        self.frame_epoch=0
        self._shift_start=None
        self._shift_chain=()
        self._resume_read=None
        self._covered_points=()
        self._start_shift_requested=False
        self._start_cover_reported=False
        # 按下前的最后检查位于托管锁内，绝不在持锁期间等窗口。焦点变化由外层处理。
        self._committing=False
        self.focus_waited=0.
        self._frame=None
        self._combat=None
        self._outside_pointer=None
        self.run_record=None
        self.preferences=None
        self.paid=False
        # 整轮共用的阶段和领取标志，窗口重绑也不能清掉已经点过的领取操作。
        self.phase = "foreground"
        self.claim_attempted = False
        self.end = time.monotonic() + timeout
        self.actions = 0
        # actions 包含定位和按前检查，不能据此判断键鼠是否真的发出。仅在托管按下成功后递增。
        self.delivered=0
        # 仅记录受托管的进城左键成功按下的单调时刻，不能按移动、松手或日志的时间推算间隔。
        self.entry_pressed=0.
        # 每一小段转镜实际送出后递增。鼠标回中和目标重读不计在内，与点击、按键计数分开。
        self.camera_segments=0
        self.last_frame = 0.0
        self.fast_capture=MSS is not None

    @property
    def phase(self):
        """返回当前动作阶段代号，不读取截图或用户资料。"""
        return self._phase

    @phase.setter
    def phase(self,value):
        """运行进度只接收内部阶段，由日志模块按固定字典转换。"""
        old=vars(self).get("_last_click")
        if old and old.requested and value!=old.phase:
            # 转结算、迟到成功或换步骤时收回未使用的补点，下一阶段绝不继承。
            clicks.cancel_retry(self)
        self._phase=value
        if self.run_record is not None:
            task_timing.mark(value)
            self.run_record.stage(value)

    def _check_stop(self):
        """检查 F9、共享停止事件和分身许可。切回窗口前也可调用，不递归触发失焦恢复。"""
        if USER.GetAsyncKeyState(wc.VK_F9) & 0x8001:
            latch_stop(self,"f9")
        if session_guard.desk is not None and not self.stop.is_set():
            watch=vars(self).get("_watch")
            lease=watch.lease if watch is not None else session_guard.desk
            if watch is not None:
                alive=watch.link_ready()
            else:
                alive=session_guard.launcher_alive()
            if not alive:
                latch_stop(self,"f9" if lease is not None and lease.f9_requested else "entry_lost")
        # 持键、滚轮和视角转动也经过这里。只收回旧游戏日的后续输入，保留已有票据和原始停止首因。
        day=getattr(self.stop,"_maid49_day",None)
        if day is not None and not self.stop.is_set():
            from modules.management.resources import energy_clock
            if energy_clock.day(int(time.time()))!=day:
                latch_stop(self,"new_day")
        if self.stop.is_set():
            raise Stopped(STOP_MESSAGES[stop_event(self)])

    def check(self, foreground=True):
        """每轮都检查急停与时限。可恢复的同窗平移先撤销旧输入，再核实新位置。"""
        self._check_stop()
        if time.monotonic() >= self.end:
            raise RuntimeError("已到本次运行时限")
        # 识别中即使已经切回来，也要丢弃旧画面。后台等待只核实身份、时限、停止和 F9。
        gate=vars(self).get("vine_focus")
        if (foreground and self._watch is not None and self._watch.armed.is_set() and self.game is not None
                and (gui.IsIconic(self.game.hwnd) or gui.GetForegroundWindow()!=self.game.hwnd)
                and self._watch.can_resume()):
            self._watch.pause_focus()
        if foreground and gate is not None and (gate.pending.is_set() or
                self.focus_pending.is_set() and self._shift_start is None):
            if not gate.pending.is_set():
                gate.signal()
            raise FocusChange()
        if foreground and self.focus_pending.is_set():
            self._resume_focus()
        # 牌局等待原窗口时只核对身份。手动续打不还原窗口，留给玩家自行切回。
        if not foreground and (self.auto_focus or gate is not None or session_guard.desk is not None) and type(self.game) is Game and gui.IsIconic(self.game.hwnd):
            self._bound_game()
            return
        try:
            self.game.verify(foreground)
        except FocusLost:
            # 分身启动后的只读观察不会切窗或按键。短暂失焦仅作废该次样本，交其原 17 秒观察窗处理。
            if not self.writable and self._watch is None and vars(self).get("_picture_only") is True:
                raise
            if note_focus_loss(self):
                if gate is not None:
                    raise FocusChange() from None
                if self.focus_pending.is_set():
                    self._resume_focus()
                    return
                raise FocusChange() from None
            raise
        except RuntimeError:
            # 核验客户区的瞬间可能正好最小化，只有仍绑定同一窗口才走切回流程。
            if (self._watch is not None and self._watch.can_resume()
                    and gui.IsWindow(self.game.hwnd)
                    and (foreground and gui.IsIconic(self.game.hwnd) or self._watch.loading_shift() is not None)):
                self._watch.pause_focus()
                if gate is not None and (gate.pending.is_set() or self._shift_start is None):
                    if not gate.pending.is_set():
                        gate.signal()
                    raise FocusChange() from None
                self._resume_focus()
                return
            raise

    def _forget_shift(self):
        """明确中断或原窗口身份改变，不保留任何跨代关系。"""
        self._shift_start=self._resume_read=None
        self._shift_chain=()

    def _begin_shift(self,watch,*,foreground_lost=False):
        """区分前台平移与允许自动切回的失焦。只暂存原窗身份，期间不允许读旧帧或复用输入。"""
        valid=(watch is self._watch and self.writable and type(self.game) is Game
               and self.game is vars(self).get("_guard_game") and not self.stop.is_set())
        self._resume_read=None
        self._shift_start=None
        if not valid:
            self._forget_shift()
            return
        start=self.game,self.focus_epoch
        if (self.auto_focus and not self._committing and watch.seal is not None
                and vars(self).get("vine_focus") is None and not vars(self).get("story_wait")):
            self._resume_read=start,watch.seal,self._shift_chain
        if (not foreground_lost and gui.GetForegroundWindow()==self.game.hwnd
                and not gui.IsIconic(self.game.hwnd) and watch.loading_shift() is not None):
            self._shift_start=start
        else:
            self._shift_chain=()

    def _finish_shift(self,watch):
        """调用前已核实当前客户端和窗口。只接续原任务的观察，旧点、旧帧与输入许可全部失效。"""
        start=self._shift_start
        resume,self._resume_read=self._resume_read,None
        if start is None:
            if (not resume or not self.auto_focus or self._committing or watch.seal is not resume[1]
                    or vars(self).get("vine_focus") is not None or vars(self).get("story_wait")):
                self._forget_shift()
                return
            start,_,self._shift_chain=resume
        old,epoch=start
        if (watch is not self._watch or self.stop.is_set() or self.focus_epoch!=epoch+1
                or (old.pid,old.hwnd,old.size)!=(self.game.pid,self.game.hwnd,self.game.size)
                or gui.GetForegroundWindow()!=old.hwnd or gui.IsIconic(old.hwnd)
                or self.game is not self._guard_game):
            self._forget_shift()
            return
        # 当前任务至多保留 64 个已验明的同窗身份，不含图像、按点或输入许可。
        self._shift_chain=(*self._shift_chain[-63:],start)
        # 牌桌等待器的上限、手动切回选择和中断代次不重置，只同步已确认的同一窗口。
        for key in ("vine_focus","vine_lobby_focus"):
            gate=vars(self).get(key)
            if gate is not None and gate.game==old and not gate.pending.is_set():
                gate.game=self.game
        self._shift_start=None
        self._frame=self._combat=self._outside_pointer=self._click_observation=None
        self._seek_marker=self._seek_prompt=self._menu_park=None
        self.last_frame=0.

    def same_read_scope(self,game,epoch):
        """供只读循环判断是否仍可取下一帧。旧帧即使属于同一个窗口也不得复用。"""
        if (type(game) is not Game or type(epoch) is not int or self.stop.is_set()
                or self.focus_pending.is_set() or self._shift_start is not None):
            return False
        if self.game is game and self.focus_epoch==epoch:
            return True
        return bool(self._watch and self._watch.armed.is_set() and self.game is self._guard_game
                    and (game.hwnd,game.pid,game.size)==(self.game.hwnd,self.game.pid,self.game.size)
                    and any(item is game and stamp==epoch for item,stamp in self._shift_chain))

    def same_window_after_shift(self,game,epoch):
        """仅在原窗已核准并取得新帧后接续读数。旧坐标、旧报价和重发资格不随之恢复。"""
        if not self.same_read_scope(game,epoch):
            return False
        return bool(self.game is game and self.focus_epoch==epoch
                    or self._frame is not None and self.frame_epoch==self.focus_epoch)

    def _loading_position(self,watch):
        """等待玩家松开拖动键并复核原窗口。返回假值表示位置还在变化，外层继续有界等待。"""
        candidate=watch.loading_shift()
        if candidate is None:
            return True
        # 连续两次检查间隔 100 毫秒。原位置的截图、点击授权全部失效，只重读新画面。
        buttons=(wc.VK_LBUTTON,wc.VK_RBUTTON,wc.VK_MBUTTON)
        if any(USER.GetAsyncKeyState(key)&0x8000 for key in buttons):
            self.stop.wait(.04)
            return False
        self.stop.wait(.1)
        self._check_stop()
        if watch.loading_shift()!=candidate or any(USER.GetAsyncKeyState(key)&0x8000 for key in buttons):
            return False
        watch.verify(foreground=False)
        watch.seal.verify(candidate)
        if input_mismatch(candidate) or game_pids()!={candidate.pid}:
            raise RuntimeError("加载时游戏进程或操作权限已变化，未继续")
        latest=fit_game(candidate,self.stop,self.preferences,self.log) if self.auto_focus else candidate
        watch.seal.verify(latest)
        self._check_stop()
        # 上面已用同一个看护和进程指纹核过位置，下一帧继续使用这一份绑定。
        self.game=self._guard_game=latest
        if getattr(self.run_record,"_scene_controller",None) is self:
            self.run_record._scene_frames.clear()
            self.run_record._scene_held=None
        self._click_observation=None
        self._frame=self._outside_pointer=None
        self.last_frame=0.
        self._combat=None
        self._menu_park=None
        self.log("原游戏窗口已移动，已松键并作废旧坐标，重新读取画面")
        return True

    def _resume_focus(self):
        """松键后仅切回本轮绑定的游戏，系统拒绝切换时等原窗口，F9 和运行时限始终有效。"""
        watch=self._watch
        # 离开红藤主循环时若恰好失焦，已失去本局的等待资格，不能转为通用自动抢回。
        if vars(self).get("story_wait") is True:
            # 独立小工具只在玩家自己切回后重建点击许可。绝不沿用切窗前的坐标或申请前台。
            raise FocusChange()
        # 原桌面沿用用户设置。分身未启用自动切回时只等原窗口，不抢焦点、不向其他程序输入。
        passive=not self.auto_focus and session_guard.desk is None
        gate=vars(self).get("vine_focus")
        if gate is not None and (self._shift_start is None or gate.pending.is_set()):
            if not gate.pending.is_set():
                gate.signal()
            raise FocusChange()
        if passive and self._shift_start is None:
            latch_stop(self,"focus_lost")
            raise FocusLost(STOP_MESSAGES["focus_lost"])
        if self._committing:
            raise InputPending()
        started=time.monotonic()
        self.begin_focus_recovery()
        # 如果先由看护发出失焦信号，任务线程也在此等已占用的按键安全释放。
        watch._release()
        # 松键失败会锁存停机。在获得确认前不提示已松键，也不申请恢复窗口。
        watch.verify(foreground=False)
        covered=gui.GetForegroundWindow()==self.game.hwnd and self._cover() is not None
        message=("游戏仍在前台，但客户区被遮挡，已松键，正在核实遮挡" if covered else
                 "游戏暂时失焦，已松键，"+("正在切回原游戏" if self.auto_focus else "等原游戏回到前台"))
        if self._shift_start is not None:
            message="原窗口正在平移，已松键，等位置稳定后重读"
        self.log(message+"。F9 可停止")
        notice_at=started+8
        # 立即申请一次，其后拉开间隔，不向别的窗口发按键或点击。
        while self.focus_pending.is_set():
            watch.verify(foreground=False)
            if time.monotonic()>=self.end:
                raise RuntimeError("等待游戏回到前台已达本次任务时限")
            hwnd=self.game.hwnd
            self._bound_game()
            if gate is not None and (self._shift_start is None or gate.pending.is_set()
                                     or gui.GetForegroundWindow()!=hwnd or gui.IsIconic(hwnd)):
                self._forget_shift()
                if not gate.pending.is_set():
                    gate.signal()
                raise FocusChange()
            if passive and (self._shift_start is None or gui.GetForegroundWindow()!=hwnd or gui.IsIconic(hwnd)):
                self._forget_shift()
                latch_stop(self,"focus_lost")
                raise FocusLost(STOP_MESSAGES["focus_lost"])
            if watch.busy():
                # 不争抢系统切换器。此后若又有键鼠活动，本次只等本人切回。
                self.stop.wait(.025)
                continue
            try:
                if not self._loading_position(watch):
                    continue
            except WindowMoved:
                # 刚确认位置稳定又发生纯平移，仍在同一时限、松键和撤权状态下重新测量。
                self._check_stop()
                continue
            foreground=gui.GetForegroundWindow()==hwnd and not gui.IsIconic(hwnd)
            current_cover=foreground and self._focus_cover() is not None
            if time.monotonic()>=notice_at or current_cover!=covered:
                covered=current_cover
                notice_at=time.monotonic()+15
                if covered:
                    self.log("游戏仍被遮挡，已等待 %d 秒。请移开悬浮窗，未向游戏输入，F9 可停止"%int(time.monotonic()-started))
                elif gui.GetForegroundWindow()!=hwnd:
                    self.log("正在等待原游戏回到前台，尚未恢复操作。F9 可停止")
            if (self.auto_focus and self._shift_start is None and (not foreground or current_cover)
                    and self._focus_due()):
                try:
                    self._activate_game()
                except RuntimeError:
                    self._check_stop()
                    if watch.loading_shift() is not None:
                        continue
                    raise
            if foreground and not current_cover:
                # 让焦点动画完成一帧，期间 F9 仍由独立看护和停止事件处理。
                if self.stop.wait(.06):
                    self.check(False)
                if gui.GetForegroundWindow()==hwnd and not gui.IsIconic(hwnd) and self._focus_cover() is None:
                    # 恢复后再核对原进程与客户端，切窗后不能继承先前按键的授权。
                    try:
                        self.game.verify(False)
                        if watch.seal is not None:
                            watch.seal.verify(self.game)
                    except WindowMoved:
                        continue
                    except RuntimeError:
                        if gui.IsIconic(hwnd):
                            continue
                        raise
                    # 不能在恢复里递归等待第二次切窗。重新武装后若又失焦，仍在本循环处理。
                    self._check_stop()
                    with watch.focus_lock:
                        self._finish_shift(watch)
                        self.focus_pending.clear()
                        watch.armed.set()
                    if (gui.GetForegroundWindow()!=hwnd or gui.IsIconic(hwnd) or self.focus_pending.is_set()
                            or self._cover() is not None):
                        watch.pause_focus()
                        continue
                    # 原点发生变化后，窗外日志也改用同一次复核过的新位置。投递 UI 事件不授予输入。
                    notify=vars(self).get("on_update")
                    if (notify and self.writable and getattr(self.preferences,"show_progress",False)
                            and self._shift_chain and self.frame_epoch!=self.focus_epoch):
                        notify("window",self.game)
                    elapsed=time.monotonic()-started
                    self.focus_waited+=elapsed
                    self.log(f"原游戏已在前台且无遮挡，暂停 {elapsed:.2f} 秒，重新识别当前页面")
                    return
            self.stop.wait(.04)

    @task_timing.measure("wait")
    def wait(self, seconds):
        """将等待拆成最多 20 毫秒一段，及时响应停止和失焦。"""
        until = time.monotonic() + seconds
        while True:
            self.check()
            left = until - time.monotonic()
            if left <= 0:
                return
            self.stop.wait(min(left, .02))

    def _bound_game(self):
        """用原窗口句柄、进程号和窗口类限制恢复范围，最小化也能核对。"""
        hwnd=self.game.hwnd
        if (not gui.IsWindow(hwnd) or win32process.GetWindowThreadProcessId(hwnd)[1]!=self.game.pid
                or gui.GetClassName(hwnd)!="UnrealWindow"):
            raise RuntimeError("游戏窗口已变更，未尝试接管其他进程")

    def begin_focus_recovery(self):
        """一次真实失焦只开一次恢复窗口，连续通知、空帧和鼠标移动都不刷新次数。"""
        self._focus_tries=0
        self._focus_after=0.
        self._caption_sent=0
        self._caption_origin=None
        self._caption_after=0.
        self._focus_refused=False
        self._caption_checks=0
        self._caption_probes=0
        self._focus_requests=0
        self._focus_reason="等待前台"

    def _focus_due(self):
        """分身原窗加载时可能暂不响应。探查次数仅负责退避，实际标题栏点击仍最多两次。"""
        now=time.monotonic()
        caption=session_guard.desk is not None and self._caption_sent<2
        return (self._focus_tries<3 or caption) and self._focus_after<=now<self.end

    def _caption_available(self,front,manual):
        """发出前和托管短锁内共用。首次可定位，补点只认延时后仍然未生效的同一分身与原前台。"""
        return (not self._caption_sent or
                self._caption_sent==1 and not manual and session_guard.desk is not None
                and self._caption_origin==(front,self.game.hwnd,self.focus_epoch)
                and time.monotonic()>=self._caption_after)

    def _caption_allowed(self,front):
        """原分身内部的置顶小窗未遮住游戏时，仍可恢复原窗。系统对话框、菜单和游戏弹窗不点。"""
        hwnd=self.game.hwnd
        if not front or _can_raise(front,switching=True,original=hwnd):
            return True
        return _free_caption_front(front,hwnd) and self._focus_cover() is None

    def _avoid_start_cover(self,watch,other):
        """仅首次接管的分身。只挪原游戏到同屏最近的可用位置，保持层次和焦点不变。"""
        if (not other or session_guard.desk is None or self._start_shift_requested or self.phase!="foreground"
                or self._frame is not None or self.actions or self.delivered or self.camera_segments
                or watch.armed.is_set() or self._shift_start is not None
                or watch._busy() or watch._result_pending() or self.game is not self._guard_game
                or getattr(self.stop,"_maid49_manual",None) is not None):
            return False
        if not self._start_cover_reported and not self.focus_pending.is_set() and not self._focus_refused:
            # 首个可用业务帧尚未取得，不能把遮挡窗口或别的应用截进游戏日志。
            self._start_cover_reported=True
            incidents.signal(self,"blocked",frame=_NO_CAPTURE,text_only=True,paused=True)
        from modules.session.preflight import game_launcher
        game=self.game
        hwnd=game.hwnd
        # 实际命中可能是小窗内部控件。只核根窗和位置，不读外部标题、画面或文本。
        owner=other
        for _ in range(16):
            if not owner or not gui.IsWindow(owner):
                return False
            if not gui.GetWindowLong(owner,wc.GWL_STYLE)&wc.WS_CHILD:
                break
            owner=gui.GetParent(owner)
        else:
            return False

        front=gui.GetForegroundWindow()
        pending=self.focus_pending.is_set()
        # 小窗先占焦时只允许保持它的前台状态。若首次武装过程中才出现遮挡，
        # 只在原游戏仍为前台、已撤权且尚无首帧和任何输入时沿用本次避让机会。
        if front not in (hwnd,owner) or (pending and front!=hwnd):
            return False

        def unobtrusive():
            """过滤菜单、系统交互和游戏自带弹窗，只对实际遮挡的外部独立置顶窗避让。"""
            return (gui.GetForegroundWindow()==front and gui.IsWindowEnabled(hwnd)
                    and game_launcher._ACTIVE_POPUP(hwnd)==hwnd and not gui.IsIconic(hwnd)
                    and gui.IsWindowVisible(owner) and not gui.IsIconic(owner)
                    and _free_caption_front(owner,hwnd) and not _shell_surface(owner))

        if not unobtrusive():
            return False
        stamp=game_launcher.input_stamp()
        if not stamp or stamp[1]<game_launcher._DESK_QUIET or watch.busy():
            return False
        left,top,right,bottom=frame=gui.GetWindowRect(hwnd)
        x,y,r,b=overlay=gui.GetWindowRect(owner)
        w,h=right-left,bottom-top
        if w<=0 or h<=0 or not (x<right and left<r and y<bottom and top<b):
            return False
        # 用客户区中心确定原屏。源窗口的边框可能越界，只有目标外框须完整落在工作区内。
        cx,cy=game.origin[0]+game.size[0]//2,game.origin[1]+game.size[1]//2
        homes=[]
        for hm,_,_ in win32api.EnumDisplayMonitors():
            monitor=win32api.GetMonitorInfo(hm)
            l,t,u,v=monitor["Monitor"]
            if l<=cx<u and t<=cy<v:
                homes.append(monitor["Work"])
        if len(homes)!=1:
            return False
        a,c,e,f=homes[0]
        if w>e-a or h>f-c:
            return False
        # 只在本次确有遮挡时找空位。多个置顶小窗一起考虑，不来回搬动。
        blocks={overlay}
        win=hwnd
        for _ in range(256):
            self._check_stop()
            win=gui.GetWindow(win,wc.GW_HWNDPREV)
            if not win:
                break
            if (win==owner or not gui.IsWindowVisible(win) or gui.IsIconic(win)
                    or not gui.GetWindowLong(win,wc.GWL_EXSTYLE)&wc.WS_EX_TOPMOST):
                continue
            l,t,u,v=rect=gui.GetWindowRect(win)
            if (l<u and t<v and l<e and u>a and t<f and v>c and u-l<e-a and v-t<f-c
                    and _free_caption_front(win,hwnd) and not _shell_surface(win)):
                blocks.add(rect)
        xs={min(max(a,left),e-w),a,e-w}
        ys={min(max(c,top),f-h),c,f-h}
        for l,t,u,v in blocks:
            xs.update((l-w,u))
            ys.update((t-h,v))
        options=[]
        for nx in xs:
            self._check_stop()
            if a<=nx<=e-w:
                options.extend((nx,ny) for ny in ys if c<=ny<=f-h and all(
                    nx+w<=l or nx>=u or ny+h<=t or ny>=v for l,t,u,v in blocks))
        if not options:
            return False
        nx,ny=min(options,key=lambda p:(abs(p[0]-left)+abs(p[1]-top),p))
        # 复用看护已经核准的同一实例，不重新哈希完整游戏。窗口或输入有变化就丢弃此次计算。
        watch.verify(foreground=False)
        watch.seal.verify(game)
        if (watch.armed.is_set() or watch._busy() or watch.busy() or watch.release_error is not None
                or self.focus_pending.is_set()!=pending or game_pids()!={game.pid} or input_mismatch(game)
                or not unobtrusive() or gui.GetWindowRect(hwnd)!=frame or gui.GetWindowRect(owner)!=overlay
                or self._focus_cover()!=other or (game_launcher.input_stamp() or (None,))[0]!=stamp[0]):
            return False
        self._check_stop()
        if time.monotonic()>=self.end:
            return False
        # 异步请求不阻塞 F9。不更新绑定、不给输入许可。位移由 check → loading_shift → _loading_position
        # 统一复核；即使请求被系统忽略，外层也必须先核实无遮挡才能取第一帧。
        gui.SetWindowPos(hwnd,0,nx,ny,0,0,wc.SWP_NOSIZE|wc.SWP_NOZORDER|wc.SWP_NOACTIVATE
                         |wc.SWP_NOOWNERZORDER|wc.SWP_ASYNCWINDOWPOS)
        self._start_shift_requested=True
        self.log("分身有小窗遮挡，已请求平移原游戏，等待核实新画面")
        return True

    def _activate_game(self,*,manual=False):
        """只调整本轮原游戏。手动请求不启用自动模式，恢复成功由外层核对真实前台。"""
        from modules.session.preflight.game_launcher import _ACTIVE_POPUP
        watch=self._watch
        gate=vars(self).get("vine_focus")
        if watch and watch.ctx is self and watch.busy():
            self._focus_reason="等待已有按键松开"
            self._focus_after=time.monotonic()+.10
            return
        if (not self.writable or watch is None or watch.ctx is not self or self._committing
                or watch.held.active or watch.release_error is not None
                or vars(self).get("story_wait") or (manual and gate is None)
                or not manual and (not self.auto_focus or not self._focus_due())):
            return
        hwnd=self.game.hwnd
        self._bound_game()
        _focus_desktop(self.game)
        foreground=gui.GetForegroundWindow()
        caption_only=bool(foreground and foreground!=hwnd and not _can_raise(foreground,switching=True,original=hwnd))
        popup=not gui.IsWindowEnabled(hwnd) or _ACTIVE_POPUP(hwnd)!=hwnd
        if popup or caption_only and not self._caption_allowed(foreground):
            if popup:
                self._focus_reason="原游戏有弹窗或尚未可用"
            else:
                from modules.session.preflight.game_launcher import _focus_state
                # 只输出固定类别，便于区分桌面、外部交互与游戏确实被挡，不记录其他应用标题或路径。
                cover=self._focus_cover()
                if not manual and gate is None and cover and _free_caption_front(foreground,hwnd):
                    try:
                        if self._avoid_start_cover(watch,cover):
                            self._focus_after=time.monotonic()+.20
                            return
                    except (WindowPending,WindowMoved,pywintypes.error) as exc:
                        self._check_stop()
                        incidents.signal(self,"blocked",frame=_NO_CAPTURE,error=exc,text_only=True,paused=True)
                        self._bound_game()
                self._focus_reason=_focus_state(foreground)[1]+("，游戏区域被挡" if cover is not None
                                                               else "，暂不能使用原窗口标题栏")
            if not manual:
                # 遇到系统弹窗不争夺前台，避免按普通 40 毫秒观察周期反复查同一窗口。
                self._focus_after=time.monotonic()+.65
            return
        iconic=gui.IsIconic(hwnd)
        if not iconic:
            try:
                watch.seal.verify(self.game)
            except WindowMoved:
                self._check_stop()
                if watch.loading_shift() is None:
                    raise
                # 异步平移也可能刚好在本轮 check(False) 之后生效。下一轮仍走原窗重绑。
                return
        self._check_stop()
        if watch.busy() or gui.GetForegroundWindow()!=foreground:
            return
        # 还原、置前、遮挡恢复用同一个节奏。零散移鼠不撤销本轮许可，也不触发新一轮请求。
        if not manual:
            if caption_only or self._focus_tries>=3:
                # 只读标题栏不消耗普通前台请求。若遮挡已自行消失，仍可按原预算请求激活。
                self._caption_checks+=1
                self._focus_after=time.monotonic()+min(4.,self._caption_checks)
                caption_only=True
            else:
                self._focus_after=time.monotonic()+(.20 if not self._focus_tries else .65)
                self._focus_tries+=1
        try:
            if iconic:
                if caption_only:
                    self._focus_reason="原窗口仍最小化"
                    return
                self._focus_requests+=1
                _restore_original(self.game,self.stop,watch.seal.identity)
                return
            if foreground!=hwnd:
                # 请求返回值并不代替前台核实。先恢复普通层次，再按原窗标题核实结果。
                if not caption_only:
                    self._focus_reason="已申请切回，等待系统确认"
                    self._focus_requests+=1
                    accepted=USER.SetForegroundWindow(ct.c_void_p(hwnd))
                    if gui.GetForegroundWindow()==hwnd or accepted and not manual and self._focus_tries<3:
                        return
                if not self._focus_refused:
                    self._focus_refused=True
                    if not self.focus_pending.is_set():
                        incidents.signal(self,"blocked",frame=_NO_CAPTURE,text_only=True,paused=True)
                    self.log("正在重新定位分身内原游戏的标题栏，F9 可停止" if caption_only else
                             "系统暂未接受切回请求，正在恢复原窗口层次，F9 可停止")
                if not manual and not caption_only and self._focus_tries<2:
                    return
                if not self._caption_available(foreground,manual):
                    return
                self._check_stop()
                if watch.busy() or gui.GetForegroundWindow()!=foreground or gui.IsIconic(hwnd):
                    return
                if not self._caption_allowed(foreground):
                    return
                if not manual and not caption_only and self._focus_tries==2:
                    # 异步置前只改变同桌面原窗的普通层次，无须一直置顶。第三次按实测遮挡决定是否能操作。
                    gui.SetWindowPos(hwnd,wc.HWND_TOP,0,0,0,0,wc.SWP_NOMOVE|wc.SWP_NOSIZE|wc.SWP_NOACTIVATE
                                     |wc.SWP_NOOWNERZORDER|wc.SWP_ASYNCWINDOWPOS)
                    return
                self._focus_reason="正在核对原窗口的空白标题栏"
                self._caption_probes+=1
                if watch.restore_caption(foreground,manual=manual):
                    self._caption_sent+=1
                    self._caption_origin=(foreground,hwnd,self.focus_epoch)
                    self._caption_after=time.monotonic()+max(1.,USER.GetDoubleClickTime()/1000+.15)
                    self._focus_after=self._caption_after
                    self._focus_reason="已点标题栏，等待前台回执"
                    self.log("已单击原游戏标题栏，等待核实前台和当前画面")
                else:
                    self._focus_reason="标题栏暂不可用或未响应，未点击"
                return
            # 已在前台但被普通窗口局部盖住，才允许只调整游戏本身的普通层次。
            self._focus_reason="游戏窗口有遮挡，等待露出"
            other=self._focus_cover()
            if not manual and gate is None and self._avoid_start_cover(watch,other):
                return
            if caption_only or not _can_raise(other):
                return
            self._check_stop()
            if gui.GetForegroundWindow()==hwnd and not gui.IsIconic(hwnd) and not watch.busy():
                gui.SetWindowPos(hwnd,wc.HWND_TOP,0,0,0,0,wc.SWP_NOMOVE|wc.SWP_NOSIZE|wc.SWP_NOACTIVATE
                                 |wc.SWP_NOOWNERZORDER|wc.SWP_ASYNCWINDOWPOS)
        except (WindowPending,WindowMoved,pywintypes.error) as exc:
            self._check_stop()
            incidents.signal(self,"blocked",frame=_NO_CAPTURE,error=exc,text_only=True,paused=True)
            self._bound_game()

    def request_focus(self,*,manual=False):
        """申请本轮原游戏前台。切换失败保留窗口和当前任务，不向前台其他程序发键。"""
        if not self.writable:
            raise RuntimeError("只读检查不会改变游戏前台状态")
        protect(self).verify(foreground=False)
        self.check(False)
        if (gui.GetForegroundWindow()!=self.game.hwnd or gui.IsIconic(self.game.hwnd)
                or self._focus_cover() is not None):
            self._activate_game(manual=manual)

    def _cover(self):
        """核对客户区和本次确实被挡的局部区域。使用客户区坐标，原窗移动后按新位置重算。"""
        for x,y in ((8,8),(1911,8),(8,1071),(1911,1071),(960,540),*self._covered_points):
            owner=gui.WindowFromPoint(self.game.point(x,y))
            if owner!=self.game.hwnd:
                return owner or 0
        return None

    def _focus_cover(self):
        """只在取得前台时补查实际相交的小窗，常规读帧和临按仍用局部快查。"""
        other=self._cover()
        if other is not None:
            return other
        left,top=self.game.origin
        right,bottom=left+self.game.size[0],top+self.game.size[1]
        win=self.game.hwnd
        # 沿用现场可见性检查的遍历上限。只读交叠区域命中窗口，不取其他应用画面或标题。
        for _ in range(256):
            if self.stop.is_set():
                self._check_stop()
            try:
                win=gui.GetWindow(win,wc.GW_HWNDPREV)
                if not win:
                    return None
                if not gui.IsWindowVisible(win) or gui.IsIconic(win):
                    continue
                a,b,c,d=gui.GetWindowRect(win)
                x,y,r,s=max(a,left),max(b,top),min(c,right),min(d,bottom)
                if x<r and y<s:
                    owner=gui.WindowFromPoint(((x+r-1)//2,(y+s-1)//2))
                    if owner!=self.game.hwnd:
                        return owner or 0
            except pywintypes.error as exc:
                if exc.winerror==1400 and not gui.IsWindow(win):
                    return 0
                raise
        return 0

    def focus(self, seconds=20):
        """仅取得原游戏前台且无遮挡后武装看护。有限申请后等本人切回，沿用任务总时限。"""
        watch=protect(self) if self.writable else None
        retry=bool(watch and self.auto_focus and vars(self).get("vine_focus") is None)
        if gui.GetForegroundWindow()!=self.game.hwnd:
            self.log("正在切回游戏，F9 可停止" if retry else f"请在 {seconds} 秒内切回游戏，F9 可立即停止")
        # 自动模式不因手动交接的 20 秒倒计时退回控制台，沿用本轮任务的总时限。
        until = self.end if watch and self.auto_focus else time.monotonic()+seconds
        # Windows 可能暂时拒绝窗口激活。八秒仍不在前台时告知原因，每半分钟最多提示一次。
        # 仅重试正常激活请求，不能向当前的其他应用发送按键或点击。
        notice_at=time.monotonic()+8
        while time.monotonic() < until:
            self.check(False)
            if (gui.GetForegroundWindow()==self.game.hwnd and not gui.IsIconic(self.game.hwnd)
                    and self._focus_cover() is None):
                if watch is not None:
                    watch.acquire()
                self.wait(.12)
                if (gui.GetForegroundWindow()==self.game.hwnd and not gui.IsIconic(self.game.hwnd)
                        and self._focus_cover() is None):
                    return
                if watch is not None:
                    watch.pause_focus()
                    self.check()
                    return
            if vars(self).get("vine_focus") is not None and watch is not None and self.auto_focus:
                watch.pause_focus()
                self.check()
                return
            if retry and time.monotonic()>=notice_at:
                notice_at=time.monotonic()+30
                self.log(f"正在切回游戏 · {self._focus_reason} · 已申请 {self._focus_requests} 次"
                         f" · 标题探查 {self._caption_probes} 次 · 实点 {self._caption_sent} 次，F9 可停止")
            if retry and self._focus_due():
                watch.verify(foreground=False)
                self._activate_game()
            self.stop.wait(.05)
        raise RuntimeError("等待游戏到前台超时")

    @task_timing.measure("capture")
    def _capture(self,bounds):
        """从已验证的物理屏幕区域取 BGR。采集错误才回退，切窗、遮挡或 F9 由外层直接中止。"""
        def complete(token,bgr):
            l,t,r,b=bounds
            if bgr.shape!=(b-t,r-l,3):
                raise OSError("采集尺寸与本次物理取景不符，未将裁缺画面缩放为客户区")
            incidents.after_capture(self,token,bgr)

        def failed(error):
            # 采集器没有交出可核实的图。窄条也不附上一张业务图，尤其不能带入账号区。
            if self._watch is not None:
                self._watch.note_block("exception",_NO_CAPTURE,error)
            else:
                incidents.signal(self,"exception",frame=_NO_CAPTURE,error=error)

        game,epoch=self.game,self.focus_epoch
        token=incidents.before_capture(self,bounds)
        if self.fast_capture:
            try:
                # 1080p 实测 MSS 中位约 24 毫秒，Pillow 约 63 毫秒。局部 256×68 约 6 毫秒。
                with MSS() as source:
                    pixels=np.asarray(source.grab(bounds))
                    bgr=cv2.cvtColor(pixels,cv2.COLOR_BGRA2BGR)
                complete(token,bgr)
                return bgr
            except Exception as error:
                failed(error)
                if not isinstance(error,(OSError,ScreenShotError,cv2.error)):
                    raise
                self.fast_capture=False
                if not self._committing and not (self._watch and self._watch.held and self._watch.held.active):
                    self.log("客户区快速截屏暂不可用，本次改用兼容截屏")
                self.check()
                # 兼容采集前可能已经完成了同窗恢复。三处调用方都要先核原代次，重算客户区。
                if self.focus_epoch!=epoch:
                    return None
                if self.game is not game:
                    raise retrying.FrameChanged("客户区绑定已变化，未使用旧取景范围") from error
                token=incidents.before_capture(self,bounds)
        try:
            rgb=ImageGrab.grab(bounds,all_screens=True)
            bgr=cv2.cvtColor(np.asarray(rgb),cv2.COLOR_RGB2BGR)
            complete(token,bgr)
        except Exception as error:
            failed(error)
            raise
        return bgr

    def _strip(self,box,shape):
        """仅读取游戏内指定小框。传入 1080p 边界和输出尺寸，切窗期间采到的图一律丢弃。"""
        left,top,right,bottom=box
        local=((left,top),(right-1,top),(left,bottom-1),(right-1,bottom-1),((left+right)//2,(top+bottom)//2))
        # 账户标识与交互提示共用同一处理，先后都检查区域归属，绝不把其他窗口送进识别器。
        # 切回原窗口期间可能重新核实了加载页的位置，每次补读都按新原点计算区域。
        while True:
            self.check()
            epoch=self.focus_epoch
            points=tuple(self.game.point(x,y) for x,y in local)
            x,y=self.game.origin
            w,h=self.game.size
            # 先向外取齐原图像素，再从同一全局坐标系采样。分开四舍五入两端会丢掉端点，
            # 直接缩放取整后的局部框又会在整帧与局部帧之间引入不同的比例。
            (l,t,r,b),matrix=position.strip_transform((w,h),box,shape)
            bounds=(x+l,y+t,x+r,y+b)
            # 1080p 下映射角点与实际裁框角点重合。去重只在本次取图内，前后仍分别查遮挡。
            points=tuple(dict.fromkeys(points+((x+l,y+t),(x+r-1,y+t),(x+l,y+b-1),(x+r-1,y+b-1))))
            if any(gui.WindowFromPoint(p)!=self.game.hwnd for p in points):
                self._obscured(local)
                continue
            band=self._capture(bounds)
            if band is None:
                continue
            self.check()
            if epoch==self.focus_epoch and all(gui.WindowFromPoint(p)==self.game.hwnd for p in points):
                if (w,h)==SIZE and band.shape[1::-1]==shape:
                    return band
                return cv2.warpAffine(band,np.asarray(matrix,np.float64),shape,flags=cv2.INTER_LINEAR|cv2.WARP_INVERSE_MAP,
                                      borderMode=cv2.BORDER_REPLICATE)
            if epoch==self.focus_epoch:
                self._obscured(local)

    def interaction_strip(self):
        """战后行走时只读 F 键与文字所在的 256×68 区域，只能让移动提前结束。"""
        return self._strip((912,530,1168,598),(256,68))

    def interaction_search_strip(self):
        """以原 256×68 交互条为基准，向四边按全局容差取景。只有本次战后 F 提示可消费这张局部图。"""
        box=position.expand(position.INTERACTION_FIELD)
        return self._strip(box,(box[2]-box[0],box[3]-box[1]))

    def account_search_strip(self):
        """专供核号器使用的瞬时小图，不放入通用帧、报错日志或调试图。"""
        box=position.expand(position.UID_FIELD)
        return self._strip(box,(box[2]-box[0],box[3]-box[1]))

    def account_strip(self):
        """只供内存中匹配游戏编号，不改变通用遮罩或输入时限。"""
        return self._strip((0,1035,420,1080),(420,45))

    def guard_login_reward(self,frame=None):
        """传入当前帧或先读花章。仅明确启用的任务可领，返回真表示领取后已重新核实原窗口。"""
        from modules.control.vision import vision
        if frame is None:
            # 只检查花章周围，缺少蓝色图形时不取整页。
            box=position.expand((814,282,862,330))
            if vision.emblem_center(self._strip(box,(box[2]-box[0],box[3]-box[1]))) is None:
                return False
            # 不复用编号小块，独立诊断路径只取遮罩后的原窗口，不触发教学处理或切窗。
            frame=self.diagnostic_frame()
        days=vision.login_reward_days(frame)
        if days is None:
            # 旧任务被中断时可能只留下领后页面。没有原任务凭据时只提示，不把它当成新卡或账号缺失。
            if vision.login_offset(frame) is not None:
                from modules.daily_rewards import monthly
                if monthly.prize_days(frame) is not None:
                    raise vision.ResourcePrompt("游戏已显示月卡奖励回执，当前任务没有发起本次领取")
            return False
        self.check()
        if vars(self).get("_reconnecting"):
            raise vision.ResourcePrompt("重连时出现月卡，账号尚未重新核实，请手动处理")
        if not self.writable or vars(self).get("auto_monthly") is not True:
            raise vision.ResourcePrompt("月卡领取页挡住游戏，本次任务未启用自动领取")
        from modules.daily_rewards import monthly
        return monthly.collect(self,days)

    def tier_strip(self):
        """只补读普通选阶的右上精力与右栏标题。原帧仍用于按下前独立复核，切窗后的补帧作废。"""
        return self._strip((1430,36,1740,157),(310,121))

    def _obscured(self,points=()):
        """局部遮挡必须等同一块恢复。仅保存客户区内的采样点，既不读被挡的图，也不发按键。"""
        if self._watch is not None and self._watch.can_resume():
            old=self._covered_points
            self._covered_points=tuple(points)
            try:
                self._watch.pause_focus()
                self.check()
                return
            finally:
                self._covered_points=old
        raise Obscured("游戏客户区被遮挡或超出屏幕，请移开其他窗口")

    def _pixels(self):
        """只截取前台游戏客户区，遮挡或截取期间切窗即丢弃，屏蔽左下角账号区。"""
        # 截图横跨切窗时直接作废并重抓。切回前不对其他应用画面做任何识别。
        while True:
            self.check()
            epoch=self.focus_epoch
            # 平移、遮挡和失焦后只按本轮最新核实的位置重抓。
            x,y=self.game.origin
            w,h=self.game.size
            if self._cover() is not None:
                self._obscured()
                continue
            try:
                pixels=self._capture((x,y,x+w,y+h))
                if pixels is None:
                    continue
            except Exception:
                if getattr(self.run_record,"_scene_controller",None) is self:
                    self.run_record._scene_frames.clear()
                self._frame=None
                raise
            self.check()
            if epoch==self.focus_epoch and self._cover() is None:
                break
        # 同一已核实进城组中的纯黑过场也是有效新帧。仅接受原尺寸的真实客户区，其他流程仍拒绝空帧。
        if vars(self).get("_city_series") is not None:
            from modules.session.launcher import city_entry
            if city_entry.entry_active(self) and pixels.shape==(SIZE[1],SIZE[0],3):
                pixels[1035:,:420]=0
                incidents.observed(self,pixels)
                return pixels
        try:
            bgr = normalize(pixels)
        except Exception as error:
            # 暗场只给本轮诊断。取样失败须作废旧图，不能把收到的暗图用于动作证明。
            self._frame=None
            incidents.unreadable(self,pixels,error)
            raise
        if not self.writable and vars(self).get("_picture_only") is True:
            # 分身核图只需确认画面可读。与 picture.confirm_picture、报错存图使用同一扩展遮号范围。
            l,t,r,b=position.UID_MASK
            bgr[t:b,l:r]=0
        else:
            # 正常业务仍需读取左下角可移动的菜单控件。扩大遮罩在留图前另做，不裁掉业务原图。
            bgr[1035:, :420] = 0
        incidents.observed(self,bgr,source=pixels)
        return bgr

    def diagnostic_frame(self):
        """返回当前前台游戏的只读诊断图。继承剩余时限和急停，窗口切换、遮挡或超时即放弃。"""
        # 诊断不能调用当前可写控制器的 frame，否则会重启教学纠错，甚至在异常处理中抢回焦点。
        # 只读控制器没有输入看护或自动聚焦，复用原来的窗口校验、客户区裁剪与账号遮罩。
        remaining=self.end-time.monotonic()
        if remaining<=0 or self.focus_pending.is_set():
            raise RuntimeError("原任务已超时或失焦，未取诊断图")
        observer=Controller(self.game,self.stop,self.log,writable=False,timeout=remaining)
        try:
            return observer._pixels()
        finally:
            # 诊断控制器无输入许可，但与正式任务共用一次急停。只转交它先锁存的固定原因。
            if hasattr(observer,"stop_reason"):
                self.stop_reason=stop_event(observer)

    def frame(self):
        """取得新画面。可操作任务在正常页面识别前统一处理金边教学，不把覆盖层交给旧动作。"""
        frame=self._fresh_frame()
        # 只读、持键、拖动、消费和未建立看护的阶段均不能插入点击。松键后下一帧再处理。
        # 开局核号的补读只允许受控导航，不在此期间插入剧情或教学点击。
        if (not self.writable or not self._watch or self._committing or vars(self).get("_reconnecting")
                or vars(self).get("_account_pages") or self.phase=="account_switch"
                or self.phase=="lesson_card" or vars(self).get("_monthly")
                or self._watch.held.active or vars(self).get("_payment") or vars(self).get("_brewing")):
            return frame
        # 任务内由现有控制器依次执行，读数、核账、持键和授权撤销阶段不插入小工具输入。
        if vars(self).get("story_allowed"):
            from modules.management.tools import story_skip
            frame=story_skip.handle(self,frame)
        from modules.control.vision import vision
        card=vision.lesson_card(frame)
        if not card:
            return frame
        from modules.recovery import lessons
        return lessons.handle(self,frame,card)

    def can_reuse(self,frame):
        """只在同窗、同一物理采集且之后没有送出操作时复用。"""
        return (frame is not None and frame is self._frame and self.frame_epoch==self.focus_epoch
                and self.last_frame and self.last_frame>=getattr(self._watch,"idle_valid_after",0.)
                and incidents.frame_clear(self,frame))

    def _fresh_frame(self,*,observe_only=False):
        """记录新画面并作废上次判定。observe_only 为原动作的补读，期间不自动插入任何其他输入。"""
        # 静态按钮松开时已将指针让到空处。只有紧接着的首次业务取图需要等悬停淡出。
        # 不进入临按看护取图，不在拖动、计时工序或战斗时移动指针。
        fade=vars(self).pop("_read_after_park",None)
        if (fade and self.game is fade[0] and self.focus_epoch==fade[1] and not self.focus_pending.is_set()
                and self._watch and not self._watch.held.active and not self._committing):
            left=fade[2]-time.monotonic()
            if left>0:
                self.wait(left)
        while True:
            epoch=self.focus_epoch
            began=time.monotonic()
            self._frame=self._pixels()
            if epoch==self.focus_epoch and began>=getattr(self._watch,"idle_valid_after",0.):
                self.frame_epoch=epoch
                break
        self._frame.setflags(write=False)
        self._combat=None
        self._menu_mark=None
        self._seek_marker=None
        self._seek_prompt=None
        self.last_frame=time.monotonic()
        if self.phase=="account_switch":
            # 登录面板没有月卡、教学或剧情动作。交还进城流程后才恢复原处理。
            return self._frame
        if vars(self).get("_city_series") is not None:
            # 进城连点期间只取图。若已出现月卡，先撤销余下点击，后续正式预检再按原授权独立核实。
            return self._frame
        # 换日可能出现在导航中。领取模块正在回读时不能递归进入，返回的必须是处理后的新帧。
        if self.writable and observe_only:
            from modules.control.vision import vision
            # 重建旧意图时不能插入月卡、教学或跳过。若此时页面已切换，先交原业务重新辨认。
            if vision.login_reward_days(self._frame) is not None:
                raise vision.MonthlyArrival("重新定位时已出现月卡页，未向旧位置输入")
        elif self.writable and vars(self).get("_monthly") is None:
            self.guard_login_reward(self._frame)
        return self._frame

    def _navigation_missing(self,message):
        """普通入口读尽后由已登记的原导航段决定能否退层，不在控制器重放动作。"""
        from modules.control import screen_guard
        from modules.control.vision import vision
        from modules.recovery import menu_recovery
        watch=self._watch
        if (vars(self).get("_opening_route") and self.phase in vision.NAVIGATION and self.phase!="book_exit"
                and not vars(self).get("_return_intent") and not self._committing
                and not self.focus_pending.is_set() and not self.stop.is_set()
                and watch and watch.held is not None and not watch.held.active
                and not clicks.delivery_unknown(self) and not clicks.pending_store(self)
                and screen_guard._navigation_clear(self) and not watch._result_pending()):
            action=watch.pending_click()
            if action is None or not action.restricted and clicks.unsent(self,action):
                return menu_recovery.Unreadable(message)
        return RuntimeError(message)

    def _recheck_input(self,error,count,code=None,point=None):
        """在托管锁外接收未发出的冲突或读图失败。返回本动作已重建次数，绝不回调业务或发送按键。"""
        from modules.recovery import supervisor as recovery
        from modules.control.vision import vision
        self.check()
        watch=self._watch
        watch.proof=watch.confirmed=watch.target=None
        if self.phase.startswith("hotel_") and vars(self).get("task_id")=="hotel":
            from modules.control import screen_guard
            # 旅馆有独立的房间和送达回执。撤回未送达的意图，让本步骤按当前页重建，不能在通用层重放。
            if watch.held.active:
                watch._release()
                watch.verify(foreground=False)
            journal=vars(self).get("journal")
            action=getattr(self,"hotel_action",None)
            if (self._committing or vars(self).get("hotel_sent") or not journal or journal.broken
                    or action is None or journal.pending_send or self.focus_pending.is_set()):
                raise RuntimeError("旅馆原动作结果待核对，保留当前进度") from error
            if self.frame_epoch!=self.focus_epoch:
                raise screen_guard.NavChanged("旅馆窗口刚恢复，重新识别当前步骤") from error
            screen_guard.reobserve(action.kind,ctx=self)
        if isinstance(error,RefreshInput) and self.phase=="case_party":
            # 周本只有一份未提交的开战意图。沿用看护已冻结的本关、队伍、16 秒截止及剩余补读次数。
            # 直接返回看护做整条证明，不能再按背景轮廓或另发一次开始来判断。
            start=watch.case_start
            if (start is None or point is None or point!=start.point or point!=vars(self).get("_case_party_point")
                    or code!=wc.VK_LBUTTON
                    or self._committing or watch.held.active or not start.matches(self,watch.pending_click())):
                raise retrying.FrameChanged("周本开始凭据变化，未重新定位") from error
            start.budget[0]=max(count,start.budget[0])
            incidents.signal(self,"motion",frame=self._frame,error=error,attempt=start.budget[0]+1)
            watch._rebuild_static(self,error.__cause__ or error)
            start.check(self,watch.pending_click())
            return start.budget[0]
        # 同一个未发动作中，鼠标重新定位和内部控件重建共用一份补读次数。按键冲突本身只等松手。
        outer=vars(self).get("_read_budget")
        budget=outer if outer is not None else [count]
        self._read_budget=budget
        try:
            # 原菜单目标未变但指针回弹也占用本动作的补读次数。不能当成等本人松键，每次从零开始。
            pointer=vars(self).get("_menu_mark") is not None and getattr(error,"_nav_offset",None) is not None
            if isinstance(error,RefreshInput) or pointer:
                if not pointer:  # 实鼠偏移已经由 before_down 记录过原临按帧与差值。
                    incidents.signal(self,"motion",error=error,attempt=budget[0]+1)
                name=recovery.STAGE_NAMES.get(self.phase,"操作入口")
                if not retrying.wait_retry(self,budget[0]+1,report=False):
                    if self.phase=="mail_back":
                        from modules.recovery import menu_recovery
                        raise menu_recovery.Unreadable("邮箱返回连续复核未通过，尚未按下") from error
                    raise self._navigation_missing(f"{name} · 连续复核仍未核实同一控件或定位，未按下") from error
                why="鼠标偏离原入口" if pointer else "控件还在变化"
                self.log(f"{name} · {why}，第 {budget[0]}/{retrying.MAX_RETRIES} 次重新定位，未按下")
            self._retry_input(code,point,interruption=error)
            return budget[0]
        finally:
            self._read_budget=outer

    def _relocate_menu(self,mark,code,point):
        """仅重建尚未按下的菜单意图。重读整页锚点和实际按钮，不能用旧中心或相似轮廓续签。"""
        from modules.control import screen_guard
        from modules.control.vision import vision
        from modules.session.navigation import activity_marks
        source,phase,label=mark
        act=vars(self).get("_last_click")
        def unsent():
            # 平移可以改变客户区原点，不能更换进程、窗口、任务，或在已送达之后再签一次。
            return bool(act and act is vars(self).get("_last_click") and not act.sent_at and not act.finished
                        and not act.attempted and not act.requested and not self.stop.is_set()
                        and not act.uncertain and not act.restricted and not self._committing
                        and not self._watch.held.active and act.point==point and act.before==self.delivered
                        and act.task==self.task_id and act.phase==self.phase==phase
                        and self.same_read_scope(act.game,act.epoch)
                        and (not act.retries or (act.game==self.game and act.epoch==self.focus_epoch)))
        if (code!=wc.VK_LBUTTON or source is None or not label or phase not in activity_marks.FIXED
                or not unsent() or not screen_guard._navigation_clear(self)):
            raise screen_guard.NavChanged("原菜单操作不再是同一笔未发点击，未继续")
        for fresh in retrying.samples(self,observe_only=True):
            if not unsent():
                raise screen_guard.NavChanged("菜单、窗口或送达状态已变化，未继续")
            if fresh is None or self.frame_epoch!=self.focus_epoch or self.focus_pending.is_set():
                continue
            try:
                found=activity_marks.probe(fresh,(phase,))
                if not found or found[0]!=phase or found[1].text!=label.text:
                    continue
                target=activity_marks.control_point(fresh,phase,found[1])
            except vision.TimedOverlay as exc:
                incidents.signal(self,"motion",frame=fresh,error=exc)
                continue
            self.check()
            if (not target or fresh is not self._frame or self.frame_epoch!=self.focus_epoch
                    or self.focus_pending.is_set() or not unsent() or not screen_guard.renewable(self)):
                continue
            # 不新建点击记录，也不重置已消耗的补点次数。返回后由看护再次独立验页及确认真实落点。
            act.game,act.epoch,act.point=self.game,self.focus_epoch,target
            self._menu_mark=(fresh,*found)
            run_trace.event(self,"菜单重新定位",{"具体阶段":phase,"位置":f"{target[0]}, {target[1]}",
                                                  "原位置":f"{point[0]}, {point[1]}","已送达":False},origin=True)
            return
        from modules.recovery import menu_recovery
        raise menu_recovery.Unreadable("菜单重读后仍未核实同名入口，未点击旧位置")

    def _retry_input(self,code=None,point=None,*,interruption=None):
        """只处理尚未按下的意图。参数为冲突键和原按钮中心，返回后必须重新走完整的输入入口。"""
        from modules.control import screen_guard
        self.check()
        watch=self._watch
        if code==wc.VK_LBUTTON and point is not None and clicks.retry_unissued(self):
            raise screen_guard.NavChanged("补点遇到输入变化，撤销未发请求，回到原操作查结果")
        # 未发目标只退回原业务，不在输入层重放旧坐标。与鼠标移动前原窗变化和最后提交使用同一判据。
        if code==wc.VK_LBUTTON and point is not None and screen_guard.local_relocation(self):
            raise screen_guard.NavChanged("本次请求尚未按下，交回原步骤重新定位")
        # 月卡已经登记、关闭已承诺或发送不明，均不得由通用输入重试。
        if vars(self).get("_monthly") is not None:
            from modules.control.vision import vision
            raise vision.ResourcePrompt("月卡领取结果待核对，未重复点击" if self.claim_attempted
                                        else "月卡领取页已变化，未继续")
        if not (watch.can_resume() or watch.same_foreground()):
            watch.fail("interference")
        # 收费落盘以及正在进行的拖动不具备重试条件。保留同一笔待核对记录。
        payment=vars(self).get("_payment")
        if (self.phase in screen_guard.PAID and payment is not None and
                (payment is not vars(self).get("_reward_quote") or vars(self).get("_sent") is not False)):
            raise RuntimeError("确认已登记，切窗后未重复提交，请核对这一次结果")
        if watch.held.active:
            watch._release()
            watch.verify(foreground=False)
            raise RuntimeError("拖动中断，已松开按键，未重复拖动")
        gate=vars(self).get("vine_focus")
        if gate is not None:
            # 最后短校验也可能直接退回 InputPending。原窗纯平移先交牌桌按新帧重读，不能算一次切窗。
            if not gate.pending.is_set() and watch._moved_frame():
                watch._withdraw_shift()
                raise screen_guard.NavChanged("原窗位置已变化，重新核对牌桌，未沿用旧意图")
            # 人工长按也计入本局暂停上限，不能先在通用循环等到松手才开始计时。
            gate.signal(code)
            raise FocusChange()
        # 切窗时暂时占用的 Alt、鼠标或游戏键只延后当前动作，不累计失败或吞掉急停。
        while watch.busy(code):
            if vars(self).get("_city_series") and time.monotonic()>=self._city_series.until:
                raise screen_guard.TitleChanged("本组进城点击已到时，未补发")
            self.stop.wait(.025)
            self.check()
        if self.phase=="lesson_card":
            raise screen_guard.LessonChanged("本次教学点击已撤回，重新定位当前页")
        if (self.phase in ("menu_return","pass_chronicle","pass_book","pass_notice_close","coffee_recover","gear_back","material_back","party_back")
                or vars(self).get("_return_intent") is not None):
            # 结算或退层标记只认原帧。重新定位交给原场景，不能拿旧坐标在新帧上恢复按下。
            raise screen_guard.NavChanged("键鼠或前台已变化，未继续旧的返回或切页")
        if self.phase in ("pass_experience","pass_items"):
            from modules.daily_rewards import passbook
            return passbook.restore_claim(self,point)
        if screen_guard.table_intent(self):
            raise screen_guard.NavChanged("牌桌或原店操作尚未发送，恢复后重读原目标")
        if self.phase=="daily_claim" and vars(self).get("_daily_row") is not None:
            from modules.daily_rewards import chores
            return chores.restore_reward(self,point)
        if vars(self).get("_selection_preview") and self.phase in ("vine_select","coffee_select"):
            raise screen_guard.NavChanged("预览行刚被切换，重新核对原目标")
        if screen_guard.entering(self):
            # 开始页已绑定指针状态和焦点，不能把干扰前的按钮交给普通轮廓重试。
            raise screen_guard.TitleChanged("开始页指针或焦点有变化，重新核实",button="_title_wake" not in vars(self))
        if (self._combat is not None or
                getattr(watch,"shifted_combat",None)==(self.frame_epoch,self.phase,self.delivered)):
            raise screen_guard.CombatChanged("窗口或按键刚恢复，按新画面重新决定战斗动作")
        if self.phase in ("case_seek","case_open"):
            # 刚恢复的周本只能从当前完成画面重新判断，不能重放切窗前的转镜、走路或交互。
            raise screen_guard.SeekRefocus("切回周本，重新找光环和交互栏")
        if self.phase=="seek" and (vars(self).get("_seek_marker") is not None
                                   or vars(self).get("_seek_camera") is not None):
            raise screen_guard.SeekRefocus("窗口或按键刚恢复，重新定位奖励")
        if vars(self).get("_brewing") is not None:
            raise screen_guard.BrewMoving("计时操作已错过，重新观察当前制作步骤")
        if self.phase=="coffee_play" and vars(self).get("_peak_adjust") is not None:
            # 重读峰值当前成绩或份数，绝不拿上一帧的调整标记补点。
            raise screen_guard.NavChanged("峰值营业结果页发生变化，重新核实当前步骤")
        if self.phase=="coffee_play" and vars(self).get("_coffee_choice") is not None:
            # 选料证据与本杯原图绑定，必须由订单流程重建，不能给新帧复用上一次的点位。
            raise screen_guard.OrderChanged("订单或选料画面已变化，重新核实本杯")
        if self.phase in screen_guard.PAID and payment is not None:
            # 仅尚未落盘的报价到达此处。切窗后同价界面不一定属于原号，先重新双帧验号。
            from modules.management.resources import receipts
            receipts.check_quote_owner(self,payment)
            if self.phase in ("reward_claim","case_claim","refill_confirm","coffee_start"):
                return screen_guard.refresh_quote(self,point)
        # 传送专用凭据绑定原帧。鼠标冲突后不能仅拿新画面和旧按钮比轮廓，也不能沿用旧帧的关名。
        if vars(self).get("_map_pending") is not None:
            if code==wc.VK_LBUTTON and point is not None and screen_guard.pending_transfer(self):
                raise screen_guard.TransferChanged("快速移动尚未按下，重读同名地图")
            raise RuntimeError("传送目标或发送状态已变，未再次点击")
        # 入口和列表的点击仍未发出。交回发起它的循环读取新帧，可适应转场中的按钮位移。
        if (vars(self).get("_local_nav") is not None and type(interruption) is InputPending
                and getattr(interruption,"_nav_offset",None) is not None):
            # 同一未发送的原动作只传递首报标记，不携带原图、坐标或点击许可。
            changed=screen_guard.NavChanged("实鼠偏离导航目标，重新定位原入口")
            if clicks.reported_unsent_motion(self,interruption):
                changed._reported_unsent_motion=interruption._reported_unsent_motion
            raise changed from interruption
        if screen_guard.account_move(self) or vars(self).get("_local_nav") is not None or (
                self.phase in ("material_list","gear_catalog") and code==wc.VK_LBUTTON and point is not None):
            raise screen_guard.NavChanged("焦点恢复，重新定位原入口")
        if vars(self).get("_tier_choice") is not None:
            # 旧按钮轮廓无法区分同一个列表里的不同关卡，切回时重查完整的选阶条件。
            return screen_guard.restore_tier(self,point)
        previous=self._frame
        mark=vars(self).get("_menu_mark")
        prompt=previous is not None and vars(self).get("_seek_prompt") is previous
        if self.phase=="seek" and not prompt:
            raise screen_guard.SeekRefocus("原寻路画面已失效，重新核实标记或交互")
        # 仅在被打断时重新读目标。普通运行不增加截图或等待。
        from modules.control.vision import vision
        before=self.delivered
        phase=self.phase
        self.wait(.04)
        if mark is not None:
            return self._relocate_menu(mark,code,point)
        # 缺一帧时先留在原页。不能按已经变化的坐标，也不能把相似度当作支付、寻路或业务许可。
        for fresh in retrying.samples(self,notify_after=2,observe_only=True):
            if self.delivered!=before or self.phase!=phase:
                raise RuntimeError("重新定位时已进入其他步骤，未按原按钮")
            if fresh is None or self.frame_epoch!=self.focus_epoch or self.focus_pending.is_set():
                continue
            if phase in screen_guard.PAID and payment is not None and self.energy_session.verify_account(self)!=payment.owner:
                raise RuntimeError("切窗后账号有变化，未继续确认")
            if prompt and phase=="seek":
                from modules.dungeon.repeat import beacon
                if not beacon.interaction(fresh):
                    raise screen_guard.SeekChanged("交互提示已经移开，重新观察")
                self._seek_prompt=fresh
            if code==wc.VK_LBUTTON and point is not None:
                # 看护已按页面分出真实目标。旧版只比原点的纹理，既不能证明按钮身份，也无法区分相邻同价项。
                # 目标已移开时由业务的 NavChanged 撤销旧点，滚轮和按键继续用各自的校验入口。
                try:
                    proof=screen_guard.prove(self)
                    screen_guard.target_for(proof,point)
                except (screen_guard.FrameUnclear,vision.TimedOverlay) as exc:
                    incidents.signal(self,"motion",frame=fresh,error=exc)
                    continue
            self.check()
            if self.frame_epoch!=self.focus_epoch or self.focus_pending.is_set() or fresh is not self._frame:
                continue
            # 仅更新原目标。返回后还须由 guard、confirm 和托管线程逐项复核。
            return
        from modules.recovery import supervisor as recovery
        name=recovery.STAGE_NAMES.get(phase,"当前操作")
        raise self._navigation_missing(f"{name} · 补读后仍未找回原入口，未点击旧位置")

    def guard(self):
        """只允许本次可写任务输入。实际失焦、换窗、看护中断后才重新取景。"""
        combat=self._combat
        from modules.control import screen_guard
        measured=self.phase in screen_guard.ACTIVITY_TRAVEL
        began=time.monotonic() if measured else None
        self.check()
        if self._watch is not None:
            self._watch.walk_gate()
        checked=time.monotonic() if measured else None
        if combat is not None and (self._combat is not combat or combat[0] is not self._frame
                                   or self.focus_epoch!=self.frame_epoch or self.focus_pending.is_set()):
            raise screen_guard.CombatChanged("实战原帧已失效，重新观察当前战况")
        if not self.writable:
            raise RuntimeError("只读模式禁止操作游戏")
        if self._watch is not None:
            self._watch.check_epoch()
        if measured:
            run_trace.event(self,"流程",{"具体阶段":"快速移动 · 移鼠标前",
                "检查结果":f"窗口和急停 {(checked-began)*1000:.1f} 毫秒"})
        if not self.last_frame or self._frame is None:
            raise retrying.FrameChanged("没有当前窗口的判定图，重新取图")
        if self._watch is None or self._watch.ctx is not self:
            raise RuntimeError("缺少有效的输入看护，已停止")
        # 此处只准备本帧动作。身份文件由实际按下、移动前以及看护线程检查，不在同一动作里读三遍。
        self._watch.verify(identity=False)
        self._watch.walk_gate()
        self._watch.validate_frame(self)
        self.actions += 1

    def move(self, x, y):
        """仅移动到无遮挡的客户区位置，返回屏幕坐标供点击前复核。"""
        self.guard()
        point = self.game.point(x, y)
        if gui.WindowFromPoint(point) != self.game.hwnd:
            self._watch.interrupted()
        # 实机上定位失败可能返回错误码 0，不能把它当作成功，更不能沿用旧位置按下鼠标。
        # 核窗或读图的系统异常不能误作 SetCursorPos 拒绝并按旧点重试。
        self._watch.confirm_frame(self,(x,y),moving=True)
        self._watch.target=point
        self._watch.before_move(point)
        try:
            win32api.SetCursorPos(point)
            # 只认本次脚本实际移动的点。若临按复核拒绝，退回空处后才允许本步重读。
            if vars(self).get("_parking_click") is not None:
                self._parking_click=(self.game,self.focus_epoch,self.phase,x,y,point,self.delivered)
        except pywintypes.error as exc:
            # 定位失败发生在移动前校验之后，保留当次复核图。没有系统按下，不复用失败坐标。
            watch=self._watch
            scene=watch.review_frame if watch.review_frame is not None else self._frame
            watch.note_block("motion",scene,exc,click=watch.pending_click() is not None,target_valid=False)
            # 实机有过错误码为零的定位失败。仅在同一前台游戏且没有持键时重建坐标。
            from modules.control import screen_guard
            self.check()
            if self._watch.same_foreground() and clicks.daily_relocation(self):
                raise screen_guard.NavChanged("鼠标未到达，重读本次尚未发送的日常目标") from exc
            if (self.phase=="lesson_card" and watch.same_foreground() and not watch.held.active
                    and (action:=watch.pending_click()) is not None and not action.attempted):
                raise screen_guard.LessonChanged("教学按钮未定位，重新核实当前页") from exc
            if (self._watch.same_foreground() and not self._watch.held.active
                    and (self.phase in ("pass_chronicle","pass_book","pass_notice_close")
                         or screen_guard.table_intent(self))):
                raise screen_guard.NavChanged("鼠标尚未定位，重新核实原目标") from exc
            if self._watch.same_foreground() and vars(self).get("_pass_claim") and not self._watch.held.active:
                raise RefreshInput("行令一键收取鼠标尚未定位，未按下") from exc
            if self._watch.same_foreground() and screen_guard.renewable(self):
                raise RefreshInput("鼠标尚未定位，未发送按下") from exc
            if screen_guard.entering(self):
                raise screen_guard.TitleChanged("开始页定位未完成，重新核实",button="_title_wake" not in vars(self)) from exc
            raise RuntimeError("鼠标定位失败，未点击。请检查游戏和助手是否在同一前台桌面、权限是否一致") from exc
        return point

    def fill_account_field(self,item,field,point,frame,epoch):
        """仅供当前账号切换页在点击已确认的字段上使用，不接受自由文本或系统快捷键。"""
        from modules.control.account_input import write_chosen_field
        write_chosen_field(self,item,field,point,frame,epoch)

    def _align_click(self,point,action):
        """每次悬停只校正一次。普通菜单用刚确认的同一入口，其他操作维持原有校正范围。"""
        watch=self._watch
        target=watch.target
        if (not action or not point or target is None or watch.held.active or action.attempted
                or action.sent_at or action.uncertain or watch.pending_click() is not action):
            return
        cursor=win32api.GetCursorPos()
        if cursor==target:
            return
        # 搜索余量不能扩大点击区域。只移回原来核实的点，不点击偏移位置或沿用新的窗口坐标。
        game=self.game
        marker=vars(self).get("_menu_mark")
        # 菜单图标已实测，读图时指针可能回到旧位置。仅回到原按钮，绝不把偏移处当成按钮。
        menu=(marker is not None and watch.confirmed and watch.confirmed[2] is marker
              and not action.restricted and action.point==point and marker[1]==action.phase==self.phase)
        if (not menu and not position.near(*position.client_point(game.origin,game.size,cursor),*point)
                or target!=game.point(*point) or gui.WindowFromPoint(cursor)!=game.hwnd
                or gui.GetForegroundWindow()!=game.hwnd):
            return
        self._check_stop()
        watch.before_move(target)
        if (self.game is not game or watch.target!=target or self.focus_pending.is_set()
                or self.frame_epoch!=self.focus_epoch or watch.pending_click() is not action
                or gui.GetForegroundWindow()!=game.hwnd or cursor!=win32api.GetCursorPos()):
            return
        try:
            win32api.SetCursorPos(target)
        except pywintypes.error as error:
            watch.note_block("motion",self._frame,error,click=True,target_valid=False)
            watch.interrupted()
        run_trace.event(self,"步骤",{"本步编号":action.before+1,"检查结果":"悬停后回正原落点",
                        "横向差值":cursor[0]-target[0],"纵向差值":cursor[1]-target[1]},origin=True)

    @contextmanager
    def _press(self,code,point=None,*,repeat_at=None):
        """鼠标点按与咖啡翻页空格共用送达回执。热工序的空格仍由独立计时看护。"""
        choice=vars(self).get("_coffee_choice")
        advance=(self.phase=="coffee_play" and choice and choice[3] is None
                 and code==KEYS["space"] and point is None)
        if (code==wc.VK_LBUTTON and point is not None) or advance:
            with clicks.delivery(self,point) as action:
                with self._perform_press(code,point,repeat_at=repeat_at,action=action):
                    yield action.point
            return
        with self._perform_press(code,point,repeat_at=repeat_at):
            yield

    @contextmanager
    def _perform_press(self,code,point=None,*,repeat_at=None,action=None):
        """托管按下和松开。只有剧情复点和同组进城点击使用单调时刻，等待期间不持松键锁。"""
        from modules.control import screen_guard
        # battle 也用于配队设置。必须记住这次是否由战斗阅读器发起，不能在移动后按清空的字段重新分类。
        combat=self._combat
        record=getattr(self.run_record,"input_event",None)
        started=time.monotonic() if self.phase in screen_guard.ACTIVITY_TRAVEL else None
        if record:
            record(self,point,False,code=code)
        if started is not None:
            run_trace.event(self,"流程",{"具体阶段":"快速移动 · 准备输入",
                "检查结果":f"本次预登记 {(time.monotonic()-started)*1000:.1f} 毫秒"})
        refreshes=0
        sent=self.delivered
        entry=vars(self).get("_city_series") if self.phase=="enter" else None
        with ExitStack() as stack:
            # 先登记回执，再进入持键上下文。逆序退出时必先执行抬键，异常穿过也核对原笔。
            step=None
            if record:
                def note_lift():
                    if step is not None:
                        watch.note_lift(step,receipt)
                stack.callback(note_lift)
            while True:
                try:
                    if point is not None:
                        self.move(*point)
                        # 普通操作保留一帧悬停。已核实的首次进城和定时复点不额外等 40 毫秒。
                        if entry is None and repeat_at is None and not (self.phase=="enter" and "_title_cursor" in vars(self)):
                            # 红藤选牌也先按常规一帧悬停取新图。实测牌角能区分悬停与抬牌，
                            # 仍在倾斜尚未确认时由原操作局部重定位，不固定多等 120 毫秒。
                            self.wait(.04)
                    else:
                        self.guard()
                        if code in (wc.VK_LBUTTON,wc.VK_RBUTTON,wc.VK_MBUTTON):
                            self._play_pointer()
                        self._watch.target=None
                    if combat is not None and (self._combat is not combat or self._frame is not combat[0]
                                               or self.focus_epoch!=self.frame_epoch or self.focus_pending.is_set()):
                        self._check_stop()
                        raise screen_guard.CombatChanged("实战决定所属画面已被撤销，未发送原指令")
                    aligning=point is not None and code==wc.VK_LBUTTON
                    menu_click=aligning and vars(self).get("_menu_mark") is not None
                    if aligning and not menu_click:
                        self._align_click(point,action)
                    self._watch.confirm_frame(self,point)
                    if menu_click:
                        self._align_click(point,action)
                    if entry is not None:
                        # 定位和新帧检查已经完成。锁外按绝对时刻补齐余量，短睡期间仍逐段核对 F9 和前台。
                        while (left:=entry.due-time.monotonic())>0:
                            time.sleep(min(.008,left))
                            self.check()
                    elif repeat_at is not None:
                        self.wait(max(0.,repeat_at-time.monotonic()))
                    # 用户正按键时先等待，不向松键进程登记这个尚未由脚本按下的键。
                    if self._watch.busy(code):
                        self._watch.interrupted()
                    watch=self._watch
                    receipt=stack.enter_context(watch.held.press(code))
                    self.delivered+=1
                    step=self.delivered
                    clicks.delivered(action)
                    if record:
                        record(self,point,True,code=code)
                    if self.phase=="enter" and code==wc.VK_LBUTTON:
                        self.entry_pressed=time.monotonic()
                    break
                except (InputPending,screen_guard.NavChanged) as error:
                    if self.delivered!=sent or action is not None and (action.attempted or action.sent_at or action.uncertain):
                        self._check_stop()
                        raise retrying.FrameChanged("原输入已交系统，按原笔核回执，不重新发送") from error
                    if combat is not None:
                        self._check_stop()
                        raise screen_guard.CombatChanged("撤回受干扰的战斗动作，交回战斗重新判定") from error
                    menu=vars(self).get("_menu_mark")
                    # 首击已发。临按撤回的是补点，目标页可能正好出现，不能反复搜索旧入口。
                    if (menu is not None and action is not None and action.retries==1
                            and action.retry_of is not None and action is vars(self).get("_last_click")):
                        self._check_stop()
                        if isinstance(error,screen_guard.NavChanged):
                            raise
                        raise screen_guard.NavChanged("菜单补点未按下，交原步骤核对首击结果") from error
                    if isinstance(error,screen_guard.NavChanged):
                        # 补点原目标变化时由原笔只读查结果，绝不借旧菜单重建它。
                        if clicks.missed_retry(self,action) or screen_guard.local_relocation(self):
                            raise
                        if menu is None or action is None or action.sent_at or action.before!=self.delivered:
                            raise
                        # 只有普通菜单未发的临按移位进入同一份 0、1、2、3、4 秒预算。
                        error=RefreshInput(str(error))
                    refreshes=self._recheck_input(error,refreshes,code,point)
                    if menu is not None:
                        if action is None or self._watch.pending_click() is not action or not vars(self).get("_menu_mark"):
                            raise screen_guard.NavChanged("原菜单动作未能重新定位，未按下")
                        point=action.point
            yield

    def park_shop_prompt(self,proof):
        """两帧核实离店提示或空闲包厢列表后移出文字区，不发按键或授予点击。"""
        from modules.recovery import menu_recovery
        self.check()
        watch=self._watch
        rooms=bool(proof and proof is vars(self).get("_room_pointer_proof") and self.phase=="menu_return")
        if (not proof or not rooms and proof is not vars(self).get("_shop_pointer_proof")
                or proof[0] is not self._frame or proof[1:]!=(self.game,self.focus_epoch,self.delivered)
                or self.phase not in ("menu_return","coffee_back","coffee_shop_exit")
                or not menu_recovery._ready(self) or self.frame_epoch!=self.focus_epoch
                or watch.ctx is not self or not watch.armed.is_set() or not self.last_frame):
            return False
        start=win32api.GetCursorPos()
        # 游戏会单独恢复虚拟指针。系统已在原避让点 (760,852) 时也必须产生实际位移。
        if rooms:
            destination=self.game.point(965,510)
            if start==destination:
                return False
        else:
            destination=self.game.point(842,838) if start!=self.game.point(842,838) else self.game.point(760,852)
        if (gui.GetForegroundWindow()!=self.game.hwnd or gui.WindowFromPoint(start)!=self.game.hwnd
                or self._cover() is not None or not gui.GetCursorInfo()[0]&1):
            return False
        self.wait(.065)
        watch.before_move(destination)
        if (start!=win32api.GetCursorPos() or self.focus_pending.is_set() or watch.held.active
                or self.frame_epoch!=self.focus_epoch or self._frame is not proof[0]
                or proof[1:]!=(self.game,self.focus_epoch,self.delivered)
                or any(watch.busy(k) for k in (wc.VK_LBUTTON,wc.VK_RBUTTON,wc.VK_MBUTTON))
                or gui.GetForegroundWindow()!=self.game.hwnd or gui.WindowFromPoint(destination)!=self.game.hwnd):
            return False
        self._check_stop()
        watch.target=None
        win32api.SetCursorPos(destination)
        self.actions+=1
        return win32api.GetCursorPos()==destination

    def _settle_vine_cursor(self,rest):
        """原窗口内的空白位已核实才补一个真实移动事件，游戏会另行维护蓝色光标。"""
        watch=self._watch
        if (self.task_id!="vine" or self.phase not in ("vine_hand","vine_submit","vine_score","vine_restore","vine",
                                                       "vine_intro","vine_select","vine_chapter","vine_chapter_start")
                or not watch or watch.held.active or self._committing or self.focus_pending.is_set()
                or self.stop.is_set() or self.focus_epoch!=self.frame_epoch or not self.writable
                or gui.GetForegroundWindow()!=self.game.hwnd or win32api.GetCursorPos()!=rest
                or vars(self).get("_payment") is not None or not gui.GetCursorInfo()[0]&1):
            return False
        # 系统指针移开不代表游戏蓝色指针也会动。选关用画面中部，牌桌用左侧空隙，不发按键。
        end=rest[0]+2,rest[1]
        watch.before_move(end)
        self._check_stop()
        if (gui.WindowFromPoint(rest)!=self.game.hwnd or gui.WindowFromPoint(end)!=self.game.hwnd
                or win32api.GetCursorPos()!=rest or gui.GetForegroundWindow()!=self.game.hwnd
                or self.focus_pending.is_set() or watch.held.active or watch.busy()):
            return False
        try:
            win32api.mouse_event(wc.MOUSEEVENTF_MOVE,2,0,0,0)
        except Exception as error:
            watch.note_block("exception",_NO_CAPTURE,error,delivery_unknown=True)
            raise
        return True

    def clear_table_pointer(self,frame):
        """已经看清普通牌桌但有手牌被挡时，把指针移到左侧空位，再由调用方取新图。"""
        from modules.control.vision import vision
        from modules.vine import table
        self.check()
        watch=self._watch
        if (not self.writable or self.task_id!="vine" or frame is not self._frame or not watch
                or self.phase not in ("vine_hand","vine_submit","vine_score","vine_restore","vine")
                or self.frame_epoch!=self.focus_epoch or self._committing or self.focus_pending.is_set()
                or vars(self).get("_payment") or watch.held.active or not watch.armed.is_set()
                or not self.last_frame):
            return False
        # 只移动牌桌指针。若整页复核看见店面，仅让专用判据辨认价签，其余风险和未知控件仍须拦截。
        from modules.vine.strategy import vine_ui
        page=vine_ui.table_view(vision.recognized(frame))
        if page is None or vine_ui.shop_heading(page):
            return False
        if (not page.vine() or page.blocking_notice() or table.decision(page)[0]!="牌桌"
                or page.has("确认","取消","放弃","领取","教学","点击空白处继续")):
            return False
        start=win32api.GetCursorPos()
        rest=self.game.point(135,746)
        if (gui.GetForegroundWindow()!=self.game.hwnd or gui.WindowFromPoint(start)!=self.game.hwnd
                or gui.WindowFromPoint(rest)!=self.game.hwnd or not gui.GetCursorInfo()[0]&1
                or self._cover() is not None):
            return False
        watch.before_move(rest)
        self._check_stop()
        if (self._frame is not frame or self.frame_epoch!=self.focus_epoch or watch.held.active or watch.busy()
                or self.focus_pending.is_set() or gui.GetForegroundWindow()!=self.game.hwnd
                or win32api.GetCursorPos()!=start):
            return False
        watch.target=None
        win32api.SetCursorPos(rest)
        self.actions+=1
        self._settle_vine_cursor(rest)
        self._read_after_park=(self.game,self.focus_epoch,time.monotonic()+.08)
        self.log("手牌识别 · 移开游戏光标后重看原手，不重新选牌")
        return True

    def _park_click(self,x,y,*,unsent=False):
        """点击松开或明确未按下后，让出下一帧的识别区。只移动脚本刚定位且仍在原处的指针。"""
        from modules.control import screen_guard
        if not self.writable or self._committing or self.stop.is_set() or self.phase.startswith("hotel_"):
            return False
        # 制作台的订单在左上，选料和计时槽靠右，步骤标题在左下。结算操作集中在最下方。
        # 统一落到 1920×1080 的左下偏中空隙。战斗、视角、拖动和需要悬停的界面不经过这里。
        # 主菜单底栏止于客户区 y=625。地产棋子位于 (517,588)，返回时仍在原处，
        # 若指针留在那里会盖住“地产”第二个字。四个导航入口均在抬起后移到下方空白处。
        menu=self.phase in ("activity_hub","estate_card","pass_menu","stage_menu") and vars(self).get("_menu_mark") is not None
        # 地产倒计时也在原领取按钮上。只在松键后移开指针，绝不为重读补发领取。
        # 正常成交不额外移动。临按明确未发时移开脚本自己的指针，避免后续一直读到高亮价签。
        if self.phase=="vine_shop" and vars(self).get("_vine_store") is not None and not unsent:
            return False
        vine=self.phase in ("vine_intro","vine_select","vine_hand","vine_submit","vine_score","vine_shop",
                            "vine_chapter","vine_chapter_start","vine_report","vine_finish","vine_skip",
                            "vine_exit","vine_leave_offer","vine_lobby_back","vine_room_back")
        ordinary=self.phase in screen_guard.STATIONARY or self.phase in (
            "pass_chronicle","pass_book","pass_notice_close","daily_back","refill_pick","refill_abort","refill_cancel","travel_cancel")
        coffee=self.phase in ("coffee_select","coffee_start","coffee_intro","coffee_play","coffee_end",
                              "coffee_claim","coffee_report","coffee_back","coffee_shop_exit","coffee_failure","coffee_recover")
        # 选关若尚未按下也让开指针，下一帧才不会把悬停行当作另一条已选行。
        if not (menu or ordinary or vine or coffee) or unsent and not (ordinary or vine or self.phase=="coffee_select"):
            return False
        watch=self._watch
        original=self.game.point(x,y)
        # 包厢左栏整列都是选项，不能停在第六行。牌桌和商店的左侧下段才是空隙。
        table=self.phase in ("vine_hand","vine_submit","vine_score","vine_shop")
        rest=self.game.point(135,746) if table else self.game.point(965,510) if vine else self.game.point(760,852)
        if (watch is None or watch.ctx is not self or not watch.armed.is_set()
                or watch.target!=original and not (unsent and watch.target is None)
                or watch.held.active or self.frame_epoch!=self.focus_epoch or self.focus_pending.is_set()):
            return False
        try:
            # 只做让位，不签发点击。小幅漂移仍可能让游戏光标挡住包厢编号或免费按钮。
            # 使用脚本刚移到的同窗实际落点。若在检查期间又移动，放弃让位。
            cursor=win32api.GetCursorPos()
            if cursor!=original:
                actual=position.client_point(self.game.origin,self.game.size,cursor)
                if (not (vine or ordinary) or gui.WindowFromPoint(cursor)!=self.game.hwnd
                        or not position.near(*actual,x,y)):
                    return False
            if (gui.GetForegroundWindow()!=self.game.hwnd or gui.WindowFromPoint(rest)!=self.game.hwnd
                    or not gui.GetCursorInfo()[0]&1):
                return False
            watch.before_move(rest)
            self._check_stop()
            if ((watch.target!=original and not (unsent and watch.target is None)) or self.frame_epoch!=self.focus_epoch
                    or self.focus_pending.is_set() or self._committing or self.stop.is_set()
                    or watch.held.active or watch.busy(wc.VK_LBUTTON) or watch.busy(wc.VK_RBUTTON)
                    or watch.busy(wc.VK_MBUTTON) or gui.GetForegroundWindow()!=self.game.hwnd
                    or not gui.GetCursorInfo()[0]&1 or win32api.GetCursorPos()!=cursor):
                return False
            win32api.SetCursorPos(rest)
            # 避让点不能用于任何按下。下一次点击仍需从新画面取得落点和授权。
            watch.target=None
            parked=win32api.GetCursorPos()==rest
            if parked and (vine or ordinary):
                picking=(table and self.task_id=="vine" and self.phase=="vine_submit"
                         and vars(self).get("_hand_step") is not None)
                if vine and self.task_id=="vine":
                    self._settle_vine_cursor(rest)
                # 选牌后已有抬起观察循环。停靠后只让出一帧，不为每张牌重读整桌。
                delay=.032 if picking else .12 if vine else .07
                self._read_after_park=(self.game,self.focus_epoch,time.monotonic()+delay)
                if vine and not vars(self).get("_vine_park_noted"):
                    self._vine_park_noted=True
                    self.log("红藤识图 · 已移开指针，等悬停效果消退后读取新画面")
            if parked and menu:
                # 只证明本次移动成功，不能作为输入许可。城市入口仍需双帧重认标题和按钮。
                self._menu_park=(self.phase,self.focus_epoch,self.actions,original,rest)
            if parked and self.phase=="estate_card":
                self.log("已移开地产入口上的鼠标，返回时重读棋盘")
            elif parked and not vars(self).get("_parked_once"):
                self._parked_once=True
                self.log("鼠标已移开菜单文字" if menu else "鼠标已移开按钮和提示")
            return parked
        except (InputPending,pywintypes.error) as error:
            # 避让失败只作诊断。松键后尚无结果图，不能以按下前的图代替，也不能借此补发。
            watch.note_block("blocked",_NO_CAPTURE,error)
            return False

    def click(self, x, y):
        """移动并核实目标。按下后即使发生失焦也只松手，让调用方读取一次实际结果。"""
        # 新点击不得沿用之前某次自动停靠的坐标和前台代次。
        self._menu_park=None
        sent=False
        self._parking_click=()
        try:
            # 三次漏选都出现在换杯首个豆袋。只给这一格留出松开后仍停在原处的渲染时间。
            selection=vars(self).get("_coffee_choice") if self.phase=="coffee_play" else None
            first_bean=bool(selection and selection[1]=="咖啡豆" and selection[3] is not None and not selection[2][1])
            with self._press(wc.VK_LBUTTON,(x,y)) as delivered_point:
                sent=True
                self.wait(.065 if first_bean else .045)
            if self.phase=="enter" and not self._watch.held.active:
                # 此击已完成，窗口随后若因加载平移，不让上一击坐标阻止原窗口的重新核实。
                self._watch.proof=self._watch.confirmed=self._watch.target=None
            self.wait(.055 if first_bean else .012)
            self._park_click(*delivered_point)
        except FocusChange:
            # 牌局未发出点击时不能进入已购买、已出牌分支，交回原牌桌重新观察。
            if not sent:
                raise
        finally:
            moved=vars(self).pop("_parking_click",None)
            if (not sent and moved and moved[0] is self.game and moved[1]==self.focus_epoch
                    and moved[2]==self.phase and moved[6]==self.delivered and not self.stop.is_set()
                    and not self.focus_pending.is_set()):
                # 仅已撤销的临按可避让。发出状态不明则保留原现场给回执检查。
                act=vars(self).get("_last_click")
                if (act and act.before==self.delivered and not act.attempted and not act.sent_at
                        and not act.uncertain and moved[5]==self.game.point(moved[3],moved[4])):
                    self._park_click(moved[3],moved[4],unsent=True)

    def _wheel(self,x,y,ticks,delay,*,panel=False,positioned=False):
        """仅重建尚未发出的这一格。复核同一模式行时，滚轮纵坐标跟随本帧实测值。"""
        refreshes=0
        mode=None
        while True:
            try:
                self._check_stop()
                if self.phase in ("lower","upper") and self._frame is not None:
                    from modules.combat import combat
                    from modules.control.vision import vision
                    current=combat.mode_row(vision.recognized(self._frame))
                    if current is None:
                        raise RefreshInput("操作模式行尚未读清，未滚动")
                    if mode is not None and not combat.same_mode_row(mode,current):
                        from modules.control import screen_guard
                        raise screen_guard.NavChanged("操作模式已改变，未继续滚动")
                    mode=current
                    y=current.y
                if positioned:
                    point=self.game.point(x,y)
                else:
                    point=self.move(x,y)
                    self.wait(delay)
                self._watch.confirm_frame(self,None if panel else (x,y))
                self._watch.before_move(point,stationary=True)
                break
            except InputPending as error:
                if vars(self).get("_precision_scroll") is not None:
                    from modules.control import screen_guard
                    raise screen_guard.NavChanged("原设置滚动许可已变化，重新核实开关") from error
                refreshes=self._recheck_input(error,refreshes,point=(x,y))
                positioned=False
        # 终查之后只交给系统一次。系统事件若抛错只能按送达不明处理。
        try:
            win32api.mouse_event(wc.MOUSEEVENTF_WHEEL,0,0,120*ticks,0)
        except Exception as error:
            self._watch.note_block("exception",_NO_CAPTURE,error,delivery_unknown=True)
            raise
        run_trace.event(self,"已发出",{"类型":"滚轮","位置":f"{x}, {y}","具体阶段":f"滚动 {ticks} 格"},origin=True)

    def slide_gear(self,direction):
        """仅滚动已确认的行装卡片插图区。1 向右查看后续副本，-1 返回左侧。不按鼠标键。"""
        if type(direction) is not int or direction not in (-1,1):
            raise ValueError("行装列表只支持向左或向右翻页")
        # 实测按住拖图片仅移动 16 像素，滚轮 53 个刻度向右约 500 像素，相邻页面保留至少一张完整卡。
        self._wheel(1137,520,-53*direction,.08)
        self.wait(.20)

    def scroll_at(self,x,y,ticks):
        """只接受已核对的列表位置与步数。一次滚轮事件不得夹带点击或任意落点。"""
        # 1.0.0.33 键位表每五格移动一行，六行小于可见的八行。只允许当前已核实的该页向下翻。
        keyboard=getattr(self,"phase",None)=="bindings_scroll"
        if self.phase.startswith("hotel_"):
            from modules.hotel.hotel_camera import HotelController
            from modules.hotel.hotel_actions import Action,panel_ticks
            action=getattr(self,"hotel_action",None)
            journal=vars(self).get("journal")
            allowed=(type(self) is HotelController and self.task_id=="hotel"
                     and self.phase.startswith(("hotel_view_","hotel_shelf_"))
                     and type(action) is Action and action.phase==self.phase and action.code==-1
                     and action.point==(x,y) and action.kind=="旅馆导航"
                     and journal is not None and not journal.broken and journal.pending==action.name
                     and type(ticks) is int and ticks==panel_ticks(self,action.name,1 if ticks>0 else -1)
                     and not vars(self).get("hotel_sent") and not self._committing)
        else:
            allowed=((x,y,ticks)==(953,561,-30) if keyboard else
                     self.phase=="coffee_info_read" and (x,y,ticks)==(953,561,-5)
                     # y 来自本帧唯一模式行。滚动前再核同一设置页，不用旧的纵向截断。
                     or self.phase in ("lower","upper") and x==520 and 0<=y<SIZE[1]
                     and ticks==(-6 if self.phase=="lower" else 6))
        if any(type(n) is not int for n in (x,y,ticks)) or not allowed:
            raise ValueError("不允许的滚动位置或步数")
        self._wheel(x,y,ticks,.04)

    def _scroll_panel(self,x,y,ticks):
        """在已验证的列表空白处逐格向下滚动。每格都重查前台、急停和鼠标，只允许两种实测位置。"""
        if (x,y,ticks) not in ((940,743,4),(941,551,6)):
            raise ValueError("只允许滚动战斗辅助列表或潜质实验列表")
        # 第一格定位一次，余下几格共用同一列表。切窗后只补未发出的那一格。
        self._wheel(x,y,-1,.06,panel=True)
        for _ in range(1,ticks):
            self.wait(.045)
            self._wheel(x,y,-1,.06,panel=True,positioned=True)
        self.wait(.045)

    def scroll_settings(self):
        """战斗设置下滚四格。实机模式行由 548 移至 470，可同时读到处决、大招和切人。"""
        self._scroll_panel(940,743,4)

    def scroll_materials(self):
        """潜质探索下滚六格，让第三行腐化实验的价格与前往全部出现在 y=825 上方。"""
        self._scroll_panel(941,551,6)

    def reorder_crowns(self):
        """兼容旧调用，始终从当前画面取得蓝金两槽的实际坐标。"""
        from modules.vine.strategy import vine_ui
        order,slots=vine_ui.crowns(self._frame)
        if order!="蓝金" or not slots:
            raise InputPending("双冠教学未确认原顺序，未拖动")
        self.reorder_crowns_at(*slots)

    def reorder_crowns_at(self,start,end):
        """双冠只接受原局实际两槽，从蓝冠中心拖至金冠下半。已按下而中断时仅回读。"""
        from modules.control import screen_guard
        from modules.vine.strategy import vine_ui
        self.check()
        frame=self._frame
        if (vars(self).get("task_id")!="vine" or frame is None or vars(self).get("_payment") is not None
                or self.frame_epoch!=self.focus_epoch or self.focus_pending.is_set() or self._committing
                or not self._watch or self._watch.held.active or self.claim_attempted):
            raise screen_guard.NavChanged("当前不在可调整的双冠教学，未拖动")
        self._crown_interrupted=None
        order,slots=vine_ui.crowns(frame)
        # 双槽内部结构固定相距 62，终点再深入目标 16。绝对位置来自本帧，不能指定任意拖动。
        if (order!="蓝金" or slots!=(start,end) or not position.near(*start,340,190)
                or not position.near(*end,340,268) or end[0]!=start[0] or end[1]-start[1]!=78):
            raise screen_guard.NavChanged("双冠顺序或实测位置改变，重新核对")
        x,y0=start
        current=self.game.point(x,y0)

        def track():
            """每段都确认鼠标仍在脚本上一步的实际屏幕坐标。"""
            self.check()
            if self.frame_epoch!=self.focus_epoch or not self._watch.held.active:
                raise InputPending("调整知情者时发生切窗，先核实调整结果")
            actual=win32api.GetCursorPos()
            if max(abs(a-b) for a,b in zip(current,actual))>4 or gui.WindowFromPoint(actual)!=self.game.hwnd:
                raise InputPending("调整知情者时鼠标被移动，先核实实际顺序")

        # 按下前走统一的聚焦和落点校验。已经开始拖动时不论切窗或中断，都不能重放拖动。
        # 开始拖动后被打断只释放鼠标并回读当前顺序。F9、锁屏和托管异常仍直接传回。
        before=self.delivered
        game,epoch=self.game,self.focus_epoch
        try:
            with self._press(wc.VK_LBUTTON,start):
                self.wait(.10)
                for y in range(y0+6,end[1]+1,6):
                    track()
                    current=self.move(x,y)
                    self.wait(.025)
                self.wait(.10)
                track()
            self.wait(.04)
        except (InputPending,screen_guard.NavChanged,retrying.FrameChanged):
            self.check()
            act=vars(self).get("_last_click")
            # 仅给已松键的原手势交出结果查询凭据。鼠标干预、焦点丢失或送达数不明均不续拖。
            if (epoch==self.focus_epoch or not self.same_read_scope(game,epoch)
                    or self._committing or self._watch.held.active or self._watch.release_error is not None
                    or self.delivered!=before+1 or not act or act.before!=before or not act.sent_at
                    or not act.attempted or act.game is not game or act.epoch!=epoch
                    or act.task!=self.task_id or act.phase!=self.phase or act.point!=start
                    or act.finished or act.retries or act.requested):
                raise
            self._crown_interrupted=(act,before)
            run_trace.event(self,"流程",{"本步编号":self.delivered,"检查结果":"双冠拖动中断，仅在原窗口核实实际顺序"})
            self.log("双冠拖动时原窗平移，已松键，只核对当前顺序")

    def parry(self):
        """仅在已核对的前台战斗画面短按一次右键。保持镜头，异常或失焦时释放右键。"""
        self._tap_mouse(wc.VK_RBUTTON, wc.MOUSEEVENTF_RIGHTDOWN, wc.MOUSEEVENTF_RIGHTUP)

    def strike(self):
        """在已确认的战斗画面短按一次左键，不移动视角。"""
        self._tap_mouse(wc.VK_LBUTTON, wc.MOUSEEVENTF_LEFTDOWN, wc.MOUSEEVENTF_LEFTUP)

    def lock_target(self):
        """仅供已核实首领血条且长时间未造成伤害的单敌战斗。按国服锁定提示短按一次中键。"""
        self._tap_mouse(wc.VK_MBUTTON, wc.MOUSEEVENTF_MIDDLEDOWN, wc.MOUSEEVENTF_MIDDLEUP)

    def _tap_mouse(self, button, down, up):
        """按传入的鼠标键及配对事件执行一次短按，异常或失焦总会释放。"""
        with self._hold_mouse(button,down,up):
            self.wait(.065)

    def hold_strike(self):
        """为战斗和已标定的开发手势托管左键。看护负责失焦与急停，业务模块核对画面和时限。"""
        return self._hold_mouse(wc.VK_LBUTTON,wc.MOUSEEVENTF_LEFTDOWN,wc.MOUSEEVENTF_LEFTUP)

    def _play_pointer(self):
        """只在已确认的实战或转向中处理卡在窗口外的光标，回正这一帧绝不按键。"""
        cursor=win32api.GetCursorPos()
        if gui.WindowFromPoint(cursor)==self.game.hwnd:
            self._outside_pointer=None
            return
        proof=self._watch.proof
        if self.phase=="combat_tool":
            # 小工具只跟随玩家当前的战斗，不把窗外的指针拉回游戏。
            self._watch.interrupted()
        # 转场可能只丢一帧。始终等新画面，光标仍在动或有人按住鼠标时不跟随抢回。
        if proof and proof.kind in ("实战","奖励标记","寻找视角","俯仰回正") and proof.target is None and proof.control is None:
            old=self._outside_pointer
            now=time.monotonic()
            if not old or old[:2]!=(cursor,self.phase):
                self._outside_pointer=(cursor,self.phase,now)
            elif now-old[2]>=.12 and not any(USER.GetAsyncKeyState(k)&0x8000 for k in (1,2,4,5,6)):
                # 固定视角可能使指针停在游戏边界外。120 毫秒静止后只移动到 1080p 客户区中心。
                # 两种目标仍按各自最新画面验证，移动前看护检查前台、遮挡、急停和组合键。
                center=self.game.point(960,540)
                # 普通战斗只为本次回正复核原指令与新画面，不签发按下许可，也不允许借此转向。
                if proof.kind=="实战":
                    self._combat_recenter=proof
                    try:
                        self._watch.confirm_frame(self,None,moving=True)
                    finally:
                        self._combat_recenter=None
                else:
                    self._watch.confirm_frame(self,None,moving=True)
                self._watch.before_move(center)
                if (self._watch.proof is proof and win32api.GetCursorPos()==cursor
                        and not any(USER.GetAsyncKeyState(k)&0x8000 for k in (1,2,4,5,6))):
                    win32api.SetCursorPos(center)
                    self.log("鼠标停在游戏外，已回到画面中心，等待新画面")
                self._outside_pointer=None
        self._watch.pointer_away()
        raise RuntimeError("光标不在游戏区域内")

    @contextmanager
    def _hold_mouse(self,button,down,up):
        """核对前台及使用中按键，在正常退出、急停和异常时都释放传入的鼠标键。"""
        with self._press(button):
            yield

    @contextmanager
    def hold(self, name):
        """在上下文内按住允许的键，急停或异常时一律发出松键。"""
        with self._press(KEYS[name]):
            yield

    def key(self, name, seconds=.055):
        """短按允许的游戏键，等待期间响应急停。"""
        with self.hold(name):
            self.wait(seconds)

    def turn(self, delta):
        """按水平相对位移转镜。普通本与周本只在已核实的战后搜索中扩大范围，仍分段复核并响应 F9。"""
        # 3000 为原搜索步幅 1500 的两倍。周本原地搜索与普通本边缘标记各自要求对应的画面凭据。
        sweeping=(self.phase=="case_seek" and self.task_id=="case_run" and self._frame is not None
                  and vars(self).get("_case_camera") is self._frame)
        marker=(self.phase=="seek" and self._frame is not None and vars(self).get("_seek_marker") is self._frame
                and (self.task_id=="reward_reach" or vars(self).get("_seek_stage") and self._seek_stage==vars(self).get("last_dungeon")))
        # 普通本原地遮挡时曾需连续转动约一万六千计数；按最多四千分段，越过中心即重新定位。
        limit=3000 if sweeping else 4000 if marker else 1600
        if type(delta) is not int or not 1<=abs(delta)<=limit:
            raise ValueError("单次视角调整超出范围")
        if self.task_id=="hotel" and self.phase.startswith("hotel_course_"):
            proof=vars(self).get("hotel_course")
            if not proof or delta!=proof[5] or abs(delta)>120 or self.camera_segments!=proof[6]:
                from modules.control import screen_guard
                raise screen_guard.SeekChanged("巡路微调与本段批准的方向或幅度不符")
        Controller._look(self,delta,0)

    def reward_view(self,dx,dy):
        """仅限寻路。已核实本场战后的水平搜索扩大幅度，回正和俯仰调整沿用原上限。"""
        bound=(not dy and vars(self).get("_seek_stage") and self._seek_stage==vars(self).get("last_dungeon"))
        if (self.phase!="seek" or vars(self).get("_seek_camera") is not self._frame
                or type(dx) is not int or type(dy) is not int or not (dx or dy)
                or abs(dx)>(3000 if bound else 1600) or abs(dy)>360):
            raise ValueError("仅允许战后按本帧调整奖励视角")
        # 俯仰以真正送入游戏的位移计数，切窗或目标恢复打断时也能知道剩余偏差。
        current=vars(self).get("_reward_pitch",0)
        if abs(current+dy)>360:
            raise ValueError("奖励视角已到俯仰边界，先回正")
        self._look(dx,dy)

    def raise_view(self):
        """行装沙漏的单段抬头，每段重新看画面。360 计数约为水平转向上限的四分之一。"""
        Controller._look(self,0,-360)

    def _look_plan(self,dx,dy):
        """实际分段与旅馆中断记账共用一种算法。只定步幅和帧间等待，不提供转镜授权。"""
        following=(not dy and self.phase=="seek" and self._frame is not None
                   and vars(self).get("_seek_marker") is self._frame
                   and (self.task_id=="reward_reach" or vars(self).get("_seek_stage")
                        and self._seek_stage==vars(self).get("last_dungeon")))
        # 旅馆原地找门时七次长转镜均在约 6000 计数中断。大段借用寻奖的 160 计数，
        # 总角度和每六次的画面复核不变，近门和微调保留 70。每段照常响应 F9、停机和接管。
        scanning=(not dy and abs(dx)>=1100 and self.task_id=="hotel" and self.phase=="hotel_door_view"
                  and self._frame is not None and not self._watch.held.active)
        # 扫一段墙 12000 计数约 3.5 秒。每次 1500 分六个小步，在下一组重新取证。
        # 只对本次主动搜门生效。精调、瞄准、持键、通关寻奖和其他任务沿用原步幅。
        full_sweep=(scanning and abs(dx)==1500 and vars(self).get("hotel_full_sweep") is not None
                    and vars(self)["hotel_full_sweep"] is vars(self).get("hotel_action"))
        # 周本大幅转向沿用寻奖分段。实测每 950 计数约移动 124 像素，
        # 6×140 仍小于对准带总宽。微调、前进和交互保持各自原有看护。
        weekly=(not dy and self.phase=="case_seek" and self.task_id=="case_run" and abs(dx)>=1000)
        unit=(160 if abs(dx)>1800 else 90) if following else 250 if full_sweep else 160 if scanning else 140 if weekly else 70
        steps=(max(abs(dx),abs(dy))+unit-1)//unit
        return steps,.008 if following or scanning or weekly else .018

    def _look(self,dx,dy):
        """将已限幅的横向或纵向视角位移分成小段，焦点变化、停止或超时立即中止。"""
        steps,interval=Controller._look_plan(self,dx,dy)
        sent_x=sent_y=0
        run_trace.event(self,"流程",{"类型":"游戏视角","目标":f"{dx}, {dy}","操作次数":self.actions},origin=True)
        for index in range(1,steps+1):
            try:
                # 转向每六小段用当前画面复查一次方向，其余小段无须重读同一帧的文字。
                # 每一小段都独立响应急停、检查窗口和人工按键，切窗立刻结束旧转向。
                if (index-1)%6==0:
                    self.guard()
                    self._watch.confirm_frame(self,None,moving=True)
                else:
                    self.check()
                self._play_pointer()
                self._watch.before_move(win32api.GetCursorPos())
            except InputPending:
                self._retry_input()
                return
            x,y=round(dx*index/steps),round(dy*index/steps)
            try:
                watch=self._watch
                if watch._walk is None:
                    win32api.mouse_event(wc.MOUSEEVENTF_MOVE,x-sent_x,y-sent_y,0,0)
                else:
                    # 方向键收步和最后一段相对转向共用短锁。锁内不等待、不识图。
                    with watch.held.lock:
                        watch.walk_gate()
                        win32api.mouse_event(wc.MOUSEEVENTF_MOVE,x-sent_x,y-sent_y,0,0)
            except WalkReleased:
                raise
            except Exception as error:
                # 这一段可能已经送达。保留原异常，不补移、不把较早的视角图当结果。
                self._watch.note_block("exception",_NO_CAPTURE,error,delivery_unknown=True)
                raise
            self.camera_segments+=1
            if self.phase=="seek" and vars(self).get("_seek_camera") is not None:
                self._reward_pitch=vars(self).get("_reward_pitch",0)+(y-sent_y)
            sent_x,sent_y=x,y
            # 高光指引每小段约半个 60 Hz 帧，降低原地转镜的等待时间。
            self.wait(interval)
        run_trace.event(self,"流程",{"类型":"游戏视角","检查结果":"完成分段移动","位置":f"{sent_x}, {sent_y}"})
