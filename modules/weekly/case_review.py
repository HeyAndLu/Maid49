"""重案回顾。两张周本竖卡只共用历练列表，选阶、周次数和单次领奖单独核对。"""
from contextlib import contextmanager
from dataclasses import dataclass, replace
from functools import wraps
from operator import eq
from threading import local
import re
import time
import weakref

import cv2
import numpy as np

from modules.control.vision import position, vision
from modules.control.evidence import NavChanged, RewardInView, SeekChanged, SeekRefocus
from modules.combat import combat, duel
from modules.dungeon import material_cards as cards, materials
from modules.session.navigation import panels
from modules.session.preflight import arrival
from modules.dungeon import click_result, tiers
from modules.recovery import clicks, incidents, menu_recovery, restart, retrying
from modules.management.orchestration.feedback import reward as record_reward


# 1080p 国服周本选阶页实测，左侧比普通历练多出 30 像素的本周次数，右侧消耗固定 60。
NAMES=cards.CASES
# 关卡和首领一一对应。灰姑娘为本机实战观测，生与死来自二阶敌人资料，仍须双位置同名才开战。
BOSSES={"告别与焚毁":"灰姑娘","永恒与瞬息":"生与死"}
FINISHED="周本历练完成，仍在场内"
PRICE=60
LIMIT=3
_COUNT=(28,94,276,139)
_COUNT_CHECK=(28,96,277,134)
_PRICE=(1704,918,1738,949)
# 精确裁去返回箭头和右栏装饰，否则「焚」会被识别为「樊」。不对相似字做宽松替换。
_LABELS=((110,48,235,84),(1447,105,1661,140),(1611,969,1729,1011))
_SECOND=((102,43,256,92),(1443,98,1667,149),(1616,973,1724,1007))
# 扩边只在原框缺字时使用。左上关名和周次各占一行，右侧标题与下方进入按钮分区核实。
_ENTRY_REGIONS=((80,26,264,92),(1430,90,1696,159),(1570,942,1778,1039),(18,93,290,148))
_COUNT_WIDE=(23,89,284,144)
_PRICE_WIDE=(1698,911,1744,955)
# 选阶和领奖的余额位于不同区域。向左多保留一到两位数字，右侧不跨过原栏的加号。
_ENERGY_TEXT=r"(0|[1-9][0-9]{0,2})/240"
_ENTRY_AMOUNTS=((1611,39,1726,86),(1603,36,1728,88),(1596,42,1727,83))
# 右端数字到 1831，十字从 1844 开始，左侧图标随数字长度移动。
# 两种字高与留白覆盖当前整串，实际位置仍交公共笔画定位，不让图标成为金额的一部分。
_REWARD_AMOUNTS=((1741,43,1835,78),(1741,47,1835,76),(1741,48,1835,74))
_COUNT_TEXT=r"本周可收取奖励次数[:：]?([0-3])/3"


@dataclass(frozen=True)
class Entry:
    """同帧核实的周本关卡、阶数、本周剩余次数和可用精力。"""
    name:str
    tier:int
    remaining:int
    energy:int

    def describe(self):
        """向玩家显示当前同名、同阶页面上的预算，不用历史数字决定是否开战。"""
        return (f"{self.name} · {tiers.title(self.tier)} · 本周可收取 {self.remaining}/{LIMIT} 次"
                f" · 精力 {self.energy}/240 · 单次 {PRICE} 点")


_VISUAL=local()


def _same_frame(read):
    """同一线程只留最后一张不可写图的视觉结果。换帧即失效，不接收控制器、票据或授权。"""
    @wraps(read)
    def cached(frame,*args,**options):
        if frame is None or frame.flags.writeable:
            return read(frame,*args,**options)
        current=getattr(_VISUAL,"last",None)
        if not current or current[0]() is not frame:
            current=_VISUAL.last=(weakref.ref(frame),{})
        # 参数只含关名和判页方式。严格模式下的缺字和冲突不得被普通判页的空值掩盖。
        key=read,args,tuple(sorted(options.items()))
        values=current[1]
        if key not in values:
            values[key]=read(frame,*args,**options)
        return values[key]
    return cached


def _recent(ctx):
    """交接只取仍属原窗、本代次、尚在控制器时效内的只读图。临按始终另取新证据。"""
    image=ctx._frame
    if ctx.can_reuse(image) and not image.flags.writeable:
        return image


class _Incomplete(Exception):
    """已出现目标页，但关键局部缺字。只传公共白名单中的区域和标志，不传识别原文。"""

    def __init__(self,region=None,**facts):
        super().__init__()
        if region is not None:
            l,t,r,b=region
            facts.update(region_x=l,region_y=t,region_w=r-l,region_h=b-t)
        self.facts=facts


class _Conflict(RuntimeError):
    """原关、费用或收据已有相反的明确证据，此类失败不进入补读。"""


@contextmanager
def _read_budget(ctx):
    """同一未发意图的初读、临按和重定位共用公共层的五轮计数，不覆盖外层额度。"""
    outer=vars(ctx).get("_read_budget")
    if outer is None:
        ctx._read_budget=[0]
    try:
        yield
    finally:
        ctx._read_budget=outer


def _stage_evidence(ctx,read,*,expected,deadline,settle=1,pause=.10,match=None,initial=None,
                    issue=clicks.failed,pending=False,relocate=None,watch_receipt=False,loading=None):
    """在周本原步骤只读，产出读数和证据帧。仅临按明确未发时可继续消耗剩余轮次。

    settle 沿用各页正常转场的短采样上限，只用于初次就绪。read 在未读清时返回 None，
    完整冲突直接抛出。match 用于双帧，组内最多再采一帧，绝不跨轮拼接。
    relocate 仅供无票、未申请输入的原地重新定位，须在原时限内换依据。
    watch_receipt 仅供已送达的领取在原到账时限内等新图，原票由 read 每帧核准。
    """
    deadline=min(deadline,ctx.end)
    # 长加载沿用原阶段上限，给公共五轮和最后一次识别留足时间。
    reserve=sum(retrying.retry_delay(i) for i in range(1,retrying.MAX_RETRIES+1))+1.
    original=ctx.game,ctx.focus_epoch
    scope=ctx.task_id,ctx.phase,ctx.delivered
    run=vars(ctx).get("run_record")
    order=vars(ctx).get("case_order")
    offer=vars(ctx).get("case_entry")
    ticket=vars(ctx).get("_payment")
    ledger=vars(ctx).get("ledger")
    owner=getattr(ledger,"owner",None)
    session=vars(ctx).get("energy_session")
    key=getattr(session,"key",None)

    def check(frame=None):
        ctx.check()
        if (scope!=(ctx.task_id,ctx.phase,ctx.delivered) or not ctx.same_read_scope(*original)
                or vars(ctx).get("case_entry") is not offer or vars(ctx).get("case_order") is not order
                or vars(ctx).get("run_record") is not run or vars(ctx).get("_payment") is not ticket
                or vars(ctx).get("ledger") is not ledger or getattr(ledger,"owner",None)!=owner
                or vars(ctx).get("energy_session") is not session or getattr(session,"key",None)!=key):
            issue(ctx,"blocked",frame=frame,expected=expected,pending=pending)
            raise retrying.FrameChanged("周本复核期间原任务、账号、原票或操作变化，未继续")
        if frame is None:
            return True
        if frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
            return False
        # 先取得新位置的图，才能请控制器核对本次运行范围。旧图和旧动作均没有延续资格。
        if not ctx.same_window_after_shift(*original):
            issue(ctx,"blocked",frame=frame,expected=expected,pending=pending)
            raise retrying.FrameChanged("未核实同一原窗的纯平移，原周本画面已失效")
        return True

    missing={}
    # 开战、退场时可能先露出半行标题，随后才进入黑场。
    # 首次缺字立刻交公共纠错。若下一帧仍在原加载期，只用余下转场采样，不能提前耗完五次补读。
    transition_left=settle
    incomplete_seen=False
    def group(limit,first=None,*,reader=read):
        nonlocal transition_left,incomplete_seen,deadline
        limit=max(limit,transition_left)
        previous=frame=None
        previous_epoch=None
        for index in range(limit+int(match is not None)):
            check()
            if time.monotonic()+(pause if index else 0)>=deadline:
                return None,frame,"timeout"
            if index:
                ctx.wait(pause)
                check()
                if time.monotonic()>=deadline:
                    return None,frame,"timeout"
            # 读盘占用真实时间预算，不占业务重读次数。进度消失后立即沿用第一张非读盘帧。
            while True:
                before=ctx._frame
                try:
                    reuse=(index==0 and first is not None and first is ctx._frame
                           and ctx.frame_epoch==ctx.focus_epoch and ctx.game is original[0] and ctx.focus_epoch==original[1])
                    frame=first if reuse else retrying.observe(ctx)
                except vision.ResourcePrompt as error:
                    issue(ctx,"blocked",error=error,expected=expected,pending=pending)
                    raise
                except Exception as error:
                    # 采集异常没有这轮的新图，不能拿上个循环的 frame 充作首错。
                    if not ctx.stop.is_set():
                        if ctx._frame is before:
                            ctx._frame=None
                        issue(ctx,"exception",frame=getattr(error,"frame",None),error=error,
                              expected=expected,pending=pending)
                    raise
                if not check(frame) or previous_epoch is not None and previous_epoch!=ctx.focus_epoch:
                    return None,frame,"motion"
                if loading is None or not loading.reading(frame):
                    break
                deadline=loading.deadline
                previous=previous_epoch=None
                first=None
                if time.monotonic()+.38>=deadline:
                    return None,frame,"timeout"
                ctx.wait(.38)
                check()
                if time.monotonic()>=deadline:
                    return None,frame,"timeout"
            transition_left=max(0,transition_left-1)
            try:
                value=reader(frame) if frame is not None else None
                if value is not None:
                    transition_left=0
                complete=value is not None and (match is None or match(previous,value))
            except (_Incomplete,vision.TimedOverlay) as error:
                missing.update(error.facts if isinstance(error,_Incomplete) else {"blocked_notice":True})
                if (incomplete_seen and transition_left and index+1<limit
                        and time.monotonic()+reserve+pause<deadline):
                    if not check(frame):
                        return None,frame,"motion"
                    continue
                incomplete_seen=True
                return None,frame,"read"
            except (_Conflict,vision.ResourcePrompt) as error:
                issue(ctx,"receipt" if pending else "weekly",frame=frame,error=error,
                      expected=expected,pending=pending,blocked_notice=isinstance(error,vision.ResourcePrompt))
                raise
            except RuntimeError as error:
                # 归属和网络等保护直接上抛，只报告这张判定图，不换图、不进入补读。
                if not ctx.stop.is_set() and not isinstance(error,restart.PlayError):
                    issue(ctx,"blocked",frame=frame,error=error,expected=expected,pending=pending)
                raise
            except Exception as error:
                # 局部 OCR、图形或比对抛出的未知异常仍属于本帧。只交公共层，不转为漏读重试。
                if not ctx.stop.is_set():
                    issue(ctx,"exception",frame=frame,error=error,expected=expected,pending=pending)
                raise
            if not check(frame):
                return None,frame,"motion"
            if time.monotonic()>=deadline:
                return None,frame,"timeout"
            if complete:
                return value,frame,None
            if previous is not None:
                return None,frame,"unstable"
            if value is None and (index+1>=limit or time.monotonic()+reserve>=deadline):
                break
            previous=value
            previous_epoch=ctx.focus_epoch if previous is not None else None
        return None,frame,"read"

    value,frame,reason=group(settle,initial)
    if reason is None:
        yield value,frame
        # 只有业务看护证实临按撤回才继续。新输入使旧读数立即失效。
        check()
    else:
        issue(ctx,reason,frame=frame,expected=expected,pending=pending,limit=retrying.MAX_RETRIES,**missing)
    # 原窗口经控制器确认平移后，公共层只允许补读。每组仍要在新位置独立完成。
    for number in retrying.read_rounds(ctx,deadline=deadline,report=False):
        missing.clear()
        value,frame,reason=group(1)
        if reason is None:
            yield value,frame
            check()
        else:
            # 前一组可能读清后才在临按撤权，下一次缺字也应交出实际判定图。重复现场由公共层合并。
            issue(ctx,reason,frame=frame,expected=expected,pending=pending,attempt=number,
                  limit=retrying.MAX_RETRIES,**missing)
            if reason=="timeout":
                return
    if watch_receipt and pending and ticket is not None:
        # 已发领取绝不能退回报价。只用原到账期限的余量，仍须在同一组内核准两帧掉落。
        observer=read
    elif relocate is not None and ticket is None and not pending and not clicks.delivery_unknown(ctx):
        observer=relocate
    else:
        return
    # 公共静态观察拒绝持键、临按和共享补读预算。只给新的判页结果，不增加发送次数。
    for _ in retrying.observations(ctx,0,deadline):
        check()
        missing.clear()
        value,frame,reason=group(1,reader=observer)
        if reason is None:
            yield value,frame
            return
        if reason=="timeout":
            return


def _read_stage(ctx,read,**requirements):
    """普通核实只取首组成功证据。耗尽交回调用者按原阶段处理。"""
    return next(_stage_evidence(ctx,read,**requirements),(None,None))


def _resume_window(ctx,game,epoch,*,deadline,expected,pending=False):
    """只延续原场的处理范围或已发送回执。平移后窗口控制器先收回旧帧，必要时在新位置取证。"""
    ctx.check()
    if ctx.game is game and ctx.focus_epoch==epoch and not ctx.focus_pending.is_set():
        return
    if ctx._frame is None or ctx.frame_epoch!=ctx.focus_epoch:
        _read_stage(ctx,lambda current:True,expected=expected,deadline=deadline,
                    issue=incidents.signal,pending=pending)
    if not ctx.same_window_after_shift(game,epoch):
        incidents.signal(ctx,"blocked",expected=expected,pending=pending)
        raise retrying.FrameChanged("周本未取得同一原窗平移后的有效新图，保留原场")


def _check_request_window(ctx):
    """临按期间一旦换代，哪怕新帧上的文字仍盖住旧点，也只能交回业务层重建未发意图。"""
    mark=vars(ctx).get("_case_request")
    if mark is None or mark[2:]!=(ctx.phase,ctx.delivered) or ctx.task_id!="case_run":
        raise _Conflict("周本操作已脱离原步骤或输入次数变化，未按下")
    if ctx.game is not mark[0] or ctx.focus_epoch!=mark[1] or ctx.focus_pending.is_set():
        raise NavChanged("周本原点已随窗口变化失效，撤销本次未发请求")


def _request(ctx,frame,point,*,panel=None,ticket=None):
    """返回真表示本次按下已送达。仅原请求明确未发并撤销时返回假，调用方须从新图重建整步。"""
    game,epoch,phase,sent=ctx.game,ctx.focus_epoch,ctx.phase,ctx.delivered
    state=vars(ctx)
    previous=state.get("_last_click")
    entry,order,budget=state.get("case_entry"),state.get("case_order"),state.get("_read_budget")
    quote=state.get("_quote_scope")
    ctx.check()
    if frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
        incidents.signal(ctx,"motion",frame=frame,sent_count=0,first_x=int(point[0]),first_y=int(point[1]))
        return False
    if vars(ctx).get("_case_request") is not None:
        incidents.signal(ctx,"blocked",frame=frame)
        raise RuntimeError("本次周本仍有未结束的操作，未再次申请")
    if ticket is not None and (phase!="case_claim" or panel is not None
            or not quote or not quote.case(ctx,ticket) or not _uncommitted(ctx,entry,ticket)
            or state.get("_quote_epoch")!=epoch or state.get("_case_claim_point")!=point):
        incidents.signal(ctx,"receipt",frame=frame,expected="领取")
        raise _Conflict("周本报价与本次未发请求不符，未提交")
    request=ctx._case_request=(game,epoch,phase,sent)
    try:
        if panel is None:
            ctx.click(*point)
        else:
            panels._enter(ctx,ctx.case_entry.name,frame,panel,tier=ctx.case_entry.tier)
    except (NavChanged,retrying.FrameChanged) as error:
        ctx.check()
        action=vars(ctx).get("_last_click")
        # 只有看护撤销本次未发动作或同窗平移作废旧帧才可回读，不能拿上次点击作本次未发证明。
        changed=ctx.game is not game or ctx.focus_epoch!=epoch
        if (isinstance(error,retrying.FrameChanged) and not changed
                or ctx.task_id!="case_run" or ctx.phase!=phase or ctx.delivered!=sent
                or ctx._committing or not ctx.same_read_scope(game,epoch) or ctx._watch.held.active
                or state.get("_case_request") is not request or state.get("case_entry") is not entry
                or state.get("case_order") is not order or budget is None or state.get("_read_budget") is not budget
                or ctx.claim_attempted or state.get("_sent",False) is not False or state.get("cost_token")
                or state.get("_reward_delivery") or state.get("_reward_success")
                or state.get("_payment") is not ticket or state.get("_reward_quote") is not ticket
                or ctx.energy_session._pending_ticket is not None or not ctx.energy_session.case_ready(ctx)
                or ctx.run_record.pending or ctx.ledger.pending()):
            raise
        # 刷新报价可早于点击登记。每次只核本次请求的代次，原票的初始代次不能替代最近一次核号。
        if ticket is not None and (state.get("_quote_scope") is not quote or not quote.case(ctx,ticket)
                or state.get("_case_claim_point")!=point or state.get("_quote_epoch") not in (epoch,None)
                or changed and ctx.game is game):
            raise
        if action is previous:
            # _enter 在 clicks.delivery 前即可撤销原帧。上笔导航不充当本次点击记录，也不能有未决输入。
            entering=(panel is not None and phase=="material_enter" and ticket is None
                      and panel.text=="进入历练" and _point(panel)==point==state.get("_case_entry_point")
                      and not state.get("_dungeon_entry") and not state.get("_dungeon_entry_point")
                      and not state.get("_tier_choice") and not state.get("_reward_opened") and _can_enter(ctx,entry))
            pricing=ticket is not None and phase=="case_claim" and panel is None
            if (not isinstance(error,NavChanged) or not (entering or pricing)
                    or previous and (previous.requested or previous.uncertain
                                     or previous.before==sent and (previous.attempted or previous.sent_at))):
                raise
        elif (not clicks.unsent(ctx,action) or not action.restricted or action.game is not game
              or action.epoch!=epoch or action.point!=point):
            raise
        # 看护或入口在撤权时先记录判定帧，不能用下一张业务图代替。
        rejected=getattr(error,"frame",None)
        if rejected is None:
            rejected=getattr(error.__cause__,"frame",None)
        incidents.signal(ctx,"motion",frame=rejected,error=error,text_only=rejected is None,
                         first_x=int(point[0]),first_y=int(point[1]),sent_count=0,
                         expected="关卡列表" if panel is not None else "领取" if ticket else "战斗")
        if ticket is not None and changed:
            # 仅废弃未发的核号代次。原票、原时限与公共预算均保留，下一组新双帧后由资源层重新核号。
            ctx._quote_epoch=None
        return False
    except RuntimeError as error:
        clicks.failed(ctx,"receipt" if ticket is not None else "blocked",error=error,
                      pending=ticket is not None,expected="结算" if ticket is not None else "战斗")
        raise
    finally:
        ctx._case_request=None
    if ctx.delivered!=sent+1 or ctx.phase!=phase or ctx._watch.held.active or ctx._committing:
        clicks.failed(ctx,"blocked",pending=ticket is not None)
        raise RuntimeError("周本操作送达或松键未核实，不重复操作")
    return True


def _remaining(value):
    """从完整次数栏解析剩余次数，缺标题、缺分母、超过三次或低置信一律返回空值。"""
    word,score=value
    match=re.fullmatch(_COUNT_TEXT,vision.decimal_text(word))
    return int(match[1]) if match and score>=.76 else None


def _button_label(frame,name,region):
    """按本轮全局范围查找唯一完整原文。只有检测边界可以产生落点。"""
    return arrival.scene_label(frame,(name,),region)


def _point(label,locked=None):
    """定位用实测中心；临按还须原点在新帧文字内部。不把搜索范围当作可点击范围。"""
    if label is None or label.bounds is None:
        return None
    x,y=locked if locked is not None else (label.x,label.y)
    left,top,right,bottom=label.bounds
    return (x,y) if left<=x<right and top<=y<bottom else None


