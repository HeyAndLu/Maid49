"""实战锻炼结束后的短程寻路。移动到白色奖励点并只打开选项，不确认任何费用。"""
from dataclasses import dataclass
import re
import time
import threading
import weakref
from functools import lru_cache

import cv2
import numpy as np

import vision
from devtools import field
from devtools.feedback import reward as record_reward
from devtools.screen_guard import SeekChanged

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
    """保存缩小画面中的中心坐标、方向键名称与形状匹配分，不保存游戏图像。"""
    x: int
    y: int
    key: str
    score: float
    meters: int | None=None

    def close(self, other, radius=5):
        """限定两帧方向相同且中心漂移在给定像素以内，过滤镜头移动。"""
        return (other is not None and self.key == other.key
                and max(abs(self.x-other.x), abs(self.y-other.y)) <= radius)


def distance(frame,x,y):
    """由 720 宽的指示中心映射回原图，识别图标正下方白字米数，只接受两个裁切相同的近距离。"""
    # 实拍 6m 的中心在奖励图标下 31 像素处，单字分数上限约 0.667。仅以米为单位。
    cx,cy=round((x+.5)*8/3),round((y+.5)*8/3)
    tiles=[frame[cy+17:cy+44,cx-d:cx+d] for d in (29,35)]
    if any(not tile.size or tile.std()<14 for tile in tiles):
        return None
    rows,_=vision.reader().text_recognizer(tiles)
    if len(rows)!=2 or min(q for _,q in rows)<.50:
        return None
    words={"".join(w.split()) for w,_ in rows}
    if len(words)==1 and (m:=re.fullmatch(r"([1-9]|[12]\d)m",words.pop())):
        if min(q for _,q in rows)<.61:
            # 720 宽中心回投到 1080p 的横向误差约 3 像素。7m 窄裁切实拍 0.59，
            # 两次初读一致才尝试平移，复读两个框也必须一致且分数达标。
            crops=[frame[cy+17:cy+44,cx+k-d:cx+k+d] for k in (3,-3) for d in (29,35)]
            extra,_=vision.reader().text_recognizer(crops)
            if (len(extra)!=4 or not all("".join(w.split())==m[0] for w,_ in extra)
                    or sum(q>=.61 for _,q in extra)<2):
                return None
        return int(m[1])
    return None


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


def _bright(frame):
    """明亮背景下的补充判定。要求完整暗边、唯一峰值、白色书页和明亮邻域。"""
    # 只查战后方向标记可能出现的区域，不包含小地图、状态栏和右侧快捷键。
    roi=frame[70:940,150:1760]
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
    if (margin<.12 or min(light)<153 or np.ptp(light)>30
            or patch[model<=88].mean()>light.mean()-22):
        return None
    sx,sy=round((x+174)*.375),round((y+88)*.375)
    key="left" if sx<310 else "right" if sx>410 else "backward" if sy>235 else "forward"
    if score<.72 or patch[:6].mean()<116:
        # 12 米实测在砖墙与光柱的交界，暗边约 0.67，白页均值 220，背景 120。
        # 带米数时没有外箭头，必须由正下方两个独立裁切读到同一近距，并有明显的唯一暗边。
        if margin>=.17 and min(light)>=186 and np.ptp(light)<=17 and 225<=sx<=495:
            if meters:=distance(frame,sx,sy):
                return Aim(sx,sy,key,float(score),meters)
        # 正上方光柱贴住白色书页时，暗边相关值在 0.70 上下波动。须另有清楚箭头和较大的次峰差。
        check=Aim(sx,sy,key,float(score))
        if margin<.20 or min(light)<190 or not rim_arrow(frame,check):
            return None
    return Aim(sx,sy,key,float(score),distance(frame,sx,sy))


def book_edges(frame,x,y):
    """在 720 宽坐标的同一标记中心检查 1080p 两页及暗色书脊。不能单独据此确定方向。"""
    # 常驻任务文字覆盖左下角时原始图形会降到 0.76，但四周 4 像素内暗线轮廓仍有约 0.60。
    cx,cy=round((x+.5)*8/3),round((y+.5)*8/3)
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


