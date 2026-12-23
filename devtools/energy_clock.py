"""分账号记录最近一次精力，按国服时间显示自然恢复区间。推算只供查看，不能触发输入。"""
from contextlib import contextmanager
from dataclasses import dataclass,replace
from datetime import datetime, timedelta, timezone
import hmac
from pathlib import Path
import re
import secrets
import sqlite3
import time

import cv2
import win32crypt
import pywintypes

import vision
from devtools.daily_plan import COST, Plan
from devtools import state_paths
from devtools.energy import MAX_ENERGY
from devtools import footprints


# 国服精力上限 240，每 6 分钟回复 1 点。只有整数余额时，首点剩余时间介于 0 与 6 分钟之间。
TICK=6*60
# 重案回顾每次只领取一份 60 点奖励。费用相同也不能当作两次普通副本。
CASE_COST=60
ZONE=timezone(timedelta(hours=8))
# 国服日界线在凌晨四点。行令的星期也按这一日界线计算。
RESET=timedelta(hours=4)
PATH=state_paths.ROOT/"日常计划.sqlite3"
AUTO="自动识别"
MANUAL=("大号","小号","账号 3","账号 4","账号 5","账号 6")
PROFILES=(AUTO,*MANUAL)
# 自动记录只使用本机密钥生成的 128 位代号，界面显示开头八位。绝不存储 UID 原文或截图。
_ANON=re.compile(r"自动·[A-F0-9]{32}")
_UID=re.compile(r"UID[:：#]?([0-9]{6,16})",re.I)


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
    # 来源仅随本次通知传给界面。旧库没有这列，重新打开后显示中性的“记录”。
    by_receipt:bool|None=None
    # 精力从满额扣减后重新计时。未满时沿用上一点的起算秒，避免每次结算丢掉零头。
    # 空值兼容只有读数时间的旧记录，也用于刚校准或已满的余额。
    anchor:int|None=None

    @property
    def origin(self):
        """返回可见的读数来源，避免把按回执扣减的余额当成新读到的游戏值。"""
        return "按回执扣减" if self.by_receipt is True else "实读" if self.by_receipt is False else "记录"

    def __post_init__(self):
        """验证每个数值。时刻只接受能在本机转换的近现代秒时间戳，防止损坏文件卡住界面。"""
        # 2100 年前的正整数秒足以容纳本机测试，排除毫秒或纳秒误传。
        if type(self.stamp) is not int or not 0<self.stamp<4102444800 or type(self.pending) is not bool:
            raise ValueError("精力记录时间或状态无效")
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
        value,left=self.projection(now)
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
            return prefix+" · 余额以下次刷新为准"
        if now<self.stamp:
            return prefix+" · 本机时钟异常，请重读精力"
        value,_=self.projection(now)
        parts=[f"预计 {value}/{MAX_ENERGY} · {self.countdown(now)}    {prefix}"]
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


def _key(value,*,draft=False):
    """记录只能用内置手动槽位或匿名编号。自动匹配失败时绝不写到上次的账号里。"""
    if type(value) is not str or not (value in MANUAL or _ANON.fullmatch(value) or draft and value==AUTO):
        raise ValueError("请选择本机账号槽位或使用已核对的匿名编号")
    return value


def caption(key):
    """给列表返回简短本机代号，不参与数据库主键或费用判断。"""
    return _key(key,draft=True)[:11]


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


def verify_slot(profile,expected):
    """校验余项的归属。匿名指纹只能用于自动识别，手动记录只能选同名槽位。"""
    if expected is None:
        return
    owner=_key(expected)
    if profile!=(AUTO if owner.startswith("自动·") else owner):
        raise ValueError("所选账号与余项记录不符，请重新载入")


def matches_leftover(plan,saved):
    """核对本次计划 plan 和刚读出的同号余项 saved，返回是否允许按该余项继续。"""
    if type(plan) is not Plan or type(saved) is not Plan:
        return False
    # 勾选不再随旧记录变化。只允许继续当前账号实际保存的原方案。
    return plan==saved


