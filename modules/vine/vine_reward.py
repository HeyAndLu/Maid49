"""红藤胜局定额领取。单次单独授权，和牌桌的临时线索、历练精力相互独立。"""
from modules.recovery import incidents, retrying, clicks
from modules.vine import click_result, reading, geometry
from modules.vine.geometry import inside
from dataclasses import dataclass
import re
import unicodedata

import cv2
import numpy as np

from modules.control.vision import vision
from modules.management.resources import receipts
from modules.vine.strategy import vine_ui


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


_WALLET=(1746,42,1860,82)
_FRACTION=re.compile(r"(0|[1-9][0-9]{0,2})/([0-9]{1,3})\+?")


def _plain(text):
    """只折叠数字和版式等价的全角标点，不去除费项、图案或多余字符。"""
    return vision.decimal_text(text).replace("／","/").replace("：",":").replace("＋","+")


def _confirmed(frame,box,text,score):
    """仅复核弱读的完整原文。先保留分隔、位数和费项，再比授权值，绝不用期望金额找候选。"""
    # 退出是已核实终页的普通返回原文。领取、费用、份数、金币和首通凭据不借此降低门槛。
    if text.strip()=="退出" and vision.PAGE_SCORE<score<=1:
        return True
    if score>=.65:
        return score<=1
    raw=_plain(text)
    pattern=r"(?:[0-9]{1,3}/[0-9]{1,3}\+?|[0-9]+|消耗:[翼鑫]?[0-9]+|首通|领取奖励|退出|跳过)"
    if not re.fullmatch(pattern,raw):
        return False
    other,q=vision.ocr_review.reconsider(frame,box,(raw,score),pattern=pattern,minimum=.65)
    return .65<=q<=1 and _plain(other)==raw


def _sample_boxes(samples,labels):
    """原取景保留实测字框及全部位数。靠边只裁留白，两个裁剪重合时不能算两票。"""
    if len(samples)!=len(labels):
        return None
    boxes=[]
    for (x,y,w,h,_),label in zip(samples,labels):
        box=geometry.read_box((x-w,y-h,x+w,y+h),label)
        if not box:
            return None
        if box in boxes:
            l,t,r,b=box
            box=geometry.read_box((l-2,t-2,r+2,b+2),label)
            if not box or box in boxes:
                return None
        boxes.append(box)
    return boxes


def _read_fields(frame,samples,labels):
    """每个实际定位的字段逐框验原文。保留原门槛，不按期望金额筛候选。"""
    if frame is None or frame.shape[:2]!=(1080,1920) or not samples:
        return False
    boxes=_sample_boxes(samples,labels)
    if not boxes:
        return False
    # 保留原始字串内部分隔，不能把并排数字删空白后拼出本单金额。
    rows,_=vision.reader().text_recognizer([frame[t:b,l:r] for l,t,r,b in boxes])
    return rows is not None and len(rows)==len(samples) and all(
        _plain(text) in {_plain(word) for word in names} and _confirmed(frame,box,text,q)
        for box,(text,q),(*_,names) in zip(boxes,rows,samples))


def _wallet_edge(frame,label):
    """在实测数字左边找同排的行程券。沿用结算行程券的完整亮色连通域，排除截断和多枚。"""
    left,top,right,bottom=label.bounds
    x,y,r,b=max(0,left-92),max(0,top-26),right,min(1080,bottom+26)
    gray=cv2.cvtColor(frame[y:b,x:r],cv2.COLOR_BGR2GRAY)
    stats=cv2.connectedComponentsWithStats((gray>156).astype(np.uint8),connectivity=8)[2]
    edges=[int(x+i+w) for i,j,w,h,area in stats[1:]
           if 26<=w<=45 and 26<=h<=45 and area>=280 and i>0 and j>0 and j+h<b-y
           and -3<=left-(x+i+w)<=36 and y+j<=label.y<y+j+h]
    return edges[0] if len(edges)==1 else None


def balance(frame):
    """先定位整行，再从实际笔画和票根复读。不得拿原窄框读出的相同尾数当成完整行程。"""
    if frame is None or frame.shape!=(1080,1920,3):
        return None
    area=vision.text_area(_WALLET)
    labels=vision.sections(frame,(area,)).labels
    hits=[t for t in labels if inside(t,_WALLET) and _FRACTION.fullmatch(_plain(t.text))]
    if len(hits)!=1 or not hits[0].bounds:
        return None
    item=hits[0]
    left,top,right,bottom=item.bounds
    if left<=area[0] or top<=area[1] or right>=area[2] or bottom>=area[3]:
        return None
    if not _confirmed(frame,item.bounds,item.text,item.confidence):
        return None
    numerator,capacity=_FRACTION.fullmatch(_plain(item.text)).groups()
    if capacity!="300" or int(numerator)>300:
        return None
    # 任何独立前导数字都不能被短分子取代。短读另从票根右缘起读，包含可能漏掉的百位。
    edge=_wallet_edge(frame,item) if len(numerator)<3 else None
    if len(numerator)<3 and edge is None:
        return None
    start=left-3 if edge is None else edge+1
    if any(t is not item and t.text.isdigit() and start<=t.x<right and top<=t.y<bottom for t in labels):
        return None
    boxes=((start,top-2,right+2,bottom+2),(start-1,top-5,right+5,bottom+5),
           (min(start,left),top,right,bottom))
    boxes=tuple(dict.fromkeys(rect for box in boxes if (rect:=geometry.read_box(box,item))))
    if len(boxes)<2:
        return None
    # 保留数字之间的分隔，只容许斜杠和加号旁的版式空白。所有强读冲突先于补读。
    rows,_=vision.reader().text_recognizer([frame[t:b,l:r] for l,t,r,b in boxes])
    if rows is None or len(rows)!=len(boxes):
        return None
    votes=0
    weak=[]
    for box,(text,score) in zip(boxes,rows):
        if not any(c.isdigit() for c in text):
            continue
        text=re.sub(r"\s*([/+])\s*",r"\1",_plain(text))
        read=_FRACTION.fullmatch(text)
        if score<.65:
            if read:
                weak.append((box,text,score,read.groups()))
            continue
        if not read or read.groups()!=(numerator,capacity) or not .65<=score<=1:
            return None
        votes+=1
    if votes<2:
        for box,text,score,pair in weak:
            if _confirmed(frame,box,text,score):
                if pair!=(numerator,capacity):
                    return None
                votes+=1
    return int(numerator) if votes>=2 else None


