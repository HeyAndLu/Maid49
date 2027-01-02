"""本机故障现场。仅在已授权的原游戏窗口留诊断材料，不参与业务判断。导出只采用本轮登记的附件。"""
import hashlib
import os
import re
import threading
import time
import uuid
import weakref
from collections import deque
from typing import NamedTuple

from modules.management.resources import state_paths


# 长时运行会积累截图与正文。扩大上限但不预分配，
# 不覆盖、淘汰旧档，单组文件上限不变。剩余空间不足时不使用新增配额。
MAX_BYTES=8*1024**3
MAX_FILES=32768
MAX_IMAGE=6*1024**2
MAX_TEXT=256*1024


def _reserve(folder):
    """系统盘及未知卷仍保留 1 GiB。独立资料盘保留 256 MiB 给回执和日志。"""
    system=os.environ.get('SystemDrive','').rstrip('\\/').casefold()
    drive=folder.drive.casefold()
    if not system or len(drive)!=2 or drive[1]!=':' or drive==system:
        return 1024**3
    return 256*1024**2


def directory(*,create):
    """只允许资料根下的独立目录。禁止链接、联接点和外部目标。"""
    base=state_paths.ROOT
    folder=base/"报错现场"
    for entry in (base,folder):
        if not entry.is_absolute() or entry.is_symlink() or entry.is_junction() or entry.resolve()!=entry:
            raise OSError("记录位置已改变")
        if create and not entry.exists():
            entry.mkdir(exist_ok=True)
        if entry.exists() and (not entry.is_dir() or entry.resolve()!=entry or entry.is_symlink() or entry.is_junction()):
            raise OSError("报错现场目录不可用")
    return folder


def _space(folder,*,status=None,check_stop=None,stats=None):
    """只用本次目录枚举的实际文件数和字节数估算余量。配额检查不打开旧文件，也不授予旧档读写权限。"""
    total=count=polls=0
    checked=0.
    started=time.monotonic()
    next_check=started
    try:
        with os.scandir(folder) as files:
            for count,entry in enumerate(files,1):
                # 现场目录实测已有两万多项。按热键线程的 15 毫秒节拍复核，不为每 64 项都跨进程核相同许可。
                if check_stop is not None and (count-1)%64==0 and time.monotonic()>=next_check:
                    before=time.monotonic()
                    try:
                        check_stop()
                    finally:
                        after=time.monotonic()
                        polls+=1
                        checked+=after-before
                    next_check=after+.015
                if count>MAX_FILES-2:
                    if status is not None:
                        status.append(f"文件数量已到留图上限，已存至少 {count} 个，上限 {MAX_FILES} 个")
                    return 0
                if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                    return 0
                # Windows 的 DirEntry 已带文件大小，链接数未知时为 0。这里只累计每个目录项的完整大小。
                # 不按文件标识去重，硬链接也逐项计入，绝不通过旧路径读原文或写入。
                # 新附图和报告仍由 _create 独占创建、核实句柄，导出和打开旧附件仍分别核验真实文件。
                meta=entry.stat(follow_symlinks=False)
                if getattr(meta,'st_file_attributes',0)&0x400 or meta.st_nlink>1:
                    return 0
                total+=meta.st_size
                if total>=MAX_BYTES:
                    break
    finally:
        if stats is not None:
            stats.update(count=count,scan=time.monotonic()-started-checked,checks=checked,polls=polls)
    space=max(0,MAX_BYTES-total)
    if space<MAX_TEXT:
        if status is not None:
            status.append(f"现场目录已接近 {MAX_BYTES//1024**2} MiB 上限，现有 {total//1024**2} MiB")
        return 0
    # 只为本次报告和原帧计算余量。同步和异步留图共用同一保留线，不删除或覆盖旧证据。
    import shutil
    disk_at=time.monotonic()
    try:
        free=shutil.disk_usage(folder).free
    finally:
        if stats is not None:
            stats["disk"]=time.monotonic()-disk_at
    reserve=_reserve(folder)
    available=max(0,free-reserve)
    space=min(space,available)
    if status is not None:
        if available<MAX_TEXT:
            status.append(f"存储盘可用 {free//1024**2} MiB，已到 {reserve//1024**2} MiB 保留线")
        elif available<MAX_TEXT+MAX_IMAGE:
            status.append(f"存储盘可用 {free//1024**2} MiB，原帧超过剩余空间时只留文字")
        elif count*10>=MAX_FILES*9 or total*10>=MAX_BYTES*9:
            status.append(f"留图容量已用九成以上，当前 {count}/{MAX_FILES} 个文件，"
                          f"{total//1024**2}/{MAX_BYTES//1024**2} MiB")
    return space


def _create(path,data):
    """仅在已核实的位置独占新建。写盘问题不得触发程序清理或覆盖已有证据。"""
    if path.parent!=directory(create=False) or path.resolve()!=path:
        raise OSError("报错目录已变化")
    with path.open("xb") as out:
        if os.fstat(out.fileno()).st_nlink!=1 or path.resolve()!=path:
            raise OSError("报错文件位置有变化")
        if out.write(data)!=len(data):
            raise OSError("未写完整")
        out.flush()


def enabled(history):
    prefs=history._prefs
    return bool(prefs and prefs.save_failure_scene is True and prefs.save_events is True
                and prefs.save_runs is True and not prefs.read_only and prefs.approved)


def prepare_battle(history,stop,log):
    """战斗输入看护启动前预载一次，避免首次寻奖报错时争用调度。只为允许留图的任务加载。"""
    from modules.control import desktop,session_guard
    if not enabled(history) or getattr(stop,"_maid49_sync_scene",False):
        return
    if not session_guard.emergency_ready(stop):
        # 没有整轮监听的分段入口沿用原帧同步检查，不把首次加载推迟到转镜时。
        stop._maid49_sync_scene=True
        return
    from modules.control.vision import vision
    start=time.monotonic()
    try:
        loaded=vision.preload_evidence()
    except desktop.Stopped:
        raise
    except Exception as error:
        # 本轮仅改为同步扫描同一张已遮号副本，不在转镜过程中反复建模或跳过隐私检查。
        stop._maid49_sync_scene=True
        if not stop.is_set():
            from modules.recovery import incidents
            incidents.report(history,"exception",log,stop,error=error,text_only=True,
                             origin="modules/recovery/failure_scene.py · prepare_battle")
            log("独立留图引擎未就绪，本轮改用原帧同步隐私检查")
    else:
        if loaded:
            log(f"留图隐私引擎预载 {round((time.monotonic()-start)*1000)} 毫秒 · 未申请战斗输入")
    if stop.is_set():
        raise desktop.Stopped("预载期间已停止")


