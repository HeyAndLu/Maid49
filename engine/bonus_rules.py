"""红藤局内成长与实际分差校正。只记录本局已生效的事件，不根据按键次数或估分推进。

卡面依据 https://silverpalace.life/zh-hans/database/scarlet-gambit/ 。双射和节律的
“自身获得”没有说明持续时点。本局只在可区分不同解释的实际手牌上缩小候选范围。
"""
from itertools import product

from . import growth
from .hand_rules import BASE, LAGER


# 触发条件与牌型包含关系一致。偏爱明确要求打出双发，不把三二互证算作一次双发。
PAIR, RUN, SHOP, FAVOR = "双射之冠", "节律之冠", "好事之徒", "偏爱之冠"
CROWNS = (PAIR, RUN)
EFFECTS = (*CROWNS, SHOP, FAVOR)
MATCH = {PAIR: frozenset(("成对", "三方", "双发", "三二互证", "四家族")),
         RUN: frozenset(("连环", "族中秘闻")), FAVOR: frozenset(("双发",))}
# 各位代表仅当手、当手并延续、下一手开始延续。未实测时先只计触发当手。
PULSE, NOW, LATER = 1, 2, 4
ALL = PULSE | NOW | LATER
LABEL = {PULSE: "仅当手", NOW: "从当手累计", LATER: "从下一手累计"}
# 同花色皇冠与加冕等依槽位生效，不能把整手结果乘一个统一的百分比。
PAIR_RED, RUN_BLUE = 8, 15
SHOP_BLUE, SHOP_TENTHS = 20, 1
FAVOR_INTERVAL = 4
# 续接记录只保留四项次数和两项可能的触发时点，不存截图、手牌或输入，也不跨局迁移。
EMPTY = (0, 0, 0, 0, ALL, ALL)


def snapshot(state):
    """把当前实际持有的信息转为固定六个整数，未持有的槽位保持默认。"""
    slots = {k["name"]: k for k in state.get("knowers", ())}
    return (tuple(slots.get(name, {}).get("earned", 0) for name in EFFECTS) +
            tuple(slots.get(name, {}).get("modes", ALL) for name in CROWNS))


def validate(values, names, fees):
    """验证旧进度与当前持有一致，换货只接受每次至少付了四条线索的成交次数。"""
    if (not isinstance(values, tuple) or len(values) != len(EMPTY)
            or any(type(x) is not int for x in values)
            or any(not 0 <= n <= growth.MAXIMUM or n and name not in names
                   for n, name in zip(values, EFFECTS))
            or any(not 1 <= mask <= ALL or mask != ALL and name not in names
                   for mask, name in zip(values[4:], CROWNS))
            or type(fees) is not int or values[2] * 4 > fees
            or values[0] + values[1] > growth.MAXIMUM):
        raise ValueError("成长与实际持有或换货费用不符")


def restore(state, values):
    """实际持有顺序重建后写回成长，叠加偏爱产生的等级。只能传尚未恢复过的独立构筑。"""
    for item in state["knowers"]:
        name = item["name"]
        if name not in EFFECTS:
            continue
        item["earned"] = values[EFFECTS.index(name)]
        if name in CROWNS:
            item["modes"] = values[4 + CROWNS.index(name)]
        if name == FAVOR:
            _level(state, item["earned"] // FAVOR_INTERVAL)


def _level(state, count):
    """按双料拉格的实际升级步长恢复偏爱等级，不登记任何购买或饮用。"""
    if count:
        kind, blue, red = LAGER["双料拉格"]
        old = state["levels"].get(kind, BASE[kind])
        state["levels"][kind] = (old[0] + count * blue, old[1] + count * red)


def increases(item, kind):
    """按当前槽位、已入账次数与手牌类型返回额外传闻、可信度及该槽的倍率。"""
    name = item["name"]
    earned = item.get("earned", 0)
    if name == SHOP:
        return SHOP_BLUE * earned, 0, (10 + SHOP_TENTHS * earned) / 10
    if name not in CROWNS:
        return 0, 0, 1
    # 还有几种可能时，优先不虚加历史；若已知可以延续而起算时点未知，只算此前次数。
    mask = item.get("modes", ALL)
    trigger = int(kind in MATCH[name])
    stacks = trigger if mask & PULSE else earned + (trigger if mask == NOW else 0)
    return (0, PAIR_RED * stacks, 1) if name == PAIR else (RUN_BLUE * stacks, 0, 1)


def triggered(state, kind):
    """列出本手若成功结算，会推进的所有计数。同一手可同时满足双射和偏爱。"""
    return tuple(k["name"] for k in state.get("knowers", ()) if kind in MATCH.get(k["name"], ()))


def advance(state, names):
    """推进实际确认事件或独立预测分支，返回刚升级的牌型名。实际任务只在结果变化后调用。"""
    leveled = ""
    for item in state.get("knowers", ()):
        if item["name"] in names:
            item["earned"] = item.get("earned", 0) + 1
            if item["name"] == FAVOR and item["earned"] % FAVOR_INTERVAL == 0:
                _level(state, 1)
                leveled = "双发"
    return leveled


def pending(state, hand):
    """在成功发出后暂存本手成长及不同解释下的得分。至多三乘三种，无新输入。"""
    # 延迟导入避免计分器在加载阶段反向依赖自身。只在实际持有这两种皇冠时才试算。
    from .hand_eval import Table
    state["pending_bonus"] = triggered(state, hand["牌型"])
    state.pop("bonus_forecast", None)
    names = {k["name"]: k for k in state["knowers"] if k["name"] in CROWNS}
    varying = [name for name, item in names.items() if item.get("modes", ALL) not in LABEL]
    if not varying or state.get("prior_slots"):
        return
    hypotheses = [[mode for mode in LABEL if names[name].get("modes", ALL) & mode] for name in varying]
    forecasts = {}
    for modes in product(*hypotheses):
        choices = dict(zip(varying, modes))
        slots = [dict(k, modes=choices[k["name"]]) if k["name"] in choices else k for k in state["knowers"]]
        points = Table(dict(state, knowers=slots)).points(tuple(hand["出牌"]))
        forecasts.setdefault(points, []).append(choices)
    if len(forecasts) > 1:
        state["bonus_forecast"] = forecasts


def commit(state, delta=None):
    """在牌桌已经推进后只结一次。仅有同轮实际分差时排除不符解释，返回可供日志展示的变化。"""
    forecasts = state.pop("bonus_forecast", {})
    pending_names = state.pop("pending_bonus", ())
    notes = []
    # 其他未建模的效果也会影响得分。没有候选命中时保留原判断，不用误差最小值反推。
    choices = forecasts.get(delta, ())
    if choices:
        for item in state["knowers"]:
            name = item["name"]
            if name not in choices[0]:
                continue
            mask = 0
            for option in choices:
                mask |= option[name]
            if mask != item.get("modes", ALL):
                item["modes"] = mask
                if mask in LABEL:
                    notes.append(f"{name}符合{LABEL[mask]}，本手实得 {delta}")
    if advance(state, pending_names):
        notes.append("偏爱之冠已满四次双发，下一手按升一级估算")
    return notes
