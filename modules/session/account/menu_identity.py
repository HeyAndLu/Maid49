"""从主菜单进入待办事项核实自动账号。待办标题和角标共用一次采集，原始画面不交给控制器。"""
from modules.recovery import clicks, incidents, retrying

from contextvars import ContextVar
from dataclasses import dataclass

from modules.session.account.profiles import AUTO, check_mode
from modules.session.account.uid_reader import UID_AREA, _uid_frame
from modules.control.vision import position, vision


@dataclass(repr=False)
class _ReturnCheck:
    """只在同步月卡处理栈内交接领后双帧。只传通过标志和原有核对对象，不另存编号。"""
    ctx: object
    proof: object
    stamp: tuple | None = None
    scope: tuple | None = None


_monthly_return = ContextVar("menu_monthly_return", default=None)


def returning_to_menu(ctx):
    """仅领后同一个核号栈可以交接读数，不能把其他任务的成功当作回执。"""
    pending=_monthly_return.get()
    return pending is not None and pending.ctx is ctx


def _window_stamp(ctx):
    """月卡成功时会还原原阶段，窗口、代次和动作计数必须与领后核实完全一致。"""
    return ctx.game, ctx.focus_epoch, ctx.delivered


def _stamp(ctx):
    """失焦、重新定位、切阶段或已发出动作后，先前帧不再连续。"""
    return _window_stamp(ctx), ctx.phase


