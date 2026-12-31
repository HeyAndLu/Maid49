"""空闲行程按账号保存最近读数。刷新以游戏内余额为准，不从余额差反推出消费。"""
from modules.management import frame_value
from modules.management.energy import panel_click
from modules.control.vision import position
from modules.recovery import clicks, incidents, retrying
from dataclasses import dataclass, replace
from math import nextafter
import re
import time

from modules.management.resources import energy_clock as ec
from modules.management.resources import receipts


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
        return f"预计行程 {value}/300  ·  {eta}  ·  今日记录扣点 {spent}（咖啡不再计入）"


def load(book,key):
    """读取当前档案的一行记录。旧库没有新表时直接返回空，不因打开界面而建表。"""
    if not key or key in ec.MANUAL:
        return None
    ec.verify_slot(book.profile,key)
    if not book.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='travel_clock'").fetchone():
        return None
    row=book.db.execute("SELECT stamp,balance,anchor,spent,last FROM travel_clock WHERE profile=?",(key,)).fetchone()
    return Reading(*row) if row else None


def _invalid(book,key):
    """只读旧版数据库时不建表。失效位不含营业余额、金额、时间或票号。"""
    if not book.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='travel_refresh'").fetchone():
        return False
    row=book.db.execute("SELECT stale FROM travel_refresh WHERE profile=?",(book._slot(key),)).fetchone()
    if row and row[0] not in (0,1):
        raise ValueError("行程时钟状态异常")
    return bool(row and row[0])


def snapshot(book,keys):
    """主端、分身和重新打开的界面都从本机同一匿名时钟读取是否待刷新。"""
    return {key:((None,True) if _invalid(book,key) else (load(book,key),False))
            for key in keys if key and key not in ec.MANUAL}


def invalidate_coffee(ctx,ticket):
    """原票和实读已核实，提交后由 receipts 立即结清。只停用既有时钟，绝不保存咖啡流水。"""
    book=ctx.energy_session.book
    frame=ctx._frame
    if ticket.name not in receipts.COFFEE or book._observing or not receipts._payment_current(ctx,ticket,frame):
        raise RuntimeError("本次咖啡行程核销无对应的原票")
    with book.observation():
        book.db.execute("""INSERT OR REPLACE INTO travel_refresh(profile,stale)
                           SELECT profile,1 FROM travel_clock WHERE profile=?""",(book._slot(ticket.owner),))
        ctx._check_stop()
        receipts.check_day(ctx,ticket)
        if not receipts._payment_current(ctx,ticket,frame):
            raise RuntimeError("本次营业回执或原窗口已变化，保留待核")


def publish(ctx,owner):
    """给界面发送已提交的匿名归属，界面只读本机记录，不在工作线程中操作 Tk。"""
    update=vars(ctx).get("on_update")
    if update is not None:
        update("travel",owner)


def _coffee_scope(ctx):
    """营业、预览和日常咖啡只核实当前实读。本人单独更新行程仍可校准展示。"""
    state=vars(ctx)
    task=state.get("task_id")
    return (task in receipts.COFFEE or task in ("coffee_preview","peak_preview")
            or state.get("_daily_coffee") is not None or state.get("coffee_ticket") is not None)


def check_quote(ctx,ticket):
    """竞秘只预检原档案和时钟，移位撤销的报价不能刷新行程或清除咖啡后的待刷新标记。"""
    session=ctx.energy_session
    if (ticket.name not in receipts.VINE_COSTS or session.profile not in ec.TRACKED
            or not ticket.owner or ticket.owner!=session.key or ticket.owner!=ctx.ledger.owner):
        incidents.signal(ctx,"receipt",frame=ctx._frame)
        raise RuntimeError("未核实本次竞秘报价的行程归属")
    old=load(session.book,ticket.owner)
    if old and (old.stamp>int(time.time()) or ticket.stamp<=old.last):
        incidents.signal(ctx,"receipt",frame=ctx._frame)
        raise RuntimeError("本机行程时间或原票有变化，未提交竞秘领取")
    ctx.check()


class _ExpiredReading(Exception):
    """原图或恢复秒已失效。先回滚，只由当前只读步骤决定是否补取。"""


