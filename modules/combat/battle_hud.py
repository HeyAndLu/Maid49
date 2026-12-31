"""战斗状态条与换人读数。输入已标准化的同一战斗帧，不发键鼠也不记录姓名。"""
from functools import lru_cache
import re

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont
from modules.control.vision import position, vision


# 1080p 轮盘的四个头像位置固定。进本和换人实测只有当前操作的角色没有数字。
BADGES=((183,829),(107,938),(210,1012),(284,910))
# 扫光时数字 4 的匹配分有 .604、.625、.628，邻位和暗键框都清楚。
# 四个槽的初筛、重定位和临按共用阈值。低分弱字仍只能辅助定位，不能独自允许出招。
BADGE_MATCH=.60
BADGE_WEAK=.49
# 143 张实机小图里有 22 张处于轮盘整体右移的动画帧。四像素平移覆盖这批键帽的中心偏差。
SHIFTED_BADGES=tuple((x+4,y) for x,y in BADGES)


@lru_cache(maxsize=1)
def digits():
    """由系统衬线体绘制 1 至 4 的四张小字形，只缓存数字，不复制游戏头像。"""
    try:
        font=ImageFont.truetype("cambriab.ttf",18)
    except OSError:
        font=ImageFont.truetype("timesbd.ttf",18)
    bank=[]
    for i in range(1,5):
        tile=Image.new("L",(25,25),27)
        ImageDraw.Draw(tile).text((12,12),str(i),fill=185,font=font,anchor="mm")
        # 约 13 像素高的数字，留两行边距并模仿抗锯齿，容许两像素上下浮动。
        bank.append(cv2.GaussianBlur(np.asarray(tile)[5:21,6:19],(3,3),.65))
    return tuple(bank)


@lru_cache(maxsize=1)
def _badge_fonts():
    """真实轮盘浅金字有轻微倾斜。倾角 7 至 14 度命中较稳，同时保留正字。"""
    rotate=cv2.getRotationMatrix2D((6,7.5),9,1.)
    return tuple((glyph,cv2.warpAffine(glyph,rotate,(13,16),borderValue=27)) for glyph in digits())


def _badge_scores(area,forms):
    """同一数字的两个方向合并到同一票，其他数字仍独立竞争。"""
    a,b=forms
    return cv2.max(cv2.matchTemplate(area,a,cv2.TM_CCOEFF_NORMED),
                   cv2.matchTemplate(area,b,cv2.TM_CCOEFF_NORMED))


def _badge_tile(frame,x,y):
    # 13×16 数字必须完整。多余留白可以靠边裁掉，绝不伸入遮号区。
    return cv2.cvtColor(frame[max(0,y-10):min(1035,y+10),max(0,x-9):x+10],cv2.COLOR_BGR2GRAY)


def badge(frame,x,y):
    """读取黑底浅金数字，分数接近时保持未知。"""
    if not _visible_wheel(((x,y),)):
        return None
    patch=_badge_tile(frame,x,y)
    if np.count_nonzero(patch<64)<65 or patch.std()<18:
        return None
    matches=[float(_badge_scores(patch,forms).max()) for forms in _badge_fonts()]
    ordered=np.argsort(matches)
    first,second=ordered[-1],ordered[-2]
    # 两帧实拍三键分数 0.78 至 0.85，最相似的 1 / 4 差约 0.08。
    return int(first)+1 if matches[first]>BADGE_MATCH and matches[first]-matches[second]>.045 else None


