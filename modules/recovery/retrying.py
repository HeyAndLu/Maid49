"""跨玩法的限次观察、相邻帧核实和渐进等待。只读取新画面，不代表允许重发按键。"""
import time
from modules.recovery import clicks, incidents, run_trace
from modules.control.vision.vision import dark_frame, same_feature, TimedOverlay

class LoadingWindow:
    """已发送切换动作后用读盘画面区分加载与缺项。只调节观察截止，不授予按键或重打。"""

    def __init__(self,ctx,title,*,seconds=36):
        self.ctx=ctx
        self.title=title
        self.seconds=seconds
        now=time.monotonic()
        self.deadline=min(ctx.end,now+seconds)
        self.limit=min(ctx.end,now+120)
        self.next_probe=now
        self.since=None
        self.announced=0.

    def reading(self,frame):
        """同一张图只看加载标题或右下角进度。每次观察都响应急停，总截止不随动画重置。"""
        from modules.control.vision import vision
        now=time.monotonic()
        if frame is None or now<self.next_probe or now>=self.deadline:
            return False
        self.next_probe=now+.45
        if not vision.loading_card(frame,self.title):
            return False
        self.ctx.check()
        if (frame is not self.ctx._frame or self.ctx.frame_epoch!=self.ctx.focus_epoch
                or self.ctx.focus_pending.is_set()):
            return False
        # 已确认读盘时，下一轮短间隔观察也要识别进度，避免同一过场又扫整页。
        self.next_probe=now+.18
        if self.since is None:
            self.since=now
        self.deadline=min(self.limit,max(self.deadline,now+self.seconds))
        if now>=self.announced:
            next_step="返回关卡" if self.title=="重归白银城" else "进入战斗"
            self.ctx.log(f"正在加载 · 已等 {int(now-self.since)} 秒，等待{next_step}")
            self.announced=now+10.
        return True


def _observer(ctx):
    """轮查代理仍自行取图和控制输入。公共观察只借用源控制器的预算、看护与证据登记。"""
    if "_source" in vars(ctx):
        from modules.session.navigation import panels
        return panels._evidence_controller(ctx)
    return ctx


def observe(ctx):
    """原阶段仅取一帧，不插入教学、剧情或月卡动作。暗场返回空，供外层中断连续计数而不重复操作。"""
    try:
        return ctx._fresh_frame(observe_only=True)
    except RuntimeError as error:
        if not dark_frame(error):
            raise
        return None


def region_settled(box,*,first=None,ready=None):
    """只在刚切页或短暂失去战斗标识时观察局部运动，不能代替页面、目标或输入的判断。"""
    import cv2
    from modules.control.vision import position
    left,top,right,bottom=position.expand(box)
    def outline(frame):
        return cv2.cvtColor(frame[top:bottom:4,left:right:4],cv2.COLOR_BGR2GRAY)

    previous=outline(first) if first is not None else None
    def shown(frame):
        nonlocal previous
        current=outline(frame)
        before,previous=previous,current
        if before is None or before.shape!=current.shape:
            return False
        # 进度栏实测描边和红点有轻微闪动。只看亮度变化超过 24 的像素占比，不要求画面完全相同。
        return (cv2.absdiff(before,current)>24).mean()<.025 and (ready is None or bool(ready(frame)))
    return shown


def after_fade(ctx,*,seconds=1.65,ready=None):
    """搭档等切页偶有全黑底加鼠标。短暂等可读内容，超时仍由原步骤判读和纠错。"""
    end=min(ctx.end,time.monotonic()+seconds)
    while True:
        frame=observe(ctx)
        # 稀疏取样只跳过接近全零的过渡，灰暗背景和正常低亮页面直接交还。
        if time.monotonic()>=end:
            return frame
        if frame is not None and frame[::8,::8].any(axis=2).mean()>=.02:
            if ready is None or ready(frame):
                return frame
        ctx.wait(.09)


def _evaluate(ctx,frame,judge,value):
    """只读判定出错也走原步骤重读。调用者的观察轮次、回执与输入权限均不重置。"""
    try:
        return judge(value)
    except Exception as error:
        from modules.recovery import supervisor
        owner=_observer(ctx)
        stopped=incidents.stopping(error)
        if stopped is not None:
            raise stopped
        incidents.signal(owner,"read" if isinstance(error,TimedOverlay) else "exception",frame=frame,error=error)
        if not supervisor.can_observe(owner,error):
            raise
        return _UNREADABLE


