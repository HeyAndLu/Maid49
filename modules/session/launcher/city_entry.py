"""启动、登录后的进城步骤及断线时再次进城的页面判据。"""
from modules.recovery import clicks, incidents, retrying
from dataclasses import dataclass
import time
from modules.control import desktop
from modules.control.vision import position, vision
from modules.session.navigation import field
from modules.session.preflight import hot_update
from modules.management.orchestration import task_timing

def check_permission(ctx):
    """核对本轮是否仍有自动恢复权限。失焦、停止、只读或已开始领取都不能发恢复输入。"""
    if desktop.USER.GetAsyncKeyState(desktop.wc.VK_F9) & 0x8001:
        desktop.latch_stop(ctx,"f9")
    if ctx.stop.is_set():
        raise desktop.Stopped(desktop.STOP_MESSAGES[desktop.stop_event(ctx)])
    if not ctx.writable or ctx.claim_attempted:
        raise RuntimeError("已进入领奖或只读阶段，禁止自动重放")
    if time.monotonic() >= ctx.end:
        raise RuntimeError("任务时限已到，未继续恢复")


# 已确认进城才建立一组，第一击由原登录页核验。后四击以相邻两次实际按下为准，不在松开后另等半秒。
ENTER_CLICKS=5
ENTER_GAP=.500
ENTER_POINT=(960,763)  # 简中 1920×1080 已登录开始页 CLICK TO START 中心，首击和后四击共用。


@dataclass(frozen=True)
class EntryClick:
    """只在一组内为下一击保存原进城任务、前台代次、已发次数和单调时刻。不能跨任务或复用。"""
    task:str
    game:"desktop.Game"
    epoch:int
    sent:int
    index:int
    due:float
    until:float
    point:tuple


def entry_point(ctx):
    """首击只采用当次输入凭据，后续沿用同一组的真实首击点。窗口或代次变化立即失效。"""
    series=vars(ctx).get("_city_series")
    if series is not None:
        return series.point if entry_active(ctx) else None
    mark=vars(ctx).get("_entry_target")
    if not mark or ctx.phase!="enter":
        return None
    source,point,game,epoch,sent=mark
    if (source is ctx._frame and game is ctx.game and epoch==ctx.focus_epoch==ctx.frame_epoch
            and not ctx.focus_pending.is_set() and sent==ctx.delivered and not ctx.stop.is_set()
            and position.near(*point,*ENTER_POINT)):
        return point
    return None


def check_followup(ctx,fresh):
    """只查同组下一击的新交互。读当前看护已登记的帧，不取图、不点击、不给登录或更新授权。"""
    from modules.control.evidence import TitleChanged
    mark=vars(ctx).get("_city_series")
    if not isinstance(mark,EntryClick) or fresh is None or fresh.shape!=(1080,1920,3):
        raise TitleChanged("进城缺少本次临按画面")
    prior=vars(ctx).get("_city_review")
    if prior and prior[0] is mark and prior[1] is fresh:
        return True
    if ctx._committing:
        raise TitleChanged("进城核验已过期，未补发")
    # 保留无字黑场。其余画面查中央交互、底部更新和右侧登录区域，避开左下账号区。
    # 不依赖弹窗外框，正文、按钮或新登录控件任何一项均可否决。
    if fresh.max()>12:
        page=vision.sections(fresh,(position.expand((482,215,1428,907)),(1578,0,1920,1080)))
        if (field.title_blocked(page) or hot_update._blocked(page)
                or page.has("账号","二维码","手机号","切换区服","进入服务器","认证","立即领取",
                            "重新连接","点击空白","重新开始","提交","授权","注册","确定","继续游戏")):
            raise vision.ManualNotice("进城时出现登录、更新或其他交互，已停止余下点击")
        x,y=mark.point
        for item in page.labels:
            if not item.bounds:
                continue
            l,t,r,b=item.bounds
            piece=field._english(item.text)
            if l<=x<r and t<=y<b and not (piece and piece.isalpha() and piece in "CLICKTOSTART"):
                raise TitleChanged("进城原点出现其他文字，停止余下点击")
        start=field.start_label(page,fresh,local_only=True)
        if not start and field.start_visible(page):
            raise TitleChanged("本组开始文字的行或位置已变化，停止余下点击")
        if start:
            l,t,r,b=start.bounds
            if not (l<=x<r and t<=y<b):
                raise TitleChanged("开始按钮已离开本组落点，停止余下点击")
    ctx._city_review=(mark,fresh)
    return True


