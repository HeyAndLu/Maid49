"""任务内的一次当日月卡领取。只认国服已生效的领取卡，不进商城、不购买、不借用旧账号。"""
from modules.daily_rewards.click_result import ClaimScope, checking, claim_click, missed, observed_step, retry_claim
from modules.recovery import clicks, incidents, retrying
from dataclasses import dataclass
from datetime import date
import os
import time
import threading
import weakref

import cv2
import numpy as np

from modules.control.vision import position, vision
from modules.daily_rewards import locate
from modules.management.energy import energy
from modules.management.resources import receipts
from modules.management.resources import state_paths


# 用户确认过任务后才在启动或导航中处理。只读、选关、试算、红藤教学和已有战局的接手均不包含在内。
# energy_read 是用户主动发起的更新，会实际打开待办。preflight 仍要按原任务授权。
STARTS=frozenset(("preflight","daily_plan","energy_read","sequence","chores","daily","mail",
                  "estate","stages","passbook","hero","books","gear","repeat","case_run","coffee","fast","peak","vine"))
# 1920×1080 实机底部“点击领取”的文字中心，禁止改点卡面、背景或通用确认。
CLAIM=(960,850)
CLAIM_AREA=(899,826,1021,873)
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
    from modules.control import desktop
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
    claim:tuple|None=None
    day:date|None=None
    scope:ClaimScope|None=None
    review:object=None


def enabled(task,settings,plan=None):
    """根据任务、当前设置和所选步骤判断是否允许领取当日月卡。预览、红藤教学和已有战局均不领取。"""
    if (task not in STARTS or settings.auto_monthly is not True or settings.resume
            or settings.tutorial_clues):
        return False
    if task=="sequence":
        from modules.management.daily_plan import sequence
        # 旧队列或未知步骤不能借其中一个有效任务取得月卡领取许可。
        return bool(plan and sequence.ordered(plan,allow_single=True) and all(key in STARTS for key in plan))
    return True


def _intact(ctx,state,*,returned=False):
    """检查卡片、游戏进程和连续前台区间的归属。读取或按下时均不得跨越一次失焦。"""
    # 领后已撤销原点击权限，此时只核对已结清的本次凭据与窗口连续性。
    return (isinstance(state,Pickup) and vars(ctx).get("_monthly") is (None if returned else state)
            and (not returned or (state.closed and state.ticket and not ctx.claim_attempted
                                  and getattr(ctx.stop,"monthly_attempted",False)))
            and ctx.game is state.game and ctx.focus_epoch==state.epoch
            and not ctx.focus_pending.is_set() and vars(ctx).get("auto_monthly") is True
            and vars(ctx).get("task_id") in STARTS and ctx.writable and ctx._watch is not None
            and ctx._watch.armed.is_set() and not vars(ctx).get("_payment")
            and not vars(ctx).get("_brewing") and not vars(ctx).get("cost_token"))


def _corners(frame,offset):
    """先随花章取两侧花饰，缺项时在同帧寻找共同平移的唯一一对。歧义不能证明领前或领后。"""
    if offset is None:
        return False
    for x in (590,1237):
        patch=locate.tile(frame,(x,345,x+91,418),*offset)
        if patch is None or np.count_nonzero(patch.min(axis=2)>204)<2300:
            break
    else:
        return True
    # 两侧同高，相距 647。积分图一次给出所有完整 91×73 窗口，首末窗口含 ±150 四角。
    pairs=None
    for x in (590,1237):
        l,t,r,b=position.expand((x,345,x+91,418))
        white=np.uint8(frame[t:b,l:r].min(axis=2)>204)
        total=cv2.integral(white)
        count=total[73:,91:]-total[:-73,91:]-total[73:,:-91]+total[:-73,:-91]
        pairs=(count>=2300) if pairs is None else pairs & (count>=2300)
        if not pairs.any():
            return False
    return True if cv2.connectedComponents(np.uint8(pairs))[0]==2 else None


_latest=threading.local()


def _flower(frame):
    """回执分支共用同一只读帧的花章与花饰。换帧后重新定位，不缓存领取许可。"""
    if not isinstance(frame,np.ndarray):
        return None,False
    last=getattr(_latest,"flower",None)
    if last and last[0]() is frame and not frame.flags.writeable:
        return last[1]
    offset=vision.login_offset(frame)
    result=offset,_corners(frame,offset)
    if not frame.flags.writeable:
        _latest.flower=weakref.ref(frame),result
    return result