def page_pairs(frame):
    """在 1080p 白色标记内核实左右书页、上下菱形和底边，返回所有通过六处几何约束的中心。"""
    # 11:44 四处不同明暗背景的实拍中，左右页外框均为 17×18，面积 149 至 158，
    # 两页起点相差 20 像素，上下菱形高分别 6、4。只记录几何关系，不使用游戏素材。
    left,top=145,80
    tile=frame[top:946,left:1756]
    white=cv2.inRange(tile,(185,185,185),(255,255,255))
    stats=cv2.connectedComponentsWithStats(white)[2][1:]
    pages=stats[(stats[:,2]>=15)&(stats[:,2]<=19)&(stats[:,3]>=16)&(stats[:,3]<=20)
                &(stats[:,4]>=124)&(stats[:,4]<=178)]
    if len(pages)<2 or len(pages)>100:
        return ()
    centers=[]
    for px,py,_,_,area in pages:
        # 只从左页出发。两页之间必须有空隙，且面积不能相差过多。
        mates=pages[(np.abs(pages[:,0]-px-20)<=1)&(np.abs(pages[:,1]-py)<=1)&(np.abs(pages[:,4]-area)<=22)]
        if len(mates)!=1:
            continue
        x,y=int(px+18),int(py+11)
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
        pixels=tile[y-12:y+12,x-19:x+20]
        ink=pixels[pixels.min(2)>184]
        if len(ink)<288 or np.ptp(ink.mean(0))>22:
            continue
        centers.append((x+left,y+top))
    return tuple(centers)


# 只缓存当前线程最后一张不可写画面的白标结果。弱引用不延长游戏截图寿命。
_latest_marker=threading.local()


def locate(frame):
    """在同一张实际截图上复用白标定位，移动或转向后的新截图必定重新识别。"""
    last=getattr(_latest_marker,"value",None)
    if last and last[0]() is frame and not frame.flags.writeable:
        return last[1]
    found=_locate(frame)
    # 近距离光环会短暂盖住书页。原判定失效时，只在暗边、双页、亮柱和两侧光弧均支持时接回。
    # 多个完整书本图形相冲突，不能选任意一个作为目标。
    if (not found and len(page_pairs(frame))<=1 and (candidate:=_bright(frame))
            and book_edges(frame,candidate.x,candidate.y) and ring_center(frame,candidate) is not None):
        found=candidate
    if not frame.flags.writeable:
        _latest_marker.value=(weakref.ref(frame),found)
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
        point=Aim(x,y,key,1.)
        return point if rim_arrow(frame,point) else Aim(x,y,key,1.,distance(frame,x,y))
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
    scores[:32] = scores[340:] = 0
    scores[:, :50] = scores[:, 650:] = 0
    _, score, _, (x, y) = cv2.minMaxLoc(scores)
    # 两条完整路径的方向帧均超过 0.88。给文字遮挡留出余量，排除两个相近峰值。
    scores[y-12:y+13, x-15:x+16] = 0
    if score<.72:
        return _bright(frame)
    # 近处强光会压低书页相关值。只在有屏外箭头且所有次峰都明确不是亮白图案时补认。
    similar_peak=score-scores.max()<.075
    patch = small[y:y+13, x:x+17]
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
        # 11:18 实拍拱门和路面高光使次峰差在 0.05 到 0.12 间波动。只有全部次峰都是暗纹、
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
            return alt if (alt and abs(alt.x-x)<=3 and abs(alt.y-y)<=3
                           and (alt.meters is not None or rim_arrow(frame,alt))) else None
        candidates=np.argwhere(scores>=score-.075)
        if len(candidates)>16 or any(small[t:t+13,l:l+17][SHAPE>=6].mean()>=145 for t,l in candidates):
            return None
        return lateral
    # 屏外标记没有距离文字。实测脚手架背景使中心轮廓降至 0.77，用上部笔画和白色外箭头交叉复核。
    if (weak and score>=.725 and edge_ok and min(white)>=178 and np.ptp(white)<=15
            and rim_arrow(frame,lateral)):
        return lateral
    meters=distance(frame,x,y) if weak or 292<=x<=428 else None
    if weak and meters is None:
        return _bright(frame)
    # 以中间约 14% 为前进范围。目标位于身后的下半圆时反向走，位于两侧时先横移。
    key = "left" if x < 310 else "right" if x > 410 else "backward" if y > 235 else "forward"
    return Aim(x, y, key, score,meters)


# 原探索页的状态、战斗目标、中央标题、交互列和底部提示。中间区域包含周本已用的整列
# (915,474) 至 (1515,700)，并向下保留普通奖励弹窗的确认、取消行，不扫描整幅场景。
_SEEK_REGIONS=((47,40,337,135),(30,216,430,311),(708,177,1197,307),
               (619,352,1540,705),(619,705,1380,858),(719,897,1240,1027))
