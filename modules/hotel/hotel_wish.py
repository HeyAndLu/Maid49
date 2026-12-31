"""入住前自选启示。只对有实物图标和原档回执的候选操作，不与房间里的领取或刷新共用。"""
import re
import cv2
from modules.control.vision import position
from modules.hotel import hotel_layout as layout,hotel_vision as vision
from modules.hotel import hotel_book_vision as covers
from modules.hotel.hotel_book_index import DEFAULT,POOLS
from modules.hotel.hotel_actions import confirm,stable,send_located
from modules.hotel.hotel_session import insist
from modules.recovery.ocr_review import closest_text

ROOM=('入住前奖励选择',)
STEPS=('wish_open','wish_edit1','wish_edit2','wish_edit3','wish_edit4','wish_apply')


@vision.frame_value
def panel(frame):
    """只读实测：主标题、数量、0/2、长按说明与独立的选择按钮，不从结算或礼物交互推导。"""
    area=layout.expanded(frame,[(431,232,1490,402),(355,656,1497,855)])
    if area.has('领取','消耗','精力','购买','支付','花费','扣除','不可更改','不可修改','永久','无法更改','是否'):
        return None
    labels=[t for t in area.labels if t.bounds and vision.page_score(t.confidence)]
    family=('请选择通关奖励','选择数量','长按查看道具详情','请先选择奖励','取消','确认')
    def one(name,x,y):
        found=[t for t in labels if position.near(t.x,t.y,x,y) and
               (t.text==name or len(name)>=3 and closest_text(t.text,family,expected=name)==name)]
        return found[0] if len(found)==1 else None
    title=one('请选择通关奖励',591,293)
    count=one('选择数量',900,365)
    if not title or not count:
        return None
    nums=[layout.word(t.text) for t in labels if position.near(t.x,t.y,1000,365)
          and re.fullmatch(r'[012]/2',layout.word(t.text))]
    if len(nums)!=1 or not one('长按查看道具详情',962,699):
        return None
    # 首次教学可能只露上半页。真实教学消失才读操作栏，不在遮罩下选择。
    buttons=[t for t in labels if position.inside(t.x,t.y,(1010,746,1247,785))]
    if not one('取消',789,764) or len(buttons)!=1:
        return None
    return int(nums[0][0]),buttons[0]


