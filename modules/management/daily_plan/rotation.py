"""一次确认一组角色。顺序和参与选择可保存，任务、当次用药及登录许可只在本轮生效。"""
from contextlib import closing
from dataclasses import dataclass, asdict, replace
import hashlib
import time

from modules.management.daily_plan import daily_plan as dp
from modules.management.resources.book import Book
from modules.management.resources import energy_clock as ec
from modules.session.account import profiles, vault


@dataclass(frozen=True)
class Preferences:
    enabled:bool=False
    current_first:bool=True
    skip_errors:bool=True
    return_first:bool=False

    def __post_init__(self):
        if any(type(flag) is not bool for flag in vars(self).values()):
            raise ValueError("轮换开关格式不正确，请重新设置。")


@dataclass(frozen=True,repr=False)
class Row:
    account:vault.Account
    enabled:bool
    plan:dp.Plan|None
    balance:str
    activity:str
    status:str
    today:dp.Plan|None


@dataclass(frozen=True,repr=False)
class Entry:
    token:str
    plan:dp.Plan|None
    number:int  # 仅供显示，账号身份始终由本机绑定与游戏 UID 确认。


@dataclass(frozen=True,repr=False)
class Batch:
    entries:tuple[Entry,...]
    read_only:bool
    current_first:bool
    skip_errors:bool
    return_first:bool


def _choices(rows):
    selected={}
    for token,enabled in rows:
        if not vault.valid_token(token) or token in selected or type(enabled) is not bool:
            raise ValueError("请检查参与轮换的账号和顺序。")
        selected[token]=enabled
    return selected


def preferences():
    """首次只读取偏好。不把新加入的账号自动补入一份已指定名单。"""
    raw=vault.rotation_options()
    if raw is None:
        return {},Preferences()
    ordered,flags=raw
    return _choices(ordered),Preferences(**flags)


def save_preferences(ordered,prefs):
    if type(prefs) is not Preferences:
        raise ValueError("轮换设置不完整。")
    vault.save_rotation_options(tuple(_choices(ordered).items()),asdict(prefs))


def signature(plan):
    """常用计划序列化本来就排除本次用药，临时瓶数变化不重置当天已做的关卡。"""
    return hashlib.sha256(plan.dumps().encode("utf8")).hexdigest()


def _history(book,day,owner=None):
    """列表一次取齐，执行和结算只查本号。只读打开旧版账本时不建表。"""
    if book.readonly and not book.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='rotation_day'").fetchone():
        return {}
    sql="SELECT profile,signature,state,remaining FROM rotation_day WHERE day=?"
    args=(day.isoformat(),)
    if owner is not None:
        sql+=" AND profile=?"
        args+=(owner,)
    return {key:(sig,state,remaining) for key,sig,state,remaining in book.db.execute(sql,args)}


def _mark(book,owner,day,sig,state,remaining_sig=None):
    """每个角色只留最新一轮。付款时同余项原子更新，断电后不能用整份计划覆盖已领进度。"""
    book.db.execute("INSERT OR REPLACE INTO rotation_day VALUES(?,?,?,?,?)",
                    (owner,day.isoformat(),sig,state,remaining_sig))


def track_rows(book,stop,owner,day,remaining,skipped):
    """只在单号原有体力事务中记录对应的余项指纹，不额外抓图、读余额或提交事务。"""
    record=getattr(stop,"_maid49_rotation_record",None)
    if record and record[:2]==(owner,day):
        state="执行中有跳过" if record[3] or skipped else "执行中"
        _mark(book,owner,day,record[2],state,signature(remaining) if remaining else None)


def _status(info):
    state=info[1]
    if state=="执行中有跳过":
        return "有余项和跳过" if info[2] else "待收尾有跳过"
    if state=="执行中":
        return "有余项" if info[2] else "待收尾"
    return state


