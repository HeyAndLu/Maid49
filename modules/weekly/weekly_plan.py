"""按号核对重案回顾的共享次数和旅馆每周报酬的实读分数。两项独立记账。"""
from contextlib import closing
from dataclasses import dataclass
from datetime import date
import time

from modules.management.daily_plan import daily_plan as dp
from modules.management.resources import energy_clock as ec
from modules.session.preflight import full_daily
from modules.dungeon import material_cards


# 两个关卡的位置与游戏的重案回顾列表对应。记录仅存列序和次数，不保存游戏账号。
NAMES=material_cards.CASES
LIMIT=3
# 大厅每周报酬的分母。只记录该栏累计分数，不叠加退房页的单局增量。
HOTEL_LIMIT=3000


def _hotel_points(value):
    """只接受大厅实读整数。零分和没有读数分别处理。"""
    return type(value) is int and 0<=value<=HOTEL_LIMIT


def _hotel_current(stamp,now):
    """对照本机当前秒拒绝未来值、毫秒值及上个游戏周的界面或原帧。"""
    return type(stamp) is int and 0<stamp<=now and ec.week(stamp)==ec.week(now)


def _hotel_row(book,key):
    """返回同号的取帧秒、分数、写入秒。只读打开旧账本时不建表、不扫描其他账号。"""
    if book.readonly and not book.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='hotel_weekly'").fetchone():
        return None
    row=book.db.execute("SELECT stamp,points,updated FROM hotel_weekly WHERE profile=?",(key,)).fetchone()
    if row:
        stamp,points,updated=row
        if (type(stamp) is not int or type(updated) is not int or not 0<stamp<=updated<4102444800
                or ec.week(stamp)!=ec.week(updated) or points is not None and not _hotel_points(points)):
            raise ValueError("旅馆周进度记录异常，已保留原记录")
    return row


def _hotel_visible(row,stamp,now):
    """写入秒不晚于展示秒，且取帧到当前均在同一游戏周，才能显示、跳过或清空。"""
    return (row is not None and row[1] is not None and type(stamp) is int
            and row[2]<=stamp<=now and ec.week(row[0])==ec.week(now))


def hotel_week(key,stamp=None,*,book=None):
    """取本周实读分数，未知返回 None。界面可借用当前只读快照，连接仍由调用方释放。"""
    if ec.owner_mode(key)!=ec.AUTO:
        return None
    if book is not None:
        if book.profile!=ec.AUTO:
            return None
        row=_hotel_row(book,key)
    else:
        try:
            ec.book_path(ec.AUTO).stat()
        except FileNotFoundError:
            return None
        with closing(ec.Book(readonly=True,profile=ec.AUTO)) as local:
            row=_hotel_row(local,key)
    # 读库期间也可能跨过周一 04:00。旧界面与时钟回退都不能给今日计划提供跳过依据。
    now=int(time.time())
    return row[1] if _hotel_visible(row,now if stamp is None else stamp,now) else None


def record_hotel_week(key,points,stamp=None):
    """按本轮已核自动号和大厅取帧秒登记，返回实际保留的分数。跨周须重新读大厅。"""
    if ec.owner_mode(key)!=ec.AUTO or not _hotel_points(points):
        raise ValueError("旅馆每周报酬须核实本号和本周分数")
    if stamp is None:
        stamp=int(time.time())
    # 核号已经建立匿名映射。没有原账本时不能凭传入的代号创建新账本。
    ec.book_path(ec.AUTO).stat()
    with closing(ec.Book(profile=ec.AUTO)) as book,book.observation():
        now=int(time.time())
        if not _hotel_current(stamp,now):
            raise ValueError("旅馆周进度取帧时间已失效，请重新读大厅")
        if not book.db.execute("SELECT 1 FROM local_key WHERE id=1").fetchone():
            raise ValueError("缺少本机匿名账号映射，未保存旅馆周进度")
        row=_hotel_row(book,key)
        if row is None:
            book._bound(key)
        else:
            previous,score,updated=row
            if updated>now or score is None and stamp<=previous:
                raise ValueError("旅馆周进度已清空或时钟变化，请重新读大厅")
            if ec.week(previous)==ec.week(stamp) and score is not None:
                # 同秒乱序保留较高值，旧帧和满分后的低读不能冲掉已确认的进度。
                if stamp<previous or score==HOTEL_LIMIT or stamp==previous and points<=score:
                    return score
        book.db.execute("INSERT INTO hotel_weekly(profile,stamp,points,updated) VALUES(?,?,?,?) "
                        "ON CONFLICT(profile) DO UPDATE SET stamp=excluded.stamp,points=excluded.points,"
                        "updated=excluded.updated",(key,stamp,points,now))
        return points


