"""在首页预览其他账号已保存的安排，只回传选中的可编辑计划。"""
import tkinter as tk
from tkinter import ttk

from ui import desk_theme as theme
from ui.widgets import label, FONT, INK, TEAL, DIM, PAPER
from modules.dungeon import tiers
from modules.management.resources.readings import CASE_COST


def show(root,destination,choices,accept):
    """一个来源对应一个不可变快照。预览与复制使用同一份数据，不在切换选项时读盘。"""
    dialog=tk.Toplevel(root)
    dialog.withdraw()
    dialog.transient(root)
    dialog.title("复制其他账号的计划")
    frame=tk.Frame(dialog,bg=PAPER,padx=22,pady=18)
    frame.pack(fill="both",expand=True)
    label(frame,"复制计划",15,INK,True).pack(anchor="w")
    label(frame,"复制到  ·  "+destination,10,TEAL,True,wraplength=470).pack(anchor="w",pady=(4,14))
    label(frame,"选择来源",10,INK,True).pack(anchor="w")
    picker=ttk.Combobox(frame,state="readonly",style="Panel.TCombobox",font=(FONT,-15),height=9,
                        values=tuple(f"{i}   {name}" for i,(_,name,_) in enumerate(choices,1)))
    picker.pack(fill="x",ipady=4,pady=(5,10))
    summary=label(frame,"",10,INK,True)
    summary.pack(anchor="w",pady=(0,6))
    card=tk.Frame(frame,bg=theme.QUIET,padx=8,pady=8)
    card.pack(fill="both",expand=True)
    preview=tk.Text(card,bg=theme.QUIET,fg=INK,relief="flat",wrap="word",bd=0,highlightthickness=0,
                    cursor="arrow",state="disabled",takefocus=False,font=(FONT,-14),width=53,height=8,
                    spacing3=4)
    scroll=ttk.Scrollbar(card,command=preview.yview)
    preview.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right",fill="y")
    preview.pack(fill="both",expand=True)
    label(frame,"先填入当前编辑区，点「保存」才会更新此账号。不会启动任务，也不复制用药许可、今日余项或进度。",
          9,DIM,wraplength=470).pack(fill="x",pady=(10,14))

    def update(event=None):
        plan=choices[picker.current()][2]
        fixed=all(r.runs is not None for r in plan.rows) and not plan.hotel_energy
        cost=("预计" if fixed else "最多")+f" {plan.spend_limit} 体力"
        summary.configure(text=f"副本与启示 {len(plan.rows)} 项   ·   {cost}   ·   保留 {plan.reserve} 体力")
        lines=[f"{i}.  {r.describe()}" for i,r in enumerate(plan.rows,1)]
        lines.extend(f"周本   {c.name} · {tiers.title(c.tier)} × {c.runs} · 最多 {c.runs*CASE_COST} 体力"
                     for c in plan.cases)
        if plan.has_hotel:
            lines.append("旅馆主控   "+plan.hotel_lead+(" · 继续同号残局" if plan.hotel_continue else ""))
        if plan.hotel_weekly:
            lines.append("旅馆每周报酬"+(" · 用体力领启示" if plan.hotel_energy else " · 不花体力"))
        lines.append("行程   "+{"off":"不使用","boost":"活跃不足时补活跃","drain":"清空行程"}[plan.travel])
        free=[name for key,name in (("estate","房产"),("mail","邮件"),("stages","阶段计划"),
                                   ("passbook","侦探行令")) if getattr(plan,key)]
        lines.append("免费领取   "+("、".join(free) or "未勾选"))
        preview.configure(state="normal")
        preview.delete("1.0","end")
        preview.insert("1.0","\n".join(lines))
        preview.configure(state="disabled")
        preview.yview_moveto(0)

    def copy():
        index=picker.current()
        if index>=0:
            plan=choices[index][2]
            dialog.destroy()
            accept(plan)

    buttons=tk.Frame(frame,bg=PAPER)
    buttons.pack(fill="x")
    theme.action(buttons,"复制到当前账号",copy,style="Primary").pack(side="right")
    theme.action(buttons,"取消",dialog.destroy,style="Glass").pack(side="right",padx=(0,8))
    picker.current(0)
    picker.bind("<<ComboboxSelected>>",update)
    picker.bind("<MouseWheel>",lambda event:"break")
    dialog.bind("<Escape>",lambda event:dialog.destroy())
    update()
    dialog.update_idletasks()
    width=max(530,dialog.winfo_reqwidth())
    height=dialog.winfo_reqheight()
    left=max(0,root.winfo_rootx()+(root.winfo_width()-width)//2)
    top=max(0,root.winfo_rooty()+(root.winfo_height()-height)//2)
    dialog.geometry(f"{width}x{height}+{left}+{top}")
    dialog.minsize(460,min(390,height))
    dialog.deiconify()
    dialog.grab_set()
    picker.focus_set()
