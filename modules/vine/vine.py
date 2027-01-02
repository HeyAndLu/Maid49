"""红藤秘弈单局控制器。根据当前帧的牌面、实机标定和本局收据判断，输入须经过前台复核。"""
from modules.recovery import incidents, restart, retrying, clicks
from modules.vine import click_result, reading
from modules.vine.table import _terminal_result, counters, review_banner, same_navigation, round_token
from modules.vine.geometry import inside
from modules.vine import round_restart
from modules.vine.submission import (_selection, _verify_submit, _confirm_hand, _pick, same_submission, play)
from modules.vine.table import (DIFFICULTIES, ROOM_CHOICES, TURN_PAGES, TablePrompt, FadingGuide, UnsentHand, hand, resume_hand, signature, selected_cards, _hand_count, decision, _guide_tail, _lobby, status, _matching_plan)
import re
import sys
import time
from modules.vine.strategy import resume_build, table_fields, vine_focus
from modules.vine.strategy.table_fields import ChangingTable, PLAY, DROP, NEXT_ROUND, clean as _text

import cv2

from modules.control import desktop
from modules.control.vision import vision
from modules.management.orchestration import feedback
from modules.control import screen_guard
from modules.vine.strategy import bonus_rules, gambit_roles, gambit_rules, direction, growth, hand_vision as recog, hand_policy as strategy, vine_ui, tutorial, market, vine_speed
from modules.control.vision.vision import Label, Page, scan
from modules.recovery.retrying import observe, FrameChanged, samples


# 四阶 12 回合约需 11 分钟。整局最多 36 分钟，局内重读只调整观察频率，不延长本局。
SESSION_SECONDS = 36 * 60


# 两种完整教学都有自己的标题、正文和关闭区域。识别到说明不意味着回到选关页。
GUIDE_PAGES={"包厢说明":"难度",vine_ui.GUIDE_STEP:"内幕交换"}
# 教学中有弹出多次知情者效果的出牌。与普通出牌共用计分提示，但不会重放教学操作。
_SCORE_STEPS=frozenset(("教学·打出双发","教学·再次双发","教学·打出同族","教学·打出蔷薇A","教学·打出两张K"))


class _RoundWait:
    """区分确认后的正常计分等待与读取失败。一轮只保存重读序号和首次绑定，不缓存牌面。"""

    def __init__(self):
        """创建本局的计时和去重状态，初始尚未进入牌桌。"""
        self.reset(None)

    def reset(self,previous,action=None):
        """按上个已确认的动作 previous 和手牌类型 action 开始新阶段，无返回值。"""
        self.since=time.monotonic()
        self.seen=set()
        self.retries=0
        self.bound=None
        self.after_action=previous is not None
        self.notice=0
        self.nav_notice=False
        self.table_noted=False
        self.scoring=previous in _SCORE_STEPS or previous=="牌桌" and action=="play"
        self.in_round=self.scoring or previous in TURN_PAGES or previous in ("牌桌","构筑",vine_ui.GUIDE_STEP)
        self.reason=("开局载入" if previous=="开始竞秘" else "出牌计分或下一手" if self.scoring
                     else "弃牌后补牌" if previous=="牌桌" else "下一回合开始" if previous in ("下一回合","构筑")
                     else "发牌完成" if previous=="回合开始" else "桌边服务" if previous=="胜利奖励"
                     else "牌桌或入口稳定")
        # 正常计分与过场按旧间隔观察。连续两个观察周期未推进才交公共层。
        self.interval=35 if previous=="开始竞秘" else 29 if self.scoring else 12

    def observe(self,ctx):
        """正常初读采用原入口。补读以及已发动作的回读全程只读，禁止夹入其他点击。"""
        if self.bound and not reading.same_scope(ctx,self.bound):
            incidents.signal(ctx,"blocked",pending=self.after_action)
            raise RuntimeError("补读期间原牌局、窗口或输入发生变化")
        if self.retries or self.after_action:
            bound=reading.scope(ctx)
            frame=observe(ctx)
            if not reading.same_scope(ctx,bound):
                incidents.signal(ctx,"blocked",pending=self.after_action)
                raise RuntimeError("牌局回读期间原窗口或操作发生变化")
            return frame
        return next(samples(ctx,attempts=1))

    def retry(self,ctx,code=None,*,turn=False,reported=False):
        """正常等待不耗补读次数。已确认缺字等问题在本阶段共用一次公共补读序列。"""
        failed_frame=ctx._frame
        ctx.check()
        self.in_round |= turn
        elapsed=time.monotonic()-self.since
        limit=self.since+self.interval*(2 if self.in_round else 1)
        until=reading.deadline(ctx,limit)
        # 计分、发牌和同页过场需要原有的观察窗口。明确缺字和暗帧立即进入公共补读。
        # 短暂缺字不能取消后面仍在进行的计分动画。保留已经用过的补读额度和原截止点。
        animation=self.after_action and code in (None,"vt_same")
        if animation and elapsed<self.interval and (self.in_round or time.monotonic()+10<until):
            if self.notice<2 and elapsed>=(3,12)[self.notice]:
                if self.scoring and self.notice==0:
                    feedback.detail(ctx,"vt_score")
                ctx.log(f"等待{self.reason} · {elapsed:.1f} 秒 · 没有补点")
                self.notice+=1
            ctx.wait(.065)
            return
        frame=None if code=="vt_dark" else failed_frame
        if not self.retries:
            self.bound=reading.scope(ctx)
            details=dict(frame=frame,elapsed_ms=int(elapsed*1000),same_page=code=="vt_same")
            # 已识别到后继横幅但文字在闪时，原始不一致帧已留存，不能把上次出牌再记成未推进。
            if not reported:
                if self.after_action and code not in ("vt_glint","vt_position","vt_switch"):
                    # 临时缺牌、缺次数或暗帧只代表尚未读齐。真正未推进仍由观察到期或冲突分支报告。
                    stalled=self.scoring and elapsed>=self.interval
                    clicks.failed(ctx,"vine_score" if stalled else "read",**details)
                else:
                    incidents.signal(ctx,"read",**details)
        if code and code not in self.seen:
            self.seen.add(code)
            feedback.detail(ctx,code)
            if code in ("vt_switch","vt_position","vt_before","vt_glint") and not self.nav_notice:
                self.nav_notice=True
                ctx.log("红藤画面在变化，重新定位，未重复操作")
            elif code=="vt_tail":
                ctx.log("教学区还留有「确定」，等字样消失再核对，不代点")
        if elapsed>=self.interval and self.in_round and "vt_slow" not in self.seen:
            self.seen.add("vt_slow")
            feedback.detail(ctx,"vt_slow")
        self.retries+=1
        if not retrying.wait_retry(ctx,self.retries,deadline=until,report=False):
            # 出牌、补牌或开局曾夹入缺字时，五轮读完不等于本手失败。只在原观察时限内
            # 降频看新的牌桌、横幅、商店或结算，不重置补读次数，更不重新提交原动作。
            if next(retrying.observations(ctx,0,until),None) is None:
                restart.fail(ctx,"vine_score" if self.scoring else "timeout",frame=frame,
                             elapsed_ms=int(elapsed*1000),same_page=code=="vt_same")
        if not reading.same_scope(ctx,self.bound):
            incidents.signal(ctx,"blocked",pending=self.after_action)
            raise RuntimeError("等待新帧期间原窗口或操作已变化")

    def resumed(self,ctx,kind):
        """只在新牌面已核实、导航已发出或到达结算时报告恢复。kind 是对应的固定页面名。"""
        if kind=="牌桌":
            if self.table_noted:
                return
            if self.notice or self.seen:
                self.table_noted=True
                feedback.detail(ctx,"vt_table_ok")
        else:
            feedback.detail(ctx,"vt_end" if kind=="结算" else TURN_PAGES[kind])
        if "vt_slow" in self.seen or self.nav_notice:
            ctx.log("红藤已接上 · "+kind)


def _waiting_for_guide(ctx,page):
    """前一击必须是本局已核准并真实送达的教学关闭。孤立文字只能原地等，不能再次点。"""
    act=vars(ctx).get("_last_click")
    return bool(act and act.task==ctx.task_id=="vine" and act.phase=="vine_guide"
                and act.sent_at and not act.uncertain and act.before+1==ctx.delivered
                and ctx.same_window_after_shift(act.game,act.epoch) and _guide_tail(page))


def _turn_pair(ctx,waiting,kind,button,difficulty,switched,chapter,*,source_page=None,departed_round=None):
    """复核首帧的免费导航。返回新的帧、整页和按钮，缺证据时只等一次并返回空。"""
    # 重读时保留原档位和角色，不能借临时出现的入口换包厢。暗场会打断这一对连续帧。
    source=ctx._frame
    first_epoch=ctx.focus_epoch
    if source_page is None and source is not None:
        source_page=review_banner(vision.recognized(source),source)
    first_round=round_token(source_page) if source_page is not None else None
    fresh=observe(ctx)
    if fresh is None:
        waiting.retry(ctx,"vt_dark",turn=True)
        return None
    page=review_banner(vision.recognized(fresh),fresh)
    page.check_update()
    if ctx.focus_epoch!=first_epoch or vine_ui.guide_topic(page):
        waiting.retry(ctx,"vt_switch",turn=True)
        return None
    if _waiting_for_guide(ctx,page):
        waiting.retry(ctx,"vt_tail",turn=True)
        return None
    if page.blocking_notice():
        try:
            if vine_ui.teaching_step(page,fresh):
                waiting.retry(ctx,"vt_switch",turn=True)
                return None
        except vine_ui.Moving:
            waiting.retry(ctx,"vt_glint",turn=True)
            return None
        incidents.signal(ctx,"blocked",frame=fresh,expected="牌局")
        raise TablePrompt("红藤出现未确认的弹窗")
    try:
        observed={}
        match,again=_lobby(page,difficulty,switched=switched,frame=fresh,chapter=chapter,observed=observed)
        page=observed.get("page",page)
    except FadingGuide:
        waiting.retry(ctx,"vt_tail",turn=True)
        return None
    except (vine_ui.Moving,vision.TimedOverlay):
        match,again="等待",None
    # 例如底部继续字样从无到有、横幅直接转到商店、商店滑入后纵坐标变化。
    # 只要有一项不一致，两份落点都作废。新页面必须重新走入口、身份及费用检查。
    observed_round=round_token(page)
    if match==kind and first_round and observed_round and first_round!=observed_round:
        # 这里尚未输入，横幅切换不能证明局内错误。废弃这一对画面，重新走原手回执和本轮分流。
        incidents.signal(ctx,"unstable",frame=fresh,expected="牌局",pending=waiting.after_action)
        waiting.retry(ctx,"vt_switch",turn=True,reported=True)
        return None
    if departed_round and kind==match=="回合开始":
        # 有编号时复用两次实读。第一帧有、第二帧无也不能把原回合当成已推进。
        marker=observed_round or first_round
        if marker and not _after_store(departed_round,kind,marker[2:]):
            waiting.retry(ctx,"vt_same",turn=True)
            return None
    if match!=kind or not same_navigation(kind,button,again):
        evidence=dict(expected="牌局",title_found=match==kind,target_valid=bool(again))
        if button:
            evidence.update(first_x=button.x,first_y=button.y,first_score=round(button.confidence*1000))
            if again:
                evidence.update(next_x=again.x,next_y=again.y,offset_x=again.x-button.x,
                                offset_y=again.y-button.y,next_score=round(again.confidence*1000))
        incidents.signal(ctx,"unstable",frame=fresh,**evidence)
        code="vt_glint" if match=="等待" else "vt_switch" if match!=kind else "vt_position"
        waiting.retry(ctx,code,turn=True,reported=True)
        return None
    return fresh,page,again


