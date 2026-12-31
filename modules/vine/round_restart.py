"""红藤新局的归属和退局回读。接手和继续游戏没有新局凭证。"""
from dataclasses import dataclass, replace
import time

from modules.control.vision import vision
from modules.recovery import incidents, restart, clicks
from modules.vine import click_result, reading
from modules.vine.strategy import vine_ui
from modules.vine.table import DIFFICULTIES


@dataclass
class Opening:
    """仅由当次开局点击创建。角色、档位、关卡进度和原窗口绑定到这次输入。"""
    room:vine_ui.Room
    game:object
    epoch:int
    owner:object
    sent:int
    deadline:float
    # 目标中保存列表档位，策略档用原算法的结果独立核对，三行角色不能与八行角色混算。
    strategy_tier:int=0
    # 首轮未绑定的玩家接手、切窗或已失效的新局，不可在后续手牌上补签。
    revoked:bool=False
    entered:bool=False
    finished:bool=False
    submission_pending:bool=False
    shop:object=None
    clues:object=None

    banner:str=""
    banner_sent:int=0

    def same_run(self,ctx):
        """只让已发送的开局证明跟随公共层确认的纯平移。切窗、换号、续局均不签新凭据。"""
        return (not self.revoked and not self.finished and ctx.task_id=="vine"
                and ctx.same_window_after_shift(self.game,self.epoch)
                and self.owner and self.owner==vars(ctx).get("_menu_owner")==vars(ctx).get("cycle_owner")
                and ctx.vine_chapter_id==self.room.chapter and not self.room.progress
                and not ctx.claim_attempted and not ctx.focus_pending.is_set()
                and not vars(ctx).get("_payment") and not vars(ctx).get("_reward_quote")
                and not vars(ctx).get("cost_token") and not vars(ctx).get("_sent")
                and not getattr(vars(ctx).get("run_record"),"pending",None)
                and not getattr(vars(ctx).get("vine_book"),"change_pending",False)
                and not (ctx.ledger and ctx.ledger.pending()) and time.monotonic()<self.deadline)

    def passed_banner(self,ctx,marker,before):
        """只承接开局后首回合免费横幅的一次完整回读，不改原始送达数。"""
        if self.entered or self.revoked or before==ctx.delivered:
            return
        action=vars(ctx).get("_last_click")
        if (not self.same_run(ctx) or self.banner or before!=self.sent or not marker
                or not marker.startswith("回合1/") or ctx.phase!="vine_hand"
                or not action or action.task!="vine" or action.phase!=ctx.phase or action.uncertain
                or not action.sent_at or action.before!=before+action.retries
                or not action.finished
                or action.retries not in (0,1) or ctx.delivered!=action.before+1
                or not ctx.same_window_after_shift(action.game,action.epoch)):
            self.revoked=True
            return
        self.banner=marker
        self.banner_sent=ctx.delivered

    def first_hand(self,ctx,turn,cards):
        """只认原开局或已回读的首回合横幅，首手需零分、完整未选牌面及相同总回合数。"""
        return (self.same_run(ctx) and ctx.frame_epoch==ctx.focus_epoch
                and ctx.delivered==(self.banner_sent or self.sent)
                and turn[0].startswith("1/") and not turn[1] and not any(c["selected"] for c in cards)
                and (not self.banner or self.banner=="回合"+turn[0]))

    def eligible(self,ctx):
        """钱包疑账、切窗、推关进度变化或旧凭证都不能作为新的输入依据。"""
        ctx.check()
        shop=self.shop
        clues=self.clues
        book=vars(ctx).get("vine_book")
        return (self.entered and not self.submission_pending and self.same_run(ctx)
                and ctx.delivered>=(self.banner_sent or self.sent)
                and not vars(ctx).get("coffee_ticket")
                and vars(ctx).get("_payment") is None and vars(ctx).get("cost_token") is None
                and not vars(ctx).get("_reward_quote") and not vars(ctx).get("_reward_result")
                and getattr(book,"owner",None) in (None,self.owner)
                and self.strategy_tier>0 and ctx.vine_tier_id==self.strategy_tier
                and shop is not None and clues is not None
                and not clues.spent and clues.pending is None and not shop.spent and not shop.blocked
                and shop.pending is None and (book is None or book.memory_only or not book.disabled))

    def idle(self,ctx):
        """只认自动退回的原角色原包厢。进度、已过关数和开放档位均须与开局前一致。"""
        prior=None
        check=reading.Step(ctx,until=self.deadline)
        for second,frame in check.pairs(pause=.12):
            if not second:
                prior=None
            if not self.eligible(ctx) or ctx.frame_epoch!=ctx.focus_epoch:
                return None
            page=vision.recognized(frame)
            content=vine_ui.stable_shop_content(page)
            if content is None:
                check.incomplete()
                continue
            content.safe()
            if page.blocking_notice() or page.has("继续游戏","当前进度","放弃","重新挑战"):
                incidents.signal(ctx,"blocked",frame=frame,expected="关卡列表")
                return None
            if page.vine() or vine_ui.shop_heading(page):
                incidents.signal(ctx,"wrong_view",frame=frame,expected="关卡列表",observed="牌局")
                return None
            if not vine_ui.room_title(page):
                check.incomplete()
                continue
            room=vine_ui.room(page,frame)
            if not room:
                check.incomplete()
                continue
            if (room.progress or room.start.text!="开始竞秘"
                    or (room.chapter,room.selected,room.total,room.cleared,room.available)!=self.target):
                incidents.signal(ctx,"wrong_view",frame=frame,expected="关卡列表")
                return None
            if second and prior and vine_ui.same_observation("开始竞秘",prior,room.start) and check.check():
                return room.start
            prior=room.start
        return None

    @property
    def target(self):
        room=self.room
        return room.chapter,room.selected,room.total,room.cleared,room.available