def _same_entry(ctx,mark):
    """只核对原组、原窗口和已发次数。此检查不包含时间，不能作为按下许可。"""
    if (not isinstance(mark,EntryClick) or not mark.task or ctx.task_id!="preflight" or ctx.phase!="enter"
            or not vars(ctx).get("_loading") or "_reentry_epoch" in vars(ctx)):
        return False
    return bool(position.near(*mark.point,*ENTER_POINT) and mark.game is ctx.game and ctx.focus_epoch==mark.epoch==ctx.frame_epoch
                and not ctx.focus_pending.is_set() and not ctx.stop.is_set() and ctx.writable
                and 2<=mark.index<=ENTER_CLICKS and ctx.delivered==mark.sent+mark.index-1
                and not ctx.claim_attempted
                and not any(vars(ctx).get(k) for k in ("_reconnecting","_payment","_monthly","cost_token")))


def _series_over(ctx,mark):
    """下一击赶不上组时限时原地转等待，不提前确认已到城，不给旧帧补签。"""
    if max(mark.due,time.monotonic())<mark.until:
        return False
    ctx.check()
    watch=ctx._watch
    if (vars(ctx).get("_city_series") is not mark or not _same_entry(ctx,mark) or ctx._committing
            or not watch or watch.ctx is not ctx or watch.held.active or watch.release_error is not None
            or watch.held.channel_failed or clicks.delivery_unknown(ctx)):
        return False
    ctx.log(f"进城点击组已到时限，已发 {ctx.delivered-mark.sent}/{ENTER_CLICKS}，等待进城，不补发")
    return True


def entry_active(ctx,*,sending=False):
    """允许在间隔内提前核对窗口和落点，真正按下仍须到时。已发、过期、失焦和其他任务均无效。"""
    mark=vars(ctx).get("_city_series")
    now=time.monotonic()
    if not _same_entry(ctx,mark) or now>=mark.until or sending and now<mark.due:
        return False
    watch=ctx._watch
    fresh=watch.review_frame if watch is not None else None
    proof=watch.proof if watch is not None else None
    if sending:
        # 托管握手后只比较对象，不在锁中读字。临按帧必须是本次新图，不能借用定位帧。
        prior=vars(ctx).get("_city_review")
        return bool(prior and prior[0] is mark and prior[1] is fresh and fresh is not ctx._frame)
    # screen_guard 在 pixels() 后再次核验 entry_active，review_frame 此时是本轮真实判定帧。
    # 取图中的空引用、移动前原图和上一次点击均不能在这里签发许可。
    if (not ctx._committing and fresh is not None and fresh is not ctx._frame and proof is not None
            and proof.kind=="进城连点" and proof.frame is ctx._frame and proof.target==mark.point
            and watch.pending_click() is not None):
        check_followup(ctx,fresh)
        return time.monotonic()<mark.until and ctx.focus_epoch==mark.epoch and not ctx.focus_pending.is_set()
    return True


