"""手动或助手正常关闭游戏之后，只核实本桌面确实见过的原窗口和原游戏进程。"""
from dataclasses import dataclass
import threading
import time

from modules.control import desktop
from modules.recovery import clicks
from modules.session.lifecycle import client_exit
from modules.background import desk_lease
from modules.session.preflight import game_launcher as official
from modules.control import safety, session_guard
from modules.management.daily_plan import standby
from modules.management.resources import state_paths


# 见过真实原窗才能走短核对。窗口仍在、刚加载或首次发现的无窗进程不适用。
# 本机游戏结束时会继续写设置，然后进程失去活动。每半秒核一次，连续 5 秒至少 10 次无变化。
_QUIET=5.0
_SAMPLE=.5
_LIMIT=45.0  # 仅是快速核验上限。超时不代替无活动证据，也不授予强制结束权限。
_HANDLED=None
RELEASED="已清理本次退出后无活动的游戏残留。"
NORMAL="游戏已正常退出，无需清理。"
KEPT="未确认游戏已停止工作，保留原进程。"


def preference():
    """仅在玩家主动勾选后启用，两端每次使用均重新读取同一偏好。"""
    return safety._switch(state_paths.preference_path(state_paths.EXIT_PREF),False)


_probe_errors=threading.local()


def _probe_failed(step,error,log):
    """界面会周期性复查。每个线程的同一步连续同类失败只记第一次，不缓存异常或实例信息。"""
    if getattr(_probe_errors,step,None) is type(error):
        return
    setattr(_probe_errors,step,type(error))
    if log is None:
        import logging
        log=logging.getLogger(__name__).warning
    clicks.channel_failed(error,log)


def enabled(*,log=None):
    """读取失败按未启用处理，不影响正常退出。"""
    try:
        allowed=preference()
    except (desktop.Stopped,desk_lease.Stopped):
        raise
    except Exception as error:
        _probe_failed("preference",error,log)
        return False
    _probe_errors.preference=None
    return allowed


def save_preference(value):
    """只追加当前选择，不主动关闭任何窗口，不接管此前从未见过窗口的进程。"""
    if type(value) is not bool:
        raise ValueError("清理偏好只能为开或关")
    with desktop.exclusive():
        if preference()!=value:
            path=state_paths.preference_path(state_paths.EXIT_PREF)
            state_paths.append(path,b"true\n" if value else b"false\n",safety.LIMIT)
        if preference()!=value:
            raise RuntimeError("未确认保存残留清理偏好")
    return value


@dataclass(frozen=True,slots=True,repr=False)
class Witness:
    """只存活在见过原窗口的这份阿芙内，不写盘、不跨进程传递。"""
    game:desktop.Game
    image:tuple
    approval:str
    lease:object


def capture(game,*,log=None):
    """窗口仍在时固定原句柄、真实进程创建时间、桌面和版本许可。任何缺项均只允许正常退出。"""
    if game is None or not enabled(log=log):
        return None
    try:
        if session_guard.desk is None and not desk_lease.is_console():
            return None
        prefs=safety.load()
        prefs.require(False)
        game.verify(False)
        if desktop.input_mismatch(game) or desktop.game_pids()!={game.pid}:
            return None
        image=official._image(game.pid)
        if image==_HANDLED or image[0].name.casefold()!=desktop.PROCESS:
            return None
        with client_exit._handle(game.pid) as handle:
            client_exit._instance(game.pid,handle,image)
            game.verify(False)
        seen=Witness(game,image,prefs.approved,session_guard.desk)
    except (desktop.Stopped,desk_lease.Stopped):
        raise
    except Exception as error:
        _probe_failed("witness",error,log)
        return None
    _probe_errors.witness=None
    return seen


