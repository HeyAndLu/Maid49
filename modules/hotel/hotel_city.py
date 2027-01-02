"""国服城市到旅馆的独立导航。只打开待办与任务选定的旅馆，按实际后继或原卡证据纠错。"""
from modules.hotel import hotel_layout as layout
from modules.control.vision import position
import re
import time
from modules.hotel.hotel_routes import BY_NAME,active_goal
from modules.hotel import hotel_vision as vision
from modules.management.energy import energy
from modules.hotel.hotel_actions import NAV_RESPONSE,stable,click,press,confirm,repair_navigation
from modules.hotel.hotel_session import insist
from modules.hotel.hotel_lobby import page_label,page_button,page_word,readable,PAGE_MIN

# 1080p 城市右上 Alt 和右下动作键沿用项目的自由行动判断。中间专看确认框和遮挡。
BLOCKS=((443,224,1477,313),(523,406,1397,646),(481,703,1439,827))
def city(frame):
    """协助识别传送结束后的城市场景，不能以场景确认账号。"""
    from modules.control.vision.vision import exploration
    return bool(exploration(frame))

@vision.frame_value
def header(frame):
    """读待办事项当前页签，附近同名冲突时不借用页签行。"""
    return energy.agenda_title(layout.expanded(frame,[(42,12,375,135)]))

def menu_card(frame):
    """只从已核号主菜单打开唯一的待办事项。"""
    from modules.session.navigation import field
    page=layout.expanded(frame,[(356,415,856,513),(359,546,867,646),(720,330,1345,670)]).safe()
    target=field.target(page,'agenda',frame)
    if target and readable(target.confidence) and not page.dialog() and not page.blocking_notice():
        return layout.measured(target)

def agenda(ctx):
    """每次授权从核号返回的主菜单进入待办，不在城市发送快捷键。"""
    j=ctx.journal
    insist(j.pending in (None,'city_item'),'另有未核实的操作，保留原进度')
    if not j.pending:
        click(ctx,'city_item',menu_card,'主菜单 · 打开待办事项')
    title=stable(ctx,header,seconds=30,frames=1)
    insist(title,'待办卡片已发，等待标题')
    confirm(ctx,'city_item','待办事项 · '+title)
    return title

TAB='希尔伯特旅馆'
NO_TAB='待办未显示旅馆入口'

