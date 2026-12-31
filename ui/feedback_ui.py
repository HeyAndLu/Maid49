"""安全与隐私页中的本机反馈预览。按批次、单轮或最近多轮导出，保存 ZIP 不触发任何发送。"""
from queue import Empty,SimpleQueue
from threading import Thread
import tkinter as tk
from tkinter import filedialog,messagebox,ttk
from tkinter.scrolledtext import ScrolledText

from modules import registry
from modules.management.orchestration import feedback


def _choose(parent,report):
    """以当前窗口 parent 和玩家选定的单轮 report 打开本机另存为，返回路径或取消。"""
    # 标题显示实际保存的任务与时间，避免把早先的失败轮次误认为刚结束的成功任务。
    name="故障反馈" if report.problem else "运行反馈"
    return filedialog.asksaveasfilename(parent=parent,title="保存本机反馈包 · "+report.caption,
                                         initialfile="49号女仆-"+name+"-"+report.stamp+".zip",
                                         defaultextension=".zip",filetypes=[("ZIP 压缩包","*.zip")])


_SCOPES=(("同一任务批次，含启动检查","group"),("只看选中这轮",1),("选中及此前共 10 轮",10),
         ("选中及此前共 30 轮",30),("选中及此前共 100 轮",100),("全部可读记录，最近 300 轮","recent"))


def _async(win,operation,done):
    """工作线程不访问 Tk。窗口关闭只丢弃提示，已经开始的本机新文件写入仍正常收尾。"""
    queue=SimpleQueue()
    def work():
        try:
            queue.put((True,operation()))
        except Exception as error:
            # 不传原始异常、路径或图片给界面。现场只用本机公共文字入口。
            notes=[]
            if not registry.report_error(error,notes.append):
                notes.append("本次异常诊断未能写入。")
            queue.put((False,notes))
    def poll():
        try:
            ok,value=queue.get_nowait()
        except Empty:
            win.after(100,poll)
            return
        done(ok,value)
    thread=None
    try:
        thread=Thread(target=work,name="本机反馈包",daemon=False)
        thread.start()
    except Exception as error:
        notes=[]
        if not registry.report_error(error,notes.append):
            notes.append("本次异常诊断未能写入。")
        if thread is None or thread.ident is None:
            done(False,notes)
            return
    win.after(100,poll)


