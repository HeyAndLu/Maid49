"""旅馆任务与今日计划共享同一个核号、导航和实机回执入口。"""
import time
from modules.control import desktop,session_guard
from modules.session.account import profiles
from modules.session.preflight import arrival
from modules.recovery import clicks,menu_recovery
from modules.hotel import hotel_city as city, hotel_push as push, hotel_trip as trip
from modules.hotel import hotel_lobby as lobby
from modules.weekly import weekly_plan
from modules.hotel import hotel_vision as view
from modules.hotel.hotel_camera import HotelController
from modules.hotel.hotel_actions import Journal,stable,confirm,press
from modules.hotel.hotel_catalog import Catalog
from modules.hotel.hotel_routes import Goal,active_goal
from modules.hotel.hotel_session import insist

MODES=('单局','自动推关')


def _onsite(ctx,read):
    """原地续接不退出重进。首帧缺项先留证，只在本次同号原窗内有限补读，不执行输入。"""
    import time
    from modules.recovery import incidents,retrying
    game,epoch=ctx.game,ctx.focus_epoch
    def sample():
        from modules.control.vision.vision import dark_frame
        try:
            frame=ctx.diagnostic_frame()
        except RuntimeError as error:
            # 仅受控采集确认的暗帧可补读，急停和非过场异常向外层原样交还。
            if isinstance(error,desktop.Stopped) or not dark_frame(error):
                raise
            return False,None
        insist(ctx.hotel_window_ok() and (ctx.focus_epoch==epoch or ctx.same_read_scope(game,epoch)),
               '原地续接窗口已变化')
        return read(frame),frame
    deadline=retrying.static_window(ctx)
    for attempt in retrying.observations(ctx,retrying.MAX_RETRIES+1,deadline):
        if attempt and attempt<=retrying.MAX_RETRIES:
            if not retrying.wait_retry(ctx,attempt,deadline=deadline,report=False):
                return False
        if time.monotonic()>=deadline:
            return False
        ok,frame=sample()
        if ok:
            # 截止只约束是否再取一帧。已在窗口内取得的新证据不因识字耗时失效。
            ctx.check()
            return ctx.hotel_window_ok() and (ctx.focus_epoch==epoch or ctx.same_read_scope(game,epoch))
        if not attempt:
            incidents.signal(ctx,'read',frame=frame,target_valid=False)
    return False


EVENT_STEPS=('open_event','talk_','answer_','event_end_')


def _resume_event(ctx):
    """同号本次续玩才接回原段。送达号只允许回读本步，不给 F、回答或继续动作补发权限。"""
    from modules.hotel.hotel_event import event_stage
    from modules.hotel.hotel_room import bind_event
    j=ctx.journal
    event=j.origin('open_event')
    stage=event_stage(j)
    sent=j.pending_send
    insist(j.continuing and event and j.begin<event['n']<=j.loaded and stage
           and not j.interposed and not j.deferred() and not j.broken and ctx.hotel_window_ok(),
           '原事件缺少本局开场依据，保留进度')
    if j.pending:
        src=j.origin(j.pending)
        insist(sent and sent['step']==j.pending and j.pending.startswith(EVENT_STEPS) and src
               and event['n']<=src['n'] and src['n']+1==sent['n']<=j.loaded,
               '原事件送达与同段来源不符，保留进度')
    else:
        insist(not sent and j.prior and j.prior is j.confirmed
               and event['n']<j.prior['n']<=j.loaded and j.prior['step'].startswith(EVENT_STEPS),
               '未核到原段已确认的对白，保留原局')
    ctx.hotel_resuming_dialog=(j.begin,j.loaded,sent['n'] if sent else None,stage)
    bind_event(j,stage)
    return stage


def _resume_pause(ctx,site):
    """同号原地接回寻路中未决的 Esc。只跟踪原送达号，不从预检页猜测是否成功。"""
    j=ctx.journal
    key,sent=j.pending,j.pending_send
    insist(j.continuing and j.active and not (j.broken or j.deferred() or j.interposed)
           and sent and sent['step']==key and ctx.hotel_window_ok(),'未核到同号本局原暂停动作')
    theme,rank,idx=city.original(j)
    origin=j.origin(key)
    insist(key==f'pause_{idx}' and origin and j.begin<origin['n'] and origin['n']+1==sent['n']<=j.loaded
           and origin['result'].startswith(f'{theme}|{rank}|{idx}|'),'暂停送达与原房不符，保留原单')
    token=origin['result']
    if site!=city.PAUSE_HERE:
        # 预检未载入登记，可能只有当前房与总房数。主题和难度取自刚核实的同号本局。
        insist(site[:2] in ((None,None),(theme,rank)) and site[2]==idx
               and city.same_pause(token,f'{theme}|{rank}|{idx}|{site[3]}|'),'当前选门进度与原暂停不符')
    def same_room(frame):
        here=city.room_here(frame)
        # 原 Esc 的菜单可能在预检和本次取帧之间才出现。已在暂停页则不反向推断曾经无效。
        if here==city.PAUSE_HERE:
            return city.pause_same(frame,token)
        # room_here 已在本帧核实了房间任务。原暂停是否生效仍由对应任务的临按与回读处理。
        return site!=city.PAUSE_HERE and here==(theme,rank,idx,site[3])
    insist(_onsite(ctx,same_room),'原房任务或探索暂停尚未核准，保留原单')
    ctx.hotel_resuming_pause=(j.begin,j.loaded,sent['n'],idx)
    ctx.note(f'同号第{idx}房 · 仅接回原暂停送达号 {sent["n"]}，待核实际页面')