def _pointer_layer(win):
    """仅在保存现场图时辨认本机的透明光标绘制层，不放行工具栏、通知、窗口遮挡或输入。"""
    from pathlib import Path
    from modules.control import desktop
    gui,wc,ct=desktop.gui,desktop.wc,desktop.ct
    if gui.GetClassName(win)!="CodexComputerUseCursorOverlay":
        return False
    expected=wc.WS_EX_NOACTIVATE|wc.WS_EX_LAYERED|wc.WS_EX_TRANSPARENT|wc.WS_EX_TOOLWINDOW
    if gui.GetWindowLong(win,wc.GWL_EXSTYLE)&expected!=expected:
        return False
    _,pid=desktop.win32process.GetWindowThreadProcessId(win)
    root=Path(os.environ.get("LOCALAPPDATA",""))/"OpenAI"/"Codex"/"runtimes"/"cua_node"
    if not root.is_absolute() or root.resolve()!=root:
        return False
    proc=desktop.win32api.OpenProcess(wc.PROCESS_QUERY_LIMITED_INFORMATION,False,pid)
    try:
        name=ct.create_unicode_buffer(32768)
        length=ct.c_ulong(len(name))
        if not ct.windll.kernel32.QueryFullProcessImageNameW(ct.c_void_p(int(proc)),0,name,ct.byref(length)):
            return False
        actual=Path(name.value)
        if actual.resolve()!=actual or not actual.is_relative_to(root):
            return False
        relative=actual.relative_to(root).parts
        return (len(relative)==8 and re.fullmatch("[0-9a-fA-F]{8,64}",relative[0]) is not None
                and relative[1:]==("bin","node_modules","@oai","sky","bin","windows","codex-computer-use.exe")
                and desktop.win32process.GetWindowThreadProcessId(win)[1]==pid)
    finally:
        proc.Close()


def _visible(ctx,*,picture=False):
    """先验证焦点、客户区和停止标志，再排除游戏上方与客户区相交的可见窗口。"""
    from modules.control import desktop
    # 只读核图直接走 _pixels，不更新业务 frame_epoch。由本次采集令牌和样本复核焦点代次。
    if ctx.stop.is_set() or ctx.focus_pending.is_set() or not picture and ctx.frame_epoch!=ctx.focus_epoch:
        return False
    ctx._check_stop()
    game=ctx.game
    game.verify()
    if ctx._cover() is not None or ctx._committing:
        return False
    watcher=vars(ctx).get("_watch")
    if watcher and watcher.held and watcher.held.active:
        return False
    return capture_visible(ctx,game)


def _not_drawn(win,layered,client):
    """只排除系统明确报告未绘制的窗口。透明点击、置顶或无激活样式都不等于像素透明。"""
    from modules.control import desktop
    ct=desktop.ct
    target=ct.c_void_p(win)
    hidden=ct.c_uint32()
    # Windows 10/11 的 DWMWA_CLOAKED=14，WS_VISIBLE 仍可能为真。
    if (ct.windll.dwmapi.DwmGetWindowAttribute(target,14,ct.byref(hidden),ct.sizeof(hidden))==0
            and hidden.value):
        return True
    # 本进程和原窗均已核对为物理像素，再用实际可见边框去掉系统不可见的缩放边。
    rect=(ct.c_long*4)()
    if (ct.windll.dwmapi.DwmGetWindowAttribute(target,9,ct.byref(rect),ct.sizeof(rect))==0
            and rect[0]<rect[2] and rect[1]<rect[3]):
        left,top,right,bottom=client
        if rect[0]>=right or rect[1]>=bottom or rect[2]<=left or rect[3]<=top:
            return True
    if layered:
        opacity,flags=ct.c_ubyte(255),ct.c_uint32()
        # LWA_ALPHA=2 只在系统确认全窗透明度为零时排除，不能由颜色键推断。
        if (desktop.USER.GetLayeredWindowAttributes(target,None,ct.byref(opacity),ct.byref(flags))
                and flags.value&2 and opacity.value==0):
            return True
    # NULLREGION=1 表示窗口区域为空，未设置区域和 API 失败均不能据此排除。
    bounds=(ct.c_long*4)()
    return desktop.USER.GetWindowRgnBox(target,ct.byref(bounds))==1


def capture_obstacle(ctx,game):
    """返回固定的拒绝原因或空串。只核对窗口和相交范围，不读取其他窗口的文字、像素或进程名。"""
    from modules.control import desktop
    gui,wc=desktop.gui,desktop.wc
    if ctx.stop.is_set() or ctx.focus_pending.is_set():
        return "已急停或正在恢复焦点"
    if ctx.game is not game or desktop.Game.inspect(game.hwnd)!=game:
        return "原窗绑定或客户区有变化"
    if gui.GetForegroundWindow()!=game.hwnd or gui.IsIconic(game.hwnd) or not gui.IsWindowVisible(game.hwnd):
        return "原窗不在前台或已隐藏"
    left,top=game.origin
    width,height=game.size
    win=game.hwnd
    # _cover 只查五个位置。另查 Z 顺序，避免小通知、浮层或其他窗口进入游戏截图。
    for _ in range(256):
        win=gui.GetWindow(win,wc.GW_HWNDPREV)
        if not win:
            if (ctx.stop.is_set() or ctx.focus_pending.is_set() or ctx.game is not game
                    or gui.GetForegroundWindow()!=game.hwnd):
                return "枚举结束时原窗或焦点已变化"
            return ""
        if not gui.IsWindowVisible(win) or gui.IsIconic(win):
            continue
        a,b,c,d=gui.GetWindowRect(win)
        dx,dy=min(left+width,c)-max(left,a),min(top+height,d)-max(top,b)
        if dx<=0 or dy<=0:
            continue
        layered=bool(gui.GetWindowLong(win,wc.GWL_EXSTYLE)&wc.WS_EX_LAYERED)
        if _not_drawn(win,layered,(left,top,left+width,top+height)) or _pointer_layer(win):
            continue
        source="本程序窗口" if desktop.win32process.GetWindowThreadProcessId(win)[1]==os.getpid() else (
            "分层窗口" if layered else "其他窗口")
        return f"{source}与游戏重合 {dx}×{dy}"
    return "窗口层次未查完"


def capture_visible(ctx,game):
    """分身核图与保存沿用同一套原窗可见性判断。"""
    return not capture_obstacle(ctx,game)


class _CheckedFrame(NamedTuple):
    """一张已通过文字隐私检查的原帧。只在本轮首图记录中保留弱引用、采集摘要与遮罩选择。"""
    image:weakref.ReferenceType
    key:tuple
    menu:bool
    world:bool
    chronicle_mask:tuple|None=None


class _SceneNote(NamedTuple):
    """只标识写成的本地文字记录，不是图片凭据，不持有控制器、异常或原图。"""
    run:object
    number:int
    stamp:str
    code:str


def recorded(error):
    """仅认同一异常对象在本轮成功写入的首报。新包装、松键故障不继承内层的标记。"""
    if isinstance(error,Exception):
        note=vars(error).get("_maid_scene_note")
        first=vars(error).get("_maid_first_incident")
        if type(note) is _SceneNote and type(first) is tuple and len(first)==2 and first[0] is note.run:
            return note
    return None


