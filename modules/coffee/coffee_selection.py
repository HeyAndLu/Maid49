"""列表快照、关卡选择、开局前复核与单次开局。"""
from modules.recovery import clicks, incidents, retrying
from modules.coffee.coffee_clicks import Press, ReadChecks, confirm_press, send, send_payment

from dataclasses import dataclass
import time
from modules.control.vision import vision,position
from modules.coffee import coffee_locate as locate
from modules.management.resources import receipts

from modules.coffee.coffee_modes import (
    _TOPICS,
    DAILY,
    PEAK,
    PEAK_LOCKED,
    level_index,
    daily_quote,
    peak_quote,
)
from modules.coffee.coffee_menu import (
    _DIALOG,
    _row,
    row_point,
    _grid,
    _heading,
    _peak_details,
    highlighted,
    inspect_levels,
    daily_start,
    peak_tab,
    menu_page,
)
from modules.coffee.coffee_counter import (
    _read_page,
)


@dataclass(frozen=True)
class _Listing:
    """一次列表观察。包含模式、按钮、行程标价与余额、解锁星级和当前高亮下标。"""
    tag: str
    button: vision.Label | None = None
    quote: tuple | None = None
    levels: tuple = ()
    selected: int | None = None
    name: str = ""
    measured: vision.Label | None = None

    def agrees(self, other):
        """按模式、行、关名、整组星级和报价认同一选择，实际落点另由控制器核对。"""
        return bool(self.same_selection(other) and self.quote and other.quote and self.quote[0]==other.quote[0])

    def same_selection(self,other):
        """只比较列表身份。可用于向另一行移动，不作为开局、扣费或重发凭据。"""
        if (not other or (self.tag,self.levels,self.selected,self.name)!=
                (other.tag,other.levels,other.selected,other.name)
                or not self.button or not other.button):
            return False
        if self.tag==DAILY:
            # 此处只比较同一选择，不签发鼠标。开局用最后完整帧的实测字心，临按另核落点。
            return bool(self.name and self.measured and other.measured
                        and self.measured.text==other.measured.text=="开始制作"
                        and all(position.near(t.x,t.y,1666,933) for t in (self.button,other.button)))
        return (self.tag==PEAK and self.button.text==other.button.text
                and self.button.text in ("开始制作","开始营业")
                and all(position.near(t.x,t.y,1645,940) for t in (self.button,other.button)))


class ListingMoving(RuntimeError):
    """营业列表正处于淡入或切换。仅允许补读，不允许补点关卡或开局。"""


class _QuoteMissing(ListingMoving):
    """列表和目标均已识别，仅当前帧价签或行程不明。不能作为退回主菜单的依据。"""


def _read_again(ctx,checks,error,*,peak):
    frame=vars(ctx).get("_frame")
    if not isinstance(error,_QuoteMissing):
        return checks.reread(ctx,"read",frame,error=error)
    from modules.coffee import coffee_modes
    try:
        issue=coffee_modes.quote_issue(frame,peak=peak) if frame is not None else None
    except Exception:
        # 细分缺项也可能失败。先保留真正缺报价的原帧，再把诊断异常原样交回公共层。
        if not ctx.stop.is_set():
            clicks.failed(ctx,"coffee_quote",frame=frame,error=error,quote_read=False,sent_count=0)
        raise
    detail,flags={
        "wallet":("行程未读全",{"wallet_read":False}),
        "icon":("票券图标未定位",{"ticket_found":False}),
        "digits":("票券旁的数字未读全",{"ticket_found":True}),
        "ok":("同帧补读已有结果，需再核本关",{"wallet_read":True,"ticket_found":True}),
    }.get(issue,("本关实价或行程尚未核实",{}))
    if not checks.reread(ctx,"coffee_quote",frame,error=error,expected="营业列表",observed="营业列表",
                         same_page=True,quote_read=False,**flags):
        raise RuntimeError("已到咖啡营业列表，"+detail+"，停在当前页，未开局") from error
    ctx.log("咖啡列表 · "+detail+"，原页补读")
    return True


