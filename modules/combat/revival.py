"""只有战斗模块识别战败页的免费复苏，不能由普通回退代按。"""
from modules.recovery import clicks, incidents, retrying
import time
from modules.control.evidence import NavChanged
from modules.control.vision import position, vision
from modules.combat import combat


FAILURE=(855,201,1068,273)
HINT=(913,286,1008,332)
BUTTON=(912,967,1010,1013)
TRAINING=(("角色阅历",676),("动机",865),("演绎",1055),("手法",1245))
# 仅登记页面标题和培养行。复苏按钮、价格与确认文字不参与相近词补读。
vision.ocr_review.register_terms(("战斗失败",*(name for name,_ in TRAINING)))


def _unique(page,text,box):
    """只取同一页面的唯一实测标签，固定采样框不提供复苏落点。"""
    items=[v for v in page.labels if v.text==text and position.inside(v.x,v.y,box)]
    if len(items)==1 and vision.PAGE_SCORE<items[0].confidence<=1 and items[0].bounds is not None:
        return items[0]
    return None


def revive_hint(page,*,failed=None):
    """仅排除随战败页移动的内置培养标题。别处出现同名标题或另一个提示仍按遮挡处理。"""
    titles=[v for v in page.labels if v.text=="提示"]
    if len(titles)!=1:
        return None
    if failed is None:
        failed=_unique(page,"战斗失败",FAILURE)
    if not failed:
        return None
    title=titles[0]
    # 这里的“提示”只是内置装饰，用完整失败页与下方四栏消歧，不作为独立的输入证据。
    # 内置标题落在失败标题下方同一列。以实测标题宽度校对中线，不按两个字心的固定差值放行。
    if (position.inside(title.x,title.y,HINT) and title.bounds is not None
            and failed.bounds[0]<=title.x<failed.bounds[2]
            and failed.bounds[3]<=title.bounds[1] and 36<=title.y-failed.y<=115):
        return title
    return None


def _revive_notice(page,*,verified=None):
    """仅已核准失败标题、四个培养入口和唯一复苏按钮的页面能排除本帧的建议标题。"""
    # 无内置提示时直接查其他遮挡。只复用本次 revive_button 在同页核过的行，回执须独立查。
    hint=revive_hint(page,failed=verified[0] if verified else None)
    if not hint:
        return page.blocking_notice()
    row,button=verified[1:] if verified else (_training_row(page),_unique(page,"复苏",BUTTON))
    if (row and button and hint.y<min(t.y for t in row) and max(t.y for t in row)<button.y
            and sum("复苏" in t.text for t in page.labels)==1):
        return page.without_controls(hint).blocking_notice()
    return page.blocking_notice()


def _training_row(page):
    """各培养入口分别定位。四个不同名称均须实读、同排有序且实际文字不重叠。"""
    row=[]
    for name,x in TRAINING:
        found=[t for t in page.labels if t.text==name and t.bounds
               and position.inside(t.x,t.y,(x-34,702,x+34,751))]
        if len(found)!=1 or not vision.PAGE_SCORE<found[0].confidence<=1:
            return None
        row.append(found[0])
    # 原培养文字带高 49。横向原本约 190 的间距会随版式变化，不用它排除同排实测完整文字。
    if (max(t.y for t in row)-min(t.y for t in row)>49
            or any(a.bounds[2]>b.bounds[0] for a,b in zip(row,row[1:]))):
        return None
    return row


def revive_button(page,*,allow_missing=False):
    """只授权完整战败页下方的唯一免费复苏。找字可平移，费用和其他选项原样否决。"""
    page.safe()
    if page.has("购买","领取","消耗","道具","行程","精力","支付","确认","取消",
                "挑战","再来一次","使用","确定","暂停中"):
        raise RuntimeError("复苏出现其他选项或费用，未点击")
    failed=_unique(page,"战斗失败",FAILURE)
    training=_training_row(page)
    if not failed or not training or failed.y>=min(t.y for t in training):
        if allow_missing:
            return None
        raise NavChanged("临按未核实战斗失败和四个培养入口，撤销复苏")
    # 扩展检查底栏左右边界，以上一排的实测底边分隔培养项。看见第二个复苏或价格直接拦截。
    buttons=[t for t in page.labels if "复苏" in t.text]
    button=_unique(page,"复苏",BUTTON)
    top=max(t.bounds[3] if t.bounds else t.y for t in training)
    row=[t for t in page.labels if position.inside(t.x,t.y,(350,785,1570,1035))
         and t.y>top and t not in training]
    if (len(buttons)>1 or any(t.text!="复苏" for t in row)
            or button and (len(row)!=1 or row[0] is not button or button.y<=top)):
        raise RuntimeError("复苏有额外条件或费用不明，未点击")
    if not button:
        if allow_missing:
            return None
        raise NavChanged("临按未读清免费复苏按钮，撤销原落点")
    if _revive_notice(page,verified=(failed,training,button)):
        raise RuntimeError("复苏出现其他提示，未点击")
    return button


