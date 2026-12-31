"""旅馆事件免费纪念品。在三列实读增益中按当局收益选择，不进入商店。"""
from modules.hotel import hotel_layout as layout
from modules.control.vision import position
from modules.hotel import hotel_vision as vision
from modules.hotel.hotel_actions import stable,click,confirm,send_located
from modules.hotel.hotel_session import insist
from modules.hotel.hotel_rewards import rewards,lit,confirm_target,preselect,choice_origin
from modules.hotel.hotel_strategy import current

# 目前只开放核过全文的卡。分数为无购物的本局偏好。效果相同的编号保留歧义，不拿目录标价当实价。
EFFECTS={
    '秘密雪克杯':('获得该纪念品时，立刻获得1~2张随机礼宾卡。','1/2',90),
    '启动资金':('战斗开始时，额外获得100张入住招待券。','100',5),
    # 仅剩首领战时没有后续事件。保留两条目录参数差异，不把待发生的事件收益作实收。
    '上行债券':('获得该纪念品后，每完成1个事件，获得当前10%的入住招待券。','1/10%',0),
    '促销优惠券':('获得该纪念品后，所有商品的购买价格降低30%。','30%',0),
    # 实读的累计效果。仅作纪念品打分，不能产生购买或扣券动作。
    '公正之秤':('累计消耗400张入住招待券后，触发1次纪念品选择。','400/1',22),
    # 只计本次卡面提供的被动。是否刷新由本组是否有适配项和当前明示的次数、券价决定。
    '警用餐盒':('获得该纪念品后，每次选择礼宾卡奖励时可额外刷新1次。','1',1),
    '祈梦之罟':('获得该纪念品后，每次选择纪念品奖励时可额外刷新1次。','1',1),
}

def same_effect(text,spec):
    """同名卡的数字、方向和比例必须吻合，普通说明复用公共文字近似匹配。"""
    import re
    from modules.recovery.ocr_review import closest_text
    body,known=(layout.word(v).rstrip('。.') for v in (text,spec[0]))
    if body==known:
        return True
    values=r'[-+]?\d+(?:\.\d+)?%?|降低|增加|失去|扣除|支付|不足|取消|确认'
    if re.findall(values,body)!=re.findall(values,known):
        return False
    plain=lambda v:re.sub('[^一-鿿]','',v)
    return bool(closest_text(plain(body),(plain(known),)))


def relics(frame):
    """返回有三种免费选项且无确认弹框的纪念品页，不把同名商店货架当作赠品。"""
    items=rewards(frame,'纪念品')
    if items and len({i.name for i in items})==3:
        return items
    return None

def selected(frame):
    """确认只有一列亮蓝边，对应内容仍为可选的正向增益。"""
    cols=lit(frame)
    if len(cols)!=1 or not confirm_target(frame):
        return None
    return next((i for i in relics(frame) or () if i.x==cols[0]),None)

def decide(ctx,items,*,ranked=False):
    """同名不同编号只有限制和参数全部一致才共用。核对屏幕全文后选直接受益较大的项。"""
    p=current(ctx)
    candidates=[]
    from modules.hotel.hotel_strategy import score
    from modules.hotel.hotel_event import event_stage
    # 只用本次事件实读角标。重进后仍可用已发 F 找回房号，穿门或来路不明则不给未来收益加分。
    stage=event_stage(ctx.journal)
    remaining=stage[1]-stage[0] if stage else None
    for item in items:
        if not item.description:
            continue
        rows=ctx.catalog.lookup('纪念品',item.name)
        if not rows or not all(r['限制对象'] in ('',p.actor) for r in rows):
            continue
        spec=EFFECTS.get(item.name)
        if spec:
            # 已收录的同名变体不能借普通评分绕过全文核对。其他列照常比较。
            if not same_effect(item.description,spec):
                continue
            value=spec[2]
        else:
            from modules.hotel.hotel_strategy import RISK
            if (len({(r['限制对象'],r['效果检索']) for r in rows})!=1
                    or any(word in item.description for word in RISK)):
                continue
            value,_=score(p,(),item.description,title=item.name,life=getattr(ctx,'hotel_life',None))
        # 余量按当前实际总房数估算机会。末战前不计未来商店价值，多房则允许折扣和额外资金。
        if remaining is not None and remaining>1:
            value=max(value,{'启动资金':min(66,remaining*11),'促销优惠券':min(71,remaining*12),
                             '上行债券':min(32,remaining*5),'警用餐盒':9}.get(item.name,0))
        candidates.append((value,item))
    if not candidates and ranked:
        return []
    insist(candidates,'此次免费纪念品没有可核实的候选')
    ctx.log(p.actor+' · 纪念品按本局可用性排序 '+str([(i.name,n) for n,i in candidates]))
    return candidates if ranked else max(candidates,key=lambda pair:pair[0])[1]

