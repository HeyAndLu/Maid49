"""希尔伯特旅馆独立推关。大厅按实有主题分派，右栏核实当前档位；浏览只允许打开层级和退出。"""
from modules.hotel import hotel_layout as layout
from modules.control.vision import position
import time
from modules.hotel import hotel_vision as vision
from modules.hotel.hotel_actions import click,confirm,stable
from modules.hotel.hotel_routes import THEMES,Goal,LEVELS,RANKS
from modules.hotel.hotel_tier import details,recommendation,tidy,TAB_AREA,theme_title,rank_labels,first_heading
from modules.hotel.hotel_session import insist
from modules.hotel.hotel_flow import first_theme
from modules.hotel.hotel_checkout import back_button
from modules.hotel.hotel_lobby import theme_mark,progress,page_label,readable as page_readable

@vision.frame_value
def visible_theme(frame):
    """用标题读取当前层级。多个不同标题或中央确认框不会给出可操作层级。"""
    return theme_title(frame)

def open_theme(ctx,name):
    """只在原大厅可见且无旧局时打开一项主题。进入后只读，不在此处操作选档、阵容或登记。"""
    j=ctx.journal
    insist(name in THEMES and not j.active and not j.pending and ctx.hotel_window_ok(),'未在原大厅或有未核进度')
    click(ctx,'browse_open',lambda f:first_theme(f,name),'查看旅馆层级 · '+name,detail=name)
    return read_open(ctx,name)

def read_open(ctx,name):
    """只回读已经按下的一次层级入口。调用者负责把存在的续订还给原局处理。"""
    j=ctx.journal
    record=j.origin('browse_open',current=False)
    insist(not j.active and j.pending=='browse_open' and record and record['result']==name,'上次层级入口不符')
    seen=stable(ctx,lambda f:name if visible_theme(f)==name else None,seconds=7,frames=1)
    insist(seen==name,'等待页面标题出现，未重发层级入口')
    confirm(ctx,'browse_open',name)
    return seen

def return_lobby(ctx,name):
    """只操作同一详情页的返回箭头；有未完局、提示或别的标题时不退出。"""
    j=ctx.journal
    insist(not j.active and not j.deferred() and not j.broken and j.pending in (None,'browse_back'),
           '原局或上笔导航未核清，不点返回')
    if not j.pending:
        def back(f):
            """由同一层级标题、无对话的客户区与左向返回箭头确定点击。"""
            if visible_theme(f)==name:
                return back_button(f,control=True)
        click(ctx,'browse_back',back,'返回大厅 · '+name,detail=name)
    insist(not j.active and j.pending=='browse_back','原大厅或浏览操作待核')
    insist(stable(ctx,theme_mark,seconds=7,frames=1),'等待大厅层级标志，不重发返回')
    confirm(ctx,'browse_back','已返回旅馆大厅')
    progress(ctx,arrived=True,frame=ctx.hotel_last_frame)

def inspect_current(ctx,name):
    """查看只报告档位与继续状态，不截取或输出原始画面文字。"""
    def same_theme(f):
        info=details(f)
        return info if info and info[4]==name else None
    prior=getattr(ctx,'hotel_last_frame',None)
    info=same_theme(prior) if (prior is not None and ctx.hotel_read_epoch==ctx.focus_epoch
                               and ctx.hotel_window_ok()) else None
    if not info:
        info=stable(ctx,same_theme,seconds=30,frames=1)
    if not info:
        from modules.recovery import incidents
        incidents.signal(ctx,'read',frame=getattr(ctx,'hotel_last_frame',None))
        ctx.note('查看待核 · '+name+' 详情未读清，未入住')
        raise RuntimeError('旅馆详情仍待核，保留原页，未入住')
    # 查看只读本帧的层级详情。相同主题和档位不能反推旧局序号，也不能用查看替续订。
    state=('未完客房，未续订' if info[3] in ('续订客房','继续入住','继续探索')
           else '需先设置奖励，未选择或领取' if info[3]=='自选奖励'
           else '新登记入口，未登记' if info[3]=='登记入住' else '配置入口，未登记')
    level=recommendation(ctx.hotel_last_frame)
    ctx.hotel_seen.append(f'{name} {RANKS[info[0]-1]} 推荐等级 {level or "未读清"} · {info[3]} · {state}')

