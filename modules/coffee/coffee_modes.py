"""营业模式、关卡选择规则、单局报价与行程余额双读。"""

import re
import cv2
import numpy as np
from modules.control.vision import position,vision
from modules.coffee import coffee_locate as locate


# 沿用国服 1080p 原价签的两个余额区域及双读置信门限。扣款核对也必须读到完整的 /300。
_WALLET=((1629,37,1723,84),(1630,44,1722,79))
_TOPICS={"daily":"coffee","peak":"peak","fast":"fast"}


def _funds(words):
    """只返回同一帧两个裁剪框都可信、相同且不超过 300 的完整行程值，其他返回空。"""
    if len(words)!=2 or any(not .71<=q<=1 for _,q in words):
        return None
    values={vision.decimal_text(s).replace("／","/") for s,_ in words}
    if len(values)!=1:
        return None
    total=re.fullmatch(r"(0|[1-9][0-9]{0,2})/300",values.pop())
    return int(total[1]) if total and int(total[1])<=300 else None


# 与导航、现场识别和任务回执共用的页面名称。锁定原因直接取自本机的峰值页。
# 简中 1080p 实机依次切换七关核对。只用于说明和整趟额度上限，开局必须重读原关本次价签。
OBSERVED_PRICES=(4,4,6,6,15,15,20)
DAILY_LEVELS=len(OBSERVED_PRICES)
MAX_BUDGET=sum(OBSERVED_PRICES)
ADVANCE="自动推关"
DAILY = "日常营业"
PEAK = "峰值营业"
PEAK_LOCKED = "峰值营业 · 需要通关经典模式"
REWARD = "营业奖励待领取"
# 本局原票确认从未领取，零道具失败页已正常退出。供单局结果和界面共同识别。
UNMET = "营业未达标，行程未扣，不再重开"
# 结算动画中常先看见“重新挑战”或领取按钮。此标记只允许等新帧，不能用来授权领取或退出。
SETTLING = "营业结算正在显示"


def _check_plan(mode, level, resume):
    """校验营业模式、从 1 开始的关卡和接手开关。合法时无返回值，冲突时拒绝执行。"""
    if mode not in ("daily", "peak", "fast") or type(resume) is not bool:
        raise ValueError("咖啡营业模式或接手开关不正确")
    if level is not None and (type(level) is not int or not 1 <= level <= 7
                              or mode != "daily" or resume):
        raise ValueError("仅新开日常营业可指定第 1 至 7 关")
    if mode == "fast" and resume:
        raise ValueError("五杯速刷须从第一杯开始计数，不能接手")


def level_index(levels, mode, level=None):
    """按已开放各关星数、模式和可选关号返回列表下标。全部有星且未指定时返回空。"""
    _check_plan(mode, level, False)
    if mode == "peak":
        raise ValueError("峰值营业没有日常选关列表")
    # 锁定之后的关卡不属于列表。模糊星数不能按尚未通关处理。
    if not levels or len(levels) > 7 or any(type(n) is not int or not 0 <= n <= 3 for n in levels):
        raise RuntimeError("没有读清已开放关卡和星数，未开局")
    if mode == "fast":
        level = 7
    if level is not None:
        if level > len(levels):
            raise RuntimeError(f"第 {level} 关未解锁，未开局")
        return level - 1
    return next((i for i, stars in enumerate(levels) if stars == 0), None)


def _valid(frame):
    """检查传入值是否为 1080p 三通道标准截图，返回布尔值。禁止在缩放错位时发出输入。"""
    return isinstance(frame, np.ndarray) and frame.shape == (1080, 1920, 3) and frame.dtype == np.uint8


def _read(frame,boxes,*,pattern=None,minimum=.60,single=None):
    """保留首读框序。金额沿用原判据，弱数字仅在同框按字段格式复核，不改变数字。"""
    if pattern is None:
        return vision.words_at(frame,*boxes)
    # 数值沿用原批次及分隔，不能把中间空格两边的两个数连在一起。
    if not boxes or any(not (0<=l<r<=1920 and 0<=t<b<=1080) for l,t,r,b in boxes):
        return ()
    words,_=vision.reader().text_recognizer([frame[t:b,l:r] for l,t,r,b in boxes])
    if words is None or len(words)!=len(boxes):
        return ()
    rows=tuple((vision.decimal_text(s),float(q)) for s,q in words)
    return locate.review_numbers(frame,boxes,rows,pattern,minimum,single=single)


