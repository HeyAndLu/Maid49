"""红藤秘弈独立计分器。按公开卡面、教学算例及本项目牌局回放重建计分顺序。

卡面核对 https://silverpalace.life/zh-hans/database/scarlet-gambit/
教学先后顺序核对 https://silvernia.dev/zh-tw/guides/scarlet-gambit/
"""

from itertools import combinations

from . import growth, bonus_rules
from .hand_rules import ALLIES, BASE, RANKS, LAGER, hand_level, identify, parse


# 牌阶从二开始，十以上的人物牌计十分，A 计十一分。
_VALUE = {r: 11 if r == "A" else min(i, 10) for i, r in enumerate(RANKS, 2)}

# 同牌型只结算一次。社区包含关系表漏列三二互证的三方效果，五阶十一回合的三位之冠
# 有实得 286×36=10296 作为依据。众者之冠卡面条件相同，先按同一规则计算，待独立实测。
_FAMILY_BONUSES = {
    "成对": ("双子之冠", 8, "孪生之冠", 50),
    "双发": ("镜中之冠", 10, "默契之冠", 60),
    "三方": ("众者之冠", 12, "三位之冠", 80),
    "连环": ("流淌之冠", 12, "承继之冠", 60),
    "同族": ("同乐之冠", 10, "血亲之冠", 60),
}
_INCLUDES = {"四家族": ("成对", "双发", "三方"), "三二互证": ("成对", "双发", "三方"),
             "三方": ("三方", "成对"), "双发": ("成对", "双发"), "族中秘闻": ("连环", "同族"),
             "散证": ()}
_CROWN = {"金月之冠": "M", "血蔷之冠": "R", "霜雪之冠": "S", "长风之冠": "F"}


def val(rank):
    """输入单张牌的点数代码，返回卡面基础传闻。"""
    return _VALUE[rank]


