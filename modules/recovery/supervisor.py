"""记录失败与停止原因。断线恢复只允许一次，普通页面的两轮原任务纠错由 menu_recovery 单独处理。"""
import json
from datetime import datetime
import time

from modules.control import desktop
from modules.recovery import clicks, incidents, run_trace
from modules.control.vision import position,vision
from modules.session.navigation import field
from modules.management.resources import state_paths
from modules.session.preflight import hot_update


# 仅重做未发生领取的日常入口。战斗、进本、材料预算、线路和小游戏不得由恢复逻辑调用。
RESUMABLE = frozenset(("daily", "mail", "chores"))
JOURNAL = state_paths.ROOT/"异常记录.jsonl"
# 只写枚举。任何未识别的报错均映射到通用类别，不保存原始文字、账号、路径或截图。
TASKS = frozenset(("story_skip","combat_tool","standby_close","standby_open","preflight","daily_plan","energy_read","travel_read","estimate","gear_survey","hero","books","seek","repeat","single","chores",
                   "daily", "mail", "coffee", "fast", "peak", "hotel", "vine", "field","sequence",
                   "party","hero_preview","book_preview","coffee_preview","peak_preview","vine_preview","revive",
                   "passbook","pass_preview","stages","stage_preview","estate","estate_preview",
                   "gear","gear_map","gear_preview","reward_reach","vine_reward","case_preview","case_run"))
# 运行到哪一步由执行器提供固定代号。异常日志和界面共用这份表，不把上一层入口当成实际停机位置。
# update_restart 仅供解读旧记录。新版遇到此类提示直接停下，不能申请此阶段的输入。
# 长期运行的开关游戏单独记为步骤。此表只翻译日志，不注册独立任务或键鼠权限。
DETAILS={"assist_close":"关闭协助报告","standby_close":"结束本轮游戏","standby_open":"重新打开游戏",
         "estate_overview":"查看协助总览","estate_choose":"选择空闲协助项目","estate_pick":"选择协助人选",
         "estate_first_start":"开始空位协助","estate_return":"返回协助上页",
         "exit_confirm":"核实本轮游戏","exit_request":"等待游戏关窗","exit_background":"等待后台退出",
         "exit_idle":"等待桌面空闲","exit_check":"核对残留进程和账目","exit_finish":"核实原进程退出",
         "launcher_verify":"核实官方启动器","launcher_wait":"等待开始游戏","launcher_client":"等待游戏窗口",
         "launcher_idle":"等待游戏前台空闲","panel_front":"恢复启动器前台","client_front":"等待新游戏到前台",
         "client_wait":"等待原游戏显示或退出","client_check":"核实无窗残留","client_release":"等待原引导退出",
         "start_wait":"等待开始提示","enter_wait":"等待进城",
         "verify_assets":"等待客户端检查资源","update_restart":"旧版热更新重启",
         "activity_hub":"打开城中动向","estate_card":"打开城市地产","hub_back":"退出城中动向",
         "pass_menu":"打开侦探行令","stage_menu":"打开阶段计划","postal":"打开邮件","mail_back":"退出邮件",
         "pass_chronicle":"切到纪事","pass_book":"切到行录","pass_back":"退出侦探行令","dismiss":"关闭奖励提示",
         "pass_notice_close":"确认已获得的行录道具",
         "menu":"打开主菜单","menu_return":"核实当前页面与返回路径","agenda":"打开待办事项","training":"切换历练","energy_meter":"读取精力",
         "refill_open":"查看体力补充方式","refill_cancel":"关闭体力补充","refill_confirm":"使用一瓶稳定剂",
         "refill_pick":"打开稳定剂数量页","refill_abort":"取消兑换","refill_received":"核对补充到账",
         "practice_unpaid":"精力不足，仅挑战",
         "material_list":"选择历练副本","case_preview":"周本选阶","case_run":"重案回顾",
         "gate_key":"开启沙漏","case_party":"核对周本出战队伍","case_party_back":"退出周本备战",
         "case_seek":"接近周本光环","case_open":"查看周本报价","case_claim":"领取周本奖励",
         "case_exit":"确认周本掉落","case_recheck":"复核周本次数和精力","mail_open":"等待收件箱",
         "pause_practice":"暂停无奖励单场","case_practice_leave":"核实无奖励周本离场询问",
         "pause_settings":"打开暂停设置","pause_resume":"继续当局","pause_return":"取消退出战斗",
         "story_skip":"剧情跳过","combat_tool":"自动战斗",
         "lesson_card":"阅读教学提示","party_back":"退出搭档页",
         "monthly_claim":"领取当日月卡","monthly_wait":"核对月卡结果","monthly_close":"关闭月卡回执",
         "agenda_back":"退出历练页","todo":"打开待办快捷页","roam":"切换城中漫游",
         "gear_list":"选择行装整顿","peak_select":"峰值营业列表","estate_assist":"领取地产协助","estate_dispatch":"一键协助","coffee_start":"咖啡开局",
         "coffee_claim":"领取本局咖啡奖励","coffee_failure":"退出已核实的营业结算","coffee_shop_exit":"离开咖啡工坊",
         "coffee_recover":"暂停并核实本局退出条件",
         "travel_info":"查看行程倒计时","travel_cancel":"关闭行程预览","coffee_end":"营业结算","coffee_report":"营业返回列表","coffee_play":"制作咖啡","coffee_balance":"咖啡行程核账",
         "teleport":"核对快速移动","material_back":"返回历练列表",
         "trial_gate_wait":"等待上场奖励消失",
         "material_walk":"前往副本沙漏","material_enter":"核对历练入口","gear_survey":"行装检查",
         "gear_detail":"行装详情","gear_wait":"等待行装","gear_back":"退出行装","gear_catalog":"行装列表",
         "vine_restore":"复核续局","vine_hand":"识别手牌","vine_submit":"选牌及提交",
         "vine_score":"出牌计分","vine_shop":"桌边服务","vine_result":"胜负统计",
         "vine_reward":"竞秘胜局领奖","vine_quote":"核对竞秘报价","vine_balance":"空闲行程核账",
         "vine_exit":"竞秘到账退出","gear":"行装整顿","gear_map":"行装地图","gear_gate":"行装沙漏",
         "gear_preview":"行装选阶","gear_enter":"进入行装副本","gear_fight":"行装战斗",
         "reward_reach":"走近奖励点","seek":"寻找奖励点","book_again":"同本再来一次"}
