"""红藤补牌批量比较。只加速已按点数从大到小排列的试牌，真正点击仍用原手牌穷举。

每一行是一个补牌结果，每一列是一种出法。按相邻点数相同的位置归类，对同一类复用原计分器
的牌型、实际计分张数、次数、加乘顺序及情绪。每次最多处理一副余牌的一轮样本。
"""
from functools import lru_cache
from itertools import combinations

import numpy as np

from .hand_rules import ALLIES, DECK, ORDER, RANKS, SUITS, identify, valid_copies

# 单副普通牌组 52 张。编号先按阶再按花色排序，四张相邻牌的点数相同。
_CARDS = {face: number for number, face in enumerate(DECK)}
_SUIT = np.array([SUITS.index(face[1]) for face in DECK], dtype=np.uint8)
_ALLY = np.array([SUITS.index(ALLIES[face[1]]) for face in DECK], dtype=np.uint8)
# 五张牌最多有四个相邻关系，0～15 记录点数相等的位置，另外四种保留给连环与同族。
_STRAIGHT, _FLUSH, _BOTH, _ALLY_PAIR = 16, 17, 18, 19


@lru_cache(maxsize=60)
def _positions(count, width):
    """以手牌张数和出牌宽度返回原序组合下标。最多十二种容量、五种宽度。"""
    indices = np.asarray(tuple(combinations(range(count), width)), dtype=np.intp)
    indices.setflags(write=False)
    return indices.T


@lru_cache(maxsize=5)
def _forms(width):
    """只缓存五种宽度的固定牌型索引，不保留任何一局的构筑或牌面。"""
    return tuple(_patterns(width))


