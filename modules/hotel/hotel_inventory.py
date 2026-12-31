"""旅馆局内物品与配装。核对实际选门任务，沿用同一控制器、账号和托管松键。"""
from modules.hotel import hotel_layout as layout
from modules.hotel import hotel_pointer
from modules.hotel import hotel_vision as vision
from modules.combat import combat_tool
from modules.hotel.hotel_room import task
from modules.hotel.hotel_session import insist
from modules.hotel.hotel_actions import stable,press,confirm,NAV_RESPONSE

def bag_source(frame):
    """B 是选门页的固定快捷键。辨清本房、任务和操作状态即可，不再要求 B 单字多框过票。"""
    info=task(frame)
    return info if info and info[-1]=='选择一扇门进入下一房间' else None

@vision.frame_value
def mode_button(frame):
    """返回当前展开的模式名。点击另一侧缩略图才能切换，槽位另行读取。"""
    # 两个状态各从自身锚点复读。切换时老按钮淡出，不能让它带偏已出现的新按钮。
    left,a,b=vision.words_at(vision.panel(frame,'配装'),(1659,593,1805,648),(1731,595,1861,644),(1726,594,1877,646),
        names=('智能装配','手动装备'))
    manual=a[0]==b[0]=='手动装备' and vision.page_score(a[1]) and vision.page_score(b[1])
    smart=left[0]=='智能装配' and vision.page_score(left[1])
    # 页面右移时留白可能越界，完整的实测原文仍有效。另一种模式也存在时继续等淡出。
    if not manual and layout.offset(frame,'手动') is not None:
        manual=layout.one(frame,'手动装备',(1726,594,1877,646)) is not None
    if not smart and layout.offset(frame,'模式') is not None:
        smart=layout.one(frame,'智能装配',(1659,593,1805,648)) is not None
    # 两个展开态同时可见时等待切换结束，不能把正在生效的智能装配再切一次。
    if manual==smart:
        return None
    return '手动装备' if manual else '智能装配'

@vision.frame_value
def bag_title(frame):
    """只认装配页标题。未确定页面时不再按 B，留给后继识别。"""
    # B 页的催化剂标题在右下半部，与智能装配同一行。顶部仅有四个页签图案。
    title=vision.words_at(vision.panel(frame,'配装'),(1363,595,1464,644),names='催化剂')[0]
    if title[0]=='催化剂' and vision.page_score(title[1]) and mode_button(frame):
        return '催化剂'
    return None

@vision.frame_value
def bag_visible(frame):
    """装配标题和展开项可能分时淡出。任一仍可见时不能用底层房号认定已经退出或 B 未生效。"""
    return bool(bag_title(frame) or mode_button(frame)
                or any(layout.offset(frame,key) is not None for key in ('装配','模式','手动')))


@vision.frame_value
def bag_clear(frame):
    """首次切换、首次关闭和原页纠错均核同一装配标题及中央遮挡。"""
    if bag_title(frame)!='催化剂':
        return False
    panel=layout.expanded(frame,[(560,305,1325,780)]).safe()
    return not panel.dialog() and not panel.blocking_notice() and not panel.has('取消','确认','是否')


def smart_icon(frame):
    """手动按钮和同一选择器左图标。只取内核对比明确的缩略图，不点击未定位区域。"""
    hit=layout.one(frame,'手动装备',(1726,594,1877,646))
    if not hit or not hit.bounds or not bag_clear(frame):
        return None
    dx,dy=int(hit.x-1796),int(hit.y-621)
    box=layout.shifted((1661,601,1700,640),(dx,dy))
    if not box or box[2]>hit.bounds[0]:
        return None
    tile=layout.crop(frame,box).min(2)
    contrast=tile[5:-5,5:-5]
    if contrast.std()<15 or contrast.max()-contrast.min()<50:
        return None
    return layout.Control('智能装配图标',layout.center(box),box)


def bag_stamp(place):
    """把本房主题、难度、进度和任务编码成开包来路。仅用于比对，不从旧记录填充当前读数。"""
    return '|'.join(map(str,place))

def active_bag(j):
    """核实本局最近一次开包已被确认，且从那以后还没有成功关包。返回原房标识。"""
    source=j.origin('bag_open')
    opened=j.receipt('bag_open')
    closed=j.receipt('bag_close')
    insist(source and source['result'] and opened and opened['n']>source['n']
           and (not closed or closed['n']<source['n']),'没有同房开包的有效来路')
    return source['result']