# 仅供日志和异常摘要使用。动作词取自旅馆执行器，不回显房号、价格、角色或选项原文。
_HOTEL_GROUPS=(
    (("city","rejoin","weekly_back"),"hotel_city","前往旅馆"),
    (("browse","theme","tier","lobby","enter","route","wish"),"hotel_lobby","旅馆主题、层级与奖励设置"),
    (("team","partners","party","join","view_up","view_down","start"),"hotel_party","旅馆队伍与登记入住"),
    (("door","walk","back","side","sprint","refocus","chart","course"),"hotel_door","识别房门与行走"),
    (("battle","fight","assist","resume_battle","hourglass","recover_glass"),"hotel_battle","旅馆战斗"),
    (("event","open_event","line","choice","select","talk","answer"),"hotel_event","旅馆事件与选项"),
    (("bag","equip","bonus","smart","pick","gift","relic","loot","card","bless","accept","notice_close",
      "offer_refresh","evo_pick","reshape","incentive"),"hotel_loot","旅馆选卡、装配与奖励"),
    (("shop","shopdone","shelf","chef","buy","heal","supply","goods","fruit","pace","till","reshape_shop"),
     "hotel_shop","旅馆局内补给"),
    (("pause","resume","dismiss","save_pause","result_pause","unstick","preserve"),"hotel_pause","旅馆暂停与提示"),
    (("lost","fall","settle","checkout","back_lobby","lobby_exit","exit"),"hotel_settle","旅馆退房与离场"),
)
_HOTEL_STEPS={word:code for words,code,_ in _HOTEL_GROUPS for word in words}
DETAILS.update({key:title for _,key,title in _HOTEL_GROUPS})
DETAILS["hotel"]="希尔伯特旅馆"


def hotel_stage(key):
    """将旅馆行动归入固定阶段，未知行动只显示旅馆名称，其他任务保持原值。"""
    if type(key) is not str or not key.startswith("hotel_"):
        return key
    # 先按下划线匹配两个完整词，避免 back_lobby、resume_battle、reshape_shop 被首词误分。
    parts=key.split("_",3)
    if len(parts)>=3:
        detail=_HOTEL_STEPS.get(parts[1]+"_"+parts[2])
        if detail:
            return detail
    return _HOTEL_STEPS.get(parts[1],"hotel")


STAGES = TASKS | frozenset(field.ACTIONS) | frozenset(DETAILS) | {"battle", "daily_claim", "mail_claim",
                                           "reward_select","reward_claim", "reconcile", "recovery", "foreground","vine_tutorial",
                                           "vine_navigation","coffee_navigation","peak_navigation","vine_chapter","vine_select","coffee_select",
                                           "vine_intro","coffee_intro","peak_intro","stage_claim","stage_back","estate_claim","estate_back"}
# 下列代号只用于解读旧版本的本地记录。绝不合并进 TASKS、STAGES 或输入控制器的操作许可。
HISTORY_TASKS={"full_daily":"旧版整套试跑","simple":"旧版模式设置","yellow":"旧版黄光训练","red":"旧版红光训练",
               "route_step":"旧版路线试走","route_run":"旧版路线","danger":"旧版危险感知","screen_test":"旧版画面检查"}
HISTORY_STAGES=frozenset(HISTORY_TASKS) | frozenset((
    "practice_back","end_pause","route","atlas_pin","atlas_pan","atlas_zoom","city_map","bridge_travel",
    "collapse","restore","practice","yellow_enter","red_enter","walk","approach","hourglass","lesson","lesson_done",
    "parry","react","counter","resume","leave","attack","skill","ultimate","finish","fight","leave_done","room",
    "red_lesson","red_done","dodge","evade","riposte","red_run","red_settle","west","east","south","north","sw",
    "classic","city_yaw","city_stride","city_side","view_next","north_menu","north_select","north_back","north_setup",
    "street_return","street_leg","street_left","street_right","post_pull","post_return","maid_near","maid_talk",
    "maid_photo","maid_align","maid_carry","maid_steer"))
