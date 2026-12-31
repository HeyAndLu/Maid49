"""红藤普通局的构筑选择。只用已核验的持有、出的牌和等级，不写入存档。

公开规则与打法核对
https://silverpalace.life/zh-hans/database/scarlet-gambit/
https://silvernia.dev/en/guides/scarlet-gambit/
"""
from functools import lru_cache

from .hand_rules import LAGER, hand_level

# 主界面和命令行共享同一个封闭枚举。这里的方向仅影响比较，绝不代表获准购物。
AUTO = "自动择优"
FAMILIES = ("同族", "双发", "连环", "成对")
# 自动策略可走稳定结构的对子分支，手动选择也用同一枚举。
OPTIONS = (AUTO, *FAMILIES)

# 只计有明确卡面条件的协同。花色皇冠能触发单张牌，成对也能触发三方，均不足以锁定路线。
_KEY = {
    "成对": frozenset(("稳定结构", "二进之冠")),
    "同族": frozenset(("同盟", "同乐之冠", "血亲之冠", "亲与爱")),
    "双发": frozenset(("镜中之冠", "默契之冠", "偏爱之冠")),
    "连环": frozenset(("跳跃", "流淌之冠", "承继之冠", "顺与从", "节律之冠")),
}
_SHARED = {
    "成对": frozenset(("孪生之冠", "双子之冠", "双射之冠", "弃子之冠", "孤行之冠")),
    "同族": frozenset(("金月之冠", "血蔷之冠", "霜雪之冠", "长风之冠", "饱和集", "宽容")),
    "双发": frozenset(("孪生之冠", "双子之冠", "双射之冠")),
    "连环": frozenset(("互斥集", "饱和集", "宽容")),
}
# 只强化异路线的知情者需要和通用加成分开。含情绪的仍需按叠加后的分数重新比较。
_SPECIFIC = frozenset().union(*_KEY.values(), ("众者之冠", "三位之冠", "孪生之冠", "双子之冠",
                                              "二进之冠"))
_FITS = {"同族": ("同族", "族中秘闻"), "连环": ("连环", "族中秘闻"),
         "双发": ("双发", "三二互证", "四家族"), "成对": ("成对", "双发", "三方", "三二互证", "四家族")}


def fits(goal, kind):
    """按游戏的包含关系判断一手是否能触发指定方向的知情者。等级升级仍只对应本牌型。"""
    return kind in _FITS.get(goal, ())