class Book:
    """固定位置的小型本地数据库，每个账号只保留一份当前读数、当周计数和编辑草稿。"""

    def __init__(self,path=PATH,*,readonly=False):
        """使用本机固定文件或测试专用内存库。面板只读刷新时不建文件、不创建密钥。"""
        self.persistent=path!=":memory:"
        if self.persistent:
            path=Path(path)
            if path!=PATH or path.resolve()!=path or path.is_symlink():
                raise ValueError("日常记录的路径已变化，未读写")
            state_paths.prepare(path,write=not readonly)
        address=path.as_uri()+"?mode=ro" if readonly else str(path)
        # 只允许短等待，避免任务或窗口在记录锁定时失去响应。临时查询和排序不离开内存。
        self.db=sqlite3.connect(address,uri=readonly,timeout=.24)
        self._observing=False
        try:
            self.db.execute("PRAGMA trusted_schema=OFF")
            self.db.execute("PRAGMA temp_store=MEMORY")
            if not readonly:
                # 这些表只更新同一主键，无逐帧历史或键鼠记录。敏感明文不进入表和日志。
                self.db.executescript("""
                    CREATE TABLE IF NOT EXISTS local_key(id INTEGER PRIMARY KEY CHECK(id=1), envelope BLOB);
                    CREATE TABLE IF NOT EXISTS readings(profile TEXT PRIMARY KEY, stamp INTEGER, value INTEGER,
                        reserve INTEGER, need INTEGER, pending INTEGER);
                    CREATE TABLE IF NOT EXISTS recovery_clock(profile TEXT PRIMARY KEY, stamp INTEGER,
                        value INTEGER, pending INTEGER, anchor INTEGER);
                    CREATE TABLE IF NOT EXISTS drafts(profile TEXT PRIMARY KEY, payload TEXT);
                    CREATE TABLE IF NOT EXISTS remainder(profile TEXT PRIMARY KEY, stamp INTEGER, payload TEXT);
                    CREATE TABLE IF NOT EXISTS tasks(profile TEXT PRIMARY KEY, monday TEXT, days INTEGER,
                        properties INTEGER, energy INTEGER);
                    CREATE TABLE IF NOT EXISTS daily_status(profile TEXT PRIMARY KEY, stamp INTEGER,
                        score INTEGER, opened INTEGER, progress INTEGER, spent INTEGER);
                    CREATE TABLE IF NOT EXISTS case_status(profile TEXT PRIMARY KEY, stamp INTEGER,
                        stage TEXT, tier INTEGER, remaining INTEGER);
                    CREATE TABLE IF NOT EXISTS travel_clock(profile TEXT PRIMARY KEY, stamp INTEGER,
                        balance INTEGER, anchor INTEGER, spent INTEGER, last INTEGER);
                    CREATE TABLE IF NOT EXISTS daily_coffee(profile TEXT PRIMARY KEY, day TEXT NOT NULL,
                        mode TEXT NOT NULL, stamp INTEGER NOT NULL, spent INTEGER NOT NULL);
                    CREATE TABLE IF NOT EXISTS weekly_claims(profile TEXT PRIMARY KEY, monday TEXT NOT NULL,
                        stage1 INTEGER NOT NULL, stage2 INTEGER NOT NULL, last INTEGER NOT NULL);
                """)
        except Exception:
            self.close()
            raise

    @contextmanager
    def observation(self):
        """将同一实测值引起的余额、余项和周进度置于同一事务。任一步失败全部回滚。"""
        if self._observing:
            yield
            return
        self._observing=True
        try:
            with self.db:
                # 在读取账号和剩余计划前先串行化写入，不能用另一任务已覆盖的旧快照继续。
                self.db.execute("BEGIN IMMEDIATE")
                yield
        finally:
            self._observing=False

    def close(self):
        """释放当前调用方持有的连接，不清理用户记录。"""
        self.db.close()

    def identity(self,digits):
        """在本机为屏幕上的 UID 计算稳定匿名代号。随机密钥用当前 Windows 用户的数据保护功能封装。"""
        if type(digits) is not str or not re.fullmatch(r"[0-9]{6,16}",digits):
            raise ValueError("未识别到唯一游戏编号")
        row=self.db.execute("SELECT envelope FROM local_key WHERE id=1").fetchone()
        if row is None:
            # 若本机仍有旧账号或独立的消费记录，不能生成一个新的匿名号绕过原消费锁。
            for table in ("tasks","readings","drafts","remainder","daily_status","recovery_clock","case_status",
                          "travel_clock","daily_coffee","weekly_claims"):
                if self.db.execute(f"SELECT 1 FROM {table} WHERE profile LIKE '自动·%' LIMIT 1").fetchone():
                    raise ValueError("匿名账号映射缺失，请核实本机记录")
            if self.persistent:
                from devtools.receipts import receipt_files
                # 两位数咖啡、周本、补充和普通副本均有独立的八字段凭据，任一还在就不能另建映射。
                for path,width in receipt_files():
                    if width!=8:
                        continue
                    state_paths.prepare(path,write=False)
                    try:
                        path.stat()
                    except FileNotFoundError:
                        continue
                    raise ValueError("已有账号消费记录但缺少原匿名映射，已停止")
            # 1 为 CRYPTPROTECT_UI_FORBIDDEN，禁止产生交互式对话框。并发首次运行也只能使用同一个密钥。
            wrapped=win32crypt.CryptProtectData(secrets.token_bytes(32),None,None,None,None,1)
            with self.db:
                self.db.execute("INSERT OR IGNORE INTO local_key VALUES (1,?)",(wrapped,))
            row=self.db.execute("SELECT envelope FROM local_key WHERE id=1").fetchone()
        profile_key=win32crypt.CryptUnprotectData(row[0],None,None,None,1)[1]
        if len(profile_key)!=32:
            raise ValueError("无法核验本机匿名编号")
        return "自动·"+hmac.digest(profile_key,digits.encode("ascii"),"sha256")[:16].hex().upper()

    def _bound(self,key):
        """最多保留 32 个游戏槽位，偶发误识别不能让资料无界增长，更不能淘汰旧号。"""
        profiles={item[0] for item in self.db.execute("SELECT profile FROM tasks UNION SELECT profile FROM readings LIMIT 33")}
        if key not in profiles and len(profiles)>=32:
            raise ValueError("本机账号槽位已满，已保留原记录")

    def write(self,key,reading):
        """更新指定槽位的界面读数或回执扣减值，不写入未来恢复的推算余额。"""
        _key(key)
        if type(reading) is not Reading:
            raise ValueError("缺少实测精力")
        self._bound(key)
        with self.observation():
            self.db.execute("INSERT OR REPLACE INTO readings VALUES(?,?,?,?,?,?)",
                            (key,reading.stamp,reading.value,reading.reserve,reading.need,int(reading.pending)))
            # 不改变旧版 readings 表的列数，旧程序仍可打开。时间、余额或待核账标志变化时旧起点作废。
            self.db.execute("INSERT OR REPLACE INTO recovery_clock VALUES(?,?,?,?,?)",
                            (key,reading.stamp,reading.value,int(reading.pending),reading.anchor))

    def _readings(self,key=None):
        """按完整账号键或最近时间读取余额和配套计时。旧库没有计时表时继续从原读数开始估算。"""
        has_clock=self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='recovery_clock'").fetchone()
        # 表名与字段均为固定常量。账号键单独绑定，只关联同一份记录，不能混用另一槽位的计时。
        query="SELECT r.profile,r.stamp,r.value,r.reserve,r.need,r.pending,"
        if has_clock:
            query+=("c.anchor FROM readings r LEFT JOIN recovery_clock c ON c.profile=r.profile "
                    "AND c.stamp=r.stamp AND c.value=r.value AND c.pending=r.pending ")
        else:
            query+="NULL FROM readings r "
        if key is not None:
            query+="WHERE r.profile=? "
        query+="ORDER BY r.stamp DESC,r.profile LIMIT 32"
        for owner,stamp,value,reserve,need,pending,anchor in self.db.execute(query,(_key(key),) if key is not None else ()):
            if pending not in (0,1):
                raise ValueError("精力记录状态异常")
            yield _key(owner),Reading(stamp,value,reserve,need,bool(pending),anchor=anchor)

    def latest(self):
        """按观测时间倒序返回最多 32 个槽位，损坏的状态不得被当成已核账。"""
        return list(self._readings())

    def save_case(self,key,stamp,name,tier,remaining):
        """保存本机自动账号在选阶页读到的最后一次周本数据，不推算周一刷新后的次数。"""
        from devtools import material_cards
        verify_slot(AUTO,key)
        if (not key or name not in material_cards.CASES or type(stamp) is not int or not 0<stamp<4102444800
                or type(tier) is not int or not 1<=tier<=6 or type(remaining) is not int or not 0<=remaining<=3):
            raise ValueError("周本实读记录不完整")
        with self.observation():
            self._bound(key)
            self.db.execute("INSERT OR REPLACE INTO case_status VALUES(?,?,?,?,?)",(key,stamp,name,tier,remaining))

    def last_case(self,key,now):
        """仅返回同一账号且仍在本游戏周的最后实读。没有记录、旧版本或系统时钟回退时不展示。"""
        from devtools import material_cards
        if not key or not _ANON.fullmatch(key):
            return None
        if not self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='case_status'").fetchone():
            return None
        row=self.db.execute("SELECT stamp,stage,tier,remaining FROM case_status WHERE profile=?",(key,)).fetchone()
        if not row:
            return None
        stamp,name,tier,remaining=row
        if (type(stamp) is not int or not 0<stamp<=now or name not in material_cards.CASES
                or type(tier) is not int or not 1<=tier<=6 or type(remaining) is not int or not 0<=remaining<=3):
            return None
        return row if week(stamp)==week(now) else None

    def daily(self,key):
        """按完整账号键读一条快照。五个二进制位依次表示从 20 分到 100 分的已领档位。"""
        row=self.db.execute("SELECT stamp,score,opened,progress,spent FROM daily_status WHERE profile=?",
                            (_key(key),)).fetchone()
        if not row:
            return None
        stamp,score,mask,progress,spent=row
        if (type(mask) is not int or not 0<=mask<1<<len(footprints.TARGETS)
                or (score is None and mask) or (score is not None and type(score) is not int)):
            raise ValueError("足迹档位异常")
        meter=None
        if score is not None:
            opened=tuple(v for i,v in enumerate(footprints.TARGETS) if mask & (1<<i))
            ready=tuple(v for v in footprints.TARGETS if v<=score and v not in opened)
            meter=footprints.Meter(score,opened,ready)
        return Daily(stamp,meter,progress,spent)

    def dashboard(self,now):
        """在同一次只读事务内取账号列表、精力、当日快照、周常和余项。兼容尚无新表的旧库。"""
        with self.db:
            self.db.execute("BEGIN")
            readings=dict(self.latest())
            has_daily=self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='daily_status'").fetchone()
            # 仅完成免费漫游或地产任务的账号也要出现，不能要求先有精力余额。
            keys=set(readings)|{_key(k) for k, in self.db.execute("SELECT profile FROM tasks LIMIT 33")}
            if len(keys)>32:
                raise ValueError("本机账号数异常")
            today={}
            recent=[]
            remaining={}
            for key in sorted(keys):
                reading=readings.get(key)
                status=self.daily(key) if has_daily else None
                if status and status.stamp<=now and day(status.stamp)==day(now):
                    today[key]=status
                stamp=max(reading.stamp if reading else 0,status.stamp if status else 0)
                recent.append((stamp,key,reading,self.progress(key,now)))
                if reading and not reading.pending:
                    remaining[key]=self.leftover(key,now)
            recent.sort(key=lambda row:row[0],reverse=True)
            return [(k,r,p) for _,k,r,p in recent],today,remaining

    def save_draft(self,profile,plan):
        """保存用户显式选择的配置。自动识别使用公共编辑草稿，不会把执行确认写进草稿。"""
        if profile not in PROFILES or type(plan) is not Plan:
            raise ValueError("没有可保存的日常草稿")
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO drafts VALUES(?,?)",(profile,plan.dumps()))

    def draft(self,profile):
        """取回一个编辑草稿；读取结果不得直接交给执行器。"""
        if profile not in PROFILES:
            raise ValueError("未选择草稿槽位")
        row=self.db.execute("SELECT payload FROM drafts WHERE profile=?",(profile,)).fetchone()
        return Plan.parse(row[0]) if row else None

    def remember(self,key,stamp,remaining):
        """只保存一份固定次数的余项。完成或费用待核对时不提供可载入的内容，原方案另存。"""
        _key(key)
        if remaining is not None and (type(remaining) is not Plan or not remaining.rows or
                                      any(item.runs is None for item in remaining.rows)):
            raise ValueError("只可记录已经分配的固定次数")
        self._bound(key)
        with self.observation():
            self.db.execute("INSERT OR REPLACE INTO remainder VALUES(?,?,?)",
                            (key,stamp,remaining.dumps() if remaining is not None else None))

    def leftover(self,key,now):
        """返回本游戏日且时钟正常的一份余项草稿，绝不带授权或恢复键鼠动作。"""
        _key(key)
        # 对早期只读库兼容，读历史不触发建表或升级。
        if not self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='remainder'").fetchone():
            return None
        row=self.db.execute("SELECT stamp,payload FROM remainder WHERE profile=?",(key,)).fetchone()
        if (not row or not row[1] or type(row[0]) is not int or not 0<row[0]<=now
                or day(row[0])!=day(now)):
            return None
        plan=Plan.parse(row[1])
        if (not plan.rows or any(item.runs is None for item in plan.rows) or plan.maximum!=plan.cap
                or plan.travel!="off" or plan.cases or plan.stabilizers):
            raise ValueError("余项记录已变化，请重新编排")
        return plan

    def note(self,key,stamp,*,login=False,estate=False,spent=0,meter=None,progress=None,confirmed=False):
        """按游戏日去重登录，只记地产冷却回执和逐份结清的精力，不推测手动游玩进度。"""
        _key(key)
        if type(spent) is not int or spent not in (0,COST,2*COST,CASE_COST) or any(type(v) is not bool for v in (login,estate,confirmed)):
            raise ValueError("不支持的周常进度")
        self._bound(key)
        # 一周七个位保存登录日，同日重复运行只置一次。新周第一次记录直接重建本周值。
        mask=(1<<day(stamp).weekday()) if login else 0
        with self.observation():
            # 只在同一游戏日合并。余额变化可能来自恢复、补充或手动操作，消耗只能累加已结算份数。
            old=self.daily(key)
            if old is None or day(old.stamp)!=day(stamp):
                old=Daily(stamp)
            # 单帧低读可能来自过渡动画。仅当调用方已核实两帧一致时，才允许纠正同日曾经读高的字段。
            if not confirmed and meter and old.meter and (meter.score<old.meter.score or not set(old.meter.opened)<=set(meter.opened)):
                meter=None
            # 携带五档时 confirmed 只属于五档，不能让另一行的单帧小数字覆盖当天更高的任务进度。
            progress_confirmed=confirmed and meter is None
            if not progress_confirmed and progress is not None and old.progress is not None and progress<old.progress:
                progress=None
            current=Daily(stamp,meter or old.meter,old.progress if progress is None else progress,old.spent+spent)
            state=current.meter
            bits=sum(1<<i for i,v in enumerate(footprints.TARGETS) if state and v in state.opened)
            self.db.execute("INSERT OR REPLACE INTO daily_status VALUES(?,?,?,?,?,?)",
                            (key,stamp,state.score if state else None,bits,current.progress,current.spent))
            self.db.execute("""INSERT INTO tasks VALUES(?,?,?,?,?) ON CONFLICT(profile) DO UPDATE SET
                days=CASE WHEN monday=excluded.monday THEN days|excluded.days ELSE excluded.days END,
                properties=CASE WHEN monday=excluded.monday THEN properties+excluded.properties ELSE excluded.properties END,
                energy=CASE WHEN monday=excluded.monday THEN energy+excluded.energy ELSE excluded.energy END,
                monday=excluded.monday""",(key,week(stamp),mask,int(estate),spent))

    def progress(self,key,stamp):
        """返回当前行令周本机观察到的登录天数、领取房产次数与已核账精力。"""
        row=self.db.execute("SELECT days,properties,energy FROM tasks WHERE profile=? AND monday=?",
                            (_key(key),week(stamp))).fetchone()
        if not row:
            return 0,0,0
        if any(type(n) is not int or n<0 for n in row) or row[0]>127:
            raise ValueError("本周记录异常")
        return row[0].bit_count(),row[1],row[2]


