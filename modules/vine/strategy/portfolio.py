"""普通局购物估值。线索只用于比较选择，绝不生成余额、确认成交或决定操作权限。"""
from dataclasses import dataclass

from . import bonus_rules, direction, gambit_roles, gambit_rules


FIRST_PRICE = 4
STEP = 5
MAX_INTEREST = 5
# 后期实测主路拉格 3 则参考增幅约 9%～13%。按六成左右折为每则 2%，留出找货和错过的余地。
UNIT = .02
LAGER_PRICE = 3
CROWN_PRICE = 5
CORE_PRICE = 8


def interest(wallet):
    """实测线索每满五则一档，最高五档。此处只给出普通利息规则。"""
    if type(wallet) is not int or not 0 <= wallet <= 999:
        raise ValueError("秘密线索余额异常")
    return min(MAX_INTEREST, wallet // STEP)


def yield_at(state, wallet):
    """逢源没有常规利息。未知角色只采用通用估值，不把利息计入可用余额。"""
    return 0 if state.get("chapter") == 4 else interest(wallet)


def rounds(state):
    """返回实际店序、总轮数。中途只见货架时不外推。"""
    turn = state.get("round", "")
    if isinstance(turn, str):
        parts = turn.split("/")
        if len(parts) == 2 and all(p.isdecimal() and len(p) <= 2 for p in parts):
            now, total = map(int, parts)
            if 0 < now < total:
                return now, total
    return None


def future(state):
    """本店之后还有几家店。零表示末店，未知不当作末店。"""
    pair = rounds(state)
    return pair[1] - pair[0] - 1 if pair else None


def finish_target(state):
    """按实读总轮数取常规局终点，不把目标表末尾的尽头分线当作末轮。"""
    pair = rounds(state)
    target = gambit_rules.next_target(state)
    if not pair or not target:
        return 0
    now, total = pair
    tier, current = state.get("tier"), state.get("target")
    return max((row[total-1] for i, (size, row) in enumerate(
        zip(gambit_rules.ROUNDS, gambit_rules.TARGETS), 1)
        if size == total and (not tier or i == tier) and (not current or row[now-1] == current)
        and row[now] == target), default=0)


@dataclass(frozen=True)
class LastPlayScores:
    """持有最后一战且能出多手时，同一批题按原顺序保留普通和末手两套分数。"""
    plays: int
    normal: list[int]
    last: list[int]

    def averages(self):
        """每轮只有一次末手。保留小数，避免微小提升在比较前被取整抹去。"""
        return [((self.plays - 1) * a + b) / self.plays for a, b in zip(self.normal, self.last)]


def projection(state, scores, basis, goal, added=None):
    """按角色分别取普通手和末手的保守分，定向题按近期命中折算。保留原 added 参数。"""
    if isinstance(scores, LastPlayScores):
        plays, normal, last = scores.plays, scores.normal, scores.last
    else:
        plays = state.get("plays_full") or gambit_rules.deck(state).plays
        normal = last = scores

    def total(indices):
        ordinary = gambit_roles.risk_score(state, sorted(normal[i] for i in indices))
        if normal is last:
            return ordinary * plays
        final = gambit_roles.risk_score(state, sorted(last[i] for i in indices))
        return ordinary * (plays - 1) + final

    projected = total(range(basis-3))
    recent = state.get("recent_hands", ())
    if goal and recent and len(normal) > basis:
        hits = sum(direction.fits(goal, hand) for hand in recent)
        # 四手先验避免一手定向就假定每手都能凑成。全中近六手也保留四成普通起手。
        focused = total(range(basis, len(normal)))
        projected += (focused - projected) * hits / (len(recent) + 4)
    return round(projected)


def pace(state):
    """从本店到末店每店平均还缺的相对提升。目标线不明时不凭角色猜分。"""
    projected, _ = state.get("outlook", (0, 0))
    final = finish_target(state)
    if not projected or final <= projected:
        return 0.
    return (final / projected) ** (1 / (future(state) + 1)) - 1


def reserve(state):
    """换货后希望保留的本金，可用于买强件。分差大时优先给实际得分留选择。"""
    pair = rounds(state)
    if not pair:
        return 0
    now, total = pair
    left = total - now
    principal = min(gambit_roles.reserve(state, left, now), STEP * (left - 1))
    # 每店还需一瓶主力拉格以上的成长时，释放一至两档本金用于找乘算。
    principal = max(0, principal - STEP * min(2, int(pace(state) / .10)))
    projected, target = state.get("outlook", (0, 0))
    if projected < target:
        # 下一轮需 5250、保守估值 3216，换后仍有 8 则能买强件，
        # 却为留两档利息错过找牌。缺分时优先留一件当场能买的皇冠至强件。
        principal = min(principal, max(CROWN_PRICE, round(CORE_PRICE * projected / target)))
    return principal


def income(state):
    """仅采用调用方传来的同轮实收，缺值时不倒推。"""
    value = state.get("round_income")
    return value if type(value) is int and value > 0 else None


def refresh_loss(state, wallet, price):
    """当前报价跨过的利息档位。末店没有下一份可购物收入。"""
    if wallet is None or not future(state):
        return 0
    return yield_at(state, wallet) - yield_at(state, max(0, wallet-price))


def refresh_balance(state, free, price, *, wallet=None):
    """换后要买得起目标档。后面还有自然新货时，比较本店加价与下店首价。"""
    remaining = future(state)
    projected, target = state.get("outlook", (0, 0))
    grows = any(k["name"] == bonus_rules.SHOP for k in state.get("knowers", ()))
    if remaining == 0:
        # 好事之徒每次换货直接成长，末店即使不够再买一瓶也有收益。
        return 0 if grows else LAGER_PRICE
    need = LAGER_PRICE if not free else CROWN_PRICE if projected < target else CORE_PRICE
    if remaining is None:
        return need
    actual = income(state)
    # 实收含利息。本次换货若降档，下店回补按少拿的部分保守折算，不重加利息。
    loss = refresh_loss(state, wallet, price)
    next_cash = 0
    if actual and projected >= target:
        next_cash = max(0, FIRST_PRICE + need - max(0, actual-loss))
    if not grows and free and target and projected >= target:
        # 过线余量越大、每空位还能等到的自然新排越多，越适合等下店。
        # 多出一手的平均分且每格还能等一店时，按一次首换计等待价值。
        plays = state.get("plays_full") or gambit_rules.deck(state).plays
        spare = min(1., (projected-target)*plays/target)
        need += round(FIRST_PRICE * spare * min(1., remaining/free))
    premium = 0 if grows else price - FIRST_PRICE
    return max(reserve(state), need, next_cash) + premium


def _room_after(item, free):
    """估算购买后的空位。狂热占一格再补一格，买前比较仍用原空位。"""
    return free - int(item.is_knower and not item.expands)


def displaces_refresh(state, item, wallet, free):
    """比较买前与买后能否承担一次换货。占满最后一格后，选货只需留一瓶拉格。"""
    price = state.get("refresh_price")
    if not price or wallet < price + refresh_balance(state, free, price, wallet=wallet):
        return False
    return _short_after(state, item, wallet, free, price)


def _short_after(state, item, wallet, free, price):
    """买前可换已核过一次。仅重算买后的钱包和空位。"""
    room = _room_after(item, free)
    after = wallet - item.price
    return after < price + refresh_balance(state, room, price, wallet=after)


def refresh_value(state, item, wallet, free):
    """用线索衡量本次购买挤掉的换货选择，包含买得起拉格却买不起皇冠的降档。"""
    price = state.get("refresh_price")
    if not price or wallet < price + refresh_balance(state, free, price, wallet=wallet):
        return 0
    if _short_after(state, item, wallet, free, price):
        value = LAGER_PRICE
    elif _room_after(item, free) > 0:
        # 以实际常见的 3 则升级、5 则皇冠和 8 则强件为标尺，价签仍由本店核实。
        def tier(amount):
            return max(level for level in (0, LAGER_PRICE, CROWN_PRICE, CORE_PRICE) if level <= amount)
        cash = wallet - price
        value = tier(cash) - tier(cash-item.price)
    else:
        return 0
    # 还有下店时，高于首价的部分和损失的利息会削弱找新货的优势。
    # 好事之徒换货本身会成长，仍由构筑侧用实际加成比较。
    if future(state) and not any(k["name"] == bonus_rules.SHOP for k in state["knowers"]):
        value -= price - FIRST_PRICE + refresh_loss(state, wallet, price)
    return max(0, value)


def cost(state, item, wallet, free, reliable=0., *, reinvest=0.):
    """以相对增幅表示本笔放弃的选项。返回总成本与少拿的下一次利息，均为估值。"""
    remaining = future(state)
    after = wallet - item.price
    # 末店不囤本金，但要比较本次买入是否会失去一次换货加选购的机会。
    if remaining is None:
        return 0., 0
    refresh = refresh_value(state, item, wallet, free)
    if remaining == 0:
        return UNIT * refresh, 0

    loss = yield_at(state, wallet) - yield_at(state, after)
    # 横幅实收已含上轮利息，不能再叠一遍。本轮实收只影响对下店购买力的预期。
    actual = income(state)
    gap = 0
    if actual:
        room = _room_after(item, free)
        need = FIRST_PRICE + (CORE_PRICE if room else LAGER_PRICE)
        gap = max(0, need - after - max(0, actual - loss)) - max(0, need - wallet - actual)
    # 越接近收尾，省下的钱越难再转成得分。失去同店换货与下店缺钱只计较大一项。
    # 当场可升级的主力牌已经证明能打出，按它对末轮缺口的帮助折减下家店的假设成本。
    # 仍完整保留同店实际能换货的选择价值，不能据此把所有拉格都视作必买。
    opportunity = max(gap * .5 * (1 - reinvest), refresh)
    price = item.price
    if not free and not item.is_knower:
        # 满槽时每个自然新店都按一瓶索价留钱。超出部分想再买一瓶通常还要换货，
        # 按换货加一瓶的实际购买力折算。不预支未来收入，仍计算这次跨档利息。
        spare = min(price, max(0, wallet - (remaining + 1) * LAGER_PRICE))
        fee = state.get("refresh_price") or FIRST_PRICE
        price -= spare * fee / (fee + LAGER_PRICE)
    penalty = UNIT * ((price + loss) * min(1., (remaining + 1) / 3) + opportunity)
    if item.is_knower and not item.expands:
        # 置换须另核可售和报价，此处不预支未来卖款。最后一格尤为稀缺。
        scarcity = min(1., remaining / (2 * free)) * 2 / (free + 1)
        # 普通和定向估值都兑现的提升可抵占位成本，避免最后一格反而排除稳定乘算。
        wanted = .12 + min(.30, pace(state) * .6)
        penalty += scarcity * max(0., wanted - .5 * reliable)
    return penalty, loss
