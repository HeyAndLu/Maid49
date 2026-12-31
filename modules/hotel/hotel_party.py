"""旅馆专属阵容识别。默认保留原队，选择侦探时仅在新局协调主控换位。"""
from modules.hotel import hotel_layout as layout
import cv2
import json
from modules.control.vision import position
import numpy as np
import re
from modules.hotel import hotel_vision as vision
from modules.hotel.hotel_actions import stable,click,confirm,click_displayed
from modules.hotel.hotel_session import insist

PARTY=[(35,35,617,105),(660,772,1155,840),(665,912,790,960),(1214,948,1544,1030),(1543,950,1880,1030),(1585,759,1791,842),(31,231,611,281)]
# 仅以这四张可见候选为一组，不要求原本在队的角色出现在这里。
COLUMNS=(161,305,449,593)
LINE=(727,855,963,1071)

def empty_seat(frame,x,key='队伍'):
    """按实机选人页的白色加号判断空位。输入为底栏独立槽中心，十字的竖线与横线之间有空隙。"""
    mark=layout.crop(frame,(x-24,870,x+24,918),key,required=True).min(2)>156
    # 结束后两枚加号均有 4 行长横、3 列长竖、中心 186 个亮点。
    rows=np.count_nonzero(mark[20:29].sum(1)>=27)
    cols=np.count_nonzero(mark[:,20:29].sum(0)>=23)
    return bool(2<=rows<=6 and 2<=cols<=6 and 148<=mark[6:42,5:43].sum()<=242)

def pointer(frame,x,key='队伍'):
    """只认底栏目标空位上方的金色下箭头，不能用站位顺序猜点击会落到哪个角色。"""
    b,g,r=layout.crop(frame,(x-14,827,x+14,852),key,required=True).astype('int16').transpose(2,0,1)
    gold=(r>177)&(g>156)&(b<200)&(r-b>36)
    # 三号槽实测约 17×12，金色像素 77。允许呼吸明暗，不接受整行金边。
    return bool(38<=gold.sum()<=147 and gold[7:23,10:18].sum()>=6)

