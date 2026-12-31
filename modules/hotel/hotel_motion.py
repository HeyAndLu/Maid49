"""独立旅馆连续巡路。只用当前房号、任务笔画、交互提示和已读门牌，不保存场景外观。"""
from modules.hotel import hotel_layout as layout
from modules.control.vision import position
from modules.hotel import hotel_pointer
import time
import cv2
import numpy as np
from modules.control import desktop
from modules.hotel import hotel_vision as vision
from modules.combat import combat_tool
from modules.control import screen_guard
from modules.hotel.hotel_actions import Action,validate,submission,retry_unsent,held_move
from modules.hotel.hotel_session import insist,report

# 同区域抗锯齿只补偿一像素，初次锁门时预先生成模板轮廓，后续只计算当前候选。
_PAD=np.ones((3,3),np.uint8)
_PAD.setflags(write=False)

def _light(box):
    """筛取中性白字，排除带色灯光。"""
    low=box.min(2)
    mask=(low>175)&((box.max(2)-low)<38)
    mask.setflags(write=False)
    return mask


@vision.frame_value
def task_strokes(frame):
    """同房不可能换关的接近段只取已核任务行，不寻找进度。"""
    return _light(layout.crop(frame,(80,296,300,317),'任务'))


@vision.frame_value
def strokes(frame):
    """取本次房号与任务所在的字芯，不带入地板、灯光、墙面颜色和房号以外的场景。"""
    # 补给商店上方的反光数次撑大原掩码。1080p 的固定白字近中性，不再采样不变的等级行。
    return _light(layout.crop(frame,(51,151,132,184),'房号')),task_strokes(frame)