def load():
    """账号列表只在打开、编辑或整轮收尾后读取本机资料。状态用于展示，实际余额由原任务读取。"""
    choices,prefs=preferences()
    index={key:i for i,key in enumerate(choices)}
    accounts=sorted(vault.accounts(),key=lambda a:index.get(a.token,len(index)))
    today=ec.day(int(time.time()))
    details={}
    if accounts and profiles.PATH.is_file():
        with closing(Book(readonly=True,nowait=True)) as book:
            history=_history(book,today)
            drafts=dict(book.db.execute("SELECT profile,payload FROM drafts"))
            readings=dict(book.db.execute("SELECT profile,value FROM readings WHERE pending=0"))
            meters={k:score for k,t,score in book.db.execute("SELECT profile,stamp,score FROM daily_status")
                    if score is not None and ec.day(t)==today}
            for account in accounts:
                key=account.owner
                try:
                    plan=dp.Plan.parse(drafts[key]) if key in drafts else None
                    active=plan
                    info=history.get(key)
                    if plan is None:
                        status="未存计划"
                    elif info and info[0]==signature(plan):
                        status=_status(info)
                        active,_=_resume(book,key,plan,info)
                    else:
                        status="日常待执行"
                except ValueError:
                    plan,active,status=None,None,"计划格式异常"
                details[key]=(plan,str(readings[key])+"/240" if key in readings else "—",
                              str(meters[key])+"/100" if key in meters else "—",status,active)
    return tuple(Row(a,choices.get(a.token,not choices),*details.get(a.owner,(None,"—","—","未存计划",None)))
                 for a in accounts),prefs


def validate(batch,settings):
    """两端只接受指定的单号日常或纯读数，不给待机、领奖和其他玩法附加入口。"""
    if (type(batch) is not Batch or type(batch.entries) is not tuple or not batch.entries
            or any(type(v) is not bool for v in (batch.read_only,batch.current_first,
                                                 batch.skip_errors,batch.return_first))
            or settings.profile!=profiles.AUTO or settings.switch_id or settings.plan_owner is not None
            or settings.required_profile is not None or settings.resume or settings.hotel_mode
            or settings.footprints==batch.read_only or batch.read_only and settings.auto_monthly):
        raise ValueError("请在开启识别 UID 后，选择本次要轮换的账号和任务。")
    from modules.management.daily_plan import daily_runner
    tokens=set()
    for entry in batch.entries:
        if (type(entry) is not Entry or not vault.valid_token(entry.token) or entry.token in tokens
                or type(entry.number) is not int or entry.number<1):
            raise ValueError("轮换条目无效或重复，请重新选择。")
        tokens.add(entry.token)
        if batch.read_only:
            if entry.plan is not None:
                raise ValueError("轮换更新体力不能附带日常计划。")
        else:
            daily_runner.validate(entry.plan,settings)


def topics(batch):
    from modules.management.resources import receipts
    if batch.read_only:
        return receipts.preflight_topics("energy_read",None,False)
    result=set()
    for item in batch.entries:
        result.update(receipts.preflight_topics("daily_plan",item.plan))
        if item.plan.cases:
            result.add("case_run")
    return tuple(result)



def _free_only(plan):
    """已结清挑战的同日续跑只保留当时尚未完成的免费阶段，绝不重复领副本。"""
    return replace(plan,rows=(),cases=(),cap=0,stabilizers=0,hotel_energy=False,
                   hotel_lead=plan.hotel_lead if plan.hotel_weekly else dp.KEEP_LEAD,
                   hotel_continue=plan.hotel_continue and plan.hotel_weekly)


def remaining(owner,plan,day,sig):
    """按本号当天同一份计划返回要做的行和此前确实跳过的副本。只用原有日常余项。"""
    if not profiles.PATH.is_file():
        return plan,False
    with closing(Book(readonly=True)) as book:
        info=_history(book,day,owner).get(owner)
        if not info or info[0]!=sig:
            return plan,False
        return _resume(book,owner,plan,info)