@vision.frame_value
def seating(frame):
    """用底栏白十字找整排偏移。重叠搜索区须由同排其余槽或同面板给出唯一归属。"""
    nominal=layout.offset(frame,'队伍')
    l,t,r,b=position.expand((LINE[0]-24,870,LINE[-1]+24,918))
    ink=(frame[t:b,l:r].min(2)>156).astype('uint8')
    # 中心有空隙，先找笔画的包围盒，再对原始十字复核。搜索区不能作为落点。
    shapes=cv2.morphologyEx(ink,cv2.MORPH_CLOSE,np.ones((5,5),'uint8'))
    offsets=set()
    for x,y,w,h,_ in cv2.connectedComponentsWithStats(shapes)[2][1:]:
        if not (27<=w<=45 and 23<=h<=45):
            continue
        cx,cy=int(x+w//2+l),int(y+h//2+t)
        for base in LINE:
            if position.near(cx,cy,base,894):
                offsets.add((cx-base,cy-894))
    if nominal is not None:
        offsets.add(nominal)
    candidates={}
    for delta in offsets:
        key=('偏移',*delta)
        free=tuple(i for i,x in enumerate(LINE,1) if empty_seat(frame,x,key))
        if not free and delta!=nominal:
            continue
        arrows=tuple(i for i,x in enumerate(LINE,1) if pointer(frame,x,key))
        if (arrows and (len(arrows)!=1 or arrows[0] not in free)
                or any(layout.crop(frame,(x-17,873,x+17,912),key,required=True).mean(axis=2).std()<15
                       for i,x in enumerate(LINE,1) if i not in free)):
            continue
        priority=(bool(arrows),len(free),delta==nominal)
        candidates.setdefault(priority,{}).setdefault((free,arrows),delta)
    if candidates:
        best=candidates[max(candidates)]
        if len(best)==1:
            (free,arrows),delta=next(iter(best.items()))
            return free,arrows,delta


@vision.frame_value
def team_slots(frame):
    """只判当前阵容页、空位和箭头。满队看预览不依赖首行等级或候选名单。"""
    if layout.crop(frame,(64,50,113,84),'列表栏',required=True).mean()<130 or layout.crop(frame,(347,50,395,84),'列表栏').mean()>108:
        return None
    p=vision.sections(vision.panel(frame,'选角页'),[PARTY[0],(667,330,1255,685)]).safe()
    if (not layout.page_text(frame,p,'选择角色',PARTY[0]) or p.dialog() or p.blocking_notice() or
            p.has('清空','放弃','继续','消耗','是否','覆盖','重置','替换')):
        return None
    return seating(frame)


def minus_mark(frame,x,y):
    """取本帧卡片右上角的圆形减号。满队预览和侦探换位共用，亮边不明时返回未知。"""
    rect=layout.shifted((x-14,y-13,x+14,y+14),(0,0))
    if rect is None:
        return None
    a=layout.crop(frame,rect).mean(axis=2)
    strokes=cv2.connectedComponentsWithStats((a<120).astype('uint8'))[2][1:]
    minus=any(0<u and 0<v and u+w<a.shape[1] and v+h<a.shape[0]
              and w>=10 and w>=2*h and n>=35 for u,v,w,h,n in strokes)
    light=np.count_nonzero(a>213)
    selected=light>=540 and (minus or np.count_nonzero(a[12:16,5:23]<120)>=35)
    return None if not selected and light>356 else bool(selected)


@vision.frame_value
def list_state(frame):
    """首排只服务实际补位和原列回读，已有成员不必全部显示在首排。"""
    seats=team_slots(frame)
    if seats is None:
        return None
    free,arrows,_=seats
    marks=[]
    levels=[]
    offset=layout.offset(frame,'首行')
    if offset is None:
        return (0,)*4,(None,)*4,free,arrows
    for x in COLUMNS:
        marks.append(minus_mark(frame,x+offset[0],135+offset[1]))
    for text,score in vision.words_at(vision.panel(frame,'选角页'),*[(x,244,x+84,274) for x in (64,208,352,496)]):
        levels.append(int(text[3:]) if re.fullmatch(r'Lv\.[0-9]{1,3}',text,re.I) and score>=.60 else 0)
    if len(levels)!=4 or marks.count(True)>4-len(free):
        return None
    return tuple(levels),tuple(marks),free,arrows


def party(frame):
    """底栏满员即可查看。只有最后实读的主控、槽号、奇袭技和费用才能用于登记。"""
    seats=team_slots(frame)
    return seats if seats and not seats[0] and not seats[1] else None


def full_roster(frame):
    """只有辅助页签确需补点时才比较四个原头像。缺头像不妨碍正常查看预览。"""
    seats=party(frame)
    if seats:
        faces=tuple(portrait(frame,(x-21,873,x+21,915),seats[2]) for x in LINE)
        if all(faces):
            return faces


def portrait(frame,box,delta):
    """取头像内区相邻明暗方向作为同级匿名卡复核依据。只记 64 位特征，不落原图。"""
    area=layout.shifted(box,delta)
    if not area:
        return ''
    tile=cv2.cvtColor(layout.crop(frame,area),cv2.COLOR_BGR2GRAY)
    if tile.std()<12:
        return ''
    cells=cv2.resize(tile,(9,8),interpolation=cv2.INTER_AREA)
    return np.packbits(cells[:,1:]>cells[:,:-1]).tobytes().hex()


def same_face(before,after):
    """允许头像扫光，超过八分之一的相邻明暗方向改变时不把同级卡视为同一人。"""
    return bool(before and after and (int(before,16)^int(after,16)).bit_count()<=8)


def identities(frame,catalog,state):
    """本帧判定成员、回读补位和下一个空位规划共用实测身份，不缓存下一帧。"""
    return layout.remember(frame,('阵容身份',id(catalog),state[2]),lambda:_identities(frame,catalog,state))

def _identities(frame,catalog,state):
    """姓名优先。匿名卡以头像内部特征和原列关联，不能凭相同等级消掉待核动作。"""
    labels=column_names(frame,catalog)
    if labels is None:
        return None
    delta=layout.offset(frame,'首行')
    cards=tuple(portrait(frame,(x-94,154,x-14,229),delta) for x in COLUMNS)
    seats=seating(frame)
    if not seats:
        return None
    slots=tuple('' if i in state[2] else portrait(frame,(x-21,873,x+21,915),seats[2])
                for i,x in enumerate(LINE,1))
    return labels,cards,slots


def same_member(names,faces,index,current):
    labels,cards,_=current
    if names[index] and labels[index]:
        return names[index]==labels[index]
    old,new=faces[index],cards[index]
    if same_face(old,new):
        return True
    # 亮边与头像动画会改变局部纹理。位置、标记和等级另核；同列双向最相似时不因单一位数拒绝。
    if not old or not new:
        return False
    def distance(a,b):
        return (int(a,16)^int(b,16)).bit_count()
    other_cards=[distance(old,b) for k,b in enumerate(cards) if k!=index and b]
    other_faces=[distance(a,new) for k,a in enumerate(faces) if k!=index and a]
    return bool(other_cards and other_faces and distance(old,new)<min(other_cards+other_faces))


def join_goal(j):
    """只从原补位前的同号选档和查看阵容取目标，不能沿用上次启动许可。"""
    from modules.hotel.hotel_routes import BY_LABEL
    sent=j.deferred_join or j.pending_send
    if j.pending=='team_exit' and j.prior and j.prior['state']=='确认' and j.prior['step'].startswith('join_'):
        # 兼容旧版 Esc 已发、原选人页仍在。回查刚核实的同一补位，不以导航代替角色订单。
        if not sent or sent['step']!='team_exit' or j.prior['n']<3 or j.prior['n']+2!=sent['n']:
            return None
        sent=j.history[j.prior['n']-2]
        if sent['step']!=j.prior['step']:
            return None
    if not sent or j.active or sent['state']!='发出' or not sent['step'].startswith('join_'):
        return None
    row=j.history[sent['n']-2] if sent['n']>=2 else None
    if not row or row['state']!='准备' or row['step']!=sent['step'] or not row['result'].startswith('{'):
        return None
    saved=json.loads(row['result'])
    prev=[]
    for prior in reversed(j.history[:row['n']-1]):
        if (prior['state'] in ('观察','确认') and not prior['step'].startswith(('join_','view_'))
                and prior['step']!='partners'):
            prev.append(prior)
            if len(prev)==2:
                break
    if (len(prev)==2 and prev[0]['step']=='team' and prev[1]['step']=='tier'
            and prev[1]['result']==saved.get('goal') and prev[0]['n']==saved.get('team')):
        return BY_LABEL.get(saved['goal'])


def previous_seats(marks,free,slots,current):
    """已由首排角色、等级、减号和空位核全，不再让底栏小头像的扫光推翻原队。"""
    # 第二位实机：原列头像差 4、2 位，底栏第一位差 9 位。已逐列核完原成员时，
    # 只有未在首排展示的人才需要底栏补证。不能把头像相近当成上阵动作生效。
    if marks.count(True)==len(slots)-len(free):
        return True
    return all(not key or same_face(key,current[2][k]) for k,key in enumerate(slots))


def checked_join(frame,ctx,source):
    """除目标外原队不变，恰有目标卡出现减号、目标空位被填。只读，不重按。"""
    if source['step'].startswith('join_lead_'):
        from modules.hotel.hotel_leader import checked
        return checked(frame,json.loads(source['result']))
    state=list_state(frame)
    if not state:
        return None
    _,slot,col,level=source['step'].split('_')
    slot,i=int(slot),int(col)-1
    levels,marks,free,_=state
    if not (0<=i<4 and 1<=slot<=4 and marks[i] and levels[i]==int(level) and slot not in free):
        return None
    saved=json.loads(source['result'])
    expected=tuple(x for x in saved['free'] if x!=slot)
    if free!=expected or slot not in saved['free'] or saved['marks'][i] is not False:
        return None
    current=identities(frame,ctx.catalog,state)
    if not current:
        return None
    for k,on in enumerate(saved['marks']):
        if k!=i and on is not None and marks[k] is not on:
            return None
        if on or k==i:
            if (saved['levels'][k] and levels[k]!=saved['levels'][k]
                    or not same_member(saved['names'],saved['faces'],k,current)):
                return None
    if not previous_seats(saved['marks'],saved['free'],saved['slots'],current):
        return None
    return state


def close_control(frame):
    """从当前选人页右上角找唯一的四瓣金色关闭标。只用形状中心落点，不记屏幕坐标。"""
    if team_slots(frame) is None:
        return None
    # 右上标在 1821..1865 × 41..85。按四条金色斜瓣的实际外接框归一，兼容发光和缩放。
    l,t,r,b=position.expand((1803,25,1883,103))
    blue,green,red=frame[t:b,l:r].astype('int16').transpose(2,0,1)
    ink=((red>105)&(green>72)&(red-blue>19)&(green-blue>7)).astype('uint8')
    shapes=cv2.morphologyEx(ink,cv2.MORPH_CLOSE,np.ones((9,9),'uint8'))
    hits=[]
    for u,v,w,h,n in cv2.connectedComponentsWithStats(shapes)[2][1:].tolist():
        if not (29<=w<=70 and .73*w<=h<=1.35*w and .12*w*h<=n<=.81*w*h):
            continue
        box=l+u,t+v,l+u+w,t+v+h
        cx,cy=layout.center(box)
        if not position.near(cx,cy,1843,63):
            continue
        tile=cv2.resize(ink[v:v+h,u:u+w],(32,32),interpolation=cv2.INTER_NEAREST)
        # 从四角向中心收拢的亮瓣，排除旁边直立的元素图标和横向页签。
        y,x=np.indices(tile.shape)
        diagonals=np.abs(abs(2*x-31)-abs(2*y-31))<=10
        if all(piece.sum()>=12 for row in np.vsplit(tile,2) for piece in np.hsplit(row,2)) and (
                tile[diagonals].sum()>=.64*tile.sum()):
            hits.append(layout.Control('阵容关闭',(cx,cy),box))
    return hits[0] if len(hits)==1 else None


def close_team(ctx,goal,verified):
    """同号选人页只退一层，见到原档才确认；先前 Esc 还在选人页时仅补点一次实测关闭图标。"""
    from modules.hotel import hotel_push as push,hotel_tier as tier
    j=ctx.journal
    def close(f):
        return close_control(f) if verified(f) else None
    if j.pending=='team_exit':
        insist(stable(ctx,close,seconds=5) and ctx.hotel_window_ok(),'退出选人已发，待核当前页')
        j.record('原页','team_exit',str(j.pending_send['n']))
        ctx.note('上次 Esc 后阵容未变 · 按当前四瓣标志补关一次')
    click(ctx,'team_close',close,'返回'+goal.name+' · 关闭选人页',detail=goal.label)
    insist(stable(ctx,lambda f:True if goal.selected(tier.details(f)) else None,seconds=8,frames=1),
           '已点关闭选人，等待原档回读')
    confirm(ctx,'team_close','回到原档 '+goal.name)
    push.return_lobby(ctx,goal.theme)


def onsite_join(ctx):
    """上次补位已送达且原选人页仍在，仅核同档本列实况，退出选人并回厅，不补点角色。"""
    j=ctx.journal
    sent,goal=j.pending_send,join_goal(j)
    returning=j.pending=='team_exit'
    source=j.history[j.prior['n']-3] if returning and goal else j.origin(j.pending,current=False)
    insist(j.continuing and not j.active and not j.deferred() and not j.broken and not j.interposed
           and goal and goal==ctx.hotel_goal and sent and sent['n']<=j.loaded and source
           and sent['step']==j.pending and ctx.hotel_window_ok(),'原档补位和当前阵容未对应，不再次补选')
    def verified(f):
        return bool(checked_join(f,ctx,source)) or None
    if not returning:
        insist(stable(ctx,verified,seconds=5,frames=1),'原成员或目标空位未核实，不重复补选')
        name=sent['step']
        ctx.hotel_delivery_scope=(name,sent['n'],ctx.game,ctx.focus_epoch,ctx._menu_owner)
        confirm(ctx,name,'原选人页已核实换位' if name.startswith('join_lead_') else
                '原选人页已核实第'+name.split('_')[1]+'位 · 已上阵，不重选')
    close_team(ctx,goal,verified)


def audit_join(ctx):
    """手动指定原进度后只核对该档队伍。中断前未登记，核清也不擅自开始新一局。"""
    from modules.hotel import hotel_city as city,hotel_push as push,hotel_tier as tier
    j=ctx.journal
    old=j.deferred_join
    goal=join_goal(j)
    insist(j.continuing and old and goal and goal==ctx.hotel_goal and not j.pending,
           '缺少本人本次授权或同档已发补位')
    source=j.history[old['n']-2]
    city.enter(ctx)
    push.open_theme(ctx,goal.theme)
    tier.tier(ctx)
    tier.inspect_team(ctx)
    def verified(f):
        return True if checked_join(f,ctx,source) else None
    insist(stable(ctx,verified,seconds=6,frames=1) and ctx.hotel_window_ok(),
           '原列或队伍未核实，保留补位凭据，不补点')
    confirm(ctx,'team','已核原列和原有成员')
    j.record('补位核实',old['step'],str(old['n']))
    ctx.log('已核原档补位 · 未登记')
    close_team(ctx,goal,verified)


def assist_column(ctx,goal,eligible,labels,levels,marks):
    """同档候选只作参考。比较可见练度、缺少的保命手段、主控收益和已有协战用途，保留原队。"""
    from modules.hotel.hotel_support import resolve
    assigned=getattr(ctx,'hotel_assigned',{})
    names={labels[i] for i,on in enumerate(marks) if on and labels[i]}|set(assigned.values())
    lead=assigned.get(1,'')
    column={'厄什栗':0,'雾宁':1,'海基':1,'雷可司':2,'阿芙':3}.get(lead)
    teams=ctx.catalog.teams(goal.theme,goal.index)
    preferred={t[key] for t in teams if lead and (t['主控']==lead or
               lead=='海基' and t['主控']=='雾宁') for key in ('协一','协二','协三')}
    def data(name):
        rows=ctx.catalog.lookup('角色协战',name) if name else ()
        if len(rows)==1:
            row=rows[0]
            return resolve(ctx.catalog,2,row['奇袭技'],int(row['表列基础费用']))
    existing=[s for name in names-{lead} if (s:=data(name))]
    rescue=any(s.role in ('治疗','生存') for s in existing)
    def rate(i):
        skill=data(labels[i])
        # 较小练度差可由组合互补弥补。未知名字只按实读等级参与，不设必带名单。
        fit=skill.weights[column] if skill and column is not None and skill.weights else 50
        if skill:
            if skill.role in ('治疗','生存') and not rescue:
                fit+=92
            if skill.effect and any(s.effect==skill.effect for s in existing):
                fit-=25
            if labels[i] in preferred:
                fit+=18
        return levels[i]*5+fit,levels[i],-i
    return max(eligible,key=rate)


def fill_or_preview(ctx,frame):
    """默认保留全部成员。指定新局主控后先就地换位，其余空位沿用原补员流程。"""
    from modules.hotel.hotel_routes import requested_goal
    j=ctx.journal
    insist(not j.active and not j.deferred(),'原进度未核实，不能改队')
    from modules.hotel import hotel_leader
    if hotel_leader.requested(ctx):
        handling=hotel_leader.arrange(ctx,frame)
        if handling is None:
            from modules.hotel.hotel_pages import wait_missing
            return wait_missing(ctx,frame,'侦探换位 · 角色卡、已上阵标志或对应槽位待定位')
        if handling:
            return
    if (j.pending or '').startswith('join_'):
        source=j.origin(j.pending,current=False)
        insist(source and join_goal(j)==requested_goal(ctx),'补位缺少本次同档凭据')
        result=checked_join(frame,ctx,source) or stable(ctx,lambda f:checked_join(f,ctx,source),seconds=4,frames=1)
        insist(result,'原角色、列标或空位未更新，已发补位不重选')
        _,slot,col,_=j.pending.split('_')
        actor=json.loads(source['result'])['names'][int(col)-1]
        confirm(ctx,j.pending,'已上阵第'+slot+'位 · 余空位 '+str(len(result[2])))
        if actor:
            ctx.hotel_assigned[int(slot)]=actor
            if slot=='1':
                # 若补位在系统送达后中断，click 后的赋值可能未执行，以已核原单找回主控。
                ctx.hotel_trial_lead=actor
        # 每次上阵已核空位、箭头、名单和头像，回分派重扫后每位相隔约七秒。
        # 只在刚核实的当前页继续规划；动画还没给出下个空位时按原路重读。
        frame=vision.current_frame(ctx)
        if (frame is None or ctx.focus_epoch!=getattr(ctx,'hotel_dispatch_epoch',None)
                or list_state(frame)!=result):
            return
        remaining,arrows=result[2:]
        if (remaining and (len(arrows)!=1 or arrows[0] not in remaining)) or (not remaining and arrows):
            return
        ctx.log('补位后沿用原帧 · '+('下一空位 '+str(arrows[0]) if remaining else '已满，进入预览'))

    def observe(f):
        seats=team_slots(f)
        if not seats:
            return None
        if not seats[0] and not seats[1]:
            return ((),(),*seats[:2]),None
        state=list_state(f)
        if not state:
            return None
        if len(state[3])!=1 or state[3][0] not in state[2]:
            return None
        identity=identities(f,ctx.catalog,state)
        if identity and any(v and m is False for v,m in zip(*state[:2])):
            return state,identity
    panel=observe(frame)
    if panel is None:
        panel=stable(ctx,observe,seconds=2.2,frames=1)
        frame=ctx.hotel_last_frame
    insist(panel,'当前选人页档位或位置仍需核实')
    state,identity=panel
    levels,marks,free,arrows=state
    if j.pending=='team':
        ctx.hotel_trial_lead=None
        ctx.hotel_assigned={}
        confirm(ctx,'team','已打开阵容 · 原在队 '+str(4-len(free)))
    previous=j.prior
    team=j._receipts.get('team')
    insist(previous and (previous['step']=='team' or previous['step'].startswith('join_')) and
           not j.pending and team and team['n']>j.loaded,'未在本次已选档的阵容中')
    if not free:
        return partners(ctx,visible=frame)
    slot=arrows[0]
    labels,faces,slots=identity
    if len(free)==3 and 1 not in free and marks.count(True)==1 and labels[marks.index(True)]:
        ctx.hotel_assigned[1]=labels[marks.index(True)]
    eligible=[i for i,on in enumerate(marks) if on is False and levels[i]>0 and (labels[i] or faces[i])]
    insist(eligible,'首行缺少可核实的空闲角色')
    goal=requested_goal(ctx)
    if slot==1:
        choices=lead_choices(((labels[k],levels[k]) for k in eligible),1)
        if choices:
            i=labels.index(choices[0][0])
        else:
            # 纯头像的试选不授予登记权限。必须在预览里读到四类主控之一。
            anonymous=[k for k in eligible if not labels[k]]
            insist(anonymous,'首行已辨明的角色均不在四类主控内，保留原阵容')
            i=max(anonymous,key=lambda k:(levels[k],-k))
    else:
        i=assist_column(ctx,goal,eligible,labels,levels,marks)
    target_x=COLUMNS[i]-54
    def card(f):
        """原槽箭头、目标身份和此前在队角色均保持一致，点头像内区，不碰右上移除钮。"""
        now=list_state(f)
        if not now or now[2:]!=state[2:] or now[1][i] is not False or now[0][i]!=levels[i]:
            return None
        current=identities(f,ctx.catalog,now)
        if not current or (not labels[i] and current[0][i]):
            return None
        if any((on is not None and now[1][k] is not on) or
               ((on or k==i) and not same_member(labels,faces,k,current)) for k,on in enumerate(marks)):
            return None
        if not previous_seats(marks,free,slots,current):
            return None
        inner=layout.shifted((target_x-37,159,target_x+38,229),layout.offset(f,'首行'))
        if inner:
            return layout.Control('补位'+str(slot)+'列'+str(i+1),layout.center(inner),inner)
    saved=dict(goal=goal.label,team=team['n'],levels=levels,marks=marks,free=free,
               names=labels,faces=faces,slots=slots)
    name=f'join_{slot}_{i+1}_{levels[i]}'
    role='试选主控' if slot==1 else '补协战'
    click_displayed(ctx,name,card,f'空位 {slot} · {role} {labels[i]} Lv.{levels[i]}',frame,
          detail=json.dumps(saved,ensure_ascii=False,separators=(',',':')))
    if slot==1:
        ctx.hotel_trial_lead=labels[i]

def preview_button(frame):
    """只切换明确的搭档预览页签，不选择或卸下任何角色。"""
    if party(frame) is None:
        return None
    # 选中态已由本帧的 team_slots 核明。页签文字及落点仍须分别实读。
    return layout.button(frame,'搭档预览',(321,40,597,90))

def partners(ctx,*,visible=None):
    """满队时直接看真实预览，省去只为日志等候姓名、等级的额外读屏。"""
    insist(not ctx.journal.pending and not ctx.journal.active,'当前不允许查看新阵容')
    click_displayed(ctx,'partners',preview_button,'查看搭档预览',visible)

# 只使用本人的同练度次序。两个侦探共享优先级，不合并姓名、专属条目或已选形态。
LEAD_ORDER={'厄什栗':0,'雾宁':1,'海基':1,'雷可司':2,'阿芙':3}

def lead_choices(actors,minimum):
    """按实读等级和同级偏好返回可任主控的角色。调用方只可传入已辨认且对应同一张卡的姓名、等级对。"""
    entries=[(name,lvl) for name,lvl in actors if name in LEAD_ORDER and type(lvl) is int and lvl>=minimum]
    if len(set(name for name,_ in entries))!=len(entries):
        return ()
    # 同名结果冲突或等级缺失都不可凭候选表自动换人。主角的两种形态同级时保留原先界面顺序。
    return tuple(sorted(entries,key=lambda pair:(-pair[1],LEAD_ORDER[pair[0]])))

def column_names(frame,catalog):
    """按同一排的四个实读框返回列名。空列为空串，有多个名字或跨列重名返回空值待重读。"""
    known=frozenset(catalog.names('角色协战'))
    # 每一列先取可靠原名，缺字再在同类角色中取唯一相近名。头像和实际等级另核。
    from modules.recovery.ocr_review import closest_text
    boxes=[(x-117,119,x+17,244) for x in COLUMNS]
    strip=vision.sections(vision.panel(frame,'选角页'),boxes)
    result=[]
    for left,top,right,bottom in boxes:
        words=[w.text for w in strip.labels if left<=w.x<right and top<=w.y<bottom
               and vision.page_score(w.confidence)]
        labels={v for v in words if v in known}
        if not labels:
            labels={name for raw in words if len(raw)>=3 and (name:=closest_text(raw,known))}
        if len(labels)>1:
            return None
        result.append(next(iter(labels),''))
    names=[name for name in result if name]
    return tuple(result) if len(set(names))==len(names) else None

def preview_roles(ctx,roster):
    """汇合本轮预览首尾两屏的角色名、标签和奇袭技实际费用。返回协战职责，不凭姓名推定能量充足。"""
    from modules.hotel.hotel_support import resolve
    from modules.hotel.hotel_strategy import PROFILES
    leader=roster[0].split(' ',1)[0]
    from modules.hotel.hotel_routes import DETECTIVE,DETECTIVES
    if getattr(ctx,'hotel_lead',None)==DETECTIVE:
        insist(leader in DETECTIVES,'新局主控尚未换成侦探，返回选人')
    insist(leader in LEAD_ORDER and leader in PROFILES,'主控不在本人指定的四类内')
    # 只有原主控独占非空槽且首排唯一在队时才会留下原姓名。它与新补入的主控同样需核对。
    trial=getattr(ctx,'hotel_trial_lead',None) or getattr(ctx,'hotel_assigned',{}).get(1)
    insist(not trial or trial==leader,'主控预览与本次已核的首位角色不符，未登记')
    support=[]
    roles=[]
    titles=set()
    for slot,text in enumerate(roster[1:],2):
        title,fee=text.rsplit(' ',1)
        expected=getattr(ctx,'hotel_assigned',{}).get(slot)
        insist((fee.isdecimal() or fee=='?') and title not in titles,'预览未对齐三个独立的奇袭技和费用行')
        titles.add(title)
        if fee=='?':
            rows=ctx.catalog.assists(title)
            insist((rows and (not expected or any(r['名称']==expected for r in rows))) or
                   (not expected and re.fullmatch(r'未建档-[0-9a-f]{16}',title)),
                   '待核费用的槽位与原队员不符')
            roles.append(f'{slot}号能量费用待核，保留原位不施放')
            continue
        skill=resolve(ctx.catalog,slot,title,int(fee))
        if not skill:
            # 有实测标题和费用但资料未收录时，该槽不发技能。不可据此忽略已知成员不符。
            insist(not expected and re.fullmatch(r'未建档-[0-9a-f]{16}',title),
                   '协战预览与已补原槽身份不符，未登记')
            roles.append(f'{slot}号技能未建档，保留原位不施放')
            continue
        insist(not expected or expected in skill.actors,'协战预览与已补原槽身份不符，未登记')
        support.append(skill)
        roles.append(f'{slot}号{skill.role}')
    insist(len(titles)==3,'旅馆预览槽号或费用行不全')
    ctx.log(f'主控 {leader} · 同练度顺序 {LEAD_ORDER[leader]+1} · '+'、'.join(roles))
    return tuple(support)

# 搭档预览上下文。仅在这张页面内允许读取“消耗”作为反应釜基础能量，绝不当作获准消费。
PARTNERS=[(34,34,620,101),(52,139,183,202),(103,250,286,326),(55,333,234,391),(329,438,540,495),(228,509,345,548),(326,789,540,843),(222,851,345,906),(668,783,1140,832),(1525,945,1890,1034)]
@vision.frame_value
def track(frame):
    """在预览滑轨的双轴搜索区找长窄亮条。轨道端点清楚时独立换算，否则沿用同页签位移。"""
    tab=layout.offset(frame,'列表栏')
    # 最大手柄宽 14。搜索端点须留出半宽，截断的长亮边不能代替滑轨。
    l,t,r,b=position.expand((613,104,632,945))
    gray=frame[t:b,l:r].mean(2)
    # 旧滑块约 500 像素。真实轨道暗底与连续亮条共同确定位置，文字、头像亮边不可作为滑轨。
    light=(gray>53).astype('uint8')
    strip=cv2.morphologyEx(light,cv2.MORPH_CLOSE,np.ones((5,1),'uint8'))
    strip=cv2.morphologyEx(strip,cv2.MORPH_OPEN,np.ones((229,1),'uint8'))
    candidates=[]
    for x,y,w,h,_ in cv2.connectedComponentsWithStats(strip)[2][1:]:
        if not 1<=w<=14 or not 235<=h<=815 or x<=0 or x+w>=gray.shape[1]:
            continue
        center=int(x+w//2)
        dx=center+l-622
        if not position.near(dx,0,0,0):
            continue
        # 形态学只找候选，端点回到该列原始亮度测量。
        column=gray[:,center]
        hits=np.flatnonzero(column[max(0,y-4):y+h+4]>53)+max(0,y-4)
        if len(hits)<235 or hits[-1]-hits[0]+1-len(hits)>3:
            continue
        top,end=int(hits[0]),int(hits[-1])
        above=np.flatnonzero(column[:top]>53)
        below=np.flatnonzero(column[end+1:]>53)
        start=int(above[-1])+1 if len(above) else 0
        stop=end+1+int(below[0]) if len(below) else len(column)
        # 上下端点独立于页签。滚道一端超出画面时只用另一端和已知轨长回算，仍核完整亮段和暗底。
        if abs(stop-start-841)<=8 and position.near(dx,start+t-104,0,0):
            dy=start+t-104
        elif start==0 and len(below) and stop-start<841 and position.near(dx,stop+t-945,0,0):
            dy=stop+t-945
        elif stop==len(column) and len(above) and stop-start<841 and position.near(dx,start+t-104,0,0):
            dy=start+t-104
        elif tab is not None:
            dy=tab[1]
        else:
            continue
        head,tail=top+t-dy,end+t-dy
        if not (96<=head<tail<=952 and position.near(dx,dy,0,0)):
            continue
        dark=np.concatenate((column[max(0,104+dy-t):top],column[end+1:min(len(column),945+dy-t)]))
        if len(dark) and (dark<53).mean()>.9:
            candidates.append((head,tail,dx,dy))
    if len(candidates)==1:
        return candidates[0]
    if candidates or tab is None:
        return None
    # 抗锯齿令单列间断时，只补已定位页签内的三列原滑轨，仍须完整暗底和唯一亮段。
    box=layout.shifted((621,104,624,945),tab)
    if box:
        signal=layout.crop(frame,box).max(1).mean(1)
        hits=np.flatnonzero(signal>53)
        if 235<=len(hits)<=815 and hits[-1]-hits[0]+1-len(hits)<=3:
            return int(hits[0])+104,int(hits[-1])+104,*tab


def thumb(frame):
    seen=track(frame)
    return seen[:2] if seen else None


@vision.frame_value
def pane(frame):
    """根据本次选中的搭档预览标签及其滚动条返回可见位置，不依赖所有角色说明的总高度。"""
    if (layout.crop(frame,(347,50,395,84),'列表栏',required=True).mean()<130
            or layout.crop(frame,(64,50,113,84),'列表栏',required=True).mean()>108):
        return None
    return thumb(frame)

def support_ink(frame,boxes):
    """只比较本次实际槽号、技能名和费用字芯。位置或内容改变就交回完整定位。"""
    parts=[]
    for box in boxes:
        ink=layout.crop(frame,box).min(2)
        if (ink>135).sum()<28 or (ink>135).mean()>.75:
            return None
        parts.extend((np.packbits(ink>135).tobytes(),np.packbits(ink>185).tobytes()))
    return tuple(parts)


@vision.frame_value
def slot_rows(frame):
    """号列独立于页签和滑道。只取完整、唯一、同序的实际槽号行，不把费用尾数当编号。"""
    hits=layout.matches(frame,(42,112,120,940),r'0[1-4]',score=.54)
    marks=tuple(sorted((v for v in hits if position.inside(v.x,v.y,(78,112,78,940))),key=lambda v:v.y))
    return marks


def support_fee(frame,label):
    """变长费用含前缀一起复读。数字贴边时大框重定位，原框截成一位数不能冒充异价。"""
    l,t,r,b=map(int,label.bounds)
    boxes=tuple(layout.clip(frame,box) for box in (
        (l,t,r,b),(l-3,t-2,r+5,b+2),(l-5,t-3,r+max(10,b-t),b+3)))
    amount=layout.number(frame,boxes,r'消耗\s*[:：]\s*[0-9]{1,3}',score=.58)
    if amount and layout.word(amount)==layout.word(label.text):
        return int(layout.word(amount)[3:])


def skill_title(raw,titles):
    """已定位技能名一行，整组技能共同消歧；费用、槽号和效果词都不能当作标题。"""
    if raw in titles:
        return raw
    if len(raw)<3 or any(x in raw for x in ('角色','协战','技能','消耗','支付','确认','精力','购买','登记','未解锁')):
        return None
    from modules.recovery.ocr_review import closest_text
    return closest_text(raw,titles,expected='协战栏')


def read_support(frame,catalog,page,row,others,*,wide=False):
    """同槽技能和费用各自宽搜。跨槽同字或同价无法唯一归属时只补读原行。"""
    from modules.hotel.hotel_support import resolve
    slot=int(layout.word(row.text))
    y=row.y
    upper=max((mark.y for mark in others if mark.y<y),default=None)
    lower=min((mark.y for mark in others if mark.y>y),default=None)
    def belongs(t,reference):
        # 排版关系按可见的同行槽号比较，不要求原屏某一列，不能借用下方另一个 50。
        if not t.bounds:
            return False
        if lower is not None and t.y>=lower or upper is not None and t.y<=upper:
            return False
        return all(abs(t.y-reference)<abs(t.y-(other.y+reference-y)) for other in others if other is not row)
    local=[t for t in page.labels if t.bounds and position.inside(t.x,t.y,(290,y+32,550,y+32))
           and belongs(t,y+32)]
    hits=[t for t in local if t.text in catalog.assist_titles and t.confidence>.56]
    if not hits:
        hits=[t for t in local if vision.page_score(t.confidence) and skill_title(t.text,catalog.assist_titles)]
    costs=[t for t in page.labels if re.fullmatch(r'消耗:[0-9]{1,3}',layout.word(t.text))
           and t.confidence>.58 and position.near(t.x,t.y,285,y+92) and belongs(t,y+92)]
    if len(hits)>1:
        return None
    if wide:
        page.safe()
        if page.dialog() or page.blocking_notice():
            return None
    if len(costs)!=1:
        # 未完整滚入视野的费用先交给滚动；已在视野内而数字冲突时不让整队陪着等。
        rail=track(frame) if wide and hits else None
        if (rail and (y+116<=945+rail[3] or rail[1]>=928) and row.x<hits[0].x
                and layout.reread(frame,hits[0],re.escape(hits[0].text))==hits[0].text):
            return skill_title(hits[0].text,catalog.assist_titles)+' ?',(row.bounds,hits[0].bounds)
        return None
    fee=costs[0]
    cost=support_fee(frame,fee)
    if hits:
        title=hits[0]
        if not (row.x<min(title.x,fee.x) and title.y<fee.y):
            return None
        name=skill_title(title.text,catalog.assist_titles)
        if cost is not None and name and resolve(catalog,slot,name,cost):
            return name+' '+str(cost),(row.bounds,title.bounds,fee.bounds)
        if wide and cost is None and layout.reread(frame,title,re.escape(title.text))==title.text:
            # 费用不影响登记权限。保留真实同槽标题，但这个槽不能参与放招、装配偏好或计费。
            return name+' ?',(row.bounds,title.bounds,fee.bounds)
        return None
    if not wide or cost is None:
        return None
    # 资料外的技能不猜名字。必须实见同槽号、完整标题、费用及其顺序，另裁本行复读。
    # 摘要仅用于上下两页重叠槽相等性，不作技能名、按键许可或角色身份证据。
    group=[t for t in page.labels if t.bounds and vision.page_score(t.confidence) and belongs(t,y+32)
           and position.inside(t.x,t.y,(290,y+32,550,y+32)) and row.x<min(t.x,fee.x)
           and t.bounds[3]<fee.bounds[1] and re.fullmatch(r'[一-龥]{2,14}',t.text)]
    if len(group)!=1:
        return None
    title=group[0]
    if (any(title.text in known or known in title.text for known in catalog.assist_titles)
            or any(w in title.text for w in ('角色','协战','技能','奇袭','消耗','支付','确认','精力','购买','登记'))):
        return None
    def crop(t):
        l,u,r,b=t.bounds
        return layout.clip(frame,(l-4,u-3,r+4,b+3))
    again=vision.words_at(frame,crop(title),crop(fee))
    if len(again)!=2 or any(not vision.page_score(q) or layout.word(word)!=layout.word(t.text)
                            for t,(word,q) in zip((title,fee),again)):
        return None
    import hashlib
    marker='未建档-'+hashlib.sha256(title.text.encode('utf8')).hexdigest()[:16]
    return marker+' '+str(cost),(row.bounds,title.bounds,fee.bounds)


def visible_skills(frame,catalog,slots,*,proof=None):
    """按槽读取标题与完整费用。费用不清的槽保持停用，不缓存成已核实的数字。"""
    if proof and proof['track']==track(frame) and support_ink(frame,proof['boxes'])==proof['ink']:
        proof['hits']+=1
        return proof['pair']
    if proof is not None:
        proof.clear()
    marks=slot_rows(frame)
    rows=[v for v in marks if int(layout.word(v.text)) in slots]
    if tuple(int(layout.word(v.text)) for v in rows)!=tuple(slots):
        return None
    # 常规布局按每行实测槽号读两小块。某一栏独立移动时只重找那一行，页面文字不跨行拼接。
    boxes=[]
    for row in rows:
        dx,y=int(row.x)-78,int(row.y)
        boxes.extend([(297+dx,y+7,551+dx,y+56),(215+dx,y+68,356+dx,y+116)])
    narrow=vision.sections(frame,boxes)
    values=[]
    physical=[]
    for row in rows:
        found=read_support(frame,catalog,narrow,row,marks)
        if not found:
            y=int(row.y)
            # 技能名可横跨原 254 宽的整行。让最右端候选也有半行取景，归属仍在 read_support 实测。
            broad=layout.expanded(frame,[(211,y+3,550+127+6,y+122)])
            found=read_support(frame,catalog,broad,row,marks,wide=True)
        if not found:
            return None
        text,bounds=found
        if any(b in physical for b in bounds):
            return None
        physical.extend(bounds)
        values.append(text)
    if len(set(values))!=len(slots):
        return None
    pair=tuple(values)
    if proof is not None and not any(value.endswith(' ?') for value in pair):
        # 费用右侧多留一字宽，后续多出一位数字时不能借旧字芯继续确认。
        boxes=tuple(layout.clip(frame,(l-5,t-4,r+(max(10,b-t) if i%3==2 else 5),b+4))
                    for i,(l,t,r,b) in enumerate(physical))
        ink=support_ink(frame,boxes)
        if ink:
            proof.update(track=track(frame),boxes=boxes,ink=ink,pair=pair,hits=0)
    return pair


def first_part(frame,catalog):
    """主控与自己的标签必须在 02 槽之前。滑道位置只服务滚动，不替代阵容内容。"""
    from modules.hotel.hotel_strategy import PROFILES
    if not pane(frame):
        return None
    marks=[v for v in slot_rows(frame) if layout.word(v.text)=='02']
    if len(marks)!=1:
        return None
    head=layout.expanded(frame,PARTNERS[1:4]).safe()
    headings=[t for t in head.labels if '主控角色' in t.text and position.inside(t.x,t.y,PARTNERS[1])]
    if len(headings)!=1 or head.dialog() or head.blocking_notice():
        return None
    fields=[t for t in head.labels if headings[0].y<t.y<marks[0].y and t.confidence>.55]
    from modules.recovery.ocr_review import closest_text
    names={layout.word(t.text) for t in fields if position.inside(t.x,t.y,PARTNERS[2])}
    actors=names.intersection(PROFILES)
    if not actors:
        actors={name for raw in names if len(raw)>=3 and (name:=closest_text(raw,tuple(PROFILES)))}
    tags=[layout.word(t.text) for t in fields if position.inside(t.x,t.y,PARTNERS[3])]
    people=[person for person in PROFILES.values() if person.actor in actors
            and all(any(tag in text for text in tags) for tag in person.tags)]
    if len(people)!=1:
        return None
    pair=visible_skills(frame,catalog,(2,3))
    if pair:
        person=people[0]
        return ' · '.join((person.actor+' '+''.join(person.tags),*pair))


def awaiting_top(j):
    """只在本次已核到中段预览、尚未确认首屏姓名和前两槽时回顶。"""
    for pos in range(j.seq-1,j.loaded-1,-1):
        row=j.history[pos]
        if row['state'] in ('观察','确认') and not row['step'].startswith('view_'):
            return row['step']=='partners' and row['result']=='已见预览中段'
    return False


def end_visible(frame,catalog,*,proof=None):
    """末两槽已完整可读即可登记，不按固定滑块终点判业务成功。"""
    return bool(pane(frame) and any(layout.word(v.text)=='04' for v in slot_rows(frame))
                and visible_skills(frame,catalog,(3,4),proof=proof))


def scroll(ctx,frame):
    """一次只滚当前已核明的一栏。打开时若停在中段，先向上核实主控，再向下读末槽。"""
    from modules.hotel.hotel_actions import scroll_panel
    from modules.hotel.hotel_pages import wait_missing
    j=ctx.journal

    def observe(f):
        bar=pane(f)
        if not bar or not vision.clear(f):
            return None
        dx,dy=track(f)[2:]
        return bar,tuple((layout.word(mark.text),int(mark.y)-dy) for mark in slot_rows(f))

    def moved(f):
        state=observe(f)
        if not state:
            return None
        bar,rows=state
        # 本机每格约 67 像素，末格可以更短。相对行号移动或切出新槽排除滑块边缘一像素抖动。
        old,prior=source
        shift=(old[0]-bar[0])*direction
        if shift<=0:
            return None
        delta=[(y-last)*direction for key,y in rows for label,last in prior if key==label]
        changed=bool(rows and prior and {a for a,_ in rows}!={a for a,_ in prior})
        if ((delta and min(delta)>2) or changed and shift>3
                or not (rows and prior) and shift>=max(6,(old[1]-old[0])//24)):
            return state

    if (j.pending or '').startswith('view_'):
        origin=getattr(ctx,'hotel_scroll_source',None)
        insist(origin and origin[0]==j.pending and j.pending_send and j.pending_send['n']>j.loaded,
               '预览滚动缺少原槽位，未重发')
        _,source,direction=origin
        after=(moved(frame) if frame is not None and frame is vision.current_frame(ctx) else None)
        if not after:
            after=stable(ctx,moved,frames=1,seconds=3)
        insist(after,'预览滚动未见列表内容变化，未重发')
        confirm(ctx,j.pending,('已上移 ' if direction>0 else '已下移 ')+str(after[0]))
        ctx.hotel_scroll_source=None
        return

    if getattr(ctx,'hotel_dispatch_epoch',None)!=ctx.focus_epoch:
        frame=ctx.diagnostic_frame()
    source=observe(frame)
    if not source:
        return wait_missing(ctx,frame,'搭档预览页签、轨道或正文待核')
    before,anchors=source
    rising=j.pending=='partners' or awaiting_top(j)
    if rising:
        team=first_part(frame,ctx.catalog)
        if team:
            if j.pending=='partners':
                confirm(ctx,'partners',team)
            else:
                j.record('观察','partners',team)
            return
        if before[0]<=121:
            return wait_missing(ctx,frame,'预览首屏主控、标签或协战技能待核')
        if j.pending=='partners':
            confirm(ctx,'partners','已见预览中段')
    elif before[1]>=928:
        return wait_missing(ctx,frame,'预览末屏槽号、技能或费用待核')
    insist(not j.pending and ctx.hotel_window_ok(),'未在本轮原预览')
    direction=1 if rising else -1
    def target(f):
        state=observe(f)
        if not state:
            return None
        bar,rows=state
        # 只比较同一滑轨内的进度与同行内容。滚轮点在本帧正文内，可保留仍位于同一控件的原点。
        if (max(abs(a-b) for a,b in zip(bar,before))>max(3,(bar[1]-bar[0])//100)
                or tuple(key for key,_ in rows)!=tuple(key for key,_ in anchors)):
            return None
        rect=layout.shifted((425,360,572,710),track(f)[2:])
        if not rect:
            return None
        action=ctx.hotel_action
        if action is not None and action.name==name and action.point:
            x,y=action.point
            return action.point if rect[0]<=x<rect[2] and rect[1]<=y<rect[3] else None
        dx,dy=track(f)[2:]
        return 520+dx,535+dy
    name=('view_up_' if rising else 'view_down_')+str(before[0])
    ctx.hotel_scroll_source=(name,source,direction)
    scroll_panel(ctx,name,target,direction)

def bottom(frame,catalog,*,proof=None):
    """在预览末端核验角色槽、技能和能量及登记按钮。proof 不能替代任何按钮、遮挡或页面核验。"""
    bar=pane(frame)
    if not bar:
        return None
    # 预览左栏“消耗”是奇袭技能量。只在登记操作行单独查价，旧局确认框另作整区排险。
    p=layout.expanded(frame,[(663,770,1157,839),(722,351,1215,724),(1184,937,1892,1032)]).safe()
    if (p.dialog() or p.blocking_notice() or p.has('精力','付费','确认','放弃','覆盖','旧局','替换','花费','继续','重置','是否')):
        return None
    if any(position.inside(t.x,t.y,(1184,937,1892,1032)) and
           re.search(r'消耗|扣除|费用|售价|标价|招待券|行程|体力|[￥¥$]|[0-9,]+(?:元|券)',layout.word(t.text))
           for t in p.labels):
        return None
    pair=visible_skills(frame,catalog,(3,4),proof=proof)
    seats=seating(frame)
    if not pair or not seats or seats[0]:
        return None
    second,third=pair
    # 已在本帧完整检查了登记行，直接沿用唯一实测文字。缺字时才做该按钮的局部定位。
    box=(1600,957,1831,1022)
    hits=[t for t in p.labels if t.bounds and position.inside(t.x,t.y,box) and '登记入住' in t.text]
    if len(hits)>1:
        return None
    target=(layout.measured(hits[0]) if hits and layout.word(hits[0].text)=='登记入住'
            and vision.page_score(hits[0].confidence) else None)
    if not target:
        target=layout.button(frame,'登记入住',box)
    if not target:
        return None
    # 由登记原文实际中心重投两块按钮底色，不以原屏位置或其他页签定位。右沿裁去留白时避开文字。
    x,y=target.point
    left=layout.clip(frame,(x-108,y-10,x-63,y+10))
    right=layout.clip(frame,(x+79,y-10,x+114,y+10))
    if right[2]-right[0]<8:
        right=layout.clip(frame,(max(target.bounds[2]+2,x+50),y-10,x+114,y+10))
    if (any(r-l<8 or b-t<10 for l,t,r,b in (left,right))
            or layout.crop(frame,left).mean()<160 or layout.crop(frame,right).mean()<130):
        return None
    return target,second,third

def start(ctx,*,visible=None,proof=None):
    """只有本轮按指定档位核实阵容并看过搭档的操作链才能登记。写入后先核实去向，禁止二次登记。"""
    j=ctx.journal
    from modules.hotel.hotel_routes import requested_goal
    # 只倒查最近三条有效准备结果，忽略本次翻页和补位。旧局不能补齐本轮缺失的步骤。
    done=[]
    replaced_preview=False
    for row in reversed(j.history):
        if row['state'] not in ('确认','观察'):
            continue
        # 先从预览认出侦探，再回选人换位时，首次预览已经失效。选档和选人仍须来自本轮。
        if row['step']=='join_lead_back' and done and done[0]['step']=='partners':
            replaced_preview=True
        if row['step'].startswith(('view_','join_')):
            continue
        if row['step']=='partners' and (replaced_preview or row['result']=='已见预览中段'):
            continue
        done.append(row)
        if len(done)==3:
            break
    done.reverse()
    insist(len(done)>=3 and done[0]['n']>j.loaded and [r['step'] for r in done[-3:]]==['tier','team','partners']
           and done[-3]['result']==requested_goal(ctx).label and not j.active and j.pending is None,
           '本轮尚未从选定难度核验旅馆阵容')
    game,epoch=ctx.game,ctx.focus_epoch
    # 调度已从当前末屏读到两名搭档。只在同一轮前台复用该帧字芯，失焦或换位重新读。
    import time
    began=time.monotonic()
    if visible is None or proof is None or epoch!=getattr(ctx,'hotel_dispatch_epoch',None):
        visible,proof=None,{}
    def read_bottom(f):
        """临按必须仍是同一预览。失焦的回读既不更新原标志，也不会留下新凭据。"""
        if epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
            proof.clear()
            if ctx.same_read_scope(game,epoch) and not ctx.focus_pending.is_set():
                from modules.hotel.hotel_pages import Switched
                raise Switched('同窗平移，重新定位搭档预览和登记按钮')
            return None
        return layout.remember(f,('登记末端',id(proof)),lambda:bottom(f,ctx.catalog,proof=proof))
    end=read_bottom(visible) if visible is not None else None
    if not end:
        end=stable(ctx,read_bottom,seconds=6,frames=1)
    top=done[-1]['result'].split(' · ')
    from modules.hotel.hotel_support import same_preview_slot
    insist(end and len(top)==3 and top[-1].partition(' ')[0]==end[1].partition(' ')[0] and end[2] not in top,
           '首尾预览的重叠奇袭技、能量或阵容不符，未入住')
    if top[-1]!=end[1]:
        # 滚动前后同一技能的完整读数冲突，只停用三号位，不能选其中一个价格当作实读结果。
        top[-1]=top[-1].partition(' ')[0]+' ?'
    from modules.hotel import hotel_leader
    if hotel_leader.redirect(ctx,visible if visible is not None else ctx.hotel_last_frame,(*top,end[2])):
        return
    preview_roles(ctx,(*top,end[2]))
    roster=' · '.join((*top,end[2]))
    ctx.log('确认实读阵容 '+roster)
    def target(frame):
        """临按必须还是同一份预览末端、相同两位协战和对应费用。"""
        current=read_bottom(frame)
        if current and same_preview_slot(top[-1],current[1]) and same_preview_slot(end[2],current[2]):
            return current[0]
        return None
    # 预览末端已逐帧对齐姓名、费用、按钮和选中态，原先又在 click 内完整读取两次。
    # 只沿用同一焦点轮次已定位的目标，移鼠和按下前仍在新画面复核完整阵容与入住房型。
    from modules.hotel.hotel_actions import click_located
    click_located(ctx,'start',target,'登记入住 · 第'+str(j.rounds+1)+'局',roster,end[0],epoch)
    ctx.log(f"登记末页至实发 {time.monotonic()-began:.2f}秒 · 阵容字形缓存命中 {proof.get('hits',0)} 次")
    ctx.note('已登记一次，等待核实新页面')
