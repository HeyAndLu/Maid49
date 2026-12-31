"""红藤秘弈普通局的构筑比较。这里只接收本局商品，不接触窗口、账号、精力或行程。"""
from dataclasses import dataclass
from functools import lru_cache
from itertools import combinations
from . import bonus_rules, direction, gambit_roles, gambit_rules, growth, hand_eval as advise, portfolio
from .hand_batch import Trials
from .hand_rules import BASE,LAGER,DECK,ORDER,hand_level


# 仅列入已有计分实现且不需要新交互的效果。稳定结构和饱和集按实测累积，其他成长不推测存量。
# 普通自动构筑不使用印章，不增删传闻。下列被动牌只计实读情绪和占位，未发生的印记、
# 新增和摧毁不参与计分；已有旧局也不猜历史触发次数。
TRAIT_ONLY=frozenset(("投机者","火漆收藏家","蛰伏者","全成就者","奸细","强盗","博爱","混沌之冠"))
KNOWERS=frozenset((*TRAIT_ONLY,"金月之冠","霜雪之冠","血蔷之冠","长风之冠","双子之冠","镜中之冠","孪生之冠",
                   "默契之冠","三位之冠","众者之冠","流淌之冠","承继之冠","同乐之冠","血亲之冠",
                   "辐射","上流阶层","首秀","奇巧之冠","偶合之冠","储君之冠","同谋","节俭","穷途之冠",
                   "同盟","奇数至上","偶数至上","跳跃","最后一战","亲与爱","顺与从","群像","安可","加冕",
                   "互斥集","饱和集","二进之冠","弃子之冠","稳定结构","孤行之冠","公信之冠","高等教育",
                   "宽容","特权","挑剔","白银生长","职业酒客",*bonus_rules.EFFECTS))
EXPAND="狂热"
TRAITS={"":{},"愉悦":{"joy":1.5},"狡猾":{"red":10},"恐惧":{"blue":50},EXPAND:{"extra_slot":1}}
# 图鉴最高基础价为 8，愉悦和狂热各额外 5。仍须核对名称、实际标价、词条和总额。
MAX_PRICE=13
SLOTS=5
# 仅用于校验角色的原始容量。已扩容的实际分母以牌桌或商店实读为准。
BASE_CAPACITIES=tuple(sorted({deck.slots for deck in gambit_rules.DECKS.values()}))


@dataclass(frozen=True)
class Offer:
    """已确认格位、名字、线索价及情绪效果的一件商品，槽号按先上后下、先左后右从零开始。"""
    slot:int
    name:str
    price:int
    trait:str=""

    def __post_init__(self):
        """拒绝未实现、未知情绪、位置或价格超出普通商品范围的输入。"""
        if (type(self.slot) is not int or not 0<=self.slot<4 or type(self.price) is not int
                or not 1<=self.price<=MAX_PRICE or type(self.name) is not str or type(self.trait) is not str
                or self.name not in KNOWERS and self.name not in LAGER or self.trait not in TRAITS
                or self.trait and self.name in LAGER):
            raise ValueError("不支持的红藤局内商品、价格、情绪或货架位置")

        if self.trait==EXPAND:
            from . import catalog
            entry=catalog.lookup(self.name)
            if not entry or entry.cost(EXPAND)!=self.price:
                raise ValueError("狂热知情者与本格价签不符")

    @property
    def expands(self):
        """这件知情者注明上限加一。实际容量只由新画面确认。"""
        return self.trait==EXPAND

    @property
    def is_knower(self):
        """知情者占用一格，拉格仅升级牌型。"""
        return self.name in KNOWERS


@dataclass(frozen=True)
class Choice:
    """用于说明选购理由。gain 是样例牌组的加权相对提升比例，不是实战胜率。"""
    offer:Offer
    gain:float
    # 仅供日志解释为何选择，不能作为已购买或支付成功的依据。
    reason:str=""


def capacity(state):
    """优先采用本局实测上限，首家店之前按已确认的角色回退。"""
    value=state.get("capacity")
    if type(value) is int and capacity_matches(value,0,0,unknown=occupied(state)):
        return value
    return gambit_rules.deck(state).slots


def capacity_matches(value,chapter,extra,unknown=0):
    """已知词条逐个对账。无档旧槽每个至多解释一格增量，不补出物品或推断角色。"""
    role=gambit_rules.DECKS.get(chapter)
    bases=(role.slots,) if role else BASE_CAPACITIES
    return any(base+extra<=value<=base+extra+unknown for base in bases)