def _chronicle_task_mask(page,details):
    """只在同一张纪事整页内确认唯一的固定任务标题，返回其遮罩。日志不写画面原文。"""
    from modules.control.vision import position,vision
    from modules.daily_rewards.passbook import CHAPTERS

    # 整页识别已去空白。只认完整的一次任务，不采纳残词、拼行、额外内容或重复登录提示。
    hits=[t for t in page.labels if "登录" in t.text]
    if len(hits)!=1 or hits[0].text not in ("登录游戏1次","登录游戏１次"):
        details.append("纪事原帧  任务文字不完整或不唯一，未排除隐私风险")
        return None
    task=hits[0]
    # passbook 的首卡纸面从 y=368 起，标题中心约 +26，上下界按 _title_row，横向采用任务标题列。
    if not (task.bounds and vision.literal_score(task.text,task.confidence)
            and position.inside(task.x,task.y,(464,368,742,416))):
        details.append("纪事原帧  首卡任务标题缺少可靠的实测位置或分数")
        return None
    l,t,r,b=task.bounds
    if not (0<l<=task.x<r<position.WIDTH and 0<t<=task.y<b<position.HEIGHT):
        details.append("纪事原帧  首卡任务标题边界不完整")
        return None
    # 只在额外的冲突检查中排除已核准的这一行。原整页继续走所有隐私规则，包括邮件页。
    other="".join(mark.text for mark in page.labels if mark is not task)
    if page.blocking_notice() or any(word in other for word in (
            "登录","登陆","登出","账号","帐号","手机","身份","隐私","协议","短信","验证","认证","扫码",
            "实名","密码","绑定","个人信息","支付","充值","聊天","私聊","私信","好友","通讯录","邮件",
            "邮箱","邮政","月卡","剩余天数","点击领取","重新连接","断开连接","连接中断")):
        details.append("纪事原帧  同屏存在其他风险或提示层")
        return None

    # 去掉回查源，只用整页已有实测标签。页名、不同栏目和同行进度任选两个独立依据。
    sheet=vision.Page(page.labels)
    title=sheet.exact(("侦探行令",),(99,25,219,65)) or sheet.exact(("纪事",),(100,66,172,105))
    columns=[mark for name,y in CHAPTERS if (mark:=sheet.exact((name,),(126,y-28,269,y+28)))]
    if any(a.y>=c.y for a,c in zip(columns,columns[1:])):
        details.append("纪事原帧  栏目顺序冲突")
        return None
    # 进度位于标题下方同卡内。纸面最长 110，标题中心距上沿 26，不使用下一张卡的进度。
    progress=any(mark.bounds and mark.text in ("1/1","(1/1)","（1/1）")
                 and vision.literal_score(mark.text,mark.confidence)
                 and position.inside(mark.x,mark.y,(442,394,742,478)) and 0<mark.y-task.y<=110-26
                 for mark in page.labels)
    header=bool(title and title.bounds)
    count=sum(bool(mark.bounds) for mark in columns)
    details.append(f"纪事原帧  页名 {int(header)}  有序栏目 {count}  同卡进度 {int(progress)}")
    if header+count+progress<2:
        details.append("纪事原帧  独立依据不足，未排除隐私风险")
        return None
    # 只遮实测任务文字，沿用 passbook._description 的八像素笔画留白，不遮邻行或右侧回执。
    return max(0,l-8),max(0,t-8),min(position.WIDTH,r+8),min(position.HEIGHT,b+8)


# 每张只读副本 1920×1080×3 字节。连同正在处理的一张，四张原帧合计不到 24 MiB。
# 工作者只拿遮号副本，不能读取控制器、写文件或触碰输入。引擎在整个进程内串行使用。
_SCAN_LIMIT=4
_scan_lock=threading.Lock()
_scan_queue=deque()


class _PrivacyFrame:
    def __init__(self,source):
        self.source=source
        self.done=threading.Event()
        self.cancel=threading.Event()
        self.result=None
        self.notes=[]
        self.started=time.monotonic()

    def check(self,image):
        """只处理已遮号的固定副本。后台出错只交还文字原因，不能换图或漏过隐私检查。"""
        try:
            from modules.control.vision import vision
            from modules.recovery import ocr_review
            if self.cancel.is_set():
                return
            with ocr_review.privacy_check():
                page=vision.audit_frame(image,self.notes)
                elapsed=time.monotonic()-self.started
                self.notes.append(f"隐私文字检查  {self.source}原帧独立补扫  {elapsed*1000:.0f} 毫秒（含排队）")
                if not self.cancel.is_set():
                    self.result=_private_jpeg(image,page,self.cancel,self.notes,[])
        except Exception:
            # 只向原执行线程退回这份已经遮号的固定副本。不得将异常文字或原始图像写入日志。
            self.retry=image
            self.result=(None,"原帧独立隐私检查异常，保留文字，不补拍")
        finally:
            self.notes.append(f"原帧隐私识别与编码耗时  {(time.monotonic()-self.started)*1000:.0f} 毫秒")


def _scan_batch():
    """队首完成后才交下一张。队列空时退出，启动与退出由同一把短锁保护。"""
    while True:
        with _scan_lock:
            job,frame=_scan_queue[0]
        job.check(frame)
        del frame
        with _scan_lock:
            _scan_queue.popleft()
            job.done.set()
            if not _scan_queue:
                return


def _start_scan(frame,source):
    """战斗仍只交一张。寻奖连报可排队，工位无法接收时同步处理本帧，绝不覆盖旧图。"""
    from contextvars import Context
    with _scan_lock:
        if len(_scan_queue)>=_SCAN_LIMIT or _scan_queue and source!="寻奖":
            return None
        item=_PrivacyFrame(source)
        frame.setflags(write=False)
        _scan_queue.append((item,frame))
        if len(_scan_queue)==1:
            try:
                threading.Thread(target=Context().run,args=(_scan_batch,),name="ScenePrivacy",daemon=True).start()
            except Exception:
                _scan_queue.pop()
                frame.setflags(write=True)
                return None
    return item


class _PendingScene(NamedTuple):
    """主执行线程独占的首报快照。row 是原时间线中的同一条记录，不凭时间或文字找相似项。"""
    job:_PrivacyFrame
    row:list
    ctx:object
    game:object
    stop:object
    folder:object
    stamp:str
    scope:tuple
    body:bytes
    run:object
    space:int
    notes:dict|None
    ticket:object
    code:str


def _defer(history,ctx,error,stop,job,folder,stamp,scope,body,kind,when,space,code):
    """固定序号、正文、原窗和事件时间，只有主执行线程能把已过隐私审查的图交给原始索引。"""
    from modules.recovery import run_trace
    trace=history._trace
    run_trace.put(history,"流程",{"序号":history._scene_seq,"检查结果":job.source+"原帧已固定，后台核查隐私"},ctx=ctx,now=when)
    run_trace.flush(history,ctx=ctx,force=True)
    head=len(trace["queued"])
    run_trace.put(history,"现场",{"原因":kind,"序号":history._scene_seq},ctx=ctx,now=when)
    if len(trace["queued"])!=head+1 or trace["broken"]:
        job.cancel.set()
        raise OSError("留图索引未取得本轮位置")
    ticket=object()
    if isinstance(error,Exception):
        error._maid_pending_frame=ticket
    if history._battle_scan is None:
        history._battle_scan=deque()
    history._battle_scan.append(_PendingScene(job,trace["queued"][-1],ctx,ctx.game,stop,folder,stamp,
        scope,body,history._scene_run,space,vars(error) if isinstance(error,Exception) else None,ticket,code))


