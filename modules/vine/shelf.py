"""桌边货位的本帧定位。用币种图案确定价签，不能从期望价格选择候选。"""
import math
import re
import threading
import weakref
import cv2
import numpy as np

from modules.control.vision import position, vision
from modules.vine import geometry


_wallet_region=threading.local()


balance_text=vision.decimal_text


def _balance_area(cx,cy,offset):
    """从实测票根右缘起保留整栏。一、二、三位金额共用同一块可见空间。"""
    if offset is None:
        return None
    # 截去客户区外的留白，不截数字笔画。触边笔画仍由 light_number_bounds 拒绝。
    return position.shift((cx-28,max(cy-31,-offset[1]),cx+56,cy+31),*offset)


def _balance_bounds(frame,cx,cy,offset):
    """票根和数字分别定位，取整组笔画，忽略字形中心随位数发生的平移。"""
    area=_balance_area(cx,cy,offset)
    return vision.light_number_bounds(frame,area) if area else None


_NUMBER=r"0|[1-9][0-9]{0,2}"


def _read_numbers(frame,boxes):
    """实测票根或价签旁的数字。先批读 v3，票数不够才按原框补，绝不传入预期金额。"""
    rows=[(balance_text(text),q) for text,q in vision.words_at(frame,*boxes)]
    for i,(text,q) in enumerate(rows):
        # 异值交给原调用方按各自门槛处理。个位余额三票，多位余额两票。
        seen={s for s,p in rows if p>=.44 and s.isdigit()}
        if len(seen)>1:
            break
        strong=[s for s,p in rows if re.fullmatch(_NUMBER,s) and p>=(.44 if len(s)==1 else .65)]
        if strong and len(strong)>=(3 if len(strong[0])==1 else 2):
            break
        if text:
            if not re.fullmatch(_NUMBER,text) or q>=(.44 if len(text)==1 else .65):
                continue
        elif not vision.light_number_bounds(frame,boxes[i]):
            continue
        word,score=vision.ocr_review.reconsider(frame,boxes[i],(text,q),pattern=_NUMBER,minimum=.65)
        word=balance_text(word)
        # 不把同一裁框的两次识别算两票，也不允许缺百位或异值被更高分覆盖。
        if .65<=score<=1 and (not text or word==text) and re.fullmatch(_NUMBER,word):
            rows[i]=word,score
    return tuple(rows)


def number_rows(frame,fields):
    """仅同线程、同一张不可写画面、同组局部框复用。当前帧丢弃后不给下一帧提供数值。"""
    key=tuple(fields)
    if not key:
        return ()
    if frame.flags.writeable:
        return _read_numbers(frame,key)
    memo=getattr(_wallet_region,"numbers",None)
    if memo is None or memo[0]() is not frame:
        memo=_wallet_region.numbers=(weakref.ref(frame),{})
    cache=memo[1]
    if key not in cache:
        if len(cache)>=24:
            cache.clear()
        cache[key]=_read_numbers(frame,key)
    return cache[key]


