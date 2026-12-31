"""独立房内短距交互。按任务行和目标标志持续靠近，随时响应 F9、前台变化和交互提示。"""
from modules.hotel import hotel_layout as layout
from modules.control.vision import position
from modules.hotel import hotel_pointer
import cv2
import time
from modules.hotel import hotel_vision as vision
import numpy as np
from modules.hotel.hotel_actions import stable,confirm
from modules.hotel.hotel_motion import interaction,short_move,same_marker
from modules.hotel.hotel_room import task,field_goal
from modules.hotel.hotel_session import insist

def walk_to_prompt(ctx,name,origin,location,*,limit=1.15,near=False):
    """只在本房目标可见时靠近，回读仍在同一任务。只给亲自走过的近距段保留一次反向纠偏依据。"""
    j=ctx.journal
    epoch=ctx.focus_epoch
    elapsed=None
    if not j.pending:
        direction='backward' if name.startswith('recover_glass_') else 'forward'
        elapsed=short_move(ctx,name,location,direction,limit,detail='近距沙漏' if near else '')
        ctx.log(f'靠近交互 {name} 用时{elapsed:.2f}秒')
    insist(j.pending==name,'须先核对其他移动')
    result=stable(ctx,origin,seconds=5,frames=1)
    insist(result,'等待当前交互任务后继')
    confirm(ctx,name,'同房回读 '+str(result))
    # 只在近处 0.31 秒的原段已走过半、同焦点且没有新输入时允许沿来路纠偏。
    ctx.hotel_glass_step=(j.seq,epoch,name) if near and elapsed and elapsed>=limit/2 and ctx.focus_epoch==epoch else None
    return result

