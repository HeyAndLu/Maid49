"""主桌面人工确认的单次注销。只操作系统报告的本人子会话，不接收命令行、任务队列或外部指定的编号。"""
import ctypes as c
from ctypes import wintypes as w
import os
import tkinter as tk

from modules.control import desktop
from modules.background import desk_bus, desk_lease as win, desk_link as link
from ui import desk_theme as theme
from modules.control import session_guard

# 只向本机终端服务提交一次异步注销。枚举用于核对旧会话是否消失，不用于选取目标。
_logoff=win._api(win._wts,"WTSLogoffSession",w.BOOL,w.HANDLE,w.DWORD,w.BOOL)
_enumerate=win._api(win._wts,"WTSEnumerateSessionsW",w.BOOL,w.HANDLE,w.DWORD,w.DWORD,
                    c.POINTER(win._PTR),win._DWORDP)
# WTS_CONNECTSTATE_CLASS 的活动和断开状态。其他状态都不能作为已登录的目标。
_ACTIVE,_DISCONNECTED=0,4
# 查看器有 5.5 秒等松键，给控件和系统合计 12 秒返回断开状态。实机空桌面注销已用约 22 秒。
# 提交后最多观察 90 秒，给游戏退出和 Windows 收尾留余量。每 350 毫秒只读核对，永不补发。
_RELEASE_MS,_OBSERVE_MS,_SAMPLE_MS=12000,90000,350
# 较慢的注销每 5 秒更新一次提示，不把每次系统轮询写到运行记录。
_NOTICE_MS=5000
# 沿用注销核对已有的临时忙、超时及服务暂不可用错误。身份或权限不符不走补读。
_TRANSIENT_READ=(21,121,170,1237,1460,1722,1723)


class _Info(c.Structure):
    """Windows x64 的 WTSINFOEXW 第一级前缀。按 SDK 取值并按原生边界对齐到登录时间。"""
    # 外层 Level 后为 8 字节对齐的联合体。三个固定数组的长度均含末尾的空字符。
    _fields_=[("level",w.DWORD),("padding",w.DWORD),("session",w.DWORD),("state",w.DWORD),
              ("flags",w.LONG),("station",w.WCHAR*33),("name",w.WCHAR*21),("domain",w.WCHAR*18),
              ("logon",c.c_longlong)]


class _Session(c.Structure):
    """Windows WTS_SESSION_INFOW 的枚举项。只看编号和连接状态，不解引用站名。"""
    _fields_=[("session",w.DWORD),("station",win._PTR),("state",w.DWORD)]