def _enter(ctx,settings):
    """核对仅本次手动许可。只读查看不能接管旧局或借用付费任务上下文。"""
    mode=getattr(settings,'hotel_mode','')
    permit=vars(ctx).pop('hotel_confirmed',None)
    continuing=vars(ctx).pop('hotel_continue',None)
    insist(type(ctx) is HotelController and ctx.task_id=='hotel' and mode in MODES
           and not getattr(ctx,'hotel_used',False),'请从旅馆独立入口发起本次任务')
    ctx.hotel_used=True
    insist(permit==mode and type(continuing) is bool and settings.hotel_continue is continuing,
           '本次手动确认与旅馆任务不一致')
    insist(type(settings.hotel_level) is int and type(settings.hotel_theme) is str and
           (mode=='单局' or settings.hotel_theme=='' and settings.hotel_level==0),'旅馆模式与主题难度不一致')
    insist(not getattr(settings,'resume',False) and not ctx.paid and not ctx.claim_attempted
           and not ctx.auto_monthly and not ctx.story_allowed and ctx._opening_menu
           and profiles.owner_mode(ctx._menu_owner)==profiles.AUTO and menu_recovery._ready(ctx),
           '请先在原窗口核对自动账号并结束其他任务')
    ctx.hotel_mode=mode
    ctx.hotel_permit=permit
    ctx.hotel_bound=(ctx._menu_owner,ctx.game.pid,ctx.game.hwnd,id(session_guard.desk))
    ctx.hotel_action=None
    ctx.hotel_sent=False
    ctx.hotel_last_frame=ctx.hotel_delivery_scope=ctx.hotel_retrying=None
    ctx.hotel_resuming_glass=ctx.hotel_resuming_pause=ctx.hotel_resuming_room=None
    ctx.hotel_resuming_defeat=None
    ctx.hotel_lobby_round=ctx.hotel_target=ctx.hotel_goal=None
    ctx.hotel_seen=[]
    ctx.hotel_checked_win=ctx.hotel_reward_proof=ctx.hotel_reward_gap=None
    ctx.note=ctx.log
    ctx.check()
    insist(ctx.hotel_window_ok(),'旅馆原窗口已变化')
    onsite=bool(continuing and vars(ctx).get('hotel_choice_here'))
    current_room=vars(ctx).get('hotel_room_here') if continuing else None
    weekly_page=getattr(ctx,'hotel_weekly_page',None)
    training=bool(vars(ctx).get('hotel_from_training') and vars(ctx).get('_daily_hotel_row'))
    if training:
        # 原号原窗由 hotel_window_ok 约束。切栏时由 hotel_tab 在新帧定位实际页签和遮挡。
        ctx.note('复用本次历练页 · 直接切换希尔伯特旅馆')
    elif weekly_page:
        insist(settings.hotel_weekly and _onsite(ctx,lambda f:lobby.weekly_site(f)==weekly_page),
               '周报页面已变化，重新定位前不点击')
    elif current_room:
        # 普通房的实读分数等登记载入后再核，避免同一现场重复扫页。专用窗口保留入场证明。
        if current_room!=city.PAUSE_HERE and current_room[0]!=city.DIALOGUE_HERE and current_room[:2]!=(None,None):
            insist(_onsite(ctx,lambda f:city.room_here(f)==current_room),'当前旅馆状态有变，保留原局')
    elif onsite:
        insist(_onsite(ctx,city.choice_here),'免费选卡现场变化，保留原局')
    else:
        arrival.require_menu(ctx,observe_only=True)
    ctx.catalog=Catalog()
    j=ctx.journal=Journal(ctx)
    if hasattr(ctx,'_daily_hotel_row'):
        ctx.hotel_plan_scope=(ctx.energy_session.plan,ctx._daily_hotel_row,ctx._menu_owner,
                              ctx.game.pid,ctx.game.hwnd,j.loaded)
    # 只由新登记的选角步骤读取。已有战斗从本局预览读取固定主控。
    ctx.hotel_lead=settings.hotel_lead
    ctx.hotel_weekly=settings.hotel_weekly
    ctx.hotel_weekly_claim=settings.hotel_weekly_claim
    ctx.hotel_weekly_result=ctx.hotel_week=None
    ctx.hotel_budget=settings.hotel_budget
    ctx.hotel_reserve=settings.hotel_reserve
    ctx.hotel_claims=[]
    ctx.hotel_energy_short=False
    ctx.hotel_pushing=False
    ctx.hotel_order_scope=None
    ctx.hotel_skipped=None
    ctx.hotel_old_goal=None
    ctx.hotel_round_failed=False
    ctx.hotel_done_without_entry=False
    from modules.management.resources.readings import week
    ctx.hotel_game_week=week(time.time())
    ctx.hotel_score_stamp=ctx.hotel_saved_score=ctx.hotel_week_start=None
    if (not (onsite or current_room or weekly_page or j.active or j.broken or j.deferred()
                 or j.interposed or j.relocation) and j.pending=='weekly_open' and j.navigation_only()
            and j.pending_send['n']<=j.loaded):
        # 原单只打开周报且已经离开，此时没有发出奖励。实际领取不走这一分支。
        j.record('回到菜单','weekly_open',str(j.pending_send['n']))
    ctx.hotel_week_recovery=lobby.weekly_pending(j)
    j.continuing=continuing
    if mode=='单局':
        ctx.hotel_goal=Goal(settings.hotel_theme,settings.hotel_level)
        ctx.hotel_target=ctx.hotel_goal.index
    from modules.hotel.hotel_book_index import requested
    ctx.hotel_books=requested(mode,settings.hotel_theme,settings.hotel_level,continuing,
                              settings.hotel_books,False)
    ctx.hotel_books_only=False
    ctx.hotel_books_done=None
    ctx.hotel_prize_summary=None
    ctx.hotel_claim_energy=settings.hotel_claim_energy
    if ctx.hotel_week_recovery:
        insist(settings.hotel_weekly_claim and not j.active and not j.deferred() and not j.broken,
               '有本号周报动作待核，须先从每周报酬核实原单')
        j.continuing=False
        return mode,False
    if weekly_page and weekly_page!='大厅':
        insist(weekly_page=='周报','未找到对应的本号周奖回执，不将其他获得弹窗认作本周实收')
    # 主菜单已证实离开上次导航。旧订单、登记、领奖及其他进度动作不能经此结清。
    at_menu=not (onsite or current_room or weekly_page)
    if (at_menu and not j.active and not j.broken and not j.deferred() and not j.interposed
            and j.navigation_only() and j.pending_send['n']<=j.loaded
            and j.pending in ('city_item','city_tab','city_card','city_f','weekly_back',
                              'theme','tier','browse_open','browse_back','back_lobby','lobby_exit')):
        ctx.check()
        insist(ctx.hotel_window_ok(),'旅馆原窗变更，旧导航待核')
        if training:
            # 本单已由主菜单到历练，只有旧导航未核时才另验当下页面，绝不代结登记或奖励。
            insist(_onsite(ctx,menu_recovery._training_list),'未确认本次日常已离开旧导航页')
        j.record('回到菜单',j.pending,str(j.pending_send['n']))
        ctx.note('已确认离开上次导航页，继续当前旅馆任务')
    # 用户勾选的是优先接回，空档不要求有旧存档。周分任务无需覆盖已经打满的活动局。
    if not j.active and not (j.pending or j.deferred() or j.broken or j.interposed or onsite or current_room):
        j.continuing=continuing=False
    if settings.hotel_weekly and at_menu and not (j.pending or j.deferred() or j.interposed or j.broken):
        seen=weekly_plan.hotel_week(ctx._menu_owner)
        if seen==weekly_plan.HOTEL_LIMIT and (not settings.hotel_weekly_claim or _weekly_received(j)):
            ctx.hotel_done_without_entry=True
            ctx.hotel_week=(seen,seen)
            _publish_week(ctx)
            return mode,False
    if j.active and at_menu and not (j.pending or j.deferred() or j.interposed or j.relocation or j.broken):
        old=active_goal(j)
        compatible=(ctx.hotel_goal in (None,old) or settings.hotel_weekly and not ctx.hotel_books)
        if continuing and compatible and j.restartable():
            if settings.hotel_weekly:
                ctx.hotel_goal,ctx.hotel_target=old,old.index
        else:
            ctx.hotel_old_goal=old
            j.continuing=False
            return mode,False
    if j.active and j.receipt('start'):
        ctx.note(f'原号第{j.rounds}局 · {active_goal(j).name} · 未完客房，保留原进度')
    if continuing:
        # 本轮核号完成、本次明确选中续玩才读取原局记录。旧导航只查退出事实，本次不补发旧命令。
        if j.active:
            insist(j.entry and j.entry['step']=='start' and (ctx.hotel_goal is None or active_goal(j)==ctx.hotel_goal),
                   '选择的档位与原登记不一致')
        if current_room==city.DEFEAT_HERE or (j.pending or '').startswith('rematch_'):
            # 新进程只接回本号最后一场。原房重试已发时只能跟踪它的后继，不走旧单导航或失败退出。
            from modules.hotel.hotel_defeat import rematch_room,can_rematch
            idx=rematch_room(j)
            insist(idx and not j.broken and ctx.hotel_window_ok(),'战败现场缺少原号本场进战记录')
            if j.pending:
                sent=j.pending_send
                key='rematch_'+str(idx)
                origin=j.origin(key,current=False)
                old=active_goal(j)
                if current_room and len(current_room)==4 and current_room[:2]==(None,None):
                    # 预检时没有载入旅馆登记。与普通接回共用同号原档，并从新图核房号和总数。
                    expected=(old.theme,old.rank,idx,current_room[3])
                    insist(current_room[2]==idx and _onsite(ctx,lambda f:city.room_here(f)==expected),
                           '重试后同房进度不符，保留实际送达')
                    current_room=expected
                insist(j.pending==key and origin and sent and origin['result']=='原战斗 '+str(j.prior['n'])
                       and sent['n']<=j.loaded and (current_room in (city.DEFEAT_HERE,city.BATTLE_HERE)
                       or current_room and current_room[:3]==(old.theme,old.rank,idx)),
                       '重试已送达，当前页尚未核到原房后继')
                ctx.hotel_delivery_scope=(key,sent['n'],ctx.game,ctx.focus_epoch,ctx._menu_owner)
                ctx.note(f'第{idx}房 · 接回原重试回执，只核实际后继')
            else:
                insist(can_rematch(j,idx),'本房已重试或另有未核动作，保留原局')
                ctx.note(f'第{idx}房 · 原战斗已失败，接回本局核实免费重试')
            ctx.hotel_resuming_defeat=(j.begin,j.loaded,idx)
            return mode,continuing
        if (current_room==city.PAUSE_HERE or
                current_room and len(current_room)==4 and (j.pending or '').startswith('pause_')):
            _resume_pause(ctx,current_room)
            return mode,continuing
        from modules.hotel import hotel_incentive
        if current_room in (hotel_incentive.ROOM,city.NOTICE_HERE) and hotel_incentive.close_due(ctx):
            ctx.hotel_resume_incentive=(j.begin,j.prior['n'])
            ctx.note('本局启示结果已核 · 仅关闭已确认的提示')
            return mode,continuing
        if j.pending in hotel_incentive.STEPS:
            sent=j.pending_send
            origin=j.origin(j.pending)
            insist(hotel_incentive.recoverable(ctx) and sent and origin and sent['step']==j.pending
                   and origin['n']+1==sent['n']<=j.loaded and hotel_incentive.submitted(j,j.pending)
                   and current_room and ctx.hotel_window_ok() and not j.broken,
                   '本次激励没有对应的同局实发和当前页面')
            ctx.hotel_delivery_scope=(j.pending,sent['n'],ctx.game,ctx.focus_epoch,ctx._menu_owner)
            ctx.hotel_resume_incentive=(j.begin,sent['n'])
            ctx.note('原局激励 · 仅从实际后继继续，不重复发出 '+j.pending)
            return mode,continuing
        if (onsite or current_room==city.NOTICE_HERE) and (j.pending or '').startswith(EVENT_STEPS):
            from modules.hotel.hotel_pages import notice_identity
            stage=_resume_event(ctx)
            sent=j.pending_send
            if current_room==city.NOTICE_HERE:
                shown=sum(r['state']=='提示' and r['step']=='dismiss_blank' and r['result']==j.pending
                          for r in j.history[sent['n']:])
                # 两张催化剂后又获得两件纪念品。历史张数不能推定本张已经关过。
                # 同号同局、有效的事件尾段和当前实物只允许关闭展示页，不重做选择。
                from modules.hotel.hotel_pages import blank_hint
                insist(_onsite(ctx,lambda f:blank_hint(f) and notice_identity(f)),
                       '当前事件的实物和空白提示待补读，保留原事件')
                ctx.note(f'原事件已展示 {shown} 张提示 · 按当前实物继续关闭，不重答题目')
            ctx.note(f'同号原档 · 接回第{stage[0]}房事件后的实际页面，不重发选项')
            return mode,continuing
        if current_room==city.CHECKOUT_HERE:
            origin=j.origin('checkout')
            sent=j.pending_send
            # 仅把本号原档已交付的退房带回原分派。档位、房数和计分在 settle 内按新帧核实。
            insist(j.active and not j.broken and not j.interposed and not j.deferred() and origin
                   and len(j.issued('checkout'))==1 and ctx.hotel_window_ok()
                   and (j.pending=='checkout' and sent and sent['step']=='checkout'
                        and origin['n']+1==sent['n']<=j.loaded
                        or not j.pending and j.confirmed and j.confirmed['step']=='checkout'
                        and j.confirmed['n']>origin['n'] and not j.issued('settle')),
                   '结算页与本号原退房单尚未对应，保留原画面')
            ctx.hotel_resuming_checkout=(j.begin,j.loaded,origin['n'])
            ctx.note('同号原档 · 已在退房离店，直接核对本局结算，不再按 F')
            return mode,continuing
        if current_room==city.NOTICE_HERE and j.pending and j.pending.startswith('equip_'):
            # 已发免费选卡后，独立的额外强化会重复显示同一张卡和关闭提示。绝不重选或重发确认。
            from modules.hotel.hotel_pages import notice_identity
            key,sent=j.pending,j.pending_send
            root=j.origin(key)
            name=key[6:]
            picked=j.receipt('pick_'+name)
            insist(j.active and not j.broken and not j.deferred() and not j.interposed and sent
                   and sent['step']==key and root and picked and j.begin<picked['n']<root['n']
                   and root['n']+1==sent['n']<=j.loaded and ctx.hotel_window_ok(),'强化提示缺少本局原预选和确认')
            shown=sum(r['state']=='提示' and r['step']=='dismiss_blank' and r['result']==key
                      for r in j.history[sent['n']:])
            insist(shown<=1 and _onsite(ctx,lambda f:notice_identity(f)==('额外强化',name)),
                   '额外强化和原催化剂待核，不重发免费确认')
            ctx.hotel_delivery_scope=(key,sent['n'],ctx.game,ctx.focus_epoch,ctx._menu_owner)
            ctx.hotel_resume_notice=shown
            ctx.hotel_resuming_offer=True
            ctx.note(f'接回原强化 · {name} · 原确认 {sent["n"]} · 仅关闭当前提示')
            return mode,continuing
        if current_room==city.NOTICE_HERE and j.pending and j.pending.startswith('buy_'):
            # 窗口还停在购买后的单件实收。只重建原号该笔的回读范围，不登记新的购买或确认。
            from modules.hotel.hotel_counter import delivery,shop_index
            from modules.hotel.hotel_trip import supply_room
            key,sent=j.pending,j.pending_send
            index=shop_index(key)
            root=j.origin(key)
            item=key.split('_',4)[4]
            insist(j.active and not j.broken and not j.deferred() and not j.interposed and sent
                   and sent['step']==key and root and root['n']+1==sent['n']<=j.loaded
                   and city.original(j)[2]==index and supply_room(j,index) and j.receipt('shop_open_'+str(index))
                   and not j.in_room(index,'shopdone') and len(j.issued(key))==1 and ctx.hotel_window_ok(),
                   '到账提示与当前原号、补给房或已发订单不一致，保留原单')
            seen=sum(r['state']=='提示' and r['step']=='dismiss_blank' and r['result']==key
                     for r in j.history[sent['n']:])
            ctx.hotel_delivery_scope=(key,sent['n'],ctx.game,ctx.focus_epoch,ctx._menu_owner)
            if seen:
                from modules.hotel.hotel_pages import notice_identity
                identity=('额外强化',item)
                # 第一张必须确实有本笔实物旁证；如二次接回，最多再补关一次同一层。
                insist(seen<=2 and root['result']=='催化剂' and j.received_close()
                       and _onsite(ctx,lambda f:notice_identity(f)==identity),
                       '原件已收，当前强化结果待核实，不重复购买')
                ctx.hotel_shop_bonus=(j.rounds,sent['n'],identity)
                ctx.hotel_resume_notice=seen-1
                ctx.hotel_resuming_offer=True
                ctx.note(f'第{index}房已实收 {item} · 只关同名强化后回柜台核券，不再下单')
                return mode,continuing
            if not _onsite(ctx,lambda f:bool(delivery(ctx,f,key,sent))):
                ctx.hotel_delivery_scope=None
                insist(False,'原订单与当前单件通知不一致，待回读')
            ctx.hotel_resuming_offer=True
            ctx.note(f'第{index}房接回到账通知 · {item} · 原购买 {sent["n"]}，只关通知并核券')
            return mode,continuing
        if current_room==city.SHOP_HERE:
            from modules.hotel.hotel_counter import SHOP_STEPS,shop_source,shop_index,shell
            from modules.hotel.hotel_trip import supply_room
            insist(j.active and not j.broken and not j.deferred() and not j.interposed,
                   '当前商店没有已核清的原局登记')
            late=j.late_shop()
            key=j.pending or (late or shop_source(j)).get('step','')
            insist(key.startswith(SHOP_STEPS),'缺少原局补给来源，不从当前画面推定已开店')
            index=shop_index(key)
            opened=j.receipt('shop_open_'+str(index))
            send=j.pending_send or late
            insist(city.original(j)[2]==index and supply_room(j,index) and not j.in_room(index,'shopdone')
                   and (opened or key=='shop_open_'+str(index) and send)
                   and (not (j.pending or late) or send and send['step']==key and send['n']<=j.loaded
                        and j.origin(key) and j.origin(key)['n']+1==send['n'])
                   and (key.startswith('goods_') or _onsite(ctx,shell)),'当前柜台、原房号或窗口需要重读')
            if j.pending or late:
                ctx.hotel_resuming_counter=(j.begin,j.loaded,send['n'],index)
            ctx.hotel_resuming_offer=True
            ctx.note(f'同号原档 · 接回第{index}房柜台，已发送的操作只核实对应回执')
            return mode,continuing
        if current_room==city.RESHAPE_HERE:
            from modules.hotel.hotel_rewards import reshape_view
            prior=j.prior
            insist(j.active and not j.pending and not j.pending_send and not j.deferred() and not j.broken
                   and not j.interposed and prior and prior['state']=='确认' and city.free_result(j,prior),
                   '原房重塑尚未核清来源，保留本次画面')
            def original_pair(f):
                """仅接回已确认进入但尚未提交的原卡对，不从历史补写当前画面。"""
                pair=reshape_view(f)
                return bool(pair and prior['result'] in (s+pair[0][0]+' → '+pair[1][0]
                            for s in ('进入免费催化剂重塑 ','下一组免费重塑 ','已选重塑 ')))
            insist(_onsite(ctx,original_pair),'当前双卡和本号原局的重塑回执尚未对应')
            ctx.hotel_resuming_offer=True
            ctx.note('同号原档 · 接回免费重塑，先重新读取两列、免费条件和亮键')
            return mode,continuing
        if current_room and current_room[0]==city.DIALOGUE_HERE:
            from modules.hotel.hotel_dialog import dialogue_visible
            insist(_onsite(ctx,dialogue_visible),'接回事件未见原对白或实际选项')
            stage=_resume_event(ctx)
            ctx.note(f'同号原档 · 接回第{stage[0]}房事件，只核对本段实际后继')
            return mode,continuing
        from modules.hotel import hotel_wish
        if current_room==city.LOCK_HERE:
            # 只读接回上次已经点开的档位，沿用本次同号原窗的实测图，不再发一次查看。
            seen=push.lock_panel(ctx.hotel_last_frame)
            sent=j.pending_send
            origin=j.origin('browse_lock',current=False)
            insist(mode=='单局' and not j.active and j.pending=='browse_lock' and j.navigation_only()
                   and sent['n']<=j.loaded and origin and origin['result']==ctx.hotel_goal.name
                   and seen and seen[0]==ctx.hotel_goal and ctx.hotel_window_ok() and not j.broken,
                   '当前锁提示与原档查看记录不符，保留原页')
            ctx.hotel_delivery_scope=('browse_lock',sent['n'],ctx.game,ctx.focus_epoch,ctx._menu_owner)
            push.confirm_requirement(ctx,ctx.hotel_goal,seen)
            return mode,continuing
        if current_room==hotel_wish.ROOM:
            insist(hotel_wish.pending(j,ctx.hotel_goal) and j.pending_send['n']<=j.loaded
                   and ctx.hotel_window_ok(),'原档自选配置与当前主题不符，保留原页')
            ctx.hotel_delivery_scope=(j.pending,j.pending_send['n'],ctx.game,ctx.focus_epoch,ctx._menu_owner)
            ctx.note('接回本档入住前配置 · 只核实当前候选，不领取奖励')
            return mode,continuing
        if current_room==city.TEAM_HERE:
            from modules.hotel.hotel_party import join_goal
            insist(mode=='单局' and join_goal(j)==ctx.hotel_goal and j.pending_send and not j.active
                   and j.pending_send['n']<=j.loaded and ctx.hotel_window_ok(),'缺少同号同档补位凭据，保留当前选人页')
            return mode,continuing
        if current_room and len(current_room)==4 and (j.pending or '').startswith('fight_'):
            # 同名 fight_N 也可能来自事件选项。只将原房沙漏的真实送达与本次现场关联。
            from modules.hotel.hotel_pages import identify
            from modules.hotel.hotel_room import read_location,start_control
            key,sent=j.pending,j.pending_send
            origin=j.origin(key)
            insist(j.active and not (j.broken or j.interposed or j.deferred()) and ctx.hotel_window_ok()
                   and sent and sent['step']==key and origin and j.begin<origin['n']
                   and origin['n']+1==sent['n']<=j.loaded,'本局沙漏缺少原送达号，保留原单')
            theme,rank,idx=city.original(j)
            total=current_room[3]
            insist(current_room[:2] in ((None,None),(theme,rank)) and current_room[2]==idx
                   and key==f'fight_{idx}' and origin['result']==f'沙漏 F · {idx}/{total}',
                   '原沙漏与当前房间不符，不接作开战交互')
            def same_glass(frame):
                nonlocal current_room
                page=identify(frame,read_dialogue=False)
                if page and page.kind=='战斗' and city.battle_here(frame,page):
                    # 预检后原 F 才生效，直接交下方原进战校验，不授予沙漏再定位。
                    current_room=city.BATTLE_HERE
                    return True
                return (page and page.kind in ('沙漏','进场') and page.room==idx
                        and read_location(frame)==(theme,rank,idx,total) and start_control(frame))
            insist(_onsite(ctx,same_glass),'未核到原房沙漏与开启战斗或实战后继，保留原单')
            if current_room!=city.BATTLE_HERE:
                ctx.hotel_resuming_glass=(j.begin,j.loaded,sent['n'],idx)
                ctx.note(f'第{idx}房原沙漏 · 接回送达号 {sent["n"]}，待核实际后继')
                return mode,continuing
        if current_room==city.BATTLE_HERE:
            from modules.hotel.hotel_checkout import battle_room,restored_candidate
            from modules.hotel.hotel_doors import FIGHTS,door_arrival
            # 接手前已用 room_here 在原窗核到当前战斗。发出后立刻进战可能还没有确认行，
            # 此处只接回同一笔送达；穿门或开战确认仍由 Encounter 的动态战斗帧决定。
            insist(j.active and not j.interposed and not j.deferred() and not j.broken
                   and ctx.hotel_window_ok(),'当前战斗与本号原局未相互印证，不重开或重发')
            proof=active_goal(j)
            known=city.original(j)
            room_id=(battle_room(j.prior) or restored_candidate(j.prior)) if j.prior else None
            if j.pending:
                key,sent=j.pending,j.pending_send
                origin=j.origin(key)
                insist(sent and sent['step']==key and origin and origin['n']+1==sent['n']<=j.loaded,
                       '本局开战或过门缺少原送达号')
                total=city.known_room(j,*known,whole_run=True)
                if key=='zone_'+str(known[2]):
                    insist(origin['result']=='进场 · 开启战斗','开战区步行来源不明，仅核原局')
                    room_id=known[2]
                elif key=='fight_'+str(known[2]):
                    room_id=known[2]
                    insist(total and origin['result'] in (f'沙漏 F · {room_id}/{total}',f'事件选项 · {room_id}/{total}'),
                           '本房开战交互没有实读分数，不重按')
                else:
                    parts=key.split('_',2)
                    room_id=known[2]+1
                    insist(len(parts)==3 and parts[0] in ('walk','side','back')
                           and parts[1]==str(known[2]) and parts[2] in FIGHTS
                           and room_id<=(total or 99),'本房没有对应的战斗门，不重发行走')
                ctx.hotel_delivery_scope=(key,sent['n'],ctx.game,ctx.focus_epoch,ctx._menu_owner)
            else:
                insist(not j.pending_send and j.prior and j.prior['n']>j.begin,'未核到原战斗或过门依据')
                if room_id:
                    insist(known[2]==room_id,'本局最后一房与进战不符')
                else:
                    room_id=door_arrival(j.prior,FIGHTS)
                    insist(room_id and known[2] in (room_id-1,room_id) and j.origin(j.prior['step']),
                           '未核到上次送达的同房战斗门')
            ctx.hotel_resuming_room=(j.begin,j.loaded,(*known[:2],room_id))
            ctx.note(f'同号原档 · {proof.name} · 接回第{room_id}房已开战记录，不再按 F')
            return mode,continuing
        if current_room:
            from modules.hotel.hotel_pages import GAIN_STEPS
            proof=active_goal(j) if j.active else None
            if proof and current_room[:2]==(None,None):
                current_room=(proof.theme,proof.rank,*current_room[2:])
            def onsite_room(f):
                nonlocal current_room
                here=city.room_here(f)
                if here==current_room:
                    return True
                # 手动入口核号时原门尚未传送，载入本局时可能已经到下一房。仅接原门的真实后继。
                if (not here or len(here)!=4 or here[:2]!=current_room[:2] or here[3]!=current_room[3]
                        or here[2]!=current_room[2]+1):
                    return False
                from modules.hotel.hotel_doors import FIGHTS,SERVICES,EVENTS
                step=j.pending or (j.prior or {}).get('step','')
                parts=step.split('_',2)
                if (len(parts)==3 and parts[0] in ('walk','back','side') and parts[1]==str(current_room[2])
                        and parts[2] in FIGHTS+SERVICES+EVENTS and j.origin(step)):
                    current_room=here
                    return True
                return False
            insist(proof and current_room[:2]==(proof.theme,proof.rank) and not j.interposed and not j.deferred()
                   and not j.broken and ctx.hotel_window_ok() and _onsite(ctx,onsite_room),
                   '档位或进度不符，保留当前房间')
            if j.pending and j.pending.startswith('zone_'):
                sent=j.pending_send
                source=j.origin(j.pending)
                insist(j.pending=='zone_'+str(current_room[2]) and sent and source
                       and source['result']=='进场 · 开启战斗' and source['n']+1==sent['n']<=j.loaded,
                       '战斗区前进待核，先读当前房')
                ctx.hotel_delivery_scope=(j.pending,sent['n'],ctx.game,ctx.focus_epoch,ctx._menu_owner)
            elif j.pending and j.pending.startswith('fruit_'):
                from modules.hotel.hotel_trip import supply_room
                index=current_room[2]
                send=j.pending_send
                origin=j.origin(j.pending)
                insist(j.pending.startswith(f'fruit_{index}_') and send and origin
                       and send['step']==j.pending and origin['n']+1==send['n']<=j.loaded
                       and supply_room(j,index) and not j.in_room(index,'fruit'),
                       '先前恢复和当前补给房未对应，保留原操作')
                ctx.hotel_resuming_fruit=(j.begin,j.loaded,send['n'],current_room)
                ctx.note('同号原档 · 仅回读恢复后的当前生命与提示，不重按')
            elif (j.pending or '').startswith('shop_open_') or j.late_shop():
                # 原页落盘后可能恰好重启。这时只绑定紧邻的送达号，不改待核状态，不伪造本段按键。
                from modules.hotel.hotel_trip import supply_room
                from modules.hotel.hotel_counter import unsettled
                index=current_room[2]
                sent=j.pending_send if j.pending else j.late_shop()
                insist(sent and sent['step']=='shop_open_'+str(index) and sent['n']<=j.loaded
                       and city.original(j)[2]==index and (j.shop_navigation(index) if j.pending else
                           supply_room(j,index) and not j.in_room(index,'shopdone') and not unsettled(j,index)),
                       '开店交互和本次接回的补给房不一致')
                ctx.hotel_resuming_counter=(j.begin,j.loaded,sent['n'],index)
                ctx.note(f'第{index}房接回开店交互 · 核对货架或原房，不重复消费')
            elif j.pending and j.pending.startswith('shopdone_'):
                # 关店后已在原房。只接回原 Esc 的后继读取，绝不以重新开柜或再次 Esc 解决缺读。
                from modules.hotel.hotel_trip import supply_room
                from modules.hotel.hotel_counter import expected_funds,unsettled
                from modules.hotel.hotel_room import exit_status
                key,sent,index=j.pending,j.pending_send,current_room[2]
                root=j.origin(key)
                opened=j.receipt('shop_open_'+str(index))
                insist(sent and sent['step']==key and root and opened and j.begin<opened['n']<root['n']
                       and root['n']+1==sent['n']<=j.loaded and len(j.issued(key))==1
                       and city.original(j)[2]==index and supply_room(j,index) and not unsettled(j,index)
                       and key==f'shopdone_{index}_{expected_funds(j,index)}'
                       and _onsite(ctx,lambda f:city.room_here(f)==current_room and exit_status(f,numbers=False)),
                       '离店回执与本房实际补给不符，保留原单')
                ctx.hotel_delivery_scope=(key,sent['n'],ctx.game,ctx.focus_epoch,ctx._menu_owner)
                ctx.note(f'第{index}房已离柜 · 柜台实收已核清，只确认原房选门')
            elif j.pending and j.pending.startswith(('walk_','back_','side_')):
                # 横移后蓝色门牌会短时盖住房号。原操作确已送达时交 after_walk 按实景判原房或下一房。
                send=j.pending_send
                origin=j.origin(j.pending)
                _,number,label=j.pending.split('_',2)
                if label in ('住宿激励','退房离店'):
                    from modules.hotel.hotel_checkout import registered_exit
                    from modules.hotel.hotel_reward_route import room_site
                    locate=room_site if label=='住宿激励' else registered_exit
                    insist(number==str(current_room[2])
                           and not j.issued('checkout') and _onsite(ctx,lambda f:locate(ctx,f)==current_room),
                           '激励或退房行走未核到原房任务，不重发行走或交互')
                insist(number.isdecimal() and send and origin
                       and origin['n']+1==send['n']<=j.loaded and send['step']==j.pending
                       and current_room[2] in (int(number),int(number)+1)
                       and (label in ('住宿激励','退房离店') or city.original(j)[2]==int(number)),
                       '原局移动没有对应的房间后继，不重复行走')
                ctx.hotel_resuming_walk=(j.begin,j.loaded,send['n'],current_room)
                ctx.note('原局移动只回读 · '+j.pending+' · 现场第'+str(current_room[2])+'房')
            elif (j.pending or '').startswith(EVENT_STEPS):
                from modules.hotel.hotel_event import event_stage,gain_exit,event_floor
                # 当前原房已在 onsite_room 核过。只给未打开的入口 F 增补原地接回；
                # 已推进对白、已答选项仍只接受真实后继。
                def event_site(f):
                    return bool((j.pending=='open_event' and event_floor(ctx,f,current_room))
                                or gain_exit(j,f,event=True,numbers=False))
                insist(event_stage(j)==current_room[2:] and
                       (event_site(ctx.hotel_last_frame) or _onsite(ctx,event_site)),
                       '事件未见原房入口或选门，保留已发动作')
                _resume_event(ctx)
            elif j.pending:
                from modules.hotel.hotel_event import gain_exit
                insist(j.pending_send and not j.pending.startswith('reshape_shop_') and j.pending.startswith(GAIN_STEPS)
                       and _onsite(ctx,lambda f:city.room_here(f)==current_room and gain_exit(j,f,numbers=False)),
                       '当前原房还有待核动作，不重发')
            else:
                original=city.original(j)
                if original!=current_room[:3]:
                    # 同房收步之后才传送，重启时仍由原门和这次新任务共同证明，不靠序号猜门类。
                    from modules.hotel import hotel_doors as doors
                    from modules.hotel.hotel_pages import identify
                    page=identify(ctx.hotel_last_frame)
                    labels={'事件':doors.EVENTS,'门':doors.SERVICES,'沙漏':doors.FIGHTS,'进场':doors.FIGHTS}
                    insist(page and original[2]+1==page.room==current_room[2]
                           and doors.door_arrival(j.prior,labels.get(page.kind,()))==page.room
                           and j.prior['result'].endswith('仍在选门'),'当前房号与原档不符')
            ctx.hotel_resuming_room=(j.begin,j.loaded,current_room)
            ctx.note(f'同号原档 · {proof.name} · 原地接回第{current_room[2]}/{current_room[3]}房')
            return mode,continuing
        if onsite and j.start_sent():
            from modules.hotel.hotel_pages import offer_title
            insist(j.origin('start') is j.entry and j.pending_send['n']==j.begin+1<=j.loaded
                   and not j.broken and not j.interposed and not j.deferred() and ctx.hotel_window_ok()
                   and _onsite(ctx,lambda f:offer_title(f)=='催化剂' and city.choice_here(f)),
                   '本号登记尚未对应到开局免费选卡，不重发登记')
            ctx.hotel_resuming_start=(j.begin,j.loaded,j.pending_send['n'])
            ctx.hotel_resuming_offer=True
            ctx.note('同号原档 · 沿用原登记，直接接回开局免费选卡')
            return mode,continuing
        if onsite and (j.pending or '').startswith('offer_refresh_'):
            from modules.hotel.hotel_refresh import source as refresh_source
            from modules.hotel.hotel_pages import offer_title
            quote=refresh_source(j)
            insist(quote and j.pending_send['n']<=j.loaded and ctx.hotel_window_ok()
                   and _onsite(ctx,lambda f:city.choice_here(f) and offer_title(f)==quote[0]),
                   '原组刷新回执与当前页面未对应，不再刷新')
            ctx.hotel_delivery_scope=(j.pending,j.pending_send['n'],ctx.game,ctx.focus_epoch,ctx._menu_owner)
            ctx.hotel_resuming_offer=True
            ctx.note('接回本局刷新 · 只核券额和新组，不再按刷新')
            return mode,continuing
        if onsite:
            from modules.hotel.hotel_rewards import reset_receipt
            from modules.hotel.hotel_pages import free_successor
            # 催化剂确认已送达，游戏已显示下一组礼宾卡。当前就在选卡页，
            # 不需要先回大厅续订。只把原单交给常规选卡回读，绝不补按上一组。
            if free_successor(j) and not j.broken and not j.deferred() and not j.interposed:
                key,sent=j.pending,j.pending_send
                root=j.origin(key)
                insist(j.begin<root['n'] and root['n']+1==sent['n']<=j.loaded and ctx.hotel_window_ok(),
                       '免费卡后继与本局发出记录不符，保留原单')
                # 当前免费页面已由 choice_here 定位，实际三列、确认状态与同类换组由 reward_once 判断。
                ctx.hotel_delivery_scope=(key,sent['n'],ctx.game,ctx.focus_epoch,ctx._menu_owner)
                ctx.hotel_resuming_offer=True
                ctx.note(f'同号原档 · 接回免费选卡后继 · {key} 原发出 {sent["n"]}，仅回读，不重发')
                return mode,continuing
            if j.active and j.selected_send() and not j.deferred() and ctx.hotel_window_ok():
                ctx.hotel_pending_choice=True
                return mode,continuing
            if (j.active and not j.pending and not j.pending_send and not j.broken and not j.interposed
                    and not j.deferred() and ctx.hotel_window_ok()):
                # 原局尚未预选时没有预选回执。只把眼前的免费页交给原选卡流程，由它再验三列和价格。
                from modules.hotel.hotel_loot import button_brightness
                insist(_onsite(ctx,lambda f:city.choice_here(f) and button_brightness(f)<91),
                       '当前仍有未读清的选中态，保留原组')
                ctx.hotel_resuming_offer=True
                ctx.note('同号原档 · 已在未预选的免费三列现场，重新核实际卡面')
                return mode,continuing
            if reset_receipt(j) and ctx.hotel_window_ok():
                ctx.hotel_repick=True
                return mode,continuing
            insist(j.active and j.pending=='city_rejoin' and j.rejoin_for_pick() is j.pending_send
                   and j.pending_send and j.pending_send['n']<=j.loaded and ctx.hotel_window_ok(),
                   '选卡页与原续订凭据不符，未操作')
            ctx.note('续订已发，留在原页复核原三列和选中态')
            return mode,continuing
        if j.navigation_only():
            insist(j.pending_send['n']<=j.loaded and stable(ctx,lambda f:bool(city.menu_card(f)) or None,seconds=2)
                   and ctx.hotel_window_ok(),'未证实同号主菜单，原导航仍待核')
            if j.pending.startswith('view_'):
                from modules.hotel.hotel_actions import previous_preview
                goal=previous_preview(ctx)
                source=goal.name+' 原档与队伍来源已核' if goal else '旧轨道来源不足'
                ctx.note(f'预览滚轮原发出号 {j.pending_send["n"]} · {source} · 仅确认已离开，不补滚或登记')
            j.record('回到菜单',j.pending,str(j.pending_send['n']))
            if not j.active and not j.deferred():
                j.continuing=False
                return mode,False
        if not j.active and (j.deferred_join or (j.pending or '').startswith('join_')):
            from modules.hotel.hotel_party import join_goal
            target=join_goal(j)
            sent=j.deferred_join or j.pending_send
            insist(target and sent and sent['n']<=j.loaded and ctx.hotel_goal in (None,target)
                   and ctx.hotel_window_ok(),'原补位没有可核实的同档、原列及角色凭据，保留原单')
            if not j.deferred_join:
                j.record('续核补位',j.pending,str(sent['n']))
            insist(not j.pending,'阵容核实导航仍有未决动作，保留原单')
            ctx.hotel_goal=target
            ctx.hotel_target=target.index
            return mode,continuing
        if at_menu and j.active and (j.pending or '').startswith('preserve_'):
            # 保留进度回城读盘跨过重启。只接同号原房已经发出的这一笔，复查离场后走续订，不重发保存。
            name,rank,num=city.original(j)
            src,sent=j.origin(j.pending),j.pending_send
            token=(src or {}).get('result','')
            insist(j.pending==f'preserve_{num}' and src and sent and sent['step']==j.pending
                   and src['n']+1==sent['n']<=j.loaded and token.startswith(f'{name}|{rank}|{num}|')
                   and not j.broken and not j.interposed and not j.deferred() and ctx.hotel_window_ok(),
                   '保留进度尚未对应到原房送达，保留原单')
            ctx.hotel_delivery_scope=(j.pending,sent['n'],ctx.game,ctx.focus_epoch,ctx._menu_owner)
            ctx.hotel_save_return=(j.begin,num,sent['n'],token)
            ctx.note(f'同号原档 · 第{num}房已发保留进度，只查回城与原局续订')
            return mode,continuing
        if j.active and (j.pending=='settle' or j.deferred_settle):
            sent=j.closing_round()
            insist(sent and sent['n']<=j.loaded and not current_room and not onsite and not j.broken
                   and ctx.hotel_window_ok(),'旧退房单缺少原档结算，保留原单不重发')
            ctx.hotel_check_return=sent['n']
            return mode,continuing
        if j.active and j.pending=='city_rejoin' and j.rejoin_for_pick():
            insist(j.pending_send['n']<=j.loaded and ctx.hotel_window_ok(),'续订或原窗口变化，保留原单')
            j.record('续订待查','city_rejoin',str(j.pending_send['n']))
        if j.observing_rejoin:
            insist(j.rejoin_for_pick() and not j.pending and j.observing_rejoin['n']<=j.loaded,
                   '续订仍有在途导航，保留原单不重复续订')
        if not j.active or not j.restartable():
            # 仅呈现已核状态。没有发送凭据、原房、原物品或实际后继，不能撤销不明的登记或选择。
            reason='缺少原动作送达回执' if j.pending and not j.pending_send else '尚无本次可核实的原局后继'
            insist(False,reason+'，保留记录，请本人核对；未重发、未登记')
        if j.deferred():
            insist(not j.pending and j.deferred()['n']<=j.loaded,'原单续查仍有在途动作')
    else:
        # 「打开」只展开选书页。上面已经用当前原窗实读主菜单，旧导航已离开。
        # 只核销这一笔打开动作。选书、保存、登记和领奖不在此处推定，也不据此重发。
        if mode=='单局' and j.pending=='wish_open' and j.navigation_only():
            from modules.hotel import hotel_wish
            insist(hotel_wish.pending(j,ctx.hotel_goal) and j.pending_send['n']<=j.loaded
                   and ctx.hotel_window_ok(),'未核实同号原档的入住前导航，保留原记录')
            j.record('回到菜单',j.pending,str(j.pending_send['n']))
            ctx.note('原档自选页已经离开 · 从本次主菜单进入，沿用游戏当前的选书状态')
        insist(not j.active and not j.pending and not j.deferred(),
               '存在未核进度，须本人核对本次续玩，未打开其他入口')
    return mode,continuing


