"""国服日界和周界、精力实读、自然恢复区间及日消耗模型。"""

from dataclasses import dataclass,replace
from datetime import datetime, timedelta, timezone
import re
from modules.management.daily_plan.daily_plan import COST, Plan
from modules.management.energy.energy import MAX_ENERGY
from modules.daily_rewards import footprints


# 国服精力上限 240，每 6 分钟回复 1 点。只有整数余额时，首点剩余时间介于 0 与 6 分钟之间。
TICK=6*60
# 重案回顾每次只领取一份 60 点奖励。费用相同也不能当作两次普通副本。
CASE_COST=60
ZONE=timezone(timedelta(hours=8))
# 国服日界线在凌晨四点。行令的星期也按这一日界线计算。
RESET=timedelta(hours=4)


def day(stamp):
    """接收秒时间戳，返回对应国服游戏日，避免机器时区更改造成重复记天数。"""
    return (datetime.fromtimestamp(stamp,ZONE)-RESET).date()


def week(stamp):
    """以本周一的游戏日标识一周，跨公历年不依赖周序号。"""
    current=day(stamp)
    return (current-timedelta(days=current.weekday())).isoformat()


def _amount(value):
    """拒绝布尔、小数、行程余额或未知值，返回合法的精力整数。"""
    if type(value) is not int or not 0<=value<=MAX_ENERGY:
        raise ValueError("精力读数应在 0 至 240 之间")
    return value


def recovery_pair(rows,value,capacity,period):
    """由两段时钟读数、当前值、上限和周期秒数核对剩余时间。仅在数学关系成立时返回下一点和回满秒数。"""
    # 国服精力和行程的补充页同时显示距下一点、距回满两个倒计时，允许小时栏有两位或三位。
    if len(rows)!=2 or type(value) is not int or not 0<=value<capacity:
        return None
    seconds=[]
    for text,score in rows:
        # 两种资源共用这个入口。只折叠全角数字和冒号，不能从缺位的时钟补算另一栏。
        if not text.isascii():
            from modules.control.vision import vision
            text=vision.decimal_text(text)
        match=re.fullmatch(r"([0-9]{2,3}):([0-5][0-9]):([0-5][0-9])",text.replace("：",":"))
        if not .72<=score<=1 or not match:
            return None
        seconds.append(int(match[1])*3600+int(match[2])*60+int(match[3]))
    left,full=seconds
    if 0<left<=period and full-left==(capacity-value-1)*period:
        return left,full
    return None


def _date(stamp):
    """国服时间保留月、日和分钟，跨日显示时不会被误解为今天。"""
    return datetime.fromtimestamp(stamp,ZONE).strftime("%m/%d %H:%M")


