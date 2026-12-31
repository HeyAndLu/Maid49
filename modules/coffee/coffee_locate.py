"""咖啡工坊的同帧定位辅助。扩展范围只用于找候选，不是鼠标允许落下的面积。"""
from functools import wraps
from math import nextafter
import threading
import weakref

from modules.control.vision import position,vision


_scope=threading.local()

# 只读 Page 的失败页看护没有原帧参数。将工坊特有的页面词交给公共首读按实测框补证，
# 不注册确认、退出、消费等动作，不把这些词加入可模糊匹配的页面白名单。
vision.ocr_review.register_terms(("营业完成","营业失败","营业结束","经营评分","完成订单数量","重归白银城"))


def one_read(fn):
    """控制器的临按像素可能可写。仅在这一层无输入判读内复用，同一对象下次调用也须重算。"""
    @wraps(fn)
    def read(*args,**kwargs):
        if getattr(_scope,"values",None) is not None:
            return fn(*args,**kwargs)
        _scope.values={}
        try:
            return fn(*args,**kwargs)
        finally:
            _scope.values=None
    return read


def memo_frame(fn):
    """同一只读帧可复用定位结果。只保留弱引用，不跨帧、跨工位复用之前的位移。"""
    last=threading.local()
    @wraps(fn)
    def current(frame):
        if frame is None or not hasattr(frame,"flags"):
            return fn(frame)
        if frame.flags.writeable:
            cache=getattr(_scope,"values",None)
            if cache is None:
                return fn(frame)
            key=fn,id(frame)
            if key not in cache or cache[key][0] is not frame:
                cache[key]=(frame,fn(frame))
            return cache[key][1]
        ref=getattr(last,"ref",None)
        if ref is not None and ref() is frame:
            return last.result
        value=fn(frame)
        last.ref,last.result=weakref.ref(frame),value
        return value
    return current


def memo_page(fn):
    """仅复用同线程、同一不可写帧和同一整页对象的纯识别结果。清理过标签的新页面必须另核。"""
    last=threading.local()
    @wraps(fn)
    def current(page,frame):
        if (not isinstance(page,vision.Page) or frame is None or not hasattr(frame,"flags")
                or frame.flags.writeable):
            return fn(page,frame)
        ref=getattr(last,"frame",None)
        if ref is not None and ref() is frame and last.page() is page:
            return last.result
        value=fn(page,frame)
        last.frame,last.page,last.result=weakref.ref(frame),weakref.ref(page),value
        return value
    return current


