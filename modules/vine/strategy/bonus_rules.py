"""红藤局内成长与实际分差校正。只记录本局已生效的事件，不根据按键次数或估分推进。

卡面依据 https://silverpalace.life/zh-hans/database/scarlet-gambit/ 。双射与节律优先按实得分差支持的
当手累计估算。双射与节律均只在可区分不同解释的实际手牌上缩小本局候选范围。
"""
from itertools import product

from . import growth
from .hand_rules import BASE, LAGER


# 触发条件与牌型包含关系一致。偏爱明确要求打出双发，不把三二互证算作一次双发。
PAIR, RUN, SHOP, FAVOR = "双射之冠", "节律之冠", "好事之徒", "偏爱之冠"
CROWNS = (PAIR, RUN)
# 背叛者按弃掉的人物张数计，苦修、两面派只在已过关后计入下一轮。
# 规则与本地 gambit_guide、图鉴相互核对，局内收支只信胜利横幅和当前店。
QUICK, THRIFT, TRAITOR = "两面派", "苦修", "背叛者"
AFTER = (QUICK, THRIFT, TRAITOR)
LONE = "孤行之冠"
EFFECTS = (*CROWNS, SHOP, FAVOR, *AFTER, LONE)
# 第 4、5 位仍为双射与节律的触发掩码，保留旧记录的六个字段顺序。
INDEX = dict(zip(EFFECTS, (0, 1, 2, 3, 6, 7, 8, 9)))
MATCH = {PAIR: frozenset(("成对", "三方", "双发", "三二互证", "四家族")),
         RUN: frozenset(("连环", "族中秘闻")), FAVOR: frozenset(("双发",))}
# 各位代表仅当手、当手并延续、下一手开始延续。估分偏好不改变存档里的候选集合。
PULSE, NOW, LATER = 1, 2, 4
ALL = PULSE | NOW | LATER
LABEL = {PULSE: "仅当手", NOW: "从当手累计", LATER: "从下一手累计"}
# 同花色皇冠与加冕等依槽位生效，不能把整手结果乘一个统一的百分比。
PAIR_RED, RUN_BLUE = 8, 15
SHOP_BLUE, SHOP_TENTHS = 20, 1
FAVOR_INTERVAL = 4
# 回合上限沿用成长记录的二十四轮。每轮至多七弃，每弃最多五张。
EMPTY = (0, 0, 0, 0, ALL, ALL, 0, 0, 0, 0)
MAX_EARNED = {QUICK: 24, THRIFT: 24, TRAITOR: growth.MAXIMUM * 5, LONE: growth.MAXIMUM * 4}


def snapshot(state):
    """只保存已核销的次数和触发时点，不带计划、未决动作或实际牌序。"""
    values = list(EMPTY)
    for k in state.get("knowers", ()):
        name = k["name"]
        if name in INDEX:
            values[INDEX[name]] = k.get("earned", 0)
        if name in CROWNS:
            values[4 + CROWNS.index(name)] = k.get("modes", ALL)
    return tuple(values)


def validate(values, names, fees):
    """验证旧进度与当前持有一致，换货只接受每次至少付了四条线索的成交次数。"""
    if (not isinstance(values, tuple) or len(values) != len(EMPTY)
            or any(type(x) is not int for x in values)
            or any(not 0 <= values[i] <= MAX_EARNED.get(name, growth.MAXIMUM)
                   or values[i] and name not in names for name, i in INDEX.items())
            or any(not 1 <= mask <= ALL or mask != ALL and name not in names
                   for mask, name in zip(values[4:6], CROWNS))
            or type(fees) is not int or values[2] * 4 > fees
            or values[0] + values[1] > growth.MAXIMUM):
        raise ValueError("成长与实际持有或换货费用不符")


def restore(state, values):
    """实际持有顺序重建后写回成长，叠加偏爱产生的等级。只能传尚未恢复过的独立构筑。"""
    for item in state["knowers"]:
        name = item["name"]
        if name not in EFFECTS:
            continue
        item["earned"] = values[INDEX[name]]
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
    if name == LONE:
        # 国服原货架均显示初始 +5。两手各有三张未计分，同一局
        # 详情为 +29。接手已经把面板值计入本槽时只累加新手，当前手另由 hand_eval 计算。
        base=0 if "panel_red" in item else 5
        return 0, base+4*earned, 1
    if name == TRAITOR:
        return 5 * earned, 0, 1
    if name == THRIFT:
        # 第 13 轮十次苦修，实得 21929。按每次结算顺次加 0.3 与实得一致，
        # 合并成 (10+3*n)/10 会在最后取整时多出一分。与实际触发同序，不统一减分。
        factor = 1.
        for _ in range(earned):
            factor += .3
        return 0, 0, factor
    if name == QUICK:
        return 0, 0, (10 + earned) / 10
    if name not in CROWNS:
        return 0, 0, 1
    mask = item.get("modes", ALL)
    trigger = int(kind in MATCH[name])
    # 双射第二、三次触发分别对应 +16、+24。节律在上轮一次连环后，
    # 本轮成对实得 (163+15)×56，再出连环实得 (248+30)×49。
    # 只累加已结算次数和本手触发；本局实际分差排除当手累计时沿用原候选。
    if mask & NOW:
        stacks = earned + trigger
    else:
        stacks = trigger if mask & PULSE else earned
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


