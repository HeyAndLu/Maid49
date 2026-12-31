"""峰值计时结束后的成绩页、按份减量和原票单份结算。过场只观察，未领取不能当作已付款。"""
from dataclasses import dataclass
import re
import time

from modules.control.vision import position,vision
from modules.coffee import coffee_locate as locate,coffee_station as station
from modules.coffee import coffee_targets as targets
from modules.coffee.coffee_clicks import ReadChecks, send
from modules.coffee.coffee_counter import _counter, _paused, _stage
from modules.coffee.coffee_modes import _valid
from modules.recovery import clicks, restart, retrying


# 国服 1080p 峰值实机。成绩页继续点在提示上方空白，不落入下一页的三按钮行。
_CONTINUE=vision.Label("成绩继续",960,926)
_LESS=vision.Label("减少份数",796,524)
_SCORE=(("营业完成",(879,169,1041,232)),("经营评分",(895,464,1025,512)),
        ("完成订单数量",(634,624,814,674)),("完成时间",(1118,624,1251,674)),
        ("点击空白处继续",(857,978,1064,1028)))
_REWARD=(("营业完成",(879,169,1041,232)),("获得道具",(895,382,1025,432)))
_RISK=("营业失败","是否","取消","确定","确认","支付","购买","补充","充值","不足","双倍","放弃",
       "再次领取","重新开始","暂停中","结束经营","退出经营","继续制作","重置","竞秘","规则说明")
_TIMER=re.compile(r"[0-9][:：][0-5][0-9]")


@dataclass(frozen=True,eq=False)
class _Mark:
    """绑定动作之前的输入序号。点过一次或更换原窗、票据、步骤后不能再用。"""
    ticket:object
    game:object
    epoch:int
    delivered:int
    source:object
    step:str
    count:int
    total:int
    deadline:float


@dataclass(frozen=True)
class _Reward:
    count:int
    total:int
    price:int
    point:object


def _labels(page,frame,fields):
    """整页原文在指定区域唯一。整页漏字时才用同帧独立小框，不覆盖冲突。"""
    absent=[]
    for name,box in fields:
        found=[t for t in page.labels if t.text==name]
        if len(found)>1 or found and not position.inside(found[0].x,found[0].y,box):
            return False
        if not locate.caption(page,(name,),box,frame=frame):
            absent.append((name,box))
    if not absent:
        return True
    rows=vision.words_at(frame,*(box for _,box in absent))
    if len(rows)!=len(absent):
        return False
    for (name,box),row in zip(absent,rows):
        text,score=locate.review_word(frame,box,row,(name,))
        if text!=name or not locate.readable(score):
            return False
    return True


def _clock(page):
    return any(position.inside(t.x,t.y,(890,17,1030,91)) and _TIMER.fullmatch(vision.decimal_text(t.text)) for t in page.labels)


def _terminal(frame):
    """标题独立于倒计时移动。这里只能否决制作，进入成绩仍需整页实证。"""
    return locate.local_text(frame,("营业完成","营业失败","营业结束"),_SCORE[0][1])


def stopped(frame):
    """只用于撤销旧货架或空格的临按。非零时钟可能透出，不能遮掉移位的终局标题。"""
    rows=vision.words_at(frame,(910,26,1009,78),(883,175,1034,223))
    timer=vision.decimal_text(rows[0][0]) if rows else ""
    if not _TIMER.fullmatch(timer):
        timer=station.timer(frame)
    return bool(timer in ("0:00","0：00")
                or len(rows)>1 and rows[1][0] in ("营业完成","营业失败","营业结束") and locate.readable(rows[1][1])
                or _terminal(frame))


def _clear(page):
    return not (page.safe().blocking_notice() or page.has(*_RISK) or _clock(page))


@locate.memo_page
def _score(page,frame):
    return (_clear(page) and not page.has("领取","跳过","退出","重新挑战","消耗","获得道具")
            and _labels(page,frame,_SCORE))


