"""普通副本的战斗、战后寻奖和原关退出判据。重开次数和身份交给公共层核实。"""
from modules.dungeon import click_result, reading
from modules.recovery import incidents, restart, retrying
import time

from modules.control.vision import vision
from modules.dungeon import locating
from modules.dungeon.repeat import beacon
from modules.recovery import menu_recovery
from modules.management.orchestration.feedback import reward as record_reward


# 保留任务层原有的总时限。单场是否可再开由公共层单独核实。
EXTRA_SECONDS=3*420


def fight(ctx,*,boss,quota=None):
    """一次真实入场对应一份重开机会。战败和后续寻奖共享，重开不会重发结算页的再战。"""
    from modules.combat import duel
    entry=vars(ctx).get("last_dungeon")
    progress=_progress(quota)
    defeat=None
    ctx._dungeon_replayed=False

    def play():
        nonlocal defeat
        with click_result.outcome(ctx,"battle") as outcome:
            try:
                done,result=duel.run(ctx,boss=boss)
            except restart.PlayError as error:
                # duel 只有明确的失败结算会报 battle。暂停、超时、未入场和未确认结果均不签发退出。
                if error.code=="battle":
                    defeat=vars(ctx).get("_round_owner")
                raise
            if not done or not result or "失败" in result:
                restart.fail(ctx,"battle",frame=ctx._frame)
            outcome.confirm(ctx._frame)
        return done,result

    if not entry or vars(ctx).get("_trial_row") is not None:
        # 无本次入场记录的接手任务不能获得退出或重开的权限。
        return play()
    name,tier=entry

    def eligible():
        return (defeat is not None and defeat is vars(ctx).get("_round_owner") and not ctx._dungeon_replayed
                and _progress(quota)==progress and _can_replay(ctx,name,tier,quota) and menu_recovery._ready(ctx))

    def leave():
        if ctx.phase not in ("battle","hero_fight","gear_fight") or not eligible():
            return False
        phase,before=ctx.phase,ctx.delivered
        ctx._dungeon_defeat=(defeat,quota,progress)
        try:
            frame=menu_recovery.leave_defeat(ctx)
        finally:
            ctx._dungeon_defeat=None
        action=vars(ctx).get("_last_click")
        if (frame is None or ctx.phase!=phase or not action or action.task!=ctx.task_id or action.phase!="book_exit"
                or not action.attempted or not action.sent_at or not action.finished or action.uncertain or action.requested
                or action.retries not in (0,1) or ctx.delivered!=before+1+action.retries or action.before+1!=ctx.delivered
                or not ctx.same_read_scope(action.game,action.epoch)):
            return False
        return menu_recovery.to_menu(ctx,stage=name,handoff=True) is True

    def reopen():
        return eligible() and _open_original(ctx,name,tier,quota)

    return restart.run(ctx,"dungeon",target=tuple(entry),play=play,leave=leave,reopen=reopen)


# 允许上一场已经核销的历史发送记录，同时拒绝本场交互、凭据和未结结果。
_IN_FLIGHT=("_payment","cost_token","_reward_quote","_again","_reward_delivery","_reward_success",
            "_reward_result","_monthly","_dungeon_entry","_tier_choice","_combat","_map_pending","_reward_panel")


def _progress(quota):
    """同一份连刷计划才有领取资格。单场无额度，不能由恢复路径新建计划。"""
    return (quota.completed,quota.planned) if quota is not None else None


def _can_replay(ctx,name,tier,quota):
    """核实本次原关原阶、同号和账目。普通单场重进仍只接近，连刷不增加份数。"""
    from modules.management.daily_plan import daily_plan
    state=vars(ctx)
    ledger=state.get("ledger")
    session=state.get("energy_session")
    owner=state.get("_menu_owner")
    if (name not in daily_plan.STAGES or type(tier) is not int or tier not in range(1,7)
            or state.get("last_dungeon")!=(name,tier) or not owner or ctx.focus_pending.is_set()
            or any(state.get(key) is not None for key in _IN_FLIGHT)
            or state.get("_reward_opened") or ctx.run_record.pending or ledger and ledger.pending()
            or getattr(session,"key",None) not in (None,owner) or getattr(ledger,"owner",None) not in (None,owner)):
        return False
    if quota is None:
        return not ctx.paid and ctx.task_id in ("hero","books","gear","sequence")
    return bool(ctx.task_id in ("repeat","daily_plan") and ctx.paid and session and ledger and session.key==owner==ledger.owner
                and quota.stage==name and quota.tier==tier and quota.planned and not quota.pending
                and quota.completed<quota.planned and quota.unclaimed)


