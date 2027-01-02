"""红藤执行入口。由任务运行器校验后调用，沿用本次控制器和授权。"""
from functools import wraps

from modules.control import desktop
from modules.recovery import incidents
from modules.vine import reading, vine
from modules.session.navigation import activities
from modules.management.resources import energy_clock
from modules.vine.strategy import direction


def _reported(operation):
    """在入口交回公共调度前报告业务首错。只交原判定图，未知异常不据此重放整局。"""
    @wraps(operation)
    def invoke(ctx,*args,**kwargs):
        try:
            # 回厅证明只属于这次业务，交还后由公共层核实本次结果。
            vars(ctx).pop("_vine_lobby_confirmed",None)
            vars(ctx).pop("_vine_free_departure",None)
            return operation(ctx,*args,**kwargs)
        except desktop.Stopped:
            raise
        except Exception as exc:
            act=vars(ctx).get("_last_click")
            pending=bool(vars(ctx).get("_payment") or getattr(vars(ctx).get("run_record"),"pending",None)
                         or act and not act.finished and (act.attempted or act.uncertain or act.sent_at))
            incidents.signal(ctx,"exception",frame=vars(ctx).get("_frame"),error=exc,pending=pending)
            # 外层 protect 统一分类所有异常。这里仅保留原图，不重复登记另一种终态。
            raise
        finally:
            vars(ctx).pop("_vine_terminal",None)
    return invoke


def _vine_book(ctx,settings,paid):
    """构筑进度默认只保留在内存。启用本机保存后也只对已识别的同一账号、本次进程使用。"""
    from modules.vine.vine_history import Session
    owner=None
    if ctx.preferences.save_vine:
        if not settings.resume:
            # 普通入口沿用本轮刚核实的菜单账号。接手原局不会进入菜单，仍就地核对。
            ctx.check()
            owner=vars(ctx).get("_menu_owner")
            if (not owner or vars(ctx).get("_menu_window")!=(ctx.game.pid,ctx.game.hwnd)
                    or owner!=vars(ctx).get("cycle_owner") or ctx.focus_pending.is_set()
                    or ctx.frame_epoch!=ctx.focus_epoch and not any(
                        stamp==ctx.frame_epoch and ctx.same_read_scope(game,stamp)
                        for game,stamp in vars(ctx).get("_shift_chain",()))
                    or vars(ctx).get("_menu_denied") or vars(ctx).get("_menu_preserved")):
                raise RuntimeError("竞秘构筑记录未能对应本次主菜单，未进入")
            if paid and ctx.energy_session.verify_account(ctx)!=owner:
                raise RuntimeError("竞秘行程账号与本次主菜单不一致，未进入")
        elif paid:
            owner=ctx.energy_session.verify_account(ctx)
        else:
            from contextlib import closing
            import sqlite3
            try:
                opened=energy_clock.Book(profile=energy_clock.mode(ctx.preferences))
            except (OSError,sqlite3.Error) as exc:
                # 仅限免费原地接手时开启可选存档失败。正式核号、账户冲突和在途保护原样上抛。
                incidents.signal(ctx,"read",error=exc)
                ctx.log("本轮未打开构筑暂存所需的本地记录，沿用现场识别")
            else:
                with closing(opened) as book:
                    owner=energy_clock.identify(ctx,book)
        if owner is None:
            ctx.log("未核实本次账号，不读取或保存本局进度")
    ctx.vine_book=Session(ctx,owner=owner)


@_reported
def preview(ctx, task_id, settings):
    """预览红藤，返回任务摘要。"""
    role={"chapter":settings.vine_chapter} if settings.vine_chapter else {}
    result=activities.preview(ctx,task_id.split("_")[0],level=settings.level,room=settings.vine_level,**role)
    return result


@_reported
def reward(ctx, plan):
    """按已确认行程处理胜局奖励，返回任务摘要。"""
    from modules.vine import vine_reward
    result=vine_reward.complete(ctx,plan)
    return result


# 与 registry.task_error 的完整保留原因配对。只用于说明本轮结果，不给退出或领取授权。
_RETAINED={
    "竞秘成功":"竞秘成功，本次未领取行程奖励，尚未确认返回大厅",
    "竞秘失败":"竞秘失败，本次未领取行程奖励，尚未确认返回大厅",
}


def _unclaimed(ctx):
    """只核本次控制器未提交行程领取且没有未明送达或待核原单。"""
    from modules.recovery import supervisor
    state=vars(ctx)
    history=state.get("run_record")
    return (ctx.task_id=="vine" and not ctx.claim_attempted and state.get("_sent",False) is False
            and state.get("_registered_charge") is None and not state.get("_menu_denied")
            and getattr(history,"pending",None) is not None and not getattr(history,"_unresolved",False)
            and not supervisor._pending(ctx))


def free_handoff_note(ctx):
    """只消费本次免费结算的实测去向。主菜单由后续 finish 独立核实。"""
    departure=vars(ctx).pop("_vine_free_departure",None)
    if not departure or vars(ctx).get("_vine_lobby_confirmed") is not True or ctx.paid or not _unclaimed(ctx):
        return None
    outcome,destination=departure
    place={"room":"空闲包厢列表","lobby":"竞秘大厅"}.get(destination)
    if outcome in _RETAINED and place:
        return f"竞秘单局 · {outcome}，已离开结算，未领行程奖励，已核实{place}，待核实主菜单"
    return None


