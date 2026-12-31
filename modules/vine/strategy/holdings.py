"""在本局的桌边服务页查看已持有的知情者。所有输入仍由控制器和公共结果层核实。"""
from dataclasses import dataclass, field
import cv2
import re
from modules.control import screen_guard
from modules.control.vision import position, vision
from modules.recovery import clicks, incidents
from modules.vine import click_result, geometry, reading
from . import vine_ui


@dataclass
class Action:
    """同局原店的持有物。仅允许指定的动作、实测槽和本次临按的新画面。"""
    kind: str
    identity: tuple
    name: str
    index: int
    count: int
    capacity: int
    balance: int
    badge: object
    point: tuple = ()
    reviewed: object = None
    cursor: object = None
    deal: object = field(default=None,repr=False,compare=False)
    preview: object = None
    capture: object = None
    sent: object = field(default=None,repr=False,compare=False)
    note_block: object = field(default=None,repr=False,compare=False)


def _view(page, frame, count, index, *, holder=None):
    """用这张图的知情者实占栏定位实测徽记。按当帧实际持有数量区分压紧和展开。"""
    from . import market
    if not 0 <= index < count <= len(market.BADGE_ROWS):
        return None
    if holder is None:
        holder = market._holder(page, (243, 196, 414, 269), count, positioned=True)
    if not holder or not holder.bounds:
        return None
    x, y = holder.x+9, holder.y+market.badge_offsets(count)[index]
    # 实拍悬停在徽记中心时，该行底色高亮，图形仍在中间。
    crop = frame[y-16:y+16, x-23:x+23]
    if crop.shape != (32, 46, 3) or crop.std() < 8:
        return None
    return x, y, cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)


def sale_buttons(page):
    """只认持有栏右侧有独立文字框的操作。货架上的“宿命，无法卖出或摧毁”不是操作。"""
    return [t for t in page.labels if t.text in ("出售","卖出") and t.bounds
            and geometry.inside(t,(470,243,554,645))]


def panel_slot(page):
    """仅核实持有栏的弹层和槽号。允许关闭尚未读全的详情，不给出售或购买签发凭据。"""
    from . import market
    holder = market._holder(page,(243,196,414,269),positioned=True)
    if not holder:
        return None
    used,total = map(int,market._holder_text(holder.text)[3:].split("/"))
    offers=sale_buttons(page)
    if not offers:
        # 在第二位出现“二进之冠”和品级，整页却没稳定拆出相邻的售价与出售文字。
        # 用相对当前持有栏的居中品级行识别弹层。品级证据只准查看或收起，不能据此出售。
        from . import catalog
        rows=set()
        for label in page.labels:
            if label.text not in catalog.GRADES or not 145<=label.x-holder.x<=293:
                continue
            slot=market.shop_slot(used,label.y-holder.y-67)
            if slot is not None:
                rows.add(slot)
        if len(rows)==1:
            return rows.pop(),used,total,None
        return None
    if len(offers)!=1:
        return None
    button=offers[0]
    index=market.shop_slot(used,button.y-holder.y)
    if index is None or not 90<button.x-holder.x<300:
        return None
    return index,used,total,button


def _locked_card(page):
    """保留禁售原卡的实测标题供读说明，不构造出售控件。"""
    if not page.has("无法卖出","无法出售","不可出售") or sale_buttons(page):
        return None
    from . import market,catalog
    holder=market._holder(page,(243,196,414,269),positioned=True)
    if not holder:
        return None
    used,total=map(int,market._holder_text(holder.text)[3:].split("/"))
    # 持有栏与详情一起移动，标题约在徽记右 210、下 43。右侧货架的宿命词条不参与。
    candidates=[]
    for index,offset in enumerate(market.badge_offsets(used)):
        x,y=holder.x+9,holder.y+offset
        if not any(70<t.x-x<300 and 70<=t.y-y<=272 and t.bounds
                   and any(word in t.text for word in ("无法卖出","无法出售","不可出售"))
                   for t in page.labels):
            continue
        for title in page.labels:
            if (abs(title.x-x-210)<=55 and abs(title.y-y-43)<=22 and title.bounds
                    and (item:=catalog.lookup(title.text)) and item.family=="知情者"):
                candidates.append((index,title,item.name))
    if len(candidates)!=1:
        return None
    index,title,name=candidates[0]
    return ((index,used,total,name),title) if vision.PAGE_SCORE<title.confidence<=1 else None


