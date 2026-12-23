"""战后寻路与原档重打。控制器、阵容和精力计划全程不变，禁止重放任何领取。"""
import time

import vision
from devtools import beacon,menu_recovery
from devtools.feedback import reward as record_reward


# 七分钟覆盖一局加载、战斗和寻路。整次任务共享约三局最慢情况的额外时间，不按次数截断。
EXTRA_SECONDS=3*420
EXTRA_ACTIONS=3*1150


def _can_replay(ctx,name,tier,quota):
    """核对本场来源和剩余份数。付费计划只允许已绑定的同号、精力组无待核对记录时重进。"""
    from devtools import daily_plan
    if (name not in daily_plan.STAGES or type(tier) is not int or tier not in range(1,7)
            or vars(ctx).get("last_dungeon")!=(name,tier)
            or any(vars(ctx).get(key) is not None for key in ("_payment","cost_token","_reward_quote","_again"))
            or vars(ctx).get("_reward_opened")):
        return False
    if quota is None:
        return not vars(ctx).get("paid")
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
    page=vision.sections(frame,beacon._SEEK_REGIONS,world).safe()
    if page.blocking_notice() or page.has(*beacon._CONFLICTS,"放弃","是否","开启对话") or page.battle_objective():
        return "rw_conflict",None
    if not world or not page.world():
        return "rw_world_wait",None
    try:
        vision.check_timed_panel(frame)
        label=beacon.interaction(frame)
    except (beacon.PromptDrift,vision.TimedOverlay):
        return "rw_cover",None
    if label:
        return "rw_prompt",label
    # F 栏有字、白标有多个候选时，不能把当前页当作自由探索并打开菜单。
    if page.has("领取奖励") or beacon._possible_reward(frame):
        return "rw_cover",None
    target=beacon.locate(frame)
    if target:
        return "rw_found",target
    if len(beacon.page_pairs(frame))>1:
        return "rw_ambiguous",None
    return "rw_empty",None


def _recheck(ctx,budget,name,tier):
    """寻路无进展后原地复核同一场。只返回稳定提示、稳定标记或连续无标的探索页，绝不发送输入。"""
    sent=ctx.delivered
    epoch=ctx.focus_epoch
    clear=0
    # 前面已经失败，第一轮立即取新图，之后另等 1、2、3、4 秒。每轮的短双帧只负责核对同一物体。
    for number in range(1,vision.MAX_RETRIES+1):
        budget.retry(ctx,number)
        record_reward(ctx,"rw_reprobe")
        ctx.log(f"奖励原地复核 · 第 {number}/{vision.MAX_RETRIES} 次，未移动或按 F")
        first=None
        for frame in vision.samples(ctx,attempts=2,pause=.12,observe_only=True):
            budget.check(ctx)
            if (ctx.phase!="seek" or ctx.delivered!=sent or vars(ctx).get("last_dungeon")!=(name,tier)
                    or vars(ctx).get("_reward_opened") or any(vars(ctx).get(k) is not None for k in
                    ("_payment","_reward_quote","cost_token","_again","_monthly"))):
                record_reward(ctx,"rw_blocked")
                raise RuntimeError("复核本场奖励时操作状态已变，未移动或重进")
            if epoch!=ctx.focus_epoch:
                # 换前台只能凭当前游戏里重新出现的奖励接回，不能用原前台证据判断该去重打。
                epoch=ctx.focus_epoch
                first=None
                clear=0
                record_reward(ctx,"rw_focus")
            state,target=_sight(frame)
            budget.check(ctx)
            if (ctx.focus_pending.is_set() or ctx.focus_epoch!=epoch
                    or frame is not None and (ctx.frame_epoch!=epoch or frame is not ctx._frame)):
                state,target="rw_focus",None
            if state!="rw_empty":
                clear=0
            if state not in ("rw_prompt","rw_found","rw_empty"):
                record_reward(ctx,state)
                first=None
                break
            if first is None:
                first=state,target
                continue
            old,previous=first
            if state!=old:
                record_reward(ctx,"rw_shift")
                break
            if state=="rw_empty":
                clear+=1
                record_reward(ctx,state)
            elif (state=="rw_prompt" and previous.near(target)
                    or state=="rw_found" and previous.close(target,radius=12)):
                record_reward(ctx,state)
                return state
            else:
                record_reward(ctx,"rw_moving")
    # 完整走过五轮，末尾至少两轮、每轮两帧均是同前台的空探索页，才允许考虑返回原落点。
    if clear>=2 and epoch==budget.verified_epoch==ctx.focus_epoch and not ctx.focus_pending.is_set():
        return "rw_empty"
    record_reward(ctx,"rw_obstructed")
    # 此处只允许申请第二层纠错。没有稳定的安全页面和同场依据时，菜单模块不发出任何按键。
    return "rw_obstructed"