def _patterns(width):
    """用相隔两级的样例询问普通判型器，按重复模式返回牌型和参与计分的下标。"""
    for bits in range(1 << (width-1)):
        if width == 5 and bits == 15:
            continue  # 同点数只有四种花色，五张同点数不在普通牌组里。
        rank, suit = len(RANKS)-1, 0
        example = []
        for i in range(width):
            if i:
                if bits & (1 << (i-1)):
                    suit += 1
                else:
                    rank -= 2
                    suit = 0
            # 只含不同点数时也要排除同花，按点数段轮换花色。
            example.append(RANKS[rank] + SUITS[((rank//2)+suit) % len(SUITS)])
        kind, matched = identify(tuple(example))
        yield bits, kind, tuple(i for i,c in enumerate(example) if c in matched)
    if width in (4,5):
        # 同盟使同族可能含同点数的两张牌，需单独处理互斥集的“点数互异”。
        for key, kind in ((_STRAIGHT, "连环"), (_FLUSH, "同族"), (_BOTH, "族中秘闻"), (_ALLY_PAIR, "同族")):
            # 宽容允许四张。同族与连环的计分位置随实际宽度变化，不能在四行矩阵里写第五行。
            yield key, kind, tuple(range(width))


def _transforms(table, width):
    """按本手持有、剩余次数和出牌宽度，预先生成计分位置、起始值以及结尾的加乘变换。"""
    shape = _ALLY_PAIR + 1
    counted = np.zeros((width, shape), dtype=np.bool_)
    base, red, scale, end = np.zeros((4, shape), dtype=np.float64)
    for key, kind, matches in _forms(width):
        slots = tuple(range(width)) if table.radiate else matches
        counted[list(slots), key] = True
        distinct = (key == 0 or key in (_STRAIGHT, _FLUSH, _BOTH)) and "互斥集" in table.names
        effect = kind, len(slots), width-len(slots), distinct
        gain, factor, add = table.effects.get(effect) or table._whole(*effect)
        blue, initial = table.numbers[kind]
        base[key], red[key], scale[key], end[key] = blue+gain, initial, factor, add
    return counted, base, red, scale, end


def _encode(rows, pure=False):
    """校验每手的宽度、唯一性、牌阶顺序和合法性。只允许一至十二张的等宽试牌。"""
    if not 1 <= len(rows[0]) <= 12:
        raise ValueError("补牌试算需要 1 至 12 张手牌")
    for hand in rows:
        if (len(hand) != len(rows[0]) or any(c not in _CARDS for c in hand) or not valid_copies(hand, pure)
                or any(ORDER[a[0]] < ORDER[b[0]] for a,b in zip(hand, hand[1:]))):
            raise ValueError("补牌试算需要符合当前牌组、降序且等宽的牌码")
    return np.array([[_CARDS[c] for c in row] for row in rows], dtype=np.uint8)


class Trials:
    """将一份不可变计分状态用于多个补牌方案，不跨出牌、弃牌和购物共享。"""

    def __init__(self, table):
        """输入原计分器快照，按局内真实顺序将每张牌的加乘效果展开一次。"""
        self.pure = table.pure
        self.faces = _ALLY if table.alliance else _SUIT
        self.step = 2 if table.jump else 1
        self.short = table.short
        self.single = np.asarray([table.cards.get(c) or table._single(c) for c in DECK], dtype=np.float64).T
        # 加速表与真实出牌的逐手计分器共用同一份只读状态。只有加速层索引错误才改走逐手计算，
        # 不捕获画面不符、用户急停、窗口失焦或未核实的牌码，也不重新生成任何输入动作。
        self.table = table
        self.actions = {}
        self.slow = False

    def _fallback(self, check, error):
        """实战传入的是本局控制器的 check。先报原判定现场，再降级当前估分表。"""
        ctx = getattr(check, "__self__", None)
        if self.table.fallback:
            # 主循环同步取当前异常并留本帧，一次索引错误只报一次。
            self.table.fallback()
        elif getattr(ctx, "task_id", None) == "vine":
            from modules.recovery import incidents
            incidents.signal(ctx, "exception", frame=ctx._frame, error=error, expected="牌局")
        else:
            raise error
        if check:
            check()
        self.slow = True

    def _scores(self, encoded, width):
        """对已核实的矩阵批量求同一出牌宽度下的所有分数，保留原序。"""
        picks = _positions(encoded.shape[1], width)
        cards = [encoded[:, cols] for cols in picks]
        ranks = [column // 4 for column in cards]
        codes = np.zeros(cards[0].shape, dtype=np.uint8)
        # 点数已降序，重复牌必相邻，相邻差不超过对应上限即可判连续。
        # 普通三、四张的掩码仍按点数归类。只有宽容才让四张进入花色和连环判断。
        check_run = width == 5 or self.short and width == 4
        if check_run:
            run = np.ones_like(codes, dtype=np.bool_)
            suit = self.faces[cards[0]]
            same = np.ones_like(run)
        for i in range(1, width):
            delta = ranks[i-1] - ranks[i]
            codes |= (delta == 0).astype(np.uint8) << (i-1)
            if check_run:
                run &= delta <= self.step
                same &= self.faces[cards[i]] == suit
        if check_run:
            run &= codes == 0
            codes[same & (codes != 0)] = _ALLY_PAIR
            codes[same & (codes == 0)] = _FLUSH
            codes[run] = _STRAIGHT
            codes[run & same] = _BOTH if width==5 else _FLUSH

        # 先按原牌序逐张施加效果，再结算整手。掩码外的牌不加传闻、不改变可信度。
        # 按需生成，四张和五张的边界分别取自各自的候选集合。
        if width not in self.actions:
            self.actions[width] = _transforms(self.table, width)
        used, base, initial, scale, end = self.actions[width]
        value, factor, add = self.single
        blue, red = base[codes], initial[codes]
        for i, card in enumerate(cards):
            hit = used[i, codes]
            blue += value[card] * hit
            red = np.where(hit, red*factor[card]+add[card], red)
        return (blue * (red*scale[codes] + end[codes])).astype(np.int64)

    def scores(self, rows, width):
        """核对用接口。返回不超过一轮的牌面中，按原序枚举的指定张数出法矩阵。"""
        if (not rows or len(rows)>len(DECK) or type(width) is not int
                or not 1 <= width <= min(len(rows[0]),5)):
            raise ValueError("补牌数量或选牌张数不正确")
        return self._scores(_encode(rows,self.pure), width)

    def best_positions(self, rows, check=None):
        """一次校验并编码等宽牌组，返回各手最优的零基牌位。加速表失效时由原 solve 接回。"""
        if not rows:
            return []
        if len(rows) > len(DECK):
            raise ValueError("补牌试算一次最多一副牌")
        if self.slow:
            return None
        encoded = _encode(rows, self.pure)
        count = encoded.shape[1]
        scores = [-1] * len(rows)
        picks = [()] * len(rows)
        # 与 solve 一致，同分先选张数多、牌位靠左的出法。每种宽度仍交还急停与时限检查。
        for width in range(min(5, count), 0, -1):
            if check:
                check()
            try:
                matrix = self._scores(encoded, width)
            except IndexError as exc:
                self._fallback(check, exc)
                return None
            columns = _positions(count, width).T
            for i, col in enumerate(matrix.argmax(axis=1)):
                score = int(matrix[i, col])
                if score > scores[i]:
                    scores[i] = score
                    # 转成 Python 整数，复用生成计分矩阵时的原序列索引，纯心同码也保留各自的位置。
                    picks[i] = tuple(columns[col].tolist())
        return picks

    def highs(self, rows, check=None):
        """按试牌顺序给出每一手的可得最高分。按宽度检查 F9，不把各手的组合矩阵同时保存在内存。"""
        if not rows:
            return []
        if len(rows)>len(DECK):
            raise ValueError("补牌试算一次最多一副牌")
        encoded = _encode(rows,self.pure)
        high = np.zeros(len(rows), dtype=np.int64)
        for width in range(1, min(len(rows[0]), 5)+1):
            if check:
                check()
            if not self.slow:
                try:
                    high = np.maximum(high, self._scores(encoded, width).max(axis=1))
                    continue
                except IndexError as exc:
                    # 逐手重算这一宽度，不提交部分估分。
                    self._fallback(check, exc)
            for i, row in enumerate(rows):
                best = 0
                for index, chosen in enumerate(combinations(row, width)):
                    if check and index % 32 == 0:
                        check()
                    best = max(best, self.table.points(chosen))
                high[i] = max(high[i], best)
        return high.tolist()
