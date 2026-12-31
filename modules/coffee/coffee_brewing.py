"""加热和打泡的指针判读、时机控制与回读。"""
from contextlib import ExitStack

from modules.recovery import incidents, restart, retrying

import time
import cv2
import numpy as np
from modules.control.vision import position, vision
from modules.coffee import coffee_locate as locate,coffee_station as station

from modules.coffee.coffee_modes import _valid
from modules.coffee.coffee_counter import (
    _counter,
    _finish,
    _stage,
    _paused,
)


class PointerMoving(RuntimeError):
    """仅表示打发条或指针尚未对准。读图异常和安全拦截不能作为普通瞄准继续。"""


def _band(mask, low, high):
    """传入纵向逐行布尔值及允许的像素厚度区间，返回唯一连续段的起止，不确定则报错。"""
    # 金条扫光会使内部一两行变暗。先排除两条各自足够宽的亮带，再只闭合内断点。
    mask=mask.copy()
    edges=np.flatnonzero(np.diff(np.r_[False,mask,False]))
    if np.count_nonzero(edges[1::2]-edges[::2]>=low)>1:
        raise PointerMoving("出现多条有效亮带，未按键")
    for gap in (1,2):
        starts=np.flatnonzero(mask[:-(gap+1)] & mask[gap+1:])
        for step in range(1,gap+1):
            mask[starts+step]=True
    changes = np.flatnonzero(np.diff(np.r_[False, mask, False]))
    if len(changes) != 2 or not low <= changes[1] - changes[0] <= high:
        raise PointerMoving("目标条缺失或不唯一，停止操作")
    return int(changes[0]), int(changes[1])


def _temperature(frame):
    """读取火候仪表的亮横线及红色刻度纵坐标，返回相对目标高度和当前高度。"""
    if not _valid(frame):
        raise RuntimeError("火候画面无效")
    from modules.coffee import coffee_targets
    return coffee_targets.heat_level(frame)


def _heat_sources(frame):
    """持键之前测得本次布粉标题和计时笔画。计时只取左半，避开一直变化的秒数。"""
    import re
    title=(32,842,171,911)
    clock=station.TIMER[1]
    page=vision.sections(frame,(vision.text_area(title),vision.text_area(clock)))
    sources=[]
    for box,pattern in ((title,"布粉"),(clock,station.CLOCK)):
        labels=[t for t in page.labels if t.bounds and position.inside(t.x,t.y,box)
                and re.fullmatch(pattern,vision.decimal_text(t.text))]
        if len(labels)!=1:
            continue
        x,y,r,b=labels[0].bounds
        if box==clock:
            r=x+(r-x)//2
        if not (0<x<r<1920 and 0<y<b<1080 and r-x>=8 and b-y>=8):
            continue
        tile=frame[y:b,x:r]
        if tile.std()>=8:
            # 时钟模板只留左半，模板中心与完整行中心不同。保留两者的内部偏差，不能拿半行再比整行。
            dx=x+(r-x)//2-labels[0].x
            dy=y+(b-y)//2-labels[0].y
            reference=(box[0]+dx,box[1]+dy,box[2]+dx,box[3]+dy)
            sources.append(((x,y,r,b),reference,tile))
    return sources


def _heat_visible(base,frame,sources):
    """持键期间只做轻量轮廓跟踪。原处丢失时从基准区域找唯一同形，不以移动后的点再次扩区。"""
    for actual,region,tile in sources:
        if vision.same_feature(base,frame,actual,.62):
            return True
        # 实测文字中心可以到达端点，保留整块模板的边距，随后仍按参考框核中心。
        hit=position.find_template(frame,locate.template_area(region,tile),tile,min_score=.72,gap=.06)
        if hit and position.inside(*hit[:2],region):
            return True
    return False


def _interrupted(ctx,stage,picture,error,sent,started):
    """只交出本次中断的判定帧。持键期间由看护暂存引用，不能补拍或用上一张正常图。"""
    if picture is None:
        # 暗帧不进入 ctx._frame。只认控制器在本次采集期间冻结的同窗、同阶段原图。
        history=ctx.run_record
        frames=getattr(history,"_scene_frames",None)
        if frames and getattr(history,"_scene_controller",None) is ctx:
            sample=frames[-1]
            if (sample.diagnostic_only and sample.at>=started and sample.game is ctx.game
                    and sample.epoch==ctx.focus_epoch and sample.phase==ctx.phase and sample.delivered==ctx.delivered):
                picture=sample.image
    ctx._watch.note_block("coffee_transition",picture,error,expected=stage,sent_count=sent,
                          blocked_notice=isinstance(error,vision.TimedOverlay),target_valid=False,can_repeat=False)


