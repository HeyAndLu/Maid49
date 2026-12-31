"""只对原页仍可执行的导航动作做现场纠错。购买、奖励、登记、事件选择、果盘和过门不在范围内。"""
import time
from modules.control import desktop
from modules.hotel import hotel_pointer
from modules.control import screen_guard
from modules.hotel.hotel_actions import Action,stable
from modules.hotel.hotel_routes import active_goal
from modules.hotel.hotel_session import insist

def allowed_key(name,origin=None):
    """只给已识别的导航或实际沙漏提供同一次纠错。事件选择也叫 fight_N，不得借用沙漏。"""
    import re
    if (origin and re.fullmatch(r'fight_[1-9]\d?',name)
            and re.fullmatch('沙漏 F · '+name[6:]+r'/[1-9]\d?',origin['result'])):
        return 'interact'
    if re.fullmatch(r'(?:save_|result_)?pause_[1-9]\d?',name):
        return 'esc'
    if name in ('lobby_exit','weekly_back') and origin and origin['result']=='返回 Esc':
        return 'esc'
    if name=='bag_close' or re.fullmatch(r'shopdone_[1-9]\d?_\d+',name):
        return 'esc'
    if name in ('open_event','city_f') or re.fullmatch(r'shop_open_[1-9]\d?',name):
        return 'interact'
    if re.fullmatch(r'pace_[1-9]\d?_(?:slow|restore)',name):
        return 'hotel_walk'
    return None

