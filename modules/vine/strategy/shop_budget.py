"""红藤普通局的预算。只处理当局秘密线索，既不读取游戏画面也不发送输入。"""
import re
from . import build, portfolio
from .portfolio import FIRST_PRICE, MAX_INTEREST, STEP


# 桌边服务每排实际有四个货格。买入后重读剩余货格，换货重新计数。
PER_SHELF = 4
# 数字栏可核两位，更换后还要看下一个档位。保留两位回执空间，不以已换十次截断。
MAX_CHANGES = 99 - FIRST_PRICE


class ClueBalance:
    """本次普通局的收支备查。只由实读余额、实际胜利收入和已确认交易更新，不跨局保存。"""

    def __init__(self):
        self.key=None
        self.balance=None
        self.last_banner=None
        self.gain=None

    def available(self,key):
        """键包含当前窗口代次、角色和回合。离开这一局、跳轮或失焦后旧数值不能继续放行。"""
        return self.balance if key and self.key==key else None

    def observe(self,key,amount):
        """画面能读清时始终采用当前数值，包括 0。"""
        if key and type(amount) is int and 0<=amount<=999:
            self.key,self.balance=key,amount

    def won(self,key,income):
        """同一张胜利横幅只记一次。缺少本次收入或上一店连续性时，等新店实读。"""
        if not key or key==self.last_banner:
            return
        self.last_banner=key
        self.gain=income
        epoch,chapter,turn=key
        current,total=map(int,turn.split("/"))
        last=epoch,chapter,f"{current-1}/{total}"
        previous=self.available(last)
        if self.key==key:
            return
        self.key,self.balance=key,None
        if (previous is not None and type(income) is int and 0<income
                and previous+income<=999):
            self.balance=previous+income

    def settled(self,key,before,price):
        """只在本格已售出或换货已生效后扣一次。重读和重试不会调用第二遍。"""
        if (not key or type(before) is not int or type(price) is not int or not 0<price<=before<=999):
            self.key,self.balance=None,None
            return
        self.key,self.balance=key,before-price


def interest(wallet):
    """保留原预算接口，估价与换货共用同一份利息规则。"""
    return portfolio.interest(wallet)


def limits(state):
    """返回换货本金目标和已有价签识别范围。是否值得继续换，按这一次的余额和报价判断。"""
    turn=state.get("round")
    if not isinstance(turn,str) or not re.fullmatch(r"[1-9][0-9]?/[1-9][0-9]?",turn):
        return (0,MAX_CHANGES) if state.get("live_shop") else None
    now,total=map(int,turn.split("/"))
    if not 1<=now<total:
        return None
    return portfolio.reserve(state),MAX_CHANGES


def change_reason(state,wallet,changes,price):
    """返回本次不换货的原因。空串表示策略愿意换货，输入前仍须按当前货架和实际标价复核。"""
    policy=limits(state)
    if not policy:
        return "没有下一店的回合依据"
    if (any(type(n) is not int for n in (wallet,changes,price)) or not 0<=wallet<=999
            or changes<0 or price!=FIRST_PRICE+changes):
        return "本店换货报价与当前档位未能对应"
    if wallet<price:
        return f"现有 {wallet} 则，换货需 {price} 则"
    if changes>=policy[1]:
        return f"已换 {changes} 次，下一档超出当前价签识别范围"
    free=build.capacity(state)-build.occupied(state)
    if free<0:
        return "持有数与当前槽位不符"
    need=portfolio.refresh_balance(state,free,price,wallet=wallet)
    if wallet-price<need:
        actual=portfolio.income(state)
        note=f" · 本轮实收 {actual} 则" if actual else ""
        if loss:=portfolio.refresh_loss(state,wallet,price):
            note+=f" · 换货少 {loss} 则利息"
        if changes and build._future(state):
            note+=f" · 下店首换 {FIRST_PRICE} 则"
        return f"本次换后余 {wallet-price} 则，选货和后续周转预计需 {need} 则{note}"
    return ""


def can_change(state,wallet,changes,price):
    """用于比较选货和换货的预期收益，不发送输入。"""
    return not change_reason(state,wallet,changes,price)


def choose(state,stock,wallet,changes):
    """全部商品共用本次换货参照。只返回第一笔，成交后的其余格重新参加比较。"""
    if not stock:
        return None
    policy=limits(state)
    # 仅给估值传递预期档位。接手缺少回合、收入或换货档位时仍可按实际货架选购。
    price=FIRST_PRICE+changes if policy and type(changes) is int and 0<=changes<policy[1] else None
    return build.choose(dict(state,refresh_price=price),stock,wallet,picks_left=min(2,len(stock)))