def open_bag(ctx,*,source=None):
    """从本房选门页打开局内背包。实发前独立检查新图，已发送只复核后继。"""
    j=ctx.journal
    if not j.pending:
        if source is None:
            frame=vision.current_frame(ctx)
            source=(bag_source(frame) if frame is not None else None) or stable(ctx,bag_source,seconds=1.35,frames=1)
            insist(source and hotel_pointer.locked(ctx,ctx.hotel_last_frame),'待核本房选门任务和自由操作状态')
        # 分派入口已核同图控制状态。只在上面的独立查验入口补查，实际按键仍读新图。
        insist(j.active,'本局已结束，不再打开配装')
        ctx.note('第'+str(source[2])+'房 · 查验催化剂和协战')
        # 首房实测首次短按留在原页，约 .11 秒的一次按键进入配装。仍只由看护发送一次。
        press(ctx,'bag_open',lambda f:hotel_pointer.locked(ctx,f) and bag_source(f)==source and not bag_visible(f),'hotel_bag',
              duration=.11,detail=bag_stamp(source))
    origin=j.origin('bag_open')
    insist(j.pending=='bag_open' and origin,'先核实上一动作')
    from modules.hotel.hotel_pages import delivery_age,Switched
    def successor(frame):
        """装配出现即交接。取帧时仍在切页宽限内的旧任务不能证明按键未生效。"""
        age=delivery_age(ctx,frame)
        if bag_title(frame):
            return '催化剂'
        if j.pending_send and age>=NAV_RESPONSE:
            return _bag_field(ctx,frame,origin['result'])
    # 沿用公共响应宽限，留 stable 的一个取样间隔辨明后继。未知页仍交原公共补读。
    found=stable(ctx,successor,seconds=NAV_RESPONSE+.13,frames=1)
    if found=='催化剂':
        confirm(ctx,'bag_open','本局催化剂页')
        return
    if found:
        field_after_b(ctx,ctx.hotel_last_frame,first=found)
        # arrange 也会从待核的开包动作进入。原页处理后只交回分派，不走配装或直接再按。
        raise Switched('背包后继已交原房复核，重新判页')
    ctx.note('背包已发 · 未见配装标题，仅查本房后继，不重按')


def _bag_field(ctx,frame,expected):
    """只返回实际读到且与原单相符的选门任务。渐显、遮挡、失去操作状态时不认原页。"""
    if bag_visible(frame) or not hotel_pointer.locked(ctx,frame):
        return None
    at=bag_source(frame)
    if at and bag_stamp(at)==expected:
        return expected


def field_after_b(ctx,frame,*,first=None):
    """B 已发且仍在原选门页时核对前台、锁鼠和两帧同房任务，保留原按键结果。"""
    from modules.hotel.hotel_pages import delivery_age,Switched
    j=ctx.journal
    source=j.origin('bag_open')
    insist(source and j.pending_send and j.pending=='bag_open','缺少原 B 键记录')
    expected=source['result']
    def field(f):
        """第二帧若已切到配装，原单交给当前页面，不继续等旧选门任务。"""
        if bag_title(f):
            raise Switched('已见配装，交回原开包单')
        return _bag_field(ctx,f,expected)
    if first!=expected or frame is not ctx.hotel_last_frame:
        # 外层分派直接读到选门时也保留刚松键后的切页时间。取新帧，不在此补按。
        if delivery_age(ctx,frame)<NAV_RESPONSE:
            return ctx.check()
        first=field(frame)
    if not stable(ctx,field,first=first,seconds=1.0):
        from modules.hotel.hotel_pages import wait_missing
        return wait_missing(ctx,ctx.hotel_last_frame,'开包后原房任务或装配后继待核')
    insist(ctx.hotel_window_ok(),'开包后窗口或当前号不符，保留原按键')
    from modules.recovery import incidents
    incidents.signal(ctx,'same_page',frame=ctx.hotel_last_frame,attempt=1)
    j.record('原页','bag_open',source['result'])
    count=unchanged_attempts(j,source['result'])
    # 已核实智能装配的同一局不重复开包。首次装配最多再尝试一次，仍留在原页就下个房间再核。
    closed=j.receipt('bag_close')
    if count>=2 or (closed and closed['result'].endswith(' · 智能')):
        # need_check 只略过本批已核原页的物品，不把整个房间列入跳过名单。
        ctx.hotel_bag_skip=None
        ctx.note('B 后仍在原选门页 · 保留配装，下次有新物品再核实')
    else:
        ctx.note('两帧均在原选门页 · 下一帧重新定位背包')


def close_bag(ctx):
    """离开已确认的装配页。只在返回任务和房间提示都已复现时核清，不重复按键。"""
    j=ctx.journal
    expected=active_bag(j)
    if not j.pending:
        # press 和看护仍会在按键前各自认当前标题。不重复等一轮与它们完全相同的装配页。
        press(ctx,'bag_close',bag_clear,'esc',detail=expected)
    source=j.origin('bag_close')
    insist(j.pending=='bag_close' and source and source['result']==expected,'先核对当前页的上一步')
    def returned(frame):
        """关包后只认本次开包的原房与原任务。不同房的 B 键不能清账。"""
        if bag_visible(frame):
            return None
        at=task(frame)
        return at if at and bag_stamp(at)==expected else None
    at=stable(ctx,returned,seconds=6,frames=1)
    insist(at,'关闭背包后等待原房间')
    flag=' · 智能' if getattr(ctx,'hotel_checked_mode',None)==j.begin else ''
    confirm(ctx,'bag_close','返回 '+str(at)+flag)

