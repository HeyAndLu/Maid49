"""旅馆只看当前画面的页面识别。这里没有账本、任务队列、房序或上一个操作的参数。"""
from modules.hotel import hotel_layout as layout
from modules.control.vision import position
from modules.control.vision.vision import loading_card
from modules.hotel import hotel_pointer
from dataclasses import dataclass
import time
import weakref
import cv2
import numpy as np
from modules.hotel import hotel_vision as vision
from modules.combat import combat_tool
from modules.management.tools import story_skip
from modules.hotel import blank_close
from modules.hotel.hotel_session import insist
from modules.hotel.hotel_lobby import page_label,page_word,readable
from modules.hotel.hotel_routes import THEMES,requested_goal,active_goal
from modules.hotel.hotel_counter import SHOP_STEPS,shop_index

@dataclass(frozen=True)
class Page:
    """kind 是动作类别，anchor 是判页所用的固定标志，room 只在当前任务行带有房号时提供。"""
    kind:str
    anchor:str
    room:int=0

# 全部取国服 1920×1080 实读文字。弹层标题优先于底下的页面，不依照程序想走的路线排顺序。
COVER={'住宿中止':'中止结算','退房离店':'结算','获得礼宾卡':'实收','获得纪念品':'实收','获得催化剂':'实收',
       '挑战失败':'失败','战斗失败':'失败','入住失败':'失败'}
PANELS={'催化剂选择':'催化剂','催化剂重塑':'重塑','礼宾卡选择':'礼宾卡','纪念品选择':'纪念品',
        '商店':'商店',**{t+'层级':'层级' for t in THEMES}}
TASKS={'与目标交互后开启战斗':'沙漏','开启战斗':'进场','选择一扇门进入下一房间':'门',
       '与目标交互后进行随机事件':'事件','交互后结算本局':'退房'}
# 只处理正在显示的物品与免费结算。商店重塑虽然同名，必须回原柜台核账。
OFFERS={'催化剂':('pick_','equip_'),'礼宾卡':('bless_','accept_'),'纪念品':('relic_','relic_accept_')}
PREVIEWS=tuple(pair[0] for pair in OFFERS.values())
ACCEPTS=tuple(pair[1] for pair in OFFERS.values())
REWARD_PAGES=frozenset((*OFFERS,'重塑','额外强化'))
GAIN_STEPS=('equip_','accept_','reshape_','bonus_','relic_accept_','event_end_','notice_close')

def free_play(frame):
    """锁鼠时按当前目标行或简化战斗标志判定场上页面。任务受光时只补读该行。"""
    from modules.hotel import hotel_battle as battle
    from modules.hotel.hotel_room import location,task,conflicts,remember_room
    if not combat_tool.clear(frame):
        return None
    if conflicts(frame):
        return Page('档位冲突','总房数与本局进度不一致')
    # 简化模式只负责分流，实际出招另核本帧任务、敌人或首领栏等战斗标志。
    if battle.duel._mode_box(frame,battle.duel.read(frame,battle.MODES)) is not None:
        return Page('战斗','简化模式')
    here=location(frame)
    if not here:
        return None
    from modules.hotel.hotel_room import field_goal
    title=field_goal(frame)
    if title=='任务冲突':
        return Page('档位冲突','同帧任务行出现冲突，待核本房',here[2])
    def current(kind,anchor):
        remember_room(here)
        return Page(kind,anchor,here[2])
    if title in TASKS:
        return current(TASKS[title],title)
    # 遮挡的同一标志用已有局部读字纠错。部分选门字只允许后续转镜，不能凭此发出步行或交互。
    now=task(frame)
    if now and now[-1] in TASKS:
        return current(TASKS[now[-1]],now[-1])
    from modules.hotel.hotel_checkout import objective
    from modules.hotel.hotel_event import objective as event
    from modules.hotel.hotel_doors import turn_status
    if objective(frame):
        return current('退房','交互后结算本局')
    if event(frame):
        return current('事件','随机事件任务')
    if turn_status(frame):
        return Page('门','选门任务局部',here[2])
    return None

@vision.frame_value
def blank_hint(frame):
    """独立旅馆默认启用通用关闭。只在同张不可变帧上共享结果，跨帧、失焦或换页必须重读。"""
    return blank_close.locate(frame,vision.words_at)

def blank_prompt(frame):
    """为商店实收提供同一提示的空白位置。是否确认购买始终由订单原有回读决定。"""
    hint=blank_hint(frame)
    return hint.point if hint else None

@vision.frame_value
def notice_identity(frame):
    """标题与物品分开识读。类别内唯一近似名也可识别，冲突、重名或叠层继续补读。"""
    from modules.hotel.hotel_counter import KINDS,received_name
    from modules.hotel.hotel_relic import card_notice
    from modules.hotel.hotel_loot import bonus_view
    catalog=getattr(vision.controller(),'catalog',None)
    if not catalog:
        return None
    titles=layout.expanded(frame,[(757,15,1178,100)])
    from modules.hotel.hotel_counter import notice_heading
    headers=[title for t in titles.labels if t.bounds and vision.page_score(t.confidence)
             and position.near(t.x,t.y,960,62) and (title:=notice_heading(t,bonus=True))]
    # Bonus 沿用左上催化剂选择标题，中央未必另有“额外强化”四字。完整单卡证据仍由 bonus_view 独立核实。
    if (not headers and offer_title(frame)=='催化剂') or headers in (['额外强化'],['获得催化剂']):
        extra=bonus_view(frame)
        if extra and catalog.contains('催化剂',extra[0]):
            return '额外强化',extra[0]
        if headers!=['获得催化剂']:
            return None
    if len(headers)!=1:
        return None
    kind=headers[0][2:]
    if kind=='礼宾卡':
        labels=card_notice(frame)
        if labels:
            return kind,*sorted(labels)
    # 同一事件依次显示两个单件催化剂和一张双纪念品通知。实机后者两列位于
    # x752、1177，y430。按完整标题带找每件实物，数量不由已弹几次或固定中列推断。
    # 这里只区分展示页。柜台交易仍由 delivery 和 receipt 核实本笔单件、价格及余券。
    if kind not in KINDS or not blank_hint(frame):
        return None
    from modules.hotel.hotel_counter import notice_panel
    area=(136,418,1784,478)
    items=layout.expanded(frame,[area,(760,837,1165,944),(1477,900,1881,1032)])
    if notice_panel(frame,items,kind) is None:
        return None
    rows=[]
    for t in items.labels:
        if not t.bounds or not position.inside(t.x,t.y,area) or t.confidence<=.56:
            continue
        raw=received_name(t.text)
        if not (1<=len(raw)<=16 and (vision.page_score(t.confidence) or catalog.contains(kind,raw))):
            continue
        name=catalog.item_name(raw,kind=kind)
        if name:
            rows.append((t.x,t.y,name,t.bounds))
    if not rows:
        return None
    rows.sort()
    if any(a[3][2]>b[3][0] or abs(a[1]-b[1])>position.RADIUS for a,b in zip(rows,rows[1:])):
        return None
    if len(rows)==1 and not position.inside(rows[0][0],rows[0][1],(909,393,1011,548)):
        return None
    return kind,*(a[2] for a in rows)


def remember_blank(ctx,frame):
    """独立单步中已发出的到账关闭也计入通用限频。找不到完整提示时不猜落点，不补点。"""
    j=ctx.journal
    hint=blank_hint(frame)
    if hint:
        token=j.rounds,(j.pending_send or j.prior or {}).get('n')
        ctx.hotel_blank=blank_close.sent(getattr(ctx,'hotel_blank',None),token,hint,notice_identity(frame))

def page_arrival(ctx,frame):
    """按原帧到达判页的时间算。识字耗时不能把点击后第一张旧图变成超时。"""
    sample=getattr(ctx,'hotel_page_time',None)
    if sample and sample[0]() is frame and sample[1:3]==(ctx.focus_epoch,ctx.delivered):
        at=sample[3]
    else:
        at=ctx.last_frame if frame is ctx._frame and ctx.last_frame else time.monotonic()
    return at


def delivery_age(ctx,frame):
    """本帧距离上次实际送达的时间，供界面过渡共用。"""
    return page_arrival(ctx,frame)-getattr(ctx,'hotel_delivery_at',0.)


def opening_notice(ctx,frame):
    """仅本次局内购买刚发出的渐显期。换单、已收和外部接回均不能套用。"""
    j=ctx.journal
    return (j.pending_send and (j.pending or '').startswith('buy_')
            and j._received_send!=j.pending_send['n']
            and getattr(ctx,'hotel_click_id',None)==(j.pending,j.pending_send['n'],ctx.delivered)
            and 0<=delivery_age(ctx,frame)<1.4)


