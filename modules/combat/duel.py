"""材料、行装和手法历练共用的战斗循环。进本后分别按配队轮切或快速打法实时决策。"""
from modules.recovery import clicks, incidents, restart, retrying
from dataclasses import dataclass, field
import math
import re
import time
import threading
import weakref

import cv2
import numpy as np

from modules.control.vision import position, vision
from modules.control.evidence import SkillDimmed
from modules.combat import combat
from modules.management.orchestration import feedback
from modules.combat.rotation import Rotation


# 所有区域使用 desktop.normalize 的 1920×1080 坐标。取角标文字，不把整张图交给文字模型。
CLOCK = (926,154,1020,194)
OBJECTIVE = (70,246,285,293)
BOSS = (897,28,1024,62)
SIMPLE = (1808,487,1888,531)
# 时钟图标、左侧目标固定部分及右边操作提示在动画外稳定。变化的计时数字不参与模板匹配。
ANCHORS = ((899,163,928,191),(74,252,208,289),(1806,492,1889,527))
# 战斗计时以分钟、秒和百分秒显示。仅允许两种历练最长三分钟和补零时间。
TIME = re.compile(r"0[0-3][:：][0-5]\d[.．:：][0-9]{2}")
SAMPLE_INTERVAL=.033  # 沿用实战循环的最短采样间隔，持键临近截止时也按这个周期避开读字。


# 搜索只用同一帧。短时缓存只存战斗锚点与弱引用，不记录原图或无关区域。
_marks=threading.local()
MODE_BOXES=(SIMPLE,(1808,490,1888,528),(1740,490,1830,528),(1744,489,1831,530))
MODE_AREA=(1740,487,1889,531)
TIMER_TEXT=re.compile(r"0[0-9][:：][0-5][0-9][.．:：][0-9]{2}")
COUNT=re.compile(r"击败所有敌人[:：;；]?([0-9]{1,2})[/／]([0-9]{1,2})")


def uncompleted(rows):
    """独立战斗和复苏回读共用同一行完整计数，歧义或已完成为假，缺读为空。"""
    valid={m.groups() for text in rows if (m:=COUNT.fullmatch(text))}
    if len(valid)!=1:
        return False if valid else None
    done,total=valid.pop()
    return 0<=int(done)<int(total)<=99


def _anchors(frame):
    """首次入场或原框读不清才查目标、时钟和首领。重叠搜索区按文字类别唯一归属。"""
    cached=getattr(_marks,"last",None)
    if cached and cached[0]() is frame and not frame.flags.writeable:
        return cached[1]
    # 时钟与首领扩展区相交，合为一次检测；战斗目标不查左下方账号区。
    # 文字中心可到达搜索端点。额外留白只用于读全字形，one 仍限制在原区域各轴 150。
    areas=(vision.text_area(OBJECTIVE),vision.text_area((BOSS[0],BOSS[1],BOSS[2],CLOCK[3])))
    labels=vision.sections(frame,areas).labels
    def one(box,match):
        found=[v for v in labels if v.bounds and position.inside(v.x,v.y,box) and match(v.text)]
        if len(found)!=1:
            return None
        v=found[0]
        x,y,r,b=v.bounds
        if not any(l<x<r<u and t<y<b<d for l,t,u,d in areas):
            return None
        return v
    timer=one(CLOCK,TIMER_TEXT.fullmatch)
    goal=one(OBJECTIVE,lambda text:text.startswith("击败"))
    boss=one(BOSS,lambda text:text=="暴力讨债者" or bool(goal and len(text)>=2 and
             text.strip('“”"') in goal.text and not text.startswith("击败") and "敌人" not in text))
    result={CLOCK:timer,OBJECTIVE:goal,BOSS:boss}
    if not frame.flags.writeable:
        _marks.last=(weakref.ref(frame),result)
    return result


def _mode_box(frame,words=()):
    """读到经典或两处同名即放弃。弱读时只用右侧唯一完整模式字样及其实际框。"""
    if "经典模式" in words:
        return None
    hits=[box for box,word in zip(MODE_BOXES,words) if word=="简化模式"]
    if hits and len({box in MODE_BOXES[:2] for box in hits})==1:
        return hits[0]
    if hits:
        return None
    label=combat.local_text(frame,combat.MODES,MODE_AREA)
    if not label or label.text!="简化模式":
        return None
    return label.bounds


def _frame_memo(frame):
    """同线程只留最近一张只读图的有限局部读数。换图、可写图不借上次结果。"""
    if frame.flags.writeable:
        return {}
    prior=getattr(_marks,"memo",None)
    if prior and prior[0]() is frame:
        return prior[1]
    values={}
    _marks.memo=(weakref.ref(frame),values)
    return values


def read(frame, boxes, *, keycap=False):
    """批量读取固定位置的文字。仅中央推荐提示的第一个框允许按单字键帽判定。"""
    # 批次及顺序决定识字取景。只共用完全相同的一组，不能把不同批次拼成互证。
    boxes=tuple(tuple(box) for box in boxes)
    memo=_frame_memo(frame)
    key=("words",boxes,keycap)
    if key in memo:
        return list(memo[key])
    # 动态推荐帧不启用文字补读器。越界项保留原下标，避免负索引绕回或截半后当完整读数。
    height,width=frame.shape[:2]
    valid=[(i,frame[y:b,x:r]) for i,(x,y,r,b) in enumerate(boxes)
           if 0<=x<r<=width and 0<=y<b<=height and not (x<420 and b>1035)]
    rows=[("",0.)]*len(boxes)
    if valid:
        values,_=vision.reader().text_recognizer([tile for _,tile in valid])
        if values is not None and len(values)==len(valid):
            for (index,_),value in zip(valid,values):
                rows[index]=value
    result=[]
    for i,(raw,score) in enumerate(rows):
        word="".join(raw.split()).replace("：",":").replace("／","/")
        # 本机合成键帽的 E 约 0.42，Q 约 0.50，完整中文另行核对。禁止放宽金额、模式或页签。
        if keycap and i==0 and word in ("E","Ｅ","Q","Ｑ") and score>=.40:
            result.append("E" if word in ("E","Ｅ") else "Q")
        elif word in ("简化模式","暴力讨债者","跳跃","冲刺"):
            # 模式和首领名读不清交还入场定位。实时按键、计时和冲突提示不在这里跑第二个模型。
            result.append(word if vision.PAGE_SCORE<score<=1 else "")
        else:
            result.append(word if score>=.52 else "")
    if len(memo)<32 and not any(x<420 and b>1035 for x,_,_,b in boxes):
        memo[key]=tuple(result)
    return result


def _ten_target(frame,word):
    """实战锻炼快读残缺时，用实测任务行和不同留白重核十敌目标。冲突、完成或其他关均不通行。"""
    # 露天场景亮背景会干扰整行。先查原区域，必要时跟随检测行，不假定错字一定在末尾。
    label=_anchors(frame)[OBJECTIVE]
    boxes=[(72,251,285,290),(66,244,302,295)]
    readings=[word]
    if label and label.bounds:
        l,t,r,b=label.bounds
        readings.append(label.text)
        boxes.extend((max(0,l-u),max(0,t-v),min(1920,r+u),min(1080,b+v)) for u,v in ((0,0),(5,3),(9,5)))
    rows=vision.words_at(frame,*dict.fromkeys(boxes),pattern=COUNT,minimum=combat.TEXT_MIN)
    readings.extend(text for text,q in rows if q>=.55)
    counts={m.groups() for text in readings if (m:=re.search(r"([0-9]+)[/／]([0-9]+)",text))}
    if len(counts)!=1:
        return False
    done,total=counts.pop()
    if len(done)!=1 or total!="10":
        return False
    # 只有两个不同取景的完整行都支持同一计数才接受，整行和计数分别出现不能拼接成目标。
    return sum(bool(COUNT.fullmatch(text)) and vision.PAGE_SCORE<q<=1 for text,q in rows)>=2