def rebuild(items,chapter=0,*,observed=None):
    """仅用于已结清单。按原顺序先验空位再重建，恢复到活局还必须核对现场分母。"""
    role=gambit_rules.DECKS.get(chapter)
    base=role.slots if role else max(BASE_CAPACITIES)
    if observed is not None:
        extra=sum(o.expands for o in items)
        if not capacity_matches(observed,chapter,extra):
            raise ValueError("历史扩容与实读知情者分母不符")
        base=observed-extra
    model={"knowers":[],"levels":{},"capacity":base}
    for item in items:
        apply(model,item)
        if item.expands:
            model["capacity"]+=1
    if observed is not None:
        model["capacity"]=observed
    return model


def occupied(state):
    """返回可见的实占槽位。原局里未识别的知情者占格，不捏造名称或倍率。"""
    return len(state.get("knowers",()))+state.get("prior_slots",0)


def order_names(state):
    """按实机槽位顺序列出当前知情者，不按估算收益擅自调整位置。"""
    return tuple(k["name"] for k in state["knowers"])


def apply(state,offer):
    """在模拟分支或明确到账后应用单个商品。估算时必须传独立副本，重复知情者拒绝。"""
    if offer.is_knower:
        if offer.name in order_names(state) or occupied(state)>=capacity(state):
            raise ValueError("知情者已持有或槽位已满")
        # 两种改变计分牌集合的效果沿用算法中的标识，其余按名字和真实情绪参与结算。
        key={"同盟":"alliance","辐射":"radiate"}.get(offer.name,"named")
        state["knowers"].append({"id":key,"name":offer.name,**TRAITS[offer.trait]})
    else:
        hand,blue,red=LAGER[offer.name]
        old=state["levels"].get(hand,BASE[hand])
        state["levels"][hand]=(old[0]+blue,old[1]+red)


# 固定的八张牌面覆盖普通局常见的对子、双发、连环、同族、三方及混合高牌。
# 这些是用于比较同一批商品的合成局面，不拿游戏账号数据训练，也不把样例频率当真实概率。
HANDS=tuple(tuple(row.split()) for row in (
    "AM QR JF 9S 7F 5R 4M 2S","KM QF JS TR 8F 7M 5S 3R","AS KS QM TF 9S 7R 4S 2M",
    # 52 张无放回起手八张，约四分之一没有 K/Q。普通十二手保留三手无 K/Q，
    # 含对子与双发，不能让每次升级都按恰有加冕可乘的散证估价。
    "AR KS 9F 9M 7R 5S 4F 2S","AF QM QR JF TS 8R 6F 3S","JR TF 8S 7M 6F 4R 4M 2S",
    "AM AS TM TR 9R 8M 7R 2F","TF TS 9S 7M 6F 6R 4M 2S","KS JR 8F 7M 7R 7F 5R 2S",
    "AR QF TM 9S 8R 7F 6M 3M","AM QR JM 9M 8M 5S 4M 3F","AF KS QF TF 9S 8F 5M 2F",
    # 原十二手没有三二互证、四家族或族中秘闻的正样本，三种拉格在无构筑时会永远得零分。
    # 每种各放一手低权重样本，不含人物牌，让两类基础牌组都能实际评估对应商品。
    "AM AR AF 8S 8M 6R 4F 2R","9M 9R 9S 9F 7S 5F 3M 2S","AS 9M 8M 7M 6M 5M 4R 2F",
))


# 无人物牌组改用同样覆盖九种牌型的固定手牌。原先从 A 起依次补牌会制造大量四张 A，
# 导致所有样例都不再需要散证。这里保留高牌、对子、双发等的独立样例，不按点数顺序填充。
NUMBER_HANDS=tuple(tuple(row.split()) for row in (
    "AM TR 9F 8S 6F 4R 3M 2S","TF 9R 8S 7R 6F 5M 3S 2R","AS AR TM 9F 8S 6R 4S 2M",
    "AR TS 9F 9M 7R 5S 4F 2S","AF TM TR 9F 8S 7R 4M 2F","TR 9F 8R 7S 6F 4R 3F 2S",
    "AM AS TM TR 8R 7M 6R 2R","TF TS 9S 7M 6F 6R 4M 2S","AS TR 8F 7M 7R 7F 5R 2S",
    "AR TF 9M 8S 7R 6F 4M 3M","AM TR 9M 8M 7S 5M 3F 2M","AF TS 9F 8F 7S 6F 4M 2F",
))+HANDS[-3:]


@lru_cache(maxsize=2)
def _hands(no_face):
    """按角色是否含人物牌选用不同样例，保持八张不同的牌，两种基础牌组各缓存一份。"""
    groups=[]
    for cards in NUMBER_HANDS if no_face else HANDS:
        groups.append(tuple(combo for n in range(1,6) for combo in combinations(cards,n)))
    # 不可变缓存避免后续拼接路线样例时污染下一次购买和其他账号。
    return tuple(groups)