def _query(session,field):
    """读取一个本机 WTS 字段。只返回当次比对所需的状态与登录时间，或未经截断的身份字段。"""
    p,n=win._PTR(),w.DWORD()
    win._require(win._info(None,session,field,c.byref(p),c.byref(n)))
    try:
        if not p.value:
            raise RuntimeError("无法读取会话资料。")
        if field==25:  # WTSSessionInfoEx。登录时间用于识别会话号复用。
            if c.sizeof(win._PTR)!=8 or n.value<c.sizeof(_Info):
                raise RuntimeError("系统未返回完整的登录记录。")
            info=_Info.from_address(p.value)
            if info.level!=1 or info.session!=session or info.logon<=0:
                raise RuntimeError("登录记录已变化，请重新查看分身。")
            return info.state,info.logon
        # WTSUserName=5、WTSDomainName=7 以 UTF-16 空字符结束。仅在内存比较，不写日志。
        if field not in (5,7) or n.value<2 or n.value%2:
            raise RuntimeError("无法核对分身用户。")
        value=c.wstring_at(p,n.value//2)
        if not value.endswith("\0") or "\0" in value[:-1]:
            raise RuntimeError("分身用户信息不完整。")
        return value[:-1].casefold()
    finally:
        win._free_info(p)


def _snapshot(*,leaving=None):
    """核实本人子会话。只有已授权的原窗从活动转断开时才返回待复核，绝不修改注销目标。"""
    here=win._session(os.getpid())
    if (session_guard.desk is not None or not win.is_console() or not win._interactive(here)
            or not session_guard.launcher_alive() or desktop.elevated(os.getpid()) is not True):
        raise RuntimeError("请在已解锁的主桌面以管理员身份打开阿芙。")
    child=desk_bus.current_child()
    if child is None:
        raise RuntimeError("当前没有可注销的分身桌面。")
    if child==here or not 0<child<=0x7fffffff:  # 排除系统、控制台及 WTS 的特殊编号。
        raise RuntimeError("分身编号无效。")
    state,stamp=_query(child,25)
    user=_query(here,5)
    if not user or _query(child,5)!=user or _query(child,7)!=_query(here,7):
        raise RuntimeError("主桌面与分身的用户或域不一致，未提交注销。")
    latest,latest_stamp=_query(child,25)
    if latest_stamp!=stamp:
        raise RuntimeError("分身登录记录已改变，未提交注销。")
    if desk_bus.current_child()!=child or here!=win._console():
        raise RuntimeError("原分身或控制台已改变，未提交注销。")
    identity=(here,child,stamp)
    # 两次查询之间可能正好完成断开。仅待原操作稳定，不能从这次变化直接获得提交许可。
    if leaving==identity and state==_ACTIVE and latest==_DISCONNECTED:
        return identity,None
    if state not in (_ACTIVE,_DISCONNECTED) or latest!=state:
        raise RuntimeError("分身连接状态已改变，请重新查看。")
    return identity,state


def _reserve():
    """持有与本机查看器同名的互斥对象，防止断开后其他副本在提交前重新接入。返回本次句柄。"""
    name="Global\\LocalDesk.Viewer.v1."+win._sid(win._process())
    handle=desktop.win32event.CreateMutex(None,False,name)
    if desktop.win32api.GetLastError()==183:  # ERROR_ALREADY_EXISTS，其他查看器正在使用本用户的连接。
        handle.Close()
        raise RuntimeError("已有查看器在使用分身，请先回到原窗口。")
    return handle


def _gone(target):
    """原控制台活动且旧编号已消失才返回真，仍可见返回假，系统枚举不完整返回空。"""
    here,child,_=target
    if win._console()!=here:
        raise RuntimeError("主桌面已切换，不能确认注销结果。")
    current=desk_bus.current_child()
    if current is not None:
        if current!=child:
            raise RuntimeError("分身已变化，不能确认原分身注销结果。")
        return False
    p,n=win._PTR(),w.DWORD()
    # 本机服务器，保留参数必须为 0，WTS_SESSION_INFO 接口版本为 1。
    win._require(_enumerate(None,0,1,c.byref(p),c.byref(n)))
    try:
        if not p.value or not n.value:
            return None
        rows=c.cast(p,c.POINTER(_Session))
        states={rows[i].session:rows[i].state for i in range(n.value)}
        if here not in states:
            return None
        return states[here]==_ACTIVE and child not in states
    finally:
        win._free_info(p)


class SignOut:
    """主界面的一次性确认、释放、提交和核实流程。每次由界面时钟推进一步，关闭应用即撤销未提交项。"""

    def __init__(self,host):
        """绑定唯一的操作界面，不从配置恢复历史授权。"""
        self.host=host
        self.panel=host.panel
        self.app=host.app
        self.phase=""
        self.target=self.view=self.dialog=self.hold=None
        self.approval=None  # 仅本次确认持有的原登录与截止时间。撤销和提交均先消耗。
        self.deadline=self.next_read=self.absent=self.next_notice=0
        self.read_failures=0
        self.with_worker=self.detached=False

    @property
    def active(self):
        """确认开始至回读结束期间暂占主任务入口。"""
        return bool(self.phase)

    def _idle(self):
        """不依赖已被本操作占用的 free 标志，复核主端没有排程、工具、待发任务或待收尾的许可。"""
        h,a=self.host,self.app
        if (a.offline or a.closing or a.busy or a.pending or a.watch or a.waiting or a.tools.live is not None
                or h.running or h.syncing or h.leaving or h.sent or h.tools or h.waiting or h.draining or h.veto or h.pending_version
                or h.release_unclear
                or self.panel.worker is not None or self.panel.ending or self.panel.viewer is not self.view):
            raise RuntimeError("请先停止任务和工具，等分身确认收尾。")

    def _ready(self):
        """确认前后核实同一空闲查看器、任务通道和系统登录。已断开时也允许从主界面直接注销。"""
        self._idle()
        h,v=self.host,self.view
        target,state=_snapshot()
        if self.target is not None and (self.target!=target or self.detached!=(state==_DISCONNECTED)):
            raise RuntimeError("确认期间分身已经改变。")
        self.detached=state==_DISCONNECTED
        if v is None:
            if state!=_DISCONNECTED or h.bus or h.joining:
                raise RuntimeError("分身仍有活动连接，请在原查看器操作。")
        else:
            online=v.state(link.ONLINE)
            if (v.process.poll() is not None or not v.state(link.RECONNECT if self.detached else link.LINKED)
                    or self.detached and online
                    or any(v.state(i) for i in (link.BUSY,link.UNSAFE,link.REPORT,link.LOGIN_PENDING))
                    or online!=v.state(link.JOINING) or online!=(h.bus is not None)
                    or online and (not h.synced or not h.bus.salt or not h.bus.online or h.bus.session!=target[1])
                    or self.target is not None and online!=self.with_worker):
                raise RuntimeError("分身正在接入、工作或收尾，请等空闲后再操作。")
            self.with_worker=online
        self.target=target

    def ask(self,*,from_view=False):
        """两个可见按钮共用同一入口。非阻塞确认窗保留任务通信与停止轮询，默认取消。"""
        if self.active:
            return
        try:
            # 仅在弹出本次询问前清掉过去的短按。确认期间短按或持续按住 F9 均撤销。
            if desktop.USER.GetAsyncKeyState(desktop.wc.VK_F9)&0x8000:
                return
            self.view=self.panel.viewer
            self.phase="ask"
            with link._bundle():
                self._ready()
                if self.view is None:
                    self.hold=_reserve()
            # 查看器事件可能排队，同包摘要和登录核实也可能跨越本人切窗或 F9。
            if desktop.USER.GetAsyncKeyState(desktop.wc.VK_F9)&0x8001:
                self.cancel()
                return
            if not self.host.can_prompt(from_view=from_view):
                self._finish("未注销","已离开原窗口。请回到主界面重新选择注销桌面。")
                return
            root=self.app.root
            if root.state() in ("iconic","withdrawn"):
                root.deiconify()
            box=self.dialog=tk.Toplevel(root,bg=theme.PAPER,padx=22,pady=18)
            box.title("阿芙 · 注销分身桌面")
            box.transient(root)
            box.resizable(False,False)
            box.protocol("WM_DELETE_WINDOW",self.cancel)
            box.bind("<Escape>",lambda event:self.cancel())
            box.bind("<F9>",self._stop_key)
            tk.Label(box,text=f"注销分身桌面 {self.target[1]}？",bg=theme.PAPER,fg=theme.INK,
                     font=(theme.FONT,-18,"bold")).pack(anchor="w")
            tk.Label(box,text="这会关闭分身里的游戏和所有程序，未保存的进度可能丢失。\n"
                     "主桌面会保留。只想保留游戏时，请取消后选择「断开」。",
                     bg=theme.PAPER,fg=theme.DIM,justify="left",font=(theme.FONT,-14)).pack(pady=(10,18))
            row=tk.Frame(box,bg=theme.PAPER)
            row.pack(fill="x")
            theme.action(row,"注销桌面",lambda:self.approve(box),style="Danger").pack(side="right")
            cancel=theme.action(row,"取消",self.cancel)
            cancel.pack(side="right",padx=10)
            # 仅约束本应用，取消默认聚焦。主循环不等待窗口关闭，F9 和查看器停止回执仍能到达。
            box.grab_set()
            box.lift()
            cancel.focus_set()
            self.app.refresh()
        except Exception as exc:
            self._failed(exc)

    def _dismiss(self):
        """销毁本次确认窗并释放本地抓取，重复调用安全。"""
        if self.dialog is not None:
            box,self.dialog=self.dialog,None
            box.destroy()

    def _stop_key(self,event):
        """确认窗持有本地抓取时也接受 F9，不把同一按键传给后续弹窗。"""
        self.cancel()
        return "break"

    def approve(self,box):
        """只接受本次确认窗。核实期间被撤销的旧回调不能给下一次请求签发许可。"""
        if self.phase!="ask" or self.dialog is not box or box is None:
            return
        try:
            self._ready()
            if self.phase!="ask" or self.dialog is not box:
                return
            if desktop.USER.GetAsyncKeyState(desktop.wc.VK_F9)&0x8001:
                self.cancel()
                return
            self.deadline=win._ticks()+_RELEASE_MS
            self.phase="leave"
            permit=self.approval=(self.target,self.deadline)
            self._dismiss()
            if self.approval is not permit or self.phase!="leave":
                return
            self._idle()
            if self.view is not None:
                self.view.state(link.LEAVE_DENIED)  # 丢弃上次本人中止后才到达的拒绝位。
                self.view.button(link.LEAVE_FOR_LOGOFF)
            self.host.brief("准备注销","正在核实分身已释放。提交前可点停止取消。")
        except Exception as exc:
            self._failed(exc)

    def _leave(self):
        """等原查看器自然退出。返回真表示身份、退出码、独立释放证明和执行端终态全部吻合。"""
        v=self.view
        if v is None:
            return True
        if v.state(link.LEAVE_DENIED):
            raise RuntimeError("查看器状态已变化，请核对当前分身。")
        if v.process.poll() is None:
            return False
        if (v.process.returncode!=0 or v.state(link.UNSAFE) or not v.state(link.LEFT_FOR_LOGOFF)
                or v.state(link.REPORT)!=self.with_worker or self.with_worker and not v.state(link.ISSUED)):
            raise RuntimeError("未收到本次专用释放回执，请检查分身和按键。")
        if self.with_worker:
            report=v.receipt()
            if not report or report[0]!="查看连接结束" or report[2] or not report[3]:
                raise RuntimeError("分身停止来源发生变化，请重新核对收尾。")
        self.host.reset()
        self.host.stopped=True
        self.view=self.panel.viewer=None
        v.dispose()
        self.hold=_reserve()
        return True

    def _retry_read(self,error):
        """仅重查原目标。临时故障隔断连续消失的证据，耗尽后按是否提交分别收尾。"""
        if not self.read_failures:
            self.panel.channel_error(error)
        self.absent=0
        self.read_failures+=1
        due=win.read_due(self.read_failures,deadline=self.deadline)
        if due is not None:
            self.next_read=due
        elif self.phase=="observe":
            self._unconfirmed()
        else:
            self._finish("未注销","未能核实原分身断开状态，未提交注销。",True)

    def _submit(self):
        """原登录、原确认、独立释放证明与有效期必须一起成立。Windows 调用前先转为只读。"""
        permit=self.approval
        if self.phase!="leave" or permit is None:
            raise RuntimeError("本次注销确认已撤销。")
        with link._bundle():
            # 只捕获提交前的只读查询。重新进入时仍核对同一登录、查看器释放和截止时间。
            try:
                # 活动连接必须先在 _leave 收到本次专用释放回执。已断开的会话不允许重新连接。
                leaving=self.target if self.hold and self.view is None and not self.detached else None
                target,state=_snapshot(leaving=leaving)
            except OSError as error:
                if getattr(error,"winerror",None) not in _TRANSIENT_READ:
                    raise
                self._retry_read(error)
                return
            self.read_failures=0
            if target!=self.target or not self.hold:
                raise RuntimeError("分身已变化，原确认已失效。")
            if state is None:
                # poll 沿用 350 毫秒节奏和原 12 秒截止重新完整查询。已见断开后，若再次连接则立即撤销。
                self.detached=True
                self.host.brief("准备注销","原分身刚刚断开，正在复核原登录。未提交注销。")
                return
            if state!=_DISCONNECTED:
                if self.detached:
                    raise RuntimeError("原分身已重新连接，请重新查看。")
                return
            # 核验同包和登录可能耗时。接住这段时间迟到的停止、退出快捷请求，其余操作不排队。
            button=link.requested()
            if button in ("stop","exit"):
                self.cancel()
                if button=="exit":
                    self.app.close()
                else:
                    self.app.stop_all()
                return
            self._idle()
            if (self.phase!="leave" or self.approval is not permit or permit!=(target,self.deadline)
                    or self.view is not None or self.host.bus is not None or not self.hold):
                raise RuntimeError("本次注销确认或释放状态已变化，未提交。")
            if desktop.USER.GetAsyncKeyState(desktop.wc.VK_F9)&0x8001:
                self.cancel()
                return
            now=win._ticks()
            if now>=self.deadline:
                raise RuntimeError("等候断开超时，请核对分身。")
            self.approval=None
            self.phase="observe"
            self.deadline=now+_OBSERVE_MS
            self.next_notice=now+_NOTICE_MS
            if not _logoff(None,target[1],False):
                code=c.get_last_error()
                self.panel.channel_error(c.WinError(code))
                self._finish("注销未确认",f"Windows 返回错误 {code}，请查看分身。没有重发。",True)
                return
        self.host.brief("正在注销","已提交，正在等 Windows 确认分身退出。")

    def poll(self):
        """每帧推进一次。确认中返回假，让原连接继续收发。提交后只读，分隔两次核实原会话消失。"""
        if not self.active:
            return False
        try:
            if self.phase in ("ask","leave") and desktop.USER.GetAsyncKeyState(desktop.wc.VK_F9)&0x8001:
                self.cancel()
                return True
            if self.phase=="ask":
                self._idle()
                if self.view is not None and (self.view.process.poll() is not None or self.view.state(link.REPORT)
                        or self.view.state(link.UNSAFE)
                        or not self.view.state(link.RECONNECT if self.detached else link.LINKED)):
                    raise RuntimeError("连接或停止状态已改变。")
                return False
            now=win._ticks()
            if now>=self.deadline:
                if self.phase=="observe":
                    if not self.read_failures:
                        self.panel.channel_error(TimeoutError("分身注销结果未确认"))
                    self._unconfirmed()
                else:
                    raise RuntimeError("未按时确认分身断开，请查看原窗口。")
                return True
            if self.phase=="leave":
                self._idle()
                if not self._leave():
                    return True
            if now<self.next_read:
                return True
            self.next_read=now+_SAMPLE_MS
            if self.phase=="leave":
                self._submit()
            elif self.phase=="observe":
                try:
                    gone=_gone(self.target)
                except OSError as error:
                    if getattr(error,"winerror",None) not in _TRANSIENT_READ:
                        raise
                    self._retry_read(error)
                    return True
                if win._ticks()>=self.deadline:
                    self._failed(TimeoutError("原分身注销核对已超时"))
                    return True
                if gone is None:
                    self._retry_read(RuntimeError("未读到完整的会话列表"))
                    return True
                self.read_failures=0
                self.absent=self.absent+1 if gone else 0
                if self.absent>=2:
                    self._finish("分身已注销","已确认分身桌面退出，主桌面保持登录。")
                elif now>=self.next_notice:
                    # 只显示本次已提交后的实际等待时间。保留停止入口，既不等待占住界面，也不会再次发请求。
                    elapsed=(now-self.deadline+_OBSERVE_MS)//1000
                    self.next_notice=now+_NOTICE_MS
                    self.host.brief("正在注销",f"Windows 正在关闭分身，已等 {elapsed} 秒。无需重复点击。")
        except Exception as exc:
            self._failed(exc)
        return True

    def _failed(self,exc):
        """预检失败和已提交未确认分开报告。只展示程序内固定提示，不显示系统返回的账户或路径。"""
        self.host.panel.channel_error(exc)
        if not self.active:
            # 已完成的终态不能因外围句柄清理失败被改写为未提交。
            return
        if self.phase=="observe":
            self._unconfirmed()
        else:
            text=str(exc) if type(exc) is RuntimeError else "无法核实分身身份或权限，请检查原窗口和管理员权限。"
            self._finish("未注销",text,True)

    def _unconfirmed(self):
        self._finish("注销未确认","注销请求已提交，未确认结果。请核对分身，不会自动重发。",True)

    def cancel(self):
        """提交前撤权。已提交不能撤回，继续只读核实原登录，不重发、不延长观察期限。"""
        self.approval=None
        if self.phase=="observe":
            self.host.brief("正在核实注销","Windows 已收到本次请求，仅核实结果，不会重发。")
        elif self.active:
            self._finish("已取消注销","未向 Windows 提交注销请求。")

    def _finish(self,title,message,bad=False):
        """释放本轮窗口、互斥句柄和旧许可，再恢复常规界面。结果只记固定文案。"""
        self.approval=None
        self.phase=""
        hold=self.hold
        self.hold=self.view=self.target=None
        self.with_worker=self.detached=False
        self.deadline=self.next_read=self.absent=self.next_notice=0
        self.read_failures=0
        # 注销的事实已确定。互斥释放、界面显示或日志异常都不能再次进入“未提交”分支。
        for action in (self._dismiss,lambda: hold.Close() if hold is not None else None,
                       lambda: self.host.brief(title,message,bad=bad),
                       lambda: self.app.log(title+" · "+message,bad),self.app.refresh):
            try:
                action()
            except Exception as exc:
                self.panel.channel_error(exc)
