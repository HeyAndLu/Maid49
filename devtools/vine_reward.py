"""红藤胜局定额领取。单次单独授权，和牌桌的临时线索、历练精力相互独立。"""
import re
import unicodedata

import vision
from devtools import receipts
from engine import vine_ui


# 下列中心与半宽高来自国服 1920×1080 二包厢胜局。小字在整页识别时可能只有 0.55 分，
# 金额在整页中会漏读，要求已有内容和位置都吻合，另用两个宽度复读。未知数量和单价不可点击。
# 按实测胜局页的总回合、局内有效份数及费用配对，不能用当前余额或所选难度猜测结算费。
REPORTS={20:"门外人大厅6/6",30:"公共休息室8/8",40:"静默廊道10/10"}


def checks(amount):
    """为本次独立确认的额度生成规格、奖励、费用与按钮复核框。每份 5 点行程，展示 5000 币。"""
    receipts.vine_topic(amount)
    size=amount//5
    count=(f"{size}/{size}",)
    coins=(str(amount*1000),)
    # 实测 20、40 的费用图案与冒号连读为「翼」，只接受这个确切的图案识别结果和全角变体。
    cost=tuple(f"消耗{sep}{mark}{amount}" for sep in (":","：") for mark in ("","翼"))
    return ((962,603,30,17,count),(962,603,34,22,count),
            (960,736,43,18,coins),(960,736,46,20,coins),
            (1215,937,55,18,cost),(1215,937,58,20,cost),
            (1214,990,49,15,("领取奖励",)),(1214,990,56,20,("领取奖励",)))


def balance(frame):
    """从传入的标准帧两次读取右上角空闲行程，返回相同且在范围内的整数，否则返回空。"""
    if frame is None or frame.shape[:2]!=(1080,1920):
        return None
    # 宽框可能多识别一枚加号，分母必须精确等于 300，严禁读取 240 的精力。
    words,_=vision.reader().text_recognizer([frame[62-h:62+h,1803-w:1803+w] for w,h in ((54,18),(57,20))])
    results=[]
    for word,q in words:
        text="".join(unicodedata.normalize("NFKC",word).split())
        match=re.fullmatch(r"(0|[1-9][0-9]{0,2})/300\+?",text)
        if q>=.65 and match and int(match[1])<=300:
            results.append(int(match[1]))
    if len(words)==len(results)==2 and results[0]==results[1]:
        return results[0]
    return None


def offer(page,frame,amount=30):
    """用结算页信息和原图核对这一次报价，只返回该页唯一的领取按钮。"""
    page.safe()
    if (page.has("精力","确认","放弃","竞秘失败","取消","不足")
            or not page.only(("竞秘成功",),(850,157,1070,248))
            or not page.only(("获得道具",),(875,369,1045,445))
            or not page.only(("有竞秘奖励需要耗费空闲行程领取，可能获得",),(890,625,1032,667))):
        return None
    # 左侧的「跳过」只作布局锚点，扫光时整页可能只有 0.56 分，原位两框可独立复核。
    skip=[t for t in page.labels if abs(t.x-707)<=66 and abs(t.y-990)<=34]
    if (len(skip)>1 or skip and skip[0].text!="跳过"
            or (not skip or skip[0].confidence<.65) and not vine_ui.reread(frame,(
                (707,990,37,17,("跳过",)),(707,990,29,21,("跳过",))))):
        return None
    # 任一重叠报价、重复按钮或其他消耗字段都视为弹窗或变化后的规格。
    if sum("消耗" in t.text for t in page.labels)!=1 or sum(t.text=="领取奖励" for t in page.labels)!=1:
        return None
    required=checks(amount)
    for x,y,w,h,choices in required[::2]:
        found=[t for t in page.labels if abs(t.x-x)<=w and abs(t.y-y)<=h]
        # 仅允许整页漏检份数和道具数量，仍须通过下方四次原图复读。冲突读数始终否决。
        if not found and y in (603,736):
            continue
        if len(found)!=1 or found[0].text not in choices:
            return None
    if not vine_ui.reread(frame,required):
        return None
    return page.only(("领取奖励",),(1165,975,1263,1005))


