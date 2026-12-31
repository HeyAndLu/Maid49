"""基准客户区内的定位范围。查找可以平移，只有实际控件才能提供点击位置。"""
import cv2
import numpy as np


# 识别设置与操作授权分别保存。本机和桌面分身下次启动均从同一用户数据目录取值。
from modules.management.resources import state_paths
import os
import weakref
from functools import wraps
import threading

WIDTH=1920
HEIGHT=1080
MIN_RADIUS=30
MAX_RADIUS=150
DEFAULT_RADIUS=MIN_RADIUS
RADIUS_PRESETS=(DEFAULT_RADIUS,50,100,MAX_RADIUS)
_RANGE_BYTES=512*1024
_range_lock=threading.Lock()


def parse_radius(text):
    """本轮设置的单轴搜索范围，含端点。拒绝小数、非数值和混入的多行记录。"""
    value=str(text).strip()
    if (not value.isascii() or not value.isdecimal() or len(value)>4
            or not MIN_RADIUS<=int(value)<=MAX_RADIUS):
        raise ValueError(f"请填写 {MIN_RADIUS} 至 {MAX_RADIUS} 之间的整数")
    return int(value)


def saved_radius():
    """本机独立偏好为每行一个整数。无设置时直接使用默认值，不为读取创建文件。"""
    path=state_paths.preference_path(state_paths.RADIUS_PREF)
    state_paths.prepare(path,write=False)
    try:
        stat=path.stat()
    except FileNotFoundError:
        return DEFAULT_RADIUS
    with path.open('rb') as stream:
        if stat.st_size>_RANGE_BYTES or not os.path.samestat(stat,os.fstat(stream.fileno())):
            raise OSError("全局识别范围文件发生变化")
        raw=stream.read(_RANGE_BYTES+1)
    if not raw.endswith(b'\n') or len(raw)!=stat.st_size:
        raise ValueError("全局识别范围未写完整")
    return parse_radius(raw.splitlines()[-1].decode('ascii'))


def save_radius(value):
    """主程序和标注工具共用。显式保存会持久化所选值，已启动的执行器不改用旧帧。"""
    value=parse_radius(value)
    with _range_lock:
        path=state_paths.preference_path(state_paths.RADIUS_PREF)
        # 首次主动选择即使等于程序默认也记下偏好。读取时仍不创建文件。
        if saved_radius()!=value or not path.exists():
            state_paths.append(path,f"{value}\n".encode("ascii"),_RANGE_BYTES)
        if saved_radius()!=value:
            raise OSError("识别范围未能保存")
        return value


# 同一进程的取景框、模板中心、位置复核必须来自同一份设置。损坏的偏好不影响正常任务。
try:
    RADIUS=saved_radius()
    RADIUS_WARNING=False
except (OSError,ValueError):
    RADIUS=DEFAULT_RADIUS
    RADIUS_WARNING=True

# 保留最大搜索区的脱敏边界。用户缩小查找范围时也不能缩小日志、截图、导出里的隐私遮挡。
MASK_RADIUS=max(MAX_RADIUS,RADIUS)
UID_FIELD=(0,1035,420,1080)
UID_MASK=(0,UID_FIELD[1]-MASK_RADIUS,UID_FIELD[2]+MASK_RADIUS,HEIGHT)
INTERACTION_FIELD=(912,530,1168,598)


def near(x,y,cx,cy):
    """按本次启动的单轴容差判断，四个角点都包括在内。"""
    return bool(abs(float(x)-float(cx))<=RADIUS and abs(float(y)-float(cy))<=RADIUS)


def inside(x,y,box):
    """候选中心是否可能来自给定原区域。只用于找候选，不表示此处可以发出操作。"""
    l,t,r,b=box
    return bool(0<=x<WIDTH and 0<=y<HEIGHT and l<=r and t<=b
                and l-RADIUS<=x<=r+RADIUS and t-RADIUS<=y<=b+RADIUS)


def expand(box):
    """对左闭右开矩形向四边分别扩展，越界只截取客户区，不允许负索引回卷。"""
    l,t,r,b=map(int,box)
    if r<l or b<t:
        raise ValueError("定位区域边界颠倒")
    # 点和水平、垂直线占一个像素。非空矩形右下原为开边，须维持已有模板窗口尺寸。
    return (min(WIDTH,max(0,l-RADIUS)),min(HEIGHT,max(0,t-RADIUS)),
            max(0,min(WIDTH,max(r,l+1)+RADIUS)),max(0,min(HEIGHT,max(b,t+1)+RADIUS)))


