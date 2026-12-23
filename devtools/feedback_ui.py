"""安全与隐私页中的本机反馈预览。只展示选择的一轮，保存 ZIP 不触发任何发送。"""
import tkinter as tk
from tkinter import filedialog,messagebox,ttk
from tkinter.scrolledtext import ScrolledText

from devtools import feedback


def _choose(parent,report):
    """以当前窗口 parent 和玩家选定的单轮 report 打开本机另存为，返回路径或取消。"""
    # 标题显示实际保存的任务与时间，避免把早先的失败轮次误认为刚结束的成功任务。
    name="故障反馈" if report.problem else "运行反馈"
    return filedialog.asksaveasfilename(parent=parent,title="保存本机反馈包 · "+report.caption,
                                         initialfile="49号女仆-"+name+"-"+report.stamp+".zip",
                                         defaultextension=".zip",filetypes=[("ZIP 压缩包","*.zip")])


def _save(parent,target,report,*,image=False):
    """把已核实的 report 保存到新文件 target。在 parent 提示结果，附图 image 仅由手选预览授权。"""
    try:
        feedback.export(target,report,image=image)
    except (ValueError,OSError,RuntimeError):
        messagebox.showwarning("未完成导出","请在本机普通目录使用新文件名。原记录已保留。",parent=parent)
        return
    messagebox.showinfo("已保存","反馈包已存到本机，未发送。分享前请打开核对。",parent=parent)


def show(panel,*,latest=False):
    """在安全页 panel 选择反馈。latest 直接定位最近失败，默认只保存文字，不自动上传。"""
    if not panel.ready():
        return
    parent=panel.owner.root
    try:
        reports,near,skipped=feedback.recent()
    except (OSError,ValueError,RuntimeError):
        messagebox.showwarning("问题反馈","本机反馈文件无法核实，已保留原记录。",parent=parent)
        return
    if not reports:
        messagebox.showinfo("问题反馈","没有可读取的完整记录，原文件已保留。" if skipped else
                            "还没有反馈记录。开启运行日志和异常摘要后，下次运行结束时会保留步骤。",parent=parent)
        return
    # 按文件中实际写入的先后选择，避免本机时钟回调或同秒多次启动影响顺序。没有故障不拿成功轮顶替。
    initial=0
    if latest:
        initial=next((index for index,item in enumerate(reports) if item.problem),None)
        if initial is None:
            hint="部分记录不完整，请用「预览并选择」核对已有记录。" if skipped else "可以用「预览并选择」查看其他轮次。"
            messagebox.showinfo("没有可导出的失败记录","最近 60 次记录中没有可确认的故障。"+hint,parent=parent)
            return
        # 最新行损坏、文件接近满额或日志已关闭时，实际最后一次可能没有写入。必须先预览核对。
        if not (skipped or near) and panel.saved.save_runs and panel.saved.save_events:
            report=reports[initial]
            target=_choose(parent,report)
            if target and panel.available():
                _save(parent,target,report)
            return
    # 预览在主线程打开，仅限空闲时手动查看。选择变化时清空附图许可，取消不会创建任何文件。
    win=tk.Toplevel(parent)
    win.title("问题反馈 · 本机预览")
    win.transient(parent)
    win.columnconfigure(0,weight=1)
    win.rowconfigure(0,weight=1)
    body=ttk.Frame(win,padding=14)
    body.grid(row=0,column=0,sticky="nsew")
    body.columnconfigure(0,weight=1)
    body.rowconfigure(2,weight=1)
    hint="记录可能不齐，已选中最近可读的故障。请先核对时间和任务。" if latest else "选择一次运行。只存本机，分享前请先核对。"
    ttk.Label(body,text=hint).grid(row=0,column=0,sticky="w")
    # 编号区分同一秒启动的同名任务，选择索引始终对应刚刚预览的内存快照。
    choice=ttk.Combobox(body,state="readonly",width=56,height=12,
                        values=[f"{i+1:02d}   {item.caption}" for i,item in enumerate(reports)])
    choice.grid(row=1,column=0,sticky="ew",pady=8)
    text=ScrolledText(body,width=66,height=14,wrap="word",font=("Microsoft YaHei UI",-14),
                      padx=8,pady=6,relief="solid",borderwidth=1)
    text.grid(row=2,column=0,sticky="nsew")
    image_box=ttk.Frame(body)
    image_box.grid(row=3,column=0,sticky="ew",pady=6)
    preview=ttk.Label(image_box)
    preview.pack(side="left")
    attach=tk.BooleanVar(win,value=False)
    checkbox=ttk.Checkbutton(image_box,text="把这张控件局部图加入 ZIP",variable=attach)
    checkbox.pack(side="left",padx=8)
    status=["最近 60 次运行。控件图可能早于故障，默认不导出。"]
    if near:
        status.append("反馈文件即将或已经满额，超出容量将停止追加。")
    if skipped:
        status.append("部分记录不完整，已跳过。")
    ttk.Label(body,text="\n".join(status),wraplength=540).grid(row=4,column=0,sticky="w")
    actions=ttk.Frame(body)
    actions.grid(row=5,column=0,sticky="ew",pady=(10,0))
    # 当前预览完成后才允许导出。图像引用保留在窗口内存，关闭即释放，不创建临时图片。
    selected=None

    def select(_event=None):
        """响应选择事件 _event，更新实际待导出的文字和截图。图片无法显示时取消附图资格。"""
        nonlocal selected
        selected=None
        attach.set(False)
        checkbox.state(["disabled"])
        preview.configure(image="",text="本次没有可用的控件图")
        preview.photo=None
        index=choice.current()
        if not 0<=index<len(reports):
            return
        report=reports[index]
        text.configure(state="normal")
        text.delete("1.0","end")
        text.insert("1.0",report.text)
        text.configure(state="disabled")
        text.yview_moveto(0)
        if report.pixels is not None:
            try:
                preview.photo=tk.PhotoImage(master=win,data=feedback.png(report),format="png")
                preview.configure(image=preview.photo,text="")
                checkbox.state(["!disabled"])
            except (ValueError,tk.TclError):
                preview.photo=None
                preview.configure(image="",text="局部图未能显示，仅可导出文字")
        selected=report

    def save():
        """确认正在显示的单次记录和本次附图开关，保存到玩家选择的新路径，不打开文件或上传。"""
        index=choice.current()
        if not panel.available() or not 0<=index<len(reports) or selected is not reports[index]:
            return
        image=bool(attach.get() and preview.photo is not None)
        content="运行步骤.txt 和控件局部.png" if image else "运行步骤.txt"
        if not messagebox.askokcancel("确认导出这一轮",selected.caption+"\n\n将保存 "+content+
                                      "。请确认已看过预览。",default="cancel",parent=win):
            return
        target=_choose(win,selected)
        if not target or not panel.available() or choice.current()!=index or selected is not reports[index]:
            return
        _save(win,target,selected,image=image)

    ttk.Button(actions,text="保存这一轮 ZIP…",command=save).pack(side="right")
    ttk.Button(actions,text="关闭",command=win.destroy).pack(side="right",padx=8)
    choice.bind("<<ComboboxSelected>>",select)
    choice.current(initial)
    select()
    # 允许小屏缩放，步骤区独立滚动。只对当前助手窗口使用本地模态，关闭后由 Tk 释放。
    win.bind("<Escape>",lambda _event:win.destroy())
    win.grab_set()