def dismiss_blank(ctx,frame):
    """首次见底部提示就关闭。只记一条提示，不把点击当作购买、重塑或免费选卡的回执。"""
    from modules.hotel.hotel_actions import Action,validate,interposed_click
    from modules.control import screen_guard
    j=ctx.journal
    insist(j.active and not j.deferred_start and ctx.hotel_window_ok(),'本局未在原窗口')
    hint=blank_hint(frame)
    key,sent=j.pending or '',j.pending_send
    token=j.rounds,(sent or j.prior or {}).get('n')
    last=getattr(ctx,'hotel_blank',None)
    # 上一张已点掉，先让收尾空底消失，下一张完整物品再单独判断。
    same_close=bool(last and last.token==token and getattr(ctx,'hotel_blank_sent',None)==ctx.delivered)
    # 取帧时还在消退的通知不会因为 OCR 花了一秒就变成「点击未生效」。
    seen=page_arrival(ctx,frame)
    if same_close and seen-last.when<.26:
        return ctx.wait(.06)
    buying=key.startswith('buy_')
    delivered=bool(buying and sent and j._received_send==sent['n'])
    from modules.hotel.hotel_counter import delivery,remember_delivery,mark_patches
    # 药用铃兰、地窖陈酿在提示出现时中间仍是空底，下一帧才有实物。
    # 仅当原单动画内连文字轮廓都没出现时跳过大框识字。纹理只用于提前补帧，不能核单或授权点击。
    if buying and not delivered and opening_notice(ctx,frame):
        l,t,r,b=position.expand((779,370,1141,554))
        band=cv2.cvtColor(frame[t:b,l:r],cv2.COLOR_BGR2GRAY)
        if cv2.countNonZero(cv2.Canny(band,52,126))<32:
            return ctx.wait(.09)
    notice_began=time.monotonic()
    order=delivery(ctx,frame,key,sent) if buying and not delivered else None
    identified=time.monotonic() if order else None
    # 先绑定原单与实收。移动和按下前只重看本张通知的标题、实物名称及空白行，变化时才完整补读。
    patches=None
    if order:
        y=429 if order[2]=='礼宾卡' else 463
        patches=mark_patches(frame,((814,36,1106,89),(812,y-52,1108,y+56)))
    if buying and not delivered and order is None:
        # 寒水方图标尚在淡入，只有模糊轮廓。仅首次载入时追加一张新图；
        # 新图仍未核清归原单纠错，绝不关掉身份不明的实收或重发购买。
        if opening_notice(ctx,frame) and getattr(ctx,'hotel_receipt_warming',None)!=token:
            ctx.hotel_receipt_warming=token
            return ctx.wait(.09)
        return wait_missing(ctx,frame,'原购买单件实收尚未核清，不提前关通知')
    if delivered and same_close and seen-last.when<1.1:
        recent=getattr(ctx,'hotel_order_notice',None)
        if recent and recent[0] is last:
            from modules.hotel.hotel_counter import same_patch
            if all(same_patch(frame,*part) for part in recent[1]):
                return ctx.wait(.06)
    identity=order[2:] if order else notice_identity(frame)
    # 对白结束后，底部空白行先亮，卡片稍后才展开。只在原事件第一次露出空提示时让动画走一帧。
    # 无法命名的正常空白通知仍可关，不把物品名称当成所有展示页的操作门槛。
    if (not identity and key.startswith(('event_end_','answer_','talk_'))
            and (not last or last.token!=token) and getattr(ctx,'hotel_notice_warming',None)!=token):
        ctx.hotel_notice_warming=token
        return ctx.wait(.16)
    if identity and identity[0]=='额外强化' and key.startswith('equip_') and key!='equip_'+identity[1]:
        return wait_missing(ctx,frame,'额外强化与本次催化剂不一致，不提前关闭')
    # 同一张非交易卡片的标题和卡名不变时，临按仍查空白行，无须重扫卡片全文。
    if not order and identity and identity[0] in ('礼宾卡','催化剂','纪念品') and len(identity)<=3:
        centers=(960,) if len(identity)==2 else (755,1165)
        patches=mark_patches(frame,[(814,36,1106,89)]+[(x-137,370,x+137,524) for x in centers])
    # 空白关闭是可逆的展示层。父单始终保持原状，若同一明确提示仍在只补关一次。
    again=bool(vars(ctx).get('hotel_resume_notice'))
    if delivered:
        # 火彩晶第一张实收后另有同名 Lv3 Bonus。两层共用一个购买号；
        # 原窗接回只恢复识别这一张结果的资格，不能重建购买或把它当第二份实收。
        restart=getattr(ctx,'hotel_shop_bonus',None)
        bonus_now=identity==('额外强化',key.split('_',4)[-1])
        resumed=bool(bonus_now and restart==(j.rounds,sent['n'],identity))
        if (not identity and last and last.token==token and 0<=ctx.last_frame-last.when<1.35):
            return ctx.wait(.12)
        if (not j.received_close() or not identity or (not resumed and (not last or last.token!=token))
                or identity[0]=='额外强化' and not bonus_now):
            return wait_missing(ctx,frame,'原购买已有实收，仅读新的明确通知')
    if not blank_close.ready(last,token,hint,identity):
        if (not hint or not last or last.token!=token or not identity or last.hint.caption!=hint.caption
                or (last.identities and last.identities[-1]!=identity)):
            return wait_missing(ctx,frame,'物品提示正在切换，重读本帧内容')
        if seen-last.when<1.1:
            return ctx.wait(.06)
        if last.count>1 and (not last.identities or last.identities.count(identity)>1 or last.count>len(last.identities)):
            return wait_missing(ctx,frame,'本次空白提示已补关，等待后继')
        again=True
    if again:
        from modules.recovery import clicks,retrying
        clicks.failed(ctx,'same_page',frame=frame,same_page=True,can_repeat=True,action='点击')
        if not retrying.wait_retry(ctx,1,deadline=ctx.end,report=False):
            return wait_missing(ctx,frame,'原提示等待重读')
        ctx.log('同一物品空白提示仍在 · 重新定位补关一次，不重发原事件、购买或领取')
    if not again and last and last.token==token and getattr(ctx,'hotel_blank_sent',None)==ctx.delivered:
        from modules.recovery import clicks
        if not clicks.confirm(ctx,frame=frame):
            clicks.failed(ctx,'receipt',frame=frame,can_repeat=False)
        ctx.hotel_blank_sent=None
    verified=None
    def target_now(f):
        """插入前、移动时和按下前均在当前真实帧重新查验，不引用移动前的物品图。"""
        nonlocal verified
        verified=None
        point=hint.target(f,blank_hint)
        if not point:
            return None
        if order:
            if delivery(ctx,f,key,sent,patches=patches)!=order:
                return None
        elif delivered and (not sent or (j.interposed[1] if j.interposed else j.pending_send) is not sent):
            return None
        elif identity:
            from modules.hotel.hotel_counter import same_patch
            if not (patches and all(same_patch(f,*part) for part in patches)) and notice_identity(f)!=identity:
                return None
        verified=f
        return point
    from modules.recovery import retrying
    before=ctx.delivered
    old=ctx.phase
    ctx.hotel_sent=False
    target=hint.point
    # 旅馆仍走自身的 F9、原窗口和单次点击凭据，通用模块不直接发输入。
    ctx.hotel_action=Action('dismiss_blank',target_now,target)
    ctx.phase=ctx.hotel_action.phase
    def after_sent():
        """已交付才附记实收，先于看护撤权。仅留原件旁证，不代替实际余额回读。"""
        insist(verified is not None and verified is not fresh,'缺少空白关闭临按复核，保留原单')
        current_notice=blank_close.sent(last,token,hint,identity)
        if vars(ctx).pop('hotel_resume_notice',0):
            from dataclasses import replace
            current_notice=replace(current_notice,count=current_notice.count+1)
        ctx.hotel_blank=current_notice
        # 仅用于认出本次原件尚在淡出。既不签发第二次关闭，也不结清待核券数。
        ctx.hotel_order_notice=(current_notice,patches) if order and patches else None
        if identity and (not last or last.token!=token or identity not in last.identities):
            # 同一事件发出的不同物品是实际进度，不能耗用前一个实物的缺项重试次数。
            ctx.hotel_gap_key=None
        ctx.hotel_blank_sent=ctx.delivered
        j.record('提示','dismiss_blank',j.pending or '')
        if order:
            remember_delivery(ctx,order)
    try:
        # 订单、同一件实物和关闭行已在当前帧绑定。复用这一帧作准备，按下前看护仍取新图，
        # after_sent 还要求临按帧不同，绝不复用这个依据去提交新的购买。
        reusable=order and frame is ctx.hotel_last_frame and ctx.hotel_read_epoch==ctx.focus_epoch and ctx.can_reuse(frame)
        fresh=frame if reusable else ctx._fresh_frame()
        validate(ctx,fresh)
        with interposed_click(ctx,'dismiss_blank',after_sent=after_sent):
            ctx.click(*ctx.hotel_action.point)
        if order:
            # 看护已切到临按图，事后回读旧图会重做 OCR 并挤掉新帧缓存。
            ctx.log(f'商店通知至关闭 {time.monotonic()-notice_began:.2f} 秒 · 原单识别 {identified-notice_began:.2f} 秒 · 复用准备帧 {int(reusable)}')
        card=' / '.join(identity) if identity else '未读到唯一物品'
        ctx.log('已点空白关闭 · 原动作待核 '+str(j.pending or '无')+f' · 空白行 {target[1]} · '+card)
    except (screen_guard.NavChanged,retrying.FrameChanged) as error:
        from modules.hotel.hotel_session import report
        attempted=ctx.hotel_sent or ctx.delivered!=before
        report(ctx,error,code='receipt' if attempted else 'motion')
        if (attempted or j.broken or j.interposed or ctx._committing or ctx._watch.held.active
                or ctx._watch.held.channel_failed or ctx._watch.release_error is not None):
            raise
        ctx.check()
        ctx.log('关闭提示已变化 · 未发')
    finally:
        ctx.hotel_action=None
        ctx.phase=old
        ctx._watch.discard()
    if ctx.hotel_sent and (j.pending or '').startswith('equip_'):
        # 只在关完后利用按下前的同帧核查额外等级。不会延迟首击，也不因漏读重关或擅自清账。
        from modules.hotel.hotel_loot import bonus_view
        extra=bonus_view(verified)
        if extra and j.pending=='equip_'+extra[0]:
            j.record('强化',j.pending,'额外强化 '+' '.join(extra))
    elif ctx.hotel_sent and j.pending=='relic_accept_秘密雪克杯':
        # 即时关闭优先。用刚才按下前的画面补记实际赠品，漏读不重关，也不能按资料推测赠了几张。
        from modules.hotel.hotel_relic import card_notice
        gifts=card_notice(verified)
        if gifts and all(ctx.catalog.contains('礼宾卡',name) for name in gifts):
            j.record('赠卡',j.pending,'实收礼宾卡 '+'、'.join(gifts))
    ctx.wait(.08)

@vision.frame_value
def offer_title(frame):
    """国服当前选卡、重塑共用左上角一行。识别页种后由对应处理器独立核实是否能提交。"""
    names=tuple(t for t,kind in PANELS.items() if kind in REWARD_PAGES)
    hit=page_label(frame,names,(42,25,352,112))
    if hit:
        return PANELS[hit.text]

@vision.frame_value
def offer_overlay(frame):
    """仅从当前帧识别应优先处理的空白提示或选卡页，缺失时让其他页面继续判断。"""
    # 两种关闭文案均优先于底层卡片。文案和落点取自本帧，不按页面类别猜测。
    hint=blank_hint(frame)
    if hint:
        return Page('空白关闭',hint.caption)
    kind=offer_title(frame)
    if kind:
        return Page(kind,'催化剂重塑' if kind=='重塑' else kind+'选择')
    return None

def identify(frame,*,read_dialogue=True,read_pointer=True):
    """仅依据本帧可见特征判页。允许调用方跳过已结束的对白支线，不由预期页推断结果。"""
    if frame.shape!=(1080,1920,3):
        return None
    # 无论鼠标锁区是否已随转场释放，卡片标题均可插入。底层任务不会挡住可见的免费页。
    overlay=offer_overlay(frame)
    if overlay:
        return overlay
    captured=hotel_pointer.captured(frame)
    if captured:
        from modules.hotel.hotel_city import resetting
        if resetting(frame):
            return Page('位置重置','位置重置中')
        return free_play(frame)
    # 旅馆暂停有右下“脱离卡死”，不把普通游戏的设置页、退出按钮或确认框认成同一类。
    from modules.hotel.hotel_city import pause_menu
    if pause_menu(frame):
        return Page('暂停','保留进度与脱离卡死')
    # 战斗中缺少脱困按钮，继续操作只解析这一页的本次运行授权。
    from modules.hotel.hotel_pause import details
    paused=details(frame)
    if paused:
        return Page('战斗暂停','原房继续',paused[2])
    # 已失败页的标题位于 y242，先按本帧实际标志插入，旧的厅外预期不能覆盖它。
    from modules.hotel.hotel_defeat import failure_heading,points_header
    if points_header(frame):
        return Page('失败结算','客房寻珍')
    failure=failure_heading(frame)
    if failure:
        return Page('失败',failure)
    # 同帧提取左上标题、中央结果和右栏层级名。只读几条短带，不反复识别整屏。
    headings=layout.expanded(frame,[(27,18,621,118),(729,17,1195,134),(1415,93,1684,170)])
    if headings.blocking_notice() or headings.dialog() or headings.has('验证码','登录游戏','重新登录','账号验证','连接中断'):
        return Page('中止','验证或其他弹窗')
    # 只对实测同一行的疑难页名补读。到账提示保留原文，另走专用回执。
    names=(*PANELS,'选择角色','搭档预览',*(n for n,kind in COVER.items() if kind!='实收'))
    words=[]
    for item in headings.labels:
        if item.text in COVER and COVER[item.text]=='实收':
            if item.confidence>.55:
                words.append(item)
        elif hit:=page_word(frame,item,names):
            words.append(hit)
    top={t.text for t in words if position.inside(t.x,t.y,(729,17,1195,134))}
    covers=top.intersection(COVER)
    if len(covers)==1:
        key=covers.pop()
        return Page(COVER[key],key)
    if len(covers)>1:
        return None
    left={t.text for t in words if position.inside(t.x,t.y,(27,18,621,118))}
    # 队伍两个页签标题常驻，以亮的页签为唯一当前页；不以队员个数猜页面。
    if left.intersection(('选择角色','搭档预览')):
        # 两个标题都可见时不能套同一偏移。用本帧各自的实测行定位；动画中缺一侧仍可
        # 由另一侧题名带出同排取景，但必须看到两格互斥亮态，不能以默认原点补位。
        def tab_light(key,box,other):
            delta=layout.offset(frame,key)
            if delta is None:
                delta=layout.offset(frame,other)
            if delta is None:
                return None
            roi=layout.shifted(box,delta)
            if not roi:
                return None
            return layout.crop(frame,roi).mean()
        a=tab_light('选角',(64,50,113,84),'选人')
        b=tab_light('选人',(347,50,395,84),'选角')
        if a is None or b is None:
            return None
        if a>130 and b<108:
            return Page('阵容','选择角色')
        if b>130 and a<108:
            return Page('预览','搭档预览')
        return None
    left.update(t.text for t in words if t.text in PANELS and PANELS[t.text]=='层级' and position.inside(t.x,t.y,(1415,93,1684,170)))
    hits=left.intersection(PANELS)
    if len(hits)==1:
        key=hits.pop()
        if key=='催化剂选择':
            # Bonus 单卡浮层优先交给单卡关闭；不可把下层的三选一再选一次。
            from modules.hotel.hotel_loot import bonus_view
            if bonus_view(frame):
                return Page('额外强化','Bonus')
        return Page(PANELS[key],key)
    if len(hits)>1:
        return None
    # 选项和普通对白同属事件，现场可能已经有选项。具体动作只由本段实际选项或底部继续标志决定。
    from modules.hotel.hotel_dialog import dialogue_visible
    from modules.hotel.hotel_inventory import bag_title
    from modules.hotel.hotel_lobby import theme_mark
    if bag_title(frame):
        return Page('配装','催化剂装配标题')
    if theme_mark(frame):
        return Page('大厅','大厅标题与可见主题行')
    if read_dialogue and dialogue_visible(frame):
        # 独立识别或冷启动只说明现场出现对白，房间关联等打开本局记录后再确定。
        return Page('对白','事件对白区')
    from modules.hotel.hotel_room import field_goal,room_no
    if read_pointer and field_goal(frame)=='选择一扇门进入下一房间':
        number=room_no(frame)
        if number:
            return Page('选门指针','选门任务仍可见',number)
    return None