def _reported_start_read(ctx,change,prior,game,epoch,sent):
    """只认首击登记前同一次补读的完整首报。已经换帧、未留成首报或送达不清仍照常报告。"""
    from modules.control.evidence import TitleChanged
    from modules.recovery import failure_scene
    state=vars(ctx)
    if (type(change) is not TitleChanged or getattr(change,"_entry_read_at",None) is None
            or change._entry_read_at!=state.get("_trace_frames") or state.get("_last_click") is not prior
            or ctx.delivered!=sent or ctx.game is not game or ctx.focus_epoch!=epoch or not ctx.same_read_scope(game,epoch)
            or ctx._committing or clicks.delivery_unknown(ctx)):
        return False
    note=failure_scene.recorded(change)
    history=state.get("run_record")
    watch=ctx._watch
    return bool(note and note.code=="read" and history is not None and not history.pending
                and note.run is history._scene_run and note.number==history._scene_seq
                and watch and watch.ctx is ctx and watch.armed.is_set() and watch.held and not watch.held.active
                and not watch.held.channel_failed and watch.release_error is None)


def _complete_entry(ctx,task,game,epoch,sent,deadline,point):
    """首击已实际送达。后四击沿用同一意图，只检查新出现的交互、原窗口和停止信号，不重新寻找标题。"""
    from modules.management.orchestration import feedback
    from modules.control import screen_guard
    if not task or not point or not position.near(*point,*ENTER_POINT) or ctx.delivered!=sent+1 or ctx.phase!="enter":
        clicks.failed(ctx,"blocked")
        raise RuntimeError("进城首击未核实，未启动后续点击")
    first=ctx.entry_pressed
    # 2 秒的五击组另留一个间隔给系统调度。错过本组不向另一页面密集补发。
    until=min(deadline,first+ENTER_CLICKS*ENTER_GAP)
    for index in range(1,ENTER_CLICKS+1):
        if index>1:
            due=ctx.entry_pressed+ENTER_GAP
            mark=ctx._city_series=EntryClick(task,game,epoch,sent,index,due,until,point)
            try:
                if _series_over(ctx,mark):
                    return
                # 把取图和检查放进半秒间隔内。即使开始文字已淡出或过场全黑，也不要求再次证明开始页。
                ctx.wait(max(0.,due-time.monotonic()-.20))
                if not entry_active(ctx):
                    if _series_over(ctx,mark):
                        return
                    raise screen_guard.TitleChanged("本组进城窗口或时限已变化")
                frame=retrying.observe(ctx)
                if frame is None or frame is not ctx._frame or not entry_active(ctx):
                    if frame is not None and frame is ctx._frame and _series_over(ctx,mark):
                        return
                    raise screen_guard.TitleChanged("本组新帧已失效")
                from modules.session.preflight import arrival
                if vision.login_reward_days(frame) is not None or vision.lesson_card(frame):
                    raise screen_guard.TitleChanged("出现月卡或教学")
                if arrival.has_alt(frame) or arrival.main_menu(frame):
                    ctx.check()
                    if frame is not ctx._frame or not entry_active(ctx):
                        if frame is ctx._frame and _series_over(ctx,mark):
                            return
                        raise screen_guard.TitleChanged("识别到达时窗口或本组时限改变")
                    clicks.confirm(ctx,frame=frame)
                    feedback.detail(ctx,"enter_interrupted")
                    ctx.log(f"进城点击已发 {ctx.delivered-sent}/{ENTER_CLICKS}，已到达，不补发")
                    return True
                # 松键看护只接受最近 120 毫秒的确认，留最后 75 毫秒做定位、面板和前台核对。
                ctx.wait(max(0.,due-time.monotonic()-.075))
                if _series_over(ctx,mark):
                    return
                ctx.click(*point)
            except (screen_guard.NavChanged,vision.TimedOverlay,retrying.FrameChanged) as exc:
                if not clicks.reported_unsent_motion(ctx,exc):
                    clicks.failed(ctx,"motion",error=exc)
                ctx.check()
                # 首击已发。仅结束本组，不能把交系统后结果不明的点击当成撤销。
                act=vars(ctx).get("_last_click")
                if (ctx.delivered!=sent+index-1 or ctx._committing or ctx._watch.held.active
                        or act and (act.uncertain or act.attempted and not act.sent_at)):
                    raise
                feedback.detail(ctx,"enter_interrupted")
                ctx.log(f"进城点击已发 {ctx.delivered-sent}/{ENTER_CLICKS}，{exc}，不补发")
                return
            finally:
                ctx._city_series=None
                vars(ctx).pop("_city_review",None)
        if ctx.delivered!=sent+index:
            clicks.failed(ctx,"blocked")
            raise RuntimeError("进城点击发送次数不符，未重复操作")
        feedback.detail(ctx,"enter_"+str(index),when=ctx.entry_pressed)
        ctx.log(f"进城点击 · {index}/{ENTER_CLICKS}")


