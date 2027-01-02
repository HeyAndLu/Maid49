"""主桌面的阿芙。两端共用分身内唯一执行器，主页可提交一次明确选择，也可接回已在执行的任务。"""
from contextlib import contextmanager
from dataclasses import replace
import re
import threading
import time
import tkinter as tk
from tkinter import filedialog,messagebox

from modules.control import desktop
from modules.session.preflight import picture
from modules.background import desk_bus
from modules.session.preflight import desk_game
from modules.background import desk_link as link, desk_order as order
from ui import desk_theme as theme
from modules.background import desk_signout
from modules.management.resources import energy_clock as ec
from modules.control import safety, session_guard


class Host:
    """管理一个查看器、一条本机任务通道和一个待确认请求。未拿到终态时不会自动再发。"""

    def __init__(self,panel):
        """记录本次打开的状态，不从磁盘恢复后台开关、任务授权或故障前的请求。"""
        self.panel=panel
        self.app=panel.app
        self.selected=False
        self.bus=self.command=None
        self.final_activity=None
        self.sent=self.joining=self.veto=self.parked=False
        self.queued=None
        self.write_unknown=False
        # 接单、显示已同步、待同步、关闭主页四种状态独立，任何一个都不能代替实际的执行许可。
        self.accepted=self.synced=self.syncing=self.leaving=False
        self.retry_at=self.retries=self.leave_started=0
        self.retry_target=None
        self._pipe_loss=None
        # 收到停止后只等本次回执。即使又看见已连接的桌面，也不恢复上一次任务。
        self.draining=self.stopped=False
        self.drain_until=0
        self.drain_expired=self.drain_error=False
        # 只保留本次接入的简短停止来源。下一次明确启动时清空，不拿旧回执解释新任务。
        self.stop_source=""
        # 已知的异常收尾不能因查看器进程退出而变成可直接注销。新一轮正常释放后再解锁。
        self.release_unclear=False
        self.release_notified=False
        self.sample_behind=None
        self.park_start=None
        # 只对本次请求的同类显示缺项提示一次，以免重复警告盖住真正的终态。
        self.missing=set()
        self.balance_retry=None
        self.inspected=None
        self.since=0
        self.tools=self.scheduled=False
        self.waiting=""
        self.state=""
        self.detail=""
        self.pending_version=self.approval=None
        self.saved_approval=None  # 只标识本主页已确认保存的单号，重接显示不能生成批准。
        self.last_title=""
        self.controls=None
        self.last_seen=False
        self.window_seen=False  # 按钮只表达已经见到窗口，不作为连续核图或关窗的依据。
        self.note=None
        self.view_turn=0  # 每次查看、置底和主动关窗都会使上一轮未完成的焦点回读过期。
        self.serial=0  # 分身最后一次主动开单的序号，只用于拒绝从旧界面提交的请求。
        self.local_order=False
        self.finishing=False
        self.shortcut=None
        self.logout=desk_signout.SignOut(self)
        self.exit_view=None  # 只有明确退出助手才等待原查看器退出，主页 × 仍只交还显示。
        self.auto_stage=0

    @property
    def running(self):
        """返回正在提交或实际执行的状态。单独打开的空桌面不占用后台任务按钮。"""
        return self.command is not None or self.scheduled

    def mount(self,rail):
        """在所有页面共用的右栏顶部放置模式和游戏入口，窄屏仍能直接看到停止按钮。"""
        group=tk.Frame(rail,bg=theme.PAPER)
        group.pack(fill="x",pady=(0,10))
        row=tk.Frame(group,bg=theme.PAPER)
        row.pack(fill="x")
        # 右栏只留模式、游戏和已有分身。管理入口去同一张设置卡，不复制诊断和退出按钮。
        self.mode_label=tk.Label(row,text="运行模式",bg=theme.PAPER,fg=theme.INK,font=(theme.FONT,-14,"bold"))
        self.settings_button=theme.action(row,"分身设置",lambda:self.app.select_page("background"),style="Plain",pad=(6,5))
        self.mode_label.pack(side="left")
        self.fore=theme.action(row,"前台",lambda:self.choose(False),pad=(13,5))
        self.back=theme.action(row,"后台",lambda:self.choose(True),pad=(13,5))
        self.back.pack(side="right")
        self.fore.pack(side="right",padx=(0,4))
        self.controls=tk.Frame(group,bg=theme.PAPER)
        self.play=theme.action(self.controls,"启动游戏",lambda:self.start("open"),style="Soft",pad=(7,6))
        self.play.pack(side="left",expand=True,fill="x")
        self.view=theme.action(self.controls,"查看分身",self.show_viewer,style="Plain",pad=(6,6))
        self.note=tk.Label(group,bg=theme.QUIET,fg=theme.DIM,justify="left",anchor="w",
                           font=(theme.FONT,-12),padx=7,pady=4,wraplength=215)
        # 控件两边各 7 像素内边距，另为标签边框各留 2 像素。
        self.note.bind("<Configure>",self._fit_note)

    def _fit_note(self,event):
        """按当前右栏的可用宽度折行，窗口切换大小时保留完整的操作与故障提示。"""
        width=max(80,event.width-18)
        if int(self.note.cget("wraplength"))!=width:
            self.note.configure(wraplength=width)

    def paint(self):
        """只在主界面更换呈现状态。正在执行、停止收尾或仍持有工具时不得改投另一个桌面。"""
        if self.controls is None:
            return
        app=self.app
        disabled=bool(app.offline or app.busy or app.closing or app.waiting or app.pending or
                      self.running or self.syncing or self.leaving or self.exiting_view or self.tools or self.waiting or self.veto or self.awaiting_release or self.logout.active or
                      getattr(app,"tools",None) and app.tools.live is not None)
        # 拍摄与任务轮询也会通知状态，只向 Tk 提交有变化的属性。
        def update(widget,**values):
            changed={key:value for key,value in values.items() if str(widget.cget(key))!=value}
            if changed:
                widget.configure(**changed)

        for button,on in ((self.fore,not self.selected),(self.back,self.selected)):
            update(button,style=("Primary" if on else "Plain")+".TButton",
                   state="disabled" if disabled else "normal")
        if not self.selected:
            if self.settings_button.winfo_manager():
                self.settings_button.pack_forget()
            if not self.mode_label.winfo_manager():
                self.mode_label.pack(side="left")
            if self.controls.winfo_manager():
                self.controls.pack_forget()
                self.note.pack_forget()
            return
        if self.mode_label.winfo_manager():
            self.mode_label.pack_forget()
        if not self.settings_button.winfo_manager():
            self.settings_button.pack(side="left")
        if not self.controls.winfo_manager():
            self.controls.pack(fill="x",pady=(7,0))
            self.note.pack(fill="x",pady=(5,0))
        update(self.play,state="disabled" if disabled else "normal")
        # 同一个位置切换打开和查看，不增加一排按钮。已接入时，运行中也可查看原桌面。
        linked=self.panel.viewer is not None
        update(self.view,text="查看分身" if linked else "打开分身",
                            state="disabled" if self.logout.active or (not linked and disabled) else "normal")
        if not self.view.winfo_manager():
            self.view.pack(side="left",padx=(5,0))
        update(self.note,text=self.detail or "运行任务时会自动准备分身和游戏。")

    @contextmanager
    def _displaying(self,field):
        """只隔离已核实数据的界面更新。不能把控件异常当作断线，丢掉同批下一条回执。"""
        try:
            yield
        except Exception as exc:
            if field not in self.missing:
                self.missing.add(field)
                self.panel.channel_error(exc)
        else:
            self.missing.discard(field)

    def can_prompt(self,*,from_view=False):
        """慢查询返回后只允许仍在使用本主页或发起请求的原查看器弹出确认窗。"""
        gui=desktop.gui
        inner=self.app.root.winfo_id()
        frame=gui.GetParent(inner) or inner
        active=gui.GetForegroundWindow()
        if not active or not gui.IsWindowEnabled(active):
            return False
        if active!=frame:
            view=self.panel.viewer
            if (not from_view or view is None or view.process.poll() is not None
                    or desktop.win32process.GetWindowThreadProcessId(active)[1]!=view.process.pid):
                return False
        return gui.GetForegroundWindow()==active

    def brief(self,headline,note="",*,bad=False):
        """同步简短页眉、右栏和分身页。只用固定状态词作标题，运行记录不写进系统标题。"""
        self.state,self.detail=headline,note
        try:
            if self.selected:
                self.app.window.configure(text="●  后台 · "+headline,fg=theme.RED if bad else theme.DIM)
                self.app.root.title(self.last_title+"  ·  后台 · "+headline)
            self.panel._say("分身已连接 · 游戏窗口已核实" if not bad and headline=="游戏已连接" else note or headline,bad)
            if self.note is not None:
                self.note.configure(text=note or headline,fg=theme.RED if bad else theme.DIM)
        except Exception as exc:
            # 已验证的接单、终态与撤销不依赖标题栏。持续显示故障只报首因。
            if "brief" not in self.missing:
                self.missing.add("brief")
                self.panel.channel_error(exc)
        else:
            self.missing.discard("brief")

    def choose(self,background):
        """只切换下一次任务的目标，后台不默认为本人授权开游戏。切回前台必须先安全断开查看器。"""
        app=self.app
        if self.logout.active or self.syncing or self.leaving or self.exiting_view:
            return False
        if self.selected==background:
            return True
        if (self.running or self.tools or self.waiting or self.veto or self.awaiting_release or app.busy or app.pending or
                app.watch or app.waiting or app.closing or app.tools.live is not None):
            app.log("请先停止本轮工作，再切换运行模式。",True)
            return False
        if not background and self.panel.viewer:
            view=self.panel.viewer
            if not messagebox.askokcancel("切回前台","会断开查看器，游戏仍留在分身。要在前台重开游戏，请先正常退出分身里的游戏和托盘启动器。",
                                          parent=app.root,default="cancel"):
                return False
            if view is not self.panel.viewer or view.process.poll() is not None:
                return False
            # JOINING 在许可存活期间也会保持。只有未完成接入或回执不同步时才要等待。
            online=view.state(link.ONLINE)
            if (app.busy or app.pending or app.watch or app.waiting or app.closing or app.tools.live is not None
                    or self.running or self.tools or self.waiting or self.logout.active or self.awaiting_release or self.leaving
                    or self.syncing or self.veto or self.release_unclear or view.state(link.UNSAFE) or view.state(link.REPORT)
                    or view.state(link.BUSY) or online!=view.state(link.JOINING) or online!=(self.bus is not None)
                    or online and (not self.synced or not self.bus.online or not self.bus.salt)):
                app.log("分身有新任务或连接状态变化，已保留原桌面。",True)
                return False
            view.state(link.SWITCH_DENIED)
            if not self.panel.signal(link.SWITCH_FRONT):
                return False
            self.stop_source=""  # 只识别这次切回前台后消费的原回执。
            self.veto=True
            self.brief("正在断开","查看器退出后切回前台，保留子桌面。")
            app.refresh()
            return False
        self.selected=background
        self.stopped=False
        app.privacy.show_level("waiting")
        if background:
            self.brief("待启动","运行任务会自动准备分身和游戏，也可以只启动游戏。")
        else:
            app.root.title(self.last_title)
            app.window.configure(text="正在检测游戏",fg=theme.DIM)
        app.refresh()
        return True

    def ready(self,action):
        """首屏出现后登记同包快捷操作。只有明确的后台入口才会自动启动一次游戏。"""
        self.last_title=self.app.root.title()
        link.shortcuts(bool(action))
        if self.panel.viewer:
            # 重开只读原分身，不执行启动快捷方式附带的动作，也不把它当成重新授权。
            self.selected=True
            self.syncing=any(self.panel.viewer.state(flag) for flag in (link.ONLINE,link.JOINING,link.BUSY))
            self.app.privacy.show_level("waiting")
            self.brief("已找到分身","正在读取原分身进度，不会重复启动。")
            self.app.refresh()
            return
        if action in ("--background","--resume-background","--resume-inspect"):
            # 和其他按钮在同一轮裁决。停止、退出和本人新操作都能撤销尚未执行的入口。
            self.shortcut=action

    @property
    def awaiting_release(self):
        """等候超时后仍未获得释放证明。保持原通道只读，禁止开新单。"""
        return self.draining or self.drain_expired

    def begin_drain(self,*,idle_view=False):
        """同一次撤销共用截止。空闲断开覆盖查看器的 60 秒原回执窗口及最后一次刷新。"""
        if not self.awaiting_release:
            self.draining=True
            self.drain_until=order.desk_lease._ticks()+(61000 if idle_view else 55000)
            self.drain_expired=self.drain_error=False

    def _release_pending(self):
        """订单管道重接期间也可能有独立工具或原排程。仅有未发草稿不代表执行端接过许可。"""
        return bool(self.bus or self.retry_target or self.sent or self.write_unknown or self.scheduled
                    or self.tools or self.waiting or self.awaiting_release)

    def _release_notice(self,*,task=False):
        """同次撤销只提示一次。任务沿用原终态，独立工具和已撤单只显示常驻告警。"""
        if self.release_notified:
            return
        self.release_notified=True
        # 取消早于告警的延迟关窗。本人看到提示后仍可再次关闭主页，不抢焦点。
        self.leaving=False
        if not task:
            with self._displaying("release_banner"):
                self.app._warn_release()

    def check_drain(self):
        """先核短时断管的原始诊断。释放超时仍只允许离开主页，原查看器继续等真实回执。"""
        if self._pipe_loss and order.desk_lease._ticks()>=self._pipe_loss[0]:
            self._finish_pipe_loss()
            if self.draining:
                # 已离线且未及时取得终态，撤单后仍等原来的独立释放回执。
                self.abandon("后台停止，正在等分身确认收尾。")
        if not self.draining or self.drain_expired or order.desk_lease._ticks()<self.drain_until:
            return
        self.draining=False
        self.drain_expired=self.release_unclear=True
        self.panel.stop_retry=None
        self.panel.channel_error(TimeoutError("分身释放回执超时"))
        self._release_notice()
        text="释放未确认。请查看原分身核实按键，或仅关闭主页后重新接回。旧任务不会重发。"
        self.brief("释放未确认",text,bad=True)
        self.app.status.configure(text="分身释放未确认，请核对键鼠",fg=theme.RED)
        self.app.log(text,True)
        self.app.refresh()

    @property
    def exiting_view(self):
        """区分主页单独关闭与已要求查看器注销，避免退出过程中投递下一单。"""
        return self.exit_view is not None or bool(self.auto_stage)

    def exit_assistant(self):
        """显式退出只给本次查看器发一个事件。目标由原查看器在配对时锁定。"""
        view=self.panel.viewer
        if self.logout.active:
            self.request_leave()
            return
        if view is None:
            self.app.close()
            return
        if self.exit_view is not None:
            return
        if not self.auto_stage and not self.panel.signal(link.EXIT_WITH_LOGOFF):
            self.brief("退出未送达","原查看器未接收退出，请在分身查看器内退出。",bad=True)
            return
        self.exit_view=view
        self.exit_slow=False
        self.request_leave()
        self.brief("正在退出","先停止任务并释放按键，再注销本次分身。")
        self.app.log("已请求退出助手并注销本次分身，等待查看器回执。")

    def _auto_progress(self,view):
        """从本轮查看器取阶段，各写一次。收到 Windows 提交回执后只观察，不重复发送。"""
        if not view.state(link.AUTO_CLOSING):
            if view is self.exit_view:
                # EXIT_WITH_LOGOFF 为自动复位事件。只有本端确实取回未消费请求，或收到明确拒绝，才能解锁。
                late=order.desk_lease._ticks()-self.leave_started>=12000
                if view.state(link.EXIT_DECLINED) or late and view.state(link.EXIT_WITH_LOGOFF):
                    self.exit_view=None
                    self.leaving=False
                    self.brief("退出已取消","原查看器未执行本次退出。",bad=True)
                    self.app.log("退出请求已取消，保留主页和原分身。",True)
                    self.app.refresh()
                elif late and not self.exit_slow:
                    self.exit_slow=True
                    self.brief("正在核对退出","查看器正在处理，仍可停止。",bad=True)
                    self.app.log("退出请求已交给查看器，等待同一次回执，不再发出。",True)
            return view is self.exit_view
        stage=2 if view.state(link.AUTO_SENT) else 1
        if stage!=self.auto_stage:
            self.auto_stage=stage
            text=("已提交本次分身注销，正在核对系统会话。" if stage==2 else "查看器正在退出，等待原执行端释放。")
            self.brief("注销分身" if stage==2 else "正在退出",text)
            self.app.log(text)
            self.app.refresh()
        return True

    def request_leave(self):
        """关主页只交还显示连接。发单与关窗重叠时等待接单，用户仍可直接按停止。"""
        self.view_turn+=1
        if self.logout.active:
            self.logout.cancel()
        if not self.leaving:
            self.leaving=True
            self.leave_started=order.desk_lease._ticks()
            if self.command and not self.accepted:
                self.brief("等待接单","分身接单后主页自动关闭。要撤销任务，请点停止。")
            elif self.logout.active or self.draining:
                self.brief("等待收尾","操作已提交，收到原来的系统回执后关闭主页。")
            self.app.refresh()

    def may_leave(self):
        """退出判断在主循环末尾，读事件失败也要保留下次轮询及原停止时限。"""
        if self.exit_view is not None:
            return False
        try:
            if (not self.leaving and self.bus and self.bus.detach_order is not None
                    and not self.awaiting_release and not self.exiting_view):
                # 关窗被释放告警或查看器拒绝打断。旧连接已声明交还，只能按原身份重新读快照。
                self.retry_target=(self.panel.viewer,self.bus.session,self.bus.peer)
                self.detach()
                self.synced=False
                self.syncing=True
                self.since=order.desk_lease._ticks()
                self.retry_at=self.since+desk_bus.CLOSE_GRACE_MS
                return False
            if not self._may_leave():
                return False
            bus=self.bus
            # 一切接单、停止和退出判断仍在原入口。仅已核实并可离开的主页交还展示连接。
            if (not bus or not bus.online or not self.synced or self.awaiting_release or self.exiting_view
                    or self.queued is not None or self.write_unknown or self.command and not self.accepted):
                return True
            if bus.leave_ready():
                return True
            if order.desk_lease._ticks()<bus.detach_until:
                return False
            self.panel.channel_error(RuntimeError("分身显示连接关闭回执未确认，任务结果以分身为准"))
            return True
        except Exception as exc:
            if "leave" not in self.missing:
                self.panel.channel_error(exc)
                self.missing.add("leave")
            if self.awaiting_release or self.logout.active or self.veto or not self.leaving:
                return False
            if self.command and not self.accepted:
                return order.desk_lease._ticks()-self.command["tick"]>=order.MAX_AGE
            return order.desk_lease._ticks()-self.leave_started>=15000

    def _may_leave(self):
        """只在没有待交付命令或已取得接单证明时退出。实际停止、断开和注销仍等待原回执。"""
        if not self.leaving or self.logout.active:
            return False
        if self.awaiting_release:
            # 未收到释放不能切前台或重开。这里只销毁空闲主页，不给查看器发送退出或完成。
            return self.drain_expired and not self.running and not self.app.busy and not self.app.watch
        if self.veto:
            return False
        view=self.panel.viewer
        if not view or view.process.poll() is not None:
            return True
        if self.command and not self.accepted:
            # 最多等待这一单原有的有效期。丢失回执不能重发，已接单的分身仍会独立收尾。
            return order.desk_lease._ticks()-self.command["tick"]>=order.MAX_AGE
        if self.syncing or self.synced or self.accepted or self.stopped:
            return True
        # 只开桌面后马上关闭主页，也要先让查看器接过本轮事件。登录验证可在查看器内继续。
        return (any(view.state(flag) for flag in (link.LINKED,link.LOGIN_PENDING,link.RECONNECT,link.REPORT))
                or order.desk_lease._ticks()-self.leave_started>=15000)

    def detach(self):
        """只释放主页自己持有的通道。不要写停止、退出、撤回、注销或任务完成事件。"""
        self._finish_pipe_loss()
        if self.bus:
            self.bus.close()
            self.bus=None
        self.inspected=self.pending_version=self.approval=None
        self.balance_retry=None

    def _early_job(self):
        """仅限主页整单已写全、还没收到接单回执的空档。不能据此断定子端是否执行过。"""
        return bool(self.command and self.command["kind"]=="job" and self.sent and not self.accepted
                    and not self.local_order and not self.scheduled and self.queued is None and not self.write_unknown)

    def _no_order(self):
        """空闲回执只可解释本次空连接。工具、等待、在途或尚待确定的请求均不在此列。"""
        app=self.app
        return (self.queued is None and not (self.running or self.sent or self.accepted or self.write_unknown
                or self.tools or self.waiting or self.leaving or self.drain_error or app.busy or app.pending
                or app.watch or app.waiting or app.tools.live))

    def _wait_offline_receipt(self,view,*,idle_view=False):
        """先撤在线位、后发释放回执是查看器的正常顺序。此时已在 drain 中，只等原回执，不发单或重接。"""
        now=order.desk_lease._ticks()
        # 正常停止覆盖原生写入、4 秒回执和一次备用停止。空闲断开及尚未确认接单的情形
        # 沿用原先设定的绝对截止。只等本次回执，不延长、重连或重发。
        early=self._early_job()
        until=self.drain_until if early or idle_view else min(self.drain_until,now+6500+desk_bus.CLOSE_GRACE_MS)
        if self._pipe_loss:
            if now<=self._pipe_loss[0] and self._pipe_loss[1][0] is view:
                self._pipe_loss=(until,*self._pipe_loss[1:])
            return True
        bus=self.bus
        if (not bus or not bus.online or not self.synced or self.retries or self.leaving
                or bus.detach_order is not None or bus.writing is not None
                or self.queued is not None or self.write_unknown or self.drain_error
                or self.command and not (early or self.sent and self.accepted)):
            return False
        # 仍有任何报文待写时，不能用正常停止解释连接结束。
        if bus.outbox:
            return False
        # 已收到业务终态时命令可能刚被清空。空闲、排程和已接单分别绑定，不用上一单解释下一单。
        key=(self.command["kind"],self.command["tick"]) if self.command else None
        target=(view,bus.session,bus.peer)
        self._pipe_loss=(until,target,self.serial,key,ConnectionError("分身执行端离线"),bus,self.scheduled,early)
        self.brief("正在停止","正在核对原查看器的停止原因及松键回执，未重新下发任务。")
        with self._displaying("offline_receipt"):
            self.app.refresh()
        return True

    def _finish_pipe_loss(self,view=None,*,released=None):
        """仅核原断管。无待核断管返回空，匹配返回真，未核实返回假；不推定业务成功。"""
        loss,self._pipe_loss=self._pipe_loss,None
        if loss is None:
            return
        until,target,serial,key,fault,bus,scheduled,early=loss
        now=order.desk_lease._ticks()
        if bus is None:
            # 空闲查看器可能先关订单管道，下一轮才发布离线位和释放回执。只认原会话和原执行者。
            empty=(key is None and not scheduled and self._no_order()
                   and released in ("查看连接结束","主页停止","分身界面停止"))
            same=self.retry_target==target and (released=="分身 F9" or empty)
        else:
            # 普通断开先撤在线位，再交独立释放回执。只接受原连接空闲时的明确释放，
            # 不用“查看连接结束”解释执行中断、工具、排程或尚未接单的请求。
            idle_disconnect=(released=="查看连接结束" and key is None
                             and not (scheduled or self.sent or self.accepted or self.tools or self.waiting))
            same=((idle_disconnect or released in ("分身 F9","主页停止","分身界面停止"))
                  and self.bus is bus and self.synced
                  and (bus.session,bus.peer)==target[1:] and self.scheduled==scheduled)
        current=(self.command["kind"],self.command["tick"]) if self.command else None
        matched=(released=="分身 F9" and self._early_job()) if early else (key is None or self.accepted and self.sent)
        if (same and matched and now<=until and view is target[0] and self.serial==serial and current==key
                and self.queued is None and not (self.write_unknown or self.drain_error or self.leaving)):
            return True
        self.panel.channel_error(fault)
        cause="核对超时" if now>=until else "未确认原单的安全停止及释放回执"
        self.panel.channel_lines.put(("分身执行端离线已记录" if bus else "分身管道中断已记录")+" · "+cause)
        return False

    def _resync(self,exc,*,exchange=None):
        """订单管道短暂失联时重新核实原执行端。已排入管道的命令永不补发，不影响分身正在做的事。"""
        if self.retry_at is None:
            return
        if not self.retries:
            self.since=self.since or order.desk_lease._ticks()
            self.retry_target=(self.panel.viewer,self.bus.session,self.bus.peer) if self.bus else None
        recoverable=desk_bus.reconnectable(exc)
        # 子端先关展示管道，再向查看器回报释放。只有无待交付消息的系统探查失败才等原回执。
        # 任务正文写失败、协议或身份异常、连接交还及未确认送达仍立即报告。
        probe=getattr(exc,"idle_probe",None)
        code=getattr(exc,"winerror",None)
        early=self._early_job()
        idle=self._no_order() and self._pipe_loss is None
        confirm=(probe is True and exchange is not None and exchange is self.bus
                 and self.synced and not self.retries and exchange.detach_order is None
                 and isinstance(exc,OSError) and code in (109,232,233)
                 and (idle or self.command and self.command["kind"]=="job" and self.sent and (self.accepted or early))
                 and self.queued is None and not self.write_unknown and not self.leaving and not self.drain_error)
        if not confirm and (not self.retries or not recoverable):
            self.panel.channel_error(desk_bus.display_fault(exc))
            if probe is not None:
                if not probe:
                    cause="同批有待交付消息"
                elif not (self.command and self.command["kind"]=="job" and self.accepted):
                    cause="当前没有已接单的任务"
                else:
                    cause="原连接或写入状态未满足核对条件"
                self.panel.channel_lines.put(f"分身管道探查失败 · Windows 错误 {code} · {cause}")
        queued=self.queued is not None
        self.queued=None
        try:
            self.detach()
        except Exception:
            if confirm:
                self.panel.channel_error(desk_bus.display_fault(exc))
            raise
        if confirm:
            # 接单前若主页自身迟到，先核实原回执。仍在线时 poll 照旧在两轮刷新后恢复真实断管处理。
            until=self.since+desk_bus.JOIN_MS if early else order.desk_lease._ticks()+desk_bus.CLOSE_GRACE_MS
            key=None if idle else ("job",self.command["tick"])
            self._pipe_loss=(until,self.retry_target,self.serial,key,desk_bus.display_fault(exc),None,self.scheduled,early)
            if not idle:
                with self._displaying("pipe_loss"):
                    self.app.log(f"分身显示管道探查中断，Windows 错误 {code}，正在核实本次释放回执。",local_only=True)
        self.synced=False
        self.syncing=True
        self.sample_behind=None
        self.retries+=1
        self.retry_at=None
        if recoverable:
            self.retry_at=order.desk_lease.read_due(self.retries,deadline=self.since+desk_bus.JOIN_MS)
        if self.command and queued:
            # 只有本连接确认没有写出字节时才作未发送处理。其他情况仅凭原编号查接单或终态。
            self.app.pending.clear()
            self._end(False,"连接已中断，本次请求仍在本地队列，未发送。请接回后重新确认。",False)
        elif self.command and self.write_unknown:
            with self._displaying("unknown_write"):
                self.app.log("本次请求是否完整写出待核，只查询原单，不重发。",True)
        elif (self.command and not self.sent and self.command["kind"]=="job"
                and self.command["detail"]["key"] in ("hotel","rotation")):
            self._end(False,"连接已中断，本次独立任务未发送，请接回后重新确认。",False)
        if self.retry_at is None:
            # 只撤掉从未下发的草稿，已发送的一单保留原编号。真实终态和停止仍由执行端决定。
            if self.command and not (self.sent or self.write_unknown):
                self.app.pending.clear()
                self._end(False,"本次请求未发送，请重新核对分身。",False)
            self.brief("未接回","进度未核实。可重新打开主页接回分身，或点停止。",bad=True)
        elif confirm:
            self.brief("核实中","正在核对原查看器的停止回执，未重复下发任务。")
        elif self.retries==1:
            self.brief("同步中","正在重新读取原分身状态，不会再次下发任务。")
        with self._displaying("resync_status"):
            self.app.refresh()

    def _restore(self,packet,*,announced=False):
        """重连和分身主动开始共用一份现状。仅重建显示，绝不还原能提交的任务或批准对象。"""
        data=order.read_state(packet)
        app=self.app
        kind,stamp=data["kind"],data["tick"]
        if announced:
            order.require(data["local"] and data["serial"]==self.serial+1)
        changed=data["serial"]!=self.serial
        pending=self.command
        previous=("scheduled",0) if self.scheduled else (
            (pending["kind"],pending["tick"]) if pending and (self.sent or self.write_unknown) else None)
        result=data["result"]
        partial=result[6] if result and len(result)==7 else None
        matched=bool(previous and result and (result[1],result[0],result[5])==(*previous,self.serial))
        if result:
            # 子端只核实文件。用结果原属的开单序号核对本机保存，不让新单接收旧批准。
            result=(*result[:2],*self._display_result(*result[:5],serial=result[5]))
        if kind and (changed or previous!=(kind,stamp)):
            self._withdraw_queued()
            if previous:
                # 同一快照已有新任务，旧终态只能在旧界面直接结清，不能排进新任务的消息队列。
                if matched:
                    prefix=order.PARTIAL[partial]+" · " if partial else ""
                    with self._displaying("previous_log"):
                        app.log("上一单 · "+prefix+result[3],not result[2] or result[4])
                else:
                    self.panel.channel_error(RuntimeError("重接后缺少上一单回执"))
                    with self._displaying("previous_log"):
                        app.log("上一单未取得对应结果，未重发。",True)
                with self._displaying("previous_meter"):
                    app.meter.finish()
                if app.active=="daily_plan" and app.editor.launching and (self.accepted or matched):
                    app.editor.finish_plan()
        self.final_activity=None
        self.serial=data["serial"]
        self.local_order=data["local"]
        # 空闲时快照也能报告“核对分身窗口”的结果，不可借它证明本单画面可读。
        self.window_seen=data["game"]
        self.last_seen=bool(kind and data["game"])
        self.inspected=self.pending_version=self.approval=None
        self.synced=True
        self.syncing=False
        self.retry_at=self.retries=self.since=0
        self.retry_target=None
        self.missing.clear()
        self.balance_retry=None
        if data["estate"]:
            app.estate_sent.set()
        if kind:
            # 新主页只能观察正在执行的这一单。即使恰好有待发草稿，也不能再排一份到后面。
            if changed or previous!=(kind,stamp):
                # 新主页没有原计划参数。先清空旧的只读项目，待分身报告这一单的真实进度。
                app.editor.new_run(data["key"]=="daily_plan")
                if pending and not self.accepted and not matched:
                    with self._displaying("incoming_log"):
                        app.log("分身已先开始任务，主页这次选择不会随后重复执行。",True)
                    app.editor.launching=False
                app.pending.clear()
                app.stop=threading.Event()
                app._last_run_activity=None
                app._had_skips=False
                app._has_remaining=False
                app._tucked=False
                self.sample_behind=self.park_start=None
                self.stop_source=""
                self.stopped=False
            self.scheduled=kind=="scheduled"
            self.command=None if self.scheduled else {"kind":kind,"tick":stamp}
            self.sent=not self.scheduled
            self.write_unknown=False
            self.accepted=True
            app.active=data["key"] or "desk_"+kind
            if app.active=="daily_plan":
                self._reading("activity_result",data.get("activity"))
            app.busy=True
            app._scheduled_run=self.scheduled
            self.panel.viewer.running(True)
            name=order.tasks.task(data["key"]).name if data["key"] else "准备游戏"
            if kind=="proof":
                name="核实后台画面"
            elif kind=="open":
                name="核实游戏"
            source="分身开始" if announced else "已接回"
            self.brief("运行中",source+" · "+name+"。关闭主页后任务继续。")
            with self._displaying("active_status"):
                app.status.configure(text="后台运行中 · "+name,fg=theme.ROSE)
                if self.scheduled:
                    app.editor.progress(1)
        elif previous:
            # 同一主页失联期间可能正好结束。只认编号与种类同时相符的原回执，其他结果不作成功证明。
            if matched:
                if not changed and result[2] and not result[4] and app.active=="daily_plan":
                    self._reading("activity_result",data.get("activity"))
                self._merge_partial(partial)
                self.brief(order.PARTIAL.get(partial,"已收到结果"),self._result_note(result[3]),bad=not result[2])
                self._end(*result[2:])
            else:
                self.panel.channel_error(RuntimeError("重接后缺少原任务回执"))
                self.brief("已接回","原分身当前空闲，上一单没有匹配的结果。",bad=True)
                self._end(False,"没有对应的任务回执，未重发。",False)
        elif pending and changed:
            # 断线时分身可能已经独立完成另一单。旧草稿不能套用新序号下发。
            self.panel.channel_error(RuntimeError("分身已处理另一单，旧草稿失效"))
            app.pending.clear()
            self._end(False,"分身已有新的操作记录，本次选择未提交。",False)
        elif not pending:
            self.panel.viewer.running(False)
            if result:
                # 只展示上一单，不把它的跳过和余项写入当前任务或等待计划。
                title="上次"+order.PARTIAL[partial] if partial else "上次已完成" if result[2] else "上次未完成"
                self.brief(title,self._result_note(result[3]),bad=not result[2])
                with self._displaying("last_status"):
                    app.status.configure(text=title if result[2] else "上次未完成，请查看记录",
                                         fg="#8b4b22" if partial else theme.ROSE if result[2] else theme.RED)
            else:
                self.brief("分身已连接","两边都可以开始和停止，进度会同步到这里。")
                with self._displaying("idle_status"):
                    app.status.configure(text="分身已就绪",fg=theme.ROSE)
        # 同一份快照先更新两栏，再统一刷新。独立到达的开关或排程仍立即显示。
        self._display("tools",data["tools"],refresh=False)
        self._display("waiting",data["wait"],refresh=False)
        if partial and self.waiting and not (kind or pending or previous):
            with self._displaying("snapshot_status"):
                # 主页重开时等待提示会覆盖上次结果，两项并列显示，不改实际计划或当前单标志。
                app.status.configure(text=order.PARTIAL[partial]+" · 后台等待中",fg="#8b4b22")
        with self._displaying("snapshot_refresh"):
            app.refresh()

    def close_game(self,*,explicit=False):
        """工具页确认一次普通关窗。管理员快捷入口另需在专用实例中先核对原窗口，不能指定进程或路径。"""
        original=self.inspected
        if (not original or not original[2] or self.running or not self.bus or not self.bus.online or
                not self.panel.free() or self.tools or self.waiting):
            self.brief("请先核对","请在空闲时点「核对分身窗口」，并让原游戏留在分身前台。",bad=True)
            return
        if (explicit or messagebox.askokcancel("关闭分身游戏",
                "只向原游戏请求一次正常关闭，保留分身。若开启退出清理，将在窗口销毁后核实并结束无活动的原游戏残留。确认已保存进度？",
                parent=self.app.root,default="cancel")) and self.inspected is original:
            self.start("close")

    def login(self):
        """设置只影响下一次本机分身连接。任何情况下都不把密码交给任务线程。"""
        if not self.panel.free() or self.tools or self.waiting:
            return
        try:
            process=link.login_options()
            self.app.root.after(500,self._login_result,process)
            text="在「阿芙 · 分身自动登录」左下角点保存密码。已保存时可更新或删除，只影响下次连接。"
            self.panel._say(text)
            if self.selected and self.note is not None:
                self.detail=text
                self.note.configure(text=text,fg=theme.DIM)
        except Exception as exc:
            self.panel.channel_error(exc)
            self.panel._say("请用管理员权限从完整候选包打开登录设置。",True)

    def _login_result(self,process):
        """只观察本次设置进程，不读登录信息，不能据退出码推断已保存或重开。"""
        try:
            code=process.poll()
            if code is None:
                if not self.app.closing and not self.leaving:
                    self.app.root.after(1000,self._login_result,process)
            elif code!=0:
                self.panel.channel_error(RuntimeError("分身登录设置返回异常"))
                self.app.log("分身登录设置有未确认项，请查看原设置窗口。没有自动重试。",True)
        except Exception as exc:
            self.panel.channel_error(exc)

    def show_viewer(self):
        """在本人点击的一刻把前台交给原查看器。只校验显示效果，失败也不触碰运行中的任务。"""
        view=self.panel.viewer
        if self.logout.active or self.app.closing or self.leaving:
            return
        if view is None:
            self.blank(assistant=True)
            return
        self.view_turn+=1
        turn=self.view_turn
        root=self.app.root
        inner=root.winfo_id()
        source=desktop.gui.GetParent(inner) or inner

        def raise_once(index):
            """按本次序号复核。约覆盖三轮查看器刷新，只补一次前台请求，发现用户切换立即退出。"""
            if (turn!=self.view_turn or self.panel.viewer is not view or self.leaving or self.app.closing
                    or self.logout.active or self.draining or self.veto):
                return
            try:
                result=view.show_from(source,activate=index in (0,2))
            except Exception as exc:
                self.panel.channel_error(exc)
                self.app.log("未能核实原查看器，请从任务栏查看分身。",True)
                return
            if result is not False:
                return
            # 第一次回读容许异步激活，约 200 毫秒时仅在原主页仍在前台时补一次，最后只看结果。
            if index<3:
                root.after((70,135,260)[index],raise_once,index+1)
            else:
                self.panel.channel_error(TimeoutError("查看器前台回读未确认"))
                self.app.log("分身窗口未到前台。可从任务栏打开「桌面分身」，原任务不受影响。",True)

        self.action(link.SHOW)
        raise_once(0)

    def action(self,which):
        """只控制本轮查看器。查看不会恢复被停止的任务，置底不最小化。"""
        if self.logout.active:
            return
        if which==link.BACK:
            self.view_turn+=1
        self.panel.signal(which)
        if which==link.SHOW:
            self.parked=False
            if self.command:
                self.sample_behind=False

    def connect(self,boot,reuse=False,*,assistant=False):
        """复用本次查看器，或为明确选择打开一个新查看器。进程冲突时保留原桌面和原游戏。"""
        if self.panel.viewer is not None:
            return
        if boot:
            desk_game.available(threading.Event())
        resume=desk_bus.current_child() if reuse else None
        self.panel.viewer=link.Viewer(boot,resume=resume,assistant=assistant)
        self.release_notified=False
        self.joining=boot
        self.stopped=self.draining=False
        self.parked=False
        self.since=0
        self.brief("正在连接","正在准备本机分身。系统首次启用或验证时请本人确认。")
        if not boot:  # 带单启动由 start 登记在途状态后统一刷新。
            with self._displaying("connect_status"):
                self.app.refresh()

    def blank(self,*,assistant=False):
        """首页同时打开桌面与分身阿芙。分身管理里可只开桌面，两种情况均不启动游戏。"""
        if self.choose(True) and self.panel.free() and not self.panel.viewer:
            try:
                self.connect(False,assistant=assistant)
            except Exception as exc:
                self.failure(exc)

    def choose_path(self,which):
        """仅在主端为当前进程选择例外安装位置。恢复自动查找只清空这两个内存选项。"""
        if not self.panel.free() or self.tools or self.waiting:
            return
        paths=[self.panel.chosen,self.panel.folder]
        if which is None:
            paths=[None,None]
        else:
            selected=(filedialog.askopenfilename(parent=self.app.root,title="选择白银之城官方 Launcher.exe",
                      filetypes=(("官方入口","Launcher.exe"),)) if which==0 else
                      filedialog.askdirectory(parent=self.app.root,title="选择含 SilverPalaceClient.exe 的游戏目录",mustexist=True))
            if not selected or not self.panel.free():
                return
            paths[which]=selected
        try:
            desk_game.installation(paths)
            self.panel.chosen,self.panel.folder=paths
            self.panel._say("本次已选择原安装位置，启动时还会核对签名。" if which is not None else "已恢复自动查找。")
        except Exception as exc:
            self.panel.channel_error(exc)
            self.panel._say("请核对固定盘中的官方入口和游戏目录，保留原选择。",True)

    def start(self,kind,detail=None,*,reuse=False):
        """锁存一次操作，保留主界面确认过的配置。连接中只保留这一份，绝不排队追加操作。"""
        app=self.app
        self.shortcut=None
        if not self.choose(True) or self.running or app.busy or app.closing or self.veto or app.offline or self.awaiting_release:
            return False
        try:
            if self.panel.viewer and self._receipt(self.panel.viewer) is not None:
                # 本次点击与上一轮停止回执重叠，停止优先。不能把旧许可换成新的启动动作。
                return False
        except Exception as exc:
            self.panel.channel_error(exc)
            self.brief("暂未接单","未能读取原查看器回执，未提交本次请求。",bad=True)
            return False
        if kind not in ("job","tools") and (self.waiting or self.tools or app.pending):
            app.log("请先结束当前工具、等待或待执行项目。",True)
            return False
        if kind=="close" and (not self.inspected or not self.panel.viewer or not self.bus):
            return False
        self.inspected=None
        try:
            if not session_guard.portable() or not session_guard.unlocked():
                raise RuntimeError("请从本包主入口在本机已解锁桌面运行")
            if kind=="tools" and (detail["story"] or detail["battle"]):
                app.privacy.before_launch(False)
            if kind=="job":
                app.active=detail["key"]
                self.final_activity=None
                app._last_run_activity=None
                app._had_skips=False
                app._has_remaining=False
                app._scheduled_run=False
                app._tucked=False
            else:
                app.active="desk_"+kind
            app.stop=threading.Event()
            if kind=="open":
                detail=bool(app.focus_game.get())
            self.command=order.request(kind,detail,(self.panel.chosen,self.panel.folder))
            self.pending_version=None
            if kind=="approve":
                self.saved_approval=None
            app.editor.new_run(app.active=="daily_plan")
            self.local_order=False
            self.missing.clear()
            self.balance_retry=None
            self.sent=self.accepted=self.write_unknown=False
            self.queued=None
            self.stopped=self.joining=False
            self.stop_source=""
            self.sample_behind=None
            self.park_start=None
            self.since=0
            app.busy=True
            self.connect(True,reuse)
            self.panel.viewer.running(True)
            self.brief("准备中","正在接入本次分身，任务只会交给这个桌面。")
            with self._displaying("start_status"):
                app.status.configure(text="后台准备中",fg=theme.ROSE)
                app.refresh()
            return True
        except Exception as exc:
            self.failure(exc)
            return False

    def _plan_busy(self):
        """发起与实际发送之间可能接回等待中的日常计划。两次都要独立核对。"""
        return bool(self.waiting or self.scheduled or self.app.waiting or self.app.pending)

    def job(self,key,plan,settings,trial,style,recover,long,finish_stuck,authorized_day):
        """在公用确认入口之后调用。仅界面端持有草稿，传输的是当前确认的不可变快照。"""
        if key in ("hotel","rotation") and self._plan_busy():
            self.app.log("请先结束当前计划和队列，再单独确认本次任务。",True)
            return
        try:
            data=order.freeze(self.app,key,plan,settings,trial,style,recover,long,finish_stuck,authorized_day)
            if not self.start("job",data):
                self.app.pending.clear()
        except Exception as exc:
            self.panel.channel_error(exc)
            self.app.pending.clear()
            self.app.log(str(exc) if isinstance(exc,ValueError) else "后台参数无法核实，未启动。",True)
            self.app.refresh()

    def _park_ready(self,view):
        """按本次请求准备置底。_dispatch 已排除撤销置底的情况，缺少证明只影响展示。"""
        # 普通启动只发一次无激活置底。查看器层序不决定子桌面上的游戏是否可读，
        # 仅在请求连续核图时才等本轮置底证明，不能拿上次的状态代替。
        if self.command["kind"]!="proof":
            if not self.parked:
                view.prepare_back()
            return True
        now=order.desk_lease._ticks()
        if self.park_start is None:
            self.park_start=now
            view.prepare_back()
            self.brief("准备后台","正在把查看器放到后台。")
            return False
        if view.state(link.PARK_RUN) and view.state(link.PARKED):
            self.sample_behind=True
            return True
        # 查看器每 150 毫秒更新一次，留出四次实际置底及繁忙时的消息延迟。等待期间主循环照常处理停止。
        if now-self.park_start<2200:
            return False
        self.panel.channel_error(TimeoutError("分身查看器置底未确认"))
        self.sample_behind=False
        self.app.log("未确认置底，将继续核对分身内的游戏。")
        return True

    def _withdraw_queued(self):
        """过期、收尾或被本地开单抢先时，只撤回本端确知未写入的请求。"""
        if self.queued is not None:
            if self.bus is not None:
                self.bus.withdraw(self.queued)
            self.queued=None

    def _exchange(self,bus):
        """收包失败也要先核对本轮写入。只有零字节或尚排在前一条之后才判定未发。"""
        pending=self.queued
        try:
            rows=bus.exchange()
        finally:
            if self.queued is not None:
                if bus.written>=self.queued:
                    self.queued=None
                    self.sent=True
                elif bus.writing==self.queued:
                    self.queued=None
                    self.write_unknown=True
        if pending is not None and self.sent:
            self.brief("等待接单","请求已完整写出，正在等分身确认接单。")
        return rows

    def _dispatch(self):
        """只有本次查看器验证过的进程可收到任务。队列取出后不可重发，超时须重新点击。"""
        bus=self.bus
        if (self.exiting_view or bus and bus.detach_order is not None
                or not self.command or self.queued is not None or self.sent or self.write_unknown
                or not bus or not bus.salt or not self.synced):
            return
        if self.app.stop.is_set() or self.app.closing or self.veto:
            raise RuntimeError("已撤销本次启动")
        view=self.panel.viewer
        if not view or not view.state(link.ONLINE) or view.state(link.REPORT):
            return
        kind=self.command["kind"]
        # 启动或重接时，刚取得的分身快照可能带有主页此前看不到的等待计划。
        if kind=="job" and self.command["detail"]["key"] in ("hotel","rotation") and self._plan_busy():
            raise ValueError("分身已有计划或队列，未发送本次独立任务。")
        if kind=="approve" and (not self.approval or self.approval[0] is not bus
                                or self.approval[1]!=self.command["detail"]):
            raise ValueError("本次版本确认的连接已变化，请重新核对")
        if kind in ("open","proof","job") and self.sample_behind is not False:
            # 只隔离置底读数与显示故障。原窗、许可和实际发单检查仍在外层。
            with self._displaying("park_prepare"):
                if not self._park_ready(view):
                    return
            if "park_prepare" in self.missing:
                self.sample_behind=False
        if kind=="tools" and not self.tools and not self.parked and self.sample_behind is not False:
            # 只在新开独立工具时请求无激活置底，不能借用本人手动交还焦点的按钮。
            detail=self.command["detail"]
            if detail["story"] or detail["battle"]:
                with self._displaying("park_prepare"):
                    view.prepare_back()
        # 只开官方启动器也不等于请求切到查看器。本人仍可随时点「查看分身」。
        # 再查游戏日与有效期，只有实际交付时才冻结发送副本。
        data=order.outgoing(self.command,bus.salt)
        # 序号仅表示点运行时已经看见的分身现场。分身先开单时，即使刚好同毫秒也不接受旧选择。
        try:
            # Pipe.send 会先编码完整信封并核对字节数，成功后才入队。整批不拆单，也不重复编码。
            self.queued=bus.send("request",[self.serial,data])
        except ValueError as exc:
            if kind=="job" and data["detail"]["key"]=="rotation":
                raise ValueError(f"轮换内容无法装入一条 {desk_bus.LIMIT//1024} KiB 的分身指令，整批未发送。请减少本批账号或计划条目后重新确认。") from exc
            raise
        if kind=="job" and data["detail"]["key"] in ("hotel","rotation"):
            # 管道已持有本单序列化内容。此后仅凭编号核实结果，不保留能再次发送的选择。
            self.command=dict(self.command,detail=None)
        self.brief("等待发送","本次请求已在主页排队，尚未确认送达分身。")

    def failure(self,exc):
        """区分尚未发出的请求和通信中断。失联只恢复显示，绝不补发旧任务或因主页报错停止已接单任务。"""
        if self.awaiting_release:
            # 读回执失败不重置截止，不再次撤销，也不能把读取失败认作分身已释放。
            if not self.drain_error:
                self.drain_error=True
                self.panel.channel_error(exc)
            return
        if self.panel.viewer and not self.veto and (
                self.sent or self.write_unknown or self.queued is not None or self.scheduled or self.syncing or self.synced and not self.command):
            self._resync(exc)
            return
        self.panel.channel_error(exc)
        self.logout.cancel()
        text=str(exc) if isinstance(exc,(RuntimeError,ValueError)) else "后台连接失败，请检查两端权限与组件。"
        if isinstance(exc,TimeoutError):
            text="主页暂未接回分身。已接下的任务由分身继续，未发出的请求已取消。"
            self.app.log(text,True)
        if isinstance(exc,OSError) and getattr(exc,"winerror",None):
            text+=" Windows 错误 "+str(exc.winerror)+"。"
        self.brief("需要查看",text[:110],bad=True)
        if not self.running:
            self.app.log(text,True)
        # 主页渲染、接入和草稿问题只在本端处理。主动停止由专门的停止入口发出。
        # 本地草稿或显示失败不能跨桌面取消分身已有的排程、战斗或独立工具。
        if self.panel.viewer and self.bus and self.synced and self.command and not (self.sent or self.write_unknown):
            self.app.pending.clear()
            self._end(False,text,False)
            return
        self.abandon(text)

    def abandon(self,text,*,unsafe=False):
        """只收起主页显示和未发送的草稿。这里没有跨桌面撤销权限。"""
        app=self.app
        had=self.command is not None or self.scheduled
        if self.queued is not None:
            text="本次请求仍在主页队列，未写出。"+text
        self.reset()
        app.pending.clear()
        try:
            app.tools.cancel()
        except Exception as exc:
            self.panel.channel_error(exc)
        if had:
            self._end(False,text,unsafe)
        elif unsafe:
            # 主动停止、先离线或只有独立工具时，已没有任务替查看器传递松键告警。
            self._release_notice()

    def _receipt(self,view,*,exiting=False,failed=False):
        """接收第一项停机原因。无回执返回空，已有回执返回是否还需核实收尾。"""
        report=view.receipt()
        idle_disconnect=False
        if report is None:
            if not exiting:
                return None
            # 已交出许可而进程没有任何终态时，不能把退出码为零当成键鼠已松开的证据。
            missing=(self._release_pending() or view.state(link.JOINING) or view.state(link.ONLINE)
                     or view.state(link.BUSY))
            # 查看器先报告收尾异常、再退出时，REPORT 已消费但 UNSAFE 仍置位。
            # 保留本次断开的原告警和禁止切换状态。新在途项或非零退出仍须独立报告。
            if (self.veto and failed and not missing and view.process.returncode==0
                    and self.release_unclear and self.stop_source=="查看连接结束"):
                return True
            if not failed and not missing:
                return None
            reason={2:"查看器入口或权限不符",3:"查看器桌面不符",4:"查看器已存在",
                    5:"查看器异常退出"}.get(view.process.returncode,"查看连接已结束")
            release="未收到完整收尾，请核对执行端和按键。"
            unsafe=True
            warn=missing
        else:
            reason,release,unsafe,issued=report
            released=reason if issued and not (unsafe or failed or exiting) else None
            matched=self._finish_pipe_loss(view,released=released)
            # 仅在清理前判断这次显示。先离线须匹配原回执，超时清空的断管不能当作普通断开。
            if (released=="查看连接结束" and view is self.panel.viewer
                    and (matched is True or matched is None and not self.draining)
                    and self.queued is None and not (self.running or self.tools or self.waiting
                    or self.write_unknown or self.drain_error or self.release_unclear or self.drain_expired
                    or self.leaving or self.exiting_view or self.logout.active)):
                with self._displaying("disconnect_status"):
                    idle_disconnect=not view.state(link.AUTO_CLOSING)
            # 未发许可的启动记录清理失败也须保留异常，但不能据此认定按键释放不明。
            warn=unsafe and issued
        # 正常主动停止只走原回执。缺失回执、看护中断和释放不明需要单独留下本端诊断。
        expected=reason in ("分身 F9","主页停止","分身界面停止","查看连接结束","执行端已退出")
        if unsafe or failed or not expected:
            self.panel.channel_error(RuntimeError(reason))
        if failed and not unsafe:
            release="查看器异常退出或临时记录清理未确认，请核对本轮收尾。"
            unsafe=True
        self.stop_source=reason
        self.view_turn+=1  # F9 也撤销本端尚未完成的查看请求。
        self.release_unclear=unsafe
        text=reason+"。"+release
        had=self.running
        self.stopped=True
        self.draining=self.drain_expired=self.drain_error=False
        self.drain_until=0
        self.panel.stop_retry=None
        self.abandon(text,unsafe=warn)
        # 此份回执已被消费。下一次接入可能在两轮轮询间就结束，不能靠看见在线位来重置。
        self.release_notified=False
        with self._displaying("release_log"):
            if not had:
                self.app.log(text,unsafe)
        with self._displaying("release_status"):
            if unsafe:
                # 子端已经立刻撤销许可，主端从查看器的独立回执告警，不等任务通道补送末条消息。
                self.app.status.configure(text="收尾未确认，请检查键鼠和启动记录" if warn else "请检查分身启动和收尾记录",fg=theme.RED)
            elif idle_disconnect:
                self.app.status.configure(text="查看已断开 · 执行端已释放",fg=theme.DIM)
            elif not had:
                self.app.status.configure(text="分身已停止 · "+reason,fg=theme.RED)
        # 仅在执行端已松键后显示如何重新开始，不把正常的界面操作解释为停止。
        tip=""
        if not unsafe and not exiting and reason in ("分身 F9","主页停止"):
            tip=" 需要接回时，在主界面选好任务再点运行。"
        if idle_disconnect:
            self.brief("查看已断开","执行端已释放。")
        else:
            self.brief("已停止","上次接入已结束 · "+text+" 旧任务不会重开。"+tip,bad=unsafe)
        with self._displaying("release_title"):
            self.app.root.title(self.last_title+"  ·  上次接入结束 · "+text)
            self.app.refresh()
        return unsafe

    def reset(self):
        """关闭本次通信。不关闭游戏，不持有上次的确认、工具状态或自动排程。"""
        self.detach()
        self.synced=self.syncing=self.accepted=False
        self.final_activity=None
        self.serial=0
        self.local_order=False
        self.retries=self.retry_at=0
        self.retry_target=None
        self.last_seen=self.window_seen=False
        self.parked=False
        self.sample_behind=None
        self.park_start=None
        self.joining=False
        self.since=0
        self.tools=False
        if self.waiting:
            try:
                self._show_wait("",False)
            except Exception as exc:
                self.panel.channel_error(exc)
        self.approval=self.saved_approval=self.pending_version=None
        self.inspected=None

    def _merge_partial(self,partial):
        """只为匹配的当前单补回断线期间未见的终态。保留已同步的其他进度，不改变接单或任务权限。"""
        if partial in ("skipped","remaining_skipped"):
            self.app._had_skips=True
        if partial in ("remaining","remaining_skipped"):
            self.app._has_remaining=True

    @staticmethod
    def _result_note(text):
        """分身页和右栏只压缩摘要。日志及业务回执仍保留实际位置和完整说明。"""
        if "已核住宿激励报价" in text:
            text=re.sub(r"（\d{1,4},\s*\d{1,4}）","",text)
        if len(text)<=95:
            return text
        return text[:54].rstrip()+" … "+text[-38:].lstrip()

    def _display_result(self,stamp,kind,ok,text,warning,*,serial=None):
        """保留子端原始失败。只有本机同单保存已核实，版本批准才可以显示成功。"""
        if warning:
            return False,text,True
        if kind=="approve" and ok and self.saved_approval!=(self.serial if serial is None else serial,stamp):
            return False,"分身版本文件已核实，本机批准保存未确认。请在「安全与隐私」重新读取并核对。",warning
        return ok,text,warning

    def _end(self,ok,text,warning):
        """把任务结果交给主界面原有的收尾路径。启动游戏、工具和版本操作不伪装成日常完成。"""
        app=self.app
        kind=self.command["kind"] if self.command else None
        task=self.scheduled or kind=="job"
        # 只有原单正常结束才能使用本轮读数。显示和终态可能跨游戏日，不能借昨日满分。
        activity,self.final_activity=self.final_activity,None
        if task:
            app._last_run_activity=None
            if (ok and not warning and app.active=="daily_plan" and activity
                    and activity[0]==ec.day(int(time.time())).isoformat()):
                app._last_run_activity=activity[1]
        if warning:
            self._release_notice(task=task)
        self._withdraw_queued()
        # 中间通知不构成查询成功，未完成时撤回对应的关窗或版本依据。
        if not ok or warning:
            self.pending_version=self.inspected=None
        self.approval=None
        self.command=None
        self.sent=self.write_unknown=self.accepted=self.scheduled=self.joining=False
        self.local_order=False
        if self.panel.viewer:
            try:
                self.panel.viewer.running(False)
            except Exception as exc:
                # 本端仍需撤下旧单，清除在途位失败不能阻断随后发送的停止或误停已接单的任务。
                self.panel.channel_error(exc)
                self.release_unclear=True
                # 主消息队列优先于日志控件，不能因为第二个显示错误丢失原终态。
                self.panel.channel_lines.put("查看器在途状态未核实，请检查原分身。")
        if task:
            self.finishing=True
            app.messages.put(("release_warning" if warning else "ok" if ok else "error",text))
        else:
            app.busy=False
            app.active=None
            # 查询和启动被拒时，子端可能已有独立工具。不能清掉刚同步的开关或取消其他工具。
            if not ok and kind=="tools":
                app.tools.cancel()
            with self._displaying("end_status"):
                app.status.configure(text="后台就绪" if ok else "请查看运行记录",fg=theme.ROSE if ok else theme.RED)
            with self._displaying("end_log"):
                app.log(text,not ok)
            with self._displaying("end_refresh"):
                app.refresh()

    def _reading(self,topic,value):
        """按主题校验本次显示值。坏读数只撤下同一栏，后续同批消息与任务终态必须继续处理。"""
        try:
            if topic=="progress":
                # 进度只供本次运行中的任务显示，不能伪造终态、唤起任务或让空闲界面继续计时。
                if not self.scheduled and not (self.sent and self.command and self.command["kind"]=="job"):
                    return
                result=order.progress(value)
                # 阶段和用时由原计时栏显示。上方只说明任务实际在哪一端，可直接关主页。
                line="桌面分身正在执行，关闭主页后继续。"
                if line!=self.detail:
                    self.brief("运行中",line)
            elif topic=="roster":
                result=order.roster(value)
            elif topic=="phase":
                order.require(type(value) is int and 0<=value<=5)
                result=value
            else:
                self.final_activity=None
                if value is None or self.app.active!="daily_plan":
                    return
                if not self.scheduled and not (self.command and self.command["kind"]=="job"
                                               and (self.sent or self.write_unknown)):
                    return
                tick=0 if self.scheduled else self.command["tick"]
                self.final_activity=order.final_activity(value,tick,self.serial)
                return
        except (ValueError,TypeError) as exc:
            # 仅包围显示解码。身份、版本、指令、松键和结算回执均不得从这里绕过校验。
            name={"roster":"搭档","phase":"进度","progress":"运行阶段","activity_result":"最终足迹"}[topic]
            if topic not in self.missing:
                self.panel.channel_error(exc)
                self.missing.add(topic)
                self.app.log("暂时无法显示"+name+"，请以实际核账记录为准。",True)
            if topic in ("phase","progress","activity_result"):
                return
            result=("",)*4
        self.app.messages.put((topic,result))

    def _show_wait(self,line,finish):
        """根据分身回执更新等待文字和已确认的关窗选项。首次空状态保留尚未提交的草稿。"""
        if not line and not self.waiting:
            return
        self.waiting=line
        editor=self.app.editor
        editor.long_mode.set(bool(line))
        editor.finish_stuck.set(bool(line and finish))
        editor.long_changed()
        if line:
            editor.next_run.configure(text=line)
            self.brief("等待中",line[:85])
            if not self.app.busy:
                self.app.status.configure(text="后台等待中",fg=theme.ROSE)
        elif not self.app.busy and self.app.status.cget("text").endswith("后台等待中"):
            self.app.status.configure(text="已取消等待",fg=theme.DIM)
            if self.state=="等待中":
                self.brief("已取消等待","如需重新安排，请确认今日计划。")

    def _balance(self,tag,reading,*,number=0,day=None,dashboard=None):
        """只读匹配。重读只暂存原连接、原任务已经校验的不可变读数，不缓存账号键或授予消费许可。"""
        app=self.app
        profile=app.editor.profile.get()
        if day is None:
            day=ec.day(int(time.time()))
        try:
            if number:
                order.require(reading is None or type(reading) is ec.Reading)
                live=reading
            else:
                live=ec.Reading(**order.schema(reading,ec.Reading)) if reading is not None else None
            key=order.local_slot(tag,self.bus.salt,profile,display=True)
            if day!=ec.day(int(time.time())):
                raise ValueError("已换游戏日，未沿用旧余额读数")
            if live is not None and key is None:
                order.require(profile==ec.AUTO and live.by_receipt is False and not live.pending and not live.need)
            if dashboard is None:
                app.editor.sync(key,reading=live,day=day)
            else:
                meter,progress=dashboard
                app.editor.sync(key,meter=meter,progress=progress,day=day)
            if day!=ec.day(int(time.time())):
                raise ValueError("显示期间已换游戏日，已撤下原读数")
        except (ValueError,TypeError,OSError) as exc:
            if not number or not isinstance(exc,order.SlotBusy):
                self.panel.channel_error(exc)
            app.editor.sync(None)
            if isinstance(exc,order.SlotBusy):
                due=order.desk_lease.read_due(number+1)
                if due is not None:
                    # 新单更换停止事件，子端自开任务另有序号。原单已正常结束时仍可补完这一条显示。
                    self.balance_retry=(due,number+1,tag,profile,day,live,dashboard,self.bus,self.serial,app.stop)
                    return
            app.log("未匹配到本次账号读数，旧数据已从界面撤下。",True)

    def _display(self,topic,value,*,refresh=True):
        """接收只用于展示的结构化回执。不把进程号当窗口句柄，不从日志文字推断任务结果。"""
        app=self.app
        if topic in ("line","history"):
            # 此字段只负责界面日志，不能因一条出错的摘要撤销一整组已经执行的任务。
            if (type(value) not in (list,tuple) or len(value)!=3 or type(value[0]) is not str
                    or len(value[0])>900 or type(value[1]) is not bool or type(value[2]) is not str
                    or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]",value[2])):
                if topic not in self.missing:
                    self.panel.channel_error(ValueError("分身日志回执无效"))
                    self.missing.add(topic)
                    app.log("有一条后台日志无法显示，仍在等待任务回执。",True)
                return
            line,bad,stamp=value
            # 仅对重连补发的最近八行去重。同一秒发生的现场日志仍然按收到的先后逐条展示。
            if topic=="history" and (stamp,line,bad) in tuple(app.history)[-8:]:
                return
            # 主端和分身各有一条启动记录，只在显示时标明分身来源，保留原文和去重依据。
            greeting="分身助手已启动。" if line=="阿芙到岗啦，随时出发！" else None
            app.log(line,bad,stamp=stamp,display_text=greeting)
        elif topic=="item":
            # 只接受已接单的同一联动。错号或显示信息损坏都不能引发新任务或让现有任务停下。
            if (self.accepted and self.command and self.command["kind"]=="job" and app.active=="sequence"
                    and type(value) is list and len(value)==2 and type(value[0]) is int
                    and value[0]==self.command["tick"]):
                if not app.editor.show_item(value[1]) and topic not in self.missing:
                    self.panel.channel_error(ValueError("本单联动项目显示回执无效"))
                    self.missing.add(topic)
        elif topic=="sample":
            # 这里只显示同一单实际报告的组号。过期或缺损的展示消息不触发重试、不停止游戏。
            if (not self.sent or not self.command or self.command["kind"]!="proof"
                    or type(value) is not list or len(value)!=2 or type(value[0]) is not int
                    or value[0]!=self.command["tick"]):
                return
            if type(value[1]) is not int or not 1<=value[1]<=picture.SAMPLE_COUNT:
                if topic not in self.missing:
                    self.panel.channel_error(ValueError("本单画面采样序号无效"))
                    self.missing.add(topic)
                return
            title=picture.sample_title(value[1])
            self.brief("画面核实中","桌面分身正在核实，关闭主页后继续。")
            app.status.configure(text=title,fg=theme.ROSE)
        elif topic=="game":
            order.require(value in (None,[1920,1080]))
            self.last_seen=self.window_seen=value is not None
            if self.last_seen:
                self.brief("1920 × 1080","已核实分身里的游戏窗口。")
            with self._displaying("game_button"):
                self.panel.paint_game_buttons()
        elif topic=="inspected":
            width,height,focus=value
            order.require(self.command and self.command["kind"]=="inspect" and
                          all(type(n) is int and 0<n<=32768 for n in (width,height)) and type(focus) is bool)
            self.inspected=(width,height,focus)
        elif topic=="absent":
            # 空闲提示不会取得核图、任务或退出许可，主动派单仍重新绑定同一个实例。
            if value in ("minimized","restored"):
                self.last_seen=False
                self.window_seen=True
                self.inspected=None
                with self._displaying("game_button"):
                    self.panel.paint_game_buttons()
                if not self.command:
                    if value=="minimized":
                        self.brief("游戏已最小化","启用自动切回的任务会先还原原游戏。")
                    else:
                        self.brief("原窗口已还原","将在任务开始时核实当前画面。")
                return
            self.last_seen=self.window_seen=False
            self.inspected=None
            with self._displaying("game_button"):
                self.panel.paint_game_buttons()
            if value is False:
                self.brief("原游戏已退出","下次运行会重新核对游戏。")
            else:
                self.brief("窗口待核实","游戏进程仍在，窗口或权限已变化。请核对分身窗口。" if value is True
                           else "暂时无法核对游戏窗口，未确认退出。",bad=True)
        elif topic=="rotation_row":
            # 仅在已显示的账号列表中匹配，不再打开账本或解析日志，且不产生任何输入许可。
            order.require(type(value) is list and len(value)==2)
            tag,state=value
            order.require(type(tag) is str and type(state) is str and state in
                          ("执行中","读取体力","已读体力","排队中","待处理","已完成","足迹未齐",
                           "有跳过","有余项","有余项和跳过","等待周本","未分配","日常待补","仅副本跳过"))
            if app.busy and app.active=="rotation":
                panel=app.rotation_panel
                for item in panel.rows:
                    owner=item.row.account.owner
                    if order.slot_tag(owner,self.bus.salt)==tag:
                        panel.member(owner,state)
                        break
        elif topic=="dashboard":
            self.balance_retry=None
            try:
                order.require(type(value) is list and len(value)==4)
                tag,stamp,raw,progress=value
                day=ec.day(int(time.time()))
                order.require(type(stamp) is str and stamp==day.isoformat(),"分身读数不属于本游戏日")
                order.require(progress is None or type(progress) is int and 0<=progress<=150)
                reading=order.meter(raw)
            except (TypeError,ValueError) as exc:
                self.panel.channel_error(exc)
                app.editor.sync(None)
                app.log("未核实本次活跃、漫游进度或游戏日，已撤下旧读数。",True)
                return
            self._balance(tag,None,day=day,dashboard=(reading,progress))
        elif topic=="balance":
            self.balance_retry=None
            day=ec.day(int(time.time()))
            # 原两项回执仅可沿用仍绑定本单的原日，重连摘要不得代签。
            if (type(value) in (list,tuple) and len(value)==2 and self.accepted and self.command
                    and self.command["kind"]=="job"):
                value=(*value,self.command.get("day"))
            if (type(value) not in (list,tuple) or len(value)!=3 or value[2]!=day.isoformat()):
                self.panel.channel_error(ValueError("分身余额回执不完整或已换游戏日"))
                app.editor.sync(None)
                app.log("未匹配到本次游戏日和账号读数，旧数据已从界面撤下。",True)
                return
            self._balance(value[0],value[1],day=day)
        elif topic in ("activity_result","phase","roster","progress"):
            self._reading(topic,value)
        elif topic=="tools":
            order.require(type(value) is list and len(value)==4 and all(type(x) is bool for x in value))
            live,story,battle,in_task=value
            self.tools=live
            with self._displaying("tools_status"):
                if self.command is None or self.sent:
                    app.tools.story.set(story)
                    app.tools.battle.set(battle)
                    app.tools.in_task.set(in_task)
                    app.tools.auto()
                if refresh:
                    app.refresh()
        elif topic=="estate" and value is True:
            app.estate_sent.set()
        elif topic=="waiting":
            order.require(type(value) is list and len(value)==2 and type(value[0]) is str and
                          len(value[0])<=400 and type(value[1]) is bool and (value[0] or not value[1]))
            with self._displaying("waiting_status"):
                self._show_wait(*value)
                if refresh:
                    app.refresh()
        elif topic in ("version","approved"):
            order.require(type(value) is str and safety.DIGEST.fullmatch(value))
            order.require(self.accepted and self.command and self.command["kind"]==(
                "version" if topic=="version" else "approve"))
            if topic=="version":
                self.pending_version=value
            else:
                approval,self.approval=self.approval,None
                order.require(approval and approval[0] is self.bus and approval[1]==value)
                # 仅消费一次人工确认。_store 失败时会清空 saved，不能拿随后到达的 finish 当保存凭证。
                expected=replace(approval[2],approved=value)
                if (not self.leaving and not app.closing and not app.stop.is_set()
                        and app.privacy.saved==approval[2] and not app.privacy.dirty()):
                    app.privacy._store(expected)
                    if app.privacy.saved==expected and not app.privacy.dirty():
                        self.saved_approval=(self.serial,self.command["tick"])
                        return
                self.panel.channel_error(RuntimeError("本机版本批准保存未核实"))
                self.brief("批准待核对","本机批准保存未确认，请重新读取安全设置。",bad=True)
        else:
            raise ValueError("分身返回了未知状态")

    def _receive(self,topic,value):
        """握手、请求编号和结果逐一对应。没有接入证明或编号相符的终态时不接受成功回执。"""
        if topic=="hello":
            order.require(self.bus.salt is None and type(value) is str and len(value)==32
                          and value.startswith(desk_bus.DETACH_PREFIX))
            self.bus.salt=value
            self.joining=True
            self.syncing=True
            with self._displaying("hello_status"):
                self.app.refresh()
        elif self.bus.salt is None:
            raise ValueError("分身接入顺序不符")
        elif topic=="state" and not self.synced:
            self._restore(value)
        elif not self.synced:
            raise ValueError("尚未核实分身运行状态")
        elif topic=="detached":
            # 只确认本次展示连接的交还。不能代替任何 accepted、finish、松键或注销回执。
            bus=self.bus
            order.require(bus.detach_order is not None and bus.written>=bus.detach_order
                          and not bus.detach_ack and type(value) is str and value==bus.salt)
            bus.detach_ack=True
        elif topic=="local":
            # 同一个已核实的执行器在分身直接接单，进度、结果和停止继续走两端共用的原流程。
            self._restore(value,announced=True)
        elif topic=="declined":
            # 两边同时确认时只作废未获接单确认的主页草稿。晚到的拒绝绝不结束新任务。
            order.require(type(value) is list and len(value)==2 and all(type(n) is int for n in value))
            serial,stamp=value
            if (serial==self.serial and self.command and self.sent and not self.accepted
                    and stamp==self.command["tick"]):
                self.app.pending.clear()
                note="分身未接下这次请求。请查看正在进行的操作和运行记录。"
                self.brief("未接单",note,bad=True)
                self._end(False,note,False)
        elif topic=="accepted":
            order.require(type(value) is int and self.command and self.sent and not self.accepted and
                          value==self.command["tick"])
            self.accepted=True
            if self.command["kind"]=="close":
                self.brief("已接单","正在核对原窗口。最多发送一次正常关闭请求，再等待原游戏退出。")
            else:
                self.brief("已接单","关掉主页后分身继续。要停止，请在分身按 F9 或点主页停止。")
            try:
                self.app.log("分身 "+str(self.bus.session)+" 已接单，关闭主页不会停止任务。",
                             display_text="分身已接单，关闭主页不会停止任务。")
            except Exception as exc:
                self.panel.channel_error(exc)
        elif topic=="finish":
            partial=order.partial_result(value,5)
            stamp,ok,text,warning,estate=value[:5]
            order.require(type(stamp) is int and ((self.scheduled and stamp==0) or
                          self.command and self.sent and self.accepted and stamp==self.command["tick"]))
            order.require(type(text) is str and all(type(x) is bool for x in (ok,warning,estate)))
            kind="scheduled" if self.scheduled else self.command["kind"]
            order.require(not partial or kind in ("job","scheduled") and ok and not warning)
            if estate:
                self.app.estate_sent.set()
            ok,text,warning=self._display_result(stamp,kind,ok,text,warning)
            self._merge_partial(partial)
            if kind=="inspect" and ok and not warning and self.inspected:
                self.window_seen=True
            # 原单已经通过编号、接单和终态核对。是否完成采样取决于操作类型及原窗回执，
            # 不用可变的摘要文案、分辨率前缀或可能因限流丢失的中间进度作依据。
            measured=(ok and not warning and self.last_seen and not self.local_order
                      and self.command and self.command["kind"]=="proof")
            if measured:
                # 从已核实窗口开始，到采样结束期间，查看器置底回执需要保持为真。手动查看后不补记。
                try:
                    verified=(self.sample_behind is True and self.panel.viewer.state(link.PARKED)
                              and self.panel.viewer.state(link.PARK_RUN))
                except Exception as exc:
                    self.panel.channel_error(exc)
                    verified=False
                text=("置底期间 " if verified else "未确认全程置底 · ")+text
            title="游戏已连接" if ok and self.last_seen else "已接入" if ok else "需要查看"
            self.brief(order.PARTIAL.get(partial,title),self._result_note(text),bad=not ok)
            if not ok and self.last_seen and self.command and self.command["kind"] in ("open","proof"):
                self.brief("画面待核实",self._result_note(text),bad=True)
            try:
                if measured:
                    self.brief("画面已核实",self._result_note(text))
                elif ok and self.command and self.command["kind"]=="inspect" and self.inspected:
                    # 标题沿用后台模式。分辨率及分身内的窗口焦点保留在右栏和运行记录。
                    self.brief("已核实窗口",text)
                elif self.command and self.command["kind"]=="close":
                    self.brief("游戏已关闭" if ok else "关闭未确认",text,bad=not ok)
            except Exception as exc:
                self.panel.channel_error(exc)
            self._end(ok,text,warning)
        else:
            try:
                self._display(topic,value)
            except Exception as exc:
                # 仅隔离无操作权限的展示分支。身份、工具、等待及审批协议仍严格拒绝。
                if topic not in ("line","history","item","sample","phase","progress","roster",
                                 "activity_result","balance","dashboard","rotation_row"):
                    raise
                if topic not in self.missing:
                    self.missing.add(topic)
                    self.panel.channel_error(exc)
                if topic in ("balance","dashboard"):
                    self.balance_retry=None
                    with self._displaying("clear_balance"):
                        self.app.editor.sync(None)

    def _confirm(self,selected,digest,scope):
        """版本更换仍由本人在主端确认，新授权生效前子端还要核对原进程、窗口和文件。"""
        ui=self.app
        if (self.bus is not selected or not self.bus or self.running or ui.closing or self.leaving
                or self.logout.active or not ui.confirmation_current(scope)
                or ui.stop.is_set() or not ui.privacy.ready()):
            return
        saved=ui.privacy.saved
        if digest==saved.approved:
            ui.log("已确认分身内客户端与本机保存的版本一致。")
            return
        if not self.can_prompt():
            self.brief("版本待确认","主界面已离开前台。请回到安全与隐私重新核对版本。")
            return
        text=("已定位分身内的白银之城，程序指纹前 12 位为 "+digest[:12].upper()+
              "。\n请确认来源可信、界面适配。确认不会开始任务，资源保护保持原值。")
        if (messagebox.askokcancel("确认分身游戏版本",text,parent=ui.root,default="cancel")
                and self.bus is selected and not self.leaving and not ui.stop.is_set()
                and not self.logout.active and ui.confirmation_current(scope)
                and ui.privacy.ready() and ui.privacy.saved==saved):
            self.approval=(selected,digest,saved)
            if not self.start("approve",digest):
                self.approval=None

    def poll(self):
        """主循环按真实接入状态推进一次。首次准备、已有空分身和已有执行端使用同一条派发路径。"""
        app=self.app
        shortcut,self.shortcut=self.shortcut,None
        stop_errors=[]
        try:
            button=link.requested(stop_errors=stop_errors)
        except Exception as exc:
            # 快捷按钮出错时不发新单。已发注销仍按原截止观察，停机仍收原回执。
            if "buttons" not in self.missing:
                self.missing.add("buttons")
                self.panel.channel_error(exc)
            if self.logout.active:
                if self.logout.phase=="observe":
                    self.logout.poll()
                else:
                    self.logout.cancel()
                return
            button=None
            shortcut=None
        else:
            self.missing.discard("buttons")
        if button=="exit":
            self.exit_assistant()
            return
        if button=="stop":
            try:
                if self.panel.viewer or self.logout.active:
                    app.stop_all()
            finally:
                for error in stop_errors:
                    self.panel.channel_error(error)
            return
        if (shortcut and not button and not self.panel.viewer and not self.running
                and not app.closing and not app.stop.is_set() and not self.leaving):
            self.start("inspect" if shortcut=="--resume-inspect" else "open",reuse=shortcut!="--background")
            return
        # 查看器只有请求确认的权限。每次读取即复位，重复点击和同时发来的启动请求不排队。
        view=self.panel.viewer
        try:
            ask=view is not None and view.state(link.ASK_LOGOFF)
        except Exception as exc:
            ask=False
            if "ask_logoff" not in self.missing:
                self.missing.add("ask_logoff")
                self.panel.channel_error(exc)
        if self.logout.active:
            button=None
            if self.logout.poll():
                return
        elif ask and not app.closing and not self.leaving:
            button=None
            self.logout.ask(from_view=True)
        if button in ("view","park") and self.panel.viewer:
            if button=="view":
                self.show_viewer()
            else:
                self.action(link.BACK)
        if button=="inspect" and not app.closing:
            self.start("inspect")
        if button=="close" and not app.closing:
            self.close_game(explicit=True)
        if button in ("background","check") and not app.closing:
            self.start("open" if button=="background" else "proof")
        view=self.panel.viewer
        if not view:
            return
        if view.process.poll() is not None:
            # 先收最后一份独立回执，再释放 Windows 事件。退出码和未释放两项均有否决权。
            unsafe=True
            reported=None
            warn=False
            auto=gone=submitted=False
            self.panel.viewer=None
            try:
                auto=view.state(link.AUTO_CLOSING)
                submitted=auto and view.state(link.AUTO_SENT)
                gone=auto and view.state(link.AUTO_GONE)
                unsafe=view.state(link.UNSAFE) or view.process.returncode!=0
                reported=self._receipt(view,exiting=True,failed=unsafe)
                unsafe=unsafe or reported is True
            except Exception as exc:
                # 查看器已经退出，不能把读回执失败当成已释放或继续等一个已关闭的事件。
                self.panel.channel_error(exc)
                unsafe=self.release_unclear=True
                warn=self._release_pending() or self.running or self.syncing
                self.draining=self.drain_expired=False
                self.panel.stop_retry=None
            finally:
                try:
                    view.dispose()
                except Exception as exc:
                    self.panel.channel_error(exc)
                    unsafe=self.release_unclear=True
            self.auto_stage=0
            self.exit_view=None
            if reported is None:
                self.draining=False
                self.abandon("查看连接已结束，未重放任务。",unsafe=warn)
            if auto:
                self.veto=False
                title="已注销分身" if gone else "注销未确认" if submitted else "未发起注销"
                detail=("Windows 已确认原分身退出，主桌面保留。" if gone else
                        "注销请求已发出，未确认原分身退出，请核对系统会话。" if submitted else
                        "未确认可注销的原分身或未收到正常释放回执，未发出注销。")
                self.brief(title,detail,bad=not gone)
                app.log(title+" · "+detail,not gone)
                if not unsafe:
                    app.status.configure(text=title,fg=theme.ROSE if gone else theme.RED)
            elif self.veto and not unsafe:
                self.veto=False
                self.choose(False)
            else:
                self.veto=False
                if reported is None:
                    self.brief("检查收尾" if unsafe else "已断开","请核对松键和临时记录。" if unsafe else "子桌面仍保留，旧任务不会恢复。",bad=unsafe)
            app.refresh()
            return
        if self._receipt(view) is not None or self._auto_progress(view):
            return
        if self.veto and view.state(link.SWITCH_DENIED):
            self.veto=False
            self.brief("保留后台","分身正在工作或切换中，未断开当前任务。")
            app.refresh()
        try:
            if view.state(link.REJOIN_FAILED):
                self.panel.channel_error(RuntimeError("查看器接回握手异常，未重放任务"))
        except Exception as exc:
            # 接回提示与停止回执分开，不能因可选提示读取失败而错过原单的释放。
            if "rejoin" not in self.missing:
                self.panel.channel_error(exc)
                self.missing.add("rejoin")
        if app.closing or self.veto or self.awaiting_release:
            return
        # 本次终态由主消息循环结清后才接下一单，避免旧的完成事件把新任务清成空闲。
        if self.finishing:
            if app.busy and not app.messages.empty():
                return
            self.finishing=False
        now=order.desk_lease._ticks()
        if self.command and not (self.sent or self.write_unknown):
            if app.stop.is_set():
                app.pending.clear()
                self._end(False,"本次请求已撤销，未写入分身。",False)
                return
            try:
                order.current(self.command)
            except ValueError as exc:
                self.panel.channel_error(exc)
                # 待发草稿过期只作废自身。不能中断原分身的长期计划，也不能让同步循环反复处理过期草稿。
                app.pending.clear()
                self.brief("未发送",str(exc),bad=True)
                self._end(False,str(exc),False)
                return
        if "buttons" in self.missing and self.command and not (self.sent or self.write_unknown):
            # 不确定停止时撤未发送，已发的结果和原连接继续读。
            app.pending.clear()
            self._end(False,"快捷入口状态不明，本次请求未发送。",False)
            return
        online=view.state(link.ONLINE)
        joining=view.state(link.JOINING)
        if (self.command and not online and not joining and (self.state!="等待登录" or "brief" in self.missing)
                and view.state(link.LOGIN_PENDING)):
            self.brief("等待登录","请在分身完成 Windows 验证。可在空闲时点「分身设置 → 自动登录」。")
        try:
            self.parked=view.state(link.PARKED)
            if ((self.sent or self.queued is not None) and self.sample_behind is True
                    and (not self.parked or not view.state(link.PARK_RUN))):
                self.sample_behind=False
        except Exception as exc:
            # 无法证明全程置底只影响这一项，不能阻塞收取原任务的实际结果。
            self.parked=False
            self.sample_behind=False
            if "park" not in self.missing:
                self.missing.add("park")
                self.panel.channel_error(exc)
        if view.state(link.UNSAFE):
            if self.command or self._release_pending():
                self.panel.channel_error(RuntimeError("分身释放未确认"))
                # UNSAFE 可能先于同批 REPORT 到达。未接入的草稿先撤，许可位只认完整回执。
                self.abandon("本轮释放结果未确认，已撤销所有未发请求。",
                             unsafe=self._release_pending())
            self.brief("检查收尾","请核对按键、分身窗口和临时启动记录。",bad=True)
            return
        if not online:
            # 允许原空闲连接先失去展示管道，再撤在线位。两种顺序都只等待原查看器一次。
            idle_loss=bool(self._pipe_loss and self._pipe_loss[3] is None and self._pipe_loss[5] is None
                           and self.retry_target==self._pipe_loss[1] and self.retry_target[0] is view)
            if self.bus or self.sent or (self.retry_target and self.command) or idle_loss:
                idle_view=bool(joining and self._no_order() and (idle_loss or
                               self.bus and self.synced and not self.retry_target and not self._pipe_loss))
                self.begin_drain(idle_view=idle_view)
                app.pending.clear()
                if self._wait_offline_receipt(view,idle_view=idle_view):
                    return
                self.panel.channel_error(ConnectionError("分身执行端离线"))
                self.panel.channel_lines.put("分身执行端离线 · 原连接或请求状态不满足停止回执核对条件")
                self.abandon("后台停止，正在等分身确认收尾。")
                self.brief("正在停止","已撤销任务，正在等分身确认收尾。")
                app.refresh()
                return
            if self.syncing and not joining and not view.state(link.BUSY):
                self.syncing=False
                self.retry_at=self.retries=self.since=0
                self.retry_target=None
                app.refresh()
            if joining:
                self.joining=True
            if self.command and (view.state(link.AVAILABLE) or view.state(link.RECONNECT)):
                if not self.joining:
                    self.joining=True
                    view.button(link.ATTACH)
                elif now-self.command["tick"]>2200 and (self.state not in ("等待接入","等待登录")
                        or "brief" in self.missing and self.state=="等待接入"):
                    # 查看器可能正在等本人确认重连，旧的可接入位尚未刷新。这里只提示，
                    # 原单仍受 current 的有效期与撤销约束，ONLINE 之后才开始计管道等待。
                    self.brief("等待接入","正在等待分身接入，请查看是否需要确认。没有重复提交。")
            if not self.command and view.state(link.LINKED) and not joining and not self.stopped:
                if self.state!="桌面已就绪" or "brief" in self.missing:
                    self.brief("桌面已就绪","主页可直接运行任务。要在分身操作，点查看器的「打开阿芙」。")
                self.joining=False
            return
        # 原查看器仍在线且两轮刷新后没有停止证据，保留首个断管并按原时限重接，只查原单。
        if self._pipe_loss and self._early_job() and now-self.since>=desk_bus.CLOSE_GRACE_MS:
            self._finish_pipe_loss()
        if self._pipe_loss or self.retry_at is None or now<self.retry_at:
            return
        exchanging=None
        try:
            if not self.synced and self.since and now-self.since>=desk_bus.JOIN_MS:
                raise TimeoutError("尚未读到分身的任务通道。")
            if not self.bus:
                if not self.since:
                    self.since=now
                self.syncing=True
                self.bus=desk_bus.Pipe.join(view)
                if not self.bus:
                    # 正常首次接入允许等待执行端建管道。已确认断线后每轮只查询一次。
                    if self.retries:
                        raise ConnectionError("原分身任务通道尚未就绪")
                    return
                # 已接入过的连接只从原查看器、原子会话和原执行进程接回，不在新会话沿用旧单。
                if self.retry_target is not None and self.retry_target!=(view,self.bus.session,self.bus.peer):
                    raise RuntimeError("接回时分身执行端已变化")
            # 回调可能因主动停止或关窗而撤掉原通道。不可把同批余下消息交给新的分身。
            active_bus=exchanging=self.bus
            rows=self._exchange(active_bus)
            exchanging=None
            for topic,value in rows:
                self._receive(topic,value)
                if self.bus is not active_bus:
                    return
        except Exception as exc:
            self._resync(exc,exchange=exchanging)
            return
        if active_bus.yield_to_ui:
            # 余额已交给本次界面刷新。让下一轮先读取可能同时到达的等待、停止或任务终态。
            return
        # 等本人确认时照常收取在途结果，不得提交新任务或同时弹出授权窗。
        if self.logout.active:
            return
        # 先收新消息。新余额、重连、切任务已作废旧计划，避免迟到的旧号覆盖当前读数。
        if self.balance_retry:
            due,number,tag,profile,day,live,dashboard,bus,serial,stop=self.balance_retry
            if (not self.synced or self.bus is not bus or self.serial!=serial or self.leaving or app.closing
                    or app.stop is not stop or stop.is_set() or profile!=app.editor.profile.get()
                    or day!=ec.day(int(time.time()))):
                self.balance_retry=None
            elif now>=due:
                self.balance_retry=None
                with self._displaying("balance_retry"):
                    self._balance(tag,live,number=number,day=day,dashboard=dashboard)
        self._dispatch()
        if self.pending_version and not self.command and not self.leaving:
            # 先让主循环登记下一轮收发，再展示人工确认。确认回调重新绑定原连接和版本。
            digest,self.pending_version=self.pending_version,None
            with self._displaying("version_prompt"):
                app.root.after_idle(self._confirm,self.bus,digest,app.confirmation_scope())
