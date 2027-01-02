"""今日计划的本地账号选择器。打开、改备注和保存都不会启动游戏。"""
import tkinter as tk
from tkinter import ttk,messagebox
from dataclasses import replace
import time
from modules.management.resources.readings import day

from modules.session.account import vault,profiles
from ui import desk_theme as theme
from ui.widgets import label,FONT,INK,DIM,PAPER,TEAL,RED


def choose(editor,account):
    """切换本轮目标时撤销原号余项和用药许可，自动恢复新目标的编辑内容。"""
    old=editor.switch_account
    if old!=account:
        editor.stabilizers.set("0")
        if editor.expected and (account is None or account.owner!=editor.expected):
            editor.plans.leave_remainder()
        editor.switch_account=account
        if account and account.owner!=editor.live_key:
            # 只把已选择的目标用于显示，不将选择动作当作游戏实读，也不沿用原号的余项权限。
            editor.live_key=None
            editor.allow_cached=False
        elif account is None and editor.live_key is None:
            # 取消指定后恢复本机最后实读的展示，不能把刚预览的角色当作当前登录。
            editor.allow_cached=True
        editor._cancel_local_read()
        editor._read_records(None,None,0)
    if account is None:
        editor.account_line.pack_forget()
    else:
        detail="列表优先，账密备用" if account.saved else "按列表切换" if account.label else "仅核对 UID"
        editor.account_line.configure(text="今日计划目标  ·  "+account.display+"    "+detail)
        if not editor.account_line.winfo_manager():
            editor.account_line.pack(fill="x",after=editor.account_top,pady=(0,3))
    if account:
        editor.plans.accounts[account.owner]=account
    editor.scope.set("指定账号" if account else "当前账号")
    editor.update()


def read_selection(editor,key,item,*,window=None,finish=None):
    """管理页和首页的指定账号查询共用一次确认。没有指定账号时仍由原刷新入口处理。"""
    ui=editor.owner
    if key not in profiles.BOUND_READS or not item or not editor.unlocked() or editor.profile.get()!=profiles.AUTO:
        return
    waiting=editor.waiting()
    if waiting and getattr(getattr(getattr(ui,"waiting",None),"outcome",None),"account",None)!=item.owner:
        text="等待计划仍在使用原账号。结束等待后可以切换。"
        if window is None:
            editor.alert(text)
        else:
            messagebox.showinfo("账号仍在使用",text,parent=window)
        return
    if not ui.input_ready():
        return
    choice=ui.confirmation_scope()
    prior=editor.switch_account
    today=day(int(time.time()))
    name="体力" if key=="energy_read" else "行程"
    try:
        settings=replace(ui.settings_for(key),profile=profiles.AUTO,auto_monthly=False,
                         switch_id="" if waiting else item.token)
    except ValueError as error:
        editor.alert(str(error))
        return
    route="沿用等待计划的角色，不切换。" if waiting else item.route
    where="在分身中" if ui.desk.background else ""
    text=item.display+"\n"+route+f"\n{where}读取{name}，不做日常或领奖。F9 停止。"
    if not messagebox.askokcancel("切换并读取"+name,text,default="cancel",parent=window or ui.root):
        return
    if (not ui.confirmation_current(choice) or not editor.unlocked() or editor.switch_account!=prior
            or editor.profile.get()!=profiles.AUTO or editor.waiting()!=waiting):
        return
    if window is not None:
        choose(editor,item)
        finish()
    ui.reset_selection()
    ui.start(key,settings=settings,authorized_day=today)


