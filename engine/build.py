"""红藤秘弈普通局的构筑比较。这里只接收本局商品，不接触窗口、账号、精力或行程。"""
from dataclasses import dataclass
from functools import lru_cache
from itertools import combinations
from . import bonus_rules, direction, gambit_roles, gambit_rules, hand_eval as advise
from .hand_batch import Trials
from .hand_rules import BASE,LAGER,DECK,ORDER,hand_level


# 仅列入已有计分实现且不需要新交互的效果。稳定结构和饱和集按实测累积，其他成长不推测存量。
KNOWERS=frozenset(("金月之冠","霜雪之冠","血蔷之冠","长风之冠","双子之冠","镜中之冠","孪生之冠",
                   "默契之冠","三位之冠","众者之冠","流淌之冠","承继之冠","同乐之冠","血亲之冠",
                   "辐射","上流阶层","首秀","奇巧之冠","偶合之冠","储君之冠","同谋","节俭","穷途之冠",
                   "同盟","奇数至上","偶数至上","跳跃","最后一战","亲与爱","顺与从","群像","安可","加冕",
                   "相冲突集","饱和集","二进之冠","弃子之冠","稳定结构","孤行之冠","公信之冠","高等教育",
                   "宽容","特权","挑剔","白银生长","职业酒客",*bonus_rules.EFFECTS))
TRAITS={"":{},"愉悦":{"joy":1.5},"狡猾":{"red":10},"恐惧":{"blue":50}}
# 图鉴最高基础价为 8，愉悦词条额外 5。仍须核对名称、实际标价、词条和总额。
MAX_PRICE=13
# 红蔷薇的默认知情者栏是 5 位，阿芙角色效果为上限加 1。只从实读分母选择。
SLOTS=5
MAX_SLOTS=6
# 未购买狂热时，六组牌的实际分母为会饮四位、通常五位和求知六位。
CAPACITIES=tuple(sorted({deck.slots for deck in gambit_rules.DECKS.values()}))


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
    return value if value in CAPACITIES else gambit_rules.deck(state).slots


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
    "AR KS 9F 9M 7R 5S 4F 2S","AF QM QR JF TS 8R 6F 3S","KR QF JS 8M 6F 4R 4M 2S",
    "AM AS KR KM TR 9R 8M 7R","TF TS 9S 7M 6F 6R 4M 2S","KS JR 8F 7M 7R 7F 5R 2S",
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
        rows+=direction.comparisons(goal)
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


def _scores(state,knowers,levels,goal=None):
    """比较同一副牌买前和买后可取得的最高分，按实际牌组的手数、张数与弃牌数调整。"""
    check=state.get("check")
    names={item["name"] for item in knowers}
    deck=gambit_rules.deck(state)
    # 首手状态来源于屏幕。新增的特权、挑剔到下一回合才会反映在读数里，避免重复计算。
    observed=state.get("observed_bonuses",frozenset())
    width=state.get("hand_width",deck.hand)+int("特权" in names and "特权" not in observed)
    count=state.get("plays_full") or deck.plays
    discards=state.get("disc_full",3 if state.get("tier",0)>=7 else 4)
    if "挑剔" in names and ("disc_full" not in state or "挑剔" not in observed):
        discards+=1
    # 为找牌留一次弃牌。持有节俭与穷途时按弃完后的值估价，不套用八张、三弃的固定局面。
    remaining=max(0,discards-1)
    pure=state.get("pure",False)
    samples=_sample_hands(bool(state.get("no_face")),pure,min(12,width),goal)
    scores=[0]*len(samples)
    separate="最后一战" in names
    for last in ((False,True) if separate else (False,)):
        if check:
            check()
        ids=[i for i in range(len(samples)) if not separate or (i%count==count-1)==last]
        if not ids:
            continue
        table=advise.Table({"knowers":knowers,"levels":levels,"last_play":last,"pure":pure,
                            "prior_slots":state.get("prior_slots",0),"batch_warning":state.get("batch_warning")},
                           discards=remaining)
        batch=Trials(table).highs([samples[i] for i in ids],check)
        for i,points in zip(ids,batch):
            scores[i]=points
    return scores


