"""任务运行器。先验证本次选择和资源授权，再绑定一个游戏窗口执行。"""
import threading
import time
from types import SimpleNamespace
from dataclasses import dataclass

import desktop
import barista as coffee
import vine
import vision
from devtools import beacon, chores, energy, supplies, repeat, recovery
from devtools import activities, lineup, profiles, tiers, panels,sequence,receipts,city,passbook,stages,estate,gear
from devtools import material_cards,materials,daily_plan,energy_clock,monthly
from engine import direction
from devtools import job_catalog as catalog
from devtools import run_history


# 任务目录按界面能力分组，兼容现有图形和命令行入口使用的公开名称。
AVAILABLE_TASKS=catalog.selectable()
CHECKS=catalog.previews()
task=catalog.lookup
queue=catalog.arrange
EXIT_OK=catalog.Outcome.FINISHED
EXIT_FAILED=catalog.Outcome.FAILED
EXIT_STOPPED=catalog.Outcome.CANCELLED


@dataclass(frozen=True)
class Settings:
    """一次任务的非消费选项。费用、预算和是否允许恢复均由独立入口确认。"""
    battle: profiles.Battle=profiles.Battle()
    tier: int=0
    approach: bool=True
    level: int | None=None
    resume: bool=False
    vine_level: str | None=None
    focus_game: bool=False
    repeat_stage: str=panels.BOOK
    # 单独打开才允许在确认文字任务后，领取左侧已亮灯的免费档位。
    footprints: bool=False
    # 仅用于红藤首局的四项引导；未勾选时遇到指定收买就停下。
    tutorial_clues:bool=False
    # 单场目标和有预算的目标分别冻结，防止切换单场套装改变连刷的实际开销去向。
    gear_stage:str=gear.NAMES[0]
    # 普通局只用当局临时线索构筑，不继承教学指引，也不使用任何局外货币。
    build_deck:bool=False
    # 单场材料本与扣精力的连刷目标分开保存。旧命令省略材料名仍选实战锻炼。
    material_stage:str=panels.BOOK
    # 普通竞秘局内保留原手牌和购买回执，是否主动切回由整轮 focus_game 决定。
    vine_focus:bool=False
    # 空字符串保留原有的纯诊断和命令行行为，图形界面只有指定任务才会传入账号记录方式。
    profile:str=""
    # 只确认当次咖啡新开局的精确行程，0 或空值都不代表免费。
    coffee_cost:int|None=None
    # 仅在载入当日余项时校验，普通草稿不继承任何账号指纹。
    required_profile:str|None=None
    # 定向仅在显式开启普通局商店后使用。独立字段放在末尾，保留旧调用的位置顺序。
    build_direction:str=direction.AUTO
    # 0 沿用大厅角色。独立字段防止把角色 02 误当成第一组的包厢 II。
    vine_chapter:int=0
    # 日常营业按关推进时使用本次总上限；单局、预览、接手和峰值均不得继承。
    coffee_budget:int|None=None
    # 手法积累单场和预览共用，末尾追加以保留旧位置参数及默认首领。
    method_stage:str=panels.HERO
    # 周本只接受自主选中的完整关名。空值没有默认开战目标，普通本和队列均不得携带此字段。
    case_stage:str=""
    # 只在正式任务和主动更新时处理已生效的月卡，不改变日常勾选、预算或只读入口。
    auto_monthly:bool=True
    # 独立连刷的停止条件。None 表示禁止使用体力药，0 表示允许使用现有库存。
    refill_keep:int|None=None
    threshold_mode:bool=False

    def __post_init__(self):
        """提前校验界面和命令行传来的档位与开关，不能借布尔值或空字符串绕过。"""
        tiers.validate(self.tier)
        if type(self.threshold_mode) is not bool or (self.refill_keep is not None and
                (type(self.refill_keep) is not int or not 0<=self.refill_keep<=9999)):
            raise ValueError("请填写需要保留的体力药瓶数")
        if type(self.auto_monthly) is not bool:
            raise ValueError("自动领取当日月卡必须是开关")
        if self.coffee_cost is not None and not receipts.valid_price(self.coffee_cost):
            raise ValueError("咖啡开局须为已适配的行程票价，请先预览核对")
        if self.coffee_budget is not None and (type(self.coffee_budget) is not int
                or not 1<=self.coffee_budget<=coffee.MAX_BUDGET or self.resume
                or self.level is not None or self.coffee_cost is not None):
            raise ValueError(f"日常推关仅使用 1 至 {coffee.MAX_BUDGET} 点行程上限，不能指定关卡、单局价或接手")
        if self.profile not in ("",*energy_clock.PROFILES):
            raise ValueError("请选择账号记录方式")
        energy_clock.verify_slot(self.profile,self.required_profile)
        if type(self.vine_focus) is not bool:
            raise ValueError("红藤失焦续局必须是开关")
        object.__setattr__(self,"gear_stage",gear.resolve(self.gear_stage))
        if type(self.method_stage) is not str or self.method_stage not in material_cards.METHODS:
            raise ValueError("手法积累只能选择该页的六个副本")
        if type(self.case_stage) is not str or self.case_stage not in ("",*material_cards.CASES):
            raise ValueError("周本名称无效，请在重案回顾中重新选择")
        if type(self.material_stage) is not str or self.material_stage not in material_cards.NAMES:
            raise ValueError("材料本只能选择日常筹备或潜质探索的十个副本")
        if type(self.repeat_stage) is not str or self.repeat_stage not in daily_plan.STAGES:
            raise ValueError("本次连续刷本的目标不正确")
        if not isinstance(self.battle,profiles.Battle):
            raise ValueError("缺少已校验的战斗模式")
        if any(type(v) is not bool for v in (self.approach,self.resume,self.focus_game,self.footprints,self.tutorial_clues)):
            raise ValueError("自动接近、接手、切回游戏、足迹和教学线索必须是开关")
        if self.level is not None and (type(self.level) is not int or not 1<=self.level<=7):
            raise ValueError("咖啡日常营业仅支持第 1 至 7 关")
        if type(self.vine_chapter) is not int or not 0<=self.vine_chapter<len(vine.vine_ui.CHAPTERS):
            raise ValueError("红藤角色编号只能是 1 至 6，或沿用当前角色")
        if self.vine_level is not None and self.vine_level not in vine.ROOM_CHOICES:
            raise ValueError("竞秘难度只能是当前、自动推关、最高已解锁或 I 至 VIII")
        if self.tutorial_clues and self.vine_level not in (None,"I"):
            raise ValueError("教学临时线索只适用于第一包厢或接手已有教学")
        if type(self.build_deck) is not bool or self.build_deck and self.tutorial_clues:
            raise ValueError("普通构筑须单独开启，不能和首局教学同时启用")
        if (type(self.build_direction) is not str or self.build_direction not in direction.OPTIONS
                or self.build_direction!=direction.AUTO and not self.build_deck):
            raise ValueError("定向打法需要开启普通局构筑，再选择同族、双发、连环或成对")