# 历史记录只显示固定中文标签，不把旧文件内容直接写到界面。
HISTORY_NAMES={**dict.fromkeys(HISTORY_STAGES,"旧版操作"),**HISTORY_TASKS}
EVENTS = {"entry_lost":"便携启动器或原分身连接失效","hotkey":"急停或前台通知不可用","sleep":"检测到休眠或恢复","locked":"桌面锁定或不可用","watchdog":"输入监视中断",
          "manual_check":"更新或验证需本人处理","build_changed":"客户端版本变化","release":"按键释放未确认","unknown":"界面未确认","interference":"检测到人工操作",
          "offline80": "断线 80", "window_lost": "窗口消失", "crash": "确认闪退",
          "f9":"按下 F9","focus_lost":"游戏失焦","cancelled":"主动取消",
          "new_day":"游戏日已变化，未沿用旧任务",
          "guard": "识别或状态异常", "user_stop": "急停或失焦", "unsettled": "本次操作结果未读清",
          "start_fade": "开始文字渐变", "shift": "地标偏移", "mail_gray": "邮件按钮置灰",
          "row_icon": "进度前缀干扰", "glint": "按钮扫光", "uncertain_cost": "精力核账异常",
          "danger": "危险感知红圈", "permission": "权限不匹配", "no_focus": "前台不可用",
          "occluded":"游戏窗口被遮挡","itinerary_uncertain":"行程待刷新",
          "unexpected":"未分类执行异常","incomplete":"任务未交回完整结果","preserved":"保留原现场"}
RESULTS = {"stopped": "已停止", "checking":"正在核查","returning": "尝试恢复", "city": "已回城市", "resuming": "恢复日常",
           "ok": "已完成", "failed": "恢复中止", "calibrated": "已校准", "locked": "禁止重放"}
# 日志中的代码保持稳定，界面将常见阶段转换成易读的中文，其他代码保留以便排查。
STAGE_NAMES = {**HISTORY_NAMES,**DETAILS,"hero": "手法积累", "hero_fight": "首领战斗", "hero_travel": "英雄历练传送",
               # 与实际任务阶段一一对应，现场用时和异常记录不再把选卡、走到沙漏和战斗设置混在一起。
               "hero_list":"选择手法积累","hero_card":"选择英雄的道路","hero_walk":"走向英雄历练沙漏",
               "settings":"打开设置","back":"返回主菜单","book_exit":"退出历练结算",
               "book_walk":"走向实战锻炼沙漏","book_open":"核对开启实战锻炼","supplies":"选择日常筹备",
               "book_enter":"进入实战锻炼", "hero_enter": "进入英雄历练", "hero_open": "开启英雄历练", "battle": "战斗",
               "party":"识别搭档","hero_preview":"手法选阶","book_preview":"材料选阶","revive":"战败复苏",
               "vine_preview":"红藤选关","coffee_preview":"咖啡选关","peak_preview":"峰值检查","vine_tutorial":"首局教学",
               "vine_navigation":"前往红藤","coffee_navigation":"前往咖啡","peak_navigation":"前往峰值",
               # 独立活动的实际菜单、传送和交互分开记时。这里只增加显示名，不增加任何可执行动作。
               "affairs":"万能事务","affairs_back":"退出万能事务","affairs_map_back":"关闭活动地图",
               "coffee_card":"核对咖啡卡与地图","coffee_travel":"咖啡快速移动","coffee_walk":"走近咖啡机",
               "coffee_open":"打开咖啡机","coffee_back":"退出营业列表","coffee_guide":"营业教学",
               "coffee_to_peak":"切到峰值营业","coffee_to_daily":"切到日常营业",
               "coffee_info":"打开工坊规则","coffee_info_read":"翻阅工坊规则","coffee_info_back":"关闭工坊规则",
               "vine_card":"选择红藤秘弈","vine_travel":"红藤传送与加载","vine_walk":"靠近牌桌",
               "vine_open":"打开牌桌","vine_guide":"竞秘教学","vine_room_back":"退出包厢选择",
               "vine_lobby_back":"离开竞秘大厅","vine_report":"关闭竞秘统计","vine_skip":"跳过行程奖励",
               "vine_leave_offer":"退出本局报价","vine_finish":"结算常规回合","vine_chapter":"选择红藤角色",
               "vine_select":"包厢切换","coffee_select":"咖啡切换","vine_intro":"红藤入口","coffee_intro":"营业入口",
               "peak_intro":"峰值页签","coffee":"日常营业","peak":"峰值营业","fast":"五杯速刷","vine":"红藤秘弈",
               "disconnect": "断线提示", "enter": "开始页", "square_back": "广场返程",
               "postal": "邮箱入口", "daily_pair": "漫游任务", "recovery": "恢复中",
               "repeat": "连续刷本",
               "reward_select":"选择奖励份数","reward_claim": "领取历练奖励", "reconcile": "精力记账", "foreground": "进入前台",
               "daily_claim": "漫游领奖", "mail_claim": "邮件领取", "mail": "邮件",
               "passbook":"侦探行令","pass_preview":"行令预览","pass_experience":"收取纪事经验","pass_items":"收取行录奖励",
               "stages":"阶段计划","stage_preview":"阶段进度检查","stage_claim":"收取阶段奖励","stage_back":"返回主菜单",
               "estate":"地产收益与协助","estate_preview":"地产预览","estate_claim":"收取地产收益","estate_back":"退出地产",
               "preflight":"日常启动检查","daily_plan":"日常计划","energy_read":"更新精力",
               "daily": "漫游", "chores": "日常连领","sequence":"连续执行", "other": "其他"}


def entry(task, stage, event, result):
    """产生一条过滤后的本机记录，所有外部字符串均按固定名单筛选。"""
    return {"time": datetime.now().astimezone().isoformat(timespec="seconds"),
            "task": task if task in TASKS else "other", "stage": stage if stage in STAGES else "other",
            "event": event if event in EVENTS else "guard", "result": result if result in RESULTS else "stopped"}


