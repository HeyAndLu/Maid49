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


def fight(ctx,*,boss):
    """入口已发送后只执行战斗。战斗中没有经过看护核实的放弃按钮，保留现场。"""
    from modules.combat import duel

    def play():
        with click_result.outcome(ctx,"battle") as outcome:
            done,result=duel.run(ctx,boss=boss)
            if not done or not result or "失败" in result:
                restart.fail(ctx,"battle",frame=ctx._frame)
            outcome.confirm(ctx._frame)
        return done,result

    def blocked():
        ctx.log("未核实本场安全退出和清账控件，保留战斗现场")
        return False

    entry=vars(ctx).get("last_dungeon")
    if not entry:
        # 无本次入场记录的接手任务不能获得退出或重开的权限。
        return play()
    return restart.run(ctx,"dungeon",target=tuple(entry),play=play,leave=blocked,reopen=blocked)


# 允许上一场已经核销的历史发送记录，同时拒绝本场交互、凭据和未结结果。
_IN_FLIGHT=("_payment","cost_token","_reward_quote","_again","_reward_delivery","_reward_success",
            "_reward_result","_monthly","_dungeon_entry","_tier_choice","_combat","_map_pending","_reward_panel")


def _can_replay(ctx,name,tier,quota):
    """核对本场来源和剩余份数。付费计划只允许已绑定的同号、精力组无待核对记录时重进。"""
    from modules.management.daily_plan import daily_plan
    if (name not in daily_plan.STAGES or type(tier) is not int or tier not in range(1,7)
            or vars(ctx).get("last_dungeon")!=(name,tier)
            or any(vars(ctx).get(key) is not None for key in _IN_FLIGHT)
            or vars(ctx).get("_reward_opened") or ctx.run_record.pending):
        return False
    if quota is None:
        return False
    # 恢复时不能新绑账号。先查原任务授权及内存中的归属，再以本次双帧实读核对同一个匿名号。
    ledger=vars(ctx).get("ledger")
    session=vars(ctx).get("energy_session")
    if (quota.stage!=name or quota.tier!=tier or not quota.planned or quota.pending
            or quota.completed>=quota.planned or not vars(ctx).get("paid")
            or not ledger or not session or not ledger.owner or session.key!=ledger.owner):
        return False
    if session.verify_account(ctx)!=ledger.owner:
        return False
    # 本轮尚未结清的同组操作优先。历史已结清的领取不撤销当前一场的重读资格。
    ledger.require_clear(("repeat",))
    return True


class RewardReturned(RuntimeError):
    """同名快速移动把角色送回未领取的奖励光柱，取消尚未发生的重打。"""


def _sight(frame):
    """只读本场新帧，返回固定的观察结果和目标。缺页、遮挡或相似图案都不能作为奖励已消失的证据。"""
    if frame is None:
        return "rw_dark",None
    # 只查探索栏、战斗目标、交互栏与确认区。不能调用会自动离开地图的导航入口。
    world=vision.exploration(frame)
    page=beacon.seek_page(frame)
    if page.blocking_notice() or page.has(*beacon._CONFLICTS,"放弃","是否","开启对话") or page.battle_objective():
        return "rw_conflict",None
    if not world or not page.world():
        return "rw_world_wait",None
    try:
        vision.require_frame(frame)
        label=beacon.interaction(frame)
    except beacon.PromptDrift:
        return "rw_ambiguous",None
    except vision.TimedOverlay:
        return "rw_cover",None
    if label:
        return "rw_prompt",label
    # F 栏有字、白标有多个候选时，不能把当前页当作自由探索并打开菜单。
    if page.has("领取奖励") or beacon._possible_reward(frame):
        return "rw_ambiguous",None
    target=beacon.locate(frame)
    if target:
        return "rw_found",target
    if len(beacon.page_pairs(frame))>1:
        return "rw_ambiguous",None
    return "rw_empty",None


