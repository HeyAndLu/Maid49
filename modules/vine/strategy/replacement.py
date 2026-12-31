"""红藤商店的知情者替换估值。只读本局状态，返回一个待现场复核的候选。"""
from dataclasses import dataclass

from . import bonus_rules, build, direction, gambit_rules, growth, portfolio
from .hand_eval import Table


@dataclass(frozen=True)
class _Value:
    """同一方向的下一轮和末轮比较牌、保守整轮分及近期组合的实际槽序估分。"""
    now: list[int] | portfolio.LastPlayScores
    end: list[int] | portfolio.LastPlayScores
    near: int
    final: int
    recent: tuple
    income: float


def _check(state):
    if check := state.get("check"):
        check()


def _branch(state, remove, offer):
    """先卖后买。卖狂热先缩容量，不能先借新货的扩容。只扣回已经反映在首手上的加成。"""
    trial = build._trial(state, ())
    trial["capacity"] = build.capacity(state)
    if remove is not None:
        old = trial["knowers"].pop(remove)
        trial["capacity"] -= old.get("extra_slot", 0)
        observed = trial.get("observed_bonuses", ())
        name = old["name"]
        if name in observed:
            field = {"特权": "hand_width", "挑剔": "disc_full"}.get(name)
            if field and field in trial:
                trial[field] = max(1 if field == "hand_width" else 0, trial[field]-1)
            trial["observed_bonuses"] = frozenset(observed) - {name}
    if build.occupied(trial) >= trial["capacity"]:
        return None
    build.apply(trial, offer)
    trial["capacity"] += int(offer.expands)
    return trial


def _patterns(state):
    """按过去实际交出的组合看触发和分差。新旧两边分别重算，不把旧牌局的高分直接带入。"""
    names = build.order_names(state)
    bonus = int("挑剔" in names) - int(state["_observed_discard"])
    points, hits = [], {growth.STABLE: 0, growth.FULL: 0}
    tables = {}
    for cards, disc, last in state.get("recent_patterns", ())[-6:]:
        _check(state)
        key = last, max(0, disc+bonus)
        if key not in tables:
            tables[key] = Table(dict(state, last_play=last), key[1])
        detail = tables[key].detail(cards)
        points.append(detail["分数"])
        effect = growth.effect(state, detail)
        if effect:
            hits[effect] += 1
    return tuple(points), hits


def _later(state, future, hits, samples):
    """只在副本中估算到末轮前的新增层。每轮按一次机会，保留原槽的实有层数及触发时点。"""
    if not future:
        return state
    names = build.order_names(state)
    hands = state.get("recent_hands", ())
    rounds = state.get("recent_rounds", ())
    trial = build._trial(state, ())
    changed = False
    for k in trial["knowers"]:
        name = k["name"]
        if name in hits:
            if name == growth.STABLE and "辐射" in names:
                continue
            if samples:
                rate = hits[name] / samples
            else:
                kinds = ("成对", "三方", "散证") if name == growth.STABLE else ("同族", "连环", "三二互证", "族中秘闻")
                rate = (1+sum(h in kinds for h in hands))/(2+len(hands))
                if name == growth.FULL and "辐射" in names:
                    rate = 1.
            steps = min(growth.MAXIMUM-k.get("stacks", 0), round(future*rate))
            if steps:
                k["stacks"] = k.get("stacks", 0) + steps
                changed = True
            continue
        if name in bonus_rules.MATCH:
            rate = sum(h in bonus_rules.MATCH[name] for h in hands)/max(1, len(hands))
        elif name in bonus_rules.AFTER and rounds:
            disc = build.discard_total(state, names)
            if name == bonus_rules.THRIFT and disc < 3:
                continue
            if name == bonus_rules.TRAITOR and state.get("no_face") and "群像" not in names:
                continue
            column = bonus_rules.AFTER.index(name)
            rate = sum(row[column] for row in rounds)/len(rounds)
        else:
            continue
        steps = round(future*rate)
        if not steps:
            continue
        if name == bonus_rules.FAVOR:
            # 保留早已获得的牌型等级，只在原有进度跨过四次时再加新等级。
            for _ in range(steps):
                if bonus_rules.advance(trial, (name,)):
                    changed = True
            # 到第三次时尚未赠级，但下一手双发已会按新等级结算。
            changed |= (k["earned"]+1) % bonus_rules.FAVOR_INTERVAL == 0
        else:
            # 卡面可能只在当手加成。累计次数并不一定改变分值，没变化就复用当下结果。
            old = bonus_rules.increases(k, "散证")
            k["earned"] = k.get("earned", 0) + steps
            changed |= bonus_rules.increases(k, "散证") != old
    return trial if changed else state


