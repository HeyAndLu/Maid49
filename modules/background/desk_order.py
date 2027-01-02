"""主界面和分身共用的单次任务快照。只复原明确列出的类型，不反序列化对象、路径、脚本或键鼠事件。"""
from contextlib import closing
from dataclasses import asdict,fields
from datetime import date
from functools import lru_cache
import hashlib
import sqlite3
import time

from modules.management.orchestration import tasks
from modules.management.daily_plan import daily_plan as dp
from modules.background import desk_lease
from modules.management.resources import energy_clock as ec
from modules.daily_rewards import footprints
from modules.combat import profiles
from modules.control import safety
from modules.session.account import profiles as account_profiles

# 发送、接单和执行各自核时。只在本地交接已接单的原客户端时扣除一次实测读盘。
MAX_AGE=180000
# 工具开关和未启动的「打开游戏」都不含任务参数。只有 job 会携带完整的本轮快照。
COMMANDS=frozenset(("open","panel","tools","job","version","approve","proof","inspect","close"))
SWITCHES=("story","battle","in_task")
ROTATION_FLAGS=("read_only","current_first","skip_errors","return_first")
PARTIAL={"skipped":"有跳过","remaining":"有余项","remaining_skipped":"有余项和跳过"}
# 旅馆只比较本单选择，模式和主题上限共用任务入口的定义。
HOTEL_FIELDS=tuple(f.name for f in fields(tasks.Settings) if f.name.startswith("hotel_"))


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
    return tuple(dp.Row(**schema(row,dp.Row)) for row in seq(data,len(dp.PLAN_STAGES)))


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
    require(ec.owner_mode(key) in ec.TRACKED,"分身记录方式无效")
    return hashlib.sha256((salt+"|"+key).encode("utf-8")).hexdigest()


class SlotBusy(ValueError):
    """只读显示源暂时被占用。任务接单、记录缺失及身份不符均不能据此恢复。"""


def local_slot(tag,salt,profile,*,display=False):
    """从同一本机只读账本匹配已核对的临时标记，不能回退到最近登录的号。"""
    if tag is None:
        return None
    require(type(tag) is str and safety.DIGEST.fullmatch(tag) and profile in ec.TRACKED,"未能核实分身账号记录")
    # 首次开单时余额可能尚未写入。显示标记只用来找到已选单号，不代替余项和账本核对。
    if display and profile==ec.SINGLE:
        require(tag==slot_tag(ec.SINGLE,salt),"分身记录方式与当前选择不符")
        return ec.SINGLE
    require(ec.book_path(profile).is_file(),"未能核实分身账号记录")
    try:
        with closing(ec.Book(readonly=True,profile=profile,nowait=display)) as book:
            rows=book.dashboard(int(time.time()))[0]
            found=[row[0] for row in rows if ec.owner_mode(row[0])==profile and slot_tag(row[0],salt)==tag]
    except (sqlite3.Error,OSError,ValueError) as exc:
        # 只有显示匹配可在下一轮重查。SQLite 扩展错误码低八位是本次的主错误码。
        busy=((getattr(exc,"sqlite_errorcode",0) or 0)&255) in (sqlite3.SQLITE_BUSY,sqlite3.SQLITE_LOCKED)
        if display and (busy or getattr(exc,"winerror",None) in (32,33)):
            raise SlotBusy("分身显示记录暂时占用") from exc
        raise ValueError("未能核实分身账号记录") from exc
    require(len(found)==1,"分身账号记录已变化，请重新核对")
    return found[0]


def switches(app):
    """只取主界面明确设置的三个开关。独立工具和任务中的剧情权限互不代替。"""
    return dict(story=app.tools.story.get(),battle=app.tools.battle.get(),in_task=app.tools.in_task.get())


