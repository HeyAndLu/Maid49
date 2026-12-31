"""1920×1080 营业台的同帧锚点。格号保持为逻辑身份，只有最后一帧才换算真实位置。"""
import cv2
import numpy as np

from modules.control.vision import position,vision
from modules.coffee import coffee_locate as loc


BEAN=("咖啡豆","基础配料选择")
LOW=("杯型","糖浆")
CLOCK=r"[0-9][:：][0-5][0-9]"
TIMER=((914,27,1007,77),(905,22,1016,81),(910,26,1009,78))
SHELF=((1438,144,1594,187),(1437,372,1496,412))


@loc.memo_frame
def timer(frame):
    return vision.local_value(frame,TIMER,CLOCK,min_score=.52)


def titles(frame,boxes,rows):
    """已有上下标题按各自原框补字，空位与明确的另一架不补成目标。"""
    return [loc.review_word(frame,box,row,names)
            for box,row,names in zip(boxes,rows,(BEAN,LOW))]


@loc.memo_frame
def shelf_words(frame):
    """货架定位和步骤判页读的是同一对原框。只共用本帧原文，补框的位移证据另取。"""
    return tuple(titles(frame,SHELF,vision.words_at(frame,*SHELF)))


@loc.memo_frame
def _shelf(frame):
    """取得货架类型及两行标题各自的偏移，供残缺行消歧。标题只作缺框时的参考。"""
    top,lower=shelf_words(frame)
    if (top[0] in BEAN and lower[0]==LOW[BEAN.index(top[0])]
            and loc.readable(top[1]) and loc.readable(lower[1])):
        return BEAN.index(top[0]),((0,0),(0,0))
    a=loc.local_text(frame,BEAN,(1430,137,1608,194))
    b=loc.local_text(frame,LOW,(1430,360,1524,420))
    if a and b and (BEAN.index(a.text)!=LOW.index(b.text) or b.y<=a.y):
        return None
    first=loc.offset(a,1478 if a and a.text==BEAN[0] else 1516,165)
    second=loc.offset(b,1467,392)
    if first is None and second is None:
        # 原位标题可能只在较窄的三字框内读全。必须成对，不能在两项都没读到时假定零位移。
        boxes=((1438,145,1518,187),(1430,364,1524,420))
        raw=titles(frame,boxes,vision.words_at(frame,*boxes))
        if (len(raw)==2 and raw[0][0] in BEAN and raw[1][0]==LOW[BEAN.index(raw[0][0])]
                and all(loc.readable(q) for _,q in raw)):
            return BEAN.index(raw[0][0]),((0,0),(0,0))
        return None
    kind=BEAN.index(a.text) if a else LOW.index(b.text)
    return kind,(first or second,second or first)


def rack(frame):
    shelf=_shelf(frame)
    return shelf[1] if shelf else None


