"""重案回顾。"""
import time
from tkinter import messagebox
from modules.management.orchestration import tasks
from ui.desk_theme import INK, DIM, ROSE as TEAL, RED
from ui.widgets import label, CASE_CREDIT


class WeeklyPage:
    """重案回顾。沿用主窗口的任务状态与回调。"""

    def _cases(self,page):
        """本周两个关卡共享三次领取。计划和单场使用相同的关卡名、阶数与简化战斗设置。"""
        card=self._card(page,"每周计划")
        self.case_status=self._note(card,"还没读到本周次数",TEAL)
        self._toggle(card,self.prioritize,"加入今日计划，优先打周本").pack(anchor="w")
        self._case_rendered=None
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
        self._note(card,f"两关每周共领 3 次，每次 {tasks.energy_clock.CASE_COST} 点精力。超出时自动调低另一关的次数。")
        self._note(card,CASE_CREDIT)
        row=self._row(card)
        label(row,"战斗模式",10,INK,True).pack(side="left",padx=(0,8))
        self._combo(row,self.case_style,(tasks.profiles.FAST,tasks.profiles.TEAM),8).pack(side="left")
        self._btn(row,"回到今日计划",lambda:self.select_page("today")).pack(side="right")
        card=self._card(page,"单次挑战")
        self._note(card,"查次数不入场。挑战胜利后领一份。战败退出且确认未扣体力和次数时，原关最多再试一次。")
        row=self._row(card)
        self._combo(row,self.case_var,tasks.material_cards.CASES,12).pack(side="left")
        self.case_tier_control=self._combo(row,self.case_tiers[self.case_var.get()],tasks.tiers.CHOICES,10)
        self.case_tier_control.pack(side="left",padx=10)
        self._case_bound=self.case_var.get()
        row=self._row(card)
        self.case_run_button=self._btn(row,f"挑战并领取 · {tasks.energy_clock.CASE_COST} 点精力",self.begin_case,style="Primary",symbol="play")
        self.case_run_button.pack(side="left")
        self.case_preview_button=self._btn(row,"查周次数",lambda:self.begin_check("case_preview"),symbol="refresh")
        self.case_preview_button.pack(side="right")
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
        # 两行的写入均由主窗和今日计划订阅，调整后无需再刷新整窗。
        left=3-int(self.case_counts[changed].get())
        for name,variable in self.case_counts.items():
            if name!=changed and int(variable.get())>left:
                variable.set(str(left))

    def case_summary(self):
        """首页与周本共用摘要。只在改选关卡时重绑难度，不打断当前选择。"""
        stage=self.case_var.get()
        if stage!=self._case_bound:
            self.case_tier_control.configure(textvariable=self.case_tiers[stage])
            self._case_bound=stage
        counts=tuple((name,int(var.get())) for name,var in self.case_counts.items())
        active=self.prioritize.get()
        if self._case_rendered!=(counts,active):
            total=sum(n for _,n in counts)
            if not active:
                text=f"未加入今日计划 · 已设 {total}/3 次"
            elif not 0<total<=3:
                text="请安排 1 至 3 次周本挑战"
            else:
                text=f"已排 {total}/3 次 · 最多用 {total*tasks.energy_clock.CASE_COST} 点精力"
            self.case_total.configure(text=text,fg=DIM if not active else TEAL if 0<total<=3 else RED)
            self._case_text="   ".join(f"{name} ×{n}" for name,n in counts if n)
            self._case_rendered=(counts,active)
        return self._case_text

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
                f"{self.account_notice(settings)}\n胜利后领取一份，消耗 {price} 点体力和 1 次周奖励。"
                "\n次数或体力不足时不开战，不自动补充。战败退出且确认未扣体力和次数时，原关最多再试一次。\n\n会核实并保留简化模式。")
        if settings.battle.style==tasks.profiles.TEAM:
            detail+="配队使用周本备战页的实际角色，关闭自动切人和自动大招。"
        if tasks.monthly.enabled("case_run",settings):
            detail+="\n"+tasks.monthly.NOTICE
        detail+="\n"+self._launch_notice()+("失焦后会切回原游戏并重新识别。" if settings.focus_game and self.desk.lease is None and not self.desk.background
                       else self._focus_notice(settings))
        detail+=self._risk_notice()
        approved_day=tasks.energy_clock.day(int(time.time()))
        # 确认框期间仍能收到 F9、关窗或撤单。过期的确认不能创建新停止事件或恢复旧授权。
        consent=self.confirmation_scope()
        if not messagebox.askokcancel("确认挑战并领取一次",detail,parent=self.root,default="cancel"):
            return
        if not self.confirmation_current(consent) or self.pending:
            return
        self.start("case_run",plan=price,settings=settings,authorized_day=approved_day)