def discarded_faces(state, cards):
    """只传入实际要弃掉的位置，群像使所有牌具有人物身份。普通出牌里的闲牌不算弃牌。"""
    group = any(item["name"] == "群像" for item in state.get("knowers", ()))
    return sum(1 for card in cards if group or card[0] in "JQK")


def with_discard(state, faces):
    """只返回试算分支。真实构筑必须等回合、剩余次数和新手牌确认后再结算。"""
    if not faces or not any(item["name"] == TRAITOR for item in state.get("knowers", ())):
        return state
    items = [dict(k) for k in state["knowers"]]
    for item in items:
        if item["name"] == TRAITOR:
            item["earned"] = item.get("earned", 0) + faces
    return dict(state, knowers=items)


def check_progress(values, completed, dealing=False):
    """首店才能购买。当前回合未结束时，只允许额外一轮已经实际发生的弃牌。"""
    return (max(values[6], values[7]) <= completed
            and values[8] <= (completed + int(dealing)) * 7 * 5)


def pending(state, hand, *, first=False):
    """在成功发出后暂存本手成长及不同解释下的得分。至多三乘三种，无新输入。"""
    # 延迟导入避免计分器在加载阶段反向依赖自身。只在实际持有这两种皇冠时才试算。
    from .hand_eval import Table
    state["pending_bonus"] = triggered(state, hand["牌型"])
    if any(k["name"] == LONE for k in state["knowers"]):
        state["pending_lone"] = len(hand["出牌"]) - len(hand["计分牌"])
    state["pending_round"] = (first, state.get("disc", 0) >= 3)
    # 这几张只在当前对局中给商店估值用。未结算的手牌不入样本，不写盘、不进日志或存档。
    state["pending_pattern"] = (tuple(hand["出牌"]), state.get("disc", 0), state.get("last_play", False))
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


def _settled(state, won):
    """消费一次待核标记。已确认弃牌和真正越过回合的胜手分别更新，重复帧不会增加次数。"""
    notes = []
    loose = state.pop("pending_lone", 0)
    if loose:
        for item in state["knowers"]:
            if item["name"] == LONE:
                item["earned"] = item.get("earned", 0) + loose
                notes.append(f"孤行之冠 · 本手未计分 {loose} 张，累计按 {item['earned']} 张估算")
    faces = state.pop("pending_faces", 0)
    if faces:
        state["round_faces"] = state.get("round_faces", 0) + faces
        for item in state["knowers"]:
            if item["name"] == TRAITOR:
                item["earned"] = item.get("earned", 0) + faces
                notes.append(f"背叛者 · 本次弃人物 {faces} 张，累计 {item['earned']} 张")
    if pattern := state.pop("pending_pattern", None):
        state["recent_patterns"] = (*state.get("recent_patterns", ()), pattern)[-6:]
    flag = state.pop("pending_round", None)
    if won and flag is not None:
        first, spared = flag
        history = (first, spared, state.pop("round_faces", 0))
        state["recent_rounds"] = (*state.get("recent_rounds", ()), history)[-6:]
        for item in state["knowers"]:
            name = item["name"]
            if name == QUICK and first or name == THRIFT and spared:
                item["earned"] = item.get("earned", 0) + 1
                notes.append(f"{name} · 轮末条件满足，累计 {item['earned']} 次")
    return notes


def commit(state, delta=None, *, won=False):
    """在牌桌已经推进后只结一次。仅有同轮实际分差时排除不符解释，返回可供日志展示的变化。"""
    forecasts = state.pop("bonus_forecast", {})
    pending_names = state.pop("pending_bonus", ())
    notes = _settled(state, won)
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
        count = next(k["earned"] for k in state["knowers"] if k["name"] == FAVOR)
        notes.append(f"偏爱之冠 · 本手是第 {count} 次双发，当手升级已记入后续等级")
    return notes
