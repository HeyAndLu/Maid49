"""任务运行器。先验证本次选择和资源授权，再绑定一个游戏窗口执行。"""
import threading
import time
from contextlib import ExitStack
from types import SimpleNamespace
from dataclasses import dataclass,field

from modules.control import desktop
from modules.hotel.hotel_routes import KEEP_LEAD, LEADS
from modules.coffee import barista as coffee
from modules.vine import vine
from modules.control.vision import vision
from modules.dungeon.repeat import beacon
from modules.daily_rewards import chores
from modules.management.energy import energy
from modules.dungeon.repeat import supplies, repeat
from modules.recovery import incidents, supervisor as recovery
from modules.session.navigation import activities
from modules.session.account import profiles as account_profiles
from modules.combat import lineup, profiles
from modules.dungeon import tiers
from modules.session.navigation import panels
from modules.management.daily_plan import sequence
from modules.management.resources import receipts
from modules.daily_rewards import city, passbook, stages, estate
from modules.dungeon import gear
from modules.dungeon import material_cards, materials
from modules.management.daily_plan import daily_plan
from modules.management.resources import energy_clock
from modules.daily_rewards import monthly
from modules.vine.strategy import direction
from modules.management.orchestration import job_catalog as catalog
from modules.management.orchestration import run_history

# 保留原有任务入口名。
from modules.management.energy.dispatch import estimate
from modules.vine.dispatch import _vine_book


# 任务目录按界面能力分组，兼容现有图形和命令行入口使用的公开名称。
AVAILABLE_TASKS=catalog.selectable()
CHECKS=catalog.previews()
task=catalog.lookup
player_job=catalog.player_job
queue=catalog.arrange
EXIT_OK=catalog.Outcome.FINISHED
EXIT_FAILED=catalog.Outcome.FAILED
EXIT_STOPPED=catalog.Outcome.CANCELLED


