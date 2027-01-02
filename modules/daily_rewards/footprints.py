"""城中漫游五档足迹的只读判定。只分析国服 1080p 待办页左栏，绝不向游戏发输入。"""
from dataclasses import dataclass

import cv2
import numpy as np
import threading
import weakref

from modules.daily_rewards import routine
from modules.control.vision import position, vision
from modules.daily_rewards import locate
from modules.session.navigation import field


# 国服五档礼物中心 x=328。实测按 20、40、60、80、100 分从下往上排列。
LEVELS=((20,688),(40,602),(60,516),(80,429),(100,342))
# 顺序与礼物中心完全一致，最终验收要求每一档都有勾，不能仅检查个数。
TARGETS=tuple(level for level,_ in LEVELS)
TICK_ROWS=dict(LEVELS)
# 先留足最外侧刻度的字宽和总分高度。额外取景只给笔画留白，归属仍按各自中心独立核实。
COLUMN=(307,303,445,864)
# GOAL 只表示末档门槛。总分按左下实读数字的三位宽度校验，达到末档后仍可继续累积。
GOAL=TARGETS[-1]
MAX_SCORE=999


@dataclass(frozen=True)
class Meter:
    """由总分、漫游页签和五档图案确认的分数、已领档位和亮灯档位。"""
    score:int
    opened:tuple
    ready:tuple

    @property
    def complete(self):
        """仅当总分达到五档上限、五处对勾完整且没有红点时返回真。"""
        return self.score>=GOAL and self.opened==TARGETS and not self.ready

    def same_gifts(self,other):
        """大字积分滚动不改变礼包身份。补点仍要原来的亮灯和对勾都没变。"""
        return isinstance(other,Meter) and self.ready==other.ready and self.opened==other.opened

    def received_from(self,before):
        """原亮灯档转成勾且旧勾都在就已到账。游戏可合领，积分动画和礼包切换不同步。"""
        return bool(before.ready and before.ready[0] in self.opened
                    and set(before.opened).issubset(self.opened))

    def describe(self):
        """给界面和日志同一份实测结果。缺分和满分漏领分别提示，绝不推算到账。"""
        title=f"活跃 {self.score} · 足迹已领 {len(self.opened)}/{len(TARGETS)}"
        if self.complete:
            return title+" · 五档已核实"
        if self.score<GOAL:
            return title+f" · 还差 {GOAL-self.score} 分"
        return title+" · 奖励待核对"

    def button(self,frame=None):
        """每次只处理最低一档。返回该档中心或空，绝不按列表下标越过已领档。"""
        if self.ready:
            value=self.ready[0]
            layout=_layout(frame) if frame is not None else None
            if layout and layout[0]==self:
                return vision.Label(f"足迹{value}",*layout[1][value])


def checked_meter(meter):
    """检查本机账本或分身传回的分数和两组档位，返回原值。未读到的空值由调用方另行处理。"""
    if (type(meter) is not Meter or type(meter.score) is not int or not 0<=meter.score<=MAX_SCORE
            or any(type(row) is not tuple or len(row)>len(TARGETS) or any(type(n) is not int for n in row)
                   for row in (meter.opened,meter.ready))):
        raise ValueError("活跃和足迹记录不符")
    # 已到门槛的礼物须按顺序恰好出现在两组中的一组。不补全漏读、不把分数折算成勾。
    earned=tuple(n for n in TARGETS if n<=meter.score)
    if (meter.opened!=tuple(n for n in earned if n in meter.opened)
            or meter.ready!=tuple(n for n in earned if n not in meter.opened)):
        raise ValueError("活跃和足迹记录不符")
    return meter


def _number(text):
    text=text.strip(".。")
    return int(text) if text.isascii() and text.isdigit() and 1<=len(text)<=3 else None


def score_glyphs(frame):
    """定位总分笔画。漫游入场时只用来判断进度列是否画好，不据此读数或领奖。"""
    # 70 实拍笔画高 55/56，小号刻度检测框约 28。按数字组的边界找字，不把左侧菱形切进来。
    l,t,r,b=position.expand((305,757,445,864))
    ink=np.uint8(frame[t:b,l:r].min(axis=2)>125)
    parts=cv2.connectedComponentsWithStats(ink)[2][1:].tolist()
    return sorted((x+l,y+t,x+l+w,y+t+h) for x,y,w,h,n in parts
                  if 4<=w<=46 and 42<=h<=76 and n>=65 and 0<x<x+w<r-l and 0<y<y+h<b-t)


