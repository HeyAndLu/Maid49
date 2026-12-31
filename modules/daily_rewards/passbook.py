"""侦探行令。分开核对页签、红点、固定入口和回执，禁止购买等级、解锁或选择物品。"""
from modules.daily_rewards.click_result import ClaimScope, cancel_point, checking, claim_click, missed, relocate, retry_claim
from modules.recovery import clicks, incidents, retrying
from dataclasses import dataclass
from functools import cached_property
import re
import time
import threading
import weakref
import cv2
import numpy as np
from modules.control.vision import position, vision
from modules.daily_rewards import locate
from modules.management.orchestration import feedback
from modules.recovery import menu_recovery
from modules.management.resources import receipts


# 1080p 实机上方三个圆心相距 90 像素，右上红点在圆心右移 35、上移 36。
TABS=(798,888,978)
# 国服纪事与行录共用的本周经验上限。满额后纪事仍会亮红点、保留任务和一键收取按钮。
WEEK_LIMIT=12000
ACTIONS=("pass_chronicle","pass_experience","pass_items","pass_book","pass_back")
SHOP_AREAS={0:(1316,247,1444,298),1:(1688,247,1835,298)}


_tab_cache=threading.local()


def _selection(frame):
    """在三枚页签的联合搜索区找唯一金圈。用左上页名确定是哪一枚，不能靠最近的旧圆心猜。"""
    if frame is None:
        return None
    cache=getattr(_tab_cache,"last",None)
    if cache and cache[0]() is frame and not frame.flags.writeable:
        return cache[1]
    result=_find_selection(frame)
    if not frame.flags.writeable:
        _tab_cache.last=(weakref.ref(frame),result)
    return result


def _find_selection(frame):
    l,t,r,b=position.expand((TABS[0]-37,27,TABS[-1]+38,102))
    blue,green,red=cv2.split(frame[t:b,l:r].astype(np.int16))
    ink=np.uint8((green>=146)&(red>=180)&(red-blue>=28))
    # 匹配模板只保留实际外弧。完整金圈靠近屏幕边缘时，不能要求再露出四像素背景。
    y,x=np.ogrid[-37:38,-37:38]
    arc=np.uint8((x*x+y*y>=30**2)&(x*x+y*y<=37**2))
    # 保留原来的四象限弧线门槛，在候选框中整体移动同一枚圆环。双亮和大块金底无法确定选中。
    scores=cv2.matchTemplate(ink,arc,cv2.TM_CCORR)
    candidates=[]
    for _ in range(6):
        _,score,_,(u,v)=cv2.minMaxLoc(scores)
        if score<314.5:
            break
        scores[max(0,v-37):v+38,max(0,u-37):u+38]=0
        patch=ink[v:v+75,u:u+75]
        gold=patch*arc
        if all(q.sum()>48 for q in (gold[:37,:37],gold[:37,37:],gold[37:,:37],gold[37:,37:])):
            candidates.append((l+u+37,t+v+37))
    if len(candidates)!=1:
        return None
    cx,cy=candidates[0]
    title=vision.local_label(frame,("行录","纪事"),(99,57,173,105),heading=True)
    if title:
        index=0 if title.text=="行录" else 1
    else:
        # 完整页名检测缺字时，用每个可能的组偏移回读对应页名，不凭最近的旧圆心选页。
        valid=[]
        for i,name in enumerate(("行录","纪事")):
            areas=[position.shift(box,cx-TABS[i],cy-64) for box in ((104,61,167,99),(99,57,173,103))]
            if None in areas:
                continue
            # 先由金圈给出整组位移。两个小框都须读出本页原文，不能用另一页的名字补成本页。
            readings=vision.words_at(frame,*areas)
            if not any(s==name for s,_ in readings):
                continue
            checked=[vision.ocr_review.reconsider(frame,box,first,names=("行录","纪事"),minimum=locate.PAGE_MIN)
                     if first[0]==name and first[1]<=vision.PAGE_SCORE else first
                     for box,first in zip(areas,readings)]
            if len(checked)==2 and all(s==name and vision.literal_score(s,q) for s,q in checked):
                valid.append(i)
        if len(valid)!=1:
            return None
        index=valid[0]
    if not position.near(cx,cy,TABS[index],64):
        return None
    return index,cx-TABS[index],cy-64


def active(frame):
    """返回同帧页名和金圈共同确认的页签。"""
    state=_selection(frame)
    return state[0] if state else None


def _shift(frame):
    state=_selection(frame)
    return state[1:] if state else (0,0)


