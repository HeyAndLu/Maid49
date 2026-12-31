"""五杯后的结算等待、奖励领取与退出核对。"""
from modules.recovery import clicks, incidents, restart, retrying
from modules.coffee.coffee_clicks import Press, ReadChecks, confirm_press

import time
from modules.control.vision import vision,position
from modules.coffee import coffee_locate as locate

from modules.coffee.coffee_modes import (
    REWARD,
)
from modules.coffee.coffee_menu import (
    menu_page,
)
from modules.coffee.coffee_counter import (
    _counter,
    _finish,
    _stage,
    _paused,
)


def _pause_exit(page,frame):
    """只从全页唯一的暂停布局取按钮。局部读字不能补造丢失的目标或替换落点。"""
    layout=(("暂停中",(99,56,288,156),(63,55,295,117)),
            ("继续制作",(117,855,281,941),(130,871,255,919)),
            ("退出经营",(120,947,280,1022),(135,963,258,1009)))
    labels=[]
    for word,(left,top,right,bottom),_ in layout:
        hits=[t for t in page.labels if t.text==word]
        if not hits and frame is not None:
            local=locate.local_text(frame,(word,),(left,top,right,bottom),similar=False)
            if local:
                hits=[local]
        if len(hits)!=1 or not position.inside(hits[0].x,hits[0].y,(left,top,right,bottom)):
            return None
        labels.append(hits[0])
    title,resume,button=labels
    if (not title.y<resume.y<button.y
            or any(t.sample or not t.bounds for t in labels) or resume.bounds[3]>button.bounds[1]):
        return None
    if all(locate.readable(t.confidence) for t in labels):
        return button
    # 有弱读时需同帧复核整组原文，不用更高分的另一项替代标题、继续或退出。
    if frame is None or frame.shape!=(1080,1920,3):
        return None
    # 原窄标题一帧只有 .647，加宽后 .742/.726。一次只采一套完整证据，不能拼框。
    wide=((61,48,297,131),(123,863,263,926),(114,951,284,1022))
    moves=[locate.offset(t,*ref) for t,ref in zip(labels,((178,97),(192,896),(192,986)))]
    shifted=[locate.word_boxes(t,(box,),move) for t,box,move in zip(labels,wide,moves)]
    # 暂停、继续和退出各自跟随实测字框。边缘只裁留白，不能把旧位置的半行当成完整复核。
    follow=tuple(boxes[0] for boxes in shifted if boxes)
    for boxes in (follow,tuple(t.bounds for t in labels),wide,tuple(box for _,_,box in layout)):
        if len(boxes)!=3:
            continue
        if not all(x<=t.bounds[0] and y<=t.bounds[1] and t.bounds[2]<=r and t.bounds[3]<=b
                   for t,(x,y,r,b) in zip(labels,boxes)):
            continue
        rows=vision.words_at(frame,*boxes)
        if len(rows)==3 and all(
                text==name and locate.readable(score)
                for box,row,(name,_,_) in zip(boxes,rows,layout)
                for text,score in (locate.review_word(frame,box,row,(name,)),)):
            return button
    return None


def _daily_confirm(page,frame,*,require_crop):
    """只核日常结束询问。全页四项原文、位置各自唯一，弱取消还要与同帧四框逐项对齐。"""
    from modules.coffee import coffee_targets
    if page.has("继续制作","咖啡工坊","放弃","营业失败","营业完成","退出经营","重新挑战"):
        return None
    layout=(("结束经营",(884,388,1039,452),locate.PAGE_MIN),
            ("是否结束当前的日常营业关卡？",(786,489,1131,563),.65),
            ("取消",(736,596,843,686),.60),
            ("确认",(1106,623,1158,659),.53))
    marks=[]
    for word,(x,y,r,b),minimum in layout:
        hits=[t for t in page.labels if t.text.replace("?","？")==word]
        if len(hits)!=1 or hits[0].confidence<minimum or not position.inside(hits[0].x,hits[0].y,(x,y,r,b)):
            return None
        marks.append(hits[0])
    if (marks[3].confidence<=.53 or any(t.sample or not t.bounds for t in marks)
            or not marks[0].y<marks[1].y<min(marks[2].y,marks[3].y)
            or marks[2].bounds[2]>=marks[3].bounds[0]
            or page.without_controls(*marks).safe().blocking_notice()):
        return None
    # 两次“取消” .620/.665。全页低于 .65 时不能单凭右侧确认通过。
    if require_crop or marks[2].confidence<.65:
        if frame is None or frame.shape!=(1080,1920,3):
            return None
        checked=coffee_targets.closing_page(frame)
        if not checked or len(checked.labels)<4:
            return None
        # 四处文字与本帧真实按钮分别核实。取消和确认各自跟随其所在位置，不能借用离店图层。
        from dataclasses import replace
        if any(a.text.replace("?","？")!=b.text.replace("?","？")
               or not a.same_detection(replace(b,text=a.text)) for a,b in zip(marks,checked.labels)):
            return None
        return checked.labels[3]
    return marks[3]