def _resume(book,owner,plan,info):
    """展示和实际续跑从同一份当日记录计算，预览复用列表已经打开的只读账本。"""
    _,state,expected=info
    skipped=state in ("执行中有跳过","有余项和跳过","有跳过")
    if state in ("已完成","仅副本跳过"):
        return None,state=="仅副本跳过"
    if state in ("等待周本","未分配"):
        return plan,False
    if expected:
        todo=book.leftover(owner,int(time.time()))
        if todo and signature(todo)==expected:
            # 只交出原号余项，药量来自本次确认，不能继承上次许可。
            return replace(plan,rows=todo.rows,reserve=todo.reserve,cap=todo.cap,cases=(),
                           hotel_weekly=False,hotel_energy=False,hotel_continue=todo.hotel_continue,
                           hotel_lead=todo.hotel_lead),skipped
        # 余项被单号任务改动，不能重跑或把原挑战说成已全部完成。
        skipped=True
    return _free_only(plan),skipped


def _save_outcome(owner,sig,result,earlier_skip):
    """免费收尾不能消掉已跳过的普通本。跳过、余项和未读到体力分别记录。"""
    with closing(Book(profile=profiles.AUTO)) as book,book.observation():
        current=_history(book,result.day,owner).get(owner)
        extra=current[2] if current and current[0]==sig else None
        # 首读失败没有分配普通行。下次仍可做原任务，已有余项时只恢复原余项。
        no_balance=bool(result.skipped and result.reading is None and not result.completed)
        skipped=earlier_skip or bool(result.skipped and not no_balance)
        if result.remaining_plan and result.remaining_plan.cases:
            state="等待周本"
        elif result.remaining_plan is not None or extra:
            state="有余项和跳过" if skipped else "有余项"
        elif no_balance:
            state="未分配"
        elif skipped:
            # 已做完可执行项目时，重复提交不再为一张未开通的地图登录和重走免费菜单。
            done=result.activity_complete and not result.missed_free and result.coffee_unmet is None
            state="仅副本跳过" if done else "有跳过"
        elif result.complete:
            state="已完成"
        elif result.missed_free or result.coffee_unmet is not None:
            state="日常待补"
        else:
            state="足迹未齐"
        _mark(book,owner,result.day,sig,state,extra)
    return state


def _verified_order(batch):
    """每次执行只解封入选条目的展示资料，不读密码。首号顺序优先采用最近一次实际记录。"""
    rows=[]
    seen=set()
    for item in batch.entries:
        try:
            account=vault.selected(item.token)
        except ValueError:
            if not batch.skip_errors:
                raise
            account=None
        if account:
            if account.owner in seen:
                raise ValueError("同一角色不能在这一轮重复执行。")
            seen.add(account.owner)
        rows.append((account,item))
    if batch.current_first and profiles.PATH.is_file() and len(rows)>1:
        with closing(Book(readonly=True)) as book:
            last=book.db.execute("SELECT profile FROM energy_display WHERE id=1").fetchone()
        if last:
            rows.sort(key=lambda pair:not pair[0] or pair[0].owner!=last[0])
    return rows


def _read(stop,settings,game,owner,log,notify):
    """执行现有更新体力入口。一次预检交出已切换的窗口，不跑日常、不领月卡。"""
    from modules.management.orchestration import tasks
    from modules.session.preflight import full_daily
    options=replace(settings,auto_monthly=False,footprints=False)
    target=full_daily.prepare_game(stop,log,options,20,kinds=tasks.receipts.preflight_topics("energy_read",None,False),
                                  on_update=notify,bound_game=game,expected_account=owner,task_key="energy_read")
    full_daily.check_stop(stop)
    text=tasks.execute("energy_read",stop,log,settings=options,expected_game=target,
                       expected_account=owner,on_update=notify)
    return target,text