def column_ready(first):
    """进度柱停止滑入并已画出大字时，直接交给五档读图。"""
    from modules.recovery import retrying
    return retrying.region_settled(COLUMN,first=first,ready=score_glyphs)


def _large_mark(frame):
    """整列漏掉活跃总分时，按实测大字组单独复读。只返回完整、唯一且有两种留白支持的字框。"""
    glyphs=score_glyphs(frame)
    groups=[]
    for left,top,right,bottom in glyphs:
        # 等高字组以笔画主体重叠判断同行，保留字间空隙限制，不以首尾各 8 像素否决同一组。
        if groups and -2<=left-groups[-1][2]<=16 and (
                min(bottom,groups[-1][3])-max(top,groups[-1][1])>=
                .75*max(bottom-top,groups[-1][3]-groups[-1][1])):
            a,c,_,d=groups.pop()
            groups.append((a,min(c,top),right,max(d,bottom)))
        else:
            groups.append((left,top,right,bottom))
    hits=[]
    for a,c,x,y in groups:
        cx,cy=(a+x)//2,(c+y)//2
        if not position.near(cx,cy,375,814) or not 6<=x-a<=3*42:
            continue
        boxes=tuple((a-u,c-v,x+u,y+v) for u,v in ((9,6),(14,8),(18,10),(6,4)))
        rows=[(_number(word),score) for word,score in vision.words_at(frame,*boxes)
              if .47<=score<=1 and _number(word) is not None]
        if len({number for number,_ in rows})!=1 or len(rows)<2:
            continue
        number=rows[0][0]
        if not 7*len(str(number))<=x-a<=42*len(str(number)):
            continue
        quality=sorted((q for _,q in rows),reverse=True)[1]
        hits.append(vision.Label(str(number),cx,cy,quality,bounds=(a,c,x,y)))
    return hits[0] if len(hits)==1 else None


def _score_data(frame):
    """领前、领后积分及五档判读共用本帧的同一列。只保留一个不可写帧的弱引用。"""
    last=getattr(_latest,"score",None)
    if last and last[0]() is frame and not frame.flags.writeable:
        return last[1]
    outer=vision.text_area(COLUMN)
    column=vision.frame_page(frame)
    if column is None or not column.daily():
        column=vision.sections(frame,(outer,))
    result=_read_score(frame,outer,column),column
    if not frame.flags.writeable:
        _latest.score=(weakref.ref(frame),result)
    return result


def _score(frame):
    return _score_data(frame)[0]


def _read_score(frame,outer,column):
    """总分在五档数值下方。重复数字须先按所属档位排除，不以离旧坐标最近者为准。"""
    numbers=[t for t in column.labels if _number(t.text) is not None and t.bounds
             and (position.near(t.x,t.y,375,814) or any(
                 position.inside(t.x,t.y,(385,y,405,y)) for _,y in LEVELS))]
    # 只读出四五枚刻度同样需要补总分。绝不能让最底一枚小号刻度冒充总分。
    if not any(m.bounds[3]-m.bounds[1]>=42 and position.near(m.x,m.y,375,814) for m in numbers):
        extra=_large_mark(frame)
        if extra is not None:
            numbers.append(extra)
    choices=[]
    for mark in numbers:
        if mark.bounds[3]-mark.bounds[1]<42 or not position.near(mark.x,mark.y,375,814):
            continue
        ticks={}
        for other in numbers:
            if other is mark:
                continue
            number=_number(other.text)
            # 刻度列早期按 x=385 定位，首三档实测约 405。两种版式都按原刻度位置外扩，
            # 不再把实测刻度向右平移 150 后的 555 误排除；同值、顺序与图案仍逐档核对。
            if (number not in TARGETS or number in ticks or other.y>=mark.y
                    or not position.inside(other.x,other.y,(385,TICK_ROWS[number],405,TICK_ROWS[number]))):
                break
            ticks[number]=other
        else:
            seq=[ticks[n].y for n in TARGETS if n in ticks]
            if all(a>b for a,b in zip(seq,seq[1:])):
                choices.append((mark,ticks))
    if not numbers:
        # 整列检测没有字时，公共同帧补读必须给出完整数值且能重新测到唯一字框。
        boxes=((329,777,421,851),(318,769,432,859),(323,774,427,854))
        raw=vision.local_value(frame,boxes,r"[.。]?[0-9]{1,3}[.。]?",min_score=.47,require_bounds=True)
        if raw:
            # 已核三种框的完整数值，复查同一唯一大字。不能用按钮默认分数再次卡住总分。
            hit=locate.caption(vision.Page(()),(raw,),boxes[0],frame=frame)
            if hit and hit.bounds and hit.bounds[3]-hit.bounds[1]>=42 and position.near(hit.x,hit.y,375,814):
                choices.append((hit,{}))
    if len(choices)!=1:
        return None
    mark,ticks=choices[0]
    # 只有左栏实测到的完整字形可作为领前、领后的积分差。弱分补读仍绑定这一枚
    # 数字，扩大搜索内的其它档位由上方行序排除，不能拿它们代替总分。
    if (not mark.bounds or mark.bounds[0]<=outer[0] or mark.bounds[1]<=outer[1]
            or mark.bounds[2]>=outer[2] or mark.bounds[3]>=outer[3]):
        return None
    value=_number(mark.text)
    if mark.confidence<.60:
        l,t,r,b=mark.bounds
        boxes=tuple((l-d,t-d,r+d,b+d) for d in (4,8,12))
        # 这里的标题已经过整列实测，直接复读本字框。再次外扩会把相邻档位一起送入总分判定。
        texts=[text for text,q in vision.words_at(frame,*boxes) if q>=.47 and text]
        if len(texts)<2 or any(_number(text)!=value for text in texts):
            return None
    return value,mark,ticks


