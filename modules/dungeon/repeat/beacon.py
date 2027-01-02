"""普通副本战后共用的短程寻路。移动到白色奖励点并只打开选项，不确认任何费用。"""
from modules.dungeon import click_result, reading
from modules.recovery import incidents, retrying
from dataclasses import dataclass, field
import re
import time
import threading
import weakref
from functools import lru_cache, wraps

import cv2
import numpy as np

from modules.control.vision import position, vision
from modules.dungeon import locating
from modules.management.orchestration.feedback import reward as record_reward
from modules.control.evidence import SeekChanged, SeekRefocus, RewardInView

# 从四个不同站位的实测图标取平均亮度，压成十级轮廓。720 宽下图标含边缘约 17×13。
# 只保留亮暗关系。不能用场景的白色光效、金色菱形任务指引或小地图作为移动目标。
SHAPE = np.array([[int(v) for v in row] for row in (
    "11112222222211111", "11111122222111111", "11122233542322110",
    "11134664446742100", "11134686358853101", "11245786359964200",
    "12344676358855520", "12542345345445631", "12454443334555421",
    "11135553334664211", "11135664235664111", "22222233223221111",
    "22222233332222111")], dtype=np.uint8)
DIRECTIONS = {"left": "向左", "right": "向右", "forward": "向前", "backward": "向后"}
# 二阶 17 米实测加横移超过 14 步。以最近进展决定是否继续，40 步和 135 秒为单场保护上限。
MAX_STEPS = 40
# 仅原地对准最多二十四次，丢标直接核对原落点，不在错误方向继续跑。
MAX_SECONDS = 135
MAX_TURNS = 24