def same_room(frame,room):
    """只重找同一档的开始或继续。角色、进度和按钮任一改变都不能重建旧意图。"""
    page=vision.recognized(frame).safe()
    if page.blocking_notice() or not vine_ui.room_title(page):
        return None
    try:
        if vine_ui.instruction(page):
            return None
        current=vine_ui.room(page,frame)
    except vine_ui.Moving:
        return None
    def identity(value):
        return (value.chapter,value.total,value.selected,value.available,value.cleared,value.progress,value.start.text)
    if current and identity(current)!=identity(room):
        raise RuntimeError("角色、包厢、按钮或原进度改变，未执行旧操作")
    return current


def start(ctx,room,difficulty,deadline,*,eligible=None):
    """走原包厢临按看护，只对唯一正常返回的开始输入签发本次证明。"""
    ctx.check()
    sent=ctx.delivered
    epoch=ctx.focus_epoch
    owner=vars(ctx).get("_menu_owner")
    game=ctx.game
    ctx.phase="vine_select"
    def locate(frame):
        nonlocal room
        if eligible is not None and not eligible(ctx):
            return None
        book=vars(ctx).get("vine_book")
        if (room.progress or ctx.claim_attempted or getattr(book,"change_pending",False)
                or getattr(book,"disabled",False) and not getattr(book,"memory_only",False)
                or getattr(book,"owner",None) not in (None,owner)
                or owner and vars(ctx).get("cycle_owner") not in (None,owner)
                or ctx.vine_chapter_id!=room.chapter):
            return None
        current=same_room(frame,room)
        if not current:
            return None
        room=current
        ctx._vine_room_target=(room.chapter,room.start,difficulty)
        return room.start.x,room.start.y
    ctx._vine_room_target=(room.chapter,room.start,difficulty)
    try:
        click_result.once(ctx,room.start.x,room.start.y,pending=True,relocate=locate,until=deadline)
    finally:
        ctx._vine_room_target=None
    ctx.check()
    if (ctx.delivered==sent+1 and ctx.same_read_scope(game,epoch)
            and not ctx.same_window_after_shift(game,epoch)):
        # 送达后松手期间窗口平移，公共层已清空旧帧。这里只补原窗新帧，绝不能重发开局。
        for fresh in reading.Step(ctx,until=deadline,pending=True).frames():
            if fresh is not None and ctx.same_window_after_shift(game,epoch):
                break
    if ctx.delivered!=sent+1 or not ctx.same_window_after_shift(game,epoch):
        clicks.failed(ctx,"blocked",pending=True,sent_count=ctx.delivered-sent)
        raise RuntimeError("开局发送或原窗口未核实，不再按开始")
    book=vars(ctx).get("vine_book")
    if book is not None and not book.end():
        clicks.failed(ctx,"receipt",pending=True)
        raise RuntimeError("未能作废旧局记录，保留新局")
    return Opening(room,game,epoch,owner,ctx.delivered,deadline)