def _check_hotel(body):
    """核对本次手动旅馆指令。推关只是本单模式，不代表今后可以自动启动或附带领取。"""
    key,raw=body["key"],body["settings"]
    if key!="hotel":
        require(all(type(raw.get(f.name)) is type(f.default) and raw.get(f.name)==f.default
                    for f in fields(tasks.Settings) if f.name in HOTEL_FIELDS),
                "独立旅馆设置不能附在其他任务上")
        if key=="sequence":
            require(type(body["plan"]) in (tuple,list) and "hotel" not in body["plan"],
                    "请在旅馆或今日计划中选择旅馆任务")
        return
    require(raw.get("hotel_mode") in tasks.HOTEL_MODES and raw["profile"]==ec.AUTO,
            "请为本号选择旅馆任务")
    # 在分身开始前按原始类型重建同一套旅馆参数，不让未知开关变成实领。
    tasks.Settings(**{name:raw[name] for name in HOTEL_FIELDS})
    require(all(body["tools"][name] is False for name in SWITCHES) and body["estate"] is False,
            "旅馆不能附带剧情跳过、独立工具或地产状态")
    require(raw["level"] is None and raw["vine_level"] is None and raw["case_stage"]==""
            and not raw["vine_chapter"] and raw["vine_focus"] is False
            and raw["tutorial_clues"] is False and raw["build_deck"] is False,
            "旅馆不能附带其他玩法的关卡或专用操作")
    require(body["plan"] is None and body["trial"] is None and body["long"] is False
            and body["finish"] is False and body["recover"] is False,
            "独立旅馆仅接受本次运行，不能携带其他计划或自动续接")
    require(raw["required_profile"] is None and raw["resume"] is False
            and raw["auto_monthly"] is False and raw["footprints"] is False
            and raw["refill_keep"] is None and raw["threshold_mode"] is False
            and raw["coffee_cost"] is None and raw["coffee_budget"] is None and raw["coffee_auto"] is False,
            "旅馆不能附带其他玩法的消费和领取许可")


def check_hotel_handoff(detail,settings):
    """以接单原文核对即将交出的不可变设置。重连摘要和本地草稿都不能补出续玩许可。"""
    require(detail["key"]=="hotel","旅馆任务归属已变化")
    _check_hotel(detail)
    raw=detail["settings"]
    for name in HOTEL_FIELDS:
        value=getattr(settings,name,None)
        require(type(value) is type(raw[name]) and value==raw[name],"旅馆目标或续玩许可已变化，请重新确认")


def _check_rotation(body,read_only):
    """整批只运行一次。账号取自批内各条，读数轮换不能附带领取或执行计划的许可。"""
    raw=body["settings"]
    require(raw["profile"]==ec.AUTO and raw["switch_id"]=="" and raw["plan_owner"] is None
            and raw["required_profile"] is None and raw["resume"] is False
            and raw["footprints"] is (not read_only) and (not read_only or raw["auto_monthly"] is False),
            "轮换模式和账号、领取设置不一致，请重新确认。")
    require(body["trial"] is None and all(body[k] is False for k in ("long","finish","recover","estate")),
            "账号轮换不能附带试跑、自动续接或其他账号的处理状态。")


def freeze(app,key,plan,settings,trial,style,recover,long,finish_stuck,authorized_day):
    """将已确认的任务锁定在内存中，返回与 Tk 控件脱离的快照，不读取任何游戏画面。"""
    today=ec.day(int(time.time()))
    require(authorized_day==today,
            "游戏日已变化，请重新确认")
    tasks.task(key)
    require(tasks.player_job(key,trial),"请从正式功能页重新选择任务")
    body={"key":key,"plan":asdict(plan) if key=="daily_plan" else plan,
          "settings":asdict(settings),"trial":None if trial is None else [asdict(row) for row in trial],
          "style":asdict(style),"recover":recover,"long":long,"finish":finish_stuck,
          "estate":app.estate_sent.is_set(),"tools":switches(app),"day":authorized_day.isoformat()}
    if key=="rotation":
        # 保留已冻结的 Batch，到实际发送时才用本次连接的标记构造白名单报文。
        body["estate"]=False
        _check_rotation(body,plan.read_only)
    elif key=="hotel":
        # 只收窄本次传输副本，不修改本人保存的开关或其他任务设置。
        body["settings"]["auto_monthly"]=False
        body["recover"]=False
        body["tools"]=dict.fromkeys(SWITCHES,False)
        body["estate"]=False
    _check_hotel(body)
    return body


