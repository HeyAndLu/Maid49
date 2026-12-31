"""独立一局入口。只用已授权的同一批、同一窗口与实际进度，结清本局即退出。"""
import time
from modules.hotel.hotel_session import insist
from modules.hotel.hotel_actions import stable
from modules.hotel import hotel_doors as doors
from modules.hotel import hotel_battle as battle

def supply_room(j,index):
    """只有本局确实从补给门进入当前房时，接管本房的商店与果盘。无关的旧局记录在开局处截断。"""
    arrival=j.arrival(index) if index and index>1 else None
    return bool(arrival and arrival['step'].split('_',2)[2] in doors.SERVICES)

def go_door(ctx,index):
    """查找同墙门牌，盯住选定目标前进。丢门时仅在有同房步行记录后退找图标。"""
    j=ctx.journal
    if supply_room(j,index) and getattr(ctx,'hotel_supplied',None)!=(j.rounds,index):
        from modules.hotel.hotel_shop import visit
        visit(ctx,index)
    # 补给完成才开始算找门。原地纠错与重读共用同一房计时，程序换批后只记录本段，不拼接两次实测。
    previous=getattr(ctx,'hotel_door_origin',None)
    if not previous or previous[:2]!=(j.rounds,index):
        ctx.hotel_door_origin=(j.rounds,index,time.monotonic(),j.seq,ctx.focus_waited)
        ctx.hotel_stride_time=0.
    recovered=None
    # 门名遮挡时多次转镜可能耗尽重试。后撤找回门牌后仍需保留绕障机会。
    # 转镜重读和行走后纠偏各最多四次，另有一次实际尝试。先查余次再动作，刚找回的门牌可立即使用。
    sights=obstacles=0
    unsent=0
    for _ in range(9):
        ctx.check()
        # 从本房开始找门时就计时，换房、换焦点或新移动后按新的回执重新算。
        if j.prior and not j.pending:
            scope=(j.begin,index,j.prior['n'],ctx.focus_epoch)
            stall=getattr(ctx,'hotel_door_stall',None)
            if not stall or stall[0]!=scope:
                ctx.hotel_door_stall=(scope,time.monotonic()-ctx.focus_waited,0)
        observed=None
        try:
            # 后退时已双帧重取同一面门墙。接回当场动作，不重复整面搜索，临按仍需新帧。
            observed=recovered or doors.locate_wall(ctx)
            recovered=None
            # 后退、横移同样会触发传送，返回空表示上一房已经结束。新房必须重新分流服务或战斗。
            if observed is None or observed[0][0]!=index:
                return
            doors.advance(ctx,observed)
            return
        except RuntimeError as exc:
            from modules.control import desktop,screen_guard
            from modules.hotel.hotel_pages import Switched
            from modules.hotel.hotel_session import report
            if isinstance(exc,(desktop.Stopped,Switched)):
                raise
            # 原目标短暂被遮住是可恢复的门牌漏读。保留原始帧和栈，未知错误仍按异常上报。
            lost=type(exc) is RuntimeError and str(exc) in (
                '同墙门牌位置变化，需重新取证','需要重新寻找门牌','未能复认选中的门牌，未移动')
            report(ctx,exc,code='motion' if isinstance(exc,screen_guard.NavChanged) else 'read' if lost else 'exception')
            from modules.recovery import clicks
            if (type(exc) not in (RuntimeError,screen_guard.NavChanged) or j.broken or j.interposed or clicks.delivery_unknown(ctx)
                    or ctx._committing or ctx._watch.held.active or ctx.hotel_action or not ctx.hotel_window_ok()
                    or ctx._watch.held.channel_failed or ctx._watch.release_error is not None):
                raise
            move=doors.confirmed_motion(j,index)
            # 立柱挡住同一门。旧条件只计算转镜次数，已经迈过步时计数一直为零。
            # 同一房反复失去目标时合并两类证据，并从最近一次真实回执起计无进展时间。
            # 不累计切窗等待。复位、换房或有新移动回执后从新证据开始。
            unsent_move=isinstance(exc,screen_guard.NavChanged)
            if not j.pending and j.active and j.prior and (lost or unsent_move):
                scope=(j.begin,index,j.prior['n'],ctx.focus_epoch)
                now=time.monotonic()-ctx.focus_waited
                stall=getattr(ctx,'hotel_door_stall',None)
                if not stall or stall[0]!=scope:
                    stall=(scope,now,0)
                ctx.hotel_door_stall=(scope,stall[1],stall[2]+1)
                at_shop=(getattr(ctx,'hotel_supplied',None)==(j.rounds,index)
                         and j.in_room(index,'shopdone') and observed and observed[0][0]==index)
                if ((unsent_move and sights>=1 and at_shop) or stall[2]>=2 or now-stall[1]>=30):
                    ctx.hotel_blocked_scan=scope
                    ctx.log(f'第{index}房同一回执下寻门受阻 {stall[2]+1} 次 · {now-stall[1]:.1f} 秒 · 转原房脱困')
            if (lost or unsent_move or type(exc) is RuntimeError and str(exc) in (
                    '同墙出口搜索已到本次限幅，保留当前进度','本轮搜索未找到可用门，保留实际移动记录',
                    '连续两段没有靠近，需要重新确定标志','走近门牌已达到本次步数上限')):
                from modules.hotel.hotel_city import blocked_door,pause_wall
                ctx.check()
                if (blocked_door(j,index,ctx) and not ctx._watch.held.active and ctx.hotel_action is None
                        and pause_wall(ctx,index)):
                    return
            # 双帧位置有变或临发导航凭据过期，只对未发且仍在本房的目标重建。不可沿用旧证明运动。
            if (not j.pending and sights<4 and
                    (isinstance(exc,screen_guard.NavChanged) or str(exc) in
                     ('同墙门牌位置变化，需重新取证',) or
                     # 实测门标转到亮处可能只剩前两字。尚未走动才回同房寻标，已经迈步仍查穿门结果。
                     (str(exc)=='需要重新寻找门牌' and j.last and not move))):
                ctx.check()
                status=stable(ctx,doors.turn_status,seconds=3)
                if status and status[0]==index:
                    sights+=1
                    # 通用输入层已在原位复读三次。门仍可见却没有按下前进键时，改变取景再搜，
                    # 不与实际走过后卡墙混为一谈。按原地纠偏的 435 计数，只转镜两次且方向相反。
                    if (isinstance(exc,screen_guard.NavChanged) and not ctx._watch.held.active and
                            not ctx.focus_pending.is_set() and ctx.hotel_action is None and unsent<2 and
                            observed and observed[0][0]==index):
                        # 仍由原来的同房转镜预算处理起步未发。真实交互或收费提示交回分流。
                        shifted=doors.prompt_turn(ctx,index,None,unsent+1)
                        if shifted:
                            unsent+=1
                            ctx.note(f'第{index}房起步未发 · 实转 {shifted}，重识门牌 {unsent}/2')
                    ctx.note(f'门牌或交互仍在变化 · 重取本房标志 {sights}/4')
                    continue
                raise
            # 只恢复可定位的导航故障。看护、急停、账号、重试和收费异常不由本分支吞掉。
            if (str(exc) not in ('需要重新寻找门牌','未能复认选中的门牌，未移动','连续两段没有靠近，需要重新确定标志',
                                 '同墙门牌位置变化，需重新取证') or j.pending or not move):
                raise
            ctx.check()
            # 踩中门槛后旧房提示可能先稳定两帧，门牌消失时重新分流，禁止在战斗中继续找门或后撤。
            page=None
            if (doors.door_arrival(move,doors.FIGHTS+doors.EVENTS+doors.SERVICES)==index+1
                    and move['result'].endswith('仍在选门')):
                page=stable(ctx,active_page,seconds=3)
                if page==('战斗',0) and doors.delayed_entry(move,index):
                    ctx.note('战斗门延迟切页 · 接续当前战斗')
                    battle.combat(ctx)
                    return
                if page and page[0] in ('礼宾卡','催化剂','纪念品','重塑','空白关闭','实收','额外强化','失败'):
                    return
                if page and page[1]==index+1 and page[0] in ('门','事件','沙漏','进场'):
                    return
                insist(page==('门',index),'原选门指引已变化，等待实际后继')
            insist(obstacles<4,'本房门口持续受阻，保留已核进度')
            obstacles+=1
            ctx.log(f'门口纠偏 {obstacles}/4 · 转镜重取 {sights}/4')
            # 首房已连看数帧：门名还在，图标已超出上沿。复用刚确认同房的现场，
            # 让已有贴顶分支核实门名、实际门墙和动作回执，不多等一轮完整图标再回退。
            if (lost and page==('门',index) and move is j.prior and move['step'].startswith('walk_')
                    and not ctx.focus_pending.is_set() and ctx.hotel_read_epoch==ctx.focus_epoch):
                arrived=doors.clear_top(ctx,index,ctx.hotel_last_frame,move)
                if arrived is not None:
                    if arrived!=index:
                        return
                    continue
            # 选门页刚刚在新帧上核实过。就在原图补读门标，缺失交给新帧扫墙，不再原地等一次超时。
            if (lost and page==('门',index) and move is j.prior and not ctx.focus_pending.is_set()
                    and ctx.hotel_read_epoch==ctx.focus_epoch):
                again=doors.current(ctx.hotel_last_frame)
            else:
                again=stable(ctx,doors.current,seconds=.8,frames=1)
            if again and again[0][0]==index and doors.pick(index,again[1]):
                recovered=doors.survey(ctx,again)
            else:
                recovered=doors.reacquire(ctx)
                if recovered is None:
                    return
    insist(False,'本房门牌暂未稳定，保留已核进度')