_UNREADABLE=object()


# 玩家指定首个重试立即进行，之后每轮多等一秒。五次重试共等待 0+1+2+3+4 秒，不含识别用时。
# 一次完整判定中的双帧比对、定时战斗和持键观察继续沿用各自的采样间隔，不能按秒延迟松键。
MAX_RETRIES=5

def readable_capture(ctx,capture):
    """观察时的单帧暗场按公共节奏重取。临按、持键或改变输入后绝不带着旧许可等待。"""
    from modules.control import desktop
    start=time.monotonic()
    epoch,delivered,phase=ctx.focus_epoch,ctx.delivered,ctx.phase
    for number in range(MAX_RETRIES+1):
        try:
            fresh=capture()
        except RuntimeError as error:
            if isinstance(error,(desktop.Stopped,desktop.FocusChange,desktop.InputPending)) or not dark_frame(error):
                raise
            if not number:
                incidents.signal(ctx,'read',error=error,attempt=1,limit=MAX_RETRIES)
                ctx.log('暂未取得可读画面 · 已交公共纠错，立即重取原窗，不重复输入')
            if (ctx.stop.is_set() or ctx._committing or ctx._watch.held.active or ctx.focus_pending.is_set()
                    or (epoch,delivered,phase)!=(ctx.focus_epoch,ctx.delivered,ctx.phase)
                    or not wait_retry(ctx,number+1,deadline=min(ctx.end,start+30),report=False)):
                raise
            continue
        if number:
            ctx.log(f'原窗画面恢复 · 补读 {number} 次 · 重新识别当前目标')
        return fresh


def retry_delay(number):
    """读取失败的下一轮间隔秒数。后台和界面用返回值安排定时检查，不阻塞消息泵。"""
    return number-1 if type(number) is int and 1<=number<=MAX_RETRIES else None


def wait_retry(ctx,number,*,deadline=None,report=True,frame=None):
    """为第 number 次重试等待，不执行动作。超出次数或给定阶段截止时间返回假，急停和任务时限照常上抛。"""
    ctx.check()
    observer=_observer(ctx)
    budget=getattr(observer,"_read_budget",None)
    if budget is not None:
        # 临按被退回后，外层定位和内层证据重建合用同一笔五轮额度，不能在子函数中回到第 1 轮。
        if retry_delay(number) is None:
            return False
        number=budget[0]+1
    seconds=retry_delay(number)
    if seconds is None:
        return False
    if report and number==1:
        incidents.signal(observer,"read",frame=frame,attempt=number,limit=MAX_RETRIES)
    if deadline is not None and time.monotonic()+seconds>=deadline:
        return False
    if budget is not None:
        budget[0]=number
    run_trace.event(observer,"等待重读",{"序号":number,"间隔秒":seconds,"重试上限":MAX_RETRIES},origin=True)
    if not seconds and (report or getattr(ctx,"phase",None) in ("coffee_play","coffee_end","coffee_recover")):
        ctx.log("重试等待 · 第 1 次，立即取新画面核对，未重复点击")
    if seconds:
        # 控制器会在等待中持续检查停止、原窗口和前台。无论是否需要等待，返回后都要重新取证。
        ctx.log(f"重试等待 · 第 {number} 次，等 {seconds} 秒后重读")
        ctx.wait(seconds)
    else:
        # 正延时由 Controller.wait 在离开前做完整检查，零延时也必须核实急停。
        ctx.check()
    return deadline is None or time.monotonic()<deadline


def can_relocate_unsent(ctx,game,epoch,before):
    """仅允许已证实未发的调用者从原窗重新定位。这里不继承旧图、坐标、报价或已发回执。"""
    ctx.check()
    watch=ctx._watch
    if (ctx.stop.is_set() or ctx.focus_pending.is_set() or ctx._shift_start is not None
            or ctx.game is not ctx._guard_game or not watch.armed.is_set() or ctx._committing
            or watch.held.active or watch.held.channel_failed or watch.release_error is not None
            or ctx.delivered!=before or clicks.delivery_unknown(ctx)):
        return False
    # 普通切回不在平移链里。原窗口对象未换时只允许重新判页，平移仍按原连续性证据。
    return ctx.game is game or ctx.same_read_scope(game,epoch)


