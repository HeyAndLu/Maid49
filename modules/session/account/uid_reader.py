"""按页面和区域识别当前帧的账号编号，不保存编号或截图。"""

from bisect import bisect_left
from statistics import median
import re
import cv2
from modules.control.vision import position, vision


_UID=re.compile(r"UID[:：#]?([0-9]{6,16})",re.I)
UID_AREA=position.expand(position.UID_FIELD)
_UID_LINE=re.compile(r"UID\s*[:：#]?\s*([0-9]{6,16})(?:[^0-9]{1,3}[0-9]{1,4}ms)?",re.I)


def _token(raw):
    """只清除行首尾与前缀的空格。两段独立数字绝不合并成一个编号。"""
    if re.search(r"[0-9]\s+[0-9]",raw):
        return raw.strip()
    return "".join(raw.split())


def _contradiction(proof,whole,rows=(),*,numeric=(),explicit=None):
    """只用于否决。完整前缀行（包括延迟）和可靠独立框都要检查，不能用另一个裁边覆盖矛盾。"""
    # 只在 _read_aligned 当前这一帧的局部闭包内合并否决证据，绝不跨帧补读、计票或打印。
    values=getattr(whole,"candidates",set())
    if explicit is not None:
        values.add(explicit)
    for _,word,_ in whole():
        match=_UID_LINE.fullmatch(_token(word))
        if match:
            values.add(match[1])
    for index,(word,score) in enumerate(rows if rows is not None else ()):
        text=_token(word)
        match=_UID_LINE.fullmatch(text)
        if match:
            values.add(match[1])
        elif index in numeric and .88<=score<=1 and re.fullmatch(r"[0-9]{6,16}",text):
            values.add(text)
    if len(values)>1:
        if proof is not None:
            proof.disputed=True
        return True
    return False


def _aligned_strip(area,dx,dy):
    """将单个已定位前缀的整行移回旧算法的局部坐标。缺字、越界或截断时拒绝。"""
    # 仅补外边留白。实际前缀及数字不允许压在客户区边界上，由字形和整行检测分别核准。
    if not position.near(dx,dy,0,0):
        return None
    x,y=dx,1035+dy-UID_AREA[1]
    h,w=area.shape[:2]
    if x>=w or y>=h or x+420<=0 or y+45<=0:
        return None
    piece=area[max(0,y):min(h,y+45),max(0,x):min(w,x+420)]
    if piece.shape==(45,420,3):
        return piece
    return cv2.copyMakeBorder(piece,max(0,-y),max(0,y+45-h),max(0,-x),max(0,x+420-w),
                              cv2.BORDER_CONSTANT,value=0)


def _prefixes(parts):
    """以冒号两点配对，再按实测 U 到冒号的宽度找同一行的 I、D。只定位，不认号。"""
    # 原字号下字高约 14、冒号点距约 8、U/I/D 到冒号的距离约 32/18/12。
    # 归一化后保留约 3/4 至 5/4 的字号变化，按局部宽高匹配，不拿窗口坐标筛笔画。
    letters=sorted((int(x),int(y),int(w),int(h)) for x,y,w,h,n in parts
                   if n>=3 and 8<=h<=20 and 1<=w<=18)
    dots={(int(x),int(y)) for x,y,w,h,n in parts if n>=2 and w<=5 and h<=5}
    for x,y in sorted(dots):
        for gap in range(5,12):
            if not any((x+i,y+gap) in dots for i in range(-2,3)):
                continue
            mid=y+gap/2
            group=[g for g in letters[bisect_left(letters,(x-40,)):bisect_left(letters,(x,))]
                   if g[1]<mid<g[1]+g[3] and abs(g[1]+g[3]/2-mid)<=g[3]*.32]
            for u,top,w,h in group:
                span=x-u
                if span<24 or w<4 or not 1.6*h<=span<=3.2*h:
                    continue
                # 两个不同笔画必须处于 U 右侧且同高，不能让一根宽笔画兼作 I 和 D。
                tail=[g for g in group if u+w<=g[0] and .65*h<=g[3]<=1.4*h]
                if any(a[0]+a[2]<=b[0] and abs(a[0]-u-span*14/32)<=span*.085
                       and abs(b[0]-u-span*20/32)<=span*.085 and b[0]+b[2]<=x+1
                       for a in tail for b in tail):
                    yield x,y,u,top,h,mid
                    break


def _prefix_origins(area,*,with_ink=False):
    """全区找实际前缀。两种背景的重复仅按同一冒号合并，独立的第二条保留冲突。"""
    gray=cv2.cvtColor(area,cv2.COLOR_BGR2GRAY)
    strokes=cv2.morphologyEx(gray,cv2.MORPH_TOPHAT,cv2.getStructuringElement(cv2.MORPH_RECT,(7,7)))
    found=[]
    for image,level in ((gray,139),(gray,180),(strokes,75),(strokes,85)):
        parts=cv2.connectedComponentsWithStats(cv2.threshold(image,level,1,cv2.THRESH_BINARY)[1],8)[2][1:]
        for x,y,u,top,h,mid in _prefixes(parts):
            dx,dy=x-80,y+UID_AREA[1]-1035-22
            if (not position.near(dx,dy,0,0) or u<=0 or top<=0 or top+h>=image.shape[0]
                    or any(abs(dx-a)<=3 and abs(dy-b)<=3 for a,b,*_ in found)):
                continue
            # 定位不能依赖数字已分割成功。逆光、图标或粘连交给同一行的完整性复核。
            found.append((dx,dy,u,top,h,mid) if with_ink else (dx,dy))
    return found


