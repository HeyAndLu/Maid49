"""退房导航。先核实末房已胜利，只跟踪白色退出图标和“退房离店”门牌。"""
from modules.control.vision import position
from modules.hotel import hotel_pointer,hotel_layout as layout
import time
import cv2
import numpy as np
from modules.hotel import hotel_vision as vision
from modules.combat import combat_tool
from modules.hotel.hotel_actions import stable,confirm,follow_door
from modules.hotel.hotel_session import insist
from modules.hotel.hotel_lobby import readable
from modules.hotel.hotel_motion import Route,pan_standing,pan_amount,short_move,interaction,same_marker,marker_y
from modules.hotel.hotel_motion import past_reward,blocking_prompt
from modules.hotel.hotel_room import turn_reference,same_task
from modules.hotel.hotel_camera import SWEEP,FULL_SWEEP
from modules.hotel.hotel_doors import Door
from modules.hotel.hotel_checkout import terminal,objective,interaction_label,registered_exit

def alignment(door):
    """退房门近时画面偏移放大。只控制行走，实际交互必须另见退房提示。"""
    if door.y<245:
        # 同一门牌由 x770 上升到 x724，角色已在门前，应延续靠近直到交互出现。
        return min(224,max(130,round(door.size*5.7)))
    return 109 if door.size>=26 else 90

def arrows(frame,area=None):
    """按白色开口方框和左向箭头查候选，只返回图标中心与高度。不会靠亮色物体发出按键。"""
    # 上限 81 高、宽高比 1.4。给完整轮廓预留半个图标，边界上的中心也纳入搜索。
    left,top,right,bottom=area or position.expand((116,2,1815,670))
    x0,y0,x1,y1=max(0,left-60),max(0,top-44),min(1920,right+60),min(1080,bottom+44)
    # 首领后退出图标实测 38×35，两部分相隔约 4 像素。以 5 像素核合并，按原未膨胀笔画复核。
    mask=cv2.inRange(frame[y0:y1,x0:x1],(163,163,163),(255,255,255))
    stats=cv2.connectedComponentsWithStats(cv2.dilate(mask,np.ones((5,5),np.uint8)))[2][1:]
    found=[]
    for x,y,w,h,n in stats.tolist():
        if x<=0 or y<=0 or x+w>=x1-x0 or y+h>=y1-y0:
            continue
        if not (19<=h<=81 and .85<=w/h<=1.4 and .38*w*h<n<.92*w*h):
            continue
        p=cv2.resize(mask[y:y+h,x:x+w],(38,35),interpolation=cv2.INTER_AREA)>95
        # 真图标上下横画、右竖与左箭头四块白笔画占比约三分之一，左上左下均空。
        if min(a.mean() for a in (p[:8,12:],p[-9:,12:],p[:,26:],p[8:27,:17]))<.16:
            continue
        if max(p[:8,:10].mean(),p[25:,:10].mean())>.09:
            continue
        cx,cy=x0+x+w//2,y0+y+h//2
        if left<=cx<=right and top<=cy<=bottom:
            found.append((cx,cy,h))
    return found

@vision.frame_value
def sign(frame):
    """标志必须有紧邻的完整门名，不把左上 Esc 或中央 F 当门方向。"""
    options=[]
    def exit_text(readings):
        # 同帧已见独立开口箭头。相似名只供寻路，互动时仍独立核对真实退房 F。
        from modules.recovery.ocr_review import closest_text
        for raw,score in readings:
            text=layout.word(raw)
            if (readable(score) and 3<=len(text)<=6 and not any(
                    w in text for w in ('领取','取消','购买','支付','终止','是否','未'))
                    and closest_text(text,('退房离店','住宿激励','领取奖励','退出战斗'),
                                     expected='退房离店')=='退房离店'):
                return True
        return False
    for x,y,h in arrows(frame):
        dx=round(h*1.56)
        # 屏缘只裁外部留白，图标和门名仍须同时完整。
        left,right=max(0,x-dx),min(frame.shape[1],x+dx)
        # 实测文字中心在下方约 1.22 倍图标高度，1.1 为全模块的门牌追踪坐标约定。
        words=vision.words_at(frame,*[(max(0,x-round(h*r)),y+round(h*.66),min(frame.shape[1],x+round(h*r)),y+round(h*1.82))
                                       for r in (1.53,1.38)])
        # 其他文字刚好出现在下缘时收紧底部，只接受复读到的完整四字。
        if not exit_text(words):
            words=vision.words_at(frame,(left,y+round(h*.72),right,y+round(h*1.52)))
        # 距离较远时退房箭头只有 25 像素高。收紧至白字所在的同一横带，放大后
        # 复核四字，避免单次漏读让搜索从中央门牌继续扫过整面墙。
        if h<=36 and not exit_text(words):
            local=frame[y+round(h*.78):y+round(h*1.66),left:right]
            if local.size:
                larger=cv2.resize(local,None,fx=2,fy=2,interpolation=cv2.INTER_CUBIC)
                height,width=larger.shape[:2]
                words=vision.words_at(larger,(1,1,width-1,height-1),(4,2,width-4,height-2))
        if exit_text(words):
            options.append(Door('退房离店',x,y+round(1.1*h),h))
    return options[0] if len(options)==1 else None

