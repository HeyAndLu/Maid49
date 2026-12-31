"""中途与末房住宿激励共用定位和纠偏。用户授权的实际领取独立交给激励模块。"""
from dataclasses import dataclass,field
import time
import cv2
import numpy as np
from modules.control.vision import position
from modules.hotel import hotel_layout as layout,hotel_pointer,hotel_vision as vision
from modules.hotel import hotel_checkout as checkout
from modules.hotel.hotel_actions import confirm
from modules.hotel.hotel_motion import interaction,moving_prompt,short_move,pan_amount,pan_standing
from modules.hotel.hotel_room import turn_reference,same_task
from modules.hotel.hotel_routes import active_goal
from modules.hotel.hotel_session import insist,report
from modules.recovery import incidents
from modules.hotel.hotel_lobby import PAGE_MIN,readable

# 可选目标、独立礼物路标和退房 F 分别核对。首通勾和住宿激励物品均不能证明可领。
OPTION=r'\(可选\)消耗精力换取奖励'
ROW=(891,530,1354,602)
STATES=('未见额外激励，是否提供待核','仅见可选任务','仅见住宿激励路标','已见住宿激励交互，资格待核',
        '本档明示无额外激励','可领条件待核','详情未列住宿激励，末房与结算均未见入口')

@dataclass
class Visit:
    entry:int
    room:int=0
    seen:set=field(default_factory=set)
    done:bool=False
    turns:int=0
    swept:int=0
    stalled:int=0
    began:float=0.
    seek_return:int=0
    turn_sample:tuple|None=None
    recovered:bool=False
    last_approach:tuple|None=None
    lost_mark:bool=False
    seek_door:bool=False
    far_aimed:bool=False

def selected(ctx):
    """仅核实同号本局与当前任务，已发移动即使这次不领奖也要回读。"""
    j=ctx.journal
    return bool(ctx.hotel_mode==ctx.hotel_permit and ctx.hotel_mode in ('单局','自动推关')
                and j.active and j.entry and not ctx.claim_attempted
                and (j.begin>j.loaded or j.continuing and j.receipt('start'))
                and (ctx.hotel_goal==active_goal(j) or
                     ctx.hotel_goal is None and ctx.hotel_mode=='自动推关' and j.continuing))

def visit(ctx,index=None):
    """每一房有独立的寻宝及完成状态。回看同一房时不会重新开始一次消费。"""
    state=getattr(ctx,'hotel_gift_visit',None)
    if state is None or state.entry!=ctx.journal.begin or index and state.room!=index:
        j=ctx.journal
        state=ctx.hotel_gift_visit=Visit(j.begin,index or 0)
        # 已核 F 并退开，续测应继续找退房门。只有本局明确的末房实际退步回执才沿用入口观察。
        if j.continuing and j.active:
            name=active_goal(j)
            for row in reversed(j.history[j.begin:]):
                if (row['state']=='确认' and row['step'].startswith('back_')
                        and row['step'].endswith('_住宿激励')):
                    step=row['step']
                    number=step.split('_')[1]
                    source=j.origin(step)
                    if (source and number.isdecimal() and (not index or int(number)==index) and source['n']<row['n']<=j.loaded
                            and source['result']==f'{name.name} {number}/{number}'
                            and row['result']==f'第{number}房结算指引仍在 · 激励未交互'):
                        state.done=True
                        state.seen.add('激励交互')
                        ctx.note('本局末房已实见奖励交互并退开 · 继续找退房门，不重走激励')
                    break
    return state

def outcome(ctx):
    """只在完成退房后用于实胜分类。没有检测到路标不能据此断言本档没有奖励。"""
    seen=visit(ctx).seen
    if '明示无激励' in seen:
        return STATES[5] if seen.intersection(('激励交互','房内领取入口','礼物路标','可选任务','可领')) else STATES[4]
    if '可领' in seen:
        return STATES[5]  # 已有肯定证据后来被否决，不能降为无奖励。
    for kind,i in (('激励交互',3),('房内领取入口',3),('礼物路标',2),('可选任务',1)):
        if kind in seen:
            return STATES[i]
    return STATES[0]

def observe(ctx,frame,kind,mark=None):
    """每局每类只回调一次。交付只读、仅留相关局部的原尺寸副本，不交控制器、原图或身份。"""
    if not selected(ctx):
        return
    state=visit(ctx)
    if kind in state.seen:
        return
    ctx.check()
    if not ctx.hotel_window_ok() or ctx.focus_pending.is_set():
        return
    state.seen.add(kind)
    ctx.note('住宿激励观察 · '+kind+' · 未发送激励交互或领取')
    observer=getattr(ctx,'hotel_reward_observer',None)
    if observer is None:
        return
    # 不复制聊天、角色列表、玩家信息区。保留任务、交互及实测礼物附近或奖励栏。
    pic=np.zeros_like(frame)
    areas=[(40,116,342,361),ROW]
    if mark:
        areas.append(tuple(map(int,mark.bounds)))
    if kind in ('激励交互','交互待辨','可领','明示无激励'):
        areas.append((1000,236,1886,875))
    for area in areas:
        l,t,r,b=position.expand(area)
        t=max(110,t)
        b=min(1015,b)
        if b>t:
            pic[t:b,l:r]=frame[t:b,l:r]
    try:
        observer(kind,np.frombuffer(pic.tobytes(),dtype=pic.dtype).reshape(pic.shape))
    except Exception as error:
        report(ctx,error,frame=frame)
        raise
    ctx.check()