def _checked_point(ctx,frame,button,locked,expected):
    """保留实际临按判定帧和有方向的偏移。只有原点仍在本帧同一控件内才可以沿用。"""
    point=_point(button,locked)
    if point is None and locked is not None and _point(button) is not None:
        x,y=locked
        l,t,r,b=button.bounds
        ctx._watch.note_block("motion",frame,click=True,expected=expected,pending=expected=="结算",
                              first_x=x,first_y=y,next_x=button.x,next_y=button.y,
                              offset_x=button.x-x,offset_y=button.y-y,region_x=l,region_y=t,
                              region_w=r-l,region_h=b-t,target_valid=False,sent_count=0)
    return point


def entry_point(frame,*,button=None):
    """供入场看护定位。业务已在同一帧测得文字时直接使用，不重复读取。"""
    if button is None:
        button=_button_label(frame,"进入历练",_ENTRY_REGIONS[2])
    if (button is None or button.text!="进入历练" or not vision.PAGE_SCORE<button.confidence<=1
            or not _complete_line(button,_ENTRY_REGIONS[2])):
        return None
    return _point(button)


def _entry_button(page):
    """只取本帧 entering 已换入的唯一实测控件，不在新区域重选另一个同名按钮。"""
    hits=[row for row in page.labels if row.text=="进入历练"]
    if len(hits)!=1 or not hits[0].bounds or not vision.PAGE_SCORE<hits[0].confidence<=1:
        return None
    return hits[0] if _complete_line(hits[0],_ENTRY_REGIONS[2]) else None


_START_BOX=(1654,967,1782,1016)
# 与公共 blocking_notice 的中屏区域一致。选阶与备战的按钮在右下，另查其实际邻域。
_NOTICE=position.expand((420,210,1490,900))


def _check_notice(page,*verified):
    """仅排除本帧已核准的专用说明或掉落确认。其余同名控件、独立提示和资源风险仍须否决。"""
    rest=page.without_controls(*verified) if verified else page
    if rest.safe().blocking_notice() or any(t.text in ("提示","取消","确认","确定") for t in rest.labels):
        raise vision.ResourcePrompt("周本原页出现额外提示或其他确认控件，未继续操作")


def _clear_start(frame,box):
    """入场和备战没有可豁免的弹窗。完整核对业务锚点后再查中屏和实际按钮所在区域。"""
    vision.require_frame(frame)
    _check_notice(vision.sections(frame,(_NOTICE,vision.text_area(box))))


def start_point(frame):
    """供备战看护定位右侧开始按钮，不能替代四人阵容与原场凭据。"""
    return _point(_button_label(frame,"开始战斗",_START_BOX))


def _complete_line(row,region):
    """中心按本轮全局范围含端点，笔画另留取景余量。固定框只用于判页，不能产生落点。"""
    if not position.inside(row.x,row.y,region):
        return False
    if row.bounds is None:
        return row.sample is not None
    l,t,r,b=vision.text_area(region)
    x,y,u,v=row.bounds
    return l<x<=row.x<u<r and t<y<=row.y<v<b


def _full_energy(frame,boxes,minimum,*,strict,details=None):
    """按实际笔画重读同一余额栏。先解析全部分子和分母，不能用 240 过滤其他完整读数。"""
    whole=vision.local_value(frame,boxes,r"[0-9]{1,4}[/／][0-9]{1,4}",
                             min_score=minimum,agree=2,require_bounds=True,meter_icon=True,details=details)
    if whole is None:
        return None
    match=re.fullmatch(_ENERGY_TEXT,whole.replace("／","/"))
    if not match or int(match[1])>240:
        if strict:
            raise _Conflict("周本精力栏实测数值或分母不符")
        return None
    return int(match[1])


@_same_frame
def entry_page(frame,name,*,strict=False,measured_only=False,settled=False):
    """选阶只看双标题和进入。领后只认原关双标题，周次和余额由本次业务按实际笔画独立核实。"""
    if name not in NAMES or frame is None:
        return None
    anchors={}
    partial=False
    required=("name","tier") if settled else ("name","tier","enter")
    groups=(None,) if measured_only else (_LABELS,_SECOND,None)
    for boxes in groups:
        # 周次另有完整读数。局部检测若同时读到次数，只作冲突否决，不能代替费用或回执。
        if boxes is None:
            areas=((18,26,290,148),_ENTRY_REGIONS[1])
            if not settled:
                areas+=(_ENTRY_REGIONS[2],)
            page=vision.sections(frame,tuple(vision.text_area(box) for box in areas)).safe()
        else:
            page=vision.fixed_page(frame,boxes).safe()
            # 残缺字只提示值得扩大局部取景，不能代替正式依据。
            partial=partial or page.has("进入历练","本周可收取",name)
        if page.blocking_notice() or page.has("取消","确认","领取","行程","重新挑战","放弃","暂停中"):
            if strict:
                raise _Conflict("选阶区域出现其他操作，未继续")
            return None
        seen=set()
        for row in page.labels:
            # 仅扩区后的实际字框补读。固定框只判页，不能把关名相似字或预定档位当实读。
            if row.bounds:
                if _complete_line(row,_ENTRY_REGIONS[0]):
                    names=(row.text,) if row.text in NAMES else NAMES
                    row=vision.ocr_review.measured(frame,row,names,arrival.SCENE_MIN)
                elif _complete_line(row,_ENTRY_REGIONS[2]):
                    row=vision.ocr_review.measured(frame,row,("进入历练",),arrival.SCENE_MIN)
                elif _complete_line(row,_ENTRY_REGIONS[1]) and row.text.endswith(tiers.LEVELS):
                    # 只补同阶的关名，不纠正阶数。档位仍交公共选阶逻辑与真实亮行核实。
                    choices=tuple(stage+sep+row.text[-2:] for stage in NAMES for sep in ("","·"))
                    names=(row.text,) if row.text in choices else choices
                    row=vision.ocr_review.measured(frame,row,names,arrival.SCENE_MIN)
            word=(row.text,row.confidence)
            if row.text in NAMES and _complete_line(row,_ENTRY_REGIONS[0]):
                if not vision.PAGE_SCORE<row.confidence<=1:
                    continue
                slot,value="name",row.text
            elif _complete_line(row,_ENTRY_REGIONS[1]):
                # 本层只判页，接受与公共格式一致的两种完整标题。实际选中行和锁仍由 tiers.inspect 核准。
                if not vision.PAGE_SCORE<row.confidence<=1:
                    continue
                level=next(((stage,idx) for stage in NAMES for idx in range(1,len(tiers.LEVELS)+1)
                            if tiers._matches(word,stage,idx)),None)
                if not level:
                    continue
                slot,value="tier",level
            elif _complete_line(row,_ENTRY_REGIONS[3]) and (number:=_remaining(word)) is not None:
                slot,value="count",number
            elif row.text=="进入历练" and vision.PAGE_SCORE<row.confidence<=1 and _complete_line(row,_ENTRY_REGIONS[2]):
                # 读页仅确认功能。实际按下前必须用有边界的实测文字重新取得中心。
                slot,value="enter",row.text
            else:
                continue
            # 跨裁框允许同字偏移；同一区域出现两个控件、不同关名或不同数字均不能择一。
            if (slot in seen or slot in anchors and anchors[slot][0]!=value
                    or slot=="name" and value!=name or slot=="tier" and value[0]!=name):
                if strict:
                    raise _Conflict("周本同帧的关名、等阶、次数或进入控件不唯一")
                return None
            seen.add(slot)
            anchors[slot]=(value,row)
        if all(slot in anchors for slot in required):
            return vision.Page(tuple(row for _,row in anchors.values()))
    if strict and (anchors or partial):
        missing=next(i for i,key in enumerate(required) if key not in anchors)
        raise _Incomplete(_ENTRY_REGIONS[missing],matches=sum(k in anchors for k in required),expected_marks=len(required),
                          title_found="name" in anchors,target_valid="enter" in anchors)
    return None


def _marked_price(frame,*,strict,number=None):
    """同屏消耗整行和独立数字不能互相矛盾。附近掉落数量不能替代其他行已经标出的单价。"""
    from modules.dungeon import locating
    from modules.dungeon.repeat.supplies import PriceConflict
    # 与公共 entry_price 保持相同的说明取景。整行移到边界时，左方还需保留说明和图标。
    l,t,r,b=_PRICE_WIDE
    line=(l-4*(b-t),t,r,b)
    rows=[item for item in vision.measured_labels(frame,line)
          if item.text.startswith(("消耗:","消耗：")) and item.confidence>=.60]
    if len(rows)>1:
        if strict:
            raise _Conflict("周本选阶出现多条消耗说明，未确定唯一单价")
        return None
    # local_value 已从实测边界重复读全时复用同帧检测，不拿第二次识别的缺字否决首份完整证据。
    if number is not None:
        found=[v for v in vision.measured_labels(frame,(1686,911,1750,955))
               if re.fullmatch(r"[0-9]{1,4}",vision.decimal_text(v.text))]
        digits=found[0] if len(found)==1 and vision.decimal_text(found[0].text)==number else None
        if rows:
            label=rows[0]
            text=vision.decimal_text(label.text)
            amount=re.search(r"([0-9]+)$",text)
            if amount and amount[1]!=number:
                if strict:
                    raise _Conflict("周本选阶的实测消耗说明与独立单价不符")
                return None
            if (digits and digits.x>label.x and not re.search(r"[0-9]",text[:amount.start()] if amount else text)
                    and max(label.bounds[1],digits.bounds[1])<min(label.bounds[3],digits.bounds[3])):
                return number
        else:
            # 说明暂缺时按实测按钮右上方同栏补证。原始两框中心差约 (51,-56)，不直接点框心。
            button=_button_label(frame,"进入历练",_ENTRY_REGIONS[2])
            if (button and digits and digits.bounds[3]<=button.bounds[1]
                    and position.near(digits.x,digits.y,button.x+51,button.y-56)):
                return number
    if not rows:
        return None
    try:
        # 合框与分框均按本帧实际行复读，不按 60 筛选。冲突时不能沿用原数字框。
        actual=locating.entry_price(frame,_PRICE,_PRICE_WIDE)
    except PriceConflict as error:
        if strict:
            raise _Conflict("周本费用行和独立数字框不同") from error
        return None
    if number is not None and actual is not None and number!=actual:
        if strict:
            raise _Conflict("周本选阶单价与实测消耗行不一致")
        return None
    return actual


def _entry_reading(frame,name,tier,*,strict,entering=False,preview=False):
    """重定位或入场须重新核实实际选中行。预览不提交，临按始终复核本次报价。"""
    page=entry_page(frame,name,strict=strict)
    state=tiers.inspect(frame,page,name,requested=tier or 0)
    if not state and page and any(item.sample is not None for item in page.labels):
        # 快读与实测可能在中点、分框处不同。交回同帧实测标题，不能一直重复首个固定框。
        measured=entry_page(frame,name,strict=strict,measured_only=True)
        if measured:
            # 新框不能推翻首读的完整阶数。周次另按实测边界核实，不能让快读漏字否决。
            def title(view):
                return next(item.text.replace("·","") for item in view.labels if item.text.endswith(tiers.LEVELS))
            counts=_seen_counts(page)+_seen_counts(measured)
            if title(measured)!=title(page) or len(set(counts))>1:
                if strict:
                    raise _Conflict("周本选阶实测阶数或次数与原读数冲突")
                return None
            page=measured
            state=tiers.inspect(frame,page,name,requested=tier or 0)
    if not state:
        if strict and page is not None:
            raise _Incomplete(_ENTRY_REGIONS[1],title_found=True,marker_found=False)
        return None
    if tier is not None and state.selected!=tier:
        if strict:
            raise _Conflict("已核实的周本等阶与本次目标不符")
        return None
    return _entry_fields(frame,page,name,state.selected,strict=strict,quote=entering or not preview,entering=entering)


def _seen_counts(page):
    return [count for item in page.labels if _complete_line(item,_ENTRY_REGIONS[3])
            and (count:=_remaining((item.text,item.confidence))) is not None]


def _entry_price(frame,*,strict):
    """仅用当前选阶图核实数字和精力标记。明确冲突与暂缺价签分开处理。"""
    price=vision.local_value(frame,(_PRICE,_PRICE_WIDE,(1690,912,1747,955),(1686,915,1750,953)),
                             r"[0-9]{1,4}",min_score=.60,agree=2,require_bounds=True)
    if price in (None,str(PRICE)):
        price=_marked_price(frame,strict=strict,number=price)
    if strict and price not in (None,str(PRICE)):
        raise _Conflict("周本选阶单价与本次授权不符")
    return price


def _entry_fields(frame,page,name,tier,*,strict,quote,entering=False):
    """选阶或回执已认清原关阶数。只在即将挑战时核价，缺周次或余额不能产生业务读数。"""
    from modules.management.energy import energy
    counts=_seen_counts(page)
    # 快读只判页。次数、余额、价格均需实测完整边界，不能用相同的窄框残片决定入场或结清。
    word=vision.local_value(frame,(_COUNT_CHECK,_COUNT_WIDE,(16,91,292,146),(20,87,286,147)),
                            r"本周可收取奖励次数[:：]?[0-9]+/[0-9]+",min_score=.76,agree=2,require_bounds=True)
    count=re.fullmatch(_COUNT_TEXT,word) if word else None
    check_count=int(count[1]) if count else None
    if strict and word and not count:
        raise _Conflict("周本次数或分母已超出本周三次的范围")
    whole_price=_entry_price(frame,strict=strict) if quote else None
    if whole_price not in (None,str(PRICE)):
        return None
    balance=_full_energy(frame,(*energy.ENTRY_BALANCE,*_ENTRY_AMOUNTS),.80,strict=strict)
    if strict and check_count is not None and any(n is not None and n!=check_count for n in counts):
        raise _Conflict("本周收取次数两处读数冲突，未使用该报价")
    count_ok=check_count is not None and (not counts or counts==[check_count])
    if not count_ok or quote and whole_price!=str(PRICE) or balance is None:
        if strict:
            missing=_COUNT if not count_ok else (_PRICE_WIDE if quote and whole_price is None else _ENTRY_AMOUNTS[0])
            raise _Incomplete(missing,title_found=True,marker_found=count_ok,
                              quote_read=whole_price==str(PRICE),wallet_read=balance is not None)
        return None
    if entering:
        button=_button_label(frame,"进入历练",_ENTRY_REGIONS[2])
        if button is None:
            if strict:
                raise _Incomplete(_ENTRY_REGIONS[2],title_found=True,target_valid=False)
            return None
        _clear_start(frame,_ENTRY_REGIONS[2])
        page=vision.Page(tuple(button if item.text=="进入历练" else item for item in page.labels))
    return Entry(name,tier,check_count,balance),page


def inspect(frame,name,*,tier=None):
    """临按看护只读当前帧，不等待，不用其他帧补足不完整的报价。"""
    result=_entry_reading(frame,name,tier,strict=False)
    return result[0] if result else None


def wait_entry(ctx,name,*,initial=None,loading=False):
    """原位先核这一帧，过场按原窗口补读。纯导航与退出不预读次数、余额或下一单费用。"""
    page,frame=_read_stage(ctx,lambda image:entry_page(image,name,strict=True),
                           expected="关卡列表",deadline=retrying.static_window(ctx),
                           settle=16 if loading else 1,initial=initial,
                           relocate=lambda image:entry_page(image,name,strict=True,measured_only=True))
    if page is None:
        raise menu_recovery.Unreadable("未核实"+name+"的同名选阶页，未进入历练")
    clicks.confirm(ctx,frame=frame)
    return page,frame


def settled_exit_page(ctx,frame):
    """只读上一场已结清的同名同阶双标题及中间遮挡。此判据不能用于选阶、进入或任何费用。"""
    back=vars(ctx).get("_case_leave")
    if not back:
        return None
    entry,token,game,epoch,before=back
    if (ctx.task_id!="case_run" or entry is not vars(ctx).get("_case_recheck")
            or token is not vars(ctx).get("_case_received") or not vars(ctx).get("_case_exited")
            or vars(ctx).get("case_started") or vars(ctx).get("_payment") is not None
            or vars(ctx).get("_tier_choice") or vars(ctx).get("_dungeon_entry") is not None
            or ctx.delivered!=before or not ctx.same_window_after_shift(game,epoch)
            or token.owner!=ctx.ledger.owner or ctx.run_record.pending):
        raise _Conflict("周本结清后原场、窗口或送达已变化，回读实际后继")
    page=entry_page(frame,entry.name,settled=True,measured_only=True)
    if page is None:
        return None
    if not any(tiers._matches((t.text,t.confidence),entry.name,entry.tier)
               and _complete_line(t,_ENTRY_REGIONS[1]) for t in page.labels):
        raise _Conflict("结清返回页已不在本场原关原阶，保留当前页面")
    _check_notice(vision.sections(frame,(_NOTICE,)))
    return page


def _leave_settled(ctx,name):
    """run 已核清本场。封存这一次 Esc 所属的原单，仅在按下前有效。"""
    from modules.combat import lineup
    state=vars(ctx).get("_case_recheck")
    token=vars(ctx).get("_case_received")
    if (not isinstance(state,Entry) or state.name!=name or token is None
            or ctx.ledger.pending() or vars(ctx).get("_case_leave") is not None):
        raise _Conflict("缺少本次周本的结清回执，不发送返回")
    ctx._case_leave=(state,token,ctx.game,ctx.focus_epoch,ctx.delivered)
    try:
        page,frame=_read_stage(ctx,lambda image:settled_exit_page(ctx,image),expected="关卡列表",
                               deadline=retrying.static_window(ctx),initial=_recent(ctx))
        if page is None:
            raise menu_recovery.Unreadable("周本已核账，原关选阶暂未读清，未发返回")
        ctx.phase="material_enter"
        ctx._tier_read=(frame,page)
        ctx.key("esc")
        ctx.log("周本已结清 · 仅核同名同阶与遮挡，返回历练列表或城市")
    finally:
        ctx._case_leave=None
        ctx._tier_read=None
    return lineup.case_exit_result(ctx)


def return_from_preview(ctx,name,page,frame,*,settled=False):
    """原导航层负责跨页看护，周本只在明确回到菜单、城市或历练列表后确认结果。"""
    from modules.combat import lineup
    from modules.session.navigation import field
    try:
        result,image=(_leave_settled(ctx,name) if settled else lineup.leave_preview(ctx,name,page,frame))
    except RuntimeError as error:
        clicks.failed(ctx,"weekly",error=error,action="退出")
        raise
    if result is not None and image is not None and (result.world() or result.main_menu() or field.target(result,"agenda_back")):
        clicks.confirm(ctx,frame=image)
    else:
        clicks.failed(ctx,"wrong_view",frame=image,action="退出")
        raise RuntimeError("未确认周本选阶返回的目标页面，未补按返回")
    return result,image


def select(ctx,name,tier,*,preview):
    """只对导航纠错。选阶后的同步独立留在原页，不能因核号时移窗重放选阶。"""
    def choose():
        page,frame=_selection_page(ctx,name,tier,preview=preview)
        return _choose_tier(ctx,name,tier,page,frame)
    chosen,frame=menu_recovery.route(ctx,choose,stage=name)
    with _read_budget(ctx):
        return observe_entry(ctx,name,chosen,frame,preview=preview)


