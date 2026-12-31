"""把能核实交接页面的免费项目编成一趟。不能从这里发起领奖消费、充值或连刷。"""
from modules.management.resources import receipts
from modules.recovery import incidents, menu_recovery
from modules.daily_rewards import chores, city
from modules.daily_rewards.click_result import exhausted_read, observed_step
from modules.dungeon import gear, hero
from modules.combat import lineup
from modules.dungeon import materials
from modules.session.navigation import panels
from modules.combat import profiles
from modules.dungeon import tiers
from modules.management.daily_plan import daily_plan
from modules.daily_rewards import footprints
from modules.management.orchestration import job_catalog
from modules.dungeon import material_cards


# 先执行所选单场。地产可产生任务分，行令在任务后收取，漫游放到最后。
CITY=tuple(city.PATHS)
ORDER=("hero","books","gear","estate","mail","stages","passbook","daily","chores")
DUNGEONS=("hero","books","gear")
DAILY=("daily","mail","chores")


def ordered(keys, *, allow_single=False):
    """按固定顺序返回免费任务元组。日常试跑可显式允许单项，普通勾选和命令行联动至少两项。"""
    minimum=1 if allow_single else 2
    if not isinstance(keys,(list,tuple)) or not minimum<=len(keys)<=len(ORDER):
        return ()
    if any(type(k) is not str or k not in ORDER for k in keys) or len(set(keys))!=len(keys):
        return ()
    if "chores" in keys and ("mail" in keys or "daily" in keys) or set(keys)=={"daily","mail"}:
        return ()
    return tuple(k for k in ORDER if k in keys)


def _group(stage):
    """按普通副本全名返回任务组，仅用于权限和交接，实际进本始终读原行。"""
    if stage in material_cards.METHODS:
        return "hero"
    if stage in material_cards.NAMES:
        return "books"
    if stage in gear.NAMES:
        return "gear"
    raise ValueError("日常试跑只支持今日计划中的普通副本")


def prepare_trial(keys,rows,settings):
    """校验免费勾选、今日计划行和试跑设置，返回供看护核对的任务组与逐场快照。"""
    # 每一行都来自今日计划的普通副本选择器。核对原份数字段后仅保留一场，不继承任何额度。
    if type(rows) is not tuple or len(rows)>daily_plan.MAX_RUNS or any(type(r) is not daily_plan.Row for r in rows):
        raise ValueError(f"试跑仅接受最多 {daily_plan.MAX_RUNS} 行普通副本，不能夹带周本或消费计划")
    checked=tuple(daily_plan.Row(r.stage,r.tier,r.runs) for r in rows)
    if len({(r.stage,r.tier) for r in checked})!=len(checked):
        raise ValueError("试跑中同一副本同一阶只能安排一场")
    singles=tuple(daily_plan.Row(r.stage,r.tier) for r in checked)
    # 免费列表不接受副本组名。邮件和漫游恰好成对时沿用原连领入口，不能再叠加单独领取。
    if keys is None:
        keys=()
    if type(keys) not in (tuple,list) or len(keys)>len(CITY)+len(DAILY):
        raise ValueError("请用勾选清单确认免费日常")
    keys=tuple(keys)
    if any(type(k) is not str or k not in CITY+DAILY for k in keys):
        raise ValueError("日常试跑只允许勾选免费项目，普通副本请按行选择")
    free=tuple(job_catalog.arrange(keys))
    if settings.footprints and not ("daily" in free or "chores" in free):
        raise ValueError("领取足迹需要同时选择城中漫游")
    # 只对权限摘要合并同组项目。实际场次、先后顺序、难度都以 singles 为准。
    groups=tuple(dict.fromkeys(_group(r.stage) for r in singles))
    plan=ordered(groups+free,allow_single=True)
    if not plan:
        raise ValueError("请至少选择一项试跑内容，免费项目不可重复")
    return plan,singles


