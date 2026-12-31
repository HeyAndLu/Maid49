"""今日计划的咖啡行程。只消费本次核实的行程，当日中断不自动续刷。"""
from dataclasses import dataclass
from datetime import date
import time

from modules.coffee import barista
from modules.coffee.coffee_clicks import coffee_entry
from modules.session.navigation import activities, affairs
from modules.session.navigation import menu_return
from modules.coffee import coffee_series
from modules.management.resources import energy_clock
from modules.daily_rewards import footprints
from modules.management.resources import receipts
from modules.control.vision import vision
from modules.recovery import incidents, retrying


# 补活跃固定按关号 1、3 各一场。国服实测价分别为 4 和 6，任何改价均停止。
_BOOST=(1,3)
_LIMIT=10
_CAPACITY=300
# 每关只使用日常营业已有的标价和操作。最多按入场 300 点、最低价 4 点排 75 场。
_PRICES=barista.OBSERVED_PRICES


@dataclass(repr=False)
class _Run:
    """保留本次任务的原窗口、绑定会话、账号、游戏日和模式。后续字段仅随本次选关和回执更新。"""
    game:object
    session:object
    owner:str
    day:date
    mode:str
    prior:tuple|None
    window_epoch:int
    budget:int=0
    route:tuple=()
    settled:int=0
    spent:int=0
    shot:barista._Listing|None=None
    epoch:int|None=None
    ticket:receipts.Ticket|None=None
    hub_balance:int|None=None


def active(ctx):
    """给输入看护判断 ctx 是否仍在同一今日计划的咖啡分支，返回布尔值，本身不授权扣费。"""
    run=vars(ctx).get("_daily_coffee")
    return bool(isinstance(run,_Run) and ctx.task_id=="daily_plan" and ctx.paid is True
                and vars(ctx).get("_watch") is not None and run.session.plan is not None
                and ctx.same_window_after_shift(run.game,run.window_epoch) and ctx.energy_session is run.session
                and run.session.profile in energy_clock.TRACKED and run.session.key==ctx.ledger.owner==run.owner
                and run.mode in ("boost","drain") and run.session.plan.travel==run.mode)


