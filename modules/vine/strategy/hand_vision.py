"""读取国服 1080p 红藤手牌。输入为 RGB 数组，所有计算均在内存完成。"""

from functools import lru_cache
from types import MappingProxyType

import cv2
import numpy as np

from modules.control.vision import position, vision
from .hand_features import RANK_MEANS
from .hand_rules import valid_copies


# 上层在开局时清空此记录。只在成功识别整手后更新，旧张数不参与识别新一帧。
LAST_N = [None]

# 实拍牌带上端最低到印章教学的 690 行，底部 925 行以上足以同时覆盖普通牌和升起牌。
_START, _STOP = 680, 925
# 全部牌面及边框的横向搜索带。普通手牌由左右两端实测定位，教学另验点亮的子列。
_LEFT, _, _RIGHT, _ = position.expand((430,_START,1490,_STOP))
_NAMES = tuple(RANK_MEANS)
_CENTERS = np.asarray(tuple(RANK_MEANS.values()), dtype=np.float32)


def _hand_band(rgb):
    """从完整 rgb 画面提取牌纸的亮色掩码，保留原横坐标。输入无效时返回 None。"""
    if (not isinstance(rgb, np.ndarray) or rgb.ndim!=3 or rgb.shape[1]<1490 or rgb.shape[0]<_STOP
            or rgb.dtype != np.uint8):
        return None
    # 白纸的三个通道均较亮。教学暗幕下的牌纸约为 160，未恢复亮度时不可当成亮牌。
    return cv2.inRange(rgb[_START:_STOP], (180, 180, 180), (255, 255, 255))


def _bounds(band):
    """从亮色牌带 band 找到实际连续牌列的左右端点，包含末列。没有牌列时返回 None。"""
    if band is None:
        return None
    # 800 行以下各布局都有牌纸。每列至少 35 行亮色，排除横线和零星提示字。
    profile = np.count_nonzero(band[800 - _START:, _LEFT:_RIGHT], axis=0)
    columns = np.flatnonzero(profile >= 35)
    if not len(columns):
        return None
    # 先去掉教学框两侧孤立的描边，再允许花色、牌缝及提示金边形成小段断口。
    runs = np.split(columns, np.flatnonzero(np.diff(columns) > 1) + 1)
    spans = [run for run in runs if len(run) >= 9]
    if not spans:
        return None
    columns = np.concatenate(spans)
    groups = np.split(columns, np.flatnonzero(np.diff(columns) > 27) + 1)
    rows = [g for g in groups if len(g) >= 65]
    if len(rows) != 1:
        return None
    return int(rows[0][0]) + _LEFT, int(rows[0][-1]) + _LEFT


# 普通牌与已抬牌相距约 67 行。整排先经 _planes 在公共范围定位，再按间距划分两种状态。
_LIFT = 67
_ROW_GAP = _LIFT // 3
# 教学在八槽内核对普通、转花和抬起三种高度。容差小于最小抬升量的四分之一。
_TEACH_GAP = _LIFT // 6


def card_top(band, x, *, table=False):
    """以牌位左缘 x 为参考，在 band 中找连续的横向白边，返回屏幕纵坐标或 -1。"""
    if band is None or not 0 <= x <= band.shape[1] - 63:
        return -1
    # 牌角右侧 11 至 54 列包含大部分白边。连续三行过半为白才能视作上边。
    rows = np.count_nonzero(band[:, x + 11:x + 55], axis=1) >= 27
    # 最紧密的 12 张布局中，前一张放大牌可伸入本格 46 像素。只接受本格右侧仍亮的上边。
    rows &= np.count_nonzero(band[:, x + 49:x + 63], axis=1) >= 9
    starts = np.flatnonzero(rows[:-2] & rows[1:-1] & rows[2:] & ~np.r_[False, rows[:-3]])
    for row in starts + _START:
        # 实拍普通顶边在 805，印章教学整排上移 48。抬牌上移约 67，允许位置有少量变化。
        # 普通局悬停会让单张牌略往上浮。先收集完整牌边，等整排一起核实高度。
        if (min(abs(int(row) - y) for y in (738, 805)) <= _ROW_GAP if table
                else any(abs(int(row) - y) <= _TEACH_GAP for y in (694, 742, 761, 809))):
            # 上侧出牌按钮有时也会形成小段亮边。完整牌角的 36 行区域至少七成为纸白色。
            area = band[row - _START:row - _START + 36, x + 11:x + 55]
            if cv2.countNonZero(area) >= .70 * area.size:
                return int(row)
    return -1