def _fields(page,frame,checks):
    """份数、道具数、费用、领取各自定位。先暴露所有完整读数，再比较本次授权金额。"""
    samples=[]
    labels=[]
    # 窄、宽两框是同一物件的两个取景。先在两者并集内排重，再围绕同一实测锚点读两次。
    groups={}
    for x,y,w,h,names in checks:
        groups.setdefault((x,y),[]).append((w,h,names))
    for (x,y),views in groups.items():
        width=max(w for w,_,_ in views)
        height=max(h for _,h,_ in views)
        box=(x-width,y-height,x+width,y+height)
        def candidates(source):
            result=[]
            for t in source.labels:
                if not inside(t,box):
                    continue
                text=unicodedata.normalize("NFKC",t.text)
                if (y in (602,603) and re.fullmatch(r"\d+/\d+",text)
                        or y in (736,737) and re.fullmatch(r"\d+",text)
                        or y==937 and "消耗" in text or y==990 and "领取" in text):
                    result.append(t)
            return result
        hits=candidates(page)
        if not hits and y in (602,603,736,737):
            hits=candidates(geometry.sections(frame,(box,)))
        if len(hits)!=1 or not hits[0].bounds:
            return False
        for w,h,names in views:
            if _plain(hits[0].text) not in {_plain(word) for word in names}:
                return False
            samples.append((hits[0].x,hits[0].y,w,h,names))
            labels.append(hits[0])
    return _read_fields(frame,samples,labels)


def _ordered(page,names):
    """左右相邻的操作始终按唯一文字与实测顺序共同核对，不以同价或附近坐标代替。"""
    groups=[[t for t in page.labels if t.text==name] for name in names]
    return all(len(g)==1 for g in groups) and all(
        a[0].x<b[0].x for a,b in zip(groups,groups[1:]))


def offer(page,frame,amount=30):
    """用结算页信息和原图核对这一次报价，只返回该页唯一的领取按钮。"""
    page.safe()
    if (page.blocking_notice() or page.has("精力","确认","放弃","竞秘失败","取消","不足","是否","已领取")
            or not page.only(("竞秘成功",),(850,157,1070,248))
            or not geometry.locate(page,frame,("获得道具",),(875,369,1045,445))
            or not page.only(("有竞秘奖励需要耗费空闲行程领取，可能获得",),(890,625,1032,667))):
        return None
    # 左侧的「跳过」只作布局锚点，扫光时整页可能只有 0.56 分，原位两框可独立复核。
    skip=geometry.locate(page,frame,("跳过",),(641,956,773,1024),minimum=.55)
    claim=geometry.one(page,("领取奖励",),(1165,975,1263,1005))
    if (not skip or not claim or not claim.bounds or skip.x>=claim.x or page.has("重新挑战","退出")
            or skip.confidence<.65 and not _read_fields(frame,(
                (skip.x,skip.y,37,17,("跳过",)),(skip.x,skip.y,29,21,("跳过",))),(skip,skip))):
        return None
    if sum("消耗" in t.text for t in page.labels)!=1 or sum(t.text=="领取奖励" for t in page.labels)!=1:
        return None
    return claim if _fields(page,frame,checks(amount)) else None


def _loss_page(page,frame):
    """核对败局的三按钮、道具和提示，返回原图实际份数标签。仅供退出和只读核价。"""
    if (frame is None or page.safe().has("是否","放弃","取消","确认","确定","免费","首通","补领","重置","竞秘成功","精力")
            or not page.only(("竞秘失败",),(851,166,1066,236))
            or not geometry.locate(page,frame,("获得道具",),(842,367,1075,447))
            or not page.only(("有竞秘奖励需要耗费空闲行程领取，可能获得",),(890,631,1030,670))
            or not page.only(("领取奖励",),(1230,966,1368,1015))
            or not geometry.one(page,("重新挑战",),(907,964,1049,1018))
            or sum(t.text in ("退出","领取奖励","重新挑战") for t in page.labels)!=3
            or not geometry.one(page,("退出",),(608,977,646,1003),minimum=0.)
            or not _ordered(page,("退出","重新挑战","领取奖励"))
            or sum("消耗" in t.text for t in page.labels)!=1):
        return None
    # 第一关败局实拍为 1/2。左数是当前选择，右数是最多可选，不要求选满才准离开。
    sizes=[t for t in page.labels if inside(t,(901,578,1024,629)) and "/" in t.text]
    if len(sizes)!=1 or sizes[0].confidence<.55:
        return None
    pair=re.fullmatch(r"([1-9][0-9]?)/([1-9][0-9]?)",unicodedata.normalize("NFKC",sizes[0].text))
    if not pair or not 1<=int(pair[1])<=int(pair[2])<=60:
        return None
    return sizes[0]


