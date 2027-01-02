"""红藤桌边知情者置换。点开、出售、买入各用自己的画面和回读，绝不借用刷新的按钮。"""
from dataclasses import dataclass
import time

import cv2

from modules.control.vision import vision
from modules.recovery import clicks, incidents, restart, run_trace
from modules.vine import geometry, reading, shelf as layout
from . import bonus_rules, build, holdings, market, replacement, vine_ui


@dataclass(frozen=True)
class Sale:
    """同一货架的一笔已选择交易。价格是本人本局公开的秘密线索报价。"""
    request: holdings.Action
    old: build.Offer
    new: build.Offer
    quote: int
    pictures: tuple
    # 原购买清单序号与持有栏位置不同，售后要从两处分别扣除。
    item_id: int
    badge_row: tuple
    holder: object


def _row(page, frame, count, *, holder=None):
    """依据实际持有数量和本帧徽记位置核对压紧顺序。不从坐标猜测不可见的持有物。"""
    if not count:
        return ()
    holder = holder or market._holder(page,(243,196,414,269),count,positioned=True)
    if not holder:
        return ()
    icons = []
    for index in range(count):
        mark = holdings._view(page,frame,count,index,holder=holder)
        if mark is None:
            return ()
        icons.append(mark[2])
    return tuple(icons)


def _same_icon(before, after):
    # 当前行高亮会改变外围亮度。用中间的图案对齐，另外核实名字与槽号。
    part = before[6:-6,7:-7]
    return part.std() > 3 and cv2.matchTemplate(after,part,cv2.TM_CCOEFF_NORMED).max() >= .52


def sale_target(page, frame, order):
    """仅认持有卡旁的正向出售标价。原位已选卡、实际金额、原商品和目标新卡仍须共同成立。"""
    detail = holdings.read_detail(page,frame)
    if not detail or order.deal is None or order.deal.request is not order:
        return None
    name,index,count,capacity,quote,button=detail
    sale=order.deal
    if (holdings.locked(page,button) or holdings.locked_slot(page)==(index,count,capacity,name)
            or (name,index,count,capacity,quote)!=(order.name,order.index,order.count,order.capacity,sale.quote)
            or not quote or not 0<quote<=sale.old.price or not button.bounds
            or not geometry.inside(button,(470,243,554,645)) or button.confidence<.5):
        return None
    mark=holdings._view(page,frame,count,index)
    if not mark or not _same_icon(order.badge,mark[2]):
        return None
    # 同店左侧的出售项与右边四个购买按钮有不同的列。只认红色秘密线索图案。
    icon=layout.coin(frame,layout.wallet_offset(page,frame))
    if icon is None or icon.std()<10:
        return None
    region=geometry.crop(frame,(button.x-108,button.y-19,button.x-70,button.y+19),(0,0))
    if region is None:
        return None
    corr=max(cv2.matchTemplate(layout.red(region),cv2.resize(icon,(w,h)),cv2.TM_CCOEFF_NORMED).max()
             for w,h in ((21,20),(20,21),(22,22),(18,18)))
    if corr<.65:
        return None
    seen=market.read(page,frame,slots=())
    if not seen or not seen.observed or (seen.money,seen.count,seen.capacity)!=(order.balance,count,capacity):
        return None
    if order.balance+quote<sale.new.price or sale.old.expands:
        return None
    # 商品标题被持有说明压住时，核对本格价签和同排可见图案；卖完后再完整重读新卡。
    places=market._grid(page,frame)
    place=places[sale.new.slot]
    if place is None:
        return None
    dx,dy=place
    # 允许详情遮住原标题，但不能用同价同形的别件替代已明确读到的换入目标。
    from . import catalog
    if any(575<=t.x-dx<=749 and 276<=t.y-dy<=343 and vision.PAGE_SCORE<t.confidence<=1
           and (entry:=catalog.lookup(t.text)) and entry.name!=sale.new.name
           and not (-99<=t.x-button.x<=112 and 0<t.y-button.y<=272)
           for t in page.labels):
        return None
    if market.price(page,frame,sale.new.slot,balance=seen.money,places=places)!=sale.new.price:
        return None
    fresh=market._pictures(frame,page,places=places,cleared=market._vacancies(sale.pictures))
    if fresh[sale.new.slot] is market._VACANT:
        return None
    if not market._same_pictures(sale.pictures,fresh,sale.new):
        # 持有卡说明会覆盖左列商品图案。其余未遮挡的实物和目标原价都必须重新核对。
        # 只有说明面板确实盖在该格上时才采用同排旁证，卖后仍要重新读目标商品的全名与图案。
        sx,_=layout.nominal(sale.new.slot)
        if (sx or button.x+112<=464+dx or button.x-99>=572+dx
                or button.y>=459+dy or button.y+210<302+dy
                or not all(fresh[k] is not None and fresh[k] is not market._VACANT for k in (1,3))
                or not all(_same_icon(cv2.cvtColor(sale.pictures[k],cv2.COLOR_BGR2GRAY),
                                      cv2.cvtColor(fresh[k],cv2.COLOR_BGR2GRAY))
                           for k in (1,3) if sale.pictures[k] is not None and sale.pictures[k] is not market._VACANT)
                or any(sale.pictures[k] is None or sale.pictures[k] is market._VACANT for k in (1,3))):
            return None
    return vision.Label(order.kind,button.x,button.y,button.confidence,bounds=button.bounds)


