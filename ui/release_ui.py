"""更新详情和随包日志。仅用户主动查看时创建非模态窗口，后台查询不碰 Tk 或游戏。"""
import os
from pathlib import Path
import queue
import threading
import time
import tkinter as tk
from tkinter import ttk

from modules import registry
from ui import desk_theme as theme
from modules.management.orchestration import release_check as releases, version_info


def _worker(outbox, cancel, deadline):
    """按截止时间查询，将单份结果放入专用信箱。不保留主窗口引用，也不传播底层异常文本。"""
    try:
        result = releases.check(cancel, deadline)
    except Exception as error:
        # 不把原始响应和路径放入消息。只向当前版本信箱反馈，不能携带任务终态。
        notes=[]
        if not cancel.is_set() and not registry.report_error(error,notes.append):
            notes.append("本机异常记录未能核实。")
        result=releases.Result(releases.FAILED.title,releases.FAILED.hint+" ".join(notes))
    if not cancel.is_set():
        outbox.put_nowait(result)


def _local_notes(owner):
    """从源码或便携包共有的相对位置读取变更说明，缺失时只显示提示。"""
    try:
        path = Path(__file__).resolve().parents[1] / "notices" / "变更.md"
        # 日志随版本累积，给历史说明留足空间，同时限制一次载入 Tk 的文本量。
        with path.open(encoding="utf-8-sig") as stream:
            limit = 128 * 1024
            text = stream.read(limit + 1)
        return text[:limit].strip() + ("\n\n更多记录见 notices/变更.md。" if len(text) > limit else "")
    except (OSError, UnicodeError) as error:
        owner.ui_fault("随包日志",error,"随包日志无法读取，请检查本机文件。")
        return "没能读到随包日志，请检查 notices/变更.md 是否完整。"


