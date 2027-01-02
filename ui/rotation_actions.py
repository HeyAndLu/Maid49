"""轮换页的确认和入口。只使用已经保存的各号方案，不把当前编辑区套给其他账号。"""
from dataclasses import replace
import time
import tkinter as tk
from tkinter import ttk

from modules.management.daily_plan import rotation as rot
from modules.management.resources import energy_clock as ec
from ui import accounts, desk_theme as theme
from ui.rotation import Panel
from ui.widgets import label, DIM, INK, TEAL, RED, PAPER, FONT


def _details(plan):
    """逐项列出本号范围和一次性道具授权，不补写任何未选择的行。"""
    from modules.hotel.hotel_routes import lead_notice
    from modules.management.daily_plan.today_ui import FREE
    lines=[]
    for row in plan.cases:
        from modules.dungeon import tiers
        lines.append(f"重案 · {row.name} · {tiers.title(row.tier)} · 本周目标 {row.runs} 次")
    for row in plan.rows:
        lines.append(row.describe())
    if plan.hotel_weekly:
        lines.append("旅馆周报酬 · 补至 3000 分，领取免费周奖"+
                     ("，可用剩余预算领取启示" if plan.hotel_energy else "，补分不花体力"))
    if plan.has_hotel:
        lines.append(lead_notice(plan.hotel_lead)+(" 同号先续局，接手失败重开。" if plan.hotel_continue else " 有旧局时结束并重开。"))
    cost=plan.spend_limit+sum(c.runs*ec.CASE_COST for c in plan.cases)
    medicine=f"本次最多用 {plan.stabilizers} 瓶现有体力药" if plan.stabilizers else "不用药"
    travel={"boost":"活跃不足补咖啡，最多 10 行程","drain":"清空行程，最多 300","off":"保留行程"}[plan.travel]
    lines.append(f"最多 {cost} 体力 · 保留 {plan.reserve} · {medicine} · {travel}")
    lines.append("、".join([FREE[k] for k in plan.steps if k in FREE]+["漫游和足迹"]))
    return lines


