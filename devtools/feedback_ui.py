"""安全与隐私页中的本机反馈预览。只展示选择的一轮，保存 ZIP 不触发任何发送。"""
import tkinter as tk
from tkinter import filedialog,messagebox,ttk
from tkinter.scrolledtext import ScrolledText

from devtools import feedback


def show(panel):
    """应玩家请求打开 panel 所属的安全页预览。只读取已有反馈，任务进行中不打开，无返回值。"""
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
    ttk.Label(body,text="选择一次运行。只保存到本机，发送前请再核对内容。").grid(row=0,column=0,sticky="w")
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
    status=["仅显示最近 60 次。附图来自此前核实的游戏控件，可能早于故障。"]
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
        target=filedialog.asksaveasfilename(parent=win,title="保存本机反馈包",initialfile="49号女仆-问题反馈.zip",
                                           defaultextension=".zip",filetypes=[("ZIP 压缩包","*.zip")])
        if not target or not panel.available() or choice.current()!=index or selected is not reports[index]:
            return
        try:
            feedback.export(target,selected,image=image)
        except (ValueError,OSError,RuntimeError):
            messagebox.showwarning("未完成导出","请在本机普通目录使用新文件名。原记录已保留。",parent=win)
            return
        messagebox.showinfo("已保存","反馈包已保存到本机，未发送给任何人。",parent=win)

    ttk.Button(actions,text="保存这一轮 ZIP…",command=save).pack(side="right")
    ttk.Button(actions,text="关闭",command=win.destroy).pack(side="right",padx=8)
    choice.bind("<<ComboboxSelected>>",select)
    choice.current(0)
    select()
    # 允许小屏缩放，步骤区独立滚动。只对当前助手窗口使用本地模态，关闭后由 Tk 释放。
    win.bind("<Escape>",lambda _event:win.destroy())
    win.grab_set()
