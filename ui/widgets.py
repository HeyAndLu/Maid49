"""公共控件与计划页共用提示。"""
import tkinter as tk
from tkinter import ttk
from ui import desk_theme as theme
from ui.desk_theme import PAPER, INK, DIM, ROSE as TEAL, LIGHT, RED, FONT


# 与 weekly_plan.remaining 一致，先按关卡扣本机已核实的次数，再按计划顺序抵扣其余已领次数。
CASE_CREDIT="本周手动领过的奖励若查不到对应关卡，就从计划第一项开始抵扣次数。"


def label(parent, text, size=10, color=INK, bold=False, **options):
    """继承父容器底色，返回使用本机中文字体的文本控件。"""
    # Windows 的缩放率可能与 Tk 启动时不同，统一使用像素字号控制最小布局。
    return tk.Label(parent, text=text, font=(FONT, -round(size*1.4), "bold" if bold else "normal"),
                    fg=color, bg=parent["bg"], anchor="w", justify="left", **options)


def fit_wrap(item, *, inset=6, minimum=80):
    """按文字控件实际宽度折行。只记上次排版宽度，移动或高度变化不再向 Tk 回写。"""
    previous=None

    def fit(event):
        nonlocal previous
        if event.width<=1:
            return
        width=max(minimum,event.width-inset)
        if width!=previous:
            item.configure(wraplength=width)
            previous=width

    item.bind("<Configure>",fit,add="+")
    return item


def set_text(item,text):
    """仅在文字改变时触发布局。直接比对控件，兼容主窗口和分身回执改写同一标签。"""
    if item.cget("text")!=text:
        item.configure(text=text)


def button(parent, text, callback, bg=LIGHT, fg=TEAL):
    """建立统一的键盘可访问按钮，按压时保持文字清晰。"""
    style="Primary" if bg==TEAL else "Danger" if fg==RED else "Soft"
    return theme.action(parent,text,callback,style=style,pad=(13,8))


class PageWidgets:
    """页面共享同一个主窗口和控件锁定清单。"""

    def _card(self, parent, title):
        """所有功能页共用有边界的圆角分组，标题和内容一起滚动。"""
        card=theme.surface(parent)
        cap=tk.Frame(card,bg=PAPER)
        cap.pack(fill="x",pady=(1,6))
        tk.Frame(cap,width=3,height=15,bg=TEAL).pack(side="left",padx=(0,8))
        label(cap,title,12,INK,True,bd=0).pack(side="left",fill="x",expand=True)
        return card

    def _note(self, parent, text, color=DIM):
        """说明按实际可用宽度自动折行，保证缩小窗口后仍能看完警告和手法。"""
        item = label(parent, text, 9, color, wraplength=428)
        item.pack(fill="x", pady=(2, 4))
        return fit_wrap(item,minimum=100)

    def _row(self, parent):
        """返回一行横向排列的同背景容器。"""
        row = tk.Frame(parent, bg=parent["bg"])
        row.pack(fill="x", pady=3)
        return row

    def _combo(self, parent, variable, choices, width=12, *, editable=False):
        """普通选项仅能从列表选择。次数和瓶数可直接输入，任务结束后恢复各自的编辑状态。"""
        state="normal" if editable else "readonly"
        item = ttk.Combobox(parent, textvariable=variable, values=choices, width=width, state=state,
                            style="Panel.TCombobox", font=(FONT, -14))
        item.idle_state=state
        item.bind("<MouseWheel>", lambda _: "break")
        self.controls.append(item)
        return item

    def _btn(self, parent, text, callback, *, style="Soft", symbol=None):
        """按钮在任务忙碌时随统一控制列表锁定，图标不影响回调。"""
        item=theme.action(parent,text,callback,style=style,symbol=symbol,pad=(10,6))
        self.controls.append(item)
        return item

    def _toggle(self, parent, variable, text, color=INK):
        """保留复选框的原生焦点及键盘切换，用同一变量驱动选中图案。"""
        item=tk.Checkbutton(parent,variable=variable,text=" "+text,bd=0,padx=0,pady=3,
                            font=(FONT,-14),bg=parent["bg"],fg=color,relief="flat",overrelief="flat",
                            indicatoron=False,image=theme.icon(parent,"unchecked",TEAL,21),compound="left",
                            selectimage=theme.icon(parent,"checked",RED if color==RED else TEAL,21),
                            anchor="w",activebackground=LIGHT,activeforeground=color,selectcolor=parent["bg"],
                            disabledforeground="#69778c",highlightcolor=TEAL,highlightbackground=parent["bg"],
                            highlightthickness=1,takefocus=True,cursor="hand2")
        self.controls.append(item)
        return item