def _rebind_result(ctx,state,frame,*,returned=False):
    """已提交后的纯平移只延续原票，作废旧点。必须先在新位置取得本次原窗新帧。"""
    if (not state.scope or state.scope.controller is not ctx or state.scope.stop is not ctx.stop
            or state.scope.watch is not ctx._watch or state.scope.ticket is not state.ticket):
        return False
    if ctx.game is state.game and ctx.focus_epoch==state.epoch:
        return _intact(ctx,state,returned=returned)
    if (returned and state.closed and state.ticket and vars(ctx).get("_monthly") is None
            and ctx.same_read_scope(state.game,state.epoch)
            and (frame is None or frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch)):
        # 领后切回菜单时看护可能刚作废旧图。这里只取原窗新帧，账号仍交原流程重新核实。
        for frame in retrying.samples(ctx,observe_only=True,deadline=ctx.end):
            if not ctx.same_read_scope(state.game,state.epoch):
                return False
            if frame is not None and frame is ctx._frame and ctx.frame_epoch==ctx.focus_epoch:
                break
            incidents.signal(ctx,"read",frame=frame)
    if (not state.ticket or not getattr(ctx.stop,"monthly_attempted",False)
            or frame is None or frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch
            or not ctx.same_window_after_shift(state.game,state.epoch)):
        return False
    state.game,state.epoch=ctx.game,ctx.focus_epoch
    state.claim=state.close=None
    return _intact(ctx,state,returned=returned)


def _start_page(frame,days,*,bound=None):
    """核实花章与天数后返回领取实际点。空值允许补读，假值是冲突。"""
    if not _flower(frame)[1]:
        return None
    observed=vision.login_reward_days(frame)
    if observed is None:
        return None
    if observed!=days:
        return False
    page=vision.recognized(frame).safe()
    # 实机只有顶部天数、下方一个领取提示和角落装饰。正文出现报价或其他选择就不操作。
    if page.blocking_notice() or page.has("续费","订购","前往","开通","消耗","购买","支付",
                "充值","取消","确定","确认","兑换","领取奖励","选择奖励","已获得","点击空白","¥","￥"):
        return False
    candidates=[t for t in page.labels if "领取" in t.text]
    if len(candidates)>1 or any(t.text!="点击领取" for t in candidates):
        return False
    button=locate.one(page,frame,("点击领取",),CLAIM_AREA)
    if not button or not button.bounds or not locate.covers(button,(button.x,button.y)):
        return None
    if candidates and not button.same_detection(candidates[0]):
        return None
    if bound is not None:
        return bound if locate.covers(button,bound) else None
    return button.x,button.y


PRIZE_AMOUNT=(941,573,983,599)
PRIZE_TIP=(850,826,1071,875)


