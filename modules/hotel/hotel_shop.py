"""本局补给房。进房服务与选门分开，只有本房服务有回读才可穿过下一扇门。"""
from modules.control.vision import position
from modules.hotel import hotel_layout as layout
from modules.hotel import hotel_pointer
from modules.hotel.hotel_support import supply_hp,health_numbers
from modules.hotel import hotel_vision as vision
from modules.combat import combat_tool
from modules.hotel.hotel_session import insist
from modules.hotel.hotel_room import exit_status
from modules.hotel.hotel_actions import press,confirm,stable
from modules.hotel.hotel_motion import interaction,moving_prompt,short_move,same_marker
from modules.recovery import incidents

@vision.frame_value
def counter_prompt(frame):
    """仅识别本房商店门前的无标价 F 购买交互条。不能用于下单、确认或读其他菜单。"""
    import numpy as np
    line=layout.interaction_label(frame,'购买')
    if not line:
        return False
    delta=layout.interaction_row(frame,'购买')
    if delta is None:
        return False
    # 蓝色天平实测位于键帽与名称之间。文字检测框曾吞进左侧图标，用同行的实际键和笔画划界。
    x,y=945+delta[0],564+delta[1]
    _,t,r,b=line.bounds
    right=min(int(line.x),r)
    if right<=x+16:
        return False
    band=frame[min(t,y-16):max(b,y+17),x+16:right]
    if not band.size:
        return False
    blue,green,red=band.astype('int16').transpose(2,0,1)
    ink=((blue>red+16)&(blue>green+5)&(blue>90)).astype('uint8')
    # 用实测图标宽度在同行横向搜索，仍须与原标定一样至少有 55 个蓝点。
    width=min(24,ink.shape[1])
    return bool(width and np.convolve(ink.sum(axis=0),np.ones(width,dtype=int),'valid').max()>=55)

@vision.frame_value
def pass_counter(frame):
    """只用于路过或脱困，不能作为开店、下单或收费依据。"""
    return layout.interaction_label(frame,'购买',passage=True) is not None

@vision.frame_value
def service(frame):
    """名称、键帽与价格检查由同一交互条负责，禁止跨行凑齐。"""
    if counter_prompt(frame):
        return '购买'
    if layout.interaction_row(frame,'恢复生命值') is not None:
        return '恢复生命值'
    return None

def at_service(frame,index,word,*,numbers=True):
    """双证据指向当前房互动标志，原任务与房号缺一不交互。"""
    if service(frame)==word:
        # 进入补给点和每次移动的后继已经核过同房，F 只开免费柜台。核价入口仍读柜台实价。
        if not numbers:
            ctx=vision.controller()
            page=getattr(ctx,'hotel_dispatch',None)
            if (page and page.kind=='门' and page.room==index and ctx.hotel_dispatch_epoch==ctx.focus_epoch
                    and ctx.journal.active and not ctx.journal.interposed and hotel_pointer.locked(ctx,frame)):
                return index,None,None
        state=exit_status(frame,numbers=numbers and word=='购买')
        if state and state[0]==index:
            return state
    return None

def _service_words(frame,boxes,name):
    """按小批补读有图形的服务标记。候选超过一批不能直接当作没有标志。"""
    ctx=vision.controller()
    for start in range(0,len(boxes),12):
        if ctx is not None:
            ctx.check()
        yield from vision.words_at(frame,*boxes[start:start+12],names=name)

def scale_mark(frame,area):
    """只取蓝底、白图标及下方整行“补给商店”。不为查商店把附近装饰当成战斗门逐一读字。"""
    from modules.hotel.hotel_doors import Door,candidates,guide_mark
    import numpy as np
    marks=candidates(frame,area) if area else candidates(frame)
    ready=[]
    for x,y,h in marks:
        if not 17<=h<=65 or y<h//2:
            continue
        k=h//2
        b,g,r=frame[y-k:y+k,x-k:x+k].astype('int16').transpose(2,0,1)
        # 和已实测天平一致的蓝色底，要求图标下有独立字列。孤立的蓝剑不会通过下面的完整店名。
        if (np.count_nonzero((b>r+22)&(b>g+10)&(b>98))>=.065*h*h and guide_mark(frame,x,y,h)):
            ready.append((x,y,h))
    if not ready:
        return None
    # 实测图标高 30 至 60 时四字宽度与距离均相应变化，分组裁边以实际位置缩放。
    boxes=[(x-round(h*w),y+round(h*t),x+round(h*w),y+round(h*b))
           for x,y,h in ready for w,t,b in ((1.56,.60,1.68),(1.81,.64,1.72),(1.37,.60,1.54))]
    words=tuple(_service_words(frame,boxes,'补给商店'))
    hits=[Door('商店服务',x,y+round(h*1.1),h) for i,(x,y,h) in enumerate(ready)
          if any(t=='补给商店' and vision.page_score(q) for t,q in words[3*i:3*i+3])]
    return hits[0] if len(hits)==1 else None

def recovery_mark(frame,near=None):
    """取本房白色恢复标志与下方完整五字，返回唯一目标。复核时只找上次位置附近。"""
    import cv2
    import numpy as np
    from modules.hotel.hotel_doors import Door,guide_mark
    # 贴近商人时，半透明人物把恢复标志分成上、中、下三块。实测原标志宽 41 高 53。
    # 白标没有门牌底色，用五像素膨胀连回小缺口。仅为取候选，后面仍核位置、字义和独立 F 提示。
    x0,y0,x1,y1=position.expand((106,4,1814,702))
    if near:
        x0,y0,x1,y1=position.expand((near.x-68,near.y-136,near.x+68,near.y+64))
    left,top,right,bottom=x0,y0,x1,y1
    # 留出恢复图标的半宽高，避免 ±150 边上的真标被裁断；候选中心仍受原范围限制。
    x0,y0,x1,y1=layout.clip(frame,(left-36,top-36,right+36,bottom+36))
    ink=(frame[y0:y1,x0:x1].min(2)>148).astype('uint8')
    stats=cv2.connectedComponentsWithStats(cv2.dilate(ink,np.ones((5,5),np.uint8)))[2][1:]
    marks=[]
    for a,b,w,h,n in stats.tolist():
        if not (15<=w<=68 and 20<=h<=67 and .59<=w/h<=1.03 and n>=.22*w*h):
            continue
        # 先用完整的膨胀框排除截断，随后扣掉 5×5 核上下各两像素，恢复图标原高。
        if a<=0 or b<=0 or a+w>=x1-x0 or b+h>=y1-y0:
            continue
        x,y,h=x0+a+w//2,y0+b+h//2,h-4
        if (left<=x<=right and top<=y<=bottom and guide_mark(frame,x,y,h)):
            marks.append((x,y,h))
    if not marks:
        return None
    # 五字实测宽度约为标志高度的三倍，留出两档余量，避免旁边的任务图标被连进来。
    boxes=[(x-round(w*h),y+round(t*h),x+round(w*h),y+round(b*h))
           for x,y,h in marks for w,t,b in ((1.68,.60,1.61),(1.88,.66,1.54),(2.11,.51,1.73))]
    names=tuple(_service_words(frame,boxes,'恢复生命值'))
    found=[Door('恢复生命值',x,y+round(h*1.1),h) for i,(x,y,h) in enumerate(marks)
           if sum(t=='恢复生命值' and vision.page_score(q) for t,q in names[3*i:3*i+3])>=2]
    return found[0] if len(found)==1 else None

