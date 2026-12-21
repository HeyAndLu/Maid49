"""领取前持久化待核对状态。只存项目代码和必要的精力或行程数，不保存账号、界面原文或截图。"""
from dataclasses import dataclass
from datetime import datetime
import json
import re
from devtools import state_paths
import time


# 正式入口与人工核对都持有 desktop.exclusive，防止两个任务同时修改同一笔记录。
PATH=state_paths.ROOT/"领取核对.jsonl"
# 分账号核账沿用原有事件协议。扩展字段另存，避免旧版把新版记录误判为损坏。
ACCOUNT_PATH=state_paths.ROOT/"消费核对.jsonl"
# 老版本的免费项目白名单不含协助领取和重派，独立存储才能保留其原有读取能力。
ASSIST_PATH=state_paths.ROOT/"协助核对.jsonl"
# 登录遮挡会盖住编号。单独保存免费领取凭据，不借旧号登记，也不往旧版白名单里写新项目。
MONTHLY_PATH=state_paths.ROOT/"月卡核对.jsonl"
ASSISTS=frozenset(("estate_assist","estate_dispatch"))
COFFEE={"coffee":"日常营业","peak":"峰值营业","fast":"五杯速刷"}
# 保留旧的单字报价。两位数只放行本机核实的面额，不能从两位数读数直接推断可开局范围。
COFFEE_PRICES=(*range(1,10),15,20)
# 同步使用账号模块的匿名键。落盘只留 32 位十六进制尾部，避免序列化中文及 UID。
_OWNER=re.compile(r"自动·[A-F0-9]{32}")
# 只追加，不覆盖或删除旧证据。32 个本地匿名号每号两组资源，另留 16 个免费及历史入口。
MAX_PENDING=32*2+16
MAX_BYTES=4*1024**2
ROW_LIMIT=128
NAMES={**COFFEE,"repeat":"连续刷本","single":"单份奖励","daily":"城中漫游","footprints":"漫游足迹",
       "mail":"邮件附件","passbook":"侦探行令","stages":"阶段计划","estate":"地产普通收益",
       "estate_assist":"协助领取","estate_dispatch":"一键协助",
       "vine_reward_20":"竞秘四份奖励","vine_reward":"竞秘六份奖励","vine_reward_40":"竞秘八份奖励"}
PAID=("repeat","single")
# 旧版的六份记录仍用原项目名，三种规格共用一把待核对锁，不能换价格规避旧记录。
VINE_COSTS={"vine_reward_20":20,"vine_reward":30,"vine_reward_40":40}
VINE_TOPICS={n:key for key,n in VINE_COSTS.items()}
TRAVEL=frozenset((*VINE_COSTS,*COFFEE))
NAMES["refill"]="使用稳定剂"
NAMES["case_run"]="重案回顾单次领奖"
NAMES["monthly"]="当日月卡奖励"
# 稳定剂使精力增加，不计入周常消耗。它与领奖共用同一账号的待核锁，但文件独立，旧版不用识别新格式。
CHARGES=TRAVEL.union(PAID,("refill","case_run"))


def case_file():
    """周本一次 60 点，不复用普通双倍的文件，保留旧版对自身凭据的读取能力。"""
    return ACCOUNT_PATH.with_name("周本核对.jsonl")


def coffee_file():
    """返回两位数咖啡报价专用凭据文件。旧版只接受单字价格，不在原文件中混写新面额。"""
    return ACCOUNT_PATH.with_name("咖啡核对.jsonl")


def refill_file():
    """使用当前账户数据目录，旧版程序仍可读取自己的单份和双份记录。"""
    return ACCOUNT_PATH.with_name("稳定剂核对.jsonl")


def account_files():
    """旧包只认识每份 30 的格式。双份写在相同数据目录的独立文件，新包合并核对两份记录。"""
    return ACCOUNT_PATH,ACCOUNT_PATH.with_name("双份核对.jsonl")


