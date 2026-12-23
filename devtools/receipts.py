"""只在本次任务内防止重复领取。余额由同号实读刷新，旧收据不参与新任务。"""
from dataclasses import dataclass
import re
from devtools import state_paths
import time


# 下列文件名只用于检查旧档与本机匿名映射的归属。保留原文件，不回放、不核销、不追加。
PATH=state_paths.ROOT/"领取核对.jsonl"
ACCOUNT_PATH=state_paths.ROOT/"消费核对.jsonl"
ASSIST_PATH=state_paths.ROOT/"协助核对.jsonl"
MONTHLY_PATH=state_paths.ROOT/"月卡核对.jsonl"
COFFEE={"coffee":"日常营业","peak":"峰值营业","fast":"五杯速刷"}
# 保留旧的单字报价。两位数只放行本机核实的面额，不能从两位数读数直接推断可开局范围。
COFFEE_PRICES=(*range(1,10),15,20)
# 与账号模块共用匿名键的格式，不接收昵称、UID 或手动档案。
_OWNER=re.compile(r"自动·[A-F0-9]{32}")
NAMES={**COFFEE,"repeat":"连续刷本","single":"单份奖励","daily":"城中漫游","footprints":"漫游足迹",
       "mail":"邮件附件","passbook":"侦探行令","stages":"阶段计划","estate":"地产普通收益",
       "estate_assist":"协助领取","estate_dispatch":"一键协助",
       "vine_reward_20":"竞秘四份奖励","vine_reward":"竞秘六份奖励","vine_reward_40":"竞秘八份奖励"}
PAID=("repeat","single")
# 竞秘三个报价和咖啡共用行程，一次只允许一个结果尚未返回的动作。
VINE_COSTS={"vine_reward_20":20,"vine_reward":30,"vine_reward_40":40}
VINE_TOPICS={n:key for key,n in VINE_COSTS.items()}
TRAVEL=frozenset((*VINE_COSTS,*COFFEE))
NAMES["refill"]="使用稳定剂"
NAMES["case_run"]="重案回顾单次领奖"
NAMES["monthly"]="当日月卡奖励"
# 稳定剂使精力增加，与精力领奖共用同一账号的防重保护。
CHARGES=TRAVEL.union(PAID,("refill","case_run"))


def receipt_files():
    """只给旧档归属检查提供路径和列数。八列代表旧档可能已有匿名账号，不能另造映射。"""
    return ((PATH,5),(ACCOUNT_PATH,8),(ASSIST_PATH,5),(ACCOUNT_PATH.with_name("双份核对.jsonl"),8),
            (ACCOUNT_PATH.with_name("稳定剂核对.jsonl"),8),(ACCOUNT_PATH.with_name("周本核对.jsonl"),8),
            (ACCOUNT_PATH.with_name("咖啡核对.jsonl"),8),(MONTHLY_PATH,5))


def _group(name):
    """按资源类型返回互锁组。同账号的咖啡三种开局和全部竞秘报价共用行程。"""
    return "energy" if name in PAID or name in ("refill","case_run") else "itinerary" if name in TRAVEL else name


def valid_price(cost):
    """只接收已适配的整数票价，排除布尔值、余额与未知的新报价。"""
    return type(cost) is int and cost in COFFEE_PRICES


def vine_topic(amount):
    """返回独立授权的竞秘项目名。实机仅验证了前三间胜局报价。"""
    if type(amount) is not int or amount not in VINE_TOPICS:
        raise ValueError("请确认本次竞秘用 20、30 或 40 点空闲行程")
    return VINE_TOPICS[amount]


