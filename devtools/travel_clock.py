"""空闲行程按账号保存最近读数。刷新以游戏内余额为准，不从余额差反推出消费。"""
from dataclasses import dataclass
import time

from devtools import energy_clock as ec, receipts


# 咖啡和红藤的票据上限为 300。恢复间隔独立于精力，显示的是预计时间，不能用于放行开局。
CAPACITY=300
# 空闲行程每天自然恢复 60 点，按 24 分钟 1 点独立估算。满额后重启计时，未校准的首点允许有误差。
PERIOD=24*60


@dataclass(frozen=True)
class Reading:
    """保存本机实读时间、行程、恢复起点、当日确认花费和最后一笔已结算的行程记录。"""
    stamp:int
    value:int
    anchor:int
    spent:int=0
    last:int=0

    def __post_init__(self):
        """检查时钟、数值和范围。只接受整数和秒级观测时间，拒绝损坏的记录。"""
        if (any(type(n) is not int for n in (self.stamp,self.value,self.anchor,self.spent,self.last))
                or not 0<self.stamp<4102444800 or not 0<=self.value<=CAPACITY
                or not 0<=self.stamp-self.anchor<PERIOD or self.spent<0 or self.last<0):
            raise ValueError("行程记录异常，请重新核对")

    def projection(self,now):
        """按原观测点计算当前估值和下一点剩余秒数，时钟回退时隐藏，不超出游戏上限。"""
        if now<self.stamp:
            return None,None
        gain,part=divmod(now-self.anchor,PERIOD)
        amount=min(CAPACITY,self.value+gain)
        return amount,PERIOD-part if amount<CAPACITY else None

    def full_at(self):
        """返回按整数实读保守推算的回满时刻。首点可能提前，不推算溢出。"""
        return self.anchor+(CAPACITY-self.value)*PERIOD

    def describe(self,now):
        """给周常页一条该号的观测、预计回满时间和本机当日实付说明。"""
        value,left=self.projection(now)
        if value is None:
            return "行程时钟待核对"
        spent=self.spent if ec.day(now)==ec.day(self.stamp) else 0
        eta="已满" if left is None else "约 "+ec._date(self.full_at())+" 回满"
        return f"预计行程 {value}/300  ·  {eta}  ·  今日助手已用 {spent} 点"


def load(book,key):
    """读取当前匿名账号的一行记录。旧库没有新表时直接返回空，不因打开界面而建表。"""
    if not key or key in ec.MANUAL:
        return None
    ec.verify_slot(ec.AUTO,key)
    if not book.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='travel_clock'").fetchone():
        return None
    row=book.db.execute("SELECT stamp,balance,anchor,spent,last FROM travel_clock WHERE profile=?",(key,)).fetchone()
    return Reading(*row) if row else None


def snapshot(book,keys):
    """只展示同号最近的行程时钟，旧收据不会把实读值遮住。"""
    return {key:(load(book,key),False) for key in keys if key and key not in ec.MANUAL}


def publish(ctx,owner):
    """给界面发送已提交的匿名归属，界面只读本机记录，不在工作线程中操作 Tk。"""
    update=vars(ctx).get("on_update")
    if update is not None:
        update("travel",owner)