def _selection_page(ctx,name,tier,*,preview):
    """只导航到同名选阶页。此处尚未决定是否需要换阶或入场。"""
    if name not in NAMES:
        raise ValueError("请选择重案回顾中的一个周本")
    tiers.validate(tier)
    ctx.phase="material_list"
    # 从备战返回时标题会先于页面动画出现。先核对这一张已知布局，避免全屏描述混入副本名。
    frame=duel.sample(ctx)
    try:
        page=entry_page(frame,name)
    except vision.TimedOverlay as error:
        incidents.signal(ctx,"read",frame=frame,error=error,expected="关卡列表")
        page=None
    verified=page is not None
    if not verified:
        try:
            page,frame=panels.start(ctx)
        except RuntimeError as error:
            clicks.failed(ctx,"weekly",error=error,expected="关卡列表")
            raise
    if page.has("进入历练"):
        if any(t.text in NAMES and t.text!=name and _complete_line(t,_ENTRY_REGIONS[0]) for t in page.labels):
            clicks.failed(ctx,"weekly",frame=frame,expected="关卡列表")
            raise RuntimeError("当前选阶页与本次周本不符，未切换")
        if not verified:
            page,frame=wait_entry(ctx,name,initial=frame)
        else:
            clicks.confirm(ctx,frame=frame)
        if not preview and not combat.confirmed(ctx):
            page,frame=return_from_preview(ctx,name,page,frame)
    if not page.has("进入历练"):
        try:
            materials._list(ctx,name,page,frame,preview)
        except RuntimeError as error:
            clicks.failed(ctx,"weekly",error=error,expected="关卡列表")
            raise
        page,frame=wait_entry(ctx,name,loading=True)
    ctx.phase="material_enter"
    return page,frame


def _choose_tier(ctx,name,tier,page,frame):
    """仅在需要按指定档挑战或用户手动选阶时调用，最高档沿用完整开放状态判据。"""
    try:
        page,frame,chosen=tiers.select(ctx,name,tier,page,frame)
    except RuntimeError as error:
        clicks.failed(ctx,"weekly",error=error,expected="关卡列表")
        raise
    return chosen,frame


def _current_entry(ctx,name,frame):
    """看原关实际高亮档、周次数和精力，不点档位，不要求目标档已开放或下一单价签。"""
    with _read_budget(ctx):
        read,image=_read_stage(ctx,lambda fresh:_entry_reading(fresh,name,None,strict=True,preview=True),
                               expected="关卡列表",deadline=retrying.static_window(ctx),
                               initial=frame if frame is _recent(ctx) else None)
    if not read:
        raise menu_recovery.Unreadable("原页尚未核清周次数和精力，未切换档位")
    return read[0],read[1],image


def plan_page(ctx,name,tier,*,prepare):
    """仅供首场决定是否开战。尚未触发选阶通知，读数不得直接用于点击。"""
    # 周次和体力尚未实读，不能依据上次记录修改游戏设置。已简化的快速模式只确认一次。
    # 经典和配队未就绪时，外层在实读确认本关确有份额后才进入正式场次。
    if prepare and not combat.precise(ctx) and vars(ctx).get("_menu_owner"):
        menu_recovery.route(ctx,lambda:panels._open_battle(ctx,inspect_only=True))
    _,frame=menu_recovery.route(ctx,lambda:_selection_page(ctx,name,tier,preview=True),stage=name)
    return _current_entry(ctx,name,frame)


def plan_selection(ctx,probe,requested):
    """requested 为 None 时只登记实际档，0 仍表示最高已解锁。仅最终画面上报一次。"""
    entry,page,frame=probe
    chosen=entry.tier
    if requested is not None and requested!=chosen:
        recent=_recent(ctx)
        if frame is not recent:
            page,frame=wait_entry(ctx,entry.name,initial=recent)
        chosen,frame=_choose_tier(ctx,entry.name,requested,page,frame)
    with _read_budget(ctx):
        return observe_entry(ctx,entry.name,chosen,frame,preview=True,probe=probe)


def practice_target(ctx):
    """无奖励战斗只接手已在场的指定首领。没有选阶、开战、付费或事后领用的权限。"""
    data=vars(ctx)
    name=data.get("practice_stage")
    if (data.get("task_id")!="case_practice" or name not in NAMES or ctx.paid or ctx.claim_attempted
            or any(data.get(k) is not None for k in ("case_entry","case_order","last_dungeon",
                   "_dungeon_entry","_reward_quote","_payment","_reward_delivery","_monthly"))
            or data.get("_sent") or data.get("_reward_opened")):
        return None
    return name


_BOSS_PUNCT=str.maketrans("","","“”‘’「」『』﹁﹂\"'· ")


def in_battle(frame,name,*,strict=False):
    """只认原关首领、击败目标与非零倒计时。窄框被描边截断时同帧扩边，不沿用旧目标。"""
    target=BOSSES.get(name)
    if frame is None or not target:
        return False
    timer=False
    objective_seen=boss_seen=False
    # 对应 duel 的上方倒计时、左侧任务行、头顶首领栏。外框只扩到相邻行之前。
    for boxes in ((duel.CLOCK,(74,252,223,288),duel.BOSS),
                  ((911,141,1034,207),(64,240,260,301),(868,15,1054,76))):
        # 保留倒计时与异关否决原有的弱读线索，认定本场的两处文字则与实测复查同分。
        (clock,clock_score),(objective,goal_score),(boss,boss_score)=vision.words_at(frame,*boxes)
        clock=clock.replace("：",":") if clock_score>=.52 else ""
        if re.fullmatch(r"0[0-9]:[0-5][0-9][.．:][0-9]{2}",clock):
            if not any(ch in "123456789" for ch in clock):
                return False
            timer=True
        # “生”与“死”的引号可能分落在词内，首领栏与左侧目标须按同一规则清理。
        actual=boss.translate(_BOSS_PUNCT)
        objective=objective.translate(_BOSS_PUNCT)
        if boss_score>=.52 and actual in BOSSES.values():
            if actual!=target:
                if strict and goal_score>=.52 and objective.startswith("击败") and actual in objective:
                    raise _Conflict("当前限时目标与本次周本首领不符，未接管战斗")
                return False
            boss_seen=boss_seen or vision.PAGE_SCORE<boss_score<=1
        if goal_score>=.52 and objective.startswith("击败"):
            if any(other!=target and other in objective for other in BOSSES.values()):
                return False
            objective_seen=objective_seen or (target in objective and vision.PAGE_SCORE<goal_score<=1)
        if timer and objective_seen and boss_seen:
            return True
    # 目标和首领可能各自离开首框。按实际文字完整定位，不用另一帧或相邻计时器补齐。
    if not boss_seen:
        names=tuple(text for name in BOSSES.values() for text in (name,"“"+name+"”",'"'+name+'"'))+(
            "“生”与“死”",'"生"与"死"', "「生」与「死」")
        label=arrival.scene_label(frame,names,duel.BOSS)
        if label is not None and label.text.translate(_BOSS_PUNCT)!=target:
            if strict:
                raise _Conflict("实测首领与本次重案不符")
            return False
        boss_seen=label is not None
    if not objective_seen:
        goals=tuple("击败"+word for name in BOSSES.values()
                    for word in (name,"“"+name+"”",'"'+name+'"'))
        goals+=("击败“生”与“死”",'击败"生"与"死"',"击败「生」与「死」")
        goal=arrival.scene_label(frame,goals,duel.OBJECTIVE)
        if goal is not None and target not in goal.text.translate(_BOSS_PUNCT):
            if strict:
                raise _Conflict("实测击败目标与本次重案不符")
            return False
        objective_seen=goal is not None
    if not timer and (objective_seen or boss_seen):
        clock=vision.local_value(frame,(duel.CLOCK,(917,149,1027,199),(911,141,1034,207)),
                                 r"0[0-9][:：][0-5][0-9][.．:：][0-9]{2}",min_score=.52,agree=2)
        timer=bool(clock and any(ch in "123456789" for ch in clock))
    if timer and objective_seen and boss_seen:
        return True
    if strict and (timer or objective_seen or boss_seen):
        missing=duel.BOSS if not boss_seen else ((74,252,223,288) if not objective_seen else duel.CLOCK)
        raise _Incomplete(missing,title_found=boss_seen,marker_found=objective_seen,
                          matches=sum((timer,objective_seen,boss_seen)),expected_marks=3)
    return False


def _two_crops(frame,text,primary,extra):
    """同一目标的两个不同裁切读全即通过，不要求它们正好落在预设的同一对里。"""
    matches=0
    for boxes in (primary,extra):
        matches+=sum(word==text and vision.PAGE_SCORE<score<=1 for word,score in vision.words_at(frame,*boxes))
        if matches>=2:
            return True
    # 原框不能证明完整文字时，实际框与从该框重新裁切的结果必须一致。
    row=arrival.scene_label(frame,(text,),primary[0])
    if row is None:
        return False
    l,t,r,b=row.bounds
    padded=(max(0,l-3),max(0,t-3),min(1920,r+3),min(1080,b+3))
    crops=vision.words_at(frame,(l-1,t-1,r+1,b+1),padded)
    if any(word==text and vision.PAGE_SCORE<score<=1 for word,score in crops):
        return True
    # 实测行可能已用 v6 补过。第二份只复读不同的留白框，不重复计算同一字框的缓存。
    word,score=vision.ocr_review.reconsider(frame,padded,crops[1],names=(text,),minimum=arrival.SCENE_MIN)
    return word==text and vision.PAGE_SCORE<score<=1


@_same_frame
def completed(frame):
    """只认同一帧两个局部框的完整胜利标题，战斗目标消失不算胜利。"""
    if frame is None:
        return False
    # 左侧任务行沿用四个原裁框。额外上下各给约半行边距，仍只覆盖这一条标题。
    return _two_crops(frame,"历练完成",((73,252,170,291),(76,256,166,285)),
                      ((77,253,168,289),(70,249,175,293),(65,239,182,300),(68,243,178,297)))


def practice_exit_ready(ctx,frame):
    """无奖励周本胜场只可按 Esc 查看离场询问。正式掉落、未完成战斗及已有弹窗均不适用。"""
    if (not practice_target(ctx) or frame is None or not completed(frame)
            or vars(ctx).get("_practice_exit_sent") or possible_prompt(frame) or prompt(frame)
            or not vision.clear_frame(frame)):
        return False
    # 国服 1080p 胜场左上退出图标下方的 Esc 键帽。两次不同裁切都要读全。
    if not _two_crops(frame,"Esc",((48,80,97,107),(51,81,91,103)),
                      ((43,75,102,113),(46,77,98,110))):
        return False
    overlay=vision.sections(frame,(position.expand((692,368,1435,708)),)).safe()
    return not overlay.has("确认","是否","奖励","消耗","退出","暂停","取消","战斗","复苏")


@_same_frame
def light(frame):
    """在周本完成画面查找白蓝色横环。返回唯一目标的中心和宽度，遮挡或歧义时继续观察。"""
    if frame is None:
        return None
    # 国服 1080p 实机，远景横环宽约 150，中央落点随俯仰在 360 到 495 之间。
    # 先分出悬空白蓝区域。第三场镜头偏高，光环下半截超出旧的 507 行，需要留出两翼与光晕。
    return _ring(frame,position.expand((35,115,1885,674)))


def _far_ring(blue,green,red,cx,cy):
    """只补查远处的小白蓝亮芯。用原图双翼、弧内暗隙和上下交叉区别亮点、火光和地面反射。"""
    # cd29934c 帧 1113、1297、1425 的可见翼展约 52～85，帽沿会截去一翼外端。
    # 沿已找到的亮芯取一小块，亮芯须实见。帽檐全挡、只有一翼或只有倒影时不推算环心。
    x0,y0=cx-48,cy-20
    if x0<0 or y0<0 or cx+49>green.shape[1] or cy+21>green.shape[0]:
        return None
    b,g,r=(channel[y0:cy+21,x0:cx+49] for channel in (blue,green,red))
    # 原来的亮芯门槛只在交叉点附近用，外围淡蓝弧在动效低谷可能达不到白芯亮度。
    ys,xs=np.nonzero((b>=g)&(b>=r)&(g>215)&(r>170))
    inside=(abs(xs-48)<=16)&(abs(ys-20)<=12)
    if inside.sum()<10:
        return None
    x,y=int(np.median(xs[inside])),int(np.median(ys[inside]))
    if not 10<=y<=30:
        return None
    # 弱翼只用于复核亮芯两侧的细弧，不单独产生候选。保留原色差，用约八成亮度找外翼。
    cold=(b>159)&(g>148)&(r>136)&(b>r+5)
    axis=cold[y-10:y+11,x-7:x+8]
    if not axis[:5].any() or not axis[-5:].any():
        return None
    band=np.where(cold,g,0)
    upper=band[y-9:y-1].max(axis=0)
    lower=band[y+2:y+10].max(axis=0)
    middle=g[y-2:y+3].min(axis=0)
    # 至少一翼有可分辨的上下两条弧，另一翼虽可被帽沿遮短，仍须在同一高度有横向延伸。
    hollow=(np.minimum(upper,lower)>middle+5)
    rows=band[y-8:y+9].max(axis=0)
    left=np.flatnonzero(rows[:x-8])
    right=np.flatnonzero(rows[x+9:])+x+9
    if (len(left)<6 or len(right)<6 or max(hollow[left].sum(),hollow[right].sum())<4
            or right[-1]-left[0]<32):
        return None
    # 宽度与普通分支使用同一尺度，包含 19 像素膨胀核两边各 9，实测弧宽不补猜遮住的部分。
    return x0+x,y0+y,int(right[-1]-left[0])+19