def active_page(frame):
    """为旧单步导航提供兼容的类型和房号，识别始终走同一个入口。"""
    from modules.hotel.hotel_pages import identify
    seen=identify(frame)
    return (seen.kind,seen.room) if seen else None

def can_relocate(ctx):
    """动作已落账或尚未开始时允许重新读现场。未决动作仍只能核对真实结果。"""
    from modules.recovery import clicks
    j=ctx.journal
    ctx.check()
    return bool(ctx.hotel_action is None and ctx.hotel_window_ok() and not ctx._watch.held.active
                and not ctx._committing and not clicks.delivery_unknown(ctx)
                and not ctx._watch.held.channel_failed and ctx._watch.release_error is None
                and not (j.broken or j.interposed or j.deferred())
                and (not j.pending or j.pending_send and j.pending_send['step']==j.pending))


def retry_stage(ctx,attempt):
    """外层已完成本次分类，原局只补读页面，绝不重放已发送动作。"""
    j=ctx.journal
    if not can_relocate(ctx):
        return False
    ctx._watch.discard()
    from modules.recovery import retrying
    token=(j.rounds,(j.pending_send or j.prior or {}).get('n'),ctx.focus_epoch)
    if getattr(ctx,'hotel_read_issue',None)==token:
        attempt=max(attempt,getattr(ctx,'hotel_read_try',0))
    ctx.hotel_read_issue=token
    ctx.hotel_read_try=attempt+1
    return retrying.wait_retry(ctx,attempt+1,report=False,deadline=ctx.end)

