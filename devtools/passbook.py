"""侦探行令。分开核对页签、红点、固定入口和回执，禁止购买等级、解锁或选择物品。"""
from dataclasses import dataclass
import re
import time
import cv2
import numpy as np
import vision
from devtools import receipts


# 1080p 实机上方三个圆心相距 90 像素，右上红点在圆心右移 35、上移 36。
TABS=(798,888,978)
# 国服纪事与行录共用的本周经验上限。满额后纪事仍会亮红点、保留任务和一键收取按钮。
WEEK_LIMIT=12000
ACTIONS=("pass_chronicle","pass_experience","pass_items","pass_book","pass_back")


def active(frame):
    """依据完整金圈确定当前页，过场双亮、仅文字亮或缺帧都拒绝。"""
    if frame is None:
        return None
    y,x=np.ogrid[-41:42,-41:42]
    radius=np.hypot(x,y)
    arc=(radius>=30)&(radius<=37)
    lit=[]
    for index,center in enumerate(TABS):
        b,g,r=cv2.split(frame[23:106,center-41:center+42].astype(np.int16))
        gold=(g>=146)&(r>=180)&(r-b>=28)&arc
        # 实机宽四像素的圆环约 550 个金色像素，四象限均应有连续弧线。
        if gold.sum()>=315 and all(q.sum()>48 for q in (gold[:41,:41],gold[:41,41:],gold[41:,:41],gold[41:,41:])):
            lit.append(index)
    return lit[0] if len(lit)==1 else None


def _notification(frame,x,y):
    """以通知点实测圆心取 27 像素方框。中央为实心，整块红色背景或几笔红字都不算。"""
    b,g,r=cv2.split(frame[y-13:y+14,x-13:x+14].astype(np.int16))
    mask=(r>=173)&(r-g>=80)&(r-b>=105)
    return bool(mask[9:18,9:18].sum()>=63 and 90<=mask.sum()<=260)


def dot(frame,index):
    """读取顶部页签通知，横向偏移 35 像素，纵向圆心在第 28 行。"""
    return _notification(frame,TABS[index]+35,28)


def _chapter_cost(label):
    """仅排除纪事任务标题列中已核实的用量描述。真实扣费提示和不在任务行的文字保留。"""
    # 周任务领取前后会重排。四个标题行中心来自 1080p 纪事页，容许不足半个字高的偏移。
    if not any(abs(label.y-y)<15 for y in (406,522,636,751)):
        return False
    if label.text=="消耗任意精力":
        return 464<label.x<612
    return label.text in ("累计消耗200点空闲行程","累计消耗720点精力") and 540<label.x<630


def progress(page):
    """只接受行录或纪事的本周经验总数。读取同屏重复、分母冲突或上限外数字时返回空。"""
    values=[]
    for t in page.labels:
        if 934<t.x<1680 and 231<t.y<303 and t.text.startswith("本周经验上限"):
            match=re.fullmatch(r"本周经验上限:(\d{1,5})/12000",t.text)
            if not match or t.confidence<.70 or int(match[1])>WEEK_LIMIT:
                return None
            values.append(int(match[1]))
    return values[0] if len(values)==1 else None


def chapters(page):
    """纪事的三个固定栏目共同标识任务清单，不能从其他购买界面沿用。"""
    # 已领取的灰底在 1080p 整页和窄框都会把“日”识别为“白”。此别名仅限第一栏目，不参与点击。
    return all(page.only(names,(126,y-28,269,y+28))
               for names,y in ((("当日纪事","当白纪事"),451),(("本周纪事",),548),(("本期纪事",),643)))


def _correct(page,frame):
    """纪事标题只有整页读对但分数偏低时才补读。行录飘带遮住首字时，须另见完整下排和免费锁。"""
    if not page.only(("侦探行令",),(99,25,219,65)) or frame is None:
        return page
    changed=[]
    for t in page.labels:
        if (t.text in ("当日纪事","当白纪事") and .56<=t.confidence<.65
                and abs(t.x-197)<10 and abs(t.y-451)<8):
            rows,_=vision.reader().text_recognizer([frame[435:467,139:255],frame[432:470,137:257]])
            if len(rows)==2 and all(w.strip() in ("当日纪事","当白纪事") and q>=.65 for w,q in rows):
                t=vision.Label("当日纪事",t.x,t.y,float(min(q for _,q in rows)))
        elif (t.text in ("镇相的行迹","慎相的行迹") and t.confidence>=.70
                and abs(t.x-122)<11 and abs(t.y-524)<10 and locked(page,frame)
                and page.only(("真理的通途",),(55,743,188,826))):
            # 只处理实拍的装饰飘带误字。该标题和锁是上下文凭据，绝不能据此点击物品或解锁。
            t=vision.Label("真相的行迹",t.x,t.y,t.confidence)
        changed.append(t)
    return vision.Page(tuple(changed))