def _home(page):
    """只接受主菜单或安全的空闲城市。弹窗后面的探索快捷键不能作为交接依据。"""
    page.safe()
    return (not page.has("是否","确认","取消","进入历练","击败所有敌人","领取奖励","放弃奖励",
                         "点击空白区域","已获得","挑战失败","暂停中")
            and not page.blocking_notice() and not page.conversation_prompt()
            and (page.main_menu() or page.world()))


def handoff(ctx,previous,upcoming):
    """只有上一项正常结束或已确认安全跳过才能调用。最后一项由执行器统一收尾。"""
    if previous not in ORDER or upcoming not in ORDER:
        raise ValueError("未登记的连续执行项目，未交接")
    from modules.session.navigation import menu_return
    menu_return.handoff(ctx)


def run_method(ctx,settings):
    """按已确认的手法副本在当前控制器执行单场，返回战斗结果。英雄的道路保留专用入口。"""
    if settings.method_stage==panels.HERO:
        return hero.run(ctx,tier=settings.tier,seek_reward=settings.approach)
    return materials.run(ctx,settings.method_stage,tier=settings.tier,seek_reward=settings.approach)


def free_stage(ctx,name,operation,*,preview=False):
    """只处理免费单场和选阶。地图双重核实不能直达且已退回，才标成跳过并交给正常菜单收尾。"""
    from modules.management.orchestration import run_history
    try:
        result=operation()
    except panels.TravelUnavailable:
        if ctx.paid:
            raise
        ctx.check()
        receipts.require_settled(ctx)
        ctx._menu_reward=False
        ctx._menu_stage=None
        run_history.mark_skipped(ctx)
        return f"跳过{name} · 地图未开通快速移动，已退回列表，未追踪、未进本"
    if preview:
        ctx._menu_stage=name
        return f"{name}  ·  {tiers.title(result)}，已核实选阶，未进本"
    ctx._menu_reward=True
    return result


def free_battle(ctx,key,settings):
    """单场按钮和免费联动共用同一关名与原动作，跳过的关不能继承上场的奖励标记。"""
    if key=="hero":
        return free_stage(ctx,settings.method_stage,lambda:run_method(ctx,settings))
    if key=="gear":
        name,module=settings.gear_stage,gear
    elif key=="books":
        name,module=settings.material_stage,materials
    else:
        raise ValueError("未知普通历练，未运行")
    return free_stage(ctx,name,lambda:module.run(ctx,name,tier=settings.tier,seek_reward=settings.approach))


def _trial_battle(ctx,row):
    """试跑当前行到奖励点。不传额度，只准在本局找回标记，不开新局或领取。"""
    from modules.dungeon.repeat import dungeon_recovery
    ctx.check()
    ctx.last_dungeon=None
    # 材料入口离场时已检查双帧白标，先保存其焦点序号，不能把切窗后的新帧算作该次证据。
    epoch=None
    # 只对本次免费试跑的当前行开放选阶补读。离场、异常与 F9 都撤销，普通联动没有该标记。
    ctx._trial_row=row
    try:
        if row.stage==panels.HERO:
            hero.run(ctx,tier=row.tier,seek_reward=False)
        elif row.stage in gear.NAMES:
            gear.run(ctx,row.stage,tier=row.tier,seek_reward=False)
        else:
            materials.run(ctx,row.stage,tier=row.tier,seek_reward=False)
            epoch=ctx.frame_epoch
    finally:
        ctx._trial_row=None
    # 必须是本场真正按下的进入按钮。0 阶只表示最高已解锁，实际落点仍需落在一至六阶。
    ctx.check()
    ctx.phase="seek"
    entry=ctx.last_dungeon
    if (type(entry) is not tuple or len(entry)!=2 or entry[0]!=row.stage or type(entry[1]) is not int
            or entry[1] not in range(1,7) or row.tier and entry[1]!=row.tier or vars(ctx).get("_reward_opened")):
        incidents.signal(ctx,"wrong_view")
        raise RuntimeError("未核实本场试跑的关卡和阶数，未接近奖励")
    # 与日常共用战后纠错。材料的双帧证据仅供当前前台首次定位，不能替代走路或开启交互前的复查。
    return dungeon_recovery.after_win(ctx,*entry,observed_epoch=epoch)