def _minus_shape(frame,move):
    """减号需有可用亮横笔、上下空档及两侧圆边。排除灰态、加号或动画残影。"""
    # 至 6 的鼠标盖住横笔右半边。左半边和两侧圆边仍可见，
    # 加号的上竖笔不受指针遮挡。份数是否大于一另由同帧报价决定。
    crop=locate.area(frame,(769,498,823,552),move)
    if crop is None:
        return False
    light=crop.min(axis=2)>135
    return bool((light[21:33,15:26].sum(axis=1)>=9).sum()>=2
                and light[15:22,24:29].mean()<.25
                and light[15:39,:10].sum()>=8 and light[15:39,-10:].sum()>=8)


@locate.memo_frame
def _minus(frame):
    """减号在加号左侧。独立寻找圆环和横笔，不按扩大矩形的中心或相邻加号。"""
    found=[]
    for x,y in station._circles(frame,(766,493,826,555),38,53):
        if position.near(x,y,796,524) and _minus_shape(frame,(x-796,y-524)):
            found.append((x,y))
    if not found:
        # 指针可切断右侧圆边。沿实测左半横笔找候选，按同一套圆边、上方空白排除加号。
        import cv2,numpy as np
        l,t,r,b=position.expand((769,498,823,552))
        ink=np.uint8(frame[t:b,l:r].min(axis=2)>135)
        lines=cv2.morphologyEx(ink,cv2.MORPH_OPEN,np.ones((1,9),np.uint8))
        for a,v,w,h,_ in cv2.connectedComponentsWithStats(lines)[2][1:].tolist():
            if not (9<=w<=32 and 2<=h<=9):
                continue
            # 取横笔的左端对齐原图左半笔画起点，指针覆盖右半边不会使中心移向加号。
            x,y=l+a+12,t+v+h//2
            if position.near(x,y,796,524) and _minus_shape(frame,(x-796,y-524)):
                found.append((x,y))
    return vision.Label("减少份数",*found[0]) if len(found)==1 else None


def _continue(page,frame,*,requested=None):
    if not _score(page,frame):
        return None
    name,box=_SCORE[-1]
    footer=locate.caption(page,(name,),box,frame=frame)
    if not footer or not footer.bounds:
        return None
    point=locate.point(960,926,locate.offset(footer,960,1004))
    if not point:
        return None
    # 已验证的继续空白在提示正上方。只取提示字宽和一行字高内的安全带，两点均不得压到文字。
    l,t,r,b=footer.bounds
    for x,y in ((point,) if requested is None or point==requested else (point,requested)):
        if (not l<=x<r or not y<t or abs(y-point[1])*2>b-t
                or any(tag.bounds and tag.bounds[0]<=x<tag.bounds[2] and tag.bounds[1]<=y<tag.bounds[3]
                       for tag in page.labels)):
            return None
    return vision.Label(_CONTINUE.text,*point)