def _latency_identifier(strip,text,proof,*,ink=None):
    """网络图标被读成数字时，按实测末字形分隔右侧延迟。只提供同帧核对依据，不能单独认号。"""
    # 城中漫游实机出现“UID:完整编号 1 i 12ms”。绝不拼接数字，也不在编号内部断开时取前半。
    line=re.fullmatch(r"UID\s*[:：#]?\s*([0-9]{6,16})\s+[0-9]?[^\d]{1,6}[0-9]{1,4}\s*ms",text,re.I)
    if not line:
        return None
    ink=ink or _StripInk(strip)
    layout=_uid_layout(strip,detail=True,ink=ink)
    if not layout or len(line[1])!=layout[2]:
        return None
    end=layout[1]
    # 两个字宽的空带须处在已定位末位与网络图标之间。再用包含留白的宽框独立辨认完整前缀。
    gap=ink.gray[17:36,end+1:end+23]
    if gap.shape!=(19,22):
        return None
    if gap.max()>=139:
        # 待办底图的光斑能越过旧亮度线。用本帧局部背景差区分光斑与有笔画的相邻数字。
        # 只有两档独立字形与原完整排布一致、两字宽间隔内无连贯笔画才继续核对宽框。
        for level in (75,95):
            measured=ink.glyphs(7,level)
            # 光照改变字缘时允许不足半个实际字距的抖动，位数矛盾始终否决。
            if (not measured or measured[2]!=layout[2]
                    or any(abs(x-y)>=(end-layout[0])/(2*layout[2]) for x,y in zip(measured[:2],layout[:2]))):
                return None
        space=ink.layers[7][6:25,end+1-31:end+23-31]
        if space.shape!=gap.shape:
            return None
        parts=cv2.connectedComponentsWithStats(cv2.threshold(space,75,1,cv2.THRESH_BINARY)[1],8)[2][1:]
        if any(h>=3 and n>=3 for _,_,_,h,n in parts):
            return None
    boxes=_ink_boxes(((40,14,end+20,38),(43,14,end+17,38),(42,15,end+18,37)),layout)
    l,t,r,b=boxes[0]
    wide=cv2.resize(strip[t:b,l:r],None,fx=3,fy=3,interpolation=cv2.INTER_CUBIC)
    rows,_=vision.reader().text_recognizer([wide])
    if not rows or len(rows)!=1:
        return None
    full=_UID.fullmatch(_token(rows[0][0]))
    if full and full[1]!=line[1]:
        if proof is not None:
            proof.disputed=True
        return None
    if full and .88<=rows[0][1]<=1:
        return full[1]
    # 英雄战后待办的彩色宽框单读 0.876。保留末字后超过一个字宽的空带，换留白和灰度重读。
    # 只在同一帧内复核完整带前缀的读数。不同数字直接否决，不能多数表决或猜位。
    if not full:
        return None
    gray=cv2.cvtColor(ink.gray,cv2.COLOR_GRAY2BGR)
    variants=tuple(image[y:v,x:u] for image,(x,y,u,v) in zip((gray,strip,strip),boxes))
    crops=[cv2.resize(part,None,fx=3,fy=3,interpolation=cv2.INTER_CUBIC) for part in variants]
    checked,_=vision.reader().text_recognizer(crops)
    if not checked or len(checked)!=len(crops):
        return None
    strong=0
    for word,score in checked:
        current=_UID.fullmatch(_token(word))
        if current and current[1]!=line[1]:
            if proof is not None:
                proof.disputed=True
            return None
        if not current or not 0<=score<=1:
            return None
        strong+=int(score>=.88)
    return full[1] if strong>=2 else None


def _search_uid(area,proof):
    """扩展区只负责定位和冲突否决，返回原始一整行与可选否决读数。绝不保存原图或识别文本。"""
    import numpy as np
    l,t,r,b=UID_AREA
    if area.shape!=(b-t,r-l,3):
        return None,None
    # 直接在内存的左下区域识别，通用 scan 会遮号。检测行不可触边，不允许裁掉尾数再取前几位。
    rows,_=vision.reader()(cv2.resize(area,None,fx=2,fy=2,interpolation=cv2.INTER_CUBIC))
    lines=[(bounds,_token(text)) for bounds,text,_ in rows or ()
           if "UID" in _token(text).upper()]
    if len(lines)>1 or lines and lines[0][1].upper().count("UID")!=1:
        if proof is not None:
            proof.disputed=proof.disputed or len({m[1] for _,text in lines if (m:=_UID_LINE.fullmatch(text))})>1
        return None,None
    origins=_prefix_origins(area,with_ink=True)
    if len(origins)>1:
        return None,None
    explicit=None
    if lines:
        points=np.asarray(lines[0][0],dtype=float).reshape(-1,2)/2
        if not points.size or not np.isfinite(points).all():
            return None,None
        x,y=points.min(axis=0)
        right,bottom=points.max(axis=0)
        if x<=0 or y<=0 or right>=r-l or bottom>=b-t:
            return None,None
        explicit=_UID_LINE.fullmatch(lines[0][1])
        if origins:
            dx,dy,u,top,height,mid=origins[0]
            # 实测 U 的中部与冒号均在同一行内，字框留白变化不能让旧的 48 像素基准再次否决。
            if not (x<=u+height/3<80+dx<=right and y<=mid<=bottom):
                return None,None
        elif explicit:
            # 白底缺少可分割笔画时仅由完整前缀所在行定位，仍须通过旧算法的独立原图复核。
            dx=round(x)-46
            dy=round((y+bottom)/2)+t-1035-26
            if not position.near(dx,dy,0,0):
                return None,None
            origins=[(dx,dy)]
    if not origins:
        return None,None
    strip=_aligned_strip(area,*origins[0][:2])
    if lines and not explicit and re.search(r"[0-9]\s+[0-9]",lines[0][1]):
        separated=_latency_identifier(strip,lines[0][1],proof) if strip is not None else None
        return (strip,separated) if separated else (None,None)
    return strip,explicit[1] if explicit else None