@loc.memo_frame
def card_rows(frame):
    """标题静止而卡片整行移动时，依靠三张不同卡片的完整外框和等间隔定位，不能按最近图标认列。"""
    # 含上下各 150 的卡心及最大半张外框，另留 Canny 边缘。不能截掉首末行最外侧。
    from itertools import combinations
    columns=(1507,1652,1797)
    x,y,r,b=position.expand((1431,156,1873,824))
    patch=frame[y:b,x:r]
    edges=cv2.Canny(cv2.cvtColor(patch,cv2.COLOR_BGR2GRAY),55,136)
    shapes,_=cv2.findContours(edges,cv2.RETR_LIST,cv2.CHAIN_APPROX_SIMPLE)
    cards=[]
    for poly in shapes:
        l,t,w,h=cv2.boundingRect(poly)
        if (not 105<=w<=144 or not 136<=h<=207 or cv2.contourArea(poly)<.76*w*h
                or l==0 or t==0 or l+w>=r-x or t+h>=b-y):
            continue
        px,py=x+l+w//2,y+t+h//2
        if not any(abs(px-a)<w//6 and abs(py-d)<h//6 for a,d in cards):
            cards.append((px,py))
    triples=[]
    for a,t in cards:
        # 三列间隔 145，至少半张卡的高度重叠。取每张自己的中心，不拿左列代替整排。
        others=[(u,v) for u,v in cards if abs(v-t)<136//2 and u>a]
        groups=[[(u,v) for u,v in others if abs(u-a-spacing)<105//4] for spacing in (145,290)]
        if all(len(group)==1 for group in groups):
            triple=((a,t),groups[0][0],groups[1][0])
            if all(q[0]-p[0]>=105 for p,q in zip(triple,triple[1:])):
                triples.append(triple)
    if not triples:
        return {}
    # 两排豆杯和三排配料都按实际行序归属。仅凭 y 落在 264 和 490 的交叠区无法判断是哪一排。
    shelf=_shelf(frame)
    refs=(264,490) if shelf and shelf[0]==0 else (264,490,716)
    triples.sort(key=lambda row:sum(p[1] for p in row))
    def fits(row,ref):
        return all(position.near(px,py,cx,ref) for cx,(px,py) in zip(columns,row))
    choices=[order for order in combinations(refs,len(triples))
             if all(fits(row,ref) for row,ref in zip(triples,order))]
    if not choices:
        # 发现外框却与货架类型或行序冲突时，不得回落到旧标题猜格号。
        return {ref:None for ref in refs}
    rows={}
    for index,triple in enumerate(triples):
        allowed={order[index] for order in choices}
        if len(allowed)!=1:
            rows.update(dict.fromkeys(allowed))
            continue
        ref=allowed.pop()
        rows[ref]={cx:(px-cx,py-ref) for cx,(px,py) in zip(columns,triple,strict=True)}
    return rows


def cell_move(frame,y,x):
    rows=card_rows(frame)
    if y in rows:
        return rows[y].get(x) if rows[y] else None
    found=rack(frame)
    return found[0 if y==264 else 1] if found else None


def cell(frame,x,y,left=-61,top=-77,right=61,bottom=72):
    return loc.area(frame,(x+left,y+top,x+right,y+bottom),cell_move(frame,y,x))


def _circles(frame,box,low,high):
    """找有完整外缘和近圆轮廓的候选。只裁搜索范围，实际图形不得在边缘截断。"""
    x,y,r,b=position.expand(box)
    gray=cv2.cvtColor(frame[y:b,x:r],cv2.COLOR_BGR2GRAY)
    edge=cv2.Canny(gray,44,116)
    contours,_=cv2.findContours(edge,cv2.RETR_LIST,cv2.CHAIN_APPROX_SIMPLE)
    found=[]
    for contour in contours:
        l,t,w,h=cv2.boundingRect(contour)
        if not (low<=min(w,h)<=max(w,h)<=high and min(w,h)>.83*max(w,h)
                and 0<l<l+w<r-x and 0<t<t+h<b-y and cv2.contourArea(contour)>.55*w*h):
            continue
        cx,cy=x+l+w//2,y+t+h//2
        if not any(abs(cx-a)<low//5 and abs(cy-d)<low//5 for a,d in found):
            found.append((cx,cy))
    return found


def _portrait(frame,x,y):
    """头像中央 61×62 和独立的倒计时外圈。空圆、纯色底和只剩一条边的圆都不能作首单锚点。"""
    move=(x-98,y-269)
    face=loc.area(frame,(68,238,129,300),move)
    ring=loc.area(frame,(47,218,150,321),move)
    if face is None or ring is None or face.std()<16:
        return False
    gray=cv2.cvtColor(ring,cv2.COLOR_BGR2GRAY)
    edge=cv2.Canny(gray,44,116)
    # 统计同一个半径的弧线，不能让背景纹理随意拼成头像。半径来自整圆检测的 52～101 直径。
    yy,xx=np.ogrid[-51:52,-51:52]
    radius=np.rint(np.hypot(xx,yy)).astype(np.uint8)
    counts=np.bincount(radius[edge>0],minlength=73)
    # 允许外圈受倒计时动画遮挡，半径两侧各取一个像素。
    widths=np.convolve(counts,np.ones(3,dtype=int),"same")
    peak=int(np.argmax(widths[26:51]))+26
    if widths[peak]<peak*2:
        return False
    arc=(edge>0)&(radius>=peak-1)&(radius<=peak+1)
    quadrants=(arc[:51,:51],arc[:51,51:],arc[51:,:51],arc[51:,51:])
    inner=edge[22:80,23:79]
    return (sum(np.count_nonzero(q)>=8 for q in quadrants)>=3
            and min(np.count_nonzero(part) for part in (inner[:,:28],inner[:,28:]))>=12)


def _is_stock(frame,image):
    """借已有实物匹配拒绝把货架材料当作顾客。仅作否决，不产生输入或盲选。"""
    from modules.coffee.coffee_recipe import _match,RecipeMoving
    try:
        return _match(frame,image,264) is not None
    except RecipeMoving:
        return False


def _prior_customer(frame,centers,x,y,u,v):
    """上方只剩头像或第一件时也处于换杯中。不得将下面一对完整圆提前当作首位。"""
    # 上一位顾客可能与下一位分开横移。实测到更高的完整头像时，不因两排横差超过 30 而跳单。
    if any(py<y-56 and position.near(px,py,98,269) and _portrait(frame,px,py)
           for px,py in centers):
        return True
    if any(y-158<py<y-56 and (abs(px-x)<30 or abs(px-u)<30) for px,py in centers):
        return True
    # 头像漏检时，两件相邻的圆也相隔约 101。再核左侧是否还有一个顾客头像。
    if x-101>=51:
        if _portrait(frame,x-101,y+3) or _is_stock(frame,frame[y-29:y+29,x-28:x+28]):
            return True
    if y-56<=269-position.RADIUS:
        return False
    # 完整圆未检出时，只有上方同排头像和第一件实物也分别具备证据才构成遮挡。
    # 不用背景标准差单独否决订单。按顾客中心和实物中心的真实相对位置检验。
    top=max(269-position.RADIUS,y-158)
    # 相距不足一个头像直径的候选会同时吃到当前顾客的上沿和豆袋顶端。
    # 上面实测到的独立双环仍可阻断换人。缺环时只在两张头像不重合的高度查找。
    for py in range(top,y-2*43+1,8):
        if _portrait(frame,x,py):
            item=loc.area(frame,(172,237,228,295),(u-200,py+v-y-266))
            if item is not None and item.std()>=16 and _is_stock(frame,item):
                return True
    return False


def _open_order(frame):
    """首件材料会遮住圆框顶部。找顾客倒计时环，再以相邻材料的下弧或同帧豆架原图核实首格。"""
    # 1080p 首排实测头像约 (100,266)，客人进队时整张订单会浮动。第二排也参与排歧。
    left,top,right,bottom=position.expand((40,208,370,327))
    gray=cv2.cvtColor(frame[top:bottom,left:right],cv2.COLOR_BGR2GRAY)
    rings=cv2.HoughCircles(gray,cv2.HOUGH_GRADIENT,1,55,param1=116,param2=27,
                           minRadius=43,maxRadius=51)
    if rings is None:
        return None
    candidates=[]
    for a,b,_ in np.rint(rings[0]).astype(int).tolist():
        x,y=left+a,top+b
        if not position.near(x,y,98,269) or not _portrait(frame,x,y):
            continue
        # 材料与头像中心间距实测 101，头像右侧还须看到独立的实物，不能只凭头像选料。
        # 与 _portrait 的头像基准一致。不能把 y=269+150 换算成 +153 再拒绝。
        move=(x-98,y-269)
        if not position.shift((68,237,541,300),*move):
            continue
        tile=loc.area(frame,(172,237,228,295),move)
        if tile is None or tile.std()<16:
            continue
        circle=loc.area(frame,(151,222,250,321),move)
        if circle is None:
            continue
        # 分别看左下与右下边缘，不能要求被豆袋、杯子遮住的上半圆闭合。
        edge=cv2.Canny(cv2.cvtColor(circle,cv2.COLOR_BGR2GRAY),42,110)
        angles=np.linspace(.12,np.pi-.12,60)
        radii=np.arange(35,47)[:,None]
        xx=np.rint(49+np.cos(angles)*radii).astype(int)
        yy=np.rint(49+np.sin(angles)*radii).astype(int)
        arc=np.any(edge[yy,xx]>0,axis=0)
        if min(arc[:30].sum(),arc[30:].sum())<14 and not _is_stock(frame,tile):
            continue
        candidates.append((x,y))
    if not candidates:
        return None
    x,y=min(candidates,key=lambda p:(p[1],p[0]))
    if len([a for a,b in candidates if b-y<=13])!=1:
        return None
    # 未形成完整材料对时也检查更上方独立的头像环，不能跳过刚要离队的首客。
    prior=[(left+a,top+b) for a,b,_ in np.rint(rings[0]).astype(int).tolist()
           if top+b<y-56 and position.near(left+a,top+b,98,269) and _portrait(frame,left+a,top+b)]
    if prior or _prior_customer(frame,candidates,x,y,x+101,y):
        return None
    return x-98,y-269


@loc.memo_frame
def order_move(frame):
    """先定位最上排顾客和第一件实物，再决定订单条位移。无锚点时原位同样不提供许可。"""
    centers=_circles(frame,(40,208,370,327),52,101)
    pairs=[]
    for x,y in centers:
        if not position.near(x,y,98,269):
            continue
        for u,v in centers:
            if 90<=u-x<=113 and abs(y-v)<=13:
                pairs.append((x,y,u,v))
    if not pairs:
        return _open_order(frame)
    first_y=min(p[1] for p in pairs)
    row=[p for p in pairs if p[1]-first_y<=13]
    left=min(p[0] for p in row)
    row=[p for p in row if p[0]-left<45]
    if len(row)!=1:
        return None
    x,y,u,v=row[0]
    # 头像与实物间距有圆心抖动。优先用首件，端点仅以已实测到的同排头像为整条锚点。
    move=(u-200,v-266) if position.near(u,v,200,266) else (x-98,y-269)
    if not position.shift((68,237,541,300),*move):
        return None
    first=loc.area(frame,(172,237,228,295),move)
    if (first is None or first.std()<16 or not _portrait(frame,x,y)
            or _prior_customer(frame,centers,x,y,u,v)):
        return None
    return move


def order(frame,box):
    return loc.area(frame,box,order_move(frame))


def slot(frame,index):
    x=200+101*index
    return order(frame,(x-28,237,x+28,295))


def _dark_rail(gray,x,y):
    """反光会截断竖槽的外边。用多行成对的内边恢复槽心，保留中间被打发区遮住的行距。"""
    # 第七关 1080p 实拍，槽内约 38×520，亮区与指针合计遮挡约一百行。
    # 只统计两边都未被裁切的完整暗段，不要求每行颜色相同或两边连续。
    marks=np.diff(np.pad((gray<40).astype(np.int8),((0,0),(1,1))),axis=1)
    rows,left=np.where(marks==1)
    right=np.where(marks==-1)[1]
    keep=(left>0)&(right<gray.shape[1])&(right-left>=29)&(right-left<=45)
    centers=(left[keep]+right[keep])//2
    if centers.size<220:
        return None
    counts=np.bincount(centers,minlength=gray.shape[1])
    votes=np.convolve(counts,np.ones(5,dtype=int),mode="same")
    best=int(votes.argmax())
    if votes[best]<220 or np.any(votes[np.abs(np.arange(len(votes))-best)>8]>=220):
        return None
    aligned=np.abs(centers-best)<=2
    levels=rows[keep][aligned]
    # 两端各取一小组行，抵抗背景恰好出现的孤立同宽色块。
    top,bottom=int(levels[6]),int(levels[-7])
    if not 449<=bottom-top<=536:
        return None
    cx=x+int(np.median(centers[aligned]))
    cy=y+(top+bottom)//2
    return (cx-1279,cy-537) if position.near(cx,cy,1279,537) else None


@loc.memo_frame
def rail(frame):
    """先按长边定位，遇到反光或背景连边时复用同帧槽内形状。"""
    # 竖槽最大 570 高，给上下端各留半槽、闭运算核半长和梯度边距。
    x,y,r,b=position.expand((1249,235,1310,839))
    gray=cv2.cvtColor(frame[y:b,x:r],cv2.COLOR_BGR2GRAY)
    edges=np.abs(cv2.Sobel(gray,cv2.CV_16S,1,0,ksize=3))>95
    joined=cv2.morphologyEx(edges.astype(np.uint8),cv2.MORPH_CLOSE,np.ones((27,1),np.uint8))
    lengths=cv2.morphologyEx(joined,cv2.MORPH_OPEN,np.ones((335,1),np.uint8))
    _,_,stats,_=cv2.connectedComponentsWithStats(lengths,connectivity=8)
    lines=[(int(l+w//2)+x,int(t)+y,int(h)) for l,t,w,h,area in stats[1:]
           if w<=17 and 390<=h<=570 and t>0 and t+h<b-y]
    centers=[]
    for l,t,h in lines:
        for a,v,k in lines:
            if 22<=a-l<=42 and abs(t-v)<45 and abs(t+h-v-k)<45:
                cx,cy=(a+l)//2,(2*t+2*v+h+k)//4
                if position.near(cx,cy,1279,537):
                    centers.append((cx-1279,cy-537))
    if not centers or np.ptp([u for u,v in centers])>14 or np.ptp([v for u,v in centers])>40:
        return _dark_rail(gray,x,y)
    # 同一竖槽可能有内外描边。合并后取实际成对边中的中位候选，不回填原位。
    middle=np.median(centers,axis=0)
    return min(centers,key=lambda p:abs(p[0]-middle[0])+abs(p[1]-middle[1]))


@loc.memo_frame
def ring(frame):
    marks=[p for p in _circles(frame,(1319,733,1449,863),94,123) if position.near(*p,1384,798)]
    if len(marks)==1:
        return marks[0][0]-1384,marks[0][1]-798
    return rail(frame) if not marks else None


@loc.memo_frame
def _caption(frame):
    """先确认步骤原文，随后只跟踪实际含字的区域，不能把静止的背景当作工序。"""
    boxes=((38,856,160,902),(40,859,110,901))
    rows=vision.words_at(frame,*boxes)
    for row,box in zip(rows,boxes):
        word,score=loc.review_word(frame,box,row,("牛奶打发","布粉"))
        if word in ("牛奶打发","布粉") and loc.readable(score):
            return word,box
        if word=="牛奶打" and vision.page_word(word,score,("牛奶打发",)):
            return "牛奶打发",box
    label=loc.local_text(frame,("牛奶打发","布粉"),(32,842,171,911))
    return (label.text,label.bounds) if label else None


def moved_caption(base,fresh,expected=None):
    """仅用于撤销或保持同一工序，不能据标题授予空格。"""
    source=_caption(base)
    if not source or expected and source[0]!=expected:
        return False
    if vision.same_feature(base,fresh,source[1],.62):
        return True
    other=_caption(fresh)
    return bool(other and other[0]==source[0])
