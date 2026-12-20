"""按号核对重案回顾。两个关卡共享游戏中的每周三次，单次独立进入、领奖、复读并退出。"""
from contextlib import closing
from dataclasses import dataclass
from datetime import date
import time

from devtools import daily_plan as dp, energy_clock as ec, full_daily, material_cards


# 两个关卡的位置与游戏的重案回顾列表对应。记录仅存列序和次数，不保存游戏账号。
NAMES=material_cards.CASES
LIMIT=3


@dataclass(frozen=True)
class Order:
    """这一场的冻结条件。preview 用于实读周次数，其他场次逐一绑定同号的剩余数。"""
    row:dp.Case
    day:date
    reserve:int
    before:int|None=None

    def validate(self,task_id,settings,owner):
        """核实调用任务、关卡、阶数、账号及剩余数。无返回值，不满足即停止。"""
        if (type(self.row) is not dp.Case or self.row.name!=settings.case_stage or self.row.tier!=settings.tier
                or type(self.day) is not date or self.day!=ec.day(int(time.time()))
                or type(self.reserve) is not int or not 0<=self.reserve<=240-ec.CASE_COST
                or (self.before is None)!=(task_id=="case_preview")
                or self.before is not None and (not owner or type(self.before) is not int or not 1<=self.before<=LIMIT)):
            raise ValueError("周本计划有变化，请重新核对关卡和次数")

    def match(self,entry):
        """将本次实读与上一场回执比较，返回是否仍有该次领取及保留体力。"""
        return (self.day==ec.day(int(time.time())) and entry.name==self.row.name
                and (self.row.tier==0 or entry.tier==self.row.tier)
                and entry.remaining==self.before and entry.energy>=self.reserve+ec.CASE_COST)


def _counts(book,key,stamp):
    """读同号本周由助手成功结算的两本次数及末笔编号，旧周返回空计数。"""
    ec.verify_slot(ec.AUTO,key)
    row=book.db.execute("SELECT monday,stage1,stage2,last FROM weekly_claims WHERE profile=?",(key,)).fetchone()
    if not row or row[0]!=ec.week(stamp):
        return [0,0],0
    if (any(type(n) is not int or n<0 for n in row[1:]) or sum(row[1:3])>LIMIT or row[3]<=0):
        raise RuntimeError("本周分本记录异常，未继续领取")
    return list(row[1:3]),row[3]


def record(ctx,token):
    """用本次已核实的周本结算票登记具体关卡。与精力写入共用一个事务，无返回值。"""
    entry=ctx.case_entry
    now=int(time.time())
    book=ctx.energy_session.book
    # 跨周时无法确定服务器计入哪一周。保留原票据，不能用旧局消耗新周次数。
    if (token.name!="case_run" or token.owner!=ctx.energy_session.key or entry.name not in NAMES
            or entry.tier!=token.level or ec.week(token.stamp//1_000_000_000)!=ec.week(now)):
        raise RuntimeError("未确认本次重案归属，保留待核记录")
    counts,last=_counts(book,token.owner,now)
    if token.stamp<=last or sum(counts)>LIMIT-entry.remaining:
        raise RuntimeError("周本次数与领取记录不符，停止重复记账")
    counts[NAMES.index(entry.name)]+=1
    book.db.execute("INSERT OR REPLACE INTO weekly_claims VALUES(?,?,?,?,?)",
                    (token.owner,ec.week(now),*counts,token.stamp))


def remaining(rows,owner,available):
    """从用户的每周总计划扣除已获奖励。已知关卡逐本扣，外部操作只按列表顺序抵扣。"""
    if type(available) is not int or not 0<=available<=LIMIT:
        raise RuntimeError("未读清游戏内的周本余次")
    with closing(ec.Book()) as book:
        counts,_=_counts(book,owner,int(time.time()))
    used=LIMIT-available
    if sum(counts)>used:
        raise RuntimeError("游戏次数与上次结算不符，未重打")
    # 例如配 2+1，外部已领 1 次且关卡不明时只做 1+1。改配置也不能绕过游戏已领总数。
    todo=[row for row in rows for _ in range(max(0,row.runs-counts[NAMES.index(row.name)]))]
    cap=max(0,sum(row.runs for row in rows)-used)
    return tuple(todo[-cap:]) if cap else ()


def run(plan,settings,game,account,stop,log,notify,*,style):
    """在固定游戏窗口依次执行已选周本。返回核实账号、尚缺一份时的体力目标和已领次数。"""
    import tasks
    if not plan.cases or settings.profile!=ec.AUTO:
        raise ValueError("周本需要已配置的关卡和自动识别账号")
    today=ec.day(int(time.time()))
    owner=account
    last=None

    def receive(kind,value):
        """收集真实选阶和结算后的周本读数，同时原样通知界面。"""
        nonlocal owner,last
        if kind=="case":
            key,entry=value
            if not key or owner is not None and key!=owner:
                raise RuntimeError("周本账号有变化，停止后续挑战")
            owner,last=key,entry
        notify(kind,value)

    def execute(row,before):
        """一次调用最多 60 点，校验本轮关卡、期望余次和实际回执，返回该页读数。"""
        nonlocal last
        full_daily._alive(stop)
        last=None
        action="case_preview" if before is None else "case_run"
        options=tasks.Settings(profile=ec.AUTO,case_stage=row.name,tier=row.tier,battle=style,
                               focus_game=settings.focus_game,auto_monthly=settings.auto_monthly)
        outcome=tasks.execute(action,stop,log,settings=options,expected_game=game,expected_account=owner,
                              plan=None if before is None else ec.CASE_COST,case_order=Order(row,today,plan.reserve,before),
                              on_update=receive)
        full_daily._alive(stop)
        if (last is None or last.name!=row.name or today!=ec.day(int(time.time()))
                or before is not None and last.remaining!=before-1):
            raise RuntimeError("周本结算或游戏日未核实，没有再打")
        if before is not None:
            log(outcome)
        return last

    # 只用游戏内的共享数字决定起点。日常首次评估也不以昨天的记录直接开战。
    state=execute(plan.cases[0],None)
    todo=remaining(plan.cases,owner,state.remaining)
    target=plan.reserve+ec.CASE_COST
    count=0
    for row in todo:
        if state.energy<target:
            log(f"周本优先，体力到 {target} 点再继续。普通副本先留着。")
            return owner,target,count
        state=execute(row,state.remaining)
        count+=1
    if not count:
        # 退出周本列表是一次中间返回，让玩家知道日常仍在执行。
        log("本周重案已领完，继续今日计划" if not state.remaining else "本周重案安排已完成，继续今日计划")
    return owner,0,count
