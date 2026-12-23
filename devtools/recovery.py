"""记录失败与停止原因。断线恢复只允许一次，普通页面的两轮原任务纠错由 menu_recovery 单独处理。"""
import json
from dataclasses import dataclass
from datetime import datetime
import time

import desktop
import vision
from devtools import field, state_paths, task_timing, hot_update


# 仅重做未发生领取的日常入口。战斗、进本、材料预算、线路和小游戏不得由恢复逻辑调用。
RESUMABLE = frozenset(("daily", "mail", "chores"))
JOURNAL = state_paths.ROOT/"异常记录.jsonl"
# 只写枚举。任何未识别的报错均映射到通用类别，不保存原始文字、账号、路径或截图。
TASKS = frozenset(("standby_close","standby_open","preflight","daily_plan","energy_read","travel_read","estimate","gear_survey","hero","books","seek","repeat","single","chores",
                   "daily", "mail", "coffee", "fast", "peak", "vine", "field","sequence",
                   "party","hero_preview","book_preview","coffee_preview","peak_preview","vine_preview","revive",
                   "passbook","pass_preview","stages","stage_preview","estate","estate_preview",
                   "gear","gear_map","gear_preview","reward_reach","vine_reward","case_preview","case_run"))
# 运行到哪一步由执行器提供固定代号。异常日志和界面共用这份表，不把上一层入口当成实际停机位置。
# update_restart 仅供解读旧记录。新版遇到此类提示直接停下，不能申请此阶段的输入。
# 长期运行的开关游戏单独记为步骤。此表只翻译日志，不注册独立任务或键鼠权限。
DETAILS={"assist_close":"关闭协助报告","standby_close":"结束本轮游戏","standby_open":"重新打开游戏",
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
         "menu":"打开主菜单","menu_return":"逐层返回主菜单","agenda":"打开待办事项","training":"切换历练","energy_meter":"读取精力",
         "refill_open":"查看精力补充方式","refill_cancel":"关闭精力补充","refill_confirm":"使用稳定剂",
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
         "coffee_claim":"领取本局咖啡奖励","coffee_failure":"退出未达标的营业","coffee_shop_exit":"离开咖啡工坊",
         "coffee_recover":"核对暂停并继续原局",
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
EVENTS = {"entry_lost":"便携启动器异常退出","hotkey":"急停或前台通知不可用","sleep":"检测到休眠或恢复","locked":"桌面锁定或不可用","watchdog":"输入监视中断",
          "manual_check":"更新或验证需本人处理","build_changed":"客户端版本变化","release":"按键释放未确认","unknown":"界面未确认","interference":"检测到人工操作",
          "offline80": "断线 80", "window_lost": "窗口消失", "crash": "确认闪退",
          "f9":"按下 F9","focus_lost":"游戏失焦","cancelled":"主动取消",
          "new_day":"游戏日已变化，未沿用旧任务",
          "guard": "识别或状态异常", "user_stop": "急停或失焦", "unsettled": "本次操作结果未读清",
          "start_fade": "开始文字渐变", "shift": "地标偏移", "mail_gray": "邮件按钮置灰",
          "row_icon": "进度前缀干扰", "glint": "按钮扫光", "uncertain_cost": "精力核账异常",
          "danger": "危险感知红圈", "permission": "权限不匹配", "no_focus": "前台不可用",
          "occluded":"游戏窗口被遮挡","itinerary_uncertain":"行程待刷新"}
RESULTS = {"stopped": "已停止", "returning": "尝试恢复", "city": "已回城市", "resuming": "恢复日常",
           "ok": "已完成", "failed": "恢复中止", "calibrated": "已校准", "locked": "禁止重放"}
# 日志中的代码保持稳定，界面将常见阶段转换成易读的中文，其他代码保留以便排查。
STAGE_NAMES = {**HISTORY_NAMES,**DETAILS,"hero": "手法积累", "hero_fight": "首领战斗", "hero_travel": "英雄历练传送",
               # 与实际任务阶段一一对应，现场用时和异常记录不再把选卡、走到沙漏和战斗设置混在一起。
               "hero_list":"选择手法积累","hero_card":"选择英雄的道路","hero_walk":"走向英雄历练沙漏",
               "settings":"打开设置","back":"返回主菜单","book_exit":"退出历练结算",
               "hero_enter": "进入英雄历练", "hero_open": "开启英雄历练", "battle": "战斗",
               "party":"识别搭档","hero_preview":"手法选阶","book_preview":"材料选阶","revive":"战败复苏",
               "vine_preview":"红藤选关","coffee_preview":"咖啡选关","peak_preview":"峰值检查","vine_tutorial":"首局教学",
               "vine_navigation":"前往红藤","coffee_navigation":"前往咖啡","peak_navigation":"前往峰值",
               # 独立活动的实际菜单、传送和交互分开记时。这里只增加显示名，不增加任何可执行动作。
               "affairs":"万能事务","affairs_back":"退出万能事务","affairs_map_back":"关闭活动地图",
               "coffee_card":"选择咖啡工坊","coffee_travel":"咖啡传送与加载","coffee_walk":"走近咖啡机",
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
    """追加本地异常摘要，文件只增不删。4 MiB 后停止追加，并向用户说明原因。"""
    prefs=vars(ctx).get("preferences")
    if prefs is not None and not prefs.save_events:
        return
    try:
        row = entry(task, ctx.phase, event, result)
        data = (json.dumps(row, ensure_ascii=False)+"\n").encode("utf-8")
        state_paths.append(JOURNAL,data,4*1024**2,durable=False)
    except OSError:
        ctx.log("异常记录暂时无法追加，请检查本机目录或日志容量，原有记录已保留")


def recent():
    """解析最近二十条异常记录，仅返回合法枚举及规范时间。不复制其他字段。"""
    state_paths.prepare(JOURNAL,write=False)
    try:
        size=JOURNAL.stat().st_size
    except FileNotFoundError:
        return []
    if JOURNAL.resolve() != JOURNAL or not JOURNAL.is_file() or size > 4*1024**2:
        raise ValueError("日志路径或容量异常")
    with JOURNAL.open("rb") as src:
        src.seek(max(0,size-16384))
        lines = src.read(16384).splitlines()[-20:]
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


def revive_button(page,*,allow_missing=False):
    """在战败引导页按实测的四个入口和底部唯一文字按钮核对复苏。其他文案一律停下。"""
    page.safe()
    # 收费、道具和二次确认不参与缺字重试。缺少培养入口只表示当前帧还不能证明复苏。
    if page.has("购买","领取","消耗","道具","行程","精力","支付","确认","取消","挑战","再来一次","使用"):
        raise RuntimeError("复苏出现其他选项或费用，未点击")
    labels=(("角色阅历",676),("动机",865),("演绎",1055),("手法",1245))
    if not page.only(("战斗失败",),(855,201,1068,273)) or not all(
            any(t.text==name and abs(t.x-x)<=34 and 702<=t.y<=751 and t.confidence>=.55
                for t in page.labels) for name,x in labels):
        if allow_missing:
            return None
        raise RuntimeError("未确认战斗失败和四个培养入口，没有复苏")
    button=page.only(("复苏",),(912,967,1010,1013))
    # 资源标价可能只出现数字和图标。按钮行只允许一个文字目标，连二次确认也不自动按。
    if not button and allow_missing:
        return None
    if not button or any(t!=button and 350<t.x<1570 and 785<t.y<1035 for t in page.labels):
        raise RuntimeError("复苏有额外条件或费用不明，未点击")
    return button


def revive(ctx):
    """独立确认后执行一次战败复苏。仅观察返回位置，绝不自动选择重试或重播上一轮。"""
    from devtools import duel
    ctx.phase="revive"
    if ctx.claim_attempted:
        raise RuntimeError("已尝试领取，不能自动复苏")
    ctx.check()
    first=None
    epoch=ctx.focus_epoch
    for frame in vision.samples(ctx,attempts=6,notify_after=2,observe_only=True):
        if frame is None or epoch!=ctx.focus_epoch or epoch!=ctx.frame_epoch:
            first=None
            epoch=ctx.focus_epoch
            continue
        second=revive_button(vision.recognized(frame),allow_missing=True)
        if first and first.near(second):
            break
        first=second
    else:
        raise RuntimeError("复苏页连续六帧未核实四个培养入口和免费复苏按钮，未点击")
    vision.unchanged(ctx,frame,second,accept=lambda fresh:second.near(
        revive_button(vision.recognized(fresh),allow_missing=True)))
    ctx.click(second.x,second.y)
    ctx.log("已点击一次复苏，仅观察返回位置")
    deadline=time.monotonic()+22
    for _ in range(35):
        ctx.wait(.14)
        if time.monotonic()>deadline:
            break
        frame=duel.sample(ctx)
        if frame is None:
            continue
        page=vision.scan(frame).safe()
        if page.has("确认","取消","消耗","购买","道具","再来一次","进入历练"):
            raise RuntimeError("复苏后出现选择页，未追加操作")
        if page.has("击败所有敌人","挑战中"):
            return "复苏后回到战斗，未追加输入"
        if page.world() and not page.has("战斗失败","复苏"):
            return "复苏后已回到探索画面，未进本或领取"
    raise RuntimeError("复苏后未核实页面，未重复尝试")


def _permission(ctx):
    """核对本轮是否仍有自动恢复权限。失焦、停止、只读或已开始领取都不能发恢复输入。"""
    if desktop.USER.GetAsyncKeyState(desktop.wc.VK_F9) & 0x8001:
        desktop.latch_stop(ctx,"f9")
    if ctx.stop.is_set():
        raise desktop.Stopped(desktop.STOP_MESSAGES[desktop.stop_event(ctx)])
    if not ctx.writable or ctx.claim_attempted:
        raise RuntimeError("已进入领奖或只读阶段，禁止自动重放")
    if time.monotonic() >= ctx.end:
        raise RuntimeError("任务时限已到，未继续恢复")


# 已确认进城才建立一组，第一击由原登录页核验。后四击以相邻两次实际按下为准，不在松开后另等半秒。
ENTER_CLICKS=5
ENTER_GAP=.500
ENTER_POINT=(960,763)  # 简中 1920×1080 已登录开始页 CLICK TO START 中心，首击和后四击共用。


@dataclass(frozen=True)
class EntryClick:
    """只在一组内为下一击保存原进城任务、前台代次、已发次数和单调时刻。不能跨任务或复用。"""
    task:str
    game:"desktop.Game"
    epoch:int
    sent:int
    index:int
    due:float
    until:float


def entry_active(ctx,*,sending=False):
    """允许在间隔内提前核对窗口和落点，真正按下仍须到时。已发、过期、失焦和其他任务均无效。"""
    mark=vars(ctx).get("_city_series")
    if (not isinstance(mark,EntryClick) or not mark.task or ctx.task_id!="preflight" or ctx.phase!="enter"
            or not vars(ctx).get("_loading") or "_reentry_epoch" in vars(ctx)):
        return False
    now=time.monotonic()
    return bool(mark.game is ctx.game and ctx.focus_epoch==mark.epoch==ctx.frame_epoch
                and not ctx.focus_pending.is_set() and not ctx.stop.is_set() and ctx.writable
                and 2<=mark.index<=ENTER_CLICKS and ctx.delivered==mark.sent+mark.index-1
                and (not sending or now>=mark.due) and now<mark.until and not ctx.claim_attempted
                and not any(vars(ctx).get(k) for k in ("_reconnecting","_payment","_monthly","cost_token")))


def _complete_entry(ctx,task,game,epoch,sent,deadline):
    """首击已实际送达。后四击沿用同一意图，只检查新出现的交互、原窗口和停止信号，不重新寻找标题。"""
    from devtools import feedback,screen_guard
    if not task or ctx.delivered!=sent+1 or ctx.phase!="enter":
        raise RuntimeError("进城首击未核实，未启动后续点击")
    first=ctx.entry_pressed
    # 2 秒的五击组另留一个间隔给系统调度。错过本组不向另一页面密集补发。
    until=min(deadline,first+ENTER_CLICKS*ENTER_GAP)
    for index in range(1,ENTER_CLICKS+1):
        if index>1:
            due=ctx.entry_pressed+ENTER_GAP
            ctx._city_series=EntryClick(task,game,epoch,sent,index,due,until)
            try:
                # 把取图和检查放进半秒间隔内。即使开始文字已淡出或过场全黑，也不要求再次证明开始页。
                ctx.wait(max(0.,due-time.monotonic()-.20))
                if not entry_active(ctx):
                    raise screen_guard.TitleChanged("本组进城窗口或时限已变化")
                frame=ctx._fresh_frame(observe_only=True)
                if vision.exploration(frame) or vision.login_reward_days(frame) is not None or vision.lesson_card(frame):
                    raise screen_guard.TitleChanged("已到城市或出现新的交互")
                # 松键看护只接受最近 120 毫秒的确认，留最后 75 毫秒做定位、面板和前台核对。
                ctx.wait(max(0.,due-time.monotonic()-.075))
                ctx.click(*ENTER_POINT)
            except screen_guard.TitleChanged as exc:
                ctx.check()
                feedback.detail(ctx,"enter_interrupted")
                ctx.log(f"进城点击已发 {ctx.delivered-sent}/{ENTER_CLICKS}，{exc}，不补发")
                return
            finally:
                ctx._city_series=None
        if ctx.delivered!=sent+index:
            raise RuntimeError("进城点击发送次数不符，未重复操作")
        feedback.detail(ctx,"enter_"+str(index),when=ctx.entry_pressed)
        ctx.log(f"进城点击 · {index}/{ENTER_CLICKS}")


def return_to_city(ctx, *, dismiss,progress_seen=False,enter_task=None):
    """等两帧城市。dismiss 只针对已核实的 80 提示，progress_seen 仅保留上帧检查线索，不延长时限。"""
    # 复用战斗加载期的空帧检测。放在函数内导入，避免启动恢复时相互导入。
    from devtools import duel,screen_guard
    _permission(ctx)
    if dismiss:
        # 断线与重新取帧之间可能已弹出更新提示，优先交还玩家，不能点同位置的确认键。
        # 恢复入口已单独诊断过 80。这里仅允许在原窗口补读同一错误码，不重试任何登录或其他弹窗。
        for frame in vision.samples(ctx,observe_only=True):
            if frame is None:
                continue
            page=vision.recognized(frame)
            hot_update.check(page)
            if field.target(page,"disconnect"):
                break
        else:
            raise RuntimeError("多次补读仍未核对到错误码 80，未关闭提示")
        field.step(ctx, "disconnect")
    entered = False
    consecutive = 0
    # 切回原游戏后要重新取得两张城市画面。失焦前的最后一帧不和切回后的第一帧合并。
    city_epoch=ctx.focus_epoch
    startup=vars(ctx).get("task_id")=="preflight" and not dismiss
    if startup and not enter_task:
        raise RuntimeError("没有确认进城动作，未点击标题")
    now=time.monotonic()
    # 只有日常启动可按进度延长，断线 80 恢复保留原有 135 秒与 60 次上限。
    loading=hot_update.Loading(now,ctx.end if startup else min(ctx.end,now+135))
    # 上一帧的线索不作读数。允许连续三次短暂漏字，进入明确的下一阶段时立即作废。
    loading.checking=bool(startup and progress_seen)
    missed_progress=0
    # 资源检查结束到标题可点击之间可能仍在连接。只在进入阶段时更新提示，禁止按旧进度反复报错。
    title_since=None
    notice_at=0.
    # 主桌面与分身共用一组进城点击。首帧需要已登录中文标题或明确的开始按钮。
    title_hits=0
    title_state=None
    title_changes=0
    progress_hint=False  # 同一次资源检查只报告一次底部补读，避免动画连续缺字刷屏。
    # 普通轮询最短 650 毫秒，1200 次覆盖最长 780 秒，实际仍受单调截止时间限制。
    for _ in range(1200 if startup else 60):
        _permission(ctx)
        if not loading.available(time.monotonic()):
            break
        # 首次识别到已登录标题后，立即取第二帧确认，不再固定空等一次轮询。
        if not (startup and not entered and title_hits==1):
            ctx.wait(1.25 if loading.checking else .65)
        # 过场黑帧不点击、不算到达，也不清除已经发送的进入请求。
        # 沿用上面的次数和时间上限。遮挡、失焦、F9 和其他截图异常仍立即向上报告。
        frame = duel.sample(ctx)
        if frame is None:
            # 一旦已经切入黑场加载，绝不再以唤醒为由点击标题。
            title_hits=0
            consecutive = 0
            continue
        page = vision.scan(frame)
        # 首次启动延用原有进度条件。局部补读只看唤醒前的客户区，不借用标题或已发送请求的许可。
        percent=hot_update.check(page,allow_progress=startup and not entered,
                                 frame=None if entered else frame,
                                 checking=loading.checking and title_since is None)
        # 遇到登录或验证必须当场交还。开始页的设置、登出等背景仍在时，不能等到标题超时。
        if (page.has("尚未登录","请先登录","验证身份","登录验证")
                or any(item.text in ("登录","立即登录","重新登录","扫码登录") for item in page.labels)):
            raise vision.ManualNotice("出现更新或身份验证页面，已停止，请本人处理")
        # 识别期间切窗会使本帧失效。只丢弃观察结果，已经发出的进入请求仍然算数。
        ctx.check()
        if city_epoch!=ctx.focus_epoch:
            consecutive=0
            title_hits=0
            city_epoch=ctx.focus_epoch
        if ctx.frame_epoch!=ctx.focus_epoch:
            title_hits=consecutive=0
            continue
        if percent is not None:
            missed_progress=0
            title_hits=0
            title_since=None
            ctx.phase="verify_assets"
            if percent==hot_update.RECHECK:
                if not progress_hint:
                    ctx.log("资源检查标题不完整，已复核底部提示，等下一帧进度")
                    progress_hint=True
                percent=hot_update.READING
            if loading.observe(percent,time.monotonic()):
                ctx.log("正在检查资源完整性，等待读取进度" if percent==hot_update.READING
                        else f"正在检查资源完整性 {percent/100:.2f}%")
            consecutive=0
            continue
        missed_progress+=1
        if missed_progress>=3 or page.at_start() or page.world() or entered:
            loading.checking=False
        if page.has("验证码", "扫码", "登录账号", "账号登录", "输入密码", "同意", "用户协议",
                    "实名认证", "更新", "选择服务器", "重新下载", "安装", "支付", "购买"):
            raise RuntimeError("出现验证、更新或其他需要本人处理的页面，已保留现场")
        if field.target(page, "disconnect"):
            title_hits=0
            if not dismiss or entered:
                raise RuntimeError("再次出现断线通知，本次不再重连")
            consecutive = 0
            continue
        if page.at_start():
            consecutive = 0
            if startup and not entered:
                stamp=time.monotonic()
                if title_since is None:
                    title_since=stamp
                    # 只在本次首次见到标题时增加等待，重复帧不会滑动截止时间。登录验证仍优先退出。
                    loading.until=min(loading.hard,max(loading.until,stamp+hot_update.TITLE_WAIT))
                    notice_at=stamp+30
                    ctx.phase="start_wait"
                    ctx.log("已到开始页，核对已登录标题和菜单")
                elif stamp>=notice_at:
                    # 间隔半分钟更新一次，不在未确认的中心位置触发点击。
                    notice_at=stamp+30
                    ctx.log(f"开始提示尚未出现，已等 {int(stamp-title_since)} 秒")
            from devtools import story_skip
            explicit=not entered and field.target(page,"enter",frame)
            if startup and not entered:
                # 分身内的系统指针可能始终可见。按游戏是否实际显示按钮区分唤醒与入城。
                visible=story_skip.clickable()
                if not explicit and not field.signed_title(page,frame):
                    title_hits=0
                    continue
                current=(ctx.focus_epoch,visible,bool(explicit))
                title_hits=title_hits+1 if title_state==current else 1
                title_state=current
                if title_hits<2 or ctx.frame_epoch!=ctx.focus_epoch:
                    continue
                game,epoch,sent=ctx.game,ctx.focus_epoch,ctx.delivered
                if not explicit:
                    ctx._title_wake=epoch
                ctx._title_cursor=visible
                ctx._title_epoch=epoch
                try:
                    ctx.log(("已登录开始按钮" if explicit else "已登录中文标题")+(" · 指针可见" if visible else " · 指针隐藏"))
                    field.step(ctx,"enter")
                except (screen_guard.TitleChanged,vision.FrameChanged) as change:
                    # 仅在没有按下且同一焦点得到确认时重新读页。允许三次变化，绝不重放已按下的动作。
                    ctx.check()
                    if ctx.delivered!=sent:
                        raise
                    if title_changes>=3:
                        raise RuntimeError("开始页已连续四轮重取并复核，仍未能确认同一标题或按钮，未按下") from change
                    if ctx.focus_epoch!=epoch:
                        # 未发出的候选不能跨焦点。只在首次标题阶段重新建立双帧证据，不让已发送的唤醒重来。
                        title_state=None
                        city_epoch=ctx.focus_epoch
                    title_changes+=1
                    vision.wait_retry(ctx,title_changes)
                    title_hits=0
                    ctx.phase="start_wait"
                    ctx.log("标题页还在变化，未按下，重新核实开始按钮")
                    continue
                finally:
                    vars(ctx).pop("_title_wake",None)
                    vars(ctx).pop("_title_cursor",None)
                    vars(ctx).pop("_title_epoch",None)
                # 锁定这一组，不因标题重现或过场漏读另起一组。断线恢复、核实画面和单开游戏不能调用。
                entered=True
                wake_at=ctx.entry_pressed
                _complete_entry(ctx,enter_task,game,epoch,sent,loading.hard)
                title_hits=0
                ctx.phase="enter_wait"
                loading.until=min(loading.hard,wake_at+hot_update.NORMAL)
                ctx.log(f"进城已发送 {ctx.delivered-sent}/{ENTER_CLICKS} 次，等待城市画面")
                task_timing.mark("enter_city")
                continue
            elif explicit:
                # 恢复断线时仅允许明确的英文按钮。未按下的漏读与首次启动共用三轮重取上限。
                sent=ctx.delivered
                ctx._reentry_epoch=ctx.focus_epoch
                try:
                    field.step(ctx,"enter")
                except (screen_guard.TitleChanged,vision.FrameChanged) as change:
                    ctx.check()
                    if ctx.delivered!=sent:
                        raise
                    if title_changes>=3:
                        raise RuntimeError("断线恢复后连续四轮未确认开始按钮，未按下") from change
                    title_changes+=1
                    vision.wait_retry(ctx,title_changes)
                    ctx.log("断线恢复后开始按钮还在变化，核实新画面")
                    continue
                finally:
                    vars(ctx).pop("_reentry_epoch",None)
                entered = True
                # 断线恢复只有一次明确的重新进入请求，绝不建立进城连点组。
                task_timing.mark("enter_city")
            continue
        title_hits=0
        page.safe()
        if page.has("取消", "确认", "领取奖励", "击败所有敌人", "历练成功"):
            raise RuntimeError("恢复后出现未完成交互，已停止")
        consecutive = consecutive+1 if page.world() else 0
        if consecutive == 2:
            return
    if startup and not entered and title_since is not None:
        raise RuntimeError("游戏停在开始页，没有确认开始提示，未点击进入")
    raise RuntimeError("恢复超时，未连续核实城市画面")


def _pending(ctx):
    """区分本轮仍待核实的记录与过去已经确认的动作。读取失败或无法确认时保守保留原标记。"""
    if not ctx.claim_attempted:
        return False
    history=vars(ctx).get("run_record")
    if history is None or getattr(history,"pending",None) is None:
        return True
    # 月卡和无独立票据的地产普通收益另有标志。此处不取消任何登记，也不赋予补按权限。
    return bool(history.pending or vars(ctx).get("_monthly") or vars(ctx).get("_payment")
                or ctx.phase in ("estate_claim","monthly_claim","monthly_close"))


def protect(ctx, task, ready, allow, operation):
    """执行一次前台任务，异常时先记录再决定是否回城。只有未领取的免费日常能重跑一次。"""
    ctx.phase = task
    try:
        return operation()
    except desktop.Stopped:
        if ctx.writable:
            record(ctx, task, desktop.stop_event(ctx), "stopped")
        raise
    except vision.ResourcePrompt as exc:
        # 即使更新或账号提示随后触发窗口关闭，也不能把它降级为普通断线或闪退。
        if ctx.writable:
            reason="manual_check" if isinstance(exc,vision.ManualNotice) else "unknown"
            record(ctx,task,reason,"locked" if _pending(ctx) else "stopped")
        raise
    except desktop.Obscured:
        # 不重抓被其他窗口遮挡的区域。即使用户允许故障恢复，也不能抢回焦点或重放操作。
        if ctx.writable:
            record(ctx,task,"occluded","locked" if _pending(ctx) else "stopped")
        raise
    except (RuntimeError, ValueError, OSError, desktop.pywintypes.error):
        if not ctx.writable:
            raise
        if ctx.stop.is_set():
            record(ctx, task, desktop.stop_event(ctx), "stopped")
            raise
        gone = not desktop.gui.IsWindow(ctx.game.hwnd)
        event = "window_lost" if gone else "guard"
        if not gone:
            # 只读确认错误码，不能靠异常文字猜故障类型，失焦或超时则放弃检查。
            try:
                # 真实控制器用隔离的只读路径，旧只读观察器仅提供 frame 接口。
                frame = ctx.diagnostic_frame() if isinstance(ctx,desktop.Controller) else ctx.frame()
                # 业务错误和诊断帧之间可能出现游戏更新。优先显示当前拦截原因，不进入断线分支。
                page=vision.scan(frame)
                hot_update.check(page)
                if field.target(page,"disconnect"):
                    event = "offline80"
            except vision.ResourcePrompt as exc:
                # 已有未结清领取仍优先按原错误留存。附加的更新提示只记类别，不解除领取锁。
                manual=isinstance(exc,vision.ManualNotice)
                if not ctx.claim_attempted:
                    record(ctx,task,"manual_check" if manual else "unknown","stopped")
                    raise
                event="manual_check" if manual else "guard"
            except (RuntimeError, ValueError, OSError, desktop.pywintypes.error):
                event = "guard"
        if ctx.claim_attempted:
            if not _pending(ctx):
                # 曾经发起过领取仍然禁止整段重放。已经结清的动作不把后续普通识别故障冒充成新欠账。
                record(ctx,task,event,"stopped")
                ctx.log("本轮已有操作，未重放任务。")
                raise
            # 仍记录可见的断线原因，但只读诊断不能转为关闭弹窗或恢复游戏。
            code={"reconcile":"uncertain_cost","vine_balance":"itinerary_uncertain",
                  "coffee_start":"itinerary_uncertain","coffee_claim":"itinerary_uncertain","coffee_balance":"itinerary_uncertain"}.get(ctx.phase,"unsettled")
            record(ctx, task, code, "locked")
            if event != "guard":
                record(ctx, task, event, "locked")
            if vars(ctx).get("coffee_ticket") is not None and not vars(ctx).get("_coffee_delivered"):
                ctx.log("本局已开始，未确认领奖，不自动重开。行程以下次刷新为准。")
            elif vars(ctx).get("_coffee_delivered") and vars(ctx).get("coffee_ticket") is None:
                ctx.log("本局行程已核账，未重开或重复领取")
            else:
                ctx.log("本轮结果未读清，未重复操作。余额以下次刷新为准。")
            raise
        # 游戏退出就结束本次任务。即使同名进程自动重开，也不能把它当作原来的窗口。
        if gone:
            ready.clear()
            record(ctx,task,event,"stopped")
            raise RuntimeError("游戏已退出，请手动重开并核对上次操作结果") from None
        if not allow or event!="offline80":
            record(ctx, task, event, "stopped")
            raise
        # 断线后可能重新选择账号，旧窗口的操作模式不能沿用到重新登录的游戏。
        from devtools import combat
        combat.reset_session(ctx)
        # 重新进入游戏时局内动画设置也可能恢复默认值，下一次进入红藤牌桌重新核实。
        from engine import vine_speed
        vine_speed.reset(ctx)
        record(ctx, task, event, "returning")
        ctx.phase = "recovery"
        ctx.log(EVENTS[event] + "，只尝试一次恢复。遇到验证或更新将停下")
        # 只允许关闭已确认的断线框并进入原游戏，账号尚不明时不处理月卡和教学。
        ctx._reconnecting=True
        try:
            try:
                return_to_city(ctx,dismiss=True)
            except Exception as exc:
                record(ctx,task,event,"failed")
                # 分开记录原断线和后来的人工处理提示。临按拦截会先由输入层锁存停机原因。
                if isinstance(exc,vision.ManualNotice) or desktop.stop_event(ctx)=="manual_check":
                    record(ctx,task,"manual_check","stopped")
                raise
            record(ctx,task,event,"city")
            if task not in RESUMABLE:
                raise RuntimeError("已恢复至城市，原任务已停止，未重进副本或重放操作") from None
            session=vars(ctx).get("energy_session")
            if session is None or not session.same_after_reconnect(ctx):
                record(ctx,task,event,"stopped")
                raise RuntimeError("已回到城市，未核实断线前后为同一自动账号，未重试领取") from None
            _permission(ctx)
        finally:
            ctx._reconnecting=False
        ctx.phase = task
        ctx.log("已回到城市并确认同一账号，重新核对未领取的日常任务")
        record(ctx, task, event, "resuming")
        try:
            result = operation()
        except Exception as exc:
            record(ctx, task, event, "locked" if ctx.claim_attempted else "failed")
            if isinstance(exc,vision.ManualNotice) or desktop.stop_event(ctx)=="manual_check":
                record(ctx,task,"manual_check","locked" if ctx.claim_attempted else "stopped")
            raise
        record(ctx, task, event, "ok")
        return "已恢复 · " + result