class UnknownPageRead(RuntimeError):
    """仅代表纯判页失败，外层只能重取画面，不能重跑先前输入。"""

def read_page(ctx,frame):
    """主判页、同页漏项和插页探测共用原图上报。只让无输入、可安全重取的纯判页返回补读。"""
    from modules.control import desktop
    from modules.recovery import clicks
    from modules.hotel.hotel_session import report
    try:
        # 已在本房交易中只改变查找顺序。由同帧柜台、券栏、货架和遮挡共同定页，
        # 优先交还实际插入的实收/选卡；查不到才排查暂停、失败、选角等无关页面。
        j=getattr(ctx,'journal',None)
        step=(j.pending or (j.prior or {}).get('step','')) if j and j.active else ''
        if step.startswith(SHOP_STEPS):
            from modules.hotel.hotel_counter import shell
            overlay=offer_overlay(frame)
            if overlay:
                return overlay
            if shell(frame):
                return Page('商店','商店')
            # 按 F 后 0.11 秒仍见选门任务，锁鼠已解除。先看真实货架和弹层，
            # 不让这一瞬间的底图触发整页查找和指针恢复。沿用免费入口的响应时限，不额外等满。
            if step.startswith('shop_open_') and j.pending_send and j.pending==step:
                from modules.hotel.hotel_actions import NAV_RESPONSE
                sent=j.pending_send['n']
                age=delivery_age(ctx,frame)
                if (sent>j.loaded and (getattr(ctx,'hotel_delivery_scope',None) or ())[:2]==(step,sent)
                        and 0<=age<NAV_RESPONSE):
                    if getattr(ctx,'hotel_open_seen',None)!=(j.begin,sent):
                        ctx.hotel_open_seen=(j.begin,sent)
                        from modules.recovery import run_trace
                        run_trace.event(ctx,'流程',{'具体阶段':'旅馆开店 · 过渡中只等柜台与弹层',
                                                  '实际耗时毫秒':round(age*1000)})
                    return None
        # 从按 F 到对白结束不可能过门。接续、选项确认后的无待发间隙也走同一条路径。
        talking=step.startswith(('open_event','talk_','answer_','event_end_'))
        if talking:
            from modules.hotel.hotel_dialog import dialogue_visible
            from modules.hotel.hotel_event import event_stage
            stage=event_stage(j)
            if stage:
                from modules.hotel.hotel_room import bind_event
                bind_event(j,stage)
                overlay=offer_overlay(frame)
                if overlay:
                    return overlay
                if dialogue_visible(frame):
                    return Page('对白','事件原局对白',stage[0])
        # 末房退房 F 已发，退场动画还能看见房号和场景装饰，旧分支误称事件对白。
        # 仅略过本局已结束的对白识别，结算、暂停、提示和真实回厅仍需本帧证据。
        checking_out=bool(j and j.pending in ('checkout','settle') and j.pending_send)
        return identify(frame,read_dialogue=not checking_out and not talking,read_pointer=not checking_out)
    except (RuntimeError,OSError,desktop.FocusChange):
        # 由外层保留看护、资源提示、急停及已分类的过场异常语义。
        raise
    except Exception as error:
        category=report(ctx,error,frame=frame)
        j=ctx.journal
        if (category not in ('guard','unexpected') or not ctx.hotel_window_ok() or ctx._committing or ctx._watch.held.active
                or ctx._watch.held.channel_failed or ctx._watch.release_error is not None
                or ctx.hotel_action or j.broken or j.interposed or clicks.delivery_unknown(ctx)
                or j.pending and not j.pending_send):
            raise
        raise UnknownPageRead('旅馆判页出现未分类异常，保留原动作，仅取新图') from error


def observe(ctx,seconds=9):
    """等待任何可确定的当前页，读到立即返回；短暂黑屏没有输入。焦点改变后整帧丢弃。"""
    from modules.hotel.hotel_actions import stable,NAV_RESPONSE
    next_review=0.
    def read(frame):
        """返回当前帧页面及原图供同一次分派使用，不留跨页或跨进程画面。"""
        nonlocal next_review
        if j.pending_send:
            ctx.hotel_page_time=(weakref.ref(frame),ctx.focus_epoch,ctx.delivered,time.monotonic())
            if destination and loading_card(frame,destination):
                return None,frame
            if j.pending=='checkout':
                # F 后仍在虚焦退场。先查本帧结果短带，文字未出齐时不逐帧排查商店和阵容。
                # 保留定期通用判页以接住其他真实页面。这里只判页，结算另核原局、满房和按钮遮挡。
                from modules.hotel.hotel_defeat import result_header,RESULT_BOXES
                head=result_header(frame)
                if head and head[0]=='退房离店' and page_label(frame,'退出',RESULT_BOXES[-2]):
                    return Page('结算','退房离店'),frame
                if time.monotonic()<next_review:
                    return None
                next_review=time.monotonic()+NAV_RESPONSE
        page=read_page(ctx,frame)
        return (page,frame) if page else None
    seen_at=time.monotonic()
    # 事件选择后第一张图还是上一组菜单，整页识别用一秒才发现已经过时。
    # 买入后先淡入空底，按下收尾到这里已经用掉的时间也算入，只给本机刚发出的这笔留一小段。
    j=ctx.journal
    sent=j.pending_send
    # 脱困后实测载入原房约47秒。复用退房读盘观察，只有实际载入卡才延续等待。
    destination=('重归白银城' if j.pending in ('settle','lost') else '希尔伯特旅馆'
                 if j.pending in ('start','city_rejoin') or (j.pending or '').startswith(('unstick_','rematch_')) else None)
    if sent and (j.pending or '').startswith(('answer_','buy_')) and (
            getattr(ctx,'hotel_click_id',None)==(j.pending,sent['n'],ctx.delivered)):
        left=(.28 if j.pending.startswith('answer_') else .23)-(seen_at-getattr(ctx,'hotel_delivery_at',0.))
        if 0<left<=.28:
            ctx.wait(left)
    # 退出后第41秒仍见96%，约60秒才到城里。明确处于读盘时只观察进度，
    # 不到别页找按钮，不向原动作发补点。未知页仍沿原识别时限，累计不超过两分钟。
    until=min(ctx.end,seen_at+120.)
    loading=False
    while True:
        ctx.check()
        left=until-time.monotonic()
        insist(left>0,'旅馆读盘尚未结束，保留原动作')
        hit=stable(ctx,read,seconds=min(seconds,left),frames=1,transition=True)
        insist(hit,'当前页标志尚未读出，保留已发动作')
        page,frame=hit
        if page is not None:
            break
        if not loading:
            ctx.note('旅馆已退出结算页，正在加载白银城' if destination=='重归白银城' else '旅馆正在加载客房')
            loading=True
        ctx.wait(.35)
    if page.kind in REWARD_PAGES or page.kind in ('对白','空白关闭','实收','商店','结算'):
        # 取页耗时保留在明细里。运行窗口由 record_page 在页面变化时显示一次。
        from modules.recovery import run_trace
        run_trace.event(ctx,'流程',{'具体阶段':'旅馆取页 · '+page.kind,
                                  '实际耗时毫秒':round((time.monotonic()-seen_at)*1000)})
    return record_page(ctx,page,frame)


def record_page(ctx,page,frame):
    """普通取页与公共重定位都用这张真实后继结清空白关闭，不额外取图或补点。"""
    if page.kind not in ('空白关闭','实收','额外强化','中止','档位冲突'):
        if getattr(ctx,'hotel_blank_sent',None)==ctx.delivered:
            from modules.recovery import clicks
            if not clicks.confirm(ctx,frame=frame):
                clicks.failed(ctx,'receipt',frame=frame,can_repeat=False)
            ctx.hotel_blank_sent=None
        # 本帧漏读不能证明是新弹层。只由后续真实业务回执改变提示序号。
    if getattr(ctx,'hotel_last_mark',None)!=page:
        ctx.note('当前页 '+page.kind+' · '+page.anchor+(' · 第'+str(page.room)+'房' if page.room else ''))
        ctx.hotel_last_mark=page
    insist(page.kind!='中止','出现验证或未知弹窗')
    return page,frame

def settle_visible(ctx,page,frame,info=None):
    """当前已是厅内或层级时，只回读上次退出。结算数据在 checkout 中独立存在，不补发退出。"""
    from modules.hotel.hotel_actions import confirm
    j=ctx.journal
    from modules.hotel.hotel_lobby import theme_mark
    from modules.hotel.hotel_push import visible_theme
    from modules.hotel.hotel_checkout import result_visible
    # 已退出与战败回厅共用残留检查，不能借用透出的底层标题。
    if (not story_skip.clickable() or result_visible(frame)
            or page.kind=='层级' and visible_theme(frame)!=page.anchor[:-2]
            or page.kind=='大厅' and not theme_mark(frame)):
        return previous_page(ctx,page,frame)
    if j.pending=='settle':
        if page.kind=='层级':
            insist(page.anchor==active_goal(j).theme+'层级','本局退房后出现不同层级')
            # 首通自动显示下一档「配置阵容」，不能再用登记按钮决定上一局是否退出。
            # 已核 12/12、已发唯一退出，有同主题层级标题即结清。新档是否能进由新帧另判。
            target=page.anchor[:-2]+' · 已回层级'
        else:
            insist(page.kind=='大厅','退出已发，等待明确返回页')
            target='希尔伯特旅馆大厅'
        confirm(ctx,'settle',target+' · 已退出第'+str(j.rounds)+'局')
    if j.pending=='back_lobby' and page.kind=='大厅':
        confirm(ctx,'back_lobby','已返回旅馆大厅')

def detail_action(ctx,page,frame,info=None):
    """处理实际层级，直接从可登记页接手或在目标难度核对后打开队伍。旧局只交续订，不换档。"""
    from modules.hotel.hotel_tier import details,tier,inspect_team
    from modules.hotel.hotel_actions import confirm,stable
    j=ctx.journal
    insist(page.kind=='层级' and not j.active,'层级与本局进度冲突')
    data=info or details(frame)
    if not data:
        # 层级题头可比右栏和按钮先亮，只等新帧，读到续订仍原样保护旧局。
        return wait_missing(ctx,frame,'已见层级，待补读本档详情和右侧按钮')
    target=requested_goal(ctx)
    insist(page.anchor==target.theme+'层级' and data[4]==target.theme,'当前层级不是任务目标')
    if data[3] in ('续订客房','继续入住','继续探索'):
        # 游戏有旧档、本号没有足以恢复进度的本地登记。先核实旧档双键再交公共重开。
        from modules.hotel.hotel_routes import Goal
        from modules.hotel.dispatch import _end_incompatible
        if j.pending=='theme':
            confirm(ctx,'theme',target.theme)
        insist(not j.pending,'当前层级仍有未核操作')
        _end_incompatible(ctx,Goal(data[4],data[0]),at_detail=True)
        return
    insist(data[3] in ('登记入住','配置阵容','自选奖励'),'未核实当前档位和操作按钮')
    previous=j.prior
    key=previous['step'] if previous else ''
    if j.pending=='wish_open':
        return previous_page(ctx,page,frame)
    if not j.pending and key=='tier':
        if (data[0]==target.index and not getattr(ctx,'hotel_books_done',None)
                and (data[3]=='自选奖励' or getattr(ctx,'hotel_books',()) and target.selected(data))):
            from modules.hotel.hotel_tier import open_wish
            return open_wish(ctx,target)
        insist(target.selected(data) and previous['result']==target.label,
               '页面实际档位与指定档不一致')
        return inspect_team(ctx,visible=frame)
    if not j.pending and key in ('settle','lost','back_lobby','city_f','weekly_back','browse_back',''):
        j.record('观察','theme',target.theme,target=target.index)
        ctx.note('当前已在'+target.theme+'详情 · 直接采用页面档位信息')
    else:
        insist(j.pending in ('theme','tier') or not j.pending and key=='theme','本页不是原阵容的后继')
    if j.pending=='tier' and data[0]!=target.index:
        return previous_page(ctx,page,frame)
    if (data[0]<target.index and ctx.hotel_mode=='单局' and not j.continuing
            and j.pending in (None,'theme')):
        from modules.hotel.hotel_push import locked_target,return_lobby,read_requirement
        unlocked=locked_target(frame,target)
        if unlocked:
            # 锁图标的临按复核会取新图重查原页与整列，动画中锁已消失则撤销这次查看。
            if j.pending=='theme':
                confirm(ctx,'theme',target.theme)
            ctx.note(f'{target.name} 实见锁 · 当前开放至 {unlocked.rank} · 不重复找按钮或另开其他档')
            read_requirement(ctx,target,frame)
            return_lobby(ctx,target.theme)
            return '目标未解锁'
        if target.index>data[0]+1:
            from modules.hotel.hotel_push import hidden_after_lock
            previous_lock=hidden_after_lock(frame,target)
            if previous_lock:
                # 首次未见右侧目标，仅补取一张底栏，避免过渡帧未显示的情况。
                newer=ctx.diagnostic_frame()
                if hidden_after_lock(newer,target)!=previous_lock:
                    return wait_missing(ctx,newer,'层级底栏正在切换，更新目标档')
                if j.pending=='theme':
                    confirm(ctx,'theme',target.theme)
                ctx.note(f'{target.name} 未显示 · 最右实见 {previous_lock.rank} 锁，不推断隐藏档条件')
                return_lobby(ctx,target.theme)
                return '目标未显示'
    tier(ctx,visible=data,frame=frame)
    # 当前页就是目标层级。记录本次档位后直接查看原阵容，不回最外层再认同一页。
    # 切过档、需要先选书或出现新弹窗时仍按实际后继分派。
    if (target.selected(data) and not j.pending and not j.active and j.prior
            and j.prior['step']=='tier' and j.prior['result']==target.label
            and (not getattr(ctx,'hotel_books',()) or getattr(ctx,'hotel_books_done',None))):
        return inspect_team(ctx,visible=frame)