def managed(ctx,opening,play):
    """只向公共层提供本次启动的对局。每次重新进入都用独立的开局记录与新策略状态。"""
    current=opening
    exited=False

    def leave():
        nonlocal exited
        # 看护仅支持已结算页面的退出。无局中放弃的专属判据，不发 Esc 或结算点击。
        if current.eligible(ctx) and current.idle(ctx) is not None:
            exited=True
            return True
        ctx.log("未确认本局已安全退回原空闲包厢，保留现场")
        return False

    def reopen():
        nonlocal current
        if not exited or not current.eligible(ctx):
            return False
        button=current.idle(ctx)
        if not button:
            return False
        # 最终发起前再查一次动态资格。两次读取之间不选角色、不换档、不接手。
        room=replace(current.room,start=button)
        name=DIFFICULTIES[room.selected-1]
        if (not current.eligible(ctx) or ctx._frame is None or ctx.frame_epoch!=ctx.focus_epoch
                or not vine_ui.same_observation("开始竞秘",current.room.start,room.start)):
            return False
        current=start(ctx,room,name,current.deadline,eligible=current.eligible)
        # 重开后允许一段必要的首轮免费横幅，跨页即丢弃整组观察。两次实读首手仍不可少。
        from modules.vine import vine
        from modules.vine.table import status, hand, _hand_count, decision, counters, review_banner
        from modules.vine.strategy import table_fields
        ctx.phase="vine_hand"
        for _ in range(2):
            prior=banner=None
            check=reading.Step(ctx,until=current.deadline,pending=True)
            for second,frame in check.pairs(watch=True):
                if not second:
                    prior=banner=None
                page=vision.recognized(frame)
                content=vine_ui.stable_shop_content(page)
                if content is None:
                    check.incomplete()
                    continue
                content.safe()
                if (not current.same_run(ctx) or page.blocking_notice() or vine_ui.guide_topic(page)
                        or page.has("继续游戏","当前进度","放弃","领取","消耗","行程","确认","取消")):
                    clicks.failed(ctx,"wrong_view",frame=frame,pending=True,expected="牌局")
                    return False
                if vine_ui.room_title(page):
                    visible=vine_ui.room(page,frame)
                    if visible and (current.banner or visible.progress or visible.start.text!=room.start.text
                                    or (visible.chapter,visible.selected,visible.total,visible.cleared,visible.available)!=current.target):
                        clicks.failed(ctx,"wrong_view",frame=frame,pending=True,expected="牌局")
                        return False
                    check.incomplete()
                    continue
                page=vine_ui.banner_labels(review_banner(page,frame),frame)
                if vine_ui.round_banner(page):
                    marker=vine.round_token(page)
                    kind,button=decision(page)
                    if (current.banner or kind!="回合开始" or not button or button.text not in ("点击空白处继续","回合开始")
                            or not marker or not marker.startswith("回合1/")):
                        check.incomplete()
                        continue
                    if not second:
                        banner=marker,button
                        continue
                    if (not banner or marker!=banner[0] or not vine_ui.same_observation(kind,banner[1],button)
                            or not check.check() or ctx.delivered!=current.sent):
                        continue
                    before=ctx.delivered
                    if not vine._free_page(ctx,kind,button,name,room.chapter,marker=marker):
                        return False
                    current.passed_banner(ctx,marker,before)
                    if current.revoked:
                        return False
                    break
                try:
                    if decision(page)[0]!="牌桌":
                        check.incomplete()
                        continue
                    page=counters(page,frame)
                    turn=status(page)
                    cards=hand(frame,pure=True) if room.chapter==6 else hand(frame)
                    _hand_count(page,cards)
                except (table_fields.ConflictingTable,table_fields.ChangingTable,vine_ui.Moving) as exc:
                    clicks.failed(ctx,"read",frame=frame,error=exc,pending=True,expected="牌局")
                    check.incomplete()
                    prior=None
                    continue
                if not current.first_hand(ctx,turn,cards):
                    clicks.failed(ctx,"wrong_view",frame=frame,pending=True,expected="牌局")
                    return False
                proof=(turn,tuple(c["card"] for c in cards))
                if second and prior==proof and check.check() and frame is ctx._frame:
                    # 横幅已由 _free_page 结清。直达首手时还须把双帧对应到本次开局。
                    if not current.banner and not clicks.confirm(ctx,frame=frame):
                        clicks.failed(ctx,"receipt",frame=frame,pending=True,expected="牌局")
                        continue
                    current.entered=True
                    return True
                prior=proof
            else:
                break
        clicks.failed(ctx,"receipt",frame=check.frame,pending=True)
        return False

    return restart.run(ctx,"vine",target=opening.target,play=lambda:play(current),leave=leave,reopen=reopen)
