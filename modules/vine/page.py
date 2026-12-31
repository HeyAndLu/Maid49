"""红藤秘弈。"""
import tkinter as tk
from modules.management.orchestration import tasks
from modules.vine.strategy import gambit_roles
from ui.desk_theme import INK, ROSE as TEAL, RED
from ui.widgets import label, set_text
from modules.vine.catalog_page import CatalogView


# 普通牌局跟随全局开关，也可只为本局选择手动、自动或失焦结束。教学和行程领取沿用原策略。
VINE_FOLLOW="跟随全局设置"
VINE_STOP="失焦停止"
VINE_MANUAL="手动切回后继续"
VINE_AUTO="自动切回后继续"
VINE_FOCUS_MODES=(VINE_FOLLOW,VINE_AUTO,VINE_MANUAL,VINE_STOP)


class VinePage:
    """红藤秘弈。沿用主窗口的任务状态与回调。"""

    def _games(self,page):
        """红藤牌局独立确认，出牌、局内构筑和结算领取分开控制。"""
        # 运行时整组收起下次草稿，不让已撤销的选项或另一端的草稿冒充本局设置。
        self._vine_local_note=self._vine_display=None
        self._vine_panel=tk.Frame(page,bg=page["bg"])
        card=self._card(self._vine_panel,"本次安排")
        self._vine_action=self._note(card,"",TEAL)
        self._vine_terms=self._note(card,"",INK)
        self._note(card,"任务结束后会显示下一局的设置。")
        self._vine_form=tk.Frame(page,bg=page["bg"])
        self._vine_form.pack(fill="x")
        card=self._card(self._vine_form,"牌局设置")
        row = self._row(card)
        label(row,"角色",10,INK,True).pack(side="left",padx=(0,8))
        self.chapter_control=self._combo(row,self.chapter_var,tasks.vine.vine_ui.CHAPTERS,12)
        self.chapter_control.pack(side="left")
        label(row, "包厢", 10, INK, True).pack(side="left", padx=(15,8))
        self.vine_control=self._combo(row,self.vine_var,("沿用当前",*tasks.vine.ROOM_CHOICES))
        self.vine_control.pack(side="left")
        self._toggle(card,self.vine_takeover,"接手当前牌局，不换角色和难度").pack(anchor="w")
        self.vine_run_hint=self._note(card,"",TEAL)
        # 图鉴和只选包厢放在同一行，让最小窗口的难度和接手选项都有足够宽度。
        actions=self._row(card)
        self.play_vine=self._btn(actions,"运行一局",lambda:self.start_standalone("vine"),style="Primary",symbol="play")
        self.play_vine.pack(side="left")
        self._btn(actions,"商店图鉴",self.open_catalog).pack(side="right",padx=(0,6))
        # 先排固定设置，最后显示随角色、构筑和宽度折行的说明，使勾选时后续按钮保持原位。
        card=self._card(self._vine_form,"结算与行程")
        row=self._row(card)
        self.collect_control=self._toggle(row,self.vine_collect,"本局获胜后领取一次",RED)
        self.collect_control.pack(side="left")
        self.finish_free_control=self._toggle(row,self.vine_finish_free,"结算后跳过奖励并退出")
        self.finish_free_control.pack(side="left",padx=(10,0))
        row=self._row(card)
        label(row,"每次消耗",10,INK,True).pack(side="left")
        self._combo(row,self.vine_amount,tuple(str(n) for n in tasks.receipts.VINE_TOPICS),5).pack(side="left",padx=(10,6))
        label(row,"点空闲行程",10,RED).pack(side="left")
        self._btn(row,"从结算页单领",self.claim_vine).pack(side="right")
        self._note(card,"跳过奖励仅限本次普通单局。前三间首通依次为 20、30、40 点。单独领取请从胜局结算页开始。")
        # 普通构筑保留用户当前选择。首局教学按指引单独处理，与普通构筑互斥。
        card=self._card(self._vine_form,"构筑与出牌")
        row=self._row(card)
        self.build_control=self._toggle(row,self.vine_build,"用本局线索构筑")
        self.build_control.pack(side="left")
        self.direction_control=self._combo(row,self.build_direction,tasks.direction.OPTIONS,9)
        self.direction_control.pack(side="left",padx=(10,0))
        self.lesson_control=self._toggle(self._row(card),self.vine_lessons,"首局教学 · 最多用 22 则线索")
        self.lesson_control.pack(side="left")
        row=self._row(card)
        label(row,"牌局失焦",10,INK,True).pack(side="left",padx=(0,8))
        self.focus_control=self._combo(row,self.vine_focus,VINE_FOCUS_MODES,16)
        self.focus_control.pack(side="left")
        self._note(card,"教学和行程领奖失焦即停。后台急停请在分身按 F9，或点「停止分身」。")
        # 角色和已有牌组决定默认选择。切换角色立即更新说明，不改变用户设置的手动方向。
        self.vine_role_note=self._note(card,"")
        self._vine_rendered=None
        self._refresh_vine()

    def open_catalog(self):
        """仅在任务空闲时显示一份图鉴，重复按键不会创建多个窗口。"""
        if self.busy:
            return
        if self.catalog is None:
            self.catalog=CatalogView(self)
        else:
            self.catalog.window.lift()

    def claim_vine(self):
        """从胜局统计或报价页独立发起一次领取，不运行其他勾选项。确认框默认取消。"""
        if self.busy or self.pending:
            return
        self.pending.append("vine_reward")
        self.begin()

    def _clear_vine_finish(self):
        """仅撤销尚未提交的离场选择，不修改已确认的本局设置。"""
        if self.vine_finish_free.get():
            self.vine_finish_free.set(False)

    @staticmethod
    def _vine_caption(key,options,amount):
        """只读已确认的牌局参数，返回操作和结算说明。金额来自本单，不取下拉框默认值。"""
        if key=="vine_reward":
            return "从结算页单领",f"领取一次，使用 {amount} 点空闲行程。"
        level=options["vine_level"]
        if options["resume"]:
            entry="接手本局"
        else:
            role=tasks.vine.vine_ui.CHAPTERS[options["vine_chapter"]]
            entry=role+" · "+(level or "沿用当前包厢")
        if options["tutorial_clues"]:
            return entry,"首局教学，最多用 22 则线索，不领行程奖励。"
        build=f"局内构筑（{options['build_direction']}）" if options["build_deck"] else "不使用本局线索构筑"
        if level==tasks.vine.vine_ui.ADVANCE:
            result="胜局跳过行程奖励，落败停止。"
        elif amount is not None:
            result=f"获胜后领取一次，使用 {amount} 点空闲行程。"
        elif options["vine_finish_free"]:
            result="结算后跳过奖励并退出，不消耗行程。"
        else:
            result="停在结算，不领行程奖励。"
        return entry,build+" · "+result

    def _vine_current(self,occupied):
        """执行端看本轮文字，主端看当前请求。查看器重连只有任务名时，不能猜测结算方式。"""
        if not self.busy:
            self._vine_local_note=None
            if occupied and self.desk.executor and self.desk.worker is not None:
                data=self.desk.executor.data
                if isinstance(data,dict) and data.get("key") in ("vine","vine_reward"):
                    return "正在准备红藤任务","核实游戏后显示本次安排。"
            return None
        if self.active not in ("vine","vine_reward"):
            return None
        if self.stop.is_set():
            return "正在收尾","请以右侧运行记录中的结果为准。"
        unknown=("设置未同步","请查看右侧运行记录。")
        if not self.desk.background:
            return self._vine_local_note or unknown
        command=self.desk.host.command
        detail=command.get("detail") if command and command.get("kind")=="job" else None
        if not detail or detail.get("key")!=self.active or not detail.get("settings") or "plan" not in detail:
            return unknown
        return self._vine_caption(self.active,detail["settings"],detail["plan"])

    def _refresh_vine(self,*,occupied=False):
        """同步牌局限制，返回推关状态及教学开关是否可用。"""
        # 指定高阶包厢时没有首局教学，切换后也不能沿用此前授权。接手只读当前局。
        takeover=self.vine_takeover.get()
        room=self.vine_var.get()
        role=self.chapter_var.get()
        advancing=not takeover and room==tasks.vine.vine_ui.ADVANCE
        roles=tasks.vine.vine_ui.CHAPTERS
        lessons_allowed=takeover or (room in ("沿用当前","I") and role in roles[:2])
        lessons=self.vine_lessons.get()
        if not lessons_allowed and lessons:
            self.vine_lessons.set(False)
            lessons=False
        collect=self.vine_collect.get()
        if (advancing or lessons) and collect:
            self.vine_collect.set(False)
            collect=False
        # 失焦续局不能带入教学或行程领奖。锁定下拉框时同步显示实际采用的停止策略。
        if collect or lessons:
            if self._vine_before_lock is None:
                self._vine_before_lock=self.vine_focus.get()
            if self.vine_focus.get()!=VINE_STOP:
                self.vine_focus.set(VINE_STOP)
        elif self._vine_before_lock is not None:
            self.vine_focus.set(self._vine_before_lock)
            self._vine_before_lock=None
        # 授权变化会同步触发主窗刷新。先按实际值撤权，再判断是否需要更新文案。
        amount=self.vine_amount.get() if collect else None
        finish=self.vine_finish_free.get()
        if finish and (occupied or advancing or collect or lessons):
            self.vine_finish_free.set(False)
            finish=False
        # 撤权照常完成。只在进入、退出红藤任务时切换容器，右栏复用同一份文案。
        display=self._vine_current(occupied)
        if display!=self._vine_display:
            if display:
                set_text(self._vine_action,display[0])
                set_text(self._vine_terms,display[1])
                if self._vine_display is None:
                    self._vine_form.pack_forget()
                    self._vine_panel.pack(fill="x")
            else:
                self._vine_panel.pack_forget()
                self._vine_form.pack(fill="x")
            self._vine_display=display
        if display:
            return advancing,lessons_allowed
        run=(takeover,advancing,lessons,collect,amount,finish)
        chapter=0 if takeover or role not in roles else roles.index(role)
        building=self.vine_build.get()
        direction=self.build_direction.get() if building else None
        strategy=(chapter,building,direction,lessons,lessons_allowed)
        if self._vine_rendered is None or self._vine_rendered[0][:2]!=(takeover,advancing):
            self.play_vine.configure(text="自动推关" if advancing else "接手本局" if takeover else "运行一局")
        if self._vine_rendered is None or self._vine_rendered[0]!=run:
            if advancing:
                hint="从未通过的关卡开始，胜局结算后跳过行程奖励，失败即停。"
            elif collect:
                hint=f"胜局仅领一次，消耗 {amount} 点空闲行程。"
            elif lessons:
                hint="按首局指引操作，不领行程奖励。"
            elif finish:
                destination="竞秘大厅或包厢列表" if takeover else "主菜单"
                hint=f"仅本局选「结算」，跳过行程奖励，返回{destination}。"
            else:
                hint="停在结算，不领行程奖励。遇到「红藤尽头」由你选择。"
            self.vine_run_hint.configure(text=hint,fg=RED if collect else TEAL)
        if self._vine_rendered is None or self._vine_rendered[1]!=strategy:
            opening=gambit_roles.describe(chapter) if chapter else "按实际角色调整出牌"
            if lessons:
                suffix="仅按教学指引购买，跳过普通商店。"
            elif building:
                if direction==tasks.direction.AUTO:
                    plan=gambit_roles.STYLES[chapter].shop if chapter else "按持有的知情者和拉格选方向。"
                else:
                    plan=f"优先{direction}，够分就出牌。"
                suffix="可购买、刷新、卖旧换新。"+plan
            else:
                suffix="不购买或换货。" if lessons_allowed else "不购买或换货。当前角色或包厢不支持首局教学。"
            self.vine_role_note.configure(text=opening+"。"+suffix)
        self._vine_rendered=(run,strategy)
        return advancing, lessons_allowed