def record(ctx, task, event, result):
    """追加本地异常摘要，文件只增不删。32 MiB 后停止追加，并向用户说明原因。"""
    try:
        prefs=vars(ctx).get("preferences")
        if prefs is not None and not prefs.save_events:
            return
        row = entry(task, hotel_stage(ctx.phase), event, result)
        run_trace.event(ctx,"输入保护",{"原因":EVENTS[row["event"]],"检查结果":RESULTS[row["result"]]},origin=True)
        data = (json.dumps(row, ensure_ascii=False)+"\n").encode("utf-8")
        state_paths.append(JOURNAL,data,32*1024**2,durable=False)
    except desktop.Stopped:
        raise
    except Exception:
        # 日志目录校验、序列化和显示回调均可能失败。保留原业务错误，结束时再提示缺口。
        history=getattr(ctx,"run_record",None)
        if history is not None:
            history._feedback_warning=True
        _notice(ctx,"异常记录暂时无法追加，请检查本机目录或日志容量，原有记录已保留")


def _notice(ctx,message):
    try:
        ctx.log(message)
    except desktop.Stopped:
        raise
    except Exception:
        run_trace.gap(getattr(ctx,"run_record",None))


def recent():
    """解析最近三百条异常记录，仅返回合法枚举及规范时间。不复制其他字段。"""
    state_paths.prepare(JOURNAL,write=False)
    try:
        size=JOURNAL.stat().st_size
    except FileNotFoundError:
        return []
    if JOURNAL.resolve() != JOURNAL or not JOURNAL.is_file() or size > 32*1024**2:
        raise ValueError("日志路径或容量异常")
    with JOURNAL.open("rb") as src:
        src.seek(max(0,size-256*1024))
        lines = src.read(256*1024).splitlines()[-300:]
    output = []
    for raw in lines:
        try:
            row = json.loads(raw)
            stamp = datetime.fromisoformat(row["time"]).strftime("%m-%d %H:%M:%S")
            stage = row["stage"] if row["stage"] in STAGES or row["stage"] in HISTORY_STAGES else "other"
            if row["event"] in EVENTS and row["result"] in RESULTS:
                output.append(dict(time=stamp,stage=stage,event=row["event"],result=row["result"]))
        except (KeyError, TypeError, ValueError, RecursionError):
            continue
    return output


def history():
    """在本机面板显示时间和已映射的中文阶段。诊断导出使用 recent 的分类计数。"""
    output=[f"{row['time']}  {STAGE_NAMES.get(row['stage'],row['stage'])} · {EVENTS[row['event']]} · {RESULTS[row['result']]}"
            for row in recent()]
    return output or ["没有可读取的异常记录"]


def _pending(ctx):
    """仅看本轮内存凭据。未发送的报价、系统回报不明和仍未结清的原单都不能交给整项重放。"""
    state=vars(ctx)
    history=state.get("run_record")
    ledger=state.get("ledger")
    if (clicks.delivery_unknown(ctx) or clicks.pending_store(ctx) or state.get("_committing")
            or getattr(history,"pending",None) or ledger is not None and ledger.pending()
            or getattr(state.get("vine_book"),"change_pending",False)
            or getattr(state.get("energy_session"),"_pending_ticket",None) is not None
            or any(state.get(k) is not None for k in (
                "_monthly","_payment","cost_token","_reward_quote","_reward_delivery","coffee_ticket"))
            or state.get("claim_attempted") and getattr(history,"pending",None) is None):
        return True
    if state.get("task_id") in ("hotel","daily_plan","sequence"):
        journal=state.get("journal")
        if journal is not None and (journal.broken or journal.active or journal.pending or journal.pending_send
                                    or journal.deferred() or journal.interposed or journal.relocation):
            return True
    return False


class Incomplete(RuntimeError):
    """正式任务未交回结果或显式要求保留现场。不能把早退当作已办、跳过或断线。"""


class _MissingResult(Incomplete):
    """唯一可交已登记终态读者补证的早退。保留现场、核账或交接失败不属此类。"""


def _result(ctx,result):
    """只核任务级结果。步骤中的 None、False 和玩法正常结算仍归各自的判据。"""
    ctx._check_stop()
    if vars(ctx).get("_menu_preserved"):
        raise Incomplete(f"{ctx._menu_preserved}，已保留现场，未继续下一项")
    if vars(ctx).get("_menu_denied"):
        raise Incomplete("任务归属交接未完成，未继续下一项")
    if not isinstance(result,str) or not result.strip():
        raise _MissingResult("没有收到本次任务的结果，未确认完成")
    # 接手局若确实在本轮打赢且授权领奖，也会进入同一结算。正常落败和免费退出不要求收费票。
    state=vars(ctx)
    if ctx.task_id=="vine_reward" or ctx.task_id=="vine" and ctx.paid and state.get("vine_won_report"):
        from modules.management.resources import receipts
        registered=state.get("_registered_charge")
        closed=getattr(state.get("ledger"),"_closed_charge",None)
        if (not ctx.claim_attempted or state.get("_sent") is not True
                or not registered or not closed or registered[0] is not closed[0] or closed[1]!="settled"
                or closed[0].name not in receipts.VINE_COSTS or registered[1].run is not ctx.run_record):
            raise Incomplete("竞秘领奖未完整核实本次原票和结清，保留当前页，未重复领取")
        if state.get("_vine_lobby_confirmed") is not True:
            raise Incomplete("竞秘原票已核账，尚未核实回厅，未再次领取")
    if _pending(ctx):
        raise Incomplete("本次操作结果未读清，未重复点击")
    return result


