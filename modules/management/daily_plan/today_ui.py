"""49号女仆的今日计划与账号记录。界面只读写配置，键鼠执行统一交给任务线程。"""
from modules.management.energy.page import EnergyEditorPage, SOFT, GOLD
from contextlib import closing
from dataclasses import replace
import sqlite3
import time
import tkinter as tk
from tkinter import messagebox,ttk

from ui.widgets import label,fit_wrap,set_text,FONT,INK,TEAL,DIM,PAPER,RED,CASE_CREDIT
from modules.management.daily_plan import daily_plan as dp
from modules.management.daily_plan.plan_editor import PlanEditor, Unfinished
from modules.hotel.hotel_routes import KEEP_LEAD, lead_notice
from modules.management.resources import energy_clock as ec
from modules.weekly import weekly_plan
from modules.dungeon import gear, tiers
from ui import desk_theme as theme
from modules.daily_rewards import monthly
from modules.control import safety


# 费用与免费项目分栏显示。首页从未授权任何资源的状态起步。
FREE={"estate":"房产收益与协助","mail":"领取邮件","stages":"阶段计划","passbook":"侦探行令"}
# 进度点只接受任务线程报告的四个实际阶段，未收到回执不会自行转为完成。
PHASES=("核对计划和体力","执行挑战安排","领取免费项目","核实五档足迹")
_SHORT_PHASES=("核对","挑战","领取","足迹")
_PREVIEW="daily_plan_preview"
_PAGE_NOTES={
    "accounts":("逐号执行","勾选参与账号，按列表顺序轮换。每个账号单独保存计划。切号后会按游戏内 UID 载入对应内容。"),
    "background":("单独断开会保留游戏","主页 × 保留任务，分身内 F9 仅急停。退出查看器、明确退出助手或系统确认关机或重启时，会请求注销本次分身。"),
    "weekly":("本机记录","仅显示当前账号的进度。刷新记录不会读取游戏。"),
    "coffee":("营业方式","左侧关卡只用于日常营业。峰值营业和五杯速刷各自单独启动。"),
    "hotel":("加入今日计划","在「挑战安排」中选两本启示，或勾选「旅馆每周报酬」补周分。"),
    "games":("独立牌局","按选项决定胜局奖励。"),
    "safety":("本机设置","修改后请保存。问题反馈由你选择是否导出。"),
}


