"""红藤秘弈的普通牌组规则。依据公开牌面与项目回放独立编写，仅处理牌面和等级。

规则核对 https://silverpalace.life/zh-hans/database/scarlet-gambit/
类型包含关系核对 https://nod.wiki/zh-cn/silver-palace/wiki?area=terms&sp=combat
"""

# 牌阶与传闻不同。A 只在 K 之后，T 代表十，人物牌均值十但牌阶不同。
RANKS = "23456789TJQKA"
ORDER = {rank: i for i, rank in enumerate(RANKS)}
SUITS = "MRSF"
DECK = tuple(rank + suit for rank in RANKS for suit in SUITS)
_VALID = frozenset(DECK)

# 同盟只改变花色判断，保留原始牌码，方便按位置结算皇冠效果。
ALLIES = {"M": "M", "R": "M", "S": "S", "F": "S"}

# 每行由牌型、初始传闻和可信度、对应拉格、每级增加的两项数值组成。
# 初值与增量来自游戏九种牌型说明，饮品名称另与项目的普通局商店回执核过。
_FAMILIES = (
    ("散证", 10, 1, "孤独拉格", 10, 2),
    ("成对", 30, 2, "琥珀拉格", 15, 2),
    ("双发", 40, 2, "双料拉格", 20, 2),
    ("三方", 40, 3, "三花拉格", 20, 2),
    ("连环", 40, 4, "五月拉格", 30, 3),
    ("同族", 50, 6, "同心拉格", 15, 3),
    ("三二互证", 60, 6, "烟熏拉格", 25, 3),
    ("四家族", 80, 8, "四彩拉格", 40, 4),
    ("族中秘闻", 100, 10, "完美拉格", 40, 5),
)
BASE = {name: (blue, red) for name, blue, red, *_ in _FAMILIES}
LAGER = {drink: (name, db, dr) for name, _, _, drink, db, dr in _FAMILIES}
_STEP = {name: (db, dr) for name, db, dr in LAGER.values()}


def hand_level(levels, name):
    """输入牌型到实际数值对的记录与指定牌型，按两列同时校验后返回从一开始的等级。"""
    if name not in levels:
        return 1
    base, factor = BASE[name]
    blue, red = levels[name]
    step, increase = _STEP[name]
    # 回执中的两列应对应相同的整级数。异常值不可给公信之冠额外加分。
    if type(blue) is not int or type(red) is not int:
        raise ValueError("牌型数值必须是整数")
    count, rest = divmod(blue - base, step)
    if rest or count < 0 or factor + count * increase != red:
        raise ValueError(f"{name}的传闻和可信度不符合拉格升级规则")
    return 1 + count


def valid_copies(cards, pure=False):
    """输入已确认的牌码序列，检查数量上限。普通牌不重复，纯心仅对两种起手花色容许同码。"""
    if not pure:
        return len(set(cards)) == len(cards)
    # 纯心每种花色 26 张。未得到分点数卡表前，最多接纳两份相同点色，必须来自不同牌位。
    return all(c[1] in "MF" and cards.count(c) <= 2 for c in cards)


def parse(cards, *, pure=False):
    """把空白分隔的手牌或字符串序列转成有序牌码，纯心模式仅由已确认的牌组开启。"""
    # 允许手写 10 或小写字母，不猜测相似的数字或花色。
    tokens = cards.split() if isinstance(cards, str) else cards
    result = []
    for token in tokens:
        if not isinstance(token, str):
            raise ValueError("红藤牌面需要点数和花色")
        card = token.strip().upper()
        if card.startswith("10"):
            card = "T" + card[2:]
        if card not in _VALID:
            raise ValueError("红藤牌面未知或重复")
        result.append(card)
    if not result:
        raise ValueError("至少需要一张牌")
    if not valid_copies(result,pure):
        raise ValueError("红藤手牌花色或重复张数与牌组不符")
    return result


def identify(cards, alliance=False, jump=False, short=False):
    """对一至五个已核实的牌码判型，可启用同盟和跳跃，返回牌型与原序计分牌元组。"""
    # 同点张数先判四家族和三二互证。其余重复点数先保留，待同族判定后再选。
    counts = {}
    for rank, _ in cards:
        counts[rank] = counts.get(rank, 0) + 1
    most = max(counts.values())
    if most == 4:
        return "四家族", tuple(c for c in cards if counts[c[0]] == 4)
    if most == 3 and len(cards) == 5 and len(counts) == 2:
        return "三二互证", cards

    # 普通五连要求五个不同的牌阶且首尾差四。花色与连续性同时成立时优先族中秘闻。
    # 宽容允许正好四张同族或连环。四张同时满足时先按同族估值，不虚算五张族中秘闻。
    if len(cards) == 5 or short and len(cards) == 4:
        if alliance:
            first = ALLIES[cards[0][1]]
            same = all(ALLIES[c[1]] == first for c in cards)
        else:
            same = all(c[1] == cards[0][1] for c in cards)
        if most == 1:
            order = sorted(ORDER[r] for r in counts)
            # 跳跃允许相邻两张隔开一个牌阶，仍须五个互不相同的点数。
            if order[-1] - order[0] == len(cards)-1 or (jump and all(
                    b - a <= 2 for a, b in zip(order, order[1:]))):
                if same and len(cards)==4:
                    return "同族", cards
                return ("族中秘闻" if same else "连环"), cards
        if same:
            return "同族", cards

    # 重复组以外的牌不计分，散证只计排序最大的牌。
    if most == 1:
        return "散证", (max(cards, key=lambda c: ORDER[c[0]]),)
    matched = tuple(c for c in cards if counts[c[0]] == most)
    if most == 3:
        return "三方", matched
    return ("双发" if len(matched) == 4 else "成对"), matched


def classify(cards, alliance=False, jump=False, radiate=False, short=False):
    """校验原始牌面，按同盟和跳跃判型，再按辐射确定计分牌，返回名称和牌码元组。"""
    chosen = tuple(parse(cards))
    if len(chosen) > 5:
        raise ValueError("每次最多出五张牌")
    family, matched = identify(chosen, alliance, jump, short)
    return family, chosen if radiate else matched