def _retain_pending(ctx):
    """protect 内的无票在途也要交给 managed。只记本轮待核事实，不伪造票号或触碰原账。"""
    history=vars(ctx).get("run_record")
    if history is not None and getattr(history,"_controller",None) is ctx:
        history._unresolved=True


def _stop(ctx,task,error):
    """停止优先于取图、诊断、日志和重入。看护只释放原任务，最终释放核验仍由 managed 负责。"""
    stopped=incidents.stopping(error)
    if stopped is None and not ctx.stop.is_set():
        try:
            ctx._check_stop()
        except desktop.Stopped as stop:
            stopped=stop
        except Exception as check_error:
            # 看护查询本身出错，先禁发并松键，再仅记文字，不递归调用取图或恢复。
            watch=vars(ctx).get("_watch")
            if watch is not None and watch.ctx is ctx:
                watch.abort("watchdog")
            else:
                desktop.latch_stop(ctx,"watchdog")
            incidents.signal(ctx,"blocked",error=check_error,text_only=True)
        else:
            return
    reason=desktop.stop_event(ctx)
    watch=vars(ctx).get("_watch")
    if watch is not None and watch.ctx is ctx and (watch.armed.is_set() or watch.held and watch.held.active):
        watch.abort(reason)
    # F9 先松键再保留原单。这里只看内存标记，不查账、读图或尝试恢复。
    try:
        pending=(clicks.pending_store(ctx) or clicks.delivery_unknown(ctx) or incidents.pending_failure(ctx,error)
                 or isinstance(stopped,desktop.ReleaseUnconfirmed) and stopped.pending)
    except Exception as check_error:
        # 原停机和释放告警不能被次生核单异常替换。保留待核，不再查询故障对象。
        pending=True
        incidents.signal(ctx,"receipt",error=check_error,text_only=True,pending=True)
    if pending:
        _retain_pending(ctx)
    if stopped is not error and not isinstance(error,desktop.Stopped):
        incidents.signal(ctx,"exception",error=error,text_only=True)
    if ctx.writable:
        record(ctx,task,reason,"stopped")
    if stopped is None:
        raise desktop.Stopped(desktop.STOP_MESSAGES[reason]) from error
    raise stopped


def _category(ctx,error):
    from modules.recovery import restart
    if isinstance(error,vision.ManualNotice):
        return "manual_check"
    if isinstance(error,desktop.Obscured):
        return "occluded"
    if isinstance(error,(desktop.FocusChange,desktop.WindowMoved)):
        return "focus_lost"
    if isinstance(error,vision.ResourcePrompt) and not isinstance(error,vision.TimedOverlay):
        return "unknown"
    if vars(ctx).get("_menu_preserved"):
        # 保留现场本身不解释故障类型。未知代码错误仍按未分类上报，二者都不再派发。
        return "preserved" if isinstance(error,RuntimeError) else "unexpected"
    if isinstance(error,Incomplete):
        return "incomplete"
    if isinstance(error,restart.PlayError):
        # 原局适配器已决定保留现场或已经用完唯一一次重开，不再另走断线恢复。
        return "preserved"
    if isinstance(error,desktop.InputPending):
        return "unknown"
    if isinstance(error,(RuntimeError,ValueError,OSError,desktop.pywintypes.error)):
        return "guard"
    return "unexpected"


def _classify(ctx,error):
    """检查整条原因链。外层包装不能盖掉本人接管、身份验证或窗口变化。"""
    event="guard"
    for cause in incidents.causes(error,context=True):
        kind=_category(ctx,cause)
        if kind in ("manual_check","occluded","focus_lost","preserved"):
            return kind
        if kind!="guard" and event in ("guard","unexpected"):
            event=kind
    return event


def can_observe(ctx,error):
    """只决定能否在原步骤重新读屏。待回执不等于禁止观察，也不产生重发资格。"""
    if (ctx.stop.is_set() or incidents.stopping(error) is not None or ctx._committing
            or ctx.focus_pending.is_set() or vars(ctx).get("_menu_denied")
            or vars(ctx).get("_menu_preserved") or time.monotonic()>=ctx.end):
        return False
    watch=vars(ctx).get("_watch")
    if watch is None:
        if ctx.writable:
            return False
    elif (watch.ctx is not ctx or not watch.armed.is_set() or not watch.held
          or watch._busy() or watch.held.channel_failed or watch.release_error is not None):
        return False
    # 仅疑似资源提示允许重读，真实验证、月卡、失焦或送达异常保留各自的专用路径。
    return all(type(cause) in (vision.ResourcePrompt,_MissingResult) or _category(ctx,cause) in ("guard","unexpected")
               for cause in incidents.causes(error,context=True))


def _hotel_event(ctx,error):
    run=getattr(vars(ctx).get("run_record"),"_scene_run",None)
    saved=vars(error).get("_maid_hotel_event")
    if run is not None and saved and saved[0] is run and saved[1]==id(ctx):
        return saved[2]
    return None


def note_hotel_failure(ctx,error):
    """在原判定处分类，不给纯判页补读写失败终态，也不把活动局误记成永久待核。"""
    stopped=incidents.stopping(error)
    if stopped is not None:
        raise stopped
    run=getattr(vars(ctx).get("run_record"),"_scene_run",None)
    if run is not None and _hotel_event(ctx,error) is None:
        vars(error)["_maid_hotel_event"]=(run,id(ctx),_classify(ctx,error))