def _selected_name(page,frame,selected,levels):
    """以当前高亮的行带和右栏同名为依据。整列关名独立移动时须按完整行序消歧。"""
    import re
    grid=_grid(frame)
    if not grid or grid[1]!=levels:
        return None
    _,dy=grid[0]
    left=(88,_row(0)-36,330,_row(len(levels)-1)+2)
    detail=(542,213,1085,293)
    def names(source):
        return [t for t in source.labels if t.bounds and not t.sample and locate.readable(t.confidence)
                and len(t.text)>=3 and re.search(r"[一-鿿]",t.text)
                and t.text not in ("咖啡工坊",DAILY,PEAK,"开始制作","开始营业")
                and position.inside(t.x,t.y,left)]
    def resolve(rows):
        # 原列表相邻行距约 107。名字还在自己行内时以该行实测中心归属，否则必须完整恢复列顺序。
        if not rows:
            return None
        # 两栏扩展区相交时，右栏可进入左栏的搜索区。仅在右侧同名框与左框实际分离、
        # 且其中一个只属于左栏时剔除右栏副本。两个框都可能属于详情则保留歧义。
        copies=[t for t in rows if position.inside(t.x,t.y,detail)
                and any(a.text==t.text and a.bounds[2]<t.bounds[0]
                        and not position.inside(a.x,a.y,detail) for a in rows)]
        if len(copies)==1:
            rows=[t for t in rows if t is not copies[0]]
        rows=sorted(rows,key=lambda t:t.y)
        baseline=_row(selected)-17
        aligned=[t for t in rows if position.inside(t.x,t.y,(88,baseline,330,baseline))
                 and abs(t.y-(baseline+dy))*2<_row(1)-_row(0)]
        if len(rows)==len(levels) and all(position.inside(t.x,t.y,(88,_row(i)-17,330,_row(i)-17))
                                             for i,t in enumerate(rows)):
            if any(a.bounds[3]>=b.bounds[1] for a,b in zip(rows,rows[1:])):
                return None
            chosen=rows[selected]
            if aligned and (len(aligned)!=1 or aligned[0] is not chosen):
                # 相邻行已移入旧行带。只有整列按相同行距移动才按顺序重定位。
                shifts=[t.y-_row(i) for i,t in enumerate(rows)]
                if max(shifts)-min(shifts)>=(_row(1)-_row(0))//2:
                    return None
        elif len(aligned)==1:
            chosen=aligned[0]
        else:
            return None
        if sum(t.text==chosen.text for t in rows)!=1:
            return None
        # 两列的扩展区可能交叠，必须真有两处独立同名文字，不能让一个框自证。
        right=[t for t in page.labels if t.text==chosen.text and position.inside(t.x,t.y,detail)
               and t.bounds and not chosen.same_detection(t)]
        if len(right)>1:
            return None
        # 右栏与实测左栏必须逐字相同。关名通常不在通用页名表中，不再按按钮门槛筛掉。
        other=right[0] if right and locate.readable(right[0].confidence) else locate.local_text(
            frame,(chosen.text,),detail,similar=False)
        if right and other and not other.same_detection(right[0]):
            return None
        if not other or not other.bounds or other.bounds[0]<=chosen.bounds[2]:
            return None
        return chosen.text
    rows=names(page)
    result=resolve(rows)
    if result:
        return result
    # 端点上的关名要留足整字边距，中心仍由 names 限定。只复核当前行已有的弱原文。
    extra=vision.Page(vision.measured_labels(frame,left))
    weak=[t for t in extra.labels if t.bounds and not locate.readable(t.confidence)
          and position.inside(t.x,t.y,(88,_row(selected)-17,330,_row(selected)-17))
          and any(v.text==t.text and locate.readable(v.confidence) and v.bounds and v.bounds[0]>t.bounds[2]
                  and position.inside(v.x,v.y,detail) for v in page.labels)]
    if len(weak)==1:
        item=weak[0]
        extra=vision.Page(tuple(vision.ocr_review.measured(frame,t,(t.text,),locate.PAGE_MIN)
                                if t is item else t for t in extra.labels))
    for t in names(extra):
        if not any(t.same_detection(old) for old in rows):
            rows.append(t)
    return resolve(rows)


@locate.one_read
def _listing(page, frame, mode, *, view_only=False, read_quote=True):
    """已结清退回列表只查所属页面。真正开局和临按不允许跳过当前报价。"""
    read_quote=read_quote or not view_only
    if page.has(*_DIALOG, "确定", "规则说明", "挑战失败", "点击空白"):
        raise RuntimeError("咖啡工坊有尚未结束的交互，未开局")
    if mode == "peak":
        state,start = _peak_details(page,frame,view_only=view_only)
        if state == PEAK_LOCKED:
            return _Listing(state)
        if state != PEAK:
            raise ListingMoving("没有核实峰值营业页和开始按钮，未开局")
        return _Listing(PEAK, start, peak_quote(frame) if read_quote else None)

    # 文字、亮框与右侧关名必须指向同一关，禁止在切关动画中拿上一关的报价开下一关。
    start = daily_start(page,frame,view_only=view_only)
    levels = inspect_levels(frame)
    selected = highlighted(frame, levels)
    if (not start
            or selected is None or not _heading(page,frame,"咖啡工坊",(75,26,252,103))
            or not _heading(page,frame,DAILY,(80,92,252,164)) or not peak_tab(page,frame)):
        raise ListingMoving("未核实日常营业列表和高亮关卡，未开局")
    name=_selected_name(page,frame,selected,levels)
    if not name:
        raise ListingMoving("列表行序、所选关名与详情未同时确认，未开局")
    button,measured=start
    return _Listing(DAILY,button,daily_quote(frame) if read_quote else None,levels,selected,name,measured)


