"""历练的局部判据。查找范围由 position 统一决定，实际字框、行列归属和冲突由调用页核实。"""
import math
import re

from modules.control.vision import position, vision


# 公共补读和数值帮助函数使用含下界的 minimum。普通字需严格大于页面分界。
PAGE_MINIMUM=math.nextafter(vision.PAGE_SCORE,1.)


def regions(frame,*boxes,base=None):
    """传入基准区域，扩展一次后在原图取实测文字。保留完整坐标、重复检测与遮挡检查。"""
    return vision.sections(frame,tuple(position.expand(box) for box in boxes),base).safe()


def other_gate_action(page):
    """只判断沙漏交互栏里的调查或宝箱。左侧追踪任务也写着「调查」，不属于 F 选项。"""
    # 1080p 的 F 行约在 (1100,564)，包含相邻行，向四边再按全局容差扩展一次。
    return any(("调查" in t.text or "宝箱" in t.text) and position.inside(t.x,t.y,(905,455,1540,705))
               for t in page.labels)


def unique(page,names,box,*,minimum=.65):
    """扩大区内只有一个完整同名目标才返回。低分重名也参与排除。"""
    matches=[t for t in page.labels if t.text in names and position.inside(t.x,t.y,box)]
    if len(matches)==1 and matches[0].confidence>=minimum:
        return matches[0]
    return None


def measured(label):
    """固定采样中心不能当实测落点。完整检测框不得贴住客户区边缘。"""
    if not label or label.bounds is None:
        return False
    l,t,r,b=label.bounds
    return bool(0<l<=label.x<r<1920 and 0<t<=label.y<b<1080)


def ordinary(item):
    """普通关名、说明与导航控件须有实测字框。原文、同行及交叉证据分别由调用处核对。"""
    return measured(item) and vision.PAGE_SCORE<item.confidence<=1


def caption_pair(title,caption):
    """沙漏名与下方分类须同列。实测行心差约 29～52，按字高和两行横向交叠核对。"""
    if not measured(title) or not measured(caption):
        return False
    l,t,r,b=title.bounds
    x,y,u,v=caption.bounds
    height=max(b-t,v-y)
    return (max(l,x)<min(r,u) and title.y<y and caption.y>b-height*.25
            and y-b<=max(52,height*2))


def page_label(page,names,box,*,frame=None):
    """仅用于普通原文。先排除重复，再看实测框。漏检时重定位，弱字只补同一处。"""
    hits=[t for t in page.labels if t.text in names and position.inside(t.x,t.y,box)] if page else []
    if len(hits)>1:
        return None
    if hits and ordinary(hits[0]):
        return hits[0]
    if frame is None:
        return None
    if not hits or not measured(hits[0]):
        hits=[t for t in vision.measured_labels(frame,box) if t.text in names]
        if len(hits)!=1 or not measured(hits[0]):
            return None
        l,t,r,b=vision.text_area(box)
        x,y,u,v=hits[0].bounds
        if x<=l or y<=t or u>=r or v>=b:
            return None
    item=hits[0]
    if not ordinary(item):
        # reconsider 的 minimum 包含下界，恰好 60% 也需要复读，不能作为通过证据。
        item=vision.ocr_review.measured(frame,item,(item.text,),PAGE_MINIMUM)
    return item if ordinary(item) else None


def target(frame,page,names,box,*,heading=False):
    """优先复用真实目标。缺字或只有固定框时再查本帧，遇同名两项或相反的明确文本则拒绝。"""
    hits=[t for t in page.labels if t.text in names and position.inside(t.x,t.y,box)] if page else []
    if len(hits)>1:
        return None
    if hits and measured(hits[0]):
        if hits[0].confidence>=.65:
            return hits[0]
        if frame is not None and (checked:=vision.confirm_word(frame,hits[0],alternatives=names)):
            return checked
    if frame is None:
        return None
    item=vision.local_label(frame,names,box,heading=heading)
    if item and measured(item) and position.inside(item.x,item.y,box):
        return item
    return None


