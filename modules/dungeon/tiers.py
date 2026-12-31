"""历练的六档难度。先读标题、锁和选中行，再交给独立的费用与入口校验。"""
from modules.dungeon import click_result, reading, locating
from modules.recovery import clicks
from modules.recovery import incidents, retrying
from dataclasses import dataclass, field
import threading
import time
import weakref
import cv2
import numpy as np
from modules.control.vision import position, vision
from modules.recovery import menu_recovery


# 1080p 英雄的道路实测六行，首行中心 145，相邻行差 81。0 表示选择最高已解锁。
LEVELS=tuple(word+"阶" for word in "一二三四五六")
CHOICES=("最高已解锁",*LEVELS)
CENTERS=tuple(145+i*81 for i in range(6))


def centers(name):
    """按同名副本的真实排版返回六行中心。周本的次数提示占一行，实测首行从 145 下移至 175。"""
    from modules.dungeon import material_cards
    return tuple(y+30 for y in CENTERS) if name in material_cards.CASES else CENTERS


def entry_page(frame,name):
    """为入场或预览取当前选阶文字。周本次数由周本报价读取，结清退出只校验同名同阶。"""
    from modules.dungeon import material_cards
    if name in material_cards.CASES:
        from modules.weekly import case_review
        return case_review.entry_page(frame,name)
    # 标题、六行、右栏档位与入场按钮分别重定位。动作不得使用固定采样框心。
    # 右栏最下沿仍须能读全阶名，额外留白只用于取景。实际行列仍按原区及相邻行复核。
    return vision.sections(frame,(vision.text_area((54,20,352,612)),vision.text_area((1430,36,1740,155)),
                                  position.expand((1425,302,1571,402)),position.expand((1420,760,1810,1025)))).safe()


def validate(tier):
    """验证整数档位，避免勾选框 True 被当作一阶。"""
    if type(tier) is not int or not 0<=tier<=6:
        raise ValueError("历练难度须为 1 至 6，或 0 代表最高已解锁")
    return tier


def title(tier):
    """按一基阶数或 0 返回界面文字。"""
    return CHOICES[validate(tier)]


@dataclass(frozen=True)
class State:
    """选中的一阶到六阶、确定开放的行、确定有锁的行。无法判断的行不进两个列表。"""
    selected: int
    available: tuple
    locked: tuple
    points: tuple=field(default=(),compare=False)
    labels: tuple=field(default=(),compare=False)
    button: object=field(default=None,compare=False)
    right: object=field(default=None,compare=False)

    def point(self,tier):
        """取当前帧已开放的实际阶数行中心。没有该行证据时不返回猜测位置。"""
        return self.points[tier-1] if self.points and tier in self.available else None

    def accepts(self,tier,point):
        """查找范围与落点许可分离。目标点须落在本帧同一档位内部，不能跨越相邻阶。"""
        return bool(point and self.point(tier) and self.labels and locating.contains(self.labels[tier-1],point))

    def choose(self,requested):
        """解析希望进入的难度，禁止自动降档、猜测越过灰色行或改选其他关卡。"""
        validate(requested)
        if requested in self.locked:
            raise RuntimeError(title(requested)+"尚未解锁，未点击，也未改选其他难度")
        if not requested:
            if len(self.available)+len(self.locked)!=len(LEVELS) or self.available!=tuple(range(1,len(self.available)+1)):
                raise RuntimeError("不能确认最高已解锁难度，请指定已开放的阶数")
            return max(self.available)
        if requested not in self.available:
            raise RuntimeError(title(requested)+"开放状态不明，未点击")
        return requested

    def describe(self):
        """返回可直接显示的选阶结果，未知与未解锁分开显示。"""
        parts=["已选"+title(self.selected)]
        for word,rows in (("已开放",self.available),("锁定",self.locked),
                          ("未读清",tuple(i for i in range(1,7) if i not in self.locked+self.available))):
            if rows:
                parts.append(word+" "+"、".join(title(i) for i in rows))
        return "  ·  ".join(parts)


