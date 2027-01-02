"""账号页的轮换列表。只在进入页面时读本机资料，执行和确认统一交给主窗口。"""
from dataclasses import replace
import time
import tkinter as tk
from tkinter import ttk

from modules.management.daily_plan import rotation as rot
from modules.management.resources import energy_clock as ec
from modules.management.resources.readings import CASE_COST
from ui import desk_theme as theme
from ui.widgets import label, fit_wrap, set_text, DIM, FONT, INK, TEAL


def _summary(plan):
    """标明已保存的副本、周本和行程。预算是计划值，不是本次实际扣费。"""
    if plan is None:
        return "尚未保存计划"
    items=[]
    if plan.rows:
        items.append(f"副本 {len(plan.rows)} 项")
    if plan.rows or plan.hotel_energy:
        fixed=all(r.runs is not None for r in plan.rows) and not plan.hotel_energy
        items.append(("预计" if fixed else "最多")+f" {plan.spend_limit} 体力")
    if plan.cases:
        times=sum(c.runs for c in plan.cases)
        items.append(f"周本 {times} 次最多 {times*CASE_COST} 体力")
    if plan.hotel_weekly:
        items.append("旅馆周奖")
    if plan.rows or plan.cases or plan.hotel_energy:
        items.append(f"保留 {plan.reserve}")
    if not items:
        items.append("日常")
    items.append({"off":"不用行程","boost":"行程补活跃","drain":"清空行程"}[plan.travel])
    return " · ".join(items)


def _check(parent,text,variable,command):
    """动态行由本页管理启用状态，移除行时不在主窗口控件列表里留下失效引用。"""
    return tk.Checkbutton(parent,text=" "+text,variable=variable,command=command,
                          image=theme.icon(parent,"unchecked",TEAL,20),
                          selectimage=theme.icon(parent,"checked",TEAL,20),compound="left",
                          indicatoron=False,bd=0,padx=0,pady=2,font=(FONT,-13),fg=INK,
                          bg=parent["bg"],selectcolor=parent["bg"],activebackground=theme.LIGHT,
                          disabledforeground=DIM,highlightthickness=1,highlightcolor=TEAL,
                          highlightbackground=parent["bg"],anchor="w",takefocus=True,cursor="hand2")


def _enable(widget,allowed):
    state="normal" if allowed else "disabled"
    if str(widget.cget("state"))!=state:
        widget.configure(state=state)