def topics(task,plan=None,footprints=False,*,resume=False,refill_keep=None):
    """从任务及本次勾选项提取可能发起的领取。单场战斗和预览没有领取动作。"""
    if refill_keep is not None:
        # 连刷只在玩家明示允许用药后把稳定剂加入本次未结票据预检。
        if task!="repeat" or type(refill_keep) is not int or not 0<=refill_keep<=9999:
            raise ValueError("保留的体力药数量无效")
        return ("repeat","refill")
    if task=="case_run":
        # 仅独立周本可获得一笔 60 点资格，不能夹在队列或材料计划中。
        return ("case_run",)
    if task in COFFEE:
        return () if resume else (task,)
    if task=="daily_plan":
        # 混搭与单独连刷使用同一把精力锁。无副本的免费计划不使用任何消费凭据。
        from devtools.daily_plan import Plan
        if type(plan) is not Plan:
            raise ValueError("没有可核对的日常计划")
        return ((("repeat",) if plan.rows else ())+ (("refill",) if plan.stabilizers else ())
                +(("coffee","fast") if plan.travel=="drain" else ("coffee",) if plan.travel=="boost" else ())
                +topics("sequence",plan.steps,True))
    keys=plan if task=="sequence" else (task,)
    result=[]
    if task in ("vine","vine_reward") and plan is not None:
        return (vine_topic(plan),)
    for key in keys:
        if key in ("daily","chores"):
            result.append("daily")
            if footprints:
                result.append("footprints")
        if key in ("mail","chores"):
            result.append("mail")
        # 地产协助只在玩家选中该项后才会准备，同一轮内不能重放。
        if key=="estate":
            result.extend(("estate_assist","estate_dispatch"))
        if key in PAID or key in ("passbook","stages","vine_reward"):
            result.append(key)
    return tuple(dict.fromkeys(result))


def preflight_topics(task,plan=None,footprints=False,*,resume=False,refill_keep=None):
    """从本次明确勾选的项目确定允许范围。旧的免费记录不替玩家改动勾选。"""
    return topics(task,plan,footprints,resume=resume,refill_keep=refill_keep)


@dataclass(frozen=True)
class Ticket:
    """一次点击的核对凭据。相同任务再次发起时必须生成新的时间编号。"""
    name:str
    stamp:int
    before:int|None
    owner:str|None=None
    amount:int|None=None
    level:int|None=None

    def __post_init__(self):
        """限制代码、时间和精力或行程范围。免费任务不写入金额或文字内容。"""
        if (type(self.name) is not str or self.name not in NAMES or type(self.stamp) is not int
                or not 0<self.stamp<10**19):
            raise ValueError("领取记录的项目或时间异常")
        if self.owner is not None and (type(self.owner) is not str or not _OWNER.fullmatch(self.owner)
                                       or self.name not in CHARGES):
            raise ValueError("消费记录的匿名归属异常")
        if self.name=="case_run":
            if (not self.owner or type(self.before) is not int or not 60<=self.before<=240
                    or type(self.amount) is not int or self.amount!=60
                    or type(self.level) is not int or self.level not in range(1,7)):
                raise ValueError("未核实单次周本的账号、阶数、费用和余额")
            return
        if self.name=="refill":
            # 一笔只能使用一瓶。金额字段记恢复量，不记录账号持有的其他货币或库存。
            if (not self.owner or type(self.before) is not int or not 0<=self.before<=180 or
                    type(self.amount) is not int or self.amount!=60 or self.level is not None):
                raise ValueError("稳定剂用量或精力余额不符")
            return
        if self.name in COFFEE:
            if (self.owner is None or not valid_price(self.amount) or type(self.before) is not int
                    or not self.amount<=self.before<=300):
                raise ValueError("咖啡行程或账号未核实")
            if self.name=="peak":
                if self.level is not None:
                    raise ValueError("峰值营业没有日常关号")
            elif type(self.level) is not int or not 1<=self.level<=7 or self.name=="fast" and self.level!=7:
                raise ValueError("未核实咖啡营业关号")
            return
        # 历史单份凭据沿用空金额。只有有归属的连刷可额外登记准确的 60 点双倍档。
        if self.name=="repeat" and self.amount is not None:
            if (not self.owner or type(self.amount) is not int or self.amount!=60 or self.level is not None
                    or type(self.before) is not int or not 60<=self.before<=240):
                raise ValueError("双倍费用、账号或余额未核实")
            return
        if self.amount is not None or self.level is not None:
            raise ValueError("其他项目不能携带咖啡参数")
        if self.name in PAID:
            if type(self.before) is not int or not (170 if self.name=="single" else 30)<=self.before<=240:
                raise ValueError("本次精力读数异常")
        elif self.name in VINE_COSTS:
            # 竞秘实机余额上限为 300，至少要够本次确认的用量。与历练的 240 点精力相互隔离。
            if type(self.before) is not int or not VINE_COSTS[self.name]<=self.before<=300:
                raise ValueError("本次空闲行程读数异常")
        elif self.before is not None:
            raise ValueError("免费任务不记录精力")

    @property
    def group(self):
        """两种精力操作共用待核对状态，其他入口互不影响。"""
        return _group(self.name)

    @property
    def cost(self):
        """按已存的完整报价或固定的消费项目返回本次应扣数量，免费项目返回零。"""
        return self.amount if self.amount is not None else VINE_COSTS.get(self.name,30 if self.name in PAID else 0)

    def validate(self,action,after):
        """检查本次领取、余额或已证实的营业失败。读数异常不能解锁本轮下一笔。"""
        if self.name=="refill":
            # 恢复一瓶期间六分钟回能可能恰好跨点，最多接受额外自然恢复一点。
            if (action=="settled" and type(after) is int and after<=240
                    and after-self.before in (self.amount,self.amount+1)):
                return
            if action=="pending" and after is None:
                return
            raise RuntimeError("未确认稳定剂恢复结果，禁止重复使用")
        exact=self.name in ("repeat","case_run") or self.name in TRAVEL
        if action=="settled" and exact and type(after) is int and self.before-after==self.cost:
            return
        if after is None and (action=="pending" or action=="failed" and self.name in COFFEE
                              or action=="received" and not exact):
            return
        raise RuntimeError("本次结果与报价不一致，未重复操作，余额以下次刷新为准")


