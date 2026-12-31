"""旅馆房间识别和单次交互。只有看到同一房间、目标与交互名称时才允许发出 F。"""
from modules.hotel import hotel_layout as layout
from modules.control.vision import position,vision as shared
from modules.hotel.hotel_lobby import page_label,readable,PAGE_MIN
from modules.hotel import hotel_pointer
import cv2
import numpy as np
from modules.hotel import hotel_vision as vision
from modules.combat import combat_tool
from modules.management.tools import story_skip
from modules.hotel.hotel_actions import stable,press,confirm
from modules.hotel.hotel_session import insist

# 国服 1080p 的左侧任务及中间交互参考范围。
TASK=(49,282,301,330)
KEY=(931,552,958,578)
HOURGLASS=(1053,541,1183,588)

@vision.frame_value
def progress(frame):
    """同一帧只取一次当前房与总房数。这里不扫描等级栏，换房只影响进度。"""
    count=layout.progress(frame,((41,143,139,190),(45,148,137,185),(44,144,142,189)))
    if count:
        index,total=map(int,count.split('/'))
        if 1<=index<=total<=99:
            return index,total


def registered():
    """本次进关的主题和难度来源于该局登记。预检未绑定时只报告进度，不提供输入依据。"""
    j=getattr(vision.controller(),'journal',None)
    if j and j.active and j.entry:
        from modules.hotel.hotel_routes import active_goal
        return active_goal(j)


def read_location(frame):
    """只有进度来自画面。接回旧局时先取得房号，再由同号本局登记补入主题与档位。"""
    spot=progress(frame)
    if not spot:
        return None
    target=registered()
    return (target.theme,target.rank,*spot) if target else (None,None,*spot)


def bound_room():
    """同一登记且没有穿门可能时仅复用房号元组。调用者仍须在新图确认任务和目标。"""
    ctx=vision.controller()
    j=getattr(ctx,'journal',None)
    proof=j.room_binding if j and j.active and not j.broken else None
    if (proof and proof[:2]==(j.begin,ctx.focus_epoch) and ctx.hotel_window_ok()
            and not (ctx._watch.held.active and (j.pending or '').startswith(('walk_','back_','side_'))
                     and proof[2][2]!=proof[2][3])):
        return proof[2]


def turn_reference(frame):
    """原地微调只留已实读任务的笔画，不能用作穿门、交互或点击依据。"""
    here=bound_room()
    if here:
        from modules.combat import duel
        # 与巡路同一条 1080p 任务行。当前页已核目标，缺实测行首就让调用方重认任务。
        box=layout.shifted((80,296,300,317),layout.offset(frame,'任务'))
        if box:
            return here,box,duel.detail(frame,box)


def same_task(frame,reference):
    """从任务行原中心按全局范围找回两半笔画。锚点或房间失效就交原识别器重判。"""
    if reference and reference[0]==bound_room():
        from modules.combat import duel
        return bool(duel.locate(frame,reference[1],reference[2],region=(190,306,190,306),minimum=.76))
    return False


def remember_room(here):
    """仅收下完整任务对应的位置。退场旧帧和过门后尚待核的原房不建绑定。"""
    ctx=vision.controller()
    j=getattr(ctx,'journal',None)
    if not (here and here[0] and j and j.active and not j.broken and not j.deferred()
            and ctx.hotel_window_ok() and not ctx.focus_pending.is_set()):
        return
    if (j.pending or '').startswith(('walk_','side_','back_','unstick_','rematch_','city_rejoin','preserve_','checkout','settle')):
        return
    # 不能把迟到的新任务或旧房残帧写到另一房。已发事件 F 自带实测分数，兼容旧档迟到的事件房。
    if here[2]!=max(j._arrivals,default=1):
        from modules.hotel.hotel_event import event_stage
        if event_stage(j)!=here[2:]:
            return
    last=j.prior
    if last and last['step'].startswith(('walk_','side_','back_')):
        # 刚在门槛收步的两帧旧房仍可能随后传送，支线交互或新房确立前须继续实读。
        if last['result']==f'步行后第{here[2]}房，仍在选门':
            return
    j.room_binding=(j.begin,ctx.focus_epoch,here)


def bind_event(j,stage):
    """只在当前事件段沿用开场 F 的实际房号。跨局、跨门和重新续订不从上段推断位置。"""
    if not stage or bound_room():
        return
    origin=j.origin('open_event')
    reentry=j.origin('city_rejoin')
    if origin and (not reentry or reentry['n']<origin['n']):
        from modules.hotel.hotel_city import known_room
        goal=registered()
        if goal:
            total=known_room(j,goal.theme,goal.rank,stage[0],whole_run=True)
            insist(total in (None,stage[1]),'原事件总房数与本局记录不一致')
            remember_room((goal.theme,goal.rank,*stage))


