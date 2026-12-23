"""分身内独立的阿芙。任务、排程、运行状态、看护和释放确认均留在同一子会话。"""
from collections import deque
from dataclasses import asdict
import threading
import time
import tkinter as tk

import desktop
from devtools import desk_bus,desk_game,desk_order as order,desk_theme as theme,energy_clock as ec,safety


class Worker:
    """两端共用此处的任务线程与事件循环。先接下的一单执行，第二份请求不排队、不重放。"""

    def __init__(self,panel):
        """绑定已通过本包核对的分身面板，实际管道只在界面和看护全部就绪后创建。"""
        self.panel=panel
        self.ui=panel.app
        self.bus=None
        self.request=None
        self.data=None
        self.started=0
        self.version=None
        self.close_target=None
        self.inquiry=None
        self.reply=None
        self.recent=None
        self.last_tools=None
        self.last_wait=None
        self.last_tick=-1
        # 只保留本次运行的内存摘要。八条已遮蔽身份的日志足够回看最近步骤，不积压画面和账号资料。
        self.history=deque(maxlen=8)
        self.last_result=self.progress=self.phase=self.item=None
        self.scheduled=False
        self.last_busy=None
        self.retry_at=0
        self.inquiry_bus=None
        self.local_visible=False
        self.local_event=None
        self.local_order=False
        self.serial=0  # 分身主动提交次数。用来识别另一边还没收到现场变化时提交的旧选择。
        self.progress_at=0
        self.last_contact=False

    def connected(self):
        """以实际握手结果判断主页是否在线，主页消失不影响分身执行。"""
        return bool(self.bus and self.bus.online and self.bus.peer==self.panel.lease.main_pid)

    def ready(self):
        """开始独立工作。主页尚未打开或短暂离线时不必有可写的显示管道。"""
        from devtools import desk_link
        self.local_event=desk_link.local_button()
        self._contact()

    def hide_local(self):
        """只收起分身里的界面，当前动作、工具和已经确认的排程都留在本桌面。"""
        self.local_visible=False
        self.ui._tucked=False
        self.ui.root.withdraw()

    def _window(self):
        """只消费一次明确的显示请求。主页打开、关闭或重新联络均不改变本地窗口和运行状态。"""
        lease=self.panel.lease
        requested=lease.reveal.is_set()
        if requested:
            lease.reveal.clear()
        if self.local_event and desktop.win32event.WaitForSingleObject(self.local_event,0)==0:
            requested=True
        if requested and not self.ui.closing and not self.panel.ending and not self._dialog():
            self.local_visible=True
            self.ui.root.deiconify()
            self.ui.root.lift()
            self.ui.refresh()
            # 首次从隐藏状态显示时，Tk 的外层窗口可能在空闲消息到达后才完成映射。
            # 只对本次明确点开的阿芙处理一次。主界面重连、心跳和普通刷新均不能抢焦点。
            self.ui.root.after_idle(self._reveal_window)

    def _frame(self):
        """返回这个 Tk 根窗口在本桌面上的实际外框，仅用于阿芙自己的显示和前台交接。"""
        inner=self.ui.root.winfo_id()
        return desktop.gui.GetParent(inner) or inner

    def _reveal_window(self):
        """处理本人刚按过的显示按钮。先请求正常激活，系统未授予焦点时仍把界面放在普通窗口最前。"""
        if (not self.local_visible or self.ui.closing or self.panel.ending or not self.panel.lease.alive()
                or not self.ui.root.winfo_viewable() or self._dialog()):
            return
        gui,wc=desktop.gui,desktop.wc
        try:
            frame=self._frame()
            if gui.IsIconic(frame) or not gui.IsWindowVisible(frame) or gui.GetForegroundWindow()==frame:
                return
            # 只有本会话的原窗口可以被激活。不合成按键或抢走系统弹窗，不更改系统焦点策略。
            from devtools import desk_link
            desk_link.request_foreground(frame)
            if gui.GetForegroundWindow()!=frame:
                # 查看器按钮位于主桌面，子会话可能仍将上次输入算给游戏。分两步仅改变本窗口的层序。
                # 不动位置、大小或输入焦点，同一回调内撤销临时置顶，切换应用后不再重复。
                flags=wc.SWP_NOMOVE|wc.SWP_NOSIZE|wc.SWP_NOACTIVATE|wc.SWP_NOOWNERZORDER
                try:
                    gui.SetWindowPos(frame,wc.HWND_TOPMOST,0,0,0,0,flags)
                finally:
                    gui.SetWindowPos(frame,wc.HWND_NOTOPMOST,0,0,0,0,flags)
        except (tk.TclError,OSError,desktop.pywintypes.error):
            # 显示失败不影响任务、输入看护和停止。仅告知本人可从任务栏取回窗口。
            self.line("分身阿芙已打开，若被遮挡请点分身任务栏的阿芙图标。",True)

    def _dialog(self):
        """仅判断本地是否正在确认。确认期间仍然收发进度和停止，不接受另一边插入新任务。"""
        if not self.local_visible:
            return False
        try:
            frame=self._frame()
            return bool(self.ui.root.grab_current()) or not desktop.gui.IsWindowEnabled(frame)
        except (KeyError,tk.TclError,desktop.pywintypes.error):
            return True

    def _tuck(self,*,handoff=True):
        """收起本地可见窗口。本人启动游戏或任务时，仅由占前台的阿芙把焦点交回同一分身的唯一游戏。"""
        if self.local_visible and self.ui.root.winfo_viewable() and not self._dialog():
            try:
                # 最小化之后前台可能交给桌面或其他应用。因此在仍持有焦点时做一次窗口归属核实。
                frame=self._frame()
                if handoff and desktop.gui.GetForegroundWindow()==frame and self.panel.lease.alive():
                    game=desktop.locate()
                    previous=self.panel.verified
                    if ((not previous or (game.pid,game.hwnd,game.size)==previous)
                            and game.size==desktop.SIZE and not desktop.input_mismatch(game)
                            and desktop.session_guard.unlocked() and self.panel.lease.alive()
                            and desktop.gui.GetForegroundWindow()==frame):
                        # 不发送鼠标或键盘。后续仍由原启动流程复核文件、权限、同一窗口和实际前台。
                        from devtools import desk_link
                        desk_link.request_foreground(game.hwnd)
            except (RuntimeError,OSError,desktop.pywintypes.error):
                # 冷启动时尚无游戏窗口，交还原启动流程判断，不能因为可选的前台交接失败而取消任务。
                pass
            self.ui.root.iconify()

    def open_local(self):
        """仅在本人打开的本地界面启动或核实原游戏，复用原安装位置、正式启动线程和同一看护。"""
        panel=self.panel
        if not self.local_visible or not panel.free() or self.request or self.inquiry:
            return
        locations=tuple(str(item) if item else None for item in (panel.chosen,panel.folder))
        command=order.request("open",locations=locations)
        try:
            self.receive(command,local=True)
        except (RuntimeError,ValueError,OSError,KeyError,TypeError,AttributeError) as exc:
            text=str(exc) if isinstance(exc,(RuntimeError,ValueError)) else "未能核实当前游戏位置"
            panel._say(text,True)
            if self.request is command:
                self.fail(text)

    def _drop(self):
        """只断开这一条订单连接。版本确认和关窗核对不能交给新主页，已接任务留在本端。"""
        bus,self.bus=self.bus,None
        if bus:
            bus.close()
        self.version=self.close_target=self.inquiry_bus=None
        self.retry_at=order.desk_lease._ticks()+300  # 一次业务联络周期后再监听，不连续争抢旧句柄。

    def send(self,topic,value):
        """已连接时发送显示消息。丢失主页只丢弃旧连接，执行线程、等待计划和独立停止通道不变。"""
        if self.bus and self.bus.online:
            try:
                self.bus.send(topic,value)
            except (RuntimeError,ValueError,TypeError,OSError):
                self._drop()

    @staticmethod
    def _redact(text,bad):
        """沿用主界面日志的隐私筛选。路径、账号标记和异常栈不得留在可接回的摘要中。"""
        value=str(text)
        if any(word in value for word in ("自动·",":\\","\\\\","Traceback (")):
            return "未完成，涉及账号或路径的详情已隐藏。" if bad else ""
        return value

    def line(self,text,bad=False,*,stamp=None):
        """记录实际发生时间，在线与重连使用同一条记录，时间仅供展示，不能用来决定重试。"""
        value=self._redact(text,bad)
        if value:
            item=[value[:900],bool(bad),stamp or time.strftime("%H:%M:%S")]
            self.history.append(item)
            self.send("line",item)

    def _tools(self):
        """返回本地工具运行态和三个开关，仅供显示，不改变勾选或启动任何工具。"""
        tools=self.ui.tools
        return (tools.live is not None and not tools.live.withdrawn,tools.story.get(),tools.battle.get(),
                tools.in_task.get())

    def _publish_busy(self):
        """将整单状态独立报给查看器，防止两段操作之间关闭原连接或注销仍有排程的桌面。"""
        app=self.ui
        busy=bool(self.request or self.scheduled or app.busy or app.waiting or app.watch or app.pending or
                  self.inquiry or self.panel.worker or app.tools.live)
        if self.last_busy!=busy:
            self.panel.lease.phase(0x5B if busy else 0x5C)
            self.last_busy=busy

    def _state(self):
        """生成只读现状。没有任务参数、按钮权限、登录资料、账号键或可执行的待办。"""
        kind=self.request["kind"] if self.request else "scheduled" if self.scheduled else ""
        key=self.data["key"] if kind=="job" else "daily_plan" if self.scheduled else ""
        waiting=self.ui.waiting
        self.last_wait=[waiting.description(),waiting.finish_stuck] if waiting else ["",False]
        self.last_tools=self._tools()
        self.estate_reported=self.ui.estate_sent.is_set()
        return dict(kind=kind,tick=self.started,key=key,tools=self.last_tools,wait=self.last_wait,
                    estate=self.estate_reported,game=bool(self.panel.verified),result=self.last_result,
                    serial=self.serial,local=self.local_order)

    def _announce_local(self):
        """在第一条日志和进度之前登记本端新任务。离线时只记现状，回来后由正常握手接回。"""
        self.serial+=1
        self.local_order=True
        self.version=self.close_target=None
        self._publish_busy()
        self.send("local",self._state())

    def _snapshot(self,bus):
        """每次握手先交代正在做哪一项，再按原顺序补齐最近的阶段和日志。"""
        packet=self._state()
        bus.send("state",packet)
        kind=packet["kind"]
        if kind in ("job","scheduled"):
            # 即使原始的开场记录已滚出最近八行，重开主界面也能独立接回本项序号与关卡。
            if packet["key"]=="sequence" and self.item is not None:
                bus.send("item",[self.started,self.item])
            if self.phase is not None:
                bus.send("phase",self.phase)
            if self.progress is not None:
                # 断开期间由同一单调时钟推进。只补显示秒数，不伪造新的识别结果或完成状态。
                from devtools import run_history
                elapsed=self.progress[3]+max(0,int(time.monotonic()-self.progress_at))
                bus.send("progress",(*self.progress[:3],min(elapsed,run_history.MAX_SECONDS)))
        elif kind in ("open","proof") and self.panel.worker and self.panel.sample_count:
            # 重新打开主页只读已实际检查的组数，不重开采样或重新计时。
            bus.send("sample",[self.started,self.panel.sample_count])
        for item in self.history:
            bus.send("history",item)

    def _contact(self):
        """按本帧已验证的主页进程非阻塞收发。中断后新建管道、随机标记和序号，旧消息一律不重放。"""
        lease=self.panel.lease
        try:
            if self.bus and (not lease.main_pid or self.bus.online and self.bus.peer!=lease.main_pid):
                self._drop()
            if not lease.main_pid or order.desk_lease._ticks()<self.retry_at:
                return
            if not self.bus:
                self.bus=desk_bus.Pipe.serve(lease)
            bus=self.bus
            if not bus.online:
                bus.accept()
                if not bus.online:
                    return
                self._snapshot(bus)
            for topic,envelope in bus.exchange():
                if self.bus is not bus or bus.peer!=lease.main_pid or topic!="request":
                    raise RuntimeError("分身请求来源已变化")
                # 只在执行器本地的同一轮消息循环裁决。即使两端同时按下或本地任务已结束，
                # 旧页面发来的命令也只能收到拒绝，不能排队、替换原任务或触发第二次消费。
                order.require(type(envelope) is list and len(envelope)==2)
                serial,command=envelope
                order.require(type(serial) is int and 0<=serial<=self.serial and type(command) is dict
                              and type(command.get("tick")) is int)
                if (serial!=self.serial or self._occupied() or self.ui.pending or self._dialog()
                        or command["tick"]<=self.last_tick):
                    self.send("declined",[serial,command["tick"]])
                    continue
                try:
                    self.receive(command)
                except (RuntimeError,ValueError,OSError,KeyError,TypeError,AttributeError) as exc:
                    # 只有已收下的这一单可以回报未启动。旧连接、重复请求或无效包不能取消原任务。
                    if not self.request or self.request is not command:
                        raise
                    self.fail(str(exc) if isinstance(exc,(RuntimeError,ValueError)) else "未能核实本轮后台参数")
            delay=bus.delay_notice()
            if delay:
                self.line(delay)
        except (OSError,RuntimeError,ValueError,TypeError,KeyError,AttributeError,desktop.pywintypes.error):
            self._drop()

    def notice(self,kind,value):
        """只发送当前界面所需的展示数据，不转发窗口句柄、截图、收据、账号键或长期等待对象。"""
        try:
            if kind=="sequence_item":
                # 没有主页时同样刷新本地阿芙。只转发本单已经通过目录校验的不可变显示值。
                if self.request and self.request["kind"]=="job" and self.data["key"]=="sequence":
                    self.item=tuple(value) if self.ui.editor.show_item(value) else None
                    self.send("item",[self.started,self.item])
                return
            if kind not in ("phase","progress") and not (self.bus and self.bus.online):
                return
            if kind in ("energy","dashboard","travel","case"):
                key=value if kind=="travel" else value[0]
                tag=order.slot_tag(key,self.bus.salt)
                raw=asdict(value[1]) if kind=="energy" and value[1] is not None else None
                self.send("balance",[tag,raw])
                if kind=="dashboard" and value[1] is not None:
                    self.send("activity",asdict(value[1]))
            elif kind in ("activity","activity_result"):
                self.send(kind,asdict(value) if value is not None else None)
            elif kind=="phase" and type(value) is int:
                self.phase=value
                self.send("phase",value)
            elif kind=="progress":
                # 复用本机进度条的四个只读值，画面、输入权和真实进程句柄始终留在子会话。
                packet=order.progress(value)
                self.progress=packet
                self.progress_at=time.monotonic()
                self.send("progress",packet)
            elif kind=="roster" and isinstance(value,(list,tuple)):
                self.send("roster",list(value))
        except (ValueError,TypeError,AttributeError,IndexError):
            self.line("一项读数暂时无法显示，下次刷新时再同步。",True)

    def fail(self,message):
        """撤销未执行的当前请求。出错后不再尝试冷启动，不恢复因错误而停止的工具。"""
        self.ui.tools.cancel()
        self.finish(False,message)

    def publish_wait(self):
        """先发送已确认的等待状态，避免主端先看见终态后又被上一轮的等待选项覆盖。"""
        waiting=self.ui.waiting
        # 不带账号或计划参数。关窗选项只供显示，不能由回传内容授予新的执行权限。
        status=[waiting.description(),waiting.finish_stuck] if waiting else ["",False]
        if status!=self.last_wait:
            self.send("waiting",status)
            self.last_wait=status

    def finish(self,ok,text,warning=False):
        """回传实际终态和等待摘要，随即释放本次任务参数，对繁忙时的重复投递不给新许可。"""
        self.publish_wait()
        kind=self.request["kind"] if self.request else "scheduled"
        summary=self._redact(text,not ok)[:1200] or ("任务已结束" if ok else "任务未完成")
        self.last_result=[self.started,kind,bool(ok),summary,bool(warning)]
        # 分身端也留下最后结果。主端从 finish 取得同一条结果，避免 line 再传一次或重复记账。
        stamp=time.strftime("%H:%M:%S")
        self.history.append([summary[:900],not ok,stamp])
        self.ui.log(summary,not ok,local_only=True,stamp=stamp)
        if kind in ("open","proof","panel"):
            self.panel._say(summary,not ok)
            self.ui.status.configure(text=summary if len(summary)<=80 else "核实结束，请查看运行记录",
                                     fg=theme.ROSE if ok else theme.RED)
        self.send("finish",[self.started,bool(ok),summary,bool(warning),self.ui.estate_sent.is_set()])
        self.started=0
        self.scheduled=False
        self.local_order=False
        self.item=None
        self.request=self.data=None

    def task_started(self,task,scheduled):
        """主端发起的任务复用原编号。分身启动和原定排程只发只读状态，不构造另一份执行指令。"""
        self._tuck(handoff=not scheduled)
        if scheduled:
            self.scheduled=True
            self.history.clear()
            self.progress=self.phase=self.item=None
            self.last_tick=order.desk_lease._ticks()
            self._announce_local()
        elif self.request is None:
            # 本人在副桌面界面直接确认的任务只登记展示编号。运行参数已在本地，绝不构造第二份可执行指令。
            self.last_tick=self.started=order.desk_lease._ticks()
            self.request={"kind":"job","tick":self.started}
            self.data={"key":task}
            self.history.clear()
            self.progress=self.phase=self.item=None
            self._announce_local()

    def task_finished(self,ok,text,warning):
        """只有实际任务线程结束、输入看护交接完毕，才可以通知主界面解除忙碌。"""
        self.finish(ok,text,warning)
        self.recent=None

    def _settings(self,switches):
        """同步当前三个明确开关，不读取主桌面控件，也不在这里发起任何按键。"""
        tools=self.ui.tools
        tools.story.set(switches["story"])
        tools.battle.set(switches["battle"])
        tools.in_task.set(switches["in_task"])
        tools.auto()

    def _version(self,approval):
        """在实际游戏窗口读取指纹。第二次只接受刚显示并经本人确认的同一窗口、文件和摘要。"""
        try:
            with desktop.exclusive():
                game=desktop.locate()
                found=safety.client(game)
                current=(game,found.identity,found.digest)
                if approval is not None:
                    if self.version!=current or found.digest!=approval:
                        raise RuntimeError("游戏窗口或文件已改变，未确认版本")
                    self.version=None
                else:
                    self.version=current
                self.reply=("approved" if approval else "version",found.digest)
        except Exception:
            self.reply=("error","未能核实分身的游戏版本。请先在分身内打开原游戏窗口。")

    def _window_action(self,operation,snapshot,halt):
        """核实或关闭原窗口。快照只存在分身内，主端只能看到客户区大小与是否位于分身前台。"""
        try:
            if operation=="inspect":
                current=desk_game.inspect_window(halt)
                game=current[0]
                focus=desktop.gui.GetForegroundWindow()==game.hwnd
                self.close_target=current if focus else None
                self.reply=("inspected",[game.size[0],game.size[1],focus])
            else:
                self.reply=("closed",desk_game.normal_close(snapshot,halt))
        except Exception as exc:
            self.close_target=None
            text=str(exc) if isinstance(exc,RuntimeError) else "分身窗口核对失败，未确认关闭"
            self.reply=("error",text)

    def _start_version(self,approval):
        """版本查询不调起启动器，也不改动安全偏好。交给工作线程，避免影响接收停止。"""
        self.reply=None
        self.inquiry=threading.Thread(target=self._version,args=(approval,),daemon=True,name="分身版本核实")
        self._start_inquiry()

    def _start_inquiry(self):
        """只清理确定尚未启动的查询对象。已开始的核验和关窗请求绝不重发。"""
        try:
            self.inquiry.start()
        except RuntimeError:
            if self.inquiry.ident is not None:
                return
            self.inquiry=self.inquiry_bus=None
            raise RuntimeError("未建立本轮窗口核对线程，没有重复发送请求") from None

    def _occupied(self):
        """本次执行权仅在本地界面线程分配。一个请求从开始核对到交还结果都持续占用。"""
        return bool(self.request or self.started or self.scheduled or self.ui.busy or self.ui.closing
                    or self.panel.ending or self.panel.worker or self.inquiry)

    def receive(self,command,*,local=False):
        """核对单次命令并决定是否需要游戏。关工具只撤销许可，不因关开关启动游戏。"""
        app=self.ui
        order.current(command)
        if local:
            order.require(command["kind"]=="open" and self.local_visible and self.panel.free())
        else:
            order.require(self.bus and self.bus.online and self.bus.peer==self.panel.lease.main_pid)
        if self._occupied() or command["tick"]<=self.last_tick:
            raise RuntimeError("已有任务或启动请求已失效")
        # 安装位置或参数无效时不占用执行权，也不向另一端发送没有对应接单通知的结束回执。
        try:
            body=order.decode(command,None if local else self.bus.salt)
            locations=desk_game.installation(command["locations"])
        except (OSError,RuntimeError,ValueError,TypeError,KeyError,AttributeError):
            if local:
                raise
            self.send("declined",[self.serial,command["tick"]])
            self.line("本次任务参数或安装位置未通过核对，请重新确认。",True)
            return
        op=command["kind"]
        self.panel.lease.check()
        self.last_tick=self.started=command["tick"]
        self.request=command
        self.data=body
        self.panel.chosen,self.panel.folder=locations
        # 先在分身本地持有已校验的内容，再向独立查看器报整单状态。主页收到接单回执才可以离开。
        self.history.clear()
        self.progress=self.phase=self.item=None
        if local:
            self._announce_local()
        else:
            self._publish_busy()
            self.send("accepted",self.started)
        self.inquiry_bus=self.bus if op in ("inspect","close","version","approve") else None
        snapshot,self.close_target=self.close_target,None
        if op in ("inspect","close"):
            if not self.panel.free() or app.tools.live or app.waiting:
                raise RuntimeError("请先停止任务和工具，再核实分身窗口")
            self.version=None
            self.reply=None
            self.panel.halt=threading.Event()
            self.inquiry=threading.Thread(target=self._window_action,args=(op,snapshot,self.panel.halt),
                                          daemon=True,name="分身窗口核对")
            self._start_inquiry()
            return
        if op in ("version","approve"):
            if app.tools.live or app.waiting:
                raise RuntimeError("请先停止独立工具或等待中的计划")
            self._start_version(self.data)
            return
        self.version=None
        # 两端读取同一个本机偏好。主端确认后如设置再次变化，正式执行器仍会按当前许可复核。
        app.privacy.reload()
        if op=="tools" and (app.tools.live or not (self.data["story"] or self.data["battle"])):
            self.dispatch()
            return
        verify_pid=None
        if op=="job":
            key=self.data["key"]
            if app.waiting:
                # 长期等待中的插队另有原账号、原启动器和回城核验，不能另起一套唤起流程。
                self.dispatch()
                return
            if app.tools.live:
                # 工具线程的收尾交由 app.start 的原有交接逻辑处理，禁止并发启动器。
                if not desktop.game_pids():
                    raise RuntimeError("小工具所在的游戏已退出，请先停止小工具")
                self.dispatch()
                return
            from devtools import job_catalog
            if job_catalog.needs_scene(key,self.data["settings"]):
                # 接手依赖原游戏。把唯一进程一路交到启动线程，避免核对后窗口退出又被当成冷启动。
                games=desktop.game_pids()
                if len(games)!=1:
                    raise RuntimeError("接手操作需要唯一的原游戏现场，未另开新游戏")
                verify_pid=next(iter(games))
        if not self.panel.free():
            raise RuntimeError("分身当前有任务、工具或长期计划，请先结束原操作")
        if op=="proof":
            games=desktop.game_pids()
            if len(games)!=1:
                raise RuntimeError("没有唯一的分身游戏，请先检查分身")
            verify_pid=next(iter(games))
        self._tuck(handoff=op in ("open","job"))
        self.panel.begin(panel_only=op=="panel",sample=op in ("open","proof"),verify_pid=verify_pid)
        if self.panel.worker is None:
            raise RuntimeError("分身启动线程未能建立")

    def opened(self):
        """启动器处理完成后按同一次请求继续。失败、手动确认或许可过期不留后续自动执行项。"""
        if self.request is None:
            return
        result=self.panel.outcome
        if result is None or not result[0]:
            self.fail(result[1] if result else "分身启动未完成")
            return
        opened=getattr(self.panel.halt,"_maid49_opened",None)
        if opened is not None:
            self.recent=(opened,getattr(self.panel.halt,"_maid49_opened_identity",None),
                         getattr(self.panel.halt,"_maid49_boot",None))
        self.send("game",list(self.panel.verified[2]) if self.panel.verified else None)
        if self.request["kind"] in ("open","panel","proof"):
            # 只开启动器不要求画面。请求核实游戏时，只有收到画面才可展示为核实完成。
            self.finish(self.request["kind"]=="panel" or self.panel.picture_ready,result[1])
        else:
            try:
                self.dispatch()
            except (RuntimeError,ValueError,OSError,KeyError,TypeError) as exc:
                self.fail(str(exc) if isinstance(exc,(RuntimeError,ValueError)) else "后台任务未能提交")

    def dispatch(self):
        """仅在游戏已核实或原任务持有者能直接交接时执行。重新使用正式的线程、热键和任务入口。"""
        order.current(self.request)
        self.panel.lease.check()
        app=self.ui
        body=self.data
        if self.request["kind"]=="tools":
            self._settings(body)
            app.tools.sync()
            ok=not (body["story"] or body["battle"]) or app.tools.live is not None
            self.finish(ok,"独立工具设置已送达" if ok else "独立工具未能启动")
            return
        if self.request["kind"]!="job":
            raise RuntimeError("无效后台任务")
        self._settings(body["tools"])
        if body["estate"]:
            app.estate_sent.set()
        # 账号、费用与游戏现场仍在本端读取。此处只恢复主端已冻结的配置，不复制授权对象。
        day=ec.day(int(time.time()))
        order.require(day.isoformat()==body["day"],"已跨游戏日，未执行旧任务")
        fresh=self.recent
        self.recent=None
        from devtools import job_catalog
        if fresh and (job_catalog.needs_scene(body["key"],body["settings"]) or self.panel.verified is None or
                      self.panel.verified[:2]!=(fresh[0].pid,fresh[0].hwnd)):
            fresh=None
        app.start(body["key"],plan=body["plan"],settings=body["settings"],trial_rows=body["trial"],
                  long=body["long"],finish_stuck=body["finish"],authorized_day=day,
                  remote_options=(body["style"],body["recover"],fresh))
        if not app.busy:
            self.fail("后台任务没有开始，请核对安全设置和运行记录。")

    def poll(self):
        """每次循环先独立推进本地工作。即使主页不存在，核对、关窗、工具、排程和收尾仍按原流程运行。"""
        if not self.panel.lease.alive() or self.ui.closing:
            return
        self._window()
        self._contact()
        if self.connected()!=self.last_contact:
            self.last_contact=self.connected()
            self.panel.paint()
        try:
            self._publish_busy()
            # 执行许可通道单独核对，仅在实际收到有效新帧后展示一次恢复提示。
            pulse=self.panel.lease.delay_notice()
            if pulse:
                self.line(pulse)
            if self.inquiry and not self.inquiry.is_alive():
                self.inquiry=None
                kind,text=self.reply or ("error","未取得版本回执")
                # 只把窗口和版本的确认交给最初发起的主页。断线期间仅保留已经发生的事实。
                original=self.inquiry_bus is not None and self.inquiry_bus is self.bus
                self.inquiry_bus=None
                if not original and kind in ("inspected","version","approved"):
                    self.close_target=self.version=None
                    self.finish(False,"主页连接已变化，需要时请重新核对窗口或版本。")
                elif kind=="inspected":
                    width,height,focus=text
                    self.send(kind,text)
                    message=f"分身游戏客户区 {width}×{height}，"+("位于分身前台。" if focus else "未在分身前台。")
                    self.finish(True,message)
                elif kind=="closed":
                    self.panel.verified=self.recent=None
                    # 原进程句柄已确认退出，再撤下查看器的游戏就绪状态。0x57 不归还执行许可。
                    self.panel.lease.phase(0x57)
                    self.send("absent",False)
                    self.finish(True,text)
                else:
                    if kind!="error":
                        self.send(kind,text)
                    self.finish(kind!="error",text if kind=="error" else "版本已核实")
            state=self._tools()
            if state!=self.last_tools:
                self.send("tools",state)
                self.last_tools=state
            self.publish_wait()
            if self.ui.estate_sent.is_set() and not getattr(self,"estate_reported",False):
                self.send("estate",True)
                self.estate_reported=True
        except order.desk_lease.Stopped:
            # 许可通道已经明确撤销，面板按原流程清队列、松键并交付释放回执。
            self.panel.lease.cancel("分身独立看护已停止")

    def close(self):
        """销毁界面前停止任务收发。完整释放回执仍通过独立看护管道送达。"""
        if self.local_event:
            self.local_event.Close()
            self.local_event=None
        if self.bus:
            self.bus.close()
        self.request=self.data=self.version=self.recent=self.close_target=None
