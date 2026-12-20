"""红藤普通牌桌的失焦处理。保留同一局内存状态，所有输入仍由 desktop.Controller 核验。"""
import ctypes as ct
import threading
import time

import desktop


# 这组值只用于失焦，不增加正常出牌的等待。单次最多两分钟，整局累计三分钟，
# 避免来回切换无限续时。恢复后至少稳定 350 毫秒，避免将 Alt+Tab 过渡帧当成牌桌。
MAX_GAP=120.
TOTAL_WAIT=180.
STABLE=.35
# 最多三次主动请求且相隔至少十五秒，每次失焦最多一次。新键鼠操作会取消本次主动请求。
IDLE=4.
COOLDOWN=15.
MAX_REQUESTS=3


class LastInput(ct.Structure):
    """Windows LASTINPUTINFO 只含结构长度和上次输入时刻，不读取内容或其他窗口标题。"""
    _fields_=[("size",ct.c_uint32),("tick",ct.c_uint32)]


def input_stamp():
    """返回本桌面的最后输入刻度和空闲秒数。查询失败只能被动等待用户切回。"""
    last=LastInput()
    last.size=ct.sizeof(last)
    if not desktop.USER.GetLastInputInfo(ct.byref(last)):
        return None
    # 两个毫秒计数均为 32 位，按无符号差值处理系统长时间运行后的回绕。
    return last.tick,((ct.windll.kernel32.GetTickCount()-last.tick)&0xffffffff)/1000


class ReturnToTable:
    """每次普通牌局单独计时。监视线程只做标记，恢复与窗口核验都在任务线程执行。"""

    def __init__(self,game,request):
        """绑定当前游戏快照。仅当用户同时允许尝试切回游戏时才可能请求前台。"""
        self.game=game
        self.request=request is True
        self.pending=threading.Event()
        self.generation=0
        self.since=None
        self.initial=None
        self.conflict=None
        self.elapsed=0.
        self.attempts=0
        self.last_request=-float("inf")
        self.lock=threading.Lock()

    def signal(self,code=None):
        """首次中断立即计时并记下输入刻度。code 是冲突按键，不记录键盘内容或其他窗口信息。"""
        with self.lock:
            if not self.pending.is_set():
                self.since=time.monotonic()
                self.initial=input_stamp() if self.request else None
                self.conflict=code
            self.generation+=1
            self.pending.set()

    def changed(self):
        """暂停中收到新的离开前台通知，仅使连续稳定期失效，不能凭通知重启已经结束的等待。"""
        with self.lock:
            if self.pending.is_set():
                self.generation+=1

    def resume(self,ctx):
        """禁止输入直至原游戏重新稳定，超时或身份变化直接停止。返回后由牌局重新取帧。"""
        if not self.pending.is_set() or ctx.game!=self.game or ctx.claim_attempted:
            raise RuntimeError("牌局窗口或领取状态已经变化，不能续局")
        ctx.last_frame=0.
        # 接管、切窗通知与落点复核可能同时中断。等待托管键全部松开后才进入本局的限时循环。
        watch=vars(ctx).get("_watch")
        if watch is None or vars(ctx).get("vine_focus") is not self:
            raise RuntimeError("牌局看护已变化，停止续打")
        watch.pause_focus()
        watch._release()
        watch.verify(foreground=False)
        start=self.since
        deadline=min(ctx.end,start+MAX_GAP,start+TOTAL_WAIT-self.elapsed)
        stable=None
        initial=self.initial
        allowed=initial is not None and self.attempts<MAX_REQUESTS
        ctx.log("红藤失焦，已暂停输入。切回原游戏后自动核实牌桌，F9 随时停止")
        while True:
            # 不在后台截图。最小化时只核实原进程和窗口，手动模式只等玩家把窗口还原。
            watch.verify(foreground=False)
            ctx.check(False)
            now=time.monotonic()
            if ctx.game!=self.game or ctx.claim_attempted:
                raise RuntimeError("绑定状态已变，未继续牌局")
            if now>=deadline:
                desktop.latch_stop(ctx,"focus_lost")
                raise desktop.FocusLost("等待原游戏回到前台超时，已停止，未重开")
            with self.lock:
                generation=self.generation
            foreground=(desktop.gui.GetForegroundWindow()==self.game.hwnd and not desktop.gui.IsIconic(self.game.hwnd))
            if foreground and not watch.busy(self.conflict) and ctx._cover() is None:
                if stable is None or stable[0]!=generation:
                    stable=(generation,now)
                elif now-stable[1]>=STABLE:
                    # 确认是唯一的原进程、原客户区，同一时刻没有新失焦才清除标记。
                    if desktop.locate()!=self.game or desktop.input_mismatch(self.game):
                        raise RuntimeError("恢复时游戏窗口或权限变化，已停止")
                    ctx.check(False)
                    if (desktop.gui.GetForegroundWindow()!=self.game.hwnd or desktop.gui.IsIconic(self.game.hwnd)
                            or watch.busy(self.conflict) or ctx._cover() is not None):
                        stable=None
                        continue
                    # 与看护撤销时按相同顺序加锁。清除两处等待标记后仍须由看护复核身份和前台。
                    with watch.focus_lock,self.lock:
                        if self.generation!=generation or not ctx.focus_pending.is_set():
                            stable=None
                            continue
                        self.pending.clear()
                        ctx.focus_pending.clear()
                    try:
                        watch.acquire()
                    except desktop.FocusChange:
                        # 核实时又被切走，不重新计算等待时限或主动申请次数。
                        stable=None
                        allowed=False
                        continue
                    paused=time.monotonic()-start
                    self.elapsed+=paused
                    ctx.focus_waited+=paused
                    ctx.log(f"原游戏已回到前台，暂停 {paused:.1f} 秒。丢弃旧画面，复核本局进度")
                    return
            else:
                stable=None
                if allowed and not foreground:
                    current=input_stamp()
                    if current is None or current[0]!=initial[0]:
                        # 失焦后用户继续使用其他程序，本次只等主动返回，即使稍后空闲也不切窗。
                        allowed=False
                    elif not watch.busy(self.conflict) and now-start>=IDLE and current[1]>=IDLE and now-self.last_request>=COOLDOWN:
                        allowed=False
                        self.last_request=now
                        self.attempts+=1
                        ctx.check(False)
                        if desktop.gui.GetForegroundWindow()!=self.game.hwnd:
                            ctx.log("未发现新的键鼠操作，尝试将原游戏带回前台一次")
                            ctx.request_focus()
            # 与前台的等待粒度一致。监视线程仍在锁存 F9，不用一段长休眠阻塞停止。
            ctx.stop.wait(.02)
