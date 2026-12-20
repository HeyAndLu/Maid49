"""红藤普通局的预算。只处理当局秘密线索，既不读取游戏画面也不发送输入。"""
import re
from . import bonus_rules, build, direction, gambit_roles, gambit_rules


# 七阶起手 15 则，13 次正常店前的收入在常见情形不超过 13×11。
# 上限包含整局买入与换货两部分。它只限制程序，绝不把上限当实际余额。
CAP = 160
PER_SHELF = 2
FIRST_PRICE = 4
MAX_CHANGES = 10
# 实测每满 5 则可得 1 则额外线索，游戏结算页标注最高 5。25 以上没有额外利息。
STEP = 5
MAX_INTEREST = 5


def interest(wallet):
    """输入画面中已确认的非负余额，返回预期利息。不能用于推算交易是否成功。"""
    if type(wallet) is not int or not 0<=wallet<=999:
        raise ValueError("秘密线索余额异常")
    return min(MAX_INTEREST, wallet//STEP)


def limits(state):
    """按刚结束的回合返回换货后计划保留的本金、该店刷新上限；无法确定进度时不换货。"""
    turn=state.get("round")
    if not isinstance(turn,str) or not re.fullmatch(r"[1-9][0-9]?/[1-9][0-9]?",turn):
        return None
    now,total=map(int,turn.split("/"))
    if not 1<=now<total<=24:
        return None
    # 距离最后一场还有三、二、一轮时分别只留三档、一档、零档。越晚越值得寻找成型加成。
    left=total-now
    # 起手比较已低于下轮门槛时，先给实际可买的牌留钱，其余可用来找关键件。
    # 前两店最多两次，中局最多三次，末三店沿用递增上限，避免一店抛光所有可用线索。
    if build.under_pressure(state):
        return 0, (MAX_CHANGES,5,3)[left-1] if left<=3 else 2 if now<3 else 3
    # 边沁没有余额利息。过渡期放开一至两次换货，后期仍优先给主力等级找升级。
    if state.get("chapter")==4:
        return 0, MAX_CHANGES if left==1 else 4 if left<=3 else (2 if left<=6 else 1)
    # 高阶第三店后分数从 300 跳到 1,100 或 1,500。先防断档，不能为吃利息错过首个得分位。
    if (gambit_rules.next_target(state) and now>=2 and not build.occupied(state)
            and not state.get("levels")):
        return 0, 2
    if left<=3:
        return ((0,MAX_CHANGES),(STEP,5),(3*STEP,3))[left-1]
    # 早期先保本金，中段允许两次。额度只约束换货，能直接提高得分的商品仍可先买。
    return gambit_roles.reserve(state,left,now), 1 if left>6 else 2


def can_change(state,wallet,spent,changes,price):
    """按实读价格判断是否值得换货。参数包括本局总支出、本店已核实的换货次数及当前价。"""
    policy=limits(state)
    if (not policy or any(type(n) is not int for n in (wallet,spent,changes,price))
            or not 0<=wallet<=999 or not 0<=spent<=CAP or not 0<=changes<policy[1]
            or price!=FIRST_PRICE+changes):
        return False
    # 保留一次有效购买的费用。普通强力知情者基础价最高 8，满槽只要保留 3 则买拉格。
    slots=build.occupied(state)
    if slots>build.capacity(state):
        return False
    # 还有空位时，一般保留 8 条买普通强力知情者。出分告急时给常见加分牌留 5 条。
    # 最后一店或早已满槽时只需保留一瓶拉格的钱，前期不让换货用掉全部购买力。
    last=build._future(state)==0
    need=3 if slots==build.capacity(state) or last else 5 if build.under_pressure(state) else 8
    return wallet-price>=policy[0]+need and CAP-spent-price>=need


def choose(state,stock,wallet,spent,picks,changes):
    """选择本页值得直接购买的商品。可换货时为定向主力保留最后一个槽位，不能为了花钱强塞。"""
    if not 0<=picks<PER_SHELF or not 0<=spent<CAP:
        return None
    # 好事之徒只有在买完以后仍有换货预算才有成长价值。这里仅判断可行性，不发起换货。
    candidates=[x for x in stock if x.name==bonus_rules.SHOP and x.price<=wallet]
    if candidates:
        can_refresh=any(can_change(state,wallet-x.price,spent+x.price,changes,FIRST_PRICE+changes)
                        for x in candidates)
        state=dict(state,can_invest_refresh=can_refresh)
    choice=build.choose(state,stock,min(wallet,CAP-spent),picks_left=PER_SHELF-picks)
    if not choice:
        return None
    item=choice.offer
    # 只用预期价格来比较机会成本，调用方必须另从游戏复核价格、图标与实际余额才可点击。
    if not can_change(state,wallet,spent,changes,FIRST_PRICE+changes):
        return choice
    goal=direction.active(state)
    if (goal and not item.is_knower and direction.related(goal,item.name)<0 and choice.gain<.02
            and not build.under_pressure(state)):
        # 还有整轮换货与买入的钱，先找主力配件，不为很早以前打过的副牌耗掉尾款。
        return None
    if goal and not build.under_pressure(state) and direction.related(goal,item.name)<0 and not item.trait:
        # 保留尚有替代机会的最后一格。已打出过的次选牌型升级仍可以在收尾阶段买入。
        if item.is_knower and build.occupied(state)==build.capacity(state)-1 and choice.gain<.12:
            return None
        if not item.is_knower and not state.get("played",{}).get(build.LAGER[item.name][0]) and choice.gain<.04:
            return None
    return choice