class Switched(RuntimeError):
    """局部观察时看到了另一个已知页面，交还分派。不能作为跳过身份或已发消费的理由。"""

def intercept(ctx,frame):
    """短时本地等待仍然没有目标时从同一帧检查插入页，发现新页就撤销当前查找。"""
    old=getattr(ctx,'hotel_dispatch',None)
    if not old or ctx.hotel_action or ctx._watch.held.active or ctx.focus_pending.is_set():
        return
    page=read_page(ctx,frame)
    if not page or (page.kind,page.room)==(old.kind,old.room):
        return page
    if page.kind=='中止':
        insist(False,'遇到验证或无法处理的弹窗')
    # 切换只结束本次局部等待，不使用过期帧执行下一步。任何实际输入都从主循环重新观察。
    ctx.log('页面插入 '+old.kind+' → '+page.kind+' · 不沿用旧目标')
    raise Switched('已出现其他页面')

def _card_pause(ctx,frame,interval):
    """免费卡过渡按相邻取帧间隔观察。已花在这张图的判读时间只算一次。"""
    arrived=page_arrival(ctx,frame)
    left=interval-(time.monotonic()-arrived)
    return ctx.wait(left) if left>0 else ctx.check()


def wait_missing(ctx,frame,reason):
    """本笔交易的同一缺项共用立即、1、2、3、4 秒补读，无论标题是否短暂闪烁。"""
    from modules.recovery import clicks,retrying
    j=ctx.journal
    key=(j.rounds,(j.pending_send or j.prior or {}).get('n'),ctx.focus_epoch)
    if getattr(ctx,'hotel_gap_key',None)!=key:
        ctx.hotel_gap_key=key
        ctx.hotel_gaps={}
    # 点击后首帧仍常是灰确认。仅在同一笔刚送达、已核实原页、
    # 尚无价格冲突的短动画内取新图，不把正常抬起当首错。逾时照常进公共纠错。
    if (j.pending_send and getattr(ctx,'hotel_click_id',None)==(j.pending,j.pending_send['n'],ctx.delivered)
            and 0<=delivery_age(ctx,frame)<1.6
            and (reason=='选卡后等待亮边和确认键' and j.pending.startswith(PREVIEWS)
                 and not j.pending.startswith(ACCEPTS) or
                 reason=='刷新已发，等新卡和实际券额，绝不重复刷新' and j.pending.startswith('offer_refresh_'))):
        ctx.check()
        return
    # 重塑确认后的冰片消散约三秒，标题和按钮会残留，不能重新提交。
    if (j.pending_send and j.pending and j.pending.startswith('reshape_')
            and reason in ('商店重塑已发，等原柜台或房间回读','重塑左右候选待核','已提交的免费重塑仍在原页')
            and (getattr(ctx,'hotel_delivery_scope',None) or ())[:2]==(j.pending,j.pending_send['n'])
            and 0<=delivery_age(ctx,frame)<3.2):
        return ctx.wait(.13)
    # 同一笔免费选卡确认后的渐隐与下一组渐显是一个过渡，不能将每帧残留的标题视为新故障。
    # 旧做法每次动画会先长耗时留图，再等一秒和两秒。窗口内只看后继，禁止再次输入。
    if (j.pending and j.pending.startswith(ACCEPTS) and j.pending_send and
            reason in ('免费卡确认已发，等待页面退出','免费选卡确认控件尚未定位',
                       '免费选卡确认键过渡中，重读灰底和亮底','免费选卡确认行内容或控件尚未核实',
                       '选卡后等待亮边和确认键','点击已发，未核实下一组免费卡')):
        now=time.monotonic()
        current=getattr(ctx,'hotel_fade',None)
        if not current or current[0]!=key:
            current=ctx.hotel_fade=(key,now)
        if now-current[1]<1.6:
            return _card_pause(ctx,frame,.09)
    n=ctx.hotel_gaps.get(reason,0)
    if not n:
        from modules.control import desktop
        clicks.failed(ctx,'read',frame=frame if frame is not None else desktop._NO_CAPTURE,pending=bool(j.pending))
        ctx.log('旅馆本步等待回读 · '+reason)
    if getattr(ctx,'hotel_read_issue',None)==key:
        n=max(n,getattr(ctx,'hotel_read_try',0))
    ctx.hotel_read_issue=key
    ctx.hotel_read_try=ctx.hotel_gaps[reason]=n+1
    insist(n<retrying.MAX_RETRIES and retrying.wait_retry(ctx,n+1,deadline=ctx.end,report=False),
           reason+'，补读已达上限，保留原进度')

def free_successor(j):
    """页面可插入，结账仅认可原局已发且有可能直接产生免费卡的动作。"""
    name=j.pending
    return bool(j.active and name and j.pending_send and j.pending_send['step']==name and j.origin(name)
                and not name.startswith('reshape_shop_') and
                name.startswith(GAIN_STEPS+('fight_','answer_','talk_','open_event')))

def offer_drawing(ctx,page,frame):
    """标题可能比卡面早到，也会比卡面晚退。只在短过渡内等首个可用画面。"""
    from modules.hotel.hotel_loot import disabled_center
    j=ctx.journal
    wait=j.pending or ''
    # 选中后确认走热路径，不为可操作的亮钮增加帧数。
    if wait.startswith(PREVIEWS) and not wait.startswith(ACCEPTS):
        return False
    token=(j.begin,(j.pending_send or j.prior or {}).get('n'),ctx.focus_epoch,page.kind)
    stamp=getattr(ctx,'hotel_drawing',None)
    now=time.monotonic()
    if not stamp or stamp[0]!=token:
        stamp=ctx.hotel_drawing=(token,now)
    age=now-stamp[1]
    # 同页送达后冰片消散约两秒；连选时，下一组三张一旦呈现直接交给原识别。
    same=(j.pending_send and wait.startswith(OFFERS[page.kind][1]) and
          getattr(ctx,'hotel_click_id',None)==(wait,j.pending_send['n'],ctx.delivered))
    elapsed=delivery_age(ctx,frame)
    # 礼宾卡之后也会直接进入纪念品。首帧只出现冰片和灰键，
    # 不应在题名都未显现时重读整套效果。两标题显现就退出过渡，不额外等满时限。
    from_card=bool(j.pending_send and wait.startswith(ACCEPTS) and
                   getattr(ctx,'hotel_click_id',None)==(wait,j.pending_send['n'],ctx.delivered))
    if age>=(3.1 if from_card and not same else 2.10) and not (same and 0<=elapsed<3.1):
        return False
    # 仅用较宽的三栏正文带判断是否仍为空画布。暗卡或亮键超过短动画期即交完整识别，
    # 此处不判断物品、不产生落点、不放宽已有的确认与防重条件。
    if disabled_center(frame):
        lit=0
        for x in (500,960,1420):
            l,t,r,b=position.expand((x-166,365,x+166,696))
            ink=cv2.inRange(frame[t:b:2,l:r:2],(148,148,148),(255,255,255))
            if cv2.countNonZero(ink)>36:
                lit+=1
        if lit>=2:
            # 冰片下已露出一列旧题名，另两张尚未落下。短动画中有两列即读常规内容，
            # 题名沿用同帧缓存。动画期限后照常分派，不增加用户选卡的识别门槛。
            from modules.hotel.hotel_loot import CENTERS
            from modules.hotel.hotel_rewards import COLUMNS
            cols=CENTERS if page.kind=='催化剂' else COLUMNS
            seen=0
            for col in cols:
                if layout.card_title(frame,('卡',page.kind,col)):
                    seen+=1
                    if seen==2:
                        return False
    if from_card:
        _card_pause(ctx,frame,.12)
    else:
        ctx.wait(.12)
    return True