def nudged(frame,anchor,*,located=None):
    """在扩展区独立定位两行已读字芯。只返回房号偏移和各行分数，不作为点击授权。"""
    # 同一任务的计数和目标分别核对，本帧分别取回各行笔画。
    # 两个区域独立寻找模板，不能把旧的共同 14×9 抖动限制当作搜索半径。
    rows=((51,151,132,184),(80,296,300,317))
    values=[]
    shifts=[]
    for box,source in zip(rows[-len(anchor):],anchor):
        l,t,r,b=position.expand(box)
        pixels=frame[t:b,l:r]
        blue,green,red=cv2.split(pixels)
        low=cv2.min(cv2.min(blue,green),red)
        high=cv2.max(cv2.max(blue,green),red)
        target=cv2.bitwise_and(cv2.compare(low,175,cv2.CMP_GT),cv2.compare(high-low,38,cv2.CMP_LT))
        x,y,u,v=box
        hit=position.find_template(target,(x-l,y-t,u-l,v-t),source.astype('uint8')*255,
                                   min_score=.70,gap=.04)
        if not hit:
            return None
        dx,dy=int(hit[0]+l-(x+u)//2),int(hit[1]+t-(y+v)//2)
        if not position.near(dx,dy,0,0):
            return None
        if located is not None:
            # 保留命中位置的真实笔画。不能用已移位的参考框再扩大一次搜索。
            a,c=x+dx-l,y+dy-t
            located.append(target[c:c+v-y,a:a+u-x]>0)
        shifts.append((dx,dy))
        values.append(hit[2])
    return *shifts[0],tuple(values)

def moving_task(frame,anchor):
    """只比当前任务。起步前取自真实任务，失去同门、任务或交互发生变化须另行判断。"""
    if anchor is None or anchor.sum()<33:
        return False
    match=nudged(frame,(anchor,))
    return bool(match and match[2][0]>=.76)


def task_fragments(frame,anchor):
    """灯光穿过选门文字。原行分三段，取同一位移下较清楚的两段，不读第二遍房号。"""
    if anchor is None or anchor.shape!=(21,220):
        return False
    l,t,r,b=position.expand((80,296,300,317))
    patch=_light(frame[t:b,l:r]).astype('uint8')
    scores=[]
    for a,z in ((0,73),(73,147),(147,220)):
        src=anchor[:,a:z].astype('uint8')
        if src.sum()<24:
            continue
        # 左右分别裁掉其他两段宽度，三个结果的每个下标都表示同一平移量。
        values=cv2.matchTemplate(patch[:,a:patch.shape[1]-220+z],src,cv2.TM_CCOEFF_NORMED)
        scores.append(values>=.74)
    return len(scores)>=2 and bool((np.sum(scores,axis=0)>=2).any())


def moving_hud(frame,anchor,shifts=None):
    """持键中只找静止时已确认的两行字形。弱吻合不能用慢读延长短移。"""
    if any(mask.sum()<33 for mask in anchor):
        return False
    hit=nudged(frame,anchor)
    if not hit:
        return False
    if shifts is not None and len(shifts)<3:
        shifts.append(hit)
    value,task=hit[2]
    return value>=.88 and task>=.76

def fraction_matches(frame,dx,dy,room):
    """只在任务对齐后复读发生微移的分数。房号与总房数都必须精确一致。"""
    index,total=room
    # 字芯已完整命中。旧框比字芯多出的上、左留白出界，不影响实测分数的完整性。
    if not position.near(dx,dy,0,0):
        return False
    from modules.hotel.hotel_room import progress
    return progress(frame)==(index,total)

def same_hud(frame,anchor,*,shifts=None,room=None,stationary=False):
    """原地转镜时按各行已核字芯分别定位，漏读再由原任务复查，不复用旧画面。"""
    # 门名与进度贴在一起。先跑两行同帧形状匹配，不能每个转镜小段都用整组文字定位。
    if any(mask.sum()<33 for mask in anchor):
        return False
    hit=nudged(frame,anchor)
    if not hit:
        return False
    dx,dy,(value,task)=hit
    if shifts is not None and len(shifts)<3:
        shifts.append(hit)
    if value>=.88 and task>=.76:
        return True
    # 只有房号字芯略变且任务行完整时，才在新图中重新读分子和分母。
    return bool(room and .76<=value<.88 and task>=.95 and
                position.near(dx,dy,0,0) and fraction_matches(frame,dx,dy,room))

def icon(frame,x,y,h):
    """取门牌中心的白色图标轮廓并缩放到统一大小。角标随距离缩放，不依赖门框颜色。"""
    side=h//2
    if min(y-side,x-side)<0 or h<13 or x+side>1920 or y+side>1080:
        return None
    white=(frame[y-side:y+side,x-side:x+side].min(2)>162).astype('uint8')*255
    return cv2.resize(white,(32,32),interpolation=cv2.INTER_AREA)>92

def icon_reference(frame,x,y,size):
    """建立当前路线独占的小图标和膨胀轮廓，返回参考笔画数，避免逐帧重复统计模板。"""
    mask=icon(frame,x,y,size)
    if mask is None or not mask.any():
        return None
    expanded=cv2.dilate(mask.astype('uint8'),_PAD)>0
    return mask,expanded,int(mask.sum())

def marker_y(door):
    """还原实际图标中心。门牌字心会随图标高度改变，不能拿它作为跨帧原点。"""
    return door.y-round(door.size*1.1)


def same_marker(first,second):
    """门牌字心在图标下方约 1.1 倍标高。比较同名图标本身，缩放造成的文字移动不重复计入。"""
    return bool(first and second and first.name==second.name and
        position.near(first.x,marker_y(first),second.x,marker_y(second)))


def _door_shapes(frame,door):
    """同帧同一扇门只截取一次轮廓，近景模板可以复用，不跨帧或跨门缓存。"""
    from modules.hotel.hotel_doors import candidates
    # 取图时留足轮廓，允许各轴到达端点。归属仍按实测图标中心判断，不用门名推算距离。
    x=door.x
    y=door.y-round(door.size*1.1)
    area=position.expand((x-49,y-49,x+49,y+49))
    if door.name=='退房离店':
        from modules.hotel.hotel_exit_route import arrows
        candidates=arrows
    for u,v,h in candidates(frame,area):
        if not position.near(u,v,x,y) or not .70*door.size<=h<=1.38*door.size:
            continue
        shape=icon(frame,u,v,h)
        if shape is not None:
            count=int(shape.sum())
            if count:
                yield u,v,h,shape,count


def nearby(frame,door,template,*,shapes=None):
    """只允许一个同轮廓标志。两个命中时不拿打分更高的相邻门替代。"""
    from modules.hotel.hotel_doors import Door
    fixed,enlarged,pixels=template
    if shapes is None:
        shapes=_door_shapes(frame,door)
    found=None
    for u,v,h,shape,count in shapes:
        # 图标缩放时细线错开一像素。先核原图交并，再允许各方向各一像素的双向匹配。
        common=int((shape&fixed).sum())
        if common<.50*max(pixels,count):
            if (enlarged&shape).sum()<.68*count:
                continue
            grow=cv2.dilate(shape.astype('uint8'),_PAD)>0
            if (grow&fixed).sum()<.68*pixels:
                continue
        # 原逻辑也要求恰好一个命中。遇到第二个就能判定歧义，无需继续排序算分。
        if found is not None:
            return None
        found=Door(door.name,u,v+round(1.1*h),h)
    return found




def _row_ink(frame,x,y):
    """依据实测 F 找右侧文字。行首相距 85–136，容纳两字短服务，不强求长行右半也亮。"""
    strip=frame[y-24:y+25,x+80:x+222]
    b,g,r=cv2.split(strip)
    low=cv2.min(b,cv2.min(g,r))
    high=cv2.max(b,cv2.max(g,r))
    white=((low>153)&(cv2.subtract(high,low)<47)).astype('uint8')
    # 同一行至少两字的横向笔画，而非一条亮线、实心块或整片背景。
    bands=cv2.morphologyEx(white,cv2.MORPH_CLOSE,np.ones((5,9),np.uint8))
    for left,top,w,h,_ in cv2.connectedComponentsWithStats(bands)[2][1:].tolist():
        if not (5<=left<=56 and 10<=h<=42 and w>=max(20,h) and top<=27 and top+h>=21):
            continue
        row=white[top:top+h,left:left+w]
        if (row.sum()>=42 and .04<row.mean()<.68 and
                (row.sum(0)>=2).sum()>=max(12,w*.26) and
                (row.sum(1)>=3).sum()>=h*.42 and row[:,:w//2].any() and row[:,w//2:].any()):
            return True
    return False


@vision.frame_value
def prompt_keys(frame):
    """行走时以完整 F 和同行字迹停步。正式按键由交互行独立核实。"""
    return tuple((x,y) for x,y in position.f_glyphs(frame) if _row_ink(frame,x,y))


@vision.frame_value
def interaction(frame):
    """静止帧先看完整图形，淡入漏笔时再核实同一行的 F 和交互词，不能用独立两块背景拼接。"""
    if moving_prompt(frame):
        return True
    import re
    panel=layout.expanded(frame,((891,530,1354,602),))
    keys=[(int(a.x),int(a.y)) for a in panel.labels if a.bounds and layout.word(a.text)=='F'
          and a.confidence>=.38 and position.inside(a.x,a.y,position.INTERACTION_KEY)
          and position.cap_background(frame[int(a.y)-10:int(a.y)+11,int(a.x)-10:int(a.x)+11])]
    return any(a.bounds and vision.page_score(a.confidence)
               and re.fullmatch(layout.SPECS['交互名'][4]+'|住宿激励',layout.word(a.text))
               and any(position.linked_key(k,a.bounds) for k in keys) for a in panel.labels)

@vision.frame_value
def label_ink(frame):
    """记录已在静止时辨清的 F 一行字芯，行走中仅比对原提示，不读取长文字。"""
    # 已显示且唯一的 F 自带同行文字笔画。实测行首缺失时以本帧键帽为锚，不能把缺锚点
    # 返回的零矩阵当成“没有字”。这里只形成走路时的对照样本，不授予交互键或购买许可。
    box=(1054,549,1248,582)
    ink=layout.crop(frame,box,'交互名',required=True).min(2)>153
    if ink.sum()<42:
        caps=prompt_keys(frame)
        if len(caps)==1:
            x,y=caps[0]
            patch=layout.shifted(box,(x-945,y-564))
            if patch:
                ink=layout.crop(frame,patch).min(2)>153
    ink.setflags(write=False)
    return ink

@vision.frame_value
def moving_prompt(frame):
    """持键仅做本帧图形核实，不用通用寻奖的疑似键帽直接判定旅馆交互。"""
    return bool(prompt_keys(frame))

def same_label(frame,previous,*,passed_gift=False):
    """只路过原非目标服务的同一行，笔画变动或并列候选都先松手。"""
    caps=prompt_keys(frame)
    if len(caps)!=1 or previous is None or previous.sum()<42:
        return False
    box=(1054,549,1248,582)
    x,y,r,b=box
    l,t,u,v=position.expand(box)
    ink=cv2.inRange(frame[t:v,l:u],(154,154,154),(255,255,255))
    hit=position.find_template(ink,(x-l,y-t,r-l,b-t),previous.astype('uint8')*255,
                               min_score=.61 if passed_gift else .79,gap=.05)
    if not hit:
        return False
    i=hit[0]-previous.shape[1]//2
    j=hit[1]-previous.shape[0]//2
    # 模板左沿 1054 比文字参考左沿 1055 早一像素。只比较本帧实测的行首与键帽。
    cx,cy=caps[0]
    if not (85<=l+i+1-cx<=136 and t+j<=cy<t+j+previous.shape[0]):
        return False
    now=ink[j:j+previous.shape[0],i:i+previous.shape[1]]>0
    # 同房已关闭过的奖励行只决定能否继续走路，淡入时用同行笔画重合度，绝不据此交互。
    common=(previous&now).sum() if now.shape==previous.shape else 0
    return bool(common>(.60 if passed_gift else .85)*max(previous.sum(),now.sum(),1))

def short_move(ctx,name,ready,key,limit,*,pass_existing=False,detail='',has_key=interaction,arrived=None):
    """返回实走秒数。临按已出现本目标交互则返回 0，不发移动、不写步行回执。"""
    return retry_unsent(ctx,name,lambda:_short_move(ctx,name,ready,key,limit,pass_existing,detail,has_key,arrived))

def _short_move(ctx,name,ready,key,limit,pass_existing,detail,has_key,arrived):
    """每次从新帧锁定目标房间和交互。持键只比较字芯，任务或交互变化立即结束本段。"""
    j=ctx.journal
    # 上限沿用短距沙漏的 2.5 秒，最短为原服务点 40 毫秒。只托管一个方向，不能用于 F 或疾跑。
    insist(j.active and not j.pending and ctx.hotel_window_ok() and key in ('forward','backward','left','right')
           and .04<=limit<=2.5,'当前目标不能短移')
    epoch=ctx.focus_epoch
    anchor=label=None
    duration=limit
    toward_gift=name.startswith('walk_') and name.endswith('_住宿激励')
    local_step=toward_gift or name=='event_step' or name.startswith(('hourglass_','recover_glass_','zone_'))
    def eligible(frame):
        """临按复核同一目标。可用本帧实测距离缩短原步长，绝不延长或在按住后增加动作。"""
        nonlocal anchor,label,duration
        if ctx.focus_epoch!=epoch or not hotel_pointer.locked(ctx,frame) or not combat_tool.clear(frame):
            return False
        target=ready(frame)
        if not target:
            return False
        # 一般检查返回布尔值，沙漏和事件标志可返回按当前大小计算的秒数上限。
        if type(target) is float:
            if not .04<=target<=2.5:
                return False
            duration=min(limit,target)
        # 事件入口会排除暗色伪键帽。其他目标仍使用原始交互标志。
        label=label_ink(frame) if has_key(frame) else None
        if label is not None and (not pass_existing or label.sum()<42):
            return False
        anchor=task_strokes(frame) if local_step else strokes(frame)
        return True
    action=Action(name,eligible,None,desktop.KEYS[key])
    previous=ctx.phase
    ctx.hotel_action=action
    ctx.phase=action.phase
    try:
        ctx.hotel_last_frame=ctx._fresh_frame()
        if arrived and epoch==ctx.focus_epoch and arrived(ctx.hotel_last_frame):
            return 0.
        validate(ctx,ctx.hotel_last_frame)
        with submission(ctx,name,detail):
            with held_move(ctx,key):
                start=time.monotonic()
                deadline=start+duration
                while True:
                    ctx.check()
                    left=deadline-time.monotonic()
                    if left<=0 or ctx.focus_epoch!=epoch or not ctx._watch.held.active:
                        break
                    if left<=.035:
                        ctx.wait(left)
                        break
                    fresh=ctx.diagnostic_frame()
                    if deadline-time.monotonic()<=.025 or ctx.focus_epoch!=epoch or not ctx._watch.held.active:
                        break
                    # 礼盒旁短暂浮出的 F 比文字先亮。看见新键帽就收步，停稳后另核交互名，不凭键帽按 F。
                    # 同一帧只判一次交互。裸键帽容易命中远处礼物和门标，淡入时也须有同行字迹。
                    if moving_prompt(fresh) or ((toward_gift or name=='event_step') and label is None and
                            any(_row_ink(fresh,x,y) for x,y in position.interaction_caps(fresh))):
                        if not same_label(fresh,label):
                            break
                    else:
                        label=None
                    if deadline-time.monotonic()<=.020:
                        break
                    if not hotel_pointer.locked(ctx,fresh,quick=True) or not hotel_pointer.moving_clear(fresh):
                        ctx._watch.note_block('motion',fresh,attempt=1)
                        break
                    if deadline-time.monotonic()<=.015:
                        break
                    if not (moving_task(fresh,anchor) if local_step else moving_hud(fresh,anchor)):
                        ctx._watch.note_block('read',fresh,attempt=1)
                        break
                    ctx.wait(min(.02,max(0.,deadline-time.monotonic())))
            elapsed=time.monotonic()-start
        ctx._watch.flush_scene()
        return elapsed
    except Exception as error:
        report(ctx,error)
        raise
    finally:
        ctx.hotel_action=None
        ctx.phase=previous
        ctx._watch.discard()

def pan_amount(x,target):
    """将当前门牌的水平偏差换算成受控转镜量。远离画面中心时减小倍率，避免过冲。"""
    # 按转向前后门牌变化分组。距 x900 小于 250、250~450、更远三档中位数分别为
    # 13.28、12.39、9.80 计数/像素。选择略保守的初值，分段后仍按实测变化重新计算。
    distance=abs(x-900)
    gain=12.6 if distance<=250 else 11.9 if distance<=450 else 9.8
    return max(-5500,min(5500,round((x-target)*gain)))

def pan_standing(ctx,allowed,delta,*,reached=None):
    """只为原地水平转向建立一次看护动作，返回本次已提交计数。每次归还原阶段并注销凭据。"""
    from modules.hotel.hotel_camera import SWEEP
    insist(0<abs(delta)<=SWEEP and ctx.hotel_window_ok(),'转向幅度或窗口异常')
    before,phase=ctx.hotel_action,ctx.phase
    insist(before is None and ctx.journal.active and not ctx.journal.pending,'其他任务仍有动作')
    ctx.hotel_sent=False
    ctx.hotel_turn_epoch=ctx.focus_epoch
    ctx.hotel_action=Action('door_view',allowed,None,-1)
    ctx.phase=ctx.hotel_action.phase
    start=time.monotonic()
    try:
        moved,reason=ctx.hotel_pan(delta,reached=reached)
        ctx.log(f'原地水平转向 计划{delta} 已发{moved} 用时{time.monotonic()-start:.2f}秒 {reason}')
        return moved
    except Exception as error:
        report(ctx,error)
        raise
    finally:
        ctx.hotel_action=before
        ctx.phase=phase
        ctx.hotel_turn_at=0.
        ctx._watch.discard()

def turn_chunk(ctx,allowed,delta):
    """单个受保护的水平转镜。途中没有新的按键许可，退出一律恢复先前阶段且撤销转镜凭据。"""
    insist(0<abs(delta)<=1600 and ctx.hotel_window_ok(),'本段转镜边界异常')
    before,phase=ctx.hotel_action,ctx.phase
    ctx.hotel_turn_at=time.monotonic()
    ctx.hotel_turn_epoch=ctx.focus_epoch
    ctx.hotel_action=Action('door_view',allowed,None,-1)
    ctx.phase=ctx.hotel_action.phase
    segments=ctx.camera_segments
    try:
        ctx.hotel_last_frame=ctx._fresh_frame()
        validate(ctx,ctx.hotel_last_frame)
        ctx.turn(delta)
        return True
    except screen_guard.SeekChanged as error:
        moved=ctx.camera_segments!=segments
        report(ctx,error,code='wrong_view' if moved else 'motion')
        if ctx.stop.is_set() or ctx._committing or ctx._watch.held.channel_failed or ctx._watch.release_error is not None:
            raise
        # 本段余量作废，实际转过的角度用新帧重新估计。
        return False
    except Exception as error:
        report(ctx,error)
        raise
    finally:
        ctx.hotel_action=before
        ctx.phase=phase
        ctx.hotel_turn_at=0.

def floor_flow(previous,frame):
    """观察近处地面纹理是否随跑动向画面下方流动。无纹理返回未知，不能代替门标或按键授权。"""
    # 方格地面、浅色地砖位于角色右侧至画面中下部。只在已持有同门凭据时采样。
    x,y,r,b=position.expand((820,562,1460,875))
    gray=cv2.cvtColor(cv2.resize(frame[y:b,x:r],(252,114),interpolation=cv2.INTER_AREA),cv2.COLOR_BGR2GRAY)
    if previous is None:
        return gray,False
    points=cv2.goodFeaturesToTrack(previous,54,.018,7,blockSize=5)
    if points is None or len(points)<6:
        return gray,False
    moved,ok,errors=cv2.calcOpticalFlowPyrLK(previous,gray,points,None,winSize=(15,15),maxLevel=2,
                                           criteria=(cv2.TERM_CRITERIA_COUNT|cv2.TERM_CRITERIA_EPS,12,.04))
    if moved is None or ok is None or errors is None:
        return gray,False
    delta=(moved-points).reshape(-1,2)
    valid=(ok.reshape(-1)!=0)&(errors.reshape(-1)<20)&np.isfinite(delta).all(axis=1)
    # 只有宽区域的多个地面特征一致朝下才承认运动，单盏闪灯、横转和人物摆动无效。
    moving=valid&(delta[:,1]>.7)&(delta[:,1]<39)&(abs(delta[:,0])<=1.9*delta[:,1]+2)
    return gray,bool(moving.sum()>=max(5,valid.sum()*.40) and np.ptp(points[moving,0,0])>=42)


def past_reward(ctx,index):
    """回执与当前窗口、本局和房间一致时才沿用原字形，只供移动通过。"""
    past=getattr(ctx,'hotel_past_gift',None)
    return past[3] if past and past[:3]==(ctx.focus_epoch,ctx.journal.begin,index) else None


def blocking_prompt(frame,past=None):
    """已办结的奖励行只让路。出现其他交互，立即交还判页。"""
    return interaction(frame) and not (past is not None and same_label(frame,past,passed_gift=True))


def supplied_label(ctx,index,target,frame):
    """仅供本房已离店后路过。依据同一行的 F 和名称，不授权交互、下单或领取。"""
    if (target in ('商店服务','恢复生命值','退房离店') or
            getattr(ctx,'hotel_supplied',None)!=(ctx.journal.rounds,index)):
        return None
    from modules.hotel.hotel_shop import pass_counter
    if pass_counter(frame):
        return '购买'
    if layout.interaction_label(frame,'恢复生命值',passage=True):
        return '恢复生命值'
    return None


def exit_blocked(ctx,index,target,frame):
    """向同门短移与持续前进共用已办结服务。未知交互或新提示仍由原页处理。"""
    if not blocking_prompt(frame,past_reward(ctx,index)):
        return False
    return not supplied_label(ctx,index,target,frame)


class Route:
    """已完成双帧读字的门牌，单次按住前进期间只跟随该门牌，随时响应失焦和急停。"""
    def __init__(self,ctx,index,door):
        """输入独立控制器、原房号和唯一目标。每次行走独立建模，画面只存在内存中。"""
        self.ctx,self.index,self.door=ctx,index,door
        self.start_door=door
        self.epoch=ctx.focus_epoch
        self.anchor=self.template=self.initial=None
        self.place=None
        self.number=None
        self.passing_label=None
        self.past_gift=past_reward(ctx,index) if door.name not in ('商店服务','恢复生命值') else None
        self.logged_past_gift=False
        self.flow_seen=0
        self.adjustments=0
        self.crossing_frames=0
        self.last_adjust=-10.
        self.offset_stops=self.frames=self.refreshed=0
        # 本段只用起步前双帧核实的门牌。普通图标匹配失败时，另有两次小范围图文复认机会。
        self.stamp=getattr(door,'stamp',None)
        self.rechecks=self.recovered=0
        self.motion_x=self.motion_y=0.
        self.predicted_hits=self.last_correction=0
        self.scale_icon=None
        self.scale_size=self.scale_hits=self.scale_updates=0
        self.title_hits=0
        self.sword_hits=0
        self.sword=None
        self.pass_window=self.close_start=False
        self.shifts=[]
        self.elapsed=0.
        # 只在内存保留本段峰值，松键后随原日志一次写入，避免每帧重新识图或写盘。
        self.capture_peak=self.icon_peak=self.steer_peak=0.
        self.reason='本段时限'
        self.sprint=0.
        self.sprint_sent=self.sprint_skipped=False

    def clear_path(self,frame,*,moving=False):
        """导航中只在有明确服务目标或已处理该房服务时路过无关提示，实际交互另行验证。"""
        if not (moving_prompt(frame) if (moving or self.ctx._watch.held.active) else interaction(frame)):
            self.passing_label=None
            return True
        ctx=self.ctx
        if (desktop.KEYS['forward']!=ord('W') or ctx._watch.busy(desktop.KEYS['interact'])
                or not ctx.hotel_action):
            return False
        # 已在本段确认的非目标交互只影响走路。沿用已读标题的同一笔画，任何新文字须重新识别。
        if self.past_gift is not None and same_label(frame,self.past_gift,passed_gift=True):
            self.passing_label=self.past_gift
            if not self.logged_past_gift:
                ctx.log(f'第{self.index}房 · 原奖励行仍亮，继续走向{self.door.name}，不发 F')
                self.logged_past_gift=True
            return True
        if self.passing_label is not self.past_gift and same_label(frame,self.passing_label):
            return True
        # 无可复用的非目标行时先松 W 和 Shift。新交互绝不在持键里做昂贵文字识别。
        if moving or ctx._watch.held.active:
            return False
        area=label_ink(frame)
        # 战斗门前显示 F 领取奖励。选门任务与实测门牌已经绑定，
        # 静止时识别这一行后只能按原方向经过。不能由此取得交互或实际领取许可。
        if not self.can_pass():
            from modules.hotel.hotel_doors import FIGHTS,SERVICES,EVENTS
            if (self.door.name not in FIGHTS+SERVICES+EVENTS or area.sum()<42
                    or not layout.interaction_label(frame,'领取奖励',passage=True)):
                return False
            self.passing_label=area
            ctx.log(f'第{self.index}房 · 仅步行经过 F 领取奖励 · 目标 {self.door.name} · 不领')
            return True
        # 柜台与门同框。已办完的本房服务只需要辨清那一行，不能再让宽框把背景
        # 一并读成别的字。这里仅允许向门走，不能据此靠近新服务、发 F 或确认订单。
        from modules.hotel.hotel_shop import counter_prompt
        if area.sum()>=42:
            label=supplied_label(ctx,self.index,self.door.name,frame)
            if label:
                self.passing_label=area
                ctx.log('经过已办结的 F '+label+' · 仅步行去 '+self.door.name)
                return True
        if area.sum()<42:
            return False
        # 同一条无价交互在原位置四周重定位。不同服务、另一行的 F 或带价文字不借用。
        text='购买' if counter_prompt(frame) else '恢复生命值'
        if layout.interaction_row(frame,text) is None:
            return False
        if (text=='购买' and self.door.name=='商店服务') or (text=='恢复生命值' and self.door.name=='恢复生命值'):
            return False
        self.passing_label=area
        ctx.log('经过已识别的 F '+text+' · 当前目标 '+self.door.name)
        return True

    def can_pass(self):
        """正在追服务点或本局本房已完成补给，才可路过服务提示，绝不代按 F。"""
        return (self.door.name in ('商店服务','恢复生命值') or
                getattr(self.ctx,'hotel_supplied',None)==(self.ctx.journal.rounds,self.index))

    def controlled(self,frame,*,moving=False):
        """移动过程中每张新图只核一次焦点、原锁鼠及操控状态。输入看护自行用新帧复核。"""
        return (self.ctx.focus_epoch==self.epoch and not self.ctx.focus_pending.is_set()
                and hotel_pointer.locked(self.ctx,frame,quick=moving or self.ctx._watch.held.active)
                and hotel_pointer.moving_clear(frame))

    def live(self,frame):
        """按键或微调之前须在同房、同目标，未知交互不可绕过。"""
        return bool(self.controlled(frame,moving=True) and self.clear_path(frame,moving=True)
                    and moving_task(frame,self.anchor[1]))

    def rejected(self,why):
        """记录本次未发前进的首个失败条件。复读须重新认门，不保留旧视角的图标和交互字芯。"""
        if getattr(self,'blocked',None)!=why:
            self.ctx.log(f'第{self.index}房 {self.door.name} 起步复核未过 · {why}')
        self.blocked=why
        self.template=self.passing_label=None
        return False

    def ready(self,frame):
        """首次定位门牌，末房复用同帧退房登记。输入看护的新图再比对轮廓及实际交互。"""
        from modules.hotel.hotel_doors import aligned
        if self.epoch!=self.ctx.focus_epoch:
            return False
        if self.ctx._watch.held.active:
            # 若输入看护在 W 已发后再进原动作，只检查本帧快速证据。
            return bool(self.template and self.anchor and self.live(frame)
                        and nearby(frame,self.door,self.template))
        place=None
        if self.door.name=='退房离店':
            from modules.hotel.hotel_checkout import registered_exit
            place=registered_exit(self.ctx,frame)
            if not place or place[2]!=self.index or self.place is not None and place!=self.place:
                return self.rejected('末房退房指引与登记未对应')
            # 退房键或新交互都要停步，已办结的同一礼盒不拦原路。
            if blocking_prompt(frame,self.past_gift):
                return self.rejected('末房交互已亮')
        checked=None
        if self.template is None:
            if self.door.name=='退房离店':
                from modules.hotel.hotel_exit_route import visible
                fresh=visible(frame,self.door)  # 前面已核交互，后面同帧跟随只比原字芯
            else:
                fresh=checked=aligned(frame,self.index,self.door,position.RADIUS)
            if not fresh:
                return self.rejected('末房门牌已变' if place else '原门牌或选门指引未对齐')
            # 复认后从本帧实际位置提取小图。旧门牌坐标不能用于本段前进。
            self.door=fresh
            if getattr(fresh,'stamp',None) is not None:
                self.stamp=fresh.stamp
            # 与同一帧已对准的标志绑定进度。严重遮挡时仍可使用原来的严格笔画比对。
            from modules.hotel.hotel_room import location
            here=place or location(frame)
            if not here or here[2]!=self.index:
                return self.rejected('同房位置待确认')
            self.number=here[2:]
            self.place=here
            self.initial=self.anchor=strokes(frame)
            d=self.door
            self.template=icon_reference(frame,d.x,d.y-round(1.1*d.size),d.size)
            from modules.hotel.hotel_doors import FIGHTS
            if d.name in FIGHTS:
                a=marker_y(d)-d.size//2
                b=d.x-d.size//2
                if min(a,b)>=0:
                    red=self.red_strokes(frame[a:a+d.size,b:b+d.size])
                    if red.shape==(d.size,d.size) and np.count_nonzero(red)>.045*red.size:
                        self.sword=red
        if self.template is None:
            return self.rejected('标志轮廓')
        if not self.controlled(frame):
            return self.rejected('操控状态')
        if not self.clear_path(frame):
            return self.rejected('附近交互行')
        # 起步原帧已由 aligned 或 registered_exit 核实。重复比对自己的笔画只会拦截被遮挡的已读房号。
        # 后续临按仍由下方 aligned 或上方 registered_exit 复核，持键后才使用图形跟踪。
        found=nearby(frame,self.door,self.template)
        # nearby 已用实测图标中心核过位移，字号变化会改变门名相对图标的高度，不能对合成行心再卡一次。
        if not found:
            return self.rejected('同一标志追踪')
        # 同名唯一的图标与实测门名共用全局横纵容差。距离改变会改变标题相对图标的高度，
        # 不再用半个图标将宽幅搜到的同一候选二次裁掉。邻近同名候选已由 nearby 和 aligned 排歧。
        if self.door.name!='退房离店':
            from modules.hotel.hotel_doors import compatible_size
            checked=checked or aligned(frame,self.index,self.door,position.RADIUS)
            if not same_marker(checked,found) or not compatible_size(checked.size,found.size):
                return self.rejected('临按门牌与追踪候选不一致')
            found=checked
        self.door=found
        from modules.hotel.hotel_doors import aim
        if found.name=='退房离店':
            from modules.hotel.hotel_exit_route import alignment
            maximum=alignment(found)
        elif found.name in ('商店服务','恢复生命值'):
            maximum=149 if found.y<245 else 119
        else:
            from modules.hotel.hotel_doors import forward_limit
            maximum=forward_limit(found,serviced=self.can_pass())
        if abs(found.x-aim(found))>maximum:
            # 刚才准许向前的门可能还在收镜。始终与起步原标比较，不能让逐帧漂移累加。
            origin=self.start_door
            ordinary=found.name not in ('退房离店','商店服务','恢复生命值')
            if (not ordinary or found.name!=origin.name
                    or not position.near(found.x,found.y,origin.x,origin.y)
                    or abs(origin.x-aim(origin))>forward_limit(origin,serviced=self.can_pass())):
                return self.rejected('已定位，需按本帧门牌转向')
            self.ctx.log(f'第{self.index}房 · 同门收镜 {found.x-origin.x:+d},{found.y-origin.y:+d}，起步随走校正')
        return True

    def follow(self):
        """先托管 W；远门且目标稳定时托管 Shift，接近目标先释放 Shift，再由 W 连续穿门。"""
        from contextlib import ExitStack
        self.sprint=0.
        self.since=None
        self.prev_motion=(self.door.y,time.monotonic())
        self.approach_rate=0.
        with ExitStack() as running:
            self.running=running
            try:
                self.trace()
            except desktop.WalkReleased as interrupted:
                self.elapsed=max(0.,interrupted.token.interrupted-self.walk_start)
                # 原判定帧已由输入看护保留。交持键上下文核对唯一回执，不再报成第二个故障。
                raise
            except Exception as error:
                # 尚在持键时公共看护只托管原帧，先松 Shift 和 W。
                report(self.ctx,error)
                raise
            finally:
                self.slow()

    def slow(self):
        """仅退出本行程的 Shift 托管。失焦看护已松手时由原记录去重。"""
        if self.since is not None:
            self.running.close()
            self.sprint=time.monotonic()-self.since
            self.since=None

    def speed(self,frame):
        """在未接近门口且同一目标持续靠近时单次启用 Shift。未亮交互时才允许保持。"""
        from modules.hotel.hotel_doors import aim
        ctx=self.ctx
        d=self.door
        # 随距离接近，门牌上移越来越快。远门已有 36 像素高，不能只看图标尺寸。
        # 每约 0.14 秒取位移，以上移速度给松 Shift 留出 0.35 秒，不把抖动当成冲到门口。
        now=time.monotonic()
        y0,when=self.prev_motion
        if now-when>=.14:
            self.approach_rate=max(0,(y0-d.y)/(now-when))
            self.prev_motion=(d.y,now)
        predicted=d.y-min(110,.35*self.approach_rate)
        if self.since is not None:
            if d.size>=45 or predicted<230 or abs(d.x-aim(d))>78 or now-self.since>2.9:
                self.slow()
            return
        # 判远以高度为主，排除近距离大图标。允许开头几帧内等准心进入，单次托管只起跑一次。
        if self.sprint or self.sprint_skipped or not 2<=self.frames<=7 or predicted<286 or d.size>40 or abs(d.x-aim(d))>63:
            return
        def still(f):
            """已有 W、同一目标、同房任务和实时锁鼠同时有效，不能从疾跑发起独立冲刺。"""
            if (time.monotonic()>=self.deadline-.05 or not self.live(f)
                    or desktop.KEYS['forward'] not in ctx._watch.held.keys
                    or moving_prompt(f) or ctx.focus_epoch!=self.epoch):
                return False
            target=self.scale_mark(f,d)
            return bool(target and target.y>268 and abs(target.x-aim(target))<85 and target.size<43)
        # 本帧已经通过 live 和 nearby，按下前 still 仍会用全新画面重验，不再匹配完全相同的图两次。
        if moving_prompt(frame) or desktop.KEYS['forward'] not in ctx._watch.held.keys:
            return
        previous,phase=ctx.hotel_action,ctx.phase
        ctx.hotel_action=Action('sprint_'+str(self.index),still,None,desktop.KEYS['dodge'])
        ctx.phase=ctx.hotel_action.phase
        before=ctx.delivered
        try:
            ctx.hotel_last_frame=ctx._fresh_frame()
            validate(ctx,ctx.hotel_last_frame)
            self.running.enter_context(ctx.hold('dodge'))
            self.sprint_sent=True
            self.since=time.monotonic()
        except screen_guard.NavChanged as error:
            # W 已发，附加 Shift 在临按时撤销，旧实现连前进也取消了。原目标和同房
            # 仍在时只取消这次疾跑，原 W 由原看护托管，外层立刻重取一帧，不重复按 W 或 Shift。
            uncertain=ctx.delivered!=before or ctx._committing
            watch=ctx._watch
            ctx._check_stop()
            if not uncertain and not watch.held.channel_failed and watch.release_error is None:
                watch.walk_gate()
            if (uncertain or ctx.stop.is_set() or ctx.focus_pending.is_set() or ctx.focus_epoch!=self.epoch
                    or watch.held.channel_failed or watch.release_error is not None
                    or not watch.held.active or desktop.KEYS['forward'] not in watch.held.keys
                    or desktop.KEYS['dodge'] in watch.held.keys or not ctx.hotel_window_ok()):
                report(ctx,error,code='blocked' if uncertain else 'motion')
                raise
            ctx.check()
            watch.note_block('motion',ctx.hotel_judgment_frame,error,sent_count=0,target_valid=False)
            self.sprint=-1.
            self.sprint_skipped=True
        except Exception as error:
            report(ctx,error)
            raise
        finally:
            ctx.hotel_action=previous
            ctx.phase=phase
            ctx._watch.discard()

    def refresh(self,frame,mark):
        """任务笔画受亮光遮挡时，用持续跟踪的真实目标和同房短行更新本次锚点，不跨房或跨焦点。"""
        ctx=self.ctx
        # 仅 trace() 在同一帧通过 controlled、clear_path 后可调用。失焦、交互或丢标时不做补读。
        if (not mark or ctx.focus_epoch!=self.epoch or ctx.focus_pending.is_set()
                or moving_prompt(frame) or self.deadline-time.monotonic()<=.14):
            return False
        # 同一门牌仍在时只救回实读任务字芯。房号保留起步原样，丢门才另核两行，不滚动学习。
        ink=[]
        task=self.initial[1]
        if not nudged(frame,(task,),located=ink):
            return False
        repeated=task&ink[0]
        if (repeated.sum()<max(33,task.sum()*.78)
            or ctx.focus_epoch!=self.epoch or not ctx._watch.held.active
            or self.deadline-time.monotonic()<=.04):
            return False
        self.anchor=(self.initial[0],repeated)
        self.refreshed+=1
        return True

    def scale_mark(self,frame,door,*,capture=False):
        """保留原始门牌，另存同门不同尺度的一个清晰轮廓。备用命中不得继续学习下一张。"""
        shapes=tuple(_door_shapes(frame,door)) if self.scale_icon is not None else None
        base=nearby(frame,door,self.template,shapes=shapes)
        if base:
            if (capture and self.stamp is not None and self.frames>=3 and self.scale_updates<3
                    and abs(base.size-self.scale_size)>=max(3,round(base.size*.18))
                    and base.y>=160 and self.deadline-time.monotonic()>.12):
                from dataclasses import replace
                from modules.hotel.hotel_doors import match_sign
                # 小门从 21 缩到 18 后重现并放大到 48。只有原图标与同一行字形都匹配才留近景。
                proof=match_sign(frame,replace(base,stamp=self.stamp),span=position.RADIUS)
                if proof and (proof.x,proof.y,proof.size)==(base.x,base.y,base.size):
                    mask=icon_reference(frame,base.x,marker_y(base),base.size)
                    if mask is not None:
                        self.scale_icon=mask
                        self.scale_size=base.size
                        self.scale_updates+=1
            return base
        if self.scale_icon is None:
            return None
        second=nearby(frame,door,self.scale_icon,shapes=shapes)
        if second and capture:
            self.scale_hits+=1
        return second

    def title_mark(self,frame,age):
        """钩索短暂遮住图标时只跟踪同一实读门名字芯。没有任何独立起步、转向或交互许可。"""
        from dataclasses import replace
        d=self.door
        if (self.stamp is None or self.frames<4 or not .0<age<=.66 or d.y<145
                or moving_prompt(frame) or self.deadline-time.monotonic()<=.07):
            return None
        # 首房图标被紫色钩索覆盖，战斗两字仍完整可见。用之前独立核实的原门笔画，
        # 只在最后实测文字周围对比三个尺度，不能拿空白、图案或另一处同名替代。
        pattern=self.stamp[1]
        if pattern is None or pattern.std()<16:
            return None
        h=d.size
        l,t,r,b=layout.clip(frame,position.expand((d.x-2*h,d.y-h,d.x+2*h,d.y+h)))
        row=frame[t:b,l:r]
        if not row.size:
            return None
        low=row.min(2)
        white=((low>158)&(row.max(2)-low<54)).astype('uint8')*255
        matches=[]
        for n in sorted({max(13,round(h*f)) for f in (.86,1.,1.14)}):
            w,v=round(3.1*n),round(1.11*n)
            if w>r-l or v>b-t:
                continue
            glyph=cv2.resize(pattern,(w,v),interpolation=cv2.INTER_LINEAR)
            scores=cv2.matchTemplate(white,glyph,cv2.TM_CCOEFF_NORMED)
            peaks=(scores>.60)&(scores==cv2.dilate(scores,np.ones((7,7),'uint8')))
            ys,xs=np.nonzero(peaks)
            if len(xs)>8:
                return None
            for u,a in zip(xs.tolist(),ys.tolist()):
                x=l+u+w//2
                y=t+a+v//2
                if position.near(x,y,d.x,d.y):
                    matches.append((float(scores[a,u]),x,y,n))
        if not matches:
            return None
        _,x,y,n=max(matches)
        if any(abs(x-u)>max(h,n)//2 or abs(y-v)>max(h,n)//2 for _,u,v,_ in matches):
            return None
        self.title_hits+=1
        return replace(d,x=x,y=y,size=n)

    @staticmethod
    def red_strokes(tile):
        """与找门时的剑身取色一致，白边和暗背景均记作空白。"""
        b,g,r=cv2.split(tile)
        return ((cv2.subtract(r,g)>26)&(cv2.subtract(r,b)>16)&(r>87)).astype('uint8')*255

    def track_sword(self,frame,*,record=True):
        """只在白色轮廓中断时，用本段起步那柄剑的红色笔画续跟。相邻多标或移出跟踪窗就交还原逻辑。"""
        if self.sword is None or self.frames<3 or self.deadline-time.monotonic()<=.07:
            return None
        from dataclasses import replace
        d=self.door
        x,y,h=d.x,marker_y(d),d.size
        a,b,c,e=layout.clip(frame,position.expand((x-h,y-h,x+h,y+h)))
        if c<=a or e<=b:
            return None
        patch=self.red_strokes(frame[b:e,a:c])
        if not patch.any():
            return None
        best=None
        for n in sorted({max(13,round(h*f)) for f in (.85,1.,1.15,1.3)}):
            if n>min(patch.shape):
                continue
            glyph=cv2.resize(self.sword,(n,n),interpolation=cv2.INTER_LINEAR)
            if not glyph.any():
                continue
            score=cv2.matchTemplate(patch,glyph,cv2.TM_CCORR_NORMED)
            ys,xs=np.nonzero((score>.60)&(score==cv2.dilate(score,np.ones((7,7),'uint8'))))
            if len(xs)>12:
                return None
            for i,j in zip(ys.tolist(),xs.tolist()):
                u,v=a+j+n//2,b+i+n//2
                if not position.near(u,v,x,y):
                    continue
                if best and max(abs(u-best[1]),abs(v-best[2]))>.65*h:
                    return None
                best=max(best or (0.,0,0,0),(float(score[i,j]),u,v,n))
        if not best:
            return None
        _,u,v,n=best
        if record:
            self.sword_hits+=1
        return replace(d,x=u,y=v+round(1.1*n),size=n)

    def sword_title(self,frame,word):
        """白边与光幕相连时核对原门名正上方的红剑。仅续跟同一路上已选的战斗门。"""
        from modules.hotel.hotel_doors import FIGHTS,sword_tips
        if word.name not in FIGHTS:
            return False
        h=word.size
        x,y=word.x,marker_y(word)
        # 图标跟着门名平移，截取实测字心上方相邻的一格。光幕的亮边不参与轮廓提取。
        r=max(h,round(h*1.45))
        l,t,u,b=layout.clip(frame,(x-r,y-r,x+r,y+r))
        if u<=l or b<=t:
            return False
        tips=sword_tips(frame[t:b,l:u],l,t)
        pairs=[(a,c) for a,c,k in tips if position.near(a,c,x,y)
               and abs(a-x)<.7*h and abs(c-y)<.7*h and .56*h<=k<=1.68*h]
        if len(pairs)!=1:
            return False
        self.sword_hits+=1
        return True

    def predict_sign(self,frame,age,now):
        """上一位置没有图标时，按实测速度和本次小转角平移搜索中心，仍只接受原标志的唯一实测轮廓。"""
        from dataclasses import replace
        from modules.hotel.hotel_doors import aim
        d=self.door
        if (self.frames<4 or not 0<age<=.36 or d.y<75 or self.deadline-now<=.08
                or max(self.approach_rate,-self.motion_y)<14 and now-self.last_adjust>.26):
            return None
        # 偏移来自连续两次实测。最多外推两个图标宽，当前位置容差始终取公共设置。
        horizon=min(.25,age+.035)
        dx=self.motion_x*horizon
        if now-self.last_adjust<=.24 and self.last_correction:
            dx-=self.last_correction*.14
        dx=round(max(-d.size*1.8,min(d.size*1.8,dx)))
        rise=round(min(d.size*2.4,max(self.approach_rate,-self.motion_y)*horizon))
        if not dx and not rise:
            return None
        target=replace(d,x=d.x+dx,y=d.y-rise)
        mark=self.scale_mark(frame,target)
        if (mark and mark.y<=d.y+max(3,d.size//3) and abs(mark.x-aim(mark))<=149
                and (mark.x-d.x)*dx>=0 and abs(mark.x-d.x)<=max(position.RADIUS,abs(dx)*2)):
            self.predicted_hits+=1
            return mark
        return None

    def recover_sign(self,frame,age):
        """行进中图标短暂缩放时在原门附近复认唯一图文，返回本帧门牌或空，不靠补按前进纠偏。"""
        from dataclasses import replace
        from modules.hotel.hotel_doors import aim,match_sign,FIGHTS,SERVICES,EVENTS
        d=self.door
        # 只给本段实走的普通出口补查。上沿、退房、交互和丢标超过原 0.38 秒余量时不能靠此延长行走。
        if (self.stamp is None or self.rechecks>=2 or age>.38 or d.y<128 or self.frames<2
                or d.name not in FIGHTS+SERVICES+EVENTS or moving_prompt(frame)
                or self.deadline-time.monotonic()<=.14):
            return None
        self.rechecks+=1
        # 远门两次定位 x949→817。近远门均完整查找，仍靠原图标和文字消歧，不扩大行走许可。
        found=match_sign(frame,replace(d,stamp=self.stamp),span=position.RADIUS)
        if not found or abs(found.x-aim(found))>(149 if found.y<245 else 119):
            return None
        # 补读只接回原目标。只有起步轮廓和原字形同时识别到时才可额外保存一份不同尺度的轮廓。
        self.recovered+=1
        return found

    def can_steer(self,frame):
        """转向只允许走路经过同房刚办结的原服务提示，换字或新交互立即交回原判定。"""
        if not moving_prompt(frame):
            return True
        # trace 或 live 已在这张帧上做过 clear_path，原路过字芯只对应当前 F。
        return (self.passing_label is not None and (self.passing_label is self.past_gift
                or getattr(self.ctx,'hotel_supplied',None)==(self.ctx.journal.rounds,self.index)))

    def steer(self,frame,off,prior):
        """在同一段受托前进中用最新门标做一次水平修正，不重发方向键，不沿用原地大幅转角。"""
        from modules.hotel.hotel_doors import aim,FIGHTS,EVENTS,SERVICES
        ctx=self.ctx
        current=self.door
        watch=ctx._watch
        now=time.monotonic()
        # 近门阶段在 y133、154 连续偏左，转向等候结束前已经擦过门沿。
        # 只在同一侧正在扩大且能观测到接近时提前修正。仍由原转向看护逐帧核实原门和 120 上限。
        opening=off*prior>0 and abs(off)>abs(prior)+2 and max(self.approach_rate,-self.motion_y)>18
        # 补给房的柜台使相机偏左。离柜后门标仍偏右时尽早向右修，实际转量、窗口和同门复核不变。
        edge=(off>0 and self.can_pass() and current.name in FIGHTS+EVENTS)
        close=(opening or edge) and current.y<=310
        if (current.name not in FIGHTS+EVENTS+SERVICES or current.name in ('商店服务','恢复生命值')
                or not max(48,95-position.RADIUS)<=current.y<=610 or now>=self.deadline-.28 or self.frames<2
                or self.adjustments>=20 or now-self.last_adjust<(.075 if close else .15)
                or off*prior<=0 or abs(off)<(max(23,current.size*.64) if opening or edge else max(31,current.size*.89))
                or abs(off)>145 or not self.can_steer(frame)):
            return False
        old,phase=ctx.hotel_action,ctx.phase
        # 由两帧仍在同侧的偏差决定方向。每段最多两小步，走路期间永远不拿原地一圈的转量。
        # 下一小段只多看约一次实际采样的漂移，不改变移动键和焦点凭据。
        lead=min(25,abs(off-prior)*1.4) if opening else 0
        if edge:
            lead=max(lead,min(30,current.size))
        delta=(1 if off>0 else -1)*min(120,max(48,round((abs(off)+lead)*1.65)))
        key=f'walk_{self.index}_{current.name}'
        epoch=ctx.focus_epoch
        checked=None
        def still(f):
            """复核原窗、前进回执和门牌。出现新 F、原服务行改变或偏差反向就撤销这一次微调。"""
            nonlocal checked
            if (time.monotonic()>=self.deadline-.08 or ctx.focus_pending.is_set() or ctx.stop.is_set()
                    or self.epoch!=ctx.focus_epoch or ctx.focus_epoch!=epoch
                    or not ctx.hotel_sent or not ctx.journal.active or ctx.journal.pending!=key
                    or ctx.journal.pending_send or old.name!=key or old.code!=desktop.KEYS['forward']
                    or desktop.KEYS['forward'] not in watch.held.keys):
                return False
            # 同一微调的初判与输入前置会传入同一幅图。只复用本闭包内同一张静态图的像素结论。
            # 送达、焦点与急停仍逐次检查，临按取得另一张图后照常取新证。
            if checked is not None and checked is f:
                return True
            if not self.live(f) or not self.can_steer(f):
                return False
            mark=self.scale_mark(f,current) or self.track_sword(f,record=False)
            if not mark or mark.y<max(48,95-position.RADIUS):
                return False
            error=mark.x-aim(mark)
            if not (18<=abs(error)<=155 and error*delta>0):
                return False
            if not f.flags.writeable:
                checked=f
            return True
        # trace 已查同帧目标和操控，下面仍用独立新图核对方向、持键和原动作。
        ctx.hotel_action=Action('course_'+str(self.index),still,None,-1)
        ctx.phase=ctx.hotel_action.phase
        ctx.hotel_course=(self,old,ctx.hotel_action,epoch,now,delta,ctx.camera_segments)
        before=ctx.camera_segments
        try:
            # 与原地转向共用 turn。每一小段保留 F9、前台和组合键检查，临按必须重看实际目标。
            fresh=ctx._fresh_frame()
            if not still(fresh):
                return False
            ctx.turn(delta)
            return ctx.camera_segments>before
        except screen_guard.SeekChanged as error:
            # 仅本次转角因新帧过时而撤销。原 W 仍由 held_move 托管，出现失焦或异常仍交外层松键。
            ctx._check_stop()
            if not ctx._committing and not watch.held.channel_failed and watch.release_error is None:
                watch.walk_gate()
            watch.note_block('motion',ctx.hotel_judgment_frame,error,sent_count=ctx.camera_segments-before)
            ctx.check()
            if (ctx.focus_epoch!=epoch or ctx.stop.is_set() or ctx._committing or watch.held.channel_failed
                    or watch.release_error is not None or not watch.held.active):
                raise
            return False
        finally:
            self.last_adjust=time.monotonic()
            self.last_correction=delta if ctx.camera_segments>before else 0
            if ctx.camera_segments>before:
                self.adjustments+=1
            ctx.hotel_course=None
            ctx.hotel_action=old
            ctx.phase=phase
            watch.discard()

    def trace(self):
        """持续监测标志位移，交互、换房、过场和失焦立即结束整个持键段。"""
        from modules.hotel.hotel_doors import aim
        ctx=self.ctx
        self.walk_start=start=last_seen=last_change=time.monotonic()
        # 门牌升出画面时人物常停在门槛外。沿当前方向多走半秒，遇到切房或交互仍立即松键。
        base_end=start+6.4
        self.deadline=base_end
        self.door_extra=0.
        step_until=step_base=adjust_from=0.
        self.adjust_extra=0.
        self.partial_tasks=0
        origin=self.door
        ordinary=origin.name not in ('退房离店','商店服务','恢复生命值')
        self.scale_size=origin.size
        icon_at=start
        # 已在门槛前，起点 x797 y166 高42，只有两帧可看清原标，随后移出画面。
        # 起步和临按都已核实同一扇门。仅对准、近景、仍保持原房选门任务时才留一段穿越余量。
        # 原门 (761,133) 已获准起步，随动后 (755,133) 在同一门槛。
        # 不按字高另设一道更窄的起步线。近标从视野消失时仅延续原 W，逐帧核房号和交互。
        at_threshold=ordinary and origin.y<=216 and (origin.size>=32 or origin.y<=166)
        floor=None
        sampled=flow_at=-10.
        def near(mark):
            # 门牌正在向上移动时，角色的偏肩视角会改变横向差。近门用同一套范围处理遮挡和微调。
            # 已跟了 17 帧，最上沿截掉图标只剩高 25；同门第三段高 24 已过。
            # 当前门是连续跟到的原目标，与巡路共享偏向上限。贴顶后不再用残余高度或地面计数否决。
            # 同一扇门的标题会随标志变高而下移。实测标题 312、高 29，其图标中心已到 280。
            return ordinary and marker_y(mark)<=280+position.RADIUS and abs(mark.x-aim(mark))<=149

        def record_extra(now):
            # 切房帧先于下一次标记匹配，也是实际走到的时间，不能只在漏标的帧上计时。
            if step_base:
                self.door_extra=max(self.door_extra,min(.50,now-step_base))
            if adjust_from:
                self.adjust_extra=max(self.adjust_extra,min(.50,now-adjust_from))

        # 门标 (889,280) 仍在接近却被 4.8 秒与 y275 的第二道限时松键。
        # 同门一直按真实进展、方向与本段总时限走。只有确定临门才用总时限后的最后半秒。
        for _ in range(215):
            ctx.check()
            now=time.monotonic()
            if now>=self.deadline or self.epoch!=ctx.focus_epoch or not ctx._watch.held.active:
                break
            capture_start=now
            frame=ctx.diagnostic_frame()
            now=time.monotonic()
            self.capture_peak=max(self.capture_peak,now-capture_start)
            if self.deadline-now<=.04 or self.epoch!=ctx.focus_epoch or not ctx._watch.held.active:
                break
            self.frames+=1
            # 持键期间按失焦、交互、房内任务顺序检查。前两项不合格直接松手，不能借补字恢复移动。
            if not self.controlled(frame,moving=True):
                if self.door.y>=298 and not ctx.focus_pending.is_set():
                    ctx._watch.note_block('motion',frame,attempt=1)
                self.reason='锁鼠或可操作状态变化'
                break
            if not self.clear_path(frame,moving=True):
                self.reason='交互提示亮起'
                break
            if self.deadline-time.monotonic()<=.04:
                break
            # 仍见原实测标志且任务行持续时无需每帧找房号。失去标志才核两行，避免跨门续走。
            icon_start=time.monotonic()
            current=(self.scale_mark(frame,self.door,capture=True) if ordinary
                     else nearby(frame,self.door,self.template))
            self.icon_peak=max(self.icon_peak,time.monotonic()-icon_start)
            recent=ordinary and (current is not None or now-last_seen<=.24)
            live=(moving_task(frame,self.anchor[1]) if current or recent else moving_hud(frame,self.anchor,self.shifts))
            if not live and recent and task_fragments(frame,self.initial[1]):
                self.partial_tasks+=1
                live=True
            if live and current is None and ordinary:
                current=self.track_sword(frame) or self.predict_sign(frame,now-last_seen,now)
            if live and current is None:
                current=self.recover_sign(frame,now-last_seen)
            title_only=False
            if current:
                icon_at=now
            elif ordinary and live:
                # 白色门边盖住了剑的白边，实读“战斗”仍连续可见。只有字形时短跟，
                # 红剑与原名字同时在场则是当前实标，可继续校向，不能因上一幅白轮廓过期而原地停车。
                current=self.title_mark(frame,now-last_seen)
                if current and self.sword_title(frame,current):
                    icon_at=now
                elif now-icon_at<=.66:
                    title_only=current is not None
                else:
                    current=None
            # 字形和剑身也缺失才是本帧跟丢，立即托管原帧。门口上沿消失属正常过门。
            if live and current is None and self.door.y>=298:
                ctx._watch.note_block('read',frame,attempt=1)
            if not live and not self.refresh(frame,current):
                # 近门正常过渡不记错。远处门牌与任务同时丢失时仍保住这一帧。
                if (current or self.door).y>=298:
                    ctx._watch.note_block('read',frame,attempt=1)
                self.reason=('原任务笔画变化，松键后复读' if current or recent else '门牌消失且原房指引变化，松键后复读')
                break
            now=time.monotonic()
            if self.deadline-now<=.025:
                break
            if current is None:
                # 远处单帧图标缩放不稳定时最多多跟 0.12 秒。近标、转偏、换房仍立即结束疾跑。
                if (now-last_seen>.12 or self.door.y<298 or self.door.size>39
                        or abs(self.door.x-aim(self.door))>59):
                    self.slow()
                # 近门标志会从画面上方消失。上一帧在正前方才允许延续短步，期间每帧仍查选门和交互。
                # 只有早先多帧实走并接近才留穿越余量。原地卡住时不能把图标暂隐变成继续贴墙。
                closing=self.frames>=6 and last_seen-last_change<.32 and self.approach_rate>28
                close=(closing and self.door.y<=222 and self.door.size>=32 and abs(self.door.x-aim(self.door))<=96)
                # 贴近时约 0.4 秒从 y217 上移到 y99，留一次短暂的图标缩放过渡。
                # 持续靠近时偏离中轴 52 像素仍可能对准目标，旧阈值 49 会过早松开 W。
                # 仅在刚才确有靠近且之前已稳定跟随时，使用本次门牌对准的 58 像素容差。
                almost=closing and self.door.y<=232 and self.door.size>=29 and abs(self.door.x-aim(self.door))<=58
                # 随机事件门在 y69 消失，原逻辑先松 W 再盲补一段。已连续跟近，
                # 即使图标从上沿裁掉导致高度变短，也可保持一次很短的同房穿门段，逐帧检查任务。
                top=(closing and self.door.y<=128 and self.door.size>=23 and
                     abs(self.door.x-aim(self.door))<=66 and self.frames>=9)
                grace=(.48 if self.door.name in ('退房离店','商店服务','恢复生命值') else 1.11) if close else .89 if top else .76 if almost else .38
                # 从 y232～269 开始上移，冲刺结束的 0.38 秒不足以穿门。
                # 仅用同一房门最后数帧已证实的前移、对准和放大。保持原 W，绝不在无目标时另发一步。
                passing=(ordinary and self.frames>=9 and last_seen-last_change<=.40
                         and last_seen-flow_at<=.46 and self.door.y<=280
                         # 末标高20、持续前移7次、实见门口，因字高不足提前松开。
                         # 同一段已跟到门口时用地面前移、最近纵向轨迹和当前走向，不依赖换尺度的图标高度。
                         and (self.door.size>=26 or self.flow_seen>=3 and self.door.y<=265)
                         and abs(self.door.x-aim(self.door))<=min(143,max(84,4*self.door.size))
                         and max(self.approach_rate,-self.motion_y)>=30)
                if passing:
                    grace=max(grace,1.23 if self.door.y>222 else 1.12)
                    self.pass_window=True
                threshold=(at_threshold and (last_seen>start or self.frames>=2) and self.door.y<=origin.y+position.RADIUS
                           and abs(self.door.x-aim(self.door))<=min(139,max(90,3*self.door.size))
                           and now-start<=1.55)
                if threshold:
                    # 仅续同一段 W，绝不在门标丢失后重新按方向；逐帧的离房、锁鼠与 F 提示更早松手。
                    self.close_start=True
                    grace=max(grace,1.08)
                # 末标 y289/282，正对门洞，画面已在近处放大。
                if ordinary and (close or top or almost or passing or threshold or near(self.door)):
                    if self.door.y<=216:
                        grace=max(grace,1.08)
                    # 精英门末标 (788,288)，转镜占了约0.47秒，转完只走0.35秒便松手。
                    # 同门最后一次确已顺向修正时，补回它占掉的时间，至多半秒。原本更长的穿门期不叠加。
                    if (near(self.door) and self.last_adjust>last_seen
                            and self.last_correction*(self.door.x-aim(self.door))>0):
                        grace=max(grace,.38+min(.50,self.last_adjust-last_seen))
                    step_base=max(step_base,min(base_end,last_seen+grace))
                    step_until=step_base+.50
                    self.deadline=max(base_end,step_until)
                if now>max(step_until,last_seen+grace):
                    self.reason='近门穿越后回读' if close or top or passing or threshold or step_until else '门牌丢失'
                    break
            else:
                record_extra(now)
                step_until=step_base=0.
                self.deadline=base_end+(.50 if near(current) else 0.)
                if now>=self.deadline:
                    break
                previous=self.door
                elapsed=max(.025,now-last_seen)
                # 只使用同一持键段内的实际图标变化。隔帧太久时重新建立轨迹。
                if elapsed<=.26:
                    self.motion_x=self.motion_x*.38+.62*(current.x-previous.x)/elapsed
                    self.motion_y=self.motion_y*.38+.62*(current.y-previous.y)/elapsed
                else:
                    self.motion_x=self.motion_y=0.
                self.door=current
                if title_only:
                    self.slow()
                elif self.deadline-now>.14:
                    self.speed(frame)
                if self.sprint<0:
                    self.sprint=0.
                    continue
                offset=current.x-aim(current)
                # 越靠近门偏肩视角越明显。仅连续两次向同侧偏、门牌正在上移时提前微调，
                # 不把单帧抖动或重新捕获后的大跳动当趋势。近门 45 像素来自既有静止对准容差。
                before=previous.x-aim(previous)
                drift=(current.name!='退房离店' and 115<current.y<275 and now-last_seen<=.18
                       and previous.y-current.y>=3 and before*offset>0 and abs(offset)>=abs(before)+5)
                last_seen=now
                maximum=149 if ordinary or current.y<245 else 119
                if current.name=='退房离店':
                    from modules.hotel.hotel_exit_route import alignment
                    maximum=alignment(current)
                if abs(offset)>maximum:
                    self.reason='偏差较大需重定位'
                    break
                # 远门视差小。仍在奔跑时门标只上移 4 或 8，旧判据把两段都当成撞墙。
                # 门牌必须跟踪成功才比较地面，不得用画面运动延续已经丢失的目标或跨房操作。
                if ordinary and now-sampled>=.18 and self.deadline-now>.08:
                    floor,advancing=floor_flow(floor,frame)
                    sampled=now
                    if advancing:
                        flow_at=now
                        self.flow_seen+=1
                rising=origin.y-current.y
                scaling=current.size-origin.size
                closer=rising>=9 or scaling>=4
                if ordinary and not closer and now-last_change>=.32:
                    closer=(rising>=4 and (scaling>=-1 or now-flow_at<=.46)
                            or now-flow_at<=.39 and (rising>=1 or scaling>=1))
                if closer:
                    origin=current
                    last_change=now
                elif now-last_change>(1.42 if ordinary and current.y>265 else .96) and not (
                        ordinary and now-flow_at<=.42 and now-last_change<2.05):
                    ctx._watch.note_block('same_page',frame,attempt=1)
                    self.reason='标志未靠近'
                    break
                # 原路实际只走五秒，停转重读占二十多秒。只给同一个连续目标做微调。
                # 大偏转、目标丢失或服务交互仍由原先的松键重定位负责。
                # 已在门下沿且地面在前进，图标正向上出屏。不为一次不再扩大的肩位差反复转镜。
                # 若仍向同一侧漂移或没有前进依据，保留原来的纠偏。
                passing_now=(current.y<=170 and now-flow_at<=.40 and self.frames>=3
                             and current.y<previous.y and max(self.approach_rate,-self.motion_y)>30
                             and abs(offset)<=min(100,round(current.size*1.65)) and not drift
                             and abs(offset)<=abs(before)+2 and not self.can_pass())
                # 门内还在补转。沿用穿门时的目标宽度与地面前移证据，
                # 对准且正在上移的大门牌只保持前进，偏差扩大到走廊外再转向。
                crossing=(ordinary and near(current) and current.size>=32 and self.frames>=3
                          and now-flow_at<=.46 and current.y<=previous.y+2
                          and (at_threshold or max(self.approach_rate,-self.motion_y)>=30)
                          and abs(offset)<=min(100,round(current.size*2.35)))
                if crossing:
                    self.crossing_frames+=1
                if ordinary and not title_only and not (passing_now or crossing):
                    steer_start=time.monotonic()
                    try:
                        if self.steer(frame,offset,before):
                            continue
                    finally:
                        self.steer_peak=max(self.steer_peak,time.monotonic()-steer_start)
                if current.name=='退房离店':
                    limit=maximum
                elif current.name in ('商店服务','恢复生命值'):
                    limit=45 if drift else 51
                else:
                    from modules.hotel.hotel_doors import forward_limit
                    # 近标仍在快速靠近，x810/804 因额外的 45 像素收紧反复退回。
                    # 同一实测门牌按实际距离沿用起步对准范围，偏出或没有继续靠近才另行纠偏。
                    limit=forward_limit(current,serviced=self.can_pass())
                    # 偏肩视角下门标从 y232 移至 158，横向只偏 49 已停步。
                    # 使用最近多帧接近证据抵消单帧漂移，门牌继续偏远时仍松键重新转向。
                    if self.frames>=3 and now-last_change<.38 and current.y<=previous.y+2:
                        # y271 正在疾跑，门牌在 955，旧逻辑切换距离档时强行松开。按实际大小连续过渡。
                        limit=max(limit,min(100,round(current.size*2.35)))
                        if not drift and now-flow_at<.42:
                            limit=max(limit,min(108,limit+min(position.RADIUS,round(current.size*.52))))
                # 单帧 y117 时仍连续上移，松 W 导致不必要的后退、横移和整墙重读。
                # 已在门口且实际仍前移时，让正在进行的转向完成一次位移，再依据实际画面收步。
                if (ordinary and self.frames>=8 and current.y<=170 and now-flow_at<=.40
                        and now-last_change<=.34 and current.y<=previous.y and self.approach_rate>25):
                    limit=max(limit,min(143,round(current.size*3.5)))
                if (ordinary and self.adjustments and now-self.last_adjust<.23 and current.y>=105
                        and abs(offset)<(146 if drift else 125)):
                    continue
                if (current.y>115 and abs(offset)>limit and self.offset_stops<6
                        and now-start<4.48):
                    # 距门很近，刚刚随动转向，门牌仍在，不能仅因越过微调线松开 W。
                    # 只在本次仍跟到同门时给转向半秒见效，硬偏离、交互和换房由上面的新图先收步。
                    if near(current) and (now-last_change<=.45 or now-flow_at<=.46 or now-self.last_adjust<.28):
                        if not adjust_from:
                            adjust_from=now
                        if now-adjust_from<.50:
                            continue
                    self.offset_stops+=1
                    # 微调仍未收敛或门口近距离偏出，先放开本段，再按实际房号重取门牌。
                    self.reason='偏差较大需重定位'
                    break
            # 每帧间隔最多另等 25 毫秒，持键由原项目后台看护负责异步急停。
            ctx.wait(min(.025,max(0.,self.deadline-time.monotonic())))
        finish=time.monotonic()
        record_extra(finish)
        if ordinary and finish>base_end:
            self.door_extra=max(self.door_extra,min(.50,finish-base_end))
        if step_until and self.reason=='本段时限':
            self.reason='近门穿越后回读'
        self.elapsed=finish-start

    def report(self):
        """仅写动作实耗、前后屏幕标志和松手依据。时间不是成功依据。"""
        return (f'连续巡路 第{self.index}房 {self.elapsed:.2f}秒 {self.frames}帧 '
                f'疾跑{max(self.sprint,0):.2f}秒 取消加速{int(self.sprint_skipped)} 地面前移{self.flow_seen}次 随动转向{self.adjustments}次 入门直行{self.crossing_frames}帧 偏移中止{self.offset_stops}次 字芯更新{self.refreshed}次 同门复认{self.recovered}/{self.rechecks} 随速命中{self.predicted_hits} 同门缩放{self.scale_hits}/{self.scale_updates} 字形续跟{self.title_hits} 红剑同标{self.sword_hits} 近门延续{int(self.pass_window)} 门槛起步{int(self.close_start)} 末标({self.door.x},{self.door.y}) {self.reason} 高{self.door.size} 门槛续行{getattr(self,"door_extra",0.):.2f}秒 校向续行{getattr(self,"adjust_extra",0.):.2f}秒 局部任务续跟{getattr(self,"partial_tasks",0)} 核字{self.shifts[:2]}')