def _press_guide(ctx,topic,button):
    """仅在原教学主题 topic 和关闭按钮 button 仍一致时点击一次。退出时撤销教学许可，无返回值。"""
    previous=ctx.phase
    ctx.phase="vine_guide"
    ctx._vine_guide_expected=(topic,button)
    try:
        click_result.once(ctx,button.x,button.y)
    finally:
        ctx._vine_guide_expected=None
        ctx.phase=previous

def _press_turn(ctx,frame,kind,button):
    """仅给本次免费换页绑定同一帧、类别和按钮，返回前撤销绑定。失焦或按下后不重放。"""
    if ctx._frame is not frame:
        raise screen_guard.NavChanged("红藤过场画面已切换，重新识别")
    ctx._vine_turn_round=round_token(review_banner(vision.recognized(frame),frame))
    ctx._vine_turn_target=(frame,kind,button)
    try:
        click_result.once(ctx,button.x,button.y)
    finally:
        if kind=="下一回合":
            ctx._vine_leave_review=None
        ctx._vine_turn_target=None
        ctx._vine_turn_round=None


def _missing_row(ctx,frame):
    """仅用于计分等待。原带看不到牌时，按整手识别器的两种顶边在全位移范围复找。"""
    if recog._bounds(recog._hand_band(frame)) is not None:
        return False
    # 与 hand_vision._read 的普通、抬起顶边一致。纸色阈值三通道相同，不依赖通道顺序。
    for baseline in (805,738):
        ctx.check()
        for view,dy in recog._planes(frame,baseline):
            if dy and recog._bounds(recog._hand_band(view)) is not None:
                return False
    return True


def _counted(old,current,action):
    """同轮的补牌和次数可能先于计分出现。出牌需分数上涨，弃牌需累计分不变。"""
    _,score,_,plays,disc,_=old
    if action=="play":
        return current[3:5]==(plays-1,disc) and current[1]>score
    return action=="discard" and current[3:5]==(plays,disc-1) and current[1]==score


def _advanced(old, current, action,*,same_faces=False):
    """提交后必须看到同回合对应次数减少或明确进入下一回合。分数跳动不允许重复提交。"""
    previous,score,target,_,_,cards=old
    now,new_score,new_target,_,_,new_cards=current
    if previous != now:
        i, n = map(int, previous.split("/"))
        j, m = map(int, now.split("/"))
        if action!="play" or n != m or j != i+1:
            raise table_fields.ConflictingTable("回合没有按顺序推进，未继续")
        return True
    if new_target != target or new_score < score:
        raise table_fields.ConflictingTable("同回合目标或分数发生异常变化，未继续")
    # 纯心同码另由调用方确认两次完整牌面，不能用换牌代替计分和次数回读。
    return _counted(old,current,action) and (new_cards!=cards or same_faces)


def _hand_transition(page,kind,last_hand,state,*,resumed):
    """未见下一手时只接原出牌的结果。真实失焦切断了到店的连续性，不能把一间店当作上手获胜。"""
    if not last_hand or state.get("last_action")!="play" or state.get("round")!=last_hand[0]:
        return False
    turn=last_hand[0]
    if kind=="下一回合":
        return not resumed and market._store_identity(page,state.get("chapter"),turn)
    if kind=="回合开始":
        i,total=map(int,turn.split("/"))
        expected=f"{i+1}/{total}"
        if resumed or i>=total:
            return False
    else:
        expected=turn
    # 胜利横幅与满回合分叉在左栏，统计页在房名后显示进度。相同数字的手牌数不能代替回合。
    seen=[]
    for label in page.labels:
        word=_text(label)
        match=re.fullmatch(r"回合:?([1-9][0-9]?/[1-9][0-9]?)",word)
        if kind=="结算" and not match and inside(label,(905,347,1154,406)):
            match=re.fullmatch(r"[一-鿿]{2,12}([1-9][0-9]?/[1-9][0-9]?)",word)
        if match:
            if match[1]!=expected:
                return False
            seen.append(label)
    if not resumed:
        return True
    return bool(len(seen)==1 and vision.PAGE_SCORE<seen[0].confidence<=1 and seen[0].bounds
                and (inside(seen[0],(364,542,530,613))
                     or kind=="结算" and inside(seen[0],(905,347,1154,406))))


def _confirm_action(ctx,frame,submitted,recovered):
    """核实名下最后一次送达。切回时仅在已复核原号和原手推进后承接结果，不延续输入资格。"""
    act=vars(ctx).get("_last_click")
    if (not click_result.returned(ctx,act) or not act.attempted or act.requested or act.finished
            or submitted is not None and (act is not submitted or act.phase!="vine_submit" or act.retries)
            or frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set()):
        clicks.failed(ctx,"receipt",frame=frame,pending=True)
        raise RuntimeError("原动作与本次送达记录不符，保留待核")
    if clicks.confirm(ctx,frame=frame):
        return
    # 公共 confirm 不跨真实失焦续签。切回只核原手或原导航的业务结果，绝不修改公共点击凭据。
    observation=vars(ctx).get("_click_observation")
    if not (recovered is act and observation and observation[0] is frame
            and observation[1:3]==(ctx.focus_epoch,ctx.delivered) and observation[3]>=act.sent_at
            and observation[4] is ctx.game and vars(ctx).get("vine_focus") is not None
            and ctx.vine_focus.game is ctx.game and not ctx.vine_focus.pending.is_set()):
        clicks.failed(ctx,"receipt",frame=frame,pending=True)
        raise RuntimeError("未核实原动作的本次回读，保留待核")


def run(ctx, *, difficulty=None,resume=False,tutorial_clues=False,build_deck=False,first_room=None):
    """仅本次明确点击开始的新局可交公共层。接手、继续和直接进入牌桌都没有退局资格。"""
    def play(opened):
        return _session(ctx,difficulty=DIFFICULTIES[opened.room.selected-1],
                        tutorial_clues=tutorial_clues,build_deck=build_deck,opened=opened)

    # 续局、重开和局内各段补读共用原局剩余时间，任务退出时撤销该限制。
    ctx._vine_deadline=reading.deadline(ctx,time.monotonic()+SESSION_SECONDS)
    try:
        result=_session(ctx,difficulty=difficulty,resume=resume,tutorial_clues=tutorial_clues,build_deck=build_deck,
                        first_room=first_room)
        if isinstance(result,round_restart.Opening):
            return round_restart.managed(ctx,result,play)
        return result
    finally:
        ctx.vine_focus=None
        ctx._vine_deadline=None


def _room_nav(ctx,kind,control,frame,chapter,difficulty,*,original=None):
    """选档允许申请普通补点。续局仅在临按明确未发时重验同一份原进度。"""
    if original is None:
        original=vine_ui.room(vision.recognized(frame),frame)
    def locate(current):
        latest=round_restart.same_room(current,original)
        if not latest or not latest.progress or latest.chapter!=chapter:
            return None
        ctx._vine_room_target=(chapter,latest.start,difficulty)
        return latest.start.x,latest.start.y
    def send(fresh,button):
        ctx._vine_room_target=(chapter,button,difficulty)
        try:
            click_result.once(ctx,button.x,button.y,pending=kind=="开始竞秘",
                              relocate=locate if kind=="开始竞秘" else None)
        finally:
            ctx._vine_room_target=None
        return True

    if kind=="开始竞秘":
        if not original or not original.progress or original.chapter!=chapter:
            raise RuntimeError("旧局角色或进度尚未核实，未继续")
        send(frame,control)
        return
    if not original or original.progress or (chapter and original.chapter!=chapter):
        raise RuntimeError("档位原页发生变化，未切换")
    chapter=original.chapter
    wanted=DIFFICULTIES.index(control.text.removeprefix("难度"))+1

    def inspect(fresh):
        page=vision.recognized(fresh).safe()
        if page.blocking_notice():
            raise TablePrompt("选档时出现未确认的提示")
        if not vine_ui.room_title(page) or vine_ui.guide_topic(page):
            return None
        view=vine_ui.room(page,fresh)
        if not view:
            return None
        if (view.progress or view.chapter!=chapter or view.total!=original.total
                or view.available!=original.available or view.cleared!=original.cleared
                or view.start.text!=original.start.text or wanted>view.available):
            raise RuntimeError("红藤选档时原角色、进度或可用行发生变化")
        try:
            if not vine_ui.same_observation("开始竞秘",original.start,view.start) or vine_ui.instruction(page):
                return None
        except vine_ui.Moving:
            return None
        if view.selected==wanted:
            return True
        if view.selected!=original.selected:
            return None
        # 同一帧已核过原档、进度、锁和目标行，临按仍由看护核身份并重算可见行内区。
        if vine_ui.wanted_room(difficulty,view)!=wanted:
            return None
        return Label(control.text,*view.row_point(wanted))

    click_result.ordinary(ctx,control,"select",inspect,send)