def _locks(frame,positions,name):
    """在整列扩展区枚举完整锁。横向随列滑动，各行按当前实测中心和行间中线分配。"""
    # 实拍锁体位于 x=319..339，锁梁高 10 像素。模板仅以基本几何图形描述，不含客户端资源。
    key=np.zeros((35,31),np.uint8)
    cv2.ellipse(key,(15,17),(7,10),0,180,360,255,2)
    key[15:29,5:26]=255
    cv2.circle(key,(15,20),3,0,-1)
    key[21:27,14:17]=0
    original=centers(name)
    # 中心在边界时还需完整容纳 31×35 模板，不把模板留白计入中心许可。
    l,t,r,b=vision.text_area((307,original[0]-23,352,original[-1]+23))
    gray=cv2.cvtColor(frame[t:b,l:r],cv2.COLOR_BGR2GRAY)
    scores=cv2.matchTemplate(cv2.GaussianBlur(gray,(3,3),.8),cv2.GaussianBlur(key,(3,3),.8),cv2.TM_CCOEFF_NORMED)
    peaks=np.argwhere((scores>.74)&(scores==cv2.dilate(scores,np.ones((19,17),np.uint8))))
    locked=set()
    for py,px in peaks:
        x,y=int(l+px+15),int(t+py+17)
        owner=min(range(len(positions)),key=lambda i:abs(positions[i]-y))
        if not position.inside(x,y,(307,original[owner]-23,352,original[owner]+23)):
            continue
        if not _in_row(positions,owner,y):
            return None
        # 两个峰落入同一行或锁梁、锁体缺边时，不把该行猜成已解锁。
        patch=gray[py:py+35,px:px+31]
        if owner+1 in locked or patch.shape!=key.shape or patch.std()<8:
            return None
        locked.add(owner+1)
    return locked


def _matches(value,name,idx):
    """只在行装八个名字内校正一次错字，阶数仍须精确。其余副本保持原有规则。"""
    from modules.dungeon import gear
    raw,score=value
    word="".join(raw.split())
    suffix=title(idx)
    if name in gear.NAMES:
        return bool(vision.PAGE_SCORE<score<=1 and word.endswith(suffix)
                    and gear.closest(word[:-len(suffix)].rstrip("·-"))==name)
    return bool(vision.PAGE_SCORE<score<=1 and word in (name+"·"+suffix,name+suffix))


def _level_text(frame,item,name):
    """从左列实测的短阶名或“关名·阶名”识别阶数。右栏和入场时仍须核实完整关名与难度。"""
    word=item.text.strip()
    if word in LEVELS:
        return word
    if not word.endswith(LEVELS) or not locating.measured(item):
        return None
    tail=word[-2:]
    idx=LEVELS.index(tail)+1
    if _matches((word,item.confidence),name,idx):
        return tail
    # 周本左栏的罗马序号有时与关名合框，或“焚”读成“樊”。只对同一行重新切字，不用近似字授权。
    # 阶名始终取完整后缀。实测标题高约 30，右缘与行内字组的宽度随关名长度换算。
    l,t,r,b=item.bounds
    width=20*(len(name)+2)+10
    crops=tuple(dict.fromkeys(box for box in (
        (l-1,t-1,r+1,b+1),(r-width,item.y-16,r+4,item.y+16),
        (r-width-5,item.y-20,r+9,item.y+20)) if box[0]>=0 and box[1]>=0 and box[2]<=1920 and box[3]<=1080))
    if not crops:
        return None
    rows=vision.words_at(frame,*crops)
    if any(vision.PAGE_SCORE<q<=1 and w.endswith(LEVELS) and not w.endswith(tail) for w,q in rows):
        return None
    return tail if any(_matches(row,name,idx) for row in rows) else None


def _in_row(rows,index,y):
    """按相邻两行实测中线分配，首末行向外延续半个行距。正好落在中线时拒绝。"""
    center=rows[index]
    above=rows[index-1] if index else 2*center-rows[1]
    below=rows[index+1] if index+1<len(rows) else 2*center-rows[-2]
    return above+center<2*y<center+below


def _row_layout(frame,page,name,selected_label=None):
    """只用左栏实测阶数建立行距。缺字行可推算读数带，不能推算点击点。"""
    default=centers(name)
    records={}
    view=page
    area=(102,default[0]-24,249,default[-1]+24)
    if not any(t.text.endswith(LEVELS) and position.inside(t.x,t.y,area) and locating.measured(t)
               for t in page.labels):
        view=vision.sections(frame,(vision.text_area(area),)).safe()
    for item in view.labels:
        if (not locating.ordinary(item)
                or not position.inside(item.x,item.y,(102,default[0]-24,249,default[-1]+24))):
            continue
        level=_level_text(frame,item,name)
        if not level:
            continue
        idx=LEVELS.index(level)
        if not position.inside(item.x,item.y,(102,default[idx]-24,249,default[idx]+24)):
            continue
        if idx in records:
            return None
        records[idx]=item
    # 右栏只提供要找的阶名。若高亮行恰好漏字，先独立重定位该行再拟合列，不能先按旧行心判亮度。
    if selected_label is not None:
        candidates=[i for i in range(6) if _matches((selected_label.text,selected_label.confidence),name,i+1)]
        if len(candidates)!=1:
            return None
        idx=candidates[0]
        if idx not in records:
            item=locating.page_label(None,(LEVELS[idx],),(102,default[idx]-24,249,default[idx]+24),frame=frame)
            if locating.measured(item):
                records[idx]=item
    if not records:
        return None
    # 只用相邻的实测行插补缺失行的读数带。整列不再因某一行偏移差跨过固定值而失效。
    indices=sorted(records)
    if any(records[a].bounds[3]>=records[b].bounds[1] for a,b in zip(indices,indices[1:])):
        return None
    shifts=[records[i].y-default[i] for i in indices]
    rows=tuple(cy+round(float(np.interp(i,indices,shifts))) for i,cy in enumerate(default))
    dx=round(float(np.median([item.x for item in records.values()])))-176
    # 名义行距 81，锁高 35。间隔不足以分开两行的锁时不推断解锁。
    if any(b-a<35 for a,b in zip(rows,rows[1:])) or 302+dx<=0 or 54+dx>=1920:
        return None
    return dx,rows,tuple(records.get(i) for i in range(len(default)))