def receipt_files():
    """逐项给出收据路径和字段数。八字段绑定匿名号，读账与匿名映射缺失检查必须共用这份清单。"""
    account,double=account_files()
    return ((PATH,5),(account,8),(ASSIST_PATH,5),(double,8),(refill_file(),8),(case_file(),8),
            (coffee_file(),8),(MONTHLY_PATH,5))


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
        # 地产普通收益限本次启动一次。两项免费协助若已发送却未看到回执，重启后也不能重放。
        if key=="estate":
            result.extend(("estate_assist","estate_dispatch"))
        if key in PAID or key in ("passbook","stages","vine_reward"):
            result.append(key)
    return tuple(dict.fromkeys(result))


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

    def conflicts(self,other):
        """两笔凭据同组且同号时互锁。旧凭据缺少归属，不能通过切账号解除。"""
        return self.group==other.group and (not self.owner or not other.owner or self.owner==other.owner)

    def describe(self):
        """将持久化记录转成显示文字，预计余额只帮助人工核对，不能直接作为到账证据。"""
        stamp=datetime.fromtimestamp(self.stamp/10**9).strftime("%m-%d %H:%M:%S")
        amount=f"  精力 {self.before}/240，预计 {self.before-self.cost}/240" if self.before is not None else ""
        if self.name in TRAVEL:
            amount=f"  空闲行程 {self.before}/300，消耗 {self.cost}，预计 {self.before-self.cost}/300"
        if self.name=="refill":
            amount=f"  一瓶，精力 {self.before}/240，预计恢复到 {self.before+self.amount}/240"
        # 与今日计划和周常页显示同一个短代号，不能把本机匿名指纹误称为实际账号尾号。
        from devtools.energy_clock import caption
        scope=("  本机代号 "+caption(self.owner)) if self.owner else ""
        level=f" 第 {self.level} 关" if self.level is not None else ""
        if self.name=="case_run":
            level=f" 第 {self.level} 阶 · 一次"
        return f"{stamp}  {NAMES[self.name]}{level}{amount}{scope}"

    def validate(self,action,after):
        """区分到账标志、精确余额与人工检查。错误的结束信号不能解锁下一次。"""
        if self.name=="refill":
            # 恢复一瓶期间六分钟回能可能恰好跨点，最多接受额外自然恢复一点。
            if (action=="settled" and type(after) is int and after<=240
                    and after-self.before in (self.amount,self.amount+1)):
                return
            if action in ("pending","checked") and after is None:
                return
            raise RuntimeError("未确认稳定剂恢复结果，禁止重复使用")
        exact=self.name in ("repeat","case_run") or self.name in TRAVEL
        if action=="settled" and exact and type(after) is int and self.before-after==self.cost:
            return
        if after is None and (action in ("pending","checked") or action=="received" and not exact):
            return
        raise RuntimeError("领取结果和上次记录不符，已保留待核对状态")


def combine(chunks):
    """按同一笔的发起时间合并分文件记录，逐文件保持原始顺序；旧收据与新双份均可先完成。"""
    if len(chunks)<2:
        return b"".join(chunks)
    # 每笔结束行沿用开始行的时间编号。归并只在文件之间穿插记录，不重排单个文件的原有行。
    from heapq import merge
    streams=(data.splitlines(keepends=True) for data in chunks)
    return b"".join(merge(*streams,key=lambda raw:json.loads(raw)[2]))


class File:
    """限量的本机追加文件。文件不存在且仅查询状态时不新建。"""
    persistent=True  # 新建付费记录必须有匿名归属，旧五字段记录只能读取或结清。

    def read(self):
        """先读原有记录，再读分账号文件。任一文件超限、截断或字段错位时整次读取失败。"""
        chunks=[]
        _,double=account_files()
        for path,width in receipt_files():
            state_paths.prepare(path,write=False)
            try:
                info=path.stat()
            except FileNotFoundError:
                continue
            # 权限异常、零字节占位或读取期间换文件，都不能视作“本次没有旧记录”。
            import os
            if not 0<info.st_size<=MAX_BYTES or info.st_nlink!=1:
                raise ValueError("本地核账文件为空或容量异常")
            with path.open("rb") as source:
                if not os.path.samestat(info,os.fstat(source.fileno())):
                    raise OSError("核对记录已变化")
                data=source.read(MAX_BYTES+1)
            if len(data)!=info.st_size or not data.endswith(b"\n"):
                raise ValueError("本地核账文件过长或末行不全")
            # 分文件检查尾行及格式，防止两份截断文件拼成看似有效的凭据。
            for line in data.splitlines():
                if not 0<len(line)<=ROW_LIMIT:
                    raise ValueError("核对记录格式不符")
                row=json.loads(line)
                if (type(row) is not list or len(row)!=width or (row[1] in ASSISTS)!=(path==ASSIST_PATH)):
                    raise ValueError("核对记录文件不符")
                if width==8 and (row[1]=="repeat" and row[6]==60)!=(path==double):
                    raise ValueError("双份核对记录文件不符")
                if (row[1]=="refill")!=(path==refill_file()):
                    raise ValueError("稳定剂核对记录文件不符")
                if (row[1]=="case_run")!=(path==case_file()):
                    raise ValueError("周本核对记录文件不符")
                if (row[1]=="monthly")!=(path==MONTHLY_PATH):
                    raise ValueError("月卡核对记录文件不符")
                # 仍按同一行程互锁组归并。异常面额、错放记录由文件检查和 Ticket 两层共同拦截。
                extended=width==8 and row[1] in COFFEE and type(row[6]) is int and row[6]>=10
                if extended!=(path==coffee_file()):
                    raise ValueError("咖啡核对记录文件不符")
            chunks.append(data)
        return combine(chunks)

    def append(self,record):
        """账户扩展记录与旧格式分文件，不改写任何旧行。两者都要求同步成功。"""
        row=json.loads(record)
        if len(row)==8:
            account,double=account_files()
            target=refill_file() if row[1]=="refill" else double if row[1]=="repeat" and row[6]==60 else account
            if row[1]=="case_run":
                target=case_file()
            if row[1] in COFFEE and row[6]>=10:
                target=coffee_file()
        else:
            target=MONTHLY_PATH if row[1]=="monthly" else ASSIST_PATH if row[1] in ASSISTS else PATH
        state_paths.append(target,record,MAX_BYTES)