def _paired_layout(first,second):
    """两次均已独立通过同一前缀、冒号、逐位字距与位数检查。仅合并取景外沿，不合并文字。"""
    if not first or not second or first[2]!=second[2]:
        return None
    layout=min(first[0],second[0]),max(first[1],second[1]),first[2]
    if len(first)==len(second)==7:
        return (*layout,min(first[3],second[3]),min(first[4],second[4]),
                max(first[5],second[5]),max(first[6],second[6]))
    return layout


def _ink_boxes(boxes,layout,*,numeric=(),ten=False):
    """旧小框跟随已对齐的真实笔画，只补取景边距，不改变任一框的核号要求。"""
    if not layout:
        return boxes
    first,end,_,prefix,top,bottom,colon=layout
    # 实测旧版前缀左缘 48，字高区间 [19,33)，十位末笔约 195。小字号不收窄原留白。
    # 已随末位生成的框不再增加横向位移。纯数字框一定从冒号之后开始，不能截掉首位。
    result=[]
    for i,(l,t,r,b) in enumerate(boxes):
        if i in numeric:
            left=min(first,max(colon+3,l))
        else:
            left=max(0,l+min(0,prefix-48))
        right=min(420,r+(max(0,end-195) if ten else 0))
        result.append((left,max(0,t+min(0,top-19)),right,min(45,b+max(0,bottom-33))))
    return tuple(result)


class _StripInk:
    """只在本次已对齐的角标内复用灰度、分割和笔画边界，不保存文字、账号或跨帧状态。"""

    def __init__(self,strip):
        self.gray=cv2.cvtColor(strip,cv2.COLOR_BGR2GRAY)
        self.layers={0:self.gray[11:42,31:350]}
        self.layouts={}

    def glyphs(self,size,level):
        # 0 表示原灰度，5 与 7 分别对应两种顶帽核。每一档仍须独立量字距和位数。
        if size not in self.layers:
            kernel=cv2.getStructuringElement(cv2.MORPH_RECT,(size,size))
            self.layers[size]=cv2.morphologyEx(self.layers[0],cv2.MORPH_TOPHAT,kernel)
        key=size,level
        if key not in self.layouts:
            self.layouts[key]=_uid_glyphs(self.layers[size],level,detail=True)
        return self.layouts[key]


def _uid_layout(strip,*,detail=False,ink=None):
    """同一原图两种亮度分割。缺字与冲突保持区别，只有调用者要求时才附带笔画边界。"""
    ink=ink or _StripInk(strip)
    original,bright=(ink.glyphs(0,q) for q in (139,180))
    if not detail:
        original=original and original[:3]
        bright=bright and bright[:3]
    if original and bright:
        return _paired_layout(original,bright) or ()
    if original or bright:
        return original or bright
    return None if original is None and bright is None else ()


def _uid_glyphs(gray,threshold,*,detail=False):
    """在随前缀平移的局部图里量实测字距。返回首末笔和位数，残缺返回空元组。"""
    parts=cv2.connectedComponentsWithStats(cv2.threshold(gray,threshold,1,cv2.THRESH_BINARY)[1],8)[2][1:]
    # 这里的 31、11 为调用方传入的局部切片起点。冒号应位于已对齐的同一笔画内。
    prefixes=[p for p in _prefixes(parts) if abs(p[0]+31-80)<=4 and abs(p[1]+11-22)<=4]
    if not prefixes:
        return None
    x,y,u,top,h,mid=prefixes[0]
    if any(other[2]!=u for other in prefixes):
        return ()
    # 中心间距以实测前缀估计第一位，再取同行已见间距的中位数，避免长号尾部累积漂移。
    pitch=(x-u)*11/32
    glyphs=sorted((int(l),int(t),int(w),int(height)) for l,t,w,height,n in parts
                  if n>=3 and l>x+2 and height>=.55*h and t<=mid<t+height)
    digits=[]
    steps=[]
    for l,t,w,height in glyphs:
        center=l+w/2
        step=median(steps) if steps else pitch
        if digits and l-digits[-1][1]>=2*step:
            # 末位后两格空白才可分离右侧状态图标。尾端仍由带留白的前缀框及数字框复核。
            break
        distance=center-(digits[-1][2] if digits else x)
        if (not .60*step<=distance<=1.50*step or not .60*pitch<=distance<=1.55*pitch
                or not 2<=w<=1.3*step or not .60*h<=height<=1.42*h
                or abs(t+height/2-mid)>.32*h or l+w>=gray.shape[1] or not 0<t<t+height<gray.shape[0]):
            return ()
        if digits:
            steps.append(distance)
        digits.append((l,l+w,center,t,t+height))
    if not 6<=len(digits)<=16:
        return ()
    layout=(digits[0][0]+31,digits[-1][1]+31,len(digits))
    if not detail:
        return layout
    return (*layout,u+31,min(top,min(d[3] for d in digits))+11,
            max(top+h,max(d[4] for d in digits))+11,x+31)