@dataclass(frozen=True)
class Aim:
    """保存方向判据的缩图坐标，原图命中另存实测中心，不保存原图。"""
    x: int
    y: int
    key: str
    score: float
    meters: int | None=None
    center: tuple | None=field(default=None,compare=False)

    def close(self, other, radius=5):
        """限定两帧方向相同且中心漂移在给定像素以内，过滤镜头移动。"""
        return (other is not None and self.key == other.key
                and max(abs(self.x-other.x), abs(self.y-other.y)) <= radius)

    def same_marker(self,other):
        """实测中心直接逐轴比较。仅有缩图时将每格还原为原图像素区间，方向及对准另验。"""
        if not other:
            return False
        def intervals(aim):
            if aim.center is not None:
                return tuple((v,v) for v in aim.center)
            # 缩图中心 k 对应原图中心满足 k <= (p+0.5)*3/8 < k+1。
            return tuple(((8*k+1)//3,(8*(k+1)-2)//3) for k in (aim.x,aim.y))
        gaps=tuple(max(0,l-v,u-r) for (l,r),(u,v) in zip(intervals(self),intervals(other)))
        if not position.near(*gaps,0,0):
            return False
        return self.meters is None or other.meters is None or abs(self.meters-other.meters)<=1


def distance(frame,x,y):
    """实际白标下独立宽框读米数。窄框可能同时丢掉十位，任何完整冲突都不能用于移动。"""
    cx,cy=round((x+.5)*8/3),round((y+.5)*8/3)
    boxes=tuple(dict.fromkeys((max(0,cx-d),cy+top,min(1920,cx+d),min(1080,cy+bottom))
                               for d,top,bottom in ((35,17,44),(45,13,48),(52,11,50)) if cy+top<1080))
    if not boxes:
        return None
    def below(item):
        # 以 39×26 的实测书页为锚。米数整行须与书页同列，不能借用扩展区的任务距离。
        if not locating.measured(item):
            return False
        l,t,r,b=item.bounds
        return cy<t<=cy+50 and max(l,cx-20)<min(r,cx+20)
    # 多框中如果有裁掉十位的尾数，由 value 对照实测边界裁决。完整冲突仍拒绝。
    word=locating.value(frame,boxes,r"[1-9][0-9]{0,3}m",minimum=locating.PAGE_MINIMUM,belongs=below,measured_only=True)
    if not word:
        return None
    meters=int(word[:-1])
    return meters if 1<=meters<=29 else None


@lru_cache(maxsize=1)
def outline():
    """按实测标记的几何关系画出对称书页和中心菱形。只供图形匹配，不使用游戏资源。"""
    glyph=np.full((37,49),178,np.uint8)
    # 1080p 光柱上方的标志宽约 39，高约 26 像素。折线由中心向两侧镜像。
    strokes=(((0,-13),(3,-10),(10,-10),(12,-12),(14,-10),(16,-3),(20,3),(17,9),(13,13),(0,13)),
             ((10,-9),(13,3),(4,3)),((4,-10),(0,-6),(0,2),(4,6),(16,6),(20,4)),
             ((4,6),(0,10),(0,13)),((15,-5),(16,2)))
    for sign in (-1,1):
        for stroke in strokes:
            points=np.array([(24+sign*x,y+18) for x,y in stroke],np.int32)
            cv2.polylines(glyph,[points],False,48,2,cv2.LINE_AA)
    return glyph


def _edges(gray):
    """将灰图中比周围暗的小笔画提取出来，压低背景光柱脉动对相关分数的影响。"""
    closed=cv2.morphologyEx(gray,cv2.MORPH_CLOSE,np.ones((9,9),np.uint8))
    return cv2.GaussianBlur(cv2.subtract(closed,gray),(3,3),.7)


def _same_frame(read):
    """只保留本线程最后一份只读原帧的纯图形读数。空结果也复用，不包含按键或方向许可。"""
    local=threading.local()
    @wraps(read)
    def once(frame):
        if frame.flags.writeable:
            return read(frame)
        previous=getattr(local,"last",None)
        if previous and previous[0]() is frame:
            return previous[1]
        result=read(frame)
        local.last=(weakref.ref(frame),result)
        return result
    return once


@_same_frame
def _outline_peak(frame):
    """暗边匹配只做一次。只缓存数字，不持有原帧或局部图像。"""
    # 只查战后方向标记可能出现的区域，不包含小地图、状态栏和右侧快捷键。
    left,top,right,bottom=vision.text_area((150,70,1760,940))
    roi=frame[top:bottom,left:right]
    gray=cv2.cvtColor(roi,cv2.COLOR_BGR2GRAY)
    model=outline()
    scores=cv2.matchTemplate(_edges(gray),_edges(model),cv2.TM_CCOEFF_NORMED)
    _,score,_,(x,y)=cv2.minMaxLoc(scores)
    if score<.65:
        return None
    scores[max(0,y-25):y+26,max(0,x-35):x+36]=0
    patch=roi[y:y+37,x:x+49]
    pages=patch[12:20,14:35][model[12:20,14:35]>145]
    light=pages.mean(0)
    margin=score-scores.max()
    center=x+left+24,y+top+18
    if not position.inside(*center,(150,70,1760,940)):
        return None
    sx,sy=round((center[0]+.5)*.375-.5),round((center[1]+.5)*.375-.5)
    key="left" if sx<310 else "right" if sx>410 else "backward" if sy>235 else "forward"
    return (Aim(sx,sy,key,float(score),center=center),float(margin),light,
            float(light.mean()-patch[model<=88].mean()),float(patch[:6].mean()))


def emerging(frame):
    """普通本战后书本正在淡入。只提供第一帧候选，不能据此定位移动，更不能授权领取。"""
    if len(page_pairs(frame))>1 or not (peak:=_outline_peak(frame)):
        return None
    aim,margin,_,contrast,_=peak
    # 证人的裁决日落时，树影会透过淡入中的书页。与亮场定位共用峰值差和书脊反差，
    # 不再拿首帧的白平衡筛掉轮廓。仍需下一张完整白标同位，不能据此走路。
    return aim if margin>=.12 and contrast>=22 else None


@_same_frame
def _bright(frame):
    """明亮背景下的补充判定。要求完整暗边、唯一峰值、白色书页和明亮邻域。"""
    peak=_outline_peak(frame)
    if not peak:
        return None
    aim,margin,light,contrast,backdrop=peak
    if margin<.12 or min(light)<153 or np.ptp(light)>30 or contrast<22:
        return None
    sx,sy,key,score,center=aim.x,aim.y,aim.key,aim.score,aim.center
    if score<.72 or backdrop<116:
        # 12 米实测在砖墙与光柱的交界，暗边约 0.67，白页均值 220，背景 120。
        # 带米数时没有外箭头，必须由正下方两个独立裁切读到同一近距，并有明显的唯一暗边。
        if (margin>=.17 and min(light)>=186 and np.ptp(light)<=17
                and position.inside(*center,(600,0,1320,1079))):
            if meters:=distance(frame,sx,sy):
                return Aim(sx,sy,key,float(score),meters,center)
        # 正上方光柱贴住白色书页时，暗边相关值在 0.70 上下波动。须另有清楚箭头和较大的次峰差。
        check=Aim(sx,sy,key,float(score),center=center)
        if margin<.20 or min(light)<190 or not rim_arrow(frame,check):
            return None
    return Aim(sx,sy,key,float(score),distance(frame,sx,sy),center)


def book_edges(frame,x,y):
    """在 720 宽坐标的同一标记中心检查 1080p 两页及暗色书脊。不能单独据此确定方向。"""
    # 常驻任务文字覆盖左下角时原始图形会降到 0.76，但四周 4 像素内暗线轮廓仍有约 0.60。
    cx,cy=round((x+.5)*8/3),round((y+.5)*8/3)
    if cx<28 or cy<22 or cx+29>1920 or cy+23>1080:
        return False
    patch=frame[cy-22:cy+23,cx-28:cx+29]
    if patch.shape[:2]!=(45,57):
        return False
    model=outline()
    gray=cv2.cvtColor(patch,cv2.COLOR_BGR2GRAY)
    _,score,_,(l,t)=cv2.minMaxLoc(cv2.matchTemplate(_edges(gray),_edges(model),cv2.TM_CCOEFF_NORMED))
    tile=patch[t:t+37,l:l+49]
    white=tile[12:20,14:35][model[12:20,14:35]>145].mean(0)
    return bool(score>=.56 and min(white)>=186 and np.ptp(white)<=17
                and tile[model<=88].mean()<white.mean()-50)


@_same_frame
def page_pairs(frame):
    """在 1080p 白色标记内核实左右书页、上下菱形和底边，返回所有通过六处几何约束的中心。"""
    # 四处不同明暗背景的实拍中，左右页外框均为 17×18，面积 149 至 158，
    # 两页起点相差 20 像素，上下菱形高分别 6、4。只记录几何关系，不使用游戏素材。
    # 留出整枚双页的边缘，命中中心仍在原区域各轴 150 以内。
    left,top,right,bottom=vision.text_area((145,80,1756,946))
    tile=frame[top:bottom,left:right]
    white=cv2.inRange(tile,(185,185,185),(255,255,255))
    stats=cv2.connectedComponentsWithStats(white)[2][1:]
    pages=stats[(stats[:,2]>=15)&(stats[:,2]<=19)&(stats[:,3]>=16)&(stats[:,3]<=20)
                &(stats[:,4]>=124)&(stats[:,4]<=178)]
    if len(pages)<2 or len(pages)>100:
        return ()
    centers=[]
    for px,py,_,_,area in pages:
        # 只从左页出发。两页之间必须有空隙，且面积不能相差过多。
        # 以实际页宽、页高和书缝配对。阴影可让两页起点错开，仍须同排并有独立菱形和底线。
        mates=pages[(np.abs(pages[:,0]-px-20)<=3)&(np.abs(pages[:,1]-py)<=3)&(np.abs(pages[:,4]-area)<=32)]
        if len(mates)!=1:
            continue
        mx,my,mw,_,_=mates[0]
        x,y=int((px+mx+mw-1)//2),int((py+my)//2+11)
        if not position.inside(x+left,y+top,(145,80,1756,946)):
            continue
        local=stats[(np.abs(stats[:,0]-x)<=18)&(np.abs(stats[:,1]-y)<=16)]
        def has(dx,dy,w,h,lo,hi):
            """相邻小部件位置容许两像素偏差，底边和菱形各自只许一处。"""
            valid=((np.abs(local[:,0]-x-dx)<=2)&(np.abs(local[:,1]-y-dy)<=2)
                   &(np.abs(local[:,2]-w)<=2)&(np.abs(local[:,3]-h)<=1)
                   &(local[:,4]>=lo)&(local[:,4]<=hi))
            return np.count_nonzero(valid)==1
        if not (has(-2,-12,5,6,11,27) and has(-1,5,3,4,4,15)
                and has(-14,9,13,3,21,47) and has(1,9,14,3,23,49)):
            continue
        # 相交的金色任务标志、五彩特效和亮白墙面都不能成为一对白页。
        if x<19 or y<12 or y+12>tile.shape[0] or x+20>tile.shape[1]:
            continue
        pixels=tile[y-12:y+12,x-19:x+20]
        if pixels.shape[:2]!=(24,39):
            continue
        ink=pixels[pixels.min(2)>184]
        if len(ink)<288 or np.ptp(ink.mean(0))>22:
            continue
        centers.append((x+left,y+top))
    return tuple(centers)


@_same_frame
def locate(frame):
    """在同一张实际截图上复用白标定位，移动或转向后的新截图必定重新识别。"""
    found=_locate(frame)
    # 近距离光环会短暂盖住书页。原判定失效时，只在暗边、双页、亮柱和两侧光弧均支持时接回。
    # 多个完整书本图形相冲突，不能选任意一个作为目标。
    if (not found and len(page_pairs(frame))<=1 and (candidate:=_bright(frame))
            and book_edges(frame,candidate.x,candidate.y) and ring_center(frame,candidate) is not None):
        found=candidate
    return found


def _locate(frame):
    """从标准客户区提取唯一的白色奖励标记，返回 Aim 或空。只做识别，不能单凭此结果输入。"""
    # 先检查六部分几何关系，背景的砖纹、过曝与文字不会改变闭合部件的位置。
    # 如果出现两处同样的图形必须停止，不允许用背景分数替用户选一个。
    pairs=page_pairs(frame)
    if len(pairs)>1:
        return None
    if pairs:
        px,py=pairs[0]
        x,y=round((px+.5)*.375-.5),round((py+.5)*.375-.5)
        key="left" if x<310 else "right" if x>410 else "backward" if y>235 else "forward"
        point=Aim(x,y,key,1.,center=(px,py))
        return point if rim_arrow(frame,point) else Aim(x,y,key,1.,distance(frame,x,y),(px,py))
    small = cv2.resize(frame, (720, 405), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    # 核心区域占四分之三，减少邻近发光、任务文字对轮廓的干扰。保留外圈以区分相似字形。
    outer = cv2.matchTemplate(gray, SHAPE, cv2.TM_CCOEFF_NORMED)
    core = cv2.matchTemplate(gray, SHAPE[2:-2, 1:-1], cv2.TM_CCOEFF_NORMED)
    scores = outer * .25 + core[2:-2, 1:-1] * .75
    # 实拍中金色任务菱形有时正好盖住奖励标记的右下角，整体分降到 0.772，上部仍约 0.86。
    # 只在原轮廓与上部笔画同时匹配时补认，后续仍要求唯一峰值、白色笔画与对比度。
    upper=cv2.matchTemplate(gray,SHAPE[:10,2:-2],cv2.TM_CCOEFF_NORMED)[:-3,2:-2]
    scores=np.where((scores>=.73)&(upper>=.835),np.maximum(scores,upper*.98),scores)
    # 屏幕边缘有固定菜单和状态栏。最靠边的指引实测仍在横向 97 到 623 之间。
    # 归一化至 720 宽时，边界仍按原分辨率每轴扩 150。保留完整模板，不能切负下标。
    pad=int(np.ceil(position.RADIUS*.375))
    scores[:max(0,32-pad)]=0
    scores[340+pad:]=0
    scores[:,:max(0,50-pad)]=0
    scores[:,650+pad:]=0
    _, score, _, (x, y) = cv2.minMaxLoc(scores)
    # 两条完整路径的方向帧均超过 0.88。给文字遮挡留出余量，排除两个相近峰值。
    scores[max(0,y-12):y+13,max(0,x-15):x+16] = 0
    if score<.72:
        return _bright(frame)
    # 近处强光会压低书页相关值。只在有屏外箭头且所有次峰都明确不是亮白图案时补认。
    similar_peak=score-scores.max()<.075
    patch=small[y:y+13,x:x+17]
    # 上半模板增益不能独自作证。两侧书页都要有独立亮笔画，否则只能用完整暗边另核。
    if patch.shape[:2]!=SHAPE.shape or any(
            part[mask>=6].mean()<145 for part,mask in
            ((patch[:,:8],SHAPE[:,:8]),(patch[:,9:],SHAPE[:,9:]))):
        return _bright(frame)
    white = patch[SHAPE >= 6].mean(axis=0)
    # 样本中心三色均值约 180 至 204，背景相差至少 60。发黄、过暗、低对比均不采信。
    if min(white) < 160 or np.ptp(white) > 27:
        return None
    if white.mean() - patch[SHAPE <= 2].mean() < 40:
        return _bright(frame)
    x, y = x+8, y+6
    # 奖励光柱刚好位于正中时整图匹配实测约 0.77。保留白色、唯一峰值及原强匹配门槛，
    # 对较弱的轮廓只允许两次独立读到正下方相同米数时补认，图标淡出不能单凭距离移动。
    weak=score<.79 or score-scores.max()<.085
    lateral=Aim(x,y,"left" if x<360 else "right",score)
    # 左侧任务文字可能遮住标记上缘。仅在已确认白色核心和候选峰值后复核近处下半部笔画。
    bottom=cv2.matchTemplate(gray[y-3:y+7,x-7:x+8],SHAPE[3:,1:-1],cv2.TM_CCOEFF_NORMED)[0,0]
    edge_ok=upper[y-6,x-8]>=.79 or (score>=.76 and bottom>.82)
    if weak and not edge_ok and score>=.74 and min(white)>=188 and score-scores.max()>=.09:
        edge_ok=book_edges(frame,x,y)
    if similar_peak:
        # 实拍拱门和路面高光使次峰差在 0.05 到 0.12 间波动。只有全部次峰都是暗纹、
        # 标记本身强匹配且正下方读到一致米数时才保留目标。双白标始终拒绝。
        if score>=.775 and min(white)>=186 and np.ptp(white)<=15 and edge_ok:
            nearby=np.argwhere(scores>=score-.075)
            if 0<len(nearby)<=16 and all(small[t:t+13,l:l+17][SHAPE>=6].mean()<145 for t,l in nearby):
                meters=distance(frame,x,y)
                if meters:
                    key="left" if x<310 else "right" if x>410 else "backward" if y>235 else "forward"
                    return Aim(x,y,key,score,meters)
        if (min(white)<190 or np.ptp(white)>12 or not edge_ok or not rim_arrow(frame,lateral)):
            # 必须同时命中同一中心的暗边轮廓，其他峰值或重复标记仍然拒绝。
            alt=_bright(frame)
            # 两种模板来自同一帧，必须主书页重叠，不能把邻近的另一枚白标认作本标。
            return alt if (alt and abs(alt.x-x)*2<SHAPE.shape[1] and abs(alt.y-y)*2<SHAPE.shape[0]
                           and (alt.meters is not None or rim_arrow(frame,alt))) else None
        candidates=np.argwhere(scores>=score-.075)
        if len(candidates)>16 or any(small[t:t+13,l:l+17][SHAPE>=6].mean()>=145 for t,l in candidates):
            return None
        return lateral
    # 屏外标记没有距离文字。实测脚手架背景使中心轮廓降至 0.77，用上部笔画和白色外箭头交叉复核。
    if (weak and score>=.725 and edge_ok and min(white)>=178 and np.ptp(white)<=15
            and rim_arrow(frame,lateral)):
        return lateral
    meters=distance(frame,x,y) if weak or position.inside(x*8/3,y*8/3,(778,0,1142,1079)) else None
    if weak and meters is None:
        return _bright(frame)
    # 以中间约 14% 为前进范围。目标位于身后的下半圆时反向走，位于两侧时先横移。
    key = "left" if x < 310 else "right" if x > 410 else "backward" if y > 235 else "forward"
    return Aim(x, y, key, score,meters)


# 原探索页的状态、战斗目标、中央标题、交互列和底部提示。中间区域包含周本已用的整列
# (915,474) 至 (1515,700)，并向下保留普通奖励弹窗的确认、取消行，不扫描整幅场景。
_SEEK_REGIONS=tuple(position.expand(box) for box in (
    (47,40,337,135),(30,216,430,311),(708,177,1197,307),
    (619,352,1540,705),(619,705,1380,858),(719,897,1240,1027)))
_CONFLICTS=("取消","确认","暂停","开启历练","进入历练","击败所有敌人","挑战失败",
            "放弃奖励","历练成功","消耗","花费","重新挑战","点击空白区域关闭")

@_same_frame
def seek_page(frame):
    """同一帧的交互、等待退场和安全离场共用分区。只返回原始证据，不保留步骤许可。"""
    return vision.sections(frame,_SEEK_REGIONS,vision.exploration(frame)).safe()



# 只用于战后探索场景的 F 行。周本的价签、真正提交领取的按钮不经这里放宽。
_REWARD_BOX=(1051,540,1153,590)
_REWARD_WORD="领取奖励"


def _caption(word):
    """命中完整提示或只漏、错、多一个字。F 键和图标有时被识字器并入行首。"""
    word=word.lstrip("FfＦｆ")
    if word.startswith(("不","未","已","去","无","否","放弃")) or word.endswith(("吗","否")):
        return False
    if word==_REWARD_WORD:
        return True
    if not re.fullmatch(r"[一-鿿]{3,5}",word):
        return False
    if len(word)==4:
        return sum(a==b for a,b in zip(word,_REWARD_WORD))>=3
    long,short=(word,_REWARD_WORD) if len(word)>4 else (_REWARD_WORD,word)
    return any(long[:i]+long[i+1:]==short for i in range(len(long)))


def _reward_row(label):
    """供原有周本精读使用。按 F 的普通交互与确认领取不共享判据。"""
    return bool(label and label.text==_REWARD_WORD and position.inside(label.x,label.y,_REWARD_BOX))


def _prompt_row(label):
    return bool(label and position.inside(label.x,label.y,_REWARD_BOX) and _caption(label.text))


def same_prompt(first,second):
    """对照同一行的语义。扩区或局部补读引起的字框平移不否决已定位的 F。"""
    return _prompt_row(first) and _prompt_row(second)


def _conflict(page):
    """只排除确有另一项动作的页面，说明文字和键帽不算第二个目标。"""
    return (page.blocking_notice() or page.conversation_prompt()
            or page.has(*_CONFLICTS,"开启对话","是否领取","获取2倍奖励"))


_ACTION=re.compile(r"^(?:[FfＦｆ])?(?:领取|放弃|进入|打开|交互|调查|对话|交谈|拾取|退出|挑战|前往|开启|离开|提交|查看|购买)")


def _other_action(page,target):
    support=target.bounds or target.sample
    for item in page.labels:
        if item is target or not position.inside(item.x,item.y,(1035,470,1330,690)):
            continue
        if (position.interaction_icon(item,target) or item.text in ("F","f")
                or not re.search(r"[一-鿿]{2}",item.text)):
            continue
        # 不同区域的 OCR 可能把同一行读成两个略有区别的字符串。
        area=item.bounds or item.sample
        if support and area:
            l,t,r,b=support
            x,y,u,v=area
            if (min(r,u)>max(l,x) and 2*(min(v,b)-max(t,y))>=min(v-y,b-t)
                    and (_caption(item.text) or item.text in _REWARD_WORD)):
                continue
        # 距离、回血横幅和场景说明不属于交互。只拦另一行奖励或可执行选项。
        if _caption(item.text) or (vision.PAGE_SCORE<item.confidence<=1 and
                _ACTION.match(item.text)):
            return True
    return False


def prompt(frame,page):
    """战后交接和返回菜单都以本帧实际 F 行为准，不再先要求大框逐字命中。"""
    if _conflict(page.safe()) or not page.world():
        return None
    if not (any(_prompt_row(t) for t in page.labels) or _key_visible(frame) or page.has("领取","奖励")):
        return None
    # 同框确认过的提示复用到导航；不把任意探索页上的「奖励」当成目标。
    label=interaction(frame)
    return label if label and not _other_action(page,label) else None


@_same_frame
def _key_visible(frame):
    """仅用于提前停步、拒绝冲突和启动局部核实。必须再读同行真文字才能交互。"""
    left,top,right,bottom=position.expand(position.INTERACTION_FIELD)
    return _stop_strip(frame[top:bottom,left:right])


@_same_frame
def interaction(frame):
    """只返回本帧探索场景的实读交互。移动时的刹车信号本身不提供按 F 依据。"""
    return _read_interaction(frame)


def reward_text(frame,minimum=.65,*,target=None):
    """完整领取文字限同一行。目标已实测时用字框，普通固定框缺字时才启用扩展区。"""
    if target is None:
        boxes=((1051,546,1153,584),(1059,547,1147,582),(1056,550,1151,578),(1053,551,1157,580))
        matches=[q for s,q in vision.words_at(frame,*boxes) if s=="领取奖励" and minimum<=q<=1]
        if len(matches)>=2:
            return min(matches)
        target=vision.local_label(frame,("领取奖励",),(1051,546,1153,584))
    if not _reward_row(target) or not locating.measured(target):
        return 0.
    l,t,r,b=target.bounds
    boxes=tuple((max(0,l-w),max(0,t-h),min(1920,r+w),min(1080,b+h)) for w,h in ((4,3),(8,5),(12,6)))
    matches=[q for s,q in vision.words_at(frame,*boxes) if s=="领取奖励" and minimum<=q<=1]
    return min(matches) if len(matches)>=2 else 0.


@_same_frame
def _interaction_band(frame):
    # 以游戏客户区的 F 栏为基准，同时包含相邻交互行。缺项才在原帧补读。
    return vision.sections(frame,(position.expand((905,455,1370,705)),)).safe()


def _from_key(frame):
    """以实测 F 键为锚读取右侧一行。文字框只供按键判断，绝不当作点击坐标。"""
    caps=position.f_glyphs(frame) or position.interaction_caps(frame)
    if len(caps)!=1:
        return None
    x,y=caps[0]
    box=(x+99,y-21,x+219,y+21)
    word,score=vision.words_at(frame,box)[0]
    if not (vision.PAGE_SCORE<score<=1 and _caption(word)):
        return None
    row=vision.Label(word,x+159,y,score,sample=box)
    return row if _prompt_row(row) else None


def _read_interaction(frame):
    """先读探索页当前行。完整文字一次通过，错一字借同排 F 键确认。"""
    key=_key_visible(frame)
    l,t,r,b=position.expand((1046,535,1159,596))
    if not key and cv2.countNonZero(cv2.inRange(frame[t:b,l:r],(161,161,161),(255,255,255)))<42:
        return None
    if not vision.exploration(frame):
        return None
    vision.require_frame(frame)
    page=_interaction_band(frame)
    if _conflict(page):
        return None
    rows=[item for item in page.labels if _prompt_row(item)]
    target=max(rows,key=lambda item:item.confidence,default=None)
    if target and _other_action(page,target):
        raise PromptDrift("奖励行旁还有其他交互，停步重新定位",reason="rw_choices")
    if target and vision.PAGE_SCORE<target.confidence<=1:
        if (target.text.lstrip("FfＦｆ")==_REWARD_WORD
                or any(position.linked_key(k,target.bounds) for k in position.interaction_caps(frame))):
            return target
    # 第一轮只有残字或行框没切出来时，才按真实键帽取小框。大框和小框择一成功即可。
    if target or key or page.has("领取","奖励"):
        extra=_from_key(frame)
        if extra:
            if _other_action(page,target or extra):
                raise PromptDrift("相邻交互仍未区分",reason="rw_choices")
            return extra
        # 场景说明有时也含“奖励”两个字。只为本行的残片停步，不挡住仍能定位的白标。
        if target or any(position.inside(t.x,t.y,_REWARD_BOX) and (
                t.text.lstrip("FfＦｆ") in ("领取","取奖","奖励","领奖","领取奖","取奖励")) for t in page.labels):
            raise PromptDrift("奖励行缺字或置信度不足，原地补读",reason="rw_text")
    return None


def rim_arrow(frame,aim):
    """区分屏外引导与真正的奖励位置。椭圆边缘需有向外的独立白色箭头，米数出现后不再转向。"""
    if aim is None or aim.meters is not None:
        return False
    # 多个转角的标记中心落在 720×405 画面的同一椭圆上。仅凭左右坐标会越过身后目标。
    dx,dy=aim.x-360,aim.y-202
    if not dx and not dy:
        return False
    # 以实标为中心的方框须与投影椭圆相交。沿中心射线回投会漏掉上下左右同时位移的四角。
    # 缩图反算时覆盖整格，仅有真实中心时直接换算。箭头仍须在本帧书页的外沿。
    if aim.center is None:
        ax,ay,pad=abs(dx),abs(dy),position.RADIUS*.375+.5
    else:
        ax,ay=(abs((v+.5)*.375-.5-c) for v,c in zip(aim.center,(360,202)))
        pad=position.RADIUS*.375
    nearest=(max(0,ax-pad)/268)**2+(max(0,ay-pad)/137)**2
    farthest=((ax+pad)/268)**2+((ay+pad)/137)**2
    if not nearest<=1<=farthest:
        return False
    # 箭头中心在原分辨率的图标外约 36 像素。要求亮白笔画独立成块，排除整片发光。
    factor=36/np.hypot(dx,dy)
    x=round((aim.x+.5)*8/3+dx*factor)
    y=round((aim.y+.5)*8/3+dy*factor)
    if x<15 or y<15 or x+16>1920 or y+16>1080:
        return False
    zone=frame[y-15:y+16,x-15:x+16]
    if zone.shape[:2]!=(31,31):
        return False
    white=(zone.min(2)>174)&(np.ptp(zone,axis=2)<46)
    _,_,parts,_=cv2.connectedComponentsWithStats(white.astype(np.uint8))
    return any(6<=w<=24 and 6<=h<=24 and 22<=size<=200 and size<w*h*.8
               for _,_,w,h,size in parts[1:])


def _near_ring(patch,light,reference,margin):
    """白标浮到上沿后，交叉核对光柱、亮心和两翼。输出只用于方向，不允许据此交互。"""
    # 近处实测光芯 13×13 均值约 238，粒子高光可比中心更亮。用约 150 像素高的
    # 连贯竖线先定位，不能用最亮粒子或整幅屏幕的横坐标代替环心。
    if min(light.shape)<155:
        return None
    core=cv2.blur(light,(13,13))
    spread=cv2.dilate(light,np.ones((1,13),np.uint8))
    support=cv2.boxFilter((spread>184).astype(np.float32),-1,(1,145),borderType=cv2.BORDER_CONSTANT)
    xx=np.arange(light.shape[1])
    valid=(core>=219)&(support>=.68)&(np.abs(xx-reference)<=margin)
    if not valid.any():
        return None
    scores=np.where(valid,core+support*55,-1.)
    candidates=[]
    for _ in range(5):
        _,best,_,(x,y)=cv2.minMaxLoc(scores)
        if best<0:
            break
        scores[:,max(0,x-35):x+36]=-1.
        if x<80 or x+80>=light.shape[1]:
            continue
        lo,hi=max(0,y-100),min(light.shape[0],y+100)
        # 蓝白环两翼会轮流闪亮，暗侧不能只剩孤立粒子。蓝白色、展开宽度和两侧亮带须同时成立。
        wings=(patch[lo:hi,max(0,x-132):x-18],patch[lo:hi,x+18:x+133])
        for wing in wings:
            blue,green,red=cv2.split(wing.astype(np.int16))
            glow=(red>=183)&(blue>=red+6)&(green>=red)
            if (glow.sum()<165 or glow.any(0).sum()<42 or glow.mean()>.72
                    or np.count_nonzero(wing.min(2)>=198)<62):
                break
        else:
            candidates.append(x)
    if not candidates or max(candidates)-min(candidates)>52:
        return None
    return candidates[0]


def ring_center(frame,aim):
    """在实读宝箱标志下方找光环亮心和亮柱，返回 720 宽坐标系中的横坐标，证据不全返回空。"""
    # 屏幕边缘的白标带箭头，投影未必正对光圈。只取图标下方约两侧各 216 像素，避开小地图和技能栏。
    x=round((aim.x+.5)*8/3)
    left,upper,right,bottom=position.expand((max(85,x-258),174,min(1835,x+258),704))
    top=max(upper,round((aim.y+.5)*8/3)+44)
    if bottom-top<92:
        return None
    patch=frame[top:bottom,left:right]
    light=patch.min(2)
    # 距离消失时图标可能已经投影到屏幕上沿。先看下方真实蓝白光柱，方向仍须相邻新帧一致。
    if not aim.meters and aim.y<137+position.RADIUS*.375:
        middle=_near_ring(patch,light,x-left,186+position.RADIUS)
        if middle is not None:
            return round((middle+left+.5)*.375-.5)
    # 国服手法本实测逆光天空区域仅有几十个全通道高亮像素，九米光环有数千个。
    # 单看明暗会把浅色天空误判成光柱，必须同时有窄亮心及两侧的横向光弧。
    if light.shape[1]<150 or np.count_nonzero(light>=242)<125:
        return None
    band=cv2.blur(light.astype(np.float32),(5,9))
    # 左右 39 像素同时比中心暗。用约 100 像素的竖带覆盖粒子断点，九米实测差值约 11 至 14。
    ridge=band[:,39:-39]-np.maximum(band[:,:-78],band[:,78:])
    glow=cv2.blur(np.maximum(ridge,0)*(band[:,39:-39]>210),(5,101))
    # 将横向查找限制在同一标志的投影附近，避免被人物头发、栏杆或相邻标记吸引。
    margin=(94 if aim.meters else 186)+position.RADIUS
    l=max(0,x-left-39-margin)
    r=min(glow.shape[1],x-left-39+margin+1)
    if r<=l:
        return None
    _,peak,_,(cx,cy)=cv2.minMaxLoc(glow[:,l:r])
    if peak<7.0:
        return None
    cx+=39+l
    rows=light[max(0,cy-110):cy+78]
    # 光圈两侧至少有一段亮弧。焦点在白色主体内，孤立竖线不作为目标。
    left_arc=rows[:,max(0,cx-129):cx-13]
    right_arc=rows[:,cx+14:cx+130]
    if (np.count_nonzero(rows[:,cx-11:cx+12]>=230)<54
            or min(np.count_nonzero(left_arc>=236),np.count_nonzero(right_arc>=236))<47):
        return None
    return round((cx+left+.5)*.375-.5)


def _same_column(a,b):
    """同一缩图横坐标表示一段原图像素。比较两段最近端，避免 150 映成 57 格后被退回。"""
    left,right=sorted((a,b))
    return (8*right+1)//3-(8*(left+1)-2)//3<=position.RADIUS


def _in_view(first,frame,old,aim):
    """以两帧一致的距离、光圈或内场图标确认方向。返回横坐标及依据，贴边的箭头本身不能放行走路。"""
    # 双框识别到米数时标志已在视野里。相差一米容纳角色松键后的惯性，绝不用米数发交互键。
    if old.meters and aim.meters and abs(old.meters-aim.meters)<=1:
        return aim.x,"距离"
    a=ring_center(first,old)
    b=ring_center(frame,aim)
    # 以新的宝箱为锚。整组偏移不改变光圈相对位置，独自漂走的另一束光仍不可作证。
    if (a is not None and b is not None and old.same_marker(aim)
            and _same_column(a-old.x,b-aim.x)):
        return b,"光圈"
    # 个别地图有树影或逆光，距离文字可能漏读。椭圆内部的稳定实标不受屏外方向压缩。
    # 图标贴边时即便箭头因天空过亮而读不到，仍按屏外目标处理。
    if all(((v.x-360)/268)**2+((v.y-202)/137)**2<.83 for v in (old,aim)):
        return aim.x,"画面内宝箱"
    return None


def _turn_amount(ctx,aim,in_view,side):
    """按视野及横向误差计算一次转镜量。屏外朝一侧连续转向，进入视野后只做小角度对齐。"""
    # 转镜经过背面时指针可先远离中心再回正。按已核过的转向继续，不按角标的瞬时偏差反向横跑。
    bound=vars(ctx).get("_seek_stage") and ctx._seek_stage==vars(ctx).get("last_dungeon")
    limit=4000 if bound or ctx.task_id=="reward_reach" else 1600
    if not in_view:
        return side*min(limit,3600)
    offset=in_view[0]-356
    # 缩小图的中心约为 360，略向人物侧修正。最后一小段不采用大幅搜索速度。
    return (1 if offset>0 else -1)*min(limit,1600,max(260,round(abs(offset)*9)))


def _stop_strip(band):
    """持键时只判断是否有必要松开。不可据此按 F、认定选项或领取。"""
    left,top,right,bottom=position.expand(position.INTERACTION_FIELD)
    if getattr(band,"shape",None)!=(bottom-top,right-left,3):
        raise SeekChanged("移动观察条带尺寸变化，停止本步")
    # 与控制器共用本轮取景原点，键帽中心 (945,565)。先找实际前景连通域，
    # 再核对整枚暗底和 F 的左竖、上横、中横、右下留空，不能用门牌上的任意亮点充当键。
    x0,y0=945-left,565-top
    pad=position.RADIUS
    # 原键帽 21×21，字形随字体及抗锯齿略偏。保留完整外沿，不裁断端点和四角。
    key=band[:,:x0+pad+21]
    mask=cv2.inRange(key,(0,0,146),(255,255,255))
    _,labels,parts,_=cv2.connectedComponentsWithStats(mask)
    x,y,w,h,area=parts[1:].T
    cx,cy=x+w//2,y+h//2
    possible=((w>=3)&(w<=18)&(h>=6)&(h<=21)&(w*3>=h)&(w<=h+2)&(area>=5)&(area<w*h*.85)
              &(np.abs(cx-x0)<=pad+3)&(np.abs(cy-y0)<=pad+3))
    if not possible.any():
        return False
    # 外框中心与字芯可差几个笔画像素。只在原中心允许范围内核暗底，避免扩大位移。
    dark=cv2.integral((key.sum(axis=2,dtype=np.uint16)<240).astype(np.uint8))
    col=np.clip(cx,x0-pad,x0+pad)
    row=np.clip(cy,y0-pad,y0+pad)
    ids=np.flatnonzero(possible)
    left,right=col[ids]-10,col[ids]+11
    top,bottom=row[ids]-10,row[ids]+11
    count=dark[bottom,right]-dark[bottom,left]-dark[top,right]+dark[top,left]
    for i in ids[count>=.45*441]:
        glyph=labels[y[i]:y[i]+h[i],x[i]:x[i]+w[i]]==i+1
        # 以笔画自身尺寸分区。F 的竖笔横跨三段，上横和中横须伸出，底部不能封口。
        width,height=int(w[i]),int(h[i])
        stem=(width+1)//2
        third=height//3
        if (glyph[:,:stem].any(1).sum()<height*.78
                or glyph[:third].sum(1).max()<width*.60
                or glyph[third:height-third].sum(1).max()<width*.44
                or not glyph[third:height-third,stem:].any()
                or glyph[-third:,stem:].sum()>max(1,third*width//10)):
            continue
        if _stop_caption(band,int(col[i]),int(row[i])):
            return True
    return False


def _stop_caption(band,cx,cy):
    """只查同一键帽右方的笔画。最短两字的购买、进入也可停步，不要求占满四字框。"""
    # 旅馆实测左沿相对键心约 110（85..136），奖励行约 106，常见字高 26。
    # 取首两三字及上下留白，合并短断笔。要求同排至少两组有内部空隙的字芯，
    # 排除白墙、单个礼物轮廓和落在不同行的亮点。不在持键路径调用 OCR。
    tile=band[cy-22:cy+23,cx+79:cx+202]
    ink=cv2.inRange(tile,(161,161,161),(255,255,255))
    if cv2.countNonZero(ink)<42:
        return False
    strokes=cv2.morphologyEx(ink,cv2.MORPH_CLOSE,np.ones((3,3),np.uint8))
    parts=cv2.connectedComponentsWithStats(strokes)[2][1:]
    for x,y,w,h,_ in parts:
        if not (8<=h<=35 and w>=3 and y<=25 and y+h>=20 and 3<=x<=61):
            continue
        # 横画连成整行或偏旁分离时，均以实际高度估计字距。右侧须仍有同行文字，
        # 两侧各需多条明暗交界，不能把一个实心高光和另一颗星拼成一行。
        unit=max(13,min(29,int(h)))
        strip=ink[y:y+h,x:x+2*unit]
        if strip.shape[1]<2*unit:
            continue
        for block in (strip[:,:unit],strip[:,unit:]):
            filled=cv2.countNonZero(block)
            if (filled<max(10,unit*h*.035) or filled>unit*h*.8
                    or np.count_nonzero(block[:,1:]!=block[:,:-1])<h
                    or np.count_nonzero(block.any(1))<h*.5):
                break
        else:
            return True
    return False



def advance(ctx,key,duration):
    """按住一个短步，间隔约 30 毫秒看一次交互区域。出现疑似提示即松键，不在移动时做文字识别。"""
    if key not in DIRECTIONS or not 0<duration<=.68:
        raise ValueError("找奖励只允许在一次短步内移动")
    with ctx.hold(key):
        end=time.monotonic()+duration
        # 每步最多 28 次，避免时钟异常时无界采样，所有退出和异常都会松开本方向。
        for _ in range(28):
            left=end-time.monotonic()
            if left<=0:
                return
            ctx.wait(min(.028,left))
            if time.monotonic()>=end:
                return
            if _stop_strip(ctx.interaction_search_strip()):
                return


class PromptDrift(SeekChanged):
    """交互暂未成行，记录能让下一步区分问题的固定原因。"""
    def __init__(self,message,*,reason="rw_cover"):
        super().__init__(message)
        self.reason=reason


class _Reposition(RuntimeError):
    """看护已撤销且确认未发的这一步。只回原寻奖预算重新定位。"""


def _motion(ctx,error,*,sent_count,interaction=False):
    """只能使用引发撤销的复核帧。正常刹车、焦点等待或无图事件不补拍旧图。"""
    if not interaction or not sent_count:
        from modules.recovery import failure_scene
        note=failure_scene.recorded(error)
        history=getattr(ctx,"run_record",None)
        # 同一异常已经保留原图时，未按下的 F 和转镜一样只更新进度。已发出的 F 仍单独核对。
        if isinstance(error,RewardInView) or failure_scene.pending_frame(history,error,"motion") or (
                note and note.code=="motion"
                and note.run is getattr(history,"_scene_run",None)
                and note.number==getattr(history,"_scene_seq",None)):
            record_reward(ctx,"rw_focus" if isinstance(error,SeekRefocus) else "rw_recheck")
            return
    frame=getattr(error,"frame",None)
    if frame is None and error.__cause__ is not None:
        frame=getattr(error.__cause__,"frame",None)
    # 条带尺寸异常、临按过期等有时没有可用的完整图。只记原因和投递数，不回填上一帧。
    incidents.signal(ctx,"motion",frame=frame,error=error,text_only=frame is None,expected="领取",
                     action="交互" if interaction else "自动导航",sent_count=sent_count,
                     target_valid=False,can_repeat=False,pending=interaction and sent_count>0)
    record_reward(ctx,"rw_focus" if isinstance(error,SeekRefocus) else "rw_recheck")



def _press_open(ctx,frame,repeated):
    """按 F 只打开选择页。临按撤销未送达可重新定位，已送达必须先读后继。"""
    # 首次识读若跨过看护重新同步，直接用已有的就地重定位，不先拿失效图试按一次。
    if not ctx.can_reuse(frame) or ctx._watch.held.active:
        record_reward(ctx,"rw_recheck")
        raise _Reposition("领取提示需重新定位，未按 F")
    ctx._seek_marker=None
    ctx._seek_prompt=frame
    sent=ctx.delivered
    try:
        record_reward(ctx,"rw_repress" if repeated else "rw_open")
        ctx.key("interact",.065)
    except SeekChanged as error:
        _motion(ctx,error,sent_count=ctx.delivered-sent,interaction=True)
        if ctx.delivered==sent and not vars(ctx).get("_reward_opened"):
            raise _Reposition("交互尚未送达，撤销旧提示") from error
        if ctx.delivered!=sent+1:
            raise RuntimeError("交互发送状态不清，未重复按 F") from error
    finally:
        ctx._seek_prompt=None
        if ctx.delivered!=sent:
            ctx._reward_opened=True
    if ctx.delivered!=sent+1:
        incidents.signal(ctx,"dungeon_return",pending=True)
        raise RuntimeError("未核实打开选项的投递次数，未再按 F")
    record_reward(ctx,"rw_opened")


def _finish(ctx,frame,label,steps,open_options,*,budget=None):
    """复用本场 F 行，实际按键仍由输入层检查新图。检查未打开才允许补按一次。"""
    from modules.dungeon.repeat import supplies
    # 已经走到交互点，移动时限不再阻挡按键和回读。仍响应任务时限、F9 和窗口变更。
    ctx.check()
    if not label or vars(ctx).get("_reward_opened"):
        incidents.signal(ctx,"dungeon_return",frame=frame)
        raise PromptDrift("奖励已打开或原提示失效，未按 F")
    record_reward(ctx,"rw_prompt" if label.text==_REWARD_WORD else "rw_similar")
    reading.evidence(ctx,frame,"领取",_REWARD_BOX,target=label if label.bounds else None,checked=True,target_valid=True)
    if not open_options:
        record_reward(ctx,"rw_arrived")
        return f"已走 {steps} 步，已到奖励点，未打开选项、未领取"

    if budget is None:
        budget=SeekBudget.begin(ctx)
    while budget.presses<2:
        # 未送达才重定位。两次实际送达共用本场计数，原关传送找回同一奖励也不会重置。
        try:
            _press_open(ctx,frame,bool(budget.presses))
        except _Reposition:
            def locate_original(image):
                try:
                    current=interaction(image)
                except PromptDrift:
                    return None
                return current if same_prompt(label,current) else None
            fresh=reading.confirmed(ctx,locate_original,deadline=min(ctx.end,time.monotonic()+3))
            if not fresh:
                raise Unreachable("原交互已移动且暂未找回，转交原场恢复")
            frame,label=ctx._frame,fresh
            _press_open(ctx,frame,bool(budget.presses))
        budget.presses+=1
        with click_result.outcome(ctx) as outcome:
            if supplies.wait_offer(ctx,original=label):
                outcome.confirm(ctx._frame)
                record_reward(ctx,"rw_offer")
                return f"已走 {steps} 步，打开了奖励选择页，未领取"
            # wait_offer 已排除报价及展开动画，并在本次输入后的新帧认回同一行。
            frame=ctx._frame
            ctx._reward_opened=False
            ctx._reward_panel=None
            outcome.code="same_page"
            outcome.fail(frame)
        if budget.presses<2:
            ctx.log("奖励选项未打开，原场领取提示仍在，补按一次 F")
            ctx.check()
    record_reward(ctx,"rw_failed")
    raise PromptExhausted("补按 F 仍在原奖励点，转交副本重进")


@_same_frame
def restoring(frame):
    """战后回血横幅会盖住书本。仅当白标丢失时读顶部，不能据此认定胜利或交互。"""
    labels=vision.measured_labels(frame,(728,127,1192,200))
    wording="".join(row.text for row in labels if vision.PAGE_SCORE<row.confidence<=1)
    return sum(word in wording for word in ("所有角色","生命值","恢复"))>=2


def _reward_transition(ctx,budget):
    """共用同一段过渡等待。只决定是否立即取新图，不能按旧坐标行动或延长寻奖总时限。"""
    start=time.monotonic()
    # 狼王停步四秒后仍在显示回血横幅。只有确实看到横幅才继续等，F 或白标一出现就返回。
    until=min(start+5.2,budget.deadline(ctx))
    recheck=start+.75

    def covered(image):
        nonlocal recheck
        now=time.monotonic()
        if not budget.steps or now>=until or not vision.exploration(image):
            return False
        if now<recheck:
            return True
        # 同一条提示持续显示时只间歇补读标题，每帧仍先找交互和白标。
        if restoring(image):
            recheck=now+.8
            return True
        return False

    return covered,until


# 原标在等待 F 的过程中已重新出现，只能回主循环重新定位，不代表到达或领取。
def _late_prompt(ctx,budget,open_options):
    """已确认交互返回结果文字，白标重现返回 False，超时仍无依据返回 None。"""
    record_reward(ctx,"rw_prompt_wait")
    def probe(frame):
        budget.check(ctx)
        try:
            target=interaction(frame)
        except PromptDrift:
            return None
        if target:
            return frame,target
        # 交互已退场、探索和唯一原标已恢复。只结束等字，回原预算用相邻新帧重算方向。
        if vision.exploration(frame) and locate(frame) and not _possible_reward(frame):
            vision.require_frame(frame)
            page=seek_page(frame)
            if (page.world() and not page.battle_objective()
                    and not _conflict(page) and not page.has("领取奖励","放弃","是否")):
                return frame,None
        return None

    covered,until=_reward_transition(ctx,budget)
    found=reading.confirmed(ctx,probe,deadline=budget.deadline(ctx),code="dungeon_return",
                            waiting=covered,transition_until=until)
    if found:
        if found[1] is None:
            record_reward(ctx,"rw_recheck")
            return False
        return _finish(ctx,*found,budget.steps,open_options,budget=budget)
    return None



def map_shift(before,after):
    """跟踪小地图环带内的地标角点。返回典型位移的像素数，纹理不足时返回空。"""
    # 国服 1080p 左上小地图中心约为 (190,142)，忽略中央人物箭头、外框和表盘外的图标。
    def tile(image):
        # 圆环本身移动时两帧分别重新定位，不能把 UI 的平移计为人物位移。
        l,t,r,b=position.expand((78,30,302,254))  # 最大圆半径 112，端点取景须容纳轮廓。
        gray=cv2.cvtColor(image[t:b,l:r],cv2.COLOR_BGR2GRAY)
        circles=cv2.HoughCircles(cv2.GaussianBlur(gray,(5,5),1.2),cv2.HOUGH_GRADIENT,
                                 1.2,70,param1=110,param2=46,minRadius=72,maxRadius=112)
        if circles is None:
            return None
        hits=[(round(float(x))+l,round(float(y))+t) for x,y,_ in circles[0]
              if position.near(x+l,y+t,190,142)]
        if len(hits)!=1:
            return None
        x,y=hits[0]
        box=position.shift((118,70,262,214),x-190,y-142)
        if not box:
            return None
        x1,y1,x2,y2=box
        return cv2.cvtColor(image[y1:y2,x1:x2],cv2.COLOR_BGR2GRAY)
    a,b=tile(before),tile(after)
    if a is None or b is None:
        return None
    mask=np.zeros_like(a)
    cv2.circle(mask,(72,72),66,255,-1)
    cv2.circle(mask,(72,72),22,0,-1)
    points=cv2.goodFeaturesToTrack(a,36,.025,7,mask=mask)
    if points is None or len(points)<6:
        return None
    # 只在疑似卡住时计算；丢弃误匹配和闪动的小图标，静止边缘不会贡献虚假的进度。
    found,valid,err=cv2.calcOpticalFlowPyrLK(a,b,points,None,winSize=(15,15),maxLevel=2)
    if found is None:
        return None
    used=(valid.ravel()!=0)&(err.ravel()<18)
    if used.sum()<6:
        return None
    coords=points[used].reshape(-1,2)-72
    moved=found[used].reshape(-1,2)-72
    # 地图方向跟随视角时转动不代表前进。用地标与中心的半径变化消除绕中心旋转。
    return float(np.median(np.abs(np.linalg.norm(moved,axis=1)-np.linalg.norm(coords,axis=1))))


class Unreachable(RuntimeError):
    """已明确判定本场寻路异常。出口由公共层审核，仅传回错误。"""

class PromptExhausted(Unreachable):
    """打开选项未成功，原场补按已用尽。交给副本重进，不再重复交互。"""


@dataclass
class SeekBudget:
    """保存一次寻奖的起点、初始失焦等待量、已核实奖励时的焦点序号和累计操作数。"""
    start: float
    waited: float
    verified_epoch: int | None
    steps: int = 0
    turns: int = 0
    presses: int = 0

    @classmethod
    def begin(cls,ctx):
        """从本场首次定位开始计时。只有新战斗或独立任务才可创建，传送找回同一奖励不另计。"""
        return cls(time.monotonic(),vars(ctx).get("focus_waited",0.),None)

    def deadline(self,ctx):
        """当前有效的原寻路截止时间，不能因补读而增加动作或有效时长。"""
        return self.start+MAX_SECONDS+vars(ctx).get("focus_waited",0.)-self.waited

    def check(self,ctx):
        """检查控制器急停和本轮有效寻路时长。只扣除实际等待焦点的时间，超时抛错停步。"""
        ctx.check()
        paused=vars(ctx).get("focus_waited",0.)-self.waited
        if time.monotonic()-self.start-paused>=MAX_SECONDS:
            incidents.signal(ctx,"timeout")
            record_reward(ctx,"rw_time_limit")
            raise Unreachable("寻找奖励已到时间上限，停止移动，没有交互")

def seek(ctx, *, open_options=True, budget=None):
    """按授权接近或打开选项。战后入口带来本场累计额度，独立寻路另建额度且必须先见到白标。"""
    if budget is None:
        budget=SeekBudget.begin(ctx)
    task,stage,phase=ctx.task_id,vars(ctx).get("last_dungeon"),ctx.phase
    game,epoch=ctx.game,ctx.focus_epoch
    expected=vars(ctx).get("_seek_stage")
    ledger=vars(ctx).get("ledger")
    ledger_owner=getattr(ledger,"owner",None)
    session=vars(ctx).get("energy_session")
    owner=getattr(session,"key",None)
    for attempt in range(retrying.MAX_RETRIES+1):
        budget.check(ctx)
        if attempt:
            if not retrying.wait_retry(ctx,attempt,deadline=budget.deadline(ctx),report=False):
                break
            budget.check(ctx)
            if (ctx.phase!=phase or ctx.task_id!=task or vars(ctx).get("last_dungeon")!=stage
                    or vars(ctx).get("_seek_stage")!=expected or ctx._watch.held.active
                    or ctx.game is not game and not ctx.same_read_scope(game,epoch)
                    or vars(ctx).get("ledger") is not ledger or getattr(ledger,"owner",None)!=ledger_owner
                    or ledger and ledger.pending()
                    or vars(ctx).get("energy_session") is not session or getattr(session,"key",None)!=owner
                    or ctx.focus_pending.is_set() or vars(ctx).get("_reward_opened") or ctx._committing
                    or vars(ctx).get("_payment") is not None or vars(ctx).get("_reward_quote") is not None
                    or vars(ctx).get("cost_token") is not None or getattr(ctx.run_record,"pending",None)):
                incidents.signal(ctx,"dungeon_return",pending=True)
                raise RuntimeError("原场寻奖凭据或输入状态变化，未继续移动或交互")
            game,epoch=ctx.game,ctx.focus_epoch
        try:
            # 战斗刚交接的奖励帧只作观察起点。新动作、换代或未发重定位后均须另取。
            first=(ctx._frame if not attempt and expected and expected==stage
                   and budget.verified_epoch==ctx.frame_epoch==ctx.focus_epoch else None)
            return _approach(ctx,open_options=open_options,budget=budget,initial=first)
        except _Reposition:
            continue
        except (PromptDrift,vision.TimedOverlay) as error:
            incidents.signal(ctx,"dungeon_return",frame=getattr(error,"frame",None),error=error)
            raise
    raise Unreachable("原场寻奖临按多次变化，交给副本纠错")

def _target(ctx,budget,*,initial=None,after_motion=False):
    """只在松键后找同一白标的相邻双帧，遇到清楚的领取提示立即交给交互核验。"""
    previous=None
    reason="rw_scene"
    blocked=None

    def probe(frame):
        nonlocal reason,blocked
        budget.check(ctx)
        reason="rw_scene"
        if not vision.exploration(frame):
            vision.require_frame(frame)
            return None
        try:
            label=interaction(frame)
        except PromptDrift as error:
            reason=error.reason
            record_reward(ctx,reason)
            # 同一处歧义已经局部补读，又在新帧复现时，换恢复路径，不把五轮延时原样跑遍。
            if blocked==reason:
                return frame,error,None
            blocked=reason
            return None
        blocked=None
        if label:
            return frame,label,None
        aim=locate(frame)
        if not aim:
            reason="rw_ambiguous" if len(page_pairs(frame))>1 else "rw_missing"
            return None
        return frame,None,aim

    def same(first,last):
        nonlocal previous,reason
        if not first[2].same_marker(last[2]):
            reason="rw_moving"
            return False
        previous=(first[0],first[2])
        return True

    # 走到宝箱面前，图标会先消失，随后才显示 F。松键就地等提示，不以猜测代按。
    covered,until=_reward_transition(ctx,budget)
    def clearing(image):
        return reason=="rw_missing" and covered(image)
    # 转镜或松开前进键后，人物仍可能向前滑动。两张都找到唯一白标才保留后者，
    # 连同一张新图判断是否停稳。此处只移交观察起点，不能据此走路或按 F。
    def coasting(first,last):
        if first[2] is None or last[2] is None:
            return False
        ctx.log("奖励寻路 · 松开后标记仍在移动，沿用新位置等停稳")
        return True

    found=reading.confirmed(ctx,probe,initial=initial,deadline=budget.deadline(ctx),same=same,pause=.05,
                            ready=lambda item:item[1] is not None,code="dungeon_return",waiting=clearing,
                            transition_until=until,handoff=coasting if after_motion else None)
    if found:
        if isinstance(found[1],PromptDrift):
            found[1].frame=found[0]
            raise found[1]
        return (*found,previous)
    budget.check(ctx)
    record_reward(ctx,reason)
    if reason=="rw_missing" and (budget.verified_epoch==ctx.focus_epoch or budget.steps or budget.turns):
        record_reward(ctx,"rw_lost")
        raise Unreachable("停步补读后宝箱和领取提示均已离开视野")
    if reason in ("rw_cover","rw_choices","rw_text"):
        raise PromptDrift("交互行仍未出现，未按 F",reason=reason)
    raise Unreachable("本场奖励标志未稳定，交给副本纠错")



def _approach(ctx,*,open_options,budget,initial=None):
    """仅凭本场实际宝箱、光圈和领取提示寻路。先转向，再走短步，丢标交回原本处理。"""
    epoch=ctx.focus_epoch
    anchor=last=None
    stuck=unread=0
    # 确认当前标记后使用同一侧连续转向，转完重新找两帧。换前台、角色移步后都清掉旧方向。
    side=0
    # 实机曾在移步后以最大步幅连续转镜 21 次，反复看到相同的边缘标志。
    # 只保留这一站的坐标。回到相近位置就减小步幅，不以边缘箭头替代光圈或距离。
    sweep=[]
    ring_wait=0
    after_motion=False
    while True:
        budget.check(ctx)
        frame,label,aim,previous=_target(ctx,budget,initial=initial,after_motion=after_motion)
        after_motion=False
        initial=None
        # _target 内的公共补读本身也可经历同窗平移。只沿用总时限和已走步数。
        if ctx.focus_epoch!=epoch:
            epoch=ctx.focus_epoch
            anchor=last=None
            stuck=unread=side=ring_wait=0
            sweep.clear()
            record_reward(ctx,"rw_focus")
        if label:
            return _finish(ctx,frame,label,budget.steps,open_options,budget=budget)
        first,old=previous
        budget.verified_epoch=epoch
        # 领取栏正在淡入时停步补读，只传真正核实的文字给交互入口。
        if _possible_reward(frame):
            record_reward(ctx,"rw_chest")
            result=_late_prompt(ctx,budget,open_options)
            if result:
                return result
            if result is False or ctx.focus_epoch!=epoch:
                continue
            incidents.signal(ctx,"dungeon_return")
            raise PromptDrift("交互位置未能读清，转交副本纠错",reason="rw_choices")
        view=_in_view(first,frame,old,aim)
        # 光弧扫过时亮心可能暂缺一帧。单帧只让角色停下补证，不能按它迈步，也不要立刻大幅转身。
        if (not view and ring_wait<2 and not aim.meters and aim.y<137+position.RADIUS*.375
                and (ring_center(frame,aim) is not None or ring_center(first,old) is not None)):
            ring_wait+=1
            ctx.wait(.12)
            continue
        ring_wait=0
        # 只有光柱双帧匹配才记光圈。距离文字、画面内图标和边缘方向都只说明宝箱标记稳定。
        record_reward(ctx,"rw_ring" if view and view[1]=="光圈" else "rw_chest")
        near=bool(anchor is not None and last and last[0].meters and last[0].meters<=6)
        # 靠近时光圈可能先被人物遮住，随后才弹出 F。原地多读一次，不能在交互淡入时又大幅转身。
        if (not view and anchor is not None and last and last[1][1]=="光圈"
                and abs(aim.x-356)<=46 and _same_column(aim.x,last[0].x)):
            if result:=_late_prompt(ctx,budget,open_options):
                return result
            anchor=last=None
            continue
        # 一步内从距离文字过渡到近身上沿小箭头，只容许一次正前方补步，不能向未知方向持续移动。
        if (not view and near and aim.y<=95+position.RADIUS*.375 and abs(aim.x-356)<=44
                and _same_column(last[0].x,aim.x) and (aim.y<=95 or rim_arrow(frame,aim))):
            view=(aim.x,"近距衔接")
        aligned=view and abs(view[0]-356)<=(54 if aim.meters else 46)
        if not aligned:
            # 实测最后半步松开时白标会提到画面上沿，随后才出现 F。仅在近身准备转镜时
            # 给交互一次出现的机会。先清除上一小步的定位，避免沿用旧朝向或反复等同一帧。
            if (anchor is not None and last and (near or last[1][1]=="光圈")
                    and not aim.meters and aim.y<95+position.RADIUS*.375):
                anchor=last=None
                ctx.wait(.17)
                continue
            if budget.turns>=MAX_TURNS:
                incidents.signal(ctx,"dungeon_return")
                record_reward(ctx,"rw_turn_limit")
                raise Unreachable("原地转向后仍未对准宝箱")
            if not side or view:
                side=1 if aim.x>=360 else -1
            delta=_turn_amount(ctx,aim,view,side)
            if view:
                sweep.clear()
            else:
                # 720 宽坐标系。相近的历史方位只用于缩短下一步转镜，不否决新定位。
                # 先给足三次大幅转镜，若连续八次无入画证据或回到已看过的方向，改作短扫。
                seen=len(sweep)>=3 and any(abs(x-aim.x)<=22 and abs(y-aim.y)<=22 for x,y in sweep[:-1])
                # 燃烧实验最后一步曾在正前方短暂看不到光柱，整段转向后又反转三次。
                # 已靠近且白标仍在正前上方，只微调，重新看到光圈或距离后才继续走。
                overhead=(budget.steps and not aim.meters and aim.y<=95+position.RADIUS*.375
                          and abs(aim.x-356)<=100)
                if seen or len(sweep)>=8 or overhead:
                    # 贴近正前方时只转一个小段。大步交替小步，避免总在相同角度采样。
                    limit=720 if abs(aim.x-356)<=100 else (1350 if len(sweep)%2 else 1980)
                    delta=side*min(abs(delta),limit)
                    record_reward(ctx,"rw_fine")
            # 按下前的指针回正、失焦与首帧撤销都不是已转向。只按实际发出的分段记次，
            # 途中提前刹车仍算一次，原总时间、分段上限和角度边界不变。
            before=ctx.camera_segments
            refocused=False
            ctx._seek_marker=frame
            try:
                record_reward(ctx,"rw_turn")
                ctx.turn(delta)
                record_reward(ctx,"rw_turned")
            except SeekRefocus as error:
                _motion(ctx,error,sent_count=ctx.camera_segments-before)
                if ctx.camera_segments==before:
                    raise _Reposition("回正前未发出转镜，重认原标") from error
                refocused=True
                side=0
                sweep.clear()
            except SeekChanged as error:
                _motion(ctx,error,sent_count=ctx.camera_segments-before)
                # 朝向已经合适或交互已出现是正常进展。不消耗公共故障重试，在原循环取新图。
                if ctx.camera_segments==before and not isinstance(error,RewardInView):
                    raise _Reposition("转镜前目标已变，重认原标") from error
            finally:
                ctx._seek_marker=None
                if ctx.camera_segments>before:
                    budget.turns+=1
                    after_motion=not refocused
                    if not refocused and not view:
                        sweep.append((aim.x,aim.y))
            if ctx.camera_segments>before and (budget.turns<=3 or budget.turns%4==0):
                ctx.log(f"奖励寻路 · 第 {budget.turns} 次转镜，发出 {ctx.camera_segments-before} 段，宝箱 ({aim.x}, {aim.y})")
            # 转向后旧的近距方位已经失效，必须重新看到实际光圈或内场标记。
            anchor=last=None
            ctx.wait(.11)
            continue
        side=0
        sweep.clear()
        if budget.steps>=MAX_STEPS:
            incidents.signal(ctx,"dungeon_return")
            record_reward(ctx,"rw_step_limit")
            raise Unreachable("本场寻路已到保护步数，未交互")
        # 同一标记刚从 20→18→16 米，贴近的图标中心几乎不动，小地图纹理不足也不应判卡住。
        # 两次均读清米数、步距合理且方向持续一致时，以实际接近为准。近距离仍观察 F 并即时松键。
        nearer=(last and aim.key==last[0].key and aim.meters and last[0].meters
                and 0<last[0].meters-aim.meters<=5)
        if last and anchor is not None and not nearer and aim.close(last[0],radius=6):
            moved=map_shift(anchor,frame)
            if moved is None:
                unread+=1
            elif moved<1.15:
                stuck+=1
            else:
                stuck=unread=0
        else:
            stuck=unread=0
        if unread and stuck+unread>=3:
            # 缺少地图纹理先补看交互和距离，没有进展才交给原关纠错。
            def progress(image):
                if ctx.focus_epoch!=epoch:
                    return True
                try:
                    if interaction(image):
                        return True
                except PromptDrift as error:
                    # 与 _target 一样，提示尚未成行时停在原地，用本轮剩余时间只读补证。
                    incidents.signal(ctx,"read",frame=image,error=error)
                    return None
                marker=locate(image) if vision.exploration(image) else None
                if not marker:
                    return None
                if (marker.key==last[0].key and marker.meters and last[0].meters
                        and 0<last[0].meters-marker.meters<=5):
                    return True
                shift=map_shift(anchor,image)
                return True if shift is not None and shift>=1.15 else None
            if not reading.confirmed(ctx,progress,initial=frame,deadline=budget.deadline(ctx),code="dungeon_return"):
                raise Unreachable("连续短步后仍未读到位移或交互，转交副本纠错")
            anchor=last=None
            stuck=unread=0
            continue
        if stuck>=3:
            incidents.signal(ctx,"dungeon_return")
            record_reward(ctx,"rw_stalled")
            raise Unreachable("已对准但连续短步没有前进")
        # 第一次采用短步。九米实测每段最多前进约四米，四米内随时观察 F 提示，禁止盲走。
        # 光圈对正时连走三个 0.25 秒仍未到。合并对正的短步，约每 28 毫秒探测 F 提示。
        duration=min(.60,max(.16,(aim.meters-2.)/9.)) if aim.meters else (.47 if view[1]=="光圈" else .25)
        if view[1]=="近距衔接" or stuck or unread:
            duration=.17
        if vars(ctx).get("_reward_landing"):
            ctx._reward_landing=False
        note=f"距离 {aim.meters} 米" if aim.meters else view[1]+"已对准"
        ctx.log(f"寻找奖励 · 第 {budget.steps+1} 步 向前 {duration:.2f} 秒，图标 ({aim.x}, {aim.y})，{note}")
        budget.check(ctx)
        if ctx.focus_epoch!=epoch:
            continue
        # 向前键尚未按下就改判，不消耗步数。已经按下又被中断则保留该步，禁止漏算。
        prior_keys=ctx.delivered
        ctx._seek_marker=frame
        try:
            record_reward(ctx,"rw_move")
            advance(ctx,"forward",duration)
        except SeekChanged as error:
            _motion(ctx,error,sent_count=ctx.delivered-prior_keys)
            if ctx.delivered==prior_keys:
                if isinstance(error,RewardInView):
                    anchor=last=None
                    ctx.wait(.09)
                    continue
                raise _Reposition("临按方向已撤销，重新定位") from error
            # 已迈出的一步只能按实计数。条带异常或发送状态不明不能当作未发。
            raise
        finally:
            ctx._seek_marker=None
            if ctx.delivered>prior_keys:
                budget.steps+=1
        record_reward(ctx,"rw_moved")
        after_motion=ctx.delivered>prior_keys and ctx.focus_epoch==epoch
        anchor,last=frame,(aim,view)
        ctx.wait(.13)


def _possible_reward(frame):
    """移动时保留即时松键。静止后仅将真实文字、冲突或未确认的页面交给交互等待器。"""
    if not _key_visible(frame):
        return False
    # 实机 14 米处，角色前发高光和光圈误组成“键帽＋文字”轮廓。只在已核实本场白标与
    # 探索状态时复核本帧交互带；距离不是一个操作。真实交互仍须逐行核实才能按 F。
    if not vision.exploration(frame) or not locate(frame):
        return True
    page=_interaction_band(frame)
    if _conflict(page):
        return True
    # 距离、场景说明或单独的 F 字形不代表已走到奖励点。刹车后只看对应交互栏里的选项。
    return any(position.inside(item.x,item.y,(1035,530,1330,600))
               and (_ACTION.match(item.text) or _caption(item.text) or item.text in ("奖励","领奖"))
               for item in page.labels)