def save(ctx,owner,value,*,ticket=None,next_at=None,source=None):
    """写入已核号的实读余额。指定 source 的只读刷新若已换帧，返回假，交调用处重新取证。"""
    session=vars(ctx).get("energy_session")
    if not session or session.profile not in ec.TRACKED or not owner or session.key!=owner:
        incidents.signal(ctx,"receipt")
        raise RuntimeError("行程归属不明确，未改动记录")
    ec.verify_slot(session.profile,owner)
    if type(value) is not int or not 0<=value<=CAPACITY:
        incidents.signal(ctx,"receipt")
        raise ValueError("空闲行程读数不完整")
    if ticket is None and _coffee_scope(ctx):
        # 营业中的报价、失败页和列表余额只供当下使用。不要加载旧时钟、写入缓存或刷新预测。
        ctx.check()
        return
    if ticket is not None:
        # 咖啡付款由 receipts.finish 按领前、到账原值在本次执行器内结清，不走个人时钟。
        if (ticket.owner!=owner or ticket.name not in receipts.VINE_COSTS
                or not any(item is ticket for item in ctx.ledger.pending())
                or ctx.ledger.owner!=owner or vars(ctx).get("_payment") is not ticket
                or vars(ctx).get("_sent") is not True):
            incidents.signal(ctx,"receipt",pending=True)
            raise RuntimeError("行程消费未对上本次回执，保留原记录")
        try:
            ticket.validate("settled",value)
        except (RuntimeError,ValueError) as error:
            clicks.failed(ctx,"receipt",error=error,pending=True)
            raise
    frame=ctx._frame
    game,epoch,step=ctx.game,ctx.focus_epoch,(ctx.task_id,ctx.phase,ctx.delivered)
    ctx.check()
    book=session.book
    if ticket is not None and (book._observing or not receipts._payment_current(ctx,ticket,frame)):
        raise RuntimeError("本次竞秘回执与原窗口或账号不符，保留待核")
    now=int(time.time())

    def check_source():
        # BEGIN IMMEDIATE 可能等锁。锁内只检查急停和本次读数的归属，不等待切回或取图。
        ctx._check_stop()
        if (session is not ctx.energy_session or owner!=session.key or book is not session.book
                or step!=(ctx.task_id,ctx.phase,ctx.delivered)):
            raise RuntimeError("行程实读归属或步骤已变化，未改动记录")
        current=int(time.time())
        if (source is None or source is not frame or source is not ctx._frame or ctx.game is not game
                or epoch!=ctx.focus_epoch or epoch!=ctx.frame_epoch or ctx.focus_pending.is_set()
                or ec.day(current)!=ec.day(now) or type(next_at) is int and next_at<=current):
            raise _ExpiredReading

    def write():
        old=load(book,owner)
        if old and old.stamp>now:
            incidents.signal(ctx,"receipt")
            raise RuntimeError("本机时间早于上次行程记录，请先核对")
        spent=old.spent if old and ec.day(old.stamp)==ec.day(now) else 0
        last=old.last if old else 0
        # 只沿用能由前一条记录解释的恢复进度。实际数字变化、满额重新开始消费时重新起算。
        before=ticket.before if ticket else value
        prior,left=old.projection(now) if old and not _invalid(book,owner) else (None,None)
        anchor=now-(PERIOD-left) if prior==before and left is not None else now
        if next_at is not None:
            # 仅行程补充页的两只时钟通过交叉校验后才使用秒级锚点，转场跨点则等下次实读。
            if ticket is not None or type(next_at) is not int or not 0<next_at-now<=PERIOD:
                incidents.signal(ctx,"receipt")
                raise RuntimeError("行程恢复时间正在变化，未写入校准")
            anchor=next_at-PERIOD
        if ticket is not None:
            if ticket.stamp<=last:
                incidents.signal(ctx,"receipt",pending=True)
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
        book.db.execute("UPDATE travel_refresh SET stale=0 WHERE profile=?",(owner,))
        if ticket is not None:
            ctx._check_stop()
            receipts.check_day(ctx,ticket)
            if not receipts._payment_current(ctx,ticket,frame):
                raise RuntimeError("提交前竞秘原票或送达信息已变化，保留待核")
    try:
        with book.observation():
            if ticket is None:
                check_source()
            write()
            if ticket is None:
                check_source()
    except _ExpiredReading:
        incidents.signal(ctx,"read",frame=source)
        return False
    if ticket is None:
        publish(ctx,owner)
    return True


def observe(ctx,value):
    """核对本次账号及实读。营业仅核实，独立更新等其他入口保留原展示同步。"""
    session=vars(ctx).get("energy_session")
    if value is None or not session or session.profile not in ec.TRACKED:
        return False
    frame,epoch=ctx._frame,ctx.focus_epoch
    owner=session._free_owner(ctx)
    if not owner or frame is None or frame is not ctx._frame or epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
        incidents.signal(ctx,"uid_blank" if not owner else "read",frame=frame)
        return False
    return save(ctx,owner,value,source=frame) is not False


def _same_selection(view,fresh):
    """只核对空闲列表的原高亮行和右侧同名详情。其他关卡的星数不参与手动校时。"""
    return bool(fresh and fresh.tag==view.tag=="营业列表" and fresh.button is None
                and type(fresh.selected) is int and fresh.selected==view.selected
                and 0<=fresh.selected<min(len(view.levels),len(fresh.levels))
                and fresh.level_name and fresh.level_name==view.level_name)


def _same_listing(view,fresh):
    """只读时也要核实同关同价。余额只认新图，不要求与旧值相等。"""
    return bool(_same_selection(view,fresh) and fresh.quote and view.quote
                and fresh.quote[0]==view.quote[0] and receipts.valid_price(fresh.quote[0]))