def _sunlit_uid(strip,gray,whole,*,proof=None,layout=None):
    """核对逆光处的已对齐角标。whole 只含本帧检测行，可用的笔画边界仅参与取景。"""
    # 实测此处地面中灰超过 230，白字仍有黑色描边。限定在角标范围，普通场景使用原路径。
    import numpy as np
    l,t,r,b=_ink_boxes(((44,16,196,37),),layout,ten=True)[0]
    sample=gray[t:b,l:r]
    if np.median(sample)<218 or np.count_nonzero(sample>=248)<200 or np.count_nonzero(sample<180)<30:
        return None
    model=vision.reader()
    data=whole()
    words=[_token(t) for _,t,_ in data or [] if "UID" in t.upper()]
    if len(words)!=1:
        return None
    # 用整行格式明确区分编号与毫秒数，不按长度切断更长的号码。
    match=re.fullmatch(r"UID[:：#]?([0-9]{10})[^0-9]{1,3}[0-9]{1,4}ms",words[0],re.I)
    if not match:
        return None
    digits=match[1]
    # 四个完整框和两个纯数字框必须全部达到原有 0.88。整行及外层独立下一帧还要一致。
    boxes=((40,14,216,38),(43,14,209,38),(42,15,213,37),(41,14,207,38),(83,15,201,37),(83,14,204,38))
    boxes=_ink_boxes(boxes,layout,numeric=(4,5),ten=True)
    clean=cv2.cvtColor(gray,cv2.COLOR_GRAY2BGR)
    images=[cv2.resize(clean[t:b,l:r],None,fx=3,fy=3,interpolation=cv2.INTER_CUBIC) for l,t,r,b in boxes]
    rows,_=model.text_recognizer(images)
    if _contradiction(proof,whole,rows,numeric=(4,5)) or rows is None or len(rows)!=len(boxes):
        return None
    for index,(word,score) in enumerate(rows):
        value=_token(word)
        item=_UID.fullmatch(value) if index<4 else None
        candidate=item[1] if item else value if index>=4 else None
        if not .88<=score<=1 or candidate!=digits:
            if (proof is not None and .88<=score<=1 and candidate
                    and re.fullmatch(r"[0-9]{10}",candidate) and candidate!=digits):
                proof.disputed=True
            return None
    return digits


def _ten_glyphs(layout):
    """仅十位备用版式。实际首末笔由 _ink_boxes 包住，不再用旧数字框宽度否决实测末位。"""
    return bool(layout and layout[2]==10)


def _field_uid(strip,gray,whole,*,proof=None,ink=None):
    """复核场内浅色地面上的十位角标。输入原角标和灰度图，只有两档字形、三次读数都相同才返回编号。"""
    # 周本地面明暗变化时整行会混入旁边的延迟。只从固定版式提取，不截断、不补齐识别结果。
    # 7×7 顶帽保留细白笔画。国服这一版左下角完整字形实测从 88 到 195，75 和 85 均可独立分开。
    ink=ink or _StripInk(strip)
    low,high=(ink.glyphs(7,v) for v in (75,85))
    original=(ink.glyphs(0,139),ink.glyphs(0,180))
    if not _ten_glyphs(low) or not _ten_glyphs(high):
        # 任何一档字形已指向其他编号版式时，不可通过逆光分支覆盖它。
        if any(value and not _ten_glyphs(value) for value in (*original,low,high)):
            return None
        layout=None
        for value in (*original,low,high):
            if value:
                layout=_paired_layout(layout,value) if layout else value
        return _sunlit_uid(strip,gray,whole,proof=proof,layout=layout)
    # 原图有明确其他位数时不能覆盖。只读原图亮背景下识别困难的区域。
    if any(value and not _ten_glyphs(value) for value in original):
        return None
    clean=cv2.cvtColor(gray,cv2.COLOR_GRAY2BGR)
    # 两个各自含完整前缀并留有右侧余量的框和纯数字框，按原识别比例放大，阈值相同。
    model=vision.reader()
    # 首胜页金色背景会使一个带前缀框受干扰。仅在实测边沿内补两个框，纯数字和至少两个
    # 完整前缀读数都须分别达到原阈值。任何可读的不同编号均否决，不用投票压过冲突结果。
    boxes=((40,14,216,38),(43,14,209,38),(42,15,213,37),(41,14,207,38),(83,15,201,37))
    boxes=_ink_boxes(boxes,_paired_layout(low,high),numeric=(4,),ten=True)
    crops=[cv2.resize(clean[t:b,l:r],None,fx=3,fy=3,interpolation=cv2.INTER_CUBIC) for l,t,r,b in boxes]
    rows,_=model.text_recognizer(crops)
    if (_contradiction(proof,whole,rows,numeric=(4,)) or rows is None
            or len(rows)!=len(boxes) or not .88<=rows[-1][1]<=1):
        return None
    digits=_token(rows[-1][0])
    if not re.fullmatch(r"[0-9]{10}",digits):
        return None
    votes=0
    for word,score in rows[:-1]:
        item=_UID.fullmatch(_token(word))
        if item and item[1]!=digits:
            if proof is not None:
                proof.disputed=True
            return None
        if item and .88<=score<=1:
            votes+=1
    if votes<2:
        return None
    # 原始大框仅作冲突否决。完整读数不一致或出现多个编号时，即使小框一致也拒绝。
    data=whole()
    lines=[_token(word) for _,word,_ in data or [] if "UID" in _token(word).upper()]
    if len(lines)>1 or lines and lines[0].upper().count("UID")!=1:
        return None
    if lines and (match:=_UID_LINE.fullmatch(lines[0])) and match[1]!=digits:
        if proof is not None:
            proof.disputed=True
        return None
    return digits


