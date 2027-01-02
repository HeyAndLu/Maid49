"""按账号保存精力观测、每日计划与余项，核对待办归属。"""

from contextlib import contextmanager
from dataclasses import dataclass,replace
import hmac
from pathlib import Path
import re
import secrets
import sqlite3
import win32crypt
from modules.management.daily_plan.daily_plan import COST, HOTEL_COST, Plan
from modules.management.energy.energy import MAX_ENERGY
from modules.management.resources import state_paths
from modules.daily_rewards import footprints

from modules.management.resources.readings import CASE_COST, TICK, day, week, Reading, Daily
from modules.session.account.profiles import (AUTO, SINGLE, LEGACY_PLAN, UNASSIGNED, owner_mode,
                                               book_path, _key, verify_slot)


def matches_leftover(plan,saved):
    """核对本次计划 plan 和刚读出的同号余项 saved，返回是否允许按该余项继续。"""
    if type(plan) is not Plan or type(saved) is not Plan:
        return False
    # 主控只影响下一次新局。改它不重算余量，其他项（含领取、用药和续局）仍按保存方案比对。
    return plan==saved or (plan.has_hotel and saved.has_hotel and plan.hotel_lead!=saved.hotel_lead
                           and replace(plan,hotel_lead=saved.hotel_lead)==saved)


