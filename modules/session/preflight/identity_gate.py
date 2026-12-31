"""正式执行前的同号交接。UID 的取景与识别由账号识别模块处理，余额和提交锁由资料与消费模块维护。"""
from modules.recovery import incidents
from functools import wraps
from modules.management.resources import energy_clock
from modules.session.preflight import arrival


def _accept_menu(ctx,current,window):
    """本次新读数与原计划、首次绑定、当前收据及原进程窗口必须同时对应。"""
    ctx.check()
    session=vars(ctx).get("energy_session")
    # 旧手动槽位只为免费项目记账，不是自动号；不把槽位名与本轮匿名号作等值比较。
    if session is not None and session.profile in energy_clock.MANUAL and not ctx.paid:
        session=None
    owners=(vars(ctx).get("_menu_owner"),vars(ctx).get("cycle_owner"),
            getattr(vars(ctx).get("ledger"),"owner",None),getattr(session,"key",None),
            getattr(session,"expected",None),getattr(session,"_first_key",None),
            getattr(vars(ctx).get("vine_book"),"owner",None))
    if not current or energy_clock.owner_mode(current)!=energy_clock.mode(ctx.preferences):
        incidents.signal(ctx,"uid_blank")
        raise energy_clock.AccountUnreadable("本轮未核实当前账号，不进入功能")
    if any(owner not in (None,current) for owner in owners):
        from modules.session.account import corner_identity
        corner_identity.invalidate(ctx)
        incidents.signal(ctx,"uid",text_only=True)
        raise RuntimeError("当前账号与原任务不符，未继续")
    if ctx.frame_epoch!=ctx.focus_epoch and ctx.game is not window[0]:
        # 核号不要求固定页面，最后一次检查也可能作废原菜单画面。只重看原菜单，不再点待办或领取。
        from modules.session.account.menu_identity import _accepted_shift
        from modules.recovery import menu_recovery
        if _accepted_shift(ctx,*window) and menu_recovery._ready(ctx):
            origin=menu_recovery._scope(ctx)
            sent=ctx.delivered
            incidents.signal(ctx,"motion",expected="主菜单")
            arrival.require_menu(ctx,observe_only=True)
            ctx.check()
            if (not ctx.same_window_after_shift(*window) or ctx.delivered!=sent
                    or menu_recovery._scope(ctx)!=origin or not menu_recovery._ready(ctx)):
                incidents.signal(ctx,"blocked",expected="主菜单")
                raise RuntimeError("移窗后未核实原菜单和本次账号交接")
    if (ctx.focus_pending.is_set() or ctx.frame_epoch!=ctx.focus_epoch
            or (ctx.game.pid,ctx.game.hwnd)!=ctx._menu_window):
        incidents.signal(ctx,"blocked")
        raise RuntimeError("核号交接时窗口发生变化，未继续")
    ctx._menu_owner=ctx.cycle_owner=current
    return current


def verify_menu_owner(ctx):
    """核对本轮原窗和归属。已有绑定不再读号，不重开计划、不领取或消费。"""
    from modules.recovery import menu_recovery
    ctx.check()
    if (vars(ctx).get("_menu_window")!=(ctx.game.pid,ctx.game.hwnd) or not menu_recovery._ready(ctx)
            or vars(ctx).get("_menu_preserved") or vars(ctx).get("_menu_denied")):
        incidents.signal(ctx,"receipt")
        raise RuntimeError("当前还有未完成操作，未进行主菜单账号交接")
    previous=vars(ctx).get("_opening_menu",False)
    monthly=ctx.auto_monthly
    ctx._opening_menu=True
    try:
        # 分项之间仅复用本轮归属，不能用上一项的权限再处理奖励。首次接管已在 before_task 核过页面。
        if not previous:
            ctx.auto_monthly=False
            arrival.require_menu(ctx,observe_only=True,reuse=True)
        window=ctx.game,ctx.focus_epoch
        record=vars(ctx).get("energy_session")
        if record is not None and record.profile in energy_clock.TRACKED:
            current=record.verify_account(ctx,startup=True)
        else:
            current=energy_clock.identify(ctx,warmup=True,startup=True)
        return _accept_menu(ctx,current,window)
    except Exception as error:
        # 标明账号交接已被拒绝。断线诊断也不得把它变成重跑免费项的理由。
        from modules.session.account import corner_identity
        corner_identity.invalidate(ctx)
        ctx._menu_denied=True
        if not ctx.stop.is_set():
            incidents.signal(ctx,"exception",error=error,expected="自动号")
        raise
    finally:
        ctx.auto_monthly=monthly
        ctx._opening_menu=previous