def recheck(ctx,check,why):
    """两次新帧、临按及原窗看护均证明还在原状态时，限定重新交互。原已发凭据始终保留。"""
    from modules.recovery import incidents,retrying
    j=ctx.journal
    name=j.pending
    key=allowed_key(name or '',j.origin(name,current=False))
    # 大厅与周报在登记前、退房后也可出现。只核本轮同一笔，不能把周报的留白点击改成 Esc。
    entrance=name in ('city_f','lobby_exit','weekly_back')
    source=j.navigation_only() if entrance else j.active and j.origin(name)
    insist(key and source and j.pending_send and not ctx._watch.held.active,
           '导航复核没有原动作')
    number=j.pending_send['n']
    # 只有已证实未发的撤回才可继续，重启也不能抹掉未决的按键。
    if j.relocation:
        # 同一普通交互已经补过，不可再补。先给切页时间，再按原请求查后继。
        if time.monotonic()-getattr(ctx,'hotel_recheck_at',0)<1.6:
            return ctx.wait(.12)
        from modules.hotel.hotel_pages import wait_missing
        return wait_missing(ctx,ctx.hotel_last_frame,'原导航已登记再次交互，等实际后继，不再补发')
    withdrawn=sum(row['state']=='再定位未发' and row['result']==str(number)
                  for row in j.history[number:])
    insist(withdrawn<retrying.MAX_RETRIES,'原导航多次明确未发，保留已有凭据等待核实')
    last=j.pending_send
    # 只有同号续玩在原房重新取得的现场凭据能接回旧键。已追加再定位的原单在上面只查后继。
    scope=getattr(ctx,'hotel_delivery_scope',None)
    glass=name.startswith('fight_')
    room_key=glass or name.startswith(('pause_','save_pause_','result_pause_'))
    field='hotel_resuming_glass' if glass else 'hotel_resuming_pause'
    marker=getattr(ctx,field,None)
    resumed=bool(number<=j.loaded and j.continuing and (glass or name.startswith('pause_'))
                 and marker==(j.begin,j.loaded,number,int(name[6:])) and ctx.hotel_window_ok())
    if not resumed and (not scope or scope[:2]!=(name,number) or number<=j.loaded or scope[4]!=ctx._menu_owner
            or not ctx.same_window_after_shift(scope[2],scope[3]) or not ctx.hotel_window_ok()):
        ctx.check()
        from modules.hotel.hotel_pages import wait_missing
        return wait_missing(ctx,ctx.hotel_last_frame,'原交互缺本次同窗送达凭据，只核后继，不补发')
    if not resumed and time.monotonic()-ctx.hotel_delivery_at<1.6:
        return ctx.wait(.10)
    epoch=ctx.focus_epoch
    game,initial_epoch,owner=(ctx.game,epoch,ctx._menu_owner) if resumed else scope[2:]
    def local(f):
        """临按仍见本人许可的原键名、原局、原焦点，同一动作才放行。"""
        if not (epoch==ctx.focus_epoch and not ctx.focus_pending.is_set() and
                getattr(ctx,'hotel_delivery_scope',None) is scope and ctx.same_window_after_shift(game,initial_epoch) and
                (not resumed or marker==getattr(ctx,field,None) and j.continuing) and
                ctx._menu_owner==owner and j.pending==name and j.pending_send is last and check(f)):
            return False
        if entrance:
            # 原城交互或完整大厅、周报与遮挡已由入口同帧核过，不扫描局内道具层。
            return True
        # 残留 F、装配或柜台外框不能替刚插入的免费页、实收或重塑签发第二次交互。
        from modules.hotel.hotel_pages import offer_overlay
        from modules.hotel import hotel_layout as layout
        return not (offer_overlay(f) or layout.offset(f,'提示') is not None
                    or layout.offset(f,'重塑说明') is not None)
    # 分派原图已确认仍在同一房间，补一张新图，临按再验。迟到的菜单和实战都要立即交还原业务。
    if entrance or room_key and not withdrawn:
        incidents.signal(ctx,'same_page',frame=ctx.hotel_last_frame,attempt=1)
    if not stable(ctx,lambda f:True if local(f) else None,seconds=.9,frames=1 if entrance or room_key else 2,
                  probe=entrance or room_key) or not ctx.hotel_window_ok():
        return
    if not withdrawn and not (entrance or room_key):
        incidents.signal(ctx,'same_page',frame=getattr(ctx,'hotel_last_frame',None),attempt=1)
    insist(retrying.wait_retry(ctx,withdrawn+1,report=False,deadline=ctx.end),
           '原交互补读已到时限，保留送达记录')
    previous=ctx.phase
    ctx.hotel_action=Action(name,local,None,desktop.KEYS[key],recheck_of=number)
    ctx.phase=ctx.hotel_action.phase
    ctx.hotel_sent=False
    delivered=ctx.delivered
    try:
        # 看护的 prove 和 confirm 分别验证本帧与临按新帧。这里不再拿同一帧按首发规则验证第三遍。
        ctx._fresh_frame()
        # 先记再定位意图。之后即使在系统调用中断电，也不能把本次看成完全没有动作。
        j.record('导航再定位',name,str(number))
        ctx.key(key,.15 if entrance else .10)
        insist(ctx.hotel_sent and ctx.delivered==delivered+1 and j.pending_send is last
               and not ctx._committing and not ctx._watch.held.active and not ctx._watch.held.channel_failed
               and ctx._watch.release_error is None,
               '原导航再次送达状态不明，保留本笔')
        ctx.hotel_recheck_at=time.monotonic()
        ctx.note('原页纠错 · '+why+'仍在 · 已重新交互，等实际页面')
        return True
    except (screen_guard.NavChanged,retrying.FrameChanged) as error:
        from modules.hotel.hotel_session import report
        uncertain=ctx.hotel_sent or ctx.delivered!=delivered or ctx._committing or ctx._watch.held.active
        report(ctx,error,code='receipt' if uncertain else 'motion')
        if (uncertain or j.broken or j.interposed or ctx.stop.is_set() or ctx._watch.held.channel_failed
                or ctx._watch.release_error is not None):
            raise
        if j.relocation and ctx.delivered==delivered and not ctx._committing and not ctx._watch.held.active:
            j.record('再定位未发',name,str(number))
        ctx.log('原页已切换 · 未重新按键')
    finally:
        ctx.hotel_action=None
        ctx.phase=previous
        ctx._watch.discard()

