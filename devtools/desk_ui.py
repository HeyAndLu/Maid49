"""两边的阿芙共用分身里的原任务线程。只有本次核实的执行端能操作后台游戏。"""
import os
import queue
import threading
import time
import tkinter as tk
from tkinter import ttk

import desktop
from devtools import desk_game,desk_link as link,desk_theme as theme,session_guard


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
        self.completed=False
        self.ending=False
        self.chosen=self.folder=None
        self.verified=None
        self.buttons=[]
        self._last=None
        self.outcome=None
        # 是否读到画面与是否找到窗口分别记录，当前采样组号只由界面线程更新。
        self.picture_ready=False
        self.sample_count=0
        self.stop_retry=None
        self.host=self.executor=None
        self.live_label=None
        card=owner._card(page,"桌面分身")
        self.label=owner._note(card,"",theme.ROSE)
        if self.lease is None:
            from devtools.desk_host import Host
            self.host=Host(self)
            row=owner._row(card)
            self.open_game=self._button(row,"后台启动游戏",lambda:self.host.start("open"),"Primary")
            self._button(row,"自动登录",self.host.login)
            # 保留登录直达。展开设置只改变可见区域，不发启动、切窗或核对命令。
            self.disclosure=theme.action(row,"更多设置  ▾",self.toggle_options,style="Plain",pad=(6,6))
            self.disclosure.pack(side="left")
            self.options=ttk.Notebook(card)
            session,check,install=(tk.Frame(self.options,bg=theme.PAPER,padx=6,pady=5) for _ in range(3))
            for tab,title in ((session,"分身管理"),(check,"游戏检查"),(install,"安装位置")):
                self.options.add(tab,text="  "+title+"  ")
            manager=owner._row(session)
            self._button(manager,"只开桌面",self.host.blank)
            self._button(manager,"放到后台",lambda:self.host.action(link.BACK),remote=True)
            self._button(manager,"断开分身",lambda:self.host.choose(False),remote=True)
            self._button(manager,"注销桌面",self.host.logout.ask,"Danger")
            owner._note(session,"关主页会保留分身。断开会保留游戏。注销会关闭分身里的全部程序，请先保存进度。")
            inspect=owner._row(check)
            self._button(inspect,"核对分身窗口",lambda:self.host.start("inspect"))
            self._button(inspect,"正常关闭分身游戏",self.host.close_game)
            sample=owner._row(check)
            self._button(sample,"核实后台画面",lambda:self.host.start("proof"))
            self._button(sample,"只开官方启动器",lambda:self.host.start("panel"))
            owner._note(check,"先核对原窗口，再确认关闭。不会强制结束进程。")
            paths=owner._row(install)
            self._button(paths,"选择 Launcher.exe",lambda:self.host.choose_path(0))
            self._button(paths,"选择游戏目录",lambda:self.host.choose_path(1))
            self._button(owner._row(install),"恢复自动查找",lambda:self.host.choose_path(None))
            owner._note(install,"优先自动查找原安装。仅当找不到或有多份时再选择，不用复制游戏。")
            owner._note(card,"在查看器里点「打开阿芙」就能两边一起用。关掉主页，分身继续。"
                             "重开可看进度，两边都能停止。")
            self._say("后台模式共用原安装文件。主桌面的游戏和托盘启动器需先正常退出。"
                      if desktop.elevated(os.getpid()) is True else "使用后台模式前，请以管理员身份打开阿芙。")
        else:
            from devtools.desk_worker import Worker
            self.executor=Worker(self)
            self._button(owner._row(card),"启动或核实游戏",self.executor.open_local,"Primary")
            owner._note(card,"分身阿芙和主页共用一份任务。关窗只收起界面，点停止或按 F9 急停。")
        self.paint()

    def mount_local(self,rail):
        """在分身的常驻右栏直接提供原有游戏入口和连接状态，免去来回切换工具页。"""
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
                self.host.veto or self.host.draining or self.host.logout.active))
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

    def paint(self):
        """只更改本卡片的按钮，不影响已有小工具的独立选择。"""
        free=self.free()
        if self.host:
            self.host.paint()
            self.open_game.configure(text="核实游戏" if self.host.last_seen else "后台启动游戏")
        elif self.live_label is not None:
            self.live_label.configure(text="分身 · 已连主页" if self.executor.connected() else "分身 · 独立运行")
            self.local_open.configure(text="核实游戏" if self.verified else "启动游戏")
        for widget,remote in self.buttons:
            enabled=(self.viewer is not None and not self.host.logout.active if remote
                     else free and not (self.host and (self.host.tools or self.host.waiting)))
            if widget.cget("text")=="只开桌面" and self.viewer is not None:
                enabled=False
            widget.configure(state="normal" if enabled else "disabled")

    @property
    def background(self):
        """仅主界面的「后台」选择才允许下发。子端永远不会递归请求分身。"""
        return self.host is not None and self.host.selected

    def ready(self,action=""):
        """主端启用固定快捷入口。分身仅启动任务监听器，不能根据过往启动状态自动运行。"""
        if self.executor:
            self.executor.ready()
        else:
            self.host.ready(action)

    def signal(self,index):
        """返回系统是否接收本次事件。只重试明确未发送的停止，不推断任务已释放。"""
        if self.viewer is not None:
            try:
                self.viewer.button(index)
                if index==link.STOP:
                    self.stop_retry=None
                return True
            except (OSError,RuntimeError,desktop.pywintypes.error) as error:
                if index==link.STOP and getattr(error,"winerror",None) not in (None,5,6):
                    self.stop_retry=(self.viewer,0,time.monotonic())
                if index==link.STOP and self.host:
                    self.host.brief("未确认停止","未收到停止回执，请在分身内按 F9。",bad=True)
                else:
                    self._say("查看器无响应，请在分身窗口核实状态。",True)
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
        if time.monotonic()<due:
            return
        self.stop_retry=None
        try:
            view.button(link.STOP)
        except (OSError,RuntimeError,desktop.pywintypes.error) as error:
            if index<4 and getattr(error,"winerror",None) not in (None,5,6):
                self.stop_retry=view,index+1,time.monotonic()+index+1
            else:
                self.host.brief("未确认停止","停止信号未送达，请在分身内按 F9。",bad=True)

    def begin(self,*,panel_only=False,sample=False,verify_pid=None):
        """本轮仅允许一个启动线程。识别不到版本、登录或更新时交还子端，不拉起任何游戏任务。"""
        if self.lease is None or not self.free() or not self.lease.alive():
            return
        self.halt=threading.Event()
        self.verified=None
        self.outcome=None
        self.picture_ready=False
        self.sample_count=0
        self.app.status.configure(text="正在核实分身里的游戏",fg=theme.ROSE)
        self._say("正在核对安装位置和桌面归属。在分身窗口按 F9 可停止。")
        self.worker=threading.Thread(target=self._run,args=(self.chosen,self.folder,panel_only,sample,verify_pid),
                                     name="阿芙 · 分身启动",daemon=True)
        try:
            self.worker.start()
        except RuntimeError:
            self.worker=None
            self._say("启动线程未建立，请重新核实。",True)
        self.app.refresh()

    def _run(self,chosen,folder,panel_only,sample,verify_pid):
        """完整执行一次子端请求。最终状态来自已核实的同一窗口，不能由启动器返回值替代。"""
        def log(line):
            """仅将原流程的固定提示写入本窗口的有限消息流。"""
            self.lines.put((line,False))
        def sampling(index):
            """采样线程只投递正整数。空标记区分瞬时进度与日志，避免每组重复写入运行记录。"""
            self.lines.put((index,None))
        try:
            self.lease.phase(0x53)  # Starting
            game=desk_game.open_game(self.halt,log,chosen,folder,panel_only=panel_only,verify_pid=verify_pid)
            if game is None:
                self.lease.phase(0x45)  # Attention，只调起启动器时仍需本人操作。
                self.outcome=True,"已请求打开官方启动器，请点「查看分身」处理登录或更新。"
            else:
                readable=desk_game.confirm_picture(game,self.halt,log)
                self.picture_ready=readable
                self.verified=(game.pid,game.hwnd,game.size)
                self.lease.phase(0x46 if readable else 0x47)  # 已读画面或仅核实窗口，均不表示登录成功。
                if readable:
                    log("已核实分身游戏窗口与 1920×1080 画面。")
                    summary=desk_game.motion(game,self.halt,log,sampled=sampling) if sample else "已读到分身游戏画面。"
                    self.outcome=True,summary
                else:
                    self.outcome=True,"已找到游戏窗口。游戏未在分身前台，画面尚未核实。"
        except Exception as exc:
            warning=desktop.release_warning(exc)
            if warning:
                self.lease.unsafe=True
                self.lease.cancel("未确认松键")
            try:
                if self.lease.alive():
                    self.lease.phase(0x45)
            except (OSError,RuntimeError):
                self.lease.cancel("分身状态未送达")
            text="未核实启动，请检查分身中的游戏目录、系统组件、登录或更新提示。"
            if isinstance(exc,RuntimeError) and not isinstance(exc,desktop.pywintypes.error):
                text=str(exc) or text
            self.outcome=False,warning or text

    def observed(self,game,level):
        """沿用已有的只读窗口元数据，不新增空闲截图或游戏轮询。原窗口消失时撤销就绪提示。"""
        if not self.verified or not self.lease or not self.lease.alive() or self.worker is not None:
            return
        # 游戏正常退出时先销毁窗口，再结束原进程。该请求另有原进程句柄和回执，
        # 仅让出这段时间的状态展示。失败或撤销后仍由下一次观察核实窗口变化。
        executor=self.executor
        if (executor and executor.inquiry is not None and executor.request
                and executor.request["kind"]=="close"):
            return
        current=(game.pid,game.hwnd,game.size) if game is not None else None
        if current!=self.verified or level not in desktop.INPUT_LEVELS:
            # 窗口改变与进程退出不能混为一谈。只按原进程是否存在分类，不截图、不打开或切回游戏。
            try:
                present=self.verified[0] in desktop.game_pids()
            except (OSError,RuntimeError,desktop.pywintypes.error):
                present=None
            self.verified=None
            if self.executor:
                self.executor.recent=None
                self.executor.send("absent",present)
            self._say("原游戏窗口或权限已变化，请在分身内重新核实。",True)
            try:
                self.lease.phase(0x58)
            except (RuntimeError,OSError):
                self.lease.cancel("未能报告窗口变化")

    def poll(self):
        """复用主界面的现有消息时钟。工作线程结束才归还按钮，许可失效先停队列再退出子端。"""
        if self.host:
            try:
                self.host.poll()
                self._retry_stop()
            except Exception as exc:
                self.host.failure(exc)
        elif self.executor:
            self.executor.poll()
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
                    title=desk_game.sample_title(text)
                    self._say(title)
                    self.app.status.configure(text=title,fg=theme.ROSE)
                    if self.executor:
                        self.executor.send("sample",[self.executor.started,text])
                    continue
                self._say(text,bad)
                self.app.log(text,bad)
            # 生产线程确已退出后才判断剩余日志，避免晚到的行覆盖最终结果或误归下一单。
            if finished and self.lines.empty():
                self.worker=None
                if self.executor and self.lease.alive() and not self.app.closing:
                    self.executor.opened()
                self.app.refresh()
        if self.lease is not None and not self.ending and not session_guard.launcher_alive():
            self.ending=True
            self.halt.set()
            self.app.closing=True
            self.app.cancel()

    def stop(self,*,exit_view=False):
        """响应本人明确停止或分身端退出。普通主界面关窗不进入这条路径。"""
        self.halt.set()
        if self.host and self.host.logout.active:
            self.host.logout.cancel()
        if self.viewer is not None:
            if self.host:
                # 仅有空闲查看器且上次许可已经交还时，正常关窗不应伪造一次等待释放。
                # 在途请求、未完成握手或仍有执行端时，退出必须有独立释放回执。
                active=(self.host.draining or self.host.running or self.host.bus is not None or
                        self.host.joining or self.host.tools or self.host.waiting)
                try:
                    active=active or any(self.viewer.state(flag) for flag in (link.ONLINE,link.BUSY,link.JOINING))
                except (OSError,RuntimeError,desktop.pywintypes.error):
                    active=True
                self.host.draining=bool(active or not exit_view)
                self.host.abandon("已撤销后台请求，原任务不会恢复。",signal=False)
                self.host.brief("正在停止","等待分身确认收尾，原任务不会恢复。")
            self.signal(link.STOP)
            if exit_view:
                self.signal(link.EXIT)
        if self.lease is not None:
            self.lease.cancel("子端请求停止")

    def close_ready(self):
        """最后一个任务、工具、启动线程和长期看护都收尾后才允许子端报释放。"""
        app=self.app
        if app.busy or app.pending or app.watch or app.waiting or app.tools.live is not None or self.worker is not None:
            return False
        if self.viewer is not None or self.executor and self.executor.inquiry and self.executor.inquiry.is_alive():
            return False
        # 收尾异常允许本人退出界面，但控制器必须保留“释放未确认”，不能补发一次成功。
        self.completed=not (self.lease is not None and self.lease.unsafe)
        return True

    def teardown(self):
        """主页销毁只释放自身连接。子端正常关闭才报告释放，异常销毁不发送虚假的松键回执。"""
        if self.host:
            self.host.detach()
        else:
            self.stop(exit_view=True)
        if self.executor:
            self.executor.close()
        if self.lease is not None and self.completed:
            if not self.lease.released():
                self.lease.unsafe=True
        if self.viewer is not None:
            self.viewer.dispose()
            self.viewer=None
