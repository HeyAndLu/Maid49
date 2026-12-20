"""红藤普通牌局的独立决策。当前出牌穷举，弃牌按可见牌堆试算，不接触桌面和局内账本。"""

from collections import Counter
from functools import lru_cache
from itertools import combinations
from math import comb
from random import Random

from . import bonus_rules, direction, gambit_roles, growth
from .hand_batch import Trials
from .hand_eval import Table, solve
from .hand_rules import ALLIES, DECK, ORDER, RANKS, parse


# 标准牌局每次至多选五张。基础牌堆每个方案估 128 组，
# 已构筑按一整副余牌轮转，牌少时至少估 24 组。剩余组合够少则改用全部真实组合。
_LIMIT = 5
_BASIC_TRIALS = 128
_BUILD_TRIALS = 24
_RUNS = tuple(frozenset(RANKS[i:i + 5]) for i in range(len(RANKS) - 5, -1, -1))
# 预先列出允许隔一个点数的合法窗口，从最高点数往下找，每种待补点数优先高牌。
_JUMPS = tuple(frozenset(RANKS[i] for i in indices)
               for indices in combinations(reversed(range(len(RANKS))), _LIMIT)
               if all(a - b <= 2 for a, b in zip(indices, indices[1:])))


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


def _options(cards, state, limit):
    """根据手牌、构筑与实际可补数量，给出候选弃牌的零基位置元组，按从右往左点击排序。"""
    hand = parse(cards, pure=state.get("pure",False))
    limit = min(_LIMIT, limit, len(hand))
    if limit < 1:
        return ()
    effects = {item["name"] for item in state.get("knowers", ())}
    windows = _JUMPS if "跳跃" in effects else _RUNS
    ranks, suits = {}, {}
    for index, (rank, suit) in enumerate(hand):
        ranks.setdefault(rank, []).append(index)
        group = ALLIES[suit] if "同盟" in effects else suit
        suits.setdefault(group, []).append(index)

    # 只在被保留的核心以外换低牌，去重后保持提出方案的顺序。
    cheapest = sorted(range(len(hand)), key=lambda i: (ORDER[hand[i][0]], -i))
    candidates = {}

    def protect(kept):
        """输入要保护的牌位，记录其余牌中允许弃掉的最低几张，不修改原始牌。"""
        wanting = [i for i in cheapest if i not in kept][:limit]
        if wanting:
            candidates[tuple(sorted(wanting, reverse=True))] = None

    # 保留相同点数的整组及所有成对牌，必要时同时保护三方与共用一张的四张同族。
    pairs = [indices for indices in ranks.values() if len(indices) >= 2]
    if pairs:
        protect({i for group in pairs for i in group})
        for group in pairs:
            protect(group)
    for indices in suits.values():
        if len(indices) < 3:
            continue
        protect(indices)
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
            if len(missing) == 1:
                wanted = next(iter(missing))
                needed.setdefault(wanted, {suited[r] for r in window if r in suited})
        if needed:
            protect(set().union(*needed.values()))

    # 混色连环只留相邻窗口内每个点数的一张。同花四连已经由上面按缺牌去重。
    missing_ranks = set()
    for window in windows:
        missing = window.difference(ranks)
        if len(missing) == 1 and missing.isdisjoint(missing_ranks):
            run = [ranks[r][0] for r in window if r in ranks]
            if len({hand[i][1] for i in run}) > 1:
                protect(run)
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
        twin={i for group in pairs[:2] for i in group}
        for group in suits.values():
            if len(group)>=3:
                protect(twin.union(group))
    if state.get("chapter")==6 and len(suits)==2:
        for group in suits.values():
            if len(group)>=4:
                for i in cheapest:
                    if i not in group:
                        candidates[(i,)]=None
                        break
    # 没有明显组合时留高牌，只缺一张也要能换最低的散牌。
    protect(())
    protect(cheapest[1:])
    return tuple(candidates)