def _same_step(previous,current,confirm):
    """两帧都已按本步骤的专用版式实测唯一目标。选择新落点时不要求覆盖旧点。"""
    name="确认" if confirm else "退出经营"
    return all(t and t.text==name and t.bounds and not t.sample for t in (previous,current))


def _same_exit(previous,current,confirm):
    """临按时须用当前实测按钮覆盖原请求点，移出即撤销。"""
    return _same_step(previous,current,confirm) and locate.same_button(previous,current)


def _exit_button(page, confirm, *, frame=None, require_crop=False):
    """从五杯后的暂停页或结束营业专用对话框中取唯一目标，严禁复用通用确认按钮。"""
    if page.has("行程", "消耗", "购买", "补充", "支付", "放弃奖励", "领取", "重置", "重新"):
        raise RuntimeError("结束营业出现额外费用或其他提示，未继续")
    if not confirm and not page.safe().blocking_notice() and not page.has(
            "是否","确认","取消","结束经营","咖啡工坊","营业失败","营业完成"):
        return _pause_exit(page,frame)
    if confirm:
        return _daily_confirm(page,frame,require_crop=require_crop)
    return None


def ending_allowed(ctx,step):
    """速刷仍要求七关三星连续五单。公共退出仅限原日常票、脚本刚发的暂停及两层退出。"""
    from modules.coffee import coffee_targets
    mark=vars(ctx).get("_coffee_ending")
    if (not mark or not mark[0] or ctx.phase!="coffee_end" or mark[0] is not vars(ctx).get("coffee_ticket")
            or mark[1]!=ctx.focus_epoch or mark[1]!=ctx.frame_epoch
            or mark[2]!=step or mark[3]!=ctx.delivered or time.monotonic()>=mark[4]
            or vars(ctx).get("_sent") is not True or ctx.focus_pending.is_set() or ctx.stop.is_set()):
        return False
    if vars(ctx).get("_coffee_leaving") is mark[0]:
        if (step not in ("退出","确认") or mark[0].name!="coffee" or not vars(ctx).get("_round_owner")
                or ctx._quote_epoch!=ctx.focus_epoch):
            return False
    elif (mark[0].name!="fast" or mark[0].level!=7 or not vars(ctx).get("_fast_perfect")
          or vars(ctx).get("_coffee_chain",0)<5):
        return False
    coffee_targets.authorize(ctx,mark[0])
    return True