def save(ctx,owner,value,*,ticket=None,next_at=None):
    """写入已核号的实读余额。带票据时先核对本次扣款和待结凭据，只累计一笔已确认消费。"""
    session=vars(ctx).get("energy_session")
    if not session or session.profile!=ec.AUTO or not owner or session.key!=owner:
        raise RuntimeError("行程归属不明确，未改动记录")
    ec.verify_slot(ec.AUTO,owner)
    if type(value) is not int or not 0<=value<=CAPACITY:
        raise ValueError("空闲行程读数不完整")
    if ticket is not None:
        if (ticket.owner!=owner or ticket.name not in receipts.TRAVEL or ticket not in ctx.ledger.pending()
                or ctx.ledger.owner!=owner or vars(ctx).get("_payment") is not ticket
                or vars(ctx).get("_sent") is not True):
            raise RuntimeError("行程消费未对上本次回执，保留原记录")
        ticket.validate("settled",value)
    ctx.check()
    book=session.book
    now=int(time.time())
    with book.observation():
        old=load(book,owner)
        if old and old.stamp>now:
            raise RuntimeError("本机时间早于上次行程记录，请先核对")
        spent=old.spent if old and ec.day(old.stamp)==ec.day(now) else 0
        last=old.last if old else 0
        # 只沿用能由前一条记录解释的恢复进度。实际数字变化、满额重新开始消费时重新起算。
        before=ticket.before if ticket else value
        prior,left=old.projection(now) if old else (None,None)
        if ticket and ticket.name in receipts.COFFEE:
            # 只有本轮真实按下领取、确认了双帧到账和自然恢复后才采用游戏余额。收据金额仍按原单价。
            actual=vars(ctx).get("_coffee_result")
            if (vars(ctx).get("_coffee_delivered") is not ticket or ctx.phase!="coffee_balance"
                    or actual not in (value,value+1) or actual==value+1 and prior!=before+1):
                raise RuntimeError("本局没有读清行程结果，未重复点击")
            before+=actual-value
            value=actual
        anchor=now-(PERIOD-left) if prior==before and left is not None else now
        if next_at is not None:
            # 仅行程补充页的两只时钟通过交叉校验后才使用秒级锚点，转场跨点则等下次实读。
            if ticket is not None or type(next_at) is not int or not 0<next_at-now<=PERIOD:
                raise RuntimeError("行程恢复时间正在变化，未写入校准")
            anchor=next_at-PERIOD
        if ticket is not None:
            if ticket.stamp<=last:
                raise RuntimeError("这笔行程已记录或时钟发生变化，停止重复记账")
            last=ticket.stamp
            if ec.day(last//1_000_000_000)==ec.day(now):
                spent+=ticket.cost
            # 从满额起扣，第一点从付费时开始计，不能从返回列表的时刻重新计时。
            paid_at=last//1_000_000_000
            if before==CAPACITY and 0<=now-paid_at<PERIOD:
                anchor=paid_at
        row=Reading(now,value,anchor,spent,last)
        book.note(owner,now,login=True)
        book.db.execute("INSERT OR REPLACE INTO travel_clock VALUES(?,?,?,?,?,?)",
                        (owner,row.stamp,row.value,row.anchor,row.spent,row.last))
    if ticket is None:
        publish(ctx,owner)


def observe(ctx,value):
    """只在已有任务看到完整的行程读数后尝试同步，未识别自动账号不得借用上次记录。"""
    session=vars(ctx).get("energy_session")
    if value is None or not session or session.profile!=ec.AUTO:
        return False
    epoch=ctx.focus_epoch
    owner=session._free_owner(ctx)
    if not owner or epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
        return False
    save(ctx,owner,value)
    return True


# 国服 1920×1080 营业列表右上白色行程票中心。右侧加号位于 1739，不能点到补充。
ICON=(1605,61)


def icon_visible(ctx,frame):
    """核实当前是玩家主动更新的日常营业列表，图标、余额、报价和当前页签须与前次完全一致。"""
    import barista
    import vision
    quote=vars(ctx).get("_travel_quote")
    if ctx.task_id!="travel_read" or ctx.paid or not quote or vars(ctx).get("_payment"):
        return False
    vision.check_timed_panel(frame)
    return bool(barista.menu_label(frame) and barista.daily_quote(frame)==quote
                and barista.inspect_levels(frame) and frame[40:83,1585:1623].std()>40)


# 补充页的取消位与精力页相同。仅核实标题和倒计时，永远不以确认或资源图标作为返回。
CANCEL=(789,763)
_TITLE=(481,270,656,315)
_BACK=(751,741,824,785)
_ACCEPT=(1093,741,1168,786)
_TIME=((839,681,925,710),(1066,681,1153,710))
_BALANCE=((1637,41,1732,83),(1636,43,1733,82))


def cancel_visible(frame):
    """复核行程弹窗以及两侧按钮，确保左侧清晰标为取消。返回是否允许点左侧。"""
    import vision
    rows=vision.words_at(frame,_TITLE,_BACK,_ACCEPT)
    # 两字按钮的实测分数约为 0.67，同时要求六字标题、左右按钮的文案、次序和位置都吻合。
    return (len(rows)==3 and rows[0][1]>=.78 and min(rows[1][1],rows[2][1])>=.60
            and [v for v,q in rows]==["空闲行程补充","取消","确认"])


def timers(frame):
    """从行程弹窗双读余额和两只时钟。只接受回满秒数与下一点相差整数个恢复周期的结果。"""
    import barista
    import vision
    rows=vision.words_at(frame,*_BALANCE,*_TIME)
    value=barista._funds(rows[:2])
    if value is None or value>=CAPACITY or len(rows)!=4:
        return None
    pair=ec.recovery_pair(rows[2:],value,CAPACITY,PERIOD)
    return (value,*pair) if pair else None


def calibrate(ctx,first):
    """在本人点更新后记录真实首点秒数，离开时只点已连续复核的取消。返回已核实的余额。"""
    import barista
    import vision
    previous=None
    sample=None
    # 倒计时、余额和身份必须属于同一段连续前台。每组只用相邻两帧，不能将前一组的数字拼入新组。
    epoch=ctx.focus_epoch
    stamp=0
    frame=None
    for frame in vision.pairs(ctx,initial=first):
        if ctx.focus_epoch!=epoch or ctx.focus_pending.is_set():
            raise RuntimeError("行程页已切换，不用旧倒计时校准")
        if frame is None or not cancel_visible(frame):
            previous=None
            continue
        stamp=int(time.time())
        sample=timers(frame)
        if sample and previous and previous[0]==sample[0] and 0<=previous[1]-sample[1]<=2:
            break
        previous=sample
    else:
        sample=None
        sample=None
    # 不借前一帧的取消按钮。最后一张没读清时，只补认同一行程弹窗。
    if frame is None or not cancel_visible(frame):
        frame=vision.require_view(ctx,cancel_visible,"行程补充页")
    session=ctx.energy_session
    owner=session.verify_account(ctx)
    if epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
        raise RuntimeError("行程页已切换，不用旧倒计时校准")
    if sample and stamp+sample[1]<=int(time.time())+1:
        # 上次取样恰在自然恢复的最后一秒。过期时钟仅供丢弃，绝不靠推算给账号增加行程。
        sample=None
        for number in range(1,vision.MAX_RETRIES+1):
            vision.wait_retry(ctx,number)
            previous=None
            for current in vision.samples(ctx,attempts=2,pause=.10,notify_after=2,observe_only=True):
                if (current is None or ctx.frame_epoch!=epoch or ctx.focus_epoch!=epoch
                        or not cancel_visible(current)):
                    break
                candidate=timers(current)
                stamp=int(time.time())
                if candidate and previous and previous[0]==candidate[0] and 0<=previous[1]-candidate[1]<=2:
                    sample=candidate
                previous=candidate
            if ctx.focus_epoch!=epoch or session.verify_account(ctx)!=owner or ctx.focus_pending.is_set():
                raise RuntimeError("行程页已切换，不使用旧倒计时")
            if sample and stamp+sample[1]>int(time.time())+1:
                break
            sample=None
    if sample:
        value,left,full=sample
        save(ctx,owner,value,next_at=stamp+left)
        ctx.log(f"空闲行程 {value}/300，下一点 {left} 秒，回满 {full} 秒 · 每 24 分钟恢复 1 点")
    if epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
        raise RuntimeError("行程校准时发生切窗，请核对当前页")
    ctx.phase="travel_cancel"
    vision.require_view(ctx,cancel_visible,"行程页左侧取消")
    if epoch!=ctx.focus_epoch or session.verify_account(ctx)!=owner:
        raise RuntimeError("行程页切换了窗口或账号，未按下取消")
    ctx.click(*CANCEL)
    def listing_balance(frame):
        """从同一张日常营业列表读取行程，不能用弹窗淡出下的单一余额。"""
        if barista.menu_label(frame) and (quote:=barista.daily_quote(frame)) and barista.inspect_levels(frame):
            return quote[1]
        return None
    amount=vision.steady_value(ctx,listing_balance,pause=.12)
    if amount is None:
        raise RuntimeError("行程页已点取消，等待工坊列表，请检查游戏窗口")
    if session.verify_account(ctx)!=owner or epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
        raise RuntimeError("退出行程页后账号或窗口有变化")
    if not sample or amount!=sample[0]:
        save(ctx,owner,amount)
        ctx.log("已更新行程余额，下次恢复时间暂按整段估算")
    return amount


def leave_listing(ctx,initial=None):
    """给行程和体力刷新共用的回城步骤。只从核清的空闲列表退出，返回城市页和同帧画面。"""
    from devtools import affairs,coffee_targets
    if (ctx.task_id not in ("energy_read","travel_read") or ctx.paid or not ctx.energy_session
            or ctx.energy_session.profile!=ec.AUTO or any(vars(ctx).get(k) for k in
            ("_payment","cost_token","coffee_ticket","_reward_opened","_committing"))):
        raise RuntimeError("当前不在独立刷新步骤，保留原页")
    # 只在本次没有未完成动作、原账号仍一致且已回到空闲列表时才离开。
    # 记下离开列表前的实读账号。回到城市后重新核对，不能凭上次档案或在途识别结果替代。
    owner=ctx.energy_session.verify_account(ctx)
    ledger=vars(ctx).get("ledger")
    if ledger and any(t.name in receipts.TRAVEL for t in ledger.pending()):
        raise RuntimeError("本次操作还在等结果，未离开工坊")
    # 工坊运行中、订单、领奖、补充页和未知弹窗都不能通过列表的双帧核验。
    action,button,data=affairs.wait(ctx,("coffee_back",),initial=initial)
    ctx.log("已核对空闲营业列表，返回城市")
    affairs.send(ctx,action,button,data)
    page,frame=coffee_targets.return_city(ctx)
    ctx.check()
    if ctx.energy_session.verify_account(ctx)!=owner:
        raise RuntimeError("返回后账号变化，未继续")
    ctx.log("已回到城市，可继续下一项")
    return page,frame


def inspect(ctx):
    """按玩家要求到咖啡工坊核对行程和恢复时间。不制作、不领取、不补充，返回实读摘要。"""
    from devtools import activities
    if not ctx.energy_session or ctx.energy_session.profile!=ec.AUTO or ctx.task_id!="travel_read" or ctx.paid:
        raise RuntimeError("请选自动识别账号后更新行程")
    import vision
    # 已在弹窗也可能暂时缺一个字。先排除暗场，疑似补充页只在原地找取消。
    frame=vision.require_view(ctx,lambda current:True,"行程起点")
    if not cancel_visible(frame):
        hints=vision.words_at(frame,_TITLE,_BACK,_ACCEPT)
        if any(text in ("空闲行程补充","取消","确认") for text,_ in hints):
            frame=vision.require_view(ctx,cancel_visible,"行程补充弹窗")
    if not cancel_visible(frame):
        view,_=activities.prepare(ctx,"coffee")
        if view.tag!="营业列表" or not view.quote:
            raise RuntimeError("列表行程没有读清，请重新核对")
        quote=view.quote
        if not observe(ctx,quote[1]):
            raise RuntimeError("未核实当前账号，未记录行程")
        if quote[1]==CAPACITY:
            leave_listing(ctx)
            return "空闲行程 300/300，已满，已回城"
        ctx.phase="travel_info"
        ctx._travel_quote=quote
        try:
            # 入口仍须原营业列表、相同报价与余额，目标仅为行程票图标。等待期间不切关或开局。
            vision.require_view(ctx,lambda current:icon_visible(ctx,current),"营业列表行程图标",attempts=6)
            ctx.energy_session.verify_account(ctx)
            ctx.click(*ICON)
            ctx.wait(.35)
        finally:
            ctx._travel_quote=None
        frame=vision.observe(ctx)
    value=calibrate(ctx,frame)
    # 不能把下次任务留在营业列表。这里只退出核对过的空闲列表，不结束正在经营的关卡。
    leave_listing(ctx)
    return f"空闲行程 {value}/300 · 已回城，未使用行程"
