"""同一执行器内的正常交接。只由已结清的成功分支调用，异常和急停不自动清场。"""
from modules.recovery import incidents, retrying
from modules.session.preflight import arrival, identity_gate
from modules.recovery import menu_recovery
from modules.control.vision import vision


def _check(ctx):
    """核对开局记录、窗口和在途动作。不能用当前帧覆盖起始窗口或清除未结凭据。"""
    ctx.check()
    state=vars(ctx)
    if (not state.get("_menu_owner") or state.get("_menu_preserved")
            or state.get("_menu_window")!=(ctx.game.pid,ctx.game.hwnd)
            or not menu_recovery._ready(ctx) or state.get("_replay_stage")
            or state.get("_daily_coffee") is not None):
        raise RuntimeError("主菜单交接缺少原窗口、原账号或已结清的任务状态，未继续")


def _leave_reward(ctx):
    """奖励点仅开菜单。只有看护明确未按下且发送数没变，才重新取证。"""
    from modules.control import screen_guard
    from modules.session.navigation import field, panels
    sent=ctx.delivered
    for attempt in range(retrying.MAX_RETRIES+1):
        if attempt and not retrying.wait_retry(ctx,attempt,deadline=ctx.end,report=False):
            break
        _check(ctx)
        frame=retrying.observe(ctx)
        if frame is None:
            incidents.signal(ctx,"read",expected="主菜单")
            continue
        try:
            if (frame is ctx._frame and ctx.frame_epoch==ctx.focus_epoch and not ctx.focus_pending.is_set()
                    and arrival.verified_menu(frame)):
                return
        except vision.TimedOverlay as error:
            incidents.signal(ctx,"read",frame=frame,error=error,expected="主菜单")
            continue
        if not panels.reward_exit_ready(ctx,frame):
            incidents.signal(ctx,"read",frame=frame,expected="主菜单")
            continue
        _check(ctx)
        if ctx.delivered!=sent:
            raise RuntimeError("战后复核期间出现其他输入，未打开菜单")
        if frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
            incidents.signal(ctx,"motion",frame=frame)
            continue
        ctx.phase="menu"
        try:
            ctx.key("esc",.06)
        except screen_guard.NavChanged as error:
            # 临按图在公共看护内登记，不能用按键前的奖励图替代。
            ctx.check()
            if ctx.delivered==sent:
                incidents.signal(ctx,"motion",error=error)
                continue
            incidents.signal(ctx,"back",error=error,expected="主菜单")
        if ctx.delivered!=sent+1:
            raise RuntimeError("战后开菜单未确认送达，未重复按键")
        panels.wait_page(ctx,lambda p:field.menu_title(p.safe()) and not p.blocking_notice(),
                         "战后主菜单",region="agenda")
        return
    incidents.signal(ctx,"timeout",expected="主菜单")
    raise RuntimeError("战后入口持续变化，未发送菜单键")


def finish(ctx, *, stage=None):
    """正常收尾，只有原窗口主菜单新帧复核通过才返回。stage 仅指本次实际打开的副本。"""
    previous=ctx.auto_monthly,ctx.story_allowed,ctx.phase
    try:
        _check(ctx)
        origin=menu_recovery._scope(ctx)
        owner=ctx._menu_owner
        ctx.auto_monthly=ctx.story_allowed=False
        if vars(ctx).get("_menu_reward"):
            _leave_reward(ctx)
        else:
            # 上一行配队的关名可能仍在 ctx.party_stage，不能替后续免费任务证明选阶页。
            target=vars(ctx).get("_menu_stage")
            if target is None and ctx.task_id in ("hero_preview","gear_preview","book_preview","case_preview","case_run"):
                target=stage
            if not menu_recovery.to_menu(ctx,stage=target,handoff=True):
                incidents.signal(ctx,"back")
                raise RuntimeError("未回到主菜单，未交接")
        # 两条返回路径均已在当前帧认出菜单。普通退层还有拼图区兜底，补查上层遮挡即可。
        # 移位或换帧只重读终点，不重按 Esc，不在整轮补读外再套一轮。
        image=ctx._frame
        game,epoch,sent=ctx.game,ctx.focus_epoch,ctx.delivered
        reward=bool(vars(ctx).get("_menu_reward"))
        def destination(fresh):
            if fresh is image:
                return reward or not arrival.menu_blocker(fresh)
            return arrival.verified_menu(fresh,vision.recognized(fresh).safe())
        retrying.require_view(ctx,destination,"交接主菜单",initial=image,
                             static_until=retrying.static_window(ctx))
        # require_view 返回前已调用 ctx.check 并核实帧、焦点代次、原步骤及送达数。
        if (owner!=ctx._menu_owner or origin!=menu_recovery._scope(ctx) or sent!=ctx.delivered
                or not ctx.same_read_scope(game,epoch) or not menu_recovery._ready(ctx)
                or vars(ctx).get("_daily_coffee") is not None):
            incidents.signal(ctx,"blocked")
            raise RuntimeError("主菜单复核期间任务、窗口或进度变化，未交接")
        ctx._menu_reward=False
        ctx._menu_stage=None
        ctx.log("已复核原窗口主菜单 · 待办事项与下排菜单标志一致")
    except Exception as error:
        if not ctx.stop.is_set():
            incidents.signal(ctx,"exception",error=error,expected="主菜单")
        raise
    finally:
        ctx.auto_monthly,ctx.story_allowed,ctx.phase=previous


def handoff(ctx, *, stage=None):
    """独立分项只沿用本轮已建立的同号绑定。真实重连、失效与未完成绑定仍交原核号入口。"""
    from modules.session.account import corner_identity
    try:
        finish(ctx,stage=stage)
        owner=ctx._menu_owner
        window=ctx.game,ctx.focus_epoch
        record=vars(ctx).get("energy_session")
        # 未初始化的记录仍交给 verify_account 建立首号。不能仅凭菜单上次的代号代替绑定。
        ready=(record is None or record.profile==record.book.profile==corner_identity.AUTO
               and record.key==record._first_key==owner)
        bound=corner_identity.known(ctx) if ready else None
        current=(identity_gate._accept_menu(ctx,bound,window) if bound
                 else identity_gate.verify_menu_owner(ctx))
        if current!=owner:
            incidents.signal(ctx,"uid")
            raise RuntimeError("当前账号与上一项不一致，未开始下一项")
        _check(ctx)
    except Exception as error:
        if not ctx.stop.is_set():
            incidents.signal(ctx,"exception",error=error,expected="主菜单")
        # 交接中断不能被外层当作尚未执行的免费起点重跑。保留原异常供急停与诊断处理。
        corner_identity.invalidate(ctx)
        ctx._menu_denied=True
        raise
    ctx.log("已回主菜单，沿用本轮已核账号" if bound else "主菜单同号核实完成，可以开始下一项")
