"""手法积累「英雄的道路」。单场只靠近奖励点，领取仍由经过独立确认的连刷流程控制。"""
import re

from devtools import duel, energy, field, panels
import vision


NAME = "英雄的道路"


def prepare(ctx):
    """从城市进入英雄地图，返回操作模式是否由助手改变。"""
    return panels.to_map(ctx,NAME)


def select(ctx):
    """只从待办或已打开的手法积累页继续到地图，不更改模式。"""
    return panels.to_map(ctx,NAME,settings=False)


def card(frame, page):
    """从实测 1080p 手法积累页定位英雄卡。核对第一行三张卡，避免错选同价的相邻材料。"""
    if (frame is None or not field.target(page, "hero_list") or
            not page.only(("手法钻研材料-英雄",), (740,340,899,378)) or
            page.has("取消","确认","领取","进入历练","购买","支付","行程")):
        return None
    for x, name in ((838, NAME), (1218, "护卫的刚韧"), (1596, "凶手的执意")):
        if not page.only((name,), (x-44,305,x+44,345)):
            return None
    # 价格和精力位置与日常筹备一致，单独识别数量，拒绝加号、角标或图案粘连到单价。
    digits, _ = vision.reader().text_recognizer([frame[446:478,757:794]])
    if len(digits)!=1 or digits[0][0]!="30" or digits[0][1]<.60 or energy.on_page(frame,page) is None:
        return None
    # 1080p 的第一张卡在浅色动画上曾被整页识别成 0.599。只复读已经定位的唯一完整文字。
    hits=[t for t in page.labels if 830<=t.x<=913 and 432<=t.y<=484]
    if len(hits)!=1 or hits[0].text!="前往":
        return None
    button=page.only(("前往",), (830,432,913,484))
    if button is not None:
        return button
    if not (.55<=hits[0].confidence<.65 and abs(hits[0].x-872)<=9 and abs(hits[0].y-460)<=6):
        return None
    # 两种留白裁剪实测均为 0.665，任一不符就让外层等待新帧。点击前仍要再检查新画面。
    words,_=vision.reader().text_recognizer([frame[446:476,849:895],frame[444:478,846:898]])
    if len(words)==2 and all(word=="前往" and .65<=score<=1 for word,score in words):
        return vision.Label("前往",872,460,min(score for _,score in words))
    return None


def opening_prompt(page):
    """给定已核实的探索页，返回唯一的“开启历练”标签。多个操作或路标冲突时返回空。"""
    action=page.only(("开启历练",),(1050,520,1235,610))
    if not action:
        return None
    # 国服 1080p 实拍中，任务距离 636m 位于 (1027,551)，开启文字位于 (1102,564)。
    # 仅允许该处一行完整的米数。即使有单位，出现在下一行、标题上方或按钮右边也不能忽略。
    others=[t for t in page.labels if 1000<t.x<1540 and 475<t.y<705 and t is not action]
    if not others:
        return action
    if len(others)!=1:
        return None
    marker=others[0]
    if (1000<marker.x<=1047 and 535<=marker.y<=568 and 53<=action.x-marker.x<=96
            and 4<=action.y-marker.y<=25 and marker.confidence>=.65
            and re.fullmatch(r"[1-9][0-9]{0,3}m",marker.text)):
        return action
    return None


def gate(page,name,category,center):
    """沙漏附近只允许与唯一的开启提示交互。偏离中央时必须另有正下方的副本分类。"""
    if not page.safe().world() or page.has("取消","确认","领取奖励","对话","挑战中","击败所有敌人"):
        return None
    # 近距离测试站在右边时标题中心为 (414,85)，分类中心为 (415,137)，没有方向键纠正需求。
    title=page.only((name,),(314,36,1608,535))
    if not title:
        return None
    if not page.only((name,),center) and not page.only((category,),
            (title.x-46,title.y+18,title.x+46,title.y+72)):
        return None
    return opening_prompt(page)


def hourglass(page, action):
    """传送后同步核对标题、副本类型、当前交互。未看见唯一开启提示时绝不按 F。"""
    if not page.safe().world() or page.has("取消","确认","领取奖励","对话","挑战中","击败所有敌人"):
        return None
    if action=="hero_open":
        return gate(page,NAME,"手法积累",(490,90,1330,535))
    title = page.only((NAME,), (490,90,1330,535))
    if not title:
        return None
    other = [t for t in page.labels if 1000<t.x<1540 and 475<t.y<705]
    # 英雄传送落点实测标题在 (816,333)，右侧任务追踪的 638m 会落入交互栏。
    # 只有该落点、一个带单位的路标可以排除。任何其他操作、F 提示和重叠文本仍阻止前进。
    if (action=="hero_walk" and len(other)==1 and abs(title.x-816)<=22 and abs(title.y-334)<=18
            and 1014<=other[0].x<=1040 and 542<=other[0].y<=560 and other[0].confidence>=.65
            and re.fullmatch(r"[1-9][0-9]{0,3}m",other[0].text)):
        other=[]
    if action=="hero_walk" and not other and page.only(("手法积累",),
            (title.x-65,title.y+10,title.x+65,title.y+62)):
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
    done,result=duel.run(ctx,boss=True)
    if not done or not result or "失败" in result:
        raise RuntimeError("英雄战斗未正常结束，没有领取")
    if quota is not None:
        # 连刷在公共寻奖入口独立核实本局奖励，不能把回到探索画面当成胜利。
        return result+"。等待核实本场奖励"
    if seek_reward:
        # 单场也先核实白标或领取交互，只接近，不打开费用窗口。
        from devtools import dungeon_recovery
        return dungeon_recovery.after_win(ctx,NAME,tier)
    return result+"。没有领取或再战"