@locate.memo_page
def _reward(page,frame):
    """峰值第二层没有经营评分。核对完整三按钮、票价前缀、行程说明和独立份数、金额。"""
    if (not _clear(page) or page.has("点击空白","完成订单数量","完成时间","经营评分","领取全部")
            or not _labels(page,frame,_REWARD)):
        return None
    point=targets._claim_layout(page,frame)
    if not point or point.layout!=targets._THREE_X:
        return None
    portions=targets._portions(page,frame)
    if not portions:
        return None
    count,total=portions
    wording=any("空闲行程" in t.text and "领取" in t.text and locate.readable(t.confidence)
                and position.inside(t.x,t.y,(845,616,1075,676)) for t in page.labels)
    if not wording and not any("空闲行程" in s and "领取" in s and locate.readable(q) for s,q in
                               vision.words_at(frame,(745,623,1174,667),(753,626,1168,662))) and not targets._travel_note(frame):
        return None
    anchor=targets._price_anchor(page,frame,point)
    if anchor is None:
        return None
    dx,dy=anchor
    if (not position.near(dx,dy,0,0) or 937+dy>=point.y
            or not (0<=1200+dx<1400+dx<=frame.shape[1] and 0<=912+dy<frame.shape[0])):
        return None
    line=[t for t in page.labels if 1200+dx<t.x<1400+dx and 912+dy<t.y<962+dy and t.confidence>=.55]
    captions=[t for t in line if t.text.startswith("消耗")]
    if len(captions)>1:
        return None
    if not captions:
        boxes=((1234+dx,917+dy,1309+dx,956+dy),(1238+dx,920+dy,1306+dx,954+dy))
        if not targets._cost_prefix(frame,boxes,vision.words_at(frame,*boxes)):
            return None
    # 实际费用行独立定位。原三框跟随价签，不能把白色票根当成十位。
    digits,_=targets._charge_digits(page,frame,point,dx,dy,peak=True)
    if not digits or any(n!=digits for t in line if t.text.isdecimal() or t in captions
                         for n in re.findall("[0-9]+",vision.decimal_text(t.text))):
        return None
    return _Reward(count,total,int(digits),point)


def _match(ctx,mark):
    if (not isinstance(mark,_Mark) or ctx.task_id!="peak" or mark.ticket is not vars(ctx).get("coffee_ticket")
            or mark.ticket.name!="peak" or mark.ticket.level is not None or ctx.game is not mark.game
            or ctx.focus_epoch!=mark.epoch or ctx.frame_epoch!=mark.epoch or ctx.focus_pending.is_set()
            or ctx.delivered!=mark.delivered or time.monotonic()>=mark.deadline):
        return False
    targets.authorize(ctx,mark.ticket)
    return True