def relocation_scope(ctx):
    """只比较本轮内存标识。转镜不增加 delivered，不能把换视角、换任务或换单后的图交给旧动作。"""
    state=vars(ctx)
    session=state.get("energy_session")
    return (ctx.task_id,ctx.phase,ctx.delivered,ctx.actions,state.get("camera_segments",0),
            id(state.get("_last_click")),state.get("_menu_owner"),state.get("cycle_owner"),
            id(session),getattr(session,"key",None),id(state.get("ledger")),id(state.get("journal")))


def relocate(ctx,channel,scope,inspect,*,receipt_only=False):
    """用原步骤的只读检查器核实后继。送达未知时仅允许查最终回执，绝不执行原动作。"""
    from modules.control import desktop
    reader=ctx
    ctx=_observer(ctx)
    state=vars(ctx)
    ctx._check_stop()
    watch=state.get('_watch')
    def readable():
        if (ctx._committing or ctx.focus_pending.is_set() or time.monotonic()>=ctx.end
                or not receipt_only and clicks.delivery_unknown(ctx) or state.get('_watch') is not watch):
            return False
        if watch is None:
            return not ctx.writable
        return (watch.ctx is ctx and watch.armed.is_set() and watch.held is not None
                and not watch._busy() and not watch.held.channel_failed and watch.release_error is None)
    if not readable():
        return None
    ctx.check()
    game,epoch,history=ctx.game,ctx.focus_epoch,ctx.run_record
    before=relocation_scope(ctx)
    def current():
        ctx._check_stop()
        return (ctx.game is game and ctx.focus_epoch==epoch and ctx.run_record is history
                and before==relocation_scope(ctx) and readable())
    attempts=state.setdefault('_relocated_steps',{})
    if (channel in attempts and attempts[channel]==scope) or not current():
        return None
    attempts[channel]=scope
    fresh=None
    previous=state.get('_frame')
    prior_judgment=state.get('hotel_judgment_frame')
    try:
        if watch is not None:
            watch.discard()
        # 日志只用固定入口，不能写入业务令牌、房号或识别原文。
        label=channel if channel in ('旅馆','普通切页','逐层返回','任务后继') else '当前步骤'
        ctx.log(label+' · 局部补读未推进，改从当前页面重新定位，保留所有已发动作')
        run_trace.event(ctx,'识别恢复',{'识别分组':label,'检查结果':'换依据重新定位'},origin=True)
        if not current():
            return None
        # 旅馆原控制器还维护转镜、步行和本房观察图。普通控制器的 diagnostic_frame 属于
        # 独立诊断器，没有本轮原图和回执绑定，因此只从本轮只读路径取图。
        hotel=bool(state.get('hotel_bound') and ctx.task_id=='hotel')
        fresh=ctx.diagnostic_frame() if hotel else reader._fresh_frame(observe_only=True)
        def latest():
            return (fresh is not None and current() and
                    (fresh is state.get('hotel_last_frame') if hotel else
                     fresh is ctx._frame and ctx.frame_epoch==epoch))
        if not latest():
            return None
        evidence=inspect(fresh)
        ctx.check()
        if not latest() or evidence is None or evidence is False:
            return None
        run_trace.event(ctx,'识别恢复',{'识别分组':label,'检查结果':'已定位后继，交回原步骤核实'},origin=True)
        return evidence,fresh,epoch
    except Exception as error:
        stopped=incidents.stopping(error)
        if stopped is not None:
            raise stopped
        ctx._check_stop()
        if isinstance(error,(desktop.FocusChange,desktop.InputPending)):
            raise
        transient=isinstance(error,TimedOverlay) or dark_frame(error)
        source=fresh if fresh is not None else incidents.capture_source(ctx,previous,error)
        if source is desktop._NO_CAPTURE and state.get('hotel_bound') and ctx.task_id=='hotel':
            # 旅馆诊断可能在 _pixels 成功后、交回观察图之前中断。只认本次实际更新过的判定图。
            judgment=state.get('hotel_judgment_frame')
            if judgment is not None and judgment is not prior_judgment:
                source=judgment
        incidents.signal(ctx,'read' if transient else 'exception',frame=source,error=error)
        if not transient:
            raise
        return None