def _notification(frame,x,y,*,chapter=None):
    """页签红点随金圈定位。纪事子类的红点改由同帧实测栏目及行距排歧。"""
    dx,dy=_shift(frame) if chapter is None else (0,chapter.y-(y+31))
    l,t,r,b=position.expand((x-13,y-13,x+14,y+14))
    blue,green,red=cv2.split(frame[t:b,l:r].astype(np.int16))
    mask=np.uint8((red>=173)&(red-green>=80)&(red-blue>=105))
    hits=0
    for u,v,w,h,n in cv2.connectedComponentsWithStats(mask)[2][1:]:
        if not (90<=n<=260 and 10<=w<=21 and 10<=h<=21 and abs(w-h)<=4 and .57*w*h<=n<=.94*w*h):
            continue
        a,c=int(u+w//2),int(v+h//2)
        if not position.near(l+a,t+c,x,y) or mask[c-4:c+5,a-4:a+5].sum()<63:
            continue
        if y==28:
            # 三个圆形页签间隔 90。红点只算本页签右上方，不能挪用另一页签的红点。
            if not (x+dx-45<l+a<x+dx+45 and y+dy-45<t+c<64+dy):
                continue
        elif chapter is None or not (y+dy-48<t+c<y+dy+48):
            # 三个纪事分类相隔约 96。只用于同页可收取的旁证，不决定领取行。
            continue
        if u==0 or v==0 or u+w==r-l or v+h==b-t:
            return None
        hits+=1
    # 最大直径 21。金圈完整但右上角已越过客户区时，缺红点不能证明该页没有奖励。
    if not hits and y==28 and y+dy<=21//2:
        return None
    return None if hits>1 else bool(hits)


def dot(frame,index):
    """读取顶部页签通知，横向偏移 35 像素，纵向圆心在第 28 行。"""
    return _notification(frame,TABS[index]+35,28)


# 1920×1080 纪事原图已扣除窗口边框。按任务行和左侧栏目分别定位，任务描述不会提供按钮坐标。
CHAPTERS=(("当日纪事",451),("本周纪事",548),("本期纪事",643))
COST_TITLES=("消耗任意精力","累计消耗200点空闲行程","累计消耗720点精力")
UPPER_RIBBON=(60,485,195,551)
LOWER_RIBBON=(55,743,188,826)
UPPER_NAMES=("真相的行迹","镇相的行迹","慎相的行迹")
# 只识别行令标题、经验和常驻按钮、任务列表、弹层及底栏。保留弹窗正文和确认按钮，不采集左下标识。
PASS_AREAS=locate.areas(((53,15,285,129),(875,207,1884,317),(40,355,326,854),(377,313,1838,879),
            (601,131,1300,309),(545,885,1878,1042)))


def panel(frame):
    """先按同帧金圈平移页头、周经验、栏目、任务/确认区和底栏。未定位或上下文不齐时回到完整扩区。"""
    state=_selection(frame)
    if state is None:
        return vision.sections(frame,PASS_AREAS)
    index,dx,dy=state
    boxes=((49,11,292,128),(858,190,1880,317),(35,343,330,857),
           (344,309,1855,873) if index else (515,310,1415,841),
           (531,888,1888,1043))
    crops=tuple((max(0,l+dx),max(0,t+dy),min(1920,r+dx),min(1080,b+dy))
                for l,t,r,b in boxes)
    page=vision.sections(frame,crops).check_update()
    if page.blocking_notice() or page.has("是否","确认","取消","放弃","点击空白","已获得"):
        return page
    if (sum(_shop_label(t,index) for t in page.labels)==1
            and page.only(("侦探行令",),(99,25,219,65)) and progress(page) is not None
            and (chapters(page) if index else _ribbons(page))):
        return page
    return vision.sections(frame,PASS_AREAS)


def _grey_paper(band):
    """实测已领取纸面约 108。限制三个通道的亮度和色偏，排除金色、彩色面板和暗底。"""
    return (band.min(axis=2)>=85)&(band.max(axis=2)<=135)&(np.ptp(band,axis=2)<=15)


# 卡片和顶部金圈可各自移动。横向取全部合法偏移下始终处于中间纸面的交集；
# 纵向覆盖首卡上移、末卡下移的两个端点。这里检测纸面，不据此签发任何点击。
_PAPER=(817,368,1430,817)


def _paper_band(frame):
    left,top,right,bottom=_PAPER
    radius=position.RADIUS
    return top-radius,frame[top-radius:bottom+radius,left+radius:right-radius:8]


def _claimed_rows(frame,page,band,origin):
    """灰卡按本帧纸面分行。单行实测“已领取”、绿勾和两个文字框必须属于同一张卡。"""
    grey=_grey_paper(band)
    edges=np.flatnonzero(np.diff(np.r_[False,grey.mean(axis=1)>=.90,False]))
    cards=[(origin+int(top),origin+int(bottom)) for top,bottom in zip(edges[::2],edges[1::2])
           if 70<=bottom-top<=110]
    if not cards:
        return ()
    def labels(source,top,bottom):
        return [t for t in source.labels if t.text=="已领取" and t.bounds and top<t.y<bottom
                and position.inside(t.x,t.y,(1644,397,1739,807))]
    missing=[(top,bottom) for top,bottom in cards if not labels(page,top,bottom)]
    extra=None
    if missing:
        l,_,r,_=vision.text_area((1644,397,1739,807))
        extra=vision.sections(frame,tuple((l,top,r,bottom) for top,bottom in missing))
    candidates=[]
    boxes=[]
    for top,bottom in cards:
        texts=labels(page,top,bottom) or (labels(extra,top,bottom) if extra else [])
        if len(texts)!=1:
            continue
        mark=texts[0]
        # 文字与勾在卡片中部，标题行和相邻卡不能代替该行的勾选。只在实测字心旁取样。
        x,y=mark.x,mark.y
        if not top<=y-21<y+21<=bottom:
            continue
        b,g,r=cv2.split(frame[y-34:y+30,x-201:x-138].astype(np.int16))
        if not 160<=np.count_nonzero((g-r>6)&(g-b>32)&(g>=75))<=600:
            continue
        # 宽字或检测框轻偏时，两次取景都要包住整行“已领取”，不能只读到尾字。
        l,t,r,b=mark.bounds
        if not (0<l<r<frame.shape[1] and top<=t<b<=bottom):
            continue
        inner=(min(x-42,l),min(y-18,t),min(frame.shape[1],max(x+43,r)),max(y+18,b))
        outer=(max(0,min(x-47,l-4)),max(top,min(y-21,t-3)),
               min(frame.shape[1],max(x+48,r+4)),min(bottom,max(y+21,b+3)))
        candidates.append((top+26,mark))
        boxes.extend((inner,outer))
    if not candidates:
        return ()
    marks=vision.words_at(frame,*boxes)
    return tuple(item for item,left,right in zip(candidates,marks[::2],marks[1::2])
                 if all(text=="已领取" and score>=.65 for text,score in (left,right)))


def _paper_layout(frame,page):
    """按当前纸面边缘找每张标题行。保留原卡高、底部裁短和灰卡的勾选复核。"""
    origin,band=_paper_band(frame)
    # 实测亮卡纸面约 217，阴影下第 6 百分位 164。纸面只定位标题，不推断按钮是否可用。
    paper=(band.min(axis=2)>=198).mean(axis=1)>=.72
    edges=np.flatnonzero(np.diff(np.r_[False,paper,False]))
    bright=[int(top)+origin+26 for top,bottom in zip(edges[::2],edges[1::2]) if 46<=bottom-top<=110]
    claimed=_claimed_rows(frame,page,band,origin)
    return tuple(sorted(bright+[y for y,_ in claimed])),claimed


def _card_rows(frame,page):
    return _paper_layout(frame,page)[0]


def _title_row(label,rows):
    """按实测纸面上沿到本卡按钮中线确定标题栏。不能用下行进度、另一张卡或固定采样点补标题。"""
    if not label.bounds:
        return None
    _,top,_,bottom=label.bounds
    matches=[y for y in rows if y-26<=label.y<y+23 and top<=label.y<bottom]
    return matches[0] if len(matches)==1 else None


def _chapter_cost(label,rows):
    """只有完整已知标题且位于当前某张任务卡的左栏才属于静态说明。"""
    if _title_row(label,rows) is None:
        return False
    if label.text==COST_TITLES[0]:
        return position.inside(label.x,label.y,(464,365,612,830))
    return label.text in COST_TITLES[1:] and position.inside(label.x,label.y,(540,365,630,830))


def _cost_line(label):
    """宽范围仅决定是否需要等新帧，不能代替任务卡核验。购买、确认和选择文字仍完整保留。"""
    return (position.inside(label.x,label.y,(464,365,668,830)) and "消耗" in label.text
            and bool(re.fullmatch(r"(?:累|计|累计)?消耗[任意精力空闲行程点0-9]{0,11}",label.text)))


def _description(frame,label,y):
    """卡片行已实测。仅在该行检出覆盖残词的唯一完整标题后，按实际边界再读两次。"""
    if not label.bounds:
        return None
    left,_,right,_=vision.text_area((442,365,705,830))
    top=max(0,min(y-26,label.bounds[1])-8)
    bottom=min(frame.shape[0],max(y+23,label.bounds[3])+8)
    line=vision.sections(frame,((left,top,right,bottom),))
    titles=[t for t in line.labels if t.bounds and label.text in t.text and _chapter_cost(t,(y,))
            and t.bounds[0]<=label.x<t.bounds[2] and t.bounds[1]<=label.y<t.bounds[3]]
    if len(titles)!=1:
        return None
    title=titles[0]
    l,t,r,b=title.bounds
    if left<l<r<right and top<t<b<bottom:
        rows=vision.words_at(frame,(l-4,t-4,r+4,b+4),(l-8,t-8,r+8,b+8))
        if len(rows)==2 and all(s==title.text and vision.PAGE_SCORE<q<=1 for s,q in rows):
            return title
    return None


WEEK_TEXT=r"本周经验上限[:：]([0-9]{1,5})[/／]([0-9]{1,5})"
WEEK_AREA=(934,231,1680,303)


def _week_lines(page):
    return [t for t in page.labels if position.inside(t.x,t.y,WEEK_AREA) and t.text.startswith("本周经验上限")]


def progress(page):
    """确认一至五位经验值和完整分母，全角标点不改变数值。"""
    labels=_week_lines(page)
    if len(labels)!=1 or labels[0].confidence<.70:
        return None
    match=re.fullmatch(WEEK_TEXT,labels[0].text.replace("／","/"))
    if not match or match[2]!=str(WEEK_LIMIT) or int(match[1])>WEEK_LIMIT:
        return None
    return int(match[1])


def _weekly(page,frame,current):
    """完整行优先。原始数字和分母只要存在冲突就拒绝，不用短数字子串推断完整值。"""
    labels=_week_lines(page)
    if current not in (0,1) or len(labels)>1:
        return page
    # 行录与纪事的数值栏不在同一列。只从原联合区域扩一次，再用实测行边界复读。
    hits=[t for t in vision.measured_labels(frame,WEEK_AREA) if t.text.startswith("本周经验上限")]
    if len(hits)>1 or not hits and (not labels or not labels[0].bounds):
        return page
    mark=hits[0] if hits else labels[0]
    l,t,r,b=mark.bounds
    if labels and labels[0].bounds and not (l<labels[0].x<r and t<labels[0].y<b):
        return page
    boxes=tuple((l-d,t-d,r+d,b+d) for d in (2,4,8,12) if d<=min(l,t,1920-r,1080-b))
    if len(boxes)<2:
        return page
    # 仅补读这条已定位的周经验。用全格式而非期望分母选值，下面还要拒绝不同的完整读数。
    raw=vision.words_at(frame,*boxes)
    rows=[(word,q) for word,q in raw if q>=.70 and re.fullmatch(WEEK_TEXT,word)]
    if len(rows)<2:
        for box,first in zip(boxes,raw):
            match=re.fullmatch(WEEK_TEXT,first[0])
            if not match or first[1]>=.70:
                continue
            word,q=vision.ocr_review.reconsider(frame,box,first,pattern=WEEK_TEXT,minimum=.70)
            if .70<=q<=1:
                checked=re.fullmatch(WEEK_TEXT,word)
                if not checked or checked.groups()!=match.groups():
                    return page
                rows.append((word,q))
                if len(rows)==2:
                    break
    readings={re.fullmatch(WEEK_TEXT,word).groups() for word,_ in rows}
    if len(rows)<2 or len(readings)!=1:
        return page
    values=next(iter(readings))
    if any(match.groups()!=values for item in (*labels,*hits) if (match:=re.fullmatch(WEEK_TEXT,item.text))):
        return page
    if any(t<=m.y<b and l<=m.x<r and m not in labels and re.search(r"[/／]",m.text)
           and tuple(re.findall(r"[0-9]+",m.text))!=values for m in page.labels):
        return page
    checked=vision.Label(rows[0][0],mark.x,mark.y,min(q for _,q in rows),bounds=mark.bounds)
    return vision.Page(tuple(t for t in page.labels if t not in labels)+(checked,))


def chapters(page):
    """栏目使用实际次序，不按离旧中心最近的方式对齐。"""
    hits=[page.exact((name,),(126,y-28,269,y+28)) for name,y in CHAPTERS]
    return all(hits) and hits[0].y<hits[1].y<hits[2].y



def _shop_label(t,current):
    """只接受所在页签真实等级入口，实际交易词仍须由 safe 拦截。"""
    box=SHOP_AREAS.get(current)
    return bool(box and position.inside(t.x,t.y,box) and t.text in ("等级购买","级购买","购买"))


def _ribbons(page):
    """行录的上下两条装饰文字只作页面旁证。需要解锁状态时仍单独核实提示和锁形。"""
    upper=locate.caption(page,UPPER_NAMES[:1],UPPER_RIBBON)
    lower=locate.caption(page,("真理的通途",),LOWER_RIBBON)
    return bool(upper and lower and upper.y<lower.y)


def _correct(page,frame,current,centers=None):
    """只按同一页签的固定区域补读说明。原文本中的风险提示不能由模糊匹配替换。"""
    if frame is None or current not in (0,1):
        return page
    if not page.only(("侦探行令",),(99,25,219,65)):
        title=vision.local_label(frame,("侦探行令",),(99,25,219,65),heading=True)
        if not title:
            return page
        # 原分区的弱字与局部实测可能有不同字心。只合并同一物理标题，保留异处同名的歧义。
        old=[t for t in page.labels if title.same_detection(t)]
        if len(old)>1:
            return page
        page=vision.Page(tuple(t for t in page.labels if not old or t is not old[0])+(title,))
    # 局部补齐同一帧缺失的页名或栏目，不能靠整页低分的同字阻断实测复核。
    if current==0:
        extra=[(("行录",),(100,66,172,105)),(UPPER_NAMES,UPPER_RIBBON),(("真理的通途",),LOWER_RIBBON)]
    else:
        if centers is None:
            centers=_card_rows(frame,page)
        extra=[((name,),(126,y-28,269,y+28)) for name,y in CHAPTERS]
    for names,area in extra:
        found=locate.caption(page,names,area,frame=frame)
        if found and not any(t is found for t in page.labels):
            old=[t for t in page.labels if t.text in names and position.inside(t.x,t.y,area)]
            if not old:
                page=vision.Page((*page.labels,found))
            elif len(old)==1 and found.same_detection(old[0]):
                page=vision.Page(tuple(found if t is old[0] else t for t in page.labels))
    changed=[]
    for t in page.labels:
        if _shop_label(t,current) and (t.text!="等级购买" or t.confidence<.65):
            # 右上等级购买与底部一键收取不在同一列。残词须两次实读完整原文才可判成固定背景。
            checked=vision.local_label(frame,("等级购买",),SHOP_AREAS[current])
            if checked and t.bounds and checked.bounds:
                if locate.covers(checked,(t.x,t.y)):
                    x0,y0,x1,y1=checked.bounds
                    boxes=tuple((max(0,x0-d),max(0,y0-d),min(1920,x1+d),min(1080,y1+d)) for d in (4,8))
                    if all(s=="等级购买" and q>=.65 for s,q in vision.words_at(frame,*boxes)):
                        t=checked
        elif current==1 and _cost_line(t) and not _chapter_cost(t,centers):
            y=_title_row(t,centers)
            if y is not None:
                t=_description(frame,t,y) or t
        elif (current==0 and t.text in UPPER_NAMES[1:]
                and locate.caption(page,UPPER_NAMES,UPPER_RIBBON) is t
                and locked(page,frame) and locate.caption(page,("真理的通途",),LOWER_RIBBON)):
            # 只处理实拍的装饰飘带误字。该标题和锁是上下文凭据，绝不能据此点击物品或解锁。
            t=vision.Label("真相的行迹",t.x,t.y,t.confidence,bounds=t.bounds)
        changed.append(t)
    return vision.Page(tuple(changed))


def safe(page,centers=(),*,ctx=None,frame=None):
    """仅过滤已核准页面固定位置上的常驻入口及任务标题。真实消费、第二处购买与弹窗仍然拦截。"""
    title=page.only(("侦探行令",),(99,25,219,65))
    book=page.only(("行录",),(100,66,172,105))
    shop=page.only(("等级购买",),SHOP_AREAS[0])
    if title and book and shop and locate.caption(page,UPPER_NAMES[:1],UPPER_RIBBON):
        page=vision.Page(tuple(t for t in page.labels if t is not shop))
    elif title and chapters(page):
        # 另一个常驻等级按钮在纪事页右上角。消耗任意精力是左侧的任务描述，不能据此授权任何消费。
        shop=page.only(("等级购买",),SHOP_AREAS[1])
        page=vision.Page(tuple(t for t in page.labels if t is not shop and not _chapter_cost(t,centers)))
    try:
        page.safe()
    except vision.ResourcePrompt:
        if ctx is not None:
            incidents.signal(ctx,"blocked",frame=frame)
            feedback.detail(ctx,"pass_notice")
        raise
    if page.blocking_notice() or page.has("是否","确认","取消","选择奖励","放弃","消耗","进阶行令","选择一个","请选择","补领","花费","扣除"):
        if ctx is not None:
            incidents.signal(ctx,"blocked",frame=frame)
            feedback.detail(ctx,"pass_notice")
        raise RuntimeError("侦探行令中有额外的选择或确认，未操作")
    return page


def _miss(ctx,frame,code):
    """把原判定帧交公共层，业务日志只写固定诊断代号。"""
    if ctx is not None:
        box={"pass_points":WEEK_AREA,"pass_rows":(126,423,269,671),
             "pass_slide":(464,365,668,830),"pass_text":(464,365,668,830)}.get(code,(99,25,219,105))
        locate.missing(ctx,frame,box,pending=bool(vars(ctx).get("_pass_receipt")))
        feedback.detail(ctx,code)
    return None


def _inspect(page,frame,ctx=None):
    """同时核实行令的标题、金圈和固定栏目。局部缺字仅请求新帧，明确提示不授权重试。"""
    current=active(frame)
    centers=_card_rows(frame,page) if current==1 else ()
    page=_correct(page.check_update(),frame,current,centers)
    title=page.only(("侦探行令",),(99,25,219,65))
    shops=[t for t in page.labels if _shop_label(t,current) or t.text=="等级购买"
           and any(_shop_label(t,index) for index in (0,1))]
    # 动画中先看见任务描述的一部分时，保留其他文字的全部风险检查。这样的画面永不返回可操作结果。
    incomplete=[t for t in page.labels if _cost_line(t) and not _chapter_cost(t,centers)]
    book=current==0 and page.only(("行录",),(100,66,172,105)) and _ribbons(page)
    columns=current==1 and chapters(page)
    anchored=title and ((current==0 and book) or (current==1 and columns))
    if len(shops)==1:
        anchored=(anchored and shops[0].text=="等级购买" and shops[0].confidence>=.65
                  and _shop_label(shops[0],current))
    if not anchored or incomplete:
        # 仅在这张必定丢弃的帧上检查其余风险。不能把剔除过动画行的页面交给收取、切页或退出。
        rest=vision.Page(tuple(t for t in page.labels if not (len(shops)==1 and t is shops[0])
                               and not _cost_line(t)))
        safe(rest,ctx=ctx,frame=frame)
        if any(_title_row(t,centers) is None for t in incomplete):
            return _miss(ctx,frame,"pass_slide")
        if incomplete:
            return _miss(ctx,frame,"pass_text")
        return _miss(ctx,frame,"pass_rows" if current==1 and not columns else "pass_head")
    safe(page,centers,ctx=ctx,frame=frame)
    points=progress(page)
    if points is None:
        page=_weekly(page,frame,current)
        points=progress(page)
        if points is None:
            return _miss(ctx,frame,"pass_points")
    # anchored 已核本帧的金圈、页名和对应栏目。
    tab="行录" if current==0 else "纪事"
    items,experience=dot(frame,0),dot(frame,1)
    if items is None or experience is None:
        return _miss(ctx,frame,"pass_head")
    return View(page,frame,tab,points,items,experience,centers,
                getattr(ctx,"game",None),getattr(ctx,"frame_epoch",None))


def _uncovered(page,frame,centers=None):
    """通用矩形检测也可能命中纪事长卡。仅允许同帧已核实的四行亮卡或已领灰卡连续铺满。"""
    if vision.clear_frame(frame):
        return True
    if (active(frame)!=1 or not chapters(page) or not page.only(("侦探行令",),(99,25,219,65))
            or page.blocking_notice() or page.has("确定","确认","取消","选择奖励","是否","已获得","点击空白")):
        return False
    # 每行分别判断，不能把弹窗的暗边和亮底拼成一条。灰卡须先通过同一帧的对勾与双框“已领取”。
    if centers is None:
        centers=_card_rows(frame,page)
    if len(centers)!=4:
        return False
    # 四卡须共享一个能覆盖原完整 613 像素纸面的横移量，不能仅凭中间窄条放过遮挡。
    left,_,right,_=_PAPER
    radius=position.RADIUS
    windows=np.arange(2*radius+1)[:,None]+np.arange(0,right-left,4)
    possible=np.ones(2*radius+1,dtype=bool)
    for y in centers:
        paper=frame[y-13:y+22:3,left-radius:right+radius].astype(np.int16)
        spread=np.ptp(paper.mean(axis=(0,2))[windows],axis=1)
        light=(paper.min(axis=2)>165).mean(axis=0)[windows].mean(axis=1)
        grey=_grey_paper(paper).mean(axis=0)[windows].mean(axis=1)
        possible&=(spread<=28)&((light>=.97)|(grey>=.97))
        if not possible.any():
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
    centers=_card_rows(frame,page) if current==1 else ()
    page=_correct(page.check_update(),frame,current,centers)
    title=page.only(("侦探行令",),(99,25,219,65))
    if not title or not _uncovered(page,frame,centers):
        return None
    if current==1:
        if not chapters(page):
            return None
    elif not (page.only(("行录",),(100,66,172,105)) and _ribbons(page)):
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
    """只接受右侧完整解锁提示和唯一实测锁形。移动整枚锁，锁梁、芯、空腔不能分别挪动。"""
    hints=[t for t in page.labels if position.inside(t.x,t.y,(1600,960,1830,1018))
           and t.confidence>=.69 and t.text.rstrip("」]")=="解锁「真理的信标"]
    if not hints:
        # 紧凑取景跟着金圈，右下入口却可能独立移动。只补原栏完整文案，不能靠锁形猜是否免费。
        hints=[t for t in vision.measured_labels(frame,(1600,960,1830,1018))
               if t.confidence>=.69 and t.text.rstrip("」]")=="解锁「真理的信标"]
    if len(hints)!=1:
        return False
    l,t,r,b=position.expand((112,640,140,662))
    ink=np.uint8(frame[t:b,l:r].min(axis=2)>163)
    integral=cv2.integral(ink)
    h,w=ink.shape[0]-22+1,ink.shape[1]-28+1
    def count(x,y,right,bottom):
        return (integral[bottom:bottom+h,right:right+w]-integral[y:y+h,right:right+w]
                -integral[bottom:bottom+h,x:x+w]+integral[y:y+h,x:x+w])
    fits=((count(9,0,19,6)>=12)&(count(6,8,22,10)>=23)&(count(6,20,22,21)>=12)
          &(count(5,11,7,19)>=10)&(count(21,11,23,19)>=10)&(count(12,12,16,18)>=8)
          &(count(8,11,11,18)+count(17,11,20,18)<=4))
    # 同一图形多个重合窗口合并，远处的另一枚锁不能充当当前栏的锁。
    ys,xs=np.nonzero(fits)
    # “真相的行迹”的笔画也可能命中锁梁。锁必须在上下两条实测飘带之间，不能落在标题字内。
    upper=locate.caption(page,UPPER_NAMES,UPPER_RIBBON)
    lower=locate.caption(page,("真理的通途",),LOWER_RIBBON)
    if upper and lower and upper.bounds and lower.bounds:
        between=(ys+t>=upper.bounds[3])&(ys+t+22<=lower.bounds[1])
        xs,ys=xs[between],ys[between]
    return bool(len(xs) and np.ptp(xs)<14 and np.ptp(ys)<11)


def collect(page,frame,*,items=False):
    """只认实机左侧黑底的一键收取。整页短横缺失只可由双框补正，拒绝解锁按钮和灰色禁用状态。"""
    return _collect_button(page,frame,items,dot(frame,0 if items else 1),None if items else progress(page))


def _collect_button(page,frame,items,notified,points):
    """只消费本帧的红点与周经验。锁形、免费字样和黑色按钮仍在同一画面独立核实。"""
    if not notified or not items and (points is None or points>=WEEK_LIMIT):
        return None
    box=(1352,959,1478,1019)
    # 黑底首字“一”在同一帧的整页和局部 OCR 中会读成短横或消失。残词只能定位，不能授权收取。
    variants=("一键收取","-键收取","键收取","—键收取")
    hits=[t for t in page.labels if t.bounds and t.text in variants and position.inside(t.x,t.y,box)]
    if not hits:
        hits=[t for t in vision.measured_labels(frame,box) if t.text in variants]
    if not hits:
        return None
    button=max(hits,key=lambda t:(t.text=="一键收取",t.confidence))
    x,y=button.x,button.y
    # 两个取景区若同时读到短横及原文，须互相覆盖实测文字中心。相邻解锁、第二个按钮都不准借用。
    labels=[t for t in page.labels if abs(t.x-x)<=63 and abs(t.y-y)<=30]
    if any(t.text not in variants or not locate.covers(t,(x,y))
           or not locate.covers(button,(t.x,t.y)) for t in (*hits,*labels)):
        return None
    if items:
        if not locked(page,frame):
            return None
    else:
        # 当日清单可能全部已领，周和本期仍可一键收取。实图两枚通知点面积为 143 至 144。
        # 必须同时看到纪事总红点、可领行或子栏目红点，以及下方经过双裁切确认的黑色总按钮。
        area=(1641,397,1755,807)
        listed=any(t.bounds and t.text=="领取" and t.confidence>=.65
                   and position.inside(t.x,t.y,area) for t in page.labels)
        pending=not listed and any(mark and _notification(frame,407,dot_y,chapter=mark)
                    for (name,y),dot_y in zip(CHAPTERS,(420,516,612))
                    for mark in (page.exact((name,),(126,y-28,269,y+28)),))

        if not listed and not pending and not any(t.text=="领取" and t.confidence>=.65
                                                   for t in vision.measured_labels(frame,area)):
            return None
    center=1414 if items else 1406
    edges=[locate.around(frame,x,y,(l-center,-12,r-center,12)) for l,r in ((1324,1356),(1473,1505))]
    # 悬停时两边由黑底变为带流光的深灰，实测中位数 43～57，九成像素不超过 63。
    # 同时核实两侧的暗色覆盖和亮度，不允许借用旁边的浅金解锁钮。
    if any(tile is None or np.median(tile)>68 or (tile.max(axis=2)<=93).mean()<.88 for tile in edges):
        return None
    l,top,r,b=button.bounds
    crops=((x-53,y-18,x+53,y+18),(x-58,y-21,x+58,y+21),(l-8,top-8,r+8,b+8),(l-11,top-11,r+11,b+11))
    boxes=tuple(dict.fromkeys(a for a in crops if 0<=a[0]<a[2]<=1920 and 0<=a[1]<a[3]<=1080))
    rows=vision.words_at(frame,*boxes) if len(boxes)>=2 else ()
    if any(t not in variants and q>=.65 for t,q in rows):
        return None
    scores=[q for t,q in rows if t=="一键收取" and q>=.68]
    return vision.Label("一键收取",x,y,min(scores),bounds=button.bounds) if len(scores)>=2 else None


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
        point=tab_point(action,frame)
        return vision.Label("纪事",*point) if point else None
    if action=="pass_book" and current=="纪事":
        point=tab_point(action,frame)
        return vision.Label("行录",*point) if point else None
    if (action=="pass_experience" and current=="纪事" or action=="pass_items" and current=="行录"):
        if frame.flags.writeable:
            return collect(page,frame,items=current=="行录")
        return view.claim_button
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
    game:object=None
    epoch:int|None=None

    @cached_property
    def claim_button(self):
        """等待器、准备和发送共用这一帧的唯一按钮。临按取新帧并创建新视图。"""
        items=self.tab=="行录"
        return _collect_button(self.page,self.frame,items,self.items if items else self.experience,self.points)

    def signature(self):
        """稳定性只比较页签、周经验与两枚红点。卡片坐标仅在本帧识别行与遮挡时使用。"""
        return self.tab,self.points,self.items,self.experience


def receipt_page(ctx,frame,page):
    """只处理本次行令原票的完整发奖层。被动状态必须有当前卡片证据，收费和其他选择原样保留。"""
    from modules.daily_rewards import chores
    gift=chores.gift_title(frame,page,ctx=ctx)
    mark=vars(ctx).get("_pass_receipt")
    if not mark or not chores._complete_gift(gift):
        return gift
    previous,ticket,_=mark
    scope=vars(ctx).get("_pass_scope")
    if (ticket.name!="passbook" or not chores._gift_source(ctx,scope)
            or scope.ticket is not ticket or not scope.same_run(ctx) or previous.signature()!=scope.pass_signature
            or ctx.focus_pending.is_set() or gift.check_update().blocking_notice()
            or not gift.exact(("已获得",),(910,201,1010,271))
            or not gift.exact(("点击空白区域关闭",),(700,930,1220,1040))):
        return gift
    current=1 if previous.tab=="纪事" else 0
    if (current and scope.issued.phase!="pass_experience"
            or not current and scope.issued.phase!="pass_items"):
        return gift
    centers=claimed=()
    if (current and gift.has("领取","消耗") and (gift.exact(("纪事",),(100,66,172,105)) or chapters(gift))):
        centers,claimed=_paper_layout(frame,gift)

    def card_name(source,rows,button):
        """列表移位后以当前纸面对应的唯一标题认行，不用前帧行中心卡住本帧。"""
        if not position.inside(button.x,button.y,(1641,397,1755,807)):
            return None
        matched=[y for y in rows if abs(button.y-y-23)<45]
        if len(matched)!=1:
            return None
        names=[m.text for m in source.labels if m.bounds and vision.PAGE_SCORE<m.confidence<=1 and len(m.text)>=3
               and position.inside(m.x,m.y,(464,365,742,830)) and _title_row(m,rows)==matched[0]]
        return names[0] if len(names)==1 else None

    def readable(t):
        # 只有原列的完整静态说明使用普通文字分数，领取、已领取和等级购买仍核操作原文。
        return t.bounds and (vision.PAGE_SCORE<t.confidence<=1 if t.text in COST_TITLES else t.confidence>=.65)

    def background(t):
        """中央按钮从不参与过滤。领取行只认原纪事右栏已经出现过的单行文字。"""
        if not readable(t):
            return False
        if t.text=="已领取":
            # 一键收取后卡片可以重排。只排除同帧实际灰卡、绿勾、实测原文和双框读数全齐的这一行。
            return sum(mark.same_detection(t) for _,mark in claimed)==1
        if t.text not in ("等级购买","领取",*COST_TITLES):
            return False
        old=[m for m in previous.page.labels if m.text==t.text and readable(m)]
        if t.text=="等级购买":
            if sum("购买" in m.text for m in gift.labels)!=1 or not _shop_label(t,current):
                return False
            if old:
                return len(old)==1 and _shop_label(old[0],current)
            # 领前 _inspect 允许未读到常驻入口。领后透出时只凭同帧完整原页和实测原文复核，
            # 不得用旧框、另一页签或有冲突的原读数解释新出现的购买控件。
            if previous.page.has("购买") or active(frame) not in (None,current):
                return False
            anchored=(_book_visible(gift) if current==0 else
                      gift.exact(("侦探行令",),(99,25,219,65)) and
                      gift.exact(("纪事",),(100,66,172,105)) and chapters(gift))
            return bool(anchored and vision.confirm_word(frame,t))
        if current!=1 or not centers:
            return False
        if t.text=="领取":
            name=card_name(gift,centers,t)
            return bool(name and sum(card_name(previous.page,previous.centers,m)==name for m in old)==1
                        and sum(card_name(gift,centers,m)==name for m in gift.labels if m.text==t.text)==1)
        return len(old)==1 and _chapter_cost(old[0],previous.centers) and _chapter_cost(t,centers)
    return gift.without_controls(*(t for t in gift.labels if background(t)))


# 1080p 实机右侧黑按钮范围为 x=980…1276，左侧金按钮到 942 为止。
# 落点在黑按钮内偏右，移入后不遮住中心的两个字。左侧按钮只用于辨认页面。
ITEM_OK=(1194,977)


def _book_visible(page):
    """只有行录本页两条飘带、页眉和页签都在场，才解释透出的静态入口。"""
    return bool(page.exact(("侦探行令",),(99,25,219,65)) and page.exact(("行录",),(100,66,172,105))
                and _ribbons(page))


def _notice_background(frame,page):
    """仅用于已发行录道具层。保留额外购买、其他锁、价格或选择，残字不提供输入许可。"""
    if not _book_visible(page):
        return page
    shops=[t for t in page.labels if "购买" in t.text]
    if (len(shops)==1 and shops[0].text=="等级购买" and shops[0].bounds and shops[0].confidence>=.65
            and _shop_label(shops[0],0) and vision.confirm_word(frame,shops[0])):
        page=page.without_controls(shops[0])
    return page


def notice_point(frame,page=None):
    """只定位本次免费展示的右侧黑按钮。金色解锁、广告、标题和确认均须同帧完整同文。"""
    if frame is None or not vision.clear_frame(frame):
        return None
    if page is None:
        page=vision.sections(frame,PASS_AREAS)
    # 右侧“确认”落在通用弹窗区内。仅先查交易等硬冲突，待布局与原文全部
    # 通过后才从本帧的遮挡检查副本中排除这一枚按钮。
    page.check_update()
    tab=active(frame)
    if tab not in (None,0):
        return None
    specs=(("获得道具",(874,207,1049,261)),("解锁「真相的通途」可额外获取",(800,578,1121,620)),
           ("解锁「真理的信标」",(670,951,910,1003)),("确认",(1090,955,1166,999)))
    marks=[locate.one(page,frame,(word,),box) for word,box in specs]
    if sum(t.text=="获得道具" for t in page.labels)>1:
        return None
    # 已发的免费行录展示可透出原页等级入口。四处原文和整套行录页眉同在时，
    # 仅排除本帧双框读清的这一项背景。第二枚购买、价格提示或其他选择仍拒绝。
    if page.has("购买"):
        page=_notice_background(frame,page)
        page.safe()
        if not all(m and m.bounds and m.confidence>=.70 for m in marks):
            return None
    if page.safe().has("取消","选择","是否","花费","消耗","扣除","放弃","关闭",
                       "确定","使用","前往","补领","继续","价格","售价","付费","￥","¥"):
        return None
    if (not all(m and m.bounds for m in marks) or any(m.confidence<.70 for m in marks[:3])
            or not marks[0].y<marks[1].y<min(m.y for m in marks[2:])):
        return None
    # 左金钮与底层右侧常驻解锁文字同名。仅有实测锁和完整栏位的右侧原文可排除。
    hints=[t for t in page.labels if t.text==specs[2][0] and t.bounds and t.confidence>=.70
           and position.inside(t.x,t.y,(1600,960,1830,1018))]
    if len(hints)==1 and _book_visible(page) and locked(page,frame):
        page=page.without_controls(hints[0])
    for t in page.labels:
        if ("确认" in t.text or "解锁" in t.text) and not any(m.same_detection(t) for m in marks[1:]):
            return None
    left,ok=marks[-2:]
    dx,dy=ok.x-1128,ok.y-977
    gold=locate.around(frame,left.x,left.y,(-128,-11,-107,10))
    black=locate.around(frame,ok.x,ok.y,(-116,-11,-56,10))
    rest=locate.around(frame,ok.x,ok.y,(54,-11,78,10))
    if (gold is None or black is None or rest is None or left.bounds[2]>=ok.bounds[0]
            or gold.mean()<145 or black.mean()>65 or rest.mean()>65):
        return None
    words=vision.words_at(frame,(ok.x-32,ok.y-19,ok.x+30,ok.y+19),(ok.x-38,ok.y-22,ok.x+38,ok.y+22))
    if not all(word=="确认" and q>=.65 for word,q in words):
        return None
    rest_page=page.without_controls(ok)
    if rest_page.blocking_notice() or rest_page.has("确认"):
        return None
    point=ITEM_OK[0]+dx,ITEM_OK[1]+dy
    if any(locate.covers(t,point) for t in rest_page.labels):
        return None
    return point


def item_notice(frame,page=None):
    return notice_point(frame,page) is not None


def notice_current(ctx):
    """输入许可仅属于本帧、同一焦点及未按下的右侧按钮。已发出的领取不能兼作关闭许可。"""
    mark=vars(ctx).get("_pass_notice")
    scope=vars(ctx).get("_pass_scope")
    return bool(mark and scope and scope.same_run(ctx) and scope.items_locked
                and ctx.phase=="pass_notice_close" and mark[0] is ctx._frame
                and mark[1]==ctx.frame_epoch==ctx.focus_epoch and mark[2]==ctx.delivered
                and mark[3] is vars(ctx).get("_pass_receipt") and mark[3][1] is scope.ticket
                and any(item is scope.ticket for item in ctx.ledger.pending())
                and not ctx.focus_pending.is_set() and not vars(ctx).get("_payment"))


def close_item_notice(ctx,previous,*,initial,deadline,initial_page=None):
    """核对相邻两帧，只关闭已显示的道具层。不申请领取、不核销凭据，返回后由原任务核对行录。"""
    original=ctx.phase
    sent=ctx.delivered
    epoch=ctx.focus_epoch
    receipt=vars(ctx).get("_pass_receipt")
    if (not receipt or receipt[0] is not previous or previous.tab!="行录" or not previous.items
            or original!="pass_items" or not ctx.claim_attempted or receipt[1].name!="passbook"
            or receipt[1] not in ctx.ledger.pending() or not vars(ctx).get("_pass_scope")
            or ctx._pass_scope.ticket is not receipt[1] or not ctx._pass_scope.items_locked):
        incidents.signal(ctx,"receipt",frame=initial,pending=True)
        raise RuntimeError("行录道具未对应本次免费收取，未关闭")
    ready=False
    scope=ctx._pass_scope
    def valid():
        return (vars(ctx).get("_pass_scope") is scope and vars(ctx).get("_pass_receipt") is receipt
                and receipt[1] is scope.ticket and scope.items_locked and scope.issued is not None
                and scope.issued.phase=="pass_items" and scope.issued.before+1==sent)

    def rebuild(frame):
        point=notice_point(frame)
        if not point:
            return None
        return "行录道具",point,(frame,ctx.frame_epoch,sent,receipt,point)

    outer=vars(ctx).get("_read_budget")
    ctx._read_budget=outer if outer is not None else [0]
    ctx.phase="pass_notice_close"
    try:
        for frame in retrying.pairs(ctx,initial=initial,deadline=deadline):
            if ctx.delivered!=sent:
                break
            if frame is None:
                ready=False
                continue
            ctx._pass_scope.require(ctx,frame)
            if ctx.focus_epoch!=epoch:
                epoch=ctx.focus_epoch
                ready=False
            point=notice_point(frame,initial_page if frame is initial else None)
            if point is None:
                clicks.failed(ctx,"receipt",frame=frame,pending=True)
                feedback.detail(ctx,"pass_receipt")
                ready=False
                continue
            if not ready:
                ready=True
                continue
            clicks.confirm(ctx,frame=frame)
            ctx.check()
            if time.monotonic()>=deadline:
                break
            ctx._pass_scope.require(ctx,frame)
            ctx._pass_notice=(frame,epoch,sent,receipt,point)
            try:
                claim_click(ctx,scope,point,rebuild,frame=frame,deadline=deadline,valid=valid)
            finally:
                ctx._pass_notice=None
            if ctx.delivered!=sent+1:
                clicks.failed(ctx,"receipt",pending=True)
                raise RuntimeError("行录确认发送状态不明，未继续操作")
            scope.notice_close=ctx._last_click
            ctx.log("行录 · 已点右侧确认，核对原提示、行录红点和周经验")
            return
    finally:
        ctx._read_budget=outer
        ctx.phase=original
    raise RuntimeError("行录道具提示未能连续核实，未重复收取")


def _retry_notice(ctx,scope,frame,page,receipt):
    """原行录的免费道具展示仍完整时，只补右侧黑色确认，不点金色解锁。"""
    prior=getattr(scope,"notice_close",None)
    if not prior or prior.retries:
        return
    point=notice_point(frame,page)
    if not point:
        scope.miss_sample=None
        return
    if not missed(ctx,scope,frame,prior):
        return
    def verify(image):
        # 看护已在该独立新图通过 _notice_at，核准右键范围、解锁文字和金色按钮。
        proof=ctx._watch.proof
        return bool(vars(ctx).get("_pass_receipt") is receipt and vars(ctx).get("_pass_scope") is scope
                    and proof and proof.phase=="pass_notice_close" and proof.notice is mark
                    and proof.target==point and ctx._watch.review_frame is image and proof.bound(ctx))
    original=ctx.phase
    ctx.phase="pass_notice_close"
    mark=(frame,ctx.frame_epoch,ctx.delivered,receipt,point)
    try:
        if retry_claim(ctx,scope,frame,point,verify=verify,mark=mark,prior=prior):
            scope.notice_close=ctx._last_click
    finally:
        ctx._pass_notice=None
        ctx.phase=original


def _retry_collect(ctx,scope,current,receipt):
    """同页签、经验和两枚红点均未变，再核原黑色按钮及纪事任务或未解锁的行录。"""
    action=scope.issued.phase
    if (ctx.phase!=action or scope.issued.retries or scope.claim_changed
            or current.signature()!=scope.pass_signature):
        return
    button=_target(current,action)
    if not button or not _uncovered(current.page,current.frame,current.centers):
        scope.miss_sample=None
        return
    if not missed(ctx,scope,current.frame):
        return
    point=button.x,button.y
    mark=(scope.pass_signature,action,point,ctx.delivered,scope.ticket,ctx.frame_epoch,scope)
    def verify(image):
        # same_claim 临按已用同一新图独立核过页签、周经验、红点、锁和按钮，不重复整页识别。
        checked=vars(ctx).get("_pass_review")
        return bool(checked and checked[1] is mark and checked[4] is image
                    and checked[2] is ctx._watch.pending_click() and checked[3] is ctx.game
                    and vars(ctx).get("_pass_receipt") is receipt and vars(ctx).get("_pass_scope") is scope)
    try:
        retry_claim(ctx,scope,current.frame,point,verify=verify,mark=mark)
    finally:
        ctx._pass_claim=None
        vars(ctx).pop("_pass_review",None)


def wait(ctx,action=None,*,initial=None,previous=None,expect=None,preview=False):
    """正式入口和单步入口共用同一张票，离开回执等待后撤销其临时绑定。"""
    try:
        result=_wait(ctx,action,initial=initial,previous=previous,expect=expect,preview=preview)
        if previous is not None:
            ctx._pass_scope.require(ctx,result.frame)
        return result
    finally:
        if previous is not None:
            ctx._pass_scope=None


def _wait(ctx,action=None,*,initial=None,previous=None,expect=None,preview=False):
    """四帧一组，轮间按立即、1、2、3、4 秒的间隔补读，原票的纠错和回执共用 30 秒。"""
    from modules.combat import duel
    end=min(ctx.end,time.monotonic()+30)
    last=None
    epoch=ctx.focus_epoch
    dismissed=False
    f=None
    if initial is None and previous is None and action is None:
        from modules.daily_rewards import city
        index={"纪事":1,"行录":0}.get(expect)
        control={1:"pass_chronicle",0:"pass_book"}.get(index,"pass_menu")
        # 行令先播放翻页动画。金圈和页名出现后整页只读一次，领取回执不走切页分支。
        def arrived(frame):
            tab=active(frame)
            if tab is None or index is not None and tab!=index:
                return False
            # 页签已经亮起，前几张奖励卡先到，周经验仍为空。只看对应页签的字带，不重复识字。
            x=1048 if tab==0 else 1420
            return city.lettering(frame,(x,243,x+220,286),82)
        image=city.arrival_frame(ctx,control,arrived,5.2 if index is None else 1.65,"侦探行令")
        if image is not None:
            initial=panel(image),image
    for i in range(4*(retrying.MAX_RETRIES+1)):
        if i and not i%4:
            # 组内短采样，上一组未能连续确认才申请延迟。
            if not retrying.wait_retry(ctx,i//4,deadline=end,frame=f):
                break
            feedback.detail(ctx,f"pass_retry_{i//4}")
            ctx.log(f"行令重读 · 第 {i//4}/{retrying.MAX_RETRIES} 次")
            last=None
        ctx.check()
        if time.monotonic()>=end:
            break
        if i==0 and initial is not None:
            p,f=initial
        else:
            if i%4:
                ctx.wait(.055)
            if time.monotonic()>=end:
                break
            f=retrying.observe(ctx) if previous is not None or i else duel.sample(ctx)
            if f is None:
                # 奖励弹出或滑动页签时可能短暂黑屏。仅清除连续读数，保留本次回执与已操作标记。
                incidents.signal(ctx,"read",pending=previous is not None)
                if previous is not None:
                    ctx._pass_scope.miss_sample=None
                last=None
                continue
            if previous is None and i%4!=3:
                tab_index=active(f)
                if tab_index is None or expect and tab_index!={"行录":0,"纪事":1}.get(expect):
                    incidents.signal(ctx,"daily",frame=f)
                    feedback.detail(ctx,"pass_head")
                    last=None
                    continue
            # 只扫本页标题、清单、底栏和完整的中央提示区。实际按下仍由输入看护核实独立新画面。
            p=panel(f) if previous is None else vision.sections(f,PASS_AREAS)
        ctx.check()
        if epoch!=ctx.focus_epoch or ctx.frame_epoch!=ctx.focus_epoch or f is not ctx._frame:
            incidents.signal(ctx,"motion",frame=f)
            if previous is not None:
                ctx._pass_scope.miss_sample=None
            epoch=ctx.focus_epoch
            last=None
            continue
        if time.monotonic()>=end:
            break
        if previous is not None:
            receipt=vars(ctx).get("_pass_receipt")
            scope=vars(ctx).get("_pass_scope")
            if (not receipt or not scope or receipt[0] is not previous or receipt[1] is not scope.ticket
                    or previous.signature()!=scope.pass_signature):
                clicks.failed(ctx,"receipt",frame=f,pending=True)
                raise RuntimeError("行令原回执凭据已变化，未关闭或结清")
            scope.require(ctx,f)
            # 只有刚发出的免费行录领取可自动处理这个版式。普通确认、纪事、预览和旧提示均不走此分支。
            item_layer=(previous.tab=="行录" and scope.items_locked and scope.issued is not None
                        and scope.issued.phase=="pass_items" and active(f) in (None,0))
            if item_layer and p.has("获得道具","真相的通途","可额外获取"):
                scope.claim_changed=True
                if not dismissed:
                    close_item_notice(ctx,previous,initial=f,deadline=end,initial_page=p)
                    dismissed=True
                else:
                    incidents.signal(ctx,"read",frame=f,pending=True)
                    _retry_notice(ctx,scope,f,p,receipt)
                last=None
                continue
            # 淡入淡出时可能只读到右下的“确认”。只允许在原时限内等下一帧，不拿孤立按钮签发点击。
            if item_layer and any(t.text=="确认" and position.inside(t.x,t.y,(1090,954,1166,1000)) for t in p.labels):
                scope.miss_sample=None
                # 单独一枚残字只触发只读等待，绝不排除该控件去取得其他动作的许可。
                if (sum(t.text=="确认" for t in p.labels)==1
                        and not _notice_background(f,p).safe().has("是否","取消","消耗","选择","扣除","花费","确定","购买",
                                            "支付","关闭","提示","同意","登录","验证","错误","重试","继续")):
                    clicks.failed(ctx,"receipt",frame=f,pending=True)
                    feedback.detail(ctx,"pass_receipt")
                    last=None
                    continue
            # 发出本次领取后再补读，不能把覆盖在原页的半张发奖提示当成已退出。
            from modules.daily_rewards import chores
            gift=chores._View(f,receipt_page(ctx,f,p),deadline=end)
            if gift.page.has("已获得","点击空白区域关闭"):
                scope.claim_changed=True
                if (not chores._complete_gift(gift.page) and chores._gift_source(ctx,scope)
                        and gift.page.has("购买")):
                    # 仅在本次回执淡入淡出时等新帧。原页唯一实测等级键仍在，不能用残缺层授权关闭。
                    rest=_notice_background(f,gift.page) if item_layer else gift.page
                    if previous.tab=="纪事" and chapters(rest) and rest.exact(("侦探行令",),(99,25,219,65)):
                        shop=rest.exact(("等级购买",),SHOP_AREAS[1])
                        if shop and shop.bounds and vision.confirm_word(f,shop):
                            rest=rest.without_controls(shop)
                    if not rest.safe().blocking_notice():
                        clicks.failed(ctx,"read",frame=f,pending=True)
                        last=None
                        continue
                # 未出现回执时仍由 read 处理行令固定的等级购买，避免普通页触发通用购买警告。
                state=chores._receipt(ctx,gift,previous,dismissed,scope=scope)
                if state is not None:
                    dismissed=state
                    last=None
                    continue
        elif p.obtained():
            incidents.signal(ctx,"daily",frame=f)
            raise RuntimeError("已有发奖提示，未进入侦探行令")
        try:
            current=_inspect(p,f,ctx)
        except vision.TimedOverlay as error:
            incidents.signal(ctx,"read",frame=f,error=error,pending=previous is not None)
            if previous is not None:
                scope.miss_sample=None
            last=None
            continue
        if not current or expect and current.tab!=expect:
            if previous is not None:
                scope.miss_sample=None
            report=clicks.failed if previous is not None or expect else incidents.signal
            report(ctx,"receipt" if previous is not None else "daily",frame=f,
                             pending=previous is not None,attempt=i+1,limit=4*(retrying.MAX_RETRIES+1))
            last=None
            continue
        tab=current.tab
        # 仅在未建票的准备阶段允许红点已消失或本周已满。仍须两次同一页签、同一业务读数。
        no_claim=(previous is None and tab==expect and (
            action=="pass_experience" and tab=="纪事" and (not current.experience or current.points==WEEK_LIMIT)
            or action=="pass_items" and tab=="行录" and not current.items))
        if action and not no_claim and not _target(current,action):
            incidents.signal(ctx,"daily",frame=f)
            feedback.detail(ctx,"pass_collect" if action in ("pass_experience","pass_items") else "pass_drift")
            last=None
            continue
        ctx.check()
        if (f is not ctx._frame or epoch!=ctx.focus_epoch or ctx.focus_pending.is_set()
                or ctx.frame_epoch!=epoch):
            incidents.signal(ctx,"motion",frame=f)
            epoch=ctx.focus_epoch
            last=None
            continue
        if previous is not None:
            if current.signature()!=scope.pass_signature:
                scope.claim_changed=True
            # 这次确实从未满升到满额时，纪事红点和按钮可能还在。要求两次相同的新读数，
            # 不能把原先就已满、未变化或仅有红点的情况记成获得经验。
            reached_limit=(tab==previous.tab=="纪事" and previous.points<WEEK_LIMIT==current.points
                           and not p.has("点击空白区域","已获得"))
            if reached_limit:
                if last==current.signature() and time.monotonic()<=end:
                    return current
                if last is not None and last!=current.signature():
                    incidents.signal(ctx,"unstable",frame=f)
                last=current.signature()
                continue
            # 任务完成后可能仍显示灰色的一键收取。文字本身不等于仍可领取。
            # 纪事要核实经验上涨和本页红点消失，行录要看到实际发奖、原经验与本页红点消失。
            if (current.tab!=previous.tab or current.points<previous.points
                    or current.experience and tab=="纪事" or current.items and tab=="行录"
                    or tab=="纪事" and current.points==previous.points
                    or tab=="行录" and (not dismissed or current.points!=previous.points)
                    or p.has("点击空白区域","已获得")):
                clicks.failed(ctx,"receipt",frame=f,pending=True)
                feedback.detail(ctx,"pass_receipt")
                if not dismissed and time.monotonic()<end:
                    _retry_collect(ctx,scope,current,receipt)
                last=None
                continue
        # 完整页签、红点和周经验已核实。领取前另有真实动作看护，普通读页不再反复扫描。
        if previous is None and time.monotonic()<end and _uncovered(p,f,current.centers):
            return current
        # 领取后的奖励层及入账凭据仍按原业务规则结清。
        if last is not None and last!=current.signature():
            incidents.signal(ctx,"unstable",frame=f)
        if time.monotonic()<=end and last==current.signature():
            return current
        last=current.signature()
    if previous is not None or expect:
        clicks.failed(ctx,"timeout",pending=previous is not None)
    else:
        incidents.signal(ctx,"timeout")
    if previous is not None:
        raise RuntimeError("行令领取回执未核实，保留本票")
    if action in ("pass_experience","pass_items"):
        raise menu_recovery.Unreadable("行令一键收取未核实，未按下")
    raise menu_recovery.Unreadable("行令切页后未读清页签、周经验与红点")


def tab_point(action,frame=None):
    """不带帧只用于判断动作类别。实际切页由同组唯一金圈实测圆心和页名定位相邻页签。"""
    index={"pass_chronicle":1,"pass_book":0}.get(action)
    if index is None:
        return None
    if frame is None:
        return TABS[index],64
    state=_selection(frame)
    if state is None or state[0]==index:
        return None
    _,dx,dy=state
    return TABS[index]+dx,64+dy


def same_tab(ctx,frame):
    """临按前只读页签、周经验、两个红点及风险区。悬停时不要求图标仍与未悬停时逐像素相同。"""
    mark=vars(ctx).get("_pass_turn")
    if (not mark or mark[0] is not ctx._frame or mark[1]!=ctx.phase or mark[2]!=ctx.focus_epoch
            or ctx.frame_epoch!=ctx.focus_epoch or mark[3]!=ctx.delivered or ctx.focus_pending.is_set()):
        return False
    # 同一帧独立核对上方金圈、两枚通知点、左上标题和中央确认区。购买、支付提示仍使用完整否决规则。
    if frame is None:
        return False
    page=panel(frame).check_update()
    if not _uncovered(page,frame):
        incidents.signal(ctx,"daily",frame=frame)
        feedback.detail(ctx,"pass_cover")
        return False
    if page.blocking_notice() or page.has("确认","取消","是否","放弃","已获得","点击空白区域"):
        incidents.signal(ctx,"blocked",frame=frame)
        return False
    current=_inspect(page,frame,ctx)
    old,new=tab_point(ctx.phase,mark[0]),tab_point(ctx.phase,frame)
    # 金圈内半径为 30，旧按点必须仍在目标圆内。相邻页签间隔 90，不能借用旁边的圆心。
    matches=bool(current and current.signature()==mark[4] and _target(current,ctx.phase)
                 and old and new and (old[0]-new[0])**2+(old[1]-new[1])**2<30**2)
    if not matches:
        incidents.signal(ctx,"daily",frame=frame)
        feedback.detail(ctx,"pass_drift")
    return matches


def _change_tab(ctx,view,action):
    """原页与原签名持续不变才可补一次普通切页。领取和确认不走此处。"""
    from modules.control import screen_guard
    wanted="纪事" if action=="pass_chronicle" else "行录"
    ctx.phase=action
    issued=None
    sent=ctx.delivered
    for frame in retrying.samples(ctx,initial=view.frame,observe_only=True):
        if view.game is None or not ctx.same_read_scope(view.game,view.epoch) or ctx.phase!=action:
            incidents.signal(ctx,"motion",frame=frame)
            raise RuntimeError("行令切页原窗口或步骤已变化，未继续")
        if frame is None or frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
            incidents.signal(ctx,"read",frame=frame)
            continue
        page=view.page if frame is view.frame else panel(frame)
        if page.check_update().blocking_notice() or page.obtained():
            incidents.signal(ctx,"daily",frame=frame)
            raise RuntimeError("行令切页出现其他提示，未点击")
        checked=view if frame is view.frame else _inspect(page,frame,ctx)
        if not checked:
            incidents.signal(ctx,"daily",frame=frame)
            continue
        if ctx.delivered!=sent:
            incidents.signal(ctx,"motion",frame=frame)
            raise retrying.FrameChanged("行令切页前已有其他输入，未认作本次切页")
        if checked.tab==wanted:
            break
        button=_target(checked,action)
        if not button:
            incidents.signal(ctx,"daily",frame=frame)
            continue
        signature=checked.signature()
        if signature!=view.signature():
            incidents.signal(ctx,"daily",frame=frame)
            continue
        ctx._pass_turn=(frame,action,ctx.frame_epoch,sent,signature)
        prior=vars(ctx).get("_last_click")
        try:
            ctx.click(button.x,button.y)
        except screen_guard.NavChanged as error:
            act=vars(ctx).get("_last_click")
            if act is prior or not clicks.unsent(ctx,act) or act.point!=(button.x,button.y):
                raise
            clicks.failed(ctx,"motion",frame=getattr(error,"frame",None),error=error)
            feedback.detail(ctx,"pass_recheck")
            ctx.log("行令切页尚未按下，重新核对原页和目标页签")
            continue
        else:
            issued=vars(ctx).get("_last_click")
        finally:
            ctx._pass_turn=None
        feedback.detail(ctx,"pass_switch")
        break
    else:
        raise menu_recovery.Unreadable("行令切页多次未核实原页，未点击")

    def same_switch(fresh):
        """已切换或有窗口遮挡时只让原目标等待器接手。"""
        page=panel(fresh).check_update()
        if page.blocking_notice() or page.obtained() or not _uncovered(page,fresh):
            return None
        current=_inspect(page,fresh,ctx)
        if not current or current.tab==wanted or current.signature()!=view.signature():
            return None
        return _target(current,action)

    with checking(ctx):
        # 只看真正送达的这一次，先前未发撤销不消耗补点，也不能覆盖本步已用的补点。
        if (issued and issued is vars(ctx).get("_last_click") and issued.phase==action and issued.sent_at
                and not issued.uncertain and issued.before==sent and ctx.delivered==sent+1):
            target=relocate(ctx,"tab",same_switch)
            if target is not None:
                ctx._pass_turn=(ctx._frame,action,ctx.frame_epoch,ctx.delivered,view.signature())
                try:
                    ctx.click(target.x,target.y)
                    issued=vars(ctx).get("_last_click")
                finally:
                    ctx._pass_turn=None
        completed=ctx.delivered
        last=vars(ctx).get("_last_click")
        if issued is not None and (last is not issued or last.phase!=action or last.task!=ctx.task_id
                or not last.attempted or not last.sent_at or last.uncertain
                or last.retries not in (0,1) or last.before+1!=completed or last.before!=sent+last.retries):
            incidents.signal(ctx,"motion",frame=ctx._frame)
            raise retrying.FrameChanged("行令切页送达凭据不符，未继续")
        result=wait(ctx,expect=wanted)
        if ctx.delivered!=completed or last is not vars(ctx).get("_last_click"):
            incidents.signal(ctx,"motion",frame=result.frame)
            raise retrying.FrameChanged("等待行令页签时出现其他输入，未确认原动作")
        if issued is not None:
            clicks.confirm(ctx,frame=result.frame)
    feedback.detail(ctx,"pass_ready")
    return result


def send(ctx,view,action):
    """切页返回新页，领取先登记本轮原票，后续纠错与回执都沿用同一票。"""
    if tab_point(action):
        return _change_tab(ctx,view,action)
    ctx.check()
    if view.frame is not ctx._frame or view.epoch!=ctx.focus_epoch:
        # 先核查仍为原窗口，再在原任务中重读。平移资格不能延续旧按钮、旧金圈或部分读数。
        original=view
        if original.game is None or not ctx.same_read_scope(original.game,original.epoch):
            incidents.signal(ctx,"motion",frame=view.frame)
            raise RuntimeError("行令原窗口已变化，未操作")
        def restore(frame):
            nonlocal view
            if not ctx.same_window_after_shift(original.game,original.epoch):
                incidents.signal(ctx,"blocked",frame=frame)
                raise RuntimeError("行令重读时窗口已变化，未操作")
            if action=="pass_back":
                # 与临按看护相同，只从原页签退出。已结清后，周经验和两个红点不再决定返回资格。
                if active(frame)=={"行录":0,"纪事":1}.get(original.tab) and returnable(panel(frame),frame):
                    return original.tab
                return None
            current=_inspect(vision.recognized(frame),frame,ctx)
            if not current or current.signature()!=original.signature() or not _target(current,action):
                incidents.signal(ctx,"daily",frame=frame)
                return None
            view=current
            return current.signature()
        if retrying.steady_value(ctx,restore) is None:
            raise RuntimeError("行令原页签、经验或入口未核实，未操作")
        if action=="pass_back":
            ctx.phase=action
            ctx.key("esc",.065)
            return None
    button=_target(view,action)
    if not button:
        incidents.signal(ctx,"daily",frame=view.frame)
        raise RuntimeError("当前行令页面不符合预期，未操作")
    # 输入前的局部特征检查由控制器负责，避免再扫活动背景和滚动的奖励列表。
    ctx.check()
    if (view.frame is not vars(ctx).get("_frame") or view.epoch!=ctx.focus_epoch
            or ctx.focus_pending.is_set()):
        incidents.signal(ctx,"daily",frame=view.frame)
        raise RuntimeError("行令页或领取入口已变化，未操作")
    ctx.phase=action
    if action=="pass_back":
        ctx.key("esc",.065)
        return None
    if action not in ("pass_experience","pass_items"):
        raise RuntimeError("未登记的行令入口，未操作")
    ctx.log(f"{view.tab} · 本周累计经验 {view.points}，已核实一键收取")
    ticket=receipts.begin(ctx,"passbook")
    if ticket is None or ticket not in ctx.ledger.pending():
        incidents.signal(ctx,"receipt",frame=view.frame,pending=True)
        raise RuntimeError("行令本次领取记录未核实，未点击")
    scope=ClaimScope(ctx,ticket)
    # _target 的行录分支已同时核实实测锁形和解锁文案。仅保留该事实，不在移窗后重用领前图。
    scope.pass_signature=view.signature()
    scope.items_locked=action=="pass_items" and view.tab=="行录" and view.items
    sent=ctx.delivered
    ctx.claim_attempted=True
    ctx._pass_claim=(view.signature(),action,(button.x,button.y),sent,ticket,ctx.focus_epoch,scope)
    def rebuild(frame):
        current=_claim_target(ctx,frame,view.signature())
        if not current:
            return None
        point=current.x,current.y
        return view.signature(),point,(view.signature(),action,point,sent,ticket,ctx.frame_epoch,scope)
    try:
        claim_click(ctx,scope,(button.x,button.y),rebuild)
        ctx._pass_scope=scope
        feedback.detail(ctx,"pass_sent")
    finally:
        ctx._pass_claim=None
        vars(ctx).pop("_pass_review",None)
    return ticket


def same_claim(ctx,frame,point):
    """只核对本次未按下的请求与原票、原窗、页签、经验及红点是否一致。"""
    mark=vars(ctx).get("_pass_claim")
    if (not mark or ctx.phase!=mark[1] or point!=mark[2] or ctx.delivered!=mark[3]
            or ctx.focus_epoch!=mark[5] or ctx.frame_epoch!=mark[5] or ctx.focus_pending.is_set()
            or mark[6].ticket is not mark[4] or not mark[6].same_run(ctx)
            or not any(ticket is mark[4] for ticket in ctx.ledger.pending())):
        return False
    receipts.check_day(ctx,mark[4])
    return locate.covers(_claim_target(ctx,frame,mark[0]),point)


def _claim_target(ctx,frame,signature):
    """领取前完整核实本帧所属页、原经验、红点、黑色活动按钮与行录锁形。"""
    page=vision.recognized(frame)
    if not _uncovered(page,frame) or page.obtained() or page.has("已获得","点击空白区域"):
        return None
    current=_inspect(page,frame,ctx)
    return _target(current,ctx.phase) if current and current.signature()==signature else None


def restore_claim(ctx,point):
    """控制器撤销明确未发送的旧点，退回原领取意图，禁止在原输入栈内沿用坐标。"""
    mark=vars(ctx).get("_pass_claim")
    expected=mark[2] if mark and ctx.phase==mark[1] else None
    cancel_point(ctx,mark,expected,point)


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
            incidents.signal(ctx,"daily",frame=opened.frame)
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
        with checking(ctx):
            ticket=send(ctx,before,claim)
            ctx._pass_receipt=(before,ticket,ctx.focus_epoch)
            try:
                current=wait(ctx,previous=before,expect=tab)
            finally:
                ctx._pass_receipt=None
            clicks.confirm(ctx,frame=current.frame)
        receipts.finish(ctx,ticket)
        result=(f"纪事经验 {before.points} → {current.points}" if tab=="纪事" else "免费行录奖励已到账")
        ctx.log(result)
        results.append(result)
    # 行录切页时纪事可能刚亮。不能把已走过的页签重新提交，也不能把未处理的红点报成空。
    if (current.experience and current.points<WEEK_LIMIT) or current.items:
        from modules.management.orchestration import run_history
        run_history.mark_skipped(ctx)
        results.insert(0,"跳过本轮新出现的行令红点 · "+summarize(current))
    elif not results and current.experience:
        results.append("纪事本周经验已满 12000/12000，未再领取")
    result="，".join(results) if results else "已核对，纪事和行录均无红点"
    return result,current


def _open(ctx,*,preview=False):
    """仅导航并读取行令首页，没有领取、购买或切换角色的动作。"""
    from modules.daily_rewards import city
    initial=city.enter(ctx,"passbook")
    if initial is not None:
        return wait(ctx,initial=initial,preview=preview)
    with checking(ctx):
        opened=wait(ctx,preview=preview)
        clicks.confirm(ctx,frame=opened.frame)
        return opened


def run(ctx,*,preview=False):
    """预览只导航和检查，正式任务按红点收取，回到城市或菜单方便衔接下一项。"""
    from modules.daily_rewards import city
    view=menu_recovery.route(ctx,lambda:_open(ctx,preview=preview))
    info=summarize(view)
    if preview:
        return info+"，未收取"
    ctx.log(info)
    result,final=collect_all(ctx,view)
    send(ctx,final,"pass_back")
    city.home(ctx)
    return result