def _near_silver(box,light):
    """返回近景双盖内金腰的局部横坐标、上沿、盖距和共同半宽。不能独立授权移动。"""
    # 银白盖宽约225、盖距约390。细柱连住两端时先按横向长笔画分离，
    # 不要求原连通域扁平。只给成对亮盖、两侧透光及中心金腰同时成立的近景使用实际宽度。
    caps=cv2.morphologyEx(light,cv2.MORPH_OPEN,np.ones((2,75),'uint8'))
    parts=cv2.connectedComponentsWithStats(caps)[2][1:]
    bars=[(int(x+w//2),int(y+h//2),int(w)) for x,y,w,h,_ in parts
          if w>=150 and 4<=h<w and x>0 and x+w<box.shape[1]]
    hits=[]
    for x,y,w in bars:
        for a,c,d in bars:
            height=c-y
            width=min(w,d)
            if not (300<=height<=495 and 1.15*width<=height<=2.8*width and
                    width>=.7*max(w,d) and abs(x-a)<=width*.25):
                continue
            mid=(x+a)//2
            half=width//2
            strip=light[y+height//5:c-height//5,mid-half:mid+half]
            if not strip.size or not .06<np.count_nonzero(strip)/strip.size<.84:
                continue
            # 实拍金腰在两盖中点左约22像素，取中间半宽、中央五分之一高度，避免采到金色地板。
            left=mid-width//4
            waist=box[y+height*2//5:c-height*2//5,left:mid+width//4]
            blue,green,red=cv2.split(waist.astype('int16'))
            hot=(red>205)&(green>135)&(red-blue>55)&(green-blue>24)
            rows,cols=np.nonzero(hot)
            if len(cols)<16 or np.ptp(rows)<6 or np.ptp(cols)>width*.22:
                continue
            hits.append((left+int(np.median(cols)),y,height,half))
    return hits


@vision.frame_value
def _silver(frame):
    """银白沙漏同帧只定位一次。第四项仅在近景金腰可核实时给出实际半宽。"""
    l,t,r,b=position.expand((225,128,1695,851))
    box=frame[t:b,l:r]
    light=cv2.inRange(box,(199,182,156),(255,255,255))
    light[box[:,:,0].astype('int16')+5<box[:,:,2]]=0
    close=_near_silver(box,light)
    if close:
        if max(v[0] for v in close)-min(v[0] for v in close)>max(v[2] for v in close)*.27:
            return None
        x,y,height,half=max(close,key=lambda v:v[2])
        return x+l,y+t,height,half
    caps=cv2.morphologyEx(light,cv2.MORPH_OPEN,np.ones((2,17),'uint8'))
    marks=cv2.connectedComponentsWithStats(caps)[2][1:]
    edges=[(int(x+w//2),int(y+h//2),int(w),int(h)) for x,y,w,h,_ in marks if w>=29 and h>=2 and w>=2*h]
    hits=[]
    for i,(x,y,w,h) in enumerate(edges):
        for a,c,d,q in edges[i+1:]:
            height=c-y
            width=max(w,d)
            if not (80<=height<=495 and .97*width<=height<=3.1*width and
                    min(w,d)>=.45*width and abs(a-x)<=.33*width):
                continue
            center=round((x+a)/2)
            strip=light[y+height//5:c-height//5,max(0,center-width//2):center+width//2]
            if strip.size and .06<np.count_nonzero(strip)/strip.size<.84:
                hits.append((center+l,y+t,height))
    if hits and max(p[0] for p in hits)-min(p[0] for p in hits)<=max(p[2] for p in hits)*.27:
        return (*max(hits,key=lambda p:p[2]),0)


def pale_glass(frame):
    """保留原有三元组，远近步长只看本帧实测盖距。"""
    white=_silver(frame)
    return white[:3] if white else None


@vision.frame_value
def glass_center(frame):
    """只在同一投影内配对上下亮沿和中部红砂，不把两处相隔的场景红光求平均。"""
    area=position.expand((761,187,1144,745))
    b,g,r=layout.crop(frame,area).astype('int16').transpose(2,0,1)
    pink=(r>210)&(r>g+22)&(b>112)&(g>107)&(b>g-26)
    sand=(r>214)&(r>g+73)&(r>b+44)
    # 同一轮廓横向至少有原实测 75 个亮点。合并同一盖子内部的小空隙，再用原始颜色核查。
    active=(pink.sum(0)>=3).astype('uint8').reshape(1,-1)
    groups=cv2.morphologyEx(active,cv2.MORPH_CLOSE,np.ones((1,17),'uint8'))
    hits=[]
    for x,_,w,_,_ in cv2.connectedComponentsWithStats(groups)[2][1:]:
        if w<75:
            continue
        band=pink[:,x:x+w]
        rows=np.flatnonzero(band.sum(1)>74)
        if len(rows)<8 or rows[-1]-rows[0]<210:
            continue
        top,end=int(rows[0]),int(rows[-1])
        upper=band[rows[:4]].nonzero()[1]
        lower=band[rows[-4:]].nonzero()[1]
        a,c=float(np.median(upper)),float(np.median(lower))
        if abs(a-c)>w*.35 or band[top:end].sum()<=900:
            continue
        center=round((a+c)/2)
        radius=round(w*.42)
        if sand[top:end,x+max(0,center-radius):x+min(w,center+radius)].sum()>200:
            hits.append(int(x+center+area[0]))
    if len(hits)==1:
        return hits[0]
    white=pale_glass(frame)
    return white[0] if white else None


def hourglass(frame):
    """按人物偏肩方向对准。近景银白沙漏有双盖和金腰实证时才考虑它的实际宽度。"""
    center=glass_center(frame)
    if center is None or abs(center-891)<=84:
        return center is not None
    # 大近标的金腰在原偏肩通道一侧时，按两盖共同半宽判断投影有无进入该通道。
    # 只用于朝实物短走，搜索半径不参与对准；红砂、远标和门牌仍按原尺度。
    white=_silver(frame)
    return bool(white and white[0]==center and abs(center-891)<=84+white[3])

@vision.frame_value
def glass_objective(frame):
    """沙漏未开启时没有换房动作。仅补读任务本身，整行被灯光盖住时沿用房内暖白笔画。"""
    if not hotel_pointer.clear_view(frame):
        return False
    shown=field_goal(frame)
    if shown:
        return shown in ('与目标交互后开启战斗','开启战斗')
    from modules.hotel.hotel_room import TASK
    goal='与目标交互后开启战斗'
    word,score=vision.words_at(vision.panel(frame,'房内'),TASK,names=goal)[0]
    if word==goal and vision.page_score(score):
        return True
    # 与 hotel_room.task 的两种裁边一致，不为最后这项补证重走房号和选门识别。
    b,g,r=layout.crop(frame,(62,282,337,334),'任务').astype('int16').transpose(2,0,1)
    white=(b>=153)&(g>=175)&(r>=175)&(r-b<54)&(abs(g-b)<35)
    ink=cv2.cvtColor(white.astype('uint8')*255,cv2.COLOR_GRAY2BGR)
    votes=vision.words_at(ink,(8,2,259,46),(11,9,255,40))
    return len(votes)==2 and all(t==goal and vision.page_score(q) for t,q in votes)


def glass_task(frame,info):
    return info[-1]=='与目标交互后开启战斗' and hotel_pointer.captured(frame) and glass_objective(frame)


def glass_ready(frame,info):
    """同房接近段只找当前真实任务和同排 F。实际开战由 activate 在新图独立核实。"""
    from modules.hotel.hotel_room import start_control
    return info[-1]=='与目标交互后开启战斗' and start_control(frame)


def fight_mark(frame,info):
    """沙漏上的本房标志会沿用首领、精英或战斗字样。只在交互开战任务下把它当沙漏方向。"""
    from modules.hotel.hotel_doors import scan,FIGHTS
    if not glass_task(frame,info):
        return None
    options=[d for d in scan(frame,position.expand((126,4,1779,640))) if d.name in FIGHTS]
    return options[0] if len(options)==1 else None

def face_glass(ctx,info,deadline):
    """找同房沙漏或独立标签。返回标志、原帧和已核交互状态，未定位返回空。只转视角。"""
    from modules.hotel.hotel_motion import pan_standing,task_strokes,moving_task
    from modules.hotel.hotel_camera import SWEEP,FULL_SWEEP
    anchor=None
    j=ctx.journal
    key=(j.begin,info[2],(j.prior or {}).get('n'),ctx.focus_epoch)
    if getattr(ctx,'hotel_glass_sweep',None)!=key:
        ctx.hotel_glass_sweep=key
        ctx.hotel_glass_angle=0
    swept=ctx.hotel_glass_angle
    def allowed(f):
        """同一交互任务仍在且没有 F，才可继续小段转镜。"""
        return bool(time.monotonic()-ctx.focus_waited<deadline and hotel_pointer.locked(ctx,f,quick=True)
                    and not interaction(f) and hotel_pointer.moving_clear(f) and moving_task(f,anchor))
    gain=4.0
    previous=None
    last_center=None
    applied=0
    # 十二个半段刚好一圈。最后多读一张实际画面，不能在找到目标的最后一步触发脱困。
    for _ in range(13):
        ctx.check()
        if time.monotonic()-ctx.focus_waited>=deadline and swept<FULL_SWEEP:
            return None
        frame=ctx.diagnostic_frame()
        if not glass_task(frame,info):
            return None
        if glass_ready(frame,info):
            return None,frame,True
        if hourglass(frame):
            return None,frame,False
        center=glass_center(frame)
        if center is not None:
            swept=ctx.hotel_glass_angle=0
            # 原先近标每次固定乘4。仅按连续实见投影、已发转向和同向位移估计响应，
            # 沿用远标增益边界，8像素沿用同房小角转镜的抗抖下限。换目标不串用。
            if last_center is None:
                gain=4.0
            else:
                shift=last_center-center
                if shift*applied>0 and abs(shift)>=8:
                    gain=max(1.7,min(12.,applied/shift))
            previous=None
            last_center=center
            delta=max(-1740,min(1740,round((center-891)*gain*.86)))
            anchor=task_strokes(frame)
            applied=pan_standing(ctx,allowed,delta,reached=hourglass if abs(delta)>1500 else None)
            ctx.wait(.10)
            continue
        if last_center is not None:
            gain=4.0
            last_center=None
        mark=fight_mark(frame,info)
        if not mark:
            if interaction(frame):
                return None
            if swept>=FULL_SWEEP:
                from modules.hotel.hotel_battle import fight_clock
                from modules.hotel.hotel_city import scan_stuck
                from modules.hotel.hotel_pages import Switched
                if fight_clock(frame):
                    raise Switched('本房已自动开战，停止寻找沙漏')
                scan_stuck(ctx,info[2],frame,purpose='进场')
                raise Switched('查找沙漏已转原房脱困')
            # 上一帧已核本房，转镜时只比当前任务字形，遇到投影就收镜；下段再更新图标。
            previous=None
            gain=4.0
            anchor=task_strokes(frame)
            moved=pan_standing(ctx,allowed,min(SWEEP//2,FULL_SWEEP-swept),
                               reached=lambda f:glass_center(f) is not None)
            swept=ctx.hotel_glass_angle=swept+abs(moved)
            ctx.wait(.075)
            continue
        swept=ctx.hotel_glass_angle=0
        # 正常站姿镜头偏肩，近处看向 875 左右，远处接近中线。末段交给真实 F 判断。
        target=891 if mark.y<300 else 923
        offset=mark.x-target
        if abs(offset)<=84:
            return mark,frame,False
        anchor=task_strokes(frame)
        if previous and mark.name==previous.name and (previous.x-mark.x)*applied>0:
            gain=max(1.7,min(12.,applied/(previous.x-mark.x)))
        delta=round(offset*gain*.86)
        previous=mark
        applied=pan_standing(ctx,allowed,max(-1740,min(1740,delta)))
        ctx.wait(.17)
    return None

def enter_zone(ctx,index,frame):
    """短句先接实见的交互或标志。无目标时交还判页，避免进场试走抢在自动开战前。"""
    from modules.hotel import hotel_battle as battle
    from modules.hotel.hotel_room import activate,start_control
    from modules.hotel.hotel_pages import wait_missing
    j=ctx.journal
    if start_control(frame):
        activate(ctx,index)
        return battle.combat(ctx)
    # 续订首帧可能只出现“战斗”图标和字样，白色投影还没展开。先交给同一房内目标处理。
    info=(None,None,index,None,'与目标交互后开启战斗')
    center=glass_center(frame)
    sign=None if center is not None else fight_mark(frame,info)
    if center is not None or sign:
        ctx.note(f'第{index}房 · 开战指引，实见'+(f'沙漏 x{center}' if center is not None else f'{sign.name}标志 x{sign.x}'))
        return battle.boss_fight(ctx,visible=frame)
    # 短句下一帧已开战。等待期间由外层判页，任何先出现的战斗或沙漏无需等满。
    key=(j.begin,index,(j.prior or {}).get('n'),ctx.focus_epoch)
    now=time.monotonic()
    if getattr(ctx,'hotel_zone_seen',None)!=key:
        ctx.hotel_zone_seen=key
        ctx.hotel_zone_since=now
        ctx.note(f'第{index}房 · 等自动接战或沙漏，原地观察')
    # 过门后仍显示「开启战斗」，第二秒尚在入场，随后直接开战。
    # 只对本次换房给足场景切入时间，计时器、沙漏和 F 均在此分支前即时交接。
    arriving=j.prior is not None and j.prior is j.arrival(index) and j.prior['n']>j.loaded
    if now-ctx.hotel_zone_since<(3.0 if arriving else 1.2):
        return ctx.wait(.06)
    # 沿用半段收镜，上一段刚扫到目标时优先走上方的沙漏和自动入战分支。
    from modules.hotel.hotel_camera import SWEEP,FULL_SWEEP
    from modules.hotel.hotel_motion import pan_standing,task_strokes,moving_task
    from modules.hotel.hotel_city import scan_stuck
    from modules.recovery import incidents
    if getattr(ctx,'hotel_zone_check',None)!=key:
        incidents.signal(ctx,'same_page',frame=frame,target_valid=False)
        ctx.hotel_zone_check=key
        ctx.hotel_zone_angle=0
        ctx.note(f'第{index}房 · 进场未触发，转镜查沙漏或战斗；不按钩索')
    if ctx.hotel_zone_angle<FULL_SWEEP:
        anchor=task_strokes(frame)
        def scan(f):
            return (hotel_pointer.locked(ctx,f,quick=True) and hotel_pointer.moving_clear(f)
                    and moving_task(f,anchor) and not interaction(f))
        delta=min(SWEEP//2,FULL_SWEEP-ctx.hotel_zone_angle)
        moved=pan_standing(ctx,scan,-delta,reached=lambda f:glass_center(f) is not None)
        ctx.hotel_zone_angle+=abs(moved)
        if moved:
            return
    if ctx.hotel_zone_angle>=FULL_SWEEP:
        return scan_stuck(ctx,index,frame,purpose='进场')
    return wait_missing(ctx,frame,'进场扫描后未见本房沙漏、战斗或可恢复菜单')


def approach_hourglass(ctx,*,expected=None,visible=None):
    """本房判页能交接现成的任务和位置，只有目标不在范围时才靠近。"""
    from modules.hotel.hotel_room import location,start_control
    info=None
    if visible is not None and ctx.focus_epoch==getattr(ctx,'hotel_dispatch_epoch',None):
        place=location(visible)
        actual=getattr(ctx,'hotel_dispatch',None)
        if place and actual and actual.kind in ('沙漏','进场') and actual.room==place[2]:
            info=(*place,'与目标交互后开启战斗')
    if not info:
        visible=None
        info=stable(ctx,task,frames=1)
    insist(info and info[-1]=='与目标交互后开启战斗' and (not expected or info[:4]==expected),
           '尚未出现开启战斗任务')
    idx=info[2]
    begin,scope=ctx.journal.begin,ctx.focus_epoch
    def ready(seconds,*,probe=True,sample=None):
        """同一沙漏前只读 F 控件，临按另取新图。"""
        epoch=ctx.focus_epoch
        def match(f):
            return info[:4] if start_control(f) else None
        seen=(match(sample) if sample is not None else
              stable(ctx,match,seconds=seconds,frames=1,probe=probe))
        if seen and epoch==ctx.focus_epoch:
            ctx.hotel_glass_ready=(ctx.journal.seq,epoch,seen)
            return True
        return False
    name='hourglass_'+str(idx)
    # 与外层共用本房无进展计时。镜头转过、靠近了一步、上层重判页，都不重置计时。
    j=ctx.journal
    origin_id=(begin,idx,(j.receipt('city_rejoin') or {}).get('n'),
               (j.receipt('rematch_'+str(idx)) or {}).get('n'),(j.receipt('unstick_'+str(idx)) or {}).get('n'))
    if getattr(ctx,'hotel_glass_scope',None)!=origin_id:
        ctx.hotel_glass_scope=origin_id
        ctx.hotel_glass_limit=time.monotonic()-ctx.focus_waited+30.
    deadline=ctx.hotel_glass_limit
    for attempt in range(6):
        ctx.check()
        if (ctx.focus_epoch,ctx.journal.begin)!=(scope,begin):
            from modules.hotel.hotel_pages import Switched
            raise Switched('靠近沙漏期间窗口或原局变化，重新读房')
        if not attempt and not ctx.journal.pending and ready(.55,sample=visible if visible is not None else ctx.hotel_last_frame):
            return idx
        def origin(frame):
            """原任务或已靠近后回读到的同一个 F。"""
            if (ctx.focus_epoch,ctx.journal.begin)!=(scope,begin):
                from modules.hotel.hotel_pages import Switched
                raise Switched('靠近沙漏时现场变化，保留实际移动重新核房')
            return info if glass_task(frame,info) else None
        def aligned(frame):
            """只凭本房任务与近处沙漏标识同时确认，不走向其他房门。"""
            return origin(frame) and hourglass(frame)
        # 近沙漏全速 0.88 秒可能穿过范围。只有刚越过已定位的目标才沿原路找回，不能无依据后退。
        j=ctx.journal
        expired=False
        back='recover_glass_'+str(idx)
        original=(not j.pending and j.last and j.last['state']=='确认' and j.last['step']==name and
                  getattr(ctx,'hotel_glass_step',None)==(j.seq,ctx.focus_epoch,name))
        def passed(f):
            """近标确实不再可见且当前房一致才后退；远处目标仍在时优先重新对准。"""
            return bool(origin(f) and not interaction(f) and glass_center(f) is None and not fight_mark(f,info))
        # 本段刚确认同房且实物仍在时，无需先用多帧证明它没有消失。此图不提供新一步行走许可。
        sighted=vision.current_frame(ctx) if original else None
        if j.pending==back or (original and (sighted is None or glass_center(sighted) is None)
                              and stable(ctx,lambda f:True if passed(f) else None,seconds=.45,probe=True)):
            ctx.note(f'第{idx}房 · 沿来路退至沙漏交互范围')
            walk_to_prompt(ctx,back,origin,passed,limit=.34)
        else:
            mark=None
            if not j.pending:
                sight=face_glass(ctx,info,deadline)
                if sight:
                    # 转向末帧已核同一任务和交互。不再截第二张规划图，临按仍由看护独立取图。
                    mark,current,prompt=sight
                    if (ctx.focus_epoch,ctx.journal.begin)!=(scope,begin) or ctx.focus_pending.is_set():
                        from modules.hotel.hotel_pages import Switched
                        raise Switched('靠近沙漏时现场变化，重新读房')
                    if prompt:
                        ctx.hotel_glass_ready=(j.seq,scope,info[:4])
                        return idx
                else:
                    current=ctx.diagnostic_frame()
                    if ready(.55,sample=current):
                        return idx
                if not mark and current is not None:
                    # 靠近途中自动开战，F 已消失。同帧仅在失去沙漏目标时补读。
                    from modules.hotel.hotel_battle import fight_clock
                    if fight_clock(current):
                        from modules.hotel.hotel_pages import Switched
                        ctx.note(f'第{idx}房 · 倒计时已起，按当前画面转战斗，不再寻找沙漏')
                        raise Switched('本房已自动开战')
                near_target=not mark and (sight is not None or aligned(current))
                blocked=interaction(current)
                expired=time.monotonic()-ctx.focus_waited>=deadline
                if expired and near_target and not blocked and getattr(ctx,'hotel_glass_final',None)!=origin_id:
                    # 本房搜索时限不续期。最后一张已定位的实物只衔接一次受控短步，未靠近仍走原脱困。
                    ctx.hotel_glass_final=origin_id
                    ctx.note(f'第{idx}房 · 到时已对准沙漏，按实物短步靠近')
                elif expired:
                    from modules.recovery import incidents
                    from modules.hotel.hotel_pages import Switched
                    from modules.hotel.hotel_city import pause_wall
                    incidents.signal(ctx,'same_page',frame=current,target_valid=bool(near_target or mark))
                    if pause_wall(ctx,idx,zone=True):
                        raise Switched('查找开战目标到时，转原房脱困')
                    insist(False,'开战目标未出现，已交现场重新定位')
                if not mark and not near_target and not blocked:
                    continue
                if blocked:
                    # 已出现交互就原地补读。不要让“有 F 不准再走”与重复定位互相否决。
                    if ready(1.5,probe=False):
                        return idx
                    continue
            def toward(f):
                """远处双读同一房内战斗标志，近处保留已验证的沙漏标识，禁止发出任何无目标步行。"""
                if not mark:
                    return aligned(f)
                fresh=fight_mark(f,info)
                if not same_marker(fresh,mark):
                    return False
                # 搜索命中并不意味着人物仍正对沙漏，按实际高度重算偏肩方向。
                if abs(fresh.x-(891 if fresh.y<300 else 923))>84:
                    return False
                return 1.32 if fresh.y>215 else .54
            ctx.note(f'第{idx}房 · 靠近已标记沙漏')
            # 远距只按住 W 连续走，出现交互马上退出；近处沿用三成秒的惯性控制。
            white=pale_glass(current) if not mark and not j.pending else None
            # 银白沙漏远景实测高约150，近距沿用小步，途中遇到 F 直接松键。
            length=(1.32 if mark.y>215 else .54) if mark else (.91 if white and white[2]<205 else .31)
            if not j.pending and expired:
                length=min(length,.31)
            walk_to_prompt(ctx,name,origin,toward,limit=length,near=mark is None)
        # 接近途中尚无 F 是正常观察，末步仍缺才报告超时。
        latest=ctx.hotel_last_frame
        # 到时才对准的最后一步按末步回读。不能用刚松键时尚未亮起的 F 直接判脱困。
        final=expired or attempt==5
        if ready(1.1,sample=latest) or ((final or interaction(latest)) and ready(1.1,probe=not final)):
            ctx.note(f'第{idx}房 · 已进入开启战斗范围')
            return idx
    insist(False,'沙漏前交互仍未稳定')