def _uid_layout(strip):
    """比较两种背景下的字形。返回数字左右边界及个数，未命中返回 None，残缺或冲突返回空元组。"""
    # 1080p 城市的明暗变化会让背景亮度超过 139。实测 24 帧在 175 至 195 内均可保留字形。
    # 阈值只用于定位。文字仍单独在图像上识别，两套有效版式若字数不同不得猜测。
    gray=cv2.cvtColor(strip[11:42,31:282],cv2.COLOR_BGR2GRAY)
    original=_uid_glyphs(gray,139)
    bright=_uid_glyphs(gray,180)
    if original and bright and original[2]!=bright[2]:
        return ()
    if original or bright:
        return original or bright
    return None if original is None and bright is None else ()


def _uid_glyphs(gray,threshold):
    """在固定灰度区域以指定阈值查找前缀、冒号和连续数字。没有前缀和有前缀但残缺分别返回 None 和空元组。"""
    # 客户区已归一化为 1920×1080。实测亮字 y=19..32，裁剪后坐标要还原到原左下角窄条。
    # x=236 起的状态图案会让整行识别多出一位，按实际相邻字形定位末端，不拼接相邻图案。
    parts=cv2.connectedComponentsWithStats(cv2.threshold(gray,threshold,1,cv2.THRESH_BINARY)[1],8)[2][1:]
    boxes=[(int(x)+31,int(y)+11,int(w),int(h)) for x,y,w,h,n in parts if n>=3]
    tall=sorted((x,y,w,h) for x,y,w,h in boxes if h>=8)
    # 三个固定字母左缘实测分别为 48、62、68，两个冒号点的左缘均为 80。
    if len(tall)<3 or any(abs(glyph[0]-x)>2 for glyph,x in zip(tall,(48,62,68))):
        return None
    if not all(any(abs(x-80)<=2 and abs(y-row)<=2 and w<=5 and h<=5 for x,y,w,h in boxes)
               for row in (22,30)):
        return ()
    # 数字步距约 11 像素，中心约为 92+11*i。错位、中间缺字或多出相邻字形时禁止截短。
    digits=[]
    for x,y,w,h in tall[3:]:
        if not (2<=w<=12 and 9<=h<=17 and abs(y+h/2-26)<=3 and abs(x+w/2-(92+11*len(digits)))<=4):
            return ()
        digits.append((x,x+w))
    if not 6<=len(digits)<=16:
        return ()
    return digits[0][0],digits[-1][1],len(digits)


def _sunlit_uid(strip,gray,whole):
    """核对逆光处的固定角标。whole 仅返回本帧完整行的检测结果，识别冲突返回空。"""
    # 实测此处地面中灰超过 230，白字仍有黑色描边。限定在角标范围，普通场景使用原路径。
    import numpy as np
    sample=gray[16:37,44:196]
    if np.median(sample)<218 or np.count_nonzero(sample>=248)<200 or np.count_nonzero(sample<180)<30:
        return None
    model=vision.reader()
    data=whole()
    words=["".join(t.split()) for _,t,_ in data or [] if "UID" in t.upper()]
    if len(words)!=1:
        return None
    # 用整行格式明确区分编号与毫秒数，不按长度切断更长的号码。
    match=re.fullmatch(r"UID[:：#]?([0-9]{10})[^0-9]{1,3}[0-9]{1,4}ms",words[0],re.I)
    if not match:
        return None
    digits=match[1]
    # 固定左下角四个完整框与两个纯数字框必须全部通过原有 0.88 门槛。外层还会独立读取下一帧。
    boxes=((40,14,216,38),(43,14,209,38),(42,15,213,37),(41,14,207,38),(83,15,201,37),(83,14,204,38))
    clean=cv2.cvtColor(gray,cv2.COLOR_GRAY2BGR)
    images=[cv2.resize(clean[t:b,l:r],None,fx=3,fy=3,interpolation=cv2.INTER_CUBIC) for l,t,r,b in boxes]
    rows,_=model.text_recognizer(images)
    if len(rows)!=len(boxes):
        return None
    for index,(word,score) in enumerate(rows):
        value="".join(word.split())
        item=_UID.fullmatch(value) if index<4 else None
        if not .88<=score<=1 or (item[1] if item else value if index>=4 else None)!=digits:
            return None
    return digits


def _field_uid(strip,gray,whole,*,proof=None):
    """复核场内浅色地面上的十位角标。输入原角标和灰度图，只有两档字形、三次读数都相同才返回编号。"""
    # 周本地面明暗变化时整行会混入旁边的延迟。只从固定版式提取，不截断、不补齐识别结果。
    # 7×7 顶帽保留细白笔画。国服这一版左下角完整字形实测从 88 到 195，75 和 85 均可独立分开。
    area=gray[11:42,31:282]
    strokes=cv2.morphologyEx(area,cv2.MORPH_TOPHAT,cv2.getStructuringElement(cv2.MORPH_RECT,(7,7)))
    layout=(88,195,10)
    if any(_uid_glyphs(strokes,v)!=layout for v in (75,85)):
        # 任何一档字形已指向其他编号版式时，不可通过逆光分支覆盖它。
        if any(value and value!=layout for value in (_uid_glyphs(area,139),_uid_glyphs(area,180),
                                                     _uid_glyphs(strokes,75),_uid_glyphs(strokes,85))):
            return None
        return _sunlit_uid(strip,gray,whole)
    # 原图有明确其他位数时不能覆盖。只读原图亮背景下识别困难的区域。
    if any(value and value!=layout for value in (_uid_glyphs(area,139),_uid_glyphs(area,180))):
        return None
    clean=cv2.cvtColor(gray,cv2.COLOR_GRAY2BGR)
    # 两个各自含完整前缀并留有右侧余量的框和纯数字框，按原识别比例放大，阈值相同。
    model=vision.reader()
    # 首胜页金色背景会使一个带前缀框受干扰。仅在实测边沿内补两个框，纯数字和至少两个
    # 完整前缀读数都须分别达到原阈值。任何可读的不同编号均否决，不用投票压过冲突结果。
    boxes=((40,14,216,38),(43,14,209,38),(42,15,213,37),(41,14,207,38),(83,15,201,37))
    crops=[cv2.resize(clean[t:b,l:r],None,fx=3,fy=3,interpolation=cv2.INTER_CUBIC) for l,t,r,b in boxes]
    rows,_=model.text_recognizer(crops)
    if len(rows)!=len(boxes) or not .88<=rows[-1][1]<=1:
        return None
    digits="".join(rows[-1][0].split())
    if not re.fullmatch(r"[0-9]{10}",digits):
        return None
    votes=0
    for word,score in rows[:-1]:
        item=_UID.fullmatch("".join(word.split()))
        if item and item[1]!=digits:
            if proof is not None:
                proof.disputed=True
            return None
        if item and .88<=score<=1:
            votes+=1
    if votes<2:
        return None
    # 原始大框仅作冲突否决。完整读数不一致或出现多个编号时，即使小框一致也拒绝。
    data=whole()
    lines=["".join(word.split()) for _,word,_ in data or [] if "UID" in "".join(word.split()).upper()]
    if len(lines)>1 or lines and lines[0].upper().count("UID")!=1:
        return None
    if lines and (match:=_UID.fullmatch(lines[0])) and match[1]!=digits:
        if proof is not None:
            proof.disputed=True
        return None
    return digits