def _guard(seen,stop):
    """只允许原桌面和原许可。子端独立核本次执行环境和本地 F9。"""
    official._check(stop)
    # 新线程有自己的热键，创建线程前一刻旧看护收到的停止仍然有效。
    if any(_cancelled(source) for source in getattr(stop,"_exit_sources",())):
        stop.set()
        raise desktop.Stopped("本次游戏退出核验已经撤销")
    if session_guard.desk is not seen.lease or not session_guard.unlocked():
        raise desktop.Stopped("已取消游戏退出核验")
    if seen.lease is None:
        if not desk_lease.is_console() or not session_guard.emergency_ready(stop):
            raise desktop.Stopped("原桌面急停看护已失效")
    else:
        seen.lease.check()


def _gone(game):
    """原句柄必须销毁。隐藏、最小化、重建主窗以及任何可见弹窗都会否决清理。"""
    return not desktop.gui.IsWindow(game.hwnd) and not any(client_exit._windows(game.pid))


def _finish(seen,handle,stop,activity,account,deadline):
    """复用官方启动校验，仅在最后一步申请原对象的结束权。自然退出或恢复活动时不发出请求。"""
    game=seen.game
    _guard(seen,stop)
    chain=client_exit._chain(stop,game.pid)
    if not chain or len(seen.image[0].parents)<4:
        return False
    # 签名、本人已确认的客户端摘要、引导链和面板都要来自同一份原安装。
    locations=(None,str(seen.image[0].parents[3]))
    binding=client_exit._installation(stop,locations,seen.image,chain)
    if binding.approved!=seen.approval or time.monotonic()>=deadline or not standby._running(handle):
        return False
    with client_exit._handle(game.pid,finish=True) as target:
        client_exit._instance(game.pid,target,seen.image)
        official._permit(binding,stop)
        if account is not None:
            standby._clear(account)
        if (not enabled() or client_exit._chain(stop,game.pid)!=chain
                or not standby._running(handle) or not _gone(game)
                or client_exit._activity(target)!=activity):
            return False
        _guard(seen,stop)
        if time.monotonic()>=deadline:
            return False
        # 只结束这一个已确认的实例，不关闭启动器、引导、分身或其它同名程序。
        if not client_exit.terminate_once(target,seen.image):
            if standby._running(handle):
                raise RuntimeError("未能结束原游戏残留")
            return False
    return True


def follow(seen,handle,stop,*,account=None):
    """原窗口确已销毁后立即开始。返回正常退出、已清理或保留的明确回执，不主动关窗。"""
    global _HANDLED
    game=seen.game
    if _HANDLED==seen.image or desktop.gui.IsWindow(game.hwnd):
        return KEPT
    _HANDLED=seen.image
    if not standby._running(handle):
        return NORMAL
    client_exit._instance(game.pid,handle,seen.image)
    deadline=time.monotonic()+_LIMIT
    first=last=0.
    count=0
    previous=None
    while time.monotonic()<deadline:
        _guard(seen,stop)
        if not standby._running(handle):
            return NORMAL
        if not enabled() or not _gone(game):
            return KEPT
        now=time.monotonic()
        current=client_exit._activity(handle)
        if previous!=current or now-last>2:
            first=now
            previous=current
            count=0
        last=now
        count+=1
        if now-first>=_QUIET and count>=10:
            try:
                sent=_finish(seen,handle,stop,current,account,deadline)
            except client_exit._ClientGone:
                # 原进程退出不能抵消查账、验签、提交或清理错误。只认本次查询明确缺少原实例。
                _guard(seen,stop)
                if standby._running(handle) or desktop.game_pids():
                    raise
                return NORMAL
            if sent:
                # 发送成功也必须等原对象实际退出，不能对同一实例补发。
                deadline=time.monotonic()+15
                while standby._running(handle):
                    _guard(seen,stop)
                    if time.monotonic()>=deadline:
                        raise RuntimeError("已请求清理，未确认原游戏退出，不再补发")
                    stop.wait(.1)
                return RELEASED
            # 复验时可能又有收尾写盘。到下一组完整静止样本才重新核对。
            previous=None
        stop.wait(_SAMPLE)
    return KEPT