def defeat_allowed(ctx):
    """只在本场明确失败后的左退期间认可历史已结清的领取，未结算的动作仍由公共层阻断。"""
    state=vars(ctx)
    bound,quota,progress=state["_dungeon_defeat"]
    return bool(bound is state.get("_round_owner") and bound.task==ctx.task_id and bound.watch is ctx._watch
                and bound.run is ctx.run_record and bound.owner==state.get("_menu_owner")
                and bound.session is state.get("energy_session") and bound.ledger is state.get("ledger")
                and _progress(quota)==progress and _can_replay(ctx,*bound.target,quota)
                and menu_recovery._ready(ctx,stranded=True))


def _walk_landing(frame,page,name):
    """仅确认还须靠近的同名沙漏。交互栏必须空，后续仍由各关的走近、开启和选阶分别授权。"""
    from modules.dungeon import gear, hero, material_cards, materials
    from modules.session.navigation import field, panels
    if (not page.world() or page.battle_objective() or not materials._empty_interaction(page,frame)
            or page.has("进入历练","挑战中","教学") or locating.other_gate_action(page)
            or any(t.text in (*material_cards.DESTINATIONS,*gear.NAMES,hero.NAME) and t.text!=name
                   for t in page.labels)):
        return False
    # 沿用原入口的正面走近判据，不能只凭“没看见奖励”推断已经回到沙漏。
    if name in (hero.NAME,panels.BOOK):
        title=field.target(page,"hero_walk" if name==hero.NAME else "book_walk")
        if not title and name==panels.BOOK:
            # 同名传送后的四米路标和奖励都可能是双书页。先分辨奖励光圈，米数本身不代表入口。
            label=panels.tracked(page)
            if label and label.bounds and panels._book_icon(frame,label):
                aim=beacon.locate(frame)
                return aim is None or beacon.ring_center(frame,aim) is None
            return False
    elif name in gear.NAMES:
        title=locating.page_label(page,(name,),(755,12,996,392)) if gear.title_location(page,name) else None
    else:
        title=materials.landing(page,name,frame)
    return bool(locating.measured(title) and title.text==name)


