"""49号女仆的 Windows 界面。任务线程只写队列，所有控件仅在主线程更新。"""
import queue
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk
from pathlib import Path
from collections import deque
from contextlib import contextmanager
from dataclasses import replace

from modules import registry
from modules.control import desktop
from modules.management.orchestration import tasks
from modules.vine.strategy import gambit_roles
from modules.session.lifecycle import exit_cleanup
from modules.control import safety, session_guard
from modules.session.preflight import startup_window
from modules.management.orchestration import version_info
from ui import release_ui, desk_theme as theme
from ui.desk_theme import BG, PAPER, INK, DIM, ROSE as TEAL, LIGHT, NAVY, RED, FONT

from ui.widgets import PageWidgets, label, button, set_text, CASE_CREDIT
from modules.vine.catalog_page import CatalogView
from modules.vine.page import VINE_STOP, VINE_MANUAL, VINE_AUTO, VINE_FOLLOW, VINE_FOCUS_MODES
from modules.management.daily_plan.page import DailyPlanPage
from ui.rotation_actions import RotationActions
from modules.daily_rewards.page import DailyRewardsPage
from modules.dungeon.page import DungeonPage
from modules.dungeon.repeat.page import RepeatPage
from modules.weekly.page import WeeklyPage
from modules.combat.page import CombatPage
from modules.coffee.page import CoffeePage
from ui.hotel_page import HotelPage
from modules.vine.page import VinePage
from modules.management.tools.page import ToolsPage
from modules.session.launcher.page import LauncherPage
from modules.background.page import BackgroundPage