_CONFLICTS=("取消","确认","暂停","开启历练","进入历练","对话","交谈","击败所有敌人","挑战失败",
            "放弃奖励","历练成功","消耗","花费","重新挑战","点击空白区域关闭")


def _unique_reward(page):
    """只接受探索栏旁的单行领取提示，排除相邻操作、同名按钮和已打开的弹窗。"""
    if page.blocking_notice() or page.has(*_CONFLICTS):
        return None
    target=field.target(page,"reward_menu")
    # 交互列沿用周本与沙漏的实测范围，左侧 F 键不算第二个选项。即使多出一行低分字也不猜选中项。
    rows=[t for t in page.labels if 995<t.x<1540 and 474<=t.y<705]
    if (not target or len(rows)!=1 or rows[0] is not target
            or sum("领取奖励" in t.text for t in page.labels)!=1):
        return None
    return target


def prompt(frame, page):
    """按给定页面排除其他操作，再从同一帧复核双框文字和探索栏，返回原页面上的唯一标签。"""
    target=_unique_reward(page)
    return target if target and target.near(interaction(frame)) else None


def _key_visible(frame):
    """判断可交互的 F 键是否仍在实测中心 (945,564)，同时要求黑底和金色笔画。"""
    key = frame[554:575, 935:956]
    return (key.mean(2) < 80).mean() >= .45 and (key[:, :, 2] >= 146).sum() >= 5


def interaction(frame):
    """只返回双框、整列及探索状态一致的领取提示。移动时的疑似提示不能借此授权按 F。"""
    # 同一帧在方向规划和输入前核对之间只读一次交互。新截图一律重读。
    previous=getattr(_latest_marker,"prompt",None)
    if previous and previous[0]() is frame and not frame.flags.writeable:
        return previous[1]
    result=_read_interaction(frame)
    if not frame.flags.writeable:
        _latest_marker.prompt=(weakref.ref(frame),result)
    return result


def reward_text(frame,minimum=.65):
    """仅对 F 右侧固定小块比对「领取奖励」。至少两种裁切逐字一致才返回分数，否则返回零。"""
    # 同一实机提示在宽框会多带一个图案，窄框和正常边距则能连续正确读取。
    # 这里保留调用方原有置信下限，绝不接受近似文字。交互资格仍由相邻动作、遮挡和场景另行核实。
    boxes=((1051,546,1153,584),(1059,547,1147,582),(1056,550,1151,578),(1053,551,1157,580))
    readings=vision.words_at(frame,*boxes)
    matches=[score for name,score in readings if name=="领取奖励" and minimum<=score<=1]
    return min(matches) if len(matches)>=2 else 0.


def _read_interaction(frame):
    """先批量核实领取文字，再读相邻操作和遮挡，返回最弱的有效分数。"""
    # 复用原领取提示白字的预筛。实机扫光时 F 键帽会变亮，颜色只用于提前松键，不用于认定领取。
    if (frame[546:584,1051:1153].min(2)>160).sum()<42:
        return None
    # 两个矩形取自周本同一行的领取交互。沿用 Page.only 的按钮门槛，不能靠一次低分命中启动寻路。
    strength=reward_text(frame)
    if not strength:
        return None
    world=vision.exploration(frame)
    if not world:
        return None
    vision.check_timed_panel(frame)
    page=vision.sections(frame,_SEEK_REGIONS,world).safe()
    # 固定框中心 (1102,564) 与交互列实读目标必须在 Label.near 的八像素误差内。
    # 文字已出现却有其他操作或遮挡时必须停下，不能退回白标分支继续移动或重打。
    target=_unique_reward(page)
    anchor=vision.Label("领取奖励",1102,564)
    if not anchor.near(target):
        if page.blocking_notice() or page.has(*_CONFLICTS):
            raise RuntimeError("领取处出现其它提示，已停止寻路，未按 F")
        # 局部两次看到了奖励文字，整行正漂移。既不能退回白标继续走，也不能在半帧上按 F。
        raise PromptDrift("奖励交互仍在显现，停在原地核对")
    return vision.Label(anchor.text,anchor.x,anchor.y,min(target.confidence,strength))


