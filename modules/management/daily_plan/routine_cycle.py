"""执行一次今日计划。轮内只接受已核账的结果，回到桌面、等待和换日由调用方决定。"""
from contextlib import closing
from dataclasses import dataclass,replace
from datetime import date
import time

from modules.control import desktop
from modules.management.daily_plan import daily_plan as dp, daily_runner
from modules.management.resources import energy_clock as ec
from modules.daily_rewards import footprints
from modules.session.preflight import full_daily
from modules.management.resources import receipts
from modules.weekly import weekly_plan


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
    # 同日自动接续累计保留未挑战的地图、未做的免费项和营业未达标，仅用于汇总，不生成新任务。
    skipped:tuple[str,...]=()
    # 不可达的免费菜单只影响执行结果，不能写成待消耗的副本余项。
    missed_free:tuple[str,...]=()
    # 已退回列表的营业关号。不算作待刷副本，也不计入免费项目。
    coffee_unmet:int|None=None

    @property
    def complete(self):
        """返回计划内固定份数、周本和漫游五档是否都已完成。未满分不代表可以重做收费项目。"""
        return (not self.skipped and not self.missed_free and self.coffee_unmet is None
                and self.remaining_plan is None and self.activity_complete)


def _guard(stop,today):
    """用本轮停止信号 stop 和国服游戏日 today 检查阶段边界。正常无返回值，切日不复用旧授权。"""
    full_daily.check_stop(stop)
    if ec.day(int(time.time()))!=today:
        raise RuntimeError("已跨过凌晨四点，停止本轮，不再执行上一游戏日的余项")


def current_game(game,identity,stop,log):
    """收尾只交接原实例的最新客户区。窗口平移走公共稳定检查，不传递画面、坐标或输入许可。"""
    from modules.control import safety
    full_daily.check_stop(stop)
    if (type(game) is not desktop.Game or not identity or identity!=getattr(stop,"_maid49_window_identity",None)
            or identity[:2]!=(game.pid,game.hwnd)):
        raise RuntimeError("缺少原日常预检的进程与窗口身份，未继续交接")
    latest=desktop.Game.inspect(game.hwnd)
    if (latest.pid,latest.hwnd,latest.size)!=(game.pid,game.hwnd,game.size):
        raise RuntimeError("日常原进程、窗口或尺寸已改变，未继续交接")
    if latest!=game:
        latest=desktop.rebind_game(game,latest,stop,log,allow=True)
    try:
        verified=safety.client(latest,hash_file=False).identity
    except desktop.WindowMoved:
        # inspect 与 client 各自核窗，期间刚开始拖动时，只允许原实例的纯平移重新进入稳定检查。
        moved=desktop.Game.inspect(game.hwnd)
        if (moved.pid,moved.hwnd,moved.size)!=(game.pid,game.hwnd,game.size):
            raise
        latest=desktop.rebind_game(latest,moved,stop,log,allow=True)
        verified=safety.client(latest,hash_file=False).identity
    if (verified!=identity or identity!=getattr(stop,"_maid49_window_identity",None)
            or desktop.game_pids()!={latest.pid} or desktop.input_mismatch(latest)):
        raise RuntimeError("日常预检后的客户端或本机权限已改变，未继续交接")
    full_daily.check_stop(stop)
    return latest


def _remainder(plan,count,weekly_wait,*,skipped=(),held=0):
    """从 plan 排除本轮跳过的 skipped 关卡并扣除已领 count 份，周本缺体力时保留其原目标。"""
    # unfinished 仅保留固定次数，绝不将“用剩余”变成明天或体力恢复后的新预算。
    fixed=plan.unfinished(count,skipped=skipped,held=held)
    if fixed is None and not weekly_wait:
        return None
    # 周本保留的是每周目标总数。续跑再次按同号本周实领数抵扣，不能把目标和已扣除的余次相减两遍。
    # 地产等勾选和行程在本轮已执行；后续只保留漫游和五档的必要复核，不带药品或额外收费。
    return dp.Plan(rows=fixed.rows if fixed else (),reserve=fixed.reserve if fixed else plan.reserve,
                   cap=fixed.cap if fixed else 0,
                   estate=False,mail=False,stages=False,passbook=False,stabilizers=0,travel="off",
                   cases=plan.cases if weekly_wait else (),
                   hotel_continue=bool(fixed and fixed.hotel_continue),
                   hotel_lead=fixed.hotel_lead if fixed else dp.KEEP_LEAD)


