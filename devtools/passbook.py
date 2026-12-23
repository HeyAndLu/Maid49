"""侦探行令。分开核对页签、红点、固定入口和回执，禁止购买等级、解锁或选择物品。"""
from dataclasses import dataclass
import re
import time
import cv2
import numpy as np
import vision
from devtools import feedback,menu_recovery,receipts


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


# 1920×1080 纪事原图已扣除窗口边框。按任务行和左侧栏目分别定位，任务描述不会提供按钮坐标。
CHAPTERS=(("当日纪事",451),("本周纪事",548),("本期纪事",643))
COST_TITLES=("消耗任意精力","累计消耗200点空闲行程","累计消耗720点精力")
# 只识别行令标题、经验和常驻按钮、任务列表、弹层及底栏。保留弹窗正文和确认按钮，不采集左下标识。
PASS_AREAS=((53,15,285,129),(875,207,1884,317),(40,355,326,854),(377,313,1838,879),
            (601,131,1300,309),(545,885,1878,1042))


def _grey_paper(band):
    """实测已领取纸面约 108。限制三个通道的亮度和色偏，排除金色、彩色面板和暗底。"""
    return (band.min(axis=2)>=85)&(band.max(axis=2)<=135)&(np.ptp(band,axis=2)<=15)


def _claimed_rows(frame,band):
    """从当前纪事列表定位已领取的灰卡。三项证据只用来解释卡片标题，不授权领取或关闭弹窗。"""
    # 国服 1080p 实测，收取后纸面约 108，卡间隙 157～184。独立找每张灰卡，允许与亮卡混排。
    grey=_grey_paper(band)
    edges=np.flatnonzero(np.diff(np.r_[False,grey.mean(axis=1)>=.90,False]))
    candidates=[]
    boxes=[]
    for top,bottom in zip(edges[::2],edges[1::2]):
        if not 70<=bottom-top<=110:
            continue
        # 右侧文字中心距本行上缘 49 像素。四张实测卡各有约 322 个绿色勾选像素。
        y=368+int(top)+49
        b,g,r=cv2.split(frame[y-34:y+30,1490:1553].astype(np.int16))
        if not 160<=np.count_nonzero((g-r>6)&(g-b>32)&(g>=75))<=600:
            continue
        candidates.append(368+int(top)+26)
        boxes.extend(((1649,y-18,1734,y+18),(1644,y-21,1739,y+21)))
    if not candidates:
        return ()
    marks=vision.words_at(frame,*boxes)
    return tuple(center for center,left,right in zip(candidates,marks[::2],marks[1::2])
                 if all(text=="已领取" and score>=.65 for text,score in (left,right)))


def _card_rows(frame):
    """由本帧纪事纸面边缘定位可见任务标题。完成、重排或滚动后重新找卡，不按行号记任务。"""
    # 1080p 实测卡片中间无字，纸面约 217，间隙 157～184。抽样避开两侧标题和奖励图标。
    # 标题距纸面上缘 26 像素，正常卡高 104，底行会裁短。单条高光和整块白色弹窗都不算卡。
    band=frame[368:817,817:1430:8]
    strip=band.min(axis=2)
    # 首行边角有装饰阴影。实测阴影下第 6 百分位只有 164，但中位数仍是 217。
    # 此处只定位卡边，中央遮挡仍由 _uncovered 独立检查，不能用纸面亮度推断按钮可用。
    paper=(strip>=198).mean(axis=1)>=.72
    edges=np.flatnonzero(np.diff(np.r_[False,paper,False]))
    bright=tuple(int(top)+368+26 for top,bottom in zip(edges[::2],edges[1::2]) if 46<=bottom-top<=110)
    return tuple(sorted((*bright,*_claimed_rows(frame,band))))


def _chapter_cost(label,rows):
    """只有完整已知标题且位于当前某张任务卡的左栏才属于静态说明。"""
    if not any(abs(label.y-y)<15 for y in rows):
        return False
    if label.text==COST_TITLES[0]:
        return 464<label.x<612
    return label.text in COST_TITLES[1:] and 540<label.x<630


def _cost_line(label):
    """宽范围仅决定是否需要等新帧，不能代替任务卡核验。购买、确认和选择文字仍完整保留。"""
    return (464<label.x<668 and 365<=label.y<=830 and "消耗" in label.text
            and bool(re.fullmatch(r"(?:累|计|累计)?消耗[任意精力空闲行程点0-9]{0,11}",label.text)))