def hotel_tab(frame):
    """仅核顶部五栏中间的旅馆。城中漫游任务也有同名文本，绝不在列表内取点。"""
    if header(frame) not in ('城中漫游','历练','假想实验','作战范式'):
        return None
    # 首帧文字中心 215，待办入场后落至 239。实际标签底板高约 48，
    # 点击取文字附近偏向常态中心的交集，不把移动的文字窄框当作整块按钮。
    item=page_label(frame,TAB,(907,212,1079,269))
    if not item or not item.bounds or not vision.clear(frame):
        return None
    l,t,r,b=map(int,item.bounds)
    y=int(item.y)
    half=max(15,min(23,b-t))
    point=(int(item.x),max(y-half//2,min(239,y+half//2)))
    return layout.Control(TAB,point,(l,y-half,r,y+half+1))

def _daily_tab(frame):
    """优先找旅馆。只有实见第三栏被作战范式占用时才能跳过，空白和漏字照常补读。"""
    target=hotel_tab(frame)
    if target or header(frame) not in ('城中漫游','历练','作战范式'):
        return target
    # 1080p 三栏待办的第三栏与五栏待办的旅馆共用位置。只读页签带，不采信下方任务文案。
    third=page_label(frame,'作战范式',(836,192,1100,283))
    if third and not page_label(frame,TAB,(244,192,1664,283)) and vision.clear(frame):
        return NO_TAB


def tab(ctx):
    """在已打开的待办进入旅馆资料卡，打开后仍待核实前往按钮。"""
    j=ctx.journal
    if j.pending!='city_tab':
        title='历练' if vars(ctx).pop('hotel_from_training',False) else agenda(ctx)
        if title==TAB:
            return
        insist(title and not j.pending,'待办切栏前缺少有效标题')
        caption='待办事项 · 查看希尔伯特旅馆页签'
        if hasattr(ctx,'_daily_hotel_row') and not (j.active or j.broken or j.deferred() or j.interposed or j.relocation):
            from modules.hotel.hotel_actions import send_located
            epoch=ctx.focus_epoch
            choice=stable(ctx,_daily_tab,frames=1,transition=True,for_click=True)
            insist(choice is not None,'待办未认清旅馆或第三栏，已补读，保留本号余项')
            if choice==NO_TAB:
                ctx.check()
                insist(ctx.hotel_window_ok() and not j.pending,'待办原窗口或旅馆记录已变化')
                return NO_TAB
            # 复用刚定位的本帧按钮。真正发送和临按仍走公共输入，不能把布局结论当成点击目标。
            send_located(ctx,'city_tab',hotel_tab,caption,'',choice,epoch)
        else:
            click(ctx,'city_tab',hotel_tab,caption)
    insist(stable(ctx,lambda f:TAB if header(f)==TAB else None,seconds=9,frames=1,transition=True),'等待旅馆栏目')
    confirm(ctx,'city_tab','待办事项 · 希尔伯特旅馆')

# 卡片中间空白与左下兑换进度相距两百余像素。周积分数字仅校验格式，每次取当前实值。
CARD=[(284,314,614,402),(455,665,786,732),(822,197,1096,275),(900,406,1350,637)]
@vision.frame_value
def _card_primary(frame):
    """同帧合读待办、旅馆、周积分、卡名与遮挡。只返回本卡实测标题，不点兑换。"""
    # 同一帧按上方页签、下方资料卡拼成两条，避免先后十次 OCR 令未按下的目标失效。
    p=layout.expanded(frame,[(60,15,1094,415),(300,403,1390,812)])
    if not p.has(TAB) or not p.has('待办事项') or p.blocking_notice():
        return None
    safe=energy.navigation(p)
    if safe.has('积分兑换'):
        # 还没读齐本卡证据，不能把缺字当成真正弹窗，也不允许点击。
        return None
    if energy.agenda_title(safe)!=TAB or safe.dialog() or safe.has('是否','消耗','放弃','重新开始','领取'):
        return None
    top=safe.only(('待办事项',),(65,20,245,65))
    name=safe.exact((TAB,),CARD[1])
    scores=[t for t in safe.labels if t.bounds and t.confidence>.60
            and position.inside(t.x,t.y,CARD[0]) and re.fullmatch(r'每周积分[0-9]+/[0-9]+',t.text)]
    if top and name and name.bounds and len(scores)==1 and top.y<scores[0].y<name.y:
        return layout.measured(name)



def card_clear(frame,label,tab,score):
    """兑换进度仅在同一张已核对的待办卡内剥离。中央按钮、重名和其他收费提示继续拦截。"""
    # 左边保留整行积分说明，避免中央裁边只剩「兑换」两个字而无法与实测标签合并。
    center=layout.expanded(frame,[(300,281,1390,812)])
    if center.has('兑换'):
        mark=page_label(frame,'积分兑换',(370,740,484,800))
        title=page_label(frame,'待办事项',(65,20,245,65))
        heading=page_label(frame,TAB,(65,61,272,125))
        # 待办标题、旅馆页名、页签、卡名以及本卡周积分已经齐全。邻页“历练”
        # 即使漏字也不改变此卡的归属，只剥离同一实测进度行，仍保留其他兑换和弹窗。
        if not (mark and title and heading and mark.bounds and score
                and title.y<heading.y<tab.y<score.y<label.y<mark.y
                and mark.x<label.x<tab.x and not center.blocking_notice()):
            return False
        center=center.without_controls(mark)
    return not center.safe().blocking_notice() and not center.has('是否','消耗','放弃','重新开始')


def _card_detail(frame):
    """按页名、页签与实际卡名确定旅馆。仅剥离兑换说明时需要本卡积分行，不以积分数判权限。"""
    if header(frame)!=TAB:
        return None
    label=page_label(frame,TAB,CARD[1])
    tab=page_label(frame,TAB,CARD[2])
    scores=layout.matches(frame,CARD[0],r'每周积分[0-9]+/[0-9]+',score=PAGE_MIN)
    score=scores[0] if len(scores)==1 else None
    if (label and tab and tab.y<label.y and card_clear(frame,label,tab,score)
            and not layout.expanded(frame,[CARD[3]]).safe().has('是否','消耗','放弃','重新开始')):
        return layout.measured(label)


@vision.frame_value
def card(frame):
    """先看同一帧的资料卡，缺项再分开定位页签与操作行。"""
    # 页名与其下的实际旅馆卡名足以判断。积分是独立进度，不能让它的数字挡住导航。
    label=page_label(frame,TAB,CARD[1])
    if not label:
        # 切栏时页名已到，卡图还在淡入。不要为这张图反复整页查积分或兑换。
        return None
    if header(frame)==TAB:
        # 沿用 vision.clear 的中央遮挡区。加载字样透出时，底层仍能看到卡名也不能重发。
        center=vision.sections(frame,[position.expand((530,281,1390,762))]).safe()
        if center.has('正在传送','传送中','正在加载','加载中'):
            return None
        if not center.blocking_notice():
            return layout.measured(label)
    return _card_primary(frame) or _card_detail(frame)

@vision.frame_value
def lobby_title(frame):
    """离开待办后先核大厅标题；确认原局前不按主题、新开、放弃或领取。"""
    boxes=((40,30,320,106),(50,169,276,365),(1600,36,1780,100))
    p=layout.expanded(frame,boxes)
    def seen(names,box):
        return any(position.inside(t.x,t.y,box) and page_word(frame,t,names) for t in p.labels)
    if (not p.has('待办事项') and seen((TAB,),boxes[0]) and not weekly_layer(frame)
            and (seen(('会员特权','每周报酬'),boxes[1]) or seen(('规则说明',),boxes[2]))):
        return '旅馆大厅'
    return None

@vision.frame_value
def weekly_layer(frame):
    """周报的档位栏加任一标题足以排除底下的大厅。旧样式没有金栏时沿用两标题。"""
    from modules.hotel.hotel_lobby import weekly_heads
    headers=weekly_heads(frame)
    title=page_label(frame,'每周报酬',(529,282,844,392))
    if headers and title:
        return True
    return bool((headers or title) and page_label(frame,'功绩进度',(1496,700,1710,808)))


@vision.frame_value
def weekly_report(frame):
    """周切换后入住前会弹出每周报酬进度层。只允许关闭，绝不点击任何一格。"""
    if not weekly_layer(frame):
        return None
    from modules.hotel.hotel_lobby import weekly_heads
    if weekly_heads(frame):
        return '旅馆每周报酬'
    p=layout.expanded(frame,((525,286,1474,461),(1494,696,1802,835),(562,526,1432,697)))
    if p.blocking_notice() or p.has('确定','是否','取消','领取','消耗','兑换','购买','选择奖励'):
        return None
    # 本周阶梯为 500 至 3000。以实测数列顺序确认浮层，允许动画期间缺格。
    values={str(500*i) for i in range(1,7)}
    steps=sorted((t.x,int(t.text)) for t in p.labels if t.text in values and t.confidence>.60
                 and position.inside(t.x,t.y,(525,385,1425,448)))
    if len(steps)>=3 and all(a[1]<b[1] for a,b in zip(steps,steps[1:])):
        return '旅馆每周报酬'
    return None


@vision.frame_value
def detail_back(frame):
    """只为退到大厅辨认同主题题名、详情和实测操作行，绝不给终止或续订授权。"""
    from modules.hotel.hotel_routes import THEMES
    from modules.hotel.hotel_checkout import back_button
    p=layout.expanded(frame,[(40,19,380,118),(1412,62,1876,338),(1401,898,1895,1030),(670,371,1254,715)])
    if (p.dialog() or p.blocking_notice() or p.has('是否','确认','取消','放弃','领取','消耗','支付','重新入住')
            or not p.has('希尔伯特旅馆') or not p.has('首通奖励','推荐队伍等级')):
        return False
    from modules.hotel.hotel_tier import theme_title,entry_button
    title=theme_title(frame)
    if title not in THEMES or not p.has('难度'):
        return False
    if not entry_button(frame):
        from modules.hotel.hotel_push import lock_panel
        if not lock_panel(frame):
            return False
    return bool(back_button(frame))


def idle_layer(frame,expected=None):
    """只收未在客房的周进度浮层和大厅。不从战斗、续订或奖励确认画面猜测退出。"""
    from modules.hotel.hotel_lobby import theme_mark
    if expected in (None,'旅馆每周报酬') and weekly_report(frame):
        return '旅馆每周报酬'
    if weekly_layer(frame):
        return None
    if expected in (None,'旅馆详情') and detail_back(frame):
        return '旅馆详情'
    if expected in (None,'旅馆详情'):
        from modules.hotel.hotel_push import visible_theme
        from modules.hotel.hotel_tier import details
        from modules.hotel.hotel_checkout import back_button
        theme=visible_theme(frame)
        if theme:
            info=details(frame)
            if info and info[4]==theme and back_button(frame):
                return '旅馆详情'
            return None
    if expected in (None,'旅馆大厅') and theme_mark(frame):
        return '旅馆大厅'
    return None


def carriage_features(frame,diagnose=False):
    """核验交互行、键帽、浮标与城市可操作区。诊断只返回布尔标志和已知键，不读取人物或任务名。"""
    from modules.management.tools import story_skip
    from modules.control.vision.vision import exploration
    row=layout.interaction_label(frame,TAB)
    key=row is not None
    hits=2 if key else 0
    if not diagnose and not key:
        return None
    # 两个扩展区重叠时先扣除键帽旁的真实字框。浮标须与整条交互分离，不能按两个字心的距离猜测。
    box=(386,162,1438,388)
    signs=[t for t in layout.expanded(frame,[box]).labels if t.bounds and t.text==TAB
           and position.inside(t.x,t.y,box) and (not row or not t.same_detection(row))]
    mark=bool(len(signs)==1 and readable(signs[0].confidence))
    if mark and row:
        l,t,r,b=signs[0].bounds
        dx=row.bounds[0]-1055
        mark=b<=row.bounds[1] or r<=891+dx or l>=1354+dx
    free=exploration(frame)
    shield=layout.expanded(frame,[(510,343,1409,531),(484,602,1420,814)]).safe()
    clear=not (shield.dialog() or shield.blocking_notice() or shield.has('确认','是否','消耗','购买','取消','领取','放弃','登录'))
    # 键盘 F 依据实读的交互名称与键帽；系统手形标志受输入法和分身桌面影响，不用于授权 F。
    world=bool(free)
    if diagnose:
        return hits,key,mark,world,clear,story_skip.clickable()
    return True if hits>=2 and key and mark and world and clear else None

def carriage(frame):
    """只有当前原窗直接显示旅馆 F 交互且无弹窗时才可进入。"""
    return carriage_features(frame)

def rejoin_overlay(ctx,frame):
    """中断后再次手动查验只收原三列的实读结果，绝不替已送达的续订再按一次。"""
    j=ctx.journal
    if j.observing_rejoin and j.continuing and j.rejoin_for_pick():
        from modules.hotel.hotel_rewards import verified_selection
        if verified_selection(ctx,frame):
            return '实见原预选'


def _transfer_result(ctx,*,watch_card):
    """返回实际城市交互 True、仍在待办的原卡控件或缺项 None。只有原卡可以申请纠错。"""
    from modules.control.vision.vision import exploration
    from modules.hotel.hotel_session import report
    from modules.recovery import retrying
    world_at=None
    # 沿用公共导航的 1.6 秒响应期，以本次送达后真正取得的帧为准。
    next_card=getattr(ctx,'hotel_delivery_at',0.)+NAV_RESPONSE
    class MissingCarriage(RuntimeError):
        """城市已到，交互尚未出现，或整段载入超时。"""
    def arrived(frame):
        nonlocal world_at,watch_card,next_card
        if carriage(frame):
            return True
        if exploration(frame):
            watch_card=False
            if world_at is None:
                world_at=time.monotonic()-ctx.focus_waited
            elif time.monotonic()-ctx.focus_waited-world_at>8:
                raise MissingCarriage('城市已加载，旅馆交互尚未核实，不重发传送')
            return None
        world_at=None
        # 读盘时只间隔查左上标题。未见待办旅馆页名不查卡，已见城市则本次不再查待办。
        if watch_card and frame is ctx._frame and ctx.last_frame>=next_card:
            next_card=ctx.last_frame+NAV_RESPONSE
            if header(frame)==TAB:
                return card(frame)
    try:
        # 由实际页面决定是否仍在原卡。不能因转场超出普通点击响应期就报错或重按。
        result=stable(ctx,arrived,seconds=48,frames=1,probe=True,transition=True)
        if result is not None:
            return result
        raise MissingCarriage('传送后未核到城市旅馆交互条')
    except MissingCarriage as error:
        frame=ctx.hotel_judgment_frame
        report(ctx,error,code='read',frame=frame)
        if frame is not None:
            ctx.log('城市交互待查 名/F/标/城市/无遮挡/指针 '+str(carriage_features(frame,True)))
        for _ in retrying.read_rounds(ctx,deadline=ctx.end,report=False):
            if stable(ctx,carriage,seconds=.75,frames=1,probe=True):
                return True


def _travel(ctx):
    """首发、公共补点和一次无损退层共用当前任务。只在见到城市交互后核销传送。"""
    from modules.recovery import clicks,menu_recovery
    j=ctx.journal
    def task():
        return (ctx.hotel_bound,ctx.hotel_mode,ctx.hotel_permit,ctx.hotel_goal,ctx.hotel_target,
                ctx.hotel_books,ctx.hotel_books_only,ctx.hotel_claim_energy,j.rounds,j.continuing)
    original=task()
    def target(frame):
        if ctx.journal is j and task()==original and ctx.hotel_window_ok():
            return card(frame)
    retried=False
    for stage in ('首发','补点','重走'):
        if j.pending!='city_card':
            insist(stage!='补点' and ctx.journal is j and task()==original,'旅馆原任务已变，未重走')
            if tab(ctx)==NO_TAB:
                return NO_TAB
            if getattr(ctx,'hotel_weekly',False) and not j.active:
                # 卡片只有在本次任务真实切到本号旅馆页后才读取。缺字无需阻塞导航，大厅左栏可以补足。
                from modules.hotel.hotel_lobby import week_pair
                ctx.hotel_week_card=None
                frame=ctx.hotel_last_frame
                if frame is not None and ctx.hotel_read_epoch==ctx.focus_epoch and header(frame)==TAB:
                    rows=layout.expanded(frame,[CARD[0]]).labels
                    pairs={v for t in rows if t.bounds and readable(t.confidence)
                           and position.inside(t.x,t.y,CARD[0]) and t.text.startswith('每周积分')
                           and (v:=week_pair(t.text))}
                    if len(pairs)==1:
                        ctx.hotel_week_card=(ctx.hotel_bound,ctx.hotel_game_week,j.rounds,ctx.focus_epoch,
                                             next(iter(pairs)),int(time.time()))
            click(ctx,'city_card',target,'待办事项 · 打开旅馆卡片')
        nav=getattr(ctx,'hotel_navigation',None)
        result=_transfer_result(ctx,watch_card=bool(retried or nav and nav[0]=='city_card' and nav[4] is target))
        if result is True:
            confirm(ctx,'city_card','城市旅馆标志与 F 交互条')
            return
        insist(result is not None,'卡片已发，传送或城市交互仍待核')
        frame=ctx.hotel_last_frame
        if stage=='首发' and nav and ctx.hotel_navigation is nav:
            retried=repair_navigation(ctx,observed=frame)
            if retried or ctx._frame is not frame:
                # 临按已切页时撤销补点，后续只认城市交互，不能凭失效的原卡退层。
                continue
            # retry_once 已用当前判定帧记录拒绝，不再重复上报同一张图。
            insist(ctx.hotel_navigation is not None,'公共看护未放行本次补点，保留原送达记录')
        clicks.failed(ctx,'same_page',frame=frame,same_page=True,can_repeat=False,pending=True)
        ctx.check()
        act=vars(ctx).get('_last_click')
        sent=j.pending_send
        ledger=vars(ctx).get('ledger')
        insist(stage=='补点' and retried and j.pending=='city_card' and sent and sent['n']>j.loaded
               and not j.active and not j.deferred() and not j.interposed and not j.relocation and not j.broken
               and ctx.run_record is not None and not ctx.run_record.pending and not (ledger and ledger.pending())
               and ctx.hotel_click_id==('city_card',sent['n'],ctx.delivered)
               and clicks._bound(ctx,act) and act.phase==ctx.phase=='hotel_city_card' and act.retries==1
               and not act.restricted and not act.finished and not clicks.delivery_unknown(ctx)
               and clicks._verified_frame(ctx,act,frame),'待办旅馆仍在原页，未取得继续退层的依据')
        # 留证后再看新图。若恰好开始传送，只等后继，不能借菜单纠错重发。
        fresh=ctx.diagnostic_frame()
        if not target(fresh) or not clicks._verified_frame(ctx,act,fresh):
            continue
        j.record('原页','city_card',str(sent['n']))
        ctx.hotel_click_id=ctx.hotel_navigation=ctx.hotel_delivery_scope=None
        ctx.note('旅馆卡片补点后仍在原页 · 退回主菜单重新定位一次')
        insist(menu_recovery.to_menu(ctx,opening=True) is True and ctx.hotel_window_ok()
               and ctx.journal is j and task()==original,'原号主菜单或旅馆任务已变化，未重走')


def close_weekly_overlay(ctx):
    """周报已手动打开或进厅自动出现时，用本帧档位的下方留白退层，不领取、不重走待办。"""
    from modules.hotel.hotel_lobby import weekly_heads,_panel_blank
    def blank(frame):
        heads=weekly_heads(frame)
        if heads and weekly_layer(frame):
            return _panel_blank(frame,(None,None,*heads[:2]))
    if ctx.hotel_last_frame is not None and weekly_heads(ctx.hotel_last_frame):
        click(ctx,'weekly_back',blank,'每周报酬 · 关闭进度层')
        status=stable(ctx,lobby_title,seconds=30,frames=1,transition=True)
    else:
        from modules.hotel.hotel_recheck import exit_result
        def weekly(f):
            return weekly_report(f)=='旅馆每周报酬'
        press(ctx,'weekly_back',weekly,'esc',detail='返回 Esc')
        status=exit_result(ctx,weekly,lobby_title,'每周报酬进度层',30)
    insist(status,'周报关闭已发，等候核对旅馆大厅')
    confirm(ctx,'weekly_back',status)
    return status


def _lobby_after_f(ctx):
    """先认实际后继。原车牌与 F 仍在才交公共重定位，载入和其他页面只等待。"""
    from modules.hotel import hotel_recheck
    j=ctx.journal
    def destination(frame):
        return rejoin_overlay(ctx,frame) or weekly_report(frame) or lobby_title(frame)
    sent=j.pending_send
    scope=getattr(ctx,'hotel_delivery_scope',None)
    if (sent and sent['n']>j.loaded and scope and scope[:2]==('city_f',sent['n'])
            and not j.relocation and not j.interposed and j.navigation_only()):
        ready=ctx.hotel_delivery_at+NAV_RESPONSE
        def outcome(frame):
            status=destination(frame)
            if status:
                return status
            if time.monotonic()>=ready and carriage(frame):
                return '原城旅馆交互'
        status=stable(ctx,outcome,seconds=4,frames=1,probe=True,transition=True)
        if status=='原城旅馆交互':
            hotel_recheck.recheck(ctx,carriage,'旅馆马车 F 交互条')
        elif status:
            return status
    return stable(ctx,destination,seconds=26,frames=1,transition=True)


def enter(ctx):
    """城市、待办或旅馆传送点接续。每一动作仅由实际后继核清，不准在传送中重复点击。"""
    j=ctx.journal
    if j.pending=='weekly_back':
        # Esc 已发时只查大厅，不因旧卡透出再走一遍待办或再发一次 Esc。
        status=stable(ctx,lobby_title,seconds=30)
        insist(status,'周报关闭已发，等候核对旅馆大厅')
        confirm(ctx,'weekly_back',status)
        return status
    if j.pending!='city_f' and _travel(ctx)==NO_TAB:
        return NO_TAB
    if not j.pending:
        # 第49、50局传送后首按未切页，原页重新交互按住 150 毫秒即生效。首按采用相同采样长度。
        press(ctx,'city_f',carriage,'interact',.15)
    insist(j.pending=='city_f','上一步仍待核对')
    status=_lobby_after_f(ctx)
    insist(status,'旅馆 F 已发，核对当前页面')
    confirm(ctx,'city_f',status)
    if status=='旅馆每周报酬':
        ctx.note('每周报酬 · 仅关闭进度层，不点奖励')
        status=close_weekly_overlay(ctx)
    return status

def original(j,*,scan_room=None):
    """只取最近一次登记对应的主题、档位、已经完成换房的编号。旧局和新开共用的默认高亮不能作证。"""
    insist(j.active and j.entry and j.entry['step']=='start','缺少本局登记，不能按照旧档重进')
    theme=j.before_entry(('theme',))
    tier=j.before_entry(('tier',))
    start=j.receipt('start')
    # 在登记后的首房载入中退出。仅用本局登记发出记录限定可查询的层级和首房。
    # 它不代表已成功入住，实际续订和进房任务都要重新取证。
    if j.deferred_start:
        start=j.deferred_start
    insist(j.active and theme and tier and start and theme['n']<tier['n']<start['n'],
           '没有核到原局主题与登记')
    target=active_goal(j)
    # 进入战斗门时不一定有“已换房”一帧。只采用持久化的换房或战后实读证据；
    # 进战等待复核时禁止退回到更早的换房记录。续订之后还要逐项与实际 HUD 交叉校验。
    num=1
    uncertain=None
    for pos in range(start['n'],j.seq):
        item=j.history[pos]
        # 穿门直接入战可能没有单独换房行。只有该房任务及实读分数核清后发出的暂停，才补齐来路。
        if uncertain and item['state']=='发出' and item['step']==f'pause_{uncertain}':
            prep=j.history[pos-1]
            prefix=f'{target.theme}|{target.rank}|{uncertain}|'
            if prep['step']==item['step'] and prep['state']=='准备' and prep['result'].startswith(prefix):
                total=prep['result'][len(prefix):].partition('|')[0]
                if total.isdecimal() and uncertain<=int(total)<=99:
                    num=uncertain
                    uncertain=None
        if item['state'] not in ('确认','观察'):
            continue
        name,result=item['step'],item['result']
        if name.startswith(('supply_entry_','event_entry_')):
            num=int(name.rsplit('_',1)[1])
            uncertain=None
        elif name.startswith('battle_entry_'):
            uncertain=int(name.rsplit('_',1)[1])
        elif name.startswith('rematch_') and result.startswith('重新挑战 · 第'):
            num=int(name[8:])
            uncertain=None
        elif name.startswith(('walk_','back_','side_')):
            source=int(name.split('_')[1])
            if result==f'步行后第{source+1}房，已换房':
                num=source+1
                uncertain=None
            elif result==f'穿门直接开战 · 第{source+1}房待战后复核':
                uncertain=source+1
            elif result==f'步行后第{source}房，仍在选门':
                num=source
                uncertain=None
        # 战后奖励、事件直接退场均以当时实读的选门房号为准，不按资料中的房序累加。
        effect=re.fullmatch(r'(?:免费增益后|事件结束实读)第([1-9][0-9]?)房选门(?: .*)?',result)
        if not effect:
            effect=re.fullmatch(r'免费页已退场 · 实读第([1-9][0-9]?)房(?:退房|事件|沙漏|进场)',result)
        if effect:
            num=int(effect[1])
            uncertain=None
    # 此候选只给本次原地暂停，首帧及临按仍要核实同房实际任务。普通续订不能借它推断换房。
    if uncertain and uncertain==scan_room:
        return target.theme,target.rank,uncertain
    if uncertain:
        from modules.hotel.hotel_checkout import battle_room
        # 直接进战后可能连发多组。只跨同一战斗后的免费预选、确认与明确的下一组回执。
        # 每次续查仍须在真实续订页验证本次登记及原卡，不能靠奖励猜测下一房。
        pick=j.selected_send() or j.deferred_pick
        proof=None
        for r in reversed(j.history[start['n']:]):
            if r['state'] not in ('观察','确认') or r['step'].startswith('city_'):
                continue
            if pick and r['state']=='确认' and free_result(j,r):
                continue
            proof=r
            break
        insist(j.continuing and proof and battle_room(proof)==uncertain,'进战后尚未复核换房，不能从旧房续订')
        num=uncertain
    return target.theme,target.rank,num

def free_result(j,row):
    """只跨有当局发出来源的免费步骤，商店重塑、未知旁注和未核订单均不能证明从原战斗回到选卡。"""
    step,text=row['step'],row['result']
    if step.startswith('reshape_shop_') or not any(src['n']+1<row['n'] for src in j.issued(step)):
        return False
    if step.startswith('evo_pick_'):
        return text.startswith('已选重塑 ') and text.endswith(' → '+step[len('evo_pick_'):])
    if step.startswith(('equip_','accept_','relic_accept_','bonus_','reshape_')):
        return text.startswith(('实见免费','进入免费催化剂重塑 ','下一组免费重塑 '))
    return step.startswith(('pick_','bless_','relic_')) and text.startswith(('已选中','确认选中纪念品'))


def verify_exit(ctx,goal):
    """客户端可能在末房计分后退出。只从同号主菜单查看原主题，未见可新开入口不能结清。"""
    from modules.hotel.hotel_tier import details
    j=ctx.journal
    sent=j.closing_round()
    insist(j.continuing and sent and sent['n']==ctx.hotel_check_return and not j.broken
           and ctx.hotel_window_ok() and not ctx.claim_attempted,'退房核实状态有变')
    if not j.deferred_settle:
        j.record('退房续查','settle',str(sent['n']))
    ctx.note(f'只查第{j.rounds}局已发退出 {sent["n"]} 的实际后继，不续订、不重新退房')
    lookup(ctx)
    def released(frame):
        info=details(frame)
        if (info and info[4]==goal.theme and info[3] in ('自选奖励','配置阵容','登记入住')
                and not keep_button(frame,goal.theme,goal.rank)):
            return info
    info=stable(ctx,released,seconds=12,frames=1,transition=True)
    insist(info and j.prior and j.prior['step']=='city_lookup' and j.prior['n']>j.loaded
           and j.prior['result']=='查看原局所在层级 '+goal.theme and ctx.hotel_window_ok()
           and ctx.hotel_read_epoch==ctx.focus_epoch,'原档仍未见到可新开入口，保留原退出送达')
    title=goal.theme+' 难度 '+str(info[0])+' · '+info[3]
    j.record('退房后继','settle',str(sent['n']))
    ctx.hotel_delivery_scope=('settle',sent['n'],ctx.game,ctx.focus_epoch,ctx._menu_owner)
    confirm(ctx,'settle','原单回查实见 '+title+' · 已退出第'+str(j.rounds)+'局')


def lookup(ctx):
    """已登记原局时只查看该层级的继续入口，不登记、配队、切档或放弃。"""
    from modules.hotel.hotel_flow import first_theme
    j=ctx.journal
    if j.deferred_settle:
        goal=active_goal(j)
        name,rank=goal.theme,goal.rank
        num=int(j.receipt('checkout')['result'].split(' 结算 ')[0].split('/')[-1])
    else:
        name,rank,num=original(j)
    if j.pending!='city_lookup':
        if j.pending or not stable(ctx,lobby_title,seconds=.8,probe=True):
            if enter(ctx)=='实见原预选':
                return True
        class LateSelection(Exception):
            """主题尚未送出，原卡已出现，取消定位改查原选。"""
        def target(frame):
            if j.observing_rejoin:
                from modules.hotel.hotel_pages import offer_title
                if offer_title(frame):
                    if not ctx.hotel_action and not j.pending and rejoin_overlay(ctx,frame):
                        raise LateSelection()
                    return None
            return first_theme(frame,name)
        try:
            click(ctx,'city_lookup',target,f'查找第{j.rounds}局 · {name} {rank} 第{num}房')
        except LateSelection:
            insist(not j.pending and j.observing_rejoin and j.prior['step'] in ('city_f','weekly_back'),
                   '迟到原选出现时还有别的在途动作')
            return bool(stable(ctx,lambda f:rejoin_overlay(ctx,f),seconds=3))
    def page(frame):
        """只确认该层级标题，是否可以继续需要另行判断。"""
        from modules.hotel.hotel_push import visible_theme
        if j.observing_rejoin:
            # 旧续订已送达。主题标题可能先显示，原卡出现才是查验目标，整段只读不补续订。
            return rejoin_overlay(ctx,frame)
        return name if visible_theme(frame)==name else None
    reached=stable(ctx,page,seconds=30)
    insist(reached,'等待原局所在层级')
    confirm(ctx,'city_lookup',reached if reached=='实见原预选' else '查看原局所在层级 '+name)
    return reached=='实见原预选'

def keep_button(frame,name,rank):
    """只取旧档右侧“续订客房”。终止、新开、其他难度及任何弹窗均不允许作为操作目标。"""
    from modules.hotel.hotel_tier import details
    from modules.management.tools import story_skip
    if not story_skip.clickable():
        return None
    info=details(frame)
    goal=BY_NAME.get(name+' '+rank)
    if not info or not goal or info[4]!=name or info[0]!=goal.index or info[3]!='续订客房':
        return None
    left=page_label(frame,'终止并结算',(1407,959,1618,1016))
    right=page_label(frame,'续订客房',(1632,958,1844,1018))
    if left and right and left.bounds[2]<right.bounds[0] and vision.clear(frame):
        return layout.measured(right)

def known_room(j,name,rank,num,*,whole_run=False):
    """按本局实际回执核总房数。原房恢复只接本房，退房另核该次登记下已知的分母。"""
    if not j.active:
        return None
    totals=set()
    for pos in range(j.begin,j.seq):
        row=j.history[pos]
        if row['state']!='确认':
            continue
        key=row['step']
        if key=='bag_close':
            # 历史关包使用固定元组。只解出档位和进度，不求值原始字符串。
            match=re.fullmatch(r"返回 \('([^']+)', '(I{1,3}|IV|VI?)', (\d+), (\d+), '[^']+'\)(?: · 智能)?",row['result'])
        elif key=='city_rejoin':
            match=re.fullmatch(r'同局恢复 (\S+) (I{1,3}|IV|VI?) 第(\d+)/(\d+)房 · (门|沙漏|进场|事件|退房|战斗暂停|战斗)',row['result'])
        else:
            continue
        if match and match[1]==name and match[2]==rank and (whole_run or int(match[3])==num):
            totals.add(int(match[4]))
    # 事件 F 的原始分数也属于本局。插入卡、续订或之后过门都不改变同一登记的总房数。
    for origin in j.issued('open_event'):
        found=re.fullmatch(r'([1-9]\d?)/([1-9]\d?)',origin['result'])
        if found and int(found[1])<=int(found[2]) and (whole_run or int(found[1])==num):
            totals.add(int(found[2]))
    # 开战在本次房间内只发一次。实际准备已送达才能采信，不读上局或未发的房号。
    rooms=(int(k[6:]) for k in j._origins if k.startswith('fight_') and k[6:].isdecimal())
    for n in rooms if whole_run else (num,):
        started=j.origin('fight_'+str(n))
        if started:
            found=re.fullmatch(r'(?:沙漏 F|事件选项) · ([1-9]\d?)/([1-9]\d?)',started['result'])
            if found and int(found[1])==n:
                totals.add(int(found[2]))
    insist(len(totals)<=1,'本次登记已核总房数有冲突，保留原进度')
    return next(iter(totals),None)

def rejoin_reshape(ctx,frame,order,index):
    """续订与柜台共用同件、同房、两侧卡面和实扣检查。只读金额，零券也是有效结果。"""
    from modules.hotel.hotel_rewards import shop_reshape_balance,reshape_view
    if order['step'].split('_',2)[1]!=str(index):
        return None
    amount=shop_reshape_balance(ctx,frame,order)
    if amount is not None:
        # 金额相同的不同高亮不能拼成两帧，原件关系已由同帧只读接口核实。
        return None,'重塑',amount,reshape_view(frame)


LOCK_HERE=('锁定档详情',)
TEAM_HERE=('原选人页',)
BATTLE_HERE=('本场战斗',)
DEFEAT_HERE=('本局战斗失败',)
DIALOGUE_HERE='本房事件对白'
RESHAPE_HERE=('本房免费重塑',)
SHOP_HERE=('本房补给柜台',)
CHECKOUT_HERE=('本局退房结果',)
PAUSE_HERE=('探索暂停',)
NOTICE_HERE=('原局物品提示',)


def battle_here(frame,page=None):
    """接回只看现有简化战斗、目标和旅馆支援轮盘。房号由已核同号过门记录另行确定。"""
    from modules.hotel import hotel_battle as battle,hotel_support as support
    from modules.hotel.hotel_pages import identify
    page=page or identify(frame)
    if not page or page.kind!='战斗' or not battle.active_mission(frame):
        return False
    # active_slot 已用同组 2、3、4 键帽核准主控。扫光弱字不在这里再经严格读数否决。
    return support.active_slot(frame)==1


def room_here(frame):
    """同号续玩只重定位当前房号和所在页面，不退出原房，不将本页作为新开许可。"""
    from modules.hotel.hotel_room import location
    from modules.hotel.hotel_pages import identify
    if frame is None:
        return None
    from modules.hotel.hotel_pages import offer_title,blank_hint
    if offer_title(frame)=='重塑':
        # 入口尚未加载目录，先分辨本页，原局收件与两卡全文留给分派。
        from modules.hotel.hotel_rewards import confirm_target
        return RESHAPE_HERE if not blank_hint(frame) and confirm_target(frame) else None
    # 找回事件只认实见题面，稍后从本局打开事件的记录关联进度。
    from modules.hotel import hotel_pointer
    from modules.hotel.hotel_dialog import dialogue_visible
    if not hotel_pointer.captured(frame):
        from modules.hotel import hotel_incentive
        if hotel_incentive.window(frame):
            return hotel_incentive.ROOM
        if dialogue_visible(frame):
            return (DIALOGUE_HERE,)
    page=identify(frame,read_dialogue=False)
    if not page or page.kind not in ('门','沙漏','进场','事件','退房','选门指针'):
        if not page or page.kind=='层级':
            from modules.hotel.hotel_push import lock_panel
            if lock_panel(frame):
                return LOCK_HERE
        if not page:
            from modules.hotel import hotel_wish
            if hotel_wish.panel(frame):
                return hotel_wish.ROOM
        if page and page.kind=='阵容':
            from modules.hotel.hotel_party import team_slots
            return TEAM_HERE if team_slots(frame) is not None else None
        if page and page.kind=='暂停':
            # 只读定位。分派还要核原局、原房及脚本此前实际发出的暂停请求。
            return PAUSE_HERE
        if page and page.kind=='失败':
            # 不按通用战败标题接管其他玩法，也不从该页启动新局。
            from modules.hotel.hotel_defeat import battle_panel
            return DEFEAT_HERE if battle_panel(frame) else None
        if page and page.kind=='结算':
            # 只把实际退房页交给原单，绝不据此推断哪一局获胜。
            return CHECKOUT_HERE
        if page and page.kind=='空白关闭' and blank_hint(frame):
            # 单张 Bonus 与普通获得页布局不同。先辨认页面，卡名和原选回执在绑定目录后核实。
            if offer_title(frame)=='催化剂':
                from modules.hotel.hotel_loot import bonus_view
                if bonus_view(frame):
                    return NOTICE_HERE
            # 只把明确的本局物品提示交同号原单。此前尚未绑定目录，不推断具体物品。
            panel=layout.expanded(frame,((734,12,1186,114),))
            from modules.hotel.hotel_counter import notice_heading
            if any(t.bounds and vision.page_score(t.confidence) and notice_heading(t) for t in panel.labels):
                return NOTICE_HERE
        if not page or page.kind in ('空白关闭','实收'):
            # 先排除柜台同名实收。这里只交接现场，必须另有同号本局的领取送达才可关闭。
            from modules.hotel import hotel_incentive
            if hotel_incentive.received(frame):
                return hotel_incentive.ROOM
        if page and page.kind=='商店':
            # 仅交接原现场，不推定 F、滚动或买入的结果，余额和来源由柜台业务核实。
            return SHOP_HERE
        return BATTLE_HERE if page and page.kind=='战斗' and battle_here(frame,page) else None
    # 只在实际场内任务下核分数。特写提示、战斗和结算仍优先于透出的角标。
    here=location(frame)
    if here and page.room==here[2]:
        return here
    return None


def choice_here(frame):
    """手动续玩在选卡现场被中断时只辨认页面。是否原局还须核对同号登记、原三列与栏位。"""
    from modules.hotel.hotel_pages import offer_title,OFFERS,blank_hint
    from modules.hotel.hotel_loot import button_center,free_row
    return bool(frame is not None and offer_title(frame) in OFFERS and not blank_hint(frame)
                and button_center(frame) and free_row(frame))


def resume_site(frame,ctx):
    """分身续战的只读预检也需要原窗来核实锁鼠范围，切换执行器时不沿用旧键帽。"""
    if vision.controller() is ctx:
        return _resume_site(frame)
    from modules.hotel.hotel_pointer import reset_controls
    reset_controls()
    token=vision.bind(ctx)
    try:
        return _resume_site(frame)
    finally:
        vision.unbind(token)


def _resume_site(frame):
    """同一帧查续玩入口。完整返回选卡和原房，残缺只等下一帧，普通页面交常规判页。"""
    from modules.hotel.hotel_pages import offer_title
    from modules.hotel.hotel_room import read_location,field_goal
    if frame is None:
        return None
    if choice_here(frame):
        return True,None
    room=room_here(frame)
    if room:
        return False,room
    # 房号、主题、任务行或选卡标题只出现一部分，也不能据此按 Esc 离开。
    from modules.hotel.hotel_defeat import failure_heading
    if failure_heading(frame):
        return None
    if offer_title(frame) or read_location(frame) or field_goal(frame):
        return None
    return False,None


def _load_destination(ctx,read,seconds,title,note,*,frames=1):
    """回城和续订只在实见读盘卡时接续等待。未知页面按原时限补读，不能把进度环当动作回执。"""
    from modules.control.vision.vision import loading_card
    # 保留后30秒仍在90%，44秒时96%。沿用退房回城的总时限与轮询间隔。
    until=min(ctx.end,time.monotonic()+120.)
    loading=object()
    def observe(frame):
        return loading if loading_card(frame,title) else read(frame)
    announced=False
    while True:
        ctx.check()
        left=until-time.monotonic()
        insist(left>0,'过场未结束，保留旅馆原动作')
        result=stable(ctx,observe,seconds=min(seconds,left),frames=frames,transition=True)
        if result is not loading:
            return result
        if not announced:
            ctx.note(note)
            announced=True
        ctx.wait(.35)


def restore_preserved(ctx):
    """脚本为本房脱困刚保留了进度。次序只由原单和实见页面决定，绝不走登记或终止结算。"""
    j=ctx.journal
    begin,num,serial,token=ctx.hotel_save_return
    name,rank,index=original(j)
    step=f'preserve_{num}'
    src=j.origin(step)
    insist(begin==j.begin and num==index and src and src['n']+1==serial and src['result']==token
           and not j.deferred() and not j.interposed and not j.broken and ctx.hotel_window_ok(),
           '保留进度原房与当前登记不一致')
    if j.pending==step:
        def destination(f):
            # 等实际页面出现，仍在暂停、加载或有询问层时不重发，不按不明确认。
            if keep_button(f,name,rank):
                return '本档续订'
            if lobby_title(f):
                return '旅馆大厅'
            if carriage(f):
                return '原城旅馆交互'
            if menu_card(f):
                return '主菜单'
        page=_load_destination(ctx,destination,30,'重归白银城','已保留原局，正在加载白银城')
        insist(page,'保留进度已发，等原档续订入口')
        confirm(ctx,step,'已保留进度 · '+page)
    proof=j.receipt(step)
    insist(proof and proof['n']>serial,'缺少保留进度后继')
    if (not j.pending and j.prior==proof and proof['result']=='已保留进度 · 原城旅馆交互'
            and stable(ctx,carriage,seconds=.9,frames=1,probe=True)):
        press(ctx,'city_f',carriage,'interact',.085)
    # 外层 drive 已在托管本局，不递归启动第二个分派循环。
    rejoin(ctx,preserved=token)
    ctx.hotel_save_return=None
    _reset_search(ctx,num)
    ctx.note('原档已续订 · 按本房当前任务重新定位')


def rejoin(ctx,*,preserved=None):
    """恢复同一登记，核对主题、实际难度和换房后进度，再把控制交回房内处理。"""
    from modules.hotel.hotel_room import location
    from modules.hotel.hotel_trip import resume,active_page
    j=ctx.journal
    # 意外重启后只能先查原档。未过首房的登记与实收关单各自保留原发出记录，绝不补按。
    selected=j.selected_send()
    if selected or j.deferred_pick:
        from modules.hotel.hotel_rewards import check_rejoin_choice
        check_rejoin_choice(ctx,selected or j.deferred_pick)
    if selected:
        insist(j.continuing and selected['n']<=j.loaded and stable(ctx,lambda f:bool(menu_card(f)) or None,seconds=3),
               '须在本次核实的原号主菜单复查预选')
        original(j)
        j.record('续核选卡',selected['step'],str(selected['n']))
    if j.start_sent() or j.received_close():
        insist(ctx.hotel_window_ok() and stable(ctx,lambda f:bool(menu_card(f)) or None,seconds=3),'未核实原账号主菜单，保留原单')
        if j.start_sent():
            j.record('续查','start','原城已核实 · 保留登记待核')
        else:
            from modules.hotel.hotel_counter import due_after_notice
            from modules.hotel.hotel_trip import supply_room
            idx,due,title=j.received_close()
            insist(original(j)[2]==idx and supply_room(j,idx) and due_after_notice(j,idx)==due,
                   '实收关单与原房金额不连续，禁止再次购买')
            ctx.note(f'实收 {title} · 保留原件，回第{idx}房核对 {due} 券')
            j.record('续核实收',j.pending,f'原城续查第{idx}房 · 实收未核余额')
    name,rank,num=original(j)
    total=known_room(j,name,rank,num,whole_run=True)
    from modules.hotel.hotel_counter import due_after_notice,unsettled,legacy_order,settle_legacy
    # 旧批已收货而未按过关闭时没有 pending。绑定尾单后才能认续订直接出现的商店和重塑。
    legacy=legacy_order(j,num) if not j.deferred() and unsettled(j,num) else None
    from modules.hotel.hotel_checkout import battle_room
    previous=next((r for r in reversed(j.history[j.begin:j.loaded]) if r['state'] in ('观察','确认')
                   and not r['step'].startswith('city_')),None)
    paused_entry=bool(not j.deferred() and previous and battle_room(previous)==num and j.continuing)
    if j.observing_rejoin:
        old=j.rejoin_for_pick()
        insist(j.continuing and old and old['n']<=j.loaded and not j.pending and ctx.hotel_window_ok(),
               '旧续订缺少同档查验凭据')
        insist(lookup(ctx) and j.prior['n']>j.loaded and ctx.hotel_window_ok(),
               '旧续订已发，仅查到主题，未实见原预选，保留原单不补按')
        note=str(old['n'])
        if j.prior['step'] in ('city_f','weekly_back') and j.prior['result']=='旅馆大厅':
            note+=' · 迟到原选 '+str(j.prior['n'])
        j.record('续订后继','city_rejoin',note)
    elif j.pending!='city_rejoin':
        # 已在已核原档层级页时不再发城市导航。这里只处理明确请求的原局续订，不主动退出旅馆。
        if j.pending or not stable(ctx,lambda f:keep_button(f,name,rank),seconds=.75,frames=1,probe=True):
            lookup(ctx)
        detail=active_goal(j).label+' · 原预选 '+str(j.deferred_pick['n']) if j.deferred_pick else ''
        if legacy:
            detail='核旧实收 '+str(legacy['n'])
        click(ctx,'city_rejoin',lambda f:keep_button(f,name,rank),'续订原客房 · 保留原局和局内物品',detail=detail)
    from modules.hotel.hotel_pointer import captured as hotel_captured
    seen_field=None
    reported=set()
    def missing_order(frame,reason):
        """只为实见订单页的异常留首次原图，载入黑屏与普通页面切换不作错单处理。"""
        if reason not in reported:
            from modules.recovery import clicks
            clicks.failed(ctx,'receipt',frame=frame,pending=True,can_repeat=False)
            ctx.log('续订原单待核 · '+reason)
            reported.add(reason)
        return None
    def inside(frame):
        """载入过程中左侧进度会先出现，必须同帧见到已知房内任务才交接。"""
        nonlocal seen_field
        # 恢复预选与恢复实收分别验原件，不能拿下层柜台或选门行替遮挡中的订单作证。
        if j.deferred_pick:
            from modules.hotel.hotel_rewards import verified_selection,reset_selection
            if verified_selection(ctx,frame):
                return None,'预选'
            if reset_selection(ctx,frame):
                return None,'已重置'
            return None
        order=j.deferred_close or legacy
        if order:
            from modules.hotel.hotel_pages import offer_overlay
            from modules.hotel.hotel_counter import shell,counter_overlay
            _,room,old,charge,_=order['step'].split('_',4)
            overlay=offer_overlay(frame)
            if overlay and overlay.kind=='重塑':
                proof=rejoin_reshape(ctx,frame,order,num)
                if proof or getattr(ctx,'hotel_reshape_gap',None)==(j.begin,order['n'],ctx.focus_epoch):
                    return proof
                return missing_order(frame,'重塑双卡、来源、效果或余券未能与原购买对应')
            if counter_overlay(frame):
                return None
            if room==str(num) and not hotel_captured(frame):
                shop=shell(frame)
                if shop:
                    if shop[0]==int(old)-int(charge)==due_after_notice(j,num):
                        return None,'商店',shop[0]
                    return missing_order(frame,'原柜台实读余券与已收尾单不符')
        if paused_entry and not preserved:
            from modules.hotel.hotel_pause import details
            paused=details(frame)
            if paused and paused[:3]==(name,rank,num) and (total is None or paused[3]==total):
                return paused[:4],'战斗暂停'
        at=location(frame)
        if preserved:
            # 已核进场房续订时可能直接进入战斗，左上角进度随 HUD 淡出。沿用保留原房，不重读档位。
            if battle_here(frame):
                from modules.hotel.hotel_room import conflicts
                if not conflicts(frame,num):
                    return (name,rank,num,int(preserved.split('|')[3])),'战斗'
            from modules.hotel.hotel_room import exit_status
            if not at or at[:3]!=(name,rank,num):
                return None
            if not same_pause(preserved,'|'.join(map(str,(*at,'')))):
                return None
            from modules.hotel.hotel_room import field_goal
            title=field_goal(frame)
            if title in ('开启战斗','与目标交互后开启战斗'):
                return at,('进场' if title=='开启战斗' else '沙漏')
            if at[2]==at[3]:
                from modules.hotel.hotel_checkout import registered_exit
                if registered_exit(ctx,frame)==at:
                    return at,'退房'
            state=exit_status(frame,numbers=False)
            if state and state[0]==num:
                return at,'门'
            from modules.hotel.hotel_event import objective as event_goal
            if event_goal(frame):
                return at,'事件'
            return None
        # 载入有独立时限。先见房号而键帽或任务漏字时，改取本帧的局部目标，不中止或补发续订。
        if at and seen_field is None:
            seen_field=time.monotonic()
        if at and at[:3]==(name,rank,num) and (total is None or at[3]==total):
            page=active_page(frame)
            if order:
                # 回房和核券共用两张实图。中途若插入重塑或柜台，下一帧仍可按上面的原件分流。
                from modules.hotel.hotel_room import exit_status
                if page and page!=('门',num):
                    return None
                if not exit_status(frame,numbers=False):
                    return None
                from modules.hotel.hotel_room import field_wallet
                balance=field_wallet(frame)
                if balance is None:
                    return missing_order(frame,'续订已见原房选门，余券待核')
                if room!=str(num) or balance!=str(due_after_notice(j,num)):
                    return missing_order(frame,'续订原房实读余额与尾单不符')
                return at,'门',balance
            if page and page[1]==num and page[0] in ('沙漏','进场','门','退房','事件'):
                if j.deferred_start and (page[0]!='沙漏' or num!=1):
                    return None
                return at,page[0]
            # 只补判未知场景，不能越过同帧的明确冲突、暂停或奖励遮挡。
            if page is None and time.monotonic()-seen_field>.7:
                from modules.hotel.hotel_pointer import locked
                from modules.hotel.hotel_room import task
                from modules.hotel.hotel_checkout import objective
                from modules.hotel.hotel_event import objective as event
                if locked(ctx,frame):
                    check=task(frame)
                    if check and check[:4]==at:
                        mode='沙漏' if check[-1]=='与目标交互后开启战斗' else '门'
                        if not j.deferred_start or mode=='沙漏' and num==1:
                            return at,mode
                    if not j.deferred_start:
                        if objective(frame):
                            return at,'退房'
                        if event(frame):
                            return at,'事件'
        return None
    # 普通续订已同时验登记、进度和任务。选卡或实收还须两张图核同一实物和原单。
    current=_load_destination(ctx,inside,47,'希尔伯特旅馆','续订已发，正在载入原客房',
                              frames=2 if j.deferred_pick or j.deferred_close or legacy else 1)
    insist(current,'续订已发，原房号和任务待核')
    if current[0] is None:
        if j.deferred_pick and current[1]=='已重置':
            from modules.hotel.hotel_rewards import reset_selection,preselect
            from modules.recovery import incidents
            proof=reset_selection(ctx,ctx.hotel_last_frame)
            insist(proof,'原组预选状态已变化，重新核对')
            pick_receipt=j.deferred_pick
            kind,item,items=proof
            incidents.signal(ctx,'same_page',frame=ctx.hotel_last_frame,same_page=True,can_repeat=True)
            confirm(ctx,'city_rejoin','续订已见原三列且选择重置 · '+str(pick_receipt['n']))
            ctx.log('原三列一致、确认键置灰且无选中列，按当前画面重新选择 '+item.name)
            preselect(ctx,kind,item,pick_receipt['step'],items)
            return resume(ctx)
        if j.deferred_pick and current[1]=='预选':
            confirm(ctx,'city_rejoin','续订已见原三列与唯一选中 · '+str(j.deferred_pick['n']))
            return resume(ctx)
        insist((j.deferred_close or legacy) and current[1] in ('重塑','商店'),'原档恢复页面不明')
        confirm(ctx,'city_rejoin',f'续订见{current[1]} · 待查第{num}房')
        if legacy:
            settle_legacy(j,num,str(current[2]))
        return resume(ctx)
    insist(not j.deferred_pick,'原预选未核实，保留原列，不再次选择')
    # 只有实收尚未核账时强制读回余券。已办结的补给房无须为重进选门再等待货币显示。
    if j.deferred_close or unsettled(j,num):
        insist(current[1]=='门' and len(current)==3,'重进补给房的任务或金额仍待核')
        amount=str(due_after_notice(j,num))
        read=current[2]
        ctx.note(f'续订补给房 · 原账 {amount} 券 · 实读 {read} 券')
        insist(read==amount,'续订后余额与原离店回执不同，保留两侧实际证据')
    confirm(ctx,'city_rejoin',f'同局恢复 {name} {rank} 第{num}/{current[0][3]}房 · {current[1]}')
    if current[1] in ('沙漏','进场','门','退房','事件','战斗暂停'):
        from modules.hotel.hotel_room import remember_room
        remember_room(current[0])
    if j.received_close():
        # 入店前就能在补给房看到余额，同房实读对平，避免重开通知或重付最后一笔。
        from modules.hotel.hotel_counter import settle_room_balance
        settle_room_balance(ctx,num,read)
    elif legacy:
        settle_legacy(j,num,read)
    # 位置和视角变化后不沿用原路线。寻门计时不参与输入，同一执行器在原房保留起点。
    ctx.hotel_last_track=ctx.hotel_stationary=ctx.hotel_blockage=ctx.hotel_door_stall=None
    ctx.hotel_survey=ctx.hotel_far=ctx.hotel_glass_ready=ctx.hotel_glass_step=None
    if not preserved:
        return resume(ctx)

def reentered(j,idx):
    """只有首次实际保留、续订成功且核实原房后才恢复一轮脱困机会。进程重启本身不复用。"""
    saved=j.issued('preserve_'+str(idx))
    if saved:
        for row in j.history[saved[0]['n']:]:
            if (row['state']=='确认' and row['step']=='city_rejoin'
                    and f' 第{idx}/' in row['result'] and row['result'].endswith(('房 · 门','房 · 事件','房 · 进场','房 · 沙漏','房 · 退房'))):
                return row['n']
    return j.begin


def after_reset(j,idx,step):
    """绕障只计实际位置重置后的本房动作，未发和待核不会使旧回执失效。"""
    mark=reentered(j,idx)
    fixed=j.receipt('unstick_'+str(idx))
    if fixed and fixed['result'].startswith('脱困后已回同房'):
        mark=max(mark,fixed['n'])
    return tuple(r for r in j.issued(step) if r['n']>mark)


def reset_issued(j,idx,key):
    """同房完整续订前后各限一轮，冷却、同一次暂停和已发未核的操作不能刷新次数。"""
    mark=reentered(j,idx)
    return any(r['n']>mark for r in j.issued(key))


def reset_receipt(j,idx):
    row=j.receipt('unstick_'+str(idx))
    return row if row and row['n']>reentered(j,idx) else None


def blocked_door(j,idx,ctx):
    """同房同门已实际绕障且未换房才可检查原生脱困。中距还要求本次跟踪的连续停滞证据。"""
    from modules.hotel.hotel_doors import FIGHTS,SERVICES,EVENTS,confirmed_motion
    if (not j.active or j.pending or not j.prior or j.interposed or j.deferred() or j.broken
            or reset_issued(j,idx,'save_pause_'+str(idx)) or reset_issued(j,idx,'preserve_'+str(idx))):
        return False
    # 已经实见原房脱困后才允许再走一次保留进度。新的受阻证据从这次复位之后算起。
    restored=reset_receipt(j,idx)
    if reset_issued(j,idx,'pause_'+str(idx)) and not restored:
        return False
    since=restored['n'] if restored else reentered(j,idx)
    from modules.hotel.hotel_camera import SWEEP
    scope=(j.begin,idx,j.prior['n'])
    if getattr(ctx,'hotel_sweep_key',None)==scope and getattr(ctx,'hotel_swept',0)>=6*SWEEP:
        return True
    # 转正即被商人遮住时可能连第一次 W 都未发。只认当前局当前房的重复定位失败，不伪造移动记录。
    if (getattr(ctx,'hotel_blocked_scan',None)==(j.begin,idx,j.prior['n'],ctx.focus_epoch)
            and j.prior['n']>=since):
        return True
    if confirmed_motion(j,idx) is not j.prior:
        return False
    source=j.prior['step'].split('_',2)
    if len(source)!=3 or source[0] not in ('walk','side','back') or source[1]!=str(idx):
        return False
    if source[2] not in FIGHTS+SERVICES+EVENTS:
        return False
    def count(step):
        """只累计同局、同房、同名门并且确已复核未换房的动作。"""
        return sum(row['n']>since and row['step']==f'{step}_{idx}_{source[2]}' and
                   row['result']==f'步行后第{idx}房，仍在选门' for row in j.in_room(idx,step))
    # 贴顶后前进两次、后撤和横移全都回到原房，重找又丢标，无法发出第三次前进。
    # 横移本身先在原导航内尝试对准，只有重找失败返回分流或恢复原局才按这四个真实回执判卡住。
    walks=count('walk')
    if (walks>=3 or walks>=2 and source[0]=='side') and count('side')>=1 and count('back')>=1:
        return True
    # 中途桌椅挡路时不会后退。三段实际前进都在原处、期间两次独立横移也无效才可替代近门条件。
    # 连续性只保存在这一轮控制器，不能跨镜头接管、切号、重启、交互、换房或目标继承。
    stalled=getattr(ctx,'hotel_blockage',None)
    return bool(source[0]=='walk' and walks>=3 and count('side')>=2 and stalled
                and stalled[:2]==((j.begin,idx,source[2],ctx.focus_epoch),j.prior['n'])
                and stalled[2]>=3 and stalled[3]>=2)

def missing_result(j,idx):
    """已实战却又回了原指引。只复原这一场的后继，同一房最多保留续订一次。"""
    from modules.hotel.hotel_checkout import battle_room
    from modules.hotel.hotel_actions import current_fights,direct_rematch
    if direct_rematch(j,idx):
        return False
    key='fight_'+str(idx)
    done=j.receipt(key)
    saved=j.origin('preserve_'+str(idx))
    return bool(done and battle_room(done)==idx and len(current_fights(j,idx))==1
                and (not saved or saved['n']<done['n']))


_SEARCH_PAGES={'门':('门',),'事件':('事件',),'进场':('沙漏','进场'),'退房':('退房',),'礼盒':('门','退房')}


def _reset_search(ctx,idx):
    """实见复位或同房续订才清旧视角。保留已见奖励、实际领取、过门计时及所有回执。"""
    ctx.hotel_scan_wait=ctx.hotel_sweep_key=None
    ctx.hotel_swept=ctx.hotel_exit_swept=0
    ctx.hotel_exit_sweep=ctx.hotel_exit_approach=ctx.hotel_exit_near_step=None
    ctx.hotel_exit_turn=ctx.hotel_frame_turn=ctx.hotel_past_gift=None
    ctx.hotel_event_near=ctx.hotel_event_fix=ctx.hotel_event_prompt=None
    ctx.hotel_last_track=ctx.hotel_stationary=ctx.hotel_blockage=ctx.hotel_door_stall=None
    ctx.hotel_survey=ctx.hotel_far=ctx.hotel_glass_ready=ctx.hotel_glass_step=None
    state=getattr(ctx,'hotel_gift_visit',None)
    if state and (state.entry,state.room)==(ctx.journal.begin,idx):
        from modules.hotel.hotel_reward_route import Visit
        ctx.hotel_gift_visit=Visit(state.entry,idx,seen=state.seen,done=state.done)


def _unsettled_route(j):
    """即使报价或领取已核实，也必须先看到本次关闭回房，不能借按 Esc 处理另一层。"""
    from modules.hotel.hotel_incentive import OPEN,CLOSE
    opened=j.origin(OPEN)
    closed=j.receipt(CLOSE)
    return bool(j.broken or j.interposed or j.deferred() or j.issued('checkout') or j.issued('settle')
                or opened and (not closed or closed['n']<opened['n']))


def scan_stuck(ctx,idx,frame,*,purpose='门'):
    """调用者已按实发无标转角扫满一周并看过末帧。接手后仅复核同房，不能再发寻路输入。"""
    from modules.hotel.hotel_pages import wait_missing
    from modules.recovery import incidents
    ctx.check()
    j=ctx.journal
    insist(purpose in _SEARCH_PAGES and j.active and j.prior and not ctx._watch.held.active,
           '转镜结束需先松键并确认本局原房')
    if j.pending or j.pending_send:
        return True
    token=(j.begin,idx,j.prior['n'],purpose)
    first=getattr(ctx,'hotel_scan_wait',None)!=token
    if first:
        ctx.hotel_scan_wait=token
        incidents.signal(ctx,'same_page',frame=frame,target_valid=False)
        ctx.note(f'第{idx}房 · 转镜一周未找到{purpose}，原地核实脱离卡死')
    if ctx.claim_attempted or _unsettled_route(j):
        wait_missing(ctx,frame,'原房领取、结算或插入操作待核，不开暂停')
        return True
    if not pause_wall(ctx,idx,event=purpose=='事件',zone=purpose=='进场',search=purpose,visible=frame):
        # 首帧已交公共纠错，下一轮立即看新帧。尚无暂停证据时沿用同一缺项的补读上限。
        if not first:
            wait_missing(ctx,frame,'原房脱困入口或当前任务待核，保持原地')
    return True


def resume_scan(ctx,page,frame):
    """满圈后未发出 Esc 时只补读当前页。实见目标、换房或有新回执，立即交回实际业务。"""
    token=getattr(ctx,'hotel_scan_wait',None)
    j=ctx.journal
    if not token or j.pending:
        return False
    begin,idx,number,purpose=token
    if (not j.active or (j.begin,page.room,(j.prior or {}).get('n'))!=(begin,idx,number)
            or page.kind not in _SEARCH_PAGES[purpose]):
        ctx.hotel_scan_wait=None
        return False
    if purpose=='事件':
        from modules.hotel.hotel_event import event_target,event_key
        found=event_key(frame) or event_target(frame)
    elif purpose=='进场':
        from modules.hotel.hotel_room import start_control
        from modules.hotel.hotel_targets import glass_center,fight_mark
        found=start_control(frame) or glass_center(frame) is not None or fight_mark(
            frame,(None,None,idx,None,'与目标交互后开启战斗'))
    elif purpose=='退房':
        from modules.hotel.hotel_exit_route import inspect_exit
        from modules.hotel.hotel_motion import past_reward
        status=inspect_exit(frame,past_reward(ctx,idx))
        found=status and status[0]!='搜索'
    elif purpose=='礼盒':
        from modules.hotel.hotel_reward_route import gift_key,waypoint,no_extra
        found=gift_key(frame) or waypoint(frame) or page.kind=='退房' and no_extra(frame)
    else:
        from modules.hotel.hotel_doors import exits,scan
        found=exits(ctx,idx,scan(frame))
    if found:
        ctx.hotel_scan_wait=None
        return False
    return scan_stuck(ctx,idx,frame,purpose=purpose)


def pause_anchor(ctx,f,expected,*,event=False,zone=False,after_fight=False,final=False):
    """首次与纠错共用同一房间、任务、控制状态和交互排除，当前已切页就不再按 Esc。"""
    from modules.hotel import hotel_pointer
    from modules.hotel.hotel_room import exit_status,location
    from modules.hotel.hotel_motion import interaction,past_reward,same_label
    j=ctx.journal
    name,rank,idx=expected
    at=location(f)
    if (not at or at[:3]!=(name,rank,idx) or not hotel_pointer.locked(ctx,f)
            or ctx.claim_attempted or _unsettled_route(j)):
        return None
    if interaction(f):
        # 实见退房 F 时仍可为未找到的礼盒申请暂停，绝不按该 F。其余交互只认已办结的路过行。
        scope=getattr(ctx,'hotel_scan_wait',None)
        passed=past_reward(ctx,idx)
        if final and scope==(j.begin,idx,j.prior['n'],'礼盒'):
            from modules.hotel.hotel_checkout import interaction_label
            from modules.hotel.hotel_reward_route import gift_key
            if not interaction_label(f) or gift_key(f):
                return None
        elif not (passed is not None and same_label(f,passed,passed_gift=True)):
            from modules.hotel.hotel_shop import pass_counter
            if (getattr(ctx,'hotel_supplied',None)!=(j.rounds,idx)
                    or not j.shop_finished(idx) or not pass_counter(f)):
                return None
    if zone or after_fight:
        from modules.hotel.hotel_room import field_goal,start_control
        from modules.hotel.hotel_battle import duel,MODES
        valid=(field_goal(f) in ('开启战斗','与目标交互后开启战斗') and not start_control(f)
               and duel._mode_box(f,duel.read(f,MODES)) is None)
    elif event:
        from modules.hotel.hotel_event import objective
        valid=objective(f)
    elif final:
        from modules.hotel.hotel_checkout import registered_exit
        valid=registered_exit(ctx,f)==at
    else:
        valid=exit_status(f,numbers=False)
    if valid and hotel_pointer.KEYS[0] in hotel_pointer.labels(f):
        return '|'.join(map(str,(*at,'')))


def check_pause_request(ctx,page,frame):
    """暂停未打开才允许一次普通导航补按。保留原送达记录，不重发脱困和保留进度动作。"""
    from modules.hotel.hotel_pages import wait_missing
    from modules.hotel.hotel_recheck import recheck
    j=ctx.journal
    sent=j.pending_send
    key=j.pending
    src=j.origin(key)
    expected=original(j)
    idx=page.room
    if (not src or not sent or sent['n']!=src['n']+1 or _unsettled_route(j)
            or expected[2]!=idx or not src['result'].startswith('|'.join(map(str,expected))+'|')):
        return wait_missing(ctx,frame,'暂停送达与原房待核，保留原单')
    post=key=='result_pause_'+str(idx)
    def remains(f):
        now=pause_anchor(ctx,f,expected,event=page.kind=='事件',zone=page.kind in ('沙漏','进场'),
                         after_fight=post,final=page.kind=='退房')
        return same_pause(src['result'],now)
    if not remains(frame):
        return wait_missing(ctx,frame,'正在核对原暂停请求的房间和当前任务')
    return recheck(ctx,remains,'暂停前的原房任务')


def pause_wall(ctx,idx,*,event=False,zone=False,after_fight=False,search=None,visible=None):
    """扫满一周与实走受阻共用原生暂停。保留进度与战后回读仍由原单分别核实。"""
    j=ctx.journal
    name,rank,num=original(j,scan_room=idx if search else None)
    if after_fight:
        if (num!=idx or not j.active or j.pending or j.interposed or j.deferred() or j.broken
                or not missing_result(j,idx) or j.issued('result_pause_'+str(idx))):
            return False
    elif event or zone or search:
        if (num!=idx or not j.active or j.pending or j.interposed or j.deferred() or j.broken
                or reset_issued(j,idx,'preserve_'+str(idx))
                or reset_issued(j,idx,'pause_'+str(idx)) and not reset_receipt(j,idx)):
            return False
    elif num!=idx or not blocked_door(j,idx,ctx):
        return False
    final=search=='退房'
    if search=='礼盒':
        from modules.hotel.hotel_room import location
        here=location(visible)
        if not here or here[:3]!=(name,rank,idx):
            return False
        final=here[2]==here[3]
    if final:
        from modules.hotel.hotel_checkout import terminal
        terminal(ctx,idx)
    def anchor(f):
        return pause_anchor(ctx,f,(name,rank,idx),event=event,zone=zone,after_fight=after_fight,final=final)
    # 扫视末帧仅用于原地定位，press 会在提交与临按时分别用新帧核实同一任务。
    token=anchor(visible) if visible is not None else stable(ctx,anchor,seconds=1.3,frames=1)
    if not token:
        return False
    saved=bool(reset_receipt(j,idx))
    key=('result_pause_' if after_fight else 'save_pause_' if saved else 'pause_')+str(idx)
    press(ctx,key,lambda f:same_pause(token,anchor(f)),'esc',detail=token)
    ctx.wait(.25)
    ctx.note('战后仍是原任务 · 保留本局恢复结果' if after_fight else
             '脱困后同房再次受阻 · 核实保留进度入口' if saved else '原房寻路受阻 · 核实脱离卡死或冷却文字')
    return True

@vision.frame_value
def cooling(frame):
    """只有暂停菜单右下的明确冷却文字才当作暂不可用。暗色、单独数字和未见按钮均不作推断。"""
    labels=layout.expanded(frame,[(1538,895,1919,1067)]).labels
    return any(t.bounds and readable(t.confidence) and position.inside(t.x,t.y,(1550,908,1908,1044))
               and re.fullmatch(r'(?:脱离卡死)?(?:冷却中|暂不可用|正在冷却|冷却时间|冷却剩余)[：:0-9秒sS分()（）.]*',
                                layout.word(t.text)) for t in labels)


@vision.frame_value
def pause_menu(frame):
    """识别旅馆暂停菜单。仅在四个独立区域的文字各在原位时返回真，不把普通设定页当成暂停。"""
    # 左下三个选项逐行相距约 89。右下脱离卡死和左下退出战斗不共用落点，退出战斗仅作反证。
    from modules.hotel.hotel_pause import menu
    return bool(menu(frame) and (page_label(frame,'脱离卡死',(1745,967,1857,1013)) or cooling(frame)))

def same_pause(token,other):
    """主题、档位与进度必须同一。脚本不消费的步骤只在两帧都有明确读数时排除余额冲突。"""
    if not token or not other:
        return False
    left,a=token.rsplit('|',1)
    right,b=other.rsplit('|',1)
    return left==right and (not a or not b or a==b)

def pause_same(frame,token):
    """从暂停页新帧核实原进度、同一局券数、菜单与中间无弹窗。不使用下方退出选项。"""
    from modules.management.tools import story_skip
    if not story_skip.clickable() or not pause_menu(frame):
        return False
    # 这里核的是同一房的菜单，不认退出或保留进度按钮。
    from modules.hotel.hotel_pause import details
    actual=details(frame)
    if not actual or not same_pause(token,'|'.join('' if v is None else str(v) for v in actual)):
        return False
    page=layout.expanded(frame,[(617,324,1303,762)]).safe()
    return not page.dialog() and not page.blocking_notice() and not any(
        len(w.text)>=2 and w.text not in ('继续','保留进度','退出战斗','脱离卡死') for w in page.labels)

def unstick(ctx,frame):
    """原游戏自带脱困优先。只在本局确认持续卡门并且脚本自行打开菜单时点右下专用按钮。"""
    j=ctx.journal
    insist(not ctx.claim_attempted and not _unsettled_route(j),'原房有领取或退房待核，暂停菜单不发输入')
    name,rank,num=original(j)
    fix='unstick_'+str(num)
    restored=reset_receipt(j,num)
    post='result_pause_'+str(num)
    after_fight=bool((j.pending or (j.prior or {}).get('step'))==post and missing_result(j,num))
    pause=post if after_fight else ('save_pause_' if restored and reset_issued(j,num,'save_pause_'+str(num)) else 'pause_')+str(num)
    token=(j.origin(pause) or {}).get('result','')
    insist(token.startswith(f'{name}|{rank}|{num}|'),'暂停没有同局卡门凭据')
    if j.pending==fix:
        # 同一菜单仍在且有明确冷却，记录该次请求的真实结果。倒数和转场不能记作脱困成功。
        if (time.monotonic()-getattr(ctx,'hotel_reset_at',0.)>=5.4 and cooling(frame)
                and pause_same(frame,token)):
            confirm(ctx,fix,'脱困冷却 · 仍为原房暂停 · '+token)
        else:
            from modules.hotel.hotel_pages import previous_page
            return previous_page(ctx,ctx.hotel_dispatch,frame)
    if not pause_same(frame,token):
        from modules.hotel.hotel_pages import wait_missing
        return wait_missing(ctx,frame,'脱困暂停页的原房、菜单或遮挡待核')
    if j.pending==pause:
        confirm(ctx,pause,'原房暂停 · '+token)
    if after_fight or restored or cooling(frame) or (j.prior and j.prior['step']==fix and j.prior['result'].startswith('脱困冷却')):
        from modules.hotel.hotel_pause import MENU
        key='preserve_'+str(num)
        insist(not j.pending and j.prior and j.prior['step'] in (pause,fix)
               and j.prior['n']>(j.origin(pause) or {})['n'] and (after_fight or not reset_issued(j,num,key)) and not j.deferred()
               and not j.interposed and not j.broken,'保留进度必须有当前原房的暂停回读')
        def save_target(f):
            if pause_same(f,token):
                return page_button(f,'保留进度',MENU[1])
        click(ctx,key,save_target,'战后原房任务未更新 · 保留进度' if after_fight else '同房脱困仍受阻或冷却 · 保留进度',detail=token)
        ctx.hotel_save_return=(j.begin,num,j.pending_send['n'],token)
        ctx.note('仅保留原局 · 不选退出战斗或终止结算 · 等待本局续订')
        return
    insist(not j.pending and j.prior['step']==pause and not reset_issued(j,num,fix),'暂停未核清，不能代替本人处理')
    click(ctx,fix,lambda f:page_button(f,'脱离卡死',(1745,967,1857,1013)) if pause_same(f,token) else None,'右下脱离卡死 · 保留原局',detail=token)
    ctx.hotel_reset_at=time.monotonic()
    ctx.note('已请求原生脱困 · 等待位置重置结束与原房数据返回')

@vision.frame_value
def resetting(frame):
    """原生脱困倒数期间底层仍有选门任务。进度是否重置须单独按中央文字和倒数核实。"""
    # 实见 5s 与“位置重置中…”叠在选门任务上，之后还会有黑屏载入，不能从背景判完成。
    return bool(layout.matches(frame,(877,586,1051,632),'位置重置中.*'))

def resumed_door(ctx,frame,idx):
    """脱困回到游戏时只结清同局进度下的实读任务，不把倒数背景记为完成。"""
    from modules.hotel.hotel_room import location,exit_status
    j=ctx.journal
    step=j.pending
    src=j.origin(step)
    # 旧版曾把倒计时背景写成完成。最后一秒后才在同一实际房间核账，等待时不发方向或交互。
    elapsed=time.monotonic()-getattr(ctx,'hotel_reset_at',0.)
    if elapsed<5.4 or resetting(frame):
        return ctx.wait(.16)
    at=location(frame)
    from modules.hotel.hotel_event import objective
    from modules.hotel.hotel_room import field_goal
    from modules.hotel.hotel_checkout import registered_exit
    if not at or at[2]!=idx or not (field_goal(frame) in ('开启战斗','与目标交互后开启战斗')
                                    or exit_status(frame,numbers=False) or objective(frame)
                                    or at[2]==at[3] and registered_exit(ctx,frame)==at):
        from modules.hotel.hotel_pages import wait_missing
        return wait_missing(ctx,frame,'脱困倒数结束，原房进度或任务待核')
    token='|'.join(map(str,(*at,'')))
    insist(step=='unstick_'+str(idx) and src and same_pause(src['result'],token),'脱困前后主题、进度或可见余额冲突')
    confirm(ctx,step,'脱困后已回同房 · '+token)
    from modules.hotel.hotel_room import remember_room
    remember_room(at)
    # 位置重置后只计了最后7.37秒。清导航和受阻定位信息，不消掉原房累计用时。
    _reset_search(ctx,idx)
