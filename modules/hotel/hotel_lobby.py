"""旅馆普通页文字和大厅识别。定位与评分只提供证据，输入仍由调用方独立核实。"""
import math
from modules.control.vision import vision as shared
from modules.hotel import hotel_layout as layout
from modules.hotel import hotel_vision as vision


# 公共补读接口按 >= minimum 判断。用紧邻的浮点数表达严格大于，不把 60.01% 舍成 60%。
PAGE_MIN=math.nextafter(shared.PAGE_SCORE,1.)


def readable(score):
    """只用于普通页面文字，图标、金额、账号与奖励回执各用自己的判据。"""
    return shared.PAGE_SCORE<score<=1


def page_word(frame,item,names):
    """只在实测框补认同一行。普通页名取同组唯一近似项，收费、验证和否定文字仍按原文。"""
    if not item.bounds or item.sample is not None or not item.text:
        return None
    if item.text in names:
        if readable(item.confidence):
            return item
        names=(item.text,)
    else:
        if any(mark in item.text for mark in ('领取','购买','消费','消耗','扣除','付费','支付','充值','兑换',
                                              '确认','取消','放弃','终止','是否','验证','登录','未','不可','不足')):
            return None
        # 二字按钮只收原文。不同的操作或已知题名不按字距互相替换。
        names=tuple(n for n in names if len(n)>=3 and n not in (
            '终止并结算','退出战斗','重新挑战','登记入住','续订客房','继续入住','继续探索','积分兑换'))
    if item.text not in names and readable(item.confidence) and item.text not in (
            vision.PAGE_LABELS | shared.PAGE_WORDS):
        corrected=shared.ocr_review.nearest_heading(item.text,names,vision.FUZZY_TITLES)
        if corrected:
            from dataclasses import replace
            return replace(item,text=corrected)
    hit=shared.ocr_review.measured(frame,item,names,minimum=PAGE_MIN)
    return hit if hit.text in names and readable(hit.confidence) else None


def page_label(frame,names,box):
    """普通页名和导航文字沿用公共实测范围、边缘及重名保护，不再套用非页名的默认分数。"""
    names=(names,) if isinstance(names,str) else tuple(names)
    def locate():
        items=shared.measured_labels(frame,box)
        hits=[t for t in items if t.text in names]
        if hits:
            hit=page_word(frame,hits[0],names) if len(hits)==1 else None
        else:
            found=[w for t in items if (w:=page_word(frame,t,names))]
            hit=found[0] if len(found)==1 else None
        if hit:
            l,t,r,b=hit.bounds
            x,y,u,v=shared.text_area(box)
            if x<l<r<u and y<t<b<v:
                return hit
    return layout.remember(frame,('普通页字',names,tuple(box)),locate)


def page_button(frame,names,box):
    """只交付实测文字内部的点。任何付费、奖励或确认操作不得用此函数代替专用校验。"""
    return layout.measured(page_label(frame,names,box))


# 按 1920×1080 旅馆大厅标定。每个文字只允许出现在对应位置，数值不作跨局常量。
标题区 = [(40,30,320,105),(50,175,255,267),(50,285,247,372),
          (1600,36,1780,100),(1640,765,1875,850),(1410,868,1670,939),(1115,947,1355,1030)]
标题 = ('希尔伯特旅馆','会员特权','每周报酬','规则说明','摩登时代层级','窃语与秘辛层级','辉煌岁月层级')
# 等级实测用窄框避开上方花纹及下方横线，另从完整等级块复读校验。
读数区 = [(82,228,140,252),(81,230,146,250),(71,326,223,365),(75,430,175,466),(111,469,265,507),(75,403,140,434)]

def week_pair(value):
    """只从本帧读到的周分返回结果。周分不靠房号、红点或上次通关分数推算。"""
    import re
    match=re.fullmatch(r'(?:每周报酬|每周积分)?(\d{1,4})/3000',layout.word(value or '').replace(',',''))
    if match and int(match[1])<=3000:
        return int(match[1]),3000


