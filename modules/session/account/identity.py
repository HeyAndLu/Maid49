"""在本次任务内连续核对自动账号，或检查已选本机单号的归属。"""
from modules.recovery import incidents, retrying

from dataclasses import dataclass,replace
import sqlite3
import pywintypes
from modules.control.vision import vision

from modules.session.account.profiles import AUTO, SINGLE, check_mode, mode
from modules.session.account.uid_reader import _uid_frame, _travel_check


class AccountUnreadable(RuntimeError):
    """仅表示当前页缺少连续同号证据，不包括换号、账本异常、急停或收费状态不明。"""


@dataclass(repr=False)
class _AccountRead:
    """一次任务内的临时读号证据。seen 只否决冲突，绝不用于补字、跳过新帧或写入反馈。"""
    seen:str|None=None
    # 明文仅在本次同步核号栈内用于冲突否决，不进入 ctx、停止句柄、反馈或持久记录。
    issue:str="ac_layout"
    recovered:bool=False
    disputed:bool=False


def _read_identifier(ctx,*,warmup,allow_monthly,trial=False,proof=None):
    """只在本模块内存中核对连续两帧的编号。允许首屏淡入和一次换日提示，领后复核不再处理提示。"""
    # 防止将来新增的直读分支绕开玩家选择。单号模式在上层完成窗口与归属检查。
    check_mode(AUTO,ctx.preferences)
    from modules.session.account import corner_identity, menu_identity
    evidence=proof if proof is not None else _AccountRead()
    menu=bool(vars(ctx).get("_opening_menu") and not trial and not vars(ctx).get("_monthly"))
    if menu and not allow_monthly and menu_identity.returning_to_menu(ctx):
        # 月卡领后需回填同步调用方的回执。原页读清也不能跳过这个交接。
        return menu_identity.read_menu_identifier(ctx,warmup=warmup,allow_monthly=False)
    if not trial and not vars(ctx).get("_monthly"):
        waiting=menu and vars(ctx).pop("_uid_needs_agenda",False)
        digits=None if waiting else corner_identity.direct(ctx,proof=evidence,agenda_fallback=menu)
        if digits:
            return digits
        if menu:
            ctx.log("左下角未读清，转待办核号")
            incidents.signal(ctx,"read",expected="自动号",text_only=True)
            return menu_identity.read_menu_identifier(ctx,warmup=warmup,allow_monthly=allow_monthly,proof=evidence)
    # 月卡、试跑和原地业务不为补号离开当前现场。保留刚才实读过的明确读数，仅用于否决。
    seen=evidence.seen
    previous=False
    last_epoch=None
    # 只记录冲突证据，不向其他任务开放开局专用角标补读。每轮最多再取一张相邻帧。
    def read_strip(strip,travel=False):
        value=_uid_frame(strip,hub_context=ctx if travel else None,trial=trial,
                         proof=evidence,allow_corner=proof is not None)
        if evidence.disputed:
            corner_identity.invalidate(ctx)
            ctx._menu_denied=True
            incidents.signal(ctx,"uid",expected="自动号",text_only=True)
            raise RuntimeError("同一帧的账号完整读数冲突，停止核对")
        return value

    misses=0
    for index in range(2*(retrying.MAX_RETRIES+1)):
        ctx.check()
        if index:
            if previous:
                ctx.wait(.08)
            else:
                misses+=1
                if not retrying.wait_retry(ctx,misses,deadline=getattr(ctx,"end",None),report=False):
                    break
        # 白底棋盘的备用核对仅限不涉及消费的行程刷新，原流程的账号读数不共用本次证据。
        travel=_travel_check(ctx)
        epoch=getattr(ctx,"focus_epoch",None)
        if last_epoch!=epoch:
            # 不能把切窗前后的两次读数拼成连续帧，保留此前看到的明确账号用于冲突否决。
            previous=False
        try:
            # 仅在本次核号内读取经窗口看护确认的扩展角标，不向日志或上下文传出原图。
            strip=ctx.account_search_strip()
        except Exception as error:
            if not isinstance(error,RuntimeError) or not vision.dark_frame(error):
                if not ctx.stop.is_set():
                    incidents.signal(ctx,"exception",error=error,expected="自动号",text_only=True)
                raise
            incidents.signal(ctx,"read",error=error,text_only=True)
            previous=False
            continue
        # 编号不进入全屏截图、日志、报错或界面。第二帧读数独立核对，不复用上一次候选。
        try:
            current=read_strip(strip,travel)
        except Exception as error:
            # 独立角标仅在内存内核号，不能作失败附件或在重试前补拍。
            if not ctx.stop.is_set():
                incidents.signal(ctx,"exception",error=error,expected="自动号",text_only=True)
            raise
        finally:
            strip=None
        # 先保留原帧的明确冲突或缺号。检查焦点可能清掉这张图，但不能清掉冲突。
        if ctx.stop.is_set():
            ctx.check()
        if current and seen is not None and current!=seen:
            corner_identity.invalidate(ctx)
            ctx._menu_denied=True
            evidence.disputed=True
            incidents.signal(ctx,"uid",expected="自动号",text_only=True)
            if proof is not None:
                from modules.management.orchestration import feedback
                feedback.detail(ctx,"ac_conflict")
            raise RuntimeError("连续核对时读到不同账号")
        if not current:
            incidents.signal(ctx,"uid_blank",attempt=misses+1,text_only=True)
        ctx.check()
        if trial and index==3:
            ctx.log("选阶画面正在变化，原地核对本次账号")
        # 换日卡仅在首帧缺号时补查，领后仍须重新实读两次同号。
        if not current:
            if allow_monthly and index==0 and (guard:=getattr(ctx,"guard_login_reward",None)):
                guard()
            previous=False
            continue
        seen=current
        if proof is not None:
            proof.seen=seen
        if epoch!=getattr(ctx,"focus_epoch",None) or (epoch is not None and ctx.focus_pending.is_set()):
            previous=False
            continue
        if previous:
            return current
        last_epoch=epoch
        previous=True
    return None