def _entry_uid(strip,whole):
    """只补读免费试跑选阶页的暗色角标。原图与本帧整行检测均来自当前窗口，返回同一编号或空。"""
    # 护卫选阶页实测，整行会同时读出角标与网络延迟。只认完整前缀、十位数字、分隔与毫秒后缀。
    # 不从长串截取前十位。多行、位数冲突、尾部有其他编号时，不用局部识别覆盖矛盾。
    lines=["".join(s.split()) for _,s,_ in whole() if "UID" in s.upper()]
    if len(lines)!=1:
        return None
    line=re.fullmatch(r"UID[:：#]?([0-9]{10})[^0-9]{1,3}[0-9]{1,4}ms",lines[0],re.I)
    if not line:
        return None
    # 只核对本机角标的完整字形。护卫一阶三帧实测原亮度分割均缺字，但两种顶帽尺寸的两档均一致。
    gray=cv2.cvtColor(strip,cv2.COLOR_BGR2GRAY)
    area=gray[11:42,31:282]
    layout=(88,195,10)
    if any(candidate and candidate!=layout for candidate in (_uid_glyphs(area,139),_uid_glyphs(area,180))):
        return None
    for size,levels in ((5,(75,95)),(7,(85,95))):
        edge=cv2.morphologyEx(area,cv2.MORPH_TOPHAT,cv2.getStructuringElement(cv2.MORPH_RECT,(size,size)))
        if any(_uid_glyphs(edge,level)!=layout for level in levels):
            return None
    # 三个完整框和两个数字框均要达到原 0.88，且五次结果全部与整行一致。只在内存中比较。
    clean=cv2.cvtColor(gray,cv2.COLOR_GRAY2BGR)
    boxes=((40,14,216,38),(43,14,209,38),(42,15,213,37),(83,15,201,37),(83,14,204,38))
    crops=[cv2.resize(clean[t:b,l:r],None,fx=3,fy=3,interpolation=cv2.INTER_CUBIC) for l,t,r,b in boxes]
    rows,_=vision.reader().text_recognizer(crops)
    if len(rows)!=len(boxes):
        return None
    for index,(word,score) in enumerate(rows):
        text="".join(word.split())
        valid=_UID.fullmatch(text) if index<3 else None
        if not .88<=score<=1 or (valid[1] if valid else text if index>=3 else None)!=line[1]:
            return None
    return line[1]


class ReadBalanceAgain(RuntimeError):
    """只用于开局核号换页后的内部交接。没有写账或消费，调用者必须在历练页重新取数。"""


class AccountUnreadable(RuntimeError):
    """仅表示当前页缺少连续同号证据，不包括换号、账本异常、急停或收费状态不明。"""


@dataclass(repr=False)
class _AccountRead:
    """一次任务内的临时读号证据。seen 只否决冲突，绝不用于补字、跳过新帧或写入反馈。"""
    seen:str|None=None
    # 失败时只给反馈提供固定原因。跨帧保存代号，不保存图像、识别原文和位置。
    issue:str="ac_layout"
    recovered:bool=False
    disputed:bool=False


def _corner_uid(strip,whole,proof):
    """在本帧角标 strip 内排除右侧图标，交叉核对字形、整行与数字。只返回完整编号或空。"""
    # 原定位框一直读到 x=282，状态图标从 x=236 起。新框保留到 x=225，仍比常见十位
    # 末端 x=195 多两位以上。更长的版式留给原识别器，不能截十位凑一个看似正确的编号。
    gray=cv2.cvtColor(strip,cv2.COLOR_BGR2GRAY)
    area=gray[11:42,31:226]
    # 亮底采用原场内 7×7 顶帽与 75、85 两档，暗底沿用 139、180。至少一对独立分割
    # 同时看清前缀、冒号、首末边界及位数。其余分割只要认出不同位数，就不能走本分支。
    strokes=cv2.morphologyEx(area,cv2.MORPH_TOPHAT,cv2.getStructuringElement(cv2.MORPH_RECT,(7,7)))
    normal=tuple(_uid_glyphs(area,v) for v in (139,180))
    bright=tuple(_uid_glyphs(strokes,v) for v in (75,85))
    layout=next((a for a,b in (normal,bright) if a and a==b),None)
    if not layout:
        proof.issue="ac_layout"
        return None
    first,end,count=layout
    # 首位、末位允许窄笔画。末位后留够两位的宽度，不能用固定的右边界假定所有账号末位相同。
    original=_uid_layout(strip)
    if (not 6<=count<=10 or end+22>226 or original and original[2]!=count
            or any(v and v[2]!=count for v in (*normal,*bright))):
        proof.issue="ac_width"
        return None
    # 对照未裁剪的原图。只有带有清晰分隔符的延迟值可以位于编号后，绝不拆开连续数字。
    labels=["".join(word.split()) for _,word,_ in whole() if "UID" in "".join(word.split()).upper()]
    raw=re.fullmatch(r"UID[:：#]?([0-9]{6,16})(?:[^0-9]{1,3}[0-9]{1,4}ms)?",labels[0],re.I) if len(labels)==1 else None
    if labels and (not raw or len(raw[1])!=count):
        proof.issue="ac_width"
        return None
    # 两个前缀框都越过末位，后一个多留两格。两个数字框使用不同边距，保留整位笔画。
    # 灰度只用于消除背景颜色，不生成新字符。三倍插值和 0.88 下限与主识别器一致。
    clean=cv2.cvtColor(gray,cv2.COLOR_GRAY2BGR)
    boxes=((40,14,end+20,38),(42,15,end+22,37),(max(83,first-5),15,end+6,37),(83,14,end+9,38))
    crops=[cv2.resize(clean[y:b,x:r],None,fx=3,fy=3,interpolation=cv2.INTER_CUBIC) for x,y,r,b in boxes]
    rows,_=vision.reader().text_recognizer(crops)
    if len(rows)!=len(boxes) or not all(.88<=score<=1 for _,score in rows):
        proof.issue="ac_faint"
        return None
    digits="".join(rows[-1][0].split())
    if not re.fullmatch(r"[0-9]{6,10}",digits) or len(digits)!=count or raw and raw[1]!=digits:
        proof.issue="ac_width"
        return None
    for index,(word,_) in enumerate(rows):
        value="".join(word.split())
        item=_UID.fullmatch(value) if index<2 else None
        if (item[1] if item else value if index>=2 else None)!=digits:
            proof.issue="ac_parts"
            return None
    # 未裁剪图没有可靠前缀时，再让原检测器在更宽的独立区域中找到完整的一行，防止只信短框。
    if not raw:
        wider,_=vision.reader()(cv2.resize(strip[11:42,31:226],None,fx=3,fy=3,interpolation=cv2.INTER_CUBIC))
        entry=_UID.fullmatch("".join(wider[0][1].split())) if wider and len(wider)==1 else None
        if not entry or entry[1]!=digits or not .88<=float(wider[0][2])<=1:
            proof.issue="ac_parts"
            return None
    proof.recovered=True
    return digits


def _uid_frame(strip,*,hub_context=None,trial=False,proof=None):
    """取一帧角标和可选的免费行程控制器，返回该帧一致的编号。不同帧、不同任务之间不保存读数。"""
    if strip.shape!=(45,420,3):
        return None
    # 普通、逆光、棋盘三个路径的原始整块完全相同。只在本次调用内复用这张原图的检测结果。
    # 各自的不同位置裁剪仍独立识别，不缓存身份，也不跨帧减少双帧要求。
    detection=None
    def whole():
        """按需读取这个局部角标，返回同一角标完整检测行。"""
        nonlocal detection
        if detection is None:
            rows,_=vision.reader()(cv2.resize(strip,None,fx=3,fy=3,interpolation=cv2.INTER_CUBIC))
            detection=tuple(rows or ())
        return detection
    # 只为已选定的日常和体力读取扩展同帧核对。任何原框中的明确矛盾都不能被新框覆盖。
    if proof is not None:
        proof.disputed=False
    current=_standard_uid(strip,whole,proof=proof)
    if current:
        return current
    if proof is not None and proof.disputed:
        proof.issue="ac_parts"
        return None
    current=_field_uid(strip,cv2.cvtColor(strip,cv2.COLOR_BGR2GRAY),whole,proof=proof)
    if not current and proof is not None and not trial and hub_context is None:
        if proof.disputed:
            proof.issue="ac_parts"
            return None
        return _corner_uid(strip,whole,proof)
    # 补读仅作为本次免费选阶页的附加证据。通用读数、月卡、收费和行程都不走这条路径。
    if not current and trial and hub_context is None:
        return _entry_uid(strip,whole)
    if current or hub_context is None:
        return current
    return _hub_uid(hub_context,strip,whole)