# 三档实机 B 页：上弧三个主控槽，左、下、右各一个协战槽。首行七列，行距及列距 74。
SLOTS=((1557,244),(1621,208),(1685,244),(1452,380),(1621,548),(1790,380))
GRID=tuple((1402+74*i,696+74*k) for k in range(4) for i in range(7))

@vision.frame_value
def loadout(frame):
    """读六个装备图标及背包前四行。返回占位与粗略图形指纹，不依赖姓名、角色外观或场景。"""
    import cv2
    if not bag_clear(frame):
        return None
    def mark(pair):
        """空槽中心无亮色，实测已装备中心亮点超过 980，空槽接近零。压缩成四乘四明暗格。"""
        x,y=pair
        # 分身输入法曾挡住末行右侧图标。各格统一先取随装配面板移动的内核，不把旧遮挡高度当作格线。
        area=layout.shifted((x-19,y-19,x+19,y+19),layout.offset(frame,'装配'))
        if not area:
            return '?'
        tile=layout.crop(frame,area)
        # 浮条只遮住下面时仍有上方约 22 行。两种取样均需足够的亮点和内部明暗。
        if (tile.min(2)>142).sum()>=135 and tile.std()>=17 and tile[22:].std()<10:
            tile=tile[:22]
        if (tile.min(2)>142).sum()<135 or tile.std()<17:
            return '-'
        # 浅底深色符号是催化剂图标。只在图标内部区分，忽略外围选中光和粒子。
        cells=cv2.resize(tile.min(2),(4,4),interpolation=cv2.INTER_AREA).reshape(-1)
        return format(sum(1<<i for i,n in enumerate(cells) if n>=145),'04x')
    return tuple(map(mark,SLOTS)),tuple(m for m in map(mark,GRID) if m!='-')

def equipment_update(j,row,smart):
    """本局需要另查实装的新增物品。无价提示不等于已取得某一件。"""
    state,step=row['state'],row['step']
    if state=='提示':
        return not smart and row['result'].startswith(('event_end_','answer_','talk_','open_event'))
    if state!='确认':
        return False
    if step.startswith('buy_'):
        source=j.origin(step)
        return bool(source and source['n']<row['n'] and source['result']=='催化剂')
    if step.startswith('bought_gem_'):
        return True
    if smart:
        return False
    return (step.startswith(('equip_','reshape_')) or
            step.startswith(('event_end_','talk_','answer_','open_event')) and row['result'].startswith('实收催化剂 '))

def bag_batch(j,*,shopping=True):
    """最近关包或新物品形成核验边界。同房后来的采购不沿用上一批的补按次数。"""
    last=j.receipt('bag_close') or j.entry
    smart=last['result'].endswith(' · 智能')
    # 同局智能装配已经核准。实装槽数只影响下一家店的选品，离柜不必开关一次背包。
    if smart and not shopping:
        return last['n'],smart,False
    for pos in range(j.seq-1,last['n']-1,-1):
        row=j.history[pos]
        if equipment_update(j,row,smart):
            return row['n'],smart,True
    legacy=not smart and any(row['state']=='确认' and row['step'].startswith('smart_')
        and row['result'].startswith('智能装配已开') for row in j.history[j.begin-1:])
    return last['n'],smart,legacy

def unchanged_attempts(j,stamp):
    """仅计本批真正发过且已由同房后继判为未打开的 B。"""
    lower=bag_batch(j)[0]
    return sum(row['state']=='原页' and row['step']=='bag_open' and row['result']==stamp
               for row in j.history[lower:])

def need_check(j,*,shopping=False,batch=None):
    """未核智能时按新增物查实装。已核智能时仅在下家选品前更新有新增的配装。"""
    if not j.active:
        return False
    lower,smart,needed=batch if batch is not None else bag_batch(j,shopping=shopping)
    if not needed:
        return False
    # 原页记录的房号、任务及送达号已由 Journal.apply 核实。
    for row in reversed(j.history[lower:]):
        if row['state']=='原页' and row['step']=='bag_open':
            return not smart and unchanged_attempts(j,row['result'])<2
    return True

