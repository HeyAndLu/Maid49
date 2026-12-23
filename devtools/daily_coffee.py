"""今日计划的咖啡行程。只消费本次核实的行程，当日中断不自动续刷。"""
from dataclasses import dataclass
from datetime import date
import time

import barista
from devtools import activities, affairs, chores, coffee_series, energy_clock, footprints, receipts, travel_clock


# 补活跃固定按关号 1、3 各一场。国服实测价分别为 4 和 6，任何改价均停止。
_BOOST=(1,3)
_LIMIT=10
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
    budget:int=0
    route:tuple=()
    settled:int=0
    spent:int=0
    shot:barista._Listing|None=None
    epoch:int|None=None
    ticket:receipts.Ticket|None=None


def active(ctx):
    """给输入看护判断 ctx 是否仍在同一今日计划的咖啡分支，返回布尔值，本身不授权扣费。"""
    run=vars(ctx).get("_daily_coffee")
    return bool(isinstance(run,_Run) and ctx.task_id=="daily_plan" and ctx.paid is True
                and vars(ctx).get("_watch") is not None and run.session.plan is not None
                and ctx.game is run.game and ctx.energy_session is run.session
                and run.session.profile==energy_clock.AUTO and run.session.key==ctx.ledger.owner==run.owner
                and run.mode in ("boost","drain") and run.session.plan.travel==run.mode)


def _record(run):
    """读本号最近一次日常行程占额，返回游戏日、模式、票号、占额元组。数据异常禁止覆盖。"""
    row=run.session.book.db.execute(
        "SELECT day,mode,stamp,spent FROM daily_coffee WHERE profile=?",(run.owner,)).fetchone()
    if row:
        day,mode,stamp,spent=row
        # 收据编号为纳秒。按同一个国服凌晨四点日界线交叉核对，时钟回退不能重获额度。
        if (type(stamp) is not int or stamp<=0 or type(spent) is not int
                or not 0<spent<=travel_clock.CAPACITY or mode not in ("boost","boost_done","drain")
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
            or shot.quote!=(token.cost,token.before) or token.cost!=_PRICES[token.level-1]
            or token.cost+run.spent>run.budget or run.budget>travel_clock.CAPACITY
            or run.prior and token.stamp<=run.prior[2]):
        raise RuntimeError("今日咖啡的账号、游戏日、关卡或余额与本次授权不符")
    if run.mode=="boost" and (run.route!=_BOOST or run.budget!=_LIMIT or len(shot.levels)<3
                              or token.before<_LIMIT-run.spent):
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
        # 此记录只表示已占用一次机会。即使随后账本或输入失败，也绝不能凭重启补点。
        _write(run,(run.day.isoformat(),run.mode,token.stamp,run.spent+token.cost))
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


def _quote(ctx,run,level,*,balance=None):
    """只选择 level 并核实报价。可要求与入场余额 balance 相同，返回完整的选关记录。"""
    ctx.check()
    shot=barista.select(ctx,"daily",level)
    if (not shot or shot.selected!=level-1 or not shot.quote or shot.quote[0]!=_PRICES[level-1]
            or balance is not None and shot.quote[1]!=balance):
        raise RuntimeError("关卡、报价或余额已变化，未开局")
    if run.mode=="boost" and (len(shot.levels)<3 or shot.quote[1]<_LIMIT-run.spent):
        raise RuntimeError("第一、三关未同时开放或行程不足本次剩余额度，未开局")
    return shot


