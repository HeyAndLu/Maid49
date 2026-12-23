"""主界面和分身共用的单次任务快照。只复原明确列出的类型，不反序列化对象、路径、脚本或键鼠事件。"""
from contextlib import closing
from dataclasses import asdict,fields
from functools import lru_cache
import hashlib
import sqlite3
import time

import tasks
from devtools import daily_plan as dp,desk_lease,energy_clock as ec,footprints,profiles,safety

# 任务的生成与接受阶段分别检查有效期。跨游戏日或超过三分钟仍未完成准备就要重新确认。
MAX_AGE=180000
# 工具开关和未启动的「打开游戏」都不含任务参数。只有 job 会携带完整的本轮快照。
COMMANDS=frozenset(("open","panel","tools","job","version","approve","proof","inspect","close"))
SWITCHES=("story","battle","in_task")


def require(ok,reason="后台任务参数不完整，请在主界面重新确认"):
    """所有必填项采用显式条件，拒绝未知字段、类型代换和过期的运行请求。"""
    if not ok:
        raise ValueError(reason)


def exact(data,names):
    """检查完整字典键集合。无缺省补齐，防止新旧批次混用时意外增加开关或领取范围。"""
    require(type(data) is dict and set(data)==set(names))
    return data


def schema(data,kind):
    """对照既有不可变类型的全部声明字段，调用者随后仍须运行该类型自身的构造校验。"""
    return exact(data,(f.name for f in fields(kind)))


def flags(data,keys):
    """只接受真正的开关，不接受数字、空值或非空字符串。"""
    require(all(type(data[k]) is bool for k in keys))


def seq(data,limit):
    """从有上限的 JSON 数组重建元组，调用者按用途继续检查每一项。"""
    require(type(data) is list and len(data)<=limit)
    return tuple(data)


def _battle(data):
    """恢复角色与职责的四个槽位，复用本地配队构造器核对名单、模式和低血线。"""
    val=dict(schema(data,profiles.Battle))
    for name in ("names","roles"):
        val[name]=seq(val[name],4)
    return profiles.Battle(**val)


def _rows(data):
    """显式重建逐行的副本需求，保留零行试跑与未选择试跑的区别。"""
    return tuple(dp.Row(**schema(row,dp.Row)) for row in seq(data,dp.MAX_RUNS))


def _plan(data):
    """保留本轮明确确认的体力药、行程、周本和份数。不能借用会清除一次性额度的草稿格式。"""
    raw=dict(schema(data,dp.Plan))
    raw["rows"]=_rows(raw["rows"])
    raw["cases"]=tuple(dp.Case(**schema(row,dp.Case)) for row in seq(raw["cases"],3))
    return dp.Plan(**raw)


def slot_tag(key,salt):
    """用每次连接独有的随机前缀标记界面选择，绝不发送实际账号键，也不能代替现场识别。"""
    if key is None:
        return None
    ec.verify_slot(ec.AUTO,key)
    return hashlib.sha256((salt+"|"+key).encode("utf-8")).hexdigest()


def local_slot(tag,salt):
    """从同一本机只读账本匹配已核对的临时标记，不能回退到最近登录的号。"""
    if tag is None:
        return None
    require(type(tag) is str and safety.DIGEST.fullmatch(tag) and ec.PATH.is_file(),"未能核实分身账号记录")
    try:
        with closing(ec.Book(readonly=True)) as book:
            rows=book.dashboard(int(time.time()))[0]
            found=[row[0] for row in rows if row[0].startswith("自动·") and slot_tag(row[0],salt)==tag]
    except (sqlite3.Error,OSError,ValueError) as exc:
        raise ValueError("未能核实分身账号记录") from exc
    require(len(found)==1,"分身账号记录已变化，请重新核对")
    return found[0]


def switches(app):
    """只取主界面明确设置的三个开关。独立工具和任务中的剧情权限互不代替。"""
    return dict(story=app.tools.story.get(),battle=app.tools.battle.get(),in_task=app.tools.in_task.get())


