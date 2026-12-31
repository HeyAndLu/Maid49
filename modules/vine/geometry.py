"""红藤在 1920×1080 客户区内重找控件。搜索范围不参与命中，返回值只属于本帧。"""
import math
import cv2
import numpy as np

from modules.control.vision import position, vision


def inside(item,box):
    return position.inside(item.x,item.y,box)


# 仅在红藤内有同页证据的提示、免费导航和小回合说明。不给收费或开局按钮加别名。
_PLAIN=frozenset(("获得道具","挑战","点击开始竞秘","点击空白处继续","点击空白处关闭","点击空白区域关闭",
                  "点击空白处返回","下一回合","胜利奖励","[秘密线索]获得","【秘密线索】获得","[秘密线索获得"))


def _readable(label,minimum):
    if minimum is not None:
        return minimum<=label.confidence<=1
    # 终页这两条原文只核版式和相邻按钮次序，不会点击“重新挑战”。不加入近形补读表。
    if label.text in ("无可领取的竞秘奖励","重新挑战"):
        return bool(label.bounds and label.sample is None and vision.PAGE_SCORE<label.confidence<=1)
    # 出弃动作仍须逐字命中本帧实测框。次数、牌型和原手由提交与临按分别核准。
    if label.text in ("出牌","弃牌") and label.bounds:
        return vision.PAGE_SCORE<label.confidence<=1
    if label.text in _PLAIN:
        return vision.PAGE_SCORE<label.confidence<=1
    return vision.literal_score(label.text,label.confidence)


def one(page,names,box,*,minimum=None):
    """在整个搜索区先按原文排重。普通文字和实际动作字段分别沿用各自的门槛。"""
    hits=[t for t in page.labels if t.text in names and inside(t,box)]
    if len(hits)!=1 or not _readable(hits[0],minimum):
        return None
    label=hits[0]
    if minimum is None and label.text in _PLAIN and not label.bounds:
        return None
    return label if label.sample is None or label.bounds is not None else None


def locate(page,frame,names,box,*,minimum=None):
    found=one(page,names,box,minimum=minimum)
    if found or frame is None:
        return found
    if sum(t.text in names and inside(t,box) for t in page.labels)>1:
        return None
    # 局部漏字时也要保留调用方指定的动作原文门槛，不能让通用分数再次挡住同一实测目标。
    if minimum is not None:
        exact=[t for t in vision.measured_labels(frame,box) if t.text in names]
        if len(exact)>1:
            return None
        if exact and _readable(exact[0],minimum):
            x,y,r,b=exact[0].bounds
            left,top,right,bottom=vision.text_area(box)
            return exact[0] if left<x<r<right and top<y<b<bottom else None
    # 牌型表的四种关闭原文不在通用页名表内。局部检测仍按本页门槛排重。
    if minimum is None and names and all(name in _PLAIN for name in names):
        labels=vision.measured_labels(frame,box)
        hits=[t for t in labels if t.text in names]
        if len(hits)>1:
            return None
        threshold=math.nextafter(vision.PAGE_SCORE,1.)
        # 带有确认、消费或领取语义的另一项不能按近形提示解释成关闭。
        checked=tuple(t if any(w in t.text for w in ("确认","领取","购买","消耗","支付","登录","验证","是否"))
                      else vision.ocr_review.measured(frame,t,names,threshold) for t in (hits or labels))
        label=one(vision.Page(checked),names,box)
        if not label:
            return None
        l,t,r,b=label.bounds
        left,top,right,bottom=vision.text_area(box)
        return label if left<l<r<right and top<t<b<bottom else None
    label=vision.local_label(frame,names,box)
    return label if label and _readable(label,minimum) else None


def delta(item,x,y):
    """标签实际中心相对于控件基准的位移，拒绝用固定取样框心充当独立锚点。"""
    if (not item or item.sample is not None and item.bounds is None
            or not position.near(item.x,item.y,x,y)):
        return None
    return item.x-x,item.y-y


def crop(frame,box,offset):
    rect=position.shift(box,*offset) if offset is not None else None
    if not rect:
        return None
    l,t,r,b=rect
    view=frame[t:b,l:r]
    return view if view.shape[:2]==(b-t,r-l) else None


def read_box(box,label):
    """只在完整实测字框周围裁掉出屏留白。原图缺笔、虚拟采样点或邻行文字不能补成完整字段。"""
    if not label or not label.bounds or label.sample is not None:
        return None
    x,y,r,b=label.bounds
    if not (0<x<r<position.WIDTH and 0<y<b<position.HEIGHT):
        return None
    left,top,right,bottom=box
    if not (left<=label.x<right and top<=label.y<bottom):
        return None
    return max(0,min(left,x)),max(0,min(top,y)),min(position.WIDTH,max(right,r)),min(position.HEIGHT,max(bottom,b))


def sections(frame,boxes,base=None):
    """同一原图上检测实测文字，合并被相邻搜索框完全覆盖的区域。"""
    cores=tuple(boxes)
    areas=[]
    # 端点是字心允许到达的位置。识别时另留笔画，返回时仍按原搜索区限定中心。
    for rect in dict.fromkeys(vision.text_area(box) for box in cores):
        l,t,r,b=rect
        if not any(a<=l and c<=t and e>=r and f>=b for a,c,e,f in areas):
            areas.append(rect)
    page=vision.sections(frame,areas,base)
    return vision.Page(tuple(t for t in page.labels if any(inside(t,box) for box in cores)
                             or base is not None and any(t is old for old in base.labels)))


def at_target(current,x,y):
    """临按时旧点必须仍在当前文字内部。没有实测边框的图形须重算为同一中心。"""
    if current is None:
        return False
    if current.bounds is None:
        return (current.x,current.y)==(x,y)
    l,t,r,b=current.bounds
    return l<=x<r and t<=y<b


def peaks(mask,quality):
    """连续的可行采样中心合为一个图形。按特征强度取实测峰值，多个图形留给调用方消歧。"""
    count,labels,stats,centers=cv2.connectedComponentsWithStats(mask.astype(np.uint8))
    for i in range(1,count):
        l,t,w,h,_=stats[i]
        yy,xx=np.nonzero(labels[t:t+h,l:l+w]==i)
        xx+=l
        yy+=t
        values=quality[yy,xx]
        best=values==values.max()
        x,y=xx[best],yy[best]
        n=np.argmin((x-centers[i,0])**2+(y-centers[i,1])**2)
        yield int(x[n]),int(y[n])


def counts(mask,box):
    """在所有合法位移上统计框内像素。各轴 -150 至 +150 含两个端点。"""
    l,t,r,b=box
    d=position.RADIUS
    x0,y0,x1,y1=position.expand(box)
    result=np.full((2*d+1,2*d+1),-1,dtype=np.int32)
    w,h=r-l,b-t
    a=cv2.integral(mask[y0:y1,x0:x1].astype(np.uint8))
    counts=a[h:,w:]-a[:-h,w:]-a[h:,:-w]+a[:-h,:-w]
    y,x=y0-t+d,x0-l+d
    result[y:y+counts.shape[0],x:x+counts.shape[1]]=counts
    return result


def offsets(mask,quality):
    return [(x-position.RADIUS,y-position.RADIUS) for x,y in peaks(mask,quality)]