def visible(frame,door):
    """路线已核实同帧末房指引和路过条件，退房行仍优先于远门。"""
    if interaction_label(frame):
        return False
    current=sign(frame)
    return current if same_marker(current,door) else None

def inspect_exit(frame,past=None):
    """先看退房行，已关回的原礼盒允许沿门通过。"""
    if not objective(frame):
        return None
    if interaction_label(frame):
        return '到达',None
    # F 已亮先补读眼前一行。远处箭头可能已从屏幕上方移出，不能再按无标绕圈。
    if blocking_prompt(frame,past):
        return '提示待复核',None
    d=sign(frame)
    if d:
        return '门牌',d
    point=distant(frame)
    return ('远门',point) if point else ('搜索',None)

@vision.frame_value
def distant(frame):
    """已胜末房中的蓝色门框只引导移动。近处牌头可超出窗口，不能要求它保持远门比例。"""
    left,top,right,bottom=position.expand((90,32,1830,833))
    view=frame[top:bottom,left:right]
    light=cv2.inRange(view,(140,117,100),(255,255,255))
    light[cv2.subtract(view[:,:,0],view[:,:,2])<22]=0
    joined=cv2.morphologyEx(light,cv2.MORPH_CLOSE,np.ones((5,3),np.uint8))
    # 靠近奖励时门头在画面外，人物和 F 横条切断拱门，仍能看到高亮的竖柱。
    # 只取同一窄列连续跨越多段的蓝边。礼盒的横向亮弧和人物身上离散高光不作门柱。
    uprights=cv2.morphologyEx(light,cv2.MORPH_CLOSE,np.ones((13,1),np.uint8))
    uprights=cv2.morphologyEx(uprights,cv2.MORPH_OPEN,np.ones((85,1),np.uint8))
    pillars=[]
    for x,y,w,h,_ in cv2.connectedComponentsWithStats(uprights)[2][1:].tolist():
        if h>=344 and w<h*.63 and y<view.shape[0]*.57:
            pillars.append((x+left,y+top,w,h))
    if pillars:
        x,y,w,h=max(pillars,key=lambda v:v[3])
        group=[v for v in pillars if abs(v[0]+v[2]/2-x-w/2)<h*.98 and v[3]>=.55*h]
        a=min(v[0] for v in group)
        b=max(v[0]+v[2] for v in group)
        if b-a>=max(12,h*.038):
            return (a+b)//2,y+h//2,h
    options=[]
    nearby=[]
    for x,y,w,h,_ in cv2.connectedComponentsWithStats(joined)[2][1:].tolist():
        # 近门左侧玻璃门展开，靠近时底部被人物挡住，用门楣和立柱追踪，避免转开重扫。
        if 235<=h and .15*h<=w<=1.37*h and w>=68:
            grid=cv2.resize(light[y:y+h,x:x+w],(24,32),interpolation=cv2.INTER_AREA)
            pillar=float((grid[:25].max(1)>85).mean())
            arch=float((grid[:13].max(0)>72).mean())
            if pillar>.79 and arch>.56 and grid.mean()>22:
                nearby.append((x+left,y+top,w,h))
        if not (44<=h<=740 and .24*h<=w<=.96*h) or x+w>=right-left or y+h>=bottom-top:
            continue
        # 远门 43×75，实景中墙灯大部分实心，绝对高度会随朝向和距离改变。
        grid=cv2.resize(light[y:y+h,x:x+w],(20,32),interpolation=cv2.INTER_AREA)
        lines=[float((grid[3:30,a:b].max(1)>75).mean()) for a,b in [(0,5),(15,20)]]
        base=float((grid[25:].max(0)>75).mean())
        middle=grid[7:25,5:15].mean()/255
        if min(lines)>.58 and base>.59 and (middle<.57 or h>=212 and middle<.87):
            # 蓝发在两个宽带里行行都有亮点，却没有门框上下相接的立柱。
            # 把所有大小的候选归一到同一网格，允许立柱轻斜；保留远处很小但真实的出口。
            upright=cv2.dilate((grid>75).astype(np.uint8),np.ones((1,3),np.uint8))
            columns=upright[3:30].mean(axis=0)
            if max(columns[:5].max(),columns[-5:].max())<.68:
                continue
            options.append((x+left+w//2,y+top+h//2,h))
    if nearby:
        # 同一扇门的门页与主框可能分开，只合并相邻的蓝色竖框。
        a=min(q[0] for q in nearby)
        b=max(q[0]+q[2] for q in nearby)
        x,y,w,h=max(nearby,key=lambda q:q[3])
        if b-a<1.55*h:
            return (a+b)//2,y+h//2,h
    return options[0] if len(options)==1 else None

def heading(height,fine=False):
    """近门已能看见门楣和立柱，按角色偏肩方向靠近；只作通行控制。"""
    # 门框高于约半个窗口时，角色肩宽的遮挡会使门框中心在左右两柱间跳动。
    # 错过交互后约半个肩宽再试步，仍在整个门框搜索范围内取实测位置。
    return (873,130 if fine else 260) if height>=344 else (873,185) if height>206 else (928,112)


def _frame_step(height,fine=False):
    """按实见门框高度缩短末步。原 0.36 秒一步后，退房提示在临按时已消失。"""
    if height>=344:
        # 沿用近门柱判据。门柱超过两倍近门高度时只走原步长的三分之一。
        # 首次接近仍走正常短步。交互闪现而未按出时，用一半的步长找回触发范围。
        step=.12 if height>=2*344 else .18
        return step*.5 if fine else step
    return 1.48 if height<110 else .92 if height<155 else .53 if height<330 else .36


def _aim_exit(ctx,check,delta,kind):
    """对准可见的退房门。只有两段之间未走动、未切窗、未转向别处时才借用实际位移。"""
    from modules.recovery import run_trace
    track=ctx.hotel_exit_approach
    journal=ctx.journal
    def anchor():
        return journal.begin,journal.seq,ctx.focus_epoch,ctx.delivered,ctx.camera_segments
    last=track.get('last_pan')
    before=anchor()
    prior=last[1] if last and last[0]==before else 0
    requested=delta
    # 连续计划为 +1500、-1323、+1500。中途收镜常只走了六小段。
    # 反向时按上一段实发量减半，不沿用被取消的余量。70 是控制器精调的一小步，
    # 只作缩小幅度的下限，不放大原本更小的调整，也不作为任何画面识别门槛。
    if prior*delta<0:
        cap=max(70,abs(prior)//2)
        delta=max(-cap,min(cap,delta))
    moved=pan_standing(ctx,check,delta)
    after=anchor()
    if moved and before[:-1]==after[:-1]:
        track['last_pan']=(after,moved)
    elif before!=after:
        track.pop('last_pan',None)
    run_trace.event(ctx,'流程',{'类型':'退房转镜',
        '检查结果':f'退房{kind} · 前段实发 {prior} · 计划 {requested} · 本次 {delta} · 实发 {moved}'})
    return moved


def approach_frame(ctx,point,same,step,past=None,*,sweep_key=None,fine=False):
    """远处只看到门框时先转镜或短移，交互出现即停。真正离店仍需完整退房 F。"""
    x,_,height=point
    epoch=ctx.focus_epoch
    center,tolerance=heading(height,fine)
    error=x-center
    ctx.log(f'末房蓝色门框 · 横向 {x} 高 {height} · 仅寻路')
    if abs(error)<=tolerance:
        def aligned(f):
            if blocking_prompt(f,past) or not same(f) or interaction_label(f):
                return False
            actual=sign(f)
            if actual:
                return .42 if abs(actual.x-879)<=alignment(actual) else False
            mark=distant(f)
            if mark:
                aim,span=heading(mark[2],fine)
                if abs(mark[0]-aim)<=span:
                    return _frame_step(mark[2],fine)
            return False
        near=height>=344
        ctx.note('末房 · 近门短步，见交互即停' if near else '末房 · 按可见的蓝色门框靠近')
        # 初判和临按取较短者。已经到达就交回真实 F，未发步行不得确认。
        moved=short_move(ctx,step,aligned,'forward',_frame_step(height,fine),pass_existing=past is not None,
                         detail='末房近门短移' if near else '末房远门短移',
                         arrived=lambda f:interaction_label(f) and same(f))
        if not moved:
            return None
        # 贴门短步刚松开时 F 行一闪而过。复用门牌寻路的停稳时间再交还，避免误判已到并前后摆动。
        ctx.wait(.18 if near else .09)
        insist(stable(ctx,lambda f:same(f) or None,frames=1,seconds=4),'向门框短移后等待原结算目标')
        confirm(ctx,step,'末房步行后结算指引仍在')
        return True
    anchor=turn_reference(ctx.hotel_last_frame)
    def turning(f):
        if (ctx.focus_epoch!=epoch or not hotel_pointer.locked(ctx,f) or not combat_tool.clear(f)
                or blocking_prompt(f,past) or interaction_label(f) or not (same_task(f,anchor) or same(f))):
            return False
        mark=distant(f)
        if not mark or sign(f):
            return False
        aim,span=heading(mark[2],fine)
        return (mark[0]-aim)*error>0 and abs(mark[0]-aim)>span
    # 近门沿用同一门牌的短转倍率。越过中线时减半，跨步、跨焦点或门高突变后不继承。
    j=ctx.journal
    scope=(j.begin,j.seq,epoch)
    previous=getattr(ctx,'hotel_frame_turn',None)
    delta=round(error*2.25) if height>=344 else round(error*3.2) if height>206 else round(pan_amount(x,center)*.83)
    # 贴门同向多段只消掉很小的偏差。仍在同一侧且未收进原七成时，
    # 沿用下方门牌转向倍率。限于一次受控转镜，避免再拆出 80 计数的小段。
    if (height>=344 and previous and previous[0]==scope and previous[2]>=344
            and .70*height<=previous[2]<=1.38*height
            and previous[1]*error>0 and abs(error)>=.70*abs(previous[1])):
        delta=round(error*4.5)
    limit=1500 if height>=344 else 1580 if height>206 else 4200
    delta=max(-limit,min(limit,delta))
    if (previous and previous[0]==scope and .70*height<=previous[2]<=1.38*height
            and previous[1]*error<0):
        delta=round(delta*.5)
    moved=_aim_exit(ctx,turning,delta,'门框')
    if moved and sweep_key is not None:
        ctx.hotel_exit_turn=(sweep_key,epoch,moved)
    ctx.hotel_frame_turn=(scope,error,height) if moved else None
    ctx.wait(.11)
    return False

def follow_exit(ctx,*,visible=None):
    """接续退房已发移动。亮键出现前只准转向或步行。退出只交给独立的 leave。"""
    j=ctx.journal
    same_dispatch=(visible is not None and visible is ctx.hotel_last_frame
                   and getattr(ctx,'hotel_dispatch_epoch',None)==ctx.focus_epoch and ctx.hotel_window_ok())
    place=registered_exit(ctx,visible) if same_dispatch else None
    if not place:
        same_dispatch=False
        place=stable(ctx,lambda f:registered_exit(ctx,f),seconds=5,frames=1)
    insist(place,'尚未看到原登记末房结算任务')
    idx=place[2]
    terminal(ctx,idx)
    def same(frame):
        return registered_exit(ctx,frame)==place
    WALK=f'walk_{idx}_退房离店'
    BACK=f'back_{idx}_退房离店'
    SIDE=f'side_{idx}_退房离店'
    checked_gift=same_dispatch and not j.pending
    if j.pending in (WALK,BACK,SIDE):
        # 上方刚从原窗读到同一末房的结算指引，此处仅核同名已发动作，不能回到普通门。
        confirm(ctx,j.pending,'末房后移后结算指引仍在' if j.pending==BACK else '末房步行后结算指引仍在')
    insist(not j.pending,'退房导航前尚有未决动作')
    # 无标时沿用原有完整门牌的步行凭据。单凭蓝框短步不扩大无标后退权限。
    advances=any(r['result'] not in ('末房远门短移','末房近门短移') for r in j.issued(WALK))
    retreats=len(j.issued(BACK))
    facing=-1
    missing=0
    # 遇到每次只转一小段的情况。无标时每次约 60 度，另给对准、重找及落地观察留余量。
    # 前进按本轮有限巡路与当前页面判断。后移最多 2 次，已经发出的角度单独累计。
    sweep_key=(j.begin,idx,(j.prior or {}).get('n'))
    if getattr(ctx,'hotel_exit_sweep',None)!=sweep_key:
        ctx.hotel_exit_sweep=sweep_key
        ctx.hotel_exit_swept=0
    swept=ctx.hotel_exit_swept
    previous_error=None
    started=time.monotonic()-ctx.focus_waited
    def movement():
        """只在原房、原窗、原方向且没有后续输入时，才可沿刚走过的方向收步。"""
        return j.begin,idx,ctx.focus_epoch,(j.prior or {}).get('n'),ctx.delivered,ctx.camera_segments
    settled=None
    # 最后一段仍须检查已取得的落地图，不能丢掉刚亮起的退房行。
    for turn in range(25):
        if turn==24 and settled is None and swept<FULL_SWEEP:
            break
        ctx.check()
        epoch=ctx.focus_epoch
        def ready(frame):
            return inspect_exit(frame,past_reward(ctx,idx)) if same(frame) else None
        # 分派图只在原窗原位置承接一次，转镜后必须重新定位。
        seed=visible if not turn and same_dispatch else settled
        settled=None
        state=ready(seed) if (seed is not None and seed is ctx.hotel_last_frame and
                              epoch==(ctx.hotel_dispatch_epoch if not turn else ctx.hotel_read_epoch)) else None
        if not state:
            checked_gift=False
            state=stable(ctx,ready,frames=1,seconds=3)
        insist(state,'末房目标已变化')
        if ctx.focus_epoch!=epoch:
            previous_error=None
            continue
        # 正常找门转到新方向或走近亮起 F 后，也要先看清刚入画的激励目标。
        from modules.hotel.hotel_reward_route import approach
        # 已办结且原奖励行仍在时只需找门，避免每段转镜反复识字、核价。
        known=past_reward(ctx,idx)
        if (not (not turn and checked_gift) and (known is None or state[0]=='提示待复核')
                and approach(ctx,ctx.hotel_last_frame,place)):
            return True
        kind,door=state
        past=past_reward(ctx,idx)
        if kind=='提示待复核' and past is not None:
            # 走到原礼盒后，本轮刚从有效关回记录绑定了奖励行。复用眼前同一张图。
            kind,door=inspect_exit(ctx.hotel_last_frame,past) or state
        scope=(j.begin,idx,epoch)
        track=getattr(ctx,'hotel_exit_approach',None)
        if not track or track['scope']!=scope:
            track=ctx.hotel_exit_approach=dict(scope=scope,height=0,gap=1920,
                                              since=time.monotonic()-ctx.focus_waited,
                                              arrived=None,backed=None,fine=False,stuck=None)
        if kind in ('到达','提示待复核'):
            # 只对这一次真实近步登记交互。按键前行消失，交回当前方向收步。
            token=movement()
            if kind=='到达':
                track['stuck']=None
            if (kind=='到达' and getattr(ctx,'hotel_exit_near_step',None)==token
                    and track['arrived']!=token):
                track.update(arrived=token,since=time.monotonic()-ctx.focus_waited)
            return
        if kind=='搜索' and swept>=FULL_SWEEP:
            # 末次转镜后的新图仍无门牌、门框或交互。接管后不能让调用方继续按退房 F。
            from modules.hotel.hotel_city import scan_stuck
            return scan_stuck(ctx,idx,ctx.hotel_last_frame,purpose='退房')
        if turn==24:
            if swept>=FULL_SWEEP and door:
                ctx.hotel_exit_swept=0
                return True
            break
        if door and swept:
            swept=ctx.hotel_exit_swept=0
        if kind=='远门':
            missing=0
            previous_error=None
            now=time.monotonic()-ctx.focus_waited
            token=movement()
            passed=track['arrived']==token
            # 每段转镜后重新判断朝向。不能用前一面门板的收步记录拦住当前实见的退房行。
            if passed:
                track['fine']=True
            aim,span=heading(door[2],track['fine'])
            gap=max(0,abs(door[0]-aim)-span)
            if door[2]>track['height'] or gap<track['gap']:
                track.update(height=max(door[2],track['height']),gap=min(gap,track['gap']),since=now)
            stalled=now-track['since']>=30
            if stalled:
                # 同一画面不能靠等字改变距离。先交公共纠错，再用实物转向或换位，沿用本轮寻路预算。
                from modules.recovery import incidents
                incidents.signal(ctx,'same_page',frame=ctx.hotel_last_frame,target_valid=False)
                ctx.note('末房 · 门框无进展，按当前门柱重定位')
                track.update(since=now,fine=True)
                ctx.hotel_frame_turn=None
            # 本段前移之后没有再转镜、没有其它动作才可退。每个实际朝向仅退一次，防止前后摆动。
            direction=ctx.camera_segments
            if (door[2]>=344 and getattr(ctx,'hotel_exit_near_step',None)==token
                    and (passed or stalled) and track['backed']!=direction
                    and not j.issued('checkout') and not j.pending):
                def back_here(f):
                    mark=distant(f)
                    return bool(movement()==token and mark and mark[2]>=344 and same(f)
                                and not sign(f) and not interaction(f) and not interaction_label(f))
                ctx.note('末房 · 退房行暂失，沿近门原路收步' if passed else '末房 · 沿原路短退重定位')
                moved=short_move(ctx,BACK,back_here,'backward',.06 if passed else .12,detail='末房近门收步',
                                 arrived=lambda f:interaction_label(f) and same(f))
                if moved:
                    ctx.wait(.18)
                    insist(stable(ctx,lambda f:same(f) or None,frames=1,seconds=4),'近门短退后等待原结算目标')
                    confirm(ctx,BACK,'末房后移后结算指引仍在')
                    retreats+=1
                    track.update(backed=direction,height=0,gap=1920,since=time.monotonic()-ctx.focus_waited)
                settled=ctx.hotel_last_frame
                continue
            # 不能让一张新的 W 回执清空原地受阻证据。近门已回正并后退，仍无改善再错开门扇。
            def unchanged(a,b):
                return bool(a and b and position.near(*a[:2],*b[:2]) and abs(a[2]-b[2])<=position.RADIUS)
            stuck=track['stuck']
            if stuck and (stuck[0]!=direction or not unchanged(door,stuck[1])):
                stuck=track['stuck']=None
            if (door[2]>=344 and not gap and not j.pending and not j.issued('checkout')
                    and (stuck or stalled and track['backed']==direction)):
                # 只对同一姿态换位。仍没有位移时改走相反一侧，两侧都没有效果交公共定位。
                if stuck and stuck[2]==2:
                    from modules.hotel.hotel_pages import wait_missing
                    wait_missing(ctx,ctx.hotel_last_frame,'退房门两侧短移均无变化，复查门牌与交互')
                    return True
                side=('right' if door[0]>=aim else 'left') if not stuck else (
                    'left' if stuck[3]=='right' else 'right')
                def free_side(f):
                    return bool(movement()==token and same(f) and not sign(f) and not interaction(f)
                                and not interaction_label(f) and unchanged(door,distant(f)))
                ctx.note('末房 · 原地受阻，沿当前门柱短移换位')
                start_seq=j.seq
                try:
                    moved=short_move(ctx,SIDE,free_side,side,.12,detail='末房门柱旁换位 '+side,
                                     arrived=lambda f:interaction_label(f) and same(f))
                finally:
                    # 只计本次实发的侧移。落地回读可能中断，不能让原票续查后重新走同一侧。
                    # 这里不确认到达，原朝向、原房、准备与发出相邻才消费该方向的试步。
                    sent=j.pending_send
                    prior=j.origin(SIDE,current=False)
                    if (sent and prior and sent['step']==SIDE and prior['n']>start_seq
                            and ctx.focus_epoch==epoch and ctx.camera_segments==direction
                            and j.active and j.begin==scope[0]):
                        track.update(stuck=(direction,door,2 if stuck else 1,side),
                                     since=time.monotonic()-ctx.focus_waited)
                if moved:
                    # 同一门框松键后的首帧可能仍在起步动画内。只在实发换位后给镜头一次落地间隔。
                    ctx.wait(.18)
                    insist(stable(ctx,lambda f:same(f) or None,frames=1,seconds=4),'末房换位后等原结算目标')
                    confirm(ctx,SIDE,'末房步行后结算指引仍在')
                settled=ctx.hotel_last_frame
                continue
            moved=approach_frame(ctx,door,same,WALK,past,sweep_key=sweep_key,fine=track['fine'])
            if moved is not False:
                if moved and door[2]>=344 and ctx.focus_epoch==epoch:
                    ctx.hotel_exit_near_step=movement()
                    # 两根立柱已撑满大半屏，首步后直接按近门精度微调，避免下一步越过交互区。
                    if door[2]>=2*344:
                        track['fine']=True
                # 未发就看见 F 也要把当前原图交回，不能补发前进。
                settled=ctx.hotel_last_frame
            continue
        if door:
            missing=0
            # 前进前 Route.ready 会在新帧完整复读门名与任务，转向前 turnable 会复查同一图标。
            # 不再在两者之前额外重读一遍完整门名，避免淡出帧反复取消同一小段。
            ctx.log('末房退房门牌 '+str(door))
            error=door.x-879
            # 远标 x=954，距路线轴 75，多次停在中心又离开。远段交给跟踪器边走边调。
            # 只按同帧门牌的实际远近控制起步，F 另验。
            if abs(error)<=alignment(door):
                # 有四段短移仅约0.15至0.42秒。门仍清楚、F尚未出现时，
                # 历史短移次数不能否决新图的同门定位。使用本轮24段预算与逐帧看护。
                ctx.note('末房 · 沿退房门牌靠近')
                follow_door(ctx,WALK,Route(ctx,idx,door))
                ctx.wait(.18)
                insist(stable(ctx,lambda f:idx if same(f) else None,frames=1,seconds=5)==idx,'退房走近后未证实原目标')
                confirm(ctx,WALK,'末房步行后结算指引仍在')
                advances=True
                continue
            facing=1 if error>0 else -1
            # 末房直接用大幅搜索的节奏对准，门牌在两侧反复越过中心。改回原控制器的细分步幅。
            # 出现反向误差时再减半，且每个小段后都要重新看位置，不沿原方向追过头。
            reversal=previous_error is not None and previous_error*error<0
            # 退房标和前景钩索相邻。首段按近门的实际偏差试探，重新取图后只追已认出的退房标。
            cap=min(1580,max(248,round(abs(error)*(3.2 if door.y<275 else 4.5))))
            # 原倍率在限幅前应用，两个方向都会撞上同一上限。换向后对实际计划量减半。
            delta=max(-cap,min(cap,round(pan_amount(door.x,879)*.90)))
            if reversal:
                delta=round(delta*.5)
            previous_error=error
        else:
            # 已靠近出口时，极近的退房箭头可能在画面顶边外。先退开一小段找回同一图标。
            # 仅限本局真实落点后，无任何交互和新提示。未发现门牌不准连续向前。
            missing+=1
            # 已关礼盒旁有明确遮挡时仍可退开一次。满圈无目标已在上方交给原生脱困。
            occluded=past is not None and not retreats and time.monotonic()-ctx.focus_waited-started>=20
            if occluded or advances and retreats<2 and missing>=(1 if not retreats else 5):
                def clear(frame):
                    """侧身贴门但看不到门牌时才允许后移，绝不代替 F。"""
                    return bool(hotel_pointer.locked(ctx,frame) and same(frame)
                                and not blocking_prompt(frame,past if occluded else None)
                                and not interaction_label(frame) and not sign(frame) and not distant(frame))
                if stable(ctx,lambda f:idx if clear(f) else None,seconds=1.4,probe=True)==idx:
                    ctx.note('末房 · 退开重取门牌')
                    short_move(ctx,BACK,clear,'backward',.59,pass_existing=occluded)
                    ctx.wait(.27)
                    insist(stable(ctx,lambda f:idx if same(f) else None,frames=1,seconds=4)==idx,'末房后移后等待核实')
                    confirm(ctx,BACK,'末房后移后结算指引仍在')
                    retreats+=1
                    swept=ctx.hotel_exit_swept=0
                    missing=0
                    continue
            if missing%4==1:
                ctx.log('搜索退房箭头 · 本段 '+str(missing))
            # 只累计无标同向实转，末段用余量，落地后先看实际退房行。
            previous_error=None
            delta=facing*min(SWEEP,FULL_SWEEP-swept)
        # 先认完整结算任务，再用相同笔画校验转镜期间的每一帧，避免在转动中反复读字。
        fresh=ctx.diagnostic_frame()
        if ctx.focus_epoch!=epoch or not same(fresh):
            from modules.recovery import incidents
            incidents.signal(ctx,'motion',frame=fresh,target_valid=False)
            previous_error=None
            continue
        # 旧帧没看到的完整退房门或当前交互已出现，先交回分流，不能当作已排除的背景。
        if interaction_label(fresh) or blocking_prompt(fresh,past) or (not door and (sign(fresh) or distant(fresh))):
            continue
        anchor=turn_reference(fresh)
        prior_turn=getattr(ctx,'hotel_exit_turn',None)
        recall=bool(not door and prior_turn and prior_turn[:2]==(sweep_key,epoch))
        ctx.hotel_exit_turn=None
        if recall:
            delta=-round(prior_turn[2]*.60)
            ctx.log(f'末房 · 退房标暂隐，回看 {delta} 后重读')
        initial=arrows(fresh) if not door else ()
        # 每段仍由原项目控制器拆成更小的动作。门标入画或靠近中心则重新规划。
        def turnable(frame):
            """转镜始终核实本房、锁鼠和交互。标志跨过角色或进入范围由分段检测正常收镜。"""
            if (ctx.focus_epoch!=epoch or not hotel_pointer.locked(ctx,frame) or not combat_tool.clear(frame)
                    or blocking_prompt(frame,past) or interaction_label(frame)):
                return False
            # 原房已绑定，任务笔画受光效影响时再重读完整目标，不为按键发放许可。
            if not same_task(frame,anchor) and not same(frame):
                return False
            # 第一段发送前也核实是否已到，不等累计发送计数大于零才收镜。
            return not reached(frame)
        def reached(frame):
            """同一房内转镜经过退房标属于正常收镜。只有新帧的完整门名才允许下一步走路。"""
            found=arrows(frame)
            if not door:
                return distant(frame) or any(663<x<1111 and not any(position.near(x,y,u,v) and .65*k<=h<=1.55*k
                                   for u,v,k in initial) for x,y,h in found)
            matches=[x for x,y,h in found if abs(y-marker_y(door))<=position.RADIUS
                     and min(door.x,879)-position.RADIUS<=x<=max(door.x,879)+position.RADIUS
                     and .70*door.size<=h<=1.38*door.size]
            return len(matches)!=1 or (matches[0]-879)*error<=0 or abs(matches[0]-879)<=alignment(door)
        if door:
            # 转动后若门牌被临时盖住先反向回看一小段，上次已见的近门不能直接换成大角扫墙。
            amount=_aim_exit(ctx,turnable,delta,'门牌')
            ctx.hotel_exit_turn=(sweep_key,epoch,amount) if amount else None
        else:
            amount=pan_standing(ctx,turnable,delta)
            if not recall:
                swept+=abs(amount)
            ctx.hotel_exit_swept=swept
        ctx.wait(.09)
    insist(False,'末房尚未到交互范围，保留已胜利进度')
