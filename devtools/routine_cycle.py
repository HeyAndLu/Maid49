"""执行一次今日计划。轮内只接受已核账的结果，回到桌面、等待和换日由调用方决定。"""
from contextlib import closing
from dataclasses import dataclass,replace
from datetime import date
import time

import desktop
from devtools import daily_plan as dp,daily_runner,energy_clock as ec,footprints,full_daily,receipts,weekly_plan


@dataclass(frozen=True)
class Outcome:
    """一轮成功返回的证据。异常和急停向上抛出，绝不返回允许重开游戏的余项。

    game、account、day 绑定原窗口、自动账号和游戏日。reading 只取本轮读数。
    remaining_plan 与 target 成对表示当天的余项和所需体力。completed 为普通份数，
    weekly_completed 为本轮周本领取次数，activity_complete 表示足迹五档是否全部达标。
    """
    game:desktop.Game
    account:str|None
    day:date
    reading:ec.Reading|None
    remaining_plan:dp.Plan|None
    target:int
    completed:int
    weekly_completed:int
    activity_complete:bool
    summary:str
    # 本轮未实际挑战的地图，供调用方区分“全部已做”和“已处理其余项目”。
    skipped:tuple[str,...]=()

    @property
    def complete(self):
        """返回计划内固定份数、周本和漫游五档是否都已完成。未满分不代表可以重做收费项目。"""
        return not self.skipped and self.remaining_plan is None and self.activity_complete


def _guard(stop,today):
    """用本轮停止信号 stop 和国服游戏日 today 检查阶段边界。正常无返回值，切日不复用旧授权。"""
    full_daily._alive(stop)
    if ec.day(int(time.time()))!=today:
        raise RuntimeError("已跨过凌晨四点，停止本轮，不再执行上一游戏日的余项")


def _remainder(plan,count,weekly_wait,*,skipped=()):
    """从 plan 排除本轮跳过的 skipped 关卡并扣除已领 count 份，周本缺体力时保留其原目标。"""
    # unfinished 仅保留固定次数，绝不将“用剩余”变成明天或体力恢复后的新预算。
    fixed=plan.unfinished(count,skipped=skipped)
    if fixed is None and not weekly_wait:
        return None
    # 周本保留的是每周目标总数。续跑再次按同号本周实领数抵扣，不能把目标和已扣除的余次相减两遍。
    # 地产等勾选和行程在本轮已执行；后续只保留漫游和五档的必要复核，不带药品或额外收费。
    return dp.Plan(rows=fixed.rows if fixed else (),reserve=plan.reserve,cap=fixed.cap if fixed else 0,
                   estate=False,mail=False,stages=False,passbook=False,stabilizers=0,travel="off",
                   cases=plan.cases if weekly_wait else ())


def _clear(account,kinds):
    """复查匿名账号 account 在本轮各类项目 kinds 下的待核记录。有疑问抛错，无返回值。"""
    ledger=receipts.Ledger()
    if account is not None:
        ledger.bind(account)
    ledger.require_clear(kinds,preflight=account is None)


def _verify_saved(plan,account,*,continuing):
    """核实指定账号 account 的本日余项与 plan 一致。自动接续时屏蔽已做的免费勾选，不更改账本。"""
    with closing(ec.Book(readonly=True)) as book:
        saved=book.leftover(account,int(time.time()))
    if continuing and saved is not None:
        saved=_remainder(saved,0,False)
    # 与首次实读精力时用同一规则，不能只在启动前放行、到记账时又因旧行令中断。
    if not ec.matches_leftover(plan,saved):
        raise RuntimeError("本日固定余项或账号已有变化，请重新核对计划")