def lost_quote(page,frame):
    """只读败局三按钮报价，不提供点击许可。份数、币数和费用仍须同时通过原图复核。"""
    size=_loss_page(page,frame)
    if not size or not (size.confidence>=.65 or size.bounds and _confirmed(
            frame,size.bounds,size.text,size.confidence)):
        return None
    amount=5*int(unicodedata.normalize("NFKC",size.text).split("/")[0])
    # 实拍中费用图标有时与冒号连读为“鑫”。该别名只用于败局只读判断。
    tokens=tuple(f"消耗{colon}{symbol}{amount}" for colon in (":","：") for symbol in ("","翼","鑫"))
    coins=(str(amount*1000),)
    if (amount>300 or not page.only(coins,(886,706,1035,767))
            or not page.only(tokens,(1233,910,1366,964))
            or sum(inside(t,(886,706,1035,767)) and t.text.isdigit() for t in page.labels)!=1):
        return None
    checks=((960,602,35,17,(size.text,)),(960,602,40,20,(size.text,)),
            (960,737,43,18,coins),(960,737,46,20,coins),(1309,937,55,18,tokens),(1309,937,58,20,tokens))
    return amount if _fields(page,frame,checks) else None


def leave_offer(page,frame):
    """只返回左侧实测退出。退出不消费，不以相邻领取报价中的图标识字决定能否离场。"""
    from modules.vine import table
    if frame is None or page.safe().has("购买","充值","补充","支付","兑换","已领取","登录"):
        return None
    status=table._terminal_result(page)
    if status==("无奖励","竞秘失败"):
        button=geometry.one(page,("退出",),(666,966,751,1015),minimum=.55)
    # 鼠标会把“可能获得”遮成“可能我得”。退出只认失败标题、道具、三按钮顺序和
    # 这份行程提示的用途，不要求领取说明末尾或费率逐字一致。实际领奖仍走独立报价。
    elif (status==("报价","竞秘失败") and page.has("空闲行程","消耗")
          and _ordered(page,("退出","重新挑战","领取奖励"))):
        button=geometry.one(page,("退出",),(608,977,646,1003),minimum=.55)
    else:
        return None
    if button and button.bounds and (vision.PAGE_SCORE<button.confidence<=1 or _read_fields(
            frame,[(button.x,button.y,36,22,("退出",))],[button])):
        return button
    return None


def _prize(page,frame,amount,*,settling=False):
    """已到账专页只读凭据。领前的预计金币、单独扣款或同额历史展示都不能替代本次实收。"""
    if (frame is None or page.safe().blocking_notice()
            or page.has("是否","放弃","取消","确认","确定","领取","消耗","重置","跳过","失败")
            or not page.only(("竞秘成功",),(850,157,1070,248))
            or not geometry.locate(page,frame,("获得道具",),(840,398,1075,451))
            or not geometry.one(page,("重新挑战",),(1140,966,1295,1015))):
        return False
    if amount is not None and (type(amount) is not int or amount not in REPORTS):
        return False
    coins=(str(amount*1000),) if amount is not None else ()
    box=(834,453,1104,487)
    marks=[t for t in page.labels if t.text=="首通" and inside(t,box) and t.confidence>.6]
    if len(marks)<2:
        extra=geometry.sections(frame,(box,))
        for other in extra.labels:
            if other.text=="首通" and inside(other,box) and other.confidence>.6:
                if not any(other.same_detection(t) for t in marks):
                    marks.append(other)
    marks.sort(key=lambda t:t.x)
    if len(marks)!=2 or not all(t.bounds for t in marks):
        return False
    # 两格中心距约 144。每枚中心应落在同一行的相邻格内，字框不得相交，允许字号和扫光改变框宽。
    left,right=marks
    heights=[t.bounds[3]-t.bounds[1] for t in marks]
    if (left.bounds[2]>right.bounds[0] or not 72<right.x-left.x<216
            or abs(right.y-left.y)>max(34,max(heights))):
        return False
    samples=[(t.x,t.y,25,h,("首通",)) for t in marks for h in (13,16)]
    labels=[t for t in marks for _ in range(2)]
    # 先列出所有独立实读，不能用本笔预期值从多个金额中挑一个。两件免费版不借用金币。
    money_box=(1050,574,1159,625)
    def amounts(source):
        # 在两枚实测首通角标右边另列的才可能是金币。扩区命中的前两列数量不能当成本列冲突，
        # 也不能在真正的金币列里按期望金额选一个。
        return [t for t in source.labels if inside(t,money_box) and t.text.isdigit()
                and t.x>marks[-1].x and t.y>max(m.y for m in marks)]
    digits=amounts(page)
    if not digits:
        digits=amounts(geometry.sections(frame,(money_box,)))
    if amount is None:
        # Ⅵ 实测两件首通的数量 30 和 5 位于各自角标左下，扩大搜索后也会进入金币候选区。
        # 右侧多出的金币列仍不接受。这里只为免费两件展示定位退出，不能证明任何收费到账。
        if (digits
                or not all(inside(t,(x-26,453,x+26,487)) for t,x in zip(marks,(933,1078)))):
            return False
        # 同一枚角标的两个裁剪是备选，窄框有扫光时采用较高框。两枚都须读出首通原文。
        boxes=_sample_boxes(samples,labels)
        if not boxes:
            return False
        words=vision.words_at(frame,*boxes,names=("首通",),minimum=.65)
        return (len(words)==len(boxes) and all(
            any(text.strip()=="首通" and confidence>=.65 for text,confidence in words[i:i+2])
            for i in (0,2)))
    if (not coins or len(digits)!=1 or not digits[0].bounds
            or not _confirmed(frame,digits[0].bounds,digits[0].text,digits[0].confidence)
            or digits[0].x<=marks[-1].x or digits[0].y<=max(t.y for t in marks)):
        return False
    actual=digits[0]
    if _plain(actual.text) not in coins:
        if settling and _read_fields(frame,[(actual.x,actual.y,w,h,(actual.text,)) for w,h in ((43,18),(46,20))],
                                     [actual,actual]):
            raise RuntimeError("胜局实际奖励数量与本笔不符，未确认到账")
        return False
    samples.extend((actual.x,actual.y,w,h,coins) for w,h in ((43,18),(46,20)))
    columns=(860,1004)
    return (all(inside(t,(x-26,453,x+26,487)) for t,x in zip(marks,columns))
            and _read_fields(frame,samples,labels+[actual,actual]))


