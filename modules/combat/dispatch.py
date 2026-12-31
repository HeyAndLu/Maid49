"""战斗与配队执行入口。由任务运行器校验后调用，沿用本次控制器和授权。"""
from modules.combat import lineup, profiles
from modules.dungeon import tiers


def prepare(ctx, settings):
    """普通战斗开始前确认队伍并记录阶数，周本不走本入口。"""
    if ctx.battle.style==profiles.TEAM:
        ctx.formation=lineup.prepare(ctx,ctx.battle)
    ctx.log(f"{ctx.battle.style}模式  ·  {tiers.title(settings.tier)}")


def party(ctx):
    """读取备战队伍说明，返回任务摘要。"""
    result=lineup.prepare(ctx,ctx.battle).describe()
    return result