def _prize(frame):
    """领后标题随花章定位，单件图案随实际数字定位，空白点跟随实测关闭提示。"""
    offset,corners=_flower(frame)
    if offset is None or corners is not False:
        return None
    # 与领前共用横线候选带。花章扫光可能移动，任一行仍有领前的双侧亮线就不能认作回执。
    dx,dy=offset
    lines=[]
    for x in (150,1420):
        band=frame[532-position.RADIUS:533+position.RADIUS,x+dx:min(x+dx+380,1920):20]
        brightness=np.count_nonzero(band.min(axis=2)>170,axis=1)
        if band.shape[1]<14 or brightness[position.RADIUS+dy]>3:
            return None
        lines.append(brightness>=14)
    if np.any(lines[0]&lines[1]):
        return None
    title_box=position.shift((875,277,1116,337),*offset)
    if title_box is None:
        return None
    title,=vision.words_at(frame,title_box)
    days=vision.login_title_days(frame,title,offset=offset)
    if days is None:
        return None
    # 先定位单件区域内的完整数字，不能用预计数量筛选掉另一份数值。
    value=vision.local_value(frame,(PRIZE_AMOUNT,(927,571,997,602),(915,570,1009,603)),
                             r"[0-9]{1,6}",min_score=.63,require_bounds=True)
    if value!="90":
        return None
    amount=vision.local_label(frame,(value,),PRIZE_AMOUNT)
    if not amount or not amount.bounds:
        return None
    # local_label 已按原数字区定位。图标、暗底和复读框仅相对这件物品的实测数字取一次。
    x,y=amount.x,amount.y
    icon=locate.around(frame,x,y,(-64,-134,62,-11))
    number=locate.around(frame,x,y,(-66,-11,64,14))
    if icon is None or number is None:
        return None
    # 图标金银色、数字白点和黑底须同位。独立宽框防止把三位数截成 90。
    b,g,r=icon.astype(np.int16).transpose(2,0,1)
    if (np.count_nonzero((r>162)&(g>107)&(r-b>65)&(r>g+12))<1800
            or np.count_nonzero(icon.min(axis=2)>210)<450
            or not 100<=np.count_nonzero(number.min(axis=2)>183)<=320
            or np.count_nonzero(number.max(axis=2)<76)<2300):
        return None
    boxes=((x-21,y-13,x+21,y+13),(x-35,y-15,x+35,y+16),(x-47,y-16,x+47,y+17))
    values=vision.words_at(frame,*boxes)
    good=[word for word,score in values if score>=.63 and word]
    if len(good)<2 or any(word!="90" for word in good):
        return None
    tip=vision.local_label(frame,("点击空白区域关闭",),PRIZE_TIP)
    if not tip or not tip.bounds or tip.confidence<.72:
        return None
    blank=(tip.x-(CLAIM[0]-BLANK[0]),tip.y)
    empty=locate.around(frame,*blank,(-30,-20,30,16))
    if empty is None or empty.std()>15:
        return None
    return days,blank,amount,tip


def prize_days(frame):
    """仅报告领后独有单件奖励和天数。结果不包含任何领取许可。"""
    result=_prize(frame)
    return result[0] if result else None


def _receipt(frame,days,*,bound=None,result=None):
    """核实同一天数、同一件奖励和唯一关闭提示，返回本帧提示左侧的空白区。"""
    if type(days) is not int or days<=0:
        return None
    if result is None:
        result=_prize(frame)
    if result is None:
        return None
    observed,blank,amount,tip=result
    if observed!=days:
        raise vision.ResourcePrompt("月卡回执天数与本次领取不符，未关闭")
    page=vision.recognized(frame).safe()
    if (page.blocking_notice() or page.has("领取","已获得","选择奖励","再来一次","是否","续费","前往",
            "放弃","删除","确认","取消","消耗","开通","兑换","订购","¥","￥")):
        raise vision.ResourcePrompt("月卡回执出现其他选择，未关闭")
    tips=[t for t in page.labels if "关闭" in t.text]
    numbers=[t for t in page.labels if any(c.isdecimal() for c in t.text)
             and position.inside(t.x,t.y,PRIZE_AMOUNT) and "剩余天数" not in t.text]
    if (len(tips)!=1 or not tip.same_detection(tips[0]) or len(numbers)!=1
            or not amount.same_detection(numbers[0]) or numbers[0].confidence<.60):
        return None
    if any(locate.covers(t,blank) for t in page.labels) or blank[0]+30>=tip.bounds[0]:
        return None
    if bound is not None:
        # 旧点必须仍在同一提示行的左侧空白处。重新检查原空白，不要求两次文字字心相等。
        left,top,_,bottom=tip.bounds
        patch=locate.around(frame,*bound,(-30,-20,30,16))
        if (not (blank[0]-30<=bound[0]<blank[0]+30 and blank[1]-20<=bound[1]<blank[1]+16)
                or not top<=bound[1]<bottom or bound[0]+30>=left or patch is None or patch.std()>15
                or any(locate.covers(t,bound) for t in page.labels)):
            return None
        return bound
    return blank


def _same_day(ctx,state):
    """保留同一停止事件上的本轮使用权。跨日、替换凭据或撤销开关都不能重新提交。"""
    from modules.management.resources import energy_clock
    return bool(vars(ctx).get("_monthly") is state and getattr(ctx.stop,"monthly_attempted",False)
                and state.scope and state.scope.same_context(ctx) and state.scope.ticket is state.ticket
                and state.day==getattr(ctx.stop,"monthly_day",None)==energy_clock.day(int(time.time()))
                and ctx.auto_monthly is True and ctx.writable and not vars(ctx).get("_brewing"))


