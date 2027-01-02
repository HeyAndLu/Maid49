"""输入任务专用看护。窗口互斥区持有一个实例，不与 GUI、截图或模型线程共用等待循环。"""
from dataclasses import dataclass
import threading
import time

from modules.control import desktop, evidence
from modules.recovery import clicks, incidents, restart, retrying, run_trace
from modules.control.vision import position, vision
from modules.control import input_release
from modules.control import safety, session_guard


# 沿用运行器的 15 毫秒急停周期。锁屏和进程复核各自限频，真正发送前另做同步复查。
POLL=.015
SESSION_PERIOD=.075
VERSION_PERIOD=.45
# 看护更新延迟时先停发。业务线程自己读取时钟不能代替独立急停消息。
PULSE_LIMIT=session_guard.MAX_GAP_MS/1000
# 仅慢速写入咖啡消费回执时再核实一次原票和当前目标。耗时不撤销输入。
REVIEW_AT=.09
# 检查修饰键及左右中键，只读“正按住”位。脚本自己持有的组合键由 Ownership 排除。
MODIFIERS=(0x10,0x11,0x12,0x5b,0x5c,1,2,4)
# 这些原始标记都由业务在进入控制器前建立，并在本步返回后撤销。托管握手不能更换它们。
CLICK_MARKS={"stage_claim":"_stage_reward","mail_claim":"_mail_read","coffee_report":"_coffee_delivered",
             "material_list":"_material_target","gear_catalog":"_gear_card",
             "vine_guide":"_vine_guide_expected","vine_tutorial":"_lesson","dismiss":"_daily_gift",
             "monthly_claim":"_monthly","monthly_close":"_monthly"}


def _table_context(ctx):
    """红藤的真实失焦仍归牌局等待器处理，平移检测不延续任何输入许可。"""
    state=vars(ctx)
    return (state.get("vine_focus") is not None or str(state.get("task_id","")).startswith("vine")
            or ctx.phase.startswith("vine"))


def _store_cursor(ctx,proof,frame,cursor):
    """核实红藤原店的实际指针同时在原按钮和本次复核按钮内。只比较已有凭据，不在松键锁内取帧。"""
    if (not proof or proof.kind!="核实原店" or proof.phase!="vine_shop" or ctx.task_id!="vine"
            or ctx.phase!=proof.phase or frame is None or frame is proof.frame):
        return False
    mark=vars(ctx).get("_vine_store")
    if (not mark or mark[0] is not proof.frame or mark[3]!=ctx.focus_epoch or mark[4]!=ctx.delivered
            or proof.target!=(mark[1].x,mark[1].y)):
        return False
    button,order=mark[1:3]
    verified=getattr(order,"reviewed",None)
    if not verified or verified[0] is not frame or order.point!=proof.target:
        return False
    original=button.sample if button.text=="购买" else button.bounds
    for rect in (original,verified[1]):
        if not rect:
            return False
        left,top,right,bottom=rect
        if not (0<=left<right<=position.WIDTH and 0<=top<bottom<=position.HEIGHT):
            return False
        x0,y0=ctx.game.point(left,top)
        x1,y1=ctx.game.point(right-1,bottom-1)
        if not (x0<=cursor[0]<=x1 and y0<=cursor[1]<=y1):
            return False
    return True


@dataclass(frozen=True,eq=False,repr=False)
class _RoomReview:
    """只供红藤免费选档。开始、继续、结算和商店都不持有这一行的两帧交集。"""
    binding:tuple
    frame:object
    bounds:tuple
    action:object
    owner:tuple

    def bound(self,ctx,proof,frame,action):
        state=vars(ctx)
        return (ctx.task_id=="vine" and ctx.phase==proof.phase=="vine_select" and proof.kind=="竞秘包厢"
                and self.binding is state.get("_vine_room_target") and self.binding[1] is proof.control
                and proof.control.text.startswith("难度") and proof.frame is ctx._frame
                and frame is self.frame and frame is not proof.frame and not frame.flags.writeable
                and action is self.action is ctx._watch.pending_click() and action.game is ctx.game
                and action.point==(proof.control.x,proof.control.y)
                and not (action.restricted or action.retries or action.attempted or action.observe_only)
                and self.owner==(state.get("_menu_owner"),state.get("cycle_owner"))
                and not ctx._watch._result_pending())

    def landing(self,ctx,proof,frame,action,cursor,target):
        if not self.bound(ctx,proof,frame,action) or target!=ctx.game.point(*action.point):
            return None
        x,y=position.client_point(ctx.game.origin,ctx.game.size,cursor)
        left,top,right,bottom=self.bounds
        if 0<=left<=x<right<=position.WIDTH and 0<=top<=y<bottom<=position.HEIGHT:
            return cursor,(x,y),(cursor[0]-target[0],cursor[1]-target[1]),self.bounds
        return None


@dataclass(frozen=True,eq=False,repr=False)
class _PanelReview:
    """只在一次普通导航签发中持有本次临按标签和原绑定。未发送可重定位，不把框留给下一次。"""
    binding:tuple
    frame:object
    button:vision.Label
    action:object
    ledger:object
    owner:object
    session:object
    account:object

    def bound(self,ctx,proof,frame,action):
        """托管期间只查内存。已发、补点、持票、换号或换页均不能借此接收非中心实鼠。"""
        state=vars(ctx)
        return (proof.kind=="局部导航" and self.binding is state.get("_local_nav")
                and self.binding[0] is proof.frame is ctx._frame and self.frame is frame and frame is not proof.frame
                and not (frame.flags.writeable or proof.frame.flags.writeable)
                and self.binding[1]==proof.phase==ctx.phase and self.binding[2]==proof.target==self.action.point
                and self.action is action is state.get("_last_click") and action.game is ctx.game
                and action.epoch==ctx.frame_epoch==ctx.focus_epoch and action.before==ctx.delivered
                and action.phase==ctx.phase and action.task==ctx.task_id
                and not (action.restricted or action.retries or action.requested or action.finished or action.observe_only)
                and self.ledger is state.get("ledger") and self.owner==getattr(self.ledger,"owner",None)
                and self.session is state.get("energy_session") and self.account==getattr(self.session,"key",None)
                and not (self.owner and self.account and self.owner!=self.account)
                and state.get("_sent",False) is not None and not ctx._watch._result_pending()
                and not any(state.get(k) is not None for k in ("_payment","_reward_quote","_reward_delivery",
                            "_combat","_dungeon_entry","coffee_ticket")))

    def landing(self,ctx,proof,frame,action,cursor,target):
        """物理像素中心反算到基准客户区。只用原帧和临按帧同名实测框的交集，不叠加搜索范围。"""
        from modules.control import screen_guard
        if (not self.bound(ctx,proof,frame,action) or not proof.control
                or not self.button or proof.control.text!=self.button.text):
            return None
        point=position.client_point(ctx.game.origin,ctx.game.size,cursor)
        for button in (proof.control,self.button):
            if button.sample is not None or not screen_guard._covers(button,point):
                return None
            left,top,right,bottom=button.bounds
            if not (0<=left<=button.x<right<=position.WIDTH and 0<=top<=button.y<bottom<=position.HEIGHT):
                return None
            # settings_gear 返回整块模板外接框，只有其检测到的半径 5 内孔可以作为齿轮中心。
            if proof.phase=="settings" and (point[0]-button.x)**2+(point[1]-button.y)**2>=5**2:
                return None
        # 现场图可能因隐私检查被拒。记录两框交集便于按原图坐标核对，不带识别文字。
        x,y,r,b=proof.control.bounds
        overlap=(max(x,left),max(y,top),min(r,right),min(b,bottom))
        return cursor,point,(cursor[0]-target[0],cursor[1]-target[1]),overlap


@dataclass(frozen=True,eq=False)
class _PreparedReview:
    """本次锁外复核的独立原图和单调时钟，不更新业务帧、原报价或输入序号。"""
    frame:object
    observed:float
    checked:float
    until:float


@dataclass(frozen=True,eq=False)
class _Emission:
    """只在原动作的锁外核验与系统调用之间传递，单次使用。"""
    ctx:object
    task:object
    game:object
    epoch:int
    delivered:int
    code:int
    proof:object
    submitted:tuple
    target:object
    frame:object
    click:object
    payment:object
    ledger:object
    session:object
    paid:bool
    hotel:bool
    review:_PreparedReview|None
    day_check:tuple|None
    tool:tuple|None
    nav_landing:tuple|None=None


class _CaseStart:
    """只在同一次未发出的周本左键内保留原关、四人名单和账本身份，不生成第二次开战意图。"""
    fields=("_case_party","case_entry","last_dungeon","case_order","formation","battle",
            "_combat_settings","ledger","energy_session","run_record","_case_party_deadline","_case_party_point",
            "_round_owner","_case_replay")

    def __init__(self,ctx,action):
        from modules.weekly import case_review
        state=vars(ctx)
        mark=state.get("_case_party")
        until=state.get("_case_party_deadline")
        if (not mark or mark[0] is not ctx._frame or len(mark[1])!=4 or not all(mark[1])
                or action is None or action.point is None or action.point!=state.get("_case_party_point")
                or until is None or not case_review.replay_permitted(ctx)):
            raise RuntimeError("周本原备战画面、四人名单或开始位置无效")
        # 原备战帧上由 case_review.start_point 识别。锁内只比对这次冻结的实际请求。
        self.point=action.point
        self.action=action
        self.original=tuple(state.get(key) for key in self.fields)
        self.replay=state.get("_case_replay")
        self.owner=getattr(state.get("ledger"),"owner",None)
        # 只使用 staging 的原始截止。补读、焦点恢复和重新签发都不得重置。
        self.deadline=min(ctx.end,until)
        budget=state.get("_read_budget")
        self.budget=budget if budget is not None else [0]

    def relocated(self,ctx,action):
        """只在原备战循环明确撤销未发请求后换一张原队伍新图，不恢复旧落点或旧许可。"""
        old=self.action
        mark=vars(ctx).get("_case_party")
        prior=self.original[0]
        # 明确未发的重定位和已发未生效的补点共用原队伍、截止和账号。两者的输入序号不同。
        repair=clicks.missed_retry(ctx,action) and action.retry_of is old
        if (not mark or mark is prior or mark[0] is prior[0] or mark[1]!=prior[1]
                or action is None or action is old or action.before!=ctx.delivered
                or action.before!=old.before+int(repair)
                or old.phase!=action.phase or old.task!=action.task or old.point!=self.point
                or old.attempted!=repair or bool(old.sent_at)!=repair or old.uncertain or old.finished
                or old.retries or old.requested or not old.restricted
                or ctx._committing or ctx._watch.held.active or not ctx.same_window_after_shift(old.game,old.epoch)
                or vars(ctx).get("_read_budget") is not self.budget or not self.owner
                or self.owner!=ctx.ledger.owner or self.owner!=ctx.energy_session.key
                or any(vars(ctx).get(key) is not value for key,value in zip(self.fields,self.original)
                       if key not in ("_case_party","_case_party_point"))):
            raise retrying.FrameChanged("周本重定位前原队伍、消息、时限或账号有变，未开战")
        current=_CaseStart(ctx,action)
        current.deadline=min(self.deadline,current.deadline)
        return current

    def matches(self,ctx,action):
        """托管锁内只核内存身份、未发送状态及时间。发出、替换、计数或聚焦变化均不可恢复。"""
        state=vars(ctx)
        return (action is self.action and not action.attempted and not action.requested and action.restricted
                and (not action.retries or clicks.missed_retry(ctx,action))
                and action.point==self.point==state.get("_case_party_point") and ctx.phase=="case_party" and ctx.task_id=="case_run"
                and ctx.paid and ctx.game==state.get("_guard_game") and ctx.frame_epoch==ctx.focus_epoch
                and not ctx.focus_pending.is_set() and time.monotonic()<self.deadline
                and all(state.get(k) is v for k,v in zip(self.fields,self.original))
                and bool(self.owner) and self.owner==ctx.ledger.owner==ctx.energy_session.key
                and not ctx.claim_attempted and not state.get("case_started") and not state.get("_sent")
                and not state.get("_reward_opened") and not state.get("_case_received")
                and not getattr(ctx.run_record,"pending",True) and ctx.energy_session._pending_ticket is None
                and (self.replay is None or self.replay.permits(ctx))
                and all(state.get(k) is None for k in ("_payment","cost_token","_reward_quote","_monthly",
                        "_reward_delivery","_reward_success","_reward_result","_dungeon_entry")))

    def check(self,ctx,action):
        """锁外核对本次授权和未结账目，原关、模式和实测阵容还会由周本 ready 逐帧审核。"""
        from modules.combat import combat
        from modules.weekly import case_review
        offer=vars(ctx).get("case_entry")
        if (not self.matches(ctx,action) or not isinstance(offer,case_review.Entry)
                or ctx.last_dungeon!=(offer.name,offer.tier) or offer.remaining<=0 or offer.energy<case_review.PRICE
                or vars(ctx).get("case_order") is not None and not ctx.case_order.match(offer)
                or ctx.ledger.pending() or not ctx.energy_session.case_ready(ctx) or not combat.confirmed(ctx)):
            raise retrying.FrameChanged("周本开战时限、原关、账号、队伍或账目有变，未按下")


@dataclass(frozen=True)
class _Caption:
    """仅用于原窗失焦时的非客户区单击，绝不当成游戏点击或消费的回执。"""
    game: desktop.Game
    foreground: int
    epoch: int
    point: tuple
    manual: bool
    day_check: tuple|None


@dataclass
class _Walk:
    """只引用已送达的一笔方向键。临时转镜不改变这笔原始回执。"""
    code:int
    receipt:object
    game:object
    epoch:int
    delivered:int
    segment:tuple
    interrupted:float=0.
    gap_ms:int=0
    deadline:float=0.
    released:float=0.