def _exit(ctx,*,completion=None,result=None):
    """只从已核实的旅馆大厅退出到城市或主菜单。公共 tasks 再统一完成主菜单交接。"""
    from modules.hotel.hotel_lobby import theme_mark
    j=ctx.journal
    insist(not j.active and not j.pending and not j.broken and ctx.hotel_lobby_round==j.rounds,
           '未见本局确切回厅，保留现场')
    def lobby(f):
        return bool(theme_mark(f))
    def arrived(f):
        if arrival.main_menu(f):
            return '主菜单'
        if not city.lobby_title(f) and city.city(f):
            return '城市'
        return None
    # settled_goal 只接受没有待核动作的已结局，在 Esc 进入准备态之前完成核对。
    checked=getattr(ctx,'hotel_checked_win',None)
    if checked:
        entry,goal,summary=checked
        insist(entry==j.begin and push.settled_goal(j)==goal and not ctx.claim_attempted,
               '验收与刚退出的原局不符')
    from modules.hotel.hotel_recheck import exit_result
    press(ctx,'lobby_exit',lobby,'esc',detail='返回 Esc')
    where=exit_result(ctx,lobby,arrived,'旅馆大厅',8)
    insist(where,'退出大厅已发，等待确认城市或主菜单')
    note='已返回'+where
    if checked:
        note+=f' · 单局核验 {entry} {goal.name} · {summary}'
    elif ctx.hotel_prize_summary:
        note+=' · '+ctx.hotel_prize_summary
    if completion is not None and result:
        # 先绑定本局实读摘要，只有下面的确认确已写入且新图与原离厅目的地相符，才能接回收尾。
        number=j.seq+1
        def exited(f):
            row=j.prior
            if (ctx.journal is not j or j.active or j.broken or j.pending or j.seq!=number
                    or not row or row['n']!=number or row['state']!='确认'
                    or row['step']!='lobby_exit' or row['result']!=note):
                return False
            if where=='主菜单':
                return arrival.verified_menu(f)
            from modules.control.vision import vision
            return city.city(f) and vision.clear_frame(f)
        completion.bind('希尔伯特旅馆 · '+result,exited)
    confirm(ctx,'lobby_exit',note)
    if checked:
        # 已在 series_result 核实唯一登记、满房、结算和回厅。原局和摘要在 Esc 前已匹配，
        # 此处只补本次真实离厅。历史统计独立按需读取，不能因报告格式差异阻断回主菜单。
        ctx.note(f'{goal.name} 已通关 · {summary} · 已退出')