def _after_store(turn,view,seen):
    """离店后旧奖励和同轮牌桌不能清掉本店防重记录。无明示回合时不额外索要编号。"""
    if view=="胜利奖励":
        return False
    if not turn or not seen or view not in ("回合开始","牌桌"):
        return True
    index,total=map(int,turn.split("/"))
    return seen==f"{index+1}/{total}"


def _free_page(ctx,kind,button,difficulty,chapter,*,marker=None,can_dismiss=False,successor=None):
    """仅处理无消费导航。教学指定抬牌、出牌和局内付费不走此路径。"""
    # 原回合号来自已核实的一对观察帧。临按时若纯平移清空了旧帧，只能用新帧重定位。
    original=reading.scope(ctx)
    def inspect(fresh):
        # 商店有合法价签，交 _lobby 按原来的位置规则剔除。未知交易或弹窗仍由安全检查否决。
        page=review_banner(vision.recognized(fresh),fresh)
        page.check_update()
        try:
            # 图文教学和转花各有专属遮挡检查。未完成专页识别时不从底层牌桌获取动作。
            if kind in GUIDE_PAGES and _waiting_for_guide(ctx,page):
                return None
            if page.blocking_notice():
                if vine_ui.guide_topic(page):
                    if not vine_ui.guide(page,fresh):
                        return None
                elif not vine_ui.teaching_step(page,fresh):
                    raise TablePrompt("翻页出现未确认的提示")
            lesson=tutorial.prompt(page)
            if lesson:
                return True if vine_ui.lesson_item(page,fresh,lesson) else None
            # 胜利横幅还在淡出时货架会提前出现。两个界面叠在一起只能等待，
            # 既不把正常价签当作弹窗，也不拿底层商品当成购买或继续资格。
            if (kind=="胜利奖励" and page.has("购买") and page.has("桌边服务","知情者","火漆印章")
                    and page.has("胜利奖励","点击空白处继续","剩余出牌次数","额外线索","竞秘成功")):
                market._check_resources(page)
                return None
            observed={}
            view,control=_lobby(page,difficulty,frame=fresh,chapter=chapter,observed=observed)
            page=observed.get("page",page)
        except (vine_ui.Moving,vision.TimedOverlay):
            return None
        if view=="等待":
            return None
        if view==kind:
            if kind in TURN_PAGES:
                # 没有继续提示的旧版只重建明确未发的同页意图。发过之后不能用横幅文字申请补点。
                if not control:
                    return None
                if kind!="下一回合" and control.text==kind:
                    if (control.bounds and reading.same_scope(ctx,original) and click_result.unsent(ctx,original)
                            and marker==round_token(page)):
                        return control
                    return None
                if kind=="下一回合":
                    from modules.vine.strategy import holdings
                    if not market._store_identity(page,chapter,vars(ctx).get("vine_round")):
                        return None
                    if holdings.panel_visible(page):
                        # 临按后才出现详情，只有原离店确未发才交回商店处理。已发仍只查后继页。
                        if can_dismiss and reading.same_scope(ctx,original) and click_result.unsent(ctx,original):
                            return False
                        return None
                current=round_token(page)
                if marker and marker==current:
                    return control
                # 店面可能没有回合字样。只在原输入明确未发且同一原店重新读齐时重建意图。
                # 已发后没有原回合标志，绝不据此申请补点。
                if (kind=="下一回合" and not marker and not current
                        and reading.same_scope(ctx,original) and click_result.unsent(ctx,original)):
                    return control
                return None
            return control
        if kind=="下一回合" and view in ("胜利奖励","回合开始"):
            current=round_token(page)
            if not _after_store(ctx.vine_round,view,current[2:] if current else None):
                return None
        if view=="牌桌":
            try:
                turn=status(counters(page,fresh))[0]
                if kind=="下一回合" and not _after_store(ctx.vine_round,view,turn):
                    return None
            except table_fields.ConflictingTable as exc:
                incidents.signal(ctx,"unstable",frame=fresh,error=exc,pending=ctx.delivered!=original[4])
                return None
            except (ChangingTable,vine_ui.Moving):
                return None
            return True
        if view=="开始竞秘":
            room=observed.get("room")
            return True if room and (not chapter or room.chapter==chapter) else None
        # 仅转交已发送免费翻页后的商店或横幅首帧。发牌可能尚未齐整，不传递牌桌和交易回执。
        if (successor is not None and (kind,view) in (("胜利奖励","下一回合"),("下一回合","回合开始"))
                and ctx.delivered>original[4] and ctx.game is original[0] and ctx.focus_epoch==original[3]):
            successor.update(scope=reading.scope(ctx),frame=fresh,page=page,kind=view,button=control)
        if view in (*TURN_PAGES,*GUIDE_PAGES,"选择难度","结算","关卡说明") or view and view.startswith("教学"):
            return True
        return None

    def send(fresh,control):
        if kind in GUIDE_PAGES:
            _press_guide(ctx,GUIDE_PAGES[kind],control)
        elif kind in TURN_PAGES:
            _press_turn(ctx,fresh,kind,control)
            if kind=="胜利奖励":
                # 首次出现桌边服务时有淡入动画。等一次后才核实去向，期间不重复提交。
                ctx.wait(.43)
        else:
            click_result.once(ctx,control.x,control.y)
        return True

    action="next" if kind in TURN_PAGES else "open" if kind=="进入难度页" else "dismiss"
    # 公共层在确认补点时复核首击阶段。教学临时按钮仍只在 _press_guide 内有效。
    previous_phase=ctx.phase
    if kind in GUIDE_PAGES:
        ctx.phase="vine_guide"
    try:
        return click_result.ordinary(ctx,button,action,inspect,send,playing=kind in TURN_PAGES,control_kind=kind)
    finally:
        if kind in GUIDE_PAGES:
            ctx.phase=previous_phase


def _resume_build(ctx,state,shop,book,kind,progress,page,frame):
    """只在第一张真实牌桌或原店核对末行。先独立重建，原窗同号复核成功后一次交给本局。"""
    record=book.latest() if book is not None else None
    # 旧卡详情会盖住左列商品。先在商店阶段收起并核销，再用无遮挡的新帧核对原店图案。
    # 无候选时沿用现场接手，让普通选购在收起时一并记下当前旧卡，避免再点开一次。
    if kind=="下一回合" and record is not None:
        shop.dismiss_detail(ctx,page,frame,state)
    ctx.phase="vine_restore"
    profile=book.profile if book is not None else {}
    prior=resume_build.preceding_round(progress) if kind=="下一回合" else None
    chapter,tier=profile.get("chapter",0),profile.get("tier",0)
    turn=profile.get("round")
    different=(state["chapter"] and chapter and state["chapter"]!=chapter
               or state["tier"] and tier and state["tier"]!=tier)
    wrong_shop=progress and turn and turn not in (prior,"/".join(map(str,progress)))
    if kind=="下一回合" and not different and not wrong_shop and profile.get("pending_slots"):
        # 防重不依赖构筑恢复成功。缺失图案时只排除本排未清格，其他商品仍按本次画面选择。
        shop.pending_slots=profile["pending_slots"]
        slots="、".join(str(i+1) for i in sorted(shop.pending_slots))
        ctx.log(f"第{slots}格仅有预登记，未计入构筑，本排不重发这些格")
    if record is not None:
        candidate=market.Visit(shop.enabled)
        model=dict(state,knowers=[],levels={})
        try:
            if different:
                raise market.Mismatch("列表角色或包厢与记录不符")
            hand_record=isinstance(record,market.HandRecord)
            if kind=="下一回合":
                if hand_record:
                    # 末手已发送不等于已结算。只恢复上一手落盘前已经入账的部分。
                    if not progress or not tier or tier!=state["tier"]:
                        raise market.Mismatch("没有同档继续进度，不能把旧手牌套到商店")
                    candidate.recover_first_shop(ctx,model,record,prior)
                    turn=prior
                else:
                    if wrong_shop:
                        raise market.Mismatch("货架与继续进度不相邻")
                    candidate.restore(ctx,model,record,chapter=chapter)
            elif hand_record:
                candidate.restore(ctx,model,record,chapter=chapter,progress=progress)
            else:
                raise market.Mismatch("已离开原店，不把原店候选转作当前手牌")
            ctx.check()
            if book is not vars(ctx).get("vine_book") or not book.adopt(record):
                raise market.Mismatch("原窗口或候选已变化")
        except (market.Mismatch,ChangingTable,table_fields.ConflictingTable,vine_ui.Moving) as exc:
            incidents.signal(ctx,"vine_shop",error=exc,pending=False)
            ctx.log("构筑接手 · "+(str(exc) if isinstance(exc,market.Mismatch) else "局面未核准")+"，仅按现场识别")
        else:
            # 存档的 tier 已是策略编号。列表有实读时沿用本次确认的角色、档位与开关。
            if not state["chapter"]:
                gambit_rules.attach(model,chapter,tier,len(gambit_rules.ROUNDS))
            if turn:
                model["round"]=ctx.vine_round=turn
            if profile.get("recent"):
                model["recent_hands"]=profile["recent"]
            state.update(model)
            state.pop("from_lobby",None)
            ctx.vine_chapter_id,ctx.vine_tier_id=state["chapter"],state["tier"]
            candidate.blocked=False
            if not state["chapter"]:
                candidate.use_current(ctx,state)
            ctx.log(f"构筑接手 · 已核实{'商店' if turn else '牌桌'} · "
                    f"知情者 {len(state['knowers'])} 位 · 牌型升级 {len(state['levels'])} 种 · "
                    f"最近出牌 {len(state.get('recent_hands',()))} 手 · 余额和操作以当前画面为准")
            ctx.log("已核构筑 · "+("、".join(o.trait+o.name for o in candidate.bought) or "尚无商品")
                    +f" · 稳定结构 {growth.stacks(state)} 层 · 饱和集 {growth.stacks(state,growth.FULL)} 层")
            return candidate
    shop.use_current(ctx,state)
    shop.preview_round=prior
    return shop