def original_exit(ctx,frame):
    """沿用整局对同房进战、原事件和完整选门的判断。"""
    from modules.hotel.hotel_event import gain_exit
    return gain_exit(ctx.journal,frame)

def collect_relic(ctx,*,once=False,items=None):
    """实际出现纪念品选择即可比较三列。已发只回读，单步时交还当前页面分流。"""
    j=ctx.journal
    insist(j.active,'无本局进度')
    if not (j.pending or '').startswith('relic_accept_'):
        items=items or stable(ctx,relics,seconds=5,frames=1)
        if items and len({item.name for item in items})!=3:
            items=None
        insist(items,'尚未实读本房的免费纪念品')
        key=j.pending or ''
        if key.startswith('relic_') and not key.startswith('relic_accept_'):
            # 上次已经点过，哪怕角色状态或评分发生变化，也只能找回当前三列中的原件。
            chosen=[item for item in items if 'relic_'+item.name==key]
            insist(len(chosen)==1,'纪念品预选与当前候选不一致')
            best=chosen[0]
        else:
            insist(not j.pending,'免费选择前仍有未核账目')
            choices=decide(ctx,items,ranked=True)
            if not choices:
                from modules.hotel.hotel_pages import wait_missing
                return wait_missing(ctx,vision.current_frame(ctx),'纪念品名称或效果待补读')
            if once and len(choices)==len(items) and not any(n>0 for n,_ in choices):
                from modules.hotel.hotel_refresh import request
                if request(ctx,'纪念品',items):
                    return
            best=max(choices,key=lambda pair:pair[0])[1]
            key='relic_'+best.name
            preselect(ctx,'纪念品',best,key,items)
            if once:
                return
        accept='relic_accept_'+best.name
        detail=choice_origin(j,key,'纪念品',best)
        from modules.hotel.hotel_rewards import COLUMNS,original_choice,quick_mark,old_effect
        # 旧准备行可能根本没有组信息。不能解析空串或借同名推断效果，绑定当前实读的完整组。
        old=original_choice(detail) if detail else None
        names=old[2] if old else [v.name for v in items]
        strict=j.origin(key)['n']<=j.loaded
        if not old or old[3] is None:
            insist(old_effect(ctx,'纪念品',best),'旧纪念品预选的同名效果尚未核清')
        group=tuple(zip(COLUMNS,names))
        def same_selection(f):
            return quick_mark(f,best,'纪念品',selected_now=True,group=group,strict=strict)
        frame=vision.current_frame(ctx)
        point=(same_selection(frame) if frame is not None else None) or stable(ctx,same_selection,seconds=5,frames=1)
        epoch=ctx.hotel_read_epoch
        insist(point,'纪念品选中状态变化，保留已发步骤')
        if j.pending:
            confirm(ctx,key,'确认选中纪念品 '+best.name)
        send_located(ctx,accept,same_selection,'确认免费纪念品 '+best.name,detail,point,epoch)
        if once:
            return
    if j.pending=='relic_accept_秘密雪克杯':
        cards=stable(ctx,card_notice,seconds=4.5,frames=1)
        if cards:
            return close_notice(ctx,first=cards)
    state=stable(ctx,lambda f:original_exit(ctx,f),seconds=8,identity=lambda v:v[0])
    if state:
        confirm(ctx,j.pending,'免费增益后第'+str(state[0])+'房选门 '+str(state[1:]))
        ctx.hotel_life=None
    else:
        ctx.note('纪念品选择已发，保留后继页面核对')
    return state