def _retry_pause_exit(ctx,checks,frame,page,opening):
    """只补打开询问的原点击。返回仍需观察的意图与这次补点的实际送达结果。"""
    from modules.coffee import coffee_targets
    prior,first=opening
    ticket=checks.origin.ticket
    # 询问层可能比正文先出现。只要看过它或终页，就不能因下一帧透出暂停菜单再点退出。
    if (page.has("结束经营","确认","取消","是否","放弃","营业失败","营业完成","营业结束","领取")
            or not prior or prior is not vars(ctx).get("_last_click") or prior.phase!="coffee_end"
            or prior.point!=(first.x,first.y) or prior.epoch!=ctx.focus_epoch or prior.game is not ctx.game
            or ticket is None or ticket is not ctx.coffee_ticket or not coffee_targets._unclaimed(ctx)):
        return None,False
    # 沿用原营业切页的 1.5 秒响应期，按帧实际到达时间判断，不把识字耗时算成界面无响应。
    if frame is not ctx._frame or ctx.last_frame-prior.sent_at<1.5 or not page.has("暂停中"):
        return opening,False
    current=_exit_button(page,False,frame=frame)
    if not _same_step(first,current,False):
        return opening,False
    checks.verify(ctx)
    if (frame is not ctx._frame or ctx.frame_epoch!=prior.epoch or time.monotonic()>=checks.deadline
            or vars(ctx).get("_return_intent") or vars(ctx).get("_coffee_ending")):
        return None,False
    mark=ctx._coffee_ending=(ticket,prior.epoch,"退出",ctx.delivered,checks.deadline)
    intent=ctx._return_intent=(frame,ctx.phase,prior.epoch,ctx.delivered)
    def verify(image):
        # screen_guard.confirm 已在本次临按新帧上核过 ending_allowed、暂停三项和实测原按钮覆盖。
        return (image is not None and image is ctx._watch.review_frame and image is not frame
                and ctx._coffee_ending is mark and ctx._return_intent is intent and mark[3]==ctx.delivered
                and time.monotonic()<checks.deadline and coffee_targets._unclaimed(ctx))
    try:
        sent=clicks.retry_missed(ctx,frame,(current.x,current.y),prior=prior,verify=verify,ticket=ticket)
    finally:
        ctx._coffee_ending=ctx._return_intent=None
    if sent:
        # 本步只换送达号，保留已用补读次数与原截止时间。确认结束和领取各走自己的真实回执。
        checks.origin=Press.before(ctx)
        ctx.log("暂停页仍在 · 已补点一次退出经营，等待本局结束询问")
    return None,sent


class DailyResult(Exception):
    """结束日常营业后出现达标页。只终止重开，是否可领仍由原票和实测报价独立决定。"""