def _work(ctx,mode,continuing):
    """重进先核实原账号、原登记和当前画面。自动推关只在本次明确授权内向后检查。"""
    j=ctx.journal
    from modules.hotel import hotel_wish
    if continuing and getattr(ctx,'hotel_check_return',None):
        goal=active_goal(j)
        city.verify_exit(ctx,goal)
        push.return_lobby(ctx,goal.theme)
        return goal.name+' 原局结算后重新核实已退出 · 仅复核，不重复退房或领取',False
    if continuing and vars(ctx).get('hotel_room_here')==city.LOCK_HERE:
        push.return_lobby(ctx,ctx.hotel_goal.theme)
        return ctx.hotel_goal.name+' 已核实原锁提示，未登记，未领取',False
    if continuing and vars(ctx).get('hotel_room_here')==hotel_wish.ROOM:
        hotel_wish.configure(ctx,ctx.hotel_goal)
        push.return_lobby(ctx,ctx.hotel_goal.theme)
        return ctx.hotel_goal.name+' 入住前配置已核实，未登记，未领取',False
    if continuing and vars(ctx).get('hotel_room_here')==city.TEAM_HERE:
        from modules.hotel.hotel_party import onsite_join
        onsite_join(ctx)
        return '原选人页补位核实结束，已回厅 · 未再点角色或登记',True
    if continuing and j.deferred_join:
        from modules.hotel.hotel_party import audit_join
        audit_join(ctx)
        return '原档补位已核实，本次只查阵容，未重新补选或登记',True
    if continuing:
        # 由主菜单进入，原单只可查询，不重复登记或购买。
        goal=active_goal(j)
        marker=j.seq
        if getattr(ctx,'hotel_resume_incentive',None):
            from modules.hotel import hotel_incentive
            hotel_incentive.handle(ctx)
            trip.resume(ctx)
        elif (vars(ctx).get('hotel_save_return') or vars(ctx).get('hotel_resuming_room') or vars(ctx).get('hotel_resuming_pause')
                or vars(ctx).get('hotel_resuming_glass') or vars(ctx).get('hotel_resuming_dialog')
                or vars(ctx).get('hotel_resuming_defeat')
                or vars(ctx).get('hotel_resuming_checkout') or vars(ctx).pop('hotel_resuming_offer',False)):
            trip.resume(ctx)
        elif vars(ctx).pop('hotel_pending_choice',False):
            from modules.hotel.hotel_rewards import recover_selected
            recover_selected(ctx)
            trip.resume(ctx)
        elif vars(ctx).pop('hotel_repick',False):
            from modules.hotel.hotel_rewards import reset_receipt,reset_selection,preselect
            sent=reset_receipt(j)
            proof=stable(ctx,lambda f:reset_selection(ctx,f),seconds=30,frames=1)
            insist(sent and proof and sent is reset_receipt(j),'原组已变化，未重新预选')
            kind,item,items=proof
            ctx.log('已核实此前预选未发，原三列仍在，重新定位 '+item.name)
            preselect(ctx,kind,item,sent['step'],items)
            trip.resume(ctx)
        else:
            city.rejoin(ctx)
        insist(not j.active and not j.pending and ctx.hotel_lobby_round==j.rounds,'原局尚未核实回厅')
        cleared=(push.settled_goal(j)==goal and
                 any(r['state']=='确认' and r['step']=='settle' for r in j.history[marker:]))
        failed=any(r['state'] in ('观察','确认') and r['step']=='lost' for r in j.history[marker:])
        insist(cleared!=failed,'原局结果有歧义，未追加任务')
        j.continuing=False
        ctx.hotel_resumed_goal=goal
        if cleared and ctx.hotel_prize_summary:
            return goal.name+' 原局已退房 · '+ctx.hotel_prize_summary,False
        if mode=='单局' or failed:
            return goal.name+(' 已接回并退房' if cleared else ' 原局战败已回厅'),failed
    else:
        if ctx.hotel_old_goal:
            _end_incompatible(ctx,ctx.hotel_old_goal)
        elif getattr(ctx,'hotel_weekly_page',None) in ('大厅','周报'):
            if ctx.hotel_weekly_page=='周报':
                city.close_weekly_overlay(ctx)
            lobby.progress(ctx,arrived=True,frame=ctx.hotel_last_frame)
        else:
            if city.enter(ctx)==city.NO_TAB:
                from modules.management.orchestration import run_history
                ctx.hotel_skipped=city.NO_TAB
                run_history.mark_skipped(ctx)
                return city.NO_TAB+' · 第三栏为作战范式，保留体力并继续日常',False
        if ctx.hotel_weekly:
            points=ctx.hotel_week_start=_read_week(ctx)
            if points==weekly_plan.HOTEL_LIMIT:
                return '本周进度已满',False
    return _challenge(ctx,mode)