def request(kind,detail=None,locations=(None,None)):
    """创建一项尚未发送的指令。计时从本人点击时开始，程序重连后不得凭旧编号补发。"""
    require(kind in COMMANDS)
    # 点击确认和创建请求可能正好分处换日两侧。任务沿用已冻结的游戏日，其余工具用创建时刻。
    return {"kind":kind,"tick":desk_lease._ticks(),"day":detail["day"] if kind=="job" else ec.day(int(time.time())).isoformat(),
            "detail":detail,"locations":locations}


class Expired(ValueError):
    """来源、报文头和时钟格式都已核实，但本次请求已失去时效。只能拒单，不能续期。"""


def current(data,*,client_wait=None):
    """单调时钟和游戏日均按原单核对。client_wait 只由分身本次交接传入，不是报文字段。"""
    exact(data,("kind","tick","day","detail","locations"))
    require(type(data["kind"]) is str and data["kind"] in COMMANDS)
    now=desk_lease._ticks()
    require(type(data["tick"]) is int and 0<=data["tick"]<=now)
    require(type(data["day"]) is str and len(data["day"])==10
            and date.fromisoformat(data["day"]).isoformat()==data["day"])
    elapsed=now-data["tick"]
    if client_wait is not None:
        from modules.session.preflight import hot_update
        tick,begin,end=client_wait
        require(data["kind"]=="job" and all(type(n) is int for n in client_wait)
                and tick==data["tick"] and tick<=begin<=end<=now
                and end-begin<=hot_update.NORMAL*1000,"原客户端等待记录不符")
        # 两次交接检查都从原 tick 重算。同一段等待不会累计续期，开始读盘前已超时也无法恢复。
        elapsed-=end-begin
    if elapsed>MAX_AGE or data["day"]!=ec.day(int(time.time())).isoformat():
        raise Expired("本次启动已超时或已换游戏日，未执行旧任务")


def partial_result(packet,size):
    """末尾可附一项只读结果码。兼容原回执，不从摘要猜余项，也不能用它确认任务成功。"""
    fields=seq(packet,size+1)
    if len(fields)==size:
        return None
    require(len(fields)==size+1 and type(fields[-1]) is str
            and fields[-1] in PARTIAL)
    return fields[-1]


def read_state(data):
    """校验分身现状的只读结构，返回同一份经检查的字典，严禁用它还原任务参数或授权。"""
    names=("kind","tick","key","tools","wait","estate","game","result","serial","local")
    # 足迹只供显示，单独在原单内解码。旧快照缺少它也不影响真实任务及终态。
    exact(data,(*names,"activity") if type(data) is dict and "activity" in data else names)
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
        partial=partial_result(result,6)
        tick,op,ok,text,warning,serial=result[:6]
        require(not partial or op in ("job","scheduled") and ok is True and warning is False)
        require(type(serial) is int and 0<=serial<=data["serial"])
        require(type(tick) is int and type(op) is str and type(ok) is bool and
                type(warning) is bool and type(text) is str and len(text)<=1200)
        require((op in COMMANDS and 0<tick<=desk_lease._ticks()) or (op=="scheduled" and tick==0))
    return data


def _switch_tag(token,salt):
    """分身只收本连接的临时标记。认证资料和本机条目号都留在同一 Windows 用户下。"""
    return hashlib.sha256((salt+"|switch|"+token).encode("utf-8")).hexdigest()


def _rotation_packet(batch,salt):
    """只发临时标记和已确认的本号计划，不直接序列化带有本机选择号的 Batch 或 Entry。"""
    packet={name:getattr(batch,name) for name in ROTATION_FLAGS}
    packet["entries"]=[{"tag":_switch_tag(item.token,salt),"number":item.number,
                        "plan":None if item.plan is None else asdict(item.plan)} for item in batch.entries]
    return packet


