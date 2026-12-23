"""主桌面的阿芙。两端共用分身内唯一执行器，主页可提交一次明确选择，也可接回已在执行的任务。"""
from dataclasses import replace
import re
import threading
import tkinter as tk
from tkinter import filedialog,messagebox

import desktop
from devtools import desk_bus,desk_game,desk_link as link,desk_order as order,desk_theme as theme
from devtools import desk_signout,energy_clock as ec,safety,session_guard


class Host:
    """管理一个查看器、一条本机任务通道和一个待确认请求。未拿到终态时不会自动再发。"""

    def __init__(self,panel):
        """记录本次打开的状态，不从磁盘恢复后台开关、任务授权或故障前的请求。"""
        self.panel=panel
        self.app=panel.app
        self.selected=False
        self.bus=self.command=None
        self.sent=self.joining=self.veto=self.parked=False
        # 接单、显示已同步、待同步、关闭主页四种状态独立，任何一个都不能代替实际的执行许可。
        self.accepted=self.synced=self.syncing=self.leaving=False
        self.retry_at=self.retries=self.leave_started=0
        # 收到停止后只等本次回执。即使又看见已连接的桌面，也不恢复上一次任务。
        self.draining=self.stopped=False
        self.withdrawal=None
        # 只保留本次接入的简短停止来源。下一次明确启动时清空，不拿旧回执解释新任务。
        self.stop_source=""
        # 已知的异常收尾不能因查看器进程退出而变成可直接注销。新一轮正常释放后再解锁。
        self.release_unclear=False
        self.sample_behind=None
        self.park_start=None
        # 只对本次请求的同类显示缺项提示一次，以免重复警告盖住真正的终态。
        self.missing=set()
        self.inspected=None
        self.since=0
        self.tools=self.scheduled=False
        self.waiting=""
        self.state=""
        self.detail=""
        self.pending_version=self.digest=None
        self.last_title=""
        self.controls=None
        self.last_seen=False
        self.note=None
        self.view_turn=0  # 每次查看、置底和主动关窗都会使上一轮未完成的焦点回读过期。
        self.serial=0  # 分身最后一次主动开单的序号，只用于拒绝从旧界面提交的请求。
        self.local_order=False
        self.finishing=False
        self.logout=desk_signout.SignOut(self)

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
        self.settings_button=theme.action(row,"分身设置",lambda:self.app.select_page("tools"),style="Plain",pad=(6,5))
        self.mode_label.pack(side="left")
        self.fore=theme.action(row,"前台",lambda:self.choose(False),pad=(13,5))
        self.back=theme.action(row,"后台",lambda:self.choose(True),pad=(13,5))
        self.back.pack(side="right")
        self.fore.pack(side="right",padx=(0,4))
        self.controls=tk.Frame(group,bg=theme.PAPER)
        self.play=theme.action(self.controls,"启动游戏",lambda:self.start("open"),style="Primary",pad=(7,6))
        self.play.pack(side="left",expand=True,fill="x")
        self.view=theme.action(self.controls,"查看分身",self.show_viewer,pad=(6,6))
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
                      self.running or self.syncing or self.leaving or self.tools or self.waiting or self.veto or self.draining or self.logout.active or
                      getattr(app,"tools",None) and app.tools.live is not None)
        for button,on in ((self.fore,not self.selected),(self.back,self.selected)):
            button.configure(style=("Primary" if on else "Soft")+".TButton",
                             state="disabled" if disabled else "normal")
        if not self.selected:
            self.settings_button.pack_forget()
            if not self.mode_label.winfo_manager():
                self.mode_label.pack(side="left")
            self.controls.pack_forget()
            self.note.pack_forget()
            return
        self.mode_label.pack_forget()
        if not self.settings_button.winfo_manager():
            self.settings_button.pack(side="left")
        if not self.controls.winfo_manager():
            self.controls.pack(fill="x",pady=(7,0))
            self.note.pack(fill="x",pady=(5,0))
        self.play.configure(state="disabled" if disabled else "normal",
                            text="核实游戏" if self.last_seen else "启动游戏")
        # 同一个位置切换打开和查看，不增加一排按钮。已接入时，运行中也可查看原桌面。
        linked=self.panel.viewer is not None
        self.view.configure(text="查看分身" if linked else "打开分身",
                            state="disabled" if self.logout.active or (not linked and disabled) else "normal")
        if not self.view.winfo_manager():
            self.view.pack(side="left",padx=(5,0))
        self.note.configure(text=self.detail or "直接运行任务即可自动准备分身和游戏。")

    def brief(self,headline,note="",*,bad=False):
        """同步简短页眉、右栏和工具页。只用固定状态词作标题，运行记录不写进系统标题。"""
        self.state,self.detail=headline,note
        if self.selected:
            self.app.window.configure(text="●  后台 · "+headline,fg=theme.RED if bad else theme.DIM)
            self.app.root.title(self.last_title+"  ·  后台 · "+headline)
        self.panel._say(note or headline,bad)
        if self.note is not None:
            self.note.configure(text=note or headline,fg=theme.RED if bad else theme.DIM)

    def choose(self,background):
        """只切换下一次任务的目标，后台不默认为本人授权开游戏。切回前台必须先安全断开查看器。"""
        app=self.app
        if self.logout.active or self.syncing or self.leaving:
            return False
        if self.selected==background:
            return True
        if (self.running or self.tools or self.waiting or self.veto or self.draining or app.busy or app.pending or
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
                    or self.running or self.tools or self.waiting or self.logout.active or self.draining or self.leaving
                    or self.syncing or self.veto or self.release_unclear or view.state(link.UNSAFE) or view.state(link.REPORT)
                    or view.state(link.BUSY) or online!=view.state(link.JOINING) or online!=(self.bus is not None)
                    or online and (not self.synced or not self.bus.online or not self.bus.salt)):
                app.log("分身有新任务或连接状态变化，已保留原桌面。",True)
                return False
            view.state(link.SWITCH_DENIED)
            if not self.panel.signal(link.SWITCH_FRONT):
                return False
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
        if action in ("--background","--resume-background"):
            self.app.root.after_idle(lambda:self.start("open",reuse=action=="--resume-background"))
        elif action=="--resume-inspect":
            self.app.root.after_idle(lambda:self.start("inspect",reuse=True))

    def request_leave(self):
        """关主页只交还显示连接。发单与关窗重叠时等待接单，用户仍可直接按停止。"""
        self.view_turn+=1
        if not self.leaving:
            self.leaving=True
            self.leave_started=order.desk_lease._ticks()
            if self.command and not self.accepted:
                self.brief("等待接单","分身接单后主页自动关闭。要撤销任务，请点停止。")
            elif self.logout.active or self.draining:
                self.brief("等待收尾","操作已提交，收到原来的系统回执后关闭主页。")
            self.app.refresh()

    def may_leave(self):
        """只在没有待交付命令或已取得接单证明时退出。实际停止、断开和注销仍等待原回执。"""
        if not self.leaving or self.logout.active or self.veto or self.draining:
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
        if self.bus:
            self.bus.close()
            self.bus=None
        self.inspected=self.pending_version=self.digest=None

    def _resync(self,exc):
        """订单管道短暂失联时重新核实原执行端。已排入管道的命令永不补发，不影响分身正在做的事。"""
        self.detach()
        self.synced=False
        self.syncing=True
        self.sample_behind=None
        self.since=0
        self.retries+=1
        # 前几次按一次、两次、四次联络周期错开，随后每 2.4 秒复核一次，避免死循环和刷屏。
        self.retry_at=order.desk_lease._ticks()+desk_bus.PING_MS*(1<<min(self.retries-1,3))
        if self.retries in (1,4):
            message="正在重新读取原分身状态，不会再次下发任务。"
            if self.retries==4:
                message="进度连接尚未恢复。可查看分身画面，或点停止。"
            self.brief("同步中",message,bad=self.retries==4)
            # 子端主动停止时，进度连接常比释放回执早关闭一帧。短暂变化只在页眉显示，连续失败才记入日志。
            if self.retries==4:
                self.app.log(message+"（"+type(exc).__name__+"）",True)
            self.app.refresh()

    def _restore(self,packet,*,announced=False):
        """重连和分身主动开始共用一份现状。仅重建显示，绝不还原能提交的任务或批准对象。"""
        data=order.read_state(packet)
        app=self.app
        kind,stamp=data["kind"],data["tick"]
        if announced:
            order.require(data["local"] and data["serial"]==self.serial+1)
        changed=data["serial"]!=self.serial
        self.serial=data["serial"]
        self.local_order=data["local"]
        result=data["result"]
        pending=self.command
        previous=("scheduled",0) if self.scheduled else (
            (pending["kind"],pending["tick"]) if pending and self.sent else None)
        self.last_seen=data["game"]
        self.inspected=self.pending_version=self.digest=None
        self.synced=True
        self.syncing=False
        self.retry_at=self.retries=0
        self.missing.clear()
        if data["estate"]:
            app.estate_sent.set()
        if kind:
            # 新主页只能观察正在执行的这一单。即使恰好有待发草稿，也不能再排一份到后面。
            if changed or previous!=(kind,stamp):
                # 新主页没有原计划参数。先清空旧的只读项目，待分身报告这一单的真实进度。
                app.editor.live_item=None
                app.editor.phase=0
                if pending and not self.accepted:
                    app.log("分身已先开始任务，主页这次选择不会随后重复执行。",True)
                    app.editor.launching=False
                app.pending.clear()
                app.stop=threading.Event()
                app._last_run_activity=None
                app._had_skips=False
                app._tucked=False
                self.sample_behind=self.park_start=None
                self.stop_source=""
                self.stopped=False
            self.scheduled=kind=="scheduled"
            self.command=None if self.scheduled else {"kind":kind,"tick":stamp}
            self.sent=not self.scheduled
            self.accepted=True
            app.active=data["key"] or "desk_"+kind
            app.busy=True
            app._scheduled_run=self.scheduled
            self.panel.viewer.running(True)
            name=order.tasks.task(data["key"]).name if data["key"] else "核实游戏" if kind=="open" else "准备游戏"
            source="分身开始" if announced else "已接回"
            self.brief("运行中",source+" · "+name+"。关闭主页后任务继续。")
            app.status.configure(text="后台运行中 · "+name,fg=theme.ROSE)
            if self.scheduled:
                app.editor.progress(1)
        elif previous:
            # 同一主页失联期间可能正好结束。只认编号与种类同时相符的原回执，其他结果不作成功证明。
            if not changed and result and (result[1],result[0])==previous:
                self.brief("已收到结果",result[3][:95],bad=not result[2])
                self._end(*result[2:])
            else:
                self.brief("已接回","原分身当前空闲，上一单没有匹配的结果。",bad=True)
                self._end(False,"没有对应的任务回执，未重发。",False)
        elif not pending:
            self.panel.viewer.running(False)
            if result:
                self.brief("上次已完成" if result[2] else "上次未完成",result[3][:95],bad=not result[2])
                app.status.configure(text="上次已完成" if result[2] else "上次未完成，请查看记录",
                                     fg=theme.ROSE if result[2] else theme.RED)
            else:
                self.brief("分身已连接","两边都可以开始和停止，进度会同步到这里。")
                app.status.configure(text="分身已就绪",fg=theme.ROSE)
        self._display("tools",data["tools"])
        self._display("waiting",data["wait"])
        app.refresh()

    def close_game(self,*,explicit=False):
        """工具页确认一次普通关窗。管理员快捷入口另需在专用实例中先核对原窗口，不能指定进程或路径。"""
        original=self.inspected
        if (not original or not original[2] or self.running or not self.bus or not self.bus.online or
                not self.panel.free() or self.tools or self.waiting):
            self.brief("请先核对","请在空闲时点「核对分身窗口」，并让原游戏留在分身前台。",bad=True)
            return
        if (explicit or messagebox.askokcancel("关闭分身游戏",
                "只向刚核对的分身游戏发送一次正常关闭请求，保留分身桌面。确认已保存进度？",
                parent=self.app.root,default="cancel")) and self.inspected is original:
            self.start("close")

    def login(self):
        """设置只影响下一次本机分身连接。任何情况下都不把密码交给任务线程。"""
        if not self.panel.free() or self.tools or self.waiting:
            return
        try:
            link.login_options()
            text="在「阿芙 · 分身自动登录」左下角点保存密码。已保存时可更新或删除，只影响下次连接。"
            self.panel._say(text)
            if self.selected and self.note is not None:
                self.detail=text
                self.note.configure(text=text,fg=theme.DIM)
        except (OSError,RuntimeError,desktop.pywintypes.error):
            self.panel._say("请用管理员权限从完整候选包打开登录设置。",True)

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
            except (OSError,RuntimeError,desktop.pywintypes.error):
                result=False
            if result is not False:
                return
            # 第一次回读容许异步激活，约 200 毫秒时仅在原主页仍在前台时补一次，最后只看结果。
            if index<3:
                root.after((70,135,260)[index],raise_once,index+1)
            else:
                self.app.log("分身窗口未到前台。可从任务栏打开「后台桌面」，原任务不受影响。",True)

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
        self.joining=boot
        self.stopped=self.draining=False
        self.parked=False
        self.since=0
        self.brief("正在连接","正在准备本机分身。系统首次启用或验证时请本人确认。")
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
        except (ValueError,RuntimeError,OSError):
            self.panel._say("请核对固定盘中的官方入口和游戏目录，保留原选择。",True)

    def start(self,kind,detail=None,*,reuse=False):
        """锁存一次操作，保留主界面确认过的配置。连接中只保留这一份，绝不排队追加操作。"""
        app=self.app
        if not self.choose(True) or self.running or app.busy or app.closing or self.veto or app.offline or self.draining:
            return False
        if self.panel.viewer and self._receipt(self.panel.viewer) is not None:
            # 本次点击与上一轮停止回执重叠，停止优先。不能把旧许可换成新的启动动作。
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
                app._last_run_activity=None
                app._had_skips=False
                app._scheduled_run=False
                app._tucked=False
            else:
                app.active="desk_"+kind
            app.stop=threading.Event()
            self.command=order.request(kind,detail,(self.panel.chosen,self.panel.folder))
            app.editor.live_item=None
            app.editor.phase=0
            self.local_order=False
            self.missing.clear()
            self.sent=self.accepted=False
            self.stopped=self.joining=False
            self.stop_source=""
            self.sample_behind=None
            self.park_start=None
            self.since=0
            app.busy=True
            self.connect(True,reuse)
            self.panel.viewer.running(True)
            self.brief("准备中","正在接入本次分身，任务只会交给这个桌面。")
            app.status.configure(text="后台准备中",fg=theme.ROSE)
            app.refresh()
            return True
        except Exception as exc:
            self.failure(exc)
            return False

    def job(self,key,plan,settings,trial,style,recover,long,finish_stuck,authorized_day):
        """在公用确认入口之后调用。仅界面端持有草稿，传输的是当前确认的不可变快照。"""
        try:
            data=order.freeze(self.app,key,plan,settings,trial,style,recover,long,finish_stuck,authorized_day)
            if not self.start("job",data):
                self.app.pending.clear()
        except (ValueError,TypeError,KeyError) as exc:
            self.app.pending.clear()
            self.app.log(str(exc) if isinstance(exc,ValueError) else "后台参数无法核实，未启动。",True)
            self.app.refresh()

    def _park_ready(self,view):
        """异步等本次置底证明。没有证明只影响展示，不用旧帧作证，也不撤销整个任务。"""
        if self.sample_behind is False:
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
        self.sample_behind=False
        self.app.log("未确认置底，将继续核对分身内的游戏。")
        return True

    def _dispatch(self):
        """只有本次查看器验证过的进程可收到任务。队列取出后不可重发，超时须重新点击。"""
        bus=self.bus
        if not self.command or self.sent or not bus or not bus.salt or not self.synced:
            return
        if self.app.stop.is_set() or self.app.closing or self.veto:
            raise RuntimeError("已撤销本次启动")
        view=self.panel.viewer
        if not view or not view.state(link.ONLINE) or view.state(link.REPORT):
            return
        kind=self.command["kind"]
        if kind in ("open","proof","job") and not self._park_ready(view):
            return
        if kind=="tools" and not view.state(link.PARKED) and self.sample_behind is not False:
            self.action(link.BACK)
        elif kind=="panel":
            self.action(link.SHOW)
        # 再查游戏日与有效期，只有实际交付时才冻结发送副本。
        data=order.outgoing(self.command,bus.salt)
        # 序号仅表示点运行时已经看见的分身现场。分身先开单时，即使刚好同毫秒也不接受旧选择。
        bus.send("request",[self.serial,data])
        self.sent=True
        if data["kind"]=="close":
            self.brief("正在关闭游戏","正在核对原窗口并等待游戏正常退出，可能需要几十秒。只发一次关闭请求。")
        else:
            self.brief("等待接单","正在等分身确认收到本次任务。")

    def failure(self,exc):
        """区分尚未发出的请求和通信中断。失联只恢复显示，绝不补发旧任务或因主页报错停止已接单任务。"""
        if self.panel.viewer and not self.draining and not self.veto and (
                self.sent or self.scheduled or self.syncing or self.synced and not self.command):
            self._resync(exc)
            return
        self.logout.cancel()
        text=str(exc) if isinstance(exc,(RuntimeError,ValueError)) else "后台连接失败，请检查两端权限与组件。"
        if isinstance(exc,TimeoutError):
            text="分身任务通道超时，已撤销本次请求。"
            if self.bus and str(exc).startswith("任务通道连续"):
                text+=str(exc)
            self.app.log(text,True)
        if isinstance(exc,OSError) and getattr(exc,"winerror",None):
            text+=" Windows 错误 "+str(exc.winerror)+"。"
        self.brief("需要查看",text[:110],bad=True)
        if not self.running:
            self.app.log(text,True)
        # 查看器仅知道主端撤销。首因留在本机，标题限固定短语，原始说明只在运行记录显示。
        if isinstance(exc,TimeoutError):
            cause="分身任务通道超时"
        elif "超时或已换游戏日" in text:
            cause="后台请求已过期"
        elif isinstance(exc,ValueError):
            cause="分身请求或回执未核实"
        elif isinstance(exc,OSError):
            cause="分身通信中断"
        elif "没有接入" in text or "未收到分身程序" in text:
            cause="分身执行端未接入"
        else:
            cause="主端撤销请求"
        # 本地草稿或显示失败不能跨桌面取消分身已有的排程、战斗或独立工具。
        if self.panel.viewer and self.bus and self.synced and self.command and not self.sent:
            self.app.pending.clear()
            self._end(False,text,False)
            return
        self.abandon(text,cause=cause)

    def abandon(self,text,*,signal=True,unsafe=False,cause="主端撤销请求"):
        """清空未发送的任务和工具开关，取消已发出的动作并等待查看器的独立释放回执。"""
        app=self.app
        had=self.command is not None or self.scheduled
        if signal and self.panel.viewer and (self.bus or self.joining or had):
            self.draining=True
            self.withdrawal=self.withdrawal or cause
            self.panel.signal(link.ABORT)
        self.reset()
        app.pending.clear()
        app.tools.cancel()
        if had:
            self._end(False,text,unsafe)

    def _receipt(self,view,*,exiting=False,failed=False):
        """接收第一项停机原因。无回执返回空，已有回执返回是否还需核实收尾。"""
        report=view.receipt()
        if report is None:
            if not exiting:
                return None
            # 已交出许可而进程没有任何终态时，不能把退出码为零当成键鼠已松开的证据。
            missing=(self.sent or self.scheduled or self.draining or self.bus is not None or
                     view.state(link.JOINING) or view.state(link.ONLINE) or view.state(link.BUSY))
            if not failed and not missing:
                return None
            report=("查看连接已结束","未收到完整收尾，请核对执行端和按键。",True)
        reason,release,unsafe=report
        if failed and not unsafe:
            release="查看器异常退出或临时记录清理未确认，请核对本轮收尾。"
            unsafe=True
        if reason=="连接未完成" and self.withdrawal:
            reason=self.withdrawal
        self.withdrawal=None
        self.stop_source=reason
        self.release_unclear=unsafe
        text=reason+"。"+release
        had=self.running
        self.stopped=True
        self.draining=False
        self.abandon(text,signal=False,unsafe=unsafe)
        if not had:
            self.app.log(text,unsafe)
        if unsafe:
            # 子端已经立刻撤销许可，主端从查看器的独立回执告警，不等任务通道补送末条消息。
            self.app.status.configure(text="收尾未确认，请检查键鼠和启动记录",fg=theme.RED)
        elif not had:
            self.app.status.configure(text="分身已停止 · "+reason,fg=theme.RED)
        # 仅在执行端已松键后显示如何重新开始，不把正常的界面操作解释为停止。
        tip=""
        if not unsafe and not exiting and reason in ("分身 F9","主页停止"):
            tip=" 需要接回时，在主界面选好任务再点运行。"
        self.brief("已停止","上次接入已结束 · "+text+" 旧任务不会重开。"+tip,bad=unsafe)
        self.app.root.title(self.last_title+"  ·  上次接入结束 · "+text)
        self.app.refresh()
        return unsafe

    def reset(self):
        """关闭本次通信。不关闭游戏，不持有上次的确认、工具状态或自动排程。"""
        self.detach()
        self.synced=self.syncing=self.accepted=False
        self.serial=0
        self.local_order=False
        self.retries=self.retry_at=0
        self.last_seen=False
        self.parked=False
        self.sample_behind=None
        self.park_start=None
        self.joining=False
        self.since=0
        self.tools=False
        if self.waiting:
            self._show_wait("",False)
        self.digest=self.pending_version=None
        self.inspected=None

    def _end(self,ok,text,warning):
        """把任务结果交给主界面原有的收尾路径。启动游戏、工具和版本操作不伪装成日常完成。"""
        app=self.app
        task=self.scheduled or self.command and self.command["kind"]=="job"
        self.command=None
        self.sent=self.accepted=self.scheduled=self.joining=False
        self.local_order=False
        if self.panel.viewer:
            self.panel.viewer.running(False)
        if task:
            self.finishing=True
            app.messages.put(("release_warning" if warning else "ok" if ok else "error",text))
        else:
            app.busy=False
            app.active=None
            if not ok:
                app.tools.cancel()
            app.status.configure(text="后台就绪" if ok else "请查看运行记录",fg=theme.ROSE if ok else theme.RED)
            app.log(text,not ok)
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
                line=f"分身 {self.bus.session} 正在执行，关闭主页后继续。"
                if line!=self.detail:
                    self.brief("运行中",line)
            elif topic=="roster":
                result=order.roster(value)
            elif topic=="phase":
                order.require(type(value) is int and 0<=value<=5)
                result=value
            else:
                result=order.meter(value)
        except (ValueError,TypeError):
            # 仅包围显示解码。身份、版本、指令、松键和结算回执均不得从这里绕过校验。
            name={"roster":"搭档","phase":"进度","progress":"运行阶段","activity":"活跃","activity_result":"最终足迹"}[topic]
            if topic not in self.missing:
                self.missing.add(topic)
                self.app.log("暂时无法显示"+name+"，请以实际核账记录为准。",True)
            if topic in ("phase","progress"):
                return
            result=("",)*4 if topic=="roster" else None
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
        elif not self.app.busy and self.app.status.cget("text") in ("后台等待中","有跳过 · 后台等待中"):
            self.app.status.configure(text="已取消等待",fg=theme.DIM)
            if self.state=="等待中":
                self.brief("已取消等待","如需重新安排，请确认今日计划。")

    def _display(self,topic,value):
        """接收只用于展示的结构化回执。不把进程号当窗口句柄，不从日志文字推断任务结果。"""
        app=self.app
        if topic in ("line","history"):
            # 此字段只负责界面日志，不能因一条出错的摘要撤销一整组已经执行的任务。
            if (type(value) not in (list,tuple) or len(value)!=3 or type(value[0]) is not str
                    or len(value[0])>900 or type(value[1]) is not bool or type(value[2]) is not str
                    or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]",value[2])):
                if topic not in self.missing:
                    self.missing.add(topic)
                    app.log("有一条后台日志无法显示，仍在等待任务回执。",True)
                return
            line,bad,stamp=value
            # 仅对重连补发的最近八行去重。同一秒发生的现场日志仍然按收到的先后逐条展示。
            if topic=="history" and (stamp,line,bad) in tuple(app.history)[-8:]:
                return
            app.log(line,bad,stamp=stamp)
        elif topic=="item":
            # 只接受已接单的同一联动。错号或显示信息损坏都不能引发新任务或让现有任务停下。
            if (self.accepted and self.command and self.command["kind"]=="job" and app.active=="sequence"
                    and type(value) is list and len(value)==2 and type(value[0]) is int
                    and value[0]==self.command["tick"]):
                app.editor.show_item(value[1])
        elif topic=="sample":
            # 这里只显示同一单实际报告的组号。过期或缺损的展示消息不触发重试、不停止游戏。
            if (not self.sent or not self.command or self.command["kind"] not in ("open","proof")
                    or type(value) is not list or len(value)!=2 or type(value[0]) is not int
                    or value[0]!=self.command["tick"] or type(value[1]) is not int
                    or not 1<=value[1]<=desk_game.SAMPLE_COUNT):
                return
            title=desk_game.sample_title(value[1])
            self.brief("画面核实中",f"分身 {self.bus.session} 正在核实，关闭主页后继续。")
            app.status.configure(text=title,fg=theme.ROSE)
        elif topic=="game":
            order.require(value in (None,[1920,1080]))
            self.last_seen=value is not None
            if self.last_seen:
                self.brief("1920 × 1080","已核实分身里的游戏窗口。")
        elif topic=="inspected":
            width,height,focus=value
            order.require(self.command and self.command["kind"]=="inspect" and
                          all(type(n) is int and 0<n<=32768 for n in (width,height)) and type(focus) is bool)
            self.inspected=(width,height,focus)
        elif topic=="absent":
            self.last_seen=False
            self.inspected=None
            if value is False:
                self.brief("原游戏已退出","下次运行会重新核对游戏。")
            else:
                self.brief("窗口待核实","游戏进程仍在，窗口或权限已变化。请核对分身窗口。" if value is True
                           else "暂时无法核对游戏窗口，未确认退出。",bad=True)
        elif topic=="balance":
            try:
                order.require(type(value) in (list,tuple) and len(value)==2)
                tag,reading=value
                key=order.local_slot(tag,self.bus.salt)
                order.require(key is not None or reading is None)
                live=ec.Reading(**order.schema(reading,ec.Reading)) if reading is not None else None
                app.editor.sync(key,reading=live)
            except (ValueError,TypeError,OSError):
                app.editor.sync(None)
                app.log("未匹配到本次账号读数，旧数据已从界面撤下。",True)
        elif topic in ("activity","activity_result","phase","roster","progress"):
            self._reading(topic,value)
        elif topic=="tools":
            order.require(type(value) is list and len(value)==4 and all(type(x) is bool for x in value))
            live,story,battle,in_task=value
            self.tools=live
            if self.command is None or self.sent:
                app.tools.story.set(story)
                app.tools.battle.set(battle)
                app.tools.in_task.set(in_task)
                app.tools.auto()
            app.refresh()
        elif topic=="estate" and value is True:
            app.estate_sent.set()
        elif topic=="waiting":
            order.require(type(value) is list and len(value)==2 and type(value[0]) is str and
                          len(value[0])<=400 and type(value[1]) is bool and (value[0] or not value[1]))
            self._show_wait(*value)
            app.refresh()
        elif topic in ("version","approved"):
            order.require(type(value) is str and safety.DIGEST.fullmatch(value))
            if topic=="version":
                self.pending_version=value
            else:
                order.require(self.digest==value and self.command and self.command["kind"]=="approve")
                app.privacy._store(replace(app.privacy.saved,approved=value))
                self.digest=None
        else:
            raise ValueError("分身返回了未知状态")

    def _receive(self,topic,value):
        """握手、请求编号和结果逐一对应。没有接入证明或编号相符的终态时不接受成功回执。"""
        if topic=="hello":
            order.require(self.bus.salt is None and type(value) is str and len(value)==32)
            self.bus.salt=value
            self.joining=True
            self.syncing=True
            self.app.refresh()
        elif self.bus.salt is None:
            raise ValueError("分身接入顺序不符")
        elif topic=="state" and not self.synced:
            self._restore(value)
        elif not self.synced:
            raise ValueError("尚未核实分身运行状态")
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
            self.brief("已接单","关掉主页后分身继续。要停止，请在分身按 F9 或点主页停止。")
            self.app.log("分身 "+str(self.bus.session)+" 已接单，关闭主页不会停止任务。")
        elif topic=="finish":
            stamp,ok,text,warning,estate=value
            order.require(type(stamp) is int and ((self.scheduled and stamp==0) or
                          self.command and self.sent and stamp==self.command["tick"]))
            order.require(type(text) is str and all(type(x) is bool for x in (ok,warning,estate)))
            if estate:
                self.app.estate_sent.set()
            measured=(not self.local_order and self.command and self.command["kind"] in ("open","proof")
                      and text.startswith("1920×1080"))
            if measured:
                # 从已核实窗口开始，到采样结束期间，查看器置底回执需要保持为真。手动查看后不补记。
                verified=(self.sample_behind is True and self.panel.viewer.state(link.PARKED)
                          and self.panel.viewer.state(link.PARK_RUN))
                text=("置底期间 " if verified else
                      "未确认全程置底 · " if self.command["kind"]=="proof" else "画面核实 · ")+text
            self.brief("游戏已连接" if ok and self.last_seen else "已接入" if ok else "需要查看",text[:95],bad=not ok)
            if not ok and self.last_seen and self.command and self.command["kind"] in ("open","proof"):
                self.brief("画面待核实",text[:95],bad=True)
            if measured:
                self.app.root.title(self.last_title+"  ·  "+text)
            elif self.command and self.command["kind"]=="inspect" and self.inspected:
                width,height,focus=self.inspected
                self.brief("已核实窗口",text)
                self.app.root.title(self.last_title+f"  ·  分身游戏 {width}×{height}  ·  "+("前台" if focus else "未在前台"))
            elif self.command and self.command["kind"]=="close":
                self.brief("游戏已关闭" if ok else "关闭未确认",text,bad=not ok)
            self._end(ok,text,warning)
        else:
            self._display(topic,value)

    def _confirm(self,selected,digest):
        """版本更换仍由本人在主端确认，新授权生效前子端还要核对原进程、窗口和文件。"""
        ui=self.app
        if (self.bus is not selected or not self.bus or self.running or ui.closing or self.leaving
                or ui.stop.is_set() or not ui.privacy.ready()):
            return
        if digest==ui.privacy.saved.approved:
            ui.log("已确认分身内客户端与本机保存的版本一致。")
            return
        text=("已定位分身内的白银之城，程序指纹前 12 位为 "+digest[:12].upper()+
              "。\n请确认来源可信、界面适配。确认不会开始任务，资源保护保持原值。")
        if (messagebox.askokcancel("确认分身游戏版本",text,parent=ui.root,default="cancel")
                and self.bus is selected and not ui.stop.is_set() and ui.privacy.ready()):
            self.digest=digest
            self.start("approve",digest)

    def poll(self):
        """主循环按真实接入状态推进一次。首次准备、已有空分身和已有执行端使用同一条派发路径。"""
        app=self.app
        button=link.requested()
        if button=="exit":
            app.close()
            return
        if button=="stop" and (self.panel.viewer or self.logout.active):
            app.stop_all()
            return
        # 查看器只有请求确认的权限。每次读取即复位，重复点击和同时发来的启动请求不排队。
        view=self.panel.viewer
        ask=view is not None and view.state(link.ASK_LOGOFF)
        if self.logout.active:
            button=None
            if self.logout.poll():
                return
        elif ask and not app.closing and not self.leaving:
            button=None
            self.logout.ask()
        if button in ("view","park") and self.panel.viewer:
            self.action(link.SHOW if button=="view" else link.BACK)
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
            unsafe=view.state(link.UNSAFE) or view.process.returncode!=0
            self.panel.viewer=None
            try:
                reported=self._receipt(view,exiting=True,failed=unsafe)
                unsafe=unsafe or reported is True
            finally:
                view.dispose()
            if reported is None:
                self.draining=False
                self.abandon("查看连接已结束，未重放任务。",signal=False,unsafe=unsafe)
            if self.veto and not unsafe:
                self.veto=False
                self.choose(False)
            else:
                self.veto=False
                if reported is None:
                    self.brief("检查收尾" if unsafe else "已断开","请核对松键和临时记录。" if unsafe else "子桌面仍保留，旧任务不会恢复。",bad=unsafe)
            app.refresh()
            return
        if self.veto and view.state(link.SWITCH_DENIED):
            self.veto=False
            self.brief("保留后台","分身正在工作或切换中，未断开当前任务。")
            app.refresh()
        if app.closing or self.veto:
            return
        if self._receipt(view) is not None:
            return
        if self.draining:
            return
        # 本次终态由主消息循环结清后才接下一单，避免旧的完成事件把新任务清成空闲。
        if self.finishing:
            if app.busy and not app.messages.empty():
                return
            self.finishing=False
        now=order.desk_lease._ticks()
        if self.command and not self.sent:
            try:
                order.current(self.command)
            except ValueError as exc:
                # 待发草稿过期只作废自身。不能中断原分身的长期计划，也不能让同步循环反复处理过期草稿。
                app.pending.clear()
                self.brief("未发送",str(exc),bad=True)
                self._end(False,str(exc),False)
                return
        online=view.state(link.ONLINE)
        joining=view.state(link.JOINING)
        if self.command and not online and not joining and view.state(link.LOGIN_PENDING):
            self.brief("等待登录","请在分身完成 Windows 验证。可在空闲时点「分身设置 → 自动登录」。")
        self.parked=view.state(link.PARKED)
        # FRAME 可能仍是上一单的已读标志。本轮只认本次握手到终态连续有效的证明。
        if self.sent and self.sample_behind is True and (not self.parked or not view.state(link.PARK_RUN)):
            self.sample_behind=False
        if view.state(link.UNSAFE):
            if self.command or self.bus or self.scheduled:
                self.abandon("本轮释放结果未确认，已撤销所有未发请求。",signal=False,unsafe=True)
            self.brief("检查收尾","请核对按键、分身窗口和临时启动记录。",bad=True)
            return
        if not online:
            if self.bus or self.sent:
                self.draining=True
                self.abandon("后台停止，正在等分身确认收尾。",signal=False)
                self.brief("正在停止","已撤销任务，正在等分身确认收尾。")
                app.refresh()
                return
            if self.syncing and not joining and not view.state(link.BUSY):
                self.syncing=False
                app.refresh()
            if joining:
                self.joining=True
            if self.command and (view.state(link.AVAILABLE) or view.state(link.RECONNECT)):
                if not self.joining:
                    self.joining=True
                    view.button(link.ATTACH)
                elif self.since and now-self.since>2200:
                    raise RuntimeError("执行端没有接入，请查看分身提示。")
                if not self.since:
                    self.since=now
            else:
                self.since=0
            if not self.command and view.state(link.LINKED) and not joining and not self.stopped:
                self.brief("桌面已就绪","主页可直接运行任务。要在分身操作，点查看器的「打开阿芙」。")
                self.joining=False
            return
        if now<self.retry_at:
            return
        try:
            if not self.bus:
                if not self.since:
                    self.since=now
                self.syncing=True
                self.bus=desk_bus.Pipe.join(view)
                if not self.bus:
                    if now-self.since>17500:
                        raise RuntimeError("尚未读到分身的任务通道。")
                    return
                self.since=0
            # 回调可能因主动停止或关窗而撤掉原通道。不可把同批余下消息交给新的分身。
            active_bus=self.bus
            for topic,value in active_bus.exchange():
                self._receive(topic,value)
                if self.bus is not active_bus:
                    return
        except (TimeoutError,OSError,RuntimeError,ValueError,TypeError,KeyError,desktop.pywintypes.error) as exc:
            self._resync(exc)
            return
        delay=active_bus.delay_notice()
        if delay:
            app.log(delay)
        if active_bus.yield_to_ui:
            # 余额已交给本次界面刷新。让下一轮先读取可能同时到达的等待、停止或任务终态。
            return
        # 等本人确认时照常收发心跳和已在途的结果，不得提交新任务或同时弹出授权窗。
        if self.logout.active:
            return
        self._dispatch()
        if self.pending_version and not self.command and not self.leaving:
            # 先让主循环登记下一轮收发，再展示人工确认。确认回调重新绑定原连接和版本。
            digest,self.pending_version=self.pending_version,None
            app.root.after_idle(self._confirm,self.bus,digest)