def _confirm(app,rows,entries,batch,settings,omitted):
    """一次确认整轮。长名单可滚动，默认焦点留给取消。只向本人展示备注和尾号。"""
    win=tk.Toplevel(app.root)
    win.withdraw()
    win.transient(app.root)
    win.title("确认账号轮换")
    win.configure(bg=PAPER,padx=18,pady=15)
    remote=bool(app.desk.background or app.desk.lease is not None)
    mode="分身" if remote else "前台"
    action="只读体力" if batch.read_only else "按各号已保存的计划执行"
    title=f"{mode} · {len(entries)} 个账号 · {action}"
    label(win,title,13,INK,True,bd=0).pack(fill="x")
    order=["优先当前号" if batch.current_first else "按列表顺序",
           "可恢复的单号异常不影响下一号" if batch.skip_errors else "异常后不继续轮换",
           "结束切回名单内的初始号" if batch.return_first else "停留在最后执行的账号"]
    label(win,"  ·  ".join(order),9,DIM,bd=0).pack(fill="x",pady=(4,10))
    foot=tk.Frame(win,bg=PAPER)
    foot.pack(side="bottom",fill="x",pady=(11,0))
    body=tk.Frame(win,bg=PAPER)
    body.pack(fill="both",expand=True)
    view=tk.Text(body,wrap="char",font=(FONT,-15),bg=theme.QUIET,fg=INK,bd=0,padx=11,pady=9,
                 spacing2=3,spacing3=3,relief="flat",width=68,height=10)
    scroll=ttk.Scrollbar(body,orient="vertical",command=view.yview)
    view.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right",fill="y")
    view.pack(fill="both",expand=True)
    view.tag_configure("account",foreground=TEAL,font=(FONT,-16,"bold"),spacing1=4)
    view.tag_configure("notice",foreground=DIM)
    for item in entries:
        row=rows[item.token]
        view.insert("end",f"{item.number:02d}   {row.account.display}"+("" if batch.read_only else "   ·   "+row.status)+"\n","account")
        if item.plan:
            if row.today is None:
                view.insert("end","本号今日无需续跑，不再挑战或消耗资源。\n")
            else:
                if row.today!=row.plan:
                    detail=("只续本号以下安排" if row.today.rows or row.today.cases or row.today.hotel_weekly
                            else "仅复查日常，不再消耗体力")
                    view.insert("end",detail+"，已结算的挑战不重做。\n","notice")
                preview=replace(row.today,stabilizers=item.plan.stabilizers if row.today.rows else 0)
                for line in _details(preview):
                    view.insert("end",line+"\n")
        if batch.read_only or row.today is not None:
            view.insert("end",row.account.route+"\n","notice")
        view.insert("end","\n")
    if omitted:
        view.insert("end","未存有效计划，本轮跳过   "+"、".join(omitted)+"\n","notice")
    if batch.read_only:
        view.insert("end","只更新各账号的体力和恢复时间，不执行日常、不领奖、不用药。\n")
    else:
        pending=[rows[e.token].today for e in entries if rows[e.token].today is not None]
        view.insert("end","同日同计划会跳过已完成的挑战。"+("有月卡时领取当天一份。" if pending and settings.auto_monthly else "")+"\n")
        if (any(p.rows for p in pending) and settings.battle.style=="配队"
                or any(p.cases for p in pending) and app.case_style.get()=="配队"):
            view.insert("end","配队会关闭游戏内自动切人和自动大招。\n")
    view.insert("end","需要切号时会正常退出并用官方启动器重进。更新和真人验证请本人处理。自动操作有账号风险。","notice")
    view.configure(state="disabled")
    approved=False
    def accept():
        nonlocal approved
        approved=True
        win.destroy()
    go=theme.action(foot," 开始轮换",accept,style="Primary",symbol="play")
    go.pack(side="right")
    cancel=theme.action(foot,"取消",win.destroy,style="Plain")
    cancel.pack(side="right",padx=7)
    label(foot,"在分身按 F9 或点「停止分身」结束整轮" if remote else "会使用键鼠，按 F9 停止整轮",
          9,DIM,bd=0).pack(side="left")
    win.bind("<Escape>",lambda event:win.destroy())
    win.bind("<F9>",lambda event:win.destroy())
    win.update_idletasks()
    width=min(max(650,win.winfo_reqwidth()),app.root.winfo_screenwidth()-40)
    height=min(490 if batch.read_only and len(entries)<=2 else 710,app.root.winfo_screenheight()-85)
    x=max(0,app.root.winfo_rootx()+(app.root.winfo_width()-width)//2)
    y=max(0,app.root.winfo_rooty()+(app.root.winfo_height()-height)//2)
    win.geometry(f"{width}x{height}+{x}+{y}")
    win.deiconify()
    win.grab_set()
    cancel.focus_set()
    app.root.wait_window(win)
    return approved


class RotationActions:
    def _rotation_panel(self):
        self.rotation_progress="正在准备账号轮换"
        self._rotation_default=False
        self.rotation_panel=Panel(self,self.pages["accounts"])

    def load_rotation_preference(self):
        if self.offline:
            return
        try:
            _,prefs=rot.preferences()
            self.rotation_preferences_changed(prefs)
        except Exception as exc:
            self.ui_fault("轮换设置",exc,"没有读到轮换偏好，本次默认使用当前账号。")

    def rotation_preferences_changed(self,prefs):
        """首次打开或本人改变默认值时才切换范围。重新查看列表不撤销手选对象。"""
        if self._rotation_default==prefs.enabled:
            return
        self._rotation_default=prefs.enabled
        e=self.editor
        if prefs.enabled and e.profile.get()==ec.AUTO:
            e.scope.set("全部参与轮换")
        elif e.scope.get()=="全部参与轮换":
            e.scope.set("指定账号" if e.switch_account else "当前账号")
        if self.current_page=="today":
            e.paint_rail()

    def choose_rotation_scope(self,event=None):
        e=self.editor
        if not e.unlocked():
            return
        value=e.scope.get()
        if value=="当前账号":
            accounts.choose(e,None)
        elif value=="指定账号":
            e.scope.set("指定账号" if e.switch_account else "当前账号")
            accounts.open_accounts(e)
        elif e.profile.get()!=ec.AUTO or e.waiting():
            e.scope.set("指定账号" if e.switch_account else "当前账号")
            e.alert("请先开启识别 UID 并结束原等待计划，再使用轮换。")
        e.paint_rail()

    def rotation_manage(self,account=None):
        """沿用已有资料编辑窗口。定位一行不等于把它指定为运行目标。"""
        def again():
            if not self.closing and self.current_page=="accounts":
                self.rotation_panel.show()
        accounts.open_accounts(self.editor,initial=account,create=account is None,on_close=again)

    def rotation_edit(self,account,*,copy=False):
        accounts.choose(self.editor,account)
        self.select_page("today")
        if copy:
            self.editor.plans.copy()

    def begin_rotation(self,read_only=False):
        """冻结本机各号方案。前后台只在 app.start 分流，此前不进行游戏输入。"""
        e=self.editor
        if not e.unlocked() or e.waiting() or not self.input_ready():
            return
        if e.profile.get()!=ec.AUTO:
            e.alert("账号轮换需要打开识别 UID。")
            return
        panel=self.rotation_panel
        day=ec.day(int(time.time()))
        if self.current_page!="accounts" or panel.prefs is None or panel.loaded_day!=day:
            panel.show()
        try:
            selection,prefs=panel.selection(read_only)
            panel.clear_warning()
            rows={r.token:r.row for r in panel.rows}
            entries=[]
            omitted=[]
            for number,token,amount in selection:
                row=rows[token]
                if not read_only and row.plan is None:
                    omitted.append(row.account.display)
                    continue
                medicine=amount if row.today and row.today.rows else 0
                plan=None if read_only else replace(row.plan,stabilizers=medicine)
                entries.append(rot.Entry(token,plan,number))
            if not entries:
                raise ValueError("勾选的账号还没有保存计划。选中一行，点「编辑计划」并保存后再运行。")
            batch=rot.Batch(tuple(entries),read_only,prefs.current_first,prefs.skip_errors,prefs.return_first)
            battle=any(item.plan and item.plan.rows for item in entries)
            settings=replace(self.settings_for("energy_read" if read_only else "sequence",with_battle=battle),
                             switch_id="",plan_owner=None,required_profile=None,profile=ec.AUTO,
                             focus_game=self.focus_game.get(),footprints=not read_only,
                             auto_monthly=not read_only and self.auto_monthly.get())
        except ValueError as error:
            if self.current_page!="accounts":
                self.select_page("accounts")
            panel.hint.configure(text=str(error),fg=RED)
            self.log(str(error),True)
            return
        consent=self.confirmation_scope()
        try:
            approved=_confirm(self,rows,entries,batch,settings,omitted)
        finally:
            if not self._destroyed and not read_only:
                panel.clear_medicine()
        if (not approved or not self.confirmation_current(consent) or not e.unlocked()
                or e.profile.get()!=ec.AUTO or e.waiting()):
            return
        self.reset_selection()
        self.start("rotation",plan=batch,settings=settings,authorized_day=day)
