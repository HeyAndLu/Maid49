"""战斗配队。"""
from modules.management.orchestration import tasks
from ui.desk_theme import INK, DIM, ROSE as TEAL, RED
from ui.widgets import label


class CombatPage:
    """战斗配队。沿用主窗口的任务状态与回调。"""

    def _team(self, page):
        """显示四个键位的识别结果和手动补位选项，职责提示由人物资料动态提供。"""
        card = self._card(page, "搭档与职责")
        self._note(card, "进本前核对实际阵容。漏识别的位置可手填，若与实读冲突会停止。")
        row = self._row(card)
        self._btn(row, "读取当前搭档", lambda: self.begin_check("party"),symbol="refresh").pack(side="left")
        self._btn(row, "恢复自动识别", self.clear_team).pack(side="right")
        self.slot_notes = []
        self._slot_rendered = [None] * len(self.slot_names)
        for i, (name, role) in enumerate(zip(self.slot_names, self.slot_roles)):
            row = self._row(card)
            label(row, f"{i+1} 号", 10, TEAL, True).pack(side="left", padx=(0, 12))
            self._combo(row, name, ("自动识别", *tasks.profiles.ROSTER), 12).pack(side="left",fill="x",expand=True)
            self._combo(row, role, ("默认职责", *tasks.profiles.ATTACK), 10).pack(side="left",padx=(10,0))
            self.slot_notes.append(self._note(card, ""))
        self._note(card, "手填职责只改变轮换顺序，护盾与治疗仍取决于角色技能。")
        card = self._card(page, "护盾与治疗")
        row = self._row(card)
        label(row, "优先救援血量线", 10, INK, True).pack(side="left")
        self._combo(row, self.threshold, tuple(f"{i}%" for i in range(20, 66, 5)), 6).pack(side="left", padx=12)
        self._note(card, "连续两帧低于血量线时优先救援。没有治疗角色时只尝试加盾，技能未就绪则继续输出。")
        self._btn(card, "使用配队模式  ›", self.enable_team,style="Primary").pack(anchor="w",pady=(6,0))

    def clear_team(self):
        """去除全部手填和旧回读，后续按新阵容重新识别。"""
        self.seen = ("",)*4
        with self._group_choices():
            for name, role in zip(self.slot_names, self.slot_roles):
                name.set("自动识别")
                role.set("默认职责")

    def enable_team(self):
        """使用当前搭档策略，回到任务清单，不直接发起战斗。"""
        self.style_var.set(tasks.profiles.TEAM)
        self.select_page("battle")

    def _sync_roles(self):
        """显示上次回读和本次手填的差异。上一次识别结果不充当下一轮的输入。"""
        for index, note in enumerate(self.slot_notes):
            seen = self.seen[index]
            name = self.slot_names[index].get()
            role = self.slot_roles[index].get()
            if self._slot_rendered[index] == (seen,name,role):
                continue
            supplied = "" if name == "自动识别" else name
            member = supplied or seen
            profile = tasks.profiles.ROSTER.get(member)
            if supplied and seen and supplied != seen:
                note.configure(text=f"上次读到{seen}，本次指定{member}。重新识别仍不符时会停止。", fg=RED)
            elif profile:
                title = profile.role if role == "默认职责" else role
                prefix = "手填" if supplied else "上次识别"
                note.configure(text=f"{prefix}  {member} · {title}    {profile.tip}", fg=TEAL)
            else:
                note.configure(text=f"待识别 · {role}",fg=DIM)
            self._slot_rendered[index] = (seen,name,role)