def lost_quote(page,frame):
    """只读败局三按钮报价，返回核实的行程数。此处不产生领取按钮，也不授权退出。"""
    if (frame is None or page.safe().has("是否","放弃","取消","确认","确定","免费","首通","补领","重置","竞秘成功","精力")
            or not page.only(("竞秘失败",),(851,166,1066,236))
            or not page.only(("获得道具",),(842,367,1075,447))
            or not page.only(("有竞秘奖励需要耗费空闲行程领取，可能获得",),(890,631,1030,670))
            or not page.only(("领取奖励",),(1230,966,1368,1015))
            or not page.only(("重新挑战",),(907,964,1049,1018))
            or sum(t.text in ("退出","领取奖励","重新挑战") for t in page.labels)!=3
            or not any(t.text=="退出" and abs(t.x-627)<19 and abs(t.y-990)<13 for t in page.labels)
            or sum("消耗" in t.text for t in page.labels)!=1):
        return None
    # 分子须等于分母。行程容量 300，每份 5 点，按三处互证且双框复读，不靠难度推算花费。
    sizes=[t for t in page.labels if 901<t.x<1024 and 578<t.y<629]
    if len(sizes)!=1 or sizes[0].confidence<.65 or not (pair:=re.fullmatch(r"([1-9][0-9]?)/\1",sizes[0].text)):
        return None
    amount=5*int(pair[1])
    # 实拍中费用图标有时与冒号连读为“鑫”。该别名只用于败局只读判断。
    tokens=tuple(f"消耗{colon}{symbol}{amount}" for colon in (":","：") for symbol in ("","翼","鑫"))
    coins=(str(amount*1000),)
    if (amount>300 or not page.only(coins,(886,706,1035,767))
            or not page.only(tokens,(1233,910,1366,964))
            or sum(886<t.x<1035 and 706<t.y<767 for t in page.labels)!=1):
        return None
    checks=((960,602,35,17,(sizes[0].text,)),(960,602,40,20,(sizes[0].text,)),
            (960,737,43,18,coins),(960,737,46,20,coins),(1309,937,55,18,tokens),(1309,937,58,20,tokens))
    return amount if vine_ui.reread(frame,checks) else None


def exit_target(page,frame,amount=None):
    """识别已获奖的展示页，只返回左侧退出。二包厢多了一枚金币，两个首通角标随之左移。"""
    if (page.safe().has("是否","放弃","取消","确认","确定","领取","消耗","重置","跳过","失败")
            or not page.only(("竞秘成功",),(850,157,1070,248))
            or not page.only(("获得道具",),(840,398,1075,451))
            or not page.only(("重新挑战",),(1140,966,1295,1015))
            or sum(t.text=="退出" for t in page.labels)!=1
            or not any(t.text=="退出" and abs(t.x-706)<24 and abs(t.y-990)<15 for t in page.labels)):
        return None
    # 已实测首通两件及三件两种布局。三件版须同时核对本次币的实际数量，防止把旧页当到账。
    coins=(str(amount*1000),) if amount in REPORTS else ("30000",)
    marks=sorted(t.x for t in page.labels if t.text=="首通" and abs(t.y-470)<17 and t.confidence>.6)
    # 整页常漏掉第二枚小角标。必须有至少一枚和三万币的确切位置，两个角标都用独立框补证。
    if (len(marks)==1 and min(abs(marks[0]-x) for x in (860,1004))<=25
            and page.only(coins,(1050,574,1159,625))
            and vine_ui.reread(frame,[(x,470,w,h,("首通",)) for x in (860,1004) for w,h in ((25,13),(25,16))])):
        marks=[860,1004]
    if len(marks)!=2:
        return None
    checks=[(706,990,32,18,("退出",)),(706,990,40,23,("退出",))]
    if all(abs(x-y)<26 for x,y in zip(marks,(860,1004))):
        if not page.only(coins,(1050,574,1159,625)):
            return None
        checks.extend(((1104,600,43,18,coins),(1104,600,46,20,coins)))
    elif amount is not None or not all(abs(x-y)<26 for x,y in zip(marks,(933,1078))):
        return None
    if vine_ui.reread(frame,checks):
        return vision.Label("退出",706,990)
    return None


def verify(ctx,token):
    """只读核对已点击的一笔，返回确认文案。余额遮挡时保留原票据，禁止再点。"""
    if token.name not in receipts.VINE_COSTS or token not in ctx.ledger.pending():
        raise RuntimeError("没有这笔竞秘待核对记录")
    expected=token.before-receipts.VINE_COSTS[token.name]
    previous=False
    epoch=ctx.focus_epoch
    # 动画可能先显示原值。最多等待 24 次，每次间隔约四分之一秒，任意一帧失配就重新计数。
    for _ in range(24):
        ctx.wait(.24)
        # 已有本笔票据，短暂暗场只撤回连续读数，在原有二十四次内观察。不能再次进入领取。
        frame=vision.observe(ctx)
        if ctx.focus_epoch!=epoch or ctx.frame_epoch!=epoch:
            epoch=ctx.focus_epoch
            previous=False
            continue
        now=balance(frame) if frame is not None else None
        if previous and now==expected:
            ctx.check()
            if epoch!=ctx.focus_epoch or ctx.focus_pending.is_set() or frame is not ctx._frame:
                previous=False
                continue
            receipts.finish(ctx,token,now)
            return f"竞秘已核账 · 空闲行程 {token.before}/300 → {now}/300"
        previous=now==expected
    raise RuntimeError("竞秘领取已发出，余额待核对。不会补点或自动重试")