def pending_frame(history,error,code):
    """只合并正由本轮核查的同一异常，不把未落盘的原图计作已保存。"""
    pending=getattr(history,"_battle_scan",None)
    return bool(pending and isinstance(error,Exception) and any(
        item.code==code and item.run is history._scene_run and vars(error).get("_maid_pending_frame") is item.ticket
        for item in pending))


def settle_frame(history,*,wait=False,make_room=False):
    """空手时依次交还完成的原件。队满只等腾出一格，结束时按序收齐。急停不等识字线程。"""
    pending=getattr(history,"_battle_scan",None)
    while pending:
        first=pending[0]
        job=first.job
        while not job.done.is_set() and not first.stop.is_set() and time.monotonic()-job.started<30:
            if not wait and not (make_room and len(pending)>=_SCAN_LIMIT):
                return False
            job.done.wait(.015)
        _save_checked(history,pending.popleft())
    return True


def _save_checked(history,item):
    """在原任务线程核验归属后独占创建脱敏附件。只能修改预留行，不能根据后续画面重新判定。"""
    job,row,ctx,game,stop,folder,stamp,scope,body,run,space,notes,ticket,code=item
    def bound():
        return (enabled(history) and run is history._scene_run and ctx.game is game
                and not ctx.focus_pending.is_set() and ctx.focus_epoch==scope[1]
                and history._scene_controller is ctx and history is ctx.run_record)

    try:
        finished=job.done.is_set()
        outcome=job.result if finished else None
        if not outcome:
            job.cancel.set()
            outcome=None,"急停或留图复核尚未完成，保留文字，不另取图"
        retry=getattr(job,"retry",None) if finished else None
        if retry is not None and not stop.is_set() and bound():
            history._disable_battle_scan=True
            from modules.recovery import ocr_review
            from modules.control.vision import vision
            try:
                with ocr_review.privacy_check():
                    job.notes.append("独立扫描未完成，复用已遮号的同一副本同步核验")
                    outcome=_private_jpeg(retry,vision.scan(retry),stop,job.notes,[])
            except Exception:
                history._feedback_warning=True
                outcome=None,"同一副本隐私复核仍异常，只保留文字，不补拍"
        pair,reason=outcome
        data=pair[0] if pair else None
        # 本次只允许交还锁定的原图。期间的新输入不借用旧图，也不替换原序号。
        if stop.is_set():
            data,reason=None,"本轮已停止，只保留文字，不补拍"
        elif not bound():
            data,reason=None,"原任务、焦点或窗口发生变化，只保留文字"
        if data:
            import shutil
            if len(data)+MAX_TEXT>min(space,shutil.disk_usage(folder).free-_reserve(folder)):
                data,reason=None,"保存空间不足，保留文字"
        name=stamp+".jpg" if data else ""
        if name:
            try:
                _create(folder/name,data)
            except OSError:
                name,reason="","原判定图写入失败，保留排查记录"
        note=reason+"\n"+"\n".join(job.notes) if finished else reason
        body=body.replace(b"__SCENE_JPEG__",(name or "未保存截图").encode(),1)
        body=body.replace(b"__SCENE_PRIVACY__",note.encode(),1)
        if len(body)>MAX_TEXT:
            raise ValueError("诊断正文超过容量")
        _create(folder/(stamp+".txt"),body)
        row[3]["检查结果"]=reason
        row[4]=[stamp,hashlib.sha256(body).hexdigest(),hashlib.sha256(data).hexdigest() if name else ""]
        if notes is not None:
            # 仅保存异常的附加字段，不保存异常对象、调用栈、控制器或截图。
            if history._battle_receipt is None:
                history._battle_receipt=[]
            history._battle_receipt.append((row,notes,scope,run,ticket,code))
    except Exception:
        history._feedback_warning=True
        row[3]["检查结果"]="原帧保存异常，仅保留触发时的事件"


def confirm_index(history,rows):
    """附件和时间线均落盘后才登记同图凭据。不把后台等待、丢弃或失败计成保存成功。"""
    receipts=history._battle_receipt
    history._battle_receipt=None
    for row,notes,scope,run,ticket,code in receipts or ():
        if (history._scene_run is not run or notes.get("_maid_pending_frame") is not ticket
                or not any(item is row for item in rows) or not row[4]):
            continue
        stamp,_,image=row[4]
        seq=row[3]["序号"]
        notes["_maid_scene_note"]=_SceneNote(run,seq,stamp,code)
        if image:
            notes["_maid_scene_token"]=ticket
            history._saved_error_frame=(ticket,scope,stamp,seq)