def _evidence(ctx,stage,frame):
    """独立调用时可为动作附加回执标注。正常运行的证据仍由公共层管理。"""
    record=vars(ctx).get("vine_trade_view")
    if record is not None:
        try:
            record(stage,frame)
        except OSError as exc:
            if ctx.stop.is_set():
                raise
            incidents.signal(ctx,"exception",frame=frame,error=exc,expected="牌局")
            ctx.log("知情者置换附加记录未保存，仍按本次画面查验")


def _read_card(ctx,order):
    """实际点开才回读本卡详情和卖价，不能把已有货格读成原卡。"""
    for image in holdings.panel_frames(ctx,order):
        if image is None:
            continue
        page=vision.scan(image)
        if page.blocking_notice() or page.has("确认购买","登录","支付","兑换","行程不足","补充精力"):
            clicks.failed(ctx,"blocked",frame=image)
            raise vision.ResourcePrompt("知情者详情上有额外提示")
        page=holdings._panel_view(page,image,order)
        if page is None:
            continue
        # 禁售说明与品级可在同一帧出现。原卡已核实禁售时不再等待不存在的报价。
        if holdings.locked_slot(page)==(order.index,order.count,order.capacity,order.name):
            if not holdings.panel_confirm(ctx,order,image):
                continue
            _evidence(ctx,"不可出售",image)
            return image,page,None
        panel=holdings.panel_slot(page)
        if panel and panel[:3]==(order.index,order.count,order.capacity):
            if not holdings.panel_confirm(ctx,order,image):
                continue
            page,image,current=holdings.detail_retry(ctx,page,image,panel[:3],need_quote=True,order=order)
            if not current or current[0]!=order.name or image is not ctx._frame:
                if current and current[0]!=order.name:
                    incidents.signal(ctx,"read",frame=image,expected="牌局")
                ctx.log("知情者置换 · 详情已打开，标题或效果未能唯一对应，保留原卡并收起")
                return image,page,None
            if holdings.locked(page,current[5]):
                _evidence(ctx,"不可出售",image)
                ctx.log("知情者置换 · 本卡详情确认不可出售，保留原卡")
                return image,page,None
            _evidence(ctx,"原卡售价",image)
            return image,page,current[4]
    return None


def _cancel(ctx,state,image,page,order):
    """查阅后收起卡面，只终止本次置换；同一排可继续正常购买。"""
    if not holdings.dismiss(ctx,page,image,state):
        incidents.signal(ctx,"read",frame=ctx._frame,expected="牌局")
    # 打开详情已经送达。让外层领取下一张真实商店帧，不对打开前的读图步骤续用送达序号。
    return True