def reward_once(ctx,page,frame):
    """按此帧的卡片类型、三列、亮边和确认键分流。前一个房间、任务或动作不参与选卡资格。"""
    from modules.hotel.hotel_actions import confirm
    from modules.hotel.hotel_loot import bonus,cards,loot,button_brightness,button_center,free_row
    from modules.hotel.hotel_rewards import rewards,choose_bless,reshape,next_group,confirm_cached,submit_visible
    from modules.hotel.hotel_relic import collect_relic
    j=ctx.journal
    kind=page.kind
    wait=j.pending or ''
    insist(j.active and not j.deferred_start and not ctx.claim_attempted,'选卡时未核实原局')
    if wait.startswith('offer_refresh_'):
        from modules.hotel.hotel_refresh import receive
        if receive(ctx,page,frame) is not True:
            return
        # 刷新回执已在这一张图核清本组和扣券，直接用这一帧三列排序。仍由原回执阻止二刷。
        wait=j.pending or ''
    if kind=='额外强化':
        return wait_missing(ctx,frame,'强化通知已关，等待后继') if wait.startswith('bonus_') else bonus(ctx)
    if kind=='重塑':
        # 续订先实见选门并核清旧尾单，随后才出现重塑。柜台来源还没关联到这笔旧单时，
        # 不让下层把它当作无购买来源的普通免费页，尤其不能开放另一行预选。
        seat=j.prior
        if not wait and seat and seat['step']=='city_rejoin' and seat['n']<j.seq:
            bill=j.history[seat['n']]
            if bill['state']=='旧单核券':
                from modules.hotel.hotel_counter import shop_source
                source=shop_source(j)
                if (not source or not source['step'].startswith('buy_')
                        or bill['step']!='oldbill_'+source['step'].split('_',2)[1]+'_'+str(source['n'])):
                    return wait_missing(ctx,frame,'迟到重塑未关联续订原购买号，保留原单不选卡')
        return reshape(ctx,frame)
    # 登记后直接显示免费催化剂，沙漏稍后才出现。登记不重按，不把选卡当战斗。
    starting=(kind=='催化剂' and j.start_sent() and not j.deferred() and not j.interposed
              and j.origin('start') is j.entry and j.pending_send['n']==j.begin+1)
    if wait and not (starting or free_successor(j) or wait.startswith(PREVIEWS) and j.pending_send):
        return wait_missing(ctx,frame,'免费选择没有原动作的回执，保留待核')
    # 只把当前画面交给对应的卡面解析器。上局有过哪种卡、从哪张页面过来均不能改变该映射。
    preview,accept=OFFERS[kind]
    if offer_drawing(ctx,page,frame):
        return
    def candidates(f,*,focus=None):
        """初选和恢复原预选时核实三列。只有同轮缓存可另行按原列复核，价签和弹窗始终排除。"""
        from modules.hotel.hotel_rewards import offer_cards
        return offer_cards(f,kind,focus)
    current=getattr(ctx,'hotel_choice',None)
    checked=False
    if wait.startswith(preview) and current and current[2]==wait and not wait.startswith(ACCEPTS):
        if button_brightness(frame)<91 and free_row(frame):
            # 明确灰键不进入亮键提交的定位循环。先给原动画时间，再在本帧核实整组与未选状态。
            from modules.hotel.hotel_actions import repair_navigation
            if repair_navigation(ctx,observed=frame) or frame is not ctx._frame:
                return
            return wait_missing(ctx,frame,'选卡后等待亮边和确认键')
        if button_brightness(frame)>=145:
            # 亮键一旦出现，等原卡选中凭据。不能因下一帧扫光变暗而重新选择。
            ctx.hotel_navigation=None
        if confirm_cached(ctx,kind,preview,accept,frame=frame):
            return
        checked=True
    # 三列免费卡预选无需认出灰色“确认”文字。只有提交时才找亮键和当前列选中态。
    if not free_row(frame):
        reason=('免费选卡确认控件尚未定位' if not button_center(frame) else
                '免费选卡确认键过渡中，重读灰底和亮底' if 91<=button_brightness(frame)<145 else
                '免费选卡确认行内容或控件尚未核实')
        return wait_missing(ctx,frame,reason)
    bright=button_brightness(frame)
    if bright>=145:
        # 亮确认键表示已有选择，按亮边和同列文字确认，绝不点另一张。内存失效时用本次原图和已发记录恢复。
        if wait.startswith(ACCEPTS):
            return wait_missing(ctx,frame,'免费卡确认已发，等待页面退出')
        if checked or not confirm_cached(ctx,kind,preview,accept,frame=frame):
            submit_visible(ctx,kind,preview,accept,frame,candidates)
        return
    if bright>=91 or (wait.startswith(PREVIEWS) and not wait.startswith(ACCEPTS)) or j.checked_selection():
        # 亮边或灰键过渡不再跑七秒的预定确认流程。整个画面交还下一帧判断。
        return wait_missing(ctx,frame,'选卡后等待亮边和确认键')
    ctx.hotel_offer_marks=None
    # 跨卡种时，实见下一页的双标题、免费行和三列即可确认上一笔。
    # 后续效果漏读只重读当前页，同类连选仍需 next_group 核实换组。
    if wait.startswith(ACCEPTS) and not wait.startswith(accept) and free_successor(j):
        from modules.hotel.hotel_rewards import COLUMNS
        from modules.hotel.hotel_loot import CENTERS,free_panel
        cols=CENTERS if kind=='催化剂' else COLUMNS
        if (frame is vision.current_frame(ctx) and free_panel(frame,kind) is not None
                and layout.card_grid(frame,kind,cols)
                and getattr(ctx,'hotel_click_id',None)==(wait,j.pending_send['n'],ctx.delivered)):
            confirm(ctx,wait,'实见免费'+kind+'选择')
            wait=''
    items=candidates(frame)
    from modules.hotel.hotel_rewards import same_group
    group=tuple((a.x,a.name) for a in items or ())
    if not items or len(items)!=3 or len({a.x for a in items})!=3 or not same_group(group,group):
        return wait_missing(ctx,frame,'当前免费三列尚未读齐')
    # 完整三列只用于本次决策。确认时按该帧已选列重新读取全部内容。
    # 有一笔已发时，用现页回读其结果。未发动作不排队，已发选卡的残帧不补点。
    if kind=='礼宾卡' and not any(a.description for a in items):
        # 三个名称比正文先亮，现有选项没有效果可评分。沿用本组的短过渡，不重复读本帧。
        stamp=getattr(ctx,'hotel_drawing',None)
        if stamp and stamp[0]==(j.begin,(j.pending_send or j.prior or {}).get('n'),ctx.focus_epoch,kind):
            if page_arrival(ctx,frame)-stamp[1]<2.10:
                return _card_pause(ctx,frame,.10) if wait.startswith(ACCEPTS) else ctx.wait(.10)
        return wait_missing(ctx,frame,'礼宾卡效果尚未显现')
    if wait:
        insist(starting or free_successor(j),
               '保留本局尚未查清的账目')
        if wait.startswith(accept) and not next_group(ctx,wait,kind,items,frame):
            if getattr(ctx,'hotel_group_logged',None)!=j.seq:
                ctx.log('核对连选新组 '+str([v.name if ctx.catalog.contains(kind,v.name) else '名称待核' for v in items]))
                ctx.hotel_group_logged=j.seq
            return wait_missing(ctx,frame,'点击已发，未核实下一组免费卡')
        if starting:
            from modules.hotel.hotel_routes import active_goal
            ctx.log('登记后首屏免费催化剂 · '+'、'.join(a.name for a in items))
            confirm(ctx,wait,active_goal(j).name+' · 已核实开局免费催化剂')
        else:
            group='、'.join(a.name for a in items)
            # 账本只写实见的页面，不由卡片反推已通关、发生过战斗或房号。
            confirm(ctx,wait,'实见免费'+kind+'选择 · '+group)
    if kind=='催化剂':
        return loot(ctx,items=items)
    if kind=='礼宾卡':
        return choose_bless(ctx,items=items)
    return collect_relic(ctx,once=True,items=items)

def shop_once(ctx,frame=None):
    """只在实读柜台上恢复同房账，优先核实已发购买。独立的实收标题交给空白提示分派。"""
    from modules.hotel.hotel_counter import next_order,depart,shop_source
    from modules.hotel.hotel_trip import supply_room
    j=ctx.journal
    late=j.late_shop()
    key=j.pending or (late or shop_source(j)).get('step','')
    index=shop_index(key)
    insist(supply_room(j,index),'没有同一房的补给入口')
    if late:
        from modules.hotel.hotel_counter import shell,unsettled
        # 刚刚判为原房，实际货架在下一轮才出现，原始开店号仍是唯一来源。
        from modules.hotel.hotel_recheck import opening_scope
        insist(opening_scope(ctx,late,index) and ctx.hotel_window_ok()
               and ctx.hotel_dispatch_epoch==ctx.focus_epoch and frame is ctx.hotel_last_frame
               and not j.in_room(index,'shopdone') and not unsettled(j,index),
               '柜台后继与原开店单不符，保留现场')
        if not shell(frame):
            return wait_missing(ctx,frame,'柜台正在出现，等待货架与本房招待券')
        j.record('柜台后继',key,str(late['n']))
        ctx.note(f'第{index}房柜台已出现，接回原开店结果，不再按 F')
    if key.startswith('shopdone_'):
        from modules.hotel.hotel_recheck import close
        insist(key==j.pending,'已结清原柜台，不能借上次离店动作再次关闭')
        return close(ctx,'商店')
    info=next_order(ctx,once=True,visible=frame)
    if info:
        return depart(ctx,index,info)

def gain_matches(j,index,*,at=None):
    """只追溯本段的已发事件或进战。续订核预选不会改变来源房，过门后不借前一房。"""
    from modules.hotel.hotel_event import event_stage
    from modules.hotel.hotel_checkout import battle_room
    stage=event_stage(j)
    if stage:
        return stage[0]==index and (at is None or at[2:]==stage)
    for pos in range(j.seq-1,j.begin-1,-1):
        row=j.history[pos]
        if row['state'] not in ('确认','观察'):
            continue
        key=row['step']
        battle=battle_room(row)
        if battle:
            return battle==index
        if key.startswith('fight_') and key[6:].isdecimal() and j.origin(key):
            # 沙漏或事件之后直接出现卡面，只约束退场房号，不增记进战或胜利。
            return int(key[6:])==index
        if key=='start' and row['result'].endswith(' · 已核实开局免费催化剂'):
            return index==1
        if key=='city_rejoin' and row['result'].startswith(('续订已见原三列与唯一选中 · ','续订已见原三列且选择重置 · ')):
            continue
        if key.startswith(('walk_','side_','back_','city_rejoin','supply_entry_')):
            break
    return True


def finish_gain(ctx,page,frame,*,numbers=True):
    """同帧排除插入页、核原任务与来源房，不从单步入口寻路或进店。"""
    from modules.hotel.hotel_actions import confirm
    from modules.hotel.hotel_event import gain_exit
    j=ctx.journal
    wait=j.pending or ''
    insist(page.kind=='门' and not wait.startswith('reshape_shop_') and (not wait or wait.startswith(GAIN_STEPS)),
           '选门前有其他未结动作')
    state=gain_exit(j,frame,event=wait.startswith('event_end_'),numbers=numbers)
    if not state or state[0]!=page.room:
        return wait_missing(ctx,frame,'增益后完整选门指引或本房号仍待核')
    if wait:
        confirm(ctx,wait,'免费增益后第'+str(page.room)+'房选门 '+str(state[1:]))
        ctx.hotel_life=None
    return state