@vision.frame_value
def books(frame):
    """找同排七本书的金色底边。按真实宽度向上取书封内部；同一列多解不点，不向空处补位。"""
    left,top,right,bottom=position.expand((486,374,1416,688))
    blue,green,red=frame[top:bottom,left:right].astype('int16').transpose(2,0,1)
    # 0/2 页七条金色梯度实测宽约 101、高 18。选择后只重读下一本自己的可见底边。
    mask=((red>130)&(green>92)&(red>blue+30)).astype('uint8')
    found=[]
    # 悬停亮边会连到书页，深色《变虫记》周围颜色也会粘连。
    # 补找水平长边，完整图案是否匹配交给封面识别，不能按明暗或单张漏读丢掉一本书。
    horizontal=cv2.morphologyEx(mask,cv2.MORPH_OPEN,cv2.getStructuringElement(cv2.MORPH_RECT,(63,1)))
    for layer in (mask,horizontal):
        for u,v,w,h,n in cv2.connectedComponentsWithStats(layer)[2][1:].tolist():
            if not (65<=w<=138 and w>=3*h and n>w*2):
                continue
            cx,foot=left+u+w//2,top+v+h
            if not position.near(0,foot,0,511) or any(abs(cx-x)<min(w,d)/2 for x,_,d in found):
                continue
            found.append((int(cx),int(foot-w//2),int(w)))
    return tuple(sorted(found))


@vision.frame_value
def change_button(frame):
    """住宿激励最后一格为双箭头。用实际圆环及亮暗分布定位，不把空加号、宝箱或返回当换书。"""
    # 首通后少一行积分，整排会随标题上移。标题 y432，实读 y401、按钮 y465。
    # 以本帧栏目标题为锚点，在整排内核对双箭头，绝不沿用另一版布局的绝对高度。
    heading=layout.one(frame,'住宿激励',(1404,265,1690,630))
    if not heading:
        return None
    cx,cy=heading.x+285,heading.y+64
    l,t,r,b=position.expand((cx-42,cy-42,cx+42,cy+42))
    gray=cv2.cvtColor(frame[t:b,l:r],cv2.COLOR_BGR2GRAY)
    points=[]
    for threshold in (53,40,77,112,160,205):
        mask=cv2.morphologyEx((gray>threshold).astype('uint8'),cv2.MORPH_CLOSE,
                              cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(7,7)))
        for u,v,w,h,n in cv2.connectedComponentsWithStats(mask)[2][1:].tolist():
            if not (29<=w<=48 and .8<w/h<1.22 and .2*w*h<n<.73*w*h):
                continue
            x,y=l+u+w//2,t+v+h//2
            if not position.near(x,y,cx,cy):
                continue
            # 对称的环两头都有箭头，中部保持背景色。相邻同形候选冲突时交回重读。
            piece=cv2.resize(gray[v:v+h,u:u+w],(36,36),interpolation=cv2.INTER_AREA)
            core=piece[12:24,12:24].mean()
            if min(piece[1:6,8:25].mean(),piece[30:35,11:28].mean())-core>12:
                if not any(abs(x-a)+abs(y-b)<w//3 for a,b in points):
                    points.append((x,y))
    if len(points)==1:
        x,y=points[0]
        return layout.Control('更换启示',(x,y),(x-15,y-15,x+16,y+16))


def order(ctx,goal):
    """优先使用本次指定的两本，未指定时只在新档缺选处填充本主题默认组。"""
    return ctx.hotel_books or DEFAULT[goal.theme]


def payload(goal,desired,after):
    return '|'.join((goal.label,*desired,*sorted(after)))


def pending(j,goal):
    """新任务必须来自本次真实选档。续接只核对该笔预选的目标和实际后继。"""
    key=j.pending
    if key not in STEPS or j.active or j.deferred() or j.broken or j.interposed or not goal:
        return False
    root=j.origin(key,current=False)
    prior=j.prior
    if not root or not prior or prior['n']>=root['n']:
        return False
    if key=='wish_open':
        return root['result'].split('|')[0]==goal.label and prior['step']=='tier' and prior['result']==goal.label
    parts=root['result'].split('|')
    return (3<=len(parts)<=5 and parts[0]==goal.label and len(set(parts[1:3]))==2
            and all(n in POOLS[goal.theme] for n in parts[1:])
            and prior['step'] in STEPS[:-1] and prior['result'].startswith(goal.label+' · '))


def row(frame,goal,expected=None):
    """选择数量和实物对号必须相符。只依赖已勾选和本步目标，不因另一张无关卡模糊而阻塞。"""
    state=panel(frame)
    if state is None or expected is not None and len(expected)!=state[0]:
        return None
    marks=covers.scan(frame)
    chosen=[a for a in marks if a.checked]
    names=frozenset(a.name for a in chosen)
    if len(chosen)!=state[0] or len(names)!=state[0] or not marks:
        return None
    if not all(covers.recognized(a,goal.theme) for a in chosen) or expected is not None and names!=expected:
        return None
    return names,state[1],marks


def locate(frame,goal,before,title):
    """按实际书名重新找书。左右换位、不同难度和更换主题都不能沿用旧列或旧坐标。"""
    actual=row(frame,goal,before)
    if not actual:
        return None
    names,button,marks=actual
    if not title:
        if len(names)==2 and layout.word(button.text) in (
                '确定','确认','确定选择','确认选择','确认奖励','确定奖励','保存','选择奖励'):
            return layout.measured(button)
        return None
    choices=[a for a in marks if a.name==title and a.checked==(title in names) and covers.recognized(a,goal.theme)]
    if len(choices)!=1:
        return None
    icon=choices[0]
    x,y,d=icon.x,icon.y,icon.width//4
    return layout.Control(icon.name,(x,y),(x-d,y-d,x+d+1,y+d+1))


def configure(ctx,goal):
    """最多撤下两个非目标、补选两个新目标，逐步回读。永不清空整排，也不从数量猜书名。"""
    from modules.hotel.hotel_tier import details
    j=ctx.journal
    insist(ctx.hotel_mode==ctx.hotel_permit and ctx.hotel_mode in ('单局','自动推关')
           and goal==ctx.hotel_goal and ctx.hotel_window_ok(),
           '未核到本次指定档位')
    for _ in STEPS:
        ctx.check()
        insist(pending(j,goal),'入住前配置未对应本档原操作')
        name=j.pending
        origin=j.origin(name,current=False)
        data=origin['result'].split('|')
        desired=tuple(data[1:3]) if len(data)>=3 else order(ctx,goal)
        insist(len(set(desired))==2 and all(n in POOLS[goal.theme] for n in desired) and
               (not ctx.hotel_books or set(ctx.hotel_books)==set(desired)),'前次选书和本次指定目标不一致，保留原组')
        # 交换两本的显示顺序不改变实际组合。回执按本次选择的顺序写，避免再次撤选。
        desired=ctx.hotel_books or desired
        if name=='wish_apply':
            def returned(f):
                d=details(f)
                return d if d and goal.selected(d) and not panel(f) else None
            result=stable(ctx,returned,seconds=10,frames=1,transition=True)
            insist(result,'已提交候选范围，仅核实原档阵容入口，不重发')
            confirm(ctx,name,goal.label+' · '+result[3]+' · '+'、'.join(desired)+' · 未领取')
            ctx.hotel_books_done=desired
            return
        expected=None if name=='wish_open' else frozenset(data[3:])
        def reached(f):
            return row(f,goal,expected)
        seen=stable(ctx,reached,seconds=8,frames=1,transition=True)
        if not seen:
            frame=getattr(ctx,'hotel_last_frame',None)
            if frame is not None:
                ctx.note('启示重读 · '+covers.describe(frame,goal.theme))
            insist(False,'选书数量、书名与角标仍待核实，不重复勾选')
        names,button,marks=seen
        if not ctx.hotel_books and name=='wish_open' and names:
            # 自动填空时只补缺少的那一本，已选项由本次角标保留。
            desired=tuple(sorted(names))+tuple(v for v in desired if v not in names)[:2-len(names)]
        actual='、'.join(sorted(names)) or '无'
        ctx.note('启示图标 · '+covers.describe(ctx.hotel_last_frame,goal.theme))
        ctx.note(f'{goal.name} · 实际勾选 {len(names)}/2 · {actual} · 目标 '+ '、'.join(desired))
        remove=next((a.name for a in marks if a.checked and a.name not in desired),None)
        add=next((v for v in desired if v not in names),None)
        title=remove or add
        def target(f):
            return locate(f,goal,names,title)
        hit=target(ctx.hotel_last_frame) or stable(ctx,target,seconds=5,frames=1)
        if not hit:
            frame=getattr(ctx,'hotel_last_frame',None)
            if frame is not None:
                ctx.note('启示定位待核 · '+covers.describe(frame,goal.theme))
            insist(False,'未核到指定图标或保存按钮，保留当前预选')
        if title:
            after=names.symmetric_difference({title})
            i=STEPS.index(name)+1
            insist(i<5,'选书步骤未收敛，保留当前预选')
            key=STEPS[i]
            caption=('撤下非目标启示 ' if remove else '按图标预选 ')+title
        else:
            insist(names==frozenset(desired),'实际两本与指定书名不符')
            after=names
            key='wish_apply'
            caption='实物与勾选均相符，保存候选，不领取'
        epoch=ctx.focus_epoch
        confirm(ctx,name,goal.label+f' · 已选 {len(names)}/2 · '+actual)
        send_located(ctx,key,target,caption,payload(goal,desired,after),hit,epoch)
    insist(False,'候选选择未回原档，保留现状')
