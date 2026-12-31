"""周本执行入口。由任务运行器校验后调用，沿用本次控制器和授权。"""


def _first(ctx,settings,order):
    """计划首场只导航一次。返回选阶证据和是否可以原页开战，不向查询授予消费。"""
    from modules.combat import combat
    from modules.management.resources import receipts
    from modules.weekly import case_review,weekly_plan
    session=ctx.energy_session
    owner=session.key
    if (ctx.task_id!="case_run" or not ctx.paid or not owner or owner!=ctx.cycle_owner
            or ctx.case_order is not order or not callable(ctx.on_update)):
        raise RuntimeError("周本首场缺少原任务、账号或回执通道，未开始")
    receipts.require_settled(ctx)
    receipts.check_day(ctx)
    # 同号本周记录已满只查次数。已有设置证明不再访问设置页，不读取历史体力。
    from modules.daily_rewards import monthly
    prepare=not combat.confirmed(ctx) and order.prepare_first(session.book,owner)
    # 不把只看余次的首场当作正式挑战。真要检查设置时，允许接住换日后刚出现的领前卡。
    ctx.auto_monthly=prepare and not combat.precise(ctx) and monthly.enabled(ctx.task_id,settings)

    def check():
        ctx.check()
        receipts.check_day(ctx)
        if (ctx.energy_session is not session or ctx.case_order is not order or session.key!=owner
                or ctx.cycle_owner!=owner or vars(ctx).get("last_dungeon") or ctx.claim_attempted
                or vars(ctx).get("case_started") or vars(ctx).get("_sent")):
            raise RuntimeError("周本选阶后原任务或送达状态有变，未继续")
        receipts.require_settled(ctx)

    # 先读当前档的共享数字。排到别关、已领满或余额不足时不选阶，也不要求目标档已开放。
    probe=case_review.plan_page(ctx,settings.case_stage,settings.tier,prepare=prepare)
    check()
    current=probe[0]
    todo=weekly_plan.remaining(order.initial.cases,owner,current.remaining,book=session.book)
    start=bool(todo and todo[0]==order.row and current.energy>=order.reserve+case_review.PRICE
               and combat.confirmed(ctx))
    selected=case_review.plan_selection(ctx,probe,settings.tier if start else None)
    entry,page,frame=selected
    # 通知已交今日计划按号查锁。只接受实际所选档，不能拿换阶前的余额作为报价。
    check()
    if start:
        single=weekly_plan.Order(order.row,order.day,order.reserve,current.remaining)
        single.validate(ctx.task_id,settings,owner)
        if not single.match(entry) or not combat.confirmed(ctx):
            raise RuntimeError("周本原关、档位、余额或战斗设置变化，未入场")
        session.authorize(ctx,("case_run",),expected_account=owner)
        # 所有读帧、取数及旧票核对已结束，后续看护只绑定这一次明确的原关余次。
        ctx.case_order=single
        ctx.auto_monthly=monthly.enabled(ctx.task_id,settings)
    else:
        ctx.auto_monthly=False
        # 原关已领完、当前余项应换本或余额不足。只退出本次选阶，不走已结清的离场路径。
        from modules.management.orchestration import run_history
        recent=case_review._recent(ctx)
        if frame is not recent:
            page,frame=case_review.wait_entry(ctx,entry.name,initial=recent)
        case_review.return_from_preview(ctx,entry.name,page,frame)
        run_history.mark_skipped(ctx)
    ctx.on_update("case_schedule",(order,entry,todo,start))
    return selected,start


def run(ctx, task_id, settings, case_order):
    """使用周本独立队伍，核实原关选阶后返回，返回任务摘要。"""
    # 周本出战阵容取自独立备战页，不能把城市队伍强行用到首领战。
    from modules.control import desktop
    from modules.recovery import incidents
    try:
        from modules.weekly import case_review
        selected=None
        if case_order is not None and case_order.initial is not None:
            selected,start=_first(ctx,settings,case_order)
            if not start:
                return selected[0].describe()+" · 已核实本周安排，本次未开战"
        output=case_review.run(ctx,settings.case_stage,settings.tier,preview=task_id=="case_preview",first=selected)
        # 计划与单独周本均只从刚核实的同名选阶退出。主菜单另由外层取新帧确认。
        if task_id=="case_run":
            case_review.return_from_preview(ctx,settings.case_stage,None,None,settled=True)
        else:
            page,frame=case_review.wait_entry(ctx,settings.case_stage,initial=case_review._recent(ctx))
            case_review.return_from_preview(ctx,settings.case_stage,page,frame)
        return output
    except desktop.Stopped:
        raise
    except Exception as error:
        # 回调、战斗交接、退层均可能在局部识别以外失败。只报现有证据，不改类型或清票。
        if not ctx.stop.is_set():
            incidents.signal(ctx,"exception",frame=getattr(error,"frame",None),error=error,
                             pending=bool(getattr(vars(ctx).get("run_record"),"pending",None)))
        raise
