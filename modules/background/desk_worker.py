"""分身内独立的阿芙。任务、排程、运行状态、看护和释放确认均留在同一子会话。"""
from collections import deque
from dataclasses import asdict
import re
import threading
import time
import tkinter as tk

from modules.control import desktop
from modules.background import desk_bus
from modules.session.preflight import desk_game
from modules.background import desk_order as order
from modules.daily_rewards import footprints
from ui import desk_theme as theme
from modules.management.resources import energy_clock as ec
from modules.control import safety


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
        self._client_wait=None
        self.version=None
        self.close_target=None
        self.inquiry=None
        self.reply=None
        self.remote_scene=None
        self.tool_snapshot=None
        self.last_tools=None
        self.last_wait=None
        self.last_tick=-1
        # 只保留本次运行的内存摘要。八条已遮蔽身份的日志足够回看最近步骤，不积压画面和账号资料。
        self.history=deque(maxlen=8)
        self.last_result=self.progress=self.phase=self.item=None
        self.final_activity=None
        self.display_day=None
        self.scheduled=False
        self.last_busy=None
        self.retry_at=0
        self.inquiry_bus=None
        self.local_visible=False
        self.local_event=None
        self.ready_at=0
        self.local_order=False
        self.serial=0  # 分身主动提交次数。用来识别另一边还没收到现场变化时提交的旧选择。
        self.progress_at=0
        self.last_contact=False
        self.contact_pid=None
        self.read_failures=0

    def connected(self):
        """以实际握手结果判断主页是否在线，主页消失不影响分身执行。"""
        lease=self.panel.lease
        return bool(self.bus and self.bus.online and lease.connected_to_viewer
                    and self.bus.peer and self.bus.peer==lease.main_pid)

    def ready(self):
        """开始独立工作。主页尚未打开或短暂离线时不必有可写的显示管道。"""
        from modules.background import desk_link
        self.ready_at=order.desk_lease._ticks()
        try:
            self.local_event=desk_link.local_button()
        except Exception as exc:
            # 显示入口单独失效，保留查看器按钮和原许可通道。
            self.panel.channel_error(exc)
        if desk_link.reader_notice:
            # 早于首份快照只记一次固定说明。诊断明细留在子端，不经订单管道回传。
            self.panel.channel_lines.put(desk_link.reader_notice)
            self.line(desk_link.reader_notice,True)
        self._contact()

    def hide_local(self):
        """只收起分身里的界面，当前动作、工具和已经确认的排程都留在本桌面。"""
        self.local_visible=False
        self.ui._tucked=False
        self.ui.root.withdraw()

    def _window(self):
        """只消费一次明确的显示请求。主页打开、关闭或重新联络均不改变本地窗口和运行状态。"""
        lease=self.panel.lease
        requested=lease.take_reveal()
        if self.local_event and desktop.win32event.WaitForSingleObject(self.local_event,0)==0:
            requested=order.desk_lease._ticks(),desktop.gui.GetForegroundWindow()
        if requested and not self.ui.closing and not self.panel.ending and not self._dialog() and lease.alive_now():
            stamp,source=requested
            # 首次手动接入可能早于 Tk 初始化。只对首次展示等到界面就绪，不能延长后续交焦。
            if source!=desktop.gui.GetForegroundWindow():
                return
            if not lease.reveal_current(max(stamp,self.ready_at)):
                if lease.alive_now():
                    self.panel.channel_error(TimeoutError("分身界面显示请求已过期"))
                return
            self.local_visible=True
            self.ui.root.deiconify()
            if desktop.gui.GetForegroundWindow() in (source,self._frame()) and lease.reveal_current(stamp):
                self.ui.root.lift()
            self.ui.refresh()
            # 首次从隐藏状态显示时，Tk 的外层窗口可能在空闲消息到达后才完成映射。
            # 只对本次明确点开的阿芙处理一次。主界面重连和普通刷新均不能抢焦点。
            self.ui.root.after_idle(self._reveal_window,source,stamp)

    def _frame(self):
        """返回这个 Tk 根窗口在本桌面上的实际外框，仅用于阿芙自己的显示和前台交接。"""
        inner=self.ui.root.winfo_id()
        return desktop.gui.GetParent(inner) or inner

    def _reveal_window(self,source,stamp):
        """处理本人刚按过的显示按钮。先请求正常激活，系统未授予焦点时仍把界面放在普通窗口最前。"""
        gui,wc=desktop.gui,desktop.wc
        try:
            if (not source or not self.local_visible or self.ui.closing or self.panel.ending
                    or not self.panel.lease.alive_now() or not self.ui.root.winfo_viewable() or self._dialog()):
                return
            frame=self._frame()
            if gui.IsIconic(frame) or not gui.IsWindowVisible(frame) or gui.GetForegroundWindow()==frame:
                return
            # 只有本会话的原窗口可以被激活。不合成按键或抢走系统弹窗，不更改系统焦点策略。
            from modules.background import desk_link
            if gui.GetForegroundWindow()!=source or not self.panel.lease.reveal_current(stamp):
                return
            desk_link.request_foreground(frame)
            if gui.GetForegroundWindow()==source and self.panel.lease.reveal_current(stamp):
                # 查看器按钮位于主桌面，子会话可能仍将上次输入算给游戏。分两步仅改变本窗口的层序。
                # 不动位置、大小或输入焦点，同一回调内撤销临时置顶，切换应用后不再重复。
                flags=wc.SWP_NOMOVE|wc.SWP_NOSIZE|wc.SWP_NOACTIVATE|wc.SWP_NOOWNERZORDER
                try:
                    gui.SetWindowPos(frame,wc.HWND_TOPMOST,0,0,0,0,flags)
                finally:
                    gui.SetWindowPos(frame,wc.HWND_NOTOPMOST,0,0,0,0,flags)
        except Exception as exc:
            self.panel.channel_error(exc)
            # 显示失败不影响任务、输入看护和停止。仅告知本人可从任务栏取回窗口。
            self.line("分身阿芙已打开，若被遮挡请点分身任务栏的阿芙图标。",True)

    def _dialog(self):
        """仅判断本地是否正在确认。确认期间仍然收发进度和停止，不接受另一边插入新任务。"""
        if not self.local_visible:
            return False
        try:
            frame=self._frame()
            return bool(self.ui.root.grab_current()) or not desktop.gui.IsWindowEnabled(frame)
        except (KeyError,tk.TclError,desktop.pywintypes.error) as exc:
            self.panel.channel_error(exc)
            return True

    def _tuck(self,*,handoff=True):
        """收起本地可见窗口。本人启动游戏或任务时，仅由占前台的阿芙把焦点交回同一分身的唯一游戏。"""
        if self.local_visible and self.ui.root.winfo_viewable() and not self._dialog():
            try:
                # 最小化之后前台可能交给桌面或其他应用。因此在仍持有焦点时做一次窗口归属核实。
                frame=self._frame()
                if handoff and desktop.gui.GetForegroundWindow()==frame and self.panel.lease.alive_now():
                    # 原局交接不能先把焦点送给恰好替换原窗的其他游戏。
                    scene=self.remote_scene
                    if scene is not None and desktop.gui.IsIconic(scene[0].hwnd):
                        # 最小化时只查原实例，不拿占位尺寸核图或交焦。后续按本次设置还原或等本人切回。
                        if desktop.session_guard.desk is not self.panel.lease:
                            raise RuntimeError("原分身已变化，未交接")
                        self.panel.lease.check()
                        safety.before_restore(*scene)
                        game=None
                    elif scene is not None:
                        # 本单快查已核对尺寸、权限、原实例和解锁状态。上一单页眉不参与裁决。
                        game=self.panel.bind_scene(scene)[0]
                    else:
                        game=desktop.locate()
                        previous=self.panel.verified
                        if ((previous and (game.pid,game.hwnd,game.size)!=previous)
                                or game.size!=desktop.SIZE or desktop.input_mismatch(game)
                                or not desktop.session_guard.unlocked()):
                            game=None
                    if (game is not None and self.panel.lease.alive_now()
                            and desktop.gui.GetForegroundWindow()==frame):
                        # 不发送鼠标或键盘。后续仍由原启动流程复核文件、权限、同一窗口和实际前台。
                        from modules.background import desk_link
                        desk_link.request_foreground(game.hwnd)
            except (RuntimeError,OSError,desktop.pywintypes.error) as exc:
                if self.remote_scene is not None:
                    raise
                # 没有现成窗口是正常冷启动。其他失败只撤本次可选交焦，不丢首因。
                if not isinstance(exc,desktop.WindowPending):
                    self.panel.channel_error(exc)
            try:
                self.ui.root.iconify()
            except Exception as exc:
                # 收起助手只影响展示。之后的实际前台、遮挡和原窗校验照常执行。
                self.panel.channel_error(exc)

    def open_local(self):
        """仅在本人打开的本地界面启动或核实原游戏，复用原安装位置、正式启动线程和同一看护。"""
        panel=self.panel
        if not self.local_visible or not panel.free() or self.request or self.inquiry:
            return
        locations=tuple(str(item) if item else None for item in (panel.chosen,panel.folder))
        command=order.request("open",locations=locations)
        try:
            self.receive(command,local=True)
        except Exception as exc:
            if self.request is command:
                self._request_error(exc)
            else:
                panel.channel_error(exc)
                panel._say("未能核实当前游戏位置，未打开游戏。",True)

    def _request_error(self,exc):
        """只结清未交给执行线程的本单。交接后即使本地显示出错，仍须等实际终态。"""
        self.panel.channel_error(exc)
        if self.ui.busy or self.panel.worker is not None or self.inquiry is not None:
            self.line("分身交接期间出现异常，仍在核对原操作结果，不会重复提交。",True)
            return
        self.fail(safety.error_text(exc))

    def _broken(self,error):
        """断线首错及新的保护拒绝各记首因，取得新连接的有效回执才重置计数。"""
        recoverable=desk_bus.reconnectable(error)
        if not self.read_failures or not recoverable:
            self.panel.channel_error(desk_bus.display_fault(error))
        self._drop()
        self.read_failures+=1
        self.retry_at=order.desk_lease.read_due(self.read_failures) if recoverable else None
        if self.read_failures==1 and recoverable:
            self.line("主页显示连接中断，仅重新核实原单和进度。任务结果以分身实际回执为准。",True)
        if self.retry_at is None:
            try:
                self.ui.log("任务通道未接回。可重新打开主页读取进度，分身独立运行。",True,local_only=True)
            except Exception as exc:
                self.panel.channel_error(exc)

    def _drop(self):
        """只断开这一条订单连接。版本确认和关窗核对不能交给新主页，已接任务留在本端。"""
        bus,self.bus=self.bus,None
        if bus:
            bus.close()
        self.version=self.close_target=self.inquiry_bus=None

    def send(self,topic,value):
        """已连接时发送显示消息。丢失主页只丢弃旧连接，执行线程、等待计划和独立停止通道不变。"""
        if self.connected() and self.bus.detach_order is None:
            try:
                self.bus.send(topic,value)
            except Exception as exc:
                self._broken(exc)

    def _redact(self,text,bad):
        """沿用主界面日志的隐私筛选。路径、账号标记和异常栈不得留在可接回的摘要中。"""
        value=str(text)
        if any(word in value for word in ("自动·",":\\","\\\\",":/","//","Traceback (")):
            return "未完成，涉及账号或路径的详情已隐藏。" if bad else ""
        if self.request and self.request["kind"]=="job" and self.data["key"]=="rotation":
            # 登录资料从不参与通信，意外带入诊断的本机选择号和本连接标记也不保留。
            value=re.sub(r"[0-9a-f]{32,}","〔已隐藏〕",value)
        return value

    def line(self,text,bad=False,*,stamp=None):
        """记录实际发生时间，在线与重连使用同一条记录，时间仅供展示，不能用来决定重试。"""
        value=self._redact(text,bad)
        if value:
            item=[value[:900],bool(bad),stamp or time.strftime("%H:%M:%S")]
            self.history.append(item)
            self.send("line",item)

    @staticmethod
    def _tool_running(live):
        """tool_end 出队前仍有旧对象，撤销或已退出的线程不能用作运行证明。"""
        return bool(live is not None and not live.withdrawn and not live.stop.is_set()
                    and live.thread.is_alive() and not live.error)

    def _tools(self):
        """返回本地工具运行态和三个开关，仅供显示，不改变勾选或启动任何工具。"""
        tools=self.ui.tools
        return self._tool_running(tools.live),tools.story.get(),tools.battle.get(),tools.in_task.get()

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
        # 空闲接回仅恢复按钮提示，任务中的快照仍只报告原有的核图窗口。
        seen=bool(self.panel.verified or (not kind and self.panel.window_hint))
        packet=dict(kind=kind,tick=self.started,key=key,tools=self.last_tools,wait=self.last_wait,
                    estate=self.estate_reported,game=seen,result=self.last_result,
                    serial=self.serial,local=self.local_order)
        if self.final_activity is not None:
            packet["activity"]=self.final_activity
        return packet

    def _announce_local(self):
        """在第一条日志和进度之前登记本端新任务。离线时只记现状，回来后由正常握手接回。"""
        self.serial+=1
        self.local_order=True
        self.version=self.close_target=None
        self._publish_busy()
        # 任务编号已经登记。显示快照出错只断显示连接，不能将本地单挂在启动线程之前。
        if self.connected():
            try:
                packet=self._state()
            except Exception as exc:
                self._broken(exc)
            else:
                self.send("local",packet)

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
                from modules.management.orchestration import run_history
                elapsed=self.progress[3]+max(0,int(time.monotonic()-self.progress_at))
                bus.send("progress",(*self.progress[:3],min(elapsed,run_history.MAX_SECONDS)))
        elif kind=="proof" and self.panel.worker and self.panel.sample_count:
            # 重新打开主页只读已实际检查的组数，不重开采样或重新计时。
            bus.send("sample",[self.started,self.panel.sample_count])
        for item in self.history:
            bus.send("history",item)

    def _contact(self):
        """按本帧已验证的主页进程非阻塞收发。中断后新建管道、随机标记和序号，旧消息一律不重放。"""
        lease=self.panel.lease
        try:
            # 原查看器的真实接入和离开事件决定谁能发新单。仅交还展示，不动已接任务和排程。
            peer=lease.main_pid if lease.connected_to_viewer else None
            if self.contact_pid!=peer:
                if self.bus and self.bus.online and not self.bus.announced_close():
                    self.panel.channel_error(desk_bus.DisplayConnectionLost())
                    self.history.append(["原主页未交还显示连接，原任务结果以分身实际回执为准。",True,time.strftime("%H:%M:%S")])
                self._drop()
                self.contact_pid=peer
                self.read_failures=self.retry_at=0
            if not peer or self.retry_at is None or order.desk_lease._ticks()<self.retry_at:
                return
            # 原桌面仍可执行已接任务，不意味着可以给未绑定的主页建立通道。
            if (not self.bus or not self.bus.online) and not lease.alive_now():
                return
            if not self.bus:
                self.bus=desk_bus.Pipe.serve(lease)
            bus=self.bus
            if not bus.online:
                bus.accept()
                if not bus.online:
                    return
                self._snapshot(bus)
            try:
                rows=bus.exchange()
            except OSError as exc:
                # 正常关窗可能早于下一帧主页 PID 归零。只处理原展示通道的对端关闭，
                # 未声明、回执未写全、协议错误和独立看护失效仍交原故障处理。
                if (not bus.announced_close() or getattr(exc,"winerror",None) not in (109,232,233)
                        or self.bus is not bus or not desktop.session_guard.still_listening(lease)):
                    raise
                self._drop()
                self.retry_at=order.desk_lease._ticks()+desk_bus.CLOSE_GRACE_MS
                return
            if bus.received or bus.written>=2:
                # 主页可长期只读。握手与状态两条都实际写出、管道探查正常，即结束显示重接补读。
                self.read_failures=0
            for topic,envelope in rows:
                if self.bus is not bus:
                    return
                if not self.connected():
                    raise ConnectionError("分身请求来源已变化")
                if topic=="detach":
                    order.require(bus.detach_order is None and type(envelope) is str and envelope==bus.salt)
                    bus.detach_order=bus.send("detached",bus.salt)
                    bus.detach_until=order.desk_lease._ticks()+desk_bus.DETACH_MS
                    continue
                if topic!="request" or bus.detach_order is not None:
                    raise RuntimeError("分身请求已过期或类型无效")
                # 只在执行器本地的同一轮消息循环裁决。即使两端同时按下或本地任务已结束，
                # 旧页面发来的命令也只能收到拒绝，不能排队、替换原任务或触发第二次消费。
                order.require(type(envelope) is list and len(envelope)==2)
                serial,command=envelope
                order.require(type(serial) is int and 0<=serial<=self.serial and type(command) is dict
                              and type(command.get("tick")) is int)
                if (serial!=self.serial or self._occupied() or self.ui.pending or self._dialog()
                        or command["tick"]<=self.last_tick or not lease.alive_now()):
                    self.send("declined",[serial,command["tick"]])
                    continue
                try:
                    self.receive(command)
                except Exception as exc:
                    if isinstance(exc,order.desk_lease.Stopped) and not desktop.session_guard.still_listening(lease):
                        raise
                    # 只有已收下的这一单可以回报未启动。旧连接、重复请求或无效包不能取消原任务。
                    if not self.request or self.request is not command:
                        raise
                    self._request_error(exc)
        except order.desk_lease.Stopped as exc:
            # 独立许可失效优先松键、停止，不进入订单管道重接等待。
            if not desktop.session_guard.still_listening(lease):
                self._drop()
            else:
                self._broken(exc)
        except Exception as exc:
            self._broken(exc)

    def notice(self,kind,value):
        """只发送当前界面所需的展示数据，不转发窗口句柄、截图、收据、账号键或长期等待对象。"""
        try:
            if kind=="sequence_item":
                # 没有主页时同样刷新本地阿芙。只转发本单已经通过目录校验的不可变显示值。
                if self.request and self.request["kind"]=="job" and self.data["key"]=="sequence":
                    self.item=tuple(value) if self.ui.editor.show_item(value) else None
                    self.send("item",[self.started,self.item])
                return
            if kind=="activity_result":
                if self.request and self.request["kind"]=="job" and self.data["key"]=="rotation":
                    # 每号足迹已由该号的 dashboard 更新，不能用最后一个号代表整批完成。
                    return
                # 主页离线时也保留这一单的实际回读。定时单的启动时刻为零，用本地序号区分。
                self.final_activity=None
                try:
                    if value is not None:
                        order.require(self.display_day and (self.scheduled or self.request and
                                      self.request["kind"]=="job" and self.data["key"]=="daily_plan"))
                        meter=footprints.checked_meter(value)
                        order.require(not meter.ready)
                        self.final_activity=[self.started,self.serial,self.display_day,asdict(meter)]
                finally:
                    self.send(kind,self.final_activity)
                return
            if kind not in ("phase","progress") and (not self.connected() or self.bus.detach_order is not None):
                return
            if kind=="rotation_row":
                # 只同步本次连接的临时代号和展示状态，不转发角色、登录或计划资料。
                key,state=value
                self.send(kind,[order.slot_tag(key,self.bus.salt),state])
            elif kind in ("dashboard","activity"):
                # 原属帐号标记、原游戏日、五档和漫游进度同包发送。无账号的预览不能挂到上一个号。
                key,meter,progress=value if kind=="dashboard" else (None,value,None)
                order.require(self.display_day is not None)
                tag=order.slot_tag(key,self.bus.salt)
                self.send("dashboard",[tag,self.display_day,asdict(meter) if meter is not None else None,progress])
            elif kind in ("energy","travel","case"):
                key=value if kind=="travel" else value[0]
                tag=order.slot_tag(key,self.bus.salt)
                raw=asdict(value[1]) if kind=="energy" and value[1] is not None else None
                order.require(self.display_day is not None)
                self.send("balance",[tag,raw,self.display_day])
            elif kind=="phase":
                order.require(type(value) is int and 0<=value<=5)
                self.phase=value
                self.send("phase",value)
            elif kind=="progress":
                # 复用本机进度条的四个只读值，画面、输入权和真实进程句柄始终留在子会话。
                packet=order.progress(value)
                self.progress=packet
                self.progress_at=time.monotonic()
                self.send("progress",packet)
            elif kind=="roster":
                order.require(isinstance(value,(list,tuple)))
                self.send("roster",list(value))
        except Exception as exc:
            self.panel.channel_error(exc)
            self.line("一项读数暂时无法显示，下次刷新时再同步。",True)

    def fail(self,message):
        """只撤销本单尚未交出的开关，核窗、版本和启动请求不能停掉本端独立工具。"""
        try:
            if self.tool_snapshot is not None and not self.ui.busy and self.panel.lease.alive_now():
                prior,saved,applied=self.tool_snapshot
                if (self.ui.tools.live is prior and not getattr(prior,"withdrawn",False)
                        and not self.ui.closing and order.switches(self.ui)==applied):
                    self._settings(saved)
        except Exception as exc:
            self.panel.channel_error(exc)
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
        try:
            self.publish_wait()
        except Exception as exc:
            # 等待文案只供展示，仍需返回本单真正的结果。
            self.panel.channel_error(exc)
        kind=self.request["kind"] if self.request else "scheduled"
        summary=self._redact(text,not ok)[:1200] or ("任务已结束" if ok else "任务未完成")
        # 只有本轮正常收尾的任务可附带展示状态。工具、查询和启动失败不能继承上一轮的标志。
        partial=()
        if ok and not warning and kind in ("job","scheduled"):
            skipped,remaining=self.ui._had_skips,self.ui._has_remaining
            if skipped or remaining:
                partial=("remaining_skipped" if skipped and remaining else "remaining" if remaining else "skipped",)
        # 定时任务的启动编号固定为零。原序号位置不变，重接时不能借上一轮定时结果结清新单。
        self.last_result=[self.started,kind,bool(ok),summary,bool(warning),self.serial,*partial]
        if not ok or warning or kind not in ("job","scheduled"):
            self.final_activity=None
        # 分身端也留下最后结果。主端从 finish 取得同一条结果，避免 line 再传一次或重复记账。
        stamp=time.strftime("%H:%M:%S")
        self.history.append([summary[:900],not ok,stamp])
        self.send("finish",[self.started,bool(ok),summary,bool(warning),self.ui.estate_sent.is_set(),*partial])
        self.started=0
        self.display_day=None
        self.scheduled=False
        self.local_order=False
        self.item=None
        self.request=self.data=self.remote_scene=self.tool_snapshot=None
        # 确保原单收尾不依赖本端日志控件，掉线后仍能从 last_result 回读。
        try:
            self.ui.log(summary,not ok,local_only=True,stamp=stamp)
            if kind in ("inspect","close"):
                self.panel.paint_game_buttons()
            if kind in ("open","proof","panel"):
                self.panel._say(summary,not ok)
                self.ui.status.configure(text=summary if len(summary)<=80 else "核实结束，请查看运行记录",
                                         fg=theme.ROSE if ok else theme.RED)
        except Exception as exc:
            self.panel.channel_error(exc)

    def task_started(self,task,scheduled):
        """主端发起的任务复用原编号。分身启动和原定排程只发只读状态，不构造另一份执行指令。"""
        # 冻结启动时校验的日期。定时唤醒可能是次日任务，不能沿用昨晚等待记录的日期。
        self.final_activity=None
        self.display_day=self.request["day"] if self.request is not None else ec.day(int(time.time())).isoformat()
        if task in ("hotel","rotation") and self.request is not None:
            # app.start 已接过原设置。本端通信只需展示键和编号，后续核图或重连不再持有可执行参数。
            self.request["detail"]=None
            self.data={"key":task}
        self._tuck(handoff=not scheduled and self.ui.waiting is None)
        if self.request is not None:
            # 收起窗口及原窗核对可能耗时。任务线程尚未接手，最后核一次原请求。
            self.panel.lease.check()
            waiting,self._client_wait=self._client_wait,None
            order.current(self.request,client_wait=waiting)
        # 交给应用的原窗由任务线程在工具松键后复核。状态重接和下一个请求都不能沿用。
        self.remote_scene=self.tool_snapshot=None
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
        if ok and not warning and self.ui.active=="rotation":
            # 切号可能已正常退出首个实例。借用最后一次正式预检的原窗身份作空闲提示，
            # 不让旧窗口触发“原游戏已退出”，也不给下一单继承核图或输入许可。
            identity=getattr(self.ui.stop,"_maid49_window_identity",None)
            original=self.panel.verified or self.panel.window_hint
            if identity and original and identity[:2]!=original[:2]:
                self.panel.verified=self.panel.minimized_hint=None
                self.panel.window_hint=(*identity[:2],desktop.SIZE)
                self.panel.picture_ready=self.panel.motion_ready=False
        self.finish(ok,text,warning)

    def _settings(self,switches):
        """同步当前三个明确开关，不读取主桌面控件，也不在这里发起任何按键。"""
        tools=self.ui.tools
        tools.story.set(switches["story"])
        tools.battle.set(switches["battle"])
        tools.in_task.set(switches["in_task"])
        tools.auto()

    def _fingerprint(self,original):
        """original 为上次待确认的窗口与身份，首次查询时现场绑定。只重读被占用的摘要，耗尽返回空。"""
        lease=self.panel.lease
        failures=0
        initial=None
        while True:
            lease.check()
            if (self.inquiry_bus is None or self.inquiry_bus is not self.bus
                    or not self.connected() or self.ui.closing):
                raise RuntimeError("分身版本查询的连接已改变")
            order.current(self.request)
            with desktop.exclusive():
                if initial is None:
                    initial=self.panel.first_window(self.panel.halt)
                    window=initial.pid,initial.hwnd,initial.size
                    binding=window,self.panel.window_identity(initial)
                    if original is not None and binding!=original:
                        raise RuntimeError("分身原窗口或文件已变化")
                    original=binding
                window,identity=original
                try:
                    game=desktop.locate(expected_game=initial)
                    if ((game.pid,game.hwnd,game.size)!=window or
                            safety.version_client(game,hash_file=False).identity!=identity):
                        raise RuntimeError("分身原窗口或文件已变化")
                    found=safety.version_client(game)
                except desktop.WindowMoved as exc:
                    latest=desktop.Game.inspect(initial.hwnd)
                    if ((latest.pid,latest.hwnd,latest.size)!=window or self.panel.window_identity(latest)!=identity):
                        raise RuntimeError("分身版本核对期间原窗口已变化") from exc
                    busy=exc
                except OSError as exc:
                    # 仅文件共享冲突或字节锁冲突，拒绝访问、身份不明和摘要不符均立即停止。
                    if getattr(exc,"winerror",None) not in (32,33):
                        raise
                    busy=exc
                else:
                    if found.identity!=identity:
                        raise RuntimeError("核对期间原文件已变化")
                    return window,identity,found.digest
            if not failures:
                self.panel.channel_error(busy)
            failures+=1
            due=order.desk_lease.read_due(failures,deadline=self.started+order.MAX_AGE)
            if due is None:
                return None
            lease.wait(max(0,due-order.desk_lease._ticks())/1000)

    def _version(self,approval):
        """在实际游戏窗口读取指纹。第二次只接受刚显示并经本人确认的同一窗口、文件和摘要。"""
        previous,self.version=self.version,None
        try:
            if approval is not None and (previous is None or previous[2]!=approval):
                raise RuntimeError("分身版本核对已失效")
            current=self._fingerprint(previous[:2] if approval is not None else None)
            if current is None:
                self.reply=("error","分身原窗口或客户端文件仍未稳定，未确认版本。")
                return
            self.panel.lease.check()
            order.current(self.request)
            if approval is not None:
                if previous!=current or current[2]!=approval:
                    raise RuntimeError("游戏窗口或文件已改变，未确认版本")
            else:
                self.version=current
            self.reply=("approved" if approval else "version",current[2])
        except Exception as exc:
            self.panel.channel_error(exc)
            self.reply=("error","未能核实分身的游戏版本。请先在分身内打开原游戏窗口。")

    def _window_action(self,operation,snapshot,halt):
        """核实或关闭原窗口。快照只存在分身内，主端只能看到客户区大小与是否位于分身前台。"""
        try:
            if operation=="inspect":
                current=desk_game.inspect_window(halt)
                game=current[0]
                focus=desktop.gui.GetForegroundWindow()==game.hwnd
                if not focus:
                    self.panel.channel_error(RuntimeError("分身原窗未在前台"))
                self.close_target=current if focus else None
                # 原窗只在分身内传给界面线程。交给主页的内容仍只有尺寸和焦点。
                self.reply=("inspected",(game,focus))
            else:
                self.reply=("closed",desk_game.normal_close(snapshot,halt))
        except Exception as exc:
            warning=desktop.release_warning(exc)
            if warning:
                self.panel.lease.unsafe=True
                self.panel.lease.cancel("未确认松键")
            if warning or not (halt.is_set() and isinstance(exc,desktop.Stopped)):
                self.panel.channel_error(exc)
            self.close_target=None
            # 关窗请求可能已送达。只传固定说明，不附异常原文或路径。
            text=("未确认分身游戏关闭，请核实原窗口。本次不会重发。" if operation=="close"
                  else "分身窗口未核实，未取得关窗依据。")
            self.reply=("error",text)

    def _start_version(self,approval):
        """版本查询不调起启动器，也不改动安全偏好。交给工作线程，避免影响接收停止。"""
        self.reply=None
        self.panel.halt=threading.Event()
        self.inquiry=threading.Thread(target=self._version,args=(approval,),daemon=True,name="分身版本核实")
        self._start_inquiry()

    def _start_inquiry(self):
        """只清理确定尚未启动的查询对象。已开始的核验和关窗请求绝不重发。"""
        try:
            self.inquiry.start()
        except Exception as exc:
            self.panel.channel_error(exc)
            if self.inquiry.ident is not None:
                return
            self.inquiry=self.inquiry_bus=None
            raise RuntimeError("未建立本轮窗口核对线程，没有重复发送请求") from None

    def _occupied(self):
        """本次执行权仅在本地界面线程分配。一个请求从开始核对到交还结果都持续占用。"""
        return bool(self.request or self.started or self.scheduled or self.ui.busy or self.ui.closing
                    or self.panel.ending or self.panel.worker or self.inquiry)

    def _bind_or_defer(self,game,restore,allow_iconic):
        """只保留最小化原窗的身份。签名、还原及客户区重读放到本次分身工作线程。"""
        if allow_iconic and desktop.gui.IsIconic(game.hwnd):
            identity=self.panel.window_identity(game)
            safety.before_restore(game,identity)
            return None,(game,identity,bool(restore))
        return self.panel.bind_scene(original=game),None

    def receive(self,command,*,local=False):
        """核对单次命令并决定是否需要游戏。关工具只撤销许可，不因关开关启动游戏。"""
        app=self.ui
        if local:
            order.require(command["kind"]=="open" and self.local_visible and self.panel.free())
        else:
            source=self.bus
            order.require(self.connected() and source.detach_order is None)
        try:
            order.current(command)
        except order.Expired as exc:
            # 协议、时钟格式或来源错误仍交原通道断开。只向已核实的主页拒绝这一单。
            if local:
                raise
            order.packet_fields(command)
            self.panel.channel_error(exc)
            self.send("declined",[self.serial,command["tick"]])
            self.line("本次请求已过期或已换游戏日，未执行。请重新确认。",True)
            return
        if self._occupied() or command["tick"]<=self.last_tick:
            raise RuntimeError("已有任务或启动请求已失效")
        # 安装位置或参数无效时不占用执行权，也不向另一端发送没有对应接单通知的结束回执。
        scene=restore_scene=None
        op=command["kind"]
        try:
            body=order.decode(command,None if local else self.bus.salt)
            # 只让本次开启切回游戏的任务或明确打开游戏的操作还原原窗。观察、空闲和关闭均不激活。
            restore=(op=="job" and body["settings"].focus_game
                     or op=="open" and (app.focus_game.get() if local else body is True))
            # 明确关闭时被动等待本人。未提供本单开关的旧请求不能主动还原。
            allow_iconic=op in ("job","open")
            # 工具开关及正式任务有独立交接流程。其余请求在发接单回执前核实子端仍然空闲。
            if op not in ("job","tools"):
                order.require(self.panel.free(),"分身已有任务、工具或计划，未接下本次请求")
            if op=="job" and body["key"]=="daily_plan" and app.waiting:
                # 主端不接收等待账号明文。只在拥有原等待的子端校验新计划，冲突时不占用执行权。
                settings=body["settings"]
                order.require(not settings.switch_id and
                              (settings.plan_owner or settings.required_profile) in (None,app.waiting.outcome.account),
                              "当前计划与分身等待中的账号不同，未替换原等待")
            if op=="job" and body["key"] in ("hotel","rotation"):
                # 在接单前拒绝插队，不能取消原计划或让它随后带起新的独立任务。
                order.require(not (app.waiting or self.scheduled or app.pending),
                              "请先结束分身上的等待计划和队列，再单独确认本次任务。")
            # 等待插队沿用原计划的绑定，活动工具沿用原窗。两者都不使用本次另选的安装目录。
            tool_change=op=="tools" and (app.tools.live is not None or not (body["story"] or body["battle"]))
            handoff=op=="job" and (app.waiting is not None or app.tools.live is not None)
            if tool_change or handoff or op in ("version","approve","inspect","close"):
                locations=self.panel.chosen,self.panel.folder
            else:
                locations=desk_game.installation(command["locations"])
            if op=="job" and app.waiting is None:
                from modules.management.orchestration import job_catalog
                if app.tools.live is not None:
                    # 热切换不另起启动器。接手前保留原工具的本地绑定，松键完成后主程序复核同一原窗。
                    live=app.tools.live
                    bound=getattr(live.stop,"_maid49_scene_window",None)
                    order.require(self._tool_running(live) and bound is not None and bound is live.remote_scene
                                  and getattr(live.stop,"_maid49_window_identity",None)==bound[1],
                                  "工具所在的原游戏已变化，未交接")
                    if desktop.gui.IsIconic(bound[0].hwnd):
                        safety.before_restore(*bound)
                        scene=bound
                    else:
                        scene=self.panel.bind_scene(bound)
                elif job_catalog.needs_scene(body["key"],body["settings"]):
                    # 接手原场景不能补选后来出现的窗口，也不借用此前启动器的进城许可。
                    original=self.panel.first_window(threading.Event(),allow_iconic=allow_iconic)
                    scene,restore_scene=self._bind_or_defer(original,restore,allow_iconic)
            self.panel.lease.check()
            order.current(command)
        except Exception as exc:
            if local or isinstance(exc,order.desk_lease.Stopped):
                raise
            self.panel.channel_error(exc)
            self.send("declined",[self.serial,command["tick"]])
            self.line("分身已有操作或本次参数、原窗口未通过核对，未接单。请重新确认。",True)
            return
        # 解码、读安装位置和核原窗期间主页可能已经更换。仅已接单的本地操作可独立继续。
        if not local and (self.bus is not source or not self.connected() or source.detach_order is not None):
            raise ConnectionError("接单前原主页已变化，未交接请求")
        # 已接单但尚在启动游戏时也可能重连，不得沿用上一单的足迹。
        self.final_activity=None
        self.last_tick=self.started=command["tick"]
        self.request=command
        self.data=body
        self.remote_scene=scene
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
        if op!="tools" or self.data["story"] or self.data["battle"]:
            app.privacy.reload()
        if tool_change:
            self.dispatch()
            return
        verify_pid=(scene or restore_scene)[0].pid if scene or restore_scene else None
        if op=="job":
            if app.waiting is not None or app.tools.live is not None:
                # 等待插队沿用原计划，工具交接沿用其原窗。两个入口都不继承此前启动游戏的许可。
                self.dispatch()
                return
        if not self.panel.free():
            raise RuntimeError("分身当前有任务、工具或长期计划，请先结束原操作")
        if op!="panel" and scene is None and restore_scene is None:
            games=desktop.game_pids()
            if len(games)>1 or op=="proof" and not games:
                raise RuntimeError("没有唯一的分身游戏，请先检查分身")
            if games:
                # 原有窗口在可选的交焦和完整验签前即绑定。仅窗口尚未建立时让公共预检等原进程。
                verify_pid=next(iter(games))
                try:
                    original=desk_game._visible_game(threading.Event(),verify_pid,allow_iconic=allow_iconic)
                except desk_game.WindowPending:
                    pass
                else:
                    scene,restore_scene=self._bind_or_defer(original,restore,allow_iconic)
                    self.remote_scene=scene
        self._tuck(handoff=scene is not None and op in ("open","job"))

        def start_wait(serial=self.serial,lease=self.panel.lease):
            """启动线程只在首次核实本体后调用。先按原时限和游戏日检查，不从重连摘要恢复。"""
            order.current(command)
            return serial,lease,command["tick"],order.desk_lease._ticks()

        # 只有明确选择“核实后台画面”才测连续变化。本次已有窗口不得继承其他请求的进城许可。
        self.panel.begin(panel_only=op=="panel",sample=op=="proof",verify_pid=verify_pid,scene=scene,
                         handoff_only=op in ("job","tools"),restore_scene=restore_scene,
                         handoff_focus=op=="job" and restore is True and verify_pid is None,
                         start_wait=start_wait if op=="job" and verify_pid is None else None)
        if self.panel.worker is None:
            raise RuntimeError("分身启动线程未能建立")

    def opened(self):
        """启动器处理完成后按同一次请求继续。失败、手动确认或许可过期不留后续自动执行项。"""
        waiting=vars(self.panel.halt).pop("_maid49_client_wait",None)
        if self.request is None:
            return
        result,self.panel.outcome=self.panel.outcome,None
        if result is None:
            self.panel.channel_error(RuntimeError("未取得分身启动结果"))
            self.fail("分身启动未完成")
            return
        ok,message,handoff=result
        if not ok:
            self.fail(message)
            return
        self.send("game",list(self.panel.verified[2]) if self.panel.verified else None)
        if self.request["kind"] in ("open","panel","proof"):
            # 只打开启动器无需画面。主动连续核验还必须有可读组数和持续变化的证明。
            kind=self.request["kind"]
            confirmed=kind=="panel" or self.panel.picture_ready and (kind!="proof" or self.panel.motion_ready)
            self.finish(confirmed,message)
        else:
            try:
                order.require(handoff and len(handoff) in (2,3) and
                              self.panel.verified==(handoff[0].pid,handoff[0].hwnd,handoff[0].size),
                              "分身未取得本次核实的原窗")
                if self.remote_scene is not None:
                    order.require(len(handoff)==2 and self.remote_scene[1]==handoff[1]
                                  and self.remote_scene[0].size==handoff[0].size,"接手原窗与本次凭据不符")
                # 冷启动凭据只从本轮启动线程交出一次，不缓存给下一单。工具只取得原窗。
                if self.request["kind"]=="tools" or len(handoff)==2:
                    self.remote_scene=handoff[:2]
                    self.dispatch()
                else:
                    if waiting is not None:
                        (serial,lease,tick,begin),window,end=waiting
                        order.require(self.request["kind"]=="job" and self.serial==serial and lease is self.panel.lease
                                      and self.started==self.last_tick==tick and not self.panel.halt.is_set(),
                                      "冷启动等待与本次原单不符")
                        # 片头临时窗口可能先达到目标尺寸。只有与最终签名原窗一致才扣时，否则照原时限。
                        if handoff[1][:3]==window:
                            self._client_wait=tick,begin,end
                    try:
                        # dispatch 和 app.start 内的 task_started 同步交接。结束即清，不留给重接或下单。
                        self.dispatch(fresh=handoff)
                    finally:
                        self._client_wait=None
            except Exception as exc:
                self._request_error(exc)

    def dispatch(self,*,fresh=None):
        """仅在游戏已核实或原任务持有者能直接交接时执行。重新使用正式的线程、热键和任务入口。"""
        order.current(self.request,client_wait=self._client_wait if fresh is not None else None)
        self.panel.lease.check()
        app=self.ui
        body=self.data
        if self.request["kind"]=="tools":
            enabled=body["story"] or body["battle"]
            scene=None
            if enabled and app.tools.live is None:
                order.require(self.remote_scene is not None,"本次独立工具没有已核实的原窗")
                scene=self.panel.bind_scene(self.remote_scene)
            elif enabled:
                order.require(self._tool_running(app.tools.live),"独立工具正在收尾，未恢复旧开关")
            elif app.tools.live is not None:
                # 撤销不能等到 Tk 控件刷新成功，后面的 sync 仍负责清空原窗续接状态。
                app.tools.live.cancel()
            if enabled:
                self.panel.lease.check()
                order.current(self.request)
            self._settings(body)
            if scene is None:
                app.tools.sync()
            else:
                app.tools.sync(remote_scene=scene)
            live=app.tools.live
            ok=(self._tool_running(live) and live.story.is_set()==body["story"]
                and live.battle.is_set()==body["battle"]) if enabled else (
                    live is None or live.withdrawn and live.stop.is_set())
            if not ok:
                self.panel.channel_error(RuntimeError("分身独立工具状态未确认"))
            self.finish(ok,"独立工具设置已送达" if ok else "独立工具设置未核实，请查看分身。")
            return
        if self.request["kind"]!="job":
            raise RuntimeError("无效后台任务")
        from modules.management.orchestration import job_catalog
        needed=job_catalog.needs_scene(body["key"],body["settings"])
        scene=self.remote_scene
        if app.waiting is not None:
            order.require(scene is None and fresh is None,"等待计划不能混用其他原窗或启动许可")
        else:
            order.require((scene is None)!=(fresh is None) and (not needed or scene is not None),
                          "分身缺少唯一的本次原窗或启动凭据，未交接")
            if fresh is not None:
                order.require(len(fresh)==3 and fresh[2] is not None and
                              self.panel.verified==(fresh[0].pid,fresh[0].hwnd,fresh[0].size),
                              "本次冷启动与原窗口凭据不符")
                game,identity=self.panel.bind_scene(fresh[:2])
                fresh=game,identity,fresh[2]
                # 本端收起助手时也只可交焦给它。app.start 仍只获冷启动三元组。
                self.remote_scene=(game,identity)
            else:
                live=app.tools.live
                if live is not None:
                    order.require(self._tool_running(live) and live.remote_scene is not None
                                  and live.remote_scene[1]==scene[1],"原工具已停止或原窗已变化，未交接")
                if live is not None and desktop.gui.IsIconic(scene[0].hwnd):
                    safety.before_restore(*scene)
                else:
                    scene=self.remote_scene=self.panel.bind_scene(scene)
        if body["key"] in ("hotel","rotation"):
            # 核实或启动游戏期间可能已有本端等待，不能交接已撤回或已交出的独立任务。
            order.require(not (app.waiting or self.scheduled or app.pending),"分身已有计划，独立任务未启动。")
            order.require(self.request.get("detail") is not None,"本次请求已交接，不能再次提交。")
        if body["key"]=="hotel":
            # 旅馆不切换独立工具或同步地产状态。
            order.check_hotel_handoff(self.request["detail"],body["settings"])
        else:
            self.tool_snapshot=(app.tools.live,order.switches(app),body["tools"])
            self._settings(body["tools"])
            if body["estate"]:
                app.estate_sent.set()
        # 账号、费用与游戏现场仍在本端读取。此处只恢复主端已冻结的配置，不复制授权对象。
        day=ec.day(int(time.time()))
        order.require(day.isoformat()==body["day"],"已跨游戏日，未执行旧任务")
        app.start(body["key"],plan=body["plan"],settings=body["settings"],trial_rows=body["trial"],
                  long=body["long"],finish_stuck=body["finish"],authorized_day=day,
                  remote_options=(body["style"],body["recover"],fresh),remote_scene=scene)
        if not app.busy:
            self.panel.channel_error(RuntimeError("分身任务未启动"))
            self.fail("后台任务没有开始，请核对安全设置和运行记录。")

    def poll(self):
        """每次循环先独立推进本地工作。即使主页不存在，核对、关窗、工具、排程和收尾仍按原流程运行。"""
        if self.ui.closing or not desktop.session_guard.still_listening(self.panel.lease):
            return
        if not self.panel.lease.alive_now():
            self._contact()
            return
        try:
            self._window()
        except Exception as exc:
            # 本端展示出错不应让后面的接单、停止和查询收尾失去时钟。
            self.panel.channel_error(exc)
        self._contact()
        if self.connected()!=self.last_contact:
            self.last_contact=self.connected()
            try:
                self.panel.paint()
            except Exception as exc:
                self.panel.channel_error(exc)
        try:
            self._publish_busy()
            if self.inquiry and not self.inquiry.is_alive():
                # 只延后读取本次已结束的结果。不可因一次迟到丢掉关窗回执或重新发送请求。
                if not self.panel.lease.alive_now():
                    return
                self.inquiry=None
                # 只有同一项查询的专用回执能够报告成功，未知回执不能落入版本成功分支。
                expected={"version":"version","approve":"approved","inspect":"inspected","close":"closed"}
                kind,text=self.reply if self.reply is not None else (None,None)
                if kind is None or kind not in ("error",expected[self.request["kind"]]):
                    self.panel.channel_error(RuntimeError("分身查询回执缺失或类型不符"))
                    self.close_target=self.version=None
                    kind,text="error","未取得本次查询的有效回执，请核对原窗口。没有重复提交。"
                # 只把窗口和版本的确认交给最初发起的主页。断线期间仅保留已经发生的事实。
                original=self.inquiry_bus is not None and self.inquiry_bus is self.bus
                self.inquiry_bus=None
                if not original and kind in ("inspected","version","approved"):
                    if not self.read_failures:
                        self.panel.channel_error(ConnectionError("分身查询连接已变化"))
                    self.close_target=self.version=None
                    self.finish(False,"主页连接已变化，需要时请重新核对窗口或版本。")
                elif kind=="inspected":
                    game,focus=text
                    width,height=game.size
                    self.panel.window_hint=(game.pid,game.hwnd,game.size)
                    self.send(kind,[width,height,focus])
                    message=f"分身游戏客户区 {width}×{height}，"+("位于分身前台。" if focus else "未在分身前台。")
                    self.finish(True,message)
                elif kind=="closed":
                    self.panel.verified=None
                    self.panel.window_hint=None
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
        except Exception as exc:
            # 已消费的查询不得再次提交。只在未交任务、无工作线程时结清本次查询。
            if (self.request and self.request["kind"] in ("inspect","close","version","approve")
                    and self.inquiry is None):
                self.version=self.close_target=None
                self._request_error(exc)
            else:
                self.panel.channel_error(exc)

    def close(self):
        """销毁界面前停止任务收发。完整释放回执仍通过独立看护管道送达。"""
        try:
            if self.local_event:
                self.local_event.Close()
        finally:
            self.local_event=None
            self.final_activity=None
            self.request=self.data=self.version=self.close_target=None
            self.remote_scene=self.tool_snapshot=None
            self._drop()