HOTEL_MODES=("单局","自动推关")
# 单局按旅馆实际层数校验。今日计划只提供可选书的层级，不用它截断单局列表。
HOTEL_LEVELS={theme:len(levels) for theme,levels in daily_plan.HOTEL_LEVELS.items()}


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
    # 本轮冻结的记录方式。单号即使不记账也保留标记，避免月卡或续局在两端换成另一种方式。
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
    # 仅从旅馆页面本次手动确认，不跟随账号设置、待机队列或日常草稿保存。
    hotel_mode:str=""
    hotel_theme:str=""
    hotel_level:int=0
    hotel_continue:bool=False

    # 单次明确要求结算后离场时才跳过额外行程报价。不写入偏好，不继承到下个任务。
    vine_finish_free:bool=False
    # 空串按原档设置。指定两本才允许主动换书，书名只用于当次旅馆单局。
    hotel_books:str=''
    hotel_claim_energy:bool=False
    # 任务后的实读复核只需要余额。主页完整更新仍同步漫游与恢复时钟。
    balance_only:bool=False
    # 补周分与领启示独立。单次执行只使用实际确认的体力和本号周进度。
    hotel_weekly:bool=False
    hotel_weekly_claim:bool=False
    hotel_budget:int=0
    hotel_reserve:int=0
    coffee_auto:bool=False
    hotel_lead:str=KEEP_LEAD
    # 只携带本次选中的随机条目标记。原号、备注、登录名和密码都不进入任务参数。
    switch_id:str=""
    # 仅限定普通计划的归属，不代表已核号，也不含登录、切号或恢复余项的权限。
    plan_owner:str|None=field(default=None,repr=False)

    def __post_init__(self):
        """提前校验界面和命令行传来的档位与开关，不能借布尔值或空字符串绕过。"""
        if type(self.switch_id) is not str:
            raise ValueError("请选择本机账号。")
        if self.switch_id:
            from modules.session.account.vault import valid_token
            if self.profile!=energy_clock.AUTO or not valid_token(self.switch_id):
                raise ValueError("请打开识别 UID 并重新选择账号。")
        if type(self.balance_only) is not bool:
            raise ValueError("余额快速读取开关无效")
        if type(self.vine_finish_free) is not bool:
            raise ValueError("红藤免领奖离场选项无效")
        if (type(self.hotel_mode) is not str or self.hotel_mode not in ("",*HOTEL_MODES)
                or type(self.hotel_theme) is not str or type(self.hotel_level) is not int
                or type(self.hotel_continue) is not bool):
            raise ValueError("旅馆模式、主题或层级无效")
        if (type(self.hotel_lead) is not str or self.hotel_lead not in LEADS
                or not self.hotel_mode and self.hotel_lead!=KEEP_LEAD):
            raise ValueError("请在旅馆任务中选择新局主控")
        if self.hotel_mode=="单局":
            if not 1<=self.hotel_level<=HOTEL_LEVELS.get(self.hotel_theme,0):
                raise ValueError("请选择旅馆主题及该主题可选的层级")
        elif self.hotel_theme or self.hotel_level:
            raise ValueError("只有旅馆单局可以指定主题和层级")
        if self.hotel_continue and self.hotel_mode not in ("单局","自动推关"):
            raise ValueError("此次没有确认接回旅馆进度")
        from modules.hotel.hotel_book_index import FIRST, requested
        requested(self.hotel_mode,self.hotel_theme,self.hotel_level,self.hotel_continue,self.hotel_books,False)
        if any(type(v) is not bool for v in (self.hotel_weekly,self.hotel_weekly_claim,self.hotel_claim_energy)):
            raise ValueError("旅馆领取方式必须为开关")
        if self.hotel_weekly and self.hotel_mode!="单局" or self.hotel_weekly_claim and not self.hotel_weekly:
            raise ValueError("每周报酬须在本次旅馆任务中选择")
        if (type(self.hotel_budget) is not int or type(self.hotel_reserve) is not int
                or self.hotel_budget<0 or self.hotel_budget%60
                or not 0<=self.hotel_reserve<=240
                or self.hotel_claim_energy!=(self.hotel_budget>0)
                or not self.hotel_claim_energy and self.hotel_reserve
                or self.hotel_claim_energy and not self.hotel_mode):
            raise ValueError("请确认可花费的体力和保留量，旅馆按 60 点分配")
        # 低层没有自选启示，允许不带书名、不扣体力的指定单局。
        if (self.hotel_mode=="单局" and not self.hotel_weekly and not self.hotel_books
                and (self.hotel_claim_energy or self.hotel_level>=FIRST[self.hotel_theme])):
            raise ValueError("请选择两本不同的启示")
        if type(self.coffee_auto) is not bool or self.coffee_auto and (
                self.resume or self.coffee_cost is not None or self.coffee_budget is not None or self.hotel_mode):
            raise ValueError("单局按当前行程执行，不能同时接手或携带推关预算")
        tiers.validate(self.tier)
        if type(self.threshold_mode) is not bool or (self.refill_keep is not None and
                (type(self.refill_keep) is not int or not 0<=self.refill_keep<=9999)):
            raise ValueError("请填写需要保留的体力药瓶数")
        if type(self.auto_monthly) is not bool:
            raise ValueError("自动领取当日月卡必须是开关")
        if self.coffee_cost is not None and not receipts.valid_price(self.coffee_cost):
            raise ValueError("咖啡单局行程参数无效")
        if self.coffee_budget is not None and (type(self.coffee_budget) is not int
                or not 1<=self.coffee_budget<=coffee.MAX_BUDGET or self.resume
                or self.level is not None or self.coffee_cost is not None):
            raise ValueError(f"日常推关仅使用 1 至 {coffee.MAX_BUDGET} 点行程上限，不能指定关卡、单局价或接手")
        if type(self.profile) is not str or self.profile not in ("",*energy_clock.PROFILES):
            raise ValueError("请选择账号记录方式")
        energy_clock.verify_slot(self.profile,self.required_profile)
        if self.plan_owner is not None:
            if (self.profile!=energy_clock.AUTO or energy_clock.owner_mode(self.plan_owner)!=self.profile
                    or self.switch_id or self.required_profile is not None):
                raise ValueError("请重新选择本次个人计划的账号。")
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