def room_step(ctx,page,frame):
    """场内分派先采用当前可见的房号和目标，账本只限制未确认过门、免费选卡、补给和已发交互。"""
    from modules.hotel.hotel_trip import go_door,supply_room
    from modules.hotel import hotel_doors as doors
    from modules.hotel.hotel_actions import confirm
    from modules.hotel import hotel_battle as battle
    j=ctx.journal
    kind,idx=page.kind,page.room
    wait=j.pending or ''
    if wait.startswith(('walk_','back_','side_')):
        _,number,label=wait.split('_',2)
        if label=='住宿激励':
            from modules.hotel.hotel_reward_route import read_move
            if kind not in ('退房','门') or int(number)!=idx:
                return wait_missing(ctx,frame,'查看激励后只核原房与当前任务，不重新移动')
            return read_move(ctx,frame,idx)
        if label=='退房离店':
            # 末房结算指引与普通「选择一扇门」互斥，交给原退房分支恢复，绝不误认另一扇门。
            from modules.hotel.hotel_exit_route import follow_exit
            insist(kind=='退房' and int(number)==idx,'退房移动后须回读同一末房')
            if not follow_exit(ctx,visible=frame):
                from modules.hotel.hotel_checkout import leave,prompt
                fresh=ctx.hotel_last_frame
                if prompt(fresh):
                    return leave(ctx,visible=fresh)
                return wait_missing(ctx,fresh,'退房行走已核，补读眼前交互行')
            return
        if label in ('商店服务','恢复生命值','离开服务'):
            insist(kind=='门' and int(number)==idx and supply_room(j,idx),'服务移动后仍需核实同房')
        return doors.after_walk(ctx,int(number))
    if (kind in ('门','事件','进场','沙漏','退房') and
            wait in ('pause_'+str(idx),'save_pause_'+str(idx),'result_pause_'+str(idx))):
        # Esc 已交系统、但仍见原房时，先交给同一笔导航纠错。真实暂停由 unstick 处理。
        from modules.hotel.hotel_city import check_pause_request
        return check_pause_request(ctx,page,frame)
    if wait.startswith('unstick_') and kind in ('门','事件','进场','沙漏','退房'):
        from modules.hotel.hotel_city import resumed_door
        return resumed_door(ctx,frame,idx)
    if wait=='bag_close':
        from modules.hotel.hotel_inventory import close_bag
        return close_bag(ctx)
    if wait.startswith('pace_'):
        from modules.hotel.hotel_shop import pace
        return pace(ctx)
    if wait.startswith('fruit_'):
        from modules.hotel.hotel_shop import fruit
        return fruit(ctx)
    if kind=='门' and j.received_close():
        # 已从柜台回房或续订后中断，按真实原档目标和金额核清。未核清前不触发 F 购买。
        from modules.hotel.hotel_city import original,known_room
        from modules.hotel.hotel_actions import stable
        from modules.hotel.hotel_room import location,exit_status
        from modules.hotel.hotel_counter import settle_room_balance
        target=original(j)
        total=known_room(j,*target)
        expected=str(j.received_close()[1])
        mismatch=False
        def read_cash(f):
            """只接受当前同主题、难度、房号、任务和实有券数。"""
            nonlocal mismatch
            from modules.hotel.hotel_counter import counter_overlay,header
            if counter_overlay(f) or header(f) is not None:
                return None
            at=location(f)
            if not (at and at[:3]==target and (total is None or at[3]==total)
                    and at[2]==idx and exit_status(f,numbers=False)):
                return None
            from modules.hotel.hotel_room import field_wallet
            amount=field_wallet(f)
            if amount is not None:
                if amount==expected:
                    return amount
                if not mismatch:
                    from modules.recovery import clicks
                    clicks.failed(ctx,'receipt',frame=f,pending=True,can_repeat=False)
                    ctx.log('补给房实收与当前余券不符 · 仅回读原单')
                    mismatch=True
            return None
        cash=stable(ctx,read_cash,seconds=2,first=read_cash(frame))
        if cash is None:
            insist(False,'本房实收已见，余券补读仍未核实，保留原单')
        return settle_room_balance(ctx,idx,cash)
    if wait.startswith('shopdone_'):
        from modules.hotel.hotel_counter import depart
        return depart(ctx,idx,visible=frame)
    if wait.startswith('zone_'):
        if wait!='zone_'+str(idx) or kind not in ('进场','沙漏'):
            return wait_missing(ctx,frame,'靠近开战区后只回读本房战斗提示')
        confirm(ctx,wait,'进场后第'+str(idx)+'房 · '+page.anchor)
        return
    if wait.startswith(('hourglass_','recover_glass_')):
        from modules.hotel.hotel_targets import approach_hourglass
        return approach_hourglass(ctx)
    if kind=='门' and wait.startswith(('open_event','talk_','answer_','event_end_')):
        # 事件可能直接结束、给一层空白提示，或跳过末句回选门。只读本次 F 所在房的真实出口，
        # 不等某个固定对白节点，不用后继选卡代替消费或把旁房的选门记到本次事件。
        from modules.hotel.hotel_event import gain_exit
        status=gain_exit(j,frame,event=True,numbers=False)
        if not status or status[0]!=idx or not j.pending_send:
            return wait_missing(ctx,frame,'事件结束后原房号、选门指引或送达号待核')
        confirm(ctx,wait,'事件结束实读第'+str(idx)+'房选门')
        ctx.hotel_menu_choice=ctx.hotel_pulse=None
        return
    if wait=='event_step' and kind=='事件':
        from modules.hotel.hotel_event import event_room,stage_id
        origin=j.origin(wait)
        place=event_room(frame)
        insist(origin and place and stage_id(place)==origin['result'],'事件目标变动，留待当前页核对')
        return confirm(ctx,wait,'随机事件目标仍在 · '+stage_id(place))
    if wait=='bag_open' and kind=='门':
        from modules.hotel.hotel_inventory import field_after_b
        return field_after_b(ctx,frame)
    if wait.startswith('fight_'):
        # 实际进战已在上层交战斗器。这里仅在同房沙漏仍显示原 F 时检查一次再定位资格。
        from modules.hotel.hotel_recheck import hourglass
        return hourglass(ctx,page,frame)
    if wait.startswith(('open_event','shop_open_')) and kind in ('事件','门'):
        from modules.hotel.hotel_recheck import field
        return field(ctx,page,frame)
    if wait.startswith(('open_event','shop_open_','bag_open','checkout')):
        # 已发但仍在退场动画。只把时间交还给看护，下次从新画面重新分流。
        return previous_page(ctx,page,frame)
    if kind=='事件' and wait.startswith(('event_end_','talk_','answer_')):
        # 原事件任务行可能在对白切段时短暂重现。已发不重开、不重选，等真实后继。
        return wait_missing(ctx,frame,'事件动作已发，等对白、选项、选门、实战或免费奖励')
    if kind!='门' and wait.startswith(GAIN_STEPS):
        # 任何清楚的场内任务都能接回已结束的免费页，绝不规定选完一定出现选门或沙漏。
        from modules.hotel.hotel_room import location
        from modules.hotel.hotel_event import gain_location
        at=location(frame)
        if (not at or at[2]!=idx or offer_overlay(frame)
                or not gain_location(j,at,event=wait.startswith('event_end_'))):
            return wait_missing(ctx,frame,'免费页退场后主题、档位或本房号待核')
        confirm(ctx,wait,'免费页已退场 · 实读第'+str(idx)+'房'+kind)
        ctx.hotel_life=None
        # 原单已经推进。新任务必须从新帧重新分派，不能沿用卡面刚退场时的 F 或门牌。
        return
    if not wait and getattr(ctx,'hotel_scan_wait',None):
        from modules.hotel.hotel_city import resume_scan
        if resume_scan(ctx,page,frame):
            return
    if kind in ('进场','沙漏') and not wait:
        # 同房新一场可能直接进入实战，不能把战后滞留的旧沙漏当成未开战。
        from modules.hotel.hotel_actions import fight_available
        if not fight_available(j,idx):
            from modules.recovery import incidents
            from modules.hotel.hotel_city import missing_result,pause_wall
            key=(j.begin,idx,len(j.issued('fight_'+str(idx))))
            if getattr(ctx,'hotel_result_hold',None)!=key:
                ctx.hotel_result_hold=key
                ctx.hotel_result_since=time.monotonic()
                ctx.note(f'第{idx}房 · 已进入过战斗，等原房奖励或出口，不再追空标')
            if time.monotonic()-ctx.hotel_result_since<1.2:
                return ctx.wait(.12)
            if missing_result(j,idx):
                incidents.signal(ctx,'same_page',frame=frame,target_valid=False)
                if pause_wall(ctx,idx,after_fight=True):
                    return
            return wait_missing(ctx,frame,'本房已战，仍在等候结算、下一页或可恢复的原进度')
    if kind=='进场':
        if wait:
            return previous_page(ctx,page,frame)
        from modules.hotel.hotel_targets import enter_zone
        return enter_zone(ctx,idx,frame)
    if kind=='沙漏':
        if wait=='start' and idx!=1:
            return wait_missing(ctx,frame,'登记后仍未核实同档首房，不开战')
        if idx==1 and not j.issued('fight_1'):
            return battle.open_fight(ctx)
        insist(not wait,'当前沙漏另有已发动作')
        return battle.boss_fight(ctx,visible=frame)
    if kind=='退房':
        from modules.hotel.hotel_exit_route import follow_exit
        from modules.hotel.hotel_checkout import leave,prompt,registered_exit
        insist(not wait,'退房前有未核动作')
        place=registered_exit(ctx,frame)
        if not place:
            return wait_missing(ctx,frame,'末房主题、难度或总房数与原登记待核')
        # 站在退房门口也能看到独立礼物。先按本帧实物决定是否只读观察。
        from modules.hotel.hotel_reward_route import approach
        if approach(ctx,frame,place):
            return
        if not prompt(frame):
            if follow_exit(ctx,visible=frame):
                return
            frame=ctx.hotel_last_frame
            if not prompt(frame):
                return wait_missing(ctx,frame,'已见交互，原地补读退房行')
        return leave(ctx,visible=frame)
    if kind=='事件':
        from modules.hotel.hotel_event import open_event,event_attempt
        insist(not wait,'已在事件处理中')
        if (doors.door_arrival(j.prior,doors.EVENTS)==idx and j.prior['result'].endswith('仍在选门')):
            # 原门先确认同房，随后才传送。只凭实读新房与事件任务补记来路，不再按旧墙寻门。
            j.record('观察','event_entry_'+str(idx),'关联过门 '+str(j.prior['n']))
            doors.log_passage(ctx,idx-1,'延迟见事件房')
            from modules.hotel.hotel_room import location,remember_room
            remember_room(location(frame))
        from modules.hotel.hotel_city import pause_wall
        attempts=event_attempt(j,idx)
        if attempts is None:
            return wait_missing(ctx,frame,'原房事件已开启，补读对白或当前后继，不再寻路')
        if attempts>=2:
            # 第二次实见原地时不再按同一个键。只在游戏内脱困或保留进度重进后再定位。
            if pause_wall(ctx,idx,event=True,visible=frame):
                return
            return wait_missing(ctx,frame,'已经补过开启键，等待本房恢复')
        if vars(ctx).pop('hotel_request_unstick',False) or getattr(ctx,'hotel_event_fix',None)==(j.begin,idx):
            ctx.hotel_event_fix=None
            if pause_wall(ctx,idx,event=True):
                return
        return open_event(ctx,frame)
    insist(kind=='门','场内页面未识别')
    if (not wait and doors.door_arrival(j.prior,doors.SERVICES)==idx and
            j.prior['result'].endswith('仍在选门')):
        # 补给门也可能在同房回读之后才完成传送，必须先办理本房服务，不能见下一扇门就走。
        from modules.hotel.hotel_room import location,exit_status,remember_room
        expected=location(frame)
        if not expected or expected[2]!=idx or not exit_status(frame,numbers=False):
            return wait_missing(ctx,frame,'迟到补给房仍需当前房号和完整选门任务')
        j.record('观察','supply_entry_'+str(idx),'关联过门 '+str(j.prior['n']))
        remember_room(expected)
        doors.log_passage(ctx,idx-1,'延迟见补给房')
    if wait.startswith(GAIN_STEPS):
        # 仅普通免费三选一的本次确认可接着分流。先绑定尚未结清的点击，防止借用上一次完成标志。
        sent=j.pending_send
        click=vars(ctx).get('_last_click')
        local=(wait.startswith(ACCEPTS) and sent and click and not click.finished and not click.requested
               and getattr(ctx,'hotel_click_id',None)==(wait,sent['n'],ctx.delivered))
        state=finish_gain(ctx,page,frame,numbers=False)
        # gain_exit 已查本房、完整选门指引和插入页。同图只用于分派，实际输入仍另取临按帧。
        if not (state and local and click.finished and click is vars(ctx).get('_last_click')
                and click.game is ctx.game and click.epoch==ctx.focus_epoch and click.before+1==ctx.delivered
                and not j.pending and not j.pending_send and not j.interposed and not j.deferred()
                and j.receipt(wait) is j.last and ctx.hotel_window_ok() and vision.current_frame(ctx) is frame):
            return
    insist(not j.pending,'本房仍有未核实动作')
    from modules.hotel.hotel_reward_route import en_route
    if en_route(ctx,frame,idx):
        return
    from modules.hotel.hotel_inventory import check_before_door
    service=supply_room(j,idx) and getattr(ctx,'hotel_supplied',None)!=(j.rounds,idx)
    if check_before_door(ctx,frame,idx,shopping=service and not j.shop_finished(idx)):
        return
    if service:
        from modules.hotel.hotel_shop import visit
        return visit(ctx,idx,once=True)
    # 同房实走绕障仍未通过，查验原生脱困条件，不把认不出门当作战败。
    from modules.hotel.hotel_city import blocked_door,pause_wall
    if blocked_door(j,idx,ctx) and pause_wall(ctx,idx):
        return
    return go_door(ctx,idx)

def previous_page(ctx,page,frame):
    """已发导航或登记仍显示原页。短动画马上重判，超出原导航宽限才报缺项，绝不重发登记。"""
    from modules.hotel.hotel_actions import repair_navigation
    from modules.recovery import clicks,retrying
    j=ctx.journal
    sent=j.pending_send
    insist(sent and sent['step']==j.pending,'原页等待缺少实际送达号')
    age=delivery_age(ctx,frame)
    if age<1.6:
        elapsed=time.monotonic()-getattr(ctx,'hotel_delivery_at',0.)
        if elapsed>=1.6:
            ctx.log(f'旅馆 {j.pending} · 原页取图距送达 {age:.2f} 秒，判读完成已 {elapsed:.2f} 秒，直接取后继')
        left=.12-(elapsed-age)
        return ctx.wait(left) if left>0 else ctx.check()
    key=(sent['n'],ctx.focus_epoch)
    if getattr(ctx,'hotel_transition',None)!=key:
        ctx.hotel_transition=key
        ctx.hotel_transition_reads=0
        clicks.failed(ctx,'same_page',frame=frame)
        ctx.log('旅馆 '+j.pending+' 已发，仍见'+getattr(page,'kind','原页')+' · 查实际后继')
    if repair_navigation(ctx):
        ctx.hotel_delivery_at=time.monotonic()
        return
    # 公共层只为已证明未生效的可逆页签补一次。查验预算用完，仍保留原加载与无进展时限。
    if ctx.hotel_transition_reads<retrying.MAX_RETRIES:
        ctx.hotel_transition_reads+=1
        insist(retrying.wait_retry(ctx,ctx.hotel_transition_reads,deadline=ctx.end,report=False),
               '原动作仍在等待切页，保留实际发出记录')
    else:
        ctx.wait(.20)


