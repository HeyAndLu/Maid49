"""旅馆随机事件。进房、接近、打开、选项、后继状态分别核账。"""
from modules.control.vision import position
from modules.hotel import hotel_layout as layout
from modules.hotel import hotel_pointer
from modules.hotel import hotel_vision as vision
from modules.hotel.hotel_session import insist
from modules.hotel.hotel_actions import confirm,press,stable
from modules.hotel.hotel_doors import scan,candidates
from modules.hotel.hotel_room import location,room_no


def stage_id(place):
    """实读探索角标转成对白角标使用的房号分数。只保存两个数，不保存姓名、题头或正文。"""
    return f'{place[2]}/{place[3]}'

def event_stage(j):
    """从本局已按下的 F 恢复本段对白房号。已穿过另一扇门或没有开场凭据时不沿用。"""
    import re
    origin=j.origin('open_event')
    if not origin or not re.fullmatch(r'[1-9][0-9]?/[1-9][0-9]?',origin['result']):
        return None
    for n in range(j.seq-1,origin['n']-1,-1):
        row=j.history[n]
        if row['state']=='发出' and row['step'].startswith(('walk_','side_','back_','checkout','event_step')):
            return None
    current,total=map(int,origin['result'].split('/'))
    return (current,total) if current<=total else None


def gain_location(j,at,*,event=False):
    """只读免费增益来源。原事件要核完整房号分数，已进战按同局最近房号，未知来路不强造旧记录。"""
    from modules.hotel.hotel_pages import gain_matches
    from modules.hotel.hotel_routes import active_goal
    if not j.active or not at:
        return False
    goal=active_goal(j)
    if at[:2]!=(goal.theme,goal.rank):
        return False
    stage=event_stage(j)
    if stage is not None:
        return at[2:]==stage
    return not event and gain_matches(j,at[2])


def gain_exit(j,frame,*,event=False,numbers=True):
    """只读同帧原房选门，插入卡或空白提示仍在时不核销。event 用于必须有原事件的直接出口。"""
    from modules.hotel.hotel_pages import offer_overlay
    from modules.hotel.hotel_room import exit_status
    if offer_overlay(frame):
        return None
    if event:
        from modules.hotel.hotel_room import field_goal
        if not hotel_pointer.captured(frame) or field_goal(frame) not in (None,'选择一扇门进入下一房间'):
            return None
    at=location(frame)
    if gain_location(j,at,event=event):
        state=exit_status(frame,numbers=numbers)
        if state and state[0]==at[2]:
            return state
    return None