def leave_failed_round(ctx,ticket):
    """公共层唯一退出回调。失败回执允许核账，确认结束本身没有清账权限。"""
    from modules.coffee import coffee_targets
    from modules.recovery import menu_recovery
    from modules.management.resources import receipts
    from modules.control import screen_guard
    epoch=ctx.focus_epoch
    until=min(ctx.end,time.monotonic()+screen_guard.STATIC_NAVIGATION)
    step="暂停"

    def timeout():
        target={"暂停":"可暂停的选料制作台","退出":"暂停页的退出经营按钮",
                "确认":"结束经营确认按钮","回执":"营业失败回执"}[step]
        clicks.failed(ctx,"timeout",frame=vars(ctx).get("_frame"),action="退出",pending=True)
        raise RuntimeError(f"等待{target}超时，原票留待核对")

    def verify():
        nonlocal epoch
        from modules.coffee.coffee_clicks import sync_round
        ctx.check()
        if epoch!=ctx.focus_epoch:
            sync_round(ctx)
            epoch=ctx.focus_epoch
        if (not vars(ctx).get("_round_owner") or ctx._round_owner.owner!=ticket.owner
                or not ctx.same_window_after_shift(ctx._round_owner.game,ctx._round_owner.epoch)):
            raise RuntimeError("本次重开权限失效，保留原局")
        coffee_targets.authorize(ctx,ticket)
        receipts.check_day(ctx,ticket)
        if (ctx.focus_epoch!=epoch or ctx.frame_epoch!=epoch or ctx._quote_epoch!=epoch
                or ctx.focus_pending.is_set()
                or ctx._sent is not True or ctx.coffee_ticket is not ticket):
            raise RuntimeError("异常退出期间本局凭据或前台发生变化，未继续")
        if time.monotonic()>=until:
            timeout()

    def close(frame):
        verify()
        if not coffee_targets.settle_failure(ctx,frame,checks=checks):
            incidents.signal(ctx,"receipt",pending=True)
            raise RuntimeError("失败页未取得本局未扣点回执，保留待核")
        return coffee_targets.exit_failure(ctx,settled=checks)

    def read():
        ctx.check()
        frame=retrying.observe(ctx)
        verify()
        if frame is None:
            return None,None
        if frame is not ctx._frame:
            raise RuntimeError("未取得原窗口当前画面，未继续结束经营")
        return frame,vision.recognized(frame).safe()

    # 原单、已选、原顾客及账户都可核实的日常选豆台才允许退出。缺画面只补读，明确换页即停。
    checks=ReadChecks(ctx,until)
    finishing=False
    while True:
        pair_epoch=epoch
        for index in range(2):
            frame,page=read()
            if epoch!=pair_epoch:
                # 可以沿用原局，不可把移动前的头像与移动后的制作页拼成一组暂停证据。
                break
            if ticket.name=="peak" and page:
                # 自然结算可能在最后一次工位重读与退出核对之间出现。成绩没有退出重开资格。
                from modules.coffee import coffee_peak
                coffee_peak.watch(ctx,frame,page)
            if page and coffee_targets.failed(page):
                return close(frame)
            # 原工位报错后、尚未发送暂停前也可能自然达标。终页一出现即撤销退出意图。
            # 仅交回本次原票，不把部分报价或淡入中的按钮当成已领。
            if (page and ticket.name in ("coffee","fast") and ctx.phase=="coffee_play"
                    and coffee_targets._unclaimed(ctx) and page.has("营业完成")
                    and not page.blocking_notice() and not _paused(page)
                    and not page.has("营业失败","取消","确认","放弃奖励","双倍","再次领取")):
                finishing=True
                if _finish(page)==REWARD:
                    verify()
                    raise DailyResult(ticket,frame,epoch)
            if finishing:
                if not checks.reread(ctx,"coffee_transition",frame,expected="结算",pending=True):
                    raise RuntimeError("达标终页尚未读全，保留原票，未发送退出")
                break
            if page and (_paused(page) or page.blocking_notice() or page.has("购买","消耗","领取","支付","营业完成")):
                raise RuntimeError("出现暂停、结算或其他提示，未发送退出")
            if frame is None or not coffee_targets.pause_allowed(ctx,frame):
                bench=_counter(frame) if frame is not None else None
                if bench and ticket.name not in ("coffee","fast"):
                    raise RuntimeError("本模式没有选料台暂停入口，保留原局")
                if not checks.reread(ctx,"coffee_transition",frame,expected="咖啡豆",pending=True):
                    raise RuntimeError("未核实原选料台或失败回执，保留营业现场")
                break
            if index==0:
                if ctx.energy_session.verify_account(ctx)!=ticket.owner:
                    raise RuntimeError("原账号未核实，未暂停营业")
                if ctx.focus_epoch!=pair_epoch:
                    verify()
                    break
        else:
            fresh=frame
            before=ctx.delivered
            checks.verify(ctx)
            if ctx.focus_epoch!=pair_epoch or fresh is not ctx._frame:
                verify()
                continue
            ctx.phase="coffee_recover"
            ctx._coffee_leaving=ticket
            ctx._coffee_recovery=(fresh,epoch,before,ticket,None,until)
            try:
                ctx.key("esc",.06)
            except (screen_guard.NavChanged,screen_guard.FrameUnclear,vision.TimedOverlay) as exc:
                if ctx.delivered!=before:
                    clicks.failed(ctx,"coffee_pause",error=exc,pending=True)
                    raise
                # 只在看护确认未发出时撤销本次 Esc 凭据。重新读原单、核号、取双帧。
                ctx._coffee_recovery=ctx._coffee_leaving=None
                ctx.phase=checks.phase
                if not checks.reread(ctx,"motion",fresh,error=exc,action="暂停",pending=True):
                    raise RuntimeError("选豆台临按核验未通过，未发送暂停") from exc
                continue
            finally:
                ctx._coffee_recovery=ctx._coffee_leaving=None
            break
    ctx._coffee_leaving=ticket
    try:
        if ctx.delivered!=before+1:
            clicks.failed(ctx,"coffee_pause",pending=True)
            raise RuntimeError("暂停发送结果不明，未再次输入")
        ctx.phase="coffee_end"
        # 每层只认本次脚本刚触发的对话。确认前单独核号，再双帧复读正文与两个按钮。
        exit_confirmed=False
        opening=None
        repeated=False
        for step in ("退出","确认","回执"):
            if step=="确认" and ctx.energy_session.verify_account(ctx)!=ticket.owner:
                raise RuntimeError("结束经营前原账号未核实，保留询问")
            previous=None
            checks=ReadChecks(ctx,until)
            while time.monotonic()<until:
                ctx.wait(.075)
                prior_epoch=epoch
                frame,page=read()
                if prior_epoch!=epoch:
                    previous=None
                    continue
                if page is None:
                    previous=None
                    if not checks.reread(ctx,"back",frame,action="退出",pending=True):
                        timeout()
                    continue
                if coffee_targets.failed(page):
                    if step=="回执" or step=="确认" and not exit_confirmed:
                        confirm_press(ctx,frame,"coffee_end")
                    return close(frame)
                # 第七关已有五杯时，因制作异常退出也能正常结算。只计实际送达的退出、补点及一次确认，
                # 无领取记录才交回该局；仍待淡入的达标页不能误当“未达标”或通用费用弹窗。
                if (step=="回执" and ticket.name in ("coffee","fast") and ctx.delivered==before+3+int(repeated)
                        and coffee_targets._unclaimed(ctx) and page.has("营业完成")
                        and not page.blocking_notice() and not page.has("营业失败","补充","充值","确认","取消",
                                                                      "是否","放弃奖励","双倍","再次领取")):
                    verify()
                    if _finish(page)==REWARD:
                        confirm_press(ctx,frame,"coffee_end")
                        raise DailyResult(ticket,frame,epoch)
                    continue
                if (page.has("领取","购买","消耗","补充","支付","放弃奖励","营业完成","跳过")
                        or page.has("重新挑战") and not page.has("营业失败")
                        or page.has("是否离开咖啡工坊","是否退出咖啡工坊")):
                    clicks.failed(ctx,"blocked",frame=frame,pending=True)
                    raise RuntimeError("出现其他结算、费用或离店提示，保留原凭据")
                if step=="回执" or page.has("营业失败"):
                    opening=None
                    # 失败标题比完整按钮早到时只等本局回执，绝不触碰重新挑战。
                    if time.monotonic()-checks.origin.at>=8 and not checks.reread(ctx,"receipt",frame,pending=True):
                        timeout()
                    continue
                confirm=step=="确认"
                if confirm:
                    if opening:
                        opening,repeated=_retry_pause_exit(ctx,checks,frame,page,opening)
                        if repeated:
                            previous=None
                            continue
                    if page.blocking_notice() and not page.has("结束经营"):
                        raise RuntimeError("结束确认被其他弹窗遮挡，保留待核")
                button=_exit_button(page,confirm,frame=frame,require_crop=confirm)
                if not _same_step(previous,button,confirm):
                    if (not button or previous) and time.monotonic()-checks.origin.at>=1.5:
                        if not checks.reread(ctx,"back",frame,action="退出",pending=True):
                            timeout()
                        previous=None
                        continue
                    previous=button
                    continue
                verify()
                if prior_epoch!=epoch or ctx._frame is not frame:
                    previous=None
                    continue
                if confirm and not exit_confirmed:
                    confirm_press(ctx,frame,"coffee_end")
                    exit_confirmed=True
                ctx._coffee_ending=(ticket,epoch,step,ctx.delivered,until)
                try:
                    sent=menu_recovery.try_exit(ctx,(button.x,button.y))
                finally:
                    ctx._coffee_ending=None
                if not sent:
                    previous=None
                    if not checks.reread(ctx,"motion",frame,action="退出",pending=True):
                        timeout()
                    continue
                if not confirm:
                    opening=(ctx._last_click,button)
                break
            else:
                timeout()
    finally:
        ctx._coffee_leaving=None