def _fresh(ctx, frame, button, shot, *, deadline=None, checks=None, opening=False, switching=False):
    """临按重新取证。选关返回新帧，开局返回该帧已核对的完整列表和当前行程。"""
    window,epoch=ctx.game,ctx.focus_epoch
    checks=checks or ReadChecks(ctx,deadline)
    while True:
        checks.verify(ctx)
        if ctx.focus_epoch!=epoch or ctx.game is not window or ctx.focus_pending.is_set():
            if not ctx.same_read_scope(window,epoch):
                raise RuntimeError("营业菜单已切窗，请重新核对关卡")
            # 尚未取得新帧时只允许继续读取，下面在完整列表上再核同窗、同代次。
            frame=None
        try:
            fresh,complete=_fresh_once(ctx,frame,button,shot,switching=switching and not opening)
        except (ListingMoving,retrying.FrameChanged,vision.TimedOverlay) as exc:
            if not _read_again(ctx,checks,exc,peak=shot.tag==PEAK):
                raise
            continue
        checks.verify(ctx)
        if ctx.focus_epoch!=epoch or ctx.game is not window:
            if ctx.same_window_after_shift(window,epoch):
                window,epoch=ctx.game,ctx.focus_epoch
                frame=None
                continue
            raise RuntimeError("营业菜单复核期间已切窗，未点击")
        if ctx.frame_epoch!=epoch or fresh is not ctx._frame:
            raise RuntimeError("营业菜单复核画面已失效，未点击")
        # _fresh_once 已核同一关的完整报价。余额是否够用只在实际签票前判断。
        return complete if opening else fresh


def _fresh_once(ctx,frame,button,shot,*,switching=False):
    """在一张新帧中核对原列表。缺字段可补读，已读到不同档位、星数或报价必须拒绝。"""
    ctx.check()
    fresh=retrying.observe(ctx)
    if fresh is None:
        raise ListingMoving("营业列表暂时过暗，未点击")
    ctx.check()
    # 公共层只在本帧实读到成对确认控件或画面无效时拒绝。不能用中央小框漏读来豁免。
    vision.require_frame(fresh)
    # 旧关名和鼠标附近的相似背景不能代替这一帧的两栏归属。切行也要核实原选中与真实关名。
    switching=switching and ctx.phase=="coffee_select" and shot.tag==DAILY and button and button.text=="营业关卡"
    if shot.tag == DAILY:
        levels=inspect_levels(fresh)
        selected=highlighted(fresh,levels) if levels else None
        quote=daily_quote(fresh)
        if (levels and levels!=shot.levels or selected is not None and selected!=shot.selected
                or quote is not None and shot.quote is not None and quote[0]!=shot.quote[0]):
            incidents.signal(ctx,"wrong_view",frame=fresh,expected="营业列表",sent_count=0,
                             quote_read=quote is not None,target_valid=selected==shot.selected)
            raise RuntimeError("日常营业关卡或报价变化，未点击")
        if not levels or selected is None:
            raise ListingMoving("日常营业关名、星数或高亮尚未齐全，未点击")
        if quote is None and not switching:
            raise _QuoteMissing("日常营业列表已确认，缺本局完整报价")
    else:
        quote=peak_quote(fresh)
        if quote is not None and (not shot.quote or quote[0]!=shot.quote[0]):
            incidents.signal(ctx,"coffee_quote",frame=fresh,expected="营业列表",quote_read=True,sent_count=0)
            raise RuntimeError("峰值营业报价变化，未点击")
        # 峰值开始文字已移动时，在下面的本帧完整列表重定位。旧按钮坐标不作新帧的裁剪依据。
    # 尚未签发本笔票据或移动鼠标。用与输入看护一致的同帧列表检查，
    # 让关名、开始按钮漏字在开票前按组补齐，避免开票后才因整页缺字中断。
    page=menu_page(vision.recognized(fresh),fresh).safe()
    if page.blocking_notice() or page.has(*_DIALOG,"确定","规则说明","挑战失败","点击空白"):
        incidents.signal(ctx,"blocked",frame=fresh,sent_count=0)
        raise vision.ResourcePrompt("营业列表出现额外提示，未继续选关或开局")
    complete=_listing(page,fresh,"peak" if shot.tag==PEAK else "daily",view_only=bool(switching))
    if complete.tag==PEAK_LOCKED:
        raise RuntimeError("峰值营业已锁定，未开局")
    if not complete.button:
        raise ListingMoving("营业列表的开始按钮尚未核实，未开局")
    if not complete.quote and not switching:
        raise _QuoteMissing("已确认营业列表，缺本局完整报价")
    if not (shot.same_selection(complete) if switching and (not shot.quote or not complete.quote)
            else shot.agrees(complete)):
        incidents.signal(ctx,"wrong_view",frame=fresh,expected="营业列表",target_valid=False,sent_count=0)
        raise RuntimeError("营业模式、关名或报价有变化，未开局")
    ctx.check()
    return fresh,complete