def _exit_control(page,frame):
    """只在已核对本帧实收后读取左侧唯一退出。控制器仍需按本笔凭据签发操作许可。"""
    if not _ordered(page,("退出","重新挑战")):
        return None
    button=geometry.one(page,("退出",),(682,975,730,1005),minimum=.55)
    return button if button and button.bounds and _read_fields(
        frame,[(button.x,button.y,w,h,("退出",)) for w,h in ((32,18),(40,23))],[button,button]) else None


def exit_target(page,frame,amount=None):
    """公共收据与退出看护共用同一实收展示，不能从这里取得领取权限。"""
    return _exit_control(page,frame) if _prize(page,frame,amount) else None


@dataclass(frozen=True,repr=False)
class _SettledExit:
    """仅存于本次核销到退出之间。凭据不含画面、按钮或可再次提交的报价。"""
    token:receipts.Ticket
    ledger:object
    session:object
    game:object
    epoch:int
    task:str
    delivered:int


def free_exit(ctx,page,frame):
    """自动推关跳过行程后的两件首通展示。只能识别页面，不能给收费三件版补造票据。"""
    if (ctx.task_id!="vine" or ctx.paid or ctx.claim_attempted or frame is None or page.blocking_notice()
            or vars(ctx).get("_sent") or vars(ctx).get("_vine_settled_exit") is not None
            or vars(ctx).get("_payment") is not None or vars(ctx).get("_reward_quote") is not None
            or ctx.ledger and ctx.ledger.pending() or getattr(vars(ctx).get("run_record"),"pending",None)):
        return None
    return exit_target(page,frame)


def exit_for(ctx,page,frame):
    """收费展示仅认本轮已结清的原笔。无行程推关只接受原有的两件首通展示。"""
    if (ctx.phase!="vine_exit" or ctx.task_id not in ("vine","vine_reward") or frame is None
            or ctx.focus_pending.is_set() or ctx.stop.is_set() or vars(ctx).get("_payment") is not None
            or vars(ctx).get("_reward_quote") is not None or page.blocking_notice()):
        return None
    settled=vars(ctx).get("_vine_settled_exit")
    if settled is None:
        return free_exit(ctx,page,frame)
    if not isinstance(settled,_SettledExit):
        return None
    ticket=settled.token
    closed=getattr(ctx.ledger,"_closed_charge",None)
    if (not closed or closed[0] is not ticket or closed[1]!="settled"
            or not isinstance(ticket,receipts.Ticket) or ticket.name not in receipts.VINE_COSTS
            or not ctx.claim_attempted or vars(ctx).get("_sent") is not True or ctx.task_id!=settled.task
            or ctx.ledger is not settled.ledger or ctx.energy_session is not settled.session
            or not ticket.owner or ticket.owner!=ctx.energy_session.key or ticket.owner!=ctx.ledger.owner
            or ctx.ledger.pending() or getattr(vars(ctx).get("run_record"),"pending",None)
            or not ctx.same_window_after_shift(settled.game,settled.epoch)
            or ctx.delivered not in (settled.delivered,settled.delivered+1)):
        return None
    if ctx.delivered!=settled.delivered:
        # 首次退出后的观察仍指向旧动作。公共层批准补点后，_start 已换成未发的新动作。
        # 两者只能相差同一次退出，不可借用其他导航，更不能重新签发领取。
        act=vars(ctx).get("_last_click")
        if (not act or act.task!=settled.task or act.phase!="vine_exit" or act.uncertain or act.finished
                or act.game is not ctx.game or act.epoch!=ctx.focus_epoch):
            return None
        observed=act.before==settled.delivered and act.retries==0 and bool(act.sent_at)
        retry=(act.before==ctx.delivered and act.retries==1 and not act.attempted and not act.sent_at and not act.requested
               and not act.restricted)
        if not (observed or retry):
            return None
    return exit_target(page,frame,ticket.cost)