def rim_arrow(frame,aim):
    """区分屏外引导与真正的奖励位置。椭圆边缘需有向外的独立白色箭头，米数出现后不再转向。"""
    if aim is None or aim.meters is not None:
        return False
    # 10:03 多个转角的标记中心落在 720×405 画面的同一椭圆上。仅凭左右坐标会越过身后目标。
    dx,dy=aim.x-360,aim.y-202
    norm=(dx/268)**2+(dy/137)**2
    if not .91<=norm<=1.10:
        return False
    # 箭头中心在原分辨率的图标外约 36 像素。要求亮白笔画独立成块，排除整片发光。
    factor=36/np.hypot(dx,dy)
    x=round((aim.x+.5)*8/3+dx*factor)
    y=round((aim.y+.5)*8/3+dy*factor)
    zone=frame[y-15:y+16,x-15:x+16]
    if zone.shape[:2]!=(31,31):
        return False
    white=(zone.min(2)>174)&(np.ptp(zone,axis=2)<46)
    _,_,parts,_=cv2.connectedComponentsWithStats(white.astype(np.uint8))
    return any(6<=w<=24 and 6<=h<=24 and 22<=size<=200 and size<w*h*.8
               for _,_,w,h,size in parts[1:])


def ring_center(frame,aim):
    """在实读宝箱标志下方找光环亮心和亮柱，返回 720 宽坐标系中的横坐标，证据不全返回空。"""
    # 屏幕边缘的白标带箭头，投影未必正对光圈。只取图标下方约两侧各 216 像素，避开小地图和技能栏。
    x=round((aim.x+.5)*8/3)
    top=max(174,round((aim.y+.5)*8/3)+44)
    if top>612:
        return None
    left,right=max(85,x-258),min(1835,x+258)
    light=frame[top:704,left:right].min(2)
    # 国服手法本实测逆光天空区域仅有几十个全通道高亮像素，九米光环有数千个。
    # 单看明暗会把浅色天空误判成光柱，必须同时有窄亮心及两侧的横向光弧。
    if light.shape[1]<150 or np.count_nonzero(light>=242)<125:
        return None
    band=cv2.blur(light.astype(np.float32),(5,9))
    # 左右 39 像素同时比中心暗。用约 100 像素的竖带覆盖粒子断点，九米实测差值约 11 至 14。
    ridge=band[:,39:-39]-np.maximum(band[:,:-78],band[:,78:])
    glow=cv2.blur(np.maximum(ridge,0)*(band[:,39:-39]>210),(5,101))
    # 将横向查找限制在同一标志的投影附近，避免被人物头发、栏杆或相邻标记吸引。
    margin=94 if aim.meters else 186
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


def _in_view(first,frame,old,aim):
    """以两帧一致的距离、光圈或内场图标确认方向。返回横坐标及依据，贴边的箭头本身不能放行走路。"""
    # 双框识别到米数时标志已在视野里。相差一米容纳角色松键后的惯性，绝不用米数发交互键。
    if old.meters and aim.meters and abs(old.meters-aim.meters)<=1:
        return aim.x,"距离"
    a=ring_center(first,old)
    b=ring_center(frame,aim)
    if a is not None and b is not None and abs(a-b)<=22:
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
            band=ctx.interaction_strip()
            cap=band[24:45,23:44]
            legend=band[15:54,139:241]
            # 沙漏与奖励共用短步。沿用实测键帽、白字和对比度的组合，避免亮背景本身截断每一步。
            # 此处只负责提前松键。扫光遮住键帽时仍会按时停步，离开 hold 后用新帧核实交互内容。
            key_seen=(cap.mean(2)<80).mean()>=.45 and (cap[:,:,2]>=146).sum()>=5
            if key_seen and (legend.min(2)>160).sum()>=42 and legend.std()>=18:
                return


class PromptDrift(SeekChanged):
    """角色还在滑行，交互文字已离开。只允许在尚未按 F 时回到本场白标重新定位。"""