def _observe_listing(ctx,view,frame):
    """主动更新行程时核对原号。核号期间只发生平移则重读原列表、原选中项和当前余额。"""
    from modules.session.navigation import activities
    from modules.control.vision import vision
    game,epoch,sent=ctx.game,ctx.focus_epoch,ctx.delivered
    session=ctx.energy_session
    owner=session._free_owner(ctx)
    if not owner or session.key!=owner:
        incidents.signal(ctx,"uid")
        raise RuntimeError("未核实当前账号，未记录行程")
    def same():
        return (ctx.task_id=="travel_read" and not ctx.paid and ctx.delivered==sent
                and session is ctx.energy_session and owner==session.key and ctx.same_read_scope(game,epoch)
                and not vars(ctx).get("_payment") and not ctx.focus_pending.is_set())

    if not same():
        raise retrying.FrameChanged("核对行程时任务或原窗口变化，未操作")
    if (frame is ctx._frame and ctx.focus_epoch==epoch and ctx.frame_epoch==epoch and ctx.game is game
            and save(ctx,owner,view.quote[1],source=frame)):
        return view
    incidents.signal(ctx,"read",frame=frame,expected="营业列表",sent_count=0)
    previous=None
    for sample in retrying.pairs(ctx,deadline=ctx.end):
        if sample is None:
            previous=None
            continue
        if not same() or not ctx.same_window_after_shift(game,epoch):
            raise retrying.FrameChanged("行程补读时窗口、账号或任务变化，未操作")
        try:
            fresh=activities._view("coffee",vision.recognized(sample).safe(),sample)
        except vision.TimedOverlay as error:
            incidents.signal(ctx,"read",frame=sample,error=error,expected="营业列表")
            previous=None
            continue
        except RuntimeError as error:
            incidents.signal(ctx,"wrong_view",frame=sample,error=error,expected="营业列表")
            raise
        if not _same_listing(view,fresh):
            incidents.signal(ctx,"wrong_view",frame=sample,expected="营业列表",quote_read=False)
            previous=None
            continue
        ctx.check()
        if not same():
            raise retrying.FrameChanged("核对营业列表时原任务或账号变化，未操作")
        if sample is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
            previous=None
            continue
        if previous==(ctx.focus_epoch,fresh.quote):
            if save(ctx,owner,fresh.quote[1],source=sample):
                return fresh
        elif previous is not None:
            incidents.signal(ctx,"unstable",frame=sample,expected="营业列表")
        previous=(ctx.focus_epoch,fresh.quote) if sample is ctx._frame else None
    raise retrying.FrameChanged("未重新核实原关、原单价及当前行程，未点击")


# 国服 1920×1080 营业列表右上白色行程票中心。右侧加号位于 1739，不能点到补充。
ICON=(1605,61)


def icon_point(ctx,frame,*,details=None,requested=None):
    """只认手工更新中的原营业列表和真实票心。原单价仍须一致，余额以当前 /300 实读为准。"""
    from modules.coffee import barista, coffee_modes
    from modules.control.vision import vision
    quote=vars(ctx).get("_travel_quote")
    listing=vars(ctx).get("_travel_listing")
    if ctx.task_id!="travel_read" or ctx.paid or not quote or not listing or vars(ctx).get("_payment"):
        return None
    vision.require_frame(frame)
    view,game,epoch=listing
    levels,selected=view.levels,view.selected
    if (not levels or selected is None or not ctx.same_window_after_shift(game,epoch)
            or not barista.menu_label(frame)):
        return None
    latest,issue,center=coffee_modes.daily_with_point(frame)
    if details is not None:
        details.update(title=True,ticket=issue in ("wallet","digits","ok"),
                       wallet=issue in ("digits","ok"),quote=latest is not None)
    if (not latest or latest[0]!=quote[0] or not receipts.valid_price(latest[0])
            or type(latest[1]) is not int or not 0<=latest[1]<=CAPACITY):
        return None
    if game is not ctx.game or epoch!=ctx.focus_epoch:
        # 在第二次核号或操作前移动，也要补齐当前高亮行和右侧详情，不拿相邻同价关代替。
        from modules.session.navigation import activities
        fresh=activities._view("coffee",vision.recognized(frame).safe(),frame)
        if not _same_listing(view,fresh) or fresh.quote!=latest:
            return None
        if frame is ctx._frame and ctx.frame_epoch==ctx.focus_epoch:
            ctx._travel_listing=(fresh,ctx.game,ctx.focus_epoch)
    # highlighted 会按当前网格核行。不能把旧星数变化误作高亮缺读，进而漏掉明确的换行。
    current=barista.highlighted(frame,barista.inspect_levels(frame))
    if current is not None and current!=selected:
        return None
    # 这里只读行程。高亮暂缺时由完整营业标题、同价和唯一大小纸券互证，不操作任何关卡。
    if center is None or requested is None:
        return center
    # 已通过本帧唯一大票和 46×46 完整模板。只取其中央一半的实心区域，不含右侧加号。
    return requested if all(abs(a-b)*4<46 for a,b in zip(requested,center)) else None


def icon_visible(ctx,frame):
    return icon_point(ctx,frame) is not None