def location(frame):
    """未绑定、确有换房可能或本次重新进入时才定位实际房号。"""
    held=bound_room()
    if held:
        return held
    here=read_location(frame)
    if not here or not here[0]:
        return here
    ctx=vision.controller()
    j=ctx.journal
    proof=getattr(ctx,'hotel_room_proof',None)
    if not proof or proof[0]!=j.begin or (proof[1] is None and proof[2]!=j.seq):
        from modules.hotel.hotel_city import known_room
        whole=known_room(j,*here[:3],whole_run=True)
        if not proof or proof[0]!=j.begin:
            ctx.note(f'沿用本局登记 {here[0]} {here[1]} · 房内只读进度、任务和交互，不再识别难度')
        proof=ctx.hotel_room_proof=(j.begin,whole,j.seq)
    return here if proof[1] in (None,here[3]) else None


def conflicts(frame,index=None):
    """仅在本帧有确切相反进度时纠错，战斗中隐藏进度不阻断。"""
    here=bound_room()
    if here:
        return index is not None and here[2]!=index
    stamp=progress(frame)
    return bool(stamp and (index is not None and stamp[0]!=index or not location(frame)))



def line_shift(item,x,y):
    """只给同一行后续取样使用。OCR 外框含留白，搜索端点按可见首字的字高兼容框抖动。"""
    if not item.bounds:
        return None
    l,t,r,b=map(int,item.bounds)
    if not (0<=l<r<=1920 and 0<=t<b<=1080):
        return None
    dx,dy=l-x,int(item.y)-y
    limit=position.RADIUS
    # 框起点可偏 6～8，约为半个字高。仅裁掉外框多出的留白，不把读字框当点击点。
    if max(abs(dx),abs(dy))>limit+(b-t)/2:
        return None
    return max(-limit,min(limit,dx)),max(-limit,min(limit,dy))




def room_no(frame):
    """从当前房号取得序号，失败时返回空。"""
    at=location(frame)
    return at[2] if at else None

@vision.frame_value
def field_goal(frame):
    """从同一帧取唯一任务原文。分派与实际操作共用裁边及分数，不要求第二个更窄读法再命中。"""
    # 国服 1080p 左上任务一行，实测用最后一框才完整读到事件。短框兼顾靠近交互时的动画。
    names=('与目标交互后开启战斗','选择一扇门进入下一房间','与目标交互后进行随机事件','交互后结算本局')
    # 宽行已读到完整目标时，窄裁片不能提供新信息。只有缺字时再沿行局部重定位。
    panel=vision.panel(frame,'房内')
    words=vision.words_at(panel,(70,284,342,328))
    if words and words[0][0] in (*names,'开启战斗') and readable(words[0][1]):
        return words[0][0]
    words=tuple(words)+tuple(vision.words_at(panel,(74,290,338,323),(70,284,241,324),
                                             (74,289,317,324),(70,284,321,328)))
    exact={t for t,q in words if t in names and readable(q)}
    near=set()
    if not exact:
        near={name for t,q in words if readable(q) and len(t)>=5 and not any(
              w in t for w in ('未开启','不可','无法','放弃','失败','领取','支付'))
              and (name:=shared.ocr_review.closest_text(t,names))}
    found=exact or near
    if layout.offset(frame,'任务') is None:
        # 原锚点多解时固定框可能只读出其中一条。实测的不同任务同帧出现就交分派补读。
        found.update(t.text for t in layout.expanded(frame,[(60,277,366,335)]).labels
                     if t.bounds and t.text in names and readable(t.confidence)
                     and line_shift(t,75,306) is not None)
    if len(found)>1:
        return '任务冲突'
    if found:
        return found.pop()
    # 直接进战时首帧显示“开启战斗”，并非等待按 F 的长句。
    # 仅供穿门后确认房号已变，不能以此替代沙漏前的交互提示。
    if any(readable(q) and (t=='开启战斗' or
           len(t)==4 and not any(w in t for w in ('未','不','无法','放弃','失败','领取'))
           and shared.ocr_review.closest_text(t,('开启战斗','开启事件','退房离店'))=='开启战斗')
           for t,q in words):
        return '开启战斗'
    hit=page_label(frame,names,(70,284,342,328))
    return hit.text if hit else None