def _heat(ctx, frame):
    """按第三步的进度条控制火候，最多 4 秒或 220 帧。动作出错时由持键上下文松开。"""
    from modules.coffee import coffee_targets
    from modules.control import screen_guard
    try:
        target, _ = _temperature(frame)
    except (coffee_targets.HeatMoving,vision.TimedOverlay) as exc:
        # 这里还没按空格。只退回制作循环对准新刻度，按下后的异常由托管器先松开。
        raise screen_guard.BrewMoving("火候目标正在显现，未按空格") from exc
    sources=_heat_sources(frame) if ctx.task_id=="peak" else ()
    if ctx.task_id=="peak" and not sources:
        raise screen_guard.BrewMoving("未定位本帧峰值步骤或计时，未按空格")
    ctx.log(f"火候控制 · 目标 {target}")
    ctx.check()
    deadline = time.monotonic() + 4
    # 起始目标和竖槽在同一帧测得。加热时底色会发亮，槽边被覆盖不代表界面消失。
    move=station.rail(frame)
    rising=False
    game,epoch=ctx.game,ctx.focus_epoch
    before=ctx.delivered
    picture=None
    lost_track=False
    with ExitStack() as holding:
        # 逆序退出，先由托管器松开空格并撤销登记，再交公共诊断。异常退出也不续按。
        holding.callback(ctx._watch.flush_scene)
        holding.enter_context(ctx.hold("space"))
        for _ in range(220):
            ctx.check()
            started=time.monotonic()
            if started > deadline:
                break
            picture=None
            try:
                picture=ctx._fresh_frame(observe_only=True)
                # 平移会使看护先松键。即使同一窗口重新取到了画面，也不能延续半次长按。
                if ctx.game is not game or ctx.focus_epoch!=epoch or ctx.focus_pending.is_set():
                    return
                vision.require_frame(picture)
            except RuntimeError as exc:
                if not (vision.dark_frame(exc) or isinstance(exc,vision.TimedOverlay)):
                    raise
                # 空格已经按下，画面中断时必须立即离开托管区松开。外层只读后继阶段，不补第二次加热。
                _interrupted(ctx,"加热",picture,exc,ctx.delivered-before,started)
                return
            # 峰值会在任意工位直接进片尾。步骤栏和倒计时都退场时先离开持键区松手，
            # 不在持键期间识字或发送其他动作。是否结算仍由外层读取真实标题。
            if ctx.task_id=="peak" and not _heat_visible(frame,picture,sources):
                lost_track=True
                break
            # 仅追踪相对槽底连续抬升的亮区。出现镜头切换而进度稳定时，仍使用原槽。
            track=locate.area(picture,(1268,287,1289,788),move)
            if track is None:
                lost_track=True
                break
            light=track.max(axis=2)
            marked=np.flatnonzero((light>92).sum(axis=1)>=14)
            if not len(marked) or marked[-1]<456:
                # 首帧进度还没亮，或位置确实偏离时才重新找长边。
                actual=station.rail(picture)
                if actual is not None:
                    move=actual
                elif rising:
                    lost_track=True
                    break
                ctx.wait(.012)
                continue
            rising=True
            blank=np.flatnonzero((light<80).sum(axis=1)>=12)
            now=287+int(blank[-1]) if len(blank) else 287
            if now-target<=coffee_targets.HEAT_LEAD:
                return
            ctx.wait(.012)
    if lost_track:
        ctx._check_stop()
        page=vision.recognized(picture).safe()
        if _paused(page):
            restart.fail(ctx,"coffee_pause",frame=picture,expected="加热",paused=True)
        if coffee_targets.failed(page):
            restart.fail(ctx,"coffee_failed",frame=picture,observed="结算")
        if (page.has("布粉","精确火候")
                and not page.has("营业完成","营业失败","营业结束","牛奶打发","选择咖啡豆","杯型")):
            _interrupted(ctx,"加热",picture,None,ctx.delivered-before,started)
        return
    # 空格已按过，无论读数是否完整都交还外层等下一步。不能从头再加热或错过结算。
    incidents.signal(ctx,"coffee_stall",frame=picture,expected="加热",sent_count=ctx.delivered-before,
                     target_valid=False,can_repeat=False)
    ctx.log("火候读数未确认，已松开空格，等本局下一步")


