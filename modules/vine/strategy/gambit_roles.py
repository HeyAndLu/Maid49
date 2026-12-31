"""按红藤角色给购物、出牌和换牌提供选择偏好。只用于比较，不改变牌面、游戏分数或授权。

角色规则见 gambit_rules。下面的比例是助手的决策权重，用于相近方案之间取舍，
不表示游戏概率。手动定向优先，能直接过线的牌不经过风险比较。
"""
from dataclasses import dataclass

from . import gambit_rules


@dataclass(frozen=True)
class Style:
    """一名角色的策略说明、常用搭配、换牌追求提前结束的权重、稳住进度的权重。"""
    opening: str
    shop: str
    play: str
    turn: str
    finish: float
    pace: float


# 以拿到一手平均进度为一份价值。三次出牌比四次出牌更需要守住每手下限。
# 逢源保留弃数有直接回报，故主动换牌追求提前过关的权重更小。
COMMON = Style("按当前构筑择优", "先看实读可用槽位。", "手牌按实际计分比较。",
               "未确定角色时不使用专属加成。", .5, 1.)
STYLES = {
    1: Style("用起手资金建立稳定得分，再留利息",
             "优先稳定结构、饱和集或公信之冠。根据最先拿到的有效核心决定升哪瓶拉格。",
             "四次出牌有容错。能一次过线就收，分数有余量时选还能叠层的出法。",
             "未成型先留对子兼四连。已有稳定结构时用一对配两张不计分的闲牌，避开辐射。",
             .55, 1.),
    2: Style("三次出牌先保每手分数，六个槽位留给互补加成",
             "先拿能直接加分的皇冠，再接节俭、同谋、储君或同盟等能覆盖多种牌型的知情者。",
             "按剩余三次出牌摊分。先看最差的一批普通起手够不够，前期不要只买经济牌。",
             "手牌差一点才凑出主力时多比较一次。已有节俭或穷途时，把弃牌损失也算进去。",
             .65, 1.35),
    3: Style("数字牌优先保双发与能接两头的连环",
             "偏向双射、镜中、奇偶重触发和宽容。人物效果要有群像配合，群像不能造出 K 或 Q。",
             "同时比较两对、三二和数字连环。无冕从未出现的人物牌不进入补牌池。",
             "保留高对子，也尝试保留低位三连和两端可补的数字。花色散时不硬追同族。",
             .5, 1.1),
    4: Style("不囤利息，留下出牌和弃牌机会换线索",
             "优先节俭、穷途之冠、挑剔，搭配不用多次弃牌就能触发的加算。资金够就找主力。",
             "按平均进度出牌，少为小幅收益多弃一次。末手不过线时全力补牌，不为一条线索送掉整局。",
             "缺分时仍然比较换牌。早期留下能应付下一店的资金，不按 25 条利息门槛压住刷新。",
             .2, 1.15),
    5: Style("十张起手，四格只留能配合的核心",
             "同盟可以把有花色的十张分为两组，至少一组五张。优先同盟、饱和集和能直接翻倍的加成。",
             "用拉格代替弱占位，比较多套五张组合。留最后一格给核心配件，缺分时优先过关。",
             "先留两条能同时成牌的组合。比较同族、双发与连环，没必要为了单一路线拆掉已能赢的牌。",
             .65, 1.),
    6: Style("两色优先同族，按实际花色和重复牌计数",
             "优先同心拉格、亲与爱、同乐之冠、饱和集。宽容或特权能减少四比四时的弃牌。",
             "月牙和羽毛分属不同组，同盟无法合为一组。两份同点同花按不同位置计算。",
             "四比四时两边都算一次补牌价值。已成五张再考虑能否靠更高的同花连环过线。",
             .55, 1.2),
}


def style(state):
    """由确认过的角色编号返回对应策略，接手且身份未知时保留通用方式。"""
    return STYLES.get(state.get("chapter"), COMMON)


def describe(chapter):
    """按大厅编号返回用于日志或界面的一行角色提示，未确认时不声称已知角色。"""
    if chapter not in STYLES:
        return COMMON.opening
    deck = gambit_rules.DECKS[chapter]
    return f"{deck.role} · {deck.name} · {STYLES[chapter].opening}"