class Assistant(
    RotationActions,
    PageWidgets,
    DailyPlanPage,
    DailyRewardsPage,
    DungeonPage,
    RepeatPage,
    WeeklyPage,
    CombatPage,
    CoffeePage,
    HotelPage,
    VinePage,
    ToolsPage,
    LauncherPage,
    BackgroundPage,
):
    """管理任务选择、分步执行、只读诊断和当前会话日志。"""

    def __init__(self, root, *, probe=True):
        """建立共享运行栏、任务页和唯一的工作线程信箱，不在启动时发送操作。"""
        self.root = root
        self.offline=not probe
        root.title("49号女仆  ·  "+version_info.TAG)
        root.configure(bg=BG)
        self.messages = queue.Queue()
        self.stop = threading.Event()
        # 每类轮询只有一个计时器。切换页面或手动处理一批回执不能再开一条永久轮询。
        self.timers={}
        self._ui_faults={}
        self._cancel_epoch=0
        self._tool_release_stop=None
        self._destroyed=False
        root.bind("<Destroy>",self._teardown,add="+")
        # 地产普通收益在本次助手窗口中至多点击一次，切页、取消队列或冷却结束均不清除此标记。
        self.estate_sent = threading.Event()
        self.busy = self.closing = False
        self.pending = deque()
        # 只追踪最近一次权限提示，定时刷新不能覆盖其后由用户触发的任务和急停状态。
        self.access_notice = ""
        self.history = deque(maxlen=140)
        self.controls, self.pages, self.nav = [], {}, {}
        self._controls_locked=None
        self._disabled_controls=set()
        self._page_epoch=0
        self._page_sample=None
        self._page_positions={}
        # 仅保留本窗口最近的导航耗时，不记录账号、表单、游戏画面或日志内容。
        self.page_timings=deque(maxlen=32)
        self._pump_peak=0.0
        self._detect_peak=0.0
        self.active=None
        # 等待信息只活在当前进程。F9 贯穿启动、执行、任务切换和等待。
        self.watch=None
        self.waiting=None
        self._clock_poll=0
        self._scheduled_run=False
        self.catalog=None
        self.current_page = ""
        self.options = {key: tk.BooleanVar(root, False) for key in tasks.AVAILABLE_TASKS}

        # 每次打开默认使用简化打法。周本与普通副本分开选阶，两项共享本周三次。
        self.style_var = tk.StringVar(root,tasks.profiles.FAST)
        self.tier_var=tk.StringVar(root,tasks.tiers.title(0))
        self.case_var=tk.StringVar(root,tasks.material_cards.CASES[0])
        self.case_tiers={name:tk.StringVar(root,tasks.tiers.title(0)) for name in tasks.material_cards.CASES}
        self.case_counts={name:tk.StringVar(root,"0" if number else "3")
                          for number,name in enumerate(tasks.material_cards.CASES)}
        self.prioritize=tk.BooleanVar(root,False)
        self.case_style=tk.StringVar(root,tasks.profiles.FAST)
        self._last_run_activity=None
        self._had_skips=False
        self._has_remaining=False
        self._notice_missing=False
        self.gear_var = tk.StringVar(root, tasks.gear.OPTIONS[0])
        self.method_var = tk.StringVar(root, tasks.panels.HERO)
        self.material_var = tk.StringVar(root, tasks.material_cards.OPTIONS[0])
        self.repeat_var = tk.StringVar(root, tasks.panels.BOOK)
        self.approach = tk.BooleanVar(root, False)
        self.footprints = tk.BooleanVar(root, False)
        self.slot_names = [tk.StringVar(root, "自动识别") for _ in range(4)]
        self.slot_roles = [tk.StringVar(root, "默认职责") for _ in range(4)]
        self.threshold = tk.StringVar(root, "35%")
        self.seen = ("",) * 4
        self.coffee_var = tk.StringVar(root, "首个未通关")
        self.coffee_amount = tk.StringVar(root,"未授权")
        self.takeover = tk.BooleanVar(root, False)
        # 切换关号或接手时丢弃整趟上限，单局只用游戏本次实读。
        for choice in (self.takeover,self.coffee_var):
            choice.trace_add("write",lambda *_:self.coffee_amount.set("未授权"))
        self.vine_var = tk.StringVar(root, "沿用当前")
        self.chapter_var = tk.StringVar(root,tasks.vine.vine_ui.CHAPTERS[0])
        self.vine_takeover = tk.BooleanVar(root,False)
        self.vine_lessons = tk.BooleanVar(root,False)
        self.vine_build = tk.BooleanVar(root,False)
        self.build_direction = tk.StringVar(root,tasks.direction.AUTO)
        # 只有普通牌局可以保留现场。读取选项时再排除教学和行程领取。
        self.vine_focus = tk.StringVar(root,VINE_FOLLOW)
        self._vine_before_lock = None
        # 空闲行程独立授权，勾选、确认或取消都不能延续至下一次任务。
        self.vine_collect = tk.BooleanVar(root,False)
        self.vine_finish_free = tk.BooleanVar(root,False)
        self.vine_amount = tk.StringVar(root,"30")
        self.recover = tk.BooleanVar(root, True)
        self.focus_game = tk.BooleanVar(root, True)
        # 月卡偏好单独保存。只在读取成功后启用，读取异常、离线和纯展示界面都保守关闭。
        self.auto_monthly = tk.BooleanVar(root,False)
        self.fixed_1080 = tk.BooleanVar(root,False)
        self.clean_on_exit = tk.BooleanVar(root,False)
        self.exit_monitor=exit_cleanup.Monitor(self)

        # 只调整助手的布局。游戏始终由 desktop.normalize 换算到 1920×1080。
        width, height = root.winfo_screenwidth(), root.winfo_screenheight()
        root.geometry(f"{min(1290, width-40)}x{min(862, height-88)}")
        root.minsize(min(962, width-40), min(566, height-100))
        theme.setup(root)
        self.updates=release_ui.Center(self,self.update_badge)
        self._update_blocked=False
        self._grouping_choices=False
        avatar_errors=[]
        self._shell(avatar_errors.append)
        self._battle(self.pages["battle"])
        self._repeat(self.pages["repeat"])
        self._team(self.pages["team"])
        self._cases(self.pages["cases"])
        self._coffee(self.pages["coffee"])
        self._games(self.pages["games"])
        self._hotel(self.pages["hotel"])
        self.module_anchors={"background":self._background_panel(self.pages["background"])}
        self._tools(self.pages["tools"])
        self._rail()
        for error in avatar_errors:
            self.ui_fault("窗口图标",error,"部分图标未能显示，仍可使用文字入口。")
        if not self.offline:
            try:
                self.auto_monthly.set(tasks.monthly.preference())
            except (OSError,ValueError) as error:
                self.ui_fault("月卡偏好",error,"月卡偏好无法核实，本次自动领取已关闭。请保留原文件并检查本机记录。")
        self._daily_editor()
        self._rotation_panel()
        from ui.progress_ui import Meter
        from ui.safety_ui import Panel
        self.meter=Meter(self)
        # 独立工具持有输入权限时，版本与权限修改要等工具退出。诊断和反馈按钮仍然可用。
        first_privacy=len(self.controls)
        self.privacy=Panel(self)
        self.privacy_inputs=frozenset(self.controls[first_privacy:self.controls.index(self.privacy.apply)+2])
        for var in (*self.options.values(), self.style_var, self.tier_var, self.repeat_var, self.gear_var, self.method_var, self.material_var,self.takeover,self.coffee_var,self.vine_takeover,
                    *self.slot_names, *self.slot_roles, self.approach, self.vine_var,self.chapter_var,self.vine_lessons,self.vine_build,self.build_direction,
                    self.vine_collect,self.vine_finish_free,self.vine_amount,self.vine_focus,self.case_var,self.case_style,self.prioritize,
                    *self.case_tiers.values(),*self.case_counts.values(),self.take_medicine):
            var.trace_add("write", self.refresh)
        self.select_page("today")
        self.editor.apply_mode(self.privacy.saved)
        self.load_rotation_preference()
        self.log("阿芙到岗啦，随时出发！")
        if not self.offline and not getattr(self.privacy.saved,"approved",None):
            self.log("首次操作请到「安全与隐私」核对游戏版本。")
        self.refresh()
        # main.py 构造完主页后才挂接原查看器和快捷请求。主页首探交给分身面板 ready。
        if probe and self.desk.executor:
            self.detect()
        elif not probe:
            self.window.configure(text="离线检查")
        root.report_callback_exception=self._callback_error
        root.protocol("WM_DELETE_WINDOW", self.close)
        # 主界面快捷键只管当前桌面。分身独立接收按键，只有显式点击停止才发送跨窗口请求。
        root.bind("<F9>", self._local_f9)
        root.bind("<MouseWheel>", self._wheel, add="+")
        # 根窗绑定会收到每个后代的排版事件。只观察随主窗伸缩的正文容器。
        self.body.bind("<Configure>",self._root_resized,add="+")
        root.bind("<FocusIn>",self._window_mode_focused,add="+")
        root.bind("<Control-Shift-F12>",self._show_page_timings,add="+")
        self._schedule("messages",60,self.pump)
        # 首屏就绪才启动一次公开发行检查，不与游戏窗口探测或任务回执共用信箱。
        if not self.offline and session_guard.desk is None:
            self._schedule("release_start",240,self.updates.startup)
        root.update_idletasks()

    def _report_ui_error(self,source,error,log):
        """只给原 Tcl 异常标记本端和关闭进度。公共层按固定类别输出，不查询窗口。"""
        if type(error) is tk.TclError:
            error._maid49_tk_state=(session_guard.desk is not None,self.closing,self._destroyed,source)
        return registry.report_error(error,log)

    def ui_fault(self,source,error,message):
        """主线程只报固定中文。合并同一轮重复的绘制故障，不获取游戏画面、不补发任务。"""
        if self._destroyed:
            # 根窗销毁时 Tk 仍可能抛出回调异常。只交原错误，不再写已失效的日志控件。
            if not self.offline and type(error) is tk.TclError:
                self._report_ui_error(source,error,lambda _line:None)
            return
        # 高频轮询只合并同一报错点，手动操作的新故障必须可见。
        if source in ("计时","窗口探测","窗口信息","退出监视","分身","撤销退出监视","消息处理","设置同步",
                      "窗外进度核窗","窗外进度绘制","窗外进度释放"):
            trace=error.__traceback__
            while trace and trace.tb_next:
                trace=trace.tb_next
            key=(source,type(error),trace.tb_lineno if trace else None)
            if key in self._ui_faults:
                return
            self._ui_faults[key]=True
        lines=[]
        if not self.offline and not self._report_ui_error(source,error,lines.append):
            lines.append("本机排查记录未能核实。")
        try:
            for line in (*lines,message):
                self.log(line,True,local_only=True)
        except Exception:
            # 日志控件本身不可用时保留固定提示，不将底层异常原文送往分身。
            try:
                self.status.configure(text=message,fg=RED)
            except tk.TclError:
                # 主控件正退出时只保留公共层的原错误，不尝试再次绘制。
                return

    def _callback_error(self,kind,error,trace):
        """Tk 默认回调只写标准错误。无控制台启动时也保留故障提示。"""
        if type(error) is tk.TclError and error.__traceback__ is None and trace is not None:
            error=error.with_traceback(trace)
        self.ui_fault("界面回调",error,"界面操作未完成，请查看当前任务状态。未重发操作。")

    def _schedule(self,name,milliseconds,callback):
        """同一用途只挂一个计时器。传入 None 时在 Tk 空闲后执行，销毁时统一撤销。"""
        if self._destroyed or name in self.timers:
            return

        def dispatch():
            """旧回调不得移除同名的新计时器。"""
            if self.timers.get(name)==token:
                self.timers.pop(name)
                callback()

        token=self.root.after_idle(dispatch) if milliseconds is None else self.root.after(milliseconds,dispatch)
        self.timers[name]=token

    def _unschedule(self,name):
        """只撤销本窗口已登记的回调，不干预工作线程及其他类别的轮询。"""
        token=self.timers.pop(name,None)
        if token is not None:
            self.root.after_cancel(token)

    def _teardown(self,event):
        """主窗口销毁时只注销自己创建的轮询，不能干扰其他窗口或让旧回调留到下次启动。"""
        if event.widget is not self.root:
            return
        self._destroyed=True
        self.stop.set()
        # 子控件可能已销毁。某个 Tk 回调失效不能挡住工具松手、分身交接或进度窗释放。
        failures=[]
        def release(callback,*args,source="销毁收尾"):
            try:
                callback(*args)
            except Exception as error:
                failures.append((source,error))
        if hasattr(self,"tools") and self.tools.live is not None:
            release(self.tools.live.cancel)
        if hasattr(self,"exit_monitor"):
            release(self.exit_monitor.cancel)
        if hasattr(self,"tools"):
            release(self.tools.cancel)
        if hasattr(self,"desk"):
            release(self.desk.teardown)
        for token in tuple(self.timers.values()):
            if isinstance(token,str):
                release(self.root.after_cancel,token,source="撤销计时器")
        self.timers.clear()
        if hasattr(self,"updates"):
            release(self.updates.close)
        if hasattr(self,"meter"):
            release(self.meter.detach)
        if not self.offline:
            for source,error in failures:
                self._report_ui_error(source,error,lambda _line:None)

    def _shell(self,avatar_error):
        """固定侧栏、导航标题和运行区，只有任务内容滚动。缩放助手不改变游戏分辨率。"""
        self.compact=self.nav_spacing=self.narrow=None
        self.side=side=tk.Frame(self.root,bg=NAVY,width=194)
        side.pack(side="left",fill="y")
        side.pack_propagate(False)
        self.brand=brand=tk.Frame(side,bg=NAVY)
        brand.pack(fill="x",padx=14)
        # 按原版用同一份多尺寸图标显示侧栏和窗口头像，给文字留出原来的间距。
        self.avatar=theme.original_avatar(self.root,on_error=avatar_error)
        if self.avatar is not None:
            self.side_avatar=tk.Label(brand,image=self.avatar,bg=NAVY,bd=0)
            self.side_avatar.pack(side="left",padx=(0,7))
        wordmark=tk.Frame(brand,bg=NAVY)
        wordmark.pack(side="left",fill="x",expand=True)
        label(wordmark,"49号女仆",13,PAPER,True).pack(anchor="w")
        self.version=label(wordmark,version_info.TAG,8,"#afc1d8")
        self.version.pack(anchor="w")
        tk.Frame(side,bg="#405068",height=1).pack(fill="x",padx=15)
        bottom=tk.Frame(side,bg=NAVY)
        bottom.pack(side="bottom",fill="x",pady=(4,9),padx=12)
        bar=tk.Frame(bottom,bg=NAVY)
        bar.pack(side="bottom",fill="x",pady=(5,0))
        for title,check,side_at in (("更新日志",False,"left"),("检查更新",True,"right")):
            entry=tk.Button(bar,text=title,bg=NAVY,fg=theme.DARK_TEXT,activeforeground=PAPER,
                            activebackground=theme.SELECTED,disabledforeground="#8796ac",cursor="hand2",
                            font=(FONT,-13),bd=0,padx=2,pady=2,relief="flat",highlightthickness=0,
                            command=lambda flag=check:self.updates.open(check=flag))
            entry.pack(side=side_at)
            entry.bind("<Enter>",lambda _,w=entry:w.configure(bg=theme.SELECTED))
            entry.bind("<Leave>",lambda _,w=entry:w.configure(bg=NAVY))
            self.controls.append(entry)
            if check:
                self.check_release=entry
        shortcut=label(bottom,"F9",9,theme.GOLD,True,padx=6,pady=2,bd=0)
        shortcut.configure(bg=theme.SELECTED)
        shortcut.pack(side="left")
        self.shortcut_hint=label(bottom,"急停",9,theme.DARK_TEXT)
        self.shortcut_hint.pack(side="left",padx=(4,0))

        # 四组入口都在同一层。按实际剩余高度均分按钮行，避免展开菜单把尾部设置挤出小窗。
        groups=(
            ("常用",(("today","今日计划"),("accounts","账号管理"),("background","桌面分身"),("weekly","体力与周常"))),
            ("副本",(("battle","历练与战斗"),("repeat","连续刷本"),("cases","重案回顾"),("team","搭档与手法"))),
            ("独立玩法",(("coffee","咖啡工坊"),("games","红藤秘弈"),("hotel","希尔伯特旅馆"))),
            ("设置",(("tools","小工具与设置"),("safety","安全与隐私"))),
        )
        self.titles={}
        self.sections={}
        self.group_titles=[]
        self.nav_icons={}
        menu=tk.Frame(side,bg=NAVY)
        menu.pack(fill="both",expand=True,padx=9)
        menu.grid_columnconfigure(0,weight=1)
        menu.grid_propagate(False)
        row=0
        for section,entries in groups:
            group=tk.Frame(menu,bg=NAVY)
            group.grid(row=row,column=0,sticky="ew",padx=10)
            label(group,section,9,"#a8bad1",True,bd=0,pady=0).pack(side="left")
            tk.Frame(group,bg="#405068",height=1).pack(side="left",padx=(9,0),fill="x",expand=True)
            self.group_titles.append(group)
            row+=1
            for key,title in entries:
                self.titles[key]=title
                self.sections[key]=section
                menu.grid_rowconfigure(row,weight=1,uniform="entry")
                strip=tk.Frame(menu,bg=NAVY)
                strip.grid(row=row,column=0,sticky="nsew")
                strip.pack_propagate(False)
                self.nav_icons[key]=tuple(theme.icon(side,key,color,20) for color in (theme.DARK_TEXT,PAPER))
                item=tk.Button(strip,text="  "+title,anchor="w",compound="left",image=self.nav_icons[key][0],
                               command=lambda k=key:self.select_page(k),bd=0,relief="flat",font=(FONT,-15),
                               padx=9,pady=0,bg=NAVY,fg=theme.DARK_TEXT,activebackground=theme.SELECTED,
                               activeforeground=PAPER,cursor="hand2",takefocus=True,highlightthickness=1,
                               highlightcolor="#a8c8ef",highlightbackground=NAVY)
                item.pack(fill="both",expand=True,padx=(3,0))
                item.bind("<Enter>",lambda _,k=key:self._nav_hover(k,True))
                item.bind("<Leave>",lambda _,k=key:self._nav_hover(k,False))
                item.bind("<Return>",lambda _,w=item:w.invoke() or "break")
                self.nav[key]=item
                row+=1

        main=tk.Frame(self.root,bg=BG)
        main.pack(side="left",fill="both",expand=True)
        self.header=header=tk.Frame(main,bg=BG)
        header.pack(fill="x",padx=22)
        self.section_label=label(header,"",10,DIM)
        self.section_label.pack(side="left",padx=(0,10))
        self.heading=label(header,"",17,INK,True)
        self.heading.pack(side="left")
        self.protection=theme.action(header,"安全设置",lambda:self.select_page("safety"),
                                     style="Soft",symbol="safety",pad=(10,6))
        self.protection.pack(side="right")
        self.window=label(header,"正在检测游戏",9,DIM,wraplength=285)
        self.window.pack(side="right",padx=14)
        self.day_label=label(header,"",9,DIM)
        self.day_label.pack(side="left",padx=14)
        self.body=tk.Frame(main,bg=BG)
        self.body.pack(fill="both",expand=True,padx=23,pady=(0,18))
        self.body.columnconfigure(0,weight=1)
        self.body.rowconfigure(0,weight=1)
        center=tk.Frame(self.body,bg=BG)
        center.grid(row=0,column=0,sticky="nsew")
        self.canvas=tk.Canvas(center,bg=BG,bd=0,width=12,height=12,highlightthickness=0,yscrollincrement=18)
        self.scroll=ttk.Scrollbar(center,command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.scroll.set)
        # 保留一条滚动槽。卡片刚好换行时，滚动条显隐不再反过来改变卡片宽度。
        center.columnconfigure(0,weight=1)
        center.columnconfigure(1,minsize=self.scroll.winfo_reqwidth())
        center.rowconfigure(0,weight=1)
        self.canvas.grid(row=0,column=0,sticky="nsew")
        self.canvas.bind("<Configure>",self._resize)
        self.sheet=self.canvas.create_window(0,0,anchor="nw")
        for key in self.titles:
            self.pages[key]=tk.Frame(self.canvas,bg=BG)
            self.pages[key].bind("<Configure>",self._resize)
            self.pages[key].bind("<Map>",self._page_mapped,add="+")
        self.fit_navigation(min(862,self.root.winfo_screenheight()-88))

    def _nav_hover(self,key,inside):
        """悬停只改变未选项底色，移出时不覆盖新页的选中标记。"""
        if key!=self.current_page:
            self.nav[key].configure(bg="#37485e" if inside else NAVY)

    def _nav_selected(self,key,active):
        """只更新前后两项。左边色条、图标和字重一起标出当前页。"""
        item=self.nav[key]
        item.master.configure(bg="#ff95af" if active else NAVY)
        item.configure(bg=theme.SELECTED if active else NAVY,highlightbackground=theme.SELECTED if active else NAVY,
                       fg=PAPER if active else theme.DARK_TEXT,
                       image=self.nav_icons[key][active],font=(FONT,-15,"bold" if active else "normal"))

    def update_badge(self,text):
        """显示已核实的新版本提示。没有网络结果时保持手动入口，不误报“已是最新”。"""
        found=text=="发现新版"
        self.check_release.configure(text="● "+text if found else text,
                                     fg="#85e1c0" if found else theme.DARK_TEXT)

    def show_protection(self,prefs):
        """页眉说明生效的资源策略。进入安全页只切换视图，不修改设置或核对版本。"""
        if prefs is None:
            text,style="设置异常","Danger"
        elif not prefs.approved:
            text,style="待核对版本","Soft"
        elif prefs.read_only:
            text,style="只读模式","Safe"
        elif prefs.block_costs:
            text,style="资源保护已开","Safe"
        else:
            text,style="资源保护已关","Soft"
        color={"Safe":theme.GREEN,"Soft":TEAL,"Danger":RED}[style]
        self.protection.configure(text=" "+text,style=style+".TButton",image=theme.icon(self.root,"safety",color,17))

    def _root_resized(self,event):
        """正文尺寸变化后按根窗客户区分档，避免把卡片自己的换行当成主窗缩放。"""
        self.fit_navigation(self.root.winfo_height())
        self.fit_width(self.root.winfo_width())

    def fit_width(self,width):
        """窄窗压缩侧栏边距，把宽度留给选择框、预算、运行和急停。"""
        narrow=width<1140
        if narrow==self.narrow:
            return
        self.narrow=narrow
        self.side.configure(width=165 if narrow else 194)
        self.brand.pack_configure(padx=9 if narrow else 14)
        self.header.pack_configure(padx=12 if narrow else 23)
        self.body.pack_configure(padx=11 if narrow else 23)
        self.window.configure(wraplength=237 if narrow else 310)
        self.rail_host.configure(width=273 if narrow else 307)
        self.rail_host.grid_configure(padx=(10 if narrow else 17,0))
        self.rail_panel.pack_configure(padx=14 if narrow else 17)
        self.status.configure(wraplength=218 if narrow else 251)
        self.show_day()

    def show_day(self):
        """在宽窗口用本地日期标识今日计划，不把日期当作游戏刷新或计费依据。"""
        date=time.localtime()
        value=f"{date.tm_mon}月{date.tm_mday}日   星期{'一二三四五六日'[date.tm_wday]}"
        text=value if self.current_page=="today" and not self.narrow else ""
        if self.day_label.cget("text")!=text:
            self.day_label.configure(text=text)

    def fit_navigation(self,height):
        """按实际高度留出品牌、分组和底部急停区。中间其余高度交给 13 个等高入口。"""
        compact=height<813
        spacing=max(0,min(8,(height-566)*8//(862-566)))
        if self.nav_spacing==spacing and self.compact==compact:
            return
        changed=self.compact!=compact
        self.nav_spacing=spacing
        self.compact=compact
        self.brand.pack_configure(pady=(6+2*spacing,5+spacing))
        self.header.pack_configure(pady=(10,9) if compact else (18,16))
        self.body.pack_configure(pady=(0,12 if compact else 18))
        for group in self.group_titles:
            group.grid_configure(pady=(1+spacing,spacing//2))
        if changed and hasattr(self,"editor"):
            self.editor.fit_rail(compact)
            self._fit_rail_spacing()

    def select_page(self,key):
        """只切换已有页面。先同步可操作区域，再在下一轮事件循环更新该页的本机数据。"""
        if self._destroyed or self.closing:
            return
        if key not in self.pages:
            raise KeyError(key)
        started=time.perf_counter()
        previous=self.current_page
        self._unschedule("module_anchor")
        if previous==key:
            return
        if previous:
            self._page_positions[previous]=self.canvas.yview()[0]
        # 离开玩法页时只撤销本次临时选项，保留其他设置。
        if previous=="hotel":
            self._hotel_reset()
        elif previous=="games":
            self._clear_vine_finish()
        self._page_epoch+=1
        epoch=self._page_epoch
        for name in ("page_idle","page_data","window_mode"):
            self._unschedule(name)
        self.current_page=key
        if previous:
            self._nav_selected(previous,False)
        self._nav_selected(key,True)
        self.section_label.configure(text=self.sections[key]+"  /")
        self.heading.configure(text=self.titles[key])
        self.show_day()
        # 映射时间取自目标 Frame 自己的 Map 事件。初次构造和同页重复点击不混入切换样本。
        self._page_sample=None
        if previous:
            self._page_sample={"key":key,"start":started,"pump":self._pump_peak,"detect":self._detect_peak}
            self.page_timings.append(self._page_sample)
            self._pump_peak=0.0
            self._detect_peak=0.0
        self._sheet_size=None
        self._resize()
        self.canvas.yview_moveto(self._page_positions.get(key,0))
        if self.rail_scroll.winfo_manager():
            self.rail_view.yview_moveto(0)
        if not previous:
            # 初始化末尾在恢复账号方式后统一执行首次 refresh。
            return
        # 只转移本窗口内的键盘焦点，不抢前台。避免空格再次触发已经隐藏的上一页按钮。
        self.nav[key].focus_set()
        if key=="hotel":
            self._hotel_change()
        if key=="accounts":
            self.rotation_panel.show()
        # 切页不触发整套表单同步。若任务占用恰好变化，先执行全局锁定再让出 Tk。
        if self._controls_locked!=self._form_locked():
            self.refresh()
        else:
            self._paint_rail()
        if key=="tools" and not self.offline:
            self._window_mode_pending(True)
        if key=="weekly":
            # 忙碌或原记录正在补读时也要立即显示当前归属对应的内存快照。
            self.editor.history_info()
        # 只保留数据对象的引用用于判断是否收到更新的回执，不缓存或回写账号。
        records=self.editor.recent if key in ("weekly","cases") else None
        sample=self._page_sample
        sample["submit"]=time.perf_counter()-started

        def update_page():
            """离开即作废，包括 A→B→A。始终读取现有界面的最新状态，不重放旧回执。"""
            if epoch!=self._page_epoch or self.closing or self._destroyed:
                return
            begin=time.perf_counter()
            try:
                if key=="tools":
                    self._refresh_window_mode()
                elif (records is not None and self.editor.recent is records and not self.offline
                      and not self._form_locked() and "energy_local_read" not in self.timers):
                    # 只补显示用的本地快照。原账号的忙锁重试和任务实时回传优先。
                    self.editor.read_local()
                else:
                    return
                sample["work"]=time.perf_counter()-begin
            finally:
                sample["end"]=time.perf_counter()-started

        def after_layout():
            if epoch!=self._page_epoch or self.closing:
                return
            sample["idle"]=time.perf_counter()-started
            if not self.offline and key in ("tools","weekly","cases"):
                self._schedule("page_data",0,update_page)
            else:
                sample["end"]=sample["idle"]

        self._schedule("page_idle",None,after_layout)

    def _page_mapped(self,event):
        """仅标记 Tk 映射，不把绘制队列或窗口合成完成时间当成实测首帧。"""
        sample=self._page_sample
        if sample and event.widget is self.pages[sample["key"]] and "mapped" not in sample:
            sample["mapped"]=time.perf_counter()-sample["start"]

    def _show_page_timings(self,event=None):
        """按 Ctrl+Shift+F12 才把最近六次样本写到本机运行栏，不传给分身或文件。"""
        def ms(sample,key):
            return f"{sample[key]*1000:.1f}" if key in sample else "—"

        lines=["切页毫秒 · 提交 / 映射 / 空闲 / 补读 / 回调结束 · 前段消息泵峰值 / 探窗峰值"]
        for sample in tuple(self.page_timings)[-6:]:
            times=" / ".join(ms(sample,key) for key in ("submit","mapped","idle","work","end","pump","detect"))
            lines.append(self.titles[sample["key"]]+"  "+times)
        lines.append("从切页回调起算。映射不含屏幕合成，— 表示未执行或未记录。")
        self.log("\n".join(lines),local_only=True)
        return "break"

    def _resize(self,event=None):
        """切页只绑定一次窗口。忽略旧页面事件，卡片高度改变时不再重设画布宽度。"""
        if not self.current_page:
            return
        page=self.pages[self.current_page]
        if event is not None and event.widget not in (self.canvas,page):
            return
        width=max(395,self.canvas.winfo_width()-2)
        height=page.winfo_reqheight()
        visible=self.canvas.winfo_height()
        size=(width,height,visible)
        prior=self._sheet_size
        if size==prior:
            return
        if prior is None:
            self.canvas.itemconfigure(self.sheet,window=page,width=width)
        elif prior[0]!=width:
            self.canvas.itemconfigure(self.sheet,width=width)
        if prior is None or size[:2]!=prior[:2]:
            self.canvas.configure(scrollregion=(0,0,width,height))
        if height>visible:
            if not self.scroll.winfo_manager():
                self.scroll.grid(row=0,column=1,sticky="ns")
        elif self.scroll.winfo_manager():
            self.scroll.grid_remove()
            self.canvas.yview_moveto(0)
        self._sheet_size=size

    def _wheel(self, event):
        """仅当鼠标位于当前卡片时滚动，不截获日志、下拉清单或独立窗口的滚轮。"""
        widget = event.widget
        if isinstance(widget, ttk.Combobox):
            return
        # 表格有独立滚动条时，原生滚轮已处理这一格，外层页面不跟着移动。
        if widget is self.editor.table and self.editor.vbar.winfo_manager():
            return
        while hasattr(widget, "master") and widget not in (self.canvas,self.rail_view):
            widget = widget.master
        if widget is self.canvas and self.scroll.winfo_manager():
            self.canvas.yview_scroll(-2 if event.delta > 0 else 2, "units")
        elif widget is self.rail_view and self.rail_scroll.winfo_manager():
            self.rail_view.yview_scroll(-2 if event.delta > 0 else 2,"units")


    @staticmethod
    def account_notice(settings):
        """在原任务确认框中标明消费使用的档案，不为每一步另加弹窗。"""
        if settings.profile==tasks.energy_clock.SINGLE:
            return "本机单号 · 不识别 UID，无法发现换号。请确认当前账号，运行期间不要换号。"
        return "使用当前游戏账号，消费前自动核对。"


    def _risk_notice(self):
        """返回当前任务的键鼠风险和 F9 生效位置，供计划、单项和重案确认框共用。"""
        key="在分身窗口按 F9 急停，或点主界面「停止分身」。" if self.desk.lease is not None or self.desk.background else "按 F9 急停。"
        return "将使用键鼠，有账号处罚风险。"+key


    def start_standalone(self,key):
        """仅运行指定的独立玩法，不取出普通任务勾选项，也不改变用户未运行的日常草稿。"""
        if self.busy or self.pending or key not in ("coffee","peak","fast","vine"):
            return
        self.pending.append(key)
        self.begin(daily_button=key=="coffee")


    def _rail(self):
        """固定运行区。控制按钮始终靠下，剩余高度让给可滚动的运行记录。"""
        self.rail_host=host=tk.Frame(self.body,bg=BG,width=307)
        host.grid(row=0,column=1,sticky="nsew",padx=(17,0))
        host.pack_propagate(False)
        self.rail_panel=panel=theme.surface(host,gap=0,expand=True,pady=0,inset=17)
        self.foot=foot=tk.Frame(panel,bg=PAPER)
        foot.pack(side="bottom",fill="x",pady=(9,0))
        # 释放告警独立于普通状态栏，回到助手即可看到。仅本人收起，不抢占当前窗口。
        self.release_banner=tk.Button(foot,text="松键未确认，请立即检查键鼠\n查看运行记录 · 点此收起警告",
                                      bg=RED,fg=PAPER,font=(FONT,-13,"bold"),relief="flat",pady=5)
        self.release_banner.configure(command=self.release_banner.pack_forget)
        self.risk_note=label(foot,"自动操作有账号风险，建议使用测试号",9,DIM,wraplength=240)
        self.risk_note.pack(fill="x",pady=(0,8))
        self.run_button=theme.action(foot,"开始运行",self.begin,style="Primary",pad=(9,11))
        self.run_button.pack(side="left",expand=True,fill="x")
        self.stop_button=theme.action(foot," 停止 F9",self.stop_all,style="Danger",symbol="stop",pad=(7,11))
        self.stop_button.pack(side="right",padx=(6,0))
        # 只有上段模式与计划详情可在空间不足时滚动。日志、实际状态与停止按钮独立常驻。
        details=tk.Frame(panel,bg=PAPER)
        details.pack(fill="x")
        self.rail_view=tk.Canvas(details,bg=PAPER,bd=0,highlightthickness=0,width=1,height=1,yscrollincrement=12)
        self.rail_scroll=ttk.Scrollbar(details,command=self.rail_view.yview)
        self.rail_view.configure(yscrollcommand=self.rail_scroll.set)
        self.rail_view.pack(side="left",expand=True,fill="x")
        self.rail=rail=tk.Frame(self.rail_view,bg=PAPER,pady=15)
        self._rail_sheet=self.rail_view.create_window(0,0,window=rail,anchor="nw")
        self._rail_size=None
        self._mount_desk(rail)
        # 队列与日志各自独立。不在日志内容里寻找执行状态，状态来自任务线程的明确回执。
        top=self._row(rail)
        self.rail_title=label(top,"本次任务",12,INK,True)
        self.rail_title.pack(side="left")
        self.reset_button=self._btn(top,"清空选择",self.reset_selection)
        self.reset_button.configure(style="Plain.TButton",padding=(8,5))
        self.reset_button.pack(side="right")
        self.queue_summary=label(rail,"",10,INK,True,wraplength=265)
        self.queue_summary.pack(fill="x",pady=(6,2))
        self.summary=label(rail,"",9,DIM,wraplength=265)
        self.summary.pack(fill="x")
        self.status_body=state=theme.surface(panel,"Quiet",inset=10,pady=7,gap=12)
        self.status=label(state,"阿芙已就绪",10,TEAL,True,wraplength=251)
        self.status.pack(fill="x")
        self.rail_divider=tk.Frame(panel,bg=theme.EDGE,height=1)
        self.rail_divider.pack(fill="x",pady=(2,10))
        self.log_heading=heading=self._row(panel)
        label(heading," 运行记录",11,INK,True,image=theme.icon(rail,"log",DIM,18),compound="left").pack(side="left")
        self.log_count=label(heading,"",9,DIM)
        self.log_count.pack(side="right")
        box=tk.Frame(panel,bg=PAPER)
        box.pack(fill="both",expand=True,pady=(6,0))
        self.output=tk.Text(box,font=(FONT,-13),bg=PAPER,fg=INK,bd=0,width=10,height=1,
                            state="disabled",wrap="char",padx=2,pady=3,spacing1=3,spacing2=2,spacing3=6,
                            highlightthickness=0,selectbackground=LIGHT,selectforeground=INK)
        # 任务阶段换行会改变下方日志框的高度。只有用户主动滚动才改变跟随状态。
        self._follow_log=True
        self.log_scroll=ttk.Scrollbar(box,command=self._scroll_log)
        self.output.configure(yscrollcommand=self._log_view)
        self.output.bind("<Configure>",self._resize_log,add="+")
        for key in ("<MouseWheel>","<KeyPress-Prior>","<KeyPress-Next>","<KeyPress-Home>","<KeyPress-End>",
                    "<KeyPress-Up>","<KeyPress-Down>","<ButtonRelease-1>"):
            self.output.bind(key,self._user_scroll_log,add="+")
        self.output.pack(side="left",fill="both",expand=True)
        self.output.tag_configure("clock",foreground=DIM,font=("Consolas",-13))
        self.output.tag_configure("problem",foreground=RED)
        for part in (panel,foot,rail,self.rail_view,state.master,heading):
            part.bind("<Configure>",self._fit_rail_content,add="+")
        self._fit_rail_spacing()
        self.fit_width(min(1290,self.root.winfo_screenwidth()-40))

    def _fit_rail_content(self,event):
        """按面板实际净高度分配详情，预留两行日志和各段间距。宽度变化才重排详情内容。"""
        # 关闭时子控件先于根窗销毁，其他面板仍可能收到最后一次尺寸事件。
        if self.closing or self._destroyed:
            return
        width=self.rail_view.winfo_width()
        available=self.rail_panel.winfo_height()
        if min(width,available)<=1:
            return
        fixed=(self.foot.winfo_reqheight()+self.status_body.master.winfo_reqheight()
               +self.log_heading.winfo_reqheight())
        # 包括底栏内外留白、分隔线、标题间距、日志顶距以及至少 58 像素的滚动记录区。
        limit=max(1,available-fixed-(91 if self.compact else 118))
        required=self.rail.winfo_reqheight()
        height=min(required,limit)
        size=(width,required,height)
        prior=self._rail_size
        if prior==size:
            return
        self._rail_size=size
        if not prior or width!=prior[0]:
            self.rail_view.itemconfigure(self._rail_sheet,width=width)
            for item in (self.queue_summary,self.summary):
                item.configure(wraplength=max(100,width-6))
        self.rail_view.configure(height=height,scrollregion=(0,0,width,required))
        if required>height:
            if not self.rail_scroll.winfo_manager():
                self.rail_scroll.pack(side="right",fill="y")
        elif self.rail_scroll.winfo_manager():
            self.rail_scroll.pack_forget()
            self.rail_view.yview_moveto(0)

    def _fit_rail_spacing(self):
        """小窗优先保留停止、风险提示、松键告警和可滚动的记录，不调整任务内容。"""
        compact=self.compact
        self.foot.pack_configure(pady=(4,8) if compact else (9,14))
        self.risk_note.pack_configure(pady=(0,4 if compact else 8))
        self.run_button.configure(padding=(6,8) if compact else (9,11))
        self.stop_button.configure(padding=(6,8) if compact else (7,11))
        self.queue_summary.pack_configure(pady=(2,1) if compact else (6,2))
        self.status_body.configure(pady=4 if compact else 7)
        self.status_body.master.pack_configure(pady=(0,4 if compact else 12))
        self.rail_divider.pack_configure(pady=(1,3) if compact else (2,10))

    def _scroll_log(self,*args):
        """转交滚动条的移动参数，按滚动后的位置决定新记录是否继续贴底。"""
        self.output.yview(*args)
        self._remember_log_position()

    def _user_scroll_log(self,event):
        """鼠标或按键先交给文本控件，等 Tk 默认动作完成后再记录位置。"""
        self._follow_log=False
        self._schedule("log_position",1,self._remember_log_position)

    def _remember_log_position(self):
        """保留向上阅读的选择。沿用原有 0.3% 的底部误差，回到底部才跟随。"""
        self._follow_log=self.output.yview()[1]>=.997

    def _resize_log(self,event):
        """侧栏高度和滚动条变化只安排一次贴底，合并同一批接回记录的重排。"""
        if self._follow_log:
            self._schedule("log_tail",20,self._log_tail)

    def _log_tail(self):
        """排版结束再定位最后一条。用户刚向上滚动时不把视线拉回末尾。"""
        count=f"{len(self.history)} 条"
        if self.log_count.cget("text")!=count:
            self.log_count.configure(text=count)
        if self._follow_log and self.history:
            self.output.see("end")

    def _log_view(self,first,last):
        """日志可完整显示时隐藏滚动条，溢出时再显示，不改变阅读位置。"""
        if float(first)>0 or float(last)<1:
            if not self.log_scroll.winfo_manager():
                self.log_scroll.pack(side="right",fill="y")
        elif self.log_scroll.winfo_manager():
            self.log_scroll.pack_forget()
        self.log_scroll.set(first,last)

    def detect(self):
        """定期只查窗口元数据和两端的设置，失败只报告文字，不获取游戏画面。"""
        started=time.perf_counter()
        try:
            self._detect_window()
        except Exception as error:
            self.ui_fault("窗口探测",error,"窗口状态未核实，稍后重新检查。")
        finally:
            self._detect_peak=max(self._detect_peak,time.perf_counter()-started)
            if not self._destroyed:
                self._schedule("detect",4000,self.detect)

    def _detect_window(self):
        if self.desk.viewer is not None or self.desk.executor is not None:
            self.privacy.sync_mode()
        if (self.desk.background or self.desk.viewer is not None or self.desk.worker is not None
                or self.desk.host and self.desk.host.shortcut):
            # 后台模式的页眉来自当前分身回执，不能用主桌面的其他窗口覆盖。
            # 快捷请求在下一次消息轮询才分派。此前也不以主桌面的身份探测原分身。
            return
        if not self.busy:
            minimized=None
            try:
                game = desktop.locate(observe_minimized=True)
                focus = "焦点在游戏" if desktop.gui.GetForegroundWindow() == game.hwnd else "焦点不在游戏"
                text = f"●  {focus}    {game.size[0]} × {game.size[1]}"
                # 页眉与安全页共用同一对查询结果，未知权限不显示成已确认需要提权。
                level=desktop.input_level(game)
                if level not in desktop.INPUT_LEVELS:
                    reason="权限较高" if level=="game_admin" else "权限未核实"
                    text=f"●  {focus} · {reason}，仅可识别"
            except desktop.WindowPending as error:
                level="waiting" if error.hwnd else "absent"
                game=None
                if error.hwnd and desktop.gui.IsIconic(error.hwnd):
                    minimized=error.hwnd
                    text="○  游戏已最小化"
                else:
                    text="○  游戏窗口尚未就绪" if error.hwnd else "○  未找到可用游戏窗口"
            except desktop.WindowMoved:
                self.window.configure(text="○  游戏窗口移动中，等待复查")
                return
            except RuntimeError as error:
                # 最小化或窗口冲突不能当作进程已退出。撤销分身旧的就绪提示，原窗恢复仍由执行器核实。
                level,game,text="waiting",None,"○  游戏窗口待核实"
                if isinstance(error,desktop.desk_lease.OtherDesktop):
                    text="○  游戏在其他桌面"
                else:
                    self.ui_fault("窗口信息",error,"游戏窗口暂未核实，稍后重新检查。")
            except Exception as error:
                level,game,text="unknown",None,"○  游戏窗口状态待复查"
                self.ui_fault("窗口信息",error,"原窗口或权限暂未核实，稍后重新检查。")
            self.exit_monitor.observe(game)
            self.desk.observed(game,level,minimized=minimized)
            self.privacy.show_level(level)
            set_text(self.window,text)
            # 复用原来的四秒只读轮询。权限恢复也不执行此前被拦下的点击，必须由用户重新发起。
            if self.access_notice and self.status.cget("text")==self.access_notice:
                if level in desktop.INPUT_LEVELS:
                    self.status.configure(text="权限已核实，请重新点击运行",fg=TEAL)
                    self.access_notice=""
                elif level=="absent":
                    self.status.configure(text="未找到游戏窗口，请检查游戏",fg=RED)
                    self.access_notice=""
                else:
                    self.input_ready()
        # 窗口和权限恢复后仍等待本人重新发起任务。

    def input_ready(self):
        """确认前复用页眉权限状态，返回是否可继续准备键鼠任务。此结果不授予输入权限。"""
        if self.desk.occupied:
            self.pending.clear()
            self.status.configure(text="分身正在使用，请在分身里继续或先关闭查看器",fg=TEAL)
            return False
        if self.desk.background:
            # 只允许进入后台的确认路径。实际窗口、进程和权限由分身再次独立校验。
            return not (self.closing or self.offline or self.desk.host.running)
        level=self.privacy.level
        # 未开游戏时可以查看计划。实际窗口、版本、权限与资源由执行器独立核对。
        if self.offline or level not in ("game_admin","unknown"):
            return True
        if level=="game_admin":
            title="游戏权限较高 · 仅可识别"
            reason="请保存计划并退出助手。右键 49号女仆.exe，选择「以管理员身份运行」。"
        else:
            title="权限待核实 · 将自动复查"
            reason="暂时无法核实权限，未启动。助手会自动复查，恢复后请重新点击。"
        # 清除未发起的队列，保留页面、用户勾选和方案。轮询期间同一条提示只写一次。
        self.pending.clear()
        if self.status.cget("text")!=title or not self.history or self.history[-1][1]!=reason:
            self.access_notice=title
            self.status.configure(text=title,fg=RED)
            self.log(reason,True)
            self.refresh()
        return False

    def log(self, text, problem=False, *, local_only=False, stamp=None, display_text=None):
        """按条追加，满 140 条只移走最早的一条。接回的记录保留原时刻，有专门回执的终态仅本地追加。"""
        stamp=stamp or time.strftime("%H:%M:%S")
        if self.busy and self.active=="rotation" and text.startswith(("轮换 ","账号轮换 · ")):
            self.rotation_progress=" · ".join(text.split(" · ")[:3])[:56]
            self.editor.paint_rail()
        if not local_only and hasattr(self,"desk") and self.desk.executor:
            self.desk.executor.line(text,problem,stamp=stamp)
        self.output.configure(state="normal")
        # Tk 的行索引从 1 开始。让长日志仍能滚动查阅，只有用户原本在底部才自动跟随。
        if len(self.history)==self.history.maxlen:
            lines=self.history[0][1].count("\n")+1
            self.output.delete("1.0",f"{lines+1}.0")
        self.history.append((stamp,text,problem))
        self.output.insert("end",stamp+"  ","clock")
        # 保留原始诊断编号。单行接单文案可单独简写，日志裁剪仍按原记录的行数执行。
        shown=display_text if display_text and "\n" not in text and "\n" not in display_text else text
        if shown=="按键已发出 lobby_exit":
            shown="已按 Esc，等待退出旅馆大厅。"
        self.output.insert("end",shown+"\n","problem" if problem else "")
        self.output.configure(state="disabled")
        # 连续回执保留原顺序和每条时间戳，一批只更新一次条数、滚动一次。
        self._schedule("log_tail",None,self._log_tail)


    @contextmanager
    def _group_choices(self):
        """一组同步表单变更只在末尾刷新一次。金额撤销等独立变量回调仍即时执行。"""
        previous=self._grouping_choices
        self._grouping_choices=True
        try:
            yield
        finally:
            self._grouping_choices=previous
            if not previous:
                self.refresh()

    def reset_selection(self):
        """取消勾选并丢弃任何尚未授权的次数，不重置角色、难度和恢复开关。"""
        if self.busy:
            return
        with self._group_choices():
            self.pending.clear()
            for var in self.options.values():
                var.set(False)
            self.vine_lessons.set(False)
            self.vine_build.set(False)
            self.vine_collect.set(False)
            self.vine_finish_free.set(False)
            self.vine_amount.set("30")
            self.coffee_amount.set("未授权")
            self._hotel_reset()
            self._forget_limit()


    def _form_locked(self):
        """普通表单的共用锁。急停、分身入口和已确认队列的继续按钮各走原规则。"""
        return bool(self.busy or self.pending or self.closing or self.desk.occupied)

    def _sync_controls(self,occupied,pushing,advancing,lessons_allowed):
        """占用变化时同步全部入口。日常编辑只调整本次改变锁定条件的控件。"""
        disabled=set()
        if not occupied:
            if (self.waiting or self.watch or self.tools.live is not None or self.desk.background and
                    (self.desk.host.tools or self.desk.host.waiting)):
                disabled.update(self.privacy_inputs)
            if self.offline or not self.privacy.available():
                disabled.add(self.editor.uid_toggle)
            if self._window_loading:
                disabled.update(self._window_inputs)
            if self.takeover.get():
                disabled.update((self.coffee_control,self.coffee_price,self.coffee_actions["fast"]))
            if pushing:
                disabled.update((self.coffee_actions["peak"],self.coffee_actions["fast"]))
            if self.vine_takeover.get():
                disabled.update((self.vine_control,self.chapter_control))
            if advancing:
                disabled.update((self.collect_control,self.finish_free_control))
            if not self.vine_build.get():
                disabled.add(self.direction_control)
            if not lessons_allowed or self.vine_build.get():
                disabled.add(self.lesson_control)
            if self.vine_collect.get() or self.vine_lessons.get():
                disabled.update((self.focus_control,self.finish_free_control))
            if self.vine_lessons.get():
                disabled.update((self.build_control,self.collect_control))
            if self.editor.waiting():
                disabled.add(self.editor.stuck_choice)
            if not self.editor.rows:
                disabled.update(self.editor.edit_buttons)
        # 只缓存上次成功应用的禁用集合。出现绘制异常，下次从真实状态完整核对。
        changed=self.controls if self._controls_locked!=occupied else self._disabled_controls ^ disabled
        self._controls_locked=None
        for item in changed:
            if item in self._hotel_managed:
                continue
            # 两类专用按钮只由各自的绘制逻辑解锁，避免先通用解锁又按资源保护锁回。
            if not occupied and item in (self.editor.launch,self.case_preview_button,self.case_run_button):
                continue
            state="disabled" if occupied or item in disabled else getattr(item,"idle_state",
                  "readonly" if isinstance(item,ttk.Combobox) else "normal")
            if str(item.cget("state"))!=state:
                item.configure(state=state)
        self._disabled_controls=disabled
        self._controls_locked=occupied

    def refresh(self,*trace):
        """同步实际编辑、权限与运行状态。纯切页只刷新该页及右栏。"""
        if self._grouping_choices and trace:
            return
        occupied=self._form_locked()
        if occupied!=self._update_blocked:
            self._update_blocked=occupied
            self.updates.busy_changed()
        # 两项会立即撤销无效额度或选项，不能推迟到下一次切页。
        pushing=self._refresh_coffee()
        # 牌局的联动撤权会写回受监听变量。按更正后的值一次同步，不嵌套刷新其余页面。
        previous=self._grouping_choices
        self._grouping_choices=True
        try:
            advancing,lessons_allowed=self._refresh_vine(occupied=occupied)
        finally:
            self._grouping_choices=previous
        self._sync_controls(occupied,pushing,advancing,lessons_allowed)
        self._hotel_paint(self._hotel_busy())
        self.tools.paint()
        self.desk.paint()
        host=self.desk.background or self.desk.viewer is not None
        set_text(self.shortcut_hint,"分身内急停" if host else "急停")
        self.stop_button.configure(text="停止分身" if host else " 停止 F9",
                                   state="normal" if self.busy or self.pending or self.waiting
                                   or self.tools.live is not None or self.desk.can_stop else "disabled")
        self._paint_rail()

    def _paint_rail(self):
        """按当前编辑页同步说明。运行中由编辑器优先展示真实分身进度。"""
        page=self.current_page
        if page=="cases":
            self.case_summary()
        elif page=="team":
            self._sync_roles()
        elif page=="battle":
            team=self.style_var.get()==tasks.profiles.TEAM
            self.mode_hint.configure(text="保留简化模式，由助手轮切。辅助起手，接破盾和主 C，盾奶按需插队。" if team else
                                     "跟随简化模式提示，穿插普攻、技能和防御。无需读取搭档。")
        elif page=="repeat":
            target=self.repeat_var.get()
            set_text(self.reward_hint," / ".join(tasks.gear.DROPS.get(target,("通关后自动领奖，体力足够时继续挑战。",))))
        self.editor.paint_rail()
        if page=="accounts":
            self.rotation_panel.refresh()
        # 分身和本机的真实进度优先。只有编辑器确实展示手动队列时才算任务名与费用。
        if self.run_button.winfo_manager():
            self._paint_queue()

    def _paint_queue(self):
        """仅在显示手动队列时读取跨页勾选。继续按钮仍需通过原任务的确认与权限核实。"""
        keys=[key for key,choice in self.options.items() if choice.get()]
        ordered=list(self.pending) if self.pending else tasks.queue(keys)
        batch=tasks.sequence.ordered(ordered)
        if batch:
            ordered=batch
        # 队列摘要随副本下拉实时变化，开始后使用确认时冻结的名称。
        names=[]
        for key in ordered:
            if key=="hero":
                names.append(self.method_var.get())
            elif key=="books":
                names.append(self.material_var.get().split()[-1])
            else:
                names.append(tasks.task(key).name)
        summary = "   →   ".join(names[:3]) + (f"  等 {len(names)} 项" if len(names)>3 else "")
        self.queue_summary.configure(text=summary or ("执行中" if self.busy else "还没选择任务"))
        battle = f"{self.style_var.get()}模式   /   {self.tier_var.get()}"
        detail = "可跨页选择，按清单顺序执行。"
        if any(k in keys for k in (*tasks.sequence.DUNGEONS,"repeat")):
            detail = battle + ("   /   "+self.repeat_var.get() if "repeat" in keys else "   /   单场不领取")
            if "gear" in keys:
                detail=battle+"   /   "+self.gear_var.get().split()[0]+"   /   不领取"
        if "repeat" in keys and len(keys) != 1:
            detail = "请只勾选连续刷本，避免重复消费。"
        elif batch:
            detail = "一次确认，自动衔接" + ("   /   "+battle if any(k in batch for k in tasks.sequence.DUNGEONS) else "")
        charge="vine" in keys and self.vine_collect.get()
        if charge:
            detail=f"本局胜利后 · 只领 {self.vine_amount.get()} 点空闲行程这一档"
        if any(k in keys for k in ("coffee","peak","fast")):
            detail=("只接手制作，不新开局" if self.takeover.get() else
                    "按所选营业方式核对行程，不补充。")
        self.summary.configure(text=detail, fg=RED if charge or "repeat" in keys or "single" in keys else DIM)
        title = "继续下一项" if self.pending else ("运行中" if self.busy else f"开始运行  ·  {len(ordered)} 项")
        blocked=self.busy or self.closing or self.desk.occupied or not ordered or self.current_page=="hotel"
        self.run_button.configure(text=title,state="disabled" if blocked else "normal")

    def settings_for(self, key, *, with_battle=True):
        """冻结当前任务所需的值，互不相关的页面不传参数。只读检查不申请切回游戏。"""
        # 只允许本人已保存的两种模式。旧手动槽位不能转成消费授权。
        profile=self.editor.profile.get()
        if profile not in tasks.energy_clock.TRACKED:
            raise ValueError("当前账号识别方式异常，请重开助手后再试。")
        if key in ("case_preview","case_run"):
            # 周本使用不同的编队。只沿用低血量保护阈值，不把城市队伍的角色和职责套到备战页。
            battle=tasks.profiles.Battle(self.case_style.get(),int(self.threshold.get().rstrip("%")))
            return tasks.Settings(battle=battle,tier=tasks.tiers.CHOICES.index(self.case_tiers[self.case_var.get()].get()),
                                  case_stage=self.case_var.get(),profile=profile,
                                  focus_game=self.focus_game.get(),auto_monthly=self.auto_monthly.get())
        battle = tasks.profiles.Battle()
        # 只读搭档时不校验尚在编辑的名单。战前核对仍拒绝重复和冲突的手填。
        if (with_battle and key in (*tasks.sequence.DUNGEONS,"repeat","sequence","daily_plan")
                and self.style_var.get()==tasks.profiles.TEAM):
            names = tuple("" if v.get()=="自动识别" else v.get() for v in self.slot_names)
            roles = tuple("" if v.get()=="默认职责" else v.get() for v in self.slot_roles)
            battle = tasks.profiles.Battle(tasks.profiles.TEAM,int(self.threshold.get().rstrip("%")),names,roles)
        resume = (key in ("coffee","peak") and self.takeover.get()) or (key=="vine" and self.vine_takeover.get())
        selected = self.coffee_var.get()
        level = int(selected.split()[1]) if key in ("coffee","coffee_preview") and not resume and selected.startswith("第 ") else None
        price=self.coffee_amount.get()
        series=selected==tasks.coffee.ADVANCE and not resume
        if series and key in ("peak","fast"):
            raise ValueError("请先退出自动推关，再运行峰值营业或五杯速刷")
        budget=int(price) if key=="coffee" and series and price!="未授权" else None
        auto_price=key in ("coffee","peak","fast") and not resume and not series
        difficulty = self.vine_var.get() if key in ("vine","vine_preview") and not resume and self.vine_var.get()!="沿用当前" else None
        active = key in tasks.AVAILABLE_TASKS or key in tasks.CHECKS or key in ("chores","sequence")
        # 界面只有一个红藤失焦选择。特殊局及单独领奖不承接普通局的续局选项。
        # 明确选择优先。普通局跟随全局时，关闭自动聚焦仍允许手动切回原牌局。
        mode=VINE_STOP
        finish_free=False
        if key=="vine" and not self.vine_collect.get() and not self.vine_lessons.get():
            # 接手只用眼前一局，已禁用的包厢下拉值不能把它当成自动推关。
            finish_free=difficulty!=tasks.vine.vine_ui.ADVANCE and self.vine_finish_free.get()
            mode=self.vine_focus.get()
            if mode not in VINE_FOCUS_MODES:
                raise ValueError("请重新选择红藤牌局的失焦处理方式。")
            if mode==VINE_FOLLOW:
                mode=VINE_AUTO if self.focus_game.get() else VINE_MANUAL
        focus=(mode==VINE_AUTO if key in ("vine","vine_reward") else active and self.focus_game.get())
        # 独立营业和红藤领奖也沿用已保存的记录方式。接手或纯打牌不附加消费许可。
        uses_travel=(key in ("coffee","peak","fast") and not resume
                     or key=="vine_reward" or key=="vine" and self.vine_collect.get())
        track=tasks.needs_profile(key,self.recover.get()) or uses_travel
        settings=tasks.Settings(battle=battle, tier=tasks.tiers.CHOICES.index(self.tier_var.get()),
                              profile=profile if track or profile==tasks.energy_clock.SINGLE else "",
                              gear_stage=tasks.gear.NAMES[tasks.gear.OPTIONS.index(self.gear_var.get())],
                              method_stage=self.method_var.get() if key in ("hero","hero_preview","sequence") else tasks.panels.HERO,
                              material_stage=(tasks.material_cards.NAMES[tasks.material_cards.OPTIONS.index(self.material_var.get())]
                                              if key in ("books","book_preview","sequence") else tasks.panels.BOOK),
                              approach=self.approach.get(), level=level, resume=resume, vine_level=difficulty,coffee_auto=auto_price,coffee_budget=budget,
                              vine_chapter=(tasks.vine.vine_ui.CHAPTERS.index(self.chapter_var.get())
                                            if key in ("vine","vine_preview") and not resume else 0),
                              tutorial_clues=key=="vine" and self.vine_lessons.get(),
                              build_deck=key=="vine" and self.vine_build.get(),
                              build_direction=(self.build_direction.get() if key=="vine" and self.vine_build.get()
                                               else tasks.direction.AUTO),
                              vine_focus=mode in (VINE_MANUAL,VINE_AUTO),vine_finish_free=finish_free,
                              focus_game=focus,repeat_stage=self.repeat_var.get(),
                              threshold_mode=key=="repeat",refill_keep=self._limits()[1] if key=="repeat" else None,
                              auto_monthly=self.auto_monthly.get(),
                              footprints=self.footprints.get() and (key in ("daily","chores") or
                                          key=="sequence" and self.options["daily"].get()))
        # 不同步精力概览的普通入口也要在回菜单前核原页。局内接手仍保留原档案标记。
        if not settings.profile and not tasks.catalog.needs_scene(key,settings):
            return replace(settings,profile=profile)
        return settings

    def begin_check(self, key):
        """搭档和周本查询有导航输入，单独确认，不修改任务勾选或消费预算。"""
        if self.busy or self.pending or key not in tasks.CHECKS or not tasks.player_job(key):
            return
        # 首次点击先去核对游戏版本，不能让用户先确认一次运行，再得知任务根本无法开始。
        # 确认版本后不排队、不自动运行，任务仍然只在用户下一次明确点击时启动。
        if (key in ("energy_read","travel_read") and not self.offline and self.privacy.saved is not None
                and not self.privacy.saved.approved and session_guard.launcher_alive_now(session_guard.desk)):
            self.select_page("safety")
            self.log("请先核对游戏版本，再回到今日计划刷新。")
            self.privacy.identify()
            return
        if self.current_page=="today" and self.editor.switch_account and key in ("energy_read","travel_read"):
            from ui import accounts
            accounts.read_selection(self.editor,key,self.editor.switch_account)
            return
        self.pending.append(key)
        self.begin()

    def _detail(self, key, settings, quota):
        """显示将执行的确切关卡、领取边界和可能自动发放的奖励。"""
        if key=="energy_read":
            return "核对体力倒计时、活跃和足迹。只看时间，不补充。"
        if key=="travel_read":
            return "核对行程和倒计时后回主菜单。不开局，不补充。"
        stage = tasks.tiers.title(settings.tier)
        if key=="case_preview":
            return f"{settings.case_stage} · {stage}。只选阶并按账号更新本周可收取次数和精力，不入场、不领奖。"
        if key in (*tasks.sequence.DUNGEONS,"repeat"):
            start = f"{settings.battle.style}模式，{stage}。首次核实简化模式后沿用。\n"
            if settings.battle.style==tasks.profiles.TEAM:
                start+="会关闭游戏内自动切人和自动大招，保留原有处决设置。\n"
            if key=="hero":
                start+="手法积累 · "+settings.method_stage+"\n"
            if key=="books":
                start+=tasks.material_cards.tab_for(settings.material_stage)+" · "+settings.material_stage+"\n"
            if key=="gear":
                start+=settings.gear_stage+"  ·  "+" / ".join(tasks.gear.DROPS[settings.gear_stage])+"\n"
            if key=="repeat":
                stop=quota.reserve+30
                drug=settings.refill_keep
                line=(f"体力低于 {stop} 点后停止，不用药。" if drug is None else
                      f"保留体力药 {drug} 瓶，体力低于 {stop} 点时自动补。可用药不足或补充会溢出时停止。")
                return start+f"{quota.stage} · 每份 30 点。"+line
            end = "战斗结束后返回主菜单。"
            return start+"精力不足时可进行无奖励挑战。"+end+"不领取，不扣精力。"
        if key=="estate":
            return "普通收益每次启动最多领一次。另领右侧已完成的协助，报告清楚时一键重派，按实际席位核对。不投资或购买房产。"
        if key=="passbook":
            return "只在纪事和行录有红点时各收取一次，核对经验或到账提示后返回。不购买等级，不解锁付费行令。"
        if key=="stages":
            return "领取当前页有红点和领取按钮的阶段卡片。不翻页、不点击前往，不推进剧情。"
        if key in ("daily","chores"):
            details="领取已满进度的文字任务，不点前往。"
            details+="核对总分及红点，领取亮灯的免费足迹档位。" if settings.footprints else "不领取左侧足迹档位。"
            if key=="chores":
                details+="再到雀鸟邮政领取一次可用附件，不删除邮件。"
            return details
        if key in ("coffee","peak","fast"):
            if settings.resume:
                return "仅接手当前制作，停在结算或奖励页，不启动下一轮。"
            mode={"coffee":f"日常营业第 {settings.level} 关" if settings.level else "首个未通关关卡",
                  "fast":"第七关，连续交单五杯后尝试提前结束","peak":"峰值营业一局"}[key]
            if settings.coffee_budget is not None:
                return (f"只打没得星的关卡。本次领奖合计最多用 {settings.coffee_budget} 点空闲行程。"
                        "每关达标后领一次，核账后再走下一关。仅确认无损退出并回到原关，才可同关重开一次。")
            if settings.coffee_auto:
                return f"前往{mode}。按当前行程开一局，达标后领取，行程不足便返回。不会补充行程。"
            return (f"前往{mode}。达标后领一次，消耗 {settings.coffee_cost} 点行程。"
                    "不补充行程。只有已核实未领、无损退出并回到同关同价时，才可重开一次。")
        if key=="vine_reward":
            if type(quota) is not int or quota not in tasks.receipts.VINE_TOPICS:
                return "请先选择要领取的单笔空闲行程额度。"
            return f"从胜局结算页领取 {quota//5} 份奖励，使用 {quota} 点空闲行程。领完退出，不重开。"
        if key=="vine":
            role=tasks.vine.vine_ui.CHAPTERS[settings.vine_chapter]
            entry="只接手当前牌局" if settings.resume else role+" · 包厢"+(settings.vine_level or "沿用当前")
            lesson=("仅首局引导允许用局内临时线索换趋光、双料拉格、默契之冠和金月之冠，共不超过 22 则。"
                    if settings.tutorial_clues else "不使用局内线索，遇到首局指定购买会停下。")
            shop=(f"构筑选用「{settings.build_direction}」。新开、续局和接手时可用本局线索购买、刷新货架，"
                  "也可出售和更换知情者。"
                  if settings.build_deck else lesson+"普通商店跳过。")
            if settings.vine_level==tasks.vine.vine_ui.ADVANCE:
                return (entry+"。按绿勾逐关挑战本角色的未通过关卡，落败后停止。"+shop+
                        "胜利优先结算，跳过可选行程奖励，不进红藤尽头。")
            if settings.vine_finish_free and quota is None:
                destination="退出到竞秘大厅或空闲包厢列表。" if settings.resume else "退出后返回主菜单。"
                return (entry+"。"+shop+"仅本局结算后跳过行程奖励，不消耗行程，不重开。"
                        "遇到「红藤尽头」时选「结算」。"+destination+"本局遇到断线 80 时不自动回城。")
            reward=(f"本局胜利后领取 {quota//5} 份奖励，使用 {quota} 点空闲行程后退出。"
                    if type(quota) is int else "停在结算，不代领行程奖励，不重开。")
            return entry+"。"+shop+reward+"出现「红藤尽头」时保留两个选项。"
        return {
                "party":"核对已启用的搭档并返回。不改变成员或保存配队。",
                "revive":"仅核对战败页的复苏按钮并点击一次。可能返回战斗，助手不继续攻击或再战。",
                "reward_reach":"仅自动寻路。出现领取奖励提示后立即停下，不按 F、不领取、不再战。",
                "seek":"沿奖励标记靠近，看到领取提示后按一次 F。只打开选项，不确认领取。",
                "single":"实际消耗 30 点精力，只领一次，至少保留 140 点。不补充，不再战。",
                "mail":"领取一次可用附件。不会删除邮件。"}[key]

    def _sequence_detail(self,plan,settings):
        """列出本轮实际顺序与领取范围。两种单场同时选中时明确提示会离开未领取的第一处。"""
        rows=["一次确认，依次执行。"+("在分身窗口按 F9 可结束本轮。" if self.desk.background else "按 F9 可以随时结束本轮任务。")]
        for index,key in enumerate(plan,1):
            target={"hero":settings.method_stage,"books":settings.material_stage}.get(key,tasks.task(key).name)
            rows.append(f"{index}. {target}")
        rows.extend(self._detail(k,settings,None) for k in plan if k in tasks.sequence.DAILY)
        rows.extend(self._detail(k,settings,None) for k in plan if k in tasks.sequence.CITY)
        stages=[k for k in plan if k in tasks.sequence.DUNGEONS]
        if stages:
            if "gear" in stages:
                rows.append("行装副本为"+settings.gear_stage+"，对应"+" / ".join(tasks.gear.DROPS[settings.gear_stage])+"。")
            rows.append(f"{settings.battle.style}模式，{tasks.tiers.title(settings.tier)}。副本均不领取奖励。")
            rows.append("战斗结束后返回主菜单。")
            if len(stages)>1 or plan[-1] not in stages:
                rows.append("后续任务会离开未领取的奖励点，奖励可能过期。")
        if stages:
            rows.append("首次检查简化模式，需要时切换并保持，后续同一窗口沿用。")
        if stages and settings.battle.style==tasks.profiles.TEAM:
            rows.append("配队模式会关闭自动切人和自动大招，保留处决设置。")
        return "\n".join(rows)

    def confirmation_scope(self):
        """记录打开确认框时的停止事件。工具先退出，F9 也不会随 live 一同消失。"""
        signals=(self.stop,self.desk.halt,getattr(self.tools.live,"stop",None))
        return self._cancel_epoch,self.stop,tuple(s for s in signals if s and not getattr(s,"_maid49_f9",False))

    def confirmation_current(self,scope):
        """只判断本次手动确认是否被撤销，不能据此授予点击或复用旧任务。"""
        epoch,stop,signals=scope
        return (not self._destroyed and not self.closing and not self.busy and self._cancel_epoch==epoch
                and self.stop is stop and not any(getattr(s,"_maid49_f9",False) for s in signals))

    def begin(self, *, daily_button=False):
        """只允许独立的日常营业单局按钮直接提交。所有入口先冻结同一份设置并核预算。"""
        if self.busy:
            return
        if not self.pending:
            self.pending.extend(tasks.queue(k for k,v in self.options.items() if v.get()))
        if not self.pending or not self.input_ready():
            self._clear_vine_finish()
            return
        key = self.pending[0]
        if key!="vine":
            self._clear_vine_finish()
        batch=tasks.sequence.ordered(list(self.pending))
        plan = quota = None
        try:
            # 检查整队而非仅检查第一项。避免点了日常后才遇到排在后面的行程确认。
            if any(k in self.pending for k in ("coffee","peak","fast")):
                if len(self.pending)!=1:
                    raise ValueError("咖啡须单独执行，请只保留一种营业模式。")
                if key=="fast" and self.takeover.get():
                    raise ValueError("五杯速刷须从首杯开始，请先取消接手。")
                if (not self.takeover.get() and self.coffee_var.get()==tasks.coffee.ADVANCE
                        and self.coffee_amount.get()=="未授权"):
                    raise ValueError("请选择这次自动推关的行程上限。")
            if "vine" in self.pending and len(self.pending)!=1:
                raise ValueError("请在红藤秘弈页面单独运行牌局。")
            if "vine_reward" in self.pending or "vine" in self.pending and self.vine_collect.get():
                if len(self.pending)!=1:
                    raise ValueError("竞秘行程须单独确认，请只勾选红藤。")
                plan=quota=int(self.vine_amount.get())
                tasks.receipts.vine_topic(plan)
            if "repeat" in self.pending and len(self.pending) != 1:
                raise ValueError("连续刷本必须单独勾选，请取消其他任务。")
            if key=="repeat":
                line,_=self._limits()
                plan=(30,line-30,tasks.daily_plan.MAX_RUNS)
                quota=tasks.repeat.validate(plan,stage=self.repeat_var.get())
            if batch:
                key,plan="sequence",batch
            # 纯免费联动不读取未使用的队伍草稿，保留 sequence 原有的足迹及账号设置。
            settings = self.settings_for(key,with_battle=not batch or any(k in tasks.sequence.DUNGEONS for k in batch))
            detail = self._sequence_detail(batch,settings) if batch else self._detail(key, settings, quota)
            # 只提示确实会涉及体力或行程的入口。费用与当前游戏内账号绑定，不按上次显示的余额执行。
            if (key in ("repeat","single","vine_reward") or key=="vine" and plan is not None
                    or key in ("coffee","peak","fast") and not settings.resume):
                detail=self.account_notice(settings)+"\n"+detail
            if tasks.monthly.enabled(key,settings,plan):
                detail+="\n"+tasks.monthly.NOTICE
        except ValueError as error:
            self.pending.clear()
            self._clear_vine_finish()
            self.log(str(error), True)
            self.refresh()
            return
        current=tasks.task(key)
        focus=self._focus_notice(settings)
        if not tasks.catalog.needs_scene(key,settings):
            focus=self._launch_notice()+focus
            # 本机单号不识别 UID，原局接手不走菜单交接。
            if settings.profile==tasks.energy_clock.AUTO:
                detail+="\n本轮先读当前画面左下角的账号编号，读不清才去待办核对。身份有效期间只核一次。"
            detail+="\n从主菜单交接任务，正常结束后回到主菜单。"
            if key=="vine":
                detail+="若留在结算或选择页，后续任务暂停。"
        notice=f"准备运行「{current.name}」\n{detail}\n\n{focus}{self._risk_notice()}"
        approved_day=tasks.energy_clock.day(int(time.time()))
        # 仅「运行日常营业」本次单局以点击为准。接手、自动推关和其他入口仍各自确认。
        direct=(daily_button and key=="coffee" and not settings.resume
                and settings.coffee_auto)
        pending=tuple(self.pending)
        consent=self.confirmation_scope()
        try:
            accepted=direct or messagebox.askokcancel("确认运行",notice,parent=self.root,default="cancel")
        except Exception as error:
            # 确认框创建或关闭失败与取消同样撤销本次金额，绝不带入下一单。
            if self._destroyed:
                return
            self.ui_fault("运行确认",error,"未取得本次确认，未执行任务。")
            accepted=False
        if key in ("coffee","peak","fast"):
            self.coffee_amount.set("未授权")
        if key in ("vine","vine_reward") and not self._destroyed:
            # 确认和取消都清除本次临时选项。已冻结的设置和用户的构筑偏好照旧。
            with self._group_choices():
                if key=="vine":
                    self.vine_lessons.set(False)
                    self.vine_finish_free.set(False)
                self.vine_collect.set(False)
                self.vine_amount.set("30")
        if key=="repeat":
            self._forget_limit()
        # 确认框内仍可收到 F9、关窗或撤单。不能弹出空队列，更不能重建被取消的批次。
        if self._destroyed or self.closing or tuple(self.pending)!=pending:
            return
        if not accepted or not self.confirmation_current(consent):
            self.pending.clear()
            self.refresh()
            return
        if batch:
            self.pending.clear()
        else:
            self.pending.popleft()
        self.start(key,plan=plan,settings=settings,authorized_day=approved_day)

    def start(self,task_id,*,plan=None,settings=None,trial_rows=None,long=False,scheduled=False,
              authorized_day=None,finish_stuck=False,remote_options=None,remote_scene=None):
        """冻结本次明确确认的设置，后台共用一个 F9 停止事件。等待时仍可插入独立任务。"""
        from modules.management.daily_plan import standby
        if self.busy or self.closing:
            return
        if not tasks.player_job(task_id,trial_rows):
            self.log("此入口已关闭，请从功能页重新选择。")
            return
        if task_id=="hotel":
            # 本地接受一次手动确认，分身仅接收已由主端验证并冻结的同一单。
            if (scheduled or self.waiting or self.pending or long or finish_stuck or trial_rows is not None
                    or plan is not None or type(settings) is not tasks.Settings or not settings.hotel_mode
                    or settings.profile!=tasks.energy_clock.AUTO or settings.auto_monthly
                    or remote_options is None and self._hotel_request is not settings
                    or remote_options is not None and (self.desk.executor is None or self.desk.background)):
                self.log("旅馆需要本次独立的手动确认，未安排其他任务。",True)
                return
            self._hotel_request=None
        # 主端下发的准备阶段和本地确认可能交错。只有已经接单的远端请求能进入它自己的后续阶段。
        if self.desk.executor and remote_options is None and self.desk.executor._occupied():
            self.log("分身正在执行原任务，未追加本次请求。",True)
            return
        if not session_guard.launcher_alive_now(session_guard.desk):
            if session_guard.display_connected():
                self.log("正在等分身的最新状态，未追加任务。",True)
                return
            self.cancel()
            self.status.configure(text="启动器已退出，请保存计划后重开",fg=RED)
            return
        if self.catalog is not None:
            self.catalog.close()
        if not self.input_ready():
            if scheduled:
                self.cancel()
            return
        prior=self.waiting
        settings=settings or tasks.Settings(profile=self.editor.profile.get())
        if task_id=="rotation" and (prior or self.pending or scheduled or long or finish_stuck or trial_rows is not None):
            self.log("轮换单独执行，当前等待或排队任务保持原样。",True)
            return
        if (prior and not scheduled and task_id=="daily_plan"
                and (settings.plan_owner or settings.required_profile) not in (None,prior.outcome.account)):
            # 看护和原等待尚未交出。冲突只取消本次新提交。
            self.log("这份计划和等待中的账号不同，已保留原等待。",True)
            return
        try:
            # 独立任务同样绑定本次确认的国服游戏日。从准备、启动到临按都不能把昨日额度续到今天。
            today=tasks.energy_clock.day(int(time.time()))
            if not scheduled and authorized_day!=today:
                raise RuntimeError("游戏日已变化，请重新确认本次任务")
            if self.offline:
                raise RuntimeError("未连接游戏")
            if scheduled and not prior:
                raise RuntimeError("原计划已取消")
            if prior and not self._watching():
                raise RuntimeError("原计划已停止，请重新确认")
            # 保留原勾选交给执行入口再次校验；收据范围和待机唤醒只使用本次已确认的实际清单。
            prepared=plan
            if trial_rows is not None:
                prepared,_=tasks.prepare_trial(plan,trial_rows,settings)
            if task_id=="rotation":
                from modules.management.daily_plan import rotation
                rotation.validate(plan,settings)
                kinds=rotation.topics(plan)
                self.rotation_progress="正在接收本次轮换"
            else:
                kinds=tasks.receipts.preflight_topics(task_id,prepared,settings.footprints,resume=settings.resume,
                                                     refill_keep=settings.refill_keep)
            if task_id=="daily_plan" and plan.cases:
                kinds+=("case_run",)
            self.privacy.before_launch(bool(tasks.receipts.CHARGES.intersection(kinds)) or settings.hotel_claim_energy)
            tasks.energy_clock.check_mode(settings.profile,self.privacy.saved)
            if prior and not self._watching():
                raise RuntimeError("任务已停止，请重新确认")
            style=(prior.style if scheduled else
                   tasks.profiles.Battle(self.case_style.get(),int(self.threshold.get().rstrip("%"))))
        except (ValueError,RuntimeError,OSError) as error:
            self.pending.clear()
            if scheduled:
                self.cancel()
            self.ui_fault("任务预检",error,safety.error_text(error))
            self.status.configure(text="未启动，请检查设置",fg=RED)
            self.select_page("safety")
            return
        # 免领奖离场只在本局禁用断线重试。前后台共用这份设置，失焦恢复另按原选择。
        recover=(self.recover.get() and task_id not in ("case_run","daily_plan","hotel","rotation") and task_id not in tasks.CHECKS
                 and trial_rows is None and not (task_id in ("vine","vine_reward") and plan is not None)
                 and not (task_id=="vine" and settings.vine_finish_free))
        # 主端确认以后在此唯一分流，先于本桌面 F9、输入互斥与任务线程。失败不能回落到主桌面。
        if self.desk.background:
            self.desk.host.job(task_id,plan,settings,trial_rows,style,recover,long,finish_stuck,authorized_day)
            return
        fresh=None
        if remote_options is not None:
            if self.desk.executor is None or scheduled:
                raise RuntimeError("未在本次分身内确认")
            style,recover,fresh=remote_options
        # 子桌面本人主动发起的任务也必须接过正在运行的工具原窗，不能在松键后另挑实例或冷启动。
        local_tool=None
        if (self.desk.executor is not None and remote_options is None and self.tools.live is not None
                and prior is None and not scheduled):
            local_tool=self.tools.live
            bound=local_tool.remote_scene
            if (remote_scene is not None or not bound or local_tool.withdrawn or local_tool.stop.is_set()
                    or getattr(local_tool.stop,"_maid49_scene_window",None) is not bound
                    or getattr(local_tool.stop,"_maid49_window_identity",None)!=bound[1]):
                self.log("分身小工具的原窗或停止状态已变化，未交接任务。",True)
                return
            remote_scene=bound
        # 所有经过分身核图的正式任务都锁定该次原窗。已有游戏不能取得刚启动才有的进城权限。
        if (remote_options is not None or local_tool is not None) and prior is None:
            if (remote_scene is None)==(fresh is None):
                raise RuntimeError("分身任务缺少唯一的原窗交接，未执行")
            supplied=remote_scene if remote_scene is not None else fresh
            if (type(supplied) is not tuple or len(supplied)!=(2 if remote_scene is not None else 3)
                    or type(supplied[0]) is not desktop.Game or supplied[0].size!=desktop.SIZE
                    or type(supplied[1]) is not tuple or len(supplied[1])!=7
                    or supplied[1][:2]!=(supplied[0].pid,supplied[0].hwnd)
                    or session_guard.desk is None
                    or fresh is not None and tasks.catalog.needs_scene(task_id,settings)):
                raise RuntimeError("分身交接的原游戏窗口或任务类型不符，未执行")
        elif remote_scene is not None or fresh is not None:
            raise RuntimeError("原等待计划和本机任务不接收额外的窗口凭据")
        if self.desk.executor:
            executor=self.desk.executor
            if local_tool is not None:
                executor.remote_scene=remote_scene
            try:
                executor.task_started(task_id,scheduled)
            except (RuntimeError,OSError,desktop.pywintypes.error) as error:
                if local_tool is None:
                    raise
                self.desk.channel_error(error)
                self.log("分身原窗口交接失败，未另开游戏或启动任务。",True)
                return
            finally:
                if local_tool is not None:
                    executor.remote_scene=None
        self.access_notice=""
        self._ui_faults.clear()
        self.busy,self.active=True,task_id

        def worker():
            """工作线程仅提交消息。终态消息一定排在松键、热键交接和本轮核账之后。"""
            nonlocal fresh
            def notify(key,value):
                """转发项目约定的进度消息，Tk 控件只在主线程更新。"""
                self.messages.put((key,value))

            def send(text):
                """发送打印到运行栏的任务进度。"""
                notify("log",text)

            def single(bound):
                """执行普通任务或免费试跑。插入长期队列时使用刚核对的游戏窗口。"""
                game,report=bound or (None,notify)
                if fresh and not bound and trial_rows is not None:
                    # 试跑由 tasks.execute 按真实免费清单做唯一一次启动预检，不在这里先处理月卡。
                    game=fresh[0]
                elif fresh and not bound:
                    from modules.session.preflight import full_daily
                    game=full_daily.prepare_game(stop,send,settings,20,kinds=kinds,on_update=notify,
                                           bound_game=fresh[0],task_key=task_id,task_plan=prepared)
                # 单独周本只接受本次预检的手动窗口，不生成自动周本订单，结束时清除本次交接。
                weekly=bool(fresh and not bound and task_id in ("case_preview","case_run"))
                if weekly:
                    stop._maid49_manual=game
                try:
                    return tasks.execute(task_id,stop,send,plan=plan,recover=recover,settings=settings,
                                         estate_sent=self.estate_sent,on_update=report,trial_rows=trial_rows,
                                         expected_game=game,on_roster=lambda names:notify("roster",names))
                finally:
                    if weekly:
                        stop._maid49_manual=None

            future=None
            kind,text="error","任务未完成"
            try:
                if previous is not None:
                    previous.joined()
                if local_tool is not None and (previous is not local_tool or previous.remote_scene is not remote_scene
                        or getattr(previous.stop,"_maid49_window_identity",None)!=remote_scene[1]):
                    raise RuntimeError("独立工具松键后原窗口身份已变化，未启动任务")
                if prior is None:
                    watch.start()
                if stop.is_set() or not watch._healthy():
                    raise RuntimeError("急停保护未就绪")
                if remote_scene is not None:
                    # 原独立工具已经确认松键，先核对核图时的原实例，再进入原任务的正常预检。
                    # 这里没有实际输入、启动或登录许可。核对失败不能转交给后来出现的唯一窗口。
                    if desktop.gui.IsIconic(remote_scene[0].hwnd):
                        # 最小化时只核实例，不能用系统占位尺寸判换窗。由原设置决定还原或等本人切回。
                        safety.before_restore(remote_scene[0],remote_scene[1])
                    else:
                        desktop.locate(stop=stop,expected_game=remote_scene[0])
                if local_start:
                    from modules.session.preflight import desk_game
                    from modules.management.daily_plan import routine_cycle
                    routine_cycle._guard(stop,authorized_day)
                    fresh=desk_game.for_task(stop,send,notify,task_id,settings,locations,day=authorized_day)
                    routine_cycle._guard(stop,authorized_day)
                if task_id=="rotation":
                    text,flags=rotation.run(plan,settings,style,stop,send,notify,authorized_day)
                    notify("rotation_result",flags)
                elif task_id=="daily_plan":
                    text,future=standby.daily(plan,settings,style,stop,send,notify,long=long,waiting=prior,
                                               scheduled=scheduled,authorized_day=authorized_day,
                                               finish_stuck=finish_stuck)
                else:
                    text,future=standby.manual(prior,task_id,settings,stop,send,notify,single,plan=prepared,
                                               authorized_day=authorized_day)
                kind="ok"
            except (Exception,SystemExit) as exc:
                warning=desktop.release_warning(exc)
                # 已有战斗首图不重复登记。工具交接等没有控制器的松键告警仍须留下公共文字记录。
                if (warning or not isinstance(exc,desktop.Stopped)) and not getattr(exc,"_maid_scene_token",None):
                    if not registry.report_error(exc,send):
                        send("本机异常记录未能核实。")
                if warning:
                    kind,text="release_warning",warning
                else:
                    text=registry.task_error(exc)
            finally:
                # 热键所有权只移交给已经核实的等待。取消、异常、普通完成时注销，并排空末尾的 F9。
                watch_error=False
                if kind!="ok" or not future or stop.is_set():
                    future=None
                    try:
                        watch.close()
                    except Exception as error:
                        watch_error=True
                        stop.set()
                        if kind!="release_warning":
                            kind,text="release_warning","急停看护退出或 F9 注销未确认，请检查键鼠"
                        if not registry.report_error(error,send):
                            send("看护异常记录未能核实。")
                if remote_scene is not None and getattr(stop,"_maid49_scene_window",None) is remote_scene:
                    # 下一轮定时唤起会有新的核窗流程，不可沿用本次已有窗口交接。
                    vars(stop).pop("_maid49_scene_window",None)
                if task_id=="hotel":
                    vars(stop).pop("_maid49_hotel_request",None)
                if watch.pressed and not watch_error and kind!="release_warning":
                    kind,text="error",desktop.STOP_MESSAGES["f9"]
                notify("armed",future)
                notify(kind,text)

        # 看护准备、工具交接、展示与线程创建共用一次未启动收尾。
        job=None
        try:
            # 新的一单只展示这一单随后发来的项号和阶段，不能带入上一次的副本信息。
            self.editor.new_run(task_id=="daily_plan")
            self._last_run_activity=None
            self._had_skips=False
            self._has_remaining=False
            self._tucked=False
            self._scheduled_run=scheduled
            if prior is None:
                self.watch=None
                self.stop=threading.Event()
                self.watch=session_guard.Emergency(self.stop)
            watch,stop=self.watch,self.stop
            # 本次提交只初始化一次。周本、日常和试跑子控制器共用此停止事件，重进任务片段不会重置次数。
            stop._maid49_menu_returns=0
            # 独立地产、今日计划和插入任务在本次助手启动中共用送达标记，不按进出菜单重置。
            stop._maid49_estate_sent=self.estate_sent
            # 长期待机共用急停事件，但每次手动插入或重新唤醒都另起诊断批次。同次预检和正式执行再共用。
            vars(stop).pop("_maid49_diag_group",None)
            if remote_scene is not None:
                stop._maid49_scene_window=remote_scene
                stop._maid49_window_identity=remote_scene[1]
            if remote_options is not None and prior is None and task_id in ("energy_read","travel_read"):
                # 本次分身刷新绑定刚核实的进程、句柄和尺寸。重接原窗不冒充刚由启动器拉起的新游戏。
                stop._maid49_read_window=self.desk.executor.panel.verified
            if fresh and prior is None:
                # 冷启动的身份只交接给紧接着的这一轮。后续仍须核实同一版本、原窗口和进城画面。
                stop._maid49_opened,stop._maid49_opened_identity,stop._maid49_boot=fresh
            # 本地首次任务和已接到启动命令的分身严格分流，不能在分身准备后又从主桌面启动一份游戏。
            locations=tuple(str(item) if item is not None else None for item in (self.desk.chosen,self.desk.folder))
            local_start=remote_options is None and local_tool is None and prior is None and not scheduled
            # 一次只能有一个执行器操作前台。独立工具把热键、鼠标和键盘交给本次任务。
            previous=self.tools.transfer()
            if task_id=="hotel":
                stop._maid49_hotel_request=settings
                stop._maid49_story=threading.Event()
            else:
                stop._maid49_story=self.tools.allowed
            if task_id in ("vine","vine_reward"):
                # 本机和分身执行端均已接过本单。只留显示文字，不把一次性选择写回控件。
                self._vine_local_note=self._vine_caption(task_id,vars(settings),plan)
            self.refresh()
            name=tasks.task(task_id).name
            self.status.configure(text=f"正在运行  ·  {name}",fg=TEAL)
            self.log("开始"+name)
            if scheduled:
                self.editor.progress(1)
            job=threading.Thread(target=worker,name="阿芙任务",daemon=True)
            job.start()
        except Exception as error:
            # 已经启动的线程自行发送回执，不能在界面线程伪造第二份终态。
            if job is not None and job.ident is not None:
                self.ui_fault("线程启动",error,"已创建任务线程，等待原线程回执。")
                return
            self.stop.set()
            if self.tools.live is not None:
                self.tools.live.cancel()
            try:
                if self.watch is not None:
                    self.watch.close()
            except Exception as close_error:
                self.ui_fault("看护退出",close_error,"看护退出未确认，请检查键鼠。")
                result="release_warning","急停看护退出或 F9 注销未确认，请检查键鼠"
            else:
                result="error","任务线程未能启动，没有向游戏发送操作"
            self.messages.put(("armed",None))
            self.messages.put(result)
            self.ui_fault("未启动",error,"任务准备或线程创建失败，本单未执行。")


    def _warn_release(self):
        """键鼠释放不明时留在本机运行栏。后台不还原、不弹窗，子端仍按原通道回执。"""
        self._cancel_epoch+=1
        self.pending.clear()
        if self.desk.executor is not None:
            return
        self.closing=False
        try:
            self.status.configure(text="松键结果未确认，请立即检查键鼠",fg=RED)
            if not self.release_banner.winfo_manager():
                self.release_banner.pack(side="top",fill="x",before=self.risk_note,pady=(0,5))
        except Exception as error:
            # 告警绘制失败仍需交回工具开关、完成任务收尾，并记录原始释放原因。
            self.ui_fault("松键提示",error,"松键未确认，请立即检查键鼠。")

    def pump(self):
        """即使单条界面消息出错也要继续接收急停、松键和终态。绝不把已取出的请求放回队列。"""
        self._ending_message=None
        started=time.perf_counter()
        try:
            self._pump()
        except Exception as error:
            # 仅已取到正式终态才可解除占用。普通显示错误不能清队、唤醒计划或重发动作。
            ending=self._ending_message
            if ending:
                self.stop.set()
                self.pending.clear()
                self.busy=False
                if ending=="release_warning":
                    self._warn_release()
            self.ui_fault("收尾" if ending else "消息处理",error,"有回执未能完整显示，请核对本轮记录。")
            if ending:
                self.tools.cancel()
                self._end_wait()
                prompt="松键结果未确认，请立即检查键鼠" if ending=="release_warning" else "任务收尾显示异常，请核对原记录"
                self.status.configure(text=prompt,fg=RED)
                self.refresh()
        finally:
            self._ending_message=None
            self._pump_peak=max(self._pump_peak,time.perf_counter()-started)
            if not self._destroyed:
                self._schedule("messages",10 if not self.messages.empty() else 60,self.pump)

    def _pump(self):
        """处理后台回执，成功后给出下一项起点，失败或停止后清空待执行项。"""
        # 先收停止与分身状态，再按原顺序处理消息。以约一帧的 12 毫秒留出导航重绘时间。
        # 单条更新不可拆分，至少处理一条。保留 64 条上限和积压时的快速轮询。
        slice_end=time.monotonic()+.012
        # 急停先锁存。注销监视的故障要继续报告，不能挡住同轮松键回执。
        for signal in (self.stop,self.desk.halt,getattr(self.tools.live,"stop",None)):
            if getattr(signal,"_maid49_f9",False) and not getattr(signal,"_maid49_exit_cancelled",False):
                try:
                    self.exit_monitor.cancel(source=signal)
                    signal._maid49_exit_cancelled=True
                except Exception as error:
                    self.ui_fault("撤销退出监视",error,"F9 已停止运行，退出监视撤销待核实。")
        # 分身或时钟的独立故障不能持续挡在任务信箱之前。
        self._poll_unclear=False
        for source,poll in (("分身",self.desk.poll),("退出监视",self.exit_monitor.poll)):
            try:
                poll()
            except Exception as error:
                self._poll_unclear=True
                self.ui_fault(source,error,source+"状态未核实，等待原回执。")
        now=int(time.time())
        try:
            if not self.closing and self.editor.displayed_second!=now:
                if self.editor.displayed_second is None or self.editor.displayed_second//60!=now//60:
                    self.show_day()
                self.editor.update_time()
                if self.current_page=="weekly":
                    self.editor.history_clock()
        except Exception as error:
            self.ui_fault("计时",error,"本地计时暂时无法更新，原任务仍按工作线程回执处理。")
        # 独立看护在按键线程阻塞时也能松键。这里再清除界面队列，保留已编辑的草稿供本人保存。
        if not session_guard.display_connected() and (not self.stop.is_set() or self.pending
                                                    or self.tools.live is not None):
            self.cancel()
            self.status.configure(text="启动器已退出，请保存草稿后重开",fg=RED)
        # 手牌或日志短时密集时也给主线程留出处理急停和关闭的机会。剩余消息按原顺序由下一次轮询接收。
        for index in range(64):
            if index and time.monotonic()>=slice_end:
                break
            try:
                kind,text=self.messages.get_nowait()
            except queue.Empty:
                break
            if kind in ("ok","error","release_warning"):
                # 交接线程未能启动或 joined 超时，可能只送来普通错误。只合并原停止事件上的告警。
                if self._tool_release_stop is self.stop and kind!="release_warning":
                    kind,text="release_warning","小工具松键未确认，请立即检查键鼠。"+text
                self._tool_release_stop=None
                self._ending_message=kind
            if self.desk.executor and kind not in ("ok","error","release_warning","armed"):
                self.desk.executor.notice(kind,text)
            if kind=="sequence_item":
                # 分身已在界面线程完成目录核对与同步。普通前台继续使用原本的执行顺序和日志。
                continue
            if kind in ("tool_line","tool_end"):
                # tool_end 可早于任务的失败回执，必须在 live 被清空前记住本次松键结果。
                if kind=="tool_end" and text is self.tools.live and text.release_failed:
                    if self.busy:
                        self._tool_release_stop=self.stop
                    else:
                        self._warn_release()
                self.tools.message(kind,text)
                continue
            if kind=="version":
                self.privacy.identified(text)
                continue
            if kind=="rotation_row":
                if self.busy and self.active=="rotation":
                    self.rotation_panel.member(*text)
                continue
            if kind=="rotation_result":
                # 主控重连时照常使用分身已有的跳过、余项字段，不从摘要文字反推终态。
                if self.busy and self.active=="rotation":
                    self._had_skips|=text[0]
                    self._has_remaining|=text[1]
                continue
            if kind=="progress":
                # 本机与分身共用运行记录的固定结果词。仅供状态栏汇总，不能据此补领、续跑或写账。
                if self.busy:
                    results=tasks.run_history.RESULTS
                    if text[2] in (results["skipped"],results["remaining_skipped"]):
                        self._had_skips=True
                    if text[2] in (results["remaining"],results["remaining_skipped"]):
                        self._has_remaining=True
                self.meter.progress(text)
                continue
            if kind=="focused":
                # 工作线程只传已核实的句柄，只有主线程能操作 Tk。回执迟到、窗口变化或 F9 时不再最小化。
                if self.busy and not self.stop.is_set() and not self.offline and not self.closing:
                    try:
                        if self.root.winfo_viewable() and desktop.gui.GetForegroundWindow()==text:
                            self.root.iconify()
                            self._tucked=True
                    except (tk.TclError,desktop.pywintypes.error) as error:
                        self.ui_fault("收起助手",error,"未能收起助手，保留当前窗口。")
                continue
            if kind=="window":
                self.meter.window(text)
                continue
            # 进度不是完成回执。即使已经看到 100 分，仍要等五个勾和任务最终结果。
            if kind=="travel":
                self.editor.read_local(text)
                continue
            if kind=="case":
                # 周次数在余额之后单独写入。此通知只更新本地展示，绝不能提前结束正在挑战的任务。
                self.editor.read_local(text[0])
                continue
            if kind=="activity_result":
                # 仅接收本次日常最后一步的回读，历史满分不能替本轮作证。
                self._last_run_activity=text
                continue
            if kind in ("phase","activity","energy","dashboard"):
                if kind=="phase":
                    self.editor.progress(text)
                elif kind=="activity":
                    self.editor.activity(text)
                elif kind=="energy":
                    self.editor.sync(text[0],reading=text[1])
                else:
                    self.editor.sync(text[0],meter=text[1],progress=text[2])
                continue
            if kind == "roster":
                self.seen = text
                self._sync_roles()
                continue
            if kind == "log":
                self.log(text)
                # 窗外仅展示白名单事件。主日志仍保留完整的本次运行说明。
                self.meter.message(text)
                continue
            if kind=="armed":
                # 等待期间手动调用失败时也应撤销旧授权，防止界面遗留一个看似仍生效的勾选。
                prior=self.waiting
                self.waiting=text
                if not text:
                    self.watch=None
                    if prior:
                        self.editor.long_mode.set(False)
                        self.editor.long_changed()
                continue
            # 只有任务线程和主控约定的三种终态才能结束本轮。未识别的展示通知不能清空队列、
            # 取消计时或伪造完成回执。子端的协议、窗口、账号和释放校验独立执行，不走此分支。
            if kind not in ("ok","error","release_warning"):
                if not self._notice_missing:
                    self._notice_missing=True
                    self.ui_fault("未知通知",ValueError("未登记的界面通知"),"有一条界面通知未识别，继续等待原任务结果。")
                continue
            self._notice_missing=False
            if getattr(self.stop,"_maid49_f9",False):
                try:
                    self.exit_monitor.cancel()
                except Exception as error:
                    self.ui_fault("终态撤销监视",error,"F9 已生效，退出监视撤销待核实。")
            self.busy = False
            try:
                self.meter.finish()
                if kind!="release_warning" and self.active in ("daily_plan","rotation") and self._tucked and not self.closing:
                    self._unfold_daily()
            except Exception as error:
                self.ui_fault("进度收尾",error,"任务展示未完全恢复，继续处理原回执。")
            release_issue=kind=="release_warning"
            if release_issue and session_guard.desk is not None:
                session_guard.desk.unsafe=True
                session_guard.desk.cancel("未确认松键或看护退出")
            if release_issue:
                # 即使此前发出了取消或关闭请求，也必须先说明键鼠状态未获确认，不允许自动接续。
                self._warn_release()
                kind="error"
            elif self.stop.is_set():
                # 保留工作线程的已脱敏错误及松手前首因。清理设置的停止事件不应覆盖启动失败。
                reason=text if kind=="error" and text else "已停止"
                kind, text = "error", reason+"，后续任务已取消"
            # 未达标时正常收尾，不把失败页退出回执当成过关，也不触发通用急停。
            coffee_unmet=kind=="ok" and registry.coffee_unmet(self.active,text)
            vine_lost=not release_issue and registry.vine_lost(self.active,text)
            if self.desk.executor:
                self.desk.executor.task_finished(kind=="ok" and not (coffee_unmet or vine_lost),text,release_issue)
            else:
                self.log(text,kind=="error" or coffee_unmet or vine_lost)
            if kind != "ok":
                self.pending.clear()
            if self.pending:
                next_task = tasks.task(self.pending[0])
                if self.pending[0] in tasks.sequence.ORDER:
                    self.log(f"下一项「{next_task.name}」从主菜单交接，请点「继续下一项」核对。")
                else:
                    self.log("下一项请打开 " + next_task.entry + "，再点「继续下一项」。")
            state = "等待切换页面" if self.pending else ("本次运行结束" if kind == "ok" else "已停止，请查看记录")
            # 打完和到账分别展示。结算留给用户时无须恢复窗口或覆盖游戏画面。
            if not self.pending and vine_lost:
                state="竞秘失败 · 详见运行记录"
            elif not self.pending and kind=="ok" and self.active in ("vine","vine_reward"):
                if "竞秘已核账" in text:
                    state="胜局奖励已领取 · 已核账"
                elif self.active=="vine" and "已离开结算，未领行程奖励" in text:
                    state="已离开结算 · 未用行程"
                elif "红藤尽头" in text and "未领取" in text:
                    # 双选项页尚未进入胜局统计，不能显示成已经结算或到账。
                    state="竞秘成功 · 待选去向 · 未用行程"
                elif "未领取" in text or "未用行程" in text:
                    state="保留结算 · 未用行程"
            color=TEAL if kind=="ok" and not state.startswith("竞秘失败") else RED
            if not self.pending and coffee_unmet:
                state="营业未达标 · 本局未扣行程" if text==tasks.coffee.UNMET else "推关已结束 · 末局未达标，末局未扣行程"
                color="#8b4b22"
            if self.active=="daily_plan" and kind=="ok":
                activity=self._last_run_activity
                if activity is not None and activity.complete:
                    state=f"活跃 {activity.score} · 五档已核实"
                    self.editor.progress(5)
                else:
                    state=("已收可领档位 · 还差 "+str(100-activity.score)+" 分"
                           if activity and activity.score<100 else "足迹待核实")
                    color="#8b4b22"
            # 漫游五档与计划逐项完成是两种结果。任何主动跳过均保留提示，主日志仍按实际项目分别记录。
            if kind=="ok" and self._had_skips:
                state=("漫游五档已核实 · 其他项目有跳过" if self.active=="daily_plan"
                       and self._last_run_activity and self._last_run_activity.complete else "本轮有跳过 · 详见运行记录")
                color="#8b4b22"
            if kind=="ok" and self._has_remaining:
                # 五档已领也可能还缺固定份数。保留活跃回执，不把本轮收尾写成全部完成。
                state+=(" · 计划有余项" if self.active=="daily_plan" else " · 有余项")
                color="#8b4b22"
            if self.active=="rotation":
                self.rotation_panel.live.clear()
                if kind=="ok":
                    incomplete=self._had_skips or self._has_remaining
                    state="轮换有未完成项 · 查看记录" if incomplete else "轮换完成 · 详见运行记录"
                    color="#8b4b22" if incomplete else TEAL
                if not self.closing and self.current_page=="accounts":
                    self.rotation_panel.show()
            if kind!="ok" and self.desk.background and self.desk.host.stop_source:
                state="分身已停止 · "+self.desk.host.stop_source
            if self.desk.background and self.desk.host.draining:
                state="等待分身停止回执，可在分身按 F9"
            if release_issue:
                state="松键结果未确认，请立即检查键鼠"
            self.status.configure(text=state, fg=color)
            if self.active=="daily_plan" and self.editor.launching:
                # 用户以后可以取回已保存的方案或只载入未完成的固定行。失败后也绝不沿用原额度。
                self.editor.finish_plan()
            if self.waiting and not self.stop.is_set() and kind=="ok":
                line=self.waiting.description()
                self.editor.long_mode.set(True)
                self.editor.finish_stuck.set(self.waiting.finish_stuck)
                self.editor.long_changed()
                self.editor.next_run.configure(text=line)
                prefix=("有余项 · " if self._has_remaining else "")+("有跳过 · " if self._had_skips else "")
                if vine_lost or coffee_unmet:
                    prefix=state+" · "
                self.status.configure(text=prefix+"等待中  ·  "+line,fg=color)
                self.log("已安排 "+line+"。期间可以单独运行任务，按 F9 取消。")
            elif self.desk.background and self.desk.host.waiting:
                # 等待由子会话负责。主端结束本轮工作时不可清掉分身刚刚回传的等待状态。
                if kind=="ok" and not self.stop.is_set():
                    prefix=("有余项 · " if self._has_remaining else "")+("有跳过 · " if self._had_skips else "")
                    if vine_lost or coffee_unmet:
                        prefix=state+" · "
                    self.status.configure(text=prefix+"后台等待中",fg=color)
                elif not release_issue:
                    self.log("本次操作未完成，分身仍有已确认的等待。可点「停止分身」取消。",True)
            elif self.waiting or self.active=="daily_plan" or self._scheduled_run:
                self._end_wait()
            self._scheduled_run=False
            # 正常完成后只恢复本人主动勾选的独立工具。手动停止或异常一律撤销这些勾选。
            if kind!="ok" or vine_lost or self.stop.is_set():
                self.tools.cancel()
            else:
                self.tools.sync()
            self.refresh()
            self._ending_message=None
        # 在本轮收发结束后再销毁主页，避免在处理接单回执时重入 Tk。子端不走这条分支。
        if self.desk.host and self.desk.host.may_leave():
            self.closing=True
            self.root.destroy()
            return
        if self.closing and self.desk.close_ready():
            self.root.destroy()
            return
        # 先把可能存在的取消或结束回执交给界面，再判断是否唤醒等待计划。有积压时 10 毫秒后重新收发。
        if self._poll_unclear and self.waiting and not self.busy and not self._watching():
            # 不能在外部通道状态未明时唤醒，但 F9 和失效看护的清理不能被轮询异常挡住。
            self.cancel()
        elif not self._poll_unclear and self.messages.empty():
            self._wake(now)


    def _local_f9(self,_event):
        """本机发起的注销先撤销。查看分身时，其余游戏任务仍由分身自己的急停接收。"""
        host=self.desk.host
        if host and host.exiting_view:
            self.desk.stop()
            return "break"
        if host and host.logout.active:
            # 注销由主界面发起。即使查看器已断开或仍选中后台，等待提交期间也能撤销。
            # 已向 Windows 提交的请求只能标记待核，不提示已撤销，更不能重发。
            host.logout.cancel()
            return "break"
        if self.desk.viewer is not None or self.desk.background:
            return
        if self.desk.lease is not None:
            # 该进程已在子会话内，沿用本桌面看护的撤销逻辑，启动线程和任务队列一起收尾。
            session_guard.mark_f9(self.desk.halt)
        self.cancel()
        return "break"

    def stop_all(self):
        """只供显式停止按钮调用。主端可手动撤销分身，键盘快捷键走本桌面的独立入口。"""
        try:
            self.desk.stop()
        finally:
            self.cancel()
        if self.desk.host and self.desk.host.draining:
            self.status.configure(text="等待分身停止回执，可在分身按 F9",fg=RED)

    def cancel(self):
        """停止当前任务，丢弃所有未执行项。"""
        self._cancel_epoch+=1
        self.stop.set()
        if self.tools.live is not None:
            self.tools.live.cancel()
        self.pending.clear()
        failures=[]
        for cleanup in (self.exit_monitor.cancel,self.tools.cancel,self._end_wait,self.meter.finish,self._clear_vine_finish):
            try:
                cleanup()
            except Exception as error:
                failures.append(error)
        for error in failures:
            self.ui_fault("撤销任务",error,"已请求停止，部分收尾状态待核实。")
        # 子端退出时已撤销队列、工具和监视。不要先重绘所有玩法页面再交还原管道的松键回执。
        if self.closing and self.desk.executor is not None:
            return
        self.status.configure(text="正在停止" if self.busy else "已停止", fg=RED)
        self.refresh()

    def close(self):
        """主桌面有分身时只关闭主页。其余本地工作仍等待线程释放按键后再退出。"""
        if self.desk.executor and not self.desk.ending and not self.closing:
            self.desk.executor.hide_local()
            return
        host=self.desk.host
        if host and host.logout.active:
            # 关主页时取消尚未发送的注销。本机只对已经送出的 Windows 请求保留待核状态。
            host.logout.cancel()
        if host and self.desk.viewer:
            host.request_leave()
            return
        self.closing = True
        try:
            self.desk.stop(exit_view=True)
        finally:
            self.cancel()
