"""咖啡执行入口。由任务运行器校验后调用，沿用本次控制器和授权。"""
from modules.coffee import barista as coffee
from modules.coffee.coffee_clicks import coffee_entry
from modules.session.navigation import activities
from modules.recovery import incidents, supervisor as recovery


@coffee_entry
def preview(ctx, task_id, settings):
    """预览咖啡或峰值营业，返回任务摘要。"""
    role={"chapter":settings.vine_chapter} if settings.vine_chapter else {}
    result=activities.preview(ctx,task_id.split("_")[0],level=settings.level,room=settings.vine_level,**role)
    return result


@coffee_entry
def run(ctx, task_id, settings, push_coffee, modes, log):
    """按本局模式执行并核查行程回执，返回任务摘要。"""
    automatic=settings.coffee_auto
    if (type(automatic) is not bool or vars(ctx).get("coffee_auto",False) is not automatic
            or automatic and (settings.resume or push_coffee or settings.coffee_cost is not None
                              or task_id!=ctx.task_id or not ctx.paid)):
        raise ValueError("本次单局营业方式与确认内容不符，未开始制作")
    if not settings.resume:
        if task_id=="coffee":
            # 显式 None 表示首个零星关（含推关）。只供导航判断旧关价签是否与本次选择有关。
            screen,_=activities.prepare(ctx,"coffee",coffee_level=settings.level)
        else:
            # 五杯由导航按原任务认第七关；峰值不借用日常关号。
            screen,_=activities.prepare(ctx,"peak" if task_id=="peak" else "coffee")
        if screen.tag==coffee.PEAK_LOCKED:
            return screen.tag+" · 未开始制作"
    if push_coffee:
        from modules.coffee import coffee_series
        result=coffee_series.progress(ctx,settings.coffee_budget)
    else:
        result=coffee.run(ctx,modes[task_id],level=settings.level,resume=settings.resume)
    if vars(ctx).get("coffee_ticket") is not None:
        # 没有读清本局的领取结果时，不得把制作完成当成已经领到，也不能重开。
        incidents.signal(ctx,"receipt",frame=vars(ctx).get("_frame"),pending=True,can_repeat=False)
        recovery.record(ctx,task_id,"itinerary_uncertain","locked")
        log(result)
        raise RuntimeError("本局结果没有读清，未重复点击。行程以下次刷新为准")
    ctx.check()
    return result
