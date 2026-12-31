"""住宿激励。按本次授权、可用精力和保留线选择档位，选书、实领与离开分别记账。"""
from dataclasses import dataclass
import re

from modules.control.vision import position
from modules.dungeon.repeat import offer
from modules.hotel import hotel_layout as layout,hotel_vision as vision
from modules.hotel.hotel_actions import confirm,press,send_located,stable
from modules.hotel.hotel_routes import active_goal
from modules.hotel.hotel_session import insist

ROOM=('住宿激励领取页',)
OPEN='incentive_open'
TWICE='incentive_double'
TAKE='incentive_take'
CLOSE='incentive_close'
STEPS=(OPEN,TWICE,TAKE,CLOSE)


@dataclass(frozen=True)
class Quote:
    balance:int
    cost:int
    claim:object


def remaining(ctx):
    """只扣本次任务已核实的领取。跨房、战败重开和换档沿用同一本明细，不借旧档金额。"""
    budget=getattr(ctx,'hotel_budget',None)
    reserve=getattr(ctx,'hotel_reserve',None)
    claims=getattr(ctx,'hotel_claims',None)
    insist(type(budget) is int and budget>=0 and budget%60==0 and type(reserve) is int and 0<=reserve<=240
           and isinstance(claims,list),'本次旅馆精力分配或保留值未绑定')
    return budget-sum(cost for _,cost,_ in claims)


def enabled(ctx):
    """只有本次主动勾选才找激励。本次实读不足一份后直接过门，不为查余额再开窗。"""
    return bool(getattr(ctx,'hotel_claim_energy',False) is True and not getattr(ctx,'hotel_books_only',False)
                and ctx.hotel_mode==ctx.hotel_permit and ctx.hotel_mode in ('单局','自动推关')
                and not ctx.claim_attempted and not ctx.paid and not getattr(ctx,'hotel_energy_short',False)
                and min(remaining(ctx),240-ctx.hotel_reserve)>=60)


def bound(ctx):
    """本号本局的领取与收尾共用来源。关窗和核旧单不依赖新任务的消费开关。"""
    j=ctx.journal
    from modules.hotel.hotel_reward_route import selected
    return bool(selected(ctx) and not j.broken and not j.interposed and not j.deferred()
                and not j.issued('checkout') and j.receipt('start') and ctx.hotel_window_ok())


def eligible(ctx):
    """有指定时核本局实选两本。周分和推关未指定时沿用登记原档的游戏设置。"""
    if not enabled(ctx) or not bound(ctx):
        return False
    j=ctx.journal
    if not ctx.hotel_books:
        return True
    scope=(j.begin,ctx.hotel_books)
    if getattr(ctx,'hotel_order_scope',None)!=scope:
        r=j.before_entry(('wish_apply',))
        fields=r['result'].split(' · ') if r and r['state']=='确认' else ()
        if not (len(fields)==4 and fields[0]==active_goal(j).label and fields[3]=='未领取'
                and set(fields[2].split('、'))==set(ctx.hotel_books)):
            return False
        ctx.hotel_order_scope=scope
    return True


def note(ctx,frame,tag):
    """只转交本轮遮号的实物区，不用观察回调触发任何动作。"""
    import numpy as np
    cb=getattr(ctx,'hotel_reward_observer',None)
    if cb and frame is not None:
        image=frame.copy()
        l,t,r,b=position.UID_MASK
        image[t:b,l:r]=0
        cb(tag,np.frombuffer(image.tobytes(),dtype=image.dtype).reshape(frame.shape))


@vision.frame_value
def window(frame):
    """实机住宿激励的标题、说明和底部按钮。没有先选档再领取的单选列表。"""
    main=layout.expanded(frame,[(444,240,786,334),(797,507,1147,590),(457,712,1460,806)])
    if main.has('购买','支付','充值','补充','稳定剂','兑换','消耗行程','放弃挑战'):
        return None
    if main.has('住宿激励') and main.has('单倍领取','双倍领取'):
        return main


