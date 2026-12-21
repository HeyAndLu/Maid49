"""战后寻路与原档重打。控制器、阵容和精力计划全程不变，禁止重放任何领取。"""
import time

import vision
from devtools import beacon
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
    # 正式核账会合并单领、连刷、周本和补充。同号及无归属的旧精力记录都拦截，
    # 无关免费项目、行程或已明确归属另一号的记录不影响本场。读账异常原样终止，绝不补点。
    ledger.require_clear(("repeat",))
    return True


class RewardReturned(RuntimeError):
    """同名快速移动把角色送回未领取的奖励光柱，取消尚未发生的重打。"""


def check_return(ctx,name):
    """只在战后原档重返落点时检查。实拍同一沙漏会暂时变成未领取的光柱。"""
    if vars(ctx).get("_replay_stage")!=name:
        return
    from devtools import duel,gear
    # 39 秒只用于真实加载。探索快捷栏已出现后，约 1.5 秒足以等候白标淡入。
    # 有效的探测结果交还寻路，没看到目标则由原副本的落点识别继续处理，不在这里重复等待。
    until=time.monotonic()+39
    shown=None
    previous=None
    epoch=ctx.focus_epoch
    while time.monotonic()<until:
        ctx.check()
        frame=duel.sample(ctx)
        # 复查落点时也要区分前台区间。白标和探索栏都须来自切回后的原游戏，不继承切窗前的方向。
        if epoch!=ctx.focus_epoch:
            epoch=ctx.focus_epoch
            shown=previous=None
        if frame is None or ctx.frame_epoch!=epoch or not vision.exploration(frame):
            shown=previous=None
            ctx.wait(.09)
            continue
        if beacon.interaction(frame):
            record_reward(ctx,"rw_prompt")
            raise RewardReturned()
        if gear.opening_text(frame):
            return
        now=time.monotonic()
        if shown is None:
            shown=now
        target=beacon.locate(frame)
        # 重返同名落点时允许中间漏一帧。此处只决定走哪一条识别路径，绝不凭白标直接领。
        if target:
            if previous is not None and max(abs(previous.x-target.x),abs(previous.y-target.y))<=15:
                ctx._reward_landing=True
                record_reward(ctx,"rw_chest")
                raise RewardReturned()
            previous=target
        elif previous is None and gear.gate_scene(frame).has(name):
            return
        if now-shown>=1.5:
            return
        ctx.wait(.08)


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
    from devtools import materials,panels,tiers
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
            # 只有明确的寻路无进展能走此分支。失焦由控制器处理，战斗失败、急停、费用或未知弹窗原样退出。
            # 到时立即停止。不能把时间耗尽当成一次新的原档重入机会。
            budget.check(ctx)
            # 切回原窗口后，只采信当前前台重新核实的两帧标记，不能使用切窗前的旧证据。
            verified_epoch=budget.verified_epoch
            if verified_epoch!=vars(ctx).get("focus_epoch",0) or not _can_replay(ctx,name,tier,quota):
                record_reward(ctx,"rw_blocked")
                raise
            page,frame=panels.start(ctx)
            if (verified_epoch!=vars(ctx).get("focus_epoch",0) or not page.world()
                    or not vision.exploration(frame) or page.blocking_notice()
                    or page.has("击败","挑战失败","放弃","是否","消耗","对话","交谈","重新挑战","进入历练")):
                record_reward(ctx,"rw_obstructed")
                raise
            # 最后一步的惯性可能刚好进入领取范围。回到同一场的正式寻奖入口，沿用时间、步数和纠偏次数。
            # 若提示又在按 F 前移开，仍由 seek 判定是否能原地找回；已经打开选项则绝不再走这里。
            if beacon.interaction(frame):
                budget.check(ctx)
                record_reward(ctx,"rw_prompt")
                ctx.log("停步后出现领取提示，重新核实本场奖励，未重打")
                continue
            budget.check(ctx)
            # 末步冲刺期间白标会暂时隐藏。打开菜单前用最后一帧核实，原标已回则优先原地接续。
            # 在相同步数、转向和前台下只允许一次，避免静止画面反复触发。
            point=(budget.steps,budget.turns,verified_epoch)
            if recovered_at!=point and beacon.locate(frame) and budget.turns<beacon.MAX_TURNS:
                recovered_at=point
                record_reward(ctx,"rw_found")
                ctx.log("停稳后又看到原宝箱，原地对准，不传送")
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
            ctx.log(f"奖励寻路 · {error}。回到{name}{tiers.title(tier)}，有原奖励先接回，已消失才重打")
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