def locked_slot(page):
    """仅核实禁售卡的槽号和名称，供收起和判断详情层。"""
    card=_locked_card(page)
    return card[0] if card else None


def panel_visible(page):
    """独立文字、卡片说明栏任一出现都先解决详情层，再看货架。"""
    return bool(sale_buttons(page) or panel_slot(page) or locked_slot(page))


def _panel_area(page,frame,order):
    """只比较同一槽位右侧将要展开的区域，用于否决重复开卡，不生成点击位置。"""
    from . import market
    holder=market._holder(page,(243,196,414,269),order.count,positioned=True)
    if not holder or not 0<=order.index<order.count<=len(market.BADGE_ROWS):
        return None
    y=holder.y+market.badge_offsets(order.count)[order.index]
    area=frame[y-13:y+150,holder.x+103:holder.x+336]
    if area.shape[:2]!=(163,233):
        return None
    return cv2.resize(cv2.cvtColor(area,cv2.COLOR_BGR2GRAY),(42,30),interpolation=cv2.INTER_AREA)


def _unchanged_panel(image,order):
    """持有图标未变不代表其右侧仍未打开。连续两帧均有详情时，禁止再次切换。"""
    if order.kind!="查看知情者":
        return True
    if order.preview is None:
        return False
    now=_panel_area(vision.recognized(image),image,order)
    if now is None:
        return False
    gap=cv2.absdiff(now,order.preview)
    # 抵抗界面轻微扫光，整片明暗或标题正文已替换时不给补点。实际重试还受公共点击层约束。
    return gap.mean()<11 and (gap>35).mean()<.07


def read_detail(page, frame, *, need_quote=True):
    """从实测出售按钮定位下方卡名和同一弹层内的效果，价格依据同一按钮左侧票根实读。"""
    from . import market, catalog
    panel=panel_slot(page)
    if not panel:
        return None
    index,used,total,button=panel
    if button is None:
        holder=market._holder(page,(243,196,414,269),used,positioned=True)
        if not holder:
            return None
        # 允许按钮在本槽说明列内移位，裁框留足半个字高。仍按原出售列及相邻两槽中线归属。
        y=holder.y+market.badge_offsets(used)[index]
        local=vision.sections(frame,((holder.x+62,y-47,holder.x+328,y+48),))
        hits=[t for t in sale_buttons(local) if market.shop_slot(used,t.y-holder.y)==index and 90<t.x-holder.x<300]
        if len(hits)!=1:
            return None
        button=hits[0]
    # 实拍，标题中心约在按钮右 36、下 43，正文位于品级行以下。
    # 右侧并列商品从标题右侧约 140 开始，不把它的效果拼入这张卡。
    words="".join(_body(page,button))
    x,y=button.x+36,button.y+43
    # 两个位置的同名不能用集合折成一个槽。重叠检测框仍属于同一行。
    detected={}
    for t in page.labels:
        if abs(t.x-x)>74 or abs(t.y-y)>22:
            continue
        item=catalog.held_title(t.text,words)
        if item:
            if item.name in detected and not detected[item.name].same_detection(t):
                return None
            detected[item.name]=t
    titles=set(detected)
    if len(titles)!=1:
        # 第一格“节俭”与背景的“节律之冠”上下交叠。按实测按钮重定位，
        # 分别给短名、四字名和长名保留字边。只取同一小标题，邻格不参加投票。
        parts=[(x-w,y-h,x+w,y+h) for w,h in ((26,15),(31,16),(46,15),(56,16),(71,17))
               if x>=w and y>=h and x+w<=frame.shape[1] and y+h<=frame.shape[0]]
        direct={item.name for word,score in vision.words_at(frame,*parts)
                if score>=.50 and (item:=catalog.held_title(word,words))}
        if len(direct)==1 and (not titles or direct<=titles):
            titles=direct
    if len(titles)!=1:
        return None
    # 查阅和收起不使用卖价。报价与出售临按各自仍读当前帧的原卡数字。
    if not need_quote:
        return next(iter(titles)),index,used,total,None,button
    # 只核实该卡左侧的完整报价。独立读数冲突时仍可查看和收起，不能出售。
    amount=market._direct_number(frame,button.x-68,button.y)
    prices={int(t.text) for t in page.labels if t.text.isdecimal()
            and abs(t.x-button.x+68)<=15 and abs(t.y-button.y)<=14}
    if prices and prices!={amount}:
        amount=None
    return next(iter(titles)),index,used,total,amount,button