@lru_cache(maxsize=64)
def _sample_hands(no_face,pure,width,goal):
    """用同一组固定比较牌评估当前角色的所有候选。返回不可变的牌序，不混用实际手牌与商店。"""
    rows=NUMBER_HANDS if no_face else HANDS
    if goal:
        rows+=direction.comparisons(goal,no_face)
    if not pure and width==8:
        return rows
    result=[]
    # 会饮等扩容牌组使用分散的点数补足，避免总是用高点虚抬某种牌。点数不足的牌组跳过人物。
    pool=tuple(c for c in DECK if not (no_face and c[0] in "JQK"))
    for i,row in enumerate(rows):
        cards=list(row[:width])
        offset=i*7
        for j in range(len(pool)):
            if len(cards)>=width:
                break
            candidate=pool[(offset+11*j)%len(pool)]
            if candidate not in cards:
                cards.append(candidate)
        # 纯心只使用月牙和羽毛。四种原花色两两折叠，不会造出第三份同点同色的牌。
        if pure:
            cards=[rank+("M" if suit in "MR" else "F") for rank,suit in cards]
        result.append(tuple(sorted(cards,key=lambda c:ORDER[c[0]],reverse=True)))
    return tuple(result)


@lru_cache(maxsize=64)
def _expanded(no_face,pure,width,goal):
    """只变动特权多出的那张。按余牌点数分三段取代表，保留原牌组的同码份数。"""
    rows=_sample_hands(no_face,pure,width-1,goal)
    pool=[rank+("M" if suit in "MR" else "F") if pure else rank+suit
          for rank,suit in DECK if not (no_face and rank in "JQK")]
    groups=[]
    for i,row in enumerate(rows):
        rest=pool.copy()
        for card in row:
            rest.remove(card)
        options=[]
        for part in range(3):
            card=rest[(7*i+part*len(rest)//3)%len(rest)]
            options.append(tuple(sorted((*row,card),key=lambda c:ORDER[c[0]],reverse=True)))
        groups.append(tuple(options))
    return tuple(groups)


def drinks(state):
    """职业酒客仅估算可溯源的饮用次数，排除偏爱赠级和仅由接手面板得知的旧等级。"""
    gains=sum(hand_level(state["levels"],k)-1 for k in BASE)
    gifts=bonus_rules.snapshot(state)[3]//bonus_rules.FAVOR_INTERVAL+state.get("retired_gifts",0)
    return max(0,gains-gifts-state.get("panel_upgrades",0))


def discard_total(state,names):
    """首手实读已含当时的挑剔。新买的或只有基础弃数时，才额外计一次。"""
    base=state.get("disc_full",3 if state.get("tier",0)>=7 else 4)
    return base+int("挑剔" in names and ("disc_full" not in state or "挑剔" not in state.get("observed_bonuses",())))


def _scores(state,knowers,levels,goal=None):
    """返回各题最高分。最后一战且可出多手时，另保留同题的末手分布。"""
    check=state.get("check")
    names={item["name"] for item in knowers}
    deck=gambit_rules.deck(state)
    # 首手状态来源于屏幕。新增的特权、挑剔到下一回合才会反映在读数里，避免重复计算。
    observed=state.get("observed_bonuses",frozenset())
    width=state.get("hand_width",deck.hand)+int("特权" in names and "特权" not in observed)
    count=state.get("plays_full") or deck.plays
    discards=discard_total(state,names)
    # 为找牌留一次弃牌。持有节俭与穷途时按弃完后的值估价，不套用八张、三弃的固定局面。
    remaining=max(0,discards-1)
    pure=state.get("pure",False)
    no_face=bool(state.get("no_face"))
    # 本次选购、原卡查价前后及组合分支共享纯分数，不共享价格或交易证据。
    # 槽序、成长、面板补差、双发升级和各牌型等级都按值冻结，售换试算不能污染原构筑。
    cache=state.get("_score_cache")
    if cache is not None:
        key=(goal,no_face,pure,deck.hand,width,count,remaining,state.get("prior_slots",0),
             tuple(tuple(sorted(k.items())) for k in knowers),
             tuple(tuple(levels.get(name,BASE[name])) for name in BASE))
        if key in cache:
            if check:
                check()
            return cache[key]
    if "特权" in names and deck.hand<width<=12:
        samples=_expanded(no_face,pure,width,goal)
    else:
        samples=tuple((row,) for row in _sample_hands(no_face,pure,min(12,width),goal))
    # 先固定同一批牌，普通手和末手各自按槽序找最优出法。末手倍率后还可能有加数，
    # 不能把普通手的最高分整体乘三，也不能让题目序号决定哪副牌享受倍率。
    rows=[row for group in samples for row in group]

    def evaluate(last):
        if check:
            check()
        table=advise.Table({"knowers":knowers,"levels":levels,"last_play":last,"pure":pure,
                            "prior_slots":state.get("prior_slots",0),"batch_warning":state.get("batch_warning")},
                           discards=remaining)
        trials=Trials(table)
        batch=[]
        for start in range(0,len(rows),len(DECK)):
            if check:
                check()
            batch.extend(trials.highs(rows[start:start+len(DECK)],check))
        if len(batch)==len(samples):
            return batch
        # 特权每题三种补牌。分别在普通手、末手内合并，同一题始终只占一票。
        scores=[]
        for start in range(0,len(batch),3):
            low,mid,high=sorted(batch[start:start+3])
            scores.append((low+2*mid+min(high,2*mid))//4)
        return scores

    separate="最后一战" in names
    result=(evaluate(separate) if not separate or count==1
            else portfolio.LastPlayScores(count,evaluate(False),evaluate(True)))
    if cache is not None:
        cache[key]=result
    return result


def _goal(state):
    """自动开局先比较各路核心，手动方向和纯心仍按已知偏好。"""
    if (state.get("direction",direction.AUTO)==direction.AUTO and not state["knowers"]
            and not state.get("pure")):
        return None
    goal=direction.active(state)
    if goal:
        return goal
    # 仅给商店增加近期依据，不改手牌方向。共享皇冠能配合多条路线，
    # 须有至少一轮的实际出牌量、过半或恰半的同型和唯一领先者才加定向题。
    recent=state.get("recent_hands",())
    if len(recent)<(state.get("plays_full") or gambit_rules.deck(state).plays):
        return None
    top,second=sorted(((recent.count(k),k) for k in direction.FAMILIES),reverse=True)[:2]
    hits,kind=top
    if (hits>=2 and hits*2>=len(recent) and hits>second[0]
            and any(direction.related(kind,name)>0 for name in order_names(state))):
        return kind
    return None


def outlook(state):
    """下轮参考线与本局起手估值。未核实的门槛不用于预算，实际出牌仍看当前牌桌。"""
    target=gambit_rules.next_target(state)
    if not target:
        return 0,0
    goal=_goal(state)
    scores=_scores(state,state["knowers"],state["levels"],goal)
    return portfolio.projection(state,scores,len(HANDS),goal),target


def under_pressure(state):
    """下轮缺分时优先补分。压力本身不代表任一加成都有足够收益。"""
    projected,target=state.get("outlook",(0,0))
    return bool(target and projected<target)


def _future(state):
    """保留商店调用方使用的剩余店数接口。"""
    return portfolio.future(state)


def _gain(after,before,goal):
    """同牌面比较。弱散证的微小分数差不能仅凭很小的分母压过主路线。"""
    # 仅末手得益时，每题只贡献 1/出牌次数 的覆盖率，避免角色权重把它当成全程增益。
    paired=next((x for x in (after,before) if isinstance(x,portfolio.LastPlayScores)),None)
    if paired is not None:
        plays=paired.plays
        new=after if isinstance(after,portfolio.LastPlayScores) else portfolio.LastPlayScores(plays,after,after)
        old=before if isinstance(before,portfolio.LastPlayScores) else portfolio.LastPlayScores(plays,before,before)
        normal=sum(a>b for a,b in zip(new.normal,old.normal))
        last=sum(a>b for a,b in zip(new.last,old.last))
        coverage=((plays-1)*normal+last)/plays
        # 买入前后用相同手数折算，保留倍率之后加数的相对价值。
        after,before=new.averages(),old.averages()
    basis=len(HANDS)
    common=sorted(before[:basis-3])
    floor=max(1,common[len(common)//2]*.5)
    changes=[min(3.,(new-old)/max(old,floor)) for new,old in zip(after,before)]
    # 三种稀有大牌各占普通手的四分之一，定向题不能把普通起手完全挤掉。
    weights=(1.,)*(basis-3)+(.25,)*3
    general=sum(w*x for w,x in zip(weights,changes))/sum(weights)
    focused=changes[basis:] if goal else ()
    matched=sum(focused)/len(focused) if focused else 0.
    gain=(general+2*matched)/3 if focused else general
    if paired is None:
        coverage=sum(x>0 for x in changes)
    return gain,coverage,matched


def _trial(state,items):
    """按可能的到账顺序构造独立的知情者列表和牌型等级。既有槽位不排序，不触发换位。"""
    test=dict(state,knowers=[dict(k) for k in state["knowers"]],levels=dict(state["levels"]))
    for item in items:
        apply(test,item)
        # 只在独立估价分支按成交顺序补回一格。真实容量仍由商店回执更新。
        if item.expands:
            test["capacity"]=capacity(test)+1
    return test


def _order_matters(left,right):
    """只比较会影响结算顺序的两件知情者，拉格和无乘算的不同购买顺序不用重复模拟。"""
    return (left.is_knower and right.is_knower and left.name!=right.name and
            any(x.trait=="愉悦" or x.name in ("亲与爱","顺与从","加冕","最后一战") for x in (left,right)))


def _stack_value(state,name,rate,goal,scores):
    """按每轮一次触发机会估至后程中点。实有层数不变，复制槽位后只计新增部分。"""
    expected=rate*(_future(state) or 0)/2
    if not expected:
        return 0.
    held=growth.stacks(state,name)
    steps=min(growth.MAXIMUM-held,max(1,round(expected)))
    if not steps:
        return 0.
    trial=_trial(state,())
    growth.restore(trial,held+steps,name)
    later=_scores(trial,trial["knowers"],trial["levels"],goal)
    # 牌型不能完全证明参与张数。只取约三分之二估值，缺下轮分数时再减半。
    weight=.65*min(1.,expected/steps)*(.5 if under_pressure(state) else 1.)
    return max(0.,_gain(later,scores,goal)[0])*weight


def _growth_value(state,item,goal,before,after):
    """比较可叠层的路线。辐射使五张可全计分，也会丢掉稳定结构的后续触发。"""
    recent=state.get("recent_hands",())
    def rate(kinds):
        # 两手先验各取一次命中与未中，避免没有历史时一律视作不能触发。
        return (1+sum(k in kinds for k in recent))/(2+len(recent))
    full=rate(("同族","连环","三二互证","族中秘闻"))
    stable=rate(("散证","成对","三方"))
    trial=_trial(state,(item,))
    names=order_names(state)
    if item.name=="辐射":
        extra=0.
        if growth.FULL in names:
            extra+=_stack_value(trial,growth.FULL,1-full,goal,after)
        if growth.STABLE in names:
            extra-=_stack_value(state,growth.STABLE,stable,goal,before)
        return extra,f"叠层机会变化 {extra:+.1%}"
    if "辐射" in names:
        full,stable=1.,0.
    chance=full if item.name==growth.FULL else stable
    return _stack_value(trial,item.name,chance,goal,after),"按后续可叠层折价"


def _later_gain(state,item,goal,after,future):
    """用已完成的轮次和实际出牌估计成长，只在独立候选里加层。没有下轮商店时不预支轮末加成。"""
    if not future:
        return 0.,""
    name=item.name
    recent=state.get("recent_rounds",())
    n=len(recent)
    credit=0.
    if name==bonus_rules.PAIR:
        hands=state.get("recent_hands",())
        hits=sum(k in bonus_rules.MATCH[name] for k in hands)
        # 每轮只按一次机会估至剩余店数中点，不把同轮所有出牌都当作对子。
        rate=(1+hits)/(2+len(hands))
    elif name==bonus_rules.QUICK:
        rate=(1+sum(first for first,_,_ in recent))/(2+n)
        # 多手取胜的额外收入只用于比较。实际余额一律来自当局已读实收与成交。
        credit=portfolio.UNIT*3*future*(1-rate)*.8
    elif name==bonus_rules.THRIFT:
        if discard_total(state,order_names(state))<3:
            return 0.,""
        rate=(1+sum(spared for _,spared,_ in recent))/(2+n)
    else:
        if state.get("no_face") and "群像" not in order_names(state):
            return 0.,""
        rate=(1+sum(faces for _,_,faces in recent))/(2+n)
    expected=rate*(future+1)/2
    count=max(1,round(expected))
    trial=_trial(state,(item,))
    trial["knowers"][-1]["earned"]=count
    later=_scores(trial,trial["knowers"],trial["levels"],goal)
    # 取实际槽位下的增幅。未确定的远期收益折价，有眼前缺口时折价更多。
    value=max(0.,_gain(later,after,goal)[0])*min(1.,expected/count)
    # 第六店连续六轮满足余弃条件，却因下轮参考分不足而把整个后程价值减半。
    # 以已覆盖的下轮目标比例连续折价，不让两侧估值在门槛处跳变。
    projected,target=state.get("outlook",(0,0))
    discount=.35*(1+min(1.,projected/target)) if target else .7
    return (value+credit)*discount,f"按近 {n} 轮估后程增长 {expected:.1f} 次"


def _investment(state,item,wallet,goal,before,after):
    """只折算额外的远期收益，不把预测层数、赠送等级或收入写回本局。"""
    future=_future(state)
    name=item.name
    if name in ("白银生长","职业酒客") or name=="挑剔" and state.get("chapter")==4:
        if not future:
            return 0.,""
        if name=="职业酒客":
            amount=drinks(state)
        else:
            amount=4 if name=="白银生长" else 1
        # 只计仍能拿去买东西的轮次。挑剔须真的省下弃牌才有额外线索。
        credit=portfolio.UNIT*amount*future*(.5 if name=="挑剔" else .8)
        if under_pressure(state):
            # 首次见白银生长时下轮估值已覆盖八成。按缺口折扣，
            # 仍需留出实际能补强的一件购买力，避免一缺分便砍掉四分之三长期收益。
            projected,target=state["outlook"]
            spare=max(0.,min(1.,(wallet-item.price)/portfolio.CORE_PRICE))
            credit*=.25+.75*(projected/target)*spare
        return min(.45,credit),f"后续 {future} 店按每轮 {amount} 则折价"
    if name in (growth.STABLE,growth.FULL,"辐射"):
        return _growth_value(state,item,goal,before,after)
    if name in (*bonus_rules.AFTER,bonus_rules.PAIR):
        return _later_gain(state,item,goal,after,future)
    if name not in (bonus_rules.SHOP,bonus_rules.FAVOR):
        return 0.,""
    trial=_trial(state,(item,))
    if name==bonus_rules.SHOP:
        price=state.get("refresh_price")
        free=capacity(trial)-occupied(trial)
        cash=wallet-item.price
        if not price or cash-price<portfolio.refresh_balance(trial,free,price,wallet=cash):
            return 0.,""
        # 只算买完后仍能承受的一次更换。真正换货由新货架独立判断。
        bonus_rules.advance(trial,(name,))
        weight,note=.8,"按后续一次换货折价"
    else:
        now=portfolio.rounds(state)
        hits=state.get("played",{}).get("双发",0)
        if not future or not now or goal!="双发" or hits*future<bonus_rules.FAVOR_INTERVAL*now[0]:
            return 0.,""
        for _ in range(bonus_rules.FAVOR_INTERVAL):
            bonus_rules.advance(trial,(name,))
        weight,note=.5,"按后续四手双发升一级折价"
    later=_scores(state,trial["knowers"],trial["levels"],goal)
    extra=_gain(later,after,goal)[0]*weight
    if under_pressure(state) and name!=bonus_rules.SHOP:
        extra*=.5
    return max(0.,extra),note


def _recent_gain(state,item):
    """只对已结算的最近六种出法比较当前构筑与这次升级。保留当手剩余弃数和末手标记。"""
    samples=state.get("recent_patterns",())
    if not samples:
        return None
    trial=_trial(state,(item,))
    total=0.
    for cards,disc,last in samples:
        # 按本店已持有的统一构筑重算，避免把早期低等级或某一手的爆分当成下一手保底。
        before=advise.Table(dict(state,last_play=last),disc).points(cards)
        after=advise.Table(dict(trial,last_play=last),disc).points(cards)
        total+=min(1.,(after-before)/max(1,before))
    return total/len(samples)


def _rank_item(state,item,wallet,goal,before,after):
    """即时增幅、下轮缺口与未来机会使用同一单位，正值才比留钱更好。"""
    gain,coverage,matched=_gain(after,before,goal)
    free=capacity(state)-occupied(state)
    projected,target=state["outlook"]
    improved=portfolio.projection(state,after,len(HANDS),goal,item.name)
    # 七成看整组，三成看角色的保守分。后者能区分普遍提升与只使一手稀有牌爆分。
    reinvest=0.
    risk=min(3.,(improved-projected)/max(1,projected))
    value=.7*gain+.3*risk
    recent=state.get("recent_hands",())
    automatic=state.get("direction",direction.AUTO)==direction.AUTO
    if item.is_knower:
        reason=f"折合 {coverage:.1f} 手提升" if isinstance(coverage,float) else f"{coverage} 手提升"
        if item.name in TRAIT_ONLY:
            reason+=" · 只计已读词条和占位"
        # 手里已有五月拉格且连环反复出场，普通起手的中位数却没计入流淌之冠的收益。
        # 下轮确实缺分时，也用最近已核销的真实组合衡量对知情者的需求。
        if automatic and under_pressure(state) and state.get("recent_patterns"):
            observed=_recent_gain(state,item)
            count=len(state["recent_patterns"])
            if observed>value:
                value=(4*value+count*observed)/(4+count)
                reason+=f" · 近 {count} 手实际组合预计提升 {observed:.1%}"
        if item.name=="特权" and gain>0 and (future:=_future(state)):
            # 首手增幅已在样例中。下一手能多留一个位置，按实际手数与近来散证比例折价。
            # 只估后续可利用的选择空间，附加值不超过本次实算增幅，不写回触发或分数。
            deck=gambit_rules.deck(state)
            width=state.get("hand_width",deck.hand)
            plays=state.get("plays_full") or deck.plays
            if 0<width<12 and "特权" not in state.get("observed_bonuses",()):
                misses=recent.count("散证")/max(1,len(recent))
                carry=(plays-1)/plays*(1+misses)/width*future/(future+1)
                credit=min(gain,carry)
                value+=credit
                reason+=f" · 扩手后续收益 {credit:+.1%}"
    else:
        family=LAGER[item.name][0]
        played=state.get("played",{})
        hits=recent.count(family) if recent else played.get(family,0)
        uses=len(recent) if recent else sum(played.values())
        reason=f"近 {uses} 手有 {hits} 手{family}" if recent else f"{family}已打出 {hits} 手"
        # 拉格只升精确牌型。含有成对的双发不能替琥珀背书，公信等跨牌型收益仍在实算中。
        # 满槽后有两瓶同名琥珀仍连续换货。让高频实用牌型参与估值，纸面极少见的
        # 三二互证若确实常打，也有机会胜过一排未知新货。手动方向依旧优先。
        observed=_recent_gain(state,item) if automatic and hits else None
        if observed is not None:
            count=len(state["recent_patterns"])
            value=(4*value+count*observed)/(4+count)
            reason+=f" · 近 {count} 手升级均值 {observed:+.1%}"
        else:
            value*=1+min(.35,hits/(uses+4))
        if goal!=family and not hits and uses:
            value*=.8
        # 同排多件主力升级逐笔估价，避免为未来换货错过眼前常用的牌型。
        # 用实际手数估计每轮至少能用一次的程度。只影响未出现的下店机会，不减本店价或利息。
        if goal==family and hits and recent and matched>0 and improved>projected:
            final=portfolio.finish_target(state)
            if final>projected:
                plays=state.get("plays_full") or gambit_rules.deck(state).plays
                reinvest=min(1.,hits*plays/uses)*(1-projected/final)
                reason+=f" · 常用{family}，下店预留权重 {1-reinvest:.0%}"
    if automatic:
        weight,note=gambit_roles.purchase(state,item,coverage,gain,_future(state),under_pressure(state),free)
        value*=weight
        if note:
            reason+=f" · {note}"
    if goal:
        if direction.related(goal,item.name)<0:
            value*=.65 if automatic else .45
        source=f"近期同型 {recent.count(goal)}/{len(recent)} · " if automatic and not direction.active(state) else ""
        reason=f"{goal}路线 · {source}{reason} · 定向 {matched:+.1%}"
    if projected<target:
        # 补实际缺口才有救急价值，背景缺分不会替低覆盖商品免掉价格或占位成本。
        recovered=(min(target,improved)-projected)/target
        value+=.5*recovered
        if improved>=target:
            value+=.04
    extra,note=_investment(state,item,wallet,goal,before,after)
    if extra:
        value+=extra
        reason+=f" · {note}"
    # 狂热仍须先有空位。只在估价中减轻占位成本，不把预计分母写进现场或第二笔购买。
    if item.expands:
        reason+=" · 狂热预计补回一格，成交后核分母"
    cost,loss=portfolio.cost(state,item,wallet,free,max(0.,min(risk,gain)),reinvest=reinvest)
    if (bonus_rules.SHOP in order_names(state) and state.get("refresh_price")
            and portfolio.displaces_refresh(state,item,wallet,free)):
        # 已有好事之徒时换货本身能补分。用这一次成长的实算估值替换普通换货机会的折价。
        rolled=_trial(state,())
        bonus_rules.advance(rolled,(bonus_rules.SHOP,))
        alternative=_scores(rolled,rolled["knowers"],rolled["levels"],goal)
        roll_gain=.8*_gain(alternative,before,goal)[0]
        cost+=max(0.,roll_gain-portfolio.UNIT*portfolio.LAGER_PRICE)
    if target:
        reason+=f" · 下轮估 {projected}→{improved}/{target}"
        if final:=portfolio.finish_target(state):
            reason+=f" · 末轮 {final}"
    if cost:
        reason+=f" · 机会成本 {cost:.1%}"
        if _future(state)==0 and (price:=state.get("refresh_price")):
            cash=wallet-price
            after=f"余 {cash-item.price} 则" if cash>=item.price else "不够换货"
            reason+=f" · 直接换后余 {cash} 则，先买再换{after}"
    elif _future(state)==0:
        reason+=" · 末店不挤占换货"
    if loss:
        reason+=f"（少 {loss} 则利息）"
    # 把估值和未扣除成本的样例增幅分开。排名相同时依次取覆盖更多、价格较低、靠前的格。
    return (value-cost,coverage,-item.price,-item.slot),Choice(item,gain,reason)


def _duos(state,usable,wallet,candidates,goal,scores):
    """比较同排两件的先后次序。第二件必按第一笔之后的钱、方向、缺口和空位重新估价。"""
    free=capacity(state)-occupied(state)
    top=max((key[0] for key,_ in candidates.values()),default=0.)
    pair=None
    branches={}
    for left,right in combinations(usable,2):
        if left.price+right.price>wallet or left.is_knower and left.name==right.name:
            continue
        # 无冕的群像可以为原本没有人物的牌组解锁整排组合。只比较可以同时买齐的两件。
        unlock=state.get("no_face") and "群像" in (left.name,right.name) and (
            left.name in ("首秀","上流阶层","安可") or right.name in ("首秀","上流阶层","安可"))
        if unlock and right.name=="群像":
            left,right=right,left
        if not unlock and right in candidates and (left not in candidates or candidates[right][0]>candidates[left][0]):
            left,right=right,left
        # 仅余一格时，先买狂热才有机会容纳第二件。两件都要先有实际空位。
        tight=left.is_knower and right.is_knower and free==1
        orders=((left,right),(right,left)) if tight or _order_matters(left,right) else ((left,right),)
        for first,second in orders:
            if tight and not first.expands:
                continue
            if first not in candidates and not (unlock and first.name=="群像"):
                continue
            if check:=state.get("check"):
                check()
            if first not in branches:
                branch=_trial(state,(first,))
                route=_goal(branch)
                base=scores[first] if route==goal else _scores(branch,branch["knowers"],branch["levels"],route)
                branch["outlook"]=portfolio.projection(branch,base,len(HANDS),route),state["outlook"][1]
                branches[first]=branch,route,base
            branch,route,base=branches[first]
            both=_trial(branch,(second,))
            after=_scores(branch,both["knowers"],both["levels"],route)
            marginal,_=_rank_item(branch,second,wallet-first.price,route,base,after)
            if marginal[0]<=0:
                continue
            if first in candidates:
                key,chosen=candidates[first]
                initial=key[0]
            else:
                initial=-portfolio.cost(state,first,wallet,free)[0]
                chosen=Choice(first,0.,"无冕 · 群像为数字牌解锁人物效果")
            # 只用扣除边际成本后的价值比较，不再拿组合毛增幅和单件净增幅直接比较。
            rank=initial+marginal[0]
            if rank>top+1e-6:
                top=rank
                pair=Choice(first,chosen.gain,chosen.reason+f" · 成交后再看{second.name}")
    return pair


def choose(state,stock,available,*,picks_left=1):
    """同一货架只交付一个候选。接手时只按已见的占位与已核实的加成比较。"""
    if (type(available) is not int or available<=0 or type(picks_left) is not int or picks_left not in (1,2)):
        return None
    held=order_names(state)
    if len(held)!=len(set(held)) or len({x.slot for x in stock})!=len(stock):
        return None
    usable=[x for x in stock if x.price<=available and (x.name not in TRAIT_ONLY or x.trait) and
            (not x.is_knower or occupied(state)<capacity(state) and x.name not in held)]
    if not usable:
        return None
    goal=_goal(state)
    before=_scores(state,state["knowers"],state["levels"],goal)
    # 模拟分支不回写主局。和商店日志共用同一组普通起手与已验证的门槛。
    target=state["outlook"][1] if "outlook" in state else gambit_rules.next_target(state)
    state=dict(state,outlook=(portfolio.projection(state,before,len(HANDS),goal),target))
    candidates={}
    scores={}
    # 同排同名同词条只算一次分。货格和实价仍逐项比较，两瓶同名拉格也能参与组合。
    by_effect={}
    for item in usable:
        effect=item.name,item.trait
        if effect not in by_effect:
            trial=_trial(state,(item,))
            by_effect[effect]=_scores(state,trial["knowers"],trial["levels"],goal)
        scores[item]=by_effect[effect]
        key,choice=_rank_item(state,item,available,goal,before,scores[item])
        # 由当次商店提供空列表。只收集本排已算出的结果供日志说明，组合分支不写入。
        if (report:=state.get("shop_comparisons")) is not None:
            report.append((key,choice))
        if key[0]>0:
            candidates[item]=key,choice
    if picks_left==2 and len(usable)>1:
        pair=_duos(state,usable,available,candidates,goal,scores)
        if pair:
            return pair
    if not candidates:
        return None
    return max(candidates.values(),key=lambda row:row[0])[1]