def _submit(ctx,state,scope,frame,*,deadline=None,rounds=0):
    """未进入 commit 才能在原执行器内重建本次请求。关闭只回读同一件 90 的回执。"""
    from modules.management.resources import energy_clock
    closing=ctx.phase=="monthly_close"
    days=state.days
    original=ctx.preferences
    checked_epoch=state.epoch

    def valid():
        if (ctx.preferences is not original or state.days!=days or state.closed or not _same_day(ctx,state)
                or state.ticket is not scope.ticket or ctx.stop is not scope.stop):
            return False
        if closing:
            return bool(state.ticket and state.ticket.name=="monthly" and ctx.claim_attempted
                        and scope.issued and scope.issued.phase=="monthly_claim"
                        and scope.issued.before+1==ctx.delivered)
        return not state.ticket and not ctx.claim_attempted and not ctx.ledger.pending()

    def prepare():
        nonlocal checked_epoch
        if not closing:
            # 核号本身可能取新帧，必须先完成，再重新读取整卡，不能拿核号前的图下发。
            state_paths.confirm_source()
            if not preference() or not energy_clock.monthly_matches(ctx):
                incidents.signal(ctx,"blocked",frame=ctx._frame)
                raise vision.ResourcePrompt("月卡原账号或代领授权未核实，未操作")
        checked_epoch=ctx.focus_epoch

    def rebuild(image):
        if checked_epoch!=ctx.focus_epoch:
            return None
        if ctx.game is not state.game or ctx.focus_epoch!=state.epoch:
            if not ctx.same_window_after_shift(state.game,state.epoch):
                return None
            state.game,state.epoch=ctx.game,ctx.focus_epoch
            state.claim=state.close=None
        if not _intact(ctx,state):
            return None
        point=_receipt(image,days) if closing else _start_page(image,days)
        if point is False:
            clicks.failed(ctx,"blocked",frame=image,pending=closing)
            raise vision.ResourcePrompt("月卡领取卡片或天数已变化，未继续")
        if not point:
            return None
        if closing:
            state.close=point
        else:
            state.claim=point
        return (days,closing),point,state

    point=state.close if closing else state.claim
    return claim_click(ctx,scope,point,rebuild,frame=frame,deadline=deadline,
                       valid=valid,prepare=prepare,rounds=rounds)


def _retrying(ctx,state):
    """仅本次公共补点允许复用已登记的月卡原票，领取和关闭的送达凭据分开。"""
    action=ctx._watch.pending_click()
    prior=getattr(state.scope,"monthly_close",None) if state.closed else state.scope.issued
    return bool(prior and action and action.retry_of is prior and action.phase==prior.phase
                and state.closed==(action.phase=="monthly_close") and state.ticket and ctx.claim_attempted
                and state.ticket.name=="monthly" and clicks.missed_retry(ctx,action))


def _retry_monthly(ctx,state,frame,point):
    """复用本轮原号、日期、票和回执时限，卡面与单件奖励分别从本帧重新定位。"""
    scope=state.scope
    prior=scope.monthly_close if state.closed else scope.issued
    if not point:
        scope.miss_sample=None
        return False
    if not missed(ctx,scope,frame,prior) or not _same_day(ctx,state):
        return False
    if not state.closed:
        state_paths.confirm_source()
        if not preference():
            clicks.failed(ctx,"blocked",frame=frame,pending=True)
            raise vision.ResourcePrompt("月卡自动领取已关闭，保留原领取记录")
        state.claim=point
    else:
        state.close=point
    def verify(image):
        # target 已按同一天数、完整原页和原点核实这张临按图，不能再识别同帧。
        return bool(state.review is image and _same_day(ctx,state) and _intact(ctx,state)
                    and _retrying(ctx,state) and (state.close if state.closed else state.claim)==point)
    waiting=ctx.phase
    ctx.phase=prior.phase
    try:
        return retry_claim(ctx,scope,frame,point,verify=verify,mark=state,
                           prior=prior if state.closed else None)
    finally:
        state.review=None
        ctx.phase=waiting