class Book:
    """固定位置的小型本地数据库，每个账号只保留一份当前读数、当周计数和编辑草稿。"""

    def __init__(self,path=None,*,readonly=False,profile=AUTO,nowait=False):
        """仅使用已核实的固定资料文件。面板只读刷新时不建文件、不创建密钥。"""
        self.profile=profile
        self.readonly=readonly
        target=book_path(profile)
        if path is None:
            path=target
        self.persistent=True
        if self.persistent:
            path=Path(path)
            if path!=target or path.resolve()!=path or path.is_symlink():
                raise ValueError("日常记录的路径已变化，未读写")
            state_paths.prepare(path,write=not readonly)
        address=path.as_uri()+"?mode=ro" if readonly else str(path)
        # 只允许短等待，避免任务或窗口在记录锁定时失去响应。临时查询和排序不离开内存。
        # 面板用自己的消息定时器补读，不能让 SQLite 在主线程里等锁。写入仍沿用原短等待。
        self.db=sqlite3.connect(address,uri=readonly,timeout=0 if readonly and nowait else .24)
        self._observing=False
        self._checked_slot=None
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
                    CREATE TABLE IF NOT EXISTS energy_display(id INTEGER PRIMARY KEY CHECK(id=1),
                        profile TEXT, stamp INTEGER NOT NULL, value INTEGER NOT NULL, receipt INTEGER);
                    CREATE TABLE IF NOT EXISTS drafts(profile TEXT PRIMARY KEY, payload TEXT);
                    CREATE TABLE IF NOT EXISTS remainder(profile TEXT PRIMARY KEY, stamp INTEGER, payload TEXT);
                    CREATE TABLE IF NOT EXISTS rotation_day(profile TEXT PRIMARY KEY,day TEXT NOT NULL,
                        signature TEXT NOT NULL,state TEXT NOT NULL,remaining TEXT);
                    CREATE TABLE IF NOT EXISTS tasks(profile TEXT PRIMARY KEY, monday TEXT, days INTEGER,
                        properties INTEGER, energy INTEGER);
                    CREATE TABLE IF NOT EXISTS daily_status(profile TEXT PRIMARY KEY, stamp INTEGER,
                        score INTEGER, opened INTEGER, progress INTEGER, spent INTEGER);
                    CREATE TABLE IF NOT EXISTS case_status(profile TEXT PRIMARY KEY, stamp INTEGER,
                        stage TEXT, tier INTEGER, remaining INTEGER);
                    CREATE TABLE IF NOT EXISTS travel_clock(profile TEXT PRIMARY KEY, stamp INTEGER,
                        balance INTEGER, anchor INTEGER, spent INTEGER, last INTEGER);
                    CREATE TABLE IF NOT EXISTS travel_refresh(profile TEXT PRIMARY KEY, stale INTEGER NOT NULL);
                    CREATE TABLE IF NOT EXISTS daily_coffee(profile TEXT PRIMARY KEY, day TEXT NOT NULL,
                        mode TEXT NOT NULL, stamp INTEGER NOT NULL, spent INTEGER NOT NULL);
                    CREATE TABLE IF NOT EXISTS weekly_claims(profile TEXT PRIMARY KEY, monday TEXT NOT NULL,
                        stage1 INTEGER NOT NULL, stage2 INTEGER NOT NULL, last INTEGER NOT NULL);
                    CREATE TABLE IF NOT EXISTS hotel_weekly(profile TEXT PRIMARY KEY, stamp INTEGER NOT NULL,
                        points INTEGER CHECK(points BETWEEN 0 AND 3000), updated INTEGER NOT NULL);
                    CREATE TABLE IF NOT EXISTS hotel_charges(profile TEXT PRIMARY KEY,
                        last INTEGER NOT NULL, stamp INTEGER NOT NULL);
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
            self._checked_slot=None
            self._observing=False

    def close(self):
        """释放当前调用方持有的连接，不清理用户记录。"""
        self.db.close()

    def _slot(self,key,*,draft=False):
        """禁止读写另一种模式的数据，含手动旧记录和不可执行的编辑草稿。"""
        _key(key,draft=draft)
        if (key==SINGLE)!=(self.profile==SINGLE):
            raise ValueError("账号记录方式已变化，未读写其他档案")
        return key

    def identity(self,digits):
        """在本机为屏幕上的 UID 计算稳定匿名代号。随机密钥用当前 Windows 用户的数据保护功能封装。"""
        if self.profile!=AUTO or type(digits) is not str or not re.fullmatch(r"[0-9]{6,16}",digits):
            raise ValueError("未识别到唯一游戏编号")
        row=self.db.execute("SELECT envelope FROM local_key WHERE id=1").fetchone()
        if row is None:
            if self.readonly:
                raise ValueError("只读核号缺少原匿名映射，未创建新映射")
            # 若本机仍有旧账号或独立的消费记录，不能生成一个新的匿名号绕过原消费锁。
            for table in ("tasks","readings","drafts","remainder","daily_status","recovery_clock","case_status",
                          "travel_clock","daily_coffee","weekly_claims","hotel_weekly","hotel_charges","rotation_day"):
                # travel_refresh 只从已有时钟行派生。旧版只读账本没有该辅助表。
                if self.db.execute(f"SELECT 1 FROM {table} WHERE profile LIKE '自动·%' LIMIT 1").fetchone():
                    raise ValueError("匿名账号映射缺失，请核实本机记录")
            if self.persistent:
                from modules.management.resources.receipts import receipt_files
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
        # 余项、余额、周本和行令共用 BEGIN IMMEDIATE。仅在同一写事务内复用上一次同号检查。
        if self._observing and self.db.in_transaction and self._checked_slot==key:
            return
        # 独立旅馆可先于首次日常运行，不为登记槽位伪造登录或体力读数。
        # 已有账号按主键查询；仅新槽位才取去重计数，不把其他账号标识读入当前会话。
        known=self.db.execute("SELECT 1 FROM readings WHERE profile=? UNION ALL SELECT 1 FROM tasks WHERE profile=? "
                              "UNION ALL SELECT 1 FROM hotel_weekly WHERE profile=? LIMIT 1",(key,key,key)).fetchone()
        if not known and self.db.execute(
                "SELECT COUNT(*) FROM (SELECT profile FROM tasks UNION SELECT profile FROM readings "
                "UNION SELECT profile FROM hotel_weekly LIMIT 32)").fetchone()[0]>=32:
            raise ValueError("本机账号槽位已满，已保留原记录")
        if self._observing and self.db.in_transaction:
            self._checked_slot=key


    def write(self,key,reading,*,settling=None):
        """最新实读直接更新当前精力。只有本次在途操作的结算才核对本笔送达。"""
        self._slot(key)
        if type(reading) is not Reading:
            raise ValueError("缺少实测精力")
        with self.observation():
            self._bound(key)
            if settling is not None:
                prior=next((r for _,r in self._readings(key)),None)
                if (not prior or not prior.pending or reading.pending
                        or prior!=replace(settling,by_receipt=None)):
                    raise RuntimeError("原待核精力记录已变化，未写入本次结果")

            self.db.execute("INSERT OR REPLACE INTO readings VALUES(?,?,?,?,?,?)",
                            (key,reading.stamp,reading.value,reading.reserve,reading.need,int(reading.pending)))
            # 不改变旧版 readings 表的列数，旧程序仍可打开。时间、余额或待核账标志变化时旧起点作废。
            self.db.execute("INSERT OR REPLACE INTO recovery_clock VALUES(?,?,?,?,?)",
                            (key,reading.stamp,reading.value,int(reading.pending),reading.anchor))
            if owner_mode(key)==self.profile:
                self.remember_display(key,reading)

    def display_anchor(self,key,stamp,value):
        """新任务只读到余额时，沿用本号已校准的显示秒数。空表或不匹配不影响本次实读。"""
        if self.profile!=AUTO or value>=MAX_ENERGY:
            return None
        # 仅从上次显示的实读行取计时起点，排除未结清、回执估值、旧版本和切换账号。
        row=self.db.execute(
            "SELECT c.stamp,c.value,c.anchor FROM recovery_clock c "
            "JOIN energy_display d ON d.id=1 AND d.profile=c.profile AND d.stamp=c.stamp AND d.value=c.value "
            "JOIN readings r ON r.profile=c.profile AND r.stamp=c.stamp AND r.value=c.value "
            "WHERE c.profile=? AND c.pending=0 AND r.pending=0 AND d.receipt=0 AND c.anchor IS NOT NULL",
            (self._slot(key),)).fetchone()
        if row is None or any(type(n) is not int for n in row):
            return None
        last,balance,anchor=row
        if not (0<anchor<=last<=stamp<4102444800 and last-anchor<2*TICK and 0<=balance<MAX_ENERGY):
            return None
        return Reading(last,balance,0,0,anchor=anchor).carry(stamp,value)

    def remember_display(self,key,reading):
        """只保留一次最近更新。归属不明时只存时间和数值，不创建账号、余项或消费记录。"""
        if key is None:
            if self.profile!=AUTO or reading.pending or reading.by_receipt is not False:
                raise ValueError("未核号时只可暂存实读体力")
        else:
            verify_slot(self.profile,key)
        with self.observation():
            self.db.execute("INSERT OR REPLACE INTO energy_display VALUES(1,?,?,?,?)",
                            (key,reading.stamp,reading.value,reading.by_receipt))

    def _last_display(self,rows):
        """只为界面还原上次读数。先看实际体力时间，不按登录时间选号，不把缓存交给执行器。"""
        readings={k:r for k,r,_ in rows if owner_mode(k)==self.profile and r is not None}
        newest=max((r.stamp for r in readings.values()),default=0)
        if self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='energy_display'").fetchone():
            marker=self.db.execute("SELECT profile,stamp,value,receipt FROM energy_display WHERE id=1").fetchone()
            if marker:
                key,stamp,value,receipt=marker
                if type(stamp) is not int or receipt not in (None,0,1):
                    raise ValueError("上次体力记录异常")
                if stamp>=newest:
                    if key is None and self.profile==AUTO and receipt==0:
                        return None,Reading(stamp,value,0,0,by_receipt=False)
                    actual=readings.get(key)
                    if actual and (actual.stamp,actual.value)==(stamp,value):
                        return key,replace(actual,by_receipt=None if receipt is None else bool(receipt))
        # 旧版没有展示行，或旧版后来又更新了体力。多个账号同秒更新又无标记时不猜归属。
        matches=[(k,r) for k,r in readings.items() if r.stamp==newest]
        return matches[0] if len(matches)==1 else (None,None)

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
        for owner,stamp,value,reserve,need,pending,anchor in self.db.execute(query,(self._slot(key),) if key is not None else ()):
            if pending not in (0,1):
                raise ValueError("精力记录状态异常")
            yield self._slot(owner),Reading(stamp,value,reserve,need,bool(pending),anchor=anchor)

    def latest(self):
        """按观测时间倒序返回最多 32 个槽位，损坏的状态不得被当成已核账。"""
        return list(self._readings())

    def save_case(self,key,stamp,name,tier,remaining):
        """保存本机自动账号在选阶页读到的最后一次周本数据，不推算周一刷新后的次数。"""
        from modules.dungeon import material_cards
        verify_slot(self.profile,key)
        if (not key or name not in material_cards.CASES or type(stamp) is not int or not 0<stamp<4102444800
                or type(tier) is not int or not 1<=tier<=6 or type(remaining) is not int or not 0<=remaining<=3):
            raise ValueError("周本实读记录不完整")
        with self.observation():
            self._bound(key)
            self.db.execute("INSERT OR REPLACE INTO case_status VALUES(?,?,?,?,?)",(key,stamp,name,tier,remaining))

    def last_case(self,key,now):
        """仅返回同一账号且仍在本游戏周的最后实读。没有记录、旧版本或系统时钟回退时不展示。"""
        from modules.dungeon import material_cards
        if owner_mode(key)!=self.profile:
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
                            (self._slot(key),)).fetchone()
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

    def dashboard(self,now,*,with_display=False):
        """在同一次只读事务内取账号列表、精力、当日快照、周常和余项。兼容尚无新表的旧库。"""
        with self.dashboard_snapshot(now,with_display=with_display) as rows:
            return rows

    @contextmanager
    def dashboard_snapshot(self,now,*,with_display=False,target=None):
        """有本轮归属时只查该号。无归属时保留多号旧库的展示选择规则。"""
        with self.db:
            self.db.execute("BEGIN")
            readings=dict(self._readings(target))
            has_daily=self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='daily_status'").fetchone()
            # 仅完成免费漫游或地产任务的账号也要出现，不能要求先有精力余额。
            if target is None:
                accounts=self.db.execute("SELECT profile FROM tasks LIMIT 33")
            else:
                accounts=self.db.execute("SELECT profile FROM tasks WHERE profile=?",(self._slot(target),))
            keys=set(readings)|{self._slot(k) for k, in accounts}
            # 只跑过旅馆的新号也能在分身回传周分，不虚构体力或登录记录。
            if self.profile==AUTO and self.db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='hotel_weekly'").fetchone():
                if target is None:
                    hotel=self.db.execute("SELECT profile FROM hotel_weekly WHERE points IS NOT NULL LIMIT 33")
                else:
                    hotel=self.db.execute("SELECT profile FROM hotel_weekly WHERE profile=? AND points IS NOT NULL",
                                          (self._slot(target),))
                keys.update(self._slot(k) for k, in hotel)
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
            rows=[(k,r,p) for _,k,r,p in recent]
            if with_display:
                yield rows,today,remaining,self._last_display(rows) if target is None else (None,None)
            else:
                yield rows,today,remaining

    def draft_keys(self):
        """仅取当前记录方式可见的方案键。旧手动档不参与自动角色匹配。"""
        return tuple(key for key, in self.db.execute("SELECT profile FROM drafts ORDER BY rowid")
                     if owner_mode(key)==self.profile or
                     self.profile==AUTO and key in (AUTO,LEGACY_PLAN,UNASSIGNED))

    def split_shared_draft(self,owners):
        """首次升级时把原方案分给已有角色，保留旧版入口与一份独立原稿。并发打开也不会改写已有方案。"""
        if self.profile!=AUTO or self.readonly:
            raise ValueError("请在本机自动识别档案中导入旧计划")
        with self.observation():
            if self.db.execute("SELECT 1 FROM drafts WHERE profile=?",(LEGACY_PLAN,)).fetchone():
                return
            row=self.db.execute("SELECT payload FROM drafts WHERE profile=?",(AUTO,)).fetchone()
            if not row:
                return
            # 先校验再原样拷贝，保留初版数据格式。只有整批成功才会留下升级标记。
            Plan.parse(row[0])
            keys=set(owners)
            for table in ("readings","tasks","hotel_weekly"):
                keys.update(k for k, in self.db.execute(f"SELECT profile FROM {table}"))
            keys=sorted(key for key in keys if owner_mode(key)==AUTO)
            self.db.executemany("INSERT OR IGNORE INTO drafts(profile,payload) VALUES(?,?)",
                                ((key,row[0]) for key in (*keys,LEGACY_PLAN)))

    def save_draft(self,profile,plan):
        """只覆盖一个角色的可编辑内容。原版公共计划及升级副本永久只读。"""
        self._slot(profile,draft=True)
        if profile in (AUTO,LEGACY_PLAN) or type(plan) is not Plan:
            raise ValueError("没有可保存的个人计划")
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO drafts(profile,payload) VALUES(?,?)",(profile,plan.dumps()))

    def draft(self,profile):
        """按完整角色键取回方案。查无记录时由界面显示空白计划。"""
        self._slot(profile,draft=True)
        row=self.db.execute("SELECT payload FROM drafts WHERE profile=?",(profile,)).fetchone()
        return Plan.parse(row[0]) if row else None

    def remember(self,key,stamp,remaining):
        """保存一份固定次数余项。待核时保留原内容，仅成功结算才能推进份数。"""
        self._slot(key)
        if remaining is not None and (type(remaining) is not Plan or not remaining.rows or
                                      any(item.runs is None for item in remaining.rows)):
            raise ValueError("只可记录已经分配的固定次数")
        with self.observation():
            self._bound(key)
            self.db.execute("INSERT OR REPLACE INTO remainder VALUES(?,?,?)",
                            (key,stamp,remaining.dumps() if remaining is not None else None))

    def leftover(self,key,now):
        """返回本游戏日且时钟正常的一份余项草稿，绝不带授权或恢复键鼠动作。"""
        self._slot(key)
        # 对早期只读库兼容，读历史不触发建表或升级。
        if not self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='remainder'").fetchone():
            return None
        # 草稿只决定本轮要做的项目，能否继续由游戏现有精力决定。
        row=self.db.execute("SELECT stamp,payload FROM remainder WHERE profile=?",(key,)).fetchone()
        if (not row or not row[1] or type(row[0]) is not int or not 0<row[0]<=now
                or day(row[0])!=day(now)):
            return None
        plan=Plan.parse(row[1])
        if (not plan.rows or any(item.runs is None for item in plan.rows) or plan.maximum!=plan.cap
                or plan.travel!="off" or plan.cases or plan.stabilizers or plan.hotel_weekly or plan.hotel_energy):
            raise ValueError("余项记录已变化，请重新编排")
        return plan

    def note(self,key,stamp,*,login=False,estate=False,spent=0,meter=None,progress=None,confirmed=False):
        """按游戏日去重登录，只记地产冷却回执和逐份结清的精力，不推测手动游玩进度。"""
        self._slot(key)
        if type(spent) is not int or spent not in (0,COST,2*COST,CASE_COST) or any(type(v) is not bool for v in (login,estate,confirmed)):
            raise ValueError("不支持的周常进度")
        self._progress(key,stamp,login,estate,spent,meter,progress,confirmed)

    def note_hotel(self,key,stamp,first,last,spent):
        """与余额和余项同事务记本局实耗。每号只留最后结清的 TAKE 确认行，清周分不重置。"""
        if (not self._observing or not self.db.in_transaction or self.profile!=AUTO or owner_mode(key)!=AUTO
                or any(type(v) is not int for v in (first,last,stamp,spent)) or not 0<first<=last
                or not 0<stamp<4102444800 or not 0<spent<=MAX_ENERGY or spent%HOTEL_COST):
            raise ValueError("旅馆实收的账号、确认行或消耗不符")
        saved=self.db.execute(
            "INSERT INTO hotel_charges(profile,last,stamp) VALUES(?,?,?) ON CONFLICT(profile) DO UPDATE SET "
            "last=excluded.last,stamp=excluded.stamp WHERE hotel_charges.last<? AND hotel_charges.stamp<=excluded.stamp",
            (key,last,stamp,first))
        if saved.rowcount!=1:
            raise RuntimeError("旅馆领取已记账或次序发生变化，未重复扣减")
        self._progress(key,stamp,True,False,spent,None,None,False)

    def _progress(self,key,stamp,login,estate,spent,meter,progress,confirmed):
        """普通回执逐笔更新，旅馆同局多次实收合并更新一次。两种来源各自核验金额。"""
        # 一周七个位保存登录日，同日重复运行只置一次。新周第一次记录直接重建本周值。
        mask=(1<<day(stamp).weekday()) if login else 0
        with self.observation():
            self._bound(key)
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
                            (self._slot(key),week(stamp))).fetchone()
        if not row:
            return 0,0,0
        if any(type(n) is not int or n<0 for n in row) or row[0]>127:
            raise ValueError("本周记录异常")
        return row[0].bit_count(),row[1],row[2]
