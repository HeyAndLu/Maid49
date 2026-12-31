"""红藤普通牌桌和选角大厅的失焦处理。保留同一局内存状态，所有输入仍由 desktop.Controller 核验。"""
from contextlib import closing, contextmanager, nullcontext
import ctypes as ct
import threading
import time

from modules.control import desktop
from modules.management.resources import energy_clock
from modules.recovery import incidents
from modules.vine import reading


# 这组值只用于失焦，不增加正常出牌的等待。单次最多两分钟，整局累计三分钟，
# 避免来回切换无限续时。恢复后至少稳定 350 毫秒，避免将 Alt+Tab 过渡帧当成牌桌。
MAX_GAP=120.
TOTAL_WAIT=180.
STABLE=.35
# 前台申请统一由 desktop 控制器节流。手动切回只使用本次本人点击，不共享自动许可。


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
        self.conflict=None
        self.elapsed=0.
        self.lock=threading.Lock()

    def signal(self,code=None):
        """首次中断立即计时，冲突标记不用于重放按键或切换桌面。"""
        with self.lock:
            if not self.pending.is_set():
                self.since=time.monotonic()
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
        # 失焦时分身的远程画面仍受保护。只有普通红藤已松键、无领取和提交时才提供本人手动切回。
        desk=desktop.session_guard.desk
        offer=(desk is not None and ctx.task_id=="vine" and self._can_switch(ctx,watch))
        with (desk.focus_button() if offer else nullcontext()) as pressed:
            self._wait_original(ctx,watch,pressed)

    def _can_switch(self,ctx,watch):
        """根据本局控制器 ctx 和输入看护 watch 判断能否响应本人点击。不能借此恢复队列或重做已发动作。"""
        return (ctx.game==self.game and vars(ctx).get("vine_focus") is self and self.pending.is_set()
                and ctx.focus_pending.is_set() and not watch.armed.is_set() and not watch.held.active
                and watch.release_error is None and not ctx._committing and not ctx.claim_attempted
                and vars(ctx).get("_payment") is None and not vars(ctx).get("_monthly"))

    def _wait_original(self,ctx,watch,pressed):
        """按原倒计时等待 ctx 绑定的游戏和 watch 都恢复。pressed 仅供分身读取一次手动请求，本机为空。"""
        start=self.since
        deadline=reading.deadline(ctx,min(start+MAX_GAP,start+TOTAL_WAIT-self.elapsed))
        stable=None
        allowed=self.request and ctx.auto_focus
        # 入口可能已发过切回申请，避免刚开始等待就将同一次启动重复计数。
        if allowed and vars(ctx).get("vine_lobby_focus") is not self:
            ctx.begin_focus_recovery()
        # 启动和角色导航还没有牌桌。玩家看到的提示区分当前步骤，避免误以为已经开过一局。
        lobby=vars(ctx).get("vine_lobby_focus") is self
        place="当前入口" if lobby else "牌桌"
        if allowed:
            ctx.log(f"红藤已松键，正在切回原游戏。返回后复核{place}，F9 可停止")
        elif pressed is not None:
            ctx.log(f"红藤已暂停输入，可点分身工具栏「切回游戏」。返回后重新核实{place}，F9 可停止")
        else:
            ctx.log(f"红藤失焦，已暂停输入。切回原游戏后自动核实{place}，F9 随时停止")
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
            # 前台句柄相同时也可能被普通小窗盖住。只在等待恢复时核对覆盖范围。
            clear=foreground and ctx._focus_cover() is None
            # 每次手动点击最多激活一次原游戏。
            # 不借一次手动请求开启自动重试。切窗后从头累计稳定帧，输入权仍须由 watch.acquire 重新取得。
            if pressed is not None and pressed():
                allowed=False
                if not clear and self._can_switch(ctx,watch) and not watch.busy(self.conflict):
                    ctx.check(False)
                    ctx.request_focus(manual=True)
                    stable=None
                    continue
            if clear and not watch.busy(self.conflict):
                if stable is None or stable[0]!=generation:
                    stable=(generation,now)
                elif now-stable[1]>=STABLE:
                    # 确认是唯一的原进程、原客户区，同一时刻没有新失焦才清除标记。
                    if desktop.locate()!=self.game or desktop.input_mismatch(self.game):
                        raise RuntimeError("恢复时游戏窗口或权限变化，已停止")
                    ctx.check(False)
                    if (desktop.gui.GetForegroundWindow()!=self.game.hwnd or desktop.gui.IsIconic(self.game.hwnd)
                            or watch.busy(self.conflict) or ctx._focus_cover() is not None):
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
                    next_read="重新核对入口" if lobby else "复核本局进度"
                    ctx.log(f"原游戏已回到前台，暂停 {paused:.1f} 秒。丢弃旧画面，{next_read}")
                    return
            else:
                stable=None
                if (allowed and not clear and ctx._focus_due() and self._can_switch(ctx,watch)
                        and not watch.busy(self.conflict)):
                    ctx.request_focus()
            ctx.stop.wait(.02)


def _owner_on_table(ctx):
    """只在本局原地核号，禁止借归焦处理月卡、返回主菜单或改用前次账号。"""
    if vars(ctx).get("_opening_menu") or vars(ctx).get("_monthly"):
        raise RuntimeError("当前仍在菜单或月卡交接，未恢复牌局")
    prior=ctx.auto_monthly
    ctx.auto_monthly=False
    try:
        session=vars(ctx).get("energy_session")
        if session is not None:
            return session.verify_account(ctx)
        with closing(energy_clock.Book(profile=energy_clock.mode(ctx.preferences))) as book:
            return energy_clock.identify(ctx,book,warmup=True)
    finally:
        ctx.auto_monthly=prior