def _current(ctx,mode,*,deadline=None,checks=None,choosing=False,level=None,after_row=False):
    """静止列表在开票之前渐进补读。实价、开局按钮和关名始终按原条件核实。"""
    checks=checks or ReadChecks(ctx,deadline)
    while True:
        try:
            if after_row:
                # 原行与目标行都可能是这次已送达切行的真实结果。用最新整页同时复核两种情况，
                # 不再按旧行做第三次单向比对，避免把刚刚生效的高亮和新票价判为错页。
                frame=retrying.observe(ctx)
                if frame is None:
                    raise ListingMoving("切换关卡后列表暂时过暗")
                page=menu_page(vision.recognized(frame),frame).safe()
                vision.require_frame(frame)
                if page.blocking_notice():
                    raise vision.ResourcePrompt("关卡菜单被遮挡，未再次选择")
            else:
                page,frame=_read_page(ctx,transition=True)
            shot=_listing(page,frame,mode,view_only=choosing or after_row)
            if shot.tag!=PEAK_LOCKED and not shot.button:
                raise ListingMoving("关卡列表仍缺少开始按钮，未开局")
            # 明确要切到另一行时，旧关缺价只撤销它的补点资格。目标关和开局始终要求完整实价。
            need_quote=not choosing or mode=="peak" or level_index(shot.levels,mode,level)==shot.selected
            if need_quote and shot.tag!=PEAK_LOCKED and not shot.quote:
                raise _QuoteMissing("关卡列表仍缺少本关报价，未开局")
            checks.verify(ctx)
            if frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
                raise ListingMoving("营业页在核对期间移动，重新取当前列表")
            return shot,frame
        except RuntimeError as exc:
            if not isinstance(exc,(ListingMoving,vision.TimedOverlay)) and not vision.dark_frame(exc):
                raise
            if not _read_again(ctx,checks,exc,peak=mode=="peak"):
                raise ListingMoving("营业列表或报价未能读清，未开局") from exc


def _listing_route(ctx,mode,read,*,selecting=False,level=None):
    """开票前的只读和切行操作。只有重新进入工坊才可重新选择，调用方的开票、开局绝不放入回调。"""
    from modules.session.navigation import activities
    from modules.recovery import menu_recovery
    returning=False
    def visit():
        nonlocal returning
        if returning:
            # 只在正式选行回访时交回原关号或首个零星关意图。开局复核和今日计划不借用旧关缺价分支。
            if selecting and mode=="daily" and ctx.task_id=="coffee":
                activities.prepare(ctx,"coffee",coffee_level=level)
            else:
                activities.prepare(ctx,"peak" if mode=="peak" else "coffee")
        before=ctx.delivered
        try:
            return read(returning)
        except (ListingMoving,retrying.FrameChanged,vision.TimedOverlay) as exc:
            if before!=ctx.delivered:
                # 已切行时所有后继输入须有本次公共许可，绝不从外层读回调重新签发点击。
                clicks.failed(ctx,"motion",error=exc,pending=True)
                raise RuntimeError("选关后结果未明，未重入菜单再次选关") from exc
            returning=True
            raise menu_recovery.Unreadable(str(exc)) from exc
    return menu_recovery.route(ctx,visit)


def select(ctx,mode,level=None):
    """只选择本次指定关或首个零星关。没有开票时，原地补读失败才允许按相同参数重新进入。"""
    return _listing_route(ctx,mode,lambda returning:_select(ctx,mode,level),selecting=True,level=level)