def _standard_uid(strip,whole,*,proof=None):
    """先保留原有整行冲突检查，再对实测版式分别读带前缀和纯数字两个区域，返回同值文字或空。"""
    if strip.shape!=(45,420,3):
        return None
    layout=_uid_layout(strip)
    glare=layout==()
    gray=cv2.cvtColor(strip,cv2.COLOR_BGR2GRAY)
    if glare:
        # 护卫三阶选阶页的亮背景和网络图标能连成整块。只在两档原取景都读不出完整字形时，
        # 用 5×5 顶帽去掉平缓背景。75 和 95 是现场保留十位笔画的两档亮度差，位数冲突不补读。
        region=gray[11:42,31:282]
        if _uid_glyphs(region,139) or _uid_glyphs(region,180):
            return None
        strokes=cv2.morphologyEx(region,cv2.MORPH_TOPHAT,cv2.getStructuringElement(cv2.MORPH_RECT,(5,5)))
        layout=_uid_glyphs(strokes,75)
        if not layout or layout[2]!=10 or layout!=_uid_glyphs(strokes,95):
            return None
    model=vision.reader()
    def enlarge(image):
        """沿用原方案三倍放大，让小字号在本地识别模型中具备足够高度。"""
        return cv2.resize(image,None,fx=3,fy=3,interpolation=cv2.INTER_CUBIC)
    words=whole()
    raw=[("".join(word.split()),score) for _,word,score in words or [] if "UID" in "".join(word.split()).upper()]
    if len(raw)>1 or raw and raw[0][0].upper().count("UID")!=1:
        return None
    wide=_UID.fullmatch(raw[0][0]) if raw else None
    # 部分识别器把置信度返回为字符串。只有完整合法的数字分数才可用于整行兜底。
    try:
        quality=float(raw[0][1]) if raw else 0.
    except (TypeError,ValueError):
        return None
    light_menu=False
    if layout is None:
        # 保留整行无歧义时的原检查。主菜单浅色地面可能将编号和延迟连成一行，此时不能拆猜数字。
        if wide and .88<=quality<=1:
            return wide[1]
        # 国服主菜单实机两次均只在 7×7 顶帽的 75、95 两档恢复完整十位版式。
        # 两档须逐项一致，原始读数如有冲突仍拒绝。下方独立核对三块，外层仍要求连续两帧。
        region=gray[11:42,31:282]
        strokes=cv2.morphologyEx(region,cv2.MORPH_TOPHAT,cv2.getStructuringElement(cv2.MORPH_RECT,(7,7)))
        layout=_uid_glyphs(strokes,75)
        if not layout or layout[2]!=10 or layout!=_uid_glyphs(strokes,95):
            return None
        light_menu=True
    first,end,count=layout
    # 原有地产等深色页面保留彩色裁剪。亮背景把前缀淹没时仅去除颜色，不二值化笔画，
    # 同一批城内 24 帧使用原框灰度识别均通过两区一致性检查，仍须各自达到原来的 0.88。
    if not _uid_glyphs(gray[11:42,31:282],139):
        strip=cv2.cvtColor(gray,cv2.COLOR_GRAY2BGR)
    # 地产页实测全文上、下各留 3 像素，纯数字各留 4 像素。冒号始终排除在数字框外。
    # 浅色菜单三个框右侧比原框多留一列。该版式的短框终点为 202，宽框为 216。
    edge=end+int(light_menu)
    crops=[enlarge(strip[16:36,44:edge+6]),enlarge(strip[15:37,max(83,first-5):edge+5])]
    if glare or light_menu:
        # 额外留出一位以上的空间，防止右侧数字被短框截断。宽行中连续数字也必须能独立核对。
        crops.append(enlarge(strip[14:38,40:edge+20]))
    rows,_=model.text_recognizer(crops)
    if len(rows)!=len(crops) or not all(.88<=score<=1 for _,score in rows):
        return None
    entire=_UID.fullmatch("".join(rows[0][0].split()))
    numbers="".join(rows[1][0].split())
    # 不同的完整读数是同帧矛盾，换另一种裁剪也不能从本帧中选择一个编号。
    if proof is not None:
        candidates={item[1] for item in (entire,wide) if item}
        if re.fullmatch(r"[0-9]{6,16}",numbers):
            candidates.add(numbers)
        proof.disputed=len(candidates)>1
    if (not entire or entire[1]!=numbers or len(numbers)!=count
            or wide and wide[1]!=numbers):
        return None
    if glare or light_menu:
        full=_UID.fullmatch("".join(rows[2][0].split()))
        prefix=re.match(r"UID[:：#]?([0-9]+)",raw[0][0],re.I) if raw else None
        if proof is not None and (full and full[1]!=numbers or prefix and prefix[1]!=numbers):
            proof.disputed=True
        if not full or full[1]!=numbers or glare and not prefix:
            return None
        # 原图中读到的编号不得与三块独立读数冲突。延迟等尾随文字不参与生成编号。
        if prefix and prefix[1]!=numbers:
            return None
    return numbers


def _travel_check(ctx):
    """只给免费手动行程刷新与它自己的待机预检启用白底补读，不开放日常、月卡或收费权限。"""
    task=getattr(ctx,"task_id",None)
    return bool((task=="travel_read" or task=="preflight" and vars(ctx).get("_travel_preflight") is True)
                and not getattr(ctx,"paid",True) and not vars(ctx).get("_payment")
                and not vars(ctx).get("auto_monthly") and not vars(ctx).get("cost_token"))


def _hub_uid(ctx,strip,whole):
    """输入本次刷新行程的控制器与新角标。只在城中动向白底复核十位编号，返回一致的数字或空。"""
    # 棋盘下缘几乎全白，低对比的轮廓有时和右侧延迟合并。禁止用这条补读路径授权消费、进本或领取。
    if (not _travel_check(ctx) or strip.shape!=(45,420,3) or _uid_layout(strip) is not None):
        return None
    import numpy as np
    from devtools import activity_marks
    gray=cv2.cvtColor(strip,cv2.COLOR_BGR2GRAY)
    # 原图中显现其他长度、边界的有效字形一律否决。两档顶帽对比度要求与场内原检查相同。
    edge=cv2.morphologyEx(gray[11:42,31:282],cv2.MORPH_TOPHAT,cv2.getStructuringElement(cv2.MORPH_RECT,(7,7)))
    if any(found and found!=(88,195,10) for found in (_uid_glyphs(edge,v) for v in (75,85,95))):
        return None
    box=gray[16:37,44:196]
    # 实测三帧中位亮度为 239，白色字面与暗描边都可见。十位数字后方保留两位宽度的空白。
    # 整行的正常识别优先。不给可能截掉十一位以上数字的窄框提供身份依据。
    if (np.median(box)<218 or np.count_nonzero(box>=248)<200 or np.count_nonzero(box<180)<30
            or np.max(gray[18:35,198:221])>=230 or np.std(gray[18:35,198:221])>22):
        return None
    epoch=ctx.focus_epoch
    try:
        fresh=ctx._pixels()
    except RuntimeError as error:
        if not vision.dark_frame(error):
            raise
        return None
    if not activity_marks.hub(fresh):
        return None
    model=vision.reader()
    clean=cv2.cvtColor(gray,cv2.COLOR_GRAY2BGR)
    # 三个完整框都包含前缀和右侧空隙，两个纯数字框分别核实。五处都要达到原有的 0.88。
    boxes=((40,14,216,38),(43,14,209,38),(42,15,213,37),(83,15,201,37),(83,14,204,38))
    def bigger(image):
        """使用和常规识别相同的三倍插值，返回只在内存中保留的局部图。"""
        return cv2.resize(image,None,fx=3,fy=3,interpolation=cv2.INTER_CUBIC)
    rows,_=model.text_recognizer([bigger(clean[y:b,x:r]) for x,y,r,b in boxes])
    if len(rows)!=len(boxes) or any(not .88<=q<=1 for _,q in rows):
        return None
    digits="".join(rows[-1][0].split())
    if not re.fullmatch(r"[0-9]{10}",digits):
        return None
    for index,(text,_) in enumerate(rows):
        value="".join(text.split())
        group=_UID.fullmatch(value) if index<3 else None
        if (group[1] if group else value if index>=3 else None)!=digits:
            return None
    # 多留出约两位空白，独立定位完整行。整块若已存在其他明确编号则拒绝，禁止靠多数表决压过冲突。
    wide,_=model(bigger(clean[12:40,35:225]))
    if not wide or len(wide)!=1:
        return None
    _,word,confidence=wide[0]
    line=_UID.fullmatch("".join(word.split()))
    if not line or line[1]!=digits or not .78<=float(confidence)<=1:
        return None
    raw=whole()
    labels=["".join(t.split()) for _,t,_ in raw or [] if "UID" in "".join(t.split()).upper()]
    if len(labels)>1 or labels and labels[0].upper().count("UID")!=1:
        return None
    if labels and (explicit:=re.match(r"UID[:：#]?([0-9]+)",labels[0],re.I)) and explicit[1]!=digits:
        return None
    ctx.check()
    if ctx.focus_epoch!=epoch or ctx.focus_pending.is_set():
        return None
    return digits


def _read_identifier(ctx,*,warmup,allow_monthly,trial=False,proof=None):
    """只在本模块内存中核对连续两帧的编号。允许首屏淡入和一次换日提示，领后复核不再处理提示。"""
    # 保留双帧的 80 毫秒间隔。连续缺失时按重试轮次拉开间隔，不清除曾经看见的明确身份。
    # proof 只在开局本次调用栈内跨页传递。旧页只作冲突否决，新页的连续计数从零开始。
    seen=proof.seen if proof is not None else None
    previous=False
    last_epoch=None
    # 护卫选阶动画中原九帧用尽后，同一位置能读清。只给已验号的免费试跑追加一组九帧。
    # 延长的是原观察窗口，保留已见编号和前台代次，不能通过重新调用抹掉两次读数间的冲突。
    misses=0
    for index in range(18 if trial else 12 if warmup else 8):
        ctx.check()
        if index:
            if previous:
                ctx.wait(.08)
            elif misses<vision.MAX_RETRIES:
                misses+=1
                vision.wait_retry(ctx,misses)
            elif trial:
                # 免费试跑选阶沿用较长的淡入窗口，同号的冲突检查始终不重置。
                ctx.wait(.24)
            else:
                break
        # 白底棋盘的备用核对仅限不涉及消费的行程刷新，原流程的账号读数不共用本次证据。
        travel=_travel_check(ctx)
        epoch=getattr(ctx,"focus_epoch",None)
        if last_epoch!=epoch:
            # 不能把切窗前后的两次读数拼成连续帧，保留此前看到的明确账号用于冲突否决。
            previous=False
        try:
            strip=ctx.account_strip()
        except RuntimeError as error:
            if not vision.dark_frame(error):
                raise
            previous=False
            continue
        # 编号不进入全屏截图、日志、报错或界面。第二帧读数独立核对，不复用上一次候选。
        current=_uid_frame(strip,hub_context=ctx if travel else None,trial=trial,proof=proof)
        if trial and index==3:
            ctx.log("选阶画面正在变化，原地核对本次账号")
        ctx.check()
        # 04:00 换日卡可能刚好出现在启动核对与读号之间。只在首帧缺号时补查，获准处理
        # 并确认已返回后重新采集第一帧，仍须在原任务里再实读一次同号，禁止用历史号补位。
        if (allow_monthly and not current and index==0 and (guard:=getattr(ctx,"guard_login_reward",None))
                and guard() is True):
            current=_uid_frame(ctx.account_strip(),proof=proof)
            ctx.check()
        if not current:
            previous=False
            continue
        if seen is not None and current!=seen:
            if proof is not None:
                from devtools import feedback
                feedback.detail(ctx,"ac_conflict")
                raise RuntimeError("连续核对时读到不同账号")
            return None
        seen=current
        if proof is not None:
            proof.seen=seen
        if epoch!=getattr(ctx,"focus_epoch",None) or (epoch is not None and ctx.focus_pending.is_set()):
            previous=False
            continue
        if previous:
            return current
        last_epoch=epoch
        previous=True
    return None