def check_return(ctx,name):
    """只在战后原档重返落点时检查。实拍同一沙漏会暂时变成未领取的光柱。"""
    if vars(ctx).get("_replay_stage")!=name:
        return
    from devtools import duel,gear
    # 传送最多等 39 秒。只有确认原沙漏恢复才让原流程判断是否重打。短暂遮住白标不能当作消失。
    until=time.monotonic()+39
    shown=None
    previous=None
    gate_hits=0
    epoch=ctx.focus_epoch
    while time.monotonic()<until:
        ctx.check()
        frame=duel.sample(ctx)
        # 复查落点时也要区分前台区间。白标和探索栏都须来自切回后的原游戏，不继承切窗前的方向。
        if epoch!=ctx.focus_epoch:
            epoch=ctx.focus_epoch
            shown=previous=None
            gate_hits=0
        if frame is None or ctx.frame_epoch!=epoch or not vision.exploration(frame):
            shown=previous=None
            gate_hits=0
            ctx.wait(.09)
            continue
        try:
            vision.check_timed_panel(frame)
            label=beacon.interaction(frame)
        except (beacon.PromptDrift,vision.TimedOverlay):
            # 回到原落点时交互也可能正在淡入。丢掉上一对候选，只在原有加载时限内等新图。
            shown=previous=None
            gate_hits=0
            record_reward(ctx,"rw_cover")
            ctx.wait(.11)
            continue
        if label:
            record_reward(ctx,"rw_prompt")
            raise RewardReturned()
        now=time.monotonic()
        if shown is None:
            shown=now
        target=beacon.locate(frame)
        # 重返同名落点时允许中间漏一帧。此处只决定走哪一条识别路径，绝不凭白标直接领。
        if target:
            gate_hits=0
            if previous is not None and max(abs(previous.x-target.x),abs(previous.y-target.y))<=15:
                ctx._reward_landing=True
                record_reward(ctx,"rw_chest")
                raise RewardReturned()
            previous=target
        else:
            page=gear.gate_scene(frame)
            clear=not (page.blocking_notice() or page.has("领取","挑战失败","放弃","重新挑战","确认","暂停","对话","交谈"))
            gate_hits=gate_hits+1 if clear and (gear.opening_text(frame) or page.has(name)) else 0
            if gate_hits>=2 and now-shown>=1.5:
                return
            # 低光地图也有只显示图标的落点。留足十秒只读等候，再由同名关卡专用识别器判断，不能直接进本。
            if clear and previous is None and now-shown>=10 and not beacon._possible_reward(frame):
                return
        ctx.wait(.08)
    raise menu_recovery.Unreadable("返回原关后未能核对旧奖励和沙漏，未重打或领取")


def _reenter(ctx,name,tier,quota):
    """重用正式进本、轮切和胜负识别，只执行一场，不递归调用寻路或结算。"""
    from devtools import gear,hero,materials
    ctx.check()
    ctx.party_stage=name
    if name==hero.NAME:
        ctx.phase="hero"
        return hero.run(ctx,tier=tier,quota=quota,seek_reward=False)
    if name in gear.NAMES:
        ctx.phase="gear"
        return gear.run(ctx,name,tier=tier,quota=quota,seek_reward=False)
    ctx.phase="books"
    return materials.run(ctx,name,tier=tier,quota=quota,seek_reward=False)