@vision.frame_value
def near_sign(frame):
    """返回近处蓝色事件标牌。以星形气泡内蓝色菱形、亮内衬与下方白色标签为准，不取背景。"""
    import cv2
    import numpy as np
    from modules.hotel.hotel_doors import Door
    # 图标中心 (270,221)，高 80，距字心 100。普通门牌查找高度上限 63。
    # 这里额外覆盖约 44 至 132 的近标，使用当前白边的包围框，不预设屏幕位置。
    # 保留最大图标半高作为裁边余量，末端中心仍须落在原区域各扩 150 的范围内。
    part=frame[:660+position.RADIUS+69,:]
    light=cv2.inRange(part,(158,158,158),(255,255,255))
    edge=cv2.dilate(light,np.ones((3,3),np.uint8))
    found=[]
    for x,y,w,h,n in cv2.connectedComponentsWithStats(edge)[2][1:].tolist():
        if not (44<=h<=132 and .78<=w/h<=1.30 and n>=.34*w*h):
            continue
        u,v=x+w//2,y+h//2
        if (x<=0 or x+w>=part.shape[1] or y<=0 or y+h>=part.shape[0]
                or not position.inside(u,v,(0,3,1920,660))):
            continue
        b,g,r=cv2.split(frame[y:y+h,x:x+w].astype('int16'))
        blue=(b>r+33)&(b>g+18)&(b>=113)&(g>=65)
        # 蓝菱形位于白色内衬正中偏上，底部右侧有气泡尾部。只留孤立且有文字行的标牌。
        core=blue[h*3//10:h*6//10,w*3//8:w*5//8]
        if not .045<=blue.mean()<=.54 or core.mean()<.18:
            continue
        strip=frame[v+round(h*.78):v+round(h*1.65),max(0,u-h):u+h]
        white=(strip.min(2)>175)&(strip.max(2)-strip.min(2)<36)
        if .035<white.mean()<.49:
            found.append(Door('随机事件',u,v+round(h*1.20),h))
    return found[0] if len(found)==1 else None

@vision.frame_value
def event_target(frame):
    """先查当前事件标志，近距离标志超过普通门牌大小时仍可锁定。"""
    sign=near_sign(frame)
    if sign:
        return sign
    plain=[d for d in scan(frame) if d.name=='随机事件' and d.size>0]
    return plain[0] if len(plain)==1 else None

@vision.frame_value
def objective(frame):
    """当前房实际目标与图标相互印证。没有交互键时不能把标志文字当作已可交互。"""
    if not hotel_pointer.captured(frame) or not hotel_pointer.clear_view(frame):
        return False
    from modules.hotel.hotel_room import field_goal
    actual=field_goal(frame)
    if actual:
        return actual=='与目标交互后进行随机事件'
    # 浮标盖住中段时，首尾两处各自沿用页面候选，避免由一个短词猜出整行。
    boxes=((74,289,165,324),(237,292,305,321),(235,288,327,325))
    def split_label(reads):
        prefix,end,end2=reads
        return bool(prefix[0]=='与目标交' and vision.page_score(prefix[1]) and
                    any(t in ('随机事','随机事件') and vision.page_score(q) for t,q in (end,end2)))
    names=('与目标交','随机事','随机事件')
    if split_label(vision.words_at(vision.panel(frame,'房内'),*boxes,names=names)):
        return True
    # 完整任务被浮标截断时，面板没有“任务”锚。用本帧唯一实测行首重新定位两个尾框。
    starts=[t for t in layout.expanded(frame,[boxes[0]]).labels if t.bounds and vision.page_score(t.confidence)
            and layout.word(t.text).startswith('与目标交') and position.near(t.bounds[0],t.y,75,306)]
    if len(starts)!=1:
        return False
    delta=int(starts[0].bounds[0])-75,int(starts[0].y)-306
    actual=[layout.shifted(b,delta) for b in boxes]
    return bool(all(actual) and split_label(vision.words_at(frame,*actual,names=names)))

@vision.frame_value
def clear_approach(frame):
    """仅允许靠近。完整的无价服务交互是停车依据，未归属的交易字样仍由公共层排险。"""
    from modules.hotel.hotel_shop import service
    if service(frame) or layout.interaction_row(frame,'开启事件') is not None:
        return False
    # 远门文字可能落在交互区。单独的“随机事件”不代表出现了 F，真实交互与收费仍拦截。
    if possible_event_key(frame):
        return False
    panel=vision.sections(vision.panel(frame,'房内'),[(909,510,1300,615)]).safe()
    return not (panel.has('接听','交互','调查','开启','确认','购买','领取','对话')
                or panel.dialog() or panel.blocking_notice())


def approach_lane(x,height):
    """同房已确认的事件标只决定靠近方向。远处维持原有横向范围，近处可小步斜向接近。"""
    # 字心 x1066，图标高约40，转镜后已经在角色正前方，原本又追了整圈。
    return abs(x-927)<=118+min(36,max(0,height-20)*1.5)


def approach_view(frame):
    """按随机事件图标和门名定位交互点，交互键已经出现时不向前推进。"""
    if not objective(frame):
        return None
    if not clear_approach(frame):
        return None
    mark=event_target(frame)
    if mark and approach_lane(mark.x,mark.size):
        return mark
    return None

def possible_event_key(frame):
    """仅在事件任务中排除无键帽笔画、无中性文字的伪交互。返回真时停转查字，不授权按 F。"""
    from modules.hotel.hotel_motion import interaction
    # interaction 已按本帧键帽及同排字迹重定位，不能再从未命中的旧位置取一块暗背景否决。
    return interaction(frame)

def find_event(ctx,place):
    """确认原事件房后先让开角色遮挡，再以同一枚事件标志的实测偏差对正。只返回门牌或已出现的 F。"""
    from modules.hotel.hotel_motion import pan_standing,pan_amount,moving_task,task_strokes
    # 找事件时反复扫过同一扇墙，实转52000、净转14600。
    # 先转开角色遮挡，再沿同向逐段找蓝标。实见目标仍独立对准，途中随时收镜。
    from modules.hotel.hotel_camera import SWEEP,FULL_SWEEP
    turn_limit=FULL_SWEEP
    shifts=iter((-3300,)+(-SWEEP,)*14)
    begin,epoch=ctx.journal.begin,ctx.focus_epoch
    reported=False
    key=(begin,place[2],(ctx.journal.prior or {}).get('n'),epoch)
    if getattr(ctx,'hotel_event_sweep',None)!=key:
        ctx.hotel_event_sweep=key
        ctx.hotel_event_angle=0
    travel=ctx.hotel_event_angle
    def reached(f):
        """转镜中途看见可用蓝标就先收镜。轮廓只要求下一帧实读目标，不给行走或 F 授权。"""
        from modules.hotel.hotel_doors import glance
        # 分段核对，不在按键看护里读字。已知偏侧标志只在进入朝向范围时收镜。
        for x,y,h,tint in glance(f):
            if tint=='蓝' and approach_lane(x,h):
                return True
        return False
    for attempt in range(15):
        ctx.check()
        frame=ctx._fresh_frame()
        if ctx.focus_epoch!=epoch or ctx.journal.begin!=begin:
            from modules.hotel.hotel_pages import Switched
            raise Switched('转镜时现场已变化，重新定位事件')
        ctx.hotel_last_frame=frame
        if event_key(frame):
            return True
        if not objective(frame) or possible_event_key(frame):
            # 明确切页直接交回分派；同页缺项在取新帧前留证，不沿旧目标转镜。
            from modules.hotel.hotel_pages import intercept
            from modules.recovery import incidents
            if getattr(ctx,'hotel_dispatch',None):
                intercept(ctx,frame)
            if not reported:
                incidents.signal(ctx,'read',frame=frame,attempt=1)
                reported=True
            ctx.wait(.18)
            continue
        mark=task_strokes(frame)
        def allowed(f):
            """未开事件时不能过门，转镜只核现场操控、任务和交互，不重复查进度。"""
            return (hotel_pointer.locked(ctx,f) and hotel_pointer.clear_view(f)
                    and ctx.focus_epoch==epoch and ctx.journal.begin==begin
                    and not possible_event_key(f) and (moving_task(f,mark) or objective(f)))
        target=event_target(frame)
        if not target and travel>=turn_limit:
            from modules.hotel.hotel_city import scan_stuck
            from modules.hotel.hotel_pages import Switched
            scan_stuck(ctx,place[2],frame,purpose='事件')
            raise Switched('事件寻路已交原房脱困')
        if target:
            # 已在头顶的近标高 65、文字中心 y112，摄像机绕人一圈也不会移到屏幕中心。
            # 仍在同房且没有交互条时交给短移纠偏，不再无限追着近标转。
            if close_above(target) and clear_approach(frame):
                return target
            if approach_lane(target.x,target.size):
                ready=approach_view(frame)
                if ready:
                    return ready
                if not reported:
                    from modules.recovery import incidents
                    incidents.signal(ctx,'read',frame=frame,attempt=1)
                    reported=True
                ctx.wait(.08)
                continue
            delta=pan_amount(target.x,927)
            # 先作一小段有方向的修正。新帧见到同一标志后再缩短余量，避免直接转出视野。
            if target.size>=28:
                delta=max(-2450,min(2450,delta))
        else:
            delta=next(shifts,0)
        # 最后一转已见正前方的随机事件。限额只管继续转镜，必须先读完末帧与交互。
        if not delta or attempt>=14:
            break
        # 已经看清目标时只调整准星。只有找不到事件标志时的搜索才计入一圈。
        if not target:
            remaining=turn_limit-travel
            delta=max(-remaining,min(remaining,delta))
        moved=pan_standing(ctx,allowed,delta,reached=reached if abs(delta)>1500 else None)
        travel=ctx.hotel_event_angle=0 if target else travel+abs(moved)
        ctx.wait(.10)
    return None

def close_above(mark):
    """近标高度来自实测。按标志高度判断是否已经贴近屏幕上沿。"""
    return bool(mark and mark.size>=49 and mark.y<=mark.size*3.1)


def event_room(frame):
    """核实原房号和随机事件任务。"""
    return location(frame) if objective(frame) else None

_EVENT_MISS='事件入口未生效 · 原房仍在 · '
_EVENT_EXHAUSTED='事件入口补按未生效 · 原房仍在 · '


def event_attempt(j,index):
    """0 首次，1 仅补一次，2 转入本房脱困。None 表示已开启或只许观察后继。"""
    src=j.origin('open_event')
    if not src or src['result'].partition('/')[0]!=str(index):
        return 0
    result=j.receipt('open_event')
    if not result or result['n']<src['n']:
        return None
    # 只承认本轮实际读到的原房。发出、等待到时或重启本身都不能恢复 F。
    stamp=src['result']
    if result['result'] not in (_EVENT_MISS+stamp,_EVENT_EXHAUSTED+stamp):
        return None
    # 迟到的对白、选项、免费页或战斗一旦已有动作，都归原事件，不可重开。
    for row in j.history[result['n']:]:
        if row['state']=='发出' and row['step'].startswith(('talk_','answer_','event_end_','fight_')):
            return None
    for step in ('unstick_'+str(index),'city_rejoin'):
        reset=j.receipt(step)
        if reset and reset['n']>result['n']:
            return 0
    return 1 if result['result']==_EVENT_MISS+stamp else 2


def event_floor(ctx,frame,expected):
    """只读原事件场地。对白、菜单、奖励与其他交互优先，不能从一帧缺 F 推断未开启。"""
    from modules.hotel.hotel_dialog import dialogue_visible
    from modules.hotel.hotel_pages import offer_overlay
    if (not hotel_pointer.locked(ctx,frame) or event_room(frame)!=expected
            or dialogue_visible(frame) or offer_overlay(frame)
            or layout.offset(frame,'提示') is not None or layout.offset(frame,'重塑说明') is not None):
        return False
    return bool(event_key(frame) or clear_approach(frame))


def opening_result(ctx,page,frame):
    """“开启事件”是可逆入口，与后面的对白推进和选择分账。只确认原房，重试须重新走定位和按键看护。"""
    from modules.hotel.hotel_actions import NAV_RESPONSE
    from modules.hotel.hotel_pages import delivery_age,wait_missing,Switched
    from modules.hotel.hotel_routes import active_goal
    from modules.hotel.hotel_trip import can_relocate
    from modules.recovery import incidents
    j=ctx.journal
    sent=j.pending_send
    src=j.origin('open_event',current=False)
    stage=event_stage(j)
    if not (stage and src and sent and j.pending=='open_event' and sent['step']=='open_event'
            and stage[0]==page.room and not j.interposed and not j.deferred() and not j.broken):
        return wait_missing(ctx,frame,'原房事件送达号或本局入口尚未核实')
    goal=active_goal(j)
    site=(goal.theme,goal.rank,*stage)
    begin,epoch,number=j.begin,ctx.focus_epoch,sent['n']
    def same_order():
        if (not can_relocate(ctx) or not j.active or j.begin!=begin or ctx.focus_epoch!=epoch
                or ctx.focus_pending.is_set() or j.pending_send is not sent):
            return False
        if number<=j.loaded:
            return (j.continuing and getattr(ctx,'hotel_resuming_dialog',None)==
                    (begin,j.loaded,number,stage))
        live=getattr(ctx,'hotel_delivery_scope',None)
        return bool(live and live[:2]==('open_event',number) and ctx._menu_owner==live[4]
                    and ctx.same_window_after_shift(live[2],live[3]))
    if not same_order():
        return wait_missing(ctx,frame,'原事件仍在核实同窗或续接凭据')
    if number>j.loaded and delivery_age(ctx,frame)<NAV_RESPONSE:
        return ctx.wait(.10)
    if not event_floor(ctx,frame,site):
        return wait_missing(ctx,frame,'等待事件实际对白、选项或原房任务标记')
    # F 已发，角色滑出交互圈。首帧先交公共纠错，换一帧确认后复用原靠近流程。
    incidents.signal(ctx,'same_page',frame=frame,pending=True,target_valid=False)
    ctx.check()
    fresh=ctx.diagnostic_frame()
    if not event_floor(ctx,fresh,site) or not same_order():
        raise Switched('事件已换页，重新分派当前画面')
    previous=j.receipt('open_event')
    reset=max((j.receipt(k) or {}).get('n',0) for k in ('unstick_'+str(page.room),'city_rejoin'))
    repeated=bool(j.relocation or previous and previous['n']>reset
                  and previous['result']==_EVENT_MISS+src['result'])
    missed=_EVENT_EXHAUSTED if repeated else _EVENT_MISS
    confirm(ctx,'open_event',missed+stage_id(site))
    ctx.hotel_event_prompt=None if event_key(fresh) else (begin,epoch,page.room)
    ctx.note('事件交互仍未完成，交给本房脱困' if repeated else '仍在原事件桌旁，重定位后只补一次开启键')


def near(ctx,place=None):
    """向本房认准的事件标志靠近一小段。出现交互提前松开，返回真实的同房状态。"""
    from modules.hotel.hotel_motion import short_move
    from modules.hotel.hotel_shop import service
    j=ctx.journal
    place=place or stable(ctx,event_room,frames=1)
    insist(j.active and not j.pending and place,'不在本次事件房门内')
    begin,epoch=j.begin,ctx.focus_epoch
    def same_task(f):
        """同一次接近只核任务。若切窗或换局，旧目标和短移回读一起失效。"""
        if not j.active or (j.begin,ctx.focus_epoch)!=(begin,epoch):
            from modules.hotel.hotel_pages import Switched
            raise Switched('事件靠近期间现场变化，保留原步待核')
        return place if objective(f) else None
    goal=find_event(ctx,place)
    if goal is True:
        return
    insist(goal,'未核实正前方事件标志')
    # 原房刚出现过 F 但角色滑出了范围。实见近标时先回半步，避免走过桌子后再转整圈。
    crossed=(getattr(ctx,'hotel_event_prompt',None)==(begin,epoch,place[2])
             and near_sign(ctx.hotel_last_frame)==goal)
    ctx.hotel_event_prompt=None
    if crossed or close_above(goal):
        # 近标偏肩时先横移到标志下方。仍未出现 F 才后退拉开视野，按新位置重新接近。
        token=j.begin,place[2]
        saved=getattr(ctx,'hotel_event_near',None)
        n=saved[1] if saved and saved[0]==token else 0
        key='backward'
        if not crossed and not n%2 and abs(goal.x-927)>115:
            key='left' if goal.x<927 else 'right'
        seconds=.12 if crossed else .09 if key!='backward' else .18
        def visible(f):
            mark=near_sign(f) if crossed else event_target(f)
            return bool(mark and (crossed or close_above(mark)) and same_task(f) and clear_approach(f)
                        and (key=='backward' or (mark.x<927)==(key=='left')))
        ctx.note(f'第{place[2]}房 · 事件近标 {goal.x},{goal.y} 高{goal.size} · {key} {seconds}秒后重定位')
        if short_move(ctx,'event_step',visible,key,seconds,detail=stage_id(place),
                      has_key=possible_event_key,arrived=event_key)==0:
            return
        ctx.hotel_event_near=(token,n+1)
        insist(stable(ctx,same_task,frames=1,seconds=1.2),'事件目标变动，留待当前页核对')
        confirm(ctx,'event_step','随机事件目标仍在 · '+stage_id(place))
        return
    # 门牌组用图标高的 1.1 倍回算字心，近标用 1.2 倍。保留首帧真实图标中心，
    # 从远标切到气泡时不能按后一帧的比例反推前一帧。
    origin_y=goal.y-round(goal.size*(1.20 if near_sign(ctx.hotel_last_frame)==goal else 1.10))
    def aligned(frame):
        """本帧正确图标持续在同方向，且当前没有互动框。"""
        if not same_task(frame):
            return False
        x,y,h=goal.x,goal.y,goal.size
        # 近标单独按气泡定位，交互有独立 F 核验。
        live=near_sign(frame)
        # 近标会随靠近迅速放大，实测 40 → 57。只要图标和同一组引导名相符即可。
        if live and position.near(live.x,live.y-round(live.size*1.2),x,origin_y):
            x,y,h=live.x,live.y,live.size
            if not approach_lane(x,h):
                return False
            boxes=[(x-round(h*1.62),y-round(h*t),x+round(h*1.62),y+round(h*.51)) for t in (.45,.54)]
            if (not possible_event_key(frame) and not service(frame)
                    and layout.interaction_row(frame,'开启事件') is None
                    and any(t=='随机事件' and vision.page_score(q) for t,q in vision.words_at(frame,*boxes,names='随机事件'))):
                return stride(h)
            return False
        area=position.expand((x-56,origin_y-56,x+56,origin_y+56))
        found=[(u,v+round(k*1.1),k) for u,v,k in candidates(frame,area)
               if position.near(u,v,x,origin_y) and .65*h<=k<=1.55*h]
        if len(found)!=1:
            return False
        x,y,h=found[0]
        if not approach_lane(x,h):
            return False
        # 事件标靠近后高 57，四字超过 150 像素。固定 128 宽读成“道机事件”。
        # 宽度随图标增长。原任务和图标均已确认，通用标题近似已消歧时不再要求第二个裁边。
        label=vision.words_at(frame,*[(x-round(h*w),y-round(h*.50),x+round(h*w),y+round(h*.51))
                                      for w in (1.35,1.52,1.78)],names='随机事件')
        seen=any(t=='随机事件' and vision.page_score(q) for t,q in label)
        if not seen and h<48:
            small=vision.words_at(frame,(x-64,y-19,x+64,y+26),(x-50,y-14,x+51,y+22),names='随机事件')
            seen=any(t=='随机事件' and vision.page_score(q) for t,q in small)
        if seen and clear_approach(frame):
            return stride(h)
        return False
    # 同一人物高 38 至 40 起步，原先 0.51/0.30 秒都曾在惯性停步前穿过交互圈。
    # 靠近时按标志高度连续缩步，起步时只缩不延。远处保留原速度，实见键帽随时松开。
    def stride(height):
        # 实测标高 40 时走 .209 秒会掠过 F，缩至 .153 秒，远处保留原最大步幅。
        seconds=max(.12,min(.51,.51-(height-33)*.051))
        return round(min(seconds,.18) if abs(goal.x-927)>118 else seconds,3)
    seconds=stride(goal.size)
    ctx.log('事件标志靠近 '+str((goal.x,goal.y,goal.size,seconds)))
    if short_move(ctx,'event_step',aligned,'forward',seconds,detail=stage_id(place),
                  has_key=possible_event_key,arrived=event_key)==0:
        return
    insist(stable(ctx,same_task,frames=1,seconds=.8),'事件目标变动，留待当前页核对')
    confirm(ctx,'event_step','随机事件目标仍在 · '+stage_id(place))

def event_key(frame):
    """已定位的事件只需当前操控与同排 F，临按不重复查进度、任务或生命。"""
    return bool(hotel_pointer.captured(frame) and hotel_pointer.clear_view(frame)
                and layout.interaction_label(frame,'开启事件',passage=True))


def prompt(frame):
    """仅识别当前房的“F 开启事件”，不能替代回复、确认或购买。"""
    return room_no(frame) if event_key(frame) else None

def open_event(ctx,frame=None):
    """只在本房核准的交互行发 F。原房未开启的回执允许重新靠近并再试一次。"""
    j=ctx.journal
    # 同一分派帧上的事件任务已核实后直接找准星。按 F 前仍从新帧核对本次任务和“开启事件”。
    where=(event_room(frame) if frame is not None else None) or stable(ctx,event_room,frames=1,seconds=.45)
    insist(j.active and not j.pending,'当前事件仍有未核操作')
    insist(where,'事件目标变动，留待当前页核对')
    attempt_state=event_attempt(j,where[2])
    if attempt_state not in (0,1):
        from modules.hotel.hotel_pages import wait_missing
        return wait_missing(ctx,frame if frame is not None else ctx.hotel_last_frame,'当前事件只核实际后继，不重做回答')
    begin,epoch=j.begin,ctx.focus_epoch
    def ready(f):
        """首次已核同一局和房间，换窗或新局需重建。未见交互返回 None，交给稳定观察器。"""
        if j.active and j.begin==begin and ctx.focus_epoch==epoch and event_key(f):
            return True
    for attempt in range(4):
        ctx.check()
        if not j.active or (j.begin,ctx.focus_epoch)!=(begin,epoch):
            from modules.hotel.hotel_pages import Switched
            raise Switched('事件靠近时现场变化，重新读取现场')
        # 入口和每次靠近都已回读任务。明确还没有 F 时直接找标，不反复等同一个空提示。
        current=vision.current_frame(ctx)
        if current is None and not attempt and frame is not None and epoch==getattr(ctx,'hotel_dispatch_epoch',None):
            current=frame
        found=ready(current) if current is not None else None
        if not found and attempt==3:
            found=stable(ctx,ready,seconds=.65,frames=1)
        if found:
            ctx.note('第'+stage_id(where)+'房 · '+('重新靠近后补按开启键' if attempt_state else '开启随机事件'))
            ctx.hotel_event_prompt=(begin,epoch,where[2])
            # 补按沿用原导航重试的 0.10 秒，提交前仍从新帧核实交互行。
            press(ctx,'open_event',ready,duration=.10 if attempt_state else .06,detail=stage_id(where))
            ctx.hotel_event_prompt=None
            return
        if attempt<3:
            near(ctx,where)
    insist(False,'开启事件的按键尚未亮起')