def button(ctx,frame,*,point=None):
    """给业务原帧和看护临按帧共用。始终检查给定帧，不用上一次订单或标记代替实时画面。"""
    state=vars(ctx)
    mark=state.get("_peak_adjust")
    if (ctx.phase!="coffee_play" or not _valid(frame) or not _match(ctx,mark)
            or mark.source is not state.get("_frame") or state.get("_sent") is not True
            or not targets._unclaimed(ctx) or ctx._committing or ctx._watch.held.active
            or any(state.get(k) is not None for k in ("_coffee_choice","_brewing","_peak_one",
                       "_coffee_ending","_coffee_leaving","_coffee_recovery","_return_intent"))):
        return None
    page=vision.recognized(frame).safe()
    if mark.step==_CONTINUE.text and mark.count==mark.total==0:
        return _continue(page,frame,requested=point)
    if mark.step==_LESS.text and 1<mark.count<=mark.total:
        batch=_reward(page,frame)
        if (batch and (batch.count,batch.total)==(mark.count,mark.total)
                and batch.price==mark.count*mark.ticket.cost and (button:=_minus(frame))):
            # 直径 38～53 的唯一减号，最小半径扣去圆边后，原点仍须在内圆。
            if point is None or (point[0]-button.x)**2+(point[1]-button.y)**2<=(38//2-4)**2:
                return button
    return None


def read_total(ctx,ticket):
    """只为重读报价保留原分母和已发序号。移动前的图片、坐标和未发动作都不能作为临按证据。"""
    mark=vars(ctx).get("_peak_one")
    if (not isinstance(mark,_Mark) or mark.ticket is not ticket or ticket.name!="peak"
            or ctx.task_id!="peak" or mark.step!="单份" or mark.count!=1 or mark.total<1
            or mark.delivered!=ctx.delivered or time.monotonic()>=mark.deadline
            or vars(ctx).get("_peak_adjust") is not None or ctx._sent is not True
            or not ctx.same_window_after_shift(mark.game,mark.epoch)):
        raise RuntimeError("峰值单份原意图与本次回读不符")
    return mark.total


def bind_single(ctx,ticket,frame):
    """调用者已核过新代次两张完整的单份报价，按新图重建一次性领取位置。"""
    if frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
        raise RuntimeError("重读峰值单份的当前画面已失效")
    total=read_total(ctx,ticket)
    mark=ctx._peak_one
    ctx._peak_one=_Mark(ticket,ctx.game,ctx.focus_epoch,ctx.delivered,frame,"单份",1,total,mark.deadline)
    claim_total(ctx,ticket)


def claim_total(ctx,ticket):
    """日常沿用原 1/1。峰值领取必须绑定本次明确读到的 1/N，且自该页起没有其他输入。"""
    if ticket.name!="peak":
        return None
    mark=vars(ctx).get("_peak_one")
    if (not _match(ctx,mark) or mark.ticket is not ticket or mark.step!="单份" or mark.count!=1
            or mark.total<1 or vars(ctx).get("_peak_adjust") is not None):
        raise RuntimeError("峰值单份与原票或本次调整回执不符，未按领取")
    return mark.total


def single(page,frame,cost,total):
    """临按仍要求同一个分母、一份、实读费用等于原票单价，拒绝默认全领。"""
    batch=_reward(page,frame)
    if not batch:
        return None
    if batch.count!=1 or batch.total!=total or batch.price!=cost:
        raise RuntimeError("峰值奖励份数或实际单价已改变，未按领取")
    return batch


class Finished(Exception):
    """只把已出现的峰值结算交还原局。穿过工位的 finally，先松键、撤订单再处理成绩。"""


def _ended(page):
    return bool(page and not _paused(page) and not page.has("营业失败","竞秘","是否结束")
                and (locate.caption(page,("营业完成",),_SCORE[0][1])
                     or page.has("营业完成") and page.has("经营评分","获得道具","领取奖励","点击空白处继续")
                     or page.has("完成订单数量") and page.has("完成时间") and page.has("点击空白处继续")))


def _handoff(ctx):
    ticket=ctx.coffee_ticket
    targets.authorize(ctx,ticket)
    if ticket.name!="peak" or not targets._unclaimed(ctx) or ctx._sent is not True:
        raise RuntimeError("峰值终局没有原票或领取状态不明，保留待核")
    raise Finished(ticket)


def watch(ctx,frame,page=None,*,missing=False,deadline=None):
    """已见真实工位后，倒计时和工位同时消失只作候选过场。读到真实成绩才交接，工位恢复则重新取帧。"""
    ticket=vars(ctx).get("coffee_ticket")
    if (ctx.task_id!="peak" or ctx.phase!="coffee_play" or ticket is None or ticket.name!="peak"
            or not targets._unclaimed(ctx) or ctx._sent is not True):
        return False
    if _ended(page) or (page and frame is not None and page.has("领取奖励","点击空白处继续")
                        and (_score(page,frame) or _reward(page,frame))):
        _handoff(ctx)
    if not missing or vars(ctx).get("_peak_board") is not ticket:
        return False
    ctx.check()
    if ctx._watch.held.active or ctx._committing or vars(ctx).get("_coffee_choice") is not None:
        return False
    limit=min(ctx.end,time.monotonic()+18)
    checks=ReadChecks(ctx,min(limit,deadline) if deadline is not None else limit)
    next_full=0.
    waiting=False
    while time.monotonic()<checks.deadline:
        checks.verify(ctx)
        if frame is not None and frame is ctx._frame and ctx.frame_epoch==ctx.focus_epoch:
            # 影片不包含制作台、倒计时和订单。保留原票，只快读终局标题和计时器，间隔核对全页。
            rows=vision.words_at(frame,(910,26,1009,78),(883,175,1034,223),(860,981,1060,1026))
            timer=vision.decimal_text(rows[0][0]).replace("：",":") if rows else ""
            if not _TIMER.fullmatch(timer):
                timer=(station.timer(frame) or "").replace("：",":")
            if not _TIMER.fullmatch(timer) and page is not None and _clock(page):
                timer=next(vision.decimal_text(t.text).replace("：",":") for t in page.labels
                           if position.inside(t.x,t.y,(890,17,1030,91)) and _TIMER.fullmatch(vision.decimal_text(t.text)))
            active=bool(_TIMER.fullmatch(timer) and timer!="0:00")
            hint=(any(s in ("营业完成","营业失败","营业结束","点击空白处继续") for s,q in rows[1:])
                  or bool(_terminal(frame)))
            if active and not hint and (not waiting or _counter(frame)):
                return waiting
            if page is not None or hint or time.monotonic()>=next_full:
                # 快读工位不含完整终页。已有标题线索时在同一帧重核成绩、奖励和遮挡。
                view=page if page is not None and not hint else vision.recognized(frame).safe()
                next_full=time.monotonic()+1.25
                if _ended(view) or hint and (_score(view,frame) or _reward(view,frame)):
                    _handoff(ctx)
                if targets.failed(view):
                    restart.fail(ctx,"coffee_failed",frame=frame,observed="结算")
                if _paused(view) or view.blocking_notice() or view.has("购买","充值","是否","支付","开始制作","确定"):
                    if waiting:
                        raise RuntimeError("峰值过场出现其他界面，原票保留待核")
                    return False
                if not hint and timer!="0:00" and not view.has("0:00","0：00") and (_clock(view) or _stage(view)):
                    return waiting
        waiting=True
        page=None
        ctx._coffee_panel=None
        remaining=checks.deadline-time.monotonic()
        if remaining<=.16:
            break
        ctx.wait(.16)
        frame=retrying.observe(ctx)
    checks.verify(ctx)
    restart.fail(ctx,"coffee_transition",frame=frame,expected="结算")


def _submit(ctx,mark,checks):
    """普通步骤也只发一次。临按明确撤权且送达数未变才允许按公共延迟重取同一步。"""
    from modules.control import screen_guard
    checks.verify(ctx)
    prior=vars(ctx).get("_last_click")
    ctx._peak_adjust=mark
    try:
        button_now=button(ctx,mark.source)
        if not button_now:
            raise screen_guard.NavChanged("峰值当前按钮未核实，未点击")
        send(ctx,(button_now.x,button_now.y))
    except (screen_guard.NavChanged,screen_guard.FrameUnclear,vision.TimedOverlay,retrying.FrameChanged) as error:
        action=vars(ctx).get("_last_click")
        if (ctx.delivered!=mark.delivered or ctx._committing or ctx._watch.held.active or ctx.focus_pending.is_set()
                or not ctx.same_read_scope(mark.game,mark.epoch) or ctx.coffee_ticket is not mark.ticket
                or action is not prior and not clicks.unsent(ctx,action)
                or getattr(action,"uncertain",False) or getattr(action,"requested",False)):
            raise
        reason=error
    else:
        return True
    finally:
        ctx._peak_adjust=None
    if not checks.reread(ctx,"motion",vars(ctx).get("_frame"),error=reason,pending=True):
        raise RuntimeError("峰值成绩或减号临按未核实，已保留本局") from reason
    return False


def settle(ctx,ticket):
    """成绩仅继续一次。每次减号都要看到同一分母、恰减一份和更新后的实价，才可能进行下一步。"""
    clicks.cancel_retry(ctx)
    ctx.check()
    targets.authorize(ctx,ticket)
    if (ticket.name!="peak" or ctx.phase!="coffee_play" or ctx._sent is not True or not targets._unclaimed(ctx)
            or ctx._watch.held.active or ctx._committing
            or any(vars(ctx).get(k) is not None for k in ("_peak_adjust","_peak_one","_brewing","_coffee_choice"))):
        raise RuntimeError("峰值成绩与原局不符，未操作")
    ctx._coffee_panel=None
    end=min(ctx.end,time.monotonic()+65)
    checks=ReadChecks(ctx,end)
    pending=previous=None
    continued=False
    total=None
    expected=None
    ctx.log("峰值营业结束，核实成绩和本局单份报价")
    while time.monotonic()<end:
        checks.verify(ctx)
        targets.authorize(ctx,ticket)
        if ctx._sent is not True or not targets._unclaimed(ctx):
            raise RuntimeError("峰值领取状态已变化，未重复操作")
        ctx.wait(.10)
        frame=retrying.observe(ctx)
        checks.verify(ctx)
        mark=None
        if frame is not None and frame is ctx._frame and ctx.frame_epoch==ctx.focus_epoch:
            page=vision.recognized(frame).safe()
            if page.blocking_notice() or page.has(*_RISK):
                clicks.failed(ctx,"blocked",frame=frame,pending=True)
                raise RuntimeError("峰值成绩被其他界面覆盖，未继续")
            if _clock(page):
                # 计时器最后一帧可能与标题重叠。两层识别都不能在计时器彻底消失前授权输入。
                pass
            elif not continued and total is None and _score(page,frame):
                mark=_Mark(ticket,ctx.game,ctx.focus_epoch,ctx.delivered,frame,_CONTINUE.text,0,0,end)
            elif batch:=_reward(page,frame):
                n,limit=batch.count,batch.total
                if (total is not None and limit!=total or expected is not None
                        and n!=expected and not (pending and n==pending.count)):
                    clicks.failed(ctx,"coffee_claim",frame=frame,pending=True)
                    raise RuntimeError("峰值可领份数或减量结果与本局不符，未领取")
                # 前一份数、前一总价或旧成绩仍在淡出时只观察，绝不重发已送达的动作。
                if (expected is None or n==expected) and batch.price==ticket.cost*n:
                    step=_LESS.text if n>1 else "单份"
                    if n==1 or _minus(frame):
                        mark=_Mark(ticket,ctx.game,ctx.focus_epoch,ctx.delivered,frame,step,n,limit,end)
        if mark is None:
            previous=None
            if time.monotonic()-checks.origin.at>=2.4 and not checks.reread(
                    ctx,"coffee_claim",frame,pending=True):
                break
            continue
        if (not previous or previous.source is frame or previous.game is not mark.game or previous.epoch!=mark.epoch
                or (previous.step,previous.count,previous.total)!=
                (mark.step,mark.count,mark.total)):
            previous=mark
            if ctx.energy_session.verify_account(ctx)!=ticket.owner:
                raise RuntimeError("峰值成绩与原账号不符，未继续")
            continue
        checks.verify(ctx)
        if time.monotonic()>=end:
            break
        if pending:
            if (pending.delivered+1!=ctx.delivered or pending.ticket is not ticket
                    or not clicks.confirm(ctx,frame=frame)):
                clicks.failed(ctx,"receipt",frame=frame,pending=True,can_repeat=False)
                raise RuntimeError("峰值调整送达次数不明，未继续")
            pending=None
            # 上一层已经由新份数或奖励页核销。下一次减量另核实价，不沿用回执等待权限。
            checks=ReadChecks(ctx,end)
        if mark.count:
            total=mark.total
            expected=mark.count
        if mark.step=="单份":
            ctx._peak_one=mark
            try:
                return targets.claim(ctx,page,frame)
            finally:
                ctx._peak_one=None
        previous=None
        if not _submit(ctx,mark,checks):
            continue
        pending=mark
        if mark.step==_CONTINUE.text:
            continued=True
        else:
            expected=mark.count-1
        checks=ReadChecks(ctx,end,observe_result=True)
    clicks.failed(ctx,"coffee_claim",frame=vars(ctx).get("_frame"),pending=True)
    raise RuntimeError("峰值成绩或单份实价尚未确认，保留本局，未提交领取")