def execute(ctx,*,allow_new):
    """连续模式和单独续测共用同一页面分派，allow_new 限制新的登记权限。"""
    from modules.hotel.hotel_pages import drive
    return drive(ctx,allow_new=allow_new)

def series_result(ctx,marker,before,index,*,theme='辉煌岁月'):
    """一次只遍历本次出发后的新行。核实大厅、唯一登记与指定档，返回是否真正退房完成。"""
    from collections import Counter
    from modules.hotel.hotel_routes import Goal,active_goal
    j=ctx.journal
    counts=Counter()
    goal=Goal(theme,index)
    label=goal.label
    tier_read=finished=lost=departed=False
    for n in range(marker,j.seq):
        row=j.history[n]
        step,state=row['step'],row['state']
        if step in ('start','checkout','settle'):
            counts[step,state]+=1
            if step!='start':
                departed=True
        if state in ('观察','确认'):
            if step=='lost':
                lost=True
            elif step=='tier' and row['result']==label:
                tier_read=True
            elif step=='checkout' and state=='确认':
                finished=row['result'].startswith('难度 '+goal.rank+' ')
    # 失败也只允许真实发出并核清的一次登记，不能靠多次尝试累加出来。同局只认一种终局。
    ctx.check()
    # 推关在原层级直接升档。真实的回厅与原主题层级是两个不同去向，不能假造大厅验证。
    detail=bool(getattr(ctx,'hotel_pushing',False) and finished and not lost and
                getattr(ctx,'hotel_detail_round',None)==(j.rounds,j.seq,goal.theme))
    insist(not j.pending and not j.active and not j.broken and not j.deferred() and not j.interposed
           and marker>=j.loaded and j.begin>marker and j.rounds==before+1 and (ctx.hotel_lobby_round==j.rounds or detail)
           and not ctx.claim_attempted and ctx.hotel_window_ok() and tier_read and active_goal(j)==goal
           and counts['start','发出']==counts['start','确认']==1,'本局登记、档位或返回大厅未形成唯一回执')
    last=(j.prior or {}).get('step')
    if lost:
        insist(last in ('back_lobby','lost') and not departed,'战败后未核清大厅和登记')
        return False
    insist(last in ('back_lobby','settle') and finished and
           all(counts[name,'发出']==counts[name,'确认']==1 for name in ('checkout','settle')),
           '本局退房或返回大厅未形成唯一回执')
    return True