def after_win(ctx,name,tier,*,quota=None,observed_epoch=None):
    """对已结束的这一场找奖励。单场返回接近结果，带原预算只打开选项，结算仍由连刷负责。"""
    from devtools import materials,tiers
    began=time.monotonic()
    retries=0
    returns=0
    extra_turns=False
    recovered_at=None
    budget=None
    # 给下一场留下真实可用时间，避免用完时限才点进战斗。另有控制器的全程时限和 F9。
    end=min(ctx.end,began+EXTRA_SECONDS)
    while True:
        ctx.check()
        ctx.phase="seek"
        # 仅实际进本和已结清后的再战才能清除此标志。寻路本身不能抹掉已发出的 F。
        if vars(ctx).get("_reward_opened"):
            raise RuntimeError("领取页已经打开，未重复寻路或重打")
        # 本轮进过同名同阶只证明来源。首次离场、同档重打和找回原奖励后，都要先原地核实。
        # 七秒内没有连续白标或完整交互时直接停止，不能落入下方允许重打的寻路失败分支。
        # 日常试跑的材料入口刚核实过战后标记。只在同一窗口期间复用一次，切窗或重进必须重新核实。
        ready=(observed_epoch is not None and observed_epoch==ctx.frame_epoch==ctx.focus_epoch
               and ctx.task_id=="sequence" and quota is None and not ctx.paid)
        observed_epoch=None
        if vars(ctx).get("last_dungeon")!=(name,tier) or not ready and not materials.reward_visible(ctx):
            record_reward(ctx,"rw_unseen")
            raise RuntimeError(f"{name} · 未核实本场战后奖励，停止寻路，不再重打或领取")
        # 只有同场前台证据被实际采用时才标记接续，过期时由 reward_visible 自行记录新结论。
        if ready:
            record_reward(ctx,"rw_reuse")
        # 绑定最后一张证据帧的焦点序号，避免刚核实完就切窗、却把旧证据算到新画面。
        verified_epoch=vars(ctx).get("frame_epoch",vars(ctx).get("focus_epoch",0))
        if budget is None:
            budget=beacon.SeekBudget.begin(ctx)
        # 原奖励就地找回只更新白标的连续前台证据，起点和已走步数都保留。
        budget.verified_epoch=verified_epoch
        budget.check(ctx)
        try:
            ctx._seek_stage=(name,tier)
            try:
                result=beacon.seek(ctx,open_options=quota is not None,budget=budget)
            finally:
                ctx._seek_stage=None
            if retries or returns:
                ctx.log(f"奖励已找回 · {name}{tiers.title(tier)} · 原地接回 {returns} 次，重打 {retries} 次，份数不变")
            return result
        except beacon.Unreachable as error:
            record_reward(ctx,"rw_check")
            # 只处理已确认胜利、当前尚未发出 F 的寻路失败。上一场已结清的领取不能取消这一场的观察机会。
            budget.check(ctx)
            state=_recheck(ctx,budget,name,tier)
            verified_epoch=ctx.focus_epoch
            if not _can_replay(ctx,name,tier,quota):
                record_reward(ctx,"rw_blocked")
                raise RuntimeError("本场奖励来源或剩余份数未核实，未重进或领取") from error
            budget.check(ctx)
            if verified_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
                record_reward(ctx,"rw_focus")
                # 核号时刚好切回原窗，回到只读的本场奖励识别；重打仍必须持有同一前台的证据。
                continue
            # 最后一步的惯性可能刚好进入领取范围。回到同一场的正式寻奖入口，沿用时间、步数和纠偏次数。
            # 若提示又在按 F 前移开，仍由 seek 判定是否能原地找回；已经打开选项则绝不再走这里。
            if state=="rw_prompt":
                ctx.log("停步后出现领取提示，重新核实本场奖励，未重打")
                continue
            budget.check(ctx)
            # 末步冲刺期间白标会暂时隐藏。打开菜单前用最后一帧核实，原标已回则优先原地接续。
            # 在相同步数、转向和前台下只允许一次，避免静止画面反复触发。
            point=(budget.steps,budget.turns,verified_epoch)
            if state=="rw_found" and (recovered_at!=point or verified_epoch!=budget.verified_epoch) and budget.turns<beacon.MAX_TURNS:
                recovered_at=point
                ctx.log("停稳后又看到原宝箱，原地对准，不传送")
                continue
            if verified_epoch!=budget.verified_epoch:
                record_reward(ctx,"rw_focus")
                continue
            if budget.steps>=beacon.MAX_STEPS:
                record_reward(ctx,"rw_step_limit")
                raise RuntimeError("本场寻路已到步数上限，未移动或重进") from error
            if budget.turns>=beacon.MAX_TURNS and extra_turns:
                record_reward(ctx,"rw_turn_limit")
                raise RuntimeError("回到原奖励后仍无法对准，未重复传送或领取") from error
            if end-time.monotonic()<270 or ctx.action_limit-ctx.actions<780:
                record_reward(ctx,"rw_budget")
                raise RuntimeError("多次重新寻路后剩余时间或动作量不足再打一场，未领取") from error
            # 正常探索只在连续确认无标后走菜单。有歧义的场景先让独立退层核验器复查，绝不盲按。
            if not menu_recovery.to_menu(ctx,stage=name,seek=True):
                record_reward(ctx,"rw_prompt")
                ctx.log("返回前看到本场领取提示，优先原地接回")
                continue
            budget.check(ctx)
            if (end-time.monotonic()<270 or ctx.action_limit-ctx.actions<780
                    or not _can_replay(ctx,name,tier,quota)):
                record_reward(ctx,"rw_blocked")
                raise RuntimeError("返回菜单后未能复核原场次、身份或剩余预算，未重打或领取") from error
            ctx.log(f"奖励寻路 · 已回主菜单。回到{name}{tiers.title(tier)}，有原奖励先接回，已消失才重打")
            # 已决定回原关，不代表已经重打。入口返回或发现原奖励后再分别记录。
            record_reward(ctx,"rw_return")
            ctx._replay_stage=name
            try:
                ctx.log(_reenter(ctx,name,tier,quota))
                record_reward(ctx,"rw_replayed")
                retries+=1
                extra_turns=False
                # 只有确实打完另一场才开始下一份寻路额度。找回原奖励走下方分支，继续使用原额度。
                budget=None
            except RewardReturned:
                record_reward(ctx,"rw_resumed")
                returns+=1
                # 落点改变后只放行一次额外的六次转向。步数、耗时与前台检查不重置。
                if budget.turns>=beacon.MAX_TURNS and not extra_turns:
                    extra_turns=True
                    budget.turns=beacon.MAX_TURNS-6
                ctx.log(f"奖励寻路 · 第 {returns} 次返回同名落点，原奖励仍在，直接接近，不重打")
            finally:
                ctx._replay_stage=None
            # 下一轮仍由同一控制器和同一预算接手，计时、动作数和急停状态绝不重置。