def _sample_points():
    """保留 UID 全区、原角标、待办标题与菜单锚点的客户区基准位置，移窗时重新换算。"""
    from modules.session.navigation import panels
    l,t,r,b=UID_AREA
    points=[(l,t),(r-1,t),(l,b-1),(r-1,b-1),((l+r)//2,(t+b)//2)]
    points.extend(((0,1035),(419,1035),(419,1079),(210,1057)))
    points.extend(((146,45),(150,82)))
    points.extend(((x+r)//2, (y+b)//2) for x,y,r,b in panels.BOXES["agenda"][:3])
    return tuple(points)


def _visible(ctx,points):
    from modules.control import desktop
    game=ctx.game
    return ctx._cover() is None and all(
        desktop.gui.WindowFromPoint(game.point(x,y))==game.hwnd for x,y in points)


def _sample(ctx, stamp):
    """同一次采集拆出脱敏画面与独立小条。过暗、遮挡或切窗时丢弃整组。"""
    from modules.control import desktop

    # 此次取样失败时，不能沿用菜单旧图或前一张核号图确认动作。
    ctx._frame=ctx._click_observation=None
    ctx.last_frame=0.
    points=_sample_points()
    if not _visible(ctx,points):
        ctx._obscured(points=points)
        return None
    x,y = ctx.game.origin
    w,h = ctx.game.size
    try:
        pixels = ctx._capture((x,y,x+w,y+h))
    except Exception as error:
        # 本次没有可交付的画面，不能把打开待办前的旧菜单当作取样失败现场。
        ctx._frame=None
        if not ctx.stop.is_set():
            incidents.signal(ctx,"exception",error=error,expected="待办事项",text_only=True)
        raise
    ctx.check()
    if pixels is None or _stamp(ctx) != stamp or ctx.focus_pending.is_set():
        return None
    if not _visible(ctx,points):
        ctx._obscured(points=points)
        return None
    try:
        frame = desktop.normalize(pixels)
    except Exception as error:
        ctx._frame=None
        if isinstance(error,RuntimeError) and vision.dark_frame(error):
            # normalize 会拒绝纯黑画面。仅登记原尺寸且遮号的实际新帧，不从黑帧取出编号。
            if pixels.shape==(1080,1920,3):
                l,t,r,b=position.UID_MASK
                pixels[t:b,l:r]=0
                # 黑帧只作诊断，不能给上一笔待办点击签发已观察凭据。
                incidents.unreadable(ctx,pixels,error)
                return pixels,None
            # 非标准尺寸的暗帧可能含未缩放的私人角标，不能作为普通诊断原图。
            incidents.signal(ctx,"read",text_only=True,expected="自动号")
            return None
        if not ctx.stop.is_set():
            incidents.signal(ctx,"exception",error=error,expected="待办事项",text_only=True)
        raise
    # 本轮可调范围只决定取号。公开给判页和诊断的图始终遮住最大搜索区。
    l,t,r,b=UID_AREA
    strip=frame[t:b,l:r].copy()
    l,t,r,b=position.UID_MASK
    frame[t:b,l:r]=0
    frame.setflags(write=False)
    ctx.check()
    if _stamp(ctx)!=stamp or ctx.focus_pending.is_set():
        return None
    # 仅把同次已遮号的图登记为回读证据。不给它输入时效，补点必须由导航重新取图定位。
    ctx._frame=frame
    ctx.frame_epoch=stamp[0][1]
    ctx._combat=ctx._menu_mark=ctx._seek_marker=ctx._seek_prompt=None
    incidents.observed(ctx,frame,source=pixels)
    return frame, strip


def _menu(frame):
    """固定上下排漏字时只补读原菜单区域，不用城市或待办子页替代。"""
    from modules.session.preflight import arrival

    return arrival.verified_menu(frame)


def _conflict(ctx):
    from modules.management.orchestration import feedback
    from modules.session.account import corner_identity

    corner_identity.invalidate(ctx)

    feedback.detail(ctx, "ac_conflict")
    raise RuntimeError("连续核对时读到不同账号")


def _agenda(frame):
    """同帧核实待办顶层及子页。列表内的行程、按钮和跳转一律不用来认号。"""
    from modules.management.energy import energy
    from modules.session.navigation import panels
    _,tab=panels.agenda_header(frame)
    if not tab or vision.lesson_card(frame):
        return None
    # 两行标题只用于确认待办已打开。不要为读号枚举其他功能或要求退出所用的漫游进度。
    page=vision.recognized(frame)
    energy.check_agenda_panel(frame)
    objectives=page
    if tab=="历练":
        # 1080p 待办「培养目标」的三行材料来源位于右栏卡片左侧。仅战斗目标判定排除此处的获取说明。
        # 对话、弹窗和账号资源保护仍核对原页，行外的战斗目标也保留。
        sources=tuple(row for row in page.labels if "击败" in row.text
                      and ("大世界击败" in row.text or row.text.endswith("后获取"))
                      and row.bounds and vision.PAGE_SCORE<row.confidence<=1
                      and position.inside(row.x,row.y,(590,385,1180,788)))
        if sources:
            objectives=page.without_controls(*sources)
    if (objectives.battle_objective() or page.conversation_prompt()
            or page.has("是否","确认","取消","暂停","放弃","重新挑战","挑战失败","历练成功","战斗失败",
                        "战斗结算","退出战斗","点击空白","已获得","重新登录","正在加载","进入战斗",
                        "领取行程","选择奖励","结束经营","开始制作中","接手对局","继续对局","进入历练")):
        # 过场可以补读，同行出现的断线、换号或实际资源提示仍须先交公共保护。
        energy.navigation(page).safe()
        return None
    if tab=="城中漫游":
        from modules.daily_rewards import chores
        chores._safe(page)
        # 漫游卡片的常驻按钮只在实际任务行内允许出现。弹窗和其他位置的领奖不算待办。
        if any("领取奖励" in row.text and not (
                row.text=="领取奖励" and any(position.near(row.x,row.y,1544,y) for y in chores.DAILY_ROWS))
                for row in page.labels):
            return None
    elif energy.navigation(page).safe().has("领取奖励"):
        return None
    return tab


def _accepted_shift(ctx,previous,epoch):
    """只接受看护已复核并更新的原窗口位置。这里不自行换绑、切窗或更新输入凭据。"""
    from modules.recovery import menu_recovery

    current=ctx.game
    state=vars(ctx)
    watch=state.get("_watch")
    ledger=state.get("ledger")
    record=state.get("run_record")
    # 核号时 _account_pages 按设计为真，不能靠临时关闭它调用 _ready。平移仍保留在途操作否决。
    # 自动聚焦开关不决定同一原窗能否在前台平移。这里只延续只读范围，不能延续旧图或补点资格。
    return (ctx.same_read_scope(previous,epoch) and
            (previous.pid,previous.hwnd,previous.size)==(current.pid,current.hwnd,current.size)
            and current is state.get("_guard_game") and not ctx.focus_pending.is_set()
            and not state.get("vine_focus") and not state.get("vine_focus_requested")
            and not ctx.phase.startswith("vine")
            and ctx.writable and not ctx.stop.is_set() and not ctx._committing and not state.get("_reconnecting")
            and watch is not None and watch.held is not None and not watch.held.active
            and record is not None and not record.pending
            and getattr(state.get("energy_session"),"_pending_ticket",None) is None
            and (ledger is None or not ledger.pending()) and (ledger is not None or not ctx.claim_attempted)
            and not any(state.get(key) is not None for key in menu_recovery._PENDING))


def _read_pair(ctx,warmup,proof):
    """只接受同一待办子页的连续同号。丢帧、变焦或动作变化均打断连续计数。"""
    from modules.management.orchestration import feedback
    from modules.session.navigation import panels
    from modules.recovery import menu_recovery
    import time

    game,epoch=ctx.game,ctx.focus_epoch
    origin=menu_recovery._scope(ctx)
    delivery=None
    previous=None
    last_tab=None
    gate=None
    opened=0.
    allow_repeat=True
    deadline=retrying.static_window(ctx)
    extra=retrying.observations(ctx,0,deadline)
    limit=24 if warmup else 19
    # 移窗后不能继续使用锁定旧坐标的读帧迭代器。保留当前阶段已用次数、总截止和唯一发送回执。
    misses=0
    reread=False
    reached=False

    def check_window():
        nonlocal game,epoch,previous,last_tab,allow_repeat
        ctx.check()
        if (not vars(ctx).get("_opening_menu") or vars(ctx).get("_monthly")
                or menu_recovery._scope(ctx)!=origin
                or delivery is not None and delivery!=(ctx.phase,ctx.delivered)
                or ctx.game is not game and not _accepted_shift(ctx,game,epoch)):
            incidents.signal(ctx,"blocked")
            raise RuntimeError("待办核号期间窗口、任务或操作发生变化")
        if ctx.game is not game or ctx.focus_epoch!=epoch:
            # 同窗局部遮挡恢复也会换代，须重新取两帧。旧号码只保留为冲突否决，不能与新位置的第一帧拼接。已点过待办就只查当前页面。
            previous=last_tab=None
            allow_repeat=False
            game,epoch=ctx.game,ctx.focus_epoch

    # 翻页有独立的静态截止。标题刚出现时，应仍能完成同一子页的双帧核号。
    probes=0
    while probes<limit:
        if reached:
            probes+=1
        check_window()
        if time.monotonic()>=deadline:
            break
        if gate is None:
            ctx.log("已确认主菜单，打开待办事项核对 UID")
            gate=panels.wait_click(ctx,"agenda")
            if gate is None:
                incidents.signal(ctx,"blocked")
                raise RuntimeError("待办入口缺少翻页回执，停止核号")
            delivery=(ctx.phase,ctx.delivered)
            opened=time.monotonic()
            feedback.detail(ctx,"ac_sent")
            ctx.wait(.25)
        elif previous:
            ctx.wait(.08)
        elif reread:
            misses+=1
            if not retrying.wait_retry(ctx,misses,deadline=deadline,report=False):
                # 已发翻页仍在过场时只等原窗新图。双帧核号、临按和补点不增加轮次。
                if reached or misses<=retrying.MAX_RETRIES or next(extra,None) is None:
                    break
            reread=False
        else:
            ctx.wait(.16)
        check_window()
        if time.monotonic()>=deadline:
            break
        stamp=_stamp(ctx)
        sample=_sample(ctx,stamp)
        frame,strip=sample if sample else (None,None)
        sample=None
        if stamp!=_stamp(ctx) or ctx.focus_pending.is_set():
            strip=None
            incidents.signal(ctx,"motion",frame=frame,text_only=frame is None)
            allow_repeat=False
            previous=None
            continue
        settling=not reached and not misses and time.monotonic()-opened<1.5
        covered=False
        try:
            if strip is not None and vision.login_reward_days(frame) is not None:
                clicks.failed(ctx,"blocked",frame=frame)
                raise vision.ResourcePrompt("待办核号时出现月卡，未继续操作")
            tab=_agenda(frame) if strip is not None else None
        except vision.TimedOverlay as error:
            # 已认出的成对弹窗不是普通淡入。立即交本帧，当前动作只准继续观察。
            incidents.signal(ctx,"read",frame=frame,error=error,blocked_notice=True)
            allow_repeat=False
            covered=True
            tab=None
        except Exception as error:
            incidents.signal(ctx,"exception",frame=frame,error=error,expected="待办事项")
            raise
        readable=strip is not None
        if not tab:
            strip=None
        check_window()
        if stamp!=_stamp(ctx) or ctx.focus_pending.is_set():
            strip=None
            incidents.signal(ctx,"motion",frame=frame,text_only=frame is None)
            allow_repeat=False
            previous=None
            continue
        if not tab:
            previous=None
            # 已发送后的短暂暗场、标题淡入和残留菜单属于一次就绪观察。看到明确子页就直接核号。
            if settling:
                continue
            if allow_repeat and readable and not covered and last_tab is None and not gate.used:
                try:
                    original=stamp==_stamp(ctx) and _menu(frame) and panels.match(frame,"agenda")
                except vision.TimedOverlay as error:
                    incidents.signal(ctx,"read",frame=frame,error=error)
                    original=None
                    covered=True
                except Exception as error:
                    incidents.signal(ctx,"exception",frame=frame,error=error,expected="主菜单")
                    raise
                if original:
                    check_window()
                    if not allow_repeat or stamp!=_stamp(ctx):
                        continue
                    allow_repeat=False
                    before=ctx.delivered
                    panels.repeat_agenda(ctx,gate,frame,deadline)
                    # 晚到的翻页、临按撤销与补点已发都可能正常返回。只有后者得到新的过场等待。
                    if ctx.delivered==before:
                        reread=True
                        continue
                    action=vars(ctx).get("_last_click")
                    if (ctx.delivered!=before+1 or ctx.phase!=delivery[0] or not gate.used
                            or not action or action.phase!=ctx.phase or action.before!=before
                            or action.retries!=1 or not action.attempted or not action.sent_at or action.uncertain):
                        clicks.failed(ctx,"blocked",expected="待办事项")
                        raise RuntimeError("待办补点送达状态不明，未继续换页")
                    delivery=(ctx.phase,ctx.delivered)
                    opened=time.monotonic()
                    continue
            allow_repeat=False
            clicks.failed(ctx,"read" if covered or frame is None else "wrong_view",
                          frame=frame,text_only=frame is None,expected="待办事项")
            reread=True
            continue
        if not reached:
            clicks.confirm(ctx,frame=frame)
            reached=True
            probes=1
            misses=0  # 首次到达待办才切换为双帧核号预算，平移不重开此预算。
        if last_tab!=tab:
            if last_tab is not None:
                incidents.signal(ctx,"unstable",frame=frame,expected="待办事项")
                strip=None
                previous=None
                last_tab=tab
                reread=True
                continue
            ctx.log("已确认待办事项 · "+tab+"，开始核对左下角 UID")
            feedback.detail(ctx,"ac_agenda")
            last_tab=tab
        paired=previous==(stamp,tab)
        previous=None
        try:
            current=_uid_frame(strip,proof=proof)
        except Exception as error:
            # 这里只交同帧已遮号的全图。外层 finally 会清空业务帧，不能延后到收尾取图。
            incidents.signal(ctx,"exception",frame=frame,error=error,expected="自动号")
            raise
        finally:
            strip=None
        # 先处理刚才这张已核实原窗的冲突。check_window 可能因纯平移清空帧，
        # 先前读数此后只可否决异号，绝不能替代新位置的连续两次取样。
        if proof.disputed or (current and proof.seen is not None and current!=proof.seen):
            same_frame=proof.disputed
            proof.disputed=True
            ctx._menu_denied=True
            incidents.signal(ctx,"uid",frame=frame,expected="自动号")
            ctx.log("同一帧的 UID 读数冲突，已停止" if same_frame else "连续画面的 UID 读数冲突，已停止")
            _conflict(ctx)
        if current:
            proof.seen=current
        else:
            incidents.signal(ctx,"uid_blank",frame=frame,expected="自动号")
        check_window()
        if stamp!=_stamp(ctx) or ctx.focus_pending.is_set():
            incidents.signal(ctx,"motion",frame=frame)
            allow_repeat=False
            continue
        if not current:
            reread=True
            continue
        if time.monotonic()>=deadline:
            break
        if paired:
            return current
        previous=stamp,tab
    if probes>=limit:
        clicks.failed(ctx,"timeout",expected="自动号",attempt=probes,limit=limit)
    elif time.monotonic()>=deadline:
        clicks.failed(ctx,"timeout",expected="自动号" if reached else "待办事项")
    if not last_tab:
        raise RuntimeError("未核实待办事项和子页标题，未读取其他页面的账号")
    return None


def read_menu_identifier(ctx, *, warmup, allow_monthly, proof=None):
    """主菜单出发，待办内读号，重新核实原窗口的主菜单后才交给业务。"""
    from modules.session.account.identity import _AccountRead
    from modules.session.preflight import arrival
    from modules.recovery import menu_recovery

    check_mode(AUTO,ctx.preferences)
    pending=_monthly_return.get()
    returning=pending is not None and pending.ctx is ctx and not allow_monthly
    if returning:
        proof=pending.proof
    elif proof is None:
        proof=_AccountRead()
    ctx.check()
    if not vars(ctx).get("_opening_menu") or not menu_recovery._ready(ctx):
        incidents.signal(ctx,"receipt")
        raise RuntimeError("待办核号前存在未结操作或无法安全换页")
    original=ctx.phase
    if returning:
        # 月卡回主菜单后仍须独立核号。直接读清时也要写入同步交接，不再绕一遍待办。
        from modules.session.account import corner_identity
        origin=menu_recovery._scope(ctx)
        sent=ctx.delivered
        arrival.require_menu(ctx,observe_only=True)
        current=corner_identity.direct(ctx,proof=proof)
        if current:
            ctx.check()
            if ctx._frame is None or ctx.frame_epoch!=ctx.focus_epoch:
                arrival.require_menu(ctx,observe_only=True)
            if (ctx.delivered!=sent or ctx.phase!=original or not menu_recovery._ready(ctx)
                    or menu_recovery._scope(ctx)!=origin or not getattr(ctx.stop,"monthly_attempted",False)):
                incidents.signal(ctx,"receipt",text_only=True,expected="自动号")
                raise vision.ResourcePrompt("领后核号的场次或归属发生变化，未继续操作")
            pending.stamp=_window_stamp(ctx)
            pending.scope=origin
            return current
    if allow_monthly:
        # 领卡页面先走原有回执流程。领后独立重入本函数时才可打开待办。
        handoff=_ReturnCheck(ctx,proof)
        token=_monthly_return.set(handoff)
        try:
            handled=ctx.guard_login_reward()
        finally:
            _monthly_return.reset(token)
        if handled:
            ctx.check()
            if handoff.stamp and handoff.stamp!=_window_stamp(ctx):
                game,epoch,count=handoff.stamp
                if (count==ctx.delivered and ctx.phase==original and handoff.scope==menu_recovery._scope(ctx)
                        and proof.seen and not proof.disputed and getattr(ctx.stop,"monthly_attempted",False)
                        and not ctx.claim_attempted and _accepted_shift(ctx,game,epoch) and menu_recovery._ready(ctx)):
                    # 领后核号已完成，只读新位置的菜单。不得再进入领取栈或重按返回。
                    arrival.require_menu(ctx,observe_only=True)
                    ctx.check()
                    if (ctx.delivered==count and ctx.same_window_after_shift(game,epoch)
                            and handoff.scope==menu_recovery._scope(ctx) and menu_recovery._ready(ctx)):
                        handoff.stamp=_window_stamp(ctx)
            if handoff.stamp!=_window_stamp(ctx) or ctx.phase!=original or ctx.focus_pending.is_set():
                incidents.signal(ctx,"blocked")
                raise vision.ResourcePrompt("月卡已领取，待办核号未交接，已停止后续任务")
            return proof.seen
    origin=menu_recovery._scope(ctx)
    monthly=ctx.auto_monthly
    story=getattr(ctx,"story_allowed",False)
    ctx.auto_monthly=ctx.story_allowed=False
    try:
        arrival.require_menu(ctx,observe_only=True,reuse=True)
        if not menu_recovery._ready(ctx) or origin!=menu_recovery._scope(ctx):
            incidents.signal(ctx,"blocked")
            raise RuntimeError("核号前窗口或任务变化，未打开待办")
        ctx._account_pages=True
        try:
            current=_read_pair(ctx,warmup,proof)
            game,epoch=ctx.game,ctx.focus_epoch
        except Exception as error:
            if not ctx.stop.is_set():
                incidents.signal(ctx,"exception",frame=ctx._frame,error=error,
                                 expected="待办事项",text_only=ctx._frame is None)
            raise
        finally:
            ctx._account_pages=False
            ctx._agenda_pending=None
            ctx._frame=ctx._click_observation=None
            ctx.last_frame=0.
        if not current:
            return None
        ctx.check()
        if (origin!=menu_recovery._scope(ctx) or ctx.focus_pending.is_set()
                or (ctx.game is not game or ctx.focus_epoch!=epoch) and not _accepted_shift(ctx,game,epoch)):
            incidents.signal(ctx,"blocked")
            raise RuntimeError("待办核号后原窗口失效，未交接")
        ctx.log("待办 UID 连续两帧一致，正在返回主菜单")
        if not menu_recovery.to_menu(ctx,opening=True):
            incidents.signal(ctx,"back",expected="主菜单")
            raise RuntimeError("待办核号后尚未回到主菜单")
        arrival.require_menu(ctx,observe_only=True)
        ctx.check()
        # 返回键已经交给公共导航。若期间只是看护确认的原窗平移，须在新位置重新看见菜单，不重发返回。
        # 月卡领后只接续同步的本次核号。原号冲突、仍有在途票或真实失焦均不能续接。
        if (ctx.game is not game or ctx.focus_epoch!=epoch) and _accepted_shift(ctx,game,epoch):
            if returning and (not getattr(ctx.stop,"monthly_attempted",False) or ctx.claim_attempted
                              or pending.proof is not proof or proof.seen!=current):
                incidents.signal(ctx,"receipt",frame=ctx._frame)
                raise vision.ResourcePrompt("月卡领后账号或原回执未核实，未继续")
            game,epoch=ctx.game,ctx.focus_epoch
            if ctx._frame is None or ctx.frame_epoch!=epoch:
                arrival.require_menu(ctx,observe_only=True)
                ctx.check()
        if (ctx.game is not game or epoch!=ctx.focus_epoch or ctx.focus_pending.is_set()
                or origin!=menu_recovery._scope(ctx) or not menu_recovery._ready(ctx)):
            incidents.signal(ctx,"blocked")
            raise RuntimeError("待办返回期间窗口、焦点或任务发生变化，未交接账号")
        if returning:
            pending.stamp=_window_stamp(ctx)
            pending.scope=origin
        ctx.log("已从待办返回原窗口主菜单，继续核对任务归属")
        return current
    finally:
        ctx.auto_monthly=monthly
        ctx.story_allowed=story
        ctx.phase=original