def _clear(account,kinds):
    """复查匿名账号 account 在本轮各类项目 kinds 下的待核记录。有疑问抛错，无返回值。"""
    ledger=receipts.Ledger()
    if account is not None:
        ledger.bind(account)
    ledger.require_clear(kinds,preflight=account is None)


def _verify_saved(plan,account,*,continuing):
    """核实指定账号 account 的本日余项与 plan 一致。自动接续时屏蔽已做的免费勾选，不更改账本。"""
    with closing(ec.Book(readonly=True,profile=ec.owner_mode(account))) as book:
        saved=book.leftover(account,int(time.time()))
    if continuing and saved is not None:
        saved=_remainder(saved,0,False)
    # 与首次实读精力时用同一规则，不能只在启动前放行、到记账时又因旧行令中断。
    if not ec.matches_leftover(plan,saved):
        raise RuntimeError("本日固定余项或账号已有变化，请重新核对计划")


def run(plan,settings,stop,log,notify,*,style,expected_account=None,bound_game=None,expected_day=None,prior=None):
    """运行一轮已确认的 plan 和 settings，返回 Outcome。stop、log、notify 为共享停止信号和通知函数。

    style 传入本次周本的战斗配置。expected_account 和 bound_game 分别限定同号及仍在用的窗口。
    当天接续须传回上一轮的 expected_day，换日重新安排须传完整新计划，不能带入昨天的固定余项。
    prior 只带回本次唤醒所对应的原结果，不能替代新一轮核号、读数和结算。
    """
    from modules.management.orchestration import tasks
    today=ec.day(int(time.time()))
    _guard(stop,today)
    # 在登录、领取月卡或周本之前验证整份计划。其他页面的消费授权不能借本入口启动。
    if not isinstance(settings,tasks.Settings) or settings.profile not in ec.PROFILES:
        raise ValueError("今日计划缺少已确认的任务设置")
    daily_runner.validate(plan,settings)
    if settings.plan_owner is not None:
        if expected_account not in (None,settings.plan_owner):
            raise ValueError("这份计划和原等待账号不同，请重新选择。")
        expected_account=settings.plan_owner
    if settings.switch_id:
        from modules.session.account.vault import target
        expected_account=target(stop,settings,expected_account)
    if (settings.case_stage or settings.coffee_auto or settings.coffee_cost is not None or settings.coffee_budget is not None
            or settings.refill_keep is not None or settings.threshold_mode or settings.vine_chapter):
        raise ValueError("今日计划不能附带单独挑战、营业或连续刷本设置")
    if (plan.rows or plan.cases or plan.travel!="off" or expected_account is not None) and settings.profile not in ec.TRACKED:
        raise ValueError("扣体力、使用行程或续跑计划需要有效的账号记录方式")
    if settings.required_profile is not None and expected_account not in (None,settings.required_profile):
        raise ValueError("本次续跑与载入的余项不是同一账号")
    account=expected_account if expected_account is not None else settings.required_profile
    ec.verify_slot(settings.profile,account)
    continuing=expected_day is not None
    if prior is not None and (not continuing or not isinstance(prior,Outcome) or prior.day!=today
                              or prior.account!=account or prior.remaining_plan!=plan):
        raise ValueError("接续结果与本次原号、日期或余项不符")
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
    kinds=receipts.preflight_topics("daily_plan",plan)+(("case_run",) if plan.cases else ())
    if account is not None:
        _clear(account,kinds)
    reading=None
    result=None
    balance_gap=False
    meter=None
    coffee_unmet=None
    preview_checked=False
    # 普通计划由正式执行器完成一次预检。仅周本需先取得独立窗口，回到日常后仍复核新画面。
    game=bound_game
    identity=None
    checked_window=False

    def receive(kind,value):
        """收集各段的同号读数和唯一的日常结论。kind、value 为原事件，内部结果不进入界面消息队列。"""
        nonlocal account,reading,result,meter,preview_checked,game,identity,checked_window,coffee_unmet,balance_gap
        if kind=="daily_balance_gap":
            # 仅正式日常首读历练失败且已安全退回菜单。内部事件不交 UI，不替代本次回执。
            _guard(stop,today)
            if (not checked_window or not (active.rows or active.hotel_energy) or balance_gap or result is not None
                    or not account or value!=account or reading is not None):
                raise RuntimeError("普通副本缺读与本次计划不符，未安排后续")
            balance_gap=True
            return
        if kind=="coffee_unmet":
            if (plan.travel not in ("boost","drain") or coffee_unmet is not None or not checked_window
                    or not account or type(value) is not tuple or len(value)!=2 or value[0]!=account
                    or type(value[1]) is not int or not 1<=value[1]<=7):
                raise RuntimeError("营业未达标的回执与本号计划不一致，未追加开局")
            coffee_unmet=value[1]
            return
        if kind=="daily_window":
            # 本轮只接收一次正式预检结果，要求原进程原窗口，不能靠日志文字或另一个同名窗口补齐。
            _guard(stop,today)
            verified=getattr(stop,"_maid49_window_identity",None)
            transition=getattr(stop,"_maid49_switch_windows",None)
            if (transition and settings.switch_id and getattr(stop,"_maid49_switch_verified",None)==settings.switch_id
                    and game is not None and game.pid==transition[0].pid and game.hwnd==transition[0].hwnd):
                game=transition[1]
            if (checked_window or type(value) is not desktop.Game or not verified
                    or verified[:2]!=(value.pid,value.hwnd) or identity is not None and verified!=identity
                    or game is not None and (game.pid,game.hwnd,game.size)!=(value.pid,value.hwnd,value.size)):
                raise RuntimeError("日常预检窗口与本轮不一致，未继续")
            game,identity=value,verified
            checked_window=True
            return
        if kind=="round_result" and (result is not None or type(value) is not tuple or len(value)!=8):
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
            if key is not None and settings.profile in ec.TRACKED:
                ec.verify_slot(settings.profile,key)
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

    _guard(stop,today)
    target=weekly_count=0
    if plan.cases:
        # 周本有单独的预检和账本。沿用正式入口的 20 秒手动切回时间。
        game=full_daily.prepare_game(stop,log,settings,20,kinds=kinds,on_update=receive,bound_game=bound_game,
                               expected_account=account)
        _guard(stop,today)
        identity=getattr(stop,"_maid49_window_identity",None)
        owner,target,weekly_count=weekly_plan.run(plan,settings,game,account,stop,log,receive,style=style)
        game=current_game(game,identity,stop,log)
        _guard(stop,today)
        if (not preview_checked or not owner or owner!=account or type(target) is not int
                or target not in (0,plan.reserve+ec.CASE_COST) or type(weekly_count) is not int
                or not 0<=weekly_count<=sum(row.runs for row in plan.cases)):
            raise RuntimeError("周本账号或体力目标未能核实，不再转入普通副本")
        _clear(account,kinds)

    # 周本优先。体力不够就把普通固定份数留在原计划，只跑免费日常和明确允许的本轮行程。
    active=replace(plan,cases=())
    if target:
        active=replace(active,rows=(),cap=0,stabilizers=0,hotel_energy=False,
                       hotel_continue=active.hotel_continue and active.hotel_weekly,
                       hotel_lead=active.hotel_lead if active.hotel_weekly else dp.KEEP_LEAD)
    elif active.rows or active.hotel_energy:
        # 周本的最后一条精力不能充当普通副本开局读数。
        reading=None
    _guard(stop,today)
    # 周本缺体力时普通阶段只有免费项目。这个临时标记仅供当前日常历史显示，不是续跑许可。
    if target:
        stop._maid49_weekly_remaining=True
    # 主界面和分身从运行记录读取“有跳过”。只传同日同号原计划的状态，不传旧单或历史份数。
    prior_skips=bool(prior and (prior.skipped or prior.missed_free or prior.coffee_unmet is not None))
    if prior_skips:
        stop._maid49_daily_prior_skips=True
    try:
        detail=tasks.execute("daily_plan",stop,log,settings=settings,plan=active,expected_game=game,
                             expected_account=account,on_update=receive)
    finally:
        if target:
            vars(stop).pop("_maid49_weekly_remaining",None)
        if prior_skips:
            vars(stop).pop("_maid49_daily_prior_skips",None)
    _guard(stop,today)
    # 只有运行器正常返回、最后的漫游回读和本轮专用结论一致时，才允许计算剩余计划。
    if not checked_window or result is None or not isinstance(meter,footprints.Meter) or meter.ready:
        raise RuntimeError("未收到本轮日常和足迹的完整结果，不再继续")
    key,count,last,started,achieved,skipped,held,missed_free=result
    # 只承认本轮实际进入普通计划的关名。周本等待期间没有普通行，不能用跳过消除余项。
    if type(skipped) is not tuple or skipped and not active.rows:
        raise RuntimeError("本轮跳过的关卡与实际执行范围不符，未安排续跑")
    # 原入口与跳过额度都来自当轮的结构化回执，不能根据日志文字重排续跑或增加消费。
    if (type(held) is not int or held%dp.COST or (held and not skipped)
            or not 0<=held<=sum(row.amount for row in active.full_rows if row.stage in skipped)
            or type(missed_free) is not tuple or missed_free!=tuple(k for k in active.steps if k in missed_free)):
        raise RuntimeError("跳过项目与原计划不符，未继续安排")
    if (started!=today or achieved is not meter.complete or type(count) is not int
            or not 0<=count<=active.maximum//dp.COST or account is not None and key!=account):
        raise RuntimeError("本轮账号、日期、份数或足迹结果不符，未生成续跑计划")
    if balance_gap:
        if count or last is not None or reading is not None or skipped or held:
            raise RuntimeError("普通副本未分配却收到执行记录，未续排")
        skipped=tuple(row.stage for row in active.rows)
    elif (active.rows or active.hotel_energy and reading is not None) and (not account or last is None or last!=reading):
        raise RuntimeError("普通副本缺少同号的最新体力记录，未继续")
    # 免费段可能没有独立体力读数。此时只保留刚才周本选阶页的实读，绝不使用历史记录或行程余额。
    if reading is not None and (type(reading) is not ec.Reading or reading.pending
                                 or ec.day(reading.stamp)!=today or reading.stamp>int(time.time())):
        raise RuntimeError("本轮体力仍待核实或时钟有变化，未继续")
    _clear(account,kinds)
    # 未建立本轮分配时不覆写旧余项，也不因旧余额自动重启。保留本轮被跳过的原关名。
    remaining=None if balance_gap else _remainder(plan,count,bool(target),skipped=skipped,held=held)
    if remaining is not None:
        if not account or reading is None:
            raise RuntimeError("缺少当前账号或体力回执，未安排下一轮")
        if not target:
            _verify_saved(remaining,account,continuing=True)
            # 若本轮只有 30 点且跳过已分配的第一份，等下一份也恢复才接续第二项。
            # 当天续跑与手动载入均保留这部分额度，唤醒线不重复计算。
            target=remaining.next_target
    manual=bool(remaining and held and remaining.reserve<plan.reserve+held)
    if manual:
        # 整管都已为跳过项保留，余项仍可手动载入，不能自动挪用冻结的体力。
        remaining,target=None,0
    _guard(stop,today)
    lines=[]
    if plan.cases:
        lines.append(f"本轮已领取周本 {weekly_count} 次，消耗 {weekly_count*ec.CASE_COST} 点体力")
    lines.append(detail)
    # 先用本轮真实结算计算余项，最后才合并同日早先的未完成说明。不能借此重做已处理的项目。
    if prior_skips:
        from modules.management.orchestration import job_catalog
        earlier=[*prior.skipped,*(job_catalog.lookup(k).name for k in prior.missed_free)]
        if prior.coffee_unmet is not None:
            earlier.append(f"咖啡第 {prior.coffee_unmet} 关未达标")
        lines.append("今日先前轮次未全部完成 · "+"、".join(earlier)+"，本次未重做")
        skipped=tuple(dict.fromkeys(prior.skipped+skipped))
        missed_free=tuple(dict.fromkeys(prior.missed_free+missed_free))
        if coffee_unmet is None:
            coffee_unmet=prior.coffee_unmet
    if manual:
        lines.append("本轮保留的体力不足以继续自动安排，其余固定次数已保存，可手动载入")
    elif remaining is not None:
        lines.append(f"剩余安排需要体力达到 {target} 点，继续前须再次核实账号和余额")
    elif achieved:
        lines.append("其余安排已完成，漫游五档已核实" if skipped or missed_free or coffee_unmet else "今日安排已完成，漫游五档已核实")
    else:
        lines.append("本轮已结束，活跃尚未达标，不重复使用资源")
    game=current_game(game,identity,stop,log)
    return Outcome(game,account,today,reading,remaining,target,count,weekly_count,achieved,"\n".join(lines),
                   skipped,missed_free,coffee_unmet)