def target(ctx,frame):
    """为当前阶段给出唯一允许的落点。移动前与按下前都重读，不借用一般教学或领取权限。"""
    state=vars(ctx).get("_monthly")
    if not _intact(ctx,state) or not _same_day(ctx,state):
        return None
    retry=_retrying(ctx,state)
    if ctx.phase=="monthly_claim" and ((state.ticket is None and not ctx.claim_attempted) or retry):
        # 移动前和悬停后均执行领前整页否决，不能仅凭花章、天数或局部“点击领取”放行。
        if not state.claim:
            return None
        point=_start_page(frame,state.days,bound=state.claim)
        if not point or point!=state.claim:
            return None
    elif (ctx.phase=="monthly_close" and state.ticket and state.ticket.name=="monthly"
            and state.close and (not state.closed or retry) and ctx.claim_attempted):
        point=_receipt(frame,state.days,bound=state.close)
    else:
        return None
    if retry and point and frame is ctx._watch.review_frame:
        state.review=frame
    return point


def commit(ctx,point):
    """左键临按时只登记一次。确认未生效后的补点继续持有同一张待核票。"""
    state=vars(ctx).get("_monthly")
    if not _intact(ctx,state) or not _same_day(ctx,state) or not state.scope.same_run(ctx):
        raise vision.ResourcePrompt("月卡领取窗口已变化，未继续")
    if _retrying(ctx,state) and point==(state.close if state.closed else state.claim):
        # 已在输入提交区，不能调用只适用于提交前的 require_input 或再次 begin。
        pending=ctx.ledger.pending()
        if len(pending)==1 and pending[0] is state.ticket:
            receipts.check_day(ctx,state.ticket)
            return
    if (ctx.phase=="monthly_claim" and state.claim and point==state.claim and state.ticket is None
            and not ctx.claim_attempted and isinstance(ctx.ledger,receipts.Ledger) and not ctx.ledger.pending()):
        state.ticket=state.scope.ticket=receipts.begin(ctx,"monthly")
        if state.ticket is None or state.ticket not in ctx.ledger.pending():
            incidents.signal(ctx,"receipt",frame=ctx._frame,pending=True)
            raise vision.ResourcePrompt("月卡本次领取凭据未能回读，未按下")
        ctx.claim_attempted=True
        return
    if (ctx.phase=="monthly_close" and state.ticket and state.ticket.name=="monthly"
            and state.close and state.close==point and ctx.claim_attempted and not state.closed
            and isinstance(ctx.ledger,receipts.Ledger)):
        pending=ctx.ledger.pending()
        if len(pending)==1 and pending[0] is state.ticket:
            state.closed=True
            return
    raise vision.ResourcePrompt("月卡领取状态有变化，未重复操作")


def _returned(frame,page,*,opening=False,world=None):
    """取得明确的返回位置。城市可先用局部特征判断，最后一帧仍要查整页遮挡和异常。"""
    if page is not None and (page.blocking_notice() or page.has("点击领取","剩余天数","已获得","点击空白",
            "取消","确认","续费","购买","选择奖励","重新挑战","放弃奖励","进入历练","挑战失败","暂停中")):
        return None
    if not opening and world is None:
        world=vision.exploration(frame)
    if not opening and (world or page is not None and page.world()):
        return "城市"
    if page is not None:
        if page.main_menu():
            return "主菜单"
        if page.daily():
            return "城中漫游"
        if energy.agenda_title(page)=="历练" and energy.training_header(frame):
            return "历练"
    return None