def _finish(ctx,frame,label,steps,open_options,*,budget=None):
    """按当前交互帧、总步数和打开选项的授权返回结果。寻路传入共享预算，原地接回仍复查文字。"""
    if budget is not None:
        budget.check(ctx)
    # 包括原地接回和只接近模式，都不能用一张未经同帧双框及整列核对的页面宣告到达。
    if not label or not label.near(interaction(frame)):
        record_reward(ctx,"rw_shift")
        raise PromptDrift("奖励提示尚未核实，未打开领取页")
    # 先标明交互可见，再等待站稳。只靠近的试跑与允许打开选项的任务在这里分流。
    record_reward(ctx,"rw_prompt")
    record_reward(ctx,"rw_prompt_wait")
    if not open_options:
        # 免费试跑同样等角色站稳，过滤移步中短暂闪过的一帧 F。这里没有按键或打开选项的入口。
        from devtools import duel
        epoch=ctx.focus_epoch
        ctx.wait(.16)
        stable=duel.sample(ctx)
        if (stable is None or epoch!=ctx.focus_epoch or ctx.frame_epoch!=epoch
                or not label.near(interaction(stable))):
            record_reward(ctx,"rw_shift")
            raise PromptDrift("停步后交互位置变化，未打开领取页")
        record_reward(ctx,"rw_arrived")
        return f"已走 {steps} 步，已到奖励点，未打开选项、未领取"
    from devtools.screen_guard import SeekChanged
    from devtools import duel
    # 鹰身女妖场地侧移松键后会继续滑出交互圈。等两帧提示和小地图停稳，文字消失不追按。
    previous=frame
    previous_epoch=vars(ctx).get("frame_epoch",0)
    unsent=0
    for attempt in range(12):
        ctx.wait(.12 if not attempt else .08)
        frame=duel.sample(ctx)
        if frame is None:
            previous=None
            continue
        # 切回原窗口后要重新积累两帧，不能把前台切换两侧的提示拼成一次停稳证据。
        epoch=vars(ctx).get("frame_epoch",0)
        if epoch!=previous_epoch:
            previous=None
            previous_epoch=epoch
        if not interaction(frame):
            previous=None
            continue
        shift=map_shift(previous,frame) if previous is not None else None
        if previous is None or shift is not None and shift>1.5:
            previous=frame
            continue
        previous=frame
        # 停稳和复读也占用本轮时间。交互发出后只等选项，绝不因超时重发。
        if budget is not None:
            budget.check(ctx)
        if vars(ctx).get("frame_epoch",0)!=vars(ctx).get("focus_epoch",0):
            previous=None
            continue
        ctx._seek_marker=None
        ctx._seek_prompt=frame
        sent=ctx.delivered
        try:
            # 如按下或松开期间被打断，最后记录停留在待核实，不能据此判定未发或补按。
            record_reward(ctx,"rw_open")
            ctx.key("interact",.065)
            ctx._reward_opened=True
            record_reward(ctx,"rw_opened")
            break
        except SeekChanged:
            if ctx.delivered!=sent:
                # 已实际按下时只检查原结果，不重新寻路或发送第二次 F。
                ctx._reward_opened=True
                break
            previous=None
            record_reward(ctx,"rw_retry")
            unsent+=1
            if unsent>vision.MAX_RETRIES:
                break
            if budget is not None:
                budget.retry(ctx,unsent)
            else:
                vision.wait_retry(ctx,unsent)
            continue
        finally:
            ctx._seek_prompt=None
    else:
        record_reward(ctx,"rw_shift")
        raise PromptDrift("奖励交互已移出范围，未打开领取页")
    if not vars(ctx).get("_reward_opened"):
        raise PromptDrift("多次未核实奖励交互，未打开领取页")
    # 领取和寻路共用同一次价签识别，避免按 F 后连续读两遍。
    from devtools import supplies
    supplies.wait_offer(ctx)
    record_reward(ctx,"rw_offer")
    return f"已走 {steps} 步，打开了奖励选择页，未领取"


# 原标在等待 F 的过程中已重新出现，只能回主循环重新定位，不代表到达或领取。
_MARKER_BACK=object()


def _late_prompt(ctx,budget,open_options,*,recover_marker=False):
    """在本轮剩余时间内等 F 标签淡入。用累计步数报告接近结果，费用仍由独立操作处理。"""
    record_reward(ctx,"rw_prompt_wait")
    # 走路动画会让近处标记短暂淡出。只在刚到光圈且丢标时多看一秒，正常交互立即返回。
    end=time.monotonic()+(2.45 if recover_marker else 1.35)
    epoch=ctx.focus_epoch
    for _ in range(24 if recover_marker else 13):
        budget.check(ctx)
        if time.monotonic()>=end:
            break
        ctx.wait(.065)
        frame=vision.observe(ctx)
        if ctx.focus_epoch!=epoch:
            # 切窗后让主循环重新建立同一前台的证据，不拼接旧方向和新提示。
            return None
        if frame is None or ctx.frame_epoch!=epoch:
            continue
        target=interaction(frame)
        if target:
            return _finish(ctx,frame,target,budget.steps,open_options,budget=budget)
        if recover_marker and vision.exploration(frame) and locate(frame):
            record_reward(ctx,"rw_found")
            return _MARKER_BACK
    return None