def outlook(state):
    """估计普通起手的中位分与下轮门槛。用本局状态作依据，不能代替真正派牌后的实时目标。"""
    target=gambit_rules.next_target(state)
    if not target:
        return 0,0
    # 去掉三种稀有大牌，取普通手牌中位数，避免一手高分遮住大量不够过线的起手。
    common=sorted(_scores(state,state["knowers"],state["levels"])[:len(HANDS)-3])
    mid=gambit_roles.risk_score(state,common)
    return mid*(state.get("plays_full") or gambit_rules.deck(state).plays),target


def under_pressure(state):
    """以商店本次比较前的牌力和下一轮目标决定是否提前花线索。空读数不作紧急判断。"""
    projected,target=state.get("outlook",(0,0))
    return bool(target and projected<target)


def _future(state):
    """从已实际核验的回合数返回本店之后还有几次商店。没有回合时不推测机会成本。"""
    turn=state.get("round","")
    if not isinstance(turn,str) or turn.count("/")!=1:
        return None
    now,total=turn.split("/")
    if not (now.isdecimal() and total.isdecimal() and 0<int(now)<int(total)<=99):
        return None
    return int(total)-int(now)-1


def _priority(state,item,gain,coverage):
    """返回构筑优先级与解释。优先常用牌型与广覆盖加成，给最后一格保留后续选择机会。"""
    future=_future(state)
    played=state.get("played",{})
    uses=sum(played.values())
    factor=1.
    if item.is_knower:
        last=occupied(state)==capacity(state)-1
        # 第四间实测第六家店就可能占满五格。仍有两次以上选择时，不用弱单一牌型锁死最后一槽。
        # 这里的覆盖数仅指 15 副固定测试牌，15% 是选购门槛，不代表真实通关率。
        if (last and future is not None and future>=2 and coverage<=3 and gain<.15 and not under_pressure(state)
                and not item.trait):
            return None
        reason=f"样例中有 {coverage} 手提升"
    else:
        family=LAGER[item.name][0]
        recent=state.get("recent_hands",())
        hits=recent.count(family) if recent else played.get(family,0)
        if recent:
            uses=len(recent)
        # 不提前耗掉整局额度。冷门样例仍参与比较，已在本局打出时解除限制。
        if future and not hits and family in ("四家族","族中秘闻") and coverage<=1 and gain<.045:
            return None
        # 用四手作先验，避免开局仅一次高分使构筑方向固定。最多附加 50% 同型权重。
        factor+=min(.5,2*hits/(uses+4))
        reason=(f"近 {uses} 手有 {hits} 手{family}" if recent else f"{family}已打出 {hits} 手")
    return factor*gain/(1+item.price*.05),reason


def _gain(after,before,goal):
    """按同副牌的买前买后得分计算平均增幅、覆盖数和定向增幅。不把一手爆分当作普遍提升。"""
    changes=[min(3.,new/max(old,1)-1) for new,old in zip(after,before)]
    # 九型都保留，最后三副极少见牌型只取四分之一权重。
    basis=len(HANDS)
    weights=(1.,)*(basis-3)+(.25,)*3
    common=sum(w*x for w,x in zip(weights,changes))/sum(weights)
    matched=0.
    if goal:
        # 已成型牌和需要同盟或跳跃的牌分开计。定向时仍给原基础样本三分之一，避免缺牌就无法得分。
        focused=changes[basis:]
        matched=sum(focused)/len(focused)
        common=(common+2*matched)/3
    return common,sum(value>0 for value in changes),matched