class _Row:
    """参与勾选和当前编辑行分别控制。排序只移动原控件，瓶数始终属于原账号。"""

    def __init__(self,panel,row,amount):
        self.row=row
        self.token=row.account.token
        self.join=tk.BooleanVar(panel.table,row.enabled)
        self.amount=tk.StringVar(panel.table,amount)
        self.frame=tk.Frame(panel.table,bg=theme.QUIET,padx=7,pady=4)
        self.frame.columnconfigure(0,weight=1)
        top=tk.Frame(self.frame,bg=theme.QUIET)
        top.grid(row=0,column=0,sticky="ew")
        self.check=_check(top,"参与",self.join,lambda:panel._participate(self))
        self.check.pack(side="left",padx=(0,6))
        self.name=fit_wrap(tk.Radiobutton(
            top,variable=panel.index,indicatoron=False,command=panel.refresh,
            font=(FONT,-14,"bold"),fg=INK,bg=theme.QUIET,selectcolor=theme.LIGHT,
            activebackground=theme.LIGHT,disabledforeground=DIM,anchor="w",justify="left",
            wraplength=270,padx=5,pady=3,bd=0,highlightthickness=1,highlightcolor=TEAL,
            highlightbackground=theme.QUIET,takefocus=True,cursor="hand2"),inset=14)
        self.name.pack(side="left",fill="x",expand=True)
        readings=tk.Frame(self.frame,bg=theme.QUIET)
        readings.grid(row=1,column=0,sticky="ew",pady=(2,0))
        values=label(readings,f"体力 {row.balance}     活跃 {row.activity}",10,INK,bd=0)
        values.pack(side="left")
        self.values=values
        self.balance,self.activity=row.balance,row.activity
        status=fit_wrap(label(readings,row.status,9,theme.SLATE,True,bd=0,wraplength=128))
        status.configure(anchor="e",justify="right")
        self.status=status
        status.pack(side="right",fill="x",expand=True,padx=(5,0))
        bottom=tk.Frame(self.frame,bg=theme.QUIET)
        bottom.grid(row=2,column=0,sticky="ew",pady=(3,0))
        label(bottom," 瓶",9,DIM,bd=0).pack(side="right")
        self.entry=ttk.Entry(bottom,textvariable=self.amount,width=4,justify="center",font=(FONT,-14))
        self.entry.pack(side="right",ipady=1)
        self.entry.bind("<KeyRelease>",panel.clear_warning)
        label(bottom,"本次用药 ",9,DIM,bd=0).pack(side="right",padx=(6,0))
        if row.plan and row.today is None:
            detail="今日无需续跑 · 原计划已保存"
        elif row.today!=row.plan:
            if not row.today.rows and not row.today.cases and not row.today.hotel_weekly:
                detail="仅复查日常 · 不重打已结算的挑战"
            else:
                detail="今日剩余 · "+_summary(row.today)
        else:
            detail=_summary(row.plan)
        summary=fit_wrap(label(bottom,detail,9,DIM,bd=0,wraplength=222))
        summary.pack(side="left",fill="x",expand=True)
        for item in (values,status,summary):
            item.configure(cursor="hand2")
            item.bind("<Button-1>",lambda event:self.name.invoke())
        self.entry.bind("<FocusIn>",lambda event:self.name.invoke())

    def position(self,index):
        """Tk 只看到行号和已脱敏的显示名，内部选择号不用于控件名、表单值或提示。"""
        self.frame.grid(row=index,column=0,sticky="ew",pady=(0,5))
        self.name.configure(value=index,text=f"{index+1:02}   {self.row.account.display}")


