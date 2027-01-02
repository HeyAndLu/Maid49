"""国服 1080p 历练补充面板。只认稳定剂，绝不切换到右侧货币。"""
from modules.dungeon import click_result, locating, reading
from modules.recovery import clicks
from modules.recovery import incidents, retrying
from dataclasses import dataclass
import re
import threading
import weakref

from modules.control.vision import position, vision
from modules.management.energy import energy
from modules.dungeon.repeat.quota import Quota


# 历练页标定。两个物品并排，左侧紫瓶，右侧为金色货币。按钮在物品说明下方。
TITLE=(475,270,616,319)
STOCK=(824,506,952,536)
OFFER=(823,565,1089,604)
BACK=(752,740,824,786)
ACCEPT=(1093,740,1167,786)
CANCEL=(789,763)
CONFIRM=(1132,763)
# 单瓶报价固定为 60 点。每段最多补一条精力，即四瓶，库存框最多能读四位十进制数字。
GAIN=60
MAX_BOTTLES=energy.MAX_ENERGY//GAIN
MAX_KEEP=9999


_PANEL=threading.local()
_OFFER_TEXT="消耗1稳定剂补充60精力"


def _panel(frame):
    """在同一张补充页核对标题、正文及左右按钮。只排除本层实测控件，再查其上的额外提示。"""
    if frame is None:
        return None
    if frame.flags.writeable:
        frame.setflags(write=False)
    cached=getattr(_PANEL,"last",None)
    if cached and cached[0]() is frame:
        return cached[1]
    # 包含弹层的左右边和中央风险区。标题、报价及按钮各自仍在原基准区内按 ±150 定位。
    page=vision.sections(frame,(position.expand((420,210,1490,900)),))
    def one(text,region):
        hits=[t for t in page.labels if t.text==text]
        if len(hits)>1 or hits and not position.inside(hits[0].x,hits[0].y,region):
            return None
        if text=="精力补充":
            # 普通页名由下方两键与完整报价或双时钟互证，不能给确认键或金额降分。
            return locating.page_label(page,(text,),region,frame=frame)
        if hits and locating.measured(hits[0]) and .65<=hits[0].confidence<=1:
            return hits[0]
        # 整层弱读只能用同帧同一处实测文字补足，不能把其他位置的同名项消掉。
        item=vision.local_label(frame,(text,),region)
        return item if locating.measured(item) and (not hits or item.same_detection(hits[0])) else None

    title=one("精力补充",TITLE)
    if title is None:
        return None
    back,accept=one("取消",BACK),one("确认",ACCEPT)
    if (not back or not accept or not title.x<back.x<accept.x
            or title.bounds[3]>=min(back.bounds[1],accept.bounds[1])
            or back.bounds[2]>=accept.bounds[0]
            or max(back.bounds[1],accept.bounds[1])>=min(back.bounds[3],accept.bounds[3])):
        return None
    offer=one(_OFFER_TEXT,OFFER)
    if offer is not None:
        # 两枚按钮属于同一行，正文跨过两键的中线。遮住原按钮的另一层确认不能借用底层价签。
        if not (title.bounds[3]<offer.bounds[1] and offer.bounds[3]<min(back.bounds[1],accept.bounds[1])
                and back.bounds[2]<offer.x<accept.bounds[0]
                and offer.bounds[0]<(back.x+accept.x)/2<offer.bounds[2]):
            return None
    else:
        # 缺少单瓶说明时只允许从两只独立恢复时钟证明原预览，永远不能据此用药。
        clocks=sorted((t for t in page.labels if locating.measured(t) and t.confidence>=.72
                       and re.fullmatch(r"[0-9]{2,3}[:：][0-5][0-9][:：][0-5][0-9]",t.text)
                       and title.y<t.y<min(back.y,accept.y)),key=lambda t:t.x)
        if (len(clocks)!=2 or clocks[0].bounds[2]>=clocks[1].bounds[0]
                or not back.x<clocks[0].x<clocks[1].x<accept.x):
            return None
    # 本层的说明本身含“补充”。只排除本次确实读到、位于标题下方的这一行。
    hint=one("选择精力补充方式",(515,318,795,392))
    if hint and not title.y<hint.y<back.y:
        return None
    other=page.without_controls(title,offer,back,accept,hint).safe()
    if other.blocking_notice() or other.has("领取","登录","选择道具","确认","消耗","是否","支付","充值","兑换","取消"):
        raise vision.ResourcePrompt("精力补充上还有其他操作或提示，未按下")
    result=(back,accept,offer)
    _PANEL.last=(weakref.ref(frame),result)
    return result


def control(frame,confirm=False):
    """左右控件都须属于同一层。确认另须有完整的稳定剂说明、原票、实读余额及库存。"""
    panel=_panel(frame)
    if not panel or confirm and panel[2] is None:
        return None
    return panel[1 if confirm else 0]


def preview_title(frame):
    """面板淡入时标题可能先于左右按钮出现。只用于等待，不授权选择物品或确认。"""
    return bool(vision.local_label(frame,("精力补充",),TITLE))


def close_preview(ctx):
    """接回上一次只读刷新留下的精力预览。只可取消，实际返回历练后再交主菜单。"""
    prev=ctx.phase
    ctx.phase="refill_cancel"
    try:
        with click_result.outcome(ctx) as outcome:
            click_result.issue(ctx,control,initial=ctx._frame)
            if retry:=click_result.retry_target(ctx,"dismiss",control):
                _,button=retry
                ctx.click(button.x,button.y)
            def returned(f):
                if preview_title(f) or can_cancel(f):
                    return None
                return energy.followup(f)
            value=retrying.steady_value(ctx,returned,pause=.12)
            if value is not None:
                outcome.confirm(ctx._frame)
                ctx.log(f"已取消精力预览 · 历练实读 {value}/240 · 未补充")
                return ctx._frame
            outcome.fail()
        raise RuntimeError("已取消预览，等待历练页回读")
    finally:
        ctx.phase=prev


def can_cancel(frame):
    """只有实际面板的左侧取消被核实时才可退出。"""
    return control(frame) is not None


def stock(frame,*,strict=False):
    """只复用同一张不可写帧的实读库存。严格复核不能继承较低置信度的读数。"""
    panel=_panel(frame)
    if not panel or panel[2] is None:
        return None
    cached=getattr(_PANEL,"stock",None)
    if cached and cached[0]() is frame and cached[1]==strict:
        return cached[2]
    result=_stock(frame,panel,strict)
    _PANEL.stock=(weakref.ref(frame),strict,result)
    return result


