"""日常计划与精力分配。纯计算，不访问账号、存储、窗口或键鼠。"""
from dataclasses import dataclass, replace
import json

from modules.management.energy import energy
from modules.dungeon import gear, material_cards, tiers
from modules.hotel.hotel_book_index import FIRST, POOLS
from modules.hotel.hotel_routes import LEVELS as HOTEL_LEVELS, KEEP_LEAD, LEADS


# 实机费用页单份 30 点，精力自然上限 240 点。0 阶表示由选阶页解析最高已解锁。
COST=30
MAX_RUNS=energy.MAX_ENERGY//COST
# 手法积累独立列在普通材料前。草稿按完整名称保存，界面按相同顺序映射选项。
HERO=material_cards.METHODS[0]
STAGES=(*material_cards.METHODS,*material_cards.NAMES,*gear.NAMES)
OPTIONS=(*("手法积累 · "+name for name in material_cards.METHODS),
         *material_cards.OPTIONS,*("行装整顿 · "+name for name in gear.NAMES))
# 旅馆启示只出现在今日计划中。保持普通本目录不变，防止旅馆条目误进历练选阶。
HOTEL_COST=60
HOTEL_TARGETS={f"{theme} - {title}":(theme,title) for theme,pool in POOLS.items() for title in pool}
PLAN_STAGES=(*STAGES,*HOTEL_TARGETS)
PLAN_OPTIONS=(*OPTIONS,*HOTEL_TARGETS)

# 玩家按单倍挑战次数安排，执行器与旧计划仍按原体力点数交接。
REMAINDER="用剩余"
# 下拉列表是快捷值，输入框接受其他正整数。MAX_RUNS 只表示一管体力能支付的普通次数。
CHALLENGE_CHOICES={cost:("1","2","3","4","5","6","7","8","10","12","20",REMAINDER)
                   for cost in (COST,HOTEL_COST)}


def challenge_energy(choice,cost):
    """把一次选择折算为体力。动态用剩余只在执行时按当时的余额分配。"""
    word=choice.strip() if isinstance(choice,str) else ""
    if word==REMAINDER:
        return None
    if not word.isdecimal() or not int(word):
        raise ValueError("请输入正整数挑战次数，或选择用剩余")
    return int(word)*cost


def challenge_estimate(choice,cost):
    """下拉框旁只做本地乘法，不读游戏或重排已确认的队列。"""
    try:
        amount=challenge_energy(choice,cost)
    except ValueError:
        return "请输入正整数"
    return "按剩余体力结算" if amount is None else f"预计消耗 {amount} 体力"



def hotel_levels(theme):
    """仅展示游戏中能选择启示的层级，实际是否开放仍看当前账号。"""
    return tuple(range(FIRST[theme],len(HOTEL_LEVELS[theme])+1))


# 侦探行令每周八项。前五条与游戏纪事页面核对，其余参考行令资料。末列只表示日常会顺带推进。
WEEKLY=(("登录游戏 4 天",1000,True),("领取房产证券 3 次",800,True),
        ("揭发战斗获胜 5 次",1000,False),("向任意角色送礼 5 次",1000,False),
        ("消耗 200 点空闲行程",1000,False),("采集 10 个采集物",800,False),
        ("消耗 720 点精力",800,True),("合成道具 5 次",800,False))


