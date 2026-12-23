"""49号女仆的 Windows 界面。任务线程只写队列，所有控件仅在主线程更新。"""
import queue
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk
from pathlib import Path
from collections import deque

from dataclasses import replace

import desktop
import tasks
from engine import gambit_roles,shop_budget
from devtools import safety,session_guard,version_info,release_ui,desk_theme as theme
from devtools.desk_theme import BG,PAPER,INK,DIM,ROSE as TEAL,LIGHT,NAVY,RED,FONT




# 普通红藤牌局独立选择失焦行为。默认松键停止，自动切回必须由玩家在这里明确选择。
VINE_STOP="失焦停止"
VINE_MANUAL="手动切回后继续"
VINE_AUTO="自动切回后继续"
VINE_FOCUS_MODES=(VINE_STOP,VINE_MANUAL,VINE_AUTO)

# 与 weekly_plan.remaining 一致，先按关卡扣本机已核实的次数，再按计划顺序抵扣其余已领次数。
CASE_CREDIT="本周手动领过的奖励若查不到对应关卡，就从计划第一项开始抵扣次数。"


def label(parent, text, size=10, color=INK, bold=False, **options):
    """继承父容器底色，返回使用本机中文字体的文本控件。"""
    # Windows 的缩放率可能与 Tk 启动时不同，统一使用像素字号控制最小布局。
    return tk.Label(parent, text=text, font=(FONT, -round(size*1.4), "bold" if bold else "normal"),
                    fg=color, bg=parent["bg"], anchor="w", justify="left", **options)


def button(parent, text, callback, bg=LIGHT, fg=TEAL):
    """建立统一的键盘可访问按钮，按压时保持文字清晰。"""
    style="Primary" if bg==TEAL else "Danger" if fg==RED else "Soft"
    return theme.action(parent,text,callback,style=style,pad=(13,8))


class CatalogView:
    """本地图鉴窗口。只检索打包数据，不接入游戏、不占用任务线程、不保存关键词。"""

    def __init__(self,owner):
        """以助手为唯一父窗口，建立类别、关键词、条目表及实时价说明。"""
        from engine import catalog
        self.owner=owner
        self.window=win=tk.Toplevel(owner.root)
        win.title("49号女仆  ·  桌边服务图鉴")
        win.configure(bg=BG)
        win.transient(owner.root)
        win.geometry("940x645")
        win.minsize(690,480)
        win.protocol("WM_DELETE_WINDOW",self.close)
        win.bind("<Escape>",lambda _:self.close())
        heading=tk.Frame(win,bg=NAVY,padx=22,pady=16)
        heading.pack(fill="x")
        label(heading,"桌边服务图鉴",15,PAPER,True).pack(side="left")
        button(heading,"实战手册",self.show_manual).pack(side="right")
        label(heading,f"{len(catalog.ITEMS)} 件   /   仅查看",10,"#b7e4df").pack(side="right",padx=14)
        self.family=tk.StringVar(win,"全部")
        self.query=tk.StringVar(win)
        top=tk.Frame(win,bg=BG,padx=20,pady=12)
        top.pack(fill="x")
        category=ttk.Combobox(top,state="readonly",width=10,style="Panel.TCombobox",font=(FONT,-14),
                             textvariable=self.family,values=("全部","知情者","火漆印章","拉格汽水"))
        category.pack(side="left")
        label(top,"名称、搭配、来源或基价",10,DIM).pack(side="left",padx=(14,9))
        entry=ttk.Entry(top,textvariable=self.query,font=(FONT,-15))
        entry.pack(side="left",fill="x",expand=True,ipady=4)
        button(top,"重置",self.clear).pack(side="left",padx=(9,0))
        # 下方说明固定在窗口底部，缩放时优先保留搜索和单价，列表独立滚动。
        tail=tk.Frame(win,bg=PAPER,padx=20,pady=12)
        tail.pack(side="bottom",fill="x")
        self.detail=label(tail,"",11,TEAL,True)
        self.detail.pack(fill="x")
        self.info=label(tail,"",10,INK)
        self.info.pack(fill="x",pady=(5,2))
        # 说明独立换行，缩小窗口时仍能读到完整的触发条件与搭配建议。
        tail.bind("<Configure>",lambda e:[w.configure(wraplength=max(e.width-44,260))
                                           for w in (self.detail,self.info)])
        label(tail,"基价与情绪价均以本局线索计。名柬另用古董币兑换，助手不会代换。",9,DIM).pack(fill="x")
        table=tk.Frame(win,bg=PAPER)
        table.pack(fill="both",expand=True,padx=20,pady=(0,12))
        style=ttk.Style(win)
        style.configure("Guide.Treeview",rowheight=31,font=(FONT,-14),background=PAPER,
                        fieldbackground=PAPER,foreground=INK,relief="flat",borderwidth=0)
        style.configure("Guide.Treeview.Heading",font=(FONT,-13,"bold"),foreground=INK,padding=(0,6))
        style.map("Guide.Treeview",background=[("selected",TEAL)],foreground=[("selected",PAPER)])
        columns=(("name","商品",130),("family","类别",93),("rank","稀有度",85),("cost","基价",59),
                 ("mark","效果摘要",331),("usage","策略",96))
        self.rows=tree=ttk.Treeview(table,show="headings",columns=[key for key,_,_ in columns],
                                    selectmode="browse",style="Guide.Treeview")
        for key,title,width in columns:
            tree.heading(key,text=title,anchor="center")
            tree.column(key,width=width,minwidth=50,anchor="w" if key=="mark" else "center")
        tree.tag_configure("odd",background="#f2f6f8")
        scrollbar=ttk.Scrollbar(table,orient="vertical",command=tree.yview)
        tree.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right",fill="y")
        tree.pack(fill="both",expand=True,side="left")
        tree.bind("<<TreeviewSelect>>",self.describe)
        self.query.trace_add("write",self.populate)
        self.family.trace_add("write",self.populate)
        self.populate()
        entry.focus_set()

    def populate(self,*_):
        """过滤商品并默认选中首项。仅刷新 Tk 窗口的临时行，不写文件。"""
        from engine import catalog,build
        tree=self.rows
        tree.delete(*tree.get_children())
        rows=catalog.search(self.query.get(),self.family.get())
        for index,row in enumerate(rows):
            usage="可构筑" if row.name in build.KNOWERS or row.name in build.LAGER else "仅识别"
            tree.insert("","end",iid=row.name,values=(row.name,row.family,row.rarity or "—",row.base,
                        row.notes[0],usage),tags=("odd",) if index%2 else ())
        if rows:
            tree.selection_set(rows[0].name)
            tree.focus(rows[0].name)
            tree.yview_moveto(0)
        self.describe()

    def describe(self,*_):
        """展示当前条目的基价及已知情绪价，和实际购买按钮的价格识别完全分离。"""
        from engine import catalog,build
        chosen=self.rows.selection()
        if not chosen:
            self.detail.configure(text="没有匹配的商品")
            self.info.configure(text="试试一个名称片段、牌型或价格数字。")
            return
        row=catalog.ITEMS[chosen[0]]
        effect,tip,unlock=row.notes
        self.detail.configure(text=f"{row.name}   ·   {effect}")
        prices=f"基价 {row.base}"
        if row.family=="知情者":
            prices+="      "+"      ".join(f"{tag} {row.cost(tag)}" for tag in catalog.PREMIUM if tag)
        status="参与构筑评分" if row.name in build.KNOWERS or row.name in build.LAGER else "只识别，暂不自动选购"
        parts=[tip,"   ·   ".join(value for value in (prices,unlock,status) if value)]
        self.info.configure(text="\n".join(parts))

    def show_manual(self):
        """仅响应读者主动点击，使用系统关联应用打开随包的本地手册。打开失败时不启动外部下载。"""
        import os
        source=Path(__file__).resolve().with_name("红藤秘弈实战手册.html")
        try:
            if not source.is_file() or source.is_symlink() or source.resolve(strict=True)!=source:
                raise FileNotFoundError
            os.startfile(str(source))
        except OSError:
            messagebox.showinfo("红藤实战手册","无法打开本地手册，仍可在此窗口查询全部商品。",parent=self.window)

    def clear(self):
        """重置当前窗口的查询条件，不影响牌桌设置。"""
        self.query.set("")
        self.family.set("全部")

    def close(self):
        """销毁图鉴子窗口并释放父窗口引用。"""
        self.owner.catalog=None
        self.window.destroy()


