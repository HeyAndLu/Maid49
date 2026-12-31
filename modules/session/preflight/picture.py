"""分身新开后的画面可读性，以及用户明确发起的连续变化核实。两种核实都没有游戏输入权。"""
from dataclasses import dataclass
import time
from modules.control import desktop, safety
from modules.control.vision import position
from modules.recovery import incidents, retrying
from modules.background import desk_lease
from modules.session.preflight import game_launcher as official


class _Unverified(RuntimeError):
    """身份或遮号证据不满足。即使同时观测到平移也不得按位置变化重试。"""


def _relocate(reader,identity):
    """只读核图没有输入看护。原窗确实平移时重验原进程和已批准版本，不申请焦点。"""
    reader._check_stop()
    old=reader.game
    if (reader.writable or reader._watch is not None or not reader._picture_only
            or time.monotonic()>=reader.end or not desktop.gui.IsWindow(old.hwnd)
            or desktop.gui.IsIconic(old.hwnd) or desktop.gui.GetForegroundWindow()!=old.hwnd):
        return False
    # 只由 WindowMoved 分支进入。窗口移回原点仍须作废旧样本，身份复核中再次平移
    # 也只能在原截止内核实同一实例，不能把二次移动误当作文件冲突。
    for attempt in range(retrying.MAX_RETRIES+1):
        reader._check_stop()
        if time.monotonic()>=reader.end:
            return False
        latest=desktop.Game.inspect(old.hwnd)
        if (latest.pid,latest.hwnd,latest.size)!=(old.pid,old.hwnd,old.size):
            return False
        try:
            if latest==old:
                latest.verify()
                if desktop.game_pids()!={old.pid} or desktop.input_mismatch(latest):
                    raise _Unverified("分身原游戏不唯一或权限变化，未核实画面")
                if safety.Seal(latest,safety.load()).identity!=identity:
                    raise _Unverified("分身核图的原进程或文件已变化，未继续")
            else:
                latest=desktop.rebind_game(old,latest,reader.stop,reader.log,allow=True,deadline=reader.end)
            reader._check_stop()
            desk_lease.require_here(old.pid)
            if safety.client(latest,hash_file=False).identity!=identity:
                raise _Unverified("分身核图的原进程或文件已变化，未继续")
            latest.verify()
        except desktop.WindowMoved:
            delay=retrying.retry_delay(attempt+1)
            if delay is None or time.monotonic()+delay>=reader.end:
                raise
            official._wait_checked(reader.stop,delay)
            continue
        reader.game=latest
        reader.focus_epoch+=1
        reader._frame=None
        reader.last_frame=0.
        return time.monotonic()<reader.end
    return False


def _reader(game,stop,log,timeout):
    """核图前冻结文件身份和进程创建时刻。不得用平移后的另一进程建立初始凭据。"""
    reader=desktop.Controller(game,stop,log,writable=False,timeout=timeout)
    reader._picture_only=True
    reader._check_stop()
    expected=getattr(stop,"_maid49_window_identity",None) or getattr(stop,"_maid49_opened_identity",None)
    try:
        identity=safety.client(game,hash_file=False).identity
    except desktop.Stopped:
        raise
    except desktop.WindowMoved:
        # 外层已绑定原窗，刚在交接缝隙内平移也只能用原进程创建时间和文件身份补证。
        if expected is None or not _relocate(reader,expected):
            raise
        identity=expected
    if expected is not None and expected!=identity:
        raise _Unverified("分身核图前原窗口身份已变化")
    return reader,identity


