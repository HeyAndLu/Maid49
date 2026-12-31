"""安全与隐私页。所有开关本机生效，核对版本、查看记录和导出均由用户主动发起。"""
from dataclasses import replace
import threading
import tkinter as tk
from tkinter import filedialog,messagebox

from modules import registry
from modules.control import desktop
from ui.desk_theme import DIM, FONT
from ui.widgets import INK, RED, TEAL, label
from modules.control import safety
from modules.control.vision import position
from modules.management.orchestration import run_history


# 固定的设置名与本机说明。摘要本身不能手动填写，不能把一个勾选当作游戏版本确认。
SWITCHES=(
    ("read_only","只读模式","禁止向游戏发送按键和点击，需导航的预览也会停止。"),
    ("block_costs","保护精力和空闲行程","开启后仅允许免费任务。关闭后仍按本次确认的额度执行。"),
    ("show_progress","在游戏窗外显示进度和日志","默认开启，显示最近三条操作。空间不足时缩为状态条或仅在助手内显示。"),
    ("save_runs","保留本机运行日志","记录任务、阶段、结果和耗时。"),
    ("save_events","保留异常摘要","记录输入、读屏、重试及报错位置。"),
    ("save_failure_scene","报错时保留游戏画面和排查记录","默认开启。仅存本机，遮住 UID。失焦、遮挡、急停或敏感页面不留图，导出时可单独勾选。"),
    ("save_feedback_image","故障时保留一张控件局部图","默认关闭。仅保留已核实的游戏标题和按钮，无法确认时不留图。"),
    ("save_vine","暂存红藤本局构筑进度","仅供同一档案在原游戏进程中续局，六小时后失效。"),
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
        self._painted=None
        page=owner.pages["safety"]
        # 延后排版，保留复制按钮在主窗原有的设置锁定范围内。
        about=tk.Frame(page,bg=page["bg"])
        self._about(owner,about)
        card=owner._card(page,"输入保护与游戏版本")
        self.summary=owner._note(card,"正在检查本机设置",TEAL)
        self.level="waiting"
        self.access=owner._note(card,LEVEL_TEXT[self.level])
        self.version=owner._note(card,"")
        row=owner._row(card)
        owner._btn(row,"核对游戏版本",self.identify).pack(side="left")
        owner._btn(row,"撤销确认",self.revoke).pack(side="left",padx=6)
        owner._note(card,"首次使用或更新后，请打开可信的游戏客户端再核对版本。只读程序文件，不操作游戏。")
        for key,title,note in SWITCHES:
            if key=="show_progress":
                card=owner._card(page,"运行展示与本机记录")
            elif key=="save_failure_scene":
                self.image_hint=owner._note(card,"")
            variable=tk.BooleanVar(owner.root)
            self.vars[key]=variable
            variable.trace_add("write",self.paint)
            owner._toggle(card,variable,title).pack(fill="x")
            owner._note(card,note)
        owner._note(card,"关闭日志会保留旧文件。匿名账号与精力记录独立保存，余额以游戏实读为准。")
        row=owner._row(card)
        # 主窗以保存、重新读取两项为设置锁定区的末端，不能在两者中间插入控件。
        self.apply=owner._btn(row,"保存设置",self.save,style="Primary")
        self.apply.pack(side="left")
        owner._btn(row,"重新读取",self.reload).pack(side="left",padx=6)
        self.hint=owner._note(card,"",TEAL)
        card=owner._card(page,"全局识别范围")
        row=owner._row(card)
        label(row,"上下左右各",10,INK,True).pack(side="left")
        self.radius=tk.StringVar(owner.root,value=str(position.RADIUS))
        field=tk.Spinbox(row,from_=position.MIN_RADIUS,to=position.MAX_RADIUS,increment=1,
                         textvariable=self.radius,width=5,font=(FONT,-14),justify="center")
        field.pack(side="left",padx=6,ipady=3)
        owner.controls.append(field)
        label(row,"像素").pack(side="left")
        owner._btn(row,"保存范围",self.save_radius).pack(side="left",padx=8)
        quick=owner._row(card)
        label(quick,"一键保存",9,DIM).pack(side="left",padx=(0,5))
        for preset in position.RADIUS_PRESETS:
            title=f"±{preset}"+(" 默认" if preset==position.DEFAULT_RADIUS else "")
            owner._btn(quick,title,lambda value=preset:self.save_radius(preset=value)).pack(side="left",padx=3)
        initial=(f"本次使用 ±{position.RADIUS} 像素。"
                 if not position.RADIUS_WARNING else f"设置未读清，本次沿用默认 ±{position.RADIUS} 像素。")
        self.range_hint=owner._note(card,initial,TEAL if not position.RADIUS_WARNING else RED)
        owner._note(card,f"基准 1920×1080，可设 {position.MIN_RADIUS}–{position.MAX_RADIUS} 像素。"
                    "单独保存，重启助手和分身后全局生效。识别范围不扩大点击范围。")
        card=owner._card(page,"故障反馈包")
        owner._note(card,"按批次导出启动检查、运行、点击回读和纠错记录。只保存到本机，默认不附图。")
        row=owner._row(card)
        owner._btn(row,"导出最近一次失败…",self.latest_feedback).pack(side="left")
        owner._btn(row,"预览并选择…",self.feedback).pack(side="left",padx=6)
        owner._note(card,"开启运行日志和异常摘要后可选最近 300 轮。步骤索引上限 128 MiB，排查明细上限 512 MiB，满额保留旧记录。")
        card=owner._card(page,"记录与简要诊断")
        row=owner._row(card)
        owner._btn(row,"打开报错现场文件夹",self.scenes).pack(side="left")
        owner._note(card,"现场文字随任务导出。已遮号的判定帧和控件图可以分别勾选，默认不附图。")
        row=owner._row(card)
        owner._btn(row,"最近运行",self.history).pack(side="left")
        owner._btn(row,"最近异常",owner.show_errors).pack(side="left",padx=6)
        owner._note(card,"简报只列设置和数量。要查具体卡在哪一步，请用上面的反馈包。")
        row=owner._row(card)
        owner._btn(row,"预览简报",self.preview).pack(side="left")
        owner._btn(row,"导出简要诊断报告…",self.export).pack(side="left",padx=6)
        about.pack(fill="x")
        if owner.offline:
            self.display(safety.Preferences())
        else:
            self.reload()

    def _about(self,owner,page):
        """仅复制群号到本机剪贴板，不打开 QQ 或发送消息。"""
        card=owner._card(page,"关于 49号女仆 · 免费测试版")
        owner._note(card,"女仆协会四十九号女仆阿芙为您服务。作者 老夫不善言辞（HeyAndLu）。不卖激活码，不收进群费。")
        row=owner._row(card)
        label(row,"反馈 QQ 群  809778002").pack(side="left",padx=(0,8))
        def copy_group():
            try:
                owner.root.clipboard_clear()
                owner.root.clipboard_append("809778002")
                hint.configure(text="已复制群号")
            except tk.TclError as error:
                owner.ui_fault("群号复制",error,"未能复制群号，请手动复制。")
                hint.configure(text="请手动复制")
        owner._btn(row,"复制群号",copy_group).pack(side="left")
        hint=label(row,"",9,TEAL)
        hint.pack(side="left",padx=(6,0))
        owner._note(card,"启动时向 GitHub 查询一次公开版本，之后可手动检查。日志和截图仅保留在本机。")

    def display(self,prefs):
        """应用刚刚从本机确认的快照，读取错误时只显示安全默认值且不覆盖原文件。"""
        self.setting=True
        self.saved=prefs
        shown=prefs or safety.Preferences(read_only=True)
        for key,var in self.vars.items():
            value=getattr(shown,key)
            if var.get()!=value:
                var.set(value)
        self.setting=False
        self.paint()

        # 初始化时首页还在创建，主界面就绪后再应用首次快照。编辑中的勾选不会切换档案。
        if getattr(self.owner,"privacy",None) is self:
            self.owner.editor.apply_mode(prefs)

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
        elif self._painted is None or self._painted[2]!=self.owner.desk.background:
            # 前台与分身可能报告相同的权限级别，急停位置仍需同步。
            self.paint()

    def paint(self,*_):
        """分别显示当前生效状态与编辑中的状态，状态摘要不显示游戏路径或账号。"""
        if self.setting:
            return
        prefs=self.saved
        dirty=self.dirty()
        background=self.owner.desk.background
        image_ready=self.vars["save_runs"].get() and self.vars["save_events"].get()
        state=(prefs,self.level,background,dirty,image_ready)
        if self._painted==state:
            return
        # 页眉只能显示正在生效的保护，不把尚未保存的复选框当成已生效。
        if (self._painted is None or self._painted[0]!=prefs) and hasattr(self.owner,"show_protection"):
            self.owner.show_protection(prefs)
        if self._painted is None or self._painted[4]!=image_ready:
            self.image_hint.configure(text="两项留图均需同时开启运行日志和异常摘要。" if image_ready else
                                      "留图需要运行日志和异常摘要。关闭其中一项并保存会撤销留图许可。",
                                      fg=DIM if image_ready else RED)
        if not prefs:
            self.summary.configure(text="本机设置无法核实，输入已停用。请检查文件后重新读取。",fg=RED)
            self.version.configure(text="未发出操作")
            self.hint.configure(text="没有改写旧设置",fg=RED)
            self._painted=state
            return
        status="只读模式" if prefs.read_only else ("仅允许免费任务" if prefs.block_costs else "资源保护已关")
        if not prefs.approved:
            status="待核对版本，当前仅可识别"
        elif self.level in ("unknown","game_admin"):
            status="输入权限未通过，当前仅可识别"
        elif self.level=="absent":
            status="等待游戏窗口，尚未核实输入权限"
        # 在页面顶部同时提示生效状态和未保存修改，小窗口也无须滚动才能知道任务为何不能启动。
        stop="在分身按 F9，或点「停止分身」" if background else "F9 急停"
        self.summary.configure(text=status+("  ·  更改未保存" if dirty else "  ·  "+stop),
                               fg=RED if dirty else TEAL)
        if self._painted is None or self._painted[0]!=prefs:
            self.version.configure(text=("已确认的客户端指纹    "+prefs.approved[:12].upper()
                                        if prefs.approved else "还没有确认本机游戏版本"))
        self.hint.configure(text="启动前请保存更改，或重新读取以放弃更改。" if dirty else "当前显示已保存的设置",
                            fg=RED if dirty else TEAL)
        self._painted=state

    def save_radius(self,*,preset=None):
        """单独保存查找容差，不改安全授权、账号偏好或本轮执行器。"""
        if self.owner.offline:
            self.range_hint.configure(text="离线预览不改本机设置。",fg=RED)
            return
        try:
            value=position.save_radius(self.radius.get() if preset is None else preset)
        except ValueError as error:
            self.range_hint.configure(text=str(error),fg=RED)
            return
        except OSError as error:
            self.range_hint.configure(text="设置暂时未写入，当前范围不变。",fg=RED)
            self.owner.ui_fault("全局识别范围",error,"未能保存识别范围，当前任务不受影响。")
            return
        self.radius.set(str(value))
        self.range_hint.configure(text=(f"本次使用 ±{position.RADIUS} 像素。已保存 ±{value} 像素。"
                                       +("重启后生效。" if value!=position.RADIUS else "")),fg=TEAL)
        self.owner.log(f"全局识别范围 · 本次 ±{position.RADIUS} 像素 · 下次启动 ±{value} 像素")

    def available(self):
        """页面没有任务、排队或关闭操作时允许更改设置，返回布尔值。"""
        host=self.owner.desk.host
        # 版本核对会创建独立的停止事件。不能覆盖等待中看护线程持有的原事件。
        return not (self.owner.busy or self.owner.pending or self.owner.closing or self.owner.waiting
                    or self.owner.watch or self.owner.tools.live is not None
                    or host and (host.running or host.tools or host.waiting or host.veto or host.draining))

    def reload(self):
        """显式放弃尚未保存的开关并重新读取。不恢复输入许可，不创建文件。"""
        if not self.available():
            return
        try:
            self.display(safety.load())
        except (OSError,RuntimeError,ValueError) as error:
            self.owner.ui_fault("安全设置",error,"安全设置未读清，原文件已保留。")
            self.display(None)

    def sync_mode(self):
        """两个桌面各自空闲时接收对方保存的 UID 开关。其他保护有变化仍要求本人重新读取。"""
        if self.saved is None or self.dirty() or not self.available() or self.owner.offline:
            return
        try:
            current=safety.load()
        except (OSError,RuntimeError,ValueError) as error:
            self.owner.ui_fault("设置同步",error,"暂未核实两端设置，保留当前展示，启动前重新核对。")
            return
        if (current.recognize_uid!=self.saved.recognize_uid and
                replace(self.saved,recognize_uid=current.recognize_uid)==current):
            self.display(current)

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
        except (OSError,ValueError,RuntimeError) as error:
            self.owner.ui_fault("设置保存",error,"本机设置保存结果未核实，不重复写入。")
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
        if prefs.save_failure_scene and not (prefs.save_runs and prefs.save_events):
            if not self.saved.save_failure_scene:
                messagebox.showinfo("未保存设置","需同时开启运行日志和异常摘要才能保留报错现场。",parent=self.owner.root)
                return
            prefs=replace(prefs,save_failure_scene=False)
        if prefs.save_failure_scene and not self.saved.save_failure_scene:
            changes.append("仅在本机保存故障游戏画面和步骤。已遮挡 UID，仍可能看到角色、任务及游戏内信息。")
        if prefs.save_feedback_image and not (prefs.save_runs and prefs.save_events):
            if not self.saved.save_feedback_image:
                messagebox.showinfo("未保存设置","保留控件局部图需要同时开启运行日志和异常摘要。",parent=self.owner.root)
                return
            prefs=replace(prefs,save_feedback_image=False)
        if prefs.save_feedback_image and not self.saved.save_feedback_image:
            changes.append("运行失败时可在本机保留一张游戏控件局部图。导出时可选择是否附图。")
        saved=self.saved
        consent=self.owner.confirmation_scope()
        if changes and not messagebox.askokcancel("确认放宽保护","\n".join(changes)+"\n不会自动运行任务。",
                                                  parent=self.owner.root,default="cancel"):
            self.display(self.saved)
            return
        if not self.owner.confirmation_current(consent) or self.saved is not saved or not self.available():
            self.owner.log("设置确认期间状态已变化，本次未写入。",True)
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
        stop=ui.stop

        def worker():
            """只传内存快照，异常不传原文。互斥锁随本次只读查询结束而释放。"""
            result=None
            try:
                with desktop.exclusive():
                    game=desktop.locate()
                    found=safety.version_client(game)
                # 互斥段完整退出才可交付。退出本身失败也不保留可批准的候选。
                result=(game,found)
            except Exception as error:
                if not ui.offline and not isinstance(error,desktop.Stopped):
                    if not registry.report_error(error,lambda line:ui.messages.put(("log",line))):
                        ui.messages.put(("log","版本核实的异常记录未能写入。"))
            finally:
                ui.messages.put(("version",result))

        job=None
        try:
            ui.status.configure(text="正在读取游戏版本",fg=TEAL)
            ui.refresh()
            job=threading.Thread(target=worker,daemon=True)
            job.start()
        except Exception as error:
            ui.ui_fault("版本线程",error,"版本核对遇到异常，未自动重新提交。")
            if job is not None and job.ident is not None:
                return
            # 没有工作线程就不会有回执。由本线程立即撤销忙状态，不能锁住关闭或后续操作。
            self.identified(None)

    def identified(self,result):
        """在界面线程显示摘要开头，经二次确认且窗口和文件仍然一致才保存完整指纹。"""
        ui=self.owner
        # 保持本次占用直到确认框退出，防止另一项工作替换停止事件。
        status,color="版本未核实",RED
        try:
            ui.status.configure(text="待确认游戏版本",fg=TEAL)
            if ui.closing or ui.stop.is_set():
                return
            if not result:
                ui.log("未能核实游戏版本，未新增授权。",True)
                return
            game,found=result
            if not safety.DIGEST.fullmatch(found.digest or ""):
                raise RuntimeError("摘要不可用")
            # 文件指纹仅识别更新，不是对文件来源或发布者的认证。
            if found.digest==self.saved.approved:
                status,color="游戏版本与原记录一致",TEAL
                ui.log("当前游戏版本与已确认的指纹一致。")
                return
            message=("已定位白银之城窗口。请确认已从可信渠道启动，且界面适配当前版本。\n\n"
                     f"程序指纹前 12 位    {found.digest[:12].upper()}\n\n"
                     "仅用来检测程序文件变化。确认不会自动开始任务，资源保护保持原值。")
            if not messagebox.askokcancel("确认当前客户端",message,parent=ui.root,default="cancel"):
                status,color="已取消版本确认",TEAL
                return
            if ui.stop.is_set():
                return
            current=desktop.locate()
            if ((game.pid,game.hwnd,game.size)!=(current.pid,current.hwnd,current.size)
                    or safety.version_client(current,hash_file=False).identity!=found.identity or ui.stop.is_set()):
                raise RuntimeError("程序已变化")
            self._store(replace(self.saved,approved=found.digest))
            if self.saved and self.saved.approved==found.digest:
                status,color="游戏版本已核实",TEAL
        except Exception as error:
            ui.ui_fault("版本复核",error,"未能核实同一游戏版本，请确认游戏窗口可用。没有新增授权。")
        finally:
            ui.busy=False
            ui.active=None
            if ui.closing or ui.stop.is_set():
                status,color="已停止版本核对",RED
            ui.status.configure(text=status,fg=color)
            ui.refresh()

    def scenes(self):
        """仅由本人点击打开已核实的本地目录，不加载网页、不导出图片。"""
        from modules.recovery import failure_scene
        import os
        if self.owner.offline:
            return
        try:
            folder=failure_scene.directory(create=False)
            if not folder.is_dir():
                messagebox.showinfo("报错现场","暂时没有本机故障现场。开启留图后，发生故障时将自动生成。",parent=self.owner.root)
                return
            os.startfile(str(folder),"open")
        except (ValueError,OSError,RuntimeError) as error:
            self.owner.ui_fault("现场目录",error,"报错现场目录不可用，请检查本机记录路径。")

    def latest_feedback(self):
        """优先定位最近失败。玩家预览并选择范围后才导出，默认不附图。"""
        from ui import feedback_ui
        feedback_ui.show(self,latest=True)

    def feedback(self):
        """从安全与隐私页手动预览一轮反馈记录，关闭窗口不会发送任何内容。"""
        from ui import feedback_ui
        feedback_ui.show(self)

    def history(self):
        """在本机侧栏显示最近经过白名单过滤的运行阶段，保留运行时的实时日志。"""
        try:
            self.owner.log("\n".join(run_history.history()),local_only=True)
        except (ValueError,OSError) as error:
            self.owner.ui_fault("读取历史",error,"本机运行日志暂不可读，旧文件已保留。")

    def preview(self):
        """只显示固定统计。部分来源不可读时报告会明确标注，未生成报告则不导出。"""
        try:
            report=safety.local_report()
            self.owner.log(report.rstrip(),local_only=True)
            return report
        except (OSError,RuntimeError,ValueError) as error:
            self.owner.ui_fault("诊断预览",error,"有本机记录无法核实，不能生成完整报告。")
            return None

    def export(self):
        """先显示实际将写出的文本，再由用户选择本机新文件。没有后台上传或自动复制操作。"""
        consent=self.owner.confirmation_scope()
        report=self.preview()
        if not report:
            return
        if not messagebox.askokcancel("确认脱敏内容",report,parent=self.owner.root,default="cancel"):
            return
        target=filedialog.asksaveasfilename(parent=self.owner.root,title="保存简要诊断报告",initialfile="49号女仆-简要诊断.txt",
                                              defaultextension=".txt",filetypes=[("文本文件","*.txt")])
        if target and self.owner.confirmation_current(consent):
            try:
                safety.export(target,report)
                self.owner.log("简要诊断已保存到本机。要反馈具体故障，请导出 ZIP。")
            except (OSError,ValueError) as error:
                self.owner.ui_fault("报告导出",error,"未导出报告。请选择本地已有目录中的新文件名。")