def _image(history,ctx,error,stop,sample,details,*,marks,previous=None,parallel=False):
    """返回原帧的（脱敏 JPEG、可选复核依据）和说明。没有可信原图时只交说明，不补拍。"""
    from modules.control import desktop
    from modules.control.vision import vision
    if ctx is None or sample is None:
        return None,"本步骤无可信的判定帧，未另取画面"
    if not sample.clear_at_capture:
        return None,(sample.capture_issue or "原帧未取得采集前后凭据")+"，只保留文字，不补拍"
    if stop.is_set() or isinstance(error,(desktop.Stopped,desktop.Obscured,desktop.ReleaseUnconfirmed)):
        return None,"急停、失焦、遮挡或松键状态发生变化"
    from modules.recovery import incidents
    if any(isinstance(item,(desktop.Stopped,desktop.Obscured,desktop.FocusChange,vision.ManualNotice))
           for item in incidents.causes(error,context=True)) or getattr(history,"_feedback_cause","") in (
            "manual","version","focus","guard","cancel","launch","exit"):
        return None,"涉及本人确认、版本、启动或窗口保护"
    picture=incidents.picture_bound(history,ctx)
    if not isinstance(ctx,desktop.Controller) or ctx.run_record is not history and not picture:
        return None,"未绑定本次执行器"
    if not ctx.writable:
        from modules.control import safety
        if picture:
            from modules.background import desk_lease
            desk_lease.require_here(ctx.game.pid)
            if safety.Seal(ctx.game,history._prefs).identity!=history._picture_capture.identity:
                return None,"分身核图的原进程或版本已变"
        elif incidents.estimate_observer(history,ctx):
            safety.Seal(ctx.game,history._prefs)
        else:
            return None,"本次只读观察未启用现场图"
        if ctx.stop.is_set():
            return None,"只读观察已停止，未保存画面"
    # 已在拒绝现场核准的首帧可能早于同一次连续动作中下一次按键。写盘期间仍不能换序。
    serial=sample.delivered if sample.flush_input is None else sample.flush_input
    if (ctx.game is not sample.game or ctx.focus_epoch!=sample.epoch or ctx.delivered!=serial
            or sample.image.shape!=(1080,1920,3) or not _visible(ctx,picture=picture)):
        return None,"原窗口、焦点、输入代次或遮挡状态不符"
    if sample.phase in ("enter","login","monthly_claim","monthly_wait","monthly_close","disconnect",
                        "postal","mail","mail_open","mail_back","mail_claim"):
        return None,"登录、月卡、邮件或验证界面仅留步骤"
    # 只复制已被控制器遮号的对象。过滤在本轮内存中进行，后续输入不可复用这份副本。
    frame=sample.image.copy()
    # 按下前的拒绝可能被包装为另一种异常。仅此类首报及同一对象的复报核内容，
    # 不给普通战斗帧做摘要。先验完整副本，连遮号区内发生的变化也不能沿用上次判断。
    if previous is not None and previous.image() is not sample.image:
        previous=None
    pending=type(error) is desktop.InputPending
    key=None
    if ((pending or previous is not None) and ctx.writable and not sample.image.flags.writeable
            and frame.dtype==desktop.np.uint8 and sample.phase==ctx.phase and sample.delivered==serial):
        key=(sample.at,sample.phase,sample.camera,sample.delivered,hashlib.sha256(frame).digest())
    # 核号在旧位置四周各 150 搜索。报错保存遮住完整搜索区，不从尚未识别的数字推断应遮哪里。
    from modules.control.vision import position
    x,y,r,b=position.UID_MASK
    frame[y:b,x:r]=0
    # 纪念品画面的蓝色装饰也会触发月卡单锚点。仍在本号有效旅馆局时，
    # 后续用同一原图的选卡标题和查看入口区别。完整月卡、隐私页和其他未知页照旧不留图。
    # 月卡蓝花与左下遮号区不相交。同对象的内容或采集依据已变时，连原有几何缓存也不借。
    changed=previous is not None and (key is None or previous.key!=key)
    login=vision.login_offset(frame if changed else sample.image)
    hotel_offer=weekly=False
    if login is not None:
        hotel_offer=(getattr(ctx,'task_id',None)=='hotel' and
                     getattr(getattr(ctx,'journal',None),'active',False))
        exploring=sample.phase in ("book_walk","book_open","hero_walk","hero_open")
        # 周本蓝色背景可命中单枚花章。只有选阶、入场或预检退层才核实同帧三处实测标志。
        task=getattr(ctx,"task_id",None)
        weekly=(task in ("case_preview","case_run") and sample.phase in ("material_list","material_enter")
                or task=="preflight" and sample.phase=="menu_return")
        # 待办切页时此处只有一枚图案，未查天数和按钮。保留原隐私拒图，不把它写成业务判页。
        if sample.phase=="training" and not hotel_offer:
            return None,"隐私检查命中单个蓝色图案，未确认页面性质，仅留步骤"
        if (not (hotel_offer or exploring or weekly) or vision.login_reward_card(frame)
                or exploring and not vision.exploration(frame)):
            return None,"可能是月卡或登录奖励，仅留步骤"
    # 有整页识别结果时直接核同一对象；否则只在首次异常时用已冻结副本检查隐私。绝不重新取屏。
    scan_at=time.monotonic()
    marks.append(("隐私文字",scan_at))
    page=None if changed else vision.frame_page(sample.image)
    if weekly and page is not None and sample.image[y:b,x:r].any():
        # 业务页可能只遮住默认编号位置。另扫已按最大范围遮号的副本，不借用局部识别结果。
        page=None
    # 复用只代替相同遮号图的补扫。已有业务整页或当前出现月卡锚点时，仍按原流程独立核验。
    checked=None
    remember=False
    if page is not None:
        mode="复用判定帧整页"
    elif login is None and previous is not None and not changed:
        checked=previous
        mode="复用同一原帧隐私检查"
    else:
        ctx._check_stop()
        if (parallel and not getattr(stop,"_maid49_sync_scene",False)
                and login is None and not picture and ctx.writable and ctx.game is sample.game
                and ctx.focus_epoch==sample.epoch and not ctx.focus_pending.is_set()
                and ctx.delivered==serial and ctx.run_record is history and not stop.is_set()):
            job=_start_scan(frame,parallel)
            if job:
                return job,job.source+"原帧已固定"
        page=vision.scan(frame)
        remember=pending and key is not None and login is None
        mode="原帧遮号后补扫"
    scanned=time.monotonic()
    marks.append(("判页和遮挡",scanned))
    details.append(f"隐私文字检查  {mode}  {(scanned-scan_at)*1000:.0f} 毫秒")
    ctx._check_stop()
    if login is not None:
        if weekly:
            from modules.dungeon import material_cards,tiers
            specific=(not page.has("登录","登出","账号","手机","身份","隐私","短信","个人信息","支付","充值",
                                   "聊天","私信","好友","邮件","邮箱","邮政","通讯录")
                      and tiers.preview_name(page) in material_cards.CASES)
        elif hotel_offer:
            def anchored(name,region):
                """标题和入口独立取本帧坐标，不拿上一次业务判断覆盖本次隐私检查。"""
                return any(t.text==name and t.bounds and t.confidence>.60 and position.inside(t.x,t.y,region)
                           for t in page.labels)
            specific=any(anchored(kind+'选择',(29,25,352,110)) and anchored('查看'+kind,(1283,29,1493,92))
                         for kind in ('纪念品','催化剂','礼宾卡'))
        else:
            specific=page.world() and page.has("实战锻炼","英雄的道路","开启历练")
        if (not specific or page.has("剩余天数","点击领取","月卡","购买","验证") or page.blocking_notice()):
            return None,"孤立月卡图案且本页证据不足或有遮挡，只保留步骤"
    result=_private_jpeg(frame,page,stop,details,marks,login=login,checked=checked,remember=remember,
                         key=key,sample=sample,ctx=ctx)
    ctx._check_stop()
    if (ctx.game is not sample.game or ctx.focus_pending.is_set() or ctx.focus_epoch!=sample.epoch
            or ctx.delivered!=serial or picture and not incidents.picture_bound(history,ctx)
            or not picture and (ctx.run_record is not history or ctx.frame_epoch!=ctx.focus_epoch)):
        return None,"隐私核验期间原窗口、焦点或输入发生变化，只保留文字"
    return result