def journey(ctx):
    """从本批核验的大厅发起一局。程序本身不会循环重新登记。"""
    return execute(ctx,allow_new=True)

def resume(ctx):
    """接续本批未决步骤，不把已确认的退房当成下次开局许可。"""
    return execute(ctx,allow_new=False)


def preview_record(j,rows,tier,room,summary):
    """只在查验报告时比对同局末房的开窗、报价、关窗、回房。返回空代表凭据不符，假代表仅见报价。
    价格和精力取当时游戏内的原单。历史回执不能用来驱动任何输入或限制下次实读。
    """
    import re
    from modules.hotel.hotel_incentive import OPEN,CLOSE
    if (not room or not tier or [(r['step'],r['state']) for r in rows]!=
            [(OPEN,'发出'),(OPEN,'确认'),(CLOSE,'发出'),(CLOSE,'确认')]):
        return None
    opened,seen,closed,back=rows
    begin=j.history[opened['n']-2]
    end=j.history[closed['n']-2]
    if (begin['state']!='准备' or begin['step']!=OPEN or end['state']!='准备' or end['step']!=CLOSE
            or begin['result']!=f'{tier.label} · 只看报价 · 第{room}/{room}房'
            or seen['result']!=summary or end['result']!=summary or back['result']!=f'已回同局第{room}房'):
        return None
    hit=re.fullmatch(rf'第{room}房已核住宿激励报价 · (.+) · 精力 (\d+)/240，(精力不足|精力足够 · [单双]倍领取)，未领取',summary)
    if not hit:
        return None
    costs={}
    for label in hit[1].split('、'):
        price=re.fullmatch(r'([单双]倍领取) (60|120)（(\d+),(\d+)）',label)
        if (not price or price[1] in costs or (price[1],price[2]) not in (('单倍领取','60'),('双倍领取','120'))
                or not 0<int(price[3])<1920 or not 0<int(price[4])<1080):
            return None
        costs[price[1]]=int(price[2])
    if hit[3]=='精力不足':
        return False if int(hit[2])<min(costs.values()) else None
    name=hit[3].removeprefix('精力足够 · ')
    return True if name in costs and int(hit[2])>=costs[name] else None


