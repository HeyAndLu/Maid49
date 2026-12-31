"""灰姑娘重击与复仇之火可用性。"""
from modules.control.vision import position
from functools import lru_cache
from modules.hotel import hotel_vision as vision

@lru_cache(maxsize=1)
def blade_masks():
    """剑环、两条对角、鼠标与中心的相对位置不随布局改变，只构造一次 111×111 的相对掩码。"""
    import numpy as np
    y,x=np.ogrid[-55:56,-55:56]
    rr=x*x+y*y
    masks=((rr>31**2)&(rr<39**2),(np.abs(x+y)<4)&(rr<30**2),
           (np.abs(x-y)<4)&(rr<30**2),(x<-26)&(x>-49)&(y>=6)&(y<=31),rr<30**2)
    for mask in masks:
        mask.setflags(write=False)
    return masks

@lru_cache(maxsize=1)
def blade_stamp():
    """两种布局共用同一剑锋模板和找峰核。"""
    import numpy as np
    stamp=(blade_masks()[1]*255).astype('uint8')
    kernel=np.ones((13,13),np.uint8)
    stamp.setflags(write=False)
    kernel.setflags(write=False)
    return stamp,kernel


def _blade(tile):
    """在候选中心核实刀锋、圆环、顶端和黄黑闪光的相对结构。"""
    if tile.shape[:2]!=(111,111):
        return None
    ink=tile.min(axis=2)>177
    tip=ink[2:32,41:70]
    if not 32<=int(tip.sum())<=420:
        return None
    ring,slash,cross,_,body=tuple(int(ink[mask].sum()) for mask in blade_masks())
    if not (35<=ring<=570 and slash>=50 and slash>=1.7*cross and 170<body<950):
        return None
    # 左下鼠标帽是金边深底，并非白色。白边在会近似为 0，同时看金色边线及暗芯。
    b,g,r=tile[56:90,6:31].astype('int16').transpose(2,0,1)
    yellow=int(((b>62)&(g>b+6)&(g>=98)&(r>g+2)&(r>=131)).sum())
    dark=int(((r<74)&(b<73)&(g<77)).sum())
    if not (yellow>=20 and dark>=34):
        return None
    return ring,slash,cross,body,int(tip.sum()),yellow,dark

@vision.frame_value
def blade(frame):
    """用刀锋斜纹模板在两种布局各自的 ±150 范围提候选，按完整形状消歧。"""
    import cv2
    import numpy as np
    stamp,kernel=blade_stamp()
    hits=[]
    for cx,cy in ((1673,869),(1615,874)):
        box=(cx-55,cy-55,cx+56,cy+56)
        l,t,r,b=position.expand(box)
        roi=frame[t:b,l:r]
        ink=cv2.inRange(roi,(178,178,178),(255,255,255))
        peaks=cv2.matchTemplate(ink,stamp,cv2.TM_CCORR_NORMED)
        ys,xs=np.where((peaks>=.09)&(peaks==cv2.dilate(peaks,kernel)))
        # 排名靠前的亮斜纹未必有剑尖。先一次按原剑尖窗口排除空块，再令所有合格峰参与消歧。
        integral=cv2.integral(ink)
        tips=(integral[ys+32,xs+70]-integral[ys+2,xs+70]
              -integral[ys+32,xs+41]+integral[ys+2,xs+41])
        for i in np.flatnonzero((tips>=32*255)&(tips<=420*255)):
            x,y=int(xs[i]),int(ys[i])
            result=_blade(roi[y:y+111,x:x+111])
            if result and not any(abs(x+l-u)<=12 and abs(y+t-v)<=12 for u,v,_ in hits):
                hits.append((x+l,y+t,result))
                if len(hits)>1:
                    return None
    return hits[0][-1] if len(hits)==1 else None

def charge_mark(frame,mode):
    return blade(frame) if mode else None

