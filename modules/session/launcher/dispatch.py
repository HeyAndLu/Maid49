"""游戏恢复执行入口。由任务运行器校验后调用，沿用本次控制器和授权。"""
from modules.combat import revival


def revive(ctx):
    """执行恢复任务，返回任务摘要。"""
    result=revival.revive(ctx)
    return result