def _cancelled(source):
    return source is not None and (source.is_set() or getattr(source,"_maid49_f9",False))


class Monitor:
    """沿用界面原有的窗口探测和消息时钟。只在已见的原窗口销毁后临时启动一个可取消的核实线程。"""

    def __init__(self,app):
        """主界面和分身各持一份，互不传递窗口身份。"""
        self.app=app
        self.seen=self.job=None
        self.tick=self.lost=0.
        self.result=None
        self.dismissed=None
        self.dismissed_image=None
        self.opened=None
        self.source=None

    def _stopped(self):
        """空闲轮询也看原任务的急停，不能用后来的空事件覆盖它。"""
        return _cancelled(self.app.stop) or _cancelled(self.source)

    def observe(self,game):
        """只收本地真实主窗，无窗口启动、伪标题、最小化或隐藏状态都不能建档。"""
        if self._stopped():
            self.cancel()
            return
        if self.app.offline or self.job or game is None:
            return
        if (game.pid,game.hwnd)==self.dismissed:
            return
        if self.seen and (self.seen.game.pid,self.seen.game.hwnd)==(game.pid,game.hwnd):
            return
        try:
            seen=capture(game,log=self.app.log)
        except (desktop.Stopped,desk_lease.Stopped):
            self.cancel()
            return
        if seen and seen.image==self.dismissed_image:
            return
        self.seen=seen
        self.source=self.app.stop if seen else None
        self.lost=0.
        if self._stopped():
            self.cancel()

    def cancel(self,*,source=None):
        """用户停止时作废旧窗口。独立工具与分身的 F9 由其原停止事件提供当前窗口身份。"""
        if self.seen:
            self.dismissed=(self.seen.game.pid,self.seen.game.hwnd)
            self.dismissed_image=self.seen.image
        elif not self.job:
            # 刚完成启动、尚未来得及登记到 seen 的原窗也不能被下个定时探测重新启用。
            source=source if source is not None else self.app.stop
            current=getattr(source,"_maid49_opened",None)
            binding=getattr(source,"_maid49_window_identity",None)
            if current is None and not binding:
                current=getattr(self.app.stop,"_maid49_opened",None)
                binding=getattr(self.app.stop,"_maid49_window_identity",None)
            if current is not None:
                self.dismissed=(current.pid,current.hwnd)
                self.opened=current
            elif binding:
                self.dismissed=binding[:2]
        self.seen=self.source=None
        if self.job:
            self.app.stop.set()

    def _run(self,seen,stop):
        """不操作 Tk。核验始终受本端停止键、同机互斥和分身执行许可约束。"""
        from modules.management.orchestration import run_history
        log=lambda text:self.app.messages.put(("log",text))
        report=None
        try:
            hot=session_guard.Emergency(stop)
            if _cancelled(stop) or any(_cancelled(source) for source in stop._exit_sources):
                raise desktop.Stopped("本次游戏退出核验已经撤销")
            hot.start()
            try:
                with desktop.exclusive(),run_history.managed("standby_close",True,False,None,log,stop) as (_,report):
                    report.stage("exit_background")
                    _guard(seen,stop)
                    if not desktop.game_pids():
                        self.result=NORMAL
                        return
                    with client_exit._handle(seen.game.pid,allow_gone=True) as handle:
                        _guard(seen,stop)
                        if handle is None:
                            self.result=NORMAL
                            return
                        report.stage("exit_check")
                        self.result=follow(seen,handle,stop)
                        if self.result==KEPT:
                            raise RuntimeError(KEPT)
                        report.stage("exit_finish")
            finally:
                hot.close()
        except (desktop.Stopped,desk_lease.Stopped):
            self.result="已停止游戏退出核验。"
        except Exception as error:
            # 管理器内部已由 Run.scene 留证。急停看护、互斥或记录器本身失败时只能补脱敏文字。
            # 不能在丢失互斥和看护之后再查进程，把任意故障改写为“正常退出”。
            if report is None or self.result in (NORMAL,RELEASED):
                clicks.channel_failed(error,log)
            if self.result!=KEPT:
                self.result="退出核验未完成，未追加结束请求。"

    def _complete(self):
        """工作线程已经退出，才归还按钮、移除失效的分身就绪标记并向主页回报。"""
        ui=self.app
        self.job=None
        vars(ui.stop).pop("_exit_sources",None)
        ui.busy=False
        text=self.result or KEPT
        ok=text in (NORMAL,RELEASED)
        remote=ui.desk.executor
        if ok and remote:
            ui.desk.verified=remote.recent=remote.close_target=None
            try:
                if ui.desk.lease.alive():
                    ui.desk.lease.phase(0x57)
                    remote.send("absent",False)
            except Exception as error:
                clicks.channel_failed(error,ui.log)
                ui.log("原游戏已退出，未确认分身收到退出通知。",True)
        ui.log(text,not ok)
        if not ui.closing and not ui.stop.is_set():
            ui.status.configure(text=text)
        ui.refresh()

    def poll(self):
        """有目标时每 0.25 秒只看原句柄，不截图、不抢焦点，任务占用时不并行执行。"""
        ui=self.app
        if self.job is not None:
            if not self.job.is_alive():
                self._complete()
            return
        if self._stopped():
            self.cancel()
            return
        now=time.monotonic()
        if now<self.tick or ui.closing or ui.offline:
            return
        self.tick=now+.25
        # 接收本进程真正交接的新窗，覆盖游戏已启动而任务尚未交还界面的间隔。
        source=ui.stop if getattr(ui.stop,"_maid49_opened",None) is not None else ui.desk.halt
        opened=getattr(source,"_maid49_opened",None)
        if opened is not None and opened is not self.opened:
            self.opened=opened
            if _cancelled(source):
                self.cancel()
                self.dismissed=(opened.pid,opened.hwnd)
                return
            self.observe(opened)
            if self.seen and (self.seen.game.pid,self.seen.game.hwnd)==(opened.pid,opened.hwnd):
                # 原点变化不能丢掉独立工具的 F9 来源。这里只追加撤销依据，不更新退出见证。
                self.source=source
        if self.seen is None:
            return
        if self.seen.image==_HANDLED or ui.desk.viewer is not None or ui.desk.ending:
            self.seen=self.source=None
            return
        if desktop.gui.IsWindow(self.seen.game.hwnd):
            return
        self.lost=self.lost or now
        if now-self.lost>_LIMIT or not enabled(log=ui.log):
            self.seen=self.source=None
            return
        if not ui.desk.free() or ui.desk.executor and ui.desk.executor._occupied():
            return
        if self._stopped():
            self.cancel()
            return
        seen,self.seen=self.seen,None
        self.dismissed=(seen.game.pid,seen.game.hwnd)
        self.dismissed_image=seen.image
        self.result=None
        stop=threading.Event()
        stop._exit_sources=(ui.stop,self.source)
        self.source=None
        ui.stop=stop
        busy=ui.busy
        try:
            self.job=threading.Thread(target=self._run,args=(seen,ui.stop),name="阿芙 · 退出后核实",daemon=True)
            ui.busy=True
            self.job.start()
        except Exception as error:
            stop.set()
            clicks.channel_failed(error,ui.log)
            if self.job is not None and self.job.is_alive():
                # 启动回报异常但线程已经运行，只撤销并等待 _complete，不提前归还执行权。
                return
            self.job=None
            ui.stop=stop._exit_sources[0]
            ui.busy=busy
            ui.log("未能启动退出核实，保留原进程。",True)
            return
        ui.status.configure(text="正在核实游戏退出")
        ui.log("游戏窗口已关闭，正在核对原进程，按 F9 可取消。")
        ui.refresh()
