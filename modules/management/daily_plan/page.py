"""今日计划。"""
import tkinter as tk
from modules.control import desktop
from modules.control import safety, session_guard
from modules.recovery import clicks
from ui.desk_theme import ROSE as TEAL


class DailyPlanPage:
    """今日计划。沿用主窗口的任务状态与回调。"""

    def _watching(self):
        """检查本机等待仍由原看护和原停止事件共同持有，任何一方失效都不再自动唤醒。"""
        watch=self.watch
        return bool(watch and watch.stop is self.stop and not watch.pressed and not self.stop.is_set()
                    and watch._healthy())

    def _end_wait(self):
        """只在没有运行任务时注销当前会话的等待。注销期间不允许开启另一轮。"""
        if self.busy:
            return
        self.waiting=None
        self._wake_query_failed=False
        if self.watch is not None:
            try:
                self.watch.close()
            except RuntimeError as error:
                clicks.channel_failed(error,self.log)
                self.log(str(error),True)
            self.watch=None
        self.editor.long_mode.set(False)
        self.editor.long_changed()

    def _wake(self,now):
        """等待期间每秒只检查时间和停止状态。到点遇到操作、打开的对话框或游戏，则不抢占。"""
        if not self.waiting or self.busy or self.closing:
            return
        if not self._watching():
            self.cancel()
            self.log("长期运行已停止，不会自动再开。")
            return
        if self._clock_poll==now:
            return
        self._clock_poll=now
        if now<self.waiting.created or now>self.waiting.due+900:
            self.cancel()
            self.log("时钟改变或已错过启动时间。请重新确认计划。",True)
            return
        if now<self.waiting.due:
            return
        from modules.session.preflight import game_launcher
        try:
            # 有人工操作或游戏本已打开时只提示，在 15 分钟内低频查看。超过窗口不补跑。
            try:
                stamp=game_launcher.input_stamp()
                occupied=(not stamp or stamp[1]<15 or not session_guard.unlocked() or self.pending or
                          self.root.grab_current() or desktop.game_pids())
            except (KeyError,tk.TclError,OSError,desktop.pywintypes.error) as error:
                if getattr(error,"winerror",None)==5:
                    raise
                # 本轮还没有提交任何启动动作。窗口或输入查询暂不可用只按忙碌处理，沿用原十五分钟时限。
                if not getattr(self,"_wake_query_failed",False):
                    clicks.channel_failed(error,self.log)
                    self._wake_query_failed=True
                occupied=True
            else:
                self._wake_query_failed=False
            if occupied:
                # 唤醒仍每秒复核。状态没变时不重排右栏和下方日志。
                message="已到计划时间，等待桌面空闲"
                if self.status.cget("text")!=message or self.status.cget("fg")!=TEAL:
                    self.status.configure(text=message,fg=TEAL)
                return
            plan,_,day=self.waiting.next_order(now)
            self.start("daily_plan",plan=plan,settings=self.waiting.settings,long=True,scheduled=True,authorized_day=day)
        except Exception as exc:
            # 已进入派发的异常不能依靠下一次时钟轮询再次调用 start。
            if self.busy:
                self.stop.set()
            clicks.channel_failed(exc,self.log)
            self.cancel()
            self.log(safety.error_text(exc),True)

    def _unfold_daily(self):
        """用 Windows 无激活还原操作显示本轮结果；不改变游戏窗口的大小、状态或焦点。"""
        self._tucked=False
        try:
            if self.root.state()=="iconic":
                # Tk 窗口外层包含系统标题栏。SW_SHOWNOACTIVATE=4，按正常尺寸恢复且不抢焦点。
                inner=self.root.winfo_id()
                frame=desktop.gui.GetParent(inner) or inner
                if desktop.gui.IsWindow(frame) and desktop.gui.IsIconic(frame):
                    desktop.gui.ShowWindow(frame,desktop.wc.SW_SHOWNOACTIVATE)
                else:
                    self.root.deiconify()
        except (tk.TclError,desktop.pywintypes.error) as error:
            self.ui_fault("还原助手",error,"这轮结束了，可以从任务栏打开助手。")

    def _daily_editor(self):
        """侧栏创建后挂载计划编辑器并读入玩家草稿。"""
        from modules.management.daily_plan.today_ui import Editor
        self.editor=Editor(self)