def run(plan,settings,stop,log,notify,*,style,expected_account=None,bound_game=None,expected_day=None):
    """运行一轮已确认的 plan 和 settings，返回 Outcome。stop、log、notify 为共享停止信号和通知函数。

    style 传入本次周本的战斗配置。expected_account 和 bound_game 分别限定同号及仍在用的窗口。
    当天接续须传回上一轮的 expected_day，换日重新安排须传完整新计划，不能带入昨天的固定余项。
    """
    import tasks
    today=ec.day(int(time.time()))
    _guard(stop,today)
    # 在登录、领取月卡或周本之前验证整份计划。其他页面的消费授权不能借本入口启动。
    if not isinstance(settings,tasks.Settings) or settings.profile not in ec.PROFILES:
        raise ValueError("今日计划缺少已确认的任务设置")
    daily_runner.validate(plan,settings)
    if (settings.case_stage or settings.coffee_cost is not None or settings.coffee_budget is not None
            or settings.refill_keep is not None or settings.threshold_mode or settings.vine_chapter):
        raise ValueError("今日计划不能附带单独挑战、营业或连续刷本设置")
    if (plan.rows or plan.cases or plan.travel!="off" or expected_account is not None) and settings.profile!=ec.AUTO:
        raise ValueError("扣体力、使用行程或续跑计划必须自动核实账号")
    if settings.required_profile is not None and expected_account not in (None,settings.required_profile):
        raise ValueError("本次续跑与载入的余项不是同一账号")
    account=expected_account if expected_account is not None else settings.required_profile
    ec.verify_slot(ec.AUTO,account)
    continuing=expected_day is not None
    if continuing:
        if type(expected_day) is not date or expected_day!=today or expected_account is None:
            raise ValueError("接续需要本游戏日的原账号，已停止旧安排")
        if plan!=_remainder(plan,0,bool(plan.cases)):
            raise ValueError("接续仅允许本轮未完成的固定份数或周本目标")
    # 玩家载入的余项仍由执行器逐笔复核。轮内接续时已撤掉免费勾选，先将两份余项按同一规则比对。
    check_saved=settings.required_profile is not None or continuing and not plan.cases
    if check_saved:
        _verify_saved(plan,account,continuing=continuing)
        if continuing:
            settings=replace(settings,required_profile=None)

    # 所有段共用同一停机信号。周本的独立账目加入预检，避免在普通副本前擅自切换到待办页。
    kinds=receipts.topics("daily_plan",plan)+(("case_run",) if plan.cases else ())
    if account is not None:
        _clear(account,kinds)
    reading=None
    result=None
    meter=None
    preview_checked=False

    def receive(kind,value):
        """收集各段的同号读数和唯一的日常结论。kind、value 为原事件，内部结果不进入界面消息队列。"""
        nonlocal account,reading,result,meter,preview_checked
        if kind=="round_result" and (result is not None or type(value) is not tuple or len(value)!=6):
            raise RuntimeError("日常结算消息重复或不完整，未继续安排")
        if kind=="phase":
            # 日常控制器可能在登录检查期间跨日。进本、进免费段和最终复读各自重新核实一次。
            _guard(stop,today)
            if value==1 and check_saved:
                # 进入正式任务时已持有窗口互斥锁。再次核对等待期间是否由其他任务改写了同号余项。
                _verify_saved(plan,account,continuing=continuing)
        # 登录检查、仪表和行程沿用已有通知协议。缺失身份的临时展示不能把新读数绑定到旧账号。
        if kind in ("energy","case","dashboard","travel","round_result"):
            key=value if kind=="travel" else value[0]
            if key is not None and settings.profile==ec.AUTO:
                ec.verify_slot(ec.AUTO,key)
                if account is not None and key!=account:
                    raise RuntimeError("本轮账号发生变化，已停止后续计划")
                account=key
            if kind=="energy" and key is not None:
                reading=value[1]
        if kind=="case" and not preview_checked:
            # 首次预览才取得本轮的实际账号。此时还未挑战，须让同号的行程及精力旧票据都能拦下后续任务。
            _guard(stop,today)
            if not account:
                raise RuntimeError("周本预览未核实原账号，未继续挑战")
            _clear(account,kinds)
            preview_checked=True
        if kind=="round_result":
            result=value
            return
        if kind=="activity_result":
            meter=value
        if notify is not None:
            notify(kind,value)

    # 与 tasks.execute 共用的手动切回等待为 20 秒。首次绑定成功后，预览、领奖和普通计划都要求同一窗口。
    game=full_daily._start(stop,log,settings,20,kinds=kinds,on_update=receive,bound_game=bound_game,
                           expected_account=account)
    _guard(stop,today)
    target=weekly_count=0
    if plan.cases:
        owner,target,weekly_count=weekly_plan.run(plan,settings,game,account,stop,log,receive,style=style)
        _guard(stop,today)
        if (not preview_checked or not owner or owner!=account or type(target) is not int
                or target not in (0,plan.reserve+ec.CASE_COST) or type(weekly_count) is not int
                or not 0<=weekly_count<=sum(row.runs for row in plan.cases)):
            raise RuntimeError("周本账号或体力目标未能核实，不再转入普通副本")
        _clear(account,kinds)

    # 周本优先。体力不够就把普通固定份数留在原计划，只跑免费日常和明确允许的本轮行程。
    active=replace(plan,cases=())
    if target:
        active=replace(active,rows=(),cap=0,stabilizers=0)
    _guard(stop,today)
    detail=tasks.execute("daily_plan",stop,log,settings=settings,plan=active,expected_game=game,
                         expected_account=account,on_update=receive)
    _guard(stop,today)
    # 只有运行器正常返回、最后的漫游回读和本轮专用结论一致时，才允许计算剩余计划。
    if result is None or not isinstance(meter,footprints.Meter) or meter.ready:
        raise RuntimeError("未收到本轮日常和足迹的完整结果，不再继续")
    key,count,last,started,achieved,skipped=result
    # 只承认本轮实际进入普通计划的关名。周本等待期间没有普通行，不能用跳过消除余项。
    if type(skipped) is not tuple or skipped and not active.rows:
        raise RuntimeError("本轮跳过的关卡与实际执行范围不符，未安排续跑")
    if (started!=today or achieved is not meter.complete or type(count) is not int
            or not 0<=count<=active.maximum//dp.COST or account is not None and key!=account):
        raise RuntimeError("本轮账号、日期、份数或足迹结果不符，未生成续跑计划")
    if active.rows and (not account or last is None or last!=reading):
        raise RuntimeError("普通副本缺少同号的最新体力记录，未继续")
    # 免费段可能没有独立体力读数。此时只保留刚才周本选阶页的实读，绝不使用历史记录或行程余额。
    if reading is not None and (type(reading) is not ec.Reading or reading.pending
                                 or ec.day(reading.stamp)!=today or reading.stamp>int(time.time())):
        raise RuntimeError("本轮体力仍待核实或时钟有变化，未继续")
    _clear(account,kinds)
    remaining=_remainder(plan,count,bool(target),skipped=skipped)
    if remaining is not None:
        if not account or reading is None:
            raise RuntimeError("缺少当前账号或体力回执，未安排下一轮")
        if not target:
            _verify_saved(remaining,account,continuing=True)
            target=remaining.reserve+remaining.cap
    _guard(stop,today)
    lines=[]
    if plan.cases:
        lines.append(f"本轮已领取周本 {weekly_count} 次，消耗 {weekly_count*ec.CASE_COST} 点体力")
    lines.append(detail)
    if remaining is not None:
        lines.append(f"剩余安排需要体力达到 {target} 点，继续前须再次核实账号和余额")
    elif achieved:
        lines.append("其余安排已完成，漫游五档已核实" if skipped else "今日安排已完成，漫游五档已核实")
    else:
        lines.append("本轮已结束，活跃尚未达标，不重复使用资源")
    return Outcome(game,account,today,reading,remaining,target,count,weekly_count,achieved,"\n".join(lines),skipped)