class Editor(EnergyEditorPage):
    """同一份副本队列用于首页显示、试算、确认和启动。历史记录没有执行权限。"""

    def __init__(self,owner):
        """传入主界面，建立两页和可见的运行顺序。打开时只查看既有记录，不接触游戏。"""
        self.owner=owner
        root=owner.root
        self.rows=[]
        self._display_rows=None
        self.loading=True
        self.phase=0
        self._phase_plan=None
        # 仅在当前执行段显示，不将另一桌面的执行项写回本机可编辑的副本安排。
        self.live_item=None
        self.current=None
        self.current_key=None
        # 本次打开后只有执行任务或主动更新发来的完整自动账号键可绑定余项。缓存只供倒计时。
        self.live_key=None
        self.switch_account=None
        self.allow_cached=True
        self._local_notice=None
        self.expected=None
        self.remainders={}
        self.launching=False
        self.displayed_second=None
        self.display_amount=None
        self.today={}
        self.cases={}
        self.travels={}
        self.travel_amount=None
        self.boost=tk.BooleanVar(root,True)
        self.drain=tk.BooleanVar(root,False)
        self.long_mode=tk.BooleanVar(root,False)
        # 本轮单独确认。只在展开长期运行时显示，不与账号草稿或下一次启动共享。
        self.finish_stuck=tk.BooleanVar(root,False)
        self.current_status=None
        self.local_day=ec.day(int(time.time()))
        self.source_day=None
        self.recent=[]
        self.last_activity=None
        # 保存后的开关决定本次读写哪个档案。手动槽位仍保留在旧库，不提供消费入口。
        self.profile=tk.StringVar(root,ec.AUTO)
        self.target=tk.StringVar(root,dp.PLAN_OPTIONS[0])
        self.tier=tk.StringVar(root,tiers.title(0))
        self.count=tk.StringVar(root,dp.CHALLENGE_CHOICES[dp.COST][0])
        self.other_book=tk.StringVar(root,"")
        self._picker_target=None
        self._challenge_cost=dp.COST
        self.hotel_weekly=tk.BooleanVar(root,False)
        self.hotel_energy=tk.BooleanVar(root,False)
        self.hotel_continue=tk.BooleanVar(root,False)
        self.hotel_lead=tk.StringVar(root,KEEP_LEAD)
        self.hotel_record=None
        self.auto_refill=tk.BooleanVar(root,False)
        self.bottle_limit=tk.StringVar(root,"按需")
        self.reserve=tk.StringVar(root,"30")
        self.cap=tk.StringVar(root,"自动")
        self.example=tk.StringVar(root,"180")
        # 道具预算只属于当前这次启动，切换账号、加载计划和执行后均恢复为零。
        self.stabilizers=tk.StringVar(root,"0")
        self.picks={k:tk.BooleanVar(root,True) for k in FREE}
        self.plans=PlanEditor(self)
        self._home(owner.pages["today"])
        # 仅在新窗口初始化、尚未载入用户方案时调整默认勾选，不覆盖后来的显式选择。
        self._weekly(owner.pages["weekly"])
        self._rail()
        self._bind_first_paint(owner.pages["today"])
        self.loading=False
        # 试算读的是 display_amount，倒计时更新 example 时不再连带刷新所有页面。
        for var in (self.reserve,self.cap,self.stabilizers,self.boost,self.drain,self.hotel_weekly,
                    self.hotel_energy,self.hotel_continue,self.hotel_lead,*self.picks.values()):
            var.trace_add("write",self._queue_preview)
        self.stabilizers.trace_add("write",self._medicine_state)
        self.target.trace_add("write",self.target_hint)
        self.count.trace_add("write",self._show_challenge_cost)
        self.profile.trace_add("write",self.change_profile)
        # 两处周本开关共用一个变量，选中后即使没有普通本也要显示保留量及开战线。
        for var in (owner.prioritize,*owner.case_counts.values(),*owner.case_tiers.values()):
            var.trace_add("write",self._queue_preview)
        self.target_hint()
        self.draw()
        # 等安全页读完偏好再加载记录，避免单号启动时先闪现另一个账号。
        self.fill_accounts()

    def _home(self,page):
        """把实测账号摘要、目标列表和免费项目放在同一可滚动工作区，试算始终标识来源。"""
        ui=self.owner
        header=theme.surface(page,"Blush",inset=16,pady=10)
        # 右侧时钟街景可收起，窄屏优先保留当前账号的读数和更新按钮。
        self.city_art=None
        self.city_view=tk.Label(header,bg=theme.PORCELAIN,bd=0)
        self.overview=tk.Frame(header,bg=theme.PORCELAIN)
        self.overview.pack(side="left",fill="both",expand=True)
        self.art_visible=False
        self.short_actions=None
        header.bind("<Configure>",self._fit_overview)
        top=ui._row(self.overview)
        self.uid_enabled=tk.BooleanVar(ui.root,True)
        self.uid_toggle=ui._toggle(top,self.uid_enabled,"识别 UID",TEAL)
        self.uid_toggle.configure(command=self.select_mode)
        self.uid_toggle.pack(side="left")
        from ui import accounts
        self.account_top=top
        self.account_line=label(self.overview,"",9,TEAL,True,bd=0)
        fit_wrap(self.account_line)
        self.manage_accounts=ui._btn(top,"选择账号",lambda:accounts.open_accounts(self),style="Glass")
        self.manage_accounts.pack(side="left",padx=(5,0))
        self.travel_button=ui._btn(top," 行程",lambda:ui.begin_check("travel_read"),style="Glass",symbol="refresh")
        self.travel_button.pack(side="right")
        self.energy_button=ui._btn(top," 体力",lambda:ui.begin_check("energy_read"),style="Glass",symbol="refresh")
        self.energy_button.pack(side="right",padx=5)
        self.user=label(top,"",9,DIM,bd=0)
        self.user.pack(side="left",padx=(6,0),fill="x",expand=True)
        fit_wrap(self.user)
        scope=ui._row(self.overview)
        label(scope,"执行对象",9,DIM,bd=0).pack(side="left")
        self.scope=tk.StringVar(ui.root,"当前账号")
        self.scope_pick=ttk.Combobox(scope,textvariable=self.scope,width=13,state="readonly",
                                     values=("当前账号","指定账号","全部参与轮换"))
        self.scope_pick.pack(side="left",padx=(7,8))
        self.scope_pick.bind("<<ComboboxSelected>>",ui.choose_rotation_scope)
        self.scope_pick.bind("<MouseWheel>",lambda event:"break")
        ui.controls.append(self.scope_pick)
        self.manage_rotation=ui._btn(scope,"管理轮换",lambda:ui.select_page("accounts"),style="Glass")
        self.manage_rotation.pack(side="left")
        # 每个数值与标签同列。未核对值使用横线，绝不把试算余额或预计恢复写成实测。
        values=ui._row(self.overview)
        fields=[]
        self.tracks=[]
        self._track_columns={}
        self._track_items={}
        self._track_state={}
        self._tracks_dirty=True
        # 四个数共用一行，倒计时取本机记录，不在空闲时抓游戏画面。
        for column,(name,symbol,color) in enumerate((("预计体力","bolt",TEAL),("预计行程","itinerary",theme.JADE),
                                                     ("今日活跃","star",theme.AMBER),("已领足迹","daily",theme.PLUM))):
            values.columnconfigure(column,weight=1,uniform="figures")
            caption=label(values," "+name,9,DIM,image=theme.icon(values,symbol,color,17),compound="left",bd=0)
            caption.grid(row=0,column=column,sticky="w",pady=(6,1))
            number=label(values,"—",14,INK,True,bd=0)
            number.grid(row=1,column=column,sticky="w")
            fields.append(number)
            track=tk.Canvas(values,width=40,height=6,bg=theme.PORCELAIN,bd=0,highlightthickness=0)
            track.grid(row=2,column=column,sticky="ew",padx=(1,12),pady=(5,4))
            self._track_columns[track]=column
            track.bind("<Configure>",self.paint_readings)
            self.tracks.append(track)
        self.energy,self.travel,self.score,self.checks=fields
        self.next_energy=label(values,"每 6 分钟",9,TEAL)
        self.next_travel=label(values,"每 24 分钟",9,theme.JADE)
        self.score_hint=label(values,"待核对",9,theme.AMBER)
        self.checks_hint=label(values,"待核对",9,theme.PLUM)
        self.next_energy.grid(row=3,column=0,sticky="w")
        self.next_travel.grid(row=3,column=1,sticky="w")
        self.score_hint.grid(row=3,column=2,sticky="w")
        self.checks_hint.grid(row=3,column=3,sticky="w")
        tk.Frame(self.overview,height=1,bg="#eedce2").pack(fill="x",pady=(6,5))
        self.usage=fit_wrap(label(self.overview,"",9,INK,wraplength=365))
        self.usage.pack(fill="x")
        self.eta=fit_wrap(label(self.overview,"",9,DIM,wraplength=365))
        self.eta.pack(fill="x")
        card=ui._card(page,"挑战安排 · 副本与旅馆启示")
        self.card=card
        # 后三项一起折行，缩小窗口时仍把消耗紧邻次数显示。
        picker=self.picker=ui._row(card)
        picker.columnconfigure(0,weight=1)
        self.target_control=ui._combo(picker,self.target,dp.PLAN_OPTIONS,18)
        self.target_control.configure(height=15)
        self.tier_control=ui._combo(picker,self.tier,tiers.CHOICES,10)
        self.count_control=ui._combo(picker,self.count,dp.CHALLENGE_CHOICES[dp.COST],7,editable=True)
        self.add_button=ui._btn(picker," 加入计划",self.add,style="Soft",symbol="add")
        self.count_label=label(picker,"挑战次数",9,DIM,True)
        self.count_estimate=label(picker,"",9,TEAL,True,width=16)
        self.picker_narrow=None
        self._fit_picker()
        picker.bind("<Configure>",self._fit_picker)
        self.book_line=tk.Frame(card,bg=PAPER)
        label(self.book_line,"第二本启示",10,INK,True).pack(side="left",padx=(0,9))
        self.book_box=ui._combo(self.book_line,self.other_book,(),17)
        self.book_box.pack(side="left",fill="x",expand=True)
        self.hint=ui._note(card,"",DIM)

        # 选中行只决定编辑对象。点击空白、切换页面或浏览历史不会修改消费计划。
        box=tk.Frame(card,bg=PAPER)
        box.pack(fill="x",pady=(6,4))
        # 空计划没有伪造的表格行。给出当前实际执行范围，保留载入和保存入口。
        self.empty=empty=tk.Frame(box,bg=theme.QUIET,padx=12,pady=10)
        self.empty_title=label(empty," 尚未添加目标",10,INK,True,image=theme.icon(empty,"battle",theme.SLATE,18),compound="left")
        self.empty_title.pack(side="left")
        self.empty_note=label(empty,"选择目标，输入次数后加入计划",9,DIM)
        self.empty_note.pack(side="right")
        self.table=ttk.Treeview(box,columns=("order","name","tier","runs","energy"),show="headings",
                                height=2,selectmode="browse",style="Daily.Treeview")
        for key,name,width,flex in (("order","顺序",40,False),("name","副本或旅馆启示",108,True),
                                    ("tier","难度 / 层级",84,False),("runs","挑战次数",72,False),
                                    ("energy","预计体力",79,False)):
            self.table.heading(key,text=name,anchor="w" if flex else "center")
            self.table.column(key,anchor="w" if flex else "center",width=width,minwidth=width,stretch=flex)
        self.table.tag_configure("even",background=SOFT)
        self.vbar=ttk.Scrollbar(box,command=self.table.yview)
        self.table.configure(yscrollcommand=self.vbar.set)
        # 鼠标单击和键盘换行都回填实际档位，只有“替换选中”才修改本次安排。
        for action in ("<ButtonRelease-1>","<KeyRelease-Up>","<KeyRelease-Down>","<Return>"):
            self.table.bind(action,self.copy_selected)
        tools=ui._row(card)
        # 保存和载入一直可用。只有主动编辑计划时才显示四个选中行操作，窄窗不挤占预算。
        self.edit_toggle=ui._btn(tools,"调整顺序与内容  ▾",self.toggle_edits,style="Plain")
        self.edit_toggle.configure(padding=(6,4))
        self.edits=tk.Frame(card,bg=PAPER)
        self.edit_buttons=[]
        for name,command in (("上移",lambda:self.move(-1)),("下移",lambda:self.move(1)),
                             ("替换选中",self.update_selected),("移除",self.remove)):
            widget=ui._btn(self.edits,name,command,style="Plain")
            widget.configure(padding=(7,4))
            widget.pack(side="left",padx=(0,4))
            self.edit_buttons.append(widget)
        for name,command in (("保存",self.save),("载入",self.load),("复制计划",self.plans.copy)):
            widget=ui._btn(tools,name,command,style="Soft")
            widget.configure(padding=(7,4))
            widget.pack(side="right",padx=(0,4))
        self.plans.toolbar(tools)
        # 保留量适用于周本和普通本。仅普通本使用次数对应的体力上限和体力药，单排周本时不显示这两项。
        self.budget=tk.Frame(card,bg=PAPER)
        fields=ui._row(self.budget)
        self.budget_narrow=False
        fields.bind("<Configure>",self._fit_budget)
        reserved=tk.Frame(fields,bg=PAPER)
        reserved.grid(row=0,column=0,sticky="w")
        ordinary=self.ordinary_fields=tk.Frame(fields,bg=PAPER)
        self.adjusting_budget=False
        for holder,title,var in ((reserved,"保留体力",self.reserve),(ordinary,"本轮预算",self.cap)):
            label(holder,title,9,DIM,True).pack(side="left",padx=(0,4))
            editor=tk.Entry(holder,textvariable=var,width=5,justify="center",font=(FONT,-14),bg=SOFT,fg=INK,
                            relief="flat",highlightcolor=TEAL,highlightbackground="#cbd6e6",highlightthickness=1)
            editor.pack(side="left",ipady=4,padx=(0,10))
            ui.controls.append(editor)
        # 与体力输入共用网格，宽窗并排，窄窗整组换行。勾选与瓶数仍由原变量管理。
        self.refill_line=tk.Frame(fields,bg=PAPER)
        self.use_refill=ui._toggle(self.refill_line,self.auto_refill,"自动使用体力药")
        self.use_refill.configure(command=self._change_medicine)
        self.use_refill.pack(side="left")
        self.refill_detail=tk.Frame(self.refill_line,bg=PAPER)
        self.refill_box=ui._combo(self.refill_detail,self.bottle_limit,("按需","1","2","3","4","5","10"),6,editable=True)
        self.bottle_limit.trace_add("write",self._change_medicine)
        self.refill_box.pack(side="left")
        self.refill_note=label(self.refill_detail,"",9,DIM)
        self.refill_note.pack(side="left",padx=(7,0))
        self.preview=ui._note(self.budget,"",TEAL)
        self.notice=ui._note(card,"",RED)
        self.notice.pack_forget()
        # 周本、补活跃与清空只影响正式的今日计划。长期模式须每次打开助手后主动勾选。
        options=ui._card(page,"每周任务、行程与运行方式")
        row=ui._row(options)
        ui._toggle(row,ui.prioritize,"先打周本").pack(side="left")
        ui._btn(row,"安排次数  ›",lambda:ui.select_page("cases"),style="Plain").pack(side="right")
        self.week_choice=fit_wrap(label(row,"",9,TEAL,wraplength=200))
        self.week_choice.pack(side="left",padx=8,fill="x",expand=True)
        line=ui._row(options)
        ui._toggle(line,self.hotel_weekly,"旅馆每周报酬").pack(side="left")
        self.clear_hotel=ui._btn(line,"清空本周记录",self._clear_hotel_week,style="Plain")
        self.clear_hotel.configure(padding=(6,4))
        self.clear_hotel.pack(side="right")
        self.hotel_score=fit_wrap(label(line,"本周待核实",9,DIM,wraplength=175))
        self.hotel_score.pack(side="left",fill="x",expand=True,padx=(7,2))
        self.hotel_flags=tk.Frame(options,bg=PAPER)
        self.hotel_lead_box=ui._hotel_lead_picker(self.hotel_flags,self.hotel_lead)
        self.weekly_spend=ui._toggle(self.hotel_flags,self.hotel_energy,"补周分时花体力领取启示")
        self.keep_hotel=ui._toggle(self.hotel_flags,self.hotel_continue,"优先继续本账号未结束的旅馆对局")
        self.hotel_tip=ui._note(self.hotel_flags,"")
        self.travel_line=row=ui._row(options)
        for var,other,text in ((self.boost,self.drain,"活跃不足 100 时补活跃"),
                               (self.drain,self.boost,"清空行程")):
            item=ui._toggle(row,var,text)
            item.configure(command=lambda a=var,z=other:z.set(False) if a.get() else None)
            item.pack(side="left",padx=(0,10))
        self.travel_hint=ui._note(options,"")
        line=ui._row(options)
        self.lasting=ui._toggle(line,self.long_mode,"长期运行")
        self.lasting.configure(command=self.change_schedule)
        self.lasting.pack(side="left")
        self.next_run=fit_wrap(label(line,"",9,theme.SLATE,wraplength=255))
        self.next_run.pack(side="left",padx=6,fill="x",expand=True)
        self.stuck_choice=fit_wrap(ui._toggle(options,self.finish_stuck,"关窗 2 分钟仍未退出，核账后结束原游戏进程"),inset=30)
        self.stuck_choice.configure(justify="left")
        self.long_changed()
        free=ui._card(page,"免费领取")
        # 旧命令行入口定位到合并后的免费领取外卡，不触发执行。
        ui.module_anchors["daily_rewards"]=free.master
        free.configure(pady=10)
        switches=ui._row(free)
        self.free_buttons=[]
        for key,name in FREE.items():
            self.free_buttons.append(ui._toggle(switches,self.picks[key],name))
        self.switch_columns=None
        self._fit_switches()
        switches.bind("<Configure>",self._fit_switches)
        monthly_toggle=ui._toggle(free,ui.auto_monthly,"月卡已生效时，领取当日奖励")
        monthly_toggle.configure(command=ui.save_monthly_choice)
        monthly_toggle.pack(fill="x")

    def waiting(self):
        """返回本机或当前分身已确认的等待状态，绝不在主端创建第二份唤醒计划。"""
        ui=self.owner
        return bool(ui.waiting or ui.desk.background and ui.desk.host.waiting)

    def change_schedule(self):
        """只有用户主动取消勾选才撤销等待。接收回执、刷新、收尾均不能触发停止指令。"""
        if not self.long_mode.get() and self.waiting() and not self.owner.busy:
            if self.owner.desk.background:
                self.owner.stop_all()
            else:
                self.owner.cancel()
        self.long_changed()

    def long_changed(self):
        """只更新等待说明和附属选项。重新勾选仍须确认今日计划才会运行。"""
        if self.long_mode.get():
            self.stuck_choice.pack(fill="x",padx=(24,0),pady=(1,2))
        else:
            self.finish_stuck.set(False)
            self.stuck_choice.pack_forget()
        if not self.waiting():
            set_text(self.next_run,"完成后关游戏，体力够了或次日 04:00 再开" if self.long_mode.get()
                     else "仅运行本次计划")

    def _fit_switches(self,event=None):
        """免费项目在小窗分两行，不让后两项被截掉。"""
        columns=2 if event and event.width<515 else 4
        if self.switch_columns==columns:
            return
        self.switch_columns=columns
        for i,button in enumerate(self.free_buttons):
            button.grid(row=i//columns,column=i%columns,padx=(0,12),sticky="w")

    def _bind_first_paint(self,page):
        """首页首次显示时合并补绘主窗可见的文字和进度条，包含右栏步骤。"""
        ui=self.owner

        def expose(parent,left,top,right,bottom):
            # 两个滚动区都可能有已映射但处于视口外的控件，逐层传递可见矩形。
            for item in parent.children.values():
                target=isinstance(item,(tk.Label,ttk.Label)) or item in self._track_columns
                if not target and (not item.children or isinstance(item,tk.Toplevel)):
                    continue
                if not item.winfo_ismapped():
                    continue
                x,y=item.winfo_x(),item.winfo_y()
                x1,y1=max(0,left-x),max(0,top-y)
                x2,y2=min(item.winfo_width(),right-x),min(item.winfo_height(),bottom-y)
                if x2<=x1 or y2<=y1:
                    continue
                if target:
                    item.event_generate("<Expose>",x=x1,y=y1,width=x2-x1,height=y2-y1,count=0,when="tail")
                else:
                    expose(item,x1,y1,x2,y2)

        def paint():
            if ui.closing or ui.current_page!="today" or not page.winfo_viewable():
                return
            # 隐窗排版时轨道可能只有一个像素，尚未建立图元。已建轨道仍按原缓存增量更新。
            if self._tracks_dirty or len(self._track_items)!=len(self.tracks):
                self.paint_readings()
            # 文本和图元已提交不代表已显示。只请求 Tk 按当前控件内容补绘，不重写读数或触发布局。
            expose(ui.root,0,0,ui.root.winfo_width(),ui.root.winfo_height())
            page.unbind("<Visibility>",binding)

        def visible(_event):
            # 正文和右栏各有一套画布布局。让这一轮空闲排版结束，再按最终尺寸取交集。
            ui._schedule("today_first_paint",None,lambda:ui._schedule("today_first_paint",0,paint))

        # 主窗隐藏时子控件也可能已映射，等整条父窗口链可见后再排入空闲队列。
        binding=page.bind("<Visibility>",visible,add="+")

    def _fit_overview(self,event):
        """宽窗给插图留 166 像素和 10 像素间距。窄窗先收图，再缩短更新按钮。"""
        visible=event.width>=662
        short=event.width<512 or visible and event.width<710
        if short!=self.short_actions:
            self.short_actions=short
            self.energy_button.configure(text=" 体力" if short else " 更新体力")
            self.travel_button.configure(text=" 行程" if short else " 更新行程")
        if visible==self.art_visible:
            return
        self.art_visible=visible
        if visible:
            if self.city_art is None:
                self.city_art=theme.skyline(self.city_view)
                self.city_view.configure(image=self.city_art)
            self.city_view.pack(side="right",padx=(10,0),before=self.overview)
        else:
            self.city_view.pack_forget()

    def _fit_budget(self,event=None):
        """两项体力输入约 235 像素，用药组展开约 345 像素，留出标签和缩放余量。"""
        if event is not None:
            narrow=event.width<630
            if self.budget_narrow==narrow or event.width<=1:
                return
            self.budget_narrow=narrow
        if self.rows:
            narrow=self.budget_narrow
            self.refill_line.grid(row=1 if narrow else 0,column=0 if narrow else 2,
                                  columnspan=2 if narrow else 1,sticky="w",pady=(5 if narrow else 0,0))
        elif self.refill_line.winfo_manager():
            self.refill_line.grid_remove()

    def _fit_picker(self,event=None):
        """依据实际宽度折行，控件只重新布局，不重建变量或触发任何收费选择。"""
        # 右侧为难度、次数、预计消耗和加入按钮，给副本及启示名称留出可读空间。
        narrow=bool(event and event.width<675)
        if narrow==self.picker_narrow:
            return
        self.picker_narrow=narrow
        self.picker.columnconfigure(0,weight=0 if narrow else 1)
        self.picker.columnconfigure(2,weight=1 if narrow else 0)
        self.target_control.grid(row=0,column=0,columnspan=3 if narrow else 1,sticky="ew")
        self.tier_control.grid(row=0,column=3 if narrow else 1,columnspan=3 if narrow else 1,sticky="e",padx=(7,0))
        row=1 if narrow else 0
        pad=(6 if narrow else 0,0)
        self.count_label.grid(row=row,column=0 if narrow else 2,sticky="w",padx=(0 if narrow else 9,4),pady=pad)
        self.count_control.grid(row=row,column=1 if narrow else 3,sticky="w",pady=pad)
        self.count_estimate.grid(row=row,column=2 if narrow else 4,sticky="w",padx=(7,0),pady=pad)
        self.add_button.grid(row=row,column=3 if narrow else 5,columnspan=3 if narrow else 1,
                             sticky="e",padx=(6,0),pady=pad)


    def _rail(self):
        """把四步顺序和一键启动放在固定右栏，不随列表滚动或被旧的手动任务入口覆盖。"""
        ui=self.owner
        self.workflow=tk.Frame(ui.rail,bg=PAPER)
        self.marks=[]
        self._rail_compact=None
        self._second_phase=PHASES[1]
        for i,title in enumerate(PHASES):
            row=tk.Frame(self.workflow,bg=PAPER)
            bubble=label(row,f"{i+1:02d}",9,theme.SLATE,True,pady=3,padx=5,bd=0,width=2)
            bubble.configure(bg=theme.QUIET,anchor="center")
            bubble.pack(side="left",padx=(0,9))
            line=label(row,title,10,INK,bd=0)
            line.pack(side="left",fill="x",expand=True)
            self.marks.append((bubble,line))
        self.launch=ui._btn(ui.foot," 运行今日计划",self.begin,style="Primary",symbol="play")
        self.fit_rail(ui.compact)

    def fit_rail(self,compact):
        """低于常规高度时减少步骤上下留白，确保运行按钮和 F9 始终可见。"""
        compact=bool(compact)
        if compact==self._rail_compact:
            return
        self._rail_compact=compact
        # 短窗横放四步，给停止、告警和日志留空间。复用同一组标记，切换高度不改进度。
        for i,(bubble,line) in enumerate(self.marks):
            self.workflow.columnconfigure(i,weight=1 if compact or not i else 0)
            bubble.master.grid(row=0 if compact else i,column=i if compact else 0,
                               sticky="ew",pady=1 if compact else 4)
            bubble.configure(pady=1 if compact else 3,padx=3 if compact else 5,width=1 if compact else 2)
            bubble.pack_configure(padx=(0,3 if compact else 9))
            if i!=1:
                line.configure(text=_SHORT_PHASES[i] if compact else PHASES[i])
        self._set_second_phase(self._second_phase)
        self._paint_steps()
        self.owner.rail.configure(pady=8 if compact else 15)
        self.launch.configure(padding=(6,8) if compact else (8,11))

    def _set_second_phase(self,title):
        """只有首页草稿按勾选说明副本种类，实际运行仍以任务线程的阶段为准。"""
        self._second_phase=title
        if self._rail_compact:
            title={"跳过副本":"跳过","执行周本安排":"周本","旅馆每周报酬":"旅馆",
                   "先打周本，再按表执行":"周本"}.get(title,_SHORT_PHASES[1])
        set_text(self.marks[1][1],title)

    def show_item(self,value):
        """校验并显示联动任务的实际项目。返回是否可展示，缺一条读数只撤下项目名，不中止任务。"""
        from modules.management.daily_plan import sequence
        ui=self.owner
        if not ui.busy or ui.active!="sequence":
            return False
        try:
            self.live_item=sequence.item_caption(value)
        except (ValueError,KeyError,TypeError) as error:
            self.live_item=None
            # 主端由 desk_host 按本次派发去重，工作端即使暂未连接主端，也要记录本地展示失败。
            if ui.desk.executor is not None:
                ui.ui_fault("联动项目显示",error,"当前项目名称未核实，继续等待本轮实际回执。")
        self._live_rail()
        return self.live_item is not None

    def _summary(self,text,color=DIM):
        """分身进度、选项和计划共用一个标签，内容和颜色没变时不触发重排。"""
        item=self.owner.summary
        if item.cget("text")!=text or str(item.cget("fg"))!=color:
            item.configure(text=text,fg=color)

    def _live_rail(self):
        """两端运行中共用只读进度区，未提交的草稿不能充当本次执行项目或费用说明。"""
        ui=self.owner
        remote=ui.desk.background or ui.desk.executor is not None
        live=ui.busy or ui.desk.executor is not None and ui.desk.worker is not None
        if ui.current_page=="today" and not self.rows:
            set_text(self.empty_title," 本页为下次计划" if live else " 尚未添加目标")
            set_text(self.empty_note,"本轮进度见右侧" if live else "先选副本或启示，再选挑战次数")
        if not live:
            return False
        # 只收起待发按钮与本地预计顺序。停止、查看分身、计时和运行记录保持在原来的位置。
        daily=ui.busy and ui.active=="daily_plan"
        self._rail_controls("progress" if daily and not remote else "info")
        set_text(ui.rail_title,"分身进度" if remote else "执行进度")
        if ui.busy and ui.active=="sequence" and self.live_item:
            heading,note=self.live_item
        elif ui.busy and ui.active in ("vine","vine_reward") and ui._vine_display:
            entry,note=ui._vine_display
            heading="红藤秘弈 · "+entry
        elif ui.busy and ui.active=="rotation":
            heading="多账号轮换"
            note=ui.rotation_progress
        elif daily:
            self._set_second_phase(PHASES[1])
            heading="今日计划"
            note=PHASES[self.phase-1] if 1<=self.phase<=len(PHASES) else "按已确认的计划执行"
        elif not ui.busy or (ui.active or "").startswith("desk_"):
            # 启动或核实期间只显示本次操作，不能把之前一轮的副本标题留在新请求上。
            heading={"desk_panel":"打开启动器","desk_inspect":"核对游戏窗口","desk_close":"关闭分身游戏",
                     "desk_tools":"同步小工具","desk_version":"核对游戏版本","desk_approve":"确认游戏版本"}.get(
                         ui.active if ui.busy else None,"核实游戏")
            note="本次操作由分身独立完成。"
        else:
            from modules.management.orchestration import run_history
            heading=run_history.task_name(ui.active) or "当前任务"
            note="按本轮确认的设置执行。"
        set_text(ui.queue_summary,heading)
        self._summary(note,TEAL if self.live_item and ui.active=="sequence" else DIM)
        return True

    def _rail_controls(self,mode):
        """只切换确实变动的按钮，不触碰急停、运行记录和松键告警。"""
        ui=self.owner
        for control,needed in ((self.launch,"today"),(self.workflow,"today"),
                               (ui.run_button,"queue"),(ui.reset_button,"queue")):
            shown=bool(control.winfo_manager())
            if mode!=needed and not (mode=="progress" and control is self.workflow):
                if shown:
                    control.pack_forget()
            elif not shown:
                if control is self.workflow:
                    control.pack(fill="x",before=ui.queue_summary,pady=(0,4))
                elif control is ui.reset_button:
                    control.pack(side="right")
                else:
                    control.pack(side="left",expand=True,fill="x",before=ui.stop_button)

    def _week_text(self):
        """共用次数变量，只读显示。周本页自己的下拉框与合计由主窗口同步。"""
        return "  ·  ".join(f"{name} ×{count}" for name,var in self.owner.case_counts.items()
                           if (count:=var.get())!="0") or "尚未安排次数"

    def _plan_controls(self):
        """同步本页的勾选说明和行操作状态，不遍历其他页面。"""
        ui=self.owner
        # 已生效的计划不接受静默改权。取消长期等待即可重新勾选并确认。
        if self.waiting():
            self.stuck_choice.configure(state="disabled")
        set_text(self.week_choice,self._week_text() if ui.prioritize.get() else "两关每周共享 3 次")
        self._hotel_options()
        set_text(self.travel_hint,"优先高效关卡，不足一局的行程会保留。" if self.drain.get() else
                 "咖啡第 1、3 关各一次，每天最多使用 10 点行程。" if self.boost.get() else "保留所有行程。")
        state="normal" if self.rows and self.unlocked() else "disabled"
        for button in self.edit_buttons:
            if str(button.cget("state"))!=state:
                button.configure(state=state)

    def paint_rail(self):
        """先看已发任务和待续队列，再按当前页面显示计划或使用说明。"""
        ui=self.owner
        page=ui.current_page
        if self.plans.pending and self.unlocked():
            self.plans.follow()
        if page=="cases":
            self.paint_case()
        elif page=="today" and not self.loading:
            if self._tracks_dirty:
                self.paint_readings()
            self._plan_controls()
        if self._live_rail():
            return
        # 独立玩法和设置页不承接旧队列的启动按钮。只有已确认、仍待继续的队列才需要保留入口。
        if not ui.pending and (page in _PAGE_NOTES or page in ("cases","repeat","tools")):
            self._rail_controls("info")
            set_text(ui.rail_title,ui.titles[page])
            if page=="cases":
                heading=self._week_text()
                note=("已加入今日计划" if ui.prioritize.get() else "未加入今日计划")+f"。两关每周共享 3 次，每次领取用 {ec.CASE_COST} 点体力。"
            elif page=="repeat":
                heading=ui.repeat_var.get()
                note="已开启自动用药，只用超过保留量的库存。" if ui.take_medicine.get() else "体力低于设定值时停止，不使用体力药。"
            elif page=="tools":
                heading="运行设置"
                note="分身获焦后按 F9，或点「停止分身」。" if ui.desk.background else "按 F9 停止当前任务和等待。"
            else:
                heading,note=_PAGE_NOTES[page]
            set_text(ui.queue_summary,heading)
            self._summary(note)
            return
        today=page=="today" and not ui.pending
        set_text(ui.rail_title,"执行顺序" if today else "本次任务")
        self._rail_controls("today" if today else "queue")
        if today and not self.loading:
            self._paint_today()

    @staticmethod
    def _row_group(rows):
        """右栏和确认框使用相同的分类，不把旅馆启示算作普通副本。"""
        hotel_count=sum(bool(row.hotel) for row in rows)
        if not hotel_count:
            return "普通副本"
        return "旅馆启示" if hotel_count==len(rows) else "副本与启示"

    def _paint_today(self,plan=None,error=None):
        """右栏和预算共用本次绘制的方案，确认运行时仍从当前控件重新取值。"""
        ui=self.owner
        if ui.busy:
            return
        if self.scope.get()=="全部参与轮换":
            self._set_second_phase("各号按保存的计划挑战")
            set_text(ui.queue_summary,"多账号轮换 · 各执行一次")
            self._summary("只用各账号已保存的安排。\n在「账号管理」勾选和排序。",DIM)
            self.launch.configure(text=" 轮换运行全部",state="normal" if self.unlocked() and not self.waiting() else "disabled")
            return
        if plan is None and error is None:
            try:
                plan=self.snapshot()
            except ValueError as exc:
                error=str(exc)
        # 切页和编辑回调共用已有快照。只给原样保留的已完成计划显示勾，改回旧值也不恢复。
        if self.phase and (self.phase!=len(PHASES)+1 or self._phase_plan is None
                           or self.expected is not None or self._phase_plan!=plan):
            self.progress(0)
        if plan is None:
            self._set_second_phase(PHASES[1])
            set_text(ui.queue_summary,"请检查副本与体力安排")
            self._summary(error,RED)
            self.launch.configure(state="disabled")
            return
        weekly=sum(c.runs for c in plan.cases)
        maximum=plan.spend_limit+ec.CASE_COST*weekly
        stages=[]
        if weekly:
            stages.append(f"周本 {weekly} 次")
        # 旅馆启示和普通副本共用体力队列，周报独立。分类只用于汇总，实际顺序按表格。
        if plan.rows:
            group=self._row_group(plan.rows)
            stages.append(f"{group} {len(plan.rows)} 项")
        if plan.hotel_weekly:
            stages.append("旅馆每周报酬")
        set_text(ui.queue_summary,"  ·  ".join(stages) or "日常领取")
        if weekly:
            phase="先打周本，再按表执行" if plan.rows else "执行周本安排"
        elif plan.rows:
            phase="按表挑战"
        else:
            phase="旅馆每周报酬" if plan.hotel_weekly else "跳过副本"
        self._set_second_phase(phase)
        cost=maximum>0 or plan.travel!="off"
        blocked=bool(cost and ui.privacy.saved and ui.privacy.saved.block_costs)
        detail=f"最多 {maximum} 体力" if maximum else "不消耗体力"
        if plan.stabilizers:
            detail+=f"  ·  最多 {plan.stabilizers} 瓶体力药"
        detail+={"boost":"  ·  补活跃最多 10 行程","drain":"  ·  清空行程","off":"  ·  保留行程"}[plan.travel]
        if blocked:
            detail+="\n资源保护已开，请调整计划或安全设置。"
        self.launch.configure(text=" 更新长期计划" if self.waiting() else " 运行今日计划",
                              state="normal" if not blocked and self.unlocked() else "disabled")
        self._summary(detail,RED if blocked else DIM)

    def new_run(self,daily):
        """切换任务时同时刷新步骤数字和颜色，避免更新行程后仍显示上轮足迹。"""
        self.live_item=None
        self._phase_plan=None
        number=1 if daily else 0
        if self.phase!=number:
            self.phase=number
            self._paint_steps()

    def progress(self,number):
        """用任务线程给出的阶段编号更新当前项，数字 5 仅表示四步处理结束。"""
        if not number:
            self._phase_plan=None
        self.phase=number
        # 分身主界面重开时，阶段回执可能比计划名晚到一帧。只重绘显示，绝不触发启动。
        if self.owner.busy and self.owner.active=="daily_plan":
            self._live_rail()
        self._paint_steps()

    def _paint_steps(self):
        """短窗与常规窗共用同一阶段回执。"""
        number=self.phase
        for i,(marker,title) in enumerate(self.marks,1):
            done=i<number
            current=number==i
            index=str(i) if self._rail_compact else f"{i:02d}"
            marker.configure(text="✓" if done else index,bg=TEAL if current else theme.MINT if done else theme.QUIET,
                             fg=PAPER if current else theme.GREEN if done else theme.SLATE)
            title.configure(fg=TEAL if current else DIM if done else INK,
                            font=(FONT,-13 if self._rail_compact else -14,"bold" if current else "normal"))


    def unlocked(self):
        """只在没有运行、待处理任务或额外工具占用时允许编辑和发起计划。"""
        return not (self.owner.busy or self.owner.pending or self.owner.closing or self.owner.desk.occupied)

    def _change_medicine(self,*_):
        """按需随本次挑战量计算。输入途中允许空值，确认时统一校验。"""
        choice=self.bottle_limit.get().strip() if self.auto_refill.get() else "0"
        if choice!=self.stabilizers.get():
            self.stabilizers.set(choice)

    def _medicine_state(self,*_):
        enabled=self.stabilizers.get()!="0"
        if enabled!=self.auto_refill.get():
            self.auto_refill.set(enabled)
        if enabled:
            set_text(self.refill_note,"只用库存" if self.stabilizers.get()=="按需" else "瓶以内，不购买")
            if not self.refill_detail.winfo_manager():
                self.refill_detail.pack(side="left",padx=(10,0))
        else:
            self.refill_detail.pack_forget()
            if self.bottle_limit.get()!="按需":
                self.bottle_limit.set("按需")

    def _hotel_options(self):
        """周分和领取权限独立。没勾补分时隐藏这一项，单独安排启示仍在队列中运行。"""
        weekly=self.hotel_weekly.get()
        active=weekly or any(row.hotel for row in self.rows)
        if not weekly and self.hotel_energy.get():
            self.hotel_energy.set(False)
        if not active and self.hotel_continue.get():
            self.hotel_continue.set(False)
        if not active and self.hotel_lead.get()!=KEEP_LEAD:
            self.hotel_lead.set(KEEP_LEAD)
        if active and not self.hotel_flags.winfo_manager():
            self.hotel_flags.pack(fill="x",before=self.travel_line,padx=(17,0),pady=(0,3))
        elif not active and self.hotel_flags.winfo_manager():
            self.hotel_flags.pack_forget()
        if active:
            if not self.keep_hotel.winfo_manager():
                self.keep_hotel.pack(anchor="w",before=self.hotel_tip)
            if weekly and not self.weekly_spend.winfo_manager():
                self.weekly_spend.pack(anchor="w",before=self.keep_hotel)
            elif not weekly and self.weekly_spend.winfo_manager():
                self.weekly_spend.pack_forget()
            set_text(self.hotel_tip,("补分时只用分配和保留之外的体力领启示，不为补分用药。" if self.hotel_energy.get()
                     else "补到 3000 分并领免费周奖。补分不消耗体力。" if weekly
                     else "按上方分配的体力刷取所选启示，不额外补周分。"))
        rec=self.hotel_record
        valid=bool(rec and self.profile.get()==ec.AUTO and rec[0] in (self.live_key,self.current_key)
                   and (not self.live_key or rec[0]==self.live_key) and ec.week(rec[1])==ec.week(int(time.time())))
        source="本周本地记录 " if self.live_key else "所选账号 · 本周 " if self.switch_account else "上次账号 · 本周 "
        caption=(source+f"{rec[2]}/3000"+("  已满" if rec[2]==3000 else "")
                 if valid else "本周暂无记录" if self.profile.get()==ec.AUTO else "需识别账号")
        set_text(self.hotel_score,caption)
        color=theme.GREEN if valid and self.live_key and rec[2]==3000 else DIM
        if str(self.hotel_score.cget("fg"))!=color:
            self.hotel_score.configure(fg=color)
        state="normal" if valid and self.unlocked() and not self.waiting() and not self.owner.offline else "disabled"
        if str(self.clear_hotel.cget("state"))!=state:
            self.clear_hotel.configure(state=state)

    def _clear_hotel_week(self):
        """只清这个账号当前周的显示标记，游戏内进度和领取记录不变。"""
        rec=self.hotel_record
        if (not rec or self.owner.offline or self.waiting() or not self.unlocked() or
                self.profile.get()!=ec.AUTO or rec[0]!=(self.live_key or self.current_key)):
            return
        try:
            cleared=weekly_plan.clear_hotel_week(rec[0],rec[1],expected=rec[2])
        except (ValueError,OSError,sqlite3.Error,RuntimeError) as error:
            self.owner.ui_fault("清空旅馆本周记录",error,"未能清空记录，已保留原数据。")
        else:
            self.owner.log("已清空这个账号本周的旅馆标记，下次按游戏进度核实。" if cleared else
                           "旅馆记录已变化，保留最新进度。",local_only=True)
        self.read_local()
        self._hotel_options()

    def target_hint(self,*_):
        """换项目才重排选项。次数改变只刷新本行的本地估算。"""
        target=self.target.get()
        if target not in dp.PLAN_OPTIONS:
            return
        name=dp.PLAN_STAGES[dp.PLAN_OPTIONS.index(target)]
        pair=dp.HOTEL_TARGETS.get(name)
        if self._picker_target!=target:
            self._picker_target=target
            if pair:
                family,book=pair
                books=tuple(s for s in dp.POOLS[family] if s!=book)
                self.book_box.configure(values=books)
                self.other_book.set("")
                if not self.book_line.winfo_manager():
                    self.book_line.pack(fill="x",before=self.hint,pady=(4,1))
                levels=tuple(f"第 {n} 层" for n in dp.hotel_levels(family))
            else:
                self.book_line.pack_forget()
                self.other_book.set("")
                levels=tiers.CHOICES
            self.tier_control.configure(values=levels)
            if self.tier.get() not in levels:
                self.tier.set(levels[0])
            self._challenge_cost=dp.HOTEL_COST if pair else dp.COST
            choices=dp.CHALLENGE_CHOICES[self._challenge_cost]
            self.count_control.configure(values=choices)
            text="  /  ".join(gear.DROPS.get(name,()))
            note=f"次数可直接输入，单倍 {self._challenge_cost} 体力，双倍计 2 次。"
            note+="再选一本同主题启示" if pair else "旅馆启示在列表下方"
            set_text(self.hint,(text+"   ·   " if text else "")+note)
        self._show_challenge_cost()

    def _show_challenge_cost(self,*_):
        """只刷新次数旁的文字，不重复查找副本和书目。"""
        set_text(self.count_estimate,dp.challenge_estimate(self.count.get(),self._challenge_cost))

    @staticmethod
    def number(var,title):
        """解析界面上的精力整数。禁止空值、负数、浮点和隐藏字符。"""
        word=var.get().strip()
        if not word.isascii() or not word.isdecimal() or len(word)>3 or int(word)>240:
            raise ValueError(title+"请填写 0 至 240 的整数")
        return int(word)

    def snapshot(self,rows=None):
        """取不可变副本与四个开关，空队列必定为免费计划，不继承上次的金额。"""
        source=tuple(self.rows if rows is None else rows)
        cases=self.owner.planned_cases()
        weekly=self.hotel_weekly.get()
        spend=weekly and self.hotel_energy.get()
        # 仅免费周报时，未编辑完的保留值不影响执行。
        try:
            reserve=self.number(self.reserve,"保留体力")
        except ValueError:
            if source or cases or spend:
                raise
            reserve=0
        # 固定次数直接决定总额。「用剩余」或周分额外领取才需要另选总预算。
        fixed=sum((r.runs or r.unit)*dp.COST for r in source)
        dynamic=spend or bool(source and source[-1].runs is None)
        cap=fixed
        if dynamic:
            word=self.cap.get().strip()
            if word in ("","自动"):
                cap=max(ec.MAX_ENERGY,fixed)
                if source and source[-1].runs is None and fixed+reserve>ec.MAX_ENERGY:
                    cap=fixed-source[-1].unit*dp.COST+ec.MAX_ENERGY-reserve
            elif word.isdecimal():
                cap=int(word)
            else:
                raise ValueError("本轮预算请填自动或非负整数")
        bottles=0
        if source and self.auto_refill.get():
            limit=self.bottle_limit.get().strip()
            if limit=="按需":
                from modules.dungeon.repeat.refill import GAIN
                target=fixed+reserve
                if source[-1].runs is None:
                    # 用剩余沿用原来的一管口径，不为了填满尾行额外用药。
                    target=max(target-source[-1].unit*dp.COST,min(cap,ec.MAX_ENERGY))
                bottles=(target+GAIN-1)//GAIN
            elif limit.isdecimal() and int(limit)>0:
                bottles=int(limit)
            else:
                raise ValueError("用药请选择按需或填写正整数瓶数")
        mode="drain" if self.drain.get() else "boost" if self.boost.get() else "off"
        has_hotel=weekly or any(r.hotel for r in source)
        return dp.Plan(source,reserve,cap,stabilizers=bottles,travel=mode,cases=cases,
                       hotel_weekly=weekly,hotel_energy=spend,
                       hotel_continue=self.hotel_continue.get() and has_hotel,
                       hotel_lead=self.hotel_lead.get() if has_hotel else KEEP_LEAD,
                       **{k:v.get() for k,v in self.picks.items()})

    def row(self):
        """按选定的副本和阶数，将填写的单倍挑战次数折算成体力。"""
        target=dp.PLAN_STAGES[dp.PLAN_OPTIONS.index(self.target.get())]
        pair=dp.HOTEL_TARGETS.get(target)
        tier=(int(self.tier.get().split()[1]) if pair else tiers.CHOICES.index(self.tier.get()))
        cost=dp.HOTEL_COST if pair else dp.COST
        return dp.Row.from_energy(target,tier,dp.challenge_energy(self.count.get(),cost),
                                  self.other_book.get() if pair else "")

    def alert(self,text=""):
        """将编辑错误放到对应卡片内，不弹出遮挡操作的对话框。"""
        if text:
            self.notice.configure(text=text)
            self.notice.pack(fill="x",pady=(1,4))
        else:
            self.notice.pack_forget()

    def toggle_edits(self):
        """切换行操作区，不选择或改写计划。新一行插在预算和提示之前。"""
        if self.edits.winfo_manager() or not self.rows:
            self.edits.pack_forget()
            self.edit_toggle.configure(text="调整顺序与内容  ▾")
            return
        self.edits.pack(fill="x",pady=(0,4),after=self.edit_toggle.master)
        self.edit_toggle.configure(text="收起编辑  ▴")

    def draw(self,index=None):
        """行号固定，按不可变的 Row 比对差异。移动只改值，删除只撤掉多出的尾行。"""
        prior=self._display_rows
        before=prior or ()
        current=tuple(self.rows)
        size=len(current)
        if not current:
            if self.stabilizers.get()!="0":
                self.stabilizers.set("0")
            if prior is None or before:
                self.table.pack_forget()
                self.empty.pack(fill="x")
                self.toggle_edits()
                self.edit_toggle.pack_forget()
        elif not before:
            self.empty.pack_forget()
            self.table.pack(side="left",fill="x",expand=True)
            self.edit_toggle.pack(side="left",before=self.plans.badge)
        if size<len(before):
            self.table.delete(*(str(i) for i in range(size,len(before))))
        for i,row in enumerate(current):
            if i<len(before) and before[i]==row:
                continue
            values=(i+1,row.display_name,row.difficulty,row.challenges or dp.REMAINDER,
                    f"{row.amount} 点" if row.amount is not None else "按余量")
            if i<len(before):
                self.table.item(str(i),values=values)
            else:
                self.table.insert("","end",iid=str(i),values=values,tags=("even",) if i%2 else ())
        if prior is None or size!=len(before):
            self.table.configure(height=min(5,max(1,size)))
            if size>5 and len(before)<=5:
                self.vbar.pack(side="right",fill="y")
            elif size<=5<len(before):
                self.vbar.pack_forget()
        self._display_rows=current
        # 成功编辑后回到当前计划的布局。异常额度仍可修改，避免因隐藏输入框而无法加入第一行。
        self.adjusting_budget=False
        if current and index is not None:
            self.select(max(0,min(index,size-1)))
        self.update()

    def select(self,index):
        """以当前列表下标定位并滚动到目标行，编辑另需点击替换。"""
        if 0<=index<len(self.rows):
            name=str(index)
            self.table.selection_set(name)
            self.table.focus(name)
            self.table.see(name)
            self.copy_selected()

    def selected(self):
        """取得选中的有效行。无行时提示用户，不默认移除第一行。"""
        selected=self.table.selection()
        if not selected or not selected[0].isdecimal():
            raise ValueError("请先在列表中选一行")
        return int(selected[0])

    def copy_selected(self,event=None):
        """选中时将原选择带回编辑区，尚未替换计划。"""
        if not self.unlocked():
            return
        try:
            row=self.rows[self.selected()]
        except ValueError:
            return
        for variable,value in ((self.target,dp.PLAN_OPTIONS[dp.PLAN_STAGES.index(row.stage)]),
                               (self.tier,row.difficulty),(self.count,str(row.challenges or dp.REMAINDER)),
                               (self.other_book,row.other_book)):
            if variable.get()!=value:
                variable.set(value)

    def edit(self,action,amount=0):
        """先处理副本列表的独立副本。校验通过后才更新显示，不改变已冻结的运行快照。"""
        if not self.unlocked():
            return
        rows=self.rows.copy()
        try:
            if action=="add":
                index=len(rows)
                rows.append(self.row())
            else:
                index=self.selected()
                if action=="move":
                    dest=index+amount
                    if not 0<=dest<len(rows):
                        return
                    rows[index],rows[dest]=rows[dest],rows[index]
                    index=dest
                elif action=="replace":
                    rows[index]=self.row()
                elif action=="remove":
                    rows.pop(index)
                else:
                    raise ValueError("未识别的计划操作")
            # 允许删行修复一个因临时修改保留量而不可执行的计划，执行前仍会完整核对。
            if action!="remove":
                self.snapshot(rows)
        except ValueError as exc:
            # 首行未加入时也显示相关设置，方便原位修改。
            if action=="add" and not self.rows:
                self.adjusting_budget=True
                self.update()
            self.alert(str(exc))
            return
        self.plans.edited()
        self.rows=rows
        self.alert()
        self.draw(index)

    def add(self):
        """把当前选择加到队尾，重复目标或无效额度有明确提示。"""
        self.edit("add")

    def update_selected(self):
        """用当前编辑区完整替换选中行，原有优先级不变。"""
        self.edit("replace")

    def move(self,amount):
        """上移或下移一个位置，最后的剩余额度不能移动到固定次数之前。"""
        self.edit("move",amount)

    def remove(self):
        """从当前草稿移除选中行，不写入已保存的方案。"""
        self.edit("remove")

    def _queue_preview(self,*_):
        """同一轮事件中的互斥勾选、周本调次等只刷新一次，关窗时由主窗口撤销。"""
        if not self.loading and not self.owner.closing:
            if _:  # Tk 写入跟踪有变量参数。倒计时引发的无参刷新不取消待补读的计划。
                self.plans.edited()
            self.owner._schedule(_PREVIEW,0,self.update)

    def update(self,*_):
        """只更新本地预算和当前可见的计划右栏。启动、保存与确认均独立取最新快照。"""
        ui=self.owner
        if self.loading or ui.closing:
            return
        # 显式编辑已立即刷新，撤销先前 trace 排入的同一轮预览。
        token=ui.timers.pop(_PREVIEW,None)
        if token is not None:
            ui.root.after_cancel(token)
        # 初始保留 30 点，旧空计划也可能保留 0 点。两种常用空态都不必露出普通本设置。
        weekly=self.owner.prioritize.get()
        ordinary=bool(self.rows or self.adjusting_budget or self.hotel_energy.get())
        if ordinary or weekly or self.reserve.get() not in ("0","30"):
            if not self.budget.winfo_manager():
                self.budget.pack(fill="x")
        elif self.budget.winfo_manager():
            self.budget.pack_forget()
        if bool(self.rows)!=bool(self.refill_line.winfo_manager()):
            self._fit_budget()
        if self.hotel_energy.get() or self.rows and self.rows[-1].runs is None:
            if not self.ordinary_fields.winfo_manager():
                self.ordinary_fields.grid(row=0,column=1,sticky="w")
        elif self.ordinary_fields.winfo_manager():
            self.ordinary_fields.grid_remove()
        if ui.current_page=="today":
            self._plan_controls()
        plan=error=None
        try:
            plan=self.snapshot()
            value=self.display_amount
            if plan.cases:
                # 与 weekly_plan.run 一致，每次开战都必须能支付 60 点且不动保留的体力。
                text=f"周本每次用 {ec.CASE_COST} 点，体力达到 {plan.reserve+ec.CASE_COST} 点才开战。"
                if plan.rows:
                    text+=f"表内各项合计最多用 {plan.maximum} 点。"
            elif not plan.rows:
                text=f"补分时领取启示最多用 {plan.spend_limit} 点体力。" if plan.spend_limit else "按勾选执行，不额外分配体力。"
            elif value is None:
                text=f"暂无可用的体力记录。运行时按游戏内实际体力分配，最多 {plan.spend_limit} 点。"
            else:
                # 只展示按现有记录和本轮授权估计的总量，不把药品折算写进真实余额。
                from modules.dungeon.repeat.refill import GAIN
                rows,count=plan.projection(value)
                balance=value+GAIN*count
                text=f"按记录预估 · 体力 {value} 点"
                if count:
                    text+=f" · 预计用药 {count} 瓶"
                text+=" · "+(plan.describe_rows(balance,rows) if rows else "暂不足以安排第一项")
                text+="。运行时按游戏内实际体力分配。"
            self.preview.configure(text=text,fg=theme.SLATE if plan.rows or plan.cases else DIM)
        except ValueError as exc:
            error=str(exc)
            self.preview.configure(text=error,fg=RED)
        self.plans.paint(plan)
        # 运行中的分身与待续队列拥有自己的右栏，预览不得把草稿显示成执行回执。
        if ui.current_page=="today" and not ui.pending and self.launch.winfo_manager():
            self._paint_today(plan,error)

    def load_plan(self,plan):
        """还原正式计划或本窗口未填完的输入。两者都不带本次用药许可。"""
        if not self.unlocked() or type(plan) not in (dp.Plan,Unfinished):
            return
        self.expected=None
        self.source_day=None
        self.loading=True
        try:
            self.stabilizers.set("0")
            if isinstance(plan,Unfinished):
                plan.restore(self)
            else:
                self._apply_saved(plan)
        finally:
            self.loading=False
        self.alert()
        self.draw(0)

    def _apply_saved(self,plan):
        """把已校验的日常方案一次性填入所有编辑控件。"""
        self.rows=list(plan.rows)
        self.reserve.set(str(plan.reserve))
        dynamic=plan.hotel_energy or bool(plan.rows and plan.rows[-1].runs is None)
        self.cap.set(str(plan.cap) if dynamic and plan.cap!=ec.MAX_ENERGY else "自动")
        self.hotel_weekly.set(plan.hotel_weekly)
        self.hotel_energy.set(plan.hotel_energy)
        self.hotel_continue.set(plan.hotel_continue)
        self.hotel_lead.set(plan.hotel_lead)
        self.boost.set(plan.travel=="boost")
        self.drain.set(plan.travel=="drain")
        for name,var in self.picks.items():
            var.set(getattr(plan,name))
        # 周本还由主窗口监听，成组选项一次提交，不展示中途清零的临时配置。
        with self.owner._group_choices():
            self.owner.prioritize.set(bool(plan.cases))
            entries={entry.name:entry for entry in plan.cases}
            for i,(name,var) in enumerate(self.owner.case_counts.items()):
                entry=entries.get(name)
                self.owner.case_tiers[name].set(tiers.title(entry.tier if entry else 0))
                var.set(str(entry.runs) if entry else ("3" if not entries and i==0 else "0"))

    def save(self):
        """保存到当前编辑角色，保留其他角色和升级前的公共配置。"""
        self.plans.save()

    def load(self):
        """主动丢弃此角色的临时编辑，取回本人保存的方案。"""
        if self.unlocked():
            if self.expected:
                self.plans.leave_remainder()
                self.plans.follow()
            else:
                self.plans.follow(reload=True)

    def select_mode(self):
        """首页直接选择记录方式。用户取消、任务占用或偏好冲突时不切换旧档案。"""
        panel=self.owner.privacy
        previous=panel.saved
        enabled=self.uid_enabled.get()
        self.uid_enabled.set(self.profile.get()==ec.AUTO)
        if self.owner.offline or not self.unlocked() or not panel.available():
            self.alert("请等本轮任务结束后再切换记录方式。")
            return
        if previous is None or panel.dirty():
            self.alert("请先在「安全与隐私」保存设置或重新读取。")
            return
        consent=self.owner.confirmation_scope()
        if not enabled and not messagebox.askokcancel("使用本机单号记录？",
                "只玩一个号时可关闭 UID 识别。前台和分身会共用一份独立记录，原来的分号记录保留。\n\n"
                "阿芙将无法发现换号，任务会在当前登录的账号上执行。换号前请重新勾选「识别 UID」。",
                parent=self.owner.root,default="cancel"):
            return
        # 确认框等待期间，另一桌面可能已发起任务或修改了记录方式。
        if not enabled and not self.owner.confirmation_current(consent):
            return
        if not self.unlocked() or not panel.available() or panel.saved!=previous or panel.dirty():
            self.alert("任务或记录已变化，请在空闲时重新选择。")
            return
        try:
            updated=safety.save_account_mode(previous,enabled)
        except (OSError,ValueError,RuntimeError) as error:
            self.owner.ui_fault("切换记录方式",error,"未能确认记录方式，请检查页面显示后再试。")
            panel.reload()
            self.alert("未能确认记录方式，请检查页面显示后再试。")
            return
        panel.display(updated)
        self.owner.log("已按 UID 分别记录。" if enabled else "已使用本机单号记录，换号前请开启 UID 识别。")

    def apply_mode(self,prefs):
        """仅响应已保存的设置。切换后清掉旧号的临时余项、实读归属和体力药额度。"""
        target=ec.mode(prefs)
        self.plans.ready=prefs is not None and not self.owner.offline
        self.uid_enabled.set(target==ec.AUTO)
        if prefs is None:
            self.sync(None)
            return
        if target!=self.profile.get():
            self.profile.set(target)
        elif not self.owner.offline:
            self.read_local()

    def change_profile(self,*_):
        """更换记录方式时清除上次回执。现有草稿只供编辑，运行前必须再次确认。"""
        self._cancel_local_read()
        self.switch_account=None
        default_rotation=self.profile.get()==ec.AUTO and getattr(self.owner,"_rotation_default",False)
        self.scope.set("全部参与轮换" if default_rotation else "当前账号")
        self.account_line.pack_forget()
        if self.stabilizers.get()!="0":
            self.stabilizers.set("0")
        self.clear_activity(redraw=False)
        self.live_key=None
        self.allow_cached=True
        self.current=None
        self.current_key=None
        self.source_day=None
        self.current_status=None
        self.recent=[]
        self.today={}
        self.cases={}
        self.travels={}
        self.remainders={}
        if self.expected is not None:
            # 切换账号时释放旧账号的余项，不把它变成另一个号的普通方案。
            self.plans.leave_remainder()
        if self.owner.offline:
            self.fill_accounts()
        else:
            self.read_local()
        # 切换记录方式只还原编辑区，不启动任务。
        self.update()


    def case_line(self,key):
        """按完整账号键返回本周上次选阶的关名、档位和剩余次数。过期或时间回退不显示。"""
        row=self.cases.get(key)
        now=int(time.time())
        if not row or row[0]>now or ec.week(row[0])!=ec.week(now):
            return ""
        stamp,name,tier,left=row
        return f"本周可收取 {left}/3 次  ·  {name} {tiers.title(tier)}  ·  {ec._date(stamp)} 实读"

    def case_block(self):
        """返回周本挑战的本地禁用原因。空串仅允许进入确认，实际扣费还须重新查号、次数和精力。"""
        if self.profile.get() not in ec.TRACKED:
            return "当前账号识别方式异常，请重开助手。"
        prefs=getattr(getattr(self.owner,"privacy",None),"saved",None)
        if prefs and prefs.block_costs:
            return "已开启资源保护，不能领取周本奖励。"
        return ""

    def paint_case(self):
        """按当前账号、周次和任务占用刷新按钮。本机历史不能替代游戏内识别。"""
        key=self.current_key
        line=self.case_line(key)
        if self.profile.get() not in ec.TRACKED:
            text="当前账号识别方式异常，请重开助手。"
        elif line:
            text=("当前账号" if key==self.live_key else "上次记录")+"  ·  "+line
        else:
            text="点「查周次数」核对本周还剩多少次。"
        set_text(self.owner.case_status,text)
        available=self.unlocked() and self.profile.get() in ec.TRACKED
        reason=self.case_block()
        hint="上次记录为 0 次，开始后仍按本号选阶页实读核对。" if line and self.cases[key][3]==0 else ""
        for button,enabled in ((self.owner.case_preview_button,available),(self.owner.case_run_button,available and not reason)):
            state="normal" if enabled else "disabled"
            if str(button.cget("state"))!=state:
                button.configure(state=state)
        set_text(self.owner.case_reason,reason or hint)


    def history_clock(self):
        """只刷新当前记录的计时和进度文字，不切换首页账号或改变余项。"""
        self._history_reading(self.history_key())

    def _history_reading(self,key):
        """同一块记录共用一次取时和同一归属。"""
        if self._local_notice:
            set_text(self.reading,self._local_notice)
            return
        now=int(time.time())
        line=self.current if key and key==self.current_key else None
        status=self.today.get(key)
        if not key:
            text=(self.current.describe(now) if self.current else "暂无记录。请在「今日计划」更新体力，或运行一次日常。")
            set_text(self.reading,text)
            return
        lines=[line.describe(now) if line else "体力未读取"]
        travel,pending=self.travels.get(key,(None,False))
        if pending or travel:
            lines.append("行程待刷新" if pending else travel.describe(now))
        if status:
            lines.append(status.usage())
            if status.meter:
                lines.append(status.meter.describe())
        if case:=self.case_line(key):
            lines.append(case)
        set_text(self.reading,"\n".join(lines))

    def history_info(self,*_):
        """按同一完整账号键展示恢复时间和周常计数。只有本次核过的号才能载入余项。"""
        key=self.history_key()
        self._history_reading(key)
        line=next(((r,p) for k,r,p in self.recent if k==key),None)
        for index,(name,_,_) in enumerate(item for item in dp.WEEKLY if item[2]):
            target=(4,3,720)[index]
            set_text(self.weekly_rows[name],f"本机 {line[1][index]}/{target}" if line else "未记录")
        plan=self.remainders.get(key)
        if plan and key==self.live_key:
            # 当日普通固定余项的自动续跑线与 routine_cycle.run 一致。保留体力不计入本次消耗。
            cost=plan.maximum
            set_text(self.remaining_text,f"剩余分配 {cost} 点 · {plan.next_target} 点续跑")
            if not self.remaining_box.winfo_manager():
                self.remaining_box.pack(fill="x",pady=3)
        elif self.remaining_box.winfo_manager():
            self.remaining_box.pack_forget()

    def history_key(self):
        """只接受首页同一模式的完整记录键，绝不用短号、列表位置或历史手动槽位确定归属。"""
        return next((k for k,_,_ in self.recent if k==self.current_key and ec.owner_mode(k)==self.profile.get()),None)

    def load_remaining(self):
        """由周常页发起编辑。在同一游戏日重新读取该账号的固定次数，不沿用执行授权。"""
        if not self.unlocked():
            return
        key=self.history_key()
        if not key or key!=self.live_key or self.profile.get() not in ec.TRACKED:
            self.owner.log("请先更新当前账号的体力，再载入今日余项。",True)
            return
        try:
            with closing(ec.Book(readonly=True,profile=self.profile.get())) as book:
                plan=book.leftover(key,int(time.time()))
            if not plan:
                self.owner.log("今日余项已经变化，请刷新账号记录。",True)
                return
            self.use_remaining(key,plan)
        except (ValueError,OSError,sqlite3.Error) as error:
            self.owner.ui_fault("载入今日余项",error,"今日余项已经变化，请刷新账号记录。")

    def use_remaining(self,key,plan):
        """载入余项时固定记录归属。单独确认后，执行器仍需核对同一账号及相同草稿。"""
        if not self.unlocked():
            return
        if not key or key!=self.live_key or key!=self.history_key() or self.profile.get() not in ec.TRACKED:
            raise ValueError("未核实当前账号，不能载入余项")
        ec.verify_slot(self.profile.get(),key)
        if self.switch_account and self.switch_account.owner!=key:
            from ui.accounts import choose
            choose(self,None)
        self.plans.edited()
        self.plans.remember()
        self.load_plan(plan)
        self.expected=key
        self.source_day=ec.day(int(time.time()))
        self.plans.paint(plan)
        self.fill_accounts()
        self.owner.select_page("today")
        self.owner.log("已载入当前账号的今日余项，尚未启动。")

    def finish_plan(self):
        """释放已启动过的一次性队列。保留用户主动保存的草稿、最后实测和告警。"""
        self.launching=False
        # 载入的固定余项只属于原账号、本游戏日和这一轮，不能在解绑后自动变成普通付费草稿。
        # 这里只撤下编辑框中的临时行，原数据库中的余项和常用方案均由各自的入口管理。
        resumed=self.expected is not None
        if resumed:
            self.plans.leave_remainder()
            self.plans.follow()
        self.stabilizers.set("0")
        self.alert()
        self.draw()
        self.owner.log("本轮已结束。如有余项，请重新载入。" if resumed else "本轮已结束。计划保留，下次运行会重新确认。")

    def begin(self):
        """只将瓶数交给本次运行的不可变快照，拒绝、取消或启动失败都不留下道具额度。"""
        try:
            if self.scope.get()=="全部参与轮换":
                self.owner.begin_rotation()
            else:
                self._confirm_plan()
        finally:
            if self.stabilizers.get()!="0":
                self.stabilizers.set("0")

    def _confirm_plan(self):
        """显示副本、预算、账号和免费项目。对话框跨游戏日时取消旧授权。"""
        if not self.unlocked() or not self.owner.input_ready():
            return
        # 在分钟定时器更新前按下运行，也不能沿用昨天载入的余项。
        today=ec.day(int(time.time()))
        if self.local_day!=today or self.expected and self.source_day!=today:
            self.update_time()
            return
        try:
            plan=self.snapshot()
            selected=self.switch_account
            owner=self.plans.current()
            edit_key=self.plans.key
            settings=replace(self.owner.settings_for("sequence" if plan.rows else "daily"),
                             switch_id=selected.token if selected else "",
                             plan_owner=owner if not selected and not self.expected else None,
                             profile=self.profile.get(),required_profile=self.expected,footprints=True,
                             focus_game=self.owner.focus_game.get())
        except ValueError as exc:
            self.alert(str(exc))
            return
        long=self.long_mode.get()
        finish_stuck=long and self.finish_stuck.get()
        if settings.profile not in ec.TRACKED or self.expected is not None and self.expected!=self.live_key:
            self.alert("未核实当前账号，请先更新体力再确认。")
            return
        if self.waiting():
            # 分身的原等待只在子端持有，接单前由子端对账。等待中不继承重新登录的许可。
            wait=self.owner.waiting
            if wait and owner and owner!=wait.outcome.account:
                self.alert("等待中的计划仍在使用另一个账号，原计划未变。")
                return
            if selected:
                settings=replace(settings,switch_id="",plan_owner=owner if not self.expected else None)
        if long and (self.expected or not settings.focus_game):
            self.alert("长期运行需要完整的新计划，并在运行设置中允许切回游戏。")
            return
        if plan.has_hotel and settings.profile!=ec.AUTO:
            self.alert("请开启识别 UID，按当前账号执行旅馆任务。")
            return
        if self.expected and (plan.cases or plan.travel!="off" or plan.stabilizers or plan.hotel_weekly):
            self.alert("今日余项只续原定体力分配。要改消费范围，请另设今日计划。")
            return
        lines=[self.owner.account_notice(settings)] if plan.rows or plan.cases or plan.has_hotel or plan.travel!="off" or settings.profile==ec.SINGLE else []
        if selected and settings.switch_id:
            lines.insert(0,"本次账号  ·  "+selected.display+"。"+selected.route)
        elif settings.plan_owner:
            lines.insert(0,"计划所属  ·  "+self.plans.caption()+"。使用当前游戏角色，不自动切号。")
        if self.expected:
            lines.append("只续当前账号今日未用完的体力分配。")
        if plan.cases:
            lines.append("先打周本 · "+ "  ".join(f"{c.name} {tiers.title(c.tier)} ×{c.runs}" for c in plan.cases))
            lines.append(f"每次 {ec.CASE_COST} 点，按本周余次领取，最多 {ec.CASE_COST*sum(c.runs for c in plan.cases)} 点。")
            lines.append("周本战败退出且确认未扣体力和次数时，原关最多再试一次。")
            # 这里只解释周本计划的抵扣顺序，单独挑战不按本周计划分配次数。
            lines.append(CASE_CREDIT)
            lines.append(f"保留 {plan.reserve} 点体力，周本每次至少要有 {plan.reserve+ec.CASE_COST} 点才开战。")
        if plan.rows:
            lines.extend(row.describe() for row in plan.rows)
            lines.append(f"{self._row_group(plan.rows)}合计最多用 {plan.maximum} 点，保留 {plan.reserve} 点体力。双倍计 2 次。")
            if plan.stabilizers:
                lines.append(f"仅本次最多用 {plan.stabilizers} 瓶体力药，不购买。")
        if plan.hotel_weekly:
            lines.append("旅馆每周报酬 · 补至 3000 分并领免费周奖。已满免刷，已领跳过。")
            lines.append(f"补分时可用剩余体力领启示，与表内分配合计最多 {plan.spend_limit} 点，不额外用药。" if plan.hotel_energy
                         else "补周分不花体力。")
        if plan.has_hotel:
            lines.append(lead_notice(plan.hotel_lead))
            lines.append("优先继续本账号的旅馆对局，无法接手时结束旧局并重开。" if plan.hotel_continue else
                         "不接手原有旅馆对局。重开时会结束旧局。")
        if settings.battle.style=="配队" and plan.rows or plan.cases and self.owner.case_style.get()=="配队":
            lines.append("配队会关闭游戏内自动切人和自动大招。")
        lines.append(" → ".join([FREE[k] for k in plan.steps if k in FREE]+["漫游和足迹"]))
        if monthly.enabled("daily_plan",settings):
            lines.append("有月卡时领当日奖励。")
        lines.append({"boost":"活跃未满 100 时，咖啡第 1 和 3 关各一次。每天合计最多 10 行程。",
                      "drain":"咖啡工坊尽量用完当前行程，最多 300 点，不补充。",
                      "off":"不消耗行程。"}[plan.travel])
        if long:
            lines.append("\n完成后关游戏，等体力足够或次日 04:00 再开。每天按这份计划运行，体力药不跨轮沿用。")
        from modules.session.lifecycle import exit_cleanup
        if long and exit_cleanup.enabled():
            lines.append("退出清理已开启，原窗口销毁、账目已清且持续无活动时可提前结束游戏残留。未保存的设置可能丢失。")
        elif finish_stuck:
            lines.append("原窗口消失超过 2 分钟、账目已清时，可强制结束原游戏进程。未保存的设置可能丢失。")
        manual="更新和真人验证请本人处理。" if selected and selected.label and settings.switch_id else "登录、更新或验证请本人处理。"
        lines.append(self.owner._launch_notice()+manual)
        if self.owner.desk.background or self.owner.desk.lease is not None:
            lines.append("在分身内执行，有账号风险。"+self.owner._focus_notice(settings))
            lines.append("分身获焦后按 F9，或点主界面「停止分身」，可停止任务和等待。")
        else:
            lines.append("会使用键鼠，有账号风险。按 F9 停止任务和等待。")
        consent=self.owner.confirmation_scope()
        if messagebox.askokcancel("确认长期计划" if long else "确认今日计划","\n".join(lines),
                                  parent=self.owner.root,default="cancel"):
            # Tk 确认期间工具可能因 F9 结束，不能重置队列后另建一个有效停止事件。
            if not self.owner.confirmation_current(consent):
                return
            if today!=ec.day(int(time.time())):
                self.update_time()
                self.alert("游戏日已切换，请核对新一天的计划。")
                return
            # 确认框也会处理 Tk 回调，等待中收到其他任务时不能清掉其队列或覆盖进度。
            if (not self.unlocked() or self.expected!=settings.required_profile
                    or self.switch_account!=selected or self.profile.get()!=settings.profile
                    or self.plans.problem or self.plans.key!=edit_key or edit_key!=self.plans.target()):
                self.alert("任务或账号已变化，本次计划未启动。")
                return
            self.owner.reset_selection()
            self.activity(None)
            self.owner.start("daily_plan",plan=plan,settings=settings,long=long,authorized_day=today,
                             finish_stuck=finish_stuck)
            self.launching=self.owner.busy
            # 前后台均由 new_run 初始化阶段。只留本窗口已启动的方案作显示比对，不留一次性用药和余项。
            if self.launching and not plan.stabilizers and self.expected is None:
                self._phase_plan=plan