def _safe_exit(ctx,budget,name,tier):
    """只核实能否安全离场。至少两组完整空探索双帧，出现奖励或歧义即保留。"""
    epoch=budget.verified_epoch
    def probe(frame):
        budget.check(ctx)
        if (ctx.phase!="seek" or ctx.focus_epoch!=epoch or ctx.focus_pending.is_set()
                or vars(ctx).get("last_dungeon")!=(name,tier) or vars(ctx).get("_reward_opened")):
            incidents.signal(ctx,"blocked",frame=frame)
            return False
        state,_=_sight(frame)
        record_reward(ctx,state)
        if state in ("rw_dark","rw_world_wait","rw_cover"):
            return None
        if state!="rw_empty":
            incidents.signal(ctx,"blocked",frame=frame)
            return False
        return True

    # 任一组缺帧就整组作废。明确可疑的区域、奖励和冲突直接拒绝退出。
    clear=reading.confirmed(ctx,probe,same=lambda a,b:a and b,ready=lambda value:value is False,
                            count=4,pause=.12,deadline=budget.deadline(ctx),code="dungeon_return")
    return clear is True and ctx.focus_epoch==epoch and not ctx.focus_pending.is_set()


def _walk_landing(frame,page,name):
    """仅确认还须靠近的同名沙漏。交互栏必须空，后续仍由各关的走近、开启和选阶分别授权。"""
    from modules.dungeon import gear, hero, material_cards, materials
    from modules.session.navigation import field, panels
    if (not page.world() or page.battle_objective() or not materials._empty_interaction(page,frame)
            or page.has("调查","宝箱","进入历练","挑战中","教学")
            or any(t.text in (*material_cards.DESTINATIONS,*gear.NAMES,hero.NAME) and t.text!=name
                   for t in page.labels)):
        return False
    # 沿用原入口的正面走近判据，不能只凭“没看见奖励”推断已经回到沙漏。
    if name in (hero.NAME,panels.BOOK):
        title=field.target(page,"hero_walk" if name==hero.NAME else "book_walk")
    elif name in gear.NAMES:
        title=locating.page_label(page,(name,),(755,12,996,392)) if gear.title_location(page,name) else None
    else:
        title=materials.landing(page,name,frame)
        category=material_cards.tab_for(name)
        if not title or not category or not any(material_cards.section_word(t)==category
                and locating.caption_pair(title,t) for t in page.labels):
            return False
    return bool(locating.measured(title) and title.text==name)


