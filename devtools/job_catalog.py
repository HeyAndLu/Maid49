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
    city="空闲城市或主菜单"
    campus=city+"，也可以停在待办的历练页"
    add("daily_plan","日常计划","游戏未开时通过官方启动器打开，已登录后从开始页、城市或主菜单继续",surface=Surface.FLOW)
    add("sequence","连续执行",city+"，按列出的项目逐项交接",surface=Surface.FLOW)
    add("chores","日常连领",city+"，也可以从城中漫游开始",surface=Surface.FLOW)
    check("energy_read","更新体力",city+"，也可从城中漫游或历练开始，同步体力和漫游进度后返回")
    check("travel_read","更新行程",city+"或咖啡工坊列表。到咖啡工坊核对空闲行程，不开局")
    # 周本由重案回顾配置，今日计划优先执行。普通历练队列与试跑不混入周本。
    check("case_preview","重案回顾选阶",campus+"或同名周本选阶页。核对本周次数和精力，不开战")
    add("case_run","重案回顾",campus+"或同名周本选阶页。仅打一次，胜利后领取一份 60 点奖励",
        limit=True,surface=Surface.FLOW)
    check("party","识别搭档",city+"或搭档页，读取当前四个位置")
    for key,preview,title in (("hero","hero_preview","手法积累"),("books","book_preview","材料历练"),
                               ("gear","gear_preview","行装整顿")):
        add(key,title,campus+"或目标的选阶页。入场前核实简化模式，配队时核对搭档，单场不领取奖励")
        check(preview,title+"选阶",campus+"，选定等阶后停下")
    check("gear_map","行装地图",campus+"，只核对一个传送点")
    check("gear_survey","行装八本轮查",campus+"，逐一查看八个行装点的开启状态")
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
        add(key,name,city+"，也可以打开"+scene)
        if check_id:
            check(check_id,name+"检查",city+"或"+scene+"，只看当前进度")
    for key,title,requirement in (("coffee","咖啡工坊","日常营业列表"),("peak","峰值营业","通关 7 个日常营业关卡后开放"),
                                  ("fast","五杯速刷","第七关已解锁，须从第一杯开始")):
        add(key,title,city+"，"+requirement+("。接手时停在当前制作步骤" if key!="fast" else ""),limit=True)
    check("coffee_preview","咖啡工坊选关",city+"或营业列表。查看星数、所选关卡与行程报价")
    check("peak_preview","峰值营业检查",city+"或咖啡工坊，只看是否开放")
    add("vine","红藤秘弈",city+"或竞秘入口。接手时留在本局牌桌")
    check("vine_preview","红藤秘弈选关",city+"、牌桌附近或包厢列表")
    add("vine_reward","竞秘胜局领奖","前三区域胜利的统计页或奖励报价页，仅接受本次指定的行程",limit=True)
    return MappingProxyType(records)


_JOBS=_catalog()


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
