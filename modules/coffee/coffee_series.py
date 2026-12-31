"""日常营业逐关推进。依当前星数选关，逐局报价和核账，不自动充值、复刷或切到峰值。"""
from modules.recovery import clicks, retrying
from modules.coffee.coffee_clicks import Press, ReadChecks, confirm_press
import time

from modules.coffee import barista
from modules.coffee import coffee_locate as locate
from modules.control.vision import position,vision
from modules.management.resources import receipts


def _receipt_exit(page,frame=None):
    exits=[t for t in page.labels if t.text=="退出"]
    retry=locate.caption(page,("重新挑战",),(1122,959,1300,1025),frame=frame)
    if len(exits)>1 or not retry:
        return None
    left=exits[0] if exits else locate.local_text(frame,("退出",),(667,966,745,1012),similar=False) if frame is not None else None
    if (not left or left.sample or retry.sample or not left.bounds or not retry.bounds
            or left.bounds[2]>=retry.bounds[0] or not position.near(left.x,left.y,706,990)):
        return None
    if left.confidence<.48:
        if frame is None:
            return None
        boxes=locate.word_boxes(left,((667,967,745,1010),(675,963,738,1014)),locate.offset(left,706,990))
        text=vision.words_at(frame,*boxes)
        if not any(s=="退出" and q>.40 for s,q in text) or any(s and s!="退出" and locate.readable(q) for s,q in text):
            return None
    return left


def return_button(page,frame=None):
    """仅在领取完毕的双按钮画面上返回左侧退出。排除未领的跳过、右侧重开和其他活动。"""
    page.safe()
    if (page.blocking_notice() or page.has("跳过","是否","领取","消耗","支付","购买","补充","营业失败","竞秘")
            or not locate.caption(page,("营业完成",),(880,163,1040,235),frame=frame)
            or not locate.caption(page,("经营评分",),(789,213,925,284),frame=frame)
            or not locate.caption(page,("获得道具",),(884,362,1032,461),frame=frame)):
        return None
    # 领取后右按钮从中间移向右侧。退出两字在鼠标悬停时置信度略低，复核整组控件并限定中心。
    return _receipt_exit(page,frame)


def _left_exits(first,current):
    """两帧已分别确认同一种完整终页。重定位时要求左侧实测退出，不预先沿用旧落点。"""
    return all(t and t.text=="退出" and t.bounds and not t.sample and position.near(t.x,t.y,706,990)
               for t in (first,current))


def same_return(first,current,*,failed=False):
    """临按额外要求先前申请的点仍被新退出按钮覆盖。"""
    return _left_exits(first,current) and locate.same_button(first,current)


def _peak_receipt(page,frame):
    """峰值到账页没有评分行。要求中部单件 2000 和底部两个独立按钮。"""
    from modules.coffee.coffee_peak import _clear, _labels
    from modules.control.vision import vision
    if (not _clear(page) or page.has("经营评分","完成订单数量","点击空白","跳过","领取","消耗","是否","竞秘")
            or not _labels(page,frame,(("营业完成",(879,169,1041,232)),("获得道具",(888,395,1032,455)),
                                       ("重新挑战",(1122,959,1300,1025))))):
        return None
    amounts=[t for t in page.labels if position.inside(t.x,t.y,(884,576,1036,625)) and any(c.isdigit() for c in t.text)]
    if len(amounts)>1 or amounts and vision.decimal_text(amounts[0].text)!="2000":
        return None
    # 全页同样可能只留一个数的尾部。到账必须由实际完整数字与独立裁剪共同证明。
    digits=vision.local_value(frame,((919,585,1002,616),(921,588,999,615),(914,584,1007,618)),
                              r"[0-9]+",min_score=.55,require_bounds=True)
    if digits!="2000":
        return None
    return _receipt_exit(page,frame)


def collected(frame,*,peak=None):
    """原票决定唯一可用版式。快读与临按共用整页遮挡、费用及双按钮排他检查。"""
    if type(peak) is not bool or frame is None:
        return None
    page=vision.recognized(frame).safe()
    if peak:
        return _peak_receipt(page,frame)
    if page.has("完成订单数量","完成时间","点击空白","再次领取","双倍","结束经营"):
        return None
    return return_button(page,frame)


