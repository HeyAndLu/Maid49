"""连续刷本的关卡选择与停止条件。"""
import tkinter as tk
from modules.management.orchestration import tasks
from ui import desk_theme as theme
from ui.desk_theme import INK, ROSE as TEAL, RED, FONT
from ui.widgets import label


_REWARD_NOTE="单倍奖励消耗 30 点体力，优先领双倍。体力下限可设为 30 至 240 点。"


class RepeatPage:
    """连续刷本沿用主窗口的任务状态与回调。"""

    def _repeat(self,page):
        """构建单独的连刷页。仅显示玩家当前使用的停止条件，不让隐藏字段触发用药。"""
        card=self._card(page,"关卡与停止条件")
        row=self._row(card)
        label(row,"目标副本",10,INK,True).pack(side="left",padx=(0,10))
        self._combo(row,self.repeat_var,tasks.daily_plan.STAGES,17).pack(side="left",fill="x",expand=True)
        self.reward_hint=self._note(card,"")
        row=self._row(card)
        label(row,"难度",10,INK,True).pack(side="left",padx=(0,8))
        self._combo(row,self.tier_var,tasks.tiers.CHOICES,11).pack(side="left")
        label(row,"战斗模式",10,INK,True).pack(side="left",padx=(14,8))
        self._combo(row,self.style_var,(tasks.profiles.FAST,tasks.profiles.TEAM),6).pack(side="left")
        self.take_medicine=tk.BooleanVar(self.root,False)
        self.keep_drugs=tk.StringVar(self.root,"5")
        self.stop_energy=tk.StringVar(self.root,"30")
        mark=self._toggle(card,self.take_medicine,"本次自动使用体力药",RED)
        mark.configure(command=self._medicine)
        mark.pack(anchor="w")
        self.stop_line=self._row(card)
        self.drug_line=tk.Frame(card,bg=card["bg"])

        def count_box(holder,value):
            """建立受任务状态管理的整数框，value 是绑定的输入变量。"""
            box=tk.Entry(holder,width=4,textvariable=value,fg=INK,justify="center",font=(FONT,-15,"bold"),
                         bd=0,highlightbackground=theme.EDGE,highlightthickness=1,highlightcolor=TEAL)
            box.pack(side="left",ipady=4,padx=5)
            self.controls.append(box)

        label(self.drug_line,"至少保留",10,INK).pack(side="left")
        count_box(self.drug_line,self.keep_drugs)
        label(self.drug_line,"瓶体力药",10,INK).pack(side="left")
        self.energy_word=label(self.stop_line,"体力低于",10,INK)
        self.energy_word.pack(side="left")
        count_box(self.stop_line,self.stop_energy)
        self.energy_action=label(self.stop_line,"点时停止",10,INK)
        self.energy_action.pack(side="left")
        self.drug_hint=self._note(card,_REWARD_NOTE)
        self._medicine_shown=False
        self._btn(card,"开始连刷",self._start_repeat,style="Primary",symbol="play").pack(anchor="w",pady=(6,3))

    def _start_repeat(self):
        """从本页只提交当前连续刷本计划，结算和再战由任务接管。"""
        if not self.busy and not self.pending:
            self.pending.append("repeat")
            self.begin()

    def _medicine(self):
        """体力药输入只在主动允许使用时出现。关闭后，即使留有数字也不会读取。"""
        # 连刷按库存保留量判断。只有不足开战线时才考虑补充，补不到或将溢出就停止。
        enabled=self.take_medicine.get()
        if enabled==self._medicine_shown:
            return
        self.energy_action.configure(text="点时自动补充" if enabled else "点时停止")
        self.drug_hint.configure(text=_REWARD_NOTE
                                 +("可用药不足或补充会溢出时停止。" if enabled else ""))
        if enabled:
            self.drug_line.pack(fill="x",before=self.stop_line,pady=3)
        else:
            self.drug_line.pack_forget()
        self._medicine_shown=enabled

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
            raise ValueError("领奖需要 30 点体力，请填 30 到 240。")
        return limit,keep

    def _forget_limit(self):
        """单独连刷的授权仅对这次有效，保留停止条件数值供下次核对。"""
        self.take_medicine.set(False)
        self._medicine()
        self.options["repeat"].set(False)