# 仅在玩家执行以下任务时核实读数。空闲时间只按本机的两个时钟更新。
DASHBOARD=frozenset((*sequence.DUNGEONS,"hero_preview","book_preview","gear_preview","case_preview","case_run",
                     "daily_plan","energy_read","repeat","single","estate","daily","chores",
                     "coffee_preview","peak_preview","vine_preview","travel_read"))


def tracks_dashboard(task_id,plan=None):
    """决定是否同步本机概览。联动配置时尚未冻结队列，执行时再按实际勾选的单项排除无关任务。"""
    if task_id=="sequence":
        return plan is None or any(key in DASHBOARD for key in plan)
    return task_id in DASHBOARD


def needs_profile(task_id,recover):
    """返回入口是否需要传记录方式。单独邮件仅为断线后同号复核选用账号，不刷新精力概览。"""
    return tracks_dashboard(task_id) or task_id=="mail" and recover


def estimate(ctx, plan):
    """根据两帧一致的右上角精力，以用户填写的单次、保留、上限试算，不进入关卡。"""
    cost, reserve, limit = plan
    # 漏一帧只清空连续计数。已读到的另一份真实余额、行程或遮挡，不能用后来的多数覆盖。
    before=previous=None
    for fresh in vision.pairs(ctx,pause=.12):
        if fresh is None:
            previous=None
            continue
        second=vision.scan(fresh).safe()
        if second.blocking_notice():
            raise RuntimeError("试算时出现其他提示，未记录精力")
        after=energy.on_page(fresh,second,strict=True)
        if after is None:
            if energy.available(second,300) is not None or any("/240" in t.text and t.y<145 for t in second.labels):
                raise RuntimeError("精力读数不明确，未试算")
            previous=None
            continue
        if before is not None and after!=before:
            raise RuntimeError("前后精力读数冲突，未试算")
        before=after
        if previous:
            frame,first=previous
            break
        previous=fresh,second
    else:
        raise RuntimeError("未连续读到相同的精力。请打开待办事项的历练页，露出右上角精力")
    source = "按填写值试算"
    if supplies.cards(first) or supplies.cards(second):
        # 日常筹备可从三张卡同时读价。两帧冲突、价格变化或填写值不一致时不继续。
        a, b = supplies.cost(frame, first), supplies.cost(fresh, second)
        if a is None or a != b:
            raise RuntimeError("材料本单次精力不明确，未试算")
        if a != cost:
            raise RuntimeError(f"游戏显示单次 {a} 点，和填写值不符，未试算")
        source = "日常筹备 · 画面已核价"
    ctx.check()
    # 试算只把画面中的两次一致读数用于本次计算，不识别账号、不写余额、计时或登录进度。
    runs = energy.budget(before, cost, reserve, limit)
    return (f"{source} · 当前精力 {before}/240，每次按 {cost} 点，保留 {reserve} 点，"
            f"上限 {limit} 次，可打 {runs} 次，预计剩余 {before-runs*cost} 点。未进本")