def read_rounds(ctx,*,deadline=None,frame=None,report=True):
    """初读确认失败后逐轮等待，产出 1 至 5。调用方每轮只重新采集，命中立刻返回。

    适用于不带输入的单步读屏。原窗平移后只允许取新帧，不得拼接两次识别或沿用输入凭据。
    """
    ctx.check()
    scope=(ctx.game,ctx.phase,ctx.focus_epoch,ctx.delivered)
    def bound():
        # 前后两次只比较原作用域，停止、时限和窗口由 wait_retry 及控制器统一检查。
        if (ctx.focus_pending.is_set() or scope[1]!=ctx.phase or scope[3]!=ctx.delivered
                or (scope[0] is not ctx.game or scope[2]!=ctx.focus_epoch) and not ctx.same_read_scope(scope[0],scope[2])):
            raise FrameChanged("补读时窗口、步骤或已发送操作改变，原证据已失效")
    for number in range(1,MAX_RETRIES+1):
        bound()
        if not wait_retry(ctx,number,deadline=deadline,report=report,frame=frame if number==1 else None):
            return
        bound()
        yield number


def static_window(ctx,deadline=None):
    """普通页识别与返回共用看护的观察时限。不得延长任务、已给定的截止点或临按凭据。"""
    from modules.control import screen_guard
    end=min(ctx.end,time.monotonic()+screen_guard.STATIC_NAVIGATION)
    return end if deadline is None else min(end,deadline)


def observations(ctx,count,until):
    """常规次数后，仅在本段静态观察剩余时间内等新帧。短帧对、持键和临按重建不增加轮次。"""
    yield from range(count)
    ctx=_observer(ctx)
    while until is not None and time.monotonic()<until:
        watch=vars(ctx).get("_watch")
        if (vars(ctx).get("_read_budget") is not None or ctx._committing
                or getattr(getattr(watch,"held",None),"active",False)):
            return
        ctx.check()
        left=until-time.monotonic()
        if left<=0:
            return
        run_trace.event(ctx,"等待重读",{"剩余毫秒":int(left*1000),"序号":count},origin=True)
        ctx.wait(min(1.,left))
        if time.monotonic()>=until:
            return
        yield count
        count+=1


def samples(ctx,*,attempts=MAX_RETRIES+1,pause=None,initial=None,notify_after=1,observe_only=False,deadline=None,
            static=None):
    """显式短采样按要求次数。普通导航在五轮之后只观察新帧，不重新发出动作。"""
    if (type(attempts) is not int or not 1<=attempts<=MAX_RETRIES+1
            or pause is not None and not 0<=pause<=.3):
        raise ValueError("识别观察次数或等待超出范围")
    from modules.control.vision import vision
    if static is None:
        static=ctx.phase in vision.NAVIGATION and ctx.phase!="book_exit"
    until=None
    observer=_observer(ctx)
    if static and observe_only and attempts==MAX_RETRIES+1 and pause is None and vars(observer).get("_read_budget") is None:
        deadline=until=static_window(ctx,deadline)
    phase,sent=ctx.phase,ctx.delivered
    frame=None
    for index in observations(ctx,attempts,until):
        ctx.check()
        if deadline is not None and time.monotonic()>=deadline:
            return
        if index==notify_after and index:
            # 代理的首个未命中由 panels._navigation_samples 直接交给源控制器。
            if ctx is observer or index!=1:
                incidents.signal(observer,"read",frame=frame,attempt=index,limit=attempts-1)
            ctx.log("画面尚未稳定，正在重新识别，未重复操作")
        if 0<index<attempts and pause is None:
            if not wait_retry(ctx,index,deadline=deadline,report=False):
                return
        elif 0<index<attempts:
            if deadline is not None and time.monotonic()+pause>=deadline:
                return
            ctx.wait(pause)
        if until is not None and (ctx.phase!=phase or ctx.delivered!=sent):
            raise FrameChanged("普通页观察期间原步骤或输入已变，不再取用旧目标")
        try:
            # 平移、重新取图或输入作废了调用者的旧图。只能就地换新帧，不能把旧图算成新观察。
            seed=not index and initial is not None and initial is ctx._frame and ctx.frame_epoch==ctx.focus_epoch
            frame=initial if seed and not ctx.focus_pending.is_set() else (
                ctx._fresh_frame(observe_only=True) if observe_only else ctx.frame())
        except RuntimeError as error:
            if not dark_frame(error):
                raise
            if observe_only or not index:
                incidents.signal(observer,"read",error=error,attempt=index+1)
            frame=None
        ctx.check()
        if until is not None and (ctx.phase!=phase or ctx.delivered!=sent):
            raise FrameChanged("取图期间原步骤或输入已变，不再观察旧目标")
        if deadline is not None and time.monotonic()>=deadline:
            return
        if frame is not None and (frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch
                                  or ctx.focus_pending.is_set()):
            frame=None
        yield frame


