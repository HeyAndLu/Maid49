"""红藤普通牌局的独立决策。当前出法穷举，候选按可见余牌比较后手，不接触桌面和局内账本。"""

from collections import Counter
from functools import lru_cache
from itertools import combinations
from math import ceil

from . import bonus_rules, direction, gambit_roles, growth
from .hand_batch import Trials
from .hand_eval import Table, _solve_hand, solve  # 保留原 solve 入口
from .hand_lookahead import Horizon, fills as _fills, uncertain
from .hand_rules import ALLIES, DECK, ORDER, RANKS, parse


# 标准牌局每次至多选五张。基础牌堆每个方案估 128 组，
# 已构筑按一整副余牌轮转，牌少时至少估 24 组。剩余组合够少则改用全部真实组合。
_LIMIT = 5
_BASIC_TRIALS = 128
_BUILD_TRIALS = 24
# 仅限制向后展开的候选。当前牌面所有 1～5 张的出法仍由 solve 比较。
_MAX_DRAWS = 12
_MAX_PLAYS = 10


def _windows(width, step):
    """按真实牌阶从高到低生成连续窗口。宽容允许四张，跳跃允许相邻牌阶差二。"""
    return tuple(frozenset(RANKS[i] for i in indices)
                 for indices in combinations(reversed(range(len(RANKS))), width)
                 if all(a - b <= step for a, b in zip(indices, indices[1:])))


_RUNS, _JUMPS = _windows(_LIMIT, 1), _windows(_LIMIT, 2)
_SHORT_RUNS, _SHORT_JUMPS = _windows(4, 1), _windows(4, 2)


def _turn(cards, state):
    """核对当前手牌和可用次数，返回有序手牌、剩余出牌数与剩余弃牌数。"""
    hand = parse(cards, pure=state.get("pure",False))
    plays, disc = state.get("plays", 1), state.get("disc", 0)
    # 客户端识别到的最大手牌数为十二，单独调用补牌时也必须限制组合数量。
    if len(hand) > 12 or type(plays) is not int or plays < 1 or type(disc) is not int or disc < 0:
        raise ValueError("手牌数量或出弃牌次数异常")
    return hand, plays, disc


def _stock(cards, state):
    """从普通或无人物牌组排除当前牌和本回合已见牌，按固定顺序返回尚可抽取的牌。"""
    if state.get("pure"):
        # 纯心两色各 26 张，按每个点色两份近似估计余牌。已见记录按张数扣减，绝不把两张当一张。
        seen = Counter(state.get("seen", ()))
        seen.update(cards)
        return tuple(c for c in DECK if c[1] in "MF" for _ in range(2-seen[c]))
    excluded = set(state.get("seen", ())).union(cards)
    no_face = state.get("no_face", False)
    return tuple(c for c in DECK if c not in excluded and not (no_face and c[0] in "JQK"))