def contains(label,point):
    """仅验证原输入点仍在当前控件文字内，不能拿查找半径当点击半径。"""
    if not measured(label):
        return False
    l,t,r,b=label.bounds
    return bool(l<=point[0]<r and t<=point[1]<b)


def meter_text(text):
    """只分离完整余额旁的加号图标。缺分母、混入其他数字或半个括号不能作为完整余额。"""
    match=re.fullmatch(r"([0-9]+/[0-9]+)(?:[+＋]|[（(][+＋][）)])",text)
    return match[1] if match else text


def review_field(frame,box,first,pattern,minimum):
    """只补已有数字的疑难实测框。保留可信首读，另一种完整金额不能覆盖原值。"""
    raw,score=first
    word=meter_text(raw)
    if score>=minimum or not word or not any(c.isdecimal() for c in word):
        return first
    other,q=vision.ocr_review.reconsider(frame,box,(word,score),pattern=pattern,
                                         minimum=max(vision.PAGE_SCORE,minimum))
    if other!=word and re.fullmatch(pattern,word):
        return first
    return other,q


def field_words(frame,boxes,pattern,minimum,*,raw=None):
    """多种留白逐框独立复核，不拿高分框覆盖相邻框的完整冲突。"""
    if raw is None:
        raw=vision.words_at(frame,*boxes)
    return [review_field(frame,box,first,pattern,minimum) for box,first in zip(boxes,raw)]


def value(frame,boxes,pattern,*,minimum=.60,reference=None,belongs=None,measured_only=False,strict_multi=None):
    """同一数字位的独立裁切。首轮无法确认时，按扩展区内唯一完整数字的真实边界重取。"""
    boxes=tuple(dict.fromkeys(box for box in boxes if box is not None and
                             0<=box[0]<box[2]<=1920 and 0<=box[1]<box[3]<=1080))
    if not boxes:
        return None
    rows=vision.words_at(frame,*boxes)
    # 库存首读和多位数严审用的是同一张图。只共用原始笔画，各自独立核对边界、冲突及补读。
    readings={} if strict_multi else None
    result=_checked_value(frame,boxes,rows,pattern,minimum,reference,belongs,measured_only,readings)
    if strict_multi and result and len(result)>1:
        strict_pattern,threshold=strict_multi
        if _checked_value(frame,boxes,rows,strict_pattern,threshold,reference,belongs,measured_only,readings)!=result:
            return None
    return result


def _checked_value(frame,boxes,rows,pattern,minimum,reference,belongs,measured_only,readings=None):
    """同一组裁框的首读只做一次。笔画边界另取的独立读数仍须一致。"""
    words=[(meter_text(text),score) for text,score in rows]
    known={text for text,score in words if score>=minimum and re.fullmatch(pattern,text)}
    partial=any(score>=minimum and any(c.isdigit() for c in text) and not re.fullmatch(pattern,text)
                for text,score in words)
    if (not measured_only and not partial and len(known)==1
            and sum(score>=minimum and text in known for text,score in words)>=2):
        raw=next(iter(known))
        # 余额可能裁掉百位，库存可能裁掉千位，米数可能只剩个位。短数必须另有实际检测框。
        if not re.fullmatch(r"(?:[0-9]+/[0-9]+|[0-9]+|[0-9]m)",raw):
            return raw
    # 不能把被裁成一位的价格当成新报价。复核时必须先找到完整的字框，再用不同边距重读。
    region=reference or boxes[0]
    area=vision.text_area(region)
    candidates=[t for t in vision.measured_labels(frame,region)
                if re.fullmatch(pattern,meter_text(t.text)) and (belongs is None or belongs(t))]
    if len(candidates)!=1 or not measured(candidates[0]):
        return None
    item=candidates[0]
    full=meter_text(item.text)
    l,t,r,b=item.bounds
    if l<=area[0] or t<=area[1] or r>=area[2] or b>=area[3]:
        return None
    if not minimum<=item.confidence<=1:
        checked,q=review_field(frame,item.bounds,(full,item.confidence),pattern,minimum)
        if checked!=full or not minimum<=q<=1:
            return None
    if known-{full}:
        # 只在检测到同一行的完整数字、且每个异读框确实切掉了它的左端时，才视为尾数。
        for (left,top,right,bottom),(word,score) in zip(boxes,words):
            if word==full or word not in known or score<minimum:
                continue
            if (not re.fullmatch(r"[0-9]+(?:m|/[0-9]+)?",word)
                    or not full.endswith(word) or not l<left<r<=right or not top<=item.y<bottom):
                return None
    # 已在原区唯一定位并核实所属栏。只向外留笔画余量，不再以实测中心另搜一次相邻栏。
    actual=tuple(dict.fromkeys((max(0,l-w),max(0,t-h),min(1920,r+w),min(1080,b+h))
                               for w,h in ((0,0),(4,3),(8,5),(12,7))))
    confirmed=0
    if readings is not None and actual not in readings:
        readings[actual]=vision.words_at(frame,*actual)
    raw_fields=readings[actual] if readings is not None else None
    for raw,score in field_words(frame,actual,pattern,minimum,raw=raw_fields):
        if not minimum<=score<=1:
            continue
        text=meter_text(raw)
        if text==full:
            confirmed+=1
        elif re.fullmatch(pattern,text) or any(c.isdecimal() for c in text):
            # 两份相同也不能覆盖另一份完整异值，或凭末位残字核价。
            return None
    return full if confirmed>=2 else None