def report_failure(ctx,task,error,*,checking=False,reader=False,diagnostic=False):
    """入口、交接和重连共用。保留现场、释放残留持键并分类，不取新图、不执行原业务。"""
    _stop(ctx,task,error)
    watch=vars(ctx).get("_watch")
    held=bool(watch and watch.ctx is ctx and watch.held and watch.held.active)
    state=vars(ctx)
    phase=state.get("_phase","")
    if (phase.startswith("refill_") and isinstance(error,RuntimeError)
            and not isinstance(error,(desktop.Stopped,vision.ManualNotice,desktop.FocusChange))):
        # 不输出任何 OCR 原文。当前票和阶段决定是否已经送达，历史用药不代表正在提交。
        token=state.get("_payment")
        hint={"refill_open":"open","refill_pick":"pick","refill_abort":"cancel","refill_cancel":"cancel",
              "refill_confirm":"check","refill_received":"received"}.get(phase)
        if state.get("_refill_finished") and phase in ("refill_cancel","refill_confirm"):
            hint="closed"
        elif phase=="refill_confirm" and token and getattr(token,"name",None)=="refill" and (
                state.get("_sent") is not False or getattr(ctx.run_record,"pending",None)):
            hint="waiting"
        if hint:
            error._refill_hint=hint
    prior=_hotel_event(ctx,error)
    try:
        if prior is None or vars(error).get("_hotel_signal_owner")!=id(ctx):
            incidents.signal(ctx,"exception",error=error,text_only=diagnostic)
        if held:
            # 未知错误若越过持键作用域，首帧已在看护待报槽。先松开原键再落盘，不能据松键结果重派。
            watch._release()
            watch.flush_scene()
    except desktop.Stopped as stopped:
        _stop(ctx,task,stopped)
    _stop(ctx,task,error)
    # 只复用同一 Run、控制器和异常的分类。待核仍在下方合并当前原单和首次失败的显式事实。
    event=prior or _classify(ctx,error)
    if held and event in ("guard","unexpected"):
        event="unknown"
    try:
        from modules.recovery import restart
        pending=bool(_pending(ctx) or incidents.pending_failure(ctx,error)
                     or any(isinstance(item,restart.PlayError) and (item.pending or item.delivery_unknown)
                            for item in incidents.causes(error))
                     or ctx.claim_attempted and ctx.phase in ("estate_claim","monthly_claim","monthly_close"))
    except desktop.Stopped as stopped:
        _stop(ctx,task,stopped)
    except Exception as check_error:
        # 核单器本身抛错也须留痕，不能因此清掉业务首错或获得重试许可。
        incidents.signal(ctx,"receipt",error=check_error,pending=True,text_only=True)
        pending=True
    # 先保留原始待核事实。补读本身出错或收到急停也不会丢掉第一笔记录。
    if pending and ctx.writable:
        _retain_pending(ctx)
    defer=checking and reader and pending and can_observe(ctx,error)
    _stop(ctx,task,error)
    if ctx.writable:
        if pending and not defer:
            phase=ctx.phase
            reason=("uncertain_cost" if phase=="reconcile" else
                    "itinerary_uncertain" if phase in ("vine_balance","coffee_start","coffee_claim","coffee_balance")
                    else "unsettled")
            record(ctx,task,reason,"locked")
            journal=vars(ctx).get("journal")
            if (task=="hotel" and journal and journal.active and not journal.broken
                    and not journal.pending and not journal.pending_send and not journal.deferred()
                    and not journal.interposed and not clicks.delivery_unknown(ctx)):
                _notice(ctx,"旅馆原局还在，已保留房间进度。本局没有挂起的登记动作，不重新开局。")
            else:
                _notice(ctx,"本轮仍有原单或输入待核，保留现场，未重开或再次提交。")
        status="checking" if checking and (event in ("guard","unexpected")
                                           or type(error) is _MissingResult and event=="incomplete") else "stopped"
        record(ctx,task,event,"checking" if defer else "locked" if pending else status)
    _stop(ctx,task,error)
    return event,pending


def _conflict(page):
    """同时出现真实选择、登录或其他错误码，不能借下一张单独的断线提示消除它。"""
    return bool(page.has("验证码","扫码","登录账号","同意","购买","支付","取消")
                or any("错误码" in label.text and label.text.replace("：",":")!="错误码:80" for label in page.labels))


def _disconnect(page):
    """只用明确的断线提示启动补读。冲突码或额外确认不能被下一帧覆盖。"""
    hot_update.check(page)
    if _conflict(page):
        return False
    if field.target(page,"disconnect"):
        return True
    if any((label.text.replace("：",":")=="错误码:80" and position.near(label.x,label.y,960,544))
           or ("连接已断开" in label.text and position.near(label.x,label.y,960,516))
           for label in page.labels):
        return None
    return False


def _disconnect_review(frame,page):
    """只补读原窗口的提示框。保留整页的冲突提示，不让同一行的旧弱读盖住本帧清晰原文。"""
    area=vision.text_area((532,296,1390,766))
    local=vision.sections(frame,(area,))
    labels=list(page.labels)
    # 只合并跨取景的相同文字及同一实测字框。两条同名或其他错误码均保留，交原四行判据拒收。
    for item in local.labels:
        matches=[i for i,old in enumerate(page.labels) if item.same_detection(old)]
        if len(matches)==1 and sum(other.same_detection(page.labels[matches[0]]) for other in local.labels)==1:
            index=matches[0]
            if labels[index].confidence<item.confidence:
                labels[index]=item
        else:
            labels.append(item)
    return _disconnect(vision.Page(tuple(labels)))