def _description(frame,label,y):
    """仅补读同一条已知文案。不同宽度的两份读数和原残词均须相符，窗口内没有按钮。"""
    for title in COST_TITLES:
        if label.text not in title:
            continue
        # 国服纪事每个汉字约 20 像素，数字约 11 像素。末尾预留 7 像素，第二框向两侧各扩 4。
        right=483+sum(11 if ch.isdigit() else 20 for ch in title)
        rows=vision.words_at(frame,(470,y-15,right,y+15),(466,y-18,right+4,y+18))
        if all(s==title and q>=.65 for s,q in rows):
            return vision.Label(title,(476+right)//2,y,min(q for _,q in rows))
    return None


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


def _weekly(page,frame,current):
    """纪事周经验靠近长边亮线。只在整行漏读时用窄框补齐，保留分母、数值和同屏冲突检查。"""
    if current!=1 or progress(page) is not None:
        return page
    labels=[t for t in page.labels if 934<t.x<1680 and 231<t.y<303 and t.text.startswith("本周经验上限")]
    if len(labels)>1:
        return page
    # 纪事上限栏右端在 x=1650。两框必须独立读到完整标题和同一数值，不能从经验条猜。
    values=vision.words_at(frame,(1391,250,1659,280),(1383,246,1661,284))
    text=values[0][0].replace("：",":")
    if (not re.fullmatch(r"本周经验上限:\d{1,5}/12000",text)
            or not all(s.replace("：",":")==text and q>=.70 for s,q in values)):
        return page
    for t in page.labels:
        if 1360<t.x<1660 and 234<t.y<291 and re.search(r"\d",t.text) and t.text not in text:
            return page
    if labels and labels[0].text not in text:
        return page
    checked=vision.Label(text,1556,265,min(q for _,q in values))
    return vision.Page(tuple(t for t in page.labels if t not in labels)+(checked,))


def _column(page,name,y):
    """固定栏位只能读出一个对应页名。相似的本周和本期共同参与判别，歧义不按位置猜。"""
    names=tuple(title for title,_ in CHAPTERS)
    hit=page.only(names,(126,y-28,269,y+28))
    return bool(hit and hit.text==name)


def chapters(page):
    """纪事的三个固定栏目共同标识任务清单，不能从其他购买界面沿用。"""
    return all(_column(page,name,y) for name,y in CHAPTERS)


def _chronicle_title(frame):
    """金色纹章会干扰整行，进入及返回共用两个不含任务栏的左上标题框。"""
    rows=vision.words_at(frame,(104,61,167,99),(99,57,173,103))
    return all(vision.page_word(t,q,("纪事",)) for t,q in rows)


def _shop_label(t,current):
    """仅检查两页不同位置的常驻等级入口。未知页签与确认窗口内的购买不在此列。"""
    return (247<t.y<298 and (current==0 and 1316<t.x<1444 or current==1 and 1688<t.x<1835)
            and t.text in ("等级购买","级购买","购买"))


def _correct(page,frame,current,centers=None):
    """只按同一页签的固定区域补读说明。原文本中的风险提示不能由模糊匹配替换。"""
    if frame is None or current not in (0,1):
        return page
    if not page.only(("侦探行令",),(99,25,219,65)):
        # 纪事左上金纹饰会影响整行检测。固定两框仅补标题，不能补出任何按钮或消费条件。
        boxes=((106,36,192,62),(102,33,196,65))
        rows=vision.words_at(frame,*boxes)
        if not all(vision.page_word(s,q,("侦探行令",)) for s,q in rows):
            return page
        page=vision.Page((*page.labels,vision.Label("侦探行令",149,49,min(q for _,q in rows))))
    changed=[]
    if current==1:
        if centers is None:
            centers=_card_rows(frame)
        names=tuple(name for name,_ in CHAPTERS)
        for name,y in CHAPTERS:
            if _column(page,name,y):
                continue
            rows=vision.words_at(frame,(142,y-17,251,y+17),(138,y-20,256,y+20))
            if all(vision.page_word(s,q,names)==name for s,q in rows):
                # 原栏若明确读成了另一栏，不用补读去覆盖冲突的证据。
                if not page.only(names,(126,y-28,269,y+28)):
                    changed.append(vision.Label(name,197,y,min(q for _,q in rows)))
    for t in page.labels:
        if current==1 and _shop_label(t,current) and (t.text!="等级购买" or t.confidence<.65):
            # 右上等级购买与底部一键收取不在同一列。残词须两次实读完整原文才可判成固定背景。
            rows=vision.words_at(frame,(1710,258,1804,287),(1706,255,1808,290))
            if all(s=="等级购买" and q>=.65 for s,q in rows):
                t=vision.Label("等级购买",1757,273,min(q for _,q in rows))
        elif current==1 and _cost_line(t) and not _chapter_cost(t,centers):
            y=next((y for y in centers if abs(t.y-y)<15),None)
            if y is not None:
                t=_description(frame,t,y) or t
        elif (t.text in ("镇相的行迹","慎相的行迹") and t.confidence>=.70
                and abs(t.x-122)<11 and abs(t.y-524)<10 and locked(page,frame)
                and page.only(("真理的通途",),(55,743,188,826))):
            # 只处理实拍的装饰飘带误字。该标题和锁是上下文凭据，绝不能据此点击物品或解锁。
            t=vision.Label("真相的行迹",t.x,t.y,t.confidence)
        changed.append(t)
    return vision.Page(tuple(changed))


def safe(page,centers=(),*,ctx=None):
    """仅过滤已核准页面固定位置上的常驻入口及任务标题。真实消费、第二处购买与弹窗仍然拦截。"""
    title=page.only(("侦探行令",),(99,25,219,65))
    book=page.only(("行录",),(100,66,172,105))
    shop=page.only(("等级购买",),(1316,247,1444,298))
    if title and book and shop and page.only(("真相的行迹",),(60,485,195,551)):
        page=vision.Page(tuple(t for t in page.labels if t is not shop))
    elif title and chapters(page):
        # 另一个常驻等级按钮在纪事页右上角。消耗任意精力是左侧的任务描述，不能据此授权任何消费。
        shop=page.only(("等级购买",),(1688,247,1835,298))
        page=vision.Page(tuple(t for t in page.labels if t is not shop and not _chapter_cost(t,centers)))
    try:
        page.safe()
    except vision.ResourcePrompt:
        if ctx is not None:
            feedback.detail(ctx,"pass_notice")
        raise
    if page.blocking_notice() or page.has("是否","确认","取消","选择奖励","放弃","消耗","进阶行令","选择一个","请选择","补领","花费","扣除"):
        if ctx is not None:
            feedback.detail(ctx,"pass_notice")
        raise RuntimeError("侦探行令中有额外的选择或确认，未操作")
    return page


def _miss(ctx,code):
    """只写固定诊断代号，无任务正文、数值或画面。"""
    if ctx is not None:
        feedback.detail(ctx,code)
    return None


def _inspect(page,frame,ctx=None):
    """同时核实行令的标题、金圈和固定栏目。局部缺字仅请求新帧，明确提示不授权重试。"""
    current=active(frame)
    centers=_card_rows(frame) if current==1 else ()
    page=_correct(page.check_update(),frame,current,centers)
    title=page.only(("侦探行令",),(99,25,219,65))
    shops=[t for t in page.labels if _shop_label(t,current) or (t.text=="等级购买" and 247<t.y<298
           and (1316<t.x<1444 or 1688<t.x<1835))]
    # 动画中先看见任务描述的一部分时，保留其他文字的全部风险检查。这样的画面永不返回可操作结果。
    incomplete=[t for t in page.labels if _cost_line(t) and not _chapter_cost(t,centers)]
    book=page.only(("行录",),(100,66,172,105)) and page.only(("真相的行迹",),(60,485,195,551))
    columns=chapters(page)
    anchored=title and ((current==0 and book) or (current==1 and columns))
    if len(shops)==1:
        anchored=(anchored and shops[0].text=="等级购买" and shops[0].confidence>=.65
                  and (shops[0].x<1444)==(current==0))
    if not anchored or incomplete:
        # 仅在这张必定丢弃的帧上检查其余风险。不能把剔除过动画行的页面交给收取、切页或退出。
        rest=vision.Page(tuple(t for t in page.labels if not (len(shops)==1 and t is shops[0])
                               and not _cost_line(t)))
        safe(rest,ctx=ctx)
        if any(not any(abs(t.y-y)<15 for y in centers) for t in incomplete):
            return _miss(ctx,"pass_slide")
        if incomplete:
            return _miss(ctx,"pass_text")
        return _miss(ctx,"pass_rows" if current==1 and not columns else "pass_head")
    safe(page,centers,ctx=ctx)
    page=_weekly(page,frame,current)
    points=progress(page)
    if points is None:
        return _miss(ctx,"pass_points")
    if current==0:
        if not page.only(("真理的通途",),(55,743,188,826)):
            return _miss(ctx,"pass_head")
        tab="行录"
    else:
        if not _chronicle_title(frame):
            return _miss(ctx,"pass_head")
        tab="纪事"
    return View(page,frame,tab,points,dot(frame,0),dot(frame,1),centers)


def _uncovered(page,frame,centers=None):
    """通用矩形检测也可能命中纪事长卡。仅允许同帧已核实的四行亮卡或已领灰卡连续铺满。"""
    if vision.clear_frame(frame):
        return True
    if (active(frame)!=1 or not chapters(page) or not page.only(("侦探行令",),(99,25,219,65))
            or page.blocking_notice() or page.has("确定","确认","取消","选择奖励","是否","已获得","点击空白")):
        return False
    # 每行分别判断，不能把弹窗的暗边和亮底拼成一条。灰卡须先通过同一帧的对勾与双框“已领取”。
    if centers is None:
        centers=_card_rows(frame)
    if len(centers)!=4:
        return False
    for y in centers:
        paper=frame[y-13:y+22:3,817:1430:4].astype(np.int16)
        if np.ptp(paper.mean(axis=(0,2)))>28:
            return False
        if np.mean(paper.min(axis=2)>165)<.97 and np.mean(_grey_paper(paper))<.97:
            return False
    return True


def list_hint(page,frame):
    """仅分流读图。标题漏读时用金圈和对应栏位引导补读，绝不凭提示发 Esc。"""
    if page.only(("侦探行令",),(99,25,219,65)):
        return True
    current=active(frame)
    return current in (0,1) and any(_shop_label(t,current) for t in page.labels)


def back_title(page,frame):
    """返回已核实的行令列表标题，仅供退出。周经验数字不参与返回判定，不给任何领取授权。"""
    current=active(frame)
    if current not in (0,1):
        return None
    centers=_card_rows(frame) if current==1 else ()
    page=_correct(page.check_update(),frame,current,centers)
    title=page.only(("侦探行令",),(99,25,219,65))
    if not title or not _uncovered(page,frame,centers):
        return None
    if current==1:
        if not chapters(page) or not _chronicle_title(frame):
            return None
    elif not (page.only(("行录",),(100,66,172,105)) and page.only(("真相的行迹",),(60,485,195,551))
              and page.only(("真理的通途",),(55,743,188,826))):
        return None
    if any((_cost_line(t) and not _chapter_cost(t,centers)) or
           (_shop_label(t,current) and (t.text!="等级购买" or t.confidence<.65)) for t in page.labels):
        return None
    if safe(page,centers).has("已获得","获得道具","点击空白","领取奖励","确定","选择物品","退出登录"):
        return None
    return title


def returnable(page,frame):
    """仅判断能否退出已核实的行令列表，与按 Esc 前的判断保持一致。"""
    return back_title(page,frame) is not None


def read(page,frame):
    """供输入看护和菜单返回使用，只有通过全部行令检查才返回实际页名。"""
    view=_inspect(page,frame)
    return view.tab if view else None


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
    # 两页都以左侧黑底为准。整页漏掉“一”可以用原位双框核验，冲突的按钮文字不能被覆盖。
    labels=[t for t in page.labels if 1352<t.x<1478 and 959<t.y<1019]
    if any(t.text not in ("一键收取","-键收取","键收取","—键收取") for t in labels):
        return None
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
        pending=any(_notification(frame,407,y) for y in (420,516,612))
        if not dot(frame,1) or not (listed or pending):
            return None
    if frame[977:1001,1324:1356].mean()>48 or frame[977:1001,1473:1505].mean()>48:
        return None
    # 纪事实际文字左缘比旧识别框左边更靠左，保留首横。行录仍兼容原先的中心位置。
    x=1414 if items else 1406
    rows=vision.words_at(frame,(x-53,971,x+53,1007),(x-58,968,x+58,1010))
    if all(t=="一键收取" and q>=.68 for t,q in rows):
        return vision.Label("一键收取",x,989,min(q for _,q in rows))
    return None


def target(page,action,frame):
    """按行令页签和红点决定唯一动作。任何授权都不包含购买、解锁或等级加号。"""
    if action=="pass_back":
        return back_title(page,frame)
    view=_inspect(page,frame)
    return _target(view,action) if view else None


def _target(view,action):
    """只使用同一帧中已核实的页名、数字和位置，避免重复识别产生互相矛盾的结论。"""
    current,page,frame=view.tab,view.page,view.frame
    if action=="pass_chronicle" and current=="行录" and view.experience:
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
    centers:tuple=()

    def signature(self):
        """切页和重排后必须再次稳定。只比较任务卡的位置，不限定哪条任务在第几行。"""
        return self.tab,self.points,self.items,self.experience,self.centers


def receipt_page(ctx,frame,page):
    """只在本次行令收取后识别发奖层。清除的背景文字须与领取前同名、同位，其余仍走通用拦截。"""
    from devtools import chores
    gift=chores.gift_title(frame,page)
    mark=vars(ctx).get("_pass_receipt")
    if not mark or gift.obtained():
        return gift
    previous,ticket,epoch=mark
    if (ticket.name!="passbook" or ticket not in ctx.ledger.pending() or epoch!=ctx.focus_epoch
            or ctx.focus_pending.is_set() or gift.check_update().blocking_notice()
            or not gift.exact(("已获得",),(910,201,1010,271))
            or not gift.exact(("点击空白区域关闭",),(700,930,1220,1040))):
        return gift
    current=1 if previous.tab=="纪事" else 0
    def background(t):
        """中央按钮从不参与过滤。领取行只认原纪事右栏已经出现过的单行文字。"""
        if t.confidence<.65 or not any(t.near(old) for old in previous.page.labels):
            return False
        if t.text=="等级购买":
            return _shop_label(t,current)
        return (current==1 and (_chapter_cost(t,previous.centers) or t.text=="领取" and 1641<t.x<1755 and 397<t.y<807))
    return vision.Page(tuple(t for t in gift.labels if not background(t)))


# 1080p 实机右侧黑按钮范围为 x=980…1276，左侧金按钮到 942 为止。
# 落点在黑按钮内偏右，移入后不遮住中心的两个字。左侧按钮只用于辨认页面。
ITEM_OK=(1194,977)


def item_notice(frame,page=None):
    """只认行录免费道具的展示层。物品数量会变，广告说明和两个按钮必须逐字一致。"""
    if frame is None or active(frame) is not None or not vision.clear_frame(frame):
        return False
    if page is None:
        page=vision.sections(frame,PASS_AREAS)
    if (page.safe().blocking_notice() or page.has("取消","选择","是否","花费","消耗","扣除","放弃",
                                                 "确定","使用","前往","补领","继续","￥","¥")):
        return False
    for t in page.labels:
        if "确认" in t.text and not (t.text=="确认" and 1090<t.x<1166 and 954<t.y<1000):
            return False
        if "解锁" in t.text and not (785<t.x<1130 and 574<t.y<624 or 653<t.x<932 and 950<t.y<1005):
            return False
    # 金底、黑底均取无字区域。右侧文字在当前客户端约 0.66，须两处裁框同读且另有两帧核实。
    if frame[966:987,662:683].mean()<145 or frame[966:987,1012:1072].mean()>65:
        return False
    boxes=((874,207,1049,261),(800,578,1121,620),(670,951,910,1003),
           (1096,958,1158,996),(1090,955,1166,999))
    expected=("获得道具","解锁「真相的通途」可额外获取","解锁「真理的信标」","确认","确认")
    return all(text==wanted and score>=minimum for (text,score),wanted,minimum in
               zip(vision.words_at(frame,*boxes),expected,(.70,.70,.70,.65,.65)))


def notice_current(ctx):
    """输入许可仅属于本帧、同一焦点及未按下的右侧按钮。已发出的领取不能兼作关闭许可。"""
    mark=vars(ctx).get("_pass_notice")
    return bool(mark and ctx.phase=="pass_notice_close" and mark[0] is ctx._frame
                and mark[1]==ctx.frame_epoch==ctx.focus_epoch and mark[2]==ctx.delivered
                and mark[3] is vars(ctx).get("_pass_receipt") and mark[3][1] in ctx.ledger.pending()
                and not ctx.focus_pending.is_set() and not vars(ctx).get("_payment"))


def close_item_notice(ctx,previous,*,initial,deadline):
    """核对相邻两帧，只关闭已显示的道具层。不申请领取、不核销凭据，返回后由原任务核对行录。"""
    from devtools import screen_guard
    original=ctx.phase
    sent=ctx.delivered
    epoch=ctx.focus_epoch
    receipt=vars(ctx).get("_pass_receipt")
    if (not receipt or receipt[0] is not previous or previous.tab!="行录" or not previous.items
            or original!="pass_items" or not ctx.claim_attempted or receipt[1].name!="passbook"
            or receipt[1] not in ctx.ledger.pending() or receipt[2]!=epoch
            or not locked(previous.page,previous.frame)):
        raise RuntimeError("行录道具未对应本次免费收取，未关闭")
    ready=False
    ctx.phase="pass_notice_close"
    try:
        for frame in vision.pairs(ctx,initial=initial,deadline=deadline):
            if ctx.focus_epoch!=epoch or ctx.delivered!=sent:
                break
            if frame is None or not item_notice(frame):
                feedback.detail(ctx,"pass_receipt")
                ready=False
                continue
            if not ready:
                ready=True
                continue
            ctx.check()
            if time.monotonic()>=deadline:
                break
            receipts.check_day(ctx)
            ctx._pass_notice=(frame,epoch,sent,receipt)
            try:
                ctx.click(*ITEM_OK)
            except screen_guard.NavChanged:
                if ctx.delivered==sent:
                    ready=False
                    ctx.log("行录确认尚未按下，重新核对道具和两个按钮")
                    continue
            finally:
                ctx._pass_notice=None
            ctx.log("行录 · 已点右侧确认，只核对行录红点和周经验")
            return
    finally:
        ctx.phase=original
    raise RuntimeError("行录道具提示未能连续核实，未重复收取")


def wait(ctx,action=None,*,initial=None,previous=None,expect=None):
    """四帧一组，轮间按立即、1、2、3、4 秒的间隔补读，最多 30 秒。领取后只核对原回执。"""
    from devtools import duel
    end=time.monotonic()+30
    last=None
    epoch=ctx.focus_epoch
    dismissed=False
    for i in range(4*(vision.MAX_RETRIES+1)):
        if i and not i%4:
            if not vision.wait_retry(ctx,i//4,deadline=end):
                break
            feedback.detail(ctx,f"pass_retry_{i//4}")
            ctx.log(f"行令重读 · 第 {i//4}/{vision.MAX_RETRIES} 次")
            last=None
        ctx.check()
        if time.monotonic()>=end:
            break
        if i==0 and initial is not None:
            p,f=initial
        else:
            if i%4:
                ctx.wait(.055)
            f=duel.sample(ctx)
            if f is None:
                # 奖励弹出或滑动页签时可能短暂黑屏。仅清除连续读数，保留本次回执与已操作标记。
                last=None
                continue
            if previous is None and i%4!=3:
                tab_index=active(f)
                if tab_index is None or expect and tab_index!={"行录":0,"纪事":1}.get(expect):
                    feedback.detail(ctx,"pass_head")
                    last=None
                    continue
            # 只扫本页标题、清单、底栏和完整的中央提示区。实际按下仍由输入看护核实独立新画面。
            p=vision.sections(f,PASS_AREAS)
        ctx.check()
        if epoch!=ctx.focus_epoch or ctx.frame_epoch!=ctx.focus_epoch or f is not ctx._frame:
            epoch=ctx.focus_epoch
            last=None
            continue
        if previous is not None:
            # 只有刚发出的免费行录领取可自动处理这个版式。普通确认、纪事、预览和旧提示均不走此分支。
            item_layer=previous.tab=="行录" and active(f) is None
            if item_layer and p.has("获得道具","真相的通途","可额外获取"):
                if not dismissed:
                    close_item_notice(ctx,previous,initial=f,deadline=end)
                    dismissed=True
                last=None
                continue
            # 淡入淡出时可能只读到右下的“确认”。只允许在原时限内等下一帧，不拿孤立按钮签发点击。
            if item_layer and any(t.text=="确认" and 1090<t.x<1166 and 954<t.y<1000 for t in p.labels):
                if not p.safe().blocking_notice() and not p.has("是否","取消","消耗","选择","扣除","花费"):
                    feedback.detail(ctx,"pass_receipt")
                    last=None
                    continue
            # 发出本次领取后再补读，不能把覆盖在原页的半张发奖提示当成已退出。
            from devtools import chores
            gift=chores._View(f,receipt_page(ctx,f,p))
            if gift.page.has("已获得","点击空白区域关闭"):
                # 未出现回执时仍由 read 处理行令固定的等级购买，避免普通页触发通用购买警告。
                state=chores._receipt(ctx,gift,previous,dismissed)
                if state is not None:
                    dismissed=state
                    last=None
                    continue
        elif p.obtained():
            raise RuntimeError("已有发奖提示，未进入侦探行令")
        current=_inspect(p,f,ctx)
        if not current or expect and current.tab!=expect:
            last=None
            continue
        tab=current.tab
        if action and not _target(current,action):
            feedback.detail(ctx,"pass_collect" if action in ("pass_experience","pass_items") else "pass_drift")
            last=None
            continue
        ctx.check()
        if (f is not ctx._frame or epoch!=ctx.focus_epoch or ctx.focus_pending.is_set()
                or ctx.frame_epoch!=epoch):
            epoch=ctx.focus_epoch
            last=None
            continue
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
            # 任务完成后可能仍显示灰色的一键收取。文字本身不等于仍可领取。
            # 纪事要核实经验上涨和本页红点消失，行录要看到实际发奖、原经验与本页红点消失。
            if (current.tab!=previous.tab or current.points<previous.points
                    or current.experience and tab=="纪事" or current.items and tab=="行录"
                    or tab=="纪事" and current.points==previous.points
                    or tab=="行录" and (not dismissed or current.points!=previous.points)
                    or p.has("点击空白区域","已获得")):
                feedback.detail(ctx,"pass_receipt")
                last=None
                continue
        # 另一页仍亮红点不能替代这一页的回读。初次打开、切页和领取后均要求两帧一致。
        if last and last[:4]==current.signature()[:4] and last[4]!=current.centers:
            feedback.detail(ctx,"pass_slide")
        if time.monotonic()<=end and last==current.signature():
            return current
        last=current.signature()
    if previous is not None:
        raise RuntimeError("行令领取回执未核实，没有重复操作")
    if action in ("pass_experience","pass_items"):
        raise menu_recovery.Unreadable("行令一键收取未核实，未按下")
    raise menu_recovery.Unreadable("行令切页后未读清页签、周经验与红点")


def tab_point(action):
    """给出纪事或行录顶部页签的实测圆心，其他动作没有可用落点。"""
    return {"pass_chronicle":(TABS[1],64),"pass_book":(TABS[0],64)}.get(action)


def same_tab(ctx,frame):
    """临按前只读页签、周经验、两个红点及风险区。悬停时不要求图标仍与未悬停时逐像素相同。"""
    mark=vars(ctx).get("_pass_turn")
    if (not mark or mark[0] is not ctx._frame or mark[1]!=ctx.phase or mark[2]!=ctx.focus_epoch
            or ctx.frame_epoch!=ctx.focus_epoch or mark[3]!=ctx.delivered or ctx.focus_pending.is_set()):
        return False
    # 同一帧独立核对上方金圈、两枚通知点、左上标题和中央确认区。购买、支付提示仍使用完整否决规则。
    if frame is None:
        return False
    page=vision.sections(frame,PASS_AREAS).check_update()
    if not _uncovered(page,frame):
        feedback.detail(ctx,"pass_cover")
        return False
    if page.blocking_notice() or page.has("确认","取消","是否","放弃","已获得","点击空白区域"):
        return False
    current=_inspect(page,frame,ctx)
    matches=bool(current and current.signature()==mark[4] and _target(current,ctx.phase))
    if not matches:
        feedback.detail(ctx,"pass_drift")
    return matches


def _change_tab(ctx,view,action):
    """仅在页签点击未发出时重新定位。按下后只等实际目标页，切页不能重复申请免费领取。"""
    from devtools import screen_guard
    wanted="纪事" if action=="pass_chronicle" else "行录"
    ctx.phase=action
    sent=ctx.delivered
    for frame in vision.samples(ctx,initial=view.frame,observe_only=True):
        if frame is None or frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
            continue
        page=view.page if frame is view.frame else vision.sections(frame,PASS_AREAS)
        if page.check_update().blocking_notice() or page.obtained():
            raise RuntimeError("行令切页出现其他提示，未点击")
        checked=view if frame is view.frame else _inspect(page,frame,ctx)
        if not checked:
            continue
        if checked.tab==wanted or ctx.delivered!=sent:
            break
        button=_target(checked,action)
        if not button or (button.x,button.y)!=tab_point(action):
            continue
        signature=checked.signature()
        if signature!=view.signature():
            continue
        ctx._pass_turn=(frame,action,ctx.frame_epoch,sent,signature)
        try:
            ctx.click(button.x,button.y)
        except screen_guard.NavChanged:
            if ctx.delivered==sent:
                feedback.detail(ctx,"pass_recheck")
                ctx.log("行令切页尚未按下，重新核对原页和目标页签")
                continue
        finally:
            ctx._pass_turn=None
        feedback.detail(ctx,"pass_switch")
        break
    else:
        raise menu_recovery.Unreadable("行令切页多次未核实原页，未点击")
    result=wait(ctx,expect=wanted)
    feedback.detail(ctx,"pass_ready")
    return result


def send(ctx,view,action):
    """发送一次已核实的行令操作。切页返回新页，领取先登记本轮凭据再发唯一一次点击。"""
    if tab_point(action):
        return _change_tab(ctx,view,action)
    button=_target(view,action)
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
    if action not in ("pass_experience","pass_items"):
        raise RuntimeError("未登记的行令入口，未操作")
    ctx.log(f"{view.tab} · 本周累计经验 {view.points}，已核实一键收取")
    ticket=receipts.begin(ctx,"passbook")
    if ticket is None or ticket not in ctx.ledger.pending():
        raise RuntimeError("行令本次领取记录未核实，未点击")
    ctx.claim_attempted=True
    ctx._pass_claim=(view.signature(),action,(button.x,button.y),ctx.delivered,ticket,ctx.focus_epoch)
    try:
        ctx.click(button.x,button.y)
        feedback.detail(ctx,"pass_sent")
    finally:
        ctx._pass_claim=None
    return ticket


def same_claim(ctx,frame,point):
    """只核对原行令免费领取。仍要同窗口、同页签、同经验、同红点、同凭据，且左键从未发出。"""
    mark=vars(ctx).get("_pass_claim")
    if (not mark or ctx.phase!=mark[1] or point!=mark[2] or ctx.delivered!=mark[3]
            or ctx.focus_epoch!=mark[5] or ctx.frame_epoch!=mark[5] or ctx.focus_pending.is_set()
            or mark[4] not in ctx.ledger.pending()):
        return False
    receipts.check_day(ctx,mark[4])
    # 观察用小区域，临按另看同一张完整原图，防止遗漏裁剪区外的新提示。
    page=vision.recognized(frame)
    if not _uncovered(page,frame) or page.obtained() or page.has("已获得","点击空白区域"):
        return False
    current=_inspect(page,frame,ctx)
    button=_target(current,ctx.phase) if current and current.signature()==mark[0] else None
    return bool(button and (button.x,button.y)==point)


def restore_claim(ctx,point):
    """只在左键未发时重建原帧，两帧都须证明同一份待核记录。不得另开领取。"""
    if not vision.steady_value(ctx,lambda f:same_claim(ctx,f,point) or None):
        raise RuntimeError("行令一键收取多次未核实，保留本次记录，未重复点击")


def summarize(view):
    """仅展示红点和周经验，红点不等于本次已领取。"""
    names=[name for name,lit in (("纪事",view.experience),("行录",view.items)) if lit]
    return f"侦探行令 · {view.tab}，本周经验 {view.points}/12000，"+("、".join(names)+"有红点" if names else "两页均无红点")


def collect_all(ctx,current):
    """先领纪事经验，再检查升级带来的行录红点。两个入口各至多一次。返回结果文字和最终页面。"""
    results=[]
    for tab,switch,claim in (("纪事","pass_chronicle","pass_experience"),("行录","pass_book","pass_items")):
        def wanted(view):
            """只看当前指定页签是否仍有可领项目，纪事满额后不再进入领取。"""
            return view.experience and view.points<WEEK_LIMIT if tab=="纪事" else view.items

        def prepare():
            """这里只导航，未建立领取凭据。菜单恢复后只回到原来的未完成项。"""
            opened=current if current.frame is ctx._frame else _open(ctx)
            if not wanted(opened):
                return opened
            if opened.tab!=tab:
                opened=send(ctx,opened,switch)
            if not wanted(opened) or _target(opened,claim):
                return opened
            feedback.detail(ctx,"pass_collect")
            return wait(ctx,claim,expect=tab)

        if not (current.experience if tab=="纪事" else current.items):
            continue
        current=menu_recovery.route(ctx,prepare)
        # 在行录就看到满额时省去往返，真的切过页则只用新画面的经验。
        if tab=="纪事" and current.points==WEEK_LIMIT:
            results.append("纪事本周经验已满 12000/12000，跳过经验领取")
            ctx.log(results[-1])
            continue
        if not wanted(current):
            continue
        before=current
        ticket=send(ctx,before,claim)
        ctx._pass_receipt=(before,ticket,ctx.focus_epoch)
        try:
            current=wait(ctx,previous=before,expect=tab)
        finally:
            ctx._pass_receipt=None
        receipts.finish(ctx,ticket)
        result=(f"纪事经验 {before.points} → {current.points}" if tab=="纪事" else "免费行录奖励已到账")
        ctx.log(result)
        results.append(result)
    # 两页都已核实且均无红点属于正常完成，不能被日常编排器列为跳过的未完成项目。
    result="，".join(results) if results else "已核对，纪事和行录均无红点"
    return result,current


def _open(ctx):
    """仅导航并读取行令首页，没有领取、购买或切换角色的动作。"""
    from devtools import city
    return wait(ctx,initial=city.enter(ctx,"passbook"))


def run(ctx,*,preview=False):
    """预览只导航和检查，正式任务按红点收取，回到城市或菜单方便衔接下一项。"""
    from devtools import city
    view=menu_recovery.route(ctx,lambda:_open(ctx))
    info=summarize(view)
    if preview:
        return info+"，未收取"
    ctx.log(info)
    result,final=collect_all(ctx,view)
    send(ctx,final,"pass_back")
    city.home(ctx)
    return result
