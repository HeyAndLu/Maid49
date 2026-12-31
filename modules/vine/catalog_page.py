"""本地红藤图鉴与随包手册入口。"""
import tkinter as tk
from tkinter import messagebox, ttk
from pathlib import Path
from ui.desk_theme import BG, PAPER, INK, DIM, ROSE as TEAL, NAVY, FONT
from ui.widgets import label, button


class CatalogView:
    """本地图鉴窗口。只检索打包数据，不接入游戏、不占用任务线程、不保存关键词。"""

    def __init__(self,owner):
        """以助手为唯一父窗口，建立类别、关键词、条目表及实时价说明。"""
        from modules.vine.strategy import catalog
        self.owner=owner
        self.window=win=tk.Toplevel(owner.root)
        win.title("49号女仆  ·  桌边服务图鉴")
        win.configure(bg=BG)
        win.transient(owner.root)
        win.geometry("940x645")
        win.minsize(690,480)
        win.protocol("WM_DELETE_WINDOW",self.close)
        win.bind("<Escape>",lambda _:self.close())
        heading=tk.Frame(win,bg=NAVY,padx=22,pady=16)
        heading.pack(fill="x")
        label(heading,"桌边服务图鉴",15,PAPER,True).pack(side="left")
        button(heading,"实战手册",self.show_manual).pack(side="right")
        label(heading,f"{len(catalog.ITEMS)} 件   /   仅查看",10,"#b7e4df").pack(side="right",padx=14)
        self.family=tk.StringVar(win,"全部")
        self.query=tk.StringVar(win)
        top=tk.Frame(win,bg=BG,padx=20,pady=12)
        top.pack(fill="x")
        category=ttk.Combobox(top,state="readonly",width=10,style="Panel.TCombobox",font=(FONT,-14),
                             textvariable=self.family,values=("全部","知情者","火漆印章","拉格汽水"))
        category.pack(side="left")
        label(top,"名称、搭配、来源或基价",10,DIM).pack(side="left",padx=(14,9))
        entry=ttk.Entry(top,textvariable=self.query,font=(FONT,-15))
        entry.pack(side="left",fill="x",expand=True,ipady=4)
        button(top,"重置",self.clear).pack(side="left",padx=(9,0))
        # 下方说明固定在窗口底部，缩放时优先保留搜索和单价，列表独立滚动。
        tail=tk.Frame(win,bg=PAPER,padx=20,pady=12)
        tail.pack(side="bottom",fill="x")
        self.detail=label(tail,"",11,TEAL,True)
        self.detail.pack(fill="x")
        self.info=label(tail,"",10,INK)
        self.info.pack(fill="x",pady=(5,2))
        # 说明独立换行，缩小窗口时仍能读到完整的触发条件与搭配建议。
        tail.bind("<Configure>",lambda e:[w.configure(wraplength=max(e.width-44,260))
                                           for w in (self.detail,self.info)])
        label(tail,"基价与情绪价均以本局线索计。名柬另用古董币兑换，助手不会代换。",9,DIM).pack(fill="x")
        table=tk.Frame(win,bg=PAPER)
        table.pack(fill="both",expand=True,padx=20,pady=(0,12))
        style=ttk.Style(win)
        style.configure("Guide.Treeview",rowheight=31,font=(FONT,-14),background=PAPER,
                        fieldbackground=PAPER,foreground=INK,relief="flat",borderwidth=0)
        style.configure("Guide.Treeview.Heading",font=(FONT,-13,"bold"),foreground=INK,padding=(0,6))
        style.map("Guide.Treeview",background=[("selected",TEAL)],foreground=[("selected",PAPER)])
        columns=(("name","商品",130),("family","类别",93),("rank","稀有度",85),("cost","基价",59),
                 ("mark","效果摘要",331),("usage","策略",96))
        self.rows=tree=ttk.Treeview(table,show="headings",columns=[key for key,_,_ in columns],
                                    selectmode="browse",style="Guide.Treeview")
        for key,title,width in columns:
            tree.heading(key,text=title,anchor="center")
            tree.column(key,width=width,minwidth=50,anchor="w" if key=="mark" else "center")
        tree.tag_configure("odd",background="#f2f6f8")
        scrollbar=ttk.Scrollbar(table,orient="vertical",command=tree.yview)
        tree.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right",fill="y")
        tree.pack(fill="both",expand=True,side="left")
        tree.bind("<<TreeviewSelect>>",self.describe)
        self._resetting=False
        self.query.trace_add("write",self.populate)
        self.family.trace_add("write",self.populate)
        self.populate()
        entry.focus_set()

    def populate(self,*_):
        """过滤商品并默认选中首项。仅刷新 Tk 窗口的临时行，不写文件。"""
        if self._resetting:
            return
        from modules.vine.strategy import catalog, build
        tree=self.rows
        tree.delete(*tree.get_children())
        rows=catalog.search(self.query.get(),self.family.get())
        for index,row in enumerate(rows):
            usage="可构筑" if row.name in build.KNOWERS or row.name in build.LAGER else "仅识别"
            tree.insert("","end",iid=row.name,values=(row.name,row.family,row.rarity or "—",row.base,
                        row.notes[0],usage),tags=("odd",) if index%2 else ())
        if rows:
            tree.selection_set(rows[0].name)
            tree.focus(rows[0].name)
            tree.yview_moveto(0)
        self.describe()

    def describe(self,*_):
        """展示当前条目的基价及已知情绪价，和实际购买按钮的价格识别完全分离。"""
        from modules.vine.strategy import catalog, build
        chosen=self.rows.selection()
        if not chosen:
            self.detail.configure(text="没有匹配的商品")
            self.info.configure(text="试试一个名称片段、牌型或价格数字。")
            return
        row=catalog.ITEMS[chosen[0]]
        effect,tip,unlock=row.notes
        self.detail.configure(text=f"{row.name}   ·   {effect}")
        prices=f"基价 {row.base}"
        if row.family=="知情者":
            prices+="      "+"      ".join(f"{tag} {row.cost(tag)}" for tag in catalog.PREMIUM if tag)
        status="参与构筑评分" if row.name in build.KNOWERS or row.name in build.LAGER else "只识别，暂不自动选购"
        parts=[tip,"   ·   ".join(value for value in (prices,unlock,status) if value)]
        self.info.configure(text="\n".join(parts))

    def show_manual(self):
        """仅响应读者主动点击，使用系统关联应用打开随包的本地手册。打开失败时不启动外部下载。"""
        import os
        try:
            source=Path(__file__).resolve().parents[2] / "红藤秘弈实战手册.html"
            if not source.is_file() or source.is_symlink() or source.resolve(strict=True)!=source:
                raise FileNotFoundError
            os.startfile(str(source))
        except OSError as exc:
            notice="无法打开本地手册，仍可在此窗口查询全部商品。"
            self.owner.ui_fault("红藤实战手册",exc,notice)
            messagebox.showinfo("红藤实战手册",notice,parent=self.window)

    def clear(self):
        """重置当前窗口的查询条件，不影响牌桌设置。"""
        # 两个变量的写回都会触发 populate。等两个筛选条件都到位再刷新一次。
        self._resetting=True
        try:
            self.query.set("")
            self.family.set("全部")
        finally:
            self._resetting=False
        self.populate()

    def close(self):
        """销毁图鉴子窗口并释放父窗口引用。"""
        self.owner.catalog=None
        self.window.destroy()
