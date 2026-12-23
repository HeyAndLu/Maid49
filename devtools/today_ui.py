"""49号女仆的今日计划与账号记录。界面只读写配置，键鼠执行统一交给任务线程。"""
from contextlib import closing
from dataclasses import replace
import sqlite3
import time
import tkinter as tk
from tkinter import messagebox,ttk

from app import label,FONT,INK,TEAL,LIGHT,DIM,PAPER,RED,CASE_CREDIT
from devtools import daily_plan as dp,energy_clock as ec,gear,tiers,desk_theme as theme,monthly
from devtools import travel_clock


# 费用与免费项目分栏显示。首页从未授权任何资源的状态起步。
FREE={"estate":"房产收益与协助","mail":"领取邮件","stages":"阶段计划","passbook":"侦探行令"}
COUNTS=tuple(map(str,range(1,dp.MAX_RUNS+1)))+("用剩余",)
# 进度点只接受任务线程报告的四个实际阶段，未收到回执不会自行转为完成。
PHASES=("核对活跃和精力","执行副本安排","领取免费项目","核实五档足迹")
SOFT="#faf9fb"
GOLD="#b27431"


class Editor:
    """同一份副本队列用于首页显示、试算、确认和启动。历史记录没有执行权限。"""

    def __init__(self,owner):
        """传入主界面，建立两页和可见的运行顺序。打开时只查看既有记录，不接触游戏。"""
        self.owner=owner
        root=owner.root
        self.rows=[]
        self.phase=0
        # 仅在当前执行段显示，不将另一桌面的执行项写回本机可编辑的副本安排。
        self.live_item=None
        self.current=None
        self.current_key=None
        # 本次打开后只有执行任务或主动更新发来的完整自动账号键可绑定余项。缓存只供倒计时。
        self.live_key=None
        self.allow_cached=True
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
        # 兼容已有自动识别草稿的存储键。手动槽位仍保留在旧库，本版不给它们新增执行入口。
        self.profile=tk.StringVar(root,ec.AUTO)
        self.target=tk.StringVar(root,dp.OPTIONS[0])
        self.tier=tk.StringVar(root,tiers.title(0))
        self.count=tk.StringVar(root,COUNTS[0])
        self.reserve=tk.StringVar(root,"30")
        self.cap=tk.StringVar(root,"240")
        self.example=tk.StringVar(root,"180")
        # 道具预算只属于当前这次启动，切换账号、加载计划和执行后均恢复为零。
        self.stabilizers=tk.StringVar(root,"0")
        self.picks={k:tk.BooleanVar(root,True) for k in FREE}
        self._home(owner.pages["today"])
        # 仅在新窗口初始化、尚未载入用户方案时调整默认勾选，不覆盖后来的显式选择。
        self._weekly(owner.pages["weekly"])
        self._rail()
        self.loading=False
        for var in (self.reserve,self.cap,self.example,self.stabilizers,self.boost,self.drain,*self.picks.values()):
            var.trace_add("write",self.update)
        self.target.trace_add("write",self.target_hint)
        self.count.trace_add("write",self.target_hint)
        self.profile.trace_add("write",self.change_profile)
        # 两处周本开关共用一个变量，选中后即使没有普通本也要显示保留量及开战线。
        for var in (owner.prioritize,*owner.case_counts.values()):
            var.trace_add("write",self.update)
        self.target_hint()
        self.draw()
        self.activity(None)
        if owner.offline:
            self.fill_accounts()
        else:
            self.read_local()

    def _home(self,page):
        """把实测账号摘要、目标列表和免费项目放在同一可滚动工作区，试算始终标识来源。"""
        ui=self.owner
        header=theme.surface(page,"Blush",inset=18,pady=12)
        # 右侧时钟街景可收起，窄屏优先保留当前账号的读数和更新按钮。
        self.city_art=theme.skyline(page)
        self.city_view=tk.Label(header,image=self.city_art,bg=theme.PORCELAIN,bd=0)
        self.overview=tk.Frame(header,bg=theme.PORCELAIN)
        self.overview.pack(side="left",fill="both",expand=True)
        self.art_visible=False
        header.bind("<Configure>",self._fit_overview)
        top=ui._row(self.overview)
        label(top,"当前账号",10,INK,True).pack(side="left")
        self.travel_button=ui._btn(top," 行程",lambda:ui.begin_check("travel_read"),style="Glass",symbol="refresh")
        self.travel_button.pack(side="right")
        self.energy_button=ui._btn(top," 体力",lambda:ui.begin_check("energy_read"),style="Glass",symbol="refresh")
        self.energy_button.pack(side="right",padx=5)
        self.user=label(top,"",9,DIM)
        self.user.pack(side="left",padx=10)
        # 每个数值与标签同列。未核对值使用横线，绝不把试算余额或预计恢复写成实测。
        values=ui._row(self.overview)
        fields=[]
        self.tracks=[]
        # 四个数共用一行，倒计时取本机记录，不在空闲时抓游戏画面。
        for column,(name,symbol,color) in enumerate((("预计体力","bolt",TEAL),("空闲行程","itinerary","#448d82"),
                                                     ("今日活跃","star","#ad6840"),("已领足迹","daily","#856285"))):
            values.columnconfigure(column,weight=1,uniform="figures")
            caption=label(values," "+name,9,DIM,image=theme.icon(values,symbol,color,17),compound="left")
            caption.grid(row=0,column=column,sticky="w",pady=(6,1))
            number=label(values,"—",15,INK,True)
            number.grid(row=1,column=column,sticky="w")
            fields.append(number)
            track=tk.Canvas(values,width=40,height=6,bg=theme.PORCELAIN,bd=0,highlightthickness=0)
            track.grid(row=2,column=column,sticky="ew",padx=(1,19),pady=(4,6))
            track.bind("<Configure>",self.paint_readings)
            self.tracks.append(track)
        self.energy,self.travel,self.score,self.checks=fields
        self.next_energy=label(values,"每 6 分钟",9,TEAL)
        self.next_travel=label(values,"每 24 分钟",9,"#387466")
        self.next_energy.grid(row=3,column=0,sticky="w")
        self.next_travel.grid(row=3,column=1,sticky="w")
        self.usage=label(self.overview,"",9,TEAL)
        self.usage.pack(fill="x")
        self.eta=label(self.overview,"",9,"#805747",wraplength=365)
        self.eta.pack(fill="x",pady=(1,1))
        self.eta.bind("<Configure>",lambda event:self.eta.configure(wraplength=max(80,event.width-6)))
        card=ui._card(page,"副本安排")
        card.configure(pady=11)
        self.card=card
        # 目标、难度、份数和加入动作放在同一行。较小的客户区自动将份数和按钮换行。
        picker=self.picker=ui._row(card)
        picker.columnconfigure(0,weight=1)
        self.target_control=ui._combo(picker,self.target,dp.OPTIONS,15)
        self.target_control.configure(height=15)
        self.tier_control=ui._combo(picker,self.tier,tiers.CHOICES,10)
        self.count_control=ui._combo(picker,self.count,COUNTS,6)
        self.add_button=ui._btn(picker," 加入计划",self.add,style="Primary",symbol="add")
        self.count_label=label(picker,"份数",9,DIM)
        self.picker_narrow=None
        self._fit_picker()
        picker.bind("<Configure>",self._fit_picker)
        self.hint=ui._note(card,"",DIM)

        # 选中行只决定编辑对象。点击空白、切换页面或浏览历史不会修改消费计划。
        box=tk.Frame(card,bg=PAPER)
        box.pack(fill="x",pady=(6,4))
        # 空计划没有伪造的表格行。给出当前实际执行范围，保留载入和保存入口。
        self.empty=empty=tk.Frame(box,bg=theme.QUIET,padx=14,pady=12)
        self.empty_title=label(empty," 暂未安排副本",10,INK,True,image=theme.icon(empty,"daily",TEAL,20),compound="left")
        self.empty_title.pack(side="left")
        self.empty_note=label(empty,"在上方挑一个加入吧",9,DIM)
        self.empty_note.pack(side="right")
        self.table=ttk.Treeview(box,columns=("order","name","tier","runs"),show="headings",
                                height=2,selectmode="browse",style="Daily.Treeview")
        for key,name,width,flex in (("order","顺序",44,False),("name","目标副本",120,True),
                                    ("tier","难度",98,False),("runs","份数",68,False)):
            self.table.heading(key,text=name,anchor="w" if flex else "center")
            self.table.column(key,anchor="w" if flex else "center",width=width,minwidth=width,stretch=flex)
        self.table.tag_configure("even",background=SOFT)
        self.vbar=ttk.Scrollbar(box,command=self.table.yview)
        self.table.configure(yscrollcommand=self.vbar.set)
        self.table.pack(side="left",fill="x",expand=True)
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
                             ("替换选中",self.update_selected),("移除",self.remove),("保存",self.save),("载入",self.load)):
            holder=tools if name in ("载入","保存") else self.edits
            widget=ui._btn(holder,name,command,style="Plain" if holder is self.edits else "Soft")
            widget.configure(padding=(7,4))
            widget.pack(side="right" if name in ("载入","保存") else "left",padx=(0,4))
            if name not in ("载入","保存"):
                self.edit_buttons.append(widget)
        self.edit_hint=label(tools,"常用计划保存在本机",9,DIM)
        # 保留量适用于周本和普通本。仅普通本使用次数对应的体力上限和体力药，单排周本时不显示这两项。
        self.budget=tk.Frame(card,bg=PAPER)
        fields=ui._row(self.budget)
        ordinary=self.ordinary_fields=tk.Frame(fields,bg=PAPER)
        self.adjusting_budget=False
        for holder,title,var in ((fields,"保留体力",self.reserve),(ordinary,"普通本上限",self.cap)):
            label(holder,title,9,DIM,True).pack(side="left",padx=(0,4))
            editor=tk.Entry(holder,textvariable=var,width=5,justify="center",font=(FONT,-14),bg=SOFT,fg=INK,
                            relief="flat",highlightcolor=TEAL,highlightbackground="#dfd9dd",highlightthickness=1)
            editor.pack(side="left",ipady=4,padx=(0,10))
            ui.controls.append(editor)
        # 0 即关闭。只展示瓶数，没有购买入口。选项与保留、上限放在同一行。
        label(ordinary,"体力药",9,DIM,True).pack(side="left",padx=(2,4))
        bottles=ttk.Combobox(ordinary,textvariable=self.stabilizers,width=6,state="readonly",
                             values=("0","1","2","3","4"),justify="center")
        # 滚动页面不能更改本轮库存道具授权。
        bottles.bind("<MouseWheel>",lambda _:"break")
        bottles.pack(side="left")
        ui.controls.append(bottles)
        label(ordinary,"瓶",9,DIM).pack(side="left",padx=(3,0))
        self.preview=ui._note(self.budget,"",TEAL)
        self.notice=ui._note(card,"",RED)
        self.notice.pack_forget()
        # 周本、补活跃与清空只影响正式的今日计划。长期模式须每次打开助手后主动勾选。
        options=ui._card(page,"今天还想做什么")
        row=ui._row(options)
        ui._toggle(row,ui.prioritize,"先打周本").pack(side="left")
        self.week_choice=label(row,"",9,TEAL)
        self.week_choice.pack(side="left",padx=8)
        ui._btn(row,"安排次数  ›",lambda:ui.select_page("cases"),style="Plain").pack(side="right")
        row=ui._row(options)
        for var,other,text in ((self.boost,self.drain,"活跃不足 100，用 10 点行程补活跃"),
                               (self.drain,self.boost,"清空行程")):
            item=ui._toggle(row,var,text)
            item.configure(command=lambda a=var,z=other:z.set(False) if a.get() else None)
            item.pack(side="left",padx=(0,10))
        self.travel_hint=ui._note(options,"")
        line=ui._row(options)
        self.lasting=ui._toggle(line,self.long_mode,"长期运行")
        self.lasting.configure(command=self.change_schedule)
        self.lasting.pack(side="left")
        self.next_run=label(line,"",9,TEAL)
        self.next_run.pack(side="left",padx=6)
        self.stuck_choice=ui._toggle(options,self.finish_stuck,"关窗 2 分钟仍未退出，核账后结束原游戏进程")
        self.long_changed()
        free=ui._card(page,"免费领取")
        free.configure(pady=10)
        switches=ui._row(free)
        self.free_buttons=[]
        for key,name in FREE.items():
            self.free_buttons.append(ui._toggle(switches,self.picks[key],name))
        self.switch_columns=None
        self._fit_switches()
        switches.bind("<Configure>",self._fit_switches)
        monthly_toggle=ui._toggle(free,ui.auto_monthly,"领取当日月卡")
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
            self.stuck_choice.pack(anchor="w",padx=(24,0),pady=(1,2))
        else:
            self.finish_stuck.set(False)
            self.stuck_choice.pack_forget()
        if not self.waiting():
            self.next_run.configure(text="完成后关游戏，体力够了或次日 04:00 再开" if self.long_mode.get()
                                    else "本次跑完，留在助手里")

    def _fit_switches(self,event=None):
        """免费项目在小窗分两行，不让后两项被截掉。"""
        columns=2 if event and event.width<515 else 4
        if self.switch_columns==columns:
            return
        self.switch_columns=columns
        for i,button in enumerate(self.free_buttons):
            button.grid(row=i//columns,column=i%columns,padx=(0,12),sticky="w")

    def _fit_overview(self,event):
        """插图占 166 像素，文字至少保留 415 像素，空间不足时自动省略装饰。"""
        visible=event.width>=616
        if visible==self.art_visible:
            return
        self.art_visible=visible
        if visible:
            self.city_view.pack(side="right",padx=(10,0),before=self.overview)
        else:
            self.city_view.pack_forget()

    def _fit_picker(self,event=None):
        """依据实际宽度折行，控件只重新布局，不重建变量或触发任何收费选择。"""
        narrow=bool(event and event.width<555)
        if narrow==self.picker_narrow:
            return
        self.picker_narrow=narrow
        self.picker.columnconfigure(0,weight=0 if narrow else 1)
        self.picker.columnconfigure(1,weight=1 if narrow else 0)
        self.target_control.grid(row=0,column=0,columnspan=2 if narrow else 1,sticky="ew")
        self.tier_control.grid(row=0,column=2 if narrow else 1,columnspan=2 if narrow else 1,sticky="e",padx=(7,0))
        self.count_label.grid(row=1 if narrow else 0,column=0 if narrow else 2,
                              sticky="w",padx=(0 if narrow else 10,5),pady=(6 if narrow else 0,0))
        self.count_control.grid(row=1 if narrow else 0,column=1 if narrow else 3,sticky="w",pady=(6 if narrow else 0,0))
        self.add_button.grid(row=1 if narrow else 0,column=2 if narrow else 4,
                             columnspan=2 if narrow else 1,sticky="e",padx=(8,0),pady=(6 if narrow else 0,0))

    def _weekly(self,page):
        """只展示首页同一账号的读数和本周进度。刷新记录只读本机，不触发游戏同步。"""
        ui=self.owner
        card=ui._card(page,"当前账号")
        row=ui._row(card)
        self.history=label(row,"自动识别",10,DIM)
        self.history.pack(side="left")
        ui._btn(row,"刷新记录",self.read_local).pack(side="right")
        self.reading=ui._note(card,"",INK)
        self.remaining_box=ui._row(card)
        self.remaining_box.pack_forget()
        ui._btn(self.remaining_box,"载入今日余项",self.load_remaining).pack(side="right")
        self.remaining_text=label(self.remaining_box,"",9,TEAL,True)
        self.remaining_text.pack(side="left")
        # 两行分别说明估算和同步，避免中文整段换行把“1 点”拆开，也避免误以为后台会主动读屏。
        ui._note(card,"体力每 6 分钟回 1 点，行程每 24 分钟回 1 点。\n手动玩过后，点「体力」或「行程」核对。")
        card=ui._card(page,"侦探行令  ·  本周纪事")
        self.weekly_rows={}
        for enabled,title in ((True,"随日常推进"),(False,"仅列出，不自动执行")):
            label(card,title,10,TEAL if enabled else DIM,True).pack(fill="x",pady=(7,4))
            for name,xp,follow in dp.WEEKLY:
                if follow!=enabled:
                    continue
                row=ui._row(card)
                row.configure(bg=SOFT if len(self.weekly_rows)%2==0 else PAPER,padx=8,pady=3)
                label(row,name,10,INK).pack(side="left")
                label(row,f"{xp} 经验",9,DIM).pack(side="right")
                counter=label(row,"",9,TEAL,True)
                counter.pack(side="right",padx=10)
                self.weekly_rows[name]=counter
        ui._note(card,"仅统计本机助手核实过的登录日、房产领取和精力扣减。周一 04:00 换周，账号实际进度以游戏为准。")
        ui._btn(card,"回到今日计划  ›",lambda:ui.select_page("today")).pack(anchor="w",pady=(4,0))

    def _rail(self):
        """把四步顺序和一键启动放在固定右栏，不随列表滚动或被旧的手动任务入口覆盖。"""
        ui=self.owner
        self.workflow=tk.Frame(ui.rail,bg=PAPER)
        self.marks=[]
        for i,title in enumerate(PHASES):
            row=ui._row(self.workflow)
            bubble=label(row,f" {i+1:02d} ",9,TEAL,True,pady=3)
            bubble.configure(bg=LIGHT)
            bubble.pack(side="left",padx=(0,8))
            line=label(row,title,10,INK)
            line.pack(side="left")
            self.marks.append((bubble,line))
        self.launch=ui._btn(ui.foot," 运行今日计划",self.begin,style="Primary",symbol="play")
        self.launch.configure(padding=(8,11))
        self.fit_rail(ui.compact)

    def fit_rail(self,compact):
        """低于常规高度时减少步骤上下留白，确保运行按钮和 F9 始终可见。"""
        for bubble,line in self.marks:
            bubble.master.pack_configure(pady=1 if compact else 4)
            bubble.configure(pady=1 if compact else 3)
        self.owner.rail.configure(pady=9 if compact else 15)

    def show_item(self,value):
        """校验并显示联动任务的实际项目。返回是否可展示，缺一条读数只撤下项目名，不中止任务。"""
        from devtools import sequence
        ui=self.owner
        if not ui.busy or ui.active!="sequence":
            return False
        try:
            self.live_item=sequence.item_caption(value)
        except (ValueError,KeyError,TypeError):
            self.live_item=None
        self._live_rail()
        return self.live_item is not None

    def _live_rail(self):
        """两端运行中共用只读的进度区，返回是否已绘制。未提交的草稿不能充当分身本次的副本或费用说明。"""
        from devtools import run_history
        ui=self.owner
        live=(ui.desk.background and ui.busy or ui.desk.executor is not None and
              (ui.busy or ui.desk.worker is not None))
        self.empty_title.configure(text=" 本页为下次计划" if live else " 暂未安排副本")
        self.empty_note.configure(text="本轮进度见右侧" if live else "在上方挑一个加入吧")
        if not live:
            return False
        # 只收起待发按钮与本地预计顺序。停止、查看分身、计时和运行记录保持在原来的位置。
        for control in (self.workflow,self.launch,ui.run_button,ui.reset_button):
            control.pack_forget()
        ui.rail_title.configure(text="分身进度")
        if ui.busy and ui.active=="sequence" and self.live_item:
            heading,note=self.live_item
        elif ui.busy and ui.active=="daily_plan":
            heading="日常计划"
            note=PHASES[self.phase-1] if 1<=self.phase<=len(PHASES) else "按已确认的计划执行"
        elif not ui.busy or (ui.active or "").startswith("desk_"):
            # 启动或核实期间只显示本次操作，不能把之前一轮的副本标题留在新请求上。
            heading={"desk_panel":"打开启动器","desk_inspect":"核对游戏窗口","desk_close":"关闭分身游戏",
                     "desk_tools":"同步小工具","desk_version":"核对游戏版本","desk_approve":"确认游戏版本"}.get(
                         ui.active if ui.busy else None,"核实游戏")
            note="本次操作由分身独立完成。"
        else:
            heading=run_history.task_name(ui.active) or "当前任务"
            note="按本轮确认的设置执行。"
        ui.queue_summary.configure(text=heading)
        ui.summary.configure(text=note,fg=TEAL if self.live_item and ui.active=="sequence" else DIM)
        return True

    def paint_rail(self):
        """按当前页切换持续可见的执行按钮。切回旧界面时恢复原多选队列。"""
        ui=self.owner
        self.paint_case()
        # 已生效的计划不接受静默改权。取消长期等待即可重新勾选并确认。
        if self.waiting():
            self.stuck_choice.configure(state="disabled")
        self.week_choice.configure(text=ui.case_summary() if ui.prioritize.get() else "每周共 3 次")
        self.travel_hint.configure(text="优先高效关卡，零头不足一局就保留" if self.drain.get() else
                              "咖啡第 1、3 关各一次，每天最多 10 点" if self.boost.get() else "保留所有行程")
        if not self.rows:
            for button in self.edit_buttons:
                button.configure(state="disabled")
        if self._live_rail():
            return
        # 独立玩法和设置页不承接旧队列的启动按钮。只有已确认、仍待继续的队列才需要保留入口。
        if not ui.pending and ui.current_page in ("cases","coffee","games","safety","daily","repeat","weekly","tools"):
            for control in (self.workflow,self.launch,ui.run_button,ui.reset_button):
                control.pack_forget()
            ui.rail_title.configure(text=ui.titles[ui.current_page])
            heading,note={
                "cases":(ui.case_summary() or "本周未安排","两个关卡共 3 次，单次领取用 60 点。"),
                "daily":("只跑一次","普通副本不领奖，按勾选执行免费日常。"),
                "repeat":(ui.repeat_var.get(),"战后领取，按左侧设定停止。"),
                "weekly":("本机记录","仅显示当前账号的进度。"),
                "tools":("运行设置","分身获焦按 F9，或点「停止分身」。" if ui.desk.background else "随时按 F9 结束当前任务和等待。"),
                "coffee":("独立营业","只运行左侧选中的关卡。"),
                "games":("独立牌局","按选项决定胜局奖励。"),
                "safety":("本机设置","修改后请保存。问题反馈由你选择是否导出。")}[ui.current_page]
            ui.queue_summary.configure(text=heading)
            ui.summary.configure(text=note,fg=DIM)
            return
        today=ui.current_page=="today" and not ui.pending
        ui.rail_title.configure(text="执行顺序" if today else "本次任务")
        if today:
            ui.run_button.pack_forget()
            ui.reset_button.pack_forget()
            self.launch.pack(side="left",expand=True,fill="x",before=ui.stop_button)
            self.workflow.pack(fill="x",before=ui.queue_summary,pady=(0,6))
            try:
                plan=self.snapshot()
                weekly=sum(c.runs for c in plan.cases)
                maximum=plan.maximum+60*weekly
                line=(f"周本 {weekly} 次   ·   " if weekly else "")+(f"{len(plan.rows)} 个普通副本" if plan.rows else "日常领取")
                ui.queue_summary.configure(text=line)
                self.marks[1][1].configure(text="先周本，再普通副本" if weekly else "执行副本安排" if plan.rows else "跳过副本")
                cost=maximum>0 or plan.travel!="off"
                blocked=bool(cost and ui.privacy.saved and ui.privacy.saved.block_costs)
                detail=f"最多 {maximum} 体力" if maximum else "不消耗体力"
                detail+={"boost":"  ·  补活跃最多 10 行程","drain":"  ·  清空行程","off":"  ·  保留行程"}[plan.travel]
                if blocked:
                    detail="资源保护已开，请调整计划或安全设置。"
                self.launch.configure(text=" 更新长期计划" if self.waiting() else " 运行今日计划",
                                      state="normal" if not blocked and self.unlocked() else "disabled")
                ui.summary.configure(text=detail,fg=RED if blocked else DIM)
            except ValueError as exc:
                ui.queue_summary.configure(text="请检查精力安排")
                ui.summary.configure(text=str(exc),fg=RED)
                self.launch.configure(state="disabled")
        else:
            self.workflow.pack_forget()
            self.launch.pack_forget()
            ui.reset_button.pack(side="right")
            ui.run_button.pack(side="left",expand=True,fill="x",before=ui.stop_button)

    def progress(self,number):
        """用任务线程给出的阶段编号更新当前项，数字 5 仅表示四步处理结束。"""
        self.phase=number
        # 分身主界面重开时，阶段回执可能比计划名晚到一帧。只重绘显示，绝不触发启动。
        if self.owner.busy and self.owner.active=="daily_plan":
            self._live_rail()
        for i,(marker,title) in enumerate(self.marks,1):
            done=i<number
            marker.configure(text=" ✓ " if done else f" {i:02d} ",bg=TEAL if number==i else LIGHT,
                             fg=PAPER if number==i else TEAL)
            title.configure(fg=DIM if done else INK)

    def paint_readings(self,event=None):
        """按控件宽度绘制精力、活跃和逐档足迹。已领用金色，未领但可领用玫瑰色。"""
        amount=self.display_amount
        activity=self.last_activity
        # 100 分后仍能加分。保留真实数字，进度条在第五档填满。
        values=((amount or 0)/ec.MAX_ENERGY,(self.travel_amount or 0)/travel_clock.CAPACITY,
                min(1,activity.score/100) if activity else 0)
        for track,portion,color in zip(self.tracks[:3],values,(TEAL,"#61a79c","#ca7e52")):
            width=max(1,track.winfo_width())
            track.delete("all")
            track.create_line(3,3,max(3,width-3),3,fill="#ebdcd7",width=5,capstyle="round")
            if portion:
                track.create_line(3,3,max(3,round(portion*(width-6))+3),3,fill=color,width=5,capstyle="round")
        checks=self.tracks[-1]
        checks.delete("all")
        step=checks.winfo_width()/5
        for i in range(5):
            level=(i+1)*20
            color=(GOLD if activity and level in activity.opened else
                   "#b44a6b" if activity and level in activity.ready else "#ebdcd7")
            checks.create_line(round(i*step)+3,3,max(3,round((i+1)*step)-6),3,fill=color,width=5,capstyle="round")

    def unlocked(self):
        """只在没有运行、待处理任务或额外工具占用时允许编辑和发起计划。"""
        return not (self.owner.busy or self.owner.pending or self.owner.closing or self.owner.desk.occupied)

    def target_hint(self,*_):
        """显示行装掉落的两套名称，明确选择的关卡和单份费用。"""
        if self.target.get() not in dp.OPTIONS:
            return
        name=dp.STAGES[dp.OPTIONS.index(self.target.get())]
        text="  /  ".join(gear.DROPS.get(name,()))
        suffix="每份 30 点，同一行优先领双倍" if self.count.get()!="用剩余" else "每份 30 点，「用剩余」放在末行"
        self.hint.configure(text=(text+"   ·   " if text else "")+suffix)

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
        reserve=self.number(self.reserve,"保留精力")
        cap=self.number(self.cap,"本次上限") if source else 0
        bottles=self.number(self.stabilizers,"稳定剂") if source else 0
        mode="drain" if self.drain.get() else "boost" if self.boost.get() else "off"
        return dp.Plan(source,reserve,cap,stabilizers=bottles,travel=mode,cases=self.owner.planned_cases(),
                       **{k:v.get() for k,v in self.picks.items()})

    def row(self):
        """读取三个仅可从选项中选择的字段，精确映射游戏关卡和阶数。"""
        target=dp.STAGES[dp.OPTIONS.index(self.target.get())]
        tier=tiers.CHOICES.index(self.tier.get())
        count=self.count.get()
        return dp.Row(target,tier,None if count=="用剩余" else int(count))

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
        """按列表重绘最多八行，空态只作说明，不能被当作第一个副本。"""
        for item in self.table.get_children():
            self.table.delete(item)
        if not self.rows:
            if self.stabilizers.get()!="0":
                self.stabilizers.set("0")
            self.table.pack_forget()
            self.empty.pack(fill="x")
            self.toggle_edits()
            self.edit_toggle.pack_forget()
            self.edit_hint.pack(side="left")
        else:
            self.empty.pack_forget()
            self.edit_hint.pack_forget()
            self.table.pack(side="left",fill="x",expand=True)
            self.edit_toggle.pack(side="left")
        for i,row in enumerate(self.rows):
            self.table.insert("","end",iid=str(i),values=(i+1,row.stage,tiers.title(row.tier),row.runs or "剩余"),
                              tags=("even",) if i%2 else ())
        # 成功编辑后回到当前计划的布局。异常额度仍可修改，避免因隐藏输入框而无法加入第一行。
        self.adjusting_budget=False
        self.table.configure(height=min(5,max(1,len(self.rows))))
        if len(self.rows)>5:
            self.vbar.pack(side="right",fill="y")
        else:
            self.vbar.pack_forget()
        if self.rows and index is not None:
            self.select(max(0,min(index,len(self.rows)-1)))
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
        self.target.set(dp.OPTIONS[dp.STAGES.index(row.stage)])
        self.tier.set(tiers.title(row.tier))
        self.count.set(str(row.runs or "用剩余"))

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
            # 第一行就要用满 240 点时，直接露出额度栏，让用户自行调整默认保留值。
            if action=="add" and not self.rows:
                self.adjusting_budget=True
                self.update()
            self.alert(str(exc))
            return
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

    def update(self,*_):
        """根据勾选显示实际有效的预算和开战线。界面余额只供预览，不为执行器定价。"""
        if self.loading:
            return
        # 初始保留 30 点，旧空计划也可能保留 0 点。两种常用空态都不必露出普通本设置。
        weekly=self.owner.prioritize.get()
        ordinary=bool(self.rows or self.adjusting_budget or self.cap.get()!="240")
        if ordinary or weekly or self.reserve.get() not in ("0","30"):
            if not self.budget.winfo_manager():
                self.budget.pack(fill="x")
        else:
            self.budget.pack_forget()
        if ordinary:
            if not self.ordinary_fields.winfo_manager():
                self.ordinary_fields.pack(side="left")
        else:
            self.ordinary_fields.pack_forget()
        try:
            plan=self.snapshot()
            value=self.display_amount
            if plan.cases:
                # 与 weekly_plan.run 一致，每次开战都必须能支付 60 点且不动保留的体力。
                text=f"周本每次用 {ec.CASE_COST} 点，体力达到 {plan.reserve+ec.CASE_COST} 点才开战。"
                if plan.rows:
                    text+=f"普通副本最多用 {plan.maximum} 点。"
            elif value is None:
                text=f"每份 30 点。普通副本最多用 {plan.maximum} 点。"
            else:
                count=plan.refill_count(value)
                text=("预计用药 "+str(count)+" 瓶  ·  " if count else "")+plan.describe(value+60*count)
            self.preview.configure(text=text,fg=TEAL if plan.rows or plan.cases else DIM)
        except ValueError as exc:
            self.preview.configure(text=str(exc),fg=RED)
        if hasattr(self.owner,"editor"):
            self.owner.refresh()

    def load_plan(self,plan):
        """显式载入已校验的编辑配置，不修改游戏，也不启动任务。"""
        if not self.unlocked() or type(plan) is not dp.Plan:
            return
        self.expected=None
        self.loading=True
        try:
            self.rows=list(plan.rows)
            self.reserve.set(str(plan.reserve))
            self.cap.set(str(plan.cap or 240))
            self.stabilizers.set("0")
            self.boost.set(plan.travel=="boost")
            self.drain.set(plan.travel=="drain")
            self.owner.prioritize.set(bool(plan.cases))
            if plan.cases:
                for name,var in self.owner.case_counts.items():
                    var.set("0")
                for entry in plan.cases:
                    self.owner.case_tiers[entry.name].set(tiers.title(entry.tier))
                    self.owner.case_counts[entry.name].set(str(entry.runs))
            for name,var in self.picks.items():
                var.set(getattr(plan,name))
        finally:
            self.loading=False
        self.alert()
        self.draw(0)

    def save(self):
        """仅在主动点击保存时写入原自动识别草稿。手动槽位及各账号的进度不变。"""
        if not self.unlocked() or self.profile.get()!=ec.AUTO:
            return
        try:
            plan=self.snapshot()
            with closing(ec.Book()) as book:
                book.save_draft(self.profile.get(),plan)
            self.alert()
            self.owner.log("方案已保存，下次运行前会再确认用量。")
        except (ValueError,OSError,sqlite3.Error) as exc:
            self.alert(str(exc) if isinstance(exc,ValueError) else "无法保存本机方案，请检查数据目录")

    def load(self):
        """只响应主动载入。旧自动草稿没有账号归属，只导入编辑内容，绝不作为同号余项执行。"""
        if not self.unlocked() or self.profile.get()!=ec.AUTO:
            return
        try:
            if not ec.PATH.is_file():
                self.alert("本机尚未保存常用计划")
                return
            with closing(ec.Book(readonly=True)) as book:
                plan=book.draft(self.profile.get())
            if plan is None:
                self.alert("本机尚未保存常用计划")
                return
            self.load_plan(plan)
            self.owner.log("已载入本机常用计划。请核对当前游戏账号、副本和额度。")
        except (ValueError,OSError,sqlite3.Error):
            self.alert("方案无法读取，保留当前编辑内容")

    def change_profile(self,*_):
        """更换记录方式时清除上次回执。现有草稿只供编辑，运行前必须再次确认。"""
        self.stabilizers.set("0")
        self.clear_activity()
        self.live_key=None
        self.allow_cached=False
        self.current=None
        self.current_key=None
        if self.expected is not None:
            # 切换账号时释放旧账号的余项，不把它变成另一个号的普通方案。
            self.expected=None
            self.rows.clear()
            self.draw()
        self.progress(0)
        if self.owner.offline:
            self.fill_accounts()
        else:
            self.read_local()
        # 仅刷新当前编辑内容，不因识别状态发生变化而自动载入任何付费草稿。
        self.update()

    def clear_activity(self):
        """切换账号或换日时清掉过期的分数、步骤和旧完成提示，不覆盖仍在执行的任务状态。"""
        self.activity(None)
        ui=self.owner
        if not ui.busy or ui.active!="daily_plan":
            self.progress(0)
        if not ui.busy and getattr(ui,"active",None)=="daily_plan":
            ui.status.configure(text="请重新核对本账号今日进度",fg=DIM)

    def activity(self,state):
        """填入两帧核实的活跃和档位。未读取时显示空值，不把未知算作零或已满。"""
        self.last_activity=state
        self.activity_day=ec.day(int(time.time()))
        self.score.configure(text=f"{state.score}/100" if state is not None else "— / 100")
        self.checks.configure(text=f"{len(state.opened)}/5" if state is not None else "— / 5")
        self.paint_readings()

    def read_local(self,preferred=None,live=None):
        """按本轮实读的完整账号键 preferred 刷新；live 为同次体力读数。普通刷新不改变账号归属。"""
        # 只有任务线程回传的自动账号才可成为本次归属。手动旧记录和未识别状态均不回退到最近的号。
        if preferred is not None:
            self.allow_cached=False
            try:
                ec.verify_slot(ec.AUTO,preferred)
            except ValueError:
                # 非自动键不能进入界面，也不能让异常打断接收急停和任务结束消息的主线程。
                self.sync(None)
                return
            if self.profile.get()!=ec.AUTO:
                self.sync(None)
                return
            self.live_key=preferred
            if self.expected is not None and self.expected!=preferred:
                # 换号只释放编辑中的旧余项，旧号存档原样保留，不能变成新号的普通付费方案。
                self.expected=None
                self.rows.clear()
                self.draw()
                self.alert("当前账号已变化，请重新核对今日安排。")
        # 先结清旧日的界面状态，避免恰好 04:00 到达的第一条新回执被清掉。
        if self.local_day!=ec.day(int(time.time())):
            self.update_time()
        try:
            self.recent=[]
            self.today={}
            self.remainders={}
            self.cases={}
            self.travels={}
            if ec.PATH.is_file():
                with closing(ec.Book(readonly=True)) as book:
                    now=int(time.time())
                    rows,today,remainders=book.dashboard(now)
                    # 只有一份自动记录时可在重开后延续计时。多份时先留空，绝不按更新时间猜当前账号。
                    automatic=[row for row in rows if row[0].startswith("自动·")]
                    target=self.live_key
                    if self.allow_cached and len(automatic)==1:
                        target=automatic[0][0]
                    self.recent=[row for row in automatic if row[0]==target]
                    self.today={target:today[target]} if target in today else {}
                    self.remainders={target:remainders[target]} if target in remainders else {}
                    # 周次和行程也只查同一个自动号，不给其他号的历史记录提供选择或执行入口。
                    self.cases={k:row for k,_,_ in self.recent if (row:=book.last_case(k,now))}
                    self.travels=travel_clock.snapshot(book,(k for k,_,_ in self.recent))
            self.fill_accounts(preferred,live)
        except (ValueError,OSError,sqlite3.Error,RuntimeError):
            self.recent=[]
            self.today={}
            self.remainders={}
            self.cases={}
            self.travels={}
            self.fill_accounts(preferred,live)
            self.reading.configure(text="本地记录暂不可读，原文件已保留")

    def fill_accounts(self,preferred=None,live=None):
        """用任务实读 preferred、live 或唯一的本机记录刷新显示。缓存不代表本次已经核号。"""
        key=preferred or self.live_key
        if not key and self.allow_cached and len(self.recent)==1:
            key=self.recent[0][0]
        reading=next((r for owner,r,_ in self.recent if owner==key),None)
        # 同一条记录在本次进程里保留“实读/按回执扣减”来源，旧库重开只称“记录”。
        original=live if live is not None else self.current if key==self.current_key else None
        if original and (reading==replace(original,by_receipt=None) or live is not None and reading is None):
            reading=original
        self.show_energy(key,reading)

    def sync(self,key,*,reading=None,meter=None,progress=None):
        """只在任务提交记录后同步两页。未知账号只展示这一条，不能借用上个号的余额或五档。"""
        if key:
            self.read_local(key,reading)
            return
        # 读号失败后只显示临时值。即使切到周常页或点本机刷新，也不能把旧记录重新带回来。
        self.allow_cached=False
        self.live_key=None
        self.show_energy(None,reading)
        if meter is not None:
            self.activity(meter)
        if progress is not None:
            self.usage.configure(text=f"本次漫游任务 {progress}/150 · 未记录账号")

    def show_energy(self,key,reading):
        """整组切换账号数据，允许只有活跃或只有余额。推算绝不回写实读。"""
        changed=key!=self.current_key or key is None
        if changed and self.last_activity:
            self.clear_activity()
        reset=changed or reading!=self.current
        self.current=reading
        self.current_key=key
        self.paint_case()
        # 明确区分历史计时和任务实读。完整键只在内部核对，界面不显示匿名编号或手动槽位。
        source=("自动识别 · 本次记录" if key and key==self.live_key else "自动识别 · 上次记录" if key else
                "未识别 · 临时读数" if reading or not self.allow_cached else "运行时自动识别")
        self.user.configure(text=source)
        self.history.configure(text=source)
        self.history_info()
        self.current_status=self.today.get(key)
        self.activity(self.current_status.meter if self.current_status else None)
        self.usage.configure(text=self.current_status.usage() if self.current_status else
                             "今日助手消耗 —    ·    漫游任务 —/150")
        self.update_time(reset=reset)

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
        if self.profile.get()!=ec.AUTO:
            return "当前账号识别方式异常，请重开助手。"
        if self.case_line(self.current_key) and self.cases[self.current_key][3]==0:
            return "上次记录的周次数已用完。可点「查周次数」重新核对。"
        prefs=getattr(getattr(self.owner,"privacy",None),"saved",None)
        if prefs and prefs.block_costs:
            return "已开启资源保护，不能领取周本奖励。"
        return ""

    def paint_case(self):
        """按当前账号、周次和任务占用刷新按钮。本机历史不能替代游戏内识别。"""
        key=self.current_key
        line=self.case_line(key)
        if self.profile.get()!=ec.AUTO:
            text="当前账号识别方式异常，请重开助手。"
        elif line:
            text=("当前账号" if key==self.live_key else "上次记录")+"  ·  "+line
        else:
            text="点「查周次数」核对本周还剩多少次。"
        self.owner.case_status.configure(text=text)
        available=self.unlocked() and self.profile.get()==ec.AUTO
        reason=self.case_block()
        self.owner.case_preview_button.configure(state="normal" if available else "disabled")
        self.owner.case_run_button.configure(state="normal" if available and not reason else "disabled")
        self.owner.case_reason.configure(text=reason)

    def update_time(self,*,reset=False):
        """只更新本机时间推算，绝不修改实际余额、访问游戏或在到点时自动开局。"""
        now=int(time.time())
        self.displayed_second=now
        current_day=ec.day(now)
        if self.last_activity and self.activity_day!=current_day:
            self.clear_activity()
        if self.expected and self.source_day!=current_day and self.unlocked():
            # 只释放昨天载入的临时行。已保存的常用草稿、精力读数和领取凭据全部保留。
            self.expected=None
            self.rows.clear()
            self.draw()
            self.alert("已换游戏日，昨天的余项已过期。")
        if self.local_day!=current_day:
            # 换日时保留精力时间基准，清空旧活跃、消耗与余项。周一同步清除上一周统计。
            new_week=current_day.isocalendar()[:2]!=self.local_day.isocalendar()[:2]
            self.local_day=current_day
            self.stabilizers.set("0")
            self.remainders={}
            self.today={}
            self.current_status=None
            self.usage.configure(text="今日助手消耗 —    ·    漫游任务 —/150")
            if new_week:
                self.recent=[(key,r,(0,0,0)) for key,r,_ in self.recent]
                self.cases={}
                self.paint_case()
            self.history_info()
        reading=self.current
        amount,left=reading.projection(now) if reading else (None,None)
        travel,uncertain=self.travels.get(self.current_key,(None,False))
        value,seconds=travel.projection(now) if travel else (None,None)
        if value!=self.travel_amount:
            self.travel_amount=value
            self.paint_readings()
        self.travel.configure(text="待刷新" if uncertain else f"{value}/300" if value is not None else "— / 300")
        # 两种计时周期和起点彼此独立。余额不明确时隐藏倒计时，绝不推算消费。
        for item,current,delay,step in ((self.next_energy,amount,left,6),(self.next_travel,value,seconds,24)):
            item.configure(text=f"每 {step} 分钟" if current is None else
                           f"+1 约 {delay//60:02d}:{delay%60:02d}" if delay is not None else "预计已满")
        if reset or amount!=self.display_amount:
            # 用户手改过试算框时保留输入。其余时候余额和进度条按同一秒的估算一起刷新。
            follow=reset or self.example.get()==str(self.display_amount)
            self.display_amount=amount
            self.energy.configure(text=f"{amount}/240" if amount is not None else
                                  "待刷新" if reading and reading.pending else "— / 240")
            if follow:
                self.example.set(str(amount) if amount is not None else "180")
            self.paint_readings()
        info=[]
        if amount is not None and amount<ec.MAX_ENERGY:
            info.append("体力约 "+ec._date(reading.window(ec.MAX_ENERGY)[1])+" 满")
        if value is not None and seconds is not None:
            info.append("行程约 "+ec._date(travel.full_at())+" 满")
        self.eta.configure(text="   ·   ".join(info) if info else "点上方刷新，核对游戏中的数值" if amount is None or value is None else "两项都满啦")

    def history_clock(self):
        """只刷新当前记录的计时和进度文字，不切换首页账号或改变余项。"""
        key=self.history_key()
        line=next((r for k,r,_ in self.recent if k==key),None)
        status=self.today.get(key)
        if not key:
            self.reading.configure(text="暂无记录。请在「今日计划」更新精力，或运行一次日常。")
            return
        lines=[line.describe(int(time.time())) if line else "精力未读取"]
        travel,pending=self.travels.get(key,(None,False))
        if pending or travel:
            lines.append("行程待刷新" if pending else travel.describe(int(time.time())))
        if status:
            lines.append(status.usage())
            if status.meter:
                lines.append(status.meter.describe())
        if case:=self.case_line(key):
            lines.append(case)
        self.reading.configure(text="\n".join(lines))

    def history_info(self,*_):
        """按同一完整账号键展示恢复时间和周常计数。只有本次核过的号才能载入余项。"""
        self.history_clock()
        key=self.history_key()
        line=next(((r,p) for k,r,p in self.recent if k==key),None)
        for index,(name,_,_) in enumerate(item for item in dp.WEEKLY if item[2]):
            target=(4,3,720)[index]
            self.weekly_rows[name].configure(text=f"本机 {line[1][index]}/{target}" if line else "未记录")
        plan=self.remainders.get(key)
        if plan and key==self.live_key:
            # 当日普通固定余项的自动续跑线与 routine_cycle.run 一致。保留体力不计入本次消耗。
            cost=plan.maximum
            self.remaining_text.configure(text=f"余 {cost//dp.COST} 份 · 用 {cost} 点 · {cost+plan.reserve} 点续跑")
            self.remaining_box.pack(fill="x",pady=3)
        else:
            self.remaining_box.pack_forget()

    def history_key(self):
        """只接受首页同一完整自动账号键，绝不用短号、列表位置或历史手动槽位确定归属。"""
        return next((k for k,_,_ in self.recent if k==self.current_key and k.startswith("自动·")),None)

    def load_remaining(self):
        """由周常页发起编辑。在同一游戏日重新读取该账号的固定次数，不沿用执行授权。"""
        if not self.unlocked():
            return
        key=self.history_key()
        if not key or key!=self.live_key or self.profile.get()!=ec.AUTO:
            self.owner.log("请先更新当前账号的体力，再载入今日余项。",True)
            return
        try:
            with closing(ec.Book(readonly=True)) as book:
                plan=book.leftover(key,int(time.time()))
            if not plan:
                raise ValueError
            self.use_remaining(key,plan)
        except (ValueError,OSError,sqlite3.Error):
            self.owner.log("今日余项已经变化，请刷新账号记录。",True)

    def use_remaining(self,key,plan):
        """载入余项时固定记录归属。单独确认后，执行器仍需核对同一账号及相同草稿。"""
        if not self.unlocked():
            return
        if not key or key!=self.live_key or key!=self.history_key() or self.profile.get()!=ec.AUTO:
            raise ValueError("未核实当前账号，不能载入余项")
        ec.verify_slot(ec.AUTO,key)
        self.load_plan(plan)
        self.expected=key
        self.source_day=ec.day(int(time.time()))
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
            self.rows.clear()
        self.expected=None
        self.stabilizers.set("0")
        self.alert()
        self.draw()
        self.owner.log("本轮已结束。如有余项，请重新载入。" if resumed else "本轮已结束。计划保留，下次运行会重新确认。")

    def begin(self):
        """只将瓶数交给本次运行的不可变快照，拒绝、取消或启动失败都不留下道具额度。"""
        try:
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
            settings=replace(self.owner.settings_for("sequence" if plan.rows else "daily"),
                             profile=self.profile.get(),required_profile=self.expected,footprints=True,
                             focus_game=self.owner.focus_game.get())
        except ValueError as exc:
            self.alert(str(exc))
            return
        long=self.long_mode.get()
        finish_stuck=long and self.finish_stuck.get()
        if settings.profile!=ec.AUTO or self.expected is not None and self.expected!=self.live_key:
            self.alert("未核实当前账号，请先更新体力再确认。")
            return
        if long and (self.expected or not settings.focus_game):
            self.alert("长期运行需要完整的新计划，并在运行设置中允许切回游戏。")
            return
        if self.expected and (plan.cases or plan.travel!="off" or plan.stabilizers):
            self.alert("今日余项只续固定份数。要改消费范围，请另设今日计划。")
            return
        lines=["使用当前游戏账号，消费前自动核对。"] if plan.rows or plan.cases or plan.travel!="off" else []
        if self.expected:
            lines.append("只续当前账号今日未完成的固定份数。")
        if plan.cases:
            lines.append("先打周本 · "+ "  ".join(f"{c.name} {tiers.title(c.tier)} ×{c.runs}" for c in plan.cases))
            lines.append(f"每次 {ec.CASE_COST} 点，按本周余次领取，最多 {ec.CASE_COST*sum(c.runs for c in plan.cases)} 点。")
            # 这里只解释周本计划的抵扣顺序，单独挑战不按本周计划分配次数。
            lines.append(CASE_CREDIT)
            lines.append(f"保留 {plan.reserve} 点体力，周本每次至少要有 {plan.reserve+ec.CASE_COST} 点才开战。")
        if plan.rows:
            lines.extend(row.describe() for row in plan.rows)
            lines.append(f"普通副本最多用 {plan.maximum} 点，保留 {plan.reserve} 点体力。")
            if plan.stabilizers:
                lines.append(f"仅本次最多用 {plan.stabilizers} 瓶体力药，不购买。")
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
        if finish_stuck:
            lines.append("原窗口消失超过 2 分钟、账目已清时，可强制结束原游戏进程。未保存的设置可能丢失。")
        lines.append(self.owner._launch_notice()+"登录、更新或验证请本人处理。")
        if self.owner.desk.background or self.owner.desk.lease is not None:
            lines.append("在分身内执行，有账号风险。"+self.owner._focus_notice(settings))
            lines.append("分身获焦后按 F9，或点主界面「停止分身」，可停止任务和等待。")
        else:
            lines.append("会使用键鼠，有账号风险。按 F9 停止任务和等待。")
        if messagebox.askokcancel("确认长期计划" if long else "确认今日计划","\n".join(lines),
                                  parent=self.owner.root,default="cancel"):
            if today!=ec.day(int(time.time())):
                self.update_time()
                self.alert("游戏日已切换，请核对新一天的计划。")
                return
            self.owner.reset_selection()
            self.activity(None)
            self.progress(1)
            self.owner.start("daily_plan",plan=plan,settings=settings,long=long,authorized_day=today,
                             finish_stuck=finish_stuck)
            self.launching=self.owner.busy