def free_item(ctx,key,*,marks=False):
    """单项普通入口缺字不取消其他免费任务。漫游终态、领后回执和当前动作不由此处代判。"""
    optional=key in CITY or key=="mail" or key=="daily" and ctx.task_id=="sequence"
    origin=menu_recovery._scope(ctx) if optional else None
    try:
        if key in CITY:
            return city_step(ctx,key)
        return chores.run(ctx,key,footprints=marks)
    except RuntimeError as error:
        if not optional or not exhausted_read(ctx,error,origin):
            raise
        return "跳过"+job_catalog.lookup(key).name+" · 入口或目标补读后仍不清楚，未确认完成"


def city_step(ctx,key):
    """运行本轮选定的免费城市项目 key。只有已证实未进目标且仍在主菜单时才返回跳过说明。"""
    try:
        return city.run(ctx,key)
    except city.MenuUnavailable:
        # 未进入目标，不发返回键。领取中断、登录、F9 和未知页面都不属于此异常。
        incidents.signal(ctx,"same_page")
        ctx.check()
        title={"estate":"地产","stages":"阶段计划","passbook":"侦探行令"}[key]
        return "跳过"+title+" · 菜单多次未切页，未进入领取"


def item_caption(value):
    """核对执行端发来的当前项，返回右栏标题和项目名。只允许任务目录中的名称，不解析日志或恢复计划。"""
    if type(value) not in (tuple,list) or len(value)!=6:
        raise ValueError("当前项目格式不完整")
    index,total,trial,key,stage,tier=value
    # 一次试跑至多有八行普通副本和勾选的免费项目。序号包含跳过项，不代表已经完成的场次。
    limit=daily_plan.MAX_RUNS+len(CITY)+len(DAILY) if trial else len(ORDER)
    if (type(index) is not int or type(total) is not int or not 1<=index<=total<=limit
            or type(trial) is not bool or type(key) is not str or key not in ORDER):
        raise ValueError("当前项目编号不正确")
    if key in DUNGEONS:
        if type(stage) is not str or stage not in daily_plan.STAGES or _group(stage)!=key:
            raise ValueError("当前关卡与项目不符")
        # 零阶只显示下单时选择的最高已解锁，实际阶数仍以选阶后的游戏回执为准。
        name=stage+" · "+tiers.title(tier)
    else:
        if stage is not None or tier is not None:
            raise ValueError("非副本项目没有选阶")
        name=job_catalog.lookup(key).name
    title="日常试跑" if trial else "连续执行"
    return f"{title}  ·  第 {index}/{total} 项",name