def safe(page):
    """行录页的等级购买是固定入口。只过滤这一处已核准的静态标题，弹窗或第二个购买字样仍交给通用检查。"""
    title=page.only(("侦探行令",),(99,25,219,65))
    book=page.only(("行录",),(100,66,172,105))
    shop=page.only(("等级购买",),(1316,247,1444,298))
    if title and book and shop and page.only(("真相的行迹",),(60,485,195,551)):
        page=vision.Page(tuple(t for t in page.labels if t is not shop))
    elif title and chapters(page):
        # 另一个常驻等级按钮在纪事页右上角。消耗任意精力是左侧的任务描述，不能据此授权任何消费。
        shop=page.only(("等级购买",),(1688,247,1835,298))
        page=vision.Page(tuple(t for t in page.labels if t is not shop and not _chapter_cost(t)))
    page.safe()
    if page.has("是否","确认","取消","选择奖励","放弃","消耗","进阶行令","选择一个","请选择","补领"):
        raise RuntimeError("侦探行令中有额外的选择或确认，未操作")
    return page


def read(page,frame):
    """用行令名称、子页标题、金圈和页面固定内容确认当前选项卡，无法确认则返回空。"""
    page=_correct(page,frame)
    # 入场动画可能只显示常驻的等级购买，标题还未完全出现。这样的帧永不用于输入。
    # 其它警告仍交给通用检查，不能用转场吞掉支付、网络异常或中央的第二处购买。
    shop=[t for t in page.labels if t.text=="等级购买" and 247<t.y<298 and
          (1316<t.x<1444 or 1688<t.x<1835)]
    if len(shop)==1:
        anchored=page.only(("侦探行令",),(99,25,219,65)) and shop[0].confidence>=.65
        if shop[0].x<1444:
            anchored=anchored and page.only(("行录",),(100,66,172,105)) and page.only(("真相的行迹",),(60,485,195,551))
        else:
            anchored=anchored and chapters(page)
        if not anchored:
            safe(vision.Page(tuple(t for t in page.labels if t is not shop[0] and not _chapter_cost(t))))
            return None
    p=safe(page)
    if not p.only(("侦探行令",),(99,25,219,65)):
        return None
    current=active(frame)
    if (current==0 and p.only(("行录",),(100,66,172,105))
            and p.only(("真相的行迹",),(60,485,195,551)) and p.only(("真理的通途",),(55,743,188,826))
            and progress(p) is not None):
        return "行录"
    if current==1 and chapters(p) and progress(p) is not None:
        # “纪事”位于金色纹章旁，整页识字经常漏掉。两个不同大小的短框必须独立通过。
        rows,_=vision.reader().text_recognizer([frame[60:102,80:190],frame[61:101,69:201]])
        if len(rows)==2 and all(t.strip()=="纪事" and q>=.65 for t,q in rows):
            return "纪事"
    return None


def locked(page,frame):
    """只接受右侧解锁按钮仍在、下排左侧的深底锁完整时的免费行录。绝不点击下排或右邻按钮。"""
    if not any(1600<t.x<1830 and 960<t.y<1018 and t.confidence>=.69 and
               t.text.rstrip("」]")=="解锁「真理的信标" for t in page.labels):
        return False
    # 实机小锁中心在 (126,651)，核对锁梁、上下缘、左右边、锁芯和左右空腔。
    ink=frame[640:662,112:140].min(axis=2)>163
    return bool(ink[:6,9:19].sum()>=12 and ink[8:10,6:22].sum()>=23 and
                ink[20,6:22].sum()>=12 and ink[11:19,5:7].sum()>=10 and ink[11:19,21:23].sum()>=10
                and ink[12:18,12:16].sum()>=8 and ink[11:18,8:11].sum()+ink[11:18,17:20].sum()<=4)


