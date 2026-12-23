"""日常计划的单窗口编排。先做任务，再领取免费项目，最后核实足迹五档。"""
import time

from devtools import chores,city,energy_clock,footprints,receipts,repeat,sequence
from devtools.daily_plan import COST,Plan


def validate(plan,settings):
    """启动之前核对固定日常范围，活动接手、行程、单独领取和其他步骤不能混入。"""
    if (type(plan) is not Plan or not settings.footprints or settings.resume or settings.level is not None
            or settings.build_deck or settings.vine_focus or settings.vine_level is not None or settings.tutorial_clues):
        raise ValueError("日常计划须确认活跃和足迹，只能使用本次列明的副本精力")


def run(ctx,plan):
    """从同一游戏的空闲城市开始，最终停在城中漫游。返回本轮实际精力和足迹结果。"""
    from devtools import task_timing
    def publish(kind,data):
        """发送阶段编号或已核实的活跃表，不从输出文字猜测任务状态。"""
        notify=vars(ctx).get("on_update")
        if notify is not None:
            notify(kind,data)

    ctx.check()
    started=energy_clock.day(int(time.time()))
    publish("phase",1)
    if plan.cases:
        raise ValueError("周本必须先逐次核对，再执行普通计划")
    if not plan.rows:
        # 只收免费项目不依赖精力。可以从正在展示的地产等首项页面直接接手，不为查账重开待办。
        return _free(ctx,plan,started,None,["本轮不刷普通副本"],publish)
    ctx.phase="daily"
    initial=chores.inspect_activity(ctx)
    # 开局预览只供展示，不授权任何消费。预览缺字时不虚构零分，后续仍独立复核账号、余额和价格。
    if initial is not None:
        # 有账号记录时由漫游模块带上归属一起通知，避免无账号的旧消息覆盖新读数。
        if vars(ctx).get("energy_session") is None:
            publish("activity",initial)
        ctx.log("开局只读 · "+initial.describe())
    else:
        ctx.log("漫游页已确认，开局分数暂未读清，完成任务后再核对活跃和五档奖励")
    # 漫游与历练是同一待办中的相邻页签。直接切到历练看精力，不退回城市重新打开。
    ctx.phase="training"
    repeat.open_training(ctx)
    ctx.phase="energy_meter"
    try:
        before=repeat.balance(ctx,opening=True)
    except energy_clock.ReadBalanceAgain:
        # 只重取第一笔仍未写账的体力，不重跑计划、活跃查询或任何领取。第二次必须在当前页核实同号。
        from devtools import feedback
        ctx.check()
        if energy_clock.day(int(time.time()))!=started:
            raise RuntimeError("核对体力期间游戏日已变化，未执行旧计划")
        ctx.ledger.require_clear(receipts.preflight_topics("daily_plan",plan))
        feedback.detail(ctx,"ac_meter")
        ctx.log("账号已核实，回到历练重新读取体力")
        ctx.phase="training"
        repeat.open_training(ctx)
        ctx.phase="energy_meter"
        before=repeat.balance(ctx)
    ctx.check()
    count,after=0,before
    publish("phase",2)
    if plan.stabilizers and plan.refill_count(before):
        # 补充前先确认能读到配队和战斗设置。打开补充页时再按实读缺口决定用量，禁止按旧值多用。
        from devtools import refill
        repeat.prepare_team(ctx,plan.rows[0].stage)
        ctx.check()
        before=after=refill.apply(ctx,plan,before)
    if plan.allocate(before):
        ctx.phase="repeat"
        count,after=repeat.mixed(ctx,plan,before)
    else:
        ctx.log("体力不够再打一份，先领免费奖励" if plan.rows else "仅执行免费任务，未安排副本")
    # 只有结清最后一笔才可退出。余额、成本或目标不明确的异常沿原路径中止，不能假装是无精力。
    ctx.check()
    if vars(ctx).get("cost_token") is not None:
        raise RuntimeError("精力消费仍待核对，未离开当前页面")
    task_timing.mark("free_finish")
    if vars(ctx).get("reward_returned") is not True:
        repeat._leave_training(ctx)
    result=[f"核账 {count} 份，共 {count*COST} 点 · {'按回执剩余' if count else '精力'} {after}/240"]
    # 跳过不计入战果或扣费。即使最后一行不可直达，也要继续原计划中的免费项目。
    session=vars(ctx).get("energy_session")
    skipped=session.skipped if session is not None else ()
    if skipped:
        # 仅账本已排除的原关算跳过，不借用已领取份数。
        from devtools import run_history
        run_history.mark_skipped(ctx)
        result.append("未开通快速移动，本轮跳过"+"、".join(skipped)+"，未扣这些副本的体力")
    missing=plan.unfinished(count,skipped=skipped)
    if missing and energy_clock.day(int(time.time()))==started:
        detail="、".join(f"{row.stage} {row.runs} 份" for row in missing.rows)
        result.append(f"等待恢复 · 尚余 {detail}，续跑前请重新确认")
    # 只把本轮已分配但不可达的份数留作等待依据，不按玩家填写的整行上限多等。
    held=sum(row.runs*COST for row in plan.allocate(before) if row.stage in skipped)
    return _free(ctx,plan,started,initial,result,publish,held=held)


