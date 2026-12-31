"""日常计划与精力分配。纯计算，不访问账号、存储、窗口或键鼠。"""
from dataclasses import dataclass, replace
import json

from modules.management.energy import energy
from modules.dungeon import gear, material_cards, tiers
from modules.hotel.hotel_book_index import FIRST, POOLS
from modules.hotel.hotel_routes import LEVELS as HOTEL_LEVELS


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
        if self.runs is not None and (type(self.runs) is not int or not 1<=self.runs<=MAX_RUNS):
            raise ValueError("请按体力分配，末行也可选用剩余")
        if self.hotel and self.runs is not None and self.runs%self.unit:
            raise ValueError("旅馆启示按 60 点体力分配")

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

    @classmethod
    def from_energy(cls,stage,tier,amount,other_book=""):
        if amount is not None and (type(amount) is not int or not 0<amount<=energy.MAX_ENERGY or amount%COST):
            raise ValueError("体力须按实际可领取的档位分配")
        return cls(stage,tier,None if amount is None else amount//COST,other_book)

    @property
    def display_name(self):
        return f"{self.stage}、{self.other_book}" if self.hotel else self.stage

    @property
    def difficulty(self):
        return f"第 {self.tier} 层" if self.hotel else tiers.title(self.tier)

    def describe(self):
        """返回用户确认时可直接核对的三项内容，保留原始难度偏好。"""
        count="用剩余" if self.amount is None else f"{self.amount} 体力"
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
    # 只在本轮确认中生效。每瓶恢复 60，240 点的最大计划最多需要四瓶。
    stabilizers:int=0
    # 旧草稿和余项不自动增加消费。新建计划由玩家界面默认选中补活跃。
    travel:str="off"
    cases:tuple[Case,...]=()
    hotel_weekly:bool=False
    hotel_energy:bool=False
    hotel_continue:bool=False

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
        if type(self.rows) is not tuple or len(self.rows)>MAX_RUNS or any(type(row) is not Row for row in self.rows):
            raise ValueError("一次最多安排八行有效副本")
        if any(type(v) is not bool for v in (self.estate,self.mail,self.stages,self.passbook)):
            raise ValueError("免费项目必须是开关")
        if not all(type(v) is int and 0<=v<=energy.MAX_ENERGY for v in (self.reserve,self.cap)):
            raise ValueError("保留精力和上限须为 0 至 240 的整数")
        if self.cases and self.reserve>energy.MAX_ENERGY-60:
            raise ValueError("周本每次用 60 点，保留精力请设为 180 或以下")
        if len({row.stage for row in self.rows})!=len(self.rows):
            raise ValueError("同一副本请合并次数，避免重复安排")
        if any(row.runs is None for row in self.rows[:-1]):
            raise ValueError("用剩余只能放在最后一行")
        if self.hotel_continue and not self.has_hotel:
            raise ValueError("只有旅馆任务可以接回同号残局")
        if not self.rows and not self.hotel_energy and self.cap:
            raise ValueError("未选副本时精力上限必须为零")
        if type(self.stabilizers) is not int or not 0<=self.stabilizers<=4 or not self.rows and self.stabilizers:
            raise ValueError("稳定剂限 0 至 4 瓶，必须先选副本")
        # 每一行至少要有一次可执行机会。保留值过大时提示用户，不能悄悄减小保留量。
        required=sum(row.runs or row.unit for row in self.rows)*COST
        if required>self.cap:
            raise ValueError(f"至少需要 {required} 点体力，请调整分配或本次上限")
        if required+self.reserve>energy.MAX_ENERGY:
            raise ValueError("已分配体力和保留体力合计超过 240 点，请调整")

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
    def maximum(self):
        """满精力时此配置最多可扣的整份金额，稳定剂只补余额，不增加这个上限。"""
        return COST*sum(row.runs for row in self.allocate(energy.MAX_ENERGY))

    def refill_count(self,balance,*,used=0,stock=None):
        """开面板前只估算缺口。用药前还须传入实际库存，逐瓶核对本轮剩余额度。"""
        from modules.dungeon.repeat.refill import GAIN
        if (type(balance) is not int or not 0<=balance<=energy.MAX_ENERGY
                or type(used) is not int or not 0<=used<=self.stabilizers
                or stock is not None and (type(stock) is not int or stock<0)):
            raise ValueError("日常稳定剂的精力、库存或已用瓶数异常")
        available=self.stabilizers-used
        if stock is not None:
            available=min(available,stock)
        missing=max(0,self.maximum+self.reserve-balance)
        count=min(available,(missing+GAIN-1)//GAIN,(energy.MAX_ENERGY-balance)//GAIN)
        if not count:
            return 0
        now=sum(r.runs for r in self.allocate(balance))
        later=sum(r.runs for r in self.allocate(balance+count*GAIN))
        return count if later>now else 0

    def allocate(self,balance):
        """按本次两帧余额和队列优先级截取可执行前缀。返回的每一行都具有固定次数。"""
        left=energy.budget(balance,COST,self.reserve,self.cap//COST)
        result=[]
        for row in self.rows:
            if not left:
                break
            count=left if row.runs is None else min(row.runs,left)
            count-=count%row.unit
            if not count:
                break
            result.append(replace(row,runs=count))
            left-=count
            if row.runs is not None and count<row.runs:
                break
        return tuple(result)

    def remaining(self,completed,*,skipped=()):
        """按原顺序排除本轮不可直达的 skipped 关名，再扣除真实核账的 completed 份，返回余行。"""
        if type(completed) is not int or not 0<=completed<=self.maximum//COST:
            raise ValueError("已使用的体力与计划不符")
        # 每个关名在计划中只出现一次。只接受按原顺序提交的子集，不能借跳过重排或新增关卡。
        if type(skipped) is not tuple or skipped!=tuple(row.stage for row in self.rows if row.stage in skipped):
            raise ValueError("跳过的副本与本次计划不符")
        result=[]
        for row in self.allocate(energy.MAX_ENERGY):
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
        return self.reserve+COST*missing if missing else 0

    def unfinished(self,completed,*,skipped=(),held=0):
        """跳过只冻结本轮真正分配的份额，合入当日余项的保留线，加载余项时不重复叠加。"""
        limit=sum(r.runs*COST for r in self.allocate(energy.MAX_ENERGY) if r.stage in skipped)
        if type(held) is not int or held%COST or not len(skipped)*COST<=held<=limit:
            raise ValueError("不可直达关卡的实际保留份额不符")
        fixed={row.stage for row in self.rows if row.runs is not None}
        missing=tuple(row for row in self.remaining(completed,skipped=skipped) if row.stage in fixed)
        if not missing:
            return None
        return replace(self,rows=missing,reserve=self.reserve+held,cap=sum(row.runs for row in missing)*COST,
                       stabilizers=0,travel="off",cases=(),hotel_weekly=False,hotel_energy=False,
                       hotel_continue=self.hotel_continue and any(row.hotel for row in missing))

    def describe(self,balance):
        """离线展示假定余额下各本次数、合计和预计余额，实际运行必须重新读取。"""
        return self.describe_rows(balance,self.allocate(balance))

    @staticmethod
    def describe_rows(balance,rows):
        """执行时只展示由本次真实余额冻结的分配，不再按相同余额重算。"""
        cost=sum(row.runs for row in rows)*COST
        targets=" → ".join(f"{row.stage} {row.amount} 点" for row in rows) or "本轮不进本"
        return f"{targets}。用 {cost} 点，预计剩 {balance-cost} 点"

    def dumps(self):
        """只序列化可编辑的选择，排除执行凭据、账号和已经确认的状态。"""
        data=dict(v=3,travel=self.travel,cases=[[c.name,c.tier,c.runs] for c in self.cases],
                  rows=[[row.stage,row.tier,row.amount,row.other_book] for row in self.rows],
                  hotel_weekly=self.hotel_weekly,hotel_energy=self.hotel_energy,hotel_continue=self.hotel_continue,
                  reserve=self.reserve,cap=self.cap,estate=self.estate,mail=self.mail,
                  stages=self.stages,passbook=self.passbook)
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
            # 8 行与四个开关使用不到 1 KB，保留 4 KB 给中文字符与有限的格式空白。
            if type(text) is not str or not 0<len(text)<=4096:
                raise ValueError
            data=json.loads(text,object_pairs_hook=unique)
            # v1、v2 用内部份数，v3 用体力点。旧计划不增加旅馆或用药权限。
            if type(data) is not dict or type(data.get("v")) is not int:
                raise ValueError
            version=data.pop("v")
            flags={}
            if version==3:
                flags={k:data.pop(k,None) for k in ("hotel_weekly","hotel_energy","hotel_continue")}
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
            if type(rows) is not list or len(rows)>MAX_RUNS or any(type(r) is not list or len(r)!=width for r in rows):
                raise ValueError
            create=Row.from_energy if version==3 else Row
            return cls(tuple(create(*row) for row in rows),travel=travel,cases=cases,**flags,**data)
        except (ValueError,TypeError,RecursionError) as exc:
            raise ValueError("日常草稿格式不正确，没有导入或执行") from exc