def _rotation_fields(body):
    """只校验线路上的标记和计划。整包由管道限制字节数，过期单到此为止，不查账号库。"""
    plan=exact(body["plan"],("entries",*ROTATION_FLAGS))
    flags(plan,ROTATION_FLAGS)
    _check_rotation(body,plan["read_only"])
    require(type(plan["entries"]) is list and plan["entries"],"本次轮换没有选中账号。")
    records=[]
    seen=set()
    for entry in plan["entries"]:
        exact(entry,("tag","plan","number"))
        require(type(entry["number"]) is int and entry["number"]>0,"请重新读取账号列表序号。")
        tag=entry["tag"]
        require(type(tag) is str and safety.DIGEST.fullmatch(tag) and tag not in seen,
                "轮换账号标记无效或重复，请重新选择。")
        seen.add(tag)
        require((entry["plan"] is None)==plan["read_only"],"轮换模式与本号计划不符。")
        records.append((tag,None if plan["read_only"] else _plan(entry["plan"]),entry["number"]))
    return tuple(records),{name:plan[name] for name in ROTATION_FLAGS}


def _local_rotation(plan,salt,settings):
    """接单前一次核对整批绑定，按原顺序恢复。任一标记失效都不猜号或下发部分任务。"""
    from modules.management.daily_plan import rotation
    from modules.session.account.vault import resolve_tags
    records,options=plan
    tags=tuple(tag for tag,_,_ in records)
    tokens=resolve_tags(tags,lambda token:_switch_tag(token,salt))
    entries=tuple(rotation.Entry(token=token,plan=item,number=number)
                  for token,(_,item,number) in zip(tokens,records,strict=True))
    batch=rotation.Batch(entries=entries,**options)
    rotation.validate(batch,settings)
    return batch


def outgoing(data,salt):
    """仅在已核实的新连接中生成发送副本，本地所选余项号替换为一次性标记。"""
    current(data)
    if data["kind"]!="job":
        return data
    body=dict(data["detail"])
    _check_hotel(body)
    if body["key"]=="rotation":
        body["plan"]=_rotation_packet(body["plan"],salt)
    settings=dict(body["settings"])
    for name in ("required_profile","plan_owner"):
        settings[name]=slot_tag(settings[name],salt)
    if settings["switch_id"]:
        settings["switch_id"]=_switch_tag(settings["switch_id"],salt)
    body["settings"]=settings
    return dict(data,detail=body)


def packet_fields(data):
    """只校验报文结构和固定参数。过期单也要过这一层，不打开安装目录或解析本机账号。"""
    locations=data["locations"]
    require(type(locations) in (list,tuple) and len(locations)==2 and
            all(item is None or type(item) is str and 1<=len(item)<=1024 and "\0" not in item
                for item in locations))
    action,value=data["kind"],data["detail"]
    if action=="tools":
        flags(exact(value,SWITCHES),SWITCHES)
        return value
    if action=="approve":
        require(type(value) is str and safety.DIGEST.fullmatch(value))
        return value
    if action=="open":
        # 主端本单的切回开关。空值保留旧请求的只核实语义。
        require(value is None or type(value) is bool)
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
    require(tasks.player_job(key,value["trial"]),"分身不执行旧试跑指令，请重新选择任务")
    raw=dict(schema(value["settings"],tasks.Settings))
    _check_hotel(value)
    raw["battle"]=_battle(raw["battle"])
    require(type(raw["profile"]) is str)
    require(type(raw["switch_id"]) is str and (not raw["switch_id"] or
            key in account_profiles.BOUND_JOBS and raw["profile"]==ec.AUTO
            and safety.DIGEST.fullmatch(raw["switch_id"])))
    tag=raw["required_profile"]
    require(tag is None or type(tag) is str and safety.DIGEST.fullmatch(tag))
    owner=raw["plan_owner"]
    require(owner is None or (key=="daily_plan" and raw["profile"]==ec.AUTO and not raw["switch_id"]
                              and tag is None and type(owner) is str and safety.DIGEST.fullmatch(owner)))
    trial=None if value["trial"] is None else _rows(value["trial"])
    require(not value["finish"] or value["long"])
    require(key=="daily_plan" or not value["long"] and tag is None)
    require(key=="sequence" or trial is None)
    if key=="daily_plan":
        plan=_plan(plan)
    elif key=="rotation":
        plan=_rotation_fields(value)
    elif key=="sequence":
        plan=seq(plan,len(tasks.sequence.ORDER))
    elif key=="repeat":
        plan=seq(plan,3)
    elif key=="case_run":
        require(type(plan) is int and plan==ec.CASE_COST)
    elif key=="vine_reward" or key=="vine" and plan is not None:
        require(type(plan) is int)
        tasks.receipts.vine_topic(plan)
    else:
        require(plan is None)
    return dict(value,plan=plan,settings=raw,trial=trial,style=_battle(value["style"]))