def preview(ctx):
    """实际浏览三个层级的默认页，再回到原旅馆大厅。中途复核未发和已发，不在浏览任务触发登记。"""
    j=ctx.journal
    insist(not j.active and not ctx.claim_attempted,'原局优先，未开始浏览')
    returned=None
    if j.pending=='browse_back':
        returned=j.origin('browse_back',current=False)['result']
        return_lobby(ctx,returned)
    if j.pending=='browse_open':
        read_open(ctx,j.origin('browse_open',current=False)['result'])
    previous=j.prior or {}
    if previous.get('step')=='browse_open':
        name=previous['result']
        inspect_current(ctx,name)
        return_lobby(ctx,name)
        start=THEMES.index(name)+1
    else:
        insist(not j.pending and previous.get('step') in ('back_lobby','settle','lost','city_f','weekly_back','browse_back'),
               '原入口进度未核')
        start=THEMES.index(returned)+1 if returned else 0
    for name in THEMES[start:]:
        ctx.check()
        open_theme(ctx,name)
        inspect_current(ctx,name)
        return_lobby(ctx,name)
    insist(not j.pending and not j.active and ctx.hotel_lobby_round==j.rounds,'浏览未回厅')
    ctx.note('三个主题查看完成 · 没有入住或领取')

# 同批核对三个主题。首通三格中心为 1490、1585、1680，绿勾画在物品正中。
# 同一排底栏每档宽度约 283 像素。列宽只给锁图标划查找区，进入下一档仍必须点实际文字。
FIRST_CELLS=(1490,1585,1680)
TABS=TAB_AREA

@vision.frame_value
def stamps(f):
    """首通三列各找实物，图标位置来自绿色笔画或实测物品数量，不按标题框起点硬切。"""
    import cv2
    heading=first_heading(f)
    if not heading:
        return ()
    dx,dy=int(heading.x)-1498,int(heading.y)-298
    centers=tuple(x+dx for x in FIRST_CELLS)
    row_y=363+dy
    l,t,r,b=position.expand((1431+dx,313+dy,1739+dx,414+dy))
    blue,green,red=f[t:b,l:r].astype('int16').transpose(2,0,1)
    ink=((green>146)&(green>blue+54)&(green>red+5)&(red>blue+35)).astype('uint8')
    # 三格间距约 95，绿勾在物品中部。仅取独立笔画，避免光晕、数量或下一排激励混入。
    blobs=cv2.connectedComponentsWithStats(cv2.morphologyEx(ink,cv2.MORPH_CLOSE,
                                                         cv2.getStructuringElement(cv2.MORPH_RECT,(3,3))))[2][1:]
    marks=[]
    for x,y,w,h,n in blobs.tolist():
        cx,cy=l+x+w//2,t+y+h//2
        if (n>=20 and 5<=w<=55 and 4<=h<=48 and heading.bounds[3]<cy
                and any(position.near(cx,cy,u,row_y) for u in centers)):
            marks.append((cx,cy,int(ink[y:y+h,x:x+w].sum())))
    # 按完整同排、三列顺序和题头下方归属消歧。多排不猜；零散绿字也不能证明尚未首通。
    # 背景若形成大量绿色碎片，先按首通标签下的物品行裁掉其余候选，避免遍历整片花纹。
    marks=[m for m in marks if m[1]-heading.y<140 and m[0]>=heading.bounds[0]-47]
    # 先选中列，再分别向两边按实际间距找邻格，不因无关碎片数量拒绝整页。
    rows=[]
    for mid in marks:
        if not position.near(*mid[:2],centers[1],row_y):
            continue
        near=[p for p in marks if abs(p[1]-mid[1])<48]
        left=[p for p in near if 55<mid[0]-p[0]<135 and position.near(*p[:2],centers[0],row_y)]
        right=[p for p in near if 55<p[0]-mid[0]<135 and position.near(*p[:2],centers[2],row_y)]
        for a in left:
            for c in right:
                if abs(c[1]-a[1])<48:
                    if rows:
                        return ()
                    rows.append((a,mid,c))
    if rows:
        return tuple((n,0) for _,_,n in rows[0])
    if marks:
        return ()
    # 未打勾时，仅作亮度和物品数量的辅助印证。以实测首通题头确定真实数量行，缺数量不报未首通。
    # 版面少一至两行积分时整个奖励组会上移；数量格以本帧标题为基准。
    region=(1440+dx,312+dy,1734+dx,414+dy)
    if layout.clip(f,region)!=region:
        return ()
    numbers=[v for v in vision.sections(f,[region]).labels if v.bounds and v.text.replace(',','').isdigit()
             and v.confidence>.58]
    if not numbers:
        return ()
    result=[]
    for x in centers:
        patch=f[row_y-26:row_y+27,x-27:x+28]
        result.append((0,int((patch.min(2)>135).sum())))
    return tuple(result)