def show(panel,*,latest=False):
    """预览选中记录，再明确保存范围。默认包含同一任务的详细文字，图片须另选。"""
    if not panel.ready():
        return
    parent=panel.owner.root
    win=tk.Toplevel(parent)
    win.title("本机故障排查 · 选择导出内容")
    win.transient(parent)
    win.columnconfigure(0,weight=1)
    win.rowconfigure(0,weight=1)
    body=ttk.Frame(win,padding=14)
    body.grid(row=0,column=0,sticky="nsew")
    body.columnconfigure(0,weight=1)
    body.rowconfigure(4,weight=1)
    hint=ttk.Label(body,text="正在读取本机记录…",wraplength=650)
    hint.grid(row=0,column=0,sticky="w")
    choice=ttk.Combobox(body,state="disabled",width=70,height=13)
    choice.grid(row=1,column=0,sticky="ew",pady=(8,5))
    scope=ttk.Combobox(body,state="disabled",values=[s[0] for s in _SCOPES])
    scope.grid(row=2,column=0,sticky="ew")
    scope.current(0)
    coverage=ttk.Label(body,text="",wraplength=650)
    coverage.grid(row=3,column=0,sticky="w",pady=5)
    text=ScrolledText(body,width=74,height=14,wrap="word",font=("Microsoft YaHei UI",-14),
                      padx=8,pady=6,relief="solid",borderwidth=1,state="disabled")
    text.grid(row=4,column=0,sticky="nsew")
    clip=tk.BooleanVar(win,value=False)
    scenes=tk.BooleanVar(win,value=False)
    full=ttk.Checkbutton(body,text="附上所选范围内已遮号的报错原图（可能仍有游戏画面中的私人信息）",variable=scenes)
    full.grid(row=5,column=0,sticky="w",pady=(7,2))
    image_box=ttk.Frame(body)
    image_box.grid(row=6,column=0,sticky="ew",pady=3)
    preview=ttk.Label(image_box)
    preview.pack(side="left")
    partial=ttk.Checkbutton(image_box,text="附上左侧控件图（可能早于故障）",variable=clip)
    partial.pack(side="left",padx=8)
    full.state(["disabled"])
    partial.state(["disabled"])
    status=ttk.Label(body,text="仅存本机。完整步骤与可用的事件明细、现场文字会一起导出。",wraplength=650)
    status.grid(row=7,column=0,sticky="w")
    actions=ttk.Frame(body)
    actions.grid(row=8,column=0,sticky="ew",pady=(8,0))
    reports=[]
    selected=None
    items=()
    busy=False

    def select(_event=None):
        nonlocal selected,items
        if busy:
            return
        index=choice.current()
        selected=None
        items=()
        save_button.state(["disabled"])
        clip.set(False)
        scenes.set(False)
        full.state(["disabled"])
        partial.state(["disabled"])
        preview.photo=None
        preview.configure(image="",text="本轮没有控件局部图")
        if not 0<=index<len(reports) or scope.current()<0:
            return
        selected=reports[index]
        mode=_SCOPES[scope.current()][1]
        items=feedback.select_context(reports,index,mode)
        metadata=[r.trace for r in items if r.trace]
        events,notes,photos=(sum(m[k] for m in metadata) for k in ("events","notes","images"))
        note=f"已选 {len(items)} 轮　{events} 条明细　{notes} 份现场记录　{photos} 张可选原图"
        if len(items)>len(metadata):
            note+=f"　其中 {len(items)-len(metadata)} 轮仅有步骤"
        if mode=="group" and not selected.trace:
            note+="。无法确认旧批次，可选最近多轮。"
        coverage.configure(text=note)
        if photos:
            full.state(["!disabled"])
        text.configure(state="normal")
        text.delete("1.0","end")
        text.insert("end",selected.text)
        if len(items)>1:
            text.insert("end","\n将一起导出的运行（从早到晚）\n")
            text.insert("end","\n".join(r.caption for r in items))
        text.configure(state="disabled")
        text.yview_moveto(0)
        if selected.pixels is not None:
            try:
                preview.photo=tk.PhotoImage(master=win,data=feedback.png(selected),format="png")
                preview.configure(image=preview.photo,text="")
                partial.state(["!disabled"])
            except (ValueError,tk.TclError) as error:
                panel.owner.ui_fault("反馈图预览",error,"控件图无法预览，不附此图。")
                preview.photo=None
                preview.configure(image="",text="控件图不能预览，不附此图")
        save_button.state(["!disabled"])

    def saved(ok,result):
        nonlocal busy
        busy=False
        choice.configure(state="readonly")
        scope.configure(state="readonly")
        select()
        if not ok:
            status.configure(text="导出未完成。请选择本机普通目录和新文件名，检查可用空间。原始记录已保留。"
                                  +" ".join(result or ()))
            return
        count,events,notes,images,gaps=result
        msg=f"已保存 {count} 轮，含 {events} 条明细、{notes} 份现场文字、{images} 张原图。"
        if gaps:
            msg+=f"有 {gaps} 项记录缺口，请查看包内《未收录说明》。"
        status.configure(text=msg+" 仅存本机，分享前请核对。")

    def save():
        nonlocal busy
        if busy or not panel.available() or not items or selected is None:
            return
        consent=panel.owner.confirmation_scope()
        anchor=selected
        group=items
        image=bool(clip.get() and preview.photo is not None)
        pictures=bool(scenes.get())
        if pictures and not messagebox.askokcancel("附带已遮号的报错现场",
                coverage.cget("text")+"\n将包含游戏画面。只保存在本机，分享前请确认隐私。",default="cancel",parent=win):
            return
        target=_choose(win,anchor)
        if (not target or not panel.available() or selected is not anchor or group is not items
                or not panel.owner.confirmation_current(consent) or pictures!=bool(scenes.get())
                or image!=bool(clip.get() and preview.photo is not None)):
            return
        busy=True
        for control in (save_button,choice,scope,partial,full):
            control.state(["disabled"])
        status.configure(text="正在核实明细和附件，写入本地 ZIP。不会替换旧文件。")
        _async(win,lambda:feedback.export(target,anchor,image=image,context=group,scenes=pictures),saved)

    def loaded(ok,result):
        nonlocal reports
        if not ok:
            hint.configure(text="本机反馈文件无法核实，已保留原记录。"+" ".join(result or ()))
            return
        reports,near,skipped=result
        if not reports:
            hint.configure(text="没有可读取的完整记录，原文件已保留。" if skipped else
                           "还没有记录。开启运行日志和异常摘要后，下一次任务会保存排查明细。")
            return
        problem=next((i for i,r in enumerate(reports) if r.problem),None)
        lead=("已选中最近可读的失败记录。" if problem is not None else
              "没有可确认的失败记录，当前显示最近一次运行。") if latest else "先定位一次运行，再选择连同哪些记录一起保存。"
        hint.configure(text=lead+(" 部分记录不完整，已跳过。" if skipped else "")
                       +(" 反馈文件已接近容量上限，旧记录将保留。" if near else ""))
        choice.configure(state="readonly",values=[f"{i+1:03d}   {r.caption}" for i,r in enumerate(reports)])
        scope.configure(state="readonly")
        choice.current(problem if latest and problem is not None else 0)
        select()

    save_button=ttk.Button(actions,text="保存排查 ZIP…",command=save,state="disabled")
    save_button.pack(side="right")
    ttk.Button(actions,text="关闭",command=win.destroy).pack(side="right",padx=8)
    choice.bind("<<ComboboxSelected>>",select)
    scope.bind("<<ComboboxSelected>>",select)
    win.bind("<Escape>",lambda _event:win.destroy())
    win.grab_set()
    _async(win,feedback.recent,loaded)
