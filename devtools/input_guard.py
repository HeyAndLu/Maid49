"""输入任务专用看护。窗口互斥区持有一个实例，不与 GUI、截图或模型线程共用等待循环。"""
import threading
import time

import desktop
import vision
from devtools import input_release,safety,session_guard


# 沿用运行器的 15 毫秒急停周期。锁屏和进程复核各自限频，真正发送前另做同步复查。
POLL=.015
SESSION_PERIOD=.075
VERSION_PERIOD=.45
# 主线程本身也在读时钟，不能用它的成功采样证明热键线程仍响应。超过一秒没有脉冲一律中断。
PULSE_LIMIT=session_guard.MAX_GAP_MS/1000
# 最后一次识别完成至按下给松键进程留 120 毫秒，战斗超时丢掉本次动作。
SEND_LIMIT=.12
# 检查修饰键及左右中键，只读“正按住”位。脚本自己持有的组合键由 Ownership 排除。
MODIFIERS=(0x10,0x11,0x12,0x5b,0x5c,1,2,4)


class Watch:
    """使用专用线程和只松键的子进程处理停止、短按 F9、焦点、锁屏、休眠与异常退出。"""

    def __init__(self,ctx):
        """ctx 提供停止事件和当前范围。初始化不读取桌面，start 才启动看护。"""
        self.ctx=ctx
        self.stop=ctx.stop
        self.done=threading.Event()
        self.ready=threading.Event()
        self.armed=threading.Event()
        self.clock=session_guard.Clock()
        self.samples=threading.Lock()
        # 任务线程与窗口通知会同时看到切窗。只串行修改失焦状态，松键和等候不占此锁。
        self.focus_lock=threading.Lock()
        self.thread=None
        self.relay=None
        self.held=None
        self.seal=None
        self.closed=False
        # 停机原因和清理证据互相独立。保留首个未获确认的异常，不能让稍后一次成功覆盖它。
        self.release_error=None
        self.session_at=0.
        self.check_at=0.
        self.target=None
        self.proof=None
        self.confirmed=None
        self.pulse=None

    def attach(self,ctx):
        """绑定同一任务的游戏本体。交接前不允许任何遗留持键，也不向启动器发放输入许可。"""
        if self.closed or self.stop is not ctx.stop or self.held is not None and self.held.active:
            raise RuntimeError("不允许交接运行中的输入")
        if type(ctx.game) is not desktop.Game:
            self.fail("build_changed")
        ctx.preferences.require(ctx.paid)
        self.armed.clear()
        self.ctx=ctx
        self.seal=None
        self.target=None
        self.proof=self.confirmed=None
        try:
            if desktop.input_mismatch(ctx.game):
                self.fail("permission")
            self.seal=safety.Seal(ctx.game,ctx.preferences)
        except desktop.Stopped:
            raise
        except Exception as exc:
            # 开启小工具时同一扇游戏窗口可能正在拖动。此时尚未取得输入权，位置稳定后再从头验客户端。
            if (vars(ctx).get("story_wait") is True and desktop.gui.IsWindow(ctx.game.hwnd)
                    and (desktop.gui.IsIconic(ctx.game.hwnd) or self.loading_shift() is not None)):
                raise desktop.FocusChange() from exc
            self.fail("build_changed",exc)
        ctx._watch=self

    def start(self):
        """启动看护并等待热键与应急进程就绪。任一准备步骤失败时没有按下权限。"""
        if self.thread is not None or self.closed or self.stop.is_set():
            self.fail("watchdog")
        self.thread=threading.Thread(target=self._run,name="输入看护",daemon=True)
        self.thread.start()
        if not self.ready.wait(3.) or self.stop.is_set() or not self.thread.is_alive():
            self.fail("watchdog")
        try:
            self.relay=input_release.Relay()
            self.held=input_release.Ownership(self.relay,self.before_down,self._release_failed,send=input_release.emit)
        except input_release.RelayCloseError as exc:
            # 握手失败后即使尚未取得子进程对象，也要保留其清理未成功的证据。
            self._release_failed(exc)
            self.fail("release",exc)
        except Exception as exc:
            self.fail("release",exc)
        self.verify(foreground=False)

    def acquire(self):
        """只在目标已实际位于前台时开始监听切窗。中途丢失焦点后作废旧帧。"""
        self.verify(foreground=False)
        self.armed.set()
        self.verify()

    def pause_focus(self):
        """只暂停原窗口的输入，立即松开脚本按键。全局急停、窗口身份和收据均保持有效。"""
        ctx=self.ctx
        with self.focus_lock:
            if self.stop.is_set() or ctx.focus_pending.is_set():
                return
            self.armed.clear()
            ctx.focus_epoch+=1
            self.confirmed=self.proof=None
            self.target=None
            # 所有失焦来源共用一次撤销，避免窗口通知和主动采样分别触发两套切回逻辑。
            gate=vars(ctx).get("vine_focus")
            if gate is not None and not ctx.claim_attempted:
                gate.signal()
            ctx.focus_pending.set()
        self._release()

    def changed(self,hwnd):
        """保留短暂的焦点变化。无持键的已消失窗口交由执行器报告退出，其他失焦均放弃旧帧。"""
        ctx=self.ctx
        if self.stop.is_set() or ctx.game is None or hwnd==ctx.game.hwnd:
            return
        if not self.armed.is_set():
            # 暂停时仍接收系统前台通知以打断牌桌稳定计时。不能重新授权输入或重置等待预算。
            gate=vars(ctx).get("vine_focus")
            if gate is not None and ctx.focus_pending.is_set():
                gate.changed()
            return
        if self.can_resume() and desktop.gui.IsWindow(ctx.game.hwnd):
            # 牌局另有识别购买、出牌回执的循环，先释放按键再由它重新读取，避免直接重放。
            self.pause_focus()
            return
        ctx.last_frame=0.
        self.proof=self.confirmed=None
        self.target=None
        if self.held is not None and self.held.active:
            self.abort("focus_lost")
            return
        if not desktop.gui.IsWindow(ctx.game.hwnd):
            self.armed.clear()
            return
        if desktop.note_focus_loss(ctx):
            # 仅本人明确选择的非消费牌局可暂停，需手动切回并重新核实，绝不主动抢回窗口。
            self.armed.clear()

    def _sample(self,now,*,explicit=False):
        """同步采样两种时钟，避免并行读数倒序。显式输入前总是重新核实当前输入桌面。"""
        if not session_guard.launcher_alive():
            return "entry_lost"
        with self.samples:
            reason=self.clock.feed(*session_guard.counters())
        if reason:
            return reason
        if explicit or now>=self.session_at:
            if not session_guard.unlocked():
                return "locked"
            self.session_at=now+SESSION_PERIOD
        if self.relay is not None and not self.relay.alive():
            return "release"
        return None

    def _run(self):
        """不依赖模型返回即可锁存停机并释放持键。正常结束和注册失败同样回收消息资源。"""
        hot=None
        try:
            hot=session_guard.Hotkey(self.changed,stop=self.stop)
            try:
                hot.open()
            except Exception:
                self.abort("hotkey")
                return
            while not self.done.is_set() and not self.stop.is_set():
                now=time.monotonic()
                if hot.pressed() or desktop.USER.GetAsyncKeyState(desktop.wc.VK_F9)&0x8001:
                    self.abort("f9")
                    break
                reason=self._sample(now)
                if reason:
                    self.abort(reason)
                    break
                if self.armed.is_set():
                    self.changed(desktop.gui.GetForegroundWindow())
                    ctx=self.ctx
                    if self.armed.is_set() and self.seal is not None and now>=self.check_at:
                        self.check_at=now+VERSION_PERIOD
                        try:
                            self.seal.verify(ctx.game)
                        except Exception:
                            # 核查进程文件的间隙发生最小化时，先停止输入，原窗口还原后再核实。
                            if (self.can_resume() and desktop.gui.IsWindow(ctx.game.hwnd)
                                    and (desktop.gui.IsIconic(ctx.game.hwnd) or self.loading_shift() is not None)):
                                self.pause_focus()
                            elif desktop.gui.IsWindow(ctx.game.hwnd) or self.held is not None and self.held.active:
                                self.abort("build_changed")
                                break
                            else:
                                self.armed.clear()
                self.pulse=time.monotonic()
                self.ready.set()
                # 整轮看护或主界面发出停止时，直接唤醒本线程进入 finally 松键。正常收尾最多等一个轮询周期。
                self.stop.wait(POLL)
        except BaseException:
            self.abort("watchdog")
        finally:
            try:
                self._release()
                if hot is not None:
                    hot.close()
            except Exception as exc:
                # 看护线程不会把异常自动转给任务线程，退出前须单独锁存清理失败。
                self._release_failed(exc)
            finally:
                self.ready.set()

    def _release_failed(self,error=None):
        """立即停机。已补救的瞬时故障只锁存停机，仍未确认的错误独立保留至任务收尾。"""
        desktop.latch_stop(self.ctx,"release")
        if error is not None and self.release_error is None:
            self.release_error=error

    def _release(self):
        """对本次已登记的按键做一次尽力释放。失败时通知工作线程并保留应急进程的登记。"""
        if self.held is not None:
            try:
                self.held.release_all()
            except Exception as exc:
                self._release_failed(exc)

    def abort(self,reason):
        """锁存首个停止原因，作废本次画面。先设置停止信号再拿松键锁，防止并发按下。"""
        desktop.latch_stop(self.ctx,reason)
        self.armed.clear()
        self.ctx.last_frame=0.
        self.proof=self.confirmed=None
        self._release()

    def fail(self,reason,exc=None):
        """在发送线程拒绝本次操作并结束整个任务，不让恢复逻辑再点击。"""
        # 悬停和按下之间也可能弹出更新或验证。只传预定义的停止原因，仍执行原有松键和撤权流程。
        if reason=="unknown" and isinstance(exc,vision.ManualNotice):
            reason="manual_check"
        self.abort(reason)
        actual=desktop.stop_event(self.ctx)
        if actual=="unknown":
            # 仅输出静态阶段和原因，不能把异常里的游戏原文、账号或安装路径送给界面。
            from devtools import recovery,screen_guard
            stage=recovery.STAGE_NAMES.get(self.ctx.phase,"当前操作")
            if isinstance(exc,screen_guard.FrameUnclear):
                detail="目标或关键凭据未确认，未发出本次输入"
            elif isinstance(exc,vision.ResourcePrompt):
                detail="出现其他确认或资源提示，未继续输入"
            else:
                detail=desktop.STOP_MESSAGES[actual]
            self.ctx.log(f"{stage} · {detail}")
        raise desktop.Stopped(desktop.STOP_MESSAGES[actual]) from exc

    def verify(self,*,foreground=True,identity=True):
        """仅预判时跳过客户端文件复查，实际输入前及独立看护仍查身份。窗口、急停和会话始终生效。"""
        if (self.closed or self.stop.is_set() or self.thread is None or not self.thread.is_alive()
                or self.relay is None or self.held is None or self.pulse is None
                or time.monotonic()-self.pulse>PULSE_LIMIT):
            self.fail("watchdog")
        try:
            reason=self._sample(time.monotonic(),explicit=True)
        except Exception as exc:
            self.fail("locked",exc)
        if reason:
            self.fail(reason)
        if not foreground:
            return
        ctx=self.ctx
        # 窗口通知可能比前台轮询早一帧。由同一路径处理尚未武装、最小化和刚切走，避免第二次切换被误停。
        while (not self.armed.is_set() or ctx.game is None or desktop.gui.GetForegroundWindow()!=ctx.game.hwnd
               or self.can_resume() and (ctx.focus_pending.is_set() or desktop.gui.IsIconic(ctx.game.hwnd))):
            if not self.can_resume():
                self.fail("focus_lost")
            self.pause_focus()
            ctx.check()
        try:
            if self.seal is None or type(ctx.game) is not desktop.Game:
                self.fail("build_changed")
            if identity:
                self.seal.verify(ctx.game)
            ctx.check()
            if ctx._cover() is not None:
                if self.can_resume():
                    self.pause_focus()
                    ctx.check()
                else:
                    self.fail("occluded")
        except (desktop.Stopped,desktop.FocusChange,desktop.InputPending):
            raise
        except Exception as exc:
            if (self.can_resume() and desktop.gui.IsWindow(ctx.game.hwnd)
                    and (desktop.gui.IsIconic(ctx.game.hwnd) or self.loading_shift() is not None)):
                self.pause_focus()
                ctx.check()
                return
            self.fail("build_changed",exc)

    def _decline_frame(self,ctx,exc):
        """区分可撤回的读图失败与真实保护。调用时尚未发出动作，补图由锁外原动作负责。"""
        from devtools import screen_guard
        self.check_epoch()
        if isinstance(exc,(screen_guard.FrameUnclear,vision.TimedOverlay)) or vision.dark_frame(exc):
            from devtools import menu_recovery
            # 仅退回原场景中明确尚未发送的这一步。按钮消失时不锁存通用停止，也不把旧坐标交给自动补按。
            if (self.held is not None and not self.held.active and not ctx._committing
                    and not ctx.focus_pending.is_set() and ctx.focus_epoch==ctx.frame_epoch
                    and (menu_recovery.returning(ctx)
                         or ctx.phase=="coffee_select" and vars(ctx).get("_coffee_row") is not None
                         or ctx.phase=="coffee_recover" and vars(ctx).get("_coffee_recovery")
                         or ctx.phase=="coffee_end" and vars(ctx).get("_coffee_ending")
                         or ctx.phase in ("pause_resume","pause_return") and vars(ctx).get("_pause_read")
                         or ctx.phase=="menu_return" and vars(ctx).get("_menu_escape"))):
                self.proof=self.confirmed=self.target=None
                raise screen_guard.NavChanged("返回或选关的临按画面变化，未发出操作") from exc
            claim=vars(ctx).get("_pass_claim")
            if (claim and ctx.phase==claim[1] and ctx.delivered==claim[3] and ctx.focus_epoch==claim[5]
                    and not self.held.active and not ctx._committing and claim[4] in ctx.ledger.pending()):
                self.proof=self.confirmed=self.target=None
                raise desktop.RefreshInput("本次行令一键收取尚未按下") from exc
            row=vars(ctx).get("_daily_row")
            if (ctx.phase=="daily_claim" and row and ctx.delivered==row[3] and not self.held.active
                    and not ctx._committing and row[4] in ctx.ledger.pending()):
                self.proof=self.confirmed=self.target=None
                raise desktop.RefreshInput("本次漫游目标不清，未按下") from exc
            # 只有原战后阶段、未交互且没有费用时，短暂轮廓才能撤回当前步。不会重试任何确认弹窗。
            if ((isinstance(exc,vision.TimedOverlay) or vision.dark_frame(exc))
                    and ctx.phase in ("seek","case_seek","case_open")
                    and not vars(ctx).get("_reward_opened") and not vars(ctx).get("_payment")
                    and not vars(ctx).get("cost_token")):
                self.proof=self.confirmed=self.target=None
                raise screen_guard.SeekChanged("寻奖画面变化，重新观察原目标") from exc
            if screen_guard.entering(ctx):
                self.proof=self.confirmed=self.target=None
                raise screen_guard.TitleChanged("标题证明不完整，未按下",button="_title_wake" not in vars(ctx)) from exc
            if screen_guard.account_move(ctx):
                self.proof=self.confirmed=self.target=None
                raise screen_guard.NavChanged("核号入口未对齐，尚未按下") from exc
            if vars(ctx).get("_selection_preview") and ctx.phase in ("vine_select","coffee_select"):
                self.proof=self.confirmed=self.target=None
                raise screen_guard.NavChanged("预览行变化，重读当前选中项") from exc
            if screen_guard.renewable(ctx):
                self.proof=self.confirmed=self.target=None
                raise desktop.RefreshInput("静态导航需要新画面") from exc
        self.fail("unknown",exc)

    def validate_frame(self,ctx):
        """在鼠标移动、按键及视角操作前检查可识别的前台内容，相同帧内只识别一次。"""
        from devtools import screen_guard
        try:
            self.check_epoch()
            self.confirmed=None
            if not self.proof or self.proof.frame is not ctx._frame or self.proof.phase!=ctx.phase:
                self.proof=screen_guard.prove(ctx)
            else:
                screen_guard._fresh(ctx,self.proof.kind)
        except (screen_guard.CombatChanged,screen_guard.SeekChanged,screen_guard.OrderChanged):
            self.discard()
            raise
        except (desktop.Stopped,desktop.FocusChange,desktop.InputPending):
            raise
        except Exception as exc:
            self._decline_frame(ctx,exc)

    def confirm_frame(self,ctx,point,*,moving=False):
        """仅在同一次聚焦期间签发按下许可。切窗撤销本帧，回到托管锁外重新读图。"""
        from devtools import screen_guard
        try:
            self.confirmed=None
            ctx.check()
            self.check_epoch()
            proof=self.proof
            screen_guard.confirm(ctx,proof,point,moving=moving)
        except (screen_guard.CombatChanged,screen_guard.SeekChanged,screen_guard.OrderChanged):
            # 没有发出按键，没有可重用的许可。战斗或寻路必须重取新帧，不重放旧指令。
            self.discard()
            raise
        except (desktop.Stopped,desktop.FocusChange,desktop.InputPending):
            raise
        except Exception as exc:
            self._decline_frame(ctx,exc)
        self.verify(identity=False)
        self.check_epoch()
        # 移动指针不会发放按下许可。落点复核成功后仍需在真正发送前重新检查。
        if not moving:
            self.confirmed=(proof,time.monotonic())

    def discard(self):
        """撤销尚未按下的动作，丢弃落点。停机、失焦、锁屏等仍由原看护优先处理。"""
        self.proof=self.confirmed=self.target=None
        self.verify()

    def pointer_away(self):
        """指针在窗口外时禁止发送。已核实的战斗和转镜头可重读，菜单及费用点击不能沿用落点。"""
        from devtools import screen_guard
        self.check_epoch()
        proof=self.proof
        if self.ctx.phase=="story_skip":
            self.interrupted()
        if (proof and proof.frame is self.ctx._frame and proof.phase==self.ctx.phase
                and proof.target is None and proof.control is None):
            self.discard()
            if proof.kind=="实战" and proof.phase in screen_guard.COMBAT:
                raise screen_guard.CombatChanged("鼠标在游戏外，略过当前鼠标动作")
            if proof.kind=="奖励标记" and proof.phase=="seek":
                raise screen_guard.SeekChanged("鼠标在游戏外，取消剩余转向")
        self.interrupted()

    def can_resume(self):
        """返回能否等原窗口及按键恢复。已接入的分身允许直接操作，等待资格不等于获准切窗。"""
        ctx=self.ctx
        table=vars(ctx).get("vine_focus") is not None and not ctx.claim_attempted
        # 独立剧情工具只允许等候原窗，不能主动切回。它在工作线程重建空手上下文。
        return type(ctx.game) is desktop.Game and (table or bool(vars(ctx).get("auto_focus"))
                                                  or vars(ctx).get("story_wait") is True
                                                  or session_guard.desk is not None and ctx.writable)

    def loading_shift(self):
        """原窗口平移后仅在空手时允许重读。真正换绑前仍核对进程、尺寸与客户端摘要。"""
        ctx=self.ctx
        standalone=vars(ctx).get("story_wait") is True and vars(ctx).get("task_id")=="story_skip"
        loading=(vars(ctx).get("task_id")=="preflight" and vars(ctx).get("_loading")
                 and ctx.phase in ("foreground","verify_assets","start_wait","enter","enter_wait") and self.seal is not None)
        # 普通导航也允许同一窗口纯平移。没有提交、未持键、无计时或消费时，作废旧坐标后再定位。
        from devtools import screen_guard
        navigation=self.seal is not None and screen_guard.renewable(ctx)
        if (not self.can_resume() or not (standalone or loading or navigation)
                or ctx._committing or (self.target is not None and not navigation) or self.held is None or self.held.active
                or ctx.claim_attempted and not navigation or vars(ctx).get("_payment") or vars(ctx).get("_monthly")
                or self.stop.is_set() or ctx.game.size!=desktop.SIZE):
            return None
        old=ctx.game
        try:
            if desktop.gui.IsIconic(old.hwnd) or not desktop.gui.IsWindowVisible(old.hwnd):
                return None
            current=desktop.Game.inspect(old.hwnd)
        except desktop.pywintypes.error:
            return None
        if current.pid==old.pid and current.size==old.size and current.origin!=old.origin:
            return current
        return None

    def busy(self,code=None):
        """只看冲突键当前是否按住。排除本任务持有的按键，绝不主动松开用户的键。"""
        keys=MODIFIERS if code is None or code in MODIFIERS else (*MODIFIERS,code)
        return any(k not in self.held.keys and desktop.USER.GetAsyncKeyState(k)&0x8000 for k in keys)

    def same_foreground(self):
        """未开启自动聚焦时，只允许原游戏仍在前台且窗口身份已锁定的按键冲突等待，不主动切窗。"""
        ctx=self.ctx
        return (ctx.writable and type(ctx.game) is desktop.Game and self.armed.is_set() and self.seal is not None
                and not ctx.focus_pending.is_set() and ctx.frame_epoch==ctx.focus_epoch
                and desktop.gui.GetForegroundWindow()==ctx.game.hwnd and not desktop.gui.IsIconic(ctx.game.hwnd))

    def interrupted(self):
        """只取消尚未发送的动作。等待发生在 Ownership 解锁之后，避免看护线程等不到松键。"""
        if self.ctx.phase=="combat_tool":
            from devtools import screen_guard
            self.discard()
            raise screen_guard.CombatChanged("战斗按键冲突，等新帧")
        if self.ctx.phase=="story_skip":
            # 用户正在挪动鼠标，只撤销尚未送出的指令，交还局部识别；不能误点移动后的别处。
            from devtools import screen_guard
            self.discard()
            raise screen_guard.NavChanged("跳过按钮重新定位")
        if self.can_resume() or self.same_foreground():
            self.confirmed=self.proof=self.target=None
            raise desktop.InputPending()
        self.fail("interference")

    def check_epoch(self):
        """识别、移动或托管握手中失焦，即使前台已回来也不能发送旧画面产生的指令。"""
        ctx=self.ctx
        if self.can_resume() and (ctx.focus_pending.is_set() or ctx.frame_epoch!=ctx.focus_epoch
                or desktop.gui.GetForegroundWindow()!=ctx.game.hwnd or desktop.gui.IsIconic(ctx.game.hwnd)):
            self.interrupted()

    def before_move(self,point,*,stationary=False):
        """检查指针落点归属、人工组合键和滚轮期间的手动移动，避免影响其他应用。"""
        self.verify()
        self.check_epoch()
        if self.busy():
            self.interrupted()
        if desktop.gui.WindowFromPoint(point)!=self.ctx.game.hwnd:
            self.pointer_away()
        if stationary and max(abs(a-b) for a,b in zip(point,desktop.win32api.GetCursorPos()))>4:
            self.interrupted()

    def before_down(self,code):
        """托管锁内只做同步核对。焦点有变，先撤销尚未按下的登记，不能占锁等窗口。"""
        self.ctx._committing=True
        try:
            self._authorize(code)
        finally:
            self.ctx._committing=False

    def _authorize(self,code):
        """依据本帧凭据核对允许的按键、落点与费用，成功只可用于随后的单次按下。"""
        self.verify()
        self.check_epoch()
        if self.busy(code):
            self.interrupted()
        if code in input_release.MOUSE:
            cursor=desktop.win32api.GetCursorPos()
            if desktop.gui.WindowFromPoint(cursor)!=self.ctx.game.hwnd:
                self.pointer_away()
            if self.target is not None and max(abs(a-b) for a,b in zip(self.target,cursor))>4:
                self.interrupted()
        # 在松键进程已应答、目标仍在前台之后消耗一次凭据。重复提交和握手期间换帧都立即锁停。
        submitted=self.confirmed
        self.confirmed=None
        proof=self.proof
        if (not submitted or proof is None or submitted[0] is not proof or proof.frame is not self.ctx._frame
                or proof.phase!=self.ctx.phase):
            self.check_epoch()
            self.fail("unknown")
        from devtools import screen_guard
        try:
            # 释放进程握手慢时，战斗或寻路只丢弃过时决定。跨帧冒用、未知动作始终拒绝。
            if not 0<=time.monotonic()-submitted[1]<=SEND_LIMIT:
                screen_guard.expired(proof.kind,ctx=self.ctx)
            screen_guard._fresh(self.ctx,proof.kind)
        except (screen_guard.CombatChanged,screen_guard.SeekChanged,screen_guard.OrderChanged):
            self.discard()
            raise
        except RuntimeError as exc:
            self._decline_frame(self.ctx,exc)
        # 城市动态画面只允许原定菜单键，已登录入口仅允许左键。其他键不能借用这些场景的凭据。
        if proof.phase=="combat_tool":
            # 松键托管握手后，再核对最后一刻的独立开关和本次动作对应的唯一按键。
            from devtools import combat_tool
            combat_tool.verify(self.ctx,proof.frame,code)
        if proof.phase=="story_skip":
            # 最后一次在松键托管应答后检查开关，关闭后不能发出排队的点击。
            from devtools import story_skip
            if (code!=desktop.wc.VK_LBUTTON or proof.target not in (story_skip.CENTER,story_skip.SKIP)
                    or self.target!=self.ctx.game.point(*proof.target) or not story_skip.clickable()
                    or not story_skip.enabled(self.ctx)):
                self.discard()
                raise screen_guard.NavChanged("剧情跳过已撤销")
        only={"menu":desktop.KEYS["esc"],"menu_return":desktop.KEYS["esc"],
              "coffee_recover":desktop.KEYS["esc"] if proof.kind=="营业暂歇" else desktop.wc.VK_LBUTTON,
              "coffee_end":desktop.KEYS["esc"] if proof.kind=="咖啡暂停" else desktop.wc.VK_LBUTTON,
              "coffee_report":desktop.wc.VK_LBUTTON,"coffee_failure":desktop.wc.VK_LBUTTON,
              "coffee_shop_exit":desktop.wc.VK_LBUTTON,"pause_return":desktop.wc.VK_LBUTTON,
              "pause_resume":desktop.wc.VK_LBUTTON,
              "pass_chronicle":desktop.wc.VK_LBUTTON,"pass_book":desktop.wc.VK_LBUTTON,
              "pass_experience":desktop.wc.VK_LBUTTON,"pass_items":desktop.wc.VK_LBUTTON,
              "pass_back":desktop.KEYS["esc"],"pass_notice_close":desktop.wc.VK_LBUTTON,
              "todo":desktop.KEYS["f2"],"enter":desktop.wc.VK_LBUTTON,
              "case_party":desktop.wc.VK_LBUTTON,"case_party_back":desktop.KEYS["esc"],
              # 水平转镜不发按键。只有单独证明的近景后退能按 S，光环前进仍然只允许 W。
              "case_seek":desktop.KEYS["backward"] if proof.kind=="周本退步" else desktop.KEYS["forward"],
              "case_open":desktop.KEYS["interact"],"case_exit":desktop.wc.VK_LBUTTON,
              "reward_select":desktop.wc.VK_LBUTTON,"book_again":desktop.wc.VK_LBUTTON,
              "monthly_claim":desktop.wc.VK_LBUTTON,"monthly_close":desktop.wc.VK_LBUTTON,
              # 沙漏落点和开启提示使用不同的动作凭据，不允许借前进许可发出交互或鼠标点击。
              "hero_walk":desktop.KEYS["forward"],"hero_open":desktop.KEYS["interact"],
              # 柜台和牌桌的落点仅允许短按前进，交互栏仅允许 F，不能互换或改用鼠标。
              "coffee_walk":desktop.KEYS["forward"],"coffee_open":desktop.KEYS["interact"],
              "vine_walk":desktop.KEYS["forward"],"vine_open":desktop.KEYS["interact"],
              "gate_key":desktop.KEYS["interact"],"gear_back":desktop.KEYS["esc"],"material_back":desktop.KEYS["esc"],
              "pause_practice":desktop.KEYS["esc"],"case_practice_leave":desktop.KEYS["esc"],
              # 键鼠列表的滚轮走单独的受限路径，禁止借用它按下任意鼠标键或键盘键。
              "bindings":desktop.wc.VK_LBUTTON,"bindings_back":desktop.KEYS["esc"],"bindings_scroll":-1,
              "training":desktop.wc.VK_LBUTTON,"agenda":desktop.wc.VK_LBUTTON,
              "travel_info":desktop.wc.VK_LBUTTON,"travel_cancel":desktop.wc.VK_LBUTTON,
              "agenda_back":desktop.KEYS["esc"]}.get(proof.phase)
        if proof.phase=="vine_chapter" or proof.kind=="红藤大厅挑战":
            # 托管左键之前，再把实际落点与本次角色命令绑定，不能拿导航凭据点其他按钮。
            order=vars(self.ctx).get("vine_lobby_order")
            if (not order or code!=desktop.wc.VK_LBUTTON
                    or self.target!=self.ctx.game.point(order[2].x,order[2].y)):
                self.fail("unknown")
        if proof.kind=="红藤回合导航":
            # 只允许同一帧证明的左键点击，不能借“下一回合”去点旁边的商品或调用键盘操作。
            if (code!=desktop.wc.VK_LBUTTON or proof.control is None
                    or self.target!=self.ctx.game.point(proof.control.x,proof.control.y)):
                self.fail("unknown")
        if proof.kind in ("咖啡选料","五杯后退出","每日营业确认","确认本手","核实原店") and code!=desktop.wc.VK_LBUTTON:
            self.fail("unknown")
        if proof.kind=="咖啡下一步" and code!=desktop.wc.VK_LBUTTON:
            self.fail("unknown")
        if proof.kind=="咖啡暂停" and code!=desktop.KEYS["esc"]:
            self.fail("unknown")
        if only is not None and code!=only:
            self.fail("unknown")
        if proof.kind=="进城连点":
            from devtools import recovery
            if (not recovery.entry_active(self.ctx,sending=True) or self.target!=self.ctx.game.point(*recovery.ENTER_POINT)):
                raise screen_guard.TitleChanged("本次进城许可已到期，不再点击")
        if proof.kind=="材料沙漏前进" and code!=desktop.KEYS["forward"]:
            self.fail("unknown")
        if proof.phase=="seek":
            # 白色图标只授权四个方向。领取提示只授权 F，不允许借用当前阶段点击费用按钮。
            from devtools import beacon
            valid=(proof.kind=="奖励标记" and code in {desktop.KEYS[k] for k in beacon.DIRECTIONS}
                   or proof.kind=="奖励交互" and code==desktop.KEYS["interact"])
            if not valid:
                self.fail("unknown")
        # 确认计划只作用于当前国服游戏日。即使战斗跨过四点，实际收费之前仍有最后一道拦截。
        cycle_day=getattr(self.stop,"_maid49_day",None)
        if cycle_day is not None:
            from devtools import energy_clock
            if energy_clock.day(int(time.time()))!=cycle_day:
                self.fail("new_day")
        if proof.phase in ("monthly_claim","monthly_close"):
            # 真正发送前才登记月卡。回执关闭只能使用同一笔待核记录，不具备任何付款权限。
            from devtools import monthly
            if proof.target is None or self.target!=self.ctx.game.point(*proof.target):
                self.fail("unknown")
            monthly.commit(self.ctx,proof.target)
            self.verify()
            self.check_epoch()
            latest=desktop.win32api.GetCursorPos()
            if (self.target is None or desktop.gui.WindowFromPoint(latest)!=self.ctx.game.hwnd
                    or max(abs(a-b) for a,b in zip(self.target,latest))>4):
                self.fail("interference")
            screen_guard._fresh(self.ctx,proof.kind)
        # 目标坐标也用于菜单和教学，只有实际消费阶段才能读写一次性发送标记。
        # 消费必须同时持有识别出的价签目标和实际左键落点，不能用普通导航替代。
        if proof.phase in screen_guard.PAID:
            if (proof.target is None or code!=desktop.wc.VK_LBUTTON or self.target is None
                    or vars(self.ctx).get("_sent")):
                self.fail("unknown")
            if proof.phase=="coffee_claim":
                # 开局已登记待核对收据。结算只消耗该笔的领取机会，不签发新授权。
                from devtools import coffee_targets
                if self.target!=self.ctx.game.point(*proof.target):
                    self.fail("unknown")
                coffee_targets.commit(self.ctx)
                self.verify(identity=False)
                self.check_epoch()
                latest=desktop.win32api.GetCursorPos()
                if desktop.gui.WindowFromPoint(latest)!=self.ctx.game.hwnd or max(abs(a-b) for a,b in zip(self.target,latest))>4:
                    self.fail("interference")
            if proof.phase in ("reward_claim","case_claim","refill_confirm","coffee_start"):
                # 松键托管、落点和费用页都已确认。同步写入发生在发送之前，磁盘错误绝不产生左键。
                from devtools import receipts
                receipts.commit_reward(self.ctx)
                self.verify()
                self.check_epoch()
                latest=desktop.win32api.GetCursorPos()
                if (self.target is None or desktop.gui.WindowFromPoint(latest)!=self.ctx.game.hwnd
                        or max(abs(a-b) for a,b in zip(self.target,latest))>4):
                    self.fail("interference")
                # 送达前已经做过同一价签的局部校验。写盘后不能在松键锁内再截屏、轮询或重建报价。
                # 兼顾原图的有效期与最后确认到发送的间隔，超时保留原收据，绝不重新登记。
                screen_guard._fresh(self.ctx,proof.kind)
            if proof.phase in ("reward_claim","case_claim"):
                # 把成功页的账号复用限定到本次确认的窗口和前台区间。切回时必须重新核对身份。
                self.ctx._reward_delivery=(self.ctx._payment,self.ctx.game,self.ctx.frame_epoch)
            self.ctx._sent=True
        # 通信和文件查询期间也可能出现停机或热键，最后再查一次同步信号。
        self.ctx.check()
        self.check_epoch()
        if self.busy(code):
            self.interrupted()
        # 落盘、读回收据和窗口复核均会耗时。沿用最后一次确认的时钟，不能拿五秒的静态图期限替代。
        if ((proof.phase in screen_guard.PAID or proof.phase in ("monthly_claim","monthly_close"))
                and not 0<=time.monotonic()-submitted[1]<=SEND_LIMIT):
            self.fail("unknown")
        # 写凭据与看护握手也可能跨越凌晨四点。保留已经落盘的待核记录，不再许可这次按下。
        if cycle_day is not None and energy_clock.day(int(time.time()))!=cycle_day:
            self.fail("new_day")

    def close(self):
        """无论任务成功或抛错都收回发送资格，优先松键，再等待看护线程及释放子进程结束。"""
        if self.closed:
            return
        self.closed=True
        self.armed.clear()
        self.done.set()
        # 各项清理互不替代。线程等待即使失败也要关闭托管管道，让子进程接管尚未确认的键。
        errors=[]
        try:
            self._release()
            if self.thread is not None and self.thread.ident is not None:
                # 与心跳上限一致，超过限时便不能再声称看护已退出。
                self.thread.join(PULSE_LIMIT)
                if self.thread.is_alive():
                    raise RuntimeError("输入看护未在时限内退出")
        except Exception as exc:
            errors.append(exc)
        finally:
            if self.relay is not None:
                try:
                    self.relay.close()
                except Exception as exc:
                    errors.append(exc)
        # 两条线程的清理可能同时失败。保留各自异常供调用方串联，不让后一个覆盖前一个。
        if self.release_error is not None:
            errors.insert(0,self.release_error)
        if errors:
            raise ExceptionGroup("未确认看护退出或松键结果",errors)