def _icons(gray,*,settlement=False):
    """定位右上角实际纸券轮廓。图标会随余额位数改变位置，固定取景中心不能充当图标中心。"""
    box=(1696,39,1742,85) if settlement else (1582,39,1628,85)
    # 连通域需要在搜索端点外保留最大半张票，中心仍限于原栏扩展范围。
    l,t,r,b=position.expand((box[0]-24,box[1]-24,box[2]+24,box[3]+24))
    band=gray[t:b,l:r]
    # 1080p 纸券连通亮区约 36×36。只约束图形内部形状，周围各 150 的候选全部保留。
    # 联合两个亮度层处理光照。候选太多时保持歧义，不能用上次位置挑一个最像的。
    shapes=[]
    for light in (156,190):
        _,_,stats,_=cv2.connectedComponentsWithStats((band>light).astype(np.uint8),connectivity=8)
        for x,y,w,h,area in stats[1:]:
            if (not 25<=w<=46 or not 25<=h<=46 or not .70<=w/h<=1.38 or area<280
                    or x==0 or y==0 or x+w>=r-l or y+h>=b-t):
                continue
            cx,cy=l+int(x)+int(w)//2,t+int(y)+int(h)//2
            if not position.inside(cx,cy,box) or not (23<=cx<=1897 and 23<=cy<=1057):
                continue
            if not any(abs(cx-u)<w/2 and abs(cy-v)<h/2 for u,v in shapes):
                shapes.append((cx,cy))
    return shapes


