"""49号女仆的任务目录。命令和页面按相同的入口、执行方式及费用约束展示。"""
from dataclasses import dataclass
from enum import Enum,IntEnum,auto
from types import MappingProxyType


class Outcome(IntEnum):
    """启动器和命令行的进程返回值。保留本程序 0.6 版调用方识别的三个数字。"""
    FINISHED=0
    FAILED=1
    CANCELLED=6


class Surface(Enum):
    """可勾选、单独触发和固定编排是三种不同的发起方式。"""
    PICK=auto()
    ACTION=auto()
    FLOW=auto()


@dataclass(frozen=True,slots=True)
class Job:
    """一项功能的稳定名称、起点和发起方式。requires_limit 标记需要明确金额的新消费。"""
    name:str
    entry:str
    surface:Surface=Surface.PICK
    requires_limit:bool=False


def _catalog():
    """把真实产品入口按场景登记，阻止重名覆盖。目录只描述功能，不能传递授权。"""
    records={}

    def add(key,name,scene,*,limit=False,surface=Surface.PICK):
        """登记一个名称和可验证的起始场景。只读检查不能带有消费标识。"""
        if key in records or not scene or not name or limit and surface is Surface.ACTION:
            raise ValueError(f"入口配置冲突 {key}")
        records[key]=Job(name,scene,surface,limit)

    def check(key,name,scene):
        """登记从独立按钮触发的检查或恢复操作，绝不出现在连选框中。"""
        add(key,name,scene,surface=Surface.ACTION)

    # 首页有独立、逐行的精力预算。旧版免费联动依然可以在其他页勾选。
    identity="自动核号先读左下角，未读清才进待办。本轮原窗沿用已核实的账号"
    city="游戏（"+identity+"），新任务经主菜单交接"
    add("daily_plan","日常计划","游戏未开时通过官方启动器打开。"+identity+"，各独立分项经主菜单交接",surface=Surface.FLOW)
    add("rotation","多账号轮换",city+"，逐号执行已保存的计划或更新体力",surface=Surface.FLOW)
    add("sequence","连续执行",city+"，按列出的项目逐项交接",surface=Surface.FLOW)
    add("chores","日常连领",city+"，漫游与邮件之间回主菜单",surface=Surface.FLOW)
    check("energy_read","更新体力",city+"，同步体力和漫游进度后返回")
    check("travel_read","更新行程",city+"。到咖啡工坊核对空闲行程，不开局")
    # 周本由重案回顾配置，今日计划优先执行。普通历练队列与试跑不混入周本。
    check("case_preview","重案回顾选阶",city+"。核对本周次数和精力，不开战")
    add("case_run","重案回顾",city+"。胜利后领取一份，消耗 60 点体力。战败未扣时原关最多再试一次",
        limit=True,surface=Surface.FLOW)
    check("party","识别搭档",city+"，读取搭档当前四个位置")
    for key,preview,title in (("hero","hero_preview","手法积累"),("books","book_preview","材料历练"),
                               ("gear","gear_preview","行装整顿")):
        add(key,title,city+"。入场前核实简化模式，配队时核对搭档，单场不领取奖励")
        check(preview,title+"选阶",city+"，选定等阶后返回主菜单")
    check("gear_map","行装地图",city+"，只核对一个传送点")
    check("gear_survey","行装八本轮查",city+"，逐一查看八个行装点的开启状态")
    check("revive","战败复苏","战斗失败页，底部仅显示复苏，页面有四个培养入口")
    check("reward_reach","只走到奖励点","战斗结束后，从能看到标记的位置走到交互范围即停")
    add("seek","寻找奖励点","战后探索画面，能看到白色奖励标记或交互提示")
    add("single","领取单份奖励","历练结算页，已选一份且显示 30 点精力",limit=True)
    add("repeat","连续刷本",city+"，每份 30 点，同一副本优先领双倍",limit=True)
    for key,check_id,name,scene in (("estate","estate_preview","地产收益与协助","城市地产"),
                                    ("mail",None,"领取邮件","雀鸟邮政收件箱"),
                                    ("stages","stage_preview","阶段计划","当前阶段"),
                                    ("passbook","pass_preview","侦探行令","纪事或行录"),
                                    ("daily",None,"城中漫游","待办的城中漫游页")):
        add(key,name,city+"，进入"+scene)
        if check_id:
            check(check_id,name+"检查",city+"，进入"+scene+"查看进度后返回")
    for key,title,requirement in (("coffee","咖啡工坊","日常营业列表"),("peak","峰值营业","通关 7 个日常营业关卡后开放"),
                                  ("fast","五杯速刷","第七关已解锁，须从第一杯开始")):
        add(key,title,city+"，"+requirement+("。接手时停在当前制作步骤" if key!="fast" else ""),limit=True)
    # 独立手动入口。FLOW 不会出现在多选任务、日常计划或批量试跑中。
    add("hotel","希尔伯特旅馆","游戏（"+identity+"）。按本次选择补足周分、刷取启示或自动推关，按账号记录本周进度，只有主动开启时才用体力领取启示",surface=Surface.FLOW)
    check("coffee_preview","咖啡工坊选关",city+"。查看星数、所选关卡与行程报价")
    check("peak_preview","峰值营业检查",city+"，只看是否开放")
    add("vine","红藤秘弈",city+"。接手时保留本局牌桌，不切主菜单")
    check("vine_preview","红藤秘弈选关",city+"，检查包厢列表后返回主菜单")
    add("vine_reward","竞秘胜局领奖","前三区域胜利的统计页或奖励报价页，仅接受本次指定的行程",limit=True)
    return MappingProxyType(records)


_JOBS=_catalog()


# 开发用的中途停步只供内部定位。产品入口和分身都不接受旧界面遗留的试跑指令。
_DIAGNOSTIC_JOBS=frozenset(("hero_preview","book_preview","gear_preview","gear_map","gear_survey",
                           "reward_reach","seek","single","estate_preview","pass_preview","stage_preview",
                           "coffee_preview","peak_preview","vine_preview"))


def player_job(key,trial_rows=None):
    """保留实际领取、更新、周次数查询和正常挑战，空试跑清单也不能转成正式任务。"""
    return type(key) is str and key in _JOBS and key not in _DIAGNOSTIC_JOBS and trial_rows is None


def needs_scene(key,settings):
    """前后台共用的原局限制。未登记任务和必须依赖当前场景的动作不能从冷启动开始。"""
    return (key not in _JOBS or settings.resume or
            key in ("single","seek","reward_reach","revive","vine_reward"))


def lookup(key):
    """用内部名称获取不可变的任务信息。未知键禁止回退到其他动作。"""
    return _JOBS[key]


def selectable():
    """返回用户可勾选的独立项目，调用者得到自己的目录副本。"""
    return {key:entry for key,entry in _JOBS.items() if entry.surface is Surface.PICK}


def previews():
    """返回单独检查、选阶和复苏的入口，排除一切发起新消费的任务。"""
    return {key:entry for key,entry in _JOBS.items() if entry.surface is Surface.ACTION}


def arrange(keys):
    """仅在完整清单恰好是邮件和漫游时走专用连领，其余保留原顺序交由编排器。"""
    items=list(keys)
    return ["chores"] if len(items)==2 and set(items)=={"mail","daily"} else items