def _body(page,button):
    return _description(page,button.x+36,button.y+43)


def _description(page,x,y):
    """相对实测标题，只取本列品级以下正文，不借相邻货架的宿命、情绪或成长。"""
    return tuple(t.text.replace("：",":").replace("＋","+").replace("传间","传闻")
                 for t in page.labels if -135<=t.x-x<=76 and 27<=t.y-y<=229)


def locked(page,button):
    """实机宿命卡仍显示出售和数字。以本卡说明为准，不试按灰色出售键。"""
    return any(any(word in line for word in ("宿命","无法卖出","无法出售","不可出售"))
               for line in _body(page,button))


def _held_profile(name,body,state,*,is_locked):
    """接手旧店时只认本卡可见的被动、情绪和当下数额，不从卖价推断旧购价。"""
    from . import build
    from .hand_rules import BASE,hand_level
    if name not in build.KNOWERS:
        return None
    traits={s for s in build.TRAITS if s and any(t.startswith(s+":") for t in body)}
    if len(traits)>1:
        return None
    trait=next(iter(traits),"")
    key={"同盟":"alliance","辐射":"radiate"}.get(name,"named")
    item={"id":key,"name":name,"from_panel":True,"locked":is_locked,**build.TRAITS[trait]}
    # 本局第 8 店“孤行”显示 +29，不能硬凑为 4 的倍数。保留界面基数，之后只累加新手。
    # 公信显示的是牌型总等级的两倍。减去当前模型已包含的部分，避免重复给予基础等级。
    amounts={int(m[1]) for line in body if (m:=re.fullmatch(r"当前可信度[:]?\+([0-9]{1,3})",line))}
    if len(amounts)==1 and name in ("孤行之冠","公信之冠"):
        value=next(iter(amounts))
        baseline=0 if name=="孤行之冠" else 2*sum(hand_level(state["levels"],k) for k in BASE)
        if value>=baseline and (name=="孤行之冠" or value%2==0):
            item["panel_adjustment"]=value-baseline
            item["panel_red"]=value
    return item


def detail_retry(ctx,page,image,slot,*,need_quote=False,order=None):
    """详情已打开时只补读这一张卡，始终由公共步骤采新图。没有卡名也不借下一单关闭它。"""
    def resolve(view,frame):
        entry=read_detail(view,frame,need_quote=need_quote)
        if not entry or entry[1:4]!=slot:
            return None
        # 同槽的标题也可能还在淡入。置换只补读原卡，不能借另一张卡的同价报价。
        if need_quote and order and entry[0]!=order.name:
            return None
        if need_quote and not entry[4] and not locked(view,entry[5]):
            return None
        return entry
    # 两个调用方已在同一帧通过 _panel_view 和原槽回执，只有新帧才重建原店证明。
    detail=resolve(page,image)
    if detail:
        return page,image,detail
    for current in reading.Step(ctx).after(image):
        if current is None:
            continue
        view=vision.scan(current)
        if view.blocking_notice() or view.has("确认购买","登录","支付","兑换","行程不足","补充精力"):
            clicks.failed(ctx,"blocked",frame=current)
            raise vision.ResourcePrompt("查阅知情者时出现额外提示")
        page,image=view,current
        if order:
            checked=_panel_view(view,current,order)
            if checked is None:
                continue
            page=view=checked
        detail=resolve(page,image)
        if detail:
            return page,image,detail
        # 首帧仅见品级，后续才读全本卡禁售说明时，结束报价等待，交回收起流程。
        locked_panel=locked_slot(view)
        if order and locked_panel and locked_panel[:3]==slot and (not need_quote or locked_panel[3]==order.name):
            return page,image,None
    ctx.log(f"知情者查阅 · 第{slot[0]+1}格的详情未能核全，保留原卡，未发出售")
    return page,image,None