def task(frame):
    """用同一帧的任务行区分沙漏和选门。只作为导航证据，F 仍需独立识别。"""
    at=location(frame)
    if at and hotel_pointer.captured(frame) and hotel_pointer.clear_view(frame):
        title=field_goal(frame)
        if title:
            return (*at,title) if title in ('与目标交互后开启战斗','选择一扇门进入下一房间') else None
        # 剑标和“择”叠在一起。整行与标题框都不清楚时，最后补读实测字芯。
        labels=vision.words_at(vision.panel(frame,'房内'),(74,289,317,324),(73,291,317,322),(73,295,311,321))
        if any(readable(score) and shared.ocr_review.closest_text(text,('选择一扇门进入下一房间',))
               and not any(w in text for w in ('未','不','无法')) for text,score in labels):
            return (*at,'选择一扇门进入下一房间')
        # 红黄灯点与“下”叠成“卡”。仅分离同一任务行的暖白字，
        # 实测 150、175 两档都能保留细笔画。两种裁边必须与完整任务一致，绝不猜错字。
        b,g,r=layout.crop(frame,(62,282,337,334),'任务').astype('int16').transpose(2,0,1)
        white=(b>=153)&(g>=175)&(r>=175)&(r-b<54)&(abs(g-b)<35)
        ink=cv2.cvtColor(white.astype('uint8')*255,cv2.COLOR_GRAY2BGR)
        vote=vision.words_at(ink,(8,2,259,46),(11,9,255,40))
        if (vote[0][0] in ('与目标交互后开启战斗','选择一扇门进入下一房间')
                and all(label==vote[0][0] and readable(score) for label,score in vote)):
            return (*at,vote[0][0])
        # 同一帧已经按原位窄框核出选门任务，装配入口却只看整句。复用同一现场识别器，
        # 不再把支持选门的证据在按 B 前当成未知页。exit_status 只查进度和指引，不调用 task。
        if exit_status(frame,numbers=False):
            return (*at,'选择一扇门进入下一房间')
    return None

def start_control(frame):
    """已入房的免费开启战斗只验证当前操控面和 F 同行文字，不绑定生命值或进度角标。"""
    if not hotel_pointer.captured(frame) or not combat_tool.clear(frame):
        return False
    label=layout.interaction_label(frame,'开启战斗',passage=True)
    if label:
        return True
    # 末房实际 F 和“开启战斗”清晰，徽章和红色特效与文字同行。只在漏读时按键帽找文字，
    # 不把装饰字芯、同行背景或血条遮挡当作开战条件。真实价格与另一项操作不能混入。
    panel=layout.expanded(frame,((891,530,1354,602),))
    if (panel.blocking_notice() or panel.dialog() or panel.has('购买','领取','恢复生命值','开启事件','退房离店',
            '消耗','确定','是否','支付','精力','充值','激励','兑换','补充')):
        return False
    keys=layout.remember(frame,'F字芯',lambda:position.f_glyphs(frame))
    if len(keys)!=1:
        return False
    x,y=keys[0]
    boxes=tuple(layout.clip(frame,(x+a,y-h,x+b,y+h)) for a,b,h in ((103,210,21),(94,228,25)))
    return any(readable(q) and shared.ocr_review.closest_text(layout.word(word),('开启战斗','开启事件','退房离店'),
               expected='开启战斗')=='开启战斗' for word,q in vision.words_at(frame,*boxes) if len(layout.word(word))>=3)


def start_hint(frame):
    """首次定位开战目标时返回实读进度。已交接位置由 start_control 单独核对后续的交互。"""
    if not start_control(frame):
        return None
    title=field_goal(frame)
    return room_no(frame) if title in (None,'与目标交互后开启战斗','开启战斗') else None

def first_room(ctx):
    """仅核本局登记的主题、难度及首房。F 已亮时直接交接，未亮时按同一沙漏目标靠近。"""
    from modules.hotel.hotel_routes import active_goal
    from modules.hotel.hotel_targets import approach_hourglass
    j=ctx.journal
    target=active_goal(j)
    insist(j.active and j.pending in (None,'start') and (j.pending or j.receipt('start')),
           '登记后缺少对应档位或有效登记')
    epoch=ctx.focus_epoch
    def entered(frame):
        """同帧核实层级、房号和当前任务。进度先出现或只露出一个 F 都不能确认进房。"""
        at=location(frame)
        if not at or at[:3]!=(target.theme,target.rank,1):
            return None
        if start_hint(frame)==1:
            return at,True
        goal=task(frame)
        if goal and goal[-1]=='与目标交互后开启战斗':
            return at,False
    # 42 秒是首房载入的观察余量。房号与任务已稳定时不再站在交互范围外空等。
    result=stable(ctx,entered,seconds=42 if j.pending else 7,frames=1)
    insist(result,'当前首房已变化，等待当前房间确认')
    place,near=result
    remember_room(place)
    if j.pending:
        recovered=j.last['step']=='city_rejoin'
        confirm(ctx,'start',target.name+(' · 续订后核实首房沙漏任务' if recovered else ' · 已核实首房沙漏'))
    if not near:
        insist(approach_hourglass(ctx,expected=place)==1,'首房沙漏交互范围待核')
    else:
        ctx.hotel_glass_ready=(j.seq,epoch,place)
        ctx.note('首房 · 沙漏前可直接开战')
    return 1