def _finish_free(ctx, result):
    """核对本局真实终页，沿用逐关模式的非消费返回路径，返回实测胜负与去向。"""
    from modules.control.vision import vision
    from modules.vine import table, vine_series
    origin=vars(ctx).pop("_vine_terminal",None)
    if not origin or not result.startswith(origin[2]):
        raise RuntimeError("未取得本次红藤终页记录，保留当前画面")
    bound,original,record=origin
    def clear():
        ctx.check()
        if (not reading.same_scope(ctx,bound) or ctx.task_id!="vine" or ctx.phase!="vine_result"
                or ctx.paid or ctx.claim_attempted or ctx.ledger and ctx.ledger.pending()
                or getattr(ctx.run_record,"pending",None) or vars(ctx).get("_payment")
                or vars(ctx).get("_reward_quote") or vars(ctx).get("cost_token")
                or getattr(vars(ctx).get("vine_book"),"change_pending",False)):
            raise RuntimeError("红藤原局、结算或在途动作尚未核清，保留当前画面")
    clear()
    # 平移清空旧图时用本轮新帧恢复同一终页。统计可补齐先前漏读的字段，不接受已读内容改变。
    expected=record.split(" · ")
    check=reading.Step(ctx)
    initial=ctx._frame
    for frame in check.watch(initial=initial):
        if frame is None:
            continue
        if frame is not initial:
            clear()
        if frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
            continue
        page=vision.recognized(frame).safe()
        if page.blocking_notice():
            raise RuntimeError("红藤结算有未确认提示，保留当前画面")
        terminal=table._terminal_result(page)
        if not terminal:
            continue
        layout,summary=terminal
        fields=summary.split(" · ")
        if layout!=original or fields[0]!=expected[0]:
            incidents.signal(ctx,"wrong_view",frame=frame,expected="结算")
            raise RuntimeError("本局胜负和结算去向未能对应，保留当前画面")
        if not set(expected)<=set(fields):
            continue
        if layout=="展示":
            from modules.vine import vine_reward
            if not vine_reward.free_exit(ctx,page,frame):
                continue
        if check.check() and frame is ctx._frame:
            break
    else:
        incidents.signal(ctx,"timeout",frame=check.frame,expected="结算")
        raise RuntimeError("未能重新核实本局免费退出页，保留当前画面")
    ctx.log("竞秘单局 · "+summary.split(" · 已停在")[0])
    # 统计文字比继续提示先显现。保留刚取得的胜负和分数，不能拿同一张
    # 还没有按钮的图再次找按钮。后续仍由结算流程定位，不预点也不代领。
    if layout=="统计" and not page.has("点击空白处继续"):
        ctx.log("红藤结算 · 统计已读到，等继续提示出现")
        frame=None
    destination=vine_series.conclude(ctx,won=summary.startswith("竞秘成功"),initial=frame)
    if destination not in ("room","lobby"):
        raise RuntimeError("未证实本局已回到竞秘大厅或列表")
    ctx._vine_lobby_confirmed=True
    ctx._vine_free_departure=(fields[0],destination)
    return summary.split(" · 已停在")[0]+" · 已离开结算，未领行程奖励"


@_reported
def run(ctx, settings, paid, advancing, plan):
    """执行红藤并在离局时撤销本局状态，返回任务摘要。"""
    if settings.build_deck:
        _vine_book(ctx,settings,paid)
    first_room=None
    if not settings.resume:
        screen,frame=activities.prepare(ctx,"vine",chapter=settings.vine_chapter)
        if not advancing and not paid and not settings.tutorial_clues and screen.room and not screen.room.progress:
            first_room=frame,reading.scope(ctx)
        if screen.room and screen.room.progress:
            # 大厅已经双帧确认旧局，后续不再代领月卡，包括切换包厢和等待进入牌桌时。
            ctx.auto_monthly=False
    # 只让本次牌局读取已确认的方向，不能从接手记录继承选购授权。
    ctx.build_direction=settings.build_direction
    # 普通牌局优先使用专门的归焦逻辑，先对照原手牌与购买回执再继续。教程和行程领取沿用各自流程。
    ctx.vine_focus_requested=bool(settings.vine_focus and not paid and plan is None and not settings.tutorial_clues)
    ctx.vine_auto_focus=ctx.vine_focus_requested and settings.focus_game is True
    try:
        if advancing:
            from modules.vine import vine_series
            result=vine_series.progress(ctx,screen,settings)
        else:
            result = vine.run(ctx,difficulty=settings.vine_level,resume=settings.resume,
                              tutorial_clues=settings.tutorial_clues,build_deck=settings.build_deck,first_room=first_room)
    finally:
        # 离开当前牌局即解除等待资格。异常记录、返回城市、下一任务均不得延用。
        ctx.vine_focus=None
        ctx.vine_focus_requested=ctx.vine_auto_focus=False
        ctx.build_direction=direction.AUTO
    # 没有实际完成本局出牌时，旧的结算图绝不能触发新行程。未明确勾选时仍停在统计页。
    if plan is not None and ctx.vine_won_report:
        from modules.vine import vine_reward
        won=ctx.vine_won_report
        result=won+" · "+vine_reward.complete(ctx,plan,won)
    if settings.vine_finish_free and not paid and plan is None and not advancing and not settings.tutorial_clues:
        result=_finish_free(ctx,result)
    if not advancing and not settings.resume and not vars(ctx).get("_vine_lobby_confirmed"):
        # 先保留通用原因。只有本次终页和实际返回一致、无未清动作时才说明胜负与未领。
        ctx._menu_preserved="竞秘仍在结算、待选择或尚未确认返回大厅"
        terminal=vars(ctx).get("_vine_terminal")
        if (terminal and isinstance(result,str) and ctx.phase=="vine_result"
                and reading.same_scope(ctx,terminal[0])):
            summary=terminal[2]
            outcome=summary.partition(" · ")[0]
            if (outcome in _RETAINED and (result==summary or result.startswith(summary+" · "))
                    and _unclaimed(ctx)):
                ctx._menu_preserved=_RETAINED[outcome]
    return result