@dataclass(frozen=True)
class Row:
    """一个确切副本、选阶偏好和单份次数。只有末行允许用 None 表示用剩余额度。"""
    stage:str
    tier:int=0
    runs:int|None=1
    other_book:str=""

    def __post_init__(self):
        """只允许登记过的完整副本名和整数，套装提示、近似字或开关不能充当消费授权。"""
        if type(self.stage) is not str or self.stage not in PLAN_STAGES or type(self.other_book) is not str:
            raise ValueError("请选择具体的副本名称")
        if self.hotel:
            theme,main=self.hotel
            if type(self.tier) is not int or self.tier not in hotel_levels(theme):
                raise ValueError("该层不能选择启示，请选择可用层级")
            if self.other_book not in POOLS[theme] or self.other_book==main:
                raise ValueError("请再选一本同主题的不同启示")
        else:
            tiers.validate(self.tier)
            if self.other_book:
                raise ValueError("普通历练不需要选择启示")
        if self.runs is not None and (type(self.runs) is not int or self.runs<1):
            raise ValueError("请选择挑战次数，末行也可选用剩余")
        if self.hotel and self.runs is not None and self.runs%self.unit:
            raise ValueError("旅馆启示每次消耗 60 体力，请选择完整次数")

    @property
    def hotel(self):
        return HOTEL_TARGETS.get(self.stage)

    @property
    def unit(self):
        """只在执行器内沿用原来的 30 点记账单位，住宿激励每次至少需要两个单位。"""
        return HOTEL_COST//COST if self.hotel else 1

    @property
    def amount(self):
        return None if self.runs is None else self.runs*COST

    @property
    def challenges(self):
        """旅馆一次占两个内部单位。与单倍费用换算互逆，双倍可在一局抵两次。"""
        return None if self.runs is None else self.runs//self.unit

    @classmethod
    def from_energy(cls,stage,tier,amount,other_book=""):
        if amount is not None and (type(amount) is not int or amount<=0 or amount%COST):
            raise ValueError("体力须按实际可领取的档位分配")
        return cls(stage,tier,None if amount is None else amount//COST,other_book)

    @property
    def display_name(self):
        return f"{self.stage}、{self.other_book}" if self.hotel else self.stage

    @property
    def difficulty(self):
        return f"第 {self.tier} 层" if self.hotel else tiers.title(self.tier)

    def describe(self):
        """确认页显示实际选择的单倍次数和预计消耗。"""
        count=REMAINDER if self.runs is None else f"{self.challenges} 次 · 预计消耗 {self.amount} 体力"
        return f"{self.display_name} · {self.difficulty} · {count}"


@dataclass(frozen=True)
class Case:
    """一项重案安排。name 是关卡名，tier 为层阶，runs 为每周目标次数。"""

    name:str
    tier:int=0
    runs:int=1

    def __post_init__(self):
        """按游戏中的两项重案和三次共享上限校验。成功无返回值。"""
        if type(self.name) is not str or self.name not in material_cards.CASES:
            raise ValueError("请选择重案回顾的关卡")
        tiers.validate(self.tier)
        if type(self.runs) is not int or not 1<=self.runs<=3:
            raise ValueError("每个周本可选 1 至 3 次")


@dataclass(frozen=True)
class Plan:
    """不可变日常快照。费用上限与保留量分别约束整趟，四项免费操作可逐项关闭。"""
    rows:tuple[Row,...]=()
    reserve:int=0
    cap:int=0
    estate:bool=True
    mail:bool=True
    stages:bool=True
    passbook:bool=True
    # 只在本轮确认中生效。按需时根据玩家选择的挑战量换算瓶数，不从存档继承。
    stabilizers:int=0
    # 旧草稿和余项不自动增加消费。新建计划由玩家界面默认选中补活跃。
    travel:str="off"
    cases:tuple[Case,...]=()
    hotel_weekly:bool=False
    hotel_energy:bool=False
    hotel_continue:bool=False
    hotel_lead:str=KEEP_LEAD

    def __post_init__(self):
        """配置保存、读取和提交走同一校验。配置允许试算，不能直接触发执行。"""
        if any(type(flag) is not bool for flag in (self.hotel_weekly,self.hotel_energy,self.hotel_continue)):
            raise ValueError("旅馆选项必须为开关")
        if self.hotel_energy and not self.hotel_weekly:
            raise ValueError("补周分时用体力须先勾选旅馆每周报酬")
        if type(self.travel) is not str or self.travel not in ("off","boost","drain"):
            raise ValueError("请选择不使用行程、补活跃或清空行程")
        if (type(self.cases) is not tuple or len(self.cases)>len(material_cards.CASES)
                or any(type(row) is not Case for row in self.cases)
                or len({c.name for c in self.cases})!=len(self.cases) or sum(c.runs for c in self.cases)>3):
            raise ValueError("每个重案只能安排一行，两本合计每周最多 3 次")
        if type(self.rows) is not tuple or any(type(row) is not Row for row in self.rows):
            raise ValueError("副本列表格式不正确")
        if any(type(v) is not bool for v in (self.estate,self.mail,self.stages,self.passbook)):
            raise ValueError("免费项目必须是开关")
        if type(self.reserve) is not int or not 0<=self.reserve<=energy.MAX_ENERGY:
            raise ValueError("保留体力须为 0 至 240 的整数")
        if type(self.cap) is not int or self.cap<0:
            raise ValueError("本轮体力预算须为非负整数")
        single=max((r.unit*COST for r in self.rows),default=0)
        if self.cases:
            single=max(single,60)
        if self.reserve+single>energy.MAX_ENERGY:
            raise ValueError(f"保留体力后至少要能挑战一次，请将保留值调到 {energy.MAX_ENERGY-single} 或以下")
        if len({row.stage for row in self.rows})!=len(self.rows):
            raise ValueError("同一副本请合并次数，避免重复安排")
        if any(row.runs is None for row in self.rows[:-1]):
            raise ValueError("用剩余只能放在最后一行")
        if (type(self.hotel_lead) is not str or self.hotel_lead not in LEADS
                or not self.has_hotel and self.hotel_lead!=KEEP_LEAD):
            raise ValueError("请为旅馆任务选择新局主控")
        if self.hotel_continue and not self.has_hotel:
            raise ValueError("只有旅馆任务可以接回同号残局")
        if not self.rows and not self.hotel_energy and self.cap:
            raise ValueError("未选副本时精力上限必须为零")
        if type(self.stabilizers) is not int or self.stabilizers<0 or not self.rows and self.stabilizers:
            raise ValueError("请先选副本，用药瓶数须为非负整数")
        required=sum(row.runs or row.unit for row in self.rows)*COST
        if required>self.cap:
            raise ValueError(f"所选次数至少需要 {required} 体力，请将自定预算改为自动或提高预算")

    @property
    def has_hotel(self):
        return self.hotel_weekly or any(row.hotel for row in self.rows)

    @property
    def spend_limit(self):
        """补周分时的启示只用普通安排和保留线之外的当前余额，不为它额外用药。"""
        if not self.hotel_energy:
            return self.maximum
        extra=max(0,min(energy.MAX_ENERGY-self.reserve,self.cap)-self.maximum)
        return self.maximum+extra//HOTEL_COST*HOTEL_COST

    @property
    def steps(self):
        """取已启用的免费步骤。房产贡献活跃，漫游和五档核验永远放在末尾。"""
        return tuple(k for k in ("estate","mail","stages","passbook") if getattr(self,k))+("daily",)

    @property
    def full_rows(self):
        """固定次数完整保留。只有末行「用剩余」随额度取整，不凭空增加可领取次数。"""
        if not self.rows or self.rows[-1].runs is not None:
            return self.rows
        fixed=self.rows[:-1]
        spent=sum(row.amount for row in fixed)
        room=min(self.cap-spent,energy.MAX_ENERGY-self.reserve)
        if self.cap<=energy.MAX_ENERGY:
            room=min(room,energy.MAX_ENERGY-self.reserve-spent)
        room=max(0,room)
        tail=self.rows[-1]
        runs=room//COST//tail.unit*tail.unit
        return (*fixed,replace(tail,runs=runs)) if runs else fixed

    @property
    def maximum(self):
        """整轮体力只由已选次数决定，不按一管余额截断。"""
        return sum(row.amount for row in self.full_rows)

    @property
    def next_target(self):
        """长期等待、恢复时钟只等到游戏实际能恢复的余额。"""
        return min(energy.MAX_ENERGY,self.maximum+self.reserve) if self.rows else 0

    @staticmethod
    def _prefix(rows,points):
        """从可支配点数中顺序取完整单倍次数，保留旅馆每次两个记账单位。"""
        left=max(0,points)//COST
        result=[]
        for row in rows:
            count=min(row.runs,left)
            count-=count%row.unit
            if not count:
                break
            result.append(row if count==row.runs else replace(row,runs=count))
            left-=count
            if count<row.runs:
                break
        return tuple(result)

    def allocate(self,balance):
        """只用这一刻的真实体力，不借尚未服用的药。"""
        if type(balance) is not int or not 0<=balance<=energy.MAX_ENERGY:
            raise ValueError("当前体力超出实际范围")
        return self._prefix(self.full_rows,balance-self.reserve)

    def projection(self,balance,used=0):
        """估算整轮的有序队列。库存和每次可支付金额在执行时另据实读，不写入余额。"""
        from modules.dungeon.repeat.refill import GAIN
        if (type(balance) is not int or not 0<=balance<=energy.MAX_ENERGY or
                type(used) is not int or not 0<=used<=self.stabilizers):
            raise ValueError("体力或已用瓶数不符")
        # 每瓶正好覆盖两次普通或一次旅馆。先算本行现有体力能打的次数，再检查
        # 下一整瓶能否放下。用完这一瓶会回到相同余数，长计划也只需按行计算。
        available=self.stabilizers-used
        rows=[]
        for row in self.full_rows:
            cost=row.unit*COST
            now=max(0,balance-self.reserve)//cost
            count=min(row.challenges,max(0,balance+available*GAIN-self.reserve)//cost)
            if count>now:
                rest=balance-now*cost
                fill=(self.reserve+cost-rest+GAIN-1)//GAIN
                if rest+fill*GAIN>energy.MAX_ENERGY:
                    count=now
            if not count:
                break
            needed=max(0,(count*cost+self.reserve-balance+GAIN-1)//GAIN)
            available-=needed
            balance+=needed*GAIN-count*cost
            rows.append(row if count==row.challenges else replace(row,runs=count*row.unit))
            if count<row.challenges:
                break
        return tuple(rows),self.stabilizers-used-available

    def refill_count(self,balance,*,used=0,stock=None,completed=0,skipped=(),held=0):
        """本段只补当前队列实际还缺的体力。已领与跳过的份额不再计算第二次。"""
        from modules.dungeon.repeat.refill import GAIN
        if (type(balance) is not int or not 0<=balance<=energy.MAX_ENERGY
                or type(used) is not int or not 0<=used<=self.stabilizers
                or stock is not None and (type(stock) is not int or stock<0)):
            raise ValueError("日常稳定剂的精力、库存或已用瓶数异常")
        room=(energy.MAX_ENERGY-balance)//GAIN
        available=min(self.stabilizers-used,room,stock if stock is not None else room)
        if not available:
            return 0
        rows=self.remaining(completed,skipped=skipped)
        points=balance-self.reserve-held
        later=sum(r.amount for r in self._prefix(rows,points+available*GAIN))
        return (later-points+GAIN-1)//GAIN if later and later>points else 0

    def remaining(self,completed,*,skipped=()):
        """按原顺序排除本轮不可直达的 skipped 关名，再扣除真实核账的 completed 份，返回余行。"""
        if type(completed) is not int or not 0<=completed<=self.maximum//COST:
            raise ValueError("已使用的体力与计划不符")
        # 每个关名在计划中只出现一次。只接受按原顺序提交的子集，不能借跳过重排或新增关卡。
        if type(skipped) is not tuple or skipped!=tuple(row.stage for row in self.rows if row.stage in skipped):
            raise ValueError("跳过的副本与本次计划不符")
        result=[]
        for row in self.full_rows:
            if row.stage in skipped:
                if result:
                    raise ValueError("前一行尚未核账，不能跳过后面的副本")
                continue
            done=min(completed,row.runs)
            completed-=done
            if done<row.runs:
                result.append(replace(row,runs=row.runs-done))
        if completed:
            raise ValueError("实际使用的体力超过未跳过的副本上限")
        return tuple(result)

    def required(self,completed):
        """计算剩余队列加保留线需要的总精力。无剩余时不产生等待任务。"""
        missing=sum(row.runs for row in self.remaining(completed))
        return min(energy.MAX_ENERGY,self.reserve+COST*missing) if missing else 0

    def unfinished(self,completed,*,skipped=(),held=0):
        """跳过只冻结本轮真正分配的份额，合入当日余项的保留线，加载余项时不重复叠加。"""
        limit=sum(r.amount for r in self.full_rows if r.stage in skipped)
        if type(held) is not int or held%COST or not 0<=held<=limit:
            raise ValueError("不可直达关卡的实际保留份额不符")
        fixed={row.stage for row in self.rows if row.runs is not None}
        missing=tuple(row for row in self.remaining(completed,skipped=skipped) if row.stage in fixed)
        if not missing:
            return None
        # 已跳过的份额在本轮始终冻结。若保留后连一次都不能支付，余项沿用原保留线，
        # 由用户重新确认，不把不可达的等待条件带到下一轮。
        keep=self.reserve+held
        if keep+max(r.unit for r in missing)*COST>energy.MAX_ENERGY:
            keep=self.reserve
        hotel=any(row.hotel for row in missing)
        return replace(self,rows=missing,reserve=keep,cap=sum(row.runs for row in missing)*COST,
                       stabilizers=0,travel="off",cases=(),hotel_weekly=False,hotel_energy=False,
                       hotel_continue=self.hotel_continue and hotel,
                       hotel_lead=self.hotel_lead if hotel else KEEP_LEAD)

    def describe(self,balance):
        """离线展示假定余额下各本次数、合计和预计余额，实际运行必须重新读取。"""
        return self.describe_rows(balance,self.allocate(balance))

    @staticmethod
    def describe_rows(balance,rows):
        """执行时只展示由本次真实余额冻结的分配，不再按相同余额重算。"""
        cost=sum(row.runs for row in rows)*COST
        targets=" → ".join(f"{row.stage} {row.challenges} 次（{row.amount} 点）" for row in rows) or "本轮不进本"
        return f"{targets}。用 {cost} 点，预计剩 {balance-cost} 点"

    def dumps(self):
        """只序列化可编辑的选择，排除执行凭据、账号和已经确认的状态。"""
        data=dict(v=3,travel=self.travel,cases=[[c.name,c.tier,c.runs] for c in self.cases],
                  rows=[[row.stage,row.tier,row.amount,row.other_book] for row in self.rows],
                  hotel_weekly=self.hotel_weekly,hotel_energy=self.hotel_energy,hotel_continue=self.hotel_continue,
                  reserve=self.reserve,cap=self.cap,estate=self.estate,mail=self.mail,
                  stages=self.stages,passbook=self.passbook)
        # 默认不改变既有 v3 存档。只有主动指定新局主控的计划带上选择。
        if self.hotel_lead!=KEEP_LEAD:
            data["hotel_lead"]=self.hotel_lead
        return json.dumps(data,ensure_ascii=False,separators=(",",":"))

    @classmethod
    def parse(cls,text):
        """从本机小型配置还原草稿。未知字段、重复键、类型错误和超长数据均拒绝执行。"""
        def unique(items):
            """拒绝同名字段被后值覆盖，避免核对与执行读取到不同额度。"""
            if len(dict(items))!=len(items):
                raise ValueError
            return dict(items)
        try:
            # 关卡名称各出现一次，长计划也要能原样读回。
            if type(text) is not str or not text:
                raise ValueError
            data=json.loads(text,object_pairs_hook=unique)
            # v1、v2 用内部份数，v3 用体力点。旧计划不增加旅馆或用药权限。
            if type(data) is not dict or type(data.get("v")) is not int:
                raise ValueError
            version=data.pop("v")
            flags={}
            if version==3:
                flags={k:data.pop(k,None) for k in ("hotel_weekly","hotel_energy","hotel_continue")}
                flags["hotel_lead"]=data.pop("hotel_lead",KEEP_LEAD)
            if version in (2,3):
                if type(data.get("cases")) is not list or len(data["cases"])>len(material_cards.CASES):
                    raise ValueError
                raw=data.pop("cases")
                if any(type(c) is not list or len(c)!=3 for c in raw) or "travel" not in data:
                    raise ValueError
                cases=tuple(Case(*c) for c in raw)
                travel=data.pop("travel")
            elif version==1:
                cases,travel=(),"off"
            else:
                raise ValueError
            if set(data)!={"rows","reserve","cap","estate","mail","passbook","stages"}:
                raise ValueError
            rows=data.pop("rows")
            width=4 if version==3 else 3
            if type(rows) is not list or len(rows)>len(PLAN_STAGES) or any(type(r) is not list or len(r)!=width for r in rows):
                raise ValueError
            create=Row.from_energy if version==3 else Row
            return cls(tuple(create(*row) for row in rows),travel=travel,cases=cases,**flags,**data)
        except (ValueError,TypeError,RecursionError) as exc:
            raise ValueError("日常草稿格式不正确，没有导入或执行") from exc