def _reconnect_button(frame,page,phase,button=None):
    """错误码 80 只认四行原提示和可见确认字。断线后的开始须是完整英文和已登录菜单。"""
    if phase not in ("disconnect","enter"):
        return None
    if button is None:
        button=field.target(page,phase,frame)
    if not button or not button.bounds:
        return None
    if phase=="disconnect":
        l,t,r,b=button.bounds
        if (not .03<(frame[t:b,l:r].mean(2)<110).mean()<.55
                or page.has("验证码","扫码","身份验证","实名认证","同意","登录账号","选择服务器","更新","安装")
                or any(item.text in ("登录","立即登录","重新登录","扫码登录") for item in page.labels)):
            return None
    return button


def _repeat_reconnect(ctx,prior,frame,button,until):
    """仅给本次重连的原弹窗或实测开始行一次补点。首次启动的进城组不走这里。"""
    phase=prior.phase
    point=button.x,button.y
    def verify(image):
        if (time.monotonic()>=until or not vars(ctx).get("_reconnecting") or ctx.claim_attempted
                or ctx.phase!=phase):
            return False
        page=vision.recognized(image)
        hot_update.check(page)
        found=_reconnect_button(image,page,phase)
        if not found or found.text!=button.text:
            return False
        l,t,r,b=found.bounds
        return bool(l<=point[0]<r and t<=point[1]<b)

    check_permission(ctx)
    if (ctx.phase!=phase or not vars(ctx).get("_reconnecting") or time.monotonic()>=until
            or prior is not vars(ctx).get("_last_click")):
        return
    if phase=="enter":
        ctx._reentry_epoch=ctx.focus_epoch
        ctx._entry_target=(frame,point,ctx.game,ctx.focus_epoch,ctx.delivered)
    try:
        clicks.retry_missed(ctx,frame,point,prior=prior,verify=verify)
    finally:
        if phase=="enter":
            ctx._entry_target=None
            vars(ctx).pop("_reentry_epoch",None)