def active(state):
    """返回当前追求的方向。自动模式下纯粹打过的牌型无法锁线，混合且投入接近时保持自由。"""
    manual = state.get("direction", AUTO)
    if manual not in OPTIONS:
        raise ValueError("红藤构筑方向只能选自动择优、同族、双发、连环或成对")
    if manual != AUTO:
        return manual
    names = {item["name"] for item in state.get("knowers", ())}
    levels = state.get("levels", {})
    played = state.get("played", {})
    votes = []
    for kind in FAMILIES:
        # 每个专属知情者计三点，一次升级计两点。通用牌最多助推一点。
        # 已经打出两手才算一次旁证，最多计两点，不能只凭早期的一副好牌定向。
        core = 3 * len(names & _KEY[kind]) + 2 * (hand_level(levels, kind) - 1)
        # 纯心的两色优势起手就生效，已有其他更强路线时仍可转向。辐射会使稳定结构失效。
        if kind == "同族" and state.get("pure"):
            core += 3
        if kind == "成对" and "稳定结构" in names and "辐射" in names:
            core -= 3
        # 已打过的牌只当近期旁证。十张配同盟后有五张同组，数字牌组有牌型核心时才给先验。
        recent = state.get("recent_hands", ())
        hits = recent.count(kind) if recent else played.get(kind, 0)
        support = int(bool(names & _SHARED[kind])) + min(2, hits // 2)
        if state.get("chapter") == 5 and kind == "同族" and "同盟" in names:
            support += 2
        if state.get("chapter") == 3 and kind in ("双发", "连环") and core:
            support += 1
        votes.append((core + support if core else 0, kind))
    top, second = sorted(votes, reverse=True)[:2]
    return top[1] if top[0] >= 3 and top[0] - second[0] >= 2 else None


def related(goal, name):
    """返回专属、通用或无关三档。双发路线可借成对皇冠，但不会把琥珀拉格当作双发升级。"""
    if name in LAGER:
        return 1 if LAGER[name][0] == goal else -1
    if name in _KEY[goal] or name in _SHARED[goal]:
        return 1
    return -1 if name in _SPECIFIC else 0


# 用人工设计的 8 张比较牌补足原基础样例。每条路线四手已成型、两手差一步，四种花色轮换。
# 近成型样例使同盟、跳跃等改变成牌条件的商品也能在购买前体现价值。
# 统一选用数字牌，适用于普通和无人物牌组。每行均为不同的合法牌，保留游戏发牌次序。
_PROBES = {
    # 对子路线包含四副可直接叠层的手牌与两副无重复点数的起手。
    "成对": (
        "AM AR 9S 8R 7M 6F 4S 2F", "TS TR 9M 8F 7S 6M 4R 2S",
        "AF 9M 9R 7F 6S 5S 4R 3S", "AR TF 8M 8S 6R 4F 3M 2S",
        "AM TS 9F 8M 7R 6S 4F 2R", "AF 9S 8R 7M 5R 4M 3S 2F",
    ),
    "同族": (
        "AM TM 8F 7M 6S 4M 3R 2M", "AR TR 9R 8S 6R 5F 4M 3R",
        "AS TS 9F 8S 6M 5S 3S 2R", "AF 9F 8M 7F 6R 5S 4F 2F",
        "AM 9R 8F 7M 6S 5R 4M 2F", "AF TS 9R 8F 7M 6M 5S 3F",
    ),
    "双发": (
        "AM AR 9S 8R 7M 6F 4S 4F", "TS TR 9M 8F 7S 7M 4R 2S",
        "AF 9M 9R 7F 6S 5S 5R 3S", "AR TF 8M 8S 6R 4F 2M 2S",
        "AM TS 9F 8M 8R 6S 4F 2R", "AF 9S 8R 7M 5R 3M 3S 2F",
    ),
    "连环": (
        "AM TF 9S 8R 7S 6M 4R 2M", "AR 9R 8M 7F 6R 5S 3F 2M",
        "AM TS 8F 7M 6S 5R 4M 2R", "AF 9S 8R 6M 5F 4S 3R 2M",
        "AR TM 9F 7M 6S 5F 3R 2F", "AS 9F 8R 6F 5S 3M 3R 2M",
    ),
}


# 双发定向题全是数字牌，低估了首秀配安可。普通牌组各换两份已成型和一份差一张的例子。
# 同时保留无人物的另一半样例，避免把加冕当作每手必有。劳伦继续使用原来的纯数字题。
_FACE_PROBES = {
    "成对": ("KM KR 9S 8R 7M 6F 4S 2F", "AS JS JF 9S 8M 4F 3M 2S", "AM QS JF 8M 7R 6S 4F 2R"),
    "双发": ("KM KR 9S 8R 7M 4F 4M 2S", "KS KR QF QM 8S 7M 6R 3S", "AM QS QF 9R 7S 6M 4R 2F"),
    "同族": ("KM QM TS 9M 7F 5M 3R 2M", "KR JR 9R 8S 6R 5F 4M 3R", "AM QM JF 9M 6S 5R 4M 2F"),
    "连环": ("AM KS QF JR TM 7S 4M 2R", "AR JF TM 9S 8R 7F 4M 2S", "AR KS QM TF 8S 5M 4S 2R"),
}


@lru_cache(maxsize=2*len(FAMILIES))
def comparisons(goal, no_face=True):
    """定向比较使用本牌组允许的牌阶。每条路线同样六手，买前买后共用同一组。"""
    rows = list(_PROBES[goal])
    if not no_face:
        rows[0], rows[1], rows[4] = _FACE_PROBES[goal]
    return tuple(tuple(row.split()) for row in rows)