class Table:
    """保存本次出牌计算需要的状态快照；不写回局内持有、历史和次数。"""

    def __init__(self, state, discards=None):
        """输入当前状态与可选的剩余弃数覆盖值，建立牌型及等级的独立记录。"""
        # 提示由本局接管者提供，计分器本身不操作桌面或写磁盘。
        self.fallback = state.get("batch_warning")
        levels = state.get("levels", {})
        self.level = {kind: hand_level(levels, kind) for kind in BASE}
        self.numbers = {kind: tuple(levels.get(kind, pair)) for kind, pair in BASE.items()}
        # 同局第 4 次双发当手已按新等级计分。只更新本次预测的双发分量，
        # 其他牌型及其公信加成不变。真实局内等级仍由回执确认后在 advance 中推进一次。
        self.favor_upgrade = any(k["name"] == bonus_rules.FAVOR and
                                 (k.get("earned", 0)+1) % bonus_rules.FAVOR_INTERVAL == 0
                                 for k in state.get("knowers", ()))
        if self.favor_upgrade:
            kind, blue, red = LAGER["双料拉格"]
            old = self.numbers[kind]
            self.numbers[kind] = old[0]+blue, old[1]+red
        # 先复制所有原始数值，防止商店模拟、换位或下一手的弃数改变已创建的估分器。
        # 保留真实槽位顺序。既有成长先与该槽的固定情绪加成相加，再由该槽和后续槽位的乘算放大。
        bank = {growth.STABLE: growth.STEP * growth.stacks(state),
                growth.FULL: growth.FULL_STEP * growth.stacks(state, growth.FULL)}
        self.items = tuple((k["name"], k.get("blue", 0),
                            k.get("red", 0) + k.get("panel_adjustment", 0) + bank.get(k["name"], 0),
                            k.get("joy", 1))
                           for k in state.get("knowers", ()))
        self.names = frozenset(name for name, *_ in self.items)
        # 同一牌型、计分人数与未计分人数共用变换，按当前槽的成长次数冻结快照。
        self.extra = {k["name"]: dict(k) for k in state.get("knowers", ())
                      if k["name"] in bonus_rules.EFFECTS}
        # 同谋按实际占位计算。没有识别名称的旧槽位只计人数，绝不附送其他增益。
        self.seats = len(self.items) + state.get("prior_slots", 0)
        self.pure = state.get("pure", False)
        self.alliance = "同盟" in self.names
        self.jump = "跳跃" in self.names
        self.short = "宽容" in self.names
        self.radiate = "辐射" in self.names
        self.last = state.get("last_play", state.get("plays") == 1)
        self.remaining = state.get("disc", 0) if discards is None else discards
        # 缓存限于这次构筑。单牌不超过 52 种，整手按牌型、计分张数等有限特征共享。
        self.cards = {}
        self.effects = {}

    def _single(self, card):
        """输入一张计分牌，返回传闻增量、可信度乘数与加数，包含所有额外触发。"""
        rank, suit = card
        face = rank in "JQK" or "群像" in self.names
        # 依牌面区分奇偶，不把值十分的 J、Q、K 当作偶数。
        odd, even = rank in "A3579", rank in "2468T"
        repeats = (1 + int(face and "安可" in self.names)
                   + int(odd and "奇数至上" in self.names) + int(even and "偶数至上" in self.names))
        value = _VALUE[rank]
        factor, extra = 1, 0
        for name, *_ in self.items:
            # 每张牌从头到尾按槽位生效，故加冕只放大排在它前面的可信度增量。
            if name in _CROWN:
                target = _CROWN[name]
                if suit == target or (self.alliance and ALLIES[suit] == ALLIES[target]):
                    extra += 3
            elif face and name == "首秀":
                extra += 6
            elif face and name == "上流阶层":
                value += 30
            elif odd and name == "奇巧之冠":
                value += 31
            elif even and name == "偶合之冠":
                extra += 4
            elif rank in "KQ" and name == "加冕":
                factor *= 2
                extra *= 2
        # 将同一张牌的多次触发连起来，保持每次先乘再加的等价形式。
        boost, add = 1, 0
        for _ in range(repeats):
            boost *= factor
            add = add * factor + extra
        result = (value * repeats, boost, add)
        self.cards[card] = result
        return result

    def _whole(self, kind, count, skipped, unique):
        """按牌型、计分数、未计分数及点数互异标记，返回整手加成的传闻增量和可信度变换。"""
        groups = _INCLUDES.get(kind, (kind,))
        upgraded = int(self.favor_upgrade and kind=="双发")
        blue, factor, bonus = 0, 1, 0
        for name, trait_blue, trait_red, joy in self.items:
            # 成对等五种“包含”效果只触发一次。与同一槽的附加情绪分开计算。
            for group in groups:
                red_name, red, blue_name, value = _FAMILY_BONUSES[group]
                if name == red_name:
                    bonus += red
                if name == blue_name:
                    blue += value
            # 局内次数与等级取上面冻结的状态；比较弃法时调用者另建扣过一次弃数的快照。
            # 储君按实际计分张数在自己的槽位加一次。前置愉悦使一张和五张
            # 各多估 1 和 5 可信度。它不随逐牌效果重触发，也不受前面槽位的倍率影响。
            if name == "储君之冠":
                blue += 3 * count
                bonus += 2 * count
            elif name == "节俭":
                blue += 25 * self.remaining
            elif name == "穷途之冠" and self.remaining >= 2:
                bonus += 15
            elif name == "同谋":
                bonus += 3 * self.seats
            elif name == "高等教育":
                blue += 15 * (self.level[kind]+upgraded)
            elif name == "公信之冠":
                bonus += 2 * (sum(self.level.values())+upgraded)
            # 计分张数是实际牌数，额外触发不会让一张牌重复占用多个位置。
            elif name == "互斥集" and unique and count >= 2:
                blue += 60
            elif name == growth.FULL and count == 5:
                # 旧层数已经按知情者槽位计入，当前手只增加一层。试算不写回实战。
                bonus += growth.FULL_STEP
            elif name == "二进之冠" and count == 2:
                bonus += 15
            elif name == "弃子之冠":
                blue += 20 * skipped
            elif name == growth.STABLE and skipped == 2:
                # 本手立即享受新的一层。此处只是估分，不改局内记录。
                bonus += growth.STEP
            elif name == "孤行之冠":
                bonus += 4 * skipped
            # 只读之前已确认的成长和本手触发条件，不能重复写入。放大前先计同槽加数。
            multiplier = 1
            if name in self.extra:
                bump, extra_red, multiplier = bonus_rules.increases(self.extra[name], kind)
                blue += bump
                bonus += extra_red
            if name == "亲与爱" and "同族" in groups:
                multiplier = 2
            elif (name == "最后一战" and self.last) or (name == "顺与从" and "连环" in groups):
                multiplier = 3
            blue += trait_blue
            factor *= multiplier * joy
            bonus = (bonus * multiplier + trait_red) * joy
        result = (blue, factor, bonus)
        self.effects[kind, count, skipped, unique] = result
        return result

    def settle(self, chosen):
        """输入至多五张已经核验的牌，返回牌型、计分牌、两项分量。"""
        kind, scored = identify(chosen, self.alliance, self.jump, self.short)
        blue, red = self.numbers[kind]
        if not self.items:
            return kind, scored, blue + sum(_VALUE[c[0]] for c in scored), red
        # 先确定真正参与的牌，每张牌按原始顺序使用固定变换，再统一结算整手和附加情绪。
        if self.radiate:
            scored = chosen
        for card in scored:
            value, factor, add = self.cards.get(card) or self._single(card)
            blue += value
            red = red * factor + add
        distinct = "互斥集" in self.names and len({c[0] for c in scored}) == len(scored)
        key = (kind, len(scored), len(chosen) - len(scored), distinct)
        gain, factor, add = self.effects.get(key) or self._whole(*key)
        return kind, scored, blue + gain, red * factor + add

    def points(self, chosen):
        """输入已核验的牌码元组，只返回预计总分；小数保留到最后，按保守整数估计。"""
        _, _, blue, red = self.settle(chosen)
        return int(blue * red)

    def detail(self, chosen):
        """输入原序选牌元组，返回含原牌及实际计分牌的独立结果字典。"""
        kind, scored, blue, red = self.settle(chosen)
        grade=self.level[kind]+int(self.favor_upgrade and kind=="双发")
        return {"牌型": kind, "等级": grade, "出牌": list(chosen),
                "计分牌": list(scored), "传闻": blue, "可信度": red, "分数": int(blue * red)}