def _rank_item(state,item,goal,change,common):
    """从当前单件的真实增幅、余店及方向判断是否值得买。返回比较值和展示理由。"""
    gain,coverage,matched=change
    if gain<=0:
        return None
    future=_future(state)
    if item.is_knower and state["knowers"] and future and future>=2 and not under_pressure(state):
        # 前三家店就占满五格会丢掉后面的乘算。每一空位可等约两店，
        # 多等一店把要求提高七个百分点，最多要求平均增加六成。
        empty=capacity(state)-1-occupied(state)
        floor=min(.60,.07*max(0,future-1-2*empty))
        quality=(gain+matched)/2 if goal else gain
        # 同盟与跳跃能改变可成牌集合，固定牌面低估了它们节省的补牌次数。
        if (item.name,goal) in (("同盟","同族"),("跳跃","连环")):
            floor*=.45
        if state.get("chapter")==5 and empty==0 and not item.trait:
            # 会饮只剩最后一格时，低于常用手两成收益的过渡牌不占位，紧急补分由外层放行。
            floor=max(floor,.20)
        if quality<floor:
            return None
    # 自动判断还可能继续变化，最后一个槽位必须在未偏向某一牌型的样例中也通过门槛。
    # 用户主动定向时已经明确愿意为这一路线留位，采用定向权重。
    if (goal and state.get("direction",direction.AUTO)==direction.AUTO and item.is_knower
            and occupied(state)==capacity(state)-1 and _priority(state,item,*common[:2]) is None):
        return None
    base=_priority(state,item,gain,coverage)
    if base is None:
        return None
    value,reason=base
    # 角色偏好只比较有实质加成的候选，手动定向有单独的优先级。缺分时仍先选能救当前局的牌。
    if state.get("direction",direction.AUTO)==direction.AUTO:
        weight,note=gambit_roles.purchase(state,item,coverage,gain,future,under_pressure(state),
                                          capacity(state)-occupied(state))
        value*=weight
        if note:
            reason+=f" · {note}"
    if goal:
        affinity=direction.related(goal,item.name)
        # 有后店时保留额度和槽位，不为只强化无关牌型的物品付账。
        # 例外是情绪或公信之冠等确实使主路线变强，按实算增益比较。
        # 中后段给实际打过的次选牌型留一点弹性。只空等目标拉格会浪费已经攒下的线索。
        recent=state.get("recent_hands",())
        side=False
        if not item.is_knower:
            family=LAGER[item.name][0]
            uses=recent.count(family) if recent else state.get("played",{}).get(family,0)
            side=uses>=2 or future is not None and future<=2 and common[0]>=.04
            # 实机阿芙第三档转同族后，曾因开局成对买到增幅仅 0.8% 的琥珀。
            # 有下一店时，次选升级需在整体或定向样例中至少提升 2%。
            # 兼顾公信与高等教育等能直接提高主力牌得分的升级。
            if affinity<0 and future and gain<.02 and matched<.02:
                return None
        if affinity<0 and future and matched<.05 and not item.trait and not side and not under_pressure(state):
            return None
        if affinity<0:
            value*=.85 if under_pressure(state) else .55
        reason=f"{goal}路线 · {reason} · 目标样例 {matched:+.0%}"
    # 成长只作为购买价值，不能写入本局层数。攻关紧张时优先即时收益。
    if item.name in ("稳定结构","饱和集") and future and not under_pressure(state):
        value*=1+min(future,5)*.07
        reason+=" · 后续可叠层"
    if under_pressure(state):
        reason+=" · 优先补下轮分差"
    return value,reason


def _trial(state,items):
    """按可能的到账顺序构造独立的知情者列表和牌型等级。既有槽位不排序，不触发换位。"""
    test={"knowers":list(state["knowers"]),"levels":dict(state["levels"]),"prior_slots":state.get("prior_slots",0),"capacity":capacity(state)}
    for item in items:
        apply(test,item)
    return test


def _order_matters(left,right):
    """只比较会影响结算顺序的两件知情者，拉格和无乘算的不同购买顺序不用重复模拟。"""
    return (left.is_knower and right.is_knower and left.name!=right.name and
            any(x.trait=="愉悦" or x.name in ("亲与爱","顺与从","加冕","最后一战") for x in (left,right)))


# 这些关系来自计分牌集合。辐射使出牌全部计分，其他三件的触发条件会互相抵消。
_SKIPPED=frozenset(("稳定结构","弃子之冠","孤行之冠"))
_ECONOMIC=frozenset(("白银生长","职业酒客"))


def _conflict(state,items):
    """淘汰买下后直接破坏已有核心的候选，也检查同店两件之间的冲突。"""
    names=set(order_names(state))|{o.name for o in items if o.is_knower}
    if any(o.name=="同盟" and state.get("pure") and not o.trait for o in items):
        return True
    return "辐射" in names and bool(names&_SKIPPED) and any(
        o.name in _SKIPPED or o.name=="辐射" for o in items)