def _panel_view(page,frame,order):
    """从本次原店、持有栏和角色回合核对详情。不能把另一店的同序号弹层当作回读。"""
    try:
        return _safe(page,frame,order)
    except vine_ui.Moving:
        return None


def panel_confirm(ctx,order,frame):
    """查看与收起分开核销。只有原动作或同一次已获准的补点能结束这次导航。"""
    act=order.sent
    key=(order.kind,order.identity,order.name,order.index,order.count,order.capacity,order.balance)
    if (act is vars(ctx).get("_last_click") and click_result.returned(ctx,act)
            and act.phase==ctx.phase=="vine_shop" and act.panel_key==key and act.attempted
            and not act.finished and frame is ctx._frame and ctx.frame_epoch==ctx.focus_epoch
            and clicks.confirm(ctx,frame=frame)):
        return True
    return clicks.failed(ctx,"receipt",frame=frame)


def panel_frames(ctx,order):
    """待核原击在迟到回读期间仍可确认，离开观察循环时撤销未使用的补点。"""
    try:
        yield from _panel_frames(ctx,order)
    finally:
        if order.sent is vars(ctx).get("_last_click"):
            clicks.cancel_retry(ctx)


def _panel_frames(ctx,order):
    """查看或收起后先看新结果。原页同一控件持续未变化时，允许公共纠错批准一次普通补点。"""
    if order.kind not in ("查看知情者","收起知情者"):
        raise ValueError("只能复核普通详情导航")
    opening=order.kind=="查看知情者"
    for attempt in range(2):
        ctx.wait(.25)
        step=reading.Step(ctx,pending=True)
        unchanged=0
        repeat=not attempt
        for image in step.frames():
            if image is None:
                repeat=False
                continue
            yield image
            if (not repeat or image is not ctx._frame or not step.check()
                    or opening and order.preview is None
                    or order.sent is not vars(ctx).get("_last_click") or not target(image,order)):
                # 原动作可能已生效，后续即使又读到相同槽位也只能查结果。
                repeat=False
                continue
            unchanged+=1
            if unchanged<2:
                continue
            repeat=False
            if not clicks.retry_once(ctx,image,kind="open" if opening else "dismiss",
                                     same_page=True,same_target=True,unchanged=True):
                continue
            fresh=step.take()
            if fresh is None or not step.check() or not target(fresh,order):
                if fresh is not None:
                    yield fresh
                continue
            if not issue(ctx,order,repeat=True):
                continue
            ctx.log(f"知情者查阅 · 送达编号 {ctx.delivered} · 原页补点{order.kind}第{order.index+1}位")
            break
        else:
            return


_UNREAD=object()