def acceptance_progress(j,*,after,require_reward=True):
    """默认仍只统计可领取未领取。require_reward=False 另算同档满房、登记和退房均实证的单局。
    两种结果都要真实退出和同一份结算摘要，不能据此授权重开、领取或替旧局结清。
    """
    import re
    from modules.hotel.hotel_routes import GOALS,BY_NAME,BY_LABEL
    from modules.hotel.hotel_checkout import valid_summary,battle_room
    from modules.hotel.hotel_reward_route import STATES
    from modules.hotel.hotel_incentive import STEPS
    insist(type(after) is int and 0<=after<=j.seq,'缺少本批旅馆验收起始序号')
    counts=dict.fromkeys(GOALS,0)
    entry=theme=tier=proof=None
    target=None
    steps=[]
    amount=r'(?:0|\+[0-9]{1,5}|\+[0-9]{1,2},[0-9]{3})'
    scores=rf'(?:(?:每周|会员|积分){amount}(?: (?:会员|积分){amount}){{0,2}}|未读到附加积分)'
    # 准备后明确未发会撤回占用的局号。只数真实登记发出，批次起点之前的局也影响显示序号。
    round_no=sum(j.history[i]['state']=='发出' and j.history[i]['step']=='start' for i in range(after))
    for row in j.history[after:]:
        state,key,text=row['state'],row['step'],row['result']
        if state=='发出' and key=='start':
            round_no+=1
        if state in ('观察','确认') and key=='theme':
            theme=text
            target=row.get('target')
            tier=entry=None
        elif state in ('观察','确认') and key=='tier':
            tier=BY_LABEL.get(text)
        if state=='准备' and key=='start':
            entry=row['n']
            proof=last_battle=checkout=None
            observed_quote=None
            returned=observation=False
            offers=[]
            steps=[]
        if not entry:
            continue
        if key in ('lost','defeat','city_rejoin','manual_gap') or state.startswith('续核'):
            entry=theme=tier=None
            continue
        if key in STEPS and state in ('发出','确认'):
            offers.append(row)
        if key in ('start','checkout','settle','lobby_exit') and state in ('发出','确认'):
            steps.append((key,state))
        if state in ('观察','确认') and not checkout:
            last_battle=battle_room(row) or last_battle
        if state=='发出' and key in ('checkout','settle'):
            # 只采实际发出对应的准备，临按取消的报价或上一笔同名动作都无效。
            prep=j.history[row['n']-2]
            if prep['state']!='准备' or prep['step']!=key:
                entry=None
                continue
            if key=='checkout':
                checkout=prep['result']
            else:
                observation=False
                prefix='只核可领 · '
                proof=prep['result'][len(prefix):] if prep['result'].startswith(prefix) else None
                if not require_reward and prep['result'].startswith('激励观察 · '):
                    observed=prep['result'].removeprefix('激励观察 · ')
                    proof=observed if observed in STATES else None
                    observation=proof is not None
                elif offers and '已核住宿激励报价' in prep['result']:
                    observed_quote=preview_record(j,offers,tier,last_battle,prep['result'])
                    if observed_quote is not None:
                        proof=prep['result']
        if state=='确认' and key=='start' and (not tier or text not in (
                tier.name+' · 已核实首房沙漏',tier.name+' · 已核实开局免费催化剂')):
            entry=None
        if key=='checkout' and state=='确认':
            matched=re.fullmatch(r'难度 ([IV]+) ([1-9]\d?)/\2 结算 '+scores,text)
            if (not matched or not tier or tier.rank!=matched[1] or last_battle!=int(matched[2])
                    or checkout!=tier.name+' '+matched[2]+'/'+matched[2]):
                entry=None
        if key=='settle' and state=='确认' and tier:
            dest,sep,round_text=text.rpartition(' · 已退出第')
            returned=bool(sep and round_text==str(round_no)+'局' and
                          dest in ('希尔伯特旅馆大厅',tier.theme+' · 已回层级',tier.theme+' · 可登记'))
        if key=='lobby_exit' and state=='确认':
            expected=[(k,s) for k in ('start','checkout','settle','lobby_exit') for s in ('发出','确认')]
            # 兼容旧记录结尾重复的「未领取」。新报价本身已包含状态，不追加第二份。
            hit=re.fullmatch(r'已返回(?:城市|主菜单) · 单局核验 ([1-9]\d*) (\S+ [IV]+) · (.+)',text)
            if (steps==expected and hit and hit[1]==str(entry) and tier and theme==tier.theme
                    and target in (None,tier.index) and returned and BY_NAME.get(hit[2])==tier
                    and proof and (hit[3].endswith(' · 未领取') or observed_quote is not None)
                    and hit[3].removesuffix(' · 未领取')==proof
                    and (valid_summary(proof) or observed_quote is True
                         or not require_reward and (observation or observed_quote is False))):
                counts[tier]=min(2,counts[tier]+1)
            entry=theme=tier=None
    return counts