def _economy(state,item,available):
    """用后续可进入的商店数估算经济牌保守净收入。忽略末轮结算与未发生的饮用。"""
    future=_future(state)
    # 有得分支柱而且至少还有一个输出空位时，才能投资。本局不主动卖掉或销毁已有道具。
    if (not future or future<2 or under_pressure(state) or not order_names(state)
            or capacity(state)-occupied(state)<2 or available-item.price<3
            or set(order_names(state))&_ECONOMIC):
        return None
    # 偏爱之冠赠送的等级没有饮用拉格，不能作为职业酒客的收入。
    gifts=bonus_rules.snapshot(state)[3]//bonus_rules.FAVOR_INTERVAL
    count=max(0,sum(hand_level(state["levels"],kind)-1 for kind in BASE)-gifts)
    per_round=4 if item.name=="白银生长" else count
    # 将跨利息档的损失也扣掉一轮。逢源不计常规利息，不能向它虚构这笔成本。
    loss=0 if state.get("chapter")==4 else min(5,available//5)-min(5,(available-item.price)//5)
    net=per_round*future-item.price-loss
    if net<3:
        return None
    # 确定的出分增幅优先于经济。净收益以最便宜的一瓶拉格为尺度，折为受限的购买权重。
    return min(.22,net*.015),f"每轮约 {per_round} 条，尚有 {future} 家店，保守净增 {net} 条"


def _investment(state,item,available,goal,baseline):
    """为没有直接分数的两种成长商品估价，只用真实的刷新预算或已经多次打出的双发作依据。"""
    future=_future(state)
    if (item.name not in (bonus_rules.SHOP,bonus_rules.FAVOR) or under_pressure(state)
            or not future or future<2 or not order_names(state)
            or capacity(state)-occupied(state)<2):
        return None
    trial=_trial(state,(item,))
    if item.name==bonus_rules.SHOP:
        # 至少留出一次起价刷新和一瓶拉格。只比较第一次更换带来的收益，真实购买不强制刷新。
        # 可实际换货时才会进入这一分支，不把已经花掉的更换次数计给新获得的知情者。
        if not state.get("can_invest_refresh") or available-item.price<7:
            return None
        bonus_rules.advance(trial,(item.name,))
        explanation="有余力再换货，按一次成功更换估算"
    else:
        hits=state.get("played",{}).get("双发",0)
        # 每四次才生效。按此前出牌频率外推，后续预计不满四次时不为它提前占槽。
        turn=str(state.get("round","")).split("/")[0]
        if (goal!="双发" or hits<2 or not turn.isdecimal()
                or hits*(future+1)<bonus_rules.FAVOR_INTERVAL*int(turn)):
            return None
        for _ in range(bonus_rules.FAVOR_INTERVAL):
            bonus_rules.advance(trial,(item.name,))
        explanation="双发路线，按后面四手双发升一级估算"
    after=_scores(state,trial["knowers"],trial["levels"],goal)
    gain,coverage,_=_gain(after,baseline,goal)
    # 成长未发生，折半并扣除等待和占槽成本。能即时增加分数的商品由普通评分竞争。
    if gain<.08 or coverage<2:
        return None
    return min(.32,gain*.5/(1+item.price*.05)),explanation


def _duos(state,usable,available,candidates,baseline,goal,individual,individual_scores):
    """在同一排货架比较可支付的两件组合。返回更合算的第一件，成交后必须重新读店。"""
    room=capacity(state)-occupied(state)
    top=max((key[0] for key,_ in candidates.values()),default=0.)
    pair=None
    for left,right in combinations(usable,2):
        if (left.price+right.price>available or left.is_knower+right.is_knower>room
                or left.is_knower and left.name==right.name or _conflict(state,(left,right))
                or left.name in _ECONOMIC or right.name in _ECONOMIC):
            continue
        # 无冕没有人物牌。群像与首秀、上流阶层或安可同屏时两件单买都可能是零分，
        # 但两件合购后全部计分牌都能触发。只给这一组明确互相解锁的商品开放例外。
        unlock=False
        if left not in candidates and right not in candidates:
            if right.name=="群像":
                left,right=right,left
            if (not state.get("no_face") or left.name!="群像"
                    or right.name not in ("首秀","上流阶层","安可")
                    or individual[left]>0 or individual[right]>0):
                continue
            unlock=True
        if right in candidates and (left not in candidates or candidates[right][0]>candidates[left][0]):
            left,right=right,left
        orders=((left,right),(right,left)) if _order_matters(left,right) else ((left,right),)
        for first,second in orders:
            if first not in candidates and not (unlock and first.name=="群像"):
                continue
            if check:=state.get("check"):
                check()
            trial=_trial(state,(first,second))
            after=_scores(state,trial["knowers"],trial["levels"],goal)
            gain,coverage,_=_gain(after,baseline,goal)
            single=max(individual[first],individual[second])
            # 合买必须比其中较好的一件更强。保留最后一槽时也要过单件的边际收益门槛。
            if gain<=single+1e-6:
                continue
            if second not in candidates:
                branch=dict(state,**_trial(state,(first,)))
                marginal=_gain(after,individual_scores[first],goal)
                common=_gain(after[:len(HANDS)],individual_scores[first][:len(HANDS)],None)
                if _rank_item(branch,second,goal,marginal,common) is None:
                    continue
            # 同一批固定手牌对照。总收益只做一次价格折扣，强协同才能盖过首选单买。
            rank=gain/(1+.05*(first.price+second.price))
            if rank>top+1e-6:
                top=rank
                # 组合只解释第一笔。第二格仍按成交后的布局、钱包和剩余位置重新判断。
                if unlock:
                    chosen=Choice(first,individual[first],"无冕 · 群像为全部点数牌赋予人物身份")
                else:
                    chosen=candidates[first][1]
                pair=Choice(first,chosen.gain,chosen.reason+
                            f" · 同店先拿此件再看{second.name}，组合增幅 {gain:+.0%}")
    return pair


def choose(state,stock,available,*,picks_left=1):
    """选出下一件商品并给出理由。还能买两件时比较有效的购买顺序，只交付一次点击的候选。"""
    if (type(available) is not int or available<=0 or type(picks_left) is not int or picks_left not in (1,2)):
        return None
    held=order_names(state)
    if len(held)!=len(set(held)) or len({x.slot for x in stock})!=len(stock):
        return None
    usable=[x for x in stock if x.price<=available and not _conflict(state,(x,)) and
            (not x.is_knower or occupied(state)<capacity(state) and x.name not in held)]
    if not usable:
        return None
    # 同一轮比较的全部候选共用买前的方向。不能让假想购买改变考题，也不从候选推断到账。
    # 自动模式若还没有第一名知情者，保留全路线选择。一次拉格加两手同型不能代替输出核心。
    automatic=state.get("direction",direction.AUTO)==direction.AUTO
    goal=None if automatic and not held and not state.get("pure") else direction.active(state)
    baseline=_scores(state,state["knowers"],state["levels"],goal)
    candidates={}
    individual,individual_scores={},{}
    for item in usable:
        test=_trial(state,(item,))
        scores=_scores(state,test["knowers"],test["levels"],goal)
        change=_gain(scores,baseline,goal)
        common=_gain(scores[:len(HANDS)],baseline[:len(HANDS)],None) if goal else change
        individual[item]=change[0]
        individual_scores[item]=scores
        priority=_rank_item(state,item,goal,change,common)
        if item.name in _ECONOMIC:
            plan=_economy(state,item,available)
            if plan and (not priority or priority[0]<plan[0]):
                priority=plan
        elif item.name in (bonus_rules.SHOP,bonus_rules.FAVOR):
            plan=_investment(state,item,available,goal,baseline)
            if plan and (not priority or priority[0]<plan[0]):
                priority=plan
        elif item.name=="挑剔" and not priority and state.get("chapter")==4:
            # 逢源可以直接把未用掉的额外弃牌换钱，距结束还很久时才占格。
            if (_future(state) or 0)>item.price+1 and occupied(state)+2<capacity(state) and not under_pressure(state):
                priority=.065,"逢源每轮可多留一次弃牌"
        if priority is not None:
            value,reason=priority
            candidates[item]=((value,change[1],-item.price,-item.slot),Choice(item,change[0],reason))
    if picks_left==2 and len(usable)>1:
        pair=_duos(state,usable,available,candidates,baseline,goal,individual,individual_scores)
        if pair:
            return pair
    if not candidates:
        return None
    first=max(candidates,key=lambda x:candidates[x][0])
    return candidates[first][1]