def _entry_uid(strip,whole,*,proof=None,ink=None):
    """只补读免费试跑选阶页的暗色角标。原图与本帧整行检测均来自当前窗口，返回同一编号或空。"""
    # 护卫选阶页实测，整行会同时读出角标与网络延迟。只认完整前缀、十位数字、分隔与毫秒后缀。
    # 不从长串截取前十位。多行、位数冲突、尾部有其他编号时，不用局部识别覆盖矛盾。
    lines=[_token(s) for _,s,_ in whole() if "UID" in s.upper()]
    if len(lines)!=1:
        return None
    line=re.fullmatch(r"UID[:：#]?([0-9]{10})[^0-9]{1,3}[0-9]{1,4}ms",lines[0],re.I)
    if not line:
        return None
    # 只核对本机角标的完整字形。护卫一阶三帧实测原亮度分割均缺字，但两种顶帽尺寸的两档均一致。
    ink=ink or _StripInk(strip)
    gray=ink.gray
    if any(candidate and not _ten_glyphs(candidate) for candidate in (ink.glyphs(0,139),ink.glyphs(0,180))):
        return None
    layout=None
    for size,levels in ((5,(75,95)),(7,(85,95))):
        for level in levels:
            current=ink.glyphs(size,level)
            if not _ten_glyphs(current):
                return None
            layout=_paired_layout(layout,current) if layout else current
    # 三个完整框和两个数字框均要达到原 0.88，且五次结果全部与整行一致。只在内存中比较。
    clean=cv2.cvtColor(gray,cv2.COLOR_GRAY2BGR)
    boxes=((40,14,216,38),(43,14,209,38),(42,15,213,37),(83,15,201,37),(83,14,204,38))
    boxes=_ink_boxes(boxes,layout,numeric=(3,4),ten=True)
    crops=[cv2.resize(clean[t:b,l:r],None,fx=3,fy=3,interpolation=cv2.INTER_CUBIC) for l,t,r,b in boxes]
    rows,_=vision.reader().text_recognizer(crops)
    if _contradiction(proof,whole,rows,numeric=(3,4)) or rows is None or len(rows)!=len(boxes):
        return None
    for index,(word,score) in enumerate(rows):
        text=_token(word)
        valid=_UID.fullmatch(text) if index<3 else None
        candidate=valid[1] if valid else text if index>=3 else None
        if not .88<=score<=1 or candidate!=line[1]:
            if (proof is not None and .88<=score<=1 and candidate
                    and re.fullmatch(r"[0-9]{10}",candidate) and candidate!=line[1]):
                proof.disputed=True
            return None
    return line[1]