def marker(frame,word,near=None):
    """只在补给房使用蓝天平下的名称或白色恢复图标下的完整文字，返回同房服务目标。"""
    from modules.hotel.hotel_doors import Door,scan,candidates,guide_mark
    found=[]
    if word=='购买':
        area=None
        if near:
            area=position.expand((near.x-73,near.y-147,near.x+73,near.y+58))
        quick=scale_mark(frame,area)
        if quick:
            return quick
        for d in scan(frame,area):
            if d.name not in ('补给商店','商店'):
                continue
            x,y,h=d.x,d.y-round(d.size*1.1),d.size
            if h<2 or y<h//2 or x<h//2 or y+h//2>1080 or x+h//2>1920:
                continue
            a=frame[y-h//2:y+h//2,x-h//2:x+h//2].astype('int16')
            b,g,r=a.transpose(2,0,1)
            if ((b>r+22)&(b>g+10)&(b>98)).sum()>=.065*h*h:
                found.append(Door('商店服务',d.x,d.y,d.size))
        if not found:
            # 紧靠商人时天平顶部被裁，实测只剩蓝色菱尖与上沿 y75 的完整店名。必须同时在场。
            for t in layout.page_labels(frame,('补给商店',),(144,39,1806,131)):
                # 贴边只取仍可见的蓝尖，不把左端负下标卷到右侧，也不因缺少外侧空白丢弃整行。
                if not vision.page_score(t.confidence) or t.y<=26:
                    continue
                l,_,right,bottom=layout.clip(frame,(t.x-36,0,t.x+36,t.y-26))
                b,g,r=frame[:bottom,l:right].astype('int16').transpose(2,0,1)
                if ((b>r+25)&(b>g+10)&(b>72)).sum()>=47:
                    found.append(Door('商店服务',t.x,t.y,53))
    elif word=='恢复生命值':
        white=recovery_mark(frame,near)
        if white:
            return white
        for x,y,h in candidates(frame):
            if not (18<=h<=60 and guide_mark(frame,x,y,h)):
                continue
            # 白色十字下方比战斗门标题更长。实测图标 37 像素、文字宽 130。
            names=vision.words_at(frame,*[(x-round(h*w),y+round(h*.58),x+round(h*w),y+round(h*1.73)) for w in (2.18,2.45)],names='恢复生命值')
            if any(t=='恢复生命值' and vision.page_score(q) for t,q in names):
                found.append(Door(word,x,y+round(h*1.1),h))
    return found[0] if len(found)==1 else None

def seek(ctx,index,word,*,observe=False,recover=False):
    """同房服务寻路。主动恢复时复核当前交互，明确未发且目标退场时沿用本轮剩余步数和时限。"""
    import time
    from modules.hotel.hotel_doors import rotate,after_walk
    from modules.hotel.hotel_camera import SWEEP
    j=ctx.journal
    if j.pending:
        insist(j.pending in ('walk_'+str(index)+'_商店服务','walk_'+str(index)+'_恢复生命值'),
               '先查明另一个补给动作')
        insist(after_walk(ctx,index)==index,'服务位置已变化')
    # 原房内两次确认未发且交互仍在时，一次已验证的短转镜改变背景，然后完整重定位。
    # 已换房、动作已发或交互已离开则不借用原证据。
    retry=vars(ctx).pop('hotel_service_relocate',None)
    if (retry and not observe and j.active and not j.pending and j.prior
            and retry==(j.begin,index,j.prior['n'],ctx.focus_epoch)):
        fresh=ctx.diagnostic_frame()
        at=exit_status(fresh,numbers=False)
        if at and at[0]==index and interaction(fresh) and hotel_pointer.locked(ctx,fresh):
            rotate(ctx,index,520)
    crossed=False
    misses=0
    empty_turns=0
    reference=None
    # 仅保留本房这一服务的最后一次已核实步行。原地转镜和短暂遮挡不能当作靠近成功。
    last_approach=shop_approach=None
    recenter=0
    slow_checked=False
    fruit_sides=0
    handoff=None
    from modules.recovery import retrying
    # 转镜不代表靠近，静态阶段限时内仍未找到就交给本房脱困。
    seek_deadline=retrying.static_window(ctx)
    def arrived():
        # 只有主动找果盘才交给恢复逻辑。只读观察和找商人不改变原有交接。
        return observe or not recover or word!='恢复生命值' or fruit(ctx,index)
    def still_here(frame):
        # 原服务行消失是已知状态。stable 只有读到 None 才需补证，不让过时的 F 触发静态延迟。
        if word=='恢复生命值' and service(frame)!=word:
            incidents.signal(ctx,'motion',frame=frame,sent_count=0,target_valid=False)
            return False
        return at_service(frame,index,word,numbers=False)
    for attempt in range(18):
        if attempt and time.monotonic()>=seek_deadline:
            break
        ctx.check()
        # 短步末帧已等到交互或站稳，直接接着定位。转向、移动和失焦后不沿用。
        if handoff and handoff[0]==ctx.focus_epoch and not ctx.focus_pending.is_set():
            f=handoff[1]
        else:
            f=ctx.diagnostic_frame()
        handoff=None
        cue=service(f)
        # F 在但文字没读出时，不能让 18 次内循环与 5 次外层重读叠成数分钟无效等待。
        if cue==word or (not cue and interaction(f)):
            if not cue:
                if not misses:
                    incidents.signal(ctx,'read',frame=f,attempt=1)
                # 踏入补给房时 F 先到，后亮的是恢复生命值。首张新图直接读两种服务，
                # 等待购买特有标志会把另一项正常提示误记为超时。
                f=ctx.diagnostic_frame()
                cue=service(f)
            # 交互前只识别本房和 F 服务行。余额进店后从交易面板读取，按键仍用实时画面。
            seen=at_service(f,index,word,numbers=False) if cue==word else None
            if not seen and cue==word:
                seen=stable(ctx,still_here,seconds=1.15,frames=1)
                if seen is False:
                    continue
            if seen:
                if arrived():
                    return seen
                continue
            if cue==word:
                f=ctx.diagnostic_frame()
                cue=service(f)
            if cue==word:
                # 已见目标但未核实同房。只重读，不允许沿着旧标志转向。
                from modules.hotel.hotel_pages import wait_missing
                wait_missing(ctx,f,'服务名称已见，等待同房交互回读')
                continue
        cur=exit_status(f,numbers=False)
        if not cur:
            # 过渡帧不复用先前看到的 F。任务回稳后仍须按同一帧确定目标与位置。
            cur=stable(ctx,lambda a:exit_status(a,numbers=False),seconds=2,frames=1)
            f=ctx.hotel_last_frame
            cue=service(f) if cur else None
        insist(cur and cur[0]==index and hotel_pointer.locked(ctx,f),'补给服务房号或鼠标状态变化')
        if cue==word:
            if arrived():
                return cur
            continue
        # 实机同房果盘会持续占用 F。确认两种服务同在后先处理免费恢复，再找商人。
        if (not observe and word=='购买' and cue=='恢复生命值' and not j.in_room(index,'fruit')
                and ((supply_hp(f) or 1)<.995 or marker(f,'购买'))):
            # 本张已读出明确免费提示和同房任务。fruit 在真正按下前还要按当前生命、交互和房号核实。
            if at_service(f,index,'恢复生命值',numbers=False):
                fruit(ctx,index,passing=True)
                continue
            f=ctx.diagnostic_frame()
            cue=service(f)
            cur=exit_status(f,numbers=False)
            if not cur or cur[0]!=index or not hotel_pointer.locked(ctx,f) or cue==word:
                continue
        d=marker(f,word)
        if (not cue and interaction(f)):
            # 只在同房清楚的自由转镜内略调视野。永不把孤立键帽当开店或恢复许可。
            misses+=1
            if misses==1:
                incidents.signal(ctx,'read',frame=f,attempt=1)
            ctx.note('服务交互暂未读全 · 换角度复核 '+str(misses))
            if misses>=4:
                from modules.hotel.hotel_pages import wait_missing
                wait_missing(ctx,f,'服务交互条持续无法辨认，原房补读')
                continue
            delta=(520,-1130,1470)[misses-1]
            rotate(ctx,index,delta)
            ctx.wait(.15)
            continue
        misses=0
        if d is None:
            again=stable(ctx,lambda a:marker(a,word),seconds=.5,frames=1,probe=True)
            # 补查后无论命中与否，都不能沿用上帧的交互、步态和房号转镜。
            f=ctx.hotel_last_frame if again else ctx.diagnostic_frame()
            cue=service(f)
            cur=exit_status(f,numbers=False)
            if not cur or cur[0]!=index or not hotel_pointer.locked(ctx,f) or cue==word or (not cue and interaction(f)):
                continue
            if not again:
                # 离商人近时，仅一小段就会错过整个交互提示。每转四分之一步都重读 F。
                if (word=='恢复生命值' and reference and reference[3]==ctx.focus_epoch
                        and reference[1]>=45 and abs(reference[2])>=480 and recenter<2):
                    # x427、x566 的白色恢复标志被人物挡住后，原先连续大角转走。
                    # 只向原方向再让开不足一个微调量。仍需新帧认全五字才可走，不用旧目标发步。
                    small=530 if reference[2]>0 else -530
                    reference=None
                    recenter+=1
                    ctx.log('近处恢复标志暂失 · 小幅换角 '+str(small))
                    rotate(ctx,index,small)
                    continue
                reference=None
                # 有过近距行走、同时缺失服务标签时，先按约 60 度搜索。找到标志就减到小角闭环。
                # 商人和果盘同向时保留小步转镜，避免错过另一个交互距离。
                empty_turns+=1
                rotate(ctx,index,-SWEEP if empty_turns>=2 and cue is None else -SWEEP//4)
                continue
            d=again
        empty_turns=0
        # 商人及果盘交互距离比穿门大。门牌位于画面约 750 至 915 时直接连续靠近，不苛求精确居中。
        # 最多向前约一秒，贴近时适当收步。开店和进食另核同名 F。
        # 两个目标相邻时，F 有时仍指定果盘。人物已靠近商人侧方便横移一小段，先离开另一交互区。
        # 只有过头时错开。未贴近时前后、左右点按的最低位移接近一个身位，先用转镜对准再前进。
        # 视角越靠近天平，单位转角在屏幕上移动越大。用刚才这一目标的实际响应修正，避免反向过头。
        def adjust(target,gain):
            """根据当前偏移和同一目标前后两帧的变化求下一步。估计失效按距离分档，动作没有复用。"""
            nonlocal reference
            if reference and reference[3]==ctx.focus_epoch:
                x,h,delta,_=reference
                change=x-d.x
                if change*delta>0 and abs(change)>45 and abs(h-d.size)<9:
                    gain=min(11.5,max(1.35,.79*delta/change))
            amount=round((d.x-target)*gain)
            # 恢复点被人物遮挡时，头两帧仅移动 67 像素，放大到 2510 后标志越出视野。
            # 近距先等转向动画落定，限制单次幅度。只用同一目标新帧继续计算。
            cap=1420 if d.size>=45 else 2510
            amount=max(-cap,min(cap,amount))
            moved=rotate(ctx,index,amount)
            ctx.log(f'服务对准 {word} x{d.x} y{d.y} 高{d.size} 目标{target} 实转{moved}')
            reference=d.x,d.size,moved,ctx.focus_epoch
            if d.size>=45:
                ctx.wait(.15)
        # 贴到商人背后时，转镜只绕着人物打圈。优先退半步，天平偏离不再触发原地转镜。
        close_shop=word=='购买' and not cue and d.size>42 and d.y<191
        sideways=not close_shop and not crossed and d.size>=36 and d.y<155 and 255<d.x<1490 and abs(d.x-742)>165
        if d.y<=206 and d.size>=46 and abs(d.x-672)>165 and gait(f)=='奔跑':
            sideways=cue is not None
        # x1134 至 x1035 连续转八次，实际只在桌边绕镜。刚从果盘经过或同向转镜
        # 几乎不改变相对位置时，沿当前白色标记一侧小步靠近，而不是反复等图标居中。
        close_fruit=word=='恢复生命值' and cue is None and d.size>=45 and d.y>350
        just_walked=j.prior and j.prior['step']==f'walk_{index}_恢复生命值'
        orbit=(reference and reference[3]==ctx.focus_epoch and abs(reference[2])>=480
               and abs(reference[0]-d.x)<=max(d.size,position.RADIUS))
        side_fruit=bool(close_fruit and 104<abs(d.x-846)<=425 and not interaction(f)
                        and (just_walked or orbit) and fruit_sides<3)
        if close_fruit and not side_fruit and abs(d.x-846)>104:
            adjust(846,3.3)
            crossed=True
            continue
        # 同向校正没能靠近柜台时改走小步，不再放大同向转角。
        # 天平偏侧 x558～648、y238～270，直行三次都擦过 F，同一侧短移一次就能开店。
        offset_shop=abs(d.x-808)
        side_shop=bool(word=='购买' and not close_shop and not cue and d.size>=43 and d.y<=280
                       and (160<=offset_shop<=255 or
                            reference and reference[3]==ctx.focus_epoch and offset_shop>160
                            and (reference[0]-808)*(d.x-808)>0
                            and offset_shop>=abs(reference[0]-808)-max(position.RADIUS,d.size)))
        by_step=close_shop or side_shop or side_fruit
        if not by_step and cue is None and abs(d.x-790)>163 and d.size>46:
            # 近处要先看向目标，避免一次横跨整个服务区。保留略偏的到达角，不能再从果盘正面穿过去。
            adjust(790,3.4)
            crossed=True
            continue
        if not by_step and not sideways and d.size>=42 and (d.y>=155 or abs(d.x-808)>410) and abs(d.x-808)>167 and not crossed:
            # 商人近处角速度高，先让镜头朝向目标，避免只对着侧身反复横穿交互距离。
            adjust(808,3.6)
            crossed=True
            continue
        if not by_step and not sideways and abs(d.x-808)>255:
            adjust(808,4.1 if d.size>=40 else 7.6)
            crossed=False
            continue
        def live_marker(a):
            """在原房、同一服务、未迎来另一种交互时返回实际标记。"""
            state=exit_status(a,numbers=False)
            target=marker(a,word,d)
            pressable=service(a)
            if (state and state[0]==index and same_marker(target,d)
                    and hotel_pointer.locked(ctx,a) and pressable!=word and (pressable or not interaction(a))):
                return target
        # 沿用本帧的方向选择，临按仍在新图找同一服务。
        # 免费恢复后，桌边同一蓝天平连续五步 y278，仅每步横移约 7 像素。
        # 只在上一段确实缓行、同一商人仍在且没有交互时，朝标记一侧短移一次，再看 F。
        bypass=follow_scale=False
        if (shop_approach and shop_approach[0]==ctx.focus_epoch and word=='购买'
                and cue is None and not sideways and not interaction(f) and d.y>=200):
            prior=shop_approach[1]
            bypass=(abs(d.y-prior.y)<16 and abs(d.x-prior.x)<max(26,position.RADIUS)
                    and abs(d.size-prior.size)<9 and abs(d.x-808)>80)
            # 同一蓝天平连续四步只从 x805 缓慢移到 x887。前一步未靠近且
            # 不必绕桌时合并两小步，交互一亮仍由 short_move 就地松键。转过镜头先重新量。
            follow_scale=(not reference and not bypass and abs(d.x-808)<=80
                          and abs(d.x-prior.x)<=max(d.size,position.RADIUS)
                          and abs(d.y-prior.y)<16 and abs(d.size-prior.size)<9)
        shop_approach=None
        def slow_step(target):
            """规划和真正下发共用慢走步长，临按目标更近时只缩短。"""
            if target.y>275:
                return .43
            if target.y<=218:
                return .046
            if follow_scale and abs(target.x-808)<=80 and abs(target.y-d.y)<16:
                return .36
            # 天平 y257 缓行 0.18 秒两次擦过购买行。靠近时缩短末步。
            if word=='购买' and target.y<=270:
                return .20 if target.y>=247 and not cue and not interaction(f) else .10
            return .18
        def ready(a):
            target=live_marker(a)
            if not target:
                return False
            if key in ('left','right'):
                if side_shop:
                    return (target.size>=40 and 175<=target.y<=280+position.RADIUS and not interaction(a)
                            and (target.x<808)==(key=='left') and abs(target.x-808)>80)
                if side_fruit:
                    return (target.size>=42 and target.y>330 and not interaction(a)
                            and (target.x<846)==(key=='left') and abs(target.x-846)>68)
                if bypass:
                    return (not interaction(a) and target.y>=200
                            and (target.x<808)==(key=='left') and abs(target.x-808)>50)
                if sideways:
                    return (target.x<735)==(key=='left') and target.y<155 and target.size>=36
                other=marker(a,'恢复生命值')
                if other and abs(other.x-target.x)>110:
                    return (key=='right')==(other.x<target.x)
                return 520<=target.x<=870 and (key=='right')==(target.x>661)
            if key=='backward':
                return target.y<191 and target.size>42
            if abs(target.x-808)>255 or target.y<191 and target.size>42:
                return False
            if seconds<=.08:
                return True
            # 距离分档只决定步长。跨过分界线时按本帧缩短，不否决已重定位的同一个服务。
            if walking:
                bound=slow_step(target)
            elif target.y>155 and target.size>=24:
                bound=.31 if target.y>369 else .195 if target.y>310 else .065
                if word=='购买' and 310<target.y<=333:
                    bound=max(.13,min(.195,(target.y-264)/360))
                elif word=='购买' and 205<=target.y<253:
                    bound=.047
            else:
                bound=.39 if target.y>270 else .11 if target.y>219 else .068
            return min(seconds,bound)
        # 临近天平、果盘时先核对是否值得换成慢走。远处和已出现交互的场合不打断。
        near_service=(word=='购买' and d.y<=328 or word=='恢复生命值' and d.size>=43)
        if (not observe and near_service and not cue and not sideways and not slow_checked and not j.in_room(index,'pace')):
            slow_checked=True
            pace(ctx,near=d)
            # 即使没有切换，观察步态也可能跨过移动、遮挡或服务 F 出现，下一步从新图重新定位。
            reference=last_approach=None
            continue
        key=('left' if d.x<735 else 'right') if sideways else 'forward'
        # 果盘侧方实测 0.39 秒会横过约 550 像素，在更近处达 870。按当前距离收短，横移后先前进。
        seconds=max(.054,min(.20,abs(d.x-742)/(4650 if d.y<195 else 2970))) if sideways else .39 if d.y>270 else .11 if d.y>219 else .068
        # 商人刚好位于角色与镜头之间时，天平贴近画面顶沿且已放大。只沿 S 拉回交互距离。
        if d.y<191 and d.size>42:
            # 从商人身后退到她面前，靠得太近时第一步不能只换镜头。
            key,seconds=(('left' if d.x<735 else 'right') if sideways else 'backward'),(.19 if sideways else .61+(attempt%4)*.094)
            if close_shop:
                key,seconds='backward',.34 if gait(f)=='奔跑' else .15
                ctx.log(f'天平已贴身 x{d.x} y{d.y} · 先退开半步等 F')
        if key=='forward' and d.y>155 and d.size>=24:
            # 未疾跑的角色朝商人方向起步后有惯性，近处先点按，跟读交互变化。
            # y323 起步 .31 秒就到 y108，已越过可交互区。进入最后一段先收步。
            seconds=.31 if d.y>369 else .195 if d.y>310 else .065
            if word=='购买' and 310<d.y<=333:
                # 同一画面，标志 y321 起步 .195 秒到 248，下一步越过商人。
                # y333 同样时长到 265 后一次近步成功。取两段约 360 像素/秒，在小区间内提前收步。
                # y256 和 y265 已有 65 毫秒近步的开店回读，果盘与远段保持各自策略。
                seconds=round(max(.13,min(.195,(d.y-264)/360)),3)
            elif word=='购买' and 205<=d.y<253:
                # 仅在已靠得更近的同一商店标志前收短最后一步。不得对空白处横移或代按 F。
                seconds=.047
        # 切入慢走后短段靠近，每步回读 F，图标明显变大则缩短下一步。
        walking=(near_service or slow_active(j,index)) and gait(f)=='奔跑'
        if walking and key=='forward':
            # 曾在手动慢走段靠近。短移沿用该步长上界，按下前还要就地复核目标。
            seconds=slow_step(d)
        if close_fruit and not side_fruit and key=='forward':
            # y 相差不满 16 且大小相近代表没有可证实的靠近。若仍按 310 毫秒走会重复越过。
            # 将同一目标的第二段先降为半步，再缩为约三分之一，收到 F 后立即回到恢复验证。
            repeats=0
            if last_approach and last_approach[0]==ctx.focus_epoch:
                _,before,stuck=last_approach
                if abs(d.y-before.y)<16 and abs(d.size-before.size)<9:
                    repeats=min(2,stuck+1)
            # 近处缓行 .43 秒只短暂擦过 F。先走半步，以新位置和同房交互决定后续。
            seconds=min(seconds,((.215,.14,.095) if walking else (.155,.10,.068))[repeats])
            last_approach=(ctx.focus_epoch,d,repeats)
            ctx.log(f'果盘近标 x{d.x} y{d.y} 高{d.size} · 同距复读 {repeats}')
        else:
            last_approach=None
        if word=='购买' and cue=='恢复生命值' and d.size>=46 and d.y<=212:
            # 同时靠近商人、果盘时，屏幕优先显示果盘。取五字标记相对方向，横向朝远离果盘一侧调整。
            fruit_mark=marker(f,'恢复生命值')
            if fruit_mark and abs(fruit_mark.x-d.x)>110:
                key='right' if fruit_mark.x<d.x else 'left'
                seconds=.048
            elif 520<=d.x<=870:
                key='right' if d.x>661 else 'left'
                seconds=.05
        if side_shop:
            key='left' if d.x<808 else 'right'
            seconds=.14 if walking else .071
            ctx.log(f'天平转向未靠近 x{d.x} y{d.y} · 改用短移 {key}')
        if side_fruit:
            key='left' if d.x<846 else 'right'
            seconds=.15 if walking else .075
            fruit_sides+=1
            last_approach=None
            ctx.log(f'果盘近标横向靠近 · {key} · x{d.x} y{d.y} · {fruit_sides}')
        if bypass and walking and key=='forward':
            key='left' if d.x<808 else 'right'
            seconds=.22
            ctx.log(f'柜台近标未靠近 · x{d.x} y{d.y} · 横移绕桌后按新画面定位')
        else:
            bypass=False
        reference=None
        crossed=sideways or bypass
        ctx.note('前往'+d.name+' · '+key+' '+str((d.x,d.y))+' '+str(seconds)+'秒'+(' · 缓行' if walking else ''))
        # 原服务点 46～61 毫秒微移保持单步；较长步由同一看护在新 F 出现时提前松键。
        name='walk_'+str(index)+'_'+d.name
        # 柜台 F 在横移前出现。临按原图正好就是交互依据，交回本房开店或恢复逻辑。
        elapsed=short_move(ctx,name,ready,key,seconds,pass_existing=True,arrived=lambda a:service(a)==word)
        if elapsed==0:
            ctx.log('已到'+word+' · 不再补走，沿用临按图确认本房服务')
            handoff=ctx.focus_epoch,ctx.hotel_last_frame
            continue
        released=time.monotonic()
        if observe:
            start=time.monotonic()
            # 仅复核当前 F 区域与服务词，不保留画面。区分经过交互、完全未触发和收步过晚。
            for _ in range(14):
                a=ctx.diagnostic_frame()
                keys=vision.words_at(vision.panel(a,'房内'),(931,552,958,578),(1053,541,1183,588),(1054,545,1131,585))
                ctx.log('靠近 '+str(round(time.monotonic()-start,2))+' '+str([(t if t in ('F','购买','恢复生命值') else '-',round(q,2)) for t,q in keys])+' '+str(interaction(a)))
                ctx.wait(.006)
        insist(after_walk(ctx,index)==index,'未保持原补给房')
        if walking and key=='forward' and word=='购买' and not cue:
            shop_approach=ctx.focus_epoch,d
        # 交互条实测最迟约一秒出现。把已经用在原房确认上的时间算进来，
        # 有键帽就立刻读全，未见才等到松键后 1.2 秒。旧版不论是否已亮都再空等 0.7 秒。
        current=vision.current_frame(ctx)
        if current is None:
            current=ctx.diagnostic_frame()
        # 动画期间仅看大范围键帽，不对每张空帧做两轮服务名识别。末帧仍读文字与完整交互。
        # 天平仍在移动时，反复等完整交互超时拖慢每个短步。首轮只留键帽浮现时间，
        # 即将贴近柜台时仍给较慢的出现动画留足时间。新标记和临按均能截住迟到的 F。
        wait_limit=.60 if walking and word=='购买' and key=='forward' and d.y>=240 and not cue else 1.2
        while time.monotonic()-released<wait_limit and not moving_prompt(current):
            ctx.wait(.07)
            current=ctx.diagnostic_frame()
        label=service(current)
        ctx.log('本房交互 '+str(label)+' · 键帽 '+str(interaction(current))
                +' · 松手后 '+str(round(time.monotonic()-released,2))+' 秒')
        if observe:
            return
        if not label and not interaction(current):
            handoff=ctx.focus_epoch,current
        if label==word:
            seen=at_service(current,index,word,numbers=False)
            if not seen:
                seen=stable(ctx,still_here,seconds=2.2,frames=1)
            if seen and arrived():
                return seen
    if word=='恢复生命值' and not observe and not j.pending and j.shop_finished(index):
        # 没有按过 F 且确认仍是原房，只有可选的免费回血暂不可达；不把它当作已吃。
        latest=ctx.diagnostic_frame()
        here=exit_status(latest,numbers=False)
        if here and here[0]==index and hotel_pointer.locked(ctx,latest):
            if service(latest)==word:
                # 已到原寻找上限。明确未发且已回到无提示的同房时，按原可选服务规则结束。
                if arrived():
                    return here
                ctx.note(f'第{index}房果盘提示已退场，未按 F、未恢复，继续原房')
                return None
            if not interaction(latest) or service(latest)=='购买':
                incidents.signal(ctx,'same_page',frame=latest,target_valid=False)
                ctx.note(f'第{index}房果盘未触发，未按 F、未恢复，结束本次找果盘，继续原房')
                return None
    if (word=='购买' and not observe and not j.pending and j.prior and j.active
            and getattr(getattr(ctx,'hotel_dispatch',None),'kind',None)=='门'):
        from modules.hotel.hotel_city import pause_wall
        from modules.hotel.hotel_pages import Switched
        latest=ctx.diagnostic_frame()
        spot=exit_status(latest,numbers=False)
        if spot and spot[0]==index and hotel_pointer.locked(ctx,latest):
            if service(latest)==word:
                return spot
            incidents.signal(ctx,'same_page',frame=latest,target_valid=False)
            if not interaction(latest):
                ctx.hotel_blocked_scan=(j.begin,index,j.prior['n'],ctx.focus_epoch)
                if pause_wall(ctx,index):
                    raise Switched('补给点受阻，转同房脱困或保留进度接回')
    insist(False,'补给服务位置待重新确认')

def gait(frame):
    """右下 Ctrl 左侧显示的是下一步动作。标为奔跑时正在走，反之正在跑。"""
    from modules.hotel.hotel_gait import paired_action
    return paired_action(frame)

def slow_active(j,index):
    """按本局本房已完成的切换记录判断是否处于近距离慢走段。"""
    rows=j.in_room(index,'pace')
    return bool(rows and rows[-1]['step'].endswith('_slow'))

def pace(ctx,*,near=None):
    """只在同一补给房切换脚本自己的慢走。已发时只复读，右下按钮实变后才认定新步态。"""
    from modules.hotel.hotel_trip import supply_room
    from modules.hotel.hotel_gait import prompt
    j=ctx.journal
    epoch=ctx.focus_epoch
    # 这里不消费、不恢复生命，只需要当前选门房号。券数闪烁不应打断步态纠正。
    frame=vision.current_frame(ctx)
    where=(exit_status(frame,numbers=False) if frame is not None else None)
    if not where:
        where=stable(ctx,lambda f:exit_status(f,numbers=False),seconds=1.5,frames=1)
    insist(where and j.active and supply_room(j,where[0]),'未核实原房补给位置')
    index=where[0]
    rows=j.in_room(index,'pace')
    restore=bool(rows and rows[-1]['step'].endswith('_slow'))
    name='pace_'+str(index)+('_restore' if restore else '_slow')
    before,after=('奔跑','缓行') if restore else ('缓行','奔跑')
    # 走向门和恢复步态在同一张图上对商店透明尾部意见相反。仅办结后复用离店通行识别，
    # 只恢复本次脚本改过的慢走。没有 F、购买、开店或确认订单的动作权限。
    departed=restore and j.shop_finished(index)
    def crossing(f):
        """仅给离店的步态恢复核对当前交互行，未知交互仍交回分流。"""
        return not interaction(f) or service(f) in ('购买','恢复生命值') or departed and pass_counter(f)
    def live(f):
        """核对同一房任务、未组合其他键、实际快捷标识和无遮挡。恢复时只允许路过已知的服务 F。"""
        if ctx.focus_epoch!=epoch or not hotel_pointer.locked(ctx,f) or ctx._watch.held.active:
            return None
        if not crossing(f):
            return None
        state=exit_status(f,numbers=False)
        if state and state[0]==index:
            return prompt(f)
        return None
    if j.pending:
        insist(j.pending==name and j.pending_send and j.pending_send['step']==name and j.origin(name)
               and j.origin(name)['n']+1==j.pending_send['n'],'本房有尚未核对的其他动作')
    else:
        insist(len(rows)<2,'本房已恢复步态')
        observed=stable(ctx,live,seconds=1.25,first=live(ctx.hotel_last_frame))
        # 初始步态由用户决定。本人原本就在慢走或按钮不全，保留原样，不代替本人切回奔跑。
        if not restore and observed!=before:
            return False
        if restore and observed==after:
            ctx.log('本房右下已是缓行按钮 · 无需再切步态')
            return True
        if restore and observed!=before:
            # 静态透明背景会一直透出相同的亮纹。原房指引有效且没发动作时，换角度后再核，
            # 不在同一点耗完整段时限，也不能因漏字把已经发送的 Ctrl 再按一遍。
            incidents.signal(ctx,'read',frame=ctx.hotel_last_frame,attempt=1)
            f=ctx.diagnostic_frame()
            state=exit_status(f,numbers=False)
            key=(j.begin,index,j.seq)
            old=getattr(ctx,'hotel_pace_turn',None)
            tries=old[1] if old and old[0]==key else 0
            if tries<3 and departed and state and state[0]==index and not ctx._watch.held.active:
                from modules.hotel.hotel_doors import rotate
                ctx.log(f'离店步态换角 {tries+1} · 右下 {prompt(f)} · 服务 {service(f)} · 可路过 {crossing(f)}')
                # 原门牌复核的小幅偏转，每次更新背景位置。恢复后出口仍按新标志搜寻。
                ctx.hotel_pace_turn=key,tries+1
                rotate(ctx,index,(435,-870,1350)[tries])
            insist(False,'恢复前的步态提示待复核')
        if departed:
            f=ctx.hotel_last_frame
            ctx.log(f'离店步态实读 {observed} · 服务 {service(f)} · 可路过 {crossing(f)}')
        def allowed(f):
            """切入时还要同一个近距离服务标志，不凭步态按钮单独发 Ctrl。"""
            if live(f)!=before:
                return False
            if restore:
                return True
            if near is None or interaction(f) or service(f):
                return False
            word='购买' if near.name=='商店服务' else '恢复生命值'
            check=marker(f,word,near)
            return same_marker(check,near)
        # 核对站立状态时，按住后的五组字样、松开后均为“奔跑”，第二次 80 毫秒恢复“缓行”。
        # 单独托管 Ctrl 后先松手，绝不组合 Ctrl+W。切换和恢复是有各自后继的不同动作。
        press(ctx,name,allowed,'hotel_walk',.08,detail=before+' → '+after)
    # 先收第一次按键的实际后继。短观察不消耗外层整笔补证，步态已经变化就立即交还。
    def changed(f):
        return True if live(f)==after else None
    ok=stable(ctx,changed,seconds=1.3,frames=1)
    if not ok and not j.relocation:
        # 只缺切换结果时不能宣称仍在原态。是否允许再定位由下一张同房原态和原发送号决定。
        incidents.signal(ctx,'read',frame=ctx.hotel_last_frame,attempt=1)
        from modules.hotel.hotel_recheck import recheck
        original=j.origin(name)
        if original and original['result']==before+' → '+after and live(ctx.diagnostic_frame())==before:
            # 只有原态仍在才可能补一次。再定位沿用原发送号，不得继承上一观察的失败结果。
            if recheck(ctx,lambda f:live(f)==before,'原步态 '+before):
                ok=stable(ctx,changed,seconds=1.3,frames=1)
    if not ok:
        # 刚切到目标态、旧字淡出或已发第二次时均只看新画面。绝不按第三次。
        insist(changed(ctx.diagnostic_frame()),'切步后未见目标字样，仅读回')
    confirm(ctx,name,'第'+str(index)+'房 Ctrl 提示 '+before+' → '+after)
    return True

def service_life(frame,state=None):
    """同房任务栏已交叉比对血条和斜线分数，优先使用该帧结果。没有读全才补窄框，不按百分比猜满血。"""
    here=state or exit_status(frame)
    if here and here[2]:
        now,maximum=map(int,here[2].split('/'))
        if 0<now<=maximum:
            return now,maximum
    return health_numbers(frame)

def fruit(ctx,index=None,*,passing=False):
    """免费果盘。回执已核实返回 True，交互消失且未发返回 False，已发只核原单。"""
    from modules.hotel.hotel_trip import supply_room
    j=ctx.journal
    if index is None:
        state=stable(ctx,lambda f:exit_status(f,numbers=False),seconds=2,frames=1)
        index=state[0] if state else None
    insist(index and j.active and supply_room(j,index),'未核实补给房')
    insist(not j.in_room(index,'fruit'),'本房已处理恢复点')
    if not j.pending:
        def proof(f):
            """同房、真实生命和唯一无价恢复行即可，临时券不作为免费交互门槛。"""
            spot=exit_status(f,numbers=False) if service(f)=='恢复生命值' else None
            if not spot or spot[0]!=index or not hotel_pointer.locked(ctx,f):
                return None
            # 7631/7692 的条形颜色已近似全满。恢复只以原始数值为准，禁止以 99% 近似 100%。
            life=service_life(f,spot)
            if not life or not 0<life[0]<=life[1]:
                return None
            # service 已核同一条 F 和恢复文字，免费恢复不再读取无关的招待券。
            return '',life
        def preflight(f):
            # 两次擦过恢复行，仍见头顶标记却已无 F。原房和控制权不清仍交公共补读。
            cue=service(f)
            if cue=='恢复生命值':
                return proof(f)
            if passing:
                return False
            spot=exit_status(f,numbers=False)
            if (spot and spot[0]==index and hotel_pointer.locked(ctx,f)
                    and (cue=='购买' or not interaction(f))):
                return False
        # 只对真实缺项（例如恢复行仍在但生命数值未读清）保留静态补读。
        before=stable(ctx,preflight,seconds=2,frames=1)
        if before is False:
            incidents.signal(ctx,'motion',frame=ctx.hotel_last_frame,sent_count=0,target_valid=False)
            ctx.note('果盘恢复行已退场 · 未按 F，重新定位'+('商人' if passing else '果盘'))
            return False
        insist(before,'恢复点提示或生命未清')
        hp,maximum=before[1]
        if hp==maximum:
            # seek 已实见蓝色天平和免费恢复行。角色交互只须确认当前房的真实免费恢复，
            # 不用商人的大小、位置、上次读到的券额再次否决另一个交互目标。
            ctx.note('免费恢复点挡住商人 · 按当前房的免费提示处理一次')
        ctx.note(f'免费恢复前 {hp}/{maximum}')
        # 兼容此前步骤名，用向下取整的百分比表示是否已满。精确数值单独保留在本次准备行。
        name='fruit_'+str(index)+'_'+before[0]+'_'+str(hp*100//maximum)
        def reachable(f):
            current=proof(f)
            return bool(current and current[1]==before[1])
        press(ctx,name,reachable,detail=f'{hp}/{maximum}')
        # 没有固定恢复等待。下面的同房实际生命和提示变化决定是否已经生效。
    name=j.pending
    insist(name.startswith('fruit_'+str(index)+'_'),'请先核对本房原步骤')
    source=j.origin(name)
    insist(source and j.pending_send and source['n']+1==j.pending_send['n'],'恢复点缺少本次送达凭据')
    def after(f):
        """确认同房已回满，余额两端均清晰时排除异常变动。"""
        initial=name.split('_')[2]
        now=exit_status(f,numbers=bool(initial))
        if not now or now[0]!=index or (initial and now[1] and now[1]!=initial):
            return None
        # 旧判据 .991 会把吃之前的生命误判为回满。须在原房内双帧见到相等的分子与分母。
        pair=service_life(f,now)
        if not pair or pair[0]!=pair[1]:
            return None
        cue=service(f)
        if cue is None and interaction(f):
            return None
        if cue!='恢复生命值':
            # 同房两帧实读相同满血、原免费提示已退出，不能由历史错读的上限否定当前实况。
            old=source['result'].partition('/')[2]
            if old and old!=str(pair[1]):
                if getattr(ctx,'hotel_recovery_mismatch',None)!=source['n']:
                    ctx.hotel_recovery_mismatch=source['n']
                    ctx._watch.note_block('read',f,attempt=1)
                    ctx.note(f'恢复前上限 {old} 与当前 {pair[1]} 不符，立即换帧核对满血和同房交互，不重复按 F')
                    return None
            return f'已回满 {pair[0]}/{pair[1]}，果盘提示退出'
        if name.endswith('_100'):
            return '原为满血，提示仍在，不假定果盘已消耗'
        return None
    result=stable(ctx,after,seconds=5)
    insist(result,'恢复结果未确认，不再按 F')
    confirm(ctx,name,result)
    return True

def enter_shop(ctx,index=None,*,dispatch=False):
    """进店后验证页头及本局余额，继续采购由本房服务流程负责。独立调用只验证开店。"""
    from modules.hotel.hotel_trip import supply_room
    from modules.hotel.hotel_counter import opened,unsettled
    j=ctx.journal
    if j.pending and j.pending.startswith('shop_open_'):
        index=int(j.pending.split('_')[-1])
    else:
        def field(f):
            """仅打开本房免费入口。实际计价和逐笔核算都使用商店柜台的清楚读数。"""
            site=exit_status(f,numbers=False)
            if (site and (index is None or site[0]==index)
                    and hotel_pointer.locked(ctx,f) and supply_room(j,site[0])):
                return site[:2]
        frame=vision.current_frame(ctx)
        where=(field(frame) if frame is not None else None) or stable(ctx,field,seconds=4,frames=1)
        insist(where and j.active and not j.shop_finished(where[0]),'等待本房补给标志')
        index=where[0]
        if j.pending and j.pending.startswith('fruit_'):
            fruit(ctx)
        insist(not j.pending and not j.deferred() and not unsettled(j,index),
               '本房仍有未结事项，不重新开店')
        ctx.note('第'+str(index)+'房 · 查验蓝色天平与恢复点 · 入店读券')
        ahead=seek(ctx,index,'购买')
        insist(ahead,'等待蓝天平旁的 F 购买')
        def at_counter(f):
            """这里只开店。按键前核实本房、锁鼠和实际交互；进店后才处理招待券。"""
            return bool(hotel_pointer.locked(ctx,f) and at_service(f,index,'购买',numbers=False))
        press(ctx,'shop_open_'+str(index),at_counter)
        # 页面分派本就先看柜台，亦能认出本房地面。不在这里再等一整组“只认柜台”的补读。
        if dispatch:
            return
    return opened(ctx,index)

def visit(ctx,index,*,once=False):
    """同一房先办服务。商店回执、恢复、新装配、步速都完成后才把本房加入允许通过的范围。"""
    from modules.hotel.hotel_trip import supply_room
    from modules.hotel.hotel_inventory import need_check,arrange
    from modules.hotel.hotel_counter import SHOP_STEPS,next_order,depart
    j=ctx.journal
    insist(supply_room(j,index) and j.active,'未核实同房补给来路')
    step=j.pending or (j.prior or {}).get('step','')
    if step.startswith('shopdone_') and j.pending:
        depart(ctx,index)
    if not j.shop_finished(index):
        # 此入口来自真实场内任务。在柜台时由分派器直接用 shop_once，不能以最后一次买入推定仍在店内。
        # 已从柜台回到地面且没有未结单时，重新核旧账再找天平。只有还待核的交易保留原路径。
        if not j.pending or not step.startswith(SHOP_STEPS):
            enter_shop(ctx,index,dispatch=once)
            if once:
                return
        info=next_order(ctx)
        depart(ctx,index,info)
    # 逐页分派已在当前原页查过本批装备。直达服务的独立路径保留实装检查。
    if not once and need_check(j):
        arrange(ctx)
    if not j.in_room(index,'fruit'):
        def room_life(frame):
            state=exit_status(frame,numbers=False)
            if state and state[0]==index:
                return service_life(frame,state)
        frame=vision.current_frame(ctx)
        health=(room_life(frame) if frame is not None else None) or stable(ctx,room_life,seconds=2,frames=1)
        insist(health and health[0]>0,'补给房生命值待确认')
        ctx.log(f'补给核对生命 {health[0]}/{health[1]}')
        if health[0]<health[1]:
            seek(ctx,index,'恢复生命值',recover=True)
    if slow_active(j,index):
        pace(ctx)
    insist(not j.pending,'补给仍有未对平的操作')
    ctx.hotel_supplied=(j.rounds,index)
    ctx.note('本房未进店 · 保留招待券，寻找下一扇门' if j.shop_ground(index)>=2 else
             '补给已核清 · 忽略服务标志，寻找下一扇门')
    # 紧贴商人时视角绕身转，服务标志可整圈挡住远门。先按已核实的近距天平退开一次，随后正常找门。
    if not any(r['step'].endswith('_离开服务') for r in j.in_room(index,'back')):
        from modules.hotel.hotel_doors import after_walk,scan,SERVICES
        def at_counter(frame):
            """只验证刚离开的这家近处服务。目标不在前方或已看到出口就直接交给门牌寻路。"""
            state=exit_status(frame,numbers=False)
            here=marker(frame,'购买')
            return bool(state and state[0]==index and hotel_pointer.locked(ctx,frame) and here and here.size>=42
                         and (not interaction(frame) or service(frame) in ('购买','恢复生命值') or pass_counter(frame))
                         and 394<here.x<1290 and not any(d.name not in SERVICES for d in scan(frame)))
        if stable(ctx,at_counter,seconds=1,probe=True):
            short_move(ctx,'back_'+str(index)+'_离开服务',at_counter,'backward',.82,pass_existing=True)
            insist(after_walk(ctx,index)==index,'补给后原房已变化')