def _ticket_value(frame,cx,cy):
    """先用实测票根和同一行金色加号分隔余额。返回是否找到边界及本帧完整读数，冲突不降级。"""
    # 两位时加号中心距纸券约 120，三位约 133。外侧圆弧不属于分母，不能因裁切形成第四位零。
    left,top=cx+16,cy-23
    if top<0 or cy+23>1080 or left>=1920:
        return False,None
    band=frame[top:cy+23,left:min(cx+171,1920)]
    gray=cv2.cvtColor(band,cv2.COLOR_BGR2GRAY)
    ink=np.uint8(gray>156)
    parts=cv2.connectedComponentsWithStats(ink)[2][1:].tolist()
    plus=[]
    for x,y,w,h,n in parts:
        if (not 13<=w<=24 or not 13<=h<=24 or not .16<=n/(w*h)<=.50
                or abs(top+y+h//2-cy)>h//2 or x<w):
            continue
        shape=ink[y:y+h,x:x+w]
        if shape.sum(axis=0).max()<h*.75 or shape.sum(axis=1).max()<w*.75:
            continue
        b,g,r=band[y:y+h,x:x+w][shape>0].mean(axis=0)
        if r-b>18 and g-b>12:
            plus.append(x)
    if not plus:
        return False,None
    if len(plus)!=1:
        return True,None
    # 文字的左右边界取自同一行真实亮笔画，保留分子所有位数，不取尾数、上次值或预期费用。
    start=plus[0]
    strokes=[(x,y,w,h) for x,y,w,h,n in parts if n>=6 and 0<x<start and h>=3]
    if not strokes:
        return True,None
    l=min(x for x,y,w,h in strokes)
    r=max(x+w for x,y,w,h in strokes)
    t=min(y for x,y,w,h in strokes)
    b=max(y+h for x,y,w,h in strokes)
    if l<2 or start-r<4 or not 14<=b-t<=32 or not 41<=r-l<=116:
        return False,None
    boxes=tuple(dict.fromkeys((left+max(1,l-d),top+max(0,t-d),left+min(start-2,r+d),top+min(len(band),b+d))
                              for d in (2,3,5,6,8)))
    rows=_read(frame,boxes,pattern=r"[0-9]+/[0-9]+",minimum=.71)
    values=[s.replace("／","/") for s,q in rows if .71<=q<=1 and re.fullmatch(r"[0-9]+[/／][0-9]+",s)]
    if len(values)<2 or len(set(values))!=1 or not re.fullmatch(r"(?:0|[1-9][0-9]{0,2})/300",values[0]):
        return True,None
    # 额外检测整条数值，遇到完整、与小框不同且在加号之前结束的数字必须拒绝。
    area=(left-1,top,left+start-2,top+len(band))
    labels=vision.sections(frame,(area,)).labels
    for label in labels:
        text=vision.decimal_text(label.text).replace("／","/")
        if label.confidence>=.71 and re.fullmatch(r"[0-9]+/[0-9]+",text) and text!=values[0]:
            return True,None
    amount=int(values[0].split("/")[0])
    return True,amount if amount<=300 else None


def _wallet(frame,cx,cy):
    """余额和纸券实测位置互证。多个小框读到相同尾数也不能省去完整分子及分母的定位。"""
    anchored,value=_ticket_value(frame,cx,cy)
    if anchored:
        return value
    # 纸券与右上角数字同一行，完整三位且无前导零时不可能是合法余额的截短后缀。
    boxes=tuple((cx+a,cy+t,min(1920,cx+b),cy+u) for a,t,b,u in
                ((24,-25,118,22),(25,-18,117,17),(23,-23,122,21),(23,-19,120,19))
                if 0<=cy+t<cy+u<=1080 and cx+a<1920)
    if len(boxes)<2:
        return None
    words=_read(frame,boxes,pattern=r"[0-9]+/[0-9]+",minimum=.71)
    pattern=r"(?:0|[1-9][0-9]{0,2})/300"
    # 先汇齐当前栏的分子和分母，再校验 /300。不能先滤掉另一个完整读数使冲突消失。
    fractions=r"[0-9]+/[0-9]+"
    valid=[s.replace("／","/") for s,q in words if .71<=q<=1 and re.fullmatch(fractions,s.replace("／","/"))]
    seen=set(valid)
    if len(seen)>1 or any(not re.fullmatch(pattern,v) for v in seen):
        return None
    if len(valid)>=2 and len(valid[0].split("/")[0])==3:
        value=valid[0]
    else:
        # 用固定参考栏的四边各 150 找完整实测框，数字和图标须同属当前行程栏。
        value=vision.local_value(frame,_WALLET,fractions,min_score=.71,require_bounds=True)
        if not value or not re.fullmatch(pattern,value) or seen and value not in seen:
            return None
        found=[v for v in vision.measured_labels(frame,_WALLET[0])
               if vision.decimal_text(v.text)==value and v.bounds and v.confidence>=.71]
        if len(found)!=1:
            return None
        left,top,right,bottom=found[0].bounds
        if left<=cx or top>=cy+23 or bottom<=cy-23:
            return None
    amount=int(value.split("/")[0])
    return amount if 0<=amount<=300 else None


def _ticket_center(gray,peak,cx,cy):
    """缩放本帧完整纸券，在关名(或峰值)对应的标题栏附近寻找唯一相同图标。"""
    icon=cv2.resize(gray[cy-23:cy+23,cx-23:cx+23],(30,30),interpolation=cv2.INTER_AREA)
    if icon.std()<25:
        return None
    area=_ticket_area(peak)
    hit=position.find_template(gray,locate.template_area(area,icon),icon,min_score=.76,gap=.08)
    return hit if hit and position.inside(*hit[:2],area) else None


def _ticket_area(peak):
    """开局小票的名义栏，纸券与独立金额各自从此基准定位。"""
    return (1710,286,1830,344) if peak else (724,232,1234,285)


_CONFLICT=object()


def _price_ink(tile,gray):
    """单价正常为浅色，行程不足时改用红字。仅在同一纸券右侧、同一数字行里取笔画。"""
    # 国服第七关实读 5/300，红色 20 的灰度高亮点为零，红通道可见两枚宽 12 高 16 的字形。
    blue,green,red=cv2.split(tile.astype(np.int16))
    shortage=(red>155)&(red-green>40)&(red-blue>40)
    return (gray>155)|shortage,shortage


def _price_at_ticket(frame,gray,peak,x,y):
    """返回单价、是否已有双读及红字状态。缺笔返回空，冲突单列。只有缺读允许同帧重定位。"""
    if y<22 or y+22>1080 or x+60>1920:
        return None
    # 先确认整行笔画没有在竖向取景边缘截断。截断交给实测字框，不能把尾数当作完整价签。
    band=gray[y-13:y+14,x+14:x+60]
    ink,red=_price_ink(frame[y-13:y+14,x+14:x+60],band)
    strokes=ink.sum(axis=0)
    seen=np.flatnonzero(strokes>=2)
    if not len(seen) or strokes.max()<7 or seen[-1]==len(strokes)-1:
        return None
    # 单价一至两位。用本行完整笔画的实际宽度和高度判位数，不能依赖右边缘距原点几像素。
    first,last=int(seen[0]),int(seen[-1])
    if ink[[0,-1],first:last+1].sum(axis=1).max()>=2:
        return None
    width=last-first+1
    if 4<=width<=15:
        digits=1
        boxes=((x+14,y-18,x+34,y+17),(x+16,y-14,x+33,y+17)) if peak else (
            (x+16,y-18,x+33,y+19),(x+15,y-18,x+36,y+19))
    elif 17<=width<=32:
        half=first+width//2
        if strokes[first:half].max()<7 or strokes[half:last+1].max()<7:
            return None
        digits=2
        boxes=((x+14,y-18,x+48,y+19),(x+15,y-16,x+47,y+17))
    else:
        return None
    left,right=x+14+first,x+15+last
    choices=tuple(dict.fromkeys((*boxes,(left-3,y-17,right+4,y+18),(left-2,y-15,right+3,y+17))))
    complete=tuple(box for box in choices if box[0]<=left and box[2]>=right and box[2]<=1920)
    # 同帧独立裁框。完整读数有冲突时，不能靠取多数给出许可。
    if not complete:
        return None
    words=_read(frame,complete,pattern=r"[0-9]+",single=.45)
    # 以读出的位数选置信门槛，不能因为预估是双位数就丢掉另一框可信的单个数字。
    values=[s for s,q in words if (.45 if len(s)==1 else .60)<=q<=1 and re.fullmatch(r"[0-9]+",s)]
    if not values:
        return None
    if len(set(values))>1 or len(values[0])!=digits or values[0][0]=="0":
        return _CONFLICT
    return int(values[0]),len(values)>=2,bool((red.sum(axis=0)>=7).any())


def _price(frame,gray,peak,x,y):
    """返回完整单价与当前数字内的红色不足提示。移位后两项都跟随实测字框。"""
    fast=_price_at_ticket(frame,gray,peak,x,y)
    if fast is _CONFLICT:
        return None
    if fast is not None and fast[1]:
        return fast[0],fast[2]
    # 单价只从原价签栏扩展一次。票图已移位时再从票心扩展会漏掉另一端，且可能跨入无关行。
    l,t,r,b=_ticket_area(peak)
    core=(l+14,t-20,r+60,b+20)
    area=vision.text_area(core)
    labels=vision.measured_labels(frame,core)
    row=[]
    for item in labels:
        if (not item.bounds or not position.inside(item.x,item.y,core)
                or not any(c.isdecimal() for c in item.text)):
            continue
        left,top,right,bottom=item.bounds
        # 票券由完整 30×30 模板定位。数字应在纸券右侧，所处文字行与票券相交，无关数字不能补价。
        if left>x and top<y+15 and bottom>y-15:
            row.append(item)
    if len(row)!=1:
        return None
    item=row[0]
    left,top,right,bottom=item.bounds
    value=vision.decimal_text(item.text)
    if (not re.fullmatch(r"[1-9][0-9]?",value)
            or fast is not None and int(value)!=fast[0]
            or left<=area[0] or top<=area[1] or right>=area[2] or bottom>=area[3]
            or any(t is not item and x<t.x<left and top<=t.y<bottom for t in labels)):
        return None
    # 纸券与读出的第一位之间若还有成列价格笔画，不能用后面的独立数字替代整笔报价。
    if left>x+15:
        prior=frame[top:bottom,x+15:left]
        earlier,_=_price_ink(prior,gray[top:bottom,x+15:left])
        if (earlier.sum(axis=0)>=7).any():
            return None
    # 再核实该行笔画确实独立，没有把截掉的十位、右边的加号或下一栏拼到同一数字。
    crop=gray[top:bottom,left:right]
    if not crop.size:
        return None
    pixels,red=_price_ink(frame[top:bottom,left:right],crop)
    ink=pixels.sum(axis=0)
    cols=np.flatnonzero(ink>=2)
    if not len(cols) or ink.max()<7:
        return None
    width=int(cols[-1]-cols[0])+1
    if not (4<=width<=15 if len(item.text)==1 else 17<=width<=32):
        return None
    boxes=tuple((left-dx,top-dy,right+dx,bottom+dy) for dx,dy in ((0,0),(2,2),(3,4))
                if x<left-dx and top-dy>=0 and right+dx<=1920 and bottom+dy<=1080)
    if len(boxes)<2:
        return None
    # 重定位后必须再得两份达到 0.60 的完整价格。0.45 的单字只作冲突否决，不能计为已读齐。
    if not .60<=vision.ocr_review.measured(frame,item,(item.text,),.60).confidence<=1:
        return None
    actual=_read(frame,boxes,pattern=r"[0-9]+")
    if any(s!=value and (.45 if len(s)==1 else .60)<=q<=1 and any(c.isdecimal() for c in s)
           for s,q in actual):
        return None
    if sum(s==value and .60<=q<=1 for s,q in actual)<2:
        return None
    return int(value),bool((red.sum(axis=0)>=7).any()) or bool(fast and fast[2])


def _read_with_center(frame,peak):
    """分开检查真实行程图标、余额、关卡小票和数字，返回报价、缺项代号及同帧实测大票中心。"""
    if not _valid(frame):
        return None,"frame",None
    gray=cv2.cvtColor(frame,cv2.COLOR_BGR2GRAY)
    choices=_icons(gray)
    if not choices:
        return None,"icon",None
    pairs=[]
    for cx,cy in choices:
        match=_ticket_center(gray,peak,cx,cy)
        if match is not None:
            # 亮块数量不能代替真票筛选。两张实际模板同时匹配时才算歧义。
            if pairs:
                return None,"icon",None
            pairs.append((cx,cy,match))
    if len(pairs)!=1:
        return None,"icon",None
    cx,cy,(x,y,_)=pairs[0]
    total=_wallet(frame,cx,cy)
    if total is None:
        return None,"wallet",None
    priced=_price(frame,gray,peak,x,y)
    if priced is None:
        return None,"digits",None
    cost,shortage=priced
    # 只按当前识别的完整价签否决矛盾。不能再用移动前的空框复核不足提示。
    if shortage and cost<=total:
        return None,"digits",None
    return (cost,total),"ok",(cx,cy)


@locate.memo_frame
def daily_with_point(frame):
    """行程更新与咖啡列表共用同一次找票、缩放匹配和数值读数。"""
    return _read_with_center(frame,False)


def _daily_read(frame):
    return daily_with_point(frame)[:2]


@locate.memo_frame
def _peak_read(frame):
    return _read_with_center(frame,True)[:2]


def quote_issue(frame,peak=False):
    """只供原帧诊断。只返回缺项，无权用这次重读开始、领奖或推算余额。"""
    # 缺项和报价取自同一帧的同一次判断，避免诊断重跑整套 OCR 后才记录首错。
    return (_peak_read if peak else _daily_read)(frame)[1]


def _quote(frame,peak):
    """只有本次画面的两个纸券、余额和完整金额均明确时交付报价。"""
    return (_peak_read if peak else _daily_read)(frame)[0]


def daily_quote(frame):
    """读取日常标题旁的标价，返回（行程点数，余额）或空。读取本身不授予开局权限。"""
    return _quote(frame, False)


def peak_quote(frame):
    """读取峰值右侧标价，返回（行程点数，余额）或空。锁定页面的报价也仅供查看。"""
    return _quote(frame, True)