def first_clear(f):
    """本帧首通列全为绿勾返回真。未见勾只有在实物、数量都明亮时返回假，半透明过渡保持未知。"""
    if not first_heading(f):
        return None
    marks=stamps(f)
    if len(marks)!=3:
        return None
    if all(ink>=44 for ink,_ in marks):
        return True
    if any(ink for ink,_ in marks):
        return None
    return False if sum(n>36 for _,n in marks)>=2 else None

@vision.frame_value
def tabs(f):
    """读取当前可见且完整的难度字样及列坐标。不把缺字、空列、未显示的 VI 当成上锁。"""
    layout.expanded(f,[TABS]).safe()
    found={}
    labels=rank_labels(f,TABS)
    for t in labels:
        label=tidy(t.text)
        if t.sample is None and page_readable(t.confidence) and label[2:] in RANKS:
            if sum(tidy(v.text)==label for v in labels)!=1:
                return {}
            found[RANKS.index(label[2:])+1]=int(t.x)
    return found

@vision.frame_value
def lock_controls(f):
    """定位实际锁图标并保留完整实测边界，锁列判定和查看游戏提示共用一次定位。"""
    import cv2
    # 中第二至五列的锁约 22×25，中心 y973。背景亮度随列变动，只对灰边做连通域检查。
    l,top,r,bottom=position.expand((TABS[0],945,TABS[2],1002))
    area=f[top:bottom,l:r].astype('int16')
    low,high=area.min(2),area.max(2)
    ink=((low>71)&(high-low<47)).astype('uint8')
    fill=cv2.morphologyEx(ink,cv2.MORPH_CLOSE,cv2.getStructuringElement(cv2.MORPH_RECT,(2,2)))
    detected=[]
    for x,y,w,h,n in cv2.connectedComponentsWithStats(fill)[2][1:]:
        if not (13<=w<=34 and 15<=h<=39 and .61<=w/h<=1.24 and .20*w*h<=n<=.95*w*h
                and position.near(0,top+y+h//2,0,973)):
            continue
        # 小锁宽 22 高 25。归一后检查拱顶、横梁与两侧，不因轮廓抖动少一列就当成解锁。
        tile=cv2.resize(fill[y:y+h,x:x+w]*255,(22,25),interpolation=cv2.INTER_AREA)>96
        # II 的字脚曾与锁同宽。真锁上方为拱形、两肩空，下方两条连续侧边。
        # 用当前轮廓归一化后的比例识别形状，不区分亮锁和暗锁的绝对位置。
        if (max(tile[:8,:4].mean(),tile[:8,-4:].mean())<.32
                and min(tile[10:22,:3].mean(),tile[10:22,-3:].mean())>.28
                and tile[:9].sum()>=12 and tile[8:].sum(1).max()>=16
                and tile[12:,:5].sum()>=9 and tile[12:,-5:].sum()>=9):
            left,upper=int(l+x),int(top+y)
            detected.append(layout.Control('查看解锁条件',(left+int(w)//2,upper+int(h)//2),
                                           (left,upper,left+int(w),upper+int(h))))
    return tuple(sorted(detected,key=lambda hit:hit.point))

def padlocks(f):
    """沿用原本的列坐标接口，实际点击只使用当前图的锁图标。"""
    return tuple(hit.point[0] for hit in lock_controls(f))

def hidden_after_lock(frame,target):
    """仅将明确实见上一档锁、其后没有目标列的情形报为未显示，不能断言目标已锁。"""
    if target.index<3:
        return None
    left=Goal(target.theme,target.index-1)
    previous=locked_target(frame,left,control=True)
    if not previous or target.index in tabs(frame):
        return None
    # 辉煌岁月实见I至IV和V锁，右侧已经是入住面板。没有VI标签和锁图标，不按等距外推。
    if any(x>previous.point[0] for x in padlocks(frame)):
        return None
    return left if not any(x>previous.point[0] for x in tabs(frame).values()) else None


def locked_target(frame,target,*,control=False):
    """单局目标高于当前开放档，只有实测列序和对应锁互证才单列未解锁。空白不推算成锁。"""
    data=details(frame)
    if (not data or data[4]!=target.theme or data[0]>=target.index
            or data[3] not in ('登记入住','配置阵容','自选奖励')):
        return None
    opened=tabs(frame)
    if data[0] not in opened or target.index in opened or max(opened)!=data[0]:
        return None
    # 底栏 I、II 中心 164、452，目标位置实测有锁 737。顺着相邻开放文字或实锁取列，
    # 位移使用统一范围；不得以估计的横坐标代替真实锁，更不能按这些坐标点击。
    previous=opened[data[0]]
    locks=sorted(x for x in padlocks(frame) if x>previous)
    for _ in range(target.index-data[0]):
        marks=[x for x in locks if abs(x-previous-283)<=position.RADIUS and x>previous]
        if len(marks)!=1:
            return None
        previous=marks[0]
    if control:
        return next((hit for hit in lock_controls(frame) if hit.point[0]==previous),None)
    return Goal(target.theme,data[0])


@vision.frame_value
def lock_panel(frame):
    """锁列选中后右侧改为该档详情，原来的登记按钮被红底解锁条件替换。"""
    theme=visible_theme(frame)
    if not theme:
        return None
    area=position.expand((1420,944,1884,1023))
    tips=[t.text.strip() for t in vision.sections(frame,[area]).labels
          if t.bounds and t.text and page_readable(t.confidence)]
    note=''.join(tips)
    if not ('解锁' in note or '开启' in note or '通关' in note and '等级' in note):
        return None
    ranks={tidy(t.text)[2:] for t in rank_labels(frame,(1415,107,1583,185))
           if page_readable(t.confidence) and tidy(t.text).startswith('难度')}
    if len(ranks)==1 and vision.clear(frame):
        rank=ranks.pop()
        if rank in RANKS[:len(LEVELS[theme])]:
            return Goal(theme,RANKS.index(rank)+1),note[:100]


def confirm_requirement(ctx,target,seen):
    """只结清已发出的查看操作，保留原文，绝不把锁定详情算作入住、通关或消费。"""
    insist(seen and seen[0]==target,'待核实原层级的解锁提示')
    confirm(ctx,'browse_lock',target.name+' · 锁定条件 · '+seen[1])
    ctx.hotel_lock_notice=seen
    ctx.note('游戏锁提示 · '+target.name+' · '+seen[1])


def read_requirement(ctx,target,frame):
    """前一档首通后仍挂锁，查看实际条件并按目标详情回读，不能再等待原选中档。"""
    from modules.hotel.hotel_actions import click_displayed
    j=ctx.journal
    insist(not j.active and not j.pending and ctx.hotel_mode=='单局','当前不在空闲层级页')
    source=locked_target(frame,target,control=True)
    insist(source,'目标档的锁列已变化')
    def locate(f):
        # 选择前已读过整排难度和右侧详情。按下前只重认本主题和同列实锁，避免再次整页识字。
        if f is frame:
            return source
        hits=[v for v in lock_controls(f) if position.near(*v.point,*source.point)]
        if len(hits)==1 and visible_theme(f)==target.theme and vision.clear(f):
            return hits[0]
    click_displayed(ctx,'browse_lock',locate,'查看 '+target.name+' 锁提示',frame,detail=target.name)
    ctx.wait(.20)
    def condition(f):
        panel=lock_panel(f)
        return panel if panel and panel[0]==target else None
    confirm_requirement(ctx,target,stable(ctx,condition,seconds=5,frames=1))


def route_view(ctx,f,theme):
    """从本次层级页产生决策。点过的进度、目录数量和本地推荐等级一律不能替代实际按钮或新解锁。"""
    data=details(f)
    if data and data[4]==theme and data[3] in ('续订客房','继续入住','继续探索'):
        return '未完客房',Goal(theme,data[0])
    if not data or data[4]!=theme or data[3] not in ('登记入住','配置阵容','自选奖励'):
        if getattr(ctx,'hotel_detail_warning',None)!=theme:
            from modules.recovery import incidents
            incidents.signal(ctx,'read',frame=f,attempt=1)
            ctx.hotel_detail_warning=theme
            # 只记层级相关几行。登录、收据及画面左下角不进日志。
            ctx.log('层级待核 · '+theme+' · 复查主题、档位、当前入住状态与弹层')
        return None
    # 新版本若出现目录外档位，保留未知。不能拿另一个主题的第六档当成本主题新关。
    if not 1<=data[0]<=len(LEVELS[theme]):
        return None
    goal=Goal(theme,data[0])
    opened=tabs(f)
    locks=padlocks(f)
    cleared=first_clear(f)
    key=goal.name
    # 只记录同一档首次标志读数，方便实机纠错，不记录任何账号标志或右侧奖励内容。
    if getattr(ctx,'hotel_inspected',None)!=key:
        ctx.hotel_inspected=key
        ctx.log(f'层级核实 {key} · 选中 {data[0]} · 底栏 {opened} · 锁 {locks} · 首通 {cleared} {stamps(f)}')
    if (not (goal.selected(data) or data[3]=='自选奖励') or goal.index not in opened or cleared is None
            or any(number>len(LEVELS[theme]) for number in opened)):
        return None
    # 同列锁与难度字样分别定位。相邻列证据重叠时不根据距离猜解锁。
    if any(abs(x-opened[goal.index])<=position.RADIUS for x in locks):
        return None
    if not cleared:
        return '可挑战',goal
    if goal.index==len(LEVELS[theme]):
        return '全通',goal
    # 与右栏对应的一档之后只能按完整名称递增，不按最后写入的本地关号重开。
    nxt=goal.index+1
    if nxt in opened:
        # 已有相邻两档的实际文字时直接查列序与本列锁，不再套用旧间距否决实测位置。
        left,right=opened[goal.index],opened[nxt]
        if (left<right and not any(left<x<right for x in opened.values())
                and not any(left<x<=right+position.RADIUS for x in locks)):
            return '可切档',Goal(theme,nxt)
        return None
    adjacent=opened[goal.index]+283
    possible=[x for x in locks if abs(x-adjacent)<=position.RADIUS]
    if len(possible)==1:
        # 两列中心相隔 283，搜索带在列间会重叠。以本次实测档位推算相邻列，重叠处不据此报通关。
        lock=possible[0]
        if (abs(lock-(adjacent+283))<=position.RADIUS
                or any(abs(lock-x)<=position.RADIUS for x in opened.values())):
            return None
        return '已锁',goal
    return None


def select_next(ctx,target):
    """只切下一枚已出现完整文字的难度按钮。确认后才允许读绿勾或登记。中断回到同一页面只查右栏。"""
    from modules.hotel.hotel_tier import choose_level
    j=ctx.journal
    insist(not j.active and j.pending in (None,'browse_tier'),'切档时须核清原局及其他浏览操作')
    if not j.pending:
        def fresh(f):
            """层级动画可能先露难度字再亮锁。临按仍须实见原档已通、相邻目标开放且没有同列锁。"""
            if route_view(ctx,f,target.theme)==('可切档',target):
                return choose_level(f,target.index,target.theme)
        click(ctx,'browse_tier',fresh,'推关 · 查看 '+target.name,detail=target.name)
    note=j.origin('browse_tier',current=False)
    insist(note and not j.active and note['result']==target.name,'原档位切换未核实')
    insist(stable(ctx,lambda f:target.name if target.selected(details(f)) else None,seconds=7,frames=1),
           '已按难度，等待实际档位与可入住状态')
    confirm(ctx,'browse_tier',target.name)

def settled_goal(j):
    """只从最近一局已核实的末房、计分和退出恢复防重开标记。可防重，不能替代本帧首通或开锁。"""
    from modules.hotel.hotel_routes import active_goal
    if j.active or j.pending or not j.entry or j.entry['step']!='start':
        return None
    history=j.history[j.begin:]
    result=[r for r in history if r['state']=='确认' and r['step'] in ('checkout','settle','lost')]
    if [r['step'] for r in result]!=['checkout','settle']:
        return None
    if any(r['step'] in ('lost','defeat','manual_gap') for r in history):
        return None
    goal=active_goal(j)
    if result[0]['result'].startswith('难度 '+goal.rank+' '):
        return goal
    return None

def assess(ctx,theme,completed=()):
    """在当前主题逐档核实首通和解锁。待核结果交给上层保留当前详情，不能报告已达最高档。"""
    for _ in LEVELS[theme]:
        ctx.check()
        def fresh(f):
            """刚退房的同档若绿勾还没刷新，给界面重新绘制的机会，不立即重新登记。"""
            row=route_view(ctx,f,theme)
            return None if row and row[0]=='可挑战' and row[1] in completed else row
        state=stable(ctx,fresh,seconds=6)
        if not state:
            # 仅首通勾、下一把锁或下一档字没读清时，不能把整条推关当作已达上限。
            # 核准当前标题、档位、等级和可登记按钮，仅用于报告实际待核档位，不再发导航。
            def readable(f):
                """返回双帧一致的当前详情。继续原局、对话和未识别的页面均不发返回。"""
                data=details(f)
                if data and data[4]==theme and 1<=data[0]<=len(LEVELS[theme]):
                    current=Goal(theme,data[0])
                    if current.selected(data) and visible_theme(f)==theme:
                        return current
            current=stable(ctx,readable,seconds=1.45)
            insist(current,'主题栏状态未明，保留原页核实解锁与首通标志')
            return '待核',current
        kind,target=state
        if kind=='未完客房':
            from modules.hotel.dispatch import _end_incompatible
            _end_incompatible(ctx,target,at_detail=True)
            open_theme(ctx,theme)
            continue
        if kind!='可切档':
            return kind,target
        select_next(ctx,target)
    insist(False,'需要核对新出现的难度')

def prepare_run(ctx,goal):
    """清除上局临时判断。准备前仍在当前已读层级，已发动作和既有回执保持原样。"""
    j=ctx.journal
    insist(not j.active and not j.pending and not ctx.claim_attempted and ctx.hotel_window_ok(),
           '原进度未清或当前窗口发生变化')
    ctx.hotel_target=goal.index
    ctx.hotel_goal=goal
    ctx.hotel_books_done=ctx.hotel_prize_summary=ctx.hotel_order_scope=None
    ctx.hotel_lobby_round=ctx.hotel_detail_round=None
    ctx.hotel_failure=None
    ctx.hotel_life=ctx.hotel_supplied=ctx.hotel_choice=ctx.hotel_encounter=None
    ctx.hotel_door_origin=ctx.hotel_blank=ctx.hotel_last_mark=None
    # 选卡与门牌的局部笔画属于上一局。上一局的受阻和试探方向不能作为新主题的脱困依据。
    ctx.hotel_survey=ctx.hotel_last_track=ctx.hotel_stationary=ctx.hotel_blockage=None
    ctx.hotel_side_checked=ctx.hotel_offer_marks=ctx.hotel_group_logged=None
    ctx.hotel_far=ctx.hotel_glass_ready=ctx.hotel_glass_step=None
    ctx.hotel_slow=False
    ctx.hotel_inspected=None
    j.record('观察','theme',goal.theme,target=goal.index)

def play_goal(ctx,target,completed):
    """仅推关允许明确失败后的公共重开。每个目标只调用一次该保护，不因回厅重置次数。"""
    from modules.recovery import restart
    from modules.hotel import hotel_trip as trip
    from modules.hotel.hotel_city import lobby_title
    j=ctx.journal
    owner=ctx._menu_owner
    insist(ctx.hotel_mode==ctx.hotel_permit=='自动推关' and not j.continuing and not j.deferred()
           and not j.pending_send and not j.active and not j.broken and target not in completed
           and target!=getattr(ctx,'hotel_resumed_goal',None),'原档续玩和已过关目标不能追加登记')
    marker,before=j.seq,j.rounds
    prepare_run(ctx,target)
    renewed=False
    enabled=getattr(restart,'HOTEL_RESTART',False) is True
    def play():
        trip.resume(ctx)
        won=trip.series_result(ctx,marker,before,target.index,theme=target.theme)
        if not won and enabled and not renewed:
            insist(j.begin>marker>=j.loaded and j.rounds==before+1 and ctx.hotel_lobby_round==j.rounds
                   and not j.pending and not j.deferred() and not j.broken and not j.active,
                   '战败未核到本次新开原局与回厅，禁止重开')
            issue=getattr(ctx,'hotel_failure',None)
            insist(issue and issue[0]==j.begin and isinstance(issue[1],restart.PlayError),
                   '战败与原局诊断不一致，未重开')
            ctx.hotel_failure=None
            raise issue[1]
        return won
    def leave():
        # 已有实际战败退出凭据，只复查同一次的回厅。未结任何一笔都不能退局重开。
        return bool(not j.active and not j.pending and not j.broken and j.rounds==before+1
                    and ctx.hotel_lobby_round==j.rounds and ctx.hotel_window_ok() and ctx._menu_owner==owner
                    and any(r['state'] in ('观察','确认') and r['step']=='lost' for r in j.history[marker:])
                    and stable(ctx,lobby_title,seconds=2,frames=1))
    def reopen():
        nonlocal renewed,marker,before
        if renewed or ctx.hotel_permit!='自动推关' or ctx._menu_owner!=owner or not ctx.hotel_window_ok():
            return False
        renewed=True
        open_theme(ctx,target.theme)
        if assess(ctx,target.theme,completed)!=('可挑战',target):
            return False
        marker,before=j.seq,j.rounds
        prepare_run(ctx,target)
        return True
    if not enabled:
        return play()
    return restart.run(ctx,'hotel',target=(target.theme,target.index),play=play,leave=leave,reopen=reopen)


def climb(ctx):
    """自动推关只接已核清的大厅或层级。未完局只能由本次独立入口核准后先结清。"""
    j=ctx.journal
    insist(ctx.hotel_mode==ctx.hotel_permit=='自动推关' and ctx.hotel_used is True and ctx.hotel_window_ok()
           and not j.continuing and not j.active and not j.pending and not j.deferred() and not j.broken,
           '只允许从本次已核清的旅馆入口开始推关')
    ctx.hotel_pushing=True
    ctx.hotel_detail_round=None
    completed=set()
    bounds={}
    unfinished=set()
    # 只有这次明确接回并已核实通关的目标参与防重开，旧日志不会替代当前首通标记。
    resumed=getattr(ctx,'hotel_resumed_goal',None)
    if resumed:
        insist(settled_goal(j)==resumed and any(r['step']=='settle' and r['state']=='确认'
               for r in j.history[j.loaded:]),'本次续玩未核实通关，禁止另开')
        completed.add(resumed)
    def here(f):
        """先核当前层级或大厅标志，不靠上一条浏览历史猜页面。"""
        if theme_mark(f):
            return '大厅'
        return visible_theme(f)
    source=stable(ctx,here,seconds=6,frames=1)
    insist(source,'推关等待原旅馆大厅或已打开的层级')
    current=None if source=='大厅' else source
    if current:
        order=(current,)+tuple(name for name in THEMES if name!=current)
    else:
        order=THEMES
        progress(ctx,arrived=True,frame=ctx.hotel_last_frame)
    for theme in order:
        # 每档最多一次完成与一次失败后的重新核档，不能跨任务重建目标。
        for _ in range(2*len(LEVELS[theme])+1):
            ctx.check()
            if current is None:
                open_theme(ctx,theme)
            current=None
            state,target=assess(ctx,theme,completed)
            if state=='待核':
                # 已核实本主题可登记详情，只有首通或相邻锁信息缺失。先确认无在途，回厅后查其他主题。
                insist(not j.active and not j.pending and not j.deferred() and not j.broken,
                       '本档有待核操作，保留当前页')
                unfinished.add(theme)
                bounds[theme]=target.rank+' 首通或后续入口待核'
                ctx.note('推关待核 · '+target.name+' · 只返回大厅，不重开本档')
                return_lobby(ctx,theme)
                break
            if state in ('全通','已锁'):
                bounds[theme]=target.rank+' 首通标志已核 · '+('已到当前目录最高档' if state=='全通' else '下一档锁定，未验收')
                ctx.note('推关进度 · '+theme+' '+bounds[theme])
                return_lobby(ctx,theme)
                break
            insist(state=='可挑战' and target not in completed,'同档已通但首通标志未同步，保留原页核实')
            ctx.note('自动推关 · '+target.name+' · 实读可挑战')
            if play_goal(ctx,target,completed):
                completed.add(target)
                if ctx.hotel_detail_round==(j.rounds,j.seq,theme):
                    current=theme
                ctx.note('自动推关已退房 '+target.name+' · 重查本层新解锁，逐档验收另计')
            else:
                unfinished.add(theme)
                bounds[theme]=target.rank+' 已败回厅，未追加登记'
                break
        else:
            insist(False,'推关未取得可复核的主题边界，保留最后状态')
    insist(not j.active and not j.pending and not ctx.claim_attempted and ctx.hotel_lobby_round==j.rounds,
           '推关结束前尚未核实原大厅')
    prefix='自动推关未全部达成' if unfinished else '自动推关结果'
    ctx.note(prefix+' · '+' / '.join(t+' '+bounds[t] for t in THEMES))
    return bounds,bool(unfinished)
