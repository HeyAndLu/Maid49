"""白银之城专用桌面接口。只在用户选择执行后允许向已核实的前台客户区输入。"""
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
from devtools.pixel_space import physical_pixels
from devtools.input_release import KEYS
from devtools import session_guard,task_timing,desk_lease

# 必须在创建第一个窗口前设置坐标模式，失败时只允许离线检查。
DPI_READY = physical_pixels()

import cv2
import numpy as np
from PIL import ImageGrab
try:
    # 使用已安装的 MSS 仅截取屏幕中已确认的可见客户区，每次用完释放设备上下文。
    from mss import MSS
    from mss.exception import ScreenShotError
except ImportError:
    MSS=None
    ScreenShotError=OSError

# 所有页面逻辑都使用存档模板的客户区坐标。窗口边框不参与缩放。
SIZE = (1920, 1080)
PROCESS = "silverpalaceclient-win64-shipping.exe"
# 按键白名单与释放进程共用同一份常量，不开放文本输入、剪贴板或任意后台窗口操作。
cv2.setNumThreads(2)


class Stopped(RuntimeError):
    """操作者要求立即停下，与识别失败分开报告。"""


class FocusLost(Stopped):
    """原游戏失焦且没有可用的局内暂停，终止这次执行。"""


class FocusChange(Exception):
    """通知红藤主循环放弃当前帧。它不是识别错误，普通重读和故障恢复不能吞掉它。"""


class InputPending(Exception):
    """输入尚未发出，要求先退出按键托管锁，再等原窗口和人工按键恢复。"""


class RefreshInput(InputPending):
    """普通界面证据缺失或过期。只供尚未进入系统发送的动作，须在托管锁外重取画面。"""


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
               "entry_lost":"便携启动器已退出，已停止","cancelled":"已按要求停止","sleep":"检测到休眠或唤醒，已停止",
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
    return "f9" if getattr(ctx.stop,"_maid49_f9",False) else "cancelled"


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
    if frame[::16, ::16].std() < 3:
        raise RuntimeError("截图为空或过暗，未执行操作")
    if (width, height) != SIZE:
        frame = cv2.resize(frame, SIZE, interpolation=cv2.INTER_AREA if width > 1920 else cv2.INTER_LINEAR)
    return frame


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
        if (not gui.IsWindow(self.hwnd) or not gui.IsWindowVisible(self.hwnd)
                or gui.IsIconic(self.hwnd) or self != Game.inspect(self.hwnd)
                or gui.GetClassName(self.hwnd) != "UnrealWindow"
                or gui.GetWindowText(self.hwnd).strip() not in ("SilverPalace", "白银之城", "Silver Palace")):
            raise RuntimeError("游戏已关闭、移动、最小化或尺寸有变，请重新检测")
        if foreground and gui.GetForegroundWindow() != self.hwnd:
            raise FocusLost(STOP_MESSAGES["focus_lost"])
        width, height = self.size
        if height < 720 or abs(width - height * 16 / 9) > 2:
            raise RuntimeError(f"客户区为 {width}×{height}，请使用 16:9，至少 1280×720")

    def point(self, x, y):
        """将模板坐标转换成屏幕物理像素，禁止越界和负索引。"""
        if not (0 <= x < SIZE[0] and 0 <= y < SIZE[1]):
            raise RuntimeError("指令坐标超出客户区")
        return tuple(start + min(length - 1, round(v * length / limit))
                     for start, length, v, limit in zip(self.origin, self.size, (x, y), SIZE))


class WindowPending(RuntimeError):
    """仅指已知游戏进程的主窗还未建好。窗口冲突、权限变化与失去原窗口使用原有错误。"""

    def __init__(self,message,hwnd=None):
        """首次看见窗口就保留句柄，禁止在后续等待中改为另一个窗口。"""
        super().__init__(message)
        self.hwnd=hwnd


def locate_ready(stop,pid,*,restore=False,expected_game=None):
    """接已有的同一游戏进程。只等主窗和非空客户区，不触发启动，不换 PID、启动时间或窗口。"""
    from devtools import game_launcher
    import vision
    original=game_launcher._image(pid)
    handle=expected_game.hwnd if expected_game is not None else None
    for attempt in range(vision.MAX_RETRIES+1):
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
            if handle is not None and (not gui.IsWindow(handle) or error.hwnd not in (None,handle)):
                raise RuntimeError("等待主窗时原窗口发生变化，未重新选择") from error
            if error.hwnd is not None:
                handle=error.hwnd
            if attempt==vision.MAX_RETRIES:
                raise
            continue
        if ((handle is not None and game.hwnd!=handle) or game_launcher._image(pid)!=original
                or game_pids()!={pid}):
            raise RuntimeError("核实主窗时原游戏进程或窗口发生变化")
        return game