def _same_claim(ctx,token,act):
    """只识别本轮一次实发、已登记且未结清的原票，不生成领取或退出许可。"""
    charge=vars(ctx).get("_registered_charge")
    session=vars(ctx).get("energy_session")
    ledger=vars(ctx).get("ledger")
    history=vars(ctx).get("run_record")
    if (not charge or charge[0] is not token or not isinstance(token,receipts.Ticket)
            or token.name not in receipts.VINE_COSTS or not token.owner or not ctx.paid
            or session is None or ledger is None or history is None
            or not act or act is not vars(ctx).get("_last_click") or act.phase!=ctx.phase
            or ctx.phase!="vine_balance" or act.task!=ctx.task_id or ctx.task_id not in ("vine","vine_reward")
            or not act.attempted or not act.sent_at or act.uncertain or act.retries or act.finished
            or act.before+1!=ctx.delivered
            or ctx.stop.is_set() or ctx.focus_pending.is_set() or not ctx.same_read_scope(act.game,act.epoch)
            or not ctx.claim_attempted or vars(ctx).get("_sent") is not True
            or vars(ctx).get("_payment") is not token or vars(ctx).get("_reward_quote") is not None):
        return False
    origin=charge[1]
    pending=ledger.pending()
    return (origin.game is act.game and origin.epoch==act.epoch and origin.task==act.task
            and origin.phase==act.phase and origin.sent==act.before and origin.run is history
            and origin.watch is vars(ctx).get("_watch")
            and origin.ledger is ledger and origin.session is session and origin.owner==token.owner
            and token.owner==ledger.owner==session.key and history.pending=={token.stamp}
            and len(pending)==1 and pending[0] is token)


def verify(ctx,token):
    """余额和实收必须来自本次按下后的同组相邻帧。只见扣额时保留原票，绝不再次领取。"""
    act=vars(ctx).get("_last_click")
    if not _same_claim(ctx,token,act):
        clicks.failed(ctx,"receipt",pending=True,expected="结算")
        raise RuntimeError("没有这笔竞秘待核对记录")
    expected=token.before-token.cost
    receipt=reading.Step(ctx,pending=True)
    debited=False
    previous=False
    for second,frame in receipt.pairs(pause=.24,watch=True):
        if not second:
            previous=False
        if not _same_claim(ctx,token,act) or not ctx.same_window_after_shift(act.game,act.epoch):
            clicks.failed(ctx,"receipt",frame=frame,pending=True,expected="结算")
            raise RuntimeError("本次领取与原票、窗口或点击不符，保留原票")
        try:
            page=vision.recognized(frame).safe()
            if page.blocking_notice() or page.has("是否","取消","放弃","竞秘失败","行程不足"):
                raise RuntimeError("竞秘领取后出现其他提示，保留原票据")
            now=balance(frame)
            if now is not None and now not in (token.before,expected):
                raise RuntimeError("竞秘行程变化与本笔扣额不符，保留原票据")
            debited|=now==expected
            matched=now==expected and _prize(page,frame,token.cost,settling=True)
            # 公共核销在核号后还会复查末帧 exit_target。退出标志暂缺留在这一组读数内补证。
            if matched and second and not _exit_control(page,frame):
                clicks.failed(ctx,"read",frame=frame,pending=True,expected="结算",
                              wallet_read=True,target_valid=False,region_x=682,region_y=975,region_w=48,region_h=30)
                receipt.incomplete()
                continue
        except (vision.TimedOverlay,vine_ui.Moving) as exc:
            clicks.failed(ctx,"read",frame=frame,error=exc,pending=True,expected="结算")
            receipt.incomplete()
            continue
        except RuntimeError as exc:
            clicks.failed(ctx,"receipt",frame=frame,error=exc,pending=True,expected="结算")
            raise
        if not matched:
            clicks.failed(ctx,"receipt",frame=frame,pending=True,expected="结算",
                          wallet_read=now is not None,target_valid=False)
            receipt.incomplete()
            continue
        if second and previous and receipt.check():
            if (frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch
                    or not _same_claim(ctx,token,act) or not ctx.same_window_after_shift(act.game,act.epoch)):
                clicks.failed(ctx,"receipt",frame=frame,pending=True)
                raise RuntimeError("竞秘到账页或原票已变化，未核销")
            # 公共层仍须独立实读同号、核账和落盘。这里只交付原笔，不能用到账页创建新票。
            receipts.finish(ctx,token,now)
            # 公共核销若在核号时遇到平移，会重新核准原票的新到账图。只注销同一笔点击。
            confirmed=ctx._frame
            if (confirmed is None or vars(ctx).get("_last_click") is not act
                    or not clicks.confirm(ctx,frame=confirmed)):
                incidents.signal(ctx,"receipt",frame=confirmed,pending=False,expected="结算")
                ctx.log("竞秘原票已结清，点击观察已结束或画面变化，不重复领取")
            return f"竞秘已核账 · 实收 {token.cost*1000} 币 · 空闲行程 {token.before}/300 → {now}/300"
        previous=matched
    clicks.failed(ctx,"receipt",frame=receipt.frame,pending=True,expected="结算")
    if debited:
        raise RuntimeError("已读到行程扣减，胜局奖励尚未核实，保留原票，不重复领取")
    raise RuntimeError("竞秘领取已发出，扣款和奖励待核对，不重复领取")