def pairs(ctx,*,initial=None,pause=.10,deadline=None):
    """成组读取相邻双帧。空值分开不同组，单帧跨焦点、跨阶段或跨动作不可拼成成功。"""
    game,first_epoch,phase,sent=ctx.game,ctx.focus_epoch,ctx.phase,ctx.delivered
    for number in range(MAX_RETRIES+1):
        if number:
            yield None
            if not wait_retry(ctx,number,deadline=deadline):
                return
        epoch=ctx.focus_epoch
        first=None
        for frame in samples(ctx,attempts=2,pause=pause,initial=None if number else initial,
                             notify_after=2,observe_only=True,deadline=deadline):
            if (ctx.phase!=phase or ctx.delivered!=sent or
                    (ctx.game is not game or ctx.focus_epoch!=first_epoch) and not ctx.same_read_scope(game,first_epoch)):
                raise FrameChanged("双帧核实期间原步骤已变化")
            if (frame is None or frame is not ctx._frame or ctx.frame_epoch!=epoch
                    or ctx.focus_epoch!=epoch or ctx.focus_pending.is_set()):
                break
            if frame is first:
                incidents.signal(ctx,"unstable",frame=frame)
                break
            first=frame
            yield frame


def steady_value(ctx,read,*,initial=None,pause=.10,settled=None,static_until=None):
    """默认核实相邻帧。仅显式指定的静态页面可单帧交回，不授予输入、账号或费用许可。"""
    # 组内短间隔确认，整组失败后才按秒退避。任一帧缺失或切窗都作废这一组，不跨轮拼接。
    game,first_epoch,phase,sent=ctx.game,ctx.focus_epoch,ctx.phase,ctx.delivered
    for number in observations(ctx,MAX_RETRIES+1,static_until):
        if 0<number<=MAX_RETRIES and not wait_retry(ctx,number,deadline=static_until):
            break
        previous=None
        first=None
        epoch=ctx.focus_epoch
        for frame in samples(ctx,attempts=2,pause=pause,initial=initial if not number else None,
                             notify_after=2,observe_only=True,deadline=static_until):
            if (ctx.phase!=phase or ctx.delivered!=sent or
                    (ctx.game is not game or ctx.focus_epoch!=first_epoch) and not ctx.same_read_scope(game,first_epoch)):
                raise FrameChanged("相邻帧观察期间原窗口或步骤已经变化")
            if (frame is None or frame is not ctx._frame or ctx.frame_epoch!=epoch
                    or ctx.focus_epoch!=epoch or ctx.focus_pending.is_set()):
                break
            if frame is first:
                incidents.signal(ctx,"unstable",frame=frame)
                break
            first=frame
            value=_evaluate(ctx,frame,read,frame)
            if value is _UNREADABLE:
                break
            ctx.check()
            # 已在本段时限内取得的证据先判实际后继。总时限由 check 执行，下一帧仍受原截止点约束。
            if ctx.phase!=phase or ctx.delivered!=sent:
                raise FrameChanged("复核读数时原步骤已经变化，未沿用旧值")
            if (value is None or ctx.focus_epoch!=epoch or frame is not ctx._frame
                    or ctx.focus_pending.is_set()):
                incidents.signal(ctx,"read",frame=frame)
                break
            if settled is not None:
                done=_evaluate(ctx,frame,settled,value)
                if done is _UNREADABLE:
                    break
                ctx.check()
                if ctx.phase!=phase or ctx.delivered!=sent:
                    raise FrameChanged("终页判断期间原步骤已经变化，未沿用旧值")
                if (frame is not ctx._frame or ctx.focus_epoch!=epoch or ctx.frame_epoch!=epoch
                        or ctx.focus_pending.is_set()):
                    break
                if done:
                    return value
            if previous is not None:
                if previous==value:
                    return value
                incidents.signal(ctx,"unstable",frame=frame)
            previous=value
    return None