def _challenge(ctx,mode):
    """在原大厅推进一项已确认的任务，不重复核号或重新传送。"""
    j=ctx.journal
    if mode=='自动推关':
        bounds,failed=push.climb(ctx)
        return ' / '.join(t+' '+v for t,v in bounds.items()),failed
    goal=ctx.hotel_goal
    marker,before=j.seq,j.rounds
    result=trip.journey(ctx)
    skipped=result in ('目标未解锁','目标未显示')
    if skipped:
        insist(j.seq>marker and j.rounds==before and not j.active and not j.pending,'未解锁档位与登记记录冲突')
        # 读到明确锁定条件并回到大厅。按已有的跳过状态交接，不能标为通关或伪造故障。
        from modules.management.orchestration import run_history
        current=getattr(ctx,'hotel_lock_notice',None)
        note=' · '+current[1] if current and current[0]==goal else ''
        ctx.hotel_skipped=result
        run_history.mark_skipped(ctx)
        if result=='目标未显示':
            return goal.name+' 未显示 · 上一档有锁，本档跳过 · 已返回大厅，未登记，未推断条件',False
        return goal.name+' 未解锁 · 本档跳过'+note+' · 已返回大厅，未登记，未改刷其他档',False
    won=trip.series_result(ctx,marker,before,goal.index,theme=goal.theme)
    if not won:
        return goal.name+' 战败已回厅',True
    summary=ctx.hotel_prize_summary or ('本局未领取启示' if ctx.hotel_claim_energy else '已退房')
    ctx.hotel_checked_win=(j.begin,goal,summary)
    return goal.name+' 已通关 · '+summary,False