def _select(ctx,mode,level):
    """打开已解锁的指定关，或首个未得星关卡。只选关，返回此关的实际报价与星数；无目标返回空。"""
    from modules.control import screen_guard
    shot,frame=_current(ctx,mode,choosing=True,level=level)
    if mode=="peak":
        return shot
    target=level_index(shot.levels,mode,level)
    if target is None:
        return None
    if shot.selected==target:
        return shot
    # 左侧目标行独立于开局按钮。先等高亮和详情同时切换。
    def current_row(image):
        point=row_point(image,target)
        if point is None:
            raise ListingMoving("当前关卡行尚未定位，未点击")
        return vision.Label("营业关卡",*point)
    mark=current_row(frame)
    ctx.phase="coffee_select"
    checks=ReadChecks(ctx)
    latest=_fresh(ctx,frame,mark,shot,checks=checks,switching=True)
    # 选关仅限原左侧行，不在这里提交开局。
    before=ctx.delivered
    attempt=False
    while True:
        if attempt:
            again,frame=_current(ctx,mode,checks=checks,choosing=True,level=level)
            if not (shot.agrees(again) if shot.quote and again.quote else shot.same_selection(again)):
                raise RuntimeError("重新选关时原高亮、报价或星级已变，未开局")
            latest=_fresh(ctx,frame,current_row(frame),shot if shot.quote else again,checks=checks,switching=True)
        checks.verify(ctx)
        mark=current_row(latest)
        ctx._coffee_row=(shot.levels,shot.selected,target)
        prior=vars(ctx).get("_last_click")
        try:
            press=Press.before(ctx)
            send(ctx,(mark.x,mark.y))
            break
        except (screen_guard.NavChanged,screen_guard.FrameUnclear,vision.TimedOverlay,retrying.FrameChanged) as exc:
            ctx.check()
            action=vars(ctx).get("_last_click")
            if (ctx.delivered!=before or action is prior or not clicks.unsent(ctx,action)
                    or action.point!=(mark.x,mark.y)):
                raise
            ctx._coffee_row=None
            if not checks.reread(ctx,"motion",vars(ctx).get("_frame"),error=exc,level=target+1):
                raise ListingMoving("选关临按时列表一直在变化，尚未开局") from exc
            attempt=True
        finally:
            ctx._coffee_row=None
    def chosen(frame):
        """先看七行中唯一的目标高亮，右侧标题、星级与报价仍须在同帧完整核实。"""
        return highlighted(frame,shot.levels)==target

    # 临按识字和切页回读不属于游戏等候时间，以按后取到的原帧为准。
    selected_at=time.monotonic()
    deadline=min(ctx.end,selected_at+screen_guard.STATIC_NAVIGATION)
    poll=0
    repeated=False
    checks=ReadChecks(ctx,deadline,observe_result=True)
    while time.monotonic()<deadline:
        ctx.wait(.08)
        # 第一帧和每三个样本中的一帧保留完整弹窗检查，其余缺少目标高亮时只补读原位置。
        try:
            page,frame=_read_page(ctx,transition=True,ready=chosen if not checks.number and (poll+1)%3 else None)
        except RuntimeError as exc:
            if not (vision.dark_frame(exc) or isinstance(exc,vision.TimedOverlay)):
                raise
            if not checks.reread(ctx,"read",vars(ctx).get("_frame"),error=exc,level=target+1):
                break
            continue
        poll+=1
        checks.verify(ctx)
        if page is None:
            if ctx.last_frame-selected_at>=2 and not checks.reread(ctx,"read",frame,level=target+1):
                break
            continue
        if page.has(*_DIALOG,"确定"):
            clicks.failed(ctx,"blocked",frame=frame)
            raise RuntimeError("切换营业关卡遇到弹窗，未开局")
        if highlighted(frame,shot.levels)!=target:
            if ctx.last_frame-selected_at<2:
                continue
            if repeated or checks.number>retrying.MAX_RETRIES or not shot.quote or press.epoch!=ctx.focus_epoch:
                if not checks.reread(ctx,"read",frame,level=target+1,can_repeat=False):
                    break
                continue
            # 原高亮、关号、单价、星级和同一解锁行在过场后仍完整出现，才考虑一次补点。
            try:
                old=_listing(page,frame,mode,view_only=True)
            except ListingMoving:
                if not checks.reread(ctx,"read",frame,level=target+1):
                    break
                continue
            if not old.quote or not old.button:
                if not checks.reread(ctx,"read",frame,level=target+1):
                    break
                continue
            if not shot.agrees(old) or level_index(old.levels,mode,level)!=target:
                clicks.failed(ctx,"wrong_view",frame=frame,level=target+1)
                raise RuntimeError("切换后亮框或原关信息冲突，未继续选关")
            clicks.failed(ctx,"same_page",frame=frame,level=target+1,same_page=True)
            press.verify(ctx,frame)
            again,current_frame=_current(ctx,mode,checks=checks,after_row=True)
            if again.selected==target and again.levels==shot.levels and again.quote:
                confirm_press(ctx,current_frame,"coffee_select")
                return again
            if not shot.agrees(again) or level_index(again.levels,mode,level)!=target:
                clicks.failed(ctx,"unstable",frame=current_frame)
                raise RuntimeError("选关回读变化，未继续点击")
            # 上方 _current 也可能用完五轮。超出后只读迟到的原切行结果，不能追加输入。
            if checks.number>retrying.MAX_RETRIES:
                continue
            mark=current_row(current_frame)
            press.verify(ctx,current_frame)
            if time.monotonic()>=deadline:
                break
            if press.epoch!=ctx.focus_epoch:
                continue
            ctx._coffee_row=(shot.levels,shot.selected,target)
            try:
                press=press.repeat_navigation(ctx,current_frame,"select",(mark.x,mark.y),deadline)
            finally:
                ctx._coffee_row=None
            selected_at=time.monotonic()
            repeated=True
            # 必须绑定补点后的送达号，但不能为这一行重新获得五轮延时。
            used=checks.number
            checks=ReadChecks(ctx,deadline,observe_result=True)
            checks.number=used
            continue
        try:
            current=_listing(page,frame,mode,view_only=True)
        except ListingMoving:
            # 实机切换常先移动左栏边框，右侧关卡标题稍晚。等待两处指向同一项。
            if ctx.last_frame-selected_at>=2 and not checks.reread(ctx,"read",frame,level=target+1):
                break
            continue
        if current.levels!=shot.levels:
            clicks.failed(ctx,"wrong_view",frame=frame,level=target+1)
            raise RuntimeError("关卡开放状态已变，未开局")
        if current.selected==target and current.quote:
            confirm_press(ctx,frame,"coffee_select")
            return current
        if ctx.last_frame-selected_at>=2 and not checks.reread(ctx,"read",frame,level=target+1):
            break
    clicks.failed(ctx,"wrong_view",level=target+1)
    raise RuntimeError("所选营业关卡或价格未显示，未开局")