def run(ctx,amount):
    """输入控制器与本次独立确认的行程数。至多点击一次，返回经核实的实际余额变化。"""
    topic=receipts.vine_topic(amount)
    if ctx.ledger is None:
        raise RuntimeError("缺少竞秘行程核账记录")
    ctx.ledger.require_clear((topic,))
    if ctx.claim_attempted:
        raise RuntimeError("当前任务已经尝试过领取")
    # 先核实相同额度、余额及完整按钮两帧，漏一帧只重建连续证据。已读出的冲突不能靠等待覆盖。
    button=before=None
    epoch=ctx.focus_epoch
    for frame in vision.pairs(ctx):
        if ctx.focus_epoch!=epoch:
            raise RuntimeError("竞秘报价核实期间切窗，没有领取")
        if frame is None:
            button=None
            continue
        page=vision.recognized(frame).safe()
        if page.has("确认","取消","放弃","行程不足","竞秘失败"):
            raise RuntimeError("竞秘胜局奖励出现其他选项，未领取")
        found=offer(page,frame,amount)
        value=balance(frame)
        if value is not None and (value<amount or before is not None and value!=before):
            raise RuntimeError("竞秘行程不足或余额变化，未领取")
        if not found or value is None:
            button=None
            continue
        if button and button.near(found):
            button=found
            break
        button,before=found,value
    else:
        raise RuntimeError("竞秘胜局报价多轮双帧仍未读清，未领取")
    # 最后在同一轮短间隔采样中复读价格、按钮和余额。仅此处允许重新取帧，绝不重试点击。
    for attempt in range(vision.MAX_RETRIES+1):
        if attempt and not vision.wait_retry(ctx,attempt):
            break
        probe=vision.observe(ctx)
        if probe is None:
            ctx.wait(.06)
            continue
        now=balance(probe)
        if ctx.focus_epoch!=epoch or now is not None and now!=before:
            raise RuntimeError("竞秘奖励或行程读数有变化，没有领取")
        if now is None or not vine_ui.reread(probe,checks(amount)):
            ctx.wait(.06)
            continue
        try:
            vision.unchanged(ctx,probe,button,accept=lambda latest:ctx.focus_epoch==epoch
                             and balance(latest)==before and vine_ui.reread(latest,checks(amount)))
            break
        except vision.FrameChanged:
            ctx.wait(.06)
    else:
        raise RuntimeError("竞秘领取按钮持续变化，没有领取")
    # 落盘后就算断线或进程中断，同一条记录也会拦截新点击。
    ctx.check()
    token=receipts.begin(ctx,topic,before)
    ctx.claim_attempted=True
    ctx.phase="vine_balance"
    ctx.log(f"竞秘胜局 {amount//5} 份 · 空闲行程 {before}/300，单笔 {amount}，只点击一次")
    ctx.check()
    ctx.click(button.x,button.y)
    return verify(ctx,token)


def _next(ctx,target,limit):
    """等待同一导航按钮在两帧原位出现，至多检查 limit 次。仅用于统计继续和已到账退出。"""
    previous=None
    epoch=ctx.focus_epoch
    for attempt in range(limit):
        ctx.check()
        if attempt>=limit-vision.MAX_RETRIES and previous is None:
            vision.wait_retry(ctx,attempt-limit+vision.MAX_RETRIES+1)
        frame=vision.observe(ctx)
        if frame is None or ctx.focus_epoch!=epoch or ctx.frame_epoch!=epoch:
            epoch=ctx.focus_epoch
            previous=None
            ctx.wait(.09)
            continue
        page=vision.scan(frame).safe()
        button=target(page,frame)
        if button and button.near(previous):
            try:
                vision.unchanged(ctx,frame,button)
            except vision.FrameChanged:
                previous=None
                continue
            ctx.check()
            if ctx.focus_epoch!=epoch or ctx.frame_epoch!=epoch or ctx.focus_pending.is_set():
                previous=None
                continue
            from devtools import menu_recovery
            if menu_recovery.try_exit(ctx,(button.x,button.y)):
                return True
            previous=None
            continue
        previous=button
        ctx.wait(.09)
    return False