def check_return(ctx,name,*,initial=None):
    """同一关传送后先找原奖励，旧奖励消退后才允许走近同名沙漏。不得重传或重发领取。"""
    if vars(ctx).get("_replay_stage")!=name:
        return
    from modules.dungeon import gear, hero, material_cards
    from modules.recovery import clicks

    # 同名落点的加载沿用原 39 秒。试跑实测旧奖励约五分钟才消退，只有见到旧奖才延长一次。
    until=min(ctx.end,time.monotonic()+39)
    game,epoch,phase,sent=ctx.game,ctx.focus_epoch,ctx.phase,ctx.delivered
    trip=ctx._travel_read
    scope=menu_recovery._scope(ctx)
    resume,stationary=ctx._replay_prompt
    # 一次传送只接近一次。补走后的迟到提示可原地接回，绝不再次借用传送前的步行方向。
    arrival=None
    wait_start=progress_at=None
    hits=0
    rounds=None
    while time.monotonic()<until:
        ctx.check()
        reuse=(initial is not None and initial is ctx._frame and ctx.frame_epoch==ctx.focus_epoch==epoch
               and not ctx.focus_pending.is_set() and vision.exploration(initial))
        frame=initial if reuse else retrying.observe(ctx)
        initial=None
        if (ctx.focus_epoch!=epoch and reading.relocated(ctx,game,epoch)
                and menu_recovery._scope(ctx)==scope and menu_recovery._ready(ctx)):
            # 只丢弃失焦前的画面证据。传送、已走步数、交互次数和原场等待截止均不变。
            game,epoch=ctx.game,ctx.focus_epoch
            hits,rounds=0,None
            record_reward(ctx,"rw_reobserve")
            ctx.log(name+" · 已回到原游戏，按新画面继续观察原场奖励和入口")
        if (ctx.focus_epoch!=epoch or ctx.focus_pending.is_set() or vars(ctx).get("_replay_stage")!=name
                or ctx.phase!=phase or ctx.delivered!=sent or ctx._travel_read is not trip or trip[2]!=name):
            incidents.signal(ctx,"motion",frame=frame)
            raise RuntimeError("重返落点期间原传送、前台或原关已变，未重打")
        if progress_at is not None and time.monotonic()>=progress_at:
            # 复用原观察，不为显示进度再抓图。部分副本会保留战后奖励约五分钟。
            now=time.monotonic()
            ctx.log(f"{name} · 正在等原关入口恢复，已等 {int(now-wait_start)} 秒。入口恢复后自动按原阶重进")
            progress_at=now+60
        if frame is None or frame is not ctx._frame or ctx.frame_epoch!=epoch or not (reuse or vision.exploration(frame)):
            hits=0
            if rounds is None and time.monotonic()<until-11:
                ctx.wait(.8 if wait_start is not None else .13)
                continue
        else:
            try:
                vision.require_frame(frame)
                page=gear.gate_scene(frame).safe()
                if (menu_recovery._navigation_blocked(page) or page.has("放弃","消耗","进入历练")
                        or any(t.text in (*material_cards.DESTINATIONS,*gear.NAMES,hero.NAME)
                               and t.text!=name for t in page.labels)):
                    incidents.signal(ctx,"wrong_view",frame=frame)
                    raise RuntimeError("返回原关时出现其他交互或目标，未重打")
                verified=marker=ambiguous=False
                try:
                    label=beacon.interaction(frame)
                except beacon.PromptDrift as error:
                    if wait_start is None:
                        incidents.signal(ctx,"dungeon_return",frame=frame,error=error)
                    ambiguous=error.reason=="rw_choices"
                    label=None
                    old=True
                else:
                    old=bool(label or page.has("领取奖励"))
                    if not old:
                        # 沙漏与奖励标记同处一地，优先核实完整原关入口，不能让远处白标挡住重进。
                        verified=gear.opening_text(frame,name=name) or _walk_landing(frame,page,name)
                        marker=old=not verified and bool(beacon.locate(frame))
                if old:
                    # 残字与白标独立。多行交互有歧义时只允许原地确认，不凭其它区域文字或米数走近。
                    if resume and arrival is None and not label:
                        if not stationary and (ambiguous or locating.other_gate_action(page) or page.has("开启历练")):
                            marker=False
                        elif not marker:
                            marker=bool(beacon.locate(frame))
                    if wait_start is None:
                        record_reward(ctx,"rw_prompt" if label else "rw_found" if marker else "rw_prompt_wait")
                        wait_start=time.monotonic()
                        until=min(ctx.end,wait_start+315)
                        progress_at=wait_start+30
                        ctx.log(name+" · 发现原奖励线索，先找回本场，否则等待原关入口恢复")
                    hits=0
                    rounds=None
                    if resume and (label or marker and arrival is None):
                        # 先核销原传送，再一次性交还寻奖。W 和 F 会改变发送序号，不会另建鼠标点击。
                        action=vars(ctx).get("_last_click")
                        if arrival is None:
                            if (not action or action.phase!=phase or action.task!=ctx.task_id
                                    or action.before+1!=sent or not action.sent_at or action.uncertain
                                    or not action.finished and not clicks.confirm(ctx,frame=frame)):
                                incidents.signal(ctx,"motion",frame=frame)
                                raise RuntimeError("落点与本次快速移动回执不一致，未接回奖励")
                            arrival=action
                        elif action is not arrival or not action.finished:
                            incidents.signal(ctx,"motion",frame=frame)
                            raise RuntimeError("等待原场提示时传送记录已变，未重新操作")
                        approach_marker=bool(not stationary and not label)
                        ctx._replay_prompt=(None,stationary)
                        if not resume(frame,label,approach_marker=approach_marker):
                            resume=None
                        if (ctx.phase!=phase or vars(ctx).get("_last_click") is not arrival
                                or vars(ctx).get("_travel_read") is not trip or not arrival.finished):
                            incidents.signal(ctx,"motion",frame=ctx._frame)
                            raise RuntimeError("原场寻奖后的导航状态已变化，未重新传送")
                        sent=ctx.delivered
                    # 已无可接回的提示时只等游戏恢复原沙漏，仍由控制器即时监听 F9。
                    ctx.wait(.8 if resume else 2.)
                    continue
                if (arrival is not None and not verified and page.world() and not page.battle_objective()
                        and not page.conversation_prompt() and not locating.other_gate_action(page)
                        and not page.has("挑战中","教学","开启历练")):
                    # 近身时白标先消失，迟到的交互和入口都使用本次传送的原截止时间。
                    hits=0
                    rounds=None
                    ctx.wait(.8)
                    continue
                hits=hits+1 if verified else 0
                if hits==1:
                    ctx.wait(.10)
                    continue
                if hits>=2:
                    ctx.check()
                    if (ctx.focus_epoch==epoch==ctx.frame_epoch and frame is ctx._frame
                            and not ctx.focus_pending.is_set() and ctx.delivered==sent):
                        ctx._replay_gate=(name,game,epoch,ctx.task_id,ctx.run_record,vars(ctx).get("energy_session"),
                                          ctx.ledger,ctx._menu_owner,frame,sent,page)
                        if wait_start is not None:
                            ctx.log(f"{name} · 原入口已恢复，等候 {time.monotonic()-wait_start:.1f} 秒，按原阶重新进入")
                        return
            except vision.TimedOverlay as error:
                incidents.signal(ctx,"read",frame=frame,error=error)
                if ctx.phase!=phase or ctx.delivered!=sent or vars(ctx).get("_reward_opened"):
                    raise
                hits=0
                record_reward(ctx,"rw_cover")
        if rounds is None:
            rounds=retrying.read_rounds(ctx,deadline=until,frame=frame)
        if next(rounds,None) is None:
            break
    incidents.signal(ctx,"timeout")
    raise menu_recovery.Unreadable("返回原关后未能核对旧奖励和沙漏，未重打或领取")