def card_notice(frame,*,expected=None):
    """确认纪念品自动发卡页。只认获得礼宾卡标题、居中卡面和明确关闭说明。"""
    from modules.hotel.hotel_pages import blank_hint
    if not blank_hint(frame):
        return None
    p=layout.expanded(frame,[(771,22,1165,99),(792,846,1124,936),(435,408,1484,711),
                             (739,765,1237,830),(1523,935,1881,1034)])
    from modules.hotel.hotel_counter import notice_panel,notice_heading
    p=notice_panel(frame,p,'礼宾卡')
    if p is None:
        return None
    headings=[t for t in p.labels if t.bounds and t.confidence>.54 and notice_heading(t)]
    if (len(headings)!=1 or notice_heading(headings[0])!='获得礼宾卡' or
            not vision.page_score(headings[0].confidence) or not position.near(headings[0].x,headings[0].y,961,61)):
        return None
    # 每张赠卡单独定位。双卡与单卡的候选区可能相交，按完整标题个数、列顺序和同列正文消歧。
    catalog=getattr(vision.controller(),'catalog',None)
    if not catalog:
        return None
    titles=[]
    for t in p.labels:
        if (not t.bounds or t.confidence<.47 or
                not any(position.near(t.x,t.y,x,429) for x in (752,964,1177))):
            continue
        name=t.text
        col=sorted((v for v in p.labels if abs(v.x-t.x)<162 and 41<v.y-t.y<270
                    and v.confidence>.58 and len(v.text)>=5),key=lambda v:v.y)
        body=''.join(v.text for v in col)
        if not body:
            continue
        if name.startswith('暮') and name.endswith('沉') and '击晕1次' in body and '延长5秒' in body:
            name='暮霭昏沉'
        elif name.endswith('大醉') and 3<=len(name)<=4 and all(
                k in body for k in ('造成暴击伤害时','目标最大生命值1%','冷却时间3秒')):
            name='酩酊大醉'
        elif t.confidence<.59:
            continue
        actual=catalog.item_name(name,kind='礼宾卡',expected=expected)
        if actual and (actual==name or vision.page_score(t.confidence)):
            titles.append((t.x,t.y,actual))
            if expected==actual and name!=actual:
                from modules.hotel.hotel_counter import evidence
                evidence(vision.controller(),'礼宾卡',name,actual)
    titles.sort()
    if len(titles) not in (1,2):
        return None
    if not all(position.near(x,y,u,429) for (x,y,_),u in zip(titles,(964,) if len(titles)==1 else (752,1177))):
        return None
    if len(titles)==2 and titles[1][0]-titles[0][0]<324:
        return None
    return tuple(t for _,_,t in titles)

def close_notice(ctx,*,first=None):
    """只关闭本次选杯之后的自动发卡页。不把获得物品当作下一次选择或领取。"""
    j=ctx.journal
    key='relic_accept_秘密雪克杯'
    insist(j.active,'本局尚未登记')
    if j.pending!='notice_close':
        cards=stable(ctx,card_notice,seconds=6,first=first)
        insist(cards and all(ctx.catalog.lookup('礼宾卡',name) for name in cards),'没有证实自动发放礼宾卡')
        if j.pending==key:
            confirm(ctx,key,'实收礼宾卡 '+'、'.join(cards))
        prev=j.confirmed
        insist(not j.pending and prev and prev is j.prior and prev is j.receipt(key)
               and j.origin(key) and j.origin(key)['n']+1<prev['n']
               and prev['result']=='实收礼宾卡 '+'、'.join(cards),
               '未收到原选择的回执')
        from modules.hotel.blank_close import bound_target
        from modules.hotel.hotel_pages import blank_hint
        target=bound_target(blank_hint,lambda f:card_notice(f)==cards)
        click(ctx,'notice_close',target,'关闭已核清的礼宾卡结果')
    prev=j.receipt(key)
    origin=j.origin('notice_close')
    insist(prev and prev is j.prior and prev['result'].startswith('实收礼宾卡 ')
           and origin and j.pending_send and prev['n']<origin['n']
           and origin['n']+1==j.pending_send['n'],'关闭提示缺少本次赠卡来源，保留待核')
    state=stable(ctx,lambda f:original_exit(ctx,f),seconds=8,identity=lambda v:v[0])
    insist(state,'关闭指令已发，等待实际房号和选门提示')
    confirm(ctx,'notice_close','免费增益后第'+str(state[0])+'房选门 '+str(state[1:]))
    ctx.hotel_life=None
    return state