def locate(*,restore=False,stop=None,expected_game=None,expected_pid=None):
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
    # 分身上的两种主动刷新先核实接入时交给本次任务的原窗，再申请还原或聚焦。
    target=getattr(stop,"_maid49_read_window",None)
    if target is not None and (game.pid,game.hwnd)!=target[:2]:
        raise RuntimeError("分身内的原游戏窗口已变化，未请求还原")
    # 最小化窗口的位置是系统占位值，先比句柄和进程，正常还原后再由调用方比对位置和尺寸。
    if (expected_pid is not None and game.pid!=expected_pid or expected_game is not None
            and (game.hwnd,game.pid)!=(expected_game.hwnd,expected_game.pid)):
        raise RuntimeError("原游戏进程或窗口已变化，未请求还原")
    if restore and gui.IsIconic(game.hwnd):
        # 最小化时客户区原点是系统占位值，必须还原后重新取得尺寸，不沿用占位坐标。
        if (len(pids)!=1 or gui.GetWindowText(game.hwnd).strip() not in ("SilverPalace","白银之城","Silver Palace")
                or input_mismatch(game) or not session_guard.unlocked()
                or win32process.GetWindowThreadProcessId(game.hwnd)[1]!=game.pid):
            raise RuntimeError("无法核实最小化的游戏窗口，未还原")
        # 读取本机设置、收据和权限期间也可能收到取消。最后一步再核实启动器和停止信号。
        if not session_guard.launcher_alive():
            raise Stopped(STOP_MESSAGES["entry_lost"])
        if USER.GetAsyncKeyState(wc.VK_F9)&0x8001:
            if stop is not None:
                session_guard.mark_f9(stop)
            raise Stopped(STOP_MESSAGES["f9"])
        if stop is None or stop.is_set():
            raise Stopped(STOP_MESSAGES["cancelled"])
        gui.ShowWindow(game.hwnd,wc.SW_RESTORE)
        restored=Game.inspect(game.hwnd)
        if restored.pid!=game.pid:
            raise RuntimeError("还原期间游戏进程已改变")
        game=restored
    if min(game.size)<=0 and not gui.IsIconic(game.hwnd):
        raise WindowPending("游戏窗口正在建立客户区，尚未就绪",game.hwnd)
    if target is not None and target[2]!=game.size:
        raise RuntimeError("分身内游戏尺寸已变化，未执行本次刷新")
    game.verify(False)
    return game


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
    from devtools import safety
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
    from devtools import input_guard,safety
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
        watch.attach(ctx)
        ctx._guard_game=ctx.game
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
    game=locate()
    if input_mismatch(game):
        raise RuntimeError("分身游戏窗口权限不匹配，未接管")
    deadline=time.monotonic()+seconds
    prompted=False
    while time.monotonic()<deadline:
        if USER.GetAsyncKeyState(wc.VK_F9)&0x8001:
            session_guard.mark_f9(stop)
        if stop.is_set() or not session_guard.launcher_alive():
            raise Stopped("已取消分身内的手动切回")
        game.verify(False)
        if gui.GetForegroundWindow()==game.hwnd:
            return game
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
                original.verify()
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
    """绑定窗口和急停信号，限制每次执行的时间、输入次数及按键范围。"""

    def __init__(self, game, stop, log, writable=False, timeout=900, batches=1, battles=False):
        """绑定游戏窗口、停止事件和日志。默认只读 15 分钟，连刷按已确认局数一次性限定总动作量。"""
        if type(batches) is not int or not 1 <= batches <= 8:
            raise ValueError("控制器仅支持一至八局")
        self.game, self.stop, self.log = game, stop, log
        self.writable = writable
        self._watch=None
        # 自动切回只由实际可写任务启用，预览和只读识别绝不抢前台。
        self.auto_focus=False
        self.focus_pending=threading.Event()
        self.focus_epoch=0
        self.frame_epoch=0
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
        # 按 180 秒每秒 5 次普攻加防御、切人和 UI 余量，历练每局硬上限 1150 次。
        # 只对显式创建的历练任务生效，不在循环内部重置上限，其他任务仍沿用原值。
        self.action_limit = 1150*batches if battles is True else (500 if batches == 1 else 530*batches)
        self.last_frame = 0.0
        self.fast_capture=MSS is not None

    @property
    def phase(self):
        """返回当前动作阶段代号，不读取截图或用户资料。"""
        return self._phase

    @phase.setter
    def phase(self,value):
        """运行进度只接收内部阶段，由日志模块按固定字典转换。"""
        self._phase=value
        if self.run_record is not None:
            task_timing.mark(value)
            self.run_record.stage(value)

    def _check_stop(self):
        """检查 F9、共享停止事件和分身许可。切回窗口前也可调用，不递归触发失焦恢复。"""
        if USER.GetAsyncKeyState(wc.VK_F9) & 0x8001:
            latch_stop(self,"f9")
        if session_guard.desk is not None and not session_guard.launcher_alive():
            latch_stop(self,"entry_lost")
        # 持键、滚轮和视角转动也经过这里。只收回旧游戏日的后续输入，保留已有票据和原始停止首因。
        day=getattr(self.stop,"_maid49_day",None)
        if day is not None and not self.stop.is_set():
            from devtools import energy_clock
            if energy_clock.day(int(time.time()))!=day:
                latch_stop(self,"new_day")
        if self.stop.is_set():
            raise Stopped(STOP_MESSAGES[stop_event(self)])

    def check(self, foreground=True):
        """每次循环都锁存 F9，任务超时、切走或窗口改变时抛错中止。"""
        self._check_stop()
        if time.monotonic() >= self.end:
            raise RuntimeError("已到本次运行时限")
        # 识别中即使已经切回来，也要丢弃旧画面。后台等待只核实身份、时限、停止和 F9。
        gate=vars(self).get("vine_focus")
        if (foreground and self._watch is not None and self._watch.armed.is_set() and self._watch.can_resume()
                and (gui.IsIconic(self.game.hwnd) or gui.GetForegroundWindow()!=self.game.hwnd)):
            self._watch.pause_focus()
        if foreground and gate is not None and (gate.pending.is_set() or self.focus_pending.is_set()):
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
            if (foreground and self._watch is not None and self._watch.can_resume()
                    and gui.IsWindow(self.game.hwnd)
                    and (gui.IsIconic(self.game.hwnd) or self._watch.loading_shift() is not None)):
                self._watch.pause_focus()
                if gate is not None:
                    raise FocusChange() from None
                self._resume_focus()
                return
            raise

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
        latest=fit_game(candidate,self.stop,self.preferences,self.log)
        watch.seal.verify(latest)
        self._check_stop()
        # 上面已用同一个看护和进程指纹核过位置，下一帧继续使用这一份绑定。
        self.game=self._guard_game=latest
        self._frame=self._outside_pointer=None
        self.last_frame=0.
        self.log("加载时游戏窗口移动，已核实原窗口，重新读取画面")
        return True

    def _resume_focus(self):
        """松键后仅切回本轮绑定的游戏，系统拒绝切换时等原窗口，F9 和运行时限始终有效。"""
        watch=self._watch
        # 离开红藤主循环时若恰好失焦，已失去本局的等待资格，不能转为通用自动抢回。
        if vars(self).get("story_wait") is True:
            # 独立小工具只在玩家自己切回后重建点击许可。绝不沿用切窗前的坐标或申请前台。
            raise FocusChange()
        # 原桌面沿用用户设置。分身未启用自动切回时只等原窗口，不抢焦点、不向其他程序输入。
        if (not self.auto_focus and session_guard.desk is None) or vars(self).get("vine_focus") is not None:
            latch_stop(self,"focus_lost")
            raise FocusLost(STOP_MESSAGES["focus_lost"])
        if self._committing:
            raise InputPending()
        started=time.monotonic()
        next_try=started
        # 如果先由看护发出失焦信号，任务线程也在此等已占用的按键安全释放。
        watch._release()
        # 松键失败会锁存停机。在获得确认前不提示已松键，也不申请恢复窗口。
        watch.verify(foreground=False)
        self.log("游戏暂时失焦，已松键，"+("正在切回原游戏" if self.auto_focus else "等原游戏回到前台")+"。F9 可停止")
        # 立即申请一次，其后拉开间隔，不向别的窗口发按键或点击。
        while self.focus_pending.is_set():
            watch.verify(foreground=False)
            if time.monotonic()>=self.end:
                raise RuntimeError("等待游戏回到前台已达本次任务时限")
            hwnd=self.game.hwnd
            self._bound_game()
            if watch.busy():
                # Alt+Tab 尚未松开时不争抢系统切换器，抬起后立即申请回到原游戏。
                self.stop.wait(.025)
                continue
            if not self._loading_position(watch):
                continue
            if self.auto_focus and time.monotonic()>=next_try:
                next_try=time.monotonic()+.65
                try:
                    self._activate_game()
                except RuntimeError:
                    self._check_stop()
                    if watch.loading_shift() is not None:
                        continue
                    raise
            if gui.GetForegroundWindow()==hwnd and not gui.IsIconic(hwnd) and self._cover() is None:
                # 让焦点动画完成一帧，期间 F9 仍由独立看护和停止事件处理。
                if self.stop.wait(.06):
                    self.check(False)
                if gui.GetForegroundWindow()==hwnd and not gui.IsIconic(hwnd) and self._cover() is None:
                    # 恢复后再核对原进程与客户端，切窗后不能继承先前按键的授权。
                    try:
                        self.game.verify(False)
                        if watch.seal is not None:
                            watch.seal.verify(self.game)
                    except RuntimeError:
                        if gui.IsIconic(hwnd) or watch.loading_shift() is not None:
                            continue
                        raise
                    # 不能在恢复里递归等待第二次切窗。重新武装后若又失焦，仍在本循环处理。
                    with watch.focus_lock:
                        self.focus_pending.clear()
                        watch.armed.set()
                    if gui.GetForegroundWindow()!=hwnd or gui.IsIconic(hwnd) or self.focus_pending.is_set():
                        watch.pause_focus()
                        continue
                    elapsed=time.monotonic()-started
                    self.focus_waited+=elapsed
                    self.log(f"已切回原游戏，暂停 {elapsed:.2f} 秒，按当前页面继续")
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

    def _activate_game(self):
        """只恢复本次绑定的游戏窗口。系统暂拒切换时交给调用方继续轮询，不对其他窗口发键。"""
        hwnd=self.game.hwnd
        self._bound_game()
        if gui.IsIconic(hwnd):
            self._check_stop()
            gui.ShowWindow(hwnd,wc.SW_RESTORE)
        if gui.IsIconic(hwnd):
            return
        self.game.verify(False)
        try:
            self._check_stop()
            gui.SetForegroundWindow(hwnd)
        except pywintypes.error:
            # 仅对已核实的游戏请求正常窗口激活，不移动用户窗口、不修改系统前台策略。
            self._check_stop()
            USER.BringWindowToTop(hwnd)

    def request_focus(self):
        """申请本轮原游戏前台。切换失败保留窗口和当前任务，不向前台其他程序发键。"""
        if not self.writable:
            raise RuntimeError("只读检查不会改变游戏前台状态")
        protect(self).verify(foreground=False)
        self.check(False)
        if gui.GetForegroundWindow()!=self.game.hwnd:
            self._activate_game()
            return
        # 失焦期间游戏自行回到前台时只等稳定，不能绕过遮挡检查或再次调整窗口层次。
        if vars(self).get("vine_focus") is not None:
            return
        # 桌面部件可能以不激活方式刚好盖住一角。只有显式勾选的启动阶段允许提到前方一次。
        # 不移动、不置顶、不操作遮挡窗口，真正抓图和落点检查仍保留。
        other=self._cover()
        if other:
            try:
                self.check()
                if not gui.GetWindowLong(other,wc.GWL_EXSTYLE)&wc.WS_EX_TOPMOST:
                    self._check_stop()
                    if USER.BringWindowToTop(self.game.hwnd):
                        self.log("检测到局部遮挡，已请求将原游戏显示在前")
            except pywintypes.error:
                self.log("无法核实窗口层次，请检查游戏是否被遮挡")

    def _cover(self):
        """读取四角和中心的窗口归属，无遮挡返回空。屏幕以外返回零，不允许继续取图。"""
        for x,y in ((8,8),(1911,8),(8,1071),(1911,1071),(960,540)):
            owner=gui.WindowFromPoint(self.game.point(x,y))
            if owner!=self.game.hwnd:
                return owner or 0
        return None

    def focus(self, seconds=20):
        """启动时沿用本轮前台策略。自动模式定期重试，手动模式等用户切回。"""
        watch=protect(self) if self.writable else None
        retry=bool(watch and self.auto_focus)
        next_request=time.monotonic()+.5
        if gui.GetForegroundWindow()!=self.game.hwnd:
            self.log("正在切回游戏，F9 可停止" if retry else f"请在 {seconds} 秒内切回游戏，F9 可立即停止")
        # 自动模式不因手动交接的 20 秒倒计时退回控制台，沿用本轮任务的总时限。
        until = self.end if retry else time.monotonic()+seconds
        # Windows 可能暂时拒绝窗口激活。八秒仍不在前台时告知原因，每半分钟最多提示一次。
        # 仅重试正常激活请求，不能向当前的其他应用发送按键或点击。
        notice_at=time.monotonic()+8
        while time.monotonic() < until:
            self.check(False)
            if gui.GetForegroundWindow() == self.game.hwnd:
                if watch is not None:
                    watch.acquire()
                self.wait(.12)
                return
            # 只恢复绑定的游戏窗口，系统拒绝时每 1.5 秒重试，避免连续抢占前台。
            if retry and time.monotonic()>=notice_at:
                notice_at=time.monotonic()+30
                self.log("还在等游戏回到前台，可点游戏标题栏继续。F9 可停止")
            if retry and time.monotonic()>=next_request:
                self.request_focus()
                next_request=time.monotonic()+1.5
            self.stop.wait(.05)
        raise RuntimeError("等待游戏到前台超时")

    @task_timing.measure("capture")
    def _capture(self,bounds):
        """从已验证的物理屏幕区域取 BGR。采集错误才回退，切窗、遮挡或 F9 由外层直接中止。"""
        if self.fast_capture:
            try:
                # 1080p 实测 MSS 中位约 24 毫秒，Pillow 约 63 毫秒。局部 256×68 约 6 毫秒。
                with MSS() as source:
                    pixels=np.asarray(source.grab(bounds))
                    return cv2.cvtColor(pixels,cv2.COLOR_BGRA2BGR)
            except (OSError,ScreenShotError,cv2.error):
                self.fast_capture=False
                self.check()
                self.log("客户区快速截屏暂不可用，本次改用兼容截屏")
        rgb=ImageGrab.grab(bounds,all_screens=True)
        return cv2.cvtColor(np.asarray(rgb),cv2.COLOR_RGB2BGR)

    def _strip(self,box,shape):
        """仅读取游戏内指定小框。传入 1080p 边界和输出尺寸，切窗期间采到的图一律丢弃。"""
        left,top,right,bottom=box
        # 账户标识与交互提示共用同一处理，先后都检查区域归属，绝不把其他窗口送进识别器。
        # 切回原窗口期间可能重新核实了加载页的位置，每次补读都按新原点计算区域。
        while True:
            self.check()
            epoch=self.focus_epoch
            points=tuple(self.game.point(x,y) for x,y in ((left,top),(right-1,top),(left,bottom-1),
                         (right-1,bottom-1),((left+right)//2,(top+bottom)//2)))
            x,y=self.game.origin
            w,h=self.game.size
            bounds=(x+round(left*w/1920),y+round(top*h/1080),x+round(right*w/1920),y+round(bottom*h/1080))
            if any(gui.WindowFromPoint(p)!=self.game.hwnd for p in points):
                self._obscured()
                continue
            band=self._capture(bounds)
            self.check()
            if epoch==self.focus_epoch and all(gui.WindowFromPoint(p)==self.game.hwnd for p in points):
                return band if band.shape[1::-1]==shape else cv2.resize(band,shape,interpolation=cv2.INTER_LINEAR)

    def interaction_strip(self):
        """战后行走时只读 F 键与文字所在的 256×68 区域，只能让移动提前结束。"""
        return self._strip((912,530,1168,598),(256,68))

    def account_strip(self):
        """只供内存中匹配游戏编号，不改变通用遮罩或输入时限。"""
        return self._strip((0,1035,420,1080),(420,45))

    def guard_login_reward(self,frame=None):
        """传入当前帧或先读花章。仅明确启用的任务可领，返回真表示领取后已重新核实原窗口。"""
        import vision
        if frame is None:
            # 开始接管或读不到编号时先查 48 像素的花章，其他画面不做整页识别。
            if not vision.login_emblem(self._strip((814,282,862,330),(48,48))):
                return False
            # 不复用编号小块，独立诊断路径只取遮罩后的原窗口，不触发教学处理或切窗。
            frame=self.diagnostic_frame()
        days=vision.login_reward_days(frame)
        if days is None:
            # 旧任务被中断时可能只留下领后页面。没有原任务凭据时只提示，不把它当成新卡或账号缺失。
            if vision.login_emblem(frame[282:330,814:862]):
                from devtools import monthly
                if monthly.prize_days(frame) is not None:
                    raise vision.ResourcePrompt("游戏已显示月卡奖励回执，当前任务没有发起本次领取")
            return False
        self.check()
        if vars(self).get("_reconnecting"):
            raise vision.ResourcePrompt("重连时出现月卡，账号尚未重新核实，请手动处理")
        if not self.writable or vars(self).get("auto_monthly") is not True:
            raise vision.ResourcePrompt("月卡领取页挡住游戏，本次任务未启用自动领取")
        from devtools import monthly
        return monthly.collect(self,days)

    def tier_strip(self):
        """只补读普通选阶的右上精力与右栏标题。原帧仍用于按下前独立复核，切窗后的补帧作废。"""
        return self._strip((1430,36,1740,157),(310,121))

    def _obscured(self):
        """捕获中发生切窗或遮挡时先暂停。只读及未启用自动聚焦的任务仍按原策略退出。"""
        if self._watch is not None and self._watch.can_resume():
            self._watch.pause_focus()
            self.check()
            return
        raise Obscured("游戏客户区被遮挡或超出屏幕，请移开其他窗口")

    def _pixels(self):
        """只截取前台游戏客户区，遮挡或截取期间切窗即丢弃，屏蔽左下角账号区。"""
        self.check()
        # 截图横跨切窗时直接作废并重抓。切回前不对其他应用画面做任何识别。
        while True:
            self.check()
            epoch=self.focus_epoch
            # 原窗口在加载时可能移动过，不沿用失焦前的截屏坐标。
            x,y=self.game.origin
            w,h=self.game.size
            if self._cover() is not None:
                self._obscured()
                continue
            pixels=self._capture((x,y,x+w,y+h))
            self.check()
            if epoch==self.focus_epoch and self._cover() is None:
                break
        # 同一已核实进城组中的纯黑过场也是有效新帧。仅接受原尺寸的真实客户区，其他流程仍拒绝空帧。
        if vars(self).get("_city_series") is not None:
            from devtools import recovery
            if recovery.entry_active(self) and pixels.shape==(SIZE[1],SIZE[0],3):
                pixels[1035:,:420]=0
                return pixels
        bgr = normalize(pixels)
        bgr[1035:, :420] = 0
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
                or vars(self).get("_account_pages")
                or self.phase=="lesson_card" or vars(self).get("_monthly")
                or self._watch.held.active or vars(self).get("_payment") or vars(self).get("_brewing")):
            return frame
        # 任务内由现有控制器依次执行，读数、核账、持键和授权撤销阶段不插入小工具输入。
        if vars(self).get("story_allowed"):
            from devtools import story_skip
            frame=story_skip.handle(self,frame)
        import vision
        card=vision.lesson_card(frame)
        if not card:
            return frame
        start=self.phase
        self.phase="lesson_card"
        try:
            # 共用页面有视频动画，以底部分页亮点是否移动为准。一张最多点两次，整组最多十二次。
            deadline=time.monotonic()+18.
            previous=None
            retry_at=0.
            repeats=steps=0
            while time.monotonic()<deadline:
                self.check()
                if not card:
                    # 两张之间视频框会暂时消失，稍等一帧，不把过渡黑屏当作已恢复。
                    self.wait(.09)
                    frame=self._fresh_frame()
                    card=vision.lesson_card(frame)
                    if not card:
                        if steps:
                            self.log(f"教学已关闭 · 共处理 {steps} 步，恢复原任务")
                        return frame
                tab,point=card
                same=previous and abs(previous[0]-tab)<6 and previous[1]==point
                if point and (not same or time.monotonic()>=retry_at):
                    if steps>=12 or same and repeats>=2:
                        raise RuntimeError("教学按钮没有响应，保留当前教程")
                    from devtools import screen_guard
                    try:
                        self.click(*point)
                    except screen_guard.LessonChanged:
                        # 只有按下前画面变化才会走此处。淡出时不补按，若下一页仍在就按实际按钮处理。
                        self.wait(.07)
                        frame=self._fresh_frame()
                        card=vision.lesson_card(frame)
                        continue
                    repeats=repeats+1 if same else 1
                    previous=card
                    retry_at=time.monotonic()+1.25
                    steps+=1
                    self.log("教学纠错 · "+("关闭最后一页" if point==(960,1011) else "下一页"))
                    self.wait(.16)
                else:
                    self.wait(.06)
                frame=self._fresh_frame()
                card=vision.lesson_card(frame)
            raise RuntimeError("教学仍在展示，未确认下一步")
        finally:
            self.phase=start

    def _fresh_frame(self,*,observe_only=False):
        """记录新画面并作废上次判定。observe_only 为原动作的补读，期间不自动插入任何其他输入。"""
        while True:
            epoch=self.focus_epoch
            self._frame=self._pixels()
            if epoch==self.focus_epoch:
                self.frame_epoch=epoch
                break
        self._frame.setflags(write=False)
        self._combat=None
        self._menu_mark=None
        self._seek_marker=None
        self._seek_prompt=None
        self.last_frame=time.monotonic()
        if vars(self).get("_city_series") is not None:
            # 进城连点期间只取图。若已出现月卡，先撤销余下点击，后续正式预检再按原授权独立核实。
            return self._frame
        # 换日可能出现在导航中。领取模块正在回读时不能递归进入，返回的必须是处理后的新帧。
        if self.writable and observe_only:
            import vision
            # 重建旧意图时不能插入月卡、教学或跳过。若此时页面已切换，先交原业务重新辨认。
            if vision.login_reward_days(self._frame) is not None:
                raise vision.ResourcePrompt("重新定位时已出现月卡页，未向旧位置输入")
        elif self.writable and vars(self).get("_monthly") is None:
            self.guard_login_reward(self._frame)
        return self._frame

    def _recheck_input(self,error,count,code=None,point=None):
        """在托管锁外接收未发出的冲突或读图失败。返回本动作已重建次数，绝不回调业务或发送按键。"""
        from devtools import recovery
        import vision
        self.check()
        watch=self._watch
        watch.proof=watch.confirmed=watch.target=None
        # 普通输入冲突由玩家松手和本次时限约束。只有尚未发送的普通控件可以分轮重建证据。
        if isinstance(error,RefreshInput):
            name=recovery.STAGE_NAMES.get(self.phase,"操作入口")
            count+=1
            if not vision.wait_retry(self,count):
                if self.phase=="mail_back":
                    from devtools import menu_recovery
                    raise menu_recovery.Unreadable("邮箱返回连续复核未通过，尚未按下") from error
                raise RuntimeError(f"{name} · 连续复核仍未核实同一控件或定位，未按下") from error
            self.log(f"{name} · 控件还在变化，第 {count}/{vision.MAX_RETRIES} 次重新定位，未按下")
        self._retry_input(code,point)
        return count

    def _retry_input(self,code=None,point=None):
        """只处理尚未按下的意图。参数为冲突键和原按钮中心，返回后必须重新走完整的输入入口。"""
        from devtools import screen_guard
        self.check()
        watch=self._watch
        # 月卡声明仅对原窗口的连续前台有效。一旦移动或按下时被打断，连关闭动作也不重发。
        if vars(self).get("_monthly") is not None:
            import vision
            raise vision.ResourcePrompt("月卡领取结果待核对，未重复点击" if self.claim_attempted
                                        else "月卡领取页已变化，未继续")
        if not (watch.can_resume() or watch.same_foreground()):
            watch.fail("interference")
        # 收费落盘以及正在进行的拖动不具备重试条件。保留同一笔待核对记录。
        payment=vars(self).get("_payment")
        if (self.phase in screen_guard.PAID and payment is not None and
                (payment is not vars(self).get("_reward_quote") or vars(self).get("_sent"))):
            raise RuntimeError("确认已登记，切窗后未重复提交，请核对这一次结果")
        if watch.held.active:
            watch._release()
            watch.verify(foreground=False)
            raise RuntimeError("拖动中断，已松开按键，未重复拖动")
        gate=vars(self).get("vine_focus")
        if gate is not None:
            # 人工长按也计入本局暂停上限，不能先在通用循环等到松手才开始计时。
            gate.signal(code)
            raise FocusChange()
        # 切窗时暂时占用的 Alt、鼠标或游戏键只延后当前动作，不累计失败或吞掉急停。
        while watch.busy(code):
            if vars(self).get("_city_series") and time.monotonic()>=self._city_series.until:
                raise screen_guard.TitleChanged("本组进城点击已到时，未补发")
            self.stop.wait(.025)
            self.check()
        if self.phase in ("menu_return","pass_chronicle","pass_book","pass_notice_close","coffee_recover"):
            raise screen_guard.NavChanged("键鼠或前台已变化，未继续旧的返回或切页")
        if self.phase in ("pass_experience","pass_items"):
            from devtools import passbook
            return passbook.restore_claim(self,point)
        if any(vars(self).get(k) is not None for k in ("_vine_submit","_vine_store","_hand_step")):
            raise screen_guard.NavChanged("牌桌或原店操作尚未发送，恢复后重读原目标")
        if self.phase=="daily_claim" and vars(self).get("_daily_row") is not None:
            from devtools import chores
            return chores.restore_reward(self,point)
        if vars(self).get("_selection_preview") and self.phase in ("vine_select","coffee_select"):
            raise screen_guard.NavChanged("预览行刚被切换，重新核对原目标")
        if screen_guard.entering(self):
            # 开始页已绑定指针状态和焦点，不能把干扰前的按钮交给普通轮廓重试。
            raise screen_guard.TitleChanged("开始页指针或焦点有变化，重新核实",button="_title_wake" not in vars(self))
        if self._combat is not None:
            raise screen_guard.CombatChanged("窗口或按键刚恢复，按新画面重新决定战斗动作")
        if self.phase in ("case_seek","case_open"):
            # 刚恢复的周本只能从当前完成画面重新判断，不能重放切窗前的转镜、走路或交互。
            raise screen_guard.SeekRefocus("切回周本，重新找光环和交互栏")
        if self.phase=="seek" and (vars(self).get("_seek_marker") is not None
                                   or vars(self).get("_seek_camera") is not None):
            raise screen_guard.SeekRefocus("窗口或按键刚恢复，重新定位奖励")
        if vars(self).get("_brewing") is not None:
            raise screen_guard.BrewMoving("计时操作已错过，重新观察当前制作步骤")
        if self.phase=="coffee_play" and vars(self).get("_coffee_choice") is not None:
            # 选料证据与本杯原图绑定，必须由订单流程重建，不能给新帧复用上一次的点位。
            raise screen_guard.OrderChanged("订单或选料画面已变化，重新核实本杯")
        if self.phase in screen_guard.PAID and payment is not None:
            # 仅尚未落盘的报价到达此处。切窗后同价界面不一定属于原号，先重新双帧验号。
            from devtools import receipts
            receipts.check_quote_owner(self,payment)
            if self.phase in ("reward_claim","case_claim","refill_confirm","coffee_start"):
                return screen_guard.refresh_quote(self,point)
        # 传送专用凭据绑定原帧。鼠标冲突后不能仅拿新画面和旧按钮比轮廓，也不能沿用旧帧的关名。
        if vars(self).get("_map_pending") is not None:
            if code==wc.VK_LBUTTON and point is not None and screen_guard.pending_transfer(self):
                raise screen_guard.TransferChanged("快速移动尚未按下，重读同名地图")
            raise RuntimeError("传送目标或发送状态已变，未再次点击")
        # 入口和列表的点击仍未发出。交回发起它的循环读取新帧，可适应转场中的按钮位移。
        if screen_guard.account_move(self) or vars(self).get("_local_nav") is not None or (
                self.phase in ("material_list","gear_catalog") and point not in ((941,551),(1137,520),None)):
            raise screen_guard.NavChanged("焦点恢复，重新定位原入口")
        if vars(self).get("_tier_choice") is not None:
            # 旧按钮轮廓无法区分同一个列表里的不同关卡，切回时重查完整的选阶条件。
            return screen_guard.restore_tier(self,point)
        previous=self._frame
        mark=vars(self).get("_menu_mark")
        prompt=vars(self).get("_seek_prompt") is previous
        # 仅在被打断时重新读目标。普通运行不增加截图或等待。
        import vision
        before=self.delivered
        phase=self.phase
        self.wait(.04)
        if mark is not None and self.phase=="affairs":
            # 仅重试还没按下的事务入口。失焦后必须在原游戏上同时核实原目标、可用横条和三个棋子。
            from devtools import activity_marks
            if (point!=activity_marks.AFFAIRS_POINT or mark[1]!=self.phase or mark[2].text!="万能事务"
                    or mark[2].x!=activity_marks.HUB[1][0] or mark[2].y!=activity_marks.HUB[1][1]):
                raise RuntimeError("城中动向原目标已变，未使用旧落点")
            for frame in vision.samples(self,notify_after=2,observe_only=True):
                if frame is not None and activity_marks.hub(frame) and activity_marks.affairs_bar(frame):
                    self.check()
                    if self.frame_epoch==self.focus_epoch and not self.focus_pending.is_set():
                        self._menu_mark=(frame,self.phase,mark[2])
                        return
            raise RuntimeError("未能重新核实城中动向入口，未重复点击")
        # 缺一帧时先留在原页。不能按已经变化的坐标，也不能把相似度当作支付、寻路或业务许可。
        for fresh in vision.samples(self,notify_after=2,observe_only=True):
            if self.delivered!=before or self.phase!=phase:
                raise RuntimeError("重新定位时已进入其他步骤，未按原按钮")
            if fresh is None or self.frame_epoch!=self.focus_epoch or self.focus_pending.is_set():
                continue
            if phase in screen_guard.PAID and payment is not None and self.energy_session.verify_account(self)!=payment.owner:
                raise RuntimeError("切窗后账号有变化，未继续确认")
            if prompt and phase=="seek":
                from devtools import beacon
                if not beacon.interaction(fresh):
                    raise screen_guard.SeekChanged("交互提示已经移开，重新观察")
                self._seek_prompt=fresh
            if mark is not None:
                from devtools import activity_marks
                action=activity_marks.probe(fresh,(phase,))
                if not action or not action[1].near(mark[2]):
                    continue
            if point and previous is not None and not screen_guard._button_visible(previous,fresh,point):
                continue
            self.check()
            if self.frame_epoch!=self.focus_epoch or self.focus_pending.is_set() or fresh is not self._frame:
                continue
            if mark is not None:
                self._menu_mark=(fresh,*action)
            # 仅更新原目标。返回后还须由 guard、confirm 和托管线程逐项复核。
            return
        from devtools import recovery
        name=recovery.STAGE_NAMES.get(phase,"当前操作")
        raise RuntimeError(f"{name} · 连续六次未找回原入口，未点击旧位置")

    def guard(self):
        """拒绝只读模式下的输入，过期画面和超量动作同样停止。"""
        self.check()
        if not self.writable:
            raise RuntimeError("只读模式禁止操作游戏")
        if self._watch is not None:
            self._watch.check_epoch()
        if not self.last_frame or time.monotonic() - self.last_frame > 5:
            # 已核实的动态步骤可能在进入看护前过期。只交回尚未发出的决定，仍由原循环限时读新帧。
            if self.last_frame and self._watch is not None and self._watch.ctx is self:
                from devtools import screen_guard
                if self.phase in ("menu_return","pass_chronicle","pass_book","pass_notice_close","coffee_recover"):
                    raise screen_guard.NavChanged("返回或切页已过期，未重复发送")
                if any(vars(self).get(k) is not None for k in ("_vine_submit","_vine_store","_hand_step")):
                    raise screen_guard.NavChanged("本局操作凭据过期，重新确认原手牌或原货架")
                if self.phase=="daily_claim" and vars(self).get("_daily_row") is not None:
                    raise RefreshInput("本次漫游画面已过期，未按下")
                if self.phase in ("pass_experience","pass_items") and vars(self).get("_pass_claim"):
                    raise RefreshInput("本次行令画面已过期，未按下")
                if screen_guard.entering(self):
                    screen_guard.expired("enter",ctx=self)
                if screen_guard.renewable(self):
                    if screen_guard.account_move(self):
                        raise screen_guard.NavChanged("核号导航画面已过期，未按下")
                    raise RefreshInput("普通导航画面已过期，未按下")
                if self.phase in screen_guard.COMBAT and self._combat is not None:
                    raise screen_guard.CombatChanged("战斗动作已过期，重新核对目标")
                if self.phase=="coffee_play" and vars(self).get("_brewing") is not None:
                    raise screen_guard.BrewMoving("制作动作已过期，重新观察当前步骤")
                if self.phase=="coffee_play" and vars(self).get("_coffee_choice") is not None:
                    raise screen_guard.OrderChanged("选料画面已过期，重新核实本杯")
                if self.phase in ("seek","case_seek","case_open") and not vars(self).get("_reward_opened"):
                    raise screen_guard.SeekChanged("本次寻路方向已过期，重新观察")
            raise RuntimeError("画面已过期，请重新识别")
        if self.actions >= self.action_limit:
            raise RuntimeError(f"已达到本次 {self.action_limit} 个动作的上限")
        if self._watch is None or self._watch.ctx is not self:
            raise RuntimeError("缺少有效的输入看护，已停止")
        # 此处只准备本帧动作。身份文件由实际按下、移动前以及看护线程检查，不在同一动作里读三遍。
        self._watch.verify(identity=False)
        self._watch.check_epoch()
        self._watch.validate_frame(self)
        self.actions += 1

    def move(self, x, y):
        """仅移动到无遮挡的客户区位置，返回屏幕坐标供点击前复核。"""
        self.guard()
        point = self.game.point(x, y)
        if gui.WindowFromPoint(point) != self.game.hwnd:
            self._watch.interrupted()
        # 实机上定位失败可能返回错误码 0，不能把它当作成功，更不能沿用旧位置按下鼠标。
        try:
            # 移动指针本身也可能触发悬停。先核实最新画面及模板落点，移动后再重新取图确认按下。
            self._watch.confirm_frame(self,(x,y),moving=True)
            self._watch.target=point
            self._watch.before_move(point)
            win32api.SetCursorPos(point)
        except pywintypes.error as exc:
            # 实机有过错误码为零的定位失败。仅在同一前台游戏且没有持键时重建坐标。
            from devtools import screen_guard
            self.check()
            if (self._watch.same_foreground() and not self._watch.held.active
                    and (self.phase in ("pass_chronicle","pass_book","pass_notice_close") or vars(self).get("_vine_submit")
                         or vars(self).get("_vine_store") or vars(self).get("_hand_step"))):
                raise screen_guard.NavChanged("鼠标尚未定位，重新核实原目标") from exc
            if self._watch.same_foreground() and vars(self).get("_pass_claim") and not self._watch.held.active:
                raise RefreshInput("行令一键收取鼠标尚未定位，未按下") from exc
            if self._watch.same_foreground() and screen_guard.renewable(self):
                raise RefreshInput("鼠标尚未定位，未发送按下") from exc
            if screen_guard.entering(self):
                raise screen_guard.TitleChanged("开始页定位未完成，重新核实",button="_title_wake" not in vars(self)) from exc
            raise RuntimeError("鼠标定位失败，未点击。请检查游戏和助手是否在同一前台桌面、权限是否一致") from exc
        return point

    @contextmanager
    def _press(self,code,point=None,*,repeat_at=None):
        """托管按下和松开。只有剧情复点和同组进城点击使用单调时刻，等待期间不持松键锁。"""
        refreshes=0
        entry=vars(self).get("_city_series") if self.phase=="enter" else None
        with ExitStack() as stack:
            while True:
                try:
                    if point is not None:
                        self.move(*point)
                        # 普通操作保留一帧悬停。已核实的首次进城和定时复点不额外等 40 毫秒。
                        if entry is None and repeat_at is None and not (self.phase=="enter" and "_title_cursor" in vars(self)):
                            self.wait(.04)
                    else:
                        self.guard()
                        if code in (wc.VK_LBUTTON,wc.VK_RBUTTON,wc.VK_MBUTTON):
                            self._play_pointer()
                        self._watch.target=None
                    self._watch.confirm_frame(self,point)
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
                    stack.enter_context(self._watch.held.press(code))
                    self.delivered+=1
                    if self.phase=="enter" and code==wc.VK_LBUTTON:
                        self.entry_pressed=time.monotonic()
                    break
                except InputPending as error:
                    refreshes=self._recheck_input(error,refreshes,code,point)
            yield

    def _park_click(self,x,y):
        """接收刚松开的客户区点击坐标，仅在已核对的菜单把可见指针移往空白处，返回是否移动成功。"""
        # 制作台的订单在左上，选料和计时槽靠右，步骤标题在左下。结算操作集中在最下方。
        # 统一落到 1920×1080 的左下偏中空隙。战斗、视角、拖动和需要悬停的界面不经过这里。
        # 主菜单底栏止于客户区 y=625。地产棋子位于 (517,588)，返回时仍在原处，
        # 若指针留在那里会盖住“地产”第二个字。四个导航入口均在抬起后移到下方空白处。
        menu=self.phase in ("activity_hub","estate_card","pass_menu","stage_menu") and vars(self).get("_menu_mark") is not None
        # 地产倒计时也在原领取按钮上。只在松键后移开指针，绝不为重读补发领取。
        if not menu and self.phase not in ("estate_claim","coffee_select","coffee_start","coffee_intro","coffee_play","coffee_end",
                              "coffee_claim","coffee_report","coffee_back","coffee_shop_exit","coffee_failure","coffee_recover"):
            return False
        watch=self._watch
        original=self.game.point(x,y)
        rest=self.game.point(760,852)
        if (watch is None or watch.ctx is not self or not watch.armed.is_set() or watch.target!=original
                or watch.held.active or self.frame_epoch!=self.focus_epoch or self.focus_pending.is_set()):
            return False
        try:
            # 松开以后不再取得点击许可。玩家接手或指针被游戏捕获时放弃避让，绝不补发上次点击。
            if (gui.GetForegroundWindow()!=self.game.hwnd or gui.WindowFromPoint(rest)!=self.game.hwnd
                    or not gui.GetCursorInfo()[0]&1 or win32api.GetCursorPos()!=original):
                return False
            watch.before_move(rest)
            self._check_stop()
            if (watch.target!=original or self.frame_epoch!=self.focus_epoch or self.focus_pending.is_set()
                    or watch.held.active or watch.busy(wc.VK_LBUTTON) or watch.busy(wc.VK_RBUTTON)
                    or watch.busy(wc.VK_MBUTTON) or gui.GetForegroundWindow()!=self.game.hwnd
                    or not gui.GetCursorInfo()[0]&1 or win32api.GetCursorPos()!=original):
                return False
            win32api.SetCursorPos(rest)
            # 避让点不能用于任何按下。下一次点击仍需从新画面取得落点和授权。
            watch.target=None
            parked=win32api.GetCursorPos()==rest
            if parked and menu:
                # 只证明本次移动成功，不能作为输入许可。城市入口仍需双帧重认标题和按钮。
                self._menu_park=(self.phase,self.focus_epoch,self.actions,original,rest)
            if parked and self.phase=="estate_card":
                self.log("已移开地产入口上的鼠标，返回时重读棋盘")
            elif parked and not vars(self).get("_parked_once"):
                self._parked_once=True
                self.log("鼠标已移开菜单文字" if menu else "鼠标已移开按钮和提示")
            return parked
        except (InputPending,pywintypes.error):
            # 避让是松开后的附加动作。操作已送达，禁止沿用原输入重试路径。
            return False

    def click(self, x, y):
        """移动并核实目标。按下后即使发生失焦也只松手，让调用方读取一次实际结果。"""
        # 新点击不得沿用之前某次自动停靠的坐标和前台代次。
        self._menu_park=None
        # 读号的重试可能超过旧画面的有效期。只对当前尚未登记的报价重新核图，不能延长旧图时间。
        from devtools import screen_guard
        if (self.phase in ("reward_claim","case_claim","refill_confirm","coffee_start")
                and vars(self).get("_reward_quote") is not None
                and time.monotonic()-self.last_frame>=screen_guard.MAX_AGE/2):
            screen_guard.refresh_quote(self,(x,y))
        sent=False
        try:
            with self._press(wc.VK_LBUTTON,(x,y)):
                sent=True
                self.wait(.045)
            if self.phase=="enter" and not self._watch.held.active:
                # 此击已完成，窗口随后若因加载平移，不让上一击坐标阻止原窗口的重新核实。
                self._watch.proof=self._watch.confirmed=self._watch.target=None
            self.wait(.012)
            self._park_click(x,y)
        except FocusChange:
            # 牌局未发出点击时不能进入已购买、已出牌分支，交回原牌桌重新观察。
            if not sent:
                raise

    def _wheel(self,x,y,ticks,delay,*,panel=False):
        """按已核实的落点滚动一次。仅在事件尚未发出时允许找回焦点并重读当前页。"""
        refreshes=0
        while True:
            try:
                point=self.move(x,y)
                self.wait(delay)
                self._watch.confirm_frame(self,None if panel else (x,y))
                self._watch.before_move(point,stationary=True)
                break
            except InputPending as error:
                refreshes=self._recheck_input(error,refreshes,point=(x,y))
        # WHEEL_DELTA 为 120，一次事件发出后不自动补滚相同的格数。
        win32api.mouse_event(wc.MOUSEEVENTF_WHEEL,0,0,120*ticks,0)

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
        allowed=((x,y,ticks)==(953,561,-30) if keyboard else
                 (x,y,ticks)==(953,561,-5) or x==520 and 150<=y<=950 and abs(ticks)==6)
        if any(type(n) is not int for n in (x,y,ticks)) or not allowed:
            raise ValueError("不允许的滚动位置或步数")
        self._wheel(x,y,ticks,.04)

    def _scroll_panel(self,x,y,ticks):
        """在已验证的列表空白处逐格向下滚动。每格都重查前台、急停和鼠标，只允许两种实测位置。"""
        if (x,y,ticks) not in ((940,743,4),(941,551,6)):
            raise ValueError("只允许滚动战斗辅助列表或潜质实验列表")
        # 第一格定位一次，余下几格共用同一列表。切窗后只补未发出的那一格。
        self._wheel(x,y,-1,.06,panel=True)
        target=self.game.point(x,y)
        for _ in range(1,ticks):
            self.wait(.045)
            try:
                self._watch.confirm_frame(self,None)
                self._watch.before_move(target,stationary=True)
            except InputPending:
                self._retry_input()
                self._wheel(x,y,-1,.06,panel=True)
                continue
            win32api.mouse_event(wc.MOUSEEVENTF_WHEEL,0,0,-120,0)
        self.wait(.045)

    def scroll_settings(self):
        """战斗设置下滚四格。实机模式行由 548 移至 470，可同时读到处决、大招和切人。"""
        self._scroll_panel(940,743,4)

    def scroll_materials(self):
        """潜质探索下滚六格，让第三行腐化实验的价格与前往全部出现在 y=825 上方。"""
        self._scroll_panel(941,551,6)

    def reorder_crowns(self):
        """仅用于已核实的双冠教学。从第一格中点拖到第二格下半，任一帧急停、遮挡或移动立即松开。"""
        # 实机两枚知情者中心 x=340、y=190/252。目标 y=268 在第二格内部，避开空的第三格。
        x=340
        current=self.game.point(x,190)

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
        try:
            with self._press(wc.VK_LBUTTON,(x,190)):
                self.wait(.10)
                for y in range(196,269,6):
                    track()
                    current=self.move(x,y)
                    self.wait(.025)
                self.wait(.10)
                track()
            self.wait(.04)
        except InputPending:
            self.check()
            if before==self.delivered:
                raise
            self.log("调整过程被打断，已松开鼠标，只核对当前皇冠顺序")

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
                self._watch.confirm_frame(self,None,moving=True)
                self._watch.before_move(center)
                if win32api.GetCursorPos()==cursor:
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
        """仅用于行装沙漏分类贴住顶边时抬头一次。360 计数约为当前水平转向上限的四分之一。"""
        Controller._look(self,0,-360)

    def _look(self,dx,dy):
        """将已限幅的横向或纵向视角位移分成小段，焦点变化、停止或超时立即中止。"""
        # 沿用本机标定的每 70 计数一段。无按下操作，不借此点击、拖拽或切换窗口。
        # 只有同一胜场、持有当前宝箱证明的水平追踪用快速节奏。每个小段仍查焦点和急停，
        # 每六小段复核画面。末段按剩余量收尾，普通菜单、周本及俯仰纠偏沿用原步幅。
        following=(not dy and self.phase=="seek" and self._frame is not None
                   and vars(self).get("_seek_marker") is self._frame
                   and (self.task_id=="reward_reach" or vars(self).get("_seek_stage")
                        and self._seek_stage==vars(self).get("last_dungeon")))
        # 远处每小段 160 计数；收近时改用 90，减少最后半个屏标的过冲。
        unit=(160 if abs(dx)>1800 else 90) if following else 70
        steps=(max(abs(dx),abs(dy))+unit-1)//unit
        sent_x=sent_y=0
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
            win32api.mouse_event(wc.MOUSEEVENTF_MOVE,x-sent_x,y-sent_y,0,0)
            self.camera_segments+=1
            if self.phase=="seek" and vars(self).get("_seek_camera") is not None:
                self._reward_pitch=vars(self).get("_reward_pitch",0)+(y-sent_y)
            sent_x,sent_y=x,y
            # 高光指引每小段约半个 60 Hz 帧，降低原地转镜的等待时间。
            self.wait(.008 if following else .018)