def freeze(app,key,plan,settings,trial,style,recover,long,finish_stuck,authorized_day):
    """将已确认的任务锁定在内存中，返回与 Tk 控件脱离的快照，不读取任何游戏画面。"""
    today=ec.day(int(time.time()))
    require(authorized_day==today,
            "游戏日已变化，请重新确认")
    tasks.task(key)
    return {"key":key,"plan":asdict(plan) if key=="daily_plan" else plan,
            "settings":asdict(settings),"trial":None if trial is None else [asdict(row) for row in trial],
            "style":asdict(style),"recover":recover,"long":long,"finish":finish_stuck,
            "estate":app.estate_sent.is_set(),"tools":switches(app),"day":authorized_day.isoformat()}


def request(kind,detail=None,locations=(None,None)):
    """创建一项尚未发送的指令。计时从本人点击时开始，程序重连后不得凭旧编号补发。"""
    require(kind in COMMANDS)
    # 点击确认和创建请求可能正好分处换日两侧。任务沿用已冻结的游戏日，其余工具用创建时刻。
    return {"kind":kind,"tick":desk_lease._ticks(),"day":detail["day"] if kind=="job" else ec.day(int(time.time())).isoformat(),
            "detail":detail,"locations":locations}


def current(data):
    """两端在发出、收到和实际执行三个时点检查单调时钟与游戏日，不使用游戏计时器。"""
    exact(data,("kind","tick","day","detail","locations"))
    require(type(data["kind"]) is str and data["kind"] in COMMANDS)
    require(type(data["tick"]) is int and 0<=desk_lease._ticks()-data["tick"]<=MAX_AGE and
            data["day"]==ec.day(int(time.time())).isoformat(),"本次启动已超时或已换游戏日，未执行旧任务")


def read_state(data):
    """校验分身现状的只读结构，返回同一份经检查的字典，严禁用它还原任务参数或授权。"""
    exact(data,("kind","tick","key","tools","wait","estate","game","result","serial","local"))
    flags(data,("estate","game","local"))
    # 每次分身主动开始任务才递增。两桌面的系统时钟可能恰好落在同一毫秒，不能只按时刻对单。
    require(type(data["serial"]) is int and data["serial"]>=0)
    if data["local"]:
        require(data["serial"]>0 and data["kind"] in ("job","open","scheduled"))
    kind,stamp,key=data["kind"],data["tick"],data["key"]
    require(type(kind) is str and type(key) is str and type(stamp) is int)
    if kind in COMMANDS:
        require(0<stamp<=desk_lease._ticks())
        if kind=="job":
            tasks.task(key)
        else:
            require(not key)
    else:
        require(stamp==0 and (kind,key) in (("",""),("scheduled","daily_plan")))
    tools=seq(data["tools"],4)
    require(len(tools)==4 and all(type(x) is bool for x in tools))
    wait=seq(data["wait"],2)
    require(len(wait)==2 and type(wait[0]) is str and len(wait[0])<=400 and
            type(wait[1]) is bool and (wait[0] or not wait[1]))
    result=data["result"]
    if result is not None:
        require(len(seq(result,5))==5)
        tick,op,ok,text,warning=result
        require(type(tick) is int and type(op) is str and type(ok) is bool and
                type(warning) is bool and type(text) is str and len(text)<=1200)
        require((op in COMMANDS and 0<tick<=desk_lease._ticks()) or (op=="scheduled" and tick==0))
    return data


def outgoing(data,salt):
    """仅在已核实的新连接中生成发送副本，本地所选余项号替换为一次性标记。"""
    current(data)
    if data["kind"]!="job":
        return data
    body=dict(data["detail"])
    settings=dict(body["settings"])
    settings["required_profile"]=slot_tag(settings["required_profile"],salt)
    body["settings"]=settings
    return dict(data,detail=body)