def _result(ctx,state,scope):
    """核实本次单件回执和返回位置。开局等返回主菜单后再核号，局中沿用原位置复核。"""
    from modules.session.preflight import arrival
    opening=vars(ctx).get("_opening_menu",False)
    # 领取和关闭共用静态页时限。正常淡入淡出用短采样，确认缺字后只补读原结果。
    start=time.monotonic()
    deadline=min(ctx.end,start+30.)
    last_scan=-1.
    previous=None
    retries=0
    missing=False
    changed_at=start
    for _ in range(110):
        if missing:
            if retries>=retrying.MAX_RETRIES:
                break
            retries+=1
            if not retrying.wait_retry(ctx,retries,deadline=deadline,report=False):
                break
            previous=None
        else:
            ctx.wait(.095)
        retrying_result=missing
        missing=False
        if time.monotonic()>=deadline:
            clicks.failed(ctx,"receipt",pending=True)
            break
        try:
            frame=ctx._fresh_frame()
        except RuntimeError as exc:
            if not vision.dark_frame(exc):
                raise
            scope.miss_sample=None
            clicks.failed(ctx,"read",error=exc,pending=True)
            missing=True
            previous=None
            continue
        now=time.monotonic()
        if state.epoch!=ctx.focus_epoch or state.game is not ctx.game:
            previous=None
            last_scan=-1.
        scope.require(ctx,frame)
        if (now>=deadline or not _rebind_result(ctx,state,frame) or frame is not ctx._frame
                or ctx.frame_epoch!=state.epoch):
            clicks.failed(ctx,"receipt",frame=frame,pending=True)
            break
        elapsed=now-start
        # 领前花框和领后提示沿用原来的转场宽限，只有完整原卡或同一件奖励能证明仍未生效。
        settled=now-changed_at>=1.45
        _,corners=_flower(frame)
        if corners is None:
            scope.miss_sample=None
            previous=None
            if settled:
                clicks.failed(ctx,"read",frame=frame,pending=True)
                missing=True
            continue
        if corners:
            previous=None
            if settled:
                clicks.failed(ctx,"same_page",frame=frame,same_page=True,pending=True)
                if state.closed or scope.claim_changed or scope.issued.retries:
                    # 领后花饰残影不代表另一张卡。天数冲突保留原票，否则等原回执。
                    observed=vision.login_reward_days(frame)
                    if observed is not None and observed!=state.days:
                        clicks.failed(ctx,"receipt",frame=frame,pending=True)
                        raise vision.ResourcePrompt("月卡领取卡片天数已变化，保留本次记录")
                    scope.miss_sample=None
                    missing=True
                    continue
                try:
                    original=_start_page(frame,state.days)
                except vision.TimedOverlay as error:
                    clicks.failed(ctx,"read",frame=frame,error=error,pending=True)
                    original=None
                if original is False:
                    clicks.failed(ctx,"blocked",frame=frame,pending=True)
                    raise vision.ResourcePrompt("月卡领取卡片或天数已变化，保留本次记录")
                if time.monotonic()<deadline and _retry_monthly(ctx,state,frame,original):
                    changed_at=time.monotonic()
                else:
                    missing=True
            continue
        if not state.closed:
            scope.miss_sample=None
            if elapsed<.35:
                continue
            try:
                prize=_receipt(frame,state.days)
            except vision.TimedOverlay as error:
                clicks.failed(ctx,"read",frame=frame,error=error,pending=True)
                missing=True
                continue
            except vision.ResourcePrompt as error:
                clicks.failed(ctx,"blocked",frame=frame,error=error,pending=True)
                raise
            if prize is not None:
                scope.claim_changed=True
                ctx.check()
                if frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
                    clicks.failed(ctx,"motion",frame=frame,pending=True)
                    previous=None
                    missing=True
                    continue
                if time.monotonic()>=deadline or not _intact(ctx,state):
                    clicks.failed(ctx,"receipt",frame=frame,pending=True)
                    break
                scope.require(ctx,frame)
                clicks.confirm(ctx,frame=frame)
                ctx.check()
                ctx.log("月卡回执 · 已核实当天奖励，关闭本次提示")
                state.close=prize
                ctx.phase="monthly_close"
                sent=ctx.delivered
                retries=_submit(ctx,state,scope,frame,deadline=deadline,rounds=retries)
                if not state.closed or ctx.delivered!=sent+1:
                    clicks.failed(ctx,"receipt",pending=True)
                    raise vision.ResourcePrompt("月卡回执关闭未核实，未重复操作")
                scope.monthly_close=ctx._last_click
                changed_at=time.monotonic()
                ctx.phase="monthly_wait"
            elif settled:
                l,t,r,b=position.expand((850,452,1071,875))
                clicks.failed(ctx,"receipt",frame=frame,pending=True,elapsed_ms=int(elapsed*1000),
                              region_x=l,region_y=t,region_w=r-l,region_h=b-t,target_valid=False)
                missing=True
            continue
        result=_prize(frame)
        if result is not None:
            if result[0]!=state.days:
                clicks.failed(ctx,"receipt",frame=frame,pending=True)
                raise vision.ResourcePrompt("月卡回执天数已变化，保留本次记录")
            previous=None
            if settled:
                clicks.failed(ctx,"same_page",frame=frame,same_page=True,pending=True)
                if scope.monthly_close.retries:
                    missing=True
                    continue
                try:
                    original=_receipt(frame,state.days,result=result)
                except vision.TimedOverlay as error:
                    clicks.failed(ctx,"read",frame=frame,error=error,pending=True)
                    original=None
                if time.monotonic()<deadline and _retry_monthly(ctx,state,frame,original):
                    scope.monthly_close=ctx._last_click
                    changed_at=time.monotonic()
                else:
                    missing=True
            continue
        scope.miss_sample=None
        # 普通回城直接读右侧快捷键。仅在转场或菜单时按间隔核对整页，避免每帧读全文。
        world=arrival.has_alt(frame) if opening else vision.exploration(frame)
        page=None
        # 已见菜单或待办时下一帧直接复核，间隔只用于尚未定位返回页的转场。
        if (not world and (previous or retrying_result or elapsed-last_scan>=1.1)) or (world and (opening or previous=="城市")):
            try:
                page=vision.recognized(frame).safe()
            except vision.TimedOverlay as error:
                clicks.failed(ctx,"read",frame=frame,error=error,pending=True)
                missing=True
                continue
            except RuntimeError as error:
                clicks.failed(ctx,"blocked",frame=frame,error=error,pending=True)
                raise
            last_scan=elapsed
            if page.blocking_notice() or page.has("续费","支付","购买","选择奖励","请确认","是否","取消"):
                clicks.failed(ctx,"receipt",frame=frame,pending=True)
                raise vision.ResourcePrompt("月卡回执出现其他选择，待核对，未继续")
        if elapsed<.55 or (not world and page is None):
            continue
        try:
            if opening and world:
                current="城市" if vision.clear_frame(frame) and not page.has(
                    "点击领取","剩余天数","已获得","点击空白","重新挑战","放弃奖励","进入历练","挑战失败","暂停中") else None
            elif opening and arrival.main_menu(frame,page):
                current="主菜单"
            else:
                current=_returned(frame,page,opening=opening,world=world)
        except vision.TimedOverlay:
            clicks.failed(ctx,"receipt",frame=frame,pending=True)
            missing=True
            previous=None
            continue
        if current and (previous==current or opening and current=="城市") and page is not None:
            ctx.check()
            if (time.monotonic()<deadline and _intact(ctx,state) and frame is ctx._frame
                    and state.ticket and state.ticket in ctx.ledger.pending()):
                scope.require(ctx,frame)
                clicks.confirm(ctx,frame=frame)
                receipts.finish(ctx,state.ticket)
                ctx.claim_attempted=False
                # 已结清后不再按领取。退回主菜单的按键不能借用月卡的点击权限。
                return current
            clicks.failed(ctx,"receipt",frame=frame,pending=True)
            break
        if current is None:
            if settled:
                clicks.failed(ctx,"receipt",frame=frame,pending=True)
                missing=True
        elif previous is not None and current!=previous:
            incidents.signal(ctx,"unstable",frame=frame)
            missing=True
        previous=current
    clicks.failed(ctx,"timeout",pending=True)
    raise vision.ResourcePrompt("月卡领取结果待核对，保留原票")