def _badge_search(frame,planes):
    """四个键帽共用位移。优先三枚清晰编号，缺一枚时只允许原有的同槽扫光弱字补证。"""
    radius=position.RADIUS
    votes=np.zeros((radius*2+1,radius*2+1),np.uint8)
    supported=np.zeros_like(votes)
    strength=np.zeros(votes.shape,np.float32)
    for (x,y),forms in zip(BADGES,_badge_fonts()):
        h,w=forms[0].shape
        box=(x-w//2,y-h//2,x-w//2+w,y-h//2+h)
        l,t,r,b=position.expand(box)
        # 键位在左下角，决不搜索或读取账号区。相邻键帽可落入查找区，不能独自决定在场人选。
        area=cv2.cvtColor(frame[t:min(b,1035),l:r],cv2.COLOR_BGR2GRAY)
        scores=_badge_scores(area,forms)
        planes.append((scores,l,t,w,h))
        # 与 badge 的 19×20 字形窗口相同。只合并同一数字的局部峰值，不移动单个槽位。
        hits=cv2.dilate((scores>BADGE_MATCH).astype(np.uint8),np.ones((5,7),np.uint8))
        a,c=l-box[0]+radius,t-box[1]+radius
        region=np.s_[c:c+hits.shape[0],a:a+hits.shape[1]]
        votes[region]+=hits
        strength[region]+=np.maximum(scores,0.)
        weak=cv2.dilate((scores>=BADGE_WEAK).astype(np.uint8),np.ones((5,7),np.uint8))
        supported[c:c+hits.shape[0],a:a+hits.shape[1]]+=weak
    possible=votes>=3
    if not possible.any():
        possible=(votes>=2)&(supported>=3)
    groups=cv2.connectedComponentsWithStats(possible.astype(np.uint8))[2][1:]
    if len(groups)!=1:
        return None
    # 膨胀后的峰在端点会被裁去一半。按原字形得分选择共同位移，不用残缺区域框心。
    strength[~possible]=-1.
    _,_,_,(u,v)=cv2.minMaxLoc(strength)
    dx,dy=u-radius,v-radius
    centers=tuple((x+dx,y+dy) for x,y in BADGES)
    return (dx,dy) if _visible_wheel(centers) else None


def _visible_wheel(centers):
    # _wheel 暗底取样需要 14×16，已完整包含四张 13×16 字模。
    return all(7<=x<=1913 and 8<=y<=1027 for x,y in centers)


def _animated_wheel(frame,planes):
    """扫光和震屏时三个槽可向不同方向小幅摆动。只认本帧独立读清的三枚编号。

    每槽沿全局容差搜索，位置取三个字形位移的中位数供测液位和头像。
    字宽和字高只用于区分同一轮盘与邻近提示，不能把四枚可见编号猜成在场槽。
    """
    hits=[]
    for i,(scores,l,t,w,h) in enumerate(planes):
        _,score,_,(u,v)=cv2.minMaxLoc(scores)
        if score<=BADGE_MATCH:
            continue
        a,b=u+l+w//2,v+t+h//2
        x,y=BADGES[i]
        if not position.near(a,b,x,y) or badge(frame,a,b)!=i+1:
            continue
        hits.append((i,a-x,b-y))
    if len(hits)!=3:
        return None
    dx=sorted(a for _,a,_ in hits)[1]
    dy=sorted(b for _,_,b in hits)[1]
    centers=tuple((x+dx,y+dy) for x,y in BADGES)
    if not _visible_wheel(centers):
        return None
    values=[None]*4
    for i,a,b in hits:
        h,w=digits()[i].shape
        if abs(a-dx)>w or abs(b-dy)>h:
            return None
        values[i]=i+1
    missing=values.index(None)
    if badge(frame,*centers[missing]) is not None:
        return None
    return missing+1,(dx,dy),tuple(values)


def read_wheel(frame,previous=None):
    """同帧只识别一次，返回在场位、实际偏移及四个真实编号。弱字推定不能授权该槽出招。"""
    tried=dict.fromkeys((previous,(0,0),(4,0)))
    def at(offset):
        dx,dy=offset
        centers=tuple((x+dx,y+dy) for x,y in BADGES)
        if not _visible_wheel(centers):
            return None
        seen=tuple(badge(frame,x,y) for x,y in centers)
        slot=_wheel(frame,centers,seen,allow_dim=True)
        if slot:
            return slot,offset,seen
    for offset in tried:
        if offset is not None and position.near(*offset,0,0):
            result=at(offset)
            if result:
                return result
    planes=[]
    offset=_badge_search(frame,planes)
    if offset is not None and offset not in tried:
        result=at(offset)
        if result:
            return result
    return _animated_wheel(frame,planes) or (None,None,(None,)*4)


def wheel(frame,previous=None):
    """普通战斗继续沿用原来的两个返回值。"""
    return read_wheel(frame,previous)[:2]


def active(frame):
    """兼容只需在场槽号的入口。"""
    return wheel(frame)[0]


def _wheel(frame,centers,seen,*,allow_dim):
    """在一套实测键帽坐标确认在场槽号。仅无歧义的浅色空位允许一枚扫光弱字。"""
    # 先认同一轮盘中三枚独立黑底编号。深发角色的在场头像会带入约 64～71 个暗点，
    # 不能用浅发角色的亮度作为所有在场角色的必要条件。原有三枚键帽实测 160～187 个暗点。
    counts=[int(np.count_nonzero(frame[y-8:y+8,x-7:x+7].min(2)<67)) for x,y in centers]
    keys=[i for i,k in enumerate(counts) if k>90]
    if len(keys)!=3 or min(counts[i] for i in keys)-min(counts)<36:
        # 协战扫光使键帽明暗失去区分。三个同位编号均实读且剩下一槽无编号时，
        # 由这套互补的实测编号确定在场位。位置共用同一偏移，不用旧帧猜槽，也不放宽弱字。
        if seen.count(None)==1 and all(n is None or n==i+1 for i,n in enumerate(seen)):
            return seen.index(None)+1
        return None
    missing=next(i for i in range(4) if i not in keys)
    if counts[missing]>=38:
        # 深色头像不能含可辨数字，且另外三个必须与各自真实槽号完全相符，不能接受弱编号。
        if seen[missing] is not None:
            return None
        return missing+1 if all(seen[i]==i+1 for i in keys) else None
    good=0
    for i,(x,y) in enumerate(centers):
        if i==missing:
            continue
        number=seen[i]
        if number==i+1:
            good+=1
        elif number is not None or not allow_dim:
            return None
        else:
            # 冷却扫光可能压低一个数字。只补认本槽对应的字形，另两枚序号仍须独立匹配。
            gray=_badge_tile(frame,x,y)
            if _badge_scores(gray,_badge_fonts()[i]).max()<BADGE_WEAK:
                return None
    return missing+1 if good>=2 else None


def _length(frame,top,bottom,left,right,*,cutoff,margin,gap):
    """由连续亮列和上缘反差测条长。容许少量文字缝隙，拒绝整屏闪白与散乱片段。"""
    roi=frame[top:bottom,left:right].min(2)
    above=frame[top-margin:top-margin+2,left:right].min(2).mean(0)
    ink=(roi>=cutoff).sum(0)>=(bottom-top)//2
    # 既要亮，也要位于实际横条而非过曝背景中。条内文字允许遮住最多 gap 像素。
    ink &= (roi.mean(0)-above)>25
    joined=cv2.morphologyEx(ink.astype(np.uint8)[None,:],cv2.MORPH_CLOSE,np.ones((1,gap|1),np.uint8))[0]
    dark=np.flatnonzero(joined==0)
    run=int(dark[0]) if dark.size else len(joined)
    if run<5 or ink[:run].mean()<.64 or ink[run:].sum()>max(38,len(ink)*.14):
        return None
    return run/len(joined)


PLAYER=(788,1001,1132,1011)
ENEMY=(672,75,1248,83)
STAGGER=(681,94,1239,98)
ENERGY=(799,980,1121,986)
RESOURCE=(813,980,1121,987)
HOLD=((1177,955,1224,975),(1177,959,1223,976))
HP_TEXT=(878,990,1042,1020)
HP_PATTERN=r"[0-9]{1,6}/[1-9][0-9]{1,5}"


def _stripes(frame,box,mask,minimum):
    """只搜索实际横条的起点与中线。矩形和其上缘对比区须完整，静态亮点不构成新条。"""
    left,top,right,bottom=box
    l,t,r,b=position.expand(box)
    height=bottom-top
    # 先用横向开运算排除数字和散点，再连接条内的小字缝隙。最终长度一律回原图测量。
    # 奇数核保持中心不偏移，避免把正好位于 +150 的起点推到搜索域外。
    # 偶数下界取紧邻的小奇数去噪，实际宽度仍在下面按 minimum 核实。
    filtered=cv2.morphologyEx(mask.astype(np.uint8),cv2.MORPH_OPEN,np.ones((1,(minimum-1)|1),np.uint8))
    filtered=cv2.morphologyEx(filtered,cv2.MORPH_CLOSE,np.ones((1,height|1),np.uint8))
    for x,y,w,h,size in cv2.connectedComponentsWithStats(filtered)[2][1:]:
        if not (max(2,height//3)<=h<=height*2 and minimum<=w<=right-left+height
                and size>=w*max(2,height//3)):
            continue
        dx=int(l+x-left)
        dy=max(-position.RADIUS,min(position.RADIUS,int(t+y+h//2-(top+bottom)//2)))
        # 扫光可把色带外缘推到搜索框边缘。中心对齐后，至少仍有半条高度落在真实栏内。
        if (position.shift(box,dx,dy) and
                min(t+y+h,bottom+dy)-max(t+y,top+dy)>=min(h,(height+1)//2)):
            yield dx,dy


def _gold(frame,box):
    l,t,r,b=box
    pixels=frame[t:b,l:r]
    return np.count_nonzero((pixels[:,:,2]>186)&(cv2.subtract(pixels[:,:,2],pixels[:,:,0])>48))>72


def _life_digits(frame,dx,dy):
    """生命数字高出血条上缘，在同一栏里查实际笔画；背景明暗变化本身不能证明归属。"""
    # 归属只用血条上方的数字笔画，框底留白出屏不影响整条。
    l,t,r,b=HP_TEXT
    l,t,r,b=l+dx,t+dy,r+dx,min(frame.shape[0],b+dy)
    if not (0<=l<r<=frame.shape[1] and 0<=t<PLAYER[1]+dy<=b):
        return False
    tile=frame[t:b,l:r]
    ink=tile.min(2)
    edges=cv2.subtract(ink,cv2.GaussianBlur(ink,(7,7),1.8))
    above=PLAYER[1]+dy-t
    return np.count_nonzero(((ink[:above]>155)&(edges[:above]>22)).any(0))>=5


def _belongs(frame,box,dx,dy):
    """原位和扩区共用同一组归属证据。相交区域内不能由单根白条推断角色资源或击破。"""
    if box==PLAYER:
        return _life_digits(frame,dx,dy)
    if box==ENEMY:
        # 独立工具不凭任意短亮边认首领。血条上方应有跨中线的首领名笔画。
        # 名字的取景留白可出屏，仍需血条上方、跨中线的真实笔画。
        a,c,u,v=880+dx,max(0,22+dy),1040+dx,68+dy
        if v<=c:
            return False
        tile=cv2.cvtColor(frame[c:v,a:u],cv2.COLOR_BGR2GRAY)
        strokes=cv2.subtract(tile,cv2.GaussianBlur(tile,(7,7),1.8))>22
        return min(strokes[:,:80].sum(),strokes[:,80:].sum())>=12
    if box==STAGGER:
        parent=position.shift(ENEMY,dx,dy)
        if not parent or parent[1]<6:
            return False
        a,c,u,v=parent
        return (_length(frame,c,v,a,u,cutoff=152,margin=6,gap=8) is not None
                and _belongs(frame,ENEMY,dx,dy))
    if box==ENERGY:
        # 资源下方相隔 21 像素应另有同移的生命栏及数字，金盾只证明栏位，不拿来估算血量。
        parent=position.shift(PLAYER,dx,dy)
        if not parent or not _life_digits(frame,dx,dy):
            return False
        a,c,u,v=parent
        return _gold(frame,parent) or _length(frame,c,v,a,u,cutoff=134,margin=6,gap=13) is not None
    return False


def _progress(frame,top,bottom,left,right,*,cutoff,margin,gap):
    """快读与重定位都核实条的起点、长度和栏位。只处理局部像素，不在每个候选上读字。"""
    box=(left,top,right,bottom)
    def measure(dx,dy):
        actual=position.shift(box,dx,dy)
        if not actual:
            return None
        x,y,r,b=actual
        if y<margin or box==PLAYER and _gold(frame,actual):
            return None
        value=_length(frame,y,b,x,r,cutoff=cutoff,margin=margin,gap=gap)
        if value is None:
            return None
        # 左侧仍在延伸时可能量到截断的条。满资源右侧也不能延续到更宽的生命条末端。
        sides=((x-gap,x),(r,r+gap)) if box==ENERGY and value>=.985 else ((x-gap,x),)
        for lo,hi in sides:
            edge=frame[y:b,lo:hi].min(2)
            if np.count_nonzero((edge>=cutoff).sum(0)>=(b-y)//2)>=gap*.65:
                return None
        return value if _belongs(frame,box,dx,dy) else None
    value=measure(0,0)
    if value is not None:
        return value
    l,t,r,b=position.expand(box)
    mask=frame[t:b,l:r].min(2)>=cutoff
    candidates=[]
    # 与 _length 的最短可测长度一致。gap 是条内文字缝宽，不能用来排除移动后的残血。
    for dx,dy in _stripes(frame,box,mask,5):
        value=measure(dx,dy)
        if value is None:
            continue
        candidates.append(value)
        if len(candidates)>1:
            return None
    return candidates[0] if candidates else None


def enemy_hp(frame):
    """独立入口和副本都按连续白列读取首领血条。它只证明有血量，不能证明胜利。"""
    value=_progress(frame,75,83,672,1248,cutoff=152,margin=6,gap=8)
    return round(value*576) if value is not None else None


def player_hp(frame):
    """白条估算当前角色生命。金色护盾和重叠候选交给数字核对。"""
    return _progress(frame,1001,1011,788,1132,cutoff=134,margin=6,gap=13)


def numbers(frame,*,require_bounds=False):
    """仅在白条缺失时读数。耗血技能额外定位完整分子和分母，缺位、冲突或越界都返回未知。"""
    # 扩大取景后细数字占比很低，整片方差和隔三列采样都可能错过清楚的笔画。
    # 只用可见明暗反差唤起数字识别。完整格式和多个取景仍由 local_value 独立核准。
    l,t,r,b=vision.text_area(HP_TEXT)
    ink=frame[t:b,l:r].min(2)
    if int(ink.max())-int(ink.min())<30:
        return None
    # 两个取景都留足六位当前值、斜杠及六位上限，局部回退由公共接口按实测字框复读。
    value=vision.local_value(frame,(HP_TEXT,(886,992,1034,1019)),HP_PATTERN,
                             min_score=.69,require_bounds=require_bounds)
    if value:
        now,total=map(int,value.split("/"))
        if now<=total:
            return now/total
    return None


def stagger(frame):
    """按上方敌人血条下的细条读取累积量。无信号不等于击破，绝不据此宣布获得胜利。"""
    return _progress(frame,94,98,681,1239,cutoff=135,margin=5,gap=7)


def resource_full(frame):
    """资源条可定位时返回满或未满。遮挡及位置不唯一都不表示资源已花掉。"""
    value=_progress(frame,980,986,799,1121,cutoff=128,margin=6,gap=7)
    return None if value is None else value>=.985


def full(frame):
    """已有调用仍取布尔值，只有可见的满条能提供长按依据。"""
    return bool(resource_full(frame))


def _color_mask(pixels,kind):
    blue,green,red=cv2.split(pixels.astype(np.int16,copy=False))
    if kind=="teal":
        return (green>155)&(green-red>22)&(blue>165)
    if kind=="pink":
        return (red>145)&(red-green>55)&(red-blue>18)
    return (red>125)&(red-green>48)&(red-blue>16)


def _resource(frame,kind,minimum,rows,*,levels=None):
    """用实际色带而非某个像素定位针剂。颜色与长度在同一条上复核，不拼多个短条。"""
    def read(offset):
        box=position.shift(RESOURCE,*offset)
        if not box:
            return None
        x,y,r,b=box
        mask=_color_mask(frame[y:b,x:r],kind)
        # 红色短条还须通过同一落点的刻度和暗底核实，零散红光不参与候选计数。
        if np.count_nonzero(mask.sum(0)>=rows)<minimum:
            return None
        if kind=="red":
            value=_level(frame,offset,red=mask)
            if value is None:
                return None
            if levels is not None:
                levels[offset]=value
        return offset
    # 青光只作禁按依据。红槽的截断片段也能积够列数，必须回到实际色带起点量余量。
    if kind=="teal" and read((0,0)) is not None:
        return (0,0)
    x,y,r,b=position.expand(RESOURCE)
    mask=_color_mask(frame[y:b,x:r],kind)
    candidates=[offset for offset in _stripes(frame,RESOURCE,mask,12) if read(offset) is not None]
    if kind=="teal" and candidates:
        # 青光只延长观察。多处候选不能被当作没有消耗动画。
        return candidates[0]
    return candidates[0] if len(candidates)==1 else None


def injecting(frame):
    """青色过渡只延长观察，不证明消耗。实测完整展开超过 270 列。"""
    return _resource(frame,"teal",200,4) is not None


def _level(frame,offset,*,red=None):
    """按同一条上的红色、暗底、三分之一刻度核实针剂余量。"""
    box=position.shift(RESOURCE,*offset)
    marker=position.shift((910,974,925,995),*offset)
    if not box:
        return None
    x,y,r,b=box
    # 法索换入后槽宽约 308，未满六支时转成暗红。六支刻度位于三分之一处。
    band=frame[y:b,x:r]
    if red is None:
        red=_color_mask(band,"red")
    filled=red.sum(0)>=3
    if filled.mean()>=.98:
        return float(filled.mean())
    # 实拍消耗后首帧是青色闪光。后续先出现刻度（约 62 至 70 个红像素），
    # 再显示从左向右恢复的暗红针剂。两项都验证，避免将灰屏识别为零支。
    if not marker:
        return None
    l,t,u,v=marker
    mark=frame[t:v,l:u].astype(np.int16)
    if np.count_nonzero((mark[:,:,2]-mark[:,:,1]>35)&(mark[:,:,2]>175))<40:
        return None
    if np.count_nonzero(band.min(2)<90)<1200:
        return None
    # 刻度本身会贡献几个零散红点。只计从左端开始的连续色带，其他位置容许不超过 12 列。
    joined=cv2.morphologyEx(filled.astype(np.uint8)[None,:],cv2.MORPH_CLOSE,np.ones((1,5),np.uint8))[0]
    run=int(np.flatnonzero(np.r_[joined,0]==0)[0])
    if filled[run:].sum()>12 or (run>10 and filled[:run].mean()<.85):
        return None
    return run/len(filled)


def injector_level(frame):
    """空槽时条长不能定位，额外以三分之一处的红色刻度反推实际槽位。"""
    # 缺少色带时才用独立刻度定位。不能先从原框的空白推断已消耗。
    # 原位候选筛选时已经实测余量。只复用获选的同一条，不用另一根红线的读数。
    levels={}
    offset=_resource(frame,"red",12,3,levels=levels)
    if offset is not None:
        return levels[offset]
    marker=(910,974,925,995)
    l,t,r,b=position.expand(marker)
    blue,green,red=cv2.split(frame[t:b,l:r].astype(np.int16))
    mask=((red-green>35)&(red>175)).astype(np.uint8)
    candidates=[]
    for x,y,w,h,n in cv2.connectedComponentsWithStats(mask)[2][1:]:
        # 原刻度框 15×21，实测刻度约 62 至 70 个红点；孤立红点和整条填色都不是刻度。
        if 40<=n<=315 and w<=15 and h<=21:
            # 刻度轮廓小于取景框。端点处按实际轮廓是否仍在框内判定。
            dx,dy=(max(-position.RADIUS,min(position.RADIUS,int(d)))
                   for d in (l+x+w//2-917,t+y+h//2-984))
            if not (910+dx<=l+x and l+x+w<=925+dx and 974+dy<=t+y and t+y+h<=995+dy):
                continue
            result=_level(frame,(dx,dy))
            if result is not None:
                candidates.append(result)
    return candidates[0] if len(candidates)==1 else None


def full_injectors(frame):
    """颜色和余量同属实际量槽，临按只重测像素，不再调用文字模型。"""
    offset=_resource(frame,"pink",304,3)
    if offset is not None:
        level=_level(frame,offset)
        if level is not None and level>=.98:
            return offset
    return None


def injector_hint(frame):
    """满粉条及独立 HOLD 同时成立才返回本帧实测位移与文字小框，供长按前再比对。"""
    offset=full_injectors(frame)
    if offset is None:
        return None
    # HOLD 位于量槽右侧。只在接近满槽时读字，需两份一致，绝不覆盖相反证据。
    boxes=HOLD
    parts=tuple(position.shift(box,*offset) for box in boxes)
    words=vision.words_at(frame,*parts) if all(parts) else ()
    valid=[text.upper() for text,q in words if text and q>=.65]
    if valid==["HOLD","HOLD"]:
        return offset,parts[0]
    label=vision.local_label(frame,("HOLD","Hold","hold"),boxes[0])
    if not label:
        return None
    l,t,r,b=label.bounds
    # 该提示必须仍在本槽右侧，不用其他技能的 HOLD。
    if l<=RESOURCE[2]+offset[0]:
        return None
    # 原读数只否决同一个字框，移到别处的无关文字不否决本帧的独立提示。
    for (a,c,u,v),(text,q) in zip(parts,words):
        if max(l,a)<min(r,u) and max(t,c)<min(b,v) and text and q>=.65 and text.upper()!="HOLD":
            return None
    crop=(max(l-3,0),max(t-2,0),min(r+3,1920),min(b+2,1080))
    word,score=vision.words_at(frame,crop)[0]
    return (offset,crop) if word.upper()=="HOLD" and score>=.65 else None


def injectors_ready(frame):
    """兼容仅查询是否满针的调用方。"""
    return injector_hint(frame) is not None