def _reset_account(stop):
    """只重置上一个角色的临时信息。F9、原窗口、客户端版本、按键看护和未清回执全轮共用。"""
    stop._maid49_menu_returns=0
    for name in ("_maid49_income_issued","monthly_attempted","monthly_day","_maid49_diag_group",
                 "_maid49_rotation_record"):
        vars(stop).pop(name,None)


def _safe_to_continue(stop,error):
    """普通异常已在单号的公共层处理并松键。下个角色必须经主菜单和核号重新交接。"""
    from modules.control import desktop
    from modules.control.vision import vision
    from modules.recovery import incidents
    if (stop.is_set() or getattr(stop,"_maid49_rotation_pending",False)
            or desktop.release_warning(error) or incidents.stopping(error) is not None):
        return False
    for exc in incidents.causes(error,context=True):
        if isinstance(exc,(desktop.InputPending,desktop.Obscured,desktop.Stopped,vision.ManualNotice,
                           desktop.ReleaseUnconfirmed,ec.AccountUnreadable)) or getattr(exc,"delivery_unknown",False):
            return False
    return True


def run(batch,settings,style,stop,log,notify,day):
    """一个任务线程、一份停止事件，逐号交给现有日常和纠错入口。只回传一次整轮终态。"""
    from modules import registry
    from modules.management.daily_plan import routine_cycle,standby
    from modules.session.account import switching
    routine_cycle._guard(stop,day)
    pending=_verified_order(batch)
    # 只在本次已选的绑定间调序，绝不根据上次余额签发实际核号结果。
    by_owner={a.owner:a for a,item in pending if a}
    game=getattr(stop,"_maid49_opened",None)
    stop._maid49_rotation_first=None
    stop._maid49_rotation_candidates=set(by_owner) if batch.current_first else set()
    stop._maid49_rotation_pending=False
    stop._maid49_day=day
    total=len(pending)
    results=[]
    complete=missed=partial=only_skips=0
    has_skips=has_remaining=False
    last_owner=None
    log(f"账号轮换 · 共 {total} 个账号 · "+("只更新体力" if batch.read_only else "按各自保存的计划执行"))
    try:
        while pending:
            routine_cycle._guard(stop,day)
            account,item=pending.pop(0)
            label=f"账号 {item.number:02d}"
            step=f"轮换 {len(results)+1}/{total} · {label}"
            if account is None:
                log(step+" · 本机绑定已变化，保留该号计划")
                missed+=1
                results.append(label+" 绑定有变")
                continue
            owner=account.owner
            _reset_account(stop)
            notify("rotation_row",(owner,"读取体力" if batch.read_only else "执行中"))
            options=replace(settings,switch_id=item.token)
            # 第一号进入预检时才知道当前游戏角色。只在未送出登录或领取时允许一次调序。
            stop._maid49_rotation_candidates.intersection_update(a.owner for a,it in pending if a)
            log(step+(" · 更新体力" if batch.read_only else " · 今日计划"))
            try:
                with standby._order_scope(stop,log):
                    stop._maid49_requested_account=account
                    if not batch.read_only:
                        sig=signature(item.plan)
                        active,earlier_skip=remaining(owner,item.plan,day,sig)
                        if active is None:
                            if earlier_skip:
                                log(step+" · 今日仅有跳过的副本，其余已完成，不重复执行")
                                notify("rotation_row",(owner,"仅副本跳过"))
                                results.append(label+" 仅副本跳过")
                                only_skips+=1
                                has_skips=True
                                continue
                            log(step+" · 今天的同一份计划已完成，不重复执行")
                            notify("rotation_row",(owner,"已完成"))
                            results.append(label+" 今日已完成")
                            complete+=1
                            continue
                        if active!=item.plan:
                            log(step+" · 本日执行过，跳过已经结算的挑战")
                        stop._maid49_rotation_record=(owner,day,sig,earlier_skip)
                    latest=[]
                    def report(kind,data):
                        # 只在本号汇总里使用最终足迹，最后一号不能代表整批。
                        if kind=="activity_result":
                            return
                        if kind=="energy" and data[0]==owner:
                            latest[:]=[data[1]]
                        notify(kind,data)
                    try:
                        if batch.read_only:
                            game,summary=_read(stop,options,game,owner,log,report)
                            if not latest or latest[0].pending:
                                raise RuntimeError("当前账号的体力结果未读清。")
                            state=f"体力 {latest[0].value}/240"
                            complete+=1
                        else:
                            result=routine_cycle.run(active,options,stop,log,report,style=style,
                                                     expected_account=owner,bound_game=game)
                            if result.account!=owner or result.day!=day:
                                raise RuntimeError("本号回执的账号或游戏日已变化。")
                            game,summary=result.game,result.summary
                            state=_save_outcome(owner,sig,result,earlier_skip)
                            if state=="已完成":
                                complete+=1
                            elif state=="仅副本跳过":
                                only_skips+=1
                                has_skips=True
                            else:
                                partial+=1
                                has_skips|=state in ("有跳过","仅副本跳过","有余项和跳过","日常待补","未分配")
                                has_remaining|=state in ("有余项","有余项和跳过","等待周本","足迹未齐")
                                if earlier_skip:
                                    summary+="\n本日先前跳过的挑战仍未完成，未补扣体力。"
                        last_owner=owner
                    except switching.PreferCurrent as change:
                        # 此时原号已在主菜单，上一段只做了读号。保留原窗口，真正执行前核对新任务。
                        game=change.game
                        notify("rotation_row",(owner,"排队中"))
                        pending.insert(0,(account,item))
                        pending.sort(key=lambda pair:not pair[0] or pair[0].owner!=change.owner)
                        stop._maid49_rotation_candidates.clear()
                        log("当前登录角色也在轮换中，优先运行，省去一次退出和登录。")
                        continue
                    notify("rotation_row",(owner,"已读体力" if batch.read_only else state))
                    log(step+" · "+summary)
                    results.append(label+" "+state)
            except Exception as exc:
                routine_cycle._guard(stop,day)
                if not batch.skip_errors or not _safe_to_continue(stop,exc):
                    log(step+" · 已保留现场，后续账号尚未启动")
                    raise
                missed+=1
                notify("rotation_row",(owner,"待处理"))
                results.append(label+" 待处理")
                log(step+" · "+registry.task_error(exc))
                log("已记录本号异常，下一号按当前画面重新定位，不重复上一号的资源操作。")
                # 下一号只用原窗口凭据或切号成功后的新实例，不回退到旧窗口。
                game=getattr(stop,"_maid49_opened",None) or getattr(stop,"_maid49_rotation_window",None) or game
                last_owner=None
            routine_cycle._guard(stop,day)
        first=by_owner.get(stop._maid49_rotation_first)
        if batch.return_first and first and first.owner!=last_owner and last_owner is not None:
            _reset_account(stop)
            log("账号轮换 · 正在切回开始时的角色，只更新体力")
            with standby._order_scope(stop,log):
                stop._maid49_requested_account=first
                game,_=_read(stop,replace(settings,switch_id=first.token),game,first.owner,log,notify)
            log("账号轮换 · 已切回初始账号")
        routine_cycle._guard(stop,day)
        counts=[f"共 {total} 个账号"]
        if complete:
            counts.append(f"{'体力已读' if batch.read_only else '全部完成'} {complete}")
        if only_skips:
            counts.append(f"日常达标、仅副本跳过 {only_skips}")
        if partial:
            counts.append(f"未全部完成 {partial}")
        if missed:
            counts.append(f"待处理 {missed}")
        concise="轮换结束 · "+"，".join(counts)
        for text in results:
            log("轮换汇总 · "+text)
        return concise,(bool(missed) or has_skips,has_remaining)
    finally:
        for name in ("_maid49_rotation_first","_maid49_rotation_candidates","_maid49_rotation_pending",
                     "_maid49_rotation_window","_maid49_rotation_record","_maid49_day"):
            vars(stop).pop(name,None)