def dismiss(ctx, page, frame, state, *, detail=_UNREAD):
    """从持有卡详情恢复原货架。只按独立空白处，不点卡面内的售价或相邻商品。"""
    from . import market
    if frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
        return None
    panel=panel_slot(page)
    fixed=_locked_card(page)
    if panel:
        index,used,total,_=panel
        if fixed and fixed[0][:3]!=panel[:3]:
            return None
    elif fixed:
        index,used,total,_=fixed[0]
    else:
        return None
    # 禁售说明已实测，即使品级行同时可见也不需要寻找出售键。
    if fixed:
        name=fixed[0][3]
    else:
        if detail is _UNREAD:
            detail=read_detail(page,frame,need_quote=False)
        if detail and detail[1:4]!=(index,used,total):
            return None
        name=detail[0] if detail else "未核名"
    identity=market._shop_round(ctx,state)
    if (not identity and state.get("chapter") in (None,0,ctx.vine_chapter_id)
            and state.get("round") in (None,"",ctx.vine_round)):
        # 只收起当前实测详情，未记录角色或轮次不能用于构造交易。
        identity=ctx.vine_chapter_id,ctx.vine_round
    if not identity:
        incidents.signal(ctx,"wrong_view",frame=frame,expected="牌局",sent_count=0)
        return None
    conflicts=[]
    balance=market.money(page,frame,conflicts=conflicts)
    if conflicts:
        incidents.signal(ctx,"read",frame=frame,expected="牌局",sent_count=0)
    action=Action("收起知情者",identity,name,index,used,total,balance,None)
    if not issue(ctx,action):
        return None
    ctx.log(f"知情者查阅 · 送达编号 {ctx.delivered} · 收起第{index+1}位{name}详情，未出售")
    for image in panel_frames(ctx,action):
        if image is None:
            continue
        fresh=vision.scan(image)
        market._check_resources(fresh)
        if panel_visible(fresh) or fresh.blocking_notice():
            continue
        try:
            if balance is None and not conflicts:
                # 原卡弹层已遮住钱包，收起空白只核原店和原容量。下一笔交易仍需独立核价。
                fresh=_panel_view(fresh,image,action)
                if not fresh or fresh.has("点击","进入下一回合","现在让我们","收买","教学","引导"):
                    continue
                holder=market._holder(fresh,(243,196,414,269),used,positioned=True)
                if not holder or int(market._holder_text(holder.text).split("/")[1])!=total:
                    continue
            else:
                fresh=vine_ui.shop_labels(fresh,image)
                if not market._store_identity(fresh,*identity):
                    continue
                check=market.read(fresh,image,slots=())
                if not check or (check.count,check.capacity)!=(used,total) or balance is not None and check.money!=balance:
                    continue
        except vine_ui.Moving:
            continue
        if not panel_confirm(ctx,action,image):
            continue
        if ((detail or fixed) and state.get("live_shop") and not state.get("holdings_reviewed")
                and not state["knowers"]):
            if fixed:
                title=fixed[1]
                body=_description(page,title.x,title.y)
            else:
                body=_body(page,detail[5])
            item=_held_profile(name,body,state,is_locked=bool(fixed) or locked(page,detail[5]))
            if item:
                state.setdefault("held_panels",{})[index]=item
                effect=f" · 当前可信度 +{item['panel_red']}" if "panel_red" in item else ""
                lock=" · 宿命禁售" if item["locked"] else ""
                ctx.log(f"知情者查阅 · 原第{index+1}格确认{name}"+effect+lock)
        ctx.log("知情者查阅 · 返回原店，持有栏未变"+("，余额一致" if balance is not None else ""))
        return fresh,image
    clicks.failed(ctx,"same_page",frame=ctx._frame,pending=True)
    raise RuntimeError("收起知情者详情已发出，未核清原店，未重复操作")


def review_existing(ctx,state,before,page,frame,identity):
    """只在无构筑的接手局第一次到店查阅已占槽。每次关闭都回读原店，缺失信息只影响该卡。"""
    from . import build
    if (not state.get("live_shop") or state.get("holdings_reviewed") or state["knowers"]
            or not before.observed or not before.count):
        return False
    seen=state.setdefault("held_panels",{})
    sent,source=ctx.delivered,frame
    for index in range(before.count):
        ctx.check()
        if index in seen:
            continue
        mark=_view(page,frame,before.count,index)
        if not mark:
            incidents.signal(ctx,"read",frame=frame,expected="牌局",sent_count=0)
            continue
        action=Action("查看知情者",identity,"待核",index,before.count,before.capacity,before.money,mark[2])
        if not issue(ctx,action):
            incidents.signal(ctx,"read",frame=ctx._frame,expected="牌局",sent_count=0)
            break
        ctx.log(f"知情者查阅 · 送达编号 {ctx.delivered} · 接手原局，查看第{index+1}位")
        restored=None
        for current in panel_frames(ctx,action):
            if current is None:
                continue
            view=vision.scan(current)
            if view.blocking_notice():
                clicks.failed(ctx,"blocked",frame=current)
                raise vision.ResourcePrompt("知情者详情出现额外提示")
            view=_panel_view(view,current,action)
            if view is None:
                continue
            # 无出售键的禁售说明有时也能读到品级。已证明原槽就收起，不再等报价按钮。
            locked_panel=locked_slot(view)
            if locked_panel and locked_panel[:3]==(index,before.count,before.capacity):
                if not panel_confirm(ctx,action,current):
                    continue
                restored=dismiss(ctx,view,current,state)
                break
            panel=panel_slot(view)
            if not panel:
                continue
            if panel[:3]!=(index,before.count,before.capacity):
                clicks.failed(ctx,"wrong_view",frame=current)
                break
            if not panel_confirm(ctx,action,current):
                continue
            view,current,detail=detail_retry(ctx,view,current,panel[:3],order=action)
            if current is ctx._frame and panel_visible(view):
                restored=dismiss(ctx,view,current,state,detail=detail)
            break
        if not restored:
            clicks.failed(ctx,"read",frame=ctx._frame)
            break
        page,frame=restored
    state["holdings_reviewed"]=True
    slots=state.pop("held_panels",{})
    names=[v["name"] for v in slots.values()]
    ordered=[v for i,v in sorted(slots.items()) if i<before.count and names.count(v["name"])==1]
    unknown=before.count-len(ordered)
    if build.capacity_matches(before.capacity,state.get("chapter"),sum(k.get("extra_slot",0) for k in ordered),unknown):
        state["knowers"]=ordered
        state["prior_slots"]=unknown
        # 先接手牌桌、后到首店才认清旧卡时，首手宽度与弃数已含旧加成。直接接店无首手则仍按基础值加。
        if "observed_bonuses" in state:
            state["observed_bonuses"]=frozenset(k["name"] for k in ordered if k["name"] in ("特权","挑剔"))
        ctx.log(f"构筑接手 · 原店逐位查阅 {len(ordered)}/{before.count} · "+
                (" → ".join(build.order_names(state)) or "未读清的原槽只计占位"))
    else:
        incidents.signal(ctx,"read",frame=ctx._frame,expected="牌局")
        ctx.log("构筑接手 · 原槽容量与已知扩容未核齐，按实占位置读本店")
    return ctx.delivered!=sent or ctx._frame is not source


