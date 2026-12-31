"""普通历练执行入口。由任务运行器校验后调用，沿用本次控制器和授权。"""
from modules.dungeon import gear
from modules.session.navigation import panels
from modules.dungeon import materials
from modules.management.daily_plan import sequence
from modules.dungeon.repeat import beacon


def gear_map(ctx, settings):
    """只定位行装地图，返回任务摘要。"""
    position=gear.navigate(ctx,settings.gear_stage,preview=True,map_only=True)
    from modules.dungeon import gear_survey
    nav=gear_survey.Navigation(ctx)
    gear_survey._confirm(nav,position)
    gear_survey._back(nav,position)
    result=gear.map_text(position)+" · 未传送"
    return result


def gear_survey(ctx):
    """轮查行装，返回任务摘要。"""
    from modules.dungeon import gear_survey
    result=gear_survey.run(ctx)
    return result


def gear_preview(ctx,settings):
    """行装只到选阶，返回任务摘要。"""
    name=settings.gear_stage
    return sequence.free_stage(ctx,name,lambda:gear.navigate(ctx,name,tier=settings.tier,preview=True),preview=True)


def preview(ctx,task_id,settings):
    """手法或材料只到选阶，返回任务摘要。"""
    name=settings.method_stage if task_id=="hero_preview" else settings.material_stage
    navigator=panels if name==panels.HERO else materials
    return sequence.free_stage(ctx,name,lambda:navigator.navigate(ctx,name,tier=settings.tier,preview=True),preview=True)


def hero(ctx,settings):
    """执行本次选定的手法关。"""
    return sequence.free_battle(ctx,"hero",settings)


def gear_run(ctx,settings):
    """执行行装关。"""
    return sequence.free_battle(ctx,"gear",settings)


def books(ctx,settings):
    """执行材料关。"""
    return sequence.free_battle(ctx,"books",settings)


def reward_reach(ctx):
    """接近奖励点，不打开选项，返回任务摘要。"""
    # 寻路测试和手工换位只到交互前，不传递费用、领取或任何再战操作。
    ctx.phase="seek"
    result=beacon.seek(ctx,open_options=False)
    return result


def seek(ctx):
    """寻找奖励点，返回任务摘要。"""
    result = beacon.seek(ctx)
    return result