def _after_five(ctx, frame, deadline):
    """第五份订单提交且第六杯已出现后才暂停，一次结束、一次确认，然后只看结算。"""
    # 门钮只依赖制作台与已完成的五次交单，不需要猜测正在移入的第六张菜单。
    from modules.coffee import coffee_targets
    from modules.recovery import menu_recovery
    from modules.control import screen_guard
    epoch=ctx.focus_epoch
    def observe(*,submitted=False):
        ctx.phase="coffee_play"
        if not submitted:
            clicks.failed(ctx,"coffee_transition",expected="结算",cup=5)
            restart.fail(ctx,"coffee_transition",expected="结算",cup=5)
        return _wait_coffee_result(ctx,deadline,submitted=True)
    # 只重读第六杯。暂时没看清时不重复交单、累计连击或按 Esc，若已经结算就交回本局。
    for fresh in retrying.samples(ctx,initial=frame,observe_only=True,deadline=deadline):
        if fresh is None:
            # 新位置的暗帧只消耗本步原有补读。取得同窗新图后只核实当前工位。
            continue
        if epoch!=ctx.focus_epoch:
            from modules.coffee.coffee_clicks import sync_round
            sync_round(ctx)
            if ctx._quote_epoch!=ctx.focus_epoch:
                raise RuntimeError("前台已变化，未发送五杯结束动作")
            epoch=ctx.focus_epoch
            if fresh is not ctx._frame or ctx.frame_epoch!=epoch:
                continue
        if time.monotonic()>=deadline:
            restart.fail(ctx,"coffee_transition",frame=fresh,cup=5)
        # 五杯成立后只检查第六杯入口。先排除真实结果页，不能因透出的货架和计时器向它发 Esc。
        # 第五次换单帧已有制作台标题。只有工序已变化时，才需要核实终页和暂停。
        view=_counter(fresh) or menu_page(vision.recognized(fresh),fresh).safe()
        if _paused(view):
            restart.fail(ctx,"coffee_pause",frame=fresh,paused=True)
        if coffee_targets.failed(view):
            restart.fail(ctx,"coffee_failed",frame=fresh,observed="结算")
        if not vision.clear_frame(fresh) or view.blocking_notice():
            continue
        result=_finish(view)
        if result==REWARD:
            return coffee_targets.claim(ctx,view,fresh)
        if result or view.has("营业完成","营业结束"):
            return _wait_coffee_result(ctx,deadline)
        if (coffee_targets.streak(ctx,view,fresh)
                and fresh is ctx._frame and epoch==ctx.frame_epoch==ctx.focus_epoch):
            before=ctx.delivered
            ctx.phase="coffee_end"
            ctx._coffee_ending=(ctx.coffee_ticket,epoch,"暂停",before,deadline)
            try:
                ctx.key("esc",.06)
            except (screen_guard.FrameUnclear,screen_guard.NavChanged,vision.TimedOverlay) as exc:
                ctx.check()
                if ctx.delivered!=before:
                    raise
                clicks.failed(ctx,"motion",frame=fresh,error=exc,action="暂停",cup=5)
                ctx.phase="coffee_play"
                continue
            finally:
                ctx._coffee_ending=None
            if ctx.delivered!=before+1:
                raise RuntimeError("五杯后暂停未核实，不重复按 Esc")
            break
    else:
        restart.fail(ctx,"coffee_transition",cup=5,expected="咖啡豆")
    # 暂停页未打开询问时可补点退出。确认只提交一次，已结算直接交还原领取逻辑。
    exit_confirmed=False
    opening=None
    for step in ("退出","确认"):
        ctx.check()
        until=min(deadline,ctx.end,time.monotonic()+screen_guard.STATIC_NAVIGATION)
        checks=ReadChecks(ctx,until)
        missing=False
        while time.monotonic()<until:
            checks.verify(ctx)
            if epoch!=ctx.focus_epoch:
                from modules.coffee.coffee_clicks import sync_round
                sync_round(ctx)
                if ctx._quote_epoch!=ctx.focus_epoch:
                    raise RuntimeError("结束营业时焦点变化，未继续")
                epoch=ctx.focus_epoch
                continue
            if time.monotonic()>=until:
                return observe()
            if missing and time.monotonic()-checks.origin.at>=1.5:
                if not checks.reread(ctx,"back",vars(ctx).get("_frame"),action="退出",cup=5):
                    return observe()
            missing=True
            ctx.wait(.075)
            frame=retrying.observe(ctx)
            if frame is None:
                continue
            closing=coffee_targets.closing_page(frame) if step=="确认" else None
            page=closing or menu_page(vision.recognized(frame),frame).safe()
            if time.monotonic()>=until:
                return observe()
            if coffee_targets.failed(page):
                if step=="确认" and not exit_confirmed:
                    confirm_press(ctx,frame,"coffee_end")
                restart.fail(ctx,"coffee_failed",frame=frame,observed="结算")
            if result := _finish(page):
                opening=None
                if result==REWARD:
                    if step=="确认" and not exit_confirmed:
                        confirm_press(ctx,frame,"coffee_end")
                    return coffee_targets.claim(ctx,page,frame)
                continue
            if opening:
                opening,repeated=_retry_pause_exit(ctx,checks,frame,page,opening)
                if repeated:
                    missing=False
                    continue
            button = _exit_button(page, step=="确认",frame=frame)
            if button is None or step=="确认" and closing is None:
                continue
            ctx.wait(.075)
            fresh=retrying.observe(ctx)
            if fresh is None or epoch!=ctx.focus_epoch:
                continue
            fresh_closing=coffee_targets.closing_page(fresh) if step=="确认" else None
            fresh_page=fresh_closing or vision.recognized(fresh).safe()
            if coffee_targets.failed(fresh_page):
                if step=="确认" and not exit_confirmed:
                    confirm_press(ctx,fresh,"coffee_end")
                restart.fail(ctx,"coffee_failed",frame=fresh,observed="结算")
            if _finish(fresh_page)==REWARD:
                if step=="确认" and not exit_confirmed:
                    confirm_press(ctx,fresh,"coffee_end")
                return coffee_targets.claim(ctx,fresh_page,fresh)
            if fresh_page.has("营业失败","营业完成","营业结束"):
                continue
            current=_exit_button(fresh_page,step=="确认",frame=fresh)
            if (step=="确认" and fresh_closing is None) or not _same_step(button,current,step=="确认"):
                continue
            if step=="确认" and not exit_confirmed:
                confirm_press(ctx,fresh,"coffee_end")
                exit_confirmed=True
            ctx._coffee_ending=(ctx.coffee_ticket,epoch,step,ctx.delivered,until)
            try:
                if menu_recovery.try_exit(ctx,(current.x,current.y)):
                    if step=="退出":
                        opening=(ctx._last_click,current)
                    break
            finally:
                ctx._coffee_ending=None
            if not checks.reread(ctx,"motion",fresh,action="退出",cup=5):
                return observe()
            missing=False
        else:
            return observe()
    return observe(submitted=True)