def _back_to_list(ctx,level,*,failed=False,press=None):
    """已核账才按左侧退出。失败页已经发过退出，只回读列表，不要求零星关得星。峰值无关号。"""
    from modules.control import screen_guard
    from modules.recovery import menu_recovery
    from modules.coffee import coffee_targets as barista_target
    ticket=vars(ctx).get("_failed_coffee_ticket" if failed else "_coffee_delivered")
    if (not ticket or ticket.level!=level or ticket.owner!=ctx.ledger.owner or ticket.owner!=ctx.energy_session.key
            or vars(ctx).get("coffee_ticket") is not None or vars(ctx).get("_payment") is not None
            or ticket in ctx.ledger.pending() or (level is None)!=(ticket.name=="peak")
            or (not barista_target._unclaimed(ctx) if failed else not receipts.coffee_settled(ctx,ticket))):
        return None
    sent=failed
    repeated=False
    # 退出已发后仍须确认结果。不得因制作阶段已结束而跳过列表回读，也不能越过任务截止。
    until=min(ctx.end,time.monotonic()+screen_guard.STATIC_NAVIGATION)
    previous=None
    epoch=ctx.focus_epoch
    # 先绑定本次已结清的返回阶段。首次看清退出键不代表已经输入，不能在此重置延迟轮次。
    if not failed:
        ctx.phase="coffee_report"
    checks=ReadChecks(ctx,until,observe_result=sent)
    frame=None
    waited=False
    while time.monotonic()<until:
        checks.verify(ctx)
        if epoch!=ctx.focus_epoch:
            previous=None
            epoch=ctx.focus_epoch
        if not waited and previous is None and time.monotonic()-checks.origin.at>=2.4:
            if not checks.reread(ctx,"back",frame,action="退出",pending=sent):
                return None
        waited=False
        frame=retrying.observe(ctx)
        checks.verify(ctx)
        if epoch!=ctx.focus_epoch:
            previous=None
            epoch=ctx.focus_epoch
        if frame is None or ctx.focus_epoch!=epoch or ctx.frame_epoch!=epoch or ctx.focus_pending.is_set():
            previous=None
            ctx.wait(.09)
            continue
        # 星级只是线索。退出只需同一模式、标题、关名、高亮和实际开局控件。
        # 回列表没有消费，不能因为新行的余额或价格仍在动画就把已结清的上一局卡在这里。
        levels=None
        if level is None or barista._tab(frame,False):
            page=barista.menu_page(vision.recognized(frame),frame).safe()
            if (not page.blocking_notice()
                    and not page.has("领取奖励","重新挑战","跳过并退出","营业完成","营业失败")):
                # 峰值领奖后按左侧退出，国服会直接回日常页。只有本局已结账且退出已发送才接收这种
                # 返回；用双页签、日常高亮、实际卡片、关名和开局文字核实，不把日常价签拿来核对峰值。
                # 页签只决定识别分支，完整布局由 _listing 核一次。本局已结清，下一局须独立核价。
                peak_visible=level is None and barista._tab(frame,True)
                try:
                    seen=barista._listing(page,frame,"peak" if peak_visible else "daily",view_only=True,
                                          read_quote=False)
                except barista.ListingMoving:
                    seen=None
                original=vars(ctx).get("_coffee_return")
                if seen and seen.button:
                    if level is None and seen.tag==barista.PEAK:
                        levels=barista.PEAK
                    elif (level is None and sent and not failed and ticket.name=="peak"
                            and original and original[0] is ticket and original[2] is None
                            and seen.tag==barista.DAILY and seen.measured and seen.name and seen.levels
                            and seen.selected is not None and 0<=seen.selected<len(seen.levels)
                            and receipts.coffee_settled(ctx,ticket)):
                        levels=seen.levels
                    elif (level is not None and seen.tag==barista.DAILY and seen.measured and seen.name
                            and len(seen.levels)>=level and (failed or seen.levels[level-1]>0)
                            and original and original[0] is ticket and original[2]==level-1):
                        # 实测第一关退出后客户端默认高亮第七关。只证明已经回到列表，不借新高亮认定刚才
                        # 的扣点、过关或下一关开局。原票已结清，下一次 select 仍须重新读关名和本关报价。
                        if seen.selected==level-1:
                            if original[1]==seen.name:
                                levels=seen.levels
                        elif sent and original[1]!=seen.name and 0<=seen.selected<len(seen.levels):
                            levels=seen.levels
                            ctx.log(f"第 {level} 关退出后列表默认高亮第 {seen.selected+1} 关，仅确认已返回，不开局")
        if levels:
            ctx.check()
            if frame is not ctx._frame or ctx.focus_epoch!=epoch or ctx.focus_pending.is_set():
                previous=None
                continue
            if (sent and not failed) or levels==previous:
                if sent:
                    confirm_press(ctx,frame,"coffee_failure" if failed else "coffee_report")
                if level is None and levels!=barista.PEAK:
                    ctx.log("已确认峰值结算退出后返回日常营业列表，仅离店，不开始日常关卡")
                else:
                    ctx.log("已确认返回"+("峰值营业" if level is None else "日常营业")+"列表")
                return levels
            previous=levels
        elif not sent:
            button=collected(frame,peak=ticket.name=="peak")
            if button and time.monotonic()<until:
                press=Press.before(ctx)
                sent=menu_recovery.try_exit(ctx,(button.x,button.y))
                if not sent:
                    if not checks.reread(ctx,"motion",frame,action="退出"):
                        return None
                    waited=True
                else:
                    checks=ReadChecks(ctx,until,observe_result=True)
            previous=None
        elif press and not repeated and checks.number<=retrying.MAX_RETRIES and time.monotonic()-press.at>2.4:
            # 仅限已结清的结果页左侧退出。不得走右侧挑战或跳过奖励。
            previous=None
            page=vision.recognized(frame).safe()
            button=barista_target.failed(page) if failed else collected(frame,peak=ticket.name=="peak")
            if button and not page.blocking_notice():
                clicks.failed(ctx,"back",frame=frame,action="退出",same_page=True)
                press.verify(ctx,frame)
                ctx.wait(.09)
                latest=retrying.observe(ctx)
                if latest is None:
                    continue
                press.verify(ctx,latest)
                view=vision.recognized(latest).safe()
                new=barista_target.failed(view) if failed else collected(latest,peak=ticket.name=="peak")
                if not _left_exits(button,new) or view.blocking_notice():
                    continue
                if press.epoch!=ctx.focus_epoch:
                    if not checks.reread(ctx,"motion",latest,action="退出",can_repeat=False):
                        return None
                    waited=True
                    continue
                if failed:
                    # 行程可能已经恢复。仍须是同一原票、零道具失败终页和同一左侧退出。
                    one,two=barista_target.balance(frame),barista_target.balance(latest)
                    if (ctx._failed_coffee_ticket is not ticket or ctx.focus_epoch!=ctx._quote_epoch
                            or not barista_target._unclaimed(ctx) or ctx._failed_coffee_balance is None
                            or view.blocking_notice() or ticket in ctx.ledger.pending()):
                        clicks.failed(ctx,"receipt",frame=latest,pending=True)
                        return None
                    if (one is None or one!=two or frame is latest or not barista_target._zero_failure(page,frame)
                            or not barista_target._zero_failure(view,latest)):
                        if not checks.reread(ctx,"receipt",latest,pending=True,action="退出"):
                            return None
                        waited=True
                        continue
                    ctx._failed_coffee_balance=two
                if (ticket.owner!=ctx.ledger.owner or ticket.owner!=ctx.energy_session.key
                        or ticket in ctx.ledger.pending() or ctx.coffee_ticket is not None or ctx._payment is not None):
                    clicks.failed(ctx,"receipt",frame=latest,pending=True)
                    return None
                # new 已由本帧对应的成功或失败终页入口实测。临按看护仍须从自己的新图验证原点。
                if time.monotonic()>=until:
                    break
                press=press.repeat_navigation(ctx,latest,"exit",(new.x,new.y),until)
                repeated=True
                checks=ReadChecks(ctx,until,observe_result=True)
        else:
            previous=None
        ctx.wait(.09)
    clicks.failed(ctx,"back",action="退出")
    return None