def _moved_opening(ctx,original,verify):
    """同一原窗核号中发生纯平移。仅取新代次的两张完整列表，不回菜单、不重新选关。"""
    game,epoch=ctx.game,ctx.focus_epoch
    first=previous=None
    for index in range(2):
        if index:
            ctx.wait(.055)
        verify()
        frame,shot=_fresh_once(ctx,None,None,original)
        verify()
        if (ctx.game is not game or ctx.focus_epoch!=epoch or frame is not ctx._frame
                or ctx.frame_epoch!=epoch or frame is first):
            raise ListingMoving("营业列表重读期间窗口再次移动，原组画面已作废")
        if not shot or not shot.button or not shot.button.bounds or shot.button.sample:
            raise ListingMoving("原关未重定位到完整的实测开始按钮")
        left,top,right,bottom=shot.button.bounds
        if not (left<=shot.button.x<right and top<=shot.button.y<bottom):
            raise ListingMoving("原关开始落点未在本帧实际控件内")
        price,wallet=shot.quote
        if not receipts.valid_price(price) or type(wallet) is not int or not 0<=wallet<=300:
            incidents.signal(ctx,"coffee_quote",frame=frame,wallet_read=type(wallet) is int,sent_count=0)
            raise RuntimeError("核号后本关消耗或行程余额不符，未开局")
        if index:
            if shot.quote!=previous.quote or not previous.agrees(shot):
                raise _QuoteMissing("原关的两张新报价尚不一致")
            return shot,frame,game,epoch
        first,previous=frame,shot