def _private_jpeg(frame,page,stop,details,marks,*,login=None,checked=None,remember=False,key=None,
                  sample=None,ctx=None):
    """同步和独立留图共用一份隐私审查和遮挡规则。独立副本不带控制器，不能借用纪事特例。"""
    from modules.control.vision import position
    if checked is None:
        # 固定编号按原检查顺序分配，只记首个命中编号，禁止记录画面文字。
        reason="可能包含登录、个人信息或通信内容"
        if page.at_start():
            return None,reason+"（P00）"
        rules=("扫码","二维码","实名","手机号","验证码","隐私政策","用户协议",
            "密码","账号管理","安全验证","绑定手机","验证身份","聊天记录","私聊","邮件详情","好友申请","个人资料",
            "切换账号","复制编号","昵称","名片","用户中心","联系客服","支付方式","充值中心","登录账号","账号登录",
            "扫码登录","登录游戏","重新登录")
        text=page.text
        chronicle_mask=None
        for index,word in enumerate(rules,1):
            if word in text:
                if (ctx is not None and word=="登录游戏" and login is None and sample.phase==ctx.phase
                        and sample.phase in ("pass_chronicle","pass_experience")):
                    chronicle_mask=_chronicle_task_mask(page,details)
                    if chronicle_mask is not None:
                        continue
                return None,reason+f"（P{index:02d}）"
        if page.local_mail():
            return None,reason+"（P99）"
    if checked is not None:
        menu,world=checked.menu,checked.world
        chronicle_mask=checked.chronicle_mask
    else:
        menu,world=page.main_menu(),page.world()
        if remember:
            checked=_CheckedFrame(weakref.ref(sample.image),key,menu,world,chronicle_mask)
    if (menu or world or chronicle_mask is not None) and not frame.flags.writeable:
        frame=frame.copy()
    if chronicle_mask is not None:
        # 同一拒绝被包装上报时也必须重施遮罩，不能只复用“检查通过”。
        left,top,right,bottom=chronicle_mask
        frame[top:bottom,left:right]=0
        details.append(f"纪事原帧  已遮首卡任务文字  左上 ({left},{top})  右下开边 ({right},{bottom})")
    if menu:
        frame[:345+position.MASK_RADIUS,:1100+position.MASK_RADIUS]=0
    if world:
        frame[695-position.MASK_RADIUS:,:530+position.MASK_RADIUS]=0
    import cv2
    encode_at=time.monotonic()
    marks.append(("JPEG 编码",encode_at))
    ok,data=cv2.imencode(".jpg",frame,[cv2.IMWRITE_JPEG_QUALITY,95])
    encoded=time.monotonic()
    marks.append(("编码后复核",encoded))
    details.append(f"原帧 JPEG 编码  {(encoded-encode_at)*1000:.0f} 毫秒")
    if not ok or len(data)>MAX_IMAGE or stop.is_set():
        return None,"图像编码失败、超出容量或已停止"
    return (data.tobytes(),checked),"原判定帧，左下角 UID 已遮挡，没有重新截图"


def location(frame,number,*,tk=False):
    """从本项目栈帧提取位置，路径、用户变量、源码行及第三方内容一律不传给日志。"""
    module=frame.f_globals.get("__name__","")
    name=frame.f_code.co_name
    if (type(module) is str and (tk and module=="app" or re.fullmatch(r"(?:modules|ui)(?:\.[A-Za-z_0-9]+)+",module))
            and re.fullmatch("[A-Za-z_0-9<>]+",name)):
        return f"{module.replace('.','/')}.py  第 {number} 行  {name}"
    return ""


def _stack(error):
    """只保留本项目中的相对文件名、函数和行号。禁止异常原文、局部变量、路径及源码行。"""
    lines=[]
    seen=set()
    while error is not None and id(error) not in seen and len(seen)<4:
        seen.add(id(error))
        name=type(error).__name__
        lines.append(name if re.fullmatch("[A-Za-z_][A-Za-z_0-9]{0,74}",name) else "程序异常")
        # app.py 是独立入口。只给 TclError 补它的项目栈帧，端别与阶段限定为固定文字。
        tk=name=="TclError"
        state=vars(error).get("_maid49_tk_state") if tk else None
        if (type(state) is tuple and len(state)==4 and all(type(flag) is bool for flag in state[:3])):
            child,closing,destroyed,source=state
            role="分身端" if child else "主端"
            phase="根窗销毁已开始" if destroyed else "已请求关闭" if closing else "运行中"
            if type(source) is not str or source not in ("界面回调","销毁收尾","撤销计时器","撤销任务","消息处理",
                                                        "收尾","计时","窗口探测","窗口信息","分身","退出监视"):
                source="其他界面处理"
            lines.append(f"  {role} · {phase} · {source}")
        tb=error.__traceback__
        frames=[]
        while tb is not None and len(frames)<64:
            line=location(tb.tb_frame,tb.tb_lineno,tk=tk)
            if line:
                frames.append("  "+line)
            tb=tb.tb_next
        lines.extend(frames[-18:])
        error=error.__cause__ or (None if error.__suppress_context__ else error.__context__)
    return lines


def terminal_info(history,error):
    """现场与上层引用共用终态分类及脱敏提示，不直接记录异常原文。"""
    from modules.control import safety
    from modules.management.orchestration import feedback
    cause=getattr(history,"_feedback_cause","other")
    prompt="执行异常，详见本次分类和调用位置"
    if isinstance(error,OSError):
        prompt="系统或本机记录无法访问，操作已停止"
    elif error is not None and len(error.args)==1 and type(error.args[0]) is str:
        prompt=safety.error_text(RuntimeError(error.args[0][:512]))
    return feedback._REASONS.get(cause,"其他异常"),prompt


def _report(history,ctx,error,now,reason,name,kind,details):
    """按固定白名单解释阶段、最近输入及待核状态。所有时间相对于本轮开始。"""
    from modules.management.orchestration import feedback,run_history,version_info
    stage=run_history.stage_name(history._stage)
    # 观察、退层或原页补按仍在运行，不能把被撤销的单次输入写成整个任务已停止。
    prompt=kind
    if kind=="任务异常":
        category,prompt=terminal_info(history,error)
    lines=[f"49号女仆  {version_info.PRODUCT}    {kind}",f"本机时间  {now:%Y-%m-%d %H:%M:%S.%f}",
           "本轮开始  "+getattr(history,"_feedback_start","未记录"),"任务  "+run_history.task_name(history._task),
           "阶段  "+stage, "提示  "+prompt,
           "现场  "+(name or "未保存截图"),"说明  "+reason,*details]
    if kind=="任务异常":
        lines.append("分类  "+category)
    if ctx is not None:
        s=vars(ctx)
        x,y=ctx.game.size
        lines.extend([f"客户区  {x} × {y}    坐标基准  1920 × 1080",
                      f"焦点代次  {ctx.focus_epoch}    画面代次  {ctx.frame_epoch}",
                      f"已发送输入  {ctx.delivered} 次    已登记动作  {ctx.actions} 次",
                      f"主菜单纠错计数  {getattr(ctx.stop,'_maid49_menu_returns',0)}",
                      "待核记录  "+str(len(history.pending))+" 笔",
                      "已登记受保护操作（含开局）  "+("是" if ctx.claim_attempted else "否")])
        from modules.recovery import run_trace
        if status:=run_trace.payment_state(ctx,history):
            lines.append("当前凭据  "+status)
        if s.get("coffee_ticket") is not None:
            lines.append("开局不代表已付行程。领取结果按页面回执核实。")
        if history.pending:
            lines.append("仍有待核动作，先查回执，不能从现场图推断可以补点。")
        if ctx.last_frame:
            lines.append(f"最后一次业务取帧距记录  {max(0,time.monotonic()-ctx.last_frame):.3f} 秒")
    lines+=["","最近的识别和任务步骤（距启动秒数）"]
    for ms,key in list(getattr(history,"_feedback_steps",()))[-256:]:
        text=feedback._DETAILS.get(key) or run_history.stage_name(key)
        lines.append(f"{ms/1000:9.3f}    {text}")
    lines+=["","最近的脚本输入（仅本次执行器，按下不代表页面已生效）"]
    for ms,phase,index,point,sent in history._scene_inputs:
        action=f"点击 ({point[0]}, {point[1]})" if point else "游戏按键"
        lines.append(f"{ms/1000:9.3f}    {run_history.stage_name(phase)}    {action}    "
                     + (f"已发出 #{index}" if sent else "准备输入"))
    lines+=["","本地调用位置（外层至内层）",*_stack(error)]
    return ("\n".join(lines)+"\n").encode("utf-8-sig")


