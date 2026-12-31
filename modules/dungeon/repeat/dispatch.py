"""连刷与单领执行入口。由任务运行器校验后调用，沿用本次控制器和授权。"""
from modules.dungeon.repeat import repeat, supplies


def run(ctx, quota, settings):
    """按已核定的额度连刷，返回任务摘要。"""
    result=repeat.run(ctx,quota,tier=settings.tier,refill_keep=settings.refill_keep,
                      threshold_mode=settings.threshold_mode)
    return result


def single(ctx):
    """执行单次领取，返回任务摘要。"""
    result = supplies.single(ctx)
    return result
