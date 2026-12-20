"""咖啡工坊的营业结果和退出。只在当前游戏窗口读取结算，不从历史截图决定交易。"""
from __future__ import annotations
import time

import vision


# 国服 1920×1080 结算页的余额比列表向右多约 114 像素。两个略有差别的裁框必须一致。
WALLET=((1741,40,1837,84),(1740,43,1838,80))
LEAVE=(706,990)


def balance(frame):
    """读取结算页的双框行程余额。两次数字或上限不吻合时返回 None。"""
    import barista
    return barista._funds(vision.words_at(frame,*WALLET))


def closing_page(frame):
    """从结束经营确认框固定四处识字，必须同时满足完整询问及两侧文字，不能借用离店对话框。"""
    boxes=((884,393,1034,443),(767,504,1158,557),(751,617,825,664),(1097,615,1164,665))
    seen=vision.words_at(frame,*boxes)
    if (len(seen)!=4 or [v.replace("?","？") for v,q in seen]!=["结束经营","是否结束当前的日常营业关卡？","取消","确认"]
            or min(q for v,q in seen[:2])<.68 or min(q for v,q in seen[2:])<.49):
        return None
    return vision.Page(tuple(vision.Label(v,(a+c)//2,(b+d)//2) for (v,q),(a,b,c,d) in zip(seen,boxes)))


def offer(page,frame,cost):
    """检查营业完成页、单份数量、空闲行程说明、三个固定按钮和实付价格。返回唯一领取点。"""
    import re
    from devtools import receipts
    page.safe()
    if (not receipts.valid_price(cost) or page.blocking_notice()
            or page.has("营业失败","放弃","确认","不足","充值","补充","再次领取","双倍")
            or not page.only(("营业完成",),(885,173,1036,231))
            or not page.only(("经营评分",),(802,215,920,282))
            or not page.only(("获得道具",),(888,365,1030,453))
            or not any("空闲行程" in t.text and "领取" in t.text and t.confidence>=.68
                       and 865<t.x<1055 and 603<t.y<693 for t in page.labels)
            or not page.only(("跳过并退出",),(522,964,710,1016))
            or not page.only(("重新挑战",),(895,961,1023,1017))):
        return None
    button=page.only(("领取奖励",),(1222,961,1372,1019))
    # 右侧按钮上方只有一个消耗数值。图标会被识成杂字，图标右侧的数字需要单独复核。
    prices=[v for v in page.labels if 1210<v.x<1390 and 912<v.y<962 and v.text.startswith("消耗")]
    if (not button or len(prices)!=1 or prices[0].confidence<.55
            or re.findall(r"[0-9]+",prices[0].text)!=[str(cost)]):
        return None
    boxes=((923,580,998,619),(926,581,997,623),(1330,918,1367,955),(1327,919,1370,957))
    values=vision.words_at(frame,*boxes)
    if (len(values)!=4 or not any(s=="1/1" and q>=.54 for s,q in values[:2])
            or not any(s==str(cost) and q>=.50 for s,q in values[2:])
            or any(s.isdecimal() and s!=str(cost) and q>=.52 for s,q in values[2:])):
        return None
    return 1299,990


def authorize(ctx,ticket):
    """要求本轮开局回执、同一窗口与账号、未动用的结算机会。拒绝接手局及任何旧账的自动补点。"""
    from devtools import daily_coffee,energy_clock,receipts
    start=vars(ctx).get("_coffee_opened")
    if (not isinstance(ticket,receipts.Ticket) or ticket.name not in receipts.COFFEE or not ctx.paid
            or not start or start[0] is not ticket or start[1] is not ctx.game
            or ticket is not vars(ctx).get("coffee_ticket") or ticket is not vars(ctx).get("_payment")
            or not ticket.owner or ctx.ledger.owner!=ticket.owner or ctx.energy_session.key!=ticket.owner
            or vars(ctx).get("_coffee_delivered") is not None or vars(ctx).get("_reward_quote") is not None
            or ticket not in ctx.ledger.pending() or ctx.focus_pending.is_set()
            or not 0<=time.time_ns()-ticket.stamp<900*1_000_000_000
            or energy_clock.day(ticket.stamp//1_000_000_000)!=energy_clock.day(int(time.time()))):
        raise RuntimeError("缺少本轮营业的唯一凭据，未领取奖励")
    if ctx.task_id=="daily_plan":
        run=vars(ctx).get("_daily_coffee")
        if (not daily_coffee.active(ctx) or run.ticket is not ticket or run.spent+ticket.cost>run.budget
                or run.prior!=(run.day.isoformat(),run.mode,ticket.stamp,run.spent+ticket.cost)
                or daily_coffee._record(run)!=run.prior):
            raise RuntimeError("本次咖啡与今日安排不一致，未领取")
    elif ctx.task_id!=ticket.name:
        raise RuntimeError("本次营业的模式改变，未领取")


def confirm_offer(ctx,page,frame):
    """输入看护在落点前复读本笔余额、原价和领取按钮。返回 1080p 客户区坐标。"""
    ticket=ctx.coffee_ticket
    authorize(ctx,ticket)
    if (ctx.phase!="coffee_claim" or ctx._sent is not False or ctx._coffee_epoch!=ctx.focus_epoch
            or balance(frame)!=ctx._coffee_before or not (button:=offer(page,frame,ticket.cost))):
        raise RuntimeError("营业奖励或行程余额已变化，未领取")
    return button


def commit(ctx):
    """正式按下前消耗唯一的领取机会。即使系统未回报点击结果也不再发第二次。"""
    ticket=ctx.coffee_ticket
    authorize(ctx,ticket)
    if ctx._coffee_epoch!=ctx.focus_epoch or ctx.phase!="coffee_claim" or ctx._sent is not False:
        raise RuntimeError("营业结算时发生切窗，未重试")
    ctx._coffee_opened=None
    ctx._coffee_delivered=ticket


def claim(ctx,page,frame):
    """核号、核价后只领一次本局奖励。无开局授权的接手制作只报告结果，不操作行程。"""
    from devtools import travel_clock
    ticket=vars(ctx).get("coffee_ticket")
    if ticket is None:
        return "营业完成 · 请自行决定是否领取"
    authorize(ctx,ticket)
    epoch=ctx.focus_epoch
    if (ctx._sent is not True or not offer(page,frame,ticket.cost)
            or ctx.energy_session.verify_account(ctx)!=ticket.owner or ctx.focus_epoch!=epoch):
        raise RuntimeError("本局结算页、价格或账号未核实，未按领取")
    before=balance(frame)
    reading=travel_clock.load(ctx.energy_session.book,ticket.owner)
    # 营业中可能自然恢复一点。只承认同号已观测过的时钟与结算前双框实读同时支持的变化。
    if (before!=ticket.before and not (before==ticket.before+1 and reading
            and reading.value==ticket.before and reading.projection(int(time.time()))[0]==before)):
        raise RuntimeError("开局与当前行程余额不符，保留现场")
    ctx.phase="coffee_claim"
    ctx._coffee_before=before
    ctx._coffee_epoch=epoch
    ctx._sent=False
    latest=ctx.frame()
    target=confirm_offer(ctx,vision.scan(latest),latest)
    ctx.click(*target)
    if ctx._sent is not True or vars(ctx).get("_coffee_delivered") is not ticket:
        raise RuntimeError("没有核实本次领取是否发出，未补点")
    ctx.log(f"营业完成 · 点击一次领取，实读行程 {before}/300 · 费用 {ticket.cost} 点")
    return collect_result(ctx,ticket)


def collect_result(ctx,ticket):
    """只观察本次领取后的行程，结果不明确时保留原始待核对项，绝不重发。"""
    from devtools import coffee_series,receipts,travel_clock
    ctx.phase="coffee_balance"
    expected=ctx._coffee_before-ticket.cost
    ctx._coffee_result=None
    count=0
    end=time.monotonic()+9
    while time.monotonic()<end:
        ctx.check()
        ctx.wait(.20)
        frame=ctx.frame()
        now=balance(frame)
        if now!=expected:
            # 正好跨过恢复刻度时，须有开局前校准过的进度和两次到账余额支持多出的这一点。
            old=travel_clock.load(ctx.energy_session.book,ticket.owner)
            if (now!=expected+1 or ctx._coffee_before!=ticket.before or not old
                    or old.value!=ticket.before or old.projection(int(time.time()))[0]!=ticket.before+1):
                count=0
                continue
        if coffee_series.collected(frame):
            count=count+1 if vars(ctx).get("_coffee_result")==now else 1
            ctx._coffee_result=now
            if count>=2:
                # 账本沿用旧版的“原报价减实付”格式；面板另记真正看到的余额，避免升级后丢失旧账。
                receipts.finish(ctx,ticket,ticket.before-ticket.cost)
                ctx.coffee_ticket=None
                return f"营业奖励已核账 · 行程 {ctx._coffee_before} → {now}"
        else:
            count=0
    return "营业奖励已申请一次 · 行程待核对"


def failed(page):
    """核对营业失败的完整布局。只返回左侧退出按钮，绝不点击右侧重新挑战。"""
    if (page.has("消耗","继续营业","领取","补充","支付","购买","是否","取消")
            or not page.only(("营业失败",),(891,180,1030,215))
            or not page.only(("经营评分",),(807,263,918,324))
            or not page.only(("营业失败，确认后退出","营业失败,确认后退出"),(855,640,1070,689))
            or not page.only(("重新挑战",),(1154,964,1279,1014))):
        return None
    return page.only(("退出",),(674,966,737,1010))


def exit_failure(ctx):
    """在两帧失败画面相符时点一次退出，返回点击前的行程。失败不重试，也不领任何奖励。"""
    value=None
    ctx.phase="coffee_failure"
    for _ in range(2):
        ctx.check()
        frame=ctx.frame()
        observed=balance(frame)
        if (observed is None or value is not None and observed!=value or not failed(vision.scan(frame))):
            raise RuntimeError("没有核实失败页及余额，保留现场")
        value=observed
    ctx.click(*LEAVE)
    ctx.log(f"营业失败，已退出，未重打。结算行程 {value}/300")
    return value


def settle_failure(ctx,frame):
    """仅处理本轮开局且游戏明确显示失败、余额原样的收据。接手与历史记录一律不处理。"""
    from devtools import receipts,travel_clock
    ticket=vars(ctx).get("coffee_ticket")
    if (not isinstance(ticket,receipts.Ticket) or ticket.name not in receipts.COFFEE
            or ticket is not vars(ctx).get("_payment") or vars(ctx).get("_sent") is not True
            or ticket not in ctx.ledger.pending() or ticket.owner!=ctx.ledger.owner
            or balance(frame)!=ticket.before or ctx.focus_epoch!=vars(ctx).get("_quote_epoch")):
        return False
    # 仅对原账号、连续两份失败报告和完全相同的余额解锁。跨恢复刻度时由用户确认。
    if ctx.energy_session.verify_account(ctx)!=ticket.owner:
        return False
    fresh=ctx.frame()
    if (not failed(vision.scan(fresh)) or balance(fresh)!=ticket.before
            or ctx.focus_pending.is_set() or ctx.focus_epoch!=ctx._quote_epoch):
        return False
    ctx.check()
    ctx.ledger.finish(ticket,"checked")
    ctx.coffee_ticket=ctx._payment=ctx._reward_delivery=None
    if (record:=vars(ctx).get("run_record")) is not None:
        record.pending.discard(ticket.stamp)
    travel_clock.save(ctx,ticket.owner,ticket.before)
    ctx.log(f"营业未达标，实读行程仍为 {ticket.before}/300。已核过本笔，未扣点")
    return True


def shop_exit(frame):
    """核实结束经营弹窗的标题、正文和两个按钮，返回退出坐标。绝不通用匹配“退出”。"""
    # 国服工坊列表返回后出现的专属提示。计时中退出、重开和领取的提示都不能命中。
    # 宽框可覆盖淡入时的字距。第二组避开按钮边缘，四块来自同帧且必须一起匹配。
    for boxes in (((884,393,1034,443),(767,504,1158,557),(751,617,825,664),(1097,615,1164,665)),
                  ((889,393,1027,440),(843,507,1073,550),(756,619,823,663),(1099,619,1166,663))):
        seen=vision.words_at(frame,*boxes)
        if (len(seen)==4 and [s.replace("?","？") for s,q in seen]==["结束经营","是否退出咖啡工坊？","返回","退出"]
                and min(q for s,q in seen[:2])>=.70 and min(q for s,q in seen[2:])>=.51):
            return 1132,641
    page=vision.scan(frame)
    if (page.only(("结束经营",),(896,393,1026,446))
            and page.only(("是否退出咖啡工坊?","是否退出咖啡工坊？"),(848,499,1074,556))
            and page.only(("返回",),(760,617,825,668)) and page.only(("退出",),(1095,622,1164,664))
            and not page.has("消耗","放弃","支付","立即领取","确定","重新")):
        return 1132,641
    return None


def return_city(ctx):
    """从已按过一次工坊返回的状态接续。仅确认一次离开列表，然后等待真实城市，不多按返回键。"""
    from devtools import affairs,duel
    start=time.monotonic()
    deadline=start+120
    sent=False
    while time.monotonic()<deadline:
        ctx.check()
        frame=duel.sample(ctx)
        if frame is None:
            ctx.wait(.09)
            continue
        if not sent and (point:=shop_exit(frame)):
            ctx.phase="coffee_shop_exit"
            ctx.wait(.075)
            if shop_exit(ctx.frame())!=point:
                # 确认弹窗仍可能正在淡入，此时还没有按退出。放弃这一帧即可。
                ctx.wait(.06)
                continue
            ctx.click(*point)
            sent=True
            ctx.log("已退出咖啡工坊，等待城市画面")
            ctx.wait(.6)
            continue
        # 第一帧可能只有“是否”，不要把工坊自己的过渡弹窗交给通用导航去否决。
        # 若没有弹窗，六秒后再核实是否已回城。确认过退出后只观察加载，不能重复发送。
        if not sent and time.monotonic()-start<6:
            ctx.wait(.08)
            continue
        if sent and any(s=="结束经营" for s,q in vision.words_at(frame,(884,393,1034,443))):
            ctx.wait(.1)
            continue
        data=affairs._scan(ctx,frame)
        if data and data[0].world():
            return data
        ctx.wait(.11)
    raise RuntimeError("暂未回到城市，未重复点击退出")


def revenue(frame):
    """只读制作页右上角营收。按数字位数选字框，排除前方纸币图标和帧率标记。"""
    import re
    # 所有数字右对齐。多一位的左缘约移动 19 像素，实机个位到千位采用相同高度。
    boxes=tuple((x,40,1873,84) for x in (1781,1799,1819,1838))
    values=[]
    for digits,(s,q) in zip((4,3,2,1),vision.words_at(frame,*boxes)):
        if q>=.55 and len(s)==digits and re.fullmatch(r"0|[1-9][0-9]*",s):
            values.append(int(s))
    return max(values) if values else None


def note_cup(ctx,frame,cups):
    """仅在新订单出现时核对本杯营收。须两帧稳定且较前值增加，断单或识别异常中断连单计数。"""
    import barista
    previous=vars(ctx).get("_coffee_score")
    score=revenue(frame)
    # 从前三位读数跳变到结算文字的时间很短，只有仍在豆子页才算交单成功。
    for _ in range(5):
        ctx.wait(.08)
        fresh=ctx.frame()
        value=revenue(fresh)
        if value is not None and value==score and (not cups or previous is None or value>previous):
            if barista._stage(barista._counter(fresh) or vision.scan(fresh))=="咖啡豆":
                break
        score=value
    else:
        score=None
    good=bool(cups and previous is not None and score is not None and 0<score-previous<900)
    ctx._coffee_chain=vars(ctx).get("_coffee_chain",0)+1 if good else 0
    # 全新开局的初值固定为零，有些字体会把 0 识成英文 O。接手局不使用此方法。
    ctx._coffee_score=0 if not cups and score is None else score
    if cups:
        ctx.log(f"实读营收 {score if score is not None else '待确认'} · 连续交单 {ctx._coffee_chain} 杯")


def streak(ctx,page,frame):
    """只有本次已三星第七关、五次连续增收且新订单已经出现，才可以查看提前结束面板。"""
    import barista
    ticket=vars(ctx).get("coffee_ticket")
    return bool(vars(ctx).get("_fast_perfect") is True and ctx.task_id in ("fast","daily_plan")
                and ticket and ticket.name=="fast" and ticket.level==7 and ticket is vars(ctx).get("_payment")
                and vars(ctx).get("_sent") is True and vars(ctx).get("_coffee_chain",0)>=5
                and barista._stage(page)=="咖啡豆" and revenue(frame)==ctx._coffee_score)


def heat_page(frame):
    """识别国服第三步“布粉”。按钮下方的火候控制、倒计时与深色表槽同时成立才交给按键逻辑。"""
    import re
    import numpy as np
    # 控制表位于屏幕偏右，加载或切换页面时通常缺少整列深色底。
    if np.mean(frame[310:753:4,1271:1286:3,:].max(axis=2)<65)<.65:
        return None
    # 配料页切到布粉时，左下步骤可能一直保留旧字样。先读槽边的精确火候提示，与横线高度交叉验证。
    try:
        goal,_=heat_level(frame)
    except RuntimeError:
        return None
    if 315<=goal<=756:
        labels=vision.words_at(frame,(1325,goal-22,1452,goal+22),(1320,goal-18,1451,goal+20),(910,26,1009,78))
        if (len(labels)==3 and any(s=="精确火候" and q>.57 for s,q in labels[:2])
                and re.fullmatch(r"[0-9][:：][0-5][0-9]",labels[2][0])):
            return vision.Page((vision.Label("精确火候",1384,goal),))
    rows=vision.words_at(frame,(40,859,110,901),(1668,993,1786,1038),(910,26,1009,78))
    if (len(rows)==3 and rows[0][0]=="布粉" and rows[1][0]=="火候控制"
            and min(q for v,q in rows[:2])>=.48 and re.fullmatch(r"[0-9][:：][0-5][0-9]",rows[2][0])):
        return vision.Page((vision.Label("布粉",76,877),vision.Label("火候控制",1726,1014)))
    return None


def heat_level(frame):
    """读取温度表上的目标线和加热区上缘。表空时以最低位置返回，弹窗、读数冲突或过暗均停止。"""
    import cv2
    import numpy as np
    vision.check_timed_panel(frame)
    # 国服实机槽口在 280 至 798 行，中央刻度由浅色细线和背景白带组成。
    gray=cv2.cvtColor(frame[288:786,1264:1293],cv2.COLOR_BGR2GRAY)
    dark=gray.mean(axis=1)
    white=gray.min(axis=1)
    stable=np.flatnonzero((white>68)&(dark>99))
    if not len(stable) or stable[-1]-stable[0]>25:
        raise RuntimeError("火候刻度尚未稳定，已松开")
    goal=288+int(np.median(stable))
    colors=frame[286:791,1268:1288].astype(np.int16)
    blue,green,red=cv2.split(colors)
    heated=np.flatnonzero(((red>145)&(red-green>40)&(red-blue>45)).sum(axis=1)>=11)
    return goal,286+int(heated[0]) if len(heated) else 792

