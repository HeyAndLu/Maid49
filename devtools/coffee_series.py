"""日常营业逐关推进。依当前星数选关，逐局报价和核账，不自动充值、复刷或切到峰值。"""
import time

import barista


def return_button(page):
    """仅在领取完毕的双按钮画面上返回左侧退出。排除未领的跳过、右侧重开和其他活动。"""
    page.safe()
    if (page.blocking_notice() or page.has("跳过","是否","领取","消耗","支付","购买","补充","营业失败","竞秘")
            or not page.only(("营业完成",),(880,163,1040,235))
            or not page.only(("经营评分",),(789,213,925,284))
            or not page.only(("获得道具",),(884,362,1032,461))
            or not page.only(("重新挑战",),(1122,959,1300,1025))):
        return None
    # 领取后右按钮从中间移向右侧。退出两字在鼠标悬停时置信度略低，复核整组控件并限定中心。
    exits=[t for t in page.labels if t.text=="退出" and t.confidence>=.48 and 690<t.x<723 and 976<t.y<1005]
    return exits[0] if len(exits)==1 else None

def collected(frame):
    """返回结算后的退出按钮。只读五个实机小框，有歧义才用全页复核。"""
    import vision
    boxes=((883,175,1034,223),(802,223,919,270),(908,400,1011,449),(667,967,745,1010),(1158,967,1270,1010))
    labels=vision.words_at(frame,*boxes)
    if (len(labels)==5 and tuple(s for s,q in labels)==("营业完成","经营评分","获得道具","退出","重新挑战")
            and min(q for s,q in labels[:3])>.61 and labels[3][1]>.40 and labels[4][1]>.56):
        return vision.Label("退出",706,990)
    return return_button(vision.scan(frame).safe())


def _back_to_list(ctx,level,*,failed=False):
    """已核账才按左侧退出。失败页已经发过退出，只回读列表，不要求零星关得星。峰值无关号。"""
    import vision
    from devtools import menu_recovery
    ticket=vars(ctx).get("_failed_coffee_ticket" if failed else "_coffee_delivered")
    if (not ticket or ticket.level!=level or ticket.owner!=ctx.ledger.owner or ticket.owner!=ctx.energy_session.key
            or vars(ctx).get("coffee_ticket") is not None or vars(ctx).get("_payment") is not None
            or ticket in ctx.ledger.pending() or (level is None)!=(ticket.name=="peak")):
        return None
    sent=failed
    changes=0
    until=time.monotonic()+22
    previous=None
    epoch=ctx.focus_epoch
    while time.monotonic()<until:
        ctx.check()
        frame=vision.observe(ctx)
        if frame is None or ctx.focus_epoch!=epoch or ctx.frame_epoch!=epoch or ctx.focus_pending.is_set():
            epoch=ctx.focus_epoch
            previous=None
            ctx.wait(.09)
            continue
        levels=None
        if level is None:
            page=barista.menu_page(vision.recognized(frame),frame).safe()
            if not page.blocking_notice():
                levels=barista.peak_state(page,frame)
        elif (rows:=barista.inspect_levels(frame)) and barista.menu_label(frame) and len(rows)>=level:
            text=vision.words_at(frame,(83,96,273,153))
            if (failed or rows[level-1]>0) and ((text and vision.page_word(*text[0],(barista.DAILY,)))
                    or vision.recognized(frame).safe().only((barista.DAILY,),(80,92,252,164))):
                levels=rows
        if levels:
            if levels==previous:
                page=barista.menu_page(vision.recognized(frame),frame).safe()
                ctx.check()
                if (ctx.focus_epoch==epoch and not ctx.focus_pending.is_set() and not page.blocking_notice()
                        and not page.has("领取奖励","重新挑战","跳过并退出","营业完成","营业失败")):
                    ctx.log("已确认返回"+("峰值营业" if level is None else "日常营业")+"列表")
                    return levels
            previous=levels
        elif not sent:
            button=collected(frame)
            if button:
                ctx.phase="coffee_report"
                sent=menu_recovery.try_exit(ctx,(button.x,button.y))
                if not sent:
                    changes+=1
                    if not vision.wait_retry(ctx,changes,deadline=until):
                        return None
            previous=None
        else:
            previous=None
        ctx.wait(.09)
    return None


def progress(ctx,budget):
    """按本次总额仅推进有零星标记的关。每个关号最多开局一次，返回实际新增关数和已结清行程。"""
    if (type(budget) is not int or not 1<=budget<=barista.MAX_BUDGET or ctx.task_id!="coffee"
            or not ctx.paid or ctx.coffee_cost is not None or vars(ctx).get("coffee_ticket") is not None):
        raise ValueError("日常推关需单独设置本次行程上限")
    spent=completed=previous=0

    def report(reason):
        """追加本次新过关数与已核账的金额，待核对的金额绝不计为已结清。"""
        return f"日常营业 · 新通关 {completed} 关 · 已核账 {spent}/{budget} 点行程 · {reason}"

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
            return report("关卡进度没有推进，保留当前列表")
        if not shot.quote:
            return report("未读清本关报价")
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
        if ctx.coffee_ticket is not None or vars(ctx).get("_coffee_delivered") is not token:
            return report("没有本局已核实的行程扣款，停止后续营业")
        levels=_back_to_list(ctx,level)
        # 实际扣费与是否得星是两件事。核账未完成时同账号行程继续锁定，不开下一局。
        if vars(ctx).get("coffee_ticket") is not None:
            return report("开局行程待核对，未继续推关")
        spent+=amount
        if not levels:
            return report("未看到原关得星的列表，保留结算")
        completed+=1
        ctx.log(f"咖啡推关 · 第 {level} 关 {levels[level-1]} 星 · 本次已用 {spent} 点行程")
        if len(levels)==barista.DAILY_LEVELS and all(levels):
            return report("日常营业 7 关均已得星")
    return report("已完成本次可推进的关卡")