def clear_hotel_week(key,stamp,expected=None):
    """只清本号本周显示的进度。展示秒、可选展示分数与锁内原记录不符时返回 False。"""
    if ec.owner_mode(key)!=ec.AUTO or expected is not None and not _hotel_points(expected):
        raise ValueError("请重新核对旅馆周进度的账号和分数")
    if not _hotel_current(stamp,int(time.time())):
        return False
    try:
        ec.book_path(ec.AUTO).stat()
    except FileNotFoundError:
        return False
    with closing(ec.Book(profile=ec.AUTO)) as book,book.observation():
        row=_hotel_row(book,key)
        now=int(time.time())
        if not _hotel_visible(row,stamp,now) or expected is not None and row[1]!=expected:
            return False
        # 只留下清空时间，防止先前抓取、稍后才写入的旧帧重新置满。零分仍代表真实读数。
        book.db.execute("UPDATE hotel_weekly SET stamp=?,points=NULL,updated=? WHERE profile=?",(now,now,key))
        return True


@dataclass(frozen=True)
class Order:
    """计划首场仅带原计划，实读后才生成有确切余次的单场条件。未决单不能授权入场。"""
    row:dp.Case
    day:date
    reserve:int
    before:int|None=None
    initial:dp.Plan|None=None

    def validate(self,task_id,settings,owner):
        """核实调用任务、关卡、阶数、账号及剩余数。无返回值，不满足即停止。"""
        if (type(self.row) is not dp.Case or self.row.name!=settings.case_stage or self.row.tier!=settings.tier
                or type(self.day) is not date or self.day!=ec.day(int(time.time()))
                or type(self.reserve) is not int or not 0<=self.reserve<=240-ec.CASE_COST
                or (self.before is None)!=(task_id=="case_preview" or self.initial is not None)
                or self.initial is not None and (task_id!="case_run" or type(self.initial) is not dp.Plan
                    or not self.initial.cases or self.initial.cases[0]!=self.row or self.initial.reserve!=self.reserve)
                or self.before is not None and (not owner or type(self.before) is not int or not 1<=self.before<=LIMIT)):
            raise ValueError("周本计划有变化，请重新核对关卡和次数")

    def prepare_first(self,book,owner):
        """只判是否值得顺路查战斗设置。上次周次和分本收据不能代替本次选阶实读。"""
        now=int(time.time())
        counts,_=_counts(book,owner,now)
        if sum(counts)>=sum(row.runs for row in self.initial.cases) or counts[NAMES.index(self.row.name)]>=self.row.runs:
            return False
        last=book.last_case(owner,now)
        if last is None:
            return True
        # 旧读数仅用于省略一次无用的设置检查。真实余项在选阶时用当次游戏数字重新排定。
        hinted=_after_claims(self.initial.cases,min(last[3],LIMIT-sum(counts)),counts)
        return bool(hinted and hinted[0]==self.row)

    def match(self,entry):
        """将本次实读与上一场回执比较，返回是否仍有该次领取及保留体力。"""
        return (self.initial is None and self.before is not None
                and self.day==ec.day(int(time.time())) and entry.name==self.row.name
                and (self.row.tier==0 or entry.tier==self.row.tier)
                and entry.remaining==self.before and entry.energy>=self.reserve+ec.CASE_COST)