def confirm_picture(game,stop,log):
    """仅在明确启动后检查同一前台客户区两次。既有后台窗口只核实归属，不抢焦点、不截其他程序。"""
    official._check(stop)
    reader,identity=_reader(game,stop,log,18)
    if desktop.gui.GetForegroundWindow()!=game.hwnd:
        # 只等系统把刚打开的游戏带到前台，焦点尚未交回时不取图、不抢焦点。
        log("新窗口尚未在前台，只等待系统交回原窗口。")
        for number in range(1,retrying.MAX_RETRIES+1):
            seconds=retrying.retry_delay(number)
            if seconds is None:
                return False
            official._wait_checked(stop,seconds)
            try:
                reader.check(False)
            except desktop.Stopped:
                raise
            except desktop.WindowMoved:
                if not _relocate(reader,identity):
                    raise
            if desktop.gui.GetForegroundWindow()==game.hwnd:
                break
        else:
            return False
    with desktop.exclusive():
        # 只读控制器不抢焦点。失焦作废当前样本，按 F9、权限或原窗口身份变化仍立即交回。
        # 前台交回的等待不挤占原画面核验时间，之后的平移不延长期限。
        reader.end=time.monotonic()+18
        from modules.control.vision import vision
        start=time.monotonic()
        deadline=min(reader.end,start+17)
        misses=0
        previous=None
        full=False
        # 同控制器只读遮罩共用一个扩区基准，不能由核图端另记一份遮号边界。
        left,top,right,bottom=position.UID_MASK
        # 两个实测局部仅用于快读，保留原有角点遮挡检查。局部偏暗时以遮号全帧核实。
        boxes=tuple(position.expand(box) for box in ((768,432,1152,648),(1344,702,1728,918)))
        while time.monotonic()<deadline:
            official._check(stop)
            try:
                reader.check()
                stamp=(reader.game,reader.focus_epoch)
                if (reader.game.pid,reader.game.hwnd,reader.game.size)!=(game.pid,game.hwnd,game.size):
                    raise _Unverified("只读核实期间原窗口身份变化，未继续")
                if reader.focus_pending.is_set() or reader._cover() is not None:
                    raise desktop.Obscured("原游戏窗口尚未完整可见")
                # 上一轮已用整帧通过或局部补读用尽，直接查原窗新整帧，不再抓两个无关局部。
                quick=not full and misses<=retrying.MAX_RETRIES
                visible=quick and any(reader._strip(box,(box[2]-box[0],box[3]-box[1]))[::8,::8].std()>=3
                                      for box in boxes)
                # 一旦进入整帧补证，就要连续两次拿到同窗同焦点的真实遮罩帧。
                # _pixels 复核前台、遮挡与暗场。仅判断内容可读，不要求动画前后像素相同。
                if previous is not None or not visible:
                    frame=reader._pixels()
                    reader.check()
                    official._check(stop)
                    if frame.shape!=(1080,1920,3) or frame[top:bottom,left:right].any():
                        raise _Unverified("游戏客户区规格或身份遮罩未核实")
                    if safety.client(reader.game,hash_file=False).identity!=identity:
                        raise _Unverified("完整画面不再属于原窗口，未继续")
                    if (stamp!=(reader.game,reader.focus_epoch)
                            or reader.focus_pending.is_set() or reader._cover() is not None):
                        raise desktop.Obscured("原窗口画面已变化，重新核实")
                    # 复用采集器对这一张遮号原帧的判定，保留实际窗口、焦点与遮罩的独立核验。
                    dark=incidents.picture_error(reader,frame)
                    if dark is None:
                        if previous==stamp and (full or visible):
                            reader.check()
                            official._check(stop)
                            if (stamp!=(reader.game,reader.focus_epoch)
                                    or reader.focus_pending.is_set() or reader._cover() is not None):
                                raise desktop.Obscured("完整画面核实结束前窗口变化")
                            return time.monotonic()<deadline
                        previous=stamp
                        full=True
                    else:
                        # 原图只属于子端只读观察，不建立可写游戏会话，也不借用主桌面的历史。
                        if not misses:
                            incidents.channel_error(dark,log,stage="picture")
                        previous=None
                        full=False
                else:
                    previous=stamp
                    full=False
            except (desktop.FocusLost,desktop.Obscured) as error:
                reader._check_stop()
                if not misses:
                    incidents.channel_error(error,log,stage="picture")
                previous=None
                full=False
            except desktop.Stopped:
                raise
            except desktop.WindowMoved:
                if not _relocate(reader,identity):
                    raise
                previous=None
                full=False
                continue
            except RuntimeError as error:
                if not vision.dark_frame(error):
                    raise
                if not misses:
                    incidents.channel_error(error,log,stage="picture")
                previous=None
                full=False
            if previous is not None:
                official._wait_checked(stop,.30)  # 正常相邻帧，第二帧仍必须实读完整遮罩画面。
                continue
            # 只读检查没有任务图集，只写脱敏状态。失焦仍由专用外层看护等待前台恢复。
            if misses==0:
                log("原窗口画面尚未读清，开始按轮核对")
            misses+=1
            delay=retrying.retry_delay(misses)
            if delay is None:
                # 分身仍可能在绘制。只用原核图剩余时间等新整帧，失焦时不取图、不抢前台。
                left=deadline-time.monotonic()
                if left<=0:
                    break
                official._wait_checked(stop,min(1.,left))
                continue
            due=time.monotonic()+delay
            if due>=deadline:
                break
            try:
                if not retrying.wait_retry(reader,misses,deadline=deadline,report=False):
                    break
            except (desktop.FocusLost,desktop.Obscured):
                reader._check_stop()
                # 失焦使控制器无法等待，沿用停止事件把本轮尚余的等待补足。
                remaining=due-time.monotonic()
                if remaining>0:
                    official._wait_checked(stop,remaining)
            except desktop.Stopped:
                raise
            except desktop.WindowMoved:
                if not _relocate(reader,identity):
                    raise
    raise RuntimeError("已找到分身游戏窗口，但未读到可用画面。请检查黑屏、遮挡或远程会话兼容性")


# 首帧作比较基准，再以 0.9 秒为间隔复查十二次。两端进度与报告共用同一份分母。
SAMPLE_COUNT=13
_MIN_READABLE=11