def _safe(page, frame, order):
    from . import market
    market._check_resources(page)
    if (page.check_update().blocking_notice() or not market._store_identity(page, *order.identity)
            or page.has("是否", "确认", "充值", "退出", "支付", "放弃", "行程", "登录", "购买铁币")):
        return None
    page = vine_ui.shop_labels(page, frame)
    from modules.vine.table import shop_overlap
    if shop_overlap(page):
        return None
    if not page.has("桌边服务") or not page.has("下一回合"):
        return None
    visible = vine_ui.stable_shop_content(page)
    if visible is None or visible is page:
        return None
    visible.safe()
    return page


def target(frame, order):
    """持有卡和收起操作各自验证当前界面，不接受商店购买/刷新的凭据代用。"""
    from . import market
    try:
        page = _safe(vision.recognized(frame), frame, order)
    except vine_ui.Moving:
        return None
    if page is None or order.kind not in ("查看知情者", "收起知情者", "出售知情者"):
        return None
    if order.kind == "出售知情者":
        from . import exchange
        return exchange.sale_target(page, frame, order)
    if order.kind == "收起知情者":
        panel=panel_slot(page)
        if not panel:
            if locked_slot(page)!=(order.index,order.count,order.capacity,order.name):
                return None
        elif panel[:3]!=(order.index,order.count,order.capacity):
            return None
        if panel and order.name!="未核名":
            fixed=locked_slot(page)
            if fixed and fixed!=(order.index,order.count,order.capacity,order.name):
                return None
            detail=None if fixed else read_detail(page,frame,need_quote=False)
            if detail and detail[0]!=order.name or not (detail or fixed) and order.sent is not None:
                return None
        if order.balance is not None:
            amount=market.money(page,frame)
            if amount!=order.balance and (amount is not None or order.sent is not None):
                return None
        holder = market._holder(page, (243,196,414,269), order.count, positioned=True)
        if not holder or not holder.bounds:
            return None
        # 空白位随标题移动。触边时留足检测框，长文字横跨落点也必须排除。
        radius=position.RADIUS
        x=max(19,min(145+radius,holder.x-184))
        y=max(750-radius,min(750+radius,holder.y+518))
        if any((abs(t.x-x)<100 and abs(t.y-y)<70)
               or (t.bounds and t.bounds[0]<x+18 and t.bounds[2]>x-18
                   and t.bounds[1]<y+12 and t.bounds[3]>y-12) for t in page.labels):
            return None
        return vision.Label(order.kind, x, y, bounds=(x-18,y-12,x+18,y+12))
    if (panel_visible(page) or page.has("更换确认")
            or order.preview is not None and not _unchanged_panel(frame,order)):
        return None
    before = market.read(page, frame, slots=())
    if (not before or (before.count, before.capacity, before.money)
            != (order.count, order.capacity, order.balance)):
        return None
    mark = _view(page, frame, order.count, order.index)
    if not mark:
        return None
    x,y,badge = mark
    # 跟随持有栏重定位，以图标中部做相关匹配，允许指针悬停高亮改变边缘。
    part = order.badge[5:-5, 6:-6]
    if part.std()<=3 or cv2.matchTemplate(badge, part, cv2.TM_CCOEFF_NORMED).max() < .63:
        return None
    return vision.Label(order.kind, x,y,bounds=(x-21,y-13,x+21,y+13))