class Ledger:
    """从有限的事件流还原尚未得到回执的点击。历史记录不含授权，新任务始终重新确认。"""

    def __init__(self,storage=None):
        """storage 可替换成内存实现以便离线验证。默认只在首次真正领取时创建文件。"""
        self.storage=File() if storage is None else storage
        self.owner=None

    def bind(self,key):
        """以两帧验证后的匿名账号限定本次账本。一次执行中不接受第二个身份。"""
        if type(key) is not str or not _OWNER.fullmatch(key) or self.owner not in (None,key):
            raise RuntimeError("本次消费账号未识别或已改变，已停止")
        self.owner=key

    def _state(self):
        """逐条校验记录的完整性与顺序。缺尾行、重复发起和无来源回执都不能当作已完成。"""
        try:
            data=self.storage.read()
            if len(data)>MAX_BYTES or data and not data.endswith(b"\n"):
                raise ValueError
            current={}
            for raw in data.splitlines():
                if not 0<len(raw)<=ROW_LIMIT:
                    raise ValueError
                row=json.loads(raw)
                if type(row) is not list or len(row) not in (5,8):
                    raise ValueError
                action,name,stamp,before,after,*extra=row
                if extra:
                    code,amount,level=extra
                    token=Ticket(name,stamp,before,"自动·"+code,amount,level)
                else:
                    token=Ticket(name,stamp,before)
                slot=(token.group,token.owner)
                token.validate(action,after)
                if action=="pending":
                    if slot in current or any(token.conflicts(old) for old in current.values()) or len(current)>=MAX_PENDING:
                        raise ValueError
                    current[slot]=token
                elif current.get(slot)==token:
                    del current[slot]
                else:
                    raise ValueError
            return tuple(current.values()),len(data)
        except (OSError,ValueError,TypeError,RecursionError,RuntimeError) as exc:
            raise RuntimeError("无法核对本地领取记录，已保留原文件，没有追加领取") from exc

    def pending(self):
        """只读返回有证据待确认的项目。"""
        return self._state()[0]

    def require_clear(self,names,*,preflight=False):
        """运行前只检查本任务涉及的领取范围。未结算的单份与连刷互相阻止。"""
        if not names:
            return
        if isinstance(self.storage,File) and CHARGES.intersection(names):
            state_paths.confirm_source()
        groups={_group(key) for key in names}
        for token in self.pending():
            if token.group not in groups:
                continue
            if token.owner and (preflight and self.owner is None or self.owner and self.owner!=token.owner):
                continue
            raise RuntimeError(f"上次操作待核对  {token.describe()}。请先核实，再到「安全与隐私」逐笔核对")

    def _save(self,token,action,after=None):
        """追加前重新读盘，防止打开确认框后其他任务改变状态。每行数据不足 128 字节。"""
        token.validate(action,after)
        existing,size=self._state()
        if action=="pending":
            if any(t.conflicts(token) for t in existing):
                raise RuntimeError("同类领取仍待核对，本次没有再次点击")
            if len(existing)>=MAX_PENDING or size+ROW_LIMIT*(len(existing)+2)>MAX_BYTES:
                raise RuntimeError("领取记录已接近容量上限，未开始新领取")
        elif token not in existing or token.owner is not None and self.owner!=token.owner:
            raise RuntimeError("待核对项目已变化，未更新记录")
        record=[action,token.name,token.stamp,token.before,after]
        if token.owner:
            record.extend((token.owner[3:],token.amount,token.level))
        raw=(json.dumps(record,separators=(",",":"))+"\n").encode("ascii")
        if len(raw)>ROW_LIMIT:
            raise RuntimeError("核对记录过长，已停止")
        try:
            self.storage.append(raw)
        except OSError as exc:
            raise RuntimeError("领取核对记录写入失败，已停止。请先核实游戏内的实际状态") from exc

    def begin(self,name,before=None,*,amount=None,level=None):
        """在点击前写一笔待核对记录，返回本次专用凭据。"""
        if name in CHARGES and self.owner is None and getattr(self.storage,"persistent",False) is True:
            raise RuntimeError("消费前必须绑定本次识别的账号")
        token=Ticket(name,time.time_ns(),before,self.owner if name in CHARGES else None,amount,level)
        return self.record(token)

    def record(self,token):
        """提交本轮已定价凭据。保留写入前的冲突检查及写入后的回读，失败时禁止按下。"""
        if token.name in CHARGES and (token.owner!=self.owner or
                not self.owner and getattr(self.storage,"persistent",False) is True):
            raise RuntimeError("待提交的费用不属于当前账号")
        self._save(token,"pending")
        if token not in self.pending():
            raise RuntimeError("核对记录未能回读，未点击")
        return token

    def finish(self,token,action,after=None):
        """仅处理指定凭据的结果。checked 表示人工核实，不能用于自动领取或预算结算。"""
        if not isinstance(token,Ticket) or action=="pending":
            raise RuntimeError("本次没有可核对的领取")
        self._save(token,action,after)
        if token in self.pending():
            raise RuntimeError("核对结果未能写入，请保留待核对状态")