def _selected_row(frame,positions,name,label,dx=0,labels=()):
    """先用右栏唯一的实阶确定候选行。仅在整页亮度偏移时以同行及相邻底色反差互证。"""
    candidates=[idx for idx in range(1,len(positions)+1)
                if _matches((label.text,label.confidence),name,idx)]
    if len(candidates)!=1:
        return None
    tier=candidates[0]
    if not 0<=positions[tier-1]<1080:
        return None
    # 列表上移时未显示的相邻行保持未知，不能把负下标绕回屏幕底部。
    # 逐行跟随实测阶名，缺字行才使用共同列宽。纵向取样不越过相邻行中线。
    shifts=[item.x-176 if item is not None else dx for item in labels] if labels else [dx]*len(positions)
    def band(i,left,right):
        y=positions[i]
        top=max(0,y-21,(positions[i-1]+y)//2+1 if i else 0)
        bottom=min(1080,y+22,(positions[i+1]+y+1)//2 if i+1<len(positions) else 1080)
        l,r=max(0,left+shifts[i]),min(1920,right+shifts[i])
        if top>=bottom or l>=r:
            return None
        return float(np.median(frame[top:bottom,l:r:3]))
    levels=[band(i,54,302) if 0<=y<1080 else None for i,y in enumerate(positions)]
    if levels[tier-1] is None:
        return None
    levels=[level if level is not None else -1. for level in levels]
    bright=[idx for idx,value in enumerate(levels,1) if value>118]
    if len(bright)==1:
        # 唯一高亮指向另一行时属于矛盾，绝不能借用右栏去覆盖。
        return tier if bright[0]==tier else None

    # 原行亮度整体偏暗或悬停同时点亮另一行，补证分支只接受精确全名和阶数。
    word="".join(label.text.split())
    suffix=title(tier)
    expected=(name+"·"+suffix,name+suffix)
    if not locating.ordinary(label) or word not in expected:
        return None
    chosen=tier-1
    other=max(value for i,value in enumerate(levels) if i!=chosen)
    # 沿用原弱亮字 90 与高亮 118 的差作保守对比余量。不能靠全暗画面中相对最亮的一行选阶。
    contrast=118-90
    if levels[chosen]<=90 or levels[chosen]-other<contrast:
        return None
    neighbors=[i for i,cy in enumerate(positions) if abs(i-chosen)==1 and 0<=cy<1080]
    if not neighbors:
        return None
    # 避开阶数字样和锁。任一行贴左边时，在各自行内比较仍可见的右侧两段。
    bands=((54,102),(250,302)) if min(shifts[i] for i in [chosen,*neighbors])>=-54 else ((252,275),(278,302))
    for left,right in bands:
        own=band(chosen,left,right)
        adjacent=[band(i,left,right) for i in neighbors]
        if own is None or None in adjacent or own-max(adjacent)<contrast:
            return None
    # 行装上游可能已校正过一字。相对亮度分支另读原始右栏，不能把校正结果当作精确全名。
    from modules.dungeon import gear
    if name in gear.NAMES:
        raw=locating.page_label(None,expected,(1430,96,1695,155),frame=frame)
        if not raw or raw.text not in expected:
            return None
    return tier


def reject_other(ctx,page,frame,name):
    """接手时只拒绝明确的另一关。缺字交给原选阶或原预览退出流程补读，绝不据此入场。"""
    from modules.dungeon import gear, material_cards
    names=(*material_cards.DESTINATIONS,"英雄的道路",*gear.NAMES)
    if any(t.text in names and t.text!=name and position.inside(t.x,t.y,(80,20,231,92))
           for t in page.labels):
        incidents.signal(ctx,"wrong_view",frame=frame)
        raise RuntimeError("当前选阶页与指定副本不符，未操作")


def preview_name(page,frame=None):
    """凭同帧左上关名、右侧完整阶名及右下进入按钮识别当前预览，不推断可挑战或可领取。"""
    from modules.dungeon import gear, material_cards
    if page is None or page.blocking_notice() or (frame is None and not page.has("进入历练")):
        return None
    names=(*material_cards.DESTINATIONS,"英雄的道路",*gear.NAMES)
    label=locating.page_label(page,names,(80,20,231,92),frame=frame)
    if not label or not locating.page_label(page,("进入历练",),(1490,956,1810,1025),frame=frame):
        return None
    # 日志隐私核验只能读已遮号的这份页面，不向图像引擎另取现场。
    right=[item for item in page.labels if position.inside(item.x,item.y,(1430,96,1695,155))
           and item.text.strip().endswith(LEVELS)]
    if len(right)==1 and locating.ordinary(right[0]) and any(
            _matches((right[0].text,right[0].confidence),label.text,i) for i in range(1,len(LEVELS)+1)):
        return label.text
    # 全页漏掉右侧或文字置信度偏低时，只在同帧原栏补读，左右不同名仍拒绝交接。
    if frame is not None and (not right or len(right)==1 and not locating.ordinary(right[0])):
        actual=selected_title(frame,page)
        if actual and any(_matches((actual.text,actual.confidence),label.text,i) for i in range(1,len(LEVELS)+1)):
            return label.text
    return None


def stage_title(frame,page,name):
    """核对选阶页唯一左上关名。实际候选先按全组排他，不能用期望关名滤掉另一关。"""
    from modules.dungeon import gear, material_cards
    names=(*material_cards.DESTINATIONS,"英雄的道路",*gear.NAMES)
    label=locating.page_label(page,names,(80,20,231,92),frame=frame)
    return label if label and label.text==name else None


def selected_title(frame,page):
    """只在唯一右栏完整阶名上补同一原文，不能从目标档位反推本帧的实际阶数。"""
    box=(1430,96,1695,155)
    hits=[t for t in page.labels if position.inside(t.x,t.y,box) and t.text.strip().endswith(LEVELS)]
    if not hits:
        hits=[t for t in vision.measured_labels(frame,box) if t.text.strip().endswith(LEVELS)]
    if len(hits)!=1:
        return None
    label=hits[0]
    if not locating.measured(label):
        hits=[t for t in vision.measured_labels(frame,box) if t.text.strip().endswith(LEVELS)]
        if len(hits)!=1 or hits[0].text!=label.text:
            return None
        label=hits[0]
    if not locating.ordinary(label) and locating.measured(label):
        label=vision.ocr_review.measured(frame,label,(label.text,),locating.PAGE_MINIMUM)
    return label if locating.ordinary(label) else None


_last=threading.local()


def observed(frame,page,name,*,requested=0):
    """同一只读帧、同一份页面和原关才可交接判据，不传递选阶、计费或点击资格。"""
    last=getattr(_last,"choice",None)
    if (frame is not None and last and last[0]() is frame and not frame.flags.writeable
            and last[1] is page and last[2]==name and last[4] in (0,requested)):
        return last[3]
    return None


def inspect(frame,page,name,*,requested=0):
    """同帧的选阶、展示余额和入场共用实测结果。视图变更后独立复核。"""
    state=observed(frame,page,name,requested=requested)
    if state is None:
        state=_inspect(frame,page,name,requested)
        if state and not frame.flags.writeable:
            _last.choice=(weakref.ref(frame),page,name,state,requested)
    return state


def _inspect(frame,page,name,requested):
    """输入同一帧、右栏及标题文本和关卡名，输出选中和锁定信息，未知页返回空。"""
    from modules.dungeon import gear
    # 过场暗帧和需要重新采集的首帧没有文字页。先等有效页，不把空值送进行装标题修正。
    if frame is None or page is None:
        return None
    # 保留实读右栏用于亮度补证，不能把模糊校正后的关名当成第二项精确证据。
    right=selected_title(frame,page.safe())
    if name in gear.NAMES:
        page=gear.clean_page(page)
    if (not right or not stage_title(frame,page,name)
            or not (button:=locating.page_label(page,("进入历练",),(1490,956,1810,1025),frame=frame))
            or page.has("取消","确认","领取","行程","重新挑战")):
        return None
    layout=_row_layout(frame,page,name,right)
    if layout is None:
        return None
    dx,positions,labels=layout
    selected=_selected_row(frame,positions,name,right,dx,labels)
    if selected is None:
        return None
    # 右栏已读到关卡及当前阶数，左边按实测行和相邻分界读锁及亮字，不让未选行漏字阻断整页。
    # 点击另一行后还必须在右栏再次读到目标关卡和所选阶数，不能凭行号直接进入。
    locked_rows=_locks(frame,positions,name)
    if locked_rows is None:
        return None
    available=[]
    locked=[]
    labels=list(labels)
    default=centers(name)
    for idx,y in enumerate(positions,1):
        if not 0<=y<1080:
            continue
        if idx in locked_rows:
            continue
        item=labels[idx-1]
        # 漏字行先按本阶原区域重定位。推算中心的亮度不能抢先否决独立移动的实测阶名。
        # 指定档只为目标补字。已选行缺字且行距仍需旁证时，照旧补足相邻实测文字。
        if item is None and idx!=selected and (not requested or idx==requested
                or labels[selected-1] is None and sum(t is not None for t in labels)<2):
            center=default[idx-1]
            item=locating.page_label(None,(title(idx),),(102,center-24,249,center+24),frame=frame)
            if item is not None and not _in_row(positions,idx-1,item.y):
                # 补字落在相邻行不证明本行开放。保留未知，最高档及指定此行仍不会通过。
                continue
            labels[idx-1]=item
    # 补字可能发生在已选行的下方。补完再统一判锁和行距旁证，避免结果依赖从上往下的遍历顺序。
    supported=sum(item is not None for item in labels)>=2
    for idx,y in enumerate(positions,1):
        if not 0<=y<1080:
            continue
        item=labels[idx-1]
        if idx in locked_rows:
            if item or supported:
                locked.append(idx)
            continue
        if item is not None and idx!=selected:
            l,t,r,b=item.bounds
            word=frame[t:b,l:r].min(2)
            # 原 147×30 读数带包含大量空白。以实测字框内的亮笔画密度核开锁，避免短阶名和旁行亮字相互影响。
            if not (np.count_nonzero(word>119)>=min(62,max(16,word.size*.045))
                    or np.count_nonzero(word>90)>=min(250,max(48,word.size*.16)) and np.median(word)<55):
                continue
        if item is not None:
            available.append(idx)
        elif idx==selected and supported:
            # 右栏精确阶数、左栏唯一高亮及同列行距已证明当前档，不为残缺文字生成点。
            available.append(idx)
    points=tuple((item.x,item.y) if item else None for item in labels)
    return State(selected,tuple(available),tuple(locked),points,tuple(labels),button,right) if selected in available else None


class TrialRefocus(RuntimeError):
    """仅表示免费试跑的原选阶证据因前台代次递增而过期，不表示账号、入口或费用已核实。"""

    def __init__(self,message,frame=None):
        super().__init__(message)
        self.frame=frame


def check_trial_frame(ctx,frame,epoch):
    """代次变化先作废原证据。是否能继续只由外层用原窗口和原行复核，不能在事务中恢复前台。"""
    if ctx.focus_epoch>epoch:
        # 可能正处在精力事务中。先保留触发判定的帧，退出事务后再由原步骤上报。
        raise TrialRefocus("试跑选阶期间窗口发生变化，原画面已作废",frame)
    if frame is not ctx._frame or ctx.frame_epoch!=epoch or ctx.focus_epoch!=epoch or ctx.focus_pending.is_set():
        incidents.signal(ctx,"wrong_view",frame=frame)
        raise RuntimeError("试跑选阶画面已变化，未继续记录或入场")


def stable(ctx,name,requested,page,frame,*,trial_epoch=None):
    """普通指定档已由左右栏和高亮互证时直接交接。换档、最高阶、切回和周本再核相邻帧。"""
    from modules.dungeon import material_cards
    on_page=False
    expanded=alternate=False
    def probe(image):
        nonlocal on_page,expanded,alternate
        if trial_epoch is not None:
            check_trial_frame(ctx,image,trial_epoch)
        # 只在缺项后的下一张新图换一次取景。不在同一帧用整页第二次识别抹掉实读矛盾。
        if alternate and image is not frame:
            expanded=True
            alternate=False
            current=vision.recognized(image).safe()
        else:
            current=page if image is frame and page is not None else entry_page(image,name)
        if current and current.blocking_notice():
            raise vision.TimedOverlay("选阶页仍有遮挡，等待原关")
        state=inspect(image,current,name,requested=requested)
        if not on_page and current and current.has("进入历练"):
            on_page=True
            if not state:
                reading.evidence(ctx,image,"关卡列表",(54,20,352,612),title_found=current.has(name),
                                 missing="已见进入历练，关名、同档高亮、锁态或右栏阶数待核",level=requested)
        if state and (requested and (requested in state.available or requested in state.locked)
                      or not requested and len(state.available)+len(state.locked)==len(LEVELS)
                      and state.available==tuple(range(1,len(state.available)+1))):
            return state,current,image
        alternate=on_page and not expanded and name not in material_cards.CASES
        return None

    def same(first,last):
        a,b=first[0],last[0]
        return a==b if not requested else (
            a.selected==b.selected and (requested in a.available)==(requested in b.available))

    def ready(found):
        # 此处只读已选行。费用仍要双帧，实际按下前由看护重新核同关同档。
        return (trial_epoch is None and name not in material_cards.CASES
                and requested and found[0].selected==requested and requested in found[0].available)
    try:
        found=reading.confirmed(ctx,probe,initial=frame,same=same,pause=.035,ready=ready)
    except retrying.FrameChanged:
        if trial_epoch is not None:
            check_trial_frame(ctx,ctx._frame,trial_epoch)
        raise
    if found is not None:
        ctx._tier_read=(found[2],found[1])
        return found
    if on_page:
        incidents.signal(ctx,"read",frame=ctx._frame,level=requested)
        raise RuntimeError("已见选阶入口，未连续核实原关、指定阶或开放状态，未重新导航")
    if not requested:
        incidents.signal(ctx,"wrong_view")
        raise menu_recovery.Unreadable("未能连续读清最高已解锁难度，未选阶或进本")
    incidents.signal(ctx,"wrong_view")
    raise menu_recovery.Unreadable("未读清"+name+"的"+title(requested)+"与选中行，未进入历练")


def _balance(ctx,name,tier,*,initial=None,trial_epoch=None):
    """在同名同阶的已登记现场读右上角。补读不得沿用上一张的标题或精力。"""
    from modules.management.energy import energy
    session=ctx.energy_session
    owner=session.key
    def probe(image):
        if trial_epoch is not None:
            check_trial_frame(ctx,image,trial_epoch)
        if ctx.energy_session is not session or session.key!=owner or ctx.paid or vars(ctx).get("_payment"):
            incidents.signal(ctx,"wrong_view",frame=image)
            raise RuntimeError("选阶复核时账号或付款状态已变化，未使用该读数")
        seen=vars(ctx).get("_tier_read")
        current=seen[1] if seen and seen[0] is image else entry_page(image,name)
        state=inspect(image,current,name,requested=tier)
        if not state:
            return None
        if state.selected!=tier:
            incidents.signal(ctx,"wrong_view",frame=image)
            raise RuntimeError("复核精力时选中难度已变化，未进入历练")
        ctx._tier_read=(image,current)
        value=energy.entry_balance(vision.words_at(image,*energy.ENTRY_BALANCE),frame=image)
        return (value,current,image) if value is not None else None
    return reading.confirmed(ctx,probe,initial=initial)


def trial_balance(ctx,name,tier,frame,epoch):
    """核号后从原窗口新帧取数，切窗交回试跑流程重新核号。"""
    check_trial_frame(ctx,frame,epoch)
    try:
        found=_balance(ctx,name,tier,trial_epoch=epoch)
    except retrying.FrameChanged:
        check_trial_frame(ctx,ctx._frame,epoch)
        raise
    return found[0] if found is not None else None


def _sync_trial(ctx,session,row,tier,frame,epoch,game):
    """免费试跑移动后重认原号、原行、实选阶和余额。game 与 epoch 一起来自本轮第一次读数之前。"""
    origin_epoch,owner,phase,sent=epoch,session.key,ctx.phase,ctx.delivered
    # 只在原阶段重新取证。纯平移不需要自动切回授权，真实失焦仍由控制器按原开关处理。
    for attempt in range(retrying.MAX_RETRIES+1):
        ctx.check()
        if attempt:
            if not retrying.wait_retry(ctx,attempt,deadline=ctx.end,report=False):
                raise TrialRefocus("试跑切回后的重读额度已用尽，未进本")
            moved=reading.relocated(ctx,game,origin_epoch)
            if (not moved and (not ctx.auto_focus or ctx.game is not game) or ctx.focus_pending.is_set() or ctx.phase!=phase
                    or ctx.delivered!=sent or ctx.energy_session is not session or session.key!=owner or ctx._trial_row is not row
                    or ctx.paid or ctx.claim_attempted or ctx.run_record.pending or ctx._committing
                    or any(vars(ctx).get(k) is not None for k in
                           ("last_dungeon","_tier_choice","_dungeon_entry","_payment","cost_token","_reward_quote",
                            "_again","_replay_stage")) or vars(ctx).get("_reward_opened")):
                incidents.signal(ctx,"wrong_view")
                raise RuntimeError("试跑条件已有变化，未重新选阶或入场")
            # 选择动作已经完成。只从新帧确认同名同阶，最高档照常要求六行齐全，旧余额不复用。
            ctx.log(row.stage+" · 已切回原游戏，重新核对选阶和账号")
            game,origin_epoch=ctx.game,ctx.focus_epoch
            epoch=origin_epoch
        try:
            if attempt:
                state,_,frame=stable(ctx,row.stage,row.tier,None,None,trial_epoch=epoch)
                if state.selected!=tier or state.choose(row.tier)!=tier:
                    incidents.signal(ctx,"wrong_view",frame=frame)
                    raise RuntimeError("切回后选中档位已有变化，未重新点击或入场")
            # 不传旧余额。试跑专用分支只取读号后同一前台的右上小框，读号失败或冲突直接停止。
            session.read(ctx,None,trial_entry=(row.stage,tier,frame,epoch))
            # Session._trial_owner 经 trial_balance 已读本代新图。已选具体阶不会因读号重新解锁，
            # 同帧缺少无关行不重查最高阶。未取得原关本档证据时才重新定位。
            seen=vars(ctx).get("_tier_read")
            if seen and seen[0] is ctx._frame and (state:=observed(seen[0],seen[1],row.stage,requested=tier)):
                frame,page=seen
            else:
                state,page,frame=stable(ctx,row.stage,tier,None,None,trial_epoch=epoch)
            if state.selected!=tier or tier not in state.available:
                incidents.signal(ctx,"wrong_view",frame=frame)
                raise RuntimeError("核实账号后选阶画面已有变化，未进入历练")
            ctx.check()
            check_trial_frame(ctx,frame,epoch)
            ctx.log(row.stage+" · 账号与选阶已重新核实")
            return page,frame,tier
        except TrialRefocus as error:
            incidents.signal(ctx,"motion",frame=error.frame,error=error,sent_count=0)
            # 看护只允许经原进程复核的平移或已授权的真实切回。换号、F9 和切窗失败原样上抛。
            ctx._tier_read=None
            frame=None
            ctx.check()
            if attempt==retrying.MAX_RETRIES:
                raise


def _sync_balance(ctx,name,page,frame,tier):
    """只在已确认的普通副本选阶同步可见精力，原样返回页面和档位，不能提供任何消费授权。"""
    from modules.dungeon.repeat import supplies
    with supplies.quote_budget(ctx):
        return _sync_selected(ctx,name,page,frame,tier)


def _sync_selected(ctx,name,page,frame,tier):
    """选阶初读与核号时的平移复读共用同一额度。试跑仍走独立核验。"""
    from modules.management.resources import energy_clock
    from modules.dungeon import material_cards
    # 有预算的队列和周本拥有独立的双帧验证与账本。不能让选阶页的展示覆盖正在核账的余额。
    if (not vars(ctx).get("paid") and vars(ctx).get("energy_session") and name not in material_cards.CASES
            and not vars(ctx).get("_payment") and vars(ctx).get("_frame") is frame):
        # 以原选阶帧的前台序号为准。核对期间切回游戏时，旧余额不得写入刚恢复的账号。
        game,epoch=ctx.game,ctx.frame_epoch
        session=ctx.energy_session
        row=vars(ctx).get("_trial_row")
        # 试跑由 Session 在核对原号后读取本页余额。核号前的读数不能用于该事务，无需再读。
        if (ctx.task_id=="sequence"
                and row is not None and row.stage==name and row.tier in (0,tier)
                and ctx.phase in ("material_enter","gear_enter","hero_enter","book_enter")
                and isinstance(session,energy_clock.Session) and session.profile in energy_clock.TRACKED
                and session.key and not session.payment and session.expected is None and session.plan is None
                and not any(vars(ctx).get(k) for k in ("cost_token","_reward_opened","_replay_stage"))):
            return _sync_trial(ctx,session,row,tier,frame,epoch,game)
        found=_balance(ctx,name,tier,initial=frame)
        if found:
            value,page,frame=found
            source=(frame,ctx.game,ctx.frame_epoch)
            ctx.check()
        if found and (frame is ctx._frame or reading.relocated(ctx,source[1],source[2])):
            def reread():
                current=_balance(ctx,name,tier)
                if current:
                    amount,actual,image=current
                    return amount,(image,ctx.game,ctx.frame_epoch),actual
            _,source,page=reading.record_balance(ctx,(value,source,page),reread)
            frame=source[0]
            ctx._tier_read=(frame,page)
        else:
            ctx.log("选阶页精力数字暂未对齐，保留原记录")
        ctx.check()
    return page,frame,tier


def select(ctx,name,requested,page,frame):
    """只选原目标档。动画后仍是原名、原阶、同一可用列表才申请一次补点，入场另行授权。"""
    validate(requested)
    before,page,frame=stable(ctx,name,requested,page,frame)
    try:
        tier=before.choose(requested)
    except RuntimeError as error:
        incidents.signal(ctx,"blocked",frame=frame,error=error)
        raise
    ctx.log(name+"  ·  "+before.describe())
    if tier==before.selected:
        return _sync_balance(ctx,name,page,frame,tier)

    def choose_once(state):
        """原控制器每次重新核实这一行，选阶许可绝不带到入场。"""
        ctx._tier_choice=(name,tier,requested,state)
        try:
            point=state.point(tier)
            if point is None:
                raise RuntimeError("目标阶数没有实际落点，未点击")
            ctx.click(*point)
        finally:
            ctx._tier_choice=None

    checked=None
    def unchanged(image):
        nonlocal checked
        page_now=entry_page(image,name)
        checked=(image,page_now)
        if not page_now or page_now.safe().blocking_notice():
            return False
        state=inspect(image,page_now,name,requested=requested)
        if not state or state.selected!=before.selected or not state.point(tier):
            return None
        if (not requested and state!=before or set(before.available).intersection(state.locked)
                or set(before.locked).intersection(state.available)):
            return None
        return state,page_now

    from modules.control.evidence import NavChanged
    sent=ctx.delivered
    state=before
    for attempt in range(retrying.MAX_RETRIES+1):
        if attempt:
            if not retrying.wait_retry(ctx,attempt,report=False):
                break
            fresh=retrying.observe(ctx)
            current=unchanged(fresh) if fresh is not None else None
            if not current:
                incidents.signal(ctx,"read",frame=fresh,level=tier)
                continue
            state,page_now=current
            ctx._tier_read=(fresh,page_now)
        prior=vars(ctx).get("_last_click")
        try:
            with click_result.sending(ctx):
                choose_once(state)
            break
        except NavChanged:
            if not click_result.unissued_click(ctx,sent,state.point(tier),prior=prior):
                raise
    if ctx.delivered!=sent+1:
        raise RuntimeError("原阶数的点击未核实，未进本")
    settle_until=time.monotonic()+1.
    def result(image):
        current=checked[1] if checked and checked[0] is image else entry_page(image,name)
        if not current or current.safe().blocking_notice():
            return None
        state=inspect(image,current,name,requested=requested)
        if state and (tier in state.locked or state.selected not in (tier,before.selected)):
            clicks.failed(ctx,"wrong_view",frame=image)
            raise RuntimeError("选阶后目标已锁定或当前档位变为其他阶，未进本")
        if not state or state.selected!=tier or tier not in state.available:
            return None
        if not requested:
            if len(state.available)+len(state.locked)!=len(LEVELS):
                return None
            if state.available!=before.available or state.locked!=before.locked:
                clicks.failed(ctx,"unstable",frame=image)
                raise RuntimeError(name+"选阶期间开放状态变化，未重复点击或进入历练")
        return current,image

    # 只在原页持续可辨的动画期观察补点资格。第一次读不清即永久转入只读。
    failed=False
    while True:
        ctx.wait(.035)
        latest=retrying.observe(ctx)
        try:
            if latest is None or not vision.clear_frame(latest):
                clicks.failed(ctx,"read",frame=latest)
                failed=True
                break
            if not unchanged(latest):
                break
        except vision.TimedOverlay as error:
            clicks.failed(ctx,"read",frame=latest,error=error)
            failed=True
            break
        if time.monotonic()<settle_until:
            continue
        retry=click_result.retry_target(ctx,"select",unchanged,failed_frame=latest)
        if retry:
            fresh,(state,page_now)=retry
            ctx._tier_read=(fresh,page_now)
            with click_result.sending(ctx):
                choose_once(state)
        else:
            failed=True
        latest=None
        break
    found=reading.confirmed(ctx,result,initial=latest,failed=failed)
    if found:
        current,latest=found
        clicks.confirm(ctx,frame=latest)
        ctx._tier_read=(latest,current)
        ctx.log("选阶复查通过  "+name+" · "+title(tier))
        return _sync_balance(ctx,name,current,latest,tier)
    clicks.failed(ctx,"wrong_view")
    raise RuntimeError("选阶后没有读到"+title(tier)+"高亮与对应标题，已停止选阶，未进本")
