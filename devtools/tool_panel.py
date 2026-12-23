"""剧情跳过与自动战斗的独立入口。界面只传开关，原游戏的看护和输入由一个后台线程负责。"""
import threading
import tkinter as tk

import desktop
from devtools import combat_tool,desk_theme as theme,safety,story_skip


class Session:
    """同一轮独立工具共用热键和游戏窗口，不能同时产生两套键鼠动作。"""

    def __init__(self,messages,story,battle):
        """接收主线程信箱和两个布尔开关，线程不读写 Tk 控件。"""
        self.messages=messages
        self.stop=threading.Event()
        self.story=self.stop._maid49_story=threading.Event()
        self.battle=threading.Event()
        self.fight=combat_tool.Fight(self.battle)
        self.thread=threading.Thread(target=self._run,name="阿芙 · 小工具",daemon=True)
        self.error=None
        self.withdrawn=False
        self.select(story,battle)

    def select(self,story,battle):
        """按本次点击更新相应选项，另一项始终沿用本轮看护。"""
        if self.withdrawn or self.stop.is_set():
            return
        # 先开启本轮需要的项目，再撤销关闭的项目，避免从一项切换到另一项时提前退出。
        if story:
            self.story.set()
        if battle:
            self.battle.set()
        if not story:
            self.story.clear()
        if not battle:
            self.battle.clear()

    def cancel(self):
        """撤销两个工具已找到但尚未发出的输入，唤醒工作线程等待松键。"""
        self.withdrawn=True
        self.stop.set()
        self.story.clear()
        self.battle.clear()

    def _run(self):
        """运行独立会话，只有原窗口接收本轮状态，最后一条消息发出前完成松键和热键注销。"""
        def log(line):
            """封装本轮状态。信箱仅保存固定说明，不包含游戏原文。"""
            self.messages.put(("tool_line",(self,line)))
        try:
            # 刚开即关时，不再为已撤销的会话申请热键。
            if not self.stop.is_set():
                story_skip.watch(self.stop,log,fight=self.fight)
        except Exception as exc:
            self.error=desktop.release_warning(exc)
            if self.error and desktop.session_guard.desk is not None:
                desktop.session_guard.desk.unsafe=True
                desktop.session_guard.desk.cancel("小工具松键未确认")
            if not self.error and not (isinstance(exc,desktop.Stopped) and
                                       (self.withdrawn or getattr(self.stop,"_maid49_f9",False))):
                self.error=safety.error_text(exc)
        finally:
            self.messages.put(("tool_end",self))

    def joined(self):
        """主任务在工作线程中等工具确认退出，急停、松键异常或热键交接失败均不允许接续。"""
        self.thread.join(7.)
        if self.thread.is_alive():
            raise RuntimeError("正在收回小工具的按键，请稍后再启动")
        if getattr(self.stop,"_maid49_f9",False):
            raise desktop.Stopped(desktop.STOP_MESSAGES["f9"])
        if self.error:
            raise RuntimeError(self.error)