def begin(ctx,name,before=None,*,amount=None,level=None):
    """消费前重读账号及额度并同步记录。免费项目的独立识别回放仍可不配置文件。"""
    ledger=vars(ctx).get("ledger")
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
            # 开局报价是可见的真实余额，单独记录行程。按下后由同一张收据锁住倒计时。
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
    # 落盘窗口内只检查已完成验号的前台代次，不持松键锁做识别或等待。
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
    """仅在账本落盘并回读成功后标记本次操作，不把悬停预览计为尝试。"""
    # 仅在账本回读成功后登记本轮未结项。跨进程的事实依据仍是账本，界面记录不能解除消费锁。
    run=vars(ctx).get("run_record")
    if run is not None:
        run.pending.add(token.stamp)
    if token.name in CHARGES:
        # 持久锁先于输入。重读能检出吞写、缺尾及非预期内容，发现异常即停止，绝不自动解锁。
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
            session=vars(ctx).get("energy_session")
            # 实机「历练成功」遮住编号。沿用同一前台任务下单时刚绑定的账号，只结清该笔已发出的领取。
            # 重开程序、缺回执、换账号或行程类消费仍需现场读号，不能凭历史记录继续。
            received=(token.name in PAID and same_delivery(ctx,token) and session is not None
                      and session.key==token.owner==ctx.ledger.owner
                      and vars(ctx).get("_reward_success") is token and vars(ctx).get("_payment") is token
                      and vars(ctx).get("_sent") is True and getattr(ctx,"phase",None)=="reward_claim")
            if token.name=="case_run":
                # 周本回执只能结清同次已送达的票据。不得借普通双倍推进计划或复用成功标志。
                received=bool(same_delivery(ctx,token) and session and session.key==token.owner==ctx.ledger.owner
                              and vars(ctx).get("_reward_success") is token and vars(ctx).get("_payment") is token
                              and vars(ctx).get("_sent") is True and ctx.phase=="case_claim" and ctx.task_id=="case_run")
                if not received or token not in ctx.ledger.pending():
                    raise RuntimeError("周本回执未与本次按下对应，保留待核对记录")
                token.validate("settled",after)
                from devtools import energy_clock
                energy_clock.observe(ctx,after,settled=True,weekly=True)
            if not received and (session is None or session.verify_account(ctx)!=token.owner):
                raise RuntimeError("账号与本次消费不一致，保留待核对记录")
            ctx.check()
        if settle_plan or token.name=="single" and token.owner:
            # 单领和连刷均依据成功页更新精力记录和周常。单领的账本仍记 received，不伪造领后读数。
            # 扣减只用于展示及剩余次数，不能用推算值为下一次领取定价。
            from devtools import energy_clock
            if not settle_plan and (vars(ctx).get("_reward_success") is not token
                    or token is not vars(ctx).get("_payment") or vars(ctx).get("_sent") is not True
                    or token not in ctx.ledger.pending() or token.owner!=ctx.ledger.owner):
                raise RuntimeError("单份成功回执与本轮领取不符，保留待核对记录")
            balance=after if settle_plan else token.before-token.cost
            energy_clock.observe(ctx,balance,settled=True,units=token.cost//30)
        if token.name=="refill" and ctx.task_id in ("repeat","daily_plan"):
            # 两种用药入口都在最后读号之后再核实本瓶，切窗不得用旧读数结清。
            from devtools import refill
            if (not refill.same_panel(ctx,token.before) or vars(ctx).get("_sent") is not True
                    or vars(ctx).get("_payment") is not token):
                raise RuntimeError("体力药的使用结果尚未核实，请先核对")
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