# 补充页的取消位与精力页相同。仅核实标题和倒计时，永远不以确认或资源图标作为返回。
CANCEL=(789,763)
_TITLE=(481,270,656,315)
_BACK=(751,741,824,785)
_ACCEPT=(1093,741,1168,786)
_TIME=((839,681,925,710),(1066,681,1153,710))
_BALANCE=((1637,41,1732,83),(1636,43,1733,82))


def _cancel_control(frame,*,visible_only=False,requested=None):
    """只接受行程标题、取消和确认原文。每个目标各自重定位，落点只取真实左键文字。"""
    from modules.control.vision import vision
    names=("空闲行程补充","取消","确认")
    boxes=(_TITLE,_BACK,_ACCEPT)
    fast=vision.words_at(frame,*boxes) if visible_only else ()
    # 判页允许沿用原批量快读。准备输入时始终走下方文字实测，不能从取样框生成一个坐标。
    if (visible_only and len(fast)==3 and tuple(text for text,_ in fast)==names
            and all(vision.PAGE_SCORE<score<=1 for _,score in fast)):
        return True
    hint=any(text in names or "行程补充" in text or "空闲行程" in text for text,_ in fast)
    # 两按钮相距 344。扩展带有交叠，必须保留完整框、原文和左右次序。
    # 边界上的文字还需要笔画留白，中心仍由 position.inside 限定，额外上下文不能作为落点。
    # 两侧扩区重叠时，一枚控件在另一侧分片中可能只剩半个字。合并取景，
    # 仍按两侧各自的原始范围和实际边框判归属，不在平移后再次扩大。
    title_area,left_area,right_area=(vision.text_area(box) for box in boxes)
    buttons=(left_area[0],min(left_area[1],right_area[1]),right_area[2],max(left_area[3],right_area[3]))
    page=vision.sections(frame,(title_area,buttons))
    found=[]
    minimum=nextafter(vision.PAGE_SCORE,1.)
    for name,region in zip(names,boxes):
        nearby=[item for item in page.labels if item.bounds and position.inside(item.x,item.y,region)]
        labels=[item for item in nearby if item.text==name]
        # 仅标题可据相近字形请求补读。两枚操作键只复读低分原文，绝不把其他动作猜成取消。
        if not labels and name==names[0]:
            for item in nearby:
                if "空闲行程" in item.text or "行程补充" in item.text:
                    hint=True
                other=vision.ocr_review.measured(frame,item,(name,),minimum=minimum)
                if other.text==name:
                    labels.append(other)
        if labels:
            hint=True
        if len(labels)>1:
            return None
        if not labels or not labels[0].bounds:
            found.append(None)
            continue
        label=vision.ocr_review.measured(frame,labels[0],(name,),minimum=minimum)
        l,t,r,b=label.bounds
        x,y,u,v=title_area if name==names[0] else buttons
        if not (x<l<r<u and y<t<b<v):
            return None
        if label.text!=name or not vision.PAGE_SCORE<label.confidence<=1:
            return None
        found.append(label)
    if any(item is None for item in found):
        return None if hint else False
    title,cancel,accept=found
    # 文字框的留白可能相碰。两字心必须各自独立，确认框从左缘起整列都不能成为取消落点。
    if (title.y>=min(cancel.y,accept.y) or cancel.x>=accept.bounds[0]
            or accept.x<cancel.bounds[2]):
        return None
    # 扩区可能带到其它栏目。只把落在本行任一真实按钮上的矛盾操作字样视作动作冲突。
    for item in page.labels:
        if item.text not in ("购买","兑换","确定","确认使用","确定消耗","使用道具"):
            continue
        if any(l<=item.x<=r and t<=item.y<=b for l,t,r,b in (cancel.bounds,accept.bounds)):
            return None
    if requested is not None:
        l,t,r,b=cancel.bounds
        return requested if l<=requested[0]<min(r,accept.bounds[0]) and t<=requested[1]<b else None
    return cancel.x,cancel.y


@frame_value
def _visible_cancel(frame):
    return _cancel_control(frame,visible_only=True)


def _cancel_state(frame):
    """真为完整弹窗，空为需要补读，假表示未见弹窗线索。"""
    result=_visible_cancel(frame)
    return True if result else result


@frame_value
def _measured_cancel(frame):
    return _cancel_control(frame) or None


def cancel_point(frame,*,requested=None):
    """只返回本帧实测左侧取消坐标，没有许可时返回空。"""
    if requested is None:
        return _measured_cancel(frame)
    return _cancel_control(frame,requested=requested) or None


def cancel_visible(frame):
    return _cancel_state(frame) is True


_CLOCK=re.compile(r"[0-9]{2,3}[:：][0-5][0-9][:：][0-5][0-9]")
_WALLET=re.compile(r"(0|[1-9][0-9]{0,2})/(240|300)")
_BALANCE_WIDE=((1627,37,1731,87),(1632,40,1733,85))