def require_view(ctx,accept,title,*,initial=None,attempts=MAX_RETRIES+1,pause=None,static_until=None):
    """对已经选定的步骤做有限次只读复核。accept 只认同帧目标，返回命中帧，不代发动作。"""
    game,phase,epoch,delivered=ctx.game,ctx.phase,ctx.focus_epoch,ctx.delivered
    observer=_observer(ctx)
    if static_until is None and attempts==MAX_RETRIES+1 and pause is None and vars(observer).get("_read_budget") is None:
        from modules.control.vision import vision
        if phase in vision.NAVIGATION and phase!="book_exit":
            static_until=static_window(ctx)
    count=0
    for frame in samples(ctx,attempts=attempts,pause=pause,initial=initial,notify_after=0,observe_only=True,
                         deadline=static_until,static=True if static_until is not None else None):
        count+=1
        if phase!=ctx.phase or delivered!=ctx.delivered or ctx.focus_pending.is_set():
            raise FrameChanged(title+"期间窗口或步骤变化，未复用旧画面")
        if game is not ctx.game or epoch!=ctx.focus_epoch:
            if not ctx.same_read_scope(game,epoch):
                raise FrameChanged(title+"期间原窗口失效，未复用旧画面")
            game,epoch=ctx.game,ctx.focus_epoch
        if frame is None or frame is not ctx._frame or ctx.frame_epoch!=epoch:
            incidents.signal(observer,"read",frame=frame,attempt=count)
            continue
        accepted=_evaluate(ctx,frame,accept,frame)
        if accepted is _UNREADABLE:
            accepted=False
        elif not accepted:
            incidents.signal(observer,"wrong_view",frame=frame,attempt=count)
        # 回调未命中或处于过场时也先检查，不能等到下一轮已在新步骤取了图才发现原证据作废。
        ctx.check()
        if phase!=ctx.phase or delivered!=ctx.delivered:
            raise FrameChanged(title+"期间步骤或输入变化，未继续观察原目标")
        if (accepted and ctx.game is game and ctx.focus_epoch==epoch==ctx.frame_epoch
                and frame is ctx._frame and not ctx.focus_pending.is_set()):
            return frame
        if static_until is not None and time.monotonic()>=static_until:
            break
    raise FrameChanged(f"{title} · 已观察 {count} 次仍未核实同一目标，未重复操作")


class FrameChanged(RuntimeError):
    """两帧按钮不同且尚未输入。仅允许无消耗的导航调用方重新识别整页。"""


def unchanged(ctx,frame,button,*,accept=None,progressive=False):
    """只确认同一按钮。普通独立步骤按秒补读，外层已有观察循环或要求相邻帧时只取一组短帧。"""
    from modules.control.vision import position
    x,y=int(button.x),int(button.y)
    # 优先使用实测文字边界。无文字框时才沿用原图标周围的纹理探针，不把探针当点击区。
    box=getattr(button,"bounds",None)
    if not box or not (0<=box[0]<=x<box[2]<=position.WIDTH and 0<=box[1]<=y<box[3]<=position.HEIGHT):
        box=(max(0,x-72),max(0,y-24),min(position.WIDTH,x+73),min(position.HEIGHT,y+25))
    left,top,right,bottom=box
    game,epoch=ctx.game,ctx.focus_epoch
    def same(fresh):
        """原框快读失败才按本轮全局范围查同一图案。位置改变时必须交回业务重算按钮和落点。"""
        if game is not ctx.game or epoch!=ctx.focus_epoch:
            incidents.signal(ctx,"unstable",frame=fresh)
            raise FrameChanged("原窗口位置已变，重新定位当前控件")
        # 教学会按当前商品、格位、单价、实物和目标内落点整组复核，不再用旧背景否定新证据。
        # 只有画面相似度的调用仍须匹配原图案。位置变化只通知业务，不返回猜测坐标。
        if accept is not None:
            if accept(fresh):
                return True
        hit=position.find_template(fresh,box,frame[top:bottom,left:right])
        if hit is not None:
            dx=hit[0]-(left+right)//2
            dy=hit[1]-(top+bottom)//2
            if dx or dy:
                incidents.signal(ctx,"unstable",frame=fresh,first_x=x,first_y=y,next_x=x+dx,next_y=y+dy,
                                 offset_x=dx,offset_y=dy,match_pct=round(hit[2]*100))
                run_trace.observation(ctx,first_x=x,first_y=y,next_x=x+dx,next_y=y+dy,
                                      offset_x=dx,offset_y=dy,match_pct=round(hit[2]*100))
                raise FrameChanged("控件已移动，交回原步骤核实实际位置，未点击旧点")
        # 即使相邻格在旧位置留下相似背景，也不能跳过实际定位或覆盖业务的否决。
        return bool(accept is None and hit is not None and same_feature(frame,fresh,box,.48))
    if progressive:
        return require_view(ctx,same,"原位置的同一按钮")
    return require_view(ctx,same,"原位置的同一按钮",attempts=3,pause=.06)