def collect(page,frame,*,items=False):
    """只认实机左侧黑底的一键收取。整页短横缺失只可由双框补正，拒绝解锁按钮和灰色禁用状态。"""
    whole=page.only(("一键收取","-键收取","键收取"),(1360,959,1478,1019))
    if items:
        if not dot(frame,0) or not locked(page,frame):
            return None
    else:
        # 从现场验收入口或正式流程进入都要在按下之前拦截。此限制不影响行录的免费物品。
        points=progress(page)
        if points is None or points>=WEEK_LIMIT:
            return None
        # 当日清单可能全部已领，周和本期仍可一键收取。实图两枚通知点面积为 143 至 144。
        # 必须同时看到纪事总红点、可领行或子栏目红点，以及下方经过双裁切确认的黑色总按钮。
        listed=page.buttons(("领取",),(1641,397,1755,807))
        pending=any(_notification(frame,407,y) for y in (516,612))
        if not dot(frame,1) or not (listed or pending):
            return None
    if (not whole or frame[977:1001,1324:1356].mean()>48 or frame[977:1001,1473:1505].mean()>48):
        return None
    rows,_=vision.reader().text_recognizer([frame[971:1007,1364:1464],frame[968:1010,1359:1469]])
    if len(rows)==2 and all(t.strip()=="一键收取" and q>=.68 for t,q in rows):
        return vision.Label("一键收取",1414,989,min(float(q) for _,q in rows))
    return None


def target(page,action,frame):
    """按行令页签和红点决定唯一动作。任何授权都不包含购买、解锁或等级加号。"""
    current=read(page,frame)
    if action=="pass_chronicle" and current=="行录" and dot(frame,1):
        return vision.Label("纪事",TABS[1],64)
    if action=="pass_book" and current=="纪事":
        return vision.Label("行录",TABS[0],64)
    if action=="pass_experience" and current=="纪事":
        return collect(page,frame)
    if action=="pass_items" and current=="行录":
        return collect(page,frame,items=True)
    if action=="pass_back" and current:
        return page.only(("侦探行令",),(99,25,219,65))
    return None


@dataclass(frozen=True)
class View:
    """保存同一帧行令页和已核实的信息。图像仅存在内存中，不用数组内容做对象比较。"""
    page:vision.Page
    frame:np.ndarray
    tab:str
    points:int
    items:bool
    experience:bool

    def signature(self):
        """连续性只比较页签、周经验和两个通知点，无需比较动画背景。"""
        return self.tab,self.points,self.items,self.experience


def wait(ctx,action=None,*,initial=None,previous=None,expect=None):
    """等待两个相同的有效行令页面。可要求动作按钮可用或指定领取已得到回执，最多等十八秒。"""
    from devtools import duel
    end=time.monotonic()+18
    last=None
    dismissed=False
    for i in range(24):
        ctx.check()
        if time.monotonic()>=end:
            break
        if i==0 and initial is not None:
            p,f=initial
        else:
            if i:
                ctx.wait(.055)
            f=duel.sample(ctx)
            if f is None:
                # 奖励弹出或滑动页签时可能短暂黑屏。仅清除连续读数，保留本次回执与已操作标记。
                last=None
                continue
            if previous is None and (i<5 or i%3) and initial is None:
                # 与 read 共用行录、纪事的金圈序号。切页未完成先补看顶部，五帧后每三帧检查一次整页。
                # 领取回执和已有入口首帧仍完整核实，不能因页签被发奖提示挡住就跳过回执。
                tab_index=active(f)
                if tab_index is None or expect and tab_index!={"行录":0,"纪事":1}.get(expect):
                    last=None
                    continue
            p=vision.scan(f)
        ctx.check()
        if p.obtained():
            # 可以关闭本次发奖的一张提示。原来就存在的弹窗和要求选择奖励的窗口不能自动处理。
            from devtools import chores
            if previous is None:
                raise RuntimeError("已有发奖提示，未进入侦探行令")
            if not dismissed:
                gift=chores._View(f,chores.gift_title(f,p.safe()))
                chores._navigate(ctx,gift,"dismiss")
                dismissed=True
            last=None
            continue
        tab=read(p,f)
        if not tab or expect and tab!=expect or action and not target(p,action,f):
            last=None
            continue
        current=View(p,f,tab,progress(p),dot(f,0),dot(f,1))
        if previous is not None:
            # 这次确实从未满升到满额时，纪事红点和按钮可能还在。要求两次相同的新读数，
            # 不能把原先就已满、未变化或仅有红点的情况记成获得经验。
            reached_limit=(tab==previous.tab=="纪事" and previous.points<WEEK_LIMIT==current.points
                           and not p.has("点击空白区域","已获得"))
            if reached_limit:
                if last==current.signature() and time.monotonic()<=end:
                    return current
                last=current.signature()
                continue
            # tab 不变、经验增加且纪事红点消失，或行录红点消失且免费奖励按钮收起。
            if (current.tab!=previous.tab or current.points<previous.points
                    or current.experience and tab=="纪事" or current.items and tab=="行录"
                    or tab=="纪事" and current.points==previous.points
                    or tab=="行录" and (not dismissed or current.points!=previous.points)
                    or p.has("键收取","点击空白区域","已获得")):
                last=None
                continue
        # 认出实际红点、金圈和对应内容后就使用本帧。无红点时仍等一帧以免误跳过。
        if time.monotonic()<=end and (current.experience or current.items or previous or last==current.signature()):
            return current
        last=current.signature()
    raise RuntimeError("未能连续核实行令页、周经验和通知点，没有重复操作")