class Center:
    """管理主窗口所属的一次启动检查、手动检查和单个详情窗，所有公开方法由主线程调用。"""

    def __init__(self, owner, set_badge):
        """记录助手和底栏文字回调。初始化不创建窗口，也不访问网络。"""
        self.owner = owner
        self.set_badge = set_badge
        self.closed = self.started = self.deferred = False
        self.thread = self.timer = self.window = None
        self.cancel = threading.Event()
        self.result = releases.Result("还未检查", "点击「检查更新」查看可用版本。")

    def _blocked(self):
        """任务、排队或关闭期间不创建详情窗，不发起检查，也不打开浏览器。"""
        return (self.closed or self.owner.closing or self.owner.busy or self.owner.desk.occupied
                or bool(getattr(self.owner, "pending", False)))

    def startup(self):
        """启动阶段仅安排一次后台检查。若正在执行任务，延至空闲后再查。"""
        if self.closed or self.started:
            return
        self.deferred = self._blocked()
        if not self.deferred:
            self._request()

    def busy_changed(self):
        """任务开始立即收起详情，结束后只刷新底栏提示，不自动重新打开。"""
        if self._blocked():
            self._dismiss()
        elif self.deferred:
            self.startup()
        else:
            self._refresh()

    def _request(self):
        """复用进行中的检查。超时后若旧线程仍在等待系统解析，禁止再开第二个线程。"""
        if self._blocked() or self.timer is not None:
            return
        if self.thread is not None and self.thread.is_alive():
            self.result = releases.Result("上次连接尚未结束", "稍后可以再试。")
            self._refresh()
            return
        self.started = True
        self.deferred = False
        self.cancel = threading.Event()
        self.outbox = queue.Queue(maxsize=1)
        self.deadline = time.monotonic() + releases.WAIT_SECONDS
        self.result = releases.Result("正在检查更新", "正在读取 GitHub 公开发布记录…")
        try:
            self.thread = threading.Thread(target=_worker, args=(self.outbox, self.cancel, self.deadline),
                                           daemon=True, name="版本检查")
            self.thread.start()
        except Exception as error:
            self.cancel.set()
            self.owner.ui_fault("更新检查",error,"版本检查未能启动，仍可查看随包日志。")
            self.result = releases.FAILED
        else:
            self.timer = self.owner.root.after(100, self._poll)
        self._refresh()

    def _poll(self):
        """仅在查询期间每隔约十分之一秒查看专用信箱，超过等待期限立即恢复界面。"""
        self.timer = None
        if self.closed:
            return
        try:
            self.result = self.outbox.get_nowait()
        except queue.Empty:
            if time.monotonic() < self.deadline:
                self.timer = self.owner.root.after(100, self._poll)
                return
            self.cancel.set()
            self.result = releases.TIMEOUT
        self._refresh()

    def _refresh(self):
        """后台结果只改变底栏和已打开的在线页，保留本地日志的滚动位置。"""
        if self._blocked():
            return
        self.set_badge("检查中…" if self.timer is not None else
                       "发现新版" if self.result.newer else "检查更新")
        if self.window is not None and not self.local:
            self._show(False)

    def open(self, check=True):
        """按用户选择手动检查或仅查看随包日志。重复打开复用现有窗口。"""
        if self._blocked():
            return
        if self.window is None:
            self._build()
        else:
            self.window.deiconify()
            self.window.lift()
        self._show(not check)
        if check:
            self._request()

    def _build(self):
        """建立可缩放详情窗。导航和底栏固定，纯文本区自动折行并独立滚动。"""
        root = self.owner.root
        self.window = win = tk.Toplevel(root, bg=theme.BG)
        win.title("49号女仆  ·  版本与更新")
        win.transient(root)
        # 两行按钮在窄窗也能分别放下。默认留出标题栏和 Windows 任务栏高度。
        width, height = root.winfo_screenwidth() - 40, root.winfo_screenheight() - 100
        win.geometry(f"{min(610, width)}x{min(544, height)}")
        win.minsize(min(380, width), min(330, height))
        win.protocol("WM_DELETE_WINDOW", self._dismiss)
        win.bind("<Escape>", lambda _: self._dismiss())

        # 深色刊头区分本机版本和下方来自网络的版本号，星标沿用主界面的图标。
        banner = tk.Frame(win, bg=theme.NAVY, padx=18, pady=13)
        banner.pack(fill="x")
        tk.Label(banner, text=" 版本与更新", image=theme.icon(win, "star", theme.GOLD, 22),
                 compound="left", bg=theme.NAVY, fg=theme.PAPER,
                 font=(theme.FONT, -18, "bold")).pack(side="left")
        tk.Label(banner, text="当前  " + version_info.TAG, bg=theme.NAVY, fg=theme.GOLD,
                 font=(theme.FONT, -13)).pack(side="right")

        bar = tk.Frame(win, bg=theme.BG)
        bar.pack(fill="x", padx=14, pady=10)
        self.online_tab = theme.action(bar, "在线更新", lambda: self._show(False))
        self.online_tab.pack(side="left")
        self.local_tab = theme.action(bar, "随包日志", lambda: self._show(True))
        self.local_tab.pack(side="left", padx=4)
        self.retry = theme.action(bar, "检查更新", self._request, symbol="refresh")
        self.retry.pack(side="right")

        # 留出独立操作区，正文内即使有网址也只当文字，不创建可执行链接。
        footer = tk.Frame(win, bg=theme.BG)
        footer.pack(side="bottom", fill="x", padx=14, pady=(0, 12))
        theme.action(footer, "关闭", self._dismiss, style="Plain").pack(side="right")
        self.visit = theme.action(footer, "打开 GitHub 发布页", self._visit, style="Soft")
        card = tk.Frame(win, bg=theme.BG)
        card.pack(fill="both", expand=True, padx=14)
        body = theme.surface(card, expand=True)
        self.heading = tk.Label(body, bg=theme.PAPER, fg=theme.INK, anchor="w",
                                font=(theme.FONT, -18, "bold"))
        self.heading.pack(fill="x")
        self.hint = tk.Label(body, bg=theme.PAPER, fg=theme.DIM, anchor="w", justify="left",
                             font=(theme.FONT, -13))
        self.hint.pack(fill="x", pady=(3, 9))
        body.bind("<Configure>", lambda event: self.hint.configure(wraplength=max(1, event.width - 6)))
        tk.Frame(body, height=1, bg=theme.EDGE).pack(fill="x", pady=(0, 7))
        self.text = tk.Text(body, bg=theme.PAPER, fg=theme.INK, selectbackground=theme.LIGHT,
                            selectforeground=theme.INK, width=1, height=1, wrap="char", relief="flat",
                            highlightthickness=0, spacing1=3, spacing2=2, spacing3=3, font=(theme.FONT, -14))
        # 随包文档只对版本标题与列表符号排版。远端发布说明不进入本地排版逻辑。
        self.text.tag_configure("version", foreground=theme.ROSE, font=(theme.FONT, -16, "bold"),
                                spacing1=8, spacing3=5)
        self.text.tag_configure("bullet", lmargin2=18, spacing3=6)
        scroll = ttk.Scrollbar(body, orient="vertical", command=self.text.yview)
        self.text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.text.pack(fill="both", expand=True)

    def _show(self, local):
        """显示指定页签。随包日志只读本地文件，切换在线页也不会自行发起新检查。"""
        if self.window is None or self._blocked():
            return
        self.local = local
        self.local_tab.configure(style="Primary.TButton" if local else "Plain.TButton")
        self.online_tab.configure(style="Plain.TButton" if local else "Primary.TButton")
        if local:
            self.visit.pack_forget()
            self.retry.pack_forget()
            self.heading.configure(text="更新日志", fg=theme.INK)
            self.hint.configure(text="来自当前版本的随包说明，可离线阅读。")
            notes = _local_notes(self.owner)
        else:
            self.visit.pack(side="left")
            self.retry.pack(side="right")
            self.retry.configure(state="disabled" if self.timer is not None else "normal")
            self.heading.configure(text=self.result.title, fg=theme.ROSE if self.result.newer else theme.INK)
            self.hint.configure(text=self.result.hint)
            notes = self.result.notes or "启动时自动检查一次，也可以手动检查。\n只提示新版本，不自动下载或安装。"
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        if local:
            for line in notes.splitlines():
                if line.startswith(("# ", "## ", "### ")):
                    self.text.insert("end", line.lstrip("# ") + "\n", "version")
                elif line.startswith("- "):
                    self.text.insert("end", "•  " + line[2:] + "\n", "bullet")
                elif line.strip():
                    self.text.insert("end", line + "\n", ())
        else:
            self.text.insert("1.0", notes)
        self.text.configure(state="disabled")
        self.text.yview_moveto(0)

    def _visit(self):
        """仅响应空闲时的主动点击，交由 Windows 默认浏览器打开固定发布页。"""
        if self._blocked() or self.window is None or self.local:
            return
        try:
            os.startfile(releases.RELEASES)
        except OSError as error:
            self.owner.ui_fault("发布页",error,"未能打开默认浏览器。")
            self.hint.configure(text="未能打开浏览器，请检查默认浏览器设置。")

    def _dismiss(self):
        """关闭详情窗，保留同一次会话中的检查结果，不干扰主窗口。"""
        if self.window is not None:
            win, self.window = self.window, None
            if win.winfo_exists():
                win.destroy()

    def close(self):
        """主窗口销毁时取消查询和轮询。系统网络调用由守护线程自行退出，不阻塞松键。"""
        self.closed = True
        self.cancel.set()
        if self.timer is not None:
            self.owner.root.after_cancel(self.timer)
            self.timer = None
        self._dismiss()