def _round(ctx,run,level):
    """实付且回到原关返回真。明确未达标、未扣点且已回列表返回假。其他未明结果不推进场次。"""
    shot=_quote(ctx,run,level)
    amount,balance=shot.quote
    if balance<amount or amount>run.budget-run.spent:
        raise RuntimeError("可用行程或本轮剩余额度不足，未开局")
    fast=_kind(shot)=="fast"
    mode="fast" if fast else "daily"
    ctx.log(f"咖啡第 {level} 关 · {'五杯速刷' if fast else '日常营业'} · "
            f"实读 {balance} 点 · 本局 {amount} 点 · 本轮已用 {run.spent}/{run.budget} 点")
    # 单次授权不沿用上一局的对象或报价。在开始按钮前还会重读高亮、报价、余额、账号与落点。
    run.shot,run.epoch=shot,ctx.focus_epoch
    ctx.coffee_cost=amount
    try:
        reason=barista._start(ctx,mode,None if fast else level,amount,selected=shot)
    finally:
        ctx.coffee_cost=None
    token=run.ticket
    if (reason or not token or token is not ctx.coffee_ticket or token is not ctx._payment
            or ctx._sent is not True or run.prior!=(run.day.isoformat(),run.mode,token.stamp,run.spent+amount)
            or token not in ctx.ledger.pending()):
        raise RuntimeError("咖啡开局与本轮占额不符，保留记录，未重试")
    ctx.phase="coffee_play"
    ctx.log(barista._play(ctx,mode,False))
    if (vars(ctx).get("_coffee_failed_closed") is token and active(ctx)
            and ctx.coffee_ticket is None and ctx._payment is None and vars(ctx).get("_coffee_delivered") is None
            and token not in ctx.ledger.pending() and token.owner==run.owner and _record(run)==run.prior):
        # 失败页已结清并回读原列表。本轮不再开局，保留持久占额防止补刷，实际用量只算之前的成功局。
        ctx.check()
        ctx.ledger.require_clear(("coffee",))
        run.shot=run.epoch=run.ticket=None
        return False
    if ctx.coffee_ticket is not None or vars(ctx).get("_coffee_delivered") is not token:
        raise RuntimeError("本局未确认领取，停止后续营业")
    # 单看得星无法区分本局和复打前的旧星数。必须匹配本笔结清凭据和两帧余额，且安全返回列表。
    levels=coffee_series._back_to_list(ctx,level)
    ctx.check()
    if (not levels or not active(ctx) or ctx.coffee_ticket is not None or ctx._payment is not None
            or ctx._sent is not True or token in ctx.ledger.pending()):
        raise RuntimeError("本局行程或返回列表尚未核实，保留现场，停止后续营业")
    paid=travel_clock.load(run.session.book,run.owner)
    if not paid or paid.last!=token.stamp:
        raise RuntimeError("未找到本局行程回执，不再开局")
    ctx.ledger.require_clear(("coffee",))
    run.spent+=amount
    run.settled+=1
    run.shot=run.epoch=run.ticket=None
    ctx.log(f"咖啡第 {level} 关已核账 · 本轮已用 {run.spent}/{run.budget} 点行程")
    return True


def _visit(ctx,run):
    """从今日计划的漫游页进入咖啡，按 run 的当次授权营业，返回本轮结果文字。异常原地停止。"""
    # 从城中漫游顶层退出，复用日常键位和弹窗校验。不能从任意活动、已开局或领取页接手。
    view=chores._start_view(ctx,"daily")
    if not view.page.daily():
        # 顶层标题可能先于任务行出现。只等当前漫游页完整，不能借此另点待办或打开营业。
        view=chores._until(ctx,lambda page:page.daily(),"转入咖啡前的漫游顶层")
    chores._navigate(ctx,view,"daily_back")
    chores._until(ctx,lambda p:p.main_menu() or p.world(),"退出待办事项")
    menu,_=activities.prepare(ctx,"coffee")
    if menu.tag!="营业列表" or not menu.levels or not menu.quote:
        raise RuntimeError("未核实开放关卡和行程余额，未开局")
    # 活动入口已双帧核实高亮、价签与余额。本次可用点数在此冻结，局间恢复不会扩额。
    balance=menu.quote[1]
    if (not travel_clock.observe(ctx,balance) or not active(ctx) or run.day!=energy_clock.day(int(time.time()))):
        raise RuntimeError("未核实本号本日的入场行程，未开局")
    if run.mode=="boost":
        if len(menu.levels)<3 or balance<_LIMIT:
            return f"第 1、3 关需同时开放且余额至少 10 点，实读 {balance} 点，未使用行程"
        run.budget,run.route=_LIMIT,_BOOST
        # 开第一局之前先看第三关。第一关由下方本场再选，避免仅凭开放状态花了第一笔才发现第三关改价。
        _quote(ctx,run,3,balance=balance)
    else:
        run.budget=min(balance,travel_clock.CAPACITY)
        run.route=_drain(menu.levels,run.budget)
    planned=sum(_PRICES[n-1] for n in run.route)
    ctx.log(f"入场 {balance} 点行程 · 本轮安排 {len(run.route)} 局，预计用 {planned} 点，保留 {balance-planned} 点")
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
    return f"咖啡 {run.settled} 局，已核账 {run.spent} 点，入场额度余 {run.budget-run.spent} 点"