def _listing_amount(frame,original=None):
    """独立刷新只取实测余额。无纸券时不能生成报价或坐标，仍须在同图核清关卡列表和详情。"""
    from modules.control.vision import vision
    from modules.session.navigation import activities
    page=vision.recognized(frame).safe()
    if page.blocking_notice():
        return None
    fresh=activities._view("coffee",page,frame)
    if not fresh or fresh.tag!="营业列表" or fresh.selected is None or not fresh.level_name:
        return None
    if original is not None:
        if not _same_selection(original,fresh):
            return None
        if fresh.quote and original.quote and not _same_listing(original,fresh):
            return None
    if fresh.quote:
        return fresh.quote[1]
    # 价格和大票都不作余额来源。先读完整分式，再排除其他分母、前导零及越界值。
    raw=vision.local_value(frame,_BALANCE_WIDE,r"[0-9]+[/／][0-9]+",min_score=.71,
                           require_bounds=True,meter_icon=True)
    match=_WALLET.fullmatch(raw.replace("／","/")) if raw else None
    return int(match[1]) if match and match[2]=="300" and int(match[1])<=CAPACITY else None


def _clock_pair(frame,value):
    """找两只真实时钟。左右搜索区域可重叠，同一行文字不能同时充当下一点和回满。"""
    from modules.control.vision import vision
    # 一次检测整个时钟带，避免重叠区同一文字被两次裁切成两个读数。
    area=vision.text_area((_TIME[0][0],_TIME[0][1],_TIME[1][2],_TIME[1][3]))
    clocks=[]
    uncertain=[]
    for label in vision.sections(frame,(area,)).labels:
        if not label.bounds:
            continue
        member=tuple(i for i,box in enumerate(_TIME) if position.inside(label.x,label.y,box))
        label=replace(label,text=vision.decimal_text(label.text))
        if not member or not re.fullmatch(r"[0-9:：]{7,10}",label.text) or not re.search("[:：]",label.text):
            continue
        l,t,r,b=label.bounds
        if not (area[0]<l<r<area[2] and area[1]<t<b<area[3]):
            if _CLOCK.fullmatch(label.text) and .72<=label.confidence<=1:
                return None
            continue
        if _CLOCK.fullmatch(label.text) and .72<=label.confidence<=1:
            clocks.append((member,label))
        else:
            uncertain.append((member,label))
    # 两只实测时钟齐全时不补读旁边的残字。只有缺项才让 v6 看这一帧疑似时间的原小框。
    if len(clocks)<2:
        for member,label in uncertain:
            text,score=vision.ocr_review.reconsider(frame,label.bounds,(label.text,label.confidence),
                                                    pattern=_CLOCK,minimum=.72)
            text=vision.decimal_text(text)
            if _CLOCK.fullmatch(label.text) and text.replace("：",":")!=label.text.replace("：",":"):
                return None
            if _CLOCK.fullmatch(text) and .72<=score<=1:
                clocks.append((member,replace(label,text=text,confidence=score)))
    if len(clocks)!=2:
        return None
    # 两只时钟的搜索带会相交。物理左栏是下一点，右栏是回满。
    # 同一时钟被识为两个不同字符串也不算两只，不能靠倒序试算选一个成立的组合。
    clocks.sort(key=lambda pair:pair[1].x)
    (first,left),(second,right)=clocks
    # 容纳检测框留白轻微交叠，不能有一个时钟覆盖另一只的中心。
    if 0 not in first or 1 not in second or left.x>=right.bounds[0] or right.x<left.bounds[2]:
        return None
    return ec.recovery_pair([(t.text,t.confidence) for t in (left,right)],value,CAPACITY,PERIOD)


def timers(frame,*,anchor=None):
    """只采本帧的 /300 和两个时钟。既不从历史补数字，也不按上次恢复时间筛选。"""
    from modules.control.vision import vision
    from modules.management.energy import energy
    # 若本帧已实测左键，时钟快读跟这块面板走。余额属于背后独立的右上栏。
    # 缺项仍从原 _TIME 搜完整范围，不能把同一偏移加两次。
    slots=_TIME
    if anchor is not None:
        moved=tuple(position.shift(box,anchor[0]-CANCEL[0],anchor[1]-CANCEL[1]) for box in _TIME)
        if all(moved):
            slots=moved
    rows=[(vision.decimal_text(text).replace("／","/"),q)
          for text,q in vision.words_at(frame,*_BALANCE,*slots)]
    seen={text for text,score in rows[:2] if .71<=score<=1 and _WALLET.fullmatch(text)}
    if any(not raw.endswith("/300") for raw in seen):
        return None
    # 独立行程更新保留实读时钟。不能拿两处裁切一致的短数当完整余额。
    text=vision.local_value(frame,_BALANCE_WIDE,_WALLET,min_score=.71,agree=2,require_bounds=True)
    if text is not None and not text.endswith("/300"):
        return None
    if text is None or len(seen)>1 or seen and text not in seen:
        # 只允许实测完整笔画证明旧框确实切掉了前缀，不能拿预期余额筛选识别结果。
        value=energy.located_balance(frame,_BALANCE,rows[:2],CAPACITY,.71,wide=_BALANCE_WIDE)
    else:
        value=int(text.split("/")[0])
    if value is None or not 0<=value<CAPACITY:
        return None
    pair=ec.recovery_pair(rows[2:],value,CAPACITY,PERIOD)
    if pair is None:
        pair=_clock_pair(frame,value)
    return (value,*pair) if pair else None


