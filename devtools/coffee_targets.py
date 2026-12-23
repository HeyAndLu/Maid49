"""咖啡工坊的营业结果和退出。只在当前游戏窗口读取结算，不从历史截图决定交易。"""
from __future__ import annotations
import time

import vision


# 国服 1920×1080 结算页的余额比列表向右多约 114 像素。两个略有差别的裁框必须一致。
WALLET=((1741,40,1837,84),(1740,43,1838,80))
LEAVE=(706,990)


def balance(frame):
    """在当前结果页交叉核对行程。主框缺字才用稍宽的两框，明确的读数冲突绝不覆盖。"""
    import barista,re
    first=vision.words_at(frame,*WALLET)
    original=barista._funds(first)
    if original is not None:
        return original
    # 1080p 结算页的三位数紧贴斜杠。左界在行程图标外，右界位于加号前，仍要两框同值。
    extra=vision.words_at(frame,(1736,40,1841,81),(1739,44,1841,78))
    values={s for s,q in (*first,*extra) if q>=.71 and re.fullmatch(r"[0-9]{1,3}/300",s)}
    return barista._funds(extra) if len(values)==1 else None


def closing_page(frame):
    """从结束经营确认框固定四处识字，必须同时满足完整询问及两侧文字，不能借用离店对话框。"""
    boxes=((884,393,1034,443),(767,504,1158,557),(751,617,825,664),(1097,615,1164,665))
    seen=vision.words_at(frame,*boxes)
    if (len(seen)!=4 or [v.replace("?","？") for v,q in seen]!=["结束经营","是否结束当前的日常营业关卡？","取消","确认"]
            or min(q for v,q in seen[:2])<.68 or min(q for v,q in seen[2:])<.49):
        return None
    return vision.Page(tuple(vision.Label(v,(a+c)//2,(b+d)//2) for (v,q),(a,b,c,d) in zip(seen,boxes)))


# 由国服 1080p 营业结算页量取。前两个框都是同一份数，后两框只覆盖行程图标右侧的单价。
_COUNT_PRICE=((923,580,998,619),(926,581,997,623),(1330,918,1367,955),(1327,919,1370,957))
# 标题、星级行、道具标题、说明和三个按钮必须分处原位置。文字断行时以同帧局部框补读。
_REPORT=(("营业完成",(885,173,1036,231),(883,175,1034,223)),
         ("经营评分",(802,215,920,282),(802,223,919,270)),
         ("获得道具",(888,365,1030,453),(908,382,1011,429)),
         ("跳过并退出",(522,964,710,1016),(552,967,695,1010)),
         ("重新挑战",(895,961,1023,1017),(900,967,1020,1010)),
         ("领取奖励",(1222,961,1372,1019),(1238,967,1358,1010)))


def _read_price_digits(frame):
    """单独读出领取按钮上方的标价。返回有独立字形依据的数字和缺失原因，不接受外部期望值。"""
    import cv2,numpy as np,re
    # 白色行程票边缘会进入定宽价格框。只看价格行最右一组白色笔画，
    # 不将图标与「消耗」的文字送进数字识别器。1080p 中一位数中心约 1348，两位数右边界略靠右。
    x0,y0=1328,919
    gray=cv2.cvtColor(frame[y0:953,x0:1391],cv2.COLOR_BGR2GRAY)
    strokes=(gray>155).sum(axis=0)
    seen=np.flatnonzero(strokes>=2)
    if not len(seen) or not 1344<=x0+int(seen[-1])<=1379:
        return None,"标价右边界"
    # 数字内部笔画允许一个空列。价格与左侧票根分开，出现第二个数字时不能只取尾数。
    groups=[part for part in np.split(seen,np.where(np.diff(seen)>2)[0]+1) if len(part)]
    last=groups[-1]
    if len(groups)>=2 and int(groups[-2][-1])+x0>=1340 and int(last[0]-groups[-2][-1])<=8:
        last=np.concatenate((groups[-2],last))
    left,right=int(last[0]),int(last[-1])+1
    width=right-left
    if (x0+left<1334 or strokes[left:right].max()<7 or
            not (5<=width<=16 or 17<=width<=32)):
        return None,"标价笔画"
    length=1 if width<=16 else 2
    # 借用日常标价的窄框和略宽框，保留整段字形；还要有不同边界的两份读数一致。
    boxes=tuple((x0+left-pad,top,x0+right+pad,bottom) for pad,top,bottom in
                ((3,918,955),(5,919,954),(4,921,951),(2,917,955),(6,920,953)))
    seen=vision.words_at(frame,*boxes)
    # 单个白字在国服价签常只有 0.49，沿用 _quote 的 0.45 最低分；两位数要求 0.60。
    values=[s for s,q in seen if q>=(.45 if length==1 else .60) and re.fullmatch(r"[1-9][0-9]?",s)]
    if len(values)<2 or len(set(values))!=1 or len(values[0])!=length:
        return None,"单价数字"
    return values[0],None


def _report(page,frame):
    """读取本帧全部结算标记，返回唯一标价、缺少的固定标记、是否使用局部补读。没有输入权限。"""
    import re
    from devtools import receipts
    page.safe()
    if page.blocking_notice() or page.has("营业失败","放弃","确认","不足","充值","补充","再次领取","双倍"):
        return None,("其他提示",),False
    missing=[]
    # 同一按钮出现两次属于页面叠加，不能用局部框掩盖。仅完全没识别到时允许按位置重读。
    absent=[]
    for name,region,crop in _REPORT:
        labels=page.buttons((name,),region)
        if len(labels)>1:
            return None,("重复按钮",),False
        if not labels:
            absent.append((name,crop))
    wording=any("空闲行程" in t.text and "领取" in t.text and t.confidence>=.68
                and 865<t.x<1055 and 603<t.y<693 for t in page.labels)
    # 价格中间有行程图标，整行可能拆成「消耗」和数字两块。拆行时必须看到前缀和两份相同的数字。
    line=[t for t in page.labels if 1210<t.x<1390 and 912<t.y<962 and t.confidence>=.55]
    captions=[t.text for t in line if t.text.startswith("消耗")]
    if len(captions)>1:
        return None,("重复价格",),False
    prefix=bool(captions)
    amounts={s for t in line for s in re.findall(r"[0-9]+",t.text) if t.text.startswith("消耗") or t.text.isdecimal()}
    boxes=[*_COUNT_PRICE,*(box for name,box in absent)]
    if not wording:
        boxes.extend(((745,623,1174,667),(753,626,1168,662)))
    if not prefix:
        boxes.append((1234,917,1309,956))
    rows=vision.words_at(frame,*boxes)
    if len(rows)!=len(boxes):
        return None,("结算文字",),False
    for (name,_),(word,q) in zip(absent,rows[4:]):
        if word!=name or q<.65:
            missing.append(name)
    if not wording and not any("空闲行程" in s and "领取" in s and q>=.68
                               for s,q in rows[4+len(absent):6+len(absent)]):
        missing.append("行程说明")
    if not prefix and (rows[-1][0].rstrip("：:")!="消耗" or rows[-1][1]<.65):
        missing.append("消耗标记")
    counts={s for s,q in rows[:2] if q>=.54 and re.fullmatch(r"[0-9]+/[0-9]+",s)}
    digits=[s for s,q in rows[2:4] if s.isascii() and s.isdecimal() and q>=.50]
    # 同价同量必须出现在本局领取按钮上方。明确冲突不能挑选其中一个能通过的识别结果。
    if counts-{"1/1"} or len(amounts.union(digits))>1:
        raise RuntimeError("本局咖啡份数或标价冲突，未点击领取")
    if not counts:
        missing.append("份数")
    cost=None
    if digits and (digits[0] in amounts or len(digits)==2) and len(digits[0])<=2:
        if receipts.valid_price(int(digits[0])) and str(int(digits[0]))==digits[0]:
            cost=int(digits[0])
    if cost is None:
        # 旧框缺字时在同一帧以完整笔画重新定位。不能把明确的不同价格当成噪声。
        value,reason=_read_price_digits(frame)
        if value and (amounts.union(digits)-{value}):
            raise RuntimeError("本局咖啡份数或标价冲突，未点击领取")
        if value and receipts.valid_price(int(value)):
            cost=int(value)
        else:
            missing.append(reason or "行程单价")
    return cost,tuple(missing),bool(absent or not wording or not prefix or not amounts)


def offer(page,frame,cost):
    """核对本局唯一的单份价格，返回已确认的右侧领取目标。报价不一致时拒绝提交。"""
    from devtools import receipts
    if not receipts.valid_price(cost):
        return None
    price,missing,_=_report(page,frame)
    if price is not None and cost!=price:
        raise RuntimeError("本局咖啡标价与开局不一致，未点击领取")
    return None if missing or price!=cost else (1299,990)


def preview_report(ctx):
    """只选关遇到未退出的营业报告时，返回同号双帧报价和余额，不授予领取、退出或开局权限。"""
    from devtools import travel_clock
    if ctx.task_id!="coffee_preview" or ctx.paid or vars(ctx).get("_payment"):
        return None
    previous=None
    failures=()
    found=False
    epoch=ctx.focus_epoch
    for frame in vision.pairs(ctx):
        if frame is None:
            previous=None
            continue
        if not found:
            # 不在结果页时只看标题小框，不对普通列表、城市或其他活动发额外输入。
            title=vision.words_at(frame,(883,175,1034,223),(881,172,1040,228))
            if not any(s=="营业完成" and q>=.60 for s,q in title):
                # 整张报告有时比页标题先出现。只凭已明确的其他起点提前交回，否则继续查原报告。
                import barista
                from devtools import panels
                intro=vision.fixed_page(frame,panels.BOXES["agenda"][:3])
                if (vision.exploration(frame) or intro.main_menu() or barista.menu_label(frame)):
                    return None
                continue
            found=True
        page=vision.recognized(frame)
        cost,missing,filled=_report(page,frame)
        wallet=balance(frame)
        failures=missing+(() if wallet is not None else ("行程余额",))
        ctx.check()
        if ctx.focus_pending.is_set() or ctx.focus_epoch!=epoch:
            raise RuntimeError("结算页焦点变化，未操作")
        if failures:
            previous=None
            continue
        if previous==(cost,wallet):
            travel_clock.observe(ctx,wallet)
            return f"营业完成 · 1 份 · 需要 {cost} 点 · 当前 {wallet}/300 · 只读，未领奖或选关"
        previous=cost,wallet
    if found:
        ctx.log("已保留营业结果，未读清"+("、".join(failures) if failures else "连续两帧报价"))
        raise RuntimeError("咖啡结算读数未稳定，未选关或领取")
    return None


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


def recovery_control(frame):
    """只认原国服暂停页的继续制作，或日常营业结束询问的取消。与退出工坊、重开、结算均分开。"""
    import barista
    page=vision.recognized(frame).safe()
    if page.has("领取","放弃","重置","重新挑战","行程不足","补充","消费","消耗","竞秘","教学"):
        return None
    if page.has("结束经营","是否结束当前","取消"):
        confirm=closing_page(frame)
        if confirm and barista._exit_button(confirm,True):
            return confirm.only(("取消",),(736,596,843,686))
        return None
    if (not page.blocking_notice() and not page.has("确定","确认","是否")
            and page.has("暂停中") and barista._exit_button(page,False)):
        return page.only(("继续制作",),(117,855,281,941))
    return None


def can_pause(frame):
    """主动刷新只限倒计时仍在、两排均未勾选的选豆台。不能从配料、计时操作或结算页使用。"""
    import barista
    if not vision.clear_frame(frame) or barista._marks(frame,"咖啡豆"):
        return False
    counter=barista._counter(frame)
    if not counter or barista._stage(counter)!="咖啡豆":
        return False
    page=vision.recognized(frame).safe()
    return not page.blocking_notice() and not page.has(*barista._DIALOG,"继续制作","确定","重开","规则说明")


def check_recovery(ctx,frame,*,fresh):
    """看护两次核对本局、同一窗口、同一前台代次和唯一动作。票据只认证原局，恢复绝不签发新票。"""
    mark=vars(ctx).get("_coffee_recovery")
    if (not mark or ctx.phase!="coffee_recover" or mark[0] is not ctx._frame or ctx.frame_epoch!=mark[1]
            or ctx.focus_epoch!=mark[1] or ctx.delivered!=mark[2] or time.monotonic()>=mark[5]
            or vars(ctx).get("_sent") is not True or ctx.focus_pending.is_set() or ctx.stop.is_set()
            or any(vars(ctx).get(k) is not None for k in ("_brewing","_coffee_choice","_reward_quote"))):
        return False
    authorize(ctx,mark[3])
    if not fresh:
        return frame is mark[0]
    if mark[4] is None:
        return mark[3].name=="coffee" and can_pause(frame)
    target=recovery_control(frame)
    return bool(target and target.text==mark[4].text and mark[4].near(target))


def repair(ctx,frame,deadline,*,refresh=False):
    """有原局凭据才可尝试一次操作。未送出时可退避重读，已送出只等画面变化。返回是否实际执行。"""
    from devtools import feedback,menu_recovery,screen_guard
    ticket=vars(ctx).get("coffee_ticket")
    if (not ticket or ctx.phase!="coffee_play" or vars(ctx).get("_sent") is not True
            or frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch or time.monotonic()>=deadline):
        return False
    ctx.check()
    authorize(ctx,ticket)
    count=getattr(ctx.stop,"_maid49_menu_returns",0)
    if refresh:
        if count>=menu_recovery.LIMIT or ticket.name!="coffee" or not can_pause(frame):
            return False
        button=None
        action="暂停重读"
    else:
        button=recovery_control(frame)
        if not button:
            return False
        action=button.text
    # 退出询问可能先回到暂停，再回制作台。每层在看见下一个已知状态前只发一次。
    if action in ctx._coffee_repaired:
        return False
    epoch=ctx.frame_epoch
    before=ctx.delivered
    ctx._coffee_recovery=(frame,epoch,before,ticket,button,deadline)
    ctx.phase="coffee_recover"
    try:
        if refresh:
            ctx.key("esc",.06)
        else:
            ctx.click(button.x,button.y)
    except (screen_guard.NavChanged,screen_guard.FrameUnclear,vision.TimedOverlay):
        ctx.check()
        if ctx.delivered!=before:
            raise
        ctx._coffee_drift+=1
        if not vision.wait_retry(ctx,ctx._coffee_drift,deadline=deadline):
            raise RuntimeError("营业暂停页多次变化，未确认可继续的按钮") from None
        return False
    finally:
        ctx._coffee_recovery=None
        ctx.phase="coffee_play"
    if ctx.delivered!=before+1:
        raise RuntimeError("未核实暂停恢复的输入结果，不重复发送")
    ctx._coffee_repaired.add(action)
    ctx._coffee_drift=0
    ctx._coffee_panel=None
    ctx._coffee_parts={}
    if refresh:
        ctx.stop._maid49_menu_returns=count+1
        feedback.detail(ctx,"brew_pause")
        ctx.log(f"咖啡制作 · 选豆多次未读清，按 Esc 暂停重读 {count+1}/{menu_recovery.LIMIT}，不弃局")
    else:
        feedback.detail(ctx,"brew_resume")
        ctx.log(f"咖啡制作 · 已按「{action}」，保留本局和已选材料")
    ctx.wait(.18)
    return True


def confirm_offer(ctx,page,frame):
    """输入看护在落点前复读本笔余额、原价和领取按钮。返回 1080p 客户区坐标。"""
    ticket=ctx.coffee_ticket
    authorize(ctx,ticket)
    if ctx.phase!="coffee_claim" or ctx._sent is not False or ctx._coffee_epoch!=ctx.focus_epoch:
        raise RuntimeError("营业奖励或行程余额已变化，未领取")
    current=balance(frame)
    if current is not None and current!=ctx._coffee_before:
        raise RuntimeError("结算前的行程余额已改变，未领取")
    button=offer(page,frame,ticket.cost)
    if current is None or not button:
        # 只把本帧的缺字交给临按复读，不能重新进入领取流程。费用与账号每次都按原凭据验证。
        from devtools import screen_guard
        raise screen_guard.FrameUnclear("本局营业报价仍在显现，未按领取")
    return button


def commit(ctx):
    """正式按下前消耗唯一的领取机会。即使系统未回报点击结果也不再发第二次。"""
    ticket=ctx.coffee_ticket
    authorize(ctx,ticket)
    if ctx._coffee_epoch!=ctx.focus_epoch or ctx.phase!="coffee_claim" or ctx._sent is not False:
        raise RuntimeError("营业结算时发生切窗，未重试")
    ctx._coffee_opened=None
    ctx._coffee_delivered=ticket


def _stable_offer(ctx,ticket,page,frame,epoch):
    """确认同一局的两张连续成功页、原报价与余额。中间核实原号，返回核实后的末帧与实际余额。"""
    from devtools import travel_clock
    reading=travel_clock.load(ctx.energy_session.book,ticket.owner)
    previous=None
    # 确认两帧相同报价再核实原账号。此处仅观察，不重开、退出或发出领取。
    for image in vision.pairs(ctx,initial=frame):
        authorize(ctx,ticket)
        if ctx._sent is not True or ctx.focus_epoch!=epoch:
            raise RuntimeError("营业开局记录或前台已变化，未领取")
        if image is None or image is not ctx._frame or ctx.frame_epoch!=epoch:
            previous=None
            continue
        current=page if image is frame else vision.recognized(image)
        if current.safe().blocking_notice() or current.has("营业失败","放弃","确认","不足","再次领取","双倍"):
            raise RuntimeError("结算有其它提示，保留本局记录，未按领取")
        before=balance(image)
        if before is None:
            previous=None
            continue
        # 游戏中的自然恢复只接受本号校准过的一点，余额冲突不能靠等到下一帧抹平。
        if before!=ticket.before and not (before==ticket.before+1 and reading
                and reading.value==ticket.before and reading.projection(int(time.time()))[0]==before):
            raise RuntimeError("开局与当前行程余额不符，保留现场")
        price,missing,filled=_report(current,image)
        if price is not None and price!=ticket.cost:
            raise RuntimeError("本局咖啡标价与开局不一致，未点击领取")
        if missing or price!=ticket.cost:
            if missing and missing!=vars(ctx).get("_coffee_missing"):
                ctx._coffee_missing=missing
                ctx.log("结算页正在补读"+"、".join(missing))
            previous=None
            continue
        if previous==before:
            return current,image,before
        if ctx.energy_session.verify_account(ctx)!=ticket.owner or ctx.focus_epoch!=epoch:
            raise RuntimeError("营业结算原账号未核实，保留本次记录")
        previous=before
    raise RuntimeError("咖啡结算读数未稳定，未按领取")


def claim(ctx,page,frame):
    """核号、核价后只领一次本局奖励。无开局授权的接手制作只报告结果，不操作行程。"""
    from devtools import travel_clock
    ticket=vars(ctx).get("coffee_ticket")
    if ticket is None:
        return "营业完成 · 请自行决定是否领取"
    authorize(ctx,ticket)
    epoch=ctx.focus_epoch
    confirmed,latest,before=_stable_offer(ctx,ticket,page,frame,epoch)
    ctx.phase="coffee_claim"
    ctx._coffee_before=before
    ctx._coffee_epoch=epoch
    ctx._sent=False
    target=confirm_offer(ctx,confirmed,latest)
    ctx.click(*target)
    if ctx._sent is not True or vars(ctx).get("_coffee_delivered") is not ticket:
        raise RuntimeError("没有核实本次领取是否发出，未补点")
    ctx.log(f"营业完成 · 点击一次领取，实读行程 {before}/300 · 费用 {ticket.cost} 点")
    return collect_result(ctx,ticket)


def collect_result(ctx,ticket):
    """只观察本次领取后的行程，不推算结果，不重复发出领取。"""
    from devtools import coffee_series,receipts,travel_clock
    ctx.phase="coffee_balance"
    expected=ctx._coffee_before-ticket.cost
    ctx._coffee_result=None
    count=0
    epoch=ctx.focus_epoch
    end=time.monotonic()+18
    while time.monotonic()<end:
        ctx.check()
        ctx.wait(.20)
        # 已经点过领取。暗帧只断开两帧一致的证据，绝不重发或替它写入预计余额。
        frame=next(vision.samples(ctx,attempts=1))
        if (frame is None or epoch!=ctx.focus_epoch or epoch!=ctx.frame_epoch
                or frame is not ctx._frame or ctx.focus_pending.is_set()):
            epoch=ctx.focus_epoch
            count=0
            continue
        now=balance(frame)
        if now!=expected:
            # 正好跨过恢复刻度时，须有开局前校准过的进度和两次到账余额支持多出的这一点。
            old=travel_clock.load(ctx.energy_session.book,ticket.owner)
            if (now!=expected+1 or ctx._coffee_before!=ticket.before or not old
                    or old.value!=ticket.before or old.projection(int(time.time()))[0]!=ticket.before+1):
                count=0
                continue
        if coffee_series.collected(frame):
            ctx.check()
            if epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
                count=0
                continue
            count=count+1 if vars(ctx).get("_coffee_result")==now else 1
            ctx._coffee_result=now
            if count>=2:
                # 按原单价记本轮消费，面板另存游戏实际读数，保留自然恢复。
                receipts.finish(ctx,ticket,ticket.before-ticket.cost)
                ctx.coffee_ticket=None
                return f"营业奖励已核账 · 行程 {ctx._coffee_before} → {now}"
        else:
            count=0
    return "已按一次领取 · 行程以下次刷新为准"


def failed(page):
    """核对营业失败的完整布局。只返回左侧退出按钮，绝不点击右侧重新挑战。"""
    if (page.has("消耗","继续营业","领取","补充","支付","购买","是否","取消")
            or not page.only(("营业失败",),(891,180,1030,215))
            or not page.only(("经营评分",),(807,263,918,324))
            or not page.only(("营业失败，确认后退出","营业失败,确认后退出"),(855,640,1070,689))
            or not page.only(("重新挑战",),(1154,964,1279,1014))):
        return None
    return page.only(("退出",),(674,966,737,1010))


def _no_debit(ctx,ticket,value):
    """只承认原余额，或本号原有行程时钟已能解释且画面实读的一点自然恢复。"""
    from devtools import travel_clock
    if value==ticket.before:
        return True
    if value!=ticket.before+1:
        return False
    clock=travel_clock.load(ctx.energy_session.book,ticket.owner)
    return bool(clock and clock.value==ticket.before and clock.stamp<=ticket.stamp//1_000_000_000
                and clock.projection(int(time.time()))[0]==value)


def _failed_balance(ctx,ticket,*,expected=None):
    """只读失败布局与行程。明确冲突立即拒绝，缺帧清空连续计数，成功返回两帧相同的余额。"""
    epoch=ctx.focus_epoch
    count=0
    for image in vision.pairs(ctx):
        if ctx.focus_epoch!=epoch or ctx.focus_pending.is_set():
            return None
        if image is None or image is not ctx._frame or ctx.frame_epoch!=epoch:
            count=0
            continue
        page=vision.recognized(image).safe()
        observed=balance(image)
        if observed is not None and (expected is not None and observed!=expected or
                                     expected is None and not _no_debit(ctx,ticket,observed)):
            return None
        if page.blocking_notice() or page.has("领取","购买","放弃","消耗"):
            return None
        if not failed(page) or observed is None:
            count=0
            continue
        expected=observed
        count+=1
        if count==2:
            ctx.check()
            return observed if ctx.focus_epoch==epoch and not ctx.focus_pending.is_set() else None
    return None


def exit_failure(ctx):
    """只有同一笔失败记录已结清才可退出。临按未发可重新识别，已发只回读列表，绝不重新挑战。"""
    from devtools import coffee_series,menu_recovery
    ctx.phase="coffee_failure"
    ticket=vars(ctx).get("_failed_coffee_ticket")
    value=vars(ctx).get("_failed_coffee_balance")
    if ticket is None or value is None:
        raise RuntimeError("没有本次失败结算凭据，未退出")
    sent=ctx.delivered
    for attempt in range(vision.MAX_RETRIES+1):
        if attempt:
            vision.wait_retry(ctx,attempt)
        if (ticket.owner!=ctx.ledger.owner or ticket.owner!=ctx.energy_session.key or ticket in ctx.ledger.pending()
                or ctx.focus_epoch!=ctx._quote_epoch or _failed_balance(ctx,ticket,expected=value)!=value):
            raise RuntimeError("没有核实失败页及余额，保留现场")
        if menu_recovery.try_exit(ctx,LEAVE):
            break
    else:
        raise RuntimeError("营业失败页多次复核仍在变化，未点重新挑战")
    if ctx.delivered!=sent+1 or not coffee_series._back_to_list(ctx,ticket.level,failed=True):
        raise RuntimeError("本局未达标，已发出退出，尚未确认原营业列表，未重打")
    ctx._failed_coffee_balance=None
    ctx._failed_coffee_ticket=None
    ctx._coffee_failed_closed=ticket
    ctx.log(f"营业失败，已退出，未重打。结算行程 {value}/300")
    return value


def settle_failure(ctx,frame):
    """仅处理本轮开局且游戏明确显示失败、未扣点的收据。接手与历史记录一律不处理。"""
    from devtools import receipts,travel_clock
    ticket=vars(ctx).get("coffee_ticket")
    if (not isinstance(ticket,receipts.Ticket) or ticket.name not in receipts.COFFEE
            or ticket is not vars(ctx).get("_payment") or vars(ctx).get("_sent") is not True
            or ticket not in ctx.ledger.pending() or ticket.owner!=ctx.ledger.owner
            or ctx.focus_epoch!=vars(ctx).get("_quote_epoch")):
        return False
    authorize(ctx,ticket)
    first=balance(frame)
    if (first is not None and not _no_debit(ctx,ticket,first)) or ctx.energy_session.verify_account(ctx)!=ticket.owner:
        return False
    value=_failed_balance(ctx,ticket)
    if value is None or ctx.focus_pending.is_set() or ctx.focus_epoch!=ctx._quote_epoch:
        return False
    ctx.check()
    authorize(ctx,ticket)
    receipts.check_day(ctx,ticket)
    ctx.ledger.finish(ticket,"failed")
    ctx._failed_coffee_balance=value
    ctx._failed_coffee_ticket=ticket
    ctx._coffee_opened=None
    ctx.coffee_ticket=ctx._payment=ctx._reward_delivery=None
    if (record:=vars(ctx).get("run_record")) is not None:
        record.pending.discard(ticket.stamp)
    travel_clock.save(ctx,ticket.owner,value)
    ctx.log(f"营业未达标，实读行程 {ticket.before} → {value}/300。已核过本笔，未扣点")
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
            view=vision.sections(frame,((573,301,1349,773),)).safe()
            if view.has("放弃","确定","领取","当前的日常营业关卡","支付","登录","验证","重置","重新"):
                return None
            return 1132,641
    page=vision.recognized(frame).check_update()
    if (page.only(("结束经营",),(896,393,1026,446))
            and page.only(("是否退出咖啡工坊?","是否退出咖啡工坊？"),(848,499,1074,556))
            and page.only(("返回",),(760,617,825,668)) and page.only(("退出",),(1095,622,1164,664))
            and not page.has("消耗","放弃","支付","立即领取","确定","重新")):
        return 1132,641
    return None


def return_city(ctx):
    """从已按过一次工坊返回的状态接续。仅确认一次离开列表，然后等待真实城市，不多按返回键。"""
    from devtools import affairs,duel,menu_recovery
    start=time.monotonic()
    deadline=start+120
    sent=False
    changes=0
    while time.monotonic()<deadline:
        ctx.check()
        frame=duel.sample(ctx)
        if frame is None:
            ctx.wait(.09)
            continue
        if not sent and (point:=shop_exit(frame)):
            ctx.phase="coffee_shop_exit"
            epoch=ctx.frame_epoch
            ctx.wait(.075)
            fresh=duel.sample(ctx)
            if fresh is None or epoch!=ctx.focus_epoch or ctx.frame_epoch!=epoch or shop_exit(fresh)!=point:
                # 确认弹窗仍可能正在淡入，此时还没有按退出。放弃这一帧即可。
                ctx.wait(.06)
                continue
            sent=menu_recovery.try_exit(ctx,point)
            if not sent:
                changes+=1
                if not vision.wait_retry(ctx,changes,deadline=deadline):
                    raise RuntimeError("离开工坊的提示持续变化，未确认退出")
                continue
            ctx.log("已按离开工坊，等待城市画面")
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
    epoch=ctx.frame_epoch
    # 从前三位读数跳变到结算文字的时间很短，只有仍在豆子页才算交单成功。
    for _ in range(5):
        ctx.wait(.08)
        fresh=vision.observe(ctx)
        if fresh is None or epoch!=ctx.focus_epoch or ctx.frame_epoch!=epoch:
            epoch=ctx.focus_epoch
            score=None
            continue
        value=revenue(fresh)
        if value is not None and value==score and (not cups or previous is None or value>previous):
            page=barista._counter(fresh) or vision.scan(fresh).safe()
            if barista._finish(page):
                score=None
                break
            if barista._stage(page)=="咖啡豆":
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
        if (len(labels)==3 and any((s=="精确火候" and q>.57) or vision.page_word(s,q,("精确火候",))
                                   for s,q in labels[:2])
                and re.fullmatch(r"[0-9][:：][0-5][0-9]",labels[2][0])):
            return vision.Page((vision.Label("精确火候",1384,goal),))
    rows=vision.words_at(frame,(40,859,110,901),(1668,993,1786,1038),(910,26,1009,78))
    if (len(rows)==3 and rows[0][0]=="布粉"
            and (rows[1][0]=="火候控制" or vision.page_word(*rows[1],("火候控制",)))
            and min(q for v,q in rows[:2])>=.48 and re.fullmatch(r"[0-9][:：][0-5][0-9]",rows[2][0])):
        return vision.Page((vision.Label("布粉",76,877),vision.Label("火候控制",1726,1014)))
    return None


class HeatMoving(RuntimeError):
    """当前帧火候目标尚未出现或有重影。只允许重新观察，不处理任何已经发出的输入。"""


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
        raise HeatMoving("火候刻度尚未稳定，已松开")
    goal=288+int(np.median(stable))
    colors=frame[286:791,1268:1288].astype(np.int16)
    blue,green,red=cv2.split(colors)
    heated=np.flatnonzero(((red>145)&(red-green>40)&(red-blue>45)).sum(axis=1)>=11)
    return goal,286+int(heated[0]) if len(heated) else 792