def _same_landing(ctx,name):
    """同一已核实的原窗可纯平移。失焦、切号、换账本、另一次任务不能沿用旧沙漏。"""
    gate=vars(ctx).get("_replay_gate")
    return bool(gate and gate[0]==name and ctx.same_read_scope(gate[1],gate[2])
                and ctx.task_id==gate[3] and ctx.run_record is gate[4] and vars(ctx).get("energy_session") is gate[5]
                and ctx.ledger is gate[6] and gate[7] and gate[7]==vars(ctx).get("_menu_owner"))


def landing_frame(ctx,name):
    """只把原窗、同代、无后续输入的当前沙漏图交给走近流程，选阶时不使用这张图。"""
    gate=vars(ctx).get("_replay_gate")
    if (gate and _same_landing(ctx,name) and gate[2]==ctx.focus_epoch==ctx.frame_epoch
            and gate[8] is ctx._frame and gate[9]==ctx.delivered and not ctx.focus_pending.is_set()):
        return gate[8]
    return None


def landing_page(ctx,name,frame):
    """同一张已确认的重传落点图复用识别结果，新画面仍由原入口补读。"""
    if frame is not None and landing_frame(ctx,name) is frame:
        return ctx._replay_gate[10]
    return None


def require_gate(ctx,name,tier,quota,frame):
    """只核实本次传送后的原名原阶和原计划，不重复授权进本。"""
    if (vars(ctx).get("_replay_stage")!=name or not _same_landing(ctx,name)
            or not _can_replay(ctx,name,tier,quota)
            or ctx._replay_plan!=(tier,quota,_progress(quota))
            or ctx.frame_epoch!=ctx.focus_epoch or frame is not ctx._frame):
        incidents.signal(ctx,"blocked",frame=frame)
        raise RuntimeError("原落点、档位或原计划未通过重开核验，未进本")
    # 只记录最后一次完整选阶及报价的输入序号。未发再读原页会替换本标记，不保留旧落点。
    ctx._replay_request=(ctx.game,ctx.focus_epoch,ctx.phase,ctx.delivered,ctx._replay_plan)