def _ordinary(ctx):
    state=vars(ctx)
    return (ctx.task_id=="vine" and state.get("vine_focus_requested") is True
            and not ctx.paid and not ctx.claim_attempted and not ctx.stop.is_set()
            and not ctx._committing and not state.get("_sent") and not state.get("_menu_denied")
            and not state.get("_reconnecting") and not getattr(state.get("run_record"),"pending",None)
            and not (ctx.ledger and ctx.ledger.pending())
            and all(state.get(key) is None for key in ("_payment","_monthly","cost_token","_reward_quote",
                                                        "_lesson","_return_intent")))


def bind_table(ctx):
    """普通牌桌沿用本次选择。显式接手没有菜单交接时，先建立本局自己的原号依据。"""
    if not _ordinary(ctx):
        return None
    gate=ReturnToTable(ctx.game,vars(ctx).get("vine_auto_focus") is True)
    owner=vars(ctx).get("_menu_owner") or getattr(vars(ctx).get("vine_book"),"owner",None)
    if not owner:
        owner=_owner_on_table(ctx)
    if not owner:
        incidents.signal(ctx,"uid_blank")
        ctx.log("本局未能核实切回所需的原号，失焦时保留现场")
        return None
    if (vars(ctx).get("cycle_owner") not in (None,owner) or ctx.game is not gate.game
            or ctx.focus_pending.is_set()):
        raise RuntimeError("牌桌与原号或窗口不一致，未启用切回")
    gate.owner=owner
    gate.session=vars(ctx).get("energy_session")
    gate.book=vars(ctx).get("vine_book")
    gate.run=ctx.run_record
    return gate


def resume_table(ctx,gate):
    """实失焦只恢复原窗输入看护。重读同号后仍须由调用方核对局面和全部在途动作。"""
    if (gate is None or not _ordinary(ctx) or gate is not vars(ctx).get("vine_focus")
            or ctx.phase not in ("vine_hand","vine_submit","vine_shop","vine_score","vine_restore")
            or gate.run is not ctx.run_record or gate.session is not vars(ctx).get("energy_session")
            or gate.book is not vars(ctx).get("vine_book") or not gate.owner):
        raise RuntimeError("当前没有普通牌桌的切回权限，已停止")
    sent=ctx.delivered
    gate.resume(ctx)
    ctx._frame=ctx._click_observation=None
    epoch=ctx.focus_epoch
    current=_owner_on_table(ctx)
    ctx.check()
    if (current!=gate.owner or ctx.delivered!=sent or ctx.game is not gate.game
            or ctx.focus_epoch!=epoch or ctx.focus_pending.is_set() or not _ordinary(ctx)
            or any(owner not in (None,current) for owner in (vars(ctx).get("_menu_owner"),
                   vars(ctx).get("cycle_owner"),getattr(gate.book,"owner",None),getattr(ctx.ledger,"owner",None)))):
        incidents.signal(ctx,"uid" if current else "uid_blank")
        raise RuntimeError("未确认切回后的原游戏与同一账号，保留本局")
    ctx._frame=ctx._click_observation=None
    ctx.last_frame=0.


@contextmanager
def lobby_window(ctx):
    """只为普通红藤的启动和大厅临时挂接本轮等待器。传入控制器 ctx，返回等待器或空，离开即恢复。"""
    gate=vars(ctx).get("vine_lobby_focus")
    previous=vars(ctx).get("vine_focus")
    # 只有任务入口在校验过玩家选项、教学和行程计划之后才会创建等待器。已有牌桌与收据优先。
    if (gate is None or previous is not None or ctx.task_id!="vine" or ctx.claim_attempted
            or vars(ctx).get("_payment") is not None or vars(ctx).get("_monthly")):
        yield None
        return
    ctx.vine_focus=gate
    try:
        yield gate
    finally:
        ctx.vine_focus=previous


def start_focus(ctx,seconds):
    """普通牌局首次申请前台后调用。传入 ctx 和手动等待秒数 seconds，成功后无返回值。"""
    with lobby_window(ctx) as gate:
        if gate is None:
            return ctx.focus(seconds)
        try:
            # 自动切回首次未成功时沿用空闲、冷却与总次数限制。手动模式初次仍按原提示等候。
            if gate.request and (desktop.gui.GetForegroundWindow()!=ctx.game.hwnd or desktop.gui.IsIconic(ctx.game.hwnd)):
                ctx._watch.pause_focus()
                ctx.check()
            ctx.focus(seconds)
        except desktop.FocusChange:
            # 含刚拿到前台又被切走的情况。恢复函数会重新取得看护，不向其他窗口输入。
            resume_lobby(ctx,gate)


def resume_lobby(ctx,gate):
    """按 ctx 当前绑定恢复 gate 对应的大厅，只返回等待时长供本段扣除。任何已发动作仍须先看结果。"""
    from modules.management.orchestration import feedback
    if gate is None or ctx.claim_attempted or vars(ctx).get("_payment") is not None or vars(ctx).get("_monthly"):
        raise RuntimeError("红藤已有领取或使用记录，未继续导航")
    before=gate.elapsed
    feedback.detail(ctx,"vl_focus")
    gate.resume(ctx)
    return gate.elapsed-before
