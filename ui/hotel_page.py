"""旅馆手动入口。选项只修改表单，执行时才创建本轮不可变请求。"""
import time
import tkinter as tk
from tkinter import messagebox

from modules.hotel.hotel_book_index import FIRST, POOLS
from modules.hotel.hotel_routes import KEEP_LEAD, LEADS, lead_notice
from modules.management.daily_plan import daily_plan as dp
from modules.management.orchestration import tasks
from ui.desk_theme import DIM, GREEN, INK, ROSE
from ui.widgets import label, set_text


WEEKLY, FARM, PUSH = "每周报酬", "启示刷取", "自动推关"


class HotelPage:
    """玩家只需选任务、启示和领取方式。分身与前台共用同一份任务。"""

    def _hotel_lead_picker(self,parent,variable):
        """两个入口共用选项和说明，各自的选择随本次任务提交。"""
        row=self._row(parent)
        label(row,"新局主控",10,INK,True).pack(side="left",padx=(0,7))
        box=self._combo(row,variable,LEADS,10)
        box.pack(side="left")
        label(row,"续局保留原主控",9,DIM).pack(side="left",padx=(9,0))
        return box

    def _hotel(self,page):
        self._hotel_request=None
        self._hotel_rendered=None
        self._hotel_controls=None
        self._hotel_pool=None
        self._hotel_running=""
        self.hotel_mode=tk.StringVar(self.root,WEEKLY)
        self.hotel_lead=tk.StringVar(self.root,KEEP_LEAD)
        self.hotel_theme=tk.StringVar(self.root,next(iter(POOLS)))
        self.hotel_level=tk.StringVar(self.root,"")
        self.hotel_titles=tuple(tk.StringVar(self.root,"") for _ in range(2))
        self.hotel_resume=tk.BooleanVar(self.root,False)
        self.hotel_collect=tk.BooleanVar(self.root,True)
        self.hotel_spend=tk.BooleanVar(self.root,False)
        self.hotel_count=tk.StringVar(self.root,dp.REMAINDER)
        card=self._card(page,"旅馆任务")
        row=self._row(card)
        self.hotel_tabs={}
        for index,mode in enumerate((WEEKLY,FARM,PUSH)):
            row.columnconfigure(index,weight=1,uniform="hotel")
            tab=self._btn(row,mode,lambda m=mode:self._hotel_choose(m))
            tab.grid(row=0,column=index,sticky="ew",padx=(3 if index else 0,3 if index<2 else 0))
            self.hotel_tabs[mode]=tab
        self.hotel_text=self._note(card,"")
        self.hotel_lead_box=self._hotel_lead_picker(card,self.hotel_lead)
        self.hotel_progress=self._note(card,"",ROSE)
        self.hotel_single=tk.Frame(card,bg=card["bg"])
        row=self._row(self.hotel_single)
        label(row,"主题",10,INK,True).pack(side="left",padx=(0,7))
        self.hotel_choice=self._combo(row,self.hotel_theme,tuple(POOLS),12)
        self.hotel_choice.pack(side="left",fill="x",expand=True)
        label(row,"层级",10,INK,True).pack(side="left",padx=(14,7))
        self.hotel_tier=self._combo(row,self.hotel_level,(),9)
        self.hotel_tier.pack(side="left")
        choices=self.hotel_book_row=self._row(self.hotel_single)
        self.hotel_book_boxes=[]
        for index,title in enumerate(self.hotel_titles):
            choices.columnconfigure(index,weight=1,uniform="book")
            gap=(0,5) if not index else (5,0)
            label(choices,("第一本启示","第二本启示")[index],10,INK,True).grid(row=0,column=index,sticky="w",padx=gap,pady=(0,4))
            box=self._combo(choices,title,(),15)
            box.grid(row=1,column=index,sticky="ew",padx=gap)
            self.hotel_book_boxes.append(box)
        self.hotel_hint=self._note(self.hotel_single,"")
        self.hotel_flags=tk.Frame(card,bg=card["bg"])
        self.hotel_flags.pack(fill="x",pady=(5,0))
        self.hotel_reward=self._toggle(self.hotel_flags,self.hotel_collect,"自动领奖")
        self.hotel_reward.pack(anchor="w")
        self.hotel_paid=self._toggle(self.hotel_flags,self.hotel_spend,"花费体力领取启示")
        self.hotel_continue=self._toggle(self.hotel_flags,self.hotel_resume,"优先继续本账号未结束的对局")
        self.hotel_continue.pack(anchor="w")
        for toggle in (self.hotel_reward,self.hotel_paid,self.hotel_continue):
            toggle.configure(command=self._hotel_change)
        self.hotel_limit=tk.Frame(card,bg=card["bg"])
        label(self.hotel_limit,"挑战次数",10,INK,True).pack(side="left",padx=(0,8))
        self.hotel_cap=self._combo(self.hotel_limit,self.hotel_count,dp.CHALLENGE_CHOICES[dp.HOTEL_COST],7,editable=True)
        self.hotel_cap.pack(side="left")
        self.hotel_estimate=label(self.hotel_limit,"",9,GREEN,True)
        self.hotel_estimate.pack(side="left",padx=(9,0))
        self.hotel_footer=self._row(card)
        self.hotel_launch=self._btn(self.hotel_footer,"开始",self._begin_hotel,style="Primary",symbol="hotel")
        self.hotel_launch.pack(side="left",pady=(6,3))
        self.hotel_count.trace_add("write",lambda *_:self._hotel_change())
        controls=(self.hotel_lead_box,self.hotel_choice,self.hotel_tier,*self.hotel_book_boxes,self.hotel_cap)
        for box in controls[:-1]:
            box.bind("<<ComboboxSelected>>",self._hotel_change,add="+")
        self._hotel_managed=frozenset((*self.hotel_tabs.values(),*controls,self.hotel_reward,
                                       self.hotel_paid,self.hotel_continue,self.hotel_launch))
        self._hotel_paint(False)

    def _hotel_busy(self):
        return bool(self.busy or self.pending or self.waiting or self.watch or self.closing
                    or self.desk.occupied or self.desk.background and self.desk.host.waiting)

    def _hotel_choose(self,mode):
        if not self._hotel_busy() and self.hotel_mode.get()!=mode:
            # 低层只属于不领奖单局。周报沿用上次可选书的层级，回来仍显示原单局。
            if mode==FARM and self._hotel_low_level:
                self.hotel_level.set(self._hotel_low_level)
                self._hotel_low_level=None
            elif self.hotel_mode.get()==FARM and self.hotel_level.get() not in self._hotel_book_levels:
                self._hotel_low_level=self.hotel_level.get()
                self.hotel_level.set(self._hotel_book_level)
            self.hotel_mode.set(mode)
            self._hotel_reset()
            self._hotel_change()

    def _hotel_reset(self):
        """保留本页选择，费用、接回和重开授权不跨任务。"""
        self.hotel_resume.set(False)
        self.hotel_collect.set(self.hotel_mode.get()==WEEKLY)
        self.hotel_spend.set(False)
        self.hotel_count.set(dp.REMAINDER)

    def _hotel_change(self,event=None):
        self._hotel_paint(self._hotel_busy())

    def _hotel_claims(self,weekly):
        """周奖和体力领取各用自己的开关，其余模式只看自动领取。"""
        collect=self.hotel_collect.get()
        return collect,self.hotel_spend.get() if weekly else collect

    def _hotel_paint(self,occupied):
        if not occupied:
            self._hotel_running=""
        mode=self.hotel_mode.get()
        weekly=mode==WEEKLY
        collect,spend=self._hotel_claims(weekly)
        choose=mode==FARM or weekly and spend
        theme=self.hotel_theme.get()
        if self._hotel_pool!=theme:
            self._hotel_levels={f"第 {n} 层":n for n in range(1,tasks.HOTEL_LEVELS[theme]+1)}
            self._hotel_book_levels=tuple(self._hotel_levels)[FIRST[theme]-1:]
            self._hotel_book_level=self._hotel_book_levels[0]
            self._hotel_low_level=None
            self.hotel_level.set(self._hotel_book_level)
            self.hotel_book_boxes[0].configure(values=POOLS[theme])
            for var in self.hotel_titles:
                var.set("")
            self._hotel_pool=theme
            self._hotel_first=None
            self._hotel_show_all=None
        show_all=mode==FARM and not spend
        if self._hotel_show_all!=show_all:
            self.hotel_tier.configure(values=tuple(self._hotel_levels) if show_all else self._hotel_book_levels)
            self._hotel_show_all=show_all
        tier=self.hotel_level.get()
        low=mode==FARM and tier not in self._hotel_book_levels
        first=second=""
        if choose and not low:
            first,second=(v.get() for v in self.hotel_titles)
            if self._hotel_first!=first:
                self._hotel_first=first
                self.hotel_book_boxes[1].configure(values=tuple(t for t in POOLS[theme] if t!=first))
                if second and second==first:
                    self.hotel_titles[1].set("")
                    second=""
        editor=getattr(self,"editor",None)
        rec=getattr(editor,"hotel_record",None) if weekly else None
        if rec and (rec[0]!=(editor.live_key or editor.current_key) or
                    tasks.energy_clock.week(rec[1])!=tasks.energy_clock.week(int(time.time()))):
            rec=None
        # 同一份分数从上次账号切换到本次核实后，来源标签也要更新。
        live=bool(rec and editor.live_key)
        state=(mode,theme,tier,first,second,collect,spend,self.hotel_resume.get(),self.hotel_lead.get(),
               self.hotel_count.get() if spend else None,occupied,self.offline,rec,live,self._hotel_running)
        if state==self._hotel_rendered:
            return
        if not low:
            self._hotel_book_level=tier
        controls=(mode,choose,spend,occupied,low)
        # 只切换忙闲时不重排选项。周任务在开关下方展开，刷取模式先选书再设置领取。
        if self._hotel_controls is None or controls[:3]!=self._hotel_controls[:3]:
            if choose:
                self.hotel_single.pack(fill="x",before=self.hotel_footer if weekly else self.hotel_flags)
            else:
                self.hotel_single.pack_forget()
            if weekly:
                self.hotel_paid.pack(anchor="w",before=self.hotel_continue)
            else:
                self.hotel_paid.pack_forget()
            if spend:
                self.hotel_limit.pack(fill="x",pady=(7,1),before=self.hotel_footer)
            else:
                self.hotel_limit.pack_forget()
            set_text(self.hotel_reward," 自动领取免费周奖" if weekly else " 自动领取启示（消耗体力）")
        if self._hotel_controls and low!=self._hotel_controls[4]:
            if low:
                self.hotel_book_row.pack_forget()
            else:
                self.hotel_book_row.pack(fill="x",pady=3,before=self.hotel_hint)
        if self._hotel_controls is None or controls[2:]!=self._hotel_controls[2:]:
            self.hotel_reward.configure(state="disabled" if occupied or low and not spend else "normal")
        if self._hotel_controls is None or (mode,occupied)!=(self._hotel_controls[0],self._hotel_controls[3]):
            for item,tab in self.hotel_tabs.items():
                tab.configure(style="Primary.TButton" if item==mode else "Plain.TButton",
                              state="disabled" if occupied else "normal")
            for item in (self.hotel_continue,self.hotel_paid):
                item.configure(state="disabled" if occupied else "normal")
            for box in (self.hotel_lead_box,self.hotel_choice,self.hotel_tier,*self.hotel_book_boxes,self.hotel_cap):
                box.configure(state="disabled" if occupied else box.idle_state)
        self._hotel_controls=controls
        details={WEEKLY:"补足本周 3000 分，已满就不再挑战。",
                 FARM:"次数可直接输入。双倍计 2 次，需用体力药时请在今日计划安排。",
                 PUSH:"从已开放的关卡开始，按游戏内的解锁进度逐层推进。"}
        set_text(self.hotel_text,details[mode])
        if spend:
            estimate=dp.challenge_estimate(self.hotel_count.get(),dp.HOTEL_COST)
            set_text(self.hotel_estimate,estimate+" · 仅用现有体力")
        info=""
        color=ROSE
        if occupied:
            info=self._hotel_running or "本轮进度见右侧"
        elif weekly:
            # 分数能证明已满，不能证明奖励已领。
            info=(("本周 " if live else "上次账号 · 本周 ")+f"{rec[2]}/3000"+
                  ("  已满" if rec[2]==3000 else "") if rec else "运行时核对本周进度")
            color=GREEN if live and rec[2]==3000 else ROSE if live else DIM
        elif mode==FARM and not spend:
            info="本次只挑战一局，不消耗体力。"
        if info:
            set_text(self.hotel_progress,info)
            if self.hotel_progress.cget("fg")!=color:
                self.hotel_progress.configure(fg=color)
            if not self.hotel_progress.winfo_manager():
                before=self.hotel_single if mode==FARM else self.hotel_flags
                self.hotel_progress.pack(fill="x",before=before,pady=(2,4))
        elif self.hotel_progress.winfo_manager():
            self.hotel_progress.pack_forget()
        use_saved=weekly and not first and not second
        valid=(not spend if low else not choose or use_saved or
               first in POOLS[theme] and second in POOLS[theme] and first!=second)
        # 两本选齐后复用同一个提示行，避免下方自动领取、续局和运行按钮在鼠标下跳动。
        if choose:
            set_text(self.hotel_hint,f"第 {FIRST[theme]} 层起可自选启示、自动领取。" if low else
                     "留空沿用游戏内的启示，也可自选两本。" if use_saved else
                     "已选两本启示，可在上方更换。" if valid else
                     "请选择第二本启示。" if first else "请选择第一本启示。" if second else
                     f"第 {FIRST[theme]} 层起可选两本不同的启示。")
            if not self.hotel_hint.winfo_manager():
                self.hotel_hint.pack(fill="x",pady=(2,4))
        elif self.hotel_hint.winfo_manager():
            self.hotel_hint.pack_forget()
        self.hotel_launch.configure(text={WEEKLY:"执行每周报酬",FARM:"开始刷取" if spend else "挑战所选关卡",
                                         PUSH:"开始推关"}[mode],
                                    state="normal" if valid and not occupied and not self.offline else "disabled")
        self._hotel_rendered=state

    def _hotel_settings(self):
        mode=self.hotel_mode.get()
        weekly=mode==WEEKLY
        collect,spend=self._hotel_claims(weekly)
        choose=mode==FARM or weekly and spend
        theme=self.hotel_theme.get() if choose else "辉煌岁月" if weekly else ""
        level=self._hotel_levels.get(self.hotel_level.get()) if choose else 1 if weekly else 0
        # 低层不带出高层草稿。开关冲突时既不替玩家改档，也不撤销或沿用消费授权。
        titles=()
        if choose:
            if self._hotel_pool!=theme or not level:
                raise ValueError("请重新选择旅馆主题和层级。")
            if level>=FIRST[theme]:
                titles=tuple(v.get() for v in self.hotel_titles)
            elif spend:
                raise ValueError("请取消自动领取，或选择可自选启示的层级。")
        books="|".join(titles) if any(titles) else ""
        amount=dp.challenge_energy(self.hotel_count.get(),dp.HOTEL_COST) if spend else 0
        return tasks.Settings(profile=tasks.energy_clock.AUTO,focus_game=self.focus_game.get(),
                              auto_monthly=False,hotel_mode=PUSH if mode==PUSH else "单局",
                              hotel_theme=theme,hotel_level=level,hotel_books=books,
                              hotel_lead=self.hotel_lead.get(),hotel_continue=self.hotel_resume.get(),hotel_weekly=weekly,
                              hotel_weekly_claim=weekly and collect,
                              hotel_claim_energy=spend,hotel_budget=dp.energy.MAX_ENERGY if amount is None else amount)

    def _begin_hotel(self):
        if self.current_page!="hotel" or self.offline or self._hotel_busy() or not self.input_ready():
            return
        if self.editor.profile.get()!=tasks.energy_clock.AUTO:
            self.log("请在今日计划开启识别 UID，按当前账号执行旅馆。",True)
            return
        try:
            settings=self._hotel_settings()
        except ValueError as error:
            self.log(str(error),True)
            return
        mode=self.hotel_mode.get()
        lines=[f"希尔伯特旅馆 · {mode}",lead_notice(settings.hotel_lead)]
        if settings.hotel_weekly:
            lines.append("本周满 3000 分后不再开局。"+("领取免费周奖。" if settings.hotel_weekly_claim else "不代领免费周奖。"))
        target=f"{settings.hotel_theme} 第 {settings.hotel_level} 层" if mode==FARM or settings.hotel_books else ""
        if target:
            lines.append(target+(" · "+settings.hotel_books.replace("|","、") if settings.hotel_books else ""))
        if settings.hotel_claim_energy:
            count=self.hotel_count.get().strip()
            shown=dp.REMAINDER if count==dp.REMAINDER else count+" 次"
            lines.append(f"启示领取 · {shown}，最多消耗 {settings.hotel_budget} 体力。双倍计 2 次，不补充体力。")
        else:
            lines.append("不消耗体力。")
        lines.append("优先继续本账号的对局，无法接手时结束旧局并重开。" if settings.hotel_continue else
                     "不接手原有对局。重开时会结束旧局。")
        lines.append(self._launch_notice()+self._focus_notice(settings)+self._risk_notice())
        day=tasks.energy_clock.day(int(time.time()))
        consent=self.confirmation_scope()
        if not messagebox.askokcancel("确认旅馆任务","\n".join(lines),parent=self.root,default="cancel"):
            return
        if not self.confirmation_current(consent) or self.current_page!="hotel" or self._hotel_busy():
            return
        try:
            if settings!=self._hotel_settings():
                return
        except ValueError as error:
            self.log(str(error),True)
            return
        self._hotel_request=settings
        self._hotel_running="本轮 · "+mode+(" · "+target if target else "")+" · 新局主控 "+settings.hotel_lead
        try:
            self.start("hotel",settings=settings,authorized_day=day)
        finally:
            self._hotel_request=None
            self._hotel_reset()
            self.refresh()