@vision.frame_value
def balance(frame):
    """两个选项共用本帧精力。缺数、冲突不借旧单补齐。"""
    if window(frame):
        wallet=layout.expanded(frame,[(1650,16,1895,108)])
        amount,conflict=offer._balance(frame,wallet)
        if not conflict and amount is not None and amount>=0:
            return amount


def quote(ctx,frame):
    """先核实同帧余额和本次可用额，再定位完整的双倍或单倍按钮及对应数字。"""
    main=window(frame)
    amount=balance(frame)
    if amount is None:
        return None
    usable=min(remaining(ctx),amount-ctx.hotel_reserve)
    if usable<60:
        return Quote(amount,0,None)
    for cost in (120,60):
        if cost<=usable:
            row=option(main,amount,cost,frame=frame)
            if row:
                return row


def option(main,amount,cost,*,frame=None):
    """把同一行实际显示的消耗、按钮和位置绑定。"""
    if cost==120:
        name,box='双倍领取',(1280,716,1439,803)
    else:
        name,box='单倍领取',(932,716,1090,803)
    hits=[a for a in main.labels if a.bounds and vision.page_score(a.confidence)]
    controls=[a for a in hits if layout.word(a.text)==name and position.inside(a.x,a.y,box)]
    if not controls and frame is not None:
        # 同一行的图标、红价和按钮偶尔粘在一起，只补读所缺的按钮。
        located=layout.one(frame,name,box)
        if located and layout.word(located.text)==name:
            controls=[located]
    if len(controls)!=1 or not layout.measured(controls[0]):
        return None
    button=controls[0]
    # 价格和按钮在同一条横条内，图标与乘号可能合并成一个识别框。
    prices=[int(m[1]) for a in hits if 0<button.x-a.x<236 and abs(a.y-button.y)<57
            and (m:=re.fullmatch(r'[xX×]?(\d+)',a.text.replace(' ','')))]
    if not prices and frame is not None:
        # 余额不足时单倍的红色 ×60 与精力图标连成一个框。从本帧同一按钮
        # 字心反推图标后的完整数字带，只补缺失的读数。已有数字冲突时绝不以预期值替代。
        x,y=int(button.x),int(button.y)
        boxes=[layout.clip(frame,(x-l,y-h,x-r,y+h)) for l,r,h in
               ((151,85,18),(154,80,21),(144,88,20),(148,82,16))]
        seen=[]
        for raw,q in vision.words_at(frame,*boxes):
            m=re.fullmatch(r'[xX×]?(\d+)',layout.word(raw))
            if m and vision.page_score(q):
                seen.append(int(m[1]))
        if len(seen)>=2 and len(set(seen))==1:
            prices=seen[:1]
    if prices==[cost]:
        return Quote(amount,cost,button)


def title(ctx):
    """当前登记目标与指定组合只写入本局，未指定时不推测游戏里已有的书名。"""
    return active_goal(ctx.journal).label+' · '+('、'.join(ctx.hotel_books) or '沿用原档')


def source(ctx):
    """从本局已发的交互找原房。恢复时即使本次不再选书也只能核旧单，不能补发。"""
    from modules.hotel.hotel_book_index import POOLS
    j=ctx.journal
    origin=j.origin(OPEN)
    if not origin:
        return None
    goal=active_goal(j)
    label,_,choice=origin['result'].partition(' · ')
    if label not in (goal.label,goal.legacy_label):
        return None
    books,_,room=choice.partition(' · ')
    if books not in ('沿用原档','只看报价'):
        pair=books.split('、')
        if len(pair)!=2 or len(set(pair))!=2 or not all(v in POOLS[goal.theme] for v in pair):
            return None
    if not room:
        # 旧交互没有附房号，只读其紧邻的本局末房移动回执。
        prior=j.history[origin['n']-2] if origin['n']>j.begin+1 else None
        match=prior and re.fullmatch(r'walk_([1-9]\d?)_住宿激励',prior['step'])
        if match and prior['state']=='确认' and '结算指引仍在' in prior['result']:
            return int(match[1]),int(match[1])
        return None
    match=re.fullmatch(r'第([1-9]\d?)/([1-9]\d?)房',room)
    if match:
        index,total=map(int,match.groups())
        if index<=total:
            return index,total


