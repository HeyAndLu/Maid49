"""同墙选门。无标时按约六十度搜索，见标小幅对准，持续跟踪前进。靠近后直接走入，绝不发送跳转键。"""
from modules.hotel import hotel_layout as layout
from modules.control.vision import position,vision as shared
from modules.hotel import hotel_pointer
from modules.hotel.hotel_support import combat_hp
from dataclasses import dataclass,field,replace
import time
import numpy as np
import cv2
from modules.hotel import hotel_vision as vision
from modules.combat import combat_tool
from modules.hotel.hotel_actions import Action,confirm,stable
from modules.hotel.hotel_motion import short_move,marker_y,same_marker
from modules.hotel.hotel_room import exit_status,room_no
from modules.hotel.hotel_session import insist
from modules.hotel.hotel_lobby import page_label,readable,PAGE_MIN

@dataclass(frozen=True)
class Door:
    """只保存屏幕上可复核的门牌类型、中心和上方图标的高度，不存游戏世界坐标。"""
    name:str
    x:int
    y:int
    size:int
    # 只随当次同房观察传递二值门标和文字，位置比较、打印、账本均不携带图样。
    stamp:object=field(default=None,compare=False,repr=False)

# 近门会贴近上沿，保留原搜索范围。中心观察只截取已有候选，避免同一张图重复连通域扫描。
WALL=position.expand((110,2,1820,765))
_KERNEL=np.ones((3,3),np.uint8)

@vision.frame_value
def wall_marks(frame):
    """同一张只读原图最多提取一组整墙候选。返回坐标元组，不保留图像。"""
    return tuple(candidates(frame,WALL))

def sword_tips(tile,left,top):
    """红剑白边与门拱连成一片时，按红色剑身重新找图标。该位置仍要读到门名才能用于选门。"""
    b,g,r=cv2.split(tile)
    red=cv2.bitwise_and(cv2.compare(cv2.subtract(r,g),26,cv2.CMP_GT),
                        cv2.compare(cv2.subtract(r,b),16,cv2.CMP_GT))
    red=cv2.bitwise_and(red,cv2.compare(r,87,cv2.CMP_GT))
    tips=[]
    for x,y,w,h,n in cv2.connectedComponentsWithStats(cv2.dilate(red,_KERNEL))[2][1:].tolist():
        if not (13<=h<=63 and .54*h<=w<=1.42*h and .20*w*h<=n<.91*w*h):
            continue
        # 实测 26×30 彩色剑身，含白色外描边约 34 高，文字中心在剑下约 38。
        u,v,size=x+w//2,y+h//2,round(h*1.14)
        k=size//2
        if u<k or v<k or u+k>=tile.shape[1] or v+k>=tile.shape[0]:
            continue
        white=cv2.inRange(tile[v-k:v+k,u-k:u+k],(163,163,163),(255,255,255))
        if np.count_nonzero(white)>=.1*size*size:
            tips.append((left+u,top+v,size))
    return tips

