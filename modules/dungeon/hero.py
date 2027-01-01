"""手法积累「英雄的道路」。单场只靠近奖励点，领取仍由经过独立确认的连刷流程控制。"""
import re

from modules.session.navigation import field, panels
from modules.control.vision import position
from modules.dungeon import locating


NAME = "英雄的道路"


def prepare(ctx):
    """从城市进入英雄地图，返回操作模式是否由助手改变。"""
    return panels.to_map(ctx,NAME)


def select(ctx):
    """只从待办或已打开的手法积累页继续到地图，不更改模式。"""
    return panels.to_map(ctx,NAME,settings=False)


def card(frame, page):
    """核实英雄卡的完整名称、副标题、首行卡组、价格和同列前往。"""
    if (frame is None or not field.target(page, "hero_list") or
            not locating.page_label(page,("手法钻研材料-英雄",),(740,340,899,378),frame=frame) or
            page.has("取消","确认","领取","进入历练","购买","支付","行程")):
        return None
    # 目标卡必须全名唯一，旁列只证明这是对应行。扫光遮掉一张不影响另一列佐证。
    if sum(t.text==NAME for t in page.labels)>1:
        return None
    from modules.dungeon import material_cards
    if not material_cards.first_row(page,material_cards.METHODS[:3],(838,1218,1596)):
        return None
    title=locating.page_label(page,(NAME,),(794,300,882,350),frame=frame)
    # 当前动作只打开免费地图。入场和领取分别核实当时的余额。
    if not title:
        return None
    owners=[t for t in page.labels if t.text in material_cards.METHODS]
    button=locating.forward(frame,page,title,(872,460),owners=owners)
    if not button:
        return None
    box=position.shift((757,446,794,478),button.x-872,button.y-460)
    price=locating.price(frame,box,reference=(757,446,794,478),light_card=True,
                         belongs=lambda item:button.x-190<item.x<button.x and item.y>title.y
                         and max(item.bounds[1],button.bounds[1])<min(item.bounds[3],button.bounds[3]))
    return button if price=="30" else None


def opening_prompt(page):
    """给定已核实的探索页，返回唯一的“开启历练”标签。多个操作或路标冲突时返回空。"""
    action=locating.page_label(page,("开启历练",),(1050,520,1235,610))
    if not action:
        return None
    # 国服 1080p 实拍中，任务距离 636m 位于 (1027,551)，开启文字位于 (1102,564)。
    # 仅允许该处一行完整的米数。即使有单位，出现在下一行、标题上方或按钮右边也不能忽略。
    others=[t for t in page.labels if action.x-102<t.x<action.x+438
            and action.y-89<t.y<action.y+141 and t is not action]
    if not others:
        return action
    if len(others)!=1:
        return None
    marker=others[0]
    # 用实际两字框的左右和行高区分距离标与下一行，数字位数变化会改变两者中心距。
    if (locating.ordinary(marker) and position.inside(marker.x,marker.y,(1000,535,1047,568))
            and marker.x<action.bounds[0] and marker.bounds[2]<=action.x
            and marker.y<=action.y and marker.bounds[3]>=action.bounds[1]
            and re.fullmatch(r"[1-9][0-9]{0,3}m",marker.text)):
        return action
    return None


def gate(page,name,category,center):
    """沙漏附近只允许与唯一的开启提示交互。偏离中央时必须另有正下方的副本分类。"""
    if not page.safe().world() or page.conversation_prompt() or page.has("取消","确认","领取奖励","挑战中","击败所有敌人"):
        return None
    # 近距离测试站在右边时标题中心为 (414,85)，分类中心为 (415,137)，没有方向键纠正需求。
    title=locating.page_label(page,(name,),(314,36,1608,535))
    if not title:
        return None
    if not position.inside(title.x,title.y,center) and not any(t.text==category and locating.ordinary(t)
            and locating.caption_pair(title,t) for t in page.labels):
        return None
    return opening_prompt(page)


def hourglass(page, action):
    """传送后同步核对标题、副本类型、当前交互。未看见唯一开启提示时绝不按 F。"""
    if action=="hero_open":
        return gate(page,NAME,"手法积累",(490,90,1330,535))
    if not page.safe().world() or page.conversation_prompt() or page.has("取消","确认","领取奖励","挑战中","击败所有敌人"):
        return None
    title=locating.page_label(page,(NAME,),(490,90,1330,535))
    if not title:
        return None
    other=[t for t in page.labels if position.inside(t.x,t.y,(1000,475,1540,705))
           and t.text not in (NAME,"手法积累")]
    # 米数只可占开启文字左边的标记列。位置按首行与前方标题区判断，仍须下方有同名分类。
    if (action=="hero_walk" and len(other)==1 and position.inside(title.x,title.y,(720,275,925,396))
            and position.inside(other[0].x,other[0].y,(1000,535,1047,568)) and locating.ordinary(other[0])
            and re.fullmatch(r"[1-9][0-9]{0,3}m",other[0].text)):
        other=[]
    if action=="hero_walk" and not other and any(t.text=="手法积累" and locating.ordinary(t)
            and locating.caption_pair(title,t) for t in page.labels):
        return title
    return None


def reach(ctx):
    """从已核实的手法积累页、英雄地图或沙漏前继续到一阶选择。"""
    return panels.reach(ctx,NAME)


def run(ctx, *, from_city=False,tier=None,seek_reward=False,quota=None):
    """从可识别起点执行一局，状态之间不重启进程，绝不进入领取逻辑。"""
    # 在进入沙漏前已有模式的玩家可从关卡页开始；实际进入时还要读取战斗 HUD。
    if quota is not None:
        if quota.stage!=NAME or from_city or seek_reward:
            raise ValueError("英雄连刷只接受专用预算，不与单场寻路混用")
        panels.navigate(ctx,NAME,tier=1 if tier is None else tier,quota=quota)
    else:
        tier=panels.navigate(ctx,NAME,from_city=from_city,tier=tier)
    from modules.dungeon.repeat import dungeon_recovery
    done,result=dungeon_recovery.fight(ctx,boss=True,quota=quota)
    from modules.dungeon import materials
    return materials.finish_battle(ctx,NAME,quota.tier if quota is not None else tier,
                                   quota=quota,seek_reward=seek_reward)