@vision.frame_value
def no_extra(frame):
    """只采明确否定整句。灰态、已领、次数用尽、价格缺失及低难度均不能代替不存在。"""
    rule=r'(?:本档|本层|本难度|当前难度)?(?:无|没有|不提供|未设置)(?:额外)?(?:住宿激励|通关奖励)'
    hits=layout.matches(frame,checkout.REWARD_AREA[0],rule,score=.70)
    if len(hits)!=1 or not layout.reread(frame,hits[0],rule,score=.65):
        return False
    panel=layout.expanded(frame,checkout.REWARD_AREA).without_controls(hits[0])
    return not panel.blocking_notice() and not panel.has('住宿激励','通关奖励','领取','消耗','支付','购买')

def lettering(frame,label,rule):
    """按本帧实测字界复读。靠近时白字可能变黄，另取暖黄笔画，不把光晕当作文字。"""
    if layout.reread(frame,label,rule,score=PAGE_MIN):
        return True
    l,t,r,b=map(int,label.bounds)
    x,y,u,v=layout.clip(frame,(l-4,t-3,r+4,b+3))
    if u-x<8 or v-y<8:
        return False
    blue,green,red=cv2.split(frame[y:v,x:u].astype('int16'))
    ink=((red>154)&(green>119)&(red-blue>25)&(green-blue>9)).astype('uint8')*255
    if np.count_nonzero(ink)<20:
        return False
    img=cv2.cvtColor(ink,cv2.COLOR_GRAY2BGR)
    reads=vision.words_at(img,(0,0,u-x,v-y),(1,1,u-x-1,v-y-1))
    return len(reads)==2 and all(readable(q) and layout.word(text)==layout.word(label.text) for text,q in reads)

@vision.frame_value
def optional(frame):
    from modules.recovery.ocr_review import closest_text
    # 可选任务只决定是否找礼物，不直接触发领取。允许符号和一两个字的波动。
    for item in layout.expanded(frame,[(58,306,406,364)]).labels:
        if not item.bounds or not readable(item.confidence) or not position.inside(item.x,item.y,(70,313,382,358)):
            continue
        text=layout.word(item.text).strip('()')
        if len(text)>=6 and closest_text(text,('可选)消耗精力换取奖励','消耗精力换取奖励')):
            return True
    return False

def gift_shape(light):
    if (min(light[2:13,3:17].mean(),light[2:13,19:33].mean())>.12
            and light[11:20,3:33].mean(axis=1).max()>.56
            and min(light[21:32,7:15].mean(),light[21:32,21:29].mean())>.48
            and light[20:33,14:22].mean(axis=0).min()<.60 and light.mean()<.81):
        return True
    return False