WEEK_DONE='希尔伯特旅馆 · 本周已满 3000 分，已跳过'


def weekly_settled(ctx,plan):
    """仅复用同一计划刚正常离厅的回执。无前一行、换号、跨周或仍有待核动作时走完整入口。"""
    j=vars(ctx).get('journal')
    scope=vars(ctx).get('hotel_plan_scope')
    if (j is None or not scope or scope[0] is not plan or scope[1] is None or not ctx._menu_owner
            or scope[2:]!=(ctx._menu_owner,ctx.game.pid,ctx.game.hwnd,j.loaded)
            or j.active or j.broken or j.pending or j.deferred() or j.interposed or j.relocation):
        return False
    last=j.prior
    return bool(last and last['state']=='确认' and last['step']=='lobby_exit'
                and _weekly_received(j) and weekly_plan.hotel_week(ctx._menu_owner)==weekly_plan.HOTEL_LIMIT)


def _weekly_received(j):
    """满分与免费奖励不同。只检查本周已经核实的最终周报回执。"""
    from modules.management.resources.readings import week
    last=j._receipts.get('weekly_close')
    return bool(last and week(last['time'])==week(time.time())
                and last['result'].endswith(('已领取，已回大厅','已领过，已回大厅')))


def _publish_week(ctx):
    notify=getattr(ctx,'on_update',None)
    if notify:
        # 与当前账号无体力变化时的仪表盘通知同路，分身只传本次连接的匿名槽位。
        notify('dashboard',(ctx._menu_owner,None,None))