def check_return(ctx,name):
    """只在战后原档重返落点时检查。实拍同一沙漏会暂时变成未领取的光柱。"""
    if vars(ctx).get("_replay_stage")!=name:
        return
    from modules.dungeon import gear
    # 传送最多等 39 秒。只有确认原沙漏恢复才让原流程判断是否重打。短暂遮住白标不能当作消失。
    until=time.monotonic()+39
    game,epoch,phase,sent=ctx.game,ctx.focus_epoch,ctx.phase,ctx.delivered
    shown=None
    hits=0
    rounds=None
    while time.monotonic()<until:
        ctx.check()
        frame=retrying.observe(ctx)
        if ctx.focus_epoch!=epoch and reading.relocated(ctx,game,epoch):
            # 只接续已发送传送的观察。原沙漏的计时和命中都作废，不重开时限、不签发旧入口。
            game,epoch=ctx.game,ctx.focus_epoch
            shown=None
            hits=0
        if (ctx.focus_epoch!=epoch or ctx.focus_pending.is_set() or vars(ctx).get("_replay_stage")!=name
                or ctx.phase!=phase or ctx.delivered!=sent):
            incidents.signal(ctx,"motion",frame=frame)
            raise RuntimeError("重返落点期间前台或原关已变，未重打")
        if frame is None or frame is not ctx._frame or ctx.frame_epoch!=epoch or not vision.exploration(frame):
            if shown is None and rounds is None and time.monotonic()<until-11:
                ctx.wait(.09)
                continue
            shown=None
            hits=0
        else:
            try:
                vision.require_frame(frame)
                label=beacon.interaction(frame)
                if label or beacon.locate(frame) or len(beacon.page_pairs(frame))>1:
                    incidents.signal(ctx,"dungeon_return",frame=frame)
                    record_reward(ctx,"rw_prompt" if label else "rw_chest")
                    raise RewardReturned()
                page=gear.gate_scene(frame)
                if page.blocking_notice() or page.has("领取","挑战失败","放弃","重新挑战","确认","暂停","对话","交谈"):
                    incidents.signal(ctx,"wrong_view",frame=frame)
                    raise RuntimeError("返回原关时出现其他交互，未重打")
                possible=beacon._possible_reward(frame)
                if possible:
                    # 键帽加白字也是沙漏的外观。只有原关完整标题和唯一“开启历练”均被正面证实才可区分。
                    # 旧奖励或冲突立即保留，缺字只补读，不凭屏幕上有 F 就恢复入场。
                    from modules.dungeon import hero, material_cards
                    action=hero.opening_prompt(page)
                    if (not page.world() or page.battle_objective()
                            or any(t.text in (*material_cards.DESTINATIONS,*gear.NAMES,hero.NAME) and t.text!=name
                                   for t in page.labels)
                            or beacon.reward_text(frame,.60)):
                        incidents.signal(ctx,"dungeon_return",frame=frame)
                        record_reward(ctx,"rw_chest")
                        raise RewardReturned()
                    # 开启与领取的候选区不同。按开启原区域复读完整字框，缺字仅停步补读。
                    if (not locating.page_label(page,(name,),(314,36,1608,535),frame=frame)
                            or not gear._opening_words(frame,action)):
                        raise beacon.PromptDrift("原关标题或开启提示尚未读全，未重打")
                now=time.monotonic()
                if shown is None:
                    shown=now
                # 传送落点可能在交互圈外。先看见同一沙漏，原导航走近后才会出现开启提示。
                verified=gear.opening_text(frame,name=name) or (not possible and _walk_landing(frame,page,name))
                hits=hits+1 if verified else 0
                if now-shown<1.5 or hits==1:
                    ctx.wait(.08)
                    continue
                if hits>=2 and now<until:
                    ctx.check()
                    if ctx.focus_epoch==epoch and ctx.frame_epoch==epoch and frame is ctx._frame and not ctx.focus_pending.is_set():
                        # 落点只证明已回到本次原关。窗口平移后必须另读本帧关名、阶数、报价和按钮。
                        ctx._replay_gate=(name,game,epoch,ctx.task_id,ctx.run_record,ctx.energy_session,
                                          ctx.ledger,ctx.ledger.owner)
                        return
            except (beacon.PromptDrift,vision.TimedOverlay) as error:
                incidents.signal(ctx,"read",frame=frame,error=error)
                shown=None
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
                and ctx.task_id==gate[3] and ctx.run_record is gate[4] and ctx.energy_session is gate[5]
                and ctx.ledger is gate[6] and gate[7] and gate[7]==ctx.ledger.owner==ctx.energy_session.key)


def require_gate(ctx,name,tier,quota,frame):
    """只核实本次传送后的原名原阶和原计划，不重复授权进本。"""
    if (vars(ctx).get("_replay_stage")!=name or not _same_landing(ctx,name)
            or vars(ctx).get("last_dungeon")!=(name,tier) or quota is None or quota.pending
            or quota.stage!=name or quota.tier!=tier or not quota.planned or quota.completed>=quota.planned
            or ctx.focus_pending.is_set() or ctx.frame_epoch!=ctx.focus_epoch or frame is not ctx._frame
            or ctx.run_record.pending or ctx.ledger.pending() or vars(ctx).get("_reward_opened")
            or any(vars(ctx).get(key) is not None for key in _IN_FLIGHT)):
        incidents.signal(ctx,"blocked",frame=frame)
        raise RuntimeError("原落点、档位或原计划未通过重开核验，未进本")
    # 只记录最后一次完整选阶及报价的输入序号。未发再读原页会替换本标记，不保留旧落点。
    ctx._replay_request=(ctx.game,ctx.focus_epoch,ctx.phase,ctx.delivered,quota,quota.completed,quota.planned)


