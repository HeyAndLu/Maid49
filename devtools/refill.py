"""国服 1080p 历练补充面板。只认稳定剂，绝不切换到右侧货币。"""
import re
from dataclasses import dataclass

import vision
from devtools import energy
from devtools.quota import Quota


# 本机历练页实测。两个物品并排，左侧紫瓶，右侧为金色货币。按钮在物品说明下方。
TITLE=(475,270,616,319)
STOCK=(824,506,952,536)
OFFER=(823,565,1089,604)
BACK=(752,740,824,786)
ACCEPT=(1093,740,1167,786)
CANCEL=(789,763)
CONFIRM=(1132,763)
# 单瓶报价固定为 60 点。每段最多补一条精力，即四瓶，库存框最多能读四位十进制数字。
GAIN=60
MAX_BOTTLES=energy.MAX_ENERGY//GAIN
MAX_KEEP=9999


def can_cancel(frame):
    """从本帧的标题和左键文字判断能否安全退出，未选稳定剂时也可以取消。"""
    return [s.strip() for s,_ in vision.words_at(frame,TITLE,BACK)]==["精力补充","取消"]


def stock(frame,*,strict=False):
    """从画面 frame 读取紫瓶库存，非本品或缺字返回空值。strict 额外校验自动保留所需的读数质量。"""
    # 选中紫瓶时左边框亮起，右侧金色货币的框保持暗色。只读边线，避免图标闪光干扰。
    if ((frame[393:525,822:826].min(2)>160).mean()<.30
            or (frame[398:512,969:975].min(2)>160).mean()>.20):
        return None
    rows=vision.words_at(frame,TITLE,STOCK,OFFER,ACCEPT)
    words=[s.strip().replace(" ","") for s,_ in rows]
    if (len(words)!=4 or words[0]!="精力补充" or words[2:]!=["消耗1稳定剂补充60精力","确认"]
            or not re.fullmatch(r"[0-9]{1,4}",words[1])):
        return None
    if strict:
        # 短数字置信度比长句低。单字沿用 footprints 的 0.47，多位沿用 supplies 双位价格的 0.60。
        # 标题、完整报价和确认键要求同帧精确匹配，库存还要在下一帧和实际点击前复核。
        minimum=.47 if len(words[1])==1 else .60
        if not minimum<=rows[1][1]<=1 or str(int(words[1]))!=words[1]:
            return None
    return int(words[1])


def cancel(ctx):
    """关闭当前精力补充预览。返回实际回到的历练页余额，绝不在关闭失败后补点。"""
    ctx.phase="refill_cancel"
    vision.require_view(ctx,can_cancel,"精力补充页左侧取消",attempts=6)
    ctx.click(*CANCEL)
    # 取消已发，等原面板淡出后再交叉核实两帧历练余额，不补点取消或重开面板。
    value=vision.steady_value(ctx,lambda frame:None if can_cancel(frame) else energy.followup(frame),pause=.12)
    if value is not None:
        return value
    raise RuntimeError("已取消补充，未读清历练页")


def same_panel(ctx,before):
    """核实补充面板与最新精力来自同一游戏和未中断的前台区间，返回能否沿用本次缺口。"""
    marker=vars(ctx).get("_refill_opening")
    return bool(marker and marker[0] is ctx.game and marker[1]==ctx.focus_epoch and marker[2]==before
                and not ctx.focus_pending.is_set())