def purchase(state, item, coverage, gain, future, urgent, free):
    """返回单件的价值权重和说明。参数中的增益只来自同一批可行手牌的实际算分。"""
    chapter, name = state.get("chapter"), item.name
    if chapter not in STYLES:
        return 1., ""
    # 只对有直接收益的物品调权。无效物品仍需通过独立的同店配合或经济回本判断。
    if gain <= 0:
        return 1., ""
    held = {it["name"] for it in state.get("knowers", ())}
    if chapter == 1:
        if future and future >= 3 and name in ("公信之冠", "饱和集", "稳定结构", "高等教育"):
            return 1.14, "孤棘先拿成长核心"
        if not held and item.is_knower and coverage >= 8:
            return 1.12, "孤棘优先覆盖常见起手"
    elif chapter == 2:
        if name in ("同谋", "储君之冠", "公信之冠", "节俭", "穷途之冠"):
            return 1.18, "求知先补稳定得分"
        if coverage >= 9:
            return 1.12, "三次出牌重视覆盖率"
        if coverage <= 2 and future and len(held) < 2:
            return .68, "求知开局降低稀有大牌权重"
    elif chapter == 3:
        if name in ("奇数至上", "偶数至上", "双射之冠", "镜中之冠", "奇巧之冠", "偶合之冠",
                    "双料拉格", "烟熏拉格", "五月拉格", "宽容"):
            return 1.13, "无冕偏向数字组合"
    elif chapter == 4:
        if name in ("节俭", "穷途之冠", "挑剔"):
            return 1.2, "逢源保留弃数也能出分"
        if name in ("同盟", "宽容", "特权"):
            return 1.13, "逢源减少找牌开销"
    elif chapter == 5:
        if name in ("同盟", "饱和集", "亲与爱", "顺与从", "加冕") or item.trait == "愉悦":
            return 1.24, "会饮给关键组合留位"
        if not item.is_knower:
            return 1.14, "会饮升级不占位"
        if free <= 2 and future and future >= 2 and gain < .30 and not urgent:
            return .55, "会饮保留稀缺位置"
    elif chapter == 6:
        if name in ("同心拉格", "亲与爱", "同乐之冠", "血亲之冠", "饱和集", "金月之冠", "长风之冠"):
            return 1.18, "纯心优先两色同族"
        if name in ("特权", "宽容") and not held.intersection(("特权", "宽容")):
            return 1.22, "纯心减少四比四卡手"
    return 1., ""


def risk_score(state, ordered):
    """取普通起手分布的中位数。阿芙多参考较差的四分位，避免优秀起手掩盖三次出牌不足。"""
    middle = (ordered[(len(ordered)-1)//2] + ordered[len(ordered)//2]) // 2
    if state.get("chapter") == 2:
        lower = ordered[(len(ordered)-1)//4]
        return (middle + lower) // 2
    return middle


def reserve(state, left, now):
    """返回中前期的本金目标。仅决定何时换货，不是胜局收入，也不会替代价签和余额。"""
    if state.get("chapter") == 4:
        return 0
    if state.get("chapter") == 1 and 4 <= left <= 5:
        # 只用牌桌实读的剩余轮数。此店之后只剩 left-1 次普通进店机会，
        # 每次最多留一档利息（5 则），把余钱给能立即补强的候选。紧急补分及末三店由上层优先处理。
        return 5 * (left - 1)
    if state.get("chapter") == 2 and now <= 3:
        # 三出牌组首个跳分前最多只保留两档利息，给首个覆盖全局的核心留机会。
        return 10
    if state.get("chapter") == 5 and left <= 6:
        # 会饮的四格较早占满，中盘允许比普通牌组少保留一档本金找主力拉格。
        return 20
    return 25


def preserve_discard(state, estimate, score, need, plays):
    """逢源在接近平均进度且补牌难以直接收尾时，避免为小额均值提升损失一条线索。"""
    if state.get("chapter") != 4 or plays <= 1 or not estimate:
        return False
    trials = estimate["达标样本"][1]
    # 进度差距超过一成、至少四分之一能直接胜出，或均值提升超过一成时，照常换牌。
    return (score * plays * 10 >= need * 9 and estimate["过关样本"] * 4 < trials
            and estimate["补牌估分"] * 10 <= score * 11)