def _options(hand, state, stock, core=()):
    """按本手已核的牌序和余牌给出零基弃牌位，按从右往左点击排序。"""
    limit = min(_LIMIT, len(hand), len(stock))
    if limit < 1:
        return ()
    effects = {item["name"] for item in state.get("knowers", ())}
    windows = _JUMPS if "跳跃" in effects else _RUNS
    ranks, suits, remaining = {}, {}, {}
    for rank, suit in stock:
        group = ALLIES[suit] if "同盟" in effects else suit
        remaining.setdefault(group, set()).add(rank)
    for index, (rank, suit) in enumerate(hand):
        ranks.setdefault(rank, []).append(index)
        group = ALLIES[suit] if "同盟" in effects else suit
        suits.setdefault(group, []).append(index)

    # 无冕没有 J/Q/K，其他牌组也会耗尽某点数。不可补的窗口不占候选名额或三连路线票数。
    available = set(ranks).union(*remaining.values())
    windows = tuple(w for w in windows if w <= available)

    # 只在被保留的核心以外换低牌，去重后保持提出方案的顺序。
    cheapest = sorted(range(len(hand)), key=lambda i: (ORDER[hand[i][0]], -i))
    candidates, priority = {}, set()

    def protect(kept, *, priority_group=False):
        """输入要保护的牌位，记录其余牌中允许弃掉的最低几张，不修改原始牌。"""
        wanting = [i for i in cheapest if i not in kept][:limit]
        if wanting:
            drop = tuple(sorted(wanting, reverse=True))
            candidates[drop] = None
            if priority_group:
                priority.add(drop)

    # 已成型的最高分组合也可以只换闲牌。按牌位保护，纯心的两份同码牌互不替代。
    if core:
        protect({i - 1 for i in core})
    # 保留相同点数的整组及所有成对牌，必要时同时保护三方与共用一张的四张同族。
    pairs = [indices for indices in ranks.values() if len(indices) >= 2]
    if pairs:
        protect({i for group in pairs for i in group})
        for group in pairs:
            protect(group)
    for family, indices in suits.items():
        if len(indices) < 3:
            continue
        # 纯心两色、会饮配同盟都可能同时保留两条路，候选截断时不要漏掉其中一边。
        protect(indices, priority_group=len(suits) == 2 and (state.get("pure") or state.get("chapter") == 5))
        if len(indices) >= 4:
            for group in pairs:
                if set(group).intersection(indices):
                    protect(set(group).union(indices))

        # 同一张补牌可能组成多个族中秘闻，只保留其中最大的目标。
        # 不同补牌能接出不同五连时，保护两条路线的并集，避免只顾最高顺子。
        suited = {hand[i][0]: i for i in indices}
        needed = {}
        for window in windows:
            missing = window.difference(suited)
            if len(missing) == 1 and missing <= remaining.get(family, set()):
                wanted = next(iter(missing))
                needed.setdefault(wanted, {suited[r] for r in window if r in suited})
        if needed:
            protect(set().union(*needed.values()))

    # 同花目标缺少本花色的补牌时，仍能靠其他花色完成普通连环。四连与五连各自去重。
    routes = [windows]
    if "宽容" in effects:
        short = _SHORT_JUMPS if "跳跃" in effects else _SHORT_RUNS
        routes.append(tuple(w for w in short if w <= available))
    for route in routes:
        missing_ranks = set()
        for window in route:
            missing = window.difference(ranks)
            if len(missing) == 1 and missing.isdisjoint(missing_ranks):
                protect([ranks[r][0] for r in window if r in ranks])
                missing_ranks.update(missing)
    # 追连环时也留出低位三连。按可补路线数和点数挑最多三个额外方案，
    # 防止跳跃产生许多同义窗口拖慢十二张手牌的决策。
    if (direction.active(state) == "连环" or state.get("chapter")==3) and limit >= 2:
        triples = Counter()
        for window in windows:
            present = window.intersection(ranks)
            if len(present) == 3:
                triples[tuple(sorted(ranks[r][0] for r in present))] += 1
        for group, _ in triples.most_common(3):
            protect(group)
    # 允许保留跨点数的重触发核心。候选使用同一批剩余牌比较，避免为了三条扔掉高价值 K、Q。
    if "加冕" in effects:
        protect([i for i,card in enumerate(hand) if card[0] in "KQ"])
    if "群像" not in effects and effects.intersection(("首秀","上流阶层","安可")):
        protect([i for i,card in enumerate(hand) if card[0] in "JQK"])
    for repeat,bonus,faces in (("奇数至上","奇巧之冠","A3579"),("偶数至上","偶合之冠","2468T")):
        if repeat in effects and bonus in effects:
            protect([i for i,card in enumerate(hand) if card[0] in faces])
    # 会饮十张牌可同时留两条路。双发以外，再把最大的两对和至少三张同花牌一起保留。
    # 纯心四比四分别保留月牙和羽毛，并试算只换一张的低成本方案，不假定两张同码是同一张牌。
    if state.get("chapter")==5 and len(pairs)>=2:
        high = sorted(pairs, key=lambda ids: ORDER[hand[ids[0]][0]], reverse=True)[:2]
        twin = {i for group in high for i in group}
        for group in suits.values():
            if len(group)>=3:
                protect(twin.union(group), priority_group=True)
    if state.get("chapter")==6 and len(suits)==2:
        for group in suits.values():
            if len(group)>=4:
                for i in cheapest:
                    if i not in group:
                        candidates[(i,)] = None
                        priority.add((i,))
                        break
    # 没有明显组合时留高牌，只缺一张也要能换最低的散牌。
    protect(())
    protect(cheapest[1:])
    groups = tuple(candidates)
    if len(groups) <= _MAX_DRAWS:
        return groups
    # 保留已有组合和角色候选，再分散取剩余方案。按原顺序返回，不依赖集合的迭代次序。
    keep = set(groups[:4] + groups[-4:]) | priority
    middle = [g for g in groups if g not in keep]
    n = _MAX_DRAWS - len(keep)
    if n > 0:
        keep.update(middle[i * len(middle) // n] for i in range(n))
    return tuple(g for g in groups if g in keep)[:_MAX_DRAWS]


def ordinary_choices(hand):
    """输入按牌阶降序的普通手牌，逐个给出每类可能最优的计分牌元组，不适用任何构筑。"""
    # 位于字典前面的组牌阶更高。无构筑时，在同类等长候选中换入小牌不会提高分数。
    grouped, suited = {}, {}
    for card in hand:
        grouped.setdefault(card[0], []).append(card)
        suited.setdefault(card[1], {})[card[0]] = card
    yield (hand[0],)
    # 每个重复组只取满足牌型所需的张数；同点数不能同时用于三张和另外两张。
    pairs = [cards for cards in grouped.values() if len(cards) >= 2]
    if pairs:
        yield tuple(pairs[0][:2])
        if len(pairs) >= 2:
            yield tuple(pairs[0][:2] + pairs[1][:2])
        first_three = next((g for g in pairs if len(g) >= 3), None)
        if first_three:
            yield tuple(first_three[:3])
            if len(pairs) >= 2:
                side = pairs[1] if first_three is pairs[0] else pairs[0]
                yield tuple(first_three[:3] + side[:2])
        first_four = next((g for g in pairs if len(g) == 4), None)
        if first_four:
            yield tuple(first_four)
    # 连环和每种花色分别寻找最高的完整窗口。低牌五连可能强于同色五张高牌。
    if len(grouped) >= 5:
        for window in _RUNS:
            if window.issubset(grouped):
                yield tuple(group[0] for rank, group in grouped.items() if rank in window)
                break
        for suit in suited.values():
            if len(suit) >= 5:
                yield tuple(suit.values())[:5]
                for window in _RUNS:
                    if window.issubset(suit):
                        yield tuple(c for r, c in suit.items() if r in window)
                        break


def _draw_choices(hand, state, stock, groups, need, target, *, batches=None):
    """按补牌后的单手分布筛选弃法，沿用原明细格式。均值保留原分，排序对爆分截断。"""
    plays, disc = state.get("plays", 1), state.get("disc", 0)
    check = state.get("check")
    pace = target / 2 if plays > 1 else need
    ordinary = not (state.get("levels") or state.get("knowers") or state.get("pure"))
    budget = _BASIC_TRIALS if ordinary else max(len(stock), _BUILD_TRIALS)
    style = gambit_roles.style(state)
    # 普通牌只算计分子集。构筑初筛与多手比较在同一次 plan 内按弃人物数共用计分器。
    if ordinary:
        points = lru_cache(maxsize=32768)(Table(state, disc - 1).points)
    if batches is None:
        batches = {}
    traitor = any(k["name"] == bonus_rules.TRAITOR for k in state.get("knowers", ()))
    samples, previous = {}, {}

    def estimate(dropped, size):
        keep = [c for i, c in enumerate(hand) if i not in dropped]
        n = len(dropped)
        if (n, size) not in samples:
            samples[n, size] = _fills(stock, n, size)
        deals = samples[n, size]
        if check:
            check()
        if ordinary:
            # 扩样跨入穷举时牌序可能完全不同，只有前缀逐项相同才沿用初筛分数。
            prior = previous.get(dropped, ())
            gains = list(prior) if prior and deals[:len(prior)] == samples[n, budget] else []
            for i, fill in enumerate(deals[len(gains):]):
                if check and i % 16 == 0:
                    check()
                future = sorted((*keep, *fill), key=lambda c: ORDER[c[0]], reverse=True)
                gains.append(max(map(points, ordinary_choices(future))))
            if size == budget:
                previous[dropped] = gains
        else:
            faces = bonus_rules.discarded_faces(state, (hand[i] for i in dropped)) if traitor else 0
            if faces not in batches:
                batches[faces] = Trials(Table(bonus_rules.with_discard(state, faces), disc - 1))
            hands = [sorted((*keep, *fill), key=lambda c: ORDER[c[0]], reverse=True) for fill in deals]
            gains = batches[faces].highs(hands, check)
        count = len(gains)
        hits = sum(n >= target for n in gains)
        finishes = sum(n >= need for n in gains)
        mean = sum(gains) / count
        # 强手阶段不让一两次超高分带偏排序。末手优先能直接过关，零命中再看接近目标的上尾。
        limited = sorted(min(n, target) for n in gains)
        stable = gambit_roles.risk_score(state, limited)
        progress = .75 * sum(limited) / count + .25 * stable
        if plays == 1:
            tail = limited[-max(1, count // 5):]
            value = (finishes / count, progress + sum(tail) / len(tail), mean)
        else:
            ready = sum(n >= pace for n in gains)
            bonus = pace * (.25 * style.pace * ready + style.finish * finishes) / count
            value = (progress + bonus, hits / count, sum(limited) / count)
        return value, dropped, {"补牌目标": target, "补牌估分": round(mean),
                                "达标样本": (hits, count), "过关样本": finishes}

    ranking = sorted((estimate(group, budget) for group in groups), key=lambda row: row[0], reverse=True)
    # 普通牌组单次估算便宜，候选接近时只复核至多三种，不能漏掉后面的 F9 检查。
    if ordinary and plays > 1 and len(ranking) > 1 and ranking[1][0][0] >= .95 * ranking[0][0][0]:
        near = [row for row in ranking[:3] if row[0][0] >= .95 * ranking[0][0][0]]
        ranking = sorted((estimate(row[1], budget * 2) for row in near), key=lambda row: row[0], reverse=True)
    return [(dropped, info) for _, dropped, info in ranking[:2]]


def draw(cards, state, need, current, detail=False):
    """单独查询首选补牌，返回一基位置与均分或明细。实际是否值得消耗弃数由 plan 比较。"""
    hand, _, disc = _turn(cards, state)
    stock = _stock(hand, state) if disc else ()
    if not stock:
        return [], {} if detail else current
    rows = _solve_hand(hand, state, disc)
    _, _, choices, decision, _ = _compare(hand, rows, state, stock, need)
    if not choices:
        return [], {} if detail else current
    dropped, info = (decision.dropped, decision.info) if decision else choices[0]
    return [i + 1 for i in dropped], info if detail else info["补牌估分"]


def _play_choices(rows, groups, state):
    """从现有完整出法中选代表，覆盖多换闲牌、拆分两手、成长和保留近成牌的情况。"""
    by_pos = {tuple(row["位置"]): row for row in rows}
    candidates = {}

    def add(row):
        if row is not None:
            candidates[tuple(row["位置"])] = row

    best = rows[0]
    add(best)
    # 同分时比较少带闲牌；同时保留一手不动原计分组合的出法，供末手倍率与两组现成牌使用。
    short = min((r for r in rows if r["分数"] == best["分数"]), key=lambda r: len(r["位置"]))
    add(short)
    locked = set(short["位置"])
    add(next((r for r in rows if locked.isdisjoint(r["位置"])), None))
    effects = {k["name"] for k in state.get("knowers", ())}
    if "加冕" in effects:
        # 同时比较保留 K/Q 时仍能兑现多少分，不能只把最低几张闲牌全打掉。
        add(next((r for r in rows if all(card[0] not in "KQ" for card in r["出牌"])), None))
    if effects.intersection((growth.STABLE, growth.FULL, *bonus_rules.MATCH)):
        add(next((r for r in rows if growth.triggers(state, r)
                  or bonus_rules.triggered(state, r["牌型"])), None))
    # 每种留法最多五张闲牌，按现有出法查至多 31 个子集，同时比较全部打掉与只打其中最强组合。
    spare = []
    for group in groups:
        positions = tuple(sorted(i + 1 for i in group))
        full = by_pos[positions]
        spare.append(full)
        spare.append(max((by_pos[p] for n in range(len(group), 0, -1)
                          for p in combinations(positions, n)), key=lambda row: row["分数"]))
    for row in sorted(spare, key=lambda r: r["分数"], reverse=True)[:4]:
        add(row)
    for row in spare:
        if len(candidates) >= _MAX_PLAYS:
            break
        add(row)
    return tuple(candidates.values())[:_MAX_PLAYS]


def _compare(hand, rows, state, stock, need):
    """共用出弃候选。draw 单查仍可看到首选弃法，若 plan 决定弃牌则两者给出相同位置和明细。"""
    best = rows[0]
    horizon = Horizon(state, stock, need, best)
    groups = _options(hand, state, stock, best["位置"])
    draws = []
    if horizon.disc and groups:
        draws = _draw_choices(hand, state, stock, groups, need, ceil(horizon.target), batches=horizon.after_draw)
    if horizon.plays == 1 or best["分数"] >= need:
        return best, None, draws, None, ""
    choices = _play_choices(rows, groups, state)
    play, base, note = horizon.choose_play(hand, choices)
    decision = None
    if draws:
        base, decision = horizon.choose_draw(hand, play, base, draws, rows)
    else:
        base = horizon.reviews.get(tuple(play["位置"]), base)
    return play, base, draws, decision, note


def _finish(rows, state, need):
    """已能直接过线时不再试抽。非末轮在同等余量内优先已持有的永久成长。"""
    best = rows[0]
    reason = "当前得分足够过关"
    turn = str(state.get("round", "")).split("/")
    items = state.get("knowers", ())
    pair = any(k["name"] == bonus_rules.PAIR and k.get("modes", bonus_rules.ALL) & bonus_rules.NOW
               for k in items)
    growing = pair or any(k["name"] in (growth.STABLE, growth.FULL) for k in items)
    prefer_growth = growing and len(turn) == 2 and turn[0] != turn[1] and not state.get("resume_selection")
    if prefer_growth:
        floor = min(best["分数"], need + (need + 9) // 10)
        ranked = {growth.STABLE: growth.STEP, growth.FULL: growth.FULL_STEP, None: 0}
        # 同一手可同时触发稳定结构或饱和集与双射。这里只选择能直接过关的牌，实际成长仍等回读。
        def future(row):
            credit = ranked[growth.effect(state, row)]
            if pair and row["牌型"] in bonus_rules.MATCH[bonus_rules.PAIR]:
                credit += bonus_rules.PAIR_RED
            return credit, row["分数"]
        best = max((row for row in rows if row["分数"] >= floor), key=future)
    trigger = growth.effect(state, best)
    if prefer_growth:
        names = [trigger] if trigger else []
        if pair and best["牌型"] in bonus_rules.MATCH[bonus_rules.PAIR]:
            names.append(bonus_rules.PAIR)
        if names:
            reason = "本手过线，兼顾" + "、".join(names) + "成长"
    # 未完成的脚本选牌在切回时也按最初的完整手牌重算。不能用后来抬起的子集改变同分顺序。
    fewest = min((row for row in rows if row["分数"] == best["分数"] and row["牌型"] == best["牌型"]
                  and growth.effect(state, row) == trigger), key=lambda row: len(row["位置"]))
    fewest["理由"] = reason + ("，略去不影响结算的闲牌" if fewest is not best else "")
    return "play", fewest["位置"], fewest


def plan(cards, state, need, *, raised=()):
    """返回下一动作、一基位置和本手估分明细。只给出一个动作，后手必须重新读取真实牌桌。"""
    hand, plays, disc = _turn(cards, state)
    rows = _solve_hand(hand, state, disc)
    # 玩家预选只允许补足，不改作弃牌。切回时原选保存在 resume_kept，脚本新增的抬牌另由提交层核对。
    preserved = state.get("resume_kept") or (frozenset(raised) if state.get("resume_selection") else None)
    if preserved:
        fitting = [row for row in rows if preserved.issubset(row["位置"])]
        if not fitting:
            raise ValueError("当前牌面无法保留接手时的已选组合")
        best = max(fitting, key=lambda row: (row["分数"], -len(row["位置"])))
        best["理由"] = "保留接手时已选牌，优先补齐同组最高分牌型"
        return "play", best["位置"], best

    best = rows[0]
    if best["分数"] >= need:
        return _finish(rows, state, need)
    if plays == 1 and not disc:
        best["理由"] = "末手兑现现有最高分"
        return "play", best["位置"], best
    unknown = uncertain(state)
    play, base, draws, draw_choice, note = _compare(hand, rows, state, _stock(hand, state), need)
    if plays == 1:
        # 已知计分且最后一次出牌不过线时优先争取翻盘。接手缺加成时，零过关样本不支持为微利反复换牌。
        if draws:
            dropped, info = draws[0]
            if info["过关样本"] or not unknown or info["补牌估分"] > best["分数"] * 1.12:
                best.update(info)
                best["理由"] = f"末手争取过线，补牌后过关样本 {info['过关样本']}/{info['达标样本'][1]}"
                return "discard", [i + 1 for i in dropped], best
        best["理由"] = "旧加成不全，保留末手现有组合" if draws else "末手兑现现有最高分"
        return "play", best["位置"], best

    reason = "保留组合给下一手" if play is not best else "优先兑现本手"
    if play is not best and play["分数"] == best["分数"]:
        reason = "同分优先保留后手"
    spare = "（留一次给末手）" if disc == 1 and base.depth == plays and draws else ""
    coverage = f"直接出牌{spare} {base.depth} 手过关样本 {base.wins}/{base.count}"
    if note:
        comparison = "出弃对照 " if draw_choice else ""
        coverage = f"{note} · {comparison}{coverage}"
    if draw_choice:
        forecast = draw_choice.forecast
        coverage += f"，先弃一次 {forecast.wins}/{forecast.count}"
        if draw_choice.prefer:
            best.update(draw_choice.info)
            best["理由"] = f"{draw_choice.reason}，{coverage}"
            return "discard", [i + 1 for i in draw_choice.dropped], best
        reason += "，" + draw_choice.reason
    if unknown:
        reason += "，旧加成可能不全"
    play["理由"] = reason + "，" + coverage
    return "play", play["位置"], play