def _retry_identifier(ctx,proof):
    """在同一个开局、同一个窗口内补读。proof 保留已见编号用于否决换号，各页重新要求连续两帧。"""
    from devtools import chores,feedback
    visited=set()
    original=ctx.phase
    monthly=ctx.auto_monthly
    ctx._account_pages=True
    ctx.auto_monthly=False
    try:
        ctx.log("编号暂时看不清，正在换页核对。原计划保留")
        # 最长路径为城市、主菜单、待办、历练、漫游。每次只换一页，不能重新启动计划或重做领奖。
        for _ in range(4):
            ctx.check()
            feedback.detail(ctx,"ac_single" if proof.seen else proof.issue)
            arrived=chores.account_page(ctx,visited)
            if not arrived:
                # 未看清可以切换的页面，或上次切换尚未证实。留在原地补一轮，禁止盲按 Esc 或重复点。
                feedback.detail(ctx,"ac_hold")
                ctx.wait(.24)
            digits=_read_identifier(ctx,warmup=True,allow_monthly=False,proof=proof)
            if digits or not arrived:
                return digits
        return None
    finally:
        # 无论 F9、风险提示或正常返回，都恢复本轮开关。丢弃最后一帧，后续业务从当前页重新取证。
        ctx._account_pages=False
        ctx.auto_monthly=monthly
        ctx._frame=None
        ctx.phase=original


def identify(ctx,book,*,warmup=False,startup=False):
    """从当前任务的独立双帧返回匿名账号或空。warmup 允许等出字，只有显式 startup 能在开局换页。"""
    from devtools import feedback
    # 新补读只用于今日计划、刷新体力和二者指定的预检。核销、领取、行程、试跑等保留原有界限。
    state=vars(ctx)
    checking=bool(startup and warmup and ctx.task_id in ("preflight","daily_plan","energy_read")
                  and not state.get("_account_pages") and not state.get("_reconnecting"))
    local=(checking or state.get("task_id") in ("daily_plan","energy_read")) and not (
        state.get("_payment") or state.get("cost_token") or state.get("_monthly")
        or state.get("_sent") or state.get("_committing") or state.get("claim_attempted"))
    proof=_AccountRead() if local else None
    if checking:
        feedback.detail(ctx,"ac_read")
    digits=_read_identifier(ctx,warmup=warmup,allow_monthly=True,proof=proof)
    retried=False
    if not digits and checking and proof is not None:
        retried=True
        digits=_retry_identifier(ctx,proof)
    if not digits:
        if proof is not None and warmup:
            feedback.detail(ctx,"ac_single" if proof.seen else proof.issue)
            feedback.detail(ctx,"ac_limit" if retried else "ac_missing")
        return None
    # 读清与本机归属分开诊断。映射缺失时沿用原账本的拒绝逻辑，不建新的代号绕开历史记录。
    if proof is not None and proof.recovered:
        feedback.detail(ctx,"ac_corner")
    try:
        owner=book.identity(digits)
    except (ValueError,OSError,sqlite3.Error,pywintypes.error) as error:
        if proof is None:
            raise
        feedback.detail(ctx,"ac_data")
        raise RuntimeError("本机账号映射无法核实") from error
    if proof is not None:
        ctx.check()
        # 有原计划绑定才作额外否决。即使跨页读到了另一个稳定编号，也不能改绑到另一个账号。
        if state.get("cycle_owner") not in (None,owner):
            feedback.detail(ctx,"ac_conflict")
            raise RuntimeError("当前账号与原计划不符")
        if checking:
            feedback.detail(ctx,"ac_stable")
            if retried:
                ctx.log("已连续两帧读清账号，继续核对本轮安排")
    return owner


def monthly_matches(ctx):
    """若本轮绑定了账号，用月卡页两帧编号核对，返回是否同号。只读编号，避免月卡识别递归。"""
    from contextlib import closing
    owner=vars(ctx).get("cycle_owner")
    if owner is None:
        return True
    digits=_read_identifier(ctx,warmup=True,allow_monthly=False)
    if not digits:
        return False
    with closing(Book(readonly=True)) as book:
        return book.identity(digits)==owner


def verify_monthly_return(ctx):
    """领卡返回后复读同一窗口的两帧。已有自动绑定须同号，未绑定时只证实编号稳定，不为此单独建库。"""
    from contextlib import closing
    digits=_read_identifier(ctx,warmup=True,allow_monthly=False)
    if not digits:
        return False
    session=vars(ctx).get("energy_session")
    ledger_owner=getattr(vars(ctx).get("ledger"),"owner",None)
    vine_owner=getattr(vars(ctx).get("vine_book"),"owner",None)
    # 两种绑定可能同时存在。原账号一旦明确就不能被手动记录槽位、回执或另一种业务的身份覆盖。
    if session is not None and session.profile==AUTO:
        key=session.book.identity(digits)
        if any(value not in (None,key) for value in
               (session._first_key,session.key,session.expected,ledger_owner,vine_owner,vars(ctx).get("cycle_owner"))):
            return False
        session._accept_owner(key)
    elif ledger_owner is not None or vine_owner is not None or vars(ctx).get("cycle_owner") is not None:
        # 红藤可只保存构筑、不挂精力会话。此时只用原匿名映射核实，绝不为了续接生成新映射。
        with closing(Book(readonly=True)) as book:
            key=book.identity(digits)
        if ledger_owner not in (None,key) or vine_owner not in (None,key) or vars(ctx).get("cycle_owner") not in (None,key):
            return False
    return True