def search_area(box,*,padding=(0,0,0,0)):
    """输入基准图的候选中心闭区间（单点写成 x,y,x,y），返回可直接裁图的半开矩形。

    padding 为左、上、右、下笔画留白，只让端点目标完整入镜。候选仍用 inside 对原 box 验证。
    已扩过的区域、实测轮廓和局部坐标不再进这个入口。
    """
    l,t,r,b=map(int,box)
    a,c,d,e=map(int,padding)
    if min(a,c,d,e)<0:
        raise ValueError("取景留白不能为负")
    if l>r or t>b:
        raise ValueError("候选中心边界颠倒")
    return expand((l-a,t-c,r+1+d,b+1+e))


def text_area(box):
    """基准锚区外保留半行笔画。点锚至少容纳 1080p 四个普通标题字，整排不额外扩出半屏。"""
    l,t,r,b=box
    dx=max(64,min(180,(r-l+1)//2))+6
    dy=max(24,min(54,(b-t+1)//2))+6
    return search_area(box,padding=(dx,dy,dx,dy))


def template_area(box,width,height):
    """等宽轴给的是原模板外框，否则给候选中心区。奇偶模板都按实际中心向两端留全图。"""
    l,t,r,b=map(int,box)
    if width<1 or height<1:
        raise ValueError("模板尺寸无效")
    x,y=width//2,height//2
    if r-l==width:
        l=r=l+x
    if b-t==height:
        t=b=t+y
    return search_area((l,t,r,b),padding=(x,y,width-x-1,height-y-1))


def offset(x,y,cx,cy):
    """本帧实测中心相对于基准中心的偏移。越界不吸附到最近端点，也不叠加上一帧的位移。"""
    if not (0<=x<WIDTH and 0<=y<HEIGHT and near(x,y,cx,cy)):
        return None
    return round(x-cx),round(y-cy)


# 国服 F 键字芯实测居中于 (945,564) 至 (945,565)。文字框可能把左侧图标一起包入。
INTERACTION_KEY=(945,564,945,565)
INTERACTION_TEXT=(1020,545,1076,584)


def _f_cap(glyph,patch):
    """国服 F 为暗键上的浅金字。按字形归一上横、中横、左竖和右下缺口，不用单个亮点猜键。"""
    # 与战斗 red_f 的字形检验同源，探索键更小，按连通字形裁边而非取固定中心。
    g=cv2.resize(glyph.astype(np.float32),(12,16),interpolation=cv2.INTER_AREA)
    if (g[:5].mean(1).max()<.60 or g[5:11].mean(1).max()<.43 or
            g[:,:6].mean(0).max()<.69 or g[11:,7:].mean()>.20 or
        g[:5,6:].max()<.45 or g[5:11,5:].max()<.38 or
        g[12:,7:].mean(1).max()>=.60):
        return False
    return cap_background(patch)


def cap_background(patch):
    """键帽原内芯约 21×21。要有包住竖笔的暗底，排除门标白字借用一侧的暗墙。"""
    dark=patch.sum(2,dtype=np.uint16)<240
    edge=max(2,patch.shape[1]//5)
    return bool(dark.mean()>=.42 and min(dark[:,:edge].mean(),dark[:,-edge:].mean(),
                dark[:edge].mean(),dark[-edge:].mean())>.22)


def frame_feature(find):
    """只复用本线程同一张只读标准图的纯几何结果，不缓存图像、文字、业务状态或操作许可。"""
    local=threading.local()
    @wraps(find)
    def locate(frame):
        if (not isinstance(frame,np.ndarray) or frame.shape!=(HEIGHT,WIDTH,3)
                or frame.dtype!=np.uint8 or frame.flags.writeable):
            return find(frame)
        last=getattr(local,"last",None)
        if last and last[0]() is frame and last[1]==RADIUS:
            return last[2]
        value=find(frame)
        local.last=(weakref.ref(frame),RADIUS,value)
        return value
    return locate


@frame_feature
def f_glyphs(frame):
    """按全局范围独立寻找 F 键字芯，同行名称、状态和价格由使用方另行核对。"""
    # 基准 (945,565)，外缘另留半个键帽和抗锯齿余量。同屏远门和激励字样不是交互。
    l,t,r,b=expand((925,545,966,586))
    key=frame[t:b,l:r]
    ink=cv2.inRange(key,(45,96,146),(255,255,255))
    _,labels,stats,_=cv2.connectedComponentsWithStats(ink)
    hits=[]
    # 大面积反光上可有许多孤点。一次筛出所有足以辨认的字形，不按亮度排名截断。
    width,height,area=stats[1:,2:].T
    shapes=((height>=7)&(height<=24)&(width>=3)&(width<=19)&(width>=.28*height)&
        (width<=1.15*height)&(area>=.12*width*height)&(area<.83*width*height))
    for i in np.flatnonzero(shapes)+1:
        u,v,w,h,_=stats[i].tolist()
        x,y=l+u+w//2,t+v+h//2
        if not inside(x,y,INTERACTION_KEY):
            continue
        p=max(10,(h+1)//2+2)
        if _f_cap(labels[v:v+h,u:u+w]==i,frame[y-p:y+p+1,x-p:x+p+1]):
            hits.append((x,y))
    return tuple(hits)


@frame_feature
def interaction_caps(frame):
    """在 F 的扩展区域查完整键框及黑底金字。仅内部边长和笔画比例沿用原标定。"""
    if frame is None or frame.shape!=(1080,1920,3):
        return ()
    left,top,right,bottom=expand((922,541,969,588))
    tile=frame[top:bottom,left:right]
    bright=(tile.mean(axis=2)>127).astype(np.uint8)
    # 轮廓只作候选，允许边框被高光切成几段。每个位置仍用未连接的原图复核三条长边和键帽内部。
    joined=cv2.morphologyEx(bright,cv2.MORPH_CLOSE,np.ones((3,3),np.uint8))
    outlines=cv2.findContours(joined,cv2.RETR_LIST,cv2.CHAIN_APPROX_SIMPLE)[0]
    # 国服 F 键边框约 27×27，含留白约 33×33。先找实测中心和边长，
    # 原尺寸可直接核对，字号变化时再按该轮廓归一；所有候选均须有三条边和内部笔画。
    centers={(x,y,27) for x,y in f_glyphs(frame)}
    for contour in outlines:
        x,y,w,h=cv2.boundingRect(contour)
        if 20<=w<=35 and 20<=h<=35 and min(w,h)*4>=max(w,h)*3:
            center=left+x+w//2,top+y+h//2
            centers.add((*center,27))
            centers.add((*center,(w+h)//2))
    keys=[]
    for x,y,size in sorted(centers):
        if not inside(x,y,INTERACTION_KEY):
            continue
        half=round(16*size/27)
        crop=frame[y-half:y+half+1,x-half:x+half+1]
        if half!=16:
            crop=cv2.resize(crop,(33,33),interpolation=cv2.INTER_LINEAR)
        patch=crop.mean(axis=2)>127
        edges=(patch[1:5,6:27].any(0),patch[27:31,6:27].any(0),
               patch[6:27,1:5].any(1),patch[6:27,27:31].any(1))
        if sum(int(line.sum())>=12 for line in edges)<3:
            continue
        core=crop[6:27,6:27]
        if (core.mean(2)<80).mean()<.45 or (core[:,:,2]>=146).sum()<5:
            continue
        # 内外沿在两个方向都覆盖同一键帽大半才合并。并排两个键帽仍会禁止交互。
        if not any(3*abs(x-a)<min(size,w) and 3*abs(y-b)<min(size,w) for a,b,w in keys):
            keys.append((x,y,size))
    return tuple((x,y) for x,y,_ in keys)


def interaction_icon(item,title):
    """F 行名称左边的小图案有时被读成单字。只合并同一行、同一控件里的图标，不放过另一行文字。"""
    if not (title.bounds and item.bounds) or not item.text:
        return False
    word=item.text.strip()
    if len(word)>1 and not (len(word)==2 and word.isascii()):
        return False
    left,top,_,bottom=title.bounds
    l,t,r,b=item.bounds
    h=bottom-top
    # 原图字高 21，咖啡杯 24×20，图标与标题之间留一字宽。跟随实测字高和基线。
    return (h>0 and 0<r-l<=2*h and 0<b-t<=2*h and 0<=left-r<=2*h
            and 2*(min(b,bottom)-max(t,top))>=min(h,b-t))


def linked_key(point,bounds):
    """只取同一行字框左侧的完整键帽，图标宽度或文字框留白不决定 F 的坐标。"""
    if not bounds:
        return False
    x,y=point
    l,t,r,b=bounds
    return bool(inside(x,y,INTERACTION_KEY) and inside(l,(t+b)//2,INTERACTION_TEXT)
                and x+16<l<r and t<b and min(b,y+16)-max(t,y-16)>=min(b-t,32)/2)


def from_local(area,x,y):
    """将裁图内的实测点还原到基准图。area 必须是裁切后的实际半开框，只加一次左上原点。"""
    l,t,r,b=area
    if 0<=l<=l+x<r<=WIDTH and 0<=t<=t+y<b<=HEIGHT:
        return l+x,t+y
    return None


def client_point(origin,size,cursor):
    """把物理像素中心反算为基准客户区像素。保留越界值，不把相邻窗口的点夹回边界。"""
    return tuple((2*(n-start)+1)*limit//(2*length) for n,start,limit,length in
                 zip(cursor,origin,(WIDTH,HEIGHT),size))


def physical_point(origin,size,x,y):
    """把已核准的基准图像素中心换到桌面，绝不套用搜索余量。可跨负坐标显示器。"""
    if not (0<=x<WIDTH and 0<=y<HEIGHT):
        raise RuntimeError("指令坐标超出客户区")
    return tuple(start+min(length-1,int((v+.5)*length/limit))
                 for start,length,v,limit in zip(origin,size,(x,y),(WIDTH,HEIGHT)))


def strip_transform(size,box,shape):
    """基准半开框转物理客户区半开框和逆采样矩阵。shape 是输出宽高，返回坐标尚未加桌面原点。"""
    w,h=size
    left,top,right,bottom=box
    if not (0<=left<right<=WIDTH and 0<=top<bottom<=HEIGHT and min(*size,*shape)>0):
        raise ValueError("取景区域或输出尺寸无效")
    l,t=left*w//WIDTH,top*h//HEIGHT
    r,b=(right*w+WIDTH-1)//WIDTH,(bottom*h+HEIGHT-1)//HEIGHT
    sx=(right-left)*w/(WIDTH*shape[0])
    sy=(bottom-top)*h/(HEIGHT*shape[1])
    matrix=((sx,0,left*w/WIDTH-l+(sx-1)/2),(0,sy,top*h/HEIGHT-t+(sy-1)/2))
    return (l,t,r,b),matrix


def shift(box,dx,dy):
    """关联控件跟随同一实测锚点移动。返回完整矩形，缺字、出屏或超过允许范围时返回空。"""
    if not near(dx,dy,0,0):
        return None
    l,t,r,b=map(int,box)
    x,y=round(dx),round(dy)
    if not (0<=l+x<r+x<=WIDTH and 0<=t+y<b+y<=HEIGHT):
        return None
    return l+x,t+y,r+x,b+y


def find_template(frame,box,template,*,min_score=.72,gap=.06):
    """按本次全局范围在原特征四周查找。只返回唯一实测中心及相关分数，绝不据此直接点击。

    box 是原图标的取样框。模板来自调用方已核实的同尺度灰度图或 BGR 图。min_score 和 gap
    由原业务按其图形指定。不同位置的第二个相似图案分数太接近时，交回上层用同行标题消歧。
    """
    if (not isinstance(frame,np.ndarray) or not isinstance(template,np.ndarray)
            or frame.ndim not in (2,3) or template.ndim!=frame.ndim
            or frame.shape[2:]!=template.shape[2:] or not template.size
            or frame.dtype!=template.dtype or frame.dtype not in (np.uint8,np.float32)
            or not 0<min_score<=1 or not 0<=gap<=2):
        return None
    h,w=template.shape[:2]
    l,t,r,b=template_area(box,w,h)
    r,b=min(r,frame.shape[1],WIDTH),min(b,frame.shape[0],HEIGHT)
    # 同色矩形即使通道间有颜色差也没有可定位的纹理。
    if w>r-l or h>b-t or not np.any(template.std(axis=(0,1))>0):
        return None
    scores=cv2.matchTemplate(frame[t:b,l:r],template,cv2.TM_CCOEFF_NORMED)
    if not np.isfinite(scores).all():
        return None
    _,score,_,(x,y)=cv2.minMaxLoc(scores)
    if score<min_score:
        return None
    # 同一图样相邻峰值合并。只抹掉高度重叠的候选，不抹去第二个格子。
    # 与同帧文字采用相同的重叠原则。偶数宽度恰好重合一半时仍比较第二峰。
    mx,my=(w-1)//2,(h-1)//2
    scores[max(0,y-my):y+my+1,max(0,x-mx):x+mx+1]=-2.
    rival=float(scores.max())
    # 分差独立于入选分数。次优图案略低于门槛也能构成歧义，但同一图案的重叠峰值已经排除。
    if rival>=score or score-rival<gap:
        return None
    # 总分可能全靠半枚图案。把模板沿长轴等分，只在该半幅本身有笔画时
    # 要求对应半幅也有同向纹理，不要求两半各达到整图的相关分。
    visible=frame[t+y:t+y+h,l+x:l+x+w]
    axis=1 if w>=h else 0
    # 半幅若只含留白、抗锯齿或少量背景噪声，不可独立否决整枚图标。
    texture=np.sum(template.var(axis=(0,1)))
    for part,actual in zip(np.array_split(template,2,axis),np.array_split(visible,2,axis)):
        if part.size and np.sum(part.var(axis=(0,1)))>=texture/4:
            if not cv2.matchTemplate(actual,part,cv2.TM_CCOEFF_NORMED)[0,0]>0:
                return None
    center=from_local((l,t,r,b),x+w//2,y+h//2)
    if center is None or not inside(*center,box):
        return None
    return *center,float(score)
