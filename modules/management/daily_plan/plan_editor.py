"""按角色切换今日计划。只管理编辑内容，运行、登录与实际奖励各走原入口。"""
from contextlib import closing
from dataclasses import dataclass,replace
import sqlite3

from modules.management.daily_plan.daily_plan import Plan
from modules.management.resources.book import Book
from modules.session.account import profiles as slots, vault
from modules.management.energy.page import _record_busy
from modules.recovery import retrying
from ui.widgets import label, set_text, DIM, TEAL, RED

_LOCAL="account_plan_load"
_ERRORS=(ValueError,TypeError,OSError,sqlite3.Error,RuntimeError)
_EMPTY=Plan(reserve=30,travel="boost")


def title(key,accounts):
    """备注和掩码只用于显示。保存、读取和复制都用完整匿名角色键。"""
    if key==slots.SINGLE:
        return "本机单号"
    if key==slots.UNASSIGNED:
        return "未选账号"
    if key in (slots.AUTO,slots.LEGACY_PLAN):
        return "升级前的常用计划"
    return accounts[key].display if key in accounts else "本机角色 "+key[-6:]


@dataclass(frozen=True)
class Unfinished:
    """只在当前窗口保留尚未填完的配置，不能写入账本或作为任务下发。"""
    rows:tuple
    values:tuple

    @classmethod
    def capture(cls,e):
        # 这些控件终生属于同一主窗。一次性用药、长期运行和登录凭据不在其中。
        fields=(e.reserve,e.cap,e.boost,e.drain,e.hotel_weekly,e.hotel_energy,e.hotel_continue,
                e.hotel_lead,*e.picks.values(),e.owner.prioritize,*e.owner.case_tiers.values(),
                *e.owner.case_counts.values())
        return cls(tuple(e.rows),tuple((var,var.get()) for var in fields))

    def restore(self,e):
        e.rows=list(self.rows)
        with e.owner._group_choices():
            for var,value in self.values:
                if var.get()!=value:
                    var.set(value)