def _identity_step(operation):
    """两个核号入口都早于 protect。先交本次原始异常，再由调用方停止，不能借断线重放。"""
    @wraps(operation)
    def checked(ctx,*args,**kwargs):
        from modules.control import desktop
        try:
            return operation(ctx,*args,**kwargs)
        except desktop.Stopped:
            raise
        except Exception as error:
            if not ctx.stop.is_set():
                incidents.signal(ctx,"exception",frame=getattr(error,"frame",None),error=error,expected="自动号")
            raise
    return checked


@_identity_step
def before_task(ctx, task_id, *, active, prefs, expected_account):
    """首次接管后核实指定原号和可处理的月卡，返回本任务是否允许按开局规则补读。"""
    # 月卡可能在登录或换日时挡住编号。接管成功后优先检查，不在启动器或只读检测中点击。
    # 交接只沿用本次启动的匿名归属。菜单和实际操作均重新取图。
    if vars(ctx).get("_opening_menu"):
        ctx._menu_window=(ctx.game.pid,ctx.game.hwnd)
        ctx.cycle_owner=expected_account
        from modules.session.account.corner_identity import known
        ctx.check()
        bound=known(ctx) if energy_clock.mode(prefs)==energy_clock.AUTO else None
        if bound:
            # 首帧若有月卡，必须在处理提示前交接原匿名号，不能等到绑定余额时才核对。
            ctx.cycle_owner=bound
        if task_id=="hotel" and (vars(ctx).get("hotel_choice_here") or vars(ctx).get("hotel_room_here")
                                  or vars(ctx).get("hotel_weekly_page")):
            # 续订前原地只查本轮归属，未核实的原卡不能打开其他页面。
            if not bound:
                raise RuntimeError("续订原页尚无本轮同号依据")
        else:
            arrival.require_menu(ctx)
        return True
    account_start=active and task_id in ("daily_plan","energy_read")
    if expected_account is not None:
        owner=energy_clock.identify(ctx,warmup=True,startup=account_start)
        if owner is None and account_start:
            incidents.signal(ctx,"uid_blank")
            raise RuntimeError("多次核对仍未读清账号编号")
        if owner!=expected_account:
            incidents.signal(ctx,"uid")
            raise RuntimeError("未核实同一账号，未继续计划")
    if ctx.auto_monthly:
        ctx.guard_login_reward()
    return account_start


@_identity_step
def bind_record(ctx, record, *, paid, weekly, kinds, expected_account, account_start):
    """将原执行器绑定到本次记录。免费预览、一般消费与周本继续遵守各自的核对时机。"""
    window=ctx.game,ctx.focus_epoch
    if paid and not weekly:
        from modules.management.orchestration import task_timing
        task_timing.mark("verify_account")
        record.authorize(ctx,kinds,expected_account=expected_account,startup=account_start)
    elif vars(ctx).get("_opening_menu"):
        # 周本只在此核实本号。仍要在同名选阶和实际消费前执行原授权、报价与查锁。
        verify_menu_owner(ctx)
        return
    else:
        # 周本入口可能从主菜单进入。先绑定可见账号，最迟在同名选阶页强制验号和查锁。
        if expected_account is not None:
            if record.verify_account(ctx,startup=account_start)!=expected_account:
                incidents.signal(ctx,"uid")
                raise RuntimeError("本轮账号有变化，未继续")
        else:
            # 未绑定的免费刷新仍可展示临时数值，绝不拿余额推断身份或套用上一次的号。
            probe=account_start and record.profile==energy_clock.AUTO
            record.bind(ctx,warmup=probe,startup=probe)

    if vars(ctx).get("_opening_menu"):
        _accept_menu(ctx,record.key,window)