def _value(state, goal, future, drinks, minimum=0):
    """估值只按当前槽序。经济收益计算到仍有商店的最后一轮，不计终局后收入。"""
    _check(state)
    scores = build._scores(state, state["knowers"], state["levels"], goal)
    near = portfolio.projection(state, scores, len(build.HANDS), goal)
    # 下轮由能过线变成不过线，或缺口反而扩大时，不再花时间计算远期分支。
    if near < minimum:
        return None
    recent, hits = _patterns(state)
    later = _later(state, future, hits, len(recent))
    end, final = scores, near
    if later is not state:
        _check(state)
        end = build._scores(later, later["knowers"], later["levels"], goal)
        final = portfolio.projection(later, end, len(build.HANDS), goal)
    names = build.order_names(state)
    per = 4*("白银生长" in names) + drinks*("职业酒客" in names)
    if state.get("chapter") == 4 and "挑剔" in names:
        per += .5
    if bonus_rules.QUICK in names and (rounds := state.get("recent_rounds")):
        per += 3*sum(not first for first, _, _ in rounds)/len(rounds)
    return _Value(scores, end, near, final, recent, per*(future if future is not None else 1))


def _net(before, after, goal, manual, target, finish, future, cost):
    """同方向、同一组比较牌。不能用假设的远期收入掩盖下轮和末轮的损失。"""
    if before.final >= finish > after.final and before.near >= target:
        return None
    gain, _, focused = build._gain(after.now, before.now, goal)
    late, late_focus = gain, focused
    if before.end is not before.now or after.end is not after.now:
        late, _, late_focus = build._gain(after.end, before.end, goal)
    if manual and focused < 0 and late_focus <= 0:
        return None
    # 普通分布与角色保守分各占一半。只靠一手稀有牌的极端倍率不能证明当前构筑需要出售。
    immediate = (gain + (after.near-before.near)/max(1, before.near))/2
    final = (late + (after.final-before.final)/max(1, before.final))/2
    recent = 0.
    if before.recent:
        recent = sum(min(1., (y-x)/max(1, x)) for x, y in zip(before.recent, after.recent))/len(before.recent)
        weight = len(before.recent)/(len(before.recent)+12)
        immediate += weight*(recent-immediate)
    if (after.near < before.near and after.final <= before.final
            or after.final < before.final and after.near <= before.near):
        return None
    if (after.near <= before.near and after.final <= before.final and recent <= 0
            and not (manual and focused > 0)):
        return None
    # 末轮预测仅影响后续局面。下轮已吃紧时，按能覆盖的比例再折减远期权重。
    weight = .5*future/(future+1) if future else 0.
    if target:
        weight *= min(1., before.near/target)
    # 收益只比较差额。沿用 build 的经济折价和权重上界，末店仍计已有情绪。
    income = (after.income-before.income)*portfolio.UNIT*.8
    if future is None:
        # 直接接手而轮次不清时不预支新收入，也不把现有经济牌当作已过期。
        income = min(0., income)
    return immediate + weight*(final-immediate) + max(-.45, min(.45, income)) - cost


def _cost(state, item, wallet, quote, future, lost_slot):
    """卖价只抵当次成本，不为套取差价主动卖牌。沿用商店每则线索的估值尺度。"""
    paid = max(0, item.price-(quote or 0))
    # 查看候选时不预支任何卖款，卖价未知只按最保守的剩余本金估利息。
    left = max(0, wallet-paid)
    if future == 0:
        # 末店没有利息，但仍有本排拉格或再换一次货的选择。
        fee = state.get("refresh_price") or portfolio.FIRST_PRICE
        reserve = fee + portfolio.LAGER_PRICE
        return portfolio.UNIT*(min(wallet, reserve)-min(left, reserve))
    loss = portfolio.yield_at(state, wallet)-portfolio.yield_at(state, left)
    factor = min(1., (future+1)/3) if future else 1.
    return portfolio.UNIT*((paid+loss)*factor + portfolio.CROWN_PRICE*lost_slot)


def _order_sensitive(cards):
    """有乘算或情绪倍率时，原位补入与其余顺移后末尾补入可能得分不同。"""
    multipliers = ("最后一战", "亲与爱", "顺与从", "加冕", bonus_rules.SHOP, bonus_rules.THRIFT, bonus_rules.QUICK)
    return len(cards)>1 and any(k["name"] in multipliers or k.get("joy", 1)>1 for k in cards)