class PlanEditor:
    """同一角色的读数和计时刷新不重载方案。编辑中的改动按角色暂存在本窗口。"""

    def __init__(self,editor):
        self.editor=editor
        self.key=None
        self.saved=None
        self.working={}
        self.accounts={}
        self.ready=False
        self.checked=False
        self.pending=False
        self.changing=False
        self.copied=False
        self.problem=False
        self.generation=0

    def toolbar(self,parent):
        self.badge=label(parent,"",9,TEAL,True,bd=0)
        self.badge.pack(side="left",padx=(6,0),fill="x",expand=True)

    def target(self):
        """本轮手选优先，其次实读，再用开机显示的角色预览。预览不能授权切号。"""
        e=self.editor
        if e.profile.get()==slots.SINGLE:
            return slots.SINGLE
        key=e.switch_account.owner if e.switch_account else e.live_key or (e.current_key if e.allow_cached else None)
        return key if slots.owner_mode(key)==slots.AUTO else slots.UNASSIGNED

    def caption(self):
        item=self.editor.switch_account
        return item.display if item and item.owner==self.key else title(self.key,self.accounts)

    def paint(self,plan=None):
        """复用首页本来就生成的试算快照。编辑状态不依赖额外的账本查询。"""
        if not self.key:
            return
        if self.problem:
            state,color="未读到，点载入重试",RED
        elif self.editor.expected:
            state,color="今日余项",DIM
        elif self.copied:
            state,color="已复制，待保存",TEAL
        elif plan is None or self.clean(plan)!=(self.saved or _EMPTY):
            state,color="未保存",TEAL
        elif self.saved is None:
            state,color="新计划",DIM
        else:
            state,color="已保存",TEAL
        name=self.caption()
        if len(name)>20:
            name=name[:7]+"…"+name[-10:]
        set_text(self.badge,name+"  ·  "+state)
        if self.badge.cget("fg")!=color:
            self.badge.configure(fg=color)

    @staticmethod
    def clean(plan):
        return replace(plan,stabilizers=0) if plan.stabilizers else plan

    def leave_remainder(self):
        """退出今日余项后复原同号的常用计划，不把未完成的次数保存成常用项。"""
        self.editor.expected=None
        self.editor.source_day=None
        self.key=None
        self.pending=True

    def remember(self):
        """手工未保存内容不落盘，退出或主动重载时放弃。临时余项和用药许可绝不进入常用方案。"""
        e=self.editor
        if not self.key or e.expected or self.problem:
            return
        try:
            plan=self.clean(e.snapshot())
        except ValueError:
            plan=Unfinished.capture(e)
        if self.copied or plan!=(self.saved or _EMPTY):
            self.working[self.key]=plan,self.copied
        else:
            self.working.pop(self.key,None)

    def current(self):
        """交给启动确认的只有编辑归属。未选角色的草稿和本机单号沿用原入口。"""
        if self.key!=self.target() or self.problem:
            raise ValueError("请等当前账号的计划载入后再运行。")
        return self.key if slots.owner_mode(self.key)==slots.AUTO else None

    def _names(self):
        try:
            self.accounts={a.owner:a for a in vault.accounts()}
        except ValueError as error:
            self.accounts={}
            self.editor.owner.ui_fault("计划账号名称",error,"账号备注暂不可用，计划按本机角色显示。")

    def _read(self,key):
        """只有角色变化或本人手动载入才打开计划记录。先关只读连接，再做一次性升级。"""
        mode=self.editor.profile.get()
        first=mode==slots.AUTO and not self.checked
        if first:
            self._names()
        try:
            slots.book_path(mode).stat()
        except FileNotFoundError:
            return None
        with closing(Book(readonly=True,profile=mode,nowait=True)) as book:
            if first:
                keys=book.draft_keys()
                if slots.AUTO in keys and slots.LEGACY_PLAN not in keys:
                    # 老版共用一份方案。只分给升级时已有的角色，今后新角色可以主动复制。
                    owners=tuple(self.accounts)
                else:
                    self.checked=True
            if not first or self.checked:
                return book.draft(key)
        with closing(Book(profile=mode)) as book:
            try:
                book.split_shared_draft(owners)
            except ValueError as error:
                # 一份无法解析的旧计划不影响其他角色原有的独立记录。
                self.editor.owner.ui_fault("导入旧计划",error,"升级前的计划格式异常，已保留原件。仍可使用个人计划。")
            self.checked=True
            return book.draft(key)

    def _stop_retry(self):
        self.generation+=1
        ui=self.editor.owner
        token=ui.timers.pop(_LOCAL,None)
        if token is not None:
            ui.root.after_cancel(token)

    def edited(self):
        """手动载入后用户又改了内容，先前安排的补读失效。"""
        if not self.changing and _LOCAL in self.editor.owner.timers:
            self._stop_retry()

    def follow(self,*,reload=False,attempt=0):
        """只在角色改变时换编辑内容。运行回执到达时先存意向，界面解锁再一次性应用。"""
        e=self.editor
        ui=e.owner
        if not self.ready or self.changing or ui.offline or ui.closing:
            return
        key=self.target()
        if not reload and not attempt and key==self.key:
            self.pending=False
            return
        if not e.unlocked():
            self.pending=True
            return
        self.pending=False
        self._stop_retry()
        changing=key!=self.key
        if changing:
            self.remember()
        try:
            saved=self._read(key)
        except _ERRORS as error:
            # 锁定只影响加载，不能让旧角色的内容贴到新角色名下。仅在同一选择下按公共间隔补读。
            if changing:
                self._apply(key,None,_EMPTY,problem=True)
            if not attempt:
                ui.ui_fault("载入角色计划",error,"个人计划暂时读不到，原存档已保留。")
            delay=retrying.retry_delay(attempt+1) if _record_busy(error) else None
            if delay is not None:
                generation=self.generation
                def again():
                    if generation==self.generation and self.target()==key and not ui.closing:
                        self.follow(reload=reload,attempt=attempt+1)
                ui._schedule(_LOCAL,delay*1000,again)
            else:
                e.alert("无法读取计划，原存档已保留。请点「载入」重试。")
            return
        if reload and not changing and saved is None and not self.problem and not self.copied:
            e.alert("当前账号还没有保存计划，可从其他账号复制。")
            return
        if reload:
            self.working.pop(key,None)
        plan,copied=self.working.get(key,(saved or _EMPTY,False))
        self._apply(key,saved,plan,copied=copied)
        if reload:
            ui.log("已载入本机保存的计划，未启动任务。")

    def _apply(self,key,saved,plan,*,copied=False,problem=False):
        e=self.editor
        self.changing=True
        try:
            if self.key!=key and not e.waiting():
                e.long_mode.set(False)
                e.long_changed()
            self.key,self.saved,self.copied,self.problem=key,saved,copied,problem
            e.load_plan(plan)
        finally:
            self.changing=False

    def save(self):
        e=self.editor
        if not e.unlocked() or not self.ready:
            return
        if e.expected:
            e.alert("正在查看今日余项，常用计划已保留。点「载入」可回到本账号的计划。")
            return
        if self.key!=self.target() or self.problem:
            e.alert("账号计划还没读完，请先载入原计划。")
            return
        try:
            plan=self.clean(e.snapshot())
        except ValueError as error:
            e.alert(str(error))
            return
        try:
            with closing(Book(profile=e.profile.get())) as book:
                book.save_draft(self.key,plan)
            self._stop_retry()
            self.saved=plan
            self.copied=False
            self.working.pop(self.key,None)
            e.alert()
            self.paint(plan)
            e.owner.log("本机草稿已保存，选择角色后可复制。" if self.key==slots.UNASSIGNED else
                        "当前账号的计划已保存，其他账号不变。")
        except _ERRORS as error:
            e.owner.ui_fault("保存角色计划",error,"未能保存本机计划，原记录已保留。")
            e.alert("无法保存计划，请检查本机记录。")

    def copy(self):
        """选择来源、预览、填入当前编辑区。点保存前不写入任一角色的计划。"""
        e=self.editor
        if not self.ready or not e.unlocked() or self.key!=self.target():
            return
        if e.profile.get()!=slots.AUTO:
            e.alert("打开「识别 UID」后可在不同角色之间复制计划。")
            return
        if self.problem:
            e.alert("请先载入当前账号的计划。")
            return
        self._names()
        choices=[]
        try:
            if slots.PATH.is_file():
                with closing(Book(readonly=True,nowait=True)) as book:
                    for owner in book.draft_keys():
                        if owner==self.key or owner==slots.AUTO:
                            continue
                        try:
                            plan=book.draft(owner)
                        except ValueError as error:
                            e.owner.ui_fault("读取复制来源",error,"一份计划格式不符，已保留原件并跳过。")
                            continue
                        if plan is not None:
                            choices.append((owner,title(owner,self.accounts),plan))
        except _ERRORS as error:
            e.owner.ui_fault("打开复制计划",error,"无法读取来源，已保留当前计划。")
            return
        if not choices:
            e.alert("还没有其他账号的已保存计划。")
            return
        from ui.plan_copy import show
        choices.sort(key=lambda row:row[0] in (slots.LEGACY_PLAN,slots.UNASSIGNED))
        key=self.key
        def accept(plan):
            if self.key!=key or key!=self.target() or not e.unlocked():
                e.alert("当前角色已变化，请重新选择复制来源。")
                return
            self._stop_retry()
            self._apply(key,self.saved,plan,copied=True)
            e.owner.log("已复制到当前编辑区，点「保存」后才会更新本账号计划。")
        show(e.owner.root,self.caption(),choices,accept)