@observed_step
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
        incidents.signal(ctx,"blocked",frame=ctx._frame,error=exc)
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
        from modules.management.resources import energy_clock
        if not energy_clock.monthly_matches(ctx):
            incidents.signal(ctx,"blocked",frame=ctx._frame)
            raise vision.ResourcePrompt("月卡页未核实本次绑定的账号，未领取")
        ctx.phase="monthly_claim"
        ctx.log("检测到月卡 · 核对当日免费领取页")
        # 原帧与新帧必须相隔一次动画刷新。取消、切窗或已经由本人处理时不再点旧位置。
        ctx.wait(.09)
        # _monthly 已绑定，Controller.frame 会直接返回新帧，不插入其他操作。
        for rounds,frame in enumerate(retrying.samples(ctx)):
            if frame is None:
                incidents.signal(ctx,"read")
                continue
            if (ctx.game is not state.game or ctx.focus_epoch!=state.epoch) and (
                    frame is ctx._frame and ctx.frame_epoch==ctx.focus_epoch
                    and ctx.same_window_after_shift(state.game,state.epoch) and not state.ticket
                    and not ctx.claim_attempted and not getattr(ctx.stop,"monthly_attempted",False)):
                # 原卡尚未提交。重新验证原绑定和完整新画面，绝不沿用旧卡片点击凭据。
                if not energy_clock.monthly_matches(ctx):
                    incidents.signal(ctx,"blocked",frame=frame)
                    raise vision.ResourcePrompt("移动后未确认月卡原账号，未领取")
                if frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
                    incidents.signal(ctx,"motion",frame=frame)
                    continue
                state=Pickup(ctx.game,ctx.focus_epoch,days)
                ctx._monthly=state
            if not _intact(ctx,state):
                incidents.signal(ctx,"daily",frame=frame)
                raise vision.ResourcePrompt("月卡领取页变化，未操作")
            # 动效可能遮住局部字形。缺字只等原位重读，天数冲突或出现其他控件时直接退出。
            try:
                ready=_start_page(frame,days)
            except vision.TimedOverlay as error:
                incidents.signal(ctx,"read",frame=frame,error=error)
                continue
            except RuntimeError as error:
                incidents.signal(ctx,"blocked",frame=frame,error=error)
                raise
            if ready is None:
                locate.missing(ctx,frame,CLAIM_AREA)
                continue
            if not ready:
                incidents.signal(ctx,"daily",frame=frame)
                raise vision.ResourcePrompt("月卡领取页变化，未操作")
            ctx.check()
            if frame is not ctx._frame or ctx.focus_epoch!=state.epoch or ctx.frame_epoch!=state.epoch:
                incidents.signal(ctx,"motion",frame=frame)
                continue
            break
        else:
            raise vision.ResourcePrompt("月卡领取页变化，未操作")
        ctx.check()
        # 启动检查和正式任务会接力使用同一停止事件。第二个控制器不得再接管同一轮的月卡。
        state.claim=ready
        state.day=ctx.stop.monthly_day=energy_clock.day(int(time.time()))
        ctx.stop.monthly_attempted=True
        scope=state.scope=ClaimScope(ctx,None)
        with checking(ctx):
            sent=ctx.delivered
            _submit(ctx,state,scope,frame,rounds=rounds)
            if not state.ticket or scope.ticket is not state.ticket or ctx.delivered!=sent+1:
                clicks.failed(ctx,"receipt",pending=True)
                raise RuntimeError("未登记月卡领取，已停止")
            ctx.phase="monthly_wait"
            # 同一执行器和账号贯穿领取、关闭及回执，commit 仅登记这一张票。
            current=_result(ctx,state,scope)
    finally:
        # 只有领后回执确认完毕的正常路径能进入下方导航。异常时保留原停止原因和待核状态。
        ctx.ledger=prior_ledger
        ctx._monthly=None

    from modules.control import desktop
    import sqlite3
    ctx.check()
    if not _rebind_result(ctx,state,ctx._frame,returned=True):
        incidents.signal(ctx,"blocked",frame=ctx._frame)
        raise vision.ResourcePrompt("月卡已领取，返回时原窗口或焦点已变化")
    if vars(ctx).get("_opening_menu"):
        from modules.recovery import menu_recovery
        ctx.log("月卡领取完成 · 正在返回主菜单")
        menu_recovery.to_menu(ctx,opening=True)
        current="主菜单"
        ctx.check()
        if not _rebind_result(ctx,state,ctx._frame,returned=True):
            incidents.signal(ctx,"blocked",frame=ctx._frame)
            raise vision.ResourcePrompt("月卡已领取，返回后原窗口或焦点已变化")
    ctx.log("月卡领取完成 · 已返回"+current+"，正在重新核对账号")
    try:
        matched=energy_clock.verify_monthly_return(ctx)
    except (OSError,ValueError,sqlite3.Error,desktop.pywintypes.error) as error:
        incidents.signal(ctx,"blocked",error=error)
        ctx.check()
        raise vision.ResourcePrompt("月卡已领取，返回后账号核对异常，已停止后续任务") from error
    ctx.check()
    if not matched or not _rebind_result(ctx,state,ctx._frame,returned=True):
        incidents.signal(ctx,"blocked",frame=ctx._frame)
        raise vision.ResourcePrompt("月卡已领取，返回后账号未核实，已停止后续任务")
    ctx.phase=previous
    ctx.log("月卡领后账号核对通过，继续原任务")
    return True
