"""安全与隐私页。所有开关本机生效，核对版本、查看记录和导出均由用户主动发起。"""
from dataclasses import replace
import threading
import tkinter as tk
from tkinter import filedialog,messagebox

import desktop
from app import INK,RED,TEAL
from devtools import safety,run_history


# 固定的设置名与本机说明。摘要本身不能手动填写，不能把一个勾选当作游戏版本确认。
SWITCHES=(
    ("read_only","只读模式","不向游戏输入按键或点击。需要导航的预览也会停止。"),
    ("block_costs","保护精力和空闲行程","默认关闭，按本次确认的额度执行。开启后仅允许免费任务。"),
    ("show_progress","在游戏窗口外显示进度和脚本日志","默认开启。显示最近三条操作，空间不足时缩成状态条或只在助手中显示。"),
    ("save_runs","保留本机运行日志","记录任务、阶段、结果和耗时。与异常摘要一起开启可导出详细日志。"),
    ("save_events","保留异常摘要","只记固定分类。关闭后不再新增摘要，历史文件保留。"),
    ("save_feedback_image","故障时保留一张控件局部图","默认关闭。须同时开启运行日志和异常摘要。只保留已核实的游戏标题和按钮，无法确认时不留图。"),
    ("save_vine","暂存本局构筑进度","仅供同一匿名账号在原游戏进程中续局，六小时后失效。"),
)


# 操作说明根据当前窗口的两次只读查询显示。只有确认为游戏权限更高时才说明手动重开方式。
LEVEL_TEXT={
    "waiting":"等待窗口检查。权限检测不操作游戏。",
    "absent":"未找到可用游戏窗口。打开游戏后将自动重新检查。",
    "unknown":"暂时无法核实权限，仅可识别。请确认游戏已启动并等候重新检查。",
    "game_admin":"游戏权限高于助手，目前仅可识别。优先让两者都使用普通权限。若游戏必须使用管理员权限，"
                 "请保存计划，退出助手，右键可信的 49号女仆.exe，选择“以管理员身份运行”并确认本次请求。",
    "normal":"游戏和助手均为普通权限。",
    "both_admin":"游戏和助手均为管理员权限。请在任务结束后退出助手。",
    "helper_admin":"游戏使用普通权限，助手无需管理员权限。下次可直接双击启动。"
}