def _numbers(frame,page):
    """积分增长是回执证据，原位单框的裁切残数不能直接用于差值。"""
    # 漫游文字任务的到账证据是实读积分增长。礼物对勾用于左栏领取，不能让它的动画遮住总分。
    # 只接受总分的大号字框（分数 50 的实测高度 72，档位数字约 28），且在完整档位列下方。
    return _task_number(_score(frame))


def _task_number(reading):
    if not reading:
        return None
    value,mark,ticks=reading
    if mark.bounds[3]-mark.bounds[1]<42 or not ticks or any(t.y>=mark.bounds[1] for t in ticks.values()):
        return None
    return value


# 只有三档真实数字和对应的灰底礼物都已核实，才能把首档未开作为积分变化的下界证据。
# 它不是具体积分，不能入账、估算总分或放行领取足迹。
FIRST_LOCKED=object()


def _tick_icon(frame,tick,base,expected):
    """两版刻度的实测组偏移。只补读暗底或低对比勾，不能从刻度构造可点的红灯位置。"""
    matches=[]
    for column in (405,385):
        x=tick.x-column+328
        if not position.near(x,tick.y,328,base):
            continue
        state=_light(frame,tick.y,x=x)
        # 亮灯与勾不能互换。侧移后的半片暗底本身不能推翻另一取景读清的完整双线勾。
        if expected=="checked" and state=="locked":
            continue
        if state and state!=expected:
            return None
        if state:
            matches.append(x)
    # 两个暗底取样可能都覆盖同一礼物，只作锁定旁证。双勾位置不唯一则不认勾。
    return matches[0] if matches and (expected=="locked" or len(matches)==1) else None


def task_baseline(frame):
    """保留本次领前实际大字。大字漏检时，独立核对同列首三档是否仍全部锁定。"""
    reading,column=_score_data(frame)
    score=_task_number(reading)
    if score is not None:
        return score
    sequence=[]
    for value,base in LEVELS[:3]:
        ticks=[m for m in column.labels if m.bounds and _number(m.text)==value
               and m.confidence>=.60 and m.bounds[3]-m.bounds[1]<42
               and position.inside(m.x,m.y,(385,base,405,base))]
        if len(ticks)!=1:
            return None
        mark=ticks[0]
        y=mark.y
        if _tick_icon(frame,mark,base,"locked") is None or (sequence and y>=sequence[-1]):
            return None
        sequence.append(y)
    # 实测的亮点、对勾或档位冲突优先，不能把已开档位当成未解锁。
    if any(any(position.near(x,y,328,base) for _,base in LEVELS[:3]) for x,y,_ in _icons(frame)):
        return None
    return FIRST_LOCKED


