"""旅馆新局主控。选择侦探时才换位，协战和原主控互换，登记仍以游戏搭档预览为准。"""
from dataclasses import dataclass
import json
import cv2
import numpy as np
from modules.hotel import hotel_layout as layout,hotel_vision as vision,hotel_party as party
from modules.hotel.hotel_routes import DETECTIVE,DETECTIVES,requested_goal
from modules.hotel.hotel_actions import click_displayed,confirm,stable,repair_navigation
from modules.hotel.hotel_session import insist


@dataclass(frozen=True)
class Card:
    """候选身份和本帧位置分开。换位后即使卡片重新排列也只用当前的坐标。"""
    face:str
    x:int
    y:int
    marked:bool|None
    gravity:bool


# 实机选人列表的头像内区与底栏圆头像不是同一裁法。固定的是人像特征，不是所在列或等级。
HAIJI=('e0c8f0f0f0a023a0','e0c8f0f0f0b133a8','e0c8f0f0e0b032a8','e0c8f0f0f0b033a8')


@vision.frame_value
def cards(frame):
    """按本页首排的实测位移找四列可见头像。角标只区分重力候选，不能凭紫色直接认人。"""
    delta=layout.offset(frame,'首行') or layout.offset(frame,'列表栏')
    if delta is None:
        return ()
    found=[]
    # 首行卡角到头像中心的距离来自 1080p 游戏选角页；下排纵向间距交替为 165、166。
    for row in range(5):
        dy=round(165.5*row)
        for x in party.COLUMNS:
            px,py=x+delta[0],135+dy+delta[1]
            face=party.portrait(frame,(x-94,154+dy,x-14,229+dy),delta)
            if not face:
                continue
            badge=layout.crop(frame,(px-114,py-10,px-87,py+18))
            b,g,r=cv2.split(badge.astype('int16'))
            gravity=np.count_nonzero((b>102)&(b-g>38)&(r-g>14)&(b>r))>=12
            found.append(Card(face,px,py,party.minus_mark(frame,px,py),bool(gravity)))
    return tuple(found)


def locate(frame,face):
    """先按头像再看当前角标。不同卡都很像时取唯一最接近者，漏读交原步骤重新定位。"""
    choices=sorted(((int(c.face,16)^int(face,16)).bit_count(),i,c) for i,c in enumerate(cards(frame)))
    if choices and (len(choices)==1 or choices[0][0]<choices[1][0]) and party.same_face(face,choices[0][2].face):
        return choices[0][2]


def similarity(frame,card,x,y):
    """从已上阵头像中找底栏同一人。小头像有额外缩放和裁剪，局部对齐后比较，不按级别猜人。"""
    tile=layout.crop(frame,(card.x-117,card.y-10,card.x+6,card.y+111))
    icon=layout.crop(frame,(x-21,y-21,x+21,y+19))
    if not tile.size or not icon.size:
        return -1.
    tile=cv2.cvtColor(tile,cv2.COLOR_BGR2GRAY)
    icon=cv2.cvtColor(icon,cv2.COLOR_BGR2GRAY)
    return max(float(cv2.minMaxLoc(cv2.matchTemplate(
        cv2.resize(tile,(w,w),interpolation=cv2.INTER_AREA),icon,cv2.TM_CCOEFF_NORMED))[1])
        for w in range(62,124,6))


def members(frame,seats):
    """按各自最佳匹配关联已在队成员。不要求其余两名协战在当前可见范围内。"""
    free,_,(dx,dy)=seats
    selected=[card for card in cards(frame) if card.marked]
    result={}
    for slot,x in enumerate(party.LINE,1):
        if slot in free:
            continue
        scores=sorted(((similarity(frame,c,x+dx,894+dy),i,c) for i,c in enumerate(selected)),reverse=True)
        if scores and scores[0][0]>.46 and (len(scores)==1 or scores[0][0]>scores[1][0]+.055):
            result[slot]=scores[0][2]
    return {slot:c for slot,c in result.items() if list(result.values()).count(c)==1}


def plan(frame,seats,state):
    """可识别的侦探直接换位，否则沿用原有预览，从渡鸦如是说所在的协战槽回找。"""
    roster=members(frame,seats)
    slot=state.get('slot')
    options=cards(frame)
    matches=[c for c in options if any(party.same_face(c.face,key) for key in HAIJI)]
    if slot:
        hero=roster.get(slot)
    elif len(matches)==1 and slot is None:
        hero=matches[0]
        slot=next((k for k,v in roster.items() if v==hero),0)
        if hero.marked and not slot:
            # 满队能直接从正常预览核对主控及协战，不为一张小头像重复等待。
            return [] if not seats[0] else None
    elif slot==0 or 1 in seats[0]:
        # 不在队且卡面没有文字时可预选一个未上阵的重力角色，预览确认真实姓名后才准登记。
        candidates=[c for c in options if c.gravity and c.marked is False
                    and not any(party.same_face(c.face,t) for t in state['tried'])]
        if not candidates:
            return None
        hero=candidates[0]
        slot=0
    else:
        # 已有阵容先读正常预览，避免拿属性猜测谁在队。
        return []
    if not hero or hero.marked is not bool(slot):
        return None
    if slot==1:
        return []
    old=roster.get(1)
    if 1 not in seats[0] and not old:
        return None
    steps=[]
    if slot:
        steps.append(('drop',slot,hero.face))
    if old:
        steps.append(('drop',1,old.face))
    steps.append(('add',1,hero.face))
    if slot and old:
        steps.append(('add',slot,old.face))
    state['candidate']=hero.face
    return steps