def recommend(state, stock, wallet, *, locked=(), quotes=None, ceilings=None):
    """只给一笔估值建议，返回 (持有栏零基位置, 原货格 Offer, 净增幅, 依据) 或 None。

    locked 含所有已确认宿命或不可出售的位置。quotes 只接受本店实际报价。
    ceilings 只用于判断是否值得查看详情，不能用于实际出售、到账或购买。
    未识别旧槽按既有构筑的前缀计数，不估卖价，不为其推荐出售。实际位置须由调用方复核。
    """
    if type(wallet) is not int or not 0 <= wallet <= 999 or not stock or not state.get("knowers"):
        return None
    _check(state)
    held = build.order_names(state)
    count, limit = build.occupied(state), build.capacity(state)
    prior = state.get("prior_slots", 0)
    extra = sum(k.get("extra_slot", 0) for k in state["knowers"])
    if (len(set(held)) != len(held) or count > limit or state.get("capacity", limit) != limit
            or not build.capacity_matches(limit, state.get("chapter"), extra, prior)):
        return None
    blocked = set(locked)
    prices = {i: n for i, n in (quotes or {}).items() if type(i) is int and type(n) is int and 0 <= n <= 999}
    # 同效果只取更便宜的一格，保留原对象和真实格号。不把未知格、汽水、重复货位当作新卡。
    goods = {}
    for item in stock:
        if (not isinstance(item, build.Offer) or not item.is_knower
                or item.name in build.TRAIT_ONLY and not item.trait
                or sum(isinstance(o, build.Offer) and o.slot == item.slot for o in stock) != 1):
            continue
        key = item.name, item.trait
        if key not in goods or (item.price, item.slot) < (goods[key].price, goods[key].slot):
            goods[key] = item

    plans = []
    for i, old in enumerate(state["knowers"]):
        slot = prior+i
        if slot in blocked or old.get("locked") or old.get("宿命") or old.get("extra_slot"):
            continue
        quote = prices.get(slot)
        # 只差卖款时先允许查看。第二次比较只能使用本卡实价，缺价不能回退到上限。
        potential = (ceilings or {}).get(slot, 0) if quotes is None else (quote or 0)
        for item in goods.values():
            if wallet+potential < item.price or item.name in held and item.name != old["name"]:
                continue
            if count < limit and wallet >= item.price and item.name not in held:
                # 普通正向加成留着不影响直接买入。只有改判牌型或计分牌集合的旧件可能抵消新件。
                if old["name"] not in ("辐射", "同盟", "跳跃", "宽容"):
                    continue
            plans.append((i, slot, quote, item))
    if not plans:
        return None

    # 同排只算一次原构筑和每件可直接购买的方案，绝不跨货架缓存。方向固定为卖牌前的选择。
    base = build._trial(dict(state, levels=state.get("levels", {})), ())
    # 近期记录的弃数来自卖牌前的牌桌，只能随已生效的加成增减，不能在删槽后重新推断。
    base["_observed_discard"] = "挑剔" in base.get("observed_bonuses", ())
    goal = build._goal(base)
    manual = base.get("direction", direction.AUTO) != direction.AUTO
    target = gambit_rules.next_target(base) or base.get("outlook", (0, 0))[1]
    finish = portfolio.finish_target(base)
    future = portfolio.future(base)
    drinks = build.drinks(base)
    before = _value(base, goal, future, drinks)

    def compare(trial, cost):
        after = _value(trial, goal, future, drinks, min(before.near, target))
        if after is None:
            return None, None
        net = _net(before, after, goal, manual, target, finish, future, cost)
        return net, after

    direct = {}
    best = None
    for i, slot, quote, item in plans:
        _check(base)
        if item not in direct:
            direct[item] = 0.
            if count < limit and wallet >= item.price and item.name not in held:
                # 有钱直接加一件时，两种方案都先不计卖价。不能为了退回几则钱卖掉同样有效的旧卡。
                gain, _ = compare(_branch(base, None, item), 0.)
                direct[item] = max(0., gain or 0.)
        trial = _branch(base, i, item)
        if trial is None:
            continue
        cost = _cost(base, item, wallet, quote, future, trial["capacity"] < limit)
        score, after = compare(trial, cost)
        # 与原方案或直接购买只有浮点舍入差异时优先保留原卡。
        floor = max(direct[item]-cost, best[2] if best else 0.) + 1e-6
        if score is None or score <= floor:
            continue
        cards = trial["knowers"]
        sensitive = _order_sensitive(cards[i:])
        if sensitive:
            # 出售回读核实了剩余徽记压紧，换入后的落位另看两种顺序中较低的估值。
            cards.insert(i, cards.pop())
            other, alternative = compare(trial, cost)
            if other is None or other <= floor:
                continue
            if other < score:
                score, after = other, alternative
        price = f"实读售价 {quote}" if quote is not None else "未计卖价"
        if before.income != after.income and future:
            price += f" · 后续经济收益预计相差 {after.income-before.income:+.1f} 则"
        elif future == 0 and held[i] in ("白银生长", "职业酒客"):
            price += " · 末店已无后续收入"
        route = f"{goal}路线" if goal else "综合牌型"
        later = f"末轮估 {before.final}→{after.final}/{finish or '待核'}" if future is not None else "末轮未知"
        reason = (f"{route} · 第{slot+1}位{held[i]}换{item.trait}{item.name} · {price}，买价 {item.price}"
                  f" · 下轮估 {before.near}→{after.near}/{target or '待核'} · {later} · 净提升 {score:+.1%}")
        if sensitive:
            reason += " · 取原位与末位较低估值"
        if prior:
            reason += f" · 前 {prior} 格旧位待现场核序"
        best = slot, item, score, reason
    _check(base)
    return best