class Panel:
    """主窗口负责进入页面时调用 show，任务占用状态变化时只调用 refresh。"""

    def __init__(self,app,parent):
        self.app=app
        self.rows=[]
        self.prefs=None
        self.loaded_day=None
        self.live={}
        self._painted=None
        self.index=tk.IntVar(parent,-1)
        self.options={}
        self.toggles=[]
        head=theme.surface(parent,"Blush",inset=12,pady=9,gap=9)
        title=tk.Frame(head,bg=head["bg"])
        title.pack(fill="x")
        label(title,"多账号轮换",12,INK,True,bd=0).pack(side="left")
        self._option(title,"enabled","今日计划默认轮换").pack(side="right")
        actions=tk.Frame(head,bg=head["bg"])
        actions.pack(fill="x",pady=(7,5))
        self.run=theme.action(actions," 轮换运行",lambda:self._begin(False),style="Primary",symbol="play")
        self.read=theme.action(actions," 轮换读体力",lambda:self._begin(True),style="Glass",symbol="refresh")
        self.run.pack(side="left",expand=True,fill="x",padx=(0,6))
        self.read.pack(side="left",expand=True,fill="x")
        rules=tk.Frame(head,bg=head["bg"])
        rules.pack(fill="x")
        for key,text in (("current_first","优先当前号"),("skip_errors","可跳过异常时继续"),
                         ("return_first","结束切回初始号")):
            self._option(rules,key,text).pack(side="left",expand=True,anchor="w")
        self.hint=fit_wrap(label(head,"",9,DIM,bd=0,wraplength=340))
        self.hint.pack(fill="x",pady=(4,0))

        body=theme.surface(parent,inset=12,pady=9)
        bar=tk.Frame(body,bg=body["bg"])
        bar.pack(fill="x",pady=(0,6))
        self.count=label(bar,"参与轮换",10,INK,True,bd=0)
        self.count.pack(side="left")
        self.down=theme.action(bar,"下移",lambda:self._move(1),style="Plain",pad=(8,4))
        self.up=theme.action(bar,"上移",lambda:self._move(-1),style="Plain",pad=(8,4))
        self.down.pack(side="right")
        self.up.pack(side="right",padx=(0,5))
        self.table=tk.Frame(body,bg=body["bg"])
        self.table.columnconfigure(0,weight=1)
        self.table.pack(fill="x")
        tools=tk.Frame(body,bg=body["bg"])
        tools.pack(fill="x",pady=(2,4))
        self.tools=[]
        for i,(text,action) in enumerate((("编辑计划","edit"),("复制计划","copy"),
                                          ("账号资料","manage"),("新增账号","new"))):
            btn=theme.action(tools,text,lambda key=action:self._open(key),
                             style="Soft" if i<2 else "Plain",pad=(5,6))
            btn.pack(side="left",fill="x",expand=True,padx=(4 if i else 0,0))
            self.tools.append(btn)
        note=fit_wrap(label(body,"点账号选择编辑对象。体力和活跃来自本机记录。用药填本次最多瓶数，留空或 0 不用。",9,DIM,wraplength=340))
        note.pack(fill="x")
        self.refresh()

    def _option(self,parent,key,text):
        var=self.options[key]=tk.BooleanVar(parent,False)
        item=_check(parent,text,var,self._save)
        self.toggles.append(item)
        return item

    def _available(self,profile=None):
        editor=self.app.editor
        if profile is None:
            profile=editor.profile.get()
        return (not self.app.offline and editor.unlocked() and not editor.waiting()
                and profile==ec.AUTO)

    def show(self):
        """只读一次。同一账号保留未提交的输入，换绑定、退出参与或更改计划后不继承用药。"""
        selected=self.index.get()
        token=self.rows[selected].token if 0<=selected<len(self.rows) else None
        previous={r.token:(r.row.plan,r.amount.get()) for r in self.rows if r.join.get()}
        try:
            self.loaded_day=ec.day(int(time.time()))
            rows,prefs=rot.load()
        except Exception as error:
            self.app.ui_fault("轮换列表",error,"账号和计划未读清，请重新进入账号管理。")
            rows,prefs=(),None
        for item in self.rows:
            item.frame.destroy()
        self.rows=[]
        self.prefs=prefs
        for key,var in self.options.items():
            var.set(getattr(prefs,key) if prefs is not None else False)
        for i,row in enumerate(rows):
            plan,amount=previous.get(row.account.token,(None,"0"))
            item=_Row(self,row,amount if row.enabled and row.today and row.today.rows and plan==row.plan else "0")
            item.position(i)
            if self.app.active=="rotation" and row.account.owner in self.live:
                set_text(item.status,self.live[row.account.owner])
            self.rows.append(item)
        self.index.set(next((i for i,r in enumerate(self.rows) if r.token==token),0 if self.rows else -1))
        self._painted=None
        self.refresh()
        if prefs is not None:
            self.app.rotation_preferences_changed(prefs)

    def refresh(self):
        """不重读账号、计划或游戏。执行中锁住列表，不改动已提交的安排。"""
        profile=self.app.editor.profile.get()
        ready=self._available(profile) and self.prefs is not None
        index=self.index.get()
        # 行、顺序与勾选只在 show 或保存时改变。主窗口的日常刷新无须遍历每个账号。
        state=(ready,index,profile)
        if state==self._painted:
            return
        count=sum(item.join.get() for item in self.rows)
        set_text(self.count,f"已勾选 {count} / {len(self.rows)} 个账号")
        if self.prefs is None:
            hint="请重新进入账号管理，核对本机记录。"
        elif profile!=ec.AUTO:
            hint="请在今日计划打开「识别 UID」后再管理轮换。"
        elif not self.rows:
            hint="点「新增账号」添加第一个角色，再为它保存计划。"
        elif not count:
            hint="请勾选要参与轮换的账号。"
        else:
            hint="每号使用各自已保存的计划。轮换读体力不执行计划，也不用药。"
        self.hint.configure(fg=DIM)
        set_text(self.hint,hint)
        for button in self.toggles:
            _enable(button,ready)
        for button in (self.run,self.read):
            _enable(button,ready and count)
        _enable(self.up,ready and index>0)
        _enable(self.down,ready and 0<=index<len(self.rows)-1)
        for button in self.tools:
            _enable(button,ready and (button is self.tools[-1] or index>=0))
        for item in self.rows:
            _enable(item.check,ready)
            _enable(item.name,ready)
            _enable(item.entry,ready and item.join.get() and item.row.today and item.row.today.rows)
        self._painted=state

    def clear_warning(self,event=None):
        if self.hint.cget("fg")!=DIM:
            self._painted=None
            self.refresh()

    def member(self,owner,state):
        """在角色开始和收尾时才改状态。列表展示不决定重试、切号或消费。"""
        self.live[owner]=state
        for item in self.rows:
            if item.row.account.owner==owner:
                set_text(item.status,state)
                break

    def readings(self,key,reading,meter):
        """直接复用原任务通知，不为刷新列表再读账本或抓图。"""
        for item in self.rows:
            if item.row.account.owner!=key:
                continue
            if reading is not None:
                item.balance="待核" if reading.pending else f"{reading.value}/240"
            if meter is not None and meter.score is not None:
                item.activity=f"{meter.score}/100"
            set_text(item.values,f"体力 {item.balance}     活跃 {item.activity}")
            break

    def _participate(self,item):
        self.index.set(self.rows.index(item))
        if not item.join.get():
            item.amount.set("0")
        self._save()

    def _move(self,step):
        i=self.index.get()
        if not self._available() or i<0 or not 0<=i+step<len(self.rows):
            return
        self.rows[i],self.rows[i+step]=self.rows[i+step],self.rows[i]
        self.rows[i].position(i)
        self.rows[i+step].position(i+step)
        self.index.set(i+step)
        self._save()

    def _save(self):
        """只保存顺序、勾选和四个选项。写入失败重读实际结果，不重复写入。"""
        if not self._available() or self.prefs is None:
            self.show()
            return
        prefs=replace(self.prefs,**{key:var.get() for key,var in self.options.items()})
        ordered=tuple((r.token,r.join.get()) for r in self.rows)
        try:
            rot.save_preferences(ordered,prefs)
        except Exception as error:
            self.app.ui_fault("轮换设置",error,"轮换设置保存未确认，正在重新核对本机记录。")
            self.show()
            return
        self.prefs=prefs
        self._painted=None
        self.refresh()
        self.app.rotation_preferences_changed(prefs)

    def _open(self,action):
        if not self._available():
            return
        if action=="new":
            self.app.rotation_manage()
            return
        i=self.index.get()
        if 0<=i<len(self.rows):
            account=self.rows[i].row.account
            if action=="manage":
                self.app.rotation_manage(account)
            else:
                self.app.rotation_edit(account,copy=action=="copy")

    def _begin(self,read_only):
        if self._available() and self.prefs is not None:
            self.app.begin_rotation(read_only=read_only)

    def selection(self,read_only=False):
        """按可见顺序返回本轮选择。只读查询完全忽略瓶数，错误交主窗口统一提示。"""
        if self.prefs is None:
            raise ValueError("请先到账号管理核对轮换列表。")
        chosen=[]
        for i,item in enumerate(self.rows):
            if not item.join.get():
                continue
            amount=0
            if not read_only and item.row.today and item.row.today.rows:
                text=item.amount.get().strip() or "0"
                try:
                    if not text.isdecimal():
                        raise ValueError
                    amount=int(text)
                except ValueError:
                    self.index.set(i)
                    item.entry.focus_set()
                    item.entry.selection_range(0,"end")
                    raise ValueError(f"请为第 {i+1} 个账号填写整数瓶数，留空或 0 表示不用药。") from None
            chosen.append((i+1,item.token,amount))
        if not chosen:
            raise ValueError("请至少勾选一个参与轮换的账号。")
        return tuple(chosen),self.prefs

    def clear_medicine(self):
        """本次用药提交后由主窗口统一清零，不写入偏好或计划。"""
        for item in self.rows:
            if item.amount.get()!="0":
                item.amount.set("0")