def _quote(ctx,page,frame,amount):
    """缺字段可重读。明确出现其他额度、其他按钮或冲突报价，不能等下一帧覆盖。"""
    if (page.blocking_notice() or page.has("取消","确认","是否","放弃","竞秘失败","重新挑战","行程不足")
            or sum("消耗" in t.text for t in page.labels)>1
            or sum(t.text=="领取奖励" for t in page.labels)>1):
        clicks.failed(ctx,"blocked",frame=frame,expected="结算")
        raise RuntimeError("竞秘胜局报价出现其他操作或冲突，未使用行程")
    button=offer(page,frame,amount)
    if not button and page.has("领取奖励"):
        other=next((n for n in receipts.VINE_TOPICS if n!=amount and offer(page,frame,n)),None)
        if other:
            clicks.failed(ctx,"receipt",frame=frame,expected="结算")
            raise RuntimeError(f"实际报价 {other} 点，本次选择 {amount} 点，保留结算，未用行程")
    return button

def _read_offer(ctx,amount,initial,before):
    """原票未发才允许重新取证。两张连续读数不得跨次、跨窗口代次或使用旧点。"""
    button=None
    check=reading.Step(ctx)
    for second,frame in check.pairs(initial=initial):
        if not second:
            button=None
        try:
            page=vision.recognized(frame).safe()
            found=_quote(ctx,page,frame,amount)
            value=balance(frame)
        except (vision.TimedOverlay,vine_ui.Moving) as exc:
            incidents.signal(ctx,"read",frame=frame,error=exc,expected="结算",sent_count=0)
            check.incomplete()
            continue
        if value is not None and (value<amount or before is not None and value!=before):
            incidents.signal(ctx,"receipt",frame=frame,pending=False,expected="结算")
            raise RuntimeError("竞秘行程不足或余额变化，未领取")
        if not found or value is None or second and button is None:
            incidents.signal(ctx,"read",frame=frame,expected="结算",sent_count=0,
                             quote_read=bool(found),wallet_read=value is not None,
                             region_x=1165,region_y=975,region_w=98,region_h=30)
            check.incomplete()
            button=None
            continue
        if button and button.text!=found.text:
            incidents.signal(ctx,"unstable",frame=frame,expected="结算")
            raise RuntimeError("竞秘领取控件发生变化，未领取")
        button,before=found,value
        if not second:
            continue
        # 初读和相邻帧各自已核实本档、真实余额和唯一控件。核号后仍由收费看护
        # 在临按新图核原票、原点及余额，不在预登记前再串行重复两组整页识别。
        if not check.check() or ctx.frame_epoch!=ctx.focus_epoch or frame is not ctx._frame:
            incidents.signal(ctx,"motion",frame=frame,pending=False,expected="结算")
            continue
        if ctx.claim_attempted:
            incidents.signal(ctx,"blocked",frame=check.frame,pending=True,expected="结算")
            raise RuntimeError("竞秘领取已有发送记录，未再次操作")
        return found,before
    incidents.signal(ctx,"unstable",frame=check.frame,pending=False,expected="结算")
    raise RuntimeError("竞秘胜局报价多轮双帧仍未读清，未领取")


def _unsubmitted(ctx,token,sent,previous,game,epoch):
    """只有输入层明确撤回且原票仍是内存报价时才能放弃它，绝不删除已登记的待核。"""
    act=vars(ctx).get("_last_click")
    watch=vars(ctx).get("_watch")
    scope=vars(ctx).get("_quote_scope")
    return bool(ctx.phase=="vine_balance" and ctx.delivered==sent and not ctx.claim_attempted
                and isinstance(scope,receipts._QuoteScope) and scope.phase=="vine_quote"
                and scope.unissued(ctx,token)
                and not ctx._committing and watch and not watch.held.active and not ctx.stop.is_set()
                and not ctx.focus_pending.is_set() and vars(ctx).get("_sent") is False
                and vars(ctx).get("_payment") is token and vars(ctx).get("_reward_quote") is token
                and token.owner==ctx.ledger.owner==ctx.energy_session.key and not ctx.ledger.pending()
                and not getattr(vars(ctx).get("run_record"),"pending",None)
                and ctx.same_read_scope(game,epoch)
                # 尚未建本次点击时必须仍是报价前的动作。有新点击时复用看护本身的未登记证明。
                and (act is previous is scope.prior_click or act is not previous and watch.unreserved_payment()))