def verify(frame, order, point):
    order.reviewed = None
    order.cursor = None
    try:
        button=target(frame,order) if point and order.point==point else None
        if not button or not geometry.at_target(button,*point):
            if order.note_block:
                order.note_block("motion",frame,click=True,sent_count=0,expected="牌局")
            return False
        order.reviewed=frame,button.bounds
        return True
    except Exception as exc:
        if order.note_block:
            order.note_block("exception",frame,exc,click=True,expected="牌局")
        raise


def issue(ctx, order, *, repeat=False):
    """未发只重建原意图。已发导航仅消费公共层本次许可，出售不取得补点资格。"""
    bound=reading.scope(ctx)
    def locate(image):
        # 查看高等教育后，悬停图发生变化。只重定位未送达的原卡与原动作；
        # 出售还要核对新商品、钱包、卡名、卖价、宿命和本帧的同格票据。
        if image is None or image is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch or not reading.same_scope(ctx,bound):
            return None
        button=target(image,order)
        if not button:
            return None
        if order.kind=="查看知情者":
            area=_panel_area(vision.recognized(image),image,order)
            if order.preview is None:
                order.preview=area
        order.reviewed=order.cursor=order.capture=None
        order.point=button.x,button.y
        ctx._vine_store=image,button,order,ctx.frame_epoch,ctx.delivered
        return order.point
    try:
        order.note_block=ctx._watch.note_block
        # 真实失焦或读回中断后，主流程可能重新进入同一槽。已有送达不能在这里改作首次点击。
        last=vars(ctx).get("_last_click")
        key=last.panel_key if last else None
        if (not repeat and key and last.sent_at and last.before+1==ctx.delivered
                and key[:2]==(order.kind,order.identity) and key[3]==order.index):
            return clicks.failed(ctx,"receipt",frame=ctx._frame,pending=True)
        if repeat and (order.kind=="出售知情者" or not order.sent
                       or order.sent is not vars(ctx).get("_last_click") or not order.sent.requested):
            return False
        point=locate(ctx._frame)
        if not point:
            if repeat:
                return clicks.failed(ctx,"motion",frame=ctx._frame)
            step=reading.Step(ctx)
            for image in step.after(ctx._frame):
                point=locate(image)
                if point and step.check():
                    break
            else:
                return False
        click_result.once(ctx,*point,pending=order.kind=="出售知情者",relocate=None if repeat else locate)
        order.sent=vars(ctx).get("_last_click")
        return True
    except screen_guard.NavChanged as exc:
        if repeat or not click_result.unsent(ctx,bound):
            raise
        incidents.signal(ctx,"motion",frame=ctx._frame,error=exc,sent_count=0)
        ctx.log(f"知情者查阅 · {order.kind}第{order.index+1}位在补读后仍无法定位，已核实未发送")
        return False
    finally:
        order.reviewed=order.cursor=order.capture=None
        order.note_block=None
        ctx._vine_store=None


def from_store(ctx, state, before, icons, index):
    """复用同一帧、同一实测持有栏的图标序列。无身份或图标缺失时不创建动作。"""
    from . import market
    names = state["knowers"]
    if state.get("prior_slots") or not 0<=index<len(names)==before.count==len(icons):
        return None
    identity = market._shop_round(ctx, state)
    if icons[index] is None or not identity:
        return None
    return Action("查看知情者",identity,names[index]["name"],index,before.count,
                  before.capacity,before.money,icons[index])