def candidates(frame,region=None):
    """查白色门牌图标与其下方小字，按图标大小缩放文字区域，保留同墙不同门。"""
    # 实机远处战斗图标约 19×20，文字中心在图标下约 22px。近处图标和间距一起放大。
    # 近处门牌图标贴近上沿，实测 y=49。只找 HUD 图标，不按天花板或门框估计。
    # 巡路期间只采上次门牌附近，整面墙仅用于起始搜索和丢标恢复。
    if region is None:
        return wall_marks(frame)
    left,top,right,bottom=layout.clip(frame,region)
    # 图标最长边为 72。外沿只供轮廓完整性检查，中心仍须在原候选范围内。
    x0,y0,x1,y1=layout.clip(frame,(left-38,top-38,right+38,bottom+38))
    if right<=left or bottom<=top:
        return ()
    # 三个通道均大于 162 等价于区间 [163,255]，一次生成二值掩码，无需对整片逐通道求最小值。
    ink=cv2.inRange(frame[y0:y1,x0:x1],(163,163,163),(255,255,255))
    dilated=cv2.dilate(ink,_KERNEL)
    stats=cv2.connectedComponentsWithStats(dilated)[2][1:]
    boxes=[]
    for x,y,w,h,n in stats.tolist():
        if 12<=w<=70 and 13<=h<=72 and .53<w/h<1.74 and n>=.24*w*h:
            cx,cy=x0+x+w//2,y0+y+h//2
            if (not (left<=cx<=right and top<=cy<=bottom)
                    or min(x,y)<=0 or x+w>=x1-x0 or y+h>=y1-y0 or
                    cx<h//2 or cy<h//2 or cx+h//2>1920 or cy+h//2>1080):
                continue
            tile=frame[cy-h//2:cy-h//2+h,cx-w//2:cx-w//2+w]
            b,g,r=cv2.split(tile.astype(np.int16))
            # 普通战斗门底纹偏红，困难门为蓝色。只把图标当候选，仍需独立辨认完整门名。
            contrast=int((((r>g+23)&(r>b+14))|((b>g+15)&(b>r+24))
                          |((g>r+15)&(g>b+10))|((g>b+20)&(r>b+35))).sum())
            if contrast<.05*w*h or (tile.min(2)>160).sum()<.09*w*h:
                continue
            boxes.append((cx,cy,h))
    # 按同一图案合并彩色轮廓与白笔画，避免跟踪器把剑身和外沿当成两扇门。
    for u,v,size in sword_tips(frame[y0:y1,x0:x1],x0,y0):
        if not (left<=u<=right and top<=v<=bottom):
            continue
        if not guide_mark(frame,u,v,size):
            continue
        peers=[mark for mark in boxes if abs(mark[0]-u)<max(mark[2],size)*.44
               and abs(mark[1]-v)<max(mark[2],size)*.44]
        if peers:
            # 两处白字把 32 高的剑纹连到了 59 高。不能让粘连的外框占掉真实图标。
            # 白边接近实体彩底时仍用原轮廓，明显超出且剑下字行完整才改用剑身定位。
            if (len(peers)!=1 or peers[0][2]<=1.35*size or not white_label(frame,u,v,size)):
                continue
            boxes.remove(peers[0])
        boxes.append((u,v,size))
    return boxes

def white_label(frame,x,y,h):
    """用门图案下方近中性的白色文字笔画去掉大面积高亮，保留 1080p 下约 14 像素的细字。"""
    if h<13 or y<h//2:
        return False
    left,top,right,bottom=layout.clip(frame,(x-h,y+round(h*.61),x+h,y+round(h*1.59)))
    section=frame[top:bottom,left:right].astype('int16')
    if not section.size:
        return False
    low=section.min(2)
    ink=(low>166)&((section.max(2)-low)<45)
    return bool(.025<ink.mean()<.42 and (ink.sum(0)>0).sum()>.60*h and ink[:,:x-left].any() and ink[:,x-left:].any())

def guide_mark(frame,x,y,h):
    """候选门图标下面必须存在与图标分开的白色小字行，排除闪光、粒子和纯色墙饰。"""
    if not 13<=h<=72 or y<h//2:
        return False
    # 按图标实际高度取下方独立文字带。邻近屏缘可裁掉空白，完整门名另由实读确认。
    l,t,r,b=layout.clip(frame,(x-int(1.5*h),y+int(h*.58),x+int(1.5*h),y+int(h*1.72)))
    block=frame[t:b,l:r]
    if not block.size:
        return False
    bright=block.min(2)>153
    # 三档红剑高 41，两个战斗字只有 29 列、亮度占比 5.4%。候选适当放宽，仍由下方完整文字和双帧授权。
    return bool(h*.52<np.count_nonzero(bright.sum(0)>=2) and .029<bright.mean()<.51)

@vision.frame_value
def _wall_guides(frame):
    """同帧整墙识字和静止看标共用文字带初筛。转镜中、局部跟踪仍各查自己的区域。"""
    return frozenset(pos for pos in candidates(frame) if guide_mark(frame,*pos))

def _emblem(frame,x,y,h,*,sweeping=False):
    """沿用转镜的实测红蓝底和白纹比例。颜色只排列读字顺序，绝不代表门型。"""
    k=h//2
    b,g,r=frame[y-k:y+k,x-k:x+k].astype('int16').transpose(2,0,1)
    tint='红' if ((r>g+20)&(r>b+13)&(r>87)).sum()>.065*h*h else (
         '蓝' if ((b>g+10)&(b>r+22)&(b>94)).sum()>.062*h*h else '')
    # 天平被柱子遮住时淡蓝底也可收镜，不能借此加快静止读字。
    if sweeping and not tint and ((b>g+8)&(b>r+16)&(b>116)).sum()>.05*h*h:
        tint='蓝'
    return tint if tint and (np.minimum(b,np.minimum(g,r))>179).sum()>=.066*h*h else ''

@vision.frame_value
def _wall_colors(frame):
    """全墙逐枚查验实测彩底与白纹，保留边缘两侧。淡色和其他颜色仍走原候选。"""
    return tuple((*pos,tint) for pos in candidates(frame) if (tint:=_emblem(frame,*pos)))

def compact_guides(frame,marks,*,bright=False,review=None):
    """同帧按图标补读。普通白字读漏时，扩大范围并分离亮白笔画和门拱装饰。"""
    # 一组最多 8 枚图标、16 个局部框，避免每枚图标各调一次识别器。小图只在这一帧内使用。
    result={}
    for start in range(0,len(marks),8):
        group=marks[start:start+8]
        strips=[]
        for x,y,h in group:
            # 高 28 像素的蓝剑，下方约 18 至 40 像素是门名。沿用原白字阈值及三倍放大。
            span,top,bottom=(1.75,.58,1.64) if bright else (1.36,.63,1.43)
            l,t,r,b=layout.clip(frame,(x-round(h*span),y+round(h*top),x+round(h*span),y+round(h*bottom)))
            part=frame[t:b,l:r]
            if not part.size:
                return None
            # 表盘放射纹粘在「战斗」下。亮白字在 188 以上，抬高底线后再放大。
            floor,gain=(188,6) if bright else (144,3)
            ink=np.clip((part.min(2).astype('int16')-floor)*gain,0,255).astype('uint8')
            strips.append(cv2.resize(cv2.cvtColor(ink,cv2.COLOR_GRAY2BGR),None,fx=3,fy=3))
        # words_at 只认一张图上的多个独立矩形。按列排入同一缓冲，框内像素与原两次窄读一致。
        canvas=np.zeros((max(a.shape[0] for a in strips),sum(a.shape[1] for a in strips),3),np.uint8)
        left=0
        boxes=[]
        for img in strips:
            m,n=img.shape[:2]
            canvas[:m,left:left+n]=img
            boxes.extend(((left+1,1,left+n-1,m-1),(left+8,5,left+n-8,m-6)))
            left+=n
        values=sign_words(canvas,boxes)
        if len(values)!=len(boxes):
            return None
        if review is not None:
            review.record(group,values,2)
        for i,mark in enumerate(group):
            result[mark]=compact_name(frame,mark,values[2*i:2*i+2])
    return result

def compact_name(frame,mark,readings):
    """结合原图标及其两框读字返回所有候选名称。蓝剑只辅助核实已出现的困难门字样。"""
    x,y,h=mark
    out=[(t.strip('《》()（）丨|').replace('·',''),q) for t,q in readings]
    k=h//2
    tile=frame[y-k:y+k,x-k:x+k].astype('int16')
    b,g,r=tile.transpose(2,0,1)
    reads=[normalize_name(t) for t,q in out if readable(q)]
    if ((b>r+30)&(b>g+15)&(b>86)).sum()>.065*h*h:
        if all(readable(q) and t.startswith('战') and t.endswith('难') and len(t)>=3 for t,q in out):
            reads.append('战斗困难')
    # 保留全部具体名称，由同一处冲突判定收口，不能优先返回第一种读法。
    return tuple(v for v in reads if v)

# 同一枚标志在不同距离可能只显示原短称。仅合并已见的同义名，未列名称不推断门型。
ALIASES={'首领':'首领战斗','精英':'精英战斗','战斗精英':'精英战斗',
         '事件':'随机事件','商店':'补给商店','补给':'补给商店'}

def normalize_name(text):
    """只去装饰分隔符并统一已核短称。未显示难度的两字战斗仍保留原义。"""
    key=text.strip('《》()（）丨|').replace('·','')
    return ALIASES.get(key,key) if key in FIGHTS+EVENTS+SERVICES else None

def sign_words(frame,boxes,*,same_frame=None):
    """同图标下的较长门名允许唯一近似项，二字短称和多候选仍按原框补读。"""
    # 只裁剪屏外留白。负索引不可从画面另一侧借字，所有输入保持原下标。
    boxes=[layout.clip(frame,b) for b in boxes]
    # 32 是单批局部读字量，不是屏缘候选的截断线。逐批查停止信号，保持框与门牌索引一致。
    # 彩标首读已覆盖两档宽框。仅在本次 _scan 内按相同裁框共享原读数，后续纠错仍逐框进行。
    known=same_frame or {}
    values=[known.get(tuple(box)) for box in boxes]
    pending=[i for i,value in enumerate(values) if value is None]
    for start in range(0,len(pending),32):
        if start:
            owner=vision.controller()
            if owner is not None:
                owner.check()
        batch=pending[start:start+32]
        readings=vision.words_at(frame,*(boxes[i] for i in batch))
        if len(readings)!=len(batch):
            return []
        for i,value in zip(batch,readings):
            values[i]=value
    if len(values)==len(boxes):
        for i,(text,q) in enumerate(values):
            if normalize_name(text):
                if not readable(q):
                    # 同一门名允许显示分隔点或短称，不能强求两个模型的装饰符一致。
                    options=(text,)+tuple(t for t in SIGN_NAMES if normalize_name(t)==normalize_name(text))
                    values[i]=shared.ocr_review.reconsider(frame,boxes[i],(text,q),names=options,minimum=PAGE_MIN)
                continue
            if readable(q) and len(text)>=3:
                # 不用含难度的另一扇门冒充短称，也不让一个已知页面标题借用门标。
                raw=text.strip('《》()（）丨|').replace('·','')
                near=shared.ocr_review.closest_text(raw,(n for n in FIGHTS+EVENTS+SERVICES if len(n)>=3))
                if near and not any(word in raw for word in ('领取','退出','放弃','支付','未解锁')):
                    values[i]=(near,q)
                    continue
            # 门框与礼盒重叠，原框会读出“战为”。只在同一图案下复核，不能硬改字。
            if len(text)>=2:
                options=tuple(word for word in SIGN_NAMES if shared.ocr_review._close(text,word))
                if options:
                    values[i]=shared.ocr_review.reconsider(frame,boxes[i],(text,q),names=options,minimum=PAGE_MIN)
    return values


def agree(names):
    """同一位置以完整长名为准。若两个具体门型冲突则保持未知，不切到旁边一扇。"""
    options=set(filter(None,names))
    if len(options)>1 and options.issubset(FIGHTS):
        options.discard('战斗')
    return next(iter(options)) if len(options)==1 else None

def local_signs(frame,marks,existing,*,review=None):
    """补读有实测白纹图标但小字对比不足的列。按完整字组及图标高度定位，不单凭底色走。"""
    # 首房 x903 y366 图标下宽 2.70h 的框能读全“战斗”，常规门名的窄框和亮列均漏。
    # 唯一名称仍需原房任务、两帧同图标、临按复核和跟踪，找回的候选不能成为独立的移动凭据。
    heads=[(x,y,h) for x,y,h in marks if position.inside(x,y,(0,2,1920,765)) and 13<=h<=72
           and not any(same_cluster(t,x,y,h) for t in existing)]
    if not heads:
        return ()
    # 图案先经颜色和白色轮廓筛选。局部框按批读取，不因旁边还有九个亮饰漏掉屏缘真门。
    boxes=[(x-round(h*1.35),y+round(h*.55),x+round(h*1.35),y+round(h*1.69)) for x,y,h in heads]
    values=sign_words(frame,boxes)
    if len(values)!=len(heads):
        if review is not None:
            review.incomplete=True
        return ()
    # 只补读已有有效短称的图标。按每枚两个宽框分组，返回条数对不上整批不参与选门。
    hits=[(mark,name,q) for mark,(t,q) in zip(heads,values) if q>=.50 and (name:=normalize_name(t))]
    areas=[(x-round(h*w),y+round(h*.52),x+round(h*w),y+round(h*1.72))
           for (x,y,h),_,_ in hits for w in (1.46,1.82)]
    checked=sign_words(frame,areas)
    if len(checked)!=len(areas):
        if review is not None:
            review.incomplete=True
        return ()
    if review is not None:
        review.record(heads,values)
        review.record([mark for mark,_,_ in hits],checked,2)
    result=[]
    for i,((x,y,h),name,q) in enumerate(hits):
        wide=checked[2*i:2*i+2]
        extra=[v for t,score in wide if readable(score) and (v:=normalize_name(t))]
        # 弱读只提示补宽或否决异名。宽框已有完整实读时，不反过来要求首框也达标。
        chosen=agree([name if readable(q) else None,*extra])
        seen=agree([name,*(normalize_name(t) for t,score in wide if score>=.52)])
        name=chosen if chosen==seen else None
        if not name:
            if review is not None:
                review.uncertain.add((x,y,h))
            continue
        result.append(Door(name,x,y+round(h*1.1),h))
    return tuple(result)

def same_cluster(door,x,y,h):
    """同帧只有图标实测方框相交且文字带同列才可能是一枚门标的碎片。"""
    old_y=door.y-round(door.size*1.1)
    half=(door.size+h)/2
    return abs(x-door.x)<half and abs(y-old_y)<half


def compatible_size(a,b):
    """沿用 pick 的同门尺度范围。近标呼吸变化随尺寸缩放，不用固定六像素裁决。"""
    return min(a,b)>0 and min(a,b)>=.65*max(a,b)


@dataclass(frozen=True)
class _WallStats:
    """只保留计数、分流依据和本帧实际读空的列，不保存读字内容。"""
    colors:int
    local:int
    marks:int
    guided:int
    uncertain:int
    reason:str
    blank:frozenset=frozenset()
    complete:bool=False

@dataclass
class _WallReview:
    """一次识字中实际读完的列和仍有疑问的列。只保留图标位置、尺寸，不保存原文或截图。"""
    examined:set=field(default_factory=set)
    uncertain:set=field(default_factory=set)
    text:set=field(default_factory=set)
    incomplete:bool=False
    finished:bool=False
    colors:int=0
    local:int=0
    overlaps:int=0

    def record(self,marks,values,width=1):
        """每列连续 width 个读数。任一框有出口残字即保留，不按置信度丢掉模糊的线索。"""
        for i,(text,_) in enumerate(values):
            pos=marks[i//width][:3]
            self.examined.add(pos)
            if text.strip():
                self.text.add(pos)
            if any(c in EXIT_CHARS for c in text):
                self.uncertain.add(pos)

    def repeatable(self,unchanged=frozenset()):
        """发生冲突或有一批未读完，下一帧就对整墙重新取证。"""
        if not self.finished or self.incomplete:
            return frozenset()
        return frozenset(self.examined-self.uncertain)|unchanged

    def stats(self,frame,reason):
        """残字按有疑问的列数记录。连低分非门名也不能作为连续空列。"""
        if self.incomplete or not self.finished:
            reason+='·缺读或冲突'
        if self.overlaps:
            reason+=f'·邻标{self.overlaps}'
        pending=self.colors-self.local-self.overlaps
        if pending:
            reason+=f'·长名未定{pending}'
        guided=_wall_guides(frame)
        blank=self.repeatable()-self.text-guided
        return _WallStats(self.colors,self.local,len(candidates(frame)),len(guided),
                          len(self.uncertain),reason,blank,self.finished and not self.incomplete)

def _color_names(frame,marks,review,same_frame):
    """彩标下两档宽框同批读。短称、遮挡、残字、分歧保留原来的辨认机会。"""
    colors=_wall_colors(frame)
    if not colors:
        return {}
    guided=_wall_guides(frame)
    wanted=set(marks)
    primary=[]
    wall=candidates(frame)
    for n,(x,y,h,_) in enumerate(colors):
        if n and n%32==0:
            owner=vision.controller()
            if owner is not None:
                owner.check()
        pos=x,y,h
        if pos not in wanted or pos not in guided or not white_label(frame,*pos):
            continue
        review.colors+=1
        # 补图也对照本帧所有候选。别列的图形或字带可能覆盖本列时走原整簇消歧。
        if any((u,v,k)!=pos and abs(u-x)<=round(2.23*h)+round(2.23*k)
               and y-h//2<=v+round(1.72*k) and v-k//2<=y+round(1.72*h)
               for u,v,k in wall):
            review.overlaps+=1
            continue
        primary.append(pos)
    hits={}
    for start in range(0,len(primary),16):
        if start:
            owner=vision.controller()
            if owner is not None:
                owner.check()
        group=primary[start:start+16]
        # 沿用宽框的两档裁边和原单批 32 框。只收无冲突的完整长名，避免两字战斗盖住难度。
        boxes=[layout.clip(frame,(x-round(h*s),y+round(h*.61),x+round(h*s),y+round(h*1.70)))
               for x,y,h in group for s in (1.51,2.23)]
        values=vision.words_at(frame,*boxes)
        if len(values)!=len(boxes):
            review.incomplete=True
            return {}
        review.record(group,values,2)
        for box,value in zip(boxes,values):
            same_frame[tuple(box)]=value
        for i,pos in enumerate(group):
            (a,q),(b,r)=values[2*i:2*i+2]
            # 只要有一框给出可读的完整长名且另一框无异名，就沿用原首读的判据。
            # 若另一框有残字、混入邻列或给出不同门型，交给原来的模糊识别和冲突处理。
            names=[normalize_name(t) for t,s in ((a,q),(b,r)) if readable(s)]
            name=agree(names)
            if (name and len(name)>2 and
                    any(t.replace('·','')==name and readable(s) for t,s in ((a,q),(b,r))) and
                    all(not t or normalize_name(t)==name for t in (a,b))):
                hits[pos]=name
    review.local=len(hits)
    return hits

@vision.frame_value
def _wall_read(frame):
    """同帧共享整墙结果及已读列。未读完、门名矛盾或仍有出口残字的列不能省略补读。"""
    review=_WallReview()
    doors=_scan(frame,None,review=review)
    return doors,review.repeatable(),review.stats(frame,'全列')

def wall_signs(frame):
    """同帧共享整面标志的不可变名称与位置，局部临按仍使用新图和独立的小范围。"""
    return _wall_read(frame)[0]

def scan(frame,region=None):
    """整面门牌仅在本帧读取一次。跟踪时只查给定区域，不把整墙结果当成局部校验。"""
    return wall_signs(frame) if region is None else _scan(frame,region)

def _scan(frame,region,*,marks=None,review=None):
    """先查图标下的战斗字样，再以这一行的实际高度扫同墙候选，不因先看见一个而忽略其他门。"""
    # 难度与任务文字分别跟随本帧实际边界。门牌与标题重叠时仍可凭完整图标和门名识别。
    if marks is None:
        marks=candidates(frame,region) if region else candidates(frame)
    # 整墙和原地补图才启用分流。按前、持键跟踪及小区域复核保留原读法。
    same_frame={}
    fast=_color_names(frame,marks,review,same_frame) if region is None and review is not None else {}
    guided=(_wall_guides(frame) if region is None and not frame.flags.writeable else
            {pos for pos in marks if guide_mark(frame,*pos)})
    items=[pos for pos in marks if pos in guided and pos not in fast]
    # 候选必须来自实际图标和门下文字带。分批核读，不能依离准星远近预先丢弃同墙岔路。
    boxes=[(x-int(h*.96),y+round(h*.59),x+int(h*1.01),y+round(h*1.66)) for x,y,h in items]
    labels=sign_words(frame,boxes)
    if len(labels)!=len(items):
        return ()
    found=[Door(name,x,y+round(h*1.1),h) for (x,y,h),name in fast.items()]
    conflicts=[]
    # 第一轮完整长名直接保留，避免再用截短的「战斗」覆盖困难门。其余门牌合并为一批宽框。
    pending=[]
    wide=[]
    # 实测贴着进度的四字门名宽约 2.5 个图标高度。先包全字，再保留长标签的宽框。
    scales=(1.26,1.51,1.78,2.23)
    for (x,y,h),(raw,q) in zip(items,labels):
        name=normalize_name(raw) if readable(q) else None
        if name and len(name)>2 and raw.replace('·','')==name:
            found.append(Door(name,x,y+round(h*1.1),h))
            continue
        pending.append((x,y,h,name,normalize_name(raw) if q>=.54 else None))
        for scale in scales:
            radius=round(h*scale)
            wide.append((max(0,x-radius),y+round(h*.61),min(1920,x+radius),y+round(h*1.70)))
    readings=sign_words(frame,wide,same_frame=same_frame)
    if len(readings)!=len(wide):
        return ()
    # 先排除已有矛盾的门，余下的短称和缺字按原位置合批。所有来源的完整门名仍参与冲突判断。
    checked=[]
    for i,(x,y,h,name,weak) in enumerate(pending):
        group=readings[len(scales)*i:len(scales)*(i+1)]
        names=[name]+[normalize_name(t) for t,q in group if readable(q)]
        label=agree(names)
        if not label and not any(names) and not weak:
            # 实测短门名「战为」。同帧图标已经过 guide_mark，宽框无明确原文时，
            # 仅在所有短称中有唯一近似项才带入下一帧复认，不把半个字当名称。
            near=set()
            for text,score in group:
                raw=text.strip('《》()（）丨|').replace('·','')
                if (not readable(score) or len(raw)!=2 or raw in shared.PAGE_WORDS or
                        any(w in raw for w in ('未','不','无','付','领','退','购','锁','费','售'))):
                    continue
                item=shared.ocr_review.closest_text(raw,(v for v in SIGN_NAMES if len(v)==2),expected='门标')
                if item:
                    near.add(normalize_name(item))
            if len(near)==1:
                label=near.pop()
        # 原宽框若还提示另一种具体门型，不得降格成短称“战斗”直接放行。
        possible=[weak]+[normalize_name(t) for t,q in group if q>=.58]
        if any(possible) and (not agree(possible) or label and agree(possible)!=label):
            conflicts.append((x,y,h))
            continue
        checked.append(((x,y,h),label))
    small=compact_guides(frame,[pos for pos,label in checked if not label or label=='战斗'],review=review)
    if small is None:
        return ()
    # 缺字或截为「战斗」时看完整行。已看清的具体长名不再复读。
    missed=[]
    for pos,label in checked:
        if label not in (None,'战斗') or any(name!='战斗' for name in small.get(pos,())):
            continue
        if not label and not small.get(pos):
            missed.append(pos)
            continue
        x,y,h=pos
        k=h//2
        b,g,r=frame[y-k:y+k,x-k:x+k].astype('int16').transpose(2,0,1)
        if ((b>r+30)&(b>g+15)&(b>86)).sum()>.065*h*h:
            missed.append(pos)
    if missed:
        bright=compact_guides(frame,missed,bright=True,review=review)
        if bright is None and review is not None:
            review.incomplete=True
        if bright:
            for pos,names in bright.items():
                small[pos]=small.get(pos,())+names
    names_by_mark=[]
    missing=[]
    for pos,label in checked:
        if small.get(pos):
            label=agree([label,*small[pos]])
            if not label:
                conflicts.append(pos)
                continue
        if not label:
            missing.append(pos)
        names_by_mark.append((pos,label))
    # 最后才对仍缺字的目标读两字窄框。按原有顺序并回，避免相邻标志交换读数或长名降级。
    narrow=[(x-round(h*r),y+round(h*.63),x+round(h*r)+2,y+round(h*1.59))
            for x,y,h in missing for r in (.82,.74)]
    alt=sign_words(frame,narrow)
    if len(alt)!=len(narrow):
        return ()
    short={pos for i,pos in enumerate(missing)
           if any(t=='战斗' and readable(v) for t,v in alt[2*i:2*i+2])}
    for pos,label in names_by_mark:
        x,y,h=pos
        if label or pos in short:
            found.append(Door(label or '战斗',x,y+round(h*1.1),h))
    def distinct(d):
        """有矛盾的同一簇门牌本帧整簇搁置，不株连相邻小门。"""
        return not any(same_cluster(d,u,v,h) for u,v,h in conflicts)
    if conflicts:
        found=[d for d in found if distinct(d)]
        marks=[(x,y,h) for x,y,h in marks if distinct(Door('',x,y+round(h*1.1),h))]
    # 新增的局部命中不影响其他列是否有资格补读，避免一扇清楚的门盖掉另一扇半遮的门。
    conventional=found[len(fast):]
    if not conventional or region is None and len(conventional)==1 and conventional[0].name in EVENTS:
        remaining=[pos for pos in marks if pos not in fast]
    else:
        # 已识出一扇门不能取消另一扇的补读。只再查有图标、下方独立白字且未归属的候选。
        remaining=[pos for pos in marks if pos not in fast and pos in guided and white_label(frame,*pos)]
    found.extend(local_signs(frame,remaining,found,review=review))
    if review is not None:
        review.record(items,labels)
        review.record(pending,readings,len(scales))
        review.record(missing,alt,2)
        review.finished=not conflicts
    if not found:
        return ()
    # 没有可跟踪图标的文字不能授权移动，也不计入相邻帧门牌数量，降低光效引起的停顿。
    # 合并同一门牌上下两片分离的白色剑纹，同墙两扇门的标牌不会在一块近标的宽度内。
    merged=[]
    for door in sorted(found,key=lambda d:d.x):
        if not distinct(door):
            continue
        if merged and same_cluster(merged[-1],door.x,door.y-round(door.size*1.1),door.size):
            other=merged.pop()
            label=agree([door.name,other.name])
            if not label:
                # 记住整簇位置。第三片剑纹也不能恢复一个矛盾的目标。
                conflicts.append((door.x,door.y-round(door.size*1.1),door.size))
                continue
            # 保留有实际轮廓的候选中心，不把两枚碎片的平均点当成实测图标。
            door=replace(max((door,other),key=lambda d:d.size),name=label)
        merged.append(door)
    if review is not None and conflicts:
        review.finished=False
    return separate_titles(frame,merged)

def separate_titles(frame,doors):
    """多个图标候选读到同一段门名时按实测标题归属去重，保留真正分开的同名门。"""
    # 「选择一扇门进入下一房间」压在蓝色图标上。两个任务字都读到了
    # 下方门名末尾的「事件」，被短名称展开成了两扇不存在的门。无竞争时不做额外识字。
    competitors=[d for d in doors if any(d is not q and d.name==q.name
                 and abs(d.x-q.x)<max(d.size,q.size)*2.5 and abs(d.y-q.y)<max(d.size,q.size)
                 for q in doors)]
    if not competitors:
        return tuple(doors)
    boxes=[layout.clip(frame,(d.x-3*d.size,d.y-d.size*2,d.x+3*d.size,d.y+d.size))
           for d in competitors]
    labels=layout.expanded(frame,boxes).labels
    remove=set()
    for d in competitors:
        # 近似候选只参与查找。只有单个完整门名和正上方的原图标相互支持才消除重影。
        def belongs(t):
            return (t.bounds and readable(t.confidence) and t.text.replace('·','')==d.name
                    and abs(t.y-d.y)<=d.size and abs(t.x-d.x)<=max(d.size,t.bounds[2]-t.bounds[0]))
        titles=[t for t in labels if belongs(t)]
        if len(titles)!=1:
            continue
        t=titles[0]
        h=t.bounds[3]-t.bounds[1]
        centered=[q for q in competitors if q.name==d.name and abs(q.x-t.x)<=max(h,q.size)*.5
                  and abs(q.y-t.y)<=q.size and marker_y(q)<t.bounds[1]]
        if len(centered)==1 and d!=centered[0] and abs(d.x-t.x)>h:
            owner=centered[0]
            if d.size<owner.size and abs(d.x-owner.x)<2*owner.size:
                remove.add(d)
    return tuple(d for d in doors if d not in remove) or tuple(doors)

def recover_pointer(ctx):
    """当原房指引完整而指针停在游戏外时，仅把指针移回原客户区中心，不按鼠标。恢复后重读房间。"""
    from modules.control import desktop
    from modules.management.tools import story_skip
    j=ctx.journal
    # 在接近战斗门后指针落到分身浮条，原锁区、进度和四个键帽仍在。
    # 前进已松开时可以先移回原窗中央，原来的步行仍待回读，不重按方向键或补点。
    # 免费选卡与重塑退场后也可能停在浮条上。只恢复指针，原确认单仍由当前页实际任务核清。
    from modules.hotel.hotel_pages import GAIN_STEPS
    travel=bool(j.pending and j.pending_send and j.pending.startswith(('walk_','back_','side_')+GAIN_STEPS)
                and not j.pending.startswith('reshape_shop_'))
    if (not j.active or j.broken or j.interposed or j.deferred() or (j.pending and not travel)
            or not story_skip.clickable() or ctx.hotel_action or ctx._committing
            or not ctx.hotel_window_ok() or ctx._watch.held.active):
        return False
    point=desktop.win32api.GetCursorPos()
    if (desktop.gui.WindowFromPoint(point)==ctx.game.hwnd
            or desktop.gui.WindowFromPoint(ctx.game.point(960,540))!=ctx.game.hwnd):
        return False
    epoch=ctx.focus_epoch
    room=None
    def place(f):
        """只认同一前台游戏内进度、生命值、完整选门指引。指针或物理键在动均不干预。"""
        nonlocal room
        actual=room_no(f)
        if (ctx.focus_epoch!=epoch or not actual or room is not None and room!=actual
                or desktop.win32api.GetCursorPos()!=point or not combat_tool.clear(f)
                or not combat_hp(f) or any(desktop.USER.GetAsyncKeyState(k)&0x8000 for k in (1,2,4,5,6,18))):
            return None
        if travel and (not hotel_pointer.child_clip(ctx,recover=True) or not hotel_pointer.controls(f)):
            return None
        from modules.hotel.hotel_room import field_goal,door_text
        title=field_goal(f)
        if title=='选择一扇门进入下一房间' or title is None and door_text(f):
            room=actual
            return 960,540
    if not place(ctx.diagnostic_frame()):
        return False
    ctx.wait(.20)
    if not place(ctx.diagnostic_frame()):
        return False
    action=Action('refocus',place,(960,540),-1)
    old=ctx.phase
    ctx.hotel_action=action
    ctx.phase=action.phase
    try:
        ctx._fresh_frame()
        ctx.move(960,540)
    finally:
        ctx.hotel_action=None
        ctx.phase=old
        ctx._watch.discard()
    ctx.wait(.32)
    locked=hotel_pointer.locked(ctx,ctx.diagnostic_frame())
    ctx.log('指针移回原窗 · 未点击 · 现场锁区核实 '+str(locked))
    return locked

def sign_stamp(frame,d,*,tracking=False):
    """首次从完整门名取白图标与下方字形。已命名门复认可采残字，仅保留归一化笔画。"""
    from modules.hotel.hotel_motion import icon
    h,x=d.size,d.x
    y=d.y-round(h*1.1)
    if not tracking and not guide_mark(frame,x,y,h):
        return None
    symbol=icon(frame,x,y,h)
    if symbol is None or symbol.sum()<56:
        return None
    # 标签中心约在图标下方 1.1 倍高度。裁掉两端的装饰点，文字只取近白笔画。
    l,t,r,b=layout.clip(frame,(x-round(h*1.55),y+round(h*.59),x+round(h*1.55),y+round(h*1.7)))
    text=frame[t:b,l:r]
    if not text.size:
        return None
    low=text.min(2)
    ink=((low>158)&(text.max(2)-low<54)).astype('uint8')*255
    if np.count_nonzero(ink)<14:
        return None
    return symbol.astype('uint8')*255,cv2.resize(ink,(74,26),interpolation=cv2.INTER_AREA)

def visible_strokes(reference,current):
    """转过镜头后两扇门的小字都被裁断。按归一化字形检查仍能看到的笔画是否属于旧字。"""
    source=(reference>72).astype('float32')
    fragment=(current>72).astype('float32')
    visible=fragment.sum()
    # 只补全被遮掉的部分。原图不清、只剩几点或出现一整行不同的字，交回完整读名。
    if visible<max(14,source.sum()*.25) or visible>=source.sum():
        return False
    # 74×26 字芯的一个采样格用于抗锯齿。全屏位置仍由本帧图标和本轮转向范围确定。
    broaden=cv2.dilate(source,np.ones((3,3),'uint8'))
    around=cv2.copyMakeBorder(broaden,3,3,3,3,cv2.BORDER_CONSTANT,value=0)
    overlap=cv2.minMaxLoc(cv2.matchTemplate(around,fragment,cv2.TM_CCORR))[1]
    return overlap>=.82*visible


def match_sign(frame,d,span=22):
    """只查本次已命名门的图标和字形，返回唯一重合的门。旋转时许可更宽的水平检索，不准跨到近似邻门。"""
    if d.stamp is None:
        return None
    hits=[]
    obscured=[]
    # 跟踪图标本身。主动转镜另加本次实际位移，候选读取还会为完整图标留边。
    base_y=marker_y(d)
    extra=max(0,span-position.RADIUS)
    span=position.RADIUS+extra
    area=position.search_area((d.x-extra,base_y,d.x+extra,base_y))
    def score(a,b):
        """在三像素内补偿字形起点抖动。两个图案各自比对，不能以大面积底色代替字迹。"""
        around=cv2.copyMakeBorder(a,3,3,3,3,cv2.BORDER_CONSTANT,value=0)
        return float(cv2.matchTemplate(around,b,cv2.TM_CCORR_NORMED).max())
    for x,y,h in candidates(frame,area):
        if abs(x-d.x)>span or abs(y-base_y)>position.RADIUS or not compatible_size(h,d.size):
            continue
        found=Door(d.name,x,y+round(h*1.1),h,d.stamp)
        ink=sign_stamp(frame,found,tracking=True)
        if not ink:
            continue
        emblem=score(d.stamp[0],ink[0])
        if emblem<.72:
            continue
        # 完整字形优先。残字仅限同一扇已核过的门，保留原始字芯，不将残片逐帧当成新模板。
        if (score(d.stamp[1],ink[1])>=.63
                or (emblem>=.78 and visible_strokes(d.stamp[1],ink[1]))):
            hits.append(found)
        elif d.name in FIGHTS and emblem>=.78:
            obscured.append(found)
    watch=getattr(vision.controller(),'_watch',None)
    if not hits and len(obscured)==1 and not (watch and watch.held.active):
        # 近处礼盒正压在已识别的红剑门名上。同一次转镜内只有一枚同轮廓
        # 战斗标时，复核遮挡物确为礼盒。原字芯不更新，不能用这条路径首次选门或交互。
        mark=obscured[0]
        x,y,h=mark.x,mark.y,mark.size
        from modules.hotel.hotel_reward_route import find_mark,gift_icon
        region=layout.clip(frame,(x-h*4,y-h*2,x+h*4,y+h*4))
        gift=find_mark(frame,region)
        if gift and gift.bounds:
            width=gift.bounds[2]-gift.bounds[0]
            if (abs(gift.x-x)<=width*.46 and abs(gift.y-width*.46-y)<=h
                    and gift_icon(frame,gift)):
                return mark
    return hits[0] if len(hits)==1 else None

def current(frame):
    """从原房的选门提示核实当前页面，排除界面、战斗和锁鼠丢失。"""
    state=exit_status(frame,numbers=False)
    if not state:
        return None
    doors=scan(frame)
    if doors:
        return state,doors
    return None

def exits(ctx,idx,found):
    """在本局已服务的补给房，蓝色天平是商人。只从真正的门牌选，换房后恢复允许进入补给房。"""
    if getattr(ctx,'hotel_supplied',None)==(ctx.journal.rounds,idx):
        return tuple(d for d in found if d.name not in SERVICES)
    return found

def survey(ctx,first=None,*,locating=5,locked=None,rotation=0,walked=False,read_at=None):
    """首次选门看清同墙候选。转镜后用已核门的图标和字形追踪，丢失才回完整定位。"""
    epoch=ctx.focus_epoch
    ctx.hotel_turn_basis=None
    followed=site=None
    def acquire(frame):
        """转镜后先在同一选门任务内跟已核过的双标，丢失再读整墙。"""
        nonlocal followed,site,read_at
        read_at=time.monotonic()
        followed=None
        site=exit_status(frame,numbers=False)
        if not site:
            return None
        if locked and locked.stamp is not None:
            span=position.RADIUS+round(abs(rotation)/1.65)
            seen=match_sign(frame,locked,span=span)
            if seen and pick(site[0],(seen,),locked,rotation=rotation):
                if rotation and not walked and not ctx.journal.pending and ctx.focus_epoch==epoch:
                    followed=(frame,seen)
                return site,(seen,)
        # 当前选门指引已核实，门标没认清只补该帧的门牌，不再调用 current 重验原房。
        doors=scan(frame)
        return (site,doors) if doors else None
    first=first or acquire(ctx.diagnostic_frame())
    if not first:
        from modules.recovery import incidents
        incidents.signal(ctx,'read',frame=ctx.hotel_last_frame,target_valid=False)
        # 首领门被角色和钩索叠住，固定镜头等到超时看不到新东西。
        # 转向后原选门任务仍在时立即补一张。确认还挡着就交给 advance 的让镜纠错。
        if locked and rotation and not walked and not ctx.journal.pending and ctx.focus_epoch==epoch:
            ctx.wait(.10)
            new_frame=ctx.diagnostic_frame()
            first=acquire(new_frame)
            if not first and (site or turn_status(new_frame)):
                ctx.log('转镜后原标仍受挡，直接按新画面让镜')
                insist(False,'需要重新寻找门牌')
        if not first:
            first=stable(ctx,acquire,seconds=locating,frames=1)
    insist(first,'需要重新寻找门牌')  # 仍由本房跟踪器处理短暂消失。
    def remember_turn(frame,status,doors,preferred,expanded):
        """门牌与本张任务同源。只供紧接着的原地转向使用，转向和起步仍各自看新图。"""
        ctx.hotel_survey=(epoch,status[0],doors,preferred,expanded)
        if abs(preferred.x-aim(preferred))>forward_limit(preferred):
            basis=turn_basis(frame,status[0])
            if basis:
                ctx.hotel_turn_basis=(epoch,ctx.journal.seq,preferred,*basis)
        ctx.log('选门阶段 '+str(status)+'，同墙门牌 '+str(doors))
        return status,doors
    if followed and ctx.focus_epoch==epoch and not ctx.focus_pending.is_set():
        # 每次小角转完已有唯一同标、同字芯、同任务，随后又等 130 毫秒再读一整次。
        # 第二份凭据改由按键前实际位置和追踪检查提供。走动、换房或新门仍走完整初选。
        frame,seen=followed
        status,doors=first
        if seen in exits(ctx,status[0],doors):
            ctx.log('转镜后实测同门 · '+seen.name)
            return remember_turn(frame,status,doors,seen,False)
    # 首次选门仍要看齐同墙候选。只有已经选定一扇门并完成过转镜或移动，才允许优先复读其局部。
    # 旧逻辑复核时总按满血重新挑门。近处已有目标时，相邻新出现的门不应抢走复读顺序。
    # 同一标志连续漏了末字。锁定后近门也不在空墙反复识字。
    # 别的完整名称仍然进入双帧核对，尤其是「战斗」补全「无伤战斗」的情况。
    absent=0
    expanded=False
    missing=False
    for _ in range(7):
        # 横移后整墙首读已耗341毫秒。保留原双帧间隔，只等首读没有消化的余量。
        left=.13 if read_at is None else .13-(time.monotonic()-read_at)
        if left>0:
            ctx.wait(left)
        ctx.check()
        frame=ctx.diagnostic_frame()
        read_at=time.monotonic()
        second=None
        site=exit_status(frame,numbers=False)
        if first and site and site[0]==first[0][0]:
            # 第一帧已读清唯一门名时，同房第二帧比较原位字形和图标，避免因呼吸动画反复整墙识字。
            key=first[0][0]
            available=exits(ctx,key,first[1])
            clue=pick(key,available,locked,rotation=rotation) if locked or len(available)==1 else None
            if not locked and len(available)>1 and all(d.stamp is not None for d in available):
                # 两门已同屏读出，旧路径只为单门复用字形，双门又花约3秒扫整墙。
                # 逐门核对新图的图标、原字形和实际位置。任一消失、重叠或有歧义都走完整分流。
                same_wall=tuple(match_sign(frame,d,span=position.RADIUS) for d in available)
                if (all(same_wall) and len({(d.x,d.y) for d in same_wall})==len(available)
                        and all(sum(same_marker(d,a) and compatible_size(d.size,a.size)
                                    for a in available)==1 for d in same_wall)):
                    second=site,same_wall
                    ctx.log(f'第{key}房 · 同墙{len(available)}门复用全部图标与字形')
            if clue is not None and clue.stamp is not None:
                matched=match_sign(frame,clue,span=position.RADIUS)
                if matched is not None:
                    second=site,(matched,)
            if second is None and locked and clue and sum(d.name==locked.name for d in available)==1:
                # clue 已按这一帧之前的实测转向选定。静止复核不再叠加转镜角量。
                region=position.search_area((clue.x,marker_y(clue),clue.x,marker_y(clue)))
                seen=[d for d in scan(frame,region) if same_marker(d,clue) and compatible_size(d.size,clue.size)]
                if len(seen)==1:
                    second=site,tuple(seen)
        if second is None and site:
            wall=scan(frame)
            if wall:
                second=site,wall
        insist(ctx.focus_epoch==epoch,'失焦后重新定位')
        if locked and (not second or not exits(ctx,second[0][0],second[1])):
            # 原先近门丢失后会原地等完七轮。两次整墙都为空时立刻把视角交回纠偏。
            absent+=1
            if absent>=2:
                insist(False,'需要重新寻找门牌')
        else:
            absent=0
        if first and second and second[0][0]==first[0][0]:
            def matches(a,b):
                return same_marker(a,b) and compatible_size(a.size,b.size)
            # 相邻两扇同名门的搜索范围可能相交。同一候选不能同时替两扇门作证。
            common=tuple(b for b in second[1] if sum(matches(a,b) for a in first[1])==1
                         and any(matches(a,b) and sum(matches(a,c) for c in second[1])==1 for a in first[1]))
            # 同门横移已结束，角色仍在收步。两帧在同一面墙都完整看见
            # 唯一的原门时，按新位置规划。图标随镜头移动不等同于两次读出了不同门名。
            if not common and not locked and len(first[1])==len(second[1])==1:
                previous,actual=first[1][0],second[1][0]
                move=ctx.journal.prior
                if (previous.name==actual.name and move and move['n']>ctx.journal.loaded
                        and move['step']==f'side_{key}_{actual.name}' and move is confirmed_motion(ctx.journal,key)
                        and not ctx.focus_pending.is_set()):
                    common=(actual,)
                    ctx.log(f'第{key}房 · 横移后同一门 {actual.name} 按新图重新对准')
            # 同墙遮挡只要恢复选中目标即可，无关小字消失不要求停步。新出现的优先门先读下一帧。
            choices=exits(ctx,second[0][0],second[1])
            # 仅已锁定目标可优先。首次选择时按当前血量、上一战用时评分，不能在复读时擅自改回困难门。
            preferred=pick(second[0][0],choices,locked,life=combat_hp(frame) if not locked and len(choices)>1 else None,
                           slow=getattr(ctx,'hotel_slow',False),rotation=rotation)
            if not preferred and locked and locked.name=='战斗' and len(common)==len(choices)==1:
                # 原位转镜前仅有“战斗”，转开后两帧同一列均为“无伤战斗”。没有同墙其他可选门，
                # 且图标在原跟踪横带内时，按完整实读重新定名，不再空读七次。禁止借此改选相邻门。
                detail=common[0]
                if (detail in choices and detail.name in FIGHTS and '战斗' in detail.name and
                        detail.name!='战斗' and compatible_size(detail.size,locked.size)
                        and pick(second[0][0],(detail,),replace(locked,name=detail.name),rotation=rotation)):
                    preferred=detail
                    expanded=True
                    ctx.log(f'第{second[0][0]}房 · 唯一战斗门已补全 {detail.name}')
            # 横转时补给商店由 (1584,273) 到 (1010,324)，透视会一起改变高度。
            # 新位置由同房两帧完整复认。主动转镜只沿实际转向接回唯一原名，不用旧高度否定新位置。
            if (walked or rotation) and locked and not preferred:
                stable_names=[d for d in common if d.name==locked.name and d in choices]
                if len(stable_names)==1 and sum(d.name==locked.name for d in choices)==1:
                    actual=stable_names[0]
                    if walked or (ctx.focus_epoch==epoch and not ctx.journal.pending
                            and sum(d.name==locked.name for d in first[1])==1
                            and (locked.x-actual.x)*rotation>0
                            and abs(locked.x-actual.x)<=position.RADIUS+round(abs(rotation)/1.65)):
                        preferred=actual
                        expanded=True
                        reason='走动' if walked else '转镜'
                        ctx.log(f'第{second[0][0]}房 · {reason}后按新图找回 {preferred.name} · '
                                f'({locked.x},{locked.y}) → ({preferred.x},{preferred.y})')
            # 转镜后露出普通战斗和无伤战斗两扇门，旧“战斗”可能只读到了长名后两字。
            # 没有迈步或待核动作时，按当前两帧都清楚的新墙面重新规划，不能拿转角否决另一扇真门。
            if (locked and not preferred and rotation and not walked and not ctx.journal.pending
                    and ctx.focus_epoch==epoch and locked.name in FIGHTS):
                alternatives=tuple(d for d in common if d in choices and d.name in FIGHTS)
                # 未起步，角色挡住左边的战斗门，右边事件门两帧已经清楚。
                # 仅原地转镜后丢了普通战斗门时按当前候选重选，不沿用旧门坐标或覆盖已走路线。
                if (not alternatives and locked.name=='战斗' and not any(d.name==locked.name for d in choices)
                        and not any(row['step'].split('_',2)[-1] in FIGHTS+EVENTS+SERVICES
                                    for row in ctx.journal.in_room(second[0][0],'walk'))):
                    alternatives=tuple(d for d in common if d in choices and d.name in EVENTS+SERVICES)
                    if alternatives:
                        from modules.recovery import incidents
                        incidents.signal(ctx,'read',frame=frame,target_valid=False,expected='原普通战斗门')
                if alternatives:
                    preferred=pick(second[0][0],alternatives,life=combat_hp(frame),
                                   slow=getattr(ctx,'hotel_slow',False))
                    expanded=True
                    ctx.log(f'第{second[0][0]}房 · 转向后重新选门 {locked.name} → {preferred.name} · '
                            f'当前双帧候选 {tuple(d.name for d in alternatives)}')
            if locked and not preferred and common:
                insist(False,'需要重新寻找门牌')
            if common and preferred in common:
                second=second[0],exits(ctx,second[0][0],common)
                break
        if not missing:
            from modules.recovery import incidents
            incidents.signal(ctx,'unstable',frame=frame,target_valid=False)
            missing=True
        # 空帧也要覆盖 first，不能跨过中间的空墙或转场凑双帧。
        first=second
    else:
        insist(False,'同墙门牌位置变化，需重新取证')
    status,doors=second
    # survey 也是独立只读入口。这里从不结清奖励，回执只归分派器和明确的写入入口。
    if preferred.stamp is None:
        preferred=replace(preferred,stamp=sign_stamp(frame,preferred))
    return remember_turn(frame,status,doors,preferred,expanded)

def aligned(frame,idx,door,tolerance):
    """临按重找同一房的唯一目标门，容差只补偿画面轻微移动，不能移交给相邻门。"""
    state=exit_status(frame,numbers=False)
    if not state or state[0]!=idx:
        return False
    candidate=match_sign(frame,door,span=tolerance-1)
    if candidate:
        return candidate
    region=position.search_area((door.x,marker_y(door),door.x,marker_y(door)))
    found=[d for d in scan(frame,region) if same_marker(d,door) and compatible_size(door.size,d.size)]
    return found[0] if len(found)==1 else None


def turn_status(frame):
    """识别仅允许转开遮挡的选门状态。门牌遮住末尾时绝不授权行走、交互或确认奖励。"""
    state=exit_status(frame,numbers=False)
    if state:
        return state
    from modules.hotel.hotel_room import field_goal
    if field_goal(frame) not in (None,'选择一扇门进入下一房间'):
        return None
    n=room_no(frame)
    if not n or not combat_hp(frame) or not hotel_pointer.captured(frame) or not combat_tool.clear(frame):
        return None
    # 红剑与任务中间的「入下」正好重叠。悬浮图案的白边会并入文字，识别到旁边完整
    # 战斗门或事件门、同帧进度与独立的左半句时，先准许小幅转开；绝不靠残句走路。
    # 目标被挡时用实际可见的句首定位整行。只用于转开遮挡，不能替代完整选门任务。
    from modules.hotel.hotel_room import door_offset,door_fragments
    # 天平盖住中间字号。进度、生命及锁鼠已成立，先用任务金星或两端文字与
    # 当前墙上的独立门名和标志决定是否转开。该结果不交给 exit_status 和交互输入。
    left,right,star=door_fragments(frame)
    if (star or (left and right)) and any(d.name in FIGHTS+EVENTS+SERVICES for d in scan(frame)):
        return n,None,None
    base=door_offset(frame)
    if base is None:
        return None
    dx,dy=base
    # 同房号和主题已经完整核实，任务行末端可能与世界门牌合框。只允许小幅转镜。
    from modules.hotel.hotel_room import door_prefixes
    if any(layout.word(t.text).startswith('选择一扇门进入') for t in door_prefixes(frame)):
        return n,None,None
    def task_words(*boxes):
        actual=tuple(layout.shifted(b,base) for b in boxes)
        if not all(actual):
            return [('',0.)]*len(boxes)
        return vision.words_at(frame,*actual)
    half=task_words((73,289,185,324),(74,291,185,323),(74,289,165,324))
    if any(t in ('选择一扇门','选择一扇') and readable(q) for t,q in half):
        if any(d.name in FIGHTS or d.name=='随机事件' for d in scan(frame)):
            return n,None,None
    # 转镜时困难门标志盖在指引末端。仅接受已核房号与该行前八字、前五字的相互印证。
    cues=task_words((74,289,237,325),(75,292,245,325),(75,289,186,328))
    if cues[2][0]!='选择一扇门' or not readable(cues[2][1]):
        return None
    full=any(t=='选择一扇门进入下' and readable(q) for t,q in cues[:2])
    if not full:
        # 补给图标中心 x271，下方“补给商店”叠住“下一房间”。
        # 两个紧框完整读出前七字，再核下方的蓝色标志及位置。只签发转镜，不准走路和交互。
        short=task_words((74,289,215,325),(74,289,222,325))
        if not all(t=='选择一扇门进入' and readable(q) for t,q in short):
            # III 补给房天平压住“进入”二字。只读进度和任务前缀，
            # 并要求遮挡中心有实读蓝色菱形。该状态只允许转开，不会发走、按 F 或选门。
            prefix=task_words((74,289,181,326),(76,293,186,323))
            if all(t=='选择一扇门' and readable(q) for t,q in prefix):
                for x,y,h in candidates(frame):
                    if 199<=x-dx<=261 and 225<=y-dy<=285 and 25<=h<=56:
                        b,g,r=frame[y-h//2:y+h//2,x-h//2:x+h//2].astype('int16').transpose(2,0,1)
                        if ((b>r+25)&(b>g+10)&(b>116)).sum()>=.087*h*h:
                            return n,None,None
            return None
    # 只允许干扰源确实是 HUD 图标，检查图标上有白色笔画及亮蓝或红色底纹。
    for x,y,h in candidates(frame):
        if 211<=x-dx<381 and 237<=y-dy<=291 and 24<=h<=63:
            b,g,r=frame[y-h//2:y+h//2,x-h//2:x+h//2].astype('int16').transpose(2,0,1)
            if not full:
                if 249<=x-dx<=335 and 238<=y-dy<=280 and 29<=h<=52 and ((b>r+25)&(b>g+10)&(b>116)).sum()>=.13*h*h:
                    return n,None,None
                continue
            if (((b>r+25)&(b>g+10)&(b>116))|((r>b+29)&(r>g+20)&(r>127))).sum()>=.07*h*h:
                return n,None,None
            # 左侧普通剑标为暗红底。与困难门不同，压住“一”时首八字和末二字仍然可分框核实。
            end=task_words((260,288,313,325),(258,292,314,325),(245,292,307,320))
            if ((r>b+14)&(r>g+22)).sum()>=.065*h*h and sum(t=='房间' and readable(q) for t,q in end)>=2:
                return n,None,None
    return None

def glance(frame,serviced=False,*,known=None,sweeping=False,known_guides=None,known_colors=None):
    """转动时按独立标识的彩底、白色图案和下方文字定位。返回坐标只供减速和原地细读，不作为进门凭据。"""
    marks=[]
    area=(332,26,1674,601)
    source=candidates(frame,position.expand((290,0,1716,643))) if known is None else known
    for x,y,h in source:
        if not position.inside(x,y,area):
            continue
        guided=guide_mark(frame,x,y,h) if known_guides is None else (x,y,h) in known_guides
        caption=white_label(frame,x,y,h) if guided or sweeping else False
        if not (guided and caption) and not (sweeping and (guided or caption)):
            continue
        tint=(_emblem(frame,x,y,h,sweeping=sweeping) if known_colors is None or sweeping
              else known_colors.get((x,y,h),''))
        if not (guided and caption) and tint!='蓝':
            continue
        if not tint:
            continue
        # 已办补给不等于所有蓝标都是柜台。此处只减速，门的归属由停镜后的实读名称决定。
        marks.append((x,y,h,tint))
    # 转镜时墙上单盏灯也曾连续触发停镜。相邻或单个小图案都看下方是否有独立字行。
    # 这里只减少转向中途的停顿，停镜后整墙仍查全部尺寸，不按门牌大小筛选路线。
    visible=[]
    for x,y,h,tint in marks:
        if h<=26:
            strip=frame[y+round(.56*h):y+round(1.65*h),x-h:x+h]
            floor=strip.min(2)
            white=(floor>163)&(strip.max(2)-floor<39)
            present=(white.sum(0)>=2)
            if not present.any() or present.sum()<.48*h or (white.sum(1)>=3).sum()<.36*h:
                continue
        visible.append((x,y,h,tint))
    return visible

def _overlap_sword(shop,signals):
    """近邻红剑和天平上下重叠。远处另一枚红标不能使已办柜台重新参与让镜。"""
    sx,sy,sk=shop
    return any(ec=='红' and 0<ey-sy<sk+ek and abs(ex-sx)<2*sk for ex,ey,ek,ec in signals)

def _wall_hints(frame,serviced,marks,shops):
    """只去掉本房已办服务的同一枚标。相邻蓝剑、红剑与天平叠标仍交给让镜。"""
    colors={(x,y,h):t for x,y,h,t in _wall_colors(frame)}
    hints=glance(frame,serviced,known=marks,known_guides=_wall_guides(frame),known_colors=colors)
    if not serviced or not shops:
        return hints
    return [item for item in hints if item[3]!='蓝' or item[:3] not in shops or _overlap_sword(item[:3],hints)]

def _retry_symbols(frame,marks):
    """只决定空墙是否值得再读字。整墙首读、全部门型和实际进门不受这一步过滤。"""
    # 壁灯和吊灯会同时出现红底、亮边和零碎白斑，造成同一方向三次整墙读字。
    # 用图标内部红紫、蓝色和白边区别暖黄灯罩。混色、淡蓝、局部遮挡仍保留原补读。
    guides=_wall_guides(frame)
    for x,y,h in marks:
        if (x,y,h) not in guides and not white_label(frame,x,y,h):
            continue
        tint=_emblem(frame,x,y,h,sweeping=True)
        if tint=='蓝':
            return True
        if tint=='红':
            k=h//2
            b,g,r=frame[y-k:y+k,x-k:x+k].astype('int16').transpose(2,0,1)
            red=(r>g+20)&(r>b+13)&(r>87)
            # 沿用彩底判定，只把明显偏黄且几乎不带红紫的灯饰从补扫线索中移除。
            if (red & (g>b+20)).sum()<.85*red.sum():
                return True
    return False

def _same_wall_mark(before,frame,mark,guided):
    """只有新图实测中心和高度完全相同才调用。比较整枚图标及最宽门名带，仅用于排除重复读字。"""
    x,y,h=mark
    # 包住 _scan 的 2.23 倍宽框及 local_signs 的最下沿。远门细字沿用 glance 的 26 像素分界，
    # 只有整块原始像素逐点一致才可略过。较大的标志允许暗背景动画，白笔画和底色均须保持。
    radius=round(2.23*h)
    l,t,r,b=layout.clip(frame,(x-radius,y-h//2,x+radius,y+round(1.72*h)))
    old,new=before[t:b,l:r],frame[t:b,l:r]
    if np.array_equal(old,new):
        return True
    if h<=26 or not guided:
        return False
    def pattern(part):
        # 取两档小字、文字带、白边、glance 和 compact_name 的实测判据，比较整个区域。
        lo=part.min(2)
        k=h//2
        blue,green,red=part[:2*k,x-l-k:x-l+k].astype('int16').transpose(2,0,1)
        return (lo>144,lo>153,lo>162,(lo>166)&(part.max(2)-lo<45),lo>179,lo>188,
                (red>green+20)&(red>blue+13)&(red>87),(blue>green+10)&(blue>red+22)&(blue>94),
                (blue>red+30)&(blue>green+15)&(blue>86))
    return all(np.array_equal(a,b) for a,b in zip(pattern(old),pattern(new)))

def _blank_decoration(before,frame,pos):
    """第三帧仍在原位的装饰只比较完整字带，不因上方灯光变化重读。"""
    x,y,h=pos
    # 图形、淡蓝标、残留白字或触及边界都可能是暗门。小标仍用原来的逐像素判据。
    if h<=26 or white_label(frame,*pos) or _emblem(frame,*pos,sweeping=True):
        return False
    # 包住本模块全部文字裁片。两侧不闭合时不据裁断的字带排除门名。
    radius=round(2.23*h)
    l,t,r,b=x-radius,y+round(.52*h),x+radius,y+round(1.72*h)
    if layout.clip(frame,(l,t,r,b))!=(l,t,r,b):
        return False
    old,new=before[t:b,l:r],frame[t:b,l:r]
    # 144 是 compact_guides 最暗的取字线。暗处也比较相对亮度，不能只看亮白掩码。
    # 仅容许每通道整带一致的光照漂移及 8 位取整收尾各一级，局部暗笔画变化即重读。
    if not np.array_equal(new.min(2)>144,old.min(2)>144):
        return False
    delta=new.astype('int16')-old
    return bool((np.ptp(delta,axis=(0,1))<=2).all())

def _repeat_wall(ctx,frame,marks,before,reviewed,blank=frozenset()):
    """原地稳镜时只读新出现和改变的列。上帧无可选门，旧图不提供本帧门名、位置或行动依据。"""
    same=set()
    changed=[]
    decorations=0
    guided=_wall_guides(frame)
    for i,pos in enumerate(marks):
        if i%32==0:
            ctx.check()
        if pos in reviewed and _same_wall_mark(before,frame,pos,pos in guided):
            same.add(pos)
        elif pos in blank and pos not in guided and _blank_decoration(before,frame,pos):
            same.add(pos)
            decorations+=1
        else:
            changed.append(pos)
    # 新图叠标可能改变归属，整面交回原合并与冲突判定，不能从同一簇中只挑一片。
    moving=(Door('',x,y+round(h*1.1),h) for x,y,h in changed)
    if not same or any(same_cluster(d,*pos) for d in moving for pos in same):
        doors,checked,counts=_wall_read(frame)
        return doors,checked,(),replace(counts,reason=('叠标' if same else '无可复用列')+'·'+counts.reason)
    reason='变化列' if changed else '全部未变'
    if decorations:
        reason+=f'·暗背景{decorations}'
    if not changed:
        return (),frozenset(same),same,_WallStats(0,0,len(marks),len(guided),0,reason)
    review=_WallReview()
    doors=_scan(frame,None,marks=changed,review=review)
    return doors,review.repeatable(same),same,review.stats(frame,reason)

def turn_basis(frame,index):
    """尚可能迟到过门时保留双行核对。已绑定原房时，原地转向只需追踪本帧任务。"""
    from modules.hotel.hotel_room import bound_room,turn_reference,location
    from modules.hotel.hotel_motion import strokes
    at=bound_room()
    if at:
        return (turn_reference(frame),None) if at[2]==index else None
    at=location(frame)
    return (strokes(frame),at[2:]) if at and at[2]==index else None


def _wall_elapsed(ctx,stage,start,*,skipped=0,counts=None):
    """按稳镜补帧间隔筛选慢段。免重读时也记录阶段、毫秒和列数，不保留原文。"""
    now=time.monotonic()
    if skipped or now-start>=.12 or counts:
        from modules.recovery import run_trace
        if counts:
            total,local=counts.colors,counts.local
            stage+=f' · 彩标{total} 直读{local} 回退{total-local}'
        details={'检查结果':stage,'实际耗时毫秒':round((now-start)*1000)}
        if counts:
            details['原因']=(f'候选{counts.marks} 字带{counts.guided} 残字{counts.uncertain} '
                             f'不变{skipped} · {counts.reason}')
        elif skipped:
            details['原因']=f'稳镜后{skipped}列图文未变，免重复识字'
        run_trace.event(ctx,'流程',details)
    return now


def rotate(ctx,idx,delta,door=None,*,measured=False,wall_frame=None):
    """只在当前选门页水平转镜。转向凭据永远不能用于点击或按键。"""
    from modules.hotel.hotel_motion import strokes,same_hud
    from modules.hotel.hotel_room import same_task
    motion_failures=0
    shifts=[]
    def get_marker(frame):
        """缺少任务模板时按新图的选门状态复核，不要求已有房号再出现一次。"""
        state=turn_status(frame)
        if state and state[0]==idx:
            return turn_basis(frame,idx)
        return None
    basis=vars(ctx).pop('hotel_turn_basis',None)
    group=None
    if (basis and door and basis[:2]==(ctx.focus_epoch,ctx.journal.seq)
            and basis[2] is door and not ctx.focus_pending.is_set()):
        group=basis[3:]
    # 无目标扫墙时只复用刚核准的选门任务。失效、缺笔画或换帧仍从原入口重读。
    # 每段转镜前的 allowed 和实际转动前的看护仍取新图，不能用这张图发键或选门。
    if wall_frame is not None and door is None and wall_frame is vision.current_frame(ctx):
        started=time.monotonic()
        reference=turn_basis(wall_frame,idx)
        _wall_elapsed(ctx,'寻门 · 提取同帧转镜依据',started)
        if reference and reference[0] is not None:
            group=reference
    if not group:
        started=time.monotonic()
        group=stable(ctx,get_marker,frames=1,seconds=3)
        _wall_elapsed(ctx,'寻门 · 转镜前重读指引',started)
    insist(group,'当前页选门提示已变化')
    marker,number=group
    def lost(frame):
        """只登记原房、锁鼠或指引失效的首帧。遇到新门标主动停镜不算失败。"""
        nonlocal motion_failures
        if not motion_failures:
            from modules.recovery import incidents
            incidents.signal(ctx,'motion',frame=frame,target_valid=False)
        motion_failures+=1
        return False
    def allowed(frame):
        """转向时门牌会离开原位置，检查原房间和左侧选门目标。"""
        if not hotel_pointer.locked(ctx,frame) or not combat_tool.clear(frame):
            return lost(frame)
        first=not shifts
        same=(same_task(frame,marker) if number is None else
              same_hud(frame,marker,shifts=shifts,room=number,stationary=True))
        if first and shifts and abs(delta)==SWEEP:
            ctx.log('转镜对齐 '+str(shifts[-1]))
        if same:
            return True
        state=turn_status(frame)
        if state and state[0]==idx:
            return True
        # 转镜只保留每行笔画量、交集，方便区分遮挡与切页，不记游戏画面。
        lost(frame)
        if number is not None and motion_failures<=2:
            from modules.hotel.hotel_motion import nudged
            ctx.log('转镜字芯变化 '+str([(int(a.sum()),int(b.sum()),int((a&b).sum()))
                           for a,b in zip(marker,strokes(frame))])+' 当帧对齐 '+str(nudged(frame,marker)))
        return False
    insist(ctx.journal.pending is None and ctx.journal.active and ctx.hotel_window_ok(),'转镜前核实原局')
    from modules.hotel.hotel_motion import pan_standing
    from modules.hotel.hotel_camera import SWEEP
    if door is None and abs(delta)==SWEEP:
        # 每次转镜约 60 度。只在没找到目标时用快速节奏。中央新出现同墙标志就收手。
        # 开始时已经在中心的非目标门不能反复触发停车。转开后再出现的新标志才中断本段。
        previous=None
        def reached(frame):
            """分段看门标轮廓，停转后再读整组门名。同房与指引变化由 allowed 先行处理。"""
            nonlocal previous
            symbols=glance(frame,getattr(ctx,'hotel_supplied',None)==(ctx.journal.rounds,idx),sweeping=True)
            # 新标志单独比较颜色与位置，不能因屏幕上一直有天平等另一枚图标漏掉整面门墙。
            central=[p for p in symbols if position.inside(p[0],p[1],(332 if p[3]=='蓝' else 406,26,1490,601))]
            new=[p for p in central if previous is not None and not any(
                 p[3]==q[3] and abs(p[0]-q[0])<260 and abs(p[1]-q[1])<=position.RADIUS for q in previous)]
            # 只和上一帧中央标志比较，转出再进入的同色门也要停下来读门名。
            previous=central
            if not new and not symbols:
                # 无白色门名时也能在转镜途中收住视角，停稳后由 far_hint 在新帧核对。
                far=next((p for p in distant_curtains(frame) if p[2]<=92 and
                          position.inside(*p[:2],(414,362,1420,640))),None)
                if far:
                    ctx.log('转镜见远端紫标与银白光幕 '+str(far)+' · 仅收镜')
                    return True
            if new:
                ctx.log('转镜捕获新标志 '+str(new[:4]))
                return True
            return False
        shifted=pan_standing(ctx,allowed,delta,reached=reached)
        ctx.wait(.09)
        return shifted
    # 约 9,000 计数的对准沿用通用鼠标细分需要 14 秒，静止期复用受控快速转镜。
    # 单段最多一个看护分组，下一段之前必须重新取到同名标志和足够位移，按实际偏差缩放。
    epoch=ctx.focus_epoch
    moved=0
    # 补给房近门同一次 3000 计数可使门牌从 x455 到 1601。近处第一段只试小角，
    # 再按实测位移闭环修正；远处搜索和同墙远门仍用快速大角。
    if door:
        # 同一近门首段 179 计数仅移动 16 像素，接着又要 551 计数。中线附近
        # 取低于已测响应的步幅一次接近，远离中线和贴顶小门仍从小角开始。
        distance=abs(door.x-aim(door))
        # 中近门 x753 在 1318 计数后直接越到 x1278。先用同场响应的小步，余量只随实测。
        gain=3.2 if door.y<275 else 6.2 if distance<185 else 4.5
        # 右侧首领标 x1320 在首段 1670 后落到角色头后，画面仅余钩索。
        # 临近遮挡区先缩短首段，第二段沿用真实位移反馈，不把钩索或头饰当门标。
        # 左侧同类大门牌的角响应约 2.4 计数/像素。左右共用近墙短试转，
        # 门牌较远或很小时仍用原扫视，避免用一次角响应代表全程。
        if not measured and 275<=door.y<=406 and door.size>=30 and distance>=310:
            # 同侧短转恰停在人物头后。用本局、同窗、同向的实测转幅
            # 估计首段，缺样本仍按近墙小角走。转后必须复认同门，绝不以角量当成通过。
            key=(ctx.journal.begin,epoch,door.x<aim(door))
            rates=getattr(ctx,'hotel_turn_rates',{}).get(key,())
            if rates:
                gain=min(gain,float(np.median(rates))*.91)
                ctx.log(f'本局同向转镜 · {len(rates)} 段实测，首段按 {gain:.2f} 计数/像素')
            else:
                gain=min(gain,2.45 if door.x<aim(door) else 3.10)
        cap=max(128,min(1670,round(distance*gain)))
        # 随机事件门 x787→821→847→867→882。已经根据前段求出真实灵敏度时，
        # 不再重复套用首段试探倍率。只对同一目标一次修正，仍按托管分段和新帧位置验收。
        if measured:
            cap=max(cap,min(1610,round(abs(door.x-aim(door))*10.7)))
        delta=max(-cap,min(cap,delta))
    remaining=max(-5600,min(5600,delta))
    for _ in range(2):
        ctx.check()
        if epoch!=ctx.focus_epoch or not remaining:
            break
        piece=max(-3000,min(3000,remaining))
        amount=pan_standing(ctx,allowed,piece)
        moved+=amount
        ctx.wait(.105)
        if amount!=piece or not door or moved!=amount:
            break
        frame=ctx.diagnostic_frame()
        if not allowed(frame):
            break
        # 同墙转镜先核本门原图形和字芯，只有失配才重新找整面墙。
        local=match_sign(frame,door,span=position.RADIUS+round(abs(amount)/1.65)) if door.stamp is not None else None
        fresh=pick(idx,(local,),door,rotation=amount) if local else None
        if not fresh:
            fresh=pick(idx,exits(ctx,idx,scan(frame)),door,rotation=amount)
        if not fresh:
            break
        error=fresh.x-aim(fresh)
        shift=door.x-fresh.x
        if (275<=door.y<=406 and abs(fresh.y-door.y)<=position.RADIUS and fresh.name==door.name
                and shift*amount>0 and abs(shift)>max(door.size,position.RADIUS) and ctx.focus_epoch==epoch):
            rate=amount/shift
            if 1.65<=rate<=12.8:
                key=(ctx.journal.begin,epoch,amount<0)
                saved=getattr(ctx,'hotel_turn_rates',{})
                ctx.hotel_turn_rates={k:v for k,v in saved.items() if k[:2]==key[:2]}
                ctx.hotel_turn_rates[key]=(*saved.get(key,())[-3:],rate)
        # 第一段已在随行微调范围内，仍按更窄的静止线多转了277，
        # 实体门名被补给商店覆盖。原房有明确门标就沿用起步判据，转镜不另设一道精度。
        serviced=getattr(ctx,'hotel_supplied',None)==(ctx.journal.rounds,idx)
        limit_at_rest=forward_limit(fresh,serviced=serviced)
        # 柜台前刚右转，门标仍在人物右边。用本次实际转幅把门洞带回行进线，避免冲到左门框。
        # 这是同一轮转镜的末段，放行仍用正常范围，绝不为追求对中反复转。
        leaving=(serviced and fresh.name in FIGHTS+EVENTS and fresh.y>=185
                 and error>max(22,fresh.size*.78) and delta>0)
        if (not leaving and abs(error)<=limit_at_rest) or error*delta<=0 or shift*amount<=0 or abs(shift)<24:
            break
        gain=min(12.8,max(1.65,amount/shift))
        if leaving:
            error+=min(38,fresh.size)
        # 已按同门位移修正过，短暂的渲染滞后不能把 386 计数的回调再放大到 1540。
        # 未测的首次扫向可继续大角找门，回调只追加原计划余量和有限的缓进量。
        limit=min(1540,max(abs(delta)-abs(amount),round(abs(amount)*.45))) if measured else 1540
        remaining=max(-limit,min(limit,round(error*gain*.80)))
    return moved

def door_arrival(row,labels):
    """由本局最近一笔已核实过门动作返回候选下一房。迟到页面还必须另有实际任务或战斗证据。"""
    # 战斗 HUD 可能晚于进场步行一帧。这里只返回候选房号，仍须另见当前战斗。
    if (row and row['state']=='确认' and row['step'].startswith('zone_') and row['step'][5:].isdecimal()
            and labels==FIGHTS and row['result']==f"进场后第{row['step'][5:]}房 · 开启战斗"):
        return int(row['step'][5:])
    if not row or row['state']!='确认' or not row['step'].startswith(('walk_','side_','back_')):
        return None
    parts=row['step'].split('_',2)
    if len(parts)!=3:
        return None
    _,number,label=parts
    if label not in labels or not number.isdecimal() or not 1<=int(number)<99:
        return None
    previous=int(number)
    if row['result'] in (f'步行后第{previous}房，仍在选门',f'步行后第{previous+1}房，已换房'):
        return previous+1
    return None

def delayed_entry(last,idx=None):
    """只认本轮已执行完毕且原房提示延迟消失的战斗门步行，返回原始房号，绝不据此授权输入。"""
    number=door_arrival(last,FIGHTS)
    if number and (idx is None or number==idx+1) and last['result'].endswith('仍在选门'):
        return number-1
    return None

def log_passage(ctx,index,outcome):
    """只在出现下一房或战斗界面时汇总本段寻路。起点在补给之后，终点在战斗接管之前。"""
    base=getattr(ctx,'hotel_door_origin',None)
    j=ctx.journal
    if not base or base[:2]!=(j.rounds,index):
        return
    elapsed=time.monotonic()-base[2]
    focus=max(0.,ctx.focus_waited-base[4])
    rows=j.history[base[3]:]
    def times(operation):
        """同房只数真实发出行。短步、后撤及横移各算一段，不能与持续按住时间混用。"""
        label=f'{operation}_{index}_'
        return sum(r['state']=='发出' and r['step'].startswith(label) for r in rows)
    summary=(f'过门计时 第{index}房 {outcome} 总{elapsed:.2f}秒 切窗{focus:.2f}秒 '
             f'持续前进{ctx.hotel_stride_time:.2f}秒 步行{times("walk")} 后退{times("back")} 横移{times("side")} '
             f'原房脱困{sum(r["state"]=="发出" and r["step"]=="unstick_"+str(index) for r in rows)}')
    ctx.log(summary)
    from modules.recovery import run_trace
    run_trace.event(ctx,'流程',{'检查结果':summary,'实际耗时毫秒':round(elapsed*1000)})
    ctx.hotel_door_origin=None

def after_walk(ctx,idx,*,close=False):
    """步行后凭同房选门提示或下一房的明确房号核账，跨房期间不再前进。"""
    # 后撤或横移也有可能越过传送线。按本次已发的目标与房号回读，不补按前进。
    action=ctx.journal.pending
    insist(action and action.startswith(('walk_','side_','back_')) and ctx.journal.pending_send
           and int(action.split('_',2)[1])==idx and not action.endswith('_退房离店'),
           '未取得原房步行的发送记录')
    label=action.split('_',2)[2]
    service=label in ('商店服务','恢复生命值','离开服务')
    boss=label in ('首领战斗','首领','精英战斗','战斗精英','精英')
    expected=label in FIGHTS
    # 0.78 秒贴到门牌下方，松手后第一对画面仍为旧房，随后才切 0/13。
    # 只有确认贴门或补穿时给旧房额外淡出时间。新房、进战均马上读取。
    quiet_until=time.monotonic()+(1.85 if close else .08 if service else .26)
    def read(frame):
        """只接受原位置或严格的下一房，过场暂缓。"""
        # 可见而相矛盾的房号或总房数不能当成无角标的直接入战。
        from modules.hotel.hotel_room import conflicts
        if conflicts(frame):
            return None
        # 刚跨门时红剑常先于完整战斗条出现。优先尝试同帧红剑、未完目标、简化模式及操控状态。
        # 成立即进入战斗分流，真正攻击由本房战斗器独立看图。不能在无红剑时省略原房号核对。
        from modules.hotel.hotel_battle import sword
        n=room_no(frame)
        if (expected and n in (None,idx+1) and sword(frame)
                and hotel_pointer.locked(ctx,frame) and combat_tool.clear(frame)):
            from modules.hotel.hotel_battle import MODES,active_mission,duel
            if active_mission(frame) and duel._mode_box(frame,duel.read(frame,MODES)) is not None:
                return 'combat'
        if n==idx and exit_status(frame,numbers=False):
            if time.monotonic()<quiet_until:
                return None
            return n
        if not service and n==idx+1 and combat_tool.clear(frame):
            from modules.hotel.hotel_room import start_hint,task,field_goal
            from modules.hotel.hotel_event import objective as event_goal
            if label in SERVICES:
                return n if exit_status(frame,numbers=False) else None
            if label in EVENTS:
                return n if event_goal(frame) else None
            if expected:
                # 明确已到下一房而 HUD 尚未点亮时，不为短任务反复裁读选门、沙漏和 F。
                # 此处只收束原步行，战斗动作仍要求当前计时、角色及战斗界面等现场依据。
                if field_goal(frame)=='开启战斗' or start_hint(frame)==n or task(frame):
                    return n
            if label=='光幕靠近' and (exit_status(frame,numbers=False) or event_goal(frame) or task(frame)):
                return n
        if n is None and hotel_pointer.locked(ctx,frame) and combat_tool.clear(frame):
            # 穿过战斗门直接出怪。进度栏暂时变为小地图、左侧击败数和简化模式。
            from modules.hotel.hotel_battle import MODES,active_mission,duel
            from modules.combat import battle_hud as hud
            # 只在刚踏入首领门且模式核实后接收首领的目标条。真正出招仍由战斗器双帧核验。
            bar=boss and hud._progress(frame,75,83,672,1248,cutoff=152,margin=6,gap=8) is not None
            # 同一入口也接受红剑和实测双目标。这里仅切换战斗分流，出招仍须战斗器重新取证。
            if expected and (bar or active_mission(frame)) and duel._mode_box(frame,duel.read(frame,MODES)) is not None:
                return 'combat'
        return None
    # 新房和战斗可以立即读到。旧房仍受 quiet_until 约束，避免在传送前误判卡墙。
    n=stable(ctx,read,seconds=17,frames=1)
    insist(n,'行走后房号仍在变化，保留原动作待核')
    j=ctx.journal
    if n=='combat':
        from modules.hotel.hotel_battle import Encounter
        sent=j.pending_send['n']
        ctx.note('穿门见战斗标志 · 优先接战')
        Encounter(ctx,idx+1).run(seconds=155 if boss else 125)
        # 临时空白、原门或读屏中断都可能让战斗交还控制。只有原移动确已核为进战才报换房。
        receipt=j.receipt(action)
        if not receipt or receipt['n']<=sent or receipt['result']!=f'穿门直接开战 · 第{idx+1}房待战后复核':
            from modules.hotel.hotel_pages import Switched,wait_missing
            insist(j.pending==action and j.pending_send and j.pending_send['n']==sent
                   and getattr(ctx,'hotel_dispatch',None),'战斗交还后缺少原房移动确认，保留原单')
            wait_missing(ctx,ctx.hotel_last_frame,'穿门战斗尚未核实，重判当前页，不重复移动')
            raise Switched('战斗已交还，等待同一笔过门回读')
        return idx+1
    confirm(ctx,action,'步行后第'+str(n)+'房'+('，仍在选门' if idx==n else '，已换房'))
    # 同房刚确认的移动是下一段寻门的起点。丢标首轮的搜索时间也计入原地无进展判断。
    if idx==n and j.prior and j.prior['step']==action and label in FIGHTS+EVENTS+SERVICES:
        ctx.hotel_door_stall=((j.begin,idx,j.prior['n'],ctx.focus_epoch),time.monotonic()-ctx.focus_waited,0)
    if idx!=n:
        from modules.hotel.hotel_room import location,remember_room
        remember_room(location(ctx.hotel_last_frame))
        log_passage(ctx,idx,'见下一房')
    return n

def walk(ctx,idx,door):
    """一次托管按住前进，按标志动态调整时长和方向。松键后再读初始房间或战斗后继。"""
    from modules.hotel.hotel_motion import Route
    from modules.hotel.hotel_actions import follow_door
    from modules.hotel.hotel_trip import supply_room
    # 服务页和选门页可能同框。即使从独立单步入口进入，也必须凭本局该房的办结证明才可穿门。
    if supply_room(ctx.journal,idx):
        insist(getattr(ctx,'hotel_supplied',None)==(ctx.journal.rounds,idx) and door.name not in SERVICES,
               '本房应先核清补给服务')
    path=Route(ctx,idx,door)
    follow_door(ctx,'walk_'+str(idx)+'_'+door.name,path)
    if getattr(ctx,'hotel_door_origin',None):
        ctx.hotel_stride_time+=path.elapsed
    # 补给门 (952,326) 连续上移到 (958,171)，图标仅高 23，松键约两秒后显现新房。
    # 唯一同标明显上移并消失也等传送。新房一出现即接回，不多走一步，不重发前进。
    crossed=(path.reason=='门牌丢失' and path.frames>=3
             and door.name==path.door.name and door.y-path.door.y>=2*door.size)
    # 最后看清的门标在 y227，连续巡路已经确认逼近门槛，旧逻辑却只等 0.26 秒。
    # 冲刺时最后的标记仍在 y311、295，松手后已到门框，甚至只剩最上沿的字。
    # 此时先等原房传送，再处理门口，不能用冲刺前最后的 y 判定仍在房间中央。
    lost_sprint=(path.reason=='门牌丢失' and path.sprint>0 and path.frames>=3
                 and path.door.y<=275+2*path.door.size and path.door.size>=23
                 and door.name==path.door.name and path.door.y<=door.y)
    # 末标 (788,288) 高36，步行跟踪6帧已经到门槛。后退不应再以有无疾跑否决本段近门判断。
    # 单纯上移消失仍只等传送。让位前另查本房、目标已消失、无交互及实际移动凭据。
    near_lost=path.reason=='近门穿越后回读' or lost_sprint
    close=near_lost or crossed or path.door.y<=217 and path.door.size>=29
    arrived=after_walk(ctx,idx,close=close)
    # 只在本次实际持键、同焦点、原房回读后保留跟踪终点。不能只看一条旧动作名就后退。
    ctx.hotel_last_track=(ctx.journal.seq,ctx.focus_epoch,idx,path.door,path.frames,path.reason,near_lost) if (
        arrived==idx and path.epoch==ctx.focus_epoch) else None
    # 某些门口贴住障碍后标志仍完整，不能只通过消失再重现判定。仅保留原房这段实走的受阻记录。
    ctx.hotel_stationary=(ctx.journal.seq,ctx.focus_epoch,idx,path.door) if (
        arrived==idx and path.epoch==ctx.focus_epoch and path.reason=='标志未靠近' and path.frames>=5) else None
    track_blockage(ctx,door,path,arrived)
    return arrived,path.door

def track_blockage(ctx,door,path,arrived):
    """把同一段实际行走及回执关联起来。连续两次绕障都失败时，供原生脱困重新核实。"""
    j=ctx.journal
    # 两段确实按住前进、标志未靠近且已回读原房才算连续受阻。镜头遮挡或经过过场不能累计。
    if (arrived!=path.index or path.epoch!=ctx.focus_epoch or path.reason!='标志未靠近' or
            path.frames<5 or not confirmed_motion(j,arrived)):
        ctx.hotel_blockage=None
        return
    token=(j.begin,arrived,door.name,path.epoch)
    last=getattr(ctx,'hotel_blockage',None)
    same=last and last[0]==token and last[1]<j.seq
    # 仅把两次真实停滞之间、同门且已确认仍在原房的横移算作一次绕障。其他动作打断这段证据。
    detours=0
    if same:
        steps=[r for r in j.history[last[1]:-1] if r['state'] in ('确认','观察')]
        side=f'side_{arrived}_{door.name}'
        same=all(r['state']=='确认' and r['step']==side and r['result']==f'步行后第{arrived}房，仍在选门'
                 for r in steps)
        if same:
            detours=last[3]+int(bool(steps))
    count=last[2]+1 if same else 1
    ctx.hotel_blockage=token,j.seq,count,detours
    if count==2:
        # 只汇总实发后已核的移动和房内办结情况。好友名、截图、坐标与游戏身份均不写入。
        sides=sum(r['n']>last[1] for r in j.in_room(arrived,'side'))
        backs=sum(r['n']>last[1] for r in j.in_room(arrived,'back'))
        ctx.log(f'第{arrived}房 {door.name} 连续两段未靠近 · 期间横移{sides} 后撤{backs} '
                f'已离店{bool(j.in_room(arrived,"shopdone"))} 已核果盘{bool(j.in_room(arrived,"fruit"))} · 仅重定位')


def confirmed_motion(j,idx=None):
    """取本房最后的实走回执。跳过同房未发导航和无关联的空白关闭提示，不越过换房或接管。"""
    if not j.active or j.pending:
        return None
    pos=len(j.history)-1
    while pos>=j.begin:
        row=j.history[pos]
        # 提示不产生移动。有关联事项的提示仍须结清原动作，不得越过购买或选卡。
        if row['step']=='dismiss_blank' and (row['state']=='插入未发' or
                row['state']=='提示' and not row['result']):
            sent_ok=row['state']=='提示'
            pos-=int(sent_ok)
            if pos<=j.begin:
                return None
            sent,prep=j.history[pos],j.history[pos-1]
            if (sent['state']!=('插入发出' if sent_ok else '插入未发') or prep['state']!='插入准备'
                    or prep['step']!=sent['step'] or sent['step']!='dismiss_blank'
                    or sent['result']!=str(prep['n']) or prep['result']!=str((j.prior or {}).get('n'))):
                return None
            pos-=2
            continue
        if not row['step'].startswith(('walk_','side_','back_')):
            return None
        _,number,label=row['step'].split('_',2)
        if not number.isdecimal() or not label or idx is not None and number!=str(idx):
            return None
        idx=int(number)
        if row['state']=='确认':
            return row if row['result']==f'步行后第{idx}房，仍在选门' else None
        # 急停可能发生在后退已准备但尚未发出时。不能把它当成已经后退。
        if row['state']!='未发' or pos<1:
            return None
        prep=j.history[pos-1]
        if prep['state']!='准备' or prep['step']!=row['step']:
            return None
        pos-=2
    return None


def unmask(ctx,index,frame,signals):
    """转镜前短读被角色挡住的标志。同位置、同色、部分字形与完整任务只允许让开视角。"""
    # 角色后方 x650 y281 的红剑只剩“战”，大角转动会把这面墙直接转过去。
    # 每次搜索最多使用两次。只调整视角，下一轮仍要认全门名，绝不按残字授权行走。
    # 补给门在 x1145 和 x1282 时分别读作“补给商生”和“补给院产”。
    # 右侧也先向中间移一小段。只把两帧一致的开头当转镜依据，不创建别名或移动目标。
    serviced=getattr(ctx,'hotel_supplied',None)==(ctx.journal.rounds,index)
    epoch=ctx.focus_epoch
    for x,y,h,tint in sorted(signals,key=lambda p:abs(p[0]-934)):
        right=x>934
        if not (position.inside(x,y,(418,117,1570,508)) and 17<=h<=57):
            continue
        def letters(f,x,y,h):
            """按标志宽度读被遮住的短字段，排除旁边灯具或地板装饰。"""
            row=vision.words_at(f,*[(x-round(h*w),y+round(h*.55),x+round(h*w),y+round(h*1.69))
                                   for w in (1.35,1.99)])
            if right:
                heads=('战斗','首领','精英','随机') if serviced else ('战斗','首领','精英','随机','补给')
                return next((t[:2] for t,q in row if q>=.39 and 2<=len(t)<=6 and t.startswith(heads)),None)
            pieces={c for t,q in row if q>.39 and len(t)<=5 for c in t if c in '战斗件补店领精英'}
            if serviced and tint=='蓝' and pieces and pieces<={'补','店'} and not _overlap_sword((x,y,h),signals):
                return None
            return tuple(sorted(pieces))
        seen=letters(frame,x,y,h)
        if not seen:
            continue
        fresh=ctx.diagnostic_frame()
        state=turn_status(fresh)
        if not state or state[0]!=index or ctx.focus_epoch!=epoch:
            continue
        candidates_now=[(u,v,k) for u,v,k,other in glance(fresh,serviced)
                        if other==tint and position.near(u,v,x,y) and .72*h<=k<=1.38*h
                        and letters(fresh,u,v,k)==seen]
        if len(candidates_now)!=1:
            continue
        u,v,k=candidates_now[0]
        ctx.log('遮挡门标小角复读 '+str((u,v,k,tint,seen)))
        amount=max(380,min(1050,round(abs(934-u)*2.6)))
        # 近处天平与红剑叠在一起时，两段380才分开。在已办完服务的原房
        # 用两标实见相对位置转开，下一帧照常回读完整门名，绝不按商店的 F。
        if serviced:
            pairs=[(sx,sy,ex,ey) for sx,sy,sk,sc in signals if sc=='蓝'
                   for ex,ey,ek,ec in signals if ec=='红' and 0<ey-sy<sk+ek and abs(ex-sx)<2*sk]
            if len(pairs)==1 and '店' in seen:
                shop,_,fight,_=pairs[0]
                ctx.log(f'第{index}房 · 商店与战斗标重叠，按同帧位置让开视线')
                return bool(rotate(ctx,index,-760 if fight>=shop else 760,wall_frame=fresh))
        return bool(rotate(ctx,index,amount if u>934 else -amount,wall_frame=fresh))
    return False

@vision.frame_value
def portal_rims(frame):
    """只返回远处传送光幕的横向亮边和宽度。标志用于初步靠近，绝不按这个结果选门或按 F。"""
    # 精英房 1080p 标定，两扇未出字的光幕底边各宽约 49、36，亮带厚 4 行。
    # 颜色相减前转有符号。排除左上任务、底部槽和过曝白字。金光用条带、上沿和暗心共同消歧。
    # 低边标志上方还要核到 2.5 倍宽度的金边。上移 150 时不能先从 y=98 截掉该证据。
    b,g,r=frame[:741+position.RADIUS].astype('int16').transpose(2,0,1)
    gold=(r>168)&(g>=106)&(g<221)&(b<150)&(r-g>25)&(g-b>23)&(r-b>70)
    band=cv2.morphologyEx(gold.astype('uint8'),cv2.MORPH_CLOSE,np.ones((2,9),'uint8'))
    found=[]
    for x,y,w,h,area in cv2.connectedComponentsWithStats(band)[2][1:].tolist():
        if not (26<=w<=107 and 2<=h<=11 and area>=w*1.45 and 248+122-position.RADIUS<=y<=248+389+position.RADIUS):
            continue
        u=x+w//2
        if u-w<0 or u+w>=1920:
            continue
        # 高处亮边与底边应在同一列，中央是暗色传送区。只对远景短条起效，防止靠近后越门。
        hi=max(0,y-round(2.50*w))
        lo=y-round(1.10*w)
        if lo-hi<6:
            continue
        top=gold[hi:lo,u-w:u+w]
        middle=g[max(0,y-w):y-7,x+4:x+w-4]
        shine=gold[max(0,y-w):y-6,max(0,x-7):min(1920,x+w+7)]
        if (top.sum()<w*.85 or top.sum(1).max()<w*.16 or np.median(middle)>93
                or (shine.sum()<w*.20 and top.sum()<w*1.65) or not np.any(gold[y-2:y+h+1,x:x+w].sum(1)>=w*.54)):
            continue
        found.append((u,y,w))
    return tuple(found)

@vision.frame_value
def blue_rims(frame):
    """窃语与秘辛的蓝白光幕与金色门拱。只提供同墙成对的靠近线索，不决定选门。"""
    left,top,right,bottom=position.expand((65,370,1855,637))
    tile=frame[top:bottom,left:right]
    b,g,r=cv2.split(tile)
    # 两门下沿约 30×8，亮端蓝通道约 220，红通道约 145。下沿蓝亮、门拱偏暖。
    glow=cv2.inRange(tile,(121,96,86),(255,255,255))
    glow[cv2.subtract(b,r)<24]=0
    band=cv2.morphologyEx(glow,cv2.MORPH_CLOSE,np.ones((3,7),'uint8'))
    found=[]
    for a,c,w,h,n in cv2.connectedComponentsWithStats(band)[2][1:].tolist():
        if not (19<=w<=96 and 2<=h<=max(14,.42*w) and n>=w*1.2 and w>=2.2*h):
            continue
        x,y=left+a+w//2,top+c+h
        if min(x-w,y-3*w)<0 or x+w>frame.shape[1]:
            continue
        # 一对光幕之间保留可站立区域。地毯亮圈上方没有同列门拱和深色内腔。
        crown=frame[y-3*w:y-round(1.48*w),x-w:x+w].astype('int16')
        blue,green,red=crown.transpose(2,0,1)
        warm=(red>100)&(red>blue)&(red>=green)
        inside=frame[y-w:y-8,x-w//3:x+w//3,1]
        if warm.sum()>=w*.85 and warm.sum(1).max()>=w*.21 and np.median(inside)<104:
            found.append((x,y,w))
    return tuple(found)

@vision.frame_value
def distant_curtains(frame):
    """摩登时代远门没有门名时，仅用同一门框内的亮门槛、竖边和上方标识收镜。"""
    # 首房在远端时门槛约宽 46，标志位于左上约两个门宽。以实测宽度缩放，不取固定亮点。
    left,top,right,bottom=position.expand((64,362,1856,640))
    tile=frame[top:bottom,left:right]
    b,g,r=cv2.split(tile)
    lo=cv2.min(cv2.min(b,g),r)
    hi=cv2.max(cv2.max(b,g),r)
    light=cv2.bitwise_and(cv2.compare(lo,128,cv2.CMP_GT),cv2.compare(hi-lo,53,cv2.CMP_LT))
    lines=cv2.morphologyEx(light,cv2.MORPH_CLOSE,np.ones((2,5),'uint8'))
    lines=cv2.morphologyEx(lines,cv2.MORPH_OPEN,np.ones((1,11),'uint8'))
    found=[]
    for a,c,w,h,area in cv2.connectedComponentsWithStats(lines)[2][1:].tolist():
        if not (23<=w<=100 and 1<=h<=max(8,w*.23) and area>=w):
            continue
        x,y=left+a+w//2,top+c+h
        if x-2*w<0 or x+2*w>=frame.shape[1] or y-3*w<0:
            continue
        inner=frame[y-w:y-max(h,3),x-w//2:x+w//2]
        silver=cv2.inRange(inner,(110,110,110),(255,255,255))
        if (np.median(inner[:,:,1])>108 or (silver.any(1)).sum()<.38*w
                or (silver.any(0)).sum()<.21*w or (silver>0).mean()>.59):
            continue
        crown=frame[y-3*w:y-round(1.32*w),x-round(1.45*w):x+round(1.45*w)]
        b,g,r=cv2.split(crown)
        purple=((cv2.subtract(b,g)>18)&(cv2.subtract(b,r)>7)&(b>45)).astype('uint8')
        # 角色蓝发上方的紫色块和地砖的银线会组成假门。找同一拱门的
        # 金属竖边或亮门柱，并容许一侧被人物遮住，不能仅凭地砖亮线和一个紫色块收镜。
        posts=frame[y-round(1.38*w):y-max(3,h),x-w:x+w]
        pb,pg,pr=cv2.split(posts)
        gilt=(pr>94)&(pg>64)&(cv2.subtract(pr,pb)>23)&(pr>=pg)
        pale=(pb>125)&(pg>115)&(pr>109)
        upright=cv2.morphologyEx((gilt|pale).astype('uint8'),cv2.MORPH_CLOSE,np.ones((max(2,w//10),3),'uint8'))
        columns=upright.sum(0)
        if max(columns[:round(.84*w)].max(),columns[round(1.16*w):].max())<.52*w:
            continue
        if not any(.13*w<=pw<=1.12*w and .13*w<=ph<=1.12*w and .48*ph<=pw<=1.96*ph
                   and n>=.025*w*w and abs(u+pw/2-purple.shape[1]/2)<.88*w
                   for u,v,pw,ph,n in cv2.connectedComponentsWithStats(cv2.dilate(purple,np.ones((3,3),'uint8')))[2][1:].tolist()):
            continue
        if not any(abs(x-u)<w*.4 and abs(y-v)<w*.52 for u,v,_ in found):
            found.append((x,y,w))
    return tuple(found)


def paired_rims(marks):
    """以两处同高、相近尺寸的传送标志确定中间的空地。返回中点和两枚光标，只用于远距定位。"""
    rims=sorted(marks)
    pairs=[]
    for i,(x,y,w) in enumerate(rims):
        for u,v,k in rims[i+1:]:
            if (min(w,k)>=.56*max(w,k) and abs(y-v)<max(12,round(max(w,k)*.42))
                    and max(w,k)*2.5<u-x<min(860,max(w,k)*8)):
                pairs.append(((x+u)//2,(x,y,w),(u,v,k)))
    return min(pairs,key=lambda p:abs(942-p[0]),default=None)

def far_pair(frame):
    """优先使用已核成对的蓝白双门，否则查原有金色光幕。两种底边不混搭。"""
    return paired_rims(blue_rims(frame)) or paired_rims(portal_rims(frame))

@vision.frame_value
def far_hint(frame):
    """普通房用双光幕。精英房人物可能挡住一扇，用另一处有完整金边的远端光幕作靠近参照。"""
    pair=far_pair(frame)
    if pair:
        return pair
    # 只按当前任务标签判断是否在精英房。这个标签永远不触发交互或点击。
    curtains=distant_curtains(frame)
    if curtains:
        close=min(curtains,key=lambda p:abs(p[0]-942))
        return paired_rims(curtains) or (close[0],close,close)
    rims=portal_rims(frame)
    if not rims:
        return None
    import re
    text,q=vision.words_at(vision.panel(frame,'房内'),(88,317,332,355))[0]
    if ((not readable(q) or not re.fullmatch(r'[（(]可选[）)]消耗精力换取奖励',text))
            and not layout.matches(frame,(88,317,332,355),r'\(可选\)消耗精力换取奖励',score=PAGE_MIN)):
        return None
    # III 首个精英房，近左一扇被角色完全挡住，另一扇可见底边 26 像素，顶端金色笔画约为底宽 3.3 倍。
    valid=[]
    for x,y,w in rims:
        if not (position.inside(x,y,(85,378,1835,588)) and 26<=w<=80):
            continue
        patch=frame[y-round(2.55*w):y-w,x-w:x+w].astype('int16')
        b,g,r=patch.transpose(2,0,1)
        glow=(r>168)&(g>=106)&(g<221)&(b<150)&(r-g>25)&(g-b>23)&(r-b>70)
        if glow.sum()>=1.9*w and glow.sum(1).max()>=.24*w:
            valid.append((x,y,w))
    if not valid:
        return None
    rim=min(valid,key=lambda p:abs(p[0]-942))
    return rim[0],rim,rim

def approach_rims(ctx,idx,frame):
    """候选只用于转镜或短距靠近。步行后才用新位置确认有无换房。"""
    from modules.hotel.hotel_motion import interaction
    if vars(ctx).pop('hotel_far_relocate',None)==(ctx.journal.rounds,idx,ctx.focus_epoch):
        return False
    pair=far_hint(frame)
    if not pair or interaction(frame):
        return False
    token=(ctx.journal.rounds,idx)
    if getattr(ctx,'hotel_far',None)!=token:
        ctx.hotel_far=token
        ctx.hotel_far_turns=ctx.hotel_far_steps=0
    def present(f):
        """同一选门任务和相邻光幕仍在即可，单门被遮挡时允许双门中保留一侧。"""
        if not hotel_pointer.locked(ctx,f) or not combat_tool.clear(f) or interaction(f):
            return None
        p=far_hint(f)
        if not p or not any(position.near(x,y,u,v) for x,y,_ in p[1:] for u,v,_ in pair[1:]):
            return None
        current=exit_status(f,numbers=False)
        return p if current and current[0]==idx else None
    # 传入的帧已由选门分派核准。转镜和行走临按各有自己的新帧，不再额外截读一次。
    error=pair[0]-942
    ctx.log('远距传送标志 '+str(pair))
    # 实测约 10 计数每像素，首次转向取小一些。留出中间的空地，始终只转向不自动选择。
    if abs(error)>220:
        if ctx.hotel_far_turns>=8:
            return False
        # 只计实际移动过的镜头。已对准就按当前光幕接近，不再拿历史转镜数挡住前进。
        moved=rotate(ctx,idx,max(-3000,min(3000,round(error*7.6))),wall_frame=frame)
        if moved:
            ctx.hotel_far_turns+=1
        return True
    if ctx.hotel_far_steps>=5 or max(pair[1][2],pair[2][2])>92:
        return False
    # 仅在标牌未渲染的远距状态正常前行约一秒钟，结束后由原控制器核对房号和任务。
    def aligned(f):
        current=present(f)
        return bool(current and abs(current[0]-942)<=220 and max(current[1][2],current[2][2])<=92)
    short_move(ctx,'side_'+str(idx)+'_光幕靠近',aligned,'forward',1.04)
    ctx.hotel_far_steps+=1
    after_walk(ctx,idx)
    return True

@vision.frame_value
def top_labels(frame):
    """从当前帧最上方取被裁掉图案的白字门名和中心。单凭这条门名不能首次选门。"""
    # 摩登首房只露门名。沿整个可见上沿搜索，并给最大 46 像素字高预留完整轮廓。
    left=0
    tile=frame[:64+position.RADIUS+46,:].astype('int16')
    low=tile.min(2)
    ink=((low>166)&(tile.max(2)-low<43)).astype('uint8')
    # 把相邻汉字合为候选行，保留 2 到 5 个近门文字的宽度。只对这些局部小框读字。
    runs=cv2.dilate(ink,np.ones((5,15),'uint8'))
    lines=[]
    for x,y,w,h,area in cv2.connectedComponentsWithStats(runs)[2][1:].tolist():
        if not (43<=w<=230 and 13<=h<=46 and y<=28+position.RADIUS and area>w*h*.38 and x and x+w<runs.shape[1]):
            continue
        cx=left+x+w//2
        boxes=[(left+x-d,max(0,y-3),left+x+w+d,y+h+b) for d,b in ((0,3),(6,7),(2,1))]
        reads=sign_words(frame,boxes)
        name=agree(normalize_name(t) for t,q in reads if readable(q))
        if name:
            lines.append((cx,name))
    # 门框灯光可能把白字连到墙上。没有明确分组时，直接在上沿寻找完整实测门名。
    if not lines:
        for hit in layout.expanded(frame,[(0,0,1920,64+46)]).labels:
            name=normalize_name(hit.text)
            if name and hit.bounds and readable(hit.confidence) and position.inside(hit.x,hit.y,(0,0,1920,64)):
                lines.append((hit.x,name))
    return tuple(lines)

def clear_top(ctx,idx,frame,move):
    """本房刚走近同一门时先判断能否走完最后半步。不能确认对应路线或已经尝试过才后退。"""
    from modules.hotel.hotel_motion import exit_blocked
    j=ctx.journal
    if not move or not move['step'].startswith(('walk_','back_','side_')):
        return None
    name=move['step'].split('_',2)[2]
    key=f'back_{idx}_{name}'
    # 与普通退让共用本门四次上限。贴顶专用最多两次，重新启动也从原局账本读取。
    from modules.hotel.hotel_city import after_reset
    sent=after_reset(j,idx,key)
    if len(sent)>=4 or sum(r['result']=='贴顶' for r in sent)>=2 or name not in FIGHTS+EVENTS+SERVICES:
        return None
    centers=[x for x,word in top_labels(frame) if word==name]
    if len(centers)!=1:
        return None
    target=centers[0]
    epoch=ctx.focus_epoch
    # 原图只看一次门墙。临按用本房指引与同一实测门名定位，不再反复识别血条、整墙。
    from modules.hotel.hotel_motion import strokes,same_hud
    status=exit_status(frame,numbers=False)
    if not status or status[0]!=idx or exit_blocked(ctx,idx,name,frame) or exits(ctx,idx,scan(frame)):
        return None
    signs=strokes(frame)
    def allowed(f):
        if (epoch!=ctx.focus_epoch or not hotel_pointer.locked(ctx,f) or exit_blocked(ctx,idx,name,f)
                or not hotel_pointer.clear_view(f)):
            return False
        if not same_hud(f,signs,stationary=True):
            current=exit_status(f,numbers=False)
            if not current or current[0]!=idx:
                return False
        xs=[x for x,word in top_labels(f) if word==name]
        return len(xs)==1 and position.near(xs[0],0,target,0)
    # 到门口后图标先出了上沿，门名 x766、767 仍在。后退两次再走同一门多用约30秒。
    # 必须是本执行器刚在该房向同一门连续前进、没有换房，且眼前确有同名门。
    # 原门位置仅判断方向和对应关系。临按仍读本帧，出现交互或房号变化立即交回。
    track=getattr(ctx,'hotel_last_track',None)
    onward=f'walk_{idx}_{name}'
    # 横移后门标仍在画面上沿。按同房横移的真实方向记录，仅续当前唯一同名门。
    side=f'side_{idx}_{name}'
    last_shift=j.origin(side) if move is j.prior and move['step']==side else None
    shifted=bool(last_shift and last_shift['result'] in ('left','right')
                 and abs(target-840)<=130)
    if ((shifted or move is j.prior and move['step']==onward and track and track[:3]==(move['n'],epoch,idx)
            and track[3].name==name and track[4]>=3
            and (track[5] in ('门牌丢失','近门穿越后回读')
                 or track[5]=='本段时限' and track[3].y<=217 and track[3].size>=29)
            and abs(target-840)<=min(149,max(90,track[3].size*3)+position.RADIUS)
            and abs(target-track[3].x)<=4*track[3].size+position.RADIUS)
            and not any(row['result']=='贴顶续走' for row in after_reset(j,idx,onward))):
        ctx.note(f'第{idx}房 · {name}门名贴顶 x{target}，同门短步通过')
        actual=short_move(ctx,onward,allowed,'forward',1.44,detail='贴顶续走',pass_existing=True)
        if getattr(ctx,'hotel_door_origin',None):
            ctx.hotel_stride_time+=actual
        ctx.hotel_last_track=None
        return after_walk(ctx,idx,close=True)
    # 刚后退即见同一精英门 x1057。此前会再退一次才横移。先横移一次，再按实际房间判路。
    if (move is j.prior and move['step']==key and 148<abs(target-840)<=265
            and not after_reset(j,idx,side)):
        direction='right' if target>840 else 'left'
        duration=round(min(.19,max(.12,abs(target-840)/1500)),3)
        ctx.note(f'第{idx}房 · {name}门名已让出 x{target}，沿门口横移 {direction} {duration}秒')
        short_move(ctx,side,allowed,direction,duration,detail=direction,pass_existing=True)
        return after_walk(ctx,idx)
    ctx.note(f'第{idx}房 · {name}门名贴顶 x{target}，后退让出完整门标')
    # 使用同房碰壁后的 0.78 秒步行，交互或任务变化时由短移控制器提前松开。
    short_move(ctx,key,allowed,'backward',.78,detail='贴顶',pass_existing=True)
    return after_walk(ctx,idx)

def check_door_room(ctx,number,previous=None):
    """核对新帧房号、分派房号和本段原房。迟到的过门画面交还判页，不在下一房沿用旧方向。"""
    phase=getattr(ctx,'hotel_dispatch',None)
    # 房号变化只能作废门牌，不能当作换房回执。外层会从新页面重新核对进度、补给或战斗。
    if (phase and phase.kind=='门' and phase.room and number!=phase.room or
            previous is not None and previous!=number):
        if phase:
            from modules.hotel.hotel_pages import Switched
            ctx.log(f'选门房号变化 · 实读第{number}房，作废旧门牌重新判页')
            raise Switched('选门期间房号变化')
        insist(False,'选门时房间已变化')

def locate_wall(ctx,*,observe_only=False):
    """原房选门时查找出口。每转一小段按当前画面读标志与名称，不记忆绝对朝向。"""
    j=ctx.journal
    # 已分派到选门时立即在新帧读一次房号即可开始搜标；真正走之前仍需两帧门牌和临按新图。
    state=stable(ctx,turn_status,seconds=6,frames=1,probe=observe_only)
    first_view=ctx.hotel_last_frame
    insist(state and j.active,'原房选门状态未核实')
    check_door_room(ctx,state[0])
    if observe_only:
        # 只读调用不能写回执、移动指针或转镜。完整同房门牌由调用者另行复核。
        present=stable(ctx,current,seconds=1.1,frames=1,probe=True)
        if present and present[0][0]==state[0]:
            return survey(ctx,present)
        return None
    if j.pending and j.pending.startswith(('equip_','accept_')):
        from modules.hotel.hotel_event import gain_exit
        checked=stable(ctx,lambda f:gain_exit(j,f),seconds=4)
        insist(checked and checked[0]==state[0],'完整选门提示还未出现，保留奖励状态')
        confirm(ctx,j.pending,'免费增益后第'+str(checked[0])+'房选门 '+str(checked[1:]))
    insist(not j.pending,'有未核实的旅馆动作')
    # 同一位置实发满一圈就脱困。途中发现目标仍立即收镜并读取末帧。
    from modules.hotel.hotel_camera import SWEEP,FULL_SWEEP
    idx=state[0]
    epoch=ctx.focus_epoch
    # 只取同局实发的横移方向。重新进程后不能默认向左，更不能把「光幕靠近」当成横移。
    move=confirmed_motion(j,idx)
    side_key=None
    if move and move['step'].startswith('side_') and move['step'].split('_',2)[2] in FIGHTS+SERVICES+EVENTS:
        origin=j.origin(move['step'])
        if origin and origin['n']<move['n'] and origin['result'] in ('left','right'):
            side_key=(j.begin,idx,move['n'])
            side_delta=3000 if origin['result']=='left' else -3000
    uncover=0
    empty_turns=0
    early_stop=False
    def sweep(delta,wall_frame=None):
        """只累计真正转过的相对输入，补读和跨分派共用本次一圈的余量。"""
        nonlocal empty_turns,early_stop
        early_stop=False
        key=(j.begin,idx,(j.prior or {}).get('n'))
        if getattr(ctx,'hotel_sweep_key',None)!=key:
            ctx.hotel_sweep_key=key
            ctx.hotel_swept=0
        total=ctx.hotel_swept
        if total>=FULL_SWEEP:
            # 顶边与指引重叠时原地重取，不用旧角度再扫半圈。
            from modules.hotel.hotel_pages import Switched
            from modules.hotel.hotel_city import scan_stuck
            scan_stuck(ctx,idx,wall_frame if wall_frame is not None else frame,purpose='门')
            raise Switched('本房扫描完成，重新判定脱困后继')
        amount=min(abs(delta),FULL_SWEEP-total)
        if ctx.focus_epoch!=epoch or j.seq!=wall_seq:
            wall_frame=None
        shifted=rotate(ctx,idx,amount if delta>0 else -amount,wall_frame=wall_frame)
        ctx.hotel_swept=total+abs(shifted)
        if shifted:
            # 扫到提示提前收镜时，首张静止帧可能尚在拖影。只多给本轮原地重读机会。
            early_stop=amount==SWEEP and abs(shifted)<amount
            empty_turns=0
            return True
        # 零位移不算已回看。有时是首段尚未送出，先查是否出现上层页面或选门指针，
        # 一次抖动允许原地重识。连续两次仍未发就让外层重新判页，不在空墙循环到第 36 次。
        from modules.hotel.hotel_pages import intercept
        ctx.check()
        insist(ctx.focus_epoch==epoch,'失焦后重新定位')
        # 转镜内的 allowed 或看护已留拒绝帧。先在它上面判断插页，再让新帧决定是否恢复指针。
        rejected=getattr(ctx,'hotel_judgment_frame',None)
        if rejected is not None:
            intercept(ctx,rejected)
        fresh=ctx.diagnostic_frame()
        intercept(ctx,fresh)
        if not hotel_pointer.locked(ctx,fresh):
            if recover_pointer(ctx):
                empty_turns=0
                return False
            insist(False,'原地转镜未发，按当前页重新定位')
        empty_turns+=1
        insist(empty_turns<2,'原地转镜未发，按当前页重新定位')
        return False
    for segment in range(36):
        ctx.check()
        insist(ctx.focus_epoch==epoch,'失焦后重新定位')
        stopped,early_stop=early_stop,False
        wall_seq=j.seq
        started=time.monotonic()
        # 原房取页已见选门提示。未转镜、未切窗且仍是同一判定帧时直接从该帧找门。
        frame=(first_view if segment==0 and first_view is not None and first_view is ctx.hotel_last_frame
               and ctx.hotel_read_epoch==epoch and not ctx.focus_pending.is_set() else ctx.diagnostic_frame())
        actual=exit_status(frame,numbers=False)
        started=_wall_elapsed(ctx,'寻门 · 取帧与选门指引',started)
        if not actual:
            partial=turn_status(frame)
            if partial:
                check_door_room(ctx,partial[0],idx)
                ctx.note('门牌和选门指引重叠 · 向左转开')
                sweep(-1150,wall_frame=frame)
                continue
            # 亮卡、弹层或换房优先交给新页。只有仍判不清才做指针纠错。
            from modules.hotel.hotel_pages import intercept
            intercept(ctx,frame)
            from modules.recovery import incidents
            incidents.signal(ctx,'read',frame=frame,target_valid=False)
            if recover_pointer(ctx):
                continue
            insist(stable(ctx,turn_status,seconds=3),'丢失当前选门页')
            continue
        check_door_room(ctx,actual[0],idx)
        wall_at=time.monotonic()
        wall,reviewed,counts=_wall_read(frame)
        observed=exits(ctx,idx,wall)
        started=_wall_elapsed(ctx,'寻门 · 整墙首读',started,counts=counts)
        # 精英房：两枚远标在画面上却读不齐门名。远标沿用 glance 的小标判据，
        # 同房双门光幕已重定位时先缩短距离，不重扫同一面墙。靠近不等于选中某一门。
        move=confirmed_motion(j,idx)
        # 同一段只能试一次。未送达回流时让原分支清掉换路标记，不能本帧再试。
        # 人物遮挡一侧门牌。另一扇已有完整的远处竖边、紫标与门槛时，
        # 提前走原来的光幕靠近路径。已清楚的单扇门不受影响，后续仍从当前画面选门。
        early_rims=(not move and (not observed or all(d.size<=26 for d in observed))
                    and getattr(ctx,'hotel_far_relocate',None)!=(j.rounds,idx,epoch)
                    and (pair:=far_hint(frame)) and (pair[1]!=pair[2] or
                    not observed and counts.complete and pair[1][2]<=92 and pair[1] in distant_curtains(frame)))
        if early_rims and approach_rims(ctx,idx,frame):
            if j.prior and j.prior['step']==f'side_{idx}_光幕靠近' and j.prior['result'].endswith('已换房'):
                return None
            continue
        if not observed:
            serviced=getattr(ctx,'hotel_supplied',None)==(j.rounds,idx)
            shops={(d.x,marker_y(d),d.size) for d in wall if d.name in SERVICES}
            hints=_wall_hints(frame,serviced,candidates(frame),shops)
            # 刚从本门走近时优先检查上沿，不等墙灯等疑似轮廓复读两轮。
            arrived=clear_top(ctx,idx,frame,move)
            if arrived is not None:
                if arrived!=idx:
                    return None
                continue
            _wall_elapsed(ctx,'寻门 · 图标与上沿',started)
            # 离柜后，灯饰和柜台在同一方向连续触发三次整墙识字。
            # 只省固定初始方向的重复读。商店旁的残字、顶边、光幕和让镜仍按原路径检查。
            left_service=(segment==0 and serviced and not stopped and move
                          and move['step']==f'back_{idx}_离开服务' and not j.pending
                          and counts.complete and counts.uncertain==0)
            if hints and left_service:
                ctx.log('离柜方向已完整读过，未见其他出口文字 · 检查光幕和遮挡后转镜')
            if stopped or hints and not left_service:
                # 已见远门，下帧小字被拖影抹掉。重读不继承上帧坐标或门名。
                ctx.log('稳镜局部核实 '+str(hints[:6]) if hints else '收镜首帧门名未清 · 留在原方向补读')
                # 转镜后已完整读过这一面。各房同一段原地补图可逐列比较，免去未变背景的批量识字。
                # 补图仍独立核页、定位全墙图标，保留转镜拖影、小字、光幕和上沿的动态采样。
                # 只在同一镜头、同次输入和房间内交叉检查两次实读为空的列。
                first_blank=counts.blank
                ambiguous=bool(counts.uncertain or not counts.complete or _retry_symbols(frame,candidates(frame)))
                steady=(ctx.camera_segments,ctx.delivered)
                for attempt,stage in enumerate(('寻门 · 首次补读','寻门 · 再次补读')):
                    rest=.12-(time.monotonic()-wall_at)
                    if rest>0:
                        ctx.wait(rest)
                    started=time.monotonic()
                    before=frame
                    frame=ctx.diagnostic_frame()
                    wall_at=time.monotonic()
                    # 补帧不能把旧房号、旧提示和新门牌拼成一份凭据。
                    actual=exit_status(frame,numbers=False)
                    if not actual or actual[0]!=idx or ctx.focus_epoch!=epoch:
                        _wall_elapsed(ctx,stage,started)
                        break
                    marks=candidates(frame)
                    fixed=(not j.pending and j.seq==wall_seq and not ctx.focus_pending.is_set()
                           and steady==(ctx.camera_segments,ctx.delivered)
                           and not before.flags.writeable and not frame.flags.writeable
                           and serviced==(getattr(ctx,'hotel_supplied',None)==(j.rounds,idx)))
                    # 刚读完一整面墙且没有出口字，先看新帧有无真正门标或光幕。
                    # 只结束本角度的重复识字。视角、输入、任务变化或有残字时照常补读。
                    if (fixed and not ambiguous and not _retry_symbols(frame,marks)
                            and not (distant_curtains(frame) or blue_rims(frame) or portal_rims(frame))
                            and (not move or not top_labels(frame))):
                        hints=_wall_hints(frame,serviced,marks,set())
                        _wall_elapsed(ctx,'寻门 · 新帧无门标，转向下一面',started,
                                      counts=_WallStats(0,0,len(marks),len(_wall_guides(frame)),0,'省去空墙复扫'))
                        break
                    if reviewed and fixed:
                        blank=first_blank & counts.blank if attempt else frozenset()
                        wall,reviewed,same,counts=_repeat_wall(ctx,frame,marks,before,reviewed,blank)
                    else:
                        reason='前帧无可复用列' if not reviewed else '现场变化'
                        wall,reviewed,counts=_wall_read(frame)
                        counts=replace(counts,reason=reason+'·'+counts.reason)
                        first_blank=frozenset()
                        same=()
                    ambiguous=bool(ambiguous or counts.uncertain or not counts.complete)
                    observed=exits(ctx,idx,wall)
                    started=_wall_elapsed(ctx,stage,started,skipped=len(same),counts=counts)
                    if observed:
                        break
                    shops.intersection_update(same)
                    shops.update((d.x,marker_y(d),d.size) for d in wall if d.name in SERVICES)
                    hints=_wall_hints(frame,serviced,marks,shops)
                    # 连未读出字的轮廓也保留。确实没有门标或光幕线索才省下第二张。
                    # 上一轮未出现一个可选门，且全部候选仍是无出口文字的同一批背景，
                    # 再读一轮没有额外信息。新标、残字、疑似门楣和光幕仍照常补图。
                    empty=not attempt and (not marks or not hints and len(same)==len(marks)) and not (
                        distant_curtains(frame) or blue_rims(frame) or portal_rims(frame) or top_labels(frame))
                    _wall_elapsed(ctx,'寻门 · 补帧线索',started)
                    if empty:
                        break
                if not actual or actual[0]!=idx or ctx.focus_epoch!=epoch:
                    continue
                # 首读图已查过上沿。只有补图后仍未认全门牌才检查新的上沿。
                if not observed:
                    arrived=clear_top(ctx,idx,frame,move)
                    if arrived is not None:
                        if arrived!=idx:
                            return None
                        continue
        # 末帧已有可选门时继续走。没有目标就交还原房脱困，不试走、不再扫同一面墙。
        scope=(j.begin,idx,(j.prior or {}).get('n'))
        if (getattr(ctx,'hotel_sweep_key',None)==scope and ctx.hotel_swept>=FULL_SWEEP
                and not (observed and pick(idx,observed))):
            from modules.hotel.hotel_city import scan_stuck
            scan_stuck(ctx,idx,frame,purpose='门')
            return None
        started=time.monotonic()
        if not observed and not early_rims and approach_rims(ctx,idx,frame):
            if j.prior and j.prior['step']==f'side_{idx}_光幕靠近' and j.prior['result'].endswith('已换房'):
                return None
            continue
        if not observed and hints and uncover<2 and unmask(ctx,idx,frame,hints):
            uncover+=1
            continue
        if not observed:
            _wall_elapsed(ctx,'寻门 · 光幕与遮挡',started)

        if observed:
            ctx.log('门墙候选 '+str(observed))
            if pick(idx,observed):
                # 岔路只有边界单个标志时先将其转入中央，补回同墙另一扇门再比较。
                if (len(observed)==1 and (observed[0].x<470 or observed[0].x>1480)
                        and observed[0].name in FIGHTS+EVENTS and segment<2):
                    from modules.hotel.hotel_motion import pan_amount
                    rotate(ctx,idx,pan_amount(observed[0].x,934),observed[0])
                    continue
                insist(ctx.focus_epoch==epoch,'失焦后重新定位')
                observed=tuple(replace(d,stamp=sign_stamp(frame,d)) for d in observed)
                return survey(ctx,(actual,observed),read_at=wall_at)
            # 只有无图标的文本或不可进房间时，沿同一方向继续找门。
            ctx.note('只有非目标门 · 继续查看同墙其余门牌')
            sweep(-SWEEP,frame)
            continue
        # 只有还没转满、也未见出口时，才按横移后的真实方向校准。
        # 横移后先看本帧真正的出口、上沿与遮挡提示。只有空墙才反向回看，每笔横移仅一次。
        # 3000 是看护的一个水平转向分组。与正常扫墙共用角度上限，换外层重读不能重新领一轮。
        move=confirmed_motion(j,idx)
        if (side_key and move and move['n']==side_key[2]
                and getattr(ctx,'hotel_side_checked',None)!=side_key):
            if sweep(side_delta,frame):
                ctx.hotel_side_checked=side_key
            continue
        # 同一房号、未过的步行和原标消失三项都确认时先退离门扇。近墙原地转了 36 段。
        if segment==0 and move:
            arrived=retreat_once(ctx,move)
            if arrived is not None:
                if arrived!=idx:
                    return None
                continue
        if segment%3==0:
            ctx.note('第'+str(idx)+'房 · 寻找同墙出口 '+str(segment+1))
        # 商人贴脸离开后，先沿前一段修正角相反方向扫向同墙其余图标；不用房号和地图选路。
        steer=SWEEP if getattr(ctx,'hotel_supplied',None)==(j.rounds,idx) else -SWEEP
        sweep(steer,frame)
    insist(False,'本轮搜索未找到可用门，保留实际移动记录')


# 本人确认同墙岔路主要是普通、困难和随机事件。补给、首领、精英按辨认出的房型独立处理。
FIGHTS=('战斗','战斗普通','战斗简单','战斗困难','无伤战斗','战斗无尽','精英','战斗精英','精英战斗','首领战斗','首领')
SERVICES=('补给商店','补给','商店','休整','休息')
EVENTS=('随机事件','奇遇','事件')
EXIT_CHARS=frozenset(''.join(FIGHTS+EVENTS+SERVICES))
SIGN_NAMES=FIGHTS+SERVICES+EVENTS+('战斗·困难','战斗·简单','战斗·普通','战斗·精英','战斗·无尽')

def pick(idx,doors,prior=None,*,life=None,slow=False,rotation=0):
    """按照血量、上场耗时与经济价值选门。锁定后只能重找同一门，不靠第几房决定目标。"""
    allowed=[d for d in doors if d.size>0 and d.name in FIGHTS+SERVICES+EVENTS]
    if prior:
        matches=[d for d in allowed if d.name==prior.name]
        # 原位重读只接双轴范围内唯一同名图标。大转镜只用实发方向和实测增益下沿限定候选，
        # 两帧一致与临按图文复核仍由 survey / Route.ready 负责。有同名歧义则重看整面墙。
        near=[d for d in matches if same_marker(d,prior)
              and .65*prior.size<=d.size<=1.55*prior.size]
        if not rotation:
            return near[0] if len(near)==1 else None
        if len(matches)!=1:
            return None
        d=matches[0]
        if near:
            return d
        shift=prior.x-d.x
        if (rotation*shift>0 and abs(shift)<=position.RADIUS+round(abs(rotation)/1.65)
                and abs(marker_y(prior)-marker_y(d))<=position.RADIUS and .65*prior.size<=d.size<=1.55*prior.size):
            return d
        return None
    # 同墙出现明确的独立房标签时先处理这些目标。低血或上一战耗时偏长时降低困难战斗权重。
    weak=slow or (life is not None and life<.59)
    def value(d):
        """数值仅用于排序，同收益优先偏差小且易接近的门。"""
        if d.name in SERVICES or d.name in ('首领','首领战斗','精英','精英战斗','战斗精英'):
            return 110
        # 窃语与秘辛 I 首次实见无伤战斗。未证实额外收益与受击后果，有普通门优先普通。
        if d.name in ('无伤战斗','战斗无尽'):
            return 30 if weak else 53
        if d.name=='战斗困难':
            return 38 if weak else 95
        if d.name in EVENTS:
            return 66 if weak else 58
        return 86 if weak else 79
    return max(allowed,key=lambda d:(value(d),-abs(d.x-aim(d))),default=None)


def aim(door):
    """根据图标所处高度估计偏肩视角的目标。近门 x899 通过，x974 擦边未过。"""
    # 退房寻的是交互点，起步对准 879。远段不能立刻改用普通门的 934，使同一目标左右摆动。
    if door.name=='退房离店':
        return 879
    if door.name in ('商店服务','恢复生命值'):
        return 856+max(0,min(78,round((door.y-246)*.70)))
    # 实测，中距从 x799、865、859、825 起步时漂至左侧 x712~729；
    # x913、933、969 起步的路线在近处 x787~882 穿门。中段先保持右侧余量，
    # y255 到 y150 随实际接近逐步移向近门方向，不让距离档位变化引发左右摇摆。
    # 多次由 x979/1000 贴向左门框。按此前实穿起点 883～955 的中段偏右对准。
    return 840+max(0,min(82,round((door.y-150)*.88)))

def tolerance(door):
    """远处容许小误差，接近图标时收窄到单个门牌宽度以内。"""
    # 近标缩放漂动近 40 像素。让连续巡路做小角修正，避免原地左右往返。
    return 56 if door.y>305 else 58 if door.size>=34 else 45

def forward_limit(door,*,serviced=False):
    """普通门起步、临按、持续跟踪共享同一对准尺度。中距先正常走，近门逐步收窄。"""
    # 商人蓝标与精英红标在正中重合。已离店时从两标分开的实测角度起步，
    # 先经过已办结的交互，再由连续巡路微调。同一上限也用于临按和逐帧跟踪。
    if serviced and door.name in FIGHTS+EVENTS and door.y>=185:
        return 149 if door.y<245 else 119
    # 中距转到 x855、853 时门名完整，再校正 67、69 像素反而被立柱挡住。
    # 确认同一扇门后用随行转向的实际可调范围。119 是已实测的补给后起步范围，小于随动上限 145。
    # 距离变近时连续收窄，临按和持键仍在新图定位，不因 OCR 框宽浮动改换目标。
    base=74 if door.y<214 and door.size>=35 else tolerance(door)
    if door.name not in FIGHTS+EVENTS+SERVICES or door.y<=115:
        return base
    runway=min(119,round(max(32,door.size)*2.1)+position.RADIUS)
    return max(base,round(base+(runway-base)*min(1.,(door.y-115)/125)))


def sidestep(ctx,idx,door,*,retry_back=None):
    """本房实走未接近时，按当前门标和近处卡门记录横移，再读当前墙面。"""
    j=ctx.journal
    move=confirmed_motion(j,idx)
    # 未有后撤或原方向实走的证据就不可能进入常规横移。不要为转镜的每一小段复读整面门牌。
    if not move:
        return False
    prior_name=door.name
    if move['step'] not in ('walk_'+str(idx)+'_'+door.name,'back_'+str(idx)+'_'+door.name):
        # 远处只读到“战斗”，后退让开门扇才读全“无伤战斗”。不能丢掉刚刚卡门的证据。
        # 仅同一次巡路、同房刚后退、当前两帧唯一战斗门且仍在门槛前时沿用。方向按新门标重新计算。
        track=getattr(ctx,'hotel_last_track',None)
        wall=getattr(ctx,'hotel_survey',None)
        previous=j.before_prior
        if not (move is j.prior and move['step']==f'back_{idx}_战斗' and door.name in FIGHTS
                and '战斗' in door.name and previous and previous['step']==f'walk_{idx}_战斗'
                and track and track[:3]==(previous['n'],ctx.focus_epoch,idx) and track[3].name=='战斗'
                and track[5]=='近门穿越后回读' and wall and wall[:2]==(ctx.focus_epoch,idx)
                and len(wall[2])==1 and wall[3]==door and door.y<245 and
                abs(track[3].x-door.x)<=position.RADIUS+2*max(track[3].size,door.size)):
            return False
        prior_name='战斗'
        ctx.log(f'第{idx}房 · 后撤后同一战斗门读全为{door.name}，沿用受阻记录')
    if move['step'].startswith('walk_'):
        stopped=getattr(ctx,'hotel_stationary',None)
        prev=j.before_prior
        if not ((stopped and stopped[:3]==(j.seq,ctx.focus_epoch,idx)) or
                (prev and prev['n']>j.begin and j.prior is move and prev['step']==move['step'])):
            return False
    # 方向、受阻距离与步长都用本轮最新同名门牌，避免用转镜前的横向偏差。
    live=aligned(ctx.diagnostic_frame(),idx,door,position.RADIUS)
    if not live:
        return False
    door=live
    label='back_'+str(idx)+'_'+prior_name
    # 补给门复现：后退 0.65 秒时图标高 35，退 0.78 秒时高 32 且 y170。
    # 重复见到同房同名近门而未穿越，说明原路线受阻，不能退得越远反而越难触发横移。
    from modules.hotel.hotel_city import after_reset
    backs=after_reset(j,idx,label)
    same=len(backs)
    # 为让出贴顶门名而短退后，门已在正前方。先按真实方位重新走，
    # 只有再一次受阻时才横移。第一次为取景后退本身不能证明撞墙。
    backed=(move['step']==label and not (same==1 and backs[0]['result']=='贴顶')
            and door.y<245 and abs(door.x-aim(door))<=202 and
            (same>=2 or door.size>=32 or door.y<143))
    # 补给门后撤后仅距上沿 93 像素，横偏 157，角色仍卡在门扇背面。
    # 已核实后撤且标志仍贴顶时，多容纳一枚图标的宽度。只改变绕障时机，不扩大直走准星。
    # 右侧错开后，x911 y98 高60 连续不变。贴墙状态下门牌依旧可见，
    # 原地重找只会重复前进。优先用本段实走时的零位移，重启后只认相邻两次同门已核回读。
    stopped=getattr(ctx,'hotel_stationary',None)
    stuck=False
    # 分身首局果盘后，战斗标 x899 y363 高32，连续九段疾跑坐标不变。原先只在 y<=263
    # 才绕门，导致桌椅前反复直走。中远处只用本次真实长段停滞证据，不能沿用上次启动的数据。
    mid=door.y>263
    if move['step']=='walk_'+str(idx)+'_'+door.name and abs(door.x-aim(door))<=202:
        if stopped and stopped[:3]==(j.seq,ctx.focus_epoch,idx):
            last=stopped[3]
            # 上一段已有停滞回执。本帧再次独立定位原门，只有图标重合才能借用停滞记录。
            found=aligned(ctx.hotel_last_frame,idx,last,position.RADIUS) if last.name==door.name else None
            stuck=bool(found and same_cluster(door,found.x,found.y-round(found.size*1.1),found.size))
        if not stuck and door.y<=137 and door.size>=31:
            # 连续两段从远门走到贴顶，旧回执都写「仍在选门」，并不表示原地踏步。
            # 本次连续跟踪仍在靠近时，先转正门口。只拿已停滞的段或重启前连续卡门记录判受阻。
            track=getattr(ctx,'hotel_last_track',None)
            tracking=bool(track and track[:3]==(j.seq,ctx.focus_epoch,idx) and track[3].name==door.name)
            prev=j.before_prior
            stuck=bool(not tracking and prev and prev['n']>j.begin and j.prior is move
                       and prev['step']==move['step'] and prev['result']==move['result'])
    if not (backed or stuck):
        return False
    # 门牌有明确方向就按本帧偏差作短步修正。只有确实对正又受阻，才参照之前的绕行方向。
    prefix='side_'+str(idx)+'_'
    issued=after_reset(j,idx,prefix+door.name)
    # 从打开的门扇背面走，近处反复逼近也不会传送，仍沿用本门累计次数限制。
    if len(issued)>=9:
        return False
    old=[r['result'] for r in issued if r['result'] in ('left','right')]
    offset=door.x-aim(door)
    # 贴近时约 0.84 秒横移已能将门牌甩到屏幕边缘。先横移一小段，重新读门。
    off_axis=abs(offset)>tolerance(door)
    if off_axis:
        key='left' if offset<0 else 'right'
    else:
        key='left' if old and old[-1]=='right' else 'right'
    seconds=(.58 if not old else .93) if mid else (.30 if off_axis else .40 if not old else .58)
    # 第二次近门回到准星后横移 0.568 秒，仍贴门框。只对刚才
    # 连续受阻的那笔后撤使用偏轴短步，方向仍由当前门标和临按复认决定。
    if backed and same==2 and move is retry_back and prior_name==door.name:
        seconds=min(seconds,.30)
    # 横移 .40 秒将门标从 889 推到 464，.30 秒从 675 到 1047。
    # 头一次按相对偏差走短段，后续仍以实测门标和同房受阻记录调整，必要时保留原来绕障步长。
    if backed and not old and door.size>=32:
        # 近门标高45时横移0.24秒从1041移至591。大近标按实测位移进一步缩步。
        rate=max(1000,door.size*37) if door.y<135 else 1000
        seconds=round(min(.24,max(.12,(abs(offset)+48)/rate)),3)
    def clear(frame):
        """临按确认本房同一门和方向，已办结的交互不阻挡短移。"""
        current=aligned(frame,idx,door,position.RADIUS)
        if not current or abs(current.x-aim(current))>202:
            return False
        deviation=current.x-aim(current)
        if (abs(deviation)>tolerance(current))!=off_axis or off_axis and (key=='left')!=(deviation<0):
            return False
        from modules.hotel.hotel_motion import interaction,exit_blocked
        if not hotel_pointer.locked(ctx,frame):
            return False
        if interaction(frame):
            return not exit_blocked(ctx,idx,door.name,frame)
        strip=layout.expanded(frame,[(908,519,1313,604)])
        if strip.has('交互','开启','进入','商店','购买','确认','对话','领取','退房离店'):
            return False
        return not strip.safe().blocking_notice()
    ctx.note(f'第{idx}房 · {"途中" if mid else "近门"}受阻，横移重新对准 {key} {seconds}秒')
    short_move(ctx,prefix+door.name,clear,key,seconds,detail=key,pass_existing=True)
    return after_walk(ctx,idx)


def clear_hook(ctx,idx,prior,frame,hooks):
    """只在原门名与紫色钩索竖直重叠时向侧面让开视线。横移后重新定位，不按 F 或向旧标前进。"""
    from modules.hotel.hotel_city import after_reset
    from modules.hotel.hotel_motion import interaction
    j=ctx.journal
    key=f'side_{idx}_{prior.name}'
    # 补给商店门名清晰，钩索正盖住天平。已办结的本房商人不能当出口。
    shop=prior.name=='补给商店'
    if ((not shop and prior.name not in FIGHTS) or j.pending or after_reset(j,idx,key)
            or not exits(ctx,idx,(prior,))):
        return False
    def pair(page):
        # 钩索文字在战斗门名上方约100像素。转镜后二者仍重叠，标高在15至42之间跳变。
        hook=[t for t in page.labels if t.bounds and '钩索' in t.text and readable(t.confidence)]
        names=[t for t in page.labels if t.bounds and normalize_name(t.text)==prior.name and readable(t.confidence)]
        # 补给和商店可以是短称，钩索遮标时另需当前全名唯一；同样核对临按新图。
        if shop and (len(names)!=1 or layout.word(names[0].text)!=prior.name):
            return None
        aligned=[(a,b) for a in hook for b in names if abs(a.x-b.x)<=position.RADIUS+max(12,prior.size)
                 and 48<=b.y-a.y<=156 and abs(b.y-prior.y)<=position.RADIUS+prior.size]
        return aligned[0] if len(aligned)==1 else None
    target=pair(hooks)
    if not target:
        return False
    hook,title=target
    region=layout.clip(frame,(round(title.x)-172,round(hook.y)-52,
                                             round(title.x)+172,round(title.y)+60))
    # 镜头向右平移时近处钩索向左移动更多，借视差分开标志。
    direction='right' if hook.x<=title.x else 'left'
    def available(f):
        if not hotel_pointer.locked(ctx,f) or interaction(f):
            return False
        site=exit_status(f,numbers=False)
        if not site or site[0]!=idx:
            return False
        live=pair(layout.expanded(f,[region]))
        return bool(live and position.near(live[1].x,live[1].y,title.x,title.y)
                    and position.near(live[0].x,live[0].y,hook.x,hook.y))
    if not hotel_pointer.locked(ctx,frame) or interaction(frame):
        return False
    ctx.note(f'第{idx}房 · 钩索挡住{prior.name}门标，向{direction}短移让出视线')
    short_move(ctx,key,available,direction,.32,detail=direction)
    after_walk(ctx,idx)
    return True


def prompt_turn(ctx,idx,door,attempt):
    """弱键帽只负责松键。同房已核回、门仍在且未见真正的交互时，小角转开背景后重选。"""
    from modules.hotel.hotel_pages import intercept
    j=ctx.journal
    ctx.check()
    frame=ctx.diagnostic_frame()
    intercept(ctx,frame)
    if (j.pending or not j.active or not hotel_pointer.locked(ctx,frame)
            or door is not None and not aligned(frame,idx,door,position.RADIUS)):
        return None
    # 真 F、同排文字或收费提示均保留给业务分流，不能从疑似背景直接取得行走许可。
    panel=layout.expanded(frame,[(891,530,1354,602)])
    if (panel.blocking_notice() or panel.has('确认','领取','消耗','支付','购买','是否','兑换')
            or layout.offset(frame,'交互') is not None or layout.offset(frame,'交互名') is not None):
        return None
    # 沿用原门牌未发纠偏的约 40 像素视角试探。只取实际已转量，下一轮仍须双帧重定位。
    return rotate(ctx,idx,435 if attempt==1 else -870)


def _repeat_near(j,first,current):
    """本次巡路两次近门仍在原房，中间恰好按同门后撤、横移且都确认。只调步长。"""
    if not first or not current or first['step']!=current['step']:
        return False
    suffix=current['step'].split('_',1)[1]
    between=[r for r in j.history[first['n']:current['n']-1] if r['state'] in ('确认','观察','插入发出')]
    return (len(between)==2 and between[0]['step']=='back_'+suffix and between[1]['step']=='side_'+suffix
            and all(r['state']=='确认' and r['result']==current['result'] for r in between))


def advance(ctx,first=None):
    """以门名、图标、任务提示及房号逐步进门，换房或失焦后作废本轮跟踪。"""
    j=ctx.journal
    insist(j.active,'没有已登记的进度')
    if j.pending and j.pending.startswith('walk_'):
        origin=int(j.pending.split('_')[1])
        if after_walk(ctx,origin)!=origin:
            return
    idx=None
    prior=None
    # 每次转镜量到实际位移。角度方向翻转时下调增益，避免贴门转得越来越多。
    applied=0
    same=0
    walked=False
    unmasked=False
    prompt_turns=0
    previous_near=retry_back=None
    epoch=ctx.focus_epoch
    for attempt in range(21):
        ctx.check()
        insist(ctx.focus_epoch==epoch,'失焦后重新定位')
        # 上沿丢标时，同一次 W 内已留穿越窗口。松手后只复认后继，不能再无标追加前进。
        # 整面墙已在定位入口做过连续两次识别。第一步可直接用它规划，按下时仍取新帧。
        # 已做过小角修正但门名未复现时尽快交回同房寻标，避免在原地反复猜同一行小字。
        try:
            status,doors=first or survey(ctx,locating=1.25 if walked or applied else 5,
                                         locked=prior,rotation=applied if not walked else 0,walked=walked)
        except RuntimeError as err:
            # 远处蓝天平每次转到中央后小字消失。只在原地、原房、刚转过的唯一目标上
            # 小幅反向让出中心约 40 像素。仍按完整门名和两帧定位，不能凭转过的角度开始行走。
            if (type(err) is not RuntimeError or str(err) not in ('需要重新寻找门牌','同墙门牌位置变化，需重新取证')
                    or unmasked or walked or not prior or not applied or j.pending or epoch!=ctx.focus_epoch):
                raise
            from modules.hotel.hotel_session import report
            report(ctx,err,code='read')
            fresh=ctx.diagnostic_frame()
            state=exit_status(fresh,numbers=False)
            if not state or state[0]!=idx:
                raise
            # 视角从左侧传回时，紫色钩索标记可能正好浮在门牌上。只把它当作转镜线索，
            # 不按钩索、不朝旧门直走。让开后由同墙新帧找回同名目标。
            y0=marker_y(prior)
            band=layout.clip(fresh,(min(prior.x,aim(prior))-220,y0-174,
                                    max(prior.x,aim(prior))+220,y0+125))
            hooks=layout.expanded(fresh,[band])
            covered=any('钩索' in t.text and readable(t.confidence) for t in hooks.labels)
            if covered and clear_hook(ctx,idx,prior,fresh,hooks):
                return
            if covered and (prior.x-aim(prior))*applied>0 and prior.y<275 and abs(applied)>=1000:
                # 原标在右，转镜后原位置被柱子和钩索同时遮住。继续大幅转动只会让门更深地藏在柱后。
                # 向刚才看清的方向小退半段，下一步仍以新图的门名为准。
                turn=-round(applied*.58)
                ctx.log('近墙门标受挡 · 向刚才可见侧回看'+prior.name)
            elif covered and (prior.x-aim(prior))*applied>0:
                extra=round(abs(prior.x-aim(prior))*10.7)-abs(applied)
                turn=min(1650,max(540,extra))*(1 if applied>0 else -1)
                ctx.log('门标与钩索重叠 · 沿原转向让开再读'+prior.name)
            elif abs(applied)>=540:
                ctx.log('原地转正后丢标 · 先小幅回看'+prior.name)
                # 转正后恰好被头部覆盖，435 实测仍遮住首领门。按原段比例撤回，须重新复认门名才走。
                reverse=(min(945,max(435,round(abs(applied)*.55))) if prior.y>=280
                         else min(930,max(260,abs(applied)//3)))
                turn=-reverse if applied>0 else reverse
            else:
                raise
            unmasked=True
            applied+=rotate(ctx,idx,turn)
            try:
                status,doors=survey(ctx,locating=1.15,locked=prior,rotation=applied)
            except RuntimeError as retry:
                # 角色先挡字，二次让镜后才看清“补给商店”与钩索。只补查本次目标，不再转第二轮。
                if (type(retry) is not RuntimeError or str(retry) not in ('需要重新寻找门牌','同墙门牌位置变化，需重新取证')
                        or prior.name!='补给商店' or j.pending or epoch!=ctx.focus_epoch):
                    raise
                report(ctx,retry,code='read')
                ctx.check()
                fresh=ctx.diagnostic_frame()
                state=exit_status(fresh,numbers=False)
                if (state and state[0]==idx and ctx.focus_epoch==epoch and not ctx.focus_pending.is_set()
                        and clear_hook(ctx,idx,prior,fresh,layout.expanded(fresh,[band]))):
                    return
                raise
        first=None
        check_door_room(ctx,status[0],idx)
        idx=idx or status[0]
        insist(1<=idx<99,'房号已发生变化')
        recent=getattr(ctx,'hotel_survey',None)
        if recent and recent[:2]==(epoch,idx) and recent[2] is doors and (not prior or recent[4]):
            # 本次双帧复读已用当帧生命和上场耗时选出目标。不能重新取一帧后改选未复核的门。
            door=recent[3]
        else:
            life=combat_hp(ctx.diagnostic_frame()) if prior is None else None
            door=pick(idx,exits(ctx,idx,doors),prior,life=life,slow=getattr(ctx,'hotel_slow',False),
                      rotation=applied if not walked else 0)
        if not door and prior and not walked:
            from modules.recovery import incidents
            incidents.signal(ctx,'read',frame=ctx.hotel_last_frame,target_valid=False)
            rotate(ctx,idx,-1050 if prior.x<aim(prior) else 1050)
            prior=None
            continue
        insist(door,'未能复认选中的门牌，未移动')
        # 转镜本身不改变上一笔后撤的状态。重新转正后仍允许按已核实的受阻记录横移一次。
        moved=sidestep(ctx,idx,door,retry_back=retry_back)
        if moved:
            if moved!=idx:
                return
            same=0
            unmasked=False
            first=locate_wall(ctx)
            if first is None or first[0][0]!=idx:
                return
            prior=None
            applied=0
            walked=False
            continue
        if prior and walked:
            stopped=getattr(ctx,'hotel_stationary',None)
            # prior 已是上一段的终点。与它重合只说明松键后站稳，不能证明该段没有向门靠近。
            same=same+1 if (stopped and stopped[:3]==(j.seq,epoch,idx) and stopped[3].name==door.name) else 0
            insist(same<2,'连续两段没有靠近，需要重新确定标志')
        # 首房实测水平 -245 使门牌向右移动 25 像素。近处跟随像素差，转向有上限。
        # 初次双帧文字已核实，随后同房局部复读会只返回坐标。保留该目标本次原始图形，不学习邻门。
        if (recent and recent[:2]==(epoch,idx) and recent[2] is doors and recent[3]==door
                and recent[3].stamp is not None):
            # 已再次核准同一门的坐标和名称。用本轮近标字形，避免保留远处的缩放误差。
            door=recent[3]
        elif prior and prior.name==door.name and door.stamp is None and not walked:
            door=replace(door,stamp=prior.stamp)
        previous,prior=prior,door
        offset=door.x-aim(door)
        # 看护不在持键中转镜。若刚因同侧漂移收步，先按新位置修方向，不能用原起步宽度反复按 W。
        track=getattr(ctx,'hotel_last_track',None)
        correcting=bool(track and track[:3]==(j.seq,epoch,idx) and track[3].name==door.name
                        and track[5]=='偏差较大需重定位')
        serviced=getattr(ctx,'hotel_supplied',None)==(j.rounds,idx)
        # 上次已确实偏出时先转一次。已经转过并取回同一门就交给随行微调，不再套上次偏出的窄线。
        threshold=forward_limit(door,serviced=serviced)
        if correcting and not applied and not unmasked:
            threshold=min(threshold,tolerance(door))
        # 补给后，已认到右侧的门却直接起步，途中均需停车再转。
        # 首次偏右按门宽先收一次方向，保留原来的宽起步范围。若商人仍挡门不做第二次预调。
        cruise=(j.begin,idx,epoch,door.name)
        if (serviced and not walked and not correcting and door.name in FIGHTS+EVENTS
                and door.y>=185 and max(24,door.size*.82)<offset<=threshold
                and getattr(ctx,'hotel_cruise_turn',None)!=cruise):
            ctx.hotel_cruise_turn=cruise
            # 近五次向右转的画面响应均不同，先用偏差做小转，实际发出量及新图决定余下路线。
            applied=rotate(ctx,idx,round((offset+min(38,door.size))*6),door)
            ctx.log(f'第{idx}房 · 离柜先顺向转正 {door.name} · 门标 {door.x},{door.y} · 角量 {applied}')
            continue
        if abs(offset)>threshold:
            from modules.hotel.hotel_motion import pan_amount
            delta=pan_amount(door.x,aim(door))
            measured=False
            if previous and applied and previous.name==door.name and not walked:
                shift=previous.x-door.x
                # 只对同一近门、纵坐标几乎未动且已完整读过两次的测量，使用 8 像素响应下限。
                minimum=8 if door.size>=32 and abs(door.y-previous.y)<5 and abs(applied)>=128 else 16
                if (shift*applied>0 and abs(shift)>=minimum and .73<=door.size/previous.size<=1.32
                        and abs(door.y-previous.y)<54):
                    measured=True
                    gain=min(12.,max(1.65,abs(applied/shift)))
                    delta=round(offset*gain*(.70 if offset*applied<0 else .93))
                elif abs(offset)<210:
                    delta=round(.70*delta)
            applied=rotate(ctx,idx,delta,door,measured=measured)
            walked=False
            continue
        ctx.note('第'+str(idx)+'房 · 步行前往'+door.name+'门')
        applied=0
        n,tracked=walk(ctx,idx,door)
        if n!=idx:
            return
        track=getattr(ctx,'hotel_last_track',None)
        if (track and track[:3]==(j.seq,epoch,idx) and track[5]=='交互提示亮起'
                and prompt_turns<2 and not j.pending):
            prompt_turns+=1
            shifted=prompt_turn(ctx,idx,tracked,prompt_turns)
            if shifted:
                prior,applied,walked=tracked,shifted,False
                continue
        # 中距挡住时门牌一直可见，不会触发近门后退。三段实走都没接近、两次换边无效后，
        # 先让原生菜单路径核对是否可脱困。单纯丢字、目标改变和实际换房都不会走这里。
        stalled=getattr(ctx,'hotel_blockage',None)
        if stalled and stalled[2]>=3 and stalled[3]>=2:
            from modules.hotel.hotel_city import blocked_door,pause_wall
            if blocked_door(j,idx,ctx) and pause_wall(ctx,idx):
                return
        # y178 丢标后，旧代码先做三轮整墙搜索才想起回退。上一段已校验原房
        # 并完成近门的延迟观察，可直接检查「同目标消失」；标志尚在就留给跟踪器，不按后退。
        track=getattr(ctx,'hotel_last_track',None)
        if (track and track[:3]==(j.seq,epoch,idx)
                and (track[6] or tracked.y<=217 and tracked.size>=29)
                and track[5] in ('门牌丢失','近门穿越后回读','偏差较大需重定位','本段时限')):
            # 走到 (857,144) 时本段计时届满，原房上沿仍有门名 x806。
            # 先就地看上沿，再决定是否需要让位，避免先走完整墙超时再退回同一扇门。
            move=confirmed_motion(j,idx)
            top=ctx.diagnostic_frame()
            # clear_top 已在这张图上取唯一同名门，外层不再预查一遍上沿。
            moved=clear_top(ctx,idx,top,move)
            if moved is None and track[5]!='本段时限':
                # 仅记录本次连续巡路内的普通让位。贴顶、失焦或换房不继承这段证据。
                near=move if track[5]=='近门穿越后回读' and move is j.prior else None
                retry=_repeat_near(j,previous_near,near)
                moved=retreat_once(ctx,move,repeat_near=retry)
                previous_near=near if moved==idx else None
                retry_back=j.prior if retry and moved==idx else None
            if moved is not None:
                if moved!=idx:
                    return
                first=locate_wall(ctx)
                if not first or first[0][0]!=idx:
                    return
                prior=None
                applied=same=0
                walked=False
                continue
        # 近标从上沿移出时，参考同次前进中最后观测到的已对准门牌，不用远处的起始坐标。
        if track and track[:3]==(j.seq,epoch,idx) and track[4] and tracked.name==door.name:
            prior=tracked
        # 末标已退出正前方时不能按起始的准心位置继续直走。转下一帧按实际标志纠偏。
        walked=True
    insist(False,'走近门牌已达到本次步数上限')

def retreat_once(ctx,move,*,repeat_near=False):
    """只在本次实走有近标、确认未换房且目标确已消失时后退一次。返回实读房号或未移动的空值。"""
    from modules.hotel.hotel_motion import exit_blocked
    j=ctx.journal
    if not move or not move['step'].startswith('walk_'):
        return None
    _,number,label=move['step'].split('_',2)
    idx=int(number)
    track=getattr(ctx,'hotel_last_track',None)
    if (label not in FIGHTS+SERVICES+EVENTS or not track or track[:3]!=(move['n'],ctx.focus_epoch,idx)
            or track[3].name!=label or track[4]<3 or (track[3].y>275 and not track[6]) or track[3].size<23
            or track[5] in ('交互提示亮起','锁鼠或可操作状态变化')):
        return None
    key=f'back_{idx}_{label}'
    # 沿用原门口最多四次纠偏的限额。按本局同房同门已发记录累计，重进分派不能多退。
    from modules.hotel.hotel_city import after_reset
    repeats=len(after_reset(j,idx,key))
    if repeats>=4:
        return None
    # 只在第一次判路时查整墙。退半步前重复跑整墙识字，一轮需 6 秒，临按每次过期。
    # 人物静止且同一房任务栏没变时核对局部和交互即可，换房/切页交还分流。
    from modules.hotel.hotel_motion import strokes,same_hud
    anchor=None
    def allowed(frame):
        nonlocal anchor
        if ctx.focus_epoch!=track[1] or exit_blocked(ctx,idx,label,frame) or not hotel_pointer.locked(ctx,frame):
            return False
        if anchor is not None and same_hud(frame,anchor,stationary=True):
            return combat_tool.clear(frame)
        state=exit_status(frame,numbers=False)
        if not state or state[0]!=idx or any(d.name==label for d in scan(frame)):
            return False
        anchor=strokes(frame)
        return True
    if not stable(ctx,lambda f:True if allowed(f) else None,seconds=.72,probe=True,frames=1):
        return None
    ctx.note(f'未过门 · 后退重找{label}标志 {repeats+1}/4')
    # 两次 0.65 秒均回到原门。已核同门退让、横移后又贴门，
    # 第二次即采用原有第三次的 0.78 秒。首退与未形成连续回执的分支不变。
    seconds=.78 if repeats>=2 else .65
    if repeats==1 and repeat_near:
        seconds=.78
        ctx.log(f'第{idx}房 · {label}门后撤横移再受阻，第二次让位采用{seconds}秒')
    short_move(ctx,key,allowed,'backward',seconds,pass_existing=True)
    return after_walk(ctx,idx)

def reacquire(ctx):
    """先核已发步行，再按真实近标决定是否后退。恢复函数与整面搜索互不递归。"""
    j=ctx.journal
    if j.pending:
        insist(j.active and j.pending.startswith(('walk_','back_','side_')) and j.pending_send,
               '未结动作不能作移动恢复')
        origin=int(j.pending.split('_')[1])
        if after_walk(ctx,origin)!=origin:
            return
    move=confirmed_motion(j)
    insist(move,'缺少本轮同房确认的门牌')
    return locate_wall(ctx)