def recoverable(ctx):
    """续接仅认本号已载入的原送达和实见的后继。没有旧单消费许可，也不借用周记录。"""
    j=ctx.journal
    key=j.pending
    if not j.continuing or not bound(ctx) or key not in STEPS or not submitted(j,key):
        return False
    sent,origin=j.pending_send,j.origin(key)
    spot=source(ctx)
    if not (spot and sent and origin and sent['step']==key and origin['n']+1==sent['n']<=j.loaded):
        return False
    here=getattr(ctx,'hotel_room_here',None)
    if key==CLOSE:
        goal=active_goal(j)
        return bool(here in (ROOM,(goal.theme,goal.rank,*spot)))
    if key==TAKE:
        # 只让已出现实收提示的同号原单进入结果复核，仍在领前页时不碰任何按钮。
        frame=getattr(ctx,'hotel_last_frame',None)
        return bool(here and frame is not None and received(frame))
    return here==ROOM


def submitted(j,key):
    """只看最近一次已发的交互。其他房的领取不占本房，同一面板最多领一次。"""
    opened=j.origin(OPEN)
    row=j.origin(key)
    return bool(opened and row and row['n']>=opened['n'])


def completed(ctx,place):
    """同一房已经实收并回房，或已确认本次精力不足后退回。进程重接也不重复开礼盒。"""
    j=ctx.journal
    done=j.receipt(CLOSE)
    if not done or source(ctx)!=place[2:] or done['n']<j.origin(OPEN)['n']:
        return False
    return True


def open_offer(ctx,place):
    """仅主动勾选且至少还能支付一份时，打开同房的激励领取面板。"""
    from modules.hotel import hotel_checkout as checkout,hotel_reward_route as route,hotel_pointer
    j=ctx.journal
    insist(eligible(ctx) and not j.pending and source(ctx)!=place[2:],
           '本房住宿激励已有交互或消费条件变化，先核实际后继')
    label=title(ctx)+f' · 第{place[2]}/{place[3]}房'
    def check(f):
        return bool(eligible(ctx) and source(ctx)!=place[2:] and hotel_pointer.locked(ctx,f)
                    and route.room_site(ctx,f)==place and not checkout.interaction_label(f)
                    and route.gift_key(f))
    note(ctx,ctx.hotel_last_frame,f'第{place[2]}房-激励真实入口')
    ctx.note('本次领取目标 · '+label+' · 核实可用精力与实际消耗')
    press(ctx,OPEN,check,detail=label)
    handle(ctx)


def close_due(ctx):
    """已核实原窗、尚未送出关闭。中断后只允许收尾，不能把旧开窗变成新消费。"""
    j=ctx.journal
    row=j.prior
    if (j.pending or not row or row['step'] not in (OPEN,TWICE,TAKE) or not bound(ctx)
            or row is not j.receipt(row['step']) or not submitted(j,row['step'])
            or submitted(j,CLOSE) or not source(ctx)):
        return None
    if row['step']==TAKE:
        return row
    if not submitted(j,TAKE) and (row['n']<=j.loaded or row['result'].endswith('，未领取')):
        return row


