"""任务内的一次当日月卡领取。只认国服已生效的领取卡，不进商城、不购买、不借用旧账号。"""
from dataclasses import dataclass
import os
import time

import numpy as np

import vision
from devtools import energy,receipts,state_paths


# 用户确认过任务后才在启动或导航中处理。只读、选关、试算、红藤教学和已有战局的接手均不包含在内。
# energy_read 是用户主动发起的更新，会实际打开待办。preflight 仅供今日计划启动使用。
STARTS=frozenset(("preflight","daily_plan","energy_read","sequence","chores","daily","mail",
                  "estate","stages","passbook","hero","books","gear","repeat","case_run","coffee","fast","peak","vine"))
# 1920×1080 实机底部“点击领取”的文字中心，禁止改点卡面、背景或通用确认。
CLAIM=(960,850)
# 实机回执底部提示和原来的“点击领取”重合。只点其左侧 210 像素处已核实的空白背景。
BLANK=(750,850)
NOTICE="遇到已生效月卡时只领当日奖励，不购买、不续费。"


# 独立保存一个本机布尔值，不把新版字段写入旧版严格校验的安全设置或任何账号账本。
# JSON Lines 每条至多 6 字节。64 KiB 可记一万余次修改，容量到顶时保持原件并提示玩家。
PREFERENCE=state_paths.preference_path(state_paths.MONTHLY_PREF)
PREFERENCE_LIMIT=64*1024


def preference():
    """返回玩家保存的月卡选择。仅文件从未建立时默认开启，格式、链接、权限异常均拒绝代领。"""
    state_paths.prepare(PREFERENCE,write=False)
    try:
        before=PREFERENCE.stat()
    except FileNotFoundError:
        return True
    # 只认本程序追加的完整布尔行。不能把截断、替换或无法访问的偏好解释为允许领取。
    with PREFERENCE.open("rb") as stream:
        if not os.path.samestat(before,os.fstat(stream.fileno())):
            raise OSError("月卡偏好文件已变化")
        data=stream.read(PREFERENCE_LIMIT+1)
    if (not data or len(data)>PREFERENCE_LIMIT or not data.endswith(b"\n")
            or any(line not in (b"true",b"false") for line in data[:-1].split(b"\n"))):
        raise ValueError("月卡偏好记录异常，未开启自动领取")
    return data.endswith(b"true\n")


def save_preference(value):
    """只在玩家切换开关时持有互斥锁，追加并回读实际生效值。不会启动任务、修改收据或申请消费。"""
    import desktop
    if type(value) is not bool:
        raise ValueError("月卡偏好只能为开或关")
    with desktop.exclusive():
        if preference()!=value:
            state_paths.append(PREFERENCE,b"true\n" if value else b"false\n",PREFERENCE_LIMIT)
        if preference()!=value:
            raise RuntimeError("月卡偏好保存后核对失败")
    return value


@dataclass
class Pickup:
    """一张卡的短期凭据。天数仅在内存中比对，窗口、前台代次或任务变化后不能沿用。"""
    game:object
    epoch:int
    days:int
    ticket:receipts.Ticket|None=None
    close:tuple|None=None
    closed:bool=False


def enabled(task,settings,plan=None):
    """根据任务、当前设置和所选步骤判断是否允许领取当日月卡。预览、红藤教学和已有战局均不领取。"""
    if (task not in STARTS or settings.auto_monthly is not True or settings.resume
            or settings.tutorial_clues):
        return False
    if task=="sequence":
        from devtools import sequence
        # 旧队列或未知步骤不能借其中一个有效任务取得月卡领取许可。
        return bool(plan and sequence.ordered(plan,allow_single=True) and all(key in STARTS for key in plan))
    return True


def _intact(ctx,state):
    """检查卡片、游戏进程和连续前台区间的归属。读取或按下时均不得跨越一次失焦。"""
    return (isinstance(state,Pickup) and vars(ctx).get("_monthly") is state
            and ctx.game is state.game and ctx.focus_epoch==state.epoch
            and not ctx.focus_pending.is_set() and vars(ctx).get("auto_monthly") is True
            and vars(ctx).get("task_id") in STARTS and ctx.writable and ctx._watch is not None
            and ctx._watch.armed.is_set() and not vars(ctx).get("_payment")
            and not vars(ctx).get("_brewing") and not vars(ctx).get("cost_token"))