def _record(run):
    """读本号的游戏日、模式、票号和金额。旧行仅用于防重，不从中恢复本轮余额或已付额。"""
    row=run.session.book.db.execute(
        "SELECT day,mode,stamp,spent FROM daily_coffee WHERE profile=?",(run.owner,)).fetchone()
    if row:
        day,mode,stamp,spent=row
        # 收据编号为纳秒。按同一个国服凌晨四点日界线交叉核对，时钟回退不能重获额度。
        if (type(stamp) is not int or stamp<=0 or type(spent) is not int
                or not 0<=spent<=_CAPACITY or mode not in ("boost","boost_done","drain")
                or day!=energy_clock.day(stamp//1_000_000_000).isoformat() or day>run.day.isoformat()
                or mode=="boost_done" and spent!=_LIMIT):
            raise RuntimeError("今日咖啡行程记录异常或时钟回退，未追加开局")
    return row


def _write(run,row):
    """将本号的旧记录换成 row。独立提交并回读后才允许返回，不在外层未提交的事务中发出消费。"""
    book=run.session.book
    if not book.persistent or book.db.in_transaction or book._observing:
        raise RuntimeError("本号行程记录暂时不能独立保存，停止开局")
    with book.observation():
        # 每次都比较前一笔。其他进程已占额时不能用旧快照再开，即使同号金额碰巧相同。
        if _record(run)!=run.prior:
            raise RuntimeError("本号今日行程记录已变化，停止开局")
        book.db.execute("""INSERT INTO daily_coffee(profile,day,mode,stamp,spent) VALUES(?,?,?,?,?)
                        ON CONFLICT(profile) DO UPDATE SET day=excluded.day, mode=excluded.mode,
                        stamp=excluded.stamp, spent=excluded.spent""",(run.owner,*row))
    if _record(run)!=row:
        raise RuntimeError("本号行程占额未核实，禁止重试")
    run.prior=row


def _kind(shot):
    """根据同帧选择和星数返回票种。只有已三星的第七关可以尝试五杯速刷。"""
    return "fast" if shot.selected==6 and shot.levels[6]==3 else "coffee"


def _reservation(run,token):
    """开局只换本日防重票号，金额沿用本轮已核实的支出。首笔未领时为零。"""
    return run.day.isoformat(),run.mode,token.stamp,run.spent


def reserve_again(ctx,original,shot):
    """仅复用本轮已核实未扣的同一占额。保留旧行，直到新票临按时以原金额原子替换票号。"""
    run=ctx._daily_coffee
    if (not active(ctx) or run.ticket is not original or vars(ctx).get("_coffee_failed_closed") is not original
            or not ctx.same_window_after_shift(run.game,run.window_epoch) or run.day!=energy_clock.day(int(time.time()))
            or run.settled>=len(run.route) or run.route[run.settled]!=original.level
            or not run.shot or run.shot.levels!=shot.levels or _kind(shot)!=original.name
            or run.prior!=_reservation(run,original)
            or _record(run)!=run.prior or run.spent+original.cost>run.budget):
        raise RuntimeError("今日计划占额、关号或游戏日变化，未重开")
    run.ticket=None
    run.shot,run.epoch=shot,ctx.focus_epoch



def check(ctx,token,*,commit=False):
    """校验 ctx 本轮选关与 token。仅按下前 commit=True 时占额，合格返回 True，否则抛错。"""
    if (type(commit) is not bool or not active(ctx) or ctx.phase!="coffee_start"
            or not isinstance(token,receipts.Ticket)):
        raise RuntimeError("今日咖啡没有对应的营业计划，未开局")
    run=ctx._daily_coffee
    shot=run.shot
    # 签发时尚没有 _payment。签发后只接受同一对象，切窗再回来的旧报价也要作废。
    if (not shot or run.settled>=len(run.route) or token.owner!=run.owner or run.epoch!=ctx.focus_epoch
            or ctx.focus_pending.is_set() or run.day!=energy_clock.day(int(time.time()))
            or run.day!=energy_clock.day(token.stamp//1_000_000_000)
            or token.name!=_kind(shot) or token.level!=run.route[run.settled]
            or shot.selected!=token.level-1 or shot.tag!=barista.DAILY
            or not shot.quote or shot.quote[0]!=token.cost or token.cost!=_PRICES[token.level-1]
            or not token.cost<=shot.quote[1]<=_CAPACITY or token.cost+run.spent>run.budget
            or run.budget>_CAPACITY
            or run.prior and token.stamp<=run.prior[2]):
        raise RuntimeError("今日咖啡的账号、游戏日、关卡或余额与本次授权不符")
    if run.mode=="boost" and (run.route!=_BOOST or run.budget!=_LIMIT or len(shot.levels)<3
                              or shot.quote[1]<_LIMIT-run.spent):
        raise RuntimeError("补活跃仅限第一、三关各一次，总计十点")
    if run.ticket is None:
        # 只允许 receipts.begin 的无待结状态绑定新凭据，不能在提交路径临时创建。
        if commit or any(vars(ctx).get(k) is not None for k in ("_payment","_reward_quote","coffee_ticket")):
            raise RuntimeError("今日咖啡未独立签发本次报价")
        run.ticket=token
    elif (token is not run.ticket or token is not ctx._payment or token is not ctx._reward_quote
          or token is not ctx.coffee_ticket or ctx._sent is not False or ctx._quote_epoch!=run.epoch
          or not shot.agrees(vars(ctx).get("_coffee_listing"))):
        raise RuntimeError("今日咖啡报价已失效，未再次开局")
    if commit:
        # 仍在临按前锁住本号本日的这张票。未收到付款凭据时不增加已付金额。
        _write(run,_reservation(run,token))
        if run.day!=energy_clock.day(int(time.time())) or ctx.focus_epoch!=run.epoch or ctx.focus_pending.is_set():
            raise RuntimeError("行程占额后发生换日或切窗，未重复操作")
    return True


def _drain(levels,budget):
    """按开放星级与入场额度返回可执行关号。先最小化余数，再最少场次，同价优先低关。"""
    # 每个金额只保留一条最短路线。逆序尝试价格使同场次优先第七关，
    # 但例如 30 点能选两场 15 点，就不会先花 20 点再拆成 6 点和 4 点。
    by_price={}
    for level in range(1,len(levels)+1):
        by_price.setdefault(_PRICES[level-1],level)
    choices=sorted(by_price.items(),reverse=True)
    routes=[()]+[None]*budget
    for value in range(1,budget+1):
        for price,level in choices:
            if price<=value and (tail:=routes[value-price]) is not None:
                if routes[value] is None or len(tail)+1<len(routes[value]):
                    routes[value]=(level,*tail)
    return next(route for route in reversed(routes) if route is not None)


def _quote(ctx,run,level):
    """只选择本关并按本次原价和当前实读行程核实可用额度。"""
    ctx.check()
    shot=barista.select(ctx,"daily",level)
    if (not shot or shot.selected!=level-1 or not shot.quote or shot.quote[0]!=_PRICES[level-1]
            or shot.quote[1]<shot.quote[0]):
        raise RuntimeError("关卡、报价未核实或当前行程不足，未开局")
    if run.mode=="boost" and (len(shot.levels)<3 or shot.quote[1]<_LIMIT-run.spent):
        raise RuntimeError("第一、三关未同时开放或行程不足本次剩余额度，未开局")
    return shot


def _round(ctx,run,level):
    """实付且回到原关返回真。明确未达标、未扣点且已回列表返回假。其他未明结果不推进场次。"""
    shot=_quote(ctx,run,level)
    amount=shot.quote[0]
    if amount>run.budget-run.spent:
        raise RuntimeError("本轮剩余额度不足，未开局")
    fast=_kind(shot)=="fast"
    mode="fast" if fast else "daily"
    ctx.log(f"咖啡第 {level} 关 · {'五杯速刷' if fast else '日常营业'} · "
            f"本局 {amount} 点")
    # 单次授权不沿用上一局的对象或报价。在开始按钮前还会重读高亮、报价、余额、账号与落点。
    run.shot,run.epoch=shot,ctx.focus_epoch
    ctx.coffee_cost=amount
    try:
        reason=barista._start(ctx,mode,None if fast else level,amount,selected=shot)
    finally:
        ctx.coffee_cost=None
    token=run.ticket
    if (reason or not token or token is not ctx.coffee_ticket or token is not ctx._payment
            or ctx._sent is not True or run.prior!=_reservation(run,token)
            or token not in ctx.ledger.pending()):
        raise RuntimeError("咖啡开局与本轮占额不符，保留记录，未重试")
    ctx.phase="coffee_play"
    result=barista._play(ctx,mode,False)
    ctx.log(result)
    token=run.ticket
    if not token or token.level!=level or token.cost!=amount or token.name!=_kind(shot):
        raise RuntimeError("本局与今日原关报价不一致，停止后续营业")
    if (result==barista.UNMET and vars(ctx).get("_coffee_failed_closed") is token and active(ctx)
            and run.prior==_reservation(run,token) and token.stamp not in ctx.run_record.pending
            and ctx.coffee_ticket is None and ctx._payment is None and vars(ctx).get("_coffee_delivered") is None
            and token not in ctx.ledger.pending() and token.owner==run.owner and _record(run)==run.prior):
        # 末局失败只保留本次占额，实际行程仍按之前的成功局统计。
        ctx.check()
        ctx.ledger.require_clear(("coffee",))
        run.shot=run.epoch=run.ticket=None
        return False
    if (ctx.coffee_ticket is not None or not active(ctx) or run.ticket is not token
            or ctx.focus_pending.is_set() or run.prior!=_reservation(run,token)
            or not receipts.coffee_settled(ctx,token) or run.spent+token.cost>run.budget):
        raise RuntimeError("本局未确认领取，停止后续营业")
    # 按本张已到账原票计费。未退回列表时也不丢掉这笔实付，后续局数仍须等返回后再推进。
    ctx.check()
    _write(run,(run.day.isoformat(),run.mode,token.stamp,run.spent+token.cost))
    run.spent+=token.cost
    levels=coffee_series._back_to_list(ctx,level)
    ctx.check()
    if (not levels or not active(ctx) or ctx.coffee_ticket is not None or ctx._payment is not None
            or ctx._sent is not True or token in ctx.ledger.pending()):
        raise RuntimeError("本局行程或返回列表尚未核实，保留现场，停止后续营业")
    if not receipts.coffee_settled(ctx,token) or _record(run)!=run.prior:
        raise RuntimeError("未找到本局行程回执，不再开局")
    ctx.ledger.require_clear(("coffee",))
    run.settled+=1
    run.shot=run.epoch=run.ticket=None
    ctx.log(f"咖啡第 {level} 关已核账 · 本局 {amount} 点行程")
    return True


def _entry_owner(ctx,session,owner,*,menu=None,frame=None):
    """核号期间只承接原窗纯平移。漫游只复核原活跃，工坊只复核同一关和实价，不发导航输入。"""
    game,epoch,phase,sent=ctx.game,ctx.focus_epoch,ctx.phase,ctx.delivered
    def verify():
        ctx.check()
        if (not ctx.same_read_scope(game,epoch) or ctx.phase!=phase or ctx.delivered!=sent
                or ctx.task_id!="daily_plan" or ctx.energy_session is not session
                or session.key!=owner or ctx.ledger.owner!=owner or ctx.ledger.pending()
                or vars(ctx).get("coffee_ticket") is not None or vars(ctx).get("_payment") is not None or ctx._committing):
            raise RuntimeError("入场核号期间窗口、账号或待核记录变化，未进入咖啡")
    verify()
    if session.verify_account(ctx)!=owner:
        raise RuntimeError("营业前账号与今日计划不符，未开局")
    verify()
    if ctx.game is game and ctx.focus_epoch==epoch and (menu is None or frame is ctx._frame):
        return menu.quote[1] if menu else None
    incidents.signal(ctx,"motion",frame=frame,sent_count=0)
    previous=None
    for image in retrying.pairs(ctx,deadline=ctx.end):
        verify()
        if image is None or image is not ctx._frame or not ctx.same_window_after_shift(game,epoch):
            previous=None
            continue
        view=vision.recognized(image).safe()
        if view.blocking_notice():
            raise RuntimeError("营业前原页面有其他提示，未继续")
        if menu is None:
            current=footprints.read(image,view)
            if current is not None and current!=ctx.activity_result:
                raise RuntimeError("同窗移动后漫游活跃或足迹已变化，未进入咖啡")
        else:
            try:
                current=barista._listing(view,image,"daily",view_only=True)
            except barista.ListingMoving:
                current=None
            if current and current.quote:
                if (current.selected!=menu.selected or current.levels!=menu.levels
                        or current.name!=menu.level_name or current.quote[0]!=menu.quote[0]):
                    raise RuntimeError("同窗移动后营业关名、选中行或实价已变化，未开局")
                current=current.quote
            else:
                current=None
        if current is None:
            incidents.signal(ctx,"read",frame=image,sent_count=0)
            previous=None
            continue
        if previous is None:
            previous=current
            continue
        if previous!=current:
            incidents.signal(ctx,"unstable",frame=image,sent_count=0)
            previous=None
            continue
        if session.verify_account(ctx)!=owner:
            raise RuntimeError("同窗移动后账号未核实，未进入咖啡")
        verify()
        if image is ctx._frame and ctx.frame_epoch==ctx.focus_epoch:
            return current[1] if menu else None
        previous=None
    raise RuntimeError("同窗移动后未重新核实原页和账号，未开局")


def _visit(ctx,run):
    """从刚核号的主菜单进入咖啡，沿用本次行程上限。营业中途不切回主菜单。"""
    def no_route(image):
        """只在城中动向已读到全额栏且连最低单价都不足时省掉传送。疑似漏位继续查工坊。"""
        if (not active(ctx) or image is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch
                or ctx.focus_pending.is_set() or vars(ctx).get("coffee_ticket") is not None):
            return False
        # 城中动向右上角行程在 1080p 的区域，与商店同为 /300，邻侧有券标。
        raw=vision.local_value(image,((1619,37,1733,88),(1627,40,1727,85)),
                               r"(?:0|[1-9][0-9]{0,2})[/／]300",min_score=.71,
                               require_bounds=True,meter_icon=True)
        if not raw:
            ctx.log("城中动向行程未显示完整，沿原路径进店核实")
            return False
        amount=int(raw.replace("／","/").split("/")[0])
        minimum=_LIMIT if run.mode=="boost" else min(_PRICES)
        if amount>=minimum:
            return False
        run.hub_balance=amount
        return True
    menu,frame=activities.prepare(ctx,"coffee",skip_at_hub=no_route)
    if menu is None and run.hub_balance is not None:
        return f"城中动向实读行程 {run.hub_balance}/{_CAPACITY}，不足本次安排，直接返回。未传送、未开局"
    if menu.tag!="营业列表" or not menu.levels or not menu.quote:
        raise RuntimeError("未核实开放关卡和行程余额，未开局")
    # 活动入口已双帧核实高亮、价签与余额。核号期间发生平移时整组重读，绝不重走导航。
    balance=_entry_owner(ctx,run.session,run.owner,menu=menu,frame=frame)
    if (not active(ctx) or type(balance) is not int or not 0<=balance<=_CAPACITY
            or run.day!=energy_clock.day(int(time.time()))):
        raise RuntimeError("未核实本号本日的入场行程，未开局")
    if run.mode=="boost":
        if len(menu.levels)<3 or balance<_LIMIT:
            return "第 1、3 关需同时开放且当前行程至少 10 点，未使用行程"
        run.budget,run.route=_LIMIT,_BOOST
        # 开第一局之前先看第三关。第一关由下方本场再选，避免仅凭开放状态花了第一笔才发现第三关改价。
        _quote(ctx,run,3)
    else:
        run.budget=balance
        run.route=_drain(menu.levels,run.budget)
    ctx.log(f"工坊实读行程 {balance}/{_CAPACITY} · 今日咖啡安排 {len(run.route)} 局，每局按本关实价核实")
    for level in run.route:
        ctx.check()
        if run.day!=energy_clock.day(int(time.time())):
            return f"已换日，停止后续营业，本轮已核账 {run.spent} 点行程"
        if not _round(ctx,run,level):
            return f"咖啡第 {level} 关未达标，本局未扣点，不重打或转刷。本轮实用 {run.spent} 点，返回核对活跃"
    if run.mode=="boost":
        # 只有两个回执完整时才允许另一次明确选择清空行程。中途停止不放行补扣或自动切换。
        _write(run,(run.day.isoformat(),"boost_done",run.prior[2],run.spent))
        return "咖啡第 1、3 关各一次，已核账 10 点行程，今日不再补活跃"
    return f"咖啡 {run.settled} 局，已核账 {run.spent} 点"


@coffee_entry
def run(ctx,mode,day):
    """返回结果文字及是否发生真实营业。只读余额和退出工坊不改变漫游进度。"""
    if mode=="off":
        return "未安排咖啡行程",False
    ctx.check()
    session=vars(ctx).get("energy_session")
    if (mode not in ("boost","drain") or ctx.task_id!="daily_plan" or ctx.paid is not True
            or not session or session.profile not in energy_clock.TRACKED or not session.key
            or not session.plan or session.plan.travel!=mode or ctx.ledger.owner!=session.key
            or not vars(ctx).get("_watch") or ctx.coffee_cost is not None
            or any(vars(ctx).get(k) is not None for k in ("coffee_ticket","_daily_coffee","_payment","_reward_quote"))):
        raise RuntimeError("未确认本轮独立的咖啡授权，未开局")
    if day!=energy_clock.day(int(time.time())):
        return "已换日，不使用上轮咖啡额度",False
    meter=vars(ctx).get("activity_result")
    daily=session.book.daily(session.key)
    if (not isinstance(meter,footprints.Meter) or meter.ready or not daily
            or daily.meter!=meter or energy_clock.day(daily.stamp)!=day):
        raise RuntimeError("今日活跃与当前账号未对应，未开局")
    if mode=="boost" and meter.score>=footprints.GOAL:
        return "活跃已达标，不使用行程",False
    # 先在原漫游页确认本次身份。历史数据库读数相同也不能弥补本次读号失败。
    _entry_owner(ctx,session,ctx.ledger.owner)
    epoch=ctx.focus_epoch
    ctx.ledger.require_clear(("coffee",))
    state=_Run(ctx.game,session,session.key,day,mode,None,epoch)
    state.prior=_record(state)
    # 用户再次明确安排清空时，用当下可用行程。旧局失败记录不能阻止入场，未结票仍由总账独立拦截。
    if mode=="boost" and state.prior and state.prior[0]==day.isoformat():
        return "本日已安排过补活跃，本次不重复安排",False
    # 先保留漫游原号复核，再在主菜单核一次。交接完成前不启用营业权限。
    menu_return.handoff(ctx)
    if energy_clock.day(int(time.time()))!=day:
        raise RuntimeError("交接期间已换日，未开始营业")
    ctx.ledger.require_clear(("coffee",))
    ctx._daily_coffee=state
    try:
        result=_visit(ctx,state)
        # 只有正常完成、无需开局或明确失败且已退回原列表才可以离店。未知弹窗、F9 和待核对保留原处。
        ctx.check()
        if not active(ctx) or vars(ctx).get("coffee_ticket") is not None:
            raise RuntimeError("咖啡归属或收据尚未确认，未退出当前画面")
        if state.hub_balance is not None:
            # 没有进入工坊。交由日常的统一收尾从城中动向退层，不重复进待办。
            ctx.phase="daily"
            return result,False
        action,button,data=affairs.wait(ctx,("coffee_back",))
        # 列表返回由导航临按复核后只发一次 Esc。只观测专用离店询问或已回城证据。
        from modules.recovery import clicks
        before=ctx.delivered
        try:
            affairs.send(ctx,action,button,data)
        except RuntimeError as exc:
            clicks.failed(ctx,"back",error=exc,pending=ctx.delivered!=before)
            raise
        if ctx.delivered!=before+1:
            clicks.failed(ctx,"back",action="退出",pending=True)
            raise RuntimeError("返回列表的 Esc 回执不明，未多按")
        from modules.coffee import coffee_targets
        coffee_targets.return_city(ctx)
        ctx.phase="daily"
        return result,state.settled>0 or state.ticket is not None
    finally:
        # 中断只撤销临时授权，保留可能已发送的凭据和持久占额。
        ctx._daily_coffee=None