def template_area(region,template):
    """按实际模板宽高留出端点处的完整图形。find_template 之后还要按原区域核中心。"""
    x,y,r,b=region
    h,w=template.shape[:2]
    return (x-w//2,y-h//2,r+(w+1)//2,b+(h+1)//2)


def area(frame,box,offset):
    """返回关联锚点平移后的完整矩形。越界绝不截半，避免数组负下标回卷。"""
    bounds=position.shift(box,*offset) if offset is not None else None
    if bounds is None:
        return None
    x,y,r,b=bounds
    return frame[y:b,x:r]


def word_boxes(label,boxes,move):
    """相对实际字心复核原字。屏边只裁空余留白，漏笔时改取实测整行，不移入相邻文字。"""
    if not label or label.sample or not label.bounds or move is None or not position.near(*move,0,0):
        return ()
    l,t,r,b=label.bounds
    if not (0<l<r<position.WIDTH and 0<t<b<position.HEIGHT):
        return ()
    result=[]
    for box in boxes:
        x,y,u,v=box
        dx,dy=move
        result.append((max(0,min(l,x+dx)),max(0,min(t,y+dy)),
                       min(position.WIDTH,max(r,u+dx)),min(position.HEIGHT,max(b,v+dy))))
    if len(set(result))<len(boxes):
        result.extend(((l,t,r,b),(l-1,t-1,r+1,b+1)))
    return tuple(dict.fromkeys(result))


# reconsider 接受等于 minimum 的读数。这里取大于门槛的首个浮点数，恰好 60% 仍须补证。
PAGE_MIN=nextafter(vision.PAGE_SCORE,1.)


def readable(score):
    """普通页面文字的分数只用于筛候选。原单、票据和控件位置由各自的调用者另核。"""
    return vision.PAGE_SCORE<score<=1


def review_word(frame,box,first,names,*,minimum=PAGE_MIN):
    """只补有弱原文的同帧小框。不得把已有别字、相邻控件或空白改成预期按钮。"""
    word,score=first
    if not word or word not in names or score>=minimum:
        return first
    return vision.ocr_review.reconsider(frame,box,first,names=(word,),minimum=max(minimum,PAGE_MIN))


def review_numbers(frame,boxes,rows,pattern,minimum,*,single=None):
    """只给缺少双读的已定位数字补证，不向模型提供预期价格。强读冲突和空框保持原样。"""
    import re
    if len(rows)!=len(boxes):
        return rows
    weak=[]
    valid=0
    for index,(word,score) in enumerate(rows):
        value=vision.decimal_text(word).replace("／","/")
        if not re.fullmatch(pattern,value):
            continue
        limit=single if single is not None and len(value)==1 else minimum
        if score>=limit:
            valid+=1
        else:
            weak.append(index)
    if valid>=2 or not weak:
        return rows
    result=list(rows)
    for index in weak:
        first=rows[index]
        word,q=vision.ocr_review.reconsider(frame,boxes[index],first,pattern=pattern,
                                           minimum=max(minimum,PAGE_MIN))
        value=vision.decimal_text(word).replace("／","/")
        if q>=max(minimum,PAGE_MIN) and value==vision.decimal_text(first[0]).replace("／","/"):
            result[index]=(value,q)
            valid+=1
            if valid>=2:
                break
    return result


def local_text(frame,names,region,*,similar=True):
    """普通文字原文的局部实测。未列入通用页名表的短词也按页面门槛，不能借此猜收费控件。"""
    labels=vision.measured_labels(frame,region)
    hits=[t for t in labels if t.text in names]
    if not hits and similar:
        # 形近仅触发同框复读，不直接返回近似字。多个候选仍属歧义。
        hits=[v for t in labels if (v:=vision.ocr_review.measured(frame,t,names,PAGE_MIN)).text in names]
    if len(hits)!=1:
        return None
    label=vision.ocr_review.measured(frame,hits[0],(hits[0].text,),PAGE_MIN)
    x,y,r,b=vision.text_area(region)
    l,t,u,v=label.bounds
    return label if readable(label.confidence) and x<l<u<r and y<t<v<b else None


def caption(page,names,region,*,frame=None,heading=False):
    """工序和说明文字可与版面互证。取样框只能证实原区域，移位须有实测字框。"""
    hits=[]
    for item in page.labels:
        if not position.inside(item.x,item.y,region):
            continue
        if item.text not in names and not (heading and vision.tab_word(item,names)):
            continue
        if item.sample or not item.bounds:
            l,t,r,b=region
            if frame is not None or not (l<=item.x<=r and t<=item.y<=b):
                continue
        hits.append(item)
    if len(hits)>1:
        return None
    if hits and readable(hits[0].confidence):
        return hits[0]
    if frame is None and page.source is not None:
        frame=page.source()
    if frame is None:
        return None
    if hits and hits[0].bounds and hits[0].text in names:
        checked=vision.ocr_review.measured(frame,hits[0],(hits[0].text,),PAGE_MIN)
        if readable(checked.confidence):
            return checked
    found=local_text(frame,names,region,similar=heading)
    if hits and found and not found.same_detection(hits[0]):
        return None
    return found


def unique(page,frame,names,region,*,heading=False):
    """优先使用本帧整页的实测候选。漏读时才局部重检，重复同名和原始冲突都不能补造。"""
    heading=heading and all(s in vision.PAGE_WORDS for s in names)
    hits=[]
    for t in page.labels:
        if not position.inside(t.x,t.y,region):
            continue
        if t.text in names or heading and vision.tab_word(t,names):
            hits.append(t)
    if len(hits)>1:
        return None
    if hits and not getattr(hits[0],"sample",None):
        t=hits[0]
        if (heading and vision.tab_word(t,names)) or t.text in names and vision.literal_score(t.text,t.confidence):
            return t
    if frame is None:
        return None
    local=vision.local_label(frame,names,region,heading=heading)
    if local and hits and not heading:
        original=hits[0]
        if original.text!=local.text or (original.bounds and not original.same_detection(local)):
            return None
    return local


def offset(label,x,y):
    """一个已实际定位的锚点提供独立的横纵偏移。包括两个方向各 150 的角点。"""
    if label and position.near(label.x,label.y,x,y):
        return int(label.x-x),int(label.y-y)
    return None


def point(x,y,move):
    """基准点随整组移动，出界不产生位置。"""
    if move is None:
        return None
    shifted=position.shift((x,y,x+1,y+1),*move)
    return shifted[:2] if shifted else None


def same_button(a,b):
    """两次独立检测仍为原文，原落点被新按钮实测文字覆盖。定位已移动到原点之外时必须换帧。"""
    if (not a or not b or a.text!=b.text or a.sample or b.sample
            or not a.bounds or not b.bounds):
        return False
    l,t,r,v=b.bounds
    return l<=a.x<r and t<=a.y<v