def target(frame,saved):
    """每次只在原阵容、原目标仍成立时返回一个实测控件。卡片换行也不复用上次坐标。"""
    seats=party.team_slots(frame)
    if not seats or seats[0]!=tuple(saved['free']):
        return None
    kind,slot,face=saved['action']
    if kind=='focus':
        if slot not in seats[0] or seats[1]==(slot,):
            return None
        x=party.LINE[slot-1]
        box=layout.shifted((x-16,878,x+16,910),seats[2])
    else:
        card=locate(frame,face)
        if not card:
            return None
        x,y=card.x,card.y
        if kind=='drop' and card.marked and slot not in seats[0]:
            box=(x-10,y-10,x+11,y+11)
        elif kind=='add' and card.marked is False and slot in seats[0] and seats[1]==(slot,):
            box=(x-87,y+25,x-22,y+90)
        else:
            return None
    if box:
        return layout.Control('换位'+kind+str(slot),layout.center(box),box)


def checked(frame,saved):
    """同一笔换位只核空槽变化及该角色的在队标志，不再读名字、等级或整队技能。"""
    seats=party.team_slots(frame)
    if not seats:
        return None
    kind,slot,face=saved['action']
    free=set(saved['free'])
    if kind=='focus':
        return seats if set(seats[0])==free and seats[1]==(slot,) else None
    if kind=='back':
        return seats if not seats[0] else None
    if kind=='drop':
        free.add(slot)
    elif kind=='add':
        free.discard(slot)
    else:
        return None
    if set(seats[0])!=free:
        return None
    card=locate(frame,face)
    if card and card.marked is (kind=='add'):
        return seats
    return None


def requested(ctx):
    return getattr(ctx,'hotel_lead',None)==DETECTIVE and not ctx.journal.active


def back_button(frame):
    """预览读取到侦探位置后只返回选人页，不点登记。"""
    if party.pane(frame):
        return layout.button(frame,'选择角色',(41,40,323,90))


def redirect(ctx,frame,roster):
    """满队预览兼作未知头像的身份核对。侦探已在首位直接通过，不重新排阵。"""
    leader=roster[0].split(' ',1)[0]
    if not requested(ctx) or leader in DETECTIVES:
        return False
    state=ctx.hotel_rotation
    if state.get('candidate'):
        state['tried'].append(state.pop('candidate'))
    slot=next((i for i,name in enumerate(roster[1:],2) if name.split(' ',1)[0]=='渡鸦如是说'),0)
    state.update(slot=slot,steps=None)
    detail=dict(goal=requested_goal(ctx).label,team=state['team'],free=(),action=('back',slot,''))
    caption=('协战 '+str(slot)+' 是侦探' if slot else '侦探未在队')+' · 返回选人'
    click_displayed(ctx,'join_lead_back',back_button,caption,frame,
                    detail=json.dumps(detail,ensure_ascii=False,separators=(',',':')))
    return True


def arrange(ctx,frame):
    """新选档才创建一次换位方案。登记之后或默认沿用时不取头像、不改队。"""
    j=ctx.journal
    pending=j.pending or ''
    if pending=='team':
        seats=party.team_slots(frame)
        if not seats:
            return None
        confirm(ctx,'team','已打开阵容 · 原在队 '+str(4-len(seats[0])))
        ctx.hotel_assigned={}
        ctx.hotel_trial_lead=None
        ctx.hotel_rotation=dict(team=j._receipts['team']['n'],steps=None,tried=[])
    state=getattr(ctx,'hotel_rotation',None)
    team=j._receipts.get('team')
    insist(team and team['n']>j.loaded and state and team['n']==state['team'],'重新定位本轮侦探阵容')
    if pending.startswith('join_lead_'):
        source=j.origin(pending,current=False)
        insist(source and party.join_goal(j)==requested_goal(ctx),'侦探换位与选档不一致')
        saved=json.loads(source['result'])
        done=checked(frame,saved)
        if not done:
            done=stable(ctx,lambda f:checked(f,saved),seconds=2.1,frames=1)
            # 原画面明确没变才走公共补点，同一动作最多一次。变化不清交给公共纠错。
            if not done and repair_navigation(ctx):
                return True
        insist(done,'侦探换位待核 · '+pending+' · 原卡角标与底栏尚未同步')
        kind,slot,face=saved['action']
        confirm(ctx,pending,'阵容已更新 · 空位 '+str(done[0]))
        if kind in ('drop','add'):
            ctx.hotel_assigned.pop(slot,None)
            if slot==1:
                ctx.hotel_trial_lead=None
            if state['steps'] and state['steps'][0]==(kind,slot,face):
                state['steps'].pop(0)
        if frame is not vision.current_frame(ctx):
            return True
    elif pending and pending!='team':
        return False
    seats=party.team_slots(frame)
    if not seats:
        return None
    if state['steps'] is None:
        steps=plan(frame,seats,state)
        if steps is None:
            return None
        state['steps']=steps
        ctx.log('新局主控 · '+('侦探换位，保留其余协战' if steps else '沿用现有位置查询搭档预览'))
    if not state['steps']:
        return False
    kind,slot,face=state['steps'][0]
    if kind=='add' and slot in seats[0] and seats[1]!=(slot,):
        kind='focus'
    saved=dict(goal=requested_goal(ctx).label,team=state['team'],free=seats[0],action=(kind,slot,face))
    title={'drop':'暂时移出','add':'加入','focus':'定位空位'}[kind]
    click_displayed(ctx,f'join_lead_{kind}_{slot}',lambda f:target(f,saved),
                    f'侦探主控 · {title}第{slot}位',frame,
                    detail=json.dumps(saved,ensure_ascii=False,separators=(',',':')))
    return True