def repeated_number(frame,boxes):
    """普通读数字漏读时，将每个完整数字框在水平方向排三次，再拆回相同的实读数。
    同一裁剪只算一票。两种裁框必须独立支持同一数字，不能用历史金额或商品表选答案。
    """
    areas=list(dict.fromkeys(boxes))
    if not areas or any(not position.shift(rect,0,0) for rect in areas):
        return None
    tiles=[np.hstack([frame[t:b,l:r]]*3) for l,t,r,b in areas]
    rows,_=vision.reader().text_recognizer(tiles)
    if not rows or len(rows)!=len(areas):
        return None
    valid=[]
    for raw,score in rows:
        text=balance_text(raw)
        if score<.60 or not text or len(text)%3:
            continue
        part=text[:len(text)//3]
        if re.fullmatch(r"0|[1-9][0-9]{0,2}",part) and text==part*3:
            valid.append(part)
    return valid[0] if len(valid)>=2 and len(set(valid))==1 else None


def wallet_words(frame,cx,cy,offset,boxes):
    """优先切整栏笔画。大框定位不到完整字形才使用原栏的宽取景，禁止用旧宽度截取首尾。"""
    outline=_balance_bounds(frame,cx,cy,offset)
    if outline:
        l,t,r,b=outline
        fields=vision.digit_crops(frame,outline)
        # 实拍余额 12→9，票根不变，字符中心左移 8。宽框分数 .16～.43，重定位后约 .50。
        rows=number_rows(frame,fields)
        values=[s for s,q in rows if re.fullmatch(r"0|[1-9][0-9]{0,2}",s)
                and q>=(.44 if len(s)==1 else .65)]
        if (len(set(values))>1 or len(values)>=(3 if values and len(values[0])==1 else 2)):
            return rows
        # 旧框必须包含全部已测笔画。若窄框中有不同的完整数值，保留冲突交上层核对。
        boxes=[box for box in boxes if box[0]<=l and box[1]<=t and r<=box[2] and b<=box[3]]
        # 两种裁法可能落到完全相同的矩形，这种情况只能算一票。
        # 保留窄框原始读数，交各自的钱包核对门槛判断是否存在冲突。
        return rows+number_rows(frame,(box for box in boxes if box not in fields))
    return number_rows(frame,boxes)


def _numbers(page,frame,x,y):
    """保留扩区内全部实测数字。不能先按金额范围过滤掉同栏冲突。"""
    box=(x-29,y-24,x+30,y+21)
    def digits(source):
        return [a for a in source.labels if geometry.inside(a,box) and balance_text(a.text).isdigit()]
    hits=digits(page)
    if not hits and frame is not None:
        # 整页漏读余额时，四个货位和钱包原来对同一帧重复检测七次。仅复用本线程同一张
        # 不可写原图、同一范围的检测结果。新帧、牌桌位置和任何可写图都重新定位。
        last=getattr(_wallet_region,"last",None)
        if not frame.flags.writeable and last and last[0]() is frame and last[1]==box:
            hits=last[2]
        else:
            hits=digits(geometry.sections(frame,(box,)))
            if not frame.flags.writeable:
                _wallet_region.last=weakref.ref(frame),box,hits
    return tuple(hits)


def wallet_labels(page,frame,x=364,y=65):
    """返回同一实测票根旁的数字标签。多组或同栏冲突原样返回，供金额调用方拒绝备查。"""
    labels=_numbers(page,frame,x,y)
    if frame is None or not labels:
        return labels
    return _wallet_group(frame,x,y,labels)[0]


def value_label(page,frame,x=364,y=65):
    """只向使用方提供完整且唯一的本栏读数，不从矛盾金额中选预期值。"""
    labels=wallet_labels(page,frame,x,y)
    if len(labels)==1 and re.fullmatch(r"[0-9]{1,3}",balance_text(labels[0].text)):
        return labels[0]
    return None


def red(frame):
    return cv2.subtract(frame[:,:,2],frame[:,:,0])


def _wallet_digits(frame,cx,cy,offset):
    """票根候选旁必须存在成组的完整数字，返回是否可信。此处不提供交易余额或价签。"""
    fields=[position.shift((cx-w,cy-h,cx+w,cy+h),*offset) for w,h in ((24,14),(25,16),(27,18),(26,15))]
    fields=[box for box in fields if box]
    if len(fields)<3:
        return False
    checks=wallet_words(frame,cx,cy,offset,fields)
    readings=[text for text,q in checks if re.fullmatch(r"0|[1-9][0-9]{0,2}",text)
              and q>=(.44 if len(text)==1 else .55)]
    # 这里只给票根消歧。实拍 30 的四框均读对、两框约 .67、两框约 .51，
    # 原数字宽度规则仍由 market.money 独立决定，不在定位时抢先拒绝同一值。
    if len(set(readings))!=1:
        return False
    return len(readings)>=(3 if len(readings[0])==1 else 2)


def _wallet_group(frame,cx,cy,labels,*,digits_only=False):
    """四格核价与钱包共用本帧的票根消歧；实测框参与键值，不能只比文字及中心。"""
    if frame.flags.writeable:
        return _locate_wallet(frame,cx,cy,labels,digits_only=digits_only)
    memo=getattr(_wallet_region,"groups",None)
    if memo is None or memo[0]() is not frame:
        memo=_wallet_region.groups=(weakref.ref(frame),{})
    cache=memo[1]
    # Label 的相等判断不含 bounds、sample。只复用同一批标签对象，过滤后的页也可命中。
    key=(cx,cy,digits_only,tuple(map(id,labels)))
    if key not in cache:
        if len(cache)>=8:
            cache.clear()
        # 留住本帧的原标签，防止筛掉相邻栏后其对象编号被别的局部读数复用。
        cache[key]=(labels,_locate_wallet(frame,cx,cy,labels,digits_only=digits_only))
    return cache[key][1]


def _locate_wallet(frame,cx,cy,labels,*,digits_only=False):
    """在同一图上按完整币形及同排金额消歧。不读取预期余额。"""
    # 票根宽可达 34 像素，端点处为形态闭运算留出完整边缘，中心仍核各轴 ±150。
    l,t,r,b=position.expand((cx-65,cy-19,cx-27,cy+19))
    mask=red(frame[t:b,l:r])>27
    shapes=cv2.morphologyEx(mask.astype(np.uint8),cv2.MORPH_CLOSE,np.ones((3,3),np.uint8))
    offsets=[]
    separate=[]
    for x,y,w,h,n in cv2.connectedComponentsWithStats(shapes)[2][1:]:
        if 19<=w<=34 and 17<=h<=33 and n>=205:
            offset=int(l+x+w//2-(cx-46)),int(t+y+h//2-cy)
            if not (position.near(*offset,0,0) and position.shift((cx-62,cy-16,cx+25,cy+16),*offset)):
                continue
            area=_balance_area(cx,cy,offset)
            if area and (not labels or any(area[0]<=a.x<area[2] and area[1]<=a.y<area[3] for a in labels)):
                offsets.append(offset)
            elif area and _balance_bounds(frame,cx,cy,offset):
                separate.append(offset)
    # 扩区内可能只读到了相邻栏的数字。先用实际完整笔画与同排票根消歧，两组都成立则不取任一。
    if separate:
        verified=[p for p in separate if _wallet_digits(frame,cx,cy,p)]
        if verified:
            if len(verified)!=1 or offsets:
                return labels,None
            l,t,r,b=_balance_area(cx,cy,verified[0])
            # 字框擦过钱包栏边缘可能是漏掉的前导位，不丢掉该冲突。
            if any(a.bounds and min(a.bounds[2],r)>max(a.bounds[0],l)
                   and min(a.bounds[3],b)>max(a.bounds[1],t) for a in labels):
                return labels,None
            return (),verified[0]
        if not offsets:
            return labels,None
    if len(offsets)>1:
        # Ⅰ首店的左上装饰也是红色，距真票根 149 像素。保留整个公共搜索区，
        # 按每个候选右侧的同排金额消歧。仍有两组有效余额时不能任取一个。
        marked=[delta for delta in offsets if _balance_bounds(frame,cx,cy,delta)]
        offsets=marked if len(marked)==1 else [delta for delta in offsets if _wallet_digits(frame,cx,cy,delta)]
        if len(offsets)!=1:
            return labels,None
    if not offsets:
        return labels,geometry.delta(labels[0],cx,cy) if digits_only and len(labels)==1 else None
    offset=offsets[0]
    if len(labels)>1:
        # 独立笔画与同排票根必须同时成立。邻栏可排除，同一栏的两个读数仍作为冲突返回。
        l,t,r,b=_balance_area(cx,cy,offset)
        group=tuple(a for a in labels if l<=a.x<r and t<=a.y<b)
        if len(group)!=1 or not _wallet_digits(frame,cx,cy,offset):
            return labels,None
        labels=group
    return labels,offset


def income_flash(frame,*,fading=False):
    """商店出售后的正数浮字。只决定是否稍等新画面，绝不从颜色推算到账或改变线索。"""
    # 出售后一瞬间，票根右侧原白色余额会整栏换成金色的「+3」「+4」。
    # 跟随本帧红票根，不以旧金额的宽度或固定位置截取。普通白字和混合画面交回实际读数。
    _,offset=_wallet_group(frame,364,65,())
    area=_balance_area(364,65,offset)
    if area is None:
        return False
    l,t,r,b=area
    blue,green,red=cv2.split(frame[t:b,l:r].astype(np.int16))
    gold=(red>140)&(green>110)&(red-blue>32)&(green-blue>16)
    white=(blue>140)&(green>140)&(red>140)&(np.abs(red-blue)<23)
    if np.count_nonzero(gold)>max(7,2*np.count_nonzero(white)):
        return True
    # 出售时「+2」会先变暗，白色总额才淡入。只在刚见过本次浮字时等数字恢复，
    # 不把浮字读成余额，也不为普通商店读数增加条件。
    return fading and vision.light_number_bounds(frame,area) is None


def wallet_offset(page,frame,*,center=(364,65),require_ticket=False):
    """优先定位真实票根。仅在没有票根候选且不要求币种时，才可沿用唯一数字的中心。"""
    cx,cy=center
    labels=_numbers(page,frame,cx,cy)
    labels,offset=_wallet_group(frame,cx,cy,labels,digits_only=not require_ticket)
    if len(labels)>1 or labels and not re.fullmatch(r"[0-9]{1,3}",balance_text(labels[0].text)):
        return None
    return offset


def wallet(frame,offset,balance):
    """用本帧完整余额与单价拼读。个位数位于多位数左半边，不把右侧空白拼进数字。"""
    bounds=_balance_bounds(frame,364,65,offset)
    if bounds:
        l,t,r,b=bounds
        x,y=(l+r)//2,(t+b)//2
        # 与单价同高，水平按完整笔画宽度保留空白，个位与多位数均可左右移动。
        half=max(10 if balance<10 else 15 if balance<100 else 23,(r-l+1)//2+3)
        # 拼读的单价图高 28，余额字形偏高或靠近客户区顶边时不能回退到会裁掉首尾的旧窄框。
        top,bottom=max(0,min(y-14,t-2)),min(frame.shape[0],max(y+14,b+2))
        if not (0<=x-half<x+half<=frame.shape[1] and top<=t<b<=bottom):
            return None
        tile=frame[top:bottom,x-half:x+half]
        return tile if bottom-top==28 else cv2.resize(tile,(max(1,round(tile.shape[1]*28/(bottom-top))),28))
    return geometry.crop(frame,(349,51,379,79) if balance<100 else (339,51,389,79),offset)


def coin(frame,offset):
    tile=geometry.crop(frame,(302,49,335,81),offset)
    return red(tile) if tile is not None else None


def nominal(slot):
    if type(slot) is not int or not 0<=slot<=3:
        raise ValueError("桌边服务只有四个货位")
    return slot%2*540,slot//2*222


def _signs(page,col):
    """同列两个购买区相距 222，按从上到下的实际归属分配，只有一行且间距有歧义时不猜。"""
    items=[]
    for a in page.labels:
        if a.text=="暂无道具":
            x,y=695,453
        elif re.fullmatch(r"(?:[0-9]{1,3}[一|I/丨.·◆◇]?)?购买",balance_text(a.text)):
            # 合并价签的文字中心不代表按钮，稍后使用独立票根或局部“购买”校准。
            x,y=(892 if a.text=="购买" else 873),477
        else:
            continue
        dx,dy=a.x-x-col*540,a.y-y
        # 合并标价多一位会改变整行中心。只将它作为找票根的线索，最终位置仍须由完整图案独立核准。
        merged=a.text not in ("购买","暂无道具") and a.bounds
        candidates=[i for i in (0,1) if position.near(dx,dy-222*i,0,0)
                    or merged and position.inside(a.x,a.y,(820+col*540,477+i*222,892+col*540,477+i*222))]
        if candidates:
            items.append((dy,dx,a,candidates))
    return sorted(items,key=lambda v:v[0])


def _buy_area(label,dx,dy):
    """整格由实测票根定位。独立购买文字须在本格数字栏右边，不能跨到相邻格或压在数字上。"""
    if not label or label.text!="购买" or not label.bounds:
        return False
    # 与 market.price 的 820..854 数字栏、grid 的 443..966、282..502 实物格子配套。
    return (854+dx<label.x<966+dx and 282+dy<=label.y<502+dy
            and geometry.at_target(label,label.x,label.y))


def _linked(label,x,y,dx,dy,sx):
    """文字坐标和票根坐标均已从左上格换算。合并价签仍需处于同一行。"""
    if label and label.text=="购买" and label.bounds:
        return _buy_area(label,sx+dx,dy)
    return abs(x-dx)<=75 and abs(y-dy)<=25


def _row_ticket(channel,template,sx,sy,dx,dy,label):
    """已按列核过的实物文字反找同格票根。仅在本格可行票根范围里消歧。"""
    x,y=815+sx+dx,477+dy
    if label.text=="购买":
        # 票根基准 (815,477)。由上面的物理格反求票根中心，交回原格全局搜索带取交集。
        left,right=label.x-(966-815)+1,label.x-(854-815)-1
        top,bottom=label.y-(502-477)+1,label.y+(477-282)
    else:
        # 合并价签整行包含价钱，不能把另一行的票根拿来核它的单价。
        left,right,top,bottom=x-75,x+75,y-25,y+25
    d=position.RADIUS
    left,right=max(left,815+sx-d),min(right,815+sx+d)
    top,bottom=max(top,477+sy-d),min(bottom,477+sy+d)
    if left>right or top>bottom:
        return None
    # 票根模板 21×20，左右上下各留足半个模板，端点也要能找到整个图案。
    l,t=left-10,top-10
    area=channel[t:bottom+10,l:right+11]
    hit=position.find_template(area,(0,0,area.shape[1],area.shape[0]),template,min_score=.78)
    if not hit:
        return None
    tx,ty=l+hit[0],t+hit[1]
    if not position.near(tx,ty,815+sx,477+sy):
        return None
    return tx-815-sx,ty-477-sy


def printed_price(frame,text,x,y):
    """只分离同一价签中被读成末尾 1 的竖线。缺图、有第二位数字或分隔不明时保留原读数。"""
    text=balance_text(text)
    match=re.match(r"[0-9]+",text)
    if not match:
        return None
    value=int(match[0])
    # “11｜购买”整行被合并成“111购买”。原价是两位数时同样可能附带一条竖线。
    # 这里只给整行一个待核数值。交易还必须通过独立数字栏（或两个方向拼读）、币种与本格商品价。
    joined=re.fullmatch(r"(1[0-3])1购买",text)
    if joined:
        return int(joined[1])
    # “4丨”也可能独立成一个数字框，购买两字另在右边。
    # 第9回合同一格为 6｜购买，整行把竖线拆成两个 1。合法两位数仍由上面保留。
    single=re.fullmatch(r"([2-9])1{1,2}(?:购买)?",text)
    if not single:
        return value
    # 红蔷薇实拍“3｜购买”整行曾读为“31购买”。票根右侧为单个约 8×14 的数字，
    # 再向右有一条约 1 至 2 列宽、20 行高的分隔线。只读同一格内实际连通笔画。
    if not (15<=x<=frame.shape[1]-37 and 14<=y<=frame.shape[0]-15):
        return value
    tag=frame[y-14:y+15,x-15:x+37]
    if tag.shape[:2]!=(29,52):
        return value
    gray=cv2.cvtColor(tag,cv2.COLOR_BGR2GRAY)
    parts=cv2.connectedComponentsWithStats(np.uint8(gray>114))[2][1:].tolist()
    bars=[a for a,b,w,h,n in parts if 31<=a<=43 and w<=3 and 17<=h<=23 and n>=17]
    digits=[(a,w) for a,b,w,h,n in parts if 2<=a<30 and h>=9 and n>=10]
    if len(bars)==len(digits)==1:
        a,w=digits[0]
        if 4<=w<=12 and a+w<=30 and bars[0]-(a+w)>=10:
            return int(single[1])
    return value


def _same_sign(first,second,frame):
    """同帧整页与局部识别同一行的“购买”和“4一购买”。只合并实测重叠且无价格冲突者。"""
    if first.same_detection(second) or second.same_detection(first):
        return True
    if (not first.bounds or not second.bounds or not first.text.endswith("购买")
            or not second.text.endswith("购买")):
        return False
    # 合并行的右端与本格数字中心实测相隔约 79。真正核价时还会按独立票根重定位一次。
    prices={printed_price(frame,a.text,a.bounds[2]-79,a.y) for a in (first,second) if a.text!="购买"}
    if len(prices)>1:
        return False
    l,t,r,b=first.bounds
    x,y,u,v=second.bounds
    # 两个框都要覆盖较短文本的一半以上。上下两行、同价邻格以及空格文字都不会并到一起。
    return (2*(min(r,u)-max(l,x))>min(r-l,u-x)
            and 2*(min(b,v)-max(t,y))>min(b-t,v-y))


def empty_word(frame,dx,dy):
    """对已定位格子的暗色售空字做局部补读。只有明确的四字空格标记才算空，不靠缺字判断。"""
    # grid 返回的是相对左上格的位置，包含列距 540 和行距 222。只有格子自身的漂移受 ±150 约束。
    if not any(position.near(dx,dy,*nominal(slot)) for slot in range(4)):
        return False
    x,y=695+dx,453+dy
    # 空格后面有角色动作，图案会动。用左右留白不同的两幅原文和局部提亮对照。
    tiles=[]
    boxes=[]
    for width,height in ((39,12),(44,14),(49,16)):
        tile=geometry.crop(frame,(x-width,y-height,x+width,y+height),(0,0))
        if tile is None:
            return False
        gray=cv2.cvtColor(tile,cv2.COLOR_BGR2GRAY)
        if gray.std()<2:
            continue
        boxes.append((x-width,y-height,x+width,y+height))
        light=cv2.normalize(gray,None,0,255,cv2.NORM_MINMAX)
        tiles.extend((tile,cv2.cvtColor(light,cv2.COLOR_GRAY2BGR)))
    if not tiles:
        return False
    words,_=vision.reader().text_recognizer(tiles)
    if words is None or len(words)!=len(tiles):
        return False
    if any(text.strip()=="暂无道具" and vision.PAGE_SCORE<score<=1 for text,score in words):
        return True
    # 提亮图只作线索，补读必须用当前画面中的原格。没有售空字形的透景不逐框调用模型。
    for i,box in enumerate(boxes):
        pair=words[2*i:2*i+2]
        if not any("暂无" in t or "无道具" in t or t.strip()=="道具" for t,_ in pair):
            continue
        word,q=vision.ocr_review.reconsider(frame,box,pair[0],names=("暂无道具",),
                                           minimum=math.nextafter(vision.PAGE_SCORE,1.))
        if word=="暂无道具" and vision.PAGE_SCORE<q<=1:
            return True
    return False


def _empty_places(page,frame,places):
    """已有本帧实测行列，按邻格相对位移补找缺格。相邻同名字样不作为本格的证据。"""
    offsets=[]
    for slot,place in enumerate(places):
        if place is not None:
            sx,sy=nominal(slot)
            offsets.append((place[0]-sx,place[1]-sy))
    if not offsets:
        return
    for slot,place in enumerate(places):
        if place is not None:
            continue
        sx,sy=nominal(slot)
        # grid 已按各轴 150 搜索。缺的是低对比度字样时，回到同帧其它货位测得的实际行列。
        for ox,oy in dict.fromkeys(offsets):
            dx,dy=sx+ox,sy+oy
            if not position.shift((443+sx,282+sy,966+sx,502+sy),ox,oy):
                continue
            # 邻列的位移只能建议采样位置。两行搜索带有交集，不能把本列已确认的同一格算两次。
            other=places[slot^2]
            if other and ((dy-other[1] if sy else other[1]-dy)<=0
                          or position.near(dx,dy,*nominal(slot^2)) and position.near(*other,sx,sy)):
                continue
            if other is None and position.near(dx,dy,*nominal(slot^2)):
                # 本列两格都缺失又位于重叠带时，按邻列实测的上下两行消歧，等距不猜。
                peer,opposite=places[slot^1],places[slot^3]
                if not peer or not opposite or abs(dy-peer[1])>=abs(dy-opposite[1]):
                    continue
            if any(_buy_area(t,dx,dy) or "购买" in t.text and abs(t.x-873-dx)<=75 and abs(t.y-477-dy)<=25
                   for t in page.labels):
                continue
            if empty_word(frame,dx,dy):
                places[slot]=(dx,dy)
                break


def grid(page,frame):
    """同一页核价、确认售空和重找按钮共用四格。悬停、成交和刷新后的新图必须重新定位。"""
    if frame.flags.writeable:
        return _locate_grid(page,frame)
    memo=getattr(_wallet_region,"grid",None)
    if memo and memo[0]() is frame and memo[1] is page:
        return memo[2]
    places=_locate_grid(page,frame)
    _wallet_region.grid=weakref.ref(frame),page,places
    return places


def _locate_grid(page,frame):
    """返回四个货位各自相对于左上原点的偏移。空位也要看到“暂无道具”，相邻同名不能借位。"""
    out=[None]*4
    wallet=coin(frame,wallet_offset(page,frame))
    channel=red(frame)
    for col in (0,1):
        entries=_signs(page,col)
        if len(entries)<2:
            x=col*540
            local=geometry.sections(frame,((634+x,420,950+x,726),))
            for entry in _signs(local,col):
                if not any(_same_sign(a,entry[2],frame) for _,_,a,_ in entries):
                    entries.append(entry)
            entries.sort(key=lambda v:v[0])
        # 整页和局部都漏“购买”时，用本帧钱包票根补定位；落在上下两行交集的孤立票据不能定行。
        tickets=[]
        template=None
        if wallet is not None and wallet.std()>=12:
            template=cv2.resize(wallet,(21,20))
            for row in (0,1):
                sx,sy=col*540,row*222
                box=(805+sx,467+sy,826+sx,487+sy)
                hit=position.find_template(channel,box,template,min_score=.78)
                if not hit:
                    continue
                dx,dy=hit[0]-815-sx,hit[1]-477
                rows=[k for k in (0,1) if position.near(dx,dy-222*k,0,0)]
                if row not in rows or (dx,dy) in tickets:
                    continue
                tickets.append((dx,dy))
                if not any(set(rows).intersection(possible) and _linked(a,x,y,dx,dy,sx)
                           for y,x,a,possible in entries):
                    entries.append((dy,dx,None,rows))
        entries.sort(key=lambda v:v[0])
        # 上下格距 222。两个实测标志须能按序唯一配列，互换后也可行时不凭中心差猜行。
        if len(entries)>2 or len(entries)==2 and (
                0 not in entries[0][3] or 1 not in entries[1][3]
                or 1 in entries[0][3] and 0 in entries[1][3]):
            continue
        for index,(dy,dx,label,rows) in enumerate(entries):
            row=index if len(entries)==2 else rows[0] if len(rows)==1 else None
            if row not in rows:
                continue
            sx,sy=col*540,row*222
            shift=dx,dy-sy
            if label is None or label.text!="暂无道具":
                related=[(x,y-sy) for x,y in tickets if position.near(x,y-sy,0,0)
                         and _linked(label,dx,dy,x,y,sx)]
                if len(related)>1:
                    continue
                if related:
                    shift=related[0]
                elif label is not None and template is not None and label.bounds:
                    # 同图票根在两行的搜索带重叠时会被全局排重。按已经分清的本行再找一次，
                    # 包括独立“购买”框轻微抖动的情况。单个标记只有自身行唯一时才有归属。
                    anchored=(len(rows)==1 or len(entries)==2 and all(
                        mark and mark.bounds and n in allowed for n,(_,_,mark,allowed) in enumerate(entries)))
                    aligned=_row_ticket(channel,template,sx,sy,dx,dy,label) if anchored else None
                    if aligned is not None:
                        shift=aligned
                    elif label.text!="购买":
                        continue
                elif label is None or label.text!="购买":
                    continue
                # 以本格票根定位。实际单价和币种由普通局或教学入口分别核实。
            if position.shift((443+sx,282+sy,966+sx,502+sy),*shift):
                out[col+row*2]=(sx+shift[0],sy+shift[1])
        # 两枚文字不可借同一票根配出两格。相对价签重定位后也要按实际上下顺序检查归属。
        upper,lower=out[col],out[col+2]
        if upper and lower and (upper[1]>=lower[1] or (
                position.near(*upper,*nominal(col+2)) and position.near(*lower,*nominal(col)))):
            out[col]=out[col+2]=None
    if None in out:
        _empty_places(page,frame,out)
    return tuple(out)


def change(page,frame):
    """先找实测文字，缺字时由左下实际票根反查同一按钮，核对完整文字及边缘。"""
    area=(715,943,784,992)
    label=geometry.locate(page,frame,("更换",),area,minimum=.60)
    if label and label.bounds:
        return label
    if frame is None or sum(a.text=="更换" and geometry.inside(a,area) for a in page.labels)>1:
        return None
    badge=coin(frame,wallet_offset(page,frame))
    if badge is None or badge.std()<12:
        return None
    hit=position.find_template(red(frame),(585,953,613,981),cv2.resize(badge,(28,28)),min_score=.78)
    if not hit:
        return None
    # 实测更换文字在同排局内票根右侧约 150 像素。按实际笔画定位，不借相邻的下一回合。
    ox,oy=hit[0]-599,hit[1]-967
    # 票根和更换键各取自己的实测位置。底边允许裁掉搜索留白，触边笔画由亮字检测拒绝。
    search=position.shift((area[0],area[1],area[2],min(area[3],position.HEIGHT-oy)),ox,oy)
    ink=vision.light_number_bounds(frame,search,floor=120) if search else None
    if not ink:
        return None
    boxes=vision.digit_crops(frame,ink,margins=((4,4),(6,6),(8,7)))
    words=vision.words_at(frame,*boxes) if boxes else []
    quality=max((q for t,q in words if t.strip()=="更换"),default=0)
    if quality<.60:
        for box,(text,q) in zip(boxes,words):
            if text not in ("","更","换","更换"):
                continue
            word,score=vision.ocr_review.reconsider(frame,box,(text,q),names=("更换",),minimum=.60)
            if word=="更换" and .60<=score<=1:
                quality=score
                break
    if quality<.60:
        return None
    l,t,r,b=ink
    return vision.Label("更换",(l+r)//2,(t+b)//2,quality,bounds=ink)


def _purchase_control(page,place,*,frame=None,slot=None,places=None):
    """票根定货格，购买两字独立定位。实测文字移动后，输入内区随它移动，不沿用旧中心。"""
    target=purchase_target(place)
    if not target:
        return None
    dx,dy=place
    x,y=target.x,target.y
    slots=[i for i in range(4) if (slot is None or slot==i) and position.near(dx,dy,*nominal(i))]
    def belongs(a,i):
        sx,sy=nominal(i)
        return position.near(a.x,a.y,892+sx,477+sy)
    def buttons(source):
        return [a for a in source.labels if _buy_area(a,dx,dy)]
    labels=buttons(page)
    if not labels and frame is not None:
        # 全列已在 grid 完整搜索，这里补同一实物格内漏掉的笔画，留足左右文字边界。
        labels=buttons(vision.sections(frame,((820+dx,256+dy,1000+dx,528+dy),)))
    if len(labels)>1 or not slots:
        return None
    if not labels:
        # 价签合并或悬停遮字时没有独立边界，沿用已核价票根的原安全区。
        # 另一枚独立按钮实测框擦过旧点时，不允许把它当作漏字。
        if any(a.text=="购买" and a.bounds and geometry.at_target(a,x,y) for a in page.labels):
            return None
        return target
    label=labels[0]
    if not any(belongs(label,i) for i in slots):
        return None
    if places is not None and any(i!=slot and p and belongs(label,i) and _buy_area(label,*p)
                                  for i,p in enumerate(places)):
        return None
    if not geometry.at_target(label,x,y):
        # 只有实测完整购买原文能独立移动实际落点，不能扩大旧票根的可点范围。
        if not vision.literal_score(label.text,label.confidence):
            return None
        x,y=label.x,label.y
    a,c,u,v=label.bounds
    l,t,r,b=max(x-27,a,855+dx),max(y-11,c,282+dy),min(x+25,u,966+dx),min(y+11,v,502+dy)
    if not (l<=x<r and t<=y<b):
        return None
    return vision.Label("购买",x,y,label.confidence,bounds=label.bounds,sample=(l,t,r,b))


def purchase_text(page,frame,place):
    """教学需要独立的实测文字边界。合并价签由本帧双框原文核实，临按仍须重算同一点。"""
    target=_purchase_control(page,place,frame=frame)
    if not target:
        return None
    return vision.Label("购买",target.x,target.y,target.confidence,
                        bounds=target.sample if target.bounds else None)


def purchase_target(place):
    """已核实该商品和票根才可调用。返回相对货位的落点，不依赖光标下的购买二字。"""
    if not place:
        return None
    dx,dy=place
    # 1920×1080 实拍左上格的红票根中心 (815,477)，购买区中央约 (892,477)。
    # 右列和下行已由 grid 换算到当前帧，其他分辨率由公共控制器映射。
    x,y=815+dx+77,477+dy
    if not (27<=x<position.WIDTH-25 and 11<=y<position.HEIGHT-11):
        return None
    # sample 仅标记当前格按钮内部安全区域，不充当 OCR 检出的文字边界。
    return vision.Label("购买",x,y,sample=(x-27,y-11,x+25,y+11))


def at_purchase(target,point):
    """临按仍须落在本帧同格价签的按钮内部，移出后按新位置重新计算。"""
    if not target or not target.sample:
        return False
    l,t,r,b=target.sample
    return l<=point[0]<r and t<=point[1]<b


def button(page,frame,item,*,places=None):
    """由已核实的格号和价签重新定位，结果只供同一帧临按复核。"""
    if item is None:
        return change(page,frame)
    if places is None:
        places=grid(page,frame)
    return _purchase_control(page,places[item.slot],frame=frame,slot=item.slot,places=places)