def map_shift(before,after):
    """跟踪小地图环带内的地标角点。返回典型位移的像素数，纹理不足时返回空。"""
    # 国服 1080p 左上小地图中心约为 (190,142)，忽略中央人物箭头、外框和表盘外的图标。
    def tile(image):
        """抽取边长 144 的灰度小块，不比较场景或整屏像素。"""
        return cv2.cvtColor(image[70:214,118:262],cv2.COLOR_BGR2GRAY)
    a,b=tile(before),tile(after)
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
    """已核实战后探索但多轮找点无进展。仅在未进入领取流程时才允许同场重新挑战。"""


@dataclass
class SeekBudget:
    """保存一次寻奖的起点、初始失焦等待量、已核实奖励时的焦点序号和累计操作数。"""
    start: float
    waited: float
    verified_epoch: int | None
    steps: int = 0
    turns: int = 0
    relocations: int = 0

    @classmethod
    def begin(cls,ctx):
        """从本场首次定位开始计时。只有新战斗或独立任务才可创建，传送找回同一奖励不另计。"""
        return cls(time.monotonic(),vars(ctx).get("focus_waited",0.),None)

    def check(self,ctx):
        """检查控制器急停和本轮有效寻路时长。只扣除实际等待焦点的时间，超时抛错停步。"""
        ctx.check()
        paused=vars(ctx).get("focus_waited",0.)-self.waited
        if time.monotonic()-self.start-paused>=MAX_SECONDS:
            record_reward(ctx,"rw_time_limit")
            raise Unreachable("寻找奖励已到时间上限，停止移动，没有交互")

    def retry(self,ctx,number):
        """在同一场剩余时限内等第 number 次纠错。只等待和检查，不延长寻路时钟或重新授权输入。"""
        self.check(ctx)
        paused=vars(ctx).get("focus_waited",0.)-self.waited
        if not vision.wait_retry(ctx,number,deadline=self.start+paused+MAX_SECONDS):
            record_reward(ctx,"rw_time_limit")
            raise RuntimeError("寻找奖励剩余时间不足下一次复核，未继续移动或交互")
        self.check(ctx)


def seek(ctx, *, open_options=True, budget=None):
    """按授权接近或打开选项。战后入口带来本场累计额度，独立寻路另建额度且必须先见到白标。"""
    if budget is None:
        budget=SeekBudget.begin(ctx)
    # 原地重新定位与同名传送都共用本场步数、转向次数和时钟。交互滑出最多补五次定位。
    while True:
        budget.check(ctx)
        try:
            return _approach(ctx,open_options=open_options,budget=budget)
        except (PromptDrift,vision.TimedOverlay):
            # 停步、迟到交互和再次定位都使用同一个时间与步数预算。发过 F 后只允许等原结果。
            if (vars(ctx).get("_reward_opened")
                    or any(vars(ctx).get(k) is not None for k in ("_payment","cost_token","_reward_quote"))):
                record_reward(ctx,"rw_retry_stop")
                raise
            if budget.relocations>=vision.MAX_RETRIES:
                record_reward(ctx,"rw_retry_stop")
                if (vars(ctx).get("_seek_stage") and ctx._seek_stage==vars(ctx).get("last_dungeon")
                        and budget.verified_epoch==ctx.focus_epoch):
                    raise Unreachable("原场领取提示多次漂移，未交互") from None
                raise
            budget.relocations+=1
            ctx._seek_marker=ctx._seek_prompt=ctx._seek_camera=None
            record_reward(ctx,"rw_retry")
            ctx.log(f"奖励提示移动或短暂遮挡，未按 F，第 {budget.relocations} 次原地重新定位")
            budget.retry(ctx,budget.relocations)