def postpone_bag(ctx,idx):
    """未发 B 且已局部重读。仅延后本房这一批的可选配装，不碰已发、待核或下一批物品。"""
    j=ctx.journal
    insist(j.active and not j.pending and not j.interposed and not j.broken,'背包有未核动作，先查实际后继')
    ctx.hotel_bag_skip=(j.begin,idx,bag_batch(j)[0],ctx.focus_epoch)
    ctx.note(f'第{idx}房 · 选门视角暂不适合开包，B 未发，保留配装继续寻路')


def check_before_door(ctx,frame,idx,*,shopping):
    """开包只影响配装。已有选门页先复用分派结果，局部缺字不拦寻路、补给或脱困。"""
    j=ctx.journal
    if not j.active:
        return False
    status=bag_batch(j,shopping=shopping)
    if not need_check(j,batch=status):
        return False
    batch=(j.begin,idx,status[0],ctx.focus_epoch)
    if getattr(ctx,'hotel_bag_skip',None)==batch:
        return False
    source=bag_source(frame)
    if source and source[2]==idx and hotel_pointer.locked(ctx,frame):
        open_bag(ctx,source=source)
        return True
    from modules.recovery import incidents
    from modules.hotel.hotel_pages import Switched
    incidents.signal(ctx,'read',frame=frame,target_valid=False)
    fresh=ctx.diagnostic_frame()
    if batch[-1]!=ctx.focus_epoch:
        raise Switched('原窗变化，重找选门页')
    source=bag_source(fresh)
    if source and source[2]==idx and hotel_pointer.locked(ctx,fresh):
        open_bag(ctx,source=source)
        return True
    # 只有分派器已确认选门，且此时还未尝试按 B。下一轮从新图决定转镜、选门或服务。
    postpone_bag(ctx,idx)
    raise Switched('本房开包尚未发出，重新识别当前任务')


def fingerprint(state):
    """编码槽位图案和待装数量，用于已经发出的智能装配重启核对，只保存非身份图标摘要。"""
    equipped,loose=state
    return '.'.join(equipped)+'x'+('?' if '?' in loose else str(len(loose)))


def counts(state):
    """缺图格既不算实装也不算空位。模式切换无需依赖无关格子的数量。"""
    def shown(group):
        return '待核' if '?' in group else str(len(group)-group.count('-'))
    slots,loose=state
    return '主控 '+shown(slots[:3])+'/3 · 协战 '+shown(slots[3:])+'/3 · 待装 '+shown(loose)

def loadout_mode(frame):
    """同一张装配页同时取得槽位和模式，避免把切换前的格位与切换后的按钮配成一组。"""
    state=loadout(frame)
    mode=mode_button(frame) if state else None
    return (state,mode) if mode else None

def arrange(ctx):
    """已自动装上时不额外点击。仅有未装候选且智能装配键明确时检查一次实际效果。"""
    from modules.hotel.hotel_actions import click
    j=ctx.journal
    if j.pending=='bag_close':
        return close_bag(ctx)
    if j.pending=='bag_open':
        open_bag(ctx)
        insist(not j.pending,'正在进入本房配装页')
    last=(j.confirmed or {}).get('step','')
    if not j.pending and last!='bag_open' and not last.startswith('smart_'):
        open_bag(ctx)
        insist(not j.pending,'等待 B 页标题')
    active_bag(j)
    if not j.pending and not last.startswith('smart_'):
        frame=vision.current_frame(ctx)
        view=(loadout_mode(frame) if frame is not None else None) or stable(ctx,loadout_mode,seconds=4,frames=1)
        insist(view,'催化剂格位尚未稳定')
        before,mode=view
        ctx.hotel_loadout=(j.begin,before[0])
        ctx.note(mode+' · '+counts(before))
        if mode=='手动装备':
            def button(frame):
                """只在当前模式确认为手动时切换，临按仍要实见同一图标和未遮挡的装配页。"""
                return smart_icon(frame) if mode_button(frame)=='手动装备' else None
            click(ctx,'smart_on_'+fingerprint(before),button,'选择左侧智能装配，核实展开状态与实装数')
        else:
            ctx.hotel_checked_mode=j.begin
    if j.pending:
        insist(j.pending.startswith('smart_on_'),'等待装配步骤回读')
        source=j.pending.removeprefix('smart_on_')
        def switched(frame):
            """等左侧智能装配展开，返回同帧装备和背包内容，不借用切换前的读数。"""
            view=loadout_mode(frame)
            return view[0] if view and view[1]=='智能装配' else None
        after=stable(ctx,switched,seconds=4,frames=1)
        insist(after,'等待智能模式切换，已发不重按')
        delta='部分格位待核' if '?' in source+fingerprint(after) else '槽位有变化' if fingerprint(after)!=source else '保留原配装'
        summary='智能装配展开 · '+delta+' · '+counts(after)
        ctx.hotel_loadout=(j.begin,after[0])
        confirm(ctx,j.pending,summary)
        ctx.hotel_checked_mode=j.begin

    close_bag(ctx)
