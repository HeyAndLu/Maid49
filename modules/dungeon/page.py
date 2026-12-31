"""普通历练。"""
import tkinter as tk
from modules.management.orchestration import tasks
from ui import desk_theme as theme
from ui.desk_theme import BG, INK, ROSE as TEAL, LIGHT, FONT
from ui.widgets import label


class DungeonPage:
    """普通历练。沿用主窗口的任务状态与回调。"""

    def _battle(self, page):
        """单场挑战与连续刷本分别配置。"""
        card = self._card(page, "战斗策略")
        row = self._row(card)
        for name in (tasks.profiles.FAST, tasks.profiles.TEAM):
            mode = tk.Radiobutton(row, text=name, variable=self.style_var, value=name, indicatoron=False,
                                  font=(FONT, -14, "bold"), bg=BG, fg=INK, activebackground=LIGHT,
                                  activeforeground=TEAL, selectcolor=LIGHT, relief="flat", bd=0,
                                  image=theme.icon(row,"unchecked",TEAL,18),compound="left",
                                  selectimage=theme.icon(row,"checked",TEAL,18),
                                  padx=10, pady=7, cursor="hand2")
            mode.pack(side="left", padx=(0, 5))
            self.controls.append(mode)
        self._btn(row, "调整搭档  ›", lambda: self.select_page("team")).pack(side="right")
        self.mode_hint = self._note(card, "")
        row = self._row(card)
        label(row, "副本难度", 10, INK, True).pack(side="left", padx=(0, 10))
        self.tier_control = self._combo(row, self.tier_var, tasks.tiers.CHOICES)
        self.tier_control.pack(side="left")

        card = self._card(page, "单场挑战")
        self._note(card,"勾选后从运行区启动。每项打一场，不领副本奖励，不扣精力。",TEAL)
        row=self._row(card)
        self._toggle(row,self.options["hero"],"手法积累").pack(side="left")
        self.method_control=self._combo(row,self.method_var,tasks.material_cards.METHODS,18)
        self.method_control.pack(side="left",padx=8,fill="x",expand=True)
        row=self._row(card)
        self._toggle(row,self.options["books"],"材料历练").pack(side="left")
        self.material_control=self._combo(row,self.material_var,tasks.material_cards.OPTIONS,18)
        self.material_control.pack(side="left",padx=8,fill="x",expand=True)
        # 副本与两种行装合并为同一选项，翻页位置不纳入持久设置。
        row=self._row(card)
        self._toggle(row,self.options["gear"],"行装整顿").pack(side="left")
        self._combo(card,self.gear_var,tasks.gear.OPTIONS,40).pack(fill="x",pady=(3,5))
        self._btn(card,"配置连续刷本  ›",lambda:self.select_page("repeat")).pack(anchor="w",pady=4)