class Watch:
    """使用专用线程和只松键的子进程处理停止、短按 F9、焦点、锁屏、休眠与异常退出。"""

    def __init__(self,ctx):
        """ctx 提供停止事件和当前范围。初始化不读取桌面，start 才启动看护。"""
        self.ctx=ctx
        self.stop=ctx.stop
        self.lease=session_guard.desk
        self.done=threading.Event()
        self.ready=threading.Event()
        self.armed=threading.Event()
        self.clock=session_guard.Clock()
        # 任务线程与窗口通知会同时看到切窗。只串行修改失焦状态，松键和等候不占此锁。
        self.focus_lock=threading.Lock()
        self.bind_lost=threading.Event()
        # 看护回调和托管握手只登记一次。等执行线程空手且离开托管锁后再交给公共现场模块。
        self.pending_scene=None
        # 看护线程的退出异常与业务首图分开移交，不能挤掉先前的判断帧。
        self.monitor_error=None
        self.monitor_detail=None
        self.link_fault={}
        self.pending_lifts=[]
        self.watchdog_delay=None
        self.emergency=None
        self._idle_gap_ms=0
        self._reported_gap_ms=0
        self._idle_after=0.
        self._idle_check_note=""
        self._walk=None
        self.shifted_combat=None
        # 保留临按实际核对过的遮号帧，指针偏移和托管拒绝没有新的识别帧，不能在失败后补拍。
        self.review_frame=None
        self.case_start=None
        self.peak_binding=None
        self.owner_thread=threading.get_ident()
        self.thread=None
        self.relay=None
        self.held=None
        self._caption=None
        self.seal=None
        self.closed=False
        # 停机原因和清理证据互相独立。保留首个未获确认的异常，不能让稍后一次成功覆盖它。
        self.release_error=None
        self.session_at=0.
        self.check_at=0.
        self.target=None
        self.proof=None
        self.confirmed=None
        self.pulse=None

    def _attach_seal(self,ctx):
        """慢摘要前固定实例与文件身份。只有 WindowMoved 可在无授权、无持键时限时重验。"""
        original=current=ctx.game
        expected=getattr(self.stop,"_maid49_window_identity",None)
        allow=bool(ctx.auto_focus and not _table_context(ctx))
        self.bind_lost.clear()
        if desktop.gui.GetForegroundWindow()!=original.hwnd or desktop.gui.IsIconic(original.hwnd):
            self.bind_lost.set()
        limit=min(ctx.end,time.monotonic()+20.)
        moved=False
        while True:
            self.verify(foreground=False)
            if time.monotonic()>=limit:
                raise desktop.WindowMoved("原窗口交接超时，未取得输入权")
            try:
                if expected is None:
                    # 与交接层使用同一组 PID、句柄、创建时间和文件元数据。只读身份不能代替版本核准。
                    expected=safety.client(current,hash_file=False).identity
                if moved:
                    if not allow and self.bind_lost.is_set():
                        self.fail("focus_lost")
                    if getattr(self.stop,"_maid49_window_identity",None) is None:
                        self.stop._maid49_window_identity=expected
                    current=desktop.rebind_game(original,current,self.stop,ctx.log,allow=allow,deadline=limit)
                if desktop.input_mismatch(current):
                    self.fail("permission")
                seal=safety.Seal(current,ctx.preferences)
                if (seal.identity!=expected or ctx.game is not original
                        or getattr(self.stop,"_maid49_window_identity",None) not in (None,expected)):
                    raise RuntimeError("交接期间原进程或文件身份已变化")
                if moved:
                    self.verify(foreground=False)
                    if time.monotonic()>=limit:
                        raise desktop.WindowMoved("原窗口交接已超时，未取得输入权")
                    if not allow and (self.bind_lost.is_set() or desktop.gui.GetForegroundWindow()!=original.hwnd):
                        self.fail("focus_lost")
                    ctx.game=current
                    ctx._frame=ctx._combat=ctx._click_observation=ctx._menu_mark=None
                    ctx._outside_pointer=ctx._seek_marker=ctx._seek_prompt=ctx._menu_park=None
                    ctx.last_frame=0.
                return seal
            except desktop.WindowMoved:
                if vars(ctx).get("story_wait") is True:
                    raise desktop.FocusChange() from None
                moved=True
                self.stop.wait(.10)
                current=desktop.Game.inspect(original.hwnd)
                if (current.pid,current.hwnd,current.size)!=(original.pid,original.hwnd,original.size):
                    raise RuntimeError("交接期间原进程、窗口或尺寸变化")

    def attach(self,ctx):
        """绑定同一任务的游戏本体。交接前不允许任何遗留持键，也不向启动器发放输入许可。"""
        if self.closed or self.stop is not ctx.stop or self.held is not None and self.held.active:
            raise RuntimeError("不允许交接运行中的输入")
        if type(ctx.game) is not desktop.Game:
            self.fail("build_changed")
        ctx.preferences.require(ctx.paid)
        self.flush_scene()
        self.owner_thread=threading.get_ident()
        self.armed.clear()
        if vars(self.ctx).get("_watch") is self:
            self.ctx._watch=None
        if self.pending_lifts:
            # 同一看护可能交给下个控制器。本步编号只能记在发出它的原控制器上。
            self._flush_lifts()
        self.ctx=ctx
        self.shifted_combat=None
        self.review_frame=None
        self.seal=None
        self.target=None
        self.proof=self.confirmed=None
        self.case_start=None
        self.peak_binding=None
        original=getattr(self.stop,"_maid49_window_identity",None)
        try:
            self.seal=self._attach_seal(ctx)
        except (desktop.Stopped,desktop.FocusChange,desktop.WindowMoved):
            raise
        except Exception as exc:
            if (vars(ctx).get("story_wait") is True and desktop.gui.IsWindow(ctx.game.hwnd)
                    and desktop.gui.IsIconic(ctx.game.hwnd)):
                raise desktop.FocusChange() from exc
            self.fail("build_changed",exc)
        finally:
            # 交接失败时不留下临时身份、输入权或控制器对旧看护的引用。独占区仍负责关闭看护。
            if self.seal is None and original is None:
                self.stop._maid49_window_identity=None
        ctx._watch=self

    def start(self):
        """启动看护并等待热键与应急进程就绪。任一准备步骤失败时没有按下权限。"""
        if self.thread is not None or self.closed or self.stop.is_set():
            self.fail("watchdog")
        self.thread=threading.Thread(target=self._run,name="输入看护",daemon=True)
        self.thread.start()
        if not self.ready.wait(3.) or self.stop.is_set() or not self.thread.is_alive():
            self.fail("watchdog")
        try:
            self.relay=input_release.Relay()
            self.held=input_release.Ownership(self.relay,self.before_down,self._release_failed,send=input_release.emit,
                                              before_emit=self._last_check,after_emit=self._accepted)
            self.held.on_rejected=self.declined_input
            self.held.on_revoked=self._withdraw_shift
            self.held.on_stopped=self.fail
        except input_release.RelayCloseError as exc:
            # 握手失败后即使尚未取得子进程对象，也要保留其清理未成功的证据。
            self._release_failed(exc)
            self.fail("release",exc)
        except Exception as exc:
            self.fail("release",exc)
        self.verify(foreground=False)

    def acquire(self):
        """只在目标已实际位于前台时开始监听切窗。中途丢失焦点后作废旧帧。"""
        self.verify(foreground=False)
        self.armed.set()
        self.verify()

    def pending_click(self,*,releasing=False):
        """只绑定当前预检或刚送达的这次松手，防止把键盘、滚轮故障算给前一击。"""
        action=vars(self.ctx).get("_last_click")
        if (action is None or action.finished or action.uncertain or bool(action.sent_at)!=releasing
                or action.before+int(releasing)!=self.ctx.delivered
                or action.phase!=self.ctx.phase or action.epoch!=self.ctx.focus_epoch
                or action.game!=self.ctx.game or action.task!=self.ctx.task_id):
            return None
        return action

    def _peak_binding(self,ctx):
        """本步的原票、原标记和未发左键只由咖啡工坊建立。托管锁内只核对这些对象，不读图或交易。"""
        state=vars(ctx)
        action=self.pending_click()
        mark=state.get("_peak_adjust")
        ticket=state.get("coffee_ticket")
        opened=state.get("_coffee_opened")
        if (not mark or ctx.task_id!="peak" or ctx.phase!="coffee_play" or not ctx.paid
                or action is None or not action.restricted or action.retries or action.requested
                or not ticket or ticket.name!="peak" or ticket.level is not None or ticket is not state.get("_payment")
                or mark.ticket is not ticket or mark.game is not ctx.game or mark.source is not ctx._frame
                or mark.epoch!=ctx.focus_epoch or mark.delivered!=ctx.delivered or time.monotonic()>=mark.deadline
                or ticket.owner!=ctx.ledger.owner or ticket.owner!=ctx.energy_session.key
                or not opened or opened[0] is not ticket or opened[1] is not ctx.game
                or state.get("_sent") is not True or state.get("_quote_epoch")!=ctx.focus_epoch
                or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set()
                or any(state.get(k) is not None for k in ("_coffee_prepared","_coffee_delivered","_coffee_claim_point",
                       "_coffee_before","_coffee_refresh","_coffee_result","_reward_quote","_coffee_choice",
                       "_brewing","_combat","_monthly","_return_intent","_peak_one","_coffee_ending",
                       "_coffee_leaving","_coffee_recovery"))):
            return None
        return mark,ticket,opened,action,ctx.game,ctx.ledger,ctx.energy_session

    def _peak_bound(self,ctx):
        bound=self.peak_binding
        current=self._peak_binding(ctx)
        return bool(bound and current and all(a is b for a,b in zip(bound,current)))

    def _coffee_payment(self,ctx,proof):
        """只核本次未发送的左键和内存凭据。余额来自刚通过 confirm_offer 的奖励页，不从开局票推算。"""
        state=vars(ctx)
        action=self.pending_click()
        ticket=state.get("_payment")
        intent=state.get("_coffee_intent")
        deadline=state.get("_coffee_payment_deadline")
        if (not intent or not deadline or time.monotonic()>=deadline or intent.ticket is not ticket
                or intent.game is not ctx.game or intent.epoch!=ctx.focus_epoch or intent.point!=proof.target
                or intent.task!=ctx.task_id or intent.phase!=ctx.phase or intent.delivered!=ctx.delivered
                or intent.ledger is not ctx.ledger or intent.session is not ctx.energy_session
                or intent.record is not ctx.run_record or intent.previous is action
                or intent.listing is not state.get("_coffee_listing" if ctx.phase=="coffee_start" else "_coffee_original")
                or intent.claim is not state.get("_coffee_claim_point") or intent.peak is not state.get("_peak_one")
                or intent.daily is not state.get("_daily_coffee")):
            return None
        if (not ticket or ticket is not state.get("coffee_ticket") or not ctx.paid
                or not ticket.owner or ticket.owner!=ctx.ledger.owner or ticket.owner!=ctx.energy_session.key
                or state.get("_sent") is not False or action is None or not action.restricted
                or action.retries or action.requested or proof.target is None
                or self.target!=ctx.game.point(*action.point) or self.review_frame is None
                or self.review_frame is proof.frame or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set()):
            return None
        if ctx.phase=="coffee_start":
            listing=state.get("_coffee_listing")
            if (not listing or not listing.button or action.point!=(listing.button.x,listing.button.y)
                    or state.get("_reward_quote") is not ticket or state.get("_quote_epoch")!=ctx.focus_epoch):
                return None
            return action,ticket,listing,intent,deadline,ctx.ledger,ctx.energy_session,self.review_frame,None
        current=state.get("_coffee_before")
        opened=state.get("_coffee_opened")
        button=state.get("_coffee_claim_point")
        if (ctx.phase!="coffee_claim" or action.point!=proof.target or state.get("_peak_adjust") is not None
                or ticket.name=="peak" and (ctx.task_id!="peak" or state.get("_peak_one") is None)
                or not opened or opened[0] is not ticket or opened[1] is not ctx.game
                or button is None or state.get("_coffee_epoch")!=ctx.focus_epoch
                or type(current) is not int or not ticket.cost<=current<=300
                or any(state.get(k) is not None for k in
                       ("_coffee_prepared","_coffee_refresh","_coffee_delivered","_coffee_result","_reward_quote"))):
            return None
        return (action,ticket,opened,button,state.get("_coffee_original"),state.get("_peak_one"),
                intent,deadline,ctx.ledger,ctx.energy_session,self.review_frame,current)

    def _reason(self,error,default):
        """真实实战失效单列。NavChanged 等也继承 CombatChanged，不可误记成出招。"""
        if (type(error) is evidence.CombatChanged or isinstance(error,(evidence.FrameUnclear,vision.TimedOverlay))
                or vision.dark_frame(error)):
            ctx=self.ctx
            if (ctx.phase in evidence.COMBAT and ctx._combat is not None or ctx.phase=="combat_tool"
                    or getattr(vars(ctx).get("hotel_action"),"kind",None)=="实战"
                    or self.proof is not None and self.proof.phase==ctx.phase and self.proof.kind=="实战"):
                return "battle"
        return default

    def note_block(self,reason,frame=None,error=None,*,click=False,releasing=False,**details):
        """保存首次拒绝的帧引用。回调线程、持键和提交期间绝不写图或重新取屏。"""
        if getattr(getattr(self.ctx,"run_record",None),"_private_login",False):
            frame=None
            details["text_only"]=True
        if self.pending_scene is None:
            # 旅馆的 changed 也会回报同一异常。统一归因，避免同一拒绝以两类原因重复留图。
            if reason in ("motion","blocked") and not releasing and not details.get("delivery_unknown"):
                reason=self._reason(error,reason)
            # 同一拒绝可能因持键而延后。保存动作对象，不能把旧失败登记到后来的一次输入上。
            action=self.pending_click(releasing=releasing) if click else None
            if (not details.get('text_only') and frame is not None and
                    (self.ctx._committing or self.held is not None and self.held.active
                     or threading.get_ident()!=self.owner_thread)):
                # 持键时只在首次拒绝处绑定输入序号，不做会阻塞松键的编码或额外取屏。
                from modules.recovery import incidents as evidence
                pinned=evidence.pin_at_rejection(self.ctx,frame,error)
                if pinned is not None:
                    details['_pinned']=pinned
            self.pending_scene=(reason,frame,error,details,action)
        self.flush_scene()

    def flush_scene(self):
        """只有绑定的执行线程可在松键之后提交，旧窗口或代次的图由公共入口拒收。"""
        ctx=self.ctx
        if (threading.get_ident()!=self.owner_thread or ctx._committing
                or self.held is not None and self.held.active):
            return
        if self.pending_scene is not None:
            reason,frame,error,details,click=self.pending_scene
            self.pending_scene=None
            # 仅报告第一次拒绝。发送回执和页面成功分别由控制器与玩法核实，保护层绝不请求补点。
            if click is not None and click is vars(ctx).get("_last_click") and not click.finished:
                clicks.failed(ctx,reason,frame=frame,error=error,**details)
            else:
                incidents.signal(ctx,reason,frame=frame,error=error,**details)
        gap=self._idle_gap_ms
        if gap>self._reported_gap_ms:
            self._reported_gap_ms=gap
            # 看护线程不能写磁盘或阻塞松键。空手补查仅在执行线程转交原时间差，无判定图，绝不补拍。
            summary=f"空手补查通过 · 脉冲或采样间隔 {gap} 毫秒"
            if self._idle_check_note:
                summary+=" · "+self._idle_check_note
            run_trace.event(ctx,"输入保护",{"检查结果":summary})
        if self.monitor_error is not None:
            error,self.monitor_error=self.monitor_error,None
            incidents.signal(ctx,"exception",frame=desktop._NO_CAPTURE,error=error)
        if self.held is not None:
            for field in ("lift_error","rejection_error","timing_error"):
                error=getattr(self.held,field,None)
                if error is not None:
                    setattr(self.held,field,None)
                    incidents.signal(ctx,"exception",frame=desktop._NO_CAPTURE,error=error)

    def remember_focus_loss(self):
        """窗口通知只交出失效前的引用，不在看护或松键锁内执行公共诊断。"""
        if self.pending_scene is None:
            action=self.pending_click()
            frame=vars(self.ctx).get("_frame")
            if (self.review_frame is not None and self.proof is not None and self.proof.frame is frame
                    and (action is not None or self.ctx._committing or self.confirmed is not None)):
                frame=self.review_frame
            self.pending_scene=("blocked",frame,None,{"paused":True},action)

    def pause_focus(self,*,foreground_lost=False):
        """只暂停原窗口的输入，立即松开脚本按键。全局急停、窗口身份和收据均保持有效。"""
        ctx=self.ctx
        with self.focus_lock:
            if self.stop.is_set() or ctx.focus_pending.is_set():
                return
            # 必须在旧代次仍有效时取证。真实切窗通知会在同一把焦点锁下清除整条平移链。
            ctx._begin_shift(self,foreground_lost=foreground_lost)
            self.armed.clear()
            self.remember_focus_loss()
            # 平移恢复会清空 _combat。只记旧帧的撤权原因，不保存或延续招式与图像。
            self.shifted_combat=(ctx.focus_epoch,ctx.phase,ctx.delivered) if (
                ctx.phase in evidence.COMBAT and (vars(ctx).get("_combat") is not None
                                                or isinstance(self.proof,evidence.CombatProof))) else None
            ctx.focus_epoch+=1
            self.confirmed=self.proof=self.target=None
            self.review_frame=self.peak_binding=None
            ctx._click_observation=None
            # 所有失焦来源共用一次撤销，避免窗口通知和主动采样分别触发两套切回逻辑。
            gate=vars(ctx).get("vine_focus")
            if gate is not None and not ctx.claim_attempted and ctx._shift_start is None:
                # 前台纯平移只让原控制器恢复新位置，禁止同时启动牌桌的切回循环。
                gate.signal()
            ctx.focus_pending.set()
        self._release()
        self.flush_scene()

    def changed(self,hwnd):
        """保留短暂的焦点变化。无持键的已消失窗口交由执行器报告退出，其他失焦均放弃旧帧。"""
        ctx=self.ctx
        if ctx.game is None or hwnd==ctx.game.hwnd:
            return
        self.bind_lost.set()
        # 即便已暂停或通知稍迟，切到别窗也不能留下“仅平移”的延续证明。
        with self.focus_lock:
            shifted=vars(ctx).get("_shift_start") is not None
            if shifted:
                # 平移过程中才失焦，切回实际失焦流程。只保留已获自动切回许可的原窗身份。
                ctx._shift_start=None
                ctx._shift_chain=()
            elif not self.armed.is_set() and not ctx.focus_pending.is_set():
                ctx._forget_shift()
            gate=vars(ctx).get("vine_focus")
            if (shifted and ctx.focus_pending.is_set() and gate is not None
                    and not ctx.claim_attempted and not self.stop.is_set()):
                gate.signal()
        if self.stop.is_set():
            return
        if not self.armed.is_set():
            # 暂停时仍接收系统前台通知以打断牌桌稳定计时。不能重新授权输入或重置等待预算。
            gate=vars(ctx).get("vine_focus")
            if gate is not None and ctx.focus_pending.is_set():
                gate.changed()
            return
        if self.can_resume() and desktop.gui.IsWindow(ctx.game.hwnd):
            # 牌局另有识别购买、出牌回执的循环，先释放按键再由它重新读取，避免直接重放。
            self.pause_focus(foreground_lost=True)
            return
        self.remember_focus_loss()
        ctx.last_frame=0.
        self.proof=self.confirmed=None
        self.target=None
        if self.held is not None and self.held.active:
            self.abort("focus_lost")
            return
        if not desktop.gui.IsWindow(ctx.game.hwnd):
            self.armed.clear()
            return
        if desktop.note_focus_loss(ctx):
            # 仅本人明确选择的非消费牌局可暂停，需手动切回并重新核实，绝不主动抢回窗口。
            self.armed.clear()

    def _busy(self):
        """登记、持键和提交期间都禁止等待本地看护补采样。"""
        held=self.held
        return self.ctx._committing or held is not None and bool(held.keys or held.registered)

    @property
    def idle_valid_after(self):
        """只作废跨越本机看护长停顿的旧图，业务取帧和临按看护共用。"""
        return self._idle_after

    def link_ready(self,stage="本地看护复核"):
        """执行线程、看护和临按共用一次本地快查。锁内只存首次拒绝，绝不等待或写盘。"""
        evidence=[]
        if session_guard.launcher_alive_now(self.lease,evidence=evidence):
            return True
        self.link_fault.setdefault("first",(stage,evidence))
        return False

    def _report_link_fault(self):
        """松键后记录首次本地拒绝及收尾状态，后者不能倒推为原始原因。"""
        stage,evidence=self.link_fault.get("first",("未取得即时判定",()))
        parts=["本地执行许可失效",stage]
        parts.extend(item[0] for item in evidence)
        if self.lease is not None:
            reason=self.lease.reason
            # 只输出已知常量，不转发异常正文或会话标识。
            if reason not in ("分身监听已退出","看护线程已退出","原许可已撤销","分身执行段编号已变化",
                              "桌面已锁定或发生切换","子桌面 F9","主桌面已停止","子端请求停止","子端停止"):
                reason="其他已撤销状态" if reason else "尚无撤销原因"
            parts.append("收尾时原许可记录为"+reason)
        run_trace.event(self.ctx,"输入保护",{"检查结果":" · ".join(parts)})

    def _idle_desk(self):
        """空手时才可等原监听恢复，托管中和释放未确认时不等待。"""
        return (not self.closed and self.ctx._watch is self and self.ctx.stop is self.stop
                and self.held is not None and not self._busy() and not self.held.channel_failed
                and self.release_error is None and self.relay is not None and self.relay.alive()
                and self.emergency is not None and session_guard.idle_monitor(self))

    def _revalidated(self,elapsed):
        """本地补查恢复后，下一次输入必须用新帧。原点击的送达记录仍用于核实结果。"""
        self._idle_after=time.monotonic()
        self.session_at=self.check_at=0.
        self._idle_gap_ms=max(self._idle_gap_ms,elapsed)

    def watch_walk(self,code):
        """只由已进入普通行走上下文的执行线程登记，不给未发送、点击或组合键提供恢复资格。"""
        if self.lease is None or not self.emergency or code!=desktop.KEYS['forward']:
            return None
        ctx=self.ctx
        segment=self.lease.segment()
        if (segment is None or ctx._watch is not self or ctx.task_id!='hotel'
                or not ctx.hotel_sent or not ctx.phase.startswith('hotel_walk_')):
            return None
        with self.held.lock:
            if (self._walk is not None or ctx._committing or len(self.held.keys)!=1
                    or code not in self.held.keys or self.held.registered!={code}):
                return None
            token=_Walk(code,self.held.keys[code],ctx.game,ctx.focus_epoch,ctx.delivered,segment)
            self._walk=token
            return token

    def walk_gate(self):
        """冻结只撤销本段后续动作，不重置 F9 和已发回执。最后发送锁中不等待。"""
        token=self._walk
        if token is not None and token.interrupted:
            raise desktop.WalkReleased(token)

    def _released_walk(self,token):
        """真实抬键与同笔 DISARM 应答缺一不可。不能只看本地键表清空。"""
        return (token.receipt.lifted and token.receipt.disarmed and not self._busy()
                and self.release_error is None and not self.held.channel_failed)

    def _freeze_walk(self):
        """调度间隙时先冻结，立刻收回单个已发方向。监视线程不得等执行线程退出业务上下文。"""
        ctx=self.ctx
        with self.held.lock:
            token=self._walk
            if token is None:
                return True
            first=not token.interrupted
            if first:
                # 正常退出上下文也可能抢先抬起本键、正在等原撤销应答。此时只等那一笔。
                exact=(self.held.keys.get(token.code) is token.receipt and len(self.held.keys)==1
                       and self.held.registered=={token.code})
                lifting=(token.receipt.lifted and not self.held.keys and self.held.registered<={token.code})
                if ctx._committing or not (exact or lifting):
                    return False
                if self._released_walk(token):
                    return True
                if (ctx.game is not token.game or ctx.focus_epoch!=token.epoch or ctx.focus_pending.is_set()
                        or not self.armed.is_set() or self.held.channel_failed or self.release_error is not None
                        or self.emergency is None or not self.emergency.running() or self.thread is None
                        or not self.thread.is_alive() or not self.pulse or not self.emergency._pulse
                        or self.stop.is_set() or self.done.is_set() or self.closed):
                    return False
                token.interrupted=time.monotonic()
                oldest=min(self.pulse,self.emergency._pulse)
                token.gap_ms=round((token.interrupted-oldest)*1000)
                token.deadline=min(ctx.end,oldest+session_guard.IDLE_RESYNC_MS/1000)
                # 采集中本字段为空。不能把上一张业务观察图当作此次临按判断图。
                frame=vars(ctx).get("hotel_judgment_frame")
                # 冻结由同一 token 在末次发送锁内强制执行。只在原线程退段后清本地帧，
                # 避免异步清空正被校验的 proof，误入无关的页面拒绝分支。
        if first:
            # 只绑定原图。由业务线程松键后交公共纠错，不在热键线程做 OCR 或写盘。
            try:
                self.note_block("motion",frame if frame is not None else desktop._NO_CAPTURE,
                                pending=True,sent_count=1,target_valid=False)
            finally:
                self._release()
            while not self._released_walk(token):
                if (not token.receipt.lifted or self.stop.is_set() or self.done.is_set()
                        or self.release_error is not None or self.held.channel_failed
                        or time.monotonic()>=token.deadline):
                    return False
                self.stop.wait(.005)
            token.released=time.monotonic()
        # 两线程同时看见间隙时只允许首见者执行松键。无外部锁等待，不等对方更新脉冲。
        while not token.released:
            if (self.stop.is_set() or self.done.is_set() or self.release_error is not None
                    or self.held.channel_failed or time.monotonic()>=token.deadline):
                return False
            self.stop.wait(.005)
        return self._released_walk(token) and time.monotonic()<token.deadline

    def finish_walk(self,token):
        """退出方向键托管后才可补查。只恢复观察，后续仍由原单据和新画面判定。"""
        if token is None:
            return False
        with self.held.lock:
            if self._walk is not token:
                raise RuntimeError("普通行走登记已变化")
            if not token.interrupted:
                self._walk=None
                return False
        ctx=self.ctx

        def original():
            return (ctx.game is token.game and ctx.focus_epoch==token.epoch and not ctx.focus_pending.is_set()
                    and self.armed.is_set() and self._walk is token and ctx._watch is self
                    and self.lease is session_guard.desk and self.lease.segment()==token.segment
                    and desktop.gui.GetForegroundWindow()==token.game.hwnd and not desktop.gui.IsIconic(token.game.hwnd))

        def reject():
            ctx._check_stop()
            self.fail("watchdog")

        try:
            ctx._check_stop()
            if not self._freeze_walk():
                reject()
            self._flush_lifts()
            # 原分身监听必须在松键后处理过本地 F9、备用停止和登录状态。与查看器和主页无关。
            done=self.lease.review_local()
            # 首个完成的监视轮可能在松键前已经取过消息。只在本次收步额外等一个
            # 从松键后开始并结束的完整轮次，不能让未处理的失焦或 F9 被误作正常。
            barrier=None
            while True:
                ctx._check_stop()
                if (time.monotonic()>=token.deadline or not self._idle_desk() or not self.thread.is_alive()
                        or not self._released_walk(token) or not original()):
                    reject()
                pulses=self.pulse,self.emergency._pulse
                if barrier is None:
                    if min(pulses)>token.released:
                        barrier=pulses
                elif done.is_set() and pulses[0]>barrier[0] and pulses[1]>barrier[1]:
                    break
                self.stop.wait(POLL)
            if not original() or not self._wait_pulse(self):
                reject()
            self.verify()
            ctx._check_stop()
            if (time.monotonic()>=token.deadline or not original() or not self._released_walk(token)
                    or self.lease.view_proof()!=token.segment):
                reject()
            ctx.last_frame=0.
            ctx._frame=None
            ctx.hotel_last_frame=ctx.hotel_judgment_frame=ctx.hotel_read_epoch=None
            self.proof=self.confirmed=self.target=self.review_frame=None
            run_trace.event(ctx,"输入保护",{"检查结果":"行走已收步 · 原键松开及托管撤销确认 · 分身本地复核通过，改读新帧",
                                         "本步编号":token.delivered,"实际耗时毫秒":round((time.monotonic()-token.interrupted)*1000),
                                         "具体阶段":f"行走中本地监视间隙 {token.gap_ms} 毫秒"})
            return True
        finally:
            self._walk=None

    def _wait_pulse(self,owner):
        """持键时不等补查。仅已绑定的单方向可先松开并确认撤销，之后复用同一套空手补查。"""
        if self._walk is not None and not self._freeze_walk():
            return False
        ctx=self.ctx
        elapsed,note=session_guard.wait_idle_update(self,owner,ctx.end)
        self._idle_check_note=note
        if self.ctx is not ctx:
            return False
        if elapsed is None:
            self.ctx._check_stop()
            raise RuntimeError("已到本次运行时限")
        if not elapsed:
            if self.lease is not None and not session_guard.still_listening(self.lease):
                self.link_fault.setdefault("first",("等待看护期间本地监听或启动器失效",()))
                session_guard.mark_lease_stopped(self.stop,self.lease)
            return False
        self._revalidated(elapsed)
        return True

    def _idle_clock(self,elapsed):
        """双时钟连续时补采样。等待急停线程前必须先退出时钟锁。"""
        if self._walk is not None and self._busy():
            raise session_guard.ReviewOutsideClock()
        if not self._idle_desk() or not session_guard.launcher_alive_now(self.lease):
            return False
        if not self.emergency._healthy():
            raise session_guard.ReviewOutsideClock()
        self._revalidated(elapsed)
        return True

    def _sample(self,now,*,explicit=False):
        """同步采样两种时钟，避免并行读数倒序。显式输入前总是重新核实当前输入桌面。"""
        # 先核原启动器与分身本地执行段。急停短按优先于一般撤销。
        if not self.link_ready():
            return "f9" if self.lease is not None and self.lease.f9_requested else "entry_lost"
        try:
            reason=self.clock.feed(idle_check=self._idle_clock)
        except session_guard.ReviewOutsideClock:
            monitor=threading.current_thread() is self.thread
            if not self._wait_pulse(self.emergency if monitor else self):
                return "watchdog"
            if monitor:
                raise
            reason=self.clock.feed(idle_check=self._idle_clock)
        if reason:
            # 空手校时也可能首次看到短按。退出时钟锁后再交给原急停流程。
            if self.lease is not None and self.lease.f9_requested:
                return "f9"
            return reason
        if explicit or now>=self.session_at:
            if not session_guard.unlocked():
                return "locked"
            self.session_at=now+SESSION_PERIOD
        if self.relay is not None and not self.relay.alive():
            return "release"
        return None

    def _run(self):
        """不依赖模型返回即可锁存停机并释放持键。正常结束和注册失败同样回收消息资源。"""
        hot=None
        try:
            hot=session_guard.Hotkey(self.changed,stop=self.stop)
            try:
                hot.open()
                self.emergency=hot.owner
            except Exception as error:
                self.abort("hotkey")
                self.monitor_error=error
                return
            while not self.done.is_set() and not self.stop.is_set():
                if hot.pressed(check_lease=False,refresh=self._wait_pulse,closing=self.done) or desktop.USER.GetAsyncKeyState(desktop.wc.VK_F9)&0x8001:
                    self.abort("f9")
                    break
                if self.done.is_set() or self.stop.is_set():
                    break
                now=time.monotonic()
                try:
                    reason=self._sample(now)
                except session_guard.ReviewOutsideClock:
                    # 等待期间可能切走又切回。先泵送消息，不能直接宣布健康。
                    continue
                if reason:
                    self.abort(reason)
                    break
                if self.armed.is_set():
                    self.changed(desktop.gui.GetForegroundWindow())
                    ctx=self.ctx
                    # 拖动原窗可能始终不失焦。持键及托管握手时按急停节拍检查原点，不能等到下一轮文件核验。
                    # keys 只用作非阻塞观察，实际松键仍由 Ownership 在自己的锁内处理。
                    if (self.armed.is_set() and self.seal is not None and self.held is not None
                            and (self.held.keys or ctx._committing)
                            and vars(ctx).get("story_wait") is not True and self.loading_shift() is not None):
                        self.pause_focus()
                    seal=self.seal
                    if self.armed.is_set() and self.ctx is ctx and seal is not None and now>=self.check_at:
                        self.check_at=now+VERSION_PERIOD
                        checked=ctx.game
                        try:
                            seal.verify(checked)
                        except Exception as error:
                            # 原许可已经解除或交接后，仅让当前新看护重新核窗，不能把旧实例异常记到新动作。
                            if self.ctx is not ctx or self.seal is not seal or not self.armed.is_set():
                                self.check_at=0.
                            elif (type(checked) is desktop.Game
                                    and checked is not ctx.game
                                    and type(ctx.game) is desktop.Game and ctx.game==vars(ctx).get("_guard_game")
                                    and (checked.pid,checked.hwnd,checked.size)==(ctx.game.pid,ctx.game.hwnd,ctx.game.size)
                                    and checked.origin!=ctx.game.origin):
                                self.check_at=0.
                            elif (self.can_resume() and desktop.gui.IsWindow(ctx.game.hwnd)
                                    and (desktop.gui.IsIconic(ctx.game.hwnd) or self.loading_shift() is not None)):
                                self.pause_focus()
                            elif desktop.gui.IsWindow(ctx.game.hwnd) or self.held is not None and self.held.active:
                                self.abort("build_changed")
                                self.monitor_error=error
                                break
                            else:
                                self.armed.clear()
                self.pulse=time.monotonic()
                if not self.ready.is_set():
                    self.ready.set()
                # 整轮看护或主界面发出停止时，直接唤醒本线程进入 finally 松键。正常收尾最多等一个轮询周期。
                self.stop.wait(POLL)
        except BaseException as error:
            self.abort("watchdog")
            self.monitor_error=error
            self._describe_fault(error)
        finally:
            try:
                self._release()
                if hot is not None:
                    hot.close()
            except Exception as exc:
                # 看护线程不会把异常自动转给任务线程，退出前须单独锁存清理失败。
                self._release_failed(exc)
            finally:
                self.ready.set()

    def _describe_fault(self,error):
        """脱敏摘要与待交公共纠错的异常分存，避免 flush_scene 移交后丢失首因。"""
        if self.monitor_detail is not None:
            return
        if type(error) is session_guard.EmergencyUnavailable:
            self.monitor_detail=("整轮急停线程退出或脉冲过期","RuntimeError")
        elif type(error) is session_guard.ProbeError:
            self.monitor_detail=(session_guard.ProbeError.labels[error.code],"OSError")
        else:
            kind=("OSError" if isinstance(error,OSError) else
                  "RuntimeError" if isinstance(error,RuntimeError) else "其他异常")
            self.monitor_detail=("看护检查异常",kind)

    def _flush_lifts(self):
        """交接或收尾时结清延迟的逐笔诊断，不重发按键或撤销请求。"""
        for step,receipt in self.pending_lifts:
            self.note_lift(step,receipt,final=True)
        self.pending_lifts.clear()

    def note_lift(self,step,receipt,*,final=False):
        """仅由执行线程在持键上下文外记账。看护先抬键时不等管道，不猜测撤销结果。"""
        try:
            disarmed=receipt.disarmed
            if not disarmed and not final:
                # 可能仍在逆序抬键或等待撤销应答。交接或收尾时只读这一笔的实际结果。
                self.pending_lifts.append((step,receipt))
                return
            lifted=receipt.lifted
            if lifted:
                result="系统已接受抬键，托管撤销"+("已确认" if disarmed else "尚未确认")
            else:
                result="系统抬键未确认，托管撤销未确认"
            run_trace.event(self.ctx,"松开" if lifted else "输入保护",{"本步编号":step,"检查结果":result})
        except Exception:
            # 诊断缺口不能替换原异常或妨碍外层组合键释放。
            run_trace.gap(self.ctx.run_record)

    def _release_failed(self,error=None):
        """立即停机。已补救的瞬时故障只锁存停机，仍未确认的错误独立保留至任务收尾。"""
        desktop.latch_stop(self.ctx,"release")
        if error is not None and self.release_error is None:
            self.release_error=error

    def _release(self):
        """对本次已登记的按键做一次尽力释放。失败时通知工作线程并保留应急进程的登记。"""
        if self.held is not None:
            try:
                self.held.release_all()
            except Exception as exc:
                self._release_failed(exc)

    def abort(self,reason):
        """锁存首个停止原因，作废本次画面。先设置停止信号再拿松键锁，防止并发按下。"""
        desktop.latch_stop(self.ctx,reason)
        self.armed.clear()
        self.ctx.last_frame=0.
        self.proof=self.confirmed=None
        try:
            # 只取停发时刻，不把托管松键耗时算入脉冲间隔。统计本身也不能阻断松键。
            pulse=self.pulse
            stamp=time.monotonic() if reason in ("watchdog","locked","sleep") else None
        finally:
            self._release()
        if stamp is not None and self.watchdog_delay is None:
            self.watchdog_delay=round((stamp-pulse)*1000) if pulse is not None else -1

    def fail(self,reason,exc=None):
        """在发送线程拒绝本次操作并结束整个任务，不让恢复逻辑再点击。"""
        # 悬停和按下之间也可能弹出更新或验证。只传预定义的停止原因，仍执行原有松键和撤权流程。
        if reason=="unknown" and isinstance(exc,vision.ManualNotice):
            reason="manual_check"
        self.abort(reason)
        if reason in ("watchdog","locked") and exc is not None:
            self._describe_fault(exc)
        if exc is not None and reason not in ("unknown","manual_check"):
            self.note_block("exception",desktop._NO_CAPTURE,exc)
        if reason=="unknown" and exc is None:
            frame=self.review_frame if self.review_frame is not None else vars(self.ctx).get("_frame")
            self.note_block("blocked",frame,click=self.pending_click() is not None,target_valid=False)
        actual=desktop.stop_event(self.ctx)
        if actual=="unknown":
            # 仅输出静态阶段和原因，不能把异常里的游戏原文、账号或安装路径送给界面。
            from modules.recovery import supervisor as recovery
            from modules.control import screen_guard
            stage=recovery.STAGE_NAMES.get(self.ctx.phase,"当前操作")
            if isinstance(exc,screen_guard.FrameUnclear):
                detail="目标或关键凭据未确认，未发出本次输入"
            elif isinstance(exc,vision.ResourcePrompt):
                detail="出现其他确认或资源提示，未继续输入"
            else:
                detail=desktop.STOP_MESSAGES[actual]
            self.ctx.log(f"{stage} · {detail}")
        raise desktop.Stopped(desktop.STOP_MESSAGES[actual]) from exc

    def verify(self,*,foreground=True,identity=True):
        """仅预判时跳过客户端文件复查，实际输入前及独立看护仍查身份。窗口、急停和会话始终生效。"""
        if (self.closed or self.stop.is_set() or self.thread is None or not self.thread.is_alive()
                or self.relay is None or self.held is None or self.pulse is None
                or (time.monotonic()-self.pulse>PULSE_LIMIT or self.emergency is not None
                    and not self.emergency._healthy()) and not self._wait_pulse(self)):
            self.fail("watchdog")
        self.flush_scene()
        try:
            reason=self._sample(time.monotonic(),explicit=True)
        except session_guard.ProbeError as exc:
            self.fail("watchdog" if exc.code in ("work","pair") else "locked",exc)
        except Exception as exc:
            self.fail("locked",exc)
        if reason:
            self.fail(reason)
        if not foreground:
            return
        ctx=self.ctx
        # 窗口通知可能比前台轮询早一帧。由同一路径处理尚未武装、最小化和刚切走，避免第二次切换被误停。
        while (not self.armed.is_set() or ctx.game is None or desktop.gui.GetForegroundWindow()!=ctx.game.hwnd
               or (ctx.focus_pending.is_set() or desktop.gui.IsIconic(ctx.game.hwnd)) and self.can_resume()):
            if not self.can_resume():
                self.note_block("blocked",vars(ctx).get("_frame"),click=True,paused=True)
                self.fail("focus_lost")
            self.pause_focus()
            ctx.check()
        try:
            if self.seal is None or type(ctx.game) is not desktop.Game:
                self.fail("build_changed")
            if identity:
                self.seal.verify(ctx.game)
            ctx.check()
            if ctx._cover() is not None:
                if self.can_resume():
                    self.pause_focus()
                    ctx.check()
                else:
                    self.fail("occluded")
        except (desktop.Stopped,desktop.FocusChange,desktop.InputPending):
            raise
        except Exception as exc:
            if (self.can_resume() and desktop.gui.IsWindow(ctx.game.hwnd)
                    and (desktop.gui.IsIconic(ctx.game.hwnd) or self.loading_shift() is not None)):
                self.pause_focus()
                ctx.check()
                return
            self.fail("build_changed",exc)

    def _decline_frame(self,ctx,exc):
        """区分可撤回的读图失败与真实保护。调用时尚未发出动作，补图由锁外原动作负责。"""
        from modules.control import screen_guard
        self.check_epoch()
        if isinstance(exc,retrying.FrameChanged) and not ctx._committing and not self.held.active:
            # 业务的原票或补读期限已经失效。只撤回本次输入，保留原异常给公共纠错判定。
            self.proof=self.confirmed=self.target=None
            raise exc
        if isinstance(exc,(screen_guard.FrameUnclear,vision.TimedOverlay)) or vision.dark_frame(exc):
            # 原业务补点在按下前已被拒绝，交回首发结果核实，不进入全局停止。
            if not ctx._committing and not self.held.active and clicks.missed_retry(ctx,self.pending_click()):
                self.proof=self.confirmed=self.target=None
                raise screen_guard.NavChanged("补点临按已变化，未发送，交回本次结果识别") from exc
            if (not ctx._committing and not self.held.active and (ctx.phase in evidence.COMBAT
                    and vars(ctx).get("_combat") is not None or ctx.phase=="combat_tool"
                    and vars(ctx).get("_tool_fight") is not None)):
                self.discard()
                raise screen_guard.CombatChanged("战斗标志暂缺，撤销未发决定，重新观察") from exc
            if (ctx.phase=="lesson_card" and not ctx._committing and not self.held.active
                    and (lesson:=self.pending_click()) is not None and not lesson.attempted):
                self.discard()
                raise screen_guard.LessonChanged("教学按钮暂时不清，未发送，交回本页重读") from exc
            if (screen_guard.local_relocation(ctx)
                    or ctx.phase=="account_switch" and clicks.unsent(ctx,self.pending_click())
                    or screen_guard.table_intent(ctx) and clicks.unsent(ctx,self.pending_click())
                    and not ctx.claim_attempted and not self._result_pending()):
                self.discard()
                raise screen_guard.NavChanged("本次目标未读清，撤销未发请求，交回原步骤") from exc
            if ctx.phase.startswith("hotel_") and ctx.task_id=="hotel":
                # 由旅馆按本步日志决定下一帧的原意图。这里只撤销未发许可，拒绝通用导航重按。
                self.proof=self.confirmed=self.target=None
                action=ctx.hotel_action
                if action and action.kind=="实战":
                    raise screen_guard.CombatChanged("旅馆战斗标记暂缺，未按下") from exc
                if action and action.name=="door_view":
                    raise screen_guard.SeekChanged("旅馆转镜凭据已变化，丢弃本段余量") from exc
                if action and not ctx.hotel_sent:
                    raise screen_guard.NavChanged("旅馆原页尚未读清，未按下") from exc
                raise retrying.FrameChanged("旅馆动作需先读原进度，不重放") from exc
            if ctx.phase=="case_party":
                # 托管回执稍慢时交给原控制器在锁外补证。移动前漏读则退回 staging，
                # 沿用同一预算和队伍。FrameChanged 在周本只允许同窗平移后续接。
                start=self.case_start
                if start and not self.held.active and start.matches(ctx,self.pending_click()):
                    self.proof=self.confirmed=self.target=None
                    if start.budget[0]>=retrying.MAX_RETRIES:
                        raise retrying.FrameChanged("本次周本开战补读已耗尽，未按下") from exc
                    if ctx._committing:
                        raise desktop.RefreshInput("周本开战许可已过期，未按下，须重核原关和四人阵容") from exc
                    if clicks.unsent(ctx,start.action):
                        raise screen_guard.NavChanged("本次周本开战暂未读清，交回原备战步骤") from exc
                self.fail("unknown",exc)
            from modules.recovery import menu_recovery
            # 柜台与牌桌的局部遮挡只撤回尚未发出的键，原活动循环负责按新帧区分 W 和 F。
            if (ctx.phase in ("coffee_walk","coffee_open","vine_walk","vine_open")
                    and vars(ctx).get("_activity_anchor") and not ctx._committing
                    and self.held is not None and not self.held.active):
                self.proof=self.confirmed=self.target=None
                raise screen_guard.CounterChanged("活动入口暂时遮挡，未按键") from exc
            if (not ctx._committing and not self.held.active and not ctx.focus_pending.is_set()
                    and ctx.frame_epoch==ctx.focus_epoch and (
                        ctx.phase in ("hero_walk","hero_open")
                        or ctx.phase=="gate_key" and vars(ctx).get("_gate_name")
                        or ctx.phase=="book_walk" and vars(ctx).get("_book_step")
                        or ctx.phase=="battle" and (vars(ctx).get("_precision_exit") is not None
                            or ctx._frame is not None and vars(ctx).get("_precision_read") is ctx._frame))):
                self.discard()
                raise screen_guard.NavChanged("原沙漏或配队设置未读清，撤销未发动作，交回原入口") from exc
            # 仅退回原场景中明确尚未发送的这一步。按钮消失时不锁存通用停止，也不把旧坐标交给自动补按。
            if (self.held is not None and not self.held.active and not ctx._committing
                    and not ctx.focus_pending.is_set() and ctx.focus_epoch==ctx.frame_epoch
                    and (menu_recovery.returning(ctx)
                         or vars(ctx).get("_local_nav") is not None
                         or ctx.phase in ("gear_back","material_back","party_back")
                         or ctx.phase=="coffee_select" and vars(ctx).get("_coffee_row") is not None
                         or ctx.phase=="coffee_recover" and vars(ctx).get("_coffee_recovery")
                         or ctx.phase=="coffee_end" and vars(ctx).get("_coffee_ending")
                         or ctx.phase in ("pause_resume","pause_return") and vars(ctx).get("_pause_read")
                         or ctx.phase=="menu_return" and vars(ctx).get("_menu_escape"))):
                self.proof=self.confirmed=self.target=None
                raise screen_guard.NavChanged("返回或选关的临按画面变化，未发出操作") from exc
            # 转场与所属地图由原导航限时重读，避免先排一轮通用延迟再进入地图自己的等待。
            if (not ctx._committing and self.held is not None and not self.held.active
                    and self.pending_click() is not None and screen_guard.pending_transfer(ctx)):
                self.proof=self.confirmed=self.target=None
                raise screen_guard.TransferChanged("快速移动未按下，重新读取同名地图") from exc
            # 只回收尚未登记的报价和当前关卡的选阶。外层会重新验号、核双帧报价或复查原选阶，
            # 不在托管锁中取图、访问账本或分轮等待。
            if (not ctx._committing and self.held is not None and not self.held.active
                    and not ctx.focus_pending.is_set() and ctx.frame_epoch==ctx.focus_epoch
                    and self.pending_click() is not None and not vars(ctx).get("_return_intent")):
                token=vars(ctx).get("_reward_quote")
                quoted=(ctx.phase in ("coffee_start","reward_claim","case_claim","refill_confirm","vine_balance")
                        and token is not None and token is vars(ctx).get("_payment")
                        and vars(ctx).get("_sent") is False and ctx.focus_epoch==vars(ctx).get("_quote_epoch"))
                if quoted and ctx.phase=="vine_balance" and not ctx.claim_attempted and not ctx.ledger.pending():
                    self.proof=self.confirmed=self.target=None
                    raise screen_guard.NavChanged("胜局报价临按缺证，撤销本次未登记原点") from exc
                tier=(ctx.phase in ("book_enter","hero_enter","gear_enter","material_enter")
                      and vars(ctx).get("_tier_choice") is not None and vars(ctx).get("_payment") is None)
                if quoted or tier:
                    self.proof=self.confirmed=self.target=None
                    raise desktop.RefreshInput("原报价或选阶暂未读清，尚未按下") from exc
            claim=vars(ctx).get("_pass_claim")
            if (claim and ctx.phase==claim[1] and ctx.delivered==claim[3] and ctx.focus_epoch==claim[5]
                    and not self.held.active and not ctx._committing and claim[4] in ctx.ledger.pending()):
                self.proof=self.confirmed=self.target=None
                raise desktop.RefreshInput("本次行令一键收取尚未按下") from exc
            row=vars(ctx).get("_daily_row")
            if (ctx.phase=="daily_claim" and row and ctx.delivered==row[3] and not self.held.active
                    and not ctx._committing and row[4] in ctx.ledger.pending()):
                self.proof=self.confirmed=self.target=None
                raise desktop.RefreshInput("本次漫游目标不清，未按下") from exc
            # 只有原战后阶段、未交互且没有费用时，短暂轮廓才能撤回当前步。不会重试任何确认弹窗。
            if ((isinstance(exc,vision.TimedOverlay) or vision.dark_frame(exc))
                    and ctx.phase in ("seek","case_seek","case_open")
                    and not vars(ctx).get("_reward_opened") and not vars(ctx).get("_payment")
                    and not vars(ctx).get("cost_token")):
                self.proof=self.confirmed=self.target=None
                raise screen_guard.SeekChanged("寻奖画面变化，重新观察原目标") from exc
            if screen_guard.entering(ctx):
                self.proof=self.confirmed=self.target=None
                raise screen_guard.TitleChanged("标题证明不完整，未按下",button="_title_wake" not in vars(ctx)) from exc
            if screen_guard.account_move(ctx):
                self.proof=self.confirmed=self.target=None
                raise screen_guard.NavChanged("核号入口未对齐，尚未按下") from exc
            if vars(ctx).get("_selection_preview") and ctx.phase in ("vine_select","coffee_select"):
                self.proof=self.confirmed=self.target=None
                raise screen_guard.NavChanged("预览行变化，重读当前选中项") from exc
            if screen_guard.renewable(ctx):
                self.proof=self.confirmed=self.target=None
                raise desktop.RefreshInput("静态导航需要新画面") from exc
            # 读图失败只撤销这一步，不能把局部缺字锁存成整轮急停。没有普通重发资格，
            # 由原步骤及公共纠错决定换页或重新取证。待核、持键和提交仍走原保护。
            if (not ctx._committing and not self.held.active and not ctx.focus_pending.is_set()
                    and ctx.frame_epoch==ctx.focus_epoch and not self._result_pending()
                    and ctx.phase not in screen_guard.PAID and vars(ctx).get("_payment") is None):
                self.discard()
                raise retrying.FrameChanged("原操作画面暂未核实，已撤销本次未发许可") from exc
        # 未提交且空手时，原错误交给公共层判断能否重读。这里没有重发权。
        if not self._busy() and not isinstance(exc,vision.ManualNotice):
            self.proof=self.confirmed=self.target=None
            self.flush_scene()
            raise exc
        self.fail("unknown",exc)

    def validate_frame(self,ctx):
        """在鼠标移动、按键及视角操作前检查可识别的前台内容，相同帧内只识别一次。"""
        from modules.control import screen_guard
        try:
            self.check_epoch()
            self.confirmed=None
            self.review_frame=None
            vars(ctx).pop("_entry_review",None)
            vars(ctx).pop("_pass_review",None)
            self.peak_binding=None
            if vars(ctx).get("_peak_adjust") is not None:
                self.proof=None
                self.peak_binding=self._peak_binding(ctx)
                if not self.peak_binding:
                    raise RuntimeError("峰值结算未绑定本局待发的唯一点击，未操作")
            if (isinstance(self.proof,evidence.CombatProof) or vars(ctx).get("_combat") is not None
                    or ctx.phase=="vine_shop" and vars(ctx).get("_vine_store") is not None
                    or ctx.phase in screen_guard._DAILY_ACTIONS or ctx.phase in screen_guard.LOCAL_TARGETS
                    or ctx.phase.startswith("hotel_") or vars(ctx).get("_vine_speed_target") is not None
                    or vars(ctx).get("_vine_panel_target") is not None
                    or ctx.phase=="battle" and (vars(ctx).get("_precision_exit") is not None
                        or isinstance(self.proof,screen_guard._PrecisionExit))):
                # 旅馆、倍速及同一帧内切换到配队返回都必须重新核定本次操作。
                self.proof=None
            if ctx.phase=="case_party":
                action=self.pending_click()
                if self.case_start is None:
                    self.case_start=_CaseStart(ctx,action)
                elif self.case_start.action is not action:
                    self.proof=None
                    self.case_start=self.case_start.relocated(ctx,action)
                self.case_start.check(ctx,action)
            else:
                self.case_start=None
            if not self.proof or self.proof.frame is not ctx._frame or self.proof.phase!=ctx.phase:
                self.proof=None
                try:
                    self.proof=screen_guard.prove(ctx)
                except (screen_guard.FrameUnclear,vision.TimedOverlay) as error:
                    self.proof=self._rebuild_static(ctx,error)
            else:
                screen_guard._fresh(ctx,self.proof.kind)
        except (screen_guard.CombatChanged,screen_guard.SeekChanged,screen_guard.OrderChanged) as exc:
            self.note_block("motion",ctx._frame,exc,click=self.pending_click() is not None,target_valid=False,sent_count=0)
            self.discard()
            raise
        except (desktop.Stopped,desktop.FocusChange,desktop.InputPending,restart.PlayError):
            raise
        except Exception as exc:
            code="blocked" if isinstance(exc,RuntimeError) else "exception"
            self.note_block(code,ctx._frame,exc,click=True)
            self._decline_frame(ctx,exc)

    def _rebuild_static(self,ctx,error,*,proof=None,point=None):
        """只重读有业务依据的静态控件。首次证明成功只交回移动许可，悬停后还须再核临按画面。"""
        from modules.control import screen_guard
        if clicks.missed_retry(ctx,self.pending_click()) or screen_guard.local_relocation(ctx):
            # 原步骤才有权重建原票和目标。不能让通用读图循环继续沿用已移出的物理点。
            if proof is None:
                self.note_block("motion",ctx._frame,error,click=True,target_valid=False,sent_count=0)
            self.discard()
            raise screen_guard.NavChanged("原控件缺证，已撤回本次未发请求") from error
        if ctx.phase!="case_party":
            return self._reread_control(ctx,error,proof,point,ctx.end)
        start=self.case_start
        if start is None or ctx._committing or self.held.active:
            raise error
        # 预检和悬停后漏读合用同一组次数。首次异常先留原图，不移动、不重调 staging 或 click。
        if proof is None:
            self.note_block("blocked",ctx._frame,error,click=True)
        start.check(ctx,self.pending_click())
        outer=vars(ctx).get("_read_budget")
        if outer is None:
            ctx._read_budget=start.budget
        else:
            outer[0]=max(outer[0],start.budget[0])
        try:
            return self._reread_control(ctx,error,proof,point,start.deadline)
        finally:
            start.budget[0]=ctx._read_budget[0]
            ctx._read_budget=outer

    def _reread_control(self,ctx,error,proof,point,deadline):
        """撤销旧许可，再在同一动作、同一账本与前台内按公共节奏取新帧。"""
        from modules.control import screen_guard
        action=self.pending_click()
        state=vars(ctx)
        if (action is None or action.attempted or ctx._committing or self.held.active or ctx.focus_pending.is_set()
                or ctx.frame_epoch!=ctx.focus_epoch or state.get("_return_intent") is not None
                or any(state.get(key) is not None for key in
                       ("_monthly","_combat","_brewing","_menu_mark","_reward_quote","_map_pending"))):
            raise error
        # 预检可重建的动作须具备对应业务凭据。其他静态动作只允许在已证明的悬停阶段复核。
        required={"mail_claim":"_mail_read","stage_claim":"_stage_reward","coffee_claim":"_coffee_claim_point",
                  "reward_select":"reward_option","estate_dispatch":"_assist_origin","assist_close":"_assist_close",
                  "book_enter":"_dungeon_entry","hero_enter":"_dungeon_entry","gear_enter":"_dungeon_entry",
                  "material_enter":"_dungeon_entry","book_again":"_again","case_party":"_case_party"}
        if ctx.phase in required and state.get(required[ctx.phase]) is None:
            raise error
        if required.get(ctx.phase)=="_dungeon_entry":
            # 进本保持原关、原阶和原进入点。新图不再具备原帧快速路径，必须完整核实右栏与选阶。
            if (state["_dungeon_entry"][0] is not ctx._frame or action.point is None
                    or action.point!=state.get("_dungeon_entry_point")
                    or not position.inside(*action.point,screen_guard.ENTRY_BOX)
                    or (state.get("_case_entry_point") is not None and action.point!=state["_case_entry_point"])
                    or state.get("_tier_choice") is not None):
                raise error
        preparing=proof is None
        if preparing:
            # 还没有通过原图证明时，仅限业务已绑定的任务。未知页和无对应票据的请求不能借机换目标。
            if (point is not None or self.proof is not None or getattr(ctx._frame,"shape",None)!=(1080,1920,3)
                    or ctx.phase not in required):
                raise error
            point=action.point
        elif (point is None or action.point!=point or self.target!=ctx.game.point(*point)
              or proof is not self.proof or proof.frame is not ctx._frame or proof.phase!=ctx.phase
              or self.review_frame is proof.frame):
            raise error
        payment=vars(ctx).get("_payment")
        if ctx.phase=="coffee_claim":
            opened=vars(ctx).get("_coffee_opened")
            # 只冻结原票、原按钮和开局凭据。实读余额正在变化时由咖啡工坊在两张不同新图上复核，
            # _coffee_refresh 清空前，_coffee_payment 不会签发按下许可。
            if (not opened or payment is None or opened[0] is not payment or opened[1] is not ctx.game
                    or vars(ctx).get("coffee_ticket") is not payment or vars(ctx).get("_coffee_delivered") is not None
                    or vars(ctx).get("_coffee_result") is not None or action.retries or action.requested
                    or vars(ctx).get("_sent") is not False or vars(ctx).get("_coffee_epoch")!=ctx.focus_epoch):
                raise error
        elif (payment is not None
              or (ctx.phase not in required and ctx.phase not in ("estate_claim","estate_assist","dismiss"))):
            raise error
        elif state.get("_round_owner") is not None:
            # 只允许已退出且未领的原周本重新核对同一笔未发入场或备战；其余局内操作仍不补读。
            from modules.weekly import case_review
            if (ctx.task_id!="case_run" or ctx.phase not in ("material_enter","case_party")
                    or not case_review.replay_permitted(ctx)):
                raise error
        # 等待前撤销按下许可、指针目标。只冻结复查所需的身份、票据和原决定。
        target=None if preparing else self.target
        failed_frame=ctx._frame if preparing else self.review_frame
        self.proof=self.confirmed=self.target=None
        if preparing and ctx.phase!="case_party":
            self.note_block("blocked",failed_frame,error,click=True)
        keys=("_payment","coffee_ticket","_coffee_claim_point","_coffee_opened","_stage_reward",
              "_assist_close","_assist_origin","_pass_scope","_pass_notice","_mail_read","reward_option",
              "_pass_receipt","_sent","_round_owner","_case_replay",
              "_coffee_delivered","_reward_quote","_dungeon_entry","_again","last_dungeon",
              "ledger","energy_session","run_record","_coffee_original","_peak_one","case_entry","case_order","_case_party",
              "_case_entry_point","_case_party_point","_dungeon_entry_point",
              "formation","_combat_settings","case_started","claim_attempted","cost_token")
        bound=tuple(state.get(key) for key in keys)
        ledger=state.get("ledger")
        session=state.get("energy_session")
        owner=getattr(ledger,"owner",None)
        account=getattr(session,"key",None)
        daily=action.phase in screen_guard._DAILY_ACTIONS
        tickets=tuple(ledger.pending()) if daily and ledger is not None else ()

        def check():
            self.verify(identity=False)
            if action.phase=="case_party":
                self.case_start.check(ctx,self.pending_click())
            elif action.phase=="material_enter" and ctx.task_id=="case_run":
                if (not session.case_ready(ctx) or ledger.pending() or getattr(ctx.run_record,"pending",True)
                        or session._pending_ticket is not None or state.get("case_started") or ctx.claim_attempted
                        or (action.retries and not clicks.missed_retry(ctx,action)) or action.requested):
                    raise retrying.FrameChanged("原周本入场记录、账号或待核账目有变，未按下")
            if daily:
                pending=tuple(ledger.pending()) if ledger is not None else ()
                if (len(pending)!=len(tickets) or any(a is not b for a,b in zip(pending,tickets))
                        or isinstance(proof,screen_guard._DailyProof) and ctx._frame is not None
                        and not proof.scope.same_run(ctx)):
                    raise retrying.FrameChanged("补读期间日常所属账号或原票已变化，未按下")
            if (action is not self.pending_click() or self.held.active or ctx._committing
                    or ctx.focus_pending.is_set() or ctx.frame_epoch!=ctx.focus_epoch or self.busy()
                    or any(state.get(key) is not value for key,value in zip(keys,bound))
                    or getattr(ledger,"owner",None)!=owner or getattr(session,"key",None)!=account):
                raise retrying.FrameChanged("补读期间原任务、账号、票据或焦点已变化，未按下")
            if target is not None and (desktop.gui.WindowFromPoint(target)!=ctx.game.hwnd
                    or max(abs(a-b) for a,b in zip(target,desktop.win32api.GetCursorPos()))>4):
                raise retrying.FrameChanged("补读期间鼠标已移动，未按下")

        check()
        for _ in retrying.read_rounds(ctx,deadline=deadline,frame=failed_frame,report=False):
            check()
            frame=retrying.observe(ctx)
            check()
            if frame is None:
                continue
            try:
                current=screen_guard.prove(ctx)
                if current.frame is not frame or current.phase!=action.phase:
                    raise retrying.FrameChanged("补读时原页面已变化，未按下")
                if not preparing:
                    if current.kind!=proof.kind:
                        raise retrying.FrameChanged("原页面或报价已改变，未按下")
                    if (current.target!=proof.target or (proof.control is not None and (not current.control
                            or proof.control.text!=current.control.text or not screen_guard._retained(current.control,point)))):
                        if current.phase in ("book_again","reward_select","case_party","coffee_claim"):
                            raise screen_guard.NavChanged("原点已离开当前控件，退回本步重新取证")
                        raise retrying.FrameChanged("原控件或报价已改变，未按下")
                    screen_guard.confirm(ctx,current,point)
            except (screen_guard.FrameUnclear,vision.TimedOverlay):
                continue
            check()
            if frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
                raise retrying.FrameChanged("最新证据已失效，未按下")
            if preparing:
                # 仅检查原请求；实际鼠标移动和按下均会重新进入完整控制器。
                screen_guard.target_for(current,point)
            self.proof=current
            self.target=target
            return current
        raise retrying.FrameChanged("重读后仍未核实原控件，未按下") from error

    def confirm_frame(self,ctx,point,*,moving=False):
        """仅在同一次聚焦期间签发按下许可。切窗撤销本帧，回到托管锁外重新读图。"""
        from modules.control import screen_guard
        # _read_control 已在异常转换前登记原图。两侧的意图绑定检查仍须独立记录。
        self.walk_gate()
        in_review=False
        try:
            self.confirmed=None
            ctx.check()
            self.check_epoch()
            proof=self.proof
            marker=vars(ctx).get("_stranded_failure") if ctx.phase=="coffee_failure" else vars(ctx).get("_activity_anchor")
            previous=self.review_frame
            if proof is not None and proof.kind=="峰值结算调整":
                if not self._peak_bound(ctx) or self.peak_binding[3].point!=point:
                    raise screen_guard.NavChanged("峰值原票或本次点击已改变，未操作")
                marker=self.peak_binding
            if ctx.phase=="coffee_failure" and marker is None:
                marker=vars(ctx).get("_failed_coffee_ticket")
            if ctx.phase.startswith("hotel_"):
                marker=ctx.hotel_action
            elif proof is not None and proof.kind=="红藤查阅":
                marker=vars(ctx).get("_vine_panel_target")
            elif proof is not None and proof.kind=="红藤倍速":
                marker=vars(ctx).get("_vine_speed_target")
            elif ctx.phase=="party_back":
                marker=vars(ctx).get("_party_expected")
            elif ctx.phase=="vine_exit":
                marker=vars(ctx).get("_vine_settled_exit")
            elif ctx.phase=="vine_chapter" or proof is not None and proof.kind=="红藤大厅挑战":
                marker=vars(ctx).get("vine_lobby_order")
            elif ctx.phase in CLICK_MARKS:
                marker=vars(ctx).get(CLICK_MARKS[ctx.phase])
            elif proof is not None and proof.kind in ("咖啡选料","咖啡下一步"):
                marker=vars(ctx).get("_coffee_choice")
            elif proof is not None and proof.kind=="局部导航":
                marker=vars(ctx).get("_local_nav")
            elif isinstance(proof,screen_guard._PrecisionExit):
                marker=proof.binding
            elif vars(ctx).get("_menu_mark") is not None:
                marker=vars(ctx).get("_menu_mark")
            elif proof is not None and proof.kind=="轮切设置":
                marker=vars(ctx).get("_precision_target")
            elif proof is not None and proof.kind=="手牌选择":
                marker=vars(ctx).get("_vine_hand_proof")
            elif proof is not None and proof.kind=="确认本手":
                marker=vars(ctx).get("_vine_submit")
            elif proof is not None and proof.kind=="红藤回合导航":
                marker=vars(ctx).get("_vine_turn_target")
            elif proof is not None and proof.kind=="核实原店":
                marker=vars(ctx).get("_vine_store")
            elif proof is not None and proof.kind=="竞秘包厢":
                marker=vars(ctx).get("_vine_room_target")
            if ctx.phase=="case_party":
                marker=self.case_start
                if marker is None:
                    raise RuntimeError("缺少原周本开战记录，未按下")
                marker.check(ctx,self.pending_click())
            observed=None
            in_review=True
            try:
                observed=screen_guard.confirm(ctx,proof,point,moving=moving)
            except screen_guard.FrameUnclear as error:
                if moving or proof is None:
                    raise
                in_review=False
                proof=self._rebuild_static(ctx,error,proof=proof,point=point)
            in_review=False
            if not moving and point is not None and vars(ctx).get("_missed_target") is not None:
                clicks.review_retry(ctx,self.review_frame)
            if proof.kind=="行令免费领取" and not moving:
                marker=vars(ctx).get("_pass_review")
            if proof.kind=="竞秘包厢" and observed is not None and marker is not None:
                action=self.pending_click()
                if action is not None and not action.restricted and not action.retries and clicks.unsent(ctx,action):
                    marker=_RoomReview(marker,*observed,action,(vars(ctx).get("_menu_owner"),vars(ctx).get("cycle_owner")))
            if proof.kind=="局部导航" and observed is not None and marker is not None:
                # 共享临按已识别的控件，不重新截图或读字。补点和受限动作仍要求原精确点。
                action=self.pending_click()
                if action is not None and not action.restricted and clicks.unsent(ctx,action):
                    ledger,session=vars(ctx).get("ledger"),vars(ctx).get("energy_session")
                    marker=_PanelReview(marker,*observed,action,ledger,getattr(ledger,"owner",None),
                                        session,getattr(session,"key",None))
            if ctx.phase=="case_party":
                marker.check(ctx,self.pending_click())
            if proof.kind in ("红藤查阅","红藤倍速"):
                key="_vine_panel_target" if proof.kind=="红藤查阅" else "_vine_speed_target"
                if (not marker or marker is not vars(ctx).get(key)
                        or not moving and (self.review_frame is None or self.review_frame is proof.frame
                                          or previous is None or previous is self.review_frame)):
                    raise screen_guard.NavChanged("牌桌原凭据已撤销或临按新帧无效，未操作")
            if proof.kind in ("咖啡选料","咖啡下一步"):
                if (marker is None or marker is not vars(ctx).get("_coffee_choice")
                        or self.review_frame is None or self.review_frame is proof.frame
                        or proof.kind=="咖啡选料" and not moving and (previous is None or previous is self.review_frame)):
                    raise screen_guard.OrderChanged("原订单已变化或缺少独立临按画面，未操作")
            if proof.kind=="峰值结算调整":
                if (not self._peak_bound(ctx) or marker is not self.peak_binding or self.review_frame is None
                        or not moving and (previous is None or self.review_frame is previous)):
                    raise screen_guard.NavChanged("峰值原步骤已撤销或未取得独立临按帧，未操作")
            if not moving and ctx.phase in ("coffee_start","coffee_claim"):
                # 只在临按新图已经过原业务检查后绑定。复读期间不沿用上一帧的历史余额或旧确认许可。
                marker=self._coffee_payment(ctx,proof)
                if marker is None:
                    raise RuntimeError("营业实读报价、原票或本次领取状态已变化，未发送")
        except (screen_guard.CombatChanged,screen_guard.SeekChanged,screen_guard.OrderChanged) as exc:
            if not in_review:
                frame=self.review_frame if self.review_frame is not None else ctx._frame
                self.note_block("motion",frame,exc,click=point is not None,target_valid=False,sent_count=0)
            # 没有发出按键，没有可重用的许可。战斗或寻路必须重取新帧，不重放旧指令。
            self.discard()
            raise
        except (desktop.Stopped,desktop.FocusChange,desktop.InputPending,restart.PlayError):
            raise
        except Exception as exc:
            if not in_review:
                frame=self.review_frame if self.review_frame is not None else ctx._frame
                code="blocked" if isinstance(exc,RuntimeError) else "exception"
                self.note_block(code,frame,exc,click=point is not None,target_valid=False,sent_count=0)
            self._decline_frame(ctx,exc)
        # 带落点的移动只由 Controller.move 调用。紧接着 before_move 会做完整核窗，
        # 这里没有按下许可可交付，不再连续做两次相同检查。转镜和临按走原路径。
        if moving and point is not None:
            return
        # 识图后的核窗也消耗时效，不能用检查结束的时间给上一张图续期。
        checked=time.monotonic()
        self.verify(identity=False)
        self.check_epoch()
        # 移动指针不会发放按下许可。落点复核成功后仍需在真正发送前重新检查。
        if not moving:
            # 只绑定原帧和临按帧核实过的标记。托管应答后标记被替换即撤权。
            self.confirmed=(proof,checked,marker)

    def discard(self):
        """撤销尚未按下的动作，丢弃落点。停机、失焦、锁屏等仍由原看护优先处理。"""
        self.proof=self.confirmed=self.target=None
        self.review_frame=None
        self.peak_binding=None

        vars(self.ctx).pop("_entry_review",None)
        vars(self.ctx).pop("_pass_review",None)
        # 撤权不产生新输入。仍有按键托管时不因文件查询拖延松手，独立看护继续复查身份。
        self.verify(identity=self.held is None or not self.held.active)

    def pointer_away(self):
        """指针在窗口外时禁止发送。已核实的战斗和转镜头可重读，菜单及费用点击不能沿用落点。"""
        from modules.control import screen_guard
        self.check_epoch()
        proof=self.proof
        if self.ctx.phase=="story_skip":
            self.interrupted()
        if (proof and proof.frame is self.ctx._frame and proof.phase==self.ctx.phase
                and proof.target is None and proof.control is None):
            self.discard()
            if proof.kind=="实战" and (proof.phase in screen_guard.COMBAT
                    or isinstance(proof,screen_guard._HotelProof) or proof.phase=="combat_tool"):
                raise screen_guard.CombatChanged("鼠标在游戏外，略过当前鼠标动作")
            if proof.kind=="奖励标记" and proof.phase=="seek":
                raise screen_guard.SeekChanged("鼠标在游戏外，取消剩余转向")
        self.interrupted()

    def can_resume(self):
        """失焦策略和原窗移动分开判断。没有自动切回权限时只能在原窗仍在前台时等稳定。"""
        ctx=self.ctx
        state=vars(ctx)
        if type(ctx.game) is not desktop.Game:
            return False
        if ((state.get("vine_focus") is not None and not ctx.claim_attempted) or state.get("auto_focus")
                or state.get("story_wait") is True or session_guard.desk is not None and ctx.writable):
            return True
        if (not ctx.writable or self.stop.is_set() or desktop.gui.GetForegroundWindow()!=ctx.game.hwnd
                or desktop.gui.IsIconic(ctx.game.hwnd)):
            return False
        return state.get("_shift_start") is not None or self._moved_frame() or self.loading_shift() is not None

    def _moved_frame(self):
        """原窗已恢复而旧帧已作废。只供等新图和撤销输入使用，不能据此继承原识别或许可。"""
        ctx=self.ctx
        return (ctx.frame_epoch!=ctx.focus_epoch and any(
                stamp==ctx.frame_epoch and ctx.same_read_scope(game,stamp)
                for game,stamp in vars(ctx).get("_shift_chain",())))

    def loading_shift(self):
        """只报告原窗的纯平移，不授予输入。是否能继续和是否已送达由各自的凭据另行核对。"""
        ctx=self.ctx
        if vars(ctx).get("story_wait") is True:
            return self._limited_shift()
        old=ctx.game
        seal=self.seal
        if (self.closed or self.stop.is_set() or self.done.is_set() or time.monotonic()>=ctx.end
                or type(old) is not desktop.Game or not ctx.writable
                or ctx.stop is not self.stop or self.held is None or seal is None
                or vars(ctx).get("_watch") is not self or vars(ctx).get("_guard_game")!=old
                or seal.identity[:2]!=(old.pid,old.hwnd)):
            return None
        # 持键、托管应答、计时操作及待核账目都不能阻止发现窗口移动。这里只取原句柄当前几何，
        # 不等松键锁，不读取文件，不修改窗口、聚焦代次、动作、旧票或发送状态。
        try:
            if (not desktop.gui.IsWindow(old.hwnd) or desktop.gui.IsIconic(old.hwnd)
                    or not desktop.gui.IsWindowVisible(old.hwnd)
                    or (not vars(ctx).get("auto_focus") and session_guard.desk is None
                        and desktop.gui.GetForegroundWindow()!=old.hwnd)):
                return None
            current=desktop.Game.inspect(old.hwnd)
            if (current.hwnd!=old.hwnd or current.pid!=old.pid or current.size!=old.size
                    or current.origin==old.origin or desktop.gui.GetClassName(old.hwnd)!="UnrealWindow"):
                return None
            desktop.desk_lease.require_here(old.pid)
        except (desktop.pywintypes.error,desktop.desk_lease.Stopped):
            return None
        # 移动中的候选只触发暂停。释放后由 Controller._loading_position 比较稳定位置，
        # 再经原 Seal 复核进程创建时间、文件版本、客户区及桌面。绝不在此重签或跟随另一个实例。
        return current if (self.ctx is ctx and ctx.game is old and self.seal is seal and not self.stop.is_set()) else None

    def _limited_shift(self):
        """独立剧情工具不接管焦点，也不接续已发手势。"""
        ctx=self.ctx
        standalone=vars(ctx).get("story_wait") is True and vars(ctx).get("task_id")=="story_skip"
        loading=(vars(ctx).get("task_id")=="preflight" and vars(ctx).get("_loading")
                 and ctx.phase in ("foreground","verify_assets","start_wait","enter","enter_wait") and self.seal is not None)
        # 普通导航也允许同一窗口纯平移。没有提交、未持键、无计时或消费时，作废旧坐标后再定位。
        from modules.control import screen_guard
        navigation=self.seal is not None and screen_guard.renewable(ctx)
        if (not (standalone or loading or navigation)
                or ctx._committing or (self.target is not None and not navigation) or self.held is None or self.held.active
                or ctx.claim_attempted and not navigation or vars(ctx).get("_payment") or vars(ctx).get("_monthly")
                or self.stop.is_set() or ctx.game.size!=desktop.SIZE):
            return None
        old=ctx.game
        try:
            if desktop.gui.IsIconic(old.hwnd) or not desktop.gui.IsWindowVisible(old.hwnd):
                return None
            current=desktop.Game.inspect(old.hwnd)
        except desktop.pywintypes.error:
            return None
        if current.pid==old.pid and current.size==old.size and current.origin!=old.origin:
            return current
        return None

    def restore_caption(self,foreground,*,manual=False):
        """仅在常规激活失败后尝试原窗标题。按下前复核同一轮次数，沿用原托管、看护和 F9 松键。"""
        ctx=self.ctx
        game=ctx.game
        if (self._caption is not None or self.held.active or self.held.registered or self.armed.is_set()
                or self.closed or self.busy() or foreground==game.hwnd or threading.get_ident()!=self.owner_thread):
            return False
        self.verify(foreground=False)
        game.verify(False)
        point=desktop._title_point(game,self.stop)
        if point is None:
            return False
        day=getattr(ctx.stop,"_maid49_day",None)
        day_check=None
        if day is not None:
            from modules.management.resources import energy_clock
            day_check=(day,energy_clock.day)
        pending=_Caption(game,foreground,ctx.focus_epoch,point,manual,day_check)
        self._caption=pending
        try:
            self._check_caption(pending,positioned=False)
            desktop.win32api.SetCursorPos(point)
            # 指针未落在同一原窗标题时不按，不能将其它窗口或游戏客户区当成激活区。
            if desktop.win32api.GetCursorPos()!=point:
                return False
            with self.held.press(desktop.wc.VK_LBUTTON):
                self.stop.wait(.032)
            return True
        finally:
            self._caption=None

    def _check_caption(self,pending,*,positioned=True):
        """托管前后查实际窗口、会话、角色权限和标题命中。锁内只核对最后一刻即时状态。"""
        ctx=self.ctx
        game=pending.game
        from modules.session.preflight.game_launcher import _ACTIVE_POPUP
        self.verify(foreground=False)
        if (ctx.game is not game or self.seal is None or self.lease is not session_guard.desk
                or desktop.gui.GetForegroundWindow()!=pending.foreground or desktop.gui.IsIconic(game.hwnd)
                or not ctx._caption_allowed(pending.foreground)):
            raise desktop.WindowPending("原窗还原条件有变，未点标题栏",game.hwnd)
        desktop._focus_desktop(game)
        self.seal.verify(game)
        if (_ACTIVE_POPUP(game.hwnd)!=game.hwnd or not desktop._title_hit(game.hwnd,pending.point)):
            raise desktop.WindowPending("标题被遮挡或弹窗待处理",game.hwnd)
        ctx._check_stop()
        self._caption_now(pending,positioned)
        return pending

    def _caption_now(self,pending,positioned=True):
        ctx=self.ctx
        hwnd=pending.game.hwnd
        gate=vars(ctx).get("vine_focus")
        if (pending is not self._caption or ctx.game is not pending.game or self is not ctx._watch
                or threading.get_ident()!=self.owner_thread or self.closed or self.stop.is_set() or self.done.is_set()
                or ctx.focus_epoch!=pending.epoch or not ctx.writable or ctx._committing or vars(ctx).get("story_wait")
                or self.armed.is_set() or self.held.keys or self.release_error is not None or self.busy()
                or time.monotonic()>=ctx.end or not self.relay.alive()
                or not ctx._caption_available(pending.foreground,pending.manual)
                or (not pending.manual and not ctx.auto_focus)
                or (pending.manual and (gate is None or not gate.pending.is_set() or ctx.claim_attempted))
                or desktop.gui.GetForegroundWindow()!=pending.foreground or pending.foreground==hwnd
                or not desktop.gui.IsWindowEnabled(hwnd) or not desktop.gui.IsWindowVisible(hwnd)
                or desktop.gui.IsIconic(hwnd) or desktop.Game.inspect(hwnd)!=pending.game
                or desktop.gui.WindowFromPoint(pending.point)!=hwnd
                or (positioned and desktop.win32api.GetCursorPos()!=pending.point)):
            raise desktop.WindowPending("原游戏窗口或标题落点已变化，未按下",hwnd)

    def busy(self,code=None):
        """只看冲突键当前是否按住。排除本任务持有的按键，绝不主动松开用户的键。"""
        keys=MODIFIERS if code is None or code in MODIFIERS else (*MODIFIERS,code)
        return any(k not in self.held.keys and desktop.USER.GetAsyncKeyState(k)&0x8000 for k in keys)

    def same_foreground(self):
        """未开启自动聚焦时，只允许原游戏仍在前台且窗口身份已锁定的按键冲突等待，不主动切窗。"""
        ctx=self.ctx
        return (ctx.writable and type(ctx.game) is desktop.Game and self.armed.is_set() and self.seal is not None
                and not ctx.focus_pending.is_set() and ctx.frame_epoch==ctx.focus_epoch
                and desktop.gui.GetForegroundWindow()==ctx.game.hwnd and not desktop.gui.IsIconic(ctx.game.hwnd))

    def _result_pending(self):
        """撤销旧动作时只核内存送达和占位。未登记的新报价不算发送，任何在途凭据都不能借换窗重发。"""
        ctx=self.ctx
        state=vars(ctx)
        payment=state.get("_payment")
        action=state.get("_last_click")
        ledger=state.get("ledger")
        return bool((ctx.phase.startswith("hotel_") and (state.get("hotel_sent")
                    or getattr(state.get("journal"),"pending_send",None)))
                    or (payment is not None and (payment is not state.get("_reward_quote") or state.get("_sent")))
                    or state.get("_monthly") is not None or state.get("cost_token") is not None
                    or getattr(ctx.run_record,"pending",None) or ledger is not None and ledger.pending()
                    or action and not action.finished and action.phase==ctx.phase
                    and (action.attempted or action.sent_at or action.uncertain or action.before!=ctx.delivered))

    def unreserved_payment(self):
        """仅判断业务能否撤销未发送的原请求，绝不签发按下许可或清除已登记的占位。"""
        ctx=self.ctx
        state=vars(ctx)
        token=state.get("_payment")
        action=state.get("_last_click")
        if (not token or not action or not ctx.paid or self.held.active or self.stop.is_set()
                or state.get("_sent") is not False or action.phase!=ctx.phase or action.task!=ctx.task_id
                or action.before!=ctx.delivered or action.attempted or action.sent_at or action.finished or action.uncertain
                or action.retries or action.requested or not action.restricted
                or not ctx.same_read_scope(action.game,action.epoch)
                or not token.owner or token.owner!=ctx.ledger.owner or token.owner!=ctx.energy_session.key):
            return False
        if ctx.phase=="coffee_claim":
            opened=state.get("_coffee_opened")
            return bool(token is state.get("coffee_ticket") and opened and opened[0] is token
                        and state.get("_coffee_claim_point") and state.get("_reward_quote") is None
                        and state.get("_coffee_prepared") is None
                        and state.get("_coffee_delivered") is None and state.get("_coffee_result") is None
                        and any(t is token for t in ctx.ledger.pending()))
        return bool(ctx.phase in ("vine_balance","coffee_start","reward_claim","case_claim","refill_confirm")
                    and token is state.get("_reward_quote") and not ctx.ledger.pending()
                    and not getattr(ctx.run_record,"pending",None)
                    and (ctx.phase!="vine_balance" or not ctx.claim_attempted))

    def _withdraw_shift(self):
        """仅在锁外撤回同前台平移前的未发动作。重核原意图交还各业务，不启动牌桌失焦等待器。"""
        from modules.control import screen_guard
        ctx=self.ctx
        state=vars(ctx)
        if (self.stop.is_set() or self.closed or ctx._committing or self.held.active
                or self.release_error is not None or self.held.channel_failed):
            return
        if state.get("_shift_start") is not None:
            ctx.check()
        if not self._moved_frame():
            return
        self.proof=self.confirmed=self.target=None
        if self.shifted_combat==(ctx.frame_epoch,ctx.phase,ctx.delivered):
            raise screen_guard.CombatChanged("同窗平移已撤销原战斗判定，交回本场取新帧")
        if ctx.phase=="party_back" and state.get("_party_expected") is not None:
            raise screen_guard.NavChanged("原窗平移，重新核实搭档返回前的队伍")
        if ctx.phase=="battle" and state.get("_precision_exit") is not None:
            raise screen_guard.NavChanged("配队设置原窗移动，撤回本次尚未发出的 Esc")
        if screen_guard.local_relocation(ctx):
            raise screen_guard.NavChanged("同窗平移已撤销未发的原点，由原步骤重新核实")
        if ctx.phase in screen_guard.LOCAL_TARGETS and ctx.phase!="vine_select":
            raise retrying.FrameChanged("本次操作没有未发证明，保留原票和送达状态")
        if ctx.phase in screen_guard.PAID:
            if self.unreserved_payment():
                if ctx.phase in ("coffee_start","coffee_claim"):
                    # 原窗恢复后控制器会清空业务图。先取本代只读新帧，才能让原票进入业务的重新核号。
                    intent=state.get("_coffee_intent")
                    until=state.get("_coffee_payment_deadline")
                    if not intent or not until:
                        raise retrying.FrameChanged("原营业意图或时限已失效，未提交")
                    for fresh in retrying.samples(ctx,deadline=until,observe_only=True):
                        if (state.get("_coffee_intent") is not intent or not self.unreserved_payment()
                                or state.get("_coffee_payment_deadline")!=until):
                            raise retrying.FrameChanged("重读期间本次营业许可改变，未提交")
                        if fresh is not None and fresh is ctx._frame and ctx.same_window_after_shift(intent.game,intent.epoch):
                            break
                    else:
                        raise retrying.FrameChanged("原窗恢复后未取得本代有效画面，保留原票")
                raise screen_guard.NavChanged("原窗平移，撤销尚未登记的本次落点，重新核实原票")
            raise retrying.FrameChanged("费用已经预留或投递状态不明，保留原票待核")
        if ctx.phase=="coffee_play" and state.get("_peak_adjust") is not None:
            raise screen_guard.NavChanged("原窗平移，重新核实峰值当前层及份数")
        if ctx.phase=="coffee_play" and state.get("_brewing") is not None:
            raise screen_guard.BrewMoving("原窗平移，撤销本帧制作按键")
        if ctx.phase=="coffee_play" and state.get("_coffee_choice") is not None:
            raise screen_guard.OrderChanged("原窗平移，重新核实当前订单")
        if ctx.phase in ("case_party","case_seek","case_open","seek"):
            if ctx.phase=="case_party":
                raise screen_guard.NavChanged("原窗平移，重新核实原关和四人")
            raise screen_guard.SeekRefocus("原窗平移，重新核实当前目标和交互")
        if _table_context(ctx):
            if self._result_pending():
                raise retrying.FrameChanged("牌桌原动作可能送达，保留回执，禁止重发")
            raise screen_guard.NavChanged("原窗平移，重新观察原牌桌，不重放旧意图")
        if state.get("_combat") is not None or ctx.phase=="combat_tool":
            raise screen_guard.CombatChanged("原窗平移，重新判断战斗画面")
        if self._result_pending():
            raise retrying.FrameChanged("原帧已失效，本次操作只核结果，不重发")
        raise desktop.InputPending()

    def interrupted(self,*,nav_offset=None):
        """只取消尚未发送的动作。等待发生在 Ownership 解锁之后，避免看护线程等不到松键。"""
        if not self.ctx._committing:
            scene=self.review_frame if self.review_frame is not None else vars(self.ctx).get("_frame")
            self.note_block("blocked",scene,click=True)
            self._withdraw_shift()
            from modules.control import screen_guard
            if self.same_foreground() and screen_guard.local_relocation(self.ctx):
                self.discard()
                raise screen_guard.NavChanged("本次临按受到干扰，撤销未发的原点")
        if self.ctx.phase in ("vine_balance","coffee_start","coffee_claim") and self.unreserved_payment():
            from modules.control import screen_guard
            self.proof=self.confirmed=self.target=None
            raise screen_guard.NavChanged("本次临按受到干扰，撤回未发请求，重新核实原票")
        if vars(self.ctx).get("_vine_speed_target") is not None:
            from modules.control import screen_guard
            self.proof=self.confirmed=self.target=None
            raise screen_guard.NavChanged("倍速未发送，撤销旧角标后重读本回合")
        if vars(self.ctx).get("_peak_adjust") is not None:
            from modules.control import screen_guard
            self.proof=self.confirmed=self.target=self.peak_binding=None
            raise screen_guard.NavChanged("峰值步骤受干扰，撤销当前未发出的点击")
        if self.ctx.phase=="combat_tool":
            from modules.control import screen_guard
            self.discard()
            raise screen_guard.CombatChanged("战斗按键冲突，等新帧")
        if self.ctx.phase=="story_skip":
            # 用户正在挪动鼠标，只撤销尚未送出的指令，交还局部识别；不能误点移动后的别处。
            from modules.control import screen_guard
            self.discard()
            raise screen_guard.NavChanged("跳过按钮重新定位")
        if (not _table_context(self.ctx) and (self.ctx.focus_pending.is_set()
                or self.ctx.frame_epoch!=self.ctx.focus_epoch) and self._result_pending()):
            self.confirmed=self.proof=self.target=None
            raise retrying.FrameChanged("原帧已失效，本次操作只核结果，不重发")
        if self.can_resume() or self.same_foreground():
            self.confirmed=self.proof=self.target=None
            error=desktop.InputPending()
            if nav_offset is not None:
                error._nav_offset=nav_offset
            raise error
        self.fail("interference")

    def check_epoch(self):
        """识别、移动或托管握手中失焦，即使前台已回来也不能发送旧画面产生的指令。"""
        ctx=self.ctx
        if (ctx.focus_pending.is_set() or ctx.frame_epoch!=ctx.focus_epoch
                or ctx.game is not None and (desktop.gui.GetForegroundWindow()!=ctx.game.hwnd
                    or desktop.gui.IsIconic(ctx.game.hwnd)) and self.can_resume()):
            self.interrupted()

    def _hotel_press(self,proof,submitted,code,cursor):
        """只认本次旅馆的原动作。只比对握手前已核实的对象，转镜、滚动和悬停都没有按下权限。"""
        from modules.control import screen_guard
        ctx=self.ctx
        if (not isinstance(proof,screen_guard._HotelProof) or not proof.bound(ctx)
                or len(submitted)!=3 or submitted[2] is not proof.action
                or proof.action.code!=code or code==-1):
            self.fail("unknown")
        action=proof.action
        # 同一受托 W 期间可按一次已由目标门及房号核实的疾跑键。不能将上一步的已发标志复位。
        sprint=(action.name.startswith("sprint_") and code==desktop.KEYS["dodge"]
                and desktop.KEYS["forward"] in self.held.keys and bool(proof.pending)
                and proof.pending.startswith("walk_") and ctx.hotel_sent)
        if ctx.hotel_sent and not sprint:
            self.fail("unknown")
        if proof.kind=="实战":
            attack={"battle_strike":desktop.wc.VK_LBUTTON,"battle_charge":desktop.wc.VK_LBUTTON,
                    "battle_parry":desktop.wc.VK_RBUTTON,
                    **{"battle_"+key:desktop.KEYS[key] for key in ("skill","ultimate","dodge","interact")},
                    **{"assist_slot"+str(slot):desktop.KEYS["slot"+str(slot)] for slot in (2,3,4)}}
            if (attack.get(action.name)!=code or proof.target is not None or self.target is not None
                    or self.review_frame is not proof.frame or proof.frame.flags.writeable
                    or ctx.hotel_epoch!=ctx.focus_epoch):
                raise screen_guard.CombatChanged("旅馆战斗按键或窗口已变化，未发出")
        elif proof.target is not None:
            # 仅原可逆步骤可以取得点击模块批准的那一次补点。普通首次动作必须仍是本次准备。
            click=self.pending_click()
            # proof.bound 已核同一意图和 journal.pending_send。这里只补临按真实键、指针与窗口落点。
            if (click is not proof.click or code!=desktop.wc.VK_LBUTTON or cursor!=self.target
                    or self.target!=ctx.game.point(*proof.target)):
                self.fail("unknown")
        else:
            keys=("forward","backward","left","right","interact","esc","hotel_bag","hotel_walk")
            if (self.target is not None or not sprint and (proof.pending!=action.name
                    or code not in {desktop.KEYS[k] for k in keys})):
                self.fail("unknown")

    def _confirm_wheel(self,point):
        """滚轮不进入托管按下。消耗本格最新凭据，核窗及停机检查不能延长旅馆 120 毫秒的许可。"""
        from modules.control import screen_guard
        ctx=self.ctx
        proof,permit=self.proof,self.confirmed
        self.confirmed=None
        hotel=ctx.phase.startswith("hotel_")
        if (not proof or not permit or len(permit)!=3 or permit[0] is not proof
                or proof.frame is not ctx._frame or proof.phase!=ctx.phase or self.target!=point
                or self.review_frame is None or self.review_frame is proof.frame or self.held.active):
            self.fail("unknown")
        if hotel and (not isinstance(proof,screen_guard._HotelProof) or not proof.bound(ctx)
                or not ctx.phase.startswith(("hotel_shelf_","hotel_view_"))
                or proof.kind!="旅馆导航" or proof.action.code!=-1 or not proof.target
                or proof.pending!=proof.action.name or ctx.hotel_sent
                or permit[2] is not proof.action or ctx.game.point(*proof.target)!=point):
            self.fail("unknown")
        ctx._check_stop()
        self.check_epoch()
        screen_guard._fresh(ctx,proof.kind)
        cursor=desktop.win32api.GetCursorPos()
        if (self.busy() or desktop.gui.GetForegroundWindow()!=ctx.game.hwnd
                or desktop.gui.WindowFromPoint(cursor)!=ctx.game.hwnd
                or desktop.Game.inspect(ctx.game.hwnd)!=ctx.game
                or max(abs(a-b) for a,b in zip(point,cursor))>4):
            self.interrupted()
        if not self.link_ready("滚轮复核"):
            self.fail("f9" if self.lease is not None and self.lease.f9_requested else "entry_lost")
        if desktop.USER.GetAsyncKeyState(desktop.wc.VK_F9)&0x8001:
            self.fail("f9")
        if self.stop.is_set() or self.done.is_set():
            self.fail("cancelled")
        if not self.armed.is_set() or ctx.focus_pending.is_set() or ctx.frame_epoch!=ctx.focus_epoch:
            self.interrupted()
        now=time.monotonic()
        if (proof is not self.proof or self.target!=point or proof.frame is not ctx._frame
                or ctx.focus_pending.is_set() or ctx.frame_epoch!=ctx.focus_epoch or ctx.phase!=proof.phase
                or now>=ctx.end or now<permit[1]
                or hotel and (ctx.hotel_sent or not proof.bound(ctx))):
            raise retrying.FrameChanged("本格滚动的原页、定位或时限已变化，未滚动")
        if hotel:
            ctx.hotel_sent=True

    def before_move(self,point,*,stationary=False):
        """检查指针落点归属、人工组合键和滚轮期间的手动移动，避免影响其他应用。"""
        from modules.control import screen_guard
        proof=self.proof
        dragging=isinstance(proof,screen_guard._CrownProof) and self.held is not None and self.held.active
        # 按下前已核实文件，独立看护仍按原周期复核。仅双冠手势中段省去同步文件查询。
        self.verify(identity=not dragging)
        self.walk_gate()
        self.check_epoch()
        if dragging:
            ctx=self.ctx
            act=self.pending_click(releasing=True)
            if (stationary or self.proof is not proof or proof.frame is not ctx._frame or ctx.phase!=proof.phase
                    or self.target!=point or ctx.task_id!="vine" or ctx._watch is not self or ctx.game is not proof.game
                    or ctx.focus_epoch!=proof.epoch or not self.armed.is_set() or ctx._committing
                    or self.release_error is not None or set(self.held.keys)!={desktop.wc.VK_LBUTTON}
                    or not act or not act.attempted or act.game is not proof.game or act.before!=proof.sent
                    or act.point!=proof.target or act.retries or act.requested or ctx.claim_attempted
                    or vars(ctx).get("_payment") is not None):
                raise desktop.InputPending("双冠原手势已中断，只核对结果")
            # 与 reorder_crowns_at 同一条路径。上一段的原鼠标位置须仍在游戏内，不接管手动拖动。
            x,y=proof.target
            prior=next((ctx.game.point(x,v-6) for v in range(y+6,proof.end[1]+1,6)
                        if ctx.game.point(x,v)==point),None)
            cursor=desktop.win32api.GetCursorPos()
            if (prior is None or desktop.gui.WindowFromPoint(cursor)!=ctx.game.hwnd
                    or max(abs(a-b) for a,b in zip(cursor,prior))>4):
                raise desktop.InputPending("双冠拖动偏离原路径，只核对结果")
        if self.busy():
            self.interrupted()
        if desktop.gui.WindowFromPoint(point)!=self.ctx.game.hwnd:
            self.pointer_away()
        if stationary and max(abs(a-b) for a,b in zip(point,desktop.win32api.GetCursorPos()))>4:
            self.interrupted()

        if stationary:
            try:
                self._confirm_wheel(point)
            except Exception as exc:
                self.note_block("blocked",self.review_frame,exc,sent_count=0)
                if isinstance(exc,screen_guard.FrameUnclear) and screen_guard.renewable(self.ctx):
                    raise desktop.RefreshInput("本格滚动许可已过期，未滚动") from exc
                raise

    def _coffee_reserved(self,ctx,proof,mark):
        """核查同一次登记的内存对象，不改业务状态。开局和领取分别绑定报价页和已冻结的单次机会。"""
        state=vars(ctx)
        act=self.pending_click()
        token=state.get("_payment")
        if (not mark or mark[0] is not act or not act or not act.restricted or act.retries or act.requested
                or mark[-6] is not state.get("_coffee_intent") or mark[-5]!=state.get("_coffee_payment_deadline")
                or time.monotonic()>=mark[-5] or mark[-6].record is not ctx.run_record
                or mark[-6].daily is not state.get("_daily_coffee")
                or act.game is not ctx.game or act.point!=proof.target or act.epoch!=ctx.focus_epoch
                or self.target!=ctx.game.point(*proof.target) or not ctx.paid or not ctx.claim_attempted
                or token is None or token is not mark[1] or token is not state.get("coffee_ticket")
                or state.get("_reward_quote") is not None or state.get("_sent") is not False
                or state.get("_quote_epoch")!=ctx.focus_epoch or ctx.focus_pending.is_set()
                or mark[-4] is not ctx.ledger or mark[-3] is not ctx.energy_session
                or not token.owner or token.owner!=ctx.ledger.owner or token.owner!=ctx.energy_session.key
                or not any(item is token for item in ctx.ledger.pending())):
            return False
        reserved=state.get("_coffee_prepared")
        if proof.phase=="coffee_start":
            return (len(mark)==9 and mark[2] is state.get("_coffee_listing") and reserved is None
                    and state.get("_coffee_opened") is None and state.get("_coffee_delivered") is not token)
        return bool(proof.phase=="coffee_claim" and len(mark)==12 and reserved and reserved[0] is token
                    and reserved[1]==ctx.delivered and reserved[2] is ctx.game and reserved[3]==ctx.focus_epoch
                    and reserved[4]==mark[-1] and reserved[5] is mark[3] and reserved[6] is act
                    and reserved[7] is mark[-2]
                    and state.get("_coffee_epoch")==ctx.focus_epoch and state.get("_coffee_delivered") is token
                    and state.get("_coffee_opened") is None and mark[2][0] is token and mark[2][1] is ctx.game
                    and mark[3] is state.get("_coffee_claim_point") and mark[-1]==state.get("_coffee_before")
                    and mark[4] is state.get("_coffee_original") and mark[5] is state.get("_peak_one")
                    and (token.name!="peak" or mark[5] and time.monotonic()<mark[5].deadline)
                    and state.get("_coffee_refresh") is None and state.get("_coffee_result") is None)

    def _review_registered(self,proof,submitted,deadline):
        """慢登记只允许原调用锁外再核一次。保留原临按帧和时钟，单独绑定本次复核图及采集、完成时间。"""
        from modules.coffee import coffee_targets
        ctx=self.ctx
        mark=submitted[2]
        if (not deadline or deadline!=vars(ctx).get("_coffee_payment_deadline")
                or self.review_frame is not mark[-2] or not self._coffee_reserved(ctx,proof,mark)):
            raise retrying.FrameChanged("登记后缺少原临按凭据或时限，保留原票，未按下")
        until=min(ctx.end,deadline)

        def check():
            ctx._check_stop()
            if (self.ctx is not ctx or not ctx._committing or self.held.active or not self.armed.is_set()
                    or self.proof is not proof or ctx.phase!=proof.phase or ctx._frame is not proof.frame
                    or ctx.frame_epoch!=ctx.focus_epoch or not self._coffee_reserved(ctx,proof,mark)
                    or time.monotonic()>=until or vars(ctx).get("_coffee_payment_deadline")!=deadline
                    or self.busy(desktop.wc.VK_LBUTTON) or desktop.win32api.GetCursorPos()!=self.target
                    or desktop.gui.WindowFromPoint(self.target)!=ctx.game.hwnd):
                raise retrying.FrameChanged("登记后本次营业凭据、窗口或原落点有变，未发送")

        check()
        observed=time.monotonic()
        fresh=None
        try:
            fresh=ctx._pixels()
            if fresh is None or fresh is proof.frame or fresh is mark[-2]:
                fresh=None
                raise retrying.FrameChanged("未取得独立复核画面，保留原票")
            fresh.setflags(write=False)
            self.review_frame=fresh
            check()
            if coffee_targets.prepared_target(ctx,fresh,proof.target) is not True:
                raise retrying.FrameChanged("登记后原关、实读报价或原点未能独立复核，保留原票，未发送")
            checked=time.monotonic()
            self.verify()
            check()
            if self.review_frame is not fresh or not submitted[1]<=observed<=checked<until:
                raise retrying.FrameChanged("本笔复核帧或时间无效，未发送")
            return _PreparedReview(fresh,observed,checked,until)
        except Exception as exc:
            # _pixels 抛出标准暗帧时，公共层已把本轮脱敏原图绑定到原异常。
            # 仅该情形让它按异常取图，其他无图失败禁止回退到登记前的旧图。
            scene=fresh
            if scene is None:
                sample=vars(exc).get("_maid_dark_sample")
                history=vars(ctx).get("run_record")
                if not (vision.dark_frame(exc) and sample and sample[0] is getattr(history,"_scene_run",None)
                        and getattr(history,"_scene_controller",None) is ctx and sample[2]>=observed):
                    scene=desktop._NO_CAPTURE
            self.note_block("receipt",scene,exc,click=True,pending=True,sent_count=0,
                            elapsed_ms=int(1000*(time.monotonic()-observed)))
            raise

    def before_down(self,code):
        """托管进程已应答。在本地松键锁外做完整检查、原票登记与回读，不在这里报告送达。"""
        self.walk_gate()
        if self._caption is not None:
            if code!=desktop.wc.VK_LBUTTON:
                raise desktop.WindowPending("标题恢复仅使用鼠标左键")
            return self._check_caption(self._caption)
        from modules.control import screen_guard
        ctx=self.ctx
        game,epoch=ctx.game,ctx.focus_epoch
        proof,submitted=self.proof,self.confirmed
        target,frame=self.target,self.review_frame
        sent=ctx.delivered
        task=vars(ctx).get("task_id")
        payment=vars(ctx).get("_payment")
        ledger,session=vars(ctx).get("ledger"),vars(ctx).get("energy_session")
        advance=code==desktop.KEYS["space"] and proof is not None and proof.kind=="咖啡下一步"
        click=self.pending_click() if advance or code==desktop.wc.VK_LBUTTON and target is not None else None
        ordinary=vars(ctx).get("story_wait") is not True
        peak=self.peak_binding
        deadline=vars(ctx).get("_coffee_payment_deadline")
        ctx._committing=True
        try:
            hotel,review,nav_landing=self._authorize(code,deadline=deadline)
            if ordinary and self.loading_shift() is not None:
                self.pause_focus()
            # 锁外检查停止和所属游戏日，锁内复核时不加载模块。
            ctx._check_stop()
            day=getattr(ctx.stop,"_maid49_day",None)
            day_check=None
            if day is not None:
                from modules.management.resources import energy_clock
                day_check=(day,energy_clock.day)
            if ordinary:
                if (self.ctx is not ctx or ctx.game is not game or ctx.focus_epoch!=epoch
                        or ctx.focus_pending.is_set() or not self.armed.is_set()):
                    raise desktop.InputPending()
                if peak is not None and (peak is not self.peak_binding or not self._peak_bound(ctx)):
                    raise retrying.FrameChanged("峰值本步已过期或凭据变化，未按下")
            if not submitted or proof is not self.proof or submitted[0] is not proof:
                raise retrying.FrameChanged("临按原凭据已撤销，未发送")
            # 在松键锁外保存已核过的原开关和指令。工具可以单独关闭，不一定触发整组停止。
            tool=None
            if proof.phase=="combat_tool":
                fight=vars(ctx).get("_tool_fight")
                if fight is None:
                    raise screen_guard.CombatChanged("原战斗工具已撤销")
                tool=(fight.flag,fight,fight.pending)
            elif proof.phase=="story_skip":
                tool=(getattr(ctx.stop,"_maid49_story",None),None,None)
            if proof.kind=="行令免费领取":
                capture=submitted[2]
                if not capture or capture is not vars(ctx).get("_pass_review") or capture[4] is not frame:
                    raise screen_guard.NavChanged("行令临按记录已变化，回到原票重新定位")
            elif screen_guard.needs_review_frame(ctx,proof.kind):
                if frame is None or frame is proof.frame or self.review_frame is not frame:
                    raise screen_guard.NavChanged("静态导航缺少独立临按帧，重新定位")
            return _Emission(ctx,task,game,epoch,sent,code,proof,submitted,target,frame,click,
                             payment,ledger,session,proof.phase in screen_guard.PAID,hotel,review,day_check,tool,
                             nav_landing=nav_landing)
        except desktop.InputPending as exc:
            # 只允许在原请求登记前撤回。先退出准备阶段，再由原控制器等待同一窗口稳定。
            changed=ctx.game is not game or ctx.focus_epoch!=epoch or ctx.focus_pending.is_set()
            if click is not None and frame is not None and not changed:
                offset=getattr(exc,"_nav_offset",None)
                if (offset is not None and click.point is not None and not click.restricted and not click.retries
                        and proof is not None and (proof.kind=="局部导航" and proof.target==click.point
                            or vars(ctx).get("_menu_mark") is not None and submitted
                            and submitted[2] is ctx._menu_mark and proof.kind==click.phase==ctx.phase
                            or proof.kind=="竞秘包厢" and submitted and isinstance(submitted[2],_RoomReview)
                            and submitted[2].action is click and submitted[2].frame is frame)
                        and target==game.point(*click.point) and frame is not proof.frame):
                    # 只记同一游戏内实鼠减目标的差值。不能把指针偏移写成页面或控件不成立。
                    self.note_block("nav_pointer",frame,exc,click=True,sent_count=0,
                                    offset_x=offset[0],offset_y=offset[1])
                else:
                    extra={"offset_x":offset[0],"offset_y":offset[1]} if offset is not None else {}
                    self.note_block("blocked",frame,exc,click=True,target_valid=False,sent_count=0,**extra)
            ctx._committing=False
            if ordinary and changed:
                # 不携带应急进程尚未撤回的登记等待窗口。先交 Ownership 解锁、撤销并报告原帧。
                if vars(ctx).get("_shift_start") is not None or self._moved_frame():
                    raise input_release.PressRevoked("按下前原窗移动，撤销本次准备") from exc
                if self._result_pending():
                    raise retrying.FrameChanged("原窗口变化，保留本次在途记录，未重放输入") from exc
            if click is not None and not changed and self.same_foreground() and screen_guard.local_relocation(ctx):
                raise screen_guard.NavChanged("提交前本次操作未发送，重新核实原目标") from exc
            raise
        except Exception as exc:
            # 锁外完整核验已收到停止时，也先抬起原持键，不能在等待未发键的撤销应答时仍按住前进。
            if self.stop.is_set() and self.held.active:
                self._release()
            # 失效分支可能主动 discard；此处用进入临按时的真实复核帧，不回退到决策图。
            if frame is not None and ctx is self.ctx and ctx.focus_epoch==epoch and ctx.game is game:
                actual=self.review_frame if self.review_frame is not None else frame
                self.note_block("blocked",actual,exc,click=click is not None,target_valid=False,sent_count=0)
            if click is not None and isinstance(exc,screen_guard.FrameUnclear):
                ctx._committing=False
                if screen_guard.local_relocation(ctx):
                    raise screen_guard.NavChanged("临按目标已变化，重新定位原操作") from exc
            raise
        finally:
            self.peak_binding=None
            ctx._committing=False

    def _live_at_emit(self,ctx,day_check):
        """窗口激活与游戏输入共享最后时刻的急停、所属日期和原看护，锁内不加载模块。"""
        # 与锁外完整停机检查保持同一边界。此处只采即时状态，停机锁存和分身取消交给锁外看护。
        if desktop.USER.GetAsyncKeyState(desktop.wc.VK_F9)&0x8001:
            raise input_release.PressStopped("f9")
        if not self.link_ready("临按复核"):
            if self.lease is not None and self.lease.f9_requested:
                raise input_release.PressStopped("f9")
            raise input_release.PressStopped("entry_lost")
        if self.stop.is_set() or ctx.stop is not self.stop:
            raise input_release.PressStopped("cancelled")
        day=getattr(ctx.stop,"_maid49_day",None)
        if ((day is None)!=(day_check is None) or day is not None and
                (day!=day_check[0] or day_check[1](int(time.time()))!=day)):
            raise input_release.PressStopped("new_day")
        self.walk_gate()
        now=time.monotonic()
        if (self.pulse is None or now-self.pulse>PULSE_LIMIT or self.thread is None or not self.thread.is_alive()
                or self.emergency is not None and not self.emergency._healthy()):
            raise input_release.PressStopped("watchdog")
        return now

    def _last_check(self,code,permit):
        """本地短锁只核已准备的对象和最后一刻的前台、原点、指针与急停，严禁重读或等待。"""
        if isinstance(permit,_Caption):
            self._live_at_emit(self.ctx,permit.day_check)
            return self._caption_now(permit)
        ctx=self.ctx
        game=permit.game
        proof=permit.proof
        state=vars(ctx)
        marker=permit.submitted[2]
        review=permit.review
        checked=permit.submitted[1]
        retry=state.get("_missed_target")
        if retry is not None and (code!=desktop.wc.VK_LBUTTON or not clicks.missed_retry(ctx,permit.click)
                or permit.frame is None or retry.reviewed is not permit.frame or permit.frame is not self.review_frame):
            raise retrying.FrameChanged("补点所用的原操作或临按结果已变，撤销本次请求")
        if review is not None:
            if (proof.phase not in ("coffee_claim","coffee_start") or not permit.paid
                    or not checked<=review.observed<=review.checked<review.until or time.monotonic()>=review.until
                    or review.frame is proof.frame or review.frame is permit.frame or review.frame.flags.writeable
                    or review.until>(state.get("_coffee_payment_deadline") or 0)):
                raise retrying.FrameChanged("登记后本次独立复核凭据已失效，未发送")
        if isinstance(proof,evidence.CombatProof):
            if (code!=proof.code or permit.click is not None or permit.target is not None
                    or permit.frame is not proof.frame or proof.frame.flags.writeable or proof is not self.proof
                    or not proof.bound(ctx,time.monotonic())):
                raise evidence.CombatChanged("实战原帧、按键或时限已失效，未发出")
        elif proof.phase in evidence.COMBAT and (proof.kind=="实战" or state.get("_combat") is not None):
            raise evidence.CombatChanged("本次操作没有原战斗凭据，未按下")
        shift=state.get("_shift_start")
        if (shift and shift[0] is game and shift[1]==permit.epoch and ctx is permit.ctx
                and ctx.focus_pending.is_set() and not self.stop.is_set()
                and not self.held.keys and ctx.delivered==permit.delivered):
            # 看护已作废原代次，松键线程可能尚在等待本锁。撤销托管登记后才判断本笔是否允许重定位。
            raise input_release.PressRevoked("最后核窗时原窗口已移动，未发送")
        if (ctx is not permit.ctx or state.get("task_id")!=permit.task or ctx.game is not game or self.closed
                or self.done.is_set() or not self.armed.is_set() or ctx.focus_pending.is_set()
                or permit.epoch!=ctx.focus_epoch or ctx.frame_epoch!=permit.epoch
                or code!=permit.code or proof is not self.proof or ctx.phase!=proof.phase
                or ctx._frame is not proof.frame or self.review_frame is not (review.frame if review else permit.frame)
                or ctx.delivered!=permit.delivered or self.target!=permit.target
                or time.monotonic()>=ctx.end or not self.relay.alive()):
            raise retrying.FrameChanged("提交前原任务、代次、凭据或窗口已经变化，未按下")
        foreground=(desktop.gui.GetForegroundWindow()==game.hwnd and not desktop.gui.IsIconic(game.hwnd)
                    and desktop.gui.IsWindowVisible(game.hwnd))
        actual=desktop.Game.inspect(game.hwnd) if foreground else None
        if not foreground or actual!=game or self.busy(code):
            if permit.paid or proof.phase in ("monthly_claim","monthly_close"):
                raise retrying.FrameChanged("已预留原票，最后核窗未通过，未按下")
            if (foreground and actual.pid==game.pid and actual.size==game.size and actual.origin!=game.origin
                    and not self.held.keys):
                # 不在这里恢复焦点或读屏。只撤回原意图，锁外核实同窗后再判断能否重定位。
                if permit.click and (retry is not None or clicks.daily_relocation(ctx) or
                        proof.phase in ("practice_unpaid","coffee_travel","vine_travel")
                        and clicks.unsent(ctx,permit.click)):
                    raise evidence.NavChanged("最后核窗时原点移动，未发出本次点击")
                if _table_context(ctx) and not self._result_pending():
                    raise evidence.NavChanged("原牌桌窗口已移动，未发出本次动作")
            raise desktop.InputPending()
        if code in input_release.MOUSE:
            cursor=desktop.win32api.GetCursorPos()
            if desktop.gui.WindowFromPoint(cursor)!=game.hwnd:
                raise retrying.FrameChanged("发送前指针已离开原窗，未按下")
            if proof.kind=="核实原店":
                # 即使指针恰好回到原中心，也要核同一张订单、临按内区及本次握手时的实际指针。
                if (code!=desktop.wc.VK_LBUTTON or permit.paid or not permit.click or marker is None
                        or marker is not state.get("_vine_store") or proof.target!=permit.click.point
                        or permit.target!=game.point(*proof.target)
                        or not _store_cursor(ctx,proof,permit.frame,cursor)):
                    raise retrying.FrameChanged("发送前原店凭据或同格内区已改变，未按下")
                if marker[2].cursor!=cursor:
                    raise evidence.NavChanged("本格内指针仍在移动，未按下，重新核实原货位")
            elif permit.nav_landing is not None:
                # 锁外已用两帧实测交集核过这个物理像素。锁内不识图，指针继续移动也不追点。
                if (code!=desktop.wc.VK_LBUTTON or permit.paid or permit.hotel or not isinstance(marker,(_PanelReview,_RoomReview))
                        or not marker.bound(ctx,proof,permit.frame,permit.click) or self.held.keys
                        or self.release_error is not None or self.held.channel_failed):
                    raise retrying.FrameChanged("导航原单、账号或输入状态已变，未发送左键")
                if cursor!=permit.nav_landing[0]:
                    raise evidence.NavChanged("导航指针仍在移动，撤回未发送的左键")
            elif permit.target is not None and cursor!=permit.target:
                raise retrying.FrameChanged("发送前指针已偏离核实目标，未按下")
        if code==desktop.wc.VK_LBUTTON and permit.target is not None and permit.click is None:
            raise retrying.FrameChanged("本次定点左键没有发送记录，未按下")
        if permit.click is not None and (permit.click.attempted or self.pending_click() is not permit.click):
            raise retrying.FrameChanged("点击意图已经变化，未按下")
        if (proof.phase in ("pass_notice_close","estate_claim","estate_assist","estate_dispatch","assist_close")
                or proof.phase in clicks.ESTATE_CHOICES):
            if code!=desktop.wc.VK_LBUTTON or not proof.bound(ctx) or permit.click is not proof.click:
                raise retrying.FrameChanged("原行录或地产操作与同号原票不符，未发送")
        if proof.phase in CLICK_MARKS and (marker is None or marker is not state.get(CLICK_MARKS[proof.phase])):
            raise retrying.FrameChanged("实际目标或本步标记已撤销，未按下")
        if proof.kind=="行令免费领取":
            claim=state.get("_pass_claim")
            if (not marker or marker is not state.get("_pass_review") or not claim
                    or marker[0] is not proof or marker[1] is not claim or marker[2] is not permit.click
                    or marker[3] is not game or marker[4] is not permit.frame or not ctx.claim_attempted
                    or ctx.ledger is not permit.ledger or not claim[6].same_run(ctx)
                    or not any(item is claim[4] for item in permit.ledger.pending())):
                raise evidence.NavChanged("免费领取记录、账号或未发送的原票有变，未按下")
        if proof.phase in ("dismiss","mail_claim","stage_claim","monthly_claim","monthly_close"):
            pending=permit.ledger.pending() if permit.ledger is not None else ()
            if (not ctx.claim_attempted or not permit.click or (permit.click.retries and retry is None)
                    or proof.phase!="dismiss" and not permit.click.restricted
                    or not marker or permit.frame is None or permit.frame is proof.frame or len(pending)!=1
                    or ctx.ledger is not permit.ledger or state.get("energy_session") is not permit.session
                    or state.get("_payment") is not None or state.get("cost_token") is not None):
                raise retrying.FrameChanged("原日常动作、账号或待核票已经变化，未发送")
            if proof.phase=="dismiss":
                issued=marker.gift_source
                close=getattr(marker,"gift_close",None)
                # 补关只允许接在本票第一下关闭之后，不能跳过未确认的领取。
                if (not marker.same_run(ctx) or pending[0] is not marker.ticket
                        or not issued or not issued.attempted or not issued.sent_at or issued.uncertain
                        or (close is not None if retry is None else
                            close is not retry.prior or close.before!=issued.before+1)
                        or issued.before+1+int(retry is not None)!=ctx.delivered
                        or issued.task!=ctx.task_id or not issued.restricted
                        or not ctx.same_window_after_shift(issued.game,issued.epoch) or permit.click.point!=proof.target):
                    raise retrying.FrameChanged("发奖回执或本次关闭请求已变化，未发送")
            elif proof.phase in ("monthly_claim","monthly_close"):
                closing=proof.phase=="monthly_close"
                if (marker.ticket is not pending[0] or marker.ticket.name!="monthly" or marker.closed!=closing
                        or marker.game is not game or marker.epoch!=ctx.focus_epoch or not state.get("auto_monthly")
                        or not getattr(ctx.stop,"monthly_attempted",False) or permit.click.point!=proof.target
                        or (marker.close if closing else marker.claim)!=proof.target):
                    raise retrying.FrameChanged("月卡原登记或本次请求已变，保留凭据，未发送")
            elif pending[0].name!=("mail" if proof.phase=="mail_claim" else "stages"):
                raise retrying.FrameChanged("邮件或阶段奖励的原票不符，未发送")
        if proof.phase=="practice_unpaid":
            if (ctx.paid or ctx.task_id not in ("hero","books","gear","sequence") or not permit.click
                    or proof.kind!="无奖励挑战" or permit.click is not proof.click
                    or not proof.request.current(ctx,permit.click) or permit.target!=game.point(*proof.target)
                    or not permit.click.restricted or (permit.click.retries and retry is None) or not proof.control
                    or permit.click.point!=(proof.control.x,proof.control.y) or permit.frame is None
                    or permit.frame is proof.frame or state.get("_payment") is not None
                    or state.get("cost_token") is not None or getattr(ctx.run_record,"pending",None)
                    or permit.ledger is not state.get("ledger") or permit.ledger and permit.ledger.pending()):
                raise retrying.FrameChanged("无奖励挑战的原任务或未发状态已变化，未确认")
        if proof.kind=="手牌选择":
            original=state.get("_vine_hand_proof")
            if (not original or original is not marker or original[0] is not state.get("_hand_step")
                    or original[2]!=(game,ctx.task_id,ctx.phase,ctx.focus_epoch,ctx.delivered,
                                     state.get("_menu_owner"),state.get("cycle_owner"))
                    or not permit.click or permit.click.point!=proof.target or not permit.click.restricted
                    or (permit.click.retries and retry is None) or permit.frame is None or permit.frame is proof.frame):
                raise evidence.NavChanged("本次待选手牌或临按证据已撤销，未发出")
        if isinstance(marker,_RoomReview):
            marker=marker.binding
        if proof.kind=="竞秘包厢" and (not marker or marker is not state.get("_vine_room_target")
                or marker[1] is not proof.control or not permit.click
                or permit.click.point!=(proof.control.x,proof.control.y)):
            raise retrying.FrameChanged("原包厢、目标行或开局意图已撤销，未按下")
        if proof.phase=="party_back":
            if (proof.kind!="搭档返回" or not marker or marker is not state.get("_party_expected")
                    or proof.frame is not state.get("_party_read") or code!=desktop.KEYS["esc"]
                    or permit.target is not None or permit.click is not None
                    or permit.frame is None or permit.frame is proof.frame or marker[0].moved(ctx)):
                raise retrying.FrameChanged("搭档原队、画面或返回意图已变化，未按 Esc")
            # ReadScope.check 只比较内存中的任务、账号、窗口和送达序号。
            marker[0].check(ctx,proof.frame)
        if proof.kind=="红藤查阅":
            seen=state.get("_vine_panel_review")
            if (not marker or marker is not state.get("_vine_panel_target")
                    or marker.source is not proof.frame or marker.button is not proof.control
                    or not permit.click or permit.click.point!=proof.target or not seen or seen[0] is not marker
                    or permit.frame is None or permit.frame is proof.frame or seen[1] is not permit.frame):
                raise retrying.FrameChanged("牌型查阅的原画面或动作已变化")
        if proof.kind in ("确认本手","红藤回合导航","红藤倍速"):
            key={"确认本手":"_vine_submit","红藤回合导航":"_vine_turn_target","红藤倍速":"_vine_speed_target"}[proof.kind]
            if (not marker or marker is not state.get(key) or code!=desktop.wc.VK_LBUTTON
                    or not permit.click or permit.frame is None or permit.frame is proof.frame
                    or permit.target!=game.point(*permit.click.point)):
                raise evidence.NavChanged("原牌局意图或本次临按证据已失效，未发送")
        if proof.phase=="vine_exit" and marker is not state.get("_vine_settled_exit"):
            raise retrying.FrameChanged("原领奖回执已变化，未发送退出")
        if proof.phase=="vine_chapter" or proof.kind=="红藤大厅挑战":
            if (not marker or marker is not state.get("vine_lobby_order") or marker[2] is not proof.control
                    or not permit.click or permit.click.point!=(proof.control.x,proof.control.y)
                    or permit.frame is None or permit.frame is proof.frame):
                raise evidence.NavChanged("红藤大厅原角色或挑战目标已撤销，未发送")
        if proof.phase=="case_party" and (not marker or marker is not self.case_start or not marker.matches(ctx,permit.click)):
            raise retrying.FrameChanged("周本原队伍或授权已撤销，未开战")
        if proof.kind=="峰值结算调整":
            current=self._peak_binding(ctx)
            if not current or not marker or any(a is not b for a,b in zip(current,marker)):
                raise retrying.FrameChanged("峰值调整步骤已经失效，未发送")
        if permit.hotel and not proof.bound(ctx):
            raise retrying.FrameChanged("旅馆本步记录已变化，未发送")
        if permit.paid:
            ticket=permit.payment
            if (not ticket or ticket is not state.get("_payment") or not ctx.paid
                    or state.get("_sent") is not False or state.get("_reward_quote") is not None
                    or ctx.ledger is not permit.ledger or ctx.energy_session is not permit.session
                    or not ticket.owner or ticket.owner!=ctx.ledger.owner or ticket.owner!=ctx.energy_session.key
                    or not any(t is ticket for t in ctx.ledger.pending()) or not permit.click
                    or permit.click.point!=proof.target or permit.click.retries or permit.click.requested):
                raise retrying.FrameChanged("本次已登记的原票、账号或落点有变，未按下")
            if proof.phase=="case_claim" and (state.get("_case_claim_point")!=proof.target
                    or time.monotonic()>=(state.get("_case_claim_deadline") or 0)):
                raise retrying.FrameChanged("本笔周本领取已过期，保留原票，未按下")
            if proof.phase in ("coffee_start","coffee_claim"):
                if not self._coffee_reserved(ctx,proof,marker) or marker[-2] is not permit.frame:
                    raise retrying.FrameChanged("本局报价、实际余额或本次动作已经变化，未按下")
        now=self._live_at_emit(ctx,permit.day_check)
        if (now>=ctx.end or review is not None and now>=review.until or not self.armed.is_set()
                or ctx.focus_pending.is_set() or ctx.focus_epoch!=permit.epoch or proof is not self.proof):
            raise retrying.FrameChanged("最后核验时操作已过期或撤销，未发送")
        if proof.phase=="case_party" and now>=marker.deadline:
            raise retrying.FrameChanged("已到原备战截止，未开战")
        if proof.phase=="practice_unpaid" and retry is None and not clicks.unsent(ctx,permit.click):
            raise retrying.FrameChanged("无奖励挑战缺少本笔未发证明，未确认")
        if (proof.phase in ("vine_chapter","vine_intro") and state.get("_vine_deadline") is not None
                and now>=ctx._vine_deadline):
            raise evidence.NavChanged("已到本次选关截止，未进入牌局")
        if isinstance(proof,evidence.CombatProof) and not proof.bound(ctx,now):
            raise evidence.CombatChanged("当前战斗或本次指令已变化，重新选招")
        if permit.tool is not None:
            flag,owner,action=permit.tool
            if proof.phase=="combat_tool":
                if (owner is not state.get("_tool_fight") or owner.flag is not flag or not flag.is_set()
                        or not owner.active or owner.pending!=action or owner.accepted is not proof.frame
                        or permit.frame is not proof.frame or proof.frame.flags.writeable):
                    raise evidence.CombatChanged("独立战斗工具已关闭或动作变化，未按下")
            elif (proof.phase!="story_skip" or not flag or flag is not getattr(ctx.stop,"_maid49_story",None)
                  or not flag.is_set()):
                raise evidence.NavChanged("剧情跳过已关闭，撤销排队点击")
        if proof.kind=="轮切设置返回":
            if (code!=desktop.KEYS["esc"] or marker is not state.get("_precision_exit")
                    or permit.click is not None or permit.target is not None or permit.frame is None
                    or permit.frame is proof.frame or not proof.bound(ctx)):
                raise evidence.NavChanged("本次配队返回资格或送达次序已变化，未按 Esc")
            # 已交系统或结果不明时不得再使用本帧。后续返回由导航在原时限内另行取证。
            ctx._precision_exit=None
        if permit.hotel:
            # 系统调用自身异常也必须按可能送达处理，不能让旅馆重放。
            ctx.hotel_sent=True
        if permit.paid:
            # False 仅代表确定未发，None 表示已交系统、结果未知。真实成功回报在 _accepted。
            ctx._sent=None
        # 识别、托管应答和最后核窗都占用入场预算。到时只撤销本笔，不能重新计算截止。
        if proof.phase=="practice_unpaid" and not time.monotonic()<proof.request.until:
            raise evidence.NavChanged("无奖励挑战已到本次入场截止，未按确认")
        # 这是 Ownership._down 进入系统按下前最后一个回调。预登记、托管握手和上述拒绝都不算尝试。
        if permit.click is not None:
            permit.click.attempted=True

    @staticmethod
    def _accepted(code,permit):
        """系统成功接收本次按下后才记发送。页面是否生效仍由业务回读。"""
        if isinstance(permit,_Caption):
            return
        if permit.nav_landing is not None:
            # 不改请求中心和避让依据。只在系统已接收后把真实客户区落点交给原日志入口。
            permit.click.nav_landing=permit.nav_landing[1:]
        if permit.paid:
            ctx=permit.ctx
            ctx._sent=True
            if permit.proof.phase in ("reward_claim","case_claim"):
                ctx._reward_delivery=(permit.payment,permit.game,permit.epoch)

    def declined_input(self,code,error,*,releasing):
        """只接收托管锁已退出的异常。已按下后松开失败属于送达不明，不能再用按下前的图证明结果。"""
        if self._caption is not None:
            # 恢复申请由前台恢复入口统一交公共处理，不污染上一笔游戏点击的送达记录。
            return
        scene=self.review_frame if self.review_frame is not None else vars(self.ctx).get("_frame")
        choice=vars(self.ctx).get("_coffee_choice")
        advance=code==desktop.KEYS["space"] and choice and choice[3] is None
        action=self.pending_click(releasing=releasing) if advance or code==desktop.wc.VK_LBUTTON and self.target is not None else None
        unknown=bool(action and action.attempted and not action.sent_at)
        self.note_block("blocked",desktop._NO_CAPTURE if releasing else scene,error,
                        click=action is not None,releasing=releasing,
                        **({"delivery_unknown":True} if unknown else {}))

    def _authorize(self,code,*,deadline):
        """松键锁外核对本帧目标、原按键和资格，在交给系统前完成必要的持久化及回读。"""
        self.verify()
        self.check_epoch()
        if self.busy(code):
            self.interrupted()
        cursor=nav_landing=checked=None
        if code in input_release.MOUSE:
            cursor=desktop.win32api.GetCursorPos()
            if desktop.gui.WindowFromPoint(cursor)!=self.ctx.game.hwnd:
                self.pointer_away()
            # 与最后短锁使用同一实鼠条件。移动途中的容差不能让已偏离的指针先登记耗费或领取。
            target=self.target
            if (target is not None and target!=cursor
                    and not _store_cursor(self.ctx,self.proof,self.review_frame,cursor)):
                proof=self.proof
                local=code==desktop.wc.VK_LBUTTON and proof is not None and proof.kind in ("局部导航","竞秘包厢")
                checked=self.confirmed
                if local and checked and len(checked)==3 and checked[0] is proof and isinstance(checked[2],(_PanelReview,_RoomReview)):
                    nav_landing=checked[2].landing(self.ctx,proof,self.review_frame,self.pending_click(),cursor,target)
                if nav_landing is None:
                    self.interrupted(nav_offset=(cursor[0]-target[0],cursor[1]-target[1]))
        # 在松键进程已应答、目标仍在前台之后消耗一次凭据。重复提交和握手期间换帧都立即锁停。
        submitted=self.confirmed
        self.confirmed=None
        proof=self.proof
        if (not submitted or nav_landing is not None and submitted is not checked
                or proof is None or submitted[0] is not proof or proof.frame is not self.ctx._frame
                or proof.phase!=self.ctx.phase):
            self.check_epoch()
            self.fail("unknown")
        from modules.control import screen_guard
        try:
            # 只看真实的跨帧、看护恢复和目标变化，托管应答耗时不影响已核准的动作。
            screen_guard._fresh(self.ctx,proof.kind)
        except (screen_guard.CombatChanged,screen_guard.SeekChanged,screen_guard.OrderChanged):
            self.discard()
            raise
        except RuntimeError as exc:
            if self.ctx.phase in screen_guard.LOCAL_TARGETS and isinstance(exc,screen_guard.FrameUnclear):
                raise
            self._decline_frame(self.ctx,exc)
        # 城市动态画面只允许原定菜单键，已登录入口仅允许左键。其他键不能借用这些场景的凭据。
        hotel=proof.phase.startswith("hotel_")
        if hotel:
            self._hotel_press(proof,submitted,code,cursor)
        if (proof.kind=="实战" and code in input_release.MOUSE and
                (hotel or isinstance(proof,evidence.CombatProof)) and desktop.gui.GetCursorInfo()[0]&1):
            # 菜单放开鼠标时撤回旧普攻。分身可能显示指针，仍可凭原窗真实锁区识别，不另截图。
            from modules.hotel.hotel_pointer import child_clip
            if not child_clip(self.ctx):
                raise screen_guard.CombatChanged("战斗指针已解锁，原鼠标动作未发")
        # 移动模式与背包是旅馆专用键。只按所属玩法划分，不能接在鼠标实战分支的 else 上。
        if not hotel and code in (desktop.KEYS["hotel_walk"],desktop.KEYS["hotel_bag"]):
            self.fail("unknown")
        if proof.phase=="combat_tool":
            # 松键托管握手后，再核对最后一刻的独立开关和本次动作对应的唯一按键。
            from modules.combat import combat_tool
            combat_tool.verify(self.ctx,proof.frame,code)
        if proof.phase=="story_skip":
            # 最后一次在松键托管应答后检查开关，关闭后不能发出排队的点击。
            from modules.management.tools import story_skip
            if (code!=desktop.wc.VK_LBUTTON or not story_skip.allowed_point(self.ctx,proof.target)
                    or self.target!=self.ctx.game.point(*proof.target) or not story_skip.clickable()
                    or not story_skip.enabled(self.ctx)):
                self.discard()
                raise screen_guard.NavChanged("剧情跳过已撤销")
        menu_key=desktop.KEYS["esc"]
        if proof.phase=="menu_return" and proof.target is not None:
            if (proof.kind!="逐层返回" or not self.ctx._menu_escape or self.ctx._menu_escape[4]!="旅馆详情"
                    or self.target!=cursor or self.target!=self.ctx.game.point(*proof.target)
                    or not self.pending_click() or self.pending_click().point!=proof.target
                    or self.review_frame is None or self.review_frame is proof.frame):
                self.fail("unknown")
            menu_key=desktop.wc.VK_LBUTTON
        only={"menu":desktop.KEYS["esc"],"menu_return":menu_key,"account_switch":desktop.wc.VK_LBUTTON,
              "lesson_card":desktop.wc.VK_LBUTTON,
              "coffee_recover":desktop.KEYS["esc"] if proof.kind=="营业暂歇" else desktop.wc.VK_LBUTTON,
              "coffee_end":desktop.KEYS["esc"] if proof.kind=="咖啡暂停" else desktop.wc.VK_LBUTTON,
              "coffee_report":desktop.wc.VK_LBUTTON,"coffee_failure":desktop.wc.VK_LBUTTON,
              "coffee_shop_exit":desktop.wc.VK_LBUTTON,"pause_return":desktop.wc.VK_LBUTTON,
              "pause_resume":desktop.wc.VK_LBUTTON,
              "pass_chronicle":desktop.wc.VK_LBUTTON,"pass_book":desktop.wc.VK_LBUTTON,
              "pass_experience":desktop.wc.VK_LBUTTON,"pass_items":desktop.wc.VK_LBUTTON,
              "pass_back":desktop.KEYS["esc"],"pass_notice_close":desktop.wc.VK_LBUTTON,
              "todo":desktop.KEYS["f2"],"enter":desktop.wc.VK_LBUTTON,
              "case_party":desktop.wc.VK_LBUTTON,"case_party_back":desktop.KEYS["esc"],
              # 水平转镜不发按键。只有单独证明的近景后退能按 S，光环前进仍然只允许 W。
              "case_seek":desktop.KEYS["backward"] if proof.kind=="周本退步" else desktop.KEYS["forward"],
              "case_open":desktop.KEYS["interact"],"case_exit":desktop.wc.VK_LBUTTON,
              "reward_select":desktop.wc.VK_LBUTTON,"book_again":desktop.wc.VK_LBUTTON,
              "monthly_claim":desktop.wc.VK_LBUTTON,"monthly_close":desktop.wc.VK_LBUTTON,
              # 沙漏落点和开启提示使用不同的动作凭据，不允许借前进许可发出交互或鼠标点击。
              "hero_walk":desktop.KEYS["forward"],"hero_open":desktop.KEYS["interact"],
              # 柜台和牌桌的落点仅允许短按前进，交互栏仅允许 F，不能互换或改用鼠标。
              "coffee_walk":desktop.KEYS["forward"],"coffee_open":desktop.KEYS["interact"],
              "vine_walk":desktop.KEYS["forward"],"vine_open":desktop.KEYS["interact"],
              "gate_key":desktop.KEYS["interact"],"gear_back":desktop.KEYS["esc"],"material_back":desktop.KEYS["esc"],
              "pause_practice":desktop.KEYS["esc"],"case_practice_leave":desktop.KEYS["esc"],
              # 键鼠列表的滚轮走单独的受限路径，禁止借用它按下任意鼠标键或键盘键。
              "bindings":desktop.wc.VK_LBUTTON,"bindings_back":desktop.KEYS["esc"],"bindings_scroll":-1,
              "lower":-1,"upper":-1,"coffee_info_read":-1,"coffee_info_back":desktop.KEYS["esc"],
              "coffee_back":desktop.KEYS["esc"],"party_back":desktop.KEYS["esc"],
              "training":desktop.wc.VK_LBUTTON,"agenda":desktop.wc.VK_LBUTTON,
              "practice_unpaid":desktop.wc.VK_LBUTTON,"vine_tutorial":desktop.wc.VK_LBUTTON,
              "travel_info":desktop.wc.VK_LBUTTON,"travel_cancel":desktop.wc.VK_LBUTTON,
              "agenda_back":desktop.KEYS["esc"]}.get(proof.phase)
        stamp=CLICK_MARKS.get(proof.phase)
        if proof.kind=="红藤查阅":
            stamp="_vine_panel_target"
            if (proof.phase!="vine_hand" or not proof.control or code!=desktop.wc.VK_LBUTTON
                    or self.target!=cursor or self.target!=self.ctx.game.point(*proof.target)
                    or not self.pending_click() or self.pending_click().point!=proof.target
                    or self.review_frame is None or self.review_frame is proof.frame):
                self.fail("unknown")
        elif proof.kind=="红藤倍速":
            stamp="_vine_speed_target"
            if (proof.phase!="vine_hand" or not proof.control or proof.control.text!="倍速"
                    or self.target!=cursor or self.target!=self.ctx.game.point(*proof.target)
                    or not self.pending_click() or self.pending_click().point!=proof.target
                    or self.review_frame is None or self.review_frame is proof.frame):
                self.fail("unknown")
        elif proof.kind=="手牌选择":
            stamp="_vine_hand_proof"
        elif proof.kind=="确认本手":
            stamp="_vine_submit"
        elif proof.kind=="红藤回合导航":
            stamp="_vine_turn_target"
        elif proof.kind=="核实原店":
            stamp="_vine_store"
        elif proof.kind=="竞秘包厢":
            stamp="_vine_room_target"
        if stamp is not None:
            bound=submitted[2] if len(submitted)==3 else None
            if stamp=="_vine_room_target" and isinstance(bound,_RoomReview):
                bound=bound.binding
            if code!=desktop.wc.VK_LBUTTON or bound is None or bound is not vars(self.ctx).get(stamp):
                self.fail("unknown")
        if stamp=="_vine_store":
            # 只保留原单本次托管握手内的指针读数，不能借用上一格或更早帧的落点。
            submitted[2][2].cursor=cursor
        if proof.phase in ("material_list","gear_catalog"):
            # 滚轮走独立路径，不调用 _down。只接受有原卡标记、具备同一点击请求的左键。
            request=self.pending_click()
            key="_material_target" if proof.phase=="material_list" else "_gear_card"
            if (code!=desktop.wc.VK_LBUTTON or not request or not vars(self.ctx).get(key)
                    or self.target!=self.ctx.game.point(*request.point)):
                self.fail("unknown")
        if proof.phase=="vine_exit" and (submitted[2] is not vars(self.ctx).get("_vine_settled_exit")
                or (self.ctx.claim_attempted or self.ctx.paid) and submitted[2] is None):
            self.fail("unknown")
        if isinstance(proof,screen_guard._CrownProof):
            action=self.pending_click()
            if (not action or action.attempted or action.retries or action.requested or action.point!=proof.target
                    or self.held.active or code!=desktop.wc.VK_LBUTTON or proof.sent!=self.ctx.delivered or proof.game is not self.ctx.game
                    or proof.epoch!=self.ctx.focus_epoch or self.target!=cursor or self.target!=self.ctx.game.point(*proof.target)):
                self.fail("unknown")
        if proof.phase in screen_guard._DAILY_ACTIONS:
            if (not isinstance(proof,screen_guard._DailyProof) or code!=desktop.wc.VK_LBUTTON
                    or self.target!=cursor or self.target!=self.ctx.game.point(*proof.target)
                    or not proof.bound(self.ctx)
                    or proof.phase!="assist_close" and (self.review_frame is None or self.review_frame is proof.frame)):
                raise retrying.FrameChanged("行录或地产的原票、窗口或落点已变化，未点击")
        if isinstance(proof,screen_guard._PrecisionExit):
            if (code!=desktop.KEYS["esc"] or len(submitted)!=3 or submitted[2] is not proof.binding
                    or self.target is not None or self.review_frame is None or self.review_frame is proof.frame
                    or not proof.bound(self.ctx)):
                raise screen_guard.NavChanged("配队设置仅允许本次已核实的返回键，未发送")
        elif proof.kind=="轮切设置" or vars(self.ctx).get("_menu_mark") is not None:
            field="_precision_target" if proof.kind=="轮切设置" else "_menu_mark"
            binding=vars(self.ctx).get(field)
            if (not binding or len(submitted)!=3 or submitted[2] is not binding
                    or binding[0] is not proof.frame or code!=desktop.wc.VK_LBUTTON):
                self.fail("unknown")
        if proof.kind=="局部导航":
            # 原导航请求始终绑定最初的实测点，指针在本控件内的偏移不改变这份请求。
            nav=vars(self.ctx).get("_local_nav")
            marker=submitted[2] if len(submitted)==3 else None
            binding=marker.binding if isinstance(marker,_PanelReview) else marker
            if (not nav or binding is not nav or nav[0] is not proof.frame
                    or nav[1]!=proof.phase or nav[2]!=proof.target
                    or (proof.target is None and (proof.phase!="back" or code!=desktop.KEYS["esc"]))
                    or (proof.target is not None and (code!=desktop.wc.VK_LBUTTON
                        or self.target!=self.ctx.game.point(*proof.target)))):
                self.fail("unknown")
        if proof.kind=="峰值结算调整" or vars(self.ctx).get("_peak_adjust") is not None:
            # 成绩继续和减号都只接受本次原标记、原控件和已核实的精确左键。不能套用通用补点。
            if (proof.kind!="峰值结算调整" or code!=desktop.wc.VK_LBUTTON or not self._peak_bound(self.ctx)
                    or len(submitted)!=3 or submitted[2] is not self.peak_binding or not proof.control
                    or proof.control.text not in screen_guard.PEAK_STEPS or proof.target is None
                    or not position.near(*proof.target,*screen_guard.PEAK_STEPS[proof.control.text])
                    or proof.target!=submitted[2][3].point or self.target!=self.ctx.game.point(*proof.target)
                    or cursor!=self.target or self.review_frame is None or self.review_frame is proof.frame):
                self.fail("unknown")
        if proof.phase=="case_party":
            start=self.case_start
            if (start is None or len(submitted)!=3 or submitted[2] is not start
                    or not start.matches(self.ctx,self.pending_click()) or proof.kind!="周本备战"
                    or proof.target!=start.point or self.target!=self.ctx.game.point(*proof.target)
                    or code!=desktop.wc.VK_LBUTTON):
                self.fail("unknown")
        if proof.phase in ("coffee_walk","coffee_open","vine_walk","vine_open"):
            # 活动浮字只证明键盘动作。托管锁内只比对已核实的授权和窗口，不重读图、不派生鼠标落点。
            anchor=vars(self.ctx).get("_activity_anchor")
            if (not anchor or len(submitted)!=3 or submitted[2] is not anchor
                    or anchor[0]!=proof.phase or proof.kind!=proof.phase
                    or anchor[2]!=self.ctx.focus_epoch or self.ctx.game!=vars(self.ctx).get("_guard_game")
                    or self.target is not None or proof.target is not None or proof.control is not None):
                self.fail("unknown")
        if proof.phase=="coffee_failure":
            # 识别和菜单许可在锁外完成。这里只绑定退出左键与原凭据，禁止新旧两条路径互借。
            marker=vars(self.ctx).get("_stranded_failure")
            stranded=marker is not None
            if not stranded:
                marker=vars(self.ctx).get("_failed_coffee_ticket")
            if (marker is None or len(submitted)!=3 or submitted[2] is not marker or code!=desktop.wc.VK_LBUTTON
                    or proof.control is None or proof.control.text!="退出" or cursor!=self.target
                    or self.target!=self.ctx.game.point(proof.control.x,proof.control.y)
                    or vars(self.ctx).get("_payment") is not None or vars(self.ctx).get("coffee_ticket") is not None
                    or (not stranded and vars(self.ctx).get("_coffee_delivered") is not None)
                    or stranded and (len(marker)!=5 or marker[4] not in ("旧局营业失败","旧局营业已领"))
                    or proof.kind!=(marker[4]+"退出" if stranded else "营业失败退出")):
                self.fail("unknown")
        if proof.phase in ("vine_exit","vine_leave_offer","vine_skip"):
            # 结算只允许原按钮上的左键，不能以退出凭据发送 Esc、重开或领取。
            if (code!=desktop.wc.VK_LBUTTON or proof.control is None or self.target!=cursor
                    or self.target!=self.ctx.game.point(proof.control.x,proof.control.y)):
                self.fail("unknown")
        if proof.phase=="vine_chapter" or proof.kind=="红藤大厅挑战":
            # 托管左键之前，再把实际落点与本次角色命令绑定，不能拿导航凭据点其他按钮。
            order=vars(self.ctx).get("vine_lobby_order")
            if (not order or submitted[2] is not order or order[2] is not proof.control or code!=desktop.wc.VK_LBUTTON
                    or self.target!=self.ctx.game.point(order[2].x,order[2].y)):
                self.fail("unknown")
        if proof.kind=="红藤回合导航":
            # 只允许同一帧证明的左键点击，不能借“下一回合”去点旁边的商品或调用键盘操作。
            if (code!=desktop.wc.VK_LBUTTON or proof.control is None
                    or self.target!=self.ctx.game.point(proof.control.x,proof.control.y)):
                self.fail("unknown")
        if proof.kind in ("咖啡选料","咖啡下一步"):
            choice=vars(self.ctx).get("_coffee_choice")
            request=self.pending_click()
            advance=proof.kind=="咖啡下一步"
            if (not choice or len(submitted)!=3 or submitted[2] is not choice
                    or choice[0] is not proof.frame or choice[4]!=self.ctx.focus_epoch
                    or (choice[3] is None)!=advance or not request or request.point!=proof.target
                    or request.coffee_key!=(choice[1],choice[3]) or self.review_frame is None
                    or self.review_frame is proof.frame):
                raise screen_guard.OrderChanged("本杯订单或未发动作已撤销")
            if advance:
                if code!=desktop.KEYS["space"] or proof.target is not None or self.target is not None:
                    raise screen_guard.OrderChanged("翻页仅接受原工序的空格键")
            elif (code!=desktop.wc.VK_LBUTTON or proof.target is None
                  or self.target!=self.ctx.game.point(*proof.target) or cursor!=self.target):
                raise screen_guard.OrderChanged("当前材料实际按点已变化")
        if proof.kind in ("五杯后退出","每日营业确认","确认本手","核实原店") and code!=desktop.wc.VK_LBUTTON:
            self.fail("unknown")
        if proof.kind=="咖啡暂停" and code!=desktop.KEYS["esc"]:
            self.fail("unknown")
        if only is not None and code!=only:
            self.fail("unknown")
        if proof.kind=="进城连点":
            from modules.session.launcher import city_entry
            if (not city_entry.entry_active(self.ctx,sending=True) or not proof.target
                    or city_entry.entry_point(self.ctx)!=proof.target or self.target!=self.ctx.game.point(*proof.target)):
                raise screen_guard.TitleChanged("本次进城许可已到期，不再点击")
        if proof.kind=="材料沙漏前进" and code!=desktop.KEYS["forward"]:
            self.fail("unknown")
        if proof.phase=="seek":
            # 白色图标只授权四个方向。领取提示只授权 F，不允许借用当前阶段点击费用按钮。
            from modules.dungeon.repeat import beacon
            valid=(proof.kind=="奖励标记" and code in {desktop.KEYS[k] for k in beacon.DIRECTIONS}
                   or proof.kind=="奖励交互" and code==desktop.KEYS["interact"])
            if not valid:
                self.fail("unknown")
        # 确认计划只作用于当前国服游戏日。即使战斗跨过四点，实际收费之前仍有最后一道拦截。
        cycle_day=getattr(self.stop,"_maid49_day",None)
        if cycle_day is not None:
            from modules.management.resources import energy_clock
            if energy_clock.day(int(time.time()))!=cycle_day:
                self.fail("new_day")
        if proof.phase in screen_guard.PAID or proof.phase in ("monthly_claim","monthly_close"):
            # 不在持有其他键时核账、写盘或将悬停误当作领取。
            if self.held.active:
                raise retrying.FrameChanged("仍有其他持键，未登记本次按下")
            cursor=desktop.win32api.GetCursorPos()
            if cursor!=self.target or desktop.gui.WindowFromPoint(cursor)!=self.ctx.game.hwnd:
                self.interrupted()
        if proof.phase in ("monthly_claim","monthly_close"):
            # 真正发送前才登记月卡。回执关闭只能使用同一笔待核记录，不具备任何付款权限。
            from modules.daily_rewards import monthly
            if proof.target is None or self.target!=self.ctx.game.point(*proof.target):
                self.fail("unknown")
            monthly.commit(self.ctx,proof.target)
            self.verify()
            self.check_epoch()
            latest=desktop.win32api.GetCursorPos()
            if (self.target is None or desktop.gui.WindowFromPoint(latest)!=self.ctx.game.hwnd
                    or max(abs(a-b) for a,b in zip(self.target,latest))>4):
                self.fail("interference")
            screen_guard._fresh(self.ctx,proof.kind)
        # 目标坐标也用于菜单和教学，只有实际消费阶段才能读写一次性发送标记。
        # 消费必须同时持有识别出的价签目标和实际左键落点，不能用普通导航替代。
        if proof.phase in screen_guard.PAID:
            if (proof.target is None or code!=desktop.wc.VK_LBUTTON or self.target is None
                    or self.target!=self.ctx.game.point(*proof.target) or vars(self.ctx).get("_sent") is not False):
                self.fail("unknown")
            if proof.phase in ("coffee_start","coffee_claim"):
                # 只比对临按原对象和已核实的当前余额。握手中更换票、账号、实读数或动作都撤权。
                now=self._coffee_payment(self.ctx,proof)
                mark=submitted[2] if len(submitted)==3 else None
                if (not now or not mark or len(now)!=len(mark) or now[-1]!=mark[-1]
                        or any(a is not b for a,b in zip(now[:-1],mark[:-1]))):
                    self.fail("unknown")
                if mark[0].failed and self.unreserved_payment():
                    # 已经报过一次临按失败的请求不能在慢登记后再次通过 prepared_target。
                    # 在登记前撤销它，交原业务按共用预算重核同一张票，绝不清除点击失败标志。
                    raise screen_guard.NavChanged("本次营业旧请求已有拒绝记录，重新核实原票后再登记")
                if time.monotonic()>=deadline or cursor!=self.target:
                    raise retrying.FrameChanged("本次营业定位已超时或光标移出目标，未登记")
            if proof.phase=="coffee_claim":
                # 开局已登记待核对收据。结算只消耗该笔的领取机会，不签发新授权。
                from modules.coffee import coffee_targets
                if self.target!=self.ctx.game.point(*proof.target):
                    self.fail("unknown")
                coffee_targets.commit(self.ctx)
                self.verify(identity=False)
                self.check_epoch()
                latest=desktop.win32api.GetCursorPos()
                if desktop.gui.WindowFromPoint(latest)!=self.ctx.game.hwnd or max(abs(a-b) for a,b in zip(self.target,latest))>4:
                    self.fail("interference")
            if proof.phase in ("reward_claim","case_claim","refill_confirm","coffee_start","vine_balance"):
                # 松键托管、落点和费用页都已确认。同步写入发生在发送之前，磁盘错误绝不产生左键。
                from modules.management.resources import receipts
                receipts.commit_reward(self.ctx)
                self.verify()
                self.check_epoch()
                latest=desktop.win32api.GetCursorPos()
                if (self.target is None or desktop.gui.WindowFromPoint(latest)!=self.ctx.game.hwnd
                        or max(abs(a-b) for a,b in zip(self.target,latest))>4):
                    self.fail("interference")
                # 原票已经登记，后续不再走普通重试。最后短校验通过、系统已接受才写 _sent。
                screen_guard._fresh(self.ctx,proof.kind)
        # 通信和文件查询期间也可能出现停机或热键，最后再查一次同步信号。
        self.ctx.check()
        self.check_epoch()
        if self.busy(code):
            self.interrupted()
        # 仅本次成功登记、尚未交给系统的原点击可独立核图一次。原证据不续期，不允许再登记。
        review=None
        if proof.phase in ("coffee_start","coffee_claim") and time.monotonic()-submitted[1]>=REVIEW_AT:
            review=self._review_registered(proof,submitted,deadline)
        # 写凭据与看护握手也可能跨越凌晨四点。保留已经落盘的待核记录，不再许可这次按下。
        if cycle_day is not None and energy_clock.day(int(time.time()))!=cycle_day:
            self.fail("new_day")
        if proof.phase=="case_party" and not start.matches(self.ctx,self.pending_click()):
            self.fail("unknown")
        return hotel,review,nav_landing

    def close(self):
        """无论任务成功或抛错都收回发送资格，优先松键，再等待看护线程及释放子进程结束。"""
        if self.closed:
            return
        self.done.set()
        self.closed=True
        self.armed.clear()
        # 各项清理互不替代。线程等待即使失败也要关闭托管管道，让子进程接管尚未确认的键。
        errors=[]
        try:
            self._release()
            if self.thread is not None and self.thread.ident is not None:
                # 沿用本地看护采样上限，超时不得声称看护已退出。
                self.thread.join(PULSE_LIMIT)
                if self.thread.is_alive():
                    raise RuntimeError("输入看护未在时限内退出")
        except Exception as exc:
            errors.append(exc)
        finally:
            if self.relay is not None:
                try:
                    self.relay.close()
                except Exception as exc:
                    errors.append(exc)
        # 看护在退出期间仍可能登记首错。先完成松键和管道收尾，再由原线程交公共诊断。
        self._flush_lifts()
        if self.stop.is_set() and desktop.stop_event(self.ctx)=="entry_lost":
            try:
                self._report_link_fault()
            except Exception:
                run_trace.gap(self.ctx.run_record)
        try:
            self.flush_scene()
        except Exception as exc:
            errors.append(exc)
        if self.stop.is_set() and (desktop.stop_event(self.ctx) in ('watchdog','sleep') or self.monitor_detail is not None):
            try:
                detail,kind=self.monitor_detail or (None,'无')
                problem=('前台通知回调' if getattr(self.stop,'_maid49_focus_fault',False) else
                         '系统计时倒退' if self.clock.clock_back else
                         '开机与工作时钟偏移超限' if self.clock.problem=='sleep' else
                         '采样间隔超时' if self.clock.problem=='watchdog' else
                         detail if detail is not None else
                         '尚未就绪' if not self.ready.is_set() else '脉冲或输入通道不可用')
                delay=f'{self.watchdog_delay} 毫秒' if self.watchdog_delay not in (None,-1) else '无有效脉冲'
                summary=(f'看护中断详情 · {problem} · 最大采样间隔 {self.clock.peak_ms} 毫秒 · '
                         f'停发距输入监视更新 {delay} · 异常类型 {kind} · '
                         f'时钟配对最大跨度 {self.clock.max_span_ms} 毫秒 · 丢弃 {self.clock.rejected} 组')
                if self._idle_check_note:
                    summary+=' · '+self._idle_check_note
                run_trace.event(self.ctx,"输入保护",{"检查结果":summary})
                self.ctx.log(summary)
            except Exception as exc:
                errors.append(exc)
        # 两条线程的清理可能同时失败。保留各自异常供调用方串联，不让后一个覆盖前一个。
        if self.release_error is not None:
            errors.insert(0,self.release_error)
        if errors:
            raise ExceptionGroup("未确认看护退出或松键结果",errors)