def _session(ctx, *, difficulty=None,resume=False,tutorial_clues=False,build_deck=False,opened=None,first_room=None):
    """入口只返回本次开局凭证或普通接手结果。新局使用独立手牌、计时阶段和本局预算。"""
    if type(resume) is not bool or (resume and difficulty is not None):
        raise ValueError("接手当前牌局时不能更换包厢")
    if difficulty==vine_ui.ADVANCE:
        raise ValueError("自动推关须先从角色列表确定本局难度")
    if difficulty is not None and difficulty not in ROOM_CHOICES:
        raise ValueError("红藤难度仅支持最高已解锁、I 至 VIII 或当前")
    # 控制器可被复用，每次开始必须先清除上一局的胜利报告。
    ctx.vine_won_report=None
    vars(ctx).pop("_vine_terminal",None)
    # 教学指引与普通构筑分开记录，不能重发同一笔操作。
    clues=tutorial.Clues(tutorial_clues)
    shop=market.Visit(build_deck)
    state = {"knowers": [], "levels": {}, "seen": [],"resume_selection":resume,"check":ctx.check,"played":{}}
    def fallback():
        """本局首次遇到加速表索引不符时告知已改用逐手计算，避免重复刷日志。"""
        # hand_batch 在捕获 IndexError 时同步调用。每次原错都留证，降级说明每局只显示一次。
        incidents.signal(ctx,"exception",frame=ctx._frame,error=sys.exc_info()[1],expected="牌局")
        if not state.get("warned_slow"):
            state["warned_slow"]=True
            ctx.log("估分表需要校正，改用逐手计算，继续当前局")
    state["batch_warning"]=fallback
    # 进度从眼前角色页传入。单独接手不得沿用上一局的人物效果。
    gambit_rules.attach(state,0 if resume else vars(ctx).get("vine_chapter_id",0))
    ctx.vine_chapter_id=state["chapter"]
    ctx.vine_tier_id=0
    ctx.vine_round=""
    if build_deck:
        state["direction"]=vars(ctx).get("build_direction",direction.AUTO)
        direction.active(state)
        ctx.log(f"普通局构筑 · {state['direction']} · 新开与接手均按当前货架、槽位和局内线索择优选购")
    # 进度只含策略数据，没有输入或授权。新局和接手均读取本次运行的构筑开关。
    book=vars(ctx).get("vine_book")
    # 两条接手路径只核对一次。列表、横幅和过场都不能拿来验证手牌，也不延迟到购物后再套用旧档。
    restore_pending=build_deck and resume
    progress=None
    # 存档用于恢复已知加成，不是普通构筑的购买许可。只用本局线索，不承接局外奖励。
    if resume:
        ctx.auto_monthly=False
        # 不构筑的普通接手也可能正展开详情。允许原店收起遮挡，选购仍由 enabled 独立禁止。
        shop.blocked=build_deck or tutorial_clues
    recog.LAST_N[0] = None
    previous = last_hand = None
    repeated=None
    waiting=_RoundWait()
    started=resume or opened is not None
    if opened is not None:
        room=opened.room
        gambit_rules.attach(state,room.chapter,room.selected,room.total)
        ctx.vine_chapter_id=room.chapter
        ctx.vine_tier_id=state["tier"]
        opened.strategy_tier=state["tier"]
        opened.shop=shop
        opened.clues=clues
        shop.blocked=False
        previous="开始竞秘"
        waiting.reset(previous)
    switched=character=False
    saw_progress=resume
    ctx.phase="vine_hand" if started else "vine_select"
    # 入口及开局不从切回取得权限。进入普通局后只挂接本次玩家选择的等待器。
    ctx.vine_focus=None
    focus_bound=False
    checkpoint=must_match=navigating=None
    check_store=teaching=False
    # 只记本次离店时已经实读的轮次。新手算牌会更新 ctx.vine_round，不能回头拿它当原店。
    departed_round=None
    # 正常十二回合实测在第十回合就会用完旧的 420 帧。观察次数不能代替真实等待时长。
    deadline=reading.deadline(ctx,opened.deadline if opened is not None else None)
    # 只有新鲜回读可核销。单次出牌、续局和教学提交没有重发权限。
    pending_action=previous if opened is not None and not opened.entered else None
    pending_hand=False
    submitted=None
    recovered=False
    arrival=None
    while time.monotonic()<deadline:
        try:
            turn_read,arrival=arrival,None
            ctx.check()
            if started and not focus_bound:
                focus_bound=True
                if not tutorial_clues and vars(ctx).get("vine_focus_requested"):
                    ctx.vine_focus=vine_focus.bind_table(ctx)
            if check_store:
                # 先核实原交易，决不能在购买或换货回执到达前重新挑选。
                shop.after_focus(ctx,state)
                check_store=False
                previous="构筑"
                waiting.reset(previous,state.get("last_action"))
                continue
            # 商店与教学在原页同步核账。此处仍有待核记录就不得继续牌桌输入。
            if shop.pending is not None or clues.pending is not None or clicks.pending_store(ctx):
                clicks.failed(ctx,"receipt",pending=True)
                restart.fail(ctx,"receipt",pending=True)
            # 只过滤截图器明确报告的暗帧。F9、窗口归属、月卡、账目和其他异常仍由各自的保护处理。
            # 买入、换货、出售的回执已包含下一排实际货架。只复用原订单结清时的当前帧。
            settled=shop.take_receipt_frame(ctx) if previous=="构筑" and not waiting.retries else None
            frame=settled
            if first_room is not None:
                # 普通新局的大厅末帧只交接给选档首读，原大厅阶段已结束。临按仍核当前完整列表。
                image,source=first_room
                first_room=None
                now=reading.scope(ctx)
                if (not started and not waiting.retries and now[2]=="vine_select" and image is ctx._frame
                        and image is not None and now[0] is source[0] and now[1]==source[1]
                        and now[3:]==source[3:] and ctx.focus_epoch==ctx.frame_epoch and not ctx.focus_pending.is_set()
                        and vision.frame_page(image) is not None):
                    frame=image
            # 免费翻页只传一次已确认的后继页。原帧、任务或窗口变化就沿用常规读图。
            if turn_read:
                bound=turn_read["scope"]
                if (not waiting.retries and ctx._frame is turn_read["frame"] and ctx.game is bound[0]
                        and ctx.frame_epoch==ctx.focus_epoch==bound[3] and reading.same_scope(ctx,bound)
                        and vision.frame_page(ctx._frame) is not None):
                    frame=turn_read["frame"]
                else:
                    turn_read=None
            if frame is None:
                frame=waiting.observe(ctx)
            if frame is None:
                repeated=None
                waiting.retry(ctx,"vt_dark")
                continue
            source_epoch=ctx.frame_epoch
            observation=reading.scope(ctx)
            page=turn_read["page"] if turn_read else review_banner(vision.recognized(frame),frame)
            if (opened is not None and opened.entered and vine_ui.room_title(page)
                    and not page.blocking_notice() and vine_ui.room(page,frame)):
                # 局内已核实后又回关卡页，先报出原帧。只有退出回读可以继续识别列表。
                if pending_action:
                    clicks.failed(ctx,"wrong_view",frame=frame,pending=True)
                restart.fail(ctx,"wrong_view",frame=frame,expected="牌局",observed="关卡列表")
            if previous in GUIDE_PAGES and _waiting_for_guide(ctx,page):
                repeated=None
                waiting.retry(ctx,"vt_tail",turn=started)
                continue
            if pending_hand and tutorial.prompt(page):
                clicks.failed(ctx,"wrong_view",frame=frame,pending=True)
                restart.fail(ctx,"wrong_view",frame=frame,pending=True,expected="牌局")
            if pending_action and not pending_hand and clues.enabled and (lesson:=tutorial.prompt(page)):
                # 教学提示的单个动词不能充当上一步回执，须核对当回合的实际教学商品。
                try:
                    ready=vine_ui.lesson_item(page,frame,lesson)
                except vine_ui.Moving:
                    ready=None
                if not ready:
                    waiting.retry(ctx,"vt_glint",turn=True)
                    continue
                _confirm_action(ctx,frame,submitted,recovered)
                pending_action=None
                recovered=False
            if started and clues.step(ctx,page,frame,state):
                previous="教学·临时线索"
                waiting.reset(previous,state.get("last_action"))
                state["resume_selection"]=False
                continue
            # 牌桌与上一步的遮罩淡出时会同时留下两套文字。仅等待完整的新帧，绝不向过渡页补点。
            why=None
            observed={}
            banner_ready=False
            try:
                if turn_read:
                    kind,button=turn_read["kind"],turn_read["button"]
                    # 离店的回执已排除原回合、教学和弹窗。只复用本次「回合开始」横幅，
                    # 按下前 _vine_turn 仍在新帧核对同一控件与回合，失效走原重定位。
                    banner_ready=(kind=="回合开始" and previous=="下一回合" and button is not None
                                  and not pending_action and not pending_hand and not tutorial_clues
                                  and frame is ctx._frame and reading.same_scope(ctx,observation)
                                  and not vine_ui.guide_topic(page))
                    turn_read=None
                else:
                    kind,button=_lobby(page,difficulty,switched=switched,frame=frame,
                                       chapter=state["chapter"],observed=observed)
                    page=observed.get("page",page)
            except FadingGuide:
                waiting.retry(ctx,"vt_tail",turn=started)
                continue
            except (vine_ui.Moving,vision.TimedOverlay) as exc:
                incidents.signal(ctx,"read",frame=frame,error=exc,pending=bool(pending_action))
                repeated=None
                waiting.retry(ctx,"vt_glint",turn=started,reported=True)
                continue
            if kind!="等待":
                teaching=kind in GUIDE_PAGES or kind.startswith("教学")
            if kind!="牌桌":
                repeated=None
            # 牌桌上方的活动、确认框或付费提示优先。不能透过遮罩恢复旧操作。
            if (started or kind in TURN_PAGES) and kind in (*TURN_PAGES,"等待","牌桌") and page.blocking_notice():
                # 难度说明有自己的“确定”。读到专用教程标题但正文未齐时仍应只等新图，不能误判为普通弹窗。
                if kind!="等待" or not vine_ui.guide_topic(page):
                    incidents.signal(ctx,"blocked",frame=frame,expected="牌局")
                    raise TablePrompt("红藤出现未确认的弹窗")
            if not started and kind=="开始竞秘" and button and button.text=="继续游戏":
                saw_progress=True
                # 首帧识别出旧局就收紧许可，不等确认点击。之后即使换日、切窗或转入下一关也不放开。
                ctx.auto_monthly=False
                shop.blocked=True
            if (state.get("selecting") or must_match is not None) and kind not in ("等待","牌桌"):
                restart.fail(ctx,"wrong_view",frame=frame,expected="牌局")
            if pending_hand and kind in (*TURN_PAGES,"结算") and not _hand_transition(
                    page,kind,last_hand,state,resumed=recovered):
                # 弃牌只能等同回合补牌。失焦后直接出现商店、另一轮或无回合的终页均不能核销原手。
                clicks.failed(ctx,"vine_score",frame=frame,pending=True,expected="牌局")
                waiting.retry(ctx,"vt_before",turn=True)
                continue
            # 免费说明可能夹在离店和发牌之间。旧货架与上轮奖励回闪不核销教学，也不重置补读次数。
            if departed_round is not None and kind in ("下一回合","胜利奖励"):
                waiting.retry(ctx,"vt_same",turn=True)
                continue
            # 仍在刚结清的原店时，货架已经由本笔交易核验。不要再当作第一次进入商店。
            # 过场、首次到店、换回合与恢复仍按各自流程确认。下一笔临按前仍须独立取新图。
            same_shop=(kind=="下一回合" and frame is settled and settled is ctx._frame
                       and not pending_action and not pending_hand and not tutorial_clues
                       and not ctx.focus_pending.is_set() and ctx.frame_epoch==ctx.focus_epoch
                       and reading.same_scope(ctx,observation) and not vine_ui.guide_topic(page))
            if kind in TURN_PAGES and kind!=previous and not (same_shop or banner_ready):
                pair=_turn_pair(ctx,waiting,kind,button,difficulty,switched,state["chapter"],
                                source_page=page,departed_round=departed_round)
                if pair is None:
                    continue
                frame,page,button=pair
                if pending_hand and not _hand_transition(page,kind,last_hand,state,resumed=recovered):
                    clicks.failed(ctx,"vine_score",frame=frame,pending=True,expected="牌局")
                    waiting.retry(ctx,"vt_before",turn=True)
                    continue
                # 当前阶段已取得完整双帧，后续商店和翻页有各自的核验，不能沿用上一阶段的补读绑定。
                waiting.bound=None
                waiting.retries=0
            if kind=="结算":
                # 先核本帧、原局和未结动作。单个胜负词不能清手牌待核，也不能作废旧店记录。
                result=observed.get("terminal")
                ctx.check()
                if (not result or frame is not ctx._frame or source_epoch!=ctx.focus_epoch
                        or ctx.frame_epoch!=source_epoch):
                    waiting.retry(ctx,"vt_before",turn=started)
                    continue
                if (not reading.same_scope(ctx,observation) or book is not vars(ctx).get("vine_book")
                        or getattr(book,"change_pending",False) or shop.pending is not None or clues.pending is not None
                        or vars(ctx).get("_payment") or vars(ctx).get("_reward_quote") or vars(ctx).get("cost_token")
                        or ctx.ledger and ctx.ledger.pending() or getattr(ctx.run_record,"pending",None)
                        or pending_action=="开始竞秘" or opened and opened.submission_pending!=pending_hand):
                    clicks.failed(ctx,"receipt",frame=frame,pending=True)
                    raise RuntimeError("结算与原牌局或在途记录不符，保留原记录")
                if pending_action:
                    _confirm_action(ctx,frame,submitted,recovered)
                if opened is not None:
                    opened.submission_pending=False
                    opened.finished=True
                pending_hand=False
                pending_action=None
                # 接手时未验证的存档可能来自别局。只结束本实例已采纳或本局实际写入的记录。
                if book is not None and book.last is not None and not book.end():
                    clicks.failed(ctx,"receipt",frame=frame,pending=True)
                    raise RuntimeError("本局结束记录未能回读，未继续结算")
                waiting.resumed(ctx,kind)
                ctx.phase="vine_result"
                layout,summary=result
                # 仅交接当前任务的终页类型和已读内容，不携带操作、坐标或领取资格。
                ctx._vine_terminal=(reading.scope(ctx),layout,summary)
                if layout=="分叉":
                    return summary
                if layout=="统计" and last_hand and state.get("last_action")=="play" and summary.startswith("竞秘成功"):
                    ctx.vine_won_report=summary
                # 报价、已领取展示不产生本笔实收或收费许可。推关另由本帧专用控件和看护出证。
                return summary+" · 已停在"+layout+"页，本次未领取奖励"
            if pending_action and kind not in ("等待","牌桌",pending_action):
                if pending_hand and kind not in TURN_PAGES:
                    clicks.failed(ctx,"wrong_view",frame=frame,pending=True)
                    restart.fail(ctx,"wrong_view",frame=frame,expected="牌局",pending=True)
                if kind in TURN_PAGES or kind in GUIDE_PAGES or kind.startswith("教学"):
                    _confirm_action(ctx,frame,submitted,recovered)
                    submitted=None
                    recovered=False
                    if state.pop("leaving_store",False):
                        shop.leave()
                    if pending_hand and opened is not None:
                        opened.submission_pending=False
                    pending_hand=False
                    pending_action=None
            if kind in TURN_PAGES and kind==previous:
                waiting.retry(ctx,"vt_same",turn=True)
                continue
            if kind=="下一回合":
                ctx.phase="vine_shop"
            elif kind=="胜利奖励":
                ctx.phase="vine_score"
            elif kind=="回合开始":
                ctx.phase="vine_hand"
            if restore_pending and kind in ("牌桌","下一回合"):
                # 记下读档前本步的归属。不同阶段取得的上一张图不签发新输入。
                before_restore=reading.scope(ctx)
                try:
                    shop=_resume_build(ctx,state,shop,book,kind,progress,page,frame)
                finally:
                    ctx.phase="vine_shop" if kind=="下一回合" else "vine_hand"
                restore_pending=False
                # 只在实际读档核验换过帧或绑定失效时重取；无档、未启用等现场接手沿用当前实读。
                if (ctx._frame is not frame or source_epoch!=ctx.focus_epoch
                        or not reading.same_scope(ctx,before_restore)):
                    waiting.reset(previous)
                    continue
            # 回合过关通常先到商店，下一轮购买前就要把上一手的成长计入已持有的知情者。
            if last_hand and kind in ("下一回合","回合开始"):
                growth.commit(state)
                # 轮末没有同轮分差，只推进确定的次数，不从胜负推断实际得分。
                for note in bonus_rules.commit(state,won=True):
                    ctx.log("成长到账 · "+note)
            # 普通局统一按当前可见货架择优购买。教学引导由专用流程处理。
            if (kind=="下一回合" and started and previous!="下一回合" and not clues.spent
                    and shop.purchase(ctx,page,frame,state)):
                previous="构筑"
                waiting.reset(previous,state.get("last_action"))
                state["resume_selection"]=False
                continue

            if kind == "牌桌":
                dealing=False
                score_advanced=False
                missing=None
                try:
                    # 胜利淡出时次数会先消失。先看已经送达的同回合分数，达到原目标后仅等
                    # 正式的回合或结算界面，不再为了已经不需要的牌数反复报告“计分未推进”。
                    if (pending_hand and last_hand and waiting.scoring
                            and round_token(page)=="回合"+last_hand[0]):
                        try:
                            points,goal=table_fields.scores(page)
                        except table_fields.ConflictingTable:
                            raise
                        except ChangingTable:
                            pass
                        else:
                            if points>=goal and goal==last_hand[2]:
                                raise table_fields.Settling("当前回合实得已过线，等待结算横幅")
                            # 实测 1722/2200 时只剩四张，补牌和次数尚未显示。分数上涨仅用来等动画。
                            score_advanced=goal==last_hand[2] and points>last_hand[1]
                    page=counters(page,frame)
                    now = status(page)
                    if departed_round is not None and not _after_store(departed_round,kind,now[0]):
                        raise table_fields.Settling("离店后仍是原回合，等待本轮发牌")
                    if (resume and not state.get("resume_cursor_checked") and not pending_hand
                            and ctx.task_id=="vine" and not state.get("selecting")):
                        state["resume_cursor_checked"]=True
                        if ctx.clear_table_pointer(frame):
                            continue
                    # 实拍已计入 144 分且出牌 4→3 时，补牌只发到第 3 张，右下已经写着 8/8。
                    # 同轮、同目标且对应次数恰好减一，才把这段缺牌视为过场。没有完整新手仍不核销。
                    if pending_hand and last_hand and now[0]==last_hand[0] and now[2]==last_hand[2]:
                        dealing=_counted(last_hand,now,state.get("last_action"))
                        # 弃牌后先飞走旧牌，次数稍后才更新。原字段仍未动时只等发牌，不把飞牌误作鼠标遮挡。
                        # 这个短窗口只决定是否等新帧，真正提交结果仍由 _advanced 确认。
                        if (not dealing and state.get("last_action")=="discard" and now[:5]==last_hand[:5]
                                and submitted is not None and submitted is vars(ctx).get("_last_click")
                                and click_result.returned(ctx,submitted) and time.monotonic()-waiting.since<2.6):
                            dealing=True
                    try:
                        try:
                            current_cards=hand(frame,pure=True) if state.get("pure") else hand(frame)
                        except ChangingTable:
                            # 接手的第一手未必有同码牌，后续首次出现时也须核角色或两角及完整牌列。
                            if not resume or pending_hand and not dealing:
                                raise
                            current_cards=resume_hand(page,frame,state)
                            if not current_cards:
                                raise
                    except ChangingTable as hand_error:
                        # 每个已发动作最多为残留悬停移开一次，重新观察当前牌桌，不能借此重发。
                        attempt=(ctx.focus_epoch,ctx.delivered)
                        scoring=pending_hand and waiting.scoring and time.monotonic()-waiting.since<7.5
                        if scoring and not score_advanced and not dealing:
                            missing=_missing_row(ctx,frame)
                            scoring=missing
                        if ctx.task_id=="vine" and not dealing and not scoring and state.get("hand_park")!=attempt:
                            incidents.signal(ctx,"read",frame=frame,error=hand_error,pending=pending_hand,expected="牌局")
                            if "hand_issue" not in waiting.seen:
                                waiting.seen.add("hand_issue")
                                mode="两色" if state.get("pure") else "普通" if state.get("chapter") else "角色未核"
                                ctx.log(f"手牌补读 · {mode} · {hand_error}")
                            if not ctx.clear_table_pointer(frame):
                                raise
                            state["hand_park"]=attempt
                            continue
                        raise
                    _hand_count(page,current_cards)
                    dealing=False
                    if opened is not None and not opened.entered and not opened.revoked:
                        # 首次完整牌面只给一次认领机会，不在后续回合补认旧局。
                        if opened.first_hand(ctx,now,current_cards):
                            opened.entered=True
                        else:
                            opened.revoked=True
                    # 待核动作留到同手推进与归焦检查之后统一清理。否则切回直接到手牌会漏掉 shop.leave。
                    # 归焦后只承认同一手牌。已送达出牌走下方 _advanced，选牌中断由 play 重算并逐项核对。
                    faces,raised=signature(current_cards)
                    stamp=(now,tuple(faces),frozenset(raised))
                    if must_match is not None and stamp!=must_match:
                        # 返回面板时可能尚在收起。只等原手，不把切回后另一组选择当作新的接手意图。
                        incidents.signal(ctx,"wrong_view",frame=frame,expected="牌局")
                        repeated=None
                        waiting.retry(ctx,"vt_before",turn=True,reported=True)
                        continue
                    must_match=None
                    if not pending_hand:
                        checkpoint=stamp
                    current=(*now,tuple(faces))
                    if pending_hand and recovered and (last_hand[0]!=now[0] or raised
                            or state["last_action"]!="play" and now[1]!=last_hand[1]):
                        clicks.failed(ctx,"wrong_view",frame=frame,pending=True,expected="牌局")
                        waiting.retry(ctx,"vt_before",turn=True)
                        continue
                    if pending_hand and raised:
                        # 已交出的牌还没落下，不能将抬牌残影作为下一手或成长回执。
                        raise table_fields.Settling("原手仍在收牌，等待补牌结束")
                    # 同轮目标变化、累计分倒退或弃牌后涨分，先保留这张原图，再核对原手。
                    if (pending_hand and last_hand and current[0]==last_hand[0]
                            and (current[2]!=last_hand[2] or current[1]<last_hand[1]
                                 or state["last_action"]=="discard" and current[1]!=last_hand[1])):
                        clicks.failed(ctx,"vine_score",frame=frame,pending=True,expected="牌局")
                        repeated=None
                        if not waiting.retries:
                            ctx.log(f"同轮比分需要补读 · 原 {last_hand[1]}/{last_hand[2]} · "
                                    f"本帧 {current[1]}/{current[2]} · 保留提交回执，不重复出牌")
                        waiting.retry(ctx,"vt_table",turn=True,reported=True)
                        continue
                    # 同轮累计分有一次 5、3 疑似混读，前后两手分差各偏 2000。
                    # 仅当完整新手已发、预计累计与实读恰差一个形近数字时即时重看一次。
                    # 预估只触发补读，新图仍不同就按新图继续，不能据此改分、阻断或重复提交。
                    if (pending_hand and last_hand and current[0]==last_hand[0]
                            and state.get("last_action")=="play" and state.get("estimate")
                            and "score_digits" not in waiting.seen and current[1]>last_hand[1]
                            and current[3:5]==(last_hand[3]-1,last_hand[4])):
                        seen=str(current[1])
                        predicted=str(last_hand[1]+state["estimate"])
                        if len(seen)==len(predicted) and [(a,b) for a,b in zip(seen,predicted) if a!=b] in (
                                [("5","3")],[("3","5")]):
                            waiting.seen.add("score_digits")
                            incidents.signal(ctx,"unstable",frame=frame,expected="牌局",pending=True)
                            ctx.log(f"同轮比分需要补读 · 累计实读 {seen}，预计 {predicted}，形近数字只复查一次")
                            ctx.check()
                            continue
                    same_faces=False
                    if (last_hand and not state.get("selecting") and state.get("pure") and last_hand[0]==current[0] and last_hand[-1]==current[-1]
                            and not raised
                            and _advanced(last_hand,current,state["last_action"],same_faces=True)):
                        # 相同牌面还要连续看到两次新次数，切窗和任何暗场、残影都打断计数。
                        key=(ctx.focus_epoch,ctx.delivered,current)
                        if repeated is None:
                            # 第五轮补读同样有一次相邻确认机会，不能把该帧当成第六轮重试。
                            repeated=key
                            ctx.wait(.065)
                            continue
                        same_faces=repeated==key
                        repeated=None
                    else:
                        repeated=None
                    if last_hand and not state.get("selecting") and not _advanced(last_hand,current,state["last_action"],same_faces=same_faces):
                        kind,why="等待","vt_same"
                except table_fields.Settling:
                    repeated=None
                    kind,why="等待","vt_same"
                except table_fields.ConflictingTable as exc:
                    # 此处尚在只读，冲突帧既不核销上手，也不直接认定原局必须重开。
                    repeated=None
                    if pending_action:
                        clicks.failed(ctx,"vine_score",frame=frame,error=exc,pending=True)
                    else:
                        incidents.signal(ctx,"unstable",frame=frame,error=exc,expected="牌局")
                    waiting.retry(ctx,"vt_table",turn=True,reported=True)
                    continue
                except (ChangingTable,vine_ui.Moving):
                    repeated=None
                    # 实测最后一手已经 5226/4500，牌列先收走，比分或次数短暂缺字。
                    # 只在本手提交已松开、仍属原轮的过场复用计分观察时限，不按旧按钮，也不认定胜利。
                    active_score=(pending_hand and last_hand and waiting.scoring
                                  and submitted is vars(ctx).get("_last_click") and click_result.returned(ctx,submitted)
                                  and state.get("last_action")=="play"
                                  and round_token(page) in (None,"回合"+last_hand[0])
                                  and (dealing or score_advanced and time.monotonic()-waiting.since<7.5
                                       or (missing if missing is not None else _missing_row(ctx,frame))))
                    active_deal=active_score or (dealing and time.monotonic()-waiting.since<7.5)
                    if active_score and "settling" not in waiting.seen:
                        waiting.seen.add("settling")
                        ctx.log("本手已计分，等补牌和剩余次数显示" if score_advanced
                                else "本手已提交，正在计分或收牌，等新手牌或胜负页")
                    kind,why="等待","vt_same" if active_deal else "vt_table"
            if kind=="等待" or (kind==previous and kind!="牌桌"):
                waiting.retry(ctx,why,turn=why=="vt_table" and started)
                continue
            if difficulty is not None and not started and kind not in ("进入难度页", "包厢说明","关卡说明", "选择难度", "开始竞秘"):
                incidents.signal(ctx,"wrong_view",frame=frame,expected="关卡列表")
                raise RuntimeError("已在局内，不能更换难度。继续当前牌桌时请选择当前")
            if kind == "牌桌":
                try:
                    if pending_action:
                        _confirm_action(ctx,frame,submitted,recovered)
                        submitted=None
                        recovered=False
                        if state.pop("leaving_store",False):
                            shop.leave()
                        pending_action=None
                        if pending_hand and opened is not None:
                            opened.submission_pending=False
                        pending_hand=False
                    if not state.get("pure") and current_cards[0].get("pure"):
                        # 原手、预选和上次送达已核清。仅启用两色同码规则，不补写角色、档位或重开资格。
                        state["pure"]=True
                        ctx.log("接手牌桌 · 两色同码实体牌及手牌张数已核实，按实际牌位继续")
                    departed_round=None
                    checkpoint=stamp
                    waiting.resumed(ctx,kind)
                    # 先证实上一手推进，再从计分切回牌桌。未变的分数不能触发倍速或新手操作。
                    ctx.phase="vine_hand"
                    if waiting.retries:
                        waiting.bound=reading.scope(ctx)
                    if vine_speed.ensure(ctx,page,frame):
                        waiting.reset(previous,state.get("last_action"))
                        continue
                    # 直接接手和从同档“继续游戏”进入的旧局都可能只剩现场构筑。只在首次真实牌桌补查等级。
                    # 不借查阅提交或撤销旧选择，返回后重读同一手的出弃、分数与已抬牌。
                    if ((resume or progress is not None) and shop.live_only and state.get("live_shop") and not ctx.paid
                            and ctx.task_id=="vine" and not state.get("selecting")
                            and not state.get("levels_reviewed") and not clues.spent):
                        from modules.vine.strategy import level_panel
                        state["levels_reviewed"]=True
                        visited=level_panel.recover(ctx,frame,now,state)
                        if visited or ctx._frame is not frame:
                            # 面板只回读了回合和次数。还须用下一张实图核对原牌序与玩家的预选位置。
                            must_match=stamp
                            waiting.reset(previous,state.get("last_action"))
                            continue
                    delta=None
                    if (last_hand and last_hand[0]==now[0] and state.get("last_action")=="play"
                            and state.get("estimate") is not None):
                        # 只读同回合已推进的真实分数，结算横幅或下一回合不能被当作这手的实得分。
                        delta=now[1]-last_hand[1]
                        expected=state.pop("estimate")
                        if delta==expected and state.get("estimate_kind"):
                            ctx.log(f"实得分差 · {state['estimate_kind']} · {delta} 分，符合估分")
                        if delta!=expected:
                            ratio=resume_build.score_reference(last_hand[:5],now,state.get("estimate_kind"),expected)
                            note=f" · 仅上手实得为估分的 {ratio:.2f} 倍" if ratio and shop.live_only else ""
                            ctx.log(f"上手实得 {delta}，模型估分 {expected}，本手按画面分数重算"+note)
                    # 中断后按实际牌桌更新已核实的加成。能否选购另看当前货架和构筑开关。
                    # 这里只能到达已通过 _advanced 的新手牌，重复过场或同一帧不重复记账。
                    if not state.get("selecting"):
                        # 切回时先让 play 对照原手，不能将尚未通过核对的局面覆盖到上一次存档。
                        growth.commit(state)
                        advanced_round=bool(last_hand and now[0]!=last_hand[0] and state.get("last_action")=="play")
                        for note in bonus_rules.commit(state,delta,won=advanced_round):
                            ctx.log("成长到账 · "+note)
                        shop.save_hand(ctx,page,now,current_cards,frame,stacks=growth.stacks(state),
                                       saturated=growth.stacks(state,growth.FULL),prior_slots=state.get("prior_slots",0),
                                       bonus=bonus_rules.snapshot(state),recent=state.get("recent_hands",()))
                    ctx.phase="vine_submit"
                    baseline=reading.scope(ctx)
                    prior=vars(ctx).get("_last_click")
                    untouched=not raised and not state.get("selecting") and not (
                        opened is not None and opened.submission_pending)
                    if opened is not None:
                        opened.submission_pending=True
                    try:
                        last_hand=play(ctx,frame,page,state,original=current_cards,reading=now)
                    except UnsentHand as exc:
                        # 未选第一张且没有在途手势才可撤销临时方案。复焦接续、已有抬牌或未知送达保持封锁。
                        ctx.check()
                        plan=state.get("selecting")
                        current=vars(ctx).get("_last_click")
                        rejected=(current and current.phase=="vine_submit" and current.task==ctx.task_id
                                  and current.before==baseline[4] and not current.attempted
                                  and not current.sent_at and not current.uncertain)
                        if (not untouched or not plan or plan[-1] or ctx._committing or ctx._watch.held.active
                                or ctx._watch.release_error is not None or current is not prior and not rejected
                                or not click_result.unsent(ctx,baseline)):
                            raise
                        incidents.signal(ctx,"unstable",frame=ctx._frame,error=exc,pending=False,sent_count=0)
                        state.pop("selecting",None)
                        state.pop("held_claim",None)
                        if opened is not None:
                            opened.submission_pending=False
                        ctx.phase="vine_hand"
                        # 仅更换当前阶段的只读绑定，不能重置次数或延长原时限。
                        if waiting.retries:
                            waiting.bound=reading.scope(ctx)
                        waiting.retry(ctx,"vt_before",turn=True,reported=True)
                        continue
                    submitted=vars(ctx).get("_last_click")
                    if not submitted or submitted.phase!="vine_submit" or not click_result.returned(ctx,submitted):
                        clicks.failed(ctx,"receipt",pending=True)
                        raise RuntimeError("未确认本手唯一送达及松键，保留待核")
                    pending_action=kind
                    pending_hand=True
                    repeated=None
                    ctx.phase="vine_score" if state.get("last_action")=="play" else "vine_hand"
                    feedback.detail(ctx,"vt_play" if state.get("last_action")=="play" else "vt_drop")
                except (UnsentHand,ChangingTable,table_fields.ConflictingTable,vine_ui.Moving) as exc:
                    # 动画观察已经结束。执行阶段失配即作废本手，禁止重算、补牌或代弃。
                    clicks.failed(ctx,"vine",error=exc,pending=True)
                    restart.fail(ctx,"vine",error=exc,action="交互")
                started = True
            else:
                # 难度图文说明也可能在首次发牌后出现。完整教程可按本页的唯一按钮关闭，重开入口仍拒绝。
                # 重启客户端后可能停在带“当前进度”的列表。接手只接受所见原档的继续，绝不选档、开新局或结算。
                if (resume and started and previous is None and last_hand is None and pending_action is None
                        and kind=="开始竞秘" and button and button.text=="继续游戏"
                        and observed.get("room") and observed["room"].progress):
                    ctx.phase="vine_select"
                elif kind in ("开始竞秘","选择难度","进入难度页","关卡说明") and started:
                    if opened is not None and not opened.entered and kind=="开始竞秘":
                        waiting.retry(ctx,"vt_same")
                        continue
                    if resume:
                        raise RuntimeError("仅能接手局内牌桌，未发起新局")
                    restart.fail(ctx,"wrong_view",frame=frame,expected="牌局",observed="关卡列表")
                if (kind == "选择难度" and switched) or (kind == "进入难度页" and character):
                    incidents.signal(ctx,"same_page",frame=frame,same_page=True)
                    raise RuntimeError("入口或难度没有确认变化，不重复点击")
                # 已在最高包厢时没有切换动作，也要把首次确认的具体档位固定下来。按钮扫光后只重看这档。
                if kind=="选择难度" and not state["chapter"]:
                    selected_room=observed.get("room")
                    if not selected_room or selected_room.progress:
                        waiting.retry(ctx,"vt_before")
                        continue
                    gambit_rules.attach(state,selected_room.chapter)
                    ctx.vine_chapter_id=selected_room.chapter
                if kind=="开始竞秘":
                    chosen=observed.get("room")
                    if not chosen:
                        waiting.retry(ctx,"vt_glint")
                        continue
                    if difficulty in (None,vine_ui.HIGHEST):
                        difficulty=DIFFICULTIES[chosen.selected-1]
                    # 优先使用本张列表实际确认的编号。下一帧及最终按下仍与这一角色绑定。
                    gambit_rules.attach(state,chosen.chapter,chosen.selected,chosen.total)
                    ctx.vine_chapter_id=chosen.chapter
                    ctx.vine_tier_id=state["tier"]
                # 回合导航已经确认，原店回执只供同店选购。其余入口和教学仍须分别确认。
                if kind in TURN_PAGES:
                    verify,again=frame,button
                    # 选购模块可能为价签另取过图。只能用当前帧重新核实同一按钮，不能复用购买前的位置。
                    if ctx._frame is not verify:
                        pair=_turn_pair(ctx,waiting,kind,button,difficulty,switched,state["chapter"])
                        if pair is None:
                            continue
                        verify,page,again=pair
                elif (kind in ("选择难度","开始竞秘") and observed.get("room")
                      and frame is ctx._frame and source_epoch==ctx.frame_epoch==ctx.focus_epoch
                      and not ctx.focus_pending.is_set()):
                    # 本帧已有完整原包厢。实际按下前 screen_guard 会用新帧复核角色、进度和目标行。
                    verify,again,confirmed=frame,button,observed
                else:
                    ctx.check()
                    verify=observe(ctx)
                    if verify is None or ctx.frame_epoch!=source_epoch:
                        waiting.retry(ctx,"vt_dark" if verify is None else "vt_switch")
                        continue
                    try:
                        confirmed={}
                        match,again=_lobby(vision.recognized(verify),difficulty,switched=switched,frame=verify,
                                           chapter=state["chapter"],observed=confirmed)
                    except (vine_ui.Moving,vision.TimedOverlay):
                        waiting.retry(ctx,"vt_glint",turn=started)
                        continue
                    if match!=kind or not vine_ui.same_observation(kind,button,again):
                        if kind in GUIDE_PAGES:
                            # 两个不同教程可能都有同位置的“确定”，不跨教学复用按钮。
                            waiting.retry(ctx,"vt_switch" if match!=kind else "vt_position",turn=started)
                            continue
                        if match=="等待" or match==kind and again is None:
                            waiting.retry(ctx,"vt_glint",turn=started)
                            continue
                        if match==kind and again and button and again.text==button.text:
                            waiting.retry(ctx,"vt_position",turn=started)
                            continue
                        restart.fail(ctx,"unstable",frame=verify,expected="牌局" if started else "关卡列表")
                if kind=="教学·调整顺序":
                    ctx.log(kind)
                    vine_ui.reorder(ctx)
                    # 实际图标双帧确认之后再更新算法。第五轮让加法先于乘法，接手时同样有效。
                    tutorial.reordered(state)
                    started=True
                    previous=kind
                    waiting.reset(previous,state.get("last_action"))
                    continue
                if kind=="教学·再次双发":
                    # 接手时若已经完成金蓝换位，此处两次读到了第五轮指引、指定手牌和知情者颜色。
                    tutorial.reordered(state)
                # 说明、入口和选档已在两张完整页面确认。同一帧直接交原守卫，避免另取一张仅对比背景的图片。
                if kind not in TURN_PAGES and kind not in GUIDE_PAGES and kind not in ("关卡说明","选择难度","进入难度页","开始竞秘"):
                    try:
                        # 本步刚用第二帧逐项确认。教学提交还由 guided_submit 核查，所有按键仍过临按看护。
                        again=vine_ui.guided_submit(ctx,verify,again,kind)
                    except (FrameChanged,vine_ui.Moving,FadingGuide) as exc:
                        # 只在没有发送时整组重新定位。换窗、本人接管与明确的页面矛盾不再取证。
                        incidents.signal(ctx,"motion",error=exc,expected="牌局" if started else "关卡列表")
                        waiting.retry(ctx,"vt_glint",turn=started)
                        continue
                ctx.check()
                # 记录实际识别的关闭方式，便于区分教学的“跳过”和结算页保留奖励。
                detail=f" {difficulty}" if difficulty and kind in ("选择难度", "开始竞秘") else ""
                if kind in GUIDE_PAGES:
                    detail=f" · {again.text}"
                # 继续旧局不清除原来的构筑记录，也不点击左边的结算。本次商店仍要与实有知情者数量一致。
                ongoing=kind=="开始竞秘" and again.text=="继续游戏"
                if kind=="开始竞秘":
                    # 两帧都必须核实同一个按钮及同一进度。继续与新开不能因同坐标互换。
                    room=confirmed.get("room")
                    first=observed.get("room")
                    if not first or not room:
                        waiting.retry(ctx,"vt_before")
                        continue
                    changed=(first is not room and (
                        not vine_ui.same_observation(kind,first.start,room.start)
                        or (first.chapter,first.selected,first.progress,first.total,first.cleared,first.available)
                        !=(room.chapter,room.selected,room.progress,room.total,room.cleared,room.available)))
                    # 三档角色的策略编号为所选行加五，开局须比较未换算的列表行。
                    if (changed or not vine_ui.same_control(kind,again,room.start) or bool(room.progress)!=ongoing
                            or room.chapter!=state["chapter"] or DIFFICULTIES[room.selected-1]!=difficulty
                            or not ongoing and (resume or saw_progress
                                                or room.start.text!="开始竞秘")):
                        incidents.signal(ctx,"unstable",frame=verify,expected="关卡列表")
                        raise RuntimeError("开局与续局的角色、包厢或进度发生变化，未点击")
                if ongoing:
                    ctx.auto_monthly=False
                    shop.blocked=build_deck or tutorial_clues
                if kind not in TURN_PAGES and kind not in GUIDE_PAGES:
                    ctx.log(("继续游戏" if ongoing else kind)+detail)
                if kind=="开始竞秘" and state["chapter"]:
                    # 开局只绑定原角色与档位，总回合数直接采用起手牌桌的实读。
                    deck=gambit_rules.deck(state)
                    ctx.log(f"牌组 · {deck.role} · {deck.name} · 基础{deck.plays}出 / {deck.hand}张 / {deck.slots}位")
                    ctx.log("牌组策略 · "+gambit_roles.describe(state["chapter"]))
                if kind in GUIDE_PAGES:
                    # 教学只授权面前的说明。目标变化时先恢复原阶段，撤销尚未发出的动作再补图。
                    nav_scope=reading.scope(ctx)
                    try:
                        _free_page(ctx,kind,again,difficulty,state["chapter"])
                    except screen_guard.NavChanged as exc:
                        if not click_result.unsent(ctx,nav_scope):
                            raise
                        incidents.signal(ctx,"motion",error=exc,expected="牌局" if started else "关卡列表",sent_count=0)
                        waiting.retry(ctx,"vt_before",turn=started,reported=True)
                        continue
                    feedback.detail(ctx,"vt_guide")
                    ctx.log(kind+detail)
                elif kind in ("开始竞秘","选择难度"):
                    if not state["chapter"] or kind=="选择难度" and not confirmed.get("room"):
                        waiting.retry(ctx,"vt_before",turn=started)
                        continue
                    # 开始走独立的发送记录。选档和续局仍绑定原目标，绝不借开局证明。
                    if kind=="开始竞秘" and not ongoing:
                        try:
                            return round_restart.start(ctx,room,difficulty,deadline)
                        except desktop.FocusChange:
                            # 开始请求的结果不清时禁止恢复入口循环。
                            ctx.vine_focus=None
                            raise
                    _room_nav(ctx,kind,again,verify,state["chapter"],difficulty,original=confirmed.get("room"))
                    if ongoing:
                        pending_action=kind
                elif kind in TURN_PAGES:
                    # 只有这三个无消耗按钮可重定位。绑定刚才的同页同目标，输入层只在真正按下前通知撤销。
                    before=ctx.delivered
                    marker=round_token(page)
                    if kind=="胜利奖励":
                        shop.income(ctx,state,page,verify,marker)
                    navigating=(kind,before)
                    nav_scope=reading.scope(ctx)
                    turn_read={}
                    try:
                        accepted=_free_page(ctx,kind,again,difficulty,state["chapter"],marker=marker,
                                            can_dismiss=not clues.spent and not shop.blocked,successor=turn_read)
                    except screen_guard.NavChanged as exc:
                        if not click_result.unsent(ctx,nav_scope):
                            clicks.failed(ctx,"motion",error=exc,pending=True)
                            raise
                        # 原意图从未交系统。退回本阶段重判页面，不因旧坐标失效重开牌局。
                        incidents.signal(ctx,"motion",error=exc,expected="牌局",sent_count=0)
                        navigating=None
                        waiting.retry(ctx,"vt_before",turn=True,reported=True)
                        continue
                    navigating=None
                    if not accepted:
                        waiting.retry(ctx,"vt_before",turn=True)
                        continue
                    # 普通点击已由公共层核销，未发的重定位不会产生首帧。
                    arrival=turn_read
                    if opened is not None and kind=="回合开始" and again.text in ("点击空白处继续","回合开始"):
                        opened.passed_banner(ctx,marker,before)
                    # 点击正常返回才写已发。后续同页只观察，切窗也不能从这里补点。
                    waiting.resumed(ctx,kind)
                    ctx.log(kind+(" · 沿用离店回执" if banner_ready and verify is frame else ""))
                elif kind in ("进入难度页","关卡说明"):
                    _free_page(ctx,kind,again,difficulty,state["chapter"])
                else:
                    # 教学有指向牌位、弃牌或提交的步骤，文字相似也不能借用翻页资格。
                    def relocate_lesson(image):
                        view=vision.recognized(image)
                        try:
                            if view.blocking_notice() and not vine_ui.teaching_step(view,image):
                                return None
                            step,target=_lobby(view,difficulty,switched=switched,frame=image,chapter=state["chapter"])
                        except (FadingGuide,vine_ui.Moving):
                            return None
                        if step!=kind or not vine_ui.same_observation(kind,again,target):
                            return None
                        return target.x,target.y
                    click_result.once(ctx,again.x,again.y,pending=True,relocate=relocate_lesson)
                    pending_action=kind
                if kind=="下一回合":
                    departed_round=ctx.vine_round
                    shop.leave()
                elif kind in _SCORE_STEPS:
                    # 指定教学出牌同样可能直接转入本轮胜利横幅。
                    departed_round=None
                if ongoing:
                    # 进度可能来自手动操作。旧档仅影响是否恢复估分，当前商店自有货架、余额与空位。
                    state["from_lobby"]=True
                    progress=room.progress
                    restore_pending=build_deck
                state["resume_selection"]=ongoing
                if kind == "选择难度":
                    switched = True
                    # 两帧选中同一目标才会到这里。钉住具体包厢，等待切换期间不因闪烁改打低档。
                    if difficulty==vine_ui.HIGHEST:
                        difficulty=again.text.removeprefix("难度")
                elif kind == "进入难度页":
                    character = True
                elif kind=="关卡说明" or (kind=="包厢说明" and not started):
                    ctx.log("已确认红藤教学，继续核对关卡")
                elif kind in GUIDE_PAGES:
                    # 局内关闭教程后保持原局、难度和预算，不重置已发出的出牌记录。
                    vine_speed.after_guide(ctx)
                    started=True
                else:
                    started = True
            if kind!="牌桌":
                checkpoint=None
            previous = kind
            waiting.reset(previous,state.get("last_action"))
            if started and kind in GUIDE_PAGES:
                waiting.in_round=True
        except restart.PlayError as exc:
            if pending_action:
                clicks.failed(ctx,"vine",error=exc,pending=True)
            raise
        except table_fields.ConflictingTable as exc:
            if pending_action:
                clicks.failed(ctx,"wrong_view",frame=ctx._frame,error=exc,pending=True)
            restart.fail(ctx,"vine",frame=ctx._frame,error=exc,expected="牌局")
        except TablePrompt as exc:
            clicks.failed(ctx,"blocked",error=exc,pending=pending_action is not None)
            incidents.signal(ctx,"blocked",error=exc,expected="牌局")
            feedback.detail(ctx,"vt_prompt")
            raise
        except screen_guard.NavChanged as exc:
            incidents.signal(ctx,"motion",error=exc)
            raise
        except desktop.FocusChange as exc:
            # 只有明确选了续打的普通牌桌，可从真实失焦恢复。已有未知送达或部分手势绝不重放。
            arrival=None
            pending=bool(shop.pending is not None or pending_action or state.get("selecting"))
            clicks.failed(ctx,"blocked",error=exc,pending=pending)
            gate=vars(ctx).get("vine_focus")
            action=vars(ctx).get("_last_click")
            if (gate is None or not started or tutorial_clues or clues.pending is not None or clues.spent
                    or ctx.claim_attempted or ctx.stop.is_set() or ctx._committing
                    or teaching or action and action.uncertain and not (
                        (pending_hand or state.get("selecting") or shop.pending is not None or navigating)
                        and click_result.returned(ctx,action))
                    or pending_action and pending_action.startswith("教学")
                    or ctx.phase not in ("vine_hand","vine_shop","vine_submit","vine_score","vine_restore")):
                raise
            if opened is not None:
                # 恢复同一局绝不能补签或继承“允许放弃重开”的资格。
                opened.revoked=True
            clicks.cancel_retry(ctx)
            vine_focus.resume_table(ctx,gate)
            if pending_action:
                # 真实切回后公共点击不能再签发资格，只保留这一击的对象身份用于新图核实。
                recovered=action
            if pending_hand:
                if (not submitted or submitted is not vars(ctx).get("_last_click")
                        or submitted.phase!="vine_submit" or not click_result.returned(ctx,submitted)):
                    clicks.failed(ctx,"receipt",pending=True)
                    raise RuntimeError("切回后未能核对原手提交，未恢复选购")
            if navigating:
                nav,prior=navigating
                if ctx.delivered!=prior:
                    # 已发送的免费翻页只看后继界面。原页未消失也不能按旧按钮。
                    if (not action or action.before+1!=ctx.delivered or not action.sent_at
                            or action.before!=prior+action.retries or action.phase!=ctx.phase):
                        raise RuntimeError("切回后未能对应本次换页，已保留现场")
                    previous=pending_action=nav
                    recovered=action
                    waiting.reset(nav)
                    if nav=="下一回合":
                        # 先等原页消失，防止回到刚离开的货架重复交易。
                        departed_round=ctx.vine_round
                        state["leaving_store"]=True
                navigating=None
                checkpoint=None
            check_store=bool(shop.pending is not None or shop.recheck_store is not None)
            if (shop.enabled and not shop.blocked and not check_store
                    and (ctx.phase=="vine_shop" or not pending_hand and checkpoint is None
                         and not state.get("selecting"))):
                # 本次没有在途选购。切回后只丢弃旧报价和余额备查，已确认的道具仍在。
                shop.use_current(ctx,state)
            if not pending_hand and not state.get("selecting") and not check_store:
                must_match=checkpoint
            repeated=None
            # 失焦期间的动画时间不算作新开局，原截止时间、出牌次数和已确认的交易保持不变。
            ctx.phase="vine_shop" if check_store else "vine_submit" if state.get("selecting") else (
                "vine_score" if pending_hand and state.get("last_action")=="play" else "vine_hand")
            # resume_table 已独立核实本次原窗与同号。只重绑观察，不清除重读次数及待核标记。
            waiting.bound=reading.scope(ctx) if waiting.retries else None
            continue
        except desktop.Stopped:
            raise
        except RuntimeError as exc:
            # 仅留证后按原类型传播。账号、权限、遮挡及未知失败均不能借此取得重开授权。
            if pending_action or shop.pending is not None or clues.pending is not None:
                clicks.failed(ctx,"blocked",error=exc,pending=True)
            else:
                incidents.signal(ctx,"blocked",error=exc)
            raise
    if pending_action:
        clicks.failed(ctx,"timeout",pending=True)
    restart.fail(ctx,"timeout",elapsed_ms=SESSION_SECONDS*1000)