def dispatch(ctx,page,frame,*,opening):
    """对本帧已经确定的页面分派一次。opening 只限定是否能开始一局，不影响页面识别。"""
    from modules.hotel import hotel_checkout as checkout
    from modules.hotel import hotel_lobby as lobby
    j=ctx.journal
    kind=page.kind
    if kind=='档位冲突':
        return wait_missing(ctx,frame,page.anchor)
    checked=j.checked_selection()
    if checked and kind not in ('空白关闭','实收'):
        required=next((label for label,(pre,_) in OFFERS.items() if checked['step'].startswith(pre)),None)
        if required!=kind:
            return wait_missing(ctx,frame,'原预选已经核亮，仅等待同页确认，不改选或跳房')
    wait=j.pending or ''
    prev=j.prior
    last=prev['step'] if prev else ''
    if wait.startswith('rematch_') and kind!='战斗':
        from modules.hotel.hotel_defeat import after_rematch
        return after_rematch(ctx,page,frame)
    # 批续订后见重塑，随后直接落在原房。核对原购买、重塑和当前余额，不假定一定返回柜台。
    if wait.startswith('reshape_shop_'):
        if kind=='门':
            from modules.hotel.hotel_counter import reshape_room
            return reshape_room(ctx,page.room)
        insist(kind in ('商店','空白关闭','实收','重塑'),'商店重塑需返回原柜台核实余额')
        if kind=='重塑':
            return wait_missing(ctx,frame,'商店重塑已发，等原柜台或房间回读')
    # 实收弹层可在任意一帧让位给重塑页，重塑处理器直接用卡名和该页余额核原单。
    # 其它选项先按当前页读取，仍由对应动作的落点和费用凭据限制下发。
    # 切到大厅或可登记层级即为退出去向。回读原交易只限这两页，不用上一个动作预测返回哪页。
    if kind in ('层级','大厅'):
        if wait in ('settle','back_lobby'):
            if wait=='back_lobby' and kind!='大厅':
                return previous_page(ctx,page,frame)
            settle_visible(ctx,page,frame)
            if j.pending:
                return
            # 当前帧已经明确是层级或大厅，不为同一笔退出再拍一帧、再分派一次。
            last=j.prior['step']
            wait=''
        if last=='defeat' or wait=='lost':
            from modules.hotel.hotel_defeat import finish
            return finish(ctx)
        insist(not j.active,'已见厅内页面但原局有未核进度，禁止覆盖')
        if not opening:
            insist(not wait and last in ('settle','lost','back_lobby'),'不在刚完成的本局返回阶段')
            if kind=='大厅':
                lobby.progress(ctx,arrived=True,frame=frame)
                return '结束'
            # 只有自动推关会沿已经退回的同主题继续看下一档。固定局、周常、失败仍回大厅核周进度。
            if last=='settle' and getattr(ctx,'hotel_pushing',False):
                goal=active_goal(j)
                insist(goal and page.anchor==goal.theme+'层级' and j.prior['state']=='确认',
                       '退出后不是原主题层级')
                ctx.hotel_detail_round=(j.rounds,j.seq,goal.theme)
                return '层级已回'
            return checkout.back_lobby(ctx,visible=True)
        if kind=='层级':
            if wait=='team':
                return previous_page(ctx,page,frame)
            return detail_action(ctx,page,frame)
        if wait=='theme':
            return previous_page(ctx,page,frame)
        insist(not wait and (last in ('','settle','lost','back_lobby','city_f','weekly_back','browse_back',
                                        'weekly_close','lobby_exit') or
                             last.startswith('retire_') and prev['result'].startswith('旧档已终止 · ')),
               '有未核实的准备动作')
        from modules.hotel.hotel_flow import theme
        return theme(ctx,once=True)
    if kind in ('阵容','预览'):
        from modules.hotel.hotel_party import fill_or_preview,scroll,pane,start,awaiting_top,end_visible
        if wait=='start':
            # 登记刚发出时旧预览可能仍在，无需再发。见到首房，下一次按首房任务分派。
            return previous_page(ctx,page,frame)
        insist(opening and not j.active,'已有原局，不能改队')
        if kind=='阵容':
            if wait=='partners':
                return previous_page(ctx,page,frame)
            return fill_or_preview(ctx,frame)
        if wait=='join_lead_back':
            return previous_page(ctx,page,frame)
        pos=pane(frame)
        if not pos:
            return wait_missing(ctx,frame,'预览页对应滚动条尚未读清')
        proof={}
        if (wait=='partners' or wait.startswith('view_') or awaiting_top(j)
                or not end_visible(frame,ctx.catalog,proof=proof)):
            return scroll(ctx,frame)
        return start(ctx,visible=frame,proof=proof)
    insist(j.active,'厅外页面没有当前局的已核登记')
    if kind=='位置重置':
        # 本帧仍显示“位置重置中”就只看倒数，不把它当成暂停原页。外层无进展计时继续有效。
        if wait.startswith('unstick_'):
            return ctx.wait(.15)
        return wait_missing(ctx,frame,'位置重置仍在，待原房任务和进度恢复')
    if kind=='战斗暂停':
        from modules.hotel.hotel_pause import resume,observe as observe_pause
        # 只有本单已确认进入的同一战斗才能处理系统暂停，不能把本人停手当成继续请求。
        observe_pause(ctx,frame)
        return resume(ctx)
    if kind=='暂停':
        from modules.hotel.hotel_city import unstick
        return unstick(ctx,frame)
    if kind=='空白关闭':
        return dismiss_blank(ctx,frame)
    if kind=='实收':
        # 标题先于提示淡入时不碰中间卡片，下一帧可以插入任何一页。
        # 免费纪念品赠卡与商店到货都先弹出空卡背。只给同一笔通知的首张标题一帧展开时间，
        # 非预期遮挡、名称冲突和持续没有实物仍走原有纠错，当前动作不重发。
        opening=(j.rounds,(j.pending_send or j.prior or {}).get('n'),ctx.focus_epoch,page.anchor)
        if opening_notice(ctx,frame) or getattr(ctx,'hotel_opening_label',None)!=opening:
            ctx.hotel_opening_label=opening
            return ctx.wait(.08)
        return wait_missing(ctx,frame,'实收页的空白关闭文字尚未读齐')
    if kind=='配装' and wait=='bag_close':
        from modules.hotel.hotel_recheck import close
        return close(ctx,kind)
    if kind=='商店':
        return shop_once(ctx,frame)
    if kind=='配装':
        from modules.hotel.hotel_inventory import arrange
        return arrange(ctx)
    if kind=='选门指针':
        # 交易待核时 recover_pointer 不会移动鼠标。直接走公共补读，保留未确认的点击与原帧，
        # 避免对同一画面同时上报移动失败和读取失败。正常行走与免费选卡仍能恢复指针。
        if wait.startswith(SHOP_STEPS):
            return wait_missing(ctx,frame,'柜台交互已发，等商店后继或原房恢复')
        from modules.hotel.hotel_doors import recover_pointer
        # 失焦、按键占用或指针在游戏内时不操作。等下一帧恢复锁鼠后才允许寻路。
        from modules.recovery import incidents
        incidents.signal(ctx,'motion',frame=frame,pending=bool(wait))
        if not recover_pointer(ctx):
            return wait_missing(ctx,frame,'原房选门指针或锁鼠未恢复')
        return
    if kind=='战斗':
        from modules.hotel.hotel_room import conflicts
        from modules.hotel.hotel_doors import FIGHTS,door_arrival
        from modules.hotel.hotel_checkout import battle_room,restored_candidate
        expected=None
        if wait.startswith('unstick_') and wait[8:].isdecimal():
            from modules.hotel.hotel_city import battle_here
            from modules.hotel.hotel_actions import confirm as finish_reset
            expected=int(wait[8:])
            if battle_here(frame,page) and not conflicts(frame,expected):
                finish_reset(ctx,wait,'脱困后进入战斗 · 第'+str(expected)+'房')
            else:
                return wait_missing(ctx,frame,'脱困后战斗目标尚未出现')
        elif wait.startswith(('walk_','side_','back_')):
            _,source,label=wait.split('_',2)
            if label in FIGHTS:
                expected=int(source)+1
        elif wait.startswith(('fight_','zone_','rematch_')):
            expected=int(wait.split('_')[1])
        elif not wait and prev:
            expected=battle_room(prev) or door_arrival(prev,FIGHTS) or restored_candidate(prev)
        if not expected or conflicts(frame,expected):
            return wait_missing(ctx,frame,'战斗标志与原房进战凭据待核')
        from modules.hotel.hotel_battle import combat
        return combat(ctx)
    if kind=='中止结算':
        from modules.hotel.hotel_defeat import closing
        return closing(ctx,frame)
    if kind=='失败结算':
        from modules.hotel.hotel_defeat import score
        return score(ctx)
    if kind=='失败':
        from modules.hotel.hotel_defeat import finish
        return finish(ctx)
    if kind=='结算':
        if wait=='settle':
            return previous_page(ctx,page,frame)
        insist(wait=='checkout' or not wait and last=='checkout','未确认本局退房，禁止操作')
        return checkout.settle(ctx,once=True,visible=frame)
    if kind in ('门','沙漏','进场','事件','退房'):
        return room_step(ctx,page,frame)
    if kind in REWARD_PAGES:
        return reward_once(ctx,page,frame)
    if kind=='对白':
        # 事件战斗按钮已提交，菜单还在淡出。不能把上一帧选项再点一次，也不据此确认开战。
        if wait.startswith('fight_'):
            from modules.hotel.hotel_event import event_stage
            stage=event_stage(j)
            if stage and page.room in (0,stage[0]) and wait=='fight_'+str(stage[0]):
                return previous_page(ctx,page,frame)
        # 必须是当前房的事件入口或刚确认过的事件，不把新对白当成重新开启许可。
        insist((wait or last).startswith(('open_event','answer_','talk_','event_end_')),'非本局旅馆对白')
        from modules.hotel.hotel_dialog import resolve_event
        return resolve_event(ctx,once=True,visible=frame)
    insist(False,'未登记的页面类型，不发输入')

def relocate_step(ctx):
    """超时或补读用尽后由公共纠错换一次现场依据，不清理账本，不重新登记或重发。"""
    from modules.hotel.hotel_trip import can_relocate
    from modules.recovery import retrying
    j=ctx.journal
    if not can_relocate(ctx):
        return None
    step=j.pending or (j.prior or {}).get('step','')
    scope=((j.entry or {}).get('n'),j.rounds,(j.pending_send or j.prior or {}).get('n'),step)
    def actual(f):
        # 先从实际页面识别后继，不被原来期望的下一步锁住。已打开事件不需要进度角标。
        if j.active and step.startswith(('open_event','talk_','answer_','event_end_')):
            from modules.hotel.hotel_event import event_stage
            from modules.hotel.hotel_dialog import dialogue_visible,pulse_state,measured_dialogue
            stage=event_stage(j)
            if stage:
                from modules.hotel.hotel_room import bind_event
                bind_event(j,stage)
            if stage and not offer_overlay(f) and (dialogue_visible(f) or
                    (pulse_state(f)=='对白' and measured_dialogue(f))):
                return Page('对白','实见事件正文或选项',stage[0])
        visible=identify(f,read_dialogue=False,read_pointer=j.pending not in ('checkout','settle'))
        if visible and visible.kind not in ('中止','档位冲突'):
            return visible
        return None
    result=retrying.relocate(ctx,'旅馆',scope,actual)
    if result:
        page,frame,epoch=result
        # 切换证据一次，沿用首错与动作序号。下一轮直接分流实见页面，不再重复抓图。
        ctx.note('旅馆纠错 · 接续实见'+page.kind+'，保留本局和动作回执')
        if page.kind=='对白':
            ctx.hotel_line_relocated=frame
        ctx.hotel_gap_key=ctx.hotel_read_issue=None
        return result


