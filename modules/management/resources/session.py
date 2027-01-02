"""任务期间绑定本次账号和计划，核对消费凭据与精力变化。"""

from dataclasses import dataclass,replace
import re
import sqlite3
import time
from modules.management.daily_plan.daily_plan import COST, HOTEL_COST, Plan
from modules.management.energy.energy import MAX_ENERGY

from modules.recovery import incidents
from modules.management.resources.readings import TICK, CASE_COST, day, _amount, Reading, ReadBalanceAgain
from modules.session.account.profiles import AUTO, SINGLE, TRACKED, PROFILES, owner_mode, caption, verify_slot
from modules.management.resources.book import matches_leftover
from modules.session.account.identity import AccountUnreadable, _read_identifier, _single_owner, identify


class _BalanceChanged(RuntimeError):
    """先退出本次读数事务，再由原控制器核对是否仍能在原页补读。"""


class Session:
    """一项任务共用一次账号绑定。只向记录库写观测值，从不以历史记录决定游戏输入。"""

    def __init__(self,book,profile,*,plan=None,reserve=0,expected=None):
        """传入本轮独占的连接与记录方式，可附带用于估算剩余精力的冻结计划。"""
        if profile not in PROFILES or plan is not None and type(plan) is not Plan:
            raise ValueError("账号记录选项不正确")
        if (profile==SINGLE)!=(book.profile==SINGLE):
            raise ValueError("账号记录方式已变化，未使用其他档案")
        verify_slot(profile,expected)
        self.expected=expected
        self.book=book
        self.profile=profile
        self.key=None if profile in TRACKED else profile
        # 当前页可能暂时读不到账号。首个已核实的身份只作否决依据，不能拿来代替后续读号。
        self._first_key=self.key
        self.plan=plan
        self.reserve=plan.reserve if plan is not None else _amount(reserve)
        self.completed=0
        # 补旅馆周分另选的启示只累计实际扣点，不能占用普通分配或冲抵未完成行。
        self.hotel_extra=0
        # 仅本轮地图已核实不可直达的关名。独立于真实领取份数，不携带给次日的完整计划。
        self.skipped=()
        # 只绑定首次分配的实际行和数量。余项载入时原保留额已经包含上轮的跳过份额。
        self.allocated=()
        self.held=0
        self.last=None
        self._last_key=None
        self._pending_ticket=None
        # 周本一次任务只有一笔成功回执。界面通知出错或账本尚未解锁时也不允许重记。
        self._weekly_settled=False
        self.attempts=0
        # 同一轮的固定余项归属首次实测的游戏日。跨过刷新时刻只记录新的余额与回执。
        self.plan_day=None
        self.payment=False

    def _accept_owner(self,ctx,current):
        """核对本页识别结果和本轮首个身份，返回可用于本页记录的账号。空读不能解除原绑定。"""
        if current is None:
            return None
        if self._first_key not in (None,current) or self.expected not in (None,current):
            incidents.signal(ctx,"uid")
            raise RuntimeError("本轮账号已变化，未继续记录或执行")
        self._first_key=self.key=current
        return current

    def verify_account(self,ctx,*,startup=False):
        """单号核对原档案，自动号首读后沿用本轮原窗绑定。未知、手动别名及余项错号均停止。"""
        if self.profile not in TRACKED:
            incidents.signal(ctx,"uid")
            raise RuntimeError("手动账号不能用作消费凭据，请选择自动识别")
        ctx.check()
        # 明暗变化也可能发生在余额核对时。只重读编号，不重试业务操作或重复确认任何收费。
        current=identify(ctx,self.book,warmup=True,startup=startup)
        if owner_mode(current)!=self.profile:
            incidents.signal(ctx,"uid_blank" if current is None else "uid")
            if startup:
                raise AccountUnreadable("多次核对仍未读清账号编号")
            raise AccountUnreadable("本页账号编号暂未读清，未确认本次为同一账号")
        if (self.key not in (None,current) or self.expected not in (None,current)
                or self._first_key not in (None,current)):
            from modules.management.orchestration import feedback
            incidents.signal(ctx,"uid")
            feedback.detail(ctx,"ac_conflict")
            raise RuntimeError("当前账号与原计划不符")
        self._accept_owner(ctx,current)
        ctx.check()
        return current

    def same_after_reconnect(self,ctx):
        """回城后仍只允许原窗口和原记录方式，自动模式再核对原 UID。"""
        if self.profile not in TRACKED or not self.key or self.key!=self._first_key:
            incidents.signal(ctx,"uid")
            return False
        owner=identify(ctx,self.book,warmup=True)
        if owner!=self.key:
            incidents.signal(ctx,"uid_blank" if owner is None else "uid")
            return False
        return True

    def authorize(self,ctx,kinds,*,expected_account=None,startup=False):
        """进入消费流程前核实本轮账号归属。可选的计划账号只能额外否决，不得代替本次识别或余项检查。"""
        self.payment=True
        # 只有今日计划的首笔授权可以导航。后续核账和周本内部调用默认只复读，不移动页面。
        current=self.verify_account(ctx,startup=startup)
        if expected_account is not None and current!=expected_account:
            incidents.signal(ctx,"uid")
            raise RuntimeError("和计划中核对的账号不同，未开始本次消费")
        from modules.management.resources import receipts
        try:
            ctx.ledger.bind(current)
            ctx.ledger.require_clear(kinds)

        except (RuntimeError,ValueError,OSError,sqlite3.Error) as error:
            incidents.signal(ctx,"receipt",error=error)
            raise
        ctx.check()

    def bind(self,ctx,*,warmup=False,startup=False):
        """自动识别在进城和历练页各有一次机会。未识别时绝不沿用上个窗口或账号。"""
        if self.key is None and self.attempts<2:
            self.attempts+=1
            self._accept_owner(ctx,identify(ctx,self.book,warmup=warmup,startup=startup))
        return self.key

    def _free_owner(self,ctx):
        """写入免费记录前重新检查自动账号。手动槽位按用户选择记账，自动身份丢失后只展示临时结果。"""
        if self.profile not in TRACKED or self.key is None:
            return self.bind(ctx,warmup=True)
        # 首次进入选阶页常有淡入。只允许在同一小块补帧，看到两个不同身份仍立即退出。
        current=identify(ctx,self.book,warmup=True)
        if current==self.key:
            return current
        # 同步废弃内存中的旧身份，避免后续阶段把另一个账号的房产进度写到本轮开头的账号下。
        incidents.signal(ctx,"uid_blank" if current is None else "uid")
        self.key=None
        self.attempts=2
        if current is not None:
            raise RuntimeError("本轮账号已变化，未继续记录或执行")
        return None

    def _trial_owner(self,ctx,entry):
        """按试跑关名和档位核对原选阶帧，返回本号、同阶余额和实际读数帧。"""
        from modules.dungeon import tiers
        name,tier,frame,epoch=entry
        row=vars(ctx).get("_trial_row")
        key=self.key
        game,phase,sent=ctx.game,ctx.phase,ctx.delivered
        if (ctx.task_id!="sequence" or row is None or row.stage!=name or row.tier not in (0,tier)
                or ctx.phase not in ("material_enter","gear_enter","hero_enter","book_enter")
                or ctx.energy_session is not self or self.payment or self.expected is not None or self.plan is not None
                or self.profile not in TRACKED or not key or key!=self._first_key or vars(ctx).get("cycle_owner") not in (None,key)
                or ctx.paid or any(vars(ctx).get(k) for k in ("_payment","cost_token","_reward_opened","_replay_stage"))):
            incidents.signal(ctx,"wrong_view")
            raise RuntimeError("试跑选阶条件已变化，未继续记录或入场")
        tiers.check_trial_frame(ctx,frame,epoch)
        # 不补领月卡，不沿用本地历史。出现另一身份即拒绝，纯缺帧才在同一段检查里继续。
        if self.profile==SINGLE:
            current=_single_owner(ctx)
        else:
            from modules.session.account import corner_identity
            from modules.session.account.profiles import check_mode
            check_mode(self.profile,ctx.preferences)
            current=corner_identity.known(ctx)
            if not current:
                digits=_read_identifier(ctx,warmup=True,allow_monthly=False,trial=True)
                current=self.book.identity(digits) if digits else None
                if current==key:
                    corner_identity.bind(ctx,current)
        ctx.check()
        # 先否决跨帧冲突、未读到连续双帧和换号。即使同时发生切窗，也不能重开观察覆盖这次失败。
        if current!=key or self.key!=key:
            incidents.signal(ctx,"uid_blank" if current is None else "uid")
            self.key=None
            self.attempts=2
            raise RuntimeError("选阶页未能核实本轮原账号，未进本")
        tiers.check_trial_frame(ctx,frame,epoch)
        # trial_balance 已在公共只读轮次中重取同关同阶的新图。事务只绑定最终读数帧，仍沿用原前台代次。
        value=tiers.trial_balance(ctx,name,tier,frame,epoch)
        measured_frame=ctx._frame
        tiers.check_trial_frame(ctx,measured_frame,epoch)
        if (ctx.game is not game or ctx.phase!=phase or ctx.delivered!=sent
                or ctx.energy_session is not self or self.key!=key or ctx._trial_row is not row
                or ctx.paid or self.payment or vars(ctx).get("_payment") is not None
                or value is not None and measured_frame is None):
            incidents.signal(ctx,"wrong_view",frame=measured_frame)
            raise RuntimeError("试跑读数期间关卡、账号或操作已变化，未更新精力")
        return current,value,measured_frame

    def case_ready(self,ctx):
        """判断当前周本是否已绑定独立账本。核价前和结算时共用，不读取画面或修改余额。"""
        # expected 专供载入普通余项，周本归属由本轮原账号和当前复核共同约束。
        # 要在点击前排除混用计划，避免游戏已到账才发现当前会话不能登记这一笔。
        ledger=vars(ctx).get("ledger")
        return bool(vars(ctx).get("energy_session") is self and vars(ctx).get("task_id")=="case_run"
                    and vars(ctx).get("paid") is True and self.payment and self.profile in TRACKED
                    and self.plan is None and self.expected is None and not self._weekly_settled
                    and self.key and self.key==self._first_key and vars(ctx).get("cycle_owner") in (None,self.key)
                    and ledger is not None and ledger.owner==self.key)

    def _case_claim(self,ctx,ticket,value,pending,settled,units):
        """只核对本轮已发送的周本收据，返回其账号。成功凭据与待核账凭据都不能移用到普通任务。"""
        from modules.weekly import case_review
        from modules.management.resources import receipts
        state=vars(ctx)
        ledger=state.get("ledger")
        # 必须在原前台区间、同一游戏窗口内，且下单凭据仍被独立账本锁住。任何失败均保留原锁。
        if (not isinstance(ticket,receipts.Ticket) or ticket.name!="case_run"
                or ticket.cost!=CASE_COST or units!=1 or pending==settled
                or not self.case_ready(ctx) or pending and getattr(ctx,"phase",None)!="case_claim"
                or settled and not case_review.verified_return(ctx,ticket)
                or ticket.owner!=self.key or state.get("_sent") is not True or not receipts.same_delivery(ctx,ticket)
                or not any(t is ticket for t in ledger.pending())):
            incidents.signal(ctx,"receipt",pending=True)
            raise RuntimeError("周本收据、金额或本轮账号不符，未记录精力")
        # 只允许同一张票据从按下前余额结转一次。没有成功页不能写入 60 点消耗。
        if (pending and (value!=ticket.before or self._pending_ticket is not None)
                or settled and (type(value) is not int or value!=ctx._case_recheck.energy
                                or value-(ticket.before-CASE_COST) not in (0,1)
                                or state.get("_reward_success") is not ticket or self._pending_ticket is not ticket)):
            incidents.signal(ctx,"receipt",pending=True)
            raise RuntimeError("本次周本余额或成功回执不符，保留待核对记录")
        ctx.check()
        return self.key

    def _anchor(self,key,stamp,value,spent,ticket):
        """显示时钟只沿用本轮同号的实读起点，不从本机历史反推当前精力。"""
        # 普通历练按下时已预扣，周本仍记领前值。两种路径都从原按下时刻延续恢复计时。
        before=value+spent
        if (spent and ticket is not None and self._pending_ticket is ticket and self._last_key==key
                and self.last and self.last.pending and self.last.stamp<=stamp
                and self.last.value==(value if self.last.by_receipt else before)):
            return self.last.anchor or self.last.stamp
        # 本轮同号实读可延续显示零头。按回执扣减的展示值不作为下一次实读依据。
        if self._last_key==key and self.last and self.last.by_receipt is False and not self.last.pending:
            return self.last.carry(stamp,before)
        return None

    def freeze_daily_rows(self,ctx,plan,balance):
        """一次冻结本轮可安排的队列。预估的药量只用于选行，每一段仍须读真实可用体力。"""
        rows,_=plan.projection(balance,used=vars(ctx).get("stabilizers_used",0))
        if not rows and not self.allocated:
            return ()
        if (self.plan is not plan or ctx.energy_session is not self or ctx.task_id!="daily_plan"
                or not self.payment or not self.key or self.key!=ctx.ledger.owner or not rows
                or self._pending_ticket or self.completed or self.skipped or self.allocated and self.allocated!=rows):
            incidents.signal(ctx,"receipt",frame=ctx._frame)
            raise RuntimeError("本轮副本分配与原计划不符，未重新分配")
        self.allocated=rows
        return rows

    def _allocated_row(self):
        """按已核账的 30 点单位定位原行，跳过行不算实领。只返回首次分配的原对象。"""
        done=self.completed
        for row in self.allocated:
            if row.stage in self.skipped:
                continue
            if done<row.runs:
                return row,(row.runs-done)*COST
            done-=row.runs
        return None,0

    def permits_daily_reward(self,ctx,ticket):
        """普通本原票仅可扣普通行。住宿激励由旅馆本局原始回执单独核账。"""
        if (not self.plan or not self.allocated or not self.payment or self._pending_ticket
                or ticket.name!="repeat" or self.key!=ticket.owner or self.key!=ctx.ledger.owner
                or self.reserve!=self.plan.reserve+self.held or ticket.before-ticket.cost<self.reserve):
            return False
        row,available=self._allocated_row()
        return (row is not None and row.hotel is None and getattr(ctx,"party_stage",None)==row.stage
                and ticket.cost<=available)

    def _hotel_receipts(self,ctx,claims,minimum,now,*,weekly):
        """逐笔核对原局新增的准备、发出与确认，返回实扣合计和最后一次送达秒。"""
        from modules.hotel.hotel_actions import Journal
        from modules.hotel.hotel_incentive import TAKE
        from modules.hotel.hotel_routes import active_goal
        j=ctx.journal
        if (type(j) is not Journal or j.storage is None or j.storage.ctx is not ctx or j.active or j.broken
                or j.pending or j.pending_send or j.interposed or j.deferred() or j.seq!=len(j.history)
                or not j.entry or getattr(ctx,"hotel_claim_energy",False) is not True):
            raise RuntimeError("旅馆原局、所选启示或未结动作尚未核清，保留原单")
        # 周分允许沿用原档。指定书名时复用实际选择的本局绑定，不再重看选书页。
        goal=active_goal(j)
        if weekly and ctx.hotel_books==():
            if ctx.hotel_goal not in (None,goal):
                raise RuntimeError("补周分的原档与实际登记主题或难度不符")
        elif (goal!=ctx.hotel_goal or len(ctx.hotel_books)!=2
                or getattr(ctx,"hotel_order_scope",None)!=(j.begin,ctx.hotel_books)):
            raise RuntimeError("本局指定的两本启示尚未核实")
        # 退房后 issued() 不再给输入授权。登记时重置的实发索引仍指向原行，不倒扫整局或读取旧号。
        issued=[r for r in j._issued.get(TAKE,()) if r["n"]>j.loaded]
        if type(claims) is not tuple or not claims or len(claims)!=len(issued):
            raise RuntimeError("本局住宿激励的实收笔数未核清")
        last_n=max(j.loaded,j.begin)
        last_time=self.last.stamp
        total=0
        for source,claim in zip(issued,claims):
            if type(claim) is not tuple or len(claim)!=3 or any(type(v) is not int for v in claim):
                raise ValueError("旅馆实收缺少领前体力、消耗或确认行号")
            before,cost,seq=claim
            n=source["n"]
            if (n<=last_n or not n+1<seq<=j.seq or j.history[n-1] is not source
                    or cost not in (HOTEL_COST,2*HOTEL_COST) or not cost+minimum<=before<=MAX_ENERGY):
                raise RuntimeError("旅馆回执次序、费用或保留体力不符")
            sent,proof=j.history[n],j.history[seq-1]
            if (source["state"]!="准备" or source["result"]!=f"{before}|{cost}|{j.begin}"
                    or sent["n"]!=n+1 or sent["state"]!="发出" or proof["n"]!=seq or proof["state"]!="确认"
                    or not source["step"]==sent["step"]==proof["step"]==TAKE
                    or not last_time<=source["time"]<=sent["time"]<=proof["time"]<=now
                    or not re.fullmatch(rf"第[1-9]\d?房已见领取结果，报价 {cost}，领前 {before} · 实物已(?:核实|留图)",
                                        proof["result"])):
                raise RuntimeError("未找到同局同档的住宿激励实收记录，禁止补领")
            last_n,last_time=seq,proof["time"]
            total+=cost
        return total,sent["time"]

    def credit_hotel(self,ctx,row,claims):
        """回主菜单后一次核清本局实收。row=None 仅用于额外周分，成功返回本次实际扣点。"""
        from modules.management.resources import receipts
        try:
            ctx.check()
            receipts.require_settled(ctx)
            receipts.check_day(ctx)
            plan,key,j,ledger=self.plan,self.key,ctx.journal,ctx.ledger
            scope=vars(ctx).get("hotel_plan_scope")
            now=int(time.time())
            if (not plan or not self.payment or self.book._observing or self.expected is not None
                    or not self.profile==self.book.profile==owner_mode(key)==AUTO
                    or not key==self._first_key==self._last_key==ledger.owner==ctx._menu_owner==ctx.cycle_owner
                    or ctx.task_id!="daily_plan" or ctx.energy_session is not self or self.last is None
                    or self.last.pending or self.plan_day!=day(now) or day(self.last.stamp)!=self.plan_day
                    or self.reserve!=plan.reserve+self.held or type(scope) is not tuple or len(scope)!=6
                    or scope[0] is not plan or scope[1] is not row
                    or scope[2:]!=(key,ctx.game.pid,ctx.game.hwnd,j.loaded)):
                raise RuntimeError("旅馆领取与本次计划、账号、原窗或游戏日不符")
            ledger.require_clear(receipts.CHARGES)
            current,available=self._allocated_row()
            previous=plan.unfinished(self.completed,skipped=self.skipped,held=self.held)
            minimum=self.reserve
            limit=plan.spend_limit
            if row is None:
                if not plan.hotel_energy or current is not None:
                    raise RuntimeError("未启用周分额外领取或普通分配尚未结束")
                available=limit-plan.maximum-self.hotel_extra
                minimum+=previous.maximum if previous else 0
            elif (row is not current or not row.hotel or self.hotel_extra
                    or (ctx.hotel_goal.theme,ctx.hotel_goal.index)!=(row.hotel[0],row.tier)
                    or ctx.hotel_books!=(row.hotel[1],row.other_book)):
                raise RuntimeError("旅馆启示与当前分配的主题、层级或两本书不一致")
            spent,stamp=self._hotel_receipts(ctx,claims,minimum,now,weekly=row is None)
            if spent>available or self.completed*COST+self.hotel_extra+spent>limit:
                raise RuntimeError("住宿激励超出该行或本轮分配，保留原始回执")
            completed=self.completed+(spent//COST if row is not None else 0)
            todo=previous if row is None else plan.unfinished(completed,skipped=self.skipped,held=self.held)
            before,cost,_=claims[-1]
            # 取末笔真实领前值扣该笔，不能把整局费用从末笔余额再扣一次，也不伪称实读领后余额。
            measured=Reading(stamp,before-cost,self.reserve,todo.next_target if todo else 0,
                             by_receipt=True,anchor=self._anchor(key,stamp,before-cost,cost,None))
            game,epoch,delivered,seq=ctx.game,ctx.focus_epoch,ctx.delivered,j.seq

            def check_plan():
                """写锁内只核本次绑定和急停，不读图或启动纠错操作。"""
                ctx._check_stop()
                if (self.plan_day!=day(int(time.time())) or self.plan is not plan or ctx.task_id!="daily_plan"
                        or ctx.energy_session is not self or ctx.ledger is not ledger or ctx.journal is not j
                        or ctx.hotel_plan_scope is not scope or ctx.delivered!=delivered or j.seq!=seq or j.broken
                        or not key==self.key==ledger.owner==ctx._menu_owner==ctx.cycle_owner
                        or not ctx.same_read_scope(game,epoch)):
                    raise RuntimeError("核账期间旅馆原单、游戏日、原窗或账号已变化")

            with self.book.observation():
                check_plan()
                stored=next((r for _,r in self.book._readings(key)),None)
                if (stored!=replace(self.last,by_receipt=None)
                        or plan.rows and self.book.leftover(key,now)!=previous):
                    raise RuntimeError("本号体力或余项已变化，保留旅馆原单")
                self.book.note_hotel(key,stamp,claims[0][2],claims[-1][2],spent)
                if row is not None:
                    self._remember(ctx,key,stamp,todo)
                self.book.write(key,measured)
                check_plan()
        except Exception as error:
            if not ctx.stop.is_set() and not getattr(error,"_maid_first_incident",None):
                incidents.signal(ctx,"receipt",error=error,pending=True,can_repeat=False)
            raise
        # 只有整笔提交成功才更新内存计数。后续通知异常也不能重记或补发。
        self.completed,self.last,self._last_key=completed,measured,key
        if row is None:
            self.hotel_extra+=spent
        ctx._check_stop()
        notify=vars(ctx).get("on_update")
        if notify is not None:
            notify("energy",(key,measured))
        ctx.check()
        return spent

    def skip_unavailable(self,ctx,stage):
        """在已安全退回的今日计划 ctx 中去掉当前不可直达的 stage，只更新本号余项和所需精力。"""
        from modules.management.resources import receipts
        ctx.check()
        if (ctx.task_id!="daily_plan" or ctx.energy_session is not self or not self.plan or not self.payment
                or not self.key or self.key!=self._last_key or self.key!=ctx.ledger.owner or self.expected is not None
                or self._pending_ticket is not None or self.last is None or self.last.pending):
            incidents.signal(ctx,"receipt")
            raise RuntimeError("本次计划或上笔精力尚未核清，未跳过副本")
        # 只跳过已分配且尚未实领的当前整行，避免重新按满体力分配两遍。
        assigned,available=self._allocated_row()
        if not assigned or assigned.stage!=stage or available!=assigned.amount:
            incidents.signal(ctx,"receipt")
            raise RuntimeError("无法确认尚未开始的原计划行，未更改余项")
        if assigned.hotel:
            # 旅馆在已核原号的主菜单交接，不为跳过未解锁层级再打开历练或读号。
            from modules.hotel.hotel_incentive import TAKE
            receipts.require_settled(ctx)
            key=self.key
            j=vars(ctx).get("journal")
            scope=vars(ctx).get("hotel_plan_scope")
            # 上一行已结清的实收不能阻挡本行。只核本行本局的实发及尚未解除的待核状态。
            charged=(j and scope and scope[1] is assigned and any(r["n"]>j.loaded for r in j._issued.get(TAKE,())))
            if (owner_mode(key)!=AUTO or not key==self._first_key==ctx._menu_owner==ctx.cycle_owner
                    or charged or j and (j.active or j.pending or j.broken or j.interposed or j.deferred())):
                incidents.signal(ctx,"receipt",pending=True)
                raise RuntimeError("旅馆原号、原局或住宿激励未结清，不跳过本行")
        else:
            key=self.verify_account(ctx)
        ctx.ledger.require_clear(tuple(receipts.CHARGES))
        now=int(time.time())
        if self.plan_day!=day(now) or day(self.last.stamp)!=self.plan_day or self.last.stamp>now:
            incidents.signal(ctx,"receipt")
            raise RuntimeError("游戏日或读数时间有变化，未更改余项")
        skipped=(*self.skipped,stage)
        # 只保留当前已能支付的份额，未用药不能当作已有体力写入恢复时钟。
        single=assigned.unit*COST
        available=max(0,self.last.value-self.reserve)//single*single
        held=self.held+min(available,assigned.amount)
        previous=self.plan.unfinished(self.completed,skipped=self.skipped,held=self.held)
        todo=self.plan.unfinished(self.completed,skipped=skipped,held=held)
        # 原读数、回执来源、时间和恢复零头均不变。跳过不记作消费，也不刷新实际读数时间。
        measured=replace(self.last,reserve=self.plan.reserve+held,need=todo.next_target if todo else 0)
        ctx.check()
        game,epoch,sent,ledger=ctx.game,ctx.focus_epoch,ctx.delivered,ctx.ledger
        def check_plan():
            # 不以位置作依据。允许已确认的原窗平移，拒绝实际切窗或插入新动作。
            ctx._check_stop()
            if (self.plan_day!=day(int(time.time())) or self.key!=key or ctx.ledger is not ledger
                    or ledger.owner!=key or ctx.energy_session is not self or ctx.delivered!=sent
                    or not ctx.same_read_scope(game,epoch)):
                raise RuntimeError("游戏日、原账号或窗口已变化，保留原计划余项")
        with self.book.observation():
            check_plan()
            stored=next((r for _,r in self.book._readings(key)),None)
            if stored!=replace(self.last,by_receipt=None) or self.book.leftover(key,now)!=previous:
                incidents.signal(ctx,"receipt")
                raise RuntimeError("本号的余额记录或余项已变化，未继续计划")
            self._remember(ctx,key,now,todo,skipping=True)
            self.book.write(key,measured)
            # 等写锁期间可能已换日或被本人叫停。提交前回滚本行，不能只推进余项。
            check_plan()
        self.skipped,self.last=skipped,measured
        self.held,self.reserve=held,measured.reserve
        if ctx.on_update is not None:
            ctx.on_update("energy",(key,measured))
        ctx.check()

    def read(self,ctx,value,*,pending=False,settled=False,received=False,units=1,weekly=False,
             clock=None,trial_entry=None,opening=False,refill_ticket=None,source=None,recheck=None):
        """普通实读绑定 source=(frame, game, frame_epoch)。recheck 仅传本次结算已补读的证据。"""
        if recheck is not None and (pending or weekly or not (received or settled or refill_ticket is not None)):
            raise ValueError("当前步骤不接受移窗结算证据")
        if pending or settled or received or weekly or trial_entry is not None or refill_ticket is not None:
            # 送达和结算只认原票，试跑另核原关原阶。不能从这些路径申请重新读取普通余额。
            return self._record(ctx,value,pending=pending,settled=settled,received=received,units=units,
                                weekly=weekly,clock=clock,trial_entry=trial_entry,opening=opening,
                                refill_ticket=refill_ticket,recheck=recheck)
        state=vars(ctx)
        frame,game,epoch=source if source is not None else (ctx._frame,ctx.game,ctx.frame_epoch)
        task,phase,sent=ctx.task_id,ctx.phase,ctx.delivered
        run,ledger,watch=state.get("run_record"),state.get("ledger"),state.get("_watch")
        budget=state.get("_read_budget")
        owner=self._first_key

        def same_step():
            return (state.get("energy_session") is self and state.get("run_record") is run
                    and state.get("ledger") is ledger and state.get("_watch") is watch
                    and state.get("_read_budget") is budget
                    and (ctx.task_id,ctx.phase,ctx.delivered)==(task,phase,sent))

        def check_read():
            # 事务中只查急停和已有证据，不等切回、不抓图、不在锁内重试。
            ctx._check_stop()
            if (not same_step() or frame is None or ctx._frame is not frame or ctx.game is not game
                    or ctx.focus_epoch!=epoch or ctx.frame_epoch!=epoch or ctx.focus_pending.is_set()):
                raise _BalanceChanged

        try:
            check_read()
            self._record(ctx,value,pending=pending,settled=settled,received=received,units=units,
                         weekly=weekly,clock=clock,opening=opening,check_read=check_read)
            # 最后一次 ctx.check() 也可能完成平移。已提交的实测历史不撤销，但旧数不能交给配额。
            check_read()
        except _BalanceChanged:
            from modules.management.resources import receipts
            incidents.signal(ctx,"motion",frame=frame)
            ctx.check()
            receipts.require_settled(ctx)
            click=state.get("_last_click")
            if (not same_step() or not self.key or self.key!=self._first_key or owner not in (None,self.key)
                    or getattr(ledger,"owner",None) not in (None,self.key)
                    or state.get("cycle_owner") not in (None,self.key) or state.get("_committing")
                    or click is not None and not click.finished and (click.uncertain or click.requested)
                    or not ctx.same_read_scope(game,epoch)):
                raise RuntimeError("精力实读的任务、账号或窗口已变化，未沿用余额") from None
            raise ReadBalanceAgain("请在原页重新核实当前精力，未重新发起操作") from None

    def _remember(self,ctx,key,stamp,todo,*,skipping=False):
        """复用原体力写事务。普通、旅馆和跳过的剩余次数与轮换断点一并生效。"""
        self.book.remember(key,stamp,todo)
        if getattr(ctx.stop,"_maid49_rotation_record",None):
            from modules.management.daily_plan.rotation import track_rows
            track_rows(self.book,ctx.stop,key,day(stamp),todo,skipping or bool(self.skipped))

    def _record(self,ctx,value,*,pending=False,settled=False,received=False,units=1,weekly=False,
                clock=None,trial_entry=None,opening=False,refill_ticket=None,check_read=None,recheck=None):
        """记账时绑定本笔原票。普通实读只使用核号前冻结的原帧，回执与试跑各走原有核查。"""
        if (any(type(flag) is not bool for flag in (weekly,pending,settled,received))
                or received and (value is not None or pending or settled or weekly or opening
                                 or clock is not None or trial_entry is not None)):
            raise ValueError("精力记账状态无效")
        credited=settled or received
        if type(units) is not int or units not in (1,2) or units==2 and not credited:
            raise ValueError("只有已结算的双倍奖励可记两份")
        if pending and settled:
            raise ValueError("待核账状态不能记作已扣款")
        stamp=int(time.time())
        # 只有同一领取页、同一已发送收据的两次记账复用下单和结清时验证的账号。
        # 日常开局、换号、账本不符或跨页读数仍按原规则重新识别，不把本地记录当作消费凭据。
        from modules.management.resources import receipts
        ticket=vars(ctx).get("_payment")
        frame=vars(ctx).get("_frame")
        # 保留这次判定与已发动作的归属。只供首次进入结算写事务之前的原页取证。
        origin=(ctx.game,ctx.frame_epoch,ctx.phase,ctx.delivered,vars(ctx).get("_last_click"),frame)
        after=value
        refilled=refill_ticket is not None
        if refilled and (refill_ticket is not ticket or not isinstance(ticket,receipts.Ticket)
                or ticket.name!="refill" or not self.payment or self is not ctx.energy_session
                or recheck is not None and recheck is not frame
                or pending or credited or weekly or opening or trial_entry is not None or clock is not None
                or not receipts._payment_current(ctx,ticket,frame)):
            incidents.signal(ctx,"receipt",frame=frame,pending=True)
            raise RuntimeError("本瓶稳定剂没有对应的送达和实读回执，保留待核")
        if (pending or credited or refilled) and isinstance(ticket,receipts.Ticket):
            receipts.check_day(ctx,ticket)
            if pending and self.payment:
                frame=receipts._pending_frame(ctx,ticket)
        # 本轮实机待核期间，不允许后来的普通读数、第二次登记或另一张票顶替原记录。
        protected=self.payment and getattr(self._pending_ticket,"name",None) in (*receipts.PAID,"case_run")
        if credited and not protected:
            incidents.signal(ctx,"receipt",frame=frame,pending=ticket is not None)
            raise RuntimeError("缺少本次原票对应的待核行，未重复登记份数或消耗")
        reward=self.payment and getattr(ticket,"name",None) in receipts.PAID
        if protected and (not credited or self._pending_ticket is not ticket or not self.last
                          or not self.last.pending or self._last_key!=ticket.owner or self._first_key!=ticket.owner
                          or self.last.value!=(ticket.before-ticket.cost if reward else ticket.before)):
            incidents.signal(ctx,"receipt",frame=ctx._frame,pending=True)
            raise RuntimeError("待核精力与本次原票不符，未改动记录")
        if received or reward and credited:
            matched=(reward and protected and self is ctx.energy_session and ticket.cost==units*COST
                     and (recheck is None or recheck is vars(ctx).get("_reward_result")))
            if matched and origin[1]!=ctx.focus_epoch:
                # 成功页被同窗平移打断时，只重取该页的标题和操作区，不再取领后余额。
                ctx.check()
                frame=receipts._reread_shifted_result(ctx,ticket,after,origin)
                recheck=ctx._reward_result
                # 入写锁前仍可能再移动。后一次只能从刚核过号的新帧和原动作继续。
                origin=(ctx.game,ctx.frame_epoch,origin[2],origin[3],origin[4],frame)
                stamp=int(time.time())
            if not matched or not receipts._success_proof(ctx,ticket,value,recheck=recheck):
                incidents.signal(ctx,"receipt",frame=frame,pending=True)
                raise RuntimeError("原票、领取份数或成功页已变化，保留待核")
        # 周本选阶页可先实读余额。进入周本领奖后，普通记账分支不能跳过对专用收据的验证。
        if not weekly and (isinstance(ticket,receipts.Ticket) and ticket.name=="case_run"
                           or vars(ctx).get("task_id")=="case_run" and (pending or settled)):
            incidents.signal(ctx,"receipt")
            raise RuntimeError("周本领奖须使用独立收据，未扣减普通计划")
        same_claim=(not weekly and isinstance(ticket,receipts.Ticket) and ticket.name in receipts.PAID
                    and receipts.same_delivery(ctx,ticket)
                    and self.key and self.key==ticket.owner==ctx.ledger.owner
                    and vars(ctx).get("_sent") is True and getattr(ctx,"phase",None)=="reward_claim"
                    and (pending and value==ticket.before or received
                         or settled and value==ticket.before-ticket.cost and units*COST==ticket.cost))
        if pending and reward and (not same_claim or self._pending_ticket is not None
                                   or ticket.name=="repeat" and vars(ctx).get("cost_token") is not ticket
                                   or ticket.name=="single" and (ctx.task_id!="single" or vars(ctx).get("cost_token") is not None)
                                   or not any(item is ticket for item in ctx.ledger.pending())):
            incidents.signal(ctx,"receipt",frame=frame,pending=True)
            raise RuntimeError("未核实本次领取的实际送达，不改动精力记录")
        paid=self.payment or self.profile in TRACKED and (self.expected is not None or self.plan and self.plan.rows)
        if opening:
            # 只有普通日常第一次只读余额才可离开当前页。复打、补药、选阶、待核回执和已发出的操作均不可进入。
            if (opening is not True or ctx.task_id!="daily_plan" or ctx.phase!="energy_meter"
                    or not self.payment or not self.plan or not (self.plan.rows or self.plan.hotel_energy) or not self.key
                    or self.key!=ctx.ledger.owner or self.last is not None or self.completed or self._pending_ticket
                    or pending or settled or weekly or ticket or units!=1 or clock is not None or trial_entry is not None
                    or ctx.claim_attempted or any(vars(ctx).get(k) for k in ("_sent","_committing","cost_token","_monthly"))):
                incidents.signal(ctx,"receipt")
                raise RuntimeError("当前并非日常开局，未切换体力页面")
            frame,epoch,sent=ctx._frame,ctx.focus_epoch,ctx.delivered
            key=self.verify_account(ctx,startup=True)
            # 补读结束会主动废弃旧画面。切窗或月卡处理也必须作废当时的余额，不允许拿旧值新记账。
            if (frame is None or frame is not ctx._frame or epoch!=ctx.focus_epoch
                    or ctx.frame_epoch!=epoch or ctx.focus_pending.is_set()):
                # 无导航时仍按普通读数核实原窗。只有开局核号实际换页才交回旧的换页入口。
                if ctx.delivered==sent and check_read is not None:
                    check_read()
                incidents.signal(ctx,"read",frame=frame)
                raise ReadBalanceAgain("核对账号后需要重新读取当前体力")
        elif trial_entry is not None:
            # 仅同步本号选阶页的实读值。入口与消费记账、恢复校时、使用道具及其他会话互斥。
            if paid or pending or settled or ticket or weekly or clock is not None or units!=1:
                incidents.signal(ctx,"receipt")
                raise RuntimeError("试跑余额不可用于结算")
            key,value,trial_frame=self._trial_owner(ctx,trial_entry)
            if value is None:
                incidents.signal(ctx,"read")
                ctx.log("选阶页精力数字暂未对齐，保留原记录")
                return
            stamp=int(time.time())
        elif weekly:
            key=self._case_claim(ctx,ticket,value,pending,settled,units)
        else:
            key=self.key if same_claim or refilled else self.verify_account(ctx) if paid else self._free_owner(ctx)
        active=not weekly and self.plan is not None and bool(self.plan.rows)
        completed=self.completed+(units if credited and not weekly else 0)
        spent=(CASE_COST if weekly else COST*units) if credited else 0
        plan_day=self.plan_day if self.plan_day is not None else day(stamp)
        if self.expected is not None and key!=self.expected:
            incidents.signal(ctx,"uid")
            raise RuntimeError("本次未确认同一账号，未执行余项")
        close=None
        accounting=protected or refilled
        if key:
            ctx.check()
            if check_read is not None:
                check_read()
            if pending and self.payment and frame is not ctx._frame:
                frame=receipts._pending_frame(ctx,ticket)
            if accounting and (reward or recheck is None) and origin[1]!=ctx.focus_epoch:
                # 仍在写事务外。历练复用 finish_claim 的原预算，周本只退回原选阶观察循环。
                frame=receipts._reread_shifted_result(ctx,ticket,after,origin)
                if reward:
                    recheck=ctx._reward_result
                stamp=int(time.time())
                receipts.check_day(ctx,ticket)
            if (accounting or pending) and (self.book._observing or not receipts._payment_current(ctx,ticket,frame)):
                incidents.signal(ctx,"receipt",frame=frame,pending=True)
                raise RuntimeError("本笔送达、账户或账本事务已变化，未提交精力记录")
            with self.book.observation():
                # 同一事务由 Book.write 核原待核行，提交前由 _prepare_finish 复核成功凭据。
                # 已载入的固定余项不带用药授权。首次记账重读同日余项和必要的行令凭据。
                if self.expected is not None and not matches_leftover(self.plan,self.book.leftover(key,stamp)):
                    incidents.signal(ctx,"receipt")
                    raise RuntimeError("本日余项或方案已更改，请重新载入")
                # 未载入日常的独立读数、周本和补充不依赖其他计划的草稿。余项提示由面板只读合并。
                todo=None
                if active and plan_day==day(stamp):
                    todo=self.plan.unfinished(completed,skipped=self.skipped,held=self.held)
                required=todo.next_target if todo else 0
                reserve=self.reserve
                if received:
                    # 送达时已按原票预扣。现在只结清这一笔并计入实领次数，不再扣一次。
                    value=self.last.value
                # 周本自然恢复一点时，实读余额与消费前后的恢复起点已不对应，按本次实读重新起算。
                recovered=weekly and settled and value==ticket.before-CASE_COST+1
                anchor=None if recovered else self._anchor(key,stamp,_amount(value),spent,ticket)
                if clock is not None:
                    # 精力补充页的两个倒计时在取消返回后才可计入本号，不允许覆盖收费或其他任务。
                    owner,epoch,next_at=clock
                    if (ctx.task_id!="energy_read" or ctx.paid or self.profile not in TRACKED or paid or active or ticket
                            or pending or settled or weekly or owner!=key):
                        incidents.signal(ctx,"uid")
                        raise RuntimeError("精力时钟归属有变化，未使用预览结果")
                    if (epoch==ctx.focus_epoch and not ctx.focus_pending.is_set() and type(next_at) is int
                            and value<MAX_ENERGY and -TICK<next_at-stamp<=TICK):
                        anchor=next_at-TICK
                elif self.last is None and not (pending or credited or refilled or ticket):
                    # 首次只读整数不重置已校准的倒计时。余额始终来自本次画面，不据此批准操作。
                    anchor=self.book.display_anchor(key,stamp,value)
                # 原价窗读数只在这次领取送达后扣一次。待核行不计已完成次数，不能凭它补领。
                debit=pending and reward
                measured=Reading(stamp,value-ticket.cost if debit else value,reserve,required,pending,
                                 by_receipt=bool(debit or received),anchor=anchor)
                if active and plan_day==day(stamp):
                    self._remember(ctx,key,stamp,todo)
                try:
                    self.book.write(key,measured,settling=self.last if protected else None)
                except RuntimeError as error:
                    if protected:
                        incidents.signal(ctx,"receipt",frame=frame,error=error,pending=True)
                    raise
                self.book.note(key,stamp,login=True,spent=spent)
                if trial_entry is not None:
                    # 写入期间失焦也要回滚旧选阶读数。这里只比较帧和代次，不持有数据库事务等待切回。
                    from modules.dungeon import tiers
                    tiers.check_trial_frame(ctx,trial_frame,trial_entry[3])
                if weekly and settled:
                    # 分本次数和精力同事务落账，断电恢复仍以待核对票据为准。
                    from modules.weekly import weekly_plan
                    current=ctx._case_recheck
                    self.book.save_case(key,stamp,current.name,current.tier,current.remaining)
                    weekly_plan.record(ctx,ticket)
                if accounting or pending:
                    # 事务内不等待切回、不读游戏。最后一次核验失败时连同余项、周次一起回滚。
                    ctx._check_stop()
                    receipts.check_day(ctx,ticket)
                    if not receipts._payment_current(ctx,ticket,frame):
                        raise RuntimeError("结算提交前原票或原窗口失效，保留待核")
                    if accounting:
                        close=ctx.ledger._prepare_finish(ticket,"received" if received else "settled",
                                                         after,receipt_ctx=ctx,recheck=None if refilled else recheck)
                if check_read is not None:
                    check_read()
        else:
            # 不明归属只写独立的展示行。不更新任何游戏账号和余额凭据。
            measured=Reading(stamp,value,self.reserve,0,pending,by_receipt=settled)
            if not (paid or pending or settled or weekly):
                with self.book.observation():
                    check_read()
                    self.book.remember_display(None,measured)
                    check_read()
            if ctx.task_id=="energy_read":
                from modules.management.orchestration import feedback
                feedback.detail(ctx,"ac_temp")
                ctx.log("已保存体力读数，尚未核实 UID。仅供显示，不记入其他账号")

        # 成功提交之后才发布进度并取消余项检查。失败的事务不得推进内存计数。
        self.expected=None
        self.last=measured
        self._last_key=key
        self._pending_ticket=ticket if pending else None
        if weekly and settled:
            self._weekly_settled=True
        self.completed=completed
        if active or self.plan is not None and self.plan.hotel_energy and not weekly:
            self.plan_day=plan_day
        if close is not None:
            close()
            if refilled:
                # 实收一经提交即计数。随后退出面板、通知、F9 失败都不能丢掉已经用过的一瓶。
                ctx.stabilizers_used=vars(ctx).get("stabilizers_used",0)+1
                ctx._refill_finished=True
        # 从提交成功到这里没有可中断回调。停止或通知失败不会把已提交的原票留在待核集合。
        if accounting or pending:
            ctx._check_stop()
        if clock is not None and key and measured.anchor==clock[2]-TICK:
            if clock[2]>stamp:
                ctx.log(f"体力 {value}/240，下一点 {clock[2]-stamp} 秒 · 每 6 分钟恢复 1 点")
            else:
                ctx.log(f"体力实读 {value}/240，返回时恰逢自然恢复，按游戏倒计时估算显示")
        notify=vars(ctx).get("on_update")
        if notify is not None:
            notify("energy",(key,self.last))
        ctx.check()

    def property_received(self,ctx):
        """只在地产领取后进入冷却时记一次。之前已经是冷却的情况不增加计数。"""
        stamp=int(time.time())
        state=vars(ctx)
        frame,game,epoch,sent=ctx._frame,ctx.game,ctx.focus_epoch,ctx.delivered
        act=state.get("_last_click")
        if (not act or act.task!=ctx.task_id or act.phase!="estate_claim" or not act.attempted
                or not act.sent_at or act.uncertain or act.before+1!=sent or not ctx.estate_sent.is_set()
                or not ctx.same_window_after_shift(act.game,act.epoch)):
            incidents.signal(ctx,"receipt",frame=frame,pending=True)
            raise RuntimeError("未核实本次地产普通收益送达，未重复领取或记入周常")
        key=self.verify_account(ctx) if self.payment else self._free_owner(ctx)
        if not key:
            incidents.signal(ctx,"uid_blank",frame=frame)
            return

        def check_source():
            ctx._check_stop()
            if (day(stamp)!=day(int(time.time())) or self.key!=key or ctx.energy_session is not self
                    or state.get("_last_click") is not act or ctx.delivered!=sent or frame is None
                    or frame is not ctx._frame or ctx.game is not game or ctx.frame_epoch!=epoch
                    or ctx.focus_epoch!=epoch or ctx.focus_pending.is_set()):
                raise _BalanceChanged

        try:
            check_source()
            with self.book.observation():
                check_source()
                self.book.note(key,stamp,login=True,estate=True)
                check_source()
        except _BalanceChanged:
            # 地产已经送达。只撤销失去来源的统计，不重做领取，也不为统计新增页面操作。
            incidents.signal(ctx,"daily",frame=frame,sent_count=1)
            ctx.log("地产领取后原图或归属已变化，未更新周常，不重复领取")
            return
        notify=state.get("on_update")
        if notify is not None:
            notify("dashboard",(key,None,None))

    def activity(self,ctx,meter,progress,*,confirmed=False,source=None):
        """核实 ctx 中的账号后保存活跃 meter 与进度 progress，source 是原始画面，无返回值。"""
        stamp=int(time.time())
        # 读任务行、编号期间若切窗或换帧，不将旧画面写入当前号。confirmed 仅对应已复核的字段。
        game,epoch,sent=ctx.game,ctx.focus_epoch,ctx.delivered
        key=self.profile if self.profile not in TRACKED else identify(ctx,self.book)
        ctx.check()

        def check_source():
            ctx._check_stop()
            if day(stamp)!=day(int(time.time())) or source is not None and (
                    source is not ctx._frame or game is not ctx.game or epoch!=ctx.focus_epoch
                    or epoch!=ctx.frame_epoch or sent!=ctx.delivered or ctx.focus_pending.is_set()):
                raise _BalanceChanged

        try:
            check_source()
            if key:
                # 城市读号失败后可在漫游页认出账号。此后历练页仍须重新读号，不能在两页之间换号。
                self._accept_owner(ctx,key)
                with self.book.observation():
                    self.book.note(key,stamp,login=True,meter=meter,progress=progress,confirmed=confirmed)
                    check_source()
        except _BalanceChanged:
            # 丢弃过期展示，交给漫游原页核对。已领取的档位不因同步失败重发。
            incidents.signal(ctx,"daily",frame=source)
            return
        notify=vars(ctx).get("on_update")
        if notify is not None and day(stamp)==day(int(time.time())):
            notify("dashboard",(key,meter,progress))
        ctx.check()

    def summary(self):
        """为本次执行显示读数与时间。身份未知时仍在当前任务日志提供临时估算。"""
        if self.last is None:
            return ""
        title=caption(self._last_key) if self._last_key else "未识别账号，仅供显示"
        return title+" · "+self.last.describe(int(time.time()))