def _battle_return(page,frame):
    """时间和目标只作复苏回读。已完成、冲突或计数残缺的目标不能被透出的战斗栏覆盖。"""
    from modules.combat import battle_hud,duel
    rows=[t for t in page.labels if t.bounds and position.inside(t.x,t.y,duel.OBJECTIVE)
          and (t.text.startswith("击败所有敌人") or t.text=="挑战中")]
    goals=[t for t in rows if t.text!="挑战中"]
    if goals and (len(goals)!=1 or goals[0].text!="击败所有敌人"
                  and duel.uncompleted((goals[0].text,)) is not True):
        return False
    timers=[t for t in page.labels if t.bounds and position.inside(t.x,t.y,duel.CLOCK)
            and duel.TIMER_TEXT.fullmatch(t.text)]
    if len(timers)>1 or timers and not any(c in "123456789" for c in timers[0].text):
        return False
    clock=bool(timers and vision.PAGE_SCORE<timers[0].confidence<=1)
    goal=any(vision.PAGE_SCORE<t.confidence<=1 for t in rows)
    return bool(goal and clock or battle_hud.active(frame) and (goal or battle_hud.enemy_hp(frame) is not None))


def revive(ctx):
    """只处理同场免费复苏。核实未生效时可重定位一次，不选择重新挑战或重播。"""
    ctx.phase="revive"
    if ctx.claim_attempted:
        incidents.signal(ctx,"receipt",pending=True)
        raise RuntimeError("已尝试领取，不能自动复苏")
    ctx.check()
    def free_target(image):
        """前两帧和临按时共用费用拦截。未知弹窗原样上抛，不纳入补读。"""
        try:
            return revive_button(vision.recognized(image),allow_missing=True)
        except vision.TimedOverlay as error:
            incidents.signal(ctx,"read",frame=image,error=error)
            return None
        except RuntimeError as error:
            incidents.signal(ctx,"blocked",frame=image,error=error)
            raise

    scope=combat.ReadScope(ctx)
    sent=scope.sent

    def issue():
        # 原目标即使确定未按下，恢复后也必须重新取得两张完整免费版式，禁止沿用移动前的任何一张。
        first=None
        epoch=ctx.focus_epoch
        for image in retrying.pairs(ctx,deadline=ctx.end):
            if image is None:
                first=None
                continue
            scope.check(ctx,image)
            if epoch!=ctx.focus_epoch:
                first=None
                epoch=ctx.focus_epoch
            button=free_target(image)
            if not button:
                incidents.signal(ctx,"read",frame=image,expected_marks=2,matches=int(bool(first)))
                first=None
                continue
            if not first:
                first=button
                continue
            ctx.check()
            if epoch!=ctx.focus_epoch:
                first=None
                continue
            scope.check(ctx,image)
            if ctx.claim_attempted or vars(ctx).get("_payment") or vars(ctx).get("_sent"):
                incidents.signal(ctx,"blocked",frame=image)
                raise retrying.FrameChanged("复苏前领取或回执条件已改变，未点击")
            # 看护仍会在按下前用另一张新帧检查原控件、遮挡和落点。
            ctx.click(button.x,button.y)
            return
        incidents.signal(ctx,"timeout",expected_marks=2)
        raise retrying.FrameChanged("复苏页多轮双帧仍未核实四个培养入口和免费复苏按钮，未点击")

    def receipt_frames(deadline):
        """短促淡场先看三帧。原回执时限内只按公共间隔观察，不能再次走点击路径。"""
        frame=None
        for frame in retrying.samples(ctx,attempts=3,pause=.14,notify_after=3,
                                      observe_only=True,deadline=deadline):
            yield frame
        clicks.failed(ctx,"read",frame=frame,can_repeat=False)
        # 补点会改变送达号。沿用这一组等待次数，逐帧由原 scope 核对新的唯一送达号。
        for number in range(1,retrying.MAX_RETRIES+1):
            scope.check(ctx,sent=expected)
            if not retrying.wait_retry(ctx,number,deadline=deadline,report=False):
                return
            image=retrying.observe(ctx)
            if time.monotonic()>=deadline:
                break
            yield image
        # 五轮可能早于复苏淡场结束。只用原 22 秒内余下的公共观察机会，不重启补读或发输入。
        for _ in retrying.observations(ctx,0,deadline):
            scope.check(ctx,sent=expected)
            image=retrying.observe(ctx)
            if time.monotonic()>=deadline:
                break
            yield image

    def unchanged(page):
        # 残留标题、战斗或探索已透出、任一栏缺失均不能证明原动作未生效。
        if (page.has("击败所有敌人","挑战中","返回战斗","重新挑战") or page.world()
                or page.battle_objective()):
            return None
        return revive_button(page,allow_missing=True)

    expected=sent+1
    previous=vars(ctx).get("_last_click")
    failure="blocked"
    frame=None
    try:
        combat.send_current(ctx,issue)
        prior=vars(ctx).get("_last_click")
        if (ctx.delivered!=expected or not prior or prior is previous or prior.before!=sent
                or prior.phase!="revive" or not prior.sent_at or clicks.delivery_unknown(ctx)):
            raise RuntimeError("复苏送达不明，未重复输入")
        ctx.log("已点击免费复苏，核实返回位置")
        deadline=min(ctx.end,time.monotonic()+22)
        # 沿用普通退层 1.2 秒响应期。只用原回执帧，已见转场就不再追原页。
        retry=True
        first=None
        ctx.wait(.14)
        for frame in receipt_frames(deadline):
            if frame is None:
                retry=False
                continue
            scope.check(ctx,frame,sent=expected)
            if ctx.claim_attempted or vars(ctx).get("_payment") or vars(ctx).get("_sent"):
                raise retrying.FrameChanged("复苏后出现其他待核对记录，未再次尝试")
            try:
                page=vision.recognized(frame).safe()
            except vision.TimedOverlay as error:
                clicks.failed(ctx,"read",frame=frame,error=error,can_repeat=False)
                first=None
                continue
            if page.has("确认","取消","消耗","购买","道具","再来一次","进入历练","支付","重新挑战",
                        "使用","暂停中","返回战斗","放弃挑战","确定"):
                raise RuntimeError("复苏后出现其他选择或暂停，未追加操作")
            if page.has("战斗失败","复苏"):
                button=unchanged(page) if retry and not scope.moved(ctx) and ctx.last_frame>=prior.sent_at+1.2 else None
                if not button:
                    if _revive_notice(page):
                        raise RuntimeError("复苏后出现其他提示，未追加操作")
                    first=None
                    continue
                if first is None or first is frame:
                    first=frame
                    continue
                retry=False
                first=None
                point=button.x,button.y
                def verify(image):
                    if (time.monotonic()>=deadline or scope.moved(ctx) or ctx.claim_attempted
                            or vars(ctx).get("_payment") or vars(ctx).get("_sent")):
                        return False
                    fresh=unchanged(vision.recognized(image).safe())
                    if not fresh:
                        return False
                    l,t,r,b=fresh.bounds
                    return bool(l<=point[0]<r and t<=point[1]<b)
                if (time.monotonic()<deadline and clicks.retry_missed(ctx,frame,point,prior=prior,verify=verify)):
                    expected+=1
                    scope.check(ctx,sent=expected)
                continue
            retry=False
            if _revive_notice(page):
                raise RuntimeError("复苏后出现其他提示，未追加操作")
            # 探索区的任务也会出现“击败”或“挑战中”。回战需核任务栏与实际计时或战斗 HUD。
            if page.has("击败所有敌人","挑战中"):
                if not _battle_return(page,frame):
                    clicks.failed(ctx,"read",frame=frame,can_repeat=False,expected="战斗")
                    continue
                outcome="复苏后回到战斗，未追加输入"
            elif page.world() and not page.battle_objective():
                outcome="复苏后已回到探索画面，未进本或领取"
            else:
                continue
            ctx.check()
            if frame is not ctx._frame and scope.moved(ctx):
                continue
            scope.check(ctx,frame,sent=expected)
            if time.monotonic()>=deadline or not clicks.confirm(ctx,frame=frame):
                raise RuntimeError("复苏返回画面与本次输入不匹配，已停止")
            return outcome
        failure="timeout"
        raise RuntimeError("复苏后未核实页面，保留当前状态")
    except Exception as error:
        # 定位失败时尚未登记本次点击，不能把上一笔未清动作标成复苏。临按拒绝图由看护保留。
        action=vars(ctx).get("_last_click")
        if action is previous or action is None or action.phase!="revive" or action.before+1!=expected:
            incidents.signal(ctx,failure,error=error,expected="战斗",can_repeat=False)
        else:
            # 只交付真正进入回执判定的帧，截止后才到的画面不能充当首错。
            clicks.failed(ctx,failure,frame=frame,error=error,can_repeat=False,
                          text_only=failure=="timeout" and frame is None)
        raise