def watch_focus(ctx, ready):
    """只记录失焦。无消费牌局可等待恢复，其他任务停下，窗口消失仍交给主线程核实。"""
    if ready.is_set():
        hwnd = ctx.game.hwnd
        if desktop.gui.GetForegroundWindow() != hwnd:
            if desktop.gui.IsWindow(hwnd):
                desktop.note_focus_loss(ctx)
            elif ctx.game.hwnd == hwnd:
                ready.clear()


def _vine_book(ctx,settings,paid):
    """构筑进度默认只保留在内存。启用本机保存后也只对已识别的同一账号、本次进程使用。"""
    from devtools.vine_history import Session
    owner=None
    if ctx.preferences.save_vine:
        if paid:
            owner=ctx.energy_session.verify_account(ctx)
        else:
            from contextlib import closing
            with closing(energy_clock.Book()) as book:
                owner=energy_clock.identify(ctx,book)
        if owner is None:
            ctx.log("未核实本次账号，不读取或保存本局进度")
    ctx.vine_book=Session(ctx,owner=owner)


def prepare_trial(keys,rows,settings):
    """在启动游戏或请求前台前核对试跑，返回任务组摘要与每行一场的不可变快照。

    keys 仅含免费勾选，rows 是普通副本元组。摘要用于核对领取范围，不代替原勾选再次提交。
    """
    # 先拒绝接手续局、其他玩法和付费选项，再检查整个任务清单，最后才允许进入登录预检。
    if (type(settings) is not Settings or settings.resume or settings.required_profile is not None
            or settings.case_stage or settings.refill_keep is not None or settings.threshold_mode
            or settings.coffee_cost is not None or settings.coffee_budget is not None or settings.level is not None
            or settings.vine_level is not None or settings.vine_chapter or settings.vine_focus
            or settings.tutorial_clues or settings.build_deck):
        raise ValueError("日常试跑不接受续局、周本、行程、用药或其他消费选项")
    plan,singles=sequence.prepare_trial(keys,rows,settings)
    if singles and not settings.approach:
        raise ValueError("副本试跑固定为单场并接近奖励点，不打开领取选项")
    return plan,singles