def _corner_uid(strip,whole,proof,*,ink=None):
    """在本帧角标 strip 内排除右侧图标，交叉核对字形、整行与数字。只返回完整编号或空。"""
    # 字形检测先看完整行。仅实测末位后才可分离状态图标，不能用旧 226 边界截断宽号。
    ink=ink or _StripInk(strip)
    gray=ink.gray
    # 亮底采用原场内 7×7 顶帽与 75、85 两档，暗底沿用 139、180。至少一对独立分割
    # 同时看清前缀、冒号、首末边界及位数。其余分割只要认出不同位数，就不能走本分支。
    normal=tuple(ink.glyphs(0,v) for v in (139,180))
    bright=tuple(ink.glyphs(7,v) for v in (75,85))
    layout=_paired_layout(*normal) or _paired_layout(*bright)
    if not layout:
        proof.issue="ac_layout"
        return None
    first,end,count=layout[:3]
    # 备用短号只认原 6 至 10 位。两字宽留白跟随实测字距，不能先截短后否决长号。
    wide_end=end+max(22,round(2*(end-first)/count))
    if not 6<=count<=10 or wide_end>350 or any(v and v[2]!=count for v in (*normal,*bright)):
        proof.issue="ac_width"
        return None
    # 对照未裁剪的原图。只有带有清晰分隔符的延迟值可以位于编号后，绝不拆开连续数字。
    labels=[_token(word) for _,word,_ in whole() if "UID" in _token(word).upper()]
    raw=_UID_LINE.fullmatch(labels[0]) if len(labels)==1 else None
    if labels and (not raw or len(raw[1])!=count):
        proof.issue="ac_width"
        return None
    # 两个前缀框都越过末位，后一个多留两格。两个数字框使用不同边距，保留整位笔画。
    # 灰度只用于消除背景颜色，不生成新字符。三倍插值和 0.88 下限与主识别器一致。
    clean=cv2.cvtColor(gray,cv2.COLOR_GRAY2BGR)
    boxes=((40,14,end+20,38),(42,15,wide_end,37),(first-5,15,end+6,37),(83,14,end+9,38))
    boxes=_ink_boxes(boxes,layout,numeric=(2,3))
    crops=[cv2.resize(clean[y:b,x:r],None,fx=3,fy=3,interpolation=cv2.INTER_CUBIC) for x,y,r,b in boxes]
    rows,_=vision.reader().text_recognizer(crops)
    if (_contradiction(proof,whole,rows,numeric=(2,3)) or rows is None
            or len(rows)!=len(boxes) or not all(.88<=score<=1 for _,score in rows)):
        proof.issue="ac_faint"
        return None
    digits=_token(rows[-1][0])
    if raw and re.fullmatch(r"[0-9]{6,10}",digits) and raw[1]!=digits:
        proof.disputed=True
    if not re.fullmatch(r"[0-9]{6,10}",digits) or len(digits)!=count or raw and raw[1]!=digits:
        proof.issue="ac_width"
        return None
    for index,(word,_) in enumerate(rows):
        value=_token(word)
        item=_UID.fullmatch(value) if index<2 else None
        candidate=item[1] if item else value if index>=2 else None
        if candidate!=digits:
            if candidate and re.fullmatch(r"[0-9]{6,16}",candidate):
                proof.disputed=True
            proof.issue="ac_parts"
            return None
    # 未裁剪图没有可靠前缀时，再让原检测器在更宽的独立区域中找到完整的一行，防止只信短框。
    if not raw:
        wider,_=vision.reader()(cv2.resize(strip[11:42,31:wide_end],None,fx=3,fy=3,interpolation=cv2.INTER_CUBIC))
        if wider and _contradiction(proof,lambda:wider,explicit=digits):
            return None
        entry=_UID.fullmatch(_token(wider[0][1])) if wider and len(wider)==1 else None
        if entry and entry[1]!=digits and .88<=float(wider[0][2])<=1:
            proof.disputed=True
        if not entry or entry[1]!=digits or not .88<=float(wider[0][2])<=1:
            proof.issue="ac_parts"
            return None
    proof.recovered=True
    return digits


def _uid_frame(strip,*,hub_context=None,trial=False,proof=None,allow_corner=True):
    """绑定本帧内唯一前缀，保留旧窄条调用和原账号核实规则。位置及整行读数都不能跨帧沿用。"""
    if proof is None:
        # 兼容未传外部凭据的旧调用，仍拒绝同帧矛盾，不因此开放备用入口。
        from types import SimpleNamespace
        proof=SimpleNamespace()
        allow_corner=False
    if getattr(proof,"disputed",False):
        return None
    proof.disputed=False
    if strip is None:
        return None
    explicit=None
    if strip.shape!=(45,420,3):
        strip,explicit=_search_uid(strip,proof)
        if strip is None:
            return None
    value=_read_aligned(strip,hub_context=hub_context,trial=trial,proof=proof,
                        allow_corner=allow_corner,explicit=explicit)
    if proof.disputed:
        return None
    if value and explicit is not None and value!=explicit:
        proof.disputed=True
        return None
    return value


def _read_aligned(strip,*,hub_context,trial,proof,allow_corner,explicit=None):
    """在已定位的整条原图上执行既有版式、完整读数和冲突核对。"""
    # 普通、逆光、棋盘三个路径的原始整块完全相同。只在本次调用内复用这张原图的检测结果。
    # 各自的不同位置裁剪仍独立识别，不缓存身份，也不跨帧减少双帧要求。
    detection=None
    def whole():
        """按需读取这个局部角标，返回同一角标完整检测行。"""
        nonlocal detection
        if detection is None:
            rows,_=vision.reader()(cv2.resize(strip,None,fx=3,fy=3,interpolation=cv2.INTER_CUBIC))
            detection=tuple(rows or ())
        return detection
    # 只为已选定的日常和体力读取扩展同帧核对。任何原框中的明确矛盾都不能被新框覆盖。
    whole.candidates=set()
    if _contradiction(proof,whole,explicit=explicit):
        return None
    ink=_StripInk(strip)
    for _,raw,_ in whole():
        text=_token(raw)
        if "UID" in text.upper() and re.search(r"[0-9]\s+[0-9]",text) and not _UID_LINE.fullmatch(text):
            separate=_latency_identifier(strip,text,proof,ink=ink)
            if not separate or _contradiction(proof,whole,explicit=separate):
                return None
    current=_standard_uid(strip,whole,proof=proof,ink=ink)
    if current:
        return current
    if proof is not None and proof.disputed:
        proof.issue="ac_parts"
        return None
    current=_field_uid(strip,ink.gray,whole,proof=proof,ink=ink)
    if not current and proof is not None and proof.disputed:
        proof.issue="ac_parts"
        return None
    if not current and allow_corner and proof is not None and not trial and hub_context is None:
        return _corner_uid(strip,whole,proof,ink=ink)
    # 补读仅作为本次免费选阶页的附加证据。通用读数、月卡、收费和行程都不走这条路径。
    if not current and trial and hub_context is None:
        return _entry_uid(strip,whole,proof=proof,ink=ink)
    if current or hub_context is None:
        return current
    return _hub_uid(hub_context,strip,whole,proof=proof,ink=ink)