def _claim(ctx,amount,*,initial=None):
    """领取只送达一次。未发撤销后按原授权、原余额重新读号和报价。"""
    from modules.control import screen_guard
    topic=receipts.vine_topic(amount)
    if ctx.ledger is None or ctx.claim_attempted or vars(ctx).get("_payment") is not None:
        raise RuntimeError("当前任务缺少核账记录或已经尝试过领取")
    ctx.ledger.require_clear((topic,))
    ledger,session,sent=ctx.ledger,ctx.energy_session,ctx.delivered
    task=ctx.task_id
    before=None
    owner=None
    outer=vars(ctx).get("_read_budget")
    budget=outer if outer is not None else [0]
    try:
        for attempt in range(retrying.MAX_RETRIES+1):
            ctx.phase="vine_quote"
            button,before=_read_offer(ctx,amount,initial if not attempt else None,before)
            if (ctx.task_id!=task or ctx.ledger is not ledger or ctx.energy_session is not session
                    or ctx.delivered!=sent or ctx.claim_attempted or ctx.focus_pending.is_set()
                    or owner and (owner!=ledger.owner or owner!=session.key)):
                incidents.signal(ctx,"blocked",pending=True,expected="结算")
                raise RuntimeError("竞秘报价期间任务、账号或操作变化，未再次提交")
            game,epoch,source=ctx.game,ctx.focus_epoch,ctx._frame
            ledger.require_clear((topic,))
            token=receipts.begin(ctx,topic,before)
            if (token is not vars(ctx).get("_payment") or token is not vars(ctx).get("_reward_quote")
                    or vars(ctx).get("_sent") is not False or ctx.claim_attempted or ledger.pending()
                    or token.name!=topic or token.before!=before
                    or token.owner!=ledger.owner or token.owner!=session.key or owner and token.owner!=owner):
                raise RuntimeError("原票、余额或核号结果不符，未操作")
            owner=token.owner
            ctx.phase="vine_balance"
            ctx.log(f"竞秘胜局 {amount//5} 份 · 空闲行程 {before}/300，单笔 {amount}，只点击一次")
            previous=vars(ctx).get("_last_click")
            ctx._read_budget=budget
            try:
                ctx.check()
                # 核号后可能已移动窗口，甚至尚未建立新点击对象。旧报价在业务层直接作废。
                if (ctx.game is not game or ctx.focus_epoch!=epoch or source is not ctx._frame
                        or ctx.frame_epoch!=epoch or vars(ctx).get("_quote_epoch")!=epoch):
                    raise screen_guard.NavChanged("核号后原报价帧已变，未提交")
                click_result.once(ctx,button.x,button.y,pending=True)
            except screen_guard.NavChanged as error:
                if not _unsubmitted(ctx,token,sent,previous,game,epoch):
                    clicks.failed(ctx,"receipt",error=error,pending=True)
                    raise
                # 保留撤销时的报价与原落点依据，不用下一轮新图替代本次判定。
                incidents.signal(ctx,"motion",frame=ctx._frame,error=error,expected="结算",sent_count=0)
                ctx._payment=ctx._reward_quote=ctx._quote_epoch=ctx._quote_scope=None
                if not retrying.wait_retry(ctx,attempt+1,deadline=reading.deadline(ctx),report=False):
                    raise
                initial=None
                continue
            if (ctx.delivered!=sent+1 or vars(ctx).get("_sent") is not True or not ctx.claim_attempted
                    or vars(ctx).get("_payment") is not token or not any(t is token for t in ledger.pending())):
                clicks.failed(ctx,"receipt",pending=True)
                raise RuntimeError("竞秘领取送达或原票待核，未重复按下")
            break
        else:
            raise RuntimeError("竞秘原报价未能重新核实，未重复提交")
    finally:
        ctx._read_budget=outer
    result=verify(ctx,token)
    if (ctx.ledger is not ledger or ctx.energy_session is not session or ledger.pending()
            or vars(ctx).get("_payment") is not None or vars(ctx).get("_reward_quote") is not None
            or ctx.delivered!=sent+1 or owner!=ledger.owner or owner!=session.key or ctx.task_id!=task):
        raise RuntimeError("本笔行程已核销，退出前原任务或账号变化，保留到账页")
    return result,_SettledExit(token,ledger,session,game,epoch,task,ctx.delivered)


def run(ctx,amount,*,initial=None):
    """独立领取入口只交回核账文字，其他调用方不能沿用退出凭据。"""
    return _claim(ctx,amount,initial=initial)[0]


