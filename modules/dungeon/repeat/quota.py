"""按本次原关、实选档及实际领取份数限额。只有领后实读才核对余额差额。"""

from modules.management.energy.energy import MAX_ENERGY, budget, reconcile


# 实战锻炼一阶每次领取固定消耗 30 点，满精力 240 点最多支持 8 次。
_COST = 30
_MAX_RUNS = MAX_ENERGY // _COST


class Quota:
    """管理一次连续挑战的预算。首次检查确定总次数，每次领取后须单独核账。"""

    def __init__(self, reserve: int, limit: int, *, stage="实战锻炼"):
        """按预留点数 reserve 和次数上限 limit 初始化，参数无效时拒绝创建。"""
        # 严格要求整数，避免把开关的布尔值当作预算。
        if type(reserve) is not int or not 0 <= reserve <= MAX_ENERGY:
            raise ValueError(f"预留精力必须是 0 到 {MAX_ENERGY} 的整数")
        if type(limit) is not int or not 1 <= limit <= _MAX_RUNS:
            raise ValueError(f"挑战次数上限必须是 1 到 {_MAX_RUNS} 的整数")
        from modules.management.daily_plan.daily_plan import STAGES
        if type(stage) is not str or stage not in STAGES:
            raise ValueError("连续刷本请明确选择手法、材料或行装的具体副本")
        self._stage=stage
        self._tier=None
        self._reserve = reserve
        self._limit = limit
        self._completed = 0
        # 首次读到合法余额后再确定总计划。可用次数从用户上限开始，只能减少。
        self._planned = None
        self._remaining = limit
        # 确认领取前记录余额。若核账失败，保留该记录并禁止再次尝试。
        self._before = None
        self._amount = 0
        self._locked = False

    @property
    def stage(self):
        """返回确认过的唯一副本名称，不允许把可用次数转给同价的另一副本。"""
        return self._stage

    @property
    def tier(self):
        """首次进入前为 None，之后为首局实际开放的阶数，不能中途自动升阶。"""
        return self._tier

    def pin(self, stage, tier):
        """以已经过双栏核验的副本和具体档位锁定本次队列。0 是偏好，不能直接作为实际结果。"""
        if type(tier) is not int or not 1<=tier<=6:
            raise ValueError("需先核对实际阶数")
        if stage!=self._stage or self._tier not in (None,tier):
            raise RuntimeError("连刷副本或难度发生变化，未进本")
        if self.pending or self._locked:
            raise RuntimeError("必须先核实上次消费")
        self._tier=tier

    @property
    def reserve(self) -> int:
        """返回本次挑战要求保留的精力点数。"""
        return self._reserve

    @property
    def limit(self) -> int:
        """返回用户指定的挑战次数上限。"""
        return self._limit

    @property
    def completed(self) -> int:
        """返回已经核账通过的领取次数。"""
        return self._completed

    @property
    def pending(self) -> bool:
        """返回是否存在已开始且尚未核账通过的领取。"""
        return self._before is not None

    @property
    def spent(self) -> int:
        """按已核账次数返回确认消耗的精力，不估算待核账记录。"""
        return self._completed * _COST

    @property
    def planned(self) -> int | None:
        """返回首次检查时冻结的总次数，尚未检查时返回 None。"""
        return self._planned

    def preview(self, balance: int) -> int:
        """只估算候选帧可付份数，不修改原计划和剩余预算。待核账或锁定时仍拒绝。"""
        if self._locked:
            raise RuntimeError("精力核账异常，本次挑战已锁定")
        if self.pending:
            raise RuntimeError("上一次领取尚未核账，不能继续挑战")

        # 以先前的剩余次数为上限。即使精力先下降后恢复，也不增加可用次数。
        try:
            return budget(balance, _COST, self._reserve, self._remaining)
        except ValueError as error:
            raise RuntimeError(f"精力余额异常，必须是 0 到 {MAX_ENERGY} 的整数") from error

    def remaining(self, balance: int) -> int:
        """对已核实的余额提交单向缩额，首次提交冻结计划次数。"""
        self._remaining=self.preview(balance)
        if self._planned is None:
            self._planned = self._remaining
        return self._remaining

    def preview_price(self,balance):
        """给临按看护只读试算原行单价。读取和补读不会提前冻结或扣减本行份数。"""
        return _COST*min(self.preview(balance),2 if self.tier is not None else 1)

    def price(self,balance):
        """给定实读精力，在同一任务行及已固定的档位内优先两份，返回费用或零。"""
        left=self.remaining(balance)
        return _COST*min(left,2 if self.tier is not None else 1)

    @property
    def unclaimed(self) -> int:
        """本行尚未领取的份数上限。是否还付得起必须另看实读余额。"""
        return self._remaining

    def matches(self,before,amount):
        """对齐当前原票与提交前冻结的余额及实际份数，不以减法结果充当领后证据。"""
        return (self.pending and not self._locked and type(before) is type(amount) is int
                and before==self._before and amount==self._amount and amount in (_COST,2*_COST)
                and amount//_COST<=self._remaining)

    def begin(self, balance: int, amount: int = _COST) -> None:
        """按当前选中行登记一份或两份。不能借其他副本或下一行的额度领取双倍。"""
        if type(amount) is not int or amount not in (_COST,2*_COST) or amount>self.price(balance):
            raise RuntimeError("精力预算不足或已达到挑战次数上限，不能领取")
        self._before = balance
        self._amount = amount

    def withdraw_unissued(self,before,amount):
        """原业务已核实尚未登记且未发，撤回本行的临时报价。不能增加份数、清除锁定或变更档位。"""
        if not self.matches(before,amount):
            raise RuntimeError("本行没有对应的未发报价，保留待核记录")
        self._before=None
        self._amount=0


    def settle(self, after: int) -> None:
        """以领取后余额 after 核账，只有精确扣除单次成本才记作完成，异常则锁定。"""
        if self._locked:
            raise RuntimeError("精力核账异常，本次挑战已锁定，不能重复核账")
        if not self.pending:
            self._locked = True
            raise RuntimeError("没有待核账的领取，本次挑战已锁定")
        # 无效读数、多扣和少扣均不能尝试用后续帧重新解释，避免重复领取。
        if not reconcile(self._before, after, self._amount):
            self._locked = True
            raise RuntimeError(f"无法确认精力恰好扣除 {self._amount} 点，本次挑战已锁定")
        self._consume()

    def _consume(self):
        """已核实的本笔只扣一次份数，两种凭据都不能抬高原计划上限。"""
        units=self._amount//_COST
        self._completed+=units
        self._remaining-=units
        self._before=None
        self._amount=0

    def received(self,before:int,amount:int) -> None:
        """仅在公共层结清本笔成功回执后扣除实际份数。此路径不生成余额。"""
        if not self.matches(before,amount):
            self._locked=True
            raise RuntimeError("领取回执与本行原报价不符，已锁定本行")
        self._consume()