def _retry_identifier(ctx,proof):
    """保留旧导入名。只可从已核实主菜单进入待办，补读期间不插入领奖。"""
    if not vars(ctx).get("_opening_menu") or vars(ctx).get("_monthly"):
        return None
    return _read_identifier(ctx,warmup=True,allow_monthly=False,proof=proof)


def _single_owner(ctx):
    """单号只核对原窗口、急停和本轮记录归属，不截图、推断或复用任何 UID。"""
    check_mode(SINGLE,ctx.preferences)
    ctx.check()
    state=vars(ctx)
    session=state.get("energy_session")
    owners=[state.get("_menu_owner"),state.get("cycle_owner"),getattr(state.get("ledger"),"owner",None),
            getattr(state.get("vine_book"),"owner",None)]
    if session is not None:
        if session.profile!=SINGLE or session.book.profile!=SINGLE:
            raise RuntimeError("账号记录方式已变化，未使用单号记录")
        owners.extend((session._first_key,session.key,session.expected))
    if any(owner not in (None,SINGLE) for owner in owners):
        raise RuntimeError("当前账号与原计划不符")
    return SINGLE


def identify(ctx,book=None,*,warmup=False,startup=False,corner_only=False,evidence=None):
    """一次任务先双帧核号，同一进程、窗口和本轮归属一致时直接沿用。"""
    from modules.session.account import corner_identity
    # 仅做预检交接时按当前记录方式核对。原窗绑定可用、单号或未读清时都无需临时开库。
    profile=book.profile if book is not None else mode(ctx.preferences)
    check_mode(profile,ctx.preferences)
    if profile==SINGLE:
        corner_identity.invalidate(ctx)
        return _single_owner(ctx)
    if profile==AUTO:
        ctx.check()
        if vars(ctx).get("_menu_denied"):
            corner_identity.invalidate(ctx)
            incidents.signal(ctx,"uid",text_only=True)
            raise RuntimeError("本轮账号交接已失效，不能沿用原绑定")
        bound=corner_identity.known(ctx)
        if bound:
            return bound
    from modules.management.orchestration import feedback
    # 业务内部即使以 startup=True 复核余额，也只能留在原页；不能离开报价或选阶现场。
    state=vars(ctx)
    checking=bool(startup and warmup and ctx.task_id in ("preflight","daily_plan","energy_read")
                  and not state.get("_account_pages") and not state.get("_reconnecting"))
    local=(checking or state.get("task_id") in ("daily_plan","energy_read")) and not (
        state.get("_payment") or state.get("cost_token") or state.get("_monthly")
        or state.get("_sent") or state.get("_committing") or state.get("claim_attempted"))
    proof=evidence if evidence is not None else _AccountRead() if local else None
    if checking:
        feedback.detail(ctx,"ac_read")
    if corner_only:
        if profile!=AUTO or not state.get("_opening_menu") or state.get("_monthly"):
            return None
        digits=corner_identity.direct(ctx,proof=proof,agenda_fallback=True)
        if not digits:
            ctx._uid_needs_agenda=True
            return None
    else:
        digits=_read_identifier(ctx,warmup=warmup,allow_monthly=True,proof=proof)
    if not digits:
        if proof is not None and warmup:
            feedback.detail(ctx,"ac_single" if proof.seen else proof.issue)
            feedback.detail(ctx,"ac_missing")
        return None
    # 读清与本机归属分开诊断。映射缺失时沿用原账本的拒绝逻辑，不建新的代号绕开历史记录。
    if proof is not None and proof.recovered:
        feedback.detail(ctx,"ac_corner")
    game,epoch=ctx.game,ctx.focus_epoch
    try:
        if book is None:
            from contextlib import closing
            from modules.management.resources.book import Book
            with closing(Book(profile=profile)) as mapping:
                owner=mapping.identity(digits)
        else:
            owner=book.identity(digits)
    except (ValueError,OSError,sqlite3.Error,pywintypes.error) as error:
        incidents.signal(ctx,"exception",error=error,expected="自动号",text_only=True)
        if proof is None:
            raise
        feedback.detail(ctx,"ac_data")
        raise RuntimeError("本机账号映射无法核实") from error
    except Exception as error:
        if not ctx.stop.is_set():
            incidents.signal(ctx,"exception",error=error,expected="自动号",text_only=True)
        raise
    if state.get("_menu_owner") not in (None,owner):
        corner_identity.invalidate(ctx)
        ctx._menu_denied=True
        incidents.signal(ctx,"uid",text_only=True)
        feedback.detail(ctx,"ac_conflict")
        raise RuntimeError("当前账号与本轮核实的账号不同")
    ctx.check()
    if not ctx.same_read_scope(game,epoch):
        corner_identity.invalidate(ctx)
        incidents.signal(ctx,"motion",text_only=True)
        raise retrying.FrameChanged("核实账号归属期间原窗口失效，未建立绑定")
    # 原计划归属与是否启用角标补读无关。周本和已领后复核同样不能改绑。
    if state.get("cycle_owner") not in (None,owner):
        corner_identity.invalidate(ctx)
        ctx._menu_denied=True
        incidents.signal(ctx,"uid",text_only=True)
        feedback.detail(ctx,"ac_conflict")
        raise RuntimeError("当前账号与原计划不符")
    if profile==AUTO:
        corner_identity.bind(ctx,owner)
    if checking and proof is not None:
        feedback.detail(ctx,"ac_stable")
    return owner