def _read_week(ctx,*,above=None):
    """只复用本次回厅已实读的进度。回厅尚未更新时先补读，不按固定分值估算。"""
    from modules.management.resources.readings import week
    from modules.recovery import retrying,incidents
    j=ctx.journal
    def valid(pair):
        return bool(pair and pair[1]==weekly_plan.HOTEL_LIMIT and
                    (above is None or pair[0]>above or pair[0]==weekly_plan.HOTEL_LIMIT))
    pair=ctx.hotel_week if ctx.hotel_lobby_round==j.rounds else None
    if not pair:
        pair=lobby.progress(ctx,arrived=True,frame=ctx.hotel_last_frame)
    if not valid(pair):
        incidents.signal(ctx,'read',frame=ctx.hotel_last_frame,expected='旅馆本周功绩')
        for _ in retrying.read_rounds(ctx,deadline=ctx.end,report=False):
            frame=ctx.diagnostic_frame()
            if lobby.theme_mark(frame):
                pair=lobby.weekly(frame)
                if valid(pair):
                    ctx.hotel_week=pair
                    ctx.hotel_score_stamp=int(time.time())
                    break
    insist(valid(pair) and not j.active and not j.pending and ctx.hotel_window_ok(),
           '本号周进度还没有更新，不能重复开局')
    stamp=getattr(ctx,'hotel_score_stamp',None) or int(time.time())
    insist(week(stamp)==ctx.hotel_game_week==week(time.time()),'游戏周已切换，本次记录不跨周')
    if getattr(ctx,'hotel_saved_score',None)!=pair[0]:
        weekly_plan.record_hotel_week(ctx._menu_owner,pair[0],stamp)
        ctx.hotel_saved_score=pair[0]
        _publish_week(ctx)
    return pair[0]