@locate.memo_frame
def _pointer(frame):
    """读取奶泡金条和右指三角形。返回相对纵坐标、允许的中心偏差与箭头尖位置。"""
    if not _valid(frame):
        raise RuntimeError("奶泡画面无效")
    # 只在无中央遮挡的实时时刻读取指针，不能从弹窗后方读取金条。
    vision.require_frame(frame)
    # 金条在 x=1280 左右，白箭头在其左边。长度和轮廓约束排除文字、圆点与多条仪表。
    # 国服 1080p 实读，亮金滑块 BGR 约 138/207/239，深金外沿约 91/135/166。
    # 只从右半条取中心区，左侧指针掠过时不会切断目标。
    move=station.rail(frame)
    bar=locate.area(frame,(1279,273,1293,795),move)
    arrow=locate.area(frame,(1259,283,1268,786),move)
    if bar is None or arrow is None:
        raise PointerMoving("奶泡指针尚未稳定，未按键")
    b,g,r=cv2.split(bar.astype(np.int16))
    gold=((r>200)&(g>163)&(r-g>12)&(g-b>43)).sum(axis=1)>=9
    t,btm=_band(gold,22,88)
    # 指针尖端穿过槽的黑色左边缘。窄竖条能排除动画背景及左侧同色装饰。
    light=(arrow[:,:,1]>222).sum(axis=1)
    points=np.flatnonzero(light>=6)+10
    if not len(points) or points[-1]-points[0]>30:
        raise PointerMoving("奶泡指针尚未稳定，未按键")
    return (t+btm)//2,max(6,(btm-t)//2-3),int(np.median(points))


@locate.memo_frame
def _foam_ring(frame):
    """按 1080p 奶壶徽记的外环读取亮弧占比，若黑底已消失则返回 None。"""
    # 实机圆心约 (1384,798)，半径 49 到 55。排除中间金色图标和半透明外缘。
    move=station.ring(frame)
    center=locate.area(frame,(1348,760,1420,837),move)
    if center is None or np.mean(center.max(axis=2)<75)<.43:
        return None
    x,y=1384+move[0],798+move[1]
    a=np.arange(72)*np.pi/36
    # 第七关实拍徽记直径约 112，实际亮弧在外侧 7 像素内。中心会随外框闪动几像素，
    # 因此按整段径向厚度辨认，不再要求亮弧同时穿过固定的内侧采样点。
    r=np.arange(46,58)[:,None]
    zone=frame[np.rint(y-r*np.cos(a)).astype(int),np.rint(x+r*np.sin(a)).astype(int)]
    bright=(zone[:,:,1]>185)&(zone[:,:,2]>193)
    arc=bright.sum(axis=0)>=4
    # 亮弧从十二点顺时针增长，忽略顶端短指针和孤立反光，填补少量采样缺口。
    vote=arc.astype(np.int8)
    solid=vote+np.roll(vote,1)+np.roll(vote,-1)>=2
    gaps=np.flatnonzero(~solid & ~np.roll(solid,-1) & ~np.roll(solid,-2))
    length=int(gaps[0]) if len(gaps) else len(a)
    return int(length*100/len(a)) if length>4 else 0