def _standard_uid(strip,whole,*,proof=None,ink=None):
    """先保留原有整行冲突检查，再对实测版式分别读带前缀和纯数字两个区域，返回同值文字或空。"""
    if strip.shape!=(45,420,3):
        return None
    ink=ink or _StripInk(strip)
    layout=_uid_layout(strip,detail=True,ink=ink)
    glare=layout==()
    gray=ink.gray
    if glare:
        # 护卫三阶选阶页的亮背景和网络图标能连成整块。只在两档原取景都读不出完整字形时，
        # 用 5×5 顶帽去掉平缓背景。75 和 95 是现场保留十位笔画的两档亮度差，位数冲突不补读。
        if ink.glyphs(0,139) or ink.glyphs(0,180):
            return None
        layout=_paired_layout(ink.glyphs(5,75),ink.glyphs(5,95))
        if not layout or layout[2]!=10:
            return None
    model=vision.reader()
    def enlarge(image):
        """沿用原方案三倍放大，让小字号在本地识别模型中具备足够高度。"""
        return cv2.resize(image,None,fx=3,fy=3,interpolation=cv2.INTER_CUBIC)
    words=whole()
    raw=[(_token(word),score) for _,word,score in words or [] if "UID" in _token(word).upper()]
    if len(raw)>1 or raw and raw[0][0].upper().count("UID")!=1:
        return None
    wide=_UID_LINE.fullmatch(raw[0][0]) if raw else None
    # 部分识别器把置信度返回为字符串。只有完整合法的数字分数才可用于整行兜底。
    try:
        quality=float(raw[0][1]) if raw else 0.
    except (TypeError,ValueError):
        return None
    light_menu=False
    if layout is None:
        # 浅色背景的原灰度可能没有读到前缀，但顶帽能分出完整字形。
        # 先否决位数矛盾，再考虑无延迟的高分整行。数位不同不可截短或按多数推断。
        low,mid,high=(ink.glyphs(7,v) for v in (75,85,95))
        if wide and any(item and item[2]!=len(wide[1]) for item in (low,mid,high)):
            return None
        if wide and _UID.fullmatch(raw[0][0]) and .88<=quality<=1:
            return wide[1]
        # 两档完整十位版式才可走下方的三框补读。笔画深浅改变边缘时取足两边留白。
        layout=_paired_layout(low,high)
        if not layout or layout[2]!=10 or mid and mid[2]!=10:
            return None
        light_menu=True
    first,end,count=layout[:3]
    # 原有地产等深色页面保留彩色裁剪。亮背景把前缀淹没时仅去除颜色，不二值化笔画，
    # 同一批城内 24 帧使用原框灰度识别均通过两区一致性检查，仍须各自达到原来的 0.88。
    if not ink.glyphs(0,139):
        strip=cv2.cvtColor(gray,cv2.COLOR_GRAY2BGR)
    # 地产页实测全文上、下各留 3 像素，纯数字各留 4 像素。冒号始终排除在数字框外。
    # 浅色菜单三个框右侧比原框多留一列。该版式的短框终点为 202，宽框为 216。
    edge=end+int(light_menu)
    boxes=[(44,16,edge+6,36),(first-5,15,edge+5,37)]
    if glare or light_menu:
        # 额外留出一位以上的空间，防止右侧数字被短框截断。宽行中连续数字也必须能独立核对。
        boxes.append((40,14,edge+20,38))
    crops=[enlarge(strip[y:b,x:r]) for x,y,r,b in _ink_boxes(boxes,layout,numeric=(1,))]
    rows,_=model.text_recognizer(crops)
    if (_contradiction(proof,whole,rows,numeric=(1,)) or rows is None
            or len(rows)!=len(crops) or not all(.88<=score<=1 for _,score in rows)):
        return None
    entire=_UID.fullmatch(_token(rows[0][0]))
    numbers=_token(rows[1][0])
    # 同批备用宽框也已在上方参加否决。正向读数只用完整前缀框与对应数字框。
    if (not entire or entire[1]!=numbers or len(numbers)!=count
            or wide and wide[1]!=numbers):
        return None
    if glare or light_menu:
        full=_UID.fullmatch(_token(rows[2][0]))
        prefix=re.match(r"UID[:：#]?([0-9]+)",raw[0][0],re.I) if raw else None
        if proof is not None and (full and full[1]!=numbers or prefix and len(prefix[1])==count and prefix[1]!=numbers):
            proof.disputed=True
        if not full or full[1]!=numbers or glare and not prefix:
            return None
        # 原图中读到的编号不得与三块独立读数冲突。延迟等尾随文字不参与生成编号。
        if prefix and prefix[1]!=numbers:
            return None
    return numbers