def admission(frame, boss, *, known=False):
    """总是确认限时目标和关卡。只在从未核对模式的起点，额外识别右边的模式文字。"""
    # 十敌场没有首领名。已核实模式的普通场只读时钟和任务，和开场补读共用这组框。
    boxes=(CLOCK,OBJECTIVE,BOSS) if boss else (CLOCK,OBJECTIVE)
    values=read(frame,boxes if known else boxes+(SIMPLE,))
    timer,objective=values[:2]
    name=values[2] if boss else ""
    mode="简化模式" if known else values[-1]
    # 普通本只在快读缺项时定位实际行。gear 与 case_review 的专属核验自行取得原始读数。
    goal_format=COUNT
    if not TIMER_TEXT.fullmatch(timer) or not re.fullmatch(goal_format,objective) or boss and name!="暴力讨债者":
        marks=_anchors(frame)
        def corroborate(label,pattern):
            if not label or not re.fullmatch(pattern,label.text):
                return None
            l,t,r,b=label.bounds
            boxes=((l,t,r,b),(max(0,l-4),max(0,t-3),min(1920,r+4),min(1080,b+3)))
            # 已定位的字框不再扩 150。两份实测取景必须与原检测行读到同一完整值。
            readings=vision.words_at(frame,*boxes,pattern=pattern)
            if not all(q>=.60 and re.fullmatch(pattern,text) for text,q in readings):
                return None
            values={text.replace("：",":").replace("／","/") for text,_ in readings}
            value=values.pop() if len(values)==1 else None
            # 原目标行和局部复读对全角标点的处理不同。只折叠分隔符，不能改动计数。
            original=label.text.replace("：",":").replace("／","/")
            return value if value==original else None
        if not TIMER_TEXT.fullmatch(timer):
            timer=corroborate(marks[CLOCK],TIMER_TEXT) or timer
        if not re.fullmatch(goal_format,objective) and marks[OBJECTIVE]:
            candidate=corroborate(marks[OBJECTIVE],goal_format)
            # 原框可能已经完全离开任务行。保留真实的计数冲突，忽略不相交的无关文字。
            old_count=re.search(r"[0-9]+/[0-9]+",objective)
            l,t,r,b=marks[OBJECTIVE].bounds
            disjoint=r<=OBJECTIVE[0] or l>=OBJECTIVE[2] or b<=OBJECTIVE[1] or t>=OBJECTIVE[3]
            if (candidate and (objective in candidate or disjoint and "击败" not in objective)
                    and (not old_count or old_count[0]==re.search(r"[0-9]+/[0-9]+",candidate)[0])):
                objective=candidate
        if boss and name!="暴力讨债者":
            label=marks[BOSS]
            if (not label or label.text=="暴力讨债者" and label.confidence<=vision.PAGE_SCORE) and (
                    TIME.fullmatch(timer) and objective.endswith("0/1")):
                # 只在入场已有本关单敌计数和时钟时重定位缺字的首领名。其他完整姓名不替换。
                label=combat.local_text(frame,("暴力讨债者",),BOSS)
            if label and label.text=="暴力讨债者" and vision.PAGE_SCORE<label.confidence<=1:
                l,t,r,b=label.bounds
                disjoint=r<=BOSS[0] or l>=BOSS[2] or b<=BOSS[1] or t>=BOSS[3]
                # 仅舍去旧框中的计时或纯标点噪声，不以搜索结果覆盖另一完整姓名。
                if name in label.text or disjoint and not re.search(r"[一-鿿]",name):
                    name=label.text
    # 只在另一处已有入场证据时补读窄框，避免把加载页当作战斗。完整零时钟不允许被替换。
    if not TIMER_TEXT.fullmatch(timer) and ("击败" in objective or boss and name=="暴力讨债者"):
        # 与行装 combat_ready 共用同一计时栏的内外裁剪，两个有效值冲突时放弃本帧。
        clocks=read(frame,((925,157,1023,192),(923,152,1026,197)))
        valid={value for value in clocks if TIME.fullmatch(value)}
        if len(valid)==1:
            timer=valid.pop()
    if not TIME.fullmatch(timer) or not any(digit in "123456789" for digit in timer):
        return False
    if mode=="经典模式":
        return False
    if not known and mode!="简化模式":
        if not _mode_box(frame,read(frame,MODE_BOXES)):
            return False
        mode="简化模式"
    # 整行缺尾时才读同一任务栏。完整的已完成计数、其他目标及分歧不拿裁剪结果覆盖。
    partial="击败所有敌人".startswith(objective) or re.fullmatch(r"击败所有敌人:?\d*/?",objective)
    if partial:
        variants=read(frame,((72,251,285,290),(66,244,302,295)))
        complete={word.replace(":","") for word in variants if re.fullmatch(r"击败所有敌人:?\d+/\d+",word)}
        if len(complete)==1:
            candidate=complete.pop()
            if candidate.startswith(objective.replace(":","")):
                objective=candidate
    if boss:
        if not name and objective.endswith("0/1"):
            # 只补读空白的首领名，已有别的名称时不能改认。
            names=read(frame,((889,25,1032,66),(900,30,1021,60)))
            if set(filter(None,names))=={"暴力讨债者"}:
                name="暴力讨债者"
        count=re.search(r"([0-9]+)/([0-9]+)$",objective)
        if name!="暴力讨债者" or not count or count.groups()!=("0","1"):
            return False
        if mode=="简化模式" and objective in ("击败所有敌人:0/1","击败所有敌人0/1"):
            return True
        # 实测紫光覆盖时“敌”容易误读，分别核对任务动词、完整计数和缩窄后的模式行。
        # 已明确读到经典模式时禁止补认。必须仍有单敌标题及正确的活动倒计时。
        detail_boxes=((72,252,164,290),(210,251,270,293))
        goal=_anchors(frame)[OBJECTIVE]
        if goal:
            shift=_offset(goal.bounds[0]-OBJECTIVE[0],goal.y-(OBJECTIVE[1]+OBJECTIVE[3])//2)
            detail_boxes=tuple(position.shift(box,*shift) for box in detail_boxes)
            if not all(detail_boxes):
                return False
        return mode=="简化模式" and read(frame,detail_boxes)==["击败所有","0/1"]
    if not re.fullmatch(r"击败所有敌人[:;；]?([0-9])/10",objective):
        return mode=="简化模式" and _ten_target(frame,objective)
    return mode=="简化模式"


def _offset(dx,dy):
    """用于对齐比字形略大的裁片，调用处另核实际边界或原图笔画。"""
    return tuple(max(-position.RADIUS,min(position.RADIUS,int(v))) for v in (dx,dy))


def detail(frame, box):
    """将小块转为高频灰度，降低天空、爆炸和场地亮度变化对固定文字的影响。"""
    x,y,r,b = box
    gray = cv2.cvtColor(frame[y:b,x:r],cv2.COLOR_BGR2GRAY)
    return cv2.subtract(gray, cv2.GaussianBlur(gray,(7,7),1.8))


def _whole(tile,base,minimum):
    """总分过线后还要看两半笔画。只剩共同后缀「模式」或半个目标不作为实战模板。"""
    if tile.shape!=base.shape or tile.std()<=3 or base.std()<=3:
        return False
    if cv2.matchTemplate(tile,base,cv2.TM_CCORR_NORMED)[0,0]<=minimum:
        return False
    middle=base.shape[1]//2
    for part in (slice(None,middle),slice(middle,None)):
        a,b=tile[:,part],base[:,part]
        if a.std()<=3 or b.std()<=3 or cv2.matchTemplate(a,b,cv2.TM_CCORR_NORMED)[0,0]<=.45:
            return False
    return True


def locate(frame,box,base,previous=None,*,region=None,minimum=.61):
    """模板按基线搜索。独立移动的模式名和 HOLD 用原候选区约束中心，不从上次位置再扩。"""
    if base is None or base.size==0:
        return None
    h,w=base.shape
    x,y,_,_=box
    if region is None:
        region=(x+w//2,y+h//2,x+w//2,y+h//2)
    def permitted(actual):
        a,c,p,q=actual
        return (0<=a<p<=frame.shape[1] and 0<=c<q<=frame.shape[0] and (p-a,q-c)==(w,h)
                and position.inside(a+w//2,c+h//2,region))
    for candidate in dict.fromkeys((previous,box)):
        if candidate and permitted(candidate) and _whole(detail(frame,candidate),base,minimum):
            return candidate
    a,c,p,q=region
    core=(a-w//2,c-h//2,p+w-w//2,q+h-h//2)
    l,t,r,b=position.expand(core)
    area=detail(frame,(l,t,r,b))
    match=position.find_template(area,(core[0]-l,core[1]-t,core[2]-l,core[3]-t),base,min_score=.72)
    if not match:
        return None
    x,y=l+match[0]-w//2,t+match[1]-h//2
    actual=(x,y,x+w,y+h)
    # 扩区已经过唯一峰及分差检查。落回原图后和原位共用完整笔画、两半及同一相似度。
    if permitted(actual) and _whole(detail(frame,actual),base,minimum):
        return actual
    return None


def similar(frame,box,base):
    """保留外部只读接口。"""
    return locate(frame,box,base) is not None


def _base(frame,box,offset):
    """模板只来自已经确认的完整框，移动出屏的局部不作基准。"""
    actual=position.shift(box,*offset)
    return detail(frame,actual) if actual else None


def red_f(frame):
    """在敌人附近寻找红色圆形操作提示。必须同时具备环形轮廓和亮色 F 字形。"""
    # 实战提示跟随处决位置，中心并不固定。搜索中间区域，避开右下技能、任务与探索交互栏。
    # 判定范围约束环心。为下方最大 119×146 的环再留半幅，避免端点只剩半环。
    centers=(485,255,1440,774)
    l,t,r,b=position.expand((centers[0]-60,centers[1]-74,centers[2]+60,centers[3]+74))
    area=frame[t:b,l:r]
    blue,green,red=cv2.split(area)
    # 三道颜色差沿用同一严格下界。直接用字节掩码，避免每次普攻生成多张大布尔图。
    mask=cv2.inRange(red,151,255)
    cv2.bitwise_and(mask,cv2.inRange(cv2.subtract(red,green),59,255),dst=mask)
    cv2.bitwise_and(mask,cv2.inRange(cv2.subtract(red,blue),37,255),dst=mask)
    if cv2.countNonZero(mask)<95:
        return False
    # 1080p 中内环直径约 60 像素。只对近似圆形的区域检查中心，不把红光当作按键。
    contours,_=cv2.findContours(cv2.morphologyEx(mask,cv2.MORPH_CLOSE,np.ones((5,5),np.uint8)),
                                cv2.RETR_LIST,cv2.CHAIN_APPROX_SIMPLE)
    # 只对面积、比例和位置已通过的圆环核字，大片红光不挤掉尺寸合规的提示。
    for contour in contours:
        x,y,w,h=cv2.boundingRect(contour)
        if not (39<=w<=119 and .78*w<=h<=1.23*w and cv2.contourArea(contour)>.45*w*h):
            continue
        cx,cy=x+w//2,y+h//2
        if not position.inside(l+cx,t+cy,centers):
            continue
        # 排除整片红光。环带必须有足够的红色像素，避免红色武器与伤害数字的叠加。
        radius=(w+h)/4
        rows,cols=np.ogrid[y:y+h,x:x+w]
        rr=np.hypot(rows-cy,cols-cx)/radius
        patch=mask[y:y+h,x:x+w]>0
        if patch[rr<.41].mean()>.72 or patch[(rr>.79)&(rr<1.08)].mean()<.12:
            continue
        # F 必须在实测圆环暗心内，按圆半径留出漂移和完整笔画，不要求贴图心六个像素。
        pad=max(17,round(radius*.76))
        tile=area[cy-pad:cy+pad+1,cx-pad:cx+pad+1]
        if tile.shape[:2]!=(2*pad+1,2*pad+1):
            continue
        gray=cv2.cvtColor(tile,cv2.COLOR_BGR2GRAY)
        # 处决键是亮色衬线 F。先取笔画，再比较上横、中横和竖笔的占比，拒绝 E、十字与空圈。
        ink=(gray>max(142,float(np.median(gray))+43)).astype(np.uint8)
        for a,b,u,v,n in cv2.connectedComponentsWithStats(ink)[2][1:]:
            if not (10<=v<=30 and .33*v<=u<=1.12*v and n>=23
                    and 0<a<a+u<ink.shape[1] and 0<b<b+v<ink.shape[0]
                    and math.hypot(a+u/2-pad,b+v/2-pad)<=radius*.41):
                continue
            glyph=cv2.resize(ink[b:b+v,a:a+u].astype(np.float32),(12,16))
            if (glyph[:4].mean(1).max()>.66 and glyph[5:11].mean(1).max()>.46 and
                    glyph[:,:6].mean(0).max()>.78 and glyph[11:,7:].mean()<.15):
                return True
    return False


CUE_BOXES=((918,686,1002,721),(925,714,994,752),(930,718,990,752))


def _cue(frame,shift):
    boxes=tuple(position.shift(box,*shift) for box in CUE_BOXES)
    if not all(boxes):
        return ""
    top,a,b=read(frame,boxes,keycap=True)
    if "闪避" in (a,b) or top.lower()=="shift":
        return "dodge"
    if "化解" in (a,b):
        _frame_memo(frame)["parry_box"]=boxes[1 if a=="化解" else 2]
        return "parry"
    if top=="E" and any(v in ("技能","战技") for v in (a,b)):
        return "skill"
    if top=="Q" and any(v in ("绝技","大招") for v in (a,b)):
        return "ultimate"
    return ""


def _cue_position(frame):
    """先用两行亮笔画寻找唯一短时提示，键帽和动作名同移。无候选不增加 OCR。"""
    l,t,r,b=position.expand((911,680,1009,758))
    # 三通道都须大于 130。用同一张掩码做笔画闭合和上行键帽计数。
    mask=cv2.inRange(frame[t:b,l:r],(131,131,131),(255,255,255))
    lines=cv2.morphologyEx(mask,cv2.MORPH_CLOSE,np.ones((3,7),np.uint8))
    candidates=[]
    for x,y,w,h,n in cv2.connectedComponentsWithStats(lines)[2][1:]:
        # 实测动作名在 y≈733，键帽在其上约 29。宽高取自原 69×38 动作文字框。
        if not (22<=w<=69 and 10<=h<=32 and n>=44):
            continue
        dx,dy=_offset(l+x+w//2-(CUE_BOXES[1][0]+CUE_BOXES[1][2])//2,t+y+h//2-733)
        row=position.shift(CUE_BOXES[1],dx,dy)
        if not row or not (row[0]<=l+x and l+x+w<=row[2] and row[1]<=t+y and t+y+h<=row[3]):
            continue
        cap=position.shift(CUE_BOXES[0],dx,dy)
        if cap:
            a,c,u,v=cap
            if l<=a and t<=c and u<=r and v<=b:
                bright=mask[c-t:v-t,a-l:u-l]
            else:
                bright=cv2.inRange(frame[c:v,a:u],(131,131,131),(255,255,255))
            if 18<=cv2.countNonZero(bright)<bright.size//2:
                candidates.append((dx,dy))
    return candidates[0] if len(candidates)==1 else None


def prompt(frame,*,held_until=None,allow_interact=True):
    """持键时仅在真实双行提示出现时读字，不为特效亮点和普通空帧阻塞松键。"""
    if held_until is not None:
        shifted=_cue_position(frame)
        # 保持防御提示优先。距松手只剩一个采样周期时，不再启动文字模型。
        if shifted and held_until-time.monotonic()>SAMPLE_INTERVAL and (cue:=_cue(frame,shifted)):
            return cue
        return "interact" if allow_interact and red_f(frame) else ""
    center=frame[685:752,911:1009]
    if cv2.countNonZero(cv2.inRange(center,(131,131,131),(255,255,255)))>=18 and (cue:=_cue(frame,(0,0))):
        return cue
    shifted=_cue_position(frame)
    if shifted and shifted!=(0,0) and (cue:=_cue(frame,shifted)):
        return cue
    return "interact" if allow_interact and red_f(frame) else ""


def _thin_skill(tile,ink):
    """检查梭闪特有的三组窄亮笔画。输入 E 图标小图和白色掩码，只有三束都清晰才算亮起。"""
    # 40 张实战梭闪图里，亮起但面积不足原标准的 16 张有 222 至 263 个亮点。
    # 顶部不该大面积发白。去掉光晕后再检查三个竖向笔画和中间两道暗隙。
    if ink[:15].sum()>14:
        return False
    gray=cv2.cvtColor(tile,cv2.COLOR_BGR2GRAY)
    strong=ink&(cv2.subtract(gray,cv2.GaussianBlur(gray,(7,7),1.8))>32)
    if strong.sum()<165:
        return False
    # 箭头中心约在第 17、29、43 列。移动中整组会左右漂移，不能单独挪动其中一束。
    cols=strong.sum(0)
    for d in range(-6,7):
        if (cols[22+d:24+d].sum()+cols[35+d:37+d].sum()<=8 and
                cols[10+d:22+d].sum()>=38 and cols[24+d:35+d].sum()>=70 and cols[37+d:49+d].sum()>=38):
            return True
    return False


def _ring_bins():
    """按原生 Q 图标的 95×95 裁片预先标出外环和 16 个等角区域，不在战斗循环重复算三角函数。"""
    y,x=np.ogrid[-47:48,-47:48]
    radius=x*x+y*y
    ring=(33**2<=radius)&(radius<44**2)
    bins=(np.floor((np.arctan2(y,x)+np.pi)*8/np.pi).astype(np.uint8)%16)
    return ring,bins[ring]


Q_RING,Q_SECTORS=_ring_bins()


def _lit_ring(hsv):
    """核对绝技环整体是否亮起。局部伤害闪光遮住冷却数字时仍须有连续的角色色环。"""
    # 12 月 18 日劳伦还剩 3.0 秒时右下出现爆炸，只有 13 个区有色。其余历史 51 张亮态至少 14 区。
    # 允许两个区被键帽或光粒遮挡，避免漏掉库拉蒂较细的蓝环。亮点阈值只用于排除零散反光。
    colored=(hsv[:,:,1]>=65)&(hsv[:,:,2]>=145)
    counts=np.bincount(Q_SECTORS[colored[Q_RING]],minlength=16)
    return np.count_nonzero(counts>=14)>=14


Q_BOX=(1704,924,1799,1019)
E_BOX=(1834,846,1894,906)
# 紧凑简化界面的 E、Q 中心比普通界面左 58、下 5。它是一整套布局，不能当成定位误差传给 shift。
# 每套布局分别使用全局识别范围。锚点只传入该布局内测到的额外偏移量。
COMPACT=(-58,5)
SKILL_LAYOUTS=(((0,0),E_BOX,Q_BOX),(COMPACT,(1776,851,1836,911),(1646,929,1741,1024)))


def layout_skills(frame,*,only_q=False,observe_dark=False,check_caps=False):
    """两种基准各自独立读，单个未读清不阻断另一个亮态，真实互斥读数仍交由上层补认。"""
    regular,compact=(ready(frame,offset=key,only_q=only_q,observe_dark=True,check_caps=check_caps)
                     for key,_,_ in SKILL_LAYOUTS)
    result=tuple(a if b is None or a==b else b if a is None else None for a,b in zip(regular,compact))
    return result if observe_dark else tuple(v is True for v in result)


def _skill(tile):
    ink=cv2.inRange(tile,(177,177,177),(255,255,255))
    size=cv2.countNonZero(ink)
    return bool(270<=size<2700 or 190<=size<270 and _thin_skill(tile,ink>0))


def _ultimate(tile):
    hsv=cv2.cvtColor(tile,cv2.COLOR_BGR2HSV)
    colored=(hsv[:,:,1]>100)&(hsv[:,:,2]>170)
    q=tile[15:79,16:80]
    purple=(q[:,:,0]>160)&(q[:,:,2]>124)&(q[:,:,1]<117)
    return bool((np.count_nonzero(purple)>235 or np.count_nonzero(colored)>1200)
                and 180<cv2.countNonZero(cv2.inRange(q,(177,177,177),(255,255,255)))<3200 and _lit_ring(hsv))


def _skill_centers(frame,box,*,ring):
    """从图标外环定位技能组。每轴搜索 150，冷却数字、场地白光不代替实际技能笔画。"""
    # 外轮廓可能比 E 的 60 像素内图更宽。只补足轮廓的取景，实测中心仍受原框位移限制。
    x0,y0,x1,y1=box
    l,t,r,b=position.expand((x0-22,y0-30,x1+22,y1+30))
    area=frame[t:b,l:r]
    if ring:
        hsv=cv2.cvtColor(area,cv2.COLOR_BGR2HSV)
        mask=cv2.inRange(hsv,(0,65,145),(179,255,255))
    else:
        # E 的独立复核只接受近圆轮廓中的技能图，不能在整个搜索区挑一块亮度达标的背景。
        mask=cv2.Canny(cv2.cvtColor(area,cv2.COLOR_BGR2GRAY),70,155)
    closed=cv2.morphologyEx(mask,cv2.MORPH_CLOSE,np.ones((5,5),np.uint8))
    contours,_=cv2.findContours(closed,cv2.RETR_LIST,cv2.CHAIN_APPROX_SIMPLE)
    cx,cy=(box[0]+box[2])//2,(box[1]+box[3])//2
    seen=[]
    for c in contours:
        x,y,w,h=cv2.boundingRect(c)
        # Q 的有色带半径 33～44，E 的白色图案留在 60×60 小图内，外轮廓须能包住图案。
        if (not (60<=w<=99 and .85*w<=h<=1.18*w and cv2.contourArea(c)>.53*w*h)
                or x==0 or y==0 or x+w>=r-l or y+h>=b-t):
            continue
        shift=int(l+x+w//2-cx),int(t+y+h//2-cy)
        # 同一环的内外沿可能有不同中心。先交给各自的亮暗和图案判据，再合并重叠。
        if position.shift(box,*shift) and shift not in seen:
            seen.append(shift)
    return seen


def _dark_ring(tile):
    """未亮的 Q 不授权大招，只用其轮廓给相邻 E 图案定位。"""
    edges=cv2.Canny(cv2.cvtColor(tile,cv2.COLOR_BGR2GRAY),70,155)
    sectors=np.bincount(Q_SECTORS[edges[Q_RING]>0],minlength=16)
    return np.count_nonzero(sectors>=3)>=14


def _dim_icon(tile,*,ring):
    """只给已定位且成对的控件判暗。整块空白、过曝或仅余圆边都不能证明冷却。"""
    if ring:
        # paired 已实测 Q 的暗环轮廓，无须再跑一次整环边缘检测。有亮色环却缺中央图案时保持未知。
        if _lit_ring(cv2.cvtColor(tile,cv2.COLOR_BGR2HSV)):
            return False
    elif cv2.countNonZero(cv2.inRange(tile,(177,177,177),(255,255,255)))>=190:
        # E 沿用最细技能的亮点下界。笔画介于亮态与残缺之间时不推断熄灭。
        return False
    # 复用定位时的边缘判据，只看图标内半区的技能图案或冷却数字，排除外圈。
    h,w=tile.shape[:2]
    core=tile[h//4:h-h//4,w//4:w-w//4]
    edges=cv2.Canny(cv2.cvtColor(core,cv2.COLOR_BGR2GRAY),70,155)
    # 内部笔画须有横纵跨度。用内框的四分之一排除孤立光点和单条边，不能仅凭一个像素解锁。
    _,_,span_x,span_y=cv2.boundingRect(edges)
    return span_x*4>=core.shape[1] and span_y*4>=core.shape[0]


def _paired_skill(frame,ebox,qbox):
    """战斗内 E 的外圈断开时，按同帧 E、Q 键帽及 Q 圆环定位。只返回确实亮起的 E。"""
    # 狼王战中 E、Q 的黑底实测约 17×16，相距 (108,-93)。独立搜两枚键帽，不能用单枚推算另一枚。
    l,t,r,b=position.expand((qbox[0]-14,ebox[1]-10,ebox[2],qbox[3]+10))
    gray=cv2.cvtColor(frame[t:b,l:r],cv2.COLOR_BGR2GRAY)
    def patch(box,cx,cy):
        # 圆心在该键帽右侧约 36、上方约 15。用各自实测位置并分别检查边界。
        dx=cx+36-(box[0]+box[2])//2
        dy=cy-15-(box[1]+box[3])//2
        rect=position.shift(box,dx,dy)
        if rect:
            x1,y1,x2,y2=rect
            return frame[y1:y2,x1:x2]
        return None

    def labels(level):
        caps=[]
        for u,v,w,h,n in cv2.connectedComponentsWithStats(np.uint8(gray<level))[2][1:].tolist():
            if not (13<=w<=22 and 13<=h<=21 and .78*w<=h<=1.28*w and .32*w*h<=n<=.91*w*h):
                continue
            x,y=u+w//2,v+h//2
            tile=gray[y-6:y+6,x-6:x+6]
            if tile.shape!=(12,12):
                continue
            # 金色 E 的贯通左竖和三层横画；Q 的左右弧线和暗心。各部分按实测键帽对齐。
            ink=tile>122
            if not 22<=ink.sum()<=87 or ink[:,:6].sum(0).max()<7:
                continue
            if (ink[:,:6].sum(0).max()>=10 and ink[:,6:].sum(0).max()<=7
                    and all(part[:,4:].sum()>=3 for part in np.array_split(ink,3))):
                caps.append(("E",l+x,t+y))
            elif ink[:,6:].sum(0).max()>=6 and ink[3:7,4:8].sum()<=7:
                caps.append(("Q",l+x,t+y))
        return caps

    # 角色移动时键帽亮度会变。先查常态黑底，缺一枚再换亮度重新定位整对。
    for level in (77,97):
        caps=labels(level)
        matches=[]
        for kind,x,y in caps:
            if kind!="E":
                continue
            for other,xq,yq in caps:
                # 两枚键帽分别实测。保留 E 在右上、两张实体图不重叠，不能用固定间距否决。
                if other!="Q" or x<=xq or y>=yq or (x-xq<78 and yq-y<78):
                    continue
                e=patch(ebox,x,y)
                q=patch(qbox,xq,yq)
                if e is None or q is None or not (_dark_ring(q) or _ultimate(q)):
                    continue
                matches.append(e)
        if matches:
            if len(matches)!=1:
                return False
            tile=matches[0]
            # 动画闪光没有完整的深底与技能笔画，冷却数和空环也不能启用技能。
            light=tile.min(axis=2)>176
            return bool(_skill(tile) and (tile.max(axis=2)<140).sum()>=300
                        and cv2.Canny(cv2.cvtColor(tile,cv2.COLOR_BGR2GRAY),70,155).sum()>255*165
                        and light[8:-8,8:-8].sum()>=120)
    return False


def ready(frame,*,offset=(0,0),only_q=False,observe_dark=False,check_caps=False):
    """临按只放行唯一亮态。决策另辨实测暗态 False 和无证据 None，后者不能解除已发保护。"""
    unknown=None if observe_dark else False
    if offset==COMPACT:
        _,ebox,qbox=SKILL_LAYOUTS[1]
    else:
        qbox=position.shift(Q_BOX,*offset)
        ebox=position.shift(E_BOX,*offset)
    if not qbox or not ebox:
        return unknown,unknown
    # 旅馆满条才追加键帽证据。复用本图刚算过的轮廓、配对与歧义，不重做两套布局的边缘检测。
    memo=_frame_memo(frame)
    key=("icons",ebox,qbox,only_q,observe_dark)
    if key not in memo:
        memo[key]=_icons(frame,ebox,qbox,only_q,observe_dark)
    skill,ultimate,can_check=memo[key]
    if can_check and check_caps:
        cap_key=("caps",ebox,qbox)
        if cap_key not in memo:
            memo[cap_key]=_paired_skill(frame,ebox,qbox)
        if memo[cap_key]:
            return True,True if ultimate else unknown
    return skill,ultimate


def _icons(frame,ebox,qbox,only_q,observe_dark):
    """另返能否补认键帽。多目标、冲突和实测暗态不能借键帽覆盖。"""
    unknown=None if observe_dark else False
    def check(box,delta,identify):
        actual=position.shift(box,*delta)
        if not actual:
            return False
        x,y,r,b=actual
        return identify(frame[y:b,x:r])
    def overlaps(first,second,box):
        # 内外环共用同一块中心图案。只合并高度重合的轮廓，不把另一枚图标当作重复峰。
        return (abs(first[0]-second[0])*4<box[2]-box[0]
                and abs(first[1]-second[1])*4<box[3]-box[1])
    qmove=(0,0) if check(qbox,(0,0),_ultimate) else None
    for d in _skill_centers(frame,qbox,ring=True):
        if d==qmove or not check(qbox,d,_ultimate):
            continue
        if qmove is not None and not overlaps(qmove,d,qbox):
            return unknown,unknown,False
        qmove=d
    ultimate=qmove is not None
    if only_q:
        return unknown,True if ultimate else unknown,False

    # E、Q 的搜索域重叠。即使原框内白点很多，也不能跳过圆环定位或把同一枚图标当作两招。
    dark_moves=None
    dark_rings={}
    found=[]
    dim=[]
    measured=[]
    for d in _skill_centers(frame,ebox,ring=False):
        bright=check(ebox,d,_skill)
        # 临按也排除同帧另一个成对暗图标，不能用周围亮圈代替原技能。
        x,y,r,b=position.shift(ebox,*d)
        if not bright and not _dim_icon(frame[y:b,x:r],ring=False):
            continue
        if 0<=x-17 and 0<=y-17 and x+78<=1920 and y+78<=1080 and _ultimate(frame[y-17:y+78,x-17:x+78]):
            continue
        # 亮 Q 用其本帧实测位置，暗 Q 先跟随整组平移，再查独立移动的 E 所对应的原布局。
        def paired(shift):
            peer=position.shift(qbox,*shift)
            if not peer:
                return False
            ql,qt,qr,qb=peer
            if not (x+r>ql+qr and y+b<qt+qb and (x>=qr or b<=qt)):
                return False
            if ultimate:
                return True
            if peer not in dark_rings:
                dark_rings[peer]=_dark_ring(frame[qt:qb,ql:qr])
            return dark_rings[peer]
        if ultimate:
            peer=qmove if paired(qmove) else None
        else:
            peer=next((shift for shift in dict.fromkeys((d,(0,0))) if paired(shift)),None)
            if peer is None:
                if dark_moves is None:
                    dark_moves=_skill_centers(frame,qbox,ring=False)
                matches=[]
                for delta in dark_moves:
                    if paired(delta) and not any(overlaps(delta,m,qbox) for m in matches):
                        matches.append(delta)
                if len(matches)==1:
                    peer=matches[0]
        if peer is not None:
            if any(overlaps(d,old,ebox) and bright==state for old,state in measured):
                continue
            measured.append((d,bright))
            (found if bright else dim).append(peer)
    # 常规历练中圆形外框可被键帽本身遮挡。仅缺失时补证，明确冷却、多目标和独立工具不走此路径。
    can_check=not found and not dim
    # 同一片搜索区出现两个成对的 E 候选时，不挑亮的一个，也不把另一个当冷却。
    skill=True if len(found)==1 and not dim else False if not found and len(dim)==1 else None
    if not observe_dark:
        return skill is True,ultimate,can_check
    if ultimate:
        return skill,True,can_check
    if skill is None:
        return None,None,can_check
    peer=(found or dim)[0]
    dark=check(qbox,peer,lambda tile:_dim_icon(tile,ring=True))
    return skill,False if dark else None,False


@dataclass(frozen=True)
class Sight:
    """单个已核实的战斗帧。推荐键为空时才考虑图标和普攻。"""
    cue: str = ""
    # 图标不可辨时为 None。仅本槽实测暗态才可解除一次已发保护。
    skill: bool | None = None
    ultimate: bool | None = None
    health: int | None = None
    # slot 是当前实读的在场槽。生命和击破比例只在配队时读取。
    slot: int | None = None
    life: float | None = None
    stagger: float | None = None
    full: bool = False
    # 仅本场已确认法索在场时读取。未知与真实消耗清空严格分开。
    injectors: float | None = None
    injecting: bool = False


# 沿用独立战斗工具的全屏冻结判据。目标、时钟笔画、动作与遮挡仍按本场分别判断。
FROZEN_SECONDS=.75


def motion_tile(frame):
    """在实际场地上疏采明暗，沿用工具页的 19 行、17 列步长，不在内层追加截图或 OCR。"""
    l,t,r,b=position.expand((600,280,1320,800))
    return cv2.cvtColor(frame[t:b:19,l:r:17],cv2.COLOR_BGR2GRAY)


def motion_changed(previous,current):
    """重定位或采样点成片变化计为新画面。12 个点沿用原场地冻结判断，忽略零星噪点。"""
    return (previous is None or previous.shape!=current.shape
            or cv2.countNonZero(cv2.absdiff(current,previous))>12)


class Reader:
    """一次战斗只持有它自己的小块模板。没有确认目标的画面不能产生战斗动作。"""

    def __init__(self, frame, boss, *, mode_verified=False,healer_slot=None):
        """从已确认目标的帧建立模板。已核对模式时，右侧按键说明的显隐不参与战斗门槛。"""
        self.boss=boss
        self.healer_slot=healer_slot
        marks=_anchors(frame)
        def delta(box):
            label=marks[box]
            if not label:
                return 0,0
            # 左侧目标的尾数会变宽，从字行左边定位固定动词。其余用实际行中心。
            dx=label.bounds[0]-box[0] if box==OBJECTIVE else label.x-(box[0]+box[2])//2
            dy=label.y-(box[1]+box[3])//2
            return _offset(dx,dy)
        shifts=(delta(CLOCK),delta(OBJECTIVE),(0,0))
        boxes=ANCHORS[:2] if mode_verified else ANCHORS
        self.parts=tuple((box,_base(frame,box,d)) for box,d in zip(boxes,shifts))
        self.name=_base(frame,BOSS,delta(BOSS)) if boss else None
        self.boss_pair=False
        self.locations={box:position.shift(box,*d) for box,d in zip(boxes,shifts)}
        self.locations[BOSS]=position.shift(BOSS,*delta(BOSS))
        self.clock=position.shift(CLOCK,*shifts[0]) or CLOCK
        self.wheel_offset=None
        self.clock_frame=None
        self.clock_found=False
        self.digits=None
        self.active_until=0.
        self.motion=None
        self.last_cue=""
        self.slow_parry=None
        self.miss=""
        self.hp_tile=None
        self.hp_value=None
        self.hp_slot=None
        self.hp_time=0.
        # 只记录最近一次完整通过任务、计时和弹窗识别的只读截图。更换画面即作废。
        self.accepted=None
        # 只在本次送键的调用栈中绑定意图。HOLD 小框与血量缓存均不能跨人物、跨场复用。
        self.intent=None
        self.hold_hint=None
        self.rejected=""
        self.last_rejection=""
        self.strike_after_miss=False

    def _match(self,frame,box,base):
        # 目标、图标和计时纹理都基于这一张只读图。临按的新图必须独立重找。
        if box==ANCHORS[0] and self.clock_frame and self.clock_frame() is frame and not frame.flags.writeable:
            return self.clock_found
        actual=locate(frame,box,base,self.locations.get(box))
        if box==ANCHORS[0] and not frame.flags.writeable:
            self.clock_frame=weakref.ref(frame)
            self.clock_found=actual is not None
        if actual:
            self.locations[box]=actual
            if box==ANCHORS[0]:
                self.clock=position.shift(CLOCK,actual[0]-box[0],actual[1]-box[1]) or CLOCK
        return actual is not None

    def clock_detail(self,frame):
        """识别、冻结判断与按键护栏使用同一计时区。图标被挡时仍查原计时字形。"""
        if not self._match(frame,*self.parts[0]) and self.digits is not None:
            # 图标在特效下消失时，按上一读数的分钟、分隔符和秒十位定位本帧数字。
            # 只用原时钟框作基准。分钟翻转造成的短时失配仍交给同帧原栏及原有冻结检查。
            l,t,r,b=CLOCK
            width=(r-l)//2
            a,c,_,d=self.clock
            head=locate(frame,(l,t,l+width,b),self.digits[:,:width],(a,c,a+width,d))
            if head:
                self.clock=position.shift(CLOCK,head[0]-l,head[1]-t) or self.clock
        memo=_frame_memo(frame)
        key=("clock",self.clock)
        if key not in memo:
            memo[key]=detail(frame,self.clock)
        return memo[key]

    def visible(self,frame):
        """已明确进本后，用局部战斗特征判断是否仍可操作，允许特效暂时挡住一个标志。"""
        # 二阶实机有 188 帧先在时钟小图标处失败。目标和首领名清楚时不再要求时钟图案。
        # 两者之一短时被挡时可以用时钟图案补足，计时数字仍在下方独立检查。
        task=self._match(frame,*self.parts[1])
        if self.boss:
            name=self._match(frame,BOSS,self.name)
            # 仅用于这次观察的战后分流。时钟兜底通过不能代替两处实见。
            self.boss_pair=task and name
            if self.boss_pair or (task or name) and self._match(frame,*self.parts[0]):
                return True
            self.miss="任务目标" if not task else "首领名"
        elif task and (len(self.parts)<=2 or self._match(frame,*self.parts[0]) or self._match(frame,*self.parts[2])):
            return True
        else:
            self.miss="按键说明" if task else "任务目标"
        # 验入后的计时数字和右侧战斗按键可以补足暂时被挡住的首领名、任务或钟形图标。
        # 正在冷却的暗键也代表控件仍在，技能能否施放由同帧实际亮态单独决定。
        if self.digits is None:
            return False
        clock=self._match(frame,*self.parts[0])
        width=self.digits.shape[1]//2
        if not (clock and _whole(self.clock_detail(frame)[:,:width],self.digits[:,:width],.82)):
            if not clock and np.count_nonzero(self.clock_detail(frame)>22)<52:
                return False
            if all(item is None for item in layout_skills(frame,observe_dark=True,check_caps=True)):
                return False
        self.miss=""
        return True

    def interrupted(self):
        """过期、缺帧或临按撤销后，原人物血量与 HOLD 不再可用。计时器仍须实际变化。"""
        self.accepted=self.hold_hint=None
        self.hp_tile=self.hp_value=self.hp_slot=None
        self.hp_time=0.

    def _same_life(self,frame,slot,now):
        """金盾下的自耗判据只比对完整数字和两端留白。整片场景变化不决定数字是否改变。"""
        from modules.combat import battle_hud as hud
        if self.hp_tile is None or self.hp_value is None or slot!=self.hp_slot or now-self.hp_time>=.32:
            return False
        box,template=self.hp_tile
        if box is None:
            # 未定位边界的普通血线缓存仍须覆盖全部候选区，不能凭空白旧框沿用。
            current=detail(frame,vision.text_area(hud.HP_TEXT))
        else:
            actual=locate(frame,box,template,region=hud.HP_TEXT,minimum=.82)
            if not actual:
                return False
            current=detail(frame,actual)
        return cv2.blur(cv2.absdiff(current,template),(14,14)).max()<4

    def _life_tile(self,frame,life,require_bounds):
        """只复用同帧已经实测的变长数字框，不额外给普通角色加文字检测。"""
        from modules.combat import battle_hud as hud
        if life is None:
            return None
        if not require_bounds:
            return None,detail(frame,vision.text_area(hud.HP_TEXT))
        # local_value 在 require_bounds 时已检测此区域。复用同一帧的区域缓存，不对持键帧读字。
        values=[v for v in vision.measured_labels(frame,hud.HP_TEXT)
                if v.bounds and re.fullmatch(hud.HP_PATTERN,v.text.replace("／","/"))]
        if len(values)!=1:
            return None
        label=values[0]
        numerator,denominator=map(int,label.text.replace("／","/").split("/"))
        if numerator/denominator!=life:
            return None
        l,t,r,b=label.bounds
        # 两边各保留至少一个数字的宽度，防止增减位数后旧串仍是新串的一部分。
        margin=math.ceil((r-l)/len(label.text))+3
        box=l-margin,t-2,r+margin,b+2
        if not position.shift(box,0,0):
            return None
        return box,detail(frame,box)

    def see(self, frame, *, coordinated=False, holding=False, held_until=None):
        """先认当前战斗特征，再读动态数字和推荐操作。持键时优先处理松手与防御。"""
        self.accepted=None
        if not holding:
            self.hold_hint=None
        self.miss=""
        if not self.visible(frame):
            return None
        # 时间数字必须仍在时钟右侧。避免只剩静态边框时持续点击。
        digits=self.clock_detail(frame)
        if np.count_nonzero(digits>22)<52:
            self.miss="计时不清"
            return None
        # 先处理真实覆盖层。首领慢动作与化解窗口会停表，不能在读取动作提示前把它当成断帧。
        try:
            vision.require_frame(frame)
        except vision.TimedOverlay:
            self.miss="中央遮挡"
            return None
        cue=prompt(frame,held_until=held_until if holding else None)
        now=time.monotonic()
        tile=motion_tile(frame)
        ticking=self.digits is None or cv2.absdiff(digits,self.digits).mean()>1.15
        changed=motion_changed(self.motion,tile)
        if ticking:
            self.digits=digits
        if changed:
            self.motion=tile
        # 计时、场地及动作提示均静止才判冻结。下游共用同一截止，不因同一帧反复检查而续期。
        if ticking or changed or cue and cue!=self.last_cue:
            self.active_until=now+FROZEN_SECONDS
        self.last_cue=cue
        # 仅在本次实际停表又看见化解时保留两字形状，不把常驻的右侧按键说明当作提示。
        self.slow_parry=_frame_memo(frame).get("parry_box") if not ticking and cue=="parry" else None
        if now>=self.active_until:
            self.miss="画面静止"
            return None
        if not frame.flags.writeable:
            self.accepted=frame
        from modules.combat import battle_hud as hud

        health=hud.enemy_hp(frame) if self.boss else None
        if not coordinated:
            if cue in ("parry","dodge","interact"):
                return Sight(cue=cue,health=health)
            if self.strike_after_miss:
                # 上次临按确未发。只让一帧给现有普攻或短步节奏，绝不把缺读当作技能已暗。
                self.strike_after_miss=False
                return Sight(health=health)
        slot,self.wheel_offset=hud.wheel(frame,self.wheel_offset)
        skill=ultimate=None
        if slot:
            skill,ultimate=layout_skills(frame,observe_dark=True,check_caps=True)
        if coordinated:
            # 配队才需要资源。使用刚核实的同一帧，不再截屏或调用全页 OCR。
            life=hud.player_hp(frame) if slot else None
            # 有盾时只读血量，文字图案连续稳定时限时复用，切人和伤害变化会马上废弃旧值。
            # 防御和处决提示不能被 OCR 推断阻塞。
            if life is None and slot and cue not in ("parry","dodge","interact"):
                # 连续没有数值时只周期性补读，实时防御和松键不等文字模型。
                unreadable=self.hp_slot==slot and self.hp_value is None and now-self.hp_time<.16
                if self._same_life(frame,slot,now):
                    life=self.hp_value
                elif not unreadable and not holding:
                    # 法索长按会扣本人生命，变长分数需完整边界。持键期无可靠读数就先松手，不等文字模型。
                    require_bounds=slot==self.healer_slot
                    life=hud.numbers(frame,require_bounds=require_bounds)
                    self.hp_tile=self._life_tile(frame,life,require_bounds)
                    self.hp_value,self.hp_slot,self.hp_time=life,slot,now
            else:
                self.hp_tile=self.hp_value=self.hp_slot=None
            # 法索必须使用专属资源提示，不接受青色消耗动画。防御帧不等待针剂文字。
            injectors=None
            if slot and slot==self.healer_slot:
                injectors=hud.injector_level(frame)
                full=False
                if skill and cue not in ("parry","dodge","interact"):
                    if holding:
                        # 持键途中只与起手时读清的 HOLD 比对，不让文字模型阻塞松键。
                        full=self._same_hint(frame)
                    elif injectors is not None and injectors>=.98 and (hint:=hud.injector_hint(frame)):
                        offset,box=hint
                        self.hold_hint=(offset,box,detail(frame,box))
                        full=True
            else:
                full=bool(slot and hud.full(frame))
            return Sight(cue,skill,ultimate,health,slot,life,
                         hud.stagger(frame) if self.boss else None,full,injectors,
                         bool(slot and slot==self.healer_slot and hud.injecting(frame)))
        # 发招和确认冷却都须核对当前槽。两图标都不可辨时，保留去重并等下一次实时取样。
        return quick_sight(cue,skill,ultimate,slot,health)

    def _same_hint(self,frame):
        """量槽和 HOLD 各自从原域重新定位。只比对已读清的字形，不在持键时启动 OCR。"""
        from modules.combat import battle_hud as hud
        if self.hold_hint is None:
            return False
        offset=hud.full_injectors(frame)
        if offset is None:
            return False
        previous,box,template=self.hold_hint
        dx,dy=offset[0]-previous[0],offset[1]-previous[1]
        l,t,r,b=box
        current=(l+dx,t+dy,r+dx,b+dy)
        actual=locate(frame,box,template,current,region=hud.HOLD[0],minimum=.82)
        return bool(actual and actual[0]>hud.RESOURCE[2]+offset[0])

    def action_change(self,source,frame):
        """返回临按缺证原因，确证短技能转暗则抛出 SkillDimmed。只查本帧局部，不等动画或读字。"""
        from modules.combat import battle_hud as hud
        if self.intent is None or self.intent[0] is not source:
            return "战斗动作与原决策帧不符"
        _,action,sight,target,origin,self_cost=self.intent
        if action=="interact":
            return "" if sight.cue=="interact" and red_f(frame) else "处决红环或 F 字形已消失"
        if action=="parry" and self.slow_parry:
            box=self.slow_parry
            actual=locate(frame,box,detail(source,box),region=CUE_BOXES[1])
            return "" if actual else "中央化解提示已消失"
        switching=action in ("slot1","slot2","slot3","slot4")
        short=action in ("skill","ultimate")
        if not switching and not short and action not in ("charge_skill","charge_strike"):
            return ""
        slot,_=hud.wheel(frame,self.wheel_offset)
        if not slot or slot!=sight.slot:
            return "临按在场槽改变或轮盘不清"
        if switching:
            if slot!=origin or slot==target or action!="slot"+str(target):
                return "换人原槽或目标与本次请求不符"
            return ""
        if short:
            if target is not None and slot!=target:
                return "短技能在场角色与本次配队目标不符"
            q=action=="ultimate"
            was_lit=sight.ultimate if q else sight.skill
            if was_lit:
                state=layout_skills(frame,only_q=q,observe_dark=True,check_caps=True)[int(q)]
                if state is True:
                    return ""
                # Q 快查只认亮态。未亮才用同图配对暗环，不补查 E 键帽，也不能重新放行。
                if q and state is None:
                    state=layout_skills(frame,observe_dark=True)[1]
                if was_lit is True and state is False:
                    raise SkillDimmed(action)
            return "临按 Q 绝技环未核清" if q else "临按 E 图标未核清"
        if slot!=target:
            return "蓄力角色已改变"
        if action=="charge_strike":
            return ""
        if not sight.skill or not sight.full or not layout_skills(frame,check_caps=True)[0]:
            return "长按 E 技能已暗或原帧资源不足"
        if self_cost!=(slot==self.healer_slot):
            return "法索与本场核实的治疗位不符"
        if not self_cost:
            return "" if hud.full(frame) else "长按技能资源条已改变"
        if (sight.life is None or sight.life<.58 or sight.injecting or sight.injectors is None
                or sight.injectors<.98 or self.hold_hint is None):
            return "法索原帧血量、针剂或 HOLD 不足"
        life=hud.player_hp(frame)
        if life is None and self.hp_value==sight.life and self._same_life(frame,slot,time.monotonic()):
            life=self.hp_value
        if life is None or life<.58:
            return "法索当前血量不足或已无法核实"
        if hud.injecting(frame) or not self._same_hint(frame):
            return "法索满针、HOLD 或消耗状态已变化"
        return ""


def quick_sight(cue,skill,ultimate,slot,health=None):
    """快速打法和独立工具共用短技能依据。推荐字样不能代替亮态和当前在场槽。"""
    if not slot:
        skill=ultimate=None
    if (cue=="skill" and not skill) or (cue=="ultimate" and not ultimate):
        cue=""
    return Sight(cue,skill,ultimate,health,slot)


@dataclass
class Planner:
    """依据单调时间和新画面选择至多一个动作。不会排队旧按键，提示一出现即可抢占普攻。"""
    last: dict = field(default_factory=dict)
    held: str = ""
    quiet: int = 0
    hp: int | None = None
    since: float = 0.
    approaches: int = 0
    locked: bool = False
    used: set = field(default_factory=set)

    def hidden(self):
        """画面暂时丢失后废弃旧距离和连续空提示，已发送技能仍须等真实冷却。"""
        self.hp=None
        self.quiet=0

    def choose(self, sight, now):
        """根据当前帧和秒数返回允许的动作；返回空串表示等下一帧。"""
        if sight.health is None:
            self.hp=None
        elif self.hp is None:
            # 过期或缺失后的首次读数只重建观察起点，不重新授予两次接近。
            self.hp,self.since=sight.health,now
        elif abs(self.hp-sight.health)>8:
            # 8 像素约为完整血条的 1.4%，忽略闪光与插值抖动。
            self.hp,self.since,self.approaches=sight.health,now,0
        action=""
        # 熄灭只解除本槽本招的保护。切人动画或另一槽的暗图标都不能重置原角色的已发记录。
        for key,bright in (("skill",sight.skill),("ultimate",sight.ultimate)):
            if bright is False:
                self.used.discard((sight.slot,key))
        # 原提示持续出现时保留后摇。遮挡后再现的推荐和主动选招共用同一份已发保护。
        cue=sight.cue
        if cue!=self.held and (sight.slot,cue) in self.used:
            cue=""
        lingering=bool(cue and cue not in ("parry","dodge") and cue==self.held and now-self.last[cue]>=.38)
        if cue:
            self.quiet=0
            # 同一提示持续多帧只响应一次。单次识别漏字不能重新触发处决。
            gap=1.0 if cue=="interact" else .29
            if cue!=self.held and now-self.last.get(cue,-10)>gap:
                action=self.held=cue
        else:
            self.quiet+=1
            if self.quiet>=2:
                self.held=""
        if not cue or lingering:
            # 同一技能的图标在施放开始会滞留，限频只用于去重。持续普攻以每秒约五次为上限。
            if sight.ultimate and self.held!="ultimate" and (sight.slot,"ultimate") not in self.used and now-self.last.get("ultimate",-10)>2.0:
                action="ultimate"
            elif sight.skill and self.held!="skill" and (sight.slot,"skill") not in self.used and now-self.last.get("skill",-10)>1.35:
                action="skill"
            elif self.hp is not None and now-self.since>=2.3 and self.approaches<2:
                # 首领血量长时间不变，先尝试一次锁定，再按短步接近，出现有效伤害即重置短步次数。
                self.since=now
                if not self.locked:
                    action="lock"
                    self.locked=True
                else:
                    action="forward"
                    self.approaches+=1
            elif now-self.last.get("strike",-10)>=.19:
                action="strike"
        if action:
            self.last[action]=now
            if action in ("skill","ultimate"):
                self.used.add((sight.slot,action))
        return action


def _mouse(ctx,perform,*,releasing=False):
    """实时鼠标动作不具备重放条件。只记录实际输入失败，保留目标正常消失的临按撤销。"""
    from modules.control import screen_guard
    before=ctx.delivered
    try:
        perform()
    except Exception as error:
        moved=isinstance(error,screen_guard.CombatChanged)
        if releasing or not moved or ctx.delivered!=before:
            # 战斗鼠标由托管键发送，没有菜单点击票，不能把前一次入口点击记为本次故障。
            delivered=ctx.delivered-before
            details={"sent_count":1} if releasing or delivered==1 else {}
            incidents.signal(ctx,"blocked",error=error,expected="战斗",can_repeat=False,**details)
            if moved:
                # 已按下后目标消失不能落入“未派发”的回滚分支。
                raise RuntimeError("战斗鼠标已送达，后继不明，已停手") from error
        raise


def send(ctx, action):
    """只分发战斗允许的键。原有战斗指令随当前帧作废，不能按普通按钮重播。"""
    if action=="strike":
        _mouse(ctx,ctx.strike)
    elif action=="parry":
        _mouse(ctx,ctx.parry)
    elif action=="lock":
        _mouse(ctx,ctx.lock_target)
    elif action in ("slot1","slot2","slot3","slot4"):
        ctx.key(action,.055)
    elif action in ("skill","ultimate","dodge","interact","forward"):
        # 接近只走 150 毫秒，最多两次。短按约 50 毫秒，方向键与鼠标都不跨帧占用。
        ctx.key(action,.15 if action=="forward" else .05)
    else:
        raise ValueError("未识别的战斗动作")


class Press:
    """持有一个正在蓄力的按键。周期间检测新提示，避免用长等待挡住闪避与急停。"""

    def __init__(self,ctx):
        """保存本场控制器，不在初始化时按键。"""
        self.ctx=ctx
        self.held=None
        self.mouse_charge=False
        self.until=0.
        self.slot=None
        self.self_cost=False
        self.down_at=None
        self.epoch=None
        self.notes=[]

    def log(self,text):
        """长按期间只暂存本次出招和消耗结论，先放开按键再交给日志。"""
        if self.held is None:
            self.ctx.log(text)
        else:
            self.notes.append(text)

    def send(self,action,sight,now,plan):
        """派发单个动作。长按由下一帧检查是否释放，不同时保留两次长按。"""
        if action not in ("charge_skill","charge_strike"):
            send(self.ctx,action)
            return
        self.close()
        self.slot=sight.slot
        # 法索每 0.2 秒一层，先留出约七层时间。生命不清、需紧急防御或本人失血过快立即松开。
        name=plan.team.names[self.slot-1]
        self.self_cost=name=="法索" and action=="charge_skill"
        duration=1.4 if self.self_cost else .58
        hold=self.ctx.hold("skill") if action=="charge_skill" else self.ctx.hold_strike()
        if action=="charge_strike":
            _mouse(self.ctx,hold.__enter__)
        else:
            hold.__enter__()
        self.held=hold
        self.mouse_charge=action=="charge_strike"
        self.down_at=time.monotonic()
        if self.self_cost:
            # 只在托管按下确实返回后起算，临按核图和送达等待不占用法索松键后的观察时间。
            plan.cast_started=self.down_at
        self.epoch=vars(self.ctx).get("focus_epoch",0)
        self.until=self.down_at+duration

    def release_due(self,now):
        """采集和识别前后各查一次，不等待下一次角色判定才松开到期的托管键。"""
        if self.held is not None and (now>=self.until or self.epoch!=self.ctx.focus_epoch):
            self.close()

    def busy(self,sight,now):
        """无新目标、换人、低血或急需防御时先松开，再处理同一帧的推荐操作。"""
        if self.held and (not sight or now>=self.until or self.slot!=sight.slot
                          or sight.cue in ("dodge","parry","interact")
                          or self.self_cost and sight.life is None
                          or sight.life is not None and sight.life<.42):
            self.close()
        return self.held is not None

    def close(self):
        """释放唯一按住的键。允许在异常清理时多次调用。"""
        if self.held is not None:
            manager,self.held=self.held,None
            if self.mouse_charge:
                _mouse(self.ctx,lambda:manager.__exit__(None,None,None),releasing=True)
            else:
                manager.__exit__(None,None,None)
            released=time.monotonic()
            notes,self.notes=self.notes,[]
            for line in notes:
                self.ctx.log(line)
            # 以实际松键时间计，不把一次短促打断写成已治疗或已放完技能。
            if self.epoch!=vars(self.ctx).get("focus_epoch",0):
                self.ctx.log("切窗时已松开蓄力，按新画面继续")
            elif self.self_cost and self.down_at is not None:
                elapsed=round((released-self.down_at)*1000)
                self.ctx.log(f"法索  ·  粉条与 HOLD 双帧确认，实际按住 E {elapsed} 毫秒")
            self.down_at=None


def sample(ctx):
    """只允许临时暗场作为无效帧。切窗、F9、超时、窗口遮挡一律交给外层中止。"""
    # 本入口也供副本导航使用，保留控制器正常的教学和安全检查。
    try:
        return ctx.frame()
    except RuntimeError as error:
        if not vision.dark_frame(error):
            raise
        return None


# 只取暂停标题、继续、退出提示以及返回战斗按钮。临时动画不会触发全屏识别。
PAUSE_AREAS=tuple(vision.text_area(box) for box in (
    (48,36,314,144),(88,670,290,937),(643,370,1262,697)))
PAUSE_HINTS=("暂停中","返回战斗","是否退出当前战斗","将退出当前历练")
# 同一纵带先合并再扩大，避免两个重叠的裁片把一个结算标题或数字重复记成两个。
RESULT_TITLE=(680,146,1254,325)
RESULT_AREAS=tuple(vision.text_area(box) for box in (
    (38,35,384,310),(680,146,1329,688),(91,670,301,937),(625,899,1328,1030)))
FAILURES=("挑战失败","历练失败","战斗失败")
SUCCESSES=("历练成功","挑战成功")
# 只让已检测的相近标题进入公共小框复核，不在实时读键、持键或模板匹配中调用补读器。
vision.ocr_review.register_terms((*FAILURES,*SUCCESSES,"暂停中","战斗暂停中","暴力讨债者"))


def _result_titles(page):
    """只认结算区域内完整的胜负标题。规则说明或模糊短语不能触发退出重开。"""
    return [t for t in page.labels if t.text in (*FAILURES,*SUCCESSES)
            and position.inside(t.x,t.y,RESULT_TITLE) and t.bounds and vision.PAGE_SCORE<t.confidence<=1]


def after_fight(frame):
    """从同一帧的探索栏、战斗目标与结算区域判定结束状态。短特写没有明确文字时继续观察。"""
    world=vision.exploration(frame)
    if world:
        # 战后直接复用探索快捷键和白色奖励图标，交互条与左侧任务区防止把战斗当成已结束。
        return vision.sections(frame,tuple(vision.text_area(box) for box in (
            (40,232,350,304),(619,352,1540,858),RESULT_TITLE)),world)
    return vision.sections(frame,RESULT_AREAS)


def resume_target(page):
    """保留输入看护共用的版式判据。识别出继续按钮只证明已暂停，不授权点击。"""
    page.safe()
    if page.has("复苏","挑战失败","历练失败","放弃奖励","领取奖励","消耗","重新挑战"):
        return "",None
    # “返回战斗”与退出相邻。两者都须在暂停正文下方，右侧的退出不能为左侧提供许可。
    def unique(names,box):
        labels=[v for v in page.labels if v.text in names and position.inside(v.x,v.y,box)]
        if len(labels)==1 and labels[0].bounds and vision.PAGE_SCORE<labels[0].confidence<=1:
            return labels[0]
        return None
    title=unique(("战斗暂停中",),(828,384,1095,459))
    if title:
        left=unique(("返回战斗",),(690,590,892,695))
        right=unique(("退出战斗",),(1020,590,1240,695))
        weekly=unique(("将退出当前历练，是否确认？","将退出当前历练，是否确认?",
                       "将退出当前历练,是否确认？","将退出当前历练,是否确认?"),(785,486,1135,572))
        normal=[v for v in page.labels if "是否退出当前战斗" in v.text and v.bounds
                and position.inside(v.x,v.y,(716,450,1214,576))]
        if (left and left.x<title.x and left.y>title.y and
                (not right or right.x>title.x and combat._same_line(left,right)) and
                (len(normal)==1 and vision.PAGE_SCORE<normal[0].confidence<=1 and title.y<normal[0].y<left.y or
                 weekly and right and title.y<weekly.y<left.y)):
            return "pause_return",left
    if not page.has("是否","确认","取消","确定"):
        title=unique(("暂停中",),(90,35,300,155))
        button=unique(("继续",),(115,670,242,925))
        if title and button and title.y<button.y:
            return "pause_resume",button
    return "",None


def pause_page(frame):
    """原框只唤醒复核。暂停标题或按钮平移时读同一区域的实际字框，绝不拿预设中心点按。"""
    boxes=((65,51,286,136),(827,388,1090,451),(132,785,204,831),(714,615,864,669),
           (770,500,1140,560),(1040,611,1215,668),(136,876,198,915))
    quick=vision.fixed_page(frame,boxes)
    if not quick.has("暂停","继续",*PAUSE_HINTS):
        titles=vision.sections(frame,(PAUSE_AREAS[0],vision.text_area(boxes[1])))
        if not titles.has(*PAUSE_HINTS):
            return None
    return vision.sections(frame,PAUSE_AREAS)


def check_pause(ctx,frame,page=None):
    """核实暂停就交还本局。标题先出现时只观察，禁止局内点击。"""
    try:
        if page is None:
            page=pause_page(frame)
        button=resume_target(page)[1] if page is not None else None
    except RuntimeError as error:
        incidents.signal(ctx,"blocked",frame=frame,error=error,expected="战斗")
        raise
    if button:
        restart.fail(ctx,"fight_pause",frame=frame,paused=True,expected="战斗",observed="暂停")
    if page is not None and page.has(*PAUSE_HINTS):
        # 仅见标题时保留原图。不得靠缺失的按钮推断继续、退出或重新开局。
        incidents.signal(ctx,"fight_pause",frame=frame,paused=True,expected="战斗",observed="暂停")
        return True
    return False


def outcome(ctx,frame,page):
    """识别非战斗状态。回到街道不代表已获胜或已领到奖励。"""
    try:
        page.safe()
    except RuntimeError as error:
        incidents.signal(ctx,"blocked",frame=frame,error=error,expected="战斗")
        raise
    # 战败页右侧重试会标消耗。只认同帧的标题、左退出和右重试，交给公共重开流程核实。
    bound=vars(ctx).get("_round_owner")
    if page.has(*FAILURES) and (ctx.task_id=="case_run" or bound and bound.target==vars(ctx).get("last_dungeon")):
        from modules.recovery import menu_recovery
        if menu_recovery.defeat_button(frame):
            restart.fail(ctx,"battle",frame=frame,expected="战斗",observed="结算")
    # 复苏与未知确认只留证停手。明确失败交给有本场凭据的外层，不能用确认页授权重开。
    if page.has("暂停中","放弃挑战","复苏","确认","取消","消耗","购买","支付","道具","使用"):
        incidents.signal(ctx,"blocked",frame=frame,expected="战斗")
        raise RuntimeError("战后出现待确认操作，已停手")
    # 不从失败提示推断免费复苏，也不在此建立原局所有权。
    titles=_result_titles(page)
    if page.has(*FAILURES):
        if len(titles)!=1 or titles[0].text not in FAILURES or page.has(*SUCCESSES,"领取奖励","放弃奖励"):
            incidents.signal(ctx,"unstable",frame=frame,expected="结算")
            return ""
        restart.fail(ctx,"battle",frame=frame,expected="战斗",observed="结算")
    if page.has("重新挑战"):
        incidents.signal(ctx,"blocked",frame=frame,expected="战斗")
        raise RuntimeError("战后出现重新挑战选项，已停止输入")
    if page.blocking_notice():
        incidents.signal(ctx,"blocked",frame=frame,expected="战斗")
        raise RuntimeError("战后出现其他提示，已停止输入")
    if page.world():
        if page.battle_objective() or page.has("击败所有敌人","挑战中"):
            return ""
        return "已回到探索画面，胜利未核实"
    if len(titles)==1 and titles[0].text in SUCCESSES:
        return "已出现结算或奖励提示"
    # 奖励字样只交接，不当作领取或消费成功。相邻同名、说明文本以及冲突标题均不放行。
    if not titles and any(page.exact((name,),(625,484,1400,1030)) for name in ("领取奖励","放弃奖励")):
        return "已出现结算或奖励提示"
    return ""


def practice_ready(ctx,frame):
    """无奖励单场的 Esc 判据。普通本查未完成计数，重案回顾查本场目标、首领和非零时钟。"""
    from modules.weekly import case_review
    from modules.dungeon import gear
    if (frame is None or ctx.paid or ctx.claim_attempted or vars(ctx).get("_payment")
            or vars(ctx).get("_reward_opened") or vars(ctx).get("_sent")):
        return False
    if vars(ctx).get("task_id")=="case_practice":
        name=case_review.practice_target(ctx)
        return bool(name and combat.confirmed(ctx) and case_review.in_battle(frame,name))
    return gear.combat_ready(frame)


def run(ctx, *, boss, admitted=None):
    """运行单场战斗。中断也输出本轮按键间隔，便于区分识别停顿和实际技能时间。"""
    times=[]
    counts={}
    # 仅保留分段峰值和计数。避免每帧刷新界面或写盘影响节奏，在结束或中断时一起输出。
    stats={"capture":0.,"decision":0.,"missing":0.,"changed":0,"full":0,"scan":0.}
    press=Press(ctx)
    # 同名同阶连战也必须重新积累战后证据，上一局的标记不能拿来授权本场重进。
    ctx._victory_marker=None
    try:
        with combat.report_failures(ctx):
            try:
                return _loop(ctx,boss,times,counts,stats,press,admitted=admitted)
            finally:
                # 先松键，再让公共层记录异常。未知故障不能带着蓄力等待诊断写盘。
                press.close()
    finally:
        ctx._combat=None
        if len(times)>1:
            gap=np.diff(times)*1000
            ctx.log(f"战斗输入 {len(times)} 次，间隔中位 {np.median(gap):.0f} 毫秒，最长 {max(gap):.0f} 毫秒（含动画）")
        if times:
            ctx.log(f"闪避 {counts.get('dodge',0)}，化解 {counts.get('parry',0)}，战斗 F {counts.get('interact',0)}，"
                    f"E {counts.get('skill',0)}，Q {counts.get('ultimate',0)}，普攻 {counts.get('strike',0)}")
            if stats.get("team"):
                plan=stats["team"]
                ctx.log(f"换人发出 {plan.swaps} 次（含补按 {plan.retried} 次），回读到场 {plan.verified} 次，跳过 {plan.lost_switches} 段，"
                        f"长按技能 {counts.get('charge_skill',0)}，蓄力普攻 {counts.get('charge_strike',0)}")
        if stats["capture"] or stats["changed"]:
            ctx.log(f"战斗阶段峰值（毫秒）  抓图 {stats['capture']*1000:.0f}，识别 {stats['decision']*1000:.0f}，"
                    f"战斗标志缺失 {stats['missing']*1000:.0f}。窗口或目标切换 {stats['changed']}，"
                    f"局部结算识别 {stats['full']} 次，最慢 {stats['scan']*1000:.0f} 毫秒")


def _unpaid_prompt(ctx,frame,deadline):
    """延迟复读也可能首次见到无奖励说明。仅在原入场意图下确认，后继另核实。"""
    if frame is None or not vars(ctx).get("check_unpaid") or time.monotonic()>=deadline:
        return False
    from modules.session.navigation import panels
    scope=combat.ReadScope(ctx)
    scope.check(ctx,frame)
    if not panels.start_unpaid(ctx,deadline=deadline):
        return False
    ctx.phase=scope.phase
    scope.check(ctx,sent=scope.sent+1)
    return True


def _admission_frames(ctx,loading,first=None):
    """保留开场实时采样。给五轮只读复核留出退避时间，所有步骤共用原入场截止。"""
    reserve=sum(range(retrying.MAX_RETRIES))+1  # 另留一秒给分轮识别和急停检查。
    # 初始仍用 36 秒观察，实际读盘时让加载与入场识别分开计时。
    interval=.065
    deadline=loading.deadline
    review=vars(ctx).pop("_admission_review",None)
    if first is not None:
        review=None
        yield first,False
    for turn in range(math.ceil(120/interval)+1):
        if time.monotonic()>=deadline:
            return
        frame=sample(ctx)
        if loading.reading(frame):
            review=None
            deadline=loading.deadline
            ctx.wait(.42)
            continue
        if _unpaid_prompt(ctx,frame,deadline):
            # 无奖提示本身已证明进入有效。替换待核操作，不允许再走一次进入。
            review=vars(ctx).pop("_admission_review",None)
            ctx.wait(interval)
            continue
        if review is not None:
            if review.observe(ctx,frame,deadline):
                review=None
                ctx.wait(interval)
                continue
            if review.done:
                review=None
                if frame is not ctx._frame:
                    continue
        yield frame,False
        if time.monotonic()+reserve>=deadline:
            break
        # 沿用周本入场的 21 帧就绪观察。时钟已出现但目标未读清时不必等满加载时限。
        if (turn>=20 and (turn-20)%7==0 and frame is not None
                and (TIME.fullmatch(read(frame,(CLOCK,))[0]) or _anchors(frame)[CLOCK])):
            break
        ctx.wait(interval)
    scope=combat.ReadScope(ctx)
    # 时钟可能先于任务显现。五轮不足以覆盖剩余加载时间时，继续原场观察，不重发进入。
    for _ in _review_frames(ctx,frame,deadline,loading=loading):
        # 有些客户端首帧读盘卡在常规采样结束后才出现。沿用原窗与总截止，读盘不耗补读轮次。
        while True:
            fresh=retrying.observe(ctx)
            ctx.check()
            if time.monotonic()>=deadline:
                return
            if fresh is not None:
                if fresh is not ctx._frame and scope.moved(ctx):
                    fresh=None
                    break
                scope.check(ctx,fresh)
            if not loading.reading(fresh):
                break
            deadline=loading.deadline
            ctx.wait(.42)
        if fresh is None:
            continue
        if _unpaid_prompt(ctx,fresh,deadline):
            # 送达号已改变，不能再续用原 read_rounds。仅在原 36 秒内观察确认后的淡场。
            receipt=combat.ReadScope(ctx)
            review=vars(ctx).pop("_admission_review",None)
            for _ in range(math.ceil(max(0.,deadline-time.monotonic())/interval)):
                if time.monotonic()+interval>=deadline:
                    return
                ctx.wait(interval)
                image=retrying.observe(ctx)
                ctx.check()
                if time.monotonic()>=deadline:
                    return
                if image is not None and image is not ctx._frame and receipt.moved(ctx):
                    continue
                receipt.check(ctx,image)
                if review is not None:
                    if loading.reading(image):
                        review=None
                    elif review.observe(ctx,image,deadline):
                        receipt.check(ctx,sent=receipt.sent+1)
                        receipt=combat.ReadScope(ctx)
                        review=None
                        continue
                    elif review.done:
                        review=None
                        if image is not ctx._frame:
                            continue
                yield image,True
            return
        yield fresh,True


def _reward_evidence(ctx,frame,page,epoch,*,deadline,attempt,scope,entering=False):
    """探索页仅可交接本场新证据。白标要两帧，交互用原帧完整行，不向游戏发送动作。"""
    from modules.dungeon.repeat import beacon
    try:
        if beacon.prompt(frame,page):
            if vars(ctx).get("last_dungeon") and frame is ctx._frame and epoch==ctx.frame_epoch:
                ctx._victory_marker=(ctx.last_dungeon,epoch,frame,ctx.delivered)
            return "已回到探索画面并看到领取奖励交互"
    except beacon.PromptDrift as error:
        # 交互行残字不决定白标是否有效。只把同一原场交回寻奖，不能据此按 F。
        incidents.signal(ctx,"unstable",frame=frame,error=error,expected="领取")
    except vision.TimedOverlay as error:
        incidents.signal(ctx,"unstable",frame=frame,error=error,expected="领取")
        feedback.detail(ctx,"rw_cover")
        return None
    aim=beacon.locate(frame)
    if not aim and not entering:
        # 只把淡入轮廓用作相邻帧的起点。下面仍须新图正常定位同标，交接的也是新图。
        aim=beacon.emerging(frame)
    if not aim:
        # 普通本敌人消退时探索快捷键可能先于宝箱绘出。仅首张探索页允许自然过渡一帧，
        # 不按键、不记胜利，下张仍缺白标就走原来的首报及补读。
        if entering:
            return ""
        # 交回主循环的同一组五轮。中途再丢白标、转场或平移，都不重领一组重读。
        incidents.signal(ctx,"read",frame=frame,expected="领取")
        if not attempt:
            ctx.log("战后已见探索栏，原地补读奖励标记与交互，不按键")
        if attempt==retrying.MAX_RETRIES:
            return "已回到探索画面，胜利未核实"
        return None
    ctx.check()
    if time.monotonic()>=deadline:
        incidents.signal(ctx,"timeout",frame=frame,expected="领取")
        return None
    if scope.moved(ctx):
        scope.check(ctx)
        return None
    scope.check(ctx,frame)
    current=retrying.observe(ctx)
    ctx.check()
    if scope.moved(ctx):
        # 平移可以保留本场，不能把移前和移后的白标拼成一次胜利。
        scope.check(ctx)
        ctx._victory_marker=None
        return None
    scope.check(ctx,current)
    if ctx.focus_epoch!=epoch:
        raise retrying.FrameChanged("战后核对白标期间原窗口或输入变化，未交接")
    # 第二帧也核实探索、任务和中央弹窗。仅下方快捷键透出不能给战后白标背书。
    marker=state=None
    if current is not None and vision.exploration(current):
        latest=after_fight(current)
        if latest.has(*PAUSE_HINTS) and check_pause(ctx,current,latest):
            return None
        state=outcome(ctx,current,latest)
        if "胜利未核实" in state and not latest.has("放弃奖励","开启历练","进入历练"):
            marker=beacon.locate(current)
    # 同一白标的位置和距离容差由寻奖共用判据统一核实。
    if not aim.same_marker(marker):
        incidents.signal(ctx,"unstable",frame=current,expected="领取")
        if attempt==retrying.MAX_RETRIES and state and "胜利未核实" in state:
            return state
        return None
    ctx.check()
    if scope.moved(ctx):
        scope.check(ctx)
        return None
    scope.check(ctx,current)
    if time.monotonic()>=deadline:
        incidents.signal(ctx,"timeout",frame=current,expected="领取")
        return None
    if vars(ctx).get("last_dungeon"):
        ctx._victory_marker=(ctx.last_dungeon,epoch,current,ctx.delivered)
    return "已回到探索画面并确认战后奖励标记"


def _review_frames(ctx,frame,deadline,*,report=True,loading=None):
    """入场、丢标共用。先按公共规则补读，只有入场看见读盘卡时才沿用其剩余加载预算。"""
    scope=combat.ReadScope(ctx)
    attempt=0
    for attempt in retrying.read_rounds(ctx,deadline=deadline,frame=frame,report=report):
        yield attempt,True
        if loading is not None:
            deadline=loading.deadline
    if vars(ctx).get("_read_budget") is not None:
        return
    # 最后一轮或下一轮等待跨过截止时，只看剩余的转场时间。入场 36 秒、丢标 19 秒均不续期。
    # 动态采样不能伪称已经补读五次，结果页和暂停文字仍按各自节奏检查。
    while time.monotonic()+.10<deadline:
        ctx.wait(.10)
        scope.check(ctx)
        if time.monotonic()>=deadline:
            return
        yield attempt,False
        if loading is not None:
            deadline=loading.deadline


def _loop(ctx,boss,times,counts,stats,press,*,admitted=None):
    """接收控制器、目标类型和本次统计表，返回输入次数与停止依据。未知或中断不能作为胜利。"""
    from modules.dungeon import gear, material_cards
    # 仅行装专用入口成功后才置入本局标志，普通副本仍按已知首领或十敌目标识别。
    outfit=vars(ctx).get("gear_stage") in gear.NAMES
    # 新增材料本人数不同。必须先通过本局专属名称、阶数和入口的确认，才能接受该场的计时与敌人数。
    material=vars(ctx).get("material_stage") in material_cards.NAVIGABLE
    # 周本的单次入口与普通连刷分开。关名、阶数及刚发出的入场动作要一致。
    case=vars(ctx).get("case_entry")
    weekly=bool(case and vars(ctx).get("case_started") and case.name in material_cards.CASES and vars(ctx).get("task_id")=="case_run"
                and vars(ctx).get("last_dungeon")== (case.name,case.tier) and boss)
    if vars(ctx).get("task_id")=="case_run" and not weekly:
        incidents.signal(ctx,"blocked",expected="战斗")
        raise RuntimeError("周本入场、原关或难度凭据不完整，未接手")
    known=combat.confirmed(ctx)
    weekly_name=case.name if weekly else None
    if vars(ctx).get("task_id")=="case_practice":
        from modules.weekly import case_review
        weekly_name=case_review.practice_target(ctx)
        if not boss or not weekly_name or not known:
            incidents.signal(ctx,"blocked",expected="战斗")
            raise RuntimeError("未核实本次无奖励周本或简化模式，未接手战斗")
        weekly=True
    ctx.phase="gear_fight" if outfit else ("hero_fight" if boss else "battle")
    feedback.detail(ctx,"bt_entry")
    # 进本动画与战斗计时分别限时。每个循环都调用控制器，急停信号不会被等待吞掉。
    if weekly:
        from modules.weekly import case_review
        title=case_review.BOSSES[weekly_name]
    else:
        title=vars(ctx).get("material_stage") or "进入历练"
    loading=retrying.LoadingWindow(ctx,title)
    next_pause_check=time.monotonic()+.5
    reader=None
    from modules.combat.profiles import Formation
    formation=getattr(ctx,"formation",None)
    team=isinstance(formation,Formation)
    if combat.precise(ctx) and not team:
        incidents.signal(ctx,"blocked",expected="战斗")
        raise RuntimeError("本轮选择了配队轮切，需要先识别四个位置，不会自动换成快速打法")
    # 按角色而非自定义职责选择针剂判定，重标定不能丢失本场的治疗位。
    healer=formation.names.index("法索")+1 if team and "法索" in formation.names else None
    def accepted(image):
        """首次从选阶页或战斗接入时核实模式一次，经过菜单检查后只识别战斗目标。"""
        if weekly:
            from modules.weekly import case_review
            return known and case_review.in_battle(image,weekly_name)
        if outfit or material:
            # 单场续接低精力提示时，首次可直接从实战右侧读简化模式，后续战斗沿用本次结果。
            return gear.combat_ready(image) and (known or _mode_box(image,read(image,MODE_BOXES)) is not None)
        return admission(image,boss,known=True) if known else admission(image,boss)

    frame=None
    reported_entry=False
    # 同关、同窗且尚无下一笔输入时，直接沿用入场图。
    first=admitted if weekly and ctx.task_id=="case_run" and known and ctx.can_reuse(admitted) else None
    for frame,rechecking in _admission_frames(ctx,loading,first):
        admitted_at=ctx.last_frame if frame is not None else time.monotonic()
        if frame is not None and (frame is first or accepted(frame)):
            # 暂停层可能透出战斗目标和计时。只在建立新场凭据前检查，不给实时循环增加逐帧读字。
            if frame is not first and check_pause(ctx,frame):
                next_pause_check=time.monotonic()+.45
                continue
            scope=combat.ReadScope(ctx)
            ctx.check()
            if scope.moved(ctx):
                scope.check(ctx)
                continue
            if (frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set()
                    or time.monotonic()>=loading.deadline):
                incidents.signal(ctx,"unstable",frame=frame,expected="战斗")
                raise retrying.FrameChanged("入场结果已过期，未建立战斗凭据")
            ctx.check_unpaid=False
            if not known:
                # 战斗提示只说明操作模式，不能替代配队对自动切人、自动大招的首次核对。
                if team and combat.precise(ctx):
                    incidents.signal(ctx,"blocked",frame=frame,expected="战斗")
                    raise RuntimeError("配队轮切尚未核实本次设置，请从城市或菜单开始")
                combat.remember(ctx)
                known=combat.confirmed(ctx)
            # 必须在首个战斗按键改变投递序号之前回读本次入场，仅核对当前原关的按钮。
            action=vars(ctx).get("_last_click")
            if (vars(ctx).get("last_dungeon") and action and not action.finished
                    and action.phase in ("gear_enter","material_enter","book_enter","hero_enter",
                                         "practice_unpaid","book_again")):
                if not clicks.confirm(ctx,frame=frame):
                    clicks.failed(ctx,"receipt",frame=frame,expected="战斗",pending=True,can_repeat=False)
                    raise retrying.FrameChanged("本场入场动作与新画面不匹配，未发出战斗动作")
            reader=Reader(frame,boss,mode_verified=known,healer_slot=healer)
            break
        if frame is not None and rechecking and not reported_entry and not weekly:
            reported_entry=True
            clock,goal=read(frame,(CLOCK,OBJECTIVE))
            digits=re.search(r"[0-9]{1,2}/[0-9]{1,2}",goal)
            mode="本轮已确认" if known else ("简化" if _mode_box(frame,read(frame,MODE_BOXES)) else "待复核")
            ctx.log("战斗入场补读 · 计时 "+(clock if TIME.fullmatch(clock) else "待复核")
                    +" · 任务文字 "+("完整" if goal.startswith("击败所有敌人") else "待复核")
                    +" · 敌人数 "+(digits[0] if digits else "待复核")+" · 模式 "+mode)
        if frame is not None and admitted_at>=next_pause_check:
            next_pause_check=admitted_at+.45
            check_pause(ctx,frame)
    if not reader:
        incidents.signal(ctx,"timeout",frame=frame,expected="战斗",sent_count=0)
        raise RuntimeError("未读到匹配的限时目标和简化模式，没有发出战斗输入")
    feedback.detail(ctx,"bt_ready")
    ctx.log("已核对材料本敌人数和倒计时" if material else "已核对行装敌人数和倒计时" if outfit else
            ("已核对首领与倒计时，等待可操作画面" if boss else "已核对十敌目标与倒计时，等待可操作画面"))
    if team:
        plan=Rotation(formation,ctx.battle.threshold,press.log)
        stats["team"]=plan
    else:
        plan=Planner()
    started=time.monotonic()
    # 督察一阶实机打到 197 秒仍有 24 秒倒计时。绝技和处决动画不耗游戏时间，
    # 不能把三分钟游戏时钟换算成固定的 210 秒墙钟。平时靠结算或战斗标志消失即时退出。
    # 普通本最多 360 秒，周本最多 760 秒。控制器另有整轮时限和 F9 急停。
    duration=760 if weekly else 360
    limit=started+duration
    # 长战斗中正常出招往往没有单独日志。每半分钟只汇报一次已实际发出的动作，
    # 不为显示进度增加识别或改变输入频率。失焦和剧情停手时不能虚报正在攻击。
    report_at=started+8
    reported=0
    lost=None
    checked_missing=False
    lost_rounds=None
    check_at=started
    fallback=started
    # 单独记录两次输入之间最长的一段标志缺失。
    gap_missing=0.
    # 单场采用有界的固定原因集合，不记录游戏文字或截图。
    missing={}
    reported_panel=None
    frozen=False
    rebind=False
    announced=False
    result=""
    epoch=vars(ctx).get("focus_epoch",0)
    waited=vars(ctx).get("focus_waited",0.)
    # 按原有 33 毫秒的最短采样间隔向上取整，另留一轮检查截止时间，快机器也能用满本场时限。
    # 等待放在下一帧开头，漏帧、暂停和重标定的提前继续也共用间隔，不额外叠加识别耗时。
    interval=SAMPLE_INTERVAL
    next_frame=started
    for turn in range(math.ceil(duration/interval)+1):
        ctx.check()
        attempt=0
        if lost_rounds is not None:
            # 主目标、周本结算和战后白标共用本段的观察轮次。
            step=next(lost_rounds,None)
            if step is None:
                current=frame if frame is ctx._frame and ctx.frame_epoch==ctx.focus_epoch==epoch else None
                incidents.signal(ctx,"timeout",frame=current,expected="战斗",sent_count=len(times))
                if not weekly and times and vars(ctx).get("_round_owner"):
                    result=""
                    break
                raise RuntimeError("原场观察期内未核实战斗或离场，已停止输入")
            attempt,review=step
            if review:
                fallback=check_at=next_pause_check=0.
        else:
            due=min(next_frame,press.until) if press.held is not None else next_frame
            remaining=due-time.monotonic()
            if remaining>0:
                ctx.wait(remaining)
        begin=time.monotonic()
        press.release_due(begin)
        next_frame=begin+interval
        if epoch!=vars(ctx).get("focus_epoch",0):
            # 看护已在失焦瞬间松开蓄力。清空旧站位和目标判断，保留技能冷却与已发送记录。
            epoch=ctx.focus_epoch
            press.close()
            plan.hidden()
            rebind=True
            frozen=False
            # 正在补读的原场继续使用余下轮次及原截止，不能靠移动窗口重领五轮。
            if lost_rounds is None:
                lost=None
            fallback=check_at=begin
            limit+=ctx.focus_waited-waited
            waited=ctx.focus_waited
        if begin>=limit:
            break
        if press.held is None and begin>=report_at and len(times)>reported and begin-times[-1]<1.5:
            reported=len(times)
            report_at=begin+8
            # 用真实运行秒数汇报进度。无需为了长战斗日志在决策和按下之间另外 OCR 倒计时。
            ctx.log(f"战斗进行中 · 已出招 {reported} 次 · 已运行 {int(begin-started)} 秒")
        if turn==0 and not rebind and ctx.can_reuse(frame):
            captured=begin
        else:
            press.release_due(time.monotonic())
            frame=retrying.observe(ctx) if lost_rounds is not None else sample(ctx)
            captured=time.monotonic()
            press.release_due(captured)
            if lost_rounds is not None and captured>=min(limit,lost+19,ctx.end):
                break
        if epoch!=vars(ctx).get("focus_epoch",0):
            continue
        if rebind and known and not combat.confirmed(ctx):
            incidents.signal(ctx,"blocked",frame=frame,expected="战斗")
            raise RuntimeError("切回后原战斗设置或账号绑定失效，已停止")
        pause_checked=False
        if rebind and frame is not None and accepted(frame):
            # 失焦前的计时、生命缓存和目标模板均作废。新帧必须重新通过本关入口判据。
            pause_checked=True
            if not check_pause(ctx,frame):
                reader=Reader(frame,boss,mode_verified=known,healer_slot=healer)
                rebind=False
        sight=None
        if frame is not None and not rebind:
            holding=press.held is not None
            sight=reader.see(frame,coordinated=team,holding=holding,held_until=press.until if holding else None)
        press.release_due(time.monotonic())
        now=time.monotonic()
        stats["capture"]=max(stats["capture"],captured-begin)
        stats["decision"]=max(stats["decision"],now-captured)
        if lost is not None:
            stats["missing"]=max(stats["missing"],now-lost)
            gap_missing=max(gap_missing,now-lost)
        if sight is None:
            press.close()
            ctx._combat=None
            reader.interrupted()
            reason="画面过暗" if frame is None else ("任务目标" if rebind else reader.miss)
            # 已越过计时数字的冻结容差。松键后先留判定帧，再查真实暂停或结算。
            if not frozen and reason=="画面静止":
                incidents.signal(ctx,"battle",frame=frame,expected="战斗",sent_count=len(times),
                                 elapsed_ms=int((now-reader.active_until+FROZEN_SECONDS)*1000))
                frozen=True
            if reason=="中央遮挡" and reported_panel!=(epoch,ctx.delivered):
                # 同帧已确认成对弹窗，先松键并留证。一般特效、倒计时和技能后摇不走此分支。
                reported_panel=(epoch,ctx.delivered)
                incidents.signal(ctx,"blocked",frame=frame,expected="战斗",sent_count=len(times))
            missing[reason]=missing.get(reason,0)+1
            if not times and not announced and now-started>=.7:
                ctx.log("开场尚未出手，正在重新核对"+reason)
                announced=True
            plan.hidden()
            if lost is None:
                lost=now
                checked_missing=False
                world_checked=False
                check_at=now
                changes=None
                animating=False
                next_motion=now+3.2
                if times and not weekly and not rebind and frame is not None:
                    changes=retrying.region_settled((500,270,1420,810),first=frame)
                feedback.detail(ctx,"bt_missing")
            # 两次普通本自动绝技的实测特写约 4.6 秒。只在中景仍显著变化时保持短间隔看战斗，
            # 不把特写误当丢失目标后改成秒级补读。暂停、探索、胜负和明确遮挡仍按原节拍处理。
            if (not changes or frame is None or rebind or frozen or reason=="中央遮挡"
                    or lost_rounds is not None or now-lost>=5.2):
                animating=False
            elif now>=next_motion:
                animating=not changes(frame)
                next_motion=now+.28
            review_due=now-lost>=3.2 and not animating
            wait_reward=False
            if reason=="中央遮挡":
                feedback.detail(ctx,"bt_panel")
            # 一次漏帧绝不打断整局。特效后模板失配时只重读目标，绝不重进、再战或奖励操作。
            if frame is not None and now-lost>(.10 if len(times)<=1 else .26) and now>=fallback:
                fallback=now+.52
                # 动画和受击可暂时丢标。只检查暂停证据，不能替玩家按继续。
                if not pause_checked and now>=next_pause_check:
                    next_pause_check=now+.45
                    if check_pause(ctx,frame):
                        if now-lost>=19:
                            raise RuntimeError("暂停页缺少完整按钮，已保留现场")
                        continue
                if not rebind and reason not in ("中央遮挡","画面静止") and accepted(frame):
                    # 同一张冻结画面即使还能读出文字，也不能借重新标定绕过停手判定。
                    # 数字没变时沿用循环的采样节拍，不在已做完入场识别的旧帧上再停 40 毫秒。
                    if (reader.digits is None or
                            cv2.absdiff(reader.clock_detail(frame),reader.digits).mean()>1.15):
                        reader=Reader(frame,boss,mode_verified=known,healer_slot=healer)
                        # OCR 已在此帧确认了关卡和计时，及时消费这一帧，避免恰好下一帧又丢锚点。
                        rebuilt=reader.see(frame,coordinated=team)
                        if (rebuilt is not None and frame is ctx._frame and ctx.frame_epoch==ctx.focus_epoch==epoch
                                and not ctx.focus_pending.is_set()):
                            feedback.detail(ctx,"bt_back")
                            lost=None
                            lost_rounds=None
                            frozen=False
                            ctx._combat=(frame,reader)
                            if dispatch(ctx,plan,rebuilt,time.monotonic(),started,times,counts,press,gap_missing):
                                gap_missing=0.
                            continue
            # 特效也会满足旧的右下角方差条件。先查探索动作或领取提示，
            # 短特写期间持续等战斗标志，避免整页核对阻塞恢复后的第一个推荐键。
            if frame is not None and now-lost>.50 and now>=check_at:
                check_at=now+.45
                # 周本战后停在原场地，不会出现普通探索快捷栏。两帧专属标题缺一不可。
                if weekly and times:
                    from modules.weekly import case_review
                    if case_review.completed(frame):
                        receipt=combat.ReadScope(ctx)
                        current=retrying.observe(ctx)
                        ctx.check()
                        if receipt.moved(ctx):
                            receipt.check(ctx)
                            continue
                        receipt.check(ctx,current)
                        if epoch!=ctx.focus_epoch:
                            raise retrying.FrameChanged("周本结算双帧之间窗口或输入已变")
                        if current is not None and current is not frame and case_review.completed(current):
                            # 第二张标题的定位和补字耗时也在同一回执内，识别期间切窗则丢弃整组。
                            ctx.check()
                            if receipt.moved(ctx):
                                receipt.check(ctx)
                                continue
                            receipt.check(ctx,current)
                            result=case_review.FINISHED
                            frame=current
                            break
                        # 第二帧才是判定不符的直接依据，不能用第一帧冒充成功或继续决定。
                        frame=current
                        incidents.signal(ctx,"unstable",frame=frame,expected="结算")
                        if lost_rounds is None:
                            lost_rounds=_review_frames(ctx,frame,min(limit,lost+19,ctx.end),report=False)
                        continue
                # 实机有时探索栏和白标已回来，但“跳跃”短暂被遮挡。优先按固定探索快捷键核实，
                # 不让普通本等满 3.2 秒才读目标。周本仍沿用自己的胜利界面。
                # 英雄首领同帧仍有任务、姓名和清晰计时，仅静止时不扫探索键与领奖文字。
                # 暂停和上层照查。任一标记消失或进入原结算观察期，立即沿用完整分流。
                frozen_boss=(reason=="画面静止" and reader.boss_pair and not (weekly or outfit or material))
                outside=(lost_rounds is not None or review_due or
                         not frozen_boss and not weekly and bool(times) and bool(vision.exploration(frame)))
                if not outside and not frozen_boss:
                    cues=((1760,891,1826,929),(1756,934,1829,972),(1040,540,1170,589))
                    # 右侧快捷栏可能隐去，不能以其整区方差否决中央的独立奖励交互。
                    outside=any(w in ("跳跃","冲刺","领取奖励") for w in read(frame,cues))
                    if not outside:
                        signs=vision.sections(frame,(vision.text_area((1750,810,1870,1008)),vision.text_area(cues[2])))
                        # 这里只唤醒战后判页。奖励仍走原文及专用门槛，不据快捷栏推断胜负。
                        outside=any(t.text==name and t.bounds and vision.PAGE_SCORE<t.confidence<=1
                                    and position.inside(t.x,t.y,box) for t in signs.labels
                                    for name,box in zip(("跳跃","冲刺"),cues))
                        outside=outside or bool(signs.exact(("领取奖励",),cues[2]))
                # 已松键，暂停、本场目标、周本完成和明确奖励都没认出，才按需补查一次上层。
                # 轮廓只能提前唤起原来的结果页判读，不能直接确认退出、胜利或重新开战。
                if not outside and not checked_missing and frame is ctx._frame:
                    from modules.recovery import overlay
                    checked_missing=True
                    outside=bool(overlay.diagnose(ctx,frame,"战斗"))
                if outside:
                    before_scan=time.monotonic()
                    stats["full"]+=1
                    receipt=combat.ReadScope(ctx)
                    page=after_fight(frame)
                    if page.has(*PAUSE_HINTS):
                        # 标题先于按钮出现时等下一帧，不能把暂停当失败或胜利。
                        check_pause(ctx,frame,page)
                        if now-lost>19:
                            incidents.signal(ctx,"fight_pause",frame=frame,paused=True,expected="战斗")
                            raise RuntimeError("暂停页未核实可用按钮，已停止输入")
                        ctx.wait(.06)
                        continue
                    result=outcome(ctx,frame,page)
                    if weekly and result:
                        # 周本的完成标题不能由普通本结算框或探索栏替代。
                        result=""
                        incidents.signal(ctx,"read",frame=frame,expected="结算")
                        if lost_rounds is None:
                            lost_rounds=_review_frames(ctx,frame,min(limit,lost+19,ctx.end),report=False)
                    elif result and times and "胜利未核实" in result:
                        result=_reward_evidence(ctx,frame,page,epoch,deadline=min(limit,lost+19,ctx.end),
                                                attempt=attempt,scope=receipt,
                                                entering=not world_checked and lost_rounds is None)
                        world_checked=True
                        wait_reward=result==""
                        if result is None:
                            frame=ctx._frame
                            if lost_rounds is None:
                                lost_rounds=_review_frames(ctx,frame,min(limit,lost+19,ctx.end),report=False)
                    stats["scan"]=max(stats["scan"],time.monotonic()-before_scan)
                    check_at=time.monotonic() if wait_reward else time.monotonic()+1.2
                    if result:
                        ctx.check()
                        if receipt.moved(ctx):
                            receipt.check(ctx)
                            result=""
                            ctx._victory_marker=None
                            continue
                        receipt.check(ctx)
                        if ctx.focus_epoch!=epoch:
                            ctx._victory_marker=None
                            raise retrying.FrameChanged("战后判断时已切换窗口，未交接")
                        break
            # 普通动画结束后仍看不到目标或结果，才交回同一组分轮补读。
            if lost_rounds is None and review_due and not wait_reward:
                incidents.signal(ctx,"read",frame=frame,expected="战斗",sent_count=len(times),
                                 elapsed_ms=int((now-lost)*1000))
                lost_rounds=_review_frames(ctx,frame,min(limit,lost+19,ctx.end),report=False)
            if now-lost>19:
                incidents.signal(ctx,"timeout",frame=frame,expected="战斗",sent_count=len(times),
                                 elapsed_ms=int((now-lost)*1000))
                if not weekly and times and vars(ctx).get("_round_owner"):
                    result=""
                    break
                raise RuntimeError(f"战斗标志持续消失（主要缺失{max(missing,key=missing.get)}），未确认结算，已停止输入")
        elif frame is ctx._frame and ctx.frame_epoch==ctx.focus_epoch==epoch and not ctx.focus_pending.is_set():
            frozen=False
            if lost is not None:
                feedback.detail(ctx,"bt_back")
            lost=None
            lost_rounds=None
            # 一次选招只用当前画面。耗时用于诊断，下一次取图自然替代当前图。
            ctx._combat=(frame,reader)
            if dispatch(ctx,plan,sight,now,started,times,counts,press,gap_missing):
                gap_missing=0.
        else:
            press.close()
            ctx._combat=None
            # 真实切窗或换图后才重建观察，已发动作与冷却不变。
            pending=team and (plan.tries and plan.entered is None and not plan.switch_unclear
                              or plan.cast_started is not None and plan.retry)
            plan.hidden()
            reader.interrupted()
            if not stats["changed"] or pending:
                incidents.signal(ctx,"battle",frame=frame,expected="战斗",sent_count=len(times),
                                 elapsed_ms=int((now-captured)*1000),pending=bool(pending))
            stats["changed"]+=1
    press.close()
    if not result and times and not weekly and lost is not None:
        # 观察到期只结束出招。若战斗确实已退到原场探索页，把缺失的宝箱交还给寻奖纠错。
        # 不从超时推断胜利，仍在战斗、陌生页面或待确认弹窗均不能因此触发退出。
        bound=vars(ctx).get("_round_owner")
        if bound and bound.target==vars(ctx).get("last_dungeon") and bound.task==ctx.task_id:
            ctx.check()
            end_frame=retrying.observe(ctx)
            if (end_frame is not None and end_frame is ctx._frame and epoch==ctx.focus_epoch==ctx.frame_epoch
                    and not ctx.focus_pending.is_set()):
                final_page=after_fight(end_frame)
                if final_page.has(*FAILURES) or final_page.world():
                    result=outcome(ctx,end_frame,final_page)
    if not result or not times:
        # 采样后到达观察截止时保留这张判定图。切窗或换图不能借用之前的战斗图。
        current=frame if frame is ctx._frame and ctx.frame_epoch==ctx.focus_epoch==epoch else None
        incidents.signal(ctx,"timeout" if not result else "battle",frame=current,
                         expected="战斗",sent_count=len(times))
    if missing:
        ctx.log("暂停输入帧数  "+"，".join(f"{name} {number}" for name,number in missing.items()))
    if not result or not times:
        raise RuntimeError("本局未核实离场状态，不进入领取或下一局")
    feedback.detail(ctx,"bt_finished")
    return len(times),result


def dispatch(ctx,plan,sight,now,started,times,counts,press,gap_missing):
    """基于本帧最多发出一次操作。重标定和稳定帧共用去重、按键松开与统计规则。"""
    proof=ctx._combat
    if press.busy(sight,now):
        # 长按期间也读处决窗口和盾奶资源。确认发生击破才先松键，再用同一帧选择主 C，不叠加按键。
        if not isinstance(plan,Rotation) or not plan.observe_hold(sight,now):
            return False
        press.close()
    # 两种策略都会在选择时更新技能冷却、提示去重及切人进度。只暂存这一步的轻量状态，
    # 跳过截图、日志和队伍对象的深拷贝。取消一条未发指令时不让策略误以为已经出招。
    previous={k:v.copy() if type(v) in (dict,set,list) else v for k,v in vars(plan).items()}
    action=plan.choose(sight,now)
    # 换人确认未生效的首张原位帧在补按前送交公共现场，正常切人等待与技能后摇不计入。
    coordinated=isinstance(plan,Rotation)
    retry=coordinated and plan.retry_due and not previous["retry_due"]
    if coordinated and (plan.lost_switches>previous["lost_switches"] or retry):
        incidents.signal(ctx,"battle",frame=ctx._frame,action="切换角色",expected="战斗",
                         attempt=previous["tries"],limit=2,sent_count=len(times),target_same=retry)
    if coordinated and plan.cast_faults>previous["cast_faults"]:
        incidents.signal(ctx,"battle",frame=ctx._frame,expected="战斗",pending=True,
                         sent_count=len(times),target_same=bool(sight.slot==previous["target"]))
    if not action:
        return False
    # 初读与重新标定都从这里进入。换帧、换窗、换角色后不可把旧词框或旧意图交给临按。
    ctx.check()
    if (not proof or ctx._combat is not proof or proof[0] is not ctx._frame
            or proof[1].accepted is not proof[0] or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set()):
        vars(plan).update(previous)
        plan.hidden()
        if proof:
            proof[1].interrupted()
        ctx._combat=None
        incidents.signal(ctx,"battle",frame=proof[0] if proof else None,expected="战斗",sent_count=0)
        return False
    source,reader=proof
    from modules.control import screen_guard
    sent=ctx.delivered
    self_cost=bool(coordinated and action=="charge_skill" and plan.team.names[plan.target-1]=="法索")
    reader.rejected=""
    reader.intent=(source,action,sight,plan.target if coordinated else None,
                   plan.switch_source if coordinated else None,self_cost)
    try:
        press.send(action,sight,now,plan)
    except screen_guard.CombatChanged as error:
        if ctx.delivered!=sent:
            press.close()
            ctx._combat=None
            incidents.signal(ctx,"battle",error=error,expected="战斗",sent_count=max(0,ctx.delivered-sent))
            raise RuntimeError("战斗输入已送达，后继画面未核实，已停止输入") from error
        # 杀敌后的最后一次出招可能正好遇到计时栏消失。此时没有按下，清除决定并松开蓄力。
        # 继续原本有时限的战斗观察，只有新目标或真实战后凭据能驱动下一步。
        press.close()
        vars(plan).update(previous)
        if type(error) is SkillDimmed:
            reader.rejected=error.reason
        # 只回滚本次未发的决定。中间这段不可观察，旧换人或法索长按不能再用先前连续帧补按。
        plan.hidden()
        reader.interrupted()
        ctx._combat=None
        if not coordinated and action in ("skill","ultimate","strike"):
            # 技能亮暗或普通攻击时限变化时，换新图先衔接一拍。已发分支在上方退出。
            reader.strike_after_miss=True
        if reader.rejected and reader.rejected!=reader.last_rejection:
            # 异常首图或实测转暗时序已由看护登记。松手后只补记固定原因，不写识别原文。
            reader.last_rejection=reader.rejected
            ctx.log("临按撤销  ·  "+reader.rejected+"，本次未发，等新帧")
        feedback.detail(ctx,"bt_before")
        ctx.check()
        return False
    finally:
        reader.intent=None
        # 控制器在托管按下后才增加送达数。即使随后松键失败，也不能回滚已发动作或漏计次数。
        if ctx.delivered==sent+1:
            times.append(now)
            counts[action]=counts.get(action,0)+1
    if ctx.delivered!=sent+1:
        press.close()
        ctx._combat=None
        incidents.signal(ctx,"blocked",expected="战斗",sent_count=max(0,ctx.delivered-sent))
        raise RuntimeError("战斗动作没有唯一送达回执，未再次发出")
    reader.last_rejection=""
    if len(times)==1:
        feedback.detail(ctx,"bt_first")
        press.log(f"已发出首个战斗动作，距目标确认 {(now-started)*1000:.0f} 毫秒")
    if len(times)>1 and now-times[-2]>=.85:
        press.log(f"间隔 {(now-times[-2])*1000:.0f} 毫秒，期间战斗标志缺失峰值 {gap_missing*1000:.0f} 毫秒")
    return True