class Ledger:
    """一个执行器的一次任务只持有一份防重状态。结束后不把未读清的点击变成新任务的锁。"""

    def __init__(self):
        """用资源组或免费项目名作键，最多保留每组当前尚未结束的一次动作。"""
        self._active={}
        self.owner=None

    def bind(self,key):
        """以两帧验证后的匿名账号绑定当前任务，不接受执行中换号。"""
        if type(key) is not str or not _OWNER.fullmatch(key) or self.owner not in (None,key):
            raise RuntimeError("本次消费账号未识别或已改变，已停止")
        self.owner=key

    def pending(self):
        """返回本次仍在等待结果的动作快照，供输入看护和本次结算核对。"""
        return tuple(self._active.values())

    def require_clear(self,names,*,preflight=False):
        """在预检和实际消费前核对本机数据归属。已发出的同类动作一律先读结果。"""
        if CHARGES.intersection(names):
            state_paths.confirm_source()
        if any(_group(name) in self._active for name in names):
            raise RuntimeError("本次操作还在等结果，未重复点击")

    def begin(self,name,before=None,*,amount=None,level=None):
        """用本次已读出的余额、价格和关卡生成一次性凭据，免费操作不携带账号。"""
        return self.record(Ticket(name,time.time_ns(),before,self.owner if name in CHARGES else None,amount,level))

    def record(self,token):
        """登记已核实的同号报价。此处只防止本轮重复提交，单次与当日上限仍由原入口约束。"""
        if not isinstance(token,Ticket):
            raise RuntimeError("本次操作缺少有效报价")
        if token.name in CHARGES and (not self.owner or token.owner!=self.owner):
            raise RuntimeError("待提交的费用不属于当前账号")
        token.validate("pending",None)
        if token.group in self._active:
            raise RuntimeError("本次操作还在等结果，未重复点击")
        self._active[token.group]=token
        return token

    def finish(self,token,action,after=None):
        """只有本次实际登记的原对象能结束动作。失败或缺帧都不能用推算值补记到账。"""
        if (not isinstance(token,Ticket) or self._active.get(token.group) is not token
                or token.owner is not None and self.owner!=token.owner or action=="pending"):
            raise RuntimeError("本次结果没有对应的操作，未重复点击")
        token.validate(action,after)
        del self._active[token.group]


