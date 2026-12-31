"""今日计划及任务联动执行入口。由任务运行器校验后调用，沿用本次控制器和授权。"""
from modules.management.daily_plan import sequence


def run(ctx, plan):
    """执行已校验的今日计划，返回任务摘要。"""
    from modules.management.daily_plan import daily_runner
    result=daily_runner.run(ctx,plan)
    return result


def run_sequence(ctx, plan, settings, task, trial_rows):
    """按冻结顺序执行联动或试跑，返回任务摘要。"""
    result=sequence.run(ctx,plan,settings,task,trial_rows=trial_rows)
    return result
