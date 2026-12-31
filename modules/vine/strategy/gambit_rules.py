"""红藤秘弈的牌组和关卡条件。只为当局做打牌与购物比较，不把估值写成游戏回执。

数值参照 https://silverpalace.life/zh-hans/database/scarlet-gambit/
并对照 https://tooltip.gg/silver-palace/guides/scarlet-gambit/ 的包厢表。
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Deck:
    """牌组名称及未受道具影响的出牌次数、起手张数与知情者容量，供进入牌局时初始化。"""
    role: str
    name: str
    plays: int
    hand: int
    slots: int


# 序号与大厅展开的大号数字一致。0 代表接手续局时角色未知，不能从当前商店猜一个角色。
DECKS = {
    1: Deck("红蔷薇", "孤棘", 4, 8, 5),
    2: Deck("阿芙", "求知", 3, 8, 6),
    3: Deck("劳伦", "无冕", 4, 8, 5),
    4: Deck("边沁", "逢源", 4, 8, 5),
    5: Deck("尔阁", "会饮", 4, 10, 4),
    6: Deck("库拉蒂", "纯心", 4, 8, 5),
}
NEUTRAL = Deck("未确认", "通用", 4, 8, 5)
CHAPTERS = ("当前角色", *(f"{i:02d} {deck.role}" for i, deck in DECKS.items()))

# 常规回合数与尽头分开。目标分按真实包厢顺序从 I 到 VIII，尽头不能混进常规局的购物预算。
ROUNDS = (6, 8, 10, 12, 12, 12, 14, 14)
TARGETS = (
    # 门外人大厅。
    (120, 225, 300, 1000, 1500, 2000),
    # 公共休息室。
    (150, 225, 300, 1000, 1500, 2000, 3000, 4500),
    # 静默走廊。
    (150, 225, 300, 1000, 1500, 2000, 3000, 4500, 6000, 7000),
    # 竞秘者沙龙。
    (150, 225, 300, 1000, 1500, 2000, 3000, 4500, 6000, 7000, 10500, 14000,
     16000, 24000, 32000, 35000, 52500, 70000, 75000, 112500),
    # 圆桌小厅。
    (150, 225, 300, 1100, 1650, 2200, 3500, 5250, 7000, 8000, 12000, 16000,
     20000, 30000, 40000, 43000, 64500, 86000, 95000, 142500),
    # 丝绒耳室。
    (150, 225, 300, 1100, 1650, 2200, 3500, 5250, 7000, 8000, 12000, 16000,
     20000, 30000, 40000, 43000, 64500, 86000, 95000, 142500, 190000, 210000),
    # 烛照之台。
    (150, 225, 300, 1100, 1650, 2200, 3500, 5250, 7000, 8000, 12000, 16000,
     20000, 30000, 40000, 43000, 64500, 86000, 95000, 142500, 190000, 210000, 315000, 420000),
    # 红藤深处。
    (150, 225, 300, 1500, 2250, 3000, 4000, 6000, 8000, 10000, 15000, 20000,
     25000, 37500, 50000, 60000, 90000, 120000, 110000, 165000, 220000, 230000, 345000, 460000),
)


def deck(state):
    """用本局已经读到的角色编号返回牌组。缺失时保留普通策略，不推断专属加成。"""
    return DECKS.get(state.get("chapter"), NEUTRAL)


def attach(state, chapter, selected=0, total=0):
    """按角色页编号及包厢高亮行初始化本局。三行列表映射最后三档，未知行不猜难度。"""
    chapter = chapter if type(chapter) is int and chapter in DECKS else 0
    state["chapter"] = chapter
    state["no_face"] = chapter == 3
    state["pure"] = chapter == 6
    state["tier"] = 0
    if total in (3, 8) and 1 <= selected <= total:
        state["tier"] = selected + 8 - total


def observe(state, turn, target, plays, disc, width):
    """记录同一局的真实资源和当前分线。下一店只用来估值，绝不替代当前画面的剩余差分。"""
    # 从第一手读数校正少一次出牌和少一次弃牌。续局可能从回合中段进入，故只信新回合的首手。
    if turn != state.get("round"):
        if state.get("round") or not state.get("resume_selection") and not state.get("from_lobby"):
            state["plays_full"] = plays
            state["disc_full"] = disc
        state["target"] = target
        state["hand_width"] = width
        # 新回合首次观察时，记住哪些扩容已经显示在界面上。之后同店的第二次购物不能算漏或重复。
        state["observed_bonuses"] = frozenset(
            k["name"] for k in state.get("knowers", ()) if k["name"] in ("特权", "挑剔"))


def next_target(state):
    """返回下一常规回合的参考分。无已确认角色时用同总轮数和当前门槛匹配，冲突则不外推。"""
    pieces = str(state.get("round", "")).split("/")
    if len(pieces) != 2 or any(not p.isdecimal() or len(p)>2 for p in pieces):
        return 0
    turn, total = map(int, pieces)
    if not 0 < turn < total:
        return 0
    tier, score = state.get("tier", 0), state.get("target", 0)
    if not tier and not score:
        return 0
    # 不确定 VII 还是 VIII 时按较高门槛作预算准备。真正出牌只看屏幕的本手差分。
    return max((row[turn] for idx, row in enumerate(TARGETS, 1)
                if (not tier or idx == tier) and ROUNDS[idx-1] == total and turn < len(row)
                and (not score or score == row[turn-1])), default=0)