def _light(frame,y,*,x=328):
    """识别指定礼物右上角的正圆红点和亮底。返回亮灯、对勾、锁定或未知。"""
    # 样例 40 分和 100 分的实拍红点约 143 像素，位于 (352, y-20)。色块过大、偏离或多处都忽略。
    if not (26<=x<=1886 and 30<=y<=1054):
        return None
    tag=frame[y-30:y-9,x+12:x+34]
    red=cv2.inRange(tag,(1,2,150),(107,110,255))
    tile=cv2.cvtColor(frame[y-20:y+20,x-19:x+19],cv2.COLOR_BGR2GRAY)
    count=cv2.countNonZero(red)
    if count==0:
        if routine.checked(frame,y,x=x):
            return "checked"
        # 未解锁礼物的实测均值为 70，亮灯后的图标均值为 185 至 225。
        return "locked" if 24<tile.mean()<103 and tile.std()>8 else None
    if not 85<=count<=198:
        return None
    components,_,stats,_=cv2.connectedComponentsWithStats(red)
    # 红色外晕在 100 分实机图中偶发 1 个孤立像素，不得形成第二个独立红点。
    large=[i for i in range(1,components) if stats[i,4]>=85]
    if len(large)!=1 or count-stats[large[0],4]>2:
        return None
    left,top,w,h,area=stats[large[0]]
    # _icons 已按红点实测位置重建图标。即使质心居中，截断或实心方块也不能当红点。
    contained=(0<left and left+w<tag.shape[1] and 0<top and top+h<tag.shape[0]
               and .57*w*h<=area<=.94*w*h)
    if (not contained
            or not (10<=w<=18 and 10<=h<=18 and abs(w-h)<=4)
            or not 145<=tile.mean()<=249 or (tile>156).mean()<.47 or tile.std()<10):
        return None
    return "ready"


_latest=threading.local()


def _icons(frame):
    """一张实拍只定位一次。先锁定实见红点和亮底，未覆盖的礼物再找已领勾。"""
    last=getattr(_latest,"icons",None)
    if last and last[0]() is frame and not frame.flags.writeable:
        return last[1]
    icons=_find_icons(frame)
    if not frame.flags.writeable:
        _latest.icons=(weakref.ref(frame),icons)
    return icons