def calibrate(ctx,first):
    """在本人点更新后记录真实首点秒数，离开时只点已连续复核的取消。返回已核实的余额。"""
    from modules.coffee import barista
    session=ctx.energy_session
    previous=owner=None
    previous_at=None
    panel_seen=False
    # 倒计时、余额和身份必须属于同一段连续前台。每组只用相邻两帧，不能将前一组的数字拼入新组。
    game,epoch=ctx.game,ctx.focus_epoch
    for frame in retrying.pairs(ctx,initial=first,deadline=ctx.end):
        if not ctx.same_read_scope(game,epoch):
            raise RuntimeError("行程页已切换，不用旧倒计时校准")
        if ctx.game is not game or ctx.focus_epoch!=epoch:
            # 移动后整组重新观察，前一组的时钟、标题和控件均不能用于校准。
            game,epoch=ctx.game,ctx.focus_epoch
            previous=None
            panel_seen=False
        control=_visible_cancel(frame) if frame is not None and frame is ctx._frame else None
        if not control:
            if frame is not None:
                incidents.signal(ctx,"wrong_view",frame=frame)
            previous=None
            continue
        panel_seen=True
        observed_at=ctx.last_frame
        stamp=int(time.time()-(time.monotonic()-observed_at))
        sample=timers(frame,anchor=None if control is True else control)
        # 补读大范围文字会耗时。核对实际流逝的秒数，不能因两张图间隔超过两秒否定正常走秒。
        if (sample and previous and previous[0]==sample[0] and previous[1]>=sample[1]
                and abs(previous[1]-sample[1]-(observed_at-previous_at))<=2):
            current=session.verify_account(ctx)
            if not ctx.same_read_scope(game,epoch) or owner is not None and current!=owner:
                raise RuntimeError("行程页已切换，不使用旧倒计时")
            if ctx.game is not game or ctx.focus_epoch!=epoch or frame is not ctx._frame:
                previous=None
                continue
            owner=current
            if stamp+sample[1]>int(time.time())+1:
                break
            # 核号时刚好跨恢复秒，丢弃这组，只用本阶段剩下的补读轮次。
            incidents.signal(ctx,"read",frame=frame)
            previous=None
            continue
        if sample is None:
            incidents.signal(ctx,"read",frame=frame)
        elif previous is not None:
            incidents.signal(ctx,"unstable",frame=frame)
        previous=sample
        previous_at=observed_at
    else:
        sample=None
        if not panel_seen:
            raise retrying.FrameChanged("未确认行程补充页，未按下取消")
        # 时钟不可用时仍按原流程核号、重新核实取消。余额只从退出后的列表读取。
        owner=session.verify_account(ctx)
    if not ctx.same_read_scope(game,epoch):
        raise RuntimeError("行程页已切换，不用旧倒计时校准")
    if ctx.game is not game or epoch!=ctx.focus_epoch:
        sample=None
    if sample:
        value,left,full=sample
        if save(ctx,owner,value,next_at=stamp+left,source=frame):
            ctx.log(f"空闲行程 {value}/300，下一点 {left} 秒，回满 {full} 秒 · 每 24 分钟恢复 1 点")
        else:
            sample=None
    if not ctx.same_read_scope(game,epoch):
        raise RuntimeError("行程校准时发生切窗，请核对当前页")
    ctx.phase="travel_cancel"
    if session.verify_account(ctx)!=owner or not ctx.same_read_scope(game,epoch):
        incidents.signal(ctx,"wrong_view")
        raise RuntimeError("行程页切换了窗口或账号，未按下取消")
    # 核号可能消耗多帧。只用核号之后重新定位的按钮，不复用校准时出现过的坐标。
    point=None
    def ready_cancel(current):
        nonlocal point
        point=cancel_point(current)
        return point is not None
    source=retrying.require_view(ctx,ready_cancel,"行程页左侧取消")
    source_at=ctx.last_frame
    if not ctx.same_window_after_shift(game,epoch) or source is not ctx._frame:
        raise retrying.FrameChanged("定位取消时窗口发生变化，未使用原按钮")
    if ctx.game is not game or epoch!=ctx.focus_epoch:
        sample=None
    # 只有同一张补充页的原余额、标题和左右文字都能复核时才允许补按左侧取消。
    # 常规取消成功不需要额外查两只时钟。只有原窗未动且确实还在原弹窗才回查当时的原图。
    original=None
    checked=False
    basis=ctx.game,ctx.focus_epoch

    def unchanged(current):
        """核实同一弹窗的余额和实际走秒，沿用双帧时钟的两秒误差。"""
        nonlocal original,checked
        if ctx.game is not basis[0] or ctx.focus_epoch!=basis[1]:
            return False
        anchor=cancel_point(current)
        if anchor is None:
            return False
        if not checked:
            original=timers(source,anchor=point)
            checked=True
        if original is None:
            return False
        value=timers(current,anchor=anchor)
        elapsed=ctx.last_frame-source_at
        return bool(value and value[0]==original[0] and original[1]>=value[1]
                    and abs(original[1]-value[1]-elapsed)<=2)

    def listing_balance(frame):
        """只读已退出补充页的日常营业列表。完整报价缺失时只接受经整页复核的独立余额。"""
        if _cancel_state(frame) is not False or not barista.menu_label(frame):
            return None
        quote=barista.daily_quote(frame)
        return quote[1] if quote else _listing_amount(frame)
    returned,amount=panel_click.operate(ctx,point,source,kind="dismiss",original=unchanged,locate=cancel_point,
                                       result=listing_balance,owner=owner,known_balance=sample[0] if sample else None)
    if session.verify_account(ctx)!=owner or not ctx.same_read_scope(game,epoch):
        incidents.signal(ctx,"wrong_view")
        raise RuntimeError("退出行程页后账号或窗口有变化")
    def accept(current,value):
        if (current is None or current is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch
                or not ctx.same_window_after_shift(game,epoch) or session.key!=owner):
            return False
        if not sample or value!=sample[0]:
            if not save(ctx,owner,value,source=current):
                return False
            ctx.log("已更新行程余额，下次恢复时间暂按整段估算")
        return True

    if not accept(returned,amount):
        # 核号或写入前核窗时原列表帧已被撤销。只补读余额，不重新打开或取消弹窗。
        incidents.signal(ctx,"read",frame=returned,expected="营业列表")
        amount=retrying.steady_value(ctx,listing_balance,pause=.24)
        if amount is None or not accept(ctx._frame,amount):
            raise retrying.FrameChanged("退出行程页后实读余额未确认，未沿用旧值")
    return amount


