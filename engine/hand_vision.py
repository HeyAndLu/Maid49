"""读取国服 1080p 红藤手牌。输入为 RGB 数组，所有计算均在内存完成。"""

from functools import lru_cache
from types import MappingProxyType

import cv2
import numpy as np

from .hand_features import RANK_MEANS
from .hand_rules import valid_copies


# 上层在开局时清空此记录。只在成功识别整手后更新，旧张数不参与识别新一帧。
LAST_N = [None]

# 实拍牌带上端最低到印章教学的 690 行，底部 925 行以上足以同时覆盖普通牌和升起牌。
_START, _STOP = 680, 925
# 国服牌桌定宽布局，左右窗饰在第 430 列外及第 1490 列后，不计入白色牌纸。
_LEFT, _RIGHT = 430, 1490
_NAMES = tuple(RANK_MEANS)
_CENTERS = np.asarray(tuple(RANK_MEANS.values()), dtype=np.float32)


def _hand_band(rgb):
    """从完整 rgb 画面提取牌纸的亮色掩码，保留原横坐标。输入无效时返回 None。"""
    if (not isinstance(rgb, np.ndarray) or rgb.shape != (1080, 1920, 3)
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


def card_top(band, x):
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
        if any(abs(int(row) - y) <= 5 for y in (690, 738, 757, 805)):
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


def suit(rgb, x, top):
    """从 rgb 牌纸 (x, top) 中部统计有色区域，返回花色代号及主色所占比例。"""
    # 放大的 J、Q 和 K 中心有浅色人物遮住部分花纹，向下多覆盖 9 行以读全月牙。
    end = top + (114 if top < 750 else 105)
    if x < 0 or top < 0 or x + 68 > rgb.shape[1] or end > rgb.shape[0]:
        return "?", 0.
    # 避开相邻牌、点数字形与教学提示下缘。饱和度下限 60 可保留偏灰的绿羽毛。
    h, s, v = cv2.split(cv2.cvtColor(rgb[top + 48:end, x + 21:x + 68], cv2.COLOR_RGB2HSV))
    hues = h[(s >= 60) & (v >= 55)]
    if len(hues) < 150:
        return "?", 0.
    # OpenCV 色相周期为 180。四种实拍纹样中心约为 178、20、83、110，红色跨越零点。
    counts = ((hues <= 8) | (hues >= 169), (hues >= 13) & (hues <= 31),
              (hues >= 48) & (hues <= 90), (hues >= 99) & (hues <= 123))
    votes = [int(mask.sum()) for mask in counts]
    index = int(np.argmax(votes))
    quality = votes[index] / len(hues)
    # 淡绿容易和背景装饰混淆，因此额外要求有成片的绿色。其他色也须占绝对多数。
    if quality < .84 or (index == 2 and votes[index] < 300):
        return "?", 0.
    return "RMFS"[index], quality


def _matches_corner(rgb, x, top, face, references, large=False):
    """逐一核验 rgb 中 (x, top) 的期望牌 face 和尺寸 large，返回点数与花色是否都符合。"""
    ink = glyph(rgb, x, top)
    # 正常牌点数字高 24 至 26 行，上浮放大后为 28 至 30 行。排除位置正确但状态不符的牌。
    if ink is None or (ink.shape[0] >= 28) != large:
        return False
    value, quality = rank(ink, references)
    family, purity = suit(rgb, x, top)
    return value + family == face and quality >= .8 and purity >= .84


def _read(rgb, pure=False):
    """逐张核对当前 rgb，不更改历史张数。整手不完整时返回空列表。"""
    band = _hand_band(rgb)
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
        top = card_top(band, x)
        if abs(top - 738) <= 5:
            ink = glyph(rgb, x, top)
            if ink is not None and ink.shape[0] >= 28:
                if first:
                    left += 8
                else:
                    right -= 8
    width = right - left + 1
    # 9 至 12 张的牌列总宽相同，宽度本身不能分辨张数。逐个核对可行布局，仅接受唯一整手。
    matches = []
    for count in range(5, 13):
        span = min((count - 1) * 110, 792)
        # 实拍牌框有 7 像素左右的外缘，首尾遮盖可减去几列，给定 15 像素总偏差。
        error = width - span - 110
        if abs(error) > 15:
            continue
        origin=left + round(error / 2)
        current=_layout(rgb, band, count, origin, span, pure)
        if not current and count>=9:
            # 阿芙九张实测：末张 2 抬起后，横向 1311 能读到字，1312 会裁到边缘。
            # 只在标准读法缺字时将整列起点平移至多三像素。牌序与抬起位置有歧义就等待。
            variants={}
            for shift in (-1,1,-2,2,-3,3):
                candidate=_layout(rgb,band,count,origin+shift,span,pure)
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
    for index in range(count):
        # 逐次从起点算分数位置，防止扩容时每格舍入误差累计到末牌。
        x = origin + round(index * span / (count - 1))
        top = card_top(band, x)
        selected = abs(top - 738) <= 5
        if not selected and abs(top - 805) > 5:
            return []
        value, rq = rank(glyph(rgb, x, top))
        family, sq = suit(rgb, x, top)
        if value == "?" or family == "?":
            return []
        # 点击点位于牌纸中心附近，距离角标与相邻牌边缘有充足余量。
        result.append(dict(card=value + family, x=x + 55, y=top + 90, selected=selected,
                           rank_conf=rq, suit_conf=sq))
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


def checked_selection(rgb, original):
    """与 original 的整手牌序、坐标复核，返回 rgb 中从 1 起算的选中集合，冲突返回 None。"""
    if not isinstance(original,(tuple,list)) or not original or not isinstance(original[0],dict):
        return None
    # 选择中只从首帧已经确认的布局继承牌组，不能因新图误读成重牌就改变牌组。
    hand = _read(rgb,original[0].get("pure",False))
    if not hand or len(hand) != len(original):
        return None
    for new, old in zip(hand, original):
        # 只接受完整识别结果产生的整数屏幕坐标。空记录、字符串及非数值不能参与比较。
        if (not isinstance(old, dict) or not isinstance(old.get("x"), int)
                or not isinstance(old.get("y"), int) or not isinstance(old.get("selected"), bool)):
            return None
        # 同一牌列放大后中心偏移几个像素。纵向只允许同位或一档抬升，不能接纳整排错位。
        gap = abs(new["y"] - old["y"])
        if (new["card"] != old.get("card") or abs(new["x"] - old["x"]) > 8
                or (gap > 6 and (new["selected"] == old["selected"] or not 57 <= gap <= 72))):
            return None
    return {n for n, card in enumerate(hand, 1) if card["selected"]}


def raised_eight(rgb):
    """供原有抬牌入口调用，仅返回含选中牌的八张完整手牌，其他布局返回空列表。"""
    hand = _read(rgb)
    return hand if len(hand) == 8 and any(c["selected"] for c in hand) else []


def raised_overlap(rgb):
    """供扩容接手入口调用，只有确认含抬牌的 9 至 12 张重叠布局才返回整手。"""
    hand = _read(rgb)
    return hand if len(hand) > 8 and any(c["selected"] for c in hand) else []