def glimpse_gift(frame):
    """转镜途中只用实拍礼盒的轮廓决定是否收镜。停下后再核字，走路和按 F 不采用轮廓结果。"""
    from modules.hotel.hotel_doors import white_label
    left,top,right,bottom=position.expand((110,12,1820,670))
    white=cv2.inRange(frame[top:bottom,left:right],(154,154,154),(255,255,255))
    shapes=cv2.dilate(white,np.ones((3,3),'uint8'))
    for x,y,w,h,area in cv2.connectedComponentsWithStats(shapes)[2][1:].tolist():
        if not (13<=h<=88 and .7*h<=w<=1.45*h and .24*w*h<=area):
            continue
        mask=cv2.resize(white[y:y+h,x:x+w],(36,36),interpolation=cv2.INTER_AREA)>105
        if gift_shape(mask) and white_label(frame,left+x+w//2,top+y+h//2,h):
            return True
    return False


def gift_icon(frame,label):
    """四字宽约 94、礼盒高约 32、中心在文字上方约 43。随实际字宽核蝴蝶结、横盖和两半盒身。"""
    l,t,r,b=map(int,label.bounds)
    width=r-l
    # 由真实四字行向上找礼盒轮廓。标题边框漂移不再决定盒盖和缎带的采样位置。
    left,top,right,bottom=layout.clip(frame,(l,t-round(width*.85),r,t))
    if right<=left or bottom<=top:
        return False
    blue,green,red=cv2.split(frame[top:bottom,left:right].astype('int16'))
    ink=(((blue>154)&(green>154)&(red>154))|
         ((red>177)&(green>146)&(red-blue>35)&(green-blue>18))).astype('uint8')
    gap=max(2,round(width*.055))
    shapes=cv2.dilate(ink,np.ones((gap,gap),'uint8'))
    hits=0
    for x,y,w,h,n in cv2.connectedComponentsWithStats(shapes)[2][1:].tolist():
        if not (.21*width<=h<=.61*width and .7*h<=w<=1.45*h and n>=.20*w*h):
            continue
        if not (x<=label.x-left<=x+w and .65*width<=b-top-y<=1.35*width):
            continue
        light=cv2.resize(ink[y:y+h,x:x+w]*255,(36,36),interpolation=cv2.INTER_AREA)>105
        if gift_shape(light):
            hits+=1
    if hits:
        return hits==1
    # 发光连上背景时仍按三种图形尺度复核，仍须有完整缎带、盒盖和左右盒身。
    for scale in (.34,.30,.38):
        size=width*scale
        x,y=int(label.x),int(label.y)
        box=tuple(map(round,(x-.56*size,y-1.92*size,x+.56*size,y-.79*size)))
        if size<14 or size>98 or layout.clip(frame,box)!=box:
            continue
        tile=cv2.resize(layout.crop(frame,box),(36,36),interpolation=cv2.INTER_AREA).astype('int16')
        blue,green,red=cv2.split(tile)
        if gift_shape(((blue>154)&(green>154)&(red>154))|
                      ((red>177)&(green>146)&(red-blue>35)&(green-blue>18))):
            return True
    return False

def find_mark(frame,area):
    labels=layout.matches(frame,area,'住宿激励',score=PAGE_MIN)
    # 已确认末房。实际四字与独立礼盒图形同时给出方向即可靠近，不要求缩放中的原行两次逐字相同。
    marks=[t for t in labels if gift_icon(frame,t)]
    if not marks:
        from modules.recovery.ocr_review import closest_text
        notes=layout.expanded(frame,[area])
        marks=[t for t in notes.labels if t.bounds and readable(t.confidence)
               and position.inside(t.x,t.y,area) and 3<=len(t.text)<=5
               and closest_text(t.text,('住宿激励','退房离店','领取奖励'))=='住宿激励'
               and gift_icon(frame,t)]
    if not marks:
        marks=[t for t in labels if layout.word(t.text)=='住宿激励' and readable(t.confidence)
               and not position.inside(t.bounds[0],t.y,position.INTERACTION_TEXT)]
    return marks[0] if len(marks)==1 else None

@vision.frame_value
def veiled_mark(frame):
    """只为走位找回透过蓝色退房门的礼盒字样。没有交互许可，不参与领取按钮判断。"""
    from dataclasses import replace
    from modules.recovery.ocr_review import closest_text
    if not optional(frame):
        return None
    # 近景门框为 239×384，盖住礼盒四字和图标。沿用远门的蓝白色差定位遮挡，
    # 在实际连通区域左右各多留一行标题宽度。文字识别不依赖上一帧方向或门框完整。
    left,top,right,bottom=position.expand((0,100,1920,700))
    view=frame[top:bottom,left:right]
    light=cv2.inRange(view,(140,117,100),(255,255,255))
    light[cv2.subtract(view[:,:,0],view[:,:,2])<22]=0
    joined=cv2.morphologyEx(light,cv2.MORPH_CLOSE,np.ones((7,5),'uint8'))
    found=[]
    for x,y,w,h,_ in cv2.connectedComponentsWithStats(joined)[2][1:].tolist():
        if h<62 or w<37 or not .20*h<=w<=1.43*h:
            continue
        l,t=left+x,top+y
        a,c,e,d=position.expand((l-110,t-30,l+w+110,t+h+30))
        tile=frame[c:d,a:e].copy()
        blue,green,red=cv2.split(tile)
        tile[(cv2.subtract(blue,red)>=22)|(red<132)|(green<134)|(blue<134)]=0
        for hit in vision.sections(tile,[(0,0,e-a,d-c)]).labels:
            if not hit.bounds or not readable(hit.confidence):
                continue
            name=layout.word(hit.text)
            if not (3<=len(name)<=5 and closest_text(name,('住宿激励','退房离店','领取奖励'))=='住宿激励'):
                continue
            cx,cy=a+hit.x,c+hit.y
            if not position.inside(cx,cy,(0,12,1920,670)) or position.inside(cx,cy,ROW):
                continue
            x0,y0,x1,y1=hit.bounds
            area=(a+x0,c+y0,a+x1,c+y1)
            if not any(position.near(cx,cy,old.x,old.y) for old in found):
                found.append(replace(hit,x=cx,y=cy,bounds=area,sample=None))
    return found[0] if len(found)==1 else None

@vision.frame_value
def plain_mark(frame):
    """普通文字及图标只查一次。同帧用命中与否区分遮挡补读。"""
    return find_mark(frame,(110,12,1820,670))

@vision.frame_value
def waypoint(frame):
    """可见标志优先。门框遮字时仅为寻路补读同一帧，激励交互仍须核实当前 F 行。"""
    return plain_mark(frame) or veiled_mark(frame)

def without_marker(frame,panel):
    """仅剔除同图中单独的路标。交互行和奖励栏内的同名文字仍须单独核查。"""
    if not panel.has('住宿激励'):
        return panel
    mark=waypoint(frame)
    if mark and not position.inside(mark.bounds[0],mark.y,position.INTERACTION_TEXT):
        return panel.without_controls(mark)
    return panel

@vision.frame_value
def gift_control(frame):
    """F 同行的领取奖励是交互。只有同名的住宿激励才需区分悬浮路标，报价和扣款另行判断。"""
    from modules.recovery.ocr_review import closest_text
    panel=layout.expanded(frame,[ROW])
    if panel.dialog() or panel.blocking_notice():
        return None
    names=[]
    for item in panel.labels:
        if (not item.bounds or not readable(item.confidence)
                or not position.inside(item.bounds[0],item.y,position.INTERACTION_TEXT)):
            continue
        raw=layout.word(item.text)
        if not 3<=len(raw)<=5:
            continue
        caption=closest_text(raw,('领取奖励','住宿激励','退房离店','开启事件','开启战斗','恢复生命值'))
        if caption in ('领取奖励','住宿激励'):
            names.append((item,caption))
    if len(names)!=1:
        return None
    label,caption=names[0]
    # 礼盒悬在 F 行背后。上方的高光恰好像盒盖，不能否决已经读出的领取动作。
    if caption=='住宿激励' and gift_icon(frame,label):
        return None
    l,t,_,b=map(int,label.bounds)

    if any(w is not label and w.bounds and w.confidence>=.5 and max(t,w.bounds[1])<min(b,w.bounds[3])
           and layout.word(w.text) in ('退房离店','开启事件','购买','兑换','领取','确认') for w in panel.labels):
        return None
    key=layout.interaction_key(frame,label,panel)
    if key is not None:
        return caption,tuple(map(int,key)),tuple(map(int,label.bounds)),round(label.confidence,3)


def gift_key(frame):
    """只报告可见交互，原房资格、实付报价和实际下发分别管理。"""
    return gift_control(frame) is not None


def room_site(ctx,frame):
    """末房读结算指引，中途只认当前房的选门任务。两者按画面自动分派。"""
    from modules.hotel.hotel_room import location,exit_status
    if checkout.bound_exit(ctx):
        return checkout.registered_exit(ctx,frame)
    at=location(frame)
    if not at or not at[0]:
        return None
    if at[2]==at[3]:
        return checkout.registered_exit(ctx,frame)
    return at if exit_status(frame,numbers=False) else None


def en_route(ctx,frame,index):
    """过门前按可选任务、精英房或实见礼盒进入寻宝。普通房不搜整屏。"""
    from modules.hotel.hotel_incentive import enabled
    if not enabled(ctx):
        return _pass_gift(ctx,frame,index)
    j=ctx.journal
    state=getattr(ctx,'hotel_gift_visit',None)
    tracked=bool(state and state.entry==j.begin and state.room==index)
    if tracked and state.done and not (moving_prompt(frame) and gift_key(frame)):
        return False
    if not tracked:
        arrival=j.arrival(index)
        elite=arrival and '精英' in arrival['step']
        if not elite and not optional(frame) and not (moving_prompt(frame) and gift_key(frame)):
            return False
        state=visit(ctx,index)
        state.seen.add('途中目标')
        if elite:
            ctx.note(f'第{index}房 · 精英战后先查住宿激励，再选门')
        from modules.hotel.hotel_incentive import note
        note(ctx,frame,f'第{index}房-战后指引')
    place=room_site(ctx,frame)
    if not place or place[2]!=index:
        from modules.hotel.hotel_pages import wait_missing
        wait_missing(ctx,frame,'战后寻礼物，当前任务正在变化')
        return True
    return approach(ctx,frame,place)


def _pass_gift(ctx,frame,index):
    """经过非目标的礼盒 F 行时只登记当前字形以便继续走路，不提供交互许可。"""
    if moving_prompt(frame) and gift_key(frame) and not checkout.interaction_label(frame):
        from modules.hotel.hotel_motion import label_ink,prompt_keys
        ink=label_ink(frame)
        if len(prompt_keys(frame))==1 and ink.sum()>=42:
            ctx.hotel_past_gift=(ctx.focus_epoch,ctx.journal.begin,index,ink)
    return False


def read_move(ctx,frame,index):
    """确认原房仍在，不把走动记作激励已到、已领或换房。已发移动只查其后继。"""
    from modules.hotel.hotel_pages import wait_missing
    j=ctx.journal
    step=j.pending
    at=room_site(ctx,frame)
    origin=j.origin(step)
    if not (selected(ctx) and at and at[2]==index and step in (f'walk_{index}_住宿激励',f'back_{index}_住宿激励',f'side_{index}_住宿激励')
            and origin and j.pending_send and origin['n']+1==j.pending_send['n']
            and origin['result']==f'{at[0]} {at[1]} {index}/{at[3]}'):
        return wait_missing(ctx,frame,'激励观察移动已发，等待同档末房回读')
    if index==at[3]:
        checkout.terminal(ctx,index)
    confirm(ctx,step,f'第{index}房结算指引仍在 · 激励未交互' if index==at[3]
            else f'第{index}房选门指引仍在 · 激励未交互')
    ctx.hotel_exit_sweep=None
    # 只在本局有新确认时重新起算。离得远时从搜索、走近到亮起 F 会跨过多个短移。
    state=visit(ctx,index)
    state.began=time.monotonic()-ctx.focus_waited
    state.swept=0
    state.seek_return=0
    state.turn_sample=None
    state.recovered=False
    # 每段短移的回读帧已证明原房与指引。只接着定位，不借旧帧发输入。
    # 刚出现的礼盒键交给 open_offer 自己核实，退开后照常交回找门。
    if (step.startswith(('walk_','side_')) and getattr(ctx,'hotel_dispatch',None)
            and ctx.hotel_dispatch_epoch==ctx.focus_epoch and frame is ctx.hotel_last_frame):
        # 走到礼盒后同帧已出结算指引，但 F 晚于停止前进才亮起。
        # 近景且还无交互时让分派取下一帧；同帧已亮或远景仍直接处理，不为此再试走两次。
        last=state.last_approach
        if (step==f'walk_{index}_住宿激励' and last and last[0]==ctx.focus_epoch
                and last[2]<=330 and not gift_key(frame) and not interaction(frame)):
            ctx.wait(.10)
            return
        approach(ctx,frame,at)


def approach(ctx,frame,place):
    """返回真时本次分派到此结束。每次最多一段托管移动或转向，下一帧重新核实目标。"""
    from modules.hotel.hotel_camera import SWEEP,FULL_SWEEP
    from modules.hotel.hotel_pages import wait_missing
    from modules.hotel import hotel_incentive as prize
    from modules.combat import combat_tool
    j=ctx.journal
    if not prize.eligible(ctx):
        return _pass_gift(ctx,frame,place[2]) if place else False
    insist(place and room_site(ctx,frame)==place and not j.pending and not j.issued('checkout')
           and not j.deferred() and not j.interposed and not j.broken,'激励观察缺少原登记末房或另有待核动作')
    index=place[2]
    final=index==place[3]
    state=visit(ctx,index)
    if final and not state.began:
        checkout.terminal(ctx,index)
    settled=prize.completed(ctx,place)
    if settled:
        state.done=True
        return _pass_gift(ctx,frame,index)
    if state.done and not gift_key(frame):
        return False
    epoch=ctx.focus_epoch
    if epoch!=getattr(ctx,'hotel_dispatch_epoch',None) or not ctx.hotel_window_ok():
        from modules.hotel.hotel_pages import Switched
        ctx.check()
        insist(getattr(ctx,'hotel_dispatch',None) and ctx.hotel_window_ok(),'末房观察的原窗口或分派已失效')
        raise Switched('末房观察位置变化，重新判页')
    walk=f'walk_{index}_住宿激励'
    detail=f'{place[0]} {place[1]} {index}/{place[3]}'
    def same(f):
        return bool(epoch==ctx.focus_epoch and hotel_pointer.locked(ctx,f)
                    and room_site(ctx,f)==place)
    if gift_key(frame):
        if checkout.interaction_label(frame):
            wait_missing(ctx,frame,'激励与退房交互同排冲突，仅重读')
            return True
        ctx.hotel_dispatch=None
        prize.open_offer(ctx,place)
        return True
    exiting=bool(checkout.interaction_label(frame))
    if not exiting and (interaction(frame) or layout.offset(frame,'交互') is not None):
        if '交互待辨' not in state.seen:
            incidents.signal(ctx,'read',frame=frame,target_valid=False,expected='奖励提示')
        observe(ctx,frame,'交互待辨')
        wait_missing(ctx,frame,f'第{index}房奖励交互名称或键帽尚未配对，保留原房不发 F')
        return True

    if final and no_extra(frame):
        observe(ctx,frame,'明示无激励')
        state.done=True
        return False
    if optional(frame):
        observe(ctx,frame,'可选任务')
    mark=waypoint(frame)
    if mark:
        state.swept=0
    elif state.swept>=FULL_SWEEP:
        # 已核本房奖励入口未发、未在报价或领取转场。不能把扫满一周当成无奖励或退房许可。
        from modules.hotel.hotel_city import scan_stuck
        return scan_stuck(ctx,index,frame,purpose='礼盒')

    prior=state.last_approach
    came_from_gift=bool(prior and prior[0]==epoch and (j.prior or {}).get('step')==walk)
    if not mark and came_from_gift and not state.lost_mark:
        state.lost_mark=True
        incidents.signal(ctx,'read',frame=frame,target_valid=False,expected='奖励提示')
        ctx.wait(.12)
        return True
    side=f'side_{index}_住宿激励'
    # 前进一步后礼物被门框遮住，退房 F 还没有亮起。等方向大致对齐，
    # 只在原房同一遮挡仍在时向右让出半步，重新找礼物。退房、报价、实领均不能借此按 F。
    if (final and mark and not exiting and not j.issued(side)
            and abs(mark.x-915)<=155 and not plain_mark(frame)):
        def uncovered(f):
            if not same(f) or interaction(f) or gift_key(f):
                return False
            current=veiled_mark(f)
            return bool(current and position.near(current.x,current.y,mark.x,mark.y))
        actual=short_move(ctx,side,uncovered,'right',.42,detail=detail)
        state.last_approach=None
        ctx.log(f'第{index}房 · 礼盒与退房门重叠，横移让开 {actual:.2f}秒')
        return True
    # 原步行已核原房后接回，内存里的上一坐标不再有效。退房行仍占 F，
    # 本局最后一笔就是靠近礼物且尚未横移时，按当前提示让路，不需要找回旧像素。
    after_gift_move=(j.prior or {}).get('step')==walk
    if (final and exiting and (after_gift_move or state.seek_door and mark)
            and not j.issued(side)):
        # 已确认当前 F 是退房，不能把它当礼盒。刚靠近后路标被遮住或原地没进展，
        # 仅在本房向右短移一次让开门框，下一帧再找实体，不按交互、不借旧坐标继续走。
        if not mark or not came_from_gift or position.near(mark.x,mark.y,prior[1],prior[2]):
            def beside(f):
                return bool(same(f) and checkout.interaction_label(f) and not gift_key(f))
            actual=short_move(ctx,side,beside,'right',.42,pass_existing=True,detail=detail)
            state.last_approach=None
            ctx.log(f'第{index}房 · 让开退房门框 {actual:.2f}秒 · 重新定位住宿激励')
            return True
    if mark:
        state.seek_door=False
    elif state.seek_door and not exiting:
        # 改沿退房门靠近期间，每张新图仍会找礼物，不能在 follow_exit 中重新启动原地扫视。
        return False
    if mark and state.lost_mark:
        # 重新看到独立礼盒就是实质进展。总步数、总转角上限仍然有效。
        state.began=time.monotonic()-ctx.focus_waited
        state.lost_mark=False
        ctx.note('原房重新定位到礼盒 · 继续靠近')
    elif not mark and '礼物路标' in state.seen:
        state.lost_mark=True
    if mark and '礼物路标' not in state.seen:
        observe(ctx,frame,'礼物路标',mark)
        state.began=time.monotonic()-ctx.focus_waited

    if final and not mark and not exiting:
        # 场地尽头只显示远门时礼物名称也还没加载，先随退房导航走近，不能原地找一个未显示的字。
        from modules.hotel.hotel_exit_route import distant
        if distant(frame):
            return False
    now=time.monotonic()-ctx.focus_waited
    if not state.began:
        state.began=now
    # 已看到礼物、短移进度已核实，旧计时仍包含远门转向，导致第一次走动即放弃。
    # 只量未取得新证据的时间。累计看护、步数及扫视仍有界，不确认可领也不发领取。
    if now-state.began>=30 or state.turns>=18 or state.stalled>=3 or len(j.issued(walk))>=12:
        if not state.done:
            incidents.signal(ctx,'read',frame=frame,target_valid=False,expected='奖励提示')
        if final and not state.recovered and not mark:
            state.recovered=True
            state.began=now
            state.turns=state.swept=state.stalled=0
            if exiting:
                # 已在门口时返回 False 会直接触发退房。先重找路标，未交互不结算本轮观察。
                ctx.note('退房提示仍在 · 不按 F，重定位一次礼盒')
                return True
            state.seek_door=True
            ctx.note('未见礼盒，借可见的退房门靠近后再查，不提前退房')
            return False
        if not state.done:
            state.done=True
            ctx.note(f'第{index}房未定位到可交互礼物 · '+outcome(ctx)+(' · 继续找退房门' if final else ' · 恢复选门'))
        return False
    # 退房与礼盒可能在同一视野。只允许路过已核清的退房 F，出现新交互由短移控制器立即收步。
    searching=False
    if mark:
        from modules.combat import duel
        width=int(mark.bounds[2]-mark.bounds[0])
        # 礼盒文字在 78–81 像素间抖动时，前后两次容许的走向相差 30 像素。
        # 跨过退房门会让透视大小回落。远端对准 927，近端连续过渡到偏肩的 879。
        center=927-min(48,max(0,width-80)*1.5)
        error=int(mark.x)-center
        # 礼盒远标 x810～826 反复转镜后仅差一小步。相同礼标可走短段，
        # 靠近时再缩小方向范围。原房指引、实测礼物和交互核对不随之扩大。
        # 末房近标宽 120～179，x978～1080 在人物前方，旧线反复旋转十多次。
        # 近处按礼物自身占幅放宽一步的走向，交互与报价仍等各自的实际提示。
        lane=90+min(30,max(0,100-width))+min(120,max(0,width-84)*3)
        # x758～848，礼标持续靠近。中距走小步即可，避免每一步都转镜。
        if not exiting and width>=60:
            lane=max(lane,min(170,2*width+position.RADIUS))
        # 末房远处礼盒 y416、x760 一带时，原逻辑连续走了七个约 .37 秒的短段，
        # 还穿过了退房 F 区域。先向礼物微调一次再直走。近景、已在退房提示上仍走原短步。
        # 末房长走廊，门楣高低随地图和镜头改变。走过一段后用同一礼标的实际升速区分远近，
        # 只有字幅不大、未出现 F、没有转镜并且确有向前位移时，才延长下一步。
        prev=state.last_approach
        slow=bool(came_from_gift and prev and len(prev)>=4 and prev[3]>.20 and width<94
                  and not exiting and abs(mark.x-prev[1])<=width
                  and 0<prev[2]-mark.y<=16*prev[3])
        # 原地校向没有前移。只在同房同标、宽度与高度还对应时保留刚量出的远距结论。
        sample=state.turn_sample
        if (state.far_aimed and sample and sample[0]==epoch and not exiting and width<94
                and abs(mark.y-sample[2])<=position.RADIUS and .70*sample[3]<=width<=1.35*sample[3]):
            slow=True
        # 贴近前，同一路标的字宽在 68 至 99 间波动，纵向仍在 570 附近。
        # 远处先顺向校正，宽度短时变大不再把路程截成原地小步。进入交互行立即松手。
        distant=not exiting and mark.y>480 and width<112
        far=distant or (not exiting and width<94 and (slow or final and mark.y>378))
        adjust=far and not state.far_aimed and 82<abs(error)<=lane
        if abs(error)<=lane and not adjust:
            area=tuple(map(int,mark.bounds))
            stamp=duel.detail(frame,area)
            signs=turn_reference(frame)
            def aligned(f):
                # 首次实读任务、房号、礼物标志。原地临按先用新画面找回任务和礼物字形，
                # 随动或透视变化仅补缺项。不拿第一次 OCR 的框宽再算一道更窄的通行线。
                if epoch!=ctx.focus_epoch or not hotel_pointer.locked(ctx,f):
                    return False
                if not same_task(f,signs) and not same(f):
                    return False
                if interaction(f) or layout.offset(f,'交互') is not None:
                    if not exiting or not checkout.interaction_label(f) or gift_key(f):
                        return False
                height=mark.y
                spot=duel.locate(f,area,stamp,minimum=.77)
                if spot:
                    x,w=(spot[0]+spot[2])//2,spot[2]-spot[0]
                else:
                    l,t,r,b=area
                    fresh=find_mark(f,(l-24,t-17,r+24,b+17)) or waypoint(f)
                    if not fresh:
                        return False
                    x,w=int(fresh.x),int(fresh.bounds[2]-fresh.bounds[0])
                    height=fresh.y
                    # 视角跟随时礼物会放大上移，已在本房重新读到标记就按新位置算步长。
                    # 仅放宽走近礼物的旧框比较，不沿用到退房、F 交互或任何领取。
                    if not position.near(fresh.x,fresh.y,mark.x,mark.y) and (
                            exiting or not came_from_gift or abs(x-center)>lane or not gift_icon(f,fresh)):
                        return False
                # 这里只决定 W 的上限，不按交互键。越接近礼物或偏离越多，步长越短，
                # 持键中出现新的 F 行立即松开，开报价仍要独立核实原房和实际按钮。
                # x988、994 时文字宽 74、83，误差仅多几像素却反复收步。
                # 按远近和偏肩量连续缩短，贴着退房 F 或已经到箱前仍只走小步。
                deviation=abs(x-center)
                if not exiting and (w<94 or distant and height>480 and w<112):
                    straight=min(2.12,1.03+max(0,92-w)*.035)
                    if distant:
                        straight=max(straight,min(1.65,.72+max(0,height-470)*.008))
                    # 接近时路标仍宽 78，最后一段 1.35 秒滑过了 F。结合路标上升量缩步。
                    # 远处保留原步速。这里仅缩短前进，不能证明已到、已发交互或可领取。
                    if w>=70:
                        straight=min(straight,max(.40,.82+(height-365)*.020))
                    if far:
                        # 现成测距确认远标时适当延长。朝向偏差较大仍缩步，新 F 由持键看护立即收步。
                        if slow:
                            straight=max(straight,1.10)
                        return float(max(.38,straight-max(0,deviation-76)*.005))
                    # 连续两段长走后路标明显抬高。末段留出惯性，交互出现即松键。
                    if (came_from_gift and prev[3]>=1. and height<prev[2]
                            and abs(x-prev[1])<=width and prev[2]-height>16*prev[3]):
                        straight=min(straight,.82)
                    return float(max(.38,straight-max(0,deviation-64)*.017))
                # 末房标记由 340 抬至 304 后，原先再走 .30 秒会跑过交互点。
                # 同一目标已在近段快速抬升时沿用最后一步的短步幅，F 一出现就松键。
                approaching=(not exiting and came_from_gift and w>=94 and height<=320
                             and abs(x-prev[1])<=width and prev[2]-height>16*prev[3])
                if w>=124 or approaching:
                    return .18 if deviation>90 else .20
                if deviation>90:
                    return .30 if w>=94 else .57
                return .33 if w>=94 else .67 if w>=75 else 1.05 if w>=56 else 1.48
            actual=short_move(ctx,walk,aligned,'forward',2.12,pass_existing=exiting,detail=detail,arrived=gift_key)
            if actual==0:
                ctx.log('住宿激励交互已出现 · 无需再靠近')
                return True
            state.last_approach=(epoch,mark.x,mark.y,actual)
            state.far_aimed=False
            ctx.log(f'第{index}房 · 仅靠近礼物 · 标记横向 {int(mark.x)} 宽 {width} 高位 {int(mark.y)} 远段{int(far)} · 移动 {actual:.2f}秒')
            return True
        # x1196 首转 2169 后丢标，原地转 6000 连续略过。先用可回撤的小角，再按新帧校正。
        state.recovered=False
        # 近景礼盒横偏约110，原来先转348、370，再转1029。近处分段变换更慢，
        # 用当前礼盒实测宽度平滑放大首次修正，随后仍以本段实际位移校正。
        gain=4.2+min(2.3,max(0,width-80)*.09)
        if came_from_gift and not exiting and width<94 and abs(error)>82:
            # 上一段已见礼标向同一侧偏开。数次校向只有约五十像素，及早把标志转向正前。
            gain=max(gain,6.6)
        # 两段靠近各需多次微调。只沿同一原地连续实测的位移估算，不沿用移动前的视角。
        if state.turn_sample:
            prior,x,y,w,applied=state.turn_sample
            shift=x-mark.x
            if (prior==epoch and abs(shift)>=10 and shift*applied>0
                    and abs(y-mark.y)<=position.RADIUS and .70*w<=width<=1.35*w):
                # 一次短转只移动 46，换向后大幅放大会在 x726 与 x1076 之间摆动。
                # 同方向增益只按连续位移平滑调整，反向保持保守。不要把一次慢响应放大成下一段大转。
                measured=abs(applied/shift)
                if error*applied<0:
                    gain=max(1.65,min(gain,measured*.73))
                else:
                    gain=max(1.65,min(gain*1.28,.55*gain+.45*measured*.85))
        delta=max(-1610,min(1610,round(error*gain)))
        ctx.log(f'激励定向 · 礼物 {int(mark.x)},{int(mark.y)} 宽 {width} · 计划 {delta}')
    elif state.seek_return and not state.recovered:
        delta=state.seek_return
        state.recovered=True
        state.seek_return=0
        ctx.log('激励定向 · 转镜后未读到礼盒，回看一次原方向')
    else:
        searching=True
        delta=min(SWEEP,FULL_SWEEP-state.swept)
    anchor=turn_reference(frame)
    from modules.hotel.hotel_motion import label_ink,same_label
    original=label_ink(frame) if exiting else None
    def turnable(f):
        if epoch!=ctx.focus_epoch or not hotel_pointer.locked(ctx,f) or not combat_tool.clear(f):
            return False
        if not same_task(f,anchor) and not same(f):
            return False
        if moving_prompt(f):
            return bool(exiting and same_label(f,original))
        return True
    state.turns+=1
    state.last_approach=None
    # 每个受控转镜段已有新帧。找礼物时随段收镜，不另截屏或每 6000 单位停一次。
    moved=pan_standing(ctx,turnable,delta,reached=glimpse_gift if not mark and not state.recovered else None)
    if mark:
        if adjust and moved:
            state.far_aimed=True
        state.turn_sample=(epoch,mark.x,mark.y,width,moved)
        state.seek_return=-round(moved*.68)
    else:
        state.turn_sample=None
        if searching:
            state.swept+=abs(moved)
    if not moved:
        if not state.stalled:
            from modules.control import desktop
            rejected=getattr(ctx,'hotel_judgment_frame',None)
            incidents.signal(ctx,'motion',frame=rejected if rejected is not None else desktop._NO_CAPTURE,target_valid=False)
        state.stalled+=1
    else:
        state.stalled=0
    ctx.wait(.09)
    return True