def _icon_price(frame,reference,belongs):
    """只补读副本卡上紧跟精力图案的两位数字。按实测笔画和独立取景定价，不能用作直接输入。"""
    import cv2
    import numpy as np
    # 两张周本竖卡的白色字高 15～16，字宽约 12，精力图案 27×25。大框常把图案与两字合并。
    # 扩区边沿另保留图标宽度；数字本身仍必须处于原价签的每轴 150 范围，且归属原卡。
    l,t,r,b=vision.text_area(reference)
    l=max(0,l-42)
    gray=cv2.cvtColor(frame[t:b,l:r],cv2.COLOR_BGR2GRAY)
    parts=[(int(x),int(y),int(w),int(h),int(n))
           for x,y,w,h,n in cv2.connectedComponentsWithStats(np.uint8(gray>117))[2][1:] if n>=14]
    glyphs=[p for p in parts if 3<=p[2]<=17 and 11<=p[3]<=22 and p[4]>=22]
    candidates=[]
    for ax,ay,aw,ah,an in parts:
        if not (18<=aw<=36 and 18<=ah<=36 and an>=85):
            continue
        # 到下一个空带为止取同行的全部数字，不截取较长报价的两位后缀。
        digits=sorted(p for p in glyphs if ax+aw<p[0]<ax+aw+58 and abs(p[1]+p[3]/2-ay-ah/2)<=5)
        if len(digits)!=2:
            continue
        (x,y,w,h,_),(u,v,s,z,_)=digits
        if not (1<=x-ax-aw<=16 and 0<=u-x-w<=6 and abs(y-v)<=4 and abs(y+h-v-z)<=4):
            continue
        box=(l+x,t+min(y,v),l+u+s,t+max(y+h,v+z))
        left,top,right,bottom=box
        mark=vision.Label("",(left+right)//2,(top+bottom)//2,bounds=box)
        if (position.inside(mark.x,mark.y,reference) and measured(mark) and belongs(mark)
                and 4<=left and 4<=top and right+4<1920 and bottom+4<1080):
            candidates.append(mark)
    return _read_price_digits(frame,reference,belongs,candidates)


def _light_price(frame,reference,belongs):
    """普通材料卡为白底黑字。定位独立数字组、同行精力蓝图案及亮底，再交给相同的价格复核。"""
    import cv2
    import numpy as np
    l,t,r,b=vision.text_area(reference)
    gray=cv2.cvtColor(frame[t:b,l:r],cv2.COLOR_BGR2GRAY)
    # 实战锻炼三卡数字高 16，字宽 11～12，蓝图案在数字左侧。整列移动时仍从实际亮底查找。
    glyphs=sorted((x+l,y+t,w,h) for x,y,w,h,n in
                   cv2.connectedComponentsWithStats(np.uint8(gray<125))[2][1:].tolist()
                   if 3<=w<=18 and 11<=h<=22 and n>=20 and 0<x and x+w<r-l and 0<y and y+h<b-t)
    candidates=[]
    for x,y,w,h in glyphs:
        row=[p for p in glyphs if abs(p[1]+p[3]/2-y-h/2)<=4 and x-19<=p[0]<x+43]
        if len(row)!=2 or row[0][0]!=x:
            continue
        u,v,s,z=row[1]
        if not (0<=u-x-w<=6 and abs(y-v)<=4 and abs(y+h-v-z)<=4):
            continue
        top,bottom=min(y,v),max(y+h,v+z)
        box=x,top,u+s,bottom
        mark=vision.Label("",(x+u+s)//2,(top+bottom)//2,bounds=box)
        if (not position.inside(mark.x,mark.y,reference) or not measured(mark) or not belongs(mark)
                or x<38 or top<10 or bottom+9>=1080 or u+s+5>=1920):
            continue
        icon=frame[top-9:bottom+9,x-37:x-3].astype(np.int16)
        paper=frame[top-4:bottom+4,x-3:u+s+4]
        if (np.count_nonzero(icon[:,:,0]-icon[:,:,2]>27)>=80
                and (icon.mean(axis=2)>171).mean()>.54 and (paper.mean(axis=2)>186).mean()>.55):
            candidates.append(mark)
    return _read_price_digits(frame,reference,belongs,candidates)


def _read_price_digits(frame,reference,belongs,candidates):
    """独立笔画必须唯一，完整报价及其同栏整行不可与不同留白读出的数字矛盾。"""
    from modules.dungeon.repeat.supplies import PriceConflict
    if len(candidates)!=1:
        return None
    mark=candidates[0]
    left,top,right,bottom=mark.bounds
    boxes=tuple((left-d,top-d,right+d,bottom+d) for d in (1,2,3,4))
    readings=field_words(frame,boxes,r"[0-9]{2,}",.60)
    digits=[s for s,q in readings if .60<=q<=1 and re.fullmatch(r"[0-9]{2}",s)]
    if len(set(digits))>1:
        raise PriceConflict("同一张卡的精力数字不一致，未操作")
    if len(digits)<2 or any(q>=.60 and any(c.isdigit() for c in s) and s!=digits[0] for s,q in readings):
        return None
    # 原区域内所有实测完整数字都要一致，不允许靠新取景覆盖真实的另一份报价。
    for item in vision.measured_labels(frame,reference):
        if not belongs(item) or item.confidence<.60 or not re.fullmatch(r"[0-9]+",item.text):
            continue
        if item.text!=digits[0]:
            raise PriceConflict("实测精力数字与价签整行不符，未操作")
        if not item.bounds or not contains(item,(mark.x,mark.y)):
            return None
    return digits[0]


def price(frame,box,*,reference=None,belongs=None,card_icon=False,light_card=False):
    """同一列的两位价格不容许截字，列内完整矛盾与缺字分开处理。"""
    projected=box is not None
    if not projected:
        # 锚点靠边或自身有位移时，仍能在原价签范围独立找实测字框，原区域本身不提供金额。
        if reference is None or belongs is None:
            return None
        box=reference
    l,t,r,b=box
    boxes=tuple(q for q in (box,(l-5,t-3,r+6,b+4),(l-9,t-5,r+10,b+6))
                if 0<=q[0]<q[2]<=1920 and 0<=q[1]<q[3]<=1080)
    if not boxes:
        return None
    rows=vision.words_at(frame,*boxes)
    read={s for s,q in rows if q>=.60 and re.fullmatch(r"[0-9]{2,}",s)}
    if len(read)>1 or any(len(s)>2 for s in read):
        from modules.dungeon.repeat.supplies import PriceConflict
        raise PriceConflict("同一价签的完整数字互相矛盾或超出两位，未操作")
    result=_checked_value(frame,boxes,rows,r"(?:0|[1-9][0-9]{0,3})",.60,reference,belongs,True)
    if result is None and card_icon and reference and belongs:
        result=_icon_price(frame,reference,belongs)
    if result is None and light_card and reference and belongs:
        result=_light_price(frame,reference,belongs)
    if result is not None and len(result)!=2:
        if len(result)<2:
            return None
        from modules.dungeon.repeat.supplies import PriceConflict
        raise PriceConflict("价签完整数字超过两位，未操作")
    if result is not None and read and result not in read:
        from modules.dungeon.repeat.supplies import PriceConflict
        raise PriceConflict("价签复读与原始完整数字不同，未操作")
    return result


def entry_price(frame,box,reference,*,button=None):
    """按选阶页的“消耗”行核对单价。上方的经验、物品堆叠数不属于本次价签。"""
    from modules.dungeon.repeat.supplies import PriceConflict
    # reference 是数字框。左边另有“消耗：”、精力图案和间距，整行左移时须给标题单独留位。
    left,top,right,bottom=reference
    line=(max(0,left-4*(bottom-top)),top,right,bottom)
    rows=[t for t in vision.measured_labels(frame,line)
          if t.bounds and t.text.startswith(("消耗:","消耗：")) and t.confidence>=.60]
    if len(rows)!=1:
        return None
    label=rows[0]
    if button and (not button.bounds or label.bounds[3]>button.bounds[1]
                   or not position.near(label.x,label.y,button.x,button.y-56)):
        return None
    def belongs(item):
        # 独立字框和图标合框都要与同一行重叠，不能借奖励数量。价格必须在说明右侧。
        return (item.bounds and item.x>label.x
                and max(label.bounds[1],item.bounds[1])<min(label.bounds[3],item.bounds[3]))
    amount=re.search(r"([0-9]+)$",label.text)
    if re.search(r"[0-9]",label.text[:amount.start()] if amount else label.text):
        return None
    value=price(frame,box,reference=reference,belongs=belongs,card_icon=True)
    if value and amount and amount[1]!=value:
        raise PriceConflict("消耗说明和独立单价框读数冲突，未操作")
    return value


def forward(frame,page,title,center,*,owners=(),base=None,grid=True):
    """依据本帧原卡标题和相邻行列分隔，定位唯一前往。周本竖卡不使用普通卡片的行距。"""
    cx,cy=center
    box=base or (cx-47,cy-24,cx+47,cy+24)
    buttons=[v for v in page.labels if v.text=="前往" and position.inside(v.x,v.y,box)]
    def owned(button):
        if not measured(title) or not measured(button) or button.y<=title.y:
            return False
        # 国服三列的标题间距横向约 380、纵向 207。用本张标题定行，即使漏掉下一行标题，
        # 也不能把下张卡的同价按钮交给本行。±150 只用于原区域找候选。
        if grid and (abs(button.x-title.x)>=190 or button.bounds[1]<=title.bounds[3]
                     or button.bounds[3]>=title.bounds[1]+207):
            return False
        if not grid:
            # 周本竖卡以实测标题定列。原布局标题中心 615、按钮中心 675，列距 283。
            # 用相邻列中线判归属，标题与按钮同时平移 150 仍在列内。漏相邻标题时也不能串列。
            column=title.x+(675-615)
            if (button.bounds[1]<=title.bounds[3] or (column-button.bounds[0])*2>=283
                    or (button.bounds[2]-column)*2>=283):
                return False
        for other in owners:
            if other.text==title.text:
                continue
            if abs(other.x-title.x)<=position.RADIUS:
                if title.y<other.y<=button.y:
                    return False
            elif abs(other.x-button.x)<=abs(title.x-button.x) and other.y<button.y:
                return False
        return True
    found=[b for b in buttons if owned(b)]
    if not found:
        # 复读时也先按实际行列划分，不能因相邻卡同名而拒绝，也不能按移动后的中心再扩一次。
        found=[b for b in vision.measured_labels(frame,box) if b.text=="前往" and owned(b)]
    if len(found)!=1:
        return None
    button=found[0]
    if not ordinary(button):
        button=vision.ocr_review.measured(frame,button,("前往",),PAGE_MINIMUM)
    return button if ordinary(button) and owned(button) else None