def close_quote(ctx,spot,detail,*,known=False):
    """只关闭原房未领面板。领取已送达时不得在这里关闭或重发。"""
    j=ctx.journal
    def dismiss(f):
        panel=window(f)
        if not panel or submitted(j,TAKE) or submitted(j,CLOSE) or not bound(ctx) or source(ctx)!=spot:
            return None
        title_hits=[a for a in panel.labels if layout.word(a.text)=='住宿激励' and a.bounds
                    and position.inside(a.x,a.y,(444,240,786,334))]
        if len(title_hits)==1:
            # 实机右上叉号相对本帧标题中心向右 904 像素。
            return int(title_hits[0].x)+904,int(title_hits[0].y)
    hit=dismiss(ctx.hotel_last_frame) if known and ctx.hotel_last_frame is not None else None
    if not hit:
        hit=stable(ctx,dismiss,seconds=2,frames=1)
    insist(hit,'等待关闭原激励窗口')
    if known:
        confirm(ctx,j.pending,detail)
    send_located(ctx,CLOSE,dismiss,'关闭未领取的住宿激励',detail,hit,ctx.focus_epoch)
    return finish_return(ctx,spot)


def handle(ctx):
    """先核已发动作。本人关闭领取、旧单续核或本轮额度不足都不能再发消费。"""
    j=ctx.journal
    spot=source(ctx)
    previous=close_due(ctx)
    if previous:
        if previous['step']==TAKE:
            return result(ctx)
        return close_quote(ctx,spot,f'第{spot[0]}房仅关闭原面板，未领取')
    insist(bound(ctx) and j.pending in STEPS and j.pending_send and spot and submitted(j,j.pending),
           '没有同局本房的住宿激励来源')
    if j.pending==CLOSE:
        return finish_return(ctx,spot)
    if j.pending==TAKE:
        return result(ctx)
    if j.pending_send['n']<=j.loaded or not eligible(ctx):
        return close_quote(ctx,spot,f'第{spot[0]}房仅关闭原面板，未领取',known=True)
    info=stable(ctx,lambda f:quote(ctx,f),seconds=10,frames=1,transition=True)
    insist(info,'已打开住宿激励，等待实读当前精力、档位和消耗')
    amount=info.cost
    if not amount:
        ctx.hotel_energy_short=True
        detail=f'第{spot[0]}房精力 {info.balance}/240，扣除保留值后不足一份，未领取'
        return close_quote(ctx,spot,detail,known=True)
    def locate(f):
        if not eligible(ctx) or submitted(j,TAKE) or source(ctx)!=spot:
            return None
        # 准备记录写入的领前值必须与临按所见一致，不能用较早的高余额覆盖新读数。
        if balance(f)!=info.balance or min(remaining(ctx),info.balance-ctx.hotel_reserve)<amount:
            return None
        current=option(window(f),info.balance,amount,frame=f)
        return layout.measured(current.claim) if current else None
    epoch=ctx.focus_epoch
    hit=layout.measured(info.claim)
    insist(hit and eligible(ctx) and not submitted(j,TAKE),'本房激励已领取或目标变化，未发送')
    caption='双倍领取' if amount==120 else '单倍领取'
    ctx.note(f'本房精力 {info.balance}/240 · 实读{caption} ×{amount} · 直接领取一次')
    note(ctx,ctx.hotel_last_frame,f'第{spot[0]}房-已核实领取前')
    confirm(ctx,j.pending,f'第{spot[0]}房精力 {info.balance}/240 · {caption} {amount}')
    detail=f'{info.balance}|{amount}|{j.begin}'
    send_located(ctx,TAKE,locate,caption+f' · 消耗 {amount} 精力',detail,hit,epoch)
    return result(ctx)


@vision.frame_value
def received(frame):
    """只认实收标题与底部留白提示同帧出现。具体归属另核本号原房和已发送的领取。"""
    from modules.hotel.hotel_pages import blank_hint
    hint=blank_hint(frame)
    if not hint:
        return None
    head=layout.expanded(frame,[(733,144,1187,315)])
    if head.has('已获得','获得奖励','已领取') and not head.has('购买','补充','确认','消耗'):
        # 与 blank_close.Hint.contains 一致，临按只接收在本帧已排除文字的留白内的点。
        x,y=hint.point
        return layout.Control(hint.caption,hint.point,(x-34,y-5,x+35,y+6))