@vision.frame_value
def weekly(图):
    """退房和开场是同一左栏。标题下的整行是周分，上下相邻是会员数和等级。"""
    pair=week_pair(layout.number(图,(读数区[2],(72,330,208,358),(75,323,217,369)),r'[0-9]{1,4}[/／]3000'))
    if pair:
        return pair
    from modules.control.vision import position
    title=page_label(图,'每周报酬',标题区[2])
    if not title:
        return None
    x,y=int(title.bounds[0]),int(title.y)
    panel=vision.sections(图,[layout.clip(图,(x-24,y-23,x+184,y+62))])
    pairs={p for row in panel.labels if row.bounds and readable(row.confidence)
           and position.inside(row.x,row.y,读数区[2]) and y-2<row.y<y+57
           and (p:=week_pair(row.text))}
    if len(pairs)==1:
        return next(iter(pairs))
    if pairs:
        return None
    # 以本帧标题为锚，保留 0/3000 与 3000/3000 的整行字宽；不拿缺位数字猜进度。
    boxes=tuple(layout.clip(图,(x-a,y+b,x+c,y+d)) for a,b,c,d in
                ((10,12,143,50),(13,10,158,51),(7,14,134,48)))
    found={p for text,score in shared.words_at(图,*boxes) if readable(score) and (p:=week_pair(text))}
    return next(iter(found)) if len(found)==1 else None


def named_mark(frame,name):
    """唯一同名完整标题的真实中心才是本次入口。"""
    if name+'层级' in 标题[4:]:
        return page_button(frame,name+'层级',标题区[标题.index(name+'层级')])

def theme_mark(frame):
    """大厅任意一个唯一主题行即可定位，核实标题与中央遮挡后才作回厅依据。"""
    from modules.hotel.hotel_city import lobby_title
    mark=next((hit for name in reversed(标题[4:]) if (hit:=named_mark(frame,name[:-2]))),None)
    return mark if mark and lobby_title(frame) and vision.clear(frame) else None

def progress(ctx,*,arrived=False,frame=None):
    """自动运行只读本周一格。arrived 表示本次已由返回动作确认大厅，不用再复查七处无关标题。"""
    from modules.hotel.hotel_session import insist
    j=ctx.journal
    insist(not j.active and not j.pending and not ctx.claim_attempted and ctx.hotel_window_ok(),'须从原旅馆大厅读进度')
    # 仅缺字时补读一次该格。常规运行中不认识周进度照样可以按指定难度走，周常模式仍要求读清。
    if arrived and not getattr(ctx,'hotel_weekly',False):
        # 选书和推关不依赖周分，沿用本次已核实的大厅交接。
        ctx.hotel_lobby_round=j.rounds
        return None
    # 同号同周从待办直达且未开局时直接复用该帧，结算回厅则必须读取变化后的分数。
    card=vars(ctx).pop('hotel_week_card',None)
    if (arrived and card and card[:4]==(ctx.hotel_bound,ctx.hotel_game_week,j.rounds,ctx.focus_epoch)
            and not ctx.focus_pending.is_set()):
        ctx.hotel_week,ctx.hotel_score_stamp=card[4:]
        ctx.hotel_lobby_round=j.rounds
        ctx.note(f'旅馆待办本周 {ctx.hotel_week[0]}/3000 · 进厅沿用本次读数')
        return ctx.hotel_week
    epoch=getattr(ctx,'hotel_dispatch_epoch',None)
    if epoch is None:
        epoch=ctx.focus_epoch
    verified=epoch
    for attempt in range(2):
        if attempt:
            ctx.wait(.18)
        # 从大厅锚点分派过来时优先读同帧周进度，第二次必须取新图。失焦后原图作废。
        reading=ctx.focus_epoch
        if not attempt and frame is not None and reading==epoch:
            image=frame
        else:
            image=ctx.diagnostic_frame()
            # 只在重新获焦时重验大厅标志，不用失焦前的标题认领当前进度。
            if reading!=verified:
                insist(theme_mark(image),'切回后需在大厅核实周进度')
                verified=reading
        pair=weekly(image)
        if reading!=ctx.focus_epoch or ctx.focus_pending.is_set():
            pair=None
        elif pair is None and attempt==0:
            from modules.recovery import incidents
            incidents.signal(ctx,'read',frame=image,attempt=1)
            ctx.log('大厅每周分数待补读，不影响指定档位')
        if pair:
            break
    ctx.hotel_week=pair
    if pair:
        import time
        ctx.hotel_score_stamp=int(time.time())
    if arrived:
        insist(verified==ctx.focus_epoch and ctx.hotel_window_ok(),'原大厅画面已变化，待重新确认')
        ctx.hotel_lobby_round=j.rounds
    ctx.note('每周报酬 '+(str(pair[0])+'/'+str(pair[1]) if pair else '未知'))
    return pair


