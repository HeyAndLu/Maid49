"""日常识别只在同一帧按区域取证。搜索范围和输入许可分开，固定取样中心不提供实测坐标。"""
import math
from dataclasses import replace
from modules.control.vision import position, vision
from modules.recovery import incidents


# 公共补读接口用 >= minimum。取严格大于 60% 的首个浮点值，不把 60% 本身算通过。
PAGE_MIN=math.nextafter(vision.PAGE_SCORE,1.)


def caption(page,names,box,*,frame=None):
    """本页特有的静态说明，只取唯一实测原文。调用处还要核所在页面和关联列，不能用作操作按钮。"""
    hits=[t for t in page.labels if t.text in names and position.inside(t.x,t.y,box)]
    if len(hits)>1:
        return None
    local=frame is not None and (not hits or not hits[0].bounds)
    if local:
        # 固定取样不提供实测坐标。只在这一个缺项的原区内重定位，不把整页送给补读器。
        labels=vision.measured_labels(frame,box)
        hits=[t for t in labels if t.text in names]
        if not hits and all(len(name)>=3 and name.isalpha() and "领取" not in name for name in names):
            # 仅给本页装饰标题和栏目补疑似错字。短状态、数字和含领取的说明仍须原文。
            for label in labels:
                if not label.text.isalpha() or any(s in label.text for s in ("支付","购买","确认","领取","验证","消耗")):
                    continue
                checked=vision.ocr_review.measured(frame,label,names,minimum=PAGE_MIN)
                if checked.text in names:
                    hits.append(checked)
    if len(hits)!=1 or not hits[0].bounds:
        return None
    item=hits[0]
    l,t,r,b=item.bounds
    left,top,right,bottom=vision.text_area(box) if local else (0,0,position.WIDTH,position.HEIGHT)
    if not (left<l<r<right and top<t<b<bottom):
        return None
    if frame is not None and item.confidence<=vision.PAGE_SCORE:
        item=vision.ocr_review.measured(frame,item,(item.text,),minimum=PAGE_MIN)
    return item if vision.PAGE_SCORE<item.confidence<=1 else None


def confirm_caption(frame,item,*,alternatives=()):
    """普通任务标题或非领取状态弱读。只复读已有的实测小框，异文和其他状态优先否决。"""
    if not item.bounds or not item.text:
        return None
    l,t,r,b=item.bounds
    boxes=[(l-d,t-d,r+d,b+d) for d in (1,2,4,5,6,8) if d<=min(l,t,1920-r,1080-b)]
    if len(boxes)<2:
        return None
    rows=vision.words_at(frame,*boxes)
    if any(word!=item.text and (q>vision.PAGE_SCORE or word in alternatives) for word,q in rows):
        return None
    scores=[q for word,q in rows if word==item.text and vision.PAGE_SCORE<q<=1]
    if len(scores)<2:
        for box,first in zip(boxes,rows):
            if first[0]!=item.text or first[1]>vision.PAGE_SCORE:
                continue
            word,q=vision.ocr_review.reconsider(frame,box,first,names=(item.text,),minimum=PAGE_MIN)
            if word==item.text and vision.PAGE_SCORE<q<=1:
                scores.append(q)
                if len(scores)==2:
                    break
    return replace(item,confidence=min(scores)) if len(scores)>=2 else None


def one(page,frame,names,box,*,heading=False):
    """优先复用整页唯一实测目标。缺字、固定框或检测框触边才在原区域重新定位。"""
    hits=[t for t in page.labels if position.inside(t.x,t.y,box)
          and (t.text in names or heading and vision.page_word(t.text,t.confidence,names))]
    if len(hits)>1:
        return None
    if hits:
        item=hits[0]
        if item.bounds and (vision.page_word(item.text,item.confidence,names) if heading
                            else vision.literal_score(item.text,item.confidence)):
            l,t,r,b=item.bounds
            if 0<l<r<1920 and 0<t<b<1080:
                return item
    if frame is None:
        return None
    item=vision.local_label(frame,names,box,heading=heading)
    if hits and item and not heading and item.text!=hits[0].text:
        return None
    return item


def covers(label,point):
    """只有同一实际文字框覆盖已绑定点时，才允许沿用旧落点。找不到实测框时只接受原点。"""
    if not label or point is None:
        return False
    if not label.bounds:
        return label.sample is None and (label.x,label.y)==point
    x,y,r,b=label.bounds
    return x<=point[0]<r and y<=point[1]<b


def tile(frame,box,dx=0,dy=0):
    """对齐同一图案的小框。控件超出客户区时不拼边、不回卷。"""
    area=position.shift(box,dx,dy)
    if frame is None or not area:
        return None
    l,t,r,b=area
    return frame[t:b,l:r]


def around(frame,x,y,offsets):
    """调用处已在原区核准实测中心。相对它取完整的内部样本，不按旧框心再限一次位移。"""
    l,t,r,b=offsets
    l,t,r,b=x+l,y+t,x+r,y+b
    if frame is None or not (0<=l<r<=frame.shape[1] and 0<=t<b<=frame.shape[0]):
        return None
    return frame[t:b,l:r]


def series(labels,centers,*,vertical=True):
    """同列或同行的重复项按实测顺序配对。每项都须满足各轴范围，存在第二种归属则返回空。"""
    if not labels or len(labels)>len(centers):
        return None
    from itertools import combinations
    ordered=sorted(labels,key=lambda t:t.y if vertical else t.x)
    # 三个候选恰好占满三行时，组合数也只有一。若两份读数实际在同一行，不能靠枚举顺序拆成两档。
    axis=1 if vertical else 0
    for a,b in zip(ordered,ordered[1:]):
        first,second=(a.y,b.y) if vertical else (a.x,b.x)
        if first==second or (a.bounds and b.bounds and a.bounds[axis+2]>second and b.bounds[axis]<=first):
            return None
    solutions=[]
    for ids in combinations(range(len(centers)),len(ordered)):
        if all(position.near(t.x,t.y,*centers[i]) for t,i in zip(ordered,ids)):
            solutions.append(dict(zip(ids,ordered)))
    return solutions[0] if len(solutions)==1 else None


def areas(boxes):
    """扩展局部识别区，保留账号遮罩边界。截屏、回读与发送仍由原控制器完成。"""
    result=[]
    for box in boxes:
        l,t,r,b=position.expand(box)
        if l<420 and b>1035:
            if t<1035:
                result.append((l,t,min(r,420),1035))
            l=420
        if l<r and t<b:
            result.append((l,t,r,b))
    return tuple(result)


def missing(ctx,frame,box,*,marks=None,pending=False):
    """只报本次搜索区和已有候选的位置。同帧缺项不可二次读取后再拿另一幅画面留证。"""
    l,t,r,b=position.expand(box)
    if marks is None:
        incidents.signal(ctx,"daily",frame=frame,pending=pending,target_valid=False,
                         region_x=l,region_y=t,region_w=r-l,region_h=b-t)
        return
    real=[m for m in marks if m.bounds and position.inside(m.x,m.y,box)]
    if len(real)==1:
        mark=real[0]
        incidents.signal(ctx,"daily",frame=frame,pending=pending,target_valid=False,unique_count=1,
                         region_x=l,region_y=t,region_w=r-l,region_h=b-t,
                         first_x=mark.x,first_y=mark.y,first_score=round(mark.confidence*1000))
    else:
        incidents.signal(ctx,"daily",frame=frame,pending=pending,target_valid=False,unique_count=len(real),
                         region_x=l,region_y=t,region_w=r-l,region_h=b-t)