def exit_result(ctx,source,read,why,seconds):
    """Esc 后优先确认后继。未离开原层才用原导航号补一次，重启和其他输入类型不借此路径。"""
    from modules.hotel.hotel_actions import NAV_RESPONSE
    j=ctx.journal
    sent=j.pending_send
    ready=ctx.hotel_delivery_at+NAV_RESPONSE
    end=min(ctx.end,time.monotonic()+seconds)
    if (sent and sent['n']>j.loaded and not j.relocation and not j.interposed
            and j.navigation_only() and allowed_key(j.pending,j.origin(j.pending,current=False))=='esc'):
        unchanged=object()
        def outcome(f):
            sampled=time.monotonic()
            where=read(f)
            if where:
                return where
            if sampled>=ready and source(f):
                return unchanged
        where=stable(ctx,outcome,seconds=min(4.,seconds),frames=1,probe=True,transition=True)
        if where is unchanged:
            recheck(ctx,source,why)
        elif where:
            return where
    return stable(ctx,read,seconds=max(NAV_RESPONSE,end-time.monotonic()),frames=1,transition=True)


def hourglass(ctx,page,frame):
    """只有原沙漏未生效时复核同一个 F。进入战斗后仍只由实战循环确认，不能用按键替代。"""
    from modules.hotel.hotel_room import location,start_control
    from modules.hotel import hotel_battle as battle
    from modules.hotel.hotel_pages import previous_page
    j=ctx.journal
    name,idx=j.pending,page.room
    sent,src=j.pending_send,j.origin(name)
    if (page.kind not in ('沙漏','进场') or name!='fight_'+str(idx) or not sent or not src or j.interposed or j.deferred()
            or src['n']+1!=sent['n'] or allowed_key(name,src)!='interact'):
        return previous_page(ctx,page,frame)
    goal=active_goal(j)
    def same(f):
        # 同一房间直接沿用已绑定的层级和进度。转场后已丢掉原 F 就不再对旧目标操作。
        if not start_control(f):
            return False
        at=location(f)
        if not at or at[:3]!=(goal.theme,goal.rank,idx) or src['result']!=f'沙漏 F · {idx}/{at[3]}':
            return False
        return (not battle.fight_clock(f) and not (battle.sword(f) and battle.active_mission(f))
                and battle.duel._mode_box(f,battle.duel.read(f,battle.MODES)) is None)
    if not same(frame):
        return previous_page(ctx,page,frame)
    return recheck(ctx,same,'原房沙漏与开启战斗')

def opening_scope(ctx,sent,index):
    """新键只用真实送达范围，旧键只用本次同号续接取得的原房和送达号。"""
    j=ctx.journal
    if sent['n']<=j.loaded:
        return bool(j.continuing and getattr(ctx,'hotel_resuming_counter',None)==(j.begin,j.loaded,sent['n'],index))
    live=getattr(ctx,'hotel_delivery_scope',None)
    return bool(live and live[:2]==(sent['step'],sent['n']) and live[4]==ctx._menu_owner
                and ctx.same_window_after_shift(live[2],live[3]))