def _offline(ctx,task,ready,*,retry=False):
    """同帧先读原业务证据。已明确断线仍须由独立只读新帧确认，不拿诊断帧充当原图。"""
    if not desktop.gui.IsWindow(ctx.game.hwnd):
        ready.clear()
        record(ctx,task,"window_lost","stopped")
        return False
    if ctx.focus_pending.is_set() or time.monotonic()>=ctx.end:
        return False
    original=vision.recent(ctx)
    hinted=False
    if original and ctx.frame_epoch==ctx.focus_epoch:
        page=original[1]
        hot_update.check(page)
        hinted=page.has("网络波动","错误码:80","连接已断开")
        if hinted and _conflict(page):
            return False
    # 不走可写控制器的 check、wait 或 frame，避免诊断时请求焦点、触发教学或月卡。
    from modules.recovery import retrying
    game,epoch,phase,sent,run=ctx.game,ctx.focus_epoch,ctx.phase,ctx.delivered,ctx.run_record
    def current():
        ctx._check_stop()
        return (ctx.game is game and ctx.focus_epoch==epoch and not ctx.focus_pending.is_set()
                and ctx.phase==phase and ctx.task_id==task and ctx.run_record is run
                and ctx.delivered==sent and time.monotonic()<ctx.end)
    for number in range(retrying.MAX_RETRIES+1):
        if not current():
            return False
        try:
            frame=ctx.diagnostic_frame()
        except RuntimeError as error:
            if not hinted or not vision.dark_frame(error):
                raise
            # 已有断线线索才等待过场。独立读者没有业务图，不能把原页或下一张图当作本次暗场。
            incidents.signal(ctx,"read",error=error,text_only=True,attempt=number+1)
            found=None
        else:
            if not current():
                return False
            page=vision.scan(frame)
            found=_disconnect(page)
            if found is None or found is False and page.has("网络波动","错误码:80","连接已断开"):
                # 弱读也只在同帧补全，保留原页所有文字，不能用局部图消掉其他询问。
                if not current():
                    return False
                found=_disconnect_review(frame,page)
            hinted=found is None
        if found is not None:
            return found and current()
        incidents.signal(ctx,"disconnected",text_only=True,attempt=number+1,limit=retrying.MAX_RETRIES)
        delay=retrying.retry_delay(number+1)
        if (not retry or delay is None or not current() or not ready.is_set()
                or ctx.claim_attempted or _pending(ctx)):
            return False
        until=time.monotonic()+delay
        if until>=ctx.end:
            return False
        run_trace.event(ctx,"等待重读",{"序号":number+1,"间隔秒":delay,"重试上限":retrying.MAX_RETRIES})
        while (remaining:=until-time.monotonic())>0:
            if not current():
                return False
            ctx.stop.wait(min(.05,remaining))
    return False


def _reconnect(ctx,task,operation):
    """已核实 80，恢复至城市一次。只有未做过领取的同号免费入口可在重新交接后续办。"""
    from modules.combat import combat
    from modules.session.launcher import city_entry
    from modules.session.navigation import menu_return
    from modules.vine.strategy import vine_speed
    state=vars(ctx)
    owner=state.get("_menu_owner")
    session=state.get("energy_session")
    run=ctx.run_record
    ledger=state.get("ledger")
    window=(ctx.game.pid,ctx.game.hwnd,ctx.game.size)
    watch=ctx._watch
    combat.reset_session(ctx)
    vine_speed.reset(ctx)
    record(ctx,task,"offline80","returning")
    ctx.phase="recovery"
    ctx._check_stop()
    ctx._reconnecting=True
    from modules.session.account import corner_identity
    corner_identity.invalidate(ctx)
    try:
        ctx.log("断线 80，只尝试一次恢复。遇到验证或更新将停下")
        city_entry.return_to_city(ctx,dismiss=True)
        ctx._check_stop()
        record(ctx,task,"offline80","city")
        if task not in RESUMABLE:
            raise Incomplete("已恢复至城市，原任务已停止，未重进副本或重放操作")
        if not owner or session is None or session.key!=owner or state.get("_menu_owner")!=owner:
            raise Incomplete("未保留断线前的原账号，未重试领取")
        city_entry.check_permission(ctx)
    finally:
        ctx._reconnecting=False
    menu_return.handoff(ctx)
    city_entry.check_permission(ctx)
    ctx.check()
    if (ctx.task_id!=task or run is not ctx.run_record or state.get("ledger") is not ledger
            or window!=(ctx.game.pid,ctx.game.hwnd,ctx.game.size) or state.get("_menu_owner")!=owner
            or state.get("_watch") is not watch or watch.ctx is not ctx or not watch.armed.is_set()
            or watch.held is None or watch.held.active or ctx.focus_pending.is_set()
            or state.get("cycle_owner") not in (None,owner)
            or state.get("energy_session") is not session or session.key!=owner
            or ctx.claim_attempted or _pending(ctx) or state.get("_menu_denied") or state.get("_menu_preserved")):
        raise Incomplete("重连后原任务、账号或操作状态已变，未再派发")
    ctx.phase=task
    record(ctx,task,"offline80","resuming")
    ctx._check_stop()
    result=_result(ctx,operation())
    # 只有业务交接完成，主菜单与松键尚由外层核验，不在这里宣告整项完成。
    run_trace.event(ctx,"识别恢复",{"检查结果":"原账号免费任务已交回结果，等待收尾"},origin=True)
    return "已恢复 · "+result