def _free(ctx,plan,started,initial,result,publish,*,held=0):
    """执行计划的免费项，返回结果。held 为地图不可达而保留的体力，不能计入已花费用。"""
    ctx.log(" · ".join(result))
    # 地产领取本身会产生任务进度。邮件、阶段与行令处理结束后再取漫游任务分。
    ctx.activity_result=None
    previous=None
    missed=[]
    publish("phase",3)
    for key in plan.steps:
        ctx.check()
        if key=="daily":
            publish("phase",4)
        if previous=="mail":
            sequence.handoff(ctx,previous,key)
        ctx.phase=key
        if key in city.PATHS:
            message=sequence.city_step(ctx,key)
        else:
            message=chores.run(ctx,key,footprints=key=="daily")
        ctx.check()
        ctx.log(message)
        # 只有已核实的安全跳过才继续下一项，回执待核和急停沿用运行器原处理。
        if message.startswith("跳过"):
            from devtools import run_history
            run_history.mark_skipped(ctx)
            missed.append(key)
            result.append(message)
        previous=key
    # 当前分不够仍有价值，必须给出明确缺口；不能拿开局读数或「当前没亮灯」代替末次回读。
    final=ctx.activity_result
    if not isinstance(final,footprints.Meter) or final.ready or final.score>=footprints.GOAL and not final.complete:
        raise RuntimeError("活跃或足迹尚待核对，未确认本次领取结果")
    if energy_clock.day(int(time.time()))!=started:
        result.append("跨过凌晨 4 点，以下为新游戏日读数，上一日余项不再续排")
    elif initial is not None and (final.score<initial.score or not set(initial.opened)<=set(final.opened)):
        raise RuntimeError("同一游戏日活跃或足迹回退，请核对当前账号")
    # 第一轮确实读到不足 100 才进入补活跃。主动清空和补活跃互斥，每天单号分别有到账保护。
    if (energy_clock.day(int(time.time()))==started
            and (plan.travel=="drain" or plan.travel=="boost" and final.score<footprints.GOAL)):
        from devtools import daily_coffee
        ctx.check()
        message=daily_coffee.run(ctx,plan.travel,started)
        result.append(message)
        ctx.log(message)
        ctx.check()
        if (failed:=vars(ctx).get("_coffee_failed_closed")) is not None:
            from devtools import run_history
            run_history.mark_skipped(ctx)
            publish("coffee_unmet",(failed.owner,failed.level))
        if energy_clock.day(int(time.time()))!=started:
            raise RuntimeError("营业期间跨过凌晨四点，未追加其他任务")
        # 回到漫游页复核活跃及五档奖励，读数不增加也不再进入咖啡。
        previous=final
        ctx.phase="daily"
        ctx.activity_result=None
        ctx.log(chores.run(ctx,"daily",footprints=True))
        final=ctx.activity_result
        if (not isinstance(final,footprints.Meter) or final.ready or final.score<previous.score
                or not set(previous.opened)<=set(final.opened) or final.score>=footprints.GOAL and not final.complete):
            raise RuntimeError("营业后的活跃或领取记录有变化，请核对当前账号")
    if vars(ctx).get("energy_session") is None:
        publish("activity",final)
    # 此消息只用于给本轮任务定结论。界面显示仍由带账号归属的同步消息负责。
    publish("activity_result",final)
    # 编排器只采纳执行器成功返回的同号结算，不从日志文本推断是否跑完副本。
    session=vars(ctx).get("energy_session")
    if session is not None:
        # 跳过的关名单列给编排器，不借用已领份数，也不靠解析日志决定是否唤醒。
        publish("round_result",(session.key,session.completed,session.last,started,final.complete,
                                session.skipped,held,tuple(missed)))
    result.append(final.describe())
    if not final.complete:
        result.append("本轮到这里，剩余活跃等下次日常")
    return "\n".join(result)