@dataclass(frozen=True)
class Reading:
    """保存实测时刻、余额、计划保留线、剩余整份目标和是否发生尚未核对的精力操作。"""
    stamp:int
    value:int
    reserve:int
    need:int
    pending:bool=False
    # 最近一条展示记录单独保留来源，旧库没保存来源时仍显示中性的“记录”。
    by_receipt:bool|None=None
    # 精力从满额扣减后重新计时。未满时沿用上一点的起算秒，避免每次结算丢掉零头。
    # 空值兼容只有读数时间的旧记录，也用于刚校准或已满的余额。
    anchor:int|None=None

    @property
    def origin(self):
        """返回可见的读数来源，避免把按回执扣减的余额当成新读到的游戏值。"""
        if self.pending and self.by_receipt:
            return "领取已发，体力预扣"
        return "按回执扣减" if self.by_receipt is True else "实读" if self.by_receipt is False else "记录"

    def __post_init__(self):
        """验证每个数值。时刻只接受能在本机转换的近现代秒时间戳，防止损坏文件卡住界面。"""
        # 2100 年前的正整数秒足以容纳本机测试，排除毫秒或纳秒误传。
        if type(self.stamp) is not int or not 0<self.stamp<4102444800 or type(self.pending) is not bool:
            raise ValueError("精力记录时间或状态无效")
        if self.by_receipt is not None and type(self.by_receipt) is not bool:
            raise ValueError("精力来源无效")
        if self.anchor is not None and (type(self.anchor) is not int or not 0<self.anchor<=self.stamp):
            raise ValueError("精力恢复起点无效")
        for value in (self.value,self.reserve,self.need):
            _amount(value)

    def window(self,target):
        """返回到达目标精力的最早与最迟时间。满额以实测为准，不额外假定一次恢复。"""
        gap=max(0,_amount(target)-self.value)
        start=self.anchor or self.stamp
        return max(self.stamp,start+(gap-1)*TICK),max(self.stamp,start+gap*TICK)

    def projection(self,now):
        """传入当前秒数，返回保守估算的精力和下一点剩余秒数。待核账或时钟倒退时不估算。"""
        if self.pending or now<self.stamp:
            return None,None
        # 每次都从记录时间重算，最小化、休眠和重开软件都不会丢失已经过去的整段时间。
        gained,elapsed=divmod(now-(self.anchor or self.stamp),TICK)
        value=min(MAX_ENERGY,self.value+gained)
        return value,TICK-elapsed if value<MAX_ENERGY else None

    def carry(self,stamp,before):
        """核对新实读与旧余额的自然恢复。吻合时返回本点起算时刻，其他情况从实读重新计时。"""
        # 待核账、满额、时钟倒退和余额不符时都不能沿用。整数读数无法证明首点的实际进度。
        value,left=self.projection(stamp)
        if value!=before or left is None or left==TICK:
            return None
        return stamp-(TICK-left)

    def countdown(self,now):
        """按记录时刻给出下一点倒计时。首点实际恢复进度未知，回满后停止计时。"""
        return self._countdown(*self.projection(now))

    def _countdown(self,value,left):
        """面板同时显示余额和秒数时共用一次推算。"""
        if value is None:
            return ""
        if left is None:
            return "已满" if self.value==MAX_ENERGY else "预计已满"
        return f"下一点约 {left//60:02d}:{left%60:02d}"

    def crosses_reset(self,target):
        """最晚补足时间落在下个游戏日时提醒用户，不能把新一天的分数加到前一天。"""
        return day(self.stamp)!=day(self.window(target)[1])

    def _estimate(self,target,now):
        """按当前时间区分已具备、可能已到、预计已到和未来区间，向外取整到分钟。"""
        if self.value>=target:
            return "已够"
        lo,hi=self.window(target)
        if now>=hi:
            return "预计已到，需重读"
        latest=_date((hi+59)//60*60)
        if now>=lo:
            return "可能已到，最迟 "+latest
        return _date(lo)+" 至 "+latest

    def describe(self,now):
        """生成只读提示。待核账和系统时间倒退时不推算，保留线无法满足时不制造恢复日期。"""
        # 原数据库不含读数来源，记录可能来自界面或成功回执。不能一律写成领后实测。
        prefix=f"{_date(self.stamp)} {self.origin} {self.value}/{MAX_ENERGY}"
        if self.pending:
            return prefix+" · 等待领取结果" if self.by_receipt else "等待游戏当前精力读数"
        if now<self.stamp:
            return prefix+" · 本机时钟异常，请重读精力"
        value,left=self.projection(now)
        parts=[f"预计 {value}/{MAX_ENERGY} · {self._countdown(value,left)}    {prefix}"]
        # 如果计划目标与下一份恰好相同，就用一行同时表达两个含义。
        # 仅当日固定余项有恢复目标。上个游戏日的记录仍可看回满时间，但不能冒充今天的新安排。
        need=self.need if day(now)==day(self.stamp) else 0
        minimum=self.reserve+COST
        if minimum<=MAX_ENERGY:
            title="普通本一份及剩余计划" if need==minimum else "普通本一份"
            parts.append(f"{title}（含保留 {self.reserve}）"+self._estimate(minimum,now))
        if need and need!=minimum:
            parts.append(f"余下计划需 {need} 点 · "+self._estimate(need,now))
        if value<MAX_ENERGY:
            parts.append("回满 "+self._estimate(MAX_ENERGY,now))
        if self.need and not need:
            parts.append("上个游戏日的余项已过期")
        elif need and self.crosses_reset(need):
            parts.append("最迟会跨过凌晨 4 点，届时重新核对活跃")
        return "\n".join(parts)


@dataclass(frozen=True)
class Daily:
    """每个账号只保留最近游戏日的活跃档位、漫游消耗任务实读进度和助手核账总额。"""
    stamp:int
    meter:footprints.Meter|None=None
    progress:int|None=None
    spent:int=0

    def __post_init__(self):
        """校验数据库和页面传入的数值，未读到的档位或消耗任务不能当作零。"""
        if (type(self.stamp) is not int or not 0<self.stamp<4102444800
                or type(self.spent) is not int or self.spent<0 or self.spent%COST
                or self.progress is not None and (type(self.progress) is not int or not 0<=self.progress<=150)):
            raise ValueError("当日消耗记录异常")
        if self.meter is not None:
            # 分身和本机使用同一份校验，五档全开后仍保留游戏继续累积的真实分数。
            footprints.checked_meter(self.meter)

    def usage(self):
        """分开展示助手核账总额和漫游任务进度。后者封顶 150，不能与前者相加。"""
        progress="—" if self.progress is None else str(self.progress)
        return f"今日助手消耗 {self.spent} 点    ·    漫游上次可见 {progress}/150"


class ReadBalanceAgain(RuntimeError):
    """旧读数不可再用。普通读数只在原页按剩余次数重取，不能据此重复导航或发送消费。"""