def _foam_stage(ctx,frame,*,probe=False):
    """返回当前工位和可交接的结算原页。出杯过场只在局部无后继时减少全屏读字。"""
    from modules.coffee import coffee_targets
    ctx.check()
    if (frame is None or frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch
            or ctx.focus_pending.is_set() or ctx.phase!="coffee_play"):
        return None,None
    clear=vision.clear_frame(frame)
    page=_counter(frame) if clear else None
    if page is None and clear and probe:
        # 与峰值共用终局标题定位。遮挡、结束标题或倒计时归零仍在当前帧完整核实。
        from modules.coffee import coffee_peak
        if station.timer(frame) not in ("0:00","0：00") and not coffee_peak._terminal(frame):
            return None,None
    if page is None:
        page=vision.recognized(frame).safe()
    if _paused(page):
        restart.fail(ctx,"coffee_pause",frame=frame,expected="奶泡",paused=True)
    if coffee_targets.failed(page):
        restart.fail(ctx,"coffee_failed",frame=frame,observed="结算")
    if ctx.task_id=="peak":
        from modules.coffee import coffee_peak
        coffee_peak.watch(ctx,frame,page)
    if _finish(page):
        # 仅移交当前页。原制作循环确认同一画面、代次和原窗，报价与送达仍由结算模块独立核对。
        return "结算",(page,frame)
    if page.blocking_notice() or page.has("购买","补充","支付","消耗","是否","领取"):
        raise RuntimeError("打发后出现其他提示，未继续按键")
    return _stage(page),None


def _released_stage(ctx,frame,pressed,until):
    """已松开空格且打发过场结束后仍未读到任何工位，只补读工位，不重演按键。"""
    ctx._brewing=None
    incidents.signal(ctx,"coffee_transition",frame=frame,expected="奶泡",sent_count=pressed)
    if ctx.task_id=="peak":
        from modules.coffee import coffee_peak
        if coffee_peak.watch(ctx,frame,missing=True,deadline=until):
            return _foam_stage(ctx,vars(ctx).get("_frame"))
    for _ in retrying.read_rounds(ctx,deadline=until,report=False):
        fresh=retrying.observe(ctx)
        stage,result=_foam_stage(ctx,fresh)
        if stage is not None:
            return stage,result
    restart.fail(ctx,"coffee_transition",frame=frame,expected="奶泡",sent_count=pressed)