def send(ctx,view,action):
    """输入一次已核实的行令操作。领取先落盘，再发送唯一一次点击，返回待核对凭据。"""
    button=target(view.page,action,view.frame)
    if not button:
        raise RuntimeError("当前行令页面不符合预期，未操作")
    # 输入前的局部特征检查由控制器负责，避免再扫活动背景和滚动的奖励列表。
    if view.frame is not vars(ctx).get("_frame"):
        raise RuntimeError("行令页或领取入口已变化，未操作")
    ctx.check()
    ctx.phase=action
    if action=="pass_back":
        ctx.key("esc",.065)
        return None
    ticket=None
    if action in ("pass_experience","pass_items"):
        ctx.log(f"{view.tab} · 本周累计经验 {view.points}，已核实一键收取")
        ticket=receipts.begin(ctx,"passbook")
        ctx.claim_attempted=True
    ctx.click(button.x,button.y)
    return ticket


def summarize(view):
    """仅展示红点和周经验，红点不等于本次已领取。"""
    names=[name for name,lit in (("纪事",view.experience),("行录",view.items)) if lit]
    return f"侦探行令 · {view.tab}，本周经验 {view.points}/12000，"+("、".join(names)+"有红点" if names else "两页均无红点")


def collect_all(ctx,current):
    """先领纪事经验，再检查升级带来的行录红点。两个入口各至多一次。返回结果文字和最终页面。"""
    results=[]
    for tab,switch,claim in (("纪事","pass_chronicle","pass_experience"),("行录","pass_book","pass_items")):
        if not (current.experience if tab=="纪事" else current.items):
            continue
        if current.tab!=tab and not (tab=="纪事" and current.points==WEEK_LIMIT):
            send(ctx,current,switch)
            current=wait(ctx,expect=tab)
        # 在行录就看到满额时省去往返，真的切过页则只用新画面的经验。
        if tab=="纪事" and current.points==WEEK_LIMIT:
            results.append("纪事本周经验已满 12000/12000，跳过经验领取")
            ctx.log(results[-1])
            continue
        # 切页后若目标还未加载，再在原位等待。已出现时不重新识别整页。
        before=current if target(current.page,claim,current.frame) else wait(ctx,claim,expect=tab)
        ticket=send(ctx,before,claim)
        current=wait(ctx,previous=before,expect=tab)
        receipts.finish(ctx,ticket)
        result=(f"纪事经验 {before.points} → {current.points}" if tab=="纪事" else "免费行录奖励已到账")
        ctx.log(result)
        results.append(result)
    result="，".join(results) if results else "跳过，行动前纪事和行录均无红点"
    return result,current


def run(ctx,*,preview=False):
    """预览只导航和检查，正式任务按红点收取，回到城市或菜单方便衔接下一项。"""
    from devtools import city
    start=city.enter(ctx,"passbook")
    view=wait(ctx,initial=start)
    info=summarize(view)
    if preview:
        return info+"，未收取"
    ctx.log(info)
    result,final=collect_all(ctx,view)
    send(ctx,final,"pass_back")
    city.home(ctx)
    return result