def read_clock(ctx,value):
    """独立体力刷新专用。输入历练实读值，返回取消后的余额和可选的同号恢复时刻，不使用稳定剂。"""
    import time
    from devtools import energy_clock as ec,receipts
    session=vars(ctx).get("energy_session")
    # 只允许新鲜历练页的手动更新。已满、身份不明、有待核费用或其他业务占用时沿用原实读值。
    if (ctx.task_id!="energy_read" or ctx.paid or value>=energy.MAX_ENERGY or not session
            or session.profile!=ec.AUTO or not session.key or session.payment or session.plan
            or any(vars(ctx).get(k) for k in ("_payment","cost_token","_reward_quote","_sent","_committing"))
            or vars(ctx).get("ledger") and any(t.name in receipts.CHARGES for t in ctx.ledger.pending())
            or any(row.pending for _,row in session.book._readings(session.key))):
        return value,None
    # 这个按钮只有查看权限。完整核对账号后才打开，永远不走选物品、右侧确认或收费处理。
    frame,epoch=ctx._frame,ctx.focus_epoch
    try:
        owner=session.verify_account(ctx,startup=True)
    except ec.AccountUnreadable:
        # 还没打开补充页。只在缺字时放弃可选的时钟预览，换号、账本异常、F9 和实际输入都不由此处处理。
        owner=None
    if (frame is None or frame is not ctx._frame or epoch!=ctx.focus_epoch
            or ctx.frame_epoch!=epoch or ctx.focus_pending.is_set()):
        # 切换页面后既不能在别的页面点加号，也不能写回切换前的余额。
        raise ec.ReadBalanceAgain("刷新体力时已换页，原数值作废")
    if owner is None:
        ctx.log("本页编号尚未读清，先更新体力，不打开补充页")
        return value,None
    before=energy.open_refill(ctx)
    epoch=ctx.focus_epoch
    previous=None
    next_at=None
    cancel_ready=False
    # 实测两个时钟都在 y=696 这一行，数值框与国服行程面板相同。淡入时等新图，不重新打开预览。
    clocks=((839,681,925,710),(1066,681,1153,710))
    # 预览中的秒数只能用相邻两帧核实。整组缺字后延迟重读，绝不重复打开或确认预览。
    ctx.wait(.20)
    for frame in vision.pairs(ctx,pause=.135):
        cancel_ready=frame is not None and can_cancel(frame)
        if not cancel_ready:
            previous=None
            continue
        stamp=int(time.time())
        pair=ec.recovery_pair(vision.words_at(frame,*clocks),before,energy.MAX_ENERGY,ec.TICK)
        if pair and previous and 0<=previous[0]-pair[0]<=2:
            next_at=stamp+pair[0]
            break
        previous=pair
    # 即使数字糊了也要优先取消返回。未知提示、切窗换号和不明费用一律不得接作确认。
    if not cancel_ready:
        vision.require_view(ctx,can_cancel,"精力预览取消",attempts=6)
    if not same_panel(ctx,before) or epoch!=ctx.focus_epoch:
        # 失焦时原读数作废。只要仍是本号的原预览，可按再次确认过的取消返回。
        next_at=None
        if owner!=session.verify_account(ctx):
            raise RuntimeError("精力预览账号发生变化，保留当前界面")
        vision.require_view(ctx,can_cancel,"精力预览取消")
    actual=cancel(ctx)
    if actual not in (before,before+1) or actual>energy.MAX_ENERGY:
        raise RuntimeError("取消预览后体力有变化，未使用体力药")
    # 临界秒优先信返回列表的真实数值。只有恰好跨过刚才读到的一点才将锚点顺延一个周期。
    now=int(time.time())
    if next_at and actual==before+1 and next_at<=now+1:
        next_at+=ec.TICK
    if (next_at and actual<energy.MAX_ENERGY and 0<next_at-now<=ec.TICK and epoch==ctx.focus_epoch
            and not ctx.focus_pending.is_set() and owner==session.key):
        return actual,(owner,epoch,next_at)
    ctx.log("体力已更新，下一点暂按上次记录估算")
    return actual,None


def permitted(ctx,frame):
    """按控制器 ctx 的任务分别核对日常和独立连刷，返回画面 frame 是否可确认当前这一瓶。"""
    from devtools import receipts
    ticket=vars(ctx).get("_payment")
    session=vars(ctx).get("energy_session")
    if not (ctx.paid and session is not None
            and isinstance(ticket,receipts.Ticket) and ticket.name=="refill" and ticket.amount==GAIN
            and ticket is vars(ctx).get("_reward_quote") and ticket.owner==ctx.ledger.owner==session.key
            and same_panel(ctx,ticket.before) and not vars(ctx).get("_sent")):
        return False
    used=vars(ctx).get("stabilizers_used",0)
    if ctx.task_id=="repeat":
        # 移动前与按下前均重读原位选中框、报价和库存。其间少一瓶或多一瓶都不能沿用本次报价。
        quote=vars(ctx).get("_repeat_refill")
        return (type(quote) is _RepeatQuote and quote.ticket is ticket and quote.used==used
                and _bound(ctx,quote.quota,quote.completed)
                and _allowed(quote.quota,ticket.before,quote.keep,quote.segment_used,quote.count)
                and (quote.threshold is None or ticket.before<quote.threshold)
                and quote.count==quote.initial-used
                and stock(frame,strict=True)==quote.count)
    # 日常沿用本次明确选择的瓶数，绝不从连刷的保留量推断手动授权。
    count=vars(ctx).get("_daily_stock")
    return (ctx.task_id=="daily_plan" and session.plan is not None and session.completed==0 and used<session.plan.stabilizers
            and session.plan.refill_count(ticket.before)>0 and type(count) is int and count>0
            and stock(frame,strict=True)==count)