def _travel_check(ctx):
    """只给免费手动行程刷新与它自己的待机预检启用白底补读，不开放日常、月卡或收费权限。"""
    task=getattr(ctx,"task_id",None)
    return bool((task=="travel_read" or task=="preflight" and vars(ctx).get("_travel_preflight") is True)
                and not getattr(ctx,"paid",True) and not vars(ctx).get("_payment")
                and not vars(ctx).get("auto_monthly") and not vars(ctx).get("cost_token"))


def _hub_uid(ctx,strip,whole,*,proof=None,ink=None):
    """输入本次刷新行程的控制器与新角标。只在城中动向白底复核十位编号，返回一致的数字或空。"""
    # 棋盘下缘几乎全白，低对比的轮廓有时和右侧延迟合并。禁止用这条补读路径授权消费、进本或领取。
    if not _travel_check(ctx) or strip.shape!=(45,420,3):
        return None
    ink=ink or _StripInk(strip)
    if _uid_layout(strip,ink=ink) is not None:
        return None
    import numpy as np
    from modules.session.navigation import activity_marks
    gray=ink.gray
    # 原图中显现其他长度、边界的有效字形一律否决。两档顶帽对比度要求与场内原检查相同。
    layout=None
    for level in (75,85,95):
        found=ink.glyphs(7,level)
        if found and not _ten_glyphs(found):
            return None
        if found:
            layout=_paired_layout(layout,found) if layout else found
    # 一档都未分出字形才沿用经独立核验的十位白底版式，不按旧末位截断已量出的字形。
    (l,t,r,b),wide_box=_ink_boxes(((44,16,196,37),(35,12,225,40)),layout,ten=True)
    box=gray[t:b,l:r]
    end=layout[1] if layout else 195
    space=gray[18:35,end+3:end+26]
    # 实测三帧中位亮度为 239，白色字面与暗描边都可见。十位数字后方保留两位宽度的空白。
    # 整行的正常识别优先。不给可能截掉十一位以上数字的窄框提供身份依据。
    if (np.median(box)<218 or np.count_nonzero(box>=248)<200 or np.count_nonzero(box<180)<30
            or np.max(space)>=230 or np.std(space)>22):
        return None
    epoch=ctx.focus_epoch
    try:
        fresh=ctx._pixels()
    except RuntimeError as error:
        if not vision.dark_frame(error):
            raise
        from modules.recovery import incidents
        incidents.signal(ctx,"read",error=error,expected="自动号")
        return None
    if not activity_marks.hub(fresh):
        return None
    model=vision.reader()
    clean=cv2.cvtColor(gray,cv2.COLOR_GRAY2BGR)
    # 三个完整框都包含前缀和右侧空隙，两个纯数字框分别核实。五处都要达到原有的 0.88。
    boxes=((40,14,216,38),(43,14,209,38),(42,15,213,37),(83,15,201,37),(83,14,204,38))
    boxes=_ink_boxes(boxes,layout,numeric=(3,4),ten=True)
    def bigger(image):
        """使用和常规识别相同的三倍插值，返回只在内存中保留的局部图。"""
        return cv2.resize(image,None,fx=3,fy=3,interpolation=cv2.INTER_CUBIC)
    rows,_=model.text_recognizer([bigger(clean[y:b,x:r]) for x,y,r,b in boxes])
    if (_contradiction(proof,whole,rows,numeric=(3,4)) or rows is None
            or len(rows)!=len(boxes) or any(not .88<=q<=1 for _,q in rows)):
        return None
    digits=_token(rows[-1][0])
    if not re.fullmatch(r"[0-9]{10}",digits):
        return None
    for index,(text,_) in enumerate(rows):
        value=_token(text)
        group=_UID.fullmatch(value) if index<3 else None
        candidate=group[1] if group else value if index>=3 else None
        if candidate!=digits:
            if proof is not None and candidate and re.fullmatch(r"[0-9]{10}",candidate):
                proof.disputed=True
            return None
    # 多留出约两位空白，独立定位完整行。整块若已存在其他明确编号则拒绝，禁止靠多数表决压过冲突。
    left,top,right,bottom=wide_box
    wide,_=model(bigger(clean[top:bottom,left:right]))
    if not wide or _contradiction(proof,lambda:wide,explicit=digits) or len(wide)!=1:
        return None
    _,word,confidence=wide[0]
    line=_UID.fullmatch(_token(word))
    if not line or line[1]!=digits or not .78<=float(confidence)<=1:
        if proof is not None and line and line[1]!=digits and .78<=float(confidence)<=1:
            proof.disputed=True
        return None
    raw=whole()
    labels=[_token(t) for _,t,_ in raw or [] if "UID" in _token(t).upper()]
    if len(labels)>1 or labels and labels[0].upper().count("UID")!=1:
        return None
    if labels and (explicit:=re.match(r"UID[:：#]?([0-9]+)",labels[0],re.I)) and explicit[1]!=digits:
        if proof is not None and len(explicit[1])==10:
            proof.disputed=True
        return None
    ctx.check()
    if ctx.focus_epoch!=epoch or ctx.focus_pending.is_set():
        return None
    return digits