def complete(ctx,amount,report=None):
    """处理独立确认的统计、报价，或本次刚打出的胜局。只领一笔已指定的额度，最后核实大厅。"""
    topic=receipts.vine_topic(amount)
    if ctx.ledger is None:
        raise ValueError("竞秘需要独立核账记录")
    ctx.ledger.require_clear((topic,))
    if ctx.claim_attempted:
        raise RuntimeError("本次任务已发出领取，不再操作结算")
    ctx.phase="vine_result"
    # 独立入口允许从手动打完的统计开始。由正常打牌流程调用时，必须传入本局最后一手之后的统计。
    # 统计的胜负标题可能先于包厢进度出现。只能补齐缺失字段，明确冲突不等下一帧来覆盖。
    initial=None
    if report is None or REPORTS[amount] not in report.split(" · "):
        original=set(report.split(" · ")) if report else set()
        for frame in vision.samples(ctx,observe_only=True):
            if frame is None:
                continue
            page=vision.recognized(frame).safe()
            if page.blocking_notice() or page.has("取消","确认","是否","放弃","竞秘失败","行程不足"):
                return "结算内容与本次授权不符，保留当前页，未用行程"
            now=vine_ui.report(page)
            if not now:
                if not original and offer(page,frame,amount):
                    initial=page,frame
                    break
                continue
            fields=set(now.split(" · "))
            if ("竞秘成功" not in fields or any(name in fields and name!=REPORTS[amount] for name in REPORTS.values())
                    or any(name in original and name!=REPORTS[amount] for name in REPORTS.values())):
                return "胜局规格与本次定额不符，保留结算，未用行程"
            if REPORTS[amount] in fields and original<=fields:
                report=now
                break
        else:
            return "未核实本次胜局统计或原报价，保留当前页，未用行程"
    if report is not None:
        # 首通统计与本轮确认额对应才可打开下一页。尚未实测的高档胜局保留统计，不猜测报价。
        if "竞秘成功" not in report or REPORTS[amount] not in report.split(" · "):
            return "胜局规格与本次定额不符，保留结算，未用行程"

        known=set(report.split(" · "))
        def next_report(page,frame):
            """只接受原来缺失的字段。新字段出现后再等完整一致的双帧，不接受原先已读数值变化。"""
            latest=vine_ui.report(page)
            if not latest:
                return None
            fields=set(latest.split(" · "))
            if not known<=fields:
                if fields-known:
                    raise RuntimeError("竞秘统计出现不同的回合或得分，未继续")
                return None
            if fields!=known:
                known.update(fields)
                return None
            return vine_ui.report_close(page)

        ctx.log(f"已核对 {REPORTS[amount]}，查看本次胜局报价")
        if not _next(ctx,next_report,7):
            return "本局统计未稳定，未用行程"
    # 等待报价完整出现。不能通过循环重新发送实际付费动作。
    ctx.phase="vine_quote"
    ctx.log(f"核对 {amount//5} 份奖励、{amount} 点空闲行程和当前余额")
    for attempt in range(8):
        ctx.check()
        if attempt>=3:
            vision.wait_retry(ctx,attempt-2)
        if initial:
            (page,frame),initial=initial,None
        else:
            frame=vision.observe(ctx)
            if frame is None:
                ctx.wait(.10)
                continue
            page=vision.scan(frame).safe()
        if offer(page,frame,amount):
            break
        if page.has("取消","确认","是否","放弃","竞秘失败","重新挑战","行程不足"):
            return "结算内容与定额报价不符，未用行程"
        # 已能明确认出另一档合法报价，继续等同一页不会变成所选档位，直接保留界面。
        if page.has("领取奖励"):
            other=next((n for n in receipts.VINE_TOPICS if n!=amount and offer(page,frame,n)),None)
            if other:
                return f"实际报价 {other} 点，本次选择 {amount} 点，保留结算，未用行程"
        ctx.wait(.1)
    else:
        return f"未读到 {amount//5} 份和消耗 {amount}，保留当前页，未用行程"
    result=run(ctx,amount)
    # 已写入精确余额后才记录为退出阶段。之后的异常不能误报为尚未扣费，也不允许再次领取。
    ctx.phase="vine_exit"
    ctx.log(result)
    if not _next(ctx,lambda page,frame:exit_target(page,frame,amount),9):
        return result+" · 已领，未核实退出按钮，保留到账页"
    # 只观察退出后的新画面。等加载和大厅文字到齐，不向上一页重复发送退出。
    for frame in vision.samples(ctx,observe_only=True):
        if frame is None:
            continue
        page=vine_ui.lobby_page(vision.scan(frame).safe(),frame)
        if vine_ui.opponent(page,frame):
            return result+" · 已退回竞秘大厅"
    return result+" · 已点击退出，尚未核实大厅"