def open_accounts(editor,*,initial=None,create=False,on_close=None):
    """只将随机条目标记交给任务线程。窗口关闭即丢弃输入，不回显已保存的密码。"""
    if not editor.unlocked():
        return
    if editor.profile.get()!=profiles.AUTO:
        editor.alert("请先打开「识别 UID」，再选择需要切换的账号。")
        return
    ui=editor.owner
    accounts=recent=()
    records={}
    window=tk.Toplevel(ui.root)
    window.withdraw()
    window.title("账号管理")
    window.configure(bg=PAPER)
    window.transient(ui.root)
    window.resizable(True,True)
    frame=tk.Frame(window,bg=PAPER,padx=24,pady=18)
    frame.pack(fill="both",expand=True)
    frame.columnconfigure(1,weight=1)

    def text(row,value,*,color=DIM,bold=False,size=10,span=3):
        item=label(frame,value,size,color,bold,wraplength=490,bd=0)
        item.grid(row=row,column=0,columnspan=span,sticky="ew",pady=4)
        return item

    text(0,"选择今日计划账号",color=INK,size=15,bold=True)
    text(1,"备注仅用于显示。开始任务后按游戏内 UID 核对，已在目标号就直接继续。")
    pick=ttk.Combobox(frame,state="readonly",style="Panel.TCombobox",font=(FONT,-15))
    pick.grid(row=2,column=0,columnspan=2,sticky="ew",pady=(6,12),ipady=5)
    fields={}
    for row,key,caption in ((3,"uid","游戏 UID"),(4,"remark","玩家备注"),(5,"login","登录账号"),(6,"password","登录密码")):
        text(row,caption,color=INK,span=1)
        ent=ttk.Entry(frame,width=32,font=(FONT,-15),show="●" if key=="password" else "",exportselection=False)
        ent.grid(row=row,column=1,columnspan=2,sticky="ew",pady=5,padx=(14,0),ipady=5)
        fields[key]=ent
        if key in ("password","login","uid"):
            for keypress in ("<<Copy>>","<<Cut>>","<<Selection>>"):
                ent.bind(keypress,lambda event:"break")
    hint=text(7,"",size=9)
    text(8,"优先填手机号。切号时先展开游戏列表，按手机号前三位和后四位匹配。找不到该号时才用本机账密登录。验证码、扫码或实名请本人完成。",size=9)
    status=text(9,"",color=RED,size=9)
    foot=tk.Frame(frame,bg=PAPER)
    foot.grid(row=10,column=0,columnspan=3,sticky="ew",pady=(6,10))
    use=tk.Frame(frame,bg=PAPER)
    use.grid(row=11,column=0,columnspan=3,sticky="ew",pady=(6,0))
    active=None
    pending=False

    def seed(key,value):
        control=fields[key]
        control.configure(state="normal")
        control.delete(0,"end")
        control.insert(0,value)

    viewing=False

    def hide_saved(event=None):
        """只在本人按住时显示，松开、移出或窗口失去焦点立刻清空。"""
        nonlocal viewing
        if not viewing:
            return
        viewing=False
        fields["password"].configure(show="●")
        seed("password","")
        seed("login",active.label if active else "")

    def view_saved(event):
        nonlocal viewing
        if not active or not active.saved or viewing:
            return "break"
        if fields["password"].get() or fields["login"].get()!=active.label:
            status.configure(text="当前正在修改登录资料，请先保存或重新选择。",fg=RED)
            return "break"
        try:
            login,password_text=vault.credentials(active)
        except ValueError as error:
            status.configure(text=str(error),fg=RED)
            return "break"
        viewing=True
        try:
            seed("login",login)
            seed("password",password_text)
            for key in ("login","password"):
                fields[key].configure(state="readonly")
            fields["password"].configure(show="")
        except Exception:
            hide_saved()
            status.configure(text="不能显示本机保管的资料。",fg=RED)
        return "break"

    def clear_sensitive():
        hide_saved()
        for k in ("password","login","uid"):
            seed(k,"")

    def close():
        clear_sensitive()
        window.destroy()
        if on_close:
            ui.root.after_idle(on_close)

    def history_label(owner):
        """并列显示时只用本机记录，不用预测余额帮助玩家分辨两个历史角色。"""
        line=records.get(owner)
        if not line:
            return ""
        stamp=time.strftime("%m-%d %H:%M",time.localtime(line.stamp))
        return stamp+("  ·  体力待核" if line.pending else f"  ·  当时体力 {line.value}")

    def select(item):
        nonlocal active,pending
        hide_saved()
        active=item
        pending=False
        status.configure(text="")
        identity=""
        if item:
            identity="UID ····"+item.suffix if item.suffix else "本机角色"
            if item.owner==editor.live_key:
                identity+="  ·  本次已核实"
            detail=history_label(item.owner)
            identity+="  ·  "+(detail or "登录后核对")
        seed("uid",identity)
        seed("login",item.label if item else "")
        seed("remark",item.remark if item else "")
        seed("password","")
        fields["uid"].configure(state="readonly" if item else "normal")
        hint.configure(text=("已在本机保管密码。按住查看，松开隐藏。留空保持原密码。" if item and item.saved else
                        "只选已有记录可填遮挡号码。完整账号和密码在当前 Windows 用户下加密保存。"))
        forget.configure(state="normal" if item and item.saved else "disabled")
        reveal.configure(state="normal" if item and item.saved else "disabled")
        remove.configure(state="normal" if item else "disabled")
        live.configure(state="normal" if not item and profiles.owner_mode(editor.live_key)==profiles.AUTO else "disabled")

    def refresh(account):
        nonlocal accounts,recent,records
        accounts=vault.accounts()
        local=vault.local_profiles()
        records=local or {}
        bound={item.owner for item in accounts}
        recent=tuple(key for key in records if key not in bound)
        history=tuple("本机角色  ·  "+history_label(key) for key in recent)
        choices=tuple(f"{i}   {a.display}"+("  ·  本次已核实" if a.owner==editor.live_key else "")
                      for i,a in enumerate(accounts,1))
        pick.configure(values=("＋  手动填写 UID",)+choices+history)
        index=next((i for i,a in enumerate(accounts,1) if account and a.token==account.token),0)
        changed=account is not None and not index
        if changed and editor.switch_account==account:
            # 手机与 UID 的对应关系已经变更，不再显示旧目标，也不沿用原来的执行选择。
            choose(editor,None)
        pick.current(index)
        select(accounts[index-1] if index else None)
        if changed:
            status.configure(text="账号绑定已更新，请按手机号和角色记录重新选择。",fg=TEAL)
        elif local is None:
            status.configure(text="本机记录暂时不可用，可以手动填写 UID。",fg=DIM)
        elif recent and not index:
            status.configure(text="下拉列表中可选本机读过的角色，免填 UID。",fg=TEAL)

    def choose_entry(event=None):
        nonlocal pending
        i=pick.current()
        select(accounts[i-1] if 0<i<=len(accounts) else None)
        if i>len(accounts) and recent:
            pending=recent[i-len(accounts)-1]
            seed("uid","本机角色  ·  "+history_label(pending))
            fields["uid"].configure(state="readonly")
            status.configure(text="可填写手机号和个人备注。进城后才按 UID 核实角色。",fg=TEAL)
            fields["remark"].focus_set()

    def new():
        pick.current(0)
        select(None)
        fields["uid"].focus_set()

    def from_game():
        nonlocal pending
        if active is None and profiles.owner_mode(editor.live_key)==profiles.AUTO:
            pending=editor.live_key
            seed("uid","本次已核实  ·  "+profiles.caption(pending))
            fields["uid"].configure(state="disabled")
            fields["remark"].focus_set()

    def save(*,discard=False):
        if not editor.unlocked() or viewing:
            return
        if discard and (not active or not active.saved or not messagebox.askyesno(
                "忘记登录密码","只忘记这条绑定的本机密码，保留备注和游戏登录记录。",parent=window,default="no")):
            return
        try:
            item=vault.save(token=active.token if active else "",
                            uid="" if active or pending else fields["uid"].get(),owner=pending or None,
                            remark=active.remark if discard else fields["remark"].get(),
                            login=active.label if discard else fields["login"].get(),
                            password="" if discard else fields["password"].get(),forget=discard)
            if active and editor.switch_account==active:
                choose(editor,item)
            refresh(item)
            status.configure(text="已忘记本机密码。" if discard else "已保存。选择下方操作即可使用。",fg=TEAL)
        except ValueError as error:
            status.configure(text=str(error),fg=RED)
        except Exception:
            status.configure(text="本机账号资料保存失败，请检查资料目录。",fg=RED)
        finally:
            seed("password","")

    def unbind():
        if not active or not editor.unlocked():
            return
        if messagebox.askyesno("移除绑定","移除此号的本机绑定和保存的登录资料，保留游戏账号和日常进度。",default="no",parent=window):
            try:
                vault.remove(active.token)
                if editor.switch_account==active:
                    choose(editor,None)
                refresh(None)
            except ValueError as error:
                status.configure(text=str(error),fg=RED)

    def apply(only=False,current=False):
        if not editor.unlocked() or editor.profile.get()!=profiles.AUTO:
            return
        item=None if current else active
        if viewing:
            return
        if not current and (not item or fields["password"].get() or fields["login"].get()!=item.label
                            or fields["remark"].get()!=item.remark):
            status.configure(text="请先保存账号资料，再使用此账号。",fg=RED)
            return
        if only:
            read_selection(editor,"energy_read",item,window=window,finish=close)
            return
        choose(editor,item)
        close()

    add=theme.action(frame,"新增",new)
    add.grid(row=2,column=2,sticky="e",padx=(10,0),pady=(6,12))
    live=theme.action(foot,"用本次实读",from_game,style="Glass")
    live.pack(side="left")
    reveal=ttk.Button(foot,text="按住查看",width=9,takefocus=False)
    reveal.pack(side="left",padx=(5,0))
    reveal.bind("<ButtonPress-1>",view_saved)
    for event in ("<ButtonRelease-1>","<Leave>","<Unmap>"):
        reveal.bind(event,hide_saved)
    window.bind("<FocusOut>",hide_saved,add="+")
    forget=theme.action(foot,"忘记密码",lambda:save(discard=True),style="Glass")
    forget.pack(side="left",padx=5)
    remove=theme.action(foot,"移除绑定",unbind,style="Danger")
    remove.pack(side="left")
    theme.action(foot,"保存",save).pack(side="right")
    theme.action(use,"沿用当前号",lambda:apply(current=True),style="Glass").pack(side="left")
    theme.action(use,"用于今日计划",apply,style="Primary").pack(side="right")
    theme.action(use,"切换并读体力",lambda:apply(only=True)).pack(side="right",padx=6)
    pick.bind("<<ComboboxSelected>>",choose_entry)
    pick.bind("<MouseWheel>",lambda event:"break")
    window.protocol("WM_DELETE_WINDOW",close)
    window.bind("<Escape>",lambda event:close())
    previous=None if create else initial or editor.switch_account
    try:
        refresh(previous)
    except ValueError as error:
        close()
        editor.alert(str(error))
        return
    if create:
        new()
    elif previous is None and accounts:
        # 默认只定位管理页。需玩家明确选择“用于今日计划”或“切换并读体力”才会成为任务目标。
        owner=editor.live_key or editor.current_key
        index=next((i for i,a in enumerate(accounts,1) if a.owner==owner),None)
        if index is not None or len(accounts)==1 and not owner:
            pick.current(index or 1)
            choose_entry()
    window.update_idletasks()
    ww=max(562,window.winfo_reqwidth())
    wh=window.winfo_reqheight()
    left=max(0,ui.root.winfo_rootx()+(ui.root.winfo_width()-ww)//2)
    top=max(0,ui.root.winfo_rooty()+(ui.root.winfo_height()-wh)//2)
    window.geometry(f"{ww}x{wh}+{left}+{top}")
    window.minsize(530,wh)
    window.deiconify()
    window.grab_set()
    pick.focus_set()