def _open_original(ctx,name,tier,quota,resume=None,*,stationary=False):
    """只导航和进本。传送落点必须已核实原关入口，再由正常选阶和余额复核决定是否进本。"""
    from modules.dungeon import gear, hero, materials
    from modules.session.navigation import panels
    ctx.party_stage=name
    ctx._replay_stage=name
    ctx._replay_prompt=(resume,stationary)
    ctx._replay_plan=(tier,quota,_progress(quota))
    ctx._replay_gate=ctx._replay_request=None
    before=ctx.delivered
    def rejected():
        # 导航已返回，仍须在清掉重开依据前报告原场与送达状态，不能再次进入。
        incidents.signal(ctx,"dungeon_return",frame=ctx._frame,level=tier,can_repeat=False)
        return False
    try:
        if name in (hero.NAME,panels.BOOK):
            ctx.phase="hero" if name==hero.NAME else "books"
            panels.navigate(ctx,name,tier=tier,quota=quota)
        elif name in gear.NAMES:
            ctx.phase="gear"
            gear.navigate(ctx,name,tier=tier,quota=quota)
        else:
            ctx.phase="books"
            materials.navigate(ctx,name,tier=tier,quota=quota)
        ctx.check()
        request=ctx._replay_request
        act=vars(ctx).get("_last_click")
        if (not request or not act or request[3]<before or ctx.delivered!=request[3]+1
                or act.before!=request[3] or act.game is not request[0] or act.epoch!=request[1]
                or act.task!=ctx.task_id or act.phase!=request[2] or not act.attempted or not act.sent_at
                or act.uncertain or act.retries or act.requested or not _same_landing(ctx,name)
                or not ctx.same_read_scope(act.game,act.epoch) or ctx._committing or ctx._watch.held.active):
            return rejected()
        # 入场已经唯一送达。若随即平移，只在本次原窗等新图，不得再次调用 navigate 或 _enter。
        if not ctx.same_window_after_shift(act.game,act.epoch):
            for current in retrying.samples(ctx,observe_only=True,deadline=ctx.end):
                if not _same_landing(ctx,name) or ctx.delivered!=act.before+1:
                    return rejected()
                if current is not None and current is ctx._frame and ctx.same_window_after_shift(act.game,act.epoch):
                    break
            else:
                return rejected()
        if (request[4]!=(tier,quota,_progress(quota)) or not _can_replay(ctx,name,tier,quota)):
            return rejected()
        ctx._dungeon_replayed=True
    finally:
        ctx._replay_stage=ctx._replay_prompt=ctx._replay_plan=None
        ctx._replay_gate=ctx._replay_request=None
    # 正常进本在重开期间跳过了这一步。清掉导航凭据后，只观察刚发出的唯一入场动作。
    panels._watch_entry(ctx,name,tier,quota)
    return True


def _battle_again(ctx,name):
    """公共层确认原档已开后才执行第二场，沿用原战斗策略，不嵌套重开。"""
    from modules.combat import duel
    from modules.dungeon import gear, hero, material_cards
    from modules.session.navigation import panels
    ctx.gear_stage=name if name in gear.NAMES else None
    ctx.material_stage=name if not ctx.gear_stage and name not in (hero.NAME,panels.BOOK) else None
    try:
        with click_result.outcome(ctx,"battle") as outcome:
            done,result=duel.run(ctx,boss=bool(ctx.gear_stage or name in material_cards.METHODS))
            if not done or not result or "失败" in result:
                restart.fail(ctx,"battle",frame=ctx._frame)
            ctx.log(result)
            outcome.confirm(ctx._frame)
    finally:
        ctx.gear_stage=ctx.material_stage=None