def _next(ctx,target,*,accept_quote=None):
    """同一统计或到账展示须连续两帧命中。临按未发重新整组定位，发后只交公共点击结果判断。"""
    check=reading.Step(ctx)
    previous=None
    for second,frame in check.pairs(pause=.09):
        if not second:
            previous=None
        try:
            page=vision.recognized(frame).safe()
            if page.blocking_notice():
                incidents.signal(ctx,"blocked",frame=frame,expected="结算")
                raise RuntimeError("竞秘结算出现未确认提示，未继续")
            button=target(page,frame)
        except (vine_ui.Moving,vision.TimedOverlay) as exc:
            incidents.signal(ctx,"read",frame=frame,error=exc,expected="结算")
            check.incomplete()
            continue
        if not button:
            check.incomplete()
        if button and vine_ui.same_control(ctx.phase,previous,button):
            # 已连续两次从各自完整页面识别唯一返回控件，采用第二帧实测位置，再由 try_exit 临按重认。
            if not check.check() or frame is not ctx._frame:
                previous=None
                continue
            def inspect(fresh):
                try:
                    view=vision.recognized(fresh).safe()
                    if view.blocking_notice():
                        raise RuntimeError("竞秘结算出现未确认提示，保留本页")
                    if ctx.phase=="vine_exit":
                        lobby=vine_ui.lobby_page(view,fresh)
                        if vine_ui.opponent(lobby,fresh):
                            return True
                    elif accept_quote and accept_quote(view,fresh):
                        return True
                    return target(view,fresh)
                except (vine_ui.Moving,vision.TimedOverlay) as exc:
                    incidents.signal(ctx,"read",frame=fresh,error=exc,expected="结算")
                    return None

            if click_result.go_back(ctx,button,inspect,kind="exit" if ctx.phase=="vine_exit" else "next"):
                return True
            clicks.failed(ctx,"motion",expected="结算")
            previous=None
            continue
        previous=button
    incidents.signal(ctx,"unstable",frame=check.frame,expected="结算")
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
        for frame in reading.Step(ctx).frames():
            if frame is None:
                continue
            page=vision.recognized(frame).safe()
            if page.blocking_notice() or page.has("取消","确认","是否","放弃","竞秘失败","行程不足"):
                incidents.signal(ctx,"blocked",frame=frame,expected="结算")
                raise RuntimeError("结算内容与本次授权不符，保留当前页，未用行程")
            now=vine_ui.report(page)
            if not now:
                if not original and _quote(ctx,page,frame,amount):
                    initial=frame
                    break
                continue
            fields=set(now.split(" · "))
            if ("竞秘成功" not in fields or any(name in fields and name!=REPORTS[amount] for name in REPORTS.values())
                    or any(name in original and name!=REPORTS[amount] for name in REPORTS.values())):
                incidents.signal(ctx,"wrong_view",frame=frame,expected="结算")
                raise RuntimeError("胜局规格与本次定额不符，保留结算，未用行程")
            if REPORTS[amount] in fields and original<=fields:
                report=now
                break
        else:
            incidents.signal(ctx,"timeout",frame=ctx._frame,expected="结算",sent_count=0)
            raise RuntimeError("未核实本次胜局统计或原报价，保留当前页，未用行程")
    if report is not None:
        # 首通统计与本轮确认额对应才可打开下一页。尚未实测的高档胜局保留统计，不猜测报价。
        if "竞秘成功" not in report or REPORTS[amount] not in report.split(" · "):
            incidents.signal(ctx,"wrong_view",frame=ctx._frame,expected="结算",sent_count=0)
            raise RuntimeError("胜局规格与本次定额不符，保留结算，未用行程")

        known=set(report.split(" · "))
        def next_report(page,frame):
            """只接受原来缺失的字段。新字段出现后再等完整一致的双帧，不接受原先已读数值变化。"""
            latest=vine_ui.report(page)
            if not latest:
                return None
            fields=set(latest.split(" · "))
            if not known<=fields:
                if fields-known:
                    incidents.signal(ctx,"unstable",frame=frame,pending=False,expected="结算")
                    raise RuntimeError("竞秘统计出现不同的回合或得分，未继续")
                return None
            if fields!=known:
                known.update(fields)
                return None
            return vine_ui.report_close(page)

        # 已核实胜局规格，统计继续单独走公共报告页看护。报价、领取和已到账退出各有自己的阶段。
        ctx.phase="vine_report"
        ctx.log(f"已核对 {REPORTS[amount]}，查看本次胜局报价")
        if not _next(ctx,next_report,accept_quote=lambda page,frame:bool(_quote(ctx,page,frame,amount))):
            raise RuntimeError("本局统计未稳定，未用行程")
        # 统计翻页已实见本档报价。该图只作第一帧，仍由 _read_offer 复核余额、原档和相邻新帧。
        if ctx.frame_epoch==ctx.focus_epoch:
            initial=ctx._frame
    # 等待报价完整出现。不能通过循环重新发送实际付费动作。
    ctx.phase="vine_quote"
    ctx.log(f"核对 {amount//5} 份奖励、{amount} 点空闲行程和当前余额")
    result,settled=_claim(ctx,amount,initial=initial)
    # 只有原笔核销成功才开放本次退出。无论返回、超时或急停，撤销临时凭据，不二次领取。
    ctx.log(result)
    ctx.phase="vine_exit"
    ctx._vine_settled_exit=settled
    try:
        if not _next(ctx,lambda page,frame:exit_for(ctx,page,frame)):
            # 独立领取和牌局联动领取都须交还未完成状态，不能据非空结果继续队列。
            from modules.recovery.supervisor import Incomplete
            raise Incomplete(result+" · 未核实退出按钮，保留到账页，未再次领取")
        # go_back 只有实测大厅时才成功。确认后不等待已确认页面再次出现。
        ctx._vine_lobby_confirmed=True
        return result+" · 已退回竞秘大厅"
    finally:
        ctx._vine_settled_exit=None