def glyph(rgb, x, top):
    """读取 rgb 中牌位 (x, top) 的完整点数墨迹。牌角残缺或不可分割时返回 None。"""
    if x < 7 or top < 0 or x + 46 > rgb.shape[1] or top + 44 > rgb.shape[0]:
        return None
    # 牌位升起时会向左扩展约 8 像素。取宽一些的窗口，按连通区域去掉黑边和下方小花色。
    corner = rgb[top + 5:top + 44, x - 7:x + 46]
    ink = (cv2.cvtColor(corner, cv2.COLOR_RGB2GRAY) < 122).astype(np.uint8)
    stats = cv2.connectedComponentsWithStats(ink)[2][1:]
    # 10 的两位和 K 的两部分笔画可能分离。实拍字高 24 至 30，边缘抗锯齿预留两行。
    parts = [(a, b, a + w, b + h) for a, b, w, h, area in stats
             if 22 <= h <= 32 and 3 <= w <= 35 and area >= 36 and b <= 12]
    if not 1 <= len(parts) <= 2:
        return None
    left = min(p[0] for p in parts)
    right = max(p[2] for p in parts)
    upper = min(p[1] for p in parts)
    lower = max(p[3] for p in parts)
    # 排除紧贴取样边缘的残字、跨牌拼接及错位的装饰图案。
    if (left == 0 or right == ink.shape[1] or not 7 <= right - left <= 35
            or not 9 <= (left + right) / 2 - 7 <= 30 or lower - upper > 32):
        return None
    return ink[upper:lower, left:right]


def _features(ink):
    """把裁至墨迹外框的二值数组 ink 化为宽高比及十六个面积统计量，返回整值向量。"""
    height, width = ink.shape
    # 区域平均只保留粗略的笔画分布。宽高比按 20 倍记录，以区分窄 J 和较宽点数。
    cells = cv2.resize(ink.astype(np.float32), (4, 4), interpolation=cv2.INTER_AREA)
    return np.rint(np.r_[20 * width / height, 16 * cells.ravel()])


@lru_cache(maxsize=1)
def templates():
    """返回内存合成画布使用的只读几何字形，键为点数，值为含一张二值图的元组。"""
    # 开发画布接口要求 36×40 的白色笔画。折线由本模块自行定义，基线在第 30 行，
    # 顶线在第 9 行，不从游戏画面提取可复用的字形。T 与实牌一样绘为两位数 10。
    paths = {
        "A": [[(9, 30), (18, 9), (27, 30)], [(12, 23), (24, 23)]],
        "K": [[(10, 9), (10, 30)], [(26, 9), (10, 21), (26, 30)]],
        "Q": [[(11, 12), (17, 9), (24, 11), (27, 20), (24, 28), (18, 30),
               (11, 27), (9, 19), (11, 12)], [(19, 23), (28, 30)]],
        "J": [[(13, 9), (24, 9), (24, 25), (21, 30), (14, 30), (11, 26)]],
        "T": [[(6, 13), (11, 9), (11, 30)], [(18, 12), (23, 9), (28, 12), (28, 27),
                                            (23, 30), (18, 27), (18, 12)]],
        "9": [[(26, 21), (14, 21), (10, 17), (10, 13), (14, 9), (22, 9),
               (26, 13), (26, 24), (21, 30), (13, 30)]],
        "8": [[(14, 9), (22, 9), (26, 13), (25, 17), (11, 23), (10, 27),
               (14, 30), (22, 30), (26, 27), (25, 23), (11, 17), (10, 13), (14, 9)]],
        "7": [[(10, 9), (26, 9), (15, 30)]],
        "6": [[(23, 9), (16, 9), (10, 15), (10, 26), (14, 30), (22, 30),
               (26, 26), (26, 22), (22, 18), (10, 18)]],
        "5": [[(26, 9), (11, 9), (10, 19), (22, 18), (26, 22), (26, 26),
               (22, 30), (14, 30), (10, 27)]],
        "4": [[(23, 30), (23, 9), (9, 23), (27, 23)]],
        "3": [[(10, 12), (15, 9), (22, 9), (26, 13), (23, 18), (16, 19),
               (23, 20), (26, 25), (22, 30), (14, 30), (10, 27)]],
        "2": [[(10, 13), (14, 9), (22, 9), (26, 13), (25, 18), (10, 30), (27, 30)]],
    }
    shapes = {}
    for name, strokes in paths.items():
        # 使用整数坐标和 3 像素线宽，合成时无需系统字体及额外字体文件。
        canvas = np.zeros((40, 36), np.uint8)
        cv2.polylines(canvas, [np.asarray(line, np.int32) for line in strokes], False, 255, 3)
        canvas.flags.writeable = False
        shapes[name] = (canvas,)
    return MappingProxyType(shapes)