def after_win(ctx,name,tier,*,quota=None,approach=True,trial=False):
    """按原选择原地确认或走近。仅连刷打开报价。试跑不新开，实领、核账在重开范围之外。"""
    from modules.dungeon import materials
    target=(name,tier)
    progress=_progress(quota)
    budget=None
    reopened=False
    exhausted=False
    stationary=not approach and quota is None
    confirmed="已确认战后奖励，未移动或领取"

    def play():
        nonlocal budget,exhausted
        ctx.check()
        budget=None
        if vars(ctx).get("_reward_opened"):
            incidents.signal(ctx,"receipt",pending=True)
            raise RuntimeError("奖励页已经打开，未重复寻路或重打")
        if reopened:
            _battle_again(ctx,name)
            record_reward(ctx,"rw_replayed")
        ctx.phase="seek"
        if vars(ctx).get("last_dungeon")!=target or not materials.reward_visible(ctx):
            restart.fail(ctx,"dungeon_return",level=tier if type(tier) is int else 0)
        if stationary:
            return confirmed
        budget=beacon.SeekBudget.begin(ctx)
        budget.verified_epoch=ctx.frame_epoch
        ctx._seek_stage=target
        try:
            return beacon.seek(ctx,open_options=quota is not None,budget=budget)
        except (beacon.Unreachable,beacon.PromptDrift) as error:
            exhausted=isinstance(error,beacon.PromptExhausted) or budget.presses>=2
            restart.fail(ctx,"dungeon_return",error=error,level=tier)
        finally:
            ctx._seek_stage=None

    def eligible():
        # 寻路步数、转镜次数和移动时限只限制继续走动。退出和重进沿用整单时限及本次原关。
        ctx.check()
        return (not trial and not reopened and not vars(ctx).get("_dungeon_replayed") and _progress(quota)==progress
                and _can_replay(ctx,name,tier,quota) and menu_recovery._ready(ctx))

    def resume(frame,label,*,approach_marker=False):
        """只有重传后再见白标才走近一次。晚到的 F 仍沿用原场按键次数，成功直接交还。"""
        nonlocal exhausted,budget
        if exhausted or not eligible():
            raise RuntimeError("接回奖励时原场条件已变，未继续")
        phase=ctx.phase
        ctx.phase="seek"
        ctx._seek_stage=target
        try:
            if frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
                raise beacon.PromptDrift("接回原奖励前画面已变化，未按 F")
            if stationary:
                # 初次补读后标记才出现时，把这一帧交回战后判据。白标不授权移动或按 F。
                if label or materials.reward_visible(ctx,initial=frame):
                    record_reward(ctx,"rw_resumed")
                    raise restart.OriginalReward(ctx,confirmed)
                ctx.phase=phase
                return
            if budget is None:
                budget=beacon.SeekBudget.begin(ctx)
            if approach_marker:
                # 4 米重传落点常有白标而未显 F。共用相邻帧和原预算，不重新转整圈或重置次数。
                budget.verified_epoch=ctx.frame_epoch
                record_reward(ctx,"rw_approach_return")
                ctx.log(name+" · 已找回原奖励标记，继续走近，未重打")
                result=beacon.seek(ctx,open_options=quota is not None,budget=budget)
            else:
                label=label or beacon.interaction(frame)
                if not label:
                    raise beacon.PromptDrift("本场奖励提示已退去，未按 F")
                result=beacon._finish(ctx,frame,label,budget.steps,quota is not None,budget=budget)
            record_reward(ctx,"rw_resumed")
        except (beacon.PromptDrift,beacon._Reposition,beacon.Unreachable,vision.TimedOverlay) as error:
            stopped=incidents.stopping(error)
            if stopped is not None:
                raise stopped
            incidents.signal(ctx,"dungeon_return",frame=ctx._frame,error=error,level=tier)
            if incidents.pending_failure(ctx,error) or not eligible():
                raise
            # 已送达两次 F 时仅等沙漏。否则补走后迟到的原提示还可以接回一次。
            exhausted=bool(budget and budget.presses>=2)
            ctx.phase=phase
            return approach_marker and not exhausted
        finally:
            ctx._seek_stage=None
        raise restart.OriginalReward(ctx,result)

    def leave():
        if ctx.phase!="seek" or not eligible():
            record_reward(ctx,"rw_blocked")
            return False
        # 退出和临按共用同一探索判据。只在新鲜画面上读到明确交互时才回本场。
        if quota is not None:
            ctx.ledger.require_clear(("repeat",))
        record_reward(ctx,"rw_return")
        seek=menu_recovery.STILL_REWARD if stationary else True
        if menu_recovery.to_menu(ctx,stage=name,seek=seek,prompt_exhausted=exhausted):
            return True
        resume(ctx._frame,None)
        return menu_recovery.to_menu(ctx,stage=name,seek=True,prompt_exhausted=True) is True

    def reopen():
        nonlocal reopened
        if not eligible():
            return False
        reopened=_open_original(ctx,name,tier,quota,None if exhausted else resume,stationary=stationary)
        return reopened

    return restart.run(ctx,"dungeon",target=target,play=play,leave=leave,reopen=reopen)
