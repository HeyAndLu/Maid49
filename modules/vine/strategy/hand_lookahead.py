"""红藤出弃牌比较。只预测留牌与补牌的影响，不改变真实构筑、成长或动作记录。"""
from dataclasses import dataclass
from itertools import combinations
from math import comb, sqrt
from random import Random

from . import bonus_rules, gambit_roles, growth
from .hand_batch import Trials
from .hand_eval import Table, solve
from .hand_rules import ORDER


_LIMIT = 5


def fills(stock, count, budget):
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


def _sorted(cards):
    """只对未来手牌按牌阶降序排列，同点数保留先后。当前手始终按画面位置结算。"""
    return tuple(sorted(cards, key=lambda c: ORDER[c[0]], reverse=True))


def _first_plays(hands, state, batch=None):
    """弃牌后先按即时最高分出一手。只为入围的弃法取最优列，不逐样本完整展开 solve。"""
    disc = state.get("disc", 0)
    if batch is None:
        batch = Trials(Table(state, disc))
    table = batch.table
    picks = batch.best_positions(hands, state.get("check"))
    if picks is None:
        return [solve(hand, state, discards=disc)[0] for hand in hands]
    result = []
    for hand, chosen in zip(hands, picks):
        detail = table.detail(tuple(hand[i] for i in chosen))
        detail["位置"] = [i + 1 for i in chosen]
        result.append(detail)
    return result


def _loose(hand, detail):
    """按计分牌的实体位置保护组合。同分多带的闲牌仍能换，纯心同码不互相顶替。"""
    core = list(detail["计分牌"])
    scored = set()
    for pos in detail["位置"]:
        j = pos - 1
        if hand[j] in core:
            core.remove(hand[j])
            scored.add(j)
    return [j for j in range(len(hand)) if j not in scored]


@dataclass(frozen=True)
class Forecast:
    """各方案预看相同手数的样本统计。value 只给决策用，绝不写入牌面分数。"""
    value: float
    finish: float
    pace: float
    first: float
    wins: int
    count: int
    depth: int
    totals: tuple
    exact: bool

    def edge(self, other):
        """先扣除两种方案共同的胜场，再做除法，避免比例相减将恰好两条误当成超过两条。"""
        return (self.wins * other.count - other.wins * self.count) / (self.count * other.count)


@dataclass(frozen=True)
class DrawDecision:
    """保留被比较的弃法及原因，未采用时也能从同一条日志核对覆盖差异。"""
    dropped: tuple
    info: dict
    forecast: Forecast
    prefer: bool
    reason: str


def uncertain(state):
    """旧槽位未识别或只能按当前货架接手时，未记录的道具或等级可能使估分偏低。"""
    return bool(state.get("prior_slots") or state.get("live_shop"))