def drive(ctx,*,allow_new,stop_at_door=False,rewards_only=False):
    """运行到一局真实回厅。每次决策都从新图开始，状态变化优先。截止、次数和原账户看护彼此独立。"""
    from modules.hotel.hotel_trip import retry_stage
    from modules.hotel import hotel_incentive
    from modules.hotel.hotel_decision import source
    from modules.hotel.hotel_tier import requested
    from modules.hotel.hotel_doors import recover_pointer
    source()
    j=ctx.journal
    insist(not rewards_only or (stop_at_door and not allow_new and j.active),'单独奖励只限原局并停在门前')
    previous=j.prior
    key=j.pending or (previous or {}).get('step','')
    # 本次只授权新开一局或接回已经在做的一局。记录只约束动作权限，页面判定没有账本参数。
    ongoing=not j.active and (key in ('theme','tier','team','partners') or key.startswith(('join_','view_')))
    if allow_new:
        insist(not j.active and not j.pending and not ongoing,'本次仍有原局，不新登记')
    else:
        insist(j.active or ongoing or key in ('settle','lost','back_lobby'),'无可恢复的本局')
    if ongoing:
        ctx.hotel_target=requested(ctx)
    opening=bool(allow_new or ongoing)
    expected=j.rounds+int(opening)
    started=time.monotonic()
    repairs=0
    repairing_since=None
    previous_token=None
    fight_count=0
    dialogue_count=0
    idle_since=started-ctx.focus_waited
    # 只根据当前步骤是否推进和本轮真实时限纠错，房间之间不累计动作上限。
    observed=set()
    located=None
    while True:
        ctx.check()
        epoch=ctx.focus_epoch
        ctx.hotel_dispatch=None
        try:
            if getattr(ctx,'hotel_save_return',None):
                from modules.hotel.hotel_city import restore_preserved
                insist(j.active and j.rounds==expected and not rewards_only,'脱困限本局原房')
                located=None
                restore_preserved(ctx)
                idle_since=time.monotonic()-ctx.focus_waited
                continue
            if j.active and ((j.pending or '').startswith('incentive_') or hotel_incentive.close_due(ctx)):
                # 只沿原房的已发送凭据继续。领取待核只进结果页，不能重按。
                located=None
                hotel_incentive.handle(ctx)
                continue
            # 载入时可以暂时黑屏，但识别函数始终接受全部已知页面，不能只等预设后继。
            if not j.active and opening and (j.pending or '').startswith('wish_'):
                from modules.hotel.hotel_wish import configure
                located=None
                goal=requested_goal(ctx)
                configure(ctx,goal)
                if ctx.hotel_books_only:
                    from modules.hotel.hotel_push import return_lobby
                    insist(ctx.hotel_books_done==ctx.hotel_books and not j.pending and not j.active,
                           '书名与本轮目标不符，不进入客房')
                    return_lobby(ctx,goal.theme)
                    return '启示配置完毕'
                # 预览凭据只引用已确实回到的主题和档位，配置动作不当作阵容或入住。
                j.record('观察','theme',goal.theme,target=goal.index)
                j.record('观察','tier',goal.label)
                continue
            # 退房已送达后的动画与回城同属只读过场，读到结果立即返回，不能再按 F。
            loading=((j.pending or '').startswith(('unstick_','rematch_')) or j.pending in ('start','settle','city_rejoin','lost')
                     or j.pending=='checkout' and j.pending_send)
            if located and located[2]==epoch:
                page,frame=record_page(ctx,*located[:2])
            else:
                page,frame=observe(ctx,seconds=39 if loading else 3.2 if j.active and not j.pending else 6)
            located=None
            if epoch!=ctx.focus_epoch:
                continue
            if j.active:
                opening=False
                insist(j.rounds==expected,'当前局号与本次授权不符')
            # 提示、未发、临时失焦不算前进，短时遮字也不会重置整段无进展计时。
            proof=j.pending_send or j.prior or {}
            token=proof.get('n',0)
            now=time.monotonic()-ctx.focus_waited
            if token!=previous_token:
                previous_token=token
                fight_count=dialogue_count=0
                repairs=0
                repairing_since=None
                observed.clear()
                idle_since=now
            # 长战斗后的首帧可以插入另一页。原动作等待时，标题与底页反复闪现不能无限刷新时限。
            # 战斗可能跨过 125 秒的分段边界。战斗中普通出招不会单设旅馆回执，
            # 只有同一登记、同一战斗凭据下确实新增的已发动作才算推进，空转或旧计数不能续时。
            fight=getattr(ctx,'hotel_encounter',None)
            if (page.kind=='战斗' and fight and j.active and fight.entered==j.begin
                    and fight.resume_at==((j.prior or {}).get('n'),(j.pending_send or {}).get('n'))):
                sent=sum(fight.sent.values())
                if sent>fight_count:
                    fight_count=sent
                    idle_since=now
            # 同一事件段的后续对白复用首笔确认号。仅已实际送达的继续动作属于进展，
            # 仍沿用事件段 26 次总量；遮挡、未发和重复取页不能刷新三十秒计时。
            pulse=getattr(ctx,'hotel_pulse',None)
            if (page.kind=='对白' and pulse and pulse[0]==token and j.pending_send
                    and (j.pending or '').startswith(('talk_','event_end_')) and pulse[1]>dialogue_count):
                dialogue_count=pulse[1]
                idle_since=now
            # 单个事件可能连续弹出多组物品。仅实读后确已发出关闭的新物品计一次进展；
            # 重显、无名提示和动画均不能无限刷新 30 秒保护。
            notice=getattr(ctx,'hotel_blank',None)
            if (notice and notice.token==(j.rounds,token) and notice.identities
                    and ('物品',notice.identities[-1]) not in observed):
                observed.add(('物品',notice.identities[-1]))
                idle_since=now
            mark=page.kind,page.room
            if mark not in observed:
                observed.add(mark)
                idle_since=now
            elif now-idle_since>30:
                # 正好扫满一周时，先分派末帧的目标或脱困。只让出这一轮，不能把暂缺字段当进展反复续时。
                candidate=getattr(ctx,'hotel_gift_visit',None)
                from modules.hotel.hotel_camera import FULL_SWEEP
                if (not stop_at_door and not rewards_only and page.kind in ('门','退房') and not j.pending
                        and j.active and candidate and not candidate.done and candidate.entry==j.begin
                        and candidate.room==page.room and candidate.swept>=FULL_SWEEP
                        and ('寻礼一圈',page.room) not in observed):
                    observed.add(('寻礼一圈',page.room))
                    ctx.hotel_dispatch=page
                    ctx.hotel_dispatch_epoch=epoch
                    idle_since=now
                    room_step(ctx,page,frame)
                    continue
                # 末房扫视与外层同时到时，换路还没执行就被同一超时截断。
                # 每个实发回执只交接一次。先交公共纠错，核实原房后让退房导航边走边找，
                # 若退房键已亮，优先让开遮挡。无新的实发回读不能反复延时。
                if (page.kind=='退房' and page.room and j.active and not j.pending and j.prior
                        and not stop_at_door and not rewards_only and not ctx._watch.held.active
                        and ('末房换路',page.room) not in observed):
                    from modules.hotel import hotel_reward_route as route
                    from modules.recovery import incidents as exit_incidents
                    from modules.hotel.hotel_camera import FULL_SWEEP
                    state=getattr(ctx,'hotel_gift_visit',None)
                    if (state and state.entry==j.begin and state.room==page.room and not state.done
                            and state.swept<FULL_SWEEP
                            and state.seen.intersection(('礼物路标','途中目标','激励交互','可选任务'))
                            and route.selected(ctx) and route.room_site(ctx,frame) and not j.issued('checkout')):
                        exit_incidents.signal(ctx,'same_page',frame=frame,target_valid=False)
                        observed.add(('末房换路',page.room))
                        state.seek_door=True
                        state.turns=state.swept=state.stalled=0
                        idle_since=state.began=time.monotonic()-ctx.focus_waited
                        ctx.note('原房寻礼超时 · 重新定位门框和礼物，沿退房门换路')
                        continue
                if (page.kind=='事件' and page.room and j.active and not j.pending and j.prior
                        and not stop_at_door and not rewards_only and not ctx._watch.held.active
                        and ('事件换路',page.room) not in observed):
                    from modules.hotel.hotel_event import event_target,event_room,event_key,event_attempt
                    from modules.recovery import incidents as event_incidents
                    if event_attempt(j,page.room) is not None and event_room(frame):
                        observed.add(('事件换路',page.room))
                        ready=event_key(frame)
                        target=ready or bool(event_target(frame))
                        event_incidents.signal(ctx,'same_page',frame=frame,target_valid=target)
                        if not target:
                            ctx.hotel_event_fix=(j.begin,page.room)
                        idle_since=now
                        ctx.note('原事件寻路超时 · '+('接续当前交互' if ready else '沿实见事件标志靠近' if target else '启动同房脱困'))
                        # 本帧已判明具体恢复路径，直接交事件处理器，不清零计时后再次等待同一页面。
                        ctx.hotel_dispatch=page
                        ctx.hotel_dispatch_epoch=epoch
                        dispatch(ctx,page,frame,opening=opening)
                        continue
                if (page.kind=='门' and page.room and j.active and not j.pending and j.prior
                        and not stop_at_door and not rewards_only and not ctx._watch.held.active):
                    from modules.hotel.hotel_city import blocked_door,pause_wall
                    from modules.recovery import incidents as door_incidents
                    door_incidents.signal(ctx,'same_page',frame=frame,target_valid=False)
                    if blocked_door(j,page.room,ctx) and pause_wall(ctx,page.room):
                        continue
                from modules.recovery import incidents as stalled
                stalled.signal(ctx,'same_page',frame=frame,target_valid=False,pending=bool(j.pending))
                located=relocate_step(ctx)
                if located:
                    idle_since=time.monotonic()-ctx.focus_waited
                    repairs=0
                    repairing_since=None
                    continue
                insist(False,'当前动作已换依据核对，仍未得到可用后继，保留本局与已发回执')
            # 连续弹层没有预定数量，不把关闭记账当成换页。持续不退的同一提示仍适用无进展时限。
            ctx.hotel_dispatch=page
            ctx.hotel_dispatch_epoch=epoch
            if stop_at_door and page.kind=='门':
                insist(rewards_only or page.room==1,'首房验收必须停在原房，禁止穿门')
                state=finish_gain(ctx,page,frame)
                if state:
                    return state
                continue
            if rewards_only:
                insist(page.kind in REWARD_PAGES or page.kind in ('空白关闭','实收'),
                       '已离开免费增益页面，单步入口不继续操作')
                insist(not (j.pending or '').startswith(SHOP_STEPS),'商店账目尚未核实')
            if stop_at_door and not rewards_only:
                insist(page.kind in REWARD_PAGES or page.kind in
                       ('大厅','层级','阵容','预览','沙漏','进场','战斗','空白关闭','实收'),
                       '首房验收不处理其他房间或退房')
                insist(page.room in (0,1),'已离开首房，不进行下一房操作')
            result=dispatch(ctx,page,frame,opening=opening)
            if result in ('目标未解锁','目标未显示'):
                insist(allow_new and not j.active and not j.pending and j.rounds+1==expected
                       and j.prior['step']=='browse_back' and ctx.hotel_lobby_round==j.rounds,
                       '未解锁目标未核回厅')
                return result
            if result=='层级已回':
                insist(not j.pending and not j.active and j.rounds==expected and j.prior['step']=='settle'
                       and ctx.hotel_detail_round==(j.rounds,j.seq,active_goal(j).theme),'层级回读不完整')
                ctx.note(f'第{j.rounds}局已返回{page.anchor} · 直接核实当前开放档')
                return
            if result=='结束':
                insist(not j.pending and not j.active and j.rounds==expected and
                       ctx.hotel_lobby_round==j.rounds,'回厅证据不完整')
                ctx.note(f'第{j.rounds}局已回到大厅 · 本次执行 {round(time.monotonic()-started)} 秒')
                return
        except Switched:
            # 仅放弃已失效的识别结果。没有机会执行下一项，已提交的原操作始终待核。
            ctx.check()
            continue
        except Exception as exc:
            from modules.control import desktop
            from modules.hotel.hotel_session import report
            if isinstance(exc,desktop.Stopped) or ctx.stop.is_set():
                raise
            from modules.recovery import supervisor
            report(ctx,exc)
            from modules.hotel.hotel_defeat import RewardConfirmationRequired
            if (isinstance(exc,RewardConfirmationRequired) or j.broken or j.interposed
                    or not supervisor.can_observe(ctx,exc)):
                raise
                raise
            if (type(exc) is RuntimeError and str(exc)=='当前页标志尚未读出，保留已发动作'
                    and j.active and recover_pointer(ctx)):
                continue
            # 有持续动画或键帽漏读时重复取新帧。无有效页面时也适用原有同一步无进展时限，
            # 不截断正在切页的提交，也不让未知页面无期限忙等。
            now=time.monotonic()-ctx.focus_waited
            if repairing_since is None:
                repairing_since=now
            if now-repairing_since>=30 or not retry_stage(ctx,repairs):
                located=relocate_step(ctx)
                if not located:
                    raise
                idle_since=time.monotonic()-ctx.focus_waited
                repairs=0
                repairing_since=None
                continue
            repairs+=1
        finally:
            ctx.hotel_dispatch=ctx.hotel_dispatch_epoch=None