def return_to_city(ctx, *, dismiss,progress_seen=False,enter_task=None):
    """首次进城见到右上 Alt 即交接。错误码 80 的断线恢复仍核对连续两帧探索画面。"""
    from modules.session.preflight import arrival
    # 进城或真实重连切开上一段登录状态。切换副本、结算回菜单不经过这里。
    from modules.session.account import corner_identity
    corner_identity.invalidate(ctx)
    # 复用战斗加载期的空帧检测。放在函数内导入，避免启动恢复时相互导入。
    from modules.combat import duel
    from modules.control import screen_guard
    check_permission(ctx)
    pending=first_seen=None
    if dismiss:
        # 断线与重新取帧之间可能已弹出更新提示，优先交还玩家，不能点同位置的确认键。
        # 恢复入口已单独诊断过 80。这里仅允许在原窗口补读同一错误码，不重试任何登录或其他弹窗。
        for frame in retrying.samples(ctx,observe_only=True):
            if frame is None:
                continue
            page=vision.recognized(frame)
            hot_update.check(page)
            if field.target(page,"disconnect"):
                break
        else:
            clicks.failed(ctx,"timeout")
            raise RuntimeError("多次补读仍未核对到错误码 80，未关闭提示")
        field.step(ctx, "disconnect")
        pending=vars(ctx).get("_last_click")
    entered = False
    consecutive = 0
    # 切回原游戏后要重新取得两张城市画面。失焦前的最后一帧不和切回后的第一帧合并。
    city_epoch=ctx.focus_epoch
    startup=vars(ctx).get("task_id")=="preflight" and not dismiss
    if startup and not enter_task:
        raise RuntimeError("没有确认进城动作，未点击标题")
    now=time.monotonic()
    # 只有日常启动可按进度延长。断线恢复保留 135 秒总限和 60 次可判页观察。
    loading=hot_update.Loading(now,ctx.end if startup else min(ctx.end,now+135))
    # 上一帧的线索不作读数。允许连续三次短暂漏字，进入明确的下一阶段时立即作废。
    loading.checking=bool(startup and progress_seen)
    missed_progress=0
    # 资源检查结束到标题可点击之间可能仍在连接。只在进入阶段时更新提示，禁止按旧进度反复报错。
    title_since=None
    notice_at=0.
    # 首次进城只认右侧已登录菜单。断线恢复仍要求原有明确的开始按钮。
    title_hits=0
    title_state=None
    title_changes=0
    withdrawn=0  # 标题缺字不消耗临按撤销的额度。已有真实送达时两种额度均不可用。
    delay=0
    partial_reads=0
    arrival_reads=0
    compile_group=None  # 着色器和完整性检查的百分比分开。编译不占用完整性检查的计时器。
    progress_hint=False  # 同一次资源检查只报告一次底部补读，避免动画连续缺字刷屏。
    # 断线后可能长时间黑屏。60×0.65 只有 39 秒，不能让纯过场抢走后续城市双帧的额度。
    # 额外循环只容纳空帧和明确加载，时间始终按原截止检查，不增加重连或进入次数。
    pages=0
    for _ in range(1200 if startup else int(135/.65)+retrying.MAX_RETRIES+2):
        check_permission(ctx)
        if not loading.available(time.monotonic()) or not startup and pages>=60:
            break
        # 仅在上一组已证实未按下或读数残缺时等待。标题临按标志已由 finally 撤销。
        rechecking=bool(delay)
        if rechecking:
            if not retrying.wait_retry(ctx,delay,deadline=loading.until,report=False):
                break
            delay=0
        elif not (startup and not entered and title_hits==1):
            ctx.wait(1.25 if loading.checking else .65)
        if not loading.available(time.monotonic()):
            break
        # 过场黑帧不点击、不算到达，也不清除已经发送的进入请求。
        # 沿用上面的次数和时间上限。遮挡、失焦、F9 和其他截图异常仍立即向上报告。
        frame=retrying.observe(ctx) if rechecking or arrival_reads else duel.sample(ctx)
        if frame is None:
            # 暗场本身是加载信号，不用探索栏短暂露出时的旧证据提前结束等待。
            pending=first_seen=None
            # 已经见到的第一帧作废，恢复后重新核实两张城市画面。
            title_hits=0
            consecutive=0
            continue
        if startup and entered and (arrival.has_alt(frame) or arrival.main_menu(frame)):
            # 交给主菜单阶段做动作前风险检查，不再扫描整张城市画面或等待第二帧探索栏。
            ctx.check()
            if frame is ctx._frame and ctx.frame_epoch==ctx.focus_epoch and not ctx.focus_pending.is_set():
                clicks.confirm(ctx,frame=frame)
                return
            continue
        page = vision.recognized(frame)
        if startup and not entered:
            from modules.session.account import switching
            if switching.at_entry(ctx,frame,page) is not None:
                # 交回原有进城流程，前一个角色的进城意图和位置均失效。
                title_hits=consecutive=0
                pending=first_seen=None
                continue
        # 首次启动延用原有进度条件。局部补读只看唤醒前的客户区，不借用标题或已发送请求的许可。
        try:
            percent=hot_update.check(page,allow_progress=startup and not entered,
                                     frame=None if entered else frame,
                                     checking=loading.checking and title_since is None)
        except vision.ManualNotice as error:
            clicks.failed(ctx,"blocked",frame=frame,error=error)
            raise
        # 遇到登录或验证必须当场交还。开始页的设置、登出等背景仍在时，不能等到标题超时。
        if (page.has("尚未登录","请先登录","验证身份","登录验证")
                or any(item.text in ("登录","立即登录","重新登录","扫码登录") for item in page.labels)):
            clicks.failed(ctx,"blocked",frame=frame)
            raise vision.ManualNotice("出现更新或身份验证页面，已停止，请本人处理")
        # 识别期间切窗会使本帧失效。只丢弃观察结果，已经发出的进入请求仍然算数。
        ctx.check()
        if city_epoch!=ctx.focus_epoch:
            pending=first_seen=None
            consecutive=0
            title_hits=0
            city_epoch=ctx.focus_epoch
        if frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
            title_hits=consecutive=0
            continue
        if not startup:
            # 加载字样不能盖掉弹窗或其他文字，保留下面的账号、费用、断线及探索判断。
            if not page.labels or all(t.text.rstrip(".。…") in ("加载中","正在加载") for t in page.labels):
                pending=first_seen=None
                consecutive=0
                title_hits=0
                continue
            pages+=1
        if percent is not None:
            missed_progress=0
            title_hits=0
            title_since=None
            ctx.phase="verify_assets"
            if percent==hot_update.RECHECK:
                if not progress_hint:
                    incidents.signal(ctx,"read",frame=frame)
                    ctx.log("资源检查标题或完整百分数尚未读清，已复核底部进度栏，等下一帧")
                    progress_hint=True
                # 同一资源阶段只安排五次加读。其后保留客户端进度轮询和停滞时限。
                if partial_reads<retrying.MAX_RETRIES:
                    partial_reads+=1
                    delay=partial_reads
                percent=hot_update.READING
            else:
                partial_reads=0
                progress_hint=False
            try:
                progressed=loading.observe(percent,time.monotonic())
            except RuntimeError as error:
                clicks.failed(ctx,"timeout",frame=frame,error=error)
                raise
            if progressed:
                ctx.log("正在检查资源完整性，等待读取进度" if percent==hot_update.READING
                        else f"正在检查资源完整性 {percent/100:.2f}%")
            consecutive=0
            continue
        if startup and not entered and hot_update.compiling(page):
            # 已有本帧完整证据，不核号、不追主菜单、不再整页识别。只在跨过下一个十分位时更新。
            title_hits=consecutive=0
            ctx.phase="verify_assets"
            value=hot_update.compile_percent(page)
            group=value//1000 if value is not None else -1
            if compile_group is None or group>compile_group:
                compile_group=group
                ctx.log("正在编译着色器"+(f" {value/100:.2f}%" if value is not None else "")+"，完成后自动进城")
            continue
        missed_progress+=1
        # 整页漏掉一行时只补看同帧右栏。真正进城仍由 signed_title 或 target 核准。
        menu=field.login_menu(page) or field.login_menu(page,frame=frame)
        if missed_progress>=3 or menu or entered or (not startup and page.world()):
            loading.checking=False
        if page.has("验证码", "扫码", "登录账号", "账号登录", "输入密码", "同意", "用户协议",
                    "实名认证", "更新", "选择服务器", "重新下载", "安装", "支付", "购买"):
            clicks.failed(ctx,"blocked",frame=frame)
            raise RuntimeError("出现验证、更新或其他需要本人处理的页面，已保留现场")
        disconnected=field.target(page,"disconnect")
        if pending is not None:
            # 在原 .65 秒观察节奏内复用新帧。若已切走或出现加载，后来重现的同名控件不继承资格。
            if (pending.phase!=ctx.phase or pending is not vars(ctx).get("_last_click")
                    or pending.game is not ctx.game or pending.epoch!=ctx.focus_epoch
                    or not pending.sent_at or pending.before+1!=ctx.delivered or clicks.delivery_unknown(ctx)
                    or not (disconnected if pending.phase=="disconnect" else not disconnected and menu and entered)):
                pending=first_seen=None
            elif ctx.last_frame>=pending.sent_at+1.2:
                button=_reconnect_button(frame,page,pending.phase,disconnected if pending.phase=="disconnect" else None)
                if not button:
                    first_seen=None
                elif first_seen is not None and first_seen is not frame:
                    _repeat_reconnect(ctx,pending,frame,button,loading.until)
                    pending=first_seen=None
                    consecutive=title_hits=0
                    continue
                else:
                    first_seen=frame
        if disconnected:
            title_hits=0
            if not dismiss or entered:
                clicks.failed(ctx,"disconnected",frame=frame)
                raise RuntimeError("再次出现断线通知，本次不再重连")
            consecutive = 0
            continue
        if menu:
            if dismiss and not entered:
                clicks.confirm(ctx,frame=frame)
            consecutive = 0
            if startup and not entered:
                stamp=time.monotonic()
                if title_since is None:
                    title_since=stamp
                    # 只在本次首次见到标题时增加等待，重复帧不会滑动截止时间。登录验证仍优先退出。
                    loading.until=min(loading.hard,max(loading.until,stamp+hot_update.TITLE_WAIT))
                    notice_at=stamp+30
                    ctx.phase="start_wait"
                    ctx.log("已到开始页，核对右侧登录菜单")
                elif stamp>=notice_at:
                    # 间隔半分钟更新一次，不在未确认的中心位置触发点击。
                    notice_at=stamp+30
                    ctx.log(f"右侧登录菜单尚未稳定，已等 {int(stamp-title_since)} 秒")
            from modules.management.tools import story_skip
            explicit=not startup and not entered and field.target(page,"enter",frame)
            if startup and not entered:
                # 指针与焦点只用于保证两次读取属于同一现场，不要求英文开始提示出现。
                visible=story_skip.clickable()
                if not field.signed_title(page,frame):
                    title_hits=0
                    if title_changes<retrying.MAX_RETRIES:
                        incidents.signal(ctx,"read",frame=frame,attempt=title_changes+1)
                        title_changes+=1
                        delay=title_changes
                    continue
                current=(ctx.focus_epoch,visible)
                title_hits=title_hits+1 if title_state==current else 1
                title_state=current
                if title_hits<2 or ctx.frame_epoch!=ctx.focus_epoch:
                    continue
                game,epoch,sent=ctx.game,ctx.focus_epoch,ctx.delivered
                prior=vars(ctx).get("_last_click")
                ctx._title_wake=epoch
                ctx._title_cursor=visible
                ctx._title_epoch=epoch
                try:
                    ctx.log("已核实右侧登录菜单"+(" · 指针可见" if visible else " · 指针隐藏"))
                    point=field.step(ctx,"enter")
                except (screen_guard.NavChanged,retrying.FrameChanged,vision.TimedOverlay) as change:
                    if not (clicks.reported_unsent_motion(ctx,change)
                            or _reported_start_read(ctx,change,prior,game,epoch,sent)):
                        clicks.failed(ctx,"motion",error=change)
                    # 只在没有按下时补读，清除标题临按标志后再等下一轮。
                    ctx.check()
                    action=vars(ctx).get("_last_click")
                    if ctx.delivered!=sent or action is not prior and not clicks.unsent(ctx,action):
                        raise
                    if withdrawn>=retrying.MAX_RETRIES:
                        raise RuntimeError("开始页多轮未确认同一右侧菜单，未按下") from change
                    if ctx.focus_epoch!=epoch:
                        # 未发出的候选不能跨焦点。只在首次标题阶段重新建立双帧证据，不让已发送的唤醒重来。
                        title_state=None
                        city_epoch=ctx.focus_epoch
                    withdrawn+=1
                    delay=withdrawn
                    title_hits=0
                    ctx.phase="start_wait"
                    ctx.log("标题页还在变化，未按下，重新核实右侧菜单")
                    continue
                finally:
                    vars(ctx).pop("_title_wake",None)
                    vars(ctx).pop("_title_cursor",None)
                    vars(ctx).pop("_title_epoch",None)
                # 锁定这一组，不因标题重现或过场漏读另起一组。断线恢复、核实画面和单开游戏不能调用。
                entered=True
                wake_at=ctx.entry_pressed
                arrived=_complete_entry(ctx,enter_task,game,epoch,sent,loading.hard,point)
                title_hits=0
                ctx.phase="enter_wait"
                loading.until=min(loading.hard,wake_at+hot_update.NORMAL)
                task_timing.mark("enter_city")
                if arrived and ctx.frame_epoch==ctx.focus_epoch and not ctx.focus_pending.is_set():
                    return
                ctx.log(f"进城已发送 {ctx.delivered-sent}/{ENTER_CLICKS} 次，等待城市画面")
                continue
            elif explicit:
                # 恢复断线时仅允许明确的英文按钮。沿用当前标题的公共补读额度。
                sent=ctx.delivered
                prior=vars(ctx).get("_last_click")
                ctx._reentry_epoch=ctx.focus_epoch
                try:
                    field.step(ctx,"enter")
                except (screen_guard.NavChanged,retrying.FrameChanged,vision.TimedOverlay) as change:
                    clicks.failed(ctx,"motion",error=change)
                    ctx.check()
                    action=vars(ctx).get("_last_click")
                    if ctx.delivered!=sent or action is not prior and not clicks.unsent(ctx,action):
                        raise
                    if withdrawn>=retrying.MAX_RETRIES:
                        raise RuntimeError("断线恢复后多轮未确认开始按钮，未按下") from change
                    withdrawn+=1
                    delay=withdrawn
                    ctx.log("断线恢复后开始按钮还在变化，核实新画面")
                    continue
                finally:
                    vars(ctx).pop("_reentry_epoch",None)
                entered = True
                pending=vars(ctx).get("_last_click")
                first_seen=None
                # 原重连只按实测开始按钮，绝不建立进城连点组。
                task_timing.mark("enter_city")
            elif not entered and title_changes<retrying.MAX_RETRIES:
                incidents.signal(ctx,"read",frame=frame,attempt=title_changes+1)
                title_changes+=1
                delay=title_changes
            continue
        title_hits=0
        page.safe()
        if page.has("取消", "确认", "领取奖励", "击败所有敌人", "历练成功"):
            clicks.failed(ctx,"blocked",frame=frame)
            raise RuntimeError("恢复后出现未完成交互，已停止")
        if startup:
            # 仅见过场画面时继续等待。探索栏已齐但缺 Alt，才为本次到达补读。
            if not page.blocking_notice() and (arrival.main_menu(frame,page) or arrival.has_alt(frame,page)):
                ctx.check()
                if frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
                    continue
                clicks.confirm(ctx,frame=frame)
                return
            incomplete=not page.blocking_notice() and page.world()
        else:
            if page.world() and not page.blocking_notice():
                ctx.check()
                if frame is not ctx._frame or ctx.frame_epoch!=city_epoch or ctx.focus_epoch!=city_epoch or ctx.focus_pending.is_set():
                    consecutive=0
                    continue
                consecutive+=1
                if consecutive==2:
                    clicks.confirm(ctx,frame=frame)
                    return
                continue
            incomplete=bool(consecutive or arrival_reads and page.has("Alt","功能轮盘","冲刺","缓行"))
            consecutive=0
        # 探索栏可能在过场中短暂露出。加读有上限，耗尽后只按原加载节奏观察，
        # 不缩短进城总时限，探索画面不能恢复上一页的点击资格。
        if incomplete and arrival_reads<retrying.MAX_RETRIES:
            incidents.signal(ctx,"read",frame=frame,attempt=arrival_reads+1)
            arrival_reads+=1
            delay=arrival_reads
    clicks.failed(ctx,"timeout")
    if startup and not entered and title_since is not None:
        raise RuntimeError("游戏停在开始页，没有确认右侧登录菜单，未点击进入")
    if startup:
        raise RuntimeError("进城等待超时，未确认右上 Alt 或主菜单")
    raise RuntimeError("恢复超时，未连续核实城市画面")