class Horizon:
    """同一次 plan 共用余牌与抽样。分开计算出牌、弃牌两条路径各自的弃数和成长。"""

    def __init__(self, state, stock, need, best):
        self.state = state
        self.stock = stock
        self.need = need
        self.best = best
        self.check = state.get("check")
        self.plays = state.get("plays", 1)
        self.disc = state.get("disc", 0)
        self.style = gambit_roles.style(state)
        self.unknown = uncertain(state)
        self.views = {}
        self.batches = {}
        self.deals = {}
        self.reviews = {}
        self.after_draw = {}
        self.middle = {}
        self.crown = any(k["name"] == "加冕" for k in state.get("knowers", ()))
        self.traitor = any(k["name"] == bonus_rules.TRAITOR for k in state.get("knowers", ()))
        # 弃法初筛按两手分摊目标。更早的手考虑末手真实加乘顺序，不把预测倍率重复计作得分。
        ratio = 1
        if self.plays > 2 and any(k["name"] == "最后一战" for k in state.get("knowers", ())):
            last = Table(dict(state, plays=1, last_play=True), self.disc)
            ratio = last.points(tuple(best["出牌"])) / max(1, best["分数"])
        self.target = min(need, 2 * need / (self.plays - 1 + ratio))

    def _orders(self, review):
        """同批所有出法共用整副发牌顺序。换一批时独立洗牌，重算同一手依然可复现。"""
        if review not in self.deals:
            size = len(self.stock)
            if not size:
                return ((),)
            # 同时随机排列实体牌与发牌次序。每满 size 条路径，每个抽取位置恰好见过每张实体牌一次。
            # 不同出牌张数读取同一行的不同长度前缀，不能为某种出法单独重抽有利的 K/Q。
            rng = Random(20261229 if review else 20261227)
            count = max(24, size)
            orders = []
            for start in range(0, count, size):
                if self.check:
                    self.check()
                deck = rng.sample(self.stock, size)
                offsets = rng.sample(range(size), size)
                for shift in range(min(size, count - start)):
                    orders.append(tuple(deck[(shift + i) % size] for i in offsets))
            self.deals[review] = tuple(orders)
        return self.deals[review]

    def _next(self, detail, disc, parent=None, *, faces=0):
        """按路径继承每手的实际成长。传入父计分器区分前一手已经获得的层数。"""
        state = self.state if parent is None else self.views[parent]
        stack = growth.effect(state, detail)
        extras = bonus_rules.triggered(state, detail["牌型"])
        # 孤行按本手未计分张数成长。同一牌型带出的闲牌数不同，不能共用下一手计分器。
        loose = (len(detail["出牌"])-len(detail["计分牌"])
                 if any(k["name"] == bonus_rules.LONE for k in state.get("knowers", ())) else 0)
        key = parent, disc, stack, extras, faces, loose
        if key not in self.batches:
            state = bonus_rules.with_discard(state, faces)
            left = state["plays"] - 1
            later = dict(state, plays=left, last_play=left == 1, disc=disc)
            if stack or extras or loose:
                later.update(knowers=[dict(k) for k in state.get("knowers", ())],
                             levels=dict(state.get("levels", {})))
                growth.advance(later, detail)
                bonus_rules.advance(later, extras)
                if loose:
                    for item in later["knowers"]:
                        if item["name"] == bonus_rules.LONE:
                            item["earned"] = item.get("earned", 0) + loose
            trial = Trials(Table(later, disc))
            self.batches[key] = trial
            self.views[trial] = later
        return self.batches[key]

    def _swapped_highs(self, state, disc, hands, counts, usual):
        """按各路径实际弃掉的人物张数分组，不把一条补牌路径的成长带到另一条。"""
        if not any(counts) or not any(k["name"] == bonus_rules.TRAITOR for k in state.get("knowers", ())):
            return usual.highs(hands, self.check)
        points = [0] * len(hands)
        for n in sorted(set(counts)):
            ids = [i for i, count in enumerate(counts) if count == n]
            trial = Trials(Table(bonus_rules.with_discard(state, n), disc)) if n else usual
            for i, value in zip(ids, trial.highs([hands[j] for j in ids], self.check)):
                points[i] = value
        return points

    def _try_last_draw(self, batch, entries, totals):
        """保留的最后一次弃牌只在末手还不够分时使用。先定换掉的牌，再看同路径的剩余发牌。"""
        # 最后一次出牌时才用，前面手数的节俭、穷途和已确认成长都由原计分器保留。
        state = self.views[batch]
        current = _first_plays([row[1] for row in entries], state, batch)
        indices, swapped, counts = [], [], []
        for (i, hand, pool), detail in zip(entries, current):
            points = detail["分数"]
            if not pool or totals[i] + points >= self.need:
                totals[i] += points
                continue
            loose = _loose(hand, detail)
            width = min(_LIMIT, len(pool), len(loose))
            if not width:
                totals[i] += points
                continue
            drop = loose[-width:]
            kept = [card for j, card in enumerate(hand) if j not in drop]
            indices.append(i)
            counts.append(bonus_rules.discarded_faces(state, (hand[j] for j in drop)))
            swapped.append(_sorted((*kept, *pool[:width])))
        if swapped:
            # 只在样本分支扣掉最后一次弃数，不能在看过补牌以后反选原牌。
            reduced = Trials(Table(state, 0))
            for i, points in zip(indices, self._swapped_highs(state, 0, swapped, counts, reduced)):
                totals[i] += points

    def _middle(self, batch, hands):
        """同一出法的第二手同时用于三手预测和留弃估价，只复用完全相同的样本序列。"""
        key = batch, tuple(hands)
        if key not in self.middle:
            self.middle[key] = _first_plays(hands, self.views[batch], batch)
        return self.middle[key]

    def _forecast(self, paths, disc, depth, *, spare=False, exact=False, faces=0):
        """最多看三手。只在能看到末手时给直接出牌路径使用一次留弃机会。"""
        totals = []
        groups = {}
        for detail, hand, pool in paths:
            i = len(totals)
            totals.append(detail["分数"])
            if totals[-1] < self.need and hand:
                batch = self._next(detail, disc, faces=faces)
                groups.setdefault((batch, len(hand)), []).append((i, hand, pool))
        first = sum(min(n, self.need) for n in totals) / len(totals)
        if depth == 3:
            # 第二手必须先按当时可见的牌选择，再补第三手。不能用牌堆后面的牌倒推本手选择。
            final = {}
            for (batch, _), entries in groups.items():
                hands = [row[1] for row in entries]
                rows = (self._middle(batch, hands) if disc == self.disc and self.disc and not spare
                        else _first_plays(hands, self.views[batch], batch))
                for (i, hand, pool), detail in zip(entries, rows):
                    totals[i] += detail["分数"]
                    if totals[i] >= self.need:
                        continue
                    chosen = detail["位置"]
                    kept = [c for pos, c in enumerate(hand, 1) if pos not in chosen]
                    cards = _sorted((*kept, *pool[:len(chosen)]))
                    if cards:
                        last = self._next(detail, disc, batch)
                        tail = pool[len(chosen):] if spare else ()
                        final.setdefault((last, len(cards)), []).append((i, cards, tail))
            groups = final
        for (batch, _), entries in groups.items():
            if spare:
                self._try_last_draw(batch, entries, totals)
                continue
            indices, hands, _ = zip(*entries)
            for i, points in zip(indices, batch.highs(hands, self.check)):
                totals[i] += points
        return self._summary(tuple(totals), first, depth, exact)

    def _summary(self, totals, first, depth, exact):
        """同口径汇总一批或两批路径，保留原次序以比较同一发牌下的胜负差异。"""
        size = len(totals)
        wins = sum(n >= self.need for n in totals)
        target = self.need if depth == self.plays else self.target * depth / 2
        pace = sum(n >= target for n in totals) / size
        # 走够分摊进度时，超出的部分只计四分之一，过关之外的高分不计。
        capped = sorted(min(n, target) + .25 * max(0, min(n, self.need) - target) for n in totals)
        # 以截断均值为主，四分之一看稳定分。阿芙沿用偏重低分起手的口径。
        stable = gambit_roles.risk_score(self.state, capped)
        value = .75 * sum(capped) / size + .25 * stable
        value += target * self.style.finish * wins / size / (self.plays - depth + 1)
        if self.plays > depth:
            value += target * .15 * self.style.pace * pace
        return Forecast(value, wins / size, pace, first, wins, size, depth, totals, exact)

    def play(self, hand, detail, *, review=False):
        """直接出牌。即使弃牌已用尽，仍比较剩余最多三手，包含最后一手倍率。"""
        depth = min(self.plays, 3)
        spare = self.disc == 1 and depth == self.plays
        chosen = detail["位置"]
        keep = tuple(c for i, c in enumerate(hand, 1) if i not in chosen)
        width = min(len(chosen), len(self.stock))
        # 只有此后不再补牌时，穷举第一组补牌才等于穷举整条路径。
        exact = not self.stock or (depth == 2 and not spare
                                   and comb(len(self.stock), width) <= max(24, len(self.stock)))
        if exact:
            paths = ((detail, _sorted(keep + fill), ()) for fill in combinations(self.stock, width))
        else:
            paths = ((detail, _sorted(keep + order[:width]), order[width:])
                     for order in self._orders(review))
        return self._forecast(paths, self.disc, depth, spare=spare, exact=exact)

    def discard(self, hand, dropped, depth, *, review=False):
        """先弃一次，每次补牌只取这条路径上尚未抽到的牌。"""
        keep = tuple(c for i, c in enumerate(hand) if i not in dropped)
        orders = self._orders(review)
        width = len(dropped)
        hands = [_sorted(keep + order[:width]) for order in orders]
        after = self.disc - 1
        faces = bonus_rules.discarded_faces(self.state, (hand[i] for i in dropped)) if self.traitor else 0
        trial = dict(bonus_rules.with_discard(self.state, faces), disc=after)
        if faces not in self.after_draw:
            self.after_draw[faces] = Trials(Table(trial, after))
        first = _first_plays(hands, trial, self.after_draw[faces])
        paths = []
        for order, cards, detail in zip(orders, hands, first):
            chosen = detail["位置"]
            kept = tuple(c for i, c in enumerate(cards, 1) if i not in chosen)
            end = width + len(chosen)
            paths.append((detail, _sorted(kept + order[width:end]), order[end:]))
        return self._forecast(paths, after, depth, faces=faces)

    def reserve(self, hand, play):
        """估算把这次弃牌留到弱手再用的收益。只在已见下一手低于分摊目标时换闲牌。"""
        # 留下当前最高出法，换其余低牌。按整组前后差计价，不能提前看补牌再逐样本择优。
        chosen = play["位置"]
        width = len(chosen)
        if len(self.stock) <= width:
            return 0
        keep = tuple(c for i, c in enumerate(hand, 1) if i not in chosen)
        orders = self._orders(False)
        hands = [_sorted(keep + order[:width]) for order in orders]
        after = self._next(play, self.disc - 1)
        later = self._next(play, self.disc)
        goal = min(self.need - play["分数"], max(self.target / 2, self.target - play["分数"]))
        before, swapped, counts = [], [], []
        predicted = self._middle(later, hands)
        for order, cards, row in zip(orders, hands, predicted):
            if row["分数"] >= goal:
                continue
            # 与末手同口径，仅锁定计分位。带闲牌的加成、弃数损失由换前换后整手重算。
            drop = _loose(cards, row)[-min(len(order) - width, _LIMIT):]
            if drop:
                before.append(row["分数"])
                counts.append(bonus_rules.discarded_faces(self.state, (cards[i] for i in drop)))
                base = tuple(c for i, c in enumerate(cards) if i not in drop)
                swapped.append(_sorted(base + order[width:width + len(drop)]))
        if not swapped:
            return 0
        gains = self._swapped_highs(self.views[after], self.disc - 1, swapped, counts, after)
        improved = sum(min(goal, n) for n in gains) - sum(before)
        # 只估一轮换闲牌的价值。弃牌多于后续手数时可替代，越接近用尽越有价值。
        return max(0, improved / len(orders)) * min(1, (self.plays - 1) / self.disc)

    def _noise(self, left, right):
        """估计一批牌序能分辨的覆盖差，只是取舍尺度。两边均穷举时按精确差值比较。"""
        if left.exact and right.exact:
            return 0
        if not left.exact and not right.exact and left.count == right.count:
            # 同一牌序上同胜同负不构成差异。只看胜负相反的路径，至少留两条样本的余量。
            changed = sum((a >= self.need) != (b >= self.need) for a, b in zip(left.totals, right.totals))
            return max(2, sqrt(changed)) / left.count
        # 一边是精确结果，另一边才有抽样波动，不能把不同分母的第 i 条强行配对。
        sample = right if left.exact else left
        return max(2, sqrt(sample.wins * (1 - sample.finish))) / sample.count

    def _pool(self, a, b):
        """合并两批实际分布后重新取中位数与低分位，避免直接平均两个分位数。"""
        first = (a.first * a.count + b.first * b.count) / (a.count + b.count)
        return self._summary(a.totals + b.totals, first, a.depth, False)

    def _review(self, hand, row, forecast):
        """同一手最多复核两种出法。比较弃牌时，已复核出法直接复用，不重复加样本。"""
        if forecast.exact:
            return forecast
        key = tuple(row["位置"])
        if key not in self.reviews:
            if self.check:
                self.check()
            self.reviews[key] = self._pool(forecast, self.play(hand, row, review=True))
        return self.reviews[key]

    def choose_play(self, hand, choices):
        """对照即时最高分里后手最好的一种。只有代价高且覆盖接近才对入围双方换批复核。"""
        top = self.best["分数"]
        ranked = []
        for row in choices:
            if self.check:
                self.check()
            outcome = self.play(hand, row)
            loss = top - row["分数"]
            ranked.append((self._play_key(outcome, loss), row, outcome))
        # 同分少带闲牌也可能有更好的后手。不能只和 solve 第一行比，让其他同分出法白白落选。
        _, immediate, base = max((item for item in ranked if item[1]["分数"] == top), key=lambda x: x[0])
        _, winner, forecast = max(ranked, key=lambda x: x[0])
        loss = top - winner["分数"]
        if not loss:
            return winner, forecast, ""

        # 加冕可能让 K/Q 产生大幅跳分。旧加成未知时也降低进入复核的让分门槛。
        terminal = self.plays == base.depth
        # 末两手仅 1 条与 2 条过线，差一条就让分很不稳定。两侧命中都少时也再验一批。
        rare = terminal and max(base.wins, forecast.wins) <= 2 and forecast.finish > base.finish
        risky = rare or loss >= top * (.10 if self.crown or self.unknown else .20)
        gap = forecast.edge(base)
        noise = self._noise(base, forecast)
        reference, alternative = base, forecast
        reviewed = risky and terminal and 0 < gap <= 2 * noise
        reversed_edge = False
        if reviewed:
            reference = self._review(hand, immediate, base)
            alternative = self._review(hand, winner, forecast)
            combined = alternative.edge(reference)
            # 非穷举一侧每批大小相同。合并差小于初差的一半，表示新一批反而支持即时高分。
            reversed_edge = combined < gap / 2
            gap = combined
            noise = self._noise(reference, alternative)
        label = "两批" if reviewed else "首批"
        note = (f"{label}最高即时 {top} 过关 {reference.wins}/{reference.count}，"
                f"留牌 {winner['分数']} 过关 {alternative.wins}/{alternative.count}")
        # 大幅让分须有稳定的净增覆盖。两边均穷举时任何真实的正差都有意义。
        if ((risky and terminal and (gap <= noise or reversed_edge))
                or (self.unknown and not terminal and loss > top / 3 and gap <= noise)):
            return immediate, base, note + "，让分依据不足"
        return winner, forecast, note

    def _play_key(self, outcome, loss):
        """能看到末手时优先过关覆盖，只有入围方案才会再和最高分比较让分代价。"""
        margin = (.25 if self.unknown else .10) * loss
        if loss:
            margin += outcome.value * .02
        return (outcome.finish if self.plays == outcome.depth else 0, outcome.value - margin, -loss)

    def choose_draw(self, hand, play, base, choices, rows):
        """先筛选两种弃法。只有高代价、覆盖接近的首选才和直接出牌一起换批复核。"""
        now = play["分数"]
        # 最后一次弃牌已在末手逐条比较时，不再把它的价值计第二次。
        reserve = 0 if self.disc == 1 and self.plays == base.depth else self.reserve(hand, play)
        # 预看范围内按各自剩余弃数实际计分。再往后的节俭、穷途损失按当手同一组合估算。
        batch = self.after_draw.get(0)
        reduced = batch.table if batch else Table(self.state, self.disc - 1)
        lost = max(0, now - reduced.points(tuple(play["出牌"])))
        lasting = lost * (self.plays - base.depth)
        unit = min(self.target / 2, self.best["分数"])
        margin = unit * (.04 + .05 / self.disc + .09 * self.unknown)
        # 跨过三次余弃时会失去下轮起的苦修成长。只按当前过关覆盖折算后续一手，末轮不计。
        turn = str(self.state.get("round", "")).split("/")
        # 逐关模式常规末轮直接结算，无下一店。逢源仍计真实出弃效果，不再为下一店留线索。
        final_round = len(turn) == 2 and turn[0].isdecimal() and turn[0] == turn[1]
        if self.disc == 3 and len(turn) == 2 and turn[0] != turn[1]:
            for item in self.state.get("knowers", ()):
                if item["name"] == bonus_rules.THRIFT:
                    margin += unit * base.finish * 3 / (10 + 3 * item.get("earned", 0))
                    break

        def assess(dropped, info, direct, result, reviewed=False):
            """剔除小样本覆盖的虚高部分。即使覆盖相同，稳定补强弱手仍可胜出。"""
            coverage = result.edge(direct)
            gain = result.first - self.best["分数"]
            noise = self._noise(direct, result)
            advantage = result.value - direct.value
            if direct.depth == self.plays:
                advantage -= self.need * self.style.finish * min(noise, max(0, coverage))
            prefer = False
            if self.plays == direct.depth and coverage < 0:
                reason = "换后过关样本占比更低"
            elif self.plays == 2 and (coverage - noise) * self.need > reserve:
                prefer, reason = True, "末两手过关机会提高"
            elif advantage <= reserve + lasting + margin:
                reason = "留弃牌补弱手" if reserve > margin else "换牌提升不足"
            elif not final_round and gambit_roles.preserve_discard(self.state, info, now, self.need, self.plays):
                reason = "逢源保留弃数换线索"
            elif gain <= margin + lasting and max(coverage, result.pace - direct.pace) < .10:
                reason = "首手与过关覆盖提升有限"
            else:
                prefer, reason = True, "换后收益高于留弃"
            if reviewed:
                reason = "出弃两批复核，" + reason
            return DrawDecision(dropped, info, result, prefer, reason)

        candidates = []
        for dropped, info in choices:
            if self.check:
                self.check()
            candidates.append(assess(dropped, info, base, self.discard(hand, dropped, base.depth)))
        chosen = max(candidates, key=lambda item: (
            item.prefer, item.forecast.finish if self.plays == base.depth else 0,
            item.forecast.value, item.forecast.first))
        result = chosen.forecast
        # 只复核可能改变决定的一对。高代价包括用尽弃牌、丢失剩余次数加成、丢加冕牌和拆计分组合。
        exposed = any(hand[i][0] in "KQ" for i in chosen.dropped) and self.crown
        kept = next((r["分数"] for r in rows if all(i - 1 not in chosen.dropped for i in r["位置"])), 0)
        costly = self.disc == 1 or lost > 0 or exposed or self.unknown or kept < .8 * self.best["分数"]
        close = abs(result.edge(base)) <= 2 * self._noise(base, result)
        if (costly and close and self.plays == base.depth and base.finish < 1 and
                (chosen.prefer or result.finish > base.finish or result.first > self.best["分数"] + margin)):
            if self.check:
                self.check()
            direct = self._review(hand, play, base)
            updated = self.discard(hand, chosen.dropped, base.depth, review=True)
            return direct, assess(chosen.dropped, chosen.info, direct, self._pool(result, updated), True)
        return base, chosen