def _stock(frame,panel,strict):
    """正文、两键和卡片白边共同定位左侧稳定剂。绝不按右侧是否够暗挑选左边位置。"""
    back,accept,offer=panel
    # 原中心分别为 (789,763)、(1132,763)、(956,584)。文字增减留白不应带偏整张卡。
    predicted=sorted((back.x-CANCEL[0],accept.x-CONFIRM[0],offer.x-956))[1]
    dy=sorted((back.y-CANCEL[1],accept.y-CONFIRM[1],offer.y-584))[1]
    # 实测稳定剂左边沿宽 4、高 132。以半个字高容纳边框与字框偏差，只在该物品一侧找边。
    jitter=max(4,(offer.bounds[3]-offer.bounds[1])//2)
    lo=max(-position.RADIUS,predicted-jitter)
    hi=min(position.RADIUS,predicted+jitter)
    if lo>hi or abs(dy)>position.RADIUS+jitter:
        return None
    dy=max(-position.RADIUS,min(position.RADIUS,dy))
    strip=frame[393+dy:525+dy,822+lo:826+hi]
    white=(strip.min(2)>160).sum(axis=0)
    levels=white[:-3]+white[1:-2]+white[2:-1]+white[3:]
    edges=[lo+i for i,n in enumerate(levels) if n>=.30*132*4]
    if not edges or any(b-a>4 for a,b in zip(edges,edges[1:])):
        return None
    dx=max(edges,key=lambda x:(levels[x-lo],-abs(x-predicted)))
    left=position.shift((822,393,826,525),dx,dy)
    right=position.shift((969,398,975,512),dx,dy)
    count=position.shift(STOCK,dx,dy)
    if not left or not right or not count:
        return None
    x,y,u,v=right
    if (frame[y:v,x:u].min(2)>160).mean()>.20:
        return None
    l,t,r,b=count
    boxes=(count,(l-7,t-5,r+8,b+4),(l-13,t-6,r+15,b+6))
    def own(label):
        return left[0]<=label.x<right[0] and left[1]<=label.y<lbound
    lbound=t+55
    check=(r"[1-9][0-9]{1,3}",.60) if strict else None
    text=locating.value(frame,boxes,r"(?:0|[1-9][0-9]{0,3})",minimum=.47,reference=STOCK,belongs=own,
                        strict_multi=check)
    return int(text) if text else None



def _meter(frame,box):
    """以弹层实际体力栏为基准。同一栏只接受完整的 /240，漏读按全局容差重新定位。"""
    l,t,r,b=box
    boxes=(box,(l-6,t-4,r+5,b+4),(l-10,t-2,r+6,b+3))
    text=vision.local_value(frame,boxes,r"(?:0|[1-9]\d{0,2})[/／]240",min_score=.65,require_bounds=True,meter_icon=True)
    if text:
        n=int(re.split("[/／]",text)[0])
        if n<=energy.MAX_ENERGY:
            return n


def panel_balance(frame):
    """选择页另有货币栏，数量页仅剩体力，不能沿用历练列表加号左侧的框。"""
    value=_meter(frame,(1634,40,1740,84))
    return energy.local_meter(frame) if value is None else value


def _number(page,frame,box,pattern):
    """按同一语义区域读数。若整行有明确冲突，不按预期值筛掉另一个读数。"""
    values={locating.meter_text(a.text) for a in page.labels if locating.measured(a)
            and a.confidence>.60 and position.inside(a.x,a.y,box)
            and re.fullmatch(pattern,locating.meter_text(a.text))}
    if values:
        return next(iter(values)) if len(values)==1 else None
    l,t,r,b=box
    return vision.local_value(frame,(box,(l-4,t-3,r+4,b+3),(l-8,t-4,r+7,b+4)),pattern,min_score=.60)


def quantity(frame):
    """实机第二层。仅接受选中一瓶稳定剂、产出 60、数量为一且当前体力可读的选择。
    以原始 1080p 数量层为基准。第一层没有稳定剂分数、兑换次数和 60 的物品卡。
    """
    if frame is None:
        return None
    cached=getattr(_PANEL,"quantity",None)
    if cached and cached[0]() is frame:
        return cached[1]
    result=_quantity(frame)
    if not frame.flags.writeable:
        _PANEL.quantity=(weakref.ref(frame),result)
    return result


def _quantity(frame):
    if frame.flags.writeable:
        frame.setflags(write=False)
    page=vision.sections(frame,(position.expand((506,275,1407,797)),))
    def only(text,box):
        hit=locating.unique(page,(text,),box,minimum=vision.PAGE_SCORE)
        return hit if hit and locating.measured(hit) else vision.local_label(frame,(text,),box)
    title=locating.page_label(page,("精力补充",),(547,303,759,377),frame=frame)
    if not title or page.has("支付","购买","充值","兑换货币","是否","不足","登录","已获得"):
        return None
    back=only("取消",(727,678,841,755))
    accept=only("确认",(1067,678,1200,755))
    if not back or not accept or not title.x<back.x<accept.x or not title.y<back.y or abs(back.y-accept.y)>30:
        return None
    # 拉条左端的常量 1 不是所选数量。用卡片分数或“兑换次数”整行识别；冲突时不提交。
    amounts=set()
    for item in page.labels:
        if not (item.confidence>.60 and position.inside(item.x,item.y,(855,562,1064,612))):
            continue
        m=re.fullmatch(r"兑换次数[:：]?(\d{1,4})",item.text.replace(" ",""))
        if m:
            amounts.add(int(m[1]))
    ratio=_number(page,frame,(807,478,896,520),r"\d{1,4}/\d{1,4}")
    count=None
    if ratio:
        chosen,count=map(int,ratio.split("/"))
        amounts.add(chosen)
    if not count and amounts=={1}:
        total=_number(page,frame,(1101,619,1184,661),r"[1-9]\d{0,3}")
        if total:
            count=int(total)
    if amounts!={1} or not count or count>MAX_KEEP:
        return None
    gain=_number(page,frame,(1071,478,1135,520),r"\d{1,4}")
    if not gain or int(gain)!=GAIN:
        return None
    # 两张卡必须是稳定剂和精力。允许药名个别漏字时利用本次紫瓶的颜色与同页兑换关系。
    name=locating.page_label(page,("稳定剂",),(765,513,927,565),frame=frame)
    if not name:
        import cv2
        dx,dy=back.x-789,back.y-718
        tile=frame[402+dy:484+dy,791+dx:889+dx]
        if not tile.size or cv2.countNonZero(cv2.inRange(cv2.cvtColor(tile,cv2.COLOR_BGR2HSV),
                                                      (111,43,95),(167,255,255)))<120:
            return None
    value=_meter(frame,(1792,38,1886,84))
    if value is not None:
        return back,accept,value,count


def select_control(ctx,frame):
    """已确认本轮需要补充时才可打开数量页。第一层从不登记为已用药。"""
    scope=vars(ctx).get("_refill_pick")
    if (not scope or ctx.phase!="refill_pick" or ctx.task_id not in ("repeat","daily_plan")
            or not ctx.paid or scope[0] is not vars(ctx).get("_refill_opening")
            or scope[1]!=ctx.ledger.owner or scope[1]!=ctx.energy_session.key
            or not ctx.same_window_after_shift(*scope[0][:2]) or ctx.ledger.pending()
            or vars(ctx).get("_payment") is not None or getattr(ctx.run_record,"pending",None)):
        return None
    panel=_panel(frame)
    if panel and panel[2] and stock(frame,strict=True)==scope[2]:
        return panel[1]


def _open_quantity(ctx,opening,current):
    """以选药页为普通导航。补点前仍须实见相同选态、库存，出现数量页即撤销上一层点击资格。"""
    from modules.management.energy import panel_click
    ctx.phase="refill_pick"
    ctx._refill_pick=(opening,ctx.energy_session.key,current[1])
    def target(frame):
        label=select_control(ctx,frame)
        return (label.x,label.y) if label else None
    def arrived(frame):
        found=quantity(frame)
        if not found:
            return None
        if found[3]!=current[1] or found[2] not in (current[0],current[0]+1):
            incidents.signal(ctx,"receipt",frame=frame,quote_read=True)
            raise RuntimeError("数量页的库存或体力与刚才选中的稳定剂不同，未兑换")
        return found[2:]
    try:
        source=retrying.require_view(ctx,target,"选中稳定剂的补充方式",initial=ctx._frame)
        _,pair=panel_click.operate(ctx,target(source),source,kind="open",
                                    original=lambda f:not quantity(f) and bool(target(f)),
                                    result=arrived,locate=target,owner=ctx.energy_session.key)
        ctx.log(f"稳定剂数量页 · 1/{pair[1]} 瓶，补充 {GAIN} 点 · 当前 {pair[0]}/240")
        return pair
    finally:
        ctx._refill_pick=None


def _confirm(ctx):
    """确认只复用尚未登记的原票，临按取消旧落点时重取原控件，不再开票。"""
    def locate(frame):
        row=quantity(frame)
        if row and not permitted(ctx,frame):
            incidents.signal(ctx,"receipt",frame=frame)
            raise RuntimeError("原库存、授权或票据已变，未确认本瓶")
        return row[1] if row else None
    click_result.issue(ctx,locate,ticket=vars(ctx).get("_payment"))


def cancel(ctx):
    """仅在原窗口的同一预览和取消键仍完整时，允许一次有回读的取消补点。"""
    ctx.phase="refill_cancel"
    opening=vars(ctx).get("_refill_opening")
    session,ledger=ctx.energy_session,ctx.ledger
    owner=session.key
    image=ctx._frame if ctx.frame_epoch==ctx.focus_epoch else None
    basis=retrying.require_view(ctx,can_cancel,"精力补充页左侧取消",initial=image,attempts=6)
    preview=_panel(basis)
    cancel_button=preview[0]
    initial=None

    def original(frame):
        # 未发重定位和已发复核都须认回原预览。初次取消无需读出库存。
        panel=_panel(frame)
        if (not panel or not preview or not opening or vars(ctx).get("_refill_opening") is not opening
                or not ctx.same_window_after_shift(*opening[:2]) or not owner
                or ctx.energy_session is not session or ctx.ledger is not ledger or owner!=session.key
                or ledger is None and (ctx.task_id!="energy_read" or ctx.paid)
                or ledger is not None and (owner!=ledger.owner or ledger.pending())
                or vars(ctx).get("_payment") is not None or vars(ctx).get("_reward_quote") is not None
                or getattr(ctx.run_record,"pending",None)
                or panel[0].text!=cancel_button.text or (panel[2] is None)!=(preview[2] is None)):
            return None
        return panel[0]

    def unchanged(frame):
        # 双时钟预览没有用药报价，也就没有库存。只认原预览的左侧取消，不能据此确认使用。
        nonlocal initial
        target=original(frame)
        if target and preview[2] is not None and initial is None:
            # 只有原页仍在、确需判断补点时，才比较取消前的库存。首次取消无用药权限。
            initial=stock(basis,strict=True)
        if target and (preview[2] is None or initial is not None and stock(frame,strict=True)==initial):
            return target
        return None
    with click_result.outcome(ctx) as outcome:
        click_result.issue(ctx,original,initial=ctx._frame)
        if retry:=click_result.retry_target(ctx,"dismiss",unchanged):
            _,target=retry
            ctx.click(target.x,target.y)
        value=retrying.steady_value(ctx,lambda frame:None if can_cancel(frame) else energy.followup(frame),pause=.12)
        if value is not None:
            outcome.confirm(ctx._frame)
            return value
        outcome.fail()
    raise RuntimeError("已发出取消补充，未核实返回历练页")


def same_panel(ctx,before):
    """领用前只认原报价代次。已发后允许核准的纯平移延续原票回读，不允许接续旧点。"""
    marker=vars(ctx).get("_refill_opening")
    rebound=vars(ctx).get("_refill_review")
    if rebound is not None:
        ticket,opening,current=rebound
        if (not opening or marker is not opening or vars(ctx).get("_payment") is not ticket
                or ticket.before!=before or not ctx.same_window_after_shift(opening[0],opening[1])):
            return False
        marker=current
    if not marker or marker[2]!=before or ctx.focus_pending.is_set():
        return False
    if marker[0] is ctx.game and marker[1]==ctx.focus_epoch:
        return True
    ticket=vars(ctx).get("_payment")
    return bool(ticket and ticket.name=="refill" and ticket.before==before and vars(ctx).get("_sent") is True
                and vars(ctx).get("_reward_quote") is None and ticket.owner==ctx.ledger.owner==ctx.energy_session.key
                and ticket in ctx.ledger.pending() and ctx.same_window_after_shift(marker[0],marker[1]))


def _recovery_clocks(frame,anchor,before):
    """先用同一面板的实测取消键平移。任一时钟缺字时，同时找回两只完整、独立、左右有序的时钟。"""
    from modules.management.resources import energy_clock as ec
    clocks=((839,681,925,710),(1066,681,1153,710))
    slots=tuple(position.shift(box,anchor.x-CANCEL[0],anchor.y-CANCEL[1]) for box in clocks)
    quick=vision.words_at(frame,*slots) if all(slots) else ()
    def match(rows):
        pair=ec.recovery_pair(rows,before,energy.MAX_ENERGY,ec.TICK)
        if pair:
            return pair
        # 加号按下到开窗之间可能刚好恢复一点。仅当两只钟都支持 +1 时，才补读同帧余额。
        newer=ec.recovery_pair(rows,before+1,energy.MAX_ENERGY,ec.TICK)
        return newer if newer and panel_balance(frame)==before+1 else None
    pair=match(quick)
    if pair:
        return pair
    area=vision.text_area((clocks[0][0],clocks[0][1],clocks[1][2],clocks[1][3]))
    pattern=re.compile(r"[0-9]{2,3}[:：][0-5][0-9][:：][0-5][0-9]")
    found=[item for item in vision.sections(frame,(area,)).labels if pattern.fullmatch(vision.decimal_text(item.text))
           and any(position.inside(item.x,item.y,box) for box in clocks)]
    if len(found)!=2 or not all(locating.measured(item) for item in found):
        return None
    found.sort(key=lambda item:item.x)
    if found[0].bounds[2]>=found[1].bounds[0]:
        return None
    for i,(item,box) in enumerate(zip(found,clocks)):
        l,t,r,b=item.bounds
        if (not position.inside(item.x,item.y,box) or not area[0]<l<r<area[2]
                or not area[1]<t<b<area[3] or b>=anchor.bounds[1]):
            return None
        if quick:
            word,score=quick[i]
            word=vision.decimal_text(word)
            if (score>=.72 and pattern.fullmatch(word)
                    and word.replace("：",":")!=vision.decimal_text(item.text).replace("：",":")):
                return None
    return match([(t.text,t.confidence) for t in found])


def read_clock(ctx,value):
    """独立体力刷新专用。输入历练实读值，返回取消后的余额和可选的同号恢复时刻，不使用稳定剂。"""
    import time
    from modules.management.resources import energy_clock as ec
    from modules.management.resources import receipts
    session=vars(ctx).get("energy_session")
    # 只允许新鲜历练页的手动更新。已满、身份不明、有待核费用或其他业务占用时沿用原实读值。
    if (ctx.task_id!="energy_read" or ctx.paid or value>=energy.MAX_ENERGY or not session
            or session.profile not in ec.TRACKED or not session.key or session.payment or session.plan
            or any(vars(ctx).get(k) for k in ("_payment","cost_token","_reward_quote","_sent","_committing"))
            or vars(ctx).get("ledger") and any(t.name in receipts.CHARGES for t in ctx.ledger.pending())):
        return value,None
    # 这个按钮只有查看权限。完整核对账号后才打开，永远不走选物品、右侧确认或收费处理。
    frame,epoch=ctx._frame,ctx.focus_epoch
    try:
        owner=session.verify_account(ctx,startup=True)
    except ec.AccountUnreadable:
        incidents.signal(ctx,"read")
        # 还没打开补充页。只在缺字时放弃可选的时钟预览，换号、账本异常、F9 和实际输入都不由此处处理。
        owner=None
    if (frame is None or frame is not ctx._frame or epoch!=ctx.focus_epoch
            or ctx.frame_epoch!=epoch or ctx.focus_pending.is_set()):
        # 切换页面后既不能在别的页面点加号，也不能写回切换前的余额。
        raise ec.ReadBalanceAgain("刷新体力时已换页，原数值作废")
    if owner is None:
        ctx.log("本页编号尚未读清，先更新体力，不打开补充页")
        return value,None
    with click_result.outcome(ctx) as outcome:
        before=energy.open_refill(ctx)
        outcome.confirm(ctx._frame)
    epoch=ctx.focus_epoch
    next_at=None
    def clock_pair(frame):
        # 从采集时刻起算，识别按钮和时钟的时间不能推迟游戏下一点。
        stamp=int(time.time()-(time.monotonic()-ctx.last_frame))
        label=control(frame)
        if not label:
            return None
        pair=_recovery_clocks(frame,label,before)
        return (stamp,pair[0]) if pair else None

    # 两只时钟和余额已经按恢复周期交叉验证。只有缺项才补读，不让临界秒跨到第二组。
    result=reading.confirmed(ctx,clock_pair,initial=ctx._frame)
    if result:
        next_at=result[0]+result[1]
    if not same_panel(ctx,before) or epoch!=ctx.focus_epoch:
        # 失焦时原读数作废。只要仍是本号的原预览，可按再次确认过的取消返回。
        next_at=None
        if owner!=session.verify_account(ctx):
            incidents.signal(ctx,"wrong_view")
            raise RuntimeError("精力预览账号发生变化，保留当前界面")
    actual=cancel(ctx)
    if actual not in (before,before+1) or actual>energy.MAX_ENERGY:
        incidents.signal(ctx,"wrong_view")
        raise RuntimeError("取消预览后体力有变化，未使用体力药")
    # 临界秒优先信返回列表的真实数值。只有恰好跨过刚才读到的一点才将锚点顺延一个周期。
    now=int(time.time())
    if next_at and actual==before+1 and next_at<=now+1:
        next_at+=ec.TICK
    # 返回页的整数可能仍是上一秒。保留实读，跨过的一点仅由显示层按原时刻估算。
    if (next_at and actual<energy.MAX_ENERGY and -ec.TICK<next_at-now<=ec.TICK and epoch==ctx.focus_epoch
            and not ctx.focus_pending.is_set() and owner==session.key):
        return actual,(owner,epoch,next_at)
    ctx.log("体力已更新，下一点暂按上次记录估算")
    return actual,None


def _progress(session):
    """同一份余额报价只能用于本行、本次已结数量与原保留量。"""
    return session.completed,session.skipped,session.held,session._allocated_row()


def _daily_allowed(plan,before,used,count,progress):
    """本次可用库存须足以多领至少一份，且不能动用保留量或让体力溢出。"""
    if (type(used) is not int or type(count) is not int or not 0<=used<plan.stabilizers
            or not 0<count<=MAX_KEEP or type(before) is not int or not 0<=before<=energy.MAX_ENERGY):
        return False
    completed,skipped,held,(row,left)=progress
    if row is None or not left:
        return False
    possible=plan.refill_count(before,used=used,stock=count,completed=completed,skipped=skipped,held=held)
    # refill_count 已按本次实读与瓶数比较补充前后的可执行分配，不重复构造同一队列。
    return 0<possible<=min(count,plan.stabilizers-used,(energy.MAX_ENERGY-before)//GAIN)



def permitted(ctx,frame):
    """按控制器 ctx 的任务分别核对日常和独立连刷，返回画面 frame 是否可确认当前这一瓶。"""
    from modules.management.resources import receipts
    ticket=vars(ctx).get("_payment")
    session=vars(ctx).get("energy_session")
    row=quantity(frame)
    if not (ctx.paid and session is not None
            and isinstance(ticket,receipts.Ticket) and ticket.name=="refill" and ticket.amount==GAIN
            and ticket is vars(ctx).get("_reward_quote") and ticket.owner==ctx.ledger.owner==session.key
            and same_panel(ctx,ticket.before) and vars(ctx).get("_sent") is False
            and vars(ctx).get("_quote_epoch")==ctx.focus_epoch and row):
        return False
    # 领用前自然恢复也会改变资格。两条路径均核本图 /240 及原瓶库存，不能沿用打开时余额。
    actual=row[2]
    if actual!=ticket.before:
        if actual==ticket.before+1:
            raise click_result.Requote("临按前精力已恢复，撤回未发的本瓶报价",frame,recovered=actual)
        return False
    if actual+GAIN>energy.MAX_ENERGY:
        return False
    used=vars(ctx).get("stabilizers_used",0)
    if ctx.task_id=="repeat":
        # 移动前与按下前均重读原位选中框、报价和库存。其间少一瓶或多一瓶都不能沿用本次报价。
        quote=vars(ctx).get("_repeat_refill")
        return (type(quote) is _RepeatQuote and quote.ticket is ticket and quote.used==used
                and _bound(ctx,quote.quota,quote.completed)
                and _allowed(quote.quota,ticket.before,quote.keep,quote.segment_used,quote.count)
                and (quote.threshold is None or ticket.before<quote.threshold)
                and quote.count==quote.initial-used
                and row[3]==quote.count)
    # 日常沿用本次明确选择的瓶数，绝不从连刷的保留量推断手动授权。
    quote=vars(ctx).get("_daily_stock")
    if ctx.task_id!="daily_plan" or session.plan is None or not quote:
        return False
    plan,original,expected,count,progress=quote
    return (session.plan is plan and original is ticket and used==expected and _progress(session)==progress
            and row[3]==count and _daily_allowed(plan,ticket.before,used,count,progress))


@dataclass
class RepeatStock:
    """同一连刷任务的保留量、初始库存与累计瓶数。仅阈值模式可跨段用药，实例不写入设置。"""
    keep:int
    threshold_mode:bool
    initial:int|None=None
    used:int=0
    # 未读清或库存不符时，即使取消期间自然恢复到能开战，也不再发起后续补充。
    closed:bool=False

    @property
    def available(self):
        """返回首次读数允许的剩余瓶数，首次未读用空值表示，不能据此确认用药。"""
        if self.closed:
            return 0
        return None if self.initial is None else max(0,self.initial-self.keep-self.used)

    @property
    def limit(self):
        """返回整次阈值连刷的份数硬上限。初始满精力八份，加上每瓶最多两份。"""
        from modules.management.daily_plan.daily_plan import COST, MAX_RUNS
        return MAX_RUNS+max(0,(self.initial or 0)-self.keep)*(GAIN//COST)

    def freeze(self,ctx,count):
        """首次稳定读到库存 count 后固定上限，只给阈值模式的控制器 ctx 增加一次预算，无返回值。"""
        from modules.management.daily_plan.daily_plan import MAX_RUNS
        if self.initial is not None or self.used or type(count) is not int or not 0<=count<=MAX_KEEP:
            incidents.signal(ctx,"wrong_view")
            raise RuntimeError("体力药库存无效或已确认，不能重新分配额度")
        self.initial=count
        if self.threshold_mode:
            # 与 tasks.execute 的每份七分钟一致，切段不重置时限。
            extra=self.limit-MAX_RUNS
            ctx.end+=420*extra
            ctx.log(f"体力药库存 {count} 瓶，保留 {self.keep} 瓶，本次最多用 {self.available} 瓶")


@dataclass(frozen=True)
class _RepeatQuote:
    """单瓶凭据绑定原段预算、保留量、全程与本段用量、初始与本次库存、已结清份数。"""
    quota:Quota
    keep:int
    used:int
    segment_used:int
    initial:int
    count:int
    completed:int
    threshold:int|None
    ticket:object


def _bound(ctx,quota,completed):
    """检查控制器 ctx、本段预算 quota 及之前核账份数 completed，返回是否仍为原号和原副本。"""
    from modules.management.resources import energy_clock
    session=vars(ctx).get("energy_session")
    ledger=vars(ctx).get("ledger")
    return (type(quota) is Quota and ctx.task_id=="repeat" and ctx.paid is True and vars(ctx).get("_watch") is not None
            and session is not None and session.payment and session.profile in energy_clock.TRACKED
            and session.plan is None and session.completed==completed and session.reserve==quota.reserve
            and ledger is not None and bool(session.key) and session.key==ledger.owner
            and quota.stage==ctx.party_stage and quota.planned is None
            and quota.tier is None and not quota.pending and not quota.completed
            and vars(ctx).get("cost_token") is None)


def check_repeat(ctx,quota,keep):
    """验证控制器 ctx、连刷预算 quota 和保留瓶数 keep。成功无返回值，拒绝复用既有用药或报价。"""
    if type(keep) is not int or not 0<=keep<=MAX_KEEP:
        raise ValueError(f"保留稳定剂必须是 0 至 {MAX_KEEP} 的整数")
    if (not _bound(ctx,quota,0) or vars(ctx).get("stabilizers_used",0)
            or any(vars(ctx).get(name) is not None for name in ("_payment","_reward_quote","_repeat_refill"))):
        incidents.signal(ctx,"wrong_view")
        raise RuntimeError("未核实独立连刷的账号、副本或用药授权，未补充精力")


def useful(quota,balance,bottles):
    """按连刷预算 quota、实读余额 balance 和可用瓶数 bottles，返回无溢出时能否多打至少一份。"""
    from modules.management.daily_plan.daily_plan import COST
    # 用只读预算计算，不能调用会冻结可打份数的 remaining。保留精力很高时，多瓶合计仍不足一份也不用。
    current=energy.budget(balance,COST,quota.reserve,quota.limit)
    room=(energy.MAX_ENERGY-balance)//GAIN
    after=balance+min(room,bottles)*GAIN
    return energy.budget(after,COST,quota.reserve,quota.limit)>current


def _allowed(quota,balance,keep,used,count):
    """按预算 quota、余额 balance、保留 keep、已用 used 和库存 count，返回能否再用一瓶。"""
    # 每瓶都按最新余额重新计算。先达到用户次数、四瓶、库存保留线或精力上限中的任一项即结束。
    return (type(keep) is int and 0<=keep<=MAX_KEEP and type(used) is int and 0<=used<MAX_BOTTLES
            and type(count) is int and keep<count<=MAX_KEEP
            and useful(quota,balance,min(MAX_BOTTLES-used,count-keep)))


def _current_offer(ctx,opening,deadline,*,initial=None):
    """打开后只看本面板的双帧库存与精力。旧值仅否决异常变化，不代替本次读数。"""
    def probe(frame):
        if (not opening or vars(ctx).get("_refill_opening") is not opening
                or not ctx.same_window_after_shift(opening[0],opening[1])):
            incidents.signal(ctx,"motion",frame=frame)
            raise RuntimeError("补充面板与原打开动作不符，未使用稳定剂")
        try:
            count=stock(frame,strict=True)
            # open_refill 已在这一张打开回执实读 /240。新帧、平移和重报价必须重新读表。
            value=None
            if count is not None:
                value=opening[2] if frame is initial else panel_balance(frame)
        except vision.ResourcePrompt as error:
            incidents.signal(ctx,"blocked",frame=frame,error=error,blocked_notice=True)
            raise
        if count is None or value is None:
            reading.evidence(ctx,frame,"确认收据",STOCK,missing="稳定剂库存、选态或当前精力未读清",
                             quote_read=count is not None,wallet_read=value is not None)
            return None
        if value not in (opening[2],opening[2]+1):
            incidents.signal(ctx,"receipt",frame=frame,no_conflict=False)
            raise RuntimeError("补充面板实读精力与打开时不符，未用药")
        return value,count
    return reading.confirmed(ctx,probe,initial=initial,same=lambda a,b:a==b,pause=.13,deadline=deadline)


def _preview(ctx,balance):
    """打开只读面板。即使原窗移动也先核对原打开动作，再从新图读取实际精力和库存。"""
    from modules.dungeon.repeat import supplies
    with click_result.outcome(ctx) as outcome:
        opened=energy.open_refill(ctx)
        opened_frame=ctx._frame
        outcome.confirm(opened_frame)
    opening=vars(ctx).get("_refill_opening")
    if not opening or opening[2]!=opened or opened not in (balance,balance+1):
        incidents.signal(ctx,"wrong_view",frame=ctx._frame)
        raise RuntimeError("打开补充时的精力与本次历练读数有冲突，未用药")
    with supplies.quote_budget(ctx) as budget:
        first=(opened_frame if ctx.paid and opened_frame is ctx._frame and opening[0] is ctx.game
               and opening[1]==ctx.frame_epoch==ctx.focus_epoch else None)
        current=_current_offer(ctx,opening,ctx.end,initial=first)
    # 未读清库存、选态或余额时只允许核实取消，禁止按面板打开时的旧值生成报价。
    return opening,current,budget


def _cancel_preview(ctx,opening):
    """取消仅核原面板和退回列表的本号实读，不沿用任何临按证据，不增加本次用量。"""
    from modules.dungeon.repeat import supplies
    with supplies.quote_budget(ctx):
        return _cancel_and_read(ctx,opening)


def _cancel_and_read(ctx,opening):
    """返回列表初读和核号补读共用原次数。平移后只读列表，不能再次调用取消。"""
    from modules.management.resources import receipts
    receipts.require_settled(ctx)
    session=ctx.energy_session
    owner=session.key
    if (not opening or vars(ctx).get("_refill_opening") is not opening or not owner
            or owner!=ctx.ledger.owner or not ctx.same_read_scope(opening[0],opening[1])):
        incidents.signal(ctx,"wrong_view",frame=ctx._frame)
        raise RuntimeError("原补充面板与本号不符，未取消或用药")
    if ctx.game is not opening[0] and session.verify_account(ctx)!=owner:
        incidents.signal(ctx,"uid",frame=ctx._frame)
        raise RuntimeError("移动后未确认原账号，未取消补充")
    balance=cancel(ctx)
    source=(ctx._frame,ctx.game,ctx.frame_epoch)
    if (not ctx.same_window_after_shift(opening[0],opening[1]) or session.key!=owner
            or ctx.ledger.owner!=owner or balance not in (opening[2],opening[2]+1)):
        incidents.signal(ctx,"wrong_view",frame=ctx._frame)
        raise RuntimeError("取消后未核实原窗口和精力余额，未继续用药")
    # 取消后的余额是历练页的普通实读。核号期间平移只重读此页，不重新打开补充页。
    from modules.dungeon.repeat import repeat
    def reread():
        sample=repeat._training_value(ctx,fresh=True)
        if sample[0] not in (opening[2],opening[2]+1):
            incidents.signal(ctx,"wrong_view",frame=sample[1][0])
            raise RuntimeError("取消后复读的精力与本次预览不符，未继续用药")
        return sample
    return reading.record_balance(ctx,(balance,source),reread)[0]



def _quantity_back(ctx):
    """自然恢复使一瓶不再需要时，先退出数量页，交上层按实读余额退出选择页。"""
    from modules.management.energy import panel_click
    ctx.phase="refill_abort"
    def target(f):
        pair=quantity(f)
        if pair:
            return pair[0].x,pair[0].y
    src=retrying.require_view(ctx,target,"稳定剂数量页取消",initial=ctx._frame)
    panel_click.operate(ctx,target(src),src,kind="dismiss",original=lambda f:bool(target(f)),
                        result=lambda f:True if preview_title(f) and can_cancel(f) else None,
                        locate=target,owner=ctx.energy_session.key,known_balance=True)


def _received(frame):
    """仅在本次兑换已发时调用。单件精力卡随到账动画上移，空白处在卡片下方。"""
    if frame is None:
        return None
    cached=getattr(_PANEL,"received",None)
    if cached and cached[0]() is frame:
        return cached[1]
    if frame.flags.writeable:
        frame.setflags(write=False)
    result=_received_at(frame)
    _PANEL.received=(weakref.ref(frame),result)
    return result


def _received_at(frame):
    page=vision.sections(frame,(position.expand((765,125,1156,303)),
                                position.expand((794,491,1126,724)),
                                position.expand((797,910,1123,1032))))
    title=locating.page_label(page,("已获得",),(825,169,1094,297),frame=frame)
    if not title or page.has("购买","使用","确认","取消","兑换次数","选择奖励","不足","登录"):
        return None
    amount=_number(page,frame,(918,627,1004,700),r"\d{1,4}")
    hint=locating.page_label(page,("点击空白处关闭","点击空白区域关闭"),(826,923,1090,1035),frame=frame)
    if amount!=str(GAIN) and not hint:
        return None
    if amount and amount!=str(GAIN):
        return None
    # 右下的确认键和加号均不在此处。以当前实测提示或标题确定空白处，物品行不同则不收起。
    x,y=(int(hint.x),int(hint.y)) if hint else (int(title.x),int(title.y)+720)
    if not (40<=x<frame.shape[1]-40 and 770<y<frame.shape[0]-12):
        return None
    return vision.Label("收起体力奖励",x,y,bounds=(x-34,y-10,x+35,y+11))


def receipt_control(ctx,frame):
    """只给本次已送达且实见到账的原票关提示，不能作为再兑换许可。"""
    state=vars(ctx)
    note=state.get("_refill_notice")
    if not note or ctx.phase!="refill_received":
        return None
    ticket,charged=note
    if (ticket is not state.get("_payment") or ticket.name!="refill" or state.get("_sent") is not True
            or not ctx.paid or ticket.owner!=ctx.energy_session.key or ctx.ledger.owner!=ticket.owner
            or not same_panel(ctx,ticket.before) or ticket not in ctx.ledger.pending()
            or ticket.stamp not in ctx.run_record.pending or charged.phase!="refill_confirm"
            or not charged.finished or not charged.sent_at or charged.uncertain or charged.retries
            or charged.before+1!=ctx.delivered or not ctx.same_window_after_shift(charged.game,charged.epoch)):
        return None
    return _received(frame)


def layer_control(ctx,frame):
    """看护临按与业务共用同一层的目标，不把两个确认键当成一个。"""
    if ctx.phase=="refill_pick":
        return select_control(ctx,frame)
    if ctx.phase=="refill_received":
        return receipt_control(ctx,frame)
    if (ctx.phase=="refill_abort" and ctx.paid and ctx.task_id in ("daily_plan","repeat")
            and not vars(ctx).get("_payment") and not ctx.ledger.pending()
            and ctx.energy_session.key==ctx.ledger.owner):
        pair=quantity(frame)
        return pair[0] if pair else None


def charge_click(ctx,token):
    """实机送达链为一次单瓶兑换和可选的一次收起到账页。绝不接受中间另有点击。"""
    state=vars(ctx)
    last=state.get("_last_click")
    note=state.get("_refill_notice")
    if not note:
        return last if last and last.before+1==ctx.delivered else None
    ticket,charged=note
    if (ticket is token and last and last.phase=="refill_received" and last.task==ctx.task_id
            and last.attempted and last.sent_at and last.finished and not last.uncertain
            and not last.retries and not last.requested and ctx.same_window_after_shift(last.game,last.epoch)
            and last.before==charged.before+1 and last.before+1==ctx.delivered):
        return charged


def received_balance(frame):
    """到账页收起后通常回到原选择页，若版本直接回历练也只读当前体力。"""
    if preview_title(frame):
        if can_cancel(frame):
            return panel_balance(frame)
        return None
    return energy.followup(frame)


def _read_return(ctx,before,*,ticket,count):
    """第一层从未扣药。第二层只送达一次。先认实收，收起后核实 60 点实际变化。"""
    from modules.management.resources import receipts
    if (not isinstance(ticket,receipts.Ticket) or ticket.name!="refill"
            or ticket.before!=before or ticket.amount!=GAIN):
        incidents.signal(ctx,"receipt")
        raise RuntimeError("稳定剂凭据与本次补充不符，保留待核记录")

    actual=None
    def read(frame,*,allow_notice=False):
        nonlocal actual
        if (not same_panel(ctx,before) or ctx._payment is not ticket or vars(ctx).get("_sent") is not True
                or ticket.owner!=ctx.ledger.owner or ticket.owner!=ctx.energy_session.key
                or ticket not in ctx.ledger.pending()):
            clicks.failed(ctx,"receipt",frame=frame,pending=True)
            raise RuntimeError("稳定剂原票或当前账号已变化，保留待核记录")
        if allow_notice:
            if _received(frame):
                return "已获得"
            if quantity(frame):
                return None
        value=received_balance(frame)
        if value is not None and value-before in (GAIN,GAIN+1):
            # 实见 24→23。明确的反向或多瓶差异先交公共重读，不要求最后一瓶用完后物品仍然可见。
            left=stock(frame,strict=True) if preview_title(frame) else None
            if left is not None and left!=count-1:
                incidents.signal(ctx,"receipt",frame=frame,pending=True,no_conflict=False)
                return None
            if allow_notice and left is None:
                return None
            actual=value
            return value

    ctx.wait(.76)
    with click_result.outcome(ctx,"receipt") as outcome:
        frame=retrying.require_view(ctx,lambda f:read(f,allow_notice=True) is not None,
                                    "稳定剂到账或实存体力",static_until=retrying.static_window(ctx))
        outcome.confirm(frame)
    if _received(frame):
        ctx._refill_notice=(ticket,ctx._last_click)
        ctx.phase="refill_received"
        with click_result.outcome(ctx,"receipt") as dismissed:
            label=receipt_control(ctx,frame)
            if not label:
                raise RuntimeError("本瓶实收原单已变化，不再操作")
            ctx.click(label.x,label.y)
            ctx.wait(.62)
            frame=retrying.require_view(ctx,lambda f:read(f) is not None,"体力补充结果",
                                        static_until=retrying.static_window(ctx))
            dismissed.confirm(frame)
        ctx.phase="refill_confirm"
    if actual is None:
        raise RuntimeError('未核实本瓶实际体力变动，保留原单')
    return actual


class _NoRefill(RuntimeError):
    """原瓶尚未登记，新图已不需要或不能安全使用。只可重新核实本层取消。"""


def _use_one(ctx,opening,current,budget,eligible,bind):
    """本瓶初读、核号及未发重报价共享五轮。只有已确认送达后另行只读回执。"""
    from modules.dungeon.repeat import supplies
    from modules.management.resources import receipts
    ctx._refill_finished=False
    current=_open_quantity(ctx,opening,current)
    if not eligible(*current):
        _quantity_back(ctx)
        return None
    key="_repeat_refill" if ctx.task_id=="repeat" else "_daily_stock"
    session,ledger,owner,sent=ctx.energy_session,ctx.ledger,ctx.energy_session.key,ctx.delivered
    deadline=ctx.end
    observed,minimum=ctx._frame,current[0]
    ctx.phase="refill_confirm"
    def reread(until):
        nonlocal observed,minimum
        fresh=retrying.require_view(ctx,quantity,"本瓶稳定剂数量",static_until=min(until,deadline))
        actual=quantity(fresh)[2:]
        if not actual or actual[1]!=current[1] or actual[0]<minimum:
            incidents.signal(ctx,"receipt",frame=ctx._frame,quote_read=bool(actual))
            raise RuntimeError("本瓶库存、原选态或精力未核实，未使用稳定剂")
        observed,minimum=ctx._frame,actual[0]
        if not eligible(*actual):
            incidents.signal(ctx,"blocked",frame=observed,quote_read=True,sent_count=0)
            raise _NoRefill("实读精力已够、补充将溢出或本轮用药条件已改变")
        return actual[0],GAIN,actual[1]

    if (vars(ctx).get(key) is not None or vars(ctx).get("_refill_review") is not None
            or not ctx.same_read_scope(opening[0],opening[1])):
        incidents.signal(ctx,"receipt",frame=ctx._frame)
        raise RuntimeError("当前瓶的补充资格已失效，未提交")
    proof=(current[0],GAIN,current[1])
    try:
        with supplies.quote_budget(ctx,budget):
            while True:
                ctx.check()
                if (ctx.delivered!=sent or ctx.energy_session is not session or ctx.ledger is not ledger
                        or session.key!=owner or ledger.owner!=owner or ctx.phase!="refill_confirm"
                        or not ctx.same_read_scope(*opening[:2])):
                    incidents.signal(ctx,"receipt",frame=ctx._frame)
                    raise RuntimeError("本瓶的原号、窗口或授权已变化，未提交")
                if ctx._frame is None or ctx._frame is not observed or ctx.frame_epoch!=ctx.focus_epoch:
                    incidents.signal(ctx,"motion",frame=observed,sent_count=0)
                    if not retrying.wait_retry(ctx,budget[0]+1,deadline=deadline,report=False):
                        raise RuntimeError("补充面板已移动且重读到限，未使用稳定剂")
                    proof=reread(deadline)
                ticket,(before,_,count)=supplies.begin_quote(ctx,"refill",proof,reread)
                # 即便开面板时发生过平移，报价也必须来自本次完整复核，临按仍需独立新图。
                scope=ctx._quote_scope
                ctx._refill_review=(ticket,opening,(scope.game,scope.epoch,before))
                attached=bind(ticket,count)
                setattr(ctx,key,attached)
                prior=vars(ctx).get("_last_click")
                try:
                    _confirm(ctx)
                    break
                except click_result.Requote as error:
                    supplies.withdraw_quote(ctx,ticket,prior,error)
                    ctx._refill_review=None
                    if error.recovered is not None:
                        minimum=max(minimum,error.recovered)
                finally:
                    if vars(ctx).get(key) is attached:
                        setattr(ctx,key,None)
                if not retrying.wait_retry(ctx,budget[0]+1,deadline=deadline,report=False):
                    raise RuntimeError("本瓶报价补读额度已用尽，未使用稳定剂")
                proof=reread(deadline)
        value=_read_return(ctx,before,ticket=ticket,count=count)
        receipts.finish(ctx,ticket,value)
        ctx._refill_notice=None
        if can_cancel(ctx._frame):
            left=stock(ctx._frame,strict=True)
            ctx.log(f"体力药实收 · {before} → {value}/240"+(f"，库存 {count} → {left}" if left is not None else ""))
            # 已按实存结清本瓶，只关闭原方式层，禁止再使用右侧确认。
            back=cancel(ctx)
            if back not in (value,value+1):
                incidents.signal(ctx,"receipt",frame=ctx._frame)
                raise RuntimeError("关闭补充方式后体力发生变化，已保留实收记录")
            value=back
        return before,value
    except _NoRefill:
        _quantity_back(ctx)
        ctx.log("重新核对后不再满足补充条件，本瓶未发，核实取消")
        return None
    finally:
        ctx._refill_review=None



def apply_repeat(ctx,quota,stock_plan,balance,completed):
    """在控制器 ctx 上按预算 quota、库存计划 stock_plan 和累计份数 completed 从 balance 补充，返回实读余额。"""
    from modules.combat import combat
    from modules.management.daily_plan.daily_plan import COST
    keep=stock_plan.keep
    threshold=quota.reserve+COST
    for segment_used in range(MAX_BOTTLES):
        ctx.check()
        # 阈值模式只恢复到够下一份，绝不提前灌满。次数模式仍按用户本次指定份数计算。
        if (stock_plan.threshold_mode and balance>=threshold or stock_plan.available==0
                or not useful(quota,balance,MAX_BOTTLES-segment_used)):
            break
        # 同号、阵容与设置已核实且上笔结清后，才可在开战前打开历练页的加号。
        if (not _bound(ctx,quota,completed) or not combat.confirmed(ctx)
                or vars(ctx).get("stabilizers_used",0)!=stock_plan.used
                or any(vars(ctx).get(name) is not None for name in ("_payment","_reward_quote","_repeat_refill","_again"))):
            incidents.signal(ctx,"wrong_view")
            raise RuntimeError("未核实连刷账号或战斗设置，未使用稳定剂")
        ctx.ledger.require_clear(("repeat","refill"))
        opening,current,budget=_preview(ctx,balance)
        count=current[1] if current else None
        # 只冻结首次实读。再开面板时库存必须等于最初库存扣去全部已核账瓶数，跨段也不得扩额。
        if stock_plan.initial is None and count is not None:
            stock_plan.freeze(ctx,count)
        if count is None or count!=stock_plan.initial-stock_plan.used:
            stock_plan.closed=True
        frozen=(stock_plan.initial,stock_plan.used,stock_plan.limit,stock_plan.threshold_mode,quota.limit,quota.stage)
        def eligible(value,available):
            return (not stock_plan.closed and stock_plan.keep==keep and combat.confirmed(ctx)
                    and frozen==(stock_plan.initial,stock_plan.used,stock_plan.limit,stock_plan.threshold_mode,quota.limit,quota.stage)
                    and _bound(ctx,quota,completed) and vars(ctx).get("stabilizers_used",0)==stock_plan.used
                    and available==stock_plan.initial-stock_plan.used and (not stock_plan.threshold_mode or value<threshold)
                    and _allowed(quota,value,keep,segment_used,available))
        def bind(ticket,available):
            return _RepeatQuote(quota,keep,stock_plan.used,segment_used,stock_plan.initial,available,completed,
                                threshold if stock_plan.threshold_mode else None,ticket)
        result=_use_one(ctx,opening,current,budget,eligible,bind) if current and eligible(*current) else None
        if result is None:
            balance=_cancel_preview(ctx,opening)
            ctx.log("库存或补充条件不满足，已取消补充，按现有精力连刷")
            break
        before,balance=result
        stock_plan.used=ctx.stabilizers_used
        ctx.log(f"连刷已用 {stock_plan.used} 瓶体力药，至少保留 {keep} 瓶，精力 {before} → {balance}/240")
    return balance


def apply(ctx,plan,balance):
    """在历练页按剩余任务逐瓶补充。跨段继承实收瓶数和库存，不会为已完成的行继续用药。"""
    from modules.management.resources import receipts
    session=ctx.energy_session
    if (ctx.task_id!="daily_plan" or not ctx.paid or session.plan is not plan
            or not session.key or session.key!=ctx.ledger.owner or not session.allocated):
        incidents.signal(ctx,"wrong_view")
        raise RuntimeError("当前日常未授权补充精力")
    receipts.require_settled(ctx)
    used=vars(ctx).get("stabilizers_used",0)
    progress=_progress(session)
    initial=vars(ctx).get("_daily_initial_stock")
    while not vars(ctx).get("_daily_stock_closed") and plan.refill_count(
            balance,used=used,completed=session.completed,skipped=session.skipped,held=session.held,
            stock=None if initial is None else initial-used):
        ctx.check()
        opening,current,budget=_preview(ctx,balance)
        if initial is None and current:
            initial=ctx._daily_initial_stock=current[1]+used
        def eligible(value,available):
            return (ctx.task_id=="daily_plan" and ctx.energy_session is session and session.plan is plan
                    and _progress(session)==progress and used==vars(ctx).get("stabilizers_used",0)
                    and available==initial-used and _daily_allowed(plan,value,used,available,progress))
        def bind(ticket,available):
            return plan,ticket,used,available,progress
        result=_use_one(ctx,opening,current,budget,eligible,bind) if current and eligible(*current) else None
        if result is None:
            balance=_cancel_preview(ctx,opening)
            if not current or current[1]!=initial-used or not current[1]:
                ctx._daily_stock_closed=True
            ctx.log("这次不需要或无法补充，按现有体力继续")
            break
        before,balance=result
        used=ctx.stabilizers_used
        ctx.log(f"本次已用体力药 {used}/{plan.stabilizers} 瓶，{before} → {balance}/240")
    return balance