def _fills(stock, count, budget):
    """输入剩余牌堆、补牌数和样本上限，返回不放回的候选补牌元组序列。"""
    if not 1 <= count <= min(len(stock), _LIMIT) or budget < 1:
        return ()
    if comb(len(stock), count) <= budget:
        return tuple(combinations(stock, count))
    # 每轮独立洗牌后分成互不重叠的小组，余数带到下一轮。抽满与牌堆等长的一批样本时，
    # 每张可抽牌恰好参与 count 次；同一副牌不再因为窗口重叠而反复抽到相邻的四张。
    rng = Random(20261219)
    # 按物理牌下标洗牌，跨批抽样也能区分同点同花的两张牌。
    pool = list(range(len(stock)))
    stream = []
    for _ in range((budget * count + len(pool) - 1) // len(pool)):
        rng.shuffle(pool)
        tail = len(stream) % count
        if tail:
            # 仅处理跨两次洗牌的一组，先放未在上轮末尾出现的牌，保持每组内不放回。
            previous = set(stream[-tail:])
            pool.sort(key=previous.__contains__)
        stream.extend(pool)
    return tuple(tuple(stock[n] for n in stream[i:i + count]) for i in range(0, budget * count, count))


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


def _close(hand, goal, effects):
    """从可见手牌判断是否只差一张即可凑到目标。仅做试算开关，不作实际得分依据。"""
    if goal == "同族":
        groups = Counter(ALLIES[c[1]] if "同盟" in effects else c[1] for c in hand)
        return max(groups.values()) == 4
    if goal == "成对":
        return len({c[0] for c in hand}) == len(hand)
    if goal == "双发":
        ranks = Counter(c[0] for c in hand)
        return sum(n >= 2 for n in ranks.values()) == 1 and len(ranks) >= 2
    if goal == "连环":
        ranks = {c[0] for c in hand}
        windows = _JUMPS if "跳跃" in effects else _RUNS
        return any(len(w.intersection(ranks)) == 4 for w in windows)
    return False


def draw(cards, state, need, current, detail=False):
    """按剩余目标及当前最高分比较弃法，返回一基位置与平均估分，detail 为真时改附估分明细。"""
    hand, plays, disc = _turn(cards, state)
    stock = _stock(hand, state)
    check = state.get("check")
    if not stock or disc < 1:
        return [], {} if detail else current
    # 最后一手必须够剩余分数。此前争取两倍平均进度，低分回合优先一手达到首轮的 150。
    pace = (need + plays - 1) // plays
    target = min(need, max(150, (2 * need + plays - 1) // plays))
    ordinary = not (state.get("levels") or state.get("knowers") or state.get("pure"))
    budget = _BASIC_TRIALS if ordinary else max(len(stock), _BUILD_TRIALS)
    table = Table(state, disc - 1)
    goal = direction.active(state)
    style = gambit_roles.style(state)
    # 多个方案会反复遇到相同有序子集，仅在本次决策内缓存，容量控制在约三万种组合。
    points = lru_cache(maxsize=32768)(table.points)
    packed = None if ordinary else Trials(table)
    samples = {}

    def estimate(dropped, size):
        """对一组待弃位置和有上限的试算数量返回排序值、位置、可显示的真实估分。"""
        keep = [c for i, c in enumerate(hand) if i not in dropped]
        n = len(dropped)
        if (n, size) not in samples:
            samples[n, size] = _fills(stock, n, size)
        # 同弃数的方案逐一使用同一批补牌，保证比较公平。按发牌后的点数顺序重排。
        trials = samples[n, size]
        total, hits, progress, finishes = 0, 0, 0, 0
        rows = []
        for fill in trials:
            if check:
                check()
            rows.append(sorted((*keep, *fill), key=lambda c: ORDER[c[0]], reverse=True))
        # 已构筑必须枚举所有出法。按手牌宽度计算矩阵，和单手逐组计分使用相同的效果快照。
        if ordinary:
            gains = (max(map(points, ordinary_choices(future))) for future in rows)
        else:
            gains = packed.highs(rows, check)
        for gain in gains:
            total += gain
            hits += gain >= target
            finishes += gain >= need
            # 中段优先增加稳定过线的机会。超过两手目标的罕见高分不再主导均值，
            # 达到本手平均进度则额外计一手的价值，兼顾多条可成牌路线。
            progress += min(gain, target) + (pace * style.pace if gain >= pace else 0)
        # 末手只看过关概率和均值。输出的均值始终用实际得分，不带策略权重。
        mean, chance = total / len(trials), hits / len(trials)
        # 只在有方向且仍有出牌次数时额外考虑直接收尾，胜出的样本最多多计半手进度。
        # 末手以过关机会为第一目标，不为凑指定牌型牺牲当前可赢的出法。
        bonus = finishes * pace * style.finish if goal or state.get("chapter") else 0
        value = (chance, mean) if plays == 1 else ((progress + bonus) / len(trials), chance, mean)
        return value, dropped, {"补牌目标": target, "补牌估分": round(mean), "达标样本": (hits, len(trials)),
                                "过关样本": finishes}

    ranking = sorted((estimate(group, budget) for group in _options(hand, state, len(stock))),
                     key=lambda row: row[0], reverse=True)
    if not ranking:
        return [], {} if detail else current
    # 普通牌组的估分成本低。进度差距不到首选的 5% 时，只对最接近的至多三种弃法
    # 复算四倍样本，减少少量三二互证高分样本造成的误判，不给每手常规决策加时。
    if ordinary and plays > 1 and len(ranking) > 1 and ranking[1][0][0] >= .95 * ranking[0][0][0]:
        near = [row for row in ranking[:3] if row[0][0] >= .95 * ranking[0][0][0]]
        ranking = [estimate(row[1], budget * 4) for row in near]
    _, dropped, info = max(ranking, key=lambda row: row[0])
    picks = [i + 1 for i in dropped]
    return picks, info if detail else info.get("补牌估分", current)


def _cycle(hand, state, need, best, goal):
    """没有弃牌且分数落后时，对照现在与下一手合计。只在改善明显时保留核心牌。"""
    stock = _stock(hand, state)
    # 剩余牌过少时，下一次真实发牌可能不足八张。不用等宽牌组推测，维持即时最高分。
    if len(stock) < _LIMIT:
        return best
    check = state.get("check")
    plays = state["plays"]
    current = Table(state, 0)
    later = dict(state, plays=plays-1, last_play=plays==2)
    following = Trials(Table(later, 0))
    boosted = {}
    # 第一项总是原最高分。再补入兼顾对子、三连、四张同花等换牌选项，保留原始出牌顺序。
    original = tuple(i-1 for i in best["位置"])
    proposals = dict.fromkeys([original, *(tuple(sorted(group)) for group in _options(hand,state,len(stock)))])
    samples, outcomes = {}, []
    for positions in proposals:
        if check:
            check()
        keep = tuple(c for i,c in enumerate(hand) if i not in positions)
        detail = current.detail(tuple(hand[i] for i in positions))
        width = len(positions)
        if width not in samples:
            samples[width] = _fills(stock, width, max(_BUILD_TRIALS, len(stock)))
        futures = [sorted((*keep,*fill), key=lambda c:ORDER[c[0]], reverse=True) for fill in samples[width]]
        # 叠层可以同时发生。同一次成对既可能叠稳定结构，也可能触发双射。
        # 后一手只在独立分支里获得本手成长，偏爱之冠升级也不能改掉原状态下的等级。
        trial = following
        stacked = growth.effect(state, detail)
        extras = bonus_rules.triggered(state, detail["牌型"])
        key = (stacked, extras)
        if stacked or extras:
            if key not in boosted:
                fork = dict(later, knowers=[dict(k) for k in later["knowers"]],
                            levels=dict(later.get("levels", {})))
                growth.advance(fork, detail)
                bonus_rules.advance(fork, extras)
                boosted[key] = Trials(Table(fork, 0))
            trial = boosted[key]
        sums = [detail["分数"] + points for points in trial.highs(futures,check)]
        chance = sum(p>=need for p in sums)/len(sums)
        # 不能靠一手极大爆分来掩盖其余达不到目标的样本，按本轮缺口截断。
        amount = sum(min(need,p) for p in sums)/len(sums)
        value = (chance,amount) if plays==2 else (amount,chance)
        detail["位置"] = [i+1 for i in positions]
        outcomes.append((value,detail,chance,amount))
    _,chosen,success,total = max(outcomes,key=lambda row:row[0])
    _,_,base,prior = outcomes[0]
    # 对照差在抽样误差附近时按原方案执行。末两手不以更大的均值换较低的达标率。
    if (success >= base + .06 or total >= prior*1.10 and success >= base):
        chosen["理由"] = f"{goal}路线，弃牌已用尽，保留组合争取下一手"
        return chosen
    return best


def plan(cards, state, need):
    """输入手牌、可见局内记录、剩余目标，返回动作、一基牌位与含理由的当前最高分详情。"""
    hand, plays, disc = _turn(cards, state)
    rows = solve(hand, state, discards=disc)
    best = rows[0]
    score = best["分数"]
    goal = direction.active(state)
    effects = {k["name"] for k in state.get("knowers", ())}
    # 达到平均进度后只在路线已近成、至少还能换两次、且不会失去次数奖励时再次比较。
    # 不改变牌力加成或实际分数，未买到的物品不计入试算。
    potential = score * plays
    if plays > 1 and "最后一战" in effects and score < need:
        # 只用已经持有的末手倍率估算进度；后排还有加算时，不能把整手一律乘三。
        last_table = Table(dict(state, last_play=True), disc)
        potential += last_table.points(tuple(best["出牌"])) - score
    on_pace = plays > 1 and score >= 110 and potential >= need
    # 阿芙少一次出牌。没有留弃数加成时，允许把最后一次弃牌也放入比较，仍需有直接胜出机会。
    reserve = 1 if state.get("chapter")==2 and "穷途之冠" not in effects else 2
    consider = (on_pace and goal and disc >= reserve and score < need and not direction.fits(goal, best["牌型"])
                and not (disc == 2 and "穷途之冠" in effects) and "节俭" not in effects
                and _close(hand, goal, effects))
    # 先兑现已能胜出的牌。中段达到平均进度可出，但避免为了普通成对浪费出牌机会。
    if score >= need:
        best["理由"] = "当前得分足够过关"
        # 只在同一手就能结束本轮的组合中比较永久成长。末轮直接兑现最高分，不拖延或多出牌。
        turn = str(state.get("round", "")).split("/")
        if (len(turn)==2 and turn[0]!=turn[1] and effects.intersection((growth.STABLE, growth.FULL))
                and not state.get("resume_selection")):
            # 先在有相同过线余量的出法中选累计值，保留至多一成余量应对估分偏差。
            floor = min(score, need + (need+9)//10)
            ranked = {growth.STABLE: growth.STEP, growth.FULL: growth.FULL_STEP, None: 0}
            winner = max((row for row in rows if row["分数"]>=floor),
                         key=lambda row: (ranked[growth.effect(state,row)], row["分数"]))
            if name := growth.effect(state,winner):
                best=winner
                best["理由"]=f"本手过线，同时叠加{name} +{ranked[name]} 可信度"
        # 过线时同分且同牌型的杂牌无需再点。切回原手仍按同样规则重算，避免错把部分抬牌当成新方案。
        if not state.get("resume_selection"):
            trigger = growth.effect(state,best)
            fewest = min((row for row in rows if row["分数"]==best["分数"]
                          and row["牌型"]==best["牌型"] and growth.effect(state,row)==trigger),
                         key=lambda row:len(row["位置"]))
            if fewest is not best:
                fewest["理由"]=best["理由"]+"，略去不影响结算的闲牌"
                best=fewest
    elif not disc:
        best["理由"] = "弃牌次数已用尽"
        if plays>1 and potential<need and (goal or effects or state.get("levels") or plays==2):
            best = _cycle(hand,state,need,best,goal or "保分")
    elif on_pace and (not consider or state.get("chapter")==4 or growth.triggers(state,best)):
        # 110 分略高于基础成对的最高 104 分，已强化的成对仍可直接兑现。
        best["理由"] = ("逢源牌组，已达进度，保留弃牌换线索" if state.get("chapter")==4
                      else "当前牌达到平均进度，保留弃牌次数")
    else:
        picks, estimate = draw(hand, state, need, score, detail=True)
        # 原本达标的手牌，需要至少四分之一补牌样本能直接结束本轮、均值也更高才值得换。
        # 未达进度的普通局保持翻盘机会。没有剩余牌时直接使用当前组合。
        supported = not consider or picks and estimate["过关样本"] * 4 >= estimate["达标样本"][1]
        # 落后不足四分之一手时，若换牌还不及当前可拿的分，就先兑现，把弃牌留给下一手。
        # 落后较多或已经是最后一次出牌时，仍要争取翻盘。
        behind = potential * 4 < need * 3
        if picks and gambit_roles.preserve_discard(state,estimate,score,need,plays):
            best["理由"]="逢源接近平均进度，换牌提升很小，留弃数换线索"
            return "play", best["位置"], best
        if picks and supported and (plays == 1 or behind or estimate["补牌估分"] > score):
            best.update(estimate)
            best["理由"] = (f"{goal}路线，" if goal else "") + "保留可成牌的组合，先补牌争取更高得分"
            return "discard", picks, best
        best["理由"] = "已无可补牌或补牌预计收益有限"
    return "play", best["位置"], best