def run(ctx,mode,day):
    """从今日计划末次漫游读数开始。mode 只接受本轮冻结的行程选项，day 为国服游戏日，返回结果文字。"""
    if mode=="off":
        return "未安排咖啡行程"
    ctx.check()
    session=vars(ctx).get("energy_session")
    if (mode not in ("boost","drain") or ctx.task_id!="daily_plan" or ctx.paid is not True
            or not session or session.profile!=energy_clock.AUTO or not session.key
            or not session.plan or session.plan.travel!=mode or ctx.ledger.owner!=session.key
            or not vars(ctx).get("_watch") or ctx.coffee_cost is not None
            or any(vars(ctx).get(k) is not None for k in ("coffee_ticket","_daily_coffee","_payment","_reward_quote"))):
        raise RuntimeError("未确认本轮独立的咖啡授权，未开局")
    if day!=energy_clock.day(int(time.time())):
        return "已换日，不使用上轮咖啡额度"
    meter=vars(ctx).get("activity_result")
    daily=session.book.daily(session.key)
    if (not isinstance(meter,footprints.Meter) or meter.ready or not daily
            or daily.meter!=meter or energy_clock.day(daily.stamp)!=day):
        raise RuntimeError("今日活跃与当前账号未对应，未开局")
    if mode=="boost" and meter.score>=footprints.GOAL:
        return "活跃已达标，不使用行程"
    # 先在原漫游页确认本次身份。历史数据库读数相同也不能弥补本次读号失败。
    epoch=ctx.focus_epoch
    if (session.verify_account(ctx)!=ctx.ledger.owner or epoch!=ctx.focus_epoch
            or ctx.focus_pending.is_set()):
        raise RuntimeError("离开漫游前未确认同一账号和窗口，未进入咖啡")
    ctx.ledger.require_clear(("coffee",))
    state=_Run(ctx.game,session,session.key,day,mode,None)
    state.prior=_record(state)
    if state.prior and state.prior[0]==day.isoformat():
        if mode!="drain" or state.prior[1]!="boost_done":
            return "今日已安排过咖啡行程，不重复扣点"
    ctx._daily_coffee=state
    try:
        result=_visit(ctx,state)
        # 只有正常完成、无需开局或明确失败且已退回原列表才可以离店。未知弹窗、F9 和待核对保留原处。
        ctx.check()
        if not active(ctx) or vars(ctx).get("coffee_ticket") is not None:
            raise RuntimeError("咖啡归属或收据尚未确认，未退出当前画面")
        action,button,data=affairs.wait(ctx,("coffee_back",))
        affairs.send(ctx,action,button,data)
        from devtools import coffee_targets
        coffee_targets.return_city(ctx)
        ctx.phase="daily"
        return result
    finally:
        # 中断只撤销临时授权，保留可能已发送的凭据和持久占额。
        ctx._daily_coffee=None