def execute(task_id, stop, log, focus_wait=20, plan=None, recover=False, settings=None, on_roster=None,estate_sent=None,
            *,expected_game=None,on_update=None,expected_account=None,case_order=None,trial_rows=None):
    """按 task_id 和冻结的 settings、plan 执行一次，返回摘要。case_order 为周本优先时的本场条件。

    stop、log 和 focus_wait 分别控制取消、日志和前台等待时限。recover 仅允许受限恢复。
    on_roster、on_update 投递界面回执，estate_sent 在窗口内去重。接手时只核对本机同号同窗口的最后一条进度。
    expected_game 绑定交接前后的同一窗口，不能代替实际账号、界面或消费核对。
    expected_account 由跨阶段日常或周本限定同一匿名账号。只在内存比较，不用作识别凭据。
    trial_rows 只用于 sequence，传空元组表示只试跑勾选的免费项，省略则保持原任务联动。
    """
    if settings is None:
        settings=Settings()
    if not isinstance(settings,Settings):
        raise ValueError("任务选项格式不正确")
    if task_id!="estimate":
        # 命令行直接调用本入口，图形端和分身则沿用用户确认时的原日。任务中途不重新签发额度。
        today=energy_clock.day(int(time.time()))
        if getattr(stop,"_maid49_day",None) is None:
            stop._maid49_day=today
        elif stop._maid49_day!=today:
            raise RuntimeError("已跨游戏日，请重新确认本次任务")
    if trial_rows is not None:
        if task_id!="sequence" or case_order is not None or expected_account is not None:
            raise ValueError("日常试跑不得接入其他任务、周本或跨日重启")
        plan,trial_rows=prepare_trial(plan,trial_rows,settings)
    # 收费只从单独确认的周本任务产生，绝不接手战斗、借用普通连刷授权、断线后重放或切换手动档案。
    if task_id!="repeat" and (settings.refill_keep is not None or settings.threshold_mode):
        raise ValueError("连续刷本的用药和停刷条件不得用于其他任务")
    weekly=task_id in ("case_run","case_preview")
    if case_order is not None:
        from devtools import weekly_plan
        if not weekly or expected_game is None or type(case_order) is not weekly_plan.Order:
            raise ValueError("周本衔接需要本轮的游戏窗口和挑战条件")
        case_order.validate(task_id,settings,expected_account)
    if weekly!=bool(settings.case_stage):
        raise ValueError("重案回顾须单独选择目标，不能夹到其他任务")
    if weekly:
        if (recover or settings.resume or settings.footprints or settings.level is not None or settings.vine_level
                or settings.profile!=energy_clock.AUTO or (expected_game is not None and case_order is None
                    and getattr(stop,"_maid49_manual",None)!=expected_game)
                or task_id=="case_preview" and plan is not None
                or task_id=="case_run" and (type(plan) is not int or plan!=energy_clock.CASE_COST)):
            raise ValueError("重案回顾仅允许自动识别账号，选阶不花精力，单次打领奖须独立确认 60 点")
    advancing=settings.vine_level==vine.vine_ui.ADVANCE
    if (settings.vine_chapter or advancing) and (task_id not in ("vine","vine_preview") or settings.resume):
        raise ValueError("角色和推关选项仅用于红藤选择或开局，接手不切换")
    if advancing and (plan is not None or settings.tutorial_clues):
        raise ValueError("红藤推关跳过行程报价，不和首局引导或单局领奖合用")
    if settings.vine_chapter>1 and settings.tutorial_clues:
        raise ValueError("首局教学仅适用于红蔷薇第一关")
    if settings.required_profile is not None and task_id!="daily_plan":
        raise ValueError("余项记录只能用于今日计划")
    if expected_account is not None:
        if (settings.profile!=energy_clock.AUTO or not (task_id=="daily_plan" and type(plan) is daily_plan.Plan
                or weekly and case_order is not None)):
            raise ValueError("跨阶段账号核对需要自动识别的日常或周本")
        energy_clock.verify_slot(energy_clock.AUTO,expected_account)
    # 开局需要单独的精确报价。更改入口、预览、接手或执行计划都不能复用这笔金额。
    opening=task_id in ("coffee","peak","fast") and not settings.resume
    push_coffee=settings.coffee_budget is not None
    if push_coffee and task_id!="coffee":
        raise ValueError("本次营业上限只能用于日常营业推关")
    if opening!=(settings.coffee_cost is not None or push_coffee) or task_id in ("coffee","peak","fast") and plan is not None:
        raise ValueError("咖啡新开局须单独确认行程，预览和接手不能带额度")
    if settings.profile in energy_clock.MANUAL and (
            opening or task_id in ("repeat","single","vine_reward") or task_id=="vine" and plan is not None
            or task_id=="daily_plan" and isinstance(plan,daily_plan.Plan) and (plan.rows or plan.cases or plan.travel!="off")):
        raise ValueError("手动槽位仅可记账或做免费任务，消费须切到自动识别账号后重新确认")
    if task_id=="daily_plan":
        from devtools import daily_runner,full_daily
        # 启动和执行在各自的互斥区内核对原窗口，共用本次急停标志。
        daily_runner.validate(plan,settings)
        if plan.cases:
            raise ValueError("请从今日计划先核对重案次数，再安排普通副本")
        expected_game=full_daily._start(stop,log,settings,focus_wait,kinds=receipts.preflight_topics(task_id,plan),
                                         on_update=on_update,bound_game=expected_game,expected_account=expected_account)
        # 只把正式预检已核实的窗口回交今日计划编排器。窗外日志开关不能决定原窗口绑定。
        if on_update is not None:
            on_update("daily_window",expected_game)
    if task_id=="travel_read" and settings.profile!=energy_clock.AUTO:
        raise ValueError("更新行程需要自动识别账号")
    if task_id in ("energy_read","travel_read") and (plan is not None or settings.resume or settings.build_deck
                                   or settings.tutorial_clues or settings.vine_focus):
        raise ValueError("更新精力不携带额外领奖计划或小游戏操作")
    # 完整路线只编排一次，逐段复用现有执行器。外部不能夹带领取计划、续局或额外的游戏绑定。
    modes={"coffee":"daily","peak":"peak","fast":"fast"}
    if settings.vine_focus and (task_id!="vine" or plan is not None or settings.tutorial_clues):
        raise ValueError("失焦续局只用于不领行程的普通红藤牌局")
    # 独立领奖仅从胜局统计或报价页手动发起，不受普通局构筑、教学或恢复开关影响。
    if task_id=="vine_reward" or task_id=="vine" and plan is not None:
        receipts.vine_topic(plan)
        if recover or settings.tutorial_clues or task_id=="vine_reward" and settings.resume:
            raise ValueError("竞秘胜局领奖须单独确认行程，不能与教学或自动重试同时启用")
    if settings.tutorial_clues and task_id!="vine":
        raise ValueError("首局教学只允许用在红藤正式局")
    if settings.build_deck and task_id!="vine":
        raise ValueError("普通构筑只允许用于红藤正式局")
    if task_id in ("coffee_preview","peak_preview","vine_preview") and (settings.resume or plan is not None):
        raise ValueError("小游戏预览不接手当前局，也不使用领取计划")
    if task_id=="gear_survey" and (settings.resume or plan is not None or recover):
        raise ValueError("行装轮查不接受领取计划、接手或自动重试")
    if task_id in modes:
        coffee._check_plan(modes[task_id],settings.level,settings.resume)
    if task_id=="sequence" and (type(plan) is not tuple or not plan or sequence.ordered(plan,allow_single=True)!=plan):
        raise ValueError("任务联动仅允许同一确认清单内、不消耗精力的项目")
    if (task_id not in ("estimate","chores","sequence","daily_plan","case_run") and task_id not in AVAILABLE_TASKS
            and task_id not in CHECKS):
        raise RuntimeError("未知任务")
    # 先校验连刷参数。普通任务与只读试算均不携带消费授权。
    quota = repeat.validate(plan,stage=settings.repeat_stage) if task_id == "repeat" else None
    active=task_id!="estimate"
    kinds=receipts.preflight_topics(task_id,plan,settings.footprints,resume=settings.resume,refill_keep=settings.refill_keep)
    paid=bool(receipts.CHARGES.intersection(kinds))
    # 待机时插入的手动任务需要绑定原账号。正式入口同时交出本次窗口和账号，缺一不接。
    manual_owner=getattr(stop,"_maid49_owner",None)
    if manual_owner is not None:
        if (not expected_game or getattr(stop,"_maid49_manual",None)!=expected_game
                or expected_account is not None or settings.profile in energy_clock.MANUAL):
            raise RuntimeError("等待期间的原窗口或账号已变化，未继续手动任务")
        energy_clock.verify_slot(energy_clock.AUTO,manual_owner)
        expected_account=manual_owner
    if trial_rows is not None:
        # 即使后续扩充任务组，也不能凭试跑取得消费授权。启动和执行分别核对同一批领取记录。
        if paid:
            raise ValueError("试跑清单中含有消费项目，未启动")
        from devtools import full_daily
        # 按试跑的实际清单授权启动阶段。只做免费项目或副本试跑时，不借用完整日常的月卡权限。
        expected_game=full_daily._start(stop,log,settings,focus_wait,kinds=kinds,on_update=on_update,
                                         bound_game=expected_game,expected_account=expected_account,
                                         task_key="sequence",task_plan=plan)
        full_daily._alive(stop)
    elif task_id in ("energy_read","travel_read") and expected_game is None:
        # 分身重接或主桌面已有窗口时也要检查开始页。冷启动已经交接原窗，不再执行第二次预检。
        # 只使用刷新本身的权限，不运行日常项目，不代领其他奖励或继承消费额度。
        from devtools import full_daily
        expected_game=full_daily._start(stop,log,settings,focus_wait,kinds=kinds,on_update=on_update,
                                         task_key=task_id,task_plan=plan)
        full_daily._alive(stop)
    # 分身手动启动先留出本人切窗的机会。已交接的原窗沿用交接结果，不再等待第二次。
    manual=(stop,log,focus_wait) if active and not settings.focus_game and expected_game is None else None
    with desktop.exclusive(manual_start=manual) as original,run_history.managed(task_id,active,paid,on_update,log,stop) as (prefs,history):
        # 只为本次任务建立防重状态。新任务始终从游戏界面重新取证。
        ledger=receipts.Ledger() if kinds else None
        if ledger is not None:
            ledger.require_clear(kinds,preflight=True)
        game=desktop.locate(restore=active and settings.focus_game,stop=stop,expected_game=expected_game or original)
        if original is not None:
            original.verify()
        # 每段重新查找后必须匹配原进程、窗口位置和尺寸。交接不允许附着到用户另开的游戏。
        if expected_game is not None:
            if game!=expected_game:
                raise RuntimeError("完整日常的游戏窗口或位置已变，未继续")
            game.verify(foreground=not (active and settings.focus_game))
        # 不自动提权。确认游戏权限更高时保留识别入口，提前拒绝所有键鼠任务。
        if active and desktop.input_mismatch(game):
            recovery.record(SimpleNamespace(phase="foreground", log=log,preferences=prefs), task_id, "permission", "stopped")
            raise RuntimeError("游戏与助手的管理员权限不匹配或无法核实，仅可识别")
        # 独立任务首次接管时才允许回正越界窗口。已有交接快照时严格沿用原坐标。
        if active and settings.focus_game and expected_game is None:
            game=desktop.fit_game(game,stop,prefs,log)
        # 以每局七分钟覆盖传送、战斗与核账，常规任务仍有十五分钟上限。
        limits = {"timeout": 420 * quota.limit, "batches": quota.limit} if quota else {}
        if push_coffee:
            # 每关已有六分钟制作时限，另留一分钟给选关与结算，首次到达柜台最多两分钟。
            limits={"timeout":120+420*coffee.DAILY_LEVELS,"batches":coffee.DAILY_LEVELS}
        if task_id=="vine":
            # 最长包厢预留两批操作量，避免多次选五张和弃牌触发普通任务的 500 次上限。
            # 连推只涵盖一个大关，整次共用一次输入上限，绝不因页面重试重置。
            rounds=len(vine.DIFFICULTIES) if advancing else 1
            limits={"timeout":vine.SESSION_SECONDS*rounds,"batches":min(8,2*rounds)}
        battle_task=task_id in (*sequence.DUNGEONS,"repeat")
        if task_id=="sequence":
            # 各项共用窗口锁、超时预算和停止信号。单项异常不能启动后续项目。
            # 每个批次分配一次战斗的输入量，最多只需要控制器支持的八批。
            count=len(plan)
            if trial_rows is not None:
                # 同组不同关卡各留一场时间，不能按去重后的任务组数量截短整趟时限。
                count=len(trial_rows)+sum(k not in sequence.DUNGEONS for k in plan)
            limits={"timeout":420*count,"batches":min(8,count)}
        if task_id=="daily_plan":
            # 每局沿用连刷的七分钟和输入量，给日常导航另留一批，最大值服从控制器八批上限。
            rounds=plan.maximum//daily_plan.COST
            limits={"timeout":900+420*rounds,"batches":min(8,1+rounds)}
        if task_id=="case_run":
            # 周本计时比普通本长。给备战与结算留出时间，整次仍受一个截止时间和动作数上限约束。
            limits={"timeout":1080,"batches":4}
        ctx = desktop.Controller(game, stop, log, writable=active, battles=battle_task or task_id in ("sequence","daily_plan","case_run"),**limits)
        # 每个执行段有独立的动作与时限，禁止在循环内续加。咖啡 4 点是当前最低票价。
        if task_id=="daily_plan" and plan.travel!="off":
            limit=2 if plan.travel=="boost" else 300//4
            ctx.end+=420*limit
            ctx.action_limit+=530*limit
        ctx.case_order=case_order
        ctx.cycle_owner=expected_account
        if (task_id in ("repeat","daily_plan") or settings.approach and
                (battle_task or task_id=="sequence" and any(k in sequence.DUNGEONS for k in plan))):
            from devtools import dungeon_recovery
            ctx.end+=dungeon_recovery.EXTRA_SECONDS
            ctx.action_limit+=dungeon_recovery.EXTRA_ACTIONS
        ctx.preferences=prefs
        ctx.paid=paid
        ctx.task_id=task_id
        # 普通红藤只有明确选择手动或自动续局时，启动与选角才共用一个限时等待器。
        # 此处已排除教学、行程领取和预览。地图传送、核号、领奖仍走原保护，不套通用自动切回。
        if active and settings.vine_focus:
            from engine.vine_focus import ReturnToTable
            ctx.vine_lobby_focus=ReturnToTable(game,settings.focus_game)
        ctx.auto_focus=active and settings.focus_game and task_id not in ("vine","vine_reward")
        ctx.auto_monthly=active and monthly.enabled(task_id,settings,plan)
        ctx.run_record=history
        ctx.battle=settings.battle
        ctx.coffee_cost=settings.coffee_cost
        ctx.vine_won_report=None
        # 图形端的多次执行共用一次启动标志。命令行每次启动只有一个任务或一条队列。
        ctx.estate_sent=estate_sent if estate_sent is not None else threading.Event()
        ctx.ledger=ledger
        ctx.formation=None
        ctx.party_stage={"hero":settings.method_stage,"books":settings.material_stage,"gear":settings.gear_stage,
                         "repeat":settings.repeat_stage,"case_run":settings.case_stage}.get(task_id)
        # 回传仅包含公开角色的四个槽位，界面在主线程处理，不写账号信息。
        ctx.on_roster=on_roster
        # 控制器只投递不可变的实测记录。命令行没有界面，也不必为此创建后台队列。
        ctx.on_update=on_update
        log(f"已识别游戏客户区 {game.size[0]} × {game.size[1]}")
        # 可写任务由 desktop.protect 专用看护负责。只读任务继续沿用轻量的停止与失焦轮询。
        finished = threading.Event()

        def watch():
            """只有本次任务存活时才检测 F9 和失焦；屏幕识别不注册全局快捷键。"""
            while not finished.wait(.015) and not stop.is_set():
                if desktop.USER.GetAsyncKeyState(desktop.wc.VK_F9) & 0x8001:
                    desktop.latch_stop(ctx,"f9")
                watch_focus(ctx, ready)

        ready = threading.Event()
        monitor = None if active else threading.Thread(target=watch, daemon=True)

        def operation():
            """调度当前任务。恢复后只允许重新调用尚未点击过的免费日常入口。"""
            # 只在进入真实业务时启用剧情操作。预检、登录、归属核对、收据检查和只读任务都不点跳过。
            from devtools import story_skip
            story_skip.bind(ctx,task_id)
            if task_id in ("hero","hero_preview") or weekly:
                # 使用确认时冻结的关卡名称，不把五个新手法本都报成英雄的道路。
                log("本次目标 · "+(settings.case_stage if weekly else settings.method_stage))
            if weekly:
                # 周本出战阵容取自独立备战页，不能把城市队伍强行用到首领战。
                from devtools import case_review
                output=case_review.run(ctx,settings.case_stage,settings.tier,preview=task_id=="case_preview")
                if case_order is not None:
                    # 只在该次预览/结算明确回到选阶页后才离开，保证下一项从主城或菜单重新识别。
                    page,frame=case_review.wait_entry(ctx,settings.case_stage)
                    lineup.leave_preview(ctx,settings.case_stage,page,frame)
                return output
            if battle_task and ctx.battle.style==profiles.TEAM:
                ctx.formation=lineup.prepare(ctx,ctx.battle)
            if battle_task:
                ctx.log(f"{ctx.battle.style}模式  ·  {tiers.title(settings.tier)}")
            if task_id=="daily_plan":
                result=daily_runner.run(ctx,plan)
            elif task_id=="travel_read":
                from devtools import travel_clock
                result=travel_clock.inspect(ctx)
            elif task_id=="energy_read":
                repeat.open_training(ctx)
                # 独立读取任务不涉及消费，将读数与导航阶段分别写入脱敏进度。
                ctx.phase="energy_meter"
                current=repeat.balance(ctx)
                repeat._leave_training(ctx)
                result=f"精力 {current}/240 · 未进入副本或使用资源"
            elif task_id=="sequence":
                result=sequence.run(ctx,plan,settings,task,trial_rows=trial_rows)
            elif task_id in city.PATHS or task_id in city.PREVIEWS:
                result=city.run(ctx,task_id)
            elif task_id == "estimate":
                result = estimate(ctx, plan)
            elif task_id=="party":
                result=lineup.prepare(ctx,ctx.battle).describe()
            elif task_id=="revive":
                result=recovery.revive(ctx)
            elif task_id=="gear_map":
                position=gear.navigate(ctx,settings.gear_stage,preview=True,map_only=True)
                result=gear.map_text(position)+" · 未传送"
            elif task_id=="gear_survey":
                from devtools import gear_survey
                result=gear_survey.run(ctx)
            elif task_id=="gear_preview":
                chosen=gear.navigate(ctx,settings.gear_stage,tier=settings.tier,preview=True)
                result=f"{settings.gear_stage}  ·  {tiers.title(chosen)}，已停在选阶，没有进本"
            elif task_id in ("hero_preview","book_preview"):
                name=settings.method_stage if task_id=="hero_preview" else settings.material_stage
                navigator=panels if name==panels.HERO else materials
                chosen=navigator.navigate(ctx,name,tier=settings.tier,preview=True)
                result=f"{name}  ·  {tiers.title(chosen)}，已停在选阶，未进本"
            elif task_id == "hero":
                result=sequence.run_method(ctx,settings)
            elif task_id=="gear":
                result=gear.run(ctx,settings.gear_stage,tier=settings.tier,seek_reward=settings.approach)
            elif task_id == "books":
                result=materials.run(ctx,settings.material_stage,tier=settings.tier,seek_reward=settings.approach)
            elif task_id=="reward_reach":
                # 寻路测试和手工换位只到交互前，不传递费用、领取或任何再战操作。
                ctx.phase="seek"
                result=beacon.seek(ctx,open_options=False)
            elif task_id == "seek":
                result = beacon.seek(ctx)
            elif task_id == "repeat":
                result=repeat.run(ctx,quota,tier=settings.tier,refill_keep=settings.refill_keep,
                                  threshold_mode=settings.threshold_mode)
            elif task_id == "single":
                result = supplies.single(ctx)
            elif task_id in ("daily", "mail", "chores"):
                result = chores.run(ctx,task_id,footprints=settings.footprints)
            elif task_id in ("coffee_preview","peak_preview","vine_preview"):
                role={"chapter":settings.vine_chapter} if settings.vine_chapter else {}
                result=activities.preview(ctx,task_id.split("_")[0],level=settings.level,room=settings.vine_level,**role)
            elif task_id=="vine_reward":
                from devtools import vine_reward
                result=vine_reward.complete(ctx,plan)
            elif task_id == "vine":
                if settings.build_deck:
                    _vine_book(ctx,settings,paid)
                if not settings.resume:
                    screen,_=activities.prepare(ctx,"vine",chapter=settings.vine_chapter)
                    if screen.room and screen.room.progress:
                        # 大厅已经双帧确认旧局，后续不再代领月卡，包括切换包厢和等待进入牌桌时。
                        ctx.auto_monthly=False
                # 只让本次牌局读取已确认的方向，不能从接手记录继承选购授权。
                ctx.build_direction=settings.build_direction
                # 普通牌局优先使用专门的归焦逻辑，先对照原手牌与购买回执再继续。教程和行程领取沿用各自流程。
                if settings.vine_focus:
                    ctx.vine_focus_requested=True
                    ctx.vine_auto_focus=settings.focus_game
                try:
                    if advancing:
                        from devtools import vine_series
                        result=vine_series.progress(ctx,screen,settings)
                    else:
                        result = vine.run(ctx,difficulty=settings.vine_level,resume=settings.resume,
                                          tutorial_clues=settings.tutorial_clues,build_deck=settings.build_deck)
                finally:
                    # 离开当前牌局即解除等待资格。异常记录、返回城市、下一任务均不得延用。
                    ctx.vine_focus=None
                    ctx.vine_focus_requested=False
                    ctx.build_direction=direction.AUTO
                # 没有实际完成本局出牌时，旧的结算图绝不能触发新行程。未明确勾选时仍停在统计页。
                if plan is not None and ctx.vine_won_report:
                    from devtools import vine_reward
                    won=ctx.vine_won_report
                    result=won+" · "+vine_reward.complete(ctx,plan,won)
            else:
                if not settings.resume:
                    screen,_=activities.prepare(ctx,"peak" if task_id=="peak" else "coffee")
                    if screen.tag==coffee.PEAK_LOCKED:
                        return screen.tag+" · 未开始制作"
                if push_coffee:
                    from devtools import coffee_series
                    result=coffee_series.progress(ctx,settings.coffee_budget)
                else:
                    result=coffee.run(ctx,modes[task_id],level=settings.level,resume=settings.resume)
                if vars(ctx).get("coffee_ticket") is not None:
                    # 没有读清本局的领取结果时，不得把制作完成当成已经领到，也不能重开。
                    recovery.record(ctx,task_id,"itinerary_uncertain","locked")
                    log(result)
                    raise RuntimeError("本局结果没有读清，未重复点击。行程以下次刷新为准")
            ctx.check()
            return result

        # 预载模型前注册同一看护的全局 F9。此时尚未切换窗口或取得输入资格，禁止在后台发键。
        # 返回后先核实急停和心跳，预载中断时由外层统一撤销看护，不能恢复到未确认的现场。
        if task_id in ("vine","vine_preview"):
            ctx.check(foreground=False)
            guard=desktop.protect(ctx)
            guard.verify(foreground=False)
            vision.reader()
            ctx.check(foreground=False)
            guard.verify(foreground=False)
        if monitor is not None:
            monitor.start()
        try:
            try:
                if active and settings.focus_game and expected_game is None and task_id!="daily_plan":
                    ctx.request_focus()
                if active and settings.vine_focus and expected_game is None:
                    from engine.vine_focus import start_focus
                    start_focus(ctx,focus_wait)
                else:
                    ctx.focus(focus_wait)
            except (RuntimeError, OSError, desktop.pywintypes.error):
                if active:
                    recovery.record(ctx, task_id, desktop.stop_event(ctx) if stop.is_set() else "no_focus", "stopped")
                raise
            ready.set()
            # 普通任务只在首次成功接管时通知助手收起。今日计划进入此处前已做过相同交接。
            # 不依赖窗外进度条开关，也不额外请求一次前台。句柄只在本进程的消息队列中使用。
            if active and settings.focus_game and expected_game is None and task_id!="daily_plan" and on_update is not None:
                on_update("focused",game.hwnd)
            if active and prefs.show_progress and on_update is not None:
                on_update("window",game)
            # 月卡可能在登录或换日时挡住编号。接管成功后优先检查，不在启动器或只读检测中点击。
            # 仅正式计划和手动刷新体力的开局可补读换页。活动、周本、试跑、月卡与核销不自动跳转。
            account_start=active and task_id in ("daily_plan","energy_read")
            if expected_account is not None:
                from contextlib import closing
                with closing(energy_clock.Book()) as check_book:
                    owner=energy_clock.identify(ctx,check_book,warmup=True,startup=account_start)
                    if owner is None and account_start:
                        raise RuntimeError("多次核对仍未读清账号编号")
                    if owner!=expected_account:
                        raise RuntimeError("未核实同一账号，未继续计划")
            if ctx.auto_monthly:
                ctx.guard_login_reward()
            # 仅在获得真实任务或选阶请求时同步。截图、通用只读检查和空闲计时不采集账号。
            tracks_daily=tracks_dashboard(task_id,plan)
            # 单独收邮件不改精力概览。只有勾选断线恢复才预先核实身份，重连后不能为其他账号重放。
            check_mail=task_id=="mail" and recover and settings.profile==energy_clock.AUTO
            if paid or settings.profile and tracks_daily or check_mail:
                from contextlib import closing
                import sqlite3
                config=plan if task_id=="daily_plan" else None
                keep=quota.reserve if quota else (140 if task_id=="single" else 0)
                try:
                    with closing(energy_clock.Book()) as book:
                        # 命令行和小游戏不一定提供记录槽位。凡带额度，强制使用本地匿名识别。
                        record=energy_clock.Session(book,energy_clock.AUTO if paid else settings.profile,plan=config,reserve=keep,
                                                    expected=settings.required_profile)
                        ctx.energy_session=record
                        try:
                            if paid and not weekly:
                                from devtools import task_timing
                                task_timing.mark("verify_account")
                                record.authorize(ctx,kinds,expected_account=expected_account,startup=account_start)
                            else:
                                # 周本入口可能从主菜单进入。先绑定可见账号，最迟在同名选阶页强制验号和查锁。
                                if expected_account is not None:
                                    if record.verify_account(ctx,startup=account_start)!=expected_account:
                                        raise RuntimeError("本轮账号有变化，未继续")
                                else:
                                    # 未绑定的免费刷新仍可展示临时数值，绝不拿余额推断身份或套用上一次的号。
                                    probe=account_start and record.profile==energy_clock.AUTO
                                    record.bind(ctx,warmup=probe,startup=probe)
                            # 任务刚确认账号就切换整张概览，避免在新号运行期间继续显示旧号的余额和档位。
                            if tracks_daily and on_update is not None:
                                on_update("dashboard",(record.key,None,None))
                            if active:
                                return recovery.protect(ctx,task_id,ready,recover,operation)
                            return operation()
                        finally:
                            if record.last is not None:
                                log(record.summary())
                            ctx.energy_session=None
                except sqlite3.Error as exc:
                    raise RuntimeError("本机精力记录暂不可用，未重复操作") from exc
            if not active:
                return operation()
            # 路线依赖起点和朝向，恢复后不能保证两者不变，故仅记录异常。
            return recovery.protect(ctx, task_id, ready, recover, operation)
        finally:
            finished.set()
            if monitor is not None:
                monitor.join(.2)