@lru_cache(maxsize=1)
def _line_centers():
    """计算自绘等粗折线字形的区域特征，返回与实拍点数顺序一致的矩阵。"""
    centers = []
    for name in _NAMES:
        ink = templates()[name][0]
        x, y, w, h = cv2.boundingRect(ink)
        centers.append(_features(ink[y:y + h, x:x + w] > 0))
    return np.asarray(centers, dtype=np.float32)


def rank(ink, references=None):
    """以牌角 ink 的统计量辨认点数，返回点数及匹配质量。保留 references 兼容教学调用方。"""
    if ink is None or ink.size == 0:
        return "?", 0.
    # 实拍使用独立的区域统计量。等粗线条的开发画布只在同样的特征空间内作严格匹配。
    # 参考中心之间最近距离约 15。限制半径并同时要求次近者明显更远，避免在两类之间猜牌。
    features = _features(ink)
    for family, limit in ((_CENTERS, 9), (_line_centers(), 6)):
        distances = np.linalg.norm(family - features, axis=1)
        first, second = distances.argsort()[:2]
        best = float(distances[first])
        # 七阶中不同牌位的 J 只有 8 至 12 列，抗锯齿相差一列就会使四格均值明显偏移。
        # 原首选为 J 且远离其他点数时，另验右侧直笔、顶部横笔和左弯钩。残缺竖线不能通过。
        if (family is _CENTERS and _NAMES[first] == "J" and 9 < best <= 17
                # 阿芙首关抬起的月牙 J 与 3 的距离差实测 4.8，普通 5 分界线会来回拒识。
                # 此处改用实测下限 4，仍必须通过下方长直笔与向左弯钩的形状验证。
                and distances[second] - best >= 4 and 24 <= ink.shape[0] <= 31
                and 8 <= ink.shape[1] <= 13):
            h, w = ink.shape
            # 实拍竖笔贯穿中间一半的行，普通牌宽 5 到 6 列，放大后最多 8 列。
            body = ink[h // 4:3 * h // 4]
            stem = np.flatnonzero(np.all(body, axis=0))
            foot = np.flatnonzero(ink[-1])
            if (4 <= len(stem) <= 8 and stem[-1] - stem[0] + 1 == len(stem)
                    and stem[0] >= 2 and stem[-1] >= w - 3 and not np.any(body[:, :1])
                    and np.max(ink[:3].sum(axis=1)) > len(stem)
                    and len(foot) >= 2 and foot[0] <= 1 and foot[-1] < stem[-1] - 1
                    and np.all(np.any(ink, axis=1))):
                return "J", .81
        if best <= limit and distances[second] - best >= 5:
            # 调用方要求质量不低于 0.8。该量只描述与样本的距离，不代表统计正确率。
            return _NAMES[first], 1. - best / 50
    return "?", 0.


def _suit_votes(tile):
    """统计同一张纸面里四类花色的着色点。未归类的光晕不当作花色。"""
    h,s,v=cv2.split(cv2.cvtColor(tile,cv2.COLOR_RGB2HSV))
    hues=h[(s>=60)&(v>=55)]
    counts=tuple(int(mask.sum()) for mask in ((hues<=8)|(hues>=169),(hues>=13)&(hues<=31),
                                                (hues>=48)&(hues<=90),(hues>=99)&(hues<=123)))
    return int(np.argmax(counts)),counts,len(hues)


def _corner_suit(rgb,x,top,raised):
    """中央被指针或人物图案盖住时，用两端同色角标和独立的半幅纹样互证。"""
    end=160 if raised else 139
    if x+110>rgb.shape[1] or top+end>rgb.shape[0]:
        return None
    # 使用实测牌顶、牌位和放大状态。普通和放大牌的角标位置不同，不能读到下一张牌的花色。
    zones=(((8,38,32,64),(82,128,110,160)) if raised else
           ((8,34,29,57),(78,114,103,138)))
    winner=None
    purity=1.
    for l,t,r,b in zones:
        idx,votes,total=_suit_votes(rgb[top+t:top+b,x+l:x+r])
        if votes[idx]<7 or votes[idx]<total*.84 or winner is not None and winner!=idx:
            return None
        winner=idx
        purity=min(purity,votes[idx]/total)
    # 实拍蓝光下羽毛 K 未遮的下半部有 342 个绿色点，抬起的羽毛 Q 上半有约 99 个。
    # 两个独立牌角都确认后才看这两块。选中牌被邻牌压住一角时不能借另一张牌补值。
    for first,last in ((53,97),(90,125),(46,75)):
        idx,votes,total=_suit_votes(rgb[top+first:top+last,x+16:x+78])
        if (idx==winner and votes[idx]>=74 and votes[idx]>=.87*sum(votes)
                and votes[idx]>=.38*total):
            return "RMFS"[winner],min(purity,votes[idx]/sum(votes))
    return None


def suit(rgb, x, top, *, raised=None):
    """优先从完整中央花纹判色。蓝光或人物遮挡时才补读同一张的两个小角标。"""
    if raised is None:
        raised=top<750
    end=top+(114 if raised else 105)
    if x<0 or top<0 or x+68>rgb.shape[1] or end>rgb.shape[0]:
        return "?",0.
    idx,votes,total=_suit_votes(rgb[top+48:end,x+21:x+68])
    if total>=150 and votes[idx]>=.84*total and (idx!=2 or votes[idx]>=300):
        return "RMFS"[idx],votes[idx]/total
    return _corner_suit(rgb,x,top,raised) or ("?",0.)


def _matches_corner(rgb, x, top, face, references, large=False,*,raised=None):
    """逐一核验 rgb 中 (x, top) 的期望牌 face 和尺寸 large，返回点数与花色是否都符合。"""
    ink = glyph(rgb, x, top)
    # 正常牌点数字高 24 至 26 行，上浮放大后为 28 至 30 行。排除位置正确但状态不符的牌。
    if ink is None or (ink.shape[0] >= 28) != large:
        return False
    value, quality = rank(ink, references)
    family, purity = suit(rgb, x, top, raised=raised)
    return value + family == face and quality >= .8 and purity >= .84


def teaching_corner(rgb,band,x,face,baseline=809):
    """返回本张未抬起的实测牌顶。教学列宽已在 teaching 核过，此处只验本张点数和花色。"""
    top=card_top(band,x)
    if abs(top-baseline)<=_TEACH_GAP and _matches_corner(rgb,x,top,face,templates(),raised=False):
        return top
    return None


def _planes(rgb, baseline):
    """在扩展带找横向纸边。只为本帧建立牌带的相对纵坐标，不移动或插值牌面像素。"""
    if not isinstance(rgb,np.ndarray) or rgb.shape!=(1080,1920,3) or rgb.dtype!=np.uint8:
        return
    l,t,r,b=position.expand((430,baseline-_TEACH_GAP-3,1490,baseline+_TEACH_GAP+3))
    paper=cv2.inRange(rgb[t:b,l:r],(180,180,180),(255,255,255))
    # 牌顶三行过半为白。统计相对前面三行新增的横边，排除穿过整带的纵框。
    wide=cv2.boxFilter((paper>0).astype(np.uint8),cv2.CV_16U,(44,1),normalize=False)>=27
    edges=wide[3:-2]&wide[4:-1]&wide[5:]&~wide[:-5]
    votes=edges.sum(axis=1)
    hits=np.flatnonzero(votes>=12)
    padded=None
    for group in np.split(hits,np.flatnonzero(np.diff(hits)>3)+1):
        if not len(group):
            continue
        row=int(group[votes[group].argmax()])+t+3
        dy=max(-position.RADIUS,min(position.RADIUS,row-baseline))
        if abs(row-baseline-dy)>_TEACH_GAP:
            continue
        if dy<0 and padded is None:
            padded=cv2.copyMakeBorder(rgb,position.RADIUS,0,0,0,cv2.BORDER_CONSTANT)
        view=rgb[dy:] if dy>=0 else padded[position.RADIUS+dy:]
        # 下移时保留所有可见数据，缺少花色等实际像素时由 glyph、suit 拒绝。
        yield view,dy


def teaching(rgb,left,right,baseline=809,*,raised=None):
    """返回点亮子列在实测牌边下的局部坐标，并提供恢复真实落点的偏移。"""
    found=[]
    for view,dy in _planes(rgb,baseline):
        edges=_bounds(_hand_band(view))
        if not edges or abs(edges[1]-edges[0]-(right-left))>27:
            continue
        dx=round((edges[0]+edges[1]-left-right)/2)
        dx=max(-position.RADIUS,min(position.RADIUS,dx))
        if abs(edges[0]-left-dx)>15 or abs(edges[1]-right-dx)>15:
            continue
        local=view[:,dx:] if dx>=0 else cv2.copyMakeBorder(view,0,0,-dx,0,cv2.BORDER_CONSTANT)
        band=_hand_band(local)
        if raised is not None:
            # 先排除把一排抬起牌当成普通顶边的另一种解释。
            residuals=[card_top(band,529+110*i)-(baseline-_LIFT*int(i+1 in raised)) for i in range(8)]
        else:
            # 实拍转花三张和弃牌五张的牌角分别距亮框左沿 5 和 7，普通教学齐左。
            x=left+{744:5,852:7}.get(left,0)
            residuals=[card_top(band,x)-baseline]
        if max(map(abs,residuals))>_TEACH_GAP:
            continue
        # 同一纸边的相邻行会有多个峰，只在实测亮框和顶边重合时合并。
        error=sum(map(abs,residuals))
        for i,(_,old_x,old_y,old_error) in enumerate(found):
            if abs(dx-old_x)<=15 and abs(dy-old_y)<=_TEACH_GAP:
                if error<old_error:
                    found[i]=(local,dx,dy,error)
                break
        else:
            found.append((local,dx,dy,error))
    if len(found)!=1:
        from .vine_ui import Moving
        raise Moving("点亮牌列位置不唯一，等待完整教学牌边")
    return found[0][:3]


def _read(rgb,pure=False,*,known_count=None):
    """根据未抬牌的共同顶边定位，抬升量、格距、牌面及张数在同一坐标系里交叉核验。"""
    matches={}
    # 只剩五张且整排同高时，纯上移可能与整排抬起混淆。保留牌盘计数作为独立基线。
    count_anchor=None
    for baseline in ((805,) if known_count and known_count>5 else (805,738)):
        for view,dy in _planes(rgb,baseline):
            cards=_relative_hand(view,pure,known_count=known_count)
            if baseline==738 and (len(cards)!=5 or not all(c["selected"] for c in cards)):
                continue
            if len(cards)==5 and len({c["selected"] for c in cards})==1:
                large=any((ink:=glyph(view,c["x"]-55,c["y"]-90)) is not None and ink.shape[0]>=28 for c in cards)
                # 两种解释只在另一条基线也落入允许范围时才需要张数栏辨别。
                offset=int(np.median([c["y"]-90+_LIFT*int(c["selected"])-805 for c in cards]))+dy
                peer=offset+(_LIFT if not cards[0]["selected"] else -_LIFT)
                if not large and abs(peer)<=position.RADIUS+_ROW_GAP:
                    if count_anchor is None:
                        from modules.vine import geometry
                        from . import table_fields
                        page=geometry.sections(cv2.cvtColor(rgb,cv2.COLOR_RGB2BGR),(table_fields.SIZE,))
                        count_anchor=[t for t in page.labels if t.text in {f"5/{n}" for n in range(5,13)}
                                      and t.bounds and vision.PAGE_SCORE<t.confidence<=1]
                    # 两种解释相隔 67 行。仅在小于半个抬升量的同组内用张数行消歧。
                    if len(count_anchor)!=1 or abs(count_anchor[0].y-(1006+offset))>24:
                        continue
            if not cards:
                continue
            mid=(cards[0]["x"]+cards[-1]["x"])//2
            if not position.inside(mid,805+dy,(959,805,979,805)):
                continue
            # 同帧不同横边候选会改变牌带裁边。九张实拍中 Q、J 均抬起时，
            # 两次读出的牌心相差 2 像素。用完整牌序和抬起集合归并，选最贴合真实顶边的那组。
            error=sum(abs(c["y"]+_LIFT*int(c["selected"])-90-805) for c in cards)
            for card in cards:
                card["y"]+=dy
            key=tuple((c["card"],c["selected"]) for c in cards)
            if key in matches:
                prior_error,prior=matches[key]
                # 只合并同一排的同一张牌。以本帧相邻牌距和实测牌纸高度区分其他位置的牌列。
                pitch=min(b["x"]-a["x"] for a,b in zip(cards,cards[1:]))
                if any(2*abs(a["x"]-b["x"])>=pitch or abs(a["y"]-b["y"])>=90
                       for a,b in zip(prior,cards)):
                    return []
                if prior_error<=error:
                    continue
            matches[key]=error,cards
    return next(iter(matches.values()))[1] if len(matches)==1 else []


def _relative_hand(rgb,pure,*,known_count=None):
    """先看亮色纸带，读不全再分离肤色和衣袖。两次均用本帧完整牌序，绝不拼接牌面。"""
    band=_hand_band(rgb)
    if band is None:
        return []
    original=_band_layout(rgb,band,pure,known_count)
    if original:
        return original
    # 边沁：第 4 张雪花 7 上方的亮袖子把顶边提前了约 15 行。实测袖子通道差
    # 多在 30 以上，而纸边在 6 到 8 左右。只分离已定位区域，再从左右边和字形重读。
    red,green,blue=cv2.split(rgb[_START:_STOP])
    spread=cv2.max(cv2.max(red,green),blue)-cv2.min(cv2.min(red,green),blue)
    neutral=cv2.bitwise_and(band,cv2.inRange(spread,0,20))
    return _band_layout(rgb,neutral,pure,known_count)


def _band_layout(rgb,band,pure,known_count):
    """用给定的同帧纸面候选同时核对顶边、点数、花色、相对抬高与张数。"""
    edges = _bounds(band)
    if edges is None:
        return []
    # 未扩容时每格 110 像素。以左右两边的中点确定起始牌位，抵消边框与裁切的几像素差异。
    left, right = edges
    # 教学可只点亮八张牌中的五张。这种画面须交给教学调用方核对指定位置，不能当作五张整手。
    # 从两侧各取一块邻接区域，遮罩后的牌纸七成以上为中性灰，使用六成作为保守拒识线。
    for start in (left - 96, right + 15):
        neighbor = rgb[812:894, start:start + 74]
        gray = cv2.inRange(neighbor, (117, 117, 117), (179, 179, 179))
        if cv2.countNonZero(gray) > .60 * gray.size:
            return []
    # 抬牌放大时多出左右各约 8 像素。只还原外沿，保留每张牌各自的纵坐标。
    # 纯上移的牌仍保持原宽。用点数实际高度分辨两种状态，避免首尾同时抬起时错减 16 像素。
    for first, x in ((True, left + 8), (False, right - 109 - 8)):
        top = card_top(band, x, table=True)
        if abs(top - 738) <= _ROW_GAP:
            ink = glyph(rgb, x, top)
            if ink is not None and ink.shape[0] >= 28:
                if first:
                    left += 8
                else:
                    right -= 8
    width = right - left + 1
    # 9 至 12 张共享展开区域，整数格距舍入后总宽不完全相同。逐个核对可行布局，只接受唯一整手。
    matches = []
    for count in (known_count,) if known_count is not None else range(5, 13):
        nominal=min((count-1)*110,792)
        # 实测 11 张去掉首张抬升扩边后宽 917，扣除纸宽 110 和两端描边共约 7，
        # 实际十个格距为 800。旧版共用 792 导致两端裁到 A 的笔画。按本帧外沿实测跨距。
        measured=width-117
        if abs(measured-nominal)>_LIFT//3:
            continue
        span=measured if count>=9 else nominal
        origin=left+round((width-span-110)/2)
        current=_layout(rgb,band,count,origin,span,pure)
        if not current:
            # 被遮边、悬停或整排一起抬起时，描边可能留在亮色带外。只在本帧候选中
            # 比较不同纸边归属；所有牌的值、花色、抬升与手牌数都得共同成立。
            variants={}
            for alternative in dict.fromkeys((span,nominal)):
                center=left+round((width-alternative-110)/2)
                for shift in (0,-1,1,-2,2,-3,3,-5,5,-7,7):
                    if center+shift==origin and alternative==span:
                        continue
                    candidate=_layout(rgb,band,count,center+shift,alternative,pure)
                    if candidate:
                        key=tuple((card["card"],card["selected"]) for card in candidate)
                        variants.setdefault(key,candidate)
                        if len(variants)>1:
                            return []
            if variants:
                current=next(iter(variants.values()))
        if current:
            matches.append(current)
    return matches[0] if len(matches) == 1 else []


def _layout(rgb, band, count, origin, span, pure=False):
    """核验 rgb 和白色牌带 band 上从 origin 横跨 span 像素、共 count 张的布局，失败返回空列表。"""
    result = []
    bases = []
    for index in range(count):
        # 逐次从起点算分数位置，防止扩容时每格舍入误差累计到末牌。
        x = origin + round(index * span / (count - 1))
        top = card_top(band, x, table=True)
        if top < 0:
            return []
        selected = abs(top - 738) < abs(top - 805)
        bases.append(top + _LIFT * int(selected))
        ink=glyph(rgb,x,top)
        if ink is None or not selected and ink.shape[0]>=28:
            return []
        value, rq = rank(ink)
        family, sq = suit(rgb, x, top, raised=selected)
        if value == "?" or family == "?":
            return []
        # 点击点位于牌纸中心附近，距离角标与相邻牌边缘有充足余量。
        result.append(dict(card=value + family, x=x + 55, y=top + 90, selected=selected,
                           rank_conf=rq, suit_conf=sq))
    # 红蔷薇实拍普通顶边 805、悬停 801、已选 738。用实际牌列中位数消去整排偏移，
    # 允许悬停和抗锯齿的局部变化，抬到一半或两组不一致的高度须等新图。
    base = sorted(bases)[len(bases)//2]
    if any(abs(y-base) > _LIFT//5 for y in bases):
        return []
    # 一次最多抬起五张。纯心允许两个不同位置读出相同的月牙或羽毛牌。
    if (not valid_copies([card["card"] for card in result], pure) or
            sum(card["selected"] for card in result) > 5):
        return []
    return result


def read_hand(rgb, *, pure=False):
    """读取完整 RGB 牌列，返回从左到右的牌面、选中状态、位置和质量，失败返回空列表。"""
    hand = _read(rgb,pure)
    if hand:
        LAST_N[0] = len(hand)
    return hand


def duplicate_issue(rgb,cards):
    """无牌组文字的接手帧只复核同码实体。返回首个不符的牌位与缺项，不返回原图或整手牌序。"""
    faces=[card["card"] for card in cards]
    for slot,card in enumerate(cards,1):
        face=card["card"]
        if faces.count(face)<2:
            continue
        # 牌心来自 _layout。未抬牌高约 173，右下角点数和左上角方向相反。
        # 仅翻转本格右下 53×44，沿用 glyph 的左侧 7 像素留白和原点数字形门槛。
        x,top=card["x"]-55,card["y"]-90
        if card["selected"]:
            return f"第{slot}位同码牌已放大，未用普通牌角核对"
        right=x+110
        if slot<len(cards):
            neighbor=cards[slot]
            right=min(right,neighbor["x"]-55-8*neighbor["selected"])
        reverse=rgb[top+129:top+173,right-53:right][::-1,::-1]
        value,quality=rank(glyph(reverse,7,0))
        if value!=face[0] or quality<.8:
            return f"第{slot}位同码牌两角点数未能互证"
        family=_corner_suit(rgb,x,top,False)
        if not family or family[0]!=face[1]:
            return f"第{slot}位同码牌两角花色与中央纹样未能互证"
    return None


def _same_row(rgb,original):
    """按本手实读数量复核整排。点数、花色或实际牌带不同就交回完整搜索。"""
    # 只剩五张时整排抬起和整排偏移可能相同，保留 _read 的张数锚点。
    # 扩容牌共用总宽，首次整手已核数量，后续仍须逐张重认并验证牌序。
    if (not 6<=len(original)<=12 or not all(isinstance(c,dict) for c in original)
            or not isinstance(rgb,np.ndarray) or rgb.shape!=(1080,1920,3) or rgb.dtype!=np.uint8):
        return []
    # 未抬的牌心对应实测顶边下 90，悬停时采用未点击牌的中位数。整排平移时原带不是硬限制。
    ys=sorted(c["y"] for c in original if not c.get("selected") and not c.get("press") and type(c.get("y")) is int)
    if not ys:
        return []
    dy=ys[len(ys)//2]-90-805
    if not position.near(0,dy,0,0):
        return []
    view=rgb[dy:] if dy>=0 else cv2.copyMakeBorder(rgb,-dy,0,0,0,cv2.BORDER_CONSTANT)
    hand=_relative_hand(view,original[0].get("pure",False),known_count=len(original))
    if (len(hand)!=len(original) or not position.inside((hand[0]["x"]+hand[-1]["x"])//2,805+dy,(959,805,979,805))
            or any(c["card"]!=o.get("card") for c,o in zip(hand,original))):
        return []
    for card in hand:
        card["y"]+=dy
    return hand


def checked_selection(rgb, original, *, refresh=False, lifting=False):
    """复核整手牌序与相对格距。抬牌动画首帧先查原牌列，不清楚就立即交给新帧做完整搜索。"""
    if not isinstance(original,(tuple,list)) or not original or not isinstance(original[0],dict):
        return None
    # 选择中只从首帧已经确认的布局继承牌组，不能因新图误读成重牌就改变牌组。
    hand = _same_row(rgb,original)
    # 悬停中的斜牌只查原牌列。前几帧不在同一张歪斜图上再搜整手，让临按守卫直接取下一帧。
    # 末次稳定判定、重定位及整排五张仍走完整搜索，必须通过下方牌序和实际受点区域核实。
    if not hand and (not lifting or len(original)<=5):
        count=len(original) if lifting and 5<=len(original)<=12 else None
        hand = _read(rgb,original[0].get("pure",False),known_count=count)
    if not hand or len(hand) != len(original):
        return None
    for index,(new,old) in enumerate(zip(hand,original)):
        # 只接受完整识别结果产生的整数屏幕坐标。空记录、字符串及非数值不能参与比较。
        if (not isinstance(old, dict) or not isinstance(old.get("x"), int)
                or not isinstance(old.get("y"), int) or not isinstance(old.get("selected"), bool)):
            return None
        # 两张图分别重建了整排纸边、间距、点数和花色。牌序不变时允许整排及悬停位移。
        if (new["card"]!=old.get("card") or index and
                (new["x"]<=hand[index-1]["x"] or old["x"]<=original[index-1]["x"])):
            return None
        if old.get("press"):
            # 临按许可仅绑定待选的这一张。旧点离开本张可见牌纸时作废，绝不能点到移来的下一张。
            left,right=new["x"]-55,new["x"]+55
            if index:
                previous=hand[index-1]
                left=max(left,previous["x"]+55+8*previous["selected"])
            if index+1<len(hand):
                following=hand[index+1]
                right=min(right,following["x"]-55-8*following["selected"])
            if (new["selected"] or not left<old["x"]<right
                    # 牌纸高约 180，按下位置可落到中下方，避开中央花色和两角。
                    or not new["y"]-42<old["y"]<new["y"]+67):
                return None
    if refresh:
        for new,old in zip(hand,original):
            old.update(x=new["x"],y=new["y"]+(67 if new["selected"] else 0),selected=False)
    return {n for n, card in enumerate(hand, 1) if card["selected"]}


def raised_eight(rgb):
    """供原有抬牌入口调用，仅返回含选中牌的八张完整手牌，其他布局返回空列表。"""
    hand = _read(rgb)
    return hand if len(hand) == 8 and any(c["selected"] for c in hand) else []


def raised_overlap(rgb):
    """供扩容接手入口调用，只有确认含抬牌的 9 至 12 张重叠布局才返回整手。"""
    hand = _read(rgb)
    return hand if len(hand) > 8 and any(c["selected"] for c in hand) else []