def _open_original(ctx,name,tier,quota):
    """只导航和进本。传送落点必须已核实原关入口，再由正常选阶和余额复核决定是否进本。"""
    from modules.dungeon import gear, hero, materials
    from modules.session.navigation import panels
    ctx.party_stage=name
    ctx._replay_stage=name
    ctx._replay_gate=ctx._replay_request=None
    before=ctx.delivered
    def rejected():
        # 导航已返回，仍须在清掉重开依据前报告原场与送达状态，不能再次进入。
        incidents.signal(ctx,"dungeon_return",frame=ctx._frame,level=tier,can_repeat=False)
        return False
    try:
        if name==hero.NAME:
            ctx.phase="hero"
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
        if (ctx.last_dungeon!=(name,tier) or request[4] is not quota or request[5:]!=(quota.completed,quota.planned)
                or quota.stage!=name or quota.tier!=tier or quota.pending or ctx._reward_opened
                or ctx.run_record.pending or ctx.ledger.pending()):
            return rejected()
        return True
    finally:
        ctx._replay_stage=None
        ctx._replay_gate=ctx._replay_request=None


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


def after_win(ctx,name,tier,*,quota=None,observed_epoch=None):
    """单场只接近。连刷沿用原行额度打开报价，领取与核账留在公共重开范围之外。"""
    from modules.dungeon import materials
    target=(name,tier)
    end=min(ctx.end,time.monotonic()+EXTRA_SECONDS)
    progress=(quota.completed,quota.planned) if quota is not None else None
    budget=None
    reopened=False
    # 原计划只允许在公共重开核验中使用一次，任务总时限不随新局延期。

    def play():
        nonlocal budget,observed_epoch
        ctx.check()
        budget=None
        if vars(ctx).get("_reward_opened"):
            incidents.signal(ctx,"receipt",pending=True)
            raise RuntimeError("奖励页已经打开，未重复寻路或重打")
        if reopened:
            _battle_again(ctx,name)
        ctx.phase="seek"
        ready=(observed_epoch is not None and observed_epoch==ctx.frame_epoch==ctx.focus_epoch
               and ctx.task_id=="sequence" and quota is None and not ctx.paid)
        observed_epoch=None
        if vars(ctx).get("last_dungeon")!=target or not ready and not materials.reward_visible(ctx):
            restart.fail(ctx,"dungeon_return",level=tier if type(tier) is int else 0)
        if ready:
            record_reward(ctx,"rw_reuse")
        budget=beacon.SeekBudget.begin(ctx)
        budget.verified_epoch=ctx.frame_epoch
        ctx._seek_stage=target
        try:
            return beacon.seek(ctx,open_options=quota is not None,budget=budget)
        except (beacon.Unreachable,beacon.PromptDrift) as error:
            restart.fail(ctx,"dungeon_return",error=error,level=tier)
        finally:
            ctx._seek_stage=None

    def eligible():
        # 新局只沿用原行未用份数。单场、试跑、未读清原档或账户变化均无新局授权。
        ctx.check()
        if (budget is None or quota is None or (quota.completed,quota.planned)!=progress
                or budget.verified_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set()
                or budget.steps>=beacon.MAX_STEPS or budget.turns>=beacon.MAX_TURNS or end-time.monotonic()<270
                or not _can_replay(ctx,name,tier,quota)):
            return False
        if time.monotonic()-budget.start-(vars(ctx).get("focus_waited",0.)-budget.waited)>=beacon.MAX_SECONDS:
            return False
        return budget.verified_epoch==ctx.focus_epoch and not ctx.focus_pending.is_set()

    def leave():
        if not eligible() or not _safe_exit(ctx,budget,name,tier) or not eligible():
            record_reward(ctx,"rw_blocked")
            return False
        return menu_recovery.to_menu(ctx,stage=name,seek=True) is True

    def reopen():
        nonlocal reopened
        if not eligible():
            return False
        try:
            reopened=_open_original(ctx,name,tier,quota)
        except RewardReturned:
            ctx.log("落点仍有原场奖励，保留现场，未重打或领取")
            return False
        if reopened:
            # 重开凭据已由 _open_original 核销。只跟踪本次进入的后继，不能再次调用 reopen。
            from modules.session.navigation import panels
            panels._watch_entry(ctx,name,tier,quota)
        return reopened

    return restart.run(ctx,"dungeon",target=target,play=play,leave=leave,reopen=reopen)
