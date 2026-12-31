"""续局时只读的回合对照和单手分差。这里不读档、不改牌组、不提供输入凭据。"""
from .hand_rules import BASE


def preceding_round(progress):
    """列表显示将打的回合，商店属于上一轮。只在确已进店时用于对照或估值。"""
    if not progress:
        return None
    current,total=progress
    return f"{current-1}/{total}" if 1<current<=total else None


def score_reference(previous,current,family,estimate):
    """传入已核销的出牌前后五项读数，返回这一手实得与估分之比，不累计也不预测下一手。"""
    if family not in BASE or type(estimate) is not int or estimate<=0:
        return None
    number,score,goal,left,drops=previous
    turn,points,target,plays,swaps=current
    if (turn!=number or target!=goal or not 0<=score<points<goal
            or plays!=left-1 or drops!=swaps):
        return None
    return (points-score)/estimate
