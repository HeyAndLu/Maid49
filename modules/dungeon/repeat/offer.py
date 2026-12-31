"""奖励页实际布局。按本帧两行完整报价、单选圆点和按钮复核，不从预算或上帧猜选择。"""
from dataclasses import dataclass
import re
import threading
import weakref

import cv2

from modules.control.vision import position, vision
from modules.dungeon import locating

BALANCE_BOX=(1742,45,1836,78)
INSTRUCTION_BOX=(605,342,945,406)
INSTRUCTIONS=tuple("可消耗精力领取对应奖励"+comma+"请确认是否领取" for comma in ("，",",",""))
ROWS_BOX=(687,430,970,662)
PRICES={30:(774,461,913,496),60:(774,596,951,631)}
CLAIM_BOX=(1063,741,1201,784)
AMOUNT=r"(?:0|[1-9][0-9]{0,2})/[1-9][0-9]{1,2}"
# 行前图标可能被单独切出。只在完整的消耗数、获取文字和倍数均可辨时确认本行。
ROW=re.compile(r"(?:消耗)?[×xX]?([0-9]+)获取(?:([0-9]+)倍)?奖励")
LAST=threading.local()


@dataclass(frozen=True)
class Panel:
    page: object
    rows: tuple
    claim: object
    balance: int | None
    selected: int | None
    conflict: bool

    def button(self,amount):
        if not self.claim or self.conflict or not self.selected or amount not in PRICES:
            return None
        if amount==self.selected:
            return self.claim
        return self.rows[0 if amount==30 else 1]


class _RowConflict(ValueError):
    """只有两份完整的同行报价不一致才是硬冲突。"""