def _corners(frame):
    """只查月卡两侧白色花饰。实机亮度超过 204 的占比约 54%、48%，留出动画余量。"""
    return all(np.count_nonzero(frame[345:418,x:x+91].min(axis=2)>204)>=2300 for x in (590,1237))


def _start_page(frame,days):
    """复核花章、天数和唯一领取文字。空值允许补读原位缺字，假值表明页面冲突，不能再试。"""
    if not _corners(frame) or not vision.login_emblem(frame[282:330,814:862]):
        return None
    observed=vision.login_reward_days(frame)
    if observed is None:
        return None
    if observed!=days:
        return False
    page=vision.scan(frame).safe()
    # 实机只有顶部天数、下方一个领取提示和角落装饰。正文出现报价或其他选择就不操作。
    if page.blocking_notice() or page.has("续费","订购","前往","开通","消耗","购买","支付",
                "充值","取消","确定","确认","兑换","领取奖励","选择奖励","点击空白","¥","￥"):
        return False
    candidates=[t for t in page.labels if "领取" in t.text]
    if len(candidates)>1 or any(t.text!="点击领取" for t in candidates):
        return False
    return True if page.only(("点击领取",),(915,831,1005,870)) else None


def prize_days(frame):
    """核实领后独有的奖励图标、件数和关闭提示，返回本张月卡天数。只识别，不给输入许可。"""
    if (not isinstance(frame,np.ndarray) or frame.shape!=(1080,1920,3)
            or not vision.login_emblem(frame[282:330,814:862]) or _corners(frame)):
        return None
    # 领前两侧白线各有至少 14 个采样点。领后实测均为 0，留三点给偶发闪光。
    if any(np.count_nonzero(frame[532,x:x+380:20].min(axis=1)>170)>3 for x in (150,1420)):
        return None
    # 国服 1080p 月卡回执中央为单个金银色奖励，黑底白字 90。七帧实测金色不少于 2678 点、
    # 银色 712 点、数字白点 185、暗底 2950 以上。只接受同一图标布局，不从庆祝动效推断发奖。
    icon=frame[452:575,898:1024]
    b,g,r=icon.astype(np.int16).transpose(2,0,1)
    number=frame[575:600,896:1026]
    if (np.count_nonzero((r>162)&(g>107)&(r-b>65)&(r>g+12))<1800
            or np.count_nonzero(icon.min(axis=2)>210)<450
            or not 100<=np.count_nonzero(number.min(axis=2)>183)<=320
            or np.count_nonzero(number.max(axis=2)<76)<2300
            or frame[830:866,720:780].std()>15):
        return None
    # 关闭提示须保留两边留白，过窄会把“空白”识别为“空自”。实机数字框置信度约 0.666。
    title,amount,tip=vision.words_at(frame,(875,277,1116,337),(941,573,983,599),(850,826,1071,875))
    if amount[0]!="90" or amount[1]<.63 or tip[0]!="点击空白区域关闭" or tip[1]<.72:
        return None
    return vision.login_title_days(frame,title)


def _receipt(frame,days):
    """仅在同一天数、同一件奖励和唯一关闭提示成立时，允许点击左侧空白一次。"""
    if type(days) is not int or days<=0 or prize_days(frame)!=days:
        return None
    page=vision.recognized(frame).safe()
    if (page.blocking_notice() or page.has("领取","已获得","选择奖励","再来一次","是否","续费","前往",
            "放弃","删除","确认","取消","消耗","开通","兑换","订购","¥","￥")
            or not page.only(("点击空白区域关闭",),(933,830,987,872))
            or sum("关闭" in t.text for t in page.labels)!=1
            or sum(t.text=="90" and abs(t.x-962)<18 and abs(t.y-586)<14 and t.confidence>=.60
                   for t in page.labels)!=1):
        return None
    return BLANK


def target(ctx,frame):
    """为当前阶段给出唯一允许的落点。移动前与按下前都重读，不借用一般教学或领取权限。"""
    state=vars(ctx).get("_monthly")
    if not _intact(ctx,state):
        return None
    if ctx.phase=="monthly_claim" and state.ticket is None and not ctx.claim_attempted:
        if _corners(frame) and vision.login_reward_days(frame)==state.days:
            return CLAIM
    if (ctx.phase=="monthly_close" and state.ticket and state.ticket.name=="monthly"
            and state.close==BLANK and not state.closed and ctx.claim_attempted):
        # 光标移到背景后还要以独立画面重读标题、奖励数值与关闭提示。
        return _receipt(frame,state.days)
    return None