@observed_step
def run(ctx,plan,settings,tasks,*,trial_rows=None):
    """共享窗口与急停标志，按确认时的顺序执行。没开通快速移动的试跑项退回后单独跳过。"""
    from modules.management.orchestration import feedback, run_history
    if type(plan) is not tuple or not plan or ordered(plan,allow_single=True)!=plan:
        raise ValueError("联动任务次序或内容不正确")
    if trial_rows is None:
        steps=tuple((key,None) for key in plan)
    else:
        # 仅执行已核实的逐行快照。不能把摘要中的组名再当成额外一场。
        free=tuple(key for key in plan if key not in DUNGEONS)
        if ctx.paid or prepare_trial(free,trial_rows,settings)!=(plan,trial_rows):
            raise ValueError("试跑清单已变化或带有消费授权，未执行")
        steps=tuple((_group(r.stage),r) for r in trial_rows)+tuple((key,None) for key in free)
    results=[]
    missed_marks=False
    # 退过地图的跳过行也必须回菜单核号。只有已确认战后的行才有奖励标记。
    previous=None
    for i,(key,row) in enumerate(steps):
        ctx.check()
        receipts.require_settled(ctx)
        if previous is not None:
            handoff(ctx,previous,key)
        previous=key
        ctx.check()
        ctx.phase=key
        # 日志显示确认时的具体副本，便于核对联动任务。
        if row is not None:
            name=f"{row.stage} · {tiers.title(row.tier)}"
        elif key=="hero":
            name=settings.method_stage
        elif key=="books":
            name=settings.material_stage
        elif key=="gear":
            name=settings.gear_stage
        else:
            name=tasks(key).name
        # 交接成功后才公布当前项。只传本项的显示信息，不传计划、额度、账目和后续指令。
        notify=vars(ctx).get("on_update")
        if notify is not None:
            stage=tier=None
            if key in DUNGEONS:
                stage=row.stage if row is not None else name
                tier=row.tier if row is not None else settings.tier
            notify("sequence_item",(i+1,len(steps),trial_rows is not None,key,stage,tier))
        ctx.log(f"第 {i+1}/{len(steps)} 项  ·  {name}")
        if key in DAILY or key in CITY:
            result=free_item(ctx,key,marks=settings.footprints and key in ("daily","chores"))
        else:
            # 仅单场历练需要队伍，同一段不更换成员，后续沿用实测站位。
            ctx.party_stage=row.stage if row is not None else name
            if ctx.battle.style==profiles.TEAM and ctx.formation is None:
                ctx.formation=lineup.prepare(ctx,ctx.battle)
            tier=row.tier if row is not None else settings.tier
            ctx.log(f"{settings.battle.style}模式  ·  {tiers.title(tier)}")
            if row is not None:
                try:
                    result=_trial_battle(ctx,row)
                    # 仅战后确实核到交互并正常返回时记录，跳过的关卡不能标成到过奖励点。
                    feedback.reward(ctx,"trial_resume")
                except panels.EarlierReward:
                    # 未领奖励会暂时占用原沙漏。保留这一份，按普通战后返回流程接到下一项。
                    ctx.check()
                    receipts.require_settled(ctx)
                    run_history.mark_skipped(ctx)
                    results.append("跳过"+name)
                    ctx._menu_reward=True
                    ctx.log("跳过"+name+" · 上次奖励仍在，未领取")
                    continue
                except panels.TravelUnavailable:
                    ctx.check()
                    receipts.require_settled(ctx)
                    ctx._menu_reward=False
                    run_history.mark_skipped(ctx)
                    results.append("跳过"+name)
                    ctx.log("跳过"+name+" · 地图尚未开通快速移动")
                    continue
                ctx._menu_reward=True
            else:
                result=free_battle(ctx,key,settings)
        ctx.check()
        receipts.require_settled(ctx)
        ctx.log(name+"  ·  "+result)
        # 与结果清单使用同一口径。普通“没有可领取”是正常核对，不能误报为入口故障。
        if result.startswith("跳过"):
            run_history.mark_skipped(ctx)
            if key in ("daily","chores") and ctx.activity_result is None:
                missed_marks=True
        results.append(("跳过" if result.startswith("跳过") else "")+name)
    message=f"已处理 {len(results)} 项  ·  "+"、".join(results)
    # 联动结果保留实际分数和已领档位。不能把队列走完等同于活跃已经满分。
    state=vars(ctx).get("activity_result")
    # 与今日计划一样，只有已读到足迹终态才报告完成。不到满分也不追加任何补活跃操作。
    if settings.footprints and any(k in plan for k in ("daily","chores")):
        if missed_marks:
            return message+"\n漫游或足迹补读未确认，未领取足迹奖励"
        if not isinstance(state,footprints.Meter) or state.ready or state.score>=footprints.GOAL and not state.complete:
            incidents.signal(ctx,"daily")
            raise RuntimeError("未核实漫游足迹的最终状态，未重复领取")
        message+="\n"+state.describe()
    return message