def progress(ctx,budget):
    """按本次总额仅推进有零星标记的关。同关仅在失败未扣且回列表后允许公共层重开一次，返回实际新增关数和已结清行程。"""
    if (type(budget) is not int or not 1<=budget<=barista.MAX_BUDGET or ctx.task_id!="coffee"
            or not ctx.paid or ctx.coffee_cost is not None or vars(ctx).get("coffee_ticket") is not None):
        raise ValueError("日常推关需单独设置本次行程上限")
    spent=completed=previous=0

    def report(reason):
        """追加本次新过关数与已核账的金额，待核对的金额绝不计为已结清。"""
        return f"日常营业 · 新通关 {completed} 关 · 已核账 {spent}/{budget} 点行程 · {reason}"

    def failed(code,reason):
        # 额度用完和真实未达标有明确结果。缺回执或关卡矛盾则须让公共层按失败处理。
        clicks.failed(ctx,code,frame=vars(ctx).get("_frame"),level=level,
                      pending=bool(vars(ctx).get("coffee_ticket") or vars(ctx).get("_payment")))
        raise RuntimeError(report(reason))

    for _ in range(barista.DAILY_LEVELS):
        ctx.check()
        if spent>=budget:
            return report("已到本次行程上限")
        # 不对旧关执行重复启动。选择行的动作不涉及开局，预算只取自已选行的最新价签。
        shot=barista.select(ctx,"daily")
        if shot is None:
            return report("当前开放关卡均已得星")
        level=shot.selected+1
        if level<=previous or shot.levels[level-1]!=0:
            failed("wrong_view","关卡进度没有推进，保留当前列表")
        if not shot.quote:
            failed("coffee_quote","未读清本关报价")
        amount,balance=shot.quote
        if amount>budget-spent or amount>balance:
            return report(f"第 {level} 关需要 {amount} 点，剩余预算或行程不足")
        ctx.log(f"咖啡推关 · 第 {level}/7 关 · 本关 {amount} 点 · 剩余额度 {budget-spent} 点")
        ctx.coffee_cost=amount
        try:
            reason=barista._start(ctx,"daily",level,amount,selected=shot)
        finally:
            # 即使在选关后被 F9 打断，也不把这一关的行程报价传给其他任务。
            ctx.coffee_cost=None
        if reason:
            return report(reason)
        token=ctx.coffee_ticket
        if (not token or token.name!="coffee" or token.level!=level or token.cost!=amount
                or not vars(ctx).get("_sent")):
            raise RuntimeError("本次开局记录不完整，未继续推关")
        previous=level
        ctx.phase="coffee_play"
        result=barista._play(ctx,"daily",False)
        ctx.log(result)
        if result==barista.UNMET:
            # 公共层已核实第二局零道具、未领和返回原关。保留先前实付，不再开局。
            return report(barista.UNMET)
        # 重开签发独立票据，仅将原关原价且已核账的新票计入本次预算。
        token=vars(ctx).get("_coffee_delivered")
        if not token or token.name!="coffee" or token.level!=level or token.cost!=amount:
            failed("receipt","原关未取得本局领取凭据，停止后续营业")
        if ctx.coffee_ticket is not None or not receipts.coffee_settled(ctx,token):
            failed("receipt","没有本局已核实的行程扣款，停止后续营业")
        levels=_back_to_list(ctx,level)
        # 实际扣费与是否得星是两件事。核账未完成时同账号行程继续锁定，不开下一局。
        if vars(ctx).get("coffee_ticket") is not None or not receipts.coffee_settled(ctx,token):
            failed("receipt","开局行程待核对，未继续推关")
        spent+=token.cost
        if not levels:
            ctx._menu_preserved="未核实原关得星列表，保留营业结算"
            failed("back","未看到原关得星的列表，保留结算")
        completed+=1
        ctx.log(f"咖啡推关 · 第 {level} 关 {levels[level-1]} 星 · 本次已用 {spent} 点行程")
        if len(levels)==barista.DAILY_LEVELS and all(levels):
            return report("日常营业 7 关均已得星")
    return report("已完成本次可推进的关卡")