def inspect(shop,ctx,page,frame,state,before,pricing,stock,places):
    """按实际持有栏比较置换。空位可用时仍由估值函数优先比较直接买入的收益。"""
    if (shop.exchange_seen or not before.count or not before.observed or shop.pending_slots
            or shop.pending is not None or shop.delayed_change or shop.delivery or shop.blocked
            or shop.recheck_store or state.get("prior_slots") or len(state["knowers"])!=before.count
            or not any(o.is_knower for o in stock)):
        return False
    # 本排刚买来的卡不是下一笔出售候选。锁位与槽号来自当前持有清单。
    just={o.name for o in shop.bought[-shop.picks:]} if shop.picks else set()
    # 只能查有独立购入证据且能完成出售核销的原槽，避免不可出售者占掉唯一候选。
    paid={name for name in build.order_names(state)
          if sum(o.is_knower and o.name==name and not o.expands for o in shop.bought)==1}
    locked={i for i,k in enumerate(state["knowers"]) if k.get("locked") or k.get("from_panel")
            or k["name"] in just or k["name"] not in paid}
    ceilings={i:o.price for i,k in enumerate(state["knowers"]) if i not in locked
              for o in shop.bought if o.is_knower and o.name==k["name"]}
    plan=replacement.recommend(pricing,stock,before.money,locked=locked,ceilings=ceilings)
    if not plan:
        return False
    index,new,_,note=plan
    holder=market._holder(page,(243,196,414,269),before.count,positioned=True)
    icons=_row(page,frame,before.count,holder=holder) if holder else ()
    order=holdings.from_store(ctx,state,before,icons,index)
    if not order:
        incidents.signal(ctx,"read",frame=frame,expected="牌局",sent_count=0)
        return False
    matches=[(i,o) for i,o in enumerate(shop.bought) if o.is_knower and o.name==order.name]
    if len(matches)!=1:
        return False
    item_id,old=matches[0]
    pictures=market._pictures(frame,page,places=places,cleared=shop._cleared())
    if pictures[new.slot] is None or pictures[new.slot] is market._VACANT:
        incidents.signal(ctx,"read",frame=frame,expected="牌局",sent_count=0)
        return False
    ctx.log("知情者置换候选 · "+note)
    if not holdings.issue(ctx,order):
        shop.read_issue="持有栏卡名与当前图标"
        return None
    shop.exchange_seen=True
    ctx.log(f"知情者置换 · 送达编号 {ctx.delivered} · 查看第{order.index+1}位{order.name}")
    result=_read_card(ctx,order)
    if not result:
        clicks.failed(ctx,"read",frame=ctx._frame)
        shop.read_issue="知情者详情"
        return True
    image,current,quote=result
    if not quote or quote>old.price:
        ctx.log("知情者置换 · 本卡没有可核实的出售报价，保留原卡")
        return _cancel(ctx,state,image,current,order)
    # 收到报价后重估相同的一对。不是重新挑一个未查过的新卖家。
    others=set(range(before.count))-{index}
    choice=replacement.recommend(pricing,(new,),before.money,locked=others,quotes={index:quote})
    if not choice or choice[0]!=index or choice[1]!=new:
        reason="卖后仍不足" if before.money+quote<new.price else "按实价复算后不再选这组"
        ctx.log(f"知情者置换 · {order.name}报价 {quote} 则，当前 {before.money} 则，{new.name}需 {new.price} 则 · {reason}，保留原卡")
        return _cancel(ctx,state,image,current,order)
    order.kind="出售知情者"
    bill=Sale(request=order,old=old,new=new,quote=quote,pictures=pictures,
              item_id=item_id,badge_row=icons,holder=holder)
    order.deal=bill
    ctx.log("知情者报价 · "+choice[3])
    # 出售前使旧快照失效，避免重进时仍当作持有。可选进度没有记录并不影响本局选购。
    book=None if shop.live_only else vars(ctx).get("vine_book")
    prior=book.last if book else None
    if book and not book.end():
        incidents.signal(ctx,"receipt",frame=image,sent_count=0)
        return _cancel(ctx,state,image,current,order)
    shop.blocked=True
    sent,previous=ctx.delivered,vars(ctx).get("_last_click")
    try:
        sold=holdings.issue(ctx,order)
    except Exception:
        # 看护可能在送达后、返回前报告失焦。先保留这一次出售，归焦只能核账。
        act=vars(ctx).get("_last_click")
        if ctx.delivered!=sent or act is not previous and act and (act.attempted or act.uncertain or act.sent_at):
            shop.pending=bill
            shop.recheck_store=(before,new,pictures)
            if act is not previous and act and act.before==sent:
                shop.pending_action=order.sent=act
        elif not ctx._committing and not ctx.stop.is_set() and not ctx._watch.held.active and not ctx._watch.release_error:
            shop.blocked=False
        raise
    if not sold:
        shop.blocked=False
        if book and not book.unsent(prior):
            incidents.signal(ctx,"receipt",frame=image,sent_count=0)
        ctx.log("知情者置换 · 临按未核清本卡，确定未卖出，收起详情")
        if ctx._frame is not image:
            refresh=reading.Step(ctx)
            for image in refresh.frames():
                if image is not None and (current:=holdings._panel_view(vision.scan(image),image,order)):
                    break
            else:
                return True
        return _cancel(ctx,state,image,current,order)
    shop.pending=bill
    shop.pending_action=order.sent
    shop.recheck_store=(before,new,pictures)
    ctx.log(f"知情者置换 · 送达编号 {ctx.delivered} · 出售第{order.index+1}位{order.name}")
    shop.verify_pending(ctx,state)
    return True