def activate(ctx,idx):
    """只登记一次本房沙漏，临按用新图核 F。若仍见原房同一沙漏，由分派交公共纠错复核。"""
    j=ctx.journal
    from modules.hotel.hotel_actions import fight_available
    insist(j.active and not j.pending and 1<=idx<=99 and fight_available(j,idx),
           '本房战斗已经提交或原局尚未核清')
    known=getattr(ctx,'hotel_glass_ready',None)
    ctx.hotel_glass_ready=None
    place=known[2] if known and known[:2]==(j.seq,ctx.focus_epoch) and known[2][2]==idx else None
    if not place:
        place=stable(ctx,lambda f:location(f) if start_hint(f)==idx else None,seconds=30,frames=1)
    from modules.hotel.hotel_routes import active_goal
    goal=active_goal(j)
    insist(place and place[:3]==(goal.theme,goal.rank,idx),'尚未出现本档唯一开启战斗提示')
    def match(frame):
        """临按只核原窗口下实际的 F 开启战斗，已绑定的沙漏所在房不再重读。"""
        return start_control(frame)
    press(ctx,'fight_'+str(idx),match,detail='沙漏 F · '+str(idx)+'/'+str(place[3]))

def health_line(frame):
    """同帧读取完整生命值，缺项时由血量模块扩大范围复读。"""
    from modules.hotel.hotel_support import health_numbers
    pair=health_numbers(frame)
    return f'{pair[0]}/{pair[1]}' if pair and pair[0] else None

@vision.frame_value
def door_offset(frame):
    """门牌压住任务中段时，用唯一实测句首重定位两侧文字和金星，偏移只应用一次。"""
    base=layout.offset(frame,'任务')
    if base is not None:
        return base
    labels=layout.matches(frame,(58,277,336,332),r'选择(?:一扇门?)?.*',score=PAGE_MIN)
    starts={delta for t in labels if (delta:=line_shift(t,75,306)) is not None}
    if not starts:
        # 首领门名覆盖后半句时，原行检测为空。扩大上下文查句首，仍按本轮行首位置过滤。
        starts={line_shift(t,75,306) for t in door_prefixes(frame)}
        starts.discard(None)
    return starts.pop() if len(starts)==1 else None


@vision.frame_value
def door_prefixes(frame):
    """在完整角标内补找选门句首。它只允许转开遮挡，不作为完整选门、行走或领取证据。"""
    page=layout.expanded(frame,((7,103,511,385),))
    return tuple(t for t in page.labels if t.bounds and readable(t.confidence)
                 and layout.word(t.text).startswith('选择一扇门')
                 and line_shift(t,75,306) is not None)


@vision.frame_value
def door_fragments(frame):
    """分开保留选门行的两端与金星。门名挡住中间时，原地转镜与行走有不同的依据。"""
    # 覆盖物中心 (221,305)。任务原文左五字从 x80 到 x180，右三字在 x240 到 x300。
    # 两侧的完整短词只可能同时出现在选门行。任务金星位于 (52,308)，不读可能在下一行出现的精力提示。
    base=door_offset(frame)
    # 进度栏的蓝色商店标志覆盖了任务中段。句首消失时取同一栏的偏移，不叠加位移。
    delta=base or layout.offset(frame,'进度') or layout.offset(frame,'房号') or (0,0)
    def read(*boxes):
        actual=[layout.shifted(box,delta) for box in boxes]
        if not all(actual):
            return [('',0.)]*len(boxes)
        return vision.words_at(frame,*actual)
    a,b,c,d=read((73,288,184,324),(76,292,182,321),(234,288,309,325),(237,292,305,321))
    first=any(layout.word(t).startswith('选择一扇门') and readable(q) for t,q in (a,b))
    last=any(layout.word(t).endswith('房间') and readable(q) for t,q in (c,d))
    if not last:
        last=any(layout.word(t).endswith('房间') and readable(q) for t,q in
                 read((255,290,311,325),(258,292,307,322)))
    if not first:
        # “补给商店”的起笔可压到第三个字。只取仍露出的句首，两侧分开识别，不再要求完整五字。
        first=any(layout.word(t).startswith('选择') and readable(q) for t,q in
                  ((a,b)+tuple(read((74,288,124,325),(76,291,121,323)))))
    # 句首 OCR 框有留白抖动。金星必须在已核两端文字左侧、与该行相交，不再要求命中中央十像素。
    tile=layout.crop(frame,(24,281,76,334),('偏移',*delta),required=True)
    b,g,r=tile.astype('int16').transpose(2,0,1)
    gold=((r>b+51)&(g>b+28)&(r>151)&(g>126)).astype('uint8')
    marks=cv2.connectedComponentsWithStats(gold)[2][1:].tolist()
    star=any(n>25 and .35<w/h<2.6 and max(w,h)<=tile.shape[0]*.8 for _,_,w,h,n in marks)
    return first,last,star