@dataclass
class RepeatStock:
    """同一连刷任务的保留量、初始库存与累计瓶数。仅阈值模式可跨段用药，实例不写入设置。"""
    keep:int
    threshold_mode:bool
    initial:int|None=None
    used:int=0
    # 未读清或库存不符时，即使取消期间自然恢复到能开战，也不再发起后续补充。
    closed:bool=False

    @property
    def available(self):
        """返回首次读数允许的剩余瓶数，首次未读用空值表示，不能据此确认用药。"""
        if self.closed:
            return 0
        return None if self.initial is None else max(0,self.initial-self.keep-self.used)

    @property
    def limit(self):
        """返回整次阈值连刷的份数硬上限。初始满精力八份，加上每瓶最多两份。"""
        from devtools.daily_plan import COST,MAX_RUNS
        return MAX_RUNS+max(0,(self.initial or 0)-self.keep)*(GAIN//COST)

    def freeze(self,ctx,count):
        """首次稳定读到库存 count 后固定上限，只给阈值模式的控制器 ctx 增加一次预算，无返回值。"""
        from devtools.daily_plan import MAX_RUNS
        if self.initial is not None or self.used or type(count) is not int or not 0<=count<=MAX_KEEP:
            raise RuntimeError("体力药库存无效或已确认，不能重新分配额度")
        self.initial=count
        if self.threshold_mode:
            # 与 tasks.execute 的七分钟和 desktop.Controller 的每份 1150 次输入一致。切段不重置计数。
            extra=self.limit-MAX_RUNS
            ctx.end+=420*extra
            ctx.action_limit+=1150*extra
            ctx.log(f"体力药库存 {count} 瓶，保留 {self.keep} 瓶，本次最多用 {self.available} 瓶")


@dataclass(frozen=True)
class _RepeatQuote:
    """单瓶凭据绑定原段预算、保留量、全程与本段用量、初始与本次库存、已结清份数。"""
    quota:Quota
    keep:int
    used:int
    segment_used:int
    initial:int
    count:int
    completed:int
    threshold:int|None
    ticket:object


def _bound(ctx,quota,completed):
    """检查控制器 ctx、本段预算 quota 及之前核账份数 completed，返回是否仍为原号和原副本。"""
    from devtools import energy_clock
    session=vars(ctx).get("energy_session")
    ledger=vars(ctx).get("ledger")
    return (type(quota) is Quota and ctx.task_id=="repeat" and ctx.paid is True and vars(ctx).get("_watch") is not None
            and session is not None and session.payment and session.profile==energy_clock.AUTO
            and session.plan is None and session.completed==completed and session.reserve==quota.reserve
            and ledger is not None and bool(session.key) and session.key==ledger.owner
            and quota.stage==ctx.party_stage and quota.planned is None
            and quota.tier is None and not quota.pending and not quota.completed
            and vars(ctx).get("cost_token") is None)


def check_repeat(ctx,quota,keep):
    """验证控制器 ctx、连刷预算 quota 和保留瓶数 keep。成功无返回值，拒绝复用既有用药或报价。"""
    if type(keep) is not int or not 0<=keep<=MAX_KEEP:
        raise ValueError(f"保留稳定剂必须是 0 至 {MAX_KEEP} 的整数")
    if (not _bound(ctx,quota,0) or vars(ctx).get("stabilizers_used",0)
            or any(vars(ctx).get(name) is not None for name in ("_payment","_reward_quote","_repeat_refill"))):
        raise RuntimeError("未核实独立连刷的账号、副本或用药授权，未补充精力")


def useful(quota,balance,bottles):
    """按连刷预算 quota、实读余额 balance 和可用瓶数 bottles，返回无溢出时能否多打至少一份。"""
    from devtools.daily_plan import COST
    # 用只读预算计算，不能调用会冻结可打份数的 remaining。保留精力很高时，多瓶合计仍不足一份也不用。
    current=energy.budget(balance,COST,quota.reserve,quota.limit)
    room=(energy.MAX_ENERGY-balance)//GAIN
    after=balance+min(room,bottles)*GAIN
    return energy.budget(after,COST,quota.reserve,quota.limit)>current


def _allowed(quota,balance,keep,used,count):
    """按预算 quota、余额 balance、保留 keep、已用 used 和库存 count，返回能否再用一瓶。"""
    # 每瓶都按最新余额重新计算。先达到用户次数、四瓶、库存保留线或精力上限中的任一项即结束。
    return (type(keep) is int and 0<=keep<=MAX_KEEP and type(used) is int and 0<=used<MAX_BOTTLES
            and type(count) is int and keep<count<=MAX_KEEP
            and useful(quota,balance,min(MAX_BOTTLES-used,count-keep)))


def _repeat_stock(ctx):
    """从控制器 ctx 取得连续两帧一致的稳定剂库存，未选紫瓶、缺字或报价不稳返回空值。"""
    # 空库存也按同样的条件读两帧，不能用一帧弱读决定放弃或追加用药。
    return vision.steady_value(ctx,lambda frame:stock(frame,strict=True),pause=.13)


def _read_return(ctx,before,*,ticket):
    """日常和连刷共用。按原窗口 ctx、本瓶凭据 ticket 和使用前余额 before 核实两帧，返回到账余额。"""
    import time
    from devtools import duel,receipts
    if (not isinstance(ticket,receipts.Ticket) or ticket.name!="refill"
            or ticket.before!=before or ticket.amount!=GAIN):
        raise RuntimeError("稳定剂凭据与本次补充不符，保留待核记录")
    # 至多等十秒，只读回执，绝不重按。允许每六分钟自然恢复一点恰好跨过确认时刻。
    end=time.monotonic()+10
    previous=None
    while time.monotonic()<end:
        ctx.wait(.12)
        frame=duel.sample(ctx)
        if not same_panel(ctx,before) or ctx._payment is not ticket or vars(ctx).get("_sent") is not True:
            raise RuntimeError("稳定剂确认后窗口或凭据已变化，保留待核记录")
        # 暗场或原补充页尚未消失时重新计数，不能将淡出前后两帧拼成连续到账证据。
        if frame is None or can_cancel(frame):
            previous=None
            continue
        try:
            value=energy.followup(frame)
        except vision.TimedOverlay:
            previous=None
            continue
        if value is not None and value-before in (GAIN,GAIN+1) and previous==value:
            # 两种模式都仅允许结清本号已发送的这一瓶。核对失败时不改账、不追加点击。
            if (not same_panel(ctx,before) or ctx._payment is not ticket or ticket not in ctx.ledger.pending()
                    or ticket.owner!=ctx.ledger.owner or ticket.owner!=ctx.energy_session.key):
                raise RuntimeError("未核实本瓶对应的账号和待核记录，停止补充")
            return value
        previous=value
    raise RuntimeError("稳定剂已点击，未确认精力增加，已保留本次待核记录")


def apply_repeat(ctx,quota,stock_plan,balance,completed):
    """在控制器 ctx 上按预算 quota、库存计划 stock_plan 和累计份数 completed 从 balance 补充，返回实读余额。"""
    from devtools import combat,energy_clock,receipts
    from devtools.daily_plan import COST
    keep=stock_plan.keep
    threshold=quota.reserve+COST
    for segment_used in range(MAX_BOTTLES):
        ctx.check()
        # 阈值模式只恢复到够下一份，绝不提前灌满。次数模式仍按用户本次指定份数计算。
        if (stock_plan.threshold_mode and balance>=threshold or stock_plan.available==0
                or not useful(quota,balance,MAX_BOTTLES-segment_used)):
            break
        # 同号、阵容与设置已核实且上笔结清后，才可在开战前打开历练页的加号。
        if (not _bound(ctx,quota,completed) or not combat.confirmed(ctx)
                or vars(ctx).get("stabilizers_used",0)!=stock_plan.used
                or any(vars(ctx).get(name) is not None for name in ("_payment","_reward_quote","_repeat_refill","_again"))):
            raise RuntimeError("未核实连刷账号或战斗设置，未使用稳定剂")
        ctx.ledger.require_clear(("repeat","refill"))
        before=energy.open_refill(ctx)
        count=_repeat_stock(ctx)
        if not same_panel(ctx,before) or before not in (balance,balance+1):
            raise RuntimeError("补充面板的窗口或精力读数有变化，未确认本瓶")
        # 只冻结首次实读。再开面板时库存必须等于最初库存扣去全部已核账瓶数，跨段也不得扩额。
        if stock_plan.initial is None and count is not None:
            stock_plan.freeze(ctx,count)
        if count is None or count!=stock_plan.initial-stock_plan.used:
            stock_plan.closed=True
        if (stock_plan.closed or stock_plan.threshold_mode and before>=threshold
                or not _allowed(quota,before,keep,segment_used,count)):
            balance=cancel(ctx)
            if not same_panel(ctx,before) or balance not in (before,before+1):
                raise RuntimeError("取消后未核实原窗口和精力余额，停止连刷")
            energy_clock.observe(ctx,balance)
            ctx.log("库存或补充条件不满足，已取消补充，按现有精力连刷")
            break
        # begin 重读自动账号并生成报价。只有输入看护才可在真实按下前登记待核记录。
        ctx.phase="refill_confirm"
        ticket=receipts.begin(ctx,"refill",before,amount=GAIN)
        ctx._repeat_refill=_RepeatQuote(quota,keep,stock_plan.used,segment_used,stock_plan.initial,count,completed,
                                        threshold if stock_plan.threshold_mode else None,ticket)
        try:
            vision.require_view(ctx,lambda current:permitted(ctx,current),"稳定剂原报价及使用凭据")
            ctx.click(*CONFIRM)
        finally:
            # 无论中断发生在按下前后，均作废当前面板的用药授权，不能清除已登记的费用凭据。
            ctx._repeat_refill=None
        balance=_read_return(ctx,before,ticket=ticket)
        # 仅结清实际增加的精力，不推进副本份数或周常消耗。下一瓶仍需重新验号、读价和检查库存。
        receipts.finish(ctx,ticket,balance)
        stock_plan.used+=1
        ctx.stabilizers_used=stock_plan.used
        energy_clock.observe(ctx,balance)
        ctx.log(f"连刷已用 {stock_plan.used} 瓶体力药，至少保留 {keep} 瓶，精力 {before} → {balance}/240")
    return balance


def apply(ctx,plan,balance):
    """根据日常计划缺口逐瓶补充，返回本次实读余额。没有库存或未选紫瓶时取消，按现有余额分配。"""
    from devtools import energy_clock,receipts
    if (ctx.task_id!="daily_plan" or not ctx.paid or ctx.energy_session.plan is not plan
            or not ctx.energy_session.key or ctx.energy_session.key!=ctx.ledger.owner):
        raise RuntimeError("当前日常未授权补充精力")
    # 记录在本次运行的控制器上，即使免费导航重入也不会重置已用瓶数。
    used=vars(ctx).get("stabilizers_used",0)
    reopened=False
    while used<plan.stabilizers and plan.refill_count(balance):
        ctx.check()
        before=energy.open_refill(ctx)
        if not plan.refill_count(before):
            balance=cancel(ctx)
            break
        # 动画中缺字只再取新帧，不切换右侧道具，也不点击任何购买入口。
        count=_repeat_stock(ctx)
        if not count:
            balance=cancel(ctx)
            ctx.log("未发现已选中的库存稳定剂，使用现有精力")
            break
        if not same_panel(ctx,before):
            # 面板打开后切窗会让旧缺口失效。只取消本次预览，回历练重读；连续干扰则按现有精力执行。
            balance=cancel(ctx)
            if reopened:
                ctx.log("补充面板多次切窗，改用现有精力")
                break
            reopened=True
            continue
        ctx.phase="refill_confirm"
        ticket=receipts.begin(ctx,"refill",before,amount=GAIN)
        ctx._daily_stock=count
        try:
            vision.require_view(ctx,lambda current:permitted(ctx,current),"日常稳定剂原库存和用量")
            ctx.click(*CONFIRM)
        finally:
            ctx._daily_stock=None
        # 成功恢复后只写最新读数，不当作已经领过一份副本奖励，不改变周常消耗进度。
        balance=_read_return(ctx,before,ticket=ticket)
        receipts.finish(ctx,ticket,balance)
        used+=1
        reopened=False
        ctx.stabilizers_used=used
        energy_clock.observe(ctx,balance)
        ctx.log(f"精力补充完成，已用 {used}/{plan.stabilizers} 瓶稳定剂，{before} → {balance}/240")
    return balance
