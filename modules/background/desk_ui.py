"""两边的阿芙共用分身里的原任务线程。只有本次核实的执行端能操作后台游戏。"""
import os
import queue
import threading
import time
import tkinter as tk
from tkinter import ttk

from modules.control import desktop, safety
from modules.recovery import clicks, retrying
from modules.session.preflight import picture
from modules.session.preflight import desk_game, game_launcher
from modules.background import desk_link as link
from ui import desk_theme as theme
from ui.widgets import set_text
from modules.control import session_guard


class Panel:
    """绑定一份阿芙和本轮分身。Tk 只处理按钮和状态，签名、启动器识别等交给有时限的工作线程。"""

    def __init__(self,owner,page):
        """根据进程的真实角色创建对应卡片，不提供修改会话编号或运行任意程序的入口。"""
        self.app=owner
        self.lease=session_guard.desk
        self.viewer=None
        self.worker=None
        self.halt=threading.Event()
        self.lines=queue.Queue()
        self.channel_lines=queue.SimpleQueue()
        self._executor_closed=False
        self.ending=False
        self.chosen=self.folder=None
        self.verified=None
        self.window_hint=None  # 仅供窗口核对后的按钮和原窗失效观察，不交给输入、核图或关窗。
        self.minimized_hint=None
        self.buttons=[]
        self.blank_button=None
        self._last=None
        self.outcome=None
        # 找到窗口、首帧可读、持续变化三个结果分开。当前采样组号只由界面线程更新。
        self.picture_ready=self.motion_ready=False
        self.sample_count=0
        self.stop_retry=None
        self._poll_error=False
        self.host=self.executor=None
        self.live_label=None
        card=owner._card(page,"分身与游戏")
        self.label=owner._note(card,"",theme.ROSE)
        if self.lease is None:
            from modules.background.desk_host import Host
            self.host=Host(self)
            row=owner._row(card)
            self.open_game=self._button(row,"后台启动游戏",lambda:self.host.start("open"),"Primary")
            self._button(row,"自动登录",self.host.login)
            # 保留登录直达。展开设置只改变可见区域，不发启动、切窗或核对命令。
            self.disclosure=theme.action(row,"更多设置  ▾",self.toggle_options,style="Plain",pad=(6,6))
            self.disclosure.pack(side="left")
            self.options=ttk.Notebook(card,style="Desk.TNotebook")
            session,check,install=(tk.Frame(self.options,bg=theme.PAPER,padx=6,pady=5) for _ in range(3))
            for tab,title in ((session,"分身管理"),(check,"游戏检查"),(install,"安装位置")):
                self.options.add(tab,text="  "+title+"  ")
            manager=owner._row(session)
            self.blank_button=self._button(manager,"只开桌面",self.host.blank)
            self._button(manager,"放到后台",lambda:self.host.action(link.BACK),remote=True)
            self._button(manager,"断开分身",lambda:self.host.choose(False),remote=True)
            owner._note(session,"放到后台，任务继续。断开分身会保留游戏。")
            tk.Frame(session,height=1,bg=theme.LIGHT).pack(fill="x",pady=(4,6))
            owner._note(session,"注销会关闭分身中的游戏和其他程序，请先保存进度。",theme.RED)
            leave=owner._row(session)
            self._button(leave,"注销桌面",self.host.logout.ask,"Danger")
            self._button(leave,"退出助手并注销分身",self.host.exit_assistant,"Danger",remote=True)
            inspect=owner._row(check)
            self._button(inspect,"核对分身窗口",lambda:self.host.start("inspect"))
            self._button(inspect,"正常关闭分身游戏",self.host.close_game)
            sample=owner._row(check)
            self._button(sample,"核实后台画面",lambda:self.host.start("proof"))
            self._button(sample,"只开官方启动器",lambda:self.host.start("panel"))
            owner._note(check,"先核对原窗口，再正常关闭。残留清理开关在「小工具与设置 → 启动与异常恢复」。")
            paths=owner._row(install)
            self._button(paths,"选择 Launcher.exe",lambda:self.host.choose_path(0))
            self._button(paths,"选择游戏目录",lambda:self.host.choose_path(1))
            self._button(owner._row(install),"恢复自动查找",lambda:self.host.choose_path(None))
            owner._note(install,"优先自动查找原安装。仅当找不到或有多份时再选择，不用复制游戏。")
            owner._note(card,"关闭助手主页后任务继续，重开可查看进度。查看器里点「打开阿芙」可在两边操作。")
            owner._note(card,"退出查看器或明确退出助手会注销本次分身。只想收起窗口，请点「放到后台」。",theme.ROSE)
            self._say("后台模式共用原安装文件。主桌面的游戏和托盘启动器需先正常退出。"
                      if desktop.elevated(os.getpid()) is True else "使用后台模式前，请以管理员身份打开阿芙。")
        else:
            from modules.background.desk_worker import Worker
            self.executor=Worker(self)
            self._button(owner._row(card),"启动或核实游戏",self.executor.open_local,"Primary")
            owner._note(card,"分身阿芙和主页共用一份任务。关窗只收起界面，点停止或按 F9 急停。")
        self.paint()

    def mount_local(self,rail):
        """在分身的常驻右栏直接提供原有游戏入口和连接状态，免去来回切换分身页。"""
        row=tk.Frame(rail,bg=theme.PAPER)
        row.pack(fill="x",pady=(0,10))
        self.live_label=tk.Label(row,bg=theme.PAPER,fg=theme.ROSE,font=(theme.FONT,-13,"bold"))
        self.live_label.pack(side="left")
        self.local_open=theme.action(row,"启动游戏",self.executor.open_local,style="Primary",pad=(8,6))
        self.local_open.pack(side="right")
        self.buttons.append((self.local_open,False))
        self.paint()

    def toggle_options(self):
        """收放分身设置并保留上次选中的标签，不改变连接状态。"""
        if self.options.winfo_manager():
            self.options.pack_forget()
            self.disclosure.configure(text="更多设置  ▾")
        else:
            self.options.pack(fill="x",pady=(4,1))
            self.disclosure.configure(text="收起设置  ▴")

    def _button(self,row,title,action,style="Soft",*,remote=False):
        """添加受本卡片控制的按钮。查看和置底在主任务按钮被锁定时仍然可用。"""
        widget=theme.action(row,title,action,style=style,pad=(7,6))
        widget.pack(side="left",padx=(0,6))
        self.buttons.append((widget,remote))
        return widget

    def _say(self,text,bad=False):
        """只更新固定状态词，不把完整路径和底层异常写入记录。"""
        if (text,bad)!=self._last:
            self.label.configure(text=text,fg=theme.RED if bad else theme.ROSE)
            self._last=text,bad

    @property
    def occupied(self):
        """分身闲置时主端仍能选任务；断开、准备和执行期间禁止改投另一个桌面。"""
        return (self.worker is not None or self.ending or bool(self.executor and self.executor.inquiry)
                or bool(self.host and (self.host.syncing or self.host.leaving or
                self.host.veto or self.host.awaiting_release or self.host.logout.active or self.host.exiting_view))
                or self.viewer is not None and not self.background)

    @property
    def can_stop(self):
        """主端有查看器或子端仍然接入时，始终开放右下角停止按钮。"""
        return (self.viewer is not None or self.lease is not None or self.worker is not None
                or bool(self.host and self.host.logout.active))

    def free(self):
        """已有主任务、独立工具、等待计划、未清队列或正在收尾时不换执行器。"""
        app=self.app
        tools=getattr(app,"tools",None)
        return not (self.occupied or app.offline or app.closing or app.busy or app.pending or
                    app.waiting or app.watch or (tools and tools.live is not None))

    def paint_game_buttons(self):
        """只更新游戏按钮文字，保留原回调和启用状态。收到窗口变化时无需重画整页。"""
        if self.host:
            if self.host.controls is not None:
                set_text(self.host.play,"核实游戏" if self.host.window_seen else "启动游戏")
            set_text(self.open_game,"核实游戏" if self.host.window_seen else "后台启动游戏")
        elif self.live_label is not None:
            set_text(self.local_open,"核实游戏" if self.verified or self.window_hint else "启动游戏")

    def paint(self):
        """只更改本卡片的按钮，不影响已有小工具的独立选择。"""
        free=self.free()
        if self.host:
            self.host.paint()
        elif self.live_label is not None:
            set_text(self.live_label,"分身 · 已连主页" if self.executor.connected() else "分身 · 独立运行")
        self.paint_game_buttons()
        for widget,remote in self.buttons:
            enabled=(self.viewer is not None and not self.host.logout.active and not self.host.exiting_view if remote
                     else free and not (self.host and (self.host.tools or self.host.waiting)))
            # 已有查看器时阻止另开桌面。只核对本控件和连接状态，不依赖可变的按钮文字。
            if widget is self.blank_button and self.viewer is not None:
                enabled=False
            state="normal" if enabled else "disabled"
            if str(widget.cget("state"))!=state:
                widget.configure(state=state)

    @property
    def background(self):
        """仅主界面的「后台」选择才允许下发。子端永远不会递归请求分身。"""
        return self.host is not None and self.host.selected

    def ready(self,action=""):
        """主端启用固定快捷入口。分身仅启动任务监听器，不能根据过往启动状态自动运行。"""
        try:
            if self.executor:
                self.executor.ready()
            else:
                self.host.ready(action)
                if not self.app.offline:
                    self.app.detect()
        except Exception as exc:
            self.channel_error(exc)
            raise

    def channel_error(self,error):
        """通道没有本局判定帧。只经公共层记录本端文字，避免碰 Tk、重连回发或触发游戏输入。"""
        def log(text,*_):
            self.channel_lines.put(text)
        try:
            clicks.channel_failed(error,log)
        except Exception:
            # 诊断故障也必须继续执行原先的停止、撤单和释放。不能用原始异常补写。
            self.channel_lines.put("分身异常诊断未完成，请查看本端状态。")

    def signal(self,index):
        """返回系统是否接收本次事件。只重试明确未发送的停止，不推断任务已释放。"""
        if self.viewer is not None:
            try:
                self.viewer.button(index)
                if index==link.STOP:
                    self.stop_retry=None
                return True
            except Exception as error:
                if index==link.STOP and getattr(error,"winerror",None) not in (None,5,6):
                    due=link.desk_lease.read_due(1)
                    if due is not None:
                        self.stop_retry=(self.viewer,1,due)
                self.channel_error(error)
                try:
                    if index==link.STOP and self.host:
                        self.host.brief("未确认停止","未收到停止回执，请在分身内按 F9。",bad=True)
                    else:
                        self._say("查看器无响应，请在分身窗口核实状态。",True)
                except Exception as display_error:
                    self.channel_error(display_error)
        return False

    def _retry_stop(self):
        """只对原查看器再次申请未送达的停止。使用界面时钟，不阻塞按钮，不响应旧单的迟到回调。"""
        if not self.stop_retry:
            return
        view,index,due=self.stop_retry
        if (view is not self.viewer or not self.host or not self.host.draining
                or view.process.poll() is not None or view.state(link.REPORT)):
            self.stop_retry=None
            return
        if link.desk_lease._ticks()<due:
            return
        self.stop_retry=None
        try:
            view.button(link.STOP)
        except Exception as error:
            due=link.desk_lease.read_due(index+1,deadline=self.host.drain_until)
            if due is not None and getattr(error,"winerror",None) not in (None,5,6):
                self.stop_retry=view,index+1,due
            else:
                self.host.brief("未确认停止","停止信号未送达，请在分身内按 F9。",bad=True)

    @staticmethod
    def first_window(stop,*,allow_iconic=False):
        """先固定本桌面唯一窗口，不让枚举后的首次平移导致重新挑选另一个进程。"""
        games=desktop.game_pids()
        if len(games)!=1:
            raise RuntimeError("未找到唯一的分身游戏")
        return desk_game._visible_game(stop,next(iter(games)),allow_iconic=allow_iconic)

    @staticmethod
    def window_identity(game):
        """首次完整核实之前只冻结原进程和文件元数据。最终许可仍须由公共客户端核实。"""
        path,created=game_launcher._image(game.pid)
        game_launcher._local(path,desktop.PROCESS)
        return game.pid,game.hwnd,created,*game_launcher._meta(path.stat())

    def bind_scene(self,previous=None,*,original=None,log=None,on_move=None):
        """只在本次分身核实原局。界面线程仅快查身份，核图线程另等拖动结束并重验签名。"""
        if self.lease is None or session_guard.desk is not self.lease:
            raise RuntimeError("本次分身已变化，未交接原窗口")
        self.lease.check()
        expected=previous[0] if previous is not None else original
        if expected is None:
            expected=self.first_window(threading.Event())
        bound=previous[1] if previous is not None else self.window_identity(expected)
        if original is not None and ((original.pid,original.hwnd,original.size)!=
                                     (expected.pid,expected.hwnd,expected.size)):
            raise RuntimeError("核图前原游戏进程、窗口或尺寸已变化")
        if log is not None:
            deadline=time.monotonic()+20
            self.halt._maid49_window_identity=bound
            if self.halt.is_set():
                raise desktop.Stopped("已取消分身画面核实")
            # 重绑只读原窗口，不恢复最小化、不申请前台，也不把旧画面交给新原点。
            current=desktop.Game.inspect(expected.hwnd)
            if current!=expected:
                if on_move is not None:
                    deadline=on_move()
                expected=desktop.rebind_game(expected,current,self.halt,log,allow=True,deadline=deadline)
        # 枚举和核文件之间可能再次平移。界面只快查，核图线程按公共间隔补读，共用原截止。
        for attempt in range(retrying.MAX_RETRIES+1):
            try:
                game=desktop.locate(expected_game=expected)
                identity=safety.client(game,hash_file=False).identity
                break
            except desktop.WindowMoved as exc:
                if not attempt:
                    self.channel_error(exc)
                delay=retrying.retry_delay(attempt+1)
                if delay is None:
                    raise
                latest=desktop.Game.inspect(expected.hwnd)
                if ((latest.pid,latest.hwnd,latest.size)!=(expected.pid,expected.hwnd,expected.size)
                        or self.window_identity(latest)!=bound):
                    raise
                self.lease.check()
                if log is None:
                    expected=latest
                    continue
                if on_move is not None:
                    deadline=on_move()
                if time.monotonic()+delay>=deadline:
                    raise
                game_launcher._wait_checked(self.halt,delay)
                self.lease.check()
                expected=desktop.rebind_game(expected,latest,self.halt,log,allow=True,deadline=deadline)
        level=desktop.input_level(game)
        if (game.size!=desktop.SIZE or desktop.game_pids()!={game.pid} or level not in desktop.INPUT_LEVELS
                or expected.size!=game.size or not session_guard.unlocked()):
            raise RuntimeError("原游戏窗口、分身桌面或输入权限未核实")
        if bound!=identity:
            raise RuntimeError("原游戏进程或文件已变化，未交接")
        if log is None and self.app.privacy.level in ("unknown","game_admin"):
            # 启动期间常规页眉轮询暂停。只在界面快查已核准原窗时纠正旧读数，
            # 避免 input_ready 仍按上一次探测拒绝。实际执行端照常独立核权。
            try:
                self.app.privacy.show_level(level)
            except Exception as error:
                self.channel_error(error)
        self.lease.check()
        if log is not None and self.halt.is_set():
            raise desktop.Stopped("已取消分身画面核实")
        return game,identity

    def begin(self,*,panel_only=False,sample=False,verify_pid=None,scene=None,handoff_only=False,restore_scene=None,
              handoff_focus=False,start_wait=None):
        """本轮仅允许一个启动线程。识别不到版本、登录或更新时交还子端，不拉起任何游戏任务。"""
        if self.lease is None or not self.free() or not self.lease.alive_now():
            return
        self.halt=threading.Event()
        if restore_scene is not None:
            if scene is not None or panel_only or sample or restore_scene[0].pid!=verify_pid:
                raise RuntimeError("最小化原窗与本次接单不符，未交接")
            self.halt._maid49_restore_window=restore_scene
        self.verified=None
        self.window_hint=None
        self.minimized_hint=None
        self.outcome=None
        self.picture_ready=self.motion_ready=False
        self.sample_count=0
        try:
            self.app.status.configure(text="正在核实分身里的游戏",fg=theme.ROSE)
            self._say("正在核对安装位置和桌面归属。在分身窗口按 F9 可停止。")
        except Exception as error:
            self.channel_error(error)
        args=(self.chosen,self.folder,panel_only,sample,verify_pid,scene,handoff_only,handoff_focus)
        self.worker=threading.Thread(target=self._run,args=args,name="阿芙 · 分身启动",daemon=True)
        try:
            if start_wait is not None:
                self.halt._maid49_start_wait=start_wait
            self.worker.start()
        except Exception as exc:
            self.channel_error(exc)
            if self.worker.ident is None:
                vars(self.halt).pop("_maid49_start_wait",None)
                self.worker=None
                self._say("启动线程未建立，请重新核实。",True)
        self.app.refresh()

    def _picture_window(self,game,log,scene):
        """只采纳本次启动线程新取得的冷启动凭据。此前单独打开过游戏，此时也属于已有窗口。"""
        self.lease.check()
        if self.halt.is_set():
            raise desktop.Stopped("已取消分身画面核实")
        opened=getattr(self.halt,"_maid49_opened",None)
        boot=getattr(self.halt,"_maid49_boot",None)
        if opened is not None:
            if scene is not None or boot is None:
                raise RuntimeError("分身本轮启动凭据冲突或不完整，未交接")
            scene=(opened,getattr(self.halt,"_maid49_opened_identity",None))
        elif boot is not None:
            raise RuntimeError("缺少本轮实际启动的游戏原窗，未交接")
        game,identity=self.bind_scene(scene,original=game,log=log)
        return game,identity,boot

    def _motion_result(self,report):
        """本端核实采样数据，只把公共判定和展示文字交给通信层。文案变化不影响判定。"""
        if type(report) is picture.MotionResult:
            readable,changed,seconds=report.readable,report.changed,report.seconds
            # 每次变化必须有相邻两组可读画面。具体通过条件只由公共核图层定义。
            if (all(type(n) is int for n in (readable,changed,seconds)) and seconds>=0
                    and 0<=readable<=picture.SAMPLE_COUNT and 0<=changed<=max(0,readable-1)):
                verified,summary=report.verified,report.text
                if type(verified) is bool and type(summary) is str:
                    # 画面可读但静止仍为未通过。缺组已由采样端在第一次确定不足时报告。
                    return verified,"首帧可读，连续观察结束。"+summary
        self.channel_error(ValueError("分身连续核图返回的采样计数或状态无效"))
        return False,"首帧可读，未核实连续采样计数和画面变化。"

    def _read_picture(self,game,identity,log,sample,sampling):
        """核图返回时再取本次原窗。期间换过原点就作废该轮，稳定后只重读，不重启游戏。"""
        # 沿用原窗交接的 20 秒等待预算，避免拖动不断续期。读图本身仍受公共层时限约束。
        until=None
        def moved():
            """移回原点也不能沿用移动前的样本。第一次观测到移动时固定本轮重绑截止。"""
            nonlocal shifted,until
            shifted=True
            if until is None:
                until=time.monotonic()+20
            return until
        while True:
            shifted=False
            readable=picture.confirm_picture(game,self.halt,log)
            latest,_=self.bind_scene((game,identity),log=log,on_move=moved)
            report=None
            if not shifted and latest==game and readable and sample:
                report=picture.motion(game,self.halt,log,sampled=sampling)
                latest,_=self.bind_scene((game,identity),log=log,on_move=moved)
            if not shifted and latest==game:
                return latest,readable,report
            if time.monotonic()>=moved():
                raise RuntimeError("原窗口仍在移动，本轮未核实稳定画面")
            game=latest
            log("原窗位置已更新，旧画面作废，重新核实当前画面。")

    def _run(self,chosen,folder,panel_only,sample,verify_pid,scene,handoff_only,handoff_focus):
        """只在子端交接本次核实的原窗。二元组为已有窗口，三元组另有真实冷启动凭据。"""
        def log(line):
            """仅将原流程的固定提示写入本窗口的有限消息流。"""
            self.lines.put((line,False))
        def sampling(index):
            """采样线程只投递正整数。空标记区分瞬时进度与日志，避免每组重复写入运行记录。"""
            self.lines.put((index,None))
        try:
            self.lease.phase(0x53)  # Starting
            if scene is not None:
                if panel_only or verify_pid!=scene[0].pid:
                    raise RuntimeError("接手原局的核查参数已变化")
                # 启动核查内部的 locate 同样限定原窗口。接手凭据绝不能变成新开的游戏。
                scene=self.bind_scene(scene,log=log)
                self.halt._maid49_scene_window=scene
            pending=getattr(self.halt,"_maid49_restore_window",None)
            game=desk_game.open_game(self.halt,log,chosen,folder,panel_only=panel_only,verify_pid=verify_pid,
                                     handoff_focus=handoff_only and not sample and handoff_focus)
            if pending is not None:
                if (game is None or (game.pid,game.hwnd)!=(pending[0].pid,pending[0].hwnd)
                        or game.size!=desktop.SIZE or getattr(self.halt,"_maid49_restore_window",None) is not None):
                    raise RuntimeError("还原后未核实原游戏，未交接任务")
                scene=game,pending[1]
                self.halt._maid49_scene_window=scene
                log("已还原并重新核实原游戏窗口和客户区")
            if game is None:
                if not panel_only:
                    raise RuntimeError("未取得本次要核实的游戏原窗，未交接任务")
                self.lease.phase(0x45)  # Attention，只调起启动器时仍需本人操作。
                self.outcome=True,"已请求打开官方启动器，请点「查看分身」处理登录或更新。",None
            else:
                game,identity,boot=self._picture_window(game,log,scene)
                # 正式任务和工具由自己的看护处理焦点、遮挡、取图与回读。此时只交接原窗，
                # 不先等另一轮前台、双帧和暗场补读，也不能发出已读到画面的 0x46 回执。
                if handoff_only and not sample:
                    self.verified=(game.pid,game.hwnd,game.size)
                    self.lease.phase(0x47)
                    handoff=(game,identity,boot) if boot is not None else (game,identity)
                    self.outcome=True,"已核实分身游戏窗口，画面由本次任务或工具核对。",handoff
                    return
                game,readable,report=self._read_picture(game,identity,log,sample,sampling)
                self.picture_ready=readable
                self.verified=(game.pid,game.hwnd,game.size)
                if not readable:
                    self.channel_error(RuntimeError("分身启动画面未核实"))
                    summary="已找到分身游戏窗口，未在时限内核实可读画面。"
                elif sample:
                    self.motion_ready,summary=self._motion_result(report)
                else:
                    summary="已读到分身游戏画面。"
                confirmed=readable and (not sample or self.motion_ready)
                self.lease.phase(0x46 if confirmed else 0x47)
                if confirmed:
                    log("已核实分身游戏窗口与 1920×1080 画面。")
                # 单独打开或连续核图只答复检查结果，绝不把启动凭据留给后续请求。
                self.outcome=True,summary,None
        except Exception as exc:
            warning=desktop.release_warning(exc)
            if warning:
                self.lease.unsafe=True
                self.lease.cancel("未确认松键")
            if warning or not (self.halt.is_set() and isinstance(exc,desktop.Stopped)):
                # 启动器已在本次运行记录中写成的原异常只引用一次。新异常或松键告警始终另报。
                from modules.recovery import failure_scene
                note=failure_scene.recorded(exc)
                if warning or not note or note.code not in ("exception","terminal"):
                    self.channel_error(exc)
                else:
                    log("启动异常 · 详见原始启动记录 "+note.stamp)
            try:
                if self.lease.alive():
                    self.lease.phase(0x45)
            except Exception as error:
                self.channel_error(error)
            text=safety.error_text(exc)
            self.outcome=False,warning or text,None
        finally:
            # 本单启动线程不再持有核图身份。任务只接收 Worker 再次核实的绑定。
            for key in ("_maid49_scene_window","_maid49_window_identity","_maid49_opened",
                        "_maid49_opened_identity","_maid49_boot","_maid49_start_wait","_maid49_client_start"):
                vars(self.halt).pop(key,None)

    def observed(self,game,level,*,minimized=None):
        """沿用已有的只读窗口元数据，不新增空闲截图或游戏轮询。原窗口消失时撤销就绪提示。"""
        original=self.verified or self.window_hint
        if not original or not self.lease or not self.lease.alive_now() or self.worker is not None:
            return
        # 游戏正常退出时先销毁窗口，再结束原进程。该请求另有原进程句柄和回执，
        # 仅让出这段时间的状态展示。失败或撤销后仍由下一次观察核实窗口变化。
        executor=self.executor
        if (executor and executor.inquiry is not None and executor.request
                and executor.request["kind"]=="close"):
            return
        if minimized==original[1]:
            # 这里只接收本轮 UI 枚举的唯一原窗口。占位尺寸和原点只用于显示，永不作为操作许可。
            if (desktop.gui.IsWindow(minimized) and desktop.gui.IsIconic(minimized)
                    and desktop.win32process.GetWindowThreadProcessId(minimized)[1]==original[0]):
                if self.minimized_hint!=original:
                    self.minimized_hint=self.window_hint=original
                    self.verified=None
                    if self.executor:
                        self.executor.send("absent","minimized")
                    self._say("原游戏已最小化，启用自动切回的任务会先还原。")
                return
        current=(game.pid,game.hwnd,game.size) if game is not None else None
        if self.minimized_hint is not None:
            self.minimized_hint=None
            if current==original and level in desktop.INPUT_LEVELS and self.executor:
                self.executor.send("absent","restored")
        if current!=original or level not in desktop.INPUT_LEVELS:
            if self.verified:
                self.channel_error(RuntimeError("分身原窗或权限变化"))
            # 窗口改变与进程退出不能混为一谈。只按原进程是否存在分类，不截图、不打开或切回游戏。
            try:
                present=original[0] in desktop.game_pids()
            except Exception as error:
                self.channel_error(error)
                present=None
            self.window_hint=None
            if self.verified:
                self.verified=None
                try:
                    self.lease.phase(0x58)
                except Exception as error:
                    self.channel_error(error)
            if self.executor:
                self.executor.send("absent",present)
            self.paint_game_buttons()
            self._say("原游戏窗口或权限已变化，请在分身内重新核实。",True)

    def poll(self):
        """不能让一次异常跳过 app.pump 的下一次调度。先处理撤销，再推进独立通道和展示。"""
        try:
            if self.lease is not None and not self.ending and not session_guard.still_listening(self.lease):
                self.ending=True
                self.halt.set()
                # F9 或明确停止已锁存自己的首因，只有启动器单独退出时才补上这个原因。
                if self.lease.f9_requested:
                    self.lease.cancel("子桌面 F9")
                else:
                    self.lease.cancel("启动器已退出",error=RuntimeError("本次分身启动器已退出"))
                session_guard.mark_lease_stopped(self.app.stop,self.lease)
                self.app.closing=True
                self.app.cancel()
            elif self.lease is not None and not self.ending:
                # 手动关闭主页不影响原管道。控制通道真正消失时，先保护已接任务和终态。
                issue=self.lease.take_display_error()
                if issue is not None:
                    self.channel_error(issue)
                if (self.lease.finished_offline() and not self.app.closing and not self.app.busy
                        and not self.app.waiting and not self.app.pending and not self.app.watch
                        and not self.app.tools.live and self.worker is None
                        and self.executor and not self.executor._occupied()):
                    self.ending=True
                    self.halt.set()
                    self.lease.cancel("子端停止")
                    self.app.closing=True
            self._poll()
        except Exception as exc:
            # 同一持续故障只交一次首因。已出队的通知和操作不重新投递。
            if not self._poll_error:
                self.channel_error(exc)
            self._poll_error=True
        else:
            self._poll_error=False
        finally:
            if self.lease is not None and self.ending:
                try:
                    self.lease.report_failure()
                except Exception as exc:
                    self.channel_error(exc)

    def _poll(self):
        """工作线程退出后才归还按钮。展示故障不能干扰独立的停止回执。"""
        if self.host:
            try:
                self.host.poll()
            except Exception as exc:
                self.host.failure(exc)
            # 先收已经到达的原回执。即使状态读取失败仍须落实原截止，且不得在超时后重发停止。
            try:
                self.host.check_drain()
                self._retry_stop()
            except Exception as exc:
                self.host.failure(exc)
        elif self.executor:
            self.executor.poll()
        # 版本核对和启动各有工作线程。每轮最多八条，先推进停止和许可，再显示本端文字。
        for _ in range(8):
            try:
                text=self.channel_lines.get_nowait()
            except queue.Empty:
                break
            try:
                self.app.log(text,True,local_only=True)
            except Exception as exc:
                # 诊断自身的展示失败不能再写回同一个消息队列。
                link.desk_lease.startup_error(exc)
                break
        if self.worker is not None:
            finished=not self.worker.is_alive()
            # 启动器日志也在界面线程显示。每轮最多 16 条，约留三分之二的 60 毫秒给信号和其他回执。
            until=time.monotonic()+.020
            for index in range(16):
                if index and time.monotonic()>=until:
                    break
                try:
                    text,bad=self.lines.get_nowait()
                except queue.Empty:
                    break
                if bad is None:
                    # 消息按原顺序处理，终态之后不会再发布旧组号。主界面不在线也保留当前进度。
                    self.sample_count=text
                    if self.executor:
                        self.executor.send("sample",[self.executor.started,text])
                    title=picture.sample_title(text)
                    self._say(title)
                    self.app.status.configure(text=title,fg=theme.ROSE)
                    continue
                self._say(text,bad)
                self.app.log(text,bad)
            # 生产线程确已退出后才判断剩余日志，避免晚到的行覆盖最终结果或误归下一单。
            if finished and self.lines.empty():
                self.worker=None
                if self.executor and self.lease.alive() and not self.app.closing:
                    self.executor.opened()
                else:
                    self.outcome=None
                self.app.refresh()

    def stop(self,*,exit_view=False):
        """响应本人明确停止或分身端退出。普通主界面关窗不进入这条路径。"""
        self.halt.set()
        if self.lease is not None:
            self.lease.cancel("子端请求停止")
        # 注销弹窗销毁、日志与控件回填都可能阻塞。先锁存撤权并告知原查看器。
        if self.host and self.host.logout.active:
            self.host.logout.approval=None
        sent=self.signal(link.STOP) if self.viewer is not None else False
        if exit_view and self.viewer is not None:
            self.signal(link.EXIT)
        if self.host:
            self.host.shortcut=None
            self.host.view_turn+=1
            if self.host.logout.active:
                try:
                    self.host.logout.cancel()
                except Exception as exc:
                    self.channel_error(exc)
        if self.viewer is None:
            return
        if self.host:
            active=(not exit_view or self.host.awaiting_release or self.host.running or self.host.bus is not None
                    or self.host.joining or self.host.tools or self.host.waiting)
            try:
                active=active or any(self.viewer.state(flag) for flag in (link.ONLINE,link.BUSY,link.JOINING))
            except Exception as exc:
                self.channel_error(exc)
                active=True
            if active:
                self.host.begin_drain()
            try:
                self.host.abandon("已撤销后台请求，原任务不会恢复。")
                if sent:
                    self.host.brief("正在停止","等待分身确认收尾，原任务不会恢复。")
            except Exception as exc:
                self.channel_error(exc)

    def close_ready(self):
        """最后一个任务、工具、启动线程和长期看护都收尾后才允许子端报释放。"""
        app=self.app
        if app.busy or app.pending or app.watch or app.waiting or app.tools.live is not None or self.worker is not None:
            return False
        # 已提交的注销仍由同一消息循环有界回读，不能在结果到达之前销毁原观察对象。
        if self.host and self.host.logout.active:
            return False
        if self.viewer is not None or self.executor and self.executor.inquiry and self.executor.inquiry.is_alive():
            return False
        # 原查看器限时等松键回执。完成上述核对就关闭订单并交回证明，不等 Tk 销毁全部子控件。
        if self.executor:
            self._close_executor(report=True)
        return True

    def _close_executor(self,*,report):
        """只收尾一次。仅正常关停可申请回执，控制管道仍须核实看护退出、F9 和实际松键。"""
        if self._executor_closed:
            return
        self._executor_closed=True
        self.app.stop.set()
        self.stop(exit_view=True)
        try:
            self.executor.close()
            if report and not self.lease.unsafe and not self.lease.released():
                raise RuntimeError("分身释放回执未确认")
        except Exception as exc:
            # 已送达与否可能不明。保留原异常，销毁回调不补发。
            self.lease.unsafe=True
            self.channel_error(exc)

    def teardown(self):
        """主页只交还连接。未经过正常关停检查的子端只撤权和清理，不报告释放。"""
        if self.host:
            self.host.detach()
        elif self.executor:
            self._close_executor(report=False)
        if self.viewer is not None:
            self.viewer.dispose()
            self.viewer=None