# 以查看器中的游戏客户区为基准，映射到 1920×1080。
# 表头在 y412，两排中心在其下约 90、201 像素。每格约 109 见方，领后中心圆勾直径约 47–55。
_WEEK_FULL=(3000,3000)
_WEEK_X=(588,737,887,1036,1185,1337)
_OPEN,_TAKE,_RECEIVED,_CLOSE='weekly_open','weekly_take','weekly_received','weekly_close'
_WEEK_ACTIONS=(_OPEN,_TAKE,_RECEIVED,_CLOSE)


@vision.frame_value
def weekly_heads(frame):
    """从实机周报的六条等间距浅金色栏定位奖励格。只扩大找栏范围，格内点击范围不扩大。"""
    import cv2
    import numpy as np
    from statistics import median
    from modules.control.vision import position
    # 1920×1080 实测每栏约 136×29，中心在 y=412，间距 149–150。以整体位移解决宽容差下错列。
    area=position.search_area((_WEEK_X[0]-10,396,_WEEK_X[-1]+10,430),padding=(84,26,84,26))
    hsv=cv2.cvtColor(layout.crop(frame,area),cv2.COLOR_BGR2HSV)
    mask=cv2.inRange(hsv,(9,25,142),(40,183,255))
    mask=cv2.morphologyEx(mask,cv2.MORPH_CLOSE,np.ones((3,5),np.uint8))
    centers=sorted((int(area[0]+x+w//2),int(area[1]+y+h//2))
                   for x,y,w,h,n in cv2.connectedComponentsWithStats(mask)[2][1:].tolist()
                   if 104<=w<=167 and 17<=h<=45 and n>=w*h*.50)
    # 有六栏时直接用实测。遮了一栏时只接受唯一的五栏排布，绝不将端点缺失猜成另一档。
    candidates={}
    for x,y in centers:
        for anchor in _WEEK_X:
            dx,dy=x-anchor,y-412
            if not position.inside(dx+960,dy+412,(950,396,970,430)):
                continue
            hits={}
            for i,base in enumerate(_WEEK_X):
                same=[pt for pt in centers if abs(pt[0]-base-dx)<=15 and abs(pt[1]-y)<=11]
                if len(same)==1:
                    hits[i]=same[0]
            if len(hits)>=5:
                candidates[tuple(hits.items())]=hits
    if not candidates:
        return None
    count=max(map(len,candidates))
    best=[hits for hits in candidates.values() if len(hits)==count]
    if len(best)!=1:
        return None
    hits=best[0]
    dx=round(median(x-_WEEK_X[i] for i,(x,_) in hits.items()))
    dy=round(median(y-412 for x,y in hits.values()))
    return dx,dy,tuple(hits.get(i,(cx+dx,412+dy)) for i,cx in enumerate(_WEEK_X))


def _reward_mark(frame,x,y):
    """仅看本格内圈，返回已勾、彩色实物或不确定。看不清圆勾本身不代表可领。"""
    import cv2
    import numpy as np
    tile=frame[y-44:y+45,x-44:x+45]
    if tile.shape[:2]!=(89,89):
        return None
    hsv=cv2.cvtColor(tile,cv2.COLOR_BGR2HSV)
    # 勾与圆圈分离或被右臂连在一起都有效。实机两排绿勾从左短臂向右上方延伸，底色图案不同。
    # 以实测档位栏为锚，对周报内相对偏移取宽带，不要求亮线连通或正好形成整圆。
    green=cv2.inRange(hsv,(29,74,160),(78,255,255))
    ys,xs=np.nonzero(green)
    xs,ys=xs-44,ys-44
    if (len(xs)>=65 and np.count_nonzero((xs>=-17)&(xs<=1)&(abs(ys-xs-8)<=7))>=15
            and np.count_nonzero((xs>=1)&(xs<=27)&(abs(ys+xs*.85-8)<=7))>=26
            and np.count_nonzero((xs*xs+ys*ys>=16**2)&(xs*xs+ys*ys<=28**2))>=28):
        return '已勾'
    # 黄色边缘有抗锯齿。先找亮黄绿连通轮廓，再核圆周各方向和内部勾笔，排除彩色图标。
    ink=cv2.inRange(hsv,(23,65,139),(85,255,255))
    joined=cv2.morphologyEx(ink,cv2.MORPH_CLOSE,np.ones((3,3),np.uint8))
    parts=cv2.connectedComponentsWithStats(joined)[2][1:]
    uncertain=False
    for left,top,w,h,n in parts.tolist():
        if not (34<=w<=69 and 34<=h<=69 and .72<=w/h<=1.4 and n>=68):
            continue
        cy,cx=top+h//2,left+w//2
        radius=(w+h)/4
        if abs(cx-44)>radius or abs(cy-44)>radius:
            continue
        uncertain=True
        yy,xx=np.nonzero(ink[top:top+h,left:left+w])
        yy,xx=yy+top-cy,xx+left-cx
        d2=xx*xx+yy*yy
        rim=d2>=(radius*.73)**2
        sectors=np.floor((np.arctan2(yy[rim],xx[rim])+np.pi)*6/np.pi).astype(int)%12
        if len(np.unique(sectors))>=10 and np.count_nonzero(d2<(radius*.65)**2)>=18:
            return '已勾'
    if uncertain or np.count_nonzero(ink[14:75,14:75])>=130:
        return None
    # 物品图中央有明亮的彩色细节，底色或透出背景不算。模糊、暗场及疑似残勾交公共补读。
    core=hsv[9:80,9:80]
    color=(core[:,:,1]>=48)&(core[:,:,2]>=147)
    if color.sum()>=120 and int(core[:,:,2].max())-int(core[:,:,2].min())>=50:
        return '实物'


@vision.frame_value
def _weekly_grid(frame):
    """本号本周的满分已在开窗前实读。按本帧档位和勾识别领取结果，不拼接大小不同的两个 3000。"""
    from modules.hotel.hotel_city import weekly_layer
    geometry=weekly_heads(frame)
    if geometry is None or not weekly_layer(frame):
        return None
    dx,dy,columns=geometry
    first=None
    marks=0
    for i,(x,y) in enumerate(columns):
        # 以周报两行奖励格为基准，格内图案相对栏中心下移约 91、208 像素。
        for row,offset in enumerate((91,208)):
            cy=y+offset
            state=_reward_mark(frame,x,cy)
            if state=='已勾':
                marks+=1
            elif first is None and state=='实物':
                # 按同一档位和同一行复核未领图案。实际热区只取格内中央，绝不使用全局搜索容差。
                name=f'每周报酬 {(i+1)*500} 第{row+1}行'
                first=layout.Control(name,(x,cy),(x-17,cy-17,x+18,cy+18))
    if marks!=12 and not first:
        return None
    return marks,first,dx,dy


@vision.frame_value
def _reward_popup(frame):
    """领取后专用的实收候选。物品种类和数量会变，要求实收标题、物品陈列和底部空白提示。"""
    from modules.hotel import blank_close
    heading=page_label(frame,'已获得',(837,170,1085,297))
    if not heading:
        return None
    hint=blank_close.locate(frame,vision.words_at)
    if not hint:
        return None
    # 实收物品示例行横跨 x600–1323，y535–666，数量在 y673 左右。按标题定位，金额不参与判断。
    dx,dy=int(heading.x)-960,int(heading.y)-234
    box=layout.shifted((468,493,1453,735),(dx,dy))
    if box is None:
        return None
    page=vision.sections(frame,[box]).safe()
    if page.blocking_notice() or page.has('购买','确认','消耗','支付','兑换','补充','选择奖励'):
        return None
    import cv2
    tile=layout.crop(frame,box)
    hsv=cv2.cvtColor(tile,cv2.COLOR_BGR2HSV)
    if ((hsv[:,:,1]>40)&(hsv[:,:,2]>145)).sum()<160:
        return None
    x,y=hint.point
    return layout.Control(hint.caption,hint.point,(x-34,y-5,x+35,y+6))


def _panel_blank(frame,grid):
    """实测周报无关闭提示。以阶梯定位周报下方中央留白，防止切页后误点击。"""
    _,_,dx,dy=grid
    x,y=951+dx,957+dy
    if y+10>frame.shape[0]:
        # 边缘只取已核面板下、客户区内仍完整可见的留白，不点击裁断的原目标。
        y=(848+dy+frame.shape[0])//2
    box=(x-35,y-9,x+36,y+10)
    if layout.clip(frame,box)!=box:
        return None
    patch=layout.crop(frame,box)
    if (patch.min(2)>186).mean()>.33:
        return None
    area=layout.clip(frame,(x-138,y-54,x+139,y+55))
    if any(t.bounds and t.bounds[0]<box[2] and t.bounds[2]>box[0] and t.bounds[1]<box[3]
           and t.bounds[3]>box[1] for t in vision.sections(frame,[area]).labels):
        return None
    return layout.Control('每周报酬下方留白',(x,y),box)


def weekly_site(frame):
    """仅用于原地交接。普通获得页也是候选，须有独立原单才允许进一步核查。"""
    from modules.hotel.hotel_city import weekly_layer
    if frame is not None:
        if _reward_popup(frame):
            return '实收候选'
        if weekly_layer(frame):
            return '周报'
        if theme_mark(frame):
            return '大厅'
    return None


def weekly_pending(j):
    """有周报待核动作，或已开窗/确认实收后尚未回厅。仅“准备”也要保留，不推断已发或未发。"""
    if j.pending:
        return j.pending in _WEEK_ACTIONS
    return bool(j.prior and j.prior['state']=='确认' and j.prior['step'] in (_OPEN,_TAKE,_RECEIVED))


def _weekly_scope():
    import time
    from modules.management.resources.readings import week
    return '周报 '+week(time.time())+' 3000/3000'


def _weekly_guard(ctx,scope):
    """每次定位、临按和核单共用。周报只处理本次自动号的免费奖励，不进入活动局。"""
    from modules.hotel.hotel_session import insist
    from modules.recovery import clicks
    j=ctx.journal
    ctx.check()
    insist(getattr(ctx,'hotel_weekly_claim',None) is True and ctx.hotel_window_ok()
           and j.storage is not None and j.storage.ctx is ctx and not j.active and not j.broken
           and not j.deferred() and not j.interposed and not j.relocation and not j.observing_rejoin
           and not ctx.paid and not ctx.claim_attempted and not clicks.delivery_unknown(ctx)
           and scope==_weekly_scope(),'周报原窗、账号、许可、周次或原单有变，保留现场')


def _lobby_full(frame):
    """只有原大厅、周报行与实读满分都成立才交给开窗或回厅回读。"""
    if theme_mark(frame) and weekly(frame)==_WEEK_FULL:
        return page_button(frame,'每周报酬',标题区[2])


def _weekly_run(ctx,*,recovering):
    from modules.hotel.hotel_actions import click,confirm,send_located,stable
    from modules.hotel.hotel_session import insist
    from modules.management.resources.readings import week
    j=ctx.journal
    scope=_weekly_scope()
    ctx.hotel_weekly_result=None
    _weekly_guard(ctx,scope)
    insist(weekly_pending(j)==recovering,'周报操作与原单不对应，不发新领取')

    def watch(check):
        """原单在临按时仍须有效。已发的任何动作只等后继，补读不补按。"""
        def locate(frame):
            _weekly_guard(ctx,scope)
            return check(frame)
        return locate

    def send(key,check,caption,suffix,point=None):
        _weekly_guard(ctx,scope)
        insist(not j.pending and not j.pending_send,'周报上次操作仍待核实')
        detail=scope+' · '+suffix
        if point is None:
            click(ctx,key,watch(check),caption,detail=detail)
        else:
            send_located(ctx,key,watch(check),caption,detail,point,ctx.focus_epoch)

    def finish(key,note):
        _weekly_guard(ctx,scope)
        insist(j.pending==key and j.pending_send and j.origin(key,current=False),'周报缺少本次送达凭据')
        confirm(ctx,key,scope+' · '+note)

    def observe(read,reason):
        value=stable(ctx,read,seconds=6,frames=1,transition=True)
        insist(value is not None,reason)
        _weekly_guard(ctx,scope)
        return value

    if not recovering:
        insist(not j.pending and not j.pending_send and getattr(ctx,'hotel_week',None)==_WEEK_FULL,
               '大厅周进度或上一笔操作未核清')
        send(_OPEN,_lobby_full,'每周报酬 · 打开满分进度','大厅满分')
    else:
        # 只从本号账本的发出行重建核单范围。原单未发、缺发出号、跨周均不重试。
        if j.pending:
            sent=j.pending_send
            origin=j.origin(j.pending,current=False)
            insist(sent and sent is j.last and origin and sent['step']==j.pending
                   and week(sent['time'])==week(origin['time'])==scope.split()[1]
                   and origin['result'].startswith(scope+' · '),
                   '周报原发出号、周次或送达不明，不补按')
            if j.pending!=_OPEN:
                insist(j.prior and j.prior['step'] in (_OPEN,_TAKE,_RECEIVED)
                       and j.prior['result'].startswith(scope+' · ')
                       and (j.pending==_CLOSE or j.pending==_TAKE and j.prior['step']==_OPEN
                            or j.pending==_RECEIVED and j.prior['step']==_TAKE),
                       '周报原单与上一步不连续，不认领其他奖励')
            ctx.hotel_delivery_scope=(j.pending,sent['n'],ctx.game,ctx.focus_epoch,ctx._menu_owner)
        else:
            insist(j.prior['result'].startswith(scope+' · '),'旧周报缺少本周满分证据')

    grid=None
    if j.pending==_OPEN:
        grid=observe(_weekly_grid,'周报打开已发，等候功绩、阶梯与奖励格')
        finish(_OPEN,'已核周报阶梯')
    elif not j.pending and j.prior and j.prior['step']==_OPEN:
        grid=observe(_weekly_grid,'核实原周报的当前领取状态')
    # 只有开层记录、从未发出本周领取时，才可在重新勾选领奖后从完整的当前面板继续。
    if grid and grid[1] and j.prior['step']==_OPEN:
        # 一次点一个未领格会收齐剩余奖励。跨次按本号本周实际送达防重，清空分数缓存不清此记录。
        from time import time
        current=week(time())
        insist(not any(r['step']==_TAKE and r['state']=='发出' and week(r['time'])==current
                       for r in reversed(j.history)),'本号本周已发过周报领取，保留原单，不重复领取')
        point=grid[1]
        def claim(frame):
            seen=_weekly_grid(frame)
            if (seen and seen[1] and seen[1].text==point.text and not _reward_popup(frame)
                    and vision.clear(frame)):
                return seen[1]
        send(_TAKE,claim,'每周报酬 · 领取本周剩余奖励一次',point.text,point)
        grid=None

    def after_take(frame):
        # 实收层可能透出底层周报，优先看实收。中断后已回原面板，只用全勾作为领过的凭据。
        # 若上次已经直接看见全勾，当前无关的“已获得”不能再按周报处理。
        popup=_reward_popup(frame) if j.pending==_TAKE or j.prior['result']==scope+' · 已见本周奖励实收' else None
        if popup:
            return popup
        seen=_weekly_grid(frame)
        if seen and seen[0]==12:
            return seen

    result=None
    if j.pending==_TAKE or (not j.pending and j.prior['step']==_TAKE):
        evidence=observe(after_take,'周报领取已送达，实收与全勾未核实，不重复领取')
        if isinstance(evidence,layout.Control):
            if j.pending:
                finish(_TAKE,'已见本周奖励实收')
            send(_RECEIVED,_reward_popup,'每周报酬 · 关闭原单实收提示','实收后关闭',evidence)
        else:
            grid=evidence
            if j.pending:
                finish(_TAKE,'本周十二格已领过')
            result='已领过'
    if j.pending==_RECEIVED or (not j.pending and j.prior['step']==_RECEIVED):
        def all_marked(frame):
            seen=_weekly_grid(frame)
            if seen and seen[0]==12 and not _reward_popup(frame):
                return seen
        grid=observe(all_marked,'周报实收已关闭，等候原面板十二格领取回执，不补按')
        if j.pending:
            finish(_RECEIVED,'实收已关闭，十二格全勾')
        result='已领取'
    if j.pending==_CLOSE:
        result=j.origin(_CLOSE,current=False)['result'].split(' · ')[-1]
        insist(result in ('已领取','已领过','已核清未领取'),'原周报关窗缺少结果，保留现场')
    else:
        if grid is None:
            grid=observe(_weekly_grid,'原周报阶梯未核全，保留页面')
        if not result:
            result='已领过' if grid[0]==12 else '已核清未领取'
        insist(grid[0]==12 or recovering and result=='已核清未领取' and j.prior['step']==_OPEN,
               '周报领取未核到十二格全勾，不退出')
        def close(frame):
            seen=_weekly_grid(frame)
            if seen and seen[0]==grid[0] and not _reward_popup(frame):
                return _panel_blank(frame,seen)
        send(_CLOSE,close,'每周报酬 · 点面板下方空白回大厅',result)
    observe(_lobby_full,'周报关闭已发，等待原大厅满分行，不再点击')
    finish(_CLOSE,result+'，已回大厅')
    ctx.hotel_week=_WEEK_FULL
    ctx.hotel_lobby_round=j.rounds
    ctx.hotel_weekly_result=result
    return result


def collect_weekly(ctx):
    """从已核本号满分大厅查领一次。只在核实回厅后返回“已领取”或“已领过”。"""
    return _weekly_run(ctx,recovering=False)


def resume_weekly(ctx):
    """本号本周原单继续。只有原本未提交的免费周奖才能发起领取。"""
    return _weekly_run(ctx,recovering=True)