def record(history,error,log,stop,*,kind,code,sample,details,wall,when,absence=""):
    """先固定现场的唯一编号和时间。一个异常一个文件名，同一轮后续报错单独留存。"""
    from modules.control import desktop,session_guard
    if not enabled(history):
        return
    if type(error) is desktop.Stopped and not history.pending and stop.is_set():
        return
    if getattr(history,"_private_login",False):
        sample=None
        absence="账号交接仅记录步骤"
    ctx=history._scene_controller
    from modules.recovery import run_trace
    indexed=False
    marks=[]
    # 只让普通副本的寻奖判定复用战斗留图通道。已打开奖励、领取、核账和其他阶段均保持原流程。
    seeking=bool(getattr(ctx,"phase",None)=="seek" and not vars(ctx).get("_reward_opened")
                 and not history.pending and code in ("motion","read","unstable","dungeon_return","blocked","same_page"))
    if (code=="battle" or seeking) and pending_frame(history,error,code):
        return
    if pending:=getattr(history,"_battle_scan",None):
        # 同一局从战斗切到寻奖也可以在队尾保留新图，避免等待前一张战斗图完成识字。
        consecutive=seeking and all(item.ctx is ctx and item.run is history._scene_run for item in pending)
        if not consecutive or len(pending)>=_SCAN_LIMIT:
            settle_frame(history,wait=not consecutive,make_room=True)
        run_trace.flush(history,ctx=ctx,force=True)
    try:
        # 同一次临按异常可能由看护和玩法逐层上报。只用同一个异常对象随身携带的标记关联，
        # 不持有异常堆栈或屏幕对象，不以相近时刻或同名步骤借用其他帧。
        link=getattr(history,"_saved_error_frame",None)
        from modules.recovery import incidents
        scope=(ctx.phase,ctx.focus_epoch,ctx.delivered,vars(ctx).get("camera_segments",0)) if ctx is not None else None
        # 同一拒绝可从看护传到旅馆。只沿显式原因认原图，同一时刻或同名阶段不足以关联。
        related=link[2] if (link and link[1]==scope and any(
            vars(item).get("_maid_scene_token") is link[0] for item in incidents.causes(error))) else None
        # 看护已保存该异常的拒绝图。业务随后补交 error.frame 也只能关联首图，不能换成另一附件。
        if related:
            sample=None
        if related and (code=="blocked" or code=="motion" and scope and str(scope[0]).startswith(("hotel_battle_","hotel_assist_"))):
            # 调用层的错误类型、位置已由 run_trace.incident 保留；此处不追加一条“缺图”的伪故障。
            log("同一异常 · 原判定图和明细见 "+related)
            return
        stamp=wall.strftime("%Y%m%d-%H%M%S-%f")+"-"+uuid.uuid4().hex[:8]
        if history._scene_first is None:
            history._scene_first=stamp
        details[:0]=[f"本轮异常序号  {history._scene_seq}","本轮首个异常  "+history._scene_first,
                     f"触发时刻  距任务开始 {when-history._start:.3f} 秒"]
        if trace:=getattr(history,"_trace",None):
            details.extend(["本轮编号  "+trace["key"],"任务批次  "+trace["group"],
                            "完整时间线见本轮排查明细，下列步骤与输入各保留最近 256 条。"])
        if sample:
            details.append(f"判定帧时刻  距任务开始 {sample.at-history._start:.3f} 秒")
            details.append(f"从取帧到判定  {max(0,when-sample.at)*1000:.0f} 毫秒")
        folder=directory(create=True)
        status=[]
        checked_at=time.monotonic()
        marks.append(("容量核对",checked_at))
        was_stopped=stop.is_set()
        cpu=time.thread_time()
        stats={}
        space=0
        try:
            space=_space(folder,status=status,check_stop=ctx._check_stop if ctx and not was_stopped else None,
                         stats=stats)
            # 目录枚举还不含待写附件。仅在最坏尺寸可能触线时结清重算，不能抢占首报的剩余配额。
            queued=len(getattr(history,"_battle_scan",None) or ())
            if queued and (stats["count"]+2*(queued+1)>MAX_FILES or space<(queued+1)*(MAX_TEXT+MAX_IMAGE)):
                settle_frame(history,wait=True)
                run_trace.flush(history,ctx=ctx,force=True)
                status=[]
                space=_space(folder,status=status,check_stop=ctx._check_stop if ctx and not stop.is_set() else None,
                             stats=stats)
        finally:
            checked_end=time.monotonic()
            cpu=time.thread_time()-cpu
            details.append(f"现场容量核对耗时  {(checked_end-checked_at)*1000:.0f} 毫秒")
            line=(f"容量核对前后已停止 {int(was_stopped)} → {int(stop.is_set())} · "
                  f"实查 {stats.get('count',0)} 个目录项 · 枚举 {stats.get('scan',0)*1000:.0f} 毫秒 · "
                  f"停止复核 {stats.get('polls',0)} 次共 {stats.get('checks',0)*1000:.0f} 毫秒 · "
                  f"磁盘余量 {stats.get('disk',0)*1000:.0f} 毫秒 · 本线程 CPU {cpu*1000:.0f} 毫秒")
            details.append(line)
            if space<MAX_TEXT:
                # 停止、拒绝写盘或磁盘异常时在原任务内存中保留区分依据，原异常照常向外传递。
                run_trace.put(history,"流程",{"检查结果":line},ctx=ctx)
        if space<MAX_TEXT:
            cause=status[0] if status else "现场目录存在非常规文件或链接，未写入"
            run_trace.put(history,"现场",{"原因":kind,"检查结果":cause+"，本次未写入现场文件"},ctx=ctx,now=when)
            indexed=True
            if not getattr(history,"_scene_capacity",False):
                history._scene_capacity=True
                log("报错现场 · "+cause+"，未保存新现场，旧文件已保留")
            return
        checked=None
        marks.append(("原窗和图像预检",checked_end))
        try:
            # 隐私复核不是新的业务判定。禁用局部二读，避免补读器自身故障在留证中再次触发。
            from modules.recovery import ocr_review
            with ocr_review.privacy_check():
                if related:
                    data,reason=None,"原判定图已关联至本轮异常序号 "+str(link[3])
                elif sample is None and absence:
                    data,reason=None,absence
                else:
                    review_start=time.monotonic()
                    previous=link[4] if link and len(link)==5 and link[1]==scope else None
                    parallel=None
                    if ((seeking or code=="battle") and not getattr(history,"_disable_battle_scan",False) and trace
                            and not trace["broken"] and not trace["closed"] and not history.pending
                            and ctx is not None and ctx.run_record is history and not ctx._committing
                            and not ctx._watch.held.active):
                        if seeking and sample is not None and sample.phase==ctx.phase:
                            parallel="寻奖"
                        elif code=="battle" and (ctx.phase.startswith(("hotel_battle_","hotel_assist_"))
                                or ctx.phase in ("battle","hero_fight","gear_fight","combat_tool")):
                            parallel="战斗"
                    result,reason=_image(history,ctx,error,stop,sample,details,marks=marks,previous=previous,
                                         parallel=parallel)
                    if isinstance(result,_PrivacyFrame):
                        details.append(f"主线程核窗、遮号和交图耗时  {(time.monotonic()-review_start)*1000:.0f} 毫秒")
                        body=_report(history,ctx,error,wall,"__SCENE_PRIVACY__","__SCENE_JPEG__",kind,details)
                        _defer(history,ctx,error,stop,result,folder,stamp,scope,body,kind,when,space,code)
                        indexed=True
                        try:
                            log(result.source+"纠错 · 已固定当时画面和日志 · "+stamp)
                        except desktop.Stopped:
                            raise
                        except Exception:
                            history._feedback_warning=True
                        return
                    data,checked=result if result else (None,None)
                    if checked is not None and checked is previous:
                        details.append("同帧隐私核验来源  "+link[2]+".jpg")
                    details.append(f"原帧隐私识别与编码耗时  {(time.monotonic()-review_start)*1000:.0f} 毫秒")
        except desktop.Stopped:
            raise
        except Exception:
            data,reason=None,"原判定帧未通过隐私或窗口检查，没有另拍画面"
        marks.append(("写入与索引",time.monotonic()))
        if data and (len(data)+MAX_TEXT>space or stop.is_set()):
            reason=("已停止，保留文字记录" if stop.is_set() else
                    f"原帧需要 {len(data)//1024} KiB，留给图片的余量 {max(0,space-MAX_TEXT)//1024} KiB，保留文字")
            data=None
        name=stamp+".jpg" if data else ""
        if data:
            try:
                _create(folder/name,data)
            except OSError:
                name,reason="","现场图未写完整，保留排查记录"
        if related and sample is None:
            details.append("同一异常的原判定图  "+related+".jpg（本轮同阶段同一输入）")
        # 上层报告直接指向同一拒绝的首图。索引仍归首条，避免重复登记或重复导出。
        body=_report(history,ctx,error,wall,reason,related+".jpg" if related else name,kind,details)
        if len(body)>MAX_TEXT:
            raise ValueError("报告超过容量")
        _create(folder/(stamp+".txt"),body)
        ref=[stamp,hashlib.sha256(body).hexdigest(),hashlib.sha256(data).hexdigest() if name else ""]
        notes_before=trace["notes"] if trace else 0
        run_trace.put(history,"现场",{"原因":kind,"检查结果":reason,"序号":history._scene_seq},
                      ctx=ctx,scene=ref,now=when)
        indexed=True
        run_trace.flush(history,ctx=ctx,force=True)
        # 无主任务时间线的只读核图和界面错误以本地正文为准。有时间线时须同步写成附件索引。
        saved_index=(trace and trace["notes"]>notes_before and not (
            trace["queued"] or trace["lost"] or trace["broken"] or trace["closed"]))
        if (isinstance(error,Exception) and recorded(error) is None
                and (saved_index or not hasattr(history,"_trace"))):
            vars(error)["_maid_scene_note"]=_SceneNote(history._scene_run,history._scene_seq,stamp,code)
        if name and scope and isinstance(error,Exception) and not related:
            try:
                token=object()
                error._maid_scene_token=token
                saved=(token,scope,stamp,history._scene_seq)
                # 只沿用已落盘且索引完整的首图。未写出的记录仍按原异常令牌处理。
                if (checked is not None and trace and trace["images"] and not trace["queued"]
                        and not (trace["broken"] or trace["closed"] or trace["lost"])):
                    saved+=(checked,)
                history._saved_error_frame=saved
            except (AttributeError,TypeError):
                pass
        # 现场和完整时间线始终保留。告诉用户当前还在补读、核对回执，还是确实发生了故障。
        if code in ("read","unstable","wrong_view","uid_blank","daily","coffee_quote","coffee_transition",
                    "battle","launcher_button"):
            label="识别补读"
        elif code in ("motion","nav_pointer","same_page","route","back","coffee_next","coffee_stall","launcher_input"):
            label="正在纠错"
        elif code in ("receipt","coffee_claim"):
            label="核对回执"
        else:
            label="报错现场"
        # 提示回调可能抛错，必须先把原图、文字、索引和异常关联全部登记完。
        warning=""
        if status and not getattr(history,"_scene_near_limit",False):
            history._scene_near_limit=True
            warning=" · "+status[0]
        log(label+" · "+kind+" · "+stamp+" · "+("原帧及日志已保存" if name else reason)+warning)
    except desktop.Stopped:
        raise
    except Exception:
        history._feedback_warning=True
        if not indexed:
            run_trace.put(history,"现场",{"原因":kind,"检查结果":"现场文件保存失败，未替换为其他画面"},ctx=ctx,now=when)
        try:
            log("本机现场记录未写完整，原错误已保留")
        except desktop.Stopped:
            raise
        except Exception:
            history._feedback_warning=True
    finally:
        # 断联可能发生在容量检查、隐私核验或编码后。仅追加内存时序，F9 和原停止异常优先。
        if (marks and code=="battle" and ctx is not None and sample is not None and stop.is_set()
                and session_guard.desk is not None and desktop.stop_event(ctx)=="entry_lost"
                and not getattr(stop,"_maid49_f9",False)
                and getattr(history,"_scene_slow_run",None) is not history._scene_run):
            end=time.monotonic()
            elapsed=round(1000*(end-marks[0][1]))
            if elapsed>=session_guard.MAX_GAP_MS:
                history._scene_slow_run=history._scene_run
                marks.append(("停止",end))
                spans="，".join(f"{label} {1000*(b-a):.0f}" for (label,a),(_,b) in zip(marks,marks[1:]))
                run_trace.put(history,"流程",{"原因":"分身战斗留证期间断联","序号":history._scene_seq,
                              "实际耗时毫秒":elapsed,"检查结果":"各段毫秒 "+spans},now=end)