def _begin_opening(ctx,mode,original,cost,deadline):
    """只在 begin 明确报告未签发的原窗平移时重新取证。初读、重读和后续临按共用原五轮额度。"""
    from modules.coffee import daily_coffee
    state=vars(ctx)
    if state.get("energy_session") is None or state.get("ledger") is None:
        incidents.signal(ctx,"receipt",frame=state.get("_frame"),sent_count=0)
        raise RuntimeError("本次营业缺少核号会话或账本，未签发开局")
    scope=receipts._QuoteScope.capture(ctx)
    topic=_TOPICS[mode]
    level=None if original.selected is None else original.selected+1
    owner=state.get("_round_owner")
    closed=state.get("_coffee_failed_closed")
    sent,attempted=state.get("_sent",False),ctx.claim_attempted
    run=state.get("_daily_coffee")
    def plan():
        return (run.mode,run.day,run.route,run.prior,run.settled,run.spent,run.budget) if run else None
    frozen=plan()

    def verify():
        ctx.check()
        if (time.monotonic()>=deadline or scope.phase!="coffee_start" or ctx.phase!=scope.phase
                or scope.budget is None or sent is None or (scope.task=="daily_plan")!=(run is not None)
                or scope.task not in (topic,"daily_plan") or ctx.coffee_cost is not None
                or state.get("_read_budget") is not scope.budget or not scope.unissued(ctx)
                or state.get("_sent",False) is not sent or ctx.claim_attempted is not attempted
                or state.get("_round_owner") is not owner or state.get("_coffee_failed_closed") is not closed
                or state.get("_daily_coffee") is not run or plan()!=frozen
                or any(state.get(k) is not None for k in ("coffee_ticket","cost_token","_coffee_listing",
                          "_coffee_opened","_coffee_prepared","_coffee_intent","_coffee_claim_point","_peak_adjust"))
                or run and (run.ticket is not None or run.settled>=len(run.route)
                            or run.route[run.settled]!=level or run.spent+cost>run.budget)):
            incidents.signal(ctx,"blocked",frame=state.get("_frame"),pending=bool(state.get("_payment")))
            raise RuntimeError("原营业任务、账号、额度、时限或未发状态变化，未继续签发")
        receipts.check_day(ctx)

    current=original
    for number in range(retrying.MAX_RETRIES+1):
        if number:
            verify()
            if not retrying.wait_retry(ctx,number,deadline=deadline,report=False):
                break
            try:
                current,fresh,window,stamp=_moved_opening(ctx,original,verify)
                verify()
                if (ctx.game is not window or ctx.focus_epoch!=stamp or ctx.frame_epoch!=stamp
                        or state.get("_frame") is not fresh):
                    raise ListingMoving("开局签发前画面已作废，需重新读取完整列表")
            except (ListingMoving,vision.TimedOverlay) as exc:
                incidents.signal(ctx,"coffee_quote",frame=state.get("_frame"),error=exc,
                                 expected="营业列表",quote_read=False,sent_count=0)
                continue
            if not ctx.same_window_after_shift(scope.game,scope.epoch):
                raise RuntimeError("核号后没有原窗本代的完整营业列表，未签发")
        if ctx.task_id=="daily_plan":
            if not daily_coffee.active(ctx) or not run.shot or not run.shot.agrees(current):
                raise RuntimeError("今日计划的原关或单价已变化，未开局")
            run.shot,run.epoch=current,ctx.focus_epoch
        game,epoch=ctx.game,ctx.focus_epoch
        price,wallet=current.quote
        if (price!=cost or type(wallet) is not int or not 0<=wallet<=300
                or time.monotonic()>=deadline):
            raise RuntimeError("本次授权单价或原截止时间已失效，未开局")
        if wallet<price:
            # 仍未签发。原窗平移后重取的实读余额也可能已不足，不把这笔送给消费账本。
            return None
        try:
            token=receipts.begin(ctx,topic,wallet,amount=price,level=level)
        except receipts.QuoteMoved:
            # 公共层已经记录了触发帧。此处不清账、不改发送标记，仅承接本次未创建票的同窗移动。
            if ctx.focus_epoch==epoch or not ctx.same_read_scope(game,epoch):
                raise
            verify()
            continue
        return current,token
    raise RuntimeError("原关开局核号重读额度或时间已用尽，未提交")


def _shortage(ctx):
    """只允许未签发、没有待核动作的开局走正常跳过，结束后由任务运行器统一回主菜单。"""
    from modules.management.orchestration import run_history
    receipts.require_settled(ctx)
    run_history.mark_skipped(ctx)
    return "空闲行程不足，已跳过本局"