def _ring(frame,area):
    """扩区边缘只是搜索边界。横环压到取景下沿时，补看真实下缘，中心仍按原范围核对。"""
    left,top,right,bottom=area
    view=frame[top:bottom,left:right].astype(np.int16)
    blue,green,red=cv2.split(view)
    mask=((blue>199)&(green>185)&(red>170)&(blue>red+5)).astype(np.uint8)
    # 人物和横环都可能移出旧位置。保留原像素，靠亮芯、两翼和完整轮廓排除衣袖。
    shapes=cv2.connectedComponentsWithStats(cv2.dilate(mask,np.ones((11,19),np.uint8)))[2][1:]
    found=[]
    for x,y,w,h,_ in shapes:
        regular=80<=w<=950 and h>=28 and w>=h*.78
        # 19×11 膨胀前，远环严格白蓝掩码有时仅留下中间的交叉点。小区域只作为局部复核种子。
        far=30<=w<155 and 16<=h<100
        if not (regular or far):
            continue
        ys,xs=np.nonzero(mask[y:y+h,x:x+w])
        regular=regular and len(xs)>=425
        if not regular and (not far or len(xs)<40):
            continue
        cx,cy=x+int(np.median(xs)),y+int(np.median(ys))
        px,py=int(cx)+left,int(cy)+top
        # 远处的观众席和拱窗会发蓝光，过高的小亮块不应带路。远端贴边时继续转到能看全再判断。
        # 粗色块的中位点可能被遮挡拉偏。只有常规轮廓直接使用此点，远环最终核实实际亮芯。
        regular=regular and position.inside(px,py,(155,245 if w<515 else 115,1795,608))
        if not regular and not far:
            continue
        if y+h>=view.shape[0] and bottom<frame.shape[0]:
            # 只对已有足量蓝白笔画的边界候选补看一次，不能把裁断的宽度当作前进距离。
            return _ring(frame,(left,top,right,frame.shape[0]))
        if x==0 or x+w>=view.shape[1] or y==0 or y+h>=view.shape[0]:
            continue
        # 先核对横环交叉点的亮芯。下面的镜面、上面的天窗都不能只凭一片亮色入选。
        central=green[max(0,cy-16):cy+17,max(0,cx-28):cx+29]
        regular=regular and (central>215).sum()>=40
        if regular and (py>455+position.RADIUS or position.inside(px,py,(454,303,800,674))):
            # 在常规视野外和可能有衣袖的位置加查横向两翼、亮芯及完整下缘。实测第三场远景中心 (901,495)，
            # 光翼从中心向左右延伸约 70 像素。排除水面一字形反光和只有单边的衣袖。
            span=max(13,int(w)//7)
            if (w<h*1.10 or (central>229).sum()<10
                    or (xs+int(x)<cx-span).sum()<30 or (xs+int(x)>cx+span).sum()<30):
                regular=False
        if regular:
            found.append((px,py,int(w)))
        elif far:
            target=_far_ring(blue,green,red,int(cx),int(cy))
            if target:
                a,b,width=target
                if position.inside(a+left,b+top,(155,360,1795,495)):
                    found.append((a+left,b+top,width))
    # 只排除同一光环正下方、宽度不足六成的窄倒影。其余多候选交给转镜继续区分。
    found.sort(key=lambda item:item[1])
    if len(found)>1:
        x,y,w=found[0]
        if all(abs(a-x)<w*.20 and b>y+65 and c<w*.60 for a,b,c in found[1:]):
            return found[0]
    return found[0] if len(found)==1 else None


_INTERACT=(1051,540,1153,590)
_KEY=(935,554,956,575)


def _reward_line(frame):
    """先配对唯一实测键帽，再核对整列。只允许排除实际落在该键帽上的一个 F 字。"""
    page=vision.sections(frame,(vision.text_area((915,474,1515,700)),)).safe()
    choices=[row for row in page.labels if row.text=="领取奖励" and _complete_line(row,_INTERACT)
             and row.bounds is not None]
    if len(choices)!=1 or page.blocking_notice():
        return None
    row=choices[0]
    key=_key_center(frame,row)
    if key is None:
        return None
    # 将 OCR 的 F 与实测键帽矩形按重叠核对。文字框多一点留白不能改变实际笔画所属。
    def on_key(item):
        if not item.bounds:
            return False
        l,t,r,b=item.bounds
        x,y=key
        return (min(r,x+11)-max(l,x-10)>min(21,r-l)/2
                and min(b,y+11)-max(t,y-10)>min(21,b-t)/2)
    letters=[item for item in page.labels if on_key(item) or _point(item,key) is not None]
    if len(letters)>1:
        return None
    letter=letters[0] if letters else None
    if letter and (letter.text!="F" or not on_key(letter)):
        return None
    if any(other is not row and other is not letter and ("领取奖励" in other.text or
           row.x-107<other.x<row.x+413 and row.y-90<=other.y<row.y+141) for other in page.labels):
        return None
    return row


def _key_center(frame,row):
    """找实测文字左边的独立键帽。每个候选仍看原 21×21 黑底、金色笔画和同行关系。"""
    # 取景多留字形边距，仍按原 _KEY 核中心。键帽必须与实际文字同行，不能从相邻交互借键。
    left,top,right,bottom=vision.text_area(_KEY)
    l,t,_,b=row.bounds
    right=min(right,l)
    # 笔画中心与 OCR 行框可能轻微错开，取足整个键帽后再核纵向重叠。
    top=max(top,t-21)
    bottom=min(bottom,b+21)
    if bottom-top<21 or right-left<21:
        return None
    band=frame[top:bottom,left:right]
    ink=(band[:,:,2]>=146).astype(np.uint8)
    glyphs=cv2.connectedComponentsWithStats(ink)[2][1:]
    caps=[]
    for x,y,w,h,area in glyphs:
        # 与提前松手的 beacon._stop_strip 同一键帽字形尺度，排除大片火花和白墙。
        if not (3<=w<=18 and 6<=h<=21 and 5<=area<w*h*.85):
            continue
        cx,cy=left+int(x+w//2),top+int(y+h//2)
        if (not position.inside(cx,cy,_KEY)
                or min(b,cy+11)-max(t,cy-10)<min(21,b-t)/2):
            continue
        cap=frame[cy-10:cy+11,cx-10:cx+11]
        if (cap.mean(2)<80).mean()>=.45 and (cap[:,:,2]>=146).sum()>=5:
            caps.append((int(area),cx,cy))
    # 分离的笔画只允许属于一个键帽，返回其中最大的实测笔画中心。
    if (not caps or max(x for _,x,_ in caps)-min(x for _,x,_ in caps)>=21
            or max(y for _,_,y in caps)-min(y for _,_,y in caps)>=21):
        return None
    return max(caps)[1:]


def prompt(frame):
    """整栏已经核实的实测交互也满足本帧停步判据。按 F 前仍需核实最新图的唯一键帽和整栏。"""
    verified=getattr(_VISUAL,"interaction",None)
    return bool(frame is not None and not frame.flags.writeable and verified and verified() is frame) or _prompt_hint(frame)


@_same_frame
def _prompt_hint(frame):
    """整行快读或全局范围内的唯一实测标签都只允许停步。"""
    from modules.dungeon.repeat import beacon
    if frame is None:
        return False
    if beacon.reward_text(frame,arrival.SCENE_MIN):
        return True
    # 公共提前松键只检测键帽和标签一起移动的情形。文字单独移位仍须在完整区域核对。
    row=arrival.scene_label(frame,("领取奖励",),_INTERACT)
    return bool(row and beacon.reward_text(frame,arrival.SCENE_MIN,target=row))


@_same_frame
def possible_prompt(frame):
    """残字只触发等待，不靠相同位移的键帽筛掉独立移动的交互文字。"""
    if frame is None:
        return False
    from modules.dungeon.repeat import beacon
    # 字形只作为停步线索。若同步快读未命中，核实该行自己左边的键帽，避免无关正文触发停步。
    page=vision.Page(vision.measured_labels(frame,_INTERACT)).safe()
    hints=[row for row in page.labels if any(word in row.text for word in ("领取","奖励","离开","退出","确认"))]
    return bool(hints and (beacon._key_visible(frame) or any(_key_center(frame,row) for row in hints)))


def _active_field(ctx):
    """验证控制器和当前胜场。只允许同号、原场、还没有打开报价的战后定位。"""
    entry=vars(ctx).get("case_entry")
    return bool(isinstance(entry,Entry) and ctx.task_id=="case_run" and ctx.paid
                and vars(ctx).get("case_started") and vars(ctx).get("last_dungeon")== (entry.name,entry.tier)
                and not ctx.claim_attempted and not vars(ctx).get("_payment") and not vars(ctx).get("_reward_opened")
                and ctx.energy_session.key and ctx.energy_session.key==ctx.ledger.owner)


def _on_field(ctx,frame):
    """临按看护仅核对本场绑定和当前帧的完成标题。"""
    return frame is not None and _active_field(ctx) and completed(frame)


def can_scan(ctx,frame):
    """复读原场和交互条。有交互提示、报价或遮挡时不转动。"""
    return _on_field(ctx,frame) and not prompt(frame) and not possible_prompt(frame)


def close_view(ctx,frame):
    """确认仍在光环近处。交互栏已经出现，或角色处于近距亮芯附近时，才有可回退的参照。"""
    if not _on_field(ctx,frame):
        return False
    if prompt(frame):
        return interaction(frame)
    target=light(frame)
    return bool(target and abs(target[0]-925)<=185 and target[2]>=210 and not possible_prompt(frame))


def carpet_axis(frame):
    """在移动后的红毯上找三条以上同轴色带。只辅助转镜，不授权前进或交互。"""
    left,top,right,bottom=position.expand((30,660,1890,909))
    b,g,r=cv2.split(frame[top:bottom,left:right].astype(np.int16))
    floor=((r-g>=10)&(r-b>=-6)&(r>21)&(g<62)&(b<110)).astype(np.uint8)
    # 一次计算所有纵移的九行投票，避免每个候选重扫整帧。横向连续段覆盖完整扩展区。
    votes=cv2.boxFilter(floor,cv2.CV_16U,(1,9),normalize=False)
    rows=cv2.morphologyEx((votes>=5).astype(np.uint8),cv2.MORPH_CLOSE,np.ones((1,12),np.uint8))
    edges=np.diff(np.pad(rows.astype(np.int8),((0,0),(1,1))),axis=1)
    yy,starts=np.nonzero(edges==1)
    ends=np.nonzero(edges==-1)[1]
    bands={}
    for idx in np.flatnonzero((ends-starts>=118)&(ends-starts<=1550)):
        width=int(ends[idx]-starts[idx])
        middle=left+int(starts[idx])+width//2
        y=top+int(yy[idx])-4
        bands.setdefault(y,[]).append((width,middle))

    def axis(offset):
        strip=[]
        for y in (660,715,800,900):
            runs=sorted(bands.get(y+offset,()),reverse=True)
            if runs and (len(runs)==1 or runs[1][0]<runs[0][0]*.56):
                strip.append((y,*runs[0]))
        if len(strip)<3:
            return None
        y0,w0,x0=strip[0]
        y1,w1,x1=strip[-1]
        if w1<1.22*w0 or any(n[1]<p[1]*.76 or abs(n[2]-p[2])>230 for p,n in zip(strip,strip[1:])):
            return None
        slope=(x1-x0)/(y1-y0)
        if abs(slope)>1.6 or any(abs(x-(x0+slope*(y-y0)))>96 for y,_,x in strip):
            return None
        aim=round(x0+slope*(570-y0))
        return aim if position.inside(aim,570+offset,(125,570,1795,570)) else None

    aims=[aim for dy in range(-position.RADIUS,position.RADIUS+1) if (aim:=axis(dy)) is not None]
    if not aims or max(aims)-min(aims)>position.RADIUS:
        return None
    return int(np.median(aims))


def _near(a,b):
    """两张新图的唯一亮芯需同属一环。两个方向独立含端点，宽度比例仍须排除倒影。"""
    if not a or not b or min(a[2],b[2])<=0:
        return False
    return position.near(a[0],a[1],b[0],b[1]) and min(a[2],b[2])>=.55*max(a[2],b[2])


def _aligned(marker):
    """沿用走动看护的可前进方向。925 是第三人称前进轴，160 是转向带，不是定位误差。"""
    return abs(marker[0]-925)<=160


def check_turn(ctx,frame,previous=None):
    """每六段用看护的新图判断是否停转。previous 为空时原地搜索，否则仅用原环心判断越线。"""
    if not _on_field(ctx,frame):
        raise SeekChanged("周本完成标志或原场有变化，重新定位")
    if prompt(frame):
        if interaction(frame):
            raise RewardInView("已出现唯一领奖交互，停止转镜")
        raise SeekChanged("周本交互栏未读全，重新定位")
    if possible_prompt(frame):
        raise SeekChanged("周本视角出现待核提示，停止转镜")
    marker=light(frame)
    if previous is not None and not marker:
        raise SeekChanged("微调时原光环暂时消失，停止旧方向转镜")
    if marker and (previous is None or _aligned(marker) or (previous[0]-925)*(marker[0]-925)<0):
        raise RewardInView("光环入画、对准或越过中线，停止剩余转镜")


def _seek_changed(ctx,error,*,interact=False):
    """看护已在撤权前提交判定帧。业务只补充同一异常携带的原图，不拿下一帧或旧业务图代替。"""
    if isinstance(error,RewardInView):
        record_reward(ctx,"rw_recheck")
        return
    from modules.recovery import failure_scene
    frame=getattr(error,"frame",None)
    if frame is None:
        frame=getattr(error.__cause__,"frame",None)
    # 看护已留首报且无原图需补交时，不把同一异常再报成关卡不符。交互仍沿用原单核对。
    note=failure_scene.recorded(error)
    if interact or frame is not None or not note or note.run is not getattr(ctx.run_record,"_scene_run",None):
        incidents.signal(ctx,"weekly" if frame is None else "motion",frame=frame,error=error,expected="领取",
                         action="交互" if interact else "自动导航",target_valid=False,can_repeat=False)
    record_reward(ctx,"rw_focus" if isinstance(error,SeekRefocus) else "rw_recheck")


@dataclass
class Route:
    """一场胜利的寻路进度。输入为创建时的控制器，单场内共享原点、搜索方向和实际靠近次数。"""
    ctx:object

    def __post_init__(self):
        """记录焦点和本场时限。首次靠近、短暂丢标与改向不创建新的任务。"""
        self.game=self.ctx.game
        self.epoch=self.ctx.focus_epoch
        self.waited=self.ctx.focus_waited
        self.deadline=time.monotonic()+230
        self.scans=self.steps=self.turns=self.missing=self.lane_turns=0
        self.aligned_frame=self.step_receipt=None
        self.last=None
        self.lane=None
        self.adjust=-1
        self.stalled=0
        self.best=0
        self.last_log=0.
        self.ctx.phase="case_seek"
        record_reward(self.ctx,"rw_ring_wait")

    def check(self):
        """逐帧检查急停。切回原窗口时废弃朝向，重新核号，只允许继续已经结束的这一场。"""
        ctx=self.ctx
        ctx.check()
        if self.game is not ctx.game or self.epoch!=ctx.focus_epoch:
            record_reward(ctx,"rw_focus")
            if self.game is not ctx.game:
                _resume_window(ctx,self.game,self.epoch,deadline=self.deadline,expected="领取")
            else:
                # 原有主动切回流程独立核号，不借平移证明延长授权。
                self.deadline+=max(0.,ctx.focus_waited-self.waited)
            self.waited=ctx.focus_waited
            self.game,self.epoch=ctx.game,ctx.focus_epoch
            self.last=self.lane=self.aligned_frame=self.step_receipt=None
            self.best=self.stalled=0
            self.missing=self.lane_turns=0
            self.adjust=-1
            if ctx.energy_session.verify_account(ctx)!=ctx.ledger.owner:
                incidents.signal(ctx,"weekly")
                raise RuntimeError("周本寻路恢复后账号不一致，未继续")
        # 本场含重找最多 230 秒。正常对准后只需几步。上限只防画面永久失效，不因一两帧失误结束。
        if time.monotonic()>=self.deadline:
            restart.fail(ctx,"timeout",elapsed_ms=230000,expected="领取")

    def search(self,frame):
        """只从仍在场内的最新完成帧搜索。红毯仅校正方向，找不到时扫过两侧，光环一出现就收回余量。"""
        from modules.control import screen_guard
        ctx=self.ctx
        self.missing+=1
        lane=carpet_axis(frame) if ctx.case_entry.name=="永恒与瞬息" else None
        previous,self.lane=self.lane,lane
        if self.missing<2:
            record_reward(ctx,"rw_ring_wait")
            ctx.wait(.08)
            return
        # 红毯需要前后两次同向收窄才有意义。地毯两端可能相似，同一轮只引导两次，防止反复掉头。
        guided=(lane is not None and previous is not None and position.near(lane,0,previous,0)
                and abs(lane-920)>105 and self.lane_turns<2)
        if guided:
            self.lane_turns+=1
            delta=max(-2600,min(2600,round((lane-920)*5.6)))
            ctx.log(f"周本 · 沿红毯找回方向，远端中线 {lane}")
        elif self.last and self.missing<=(4 if self.last[2]<155 else 3):
            # 远环可能从 x=555 移到帽后。原两次短转后多给一次同向找回，避免立即反向 3000。
            # 只用旧方向转镜，未在新图看到唯一完整目标时绝不前进。
            delta=780*self.adjust
        else:
            # 背向奖励点时扩大到两倍。朝左找时先扫过被角色挡住的部位，完整一圈后换侧并错开半个步幅。
            section=self.scans%32
            delta=(-1 if section<16 else 1)*(1550 if section in (15,31) else 3000)
        self.scans+=1
        if self.scans==1 or self.scans%8==0:
            ctx.log(f"周本 · 原地搜索光环，第 {self.scans} 次转镜")
        ctx._case_camera=frame
        try:
            record_reward(ctx,"rw_turn")
            ctx.turn(delta)
            record_reward(ctx,"rw_turned")
        except screen_guard.SeekChanged as error:
            # 看护每六段重读。新光环或领取文字出现时放弃本次余量，不在旧方向上再追加一次移动。
            _seek_changed(ctx,error)
        finally:
            ctx._case_camera=None
        ctx.wait(.12)

    def read_marker(self):
        """只在已松键时等待原胜场的新证据。完整空场可继续搜索，半个提示不能当空场。"""
        ctx=self.ctx
        tracked=self.last is not None and self.missing==0

        def read(frame,*,column=False):
            nonlocal tracked
            if not _active_field(ctx):
                raise _Conflict("周本寻路时原号或战后状态已变化")
            if not completed(frame):
                return None
            if column and interaction(frame):
                return "prompt",None
            if prompt(frame):
                return ("prompt",None) if interaction(frame) else None
            if possible_prompt(frame):
                return None
            target=light(frame)
            if target:
                return "ring",target
            # 已锁定的目标首次消失要先留帧。重新看清空场后仍由原搜索逻辑验证能否转镜。
            if tracked:
                tracked=False
                return None
            # 本帧已核原场、完成、无提示和无光环。实际转镜前看护仍会验新图。
            return "scan",None

        # 只认本场唯一结果。转镜中每六段会检查新图，走动前看护仍用新图核同一亮芯。
        # 原地再比两帧会把正在平移的光环判为不稳定，导致短距离内反复转过头。
        return _read_stage(ctx,read,expected="领取",deadline=self.deadline,pause=.06,
                           issue=incidents.signal,relocate=lambda image:read(image,column=True))

    def align(self):
        """寻找并对准同一光环。返回稳定目标或已到达的空值，转镜时不插入重读等待。"""
        from modules.control import screen_guard
        ctx=self.ctx
        while True:
            self.check()
            game,sent=ctx.game,ctx.delivered
            try:
                marker,frame=self.read_marker()
            except retrying.FrameChanged:
                # 允许恢复的同窗失焦只沿用原寻路时限。下一轮先由 check 作废朝向、重新核号。
                if ctx.delivered!=sent or ctx.phase!="case_seek" or ctx.focus_epoch==self.epoch:
                    raise
                if ctx.game is not game:
                    _resume_window(ctx,game,self.epoch,deadline=self.deadline,expected="领取")
                continue
            if ctx.game is not game or ctx.focus_epoch!=self.epoch:
                # 本次读数可能已经来自新位置。先清旧方向并核号，绝不直接沿旧朝向走或转镜。
                self.check()
                continue
            if marker is None:
                restart.fail(ctx,"weekly",frame=frame,expected="领取")
            kind,target=marker
            if kind=="prompt":
                record_reward(ctx,"rw_prompt")
                return None
            if kind=="scan":
                self.search(frame)
                continue
            self.lane=None
            self.last=target
            self.missing=0
            # 只记录完整光环。红毯和候选提示不算已定位，前进前仍须新帧验证。
            record_reward(ctx,"rw_ring")
            x,y,width=target
            if _aligned(target):
                self.aligned_frame=frame
                return target
            dx=x-925
            self.adjust=-1 if dx<0 else 1
            # 实机水平 950 计数约移动 124 像素。靠近中线时保留约三成余量，防止左右来回转。
            delta=max(-1600,min(1600,round(dx*5.4)))
            self.turns+=1
            if self.turns<=3 or time.monotonic()-self.last_log>6:
                ctx.log(f"周本 · 光环 {x},{y}，宽 {width}，转向 {delta}")
                self.last_log=time.monotonic()
            try:
                record_reward(ctx,"rw_turn")
                ctx.turn(delta)
                record_reward(ctx,"rw_turned")
            except screen_guard.SeekChanged as error:
                _seek_changed(ctx,error)
            ctx.wait(.13)

    def approach(self):
        """按每次新对准的宽度控制脚步。每步后复读，提示出现立即松键，返回本场交互画面。"""
        from modules.dungeon.repeat import beacon
        from modules.control import screen_guard
        ctx=self.ctx
        while True:
            target=self.align()
            if target is None:
                ctx.log(f"已到奖励点 · 转镜 {self.scans+self.turns} 次，靠近 {self.steps} 步，周本未领取")
                return ctx._frame
            x,y,width=target
            # 已发且松开的前进，才可以用它之后的另一张完整对准帧评价一次进度。
            # 被临按撤回的步子没有回执。转镜或重读同一张图也不能多算一步。
            previous=self.step_receipt
            self.step_receipt=None
            if (previous is not None and previous[0] is not self.aligned_frame
                    and previous[1]==ctx.delivered and self.epoch==ctx.focus_epoch
                    and self.aligned_frame is ctx._frame and not ctx._watch.held.active):
                if width>self.best*1.06:
                    self.best=width
                    self.stalled=0
                else:
                    self.stalled+=1
                if self.stalled>=5:
                    restart.fail(ctx,"weekly",frame=self.aligned_frame,attempt=self.stalled,limit=5,expected="领取")
            sent=ctx.delivered
            # 远处的窄环用公共短步上限，接近时逐段缩短。仍每 28 毫秒看交互并提前松键。
            length=.68 if width<155 else .54 if width<210 else .34 if width<340 else .17
            if abs(x-925)>90:
                # 光环还在前进方向的外沿，缩短远步校正朝向。近环保留原来的更短步长。
                length=min(length,.34)
            try:
                record_reward(ctx,"rw_move")
                beacon.advance(ctx,"forward",length)
            except screen_guard.SeekChanged as error:
                _seek_changed(ctx,error)
                ctx.wait(.08)
                continue
            if ctx.delivered!=sent+1 or ctx._watch.held.active or ctx._committing:
                incidents.signal(ctx,"blocked",expected="领取")
                raise RuntimeError("周本前进的送达次数或松键未核实，未重放")
            self.steps+=1
            if self.epoch==ctx.focus_epoch and not ctx.focus_pending.is_set():
                if not self.best:
                    self.best=width
                self.step_receipt=(self.aligned_frame,ctx.delivered)
            record_reward(ctx,"rw_moved")
            ctx.log(f"周本 · 靠近 {self.steps} 步，光环 {x},{y}，宽 {width}")
            ctx.wait(.06 if width<210 else .12)


def seek(ctx):
    """从本次确认的胜利现场寻路，返回唯一交互帧。不得在寻找阶段按 F、领取或重进战斗。"""
    return Route(ctx).approach()


@_same_frame
def interaction(frame):
    """核实原胜场和整栏唯一选项。固定框或随实际文字行移动的双框都必须在当前帧读全。"""
    from modules.dungeon.repeat import beacon
    if not completed(frame):
        return False
    row=_reward_line(frame)
    if row is None:
        return False
    # F 仅查看报价。实测键帽、唯一行及该行两框完整原文缺一不可，付款另验原票和领取按钮。
    if not beacon.reward_text(frame,arrival.SCENE_MIN,target=row):
        return False
    if not frame.flags.writeable:
        _VISUAL.interaction=weakref.ref(frame)
    return True


def open_offer(ctx):
    """到达光环后，重新核实原号、完成标记和唯一交互，只按一次 F 打开费用页。"""
    if (not ctx.paid or ctx.task_id!="case_run" or ctx.claim_attempted
            or vars(ctx).get("_reward_opened") or vars(ctx).get("_payment")):
        incidents.signal(ctx,"weekly")
        raise RuntimeError("周本奖励已经打开或未获本轮授权，不重复交互")
    ctx.energy_session.authorize(ctx,("case_run",))
    from modules.control import screen_guard
    ctx.phase="case_open"
    record_reward(ctx,"rw_prompt_wait")
    # 到达光环时已经认清交互。核号后若被粒子盖住，先在原地补读，不能再次寻路或发送 F。
    def read_prompt(frame):
        if not _active_field(ctx) or not ctx.energy_session.case_ready(ctx):
            raise _Conflict("周本交互前原场或账号依据已变化")
        return interaction(frame) or None

    sent=ctx.delivered
    until=min(ctx.end,time.monotonic()+16)
    for _ in _stage_evidence(ctx,read_prompt,expected="领取",deadline=until,issue=incidents.signal,
                             initial=_recent(ctx)):
        game,epoch=ctx.game,ctx.focus_epoch
        entry,owner=ctx.case_entry,ctx.ledger.owner
        try:
            record_reward(ctx,"rw_open")
            ctx.key("interact",.06)
        except screen_guard.SeekChanged as error:
            # 收到按下回执就只等本场报价。看护撤回临按时，才可用剩余轮次复查。
            _seek_changed(ctx,error,interact=True)
            ctx.check()
            if (ctx.delivered==sent and ctx.same_read_scope(game,epoch) and not ctx._committing
                    and ctx._watch is not None and ctx._watch.held is not None and not ctx._watch.held.active
                    and _active_field(ctx) and ctx.case_entry is entry and ctx.ledger.owner==owner):
                continue
            if ctx.delivered!=sent+1:
                raise
        except RuntimeError as error:
            clicks.failed(ctx,"blocked",error=error,action="交互",expected="领取")
            raise
        if (ctx.delivered!=sent+1 or ctx._committing or ctx._watch.held.active
                or not _active_field(ctx) or ctx.case_entry is not entry or ctx.ledger.owner!=owner):
            incidents.signal(ctx,"blocked",action="交互",expected="领取")
            raise RuntimeError("周本交互发送状态或归属已变化，未补发")
        # 此处只绑定 F 的送达事实。后续仍须在当前原窗重新核价、核号并定位领取。
        ctx._reward_opened=True
        ctx._case_opened=(game,epoch,entry,owner,ctx.delivered)
        _resume_window(ctx,game,epoch,deadline=until,expected="领取")
        break
    else:
        restart.fail(ctx,"timeout",expected="领取")
    record_reward(ctx,"rw_opened")
    ctx.log("周本交互已发出，等待单份报价核对")


# 领奖窗口实测。首行只有一份 60，第二行区域空白。普通副本的 60 位于第二行且为双倍。
_QUOTATION=((476,270,617,317),(555,352,994,395),(779,455,922,506),(791,462,820,496),
            (1742,43,1836,79),(1737,39,1838,82),(1076,744,1187,782),(736,744,845,782),
            (596,451,662,509))
# 周本实测单行从左到右为「×1 ▷ 消耗 [精力图标] ×60获取奖励」和已选圆点。
# 图标有时与消耗合框，也会单独成为一两个字。只在图标间隙容纳非数字，不修补金额。
_PAY_LINE=(584,443,935,518)
_PAY_COST=(692,452,924,506)
_PAY_MARK=(1309,472,1320,483)
_PAY_UNIT_BOX=(589,444,669,516)
_PAY_SECOND=(568,553,1351,666)
_PAY_TEXT=re.compile(r"(?:(?:[xX×]([0-9]+)[^0-9]{0,2})?消耗[^0-9]{0,3}?)?([xX×]?)([0-9]+)获取奖励")
_PAY_UNIT=re.compile(r"[xX×]([0-9]+)[>＞▷▸]?(?:消耗[^0-9]{0,3})?")
# 仅供实测选中行及其补读使用。资源名可与“消耗”分框或隔着图标，只否决读全的异资源词。
_OTHER_COST=re.compile(r"行程|金币|钻石|代币|道具")


def _row_crop(box,dx,dy):
    """只复读通过全局定位的实物内部。字框留白影响中心，不把位移钳回旧框心。"""
    l,t,r,b=box
    if 0<=l+dx<r+dx<=1920 and 0<=t+dy<b+dy<=1080:
        return l+dx,t+dy,r+dx,b+dy
    return None


def _empty_row(frame,dx,dy,buttons,price,unit,tip):
    """只在实际报价区内找第二档。按钮随各自文字定位，不能把底栏按钮亮字当成另一行。"""
    area=_row_crop(_PAY_SECOND,dx,dy)
    if area is None:
        return False
    l,t,r,b=area
    # 底栏按钮有高亮外沿，预留一行字的高度。只有价签、倍率与说明都已定位，
    # 才能在下方取景不足时补查上方一档。两档原始行距由 478、613 两处价签给出。
    footer=min(button.bounds[1]-(button.bounds[3]-button.bounds[1]) for button in buttons)
    bands=[(t,min(b,footer))]
    if b>footer:
        # 说明、单价与底栏已在本帧按上下关系核实，不另找一行同名说明替代。
        bands.append((max(t-2*135,tip.bounds[3]),min(b-2*135,price[1],unit[1])))
    # 至少要有一段容得下完整价格行的可见空区。被遮、重叠或短成空片时不能当成无第二档。
    if max(end-start for start,end in bands)<_QUOTATION[2][3]-_QUOTATION[2][1]:
        return False
    bright=0
    for start,end in bands:
        if start>=end:
            continue
        yy,xx=np.nonzero(frame[start:end,l:r].max(2)>140)
        if len(xx)>15:
            if bright or len(xx)>185 or np.ptp(xx)>=25 or np.ptp(yy)>=26:
                return False
            bright=len(xx)
    return True


def _single_mark(frame,row_bounds):
    """按本轮范围找唯一实心金点。与价签同一行，不能借用下一行的选择状态。"""
    base=_PAY_MARK
    # 允许圆心在搜索端点，额外半径只用于看全最大 16 像素圆芯，仍按 base 审核中心。
    l,t,u,v=base
    left,top,right,bottom=position.expand((l-9,t-9,u+9,v+9))
    b,g,r=cv2.split(frame[top:bottom,left:right])
    mask=((r>=155)&(g>=125)&(r>b)).astype(np.uint8)
    dots=[]
    for x,y,w,h,area in cv2.connectedComponentsWithStats(mask)[2][1:]:
        # 约 10 像素的圆芯。尺寸和填充判断约束图形内部，不限制它在整行内移动。
        if not (6<=w<=16 and 6<=h<=16 and min(w,h)>=.70*max(w,h) and area>=.55*w*h):
            continue
        cx,cy=left+int(x+w//2),top+int(y+h//2)
        if not position.inside(cx,cy,base):
            continue
        if row_bounds is not None:
            _,t,u,v=row_bounds
            if cx<=u or cy+h//2<t or cy-h//2>v:
                continue
        _,green,red=frame[cy-3:cy+4,cx-3:cx+4].mean(axis=(0,1))
        if red>=155 and green>=125:
            dots.append((cx,cy,int(h//2)))
    return dots[0] if len(dots)==1 else None


def _pay_word(text):
    """保留完整数串和乘号。全角字母只统一写法，不用期望价格筛选候选。"""
    return vision.decimal_text(text).replace("Ｘ","X").replace("ｘ","x")


def _pay_parts(items):
    """按实测框拼接被图标或字间距拆开的同行片段。相隔超过一行字高时分开判断。"""
    runs=[]
    for item in sorted(items,key=lambda row:row.bounds[0]):
        l,t,r,b=item.bounds
        if runs:
            previous=runs[-1][-1]
            x,y,u,v=previous.bounds
            if (item.x>previous.x and max(t,y)<min(v,b)
                    and -min(u-x,r-l)/4<=l-u<=max(v-y,b-t)):
                runs[-1].append(item)
                continue
        runs.append([item])
    return runs


def _payment_row(frame,strict,page,buttons,tip):
    """同图只读一次报价。倍率、实价、选中和第二档分开留证，缺读不冒充异价。"""
    def conflict(reason):
        if strict:
            raise _Conflict(reason)
        return False

    def missing(region,**facts):
        if strict:
            raise _Incomplete(region,title_found=True,**facts)
        return False

    footer=min(button.bounds[1] for button in buttons)
    # 先看整层的异价、双倍与第二项。不能先按期望金额或选中行筛掉反例。
    if (sum(item.text.count("获取奖励") for item in page.labels)>1
            or any("倍奖励" in item.text for item in page.labels)):
        return conflict("周本出现多个奖励档或倍数奖励，未领取")
    body=[item for item in page.labels if item.bounds and tip.bounds[3]<item.y<footer
          and _complete_line(item,(565,416,960,666))]
    for item in body:
        text=_pay_word(item.text)
        full=_PAY_TEXT.fullmatch(text)
        if full and item.confidence>=.60:
            # 无消耗前缀、无乘号的单个数字可能是截边残字，不能据此签发价格或确认异价。
            if (full[2] or "消耗" in text or len(full[3])>1) and full[3]!=str(PRICE):
                return conflict("周本本行实价与本次单份授权不符，未领取")
            if full[1] and full[1]!="1":
                return conflict("周本本行不是单倍奖励，未领取")

    # 选中点只给本行定高。文字按自己的实测位置判，不借下一行的勾选。
    mark=_single_mark(frame,(0,tip.bounds[3],_PAY_LINE[2],footer))
    if not mark:
        return missing(_PAY_MARK,checked=False)
    mx,my,radius=mark
    dx,dy=mx-1314,my-477
    band=[item for item in body if _complete_line(item,_PAY_LINE) and item.bounds[2]<mx
          and item.bounds[1]-radius<=my<=item.bounds[3]+radius]
    combined=False
    amount=unit=None
    price_box=unit_box=None
    for run in _pay_parts(band):
        # 大框可能把倍率、消耗和金额连成一行，或把「×60」「获取奖励」切成两段。
        # 从行尾找最短的完整价签，不把金额当作左侧倍率，不把同一行拆成多项。
        words=[_pay_word(item.text) for item in run]
        if _OTHER_COST.search("".join(words)):
            return conflict("周本实测消耗项目不是精力，未领取")
        for i in range(len(run)-1,-1,-1):
            parts=run[i:]
            text="".join(words[i:])
            hit=_PAY_TEXT.fullmatch(text)
            if not hit or not (hit[2] or "消耗" in text) or min(t.confidence for t in parts)<.60:
                continue
            if hit[3]!=str(PRICE) or (hit[1] and hit[1]!="1"):
                return conflict("周本实测金额或倍率与本次单份授权不符，未领取")
            if amount is not None:
                return conflict("周本同一行出现多个价签，未领取")
            amount=hit[3]
            price_box=(parts[0].bounds[0],min(t.bounds[1] for t in parts),
                       parts[-1].bounds[2],max(t.bounds[3] for t in parts))
            if hit[1]:
                if unit is not None:
                    return conflict("周本同一行出现多个倍率，未领取")
                combined=True
                unit,unit_box=hit[1],price_box
            run=run[:i]
            break
        for item in run:
            text=_pay_word(item.text)
            multiple=_PAY_UNIT.fullmatch(text)
            if not multiple or item.confidence<.53:
                continue
            # 大容差时金额和倍率的搜索区有重叠。单独的金额前缀不能充当倍率或否决倍率。
            if "消耗" not in text:
                left=_complete_line(item,_PAY_UNIT_BOX)
                right=_complete_line(item,_QUOTATION[3])
                if right and not left and item.confidence>=.60 and multiple[1]!=str(PRICE):
                    return conflict("周本独立金额与授权单价不符，未领取")
                if not left or (right and item.x-dx>=_PAY_COST[0]):
                    continue
            if multiple[1]!="1" or unit is not None:
                return conflict("周本实测倍率不符或出现多档，未领取")
            unit,unit_box=multiple[1],item.bounds

    # 只对缺失栏做一次本图局部补读。用已定位的圆点平移整段，保留图标左右的完整笔画。
    refill={}
    if amount is None:
        refill["cost"]=_row_crop(_PAY_COST,dx,dy)
        # 乘号在实测 x≈780，原框从 779 起，稍有位移就可能丢首笔。沿用倍率的 5 像素留白。
        # 大框可凭完整“消耗”前缀核价，图标与字粘连时仍可用右侧从乘号到句尾的独立取景。
        l,t,r,b=_row_crop(_QUOTATION[2],dx,dy)
        refill["cost_text"]=(l-5,t,r,b)
    if unit is None:
        area=_row_crop(_PAY_UNIT_BOX,dx,dy)
        ink=vision.light_number_bounds(frame,area)
        if ink is None:
            # 只为未包住的笔画补一次同图留白。扩框仍不完整时保留原栏读乘号，不借裸数猜倍率。
            for wider in vision.digit_crops(frame,area,margins=((5,6),)):
                ink=vision.light_number_bounds(frame,wider)
                if ink is not None:
                    area=wider
        # 小乘号低于大号 1，整组笔画一起裁，不能只从最高的数字推断倍率。
        crops=vision.digit_crops(frame,ink,margins=((5,6),))
        refill["unit"]=crops[0] if crops else area
        if crops and crops[0]!=area:
            refill["unit_full"]=area
    if refill:
        values=vision.words_at(frame,*refill.values())
        for (key,box),(raw,score) in zip(refill.items(),values):
            text=_pay_word(raw)
            if _OTHER_COST.search(text) or "倍奖励" in text:
                return conflict("周本实测消耗项目或奖励档不符，未领取")
            if key in ("cost","cost_text"):
                hit=_PAY_TEXT.fullmatch(text)
                if not (hit and score>=.60):
                    continue
                # 裸“60获取奖励”也可能是更长金额被裁后的尾数。异价仍可否决，位数不能签发价格。
                if not hit[2] and "消耗" not in text:
                    if len(hit[3])>=2 and hit[3]!=str(PRICE):
                        return conflict("周本价签出现其他金额，未领取")
                    continue
                if hit[3]!=str(PRICE) or (hit[1] and hit[1]!="1"):
                    return conflict("周本消耗行实价不符，未领取")
                if amount is None:
                    amount,price_box=hit[3],box
            else:
                hit=_PAY_UNIT.fullmatch(text)
                # 左列实测完整倍率与装饰乘号可能分开。只收完整数字，不能把字母或形似笔画替作 1。
                count=hit[1] if hit else None
                if not hit and ink is not None and re.fullmatch("[0-9]+",text):
                    count=text
                if count and score>=(.53 if hit else .60):
                    if count!="1":
                        return conflict("周本实测不是单倍奖励，未领取")
                    if unit is None:
                        unit,unit_box=count,box

    # 公共日志中“勾选齐全”指单选点，“定位标志”指左侧倍率，“价签数字”只指真实价格。
    facts=dict(checked=True,marker_found=unit is not None,quote_read=amount is not None)
    if amount is None or unit is None:
        return missing(refill["cost" if amount is None else "unit"],**facts)
    if (not combined and unit_box[2]>=price_box[0]
            or max(unit_box[1],price_box[1])>=min(unit_box[3],price_box[3])
            or min(unit_box[1],price_box[1])<=tip.bounds[3]
            or max(unit_box[3],price_box[3])>=footer or mx<=price_box[2]):
        return missing(_PAY_LINE,target_valid=False,**facts)
    if not _empty_row(frame,dx,dy,buttons,price_box,unit_box,tip):
        return missing(_row_crop(_PAY_SECOND,dx,dy),target_valid=True,no_conflict=False,**facts)
    return True


# 同一张不可写原图可能先被双帧核价、再被核号和输入看护复读。仅保留最近一张图的弱引用及成功读数。
_QUOTE_READ=local()


def _quote(frame,*,strict):
    """报价、初审和临按共用同一判据。每张图重新确定本层标题、唯一说明、实测价签和左右按钮。"""
    if frame is None:
        return None
    if strict:
        vision.require_frame(frame)
    elif not vision.clear_frame(frame):
        return None
    # 只复用本帧成功的可见读数。上层新登记的遮挡仍须检查，未读清或冲突不入缓存。
    cached=getattr(_QUOTE_READ,"last",None)
    if not frame.flags.writeable and cached and cached[0]() is frame:
        return cached[1]
    # 一次检测覆盖原价签和完整的中屏弹窗区。局部补字也只能在这一帧的原栏目内取证。
    page=vision.sections(frame,(_NOTICE,)).safe()
    instructions=tuple("可消耗精力领取对应奖励"+comma+"请确认是否领取" for comma in ("，",",",""))

    def component(index,names,minimum=.65):
        region=_QUOTATION[index]
        seen=[t for t in page.labels if t.text in names and position.inside(t.x,t.y,region)]
        if len(seen)>1:
            if strict:
                raise _Conflict("周本报价区域出现多个同名控件，未领取")
            return None
        if seen and seen[0].bounds and seen[0].confidence>=minimum and _complete_line(seen[0],region):
            l,t,r,b=seen[0].bounds
            if _NOTICE[0]<l and _NOTICE[1]<t and r<_NOTICE[2] and b<_NOTICE[3]:
                return seen[0]
        hit=vision.local_label(frame,names,region)
        return hit if hit and (not seen or hit.same_detection(seen[0])) else None

    heading=component(0,("领取奖励",),.60)
    tip=component(1,instructions,.60)
    yes=component(6,("领取奖励",))
    if not heading or not tip or not yes:
        if strict and (heading or tip or yes):
            missing=0 if not heading else (1 if not tip else 6)
            raise _Incomplete(_QUOTATION[missing],title_found=bool(heading),marker_found=bool(tip),
                              target_valid=bool(yes))
        return None
    no=component(7,("放弃奖励",))
    if (not no or heading.y>=tip.y or no.bounds[2]>=yes.bounds[0]
            or any(t.text in ("领取奖励","放弃奖励") and not any(t.same_detection(v) for v in (heading,no,yes))
                   for t in page.labels)):
        if strict:
            raise _Incomplete(_QUOTATION[7],title_found=True,no_conflict=False)
        return None
    if not _payment_row(frame,strict,page,(no,yes),tip):
        return None
    meter={} if strict else None
    value=_full_energy(frame,_REWARD_AMOUNTS,.75,strict=strict,details=meter)
    if value is None:
        if strict:
            raise _Incomplete(_REWARD_AMOUNTS[0],quote_read=True,wallet_read=False,**meter)
        return None
    if value<PRICE:
        if strict:
            raise _Conflict("周本单份余额不足，未领取")
        return None
    # 只豁免“请确认是否领取”所属的这一条完整说明，不屏蔽其他询问、按钮或弹窗。
    _check_notice(page,tip)
    result=value,yes
    if not frame.flags.writeable:
        # 不保留控制器、账号、票或按下许可。claim_point 每次独立核实原票、截止、窗口和物理点。
        _QUOTE_READ.last=weakref.ref(frame),result
    return result


def balance(frame,*,strict=False):
    """保留外层费用看护的余额接口，使用与实际领取相同的整行核实。"""
    result=_quote(frame,strict=strict)
    return result[0] if result else None


def allowed(ctx,entry):
    """只承认本场交互已经送达。原窗平移后须先有新图，不能延用原报价或点击点。"""
    opened=vars(ctx).get("_case_opened")
    return bool(isinstance(entry,Entry) and entry is vars(ctx).get("case_entry")
                and entry.name in NAMES and 1<=entry.remaining<=LIMIT and PRICE<=entry.energy<=240
                and ctx.task_id=="case_run" and ctx.paid and not ctx.claim_attempted
                and (vars(ctx).get("case_order") is None or ctx.case_order.match(entry))
                and vars(ctx).get("last_dungeon")== (entry.name,entry.tier)
                and vars(ctx).get("case_started") and vars(ctx).get("_reward_opened")
                and opened and opened[2] is entry and opened[3]==ctx.ledger.owner and opened[4]==ctx.delivered
                and ctx.same_window_after_shift(opened[0],opened[1]) and ctx.energy_session.case_ready(ctx))


def _uncommitted(ctx,entry,token):
    """同一张内存报价只作核对依据。已登记、可能按下或已有未结记录时一律不能重新定位领取。"""
    from modules.management.resources import receipts
    return bool(allowed(ctx,entry) and isinstance(token,receipts.Ticket)
                and token is vars(ctx).get("_payment") and token is vars(ctx).get("_reward_quote")
                and token.name=="case_run" and token.owner==ctx.ledger.owner and token.level==entry.tier
                and token.cost==PRICE and vars(ctx).get("_sent") is False and not vars(ctx).get("cost_token")
                and not vars(ctx).get("_reward_delivery") and not vars(ctx).get("_reward_success")
                and not ctx.run_record.pending and not ctx.ledger.pending() and ctx.energy_session._pending_ticket is None)


def claim_point(ctx,frame):
    """用当前实测按钮复核原票及已绑定落点，禁止重定向到另一行同价项。"""
    entry=vars(ctx).get("case_entry")
    token=vars(ctx).get("_payment")
    _check_request_window(ctx)
    until=vars(ctx).get("_case_claim_deadline")
    if not _uncommitted(ctx,entry,token) or until is None or time.monotonic()>=until:
        return None
    try:
        result=_quote(frame,strict=True)
    except _Incomplete as error:
        ctx._watch.note_block("motion",frame,error,click=True,expected="领取",sent_count=0,**error.facts)
        return None
    if result is None:
        return None
    current,button=result
    if current!=token.before:
        raise _Conflict("临按时本次周本报价已变化，未领取")
    point=vars(ctx).get("_case_claim_point")
    if point is None or time.monotonic()>=until:
        return None
    if _checked_point(ctx,frame,button,point,"领取") is None:
        raise NavChanged("本次原票、单价和余额未变，领取按钮已移开，撤销未发落点")
    return point


_SUCCESS=(889,219,1031,265)
_GOT=(925,267,997,304)
_CONFIRM=(928,973,992,1009)
_DROPS=(600,548,1319,703)


def _drops(frame,heading,items,button):
    """按实测标题与确认行排除文字和按钮，寻找独立掉落栏。计数窗口始终保持原尺寸。"""
    l,t,r,b=position.expand(_DROPS)
    height,width=_DROPS[3]-_DROPS[1],_DROPS[2]-_DROPS[0]
    # “获得”和确认本身可能移入扩展带，先排掉它们，不能用按钮白字充当奖励物品。
    for row in (heading,items):
        if row is not None:
            t=max(t,row.bounds[3])
    b=min(b,button.bounds[1])
    if b-t<height or r-l<width:
        return False
    bright=(frame[t:b,l:r].min(2)>160).astype(np.uint8)
    totals=cv2.integral(bright)
    counts=totals[height:,width:]-totals[:-height,width:]-totals[height:,:-width]+totals[:-height,:-width]
    return bool(counts.size and counts.max()>250)


@_same_frame
def _report_button(frame,*,strict=False):
    """确认、掉落和两行标题同帧成立。确认仅取唯一实测中心，禁止与再来、退出等动作混同。"""
    if frame is None:
        return None
    a,b,items=vision.words_at(frame,_SUCCESS,(892,218,1029,260),_GOT)
    success=any(t=="历练成功" and vision.PAGE_SCORE<q<=1 for t,q in (a,b))
    heading=None
    if not success:
        heading=vision.local_label(frame,("历练成功",),_SUCCESS)
        if heading is None:
            return None
    labels=("获得","获得，","获得,")
    got=items[0] in labels and items[1]>=.56
    item_row=None
    if not got:
        item_row=vision.local_label(frame,labels,_GOT)
        got=item_row is not None
    # 只有一行需要重定位时也必须保证标题在上。若实测行侵入另一行的原框，
    # 再取另一行的真实边界判顺序，不把快读框中心当作测量点。
    if heading and got and item_row is None and heading.y>=_GOT[1]:
        item_row=vision.local_label(frame,labels,_GOT)
        got=item_row is not None
    if item_row and heading is None and item_row.y<=_SUCCESS[3]:
        heading=vision.local_label(frame,("历练成功",),_SUCCESS)
        if not heading:
            if strict:
                raise _Incomplete(_SUCCESS,marker_found=True,no_conflict=False)
            return None
    if heading and item_row and heading.y>=item_row.y:
        if strict:
            raise _Incomplete(_GOT,title_found=True,no_conflict=False)
        return None
    area=vision.text_area(_CONFIRM)
    page=vision.sections(frame,(area,)).safe()
    if page.has("取消","再来","退出","重新挑战","购买","支付"):
        if strict:
            raise _Conflict("周本掉落页出现其他操作，未关闭")
        return None
    # 领取已经送达。原报价可能正淡出，不能把透出的确认和掉落亮字当成可退出凭据。
    # 不豁免任何提示或收费控件，业务只在原票下等待，临按一律撤权。
    notice=vision.sections(frame,(_NOTICE,)).safe()
    if any(("领取" in row.text or "放弃" in row.text) and
           not (row.text=="领取奖励" and position.inside(row.x,row.y,_QUOTATION[6])
                or row.text=="放弃奖励" and position.inside(row.x,row.y,_QUOTATION[7]))
           for row in page.labels):
        if strict:
            raise _Conflict("周本确认处出现其他领取或放弃操作，未关闭")
        return None
    if page.has("领取","放弃") or notice.has("领取奖励","放弃奖励","获取奖励","可消耗精力领取对应奖励"):
        if strict:
            raise _Incomplete(_QUOTATION[6],title_found=True,blocked_notice=True)
        return None
    buttons=[t for t in page.labels if t.text=="确认"]
    button=buttons[0] if len(buttons)==1 else None
    measured=(button is not None and vision.PAGE_SCORE<button.confidence<=1 and _complete_line(button,_CONFIRM)
              and _point(button) is not None)
    if not got or not measured or not _drops(frame,heading,item_row,button):
        if strict:
            missing=_GOT if not got else (_CONFIRM if not measured else _DROPS)
            raise _Incomplete(missing,title_found=True,marker_found=got,target_valid=measured,
                              unique_count=len(buttons))
        return None
    _check_notice(notice,button)
    return button


def report(frame,*,strict=False):
    """成功页只证明已见掉落，收据还需离场后核实。"""
    return _report_button(frame,strict=strict) is not None


def _original_delivery(ctx,token):
    """报价已送达后只读本票。换窗、换号或记录变更不能当作页面暂缺。"""
    from modules.management.resources import receipts
    return bool(ctx.task_id=="case_run" and isinstance(token,receipts.Ticket) and token.name=="case_run"
                and token.owner==ctx.ledger.owner==ctx.energy_session.key and vars(ctx).get("_payment") is token
                and vars(ctx).get("_sent") is True and receipts.same_delivery(ctx,token)
                and ctx.claim_attempted and vars(ctx).get("_reward_quote") is None
                and token.stamp in ctx.run_record.pending and any(pending is token for pending in ctx.ledger.pending()))


def _can_close(ctx,token):
    return bool(_original_delivery(ctx,token) and vars(ctx).get("_reward_success") is token
                and vars(ctx).get("_case_received") is token and not vars(ctx).get("_case_exited"))


def exit_point(ctx,frame):
    """原票据、成功页和本次真实确认按钮必须同时有效。"""
    if not _can_close(ctx,vars(ctx).get("_case_received")):
        return None
    return _checked_point(ctx,frame,_report_button(frame),vars(ctx).get("_case_exit_point"),"结算")


def exit_allowed(ctx,frame):
    """兼容原看护的布尔入口，保留对新图实际控件的检查。"""
    return exit_point(ctx,frame) is not None


def leave(ctx):
    """只确认一次掉落。等待动画、重读和实际发送分开，未退回同关前始终保留原票。"""
    ctx.phase="case_exit"
    token=vars(ctx).get("_case_received")

    def read_exit(frame):
        if not _can_close(ctx,token):
            raise _Conflict("周本掉落确认与原票或原窗口不符，未退出")
        return _point(_report_button(frame,strict=True))

    # 原掉落动画使用 16 帧短轮询，其后只用一组公共补读，保留任务总截止时间。
    for point,frame in _stage_evidence(ctx,read_exit,expected="结算",deadline=ctx.end,settle=16,
                                       pause=.11,issue=incidents.signal,pending=True,initial=_recent(ctx)):
        if frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
            incidents.signal(ctx,"motion",frame=frame,expected="结算",pending=True,action="退出",sent_count=0)
            continue
        previous=vars(ctx).get("_last_click")
        game,epoch,sent=ctx.game,ctx.focus_epoch,ctx.delivered
        ctx._case_exit_point=point
        try:
            closed=menu_recovery.try_exit(ctx,point)
        except RuntimeError as error:
            clicks.failed(ctx,"receipt",error=error,pending=True,action="退出")
            raise
        finally:
            ctx._case_exit_point=None
        if closed is False:
            # try_exit 在登记前平移也会明确返回未发。上笔领取的回执不能充当本笔退出记录。
            # 此时新图尚未取得，下一轮 read_exit 必须在新位置核实原票和实测控件。
            state=vars(ctx)
            action=state.get("_last_click")
            if action is previous:
                unsent=not action or not (action.requested or action.uncertain
                                         or action.before==sent and (action.attempted or action.sent_at))
            else:
                unsent=(clicks.unsent(ctx,action) and action.restricted and action.point==point
                        and action.game is game and action.epoch==epoch)
            if (not unsent or clicks.delivery_unknown(ctx) or ctx.phase!="case_exit" or ctx.delivered!=sent
                    or not ctx.same_read_scope(game,epoch) or ctx._committing or ctx._watch.held.active
                    or ctx._watch.release_error is not None or state.get("_return_intent") is not None
                    or state.get("_payment") is not token or state.get("_case_received") is not token
                    or state.get("_reward_success") is not token or state.get("_case_exited")):
                clicks.failed(ctx,"receipt",pending=True,action="退出")
                raise RuntimeError("周本掉落确认没有明确未发凭据，保留原票")
            continue
        if closed is not True:
            clicks.failed(ctx,"receipt",frame=frame,pending=True,action="退出")
            raise RuntimeError("周本掉落确认发送结果不明，保留待核票据")
        ctx._case_exited=True
        ctx.log("已发出掉落确认，等待同关核账")
        return
    raise RuntimeError("周本已结算，未确认唯一退出控件，保留待核票据")


def claim(ctx,entry):
    """对原场次报价连续取两帧，按一次并等待成功页。没有回执则保留待核对锁，绝不补发。"""
    from modules.management.resources import energy_clock, receipts
    if (not vars(ctx).get("_case_opened") or vars(ctx).get("_payment") or vars(ctx).get("_reward_quote")
            or ctx.claim_attempted or vars(ctx).get("_sent") or vars(ctx).get("_reward_delivery")):
        clicks.failed(ctx,"weekly",expected="领取")
        raise RuntimeError("周本领奖缺少同号场次凭据，未领取")
    ctx.phase="case_claim"
    record_reward(ctx,"rw_price")
    until=min(ctx.end,time.monotonic()+32)
    token=None

    # 32 秒内不足一轮 6 分钟恢复。跨组旧余额只用于否决下降或跳变，不参与双帧确认。
    first_amount=last_amount=None

    def read_price(frame):
        nonlocal first_amount,last_amount
        if (not allowed(ctx,entry) or vars(ctx).get("_payment") is not token
                or vars(ctx).get("_reward_quote") is not token or token is not None and not _uncommitted(ctx,entry,token)):
            raise _Conflict("本场单份报价归属或领取条件变化，未领取")
        result=_quote(frame,strict=True)
        if result is None:
            return None
        current,button=result
        if token is not None and current!=token.before:
            raise _Conflict("重新定位时精力已与原报价不符，未领取")
        if current<entry.energy:
            raise _Conflict("报价精力低于本场入场读数，未领取")
        if first_amount is None:
            first_amount=current
        elif current<last_amount or current>first_amount+1:
            raise _Conflict("单份报价的精力读数冲突，未领取")
        last_amount=current
        return current,button

    # 同一笔未提交意图只有一次准备机会。临按撤销也要重读两帧原行、价格、倍率和余额，
    # 原票只用于否决冲突。阶段截止和五次补读与按前看护共用，不重放 F。
    with _read_budget(ctx):
        for attempt in range(retrying.MAX_RETRIES+1):
            if attempt and not retrying.wait_retry(ctx,attempt,deadline=until,report=False):
                break
            result,frame=_read_stage(ctx,read_price,expected="领取",deadline=until,settle=1 if attempt else 6,
                                     match=lambda a,b:a is not None and a[0]==b[0])
            if result is None:
                break
            current,button=result
            point=_point(button)
            ctx.check()
            if (point is None or frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch
                    or time.monotonic()>=until):
                clicks.failed(ctx,"motion",frame=frame,expected="领取",sent_count=0)
                continue
            if not allowed(ctx,entry):
                clicks.failed(ctx,"weekly",frame=frame,expected="领取")
                raise RuntimeError("周本单份报价已失效，未领取")
            if token is None:
                clicks.confirm(ctx,frame=frame)
                token=receipts.begin(ctx,"case_run",current,amount=PRICE,level=entry.tier)
            else:
                receipts.check_quote_owner(ctx,token)
                receipts.check_day(ctx,token)
            ctx.check()
            if frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
                incidents.signal(ctx,"motion",frame=frame,expected="领取",sent_count=0)
                continue
            if not _uncommitted(ctx,entry,token) or token.before!=current or time.monotonic()>=until:
                incidents.signal(ctx,"receipt",frame=frame,expected="领取")
                raise RuntimeError("周本原票、同号报价或截止时间已变化，未领取")
            record_reward(ctx,"rw_submit")
            ctx._case_claim_point=point
            ctx._case_claim_deadline=until
            try:
                if _request(ctx,frame,point,ticket=token):
                    break
            finally:
                ctx._case_claim_point=None
                ctx._case_claim_deadline=None
        if not ctx.claim_attempted or vars(ctx).get("_sent") is not True or token is None:
            raise RuntimeError("未核实周本单份报价和本次领取送达，不再提交")
    record_reward(ctx,"rw_sent")
    marker=vars(ctx).get("_reward_delivery")
    if marker and marker[0] is token:
        _resume_window(ctx,marker[1],marker[2],deadline=ctx.end,expected="结算",pending=True)
    if not _original_delivery(ctx,token):
        incidents.signal(ctx,"receipt",pending=True,expected="结算")
        raise RuntimeError("周本领取送达与本次原票不符，保留待核对记录")
    energy_clock.observe(ctx,token.before,pending=True,weekly=True)
    ctx.log("已按下周本单份领取，等待成功回执")
    until=time.monotonic()+22

    def read_result(frame):
        if not _original_delivery(ctx,token):
            raise _Conflict("周本成功页与原领取窗口或票据不一致，保留待核对记录")
        return report(frame,strict=True) or None

    ctx.wait(.12)
    received,frame=_read_stage(ctx,read_result,expected="结算",deadline=until,settle=16,
                               pause=.12,match=eq,pending=True,watch_receipt=True)
    if not received:
        record_reward(ctx,"rw_unconfirmed")
        raise RuntimeError("未核实本场周本成功页，保留待核对记录，不再次领取")
    clicks.confirm(ctx,frame=frame)
    ctx._reward_success=token
    # 成功页只证明收到掉落。此时不更新周次数或精力锁，保留原票至同关选阶实读。
    ctx._case_received=token
    record_reward(ctx,"rw_received")
    ctx.log("已见周本成功页，正在核对原关阶数、次数和精力")
    return token


@dataclass(frozen=True,eq=False)
class _CaseReplay:
    """仅在公共重开回调内有效。原关入场、原队备战各一笔，额外送达须逐笔追溯到对应首击。"""
    bound:object
    token:object
    order:object
    offer:Entry
    sent:int
    entry_action:object=None

    @staticmethod
    def _sent_step(action,phase,before):
        if (not action or action.phase!=phase or action.task!="case_run" or not action.restricted
                or action.retries not in (0,1) or not action.attempted or not action.sent_at
                or action.uncertain or action.requested or action.before!=before+action.retries):
            return False
        if not action.retries:
            return True
        first=action.retry_of
        return bool(first and first.finished and first.phase==phase and first.task==action.task
                    and first.before==before and first.attempted and first.sent_at and first.restricted
                    and not first.retries and not first.uncertain and first.epoch==action.epoch and first.game is action.game)

    def _entry_end(self):
        action=self.entry_action
        if self._sent_step(action,"material_enter",self.sent) and action.finished:
            return action.before+1
        return None

    def complete(self,ctx):
        before=self._entry_end()
        action=vars(ctx).get("_last_click")
        return bool(before is not None and self._sent_step(action,"case_party",before)
                    and ctx.delivered==action.before+1)

    def permits(self,ctx):
        """看护锁内只核不变身份、原选阶及输入序号。入场临按实读恢复一点时仍须沿用本次原关。"""
        s=vars(ctx)
        entry=s.get("case_entry")
        bound=self.bound
        if ctx.phase=="material_enter" and self.entry_action is None:
            before=self.sent
        elif ctx.phase=="case_party":
            before=self._entry_end()
        else:
            return False
        action=s.get("_last_click")
        repair=clicks.missed_retry(ctx,action)
        if (before is None or ctx.delivered!=before+int(repair)
                or repair and not self._sent_step(action.retry_of,ctx.phase,before)):
            return False
        return bool(s.get("_round_owner") is bound and self.token is bound.token
                    and ctx.task_id==bound.task=="case_run" and ctx.paid
                    and s.get("case_order") is self.order and ctx.run_record is bound.run
                    and ctx.energy_session is bound.session and ctx.ledger is bound.ledger
                    and ctx._watch is bound.watch and s.get("_menu_owner")==bound.owner
                    and ctx.energy_session.key==ctx.ledger.owner==bound.owner
                    and isinstance(entry,Entry) and bound.target==(entry.name,entry.tier)
                    and (entry is self.offer or _recovered_one(self.offer,entry))
                    and not s.get("case_started") and not ctx.claim_attempted and not s.get("_reward_opened")
                    and (not s.get("last_dungeon") if ctx.phase=="material_enter" and not repair
                         else s.get("last_dungeon")==bound.target))


def replay_permitted(ctx):
    """无原局时沿用初次开战；有原局时只能凭本次未消费的战败退出回执重进。"""
    replay=vars(ctx).get("_case_replay")
    if replay is None:
        return vars(ctx).get("_round_owner") is None
    return isinstance(replay,_CaseReplay) and replay.permits(ctx)


def _can_enter(ctx,offer,*,review=False):
    """仅本次确认的原报价可以入场。备战、领取或其他票已挂起时不能重新取得入口。"""
    state=vars(ctx)
    action=state.get("_last_click")
    return bool(isinstance(offer,Entry) and ctx.task_id=="case_run" and ctx.paid
                and state.get("case_entry") is offer
                and (not state.get("last_dungeon") or review and state.get("last_dungeon")== (offer.name,offer.tier)
                     and ctx.phase=="material_enter" and action and clicks.missed_retry(ctx,action))
                and not state.get("case_started") and not ctx.claim_attempted and not state.get("_sent")
                and not state.get("_reward_opened") and not ctx._committing and not ctx._watch.held.active
                and all(state.get(key) is None for key in ("_payment","cost_token","_reward_quote",
                                                           "_reward_delivery","_reward_success","_case_received"))
                and ctx.energy_session._pending_ticket is None and not ctx.run_record.pending and not ctx.ledger.pending()
                and (state.get("case_order") is None or ctx.case_order.match(offer))
                and ctx.energy_session.case_ready(ctx) and combat.confirmed(ctx) and replay_permitted(ctx)
                and offer.remaining>0 and offer.energy>=PRICE)


def _recovered_one(original,current):
    """只识别同一关、同一阶、同一剩余次数下的实读一点恢复。不能据此推算余额或批准输入。"""
    return ((original.name,original.tier,original.remaining)==(current.name,current.tier,current.remaining)
            and current.energy-original.energy==1 and current.energy<=240)


def verify_entry(ctx,frame,offer):
    """临按只认当前帧完全相同的报价，补读在进入看护前完成。"""
    if not _can_enter(ctx,offer,review=True):
        return False
    _check_request_window(ctx)
    try:
        result=_entry_reading(frame,offer.name,offer.tier,strict=True,entering=True)
    except _Incomplete as error:
        ctx._watch.note_block("motion",frame,error,click=True,expected="关卡列表",sent_count=0,**error.facts)
        return False
    if not result:
        return False
    if result[0]!=offer:
        if _recovered_one(offer,result[0]):
            # 临按只撤权。不能拿这一帧更新报价继续按，原步骤必须重新核号并取完整相邻双帧。
            raise NavChanged("周本精力实读增加一点，撤销原入场许可并复核")
        raise _Conflict("临按时原关周次或精力已经变化，未进入历练")
    button=_entry_button(result[1])
    bound=vars(ctx).get("_case_entry_point")
    if bound is None or bound!=vars(ctx).get("_dungeon_entry_point"):
        return False
    if _checked_point(ctx,frame,button,bound,"关卡列表") is None:
        raise NavChanged("同一周本进入控件已移开，撤销未发落点")
    # 导航控制器的真实发送点也必须仍在该控件上，旧坐标不得借用新标签的授权。
    action=vars(ctx).get("_last_click")
    if action is not None and action.phase==ctx.phase and not action.finished:
        return _point(button,action.point) is not None
    return True


def _review_start(ctx,offer,deadline,*,roster=None):
    """入场、备战移交前核实首击。已看到转场即交回原流程，周次、精力与领取都不在此修改。"""
    from modules.combat import lineup
    phase=ctx.phase
    prior=vars(ctx).get("_last_click")
    entering=roster is None
    if (not prior or phase!=("material_enter" if entering else "case_party") or prior.phase!=phase
            or not prior.sent_at
            or prior.before+1!=ctx.delivered or prior.retries or clicks.delivery_unknown(ctx)):
        return
    battle,formation=ctx.battle,vars(ctx).get("formation")
    order=vars(ctx).get("case_order")

    def locate(image):
        if (ctx.task_id!="case_run" or not ctx.paid or vars(ctx).get("case_entry") is not offer
                or vars(ctx).get("case_order") is not order or ctx.battle is not battle
                or vars(ctx).get("formation") is not formation or ctx.last_dungeon!=(offer.name,offer.tier)
                or vars(ctx).get("case_started") or ctx.claim_attempted or vars(ctx).get("_sent")
                or vars(ctx).get("_reward_opened") or vars(ctx).get("_payment")
                or vars(ctx).get("cost_token") or vars(ctx).get("_reward_quote")):
            return False
        if entering:
            result=_entry_reading(image,offer.name,offer.tier,strict=False,entering=True)
            if result and result[0]!=offer:
                return False
            button=_entry_button(result[1]) if result else None
            return (button,result[1]) if button else None
        button=_button_label(image,"开始战斗",_START_BOX)
        if not button:
            return None
        current=lineup.inspect(image,staging=True)
        if current!=roster:
            return False if current and all(current) else None
        _clear_start(image,_START_BOX)
        return button,None

    @contextmanager
    def bind(controller,frame,target,until):
        button,page=target
        point=entry_point(frame,button=button) if entering else _point(button)
        if (not point or vars(controller).get("_case_request") is not None
                or controller.ledger.pending() or controller.run_record.pending
                or not controller.energy_session.case_ready(controller) or not combat.confirmed(controller)):
            raise retrying.FrameChanged("周本补点的原关、队伍或账目已变")
        controller._case_request=(controller.game,controller.focus_epoch,phase,controller.delivered)
        try:
            if entering:
                controller._case_entry_point=controller._dungeon_entry_point=point
                controller._dungeon_entry=(frame,offer.name,offer.tier,None)
                controller._tier_read=(frame,page)
                yield point,lambda image:click_result.checked_entry(controller,image,point)
            else:
                controller._case_party=(frame,roster)
                controller._case_party_point=point
                def verify(image):
                    # ready_evidence 刚用这张新图核实同一四人和原按钮，再核本次绑定，避免二次读阵容。
                    proof=controller._watch.proof
                    return bool(proof and proof.kind=="周本备战" and proof.phase==phase and proof.frame is frame
                                and proof.target==point and controller._watch.review_frame is image and image is not frame
                                and controller._case_party and controller._case_party[0] is frame and controller._case_party[1]==roster
                                and controller._case_party_point==point and controller.case_entry is offer
                                and controller.battle is battle and controller.formation is formation
                                and not vars(controller).get("case_started"))
                yield point,verify
        finally:
            controller._case_request=None
            if entering:
                vars(controller).pop("_entry_review",None)
                controller._case_entry_point=controller._dungeon_entry_point=controller._dungeon_entry=controller._tier_read=None
            else:
                controller._case_party=controller._case_party_point=None

    review=click_result.AdmissionReview(ctx,locate,bind)
    # 没有原按钮时先区分备战、读盘和偶发漏字，普通过场不做阵容复核。
    for pause in (0.,.16,.36,.68,.20,.20,.20):
        ctx.check()
        if time.monotonic()+pause>=deadline:
            return
        if pause:
            ctx.wait(pause)
        frame=retrying.observe(ctx)
        if frame is None:
            return
        if ctx.last_frame<prior.sent_at+1.2:
            try:
                if not (entry_point(frame) if entering else start_point(frame)):
                    if (entering and start_point(frame)) or vision.loading_card(frame,offer.name):
                        return
                    review.first=None
            except vision.TimedOverlay as error:
                clicks.failed(ctx,"read",frame=frame,error=error)
                review.first=None
            continue
        review.observe(ctx,frame,deadline)
        if review.done:
            return


class _StagingLoad:
    """进入周本后，整幅空帧或四人名牌区域仍是纯底时只等新图，不消耗缺字补读。"""

    def __init__(self,ctx,deadline):
        from modules.combat import lineup
        self.ctx=ctx
        self.deadline=deadline
        self.announced=0.
        # 取四个职业牌的共同站位带。下沿避开始终可能先画出的编队与开战按钮。
        left,top,right,bottom=lineup.PLATES
        self.band=position.expand((left,top,right,(top+bottom)//2))

    def reading(self,frame):
        if frame is not None:
            left,top,right,bottom=self.band
            # 实机先全黑，再只绘标题和底栏。看整段是否有笔画和纹理，不以场景明暗决定操作。
            strip=cv2.cvtColor(frame[top:bottom,left:right],cv2.COLOR_BGR2GRAY)
            lo,hi,_,_=cv2.minMaxLoc(strip)
            if hi-lo>8:
                return False
        now=time.monotonic()
        if now>=self.announced:
            self.ctx.log("周本备战 · 正在加载出战角色，队伍出现后继续")
            self.announced=now+10.
        return True


def staging(ctx,*,back=False):
    """核实本场阵容，轮切另验相邻双帧。备战读取与临按共用同一个阶段截止时间。"""
    from modules.combat import lineup
    offer=vars(ctx).get("case_entry")
    if not isinstance(offer,Entry):
        incidents.signal(ctx,"weekly",expected="关卡列表")
        raise RuntimeError("缺少原场关卡，未操作周本备战页")
    ctx.phase="case_party_back" if back else "case_party"
    until=retrying.static_window(ctx)
    original=None
    formation=None
    battle=ctx.battle

    def read_party(frame):
        seen=lineup.inspect(frame,staging=True)
        if not seen:
            return None
        if original is not None and (ctx.battle is not battle or ctx.formation is not formation
                or any(current and current!=before for current,before in zip(seen,original))):
            raise _Conflict("本次周本四人或配队凭据已变化，不在新队伍上补发")
        if len(seen)!=4 or not all(seen):
            raise _Incomplete(matches=sum(bool(item) for item in seen),expected_marks=4)
        _clear_start(frame,_START_BOX)
        point=None if back else start_point(frame)
        if not back and point is None:
            raise _Incomplete(_START_BOX,matches=4,expected_marks=4,target_valid=False)
        return seen,point

    # 轮切会按真实队伍分配角色，保留相邻双帧。快速打法和只返回读清一次即可，
    # 两种开始操作都还须在 ready 中用临按新图确认原四人、完整标题和右侧开始按钮。
    precise=not back and combat.precise(ctx)
    def same_roster(previous,current):
        return previous is not None and previous[0]==current[0]

    with _read_budget(ctx):
        for (seen,point),frame in _stage_evidence(
                ctx,read_party,expected="战斗",deadline=until,settle=44,pause=.16,
                match=same_roster if precise else None,issue=incidents.signal if back else clicks.failed,
                loading=_StagingLoad(ctx,until)):
            if not back and original is None:
                original=seen
                clicks.confirm(ctx,frame=frame)
                formation=ctx.battle.resolve(seen) if precise else None
                ctx.formation=formation
                if formation:
                    ctx.log("周本出战队伍  "+formation.describe())
                callback=getattr(ctx,"on_roster",None)
                if callable(callback):
                    callback(seen)
            ctx.check()
            if (time.monotonic()>=until or vars(ctx).get("case_entry") is not offer
                    or not back and (ctx.battle is not battle or ctx.formation is not formation)):
                incidents.signal(ctx,"blocked",frame=frame,expected="战斗")
                raise RuntimeError("周本备战时限、原关或配队依据已变化，未开始或退出")
            if frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
                incidents.signal(ctx,"motion",frame=frame,expected="战斗",sent_count=0)
                continue
            # 重新定位只换本帧证据。沿用原队伍、同一截止和公共补读计数，未发的旧点不再有效。
            ctx._case_party=(frame,seen)
            ctx._case_party_point=point
            ctx._case_party_deadline=until
            try:
                if back:
                    try:
                        ctx.key("esc")
                    except RuntimeError as error:
                        clicks.failed(ctx,"blocked",error=error,action="退出")
                        raise
                elif _request(ctx,frame,point):
                    try:
                        _review_start(ctx,offer,until,roster=seen)
                    finally:
                        # 首击确实已交系统。补点撤销或回读异常均不能重新调用 staging。
                        ctx.case_started=True
                    ctx.log("已提交周本开战，核实原关战斗画面")
                else:
                    continue
            finally:
                ctx._case_party=None
                ctx._case_party_point=None
                ctx._case_party_deadline=None
            break
        else:
            raise RuntimeError("未能确认周本备战页的实际阵容或落点，没有开始战斗")
    if back:
        wait_entry(ctx,offer.name,loading=True)
    return seen


def ready(ctx,frame):
    return ready_evidence(ctx,frame)[0]


def ready_evidence(ctx,frame):
    """临按返回许可和当帧已读的阵容，未到阵容步骤返回空。仅按钮暂缺时交看护补读，明确换人或原点失效不允许按下。"""
    from modules.combat import lineup
    from modules.control.evidence import FrameUnclear
    proof=vars(ctx).get("_case_party")
    if not proof or ctx.task_id!="case_run" or vars(ctx).get("case_started") or ctx.claim_attempted:
        return False,None
    phase=ctx.phase
    if phase=="case_party":
        _check_request_window(ctx)
        offer=vars(ctx).get("case_entry")
        if (not isinstance(offer,Entry) or vars(ctx).get("last_dungeon")!=(offer.name,offer.tier)
                or not ctx.paid or not combat.confirmed(ctx) or not ctx.energy_session.case_ready(ctx)
                or vars(ctx).get("case_order") is not None and not ctx.case_order.match(offer)):
            return False,None
        point=vars(ctx).get("_case_party_point")
        if point is None:
            return False,None
    elif phase!="case_party_back":
        return False,None
    _clear_start(frame,_START_BOX)
    seen=lineup.inspect(frame,staging=True)
    if seen!=proof[1] or ctx.phase!=phase or vars(ctx).get("_case_party") is not proof:
        return False,seen
    if phase=="case_party_back":
        return True,seen
    button=_button_label(frame,"开始战斗",_START_BOX)
    if button is None:
        # 队伍完整时，固定标题快读仍可能成功，缺实测边界不能误报成换人或直接放行。
        raise FrameUnclear("周本原四人已核实，开始战斗按钮边界暂未读全，未按下")
    if _checked_point(ctx,frame,button,point,"战斗") is None:
        raise NavChanged("原关和四人未变，开始战斗已移开，撤销未发落点")
    return True,seen


def _start(ctx,name,tier,*,first=None):
    """只验证并开战一次。备战确认后返回实际选定的原场报价。"""
    if (ctx.task_id!="case_run" or not ctx.paid or vars(ctx).get("last_dungeon") or ctx.claim_attempted
            or any(vars(ctx).get(key) for key in ("case_started","_reward_opened","_payment","_sent",
                                                 "_reward_quote","_case_received","practice_stage"))):
        incidents.signal(ctx,"weekly")
        raise RuntimeError("周本仅允许本轮确认的一次挑战")
    quoted=first is None
    offer,page,frame=select(ctx,name,tier,preview=False) if quoted else first
    order=vars(ctx).get("case_order")
    if first is not None and (order is None or offer.name!=name or tier not in (0,offer.tier)):
        raise _Conflict("首场原关或阶数已变化，未继续挑战")
    return _enter_offer(ctx,name,offer,page,frame,quoted=quoted)


def _enter_offer(ctx,name,offer,page,frame,*,quoted=True):
    """初次选阶与战败后原页重开共用一次入场和备战，不在此重新导航或签发消费授权。"""
    order=vars(ctx).get("case_order")
    if order is not None and not order.match(offer):
        incidents.signal(ctx,"weekly",frame=frame,level=offer.tier)
        raise RuntimeError("周本剩余次数、体力或关卡有变化，未进本")
    if not offer.remaining or offer.energy<PRICE:
        incidents.signal(ctx,"weekly",frame=frame,level=offer.tier)
        raise RuntimeError("周次数已用完或精力不足 60，未进本，不补充")
    ctx.case_entry=offer

    # 重新绑定只限入场尚未发送的这一笔。原关、档位、账号、送达数和第一次完整读数跨轮保留。
    initial=offer
    last_energy=offer.energy
    scope=combat.ReadScope(ctx)
    ledger,run=ctx.ledger,ctx.run_record
    checked_epoch=ctx.focus_epoch
    # 首场实读仅含余次和体力。原图仍有效才补一次价签，换帧仍走完整核价和新定位。
    origin=frame if frame is _recent(ctx) else None
    seed=origin if quoted else None
    selected=offer,page

    def read_offer(current):
        nonlocal last_energy,seed
        scope.check(ctx,current)
        if (ctx.ledger is not ledger or ctx.run_record is not run or vars(ctx).get("case_order") is not order
                or not _can_enter(ctx,offer)):
            raise _Conflict("原周本账号或单场入场条件已变化")
        if current is origin and not quoted:
            if _entry_price(current,strict=True)!=str(PRICE):
                raise _Incomplete(_PRICE_WIDE,title_found=True,marker_found=True,quote_read=False,wallet_read=True)
            seed=current
        if current is seed:
            button=_button_label(current,"进入历练",_ENTRY_REGIONS[2])
            if button is None:
                raise _Incomplete(_ENTRY_REGIONS[2],title_found=True,target_valid=False)
            _clear_start(current,_ENTRY_REGIONS[2])
            result=(selected[0],vision.Page(tuple(button if item.text=="进入历练" else item
                                                 for item in selected[1].labels)))
        else:
            result=_entry_reading(current,name,offer.tier,strict=True,entering=True)
        if result:
            entry=result[0]
            if (entry.energy<last_energy or entry!=initial and not _recovered_one(initial,entry)
                    or order is not None and not order.match(entry)):
                raise _Conflict("周本原关、周次、保留量或精力读数有冲突，未开战")
            last_energy=entry.energy
        return result

    with _read_budget(ctx):
        for attempt in range(retrying.MAX_RETRIES+1):
            if attempt and not retrying.wait_retry(ctx,attempt,deadline=ctx.end,report=False):
                raise RuntimeError("周本原入场重定位已超时或补读用尽，未再次进入")
            def consistent(previous,current):
                # 第一次同窗原选阶图与临按图各读一次即可。新图重定位、手动移窗或余额变化另走恢复分支。
                if previous is None:
                    return (not attempt and seed is not None and seed is ctx._frame and current[0] is initial
                            and checked_epoch==ctx.focus_epoch and seed is _recent(ctx))
                return previous[0]==current[0]

            result,frame=_read_stage(ctx,read_offer,expected="关卡列表",deadline=ctx.end,
                                     initial=None if attempt else origin,match=consistent,issue=incidents.signal)
            if result is None:
                raise RuntimeError("未能复核周本入场条件，未开战")
            current,page=result
            if current!=offer or checked_epoch!=ctx.focus_epoch:
                # 双帧新报价不能沿用旧身份，也不能在核号期间把旧帧和移动后的新位置拼起来。
                if ctx.energy_session.verify_account(ctx)!=scope.account:
                    incidents.signal(ctx,"uid",frame=frame,expected="关卡列表")
                    raise RuntimeError("周本入场复核时账号已变化，未进本")
                ctx.check()
                if frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
                    incidents.signal(ctx,"motion",frame=frame,expected="关卡列表",sent_count=0)
                    continue
                scope.check(ctx,frame)
                if (ctx.ledger is not ledger or ctx.run_record is not run or vars(ctx).get("case_order") is not order
                        or not _can_enter(ctx,offer) or order is not None and not order.match(current)):
                    incidents.signal(ctx,"blocked",frame=frame,expected="关卡列表")
                    raise RuntimeError("原周本资格或预算已变化，不更新入场报价")
                checked_epoch=ctx.focus_epoch
                if current!=offer:
                    ctx.case_entry=offer=current
                    ctx.log("周本入场前重新核实同号和两帧实读精力 · "+offer.describe())
            button=_entry_button(page)
            point=entry_point(frame,button=button) if button else None
            if button is None or point is None:
                clicks.failed(ctx,"motion",frame=frame,expected="关卡列表")
                continue
            ctx.check()
            if (ctx.phase!="material_enter" or not _can_enter(ctx,offer) or vars(ctx).get("_dungeon_entry")
                    or vars(ctx).get("_case_entry_point") or vars(ctx).get("_dungeon_entry_point")
                    or vars(ctx).get("_tier_choice") or vars(ctx).get("_payment")):
                clicks.failed(ctx,"blocked",frame=frame,expected="关卡列表")
                raise RuntimeError("原关选阶或本次授权已变化，未进入历练")
            ctx._tier_read=(frame,page)
            ctx._case_entry_point=point
            try:
                if _request(ctx,frame,point,panel=button):
                    _review_start(ctx,offer,ctx.end)
                    replay=vars(ctx).get("_case_replay")
                    if replay is not None:
                        # 仅转交已送达的这一笔。下一步仍须真正读到原四人备战页，才可核销。
                        ctx._case_replay=replace(replay,entry_action=vars(ctx).get("_last_click"))
                    break
            finally:
                ctx._case_entry_point=None
                ctx._tier_read=None
        else:
            raise RuntimeError("未能复核周本入场条件，未开战")
    if vars(ctx).get("last_dungeon")!=(offer.name,offer.tier):
        incidents.signal(ctx,"weekly",expected="战斗")
        raise RuntimeError("未核实本次入场关卡，未开始战斗")
    party=staging(ctx)
    return offer,party


def _observe_start(ctx,entry,party):
    """用首领、目标和倒计时核实刚发出的开战结果。备战仍在、缺字或过场只观察。"""
    from modules.combat import lineup
    loading=retrying.LoadingWindow(ctx,BOSSES[entry.name])
    next_pause=time.monotonic()+.5
    samples=0

    def read_battle(frame):
        nonlocal next_pause,samples
        if not combat.confirmed(ctx):
            raise _Conflict("本场简化模式或轮切确认已失效，未接管战斗")
        checked=time.monotonic()>=next_pause
        if checked:
            if duel.check_pause(ctx,frame):
                # 暂停标题下仍可能透出倒计时。只等新图，禁止把这一帧交给战斗。
                raise _Incomplete(blocked_notice=True)
            next_pause=time.monotonic()+.45
        if in_battle(frame,entry.name,strict=True):
            if not checked and duel.check_pause(ctx,frame):
                next_pause=0.
                raise _Incomplete(blocked_notice=True)
            # 原次开战已送达才在同一战斗帧销掉这次动作。移窗失效只补读，不重发开战。
            act=vars(ctx).get("_last_click")
            if (act and not act.finished and act.phase=="case_party" and act.sent_at
                    and act.before+1==ctx.delivered and not clicks.confirm(ctx,frame=frame)):
                raise _Incomplete
            return True
        samples+=1
        if samples>=21 and (samples-21)%10==0 and lineup.inspect(frame,staging=True)==party:
            clicks.failed(ctx,"same_page",frame=frame,same_page=True,expected="战斗",can_repeat=False)
            raise _Incomplete
        return None

    # 首次加载可能超过 36 秒。只有实见读盘卡才把等战斗的计时移到后面，保留全程硬截止。
    started,frame=_read_stage(ctx,read_battle,expected="战斗",deadline=loading.deadline,
                              settle=int(120/.065)+1,pause=.065,loading=loading)
    if not started:
        restart.fail(ctx,"timeout",frame=frame,expected="战斗",level=entry.tier)
    return frame


def _play(ctx,entry,party):
    """只接本次备战确认的新局。公共层持有控制权，领奖前的玩法错误不得在场内补救。"""
    if (ctx.task_id!="case_run" or not ctx.paid or not vars(ctx).get("case_started")
            or vars(ctx).get("case_entry") is not entry or vars(ctx).get("last_dungeon")!=(entry.name,entry.tier)
            or ctx.claim_attempted or vars(ctx).get("_reward_opened") or vars(ctx).get("_payment")):
        incidents.signal(ctx,"weekly",expected="战斗")
        raise RuntimeError("未核实本轮新开的原关，未接管或重打")
    try:
        admitted=_observe_start(ctx,entry,party)
    except restart.PlayError:
        raise
    except RuntimeError as error:
        clicks.failed(ctx,"blocked",error=error,expected="战斗")
        raise
    actions,result=duel.run(ctx,boss=True,admitted=admitted)
    if not actions or result!=FINISHED:
        restart.fail(ctx,"weekly",expected="战斗",level=entry.tier)
    ctx.log(result)
    seek(ctx)
    open_offer(ctx)
    return claim(ctx,entry)


def observe_entry(ctx,name,tier,frame,*,preview,probe=None):
    """选阶实读与原帧一起交给资源层。只有同窗平移且没有在途操作才可原地重新取数。"""
    from modules.management.resources import energy_clock, receipts
    state=vars(ctx)
    session=state.get("energy_session")
    ledger,run,order=state.get("ledger"),state.get("run_record"),state.get("case_order")
    task,phase,sent,deadline=ctx.task_id,ctx.phase,ctx.delivered,ctx.end
    window=ctx.game,ctx.focus_epoch
    original=owner=last_energy=None
    selected=vars(ctx).get("_tier_read")

    def read(image):
        # tiers.select 仅在当前关实际高亮、未锁且目标阶匹配后返回。重取的新图不能继承原行。
        if (preview and probe is not None and image is frame is probe[2] and image is _recent(ctx)
                and probe[0].name==name and probe[0].tier==tier):
            result=probe[:2]
        elif (image is frame and selected and selected is vars(ctx).get("_tier_read")
                    and selected[0] is image and not image.flags.writeable
                    and any(tiers._matches((t.text,t.confidence),name,tier) and _complete_line(t,_ENTRY_REGIONS[1])
                            for t in selected[1].labels)):
            result=_entry_fields(image,selected[1],name,tier,strict=True,quote=not preview)
        else:
            result=_entry_reading(image,name,tier,strict=True,preview=preview)
        if result is not None:
            if probe is not None:
                before=probe[0]
                if (result[0].name!=before.name or result[0].tier!=tier
                        or result[0].remaining!=before.remaining or result[0].energy-before.energy not in (0,1)):
                    raise _Conflict("原页与换阶后周次数、关卡或精力不符，未入场")
            # 在下一次控制器检查和核号前保留取数来源，不能用平移后的新窗口包装旧读数。
            return (*result,(image,ctx.game,ctx.frame_epoch))

    for attempt in range(retrying.MAX_RETRIES+1):
        if attempt and not retrying.wait_retry(ctx,attempt,deadline=deadline,report=False):
            break
        # 原页在核对周计划或换阶期间过期时只取新图，不能对着旧图重新识别后当成新实读。
        fresh=frame if not attempt and (probe is None or frame is _recent(ctx)) else None
        result,image=_read_stage(ctx,read,expected="关卡列表",deadline=deadline,initial=fresh)
        if result is None:
            break
        entry,page,source=result
        if not ctx.same_window_after_shift(*window):
            incidents.signal(ctx,"motion",frame=image,expected="关卡列表")
            raise retrying.FrameChanged("周本选阶读数已离开本次原窗口，未继续")
        authorized=False
        if original is None:
            original=entry
            clicks.confirm(ctx,frame=image)
            if not preview:
                # 正式任务仍只在已核实的选阶界面绑定一次，移窗补读不能重新授权。
                session.authorize(ctx,("case_run",),expected_account=state.get("cycle_owner"))
                authorized=True
        elif entry.energy<last_energy or entry!=original and not _recovered_one(original,entry):
            incidents.signal(ctx,"weekly",frame=image,level=tier)
            raise _Conflict("移窗后周本次数或精力与原选阶页冲突，未继续")
        last_energy=entry.energy
        ctx.log(entry.describe())
        if preview and session is None:
            return entry,page,image
        # authorize 已核号并以该键绑定账本。移窗补读或预览仍另核当前归属。
        ctx.check()
        current=(session.key if authorized and image is ctx._frame and ctx.frame_epoch==ctx.focus_epoch
                 else session.verify_account(ctx))
        if (not current or current!=session.key or owner not in (None,current)
                or state.get("cycle_owner") not in (None,current) or state.get("energy_session") is not session
                or state.get("ledger") is not ledger or state.get("run_record") is not run
                or state.get("case_order") is not order or (ctx.task_id,ctx.phase,ctx.delivered)!=(task,phase,sent)
                or not preview and not session.case_ready(ctx)):
            incidents.signal(ctx,"weekly",frame=image,level=tier)
            raise RuntimeError("周本选阶的任务或账号已变化，未继续")
        owner=current
        try:
            energy_clock.observe(ctx,entry.energy,source=source)
        except energy_clock.ReadBalanceAgain as error:
            incidents.signal(ctx,"motion",frame=image,error=error,expected="关卡列表",sent_count=0)
            ctx.check()
            receipts.require_settled(ctx)
            if (ctx.game is source[1] or not ctx.same_read_scope(*source[1:]) or ctx.claim_attempted
                    or ctx._committing or ctx._watch.held.active or session.key!=owner
                    or state.get("case_started") or state.get("_reward_opened") or state.get("last_dungeon")):
                raise
            continue
        session.book.save_case(owner,int(time.time()),entry.name,entry.tier,entry.remaining)
        _notify_entry(ctx,owner,entry)
        return entry,page,image
    raise RuntimeError("未在原选阶页核清周本次数、精力或所需报价，未开始挑战")


def _notify_entry(ctx,owner,entry,*,settled=False):
    """仅转交已入账的本号选阶结果，不在原票结清后再次写入余额和周次。"""
    notify=vars(ctx).get("on_update")
    if notify:
        kind="case_settled" if settled and vars(ctx).get("case_order") is not None else "case"
        notify(kind,(owner,entry))


def verified_return(ctx,token):
    """结算时再检查原票、同场入场信息和离场后的两帧读数。只返回是否可以结清一次周本。"""
    entry=vars(ctx).get("case_entry")
    state=vars(ctx).get("_case_recheck")
    return bool(ctx.task_id=="case_run" and ctx.phase=="case_recheck" and vars(ctx).get("_case_exited")
                and vars(ctx).get("_case_received") is token and vars(ctx).get("_reward_success") is token
                and isinstance(entry,Entry) and isinstance(state,Entry)
                and entry.name==state.name and entry.tier==state.tier==token.level
                and token.name=="case_run" and token.cost==PRICE and type(state.energy) is int
                and 0<=state.energy<=240 and 0<=state.remaining<LIMIT
                and entry.remaining-1==state.remaining and state.energy-token.before+token.cost in (0,1))


def verify_return(ctx,entry,token):
    """确认掉落后会自动回到同名选阶。核对本周少一次及实际余额，不再寻找支付入口。"""
    ctx.phase="case_recheck"
    loading=retrying.LoadingWindow(ctx,"重归白银城",seconds=42)
    from modules.management.resources import receipts

    samples=0

    def read_return(frame):
        nonlocal samples
        samples+=1
        if (not _original_delivery(ctx,token) or vars(ctx).get("_case_received") is not token
                or vars(ctx).get("_reward_success") is not token or not vars(ctx).get("_case_exited")
                or vars(ctx).get("case_entry") is not entry):
            raise _Conflict("周本回读时原场、窗口或票据已变化，保留待核对记录")
        # 已见原票掉落且已发送退出。只核对实际左右标题、原阶、周次和余额，
        # 不要求还有下一次可进入的按钮、未选阶锁图或下一单价签。
        page=entry_page(frame,entry.name,strict=True,measured_only=True,settled=True)
        if not page:
            if samples>=16 and (samples-16)%8==0 and report(frame):
                clicks.failed(ctx,"same_page",frame=frame,same_page=True,pending=True,action="退出")
                raise _Incomplete
            return None
        if not any(tiers._matches((item.text,item.confidence),entry.name,entry.tier)
                   and _complete_line(item,_ENTRY_REGIONS[1]) for item in page.labels):
            raise _Conflict("周本退场后已选阶数与原票不同，保留待核对记录")
        vision.require_frame(frame)
        _check_notice(vision.sections(frame,(_NOTICE,)))
        state,_=_entry_fields(frame,page,entry.name,entry.tier,strict=True,quote=False)
        paid=state.energy-token.before+token.cost in (0,1)
        if state.remaining==entry.remaining-1 and paid:
            return state
        # 成功页及离场均已核实。仅原值或其中一栏先更新时用原预算补读，绝不补发或据此核销。
        if state.remaining in (entry.remaining,entry.remaining-1) and (paid or state.energy==token.before):
            region=_COUNT if state.remaining==entry.remaining else _ENTRY_AMOUNTS[0]
            raise _Incomplete(region,title_found=True,marker_found=state.remaining==entry.remaining-1,
                              wallet_read=paid)
        raise _Conflict("周本已到账，复读次数或余额有变化，停在选阶页，不会重打")

    # 切回选阶保留原 42 秒观察期，出现读盘卡才延展，共用同一截止。仍见原成功页或新页关键字不全则立即转入补读。
    with _read_budget(ctx):
        for state,frame in _stage_evidence(ctx,read_return,expected="关卡列表",deadline=loading.deadline,settle=250,
                                           pause=.14,match=eq,pending=True,loading=loading):
            # 退场点击和实际结清分开。核号期间发生平移时，当前读数作废，不能把新位置的
            # 账号证明和旧帧的余额拼成回执。只在剩余轮次内回读同关，不再点确认。
            if ctx.energy_session.verify_account(ctx)!=token.owner:
                incidents.signal(ctx,"receipt",frame=frame,pending=True)
                raise RuntimeError("周本选阶已返回，账号变化，保留待核对记录")
            ctx.check()
            if frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
                incidents.signal(ctx,"motion",frame=frame,pending=True,expected="关卡列表")
                continue
            if (not _original_delivery(ctx,token) or time.monotonic()>=loading.deadline
                    or ctx.phase!="case_recheck" or vars(ctx).get("case_entry") is not entry):
                incidents.signal(ctx,"receipt",frame=frame,pending=True)
                raise RuntimeError("周本核账时限、原关或送达凭据已变化，保留待核对记录")
            clicks.confirm(ctx,frame=frame)
            # 点击确认写诊断期间也可能移窗。只在尚未进入资源事务时回原循环取新双帧。
            ctx.check()
            if frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
                incidents.signal(ctx,"motion",frame=frame,pending=True,expected="关卡列表")
                continue
            if time.monotonic()>=loading.deadline or not _original_delivery(ctx,token):
                incidents.signal(ctx,"receipt",frame=frame,pending=True,expected="关卡列表")
                raise RuntimeError("退场复核已过期或原票改变，未提交结清")
            ctx._case_recheck=state
            try:
                # 只交同关双帧实读余额，自然恢复的一点也由资源层按原票核验。
                receipts.finish(ctx,token,state.energy)
            except receipts.ResultMoved:
                # 资源层已留证并确认本笔未进写事务。旧读数失效，只用原 42 秒和剩余轮次重新核号核账。
                ctx._case_recheck=None
                continue
            break
        else:
            raise RuntimeError("周本已到账，未回读到同名选阶页，不会重打")
    ctx.log("周本本次已核账 · 次数减少一次，当前精力 "+str(state.energy))
    _notify_entry(ctx,token.owner,state,settled=True)
    ctx.log("周本复核完成 · "+state.describe())
    return state


def _defeat_site(ctx,entry,bound,frame,unclaimed):
    """战败左退已送达。原选阶留在原地，只有实见城市、主菜单或历练列表才导航回原关。"""
    from modules.management.resources import receipts
    origin=menu_recovery._scope(ctx)
    direct=None

    def check():
        ctx.check()
        receipts.check_day(ctx)
        receipts.require_settled(ctx)
        if (not unclaimed(bound) or menu_recovery._scope(ctx)!=origin
                or not ctx.same_read_scope(bound.game,bound.epoch) or bound.watch is not ctx._watch
                or bound.session is not ctx.energy_session or bound.ledger is not ctx.ledger
                or bound.run is not ctx.run_record or bound.owner!=ctx.energy_session.key):
            raise _Conflict("战败返回时原场、同号或票据变化，未继续导航")

    def landed(image):
        nonlocal direct
        page=vision.recognized(image).check_update()
        if (arrival.main_menu(image,page) and not arrival.menu_blocker(image,page)
                or arrival.has_alt(image,page) and not page.blocking_notice()
                or page.has("待办事项") and menu_recovery._training_list(image)):
            return True
        stage=tiers.preview_name(page.safe(),image)
        if stage and stage!=entry.name:
            raise _Conflict("战败退出后关卡已变化，未切换到其他关")
        if stage:
            direct=page
            return True
        return False

    image=retrying.require_view(ctx,landed,"战败退出后的落点",
                                initial=frame if frame is _recent(ctx) else None,static_until=retrying.static_window(ctx))
    check()
    if direct:
        page=direct
    else:
        # 仍持有原场订单，回到列表、城市或菜单时只走免费导航。
        if ctx.energy_session.verify_account(ctx)!=bound.owner:
            raise _Conflict("战败返回时原账号变化，未查找原关")
        check()
        ctx.log("战败已退回列表或城市，正在查找本次原关和原阶")
        page,image=_selection_page(ctx,entry.name,entry.tier,preview=True)
        check()
    # 直接退回和重新导航都可能重置高亮。只读右侧实测阶数，同阶即交原核账流程。
    title=tiers.selected_title(image,page)
    if title and tiers._matches((title.text,title.confidence),entry.name,entry.tier):
        return image,entry.energy
    # 只有核实未扣体力且周次不变后才允许恢复刚才的实际阶数。
    current,page,image=_current_entry(ctx,entry.name,image)
    if current.remaining!=entry.remaining or current.energy<entry.energy:
        raise _Conflict("战败重返原关后周次或体力已变化，未切换档位")
    if current.tier!=entry.tier:
        check()
        recent=_recent(ctx)
        if image is not recent:
            page,image=wait_entry(ctx,entry.name,initial=recent)
        chosen,image=_choose_tier(ctx,entry.name,entry.tier,page,image)
        if chosen!=entry.tier:
            raise _Conflict("未恢复战败前的实际阶数，未重新进入")
    check()
    return image,current.energy


def _defeat_return(ctx,entry,bound,order,*,unclaimed):
    """仅点击公共层核准的失败页左侧退出。退出送达和原关未扣费分开取证，不处理成功票。"""
    from modules.management.resources import receipts
    before,phase=ctx.delivered,ctx.phase
    frame=menu_recovery.leave_defeat(ctx)
    ctx.check()
    act=vars(ctx).get("_last_click")
    sent=ctx.delivered
    # 允许公共纠错已证明首击未生效后的一次普通补点；不能借别的动作或先前的退出回执。
    if (frame is None or ctx.phase!=phase or not act or act.task!=ctx.task_id or act.phase!="book_exit"
            or not act.attempted or not act.sent_at or not act.finished or act.uncertain or act.requested
            or act.retries not in (0,1) or sent!=before+1+act.retries or act.before+1!=sent
            or not ctx.same_read_scope(act.game,act.epoch)):
        raise _Conflict("未核实本次失败页的退出回执，不重新进入历练")
    ctx.phase="material_enter"
    frame,minimum=_defeat_site(ctx,entry,bound,frame,unclaimed)
    # 退出回执已独立核实。仅当确实经过免费导航，改绑已证实的末次选关或换阶送达号。
    if ctx.delivered!=sent:
        latest=vars(ctx).get("_last_click")
        if (not latest or latest is act or latest.task!=ctx.task_id
                or latest.phase not in ("material_list","material_enter") or not latest.finished
                or not latest.attempted or not latest.sent_at or latest.uncertain or latest.requested
                or latest.before<sent or latest.before+1!=ctx.delivered
                or not ctx.same_read_scope(latest.game,latest.epoch)):
            raise _Conflict("战败后原关导航送达未核清，未重新入场")
        act,sent=latest,ctx.delivered

    def read(frame):
        result=_entry_reading(frame,entry.name,entry.tier,strict=True)
        if result:
            current=result[0]
            # 只用本次原关实读。战斗期间可能自然恢复，不用旧余额推算，也不接受任何减少。
            if (current.remaining!=entry.remaining or current.energy<minimum
                    or order is not None and not order.match(current)):
                raise _Conflict("战败退出后周次、精力或本场保留量不符，未重开")
        return result

    with _read_budget(ctx):
        for (offer,page),image in _stage_evidence(
                ctx,read,expected="关卡列表",deadline=retrying.static_window(ctx),
                initial=frame if frame is _recent(ctx) else None,
                match=lambda a,b:a is not None and a[0]==b[0],issue=incidents.signal):
            if ctx.energy_session.verify_account(ctx)!=bound.owner:
                raise _Conflict("周本退场后原账号已变化，未重开")
            ctx.check()
            if image is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
                incidents.signal(ctx,"motion",frame=image,expected="关卡列表")
                continue
            receipts.require_settled(ctx)
            if (not unclaimed(bound) or ctx.delivered!=sent or vars(ctx).get("_last_click") is not act
                    or not ctx.same_window_after_shift(bound.game,bound.epoch)):
                raise _Conflict("周本失败退出后原窗或送达记录已变化，未重开")
            return _CaseReplay(bound,bound.token,order,offer,sent),page,image
    raise _Conflict("周本已退出，未核实原关原阶和未扣费，未重新入场")


def run(ctx,name,tier,*,preview=False,first=None):
    """预览只选阶。单次挑战独立完成备战、战斗、走向光环、领取与复核，绝不串入日常连刷。"""
    if preview:
        if ctx.task_id!="case_preview" or ctx.paid:
            incidents.signal(ctx,"weekly")
            raise RuntimeError("周本预览不能携带费用")
        entry,_,_=select(ctx,name,tier,preview=True)
        return entry.describe()+(" · 本周查询完成" if vars(ctx).get("case_order") else " · 已核实选阶，未入场")
    entry,party=_start(ctx,name,tier,first=first)
    order=vars(ctx).get("case_order")
    defeated=returned=None

    def play():
        nonlocal defeated
        try:
            return _play(ctx,entry,party)
        except restart.PlayError as error:
            # 仅本次明确战败可交公共退出。读盘、暂停、胜后寻奖和待核账目均不借用战败权限。
            if error.code=="battle" and not error.pending and not error.delivery_unknown:
                defeated=error.round_token
            raise

    def unclaimed(bound):
        s=vars(ctx)
        return bool(bound and bound is s.get("_round_owner") and bound.token is defeated
                    and bound.target==(entry.name,entry.tier)==s.get("last_dungeon")
                    and s.get("case_entry") is entry and s.get("case_order") is order
                    and s.get("case_started") and ctx.energy_session.case_ready(ctx)
                    and not ctx.claim_attempted and not s.get("_reward_opened") and s.get("_sent",False) is False
                    and all(s.get(k) is None for k in ("_case_opened","_case_received","_case_recheck","_case_replay"))
                    and not s.get("_case_exited") and (order is None or order.match(entry)))

    def leave_round():
        nonlocal returned
        bound=vars(ctx).get("_round_owner")
        if not unclaimed(bound):
            ctx.log("周本未确认本场战败且未领，保留现场，不退出或重开")
            return False
        # 本段只做战败退出、原关导航和未扣款核实，不在中途插入其他领取或剧情操作。
        previous=ctx.auto_monthly,ctx.story_allowed
        ctx.auto_monthly=ctx.story_allowed=False
        try:
            returned=_defeat_return(ctx,entry,bound,order,unclaimed=unclaimed)
        finally:
            ctx.auto_monthly,ctx.story_allowed=previous
        return True

    def reopen():
        nonlocal returned,entry,party
        replay,page,frame=returned
        returned=None
        if not unclaimed(replay.bound) or ctx.delivered!=replay.sent or ctx.phase!="material_enter":
            return False
        # 原关已退出，才撤销该场状态。保持公共原局、原任务时限和唯一领取份额，不重发选阶通知。
        ctx.case_started=False
        ctx.last_dungeon=None
        ctx._case_replay=replay
        try:
            entry,party=_enter_offer(ctx,entry.name,replay.offer,page,frame)
            return (ctx._case_replay.bound is replay.bound and ctx._case_replay.token is replay.token
                    and ctx._case_replay.complete(ctx) and ctx.case_started and ctx.case_entry is entry)
        finally:
            ctx._case_replay=None

    token=restart.run(ctx,"weekly",target=(entry.name,entry.tier),play=play,
                      leave=leave_round,reopen=reopen)
    with _read_budget(ctx):
        leave(ctx)
    state=verify_return(ctx,entry,token)
    # 只有原票和同一场选阶的到账核验已持久化，才能解除本场正在战斗和已开报价的导航阻挡。
    ctx.check()
    if (ctx._case_recheck is not state or ctx._case_received is not token or not ctx._case_exited
            or vars(ctx).get("_payment") is not None or token in ctx.ledger.pending()
            or token.stamp in ctx.run_record.pending or ctx.ledger.owner!=token.owner):
        incidents.signal(ctx,"receipt",pending=True)
        raise RuntimeError("周本原票或同号结算仍待核对，未返回菜单")
    ctx.case_started=False
    ctx._reward_opened=False
    ctx._case_opened=None
    return f"{entry.name} · 已打赢并领取一次，消耗 {token.cost} 点 · 本周剩余 {state.remaining}/3 · 实读精力 {state.energy}/240"