def _wait_coffee_result(ctx,deadline,*,submitted=False):
    """仅正常五杯目标成立或已观察到结算过场时等待结果。异常制作不得进入此分支。"""
    from modules.coffee import coffee_targets
    from modules.management.orchestration import feedback
    ticket=vars(ctx).get("coffee_ticket")
    # 仅持有本次原窗开局凭据的控制器能等到结算。接手局、开局不明和已提交领取均无此权限。
    if not ticket or vars(ctx).get("_sent") is not True or ctx.phase!="coffee_play":
        raise RuntimeError("咖啡营业画面没有及时更新，未重复输入")
    from modules.coffee.coffee_clicks import sync_round
    sync_round(ctx)
    coffee_targets.authorize(ctx,ticket)
    ctx._coffee_panel=None
    ctx._coffee_parts={}
    ctx.log("营业结果过场，核对本局结果")
    # 仅给正常结算过场留出原来的十五秒，继续制作或仍在倒计时均不得延长时限。
    last_seen=time.monotonic()
    until=min(deadline,last_seen+15)
    checks=ReadChecks(ctx,until,observe_result=submitted)
    while time.monotonic()<until:
        ctx.check()
        # 实测营业结束后送餐动画约 5 秒，期间没有按钮。继续轮询，出现终页即处理。
        if time.monotonic()-last_seen>=8:
            checks.wait(ctx,"coffee_transition",vars(ctx).get("_frame"),expected="结算",pending=True)
        ctx.wait(.35)
        frame=retrying.observe(ctx)
        checks.verify(ctx)
        if frame is None:
            continue
        # 已交出制作控制。透出的倒计时不代表停在制作台，必须先查本帧的结算、暂停和遮挡。
        page=menu_page(vision.recognized(frame),frame).safe()
        if _paused(page):
            restart.fail(ctx,"coffee_pause",frame=frame,paused=True,expected="结算")
        if coffee_targets.failed(page):
            if submitted:
                confirm_press(ctx,frame,"coffee_end")
            restart.fail(ctx,"coffee_failed",frame=frame,observed="结算")
        if page.blocking_notice() or page.has("请确认","是否结束","取消","放弃","补充","行程不足"):
            raise RuntimeError("等待营业结算时出现其他提示，未按领取")
        ctx.check()
        # 只把同一局的结果交给原来的双帧报价、余额、账号与临按检查。失败也只认完整失败页。
        result=_finish(page)
        if result==REWARD:
            if submitted:
                confirm_press(ctx,frame,"coffee_end")
            feedback.detail(ctx,"brew_finish")
            return coffee_targets.claim(ctx,page,frame)
        if result:
            # 标题可能早于报价和按钮出现。保持本局，不把过场送回制作台识别器。
            continue
        if _stage(page) is not None and time.monotonic()-last_seen>4:
            restart.fail(ctx,"coffee_transition",frame=frame,expected="结算")
    clicks.failed(ctx,"timeout",expected="结算",pending=True)
    restart.fail(ctx,"timeout",expected="结算")