class Completion:
    """一趟正式分派的终态。仅在业务拿到结果后登记，不持有截图，也不持有可重发的动作。"""
    def __init__(self,ctx):
        self.ctx=ctx
        self.inspect=None

    def bind(self,summary,inspect):
        if not isinstance(summary,str) or not summary.strip():
            return
        ctx=self.ctx
        state=vars(ctx)
        game,epoch,history=ctx.game,ctx.focus_epoch,ctx.run_record
        def scope():
            return (ctx.task_id,ctx.delivered,ctx.actions,state.get("camera_segments",0),
                    state.get("_menu_owner"),state.get("cycle_owner"),id(state.get("_last_click")),
                    id(state.get("energy_session")),id(state.get("ledger")),id(state.get("journal")))
        token=scope()
        def read(frame):
            if (ctx.game is not game or ctx.focus_epoch!=epoch or ctx.run_record is not history
                    or scope()!=token or not inspect(frame)):
                return None
            return summary
        self.inspect=read


def _read_result(ctx,ready,read_result):
    """任务体已退栈，只读原单的真实终态。不得用步骤名、离开原页或单纯看见菜单推断成功。"""
    from modules.recovery import retrying
    state=vars(ctx)
    if not ready.is_set() or state.get("_account_pages") or getattr(state.get("_last_click"),"requested",False):
        return None
    # 适配器仅可读取一张新图及其闭包已冻结的本轮结果。不能接收 operation 或用旧票重做领取。
    scope=retrying.relocation_scope(ctx)
    found=retrying.relocate(ctx,"任务后继",scope,read_result,receipt_only=True)
    if scope!=retrying.relocation_scope(ctx):
        raise Incomplete("核对结果时原步骤或动作改变，保留本轮记录，未再派发")
    if not found or not ready.is_set():
        return None
    result,frame,epoch=found
    if not isinstance(result,str) or not result.strip():
        return None
    # 到达菜单不能替代未结交易。只有原业务已经结清，才交回真实完成摘要。
    if _pending(ctx):
        return None
    result=_result(ctx,result)
    ctx.check()
    if (ctx.focus_epoch!=epoch or ctx.focus_pending.is_set()
            or scope!=retrying.relocation_scope(ctx) or not ready.is_set()
            or frame is not ctx._frame and frame is not state.get("hotel_last_frame")):
        return None
    run_trace.event(ctx,"识别恢复",{"检查结果":"原任务后继已核实，交回原收尾"},origin=True)
    return result


def protect(ctx, task, ready, allow, operation, *, read_result=None):
    """保护一次业务派发。可选 read_result(frame) 只核本次真实终态并返回原任务摘要，证据不足返回 None。
    未结清的原单交业务回读。普通漏读与未知异常都先留证，绝不据异常文字重放整个函数。
    """
    try:
        ctx._check_stop()
        ctx.phase=task
        return _result(ctx,operation())
    except Exception as error:
        if isinstance(read_result,Completion):
            read_result=read_result.inspect if read_result.ctx is ctx else None
        reader=read_result if callable(read_result) and read_result is not operation else None
        missing=type(error) is _MissingResult and reader is not None
        checking=missing or (not isinstance(error,Incomplete) and (
            reader is not None or ctx.writable and allow and not ctx.claim_attempted))
        state=vars(ctx)
        checking=bool(checking and ctx.task_id==task and not state.get("_reconnecting")
                      and state.get("_round_owner") is None)
        event,pending=report_failure(ctx,task,error,checking=checking,reader=reader is not None)
        eligible=checking and can_observe(ctx,error)
        if eligible and reader is not None:
            try:
                result=_read_result(ctx,ready,reader)
            except Exception as diagnostic:
                report_failure(ctx,task,diagnostic)
                raise
            _stop(ctx,task,error)
            if result is not None and not pending:
                if ctx.writable:
                    record(ctx,task,event,"calibrated")
                return result
        if pending:
            if ctx.writable and eligible and reader is not None:
                record(ctx,task,"unsettled","locked")
                _notice(ctx,"原操作尚未核清，保留本轮记录，不重复提交。")
            raise
        if not eligible or (event not in ("guard","unexpected") and not (missing and event=="incomplete")):
            if checking and ctx.writable:
                record(ctx,task,event,"stopped")
            raise
        if not ctx.writable:
            raise
        # 未知异常没有断线重入资格。用户未启用重连时也不为必定拒绝的恢复再抓一张全屏图。
        if event!="guard" or not allow or ctx.claim_attempted or not ready.is_set():
            record(ctx,task,event,"stopped")
            raise
        try:
            offline=_offline(ctx,task,ready,retry=True)
        except (desktop.Stopped,desktop.Obscured,vision.ResourcePrompt,desktop.FocusChange) as diagnostic:
            report_failure(ctx,task,diagnostic,diagnostic=True)
            raise
        except Exception as diagnostic:
            report_failure(ctx,task,diagnostic,diagnostic=True)
            offline=False
        _stop(ctx,task,error)
        if not offline:
            record(ctx,task,event,"stopped")
            raise
        try:
            watch=state.get("_watch")
            if (not ready.is_set() or ctx.claim_attempted or not watch or watch.ctx is not ctx or not watch.armed.is_set()
                    or not watch.held or watch.held.active or ctx.focus_pending.is_set()
                    or state.get("_menu_denied") or state.get("_menu_preserved") or _pending(ctx)):
                raise Incomplete("断线后原窗口、看护或原单未核清，未继续操作")
            return _reconnect(ctx,task,operation)
        except Exception as recovery_error:
            report_failure(ctx,task,recovery_error)
            record(ctx,task,"offline80","failed")
            raise