def evaluate(cards, state=None, discards=None):
    """按当前构筑及剩余弃数结算一至五张牌，返回单次出牌的计分详情。"""
    chosen = tuple(parse(cards, pure=(state or {}).get("pure", False)))
    if len(chosen) > 5:
        raise ValueError("只允许对一次出牌计分")
    return Table(state or {}, discards).detail(chosen)


def sample_scorer(state, discards=None):
    """输入状态及模拟时剩余弃数，返回只接收一至五张牌并计算整数分数的函数。"""
    table = Table(state, discards)

    def score(cards):
        """输入候选牌组，保留牌序和单牌触发顺序，输出预计分数。"""
        chosen = tuple(parse(cards, pure=(state or {}).get("pure", False)))
        if len(chosen) > 5:
            raise ValueError("单次估分最多五张牌")
        return table.points(chosen)

    return score


def solve(cards, state=None, discards=None):
    """输入一副手牌、局内记录及可选剩余弃数，返回按分数排序的各合法出法与一基位置。"""
    hand = parse(cards, pure=(state or {}).get("pure", False))
    if len(hand) > 12:
        raise ValueError("红藤手牌上限为十二张")
    return _solve_hand(hand, state or {}, discards)


def _solve_hand(hand, view, discards):
    """仅供 solve 和出弃决策在完成牌码、重复张数及手牌上限校验后调用。"""
    table = Table(view, discards)
    check = view.get("check")
    # 同分时优先多换牌，再按画面从左到右稳定选择，确保中断后恢复出牌位置一致。
    rows = []
    for n in range(min(5, len(hand)), 0, -1):
        for positions in combinations(range(len(hand)), n):
            # 每 32 组向调用方交还一次急停检查，复杂牌面不必等到枚举结束。
            if check and len(rows) % 32 == 0:
                check()
            row = table.detail(tuple(hand[i] for i in positions))
            row["位置"] = [i + 1 for i in positions]
            rows.append(row)
    rows.sort(key=lambda row: row["分数"], reverse=True)
    return rows