def _row_text(frame,item):
    """实际精力图标有时识别成汉字。仅复核行尾完整乘号、单价、获取文字及倍数，数字不容错。"""
    if ROW.fullmatch(item.text) or not item.bounds:
        return item
    line=re.fullmatch(r"[^0-9]{0,2}消耗[^0-9xX×]{0,3}([×xX][0-9]+获取(?:[0-9]+倍)?奖励)",item.text)
    if not line or not position.inside(item.x,item.y,ROWS_BOX):
        return item
    word=line[1]
    l,t,r,b=item.bounds
    # 常规字高约 21。按本帧首段字数和整行宽度另取一组留白，避免图标合框后截掉乘号。
    left=max(l,r-len(word)*20+15)
    measured=max(l,r-round((r-l)*len(word)/len(item.text)))
    crops=tuple(dict.fromkeys(box for d in (0,2,4,6) for box in (
        (max(l,left-d),max(0,item.y-19),min(1920,r+8+d),min(1080,item.y+19)),
        (max(l,measured-d),max(0,t-3),min(1920,r+4+d),min(1080,b+3))) if box[0]<r))
    verified=[]
    for box,(raw,q) in zip(crops,vision.words_at(frame,*crops)):
        if q<.62:
            continue
        if raw==word:
            verified.append(box[0])
        elif ROW.fullmatch(raw) and ROW.fullmatch(raw).groups()!=ROW.fullmatch(word).groups():
            raise _RowConflict("本行价签与独立取景冲突，未领取")
    if len(verified)<2:
        return item
    left=min(verified)
    return vision.Label(word,(left+r)//2,item.y,item.confidence,bounds=(left,t,r,b))


def _rows(page,frame,*,unit=30):
    """两行的扩展区互相覆盖，按真实上下顺序和完整数值区分，不以预期费用过滤异价。"""
    found=[]
    for item in page.labels:
        if not position.inside(item.x,item.y,ROWS_BOX):
            continue
        try:
            item=_row_text(frame,item)
        except _RowConflict:
            return (),True
        match=ROW.fullmatch(item.text)
        if match and item.confidence>=.62:
            found.append((item,match.groups()))
    found.sort(key=lambda pair:pair[0].y)
    if any(values not in ((str(unit),None),(str(unit*2),"2")) for _,values in found):
        return (),True
    if len(found)!=2:
        return (),len(found)>2
    (one,a),(two,b)=found
    if a!=(str(unit),None) or b!=(str(unit*2),"2"):
        return (),True
    if not all(locating.measured(t) and position.inside(t.x,t.y,PRICES[cost])
               for t,cost in ((one,30),(two,60))):
        return (),False
    if one.bounds[3]>=two.bounds[1]:
        return (),False
    return (one,two),False


def _selected(frame,rows,*,unit=30):
    """只认原两行右侧的一对单选点。检索区域可重叠，归属由行中心、顺序、同列和相反选态共同决定。"""
    if len(rows)!=2:
        return None
    one,two=rows
    l,t,r,b=position.expand((1290,453,1338,637))
    region=frame[t:b,l:r]
    # 沿用 7×7 金色实心及暗色空心门槛，按实际有色小块寻找圆心。过渡色不能当成另一个选项。
    gold=cv2.inRange(region,(0,126,156),(255,255,255))
    stats=cv2.connectedComponentsWithStats(gold)[2][1:]
    gap=two.y-one.y
    candidates=[]
    lit=set()
    # 两个点分别找实测中心。空心环的内外边可能各有一条轮廓，只把它们用于定位暗芯。
    rings=[]
    outlines=cv2.findContours(cv2.inRange(region,(0,0,0),(98,98,98)),cv2.RETR_LIST,cv2.CHAIN_APPROX_SIMPLE)[0]
    for outline in outlines:
        u,v,w,h=cv2.boundingRect(outline)
        if 7<=w<=46 and 7<=h<=46 and max(w,h)<=1.7*min(w,h):
            rings.append((l+u+w//2,t+v+h//2,w,h))

    def edged(cx,cy,center):
        # 四边都须出现明显色差，不能将暗的面板背景当空心圈。
        patch=frame[cy-18:cy+19,cx-18:cx+19]
        if patch.shape!=(37,37,3):
            return False
        sides=(patch[:13,15:22],patch[24:,15:22],patch[15:22,:13],patch[15:22,24:])
        return all((abs(side.astype(float)-center)>34).any(axis=2).sum()>=3 for side in sides)

    dots=((1311,474,1318,481),(1311,610,1318,617))
    for left,top,width,height,area in stats:
        if (not 7<=width<=46 or not 7<=height<=46 or max(width,height)>1.7*min(width,height)
                or area<28):
            continue
        x,y=int(l+left+width//2),int(t+top+height//2)
        if x<=max(one.bounds[2],two.bounds[2]):
            continue
        # 只按实际两行中线区分归属，扩区重叠时仍须一明一暗。
        first=abs(y-one.y)<gap/2
        second=abs(y-two.y)<gap/2
        if first==second:
            continue
        index=0 if first else 1
        if not position.inside(x,y,dots[index]):
            continue
        active=frame[y-3:y+4,x-3:x+4].mean(axis=(0,1))
        if not (active[2]>155 and active[1]>125 and edged(x,y,active)):
            continue
        lit.add(index)
        other=rows[1-index]
        def empty_ring(cx,cy):
            if (not position.inside(cx,cy,dots[1-index]) or cx<=max(one.bounds[2],two.bounds[2])
                    or abs(cy-other.y)>=gap/2):
                return False
            empty=frame[cy-3:cy+4,cx-3:cx+4].mean(axis=(0,1))
            return empty.max()<74 and edged(cx,cy,empty)
        # 同列两点的横向轮廓必须重叠。多个不同空心圈不得择近猜选态。
        matches=[(cx,cy,w,h) for cx,cy,w,h in rings
                 if 2*abs(cx-x)<width+w and empty_ring(cx,cy)]
        if matches:
            if (max(cx-w//2 for cx,cy,w,h in matches)>=min(cx+w//2 for cx,cy,w,h in matches)
                    or max(cy-h//2 for cx,cy,w,h in matches)>=min(cy+h//2 for cx,cy,w,h in matches)):
                return None
        elif not empty_ring(x,y+other.y-rows[index].y):
            # 边缘断开时可按行距取原位置，仍须通过对侧实测暗芯和四向边缘。
            continue
        amount=unit if first else unit*2
        # 同一个圆可能同时检测到外环和内芯。仅合并中心互在 7×7 芯内的同档命中。
        if not any(v==amount and abs(x-a)<=3 and abs(y-b)<=3 for a,b,v in candidates):
            candidates.append((x,y,amount))
    return candidates[0][2] if len(lit)==1 and len(candidates)==1 else None


def _balance(frame,page):
    """保留零余额与完整分母。金额冲突不得按多数消解，缺字仅重读右上同一格。"""
    labels=[m for m in page.labels if position.inside(m.x,m.y,BALANCE_BOX) and m.confidence>=.65
            and re.fullmatch(AMOUNT,locating.meter_text(m.text))]
    if len(labels)>1:
        return None,True
    text=locating.meter_text(labels[0].text) if labels else None
    if text and not text.endswith("/240"):
        return None,True
    # local_value 以所有输入框的并集再扩 150。仅给原栏和栏内留白变化，实际字框由它定位后复读。
    # 不能把已经平移的实测框再送进去扩一圈，或用同一金额过滤相邻数字。
    l,t,r,b=BALANCE_BOX
    boxes=(BALANCE_BOX,(l,t+1,r,b-1),(l,t+2,r,b-2))
    raw=vision.local_value(frame,boxes,AMOUNT,min_score=.65,require_bounds=True,meter_icon=True)
    if not raw:
        if labels and locating.measured(labels[0]):
            l,t,r,b=labels[0].bounds
            boxes+=tuple((max(0,l-x),max(0,t-y),min(1920,r+x),min(1080,b+y)) for x,y in ((4,3),(9,5),(14,7)))
        values={locating.meter_text(s) for s,q in vision.words_at(frame,*boxes)
                if q>=.65 and re.fullmatch(AMOUNT,locating.meter_text(s))}
        if text:
            values.add(text)
        return None,len(values)>1
    if text and raw!=text or not raw.endswith("/240") or int(raw.split("/")[0])>240:
        return None,True
    return int(raw.split("/")[0]),False


def result_balance(frame):
    """返回右上角的实读值、冲突和数字是否出现。可见但不完整须重读，不能冒充无余额界面。"""
    cached=getattr(LAST,"result",None)
    if cached and cached[0]() is frame and not frame.flags.writeable:
        return cached[1]
    result=_result_balance(frame)
    # 公共结账与后继按钮可能再次询问同一张成功页。只复用本图测量，不缓存票据或结论。
    if not frame.flags.writeable:
        LAST.result=(weakref.ref(frame),result)
    return result


def _result_balance(frame):
    page=vision.Page(vision.measured_labels(frame,BALANCE_BOX)).safe()
    # 斜杠或分母可能单独漏读。残缺数字只否决“此页不显示余额”，绝不提供核销值。
    def fragment(text):
        return bool(re.search(r"[0-9０-９/／]",text))
    visible=[t for t in page.labels if position.inside(t.x,t.y,BALANCE_BOX) and fragment(t.text)]
    if not visible:
        # 检测漏掉一整行时，固定框只作为“仍有数字”的否决证据，不凭它核销精力。
        hints=vision.words_at(frame,BALANCE_BOX,(1733,40,1846,83))
        present=any(score>=.65 and fragment(word) for word,score in hints)
        return None,False,present
    values=[t for t in visible if re.fullmatch(AMOUNT,locating.meter_text(t.text))]
    if len(visible)!=1 or len(values)!=1 or not locating.measured(values[0]):
        return None,len(values)>1,True
    # 弱读仅在原实测框补一次。不得用领前余额、费用或预期扣差选数。
    item=values[0]
    word=locating.meter_text(item.text)
    checked,q=locating.review_field(frame,item.bounds,(word,item.confidence),AMOUNT,.65)
    if checked!=word or not .65<=q<=1:
        return None,False,True
    value,conflict=_balance(frame,page)
    if value is not None and word!=f"{value}/240":
        return None,True,True
    return value,conflict,True



def panel_area(*boxes):
    """合并正文和同层控件的完整取景，避免重叠小块再切出半行。各项中心仍按原框各轴 ±150 判定。"""
    areas=(vision.text_area(INSTRUCTION_BOX),*(vision.text_area(box) for box in boxes))
    return (min(a[0] for a in areas),min(a[1] for a in areas),
            max(a[2] for a in areas),max(a[3] for a in areas))


def read(frame):
    """每张原图只在此时冻结。临按新取的图也按对象复用，换图必须重读全部证据。"""
    if frame.flags.writeable:
        frame.setflags(write=False)
    # 按下前会在原报价帧与临按新帧间多次比较，单项缓存会反复挤掉另一帧导致凭据过期。
    # 只保留当前线程这两份不可写对象的弱引用。任何新画面都从图像重新识别，绝不继承旧值。
    cached=getattr(LAST,"panels",())
    for ref,answer in cached:
        if ref() is frame:
            return answer
    # text_area 已扩展一次并为端点上的整行笔画留边，不能再经 regions 二次放大。
    page=vision.sections(frame,(vision.text_area(BALANCE_BOX),panel_area(ROWS_BOX,CLAIM_BOX))).safe()
    rows,conflict=_rows(page,frame)
    claim=locating.target(frame,page,("领取奖励",),CLAIM_BOX)
    if claim and rows and claim.bounds[1]<=rows[1].bounds[3]:
        claim=None
    balance,disputed=_balance(frame,page) if rows else (None,False)
    chosen=_selected(frame,rows) if claim and rows and not conflict and not disputed else None
    result=Panel(page,rows,claim,balance,chosen,conflict or disputed)
    LAST.panels=((weakref.ref(frame),result),)+tuple((ref,value) for ref,value in cached if ref() is not None)[:1]
    return result


def same_control(base,fresh,amount,*,point=None):
    """只复核同笔凭据。提供临按实点时，明确移位以 NavChanged 撤销未发动作。"""
    a,b=read(base),read(fresh)
    if not a.selected or a.selected!=b.selected or a.balance is None or a.balance!=b.balance:
        return False
    old,current=a.button(amount),b.button(amount)
    if not old or not current or old.text!=current.text:
        return False
    actual=(old.x,old.y) if point is None else point
    if not locating.contains(old,actual):
        return False
    if locating.contains(current,actual):
        return True
    if point is not None and locating.measured(current):
        from modules.control.evidence import NavChanged
        error=NavChanged("同一奖励行或领取控件已移出原点，未提交")
        error.frame=fresh
        raise error
    return False