def _find_icons(frame):
    """在整列外扩区内找完整红点和勾。位置容差由公共参数决定，去重只看同一图案的重叠。"""
    l,t,r,b=position.expand((302,312,362,714))
    patch=frame[t:b,l:r]
    red=cv2.inRange(patch,(1,2,150),(107,110,255))
    candidates=[]
    for u,v,w,h,n in cv2.connectedComponentsWithStats(red)[2][1:]:
        if not (10<=w<=18 and 10<=h<=18 and 85<=n<=198):
            continue
        x,y=int(l+u+w//2-24),int(t+v+h//2+20)
        if (any(position.near(x,y,328,base) for _,base in LEVELS)
                and _light(frame,y,x=x)=="ready"):
            candidates.append((x,y,"ready"))

    # 满列都亮时已经认齐，不在礼盒高光和边缘上再找勾。
    if len(candidates)==len(LEVELS):
        return sorted(candidates,key=lambda p:-p[1])
    half_step=min(a-b for (_,a),(_,b) in zip(LEVELS,LEVELS[1:]))/2
    # 只找有完整对勾笔画的候选，不能把同列的暗色礼物当作已领。
    template=np.zeros((52,52),np.uint8)
    cv2.polylines(template,[np.array([(12,24),(23,34),(41,16)],np.int32)],False,1,2)
    scores=cv2.matchTemplate(cv2.cvtColor(patch,cv2.COLOR_BGR2GRAY),template,cv2.TM_CCOEFF_NORMED)
    for _ in range(12):
        _,ratio,_,(a,c)=cv2.minMaxLoc(scores)
        if ratio<.20:
            break
        scores[max(c-25,0):c+26,max(a-25,0):a+26]=-1
        x,y=l+a+26,t+c+26
        # 对勾模板 52×52，亮礼物边缘也命中。红点优先，勾按匹配度从高到低去重。
        if not any(position.near(x,y,328,base) for _,base in LEVELS):
            continue
        if any(abs(y-iy)<half_step and abs(x-ix)<template.shape[1] for ix,iy,_ in candidates):
            continue
        if _light(frame,y,x=x)=="checked":
            candidates.append((x,y,"checked"))
    return sorted(candidates,key=lambda p:-p[1])


def _layout(frame):
    """总分决定应亮的档位数，图形决定每档状态。按实测顺序和档位数字排他配对。"""
    last=getattr(_latest,"last",None)
    if last and last[0]() is frame and not frame.flags.writeable:
        return last[1]
    reading=_score(frame)
    if not reading:
        return None
    score,mark,ticks=reading
    earned=[level for level in TARGETS if score>=level]
    # 总分左侧的菱形徽记也有两条斜笔，会被宽区模板当成额外勾。用同帧实测的总分上沿分隔，
    # 不按绝对纵坐标裁切；任何真正的礼物图标和档位数字都必须在总分上方。
    icons=[p for p in _icons(frame) if p[1]<mark.bounds[1]]
    if len(icons)<len(earned):
        # 原版图标与总分一起移动时，允许按已测列位移补查低对比的勾。仍要求每档独立通过形状检验。
        for value,base in LEVELS[:len(earned)]:
            x,y=328+mark.x-375,base+mark.y-814
            if value in ticks:
                # 数字和礼物属于同档，横移不必与下方的大号总分完全一致。
                y=ticks[value].y
                if _light(frame,y,x=x)!="checked":
                    x=_tick_icon(frame,ticks[value],base,"checked")
                    if x is None:
                        continue
            if not any(abs(y-i[1])<43 for i in icons) and _light(frame,y,x=x)=="checked":
                icons.append((x,y,"checked"))
        icons.sort(key=lambda p:-p[1])
    if len(icons)!=len(earned):
        return None
    positions={}
    opened=[]
    ready=[]
    shifts=[]
    # 图标列与刻度列可独立移动。五个数字齐全、至少两枚独立实测图案同向对齐时，
    # 可按共同偏移复读未解锁的暗底。仅凭一枚或缺行时仍按半个行距排除串档。
    row_offset=0
    if len(icons)>=2 and len(ticks)==len(LEVELS):
        offsets=[ticks[value].y-y for (value,_),(_,y,_) in zip(LEVELS,icons)]
        if any(abs(d)>=43 for d in offsets) and max(offsets)-min(offsets)<43:
            row_offset=int(np.median(offsets))
    for (value,base),(x,y,state) in zip(LEVELS,icons):
        if not position.near(x,y,328,base) or value in ticks and abs(ticks[value].y-y-row_offset)>=43:
            return None
        if any(abs(y-ay)<43 for _,ay in positions.values()):
            return None
        positions[value]=(x,y)
        shifts.append((x-328,y-base))
        (ready if state=="ready" else opened).append(value)
    # 未解锁的礼物不具备点击资格。跟随该档数字或已定位的同列图案，仅复核暗底状态。
    dx,dy=(map(int,np.median(shifts,axis=0)) if shifts else (mark.x-375,mark.y-814))
    for value,base in LEVELS[len(earned):]:
        y=ticks[value].y-row_offset if value in ticks else base+dy
        x=328+dx
        state=_light(frame,y,x=x)
        if state is None and value in ticks and not row_offset:
            x=_tick_icon(frame,ticks[value],base,"locked")
            if x is None:
                return None
            state="locked"
        if not position.near(x,y,328,base) or state!="locked":
            return None
        positions[value]=(x,y)
    # 分数在五档下方，绝不能让缺失的总分被邻近的 20 分刻度冒充。
    ordered=[positions[n][1] for n in TARGETS]
    if mark.y<=ordered[0] or any(a<=b for a,b in zip(ordered,ordered[1:])):
        return None
    result=Meter(score,tuple(opened),tuple(ready)),positions
    if not frame.flags.writeable:
        _latest.last=(weakref.ref(frame),result)
    return result


def read(frame,page):
    """标题、分数、每档的当前图标和原页风险状态都通过后，才可返回业务读数。"""
    if (frame.shape!=(1080,1920,3) or not field.target(page,"daily_back")
            or page.has("删除","消耗确认","进入历练","领取奖励","已获得","是否","支付","选择奖励","点击空白")):
        return None
    result=_layout(frame)
    return result[0] if result else None


def explain_gap(frame,page):
    """只说明缺项，不对新帧重跑 OCR，也不改变业务判断。"""
    if not field.target(page,"daily_back"):
        return "未定位漫游标题或返回入口"
    if page.has("删除","消耗确认","进入历练","领取奖励","已获得","是否","支付","选择奖励","点击空白"):
        return "当前帧仍有其他操作或发奖提示"
    reading=_score(frame)
    if not reading:
        return "总分和下方大字、上方刻度未分清"
    score,_,ticks=reading
    icons=_icons(frame)
    lights=sum(state=="ready" for _,_,state in icons)
    return (f"实分 {score}，刻度 {len(ticks)}，红点 {lights}，勾 {len(icons)-lights}，"
            f"待对齐图标 {[(x,y,state) for x,y,state in icons]}")


def consistent(frame,state):
    """在最后一帧核对五档图案，必须与已读分数和各档状态完全相符。"""
    current=_layout(frame)
    return bool(current and current[0]==state)