def result(ctx):
    """已送达领取只查实物。新任务不把旧单回读计入本次预算，也不为关窗重复扣款。"""
    j=ctx.journal
    sent=j.origin(TAKE)
    spot=source(ctx)
    insist(sent and spot and submitted(j,TAKE) and not submitted(j,CLOSE),'缺少本房领取送达或关闭已发送')
    before,cost,entry=map(int,sent['result'].split('|'))
    insist(entry==j.begin and cost in (60,120) and cost<=before<=240,'本局领取来源不符')
    def shown(f):
        if bound(ctx) and source(ctx)==spot and j.origin(TAKE) is sent and not submitted(j,CLOSE):
            return received(f)
    fresh=vision.current_frame(ctx) if sent['n']<=j.loaded else None
    hit=shown(fresh) if fresh is not None else None
    if not hit:
        hit=stable(ctx,shown,seconds=9,frames=1,transition=True)
    insist(hit,'领取已送达，保留当前实收画面，不重复领取')
    if j.pending==TAKE:
        current=j.pending_send['n']>j.loaded
        note(ctx,ctx.hotel_last_frame,f'第{spot[0]}房-实际领取后')
        proof='实物已留图' if getattr(ctx,'hotel_reward_observer',None) else '实物已核实'
        # 保持原账字段，供同号旧单核对。玩家摘要单独生成，不展示领前面板。
        confirm(ctx,TAKE,f'第{spot[0]}房已见领取结果，报价 {cost}，领前 {before} · '+proof)
        if current:
            number=j.receipt(TAKE)['n']
            if not any(n==number for _,_,n in ctx.hotel_claims):
                ctx.hotel_claims.append((before,cost,number))
            if before-cost-ctx.hotel_reserve<60:
                ctx.hotel_energy_short=True
    insist(not j.pending and j.receipt(TAKE) and j.receipt(TAKE)['n']>sent['n'],
           '未核实本房实收，不发送关窗')
    send_located(ctx,CLOSE,shown,'关闭本次实收提示',str(sent['n']),hit,ctx.focus_epoch)
    return finish_return(ctx,spot)


def finish_return(ctx,spot):
    """只回读到达原房，无论实收还是精力不足都不再点第二次领取。"""
    from modules.hotel import hotel_reward_route
    from modules.hotel.hotel_pages import offer_overlay
    def returned(f):
        if window(f) or offer_overlay(f):
            return None
        here=hotel_reward_route.room_site(ctx,f)
        return here if here and here[2:]==spot else None
    after=stable(ctx,returned,seconds=11,frames=1,transition=True)
    insist(after and after[2:]==spot,'奖励页已关闭，等待回原房')
    confirm(ctx,CLOSE,f'已回同局第{spot[0]}房')
    update_summary(ctx)
    hotel_reward_route.visit(ctx,spot[0]).done=True


def update_summary(ctx):
    """按本次实际确认行汇总本局。原任务的收尾和本次实领单列。"""
    j=ctx.journal
    hits=[]
    for _,cost,n in ctx.hotel_claims:
        if n>j.begin:
            row=j.history[n-1]
            insist(row['state']=='确认' and row['step']==TAKE,'本次精力明细与实收记录不符')
            room=row['result'].partition('房')[0]+'房'
            hits.append(room+f'实领，消耗 {cost} 精力')
    if not hits and j.receipt(TAKE):
        hits.append('原单实收已核实')
    closing=j.origin(CLOSE)
    if (closing and closing['result'].endswith('，未领取') and j.receipt(CLOSE)
            and j.receipt(CLOSE)['n']>closing['n']):
        hits.append('原激励面板已关闭，未领取' if '报价' in closing['result'] else closing['result'])
    ctx.hotel_prize_summary='，'.join(hits) if hits else None