def decode(data,salt):
    """从固定白名单恢复一次订单，用原任务目录和各功能校验器核实该指令是否能进入启动阶段。"""
    current(data)
    action,value=data["kind"],data["detail"]
    if action=="tools":
        flags(exact(value,SWITCHES),SWITCHES)
        return value
    if action=="approve":
        require(type(value) is str and safety.DIGEST.fullmatch(value))
        return value
    if action!="job":
        require(value is None)
        return None
    exact(value,("key","plan","settings","trial","style","recover","long","finish","estate","tools","day"))
    require(value["day"]==data["day"],"任务确认日期不一致，未执行旧任务")
    flags(value,("recover","long","finish","estate"))
    flags(exact(value["tools"],SWITCHES),SWITCHES)
    key,plan=value["key"],value["plan"]
    require(type(key) is str)
    tasks.task(key)
    raw=dict(schema(value["settings"],tasks.Settings))
    raw["battle"]=_battle(raw["battle"])
    raw["required_profile"]=local_slot(raw["required_profile"],salt)
    settings=tasks.Settings(**raw)
    trial=None if value["trial"] is None else _rows(value["trial"])
    require(not value["finish"] or value["long"])
    require(key=="daily_plan" or not value["long"] and settings.required_profile is None)
    require(key=="sequence" or trial is None)
    if key=="daily_plan":
        from devtools import daily_runner
        plan=_plan(plan)
        daily_runner.validate(plan,settings)
        require(not value["long"] or settings.focus_game and not settings.required_profile)
    elif key=="sequence":
        plan=seq(plan,len(tasks.sequence.ORDER))
        if trial is not None:
            tasks.prepare_trial(plan,trial,settings)
        else:
            require(bool(plan) and tasks.sequence.ordered(plan)==plan)
    elif key=="repeat":
        plan=seq(plan,3)
        tasks.repeat.validate(plan,stage=settings.repeat_stage)
    elif key=="case_run":
        require(type(plan) is int and plan==ec.CASE_COST)
    elif key=="vine_reward" or key=="vine" and plan is not None:
        require(type(plan) is int)
        tasks.receipts.vine_topic(plan)
    else:
        require(plan is None)
    # 逐项权限、当前账号、待核收据、价格和实扣仍由原执行入口重新验证。这里不构造任何票据。
    return dict(value,plan=plan,settings=settings,trial=trial,style=_battle(value["style"]))


@lru_cache(maxsize=1)
def _progress_names():
    """从本版运行记录的固定词表生成任务和阶段名称集合，只在第一次显示进度时建立。"""
    from devtools import recovery,run_history
    jobs=frozenset(run_history.task_name(key) for key in recovery.TASKS|{"other"})
    # 战斗设置与实际战斗的看护代号相同，界面只额外接受这一条固定中文名称。
    stages=frozenset(run_history.stage_name(key) for key in recovery.STAGES|{"other"})|{run_history.BATTLE_SETTINGS}
    return jobs,stages


def progress(value):
    """验证用于主界面计时的四项读数，返回原有进度控件接受的元组。绝不传游戏窗口、标题或任意文字。"""
    from devtools import run_history
    require(type(value) in (list,tuple) and len(value)==4)
    job,stage,state,elapsed=value
    jobs,stages=_progress_names()
    require(type(job) is str and job in jobs and type(stage) is str and stage in stages and
            type(state) is str and state in run_history.RESULTS.values() and
            type(elapsed) is int and 0<=elapsed<=run_history.MAX_SECONDS)
    return job,stage,state,elapsed


def meter(value):
    """用实际五档和分数恢复只供显示的计量值。未读到时不补零。"""
    if value is None:
        return None
    raw=dict(schema(value,footprints.Meter))
    for key in ("opened","ready"):
        raw[key]=seq(raw[key],len(footprints.TARGETS))
    return footprints.checked_meter(footprints.Meter(**raw))


def roster(value):
    """还原仅供展示的四个搭档槽。未识别的空槽沿用本机空白样式，出战仍由实际配队入口核对。"""
    names=seq(value,4)
    require(len(names)==4 and all(x is None or type(x) is str and len(x)<64 for x in names))
    return tuple(x or "" for x in names)