class Panel:
    """小工具与设置页。单独开关和任务内默认选项独立，关闭助手后回到初始状态。"""

    def __init__(self,owner,page):
        """在原有设置页首显示两张紧凑卡片，小工具不计入今日任务数量。"""
        self.owner=owner
        self.live=None
        self.allowed=threading.Event()
        self.allowed.set()
        self.in_task=tk.BooleanVar(owner.root,True)
        self.story=tk.BooleanVar(owner.root,False)
        self.battle=tk.BooleanVar(owner.root,False)
        self.items=[]
        self.labels=[]
        card=owner._card(page,"剧情跳过")
        self._line(card,self.story)
        self._switch(card,self.in_task,"运行任务时自动跳过",self.auto).pack(fill="x")
        owner._note(card,"鼠标被锁住时，轻轻动一下就好。")
        card=owner._card(page,"自动战斗")
        self._line(card,self.battle)
        owner._note(card,"游戏里选简化模式。你来进战，阿芙用当前角色出招。")
        owner._note(card,"两个工具可以一起开。后台请在分身窗口按 F9，或点「停止分身」。",theme.ROSE)

    def _line(self,card,var):
        """放置可立即使用的开关和状态提示。"""
        row=self.owner._row(card)
        self._switch(row,var,"单独开启",self.changed).pack(side="left")
        badge=tk.Label(row,text="已关闭",padx=10,pady=3,bg=theme.QUIET,fg=theme.DIM,
                       font=(theme.FONT,-13,"bold"))
        badge.pack(side="right")
        self.labels.append((var,badge))

    def _switch(self,parent,var,title,command):
        """沿用主程序原生复选框，工具开关单独管理，无须再勾选任务。"""
        item=self.owner._toggle(parent,var,title)
        self.owner.controls.remove(item)
        item.configure(command=command)
        self.items.append(item)
        return item

    def auto(self):
        """只改变任务内的剧情权限，当前独立会话不受影响。"""
        if self.in_task.get():
            self.allowed.set()
        else:
            self.allowed.clear()
        self.paint()

    def paint(self):
        """反映是否正在运行、交还控制或等待任务结束。独立工具始终服从主任务的独占权。"""
        app=self.owner
        disabled=app.offline or app.closing or app.desk.occupied or app.desk.background and (app.busy or bool(app.desk.host.waiting))
        for item in self.items:
            item.configure(state="disabled" if disabled else "normal")
        for var,badge in self.labels:
            active=False
            if app.busy and var is self.story and self.in_task.get() and story_skip.permitted(app.active):
                text="随任务开启"
                active=True
            elif var.get() and (app.busy or app.waiting or app.pending):
                text="任务结束后开启"
            elif var.get() and app.desk.background and app.desk.host.tools:
                text="后台已开启"
                active=True
            elif var.get() and self.live is not None and not self.live.withdrawn:
                text="已开启"
                active=True
            elif self.live is not None and self.live.withdrawn:
                text="切换中"
            else:
                text="已关闭"
            badge.configure(text=text,bg=theme.MINT if active else theme.QUIET,
                            fg=theme.GREEN if active else theme.DIM)

    def changed(self,*_):
        """收到开关变化，在原会话切换，不额外启动日常或重启游戏。"""
        if self.owner.desk.background:
            from devtools import desk_order
            if not self.owner.desk.host.start("tools",desk_order.switches(self.owner)):
                self.cancel()
            self.owner.refresh()
            return
        self.sync()
        self.owner.refresh()

    def sync(self):
        """空闲时按玩家的独立开关启动一个会话。关掉其中一个，另外一个仍可工作。"""
        app=self.owner
        if app.desk.background:
            # 主端只按显式操作下发。任务终态、切页或定时刷新都不能在主桌面另起一个工具线程。
            self.paint()
            return
        story,battle=self.story.get(),self.battle.get()
        if app.desk.occupied:
            # 主桌面保留给分身，子端启动游戏时也不允许并开独立剧情或战斗输入。
            self.cancel()
            self.paint()
            return
        if not (story or battle):
            self.transfer()
        elif self.live is not None:
            self.live.select(story,battle)
        elif not (app.offline or app.closing or app.busy or app.pending or app.waiting or app.watch):
            try:
                if not app.input_ready():
                    self.cancel()
                    return
                app.privacy.before_launch(False)
                current=Session(app.messages,story,battle)
                self.live=current
                current.thread.start()
            except (OSError,ValueError,RuntimeError) as error:
                self.live=None
                self.cancel()
                app.log(safety.error_text(error),True)
        self.paint()

    def transfer(self):
        """转交给主任务。只保留玩家的选择，不保留已经定位的动作。"""
        previous=self.live
        if previous is not None:
            previous.cancel()
        return previous

    def cancel(self):
        """手动停止、F9 或关窗一律撤销独立开关。"""
        self.story.set(False)
        self.battle.set(False)
        self.transfer()

    def message(self,kind,value):
        """仅消费本轮工具消息。旧会话不能停止后来启动的主任务，F9 后不得自行重开。"""
        if kind=="tool_line":
            session,line=value
            if session is self.live and not session.withdrawn:
                self.owner.log(line)
            return
        if value is not self.live:
            return
        self.live=None
        f9=getattr(value.stop,"_maid49_f9",False)
        if value.error or f9 or not value.withdrawn:
            self.cancel()
        if value.error:
            self.owner.log(value.error,True)
        elif f9:
            self.owner.log("F9 已停止小工具")
        elif not self.owner.busy:
            self.owner.log("小工具已关闭")
        self.sync()
        self.owner.refresh()