@vision.frame_value
def fire_label(frame):
    """按橙条右边的实测 E 字定位内槽。全局搜索，不用技能边框或相邻圆形图标推断条长。"""
    import cv2
    import numpy as np
    # 实测键帽中心 (1201,986)，黑底 20×21，左竖与上中下三横，中央右侧有两处留白。
    l,t,r,b=position.expand((1184,969,1219,1004))
    gray=cv2.cvtColor(frame[t:b,l:r],cv2.COLOR_BGR2GRAY)
    matches=[]
    for x,y,w,h,n in cv2.connectedComponentsWithStats((gray<80).astype('uint8'))[2][1:].tolist():
        if not (17<=w<=24 and 17<=h<=24 and .5*w*h<n<.94*w*h):
            continue
        u,v=x+w//2,y+h//2
        if not position.near(l+u,t+v,1201,986):
            continue
        tile=gray[v-9:v+9,u-9:u+9]
        if tile.shape!=(18,18):
            continue
        ink=tile>123
        if (45<=ink.sum()<=127 and ink[:,3:9].sum(0).max()>=11
                and all(part[:,5:14].sum(1).max()>=5 for part in np.array_split(ink,3))
                and ink[4:8,8:12].sum()<=7 and ink[11:15,8:12].sum()<=7):
            matches.append((l+u-1201,t+v-986))
    return matches[0] if len(matches)==1 else None


@vision.frame_value
def fire_gauge(frame):
    """读橙条内部的有效列。条端连到圆环、技能槽或火光时，外轮廓不代表真实条高。"""
    import numpy as np
    # 战斗实测内槽 [847,1121) 共 274 列，975 至 980 六行。上下额外留出槽外对照行。
    l,t,right,bottom=position.expand((847,966,1121,991))
    b,g,r=frame[t:bottom,l:right].astype('int16').transpose(2,0,1)
    raw=(r>196)&(r>b+68)&(g>61)&(g>b+22)
    # 左侧圆环能多算 18 列。键帽定位后只截真实槽内，避免把 258 格或火光当满条。
    # 独立移动导致实测内槽不在该行时，仍由全域横条定位重新寻找，不以一个点漏读作否决。
    delta=fire_label(frame)
    if delta is not None:
        x,y=847+delta[0]-l,975+delta[1]-t
        active=raw[y:y+6,x:x+274]
        col=active.sum(axis=0)>=3
        if (col.size==274 and int(col[:26].sum())>=15 and
                min(raw[y-7,x:x+274].sum(),raw[y+12,x:x+274].sum())<191):
            holes=np.flatnonzero(~col[:-2]&~col[1:-1]&~col[2:])
            return (int(holes[0]) if holes.size else len(col)),int(col.sum())
    # 两次前缀和同时搜索全部可见偏移，避免用外圈与火光合并后的包围框猜位置。
    def windows(bits,length,axis):
        sums=bits.cumsum(axis=axis,dtype=np.int32)
        if axis:
            return sums[:,length-1:]-np.pad(sums[:,:-length],((0,0),(1,0)))
        return sums[length-1:]-np.pad(sums[:-length],((1,0),(0,0)))
    rows=windows(raw,6,0)
    cols=rows>=3
    votes=windows(cols,274,1)
    # 橙色过场或整片技能火光不是横条，槽外至少一侧应能分出边缘。
    border=windows(raw,274,1)
    y=np.arange(len(votes))
    band=(np.abs(t+y+3-978)<=position.RADIUS)&(y>=7)&(y+12<len(raw))
    outline=np.minimum(border[(y-7).clip(0)],border[(y+12).clip(max=len(raw)-1)])
    votes[~band]=0
    votes[outline>190]=0
    peak=int(votes.max())
    if peak<32:
        return 0,0
    ys,xs=np.nonzero(votes==peak)
    # 同一横条的相邻行会等分。相隔超过一条槽的两个满幅信号不能任选。
    if peak>=264 and int(ys.max()-ys.min())>12:
        return 0,0
    i=int(np.argmin(abs(t+ys+3-978)+abs(l+xs-847)))
    col=cols[ys[i],xs[i]:xs[i]+274]
    holes=np.flatnonzero(~col[:-2]&~col[1:-1]&~col[2:])
    return (int(holes[0]) if holes.size else len(col)),peak

def fire_ready(frame):
    """只用于厄什栗短按技能。接近 274 列实测满幅，两端容许四列光点和六列内部动画空缺。"""
    width,ink=fire_gauge(frame)
    return width>=270 and ink>=264