class Session:
    """一项任务共用一次账号绑定。只向记录库写观测值，从不以历史记录决定游戏输入。"""

    def __init__(self,book,profile,*,plan=None,reserve=0,expected=None):
        """传入本轮独占的连接与记录方式，可附带用于估算剩余精力的冻结计划。"""
        if profile not in PROFILES or plan is not None and type(plan) is not Plan:
            raise ValueError("账号记录选项不正确")
        verify_slot(profile,expected)
        self.expected=expected
        self.book=book
        self.profile=profile
        self.key=None if profile==AUTO else profile
        # 当前页可能暂时读不到账号。首个已核实的身份只作否决依据，不能拿来代替后续读号。
        self._first_key=self.key
        self.plan=plan
        self.reserve=plan.reserve if plan is not None else _amount(reserve)
        self.completed=0
        # 仅本轮地图已核实不可直达的关名。独立于真实领取份数，不携带给次日的完整计划。
        self.skipped=()
        self.last=None
        self._last_key=None
        self._pending_ticket=None
        # 周本一次任务只有一笔成功回执。界面通知出错或账本尚未解锁时也不允许重记。
        self._weekly_settled=False
        self.attempts=0
        # 同一轮的固定余项归属首次实测的游戏日。跨过刷新时刻只记录新的余额与回执。
        self.plan_day=None
        self.payment=False

    def _accept_owner(self,current):
        """核对本页识别结果和本轮首个身份，返回可用于本页记录的账号。空读不能解除原绑定。"""
        if current is None:
            return None
        if self._first_key not in (None,current) or self.expected not in (None,current):
            raise RuntimeError("本轮账号已变化，未继续记录或执行")
        self._first_key=self.key=current
        return current

    def verify_account(self,ctx,*,startup=False):
        """只以本轮新读的连续双帧验证消费身份，允许短暂缺字。未知、手动别名、换号及余项错号均停止。"""
        if self.profile!=AUTO:
            raise RuntimeError("手动账号不能用作消费凭据，请选择自动识别")
        ctx.check()
        # 明暗变化也可能发生在余额核对时。只重读编号，不重试业务操作或重复确认任何收费。
        current=identify(ctx,self.book,warmup=True,startup=startup)
        if type(current) is not str or not _ANON.fullmatch(current):
            if startup:
                raise AccountUnreadable("多次核对仍未读清账号编号")
            raise AccountUnreadable("本页账号编号暂未读清，未确认本次为同一账号")
        if (self.key not in (None,current) or self.expected not in (None,current)
                or self._first_key not in (None,current)):
            from devtools import feedback
            feedback.detail(ctx,"ac_conflict")
            raise RuntimeError("当前账号与原计划不符")
        self._accept_owner(current)
        ctx.check()
        return current

    def same_after_reconnect(self,ctx):
        """断线前必须已经双帧绑定自动账号。回城后只核对原身份，缺失时禁止把新号绑定成旧号。"""
        if self.profile!=AUTO or not self.key or self.key!=self._first_key:
            return False
        return identify(ctx,self.book,warmup=True)==self.key

    def authorize(self,ctx,kinds,*,expected_account=None,startup=False):
        """进入消费流程前实读账号。可选的计划账号只能额外否决，不得代替本次识别或余项检查。"""
        self.payment=True
        # 只有今日计划的首笔授权可以导航。后续核账和周本内部调用默认只复读，不移动页面。
        current=self.verify_account(ctx,startup=startup)
        if expected_account is not None and current!=expected_account:
            raise RuntimeError("和计划中核对的账号不同，未开始本次消费")
        ctx.ledger.bind(current)
        ctx.ledger.require_clear(kinds)
        ctx.check()

    def bind(self,ctx,*,warmup=False,startup=False):
        """自动识别在进城和历练页各有一次机会。未识别时绝不沿用上个窗口或账号。"""
        if self.key is None and self.attempts<2:
            self.attempts+=1
            self._accept_owner(identify(ctx,self.book,warmup=warmup,startup=startup))
        return self.key

    def _free_owner(self,ctx):
        """写入免费记录前重新检查自动账号。手动槽位按用户选择记账，自动身份丢失后只展示临时结果。"""
        if self.profile!=AUTO or self.key is None:
            return self.bind(ctx,warmup=True)
        # 首次进入选阶页常有淡入。只允许在同一小块补帧，看到两个不同身份仍立即退出。
        current=identify(ctx,self.book,warmup=True)
        if current==self.key:
            return current
        # 同步废弃内存中的旧身份，避免后续阶段把另一个账号的房产进度写到本轮开头的账号下。
        self.key=None
        self.attempts=2
        if current is not None:
            raise RuntimeError("本轮账号已变化，未继续记录或执行")
        return None

    def _trial_owner(self,ctx,entry):
        """传入本轮免费试跑的关名、档位、选阶帧和前台代次，返回已复核账号与新读数，不触发输入。"""
        from devtools import tiers
        name,tier,frame,epoch=entry
        row=vars(ctx).get("_trial_row")
        key=self.key
        if (ctx.task_id!="sequence" or row is None or row.stage!=name or row.tier not in (0,tier)
                or ctx.phase not in ("material_enter","gear_enter","hero_enter","book_enter")
                or ctx.energy_session is not self or self.payment or self.expected is not None or self.plan is not None
                or self.profile!=AUTO or not key or key!=self._first_key or vars(ctx).get("cycle_owner") not in (None,key)
                or ctx.paid or any(vars(ctx).get(k) for k in ("_payment","cost_token","_reward_opened","_replay_stage"))):
            raise RuntimeError("试跑选阶条件已变化，未继续记录或入场")
        tiers.check_trial_frame(ctx,frame,epoch)
        # 不补领月卡，不沿用本地历史。出现另一身份即拒绝，纯缺帧才在同一段检查里继续。
        digits=_read_identifier(ctx,warmup=True,allow_monthly=False,trial=True)
        current=self.book.identity(digits) if digits else None
        ctx.check()
        # 先否决跨帧冲突、未读到连续双帧和换号。即使同时发生切窗，也不能重开观察覆盖这次失败。
        if current!=key or self.key!=key:
            self.key=None
            self.attempts=2
            raise RuntimeError("未能在选阶页连续核实原账号，未进本")
        tiers.check_trial_frame(ctx,frame,epoch)
        # 选阶期间可能恰好自然恢复一点，按最后一次同关同阶的实读同步，不能写入几秒前的旧余额。
        return current,tiers.trial_balance(ctx,name,tier,frame,epoch)

    def case_ready(self,ctx):
        """判断当前周本是否已绑定独立账本。核价前和结算时共用，不读取画面或修改余额。"""
        # expected 专供载入普通余项，周本归属由本轮原账号和当前复核共同约束。
        # 要在点击前排除混用计划，避免游戏已到账才发现当前会话不能登记这一笔。
        ledger=vars(ctx).get("ledger")
        return bool(vars(ctx).get("energy_session") is self and vars(ctx).get("task_id")=="case_run"
                    and vars(ctx).get("paid") is True and self.payment and self.profile==AUTO
                    and self.plan is None and self.expected is None and not self._weekly_settled
                    and self.key and self.key==self._first_key and vars(ctx).get("cycle_owner") in (None,self.key)
                    and ledger is not None and ledger.owner==self.key)

    def _case_claim(self,ctx,ticket,value,pending,settled,units):
        """只核对本轮已发送的周本收据，返回其账号。成功凭据与待核账凭据都不能移用到普通任务。"""
        from devtools import case_review,receipts
        state=vars(ctx)
        ledger=state.get("ledger")
        # 必须在原前台区间、同一游戏窗口内，且下单凭据仍被独立账本锁住。任何失败均保留原锁。
        if (not isinstance(ticket,receipts.Ticket) or ticket.name!="case_run"
                or ticket.cost!=CASE_COST or units!=1 or pending==settled
                or not self.case_ready(ctx) or pending and getattr(ctx,"phase",None)!="case_claim"
                or settled and not case_review.verified_return(ctx,ticket)
                or ticket.owner!=self.key or state.get("_sent") is not True or not receipts.same_delivery(ctx,ticket)
                or ticket not in ledger.pending()):
            raise RuntimeError("周本收据、金额或本轮账号不符，未记录精力")
        # 只允许同一张票据从按下前余额结转一次。没有成功页不能写入 60 点消耗。
        if (pending and (value!=ticket.before or self._pending_ticket is not None)
                or settled and (value!=ticket.before-CASE_COST or state.get("_reward_success") is not ticket
                                or self._pending_ticket is not ticket)):
            raise RuntimeError("本次周本余额或成功回执不符，保留待核对记录")
        ctx.check()
        return self.key

    def _anchor(self,key,stamp,value,spent,ticket):
        """返回同一账号本点恢复的起算秒。只在记录事务内读取，绝不用推算余额给领取定价。"""
        # 待核账页已记录按下时的余额。成功回执出现前的时间也算恢复，满额扣费从按下时重新计时。
        before=value+spent
        if (spent and ticket is not None and self._pending_ticket is ticket and self._last_key==key
                and self.last and self.last.pending and self.last.value==before and self.last.stamp<=stamp):
            return self.last.anchor or self.last.stamp
        # 切换任务或重开助手后也可保留不足六分钟的零头。读数不符时只信新实读。
        previous=next((r for _,r in self.book._readings(key)),None)
        return previous.carry(stamp,before) if previous else None

    def skip_unavailable(self,ctx,stage):
        """在已安全退回的今日计划 ctx 中去掉当前不可直达的 stage，只更新本号余项和所需精力。"""
        from devtools import receipts
        ctx.check()
        if (ctx.task_id!="daily_plan" or ctx.energy_session is not self or not self.plan or not self.payment
                or not self.key or self.key!=self._last_key or self.key!=ctx.ledger.owner or self.expected is not None
                or self._pending_ticket is not None or self.last is None or self.last.pending):
            raise RuntimeError("本次计划或上笔精力尚未核清，未跳过副本")
        # 未进本才允许跳过整行。若已在本行领过一份，就不能从完成数中挪给下一行。
        rows=self.plan.remaining(self.completed,skipped=self.skipped)
        if not rows or rows[0].stage!=stage or rows[0] not in self.plan.allocate(MAX_ENERGY):
            raise RuntimeError("无法确认尚未开始的原计划行，未更改余项")
        key=self.verify_account(ctx)
        ctx.ledger.require_clear(tuple(receipts.CHARGES))
        now=int(time.time())
        if self.plan_day!=day(now) or day(self.last.stamp)!=self.plan_day or self.last.stamp>now:
            raise RuntimeError("游戏日或读数时间有变化，未更改余项")
        skipped=(*self.skipped,stage)
        previous=self.plan.unfinished(self.completed,skipped=self.skipped)
        todo=self.plan.unfinished(self.completed,skipped=skipped)
        # 原读数、回执来源、时间和恢复零头均不变。跳过不记作消费，也不刷新实际读数时间。
        measured=replace(self.last,need=todo.maximum+todo.reserve if todo else 0)
        ctx.check()
        with self.book.observation():
            stored=next((r for _,r in self.book._readings(key)),None)
            if stored!=replace(self.last,by_receipt=None) or self.book.leftover(key,now)!=previous:
                raise RuntimeError("本号的余额记录或余项已变化，未继续计划")
            self.book.remember(key,now,todo)
            self.book.write(key,measured)
        self.skipped,self.last=skipped,measured
        if ctx.on_update is not None:
            ctx.on_update("energy",(key,measured))
        ctx.check()

    def read(self,ctx,value,*,pending=False,settled=False,units=1,weekly=False,clock=None,trial_entry=None,opening=False):
        """保存实读值或扣减。clock 为独立刷新时钟，opening 仅用于正常日常第一笔体力观察，换页后须重读。"""
        if any(type(flag) is not bool for flag in (weekly,pending,settled)):
            raise ValueError("精力记账状态无效")
        if type(units) is not int or units not in (1,2) or units==2 and not settled:
            raise ValueError("只有已结算的双倍奖励可记两份")
        if pending and settled:
            raise ValueError("待核账状态不能记作已扣款")
        stamp=int(time.time())
        # 只有同一领取页、同一已发送收据的两次记账复用下单和结清时验证的账号。
        # 日常开局、换号、账本不符或跨页读数仍按原规则重新识别，不把本地记录当作消费凭据。
        from devtools import receipts
        ticket=vars(ctx).get("_payment")
        if (pending or settled) and isinstance(ticket,receipts.Ticket):
            receipts.check_day(ctx,ticket)
        # 周本选阶页可先实读余额。进入周本领奖后，普通记账分支不能跳过对专用收据的验证。
        if not weekly and (isinstance(ticket,receipts.Ticket) and ticket.name=="case_run"
                           or vars(ctx).get("task_id")=="case_run" and (pending or settled)):
            raise RuntimeError("周本领奖须使用独立收据，未扣减普通计划")
        same_claim=(not weekly and isinstance(ticket,receipts.Ticket) and ticket.name in receipts.PAID
                    and receipts.same_delivery(ctx,ticket)
                    and self.key and self.key==ticket.owner==ctx.ledger.owner
                    and vars(ctx).get("_sent") is True and getattr(ctx,"phase",None)=="reward_claim"
                    and (pending and value==ticket.before or settled and value==ticket.before-ticket.cost
                         and units*COST==ticket.cost))
        paid=self.payment or self.profile==AUTO and (self.expected is not None or self.plan and self.plan.rows)
        if opening:
            # 只有普通日常第一次只读余额才可离开当前页。复打、补药、选阶、待核回执和已发出的操作均不可进入。
            if (opening is not True or ctx.task_id!="daily_plan" or ctx.phase!="energy_meter"
                    or not self.payment or not self.plan or not self.plan.rows or not self.key
                    or self.key!=ctx.ledger.owner or self.last is not None or self.completed or self._pending_ticket
                    or pending or settled or weekly or ticket or units!=1 or clock is not None or trial_entry is not None
                    or ctx.claim_attempted or any(vars(ctx).get(k) for k in ("_sent","_committing","cost_token","_monthly"))):
                raise RuntimeError("当前并非日常开局，未切换体力页面")
            frame,epoch=ctx._frame,ctx.focus_epoch
            key=self.verify_account(ctx,startup=True)
            # 补读结束会主动废弃旧画面。切窗或月卡处理也必须作废当时的余额，不允许拿旧值新记账。
            if (frame is None or frame is not ctx._frame or epoch!=ctx.focus_epoch
                    or ctx.frame_epoch!=epoch or ctx.focus_pending.is_set()):
                raise ReadBalanceAgain("核对账号后需要重新读取当前体力")
        elif trial_entry is not None:
            # 仅同步本号选阶页的实读值。入口与消费记账、恢复校时、使用道具及其他会话互斥。
            if paid or pending or settled or ticket or weekly or clock is not None or units!=1:
                raise RuntimeError("试跑余额不可用于结算")
            key,value=self._trial_owner(ctx,trial_entry)
            if value is None:
                ctx.log("选阶页精力数字暂未对齐，保留原记录")
                return
            stamp=int(time.time())
        elif weekly:
            key=self._case_claim(ctx,ticket,value,pending,settled,units)
        else:
            key=self.key if same_claim else self.verify_account(ctx) if paid else self._free_owner(ctx)
        active=not weekly and self.plan is not None and bool(self.plan.rows)
        completed=self.completed+(units if settled and not weekly else 0)
        spent=(CASE_COST if weekly else COST*units) if settled else 0
        plan_day=self.plan_day if self.plan_day is not None else day(stamp)
        if self.expected is not None and key!=self.expected:
            raise RuntimeError("本次未确认同一账号，未执行余项")
        if key:
            with self.book.observation():
                # 已载入的固定余项不带用药授权。首次记账重读同日余项和必要的行令凭据。
                if self.expected is not None and not matches_leftover(self.plan,self.book.leftover(key,stamp)):
                    raise RuntimeError("本日余项或方案已更改，请重新载入")
                if active:
                    todo=self.plan.unfinished(completed,skipped=self.skipped) if plan_day==day(stamp) else None
                else:
                    todo=self.book.leftover(key,stamp)
                required=todo.maximum+todo.reserve if todo else 0
                reserve=todo.reserve if todo and not active and not self.reserve else self.reserve
                anchor=self._anchor(key,stamp,_amount(value),spent,ticket)
                if clock is not None:
                    # 精力补充页的两个倒计时在取消返回后才可计入本号，不允许覆盖收费或其他任务。
                    owner,epoch,next_at=clock
                    if (ctx.task_id!="energy_read" or ctx.paid or self.profile!=AUTO or paid or active or ticket
                            or pending or settled or weekly or owner!=key):
                        raise RuntimeError("精力时钟归属有变化，未使用预览结果")
                    if (epoch==ctx.focus_epoch and not ctx.focus_pending.is_set() and type(next_at) is int
                            and value<MAX_ENERGY and 0<next_at-stamp<=TICK):
                        anchor=next_at-TICK
                measured=Reading(stamp,value,reserve,required,pending,by_receipt=settled,anchor=anchor)
                if active and plan_day==day(stamp):
                    self.book.remember(key,stamp,None if pending else todo)
                self.book.write(key,measured)
                self.book.note(key,stamp,login=True,spent=spent)
                if trial_entry is not None:
                    # 写入期间失焦也要回滚旧选阶读数。这里只比较帧和代次，不持有数据库事务等待切回。
                    from devtools import tiers
                    tiers.check_trial_frame(ctx,trial_entry[2],trial_entry[3])
                if weekly and settled:
                    # 分本次数和精力同事务落账，断电恢复仍以待核对票据为准。
                    from devtools import weekly_plan
                    weekly_plan.record(ctx,ticket)
        else:
            # 玩家可以看到本次体力，但这条临时读数不会写进旧号，更不能成为正常日常的消费凭证。
            if ctx.task_id=="energy_read":
                from devtools import feedback
                feedback.detail(ctx,"ac_temp")
                ctx.log("已读到体力，左下角 UID 还没核实。仅本次显示，不记入其他账号")
            measured=Reading(stamp,value,self.reserve,0,pending,by_receipt=settled)
        # 成功提交之后才发布进度并取消余项检查。失败的事务不得推进内存计数。
        self.expected=None
        self.last=measured
        if clock is not None and key and measured.anchor==clock[2]-TICK:
            ctx.log(f"体力 {value}/240，下一点 {clock[2]-stamp} 秒 · 每 6 分钟恢复 1 点")
        self._last_key=key
        self._pending_ticket=ticket if pending else None
        if weekly and settled:
            self._weekly_settled=True
        self.completed=completed
        if active:
            self.plan_day=plan_day
        notify=vars(ctx).get("on_update")
        if notify is not None:
            notify("energy",(key,self.last))
        ctx.check()

    def property_received(self,ctx):
        """只在地产领取后进入冷却时记一次。之前已经是冷却的情况不增加计数。"""
        key=self.verify_account(ctx) if self.payment else self._free_owner(ctx)
        if key:
            self.book.note(key,int(time.time()),login=True,estate=True)
            notify=vars(ctx).get("on_update")
            if notify is not None:
                notify("dashboard",(key,None,None))

    def activity(self,ctx,meter,progress,*,confirmed=False,source=None):
        """核实 ctx 中的账号后保存活跃 meter 与进度 progress，source 是原始画面，无返回值。"""
        stamp=int(time.time())
        # 读任务行、编号期间若切窗或换帧，不将旧画面写入当前号。confirmed 仅对应已复核的字段。
        epoch=ctx.focus_epoch
        key=self.profile if self.profile!=AUTO else identify(ctx,self.book)
        ctx.check()
        if source is not None and (source is not ctx._frame or epoch!=ctx.focus_epoch
                                   or epoch!=ctx.frame_epoch or ctx.focus_pending.is_set()):
            return
        if key:
            # 城市读号失败后可在漫游页认出账号。此后历练页仍须重新读号，不能在两页之间换号。
            self._accept_owner(key)
            self.book.note(key,stamp,login=True,meter=meter,progress=progress,confirmed=confirmed)
        notify=vars(ctx).get("on_update")
        if notify is not None:
            notify("dashboard",(key,meter,progress))
        ctx.check()

    def summary(self):
        """为本次执行显示读数与时间。身份未知时仍在当前任务日志提供临时估算。"""
        if self.last is None:
            return ""
        title=caption(self._last_key) if self._last_key else "未识别账号，仅本次显示"
        return title+" · "+self.last.describe(int(time.time()))


def observe(ctx,value,*,pending=False,settled=False,units=1,weekly=False):
    """记录实读或核账余额。普通副本按 units 计份，weekly 仅允许一笔 60 点的周本收据。"""
    session=vars(ctx).get("energy_session")
    if type(weekly) is not bool:
        raise ValueError("周本记账标志无效")
    if weekly:
        if not isinstance(session,Session):
            raise RuntimeError("缺少本轮周本账号，未记录精力")
        return session.read(ctx,value,pending=pending,settled=settled,units=units,weekly=True)
    if session is not None:
        # 保持普通读数原有调用方式。只有双份结算需要额外传入份数，异常类型仍由会话拒绝。
        if type(units) is int and units==1:
            session.read(ctx,value,pending=pending,settled=settled)
        else:
            session.read(ctx,value,pending=pending,settled=settled,units=units)