def shop_ground(ctx,index,frame):
    """开店后只在原补给房、仍能选门且没有交易时重新靠近。只收束导航，不在这里发按键。"""
    from modules.hotel.hotel_actions import NAV_RESPONSE
    from modules.hotel.hotel_counter import header
    from modules.hotel.hotel_pages import delivery_age,offer_overlay,wait_missing,Switched
    from modules.hotel.hotel_room import exit_status
    from modules.hotel import hotel_layout as layout
    from modules.recovery import incidents
    j=ctx.journal
    sent=j.pending_send
    insist(j.shop_navigation(index) and not j.broken,'本次待核不是原补给房的免费入口')
    epoch=ctx.focus_epoch
    number=sent['n']

    def ground(f):
        # 店主靠近屏幕边缘时蓝色标志会被裁掉。来路已经证明本房是补给室，标志只在寻路时需要。
        if header(f) or offer_overlay(f) or layout.offset(f,'提示') is not None or layout.offset(f,'重塑说明') is not None:
            raise Switched('开店已切页，按新画面核对原操作')
        if hotel_pointer.locked(ctx,f):
            here=exit_status(f,numbers=False)
            return bool(here and here[0]==index)
        return False

    if not (opening_scope(ctx,sent,index) and ctx.hotel_window_ok() and ctx.hotel_dispatch_epoch==epoch
            and not ctx._watch.held.active and not ctx._committing):
        return wait_missing(ctx,frame,'原补给室的所属窗口或开店号待核')
    if number>j.loaded and delivery_age(ctx,frame)<NAV_RESPONSE:
        return ctx.wait(.10)
    if not ground(frame):
        return wait_missing(ctx,frame,'正在等本房选门或柜台后继')
    # 在第一次确认仍是原场时就留这张图。只有补读后仍是当前房间，才可结束旧导航等待。
    incidents.signal(ctx,'same_page',frame=frame,attempt=j.shop_ground(index)+1,pending=True)
    ctx.check()
    fresh=ctx.diagnostic_frame()
    if not ground(fresh):
        return wait_missing(ctx,fresh,'商店切换中，原交互仍待核')
    ctx.check()
    insist(ctx.hotel_window_ok() and opening_scope(ctx,sent,index) and ctx.focus_epoch==epoch and not ctx.focus_pending.is_set()
           and not ctx._watch.held.active and not ctx._committing and j.pending_send is sent
           and not j.broken and j.shop_navigation(index),'补给室原页已经变化，保留原单')
    j.record('原页',sent['step'],str(number))
    # 只在紧邻的迟到柜台仍需原送达范围。下一步有新动作时即由真实的新送达覆盖。
    ctx.hotel_navigation=None
    if j.shop_ground(index)>=2:
        ctx.note(f'第{index}房 · 两次开店均未切页，跳过本房采购，未提交购买')
    else:
        ctx.note(f'第{index}房 · 仍在原补给室，重新靠近商人，核实购买提示后补一次 F')


def field(ctx,page,frame):
    """已发的普通 F 先分原场和真实后继，不要求离开交互范围的角色仍能看见旧键帽。"""
    if page.kind=='门' and ctx.journal.pending=='shop_open_'+str(page.room):
        return shop_ground(ctx,page.room,frame)
    if page.kind=='事件' and ctx.journal.pending=='open_event':
        from modules.hotel.hotel_event import opening_result
        return opening_result(ctx,page,frame)
    from modules.hotel.hotel_pages import wait_missing
    return wait_missing(ctx,frame,'本次交互和当前场地不符，等待实际后继')

def close(ctx,kind):
    """离开装配或关闭已结清商店时只看当前页独有标题。确认框、其他页面绝不发送 Esc。"""
    from modules.hotel.hotel_counter import shell,expected_funds
    from modules.hotel.hotel_inventory import active_bag,bag_clear
    j=ctx.journal
    step=j.pending
    if kind=='配装' and step=='bag_close':
        expected=active_bag(j)
        insist(j.origin(step)['result']==expected,'原房装配回执不符')
        return recheck(ctx,bag_clear,'装配页')
    if kind=='商店' and step.startswith('shopdone_'):
        _,index,amount=step.split('_')
        insist(expected_funds(j,int(index))==int(amount),'离店前原订单合计不一致')
        def store(f):
            """实读蓝色天平柜台及最后一笔已经核清的券数，表层仍有弹窗就等待。"""
            info=shell(f)
            return bool(info and str(info[0])==amount)
        return recheck(ctx,store,'柜台')