def leave_listing(ctx,initial=None):
    """给行程和体力刷新共用的回城步骤。只从核清的空闲列表退出，返回城市页和同帧画面。"""
    from modules.session.navigation import affairs
    from modules.coffee import coffee_targets
    if (ctx.task_id not in ("energy_read","travel_read") or ctx.paid or not ctx.energy_session
            or ctx.energy_session.profile not in ec.TRACKED or any(vars(ctx).get(k) for k in
            ("_payment","cost_token","coffee_ticket","_reward_opened","_committing"))):
        incidents.signal(ctx,"blocked")
        raise RuntimeError("当前不在独立刷新步骤，保留原页")
    # 只在本次没有未完成动作、原账号仍一致且已回到空闲列表时才离开。
    # 记下离开列表前的实读账号。回到城市后重新核对，不能凭上次档案或在途识别结果替代。
    owner=ctx.energy_session.verify_account(ctx)
    receipts.require_settled(ctx)
    # 工坊运行中、订单、领奖、补充页和未知弹窗都不能通过列表的双帧核验。
    action,button,data=affairs.wait(ctx,("coffee_back",),initial=initial)
    ctx.log("已核对空闲营业列表，返回城市")
    affairs.send(ctx,action,button,data)
    page,frame=coffee_targets.return_city(ctx)
    ctx.check()
    if ctx.energy_session.verify_account(ctx)!=owner:
        incidents.signal(ctx,"uid")
        raise RuntimeError("返回后账号变化，未继续")
    ctx.log("已回到城市，可继续下一项")
    return page,frame