def check_day(ctx,token=None):
    """本轮授权和消费都要属于同一游戏日，旧日的动作不能记入新日。"""
    from devtools import energy_clock
    now=energy_clock.day(int(time.time()))
    original=getattr(ctx.stop,"_maid49_day",None)
    if (original is not None and original!=now or token is not None and token.name in CHARGES
            and energy_clock.day(token.stamp//1_000_000_000)!=now):
        raise RuntimeError("已跨游戏日，未向新日重复提交")


def begin(ctx,name,before=None,*,amount=None,level=None):
    """按当前账号、报价和额度准备一次操作，在实际发送前登记防重状态。"""
    ledger=vars(ctx).get("ledger")
    if ledger is not None:
        check_day(ctx)
    if name in CHARGES:
        session=vars(ctx).get("energy_session")
        if ledger is None or session is None:
            raise RuntimeError("缺少本轮账号或消费核对账本，未点击")
        epoch=ctx.focus_epoch
        ledger.bind(session.verify_account(ctx))
        if ctx.focus_epoch!=epoch or ctx.focus_pending.is_set():
            raise RuntimeError("核对账号时发生切窗，未确认本次报价")
        ledger.require_clear((name,))
        if name in TRAVEL:
            # 用开局时实际可见的余额刷新行程，不能从旧时钟推算定价。
            from devtools import travel_clock
            travel_clock.save(ctx,ledger.owner,before)
            if ctx.task_id=="daily_plan" and (name not in COFFEE or vars(ctx).get("_watch") is None or not ctx.paid):
                raise RuntimeError("日常营业需要本次已确认的行程安排和急停保护")
        ctx.check()
    if ledger is None:
        return None
    # 实机领取先做内存报价。鼠标移动、按钮悬停以及最后的落点核实都不会留下假消费。
    # 咖啡和精力共用按下前登记。报价与货架核对阶段不留假待核；红藤胜局的独立领取仍按原流程预写。
    if (name in PAID or name in ("refill","case_run") or name in COFFEE) and vars(ctx).get("_watch") is not None and vars(ctx).get("paid") is True:
        if vars(ctx).get("_payment") is not None:
            raise RuntimeError("本次领取已有报价，未重复提交")
        token=Ticket(name,time.time_ns(),before,ledger.owner,amount,level)
        if name in COFFEE and ctx.task_id=="daily_plan":
            from devtools import daily_coffee
            daily_coffee.check(ctx,token)
        ctx._reward_quote=ctx._payment=token
        ctx._quote_epoch=epoch
        ctx._sent=False
        return token
    token=ledger.begin(name,before,amount=amount,level=level)
    _register(ctx,token)
    return token


def check_quote_owner(ctx,token):
    """仅核实未登记报价的原账号。切窗后必须重新读号，期间再次失焦、已登记或账号变化均停止。"""
    if (token is not vars(ctx).get("_reward_quote") or token is not vars(ctx).get("_payment")
            or vars(ctx).get("_sent") is not False or ctx.claim_attempted and token in ctx.ledger.pending()):
        raise RuntimeError("该笔消费可能已经发出，未重复提交")
    epoch=ctx.focus_epoch
    if epoch!=vars(ctx).get("_quote_epoch"):
        if ctx.energy_session.verify_account(ctx)!=token.owner or ctx.focus_epoch!=epoch or ctx.focus_pending.is_set():
            raise RuntimeError("切窗后未核实同一账号，未确认费用")
        ctx._quote_epoch=epoch


def commit_reward(ctx):
    """在落点和焦点核对通过后、左键真正按下前登记本笔费用。没有本轮报价时不能创建收据。"""
    token=vars(ctx).get("_reward_quote")
    if (not isinstance(token,Ticket) or not (token.name in PAID and ctx.phase=="reward_claim"
            or token.name=="case_run" and ctx.phase=="case_claim" and ctx.task_id=="case_run"
            or token.name=="refill" and ctx.phase=="refill_confirm"
            or token.name in COFFEE and ctx.phase=="coffee_start" and ctx.task_id in (token.name,"daily_plan")
            and token is vars(ctx).get("coffee_ticket"))
            or token is not vars(ctx).get("_payment") or vars(ctx).get("_sent") is not False
            or not token.owner or token.owner!=ctx.ledger.owner or not ctx.paid):
        raise RuntimeError("费用确认和本轮报价不匹配，未领取")
    ctx.check()
    # 这里只检查刚核实的前台代次，不持松键锁做识别或等待。
    check_day(ctx,token)
    if vars(ctx).get("_quote_epoch")!=ctx.focus_epoch or ctx.focus_pending.is_set():
        raise RuntimeError("报价后前台发生变化，未确认费用")
    if token.name in COFFEE and ctx.task_id=="daily_plan":
        # 只有签发时冻结的账号、游戏日、关卡和额度可以在按下前占位。任一写入失败均不点击。
        from devtools import daily_coffee
        daily_coffee.check(ctx,token,commit=True)
    ctx.ledger.record(token)
    ctx._reward_quote=None
    _register(ctx,token)


def _register(ctx,token):
    """仅在登记本次操作后标记为已尝试，悬停预览不算一次。"""
    run=vars(ctx).get("run_record")
    if run is not None:
        run.pending.add(token.stamp)
    if token.name in CHARGES:
        # 输入前占用对应资源组，已按下的动作不能因漏读而重发。
        ctx.claim_attempted=True
        # 仅本轮核准的下一次实际左键可使用此凭据。中断或进程重启后绝不重新生成授权。
        ctx._payment=token
        ctx._sent=False
        if token.name in TRAVEL:
            from devtools import travel_clock
            travel_clock.publish(ctx,token.owner)
        ctx.check()


def same_delivery(ctx,token):
    """核对领取按下时的凭据、游戏窗口和连续前台区间，返回能否沿用该次账号核验。"""
    marker=vars(ctx).get("_reward_delivery")
    return bool(marker and marker[0] is token and marker[1] is vars(ctx).get("game")
                and marker[2]==vars(ctx).get("focus_epoch") and not ctx.focus_pending.is_set())


def finish(ctx,token,after=None,*,settle_plan=False):
    """付费回执只验一次账号。连刷先写本次精力和计划，再结束同一收据。"""
    if settle_plan:
        if (not isinstance(token,Ticket) or token.name!="repeat" or not token.owner
                or token is not vars(ctx).get("_payment") or vars(ctx).get("_sent") is not True
                or token not in ctx.ledger.pending() or ctx.ledger.owner!=token.owner):
            raise RuntimeError("领取凭据不符，不更新计划")
        token.validate("settled",after)
    if token is not None:
        if token.owner is not None:
            check_day(ctx,token)
            session=vars(ctx).get("energy_session")
            # 实机「历练成功」遮住编号。沿用同一前台任务下单时刚绑定的账号，只结清该笔已发出的领取。
            # 重开程序、缺回执、换账号或行程类消费仍需现场读号，不能凭历史记录继续。
            received=(token.name in PAID and same_delivery(ctx,token) and session is not None
                      and session.key==token.owner==ctx.ledger.owner
                      and vars(ctx).get("_reward_success") is token and vars(ctx).get("_payment") is token
                      and vars(ctx).get("_sent") is True and getattr(ctx,"phase",None)=="reward_claim")
            if token.name=="case_run":
                # 周本回执只能结清同次已送达的票据。不得借普通双倍推进计划或复用成功标志。
                from devtools import case_review
                received=bool(same_delivery(ctx,token) and session and session.key==token.owner==ctx.ledger.owner
                              and vars(ctx).get("_reward_success") is token and vars(ctx).get("_payment") is token
                              and vars(ctx).get("_sent") is True and case_review.verified_return(ctx,token))
                if not received or token not in ctx.ledger.pending():
                    raise RuntimeError("周本回执未与本次按下对应，未重复点击")
                token.validate("settled",after)
                from devtools import energy_clock
                energy_clock.observe(ctx,after,settled=True,weekly=True)
            if not received and (session is None or session.verify_account(ctx)!=token.owner):
                raise RuntimeError("账号与本次消费不一致，未向其他账号写入余额")
            ctx.check()
        if settle_plan or token.name=="single" and token.owner:
            # 单领和连刷均依据成功页更新精力记录和周常。单领的账本仍记 received，不伪造领后读数。
            # 扣减只用于展示及剩余次数，不能用推算值为下一次领取定价。
            from devtools import energy_clock
            if not settle_plan and (vars(ctx).get("_reward_success") is not token
                    or token is not vars(ctx).get("_payment") or vars(ctx).get("_sent") is not True
                    or token not in ctx.ledger.pending() or token.owner!=ctx.ledger.owner):
                raise RuntimeError("单份成功回执与本轮领取不符，未重复点击")
            balance=after if settle_plan else token.before-token.cost
            energy_clock.observe(ctx,balance,settled=True,units=token.cost//30)
        if token.name=="refill" and ctx.task_id in ("repeat","daily_plan"):
            # 两种用药入口都在最后读号之后再核实本瓶，切窗不得用旧读数结清。
            from devtools import refill
            if (not refill.same_panel(ctx,token.before) or vars(ctx).get("_sent") is not True
                    or vars(ctx).get("_payment") is not token):
                raise RuntimeError("体力药的使用结果没有读清，未重复操作")
        if token.name in TRAVEL:
            from devtools import travel_clock
            travel_clock.save(ctx,token.owner,after,ticket=token)
        ctx.ledger.finish(token,"settled" if after is not None else "received",after)
        if token.name in TRAVEL:
            travel_clock.publish(ctx,token.owner)
        run=vars(ctx).get("run_record")
        if run is not None:
            run.pending.discard(token.stamp)
        if vars(ctx).get("_payment")==token:
            ctx._reward_success=None
            ctx._reward_delivery=None
            ctx._payment=None
            ctx._sent=True