def _end_incompatible(ctx,goal,*,at_detail=False):
    """由公共纠错结束确实不能沿用的同号旧档。临时缺图或进度未清不进入此处。"""
    from modules.hotel import hotel_defeat
    j=ctx.journal
    insist(not j.pending and not j.interposed and not j.deferred() and not j.relocation
           and not j.broken and not getattr(ctx,'hotel_retire_used',False) and ctx.hotel_window_ok(),
           '原单仍待核实，不重复结束')
    if not at_detail:
        insist(j.active and active_goal(j)==goal,'旧局档位与本号登记不一致')
        city.lookup(ctx)
    ctx.hotel_dispatch=ctx.hotel_dispatch_epoch=None
    ctx.hotel_retire_goal=goal
    insist(hotel_defeat.retire_guest(ctx,goal) and not j.active and not j.pending
           and ctx.hotel_lobby_round==j.rounds,'原局尚未实际结束，暂不重新登记')
    j.continuing=False
    ctx.hotel_old_goal=None
    ctx.note('已结束同号旧档，按当前选择重新开始')


def _another(ctx):
    """从已核实的大厅开始下一局，撤销上一局瞬时证据，保留当次总预算及真实回执。"""
    j=ctx.journal
    ctx.check()
    insist(ctx.hotel_lobby_round==j.rounds and not j.active and not j.pending and not j.broken
           and not j.deferred() and not j.interposed and ctx.hotel_window_ok(),
           '回厅状态未清，先核对本局结果')
    ctx.hotel_checked_win=ctx.hotel_prize_summary=ctx.hotel_order_scope=ctx.hotel_books_done=None
    ctx.hotel_resuming_glass=ctx.hotel_resuming_pause=None
    ctx.hotel_life=ctx.hotel_supplied=ctx.hotel_choice=ctx.hotel_encounter=None
    ctx.hotel_door_origin=ctx.hotel_blank=ctx.hotel_last_mark=None
    ctx.hotel_survey=ctx.hotel_last_track=ctx.hotel_stationary=ctx.hotel_blockage=None
    ctx.hotel_side_checked=ctx.hotel_offer_marks=ctx.hotel_group_logged=None
    ctx.hotel_far=ctx.hotel_glass_ready=ctx.hotel_glass_step=None
    ctx.hotel_inspected=ctx.hotel_failure=ctx.hotel_week=ctx.hotel_lobby_round=None
    ctx.hotel_dispatch=ctx.hotel_dispatch_epoch=None
    ctx.hotel_slow=False


def _run_order(ctx,settings,mode,continuing):
    """每局以真实结算、当前周分或本次实领总量推进，同页不重复发起奖励或登记。"""
    from modules.hotel import hotel_incentive
    j=ctx.journal
    if ctx.hotel_week_recovery:
        if not getattr(ctx,'hotel_weekly_page',None):
            # 未清原单不经普通进城动作盖写。
            insist(False,'原周报尚有回执，需在原周报或实收页面复核')
        outcome=lobby.resume_weekly(ctx)
        ctx.hotel_score_stamp=int(time.time())
        _read_week(ctx)
        return '每周报酬 · '+outcome,False
    started=j.rounds
    previous=None
    first=True
    daily=hasattr(ctx,'_daily_hotel_row')
    while True:
        ctx.check()
        old_claims=len(ctx.hotel_claims)
        result,failed=(_work(ctx,mode,continuing) if first else _challenge(ctx,mode))
        first=False
        if failed or ctx.hotel_skipped or mode=='自动推关':
            return result,failed
        if settings.hotel_weekly:
            if previous is None:
                previous=getattr(ctx,'hotel_week_start',None)
            points=_read_week(ctx,above=previous)
            if points==weekly_plan.HOTEL_LIMIT:
                if ctx.hotel_weekly_claim:
                    result=lobby.collect_weekly(ctx)
                    _publish_week(ctx)
                else:
                    result='未勾选自动领奖'
                return f'本周 {points}/3000 · {result}',False
            ctx.note(f'旅馆本周 {points}/3000 · 本次已完成 {j.rounds-started} 局')
            # 今日计划先完成本局实收记账，再决定下一次分配。纯刷分不退出大厅。
            if daily and len(ctx.hotel_claims)>old_claims:
                return f'本周 {points}/3000 · 已领取启示',False
            previous=points
            if ctx.hotel_energy_short or hotel_incentive.remaining(ctx)<60:
                ctx.hotel_goal=Goal('辉煌岁月',1)
                ctx.hotel_target=1
                ctx.hotel_books=()
                ctx.hotel_claim_energy=False
        elif daily or not hotel_incentive.enabled(ctx):
            return result,False
        elif len(ctx.hotel_claims)==old_claims:
            ctx.note('本局未见可领取的启示，保留未使用的体力')
            return result,False
        _another(ctx)


def run(ctx,settings,*,reward_observer=None,completion=None):
    """仅在本次指定单局回调 reward_observer(类别,只读局部帧)。不采用回调返回值授权输入。"""
    from modules.hotel.hotel_session import report
    phase=ctx.phase
    previous_observer=getattr(ctx,'hotel_reward_observer',None)
    token=None
    failed_here=False
    try:
        insist(type(ctx) is HotelController,'旅馆必须使用主任务创建的专用控制器')
        from modules.hotel.hotel_pointer import reset_controls
        reset_controls()
        token=view.bind(ctx)
        mode,continuing=_enter(ctx,settings)
        if reward_observer is not None:
            ctx.hotel_reward_observer=reward_observer
        if ctx.hotel_done_without_entry:
            return WEEK_DONE
        result,failed=_run_order(ctx,settings,mode,continuing)
        if ctx.hotel_claims and (not ctx.hotel_prize_summary or ctx.hotel_prize_summary not in result
                                 or any(line<=ctx.journal.begin for _,_,line in ctx.hotel_claims)):
            result+=f" · 本次领取启示消耗 {sum(x[1] for x in ctx.hotel_claims)} 点体力"
        # 没进大厅的日常由原来的待办页交回主菜单，不发离厅键，也不伪造离厅记录。
        if ctx.hotel_skipped!=city.NO_TAB:
            _exit(ctx,completion=completion,result=None if failed else result)
        ctx.check()
        if failed:
            # 已退出但战败、核验未达标或只核补位。仍按正式流程回主菜单，保持非成功终态。
            from modules.session.navigation import menu_return
            ctx.note('旅馆未达标 · '+result)
            menu_return.finish(ctx,stage=ctx.party_stage)
            ctx.check()
            ctx._menu_preserved='旅馆已退出并返回主菜单，当次目标未全部达成'
            raise RuntimeError(ctx._menu_preserved)
        return '希尔伯特旅馆 · '+result
    except desktop.Stopped:
        failed_here=True
        raise
    except Exception as error:
        failed_here=True
        # 先把首错交给公共层。保留原单，不允许外层恢复整条任务或重复登记。
        report(ctx,error)
        # 未决单、插入步骤和破损状态仍随 journal 交给公共 protect 判定。不要预填“保留”
        # 盖掉未知异常的分类。旅馆调度已禁止整项断线重放，已确认的非成功终态沿用上面的说明。
        raise
    finally:
        try:
            try:
                clicks.cancel_retry(ctx)
            finally:
                if token is not None:
                    try:
                        ctx.hotel_action=ctx.hotel_retrying=ctx.hotel_delivery_scope=None
                        ctx.hotel_resuming_glass=ctx.hotel_resuming_pause=None
                        ctx.hotel_permit=ctx.hotel_bound=None
                        reset_controls()
                    finally:
                        view.unbind(token)
        except Exception as error:
            report(ctx,error)
            if not vars(ctx).get('_menu_preserved'):
                ctx._menu_preserved='旅馆收尾异常，已撤销许可，保留原进度'
            # 收尾故障已经单独留证。已有异常时继续上交最初原因，急停始终优先。
            if not failed_here or isinstance(error,desktop.Stopped):
                raise
        finally:
            # 清理操作许可时保留本步首错位置，避免日志退回上一个模块。
            if not failed_here:
                ctx.phase=phase
            ctx.hotel_reward_observer=previous_observer
            ctx.hotel_last_frame=ctx.hotel_judgment_frame=None
