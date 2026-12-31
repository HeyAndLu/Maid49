"""只在本次任务内防止重复领取。余额由同号实读刷新，旧收据不参与新任务。"""
from dataclasses import dataclass
import re
from modules.recovery import clicks, incidents
from modules.management.resources import state_paths
import time


# 下列文件名只用于检查旧档与本机匿名映射的归属。保留原文件，不回放、不核销、不追加。
PATH=state_paths.ROOT/"领取核对.jsonl"
ACCOUNT_PATH=state_paths.ROOT/"消费核对.jsonl"
ASSIST_PATH=state_paths.ROOT/"协助核对.jsonl"
MONTHLY_PATH=state_paths.ROOT/"月卡核对.jsonl"
COFFEE={"coffee":"日常营业","peak":"峰值营业","fast":"五杯速刷"}
# 保留旧的单字报价。两位数只放行本机核实的面额，不能从两位数读数直接推断可开局范围。
COFFEE_PRICES=(*range(1,10),15,20)


def _valid_owner(key):
    """只接受两种任务归属。具体使用哪种仍由执行器对照本次设置和游戏窗口判定。"""
    from modules.management.resources.energy_clock import owner_mode
    return owner_mode(key) is not None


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
        from modules.management.daily_plan.daily_plan import Plan
        if type(plan) is not Plan:
            raise ValueError("没有可核对的日常计划")
        return ((("repeat",) if plan.rows or plan.hotel_energy else ())+ (("refill",) if plan.stabilizers else ())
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
        if self.owner is not None and (not _valid_owner(self.owner)
                                       or self.name not in CHARGES):
            raise ValueError("消费记录归属异常")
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

    def validate(self,action,after,*,claim_before=None):
        """检查本次领取、余额或已证实的营业失败。读数异常不能解锁本轮下一笔。"""
        if self.name in COFFEE:
            # before 属于开局报价。制作期间行程可自然增长，扣费只认领取前与到账后的实读差。
            if action in ("pending","failed") and after is None and claim_before is None:
                return
            if (action=="settled" and type(claim_before) is int and self.cost<=claim_before<=300
                    and type(after) is int and 0<=after<=300 and claim_before-after==self.cost):
                return
            raise RuntimeError("本局领取前后实读行程与单价不符，保留待核，未再次领取")
        if claim_before is not None:
            raise RuntimeError("本次操作不能使用咖啡领取余额")
        if self.name=="refill":
            # 恢复一瓶期间六分钟回能可能恰好跨点，最多接受额外自然恢复一点。
            if (action=="settled" and type(after) is int and after<=240
                    and after-self.before in (self.amount,self.amount+1)):
                return
            if action=="pending" and after is None:
                return
            raise RuntimeError("未确认稳定剂恢复结果，禁止重复使用")
        if self.name=="case_run" and action=="settled" and type(after) is int:
            # 仅用于本票金额的数值校验。结清还要验证同场离场、同档次数和当前实际读数。
            if 0<=after<=240 and after-(self.before-self.cost) in (0,1):
                return
        if self.name=="repeat" and self.owner and action=="received" and after is None:
            # received 仅确认成功页与份数，Ledger.finish 还要验证本轮原票和送达。
            return
        exact=self.name in (*PAID,"case_run") or self.name in VINE_COSTS
        if self.name=="single" and action=="received" and after is None:
            return
        if action=="settled" and exact and type(after) is int and self.before-after==self.cost:
            return
        if after is None and (action=="pending" or action=="received" and not exact):
            return
        raise RuntimeError("本次结果与报价不一致，未重复操作，余额以下次刷新为准")


class Ledger:
    """执行器只持本次原票，新的任务以游戏实读为准。"""

    def __init__(self):
        """用资源组或免费项目名作键，最多保留每组当前尚未结束的一次动作。"""
        self._active={}
        self._closed_charge=None
        self._coffee_receipt=None
        self.owner=None

    def bind(self,key):
        """以本次确认的记录键绑定任务，不接受执行中换号或切换记录方式。"""
        if not _valid_owner(key) or self.owner not in (None,key):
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
        if token.name in CHARGES:
            # 只保留最近一次收费结清。新票一经登记，即使最后未送达，也不能再用上一笔解释发送标志。
            self._closed_charge=None
        if token.name in COFFEE:
            self._coffee_receipt=None
        self._active[token.group]=token
        return token

    def finish(self,token,action,after=None,*,claim_before=None,receipt_ctx=None):
        """直接结束不涉及余额事务的原票，例如已证实没有领取的营业失败。"""
        close=self._prepare_finish(token,action,after,claim_before=claim_before,receipt_ctx=receipt_ctx)
        close()

    def _prepare_finish(self,token,action,after=None,*,claim_before=None,receipt_ctx=None,recheck=None):
        """事务提交前完成所有可能失败的校验。返回值只供同一调用栈在提交成功后同步内存。"""
        if (not isinstance(token,Ticket) or self._active.get(token.group) is not token
                or token.owner is not None and self.owner!=token.owner or action=="pending"):
            raise RuntimeError("本次结果没有对应的操作，未重复点击")
        token.validate(action,after,claim_before=claim_before)
        # 仅营业已确认零道具且没有发起领取时，原失败页可单独关闭开局占位。
        # 其他收费必须走本轮结算事务，不能凭金额恰好相等就删除在途凭据。
        if token.name in CHARGES and receipt_ctx is None and not (token.name in COFFEE and action=="failed"):
            raise RuntimeError("缺少本轮原单和实收核对，未解除待核")
        if token.owner and token.name in (*PAID,"case_run"):
            if (receipt_ctx is None or receipt_ctx.ledger is not self
                    or not _success_proof(receipt_ctx,token,after,recheck=recheck)):
                raise RuntimeError("缺少本笔实际送达及同一成功回执，保留待核")
        coffee=(token,claim_before,after) if token.name in COFFEE and action=="settled" else None
        state=vars(receipt_ctx) if receipt_ctx is not None else {}
        run=state.get("run_record")
        pending=run.pending if run is not None else None
        if receipt_ctx is not None and (state.get("ledger") is not self
                or pending is not None and (type(pending) is not set or token.stamp not in pending)):
            raise RuntimeError("本次运行记录与原票不符，未结束收据")
        closed=None
        if token.name in CHARGES:
            # 记录实际结清前的送达状态。失败票由营业零道具路径直接关闭，另须核到退回列表的原票。
            if (token.name in COFFEE and action=="failed"
                    or state.get("ledger") is self and state.get("_payment") is token
                    and state.get("_sent") is True and state.get("_reward_quote") is None
                    and token.stamp in (getattr(state.get("run_record"),"pending",None) or ())):
                closed=(token,action)
            if receipt_ctx is not None and token.owner and (not closed or not run or not state.get("claim_attempted")
                    or token.owner!=getattr(state.get("energy_session"),"key",None)):
                raise RuntimeError("本次收费未核实原号、登记与送达，保留待核")
        payment=state.get("_payment") is token
        group=token.group

        def close():
            # 执行器独占原票。这里不再读图、核号、等待、查焦点或通知界面。
            del self._active[group]
            if token.name in CHARGES:
                self._closed_charge=closed
            if coffee is not None:
                self._coffee_receipt=coffee
                if state.get("coffee_ticket") is token:
                    state["coffee_ticket"]=None
            if pending is not None:
                pending.discard(token.stamp)
            if payment:
                state["_reward_success"]=state["_reward_delivery"]=state["_payment"]=None
                state["_sent"]=True
                if state.get("cost_token") is token:
                    state["cost_token"]=None

        return close


def coffee_settled(ctx,ticket):
    """核对本轮最近一次已完成付款的原票，供营业返回列表后检查。不读取历史余额或计时。"""
    state=vars(ctx)
    ledger=state.get("ledger")
    receipt=getattr(ledger,"_coffee_receipt",None)
    return bool(receipt and receipt[0] is ticket and ticket.name in COFFEE
                and ticket.owner==ledger.owner==getattr(state.get("energy_session"),"key",None)
                and state.get("_coffee_delivered") is ticket and state.get("_sent") is True
                and state.get("_payment") is None and ticket.group not in ledger._active
                and ticket.stamp not in (getattr(state.get("run_record"),"pending",None) or ())
                and receipt[1]-receipt[2]==ticket.cost)


def _delivery_uncertain(ctx):
    """看护置空发送标志后或左键已交系统却没有回报时，次数未增也不能作未发。"""
    state=vars(ctx)
    return state.get("_sent",False) is None or clicks.delivery_unknown(ctx)


def require_settled(ctx):
    """重新进页或交接任务前，同时检查未发送报价、已登记操作和未结清的资源凭据。"""
    state=vars(ctx)
    ledger=state.get("ledger")
    run=state.get("run_record")
    session=state.get("energy_session")
    # 已送达的历史标志会保留到整轮结束，须由本轮账本和运行记录同时证明已经结清。
    sent=state.get("_sent") or state.get("claim_attempted")
    if (_delivery_uncertain(ctx) or clicks.pending_store(ctx)
            or (sent and (getattr(run,"pending",None) is None or ledger is None))
            or (ledger is not None and ledger.pending())
            or getattr(run,"pending",None)
            or getattr(session,"_pending_ticket",None) is not None
            or any(state.get(key) is not None for key in
                   ("_payment","cost_token","_reward_quote","coffee_ticket","_monthly","_reward_success",
                    "_reward_delivery","_reward_result","_again","_dungeon_entry"))):
        incidents.signal(ctx,"receipt",pending=True)
        raise RuntimeError("本轮操作仍待核对，保留当前页面，未重新发起")


def check_day(ctx,token=None):
    """本轮授权和消费都要属于同一游戏日，旧日的动作不能记入新日。"""
    from modules.management.resources import energy_clock
    now=energy_clock.day(int(time.time()))
    original=getattr(ctx.stop,"_maid49_day",None)
    if (original is not None and original!=now or token is not None and token.name in CHARGES
            and energy_clock.day(token.stamp//1_000_000_000)!=now):
        incidents.signal(ctx,"receipt")
        raise RuntimeError("已跨游戏日，未向新日重复提交")


class QuoteMoved(RuntimeError):
    """核号时只发生原窗平移，尚未产生本笔报价。须由原业务重新定位和核价，不能直接重发。"""


def _withdrawn_click(ctx,click):
    """只解释同一报价预算中刚撤回的未发点击。不能当作成功、补点许可或新收费凭据。"""
    state=vars(ctx)
    evidence=state.get("_unissued_energy_click")
    if not evidence or not clicks.unsent(ctx,click):
        return False
    scope,ticket,action,attempt=evidence
    registered=state.get("_registered_charge")
    # 这里只在副本已撤回原限额并清空临时报价、恢复上一笔发送状态之后才可成立。
    return bool(click is action and click.restricted and ticket.owner==scope.owner==ctx.energy_session.key
                and scope.task==ctx.task_id and scope.phase==ctx.phase and scope.sent==ctx.delivered
                and scope.session is ctx.energy_session and scope.ledger is ctx.ledger and scope.owner==ctx.ledger.owner
                and scope.run is state.get("run_record") and scope.watch is state.get("_watch")
                and scope.budget is state.get("_read_budget") and attempt<scope.budget[0]
                and scope.sent_state is True and state.get("_sent") is True
                and scope.previous and scope.previous is ctx.ledger._closed_charge
                and registered and registered[0] is scope.previous[0] and registered[0] is not ticket
                # _stable_offer 会留下刚重读的报价页。它不授予输入，不能拿它否定已经完成的撤票。
                and state.get("_quote_epoch") is None
                and scope.watch.proof is None and scope.watch.confirmed is None and scope.watch.target is None)


def _vacant_quote(ctx):
    """只判断是否尚未签发下一笔。上笔结果页、在途动作和今日计划的预留票均不得带入。"""
    s=vars(ctx)
    click=s.get("_last_click")
    return (not ctx.ledger.pending() and not getattr(s.get("run_record"),"pending",None)
            and ctx.energy_session._pending_ticket is None
            and (click is None or not click.uncertain and not click.requested and click.finished
                 or _withdrawn_click(ctx,click))
            and getattr(s.get("_daily_coffee"),"ticket",None) is None
            and all(s.get(k) is None for k in (
                "_payment","_reward_quote","_quote_scope","cost_token","_reward_success","_reward_delivery",
                "_reward_result","_again","_dungeon_entry","_replay_stage","_monthly","_case_request",
                "_daily_stock","_repeat_refill","_refill_review","reward_option",
                "coffee_ticket","_coffee_listing","_coffee_opened",
                "_coffee_prepared","_coffee_intent","_coffee_claim_point","_coffee_refresh","_peak_adjust",
                "_coffee_payment_deadline","_failed_coffee_ticket","_failed_coffee_balance")))


@dataclass(frozen=True)
class _QuoteScope:
    """绑定原任务及发送状态。上一张已结清原票仅作身份比对，不继承费用、图像或提交许可。"""
    game:object
    epoch:int
    task:str
    phase:str
    sent:int
    session:object
    ledger:object
    owner:str
    run:object
    watch:object
    entry:object
    opened:object
    order:object
    budget:object
    sent_state:bool|None
    previous:object
    prior_click:object=None

    @classmethod
    def capture(cls,ctx):
        state=vars(ctx)
        return cls(ctx.game,ctx.focus_epoch,ctx.task_id,ctx.phase,ctx.delivered,
                   ctx.energy_session,ctx.ledger,ctx.energy_session.key,state.get("run_record"),
                   state.get("_watch"),state.get("case_entry"),state.get("_case_opened"),
                   state.get("case_order"),state.get("_read_budget"),state.get("_sent",False),
                   ctx.ledger._closed_charge if state.get("_sent") is True and _vacant_quote(ctx) else None,
                   state.get("_last_click"))

    def _previous_sent(self,ctx,name):
        """仅解释上一笔保留的 True。当前必须处于全新报价入口，不能用于刷新已有票或提交。"""
        s=vars(ctx)
        registered=s.get("_registered_charge")
        if (not self.previous or self.previous is not self.ledger._closed_charge or not registered
                or self.phase!=ctx.phase or not _vacant_quote(ctx)
                or self.budget is None or s.get("_read_budget") is not self.budget):
            return False
        # 业务在补读前后只核原入口；begin 另传本次票种，禁止拿旧票解释其他费用或同笔再提交。
        if self.phase=="coffee_start" and self.task in (*COFFEE,"daily_plan"):
            expected=("coffee","fast") if self.task=="daily_plan" else (self.task,)
        elif self.phase=="refill_confirm" and self.task in ("repeat","daily_plan"):
            expected=("refill",)
        elif self.phase=="reward_claim" and self.task in ("repeat","daily_plan") and s.get("_reward_opened") is True:
            expected=("repeat",)
        else:
            return False
        if name is not None and name not in expected:
            return False
        token,action=self.previous
        original,origin=registered
        if (original is not token or token.owner!=self.owner or origin.owner!=self.owner
                or origin.task!=self.task or origin.session is not self.session or origin.ledger is not self.ledger
                or origin.run is not self.run or origin.watch is not self.watch or self.watch.ctx is not ctx
                or origin.sent>=self.sent or not ctx.same_read_scope(origin.game,origin.epoch)):
            return False
        if token.name in COFFEE:
            opened=s.get("_coffee_scope")
            if (not opened or opened[0] is not token or opened[3]!=self.task or opened[4] is not self.session
                    or opened[5] is not self.ledger or opened[6] is not self.run or opened[7]>self.sent
                    or not ctx.same_read_scope(opened[1],opened[2])):
                return False
            if action=="failed":
                # failed 只关闭开局占位。退出原失败页、核到列表之后才有这张同一原票。
                return (s.get("_coffee_failed_closed") is token and self.ledger._coffee_receipt is None
                        and all(s.get(k) is None for k in ("_coffee_delivered","_coffee_before","_coffee_result")))
            receipt=self.ledger._coffee_receipt
            return bool(action=="settled" and receipt and receipt[0] is token
                        and s.get("_coffee_delivered") is token and s.get("_coffee_failed_closed") is None)
        return (token.name in PAID and action in ("received","settled")
                or token.name=="refill" and action=="settled")

    def unissued(self,ctx,token=None,*,name=None):
        """只允许原执行器纯平移。已登记但未送达、系统送达不明、其他待核一律不可恢复。"""
        s=vars(ctx)
        if (_delivery_uncertain(ctx) or not self.owner or ctx.task_id!=self.task or self.sent!=ctx.delivered
                or ctx.energy_session is not self.session or ctx.ledger is not self.ledger
                or self.run is None or self.run is not s.get("run_record") or self.run.pending
                or self.ledger.pending() or self.session._pending_ticket is not None
                or self.owner!=self.session.key or self.owner!=self.ledger.owner
                or not ctx.paid or not self.watch or self.watch is not s.get("_watch") or self.watch.ctx is not ctx
                or self.watch.held.active or ctx._committing or ctx.stop.is_set()
                or not ctx.same_read_scope(self.game,self.epoch)
                or s.get("_reward_quote") is not token or s.get("_payment") is not token
                or s.get("_reward_delivery") or s.get("_reward_success")):
            return False
        sent=s.get("_sent",False)
        if token is None and sent is not self.sent_state:
            return False
        if sent is not False:
            return sent is True and token is None and self._previous_sent(ctx,name)
        if token is not None and token.owner!=self.owner:
            return False
        # withdraw_quote 在丢弃旧落点后、撤销额度前仍持有原票。仅留本笔确实未交系统的动作对象，
        # 后续还需 _vacant_quote 核实业务已全部撤票，不能从一次 unissued 查询直接恢复原请求。
        click=s.get("_last_click")
        if (self.previous and self.sent_state is True and token is not None and s.get("_quote_scope") is self
                and self.task in ("repeat","daily_plan") and self.phase==ctx.phase
                and (self.phase,token.name) in (("reward_claim","repeat"),("refill_confirm","refill"))
                and type(self.budget) is list and self.budget and self.budget is s.get("_read_budget")
                and click is not self.prior_click and clicks.unsent(ctx,click)
                and click.game is self.game and click.epoch==self.epoch and self.watch.unreserved_payment()
                and self.watch.proof is None and self.watch.confirmed is None and self.watch.target is None):
            ctx._unissued_energy_click=(self,token,click,self.budget[0])
        return True

    def case(self,ctx,token=None):
        s=vars(ctx)
        return bool(self.task=="case_run" and self.phase==ctx.phase=="case_claim"
                    and self.budget is not None and s.get("_read_budget") is self.budget
                    and self.entry and s.get("case_entry") is self.entry and self.opened
                    and s.get("_case_opened") is self.opened and s.get("case_order") is self.order
                    and self.unissued(ctx,token) and not ctx.claim_attempted and not s.get("cost_token")
                    and self.session.case_ready(ctx))


def _charge_task(ctx,name):
    """只对照本次入口。关卡、份额、档位和单价仍由原业务在临按前核实。"""
    task=ctx.task_id
    if name in VINE_COSTS:
        return task in ("vine","vine_reward")
    if name in ("repeat","refill"):
        return task in ("repeat","daily_plan")
    return task==name or task=="daily_plan" and name in ("coffee","fast")


def begin(ctx,name,before=None,*,amount=None,level=None):
    """按当前账号、报价和额度准备一次操作，在实际发送前登记防重状态。"""
    ledger=vars(ctx).get("ledger")
    if ledger is not None:
        check_day(ctx)
    if name in CHARGES:
        session=vars(ctx).get("energy_session")
        watch=vars(ctx).get("_watch")
        run=vars(ctx).get("run_record")
        if (ledger is None or session is None or not session.payment or not _charge_task(ctx,name)
                or ctx.paid is not True or not watch or watch.ctx is not ctx or run is None
                or _delivery_uncertain(ctx) or ledger.pending() or run.pending or session._pending_ticket is not None):
            incidents.signal(ctx,"receipt",pending=bool(_delivery_uncertain(ctx) or ledger and ledger.pending()))
            raise RuntimeError("缺少本轮授权、看护或原单尚未核实，未签发消费报价")
        scope=_QuoteScope.capture(ctx)
        epoch=scope.epoch
        quote_frame=ctx._frame
        owner=session.verify_account(ctx)
        try:
            ledger.bind(owner)
        except (RuntimeError,ValueError) as error:
            incidents.signal(ctx,"receipt",error=error)
            raise
        if ctx.game is not scope.game or ctx.focus_epoch!=epoch or ctx.focus_pending.is_set():
            # 周本 claim 会因旧帧作废而进入原限时双帧循环。红藤 _claim 则撤销未发报价后重新核价。
            weekly=name=="case_run" and scope.case(ctx)
            vine=(name in VINE_COSTS and scope.phase==ctx.phase=="vine_quote" and not ctx.claim_attempted
                  and scope.task in ("vine","vine_reward") and scope.unissued(ctx))
            if owner!=scope.owner or not (weekly or vine):
                if (name!="case_run" and owner==scope.owner and ctx.phase==scope.phase
                        and scope.unissued(ctx,name=name) and not vars(ctx).get("cost_token")):
                    # 选份、药品库存及营业开局均有各自的取证过程。这里不代替原业务重新授权。
                    incidents.signal(ctx,"motion",frame=quote_frame,sent_count=0)
                    raise QuoteMoved("核号期间同窗平移，旧报价已作废，未登记或发送")
                incidents.signal(ctx,"blocked",frame=quote_frame,pending=bool(ledger.pending()))
                raise RuntimeError("核号期间窗口或本次收费依据变化，未确认报价")
            incidents.signal(ctx,"motion",frame=quote_frame,expected="领取",sent_count=0)
            # 只留下对比用的临时票。未再次核清原号和完整报价之前，commit_reward 必须拒绝。
            epoch=None
        try:
            ledger.require_clear((name,))
        except (RuntimeError,OSError) as error:
            incidents.signal(ctx,"receipt",error=error)
            raise
        if name in TRAVEL:
            # 报价只占内存。咖啡不用历史行程，竞秘的时间与归属保护在生成原票后另行复核。
            if ctx.task_id=="daily_plan" and (name not in COFFEE or vars(ctx).get("_watch") is None or not ctx.paid):
                incidents.signal(ctx,"receipt")
                raise RuntimeError("日常营业需要本次已确认的行程安排和急停保护")
        ctx.check()
    if ledger is None:
        return None
    # 实机领取先做内存报价。鼠标移动、按钮悬停以及最后的落点核实都不会留下假消费。
    # 红藤同样只在看护临按通过后登记。允许业务撤销未发报价，绝不回收已经登记的原票。
    if name in VINE_COSTS and (ctx.task_id not in ("vine","vine_reward") or ctx.phase!="vine_quote"
            or ctx.claim_attempted or not ctx.paid or vars(ctx).get("_watch") is None
            or vars(ctx).get("_sent") or ledger.pending() or getattr(vars(ctx).get("run_record"),"pending",None)):
        incidents.signal(ctx,"receipt",frame=ctx._frame,pending=True)
        raise RuntimeError("竞秘领取缺少本轮独立报价条件，未提交")
    if name in CHARGES:
        if (vars(ctx).get("_payment") is not None or vars(ctx).get("_reward_quote") is not None
                or ctx.energy_session is not session or ctx.ledger is not ledger or ctx.run_record is not run
                or vars(ctx).get("_watch") is not watch or watch.ctx is not ctx or ctx.paid is not True
                or ctx.task_id!=scope.task or ctx.phase!=scope.phase or ctx.delivered!=scope.sent
                or session.key!=owner or ledger.owner!=owner or run.pending or ledger.pending()
                or _delivery_uncertain(ctx)):
            incidents.signal(ctx,"receipt")
            raise RuntimeError("本次领取已有报价或核号期间任务已变化，未重复提交")
        try:
            token=Ticket(name,time.time_ns(),before,ledger.owner,amount,level)
        except (RuntimeError,ValueError) as error:
            incidents.signal(ctx,"receipt",error=error)
            raise
        _daily_cost(ctx,token)
        if name in VINE_COSTS:
            from modules.management.energy import travel_clock
            travel_clock.check_quote(ctx,token)
        if name in COFFEE and ctx.task_id=="daily_plan":
            from modules.coffee import daily_coffee
            daily_coffee.check(ctx,token)
        ctx._reward_quote=ctx._payment=token
        ctx._quote_scope=scope
        ctx._quote_epoch=epoch
        ctx._sent=False
        return token
    try:
        token=ledger.begin(name,before,amount=amount,level=level)
    except (RuntimeError,ValueError) as error:
        incidents.signal(ctx,"receipt",error=error)
        raise
    _register(ctx,token)
    return token


def check_quote_owner(ctx,token):
    """只复核原任务的未登记报价。身份和业务报价须来自当前代次，不能把旧点移到新窗口。"""
    scope=vars(ctx).get("_quote_scope")
    if (not isinstance(token,Ticket) or not isinstance(scope,_QuoteScope) or not scope.unissued(ctx,token)):
        incidents.signal(ctx,"receipt",pending=True)
        raise RuntimeError("该笔消费可能已经发出，未重复提交")
    epoch=ctx.focus_epoch
    if token.name in VINE_COSTS:
        # 鼠标或前台打断时交回胜局原步骤。只有红藤确认未发、无在途票时才可重读原号与报价。
        from modules.control import screen_guard
        raise screen_guard.NavChanged("竞秘报价被打断，未沿用旧的领取位置")
    if epoch==vars(ctx).get("_quote_epoch"):
        return
    from modules.control import screen_guard
    if token.name!="case_run":
        # 其他业务由原调用方重建选中项、库存或开局证据，不能由核号函数续签过期报价。
        raise screen_guard.NavChanged("原费用动作尚未登记，需在当前业务重新核对")
    if not scope.case(ctx,token):
        incidents.signal(ctx,"receipt",frame=ctx._frame,pending=True)
        raise RuntimeError("周本任务或未发意图已改变，未续用报价")
    ctx._quote_epoch=None
    if vars(ctx).get("_case_request") is not None:
        # _request 捕获后撤销原落点，回到同一 32 秒时限和五次补读额度，不在看护内核号。
        raise screen_guard.NavChanged("周本临按期间发生平移，撤回原位置")
    from modules.weekly import case_review
    frame=ctx._frame
    if (frame is None or ctx.frame_epoch!=epoch or not ctx.same_window_after_shift(scope.game,scope.epoch)
            or not case_review._uncommitted(ctx,scope.entry,token)):
        incidents.signal(ctx,"receipt",frame=frame,pending=True)
        raise RuntimeError("缺少本场周本新位置的完整未发凭据")
    owner=ctx.energy_session.verify_account(ctx)
    ctx.check()
    if owner!=token.owner or not scope.case(ctx,token):
        incidents.signal(ctx,"uid",frame=ctx._frame)
        raise RuntimeError("未核实原窗口和本次周本账号，未确认费用")
    if ctx.focus_epoch!=epoch or frame is not ctx._frame or ctx.frame_epoch!=epoch:
        # 此处只能由 claim 的双帧循环调用。调用方看见原帧已作废，消耗剩余轮次再取完整报价。
        incidents.signal(ctx,"motion",frame=frame,expected="领取",sent_count=0)
        return
    if case_review.balance(frame,strict=True)!=token.before:
        incidents.signal(ctx,"receipt",frame=frame,expected="领取",sent_count=0)
        raise RuntimeError("本场周本当前报价或余额已变化，未重新提交")
    ctx.check()
    check_day(ctx,token)
    if not scope.case(ctx,token):
        raise RuntimeError("核价期间本场原票或窗口已失效，未续用报价")
    if frame is ctx._frame and ctx.frame_epoch==ctx.focus_epoch==epoch:
        ctx._quote_epoch=epoch


def _daily_cost(ctx,token):
    """保留跳过行的精力。报价和登记时都用本次游戏实读与实际分配复核。"""
    if (ctx.task_id=="daily_plan" and token.name=="repeat"
            and not ctx.energy_session.permits_daily_reward(ctx,token)):
        incidents.signal(ctx,"receipt",frame=ctx._frame,pending=False,action="领取")
        raise RuntimeError("本行实读精力不足以兼顾保留量，或份数已超过原分配，未领取")


def commit_reward(ctx):
    """在落点和焦点核对通过后、左键真正按下前登记本笔费用。没有本轮报价时不能创建收据。"""
    state=vars(ctx)
    token=state.get("_reward_quote")
    scope=state.get("_quote_scope")
    if (not isinstance(token,Ticket) or not isinstance(scope,_QuoteScope) or not _charge_task(ctx,token.name)
            or scope.task!=ctx.task_id or scope.sent!=ctx.delivered or scope.owner!=token.owner
            or scope.session is not ctx.energy_session or scope.ledger is not ctx.ledger
            or scope.run is None or scope.run is not state.get("run_record") or scope.run.pending
            or not scope.watch or scope.watch is not state.get("_watch") or scope.watch.ctx is not ctx
            or ctx.ledger.pending() or not scope.session.payment or scope.session._pending_ticket is not None
            or token.owner!=scope.session.key or _delivery_uncertain(ctx)
            or not (token.name in PAID and ctx.phase=="reward_claim"
            or token.name=="case_run" and ctx.phase=="case_claim" and ctx.task_id=="case_run"
            or token.name=="refill" and ctx.phase=="refill_confirm"
            or token.name in VINE_COSTS and ctx.phase=="vine_balance" and ctx.task_id in ("vine","vine_reward")
            and not ctx.claim_attempted
            or token.name in COFFEE and ctx.phase=="coffee_start" and ctx.task_id in (token.name,"daily_plan")
            and token is vars(ctx).get("coffee_ticket"))
            or token is not vars(ctx).get("_payment") or vars(ctx).get("_sent") is not False
            or not token.owner or token.owner!=ctx.ledger.owner or ctx.paid is not True):
        incidents.signal(ctx,"receipt")
        raise RuntimeError("费用确认和本轮报价不匹配，未领取")
    ctx.check()
    # 这里只检查刚核实的前台代次，不持松键锁做识别或等待。
    check_day(ctx,token)
    if (state.get("_quote_epoch")!=ctx.focus_epoch or ctx.focus_pending.is_set()
            or not ctx.same_window_after_shift(scope.game,scope.epoch)):
        raise RuntimeError("报价后前台发生变化，未确认费用")
    _daily_cost(ctx,token)
    if token.name in COFFEE and ctx.task_id=="daily_plan":
        # 只有签发时冻结的账号、游戏日、关卡和额度可以在按下前占位。任一写入失败均不点击。
        from modules.coffee import daily_coffee
        daily_coffee.check(ctx,token,commit=True)
    try:
        ctx.ledger.record(token)
    except (RuntimeError,ValueError) as error:
        incidents.signal(ctx,"receipt",error=error)
        raise
    # 与同一执行器的最近登记绑定。record 已清除旧结清标记，不会串起历次报价。
    vars(ctx).pop("_unissued_energy_click",None)
    ctx._registered_charge=(token,_QuoteScope.capture(ctx))
    ctx._reward_quote=None
    ctx._quote_scope=None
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
        ctx.check()


def same_delivery(ctx,token):
    """核对领取按下时的凭据、游戏窗口和连续前台区间，返回能否沿用该次账号核验。"""
    marker=vars(ctx).get("_reward_delivery")
    if (not marker or marker[0] is not token or not isinstance(token,Ticket)
            or token is not vars(ctx).get("_payment") or vars(ctx).get("_sent") is not True
            or not token.owner or token.owner!=getattr(vars(ctx).get("energy_session"),"key",None)
            or token.owner!=getattr(vars(ctx).get("ledger"),"owner",None) or ctx.focus_pending.is_set()):
        return False
    return (marker[1] is ctx.game and marker[2]==ctx.focus_epoch
            or ctx.same_window_after_shift(marker[1],marker[2]))


def _pending_frame(ctx,token):
    """送达至记待核之间发生同窗平移时只恢复观察，不凭新帧核销或重发任何输入。"""
    from modules.recovery import retrying
    source=ctx._frame
    ctx.check()
    marker=vars(ctx).get("_reward_delivery")
    if (marker and marker[0] is token and ctx.same_read_scope(marker[1],marker[2])
            and not ctx.same_window_after_shift(marker[1],marker[2])):
        incidents.signal(ctx,"read",frame=source,pending=True,action="领取",sent_count=1)
        return retrying.require_view(ctx,lambda frame:same_delivery(ctx,token) and _payment_current(ctx,token,frame),
                                     "本次领取送达后原窗")
    return ctx._frame


def _success_proof(ctx,token,after,*,recheck=None):
    """只接受本轮已送达的原票。单领与连刷绑定成功页，周本绑定同档离场后实读。"""
    state=vars(ctx)
    if (not same_delivery(ctx,token) or not ctx.paid or state.get("_reward_success") is not token
            or state.get("claim_attempted") is not True or token.stamp not in (getattr(state.get("run_record"),"pending",None) or ())
            or state.get("_reward_quote") is not None or ctx.stop.is_set()
            or not any(t is token for t in ctx.ledger.pending())):
        return False
    if token.name=="case_run":
        from modules.weekly import case_review
        return (case_review.verified_return(ctx,token) and type(after) is int
                and getattr(state.get("_case_recheck"),"energy",None)==after)
    result=state.get("_reward_result")
    # 移窗后只有原 finish_claim 可以同步替换缓存。写事务及关票须仍是同步返回的同一个对象。
    if recheck is not None and result is not recheck:
        return False
    if (ctx.phase!="reward_claim" or not result or result[0] is not ctx._frame
            or ctx._frame is None or ctx.frame_epoch!=ctx.focus_epoch):
        return False
    if token.name=="repeat":
        if ctx.task_id not in ("repeat","daily_plan") or state.get("cost_token") is not token:
            return False
    elif token.name!="single" or ctx.task_id!="single" or state.get("cost_token") is not None:
        return False
    if after is not None and (type(after) is not int or token.before-after!=token.cost):
        return False
    act=state.get("_last_click")
    if (not act or act.phase!="reward_claim" or act.task!=ctx.task_id or not act.sent_at
            or not act.attempted or not act.finished or act.uncertain or act.requested or act.retries
            or act.before+1!=ctx.delivered or not ctx.same_window_after_shift(act.game,act.epoch)):
        return False
    # _reward_success 由副本双帧确认标题及退出按钮后签发，不在数据库事务内调用文字模型。
    page=result[1]
    return bool(page and page.has("历练成功") and page.has("退出历练")
                and not page.blocking_notice() and not page.has("领取奖励","放弃奖励"))


def coffee_delivery(ctx,token):
    """只延续本局已发领取，不延续旧报价和落点。平移后必须已有本代新帧及原点击的送达证据。"""
    state=vars(ctx)
    epoch=state.get("_coffee_epoch")
    if (not isinstance(token,Ticket) or token.name not in COFFEE or state.get("_coffee_delivered") is not token
            or state.get("_payment") is not token or state.get("coffee_ticket") is not token
            or state.get("_sent") is not True or ctx.focus_pending.is_set() or ctx.stop.is_set()
            or token.owner!=ctx.energy_session.key or token.owner!=ctx.ledger.owner):
        return False
    # 原代次同样核实实际送达，不能用开局时的 _sent 或仅在看护内预留的标记代替领取。
    act=state.get("_last_click")
    return bool(act and act.phase=="coffee_claim" and act.task==ctx.task_id and act.epoch==epoch
                and act.before+1==ctx.delivered and act.attempted and act.sent_at and not act.uncertain
                and not act.retries and not act.requested and any(item is token for item in ctx.ledger.pending())
                and token.stamp in (getattr(state.get("run_record"),"pending",None) or ())
                and ctx.same_window_after_shift(act.game,epoch))


def _check_coffee_payment(ctx,token,before,after,game,epoch):
    """只接受同一次已送达领取和到账页实读。保留原票的账号、模式、关号和价格。"""
    state=vars(ctx)
    ledger=state.get("ledger")
    if (ctx.game is not game or ctx.focus_epoch!=epoch or ctx.focus_pending.is_set()
            or ctx._frame is None or ctx.frame_epoch!=epoch
            or not coffee_delivery(ctx,token) or ctx.phase!="coffee_balance"
            or ctx.task_id not in (token.name,"daily_plan") or not ctx.paid
            or state.get("coffee_ticket") is not token or state.get("_payment") is not token
            or state.get("_coffee_delivered") is not token or state.get("_sent") is not True
            or state.get("_coffee_opened") is not None or state.get("_reward_quote") is not None
            or type(state.get("_coffee_before")) is not int or state["_coffee_before"]!=before
            or type(state.get("_coffee_result")) is not int or state["_coffee_result"]!=after
            or ledger is None or ledger.owner!=token.owner or not any(t is token for t in ledger.pending())
            or getattr(state.get("energy_session"),"key",None)!=token.owner):
        clicks.failed(ctx,"receipt",frame=state.get("_frame"),pending=True)
        raise RuntimeError("领取前余额、到账实读或本局送达凭据不符，保留待核，未再次领取")
    try:
        token.validate("settled",after,claim_before=before)
    except (RuntimeError,ValueError) as error:
        clicks.failed(ctx,"receipt",frame=state.get("_frame"),error=error,pending=True)
        raise


def _payment_current(ctx,token,frame):
    """只核本笔输入与最新画面的归属。无需抓图、等待、通知界面或写盘。"""
    state=vars(ctx)
    original=state.get("_registered_charge")
    if not isinstance(token,Ticket) or not original or original[0] is not token or not token.owner or not ctx.paid:
        return False
    origin=original[1]
    # 稳定剂可能须先关单件到账提示。原兑换与关闭连续且已核实，其他费用仍只认原送达。
    if token.name in (*PAID,"refill") or token.name in VINE_COSTS:
        if token.name=="refill":
            from modules.dungeon.repeat import refill
            act=refill.charge_click(ctx,token)
        else:
            act=state.get("_last_click")
        if (not act or act.game is not origin.game or act.epoch!=origin.epoch or act.phase!=origin.phase
                or act.task!=origin.task or act.before!=origin.sent or token.name!="refill" and ctx.delivered!=origin.sent+1
                or not act.attempted or not act.sent_at or act.uncertain or act.requested or act.retries):
            return False
    return (origin.run is state.get("run_record") and origin.session is ctx.energy_session
            and origin.ledger is ctx.ledger and origin.task==ctx.task_id and origin.watch is state.get("_watch")
            and origin.watch is not None and origin.watch.ctx is ctx and state.get("claim_attempted") is True
            and origin.owner==token.owner==ctx.ledger.owner==ctx.energy_session.key
            and origin.sent<ctx.delivered and ctx.same_window_after_shift(origin.game,origin.epoch)
            and frame is not None and frame is ctx._frame and ctx.frame_epoch==ctx.focus_epoch
            and not ctx.focus_pending.is_set() and not ctx.stop.is_set() and state.get("_payment") is token
            and state.get("_sent") is True and state.get("_reward_quote") is None
            and any(item is token for item in ctx.ledger.pending())
            and token.stamp in (getattr(origin.run,"pending",None) or ()))


def _check_vine_result(ctx,token,after):
    """胜局扣点与实际展示须同属原票。只有余额变化不能证明奖励内容。"""
    from modules.vine import vine_reward
    from modules.control.vision import vision
    frame=ctx._frame
    act=vars(ctx).get("_last_click")
    if (not _payment_current(ctx,token,frame) or ctx.phase!="vine_balance"
            or ctx.task_id not in ("vine","vine_reward") or not act or act.phase!="vine_balance"
            or act.task!=ctx.task_id or not act.sent_at or act.retries or act.uncertain
            or act.before+1!=ctx.delivered or not ctx.same_window_after_shift(act.game,act.epoch)):
        raise RuntimeError("竞秘送达记录或结算窗口不符，保留待核")
    page=vision.recognized(frame).safe()
    if (page.blocking_notice() or vine_reward.balance(frame)!=after
            or not vine_reward.exit_target(page,frame,token.cost)):
        raise RuntimeError("未同时核实竞秘原胜局、到账内容和实读扣款，保留待核")


class ResultMoved(RuntimeError):
    """周本原票已送、同窗平移、尚未进入结算事务。只允许原回读循环继续，不能重发。"""


def _reread_shifted_result(ctx,token,after,old):
    """核号期间只有原窗平移时重取两张到账图。只接受本笔先前已读到的实收值，无输入或写账权限。"""
    from modules.control.vision import vision
    from modules.recovery import retrying
    game,epoch,phase,sent,act,source=old
    state=vars(ctx)
    reward=token.name in PAID
    weekly=token.name=="case_run"
    cached=state.get("_reward_result")
    dungeon=state.get("last_dungeon")
    registered=state.get("_registered_charge")
    delivery=state.get("_reward_delivery")
    def bound():
        return (act is not None and act is state.get("_last_click") and act.attempted and act.sent_at
                and not act.uncertain and not act.requested and not act.retries and act.before+1==sent
                and ctx.phase==phase and ctx.delivered==sent and ctx.same_read_scope(game,epoch)
                and state.get("_sent") is True and state.get("_payment") is token
                and state.get("_reward_quote") is None and not ctx._committing and not ctx._watch.held.active
                and ctx.energy_session.key==token.owner==ctx.ledger.owner and not ctx.energy_session.book._observing
                and registered and registered[0] is token and state.get("_registered_charge") is registered
                and registered[1].run is ctx.run_record and registered[1].watch is ctx._watch
                and registered[1].session is ctx.energy_session and registered[1].ledger is ctx.ledger
                and registered[1].task==ctx.task_id and registered[1].owner==token.owner
                and ctx._watch.ctx is ctx and ctx._watch.armed.is_set()
                and ctx._watch.release_error is None and ctx.paid and ctx.claim_attempted
                and ctx.same_read_scope(registered[1].game,registered[1].epoch)
                and (not (reward or weekly) or act.finished and ctx.energy_session._pending_ticket is token
                     and state.get("_reward_success") is token and delivery and delivery[0] is token
                     and state.get("_reward_delivery") is delivery and ctx.same_read_scope(delivery[1],delivery[2]))
                and (not reward or cached and cached[0] is source and cached is state.get("_reward_result")
                     and phase==act.phase=="reward_claim" and dungeon==state.get("last_dungeon"))
                and ctx.run_record.pending=={token.stamp} and len(ctx.ledger.pending())==1
                and any(t is token for t in ctx.ledger.pending()))

    if (source is None or ctx.focus_epoch==epoch or ctx.game is game or not bound()
            or not (type(after) is int or reward and after is None)
            or not (reward or weekly or token.name in COFFEE or token.name in VINE_COSTS or token.name=="refill")):
        raise RuntimeError("原到账图失效且未证明纯平移，保留待核")
    check_day(ctx,token)
    if weekly:
        from modules.weekly import case_review
        if (act.phase!="case_exit" or act.task!=ctx.task_id or not ctx.same_read_scope(act.game,act.epoch)
                or registered[1].phase!="case_claim" or delivery[1] is not registered[1].game
                or delivery[2]!=registered[1].epoch or not case_review.verified_return(ctx,token)
                or ctx._case_recheck.energy!=after or not ctx.energy_session.case_ready(ctx)
                or ctx.case_entry is not registered[1].entry or state.get("case_order") is not registered[1].order):
            raise RuntimeError("周本原场、次数或本笔实收发生变化，保留待核")
        # 只有 verify_return 知道本场剩余的 42 秒时限和取证轮次，不能在账本层另起计时。
        error=ResultMoved("周本结算前原窗移动，尚未写账，请只复读本场选阶结果")
        incidents.signal(ctx,"motion",frame=source,error=error,pending=True,sent_count=1,expected="关卡列表")
        raise error
    if reward:
        from modules.dungeon.repeat import supplies
        # finish_claim 持有原票、原缓存和本笔剩余的公共补读轮次。只由它的判据更新成功页。
        budget=state.get("_read_budget")
        if budget is None:
            raise RuntimeError("缺少本次历练结算的补读额度，保留原票")
        for _ in range(retrying.MAX_RETRIES):
            fresh=supplies.refresh_result(ctx,token,after,old)
            cached=state.get("_reward_result")
            if not cached or cached[0] is not fresh or fresh is source:
                raise RuntimeError("本笔历练成功页未同步，保留待核")
            source=fresh
            game,epoch=ctx.game,ctx.frame_epoch
            old=(game,epoch,phase,sent,act,source)
            if (ctx.energy_session.verify_account(ctx)!=token.owner or not bound()
                    or state.get("_read_budget") is not budget):
                clicks.failed(ctx,"receipt",frame=fresh,pending=True)
                raise RuntimeError("成功页复核期间原票、额度或账号改变，保留待核")
            check_day(ctx,token)
            if ctx.focus_epoch!=epoch and ctx.game is not game:
                # 核号又遇纯平移时，refresh_result 仍从原预算扣次，不能重新申请五轮。
                continue
            if _payment_current(ctx,token,fresh) and _success_proof(ctx,token,after,recheck=cached):
                return fresh
            break
        raise RuntimeError("未核清本次历练回执与已发原票，保留待核")
    # 这是已送达后的只读动作。移动撤销的是旧帧，不能把它记成尚未发送。
    incidents.signal(ctx,"read",frame=source,expected="结算",pending=True,sent_count=1)
    ctx.log("核号时原窗口移动，重新核对本笔到账画面，不再发送")
    previous=None
    for fresh in retrying.pairs(ctx,deadline=ctx.end,pause=.20):
        if fresh is None:
            previous=None
            continue
        if not bound() or not _payment_current(ctx,token,fresh):
            clicks.failed(ctx,"receipt",frame=fresh,pending=True)
            raise RuntimeError("回读时原票、窗口或已发动作改变，保留待核")
        check_day(ctx,token)
        try:
            if token.name in COFFEE:
                from modules.coffee import coffee_series,coffee_targets
                actual=coffee_targets.balance(fresh)
                ok=(phase=="coffee_balance" and coffee_delivery(ctx,token) and state.get("_coffee_result")==after
                    and coffee_series.collected(fresh,peak=token.name=="peak"))
            elif token.name in VINE_COSTS:
                from modules.vine import vine_reward
                page=vision.recognized(fresh).safe()
                actual=vine_reward.balance(fresh)
                ok=(phase=="vine_balance" and not page.blocking_notice()
                    and vine_reward.exit_target(page,fresh,token.cost))
            else:
                from modules.dungeon.repeat import refill
                actual=refill.received_balance(fresh)
                ok=(phase=="refill_confirm" and refill.same_panel(ctx,token.before))
        except vision.TimedOverlay as error:
            clicks.failed(ctx,"receipt",frame=fresh,error=error,pending=True)
            previous=None
            continue
        except Exception as error:
            if not ctx.stop.is_set():
                clicks.failed(ctx,"receipt",frame=fresh,error=error,pending=True)
            raise
        if actual is not None and actual!=after:
            clicks.failed(ctx,"receipt",frame=fresh,pending=True,wallet_read=True,target_valid=False)
            raise RuntimeError("平移后实收读数与本笔结果冲突，保留待核")
        if not ok or actual is None:
            clicks.failed(ctx,"receipt",frame=fresh,pending=True,wallet_read=actual is not None,target_valid=bool(ok))
            previous=None
            continue
        ctx.check()
        if fresh is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
            incidents.signal(ctx,"read",frame=fresh,pending=True,sent_count=1)
            previous=None
            continue
        if previous is not None and previous is not fresh:
            current=ctx.energy_session.verify_account(ctx)
            if current!=token.owner or not bound():
                clicks.failed(ctx,"receipt",frame=fresh,pending=True)
                raise RuntimeError("重新取证后原票或账号不符，保留待核")
            if _payment_current(ctx,token,fresh):
                check_day(ctx,token)
                return fresh
            incidents.signal(ctx,"read",frame=fresh,pending=True,sent_count=1)
            previous=None
        else:
            previous=fresh
    raise RuntimeError("平移后未重新读清本笔实际到账，保留待核")


def finish(ctx,token,after=None,*,settle_plan=False):
    """成功回执和实读扣差分开核实。提交后先同步原票和运行记录，最后通知界面。"""
    if token is None and settle_plan is False:
        state=vars(ctx)
        # 只有不建账的免费单步没有原票。收费或已经登记的动作绝不能静默按完成返回。
        if (state.get("ledger") is None and not state.get("paid") and after is None
                and not getattr(state.get("run_record"),"pending",None) and state.get("_payment") is None
                and state.get("_reward_quote") is None and not _delivery_uncertain(ctx)):
            return
        incidents.signal(ctx,"receipt",frame=state.get("_frame"),pending=True)
        raise RuntimeError("本次结算缺少原票，未解除待核或重复提交")
    frame=vars(ctx).get("_frame")
    try:
        if (not isinstance(token,Ticket) or type(settle_plan) is not bool
                or settle_plan and (token.name!="repeat" or not token.owner)):
            raise RuntimeError("本次结算项目或原票不符")
        action="received" if after is None else "settled"
        if not token.owner:
            ctx.ledger.finish(token,action,after,receipt_ctx=ctx)
            return
        # 看护可能已撤销焦点代次，主线程尚未完成平移交接。只认原判定帧自己的代次。
        old=(ctx.game,ctx.frame_epoch,ctx.phase,ctx.delivered,vars(ctx).get("_last_click"),frame)
        ctx.check()
        check_day(ctx,token)
        renewed=False
        recheck=None
        if not _payment_current(ctx,token,frame):
            if frame is None or old[1]==ctx.focus_epoch:
                raise RuntimeError("原任务、账号或本笔送达未核实，保留待核")
            frame=_reread_shifted_result(ctx,token,after,old)
            if token.name in PAID:
                recheck=ctx._reward_result
            renewed=True
        session=ctx.energy_session
        if token.name in (*PAID,"case_run"):
            if ((token.name=="repeat")!=settle_plan or session._pending_ticket is not token
                    or not _success_proof(ctx,token,after,recheck=recheck)):
                raise RuntimeError("本次原票、送达或成功页未核实，保留待核")
            if token.name=="single":
                from modules.dungeon.repeat import offer
                # 单领同样拒绝残缺和明确冲突。不可把领前值减单价伪作领后实读。
                value,conflict,present=offer.result_balance(frame)
                if conflict or present and value is None or value!=after:
                    raise RuntimeError("单领成功页实读精力与回执不一致，保留待核")
            token.validate(action,after)
            # Session 在同一笔事务内复核原待核行、单价、份数和回执，提交后立即结清内存。
            return session.read(ctx,after,received=after is None,settled=after is not None,
                                units=1 if token.name=="case_run" else token.cost//30,
                                weekly=token.name=="case_run",recheck=recheck)
        if not renewed:
            # 有效原帧只核号一次。同窗移动后的成组取证已核实原号，不再另起第二轮。
            if session.verify_account(ctx)!=token.owner:
                raise RuntimeError("核号后原账号发生变化，保留待核")
            if not _payment_current(ctx,token,frame):
                frame=_reread_shifted_result(ctx,token,after,old)
                renewed=True
        if token.name=="refill":
            from modules.dungeon.repeat import refill
            act=refill.charge_click(ctx,token)
            if (ctx.task_id not in ("repeat","daily_plan") or not refill.same_panel(ctx,token.before)
                    or ctx.phase!="refill_confirm" or not act or act.phase!=ctx.phase or act.task!=ctx.task_id
                    or not act.attempted or not act.sent_at or not act.finished or act.uncertain or act.retries
                    or not ctx.same_window_after_shift(act.game,act.epoch)):
                raise RuntimeError("未核实稳定剂原面板和本瓶回执，保留待核")
            token.validate(action,after)
            return session.read(ctx,after,refill_ticket=token,recheck=frame if renewed else None)
        from modules.management.energy import travel_clock
        before=vars(ctx).get("_coffee_before") if token.name in COFFEE else None

        def verify_travel():
            if token.name in COFFEE:
                _check_coffee_payment(ctx,token,before,after,ctx.game,ctx.focus_epoch)
            elif token.name in VINE_COSTS:
                _check_vine_result(ctx,token,after)
            else:
                raise RuntimeError("未知行程项目，未改动回执")
            ctx.check()
            check_day(ctx,token)

        verify_travel()
        # 末次核窗也可能刚好遇到拖动。与核号共用一次原票补证机会，写事务开始后不再取图。
        if not renewed and ctx.focus_epoch!=old[1] and frame is not ctx._frame:
            frame=_reread_shifted_result(ctx,token,after,old)
            verify_travel()
        if not _payment_current(ctx,token,frame) or session.book._observing:
            raise RuntimeError("行程原票或本次结算画面失效，保留待核")
        close=ctx.ledger._prepare_finish(token,action,after,claim_before=before,receipt_ctx=ctx)
        if token.name in COFFEE:
            travel_clock.invalidate_coffee(ctx,token)
        else:
            travel_clock.save(ctx,token.owner,after,ticket=token)
        close()
    except ResultMoved:
        # 已在事务外判定并留证，原周本读数循环只捕获这一种状态。
        raise
    except Exception as error:
        # 提交之后的停止、通知错误不得重新标记原票待核。
        ledger=vars(ctx).get("ledger")
        if (not ctx.stop.is_set() and isinstance(token,Ticket) and isinstance(ledger,Ledger)
                and any(item is token for item in ledger.pending())):
            clicks.failed(ctx,"receipt",frame=frame,error=error,pending=True)
        raise
    ctx._check_stop()
    travel_clock.publish(ctx,token.owner)
    ctx.check()