def door_text(frame):
    """两端文字和任务金星共同成立。只有半句时继续走转镜识别，不作为行走或交互证据。"""
    return all(door_fragments(frame))


@vision.frame_value
def field_wallet(frame):
    """同房 HUD 的临时券。整行检测漏掉单字时按当帧进度栏定位整串浅色笔画，仍实读金额。"""
    pattern=r'[0-9]{1,5}'
    amount=layout.number(frame,((105,207,184,248),(109,210,181,245),(106,211,177,247)),pattern)
    if amount is not None:
        return amount
    # 三框均读出 0，整行检测却只找到下一行难度。券数字实际位于 110..122，
    # 219..235，紧随左侧券标。整栏覆盖五位数，字形触边、重叠或不同取景不一致交新帧。
    delta=layout.offset(frame,'进度') or layout.offset(frame,'房号')
    area=layout.shifted((102,206,205,244),delta) if delta is not None else None
    bounds=shared.light_number_bounds(frame,area) if area else None
    if not bounds and area:
        # 右侧装饰线穿过任务栏下沿，105 灰阶的整串包围框落在边界。只补一次高对比
        # 笔画定位，识字仍同时读完整原栏和实测框，不能从窄框或前笔购买推算金额。
        bounds=shared.light_number_bounds(frame,area,floor=145)
    if not bounds:
        return None
    boxes=shared.digit_crops(frame,bounds)
    return shared.local_value(frame,(area,*boxes),pattern)

def exit_status(frame,*,numbers=True):
    """确认完整选门提示及房号。仅在选路、核账或记录状态时读券和血量，转向追踪返回同形空值。"""
    idx=room_no(frame)
    if idx is None or not hotel_pointer.captured(frame) or not combat_tool.clear(frame):
        return None
    title=field_goal(frame)
    if title and title!='选择一扇门进入下一房间':
        return None
    # 复用同帧完整任务，不再要求更窄的旧框重读。缺字时再由两侧和金星互证。
    if not title and not door_text(frame):
        # 原房号和难度已核实。普通门图标可能正好落在量词“一扇”上，左右分框交叉验证。
        delta=door_offset(frame)
        def task_read(*boxes):
            # 短句不一定生成完整的“任务”锚点。分框与去底图跟随同帧实测句首。
            areas=[layout.shifted(box,delta or (0,0)) for box in boxes]
            return vision.words_at(frame,*areas) if all(areas) else [('',0.)]*len(areas)
        left,right=task_read((75,288,126,326),(164,289,314,327))
        split=(left[0]=='选择' and readable(left[1]) and right[0]=='门进入下一房间' and readable(right[1]))
        if not split and not any(t=='选择一扇门进入下一房间' and readable(q) for t,q in
                                 task_read((73,291,317,322),(73,295,311,321),(75,287,320,323),(74,291,308,322))):
            # 末字靠近红色灯光，实际会被追加一个形近字。仅保留同一行的近白色笔画再读两次。
            a=layout.crop(frame,(72,289,318,327),('偏移',*(delta or (0,0))),required=True).astype('int16')
            bright=np.clip((a.min(axis=2)-141)*3,0,255).astype('uint8')
            cleaned=cv2.cvtColor(bright,cv2.COLOR_GRAY2BGR)
            reread=vision.words_at(cleaned,(0,0,246,38),(1,3,235,35))
            if not all(t=='选择一扇门进入下一房间' and readable(q) for t,q in reread):
                area=layout.expanded(frame,[(29,278,365,335)]).safe()
                if not any(t.text=='选择一扇门进入下一房间' and readable(t.confidence)
                           and t.bounds and position.near(t.x,t.y,192,307) for t in area.labels):
                    return None
    if not numbers:
        return idx,None,None
    return idx,field_wallet(frame),health_line(frame)