def _moving_badge(frame,bill):
    """用刚出售那一格的图标选择读回执时机。这里只能提前等新帧，不判断交易是否送达。"""
    order=bill.request
    i=order.index
    middle=i+1<order.count
    # 中间槽看出售后展开的新行距，末槽看原行是否已经消失。仅据此等候短动画。
    mark=holdings._view(None,frame,order.count-int(middle),i,holder=bill.holder)
    if middle:
        return mark is None or not _same_icon(bill.badge_row[i+1],mark[2])
    # 末位和唯一一张没有移位，徽记一消失就读当前货架。
    return mark is not None and _same_icon(bill.badge_row[i],mark[2])


def receive(shop,ctx,state,bill,*,resumed=False):
    """只读原出售的结果。线索按报价增加、持有减一且容量未变，失焦接回另查同一货架。"""
    order=bill.request
    if (bill is not shop.pending or order.deal is not bill or order.sent is not shop.pending_action
            or order.kind!="出售知情者" or not order.sent or order.sent.point!=order.point
            or not order.sent.restricted or order.sent.panel_key is not None):
        clicks.failed(ctx,"receipt",frame=ctx._frame,pending=True)
        raise RuntimeError("出售与原点击无法对应，保留待核")
    expected=(order.balance+bill.quote,order.count-1,order.capacity)
    last_note=None
    def report(reason):
        nonlocal last_note
        if reason==last_note:
            return
        last_note=reason
        run_trace.event(ctx,"流程",{"检查结果":"出售待核 · "+reason,
                                   "原因":f"第{order.index+1}位 · 预计线索{expected[0]} · 持有{expected[1]}/{expected[2]}"})
        ctx.log("出售回读 · "+reason+"，仅核对原交易")
    began=time.monotonic()
    step=reading.Step(ctx,pending=True,until=began+market._RECEIPT_SECONDS)
    ctx.wait(.28)
    epoch=ctx.focus_epoch
    for image in step.frames():
        # 顺位补齐比数字晚约 0.6 秒。图标只用于短时观察，超过动效窗口就走原回执。
        seen=0
        flashing=False
        while (image is not None and not resumed and ctx.focus_epoch==epoch
               and time.monotonic()-began<(1.65 if flashing else 1.25)):
            income=layout.income_flash(image,fading=flashing)
            if not income and not _moving_badge(image,bill):
                break
            flashing=flashing or income
            image=step.take(.06)
            seen+=1
        if seen:
            reason="收入浮字" if flashing else "持有栏补位"
            run_trace.event(ctx,"流程",{"检查结果":"出售后等待"+reason+"结束","读帧数":seen,
                                       "等待毫秒":round((time.monotonic()-began)*1000)})
            ctx.log(f"知情者出售 · 等待{reason}结束 · 局部观察 {seen} 次")
        after=None
        while image is not None:
            captured=time.monotonic()
            page=vision.scan(image)
            same=market._store_identity(page,*order.identity)
            panel=holdings.panel_visible(page) if same else False
            if not same or panel:
                market._check_resources(page)
            if not same:
                clicks.failed(ctx,"receipt",frame=image,pending=True)
                restart.fail(ctx,"receipt",frame=image,pending=True)
            issues=[]
            after=None if panel else market.receipt_frame(ctx,page,image,issues=issues)
            if after and after.observed and (after.money,after.count,after.capacity)==expected:
                break
            if panel:
                report("详情仍显示")
            elif after and after.observed:
                report(f"实读线索{after.money} · 持有{after.count}/{after.capacity}")
            else:
                report("、".join(issues) or "桌边页面仍在切换")
            # 实机先收起详情、持有变 3/4，线索才从 9 变 11。旧值或本笔更新中的两栏只等新帧。
            updating=(after and after.observed and after.capacity==order.capacity
                      and after.money in (order.balance,order.balance+bill.quote)
                      and after.count in (order.count,order.count-1))
            after=None
            # 回执是摄取这一帧时的状态。判读用时不应挤占正常的淡入时间。
            if resumed or not (panel or updating) or captured-began>=1.65:
                break
            image=step.take(.07)
        if after is None:
            continue
        # 持有栏会压紧或展开，动效也会改变底纹。原交易、实收和减员均已对应，
        # 不再要求每一枚无关徽记都与出售前逐格相同。
        if resumed:
            pictures=market._pictures(image,page,cleared=market._vacancies(bill.pictures),slots=(bill.new.slot,))
            if not market._same_pictures(bill.pictures,pictures,bill.new):
                report("接回后目标货位与原店不符")
                continue
        if (not step.check() or not 0<=order.index<len(state["knowers"])
                or not 0<=bill.item_id<len(shop.bought) or state["knowers"][order.index]["name"]!=order.name
                or shop.bought[bill.item_id]!=bill.old):
            report("原出售序号或持有名单已变")
            continue
        if not shop._confirmed(ctx,image,resumed):
            report("公共点击回执尚未绑定原单")
            continue
        run_trace.event(ctx,"流程",{"检查结果":f"出售已核 · 第{order.index+1}位 · 线索{order.balance}到{after.money} · 持有{after.count}/{after.capacity}"})
        # 出售只移除本物。偏爱已给的等级不随旧卡消失，不能被估成买过的拉格。
        removed=state["knowers"].pop(order.index)
        if order.name==bonus_rules.FAVOR and (gifts:=removed.get("earned",0)//bonus_rules.FAVOR_INTERVAL):
            state["retired_gifts"]=state.get("retired_gifts",0)+gifts
            # 现有进度只允许给仍持有的偏爱登记次数。旧档已失效，保留本局内存中的真实等级。
            shop.live_only=True
        shop.bought.pop(bill.item_id)
        if order.name in state.get("observed_bonuses",()):
            field={"特权":"hand_width","挑剔":"disc_full"}.get(order.name)
            if field and field in state:
                state[field]=max(1 if field=="hand_width" else 0,state[field]-1)
            state["observed_bonuses"]=frozenset(state["observed_bonuses"])-{order.name}
        shop.funds.observe(shop._funds_key(ctx,state),after.money)
        shop.swap_target=bill.new
        shop.swap_seller=order.name
        shop.exchange_seen=True
        shop.blocked=False
        shop.swap_pictures=bill.pictures
        shop.pending=shop.pending_action=shop.recheck_store=None
        _evidence(ctx,"已出售",image)
        ctx.log(f"知情者已出售 · {order.name} · 秘密线索 {order.balance} → {after.money} · "
                f"持有 {order.count}/{order.capacity} → {after.count}/{after.capacity} · 重新核实第{bill.new.slot+1}格{bill.new.name}")
        return
    clicks.failed(ctx,"receipt",frame=step.frame,pending=True)
    restart.fail(ctx,"receipt",frame=step.frame,pending=True,action="核对本笔知情者出售")