def _approach(ctx,*,open_options,budget):
    """仅凭本场实际宝箱、光圈和领取提示寻路。先转向，再走短步，丢标交回原本处理。"""
    from devtools import duel
    from devtools.screen_guard import SeekChanged,SeekRefocus
    epoch=ctx.focus_epoch
    previous=anchor=last=None
    # 近处的白标和交互可能交替消失。仅保留“值得多等”的事实，不能用旧方向走路或按 F。
    near_wait=False
    missed=unstable=blind=stuck=0
    # 确认当前标记后使用同一侧连续转向，转完重新找两帧。换前台、角色移步后都清掉旧方向。
    side=0
    # 实机曾在移步后以最大步幅连续转镜 21 次，反复看到相同的边缘标志。
    # 只保留这一站的坐标。回到相近位置就减小步幅，不以边缘箭头替代光圈或距离。
    sweep=[]
    while True:
        budget.check(ctx)
        frame=duel.sample(ctx)
        if ctx.focus_epoch!=epoch:
            epoch=ctx.focus_epoch
            previous=anchor=last=None
            near_wait=False
            missed=unstable=blind=stuck=side=0
            sweep.clear()
            record_reward(ctx,"rw_focus")
        if frame is None or ctx.frame_epoch!=epoch or not vision.exploration(frame):
            # 暗场、遮挡不计入丢标。只在连续的有效探索画面判定离开范围。
            previous=None
            missed=0
            blind+=1
            if blind==1:
                record_reward(ctx,"rw_scene")
            if blind>=8 and frame is not None:
                vision.check_timed_panel(frame)
            ctx.wait(.09)
            continue
        blind=0
        try:
            label=interaction(frame)
        except (PromptDrift,vision.TimedOverlay):
            # 只读补帧，不计作多走一步。原寻路计时器与 F9 看护仍有效。
            previous=anchor=last=None
            unstable+=1
            if unstable>=6:
                raise
            ctx.wait(.09)
            continue
        if label:
            return _finish(ctx,frame,label,budget.steps,open_options,budget=budget)
        aim=locate(frame)
        if not aim:
            previous=None
            # 两个相似图案不能当作宝箱消失。原地短读过滤重叠动画，不据此回传或重打。
            if len(page_pairs(frame))>1:
                missed=0
                unstable+=1
                record_reward(ctx,"rw_ambiguous")
                if unstable>=16:
                    raise RuntimeError("画面有多个相似标记，无法唯一确认本场奖励，未移动或重打")
                ctx.wait(.10)
                continue
            missed+=1
            if missed==1:
                record_reward(ctx,"rw_missing")
            if missed>=3:
                # 标志丢失时先完成停步。若身边刚出现交互，再确认一次，不让动画触发同档重打。
                # 临近光圈时标志会先淡出，交互栏稍后才出现。只在这一步补看原地交互，避免刚到脚下就传送。
                if near_wait or _key_visible(frame) or last and (last[0].meters is None or last[0].meters<=6):
                    # 光柱遮住书页时，短暂核实提示和图标。有任一图标返回都交回主循环重新读两帧。
                    result=_late_prompt(ctx,budget,open_options,recover_marker=True)
                    if result is _MARKER_BACK:
                        missed=0
                        continue
                    if result:
                        return result
                    # 若白标重新出现就从最新画面重新定位，不能把过渡帧当作离开范围。
                    recent=vision.observe(ctx)
                    if (recent is None or ctx.frame_epoch!=epoch or not vision.exploration(recent)
                            or locate(recent) or interaction(recent) or len(page_pairs(recent))>1):
                        missed=0
                        continue
                if ctx.focus_epoch!=epoch:
                    continue
                if budget.verified_epoch==epoch or budget.steps or budget.turns:
                    record_reward(ctx,"rw_lost")
                    ctx.log("暂未看清奖励标记，停步复核本场奖励")
                    raise Unreachable("宝箱和领取提示均已离开视野")
                if missed>=6:
                    raise RuntimeError("未核实本场宝箱标志或领取提示，未移动")
            ctx.wait(.075)
            continue
        missed=0
        if not previous or not previous[1].close(aim,radius=10):
            # 初次看见候选点还不能判断发生移动；只有已有对照帧却未能匹配才记变化。
            if previous:
                record_reward(ctx,"rw_moving")
            previous=(frame,aim)
            ctx.wait(.05)
            continue
        first,old=previous
        previous=None
        budget.verified_epoch=epoch
        # 领取栏正在淡入时停步补读，只传真正核实的文字给交互入口。
        if _possible_reward(frame):
            near_wait=True
            record_reward(ctx,"rw_chest")
            if result:=_late_prompt(ctx,budget,open_options):
                return result
            if ctx.focus_epoch!=epoch:
                continue
            unstable+=1
            if unstable>vision.MAX_RETRIES:
                raise RuntimeError("当前位置出现其他交互，未继续靠近或重打")
            budget.retry(ctx,unstable)
            continue
        unstable=0
        view=_in_view(first,frame,old,aim)
        # 只有光柱双帧匹配才记光圈。距离文字、画面内图标和边缘方向都只说明宝箱标记稳定。
        record_reward(ctx,"rw_ring" if view and view[1]=="光圈" else "rw_chest")
        near=bool(anchor is not None and last and last[0].meters and last[0].meters<=6)
        # 靠近时光圈可能先被人物遮住，随后才弹出 F。原地多读一次，不能在交互淡入时又大幅转身。
        if (not view and anchor is not None and last and last[1][1]=="光圈"
                and abs(aim.x-356)<=46 and abs(aim.x-last[0].x)<35):
            near_wait=True
            if result:=_late_prompt(ctx,budget,open_options):
                return result
            anchor=last=None
            continue
        # 一步内从距离文字过渡到近身上沿小箭头，只容许一次正前方补步，不能向未知方向持续移动。
        if not view and near and aim.y<=95 and abs(aim.x-356)<=44 and abs(last[0].x-aim.x)<42:
            view=(aim.x,"近距衔接")
        aligned=view and abs(view[0]-356)<=(54 if aim.meters else 46)
        ctx._seek_marker=frame
        if not aligned:
            if budget.turns>=MAX_TURNS:
                record_reward(ctx,"rw_turn_limit")
                raise Unreachable("原地转向后仍未对准宝箱")
            if not side or view:
                side=1 if aim.x>=360 else -1
            delta=_turn_amount(ctx,aim,view,side)
            if view:
                sweep.clear()
            else:
                # 720 宽坐标系。位置相差 22 像素以内沿用上方光圈双帧的容差。
                # 先给足三次大幅转镜，若连续八次无入画证据或回到已看过的方向，改作短扫。
                seen=len(sweep)>=3 and any(abs(x-aim.x)<=22 and abs(y-aim.y)<=22 for x,y in sweep[:-1])
                if seen or len(sweep)>=8:
                    # 贴近正前方时只转一个小段。大步交替小步，避免总在相同角度采样。
                    limit=720 if abs(aim.x-356)<=100 else (1350 if len(sweep)%2 else 1980)
                    delta=side*min(abs(delta),limit)
                    record_reward(ctx,"rw_fine")
            # 按下前的指针回正、失焦与首帧撤销都不是已转向。只按实际发出的分段记次，
            # 途中提前刹车仍算一次，原总时间、分段上限和角度边界不变。
            before=ctx.camera_segments
            refocused=False
            try:
                record_reward(ctx,"rw_turn")
                ctx.turn(delta)
                record_reward(ctx,"rw_turned")
            except SeekRefocus:
                record_reward(ctx,"rw_focus")
                refocused=True
                side=0
                sweep.clear()
            except SeekChanged:
                # 图标入画或跨过准心时，看护会提前结束这一小段。仍须重新核实方向才允许移动。
                record_reward(ctx,"rw_recheck")
            finally:
                ctx._seek_marker=None
                if ctx.camera_segments>before:
                    budget.turns+=1
                    if not refocused and not view:
                        sweep.append((aim.x,aim.y))
            if ctx.camera_segments>before and (budget.turns<=3 or budget.turns%4==0):
                ctx.log(f"奖励寻路 · 第 {budget.turns} 次转镜，发出 {ctx.camera_segments-before} 段，宝箱 ({aim.x}, {aim.y})")
            # 转向后旧的近距方位已经失效，必须重新看到实际光圈或内场标记。
            anchor=last=None
            if ctx.camera_segments>before:
                near_wait=False
            ctx.wait(.11)
            continue
        side=0
        sweep.clear()
        if budget.steps>=MAX_STEPS:
            record_reward(ctx,"rw_step_limit")
            raise Unreachable("本场寻路已到保护步数，未交互")
        if last and anchor is not None and aim.close(last[0],radius=6):
            moved=map_shift(anchor,frame)
            stuck=stuck+1 if moved is None or moved<1.15 else 0
        else:
            stuck=0
        if stuck>=3:
            record_reward(ctx,"rw_stalled")
            if result:=_late_prompt(ctx,budget,open_options):
                return result
            raise Unreachable("已对准但连续短步没有前进")
        # 第一次采用短步。九米实测每段最多前进约四米，四米内随时观察 F 提示，禁止盲走。
        duration=min(.60,max(.16,(aim.meters-2.)/9.)) if aim.meters else .25
        if view[1]=="近距衔接" or stuck:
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
        try:
            record_reward(ctx,"rw_move")
            advance(ctx,"forward",duration)
        except SeekChanged:
            record_reward(ctx,"rw_move_retry")
            anchor=last=None
            ctx.wait(.06)
            continue
        finally:
            ctx._seek_marker=None
            if ctx.delivered>prior_keys:
                budget.steps+=1
        record_reward(ctx,"rw_moved")
        anchor,last=frame,(aim,view)
        near_wait=view[1] in ("光圈","近距衔接") or bool(aim.meters and aim.meters<=6)
        ctx.wait(.13)


def _possible_reward(frame):
    """不识字地预判交互栏是否显现。只用于及时松键和补读，不能授权 F。"""
    return _key_visible(frame) and (frame[546:584,1051:1153].min(2)>160).sum()>=42