def commit(ctx,point):
    """由输入看护在唯一左键按下前调用。登记免费待核凭据，若之后中断则不自动补发。"""
    state=vars(ctx).get("_monthly")
    if not _intact(ctx,state):
        raise vision.ResourcePrompt("月卡领取窗口已变化，未继续")
    if (ctx.phase=="monthly_claim" and point==CLAIM and state.ticket is None
            and not ctx.claim_attempted and isinstance(ctx.ledger,receipts.Ledger)):
        state.ticket=receipts.begin(ctx,"monthly")
        ctx.claim_attempted=True
        return
    if (ctx.phase=="monthly_close" and state.ticket and state.ticket.name=="monthly"
            and state.close==point==BLANK and ctx.claim_attempted and not state.closed
            and state.ticket in ctx.ledger.pending()):
        state.closed=True
        return
    raise vision.ResourcePrompt("月卡领取状态有变化，未重复操作")


def _returned(frame,page):
    """取得明确的返回位置。城市可先用局部特征判断，最后一帧仍要查整页遮挡和异常。"""
    if page is not None and (page.blocking_notice() or page.has("点击领取","剩余天数","已获得","点击空白",
            "取消","确认","续费","购买","选择奖励","重新挑战","放弃奖励","进入历练","挑战失败","暂停中")):
        return None
    if vision.exploration(frame) or page is not None and page.world():
        return "城市"
    if page is not None:
        if page.main_menu():
            return "主菜单"
        if page.daily():
            return "城中漫游"
        if energy.agenda_title(page)=="历练" and energy.training_header(frame):
            return "历练"
    return None


def _result(ctx,state):
    """在有限时长内先核实奖励回执，再核实两次相同的返回位置。中断时保留原待核记录。"""
    # 预留淡出和网络返回，不用长睡眠。每次读帧仍受原控制器的前台、F9 及总时限限制。
    start=time.monotonic()
    last_scan=-1.
    previous=None
    for _ in range(110):
        ctx.wait(.095)
        elapsed=time.monotonic()-start
        if elapsed>16 or not _intact(ctx,state):
            break
        try:
            frame=ctx._fresh_frame()
        except RuntimeError as exc:
            if not vision.dark_frame(exc):
                raise
            previous=None
            continue
        # 发光中的原卡片、尚未消退的花框和瞬间暗场都不允许再次输入。
        if _corners(frame) and vision.login_emblem(frame[282:330,814:862]):
            previous=None
            continue
        # 月卡回执保留天数，并没有普通掉落的“已获得”。先看极小区域，仅完全命中后查整页。
        # 关闭前无论是否提前看到城市都不能结清，也不允许重复按领取。按下后不再次关闭。
        if not state.closed:
            if elapsed>=.35 and _receipt(frame,state.days)==BLANK:
                ctx.check()
                ctx.log("月卡回执 · 已核实当天奖励，关闭本次提示")
                state.close=BLANK
                ctx.phase="monthly_close"
                ctx.click(*BLANK)
                ctx.phase="monthly_wait"
            continue
        if vision.login_emblem(frame[282:330,814:862]) and prize_days(frame):
            continue
        # 普通回城直接读右侧快捷键。仅在转场或菜单时按间隔核对整页，避免每帧读全文。
        world=vision.exploration(frame)
        page=None
        if (not world and elapsed-last_scan>=1.1) or (world and previous=="城市"):
            page=vision.scan(frame).safe()
            last_scan=elapsed
            if page.blocking_notice() or page.has("续费","支付","购买","选择奖励","请确认","是否","取消"):
                raise vision.ResourcePrompt("月卡回执出现其他选择，待核对，未继续")
        if elapsed<.55 or (not world and page is None):
            continue
        try:
            current=_returned(frame,page)
        except vision.TimedOverlay:
            previous=None
            continue
        if current and previous==current and page is not None:
            ctx.check()
            if _intact(ctx,state) and state.ticket and state.ticket in ctx.ledger.pending():
                receipts.finish(ctx,state.ticket)
                ctx.claim_attempted=False
                # 回执已结清，随后核号失败只停止原任务，不撤销领取事实，也不给第二次点击资格。
                from devtools import energy_clock
                import desktop
                import sqlite3
                ctx.log("月卡领取完成 · 已返回"+current+"，正在重新核对账号")
                try:
                    matched=energy_clock.verify_monthly_return(ctx)
                except (OSError,ValueError,sqlite3.Error,desktop.pywintypes.error):
                    matched=False
                ctx.check()
                if not matched or not _intact(ctx,state):
                    raise vision.ResourcePrompt("月卡已领取，返回后账号未核实，已停止后续任务")
                ctx.log("月卡领后账号核对通过，继续原任务")
                return
        previous=current
    raise vision.ResourcePrompt("月卡领取结果待核对，未重复点击")