def watch_focus(ctx, ready):
    """只记录失焦。无消费牌局可等待恢复，其他任务停下，窗口消失仍交给主线程核实。"""
    if ready.is_set():
        hwnd = ctx.game.hwnd
        if desktop.gui.GetForegroundWindow() != hwnd:
            if desktop.gui.IsWindow(hwnd):
                desktop.note_focus_loss(ctx)
            elif ctx.game.hwnd == hwnd:
                ready.clear()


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
    if type(recover) is not bool:
        raise ValueError("自动恢复必须是本次明确选择的开关")
    if settings.resume and task_id not in ("coffee","peak","vine"):
        raise ValueError("接手只用于当前营业或红藤牌局，普通任务仍须核实本轮账号")
    if (task_id=="hotel")!=bool(settings.hotel_mode):
        raise ValueError("旅馆只能从独立页面选择本次模式")
    if task_id=="hotel":
        # 禁止通过通用命令、其他任务、历史配置或自动唤醒获得这次手动许可。
        permit=vars(stop).pop("_maid49_hotel_request",None)
        if (permit is not settings or stop.is_set() or recover or plan is not None or trial_rows is not None
                or expected_account is not None or case_order is not None or settings.profile!=energy_clock.AUTO
                or getattr(stop,"_maid49_manual",None) is not None or getattr(stop,"_maid49_owner",None) is not None
                or settings.auto_monthly or settings.footprints or settings.resume or settings.build_deck
                or settings.tutorial_clues or settings.vine_level or settings.vine_focus or settings.vine_chapter
                or settings.level is not None or settings.case_stage or settings.coffee_cost is not None
                or settings.coffee_budget is not None or settings.refill_keep is not None or settings.threshold_mode):
            raise RuntimeError("旅馆缺少本次手动确认，未接管或运行")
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
        from modules.weekly import weekly_plan
        if not weekly or expected_game is None or type(case_order) is not weekly_plan.Order:
            raise ValueError("周本衔接需要本轮的游戏窗口和挑战条件")
        case_order.validate(task_id,settings,expected_account)
    if weekly!=bool(settings.case_stage):
        raise ValueError("重案回顾须单独选择目标，不能夹到其他任务")
    if weekly:
        if (recover or settings.resume or settings.footprints or settings.level is not None or settings.vine_level
                or settings.profile not in energy_clock.TRACKED or (expected_game is not None and case_order is None
                    and getattr(stop,"_maid49_manual",None)!=expected_game)
                or task_id=="case_preview" and plan is not None
                or task_id=="case_run" and (type(plan) is not int or plan!=energy_clock.CASE_COST)):
            raise ValueError("重案回顾需要有效的账号记录方式，选阶免费，单次领奖须独立确认 60 点")
    advancing=settings.vine_level==vine.vine_ui.ADVANCE
    if settings.vine_finish_free and (task_id!="vine" or plan is not None or settings.tutorial_clues
                                      or advancing or recover):
        raise ValueError("免领奖离场只用于单次明确指定的不领行程普通竞秘")
    if (settings.vine_chapter or advancing) and (task_id not in ("vine","vine_preview") or settings.resume):
        raise ValueError("角色和推关选项仅用于红藤选择或开局，接手不切换")
    if advancing and (plan is not None or settings.tutorial_clues):
        raise ValueError("红藤推关跳过行程报价，不和首局引导或单局领奖合用")
    if settings.vine_chapter>1 and settings.tutorial_clues:
        raise ValueError("首局教学仅适用于红蔷薇第一关")
    if settings.switch_id:
        if task_id not in account_profiles.BOUND_JOBS or trial_rows is not None or settings.resume:
            raise ValueError("请从账号管理或今日计划选择账号。")
        from modules.session.account.vault import target
        expected_account=target(stop,settings,expected_account)
    owner=settings.required_profile or settings.plan_owner
    if owner is not None:
        # 普通计划与余项都复用启动时的实读。只有 required_profile 会要求今日余项凭据。
        if task_id!="daily_plan" or expected_account not in (None,owner):
            raise ValueError("本次计划与指定账号不符，请重新选择今日计划。")
        expected_account=owner
    if expected_account is not None:
        if (settings.profile not in energy_clock.TRACKED or not (task_id=="daily_plan" and type(plan) is daily_plan.Plan
                or task_id in account_profiles.BOUND_READS and settings.switch_id
                or weekly and case_order is not None)):
            raise ValueError("跨阶段账号核对需要沿用日常或周本的记录方式")
        energy_clock.verify_slot(settings.profile,expected_account)
    # 开局需要单独的精确报价。更改入口、预览、接手或执行计划都不能复用这笔金额。
    opening=task_id in ("coffee","peak","fast") and not settings.resume
    push_coffee=settings.coffee_budget is not None
    if push_coffee and task_id!="coffee":
        raise ValueError("本次营业上限只能用于日常营业推关")
    if opening!=(settings.coffee_auto or settings.coffee_cost is not None or push_coffee) or task_id in ("coffee","peak","fast") and plan is not None:
        raise ValueError("请从咖啡工坊选择本次营业方式，接手不再开局")
    if settings.profile in energy_clock.MANUAL and (
            opening or task_id in ("repeat","single","vine_reward") or task_id=="vine" and plan is not None
            or task_id=="daily_plan" and isinstance(plan,daily_plan.Plan) and (plan.rows or plan.cases or plan.travel!="off")):
        raise ValueError("手动槽位仅可记账或做免费任务，消费须切到自动识别账号后重新确认")
    if task_id=="daily_plan":
        from modules.management.daily_plan import daily_runner
        daily_runner.validate(plan,settings)
        if plan.cases:
            raise ValueError("请从今日计划先核对重案次数，再安排普通副本")
    if task_id=="travel_read" and settings.profile not in energy_clock.TRACKED:
        raise ValueError("更新行程需要有效的账号记录方式")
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
    if (task_id not in ("estimate","chores","sequence","daily_plan","case_run","hotel") and task_id not in AVAILABLE_TASKS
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
        energy_clock.verify_slot(settings.profile or energy_clock.AUTO,manual_owner)
        expected_account=manual_owner
    if task_id=="daily_plan":
        # 计划与手动插入任务共用的参数、原号、原窗必须先核完，预检本身已可能处理月卡。
        from modules.session.preflight import full_daily
        expected_game=full_daily.prepare_game(stop,log,settings,focus_wait,kinds=kinds,on_update=on_update,
                                            bound_game=expected_game,expected_account=expected_account,
                                            task_key=task_id,task_plan=plan)
        full_daily.check_stop(stop)
        if on_update is not None:
            on_update("daily_window",expected_game)
    elif trial_rows is not None:
        # 即使后续扩充任务组，也不能凭试跑取得消费授权。启动和执行分别核对同一批领取记录。
        if paid:
            raise ValueError("试跑清单中含有消费项目，未启动")
        from modules.session.preflight import full_daily
        # 按试跑的实际清单授权启动阶段。只做免费项目或副本试跑时，不借用完整日常的月卡权限。
        expected_game=full_daily.prepare_game(stop,log,settings,focus_wait,kinds=kinds,on_update=on_update,
                                         bound_game=expected_game,expected_account=expected_account,
                                         task_key="sequence",task_plan=plan)
        full_daily.check_stop(stop)
    elif active and expected_game is None and not catalog.needs_scene(task_id,settings):
        # 自动核号先读原画面左下角，缺证才进待办。主菜单负责交接，续玩先辨认原局。
        from modules.session.preflight import full_daily
        expected_game=full_daily.prepare_game(stop,log,settings,focus_wait,kinds=kinds,on_update=on_update,
                                         task_key=task_id,task_plan=plan,expected_account=expected_account)
        full_daily.check_stop(stop)
    # 分身手动启动先留出本人切窗的机会。已交接的原窗沿用交接结果，不再等待第二次。
    manual=(stop,log,focus_wait) if active and not settings.focus_game and expected_game is None else None
    with (desktop.exclusive(manual_start=manual) as original,
          run_history.managed(task_id,active,paid,on_update,log,stop) as (prefs,history),
          ExitStack() as observers):
        energy_clock.check_mode(settings.profile,prefs)
        if settings.hotel_claim_energy and prefs.block_costs:
            raise RuntimeError("资源保护已开启，未使用体力领取启示")
        # 只为本次任务建立防重状态。新任务始终从游戏界面重新取证。
        ledger=receipts.Ledger() if kinds else None
        if ledger is not None:
            ledger.require_clear(kinds,preflight=True)
        # 所有普通本入口在同一处预载。此时预检已交还窗口，战斗控制器尚未取得输入资格。
        if (task_id in (*sequence.DUNGEONS,"repeat","seek","reward_reach")
                or task_id=="sequence" and any(key in sequence.DUNGEONS for key in plan)
                or task_id=="daily_plan" and any(not row.hotel for row in plan.rows)):
            from modules.recovery import failure_scene
            failure_scene.prepare_battle(history,stop,log)
        game=desktop.locate(restore=active and settings.focus_game,stop=stop,expected_game=expected_game or original)
        # 手动切回到进入独占区之间也允许同一原窗平移。直到正式交接结束，始终锁定原进程及尺寸。
        prior=expected_game or original
        if prior is not None:
            game=desktop.verify_handoff(prior,game,stop,log,
                   allow=active and settings.focus_game and not task_id.startswith("vine"),
                   foreground=not (active and settings.focus_game))
        # 不自动提权。确认游戏权限更高时保留识别入口，提前拒绝所有键鼠任务。
        if active and desktop.input_mismatch(game):
            recovery.record(SimpleNamespace(phase="foreground", log=log,preferences=prefs), task_id, "permission", "stopped")
            raise RuntimeError("游戏与助手的管理员权限不匹配或无法核实，仅可识别")
        # 独立任务首次接管时才允许回正越界窗口。交接时使用刚刚核实的位置。
        if active and settings.focus_game and expected_game is None:
            game=desktop.fit_game(game,stop,prefs,log)
        # 以每局七分钟覆盖传送、战斗与核账，常规任务仍有十五分钟上限。
        limits = {"timeout": 420 * quota.limit} if quota else {}
        if push_coffee:
            # 每关已有六分钟制作时限，另留一分钟给选关与结算，首次到达柜台最多两分钟。
            limits={"timeout":120+420*coffee.DAILY_LEVELS}
        if task_id=="vine":
            # 连推共用本大关的时限。
            rounds=len(vine.DIFFICULTIES) if advancing else 1
            limits={"timeout":vine.SESSION_SECONDS*rounds}
        battle_task=task_id in (*sequence.DUNGEONS,"repeat")
        if task_id=="sequence":
            # 各项共用窗口锁、超时预算和停止信号。单项异常不能启动后续项目。
            count=len(plan)
            if trial_rows is not None:
                # 同组不同关卡各留一场时间，不能按去重后的任务组数量截短整趟时限。
                count=len(trial_rows)+sum(k not in sequence.DUNGEONS for k in plan)
            limits={"timeout":420*count}
        if task_id=="daily_plan":
            # 每局沿用连刷的七分钟，另留十五分钟给日常导航。
            rounds=plan.maximum//daily_plan.COST
            limits={"timeout":900+420*rounds}
        if task_id=="case_run":
            # 每场含备战、十分钟游戏时钟、停表演出和结算。共用的安全重开最多一次，
            # 为第二场预留完整时间。实际领奖仍由原单只授权一份。
            limits={"timeout":2*1080}
        if task_id=="hotel":
            from modules.hotel.hotel_camera import HotelController
            # 进入大厅、单局和手动推关使用各自的一次性总时限。任何重读都不得续期。
            # 每周按实际剩余积分推进，仍由每局的房间时限和无进展保护负责纠错。
            timeout=(16*3600 if settings.hotel_weekly else
                     10800 if settings.hotel_mode=="自动推关" else
                     3600*max(1,settings.hotel_budget//60))
            ctx=HotelController(game,stop,log,writable=True,timeout=timeout)
        elif task_id=="daily_plan" and plan.has_hotel:
            from modules.hotel.hotel_camera import HotelController
            hotel_rounds=sum(r.challenges for r in plan.full_rows if r.hotel)
            limits["timeout"]+=3600*(hotel_rounds+(16 if plan.hotel_weekly else 0))
            ctx=HotelController(game,stop,log,writable=True,**limits)
        else:
            ctx=desktop.Controller(game,stop,log,writable=active,**limits)
        # 每个执行段的时限只分配一次。咖啡 4 点是当前最低票价。
        if task_id=="daily_plan" and plan.travel!="off":
            limit=2 if plan.travel=="boost" else 300//4
            ctx.end+=420*limit
        ctx.case_order=case_order
        ctx.cycle_owner=expected_account
        # 原场回收和原关重进都可能发生在尚未迈步时。试跑不重开，沿用单场预算。
        if (battle_task or task_id=="daily_plan" or task_id=="sequence" and trial_rows is None
                and any(k in sequence.DUNGEONS for k in plan)):
            from modules.dungeon.repeat import dungeon_recovery
            ctx.end+=dungeon_recovery.EXTRA_SECONDS
        ctx.preferences=prefs
        ctx.paid=paid
        ctx.task_id=task_id
        # 普通牌桌和大厅仍优先走自己的恢复器。在两者之间传送时失焦，
        # 未挂牌桌等待器的阶段也应按本次自动切回设置松键、复核原窗并换新图。
        free_vine=active and settings.vine_focus and task_id=="vine" and not paid and plan is None
        if free_vine:
            from modules.vine.strategy.vine_focus import ReturnToTable
            ctx.vine_lobby_focus=ReturnToTable(game,settings.focus_game)
        ctx.auto_focus=active and settings.focus_game and (task_id not in ("vine","vine_reward") or free_vine)
        # 周本首场尚未核清本号安排。纯查次数保持关闭，正式首场在设置前按原开关开启。
        initial_case=case_order is not None and case_order.initial is not None
        ctx.auto_monthly=active and task_id!="hotel" and not initial_case and monthly.enabled(task_id,settings,plan)
        ctx.run_record=history
        observers.enter_context(vision.ocr_review.observe(ctx))
        if history is not None:
            history.bind_scene(ctx)
        else:
            # 试算定位到原窗即纳入只读纠错，覆盖聚焦和轮询线程启动失败。收看护后才结束记录。
            observers.enter_context(run_history.observe_estimate(ctx))
        ctx.battle=settings.battle
        ctx.coffee_cost=settings.coffee_cost
        ctx.coffee_auto=settings.coffee_auto
        ctx.vine_won_report=None
        # 图形端的多次执行共用一次启动标志。命令行每次启动只有一个任务或一条队列。
        shared=getattr(stop,"_maid49_estate_sent",None)
        if shared is not None and estate_sent is not None and shared is not estate_sent:
            raise RuntimeError("本次地产收益的送达记录不符，未继续领取")
        if shared is None:
            shared=estate_sent if estate_sent is not None else threading.Event()
            stop._maid49_estate_sent=shared
        ctx.estate_sent=shared
        ctx.ledger=ledger
        ctx.formation=None
        ctx.party_stage={"hero":settings.method_stage,"books":settings.material_stage,"gear":settings.gear_stage,
                         "repeat":settings.repeat_stage,"case_run":settings.case_stage}.get(task_id)
        # 回传仅包含公开角色的四个槽位，界面在主线程处理，不写账号信息。
        ctx.on_roster=on_roster
        # 控制器只投递不可变的实测记录。命令行没有界面，也不必为此创建后台队列。
        ctx.on_update=on_update
        log(f"已识别游戏客户区 {game.size[0]} × {game.size[1]}")
        if task_id=="hotel":
            # 本轮手动许可和日期已核准，整轮 F9 仍在。首次载入在本段输入看护建立前完成，
            # 只准备分派模块，不取画面、不发键。原窗核号和实际运行仍在下方受控流程中。
            from modules.recovery import run_trace
            ctx._check_stop()
            load_start=time.monotonic()
            try:
                from modules.hotel import dispatch as hotel
            finally:
                run_trace.event(ctx,"流程",{"检查结果":"旅馆分派模块载入",
                    "实际耗时毫秒":round((time.monotonic()-load_start)*1000)})
            ctx._check_stop()
        # 可写任务由 desktop.protect 专用看护负责。只读任务继续沿用轻量的停止与失焦轮询。
        finished = threading.Event()
        monitor_errors=[]

        def watch():
            """只有本次任务存活时才检测 F9 和失焦；屏幕识别不注册全局快捷键。"""
            try:
                while not finished.wait(.015) and not stop.is_set():
                    if desktop.USER.GetAsyncKeyState(desktop.wc.VK_F9) & 0x8001:
                        desktop.latch_stop(ctx,"f9")
                    watch_focus(ctx, ready)
            except Exception as error:
                # 观察线程不写诊断文件。先撤销试算，把首因交还持有本轮记录的线程。
                monitor_errors.append((error,vars(ctx).get("_frame")))
                desktop.latch_stop(ctx,"watchdog")

        def finish_monitor():
            if monitor is not None and not finished.is_set():
                finished.set()
                monitor.join(.2)
                if monitor.is_alive():
                    desktop.latch_stop(ctx,"watchdog")
                    monitor_errors.append((RuntimeError("试算看护退出未确认"),vars(ctx).get("_frame")))
                if monitor_errors:
                    error,source=monitor_errors[0]
                    incidents.signal(ctx,"exception",frame=source,error=error)

        ready = threading.Event()
        monitor = None if active else threading.Thread(target=watch, daemon=True)

        terminal=recovery.Completion(ctx) if active else None

        def operation():
            """调度当前任务。恢复后只允许重新调用尚未点击过的免费日常入口。"""
            if terminal is not None:
                terminal.inspect=None
            if task_id=="hotel":
                ctx._check_stop()
                if not ctx._opening_menu or not vars(ctx).get("_menu_owner"):
                    raise RuntimeError("旅馆尚未核实本轮原窗账号，未进入玩法")
                if ctx.paid or kinds or ctx.auto_monthly or ctx.claim_attempted or stop.is_set():
                    raise RuntimeError("旅馆任务状态或领取选项有变化，未进入玩法")
                ctx.story_allowed=False
                ctx.hotel_confirmed=settings.hotel_mode
                ctx.hotel_continue=settings.hotel_continue
                try:
                    return hotel.run(ctx,settings,completion=terminal)
                finally:
                    ctx.hotel_confirmed=None
                    ctx.hotel_continue=False
                    ctx._opening_menu=False
            # 只在进入真实业务时启用剧情操作。预检、登录、归属核对、收据检查和只读任务都不点跳过。
            from modules.management.tools import story_skip
            ctx._opening_menu=False
            story_skip.bind(ctx,task_id)
            if task_id in ("hero","hero_preview") or weekly:
                # 使用确认时冻结的关卡名称，不把五个新手法本都报成英雄的道路。
                log("本次目标 · "+(settings.case_stage if weekly else settings.method_stage))
            if battle_task:
                from modules.combat.dispatch import prepare
                prepare(ctx, settings)
            if weekly:
                from modules.weekly.dispatch import run as weekly_run
                result = weekly_run(ctx, task_id, settings, case_order)
            elif task_id=="daily_plan":
                from modules.management.daily_plan.dispatch import run as daily_plan_run
                result = daily_plan_run(ctx, plan)
            elif task_id=="travel_read":
                from modules.management.energy.dispatch import read_travel as energy_read_travel
                result = energy_read_travel(ctx)
            elif task_id=="energy_read":
                from modules.management.energy.dispatch import read_energy as energy_read_energy
                result = energy_read_energy(ctx,balance_only=settings.balance_only)
            elif task_id=="sequence":
                from modules.management.daily_plan.dispatch import run_sequence as daily_plan_run_sequence
                result = daily_plan_run_sequence(ctx, plan, settings, task, trial_rows)
            elif task_id in city.PATHS or task_id in city.PREVIEWS:
                from modules.daily_rewards.dispatch import run_city as daily_rewards_run_city
                result = daily_rewards_run_city(ctx, task_id)
            elif task_id == "estimate":
                result = estimate(ctx, plan)
            elif task_id=="party":
                from modules.combat.dispatch import party as combat_party
                result = combat_party(ctx)
            elif task_id=="revive":
                from modules.session.launcher.dispatch import revive as launcher_revive
                result = launcher_revive(ctx)
            elif task_id=="gear_map":
                from modules.dungeon.dispatch import gear_map as dungeon_gear_map
                result = dungeon_gear_map(ctx, settings)
            elif task_id=="gear_survey":
                from modules.dungeon.dispatch import gear_survey as dungeon_gear_survey
                result = dungeon_gear_survey(ctx)
            elif task_id=="gear_preview":
                from modules.dungeon.dispatch import gear_preview as dungeon_gear_preview
                result = dungeon_gear_preview(ctx, settings)
            elif task_id in ("hero_preview","book_preview"):
                from modules.dungeon.dispatch import preview as dungeon_preview
                result = dungeon_preview(ctx, task_id, settings)
            elif task_id == "hero":
                from modules.dungeon.dispatch import hero as dungeon_hero
                result = dungeon_hero(ctx, settings)
            elif task_id=="gear":
                from modules.dungeon.dispatch import gear_run as dungeon_gear_run
                result = dungeon_gear_run(ctx, settings)
            elif task_id == "books":
                from modules.dungeon.dispatch import books as dungeon_books
                result = dungeon_books(ctx, settings)
            elif task_id=="reward_reach":
                from modules.dungeon.dispatch import reward_reach as dungeon_reward_reach
                result = dungeon_reward_reach(ctx)
            elif task_id == "seek":
                from modules.dungeon.dispatch import seek as dungeon_seek
                result = dungeon_seek(ctx)
            elif task_id == "repeat":
                from modules.dungeon.repeat.dispatch import run as repeat_run
                result = repeat_run(ctx, quota, settings)
            elif task_id == "single":
                from modules.dungeon.repeat.dispatch import single as repeat_single
                result = repeat_single(ctx)
            elif task_id in ("daily", "mail", "chores"):
                from modules.daily_rewards.dispatch import run as daily_rewards_run
                result = daily_rewards_run(ctx, task_id, settings)
            elif task_id in ("coffee_preview", "peak_preview"):
                from modules.coffee.dispatch import preview as coffee_preview
                result = coffee_preview(ctx, task_id, settings)
            elif task_id == "vine_preview":
                from modules.vine.dispatch import preview as vine_preview
                result = vine_preview(ctx, task_id, settings)
            elif task_id=="vine_reward":
                from modules.vine.dispatch import reward as vine_reward
                result = vine_reward(ctx, plan)
            elif task_id == "vine":
                from modules.vine.dispatch import run as vine_run
                result = vine_run(ctx, settings, paid, advancing, plan)
                # 保留现场的原因由玩法给出。正常返回的单局落败与主端、命令行使用同一终态判据。
                from modules import registry
                history._vine_lost=registry.vine_lost(task_id,result)
            elif task_id in modes:
                from modules.coffee.dispatch import run as coffee_run
                result = coffee_run(ctx, task_id, settings, push_coffee, modes, log)
            else:
                raise recovery.Incomplete("没有对应的任务执行入口，未派发其他操作")
            if terminal is not None and vars(ctx).get("_menu_owner"):
                # 业务已实际返回完整摘要才保留其只读收尾。多项任务不能以某一行领取成功代替整项结果。
                from modules.session.preflight import arrival
                terminal.bind(result,arrival.verified_menu)
            ctx.check()
            return result

        def run_active():
            """所有正式分发都在同一控制器存活期完成。回菜单失败绝不回到业务重试入口。"""
            from modules.session.navigation import menu_return
            normal=ctx._opening_menu
            if normal and not vars(ctx).get("_menu_owner"):
                raise RuntimeError("本轮原窗账号尚未核实，未进入任务")
            try:
                result=recovery.protect(ctx,task_id,ready,recover,operation,read_result=terminal)
            except Exception as error:
                # protect 已经分类。外层只保留实际在途状态，不再诊断断线或调用业务。
                history.failure(error,log,stop,protected=True)
                raise
            ctx.check()
            if not normal:
                return result
            if vars(ctx).get("_menu_preserved"):
                # 主界面及分身必须收到非成功终态，防止自动派发下一项或重新开始本局。
                ctx.log("已保留当前游戏现场，未返回主菜单")
                raise RuntimeError(f"{ctx._menu_preserved}，已保留现场，未继续下一项")
            # 先记录已实见的竞秘去向。主菜单复核失败时保留原异常，不用离场结果代替交接。
            if (task_id=="vine" and settings.vine_finish_free and not settings.resume
                    and not advancing and not settings.tutorial_clues and not paid and plan is None):
                from modules.vine.dispatch import free_handoff_note
                if note:=free_handoff_note(ctx):
                    recovery._notice(ctx,note)
            menu_return.finish(ctx,stage=ctx.party_stage)
            ctx.check()
            return result

        # 预载模型前注册同一看护的全局 F9。此时尚未切换窗口或取得输入资格，禁止在后台发键。
        # 返回后先核实本地看护和急停。预载中断时由外层收尾，不能恢复到未确认的现场。
        if task_id in ("vine","vine_preview"):
            ctx.check(foreground=False)
            guard=desktop.protect(ctx)
            # 正式预检可能已完成本进程的识字初始化。仅冷载入才需要包围这次耗时调用。
            if not vision.reader.cache_info().currsize:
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
                    from modules.vine.strategy.vine_focus import start_focus
                    start_focus(ctx,focus_wait)
                else:
                    ctx.focus(focus_wait)
            except (RuntimeError,OSError,desktop.pywintypes.error) as error:
                if active:
                    history.failure(error,log,stop)
                    recovery.record(ctx,task_id,desktop.stop_event(ctx) if stop.is_set() else "no_focus","stopped")
                raise
            ready.set()
            # 普通任务只在首次成功接管时通知助手收起。今日计划进入此处前已做过相同交接。
            # 不依赖窗外进度条开关，也不额外请求一次前台。句柄只在本进程的消息队列中使用。
            if active and settings.focus_game and expected_game is None and task_id!="daily_plan" and on_update is not None:
                on_update("focused",game.hwnd)
            if active and prefs.show_progress and on_update is not None:
                on_update("window",ctx.game)
            from modules.session.preflight import identity_gate
            # 单项、日常、组合及周本的真实任务共用主菜单。接手、只读及原地领奖不改现场。
            ctx._opening_menu=active and not catalog.needs_scene(task_id,settings)
            if ctx._opening_menu and task_id=="hotel" and (settings.hotel_continue or settings.hotel_weekly):
                from modules.hotel.hotel_city import resume_site
                from modules.hotel.hotel_lobby import weekly_site
                from modules.recovery import retrying
                from modules.session.preflight import arrival
                def resume_page(frame):
                    nonlocal site
                    if arrival.main_menu(frame):
                        site=(False,None)
                        return True
                    if settings.hotel_weekly:
                        ctx.hotel_weekly_page=weekly_site(frame)
                        if ctx.hotel_weekly_page:
                            site=(False,None)
                            return True
                    site=resume_site(frame,ctx) if settings.hotel_continue else None
                    return site is not None and any(site)
                site=None
                retrying.require_view(ctx,resume_page,"旅馆现场或主菜单",static_until=retrying.static_window(ctx))
                ctx.hotel_choice_here,ctx.hotel_room_here=site
            account_start=identity_gate.before_task(ctx, task_id, active=active,
                                                    prefs=prefs, expected_account=expected_account)
            # 仅在获得真实任务或选阶请求时同步。截图、通用只读检查和空闲计时不采集账号。
            tracks_daily=tracks_dashboard(task_id,plan)
            # 单独收邮件不改精力概览；允许重连时另保留本轮会话以核对断线前后的原号。
            check_mail=task_id=="mail" and recover and settings.profile in energy_clock.TRACKED
            if paid or settings.profile and tracks_daily or check_mail:
                from contextlib import closing
                import sqlite3
                config=plan if task_id=="daily_plan" else None
                keep=quota.reserve if quota else (140 if task_id=="single" else 0)
                try:
                    with closing(energy_clock.Book(profile=energy_clock.mode(ctx.preferences))) as book:
                        # 消费归属只取本轮已核准的记录方式。旧手动槽位仍不能转成消费授权。
                        record=energy_clock.Session(book,book.profile if paid else settings.profile,plan=config,reserve=keep,
                                                    expected=settings.required_profile)
                        ctx.energy_session=record
                        try:
                            identity_gate.bind_record(ctx, record, paid=paid, weekly=weekly, kinds=kinds,
                                                      expected_account=expected_account, account_start=account_start)
                            # 切到本轮记录，余额和档位仍以游戏实际读数为准。
                            if tracks_daily and on_update is not None:
                                on_update("dashboard",(record.key,None,None))
                            if active:
                                return run_active()
                            return operation()
                        except Exception as error:
                            # 账本仍在，本次原票、核号上下文和原画面还没有被 finally 撤销。
                            if history is not None:
                                history.failure(error,log,stop)
                            raise
                        finally:
                            ctx.energy_session=None
                            if record.last is not None and not stop.is_set():
                                try:
                                    log(record.summary())
                                except desktop.Stopped:
                                    raise
                                except Exception as error:
                                    # 已提交的票不因展示失败退回待核；原业务异常继续交给看护收尾。
                                    incidents.signal(ctx,"exception",error=error)
                                    if history is not None:
                                        history._feedback_warning=True
                except sqlite3.Error as exc:
                    if history is not None:
                        history.failure(exc,log,stop)
                    raise RuntimeError("本机精力记录暂不可用，未重复操作") from exc
            if not active:
                result=operation()
                finish_monitor()
                # 在记录成功和返回估值前排空最后一个 F9、失焦或轮询线程故障。
                ctx.check()
                return result
            if ctx._opening_menu:
                # 沿用本轮原窗已核实的归属，缺证才补读，不借用主页上一次的账号。
                identity_gate.verify_menu_owner(ctx)
            # 路线依赖起点和朝向，恢复后不能保证两者不变，故仅记录异常。
            return run_active()
        finally:
            finish_monitor()
