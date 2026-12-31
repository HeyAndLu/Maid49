"""希尔伯特旅馆启示。按实测金边找图标，从封面纹理认书名，另查左上勾。"""
from dataclasses import dataclass
import cv2
import numpy as np
from modules.hotel import hotel_vision as vision
from modules.hotel.hotel_book_index import COVERS,POOLS


@dataclass(frozen=True)
class Seen:
    name:str
    x:int
    y:int
    width:int
    checked:bool
    score:float
    margin:float
    other:str


def _reference():
    """一次性解析参考特征。表的顺序只有行索引含义，与当前屏幕的列号无关。"""
    rows=np.asarray([[int(c,32) for c in raw[0]] for raw in COVERS.values()],np.float32)
    masks=(rows!=0).astype(np.float32)
    count=masks.sum(axis=1)
    signals=(rows-16)*masks
    signals-=(signals.sum(axis=1)/count)[:,None]*masks
    signals/=np.maximum(1.,np.linalg.norm(signals,axis=1,keepdims=True))
    blocks=np.eye(4,dtype=np.float32)[(np.arange(64)//32)*2+np.arange(64)%8//4]
    regions=masks[:,None,:]*blocks.T
    regions/=np.maximum(1.,regions.sum(axis=2,keepdims=True))
    tones=np.asarray([raw[1:] for raw in COVERS.values()],np.float32)
    return tuple(COVERS),masks,count,signals,regions.reshape(-1,64),tones


_NAMES,_MASKS,_COUNT,_SIGNALS,_REGIONS,_TONES=_reference()


def _tick(frame,x,y,w):
    """实机 1/2、2/2 的勾是书封左上约 28 宽的浅圆，圆内左低右高的黑色对号。"""
    a,b=x-round(.42*w),y-round(.42*w)
    d=round(.235*w)
    patch=frame[b-d:b+d+1,a-d:a+d+1]
    if not patch.size:
        return False
    z=cv2.cvtColor(patch,cv2.COLOR_BGR2GRAY)
    for u,v,s,h,n in cv2.connectedComponentsWithStats((z>188).astype('uint8'))[2][1:].tolist():
        if not (.21*w<=s<=.36*w and .8<=s/h<=1.22 and .43*s*h<=n<=.87*s*h):
            continue
        # 只看圆形内部的勾。未选白色书不会因封面颜色相近而被当成选中。
        ink=cv2.resize(z[v:v+h,u:u+s],(28,28),interpolation=cv2.INTER_AREA)<98
        if (ink[13:19,6:11].sum()>=5 and ink[15:22,9:14].sum()>=6
                and ink[7:14,16:23].sum()>=6 and ink[4:9,7:14].sum()<=5):
            return True
    return False


def _scores(frame,x,y,w,selected):
    """每次都取当前书封。金边给出图标的中心和宽度，在图标内部校准发光边和抗锯齿。"""
    # 搜索框和书封随游戏移动。此处变动的是笔画在金边内部的宽度，不能跨用邻格。
    cuts=[]
    for size in (w,w+4,w-4):
        for dx,dy in ((0,0),(0,-2),(0,2),(-2,0),(2,0)):
            l=x+dx-size//2
            t=y+dy-size//2
            box=frame[t:t+size,l:l+size]
            if box.shape[:2]==(size,size):
                cuts.append(cv2.resize(box,(12,12),interpolation=cv2.INTER_AREA)[2:10,2:10])
    if not cuts:
        return None
    blue,green,red=np.asarray(cuts,dtype=np.float32).reshape(-1,64,3).transpose(2,0,1)
    gray=red*.299+green*.587+blue*.114
    means=(gray@_MASKS.T)/_COUNT
    var=np.maximum(0.,(gray*gray)@_MASKS.T/_COUNT-means*means)
    corr=(gray@_SIGNALS.T)/np.sqrt(np.maximum(1.,var*_COUNT))
    # 亮底悬停改变明度。优先看各自的笔画分布，再看分区冷暖色。暗场不作全页否决。
    warm=((red-green)@_REGIONS.T).reshape(len(cuts),len(_NAMES),4)
    cold=((blue-green)@_REGIONS.T).reshape(len(cuts),len(_NAMES),4)
    delta=np.abs(np.stack((warm,cold),axis=3).reshape(len(cuts),len(_NAMES),8)-_TONES[:,2:])
    tint=np.exp(-delta.mean(axis=2)/26.)
    light=np.exp(-np.abs(means-_TONES[:,0])/(90. if selected else 53.))
    scores=.71*np.clip(corr,0.,1.)+.19*tint+.10*light
    return np.max(scores,axis=0)


def identify(frame,x,y,w):
    """逐本与 21 个名字比较，不读取关卡、目标、列号或上一帧。近似度不是统计概率。"""
    checked=_tick(frame,x,y,w)
    scores=_scores(frame,x,y,w,checked)
    if scores is None:
        return None
    first,second=np.argsort(-scores)[:2]
    return Seen(_NAMES[first],x,y,w,checked,float(scores[first]),
                float(scores[first]-scores[second]),_NAMES[second])


@vision.frame_value
def scan(frame):
    """仅复用当前不可写帧。整排普通显示，或已选满后只显示两本可点的高亮封面。"""
    from modules.hotel.hotel_wish import books
    return tuple(result for m in books(frame) if (result:=identify(frame,*m)))


def recognized(item,theme):
    """读后才核对主题。差距小先重读，不靠预设目标、剩余一个名字或排序补空。"""
    return item.name in POOLS[theme] and item.score>.60 and item.margin>.045


def describe(frame,theme):
    """按当帧实测位置展示每本候选、左上选中情况及前两名相似度差值。"""
    return '，'.join(f'{a.x}·{a.name}{"✓" if a.checked else ""} {a.score:.2f}/{a.margin:.2f}'
                    +('' if recognized(a,theme) else ' 待辨 '+a.other) for a in scan(frame))