class Assistant:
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
        root.bind("<Destroy>",self._teardown,add="+")
        # 地产普通收益在本次助手窗口中至多点击一次，切页、取消队列或冷却结束均不清除此标记。
        self.estate_sent = threading.Event()
        self.busy = self.closing = False
        self.pending = deque()
        # 只追踪最近一次权限提示，定时刷新不能覆盖其后由用户触发的任务和急停状态。
        self.access_notice = ""
        self.history = deque(maxlen=140)
        self.controls, self.pages, self.nav = [], {}, {}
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
        self._notice_missing=False
        self.gear_var = tk.StringVar(root, tasks.gear.OPTIONS[0])
        self.method_var = tk.StringVar(root, tasks.panels.HERO)
        self.material_var = tk.StringVar(root, tasks.material_cards.OPTIONS[0])
        self.repeat_var = tk.StringVar(root, tasks.panels.BOOK)
        self.approach = tk.BooleanVar(root, True)
        self.footprints = tk.BooleanVar(root, False)
        self.slot_names = [tk.StringVar(root, "自动识别") for _ in range(4)]
        self.slot_roles = [tk.StringVar(root, "默认职责") for _ in range(4)]
        self.threshold = tk.StringVar(root, "35%")
        self.seen = ("",) * 4
        self.coffee_var = tk.StringVar(root, "首个未通关")
        self.coffee_amount = tk.StringVar(root,"未授权")
        self.takeover = tk.BooleanVar(root, False)
        # 切换关号或改成接手都清空金额，单局价格绝不能被解释为整趟上限，反之亦然。
        for choice in (self.takeover,self.coffee_var):
            choice.trace_add("write",lambda *_:self.coffee_amount.set("未授权"))
        self.vine_var = tk.StringVar(root, "沿用当前")
        self.chapter_var = tk.StringVar(root,tasks.vine.vine_ui.CHAPTERS[0])
        self.vine_takeover = tk.BooleanVar(root,False)
        self.vine_lessons = tk.BooleanVar(root,False)
        self.vine_build = tk.BooleanVar(root,False)
        self.build_direction = tk.StringVar(root,tasks.direction.AUTO)
        # 只有普通牌局可以保留现场。读取选项时再排除教学和行程领取。
        self.vine_focus = tk.StringVar(root,VINE_STOP)
        # 空闲行程独立授权，勾选、确认或取消都不能延续至下一次任务。
        self.vine_collect = tk.BooleanVar(root,False)
        self.vine_amount = tk.StringVar(root,"30")
        self.recover = tk.BooleanVar(root, True)
        self.focus_game = tk.BooleanVar(root, True)
        # 月卡偏好单独保存。只在读取成功后启用，读取异常、离线和纯展示界面都保守关闭。
        self.auto_monthly = tk.BooleanVar(root,False)

        # 只调整助手的布局。游戏始终由 desktop.normalize 换算到 1920×1080。
        width, height = root.winfo_screenwidth(), root.winfo_screenheight()
        root.geometry(f"{min(1290, width-40)}x{min(862, height-88)}")
        root.minsize(min(962, width-40), min(566, height-100))
        theme.setup(root)
        self.updates=release_ui.Center(self,self.update_badge)
        self._update_blocked=False
        self._shell()
        self._battle(self.pages["battle"])
        self._repeat(self.pages["repeat"])
        self._team(self.pages["team"])
        self._cases(self.pages["cases"])
        self._coffee(self.pages["coffee"])
        self._games(self.pages["games"])
        self._tools(self.pages["tools"])
        self._rail()
        if not self.offline:
            try:
                self.auto_monthly.set(tasks.monthly.preference())
            except (OSError,ValueError):
                self.log("月卡偏好无法核实，本次自动领取已关闭。请保留原文件并检查本机记录。",True)
        from devtools.today_ui import Editor
        self.editor=Editor(self)
        self._daily(self.pages["daily"])
        from devtools.progress_ui import Meter
        from devtools.safety_ui import Panel
        self.meter=Meter(self)
        # 独立工具持有输入权限时，版本与权限修改要等工具退出。诊断和反馈按钮仍然可用。
        first_privacy=len(self.controls)
        self.privacy=Panel(self)
        self.privacy_inputs=frozenset(self.controls[first_privacy:self.controls.index(self.privacy.apply)+2])
        for var in (*self.options.values(), self.style_var, self.tier_var, self.repeat_var, self.gear_var, self.method_var, self.material_var,self.takeover,self.coffee_var,self.vine_takeover,
                    *self.slot_names, *self.slot_roles, self.approach, self.vine_var,self.chapter_var,self.vine_lessons,self.vine_build,self.build_direction,
                    self.vine_collect,self.vine_amount,self.vine_focus,self.case_var,self.case_style,self.prioritize,
                    *self.case_tiers.values(),*self.case_counts.values(),self.take_medicine):
            var.trace_add("write", self.refresh)
        self.select_page("today")
        self.log("阿芙到岗啦，随时出发！")
        if not self.offline and not getattr(self.privacy.saved,"approved",None):
            self.log("首次操作请到「安全与隐私」核对游戏版本。")
        self.refresh()
        if probe:
            self.detect()
        else:
            self.window.configure(text="离线检查")
        root.protocol("WM_DELETE_WINDOW", self.close)
        # 主界面快捷键只管当前桌面。分身独立接收按键，只有显式点击停止才发送跨窗口请求。
        root.bind("<F9>", self._local_f9)
        root.bind("<MouseWheel>", self._wheel, add="+")
        root.bind("<Configure>",self._root_resized,add="+")
        self._schedule("messages",60,self.pump)
        # 首屏就绪才启动一次公开发行检查，不与游戏窗口探测或任务回执共用信箱。
        if not self.offline and session_guard.desk is None:
            self._schedule("release_start",240,self.updates.startup)
        root.update_idletasks()

    def save_monthly_choice(self):
        """保存玩家这次的明确选择。异常时保持未勾选，不能把未写入的选择提示为已保存。"""
        if self.offline:
            self.auto_monthly.set(False)
            return
        try:
            enabled=tasks.monthly.save_preference(self.auto_monthly.get())
        except (OSError,ValueError,RuntimeError):
            self.auto_monthly.set(False)
            self.log("未确认月卡设置已保存，本次不代领。",True)
            messagebox.showwarning("未能保存月卡设置",
                                   "本次已关闭自动领取。重开后请重新核对开关，并检查记录目录和其他运行中的助手。",
                                   parent=self.root)
            return
        self.log("月卡自动领取已"+("开启" if enabled else "关闭")+"，下次启动沿用。")

    def _schedule(self,name,milliseconds,callback):
        """按用途保留一个窗口计时器，运行前先出队，便于回调按需安排下一次。"""
        if name in self.timers:
            return

        def dispatch():
            """只有窗口仍持有该回调时才继续调用。"""
            if self.timers.pop(name,None) is not None:
                callback()

        self.timers[name]=self.root.after(milliseconds,dispatch)

    def _teardown(self,event):
        """主窗口销毁时只注销自己创建的轮询，不能干扰其他窗口或让旧回调留到下次启动。"""
        if event.widget is not self.root:
            return
        self.stop.set()
        if hasattr(self,"tools"):
            self.tools.cancel()
        if hasattr(self,"desk"):
            self.desk.teardown()
        for token in self.timers.values():
            if isinstance(token,str):
                self.root.after_cancel(token)
        self.timers.clear()
        self.updates.close()
        if hasattr(self,"meter"):
            self.meter.detach()

    def _shell(self):
        """固定侧栏、导航标题和运行区，只有任务内容滚动。缩放助手不改变游戏分辨率。"""
        self.compact=None
        self.nav_spacing=None
        self.side=side=tk.Frame(self.root,bg=NAVY,width=194)
        side.pack(side="left",fill="y")
        side.pack_propagate(False)
        self.brand=brand=tk.Frame(side,bg=NAVY)
        brand.pack(fill="x",padx=14,pady=(23,15))
        # 按原版用同一份多尺寸图标显示侧栏和窗口头像，给文字留出原来的间距。
        self.avatar=theme.original_avatar(self.root)
        if self.avatar is not None:
            self.side_avatar=tk.Label(brand,image=self.avatar,bg=NAVY,bd=0)
            self.side_avatar.pack(side="left",padx=(0,9))
        wordmark=tk.Frame(brand,bg=NAVY)
        wordmark.pack(side="left",fill="x",expand=True)
        label(wordmark,"49号女仆",13,PAPER,True).pack(anchor="w")
        # 版本随头像显示。侧栏收窄到 165 像素时，底部留给分身内 F9 提示，避免两者相互遮挡。
        self.version=label(wordmark,version_info.TAG,8,"#8adacc")
        self.version.pack(anchor="w")
        tk.Frame(side,bg="#423e4c",height=1).pack(fill="x",padx=16)
        bottom=tk.Frame(side,bg=NAVY)
        bottom.pack(side="bottom",fill="x",pady=(2,8),padx=13)
        # 两排固定短入口；收窄时不挤掉急停。离线日志和网络检查的行为分开。
        bar=tk.Frame(bottom,bg=NAVY)
        bar.pack(side="bottom",fill="x",pady=(4,0))
        for title,check,side_at in (("更新日志",False,"left"),("检查更新",True,"right")):
            entry=tk.Button(bar,text=title,bg=NAVY,fg="#ddd8e8",activeforeground=PAPER,
                            activebackground=theme.SELECTED,disabledforeground="#88828f",cursor="hand2",
                            font=(FONT,-13),bd=0,padx=2,pady=2,relief="flat",highlightthickness=0,
                            command=lambda flag=check:self.updates.open(check=flag))
            entry.pack(side=side_at)
            entry.bind("<Enter>",lambda _,w=entry:w.configure(bg="#40384b"))
            entry.bind("<Leave>",lambda _,w=entry:w.configure(bg=NAVY))
            self.controls.append(entry)
            if check:
                self.check_release=entry
        shortcut=label(bottom,"F9",9,theme.GOLD,True,padx=6,pady=2,bd=0)
        shortcut.configure(bg=theme.SELECTED)
        shortcut.pack(side="left")
        self.shortcut_hint=label(bottom,"急停",9,theme.DARK_TEXT)
        self.shortcut_hint.pack(side="left",padx=(4,0))

        # 入口按使用场景分组，小游戏和日常队列分隔，设置常驻可见。
        self.titles={"today":"今日计划","daily":"日常试跑","weekly":"体力与周常","battle":"历练与战斗",
                     "repeat":"连续刷本","cases":"重案回顾","team":"搭档与手法","coffee":"咖啡工坊","games":"红藤秘弈",
                     "tools":"小工具与设置","safety":"安全与隐私"}
        # 常用任务固定，安全设置只留页眉入口。其余页面放在单独的容器里，
        # 这样窗口缩放重排子按钮时也不会自己展开，原有勾选与确认流程不受影响。
        groups={"today":"常用","coffee":"独立玩法"}
        self.more_keys=("daily","repeat","cases","team")
        self.group_titles=[]
        for key in ("today","weekly","battle","coffee","games",*self.more_keys,"tools"):
            title=self.titles[key]
            if key==self.more_keys[0]:
                section=tk.Frame(side,bg=NAVY)
                section.pack(fill="x",pady=(5,0))
                self.more_button=tk.Button(section,text="更多任务    ▾",anchor="w",command=self.toggle_more,
                                           relief="flat",bd=0,font=(FONT,-14),padx=12,bg=NAVY,fg=theme.DARK_TEXT,
                                           activebackground="#403c4b",activeforeground=PAPER,cursor="hand2",
                                           takefocus=True,highlightthickness=0)
                self.more_button.pack(fill="x",padx=11)
                self.more_pages=tk.Frame(section,bg=NAVY)
            if key in groups:
                group=label(side,groups[key],9,"#aba5b8")
                group.pack(fill="x",padx=21,pady=(14,5))
                self.group_titles.append(group)
            parent=self.more_pages if key in self.more_keys else side
            item=tk.Button(parent,text="   "+title,anchor="w",compound="left",
                           image=theme.icon(side,key,theme.DARK_TEXT,20),
                           command=lambda k=key:self.select_page(k),bd=0,relief="flat",font=(FONT,-15),
                           padx=12,bg=NAVY,fg=theme.DARK_TEXT,activebackground="#403c4b",
                           activeforeground=PAPER,cursor="hand2",takefocus=True,highlightthickness=0)
            item.pack(fill="x",padx=11,pady=2)
            item.bind("<Enter>",lambda _,k=key:self.nav[k].configure(bg="#393644") if self.current_page!=k else None)
            item.bind("<Leave>",lambda _,k=key:self.nav[k].configure(bg=NAVY) if self.current_page!=k else None)
            self.nav[key]=item

        main=tk.Frame(self.root,bg=BG)
        main.pack(side="left",fill="both",expand=True)
        self.header=header=tk.Frame(main,bg=BG)
        header.pack(fill="x",padx=24,pady=(17,14))
        self.heading=label(header,"",17,INK,True)
        self.heading.pack(side="left")
        self.day_label=label(header,"",9,DIM)
        self.day_label.pack(side="left",padx=14)
        self.protection=theme.action(header,"安全设置",lambda:self.select_page("safety"),
                                     style="Soft",symbol="safety",pad=(10,6))
        self.protection.pack(side="right")
        self.window=label(header,"正在检测游戏",9,DIM)
        self.window.pack(side="right",padx=15)
        self.body=tk.Frame(main,bg=BG)
        self.body.pack(fill="both",expand=True,padx=23,pady=(0,18))
        self.body.columnconfigure(0,weight=1)
        self.body.rowconfigure(0,weight=1)
        center=tk.Frame(self.body,bg=BG)
        center.grid(row=0,column=0,sticky="nsew")
        self.canvas=tk.Canvas(center,bg=BG,bd=0,width=12,height=12,highlightthickness=0,yscrollincrement=18)
        self.scroll=ttk.Scrollbar(center,command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.scroll.set)
        self.canvas.pack(side="left",fill="both",expand=True)
        self.canvas.bind("<Configure>",self._resize)
        self.sheet=self.canvas.create_window(0,0,anchor="nw")
        for key in self.titles:
            self.pages[key]=tk.Frame(self.canvas,bg=BG)
            self.pages[key].bind("<Configure>",self._resize)
        self.fit_navigation(self.root.winfo_screenheight()-88)
        self.narrow=None

    def update_badge(self,text):
        """显示已核实的新版本提示。没有网络结果时保持手动入口，不误报“已是最新”。"""
        found=text=="发现新版"
        self.check_release.configure(text="● "+text if found else text,
                                     fg="#85e1c0" if found else "#ddd8e8")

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
        """只在宽高跨过布局分界时调整尺寸，避免窗口拖动时反复重建控件。"""
        if event.widget is self.root:
            self.fit_navigation(event.height)
            self.fit_width(event.width)

    def fit_width(self,width):
        """窄窗压缩侧栏边距，把宽度留给选择框、预算、运行和急停。"""
        narrow=width<1140
        if narrow==self.narrow:
            return
        self.narrow=narrow
        self.side.configure(width=165 if narrow else 194)
        self.header.pack_configure(padx=13 if narrow else 24)
        self.body.pack_configure(padx=11 if narrow else 23)
        self.rail_host.configure(width=273 if narrow else 307)
        self.rail_host.grid_configure(padx=(10 if narrow else 17,0))
        self.queue_summary.configure(wraplength=233 if narrow else 265)
        self.summary.configure(wraplength=233 if narrow else 265)
        self.status.configure(wraplength=218 if narrow else 251)
        self.show_day()

    def show_day(self):
        """在宽窗口用本地日期标识今日计划，不把日期当作游戏刷新或计费依据。"""
        date=time.localtime()
        value=f"{date.tm_mon}月{date.tm_mday}日   星期{'一二三四五六日'[date.tm_wday]}"
        self.day_label.configure(text=value if self.current_page=="today" and not self.narrow else "")

    def fit_navigation(self,height):
        """最小高度保留常用入口、低频任务开关和 F9 提示，减少分组留白。"""
        compact=height<813
        # 首屏额外保留一排更新入口，最小高度 566；达到 900 后再用完整间距。
        spacing=max(0,min(8,(height-575)*8//(900-575)))
        if self.nav_spacing==spacing and self.compact==compact:
            return
        self.nav_spacing=spacing
        self.compact=compact
        self.brand.pack_configure(pady=(6+12*spacing//8,4+10*spacing//8))
        self.header.pack_configure(pady=(9,9) if compact else (17,16))
        for group in self.group_titles:
            group.configure(font=(FONT,-12),pady=0,bd=0)
            group.pack_configure(pady=(5+14*spacing//8,1+spacing//2))
        for item in (*self.nav.values(),self.more_button):
            item.configure(pady=1+spacing)
            item.pack_configure(pady=0 if spacing<2 else 1 if spacing<6 else 2)
        if hasattr(self,"editor"):
            self.editor.fit_rail(compact)

    def toggle_more(self):
        """展开或收起低频任务。折叠不切换页面，当前任务仍在页眉和右栏可见。"""
        if self.more_pages.winfo_manager():
            self.more_pages.pack_forget()
            self.more_button.configure(text="更多任务    ▾")
        else:
            self.more_pages.pack(fill="x")
            self.more_button.configure(text="收起任务    ▴")

    def select_page(self, key):
        """切换页面并回到页首，保留其他页面的编辑内容。"""
        self.current_page=key
        # 通过计划页等入口直达重案回顾时，也显示对应导航位置。
        if key in self.more_keys and not self.more_pages.winfo_manager():
            self.toggle_more()
        self.heading.configure(text=self.titles[key])
        self.show_day()
        for name,item in self.nav.items():
            active=name==key
            color=theme.GOLD if active else theme.DARK_TEXT
            item.configure(bg=theme.SELECTED if active else NAVY,fg=color,
                           image=theme.icon(self.side,name,color,20),font=(FONT,-15,"bold" if active else "normal"))
        # 首次映射就给出目标宽度，避免长说明在一像素宽的画布上折成数百行。
        self._sheet_size=None
        self.canvas.itemconfigure(self.sheet,window=self.pages[key],width=max(395,self.canvas.winfo_width()-2))
        self.canvas.yview_moveto(0)
        self._resize()
        if hasattr(self,"editor"):
            if key in ("weekly","cases") and not self.offline:
                self.editor.read_local()
            self.refresh()

    def _resize(self, event=None):
        """当卡片内容超出可视区域时才占用滚动条宽度，缩小时优先保留右侧控制栏。"""
        if not self.current_page:
            return
        page = self.pages[self.current_page]
        width = max(395, self.canvas.winfo_width()-2)
        height = page.winfo_reqheight()
        size=(width,height,self.canvas.winfo_height())
        if size==self._sheet_size:
            return
        self._sheet_size=size
        self.canvas.itemconfigure(self.sheet, width=width)
        self.canvas.configure(scrollregion=(0, 0, width, height))
        if height > self.canvas.winfo_height():
            if not self.scroll.winfo_manager():
                self.scroll.pack(side="right", fill="y")
        elif self.scroll.winfo_manager():
            self.scroll.pack_forget()
            self.canvas.yview_moveto(0)

    def _wheel(self, event):
        """仅当鼠标位于当前卡片时滚动，不截获日志、下拉清单或独立窗口的滚轮。"""
        widget = event.widget
        if isinstance(widget, ttk.Combobox):
            return
        while hasattr(widget, "master") and widget is not self.canvas:
            widget = widget.master
        if widget is self.canvas and self.scroll.winfo_manager():
            self.canvas.yview_scroll(-2 if event.delta > 0 else 2, "units")

    def _card(self, parent, title):
        """所有功能页共用有边界的圆角分组，标题和内容一起滚动。"""
        card=theme.surface(parent)
        cap=tk.Frame(card,bg=PAPER)
        cap.pack(fill="x",pady=(2,6))
        tk.Frame(cap,width=4,height=16,bg=TEAL).pack(side="left",padx=(0,9))
        label(cap,title,12,INK,True).pack(side="left",fill="x",expand=True)
        return card

    def _note(self, parent, text, color=DIM):
        """说明按实际可用宽度自动折行，保证缩小窗口后仍能看完警告和手法。"""
        item = label(parent, text, 9, color, wraplength=428)
        item.pack(fill="x", pady=(2, 4))
        def fit(event):
            """只有控件宽度真实改变才重新排文字，文字高度回调不再引发第二次排版。"""
            width=max(100,event.width-5)
            if int(item["wraplength"])!=width:
                item.configure(wraplength=width)
        item.bind("<Configure>",fit)
        return item

    def _row(self, parent):
        """返回一行横向排列的同背景容器。"""
        row = tk.Frame(parent, bg=parent["bg"])
        row.pack(fill="x", pady=3)
        return row

    def _combo(self, parent, variable, choices, width=12):
        """创建仅能从清单中选值的组合框，忙碌时统一锁定，禁止滚轮误改难度。"""
        item = ttk.Combobox(parent, textvariable=variable, values=choices, width=width, state="readonly",
                            style="Panel.TCombobox", font=(FONT, -14))
        item.bind("<MouseWheel>", lambda _: "break")
        self.controls.append(item)
        return item

    def _btn(self, parent, text, callback, *, style="Soft", symbol=None):
        """按钮在任务忙碌时随统一控制列表锁定，图标不影响回调。"""
        item=theme.action(parent,text,callback,style=style,symbol=symbol,pad=(10,6))
        self.controls.append(item)
        return item

    def _toggle(self, parent, variable, text, color=INK):
        """保留复选框的原生焦点及键盘切换，用同一变量驱动选中图案。"""
        item=tk.Checkbutton(parent,variable=variable,text=" "+text,bd=0,padx=0,pady=3,
                            font=(FONT,-14),bg=parent["bg"],fg=color,relief="flat",overrelief="flat",
                            indicatoron=False,image=theme.icon(parent,"unchecked",TEAL,21),compound="left",
                            selectimage=theme.icon(parent,"checked",RED if color==RED else TEAL,21),
                            anchor="w",activebackground=LIGHT,selectcolor=parent["bg"],cursor="hand2")
        self.controls.append(item)
        return item

    def _task(self, parent, key, hint, action=None, *, caption="只选阶"):
        """按任务名、说明与可选入口生成两行，返回主行供同一任务添加其他控件。"""
        row = self._row(parent)
        self._toggle(row, self.options[key], tasks.task(key).name, RED if key in ("repeat","single") else INK
                     ).pack(side="left")
        if action:
            self._btn(row, caption, lambda: self.begin_check(action)).pack(side="right")
        self._note(parent, hint, RED if key in ("repeat", "single") else DIM)
        return row

    def _battle(self, page):
        """单场、选阶预览和实际扣费分区呈现，预览永远不继承预算。"""
        card = self._card(page, "战斗策略")
        row = self._row(card)
        for name in (tasks.profiles.FAST, tasks.profiles.TEAM):
            mode = tk.Radiobutton(row, text=name, variable=self.style_var, value=name, indicatoron=False,
                                  font=(FONT, -15, "bold"), bg=BG, fg=TEAL, activebackground=LIGHT,
                                  activeforeground=TEAL, selectcolor="#f3d8e1", relief="flat", bd=0,
                                  padx=14, pady=8, width=7, cursor="hand2")
            mode.pack(side="left", padx=(0, 5))
            self.controls.append(mode)
        self._btn(row, "调整搭档  ›", lambda: self.select_page("team")).pack(side="right")
        self.mode_hint = self._note(card, "")
        row = self._row(card)
        label(row, "副本难度", 10, INK, True).pack(side="left", padx=(0, 10))
        self.tier_control = self._combo(row, self.tier_var, tasks.tiers.CHOICES)
        self.tier_control.pack(side="left")
        self._toggle(card, self.approach, "战后靠近奖励点，停在 F 提示前").pack(fill="x")

        card = self._card(page, "单场挑战")
        # 手法积累单场和只选阶共用六本下拉框，独立于下方扣精力的连刷目标。
        row=self._row(card)
        self._toggle(row,self.options["hero"],"手法积累").pack(side="left")
        self._btn(row,"只选阶",lambda:self.begin_check("hero_preview")).pack(side="right")
        self.method_control=self._combo(row,self.method_var,tasks.material_cards.METHODS,23)
        self.method_control.pack(side="left",padx=8)
        # 十个材料本使用同一行。只选阶也使用右侧的选择，不另弹第二个选择窗口。
        row=self._row(card)
        self._toggle(row,self.options["books"],"材料历练").pack(side="left")
        self._btn(row,"只选阶",lambda:self.begin_check("book_preview")).pack(side="right")
        self.material_control=self._combo(row,self.material_var,tasks.material_cards.OPTIONS,23)
        self.material_control.pack(side="left",padx=8)
        # 副本与两种行装合并为同一选项，翻页位置不纳入持久设置。
        row=self._row(card)
        self._toggle(row,self.options["gear"],"行装整顿").pack(side="left")
        self._btn(row,"只选阶",lambda:self.begin_check("gear_preview")).pack(side="right")
        self._btn(row,"看地图",lambda:self.begin_check("gear_map")).pack(side="right",padx=5)
        self._combo(card,self.gear_var,tasks.gear.OPTIONS,40).pack(fill="x",pady=(3,5))
        self._note(card,"只选阶会停在备战页。单场挑战不扣体力。",TEAL)
        self._btn(card, "配置连续刷本  ›", lambda: self.select_page("repeat")).pack(anchor="w",pady=4)

    def _repeat(self,page):
        """构建单独的连刷页。仅显示玩家当前使用的停止条件，不让隐藏字段触发用药。"""
        card=self._card(page,"连续刷本")
        row=self._row(card)
        self._combo(row,self.repeat_var,tasks.daily_plan.STAGES,17).pack(side="left")
        self._combo(row,self.tier_var,tasks.tiers.CHOICES,10).pack(side="left",padx=(7,0))
        self._combo(row,self.style_var,(tasks.profiles.FAST,tasks.profiles.TEAM),5).pack(side="left",padx=(7,0))
        self.reward_hint=self._note(card,"",TEAL)
        self.take_medicine=tk.BooleanVar(self.root,False)
        self.keep_drugs=tk.StringVar(self.root,"5")
        self.stop_energy=tk.StringVar(self.root,"30")
        mark=self._toggle(card,self.take_medicine,"消耗体力药")
        mark.configure(command=self._medicine)
        mark.pack(anchor="w")
        self.stop_line=self._row(card)
        self.drug_line=tk.Frame(self.stop_line,bg=PAPER)

        def count_box(holder,value):
            """建立受任务状态管理的整数框，value 是绑定的输入变量。"""
            box=tk.Entry(holder,width=4,textvariable=value,fg=INK,justify="center",font=(FONT,-15,"bold"),
                         bd=0,highlightbackground=theme.EDGE,highlightthickness=1,highlightcolor=TEAL)
            box.pack(side="left",ipady=4,padx=5)
            self.controls.append(box)

        label(self.drug_line,"保留体力药",10,INK).pack(side="left")
        count_box(self.drug_line,self.keep_drugs)
        label(self.drug_line,"瓶，",10,INK).pack(side="left")
        self.energy_word=label(self.stop_line,"体力低于",10,INK)
        self.energy_word.pack(side="left")
        count_box(self.stop_line,self.stop_energy)
        self.energy_action=label(self.stop_line,"点后停止",10,INK)
        self.energy_action.pack(side="left")
        self._btn(card," 开始连刷",lambda:self._only("repeat"),style="Primary",symbol="play").pack(anchor="w",pady=(14,3))
        self.drug_hint=self._note(card,"每份奖励用 30 点体力。")
        card=self._card(page,"已打完的副本")
        row=self._row(card)
        self._btn(row,"走近奖励",lambda:self.begin_check("reward_reach")).pack(side="left")
        self._btn(row,"打开领奖页",lambda:self._only("seek")).pack(side="left",padx=7)
        self._btn(row,"领一份 · 30 点",lambda:self._only("single")).pack(side="left")
        self._note(card,"单领后至少保留 140 点体力。")

    def _only(self,key):
        """从单项按钮进入原确认流程，不带跨页的勾选。key 为唯一目标，无返回值。"""
        if not self.busy and not self.pending and key in ("repeat","single","seek"):
            self.pending.append(key)
            self.begin()

    def _medicine(self):
        """体力药输入只在主动允许使用时出现。关闭后，即使留有数字也不会读取。"""
        # 连刷按库存保留量判断。只有不足开战线时才考虑补充，补不到或将溢出就停止。
        self.energy_action.configure(text="点自动补" if self.take_medicine.get() else "点后停止")
        self.drug_hint.configure(text="每份奖励用 30 点体力。可用药不足或补充会溢出时停止。"
                                 if self.take_medicine.get() else "每份奖励用 30 点体力。")
        if self.take_medicine.get():
            self.drug_line.pack(side="left",before=self.energy_word)
        else:
            self.drug_line.pack_forget()

    def _limits(self):
        """返回开战体力线和药品保留量。少于一份的余额不能开战，未选用药时返回 None。"""
        def amount(var,maximum,title):
            """按上限核对输入框的十进制非负整数，错误时给出对应的中文提示。"""
            value=var.get().strip()
            if not value.isascii() or not value.isdecimal() or len(value)>4 or int(value)>maximum:
                raise ValueError(f"{title}请填写 0 到 {maximum} 的整数")
            return int(value)
        keep=amount(self.keep_drugs,9999,"体力药保留数") if self.take_medicine.get() else None
        limit=amount(self.stop_energy,240,"体力")
        if limit<30:
            raise ValueError("一份奖励要 30 点体力，请填 30 到 240。")
        return limit,keep


    def _team(self, page):
        """显示四个键位的识别结果和手动补位选项，职责提示由人物资料动态提供。"""
        card = self._card(page, "搭档位置")
        self._note(card, "配队模式会在进本前读取当前阵容。可手填漏识别的位置，读到冲突时停止。")
        row = self._row(card)
        self._btn(row, "读取当前搭档", lambda: self.begin_check("party")).pack(side="left")
        self._btn(row, "恢复自动识别", self.clear_team).pack(side="right")
        self.slot_notes = []
        for i, (name, role) in enumerate(zip(self.slot_names, self.slot_roles)):
            row = self._row(card)
            label(row, f"{i+1} 号", 10, TEAL, True).pack(side="left", padx=(0, 12))
            self._combo(row, name, ("自动识别", *tasks.profiles.ROSTER), 12).pack(side="left")
            self._combo(row, role, ("默认职责", *tasks.profiles.ATTACK), 10).pack(side="left", padx=10)
            self.slot_notes.append(self._note(card, ""))
        self._note(card, "手动指定职责只改变轮换顺序。只有具有相应技能的角色能提供治疗或护盾。", TEAL)
        card = self._card(page, "护盾与治疗")
        self._note(card, "开场、主 C 一轮输出后、敌人从击破恢复时，都可切回盾奶。技能未就绪则继续输出。")
        row = self._row(card)
        label(row, "低血量优先救援", 10, INK, True).pack(side="left")
        self._combo(row, self.threshold, tuple(f"{i}%" for i in range(20, 66, 5)), 6).pack(side="left", padx=12)
        self._note(card, "连续两帧确认低于阈值后优先处理。护盾不能回血，队伍里没奶妈时只尝试加盾。")
        self._btn(card, "使用配队模式  ›", self.enable_team).pack(anchor="e", pady=(6,0))

    def _daily(self,page):
        """试跑共享今日副本和免费勾选，不建立第二套领取偏好。只有本页可以按一次试跑。"""
        card=self._card(page,"先跑一遍")
        self._note(card,"沿用今日计划，走到奖励点，不领奖。出界会重试原关。",TEAL)
        self.trial_battles=tk.BooleanVar(self.root,True)
        self.trial_gifts=tk.BooleanVar(self.root,True)
        self.trial_roam=tk.BooleanVar(self.root,True)
        self.trial_marks=tk.BooleanVar(self.root,True)
        self._toggle(card,self.trial_battles,"试打今天选的副本").pack(anchor="w")
        self.trial_line=self._note(card,"")
        self._toggle(card,self.trial_gifts,"执行今日勾选的免费项目").pack(anchor="w")
        self.gift_line=self._note(card,"")
        row=self._row(card)
        self._toggle(row,self.trial_roam,"城中漫游").pack(side="left")
        self.footprint_control=self._toggle(row,self.trial_marks,"领取免费足迹")
        self.footprint_control.pack(side="left",padx=15)
        row=self._row(card)
        self._btn(row,"调整今日计划",lambda:self.select_page("today")).pack(side="left")
        self._btn(row," 开始试跑",self.begin_trial,style="Primary",symbol="play").pack(side="right")
        self._note(card,"只试打副本时不领月卡或其他奖励。勾选的免费项目会实际执行。不打周本，不用体力、体力药或行程。")
        for switch in (self.trial_battles,self.trial_gifts,self.trial_roam,self.trial_marks):
            switch.trace_add("write",self.refresh)

    def trial_selection(self):
        """从同一份编辑器草稿实时生成试跑项目。返回免费键和本次实际要试打的副本行。"""
        from devtools.today_ui import FREE
        rows=tuple(self.editor.rows) if self.trial_battles.get() else ()
        choices=tuple(k for k in FREE if self.trial_gifts.get() and self.editor.picks[k].get())
        self.trial_line.configure(text=("  ·  ".join(f"{r.stage} {tasks.tiers.title(r.tier)}" for r in rows)
                                         or ("还没选副本，可以只跑免费日常" if self.trial_battles.get() else "本次跳过副本")))
        self.gift_line.configure(text="  ·  ".join(FREE[k] for k in choices) or "本次跳过免费项目")
        return choices+(("daily",) if self.trial_roam.get() else ()),rows

    def _launch_notice(self):
        """主动新任务才可核对前台残留。长期唤醒、接手和分身不会触发这项处置。"""
        if self.waiting is not None:
            return "沿用长期计划的游戏窗口与启动设置。"
        note="游戏未开时通过官方启动器打开。"
        if self.desk.lease is None and not self.desk.background:
            note+="原游戏连续两分钟无主窗、无活动，核实为残留后最多强制结束一次再启动，未保存的进度可能丢失。"
        return note

    def _focus_notice(self,settings):
        """说明原游戏的切回方式，分身始终允许直接操作。"""
        if self.desk.lease is None and not self.desk.background:
            return "会自动切回游戏。" if settings.focus_game else "请在 20 秒内切回游戏。"
        entry=("会在分身内切回原游戏。" if settings.focus_game else
               "请在 20 秒内从分身任务栏切回原游戏。")
        if settings.vine_focus:
            entry+="红藤失焦暂停时，可点分身工具栏「切回游戏」。"
        return entry

    def _risk_notice(self):
        """返回当前任务的键鼠风险和 F9 生效位置，供试跑、单项和重案确认框共用。"""
        key="在分身窗口按 F9 急停，或点主界面「停止分身」。" if self.desk.lease is not None or self.desk.background else "按 F9 急停。"
        return "将使用键鼠，有账号处罚风险。"+key

    def begin_trial(self):
        """一次性确认试跑范围。与正式日常分开验证，不继承周本、用药、行程和长期运行授权。"""
        if self.busy or self.pending or not self.input_ready():
            return
        keys,rows=self.trial_selection()
        try:
            settings=tasks.Settings(battle=self.settings_for("sequence").battle,approach=True,
                                    focus_game=self.focus_game.get(),profile=self.editor.profile.get(),
                                    footprints=self.trial_roam.get() and self.trial_marks.get(),
                                    # 只选副本的试跑完全不领取。正式任务和明确勾选的免费日常仍沿用玩家偏好。
                                    auto_monthly=bool(keys) and self.auto_monthly.get())
            # 副本分组与漫游、邮件合并以后才是实际执行清单。月卡说明和任务启动必须据此判断。
            prepared,_=tasks.prepare_trial(keys,rows,settings)
        except (ValueError,RuntimeError) as error:
            self.log(str(error),True)
            return
        notice=[f"{row.stage} · {tasks.tiers.title(row.tier)}" for row in rows]
        if rows:
            notice.append("每关试跑一次，出界会重试原关。不花体力，不领副本奖励。")
        notice.extend(tasks.task(k).name for k in keys)
        if settings.footprints:
            notice.append("领取免费足迹")
        if tasks.monthly.enabled("sequence",settings,prepared):
            notice.append(tasks.monthly.NOTICE)
        notice.append("\n勾选的免费项目会实际执行。" if keys else "\n本次只试打副本，不领月卡、足迹或其他奖励。")
        if rows:
            notice.append("离开奖励点后副本奖励可能失效。")
        notice.append(self._launch_notice()+self._focus_notice(settings))
        notice.append(self._risk_notice())
        # 确认框可能跨日停留，必须在展示范围前冻结本次游戏日。
        approved_day=tasks.energy_clock.day(int(time.time()))
        if messagebox.askokcancel("只试跑一次","\n".join(notice),parent=self.root,default="cancel"):
            self.start("sequence",plan=keys,trial_rows=rows,settings=settings,authorized_day=approved_day)

    def _cases(self,page):
        """本周两个关卡共享三次领取。计划和单场使用相同的关卡名、阶数与简化战斗设置。"""
        card=self._card(page,"本周安排")
        self.case_status=self._note(card,"还没读到本周次数",TEAL)
        self._toggle(card,self.prioritize,"今日计划先打周本").pack(anchor="w")
        self.case_inputs=[]
        for name in tasks.material_cards.CASES:
            row=self._row(card)
            label(row,name,10,INK,True,width=11).pack(side="left")
            self._combo(row,self.case_tiers[name],tasks.tiers.CHOICES,10).pack(side="left",padx=(0,12))
            picker=self._combo(row,self.case_counts[name],("0","1","2","3"),4)
            picker.pack(side="left")
            label(row,"次",10,DIM).pack(side="left",padx=6)
            self.case_inputs.append(picker)
            picker.bind("<<ComboboxSelected>>",lambda _,key=name:self._set_case_count(key))
        self.case_total=self._note(card,"",TEAL)
        self._note(card,"每次 60 点，合计最多 3 次。超出时会调低另一关的次数。")
        self._note(card,CASE_CREDIT)
        row=self._row(card)
        label(row,"打法",10,INK,True).pack(side="left",padx=(0,8))
        self._combo(row,self.case_style,(tasks.profiles.FAST,tasks.profiles.TEAM),8).pack(side="left")
        self._btn(row,"回到今日计划",lambda:self.select_page("today")).pack(side="right")
        card=self._card(page,"单独挑战")
        row=self._row(card)
        self._combo(row,self.case_var,tasks.material_cards.CASES,12).pack(side="left")
        self.case_tier_control=self._combo(row,self.case_tiers[self.case_var.get()],tasks.tiers.CHOICES,10)
        self.case_tier_control.pack(side="left",padx=10)
        row=self._row(card)
        self.case_preview_button=self._btn(row,"查周次数",lambda:self.begin_check("case_preview"),symbol="refresh")
        self.case_preview_button.pack(side="left")
        self.case_run_button=self._btn(row,"挑战并领取一次",self.begin_case,style="Primary",symbol="play")
        self.case_run_button.pack(side="left",padx=8)
        self.case_reason=self._note(card,"",RED)

    def planned_cases(self):
        """返回两项共享的每周计划。未启用时一律返回空元组，保留玩家编辑值。"""
        if not self.prioritize.get():
            return ()
        result=tuple(tasks.daily_plan.Case(name,tasks.tiers.CHOICES.index(self.case_tiers[name].get()),int(var.get()))
                     for name,var in self.case_counts.items() if var.get()!="0")
        if not result or sum(c.runs for c in result)>3:
            raise ValueError("请为重案回顾安排 1 至 3 次")
        return result

    def _set_case_count(self,changed):
        """手动选择次数时优先保留当前行。两行共用三次，另一行只在总次数超出时调减。"""
        left=3-int(self.case_counts[changed].get())
        for name,variable in self.case_counts.items():
            if name!=changed and int(variable.get())>left:
                variable.set(str(left))
        self.refresh()

    def case_summary(self):
        """两项次数的可选范围随另一项同步。返回按顺序排列的中文短摘要。"""
        data=[int(v.get()) for v in self.case_counts.values()]
        self.case_tier_control.configure(textvariable=self.case_tiers[self.case_var.get()])
        total=sum(data)
        self.case_total.configure(text=f"已排 {total}/3 次   ·   最多用 {total*tasks.energy_clock.CASE_COST} 点体力" if total else "请选择本周要打的关卡",
                                  fg=TEAL if 0<total<=3 else RED)
        return "   ".join(f"{name} ×{v.get()}" for name,v in self.case_counts.items() if v.get()!="0")


    def begin_case(self):
        """只冻结本次目标和单份费用。取消对话框或任务失败都不保留任何消费授权。"""
        if self.busy or self.pending or not self.input_ready():
            return
        if reason:=self.editor.case_block():
            self.log(reason,True)
            return
        try:
            settings=self.settings_for("case_run")
        except ValueError as error:
            self.log(str(error),True)
            return
        # 不读取连刷保留值，不允许同时选择多场。先展示会改变的游戏设置，再单独确认这 60 点。
        price=tasks.energy_clock.CASE_COST
        detail=(f"{settings.case_stage} · {tasks.tiers.title(settings.tier)} · {settings.battle.style}模式\n\n"
                f"在当前自动识别的账号挑战一次。胜利后收取一份，消耗 {price} 点精力和 1 次周奖励。"
                "次数不足或精力不够时停止，不补充、不重打。\n\n会核实并保留简化模式。")
        if settings.battle.style==tasks.profiles.TEAM:
            detail+="配队使用周本备战页的实际角色，关闭自动切人和自动大招。"
        if tasks.monthly.enabled("case_run",settings):
            detail+="\n"+tasks.monthly.NOTICE
        detail+="\n"+self._launch_notice()+("失焦后会切回原游戏并重新识别。" if settings.focus_game and self.desk.lease is None and not self.desk.background
                       else self._focus_notice(settings))
        detail+=self._risk_notice()
        approved_day=tasks.energy_clock.day(int(time.time()))
        if messagebox.askokcancel("确认挑战并领取一次",detail,parent=self.root,default="cancel"):
            self.start("case_run",plan=price,settings=settings,authorized_day=approved_day)

    def _coffee(self,page):
        """咖啡选关、接手已有制作和行程价格均在独立任务内生效。"""
        card=self._card(page,"独立营业")
        self._note(card,"达标后按票价领一次。只接手制作时不领奖。",TEAL)
        row = self._row(card)
        label(row, "日常营业", 10, INK, True).pack(side="left", padx=(0, 12))
        self.coffee_control = self._combo(row, self.coffee_var, ("首个未通关",tasks.coffee.ADVANCE,*(f"第 {i} 关" for i in range(1, 8))))
        self.coffee_control.pack(side="left")
        self._toggle(row, self.takeover, "只接手制作中").pack(side="left",padx=(16,0))
        row=self._row(card)
        self.coffee_scope=label(row,"单局票价",10,INK,True)
        self.coffee_scope.pack(side="left",padx=(0,12))
        # 单局按已适配的实机票价核对，绝不把大于本局报价的数字当成授权。整趟预算仍要显式选择。
        prices=tuple(dict.fromkeys((*tasks.coffee.OBSERVED_PRICES,*tasks.receipts.COFFEE_PRICES)))
        self.coffee_single=("未授权",*map(str,prices))
        # 七关实机合计 70 点。原有常用值保留，另列出每个起止区间的实测合计，方便从任意一关接续。
        charges=tasks.coffee.OBSERVED_PRICES
        ranges={sum(charges[i:j]) for i in range(len(charges)) for j in range(i+1,len(charges)+1)}
        self.coffee_limits=("未授权",*map(str,sorted(ranges|{4,8,12,16,20,24,28,35,42,49,56,63})))
        self.coffee_price=self._combo(row,self.coffee_amount,self.coffee_single,8)
        self.coffee_price.pack(side="left")
        self.coffee_hint=label(row,"点  ·  与本局报价相同才开始",9,DIM)
        self.coffee_hint.pack(side="left",padx=7)
        card=self._card(page,"选择营业方式")
        self.coffee_actions={}
        for key,title,preview,caption,note in (
                ("coffee","运行日常营业","coffee_preview","只选关","自动推关只打未得星的关卡，行程不够就停。"),
                ("peak","运行峰值营业","peak_preview","查开放条件","只用当前开放的模式，不代做解锁。"),
                ("fast","五杯速刷",None,"","从第七关第一杯开始，不能接手。")):
            row=self._row(card)
            action=self._btn(row,title,lambda k=key:self.start_standalone(k),style="Primary" if key=="coffee" else "Soft")
            action.pack(side="left")
            self.coffee_actions[key]=action
            if preview:
                self._btn(row,caption,lambda k=preview:self.begin_check(k)).pack(side="right")
            self._note(card,note)
        self._note(card,"中断后不会重复领取，行程以下次刷新为准。")

    def _games(self,page):
        """红藤牌局独立确认，出牌、局内构筑和结算领取分开控制。"""
        card=self._card(page,"独立牌局")
        self._note(card,"自动推关从未过的第一关开始。胜局选结算，跳过行程奖励，失败后保留结果。",TEAL)
        row = self._row(card)
        label(row,"角色",10,INK,True).pack(side="left",padx=(0,8))
        self.chapter_control=self._combo(row,self.chapter_var,tasks.vine.vine_ui.CHAPTERS,12)
        self.chapter_control.pack(side="left")
        label(row, "包厢", 10, INK, True).pack(side="left", padx=(15,8))
        self.vine_control=self._combo(row,self.vine_var,("沿用当前",*tasks.vine.ROOM_CHOICES))
        self.vine_control.pack(side="left")
        self._toggle(self._row(card),self.vine_takeover,"接手当前牌局，不切换角色和难度").pack(side="left")
        # 图鉴和只选包厢放在同一行，让最小窗口的难度和接手选项都有足够宽度。
        actions=self._row(card)
        self.play_vine=self._btn(actions,"运行一局",lambda:self.start_standalone("vine"),style="Primary")
        self.play_vine.pack(side="left")
        self._btn(actions,"只选包厢",lambda:self.begin_check("vine_preview")).pack(side="right")
        self._btn(actions,"商店图鉴",self.open_catalog).pack(side="right",padx=(0,6))
        # 教学与普通构筑只对下一局有效，互相排斥。直接标出换货与购买共用的线索上限。
        card=self._card(page,"构筑与出牌")
        row=self._row(card)
        self.build_control=self._toggle(row,self.vine_build,f"构筑含换货 · {shop_budget.CAP} 则")
        self.build_control.pack(side="left")
        self.direction_control=self._combo(row,self.build_direction,tasks.direction.OPTIONS,9)
        self.direction_control.pack(side="left",padx=(10,0))
        self.lesson_control=self._toggle(self._row(card),self.vine_lessons,"首局教学 · 上限 22 则")
        self.lesson_control.pack(side="left")
        # 角色和已有牌组决定默认选择。切换角色立即更新说明，不改变用户设置的手动方向。
        self.vine_role_note=self._note(card,"按游戏当前角色调整，足够过线时直接出牌。",TEAL)
        row=self._row(card)
        label(row,"牌局失焦",10,INK,True).pack(side="left",padx=(0,8))
        self.focus_control=self._combo(row,self.vine_focus,VINE_FOCUS_MODES,16)
        self.focus_control.pack(side="left")
        self._note(card,"普通牌局按此处设置。教学和行程领奖失焦即停。后台运行时在分身窗口按 F9，或点「停止分身」。")
        card=self._card(page,"结算与行程")
        row=self._row(card)
        self.collect_control=self._toggle(row,self.vine_collect,"胜局领一次",RED)
        self.collect_control.pack(side="left")
        self._combo(row,self.vine_amount,tuple(str(n) for n in tasks.receipts.VINE_TOPICS),5).pack(side="left",padx=(10,6))
        label(row,"点空闲行程",10,RED).pack(side="left")
        self._btn(row,"从结算页单领",self.claim_vine).pack(side="right")
        self._note(card,"前三间首通依次为 20、30、40 点。报价不同不领。出现「红藤尽头」时等你选择，不用行程。")

    def open_catalog(self):
        """仅在任务空闲时显示一份图鉴，重复按键不会创建多个窗口。"""
        if self.busy:
            return
        if self.catalog is None:
            self.catalog=CatalogView(self)
        else:
            self.catalog.window.lift()

    def start_standalone(self,key):
        """仅运行指定的独立玩法，不取出普通任务勾选项，也不改变用户未运行的日常草稿。"""
        if self.busy or self.pending or key not in ("coffee","peak","fast","vine"):
            return
        self.pending.append(key)
        self.begin()

    def claim_vine(self):
        """从胜局统计或报价页独立发起一次领取，不运行其他勾选项。确认框默认取消。"""
        if self.busy or self.pending:
            return
        self.pending.append("vine_reward")
        self.begin()

    def _tools(self, page):
        """小工具可以同时开启，下面保留原有的运行和恢复选项。"""
        from devtools import tool_panel,desk_ui
        self.desk=desk_ui.Panel(self,page)
        self.tools=tool_panel.Panel(self,page)
        card = self._card(page, "启动与异常恢复")
        self._toggle(card, self.focus_game, "启动和失焦时自动切回游戏（红藤牌局另设）").pack(fill="x")
        self._toggle(card, self.recover, "仅断线 80 时尝试回城一次").pack(fill="x")
        self._note(card,"本机任务按 F9 停止。分身任务请先切到分身窗口再按 F9，或直接点「停止分身」。")
        row = self._row(card)
        self._btn(row, "最近 20 条异常", self.show_errors).pack(side="left")
        self._btn(row, "战败复苏", lambda: self.begin_check("revive")).pack(side="right")
        self._note(card,"反馈 QQ 群  809778002")
    def _rail(self):
        """固定运行区。控制按钮始终靠下，剩余高度让给可滚动的运行记录。"""
        self.rail_host=host=tk.Frame(self.body,bg=BG,width=307)
        host.grid(row=0,column=1,sticky="nsew",padx=(17,0))
        host.pack_propagate(False)
        self.rail=rail=theme.surface(host,gap=0,expand=True,pady=15,inset=17)
        self.foot=foot=tk.Frame(rail,bg=PAPER)
        foot.pack(side="bottom",fill="x",pady=(9,0))
        label(foot,"自动操作有账号风险，建议使用测试号",9,DIM).pack(fill="x",pady=(0,8))
        self.run_button=theme.action(foot,"开始运行",self.begin,style="Primary",pad=(9,11))
        self.run_button.pack(side="left",expand=True,fill="x")
        self.stop_button=theme.action(foot," 停止 F9",self.stop_all,style="Danger",symbol="stop",pad=(7,11))
        self.stop_button.pack(side="right",padx=(6,0))
        if self.desk.host:
            self.desk.host.mount(rail)
        elif self.desk.executor:
            self.desk.mount_local(rail)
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
        self.summary.pack(fill="x",pady=(0,10))
        state=theme.surface(rail,"Quiet",inset=10,pady=7,gap=12)
        self.status=label(state,"阿芙已就绪",10,TEAL,True,wraplength=251)
        self.status.pack(fill="x")
        tk.Frame(rail,bg=theme.EDGE,height=1).pack(fill="x",pady=(2,10))
        heading=self._row(rail)
        label(heading," 运行记录",11,INK,True,image=theme.icon(rail,"log",DIM,18),compound="left").pack(side="left")
        self.log_count=label(heading,"",9,DIM)
        self.log_count.pack(side="right")
        box=tk.Frame(rail,bg=PAPER)
        box.pack(fill="both",expand=True,pady=(6,0))
        self.output=tk.Text(box,font=(FONT,-13),bg=PAPER,fg="#494453",bd=0,width=10,height=1,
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
        self.output.tag_configure("clock",foreground="#82788a",font=("Consolas",-13))
        self.output.tag_configure("problem",foreground=RED)
        self.fit_width(min(1290,self.root.winfo_screenwidth()-40))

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
        """定期只查窗口元数据，不截图、不写入、不打断运行中的任务。"""
        if self.desk.background or self.desk.viewer is not None or self.desk.worker is not None:
            # 后台模式的页眉来自当前分身回执，不能用主桌面的其他窗口覆盖。
            self._schedule("detect",4000,self.detect)
            return
        if not self.busy:
            try:
                game = desktop.locate()
                focus = "前台" if desktop.gui.GetForegroundWindow() == game.hwnd else "后台"
                text = f"●  游戏在{focus}    {game.size[0]} × {game.size[1]}"
                # 页眉与安全页共用同一对查询结果，未知权限不显示成已确认需要提权。
                level=desktop.input_level(game)
                if level not in desktop.INPUT_LEVELS:
                    reason="权限较高" if level=="game_admin" else "权限未核实"
                    text=f"●  游戏在{focus} · {reason}，仅可识别"
            except Exception:
                level="absent"
                game=None
                text = "○  未找到可用游戏窗口"
            self.desk.observed(game,level)
            self.privacy.show_level(level)
            self.window.configure(text=text)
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
        self._schedule("detect",4000,self.detect)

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

    def log(self, text, problem=False, *, local_only=False, stamp=None):
        """按条追加，满 140 条只移走最早的一条。接回的记录保留原时刻，有专门回执的终态仅本地追加。"""
        stamp=stamp or time.strftime("%H:%M:%S")
        if not local_only and hasattr(self,"desk") and self.desk.executor:
            self.desk.executor.line(text,problem,stamp=stamp)
        self.output.configure(state="normal")
        # Tk 的行索引从 1 开始。让长日志仍能滚动查阅，只有用户原本在底部才自动跟随。
        if len(self.history)==self.history.maxlen:
            lines=self.history[0][1].count("\n")+1
            self.output.delete("1.0",f"{lines+1}.0")
        self.history.append((stamp,text,problem))
        self.log_count.configure(text=f"{len(self.history)} 条")
        self.output.insert("end",stamp+"  ","clock")
        self.output.insert("end",text+"\n","problem" if problem else "")
        self.output.configure(state="disabled")
        self._log_tail()

    def show_errors(self):
        """只读显示最近的异常分类。读取失败时保留原始文件，绝不执行记录内容。"""
        try:
            self.log("\n".join(tasks.recovery.history()))
        except (OSError, ValueError):
            self.log("异常记录无法读取，请检查本机日志路径和文件大小", True)

    def reset_selection(self):
        """取消勾选并丢弃任何尚未授权的次数，不重置角色、难度和恢复开关。"""
        if self.busy:
            return
        self.pending.clear()
        for var in self.options.values():
            var.set(False)
        self.vine_lessons.set(False)
        self.vine_build.set(False)
        self.vine_collect.set(False)
        self.vine_amount.set("30")
        self.coffee_amount.set("未授权")
        self._forget_limit()
        self.refresh()

    def _forget_limit(self):
        """单独连刷的授权仅对这次有效，保留停止条件数值供下次核对。"""
        self.take_medicine.set(False)
        self._medicine()
        self.options["repeat"].set(False)

    def clear_team(self):
        """去除全部手填和旧回读，后续按新阵容重新识别。"""
        self.seen = ("",)*4
        for name, role in zip(self.slot_names, self.slot_roles):
            name.set("自动识别")
            role.set("默认职责")
        self.refresh()

    def enable_team(self):
        """使用当前搭档策略，回到任务清单，不直接发起战斗。"""
        self.style_var.set(tasks.profiles.TEAM)
        self.select_page("battle")

    def _sync_roles(self):
        """显示上次回读和本次手填的差异。上一次识别结果不充当下一轮的输入。"""
        for index, note in enumerate(self.slot_notes):
            seen = self.seen[index]
            name = self.slot_names[index].get()
            supplied = "" if name == "自动识别" else name
            member = supplied or seen
            role = self.slot_roles[index].get()
            profile = tasks.profiles.ROSTER.get(member)
            if supplied and seen and supplied != seen:
                note.configure(text=f"上次读到{seen}，本次指定{member}。重新识别仍不符时会停止。", fg=RED)
            elif profile:
                title = profile.role if role == "默认职责" else role
                prefix = "手填" if supplied else "上次识别"
                note.configure(text=f"{prefix}  {member} · {title}    {profile.tip}", fg=TEAL)
            else:
                note.configure(text="进本前自动核对，可手动补全缺失位置。", fg=DIM)

    def refresh(self, *_):
        """同步所有页面。处于运行、排队或独立工具占用时，不能改动本轮参数。"""
        keys = [k for k, v in self.options.items() if v.get()]
        blocked = self.busy or self.desk.occupied
        # 只在占用状态发生变化时收起版本窗，避免普通表单刷新重绘并丢失日志滚动位置。
        occupied=bool(blocked or self.pending or self.closing)
        if occupied!=self._update_blocked:
            self._update_blocked=occupied
            self.updates.busy_changed()
        self.case_summary()
        if hasattr(self,"trial_line"):
            self.trial_selection()
        # 额度始终显示本次的含义。推关时峰值和五杯两项不能借用推关额度，开放条件仍可只读查看。
        pushing=self.coffee_var.get()==tasks.coffee.ADVANCE and not self.takeover.get()
        self.coffee_scope.configure(text="整趟上限" if pushing else "单局票价")
        self.coffee_price.configure(values=self.coffee_limits if pushing else self.coffee_single)
        self.coffee_hint.configure(text="只接手制作，不花行程" if self.takeover.get() else
                                   "点  ·  逐关核账，不足就停" if pushing else "点  ·  与本局报价相同才开始")
        self.coffee_actions["coffee"].configure(text="自动推关" if pushing else "接手日常营业" if self.takeover.get() else "运行日常营业")
        # 指定高阶包厢时没有首局教学，切换后也不能沿用此前授权。接手只读当前局。
        advancing=not self.vine_takeover.get() and self.vine_var.get()==tasks.vine.vine_ui.ADVANCE
        self.play_vine.configure(text="自动推关" if advancing else "接手本局" if self.vine_takeover.get() else "运行一局")
        roles=tasks.vine.vine_ui.CHAPTERS
        chapter=0 if self.vine_takeover.get() or self.chapter_var.get() not in roles else roles.index(self.chapter_var.get())
        opening=(gambit_roles.describe(chapter) if chapter else "按游戏中核实的角色调整，身份不明时沿用通用策略")
        if not self.vine_build.get():
            suffix="不买商品，只优化出牌和弃牌。"
        elif self.build_direction.get()==tasks.direction.AUTO:
            suffix=gambit_roles.STYLES[chapter].shop if chapter else "由实际买入的知情者和拉格决定方向。"
        else:
            suffix=f"手动优先{self.build_direction.get()}，已有过线组合时直接出牌。"
        self.vine_role_note.configure(text=opening+"。"+suffix)
        lessons_allowed=self.vine_takeover.get() or (self.vine_var.get() in ("沿用当前","I")
                          and self.chapter_var.get() in tasks.vine.vine_ui.CHAPTERS[:2])
        if not lessons_allowed and self.vine_lessons.get():
            self.vine_lessons.set(False)
        if (advancing or self.vine_lessons.get()) and self.vine_collect.get():
            self.vine_collect.set(False)
        # 失焦续局不能带入教学或行程领奖。锁定下拉框时同步显示实际采用的停止策略。
        if (self.vine_collect.get() or self.vine_lessons.get()) and self.vine_focus.get()!=VINE_STOP:
            self.vine_focus.set(VINE_STOP)
        # 足迹只能随城中漫游领取。统一刷新时一并判断，防止先禁用后又被通用逻辑启用。
        for item in self.controls:
            unlocked = "readonly" if isinstance(item, ttk.Combobox) else "normal"
            locked = (blocked or self.pending or (self.waiting or self.watch or self.tools.live is not None or self.desk.background and
                      (self.desk.host.tools or self.desk.host.waiting)) and item in self.privacy_inputs
                      or item in (self.coffee_control,self.coffee_price) and self.takeover.get()
                      or item is getattr(self,"footprint_control",None) and not self.trial_roam.get()
                      or pushing and item in (self.coffee_actions["peak"],self.coffee_actions["fast"])
                      or self.takeover.get() and item is self.coffee_actions["fast"]
                      or item in (self.vine_control,self.chapter_control) and self.vine_takeover.get()
                      or item is self.collect_control and advancing
                      or item is self.direction_control and not self.vine_build.get()
                      or item is self.lesson_control and (not lessons_allowed or self.vine_build.get())
                      or item is self.focus_control and (self.vine_collect.get() or self.vine_lessons.get())
                      or item in (self.build_control,self.collect_control) and self.vine_lessons.get())
            state = "disabled" if locked else unlocked
            if str(item["state"]) != state:
                item.configure(state=state)
        team = self.style_var.get() == tasks.profiles.TEAM
        self.mode_hint.configure(text="保留简化模式，由助手轮切。辅助起手，接破盾和主 C，盾奶按需插队。" if team else
                                 "跟随简化模式提示，穿插普攻、技能和防御。无需读取搭档。")
        self._sync_roles()
        ordered = list(self.pending) if self.pending else tasks.queue(keys)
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
        target=self.repeat_var.get()
        self.reward_hint.configure(text=" / ".join(tasks.gear.DROPS.get(target,("只刷这个副本，奖励按份领取。",))))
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
                    "单独开局，须先核对本次行程价签")
        self.summary.configure(text=detail, fg=RED if charge or "repeat" in keys or "single" in keys else DIM)
        title = "继续下一项" if self.pending else ("运行中" if self.busy else f"开始运行  ·  {len(ordered)} 项")
        self.run_button.configure(text=title, state="disabled" if blocked or not ordered else "normal")
        self.tools.paint()
        self.desk.paint()
        # 主端打开查看器期间不能运行本机任务，移除按钮上的快捷键提示，避免误以为主端 F9 能急停分身。
        host=self.desk.background or self.desk.viewer is not None
        self.shortcut_hint.configure(text="分身内急停" if host else "急停")
        self.stop_button.configure(text="停止分身" if host else " 停止 F9",
                                   state="normal" if self.busy or self.pending or self.waiting
                                   or self.tools.live is not None or self.desk.can_stop else "disabled")
        if hasattr(self,"editor"):
            self.editor.paint_rail()

    def settings_for(self, key):
        """冻结当前任务所需的值，互不相关的页面不传参数。只读检查不申请切回游戏。"""
        # 只从当前游戏自动识别。旧手动槽位若意外进入界面状态，不能把它改成另一个可消费的账号。
        profile=self.editor.profile.get()
        if profile!=tasks.energy_clock.AUTO:
            raise ValueError("当前账号识别方式异常，请重开助手后再试。")
        if key in ("case_preview","case_run"):
            # 周本使用不同的编队。只沿用低血量保护阈值，不把城市队伍的角色和职责套到备战页。
            battle=tasks.profiles.Battle(self.case_style.get(),int(self.threshold.get().rstrip("%")))
            return tasks.Settings(battle=battle,tier=tasks.tiers.CHOICES.index(self.case_tiers[self.case_var.get()].get()),
                                  case_stage=self.case_var.get(),profile=tasks.energy_clock.AUTO,
                                  focus_game=self.focus_game.get(),auto_monthly=self.auto_monthly.get())
        battle = tasks.profiles.Battle()
        if key in (*tasks.sequence.DUNGEONS,"repeat","party","sequence","daily_plan") and (self.style_var.get()==tasks.profiles.TEAM or key=="party"):
            names = tuple("" if v.get()=="自动识别" else v.get() for v in self.slot_names)
            roles = tuple("" if v.get()=="默认职责" else v.get() for v in self.slot_roles)
            battle = tasks.profiles.Battle(tasks.profiles.TEAM,int(self.threshold.get().rstrip("%")),names,roles)
        resume = (key in ("coffee","peak") and self.takeover.get()) or (key=="vine" and self.vine_takeover.get())
        selected = self.coffee_var.get()
        level = int(selected.split()[1]) if key in ("coffee","coffee_preview") and not resume and selected.startswith("第 ") else None
        price=self.coffee_amount.get()
        series=selected==tasks.coffee.ADVANCE and not resume
        if series and key in ("peak","fast"):
            raise ValueError("请选择单局关卡，再为峰值或五杯单独设置行程")
        budget=int(price) if key=="coffee" and series and price!="未授权" else None
        cost=int(price) if key in ("coffee","peak","fast") and not resume and not series and price!="未授权" else None
        difficulty = self.vine_var.get() if key in ("vine","vine_preview") and not resume and self.vine_var.get()!="沿用当前" else None
        active = key in tasks.AVAILABLE_TASKS or key in tasks.CHECKS or key in ("chores","sequence")
        # 界面只有一个红藤失焦选择。特殊局及单独领奖不承接普通局的续局选项。
        # 仅“自动切回”可请求游戏前台，其余两项都给玩家 20 秒手动切回，避免全局开关暗中覆盖。
        mode=VINE_STOP
        if key=="vine" and not self.vine_collect.get() and not self.vine_lessons.get():
            mode=self.vine_focus.get()
            if mode not in VINE_FOCUS_MODES:
                raise ValueError("请重新选择红藤牌局的失焦处理方式。")
        focus=(mode==VINE_AUTO if key in ("vine","vine_reward") else active and self.focus_game.get())
        # 独立营业和红藤领奖也显式交给自动识别。接手或纯打牌不附加消费许可。
        uses_travel=(key in ("coffee","peak","fast") and not resume
                     or key=="vine_reward" or key=="vine" and self.vine_collect.get())
        track=tasks.needs_profile(key,self.recover.get()) or uses_travel
        return tasks.Settings(battle=battle, tier=tasks.tiers.CHOICES.index(self.tier_var.get()),
                              profile=profile if track else "",
                              gear_stage=tasks.gear.NAMES[tasks.gear.OPTIONS.index(self.gear_var.get())],
                              method_stage=self.method_var.get() if key in ("hero","hero_preview","sequence") else tasks.panels.HERO,
                              material_stage=(tasks.material_cards.NAMES[tasks.material_cards.OPTIONS.index(self.material_var.get())]
                                              if key in ("books","book_preview","sequence") else tasks.panels.BOOK),
                              approach=self.approach.get(), level=level, resume=resume, vine_level=difficulty,coffee_cost=cost,coffee_budget=budget,
                              vine_chapter=(tasks.vine.vine_ui.CHAPTERS.index(self.chapter_var.get())
                                            if key in ("vine","vine_preview") and not resume else 0),
                              tutorial_clues=key=="vine" and self.vine_lessons.get(),
                              build_deck=key=="vine" and self.vine_build.get(),
                              build_direction=(self.build_direction.get() if key=="vine" and self.vine_build.get()
                                               else tasks.direction.AUTO),
                              vine_focus=mode in (VINE_MANUAL,VINE_AUTO),
                              focus_game=focus,repeat_stage=self.repeat_var.get(),
                              threshold_mode=key=="repeat",refill_keep=self._limits()[1] if key=="repeat" else None,
                              auto_monthly=self.auto_monthly.get(),
                              footprints=self.footprints.get() and (key in ("daily","chores") or
                                          key=="sequence" and self.options["daily"].get()))

    def begin_check(self, key):
        """搭档和选阶预览有导航输入，单独确认，不修改任务勾选或消费预算。"""
        if self.busy or self.pending or key not in tasks.CHECKS:
            return
        # 首次点击先去核对游戏版本，不能让用户先确认一次运行，再得知任务根本无法开始。
        # 确认版本后不排队、不自动运行，任务仍然只在用户下一次明确点击时启动。
        if (key in ("energy_read","travel_read") and not self.offline and self.privacy.saved is not None
                and not self.privacy.saved.approved and session_guard.launcher_alive()):
            self.select_page("safety")
            self.log("请先核对游戏版本，再回到今日计划刷新。")
            self.privacy.identify()
            return
        self.pending.append(key)
        self.begin()

    def _detail(self, key, settings, quota):
        """显示将执行的确切关卡、领取边界和可能自动发放的奖励。"""
        if key=="energy_read":
            return "核对体力倒计时、活跃和足迹。只看时间，不补充。"
        if key=="travel_read":
            return "核对行程和倒计时后回城。不开局，不补充。"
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
            end = "靠近后停在 F 提示前。奖励消失时可按原档重打。" if settings.approach else "战斗结束即停。"
            return start+"精力不足时可进行无奖励挑战。"+end+"不领取，不扣精力。"
        if key=="gear_map":
            return f"查看{settings.gear_stage}对应地图和传送点状态。不传送、不进入战斗。"
        if key=="gear_preview":
            return f"前往{settings.gear_stage}，选择{stage}。停在选阶页，不进本、不领取。"
        if key in ("hero_preview","book_preview"):
            which=settings.method_stage if key=="hero_preview" else settings.material_stage
            return f"{which} · {stage}，可能传送。停在选阶页，不进入战斗，不领取。"
        if key=="estate":
            return "普通收益每次启动最多领一次。另领右侧已完成的协助，报告清楚时一键重派，按实际席位核对。不投资或购买房产。"
        if key=="estate_preview":
            return "查看普通收益、右侧协助提示及已占席位，不领取、不重派。"
        if key=="passbook":
            return "只在纪事和行录有红点时各收取一次，核对经验或到账提示后返回。不购买等级，不解锁付费行令。"
        if key=="pass_preview":
            return "进入侦探行令，检查本周经验和两个页签的红点，不收取。"
        if key=="stages":
            return "领取当前页有红点和领取按钮的阶段卡片。不翻页、不点击前往，不推进剧情。"
        if key=="stage_preview":
            return "查看当前阶段进度和可见的未完成事项，不领取。"
        if key in ("daily","chores"):
            details="领取已满进度的文字任务，不点前往。"
            details+="核对总分及红点，领取亮灯的免费足迹档位。" if settings.footprints else "不领取左侧足迹档位。"
            if key=="chores":
                details+="再到雀鸟邮政领取一次可用附件，不删除邮件。"
            return details
        if key in ("coffee_preview","peak_preview","vine_preview"):
            target={"coffee_preview":f"日常营业第 {settings.level} 关" if settings.level else "首个未通关的日常关卡",
                    "peak_preview":"峰值营业开放条件","vine_preview":tasks.vine.vine_ui.CHAPTERS[settings.vine_chapter]+" · "+(settings.vine_level or "沿用当前")}[key]
            return f"检查{target}。可能返回城市并传送，停在列表，不开始、不领奖。"
        if key in ("coffee","peak","fast"):
            if settings.resume:
                return "仅接手当前制作，停在结算或奖励页，不启动下一轮。"
            mode={"coffee":f"日常营业第 {settings.level} 关" if settings.level else "首个未通关关卡",
                  "fast":"第七关，连续交单五杯后尝试提前结束","peak":"峰值营业一局"}[key]
            if settings.coffee_budget is not None:
                return (f"只打没得星的关卡。本次领奖合计最多用 {settings.coffee_budget} 点空闲行程。"
                        "每关达标后按原价领奖，核账再走下一关，不重打。")
            if settings.coffee_cost is None:
                return "请先预览并核对本局行程标价。未确认时不能开局。"
            return (f"前往{mode}。达标后领一次，消耗 {settings.coffee_cost} 点行程。"
                    "报价或余额不符就停，不补充、不重打。")
        if key=="vine_reward":
            if type(quota) is not int or quota not in tasks.receipts.VINE_TOPICS:
                return "请先选择要领取的单笔空闲行程额度。"
            return f"从胜局统计或报价页开始，只在核实 {quota//5} 份报价后领取一次，消耗 {quota} 点空闲行程。核账后退出，不重开。"
        if key=="vine":
            role=tasks.vine.vine_ui.CHAPTERS[settings.vine_chapter]
            entry="只接手当前牌局" if settings.resume else role+" · 包厢"+(settings.vine_level or "沿用当前")
            lesson=("仅首局引导允许用局内临时线索换趋光、双料拉格、默契之冠和金月之冠，共不超过 22 则。"
                    if settings.tutorial_clues else "不使用局内线索，遇到首局指定购买会停下。")
            shop=(f"构筑选用「{settings.build_direction}」。每屏最多买两件，可自动更换货架。"
                  f"买入与换货合计最多 {shop_budget.CAP} 则本局临时线索，不出售。续局无法核实累计开支时只出牌，不再购买或换货。"
                  if settings.build_deck else lesson+"普通商店跳过。")
            if settings.vine_level==tasks.vine.vine_ui.ADVANCE:
                return (entry+"。按绿勾逐关挑战本角色的未通过关卡，落败后停止。"+shop+
                        "胜利优先结算，跳过可选行程奖励，不进红藤尽头。")
            reward=(f"本局胜利且报价 {quota//5} 份时领取一次，消耗 {quota} 点空闲行程。核账后退出，其他价格不领。"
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
            rows.append("靠近后停在 F 提示前。奖励消失时可按原档重打。" if settings.approach else "战斗结束后不走向奖励点。")
            if len(stages)>1 or plan[-1] not in stages:
                rows.append("后续任务会离开未领取的奖励点，奖励可能过期。")
        if stages:
            rows.append("首次检查简化模式，需要时切换并保持，后续同一窗口沿用。")
        if stages and settings.battle.style==tasks.profiles.TEAM:
            rows.append("配队模式会关闭自动切人和自动大招，保留处决设置。")
        return "\n".join(rows)

    def begin(self):
        """先用不可变快照构造确认文字，用户取消或预算不合法时不进入工作线程。"""
        if self.busy:
            return
        if not self.pending:
            self.pending.extend(tasks.queue(k for k,v in self.options.items() if v.get()))
        if not self.pending or not self.input_ready():
            return
        key = self.pending[0]
        batch=tasks.sequence.ordered(list(self.pending))
        plan = quota = None
        try:
            # 检查整队而非仅检查第一项。避免点了日常后才遇到排在后面的行程确认。
            if any(k in self.pending for k in ("coffee","peak","fast")):
                if len(self.pending)!=1:
                    raise ValueError("咖啡须单独执行，请只保留一种营业模式。")
                if key=="fast" and self.takeover.get():
                    raise ValueError("五杯速刷须从首杯开始，请先取消接手。")
                if not self.takeover.get() and self.coffee_amount.get()=="未授权":
                    if self.coffee_var.get()==tasks.coffee.ADVANCE:
                        raise ValueError("请选择这次自动推关的行程上限。")
                    raise ValueError("请先用选关查看标价，再选择本局允许使用的空闲行程。")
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
            settings = self.settings_for(key)
            detail = self._sequence_detail(batch,settings) if batch else self._detail(key, settings, quota)
            # 只提示确实会涉及体力或行程的入口。费用与当前游戏内账号绑定，不按上次显示的余额执行。
            if (key in ("repeat","single","vine_reward") or key=="vine" and plan is not None
                    or key in ("coffee","peak","fast") and not settings.resume):
                detail="使用当前游戏账号，消费前自动核对。\n"+detail
            if tasks.monthly.enabled(key,settings,plan):
                detail+="\n"+tasks.monthly.NOTICE
        except ValueError as error:
            self.pending.clear()
            self.log(str(error), True)
            self.refresh()
            return
        current=tasks.task(key)
        focus=self._focus_notice(settings)
        if not tasks.catalog.needs_scene(key,settings):
            focus=self._launch_notice()+focus
        notice=f"准备运行「{current.name}」\n{detail}\n\n{focus}{self._risk_notice()}"
        approved_day=tasks.energy_clock.day(int(time.time()))
        accepted = messagebox.askokcancel("确认运行", notice, parent=self.root, default="cancel")
        if key in ("coffee","peak","fast"):
            self.coffee_amount.set("未授权")
        if key=="vine":
            self.vine_lessons.set(False)
            self.vine_build.set(False)
        if key in ("vine","vine_reward"):
            self.vine_collect.set(False)
            self.vine_amount.set("30")
        if key=="repeat":
            self._forget_limit()
        if not accepted:
            self.pending.clear()
            self.refresh()
            return
        if batch:
            self.pending.clear()
        else:
            self.pending.popleft()
        self.start(key,plan=plan,settings=settings,authorized_day=approved_day)

    def start(self,task_id,*,plan=None,settings=None,trial_rows=None,long=False,scheduled=False,
              authorized_day=None,finish_stuck=False,remote_options=None):
        """冻结本次明确确认的设置，后台共用一个 F9 停止事件。等待时仍可插入独立任务。"""
        from devtools import standby
        if self.busy or self.closing:
            return
        # 主端下发的准备阶段和本地确认可能交错。只有已经接单的远端请求能进入它自己的后续阶段。
        if self.desk.executor and remote_options is None and self.desk.executor._occupied():
            self.log("分身正在执行原任务，未追加本次请求。",True)
            return
        if not session_guard.launcher_alive():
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
        settings=settings or tasks.Settings()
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
            kinds=tasks.receipts.preflight_topics(task_id,prepared,settings.footprints,resume=settings.resume,
                                        refill_keep=settings.refill_keep)
            if task_id=="daily_plan" and plan.cases:
                kinds+=("case_run",)
            self.privacy.before_launch(bool(tasks.receipts.CHARGES.intersection(kinds)))
            if prior and not self._watching():
                raise RuntimeError("任务已停止，请重新确认")
            style=(prior.style if scheduled else
                   tasks.profiles.Battle(self.case_style.get(),int(self.threshold.get().rstrip("%"))))
        except (ValueError,RuntimeError,OSError) as error:
            self.pending.clear()
            if scheduled:
                self.cancel()
            self.log(safety.error_text(error),True)
            self.status.configure(text="未启动，请检查设置",fg=RED)
            self.select_page("safety")
            return
        recover=(self.recover.get() and task_id not in ("case_run","daily_plan") and task_id not in tasks.CHECKS
                 and trial_rows is None and not (task_id in ("vine","vine_reward") and plan is not None))
        # 主端确认以后在此唯一分流，先于本桌面 F9、输入互斥与任务线程。失败不能回落到主桌面。
        if self.desk.background:
            self.desk.host.job(task_id,plan,settings,trial_rows,style,recover,long,finish_stuck,authorized_day)
            return
        fresh=None
        if remote_options is not None:
            if self.desk.executor is None or scheduled:
                raise RuntimeError("未在本次分身内确认")
            style,recover,fresh=remote_options
        if self.desk.executor:
            self.desk.executor.task_started(task_id,scheduled)
        self.access_notice=""
        self.busy,self.active=True,task_id
        # 新的一单只展示这一单随后发来的项号和阶段，不能带入上一次的副本信息。
        self.editor.live_item=None
        if self.desk.executor is not None:
            self.editor.phase=0
        self._last_run_activity=None
        self._had_skips=False
        self._tucked=False
        self._scheduled_run=scheduled
        if prior is None:
            self.stop=threading.Event()
            self.watch=session_guard.Emergency(self.stop)
        watch,stop=self.watch,self.stop
        # 本次提交只初始化一次。周本、日常和试跑子控制器共用此停止事件，重进任务片段不会重置次数。
        stop._maid49_menu_returns=0
        if remote_options is not None and prior is None and task_id in ("energy_read","travel_read"):
            # 本次分身刷新绑定刚核实的进程、句柄和尺寸。重接原窗不冒充刚由启动器拉起的新游戏。
            stop._maid49_read_window=self.desk.executor.panel.verified
        if fresh and prior is None:
            # 冷启动的身份只交接给紧接着的这一轮。后续仍须核实同一版本、原窗口和进城画面。
            stop._maid49_opened,stop._maid49_opened_identity,stop._maid49_boot=fresh
        # 本地首次任务和已接到启动命令的分身严格分流，不能在分身准备后又从主桌面启动一份游戏。
        locations=tuple(str(item) if item is not None else None for item in (self.desk.chosen,self.desk.folder))
        local_start=remote_options is None and prior is None and not scheduled
        # 一次只能有一个执行器操作前台。独立工具把热键、鼠标和键盘交给本次任务。
        previous=self.tools.transfer()
        stop._maid49_story=self.tools.allowed
        self.refresh()
        name="日常试跑" if trial_rows is not None else tasks.task(task_id).name
        self.status.configure(text=f"正在运行  ·  {name}",fg=TEAL)
        self.log("开始"+name)
        if scheduled:
            self.editor.progress(1)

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
                    from devtools import full_daily
                    game=full_daily._start(stop,send,settings,20,kinds=kinds,on_update=notify,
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
                if prior is None:
                    watch.start()
                if stop.is_set() or not watch._healthy():
                    raise RuntimeError("急停保护未就绪")
                if local_start:
                    from devtools import desk_game,routine_cycle
                    routine_cycle._guard(stop,authorized_day)
                    fresh=desk_game.for_task(stop,send,notify,task_id,settings,locations,day=authorized_day)
                    routine_cycle._guard(stop,authorized_day)
                if task_id=="daily_plan":
                    text,future=standby.daily(plan,settings,style,stop,send,notify,long=long,waiting=prior,
                                               scheduled=scheduled,authorized_day=authorized_day,
                                               finish_stuck=finish_stuck)
                else:
                    text,future=standby.manual(prior,task_id,settings,stop,send,notify,single,plan=prepared,
                                               authorized_day=authorized_day)
                kind="ok"
            except (Exception,SystemExit) as exc:
                warning=desktop.release_warning(exc)
                if warning:
                    kind,text="release_warning",warning
                else:
                    text=str(exc) if str(exc) in desktop.STOP_MESSAGES.values() else safety.error_text(exc)
            finally:
                # 热键所有权只移交给已经核实的等待。取消、异常、普通完成时注销，并排空末尾的 F9。
                watch_error=False
                if kind!="ok" or not future or stop.is_set():
                    future=None
                    try:
                        watch.close()
                    except RuntimeError as error:
                        watch_error=True
                        if kind!="release_warning":
                            kind,text="release_warning",str(error)
                if watch.pressed and not watch_error and kind!="release_warning":
                    kind,text="error",desktop.STOP_MESSAGES["f9"]
                notify("armed",future)
                notify(kind,text)

        job=threading.Thread(target=worker,name="阿芙任务",daemon=True)
        try:
            job.start()
        except RuntimeError:
            # 没有工作线程就不会有完成消息。只在确认尚未创建线程后释放当前界面占用，禁止另投一单。
            if job.ident is not None:
                return
            stop.set()
            try:
                watch.close()
            except RuntimeError as error:
                result="release_warning",str(error)
            else:
                result="error","任务线程未能启动，没有向游戏发送操作"
            self.messages.put(("armed",None))
            self.messages.put(result)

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
        if self.watch is not None:
            try:
                self.watch.close()
            except RuntimeError as error:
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
        from devtools import game_launcher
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
                occupied=True
            if occupied:
                self.status.configure(text="已到时间，等桌面空闲",fg=TEAL)
                return
            plan,_,day=self.waiting.next_order(now)
            self.start("daily_plan",plan=plan,settings=self.waiting.settings,long=True,scheduled=True,authorized_day=day)
        except (OSError,RuntimeError,ValueError,tk.TclError,desktop.pywintypes.error) as exc:
            self.cancel()
            self.log(safety.error_text(exc),True)

    def pump(self):
        """处理后台回执，成功后给出下一项起点，失败或停止后清空待执行项。"""
        # 分身收发与 Tk 展示共用界面线程。单次显示工作约用 40 毫秒后主动让出，保留原顺序和条数上限。
        # 单条更新不可拆分，至少处理一条。未读消息仍在原队列，不影响独立的停止看护。
        linked=self.desk.viewer is not None or self.desk.executor is not None
        slice_end=time.monotonic()+.040 if linked else None
        self.desk.poll()
        # 复用界面已有轮询，每秒只算一次本机时间。计时不依赖游戏是否运行或处于前台。
        now=int(time.time())
        if self.editor.displayed_second!=now:
            if self.editor.displayed_second is None or self.editor.displayed_second//60!=now//60:
                self.show_day()
            self.editor.update_time()
            if self.current_page=="weekly":
                self.editor.history_clock()
        # 独立看护在按键线程阻塞时也能松键。这里再清除界面队列，保留已编辑的草稿供本人保存。
        if not session_guard.launcher_alive() and (not self.stop.is_set() or self.pending
                                                    or self.tools.live is not None):
            self.cancel()
            self.status.configure(text="启动器已退出，请保存草稿后重开",fg=RED)
        # 手牌或日志短时密集时也给主线程留出处理急停和关闭的机会。剩余消息按原顺序由下一次轮询接收。
        for index in range(64):
            if index and slice_end is not None and time.monotonic()>=slice_end:
                break
            try:
                kind,text=self.messages.get_nowait()
            except queue.Empty:
                break
            if self.desk.executor:
                self.desk.executor.notice(kind,text)
            if kind=="sequence_item":
                # 分身已在界面线程完成目录核对与同步。普通前台继续使用原本的执行顺序和日志。
                continue
            if kind in ("tool_line","tool_end"):
                self.tools.message(kind,text)
                continue
            if kind=="version":
                self.privacy.identified(text)
                continue
            if kind=="progress":
                # 本机与分身共用运行记录的固定结果词。仅供状态栏汇总，不能据此补领、续跑或写账。
                if self.busy and text[2]==tasks.run_history.RESULTS["skipped"]:
                    self._had_skips=True
                self.meter.progress(text)
                continue
            if kind=="focused":
                # 工作线程只传已核实的句柄，只有主线程能操作 Tk。回执迟到、窗口变化或 F9 时不再最小化。
                if self.busy and not self.stop.is_set() and not self.offline and not self.closing:
                    try:
                        if self.root.winfo_viewable() and desktop.gui.GetForegroundWindow()==text:
                            self.root.iconify()
                            self._tucked=True
                    except (tk.TclError,desktop.pywintypes.error):
                        self.log("未能收起助手，保留当前窗口。")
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
                if self.waiting and not text:
                    self.waiting=None
                    self.editor.long_mode.set(False)
                    self.editor.long_changed()
                self.waiting=text
                if not text:
                    self.watch=None
                continue
            # 只有任务线程和主控约定的三种终态才能结束本轮。未识别的展示通知不能清空队列、
            # 取消计时或伪造完成回执。子端的协议、窗口、账号和释放校验独立执行，不走此分支。
            if kind not in ("ok","error","release_warning"):
                if not self._notice_missing:
                    self._notice_missing=True
                    self.log("有一条界面通知未识别，继续等待原任务结果。",True)
                continue
            self._notice_missing=False
            self.busy = False
            self.meter.finish()
            # 日常结束保持进程和计划界面可用。仅还原助手自己收起的窗口，不主动抢焦点。
            if self.active=="daily_plan" and self._tucked and not self.closing:
                self._unfold_daily()
            release_issue=kind=="release_warning"
            if release_issue and session_guard.desk is not None:
                session_guard.desk.unsafe=True
                session_guard.desk.cancel("未确认松键或看护退出")
            if release_issue:
                # 即使此前发出了取消或关闭请求，也必须先说明键鼠状态未获确认，不允许自动接续。
                self.pending.clear()
                kind="error"
            elif self.stop.is_set():
                # 不能让工作线程的失焦或 F9 原因被统一的取消提示覆盖。
                reason = text if kind=="error" and text in desktop.STOP_MESSAGES.values() else "已停止"
                kind, text = "error", reason+"，后续任务已取消"
            # 未达标时正常收尾，不把失败页退出回执当成过关，也不触发通用急停。
            coffee_unmet=(self.active in ("coffee","peak","fast") and text==tasks.coffee.UNMET)
            if self.desk.executor:
                self.desk.executor.task_finished(kind=="ok" and not coffee_unmet,text,release_issue)
            else:
                self.log(text, kind == "error")
            if kind != "ok":
                self.pending.clear()
            if self.pending:
                next_task = tasks.task(self.pending[0])
                self.log("下一项请打开 " + next_task.entry + "，再点「继续下一项」。")
            state = "等待切换页面" if self.pending else ("本次运行结束" if kind == "ok" else "已停止，请查看记录")
            # 打完和到账分别展示。结算留给用户时无须恢复窗口或覆盖游戏画面。
            if not self.pending and kind=="ok" and self.active in ("vine","vine_reward"):
                if "竞秘已核账" in text:
                    state="胜局奖励已领取 · 已核账"
                elif "红藤尽头" in text and "未领取" in text:
                    # 双选项页尚未进入胜局统计，不能显示成已经结算或到账。
                    state="竞秘成功 · 待选去向 · 未用行程"
                elif "未领取" in text or "未用行程" in text:
                    state="保留结算 · 未用行程"
            color=TEAL if kind=="ok" else RED
            if not self.pending and coffee_unmet:
                state="营业未达标 · 本局未扣行程"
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
            if kind!="ok" and self.desk.background and self.desk.host.stop_source:
                state="分身已停止 · "+self.desk.host.stop_source
            if self.desk.background and self.desk.host.draining:
                state="等待分身停止回执，可在分身按 F9"
            if release_issue:
                state="松键结果未确认，请立即检查键鼠"
            self.status.configure(text=state, fg=color)
            if release_issue and not self.desk.executor:
                # 在处理关闭请求前让玩家看见原因。弹窗失败时保留窗口内的红色状态和运行日志。
                try:
                    if self.root.state()=="iconic":
                        self.root.deiconify()
                    messagebox.showerror("请检查键鼠状态",text,parent=self.root)
                except tk.TclError:
                    self.closing=False
            if self.active=="daily_plan" and self.editor.launching:
                # 用户以后可以取回已保存的方案或只载入未完成的固定行。失败后也绝不沿用原额度。
                self.editor.finish_plan()
            if self.waiting and not self.stop.is_set() and kind=="ok":
                line=self.waiting.description()
                self.editor.long_mode.set(True)
                self.editor.finish_stuck.set(self.waiting.finish_stuck)
                self.editor.long_changed()
                self.editor.next_run.configure(text=line)
                self.status.configure(text=("有跳过 · " if self._had_skips else "")+"等待中  ·  "+line,fg=TEAL)
                self.log("已安排 "+line+"。期间可以单独运行任务，按 F9 取消。")
            elif self.desk.background and self.desk.host.waiting:
                # 等待由子会话负责。主端结束本轮工作时不可清掉分身刚刚回传的等待状态。
                if kind=="ok" and not self.stop.is_set():
                    self.status.configure(text="有跳过 · 后台等待中" if self._had_skips else "后台等待中",fg=TEAL)
                elif not release_issue:
                    self.log("本次操作未完成，分身仍有已确认的等待。可点「停止分身」取消。",True)
            elif self.waiting or self.active=="daily_plan" or self._scheduled_run:
                self._end_wait()
            self._scheduled_run=False
            # 正常完成后只恢复本人主动勾选的独立工具。手动停止或异常一律撤销这些勾选。
            if kind!="ok" or self.stop.is_set():
                self.tools.cancel()
            else:
                self.tools.sync()
            self.refresh()
        # 在本轮收发结束后再销毁主页，避免在处理接单回执时重入 Tk。子端不走这条分支。
        if self.desk.host and self.desk.host.may_leave():
            self.closing=True
            self.root.destroy()
            return
        if self.closing and self.desk.close_ready():
            self.root.destroy()
            return
        # 先把可能存在的取消或结束回执交给界面，再判断是否唤醒等待计划。有积压时 10 毫秒后重新收发。
        backlog=linked and not self.messages.empty()
        if not backlog:
            self._wake(now)
        self._schedule("messages",10 if backlog else 60,self.pump)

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
        except (tk.TclError,desktop.pywintypes.error):
            self.log("这轮结束了，可以从任务栏打开助手。")

    def _local_f9(self,_event):
        """处理本窗口收到的 F9。主端查看分身时不处理，其余情况下停止本桌面任务并结束事件传播。"""
        if self.desk.viewer is not None or self.desk.background:
            return
        if self.desk.lease is not None:
            # 该进程已在子会话内，沿用本桌面看护的撤销逻辑，启动线程和任务队列一起收尾。
            session_guard.mark_f9(self.desk.halt)
        self.cancel()
        return "break"

    def stop_all(self):
        """只供显式停止按钮调用。主端可手动撤销分身，键盘快捷键走本桌面的独立入口。"""
        self.desk.stop()
        self.cancel()
        if self.desk.host and self.desk.host.draining:
            self.status.configure(text="等待分身停止回执，可在分身按 F9",fg=RED)

    def cancel(self):
        """停止当前任务，丢弃所有未执行项。"""
        self.pending.clear()
        self.stop.set()
        self.tools.cancel()
        self._end_wait()
        self.meter.finish()
        self.status.configure(text="正在停止" if self.busy else "已停止", fg=RED)
        self.refresh()

    def close(self):
        """主桌面有分身时只关闭主页。其余本地工作仍等待线程释放按键后再退出。"""
        if self.desk.executor and not self.desk.ending and not self.closing:
            self.desk.executor.hide_local()
            return
        host=self.desk.host
        if host and (self.desk.viewer or host.logout.active):
            host.request_leave()
            return
        self.closing = True
        self.desk.stop(exit_view=True)
        self.cancel()