class Panel:
    """集中展示当前已保存权限、游戏版本状态、隐私选择和本机诊断。"""

    def __init__(self,owner):
        """owner 是主窗口。构造页面时不访问游戏，只有用户操作才会触发版本核对。"""
        self.owner=owner
        self.saved=None
        self.vars={}
        self.setting=False
        page=owner.pages["safety"]
        # 静态说明不弹窗、不访问网络，也不会改变游戏自动操作的保护开关。
        brand=owner._card(page,"女仆协会四十九号女仆阿芙为您服务  ·  免费测试版")
        owner._note(brand,"作者  老夫不善言辞（HeyAndLu）   ·   不卖激活码，不收进群费。",TEAL)
        feedback=owner._row(brand)
        tk.Label(feedback,text="反馈 QQ 群  809778002",bg=feedback["bg"],fg=INK,font=("Microsoft YaHei UI",-14)).pack(side="left",padx=(0,8))
        def copy_group():
            """仅响应本人点击；不打开 QQ，不发送任何信息。"""
            try:
                owner.root.clipboard_clear()
                owner.root.clipboard_append("809778002")
                hint.configure(text="已复制群号")
            except tk.TclError:
                hint.configure(text="请手动复制")
        owner._btn(feedback,"复制群号",copy_group).pack(side="left")
        hint=tk.Label(feedback,text="",bg=feedback["bg"],fg=TEAL,font=("Microsoft YaHei UI",-12))
        hint.pack(side="left",padx=(6,0))
        owner._note(brand,"每次启动向 GitHub 查询一次公开版本，其他时候手动检查。日志和截图只在本机保留。")
        card=owner._card(page,"输入保护")
        self.summary=owner._note(card,"正在检查本机设置",TEAL)
        self.level="waiting"
        self.access=owner._note(card,LEVEL_TEXT[self.level])
        self.version=owner._note(card,"")
        row=owner._row(card)
        owner._btn(row,"核对游戏版本",self.identify).pack(side="left")
        owner._btn(row,"撤销确认",self.revoke).pack(side="left",padx=6)
        owner._note(card,"首次使用或客户端更新后，请手动打开已核实的游戏，再核对版本。"
                         "这一步只读程序文件，不操作游戏。F9 急停和消费核账始终有效。")
        for index,(key,title,note) in enumerate(SWITCHES):
            if index==2:
                card=owner._card(page,"运行展示与隐私")
            variable=tk.BooleanVar(owner.root)
            self.vars[key]=variable
            variable.trace_add("write",self.paint)
            owner._toggle(card,variable,title,TEAL if index<2 else INK).pack(fill="x")
            owner._note(card,note)
        owner._note(card,"匿名账号和精力记录独立保存。本轮已发动作不会重放，余额以下次实读为准。关闭日志不会清除旧数据。")
        row=owner._row(card)
        self.apply=owner._btn(row,"保存设置",self.save)
        self.apply.configure(style="Primary.TButton")
        self.apply.pack(side="left")
        owner._btn(row,"重新读取",self.reload).pack(side="left",padx=6)
        self.hint=owner._note(card,"",TEAL)
        card=owner._card(page,"导出故障反馈包（推荐）")
        owner._note(card,"最近一次失败会保存为 ZIP，只含时间、任务、步骤和结果。仅存本机，不自动发送。")
        row=owner._row(card)
        owner._btn(row,"导出最近一次失败…",self.latest_feedback,style="Primary").pack(side="left")
        owner._btn(row,"预览并选择…",self.feedback).pack(side="left",padx=6)
        owner._note(card,"开启运行日志和异常摘要后可查看最近 60 次。附图需手选，记录满 16 MiB 后保留旧记录。")
        card=owner._card(page,"记录与简要诊断")
        row=owner._row(card)
        owner._btn(row,"最近运行",self.history).pack(side="left")
        owner._btn(row,"最近异常",owner.show_errors).pack(side="left",padx=6)
        owner._note(card,"简报只列设置和数量。要查具体卡在哪一步，请用上面的反馈包。")
        row=owner._row(card)
        owner._btn(row,"预览简报",self.preview).pack(side="left")
        owner._btn(row,"导出简要诊断报告…",self.export).pack(side="left",padx=6)
        if owner.offline:
            self.display(safety.Preferences())
        else:
            self.reload()

    def display(self,prefs):
        """应用刚刚从本机确认的快照，读取错误时只显示安全默认值且不覆盖原文件。"""
        self.setting=True
        self.saved=prefs
        shown=prefs or safety.Preferences(read_only=True)
        for key,var in self.vars.items():
            var.set(getattr(shown,key))
        self.setting=False
        self.paint()

    def dirty(self):
        """若存在尚未确认的更改返回 True，防止用户误以为开关已即时生效。"""
        return self.saved is not None and any(var.get()!=getattr(self.saved,key) for key,var in self.vars.items())

    def show_level(self,level):
        """更新实际检测结果，不改动保存的开关、任务、版本确认或本轮预算。"""
        if level not in LEVEL_TEXT:
            level="unknown"
        if level!=self.level:
            self.level=level
            self.access.configure(text=LEVEL_TEXT[level],fg=RED if level in ("unknown","game_admin") else INK)
            self.paint()

    def paint(self,*_):
        """分别显示当前生效状态与编辑中的状态，状态摘要不显示游戏路径或账号。"""
        if self.setting:
            return
        prefs=self.saved
        # 页眉只能显示正在生效的保护，不把尚未保存的复选框当成已生效。
        if hasattr(self.owner,"show_protection"):
            self.owner.show_protection(prefs)
        if not prefs:
            self.summary.configure(text="本机设置无法核实，输入已停用。请检查文件后重新读取。",fg=RED)
            self.version.configure(text="未发出操作")
            self.hint.configure(text="没有改写旧设置",fg=RED)
            return
        label="只读" if prefs.read_only else ("允许免费任务" if prefs.block_costs else "资源保护已关")
        if not prefs.approved:
            label="待核对版本，当前仅可识别"
        elif self.level in ("unknown","game_admin"):
            label="输入权限未通过，当前仅可识别"
        elif self.level=="absent":
            label="等待游戏窗口，尚未核实输入权限"
        # 在页面顶部同时提示生效状态和未保存修改，小窗口也无须滚动才能知道任务为何不能启动。
        dirty=self.dirty()
        stop="分身获焦后按 F9，或点停止分身" if self.owner.desk.background else "F9 随时停止"
        self.summary.configure(text=label+("    ·    更改未保存" if dirty else "    ·    "+stop),
                               fg=RED if dirty else TEAL)
        self.version.configure(text=("已确认的客户端指纹    "+prefs.approved[:12].upper()
                                    if prefs.approved else "还没有确认本机游戏版本"))
        self.hint.configure(text="有更改未保存，启动任务前请保存或重新读取" if dirty else "当前显示已保存的设置",
                            fg=RED if dirty else TEAL)

    def available(self):
        """页面没有任务、排队或关闭操作时允许更改设置，返回布尔值。"""
        host=self.owner.desk.host
        # 版本核对会创建独立的停止事件。不能覆盖等待中看护线程持有的原事件。
        return not (self.owner.busy or self.owner.pending or self.owner.closing or self.owner.waiting
                    or self.owner.watch or self.owner.tools.live is not None
                    or host and (host.tools or host.waiting or host.veto or host.draining))

    def reload(self):
        """显式放弃尚未保存的开关并重新读取。不恢复输入许可，不创建文件。"""
        if not self.available():
            return
        try:
            self.display(safety.load())
        except (OSError,RuntimeError,ValueError):
            self.display(None)

    def before_launch(self,paid):
        """启动前验证未保存项与其他窗口的更改。工作线程还会在互斥段独立读取生效设置。"""
        if self.dirty():
            raise RuntimeError("请先在「安全与隐私」保存更改或重新读取")
        if self.saved is None or safety.load()!=self.saved:
            raise RuntimeError("安全设置有变化，请在「安全与隐私」重新读取")
        self.saved.require(paid)

    def _store(self,prefs):
        """仅写本人已确认的完整快照。发生并发或写入失败时保留原始文件并要求重新核实。"""
        try:
            self.display(safety.save(prefs,self.saved))
            self.owner.log("安全与隐私设置已核实。")
        except (OSError,ValueError,RuntimeError):
            self.display(None)
            self.owner.log("没有核实本机设置，已停用输入。请先重新读取。",True)

    def save(self):
        """一次确认有风险的放宽。取消时恢复生效的值，不能把未保存的许可留给下一次点击。"""
        if not self.available() or self.saved is None or not self.dirty():
            return
        prefs=replace(self.saved,**{key:var.get() for key,var in self.vars.items()})
        changes=[]
        if self.saved.read_only and not prefs.read_only:
            changes.append("允许助手在已核实的游戏内操作键鼠。")
        if self.saved.block_costs and not prefs.block_costs:
            changes.append("允许使用你在本次确认中选定的体力、体力药或行程。")
        # 任一必要开关关闭时一并撤销截图许可，后来只打开日志也不会悄悄恢复截图。
        if prefs.save_feedback_image and not (prefs.save_runs and prefs.save_events):
            if not self.saved.save_feedback_image:
                messagebox.showinfo("未保存设置","保留控件局部图需要同时开启运行日志和异常摘要。",parent=self.owner.root)
                return
            prefs=replace(prefs,save_feedback_image=False)
        if prefs.save_feedback_image and not self.saved.save_feedback_image:
            changes.append("运行失败时可在本机保留一张游戏控件局部图。导出时可选择是否附图。")
        if changes and not messagebox.askokcancel("确认放宽保护","\n".join(changes)+"\n不会自动运行任务。",
                                                  parent=self.owner.root,default="cancel"):
            self.display(self.saved)
            return
        self._store(prefs)

    def ready(self):
        """版本操作与设置编辑相互独立，拒绝把草稿夹进新的版本授权。"""
        if not self.available() or not self.saved or self.dirty():
            self.owner.log("请先结束运行，保存设置或重新读取。",True)
            return False
        return True

    def revoke(self):
        """只撤销游戏版本，保留对历史记录的读取与核对。"""
        if self.ready() and self.saved.approved:
            self._store(replace(self.saved,approved=None))

    def identify(self):
        """由工作线程读取唯一游戏窗口对应的程序摘要。此入口不截图、不切焦点、不启动游戏。"""
        if not self.ready():
            return
        ui=self.owner
        if ui.desk.background:
            ui.desk.host.start("version")
            return
        ui.busy=True
        ui.active="client_verify"
        ui.stop=threading.Event()
        ui.status.configure(text="正在读取游戏版本",fg=TEAL)
        ui.refresh()

        def worker():
            """只传内存快照，异常不传原文。互斥锁随本次只读查询结束而释放。"""
            result=None
            try:
                with desktop.exclusive():
                    game=desktop.locate()
                    result=(game,safety.client(game))
            except Exception:
                pass
            ui.messages.put(("version",result))

        threading.Thread(target=worker,daemon=True).start()

    def identified(self,result):
        """在界面线程显示摘要开头，经二次确认且窗口和文件仍然一致才保存完整指纹。"""
        ui=self.owner
        ui.busy=False
        ui.active=None
        ui.status.configure(text="待确认游戏版本",fg=TEAL)
        try:
            if ui.closing or ui.stop.is_set():
                return
            if not result:
                raise RuntimeError("游戏未核实")
            game,found=result
            if not safety.DIGEST.fullmatch(found.digest or ""):
                raise RuntimeError("摘要不可用")
            # 文件指纹仅识别更新，不是对文件来源或发布者的认证。
            if found.digest==self.saved.approved:
                ui.log("当前游戏版本与已确认的指纹一致。")
                return
            message=("已定位白银之城窗口。请确认已从可信渠道启动，且界面适配当前版本。\n\n"
                     f"程序指纹前 12 位    {found.digest[:12].upper()}\n\n"
                     "仅用来检测程序文件变化。确认不会自动开始任务，资源保护保持原值。")
            if not messagebox.askokcancel("确认当前客户端",message,parent=ui.root,default="cancel"):
                return
            if ui.stop.is_set() or desktop.locate()!=game or safety.client(game,hash_file=False).identity!=found.identity:
                raise RuntimeError("程序已变化")
            self._store(replace(self.saved,approved=found.digest))
        except (OSError,RuntimeError,ValueError,AttributeError,desktop.gui.error):
            ui.log("未能核实同一游戏版本，请确认游戏窗口可用。没有新增授权。",True)
        finally:
            ui.status.configure(text="就绪")
            ui.refresh()

    def latest_feedback(self):
        """玩家主动导出最近一次失败，仅在明确选择本机文件后写入，默认不附图。"""
        from devtools import feedback_ui
        feedback_ui.show(self,latest=True)

    def feedback(self):
        """从安全与隐私页手动预览一轮反馈记录，关闭窗口不会发送任何内容。"""
        from devtools import feedback_ui
        feedback_ui.show(self)

    def history(self):
        """在本机侧栏显示最近经过白名单过滤的运行阶段，保留运行时的实时日志。"""
        try:
            self.owner.log("\n".join(run_history.history()))
        except (ValueError,OSError):
            self.owner.log("本机运行日志暂不可读，旧文件已保留。",True)

    def preview(self):
        """只显示固定统计。部分来源不可读时报告会明确标注，未生成报告则不导出。"""
        try:
            report=safety.local_report()
            self.owner.log(report.rstrip())
            return report
        except (OSError,RuntimeError,ValueError):
            self.owner.log("有本机记录无法核实，不能生成完整报告。",True)
            return None

    def export(self):
        """先显示实际将写出的文本，再由用户选择本机新文件。没有后台上传或自动复制操作。"""
        report=self.preview()
        if not report:
            return
        if not messagebox.askokcancel("确认脱敏内容",report,parent=self.owner.root,default="cancel"):
            return
        target=filedialog.asksaveasfilename(parent=self.owner.root,title="保存简要诊断报告",initialfile="49号女仆-简要诊断.txt",
                                              defaultextension=".txt",filetypes=[("文本文件","*.txt")])
        if target:
            try:
                safety.export(target,report)
                self.owner.log("简要诊断已保存到本机。要反馈具体故障，请导出 ZIP。")
            except (OSError,ValueError):
                self.owner.log("未导出报告。请选择本地已有目录中的新文件名。",True)