def _foam(ctx, frame):
    """同一杯按实时亮区打发。进度会回落，下一次机会只取决于当前有效工序和指针。"""
    from modules.control import screen_guard

    # 第七关实机中金条会跟随指针移动；未推进也不要求它先离开旧区。
    # 按后让本次动画走完，再看亮弧与新目标。整步沿用 30 秒保护和外层截止。
    until=min(ctx.end,time.monotonic()+30)
    window,epoch,ticket,initial=ctx.game,ctx.focus_epoch,vars(ctx).get("coffee_ticket"),ctx.delivered
    pressed=0
    previous=None
    last_press=0.
    last_check=next_full=0.
    reported=-1
    missed=0
    moved=False
    full_since=None
    while time.monotonic()<until:
        ctx.check()
        started=time.monotonic()
        frame=next(retrying.samples(ctx,attempts=1,observe_only=True))
        if ctx.focus_epoch!=epoch or ctx.game is not window:
            from modules.coffee.coffee_clicks import same_window,sync_round
            if not ctx.same_read_scope(window,epoch):
                raise RuntimeError("打发期间原窗口变化，未继续按键")
            ctx._brewing=None
            if frame is None:
                ctx.wait(.035)
                continue
            if not same_window(ctx,window,epoch):
                raise RuntimeError("打发未取得原窗口新帧，未继续按键")
            sync_round(ctx)
            window,epoch=ctx.game,ctx.focus_epoch
            moved=False
            continue
        if (ctx.focus_pending.is_set() or ctx.phase!="coffee_play"
                or vars(ctx).get("coffee_ticket") is not ticket or ctx.delivered!=initial+pressed):
            raise RuntimeError("打发期间窗口、原票或已发输入变化，未继续按键")
        if frame is None:
            if reported!=pressed:
                reported=pressed
                _interrupted(ctx,"奶泡",frame,None,pressed,started)
            ctx.wait(.035)
            continue
        ring=_foam_ring(frame)
        now=time.monotonic()
        if ring is not None and ring>=94:
            if full_since is None:
                full_since=now
        else:
            full_since=None
        if ring is None or full_since is not None:
            # 打发结束到出杯有短动画。标题仍在时不按，也不由瞬时满环猜成下一杯。
            if now-last_check>=.38:
                last_check=now
                # 第六关第 8 杯淡出和末杯出杯时都没有新工位。沿用制作主循环的 8 秒交杯期，
                # 期间按原动态节奏等新帧，首次及每 1.25 秒完整查一次，终局或遮挡不等下个周期。
                pouring=ctx.task_id=="coffee" and pressed>0 and now-last_press<8
                probe=pouring and now<next_full
                stage,result=_foam_stage(ctx,frame,probe=probe)
                if not probe:
                    next_full=now+1.25
                if stage in ("咖啡豆","配料","加热","结算"):
                    return result
                if stage is None and pressed and not pouring and now-last_press>=1.1:
                    stage,result=_released_stage(ctx,frame,pressed,until)
                    if stage in ("咖啡豆","配料","加热","结算"):
                        return result
                if full_since is not None and pressed and now-full_since>=.24:
                    return
            ctx.wait(.035)
            continue
        try:
            target,allowance,tip=_pointer(frame)
        except (PointerMoving,vision.TimedOverlay) as exc:
            if isinstance(exc,vision.TimedOverlay) and reported!=pressed:
                reported=pressed
                _interrupted(ctx,"奶泡",frame,exc,pressed,started)
            ctx.wait(.018)
            continue
        delta=abs(tip-target)
        if previous is not None:
            moved=moved or delta>allowance
            elapsed=now-last_press
            # 每次成功约增加三分之一。等待动画起效；未增加时给同一亮窗一次完整反馈时间。
            if elapsed<.36 or ring<previous+12 and elapsed<(.68 if moved else 1.05):
                ctx.wait(.018)
                continue
            if ring>=previous+12:
                ctx.log(f"牛奶打发进度 {ring}% · 继续对准当前亮区")
            else:
                if reported!=pressed:
                    reported=pressed
                    # 本帧已读到未满环、唯一金条和指针。仅进度未确认，不能报成工位消失。
                    # 沿用公共首错原图，保留送达数。下一拍仍用新帧重新瞄准，不补发旧键。
                    ctx._watch.note_block("motion",frame,expected="奶泡",observed="奶泡",sent_count=pressed,
                                          marker_found=True,can_repeat=False)
                ctx.log(f"牛奶打发 · 已发 {pressed} 次，进度 {previous}%→{ring}% · 指针 {tip}，亮区 {target}±{allowance}，重新瞄准")
            previous=None
            continue
        if delta>max(6,allowance*2//3):
            ctx.wait(.012)
            continue
        if time.monotonic()>=until:
            break
        if frame is not ctx._frame or ctx.frame_epoch!=epoch:
            continue
        before=ctx.delivered
        ctx._brewing=("奶泡",frame)
        try:
            ctx.key("space",.055)
        except screen_guard.BrewMoving:
            if ctx.delivered!=before:
                raise RuntimeError("打发按键可能已发出，未沿用本次瞄准")
            missed+=1
            if missed==1:
                ctx.log("奶泡指针已移动 · 跟踪当前亮区")
            ctx.wait(.012)
            continue
        finally:
            ctx._brewing=None
        if ctx.delivered!=before+1:
            raise RuntimeError("打发按键没有唯一发送回执，未再次按键")
        last_press=time.monotonic()
        next_full=0.
        pressed+=1
        previous=ring
        moved=False
        ctx.log(f"牛奶打发 · 第 {pressed} 次按空格，按前进度 {ring}% · 指针 {tip}，亮区 {target}±{allowance}")
        ctx.wait(.21)
    ctx.check()
    # 到达工序时限先看刚才实际参与判断的原图。按前图不冒充最后一次空格的结果。
    last=vars(ctx).get("_frame")
    if last is not None and ctx.last_frame>=last_press and ctx.frame_epoch==ctx.focus_epoch:
        stage,result=_foam_stage(ctx,last)
        if stage in ("结算","咖啡豆") or pressed and stage in ("配料","加热"):
            return result
        incidents.signal(ctx,"coffee_stall",frame=last,expected="奶泡",sent_count=pressed,can_repeat=False)
    else:
        last=None
    follow=retrying.observe(ctx)
    stage,result=_foam_stage(ctx,follow)
    if stage in ("结算","咖啡豆") or pressed and stage in ("配料","加热"):
        return result
    restart.fail(ctx,"coffee_stall",frame=last if last is not None else follow,expected="奶泡",sent_count=pressed)