class PageTurn:
    """只核实无副作用的入口是否还有一次重新定位机会。绝不保存或调用点击函数。"""
    ALLOWED=frozenset(("agenda","coffee_card","vine_card","affairs","activity_hub"))

    def __init__(self,ctx):
        self.start=(ctx.game,ctx.focus_epoch,ctx.task_id,ctx.delivered)
        self.phase=None
        self.used=False

    def sent(self,ctx):
        """输入回执唯一且来自本次操作，才可设置回读状态。"""
        ctx.check()
        if (self.phase is not None or ctx.phase not in self.ALLOWED or ctx.focus_pending.is_set()
                or (ctx.task_id,ctx.delivered-1)!=self.start[2:]
                or not ctx.same_read_scope(*self.start[:2])):
            raise RuntimeError("未确认原窗口唯一一次普通翻页，未补点")
        # 移位时先核发出动作和原页结果；不能为移位前已经发出的点击重新生成补点许可。
        self.phase=ctx.phase

    def allow_repeat(self,ctx,frame):
        """业务先用已知标题和原控件核实仍在原页，补点前必须再次走正常输入保护。"""
        ctx.check()
        state=vars(ctx)
        if (self.used or self.phase not in self.ALLOWED or self.phase!=ctx.phase
                or frame is None or ctx.focus_pending.is_set() or not ctx.writable
                or (ctx.game,ctx.focus_epoch,ctx.task_id,ctx.delivered-1)!=self.start
                or any(state.get(k) is not None for k in ("_monthly","_payment","cost_token","coffee_ticket",
                                                           "_reward_quote","_coffee_choice","_vine_submit"))):
            return False
        # 当前原单和运行记录由 retry_once 在同一送达回执下统一复核。
        self.used=True
        return clicks.retry_once(ctx,frame,kind="open",same_page=True,same_target=True,unchanged=True)


class NextPage(PageTurn):
    """处理本杯选豆和配料的空格。换单、开局、消费或切换焦点均不复用。"""
    ALLOWED=frozenset(("coffee_play",))

    def __init__(self,ctx):
        super().__init__(ctx)
        self.ticket=vars(ctx).get("coffee_ticket")
        self.order_epoch=ctx.focus_epoch

    def allow_repeat(self,ctx,frame,*,order_same,checked):
        """调用前须用首单、顾客、步骤和已选材料的新证据确认，返回值只允许再走一次完整临按检查。"""
        ctx.check()
        state=vars(ctx)
        if (self.used or self.phase!="coffee_play" or ctx.phase!=self.phase
                or (ctx.game,ctx.focus_epoch,ctx.task_id,ctx.delivered-1)!=self.start
                or frame is None or frame is not ctx._frame or ctx.frame_epoch!=self.order_epoch
                or not ctx.writable or ctx.focus_pending.is_set() or ctx._committing
                or state.get("coffee_ticket") is not self.ticket or state.get("_coffee_delivered") is not None
                or state.get("_coffee_choice") is not None or state.get("_brewing") is not None
                or state.get("_monthly") is not None or state.get("_coffee_ending") is not None
                or state.get("_payment") is not self.ticket):
            return False
        if self.ticket is not None:
            opened=state.get("_coffee_opened")
            if (not opened or opened[0] is not self.ticket
                    or not ctx.same_window_after_shift(opened[1],state.get("_quote_epoch"))
                    or state.get("_sent") is not True or self.ticket.owner!=getattr(state.get("ledger"),"owner",None)):
                return False
        self.used=True
        return clicks.retry_once(ctx,frame,kind="next",same_page=True,same_target=order_same,
                                 unchanged=checked is True)