@dataclass(frozen=True)
class MotionResult:
    """分身本地的实际采样计数。调用方按字段核验，跨进程只展示文案和已核实的结论。"""
    readable:int
    changed:int
    seconds:int

    @property
    def verified(self)->bool:
        """原连续观察判据。首组只作基准，不计变化。"""
        return self.readable>=_MIN_READABLE and self.changed>=8

    @property
    def text(self)->str:
        """展示文案可以调整，不参与成功判定。"""
        if self.verified:
            hint="观察到持续变化"
        elif self.readable>=_MIN_READABLE:
            hint="画面可读，当前变化较少。静态菜单也会这样，可在游戏活动时再核实"
        else:
            hint="可读组数不足，请检查分身内的游戏窗口"
        return (f"1920×1080 · {self.seconds} 秒，{self.readable}/{SAMPLE_COUNT} 组可读，"
                f"{self.changed}/{SAMPLE_COUNT-1} 次画面变化。{hint}。")


def sample_title(index):
    """按当前正在检查的组号生成两端共用的短标题。组号不代表该组画面已读到。"""
    return f"正在核实游戏画面 · 第 {index} / {SAMPLE_COUNT} 组"


def _motion_samples(reader,boxes):
    """每个区域只取一张扩区图，按原采样密度比较重叠的小块，边缘动效不会被额外背景稀释。"""
    for box in boxes:
        l,t,r,b=position.expand(box)
        w=round(96*(r-l)/(box[2]-box[0]))
        h=round(54*(b-t)/(box[3]-box[1]))
        band=reader._strip((l,t,r,b),(w,h))[:,:,:3].astype("int16")
        # 同帧原中心与左右、上下端点的九块互相重叠。前后帧按同一位置成对比较。
        for y in (0,(h-54)//2,h-54):
            for x in (0,(w-96)//2,w-96):
                yield band[y:y+54,x:x+96]


def motion(game,stop,log,*,sampled)->MotionResult:
    """按明确请求比较同一游戏的两处局部画面。回调只报告组号，返回可读和变化计数，始终不留图。"""
    # 中部与右侧分别覆盖场景和环境动画，避开底部账号区与窗口边框。只保留上一帧的缩小副本。
    boxes=((600,340,1120,640),(1250,530,1700,830))
    previous=None
    changed=readable=0
    def missed(index,error=None):
        """零星缺组仍属正常观察。首次确定剩余全读到也不够时报告，不补采或传出局部图。"""
        nonlocal previous
        previous=None
        if index+1-readable==SAMPLE_COUNT-_MIN_READABLE+1 and not stop.is_set():
            incidents.channel_error(error or RuntimeError("连续核图可读组数不足"),log,stage="picture")

    start=time.monotonic()
    log("正在比较分身内的局部画面。可继续使用主桌面，查看分身也不会中断任务。")
    with desktop.exclusive():
        reader,identity=_reader(game,stop,log,20)
        # 13 组样本间约 0.9 秒，粗测连续变化而非实时帧率。每小段都重新核实停止和同一窗口。
        for index in range(SAMPLE_COUNT):
            due=start+index*.9
            while time.monotonic()<due:
                try:
                    reader.check(False)
                except desktop.Stopped:
                    raise
                except desktop.WindowMoved:
                    if not _relocate(reader,identity):
                        raise
                    previous=None
                stop.wait(min(.05,max(0,due-time.monotonic())))
            # 到了本组的真实采样时间才更新进度。当前帧即使被遮挡，也只在报告中计作不可读。
            reader._check_stop()
            sampled(index+1)
            reader._check_stop()
            if time.monotonic()>=due+.9:
                # 平移核实占用了本组的采样窗口，不能事后密集抓图补足连续变化次数。
                missed(index)
                continue
            try:
                reader.check()
                desk_lease.require_here(game.pid)
                sample=tuple(_motion_samples(reader,boxes))
                reader.check()
                if safety.client(reader.game,hash_file=False).identity!=identity:
                    raise _Unverified("分身采样期间原进程或文件已变化")
                reader.check()
                if time.monotonic()>=due+.9:
                    # 取两块图或核身份时已错过本组，不能和紧随其后的下一组拼成两次采样。
                    missed(index)
                    continue
            except (desktop.FocusLost,desktop.Obscured) as error:
                # 采样中短暂失焦不计作可读，也不把窗口回来后的第一张与切换前一张相比较。
                reader._check_stop()
                missed(index,error)
                continue
            except desktop.Stopped:
                raise
            except desktop.WindowMoved as error:
                if not _relocate(reader,identity):
                    raise
                # 本组中途移动时两块都不可用，不能跨位置比较或补计缺席的组。
                missed(index,error)
                continue
            # 至少一处有可分辨纹理；多于 1% 的像素变化超过 8 级才计入，避免单像素噪声。
            if any(float(part.std())>=3 for part in sample):
                readable+=1
                if previous is not None and any(float((abs(a-b).max(axis=2)>8).mean())>.01
                                                for a,b in zip(sample,previous)):
                    changed+=1
                previous=sample
            else:
                missed(index)
        reader._check_stop()
    official._check(stop)
    return MotionResult(readable,changed,round(time.monotonic()-start))