def decode(data,salt):
    """只有有效订单能匹配本机记录并实例化任务。接单后仍须由正式入口核号、核价和核收据。"""
    current(data)
    value=packet_fields(data)
    if data["kind"]!="job":
        return value
    key,plan,trial=value["key"],value["plan"],value["trial"]
    raw=value["settings"]
    # 必须与本机已保存的开关一致，不能由远端任务临时关闭识别或跨库载入余项。
    ec.check_mode(raw["profile"],safety.load())
    for name in ("required_profile","plan_owner"):
        raw[name]=local_slot(raw[name],salt,raw["profile"])
    if raw["switch_id"]:
        from modules.session.account.vault import resolve_tag
        raw["switch_id"]=resolve_tag(raw["switch_id"],lambda token:_switch_tag(token,salt))
    settings=tasks.Settings(**raw)
    if key=="daily_plan":
        from modules.management.daily_plan import daily_runner
        daily_runner.validate(plan,settings)
        require(not value["long"] or settings.focus_game and not settings.required_profile)
    elif key=="rotation":
        plan=_local_rotation(plan,salt,settings)
    elif key=="sequence":
        if trial is not None:
            tasks.prepare_trial(plan,trial,settings)
        else:
            require(bool(plan) and tasks.sequence.ordered(plan)==plan)
    elif key=="repeat":
        tasks.repeat.validate(plan,stage=settings.repeat_stage)
    return dict(value,plan=plan,settings=settings)


@lru_cache(maxsize=1)
def _progress_names():
    """从本版运行记录的固定词表生成任务和阶段名称集合，只在第一次显示进度时建立。"""
    from modules.recovery import supervisor as recovery
    from modules.management.orchestration import run_history
    jobs=frozenset(run_history.task_name(key) for key in recovery.TASKS|{"other"})
    # 战斗设置与实际战斗的看护代号相同，界面只额外接受这一条固定中文名称。
    stages=frozenset(run_history.stage_name(key) for key in recovery.STAGES|{"other"})|{run_history.BATTLE_SETTINGS}
    return jobs,stages


def progress(value):
    """验证用于主界面计时的四项读数，返回原有进度控件接受的元组。绝不传游戏窗口、标题或任意文字。"""
    from modules.management.orchestration import run_history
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


def final_activity(value,tick,serial):
    """只接回原单的最终足迹。定时单按序号区分，主页发起的相邻两单另核启动时刻。"""
    started,number,day,raw=seq(value,4)
    require(type(started) is int and type(number) is int and (started,number)==(tick,serial))
    require(type(day) is str and day==ec.day(int(time.time())).isoformat())
    result=meter(raw)
    require(result is not None and not result.ready)
    return day,result


def roster(value):
    """还原仅供展示的四个搭档槽。未识别的空槽沿用本机空白样式，出战仍由实际配队入口核对。"""
    names=seq(value,4)
    require(len(names)==4 and all(x is None or type(x) is str and len(x)<64 for x in names))
    return tuple(x or "" for x in names)