def collect(ctx,days):
    """处理本次任务实际遇到的免费月卡。成功时控制器持有最新画面，异常退出也不能重放。"""
    if (type(days) is not int or not 1<=days<=999 or vars(ctx).get("auto_monthly") is not True
            or vars(ctx).get("task_id") not in STARTS or not ctx.writable or not ctx._watch
            or ctx._committing or ctx._watch.held.active or ctx.claim_attempted
            or getattr(ctx.stop,"monthly_attempted",False) or vars(ctx).get("_monthly")
            or vars(ctx).get("_payment") or vars(ctx).get("cost_token") or vars(ctx).get("_brewing")
            or ctx.phase=="lesson_card"):
        raise vision.ResourcePrompt("月卡领取页未满足自动领取条件，未操作")
    # 任务确认后，其他助手窗口可能已关闭代领。落点前再次核对偏好，只可收紧本轮许可。
    try:
        allowed=preference()
    except (OSError,ValueError) as exc:
        raise vision.ResourcePrompt("月卡偏好无法核实，未代领") from exc
    if not allowed:
        raise vision.ResourcePrompt("月卡自动领取未启用，未代领")
    state=Pickup(ctx.game,ctx.focus_epoch,days)
    previous=ctx.phase
    prior_ledger=vars(ctx).get("ledger")
    ctx.ledger=prior_ledger or receipts.Ledger()
    ctx._monthly=state
    try:
        # 月卡页不显示账号，遇到两份不同的数据根不能跳过另一份未核收据。
        state_paths.confirm_source()
        ctx.ledger.require_clear(("monthly",))
        from devtools import energy_clock
        if not energy_clock.monthly_matches(ctx):
            raise vision.ResourcePrompt("月卡页未核实本次绑定的账号，未领取")
        ctx.phase="monthly_claim"
        ctx.log("检测到月卡 · 核对当日免费领取页")
        # 原帧与新帧必须相隔一次动画刷新。取消、切窗或已经由本人处理时不再点旧位置。
        ctx.wait(.09)
        for number in range(vision.MAX_RETRIES+1):
            if number:
                vision.wait_retry(ctx,number)
            try:
                frame=ctx._fresh_frame()
            except RuntimeError as error:
                if not vision.dark_frame(error):
                    raise
                continue
            if not _intact(ctx,state):
                raise vision.ResourcePrompt("月卡领取页变化，未操作")
            # 动效可能遮住局部字形。缺字只等原位重读，天数冲突或出现其他控件时直接退出。
            ready=_start_page(frame,days)
            if ready is None:
                continue
            if not ready:
                raise vision.ResourcePrompt("月卡领取页变化，未操作")
            break
        else:
            raise vision.ResourcePrompt("月卡领取页变化，未操作")
        ctx.check()
        # 启动检查和正式任务会接力使用同一停止事件。第二个控制器不得再接管同一轮的月卡。
        ctx.stop.monthly_day=energy_clock.day(int(time.time()))
        ctx.stop.monthly_attempted=True
        ctx.click(*CLAIM)
        if not state.ticket:
            raise RuntimeError("未登记月卡领取，已停止")
        ctx.phase="monthly_wait"
        _result(ctx,state)
        ctx.phase=previous
        return True
    finally:
        # 不让免费领取留下消费权限，也不把旧帧交还上一阶段。失败时保留具体阶段供核对。
        ctx.ledger=prior_ledger
        ctx._monthly=None