def inspect(ctx):
    """按玩家要求到咖啡工坊核对行程和恢复时间。不制作、不领取、不补充，返回实读摘要。"""
    from modules.session.navigation import activities
    if not ctx.energy_session or ctx.energy_session.profile not in ec.TRACKED or ctx.task_id!="travel_read" or ctx.paid:
        raise RuntimeError("请核对账号记录方式后更新行程")
    # 已在弹窗也可能暂时缺一个字。先排除暗场，疑似补充页只在原地找取消。
    frame=retrying.require_view(ctx,lambda current:True,"行程起点")
    in_panel=_cancel_state(frame)
    if in_panel is None:
        incidents.signal(ctx,"wrong_view",frame=frame)
        # 单个残字也可能来自过场。只有完整弹窗、无弹层主菜单或明确的空闲列表可以接回。
        from modules.session.preflight import arrival
        from modules.control.vision import vision

        def resolved(current):
            nonlocal in_panel
            in_panel=_cancel_state(current)
            if in_panel is not False:
                return in_panel is True
            page=vision.recognized(current).safe()
            if page.blocking_notice() or page.has("确认","取消","行程补充","消耗"):
                return False
            if arrival.verified_menu(current,page):
                return True
            view=activities._view("coffee",page,current)
            return bool(view and view.tag=="营业列表" and view.button is None and view.level_name)

        frame=retrying.require_view(ctx,resolved,"行程起点复核",initial=frame,
                                    static_until=retrying.static_window(ctx))
    if not in_panel:
        view,listing=activities.prepare(ctx,"coffee")
        if view.tag!="营业列表" or view.button is not None:
            incidents.signal(ctx,"wrong_view",frame=listing)
            raise RuntimeError("列表行程没有读清，请重新核对")
        if not view.quote:
            # 导航只交回已确认的空闲列表时，原价缺失仅影响打开票券，不影响独立读取余额。
            # 不重走导航，不把补出的数字放进报价，不凭此开始营业。
            incidents.signal(ctx,"read",frame=listing,expected="营业列表",quote_read=False)
            receipts.require_settled(ctx)
            game,epoch,sent=ctx.game,ctx.focus_epoch,ctx.delivered
            session=ctx.energy_session
            owner=session.verify_account(ctx)

            def unit_balance(current):
                if (ctx.energy_session is not session or session.key!=owner or ctx.delivered!=sent
                        or not ctx.same_read_scope(game,epoch) or ctx.task_id!="travel_read" or ctx.paid):
                    raise retrying.FrameChanged("原营业列表、任务或归属已变化，未使用行程")
                if _cancel_state(current) is False:
                    return _listing_amount(current,view)
                return None

            amount=retrying.steady_value(ctx,unit_balance,initial=listing if listing is ctx._frame else None,pause=.24)
            if amount is None or not save(ctx,owner,amount,source=ctx._frame):
                raise retrying.FrameChanged("未在原列表核实行程余额，未打开票券")
            leave_listing(ctx)
            return f"空闲行程 {amount}/300 · 恢复秒数未校准，已回城，未使用行程"
        # 原列表核号、平移重读和核对票券共用一份五轮额度，不重开导航。
        outer=vars(ctx).get("_read_budget")
        budget=outer if outer is not None else [0]
        ctx._read_budget=budget
        try:
            view=_observe_listing(ctx,view,listing)
        finally:
            ctx._read_budget=outer
        quote=view.quote
        if quote[1]==CAPACITY:
            leave_listing(ctx)
            return "空闲行程 300/300，已满，已回城"
        ctx.phase="travel_info"
        ctx._travel_quote=quote
        ctx._travel_listing=(view,ctx.game,ctx.focus_epoch)
        point=observed=None
        def ready(current):
            """让公共 require_view 在看护外记录短遮挡异常和原图，读清即停。"""
            nonlocal point,observed
            observed=None
            details={}
            point=icon_point(ctx,current,details=details)
            if point is None:
                incidents.signal(ctx,"read",frame=current,expected="营业列表",target_valid=False,
                                 title_found=details.get("title",False),ticket_found=details.get("ticket",False),
                                 wallet_read=details.get("wallet",False),quote_read=details.get("quote",False),
                                 first_x=ICON[0],first_y=ICON[1],probe_only=True)
                # 手动刷新以当前余额为主。时钟入口始终未定位时，只允许在原空闲列表
                # 核实同关、完整余额且无冲突报价后结束观察，不能据此打开弹窗或使用行程。
                if budget[0]>=retrying.MAX_RETRIES and _cancel_state(current) is False:
                    observed=_listing_amount(current,view)
                    return observed is not None
            return point is not None

        try:
            # 只认原页原价和当前余额，目标仅为实测行程票。等待期间不切关或开局。
            game,epoch,sent=ctx.game,ctx.focus_epoch,ctx.delivered
            listed=ctx._frame
            ctx._read_budget=budget
            try:
                owner=ctx.energy_session.verify_account(ctx)
                if not ctx.same_read_scope(game,epoch) or ctx.delivered!=sent:
                    raise retrying.FrameChanged("核对账号时切换了行程列表，未点击原图标")
                source=retrying.require_view(ctx,ready,"营业列表行程图标",initial=listed)
            finally:
                ctx._read_budget=outer
            if (not ctx.same_window_after_shift(game,epoch) or source is not ctx._frame
                    or ctx.delivered!=sent or ctx.phase!="travel_info"):
                raise retrying.FrameChanged("定位行程票时窗口发生变化，未使用原图标")
            if point is None:
                receipts.require_settled(ctx)
                if observed is None or not save(ctx,owner,observed,source=source):
                    raise retrying.FrameChanged("未确认原列表当前行程，未按下图标")
            else:
                frame,_=panel_click.operate(ctx,point,source,kind="open",owner=owner,
                        original=lambda current:_cancel_state(current) is False,
                        locate=lambda current:icon_point(ctx,current),
                        result=lambda current:True if cancel_visible(current) else None)
        finally:
            ctx._travel_quote=None
            ctx._travel_listing=None
        if point is None:
            leave_listing(ctx)
            return f"空闲行程 {observed}/300 · 恢复秒数未校准，已回城，未使用行程"
    value=calibrate(ctx,frame)
    # 不能把下次任务留在营业列表。这里只退出核对过的空闲列表，不结束正在经营的关卡。
    leave_listing(ctx)
    return f"空闲行程 {value}/300 · 已回城，未使用行程"
