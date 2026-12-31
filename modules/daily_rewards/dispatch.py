"""城市及免费日常执行入口。由任务运行器校验后调用，沿用本次控制器和授权。"""
from modules.daily_rewards import city, chores


def run_city(ctx, task_id):
    """进入城市项目或预览，返回任务摘要。"""
    result=city.run(ctx,task_id)
    return result


def run(ctx, task_id, settings):
    """按选择执行免费日常，返回任务摘要。"""
    result = chores.run(ctx,task_id,footprints=settings.footprints)
    return result