def _counts(book,key,stamp):
    """读同号本周由助手成功结算的两本次数及末笔编号，旧周返回空计数。"""
    ec.verify_slot(book.profile,key)
    row=book.db.execute("SELECT monday,stage1,stage2,last FROM weekly_claims WHERE profile=?",(key,)).fetchone()
    if not row or row[0]!=ec.week(stamp):
        return [0,0],0
    if (any(type(n) is not int or n<0 for n in row[1:]) or sum(row[1:3])>LIMIT or row[3]<=0):
        raise RuntimeError("本周分本记录异常，未继续领取")
    return list(row[1:3]),row[3]


def record(ctx,token):
    """用本次已核实的周本结算票登记具体关卡。与精力写入共用一个事务，无返回值。"""
    from modules.recovery import incidents
    entry=ctx.case_entry
    now=int(time.time())
    book=ctx.energy_session.book
    # 跨周时无法确定服务器计入哪一周。保留原票据，不能用旧局消耗新周次数。
    if (token.name!="case_run" or token.owner!=ctx.energy_session.key or entry.name not in NAMES
            or entry.tier!=token.level or ec.week(token.stamp//1_000_000_000)!=ec.week(now)):
        incidents.signal(ctx,"receipt",pending=True,expected="结算")
        raise RuntimeError("未确认本次重案归属，保留待核记录")
    # 本段在原精力事务中执行。任何失败均原样抛出，不能重放领取或重复执行写入。
    try:
        counts,last=_counts(book,token.owner,now)
        if token.stamp<=last or sum(counts)>LIMIT-entry.remaining:
            raise RuntimeError("周本次数与领取记录不符，停止重复记账")
        counts[NAMES.index(entry.name)]+=1
        book.db.execute("INSERT OR REPLACE INTO weekly_claims VALUES(?,?,?,?,?)",
                        (token.owner,ec.week(now),*counts,token.stamp))
    except Exception as error:
        # 不在事务内尝试纠正、补写或结清。把首因连同待核状态交给公共层，原异常继续触发回滚。
        if not ctx.stop.is_set():
            incidents.signal(ctx,"receipt",error=error,pending=True,expected="结算")
        raise


def remaining(rows,owner,available,*,book=None):
    """从用户的每周总计划扣除已获奖励。已知关卡逐本扣，外部操作只按列表顺序抵扣。"""
    if type(available) is not int or not 0<=available<=LIMIT:
        raise RuntimeError("未读清游戏内的周本余次")
    if book is None:
        with closing(ec.Book(profile=ec.owner_mode(owner))) as book:
            counts,_=_counts(book,owner,int(time.time()))
    else:
        # 首场使用正在执行的同号账本，避免为同一次选阶重开数据库。
        counts,_=_counts(book,owner,int(time.time()))
    return _after_claims(rows,available,counts)


def _after_claims(rows,available,counts):
    """按同号两本已领数逐项抵扣，再按原计划顺序扣除游戏内已领而关卡未知的份数。"""
    used=LIMIT-available
    if sum(counts)>used:
        raise RuntimeError("游戏次数与上次结算不符，未重打")
    # 例如配 2+1，外部已领 1 次且关卡不明时只做 1+1。改配置也不能绕过游戏已领总数。
    todo=[row for row in rows for _ in range(max(0,row.runs-counts[NAMES.index(row.name)]))]
    cap=max(0,sum(row.runs for row in rows)-used)
    return tuple(todo[-cap:]) if cap else ()


def run(plan,settings,game,account,stop,log,notify,*,style):
    """跨控制器阶段只报脱敏文字。已结束的上一场不能给下一次计划核对提供现场图。"""
    from modules.control import desktop
    from modules.recovery import clicks
    try:
        return _run(plan,settings,game,account,stop,log,notify,style=style)
    except desktop.Stopped:
        raise
    except Exception as error:
        if not stop.is_set() and not getattr(error,"_maid_first_incident",None):
            clicks.channel_failed(error,log)
        raise


def _run(plan,settings,game,account,stop,log,notify,*,style):
    """在固定游戏窗口依次执行已选周本。返回核实账号、尚缺一份时的体力目标和已领次数。"""
    from modules.management.orchestration import tasks
    if not plan.cases or settings.profile not in ec.TRACKED:
        raise ValueError("周本需要已配置的关卡和有效的账号记录方式")
    today=ec.day(int(time.time()))
    owner=account
    todo=None

    def execute(row,before):
        """分开接收选阶、首场决定及已结清回执。未开战的首场仅返回实读，不计已领。"""
        full_daily.check_stop(stop)
        order=Order(row,today,plan.reserve,before,initial=plan if before is None else None)
        opened=settled=None
        challenge=before is not None

        def receive(kind,value):
            nonlocal owner,opened,settled,todo,challenge
            if kind=="case_schedule":
                request,entry,rows,start=value
                if (request is not order or order.initial is None or todo is not None or opened is None
                        or entry is not opened or type(rows) is not tuple or type(start) is not bool
                        or start and (not rows or rows[0]!=row or row.tier not in (0,entry.tier))):
                    raise RuntimeError("周本首场安排与选阶不符，未继续")
                todo,challenge=rows,start
                return
            if kind in ("case","case_settled"):
                key,entry=value
                # 未决首场可能只查次数、保持页面当前档。开战决定及正式各场仍必须兑现指定档。
                reading_only=kind=="case" and order.initial is not None and todo is None
                if (not key or owner not in (None,key) or today!=ec.day(int(time.time()))
                        or entry.name!=row.name or not reading_only and row.tier not in (0,entry.tier)):
                    raise RuntimeError("周本账号、游戏日或关卡变化，未继续")
                if kind=="case":
                    if opened is not None or before is not None and entry.remaining!=before:
                        raise RuntimeError("周本选阶重复或剩余次数有变化，未开战")
                    owner,opened=key,entry
                else:
                    if (not challenge or opened is None or settled is not None or opened.tier!=entry.tier
                            or entry.remaining!=opened.remaining-1):
                        raise RuntimeError("周本结算回执与原场不符，没有再打")
                    settled=entry
                # 首个 case 仍同步触发今日计划按号查锁，界面沿用选阶和结算的原通知格式。
                notify("case",value)
                return
            notify(kind,value)

        # 今日计划预检已按本人开关处理月卡。首场待核阶段沿用查询边界，不附带另一笔领取。
        options=tasks.Settings(profile=settings.profile,case_stage=row.name,tier=row.tier,battle=style,
                               focus_game=settings.focus_game,auto_monthly=settings.auto_monthly)
        outcome=tasks.execute("case_run",stop,log,settings=options,expected_game=game,expected_account=owner,
                              plan=ec.CASE_COST,case_order=order,on_update=receive)
        full_daily.check_stop(stop)
        if (opened is None or todo is None or today!=ec.day(int(time.time()))
                or challenge!=(settled is not None)):
            raise RuntimeError("周本结算或游戏日未核实，没有再打")
        log(outcome)
        return settled or opened,challenge

    # 同一次选阶得出实际顺序。只在已结清且原任务正常交接后略过刚打完的第一份。
    state,claimed=execute(plan.cases[0],None)
    target=plan.reserve+ec.CASE_COST
    count=int(claimed)
    for row in todo[count:]:
        if state.energy<target:
            log(f"周本优先，体力到 {target} 点再继续。普通副本先留着。")
            return owner,target,count
        state,_=execute(row,state.remaining)
        count+=1
    if not count:
        # 退出周本列表是一次中间返回，让玩家知道日常仍在执行。
        log("本周重案已领完，继续今日计划" if not state.remaining else "本周重案安排已完成，继续今日计划")
    return owner,0,count