def _start(ctx, mode, level, cost, *, selected=None):
    """实价单局仅绑定本次选中的关。推关、今日计划和已核失败重开仍须传入原定金额。"""
    automatic=vars(ctx).get("coffee_auto",False)
    if automatic is True:
        if (ctx.task_id!=_TOPICS[mode] or not ctx.paid or cost is not None or ctx.coffee_cost is not None
                or selected is not None):
            raise ValueError("单局营业不能复用推关、重开或其他任务的额度")
    elif automatic is not False or not receipts.valid_price(cost):
        raise ValueError("缺少本局营业授权，未开始制作")
    shot=selected if selected is not None else select(ctx,mode,level)
    if shot is None:
        return "日常营业 · 已开放关卡均有星，未重玩，未开局"
    if shot.tag==PEAK_LOCKED:
        return PEAK_LOCKED+" · 未开局"
    target=shot.selected
    if mode!="peak" and (target is None or level_index(shot.levels,mode,level)!=target):
        raise RuntimeError("选中关卡与本次营业不符，未开局")
    if mode=="daily" and selected is not None and shot.levels[target]!=0:
        # 自动推关仍只开零星关。今日计划允许复打，但必须来自独立的本号本日计划，
        # 下方签发和落点提交还会各核对一次模式、关号、实价和剩余行程。
        from modules.coffee import daily_coffee
        # 指定的已得星单局仅能在公共层持有原票失败退出回执时重签。推关仍锁定原零星列表。
        prior=vars(ctx).get("_coffee_failed_closed")
        bound=vars(ctx).get("_round_owner")
        same=(prior and bound and bound.target==(mode,prior.name,level,cost,tuple(shot.levels))
              and prior.name=="coffee"
              and prior.level==level and prior.cost==cost and prior.owner==ctx.ledger.owner
              and vars(ctx).get("_coffee_original") and ctx._coffee_original.levels==shot.levels)
        if not daily_coffee.active(ctx) and not same:
            raise RuntimeError("推关目标已得星，未重复开局")
    # 只取当前选中行同一帧的实际数值。旧关卡、历史余额和推关预估表都不能替代它。
    if (not shot.quote or not receipts.valid_price(shot.quote[0])
            or type(shot.quote[1]) is not int or not 0<=shot.quote[1]<=300):
        raise RuntimeError("本关消耗或行程余额未核实，未开局")
    if automatic:
        cost=shot.quote[0]
    elif shot.quote[0]!=cost:
        raise RuntimeError("本关实际消耗与原定金额不同，未开局")
    if shot.quote[1]<cost:
        return _shortage(ctx)
    ctx.wait(.055)
    def verify(returning):
        if returning:
            # 自动推关也固定刚才的同一关，不能在退层后跳去另一个零星关。
            again=_select(ctx,mode,target+1 if mode=="daily" else None)
            if not shot.agrees(again):
                raise RuntimeError("重新进入工坊后原关或单价变化，未开局")
        # 选择阶段已经取得首份列表。签发前只再取一张完整新图，对照原关、原星级、单价和足额行程。
        # 退层重新选关也只沿用最初意图，不继承坐标或可用余额。输入看护仍须独立复核。
        ctx.phase = "coffee_start"
        return _fresh(ctx,None,None,shot,opening=True)
    # 不能在重新核号或临按时重置补读计数。开票前沿用本次任务的原截止，开票后仍受看护短限。
    outer=vars(ctx).get("_read_budget")
    ctx._read_budget=outer if outer is not None else [0]
    deadline=ctx.end
    try:
        current=_listing_route(ctx,mode,verify)
        if not current.button or not current.button.bounds:
            clicks.failed(ctx,"coffee_quote",frame=ctx._frame,target_valid=False,sent_count=0)
            raise RuntimeError("原关开局按钮只有取样位置，未签发本局")
        if automatic:
            if ctx.coffee_auto is not True or ctx.coffee_cost is not None or ctx.task_id!=_TOPICS[mode]:
                raise RuntimeError("本次单局授权已变化，未开局")
            ctx.coffee_auto=False
        elif type(ctx.coffee_cost) is not int or ctx.coffee_cost != cost:
            raise RuntimeError("本次确认金额已改变，未开局")
        # 先用掉单次授权，再核对账号和标价。实际输入在按下前写账本并读回，结果不明时禁止重发。
        ctx.coffee_cost = None
        opening=_begin_opening(ctx,mode,current,cost,deadline)
        if opening is None:
            return _shortage(ctx)
        current,ctx.coffee_ticket=opening
        if ctx.coffee_ticket is None:
            raise RuntimeError("未取得本次咖啡开局原票，未开始制作")
        # 连推和自动选关依据零星关卡，人工指定允许重玩。保留本次完整星数，落点复读仍须完全相同。
        ctx._coffee_listing=current
        try:
            ctx.check()
            send_payment(ctx,(current.button.x,current.button.y))
            current=ctx._coffee_listing
        finally:
            ctx._coffee_listing=None
    finally:
        ctx._read_budget=outer
    # 速刷与单局、今日计划共用同一条新开局路径。只记本次落点核实过的第七关三星，
    # 其他关号与模式当场清除这个条件，不能由上局获得提前结束的权限。
    # 本轮开局许可与结算收据分离。只有成功发出开局操作的原执行器可以自动领取。
    from modules.coffee.coffee_clicks import record_round
    action=vars(ctx).get("_last_click")
    ticket=ctx.coffee_ticket
    if (ctx._sent is not True or not ticket or ctx._payment is not ticket or ctx._reward_quote is not None
            or not action or action.phase!="coffee_start" or action.before+1!=ctx.delivered
            or not action.sent_at or action.uncertain or action.retries or action.epoch!=ctx._quote_epoch
            or not any(t is ticket for t in ctx.ledger.pending())):
        clicks.failed(ctx,"receipt",frame=vars(ctx).get("_frame"),pending=True)
        raise RuntimeError("开局未获得同一原票和实际左键送达证明，不签发结算权限")
    record_round(ctx,ticket,action.game,action.epoch,ctx.delivered)
    ctx._coffee_opened=(ticket,action.game)
    ctx._coffee_original=current
    # _play 结束时撤销开局报价。回列表只保留票据与原关身份，不继承旧按钮、行程或坐标。
    ctx._coffee_return=(ctx.coffee_ticket,current.name,current.selected)
    ctx._coffee_delivered=None
    ctx._coffee_before=ctx._coffee_result=ctx._coffee_epoch=None
    ctx._coffee_claim_point=ctx._coffee_refresh=None
    ctx._coffee_failed_closed=None
    ctx._fast_perfect=(mode=="fast" and target==6 and current.levels[target]==3)
    ctx._coffee_first=ctx.coffee_ticket if ctx._fast_perfect else None
    ctx._coffee_chain=0
    ctx._coffee_score=None
    ctx.log("已点击开始营业")
    return None
