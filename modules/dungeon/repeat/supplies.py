"""日常筹备的实战锻炼一阶。导航、战斗与领取分别核验，单局不自动调用领取。"""
from modules.dungeon import click_result, locating, reading
from modules.dungeon.repeat import offer
from modules.recovery import clicks, incidents, retrying
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import re
import time

import cv2
import numpy as np
from modules.control.vision import position, vision
from modules.management.energy import energy
from modules.management.resources import receipts
from modules.management.orchestration.feedback import reward as record_reward


def observe(frame):
    """取十敌目标、倒计时和中央化解图标。目标或时间不可靠时不下战斗指令。"""
    goal_box=(70,251,273,293)
    clock_box=(926,154,1020,194)
    rows=vision.words_at(frame,goal_box,clock_box,(925,714,994,752),(930,718,990,752))
    goal_pattern=r"击败所有敌人[:：;；]?[0-9]{1,2}/[0-9]{1,2}"
    clock_pattern=r"0[0-2][:：][0-5][0-9][.．:][0-9]{2}"
    def confirmed(item,box,pattern):
        text,score=item
        if vision.PAGE_SCORE<score<=1 and re.fullmatch(pattern,text):
            return text
        l,t,r,b=box
        return locating.value(frame,(box,(l-14,t-6,r+16,b+6)),pattern,minimum=locating.PAGE_MINIMUM)
    count=re.fullmatch(r"击败所有敌人[:：;；]?([0-9])/10",confirmed(rows[0],goal_box,goal_pattern) or "")
    timer=confirmed(rows[1],clock_box,clock_pattern)
    parry=any(text=="化解" and vision.PAGE_SCORE<score<=1 for text,score in rows[2:])
    if count and timer and not parry:
        parry=bool(locating.page_label(None,("化解",),(925,714,994,752),frame=frame))
    return (int(count[1]),parry) if count and timer else (None,False)


def goal(frame):
    """返回当前击败数量，未知、战斗结束或弹窗返回空。"""
    return observe(frame)[0]


def run(ctx, *, quota=None, seek_reward=False, tier=None):
    """按单场或原预算完成实战锻炼。入口核实实选阶数，离场后由公共流程核实本场奖励。"""
    from modules.dungeon import materials
    from modules.session.navigation import panels
    from modules.recovery import frame_wait
    if quota is not None and (quota.stage!=panels.BOOK or seek_reward):
        raise ValueError("实战锻炼预算和单场寻路不能混用")
    # 实选档位与入场记录由 panels 同时写入。未指定难度时仍只选一阶，不继承上一场的记录。
    chosen=panels.navigate(ctx,panels.BOOK,tier=1 if tier is None else tier,quota=quota)
    # 十敌本不设材料本的首领标志，仍走原倒计时和十敌进度的判定。
    from modules.dungeon.repeat import dungeon_recovery
    done,feedback=dungeon_recovery.fight(ctx,boss=False)
    ctx.log(f"实战锻炼本段输入 {done} 次，正在核对结果")
    if quota is not None and not materials.battle_marker(ctx):
        # 已见战斗模块核准的同场探索双帧时不另扫整页。没有交接标记仍须核实战后落点。
        def returned(page):
            """检查本场的结束页。明确失败或其他操作立即停止，旧目标尚未淡出时等待新帧。"""
            if page.blocking_notice() or page.has("失败","放弃奖励","历练成功","暂停中"):
                incidents.signal(ctx,"wrong_view")
                raise RuntimeError("未核实本局战斗已结束并回到探索画面，未寻找奖励")
            return page.world() and not page.has("击败所有敌人")
        frame_wait.wait_for(ctx,returned,"战后探索画面")
    return materials.finish_battle(ctx,panels.BOOK,chosen,quota=quota,seek_reward=seek_reward)


# 三张卡片同高，中心横向间隔 380 像素。坐标均由国服 1080p 桌面客户区实测。
NAMES = ("实战锻炼", "动机分析", "资金筹集")


def cards(page):
    """以首卡和至少一张同组旁卡确认日常筹备。实际前往还须核价、检查副标题和按钮。"""
    from modules.dungeon import material_cards
    return bool(page.safe().only(("待办事项",), (65, 20, 245, 65))
                and page.only(("历练",), (65, 66, 245, 125))
                and not page.has("取消","确认","点击空白区域关闭","开始挑战")
                and material_cards.first_row(page,NAMES,(850,1230,1610)))


class PriceConflict(RuntimeError):
    """同页完整单价互相矛盾，或真实价格和目标要求不同。不得按临时缺字覆盖。"""


def cost(frame,page):
    """无控制器的三卡判据。缺字返回空，可信单价互相矛盾立即拒绝，三卡读全且一致才返回值。"""
    values=_card_prices(frame,page)
    return values[0] if values and all(v is not None for v in values) else None


def _card_prices(frame,page,*,first=None):
    """三卡各自取价。导航时首价还必须属于同帧第一张卡的实际前往行。"""
    if frame is None or not cards(page):
        return ()
    # 每列各自定位，不用看见一张 30 推断其余两张也是 30。
    values=[]
    for name,x,header_x in zip(NAMES,(776,1156,1536),(850,1230,1610)):
        title=locating.page_label(page,(name,),(header_x-48,304,header_x+48,343))
        dx,dy=(title.x-header_x,title.y-324) if locating.measured(title) else (0,0)
        box=position.shift((x-19,446,x+18,478),dx,dy)
        def belongs(item):
            if not position.inside(item.x,item.y,(x-19,446,x+18,478)):
                return False
            if name!=NAMES[0] or first is None:
                return True
            return bool(item.bounds and first.x-190<item.x<first.x
                        and max(item.bounds[1],first.bounds[1])<min(item.bounds[3],first.bounds[3]))
        raw=locating.price(frame,box,reference=(x-19,446,x+18,478),light_card=True,belongs=belongs)
        if raw is None:
            values.append(None)
            continue
        value=int(raw)
        if any(other is not None and other!=value for other in values):
            raise PriceConflict("日常筹备卡片的完整单价互相矛盾，未采用任何一张的报价")
        values.append(value)
    return tuple(values)


def lens(frame, page):
    """验证实战锻炼左下角的放大镜和首行卡组。仅返回查看详情的落点。"""
    if frame is None or not cards(page) or not locating.page_label(page,("阅历提升材料",),(755,344,905,379),frame=frame):
        return None
    # 金色双环的轮廓在扩展区搜索，再逐项检查内环、暗槽、外环与两侧，不能把半圆当完整图标。
    l,t,r,b=position.expand((554,428,609,483))
    blue,green,red=cv2.split(frame[t:b,l:r].astype(np.int16))
    gold=((red>150)&(green>120)&(red-blue>15)).astype(np.float32)
    y,x=np.ogrid[-27:28,-27:28]
    radius=np.hypot(x,y)
    def count(mask):
        return cv2.matchTemplate(gold,mask.astype(np.float32),cv2.TM_CCORR)
    inner=count((radius>=5)&(radius<12))
    outer=count((radius>=20)&(radius<25))
    valid=(count(radius<5)<15)&(inner>=65)&(count((radius>=13)&(radius<20))<=40)&(outer>=85)
    for side in (x<0,x>0,y<0,y>0):
        valid&=count((radius>=20)&(radius<25)&side)>=20
    if valid.any():
        scores=np.where(valid,inner+outer,0.)
        cy,cx=map(int,np.unravel_index(scores.argmax(),scores.shape))
        scores[max(0,cy-27):cy+28,max(0,cx-27):cx+28]=0
        if not scores.any():
            return vision.Label("查看实战锻炼详情",l+cx+27,t+cy+27)
    return None


def _allowed(balance, quota):
    """临按只按本帧余额试算能否入场，剩余份数仍由选阶页的两帧核对提交。"""
    # 切回和高亮特效会触发这里的重读。单帧余额只可否决这一次按下，不能永久缩掉原预算。
    return quota is None or balance is not None and quota.preview(balance)>0


def books(frame, page, *, quota=None):
    """进入第一张卡片前检查当前余额、标价和副标题，连刷时同时检查预算。"""
    if frame is None or quota is not None and quota.stage!="实战锻炼":
        return None
    balance = energy.on_page(frame, page) if quota is not None else None
    # 卡片只是导航候选，低余额的错读不能永久缩掉原额度。入场双帧核实后才提交缩额。
    if (quota is not None and (balance is None or not quota.preview(balance))
            or not locating.page_label(page,("阅历提升材料",),(755,344,905,379),frame=frame)):
        return None
    title=locating.page_label(page,(NAMES[0],),(792,302,902,344),frame=frame)
    if not title:
        return None
    button=locating.forward(frame,page,title,(872,460),owners=[t for t in page.labels if t.text in NAMES])
    if not button:
        return None
    values=_card_prices(frame,page,first=button)
    if not values or values[0] is None:
        return None
    if values[0]!=30:
        raise PriceConflict("实战锻炼完整标价与原任务单价不符，未前往")
    return button


def guidance_map(page,stage,frame=None):
    """在同名普通历练地图识别只有前往、追踪的状态。仅用于提示和安全退出，没有可点击目标。"""
    from modules.dungeon import gear, material_cards
    if (stage not in material_cards.NAMES+material_cards.METHODS or not page
            or not _map_title(page.safe(),stage)
            or page.has("确认","取消","补充","行程","领取","进入历练","快速移动","是否","放弃","购买")):
        return False
    # 亡者的谕示和行装的地图双按钮使用同一排版。两个按钮都存在才判定无法直接传送。
    return gear._passive_word(page,frame,"前往",1492) and gear._passive_word(page,frame,"追踪",1754)


def _map_title(page,stage):
    """同一地图右栏只允许出现本关。过场中另一张地图的标题不能和本关按钮拼接。"""
    from modules.dungeon import gear,material_cards
    names=(*material_cards.DESTINATIONS,"英雄的道路",*gear.NAMES)
    title=locating.page_label(page,names,(1390,30,1600,101))
    return title if title and title.text==stage else None


def teleport(page, *, stage="实战锻炼"):
    """只接受指定历练的同名地图及明确的快速移动按钮。这里不会领取或扣费。"""
    from modules.dungeon import gear, material_cards
    if stage in gear.NAMES:
        # 行装存在「前往 / 追踪」双按钮，必须单独识别锁定状态，不能按固定位置误点。
        result=gear.map_state(page,stage)
        return result.button if result else None
    if (stage not in (*material_cards.DESTINATIONS,"英雄的道路")
            or not _map_title(page.safe(),stage)
            or page.has("确认","取消","补充","行程","领取","追踪","前往","进入历练")):
        return None
    return locating.page_label(page,("快速移动",),(1480,958,1750,1025))


def entry_offer(frame,page,*,quota,stage,tier,strict=False):
    """只读本帧的关名、实选阶、按钮和连刷价签，返回按钮及余额或空。单场不读取精力。"""
    from modules.dungeon import gear, tiers, material_cards
    if (not tiers.validate(tier) or stage not in (*material_cards.NAVIGABLE,"英雄的道路",*gear.NAMES)
            or quota is not None and (quota.stage!=stage or quota.tier not in (None,tier))
            or page.safe().has("取消","确认","领取","兑换","行程")):
        return None
    state=tiers.observed(frame,page,stage,requested=tier)
    if state:
        if state.selected!=tier or tier not in state.available:
            return None
        right,button=state.right,state.button
        if stage in gear.NAMES:
            right=gear.clean_page(vision.Page((right,))).labels[0]
    else:
        # 兼容只从入口看护调用的路径。没有同帧选阶证据时原样重认，不能借缓存推定已选。
        if stage in gear.NAMES:
            page=gear.clean_page(page)
        if not tiers.stage_title(frame,page,stage):
            return None
        right=tiers.selected_title(frame,page)
        button=locating.page_label(page,("进入历练",),(1490,956,1810,1025),frame=frame)
    suffix=tiers.title(tier)
    if not right or right.text not in (stage+"·"+suffix,stage+suffix):
        return None
    if not button:
        return None
    if quota is None:
        return button,None
    # 连刷只在所选档位按计划访问余额。
    # 单价附着在入场按钮上方，右上余额是独立锚点。仅当前同关同阶的完整价格可进入。
    cost_box=position.shift((1700,916,1745,951),button.x-1670,button.y-989)
    price=locating.entry_price(frame,cost_box,(1700,916,1745,951),button=button)
    if strict and price is not None and price!="30":
        raise PriceConflict("选阶页显示的完整单价不同，未进本")
    if price!="30":
        return None
    balance=energy.entry_balance(vision.words_at(frame,*energy.ENTRY_BALANCE),frame=frame)
    return (button,balance) if balance is not None and 0<=balance<=240 else None


def entrance(frame, page, *, quota=None, stage="实战锻炼", tier=1):
    """供输入看护等调用。仅同名、同阶且符合本次保留线和剩余份数时返回入场按钮。"""
    entry=entry_offer(frame,page,quota=quota,stage=stage,tier=tier)
    return entry[0] if entry and _allowed(entry[1],quota) else None


def reward(page, frame, amount, minimum, *, quota=None):
    """校验选中行和余额，返回目标及余额。只有明确给定连刷预算才采用其保留量。"""
    page.safe()
    if quota is not None:
        if amount not in (30,60) or minimum != quota.reserve or quota.pending:
            return None
        if amount==60 and (quota.tier is None or quota.planned is None or quota.unclaimed<2):
            return None
    elif amount not in (30, 60) or not 140 <= minimum <= 240:
        return None
    return _reward_rows(page,frame,amount,minimum)


def confirmed_reward(page,frame,before,amount=30):
    """复核凭据指定的 30 或 60 点选中行及余额，不得将另一行当作确认按钮。"""
    page.safe()
    if type(amount) is not int or amount not in (30,60) or type(before) is not int or not amount<=before<=240:
        return None
    current=_reward_rows(page,frame,amount,before-amount)
    return current if current and current[1]==before and current[0].text=="领取奖励" else None


# 1920×1080 实机标定。两行价签裁掉三角和精力图案，避免悬停时 OCR 把它们当成数字。
BALANCE_BOX=offer.BALANCE_BOX
PRICES=offer.PRICES
CLAIM_BOX=offer.CLAIM_BOX
OFFER_BOXES=(BALANCE_BOX,*PRICES.values(),CLAIM_BOX)


def selected_amount(frame):
    """由同一帧的两条实价、圆点归属和实际领取控件确认份数。"""
    return offer.read(frame).selected


def same_offer(base,fresh,amount=None,*,point=None):
    """进入临按判定时重读原报价，不能以背景或局部指纹代替价格和实际落点。"""
    return amount in PRICES and offer.same_control(base,fresh,amount,point=point)


def recheck_offer(ctx,base,fresh):
    """淡入或悬停造成笔画位移时，重新核对实际两行文字、金额、余额和圆点，不降低图像相似度要求。"""
    # 这里仅验证尚未发出的原动作。选号与付费分别使用自己的预算验证，不允许临时换份数。
    if ctx.phase not in ("reward_select","reward_claim") or not ctx.paid:
        return False
    selected=selected_amount(fresh)
    if not selected or selected!=selected_amount(base):
        return False
    vision.require_frame(fresh)
    page=checked_quote(ctx,offer.read(fresh).page,fresh)
    action=ctx._watch.pending_click()
    if action is None or page.blocking_notice():
        return False
    if ctx.phase=="reward_select":
        choice=vars(ctx).get("reward_option")
        return bool(choice and same_offer(base,fresh,choice[1],point=action.point) and option(ctx,page,fresh))
    token=vars(ctx).get("_payment")
    if (not token or token is not vars(ctx).get("_reward_quote") or token.name not in receipts.PAID
            or token.owner!=ctx.ledger.owner or vars(ctx).get("_sent") is not False or token.cost!=selected):
        return False
    return bool(same_offer(base,fresh,token.cost,point=action.point)
                and confirmed_reward(page,fresh,token.before,token.cost))


def _reward_rows(page,frame,amount,minimum):
    """余额、选态、费用和真实目标来自同一张新图，不从旧票据补造控制点。"""
    current=offer.read(frame)
    if (current.conflict or current.page.has("行程","补充","不足","购买","兑换","道具","支付")
            or page.has("行程","补充","不足","购买","兑换","道具","支付")
            or current.balance is None or current.balance-amount<minimum):
        return None
    button=current.button(amount)
    return (button,current.balance) if button else None


def option(ctx,page,frame):
    """只允许根据当前任务的剩余份数切换到对应行，不涉及确认消费。"""
    from modules.dungeon.repeat.quota import Quota
    choice=vars(ctx).get("reward_option")
    if not choice or vars(ctx).get("paid") is not True or vars(ctx).get("_payment") is not None:
        return None
    quota,amount,balance=choice
    if not isinstance(quota,Quota) or quota.preview_price(balance)!=amount:
        return None
    current=reward(page,frame,amount,quota.reserve,quota=quota)
    if current and current[1]==balance and current[0].text!="领取奖励":
        return current[0]
    return None


def wait_offer(ctx):
    """按 F 后只轮询两个价签、领取按钮和右上余额。首次明确识别后直接交给领取步骤。"""
    appearing=time.monotonic()+.84
    def opening(frame):
        """弹框首图可只有领取奖励标题，按图像到达时间判断展开期，避免识字耗时触发误报。"""
        return bool(frame is ctx._frame and ctx.last_frame and ctx.last_frame<appearing)
    def probe(frame):
        panel=offer.read(frame)
        if (not panel.rows and not panel.conflict and opening(frame)
                and not panel.page.blocking_notice() and not panel.page.has("补充","不足","购买","兑换","支付")):
            return None
        _check_quote(ctx,panel.page,frame)
        if not panel.selected or panel.balance is None:
            return None
        # F 已送达也要辨别实际后继。报价尚在显现时只重读，不把遮挡下的双行认作成功打开。
        if _quote_page(panel.page,panel).blocking_notice():
            incidents.signal(ctx,"blocked",frame=frame,blocked_notice=True,expected="领取")
            return None
        return frame,panel.page

    ctx.wait(.26)
    panel=reading.confirmed(ctx,probe,waiting=opening)
    if panel:
        ctx._reward_panel=panel
        return
    incidents.signal(ctx,"timeout")
    raise RuntimeError("未看到奖励选项，未重复按 F")


def _check_quote(ctx,page,frame):
    """完整的风险提示和明确的异价直接拒绝，残缺的价签留给只读补帧。"""
    if page.safe().has("行程","补充","不足","购买","兑换","道具","支付"):
        incidents.signal(ctx,"wrong_view",frame=frame)
        raise RuntimeError("奖励页显示不足或其他付费操作，未领取")
    current=offer.read(frame)
    if current.conflict:
        incidents.signal(ctx,"wrong_view",frame=frame,no_conflict=False,expected="领取")
        raise PriceConflict("奖励标价、倍数或余额读数冲突，未领取")
    missing=("单份和双份价签未完整配对" if not current.rows else "领取控件未定位" if not current.claim
             else "余额或分母未核实" if current.balance is None else "单选圆点正在变化或不唯一"
             if current.selected is None else None)
    reading.evidence(ctx,frame,"领取",CLAIM_BOX,target=current.claim,missing=missing,
                     quote_read=bool(current.rows),checked=current.selected is not None,
                     target_valid=bool(current.claim),matches=len(current.rows),expected_marks=2)


def _stable_offer(ctx,quota,minimum,*,switched=None,renew=False,deadline=None,selected_frame=None):
    """每轮只认同屏两行报价和相邻帧相同的余额、选中行。切换后只接受指定行。"""
    panel=vars(ctx).get("_reward_panel") if switched is None else None
    ctx._reward_panel=None
    initial=panel[0] if panel and panel[0] is ctx._frame and ctx.frame_epoch==ctx.focus_epoch else None
    if switched is not None and not renew and selected_frame is ctx._frame and ctx.frame_epoch==ctx.focus_epoch:
        initial=selected_frame
    def probe(frame):
        current=offer.read(frame)
        page=current.page
        _check_quote(ctx,page,frame)
        selected=current.selected
        if selected is None:
            return None
        if quota is not None and quota.pending:
            incidents.signal(ctx,"receipt",frame=frame,pending=True)
            raise RuntimeError("本行尚有待核记录，未领取")
        # 完整的余额不足属于预算保护，不能等到自然恢复后改变本次决定。
        if current.balance is not None and current.balance<minimum+(switched or 30):
            incidents.signal(ctx,"blocked",frame=frame)
            raise RuntimeError("当前余额不足以保留本行底线，未领取")
        if renew and selected!=switched:
            incidents.signal(ctx,"receipt",frame=frame,selected=selected//30,wanted=switched//30)
            raise RuntimeError("平移后奖励选中行与原意图不同，未重选或提交")
        if current.balance is None:
            return None
        if _quote_page(page,current).blocking_notice():
            incidents.signal(ctx,"blocked",frame=frame,blocked_notice=True)
            return None
        if switched is not None and selected!=switched:
            return None
        result=reward(page,frame,selected if renew else 30,minimum,quota=quota)
        if result and (not renew or result[0].text=="领取奖励" and locating.measured(result[0])):
            return result[1],selected,frame,page,result
        return None

    found=reading.confirmed(ctx,probe,initial=initial,same=lambda a,b:a[:2]==b[:2],pause=.055,deadline=deadline)
    if not found:
        incidents.signal(ctx,"wrong_view")
        raise RuntimeError("没有读到已选中的有效奖励，未领取")
    balance,selected,frame,page,result=found
    amount=30
    if quota is not None and vars(ctx).get("paid") is True:
        amount=quota.preview_price(balance) if renew else quota.price(balance)
    if not amount or switched is not None and switched!=amount:
        incidents.signal(ctx,"unstable",frame=frame)
        raise RuntimeError("本行可领份数不符，未改领其他份数")
    if amount==60:
        result=reward(page,frame,amount,minimum,quota=quota)
    if not result or switched is not None and result[0].text!="领取奖励":
        incidents.signal(ctx,"wrong_view",frame=frame)
        raise RuntimeError("未核实预算对应的奖励行，未领取")
    ctx._reward_panel=(frame,page)
    return result,amount


def _instruction(page):
    """精确匹配完整说明。只有同一实测行或连续换行的两段原文可合并，单独的确认句没有豁免。"""
    head="可消耗精力领取对应奖励"
    tail="请确认是否领取"
    names=(*offer.INSTRUCTIONS,head,head+"，",head+",",tail,"，"+tail,","+tail)
    hits=[t for t in page.labels if t.text in names and position.inside(t.x,t.y,offer.INSTRUCTION_BOX)]
    if not hits or any(not locating.measured(t) or t.confidence<.65 for t in hits):
        return ()
    if len(hits)==1:
        return tuple(hits) if hits[0].text in offer.INSTRUCTIONS else ()
    if len(hits)!=2:
        return ()
    first,last=sorted(hits,key=lambda t:t.text.lstrip("，,")==tail)
    if first.text+last.text not in offer.INSTRUCTIONS:
        return ()
    l,t,r,b=first.bounds
    x,y,u,v=last.bounds
    height=max(b-t,v-y)
    # OCR 留白可能让相邻框略交叠。内容必须精确拼合、顺序明确，不能跨过另一行或拼接两个确认层。
    inline=max(t,y)<min(b,v) and l<x and r<u and -height/4<=x-r<=height
    wrapped=t<y and b<v and -height/4<=y-b<=height and max(l,x)<min(r,u)
    return (first,last) if inline or wrapped else ()


def _retiring_instruction(page,frame,token):
    """已发原价签只剩第二行时，须仍有原份数、完整两行及领取控件。只用于等退场。"""
    tail=locating.unique(page,("请确认是否领取","，请确认是否领取",",请确认是否领取"),offer.INSTRUCTION_BOX)
    if not locating.measured(tail):
        return ()
    panel=offer.read(frame)
    if (panel.conflict or not panel.rows or not panel.claim or panel.selected!=token.cost
            or tail.bounds[3]>=panel.rows[0].bounds[1]
            or panel.balance is None or panel.balance!=token.before
            and not energy.reconcile(token.before,panel.balance,token.cost)):
        return ()
    return (tail,)


def _quote_page(page,panel):
    """只排除同一实价、选态、按钮上方的完整专用说明，保留本帧其他所有提示。"""
    tip=_instruction(page)
    if (tip and panel.claim and panel.rows and panel.selected in PRICES and panel.balance is not None
            and not panel.conflict and max(t.y for t in tip)<panel.rows[0].y<panel.rows[1].y<panel.claim.y):
        return page.without_controls(*tip)
    return page


def checked_quote(ctx,page,frame):
    """只在当前专用报价页已核准正文、实价、选中行及领取按钮时排除原提示，其他遮挡不动。"""
    if ctx.phase not in ("reward_select","reward_claim"):
        return page
    return _quote_page(page,offer.read(frame))



def result_page(frame,*,expanded=False):
    """从当前画面读取历练成功标题及左右按钮。扩大范围时同时检查中部提示，不扫描整张画面。"""
    from modules.session.navigation import field
    if not expanded:
        return locating.regions(frame,*field.RESULT_BOXES)
    # 保留原中屏遮挡检查。淡出中的原报价说明也要取全，否则残句会被当成另一层确认。
    # 标题的扩展区会截到这一行的后半句，须合为同一取景，不能按残句豁免。
    left,top,right,bottom=offer.panel_area(*field.RESULT_BOXES)
    l,t,r,b=position.expand((550,335,1370,752))
    return vision.sections(frame,((min(l,left),min(t,top),max(r,right),max(b,bottom)),)).safe()


def _quote_visible(page):
    """剩余一行原价或半段正文只否决成功页，不能据此豁免确认层或恢复旧报价。"""
    return any((position.inside(t.x,t.y,offer.ROWS_BOX) and offer.ROW.fullmatch(t.text))
               or (position.inside(t.x,t.y,offer.INSTRUCTION_BOX) and "可消耗精力领取对应奖励" in t.text)
               for t in page.labels)


def result_button(frame,page,phase,*,receipt=False):
    """按成功页实测文字绑定退出和再战，只有相应一侧的完整唯一按钮可以发出。"""
    from modules.session.navigation import field
    # 已核账后的普通退出只看同帧实测原文。签发收费回执和再战仍须走各自的严格判据。
    exit_only=phase=="book_exit" and not receipt
    title=locating.page_label if exit_only else locating.unique
    if (phase not in field.RESULT_POINTS or not title(page.safe(),("历练成功",),(800,188,1120,270))
            or page.blocking_notice() or _quote_visible(page)
            or page.has("确认","取消","领取奖励","放弃奖励","点击空白区域关闭")):
        return None
    return _visible_result_button(frame,page,phase,exit_only)


def _visible_result_button(frame,page,phase,exit_only):
    """仅供本页标题、原价窗退场和遮挡已排除的两处调用，定位实际按钮。"""
    from modules.session.navigation import field
    label=field.RESULT_POINTS[phase]
    box=field.RESULT_BOXES[1 if phase=="book_exit" else 2]
    button=(locating.page_label(page,(label.text,),box,frame=frame) if exit_only
            else locating.target(frame,page,(label.text,),box))
    if button:
        click_result.verify_result_point(phase,button,frame)
    return button


def _submit(ctx,token,quota,amount,balance):
    """重新定位只核实同一张未登记报价，不能再切换奖励行或创建新票。"""
    if not isinstance(token,receipts.Ticket) or token.name!=("repeat" if quota is not None else "single"):
        incidents.signal(ctx,"receipt",frame=ctx._frame)
        raise RuntimeError("未取得本次领取原票，未提交")
    def locate(frame):
        panel=offer.read(frame)
        _check_quote(ctx,panel.page,frame)
        if (token.before!=balance or token.cost!=amount or panel.selected is not None and panel.selected!=amount
                or panel.balance is not None and panel.balance!=balance
                or quota is not None and (not quota.matches(balance,amount) or vars(ctx).get("cost_token") is not token
                    or vars(ctx).get("last_dungeon")!=(quota.stage,quota.tier) or not vars(ctx).get("_reward_opened"))):
            incidents.signal(ctx,"receipt",frame=frame)
            raise RuntimeError("原副本、份数或余额已变，未提交领取")
        proof=confirmed_reward(panel.page,frame,balance,amount)
        if proof and not checked_quote(ctx,panel.page,frame).blocking_notice():
            ctx._reward_panel=(frame,panel.page)
            return proof[0]
        return None
    click_result.issue(ctx,locate,ticket=token)



@contextmanager
def quote_budget(ctx,shared=None):
    """同一次报价的初读、核号与平移复读共用公共计数，不能从核号异常另起五轮。"""
    outer=vars(ctx).get("_read_budget")
    if shared is not None and outer is not None and outer is not shared:
        raise RuntimeError("报价补读额度已被替换，未继续")
    budget=outer if outer is not None else shared if shared is not None else [0]
    ctx._read_budget=budget
    try:
        yield budget
    finally:
        if vars(ctx).get("_read_budget") is budget:
            ctx._read_budget=outer


def begin_quote(ctx,name,proof,reread):
    """proof 为实读余额、费用或增量、业务证据。只有 begin 明确报告未出票的平移才可重取证。"""
    state=vars(ctx)
    scope=receipts._QuoteScope.capture(ctx) if state.get("paid") is True else None
    previous_click=state.get("_last_click")
    deadline,actions=ctx.end,ctx.actions
    session=state.get("energy_session")
    plan=getattr(session,"plan",None)
    def intent():
        return (state.get("last_dungeon"),state.get("party_stage"),state.get("_reward_opened"),
                state.get("stabilizers_used",0),state.get("claim_attempted"),
                getattr(session,"completed",None),getattr(session,"reserve",None),
                getattr(session,"held",None),getattr(session,"skipped",None),getattr(session,"allocated",None))
    original=intent()
    def valid():
        ctx.check()
        return bool(scope and scope.budget is not None and scope.budget is state.get("_read_budget")
                    and scope.phase==ctx.phase and scope.unissued(ctx,name=name) and state.get("cost_token") is None
                    and state.get("_again") is None and state.get("reward_option") is None
                    and state.get("_last_click") is previous_click
                    and not (previous_click and (previous_click.uncertain or previous_click.requested))
                    and all(state.get(k) is None for k in
                            ("_reward_result","_quote_scope","_daily_stock","_repeat_refill","_refill_review"))
                    and session.plan is plan and intent()==original and ctx.actions==actions
                    and time.monotonic()<min(deadline,ctx.end))
    # 只有专用异常分支可以返回循环，且须先消耗同一笔公共重读额度。成功或其他异常立即离开。
    while True:
        before,amount,_=proof
        game,epoch=ctx.game,ctx.focus_epoch
        try:
            ticket=receipts.begin(ctx,name,before,amount=None if amount==30 and name!="refill" else amount)
        except receipts.QuoteMoved as error:
            if (not valid() or ctx.game is game or ctx.focus_epoch==epoch
                    or not ctx.same_read_scope(game,epoch)):
                raise
            incidents.signal(ctx,"motion",frame=ctx._frame,error=error,sent_count=0,
                             attempt=scope.budget[0]+1,limit=retrying.MAX_RETRIES)
            if name!="refill":
                ctx._reward_panel=None
            if not 0<=scope.budget[0]<retrying.MAX_RETRIES:
                raise
            if not retrying.wait_retry(ctx,scope.budget[0]+1,deadline=deadline,report=False) or not valid():
                raise
            proof=reread(deadline)
            observed=ctx._frame
            if (not valid() or ctx.frame_epoch!=ctx.focus_epoch or observed is None or observed is not ctx._frame
                    or not ctx.same_window_after_shift(game,epoch)):
                raise
            continue
        return ticket,proof


def _prepare_claim(ctx,quota,minimum):
    """原份数只作为目标。重新核号前必须重新识别两行、选态、余额和领取键，不能自动切行。"""
    record_reward(ctx,"rw_price")
    result,amount=_stable_offer(ctx,quota,minimum)
    if result[0].text!="领取奖励":
        if quota is None or vars(ctx).get("paid") is not True or quota.tier is None:
            incidents.signal(ctx,"wrong_view")
            raise RuntimeError("未选中单份奖励，请手动选 ×1。未点击")
        ctx.phase="reward_select"
        # 份数只影响报价。旧份数、余额、原控件和计划均相同时才允许重选，确认领取另行提交。
        initial=(quota,amount,result[1])
        previous_amount=selected_amount(ctx._frame)
        original_game,original_epoch=ctx.game,ctx.focus_epoch

        # 只接受原通道初次选行前的有效历史价签，费用凭据不参与补点。
        def same_row(image):
            if previous_amount not in PRICES or previous_amount==amount or not vision.clear_frame(image) or selected_amount(image)!=previous_amount:
                return False
            page=checked_quote(ctx,offer.read(image).page,image)
            if (not page or page.blocking_notice() or page.has("购买","是否","取消","补充")
                    or not ctx.same_window_after_shift(original_game,original_epoch)
                    or vars(ctx).get("_reward_quote") is not None
                    or quota.pending or ctx.run_record.pending or ctx.ledger.pending()
                    or vars(ctx).get("_reward_opened") is not True
                    or vars(ctx).get("last_dungeon")!=(quota.stage,quota.tier)):
                return None
            target=option(ctx,page,image)
            return target if locating.measured(target) and target.text==result[0].text else None

        with click_result.outcome(ctx) as outcome:
            ctx.reward_option=initial
            try:
                def locate(image):
                    target=same_row(image)
                    if target:
                        ctx._reward_panel=(image,offer.read(image).page)
                    return target
                click_result.issue(ctx,locate,initial=ctx._frame)
                selected_frame=None
                def arrived(image):
                    nonlocal selected_frame
                    if not vision.clear_frame(image):
                        return False
                    panel=offer.read(image)
                    if panel.conflict:
                        _check_quote(ctx,panel.page,image)
                    if panel.selected==amount:
                        selected_frame=image
                        return True
                    return False
                retry=click_result.retry_target(ctx,"select",same_row,arrived=arrived)
                if retry:
                    fresh,target=retry
                    ctx._reward_panel=(fresh,offer.read(fresh).page)
                    ctx.click(target.x,target.y)
                ctx.log(f"切换为 {amount//30} 份奖励，等待选中")
            finally:
                ctx.reward_option=None
            # 仅切行后新图可作首帧。原报价和未发重定位帧都不能证明切行成功。
            result,amount=_stable_offer(ctx,quota,minimum,switched=amount,selected_frame=selected_frame)
            if result[0].text!="领取奖励" or result[1]!=initial[2] or amount!=initial[1]:
                outcome.fail(ctx._frame)
                raise RuntimeError("报价、余额或已选份数变化，未提交领取")
            outcome.confirm(ctx._frame)
    observed,game,epoch,sent=ctx._frame,ctx.game,ctx.frame_epoch,ctx.delivered
    ctx.check()
    ctx.phase="reward_claim"
    def quota_state():
        if quota is None:
            return None
        return (quota.stage,quota.tier,quota.limit,quota.reserve,quota.planned,
                quota.unclaimed,quota.completed,quota.pending)
    original=quota_state()
    def reread(deadline):
        if quota_state()!=original:
            incidents.signal(ctx,"receipt",frame=ctx._frame)
            raise RuntimeError("本关、本档或余量已变化，未重取报价")
        fresh,actual=_stable_offer(ctx,quota,minimum,switched=amount,renew=True,deadline=deadline)
        if (quota_state()!=original or actual!=amount or fresh[0].text!="领取奖励"
                or not locating.measured(fresh[0]) or selected_amount(ctx._frame)!=actual):
            incidents.signal(ctx,"receipt",frame=ctx._frame)
            raise RuntimeError("未核实原关原行的最新实价和实读份数，未提交")
        return fresh[1],actual,fresh
    proof=(result[1],amount,result)
    # 最后一次读价和 begin 之间也可能恰遇移窗。此时没有临时票，只能恢复原行而不能借旧读数签发。
    if observed is not ctx._frame or ctx.focus_epoch!=epoch:
        incidents.signal(ctx,"motion",frame=observed,sent_count=0)
        if (not reading.relocated(ctx,game,epoch) or ctx.delivered!=sent
                or not retrying.wait_retry(ctx,1,deadline=ctx.end,report=False)):
            raise RuntimeError("领取报价前原窗或判定图已变化，未签发旧报价")
        proof=reread(ctx.end)
        if ctx.delivered!=sent or not ctx.same_window_after_shift(game,epoch):
            raise RuntimeError("重新读价期间原窗口或送达顺序改变，未报价")
    token,(_,actual,fresh)=begin_quote(ctx,"repeat" if quota is not None else "single",proof,reread)
    return token,fresh,actual


def withdraw_quote(ctx,ticket,prior,error,*,quota=None):
    """只撤回这一次尚未登记、未交系统的原报价。已登记、尝试状态不明或身份变化不能走这里。"""
    state=vars(ctx)
    action=state.get("_last_click")
    scope=state.get("_quote_scope")
    registered=state.get("_registered_charge")
    incidents.signal(ctx,"motion",frame=error.frame,error=error,quote_read=False)
    ctx.check()
    # 刷新旧图或业务初读时可能尚未创建本次按键。创建后必须由看护和公共点击层同时证明未尝试。
    if (not isinstance(scope,receipts._QuoteScope) or not isinstance(ticket,receipts.Ticket)
            or ticket.name not in ("refill","repeat","single") or scope.phase!=ctx.phase
            or scope.epoch!=state.get("_quote_epoch") or scope.budget is None
            or scope.budget is not state.get("_read_budget") or type(scope.sent_state) is not bool
            or state.get("_sent") is not False or not scope.unissued(ctx,ticket)
            or registered and registered[0] is ticket or action is not state.get("_last_click")
            or action is not prior and not (clicks.unsent(ctx,action) and scope.watch.unreserved_payment())
            or action and (action.uncertain or action.requested)
            or state.get("cost_token") is not (ticket if quota is not None else None)
            or (ticket.name=="repeat")!=(quota is not None)):
        incidents.signal(ctx,"receipt",frame=error.frame,pending=True)
        raise RuntimeError("原报价、送达或登记状态不确定，保留原票，未重复操作") from error
    receipts.check_day(ctx,ticket)
    scope.watch.discard()
    if (state.get("_quote_scope") is not scope or state.get("_last_click") is not action
            or scope.phase!=ctx.phase or not scope.unissued(ctx,ticket)):
        incidents.signal(ctx,"receipt",frame=error.frame,pending=True)
        raise RuntimeError("撤销落点期间原报价或送达状态已变，保留原票") from error
    if quota is not None:
        quota.withdraw_unissued(ticket.before,ticket.cost)
        ctx.cost_token=None
    ctx._reward_quote=ctx._payment=ctx._quote_scope=ctx._quote_epoch=None
    ctx._sent=scope.sent_state
    return scope


def _send_claim(ctx,quota,minimum):
    """报价与临按共用同一次重读额度。平移只撤回未发票，再认同关同档原份数，不切行。"""
    deadline=ctx.end
    token,result,amount=_prepare_claim(ctx,quota,minimum)
    def intent():
        return (ctx.task_id,ctx.phase,ctx.delivered,vars(ctx).get("last_dungeon"),vars(ctx).get("party_stage"),
                vars(ctx).get("_reward_opened"),ctx.claim_attempted,
                (quota.stage,quota.tier,quota.limit,quota.reserve,quota.planned,
                 quota.completed,quota.unclaimed) if quota is not None else None)
    original=intent()
    while True:
        if quota is not None:
            quota.begin(result[1],amount)
            ctx.cost_token=token
        prior=vars(ctx).get("_last_click")
        record_reward(ctx,"rw_submit")
        try:
            if vars(ctx).get("paid") is True:
                _submit(ctx,token,quota,amount,result[1])
            else:
                ctx.click(result[0].x,result[0].y)
            panel=vars(ctx).get("_reward_panel")
            # 仅记录本次送达前确有完整说明。旧图和旧点均不得拿到成功页使用。
            return token,result,amount,bool(panel and _instruction(panel[1]))
        except click_result.Requote as error:
            if intent()!=original or ctx.phase!="reward_claim":
                raise
            scope=withdraw_quote(ctx,token,prior,error,quota=quota)
        finally:
            ctx._reward_panel=None
        if not retrying.wait_retry(ctx,scope.budget[0]+1,deadline=deadline,report=False):
            raise RuntimeError("本次报价补读已到上限，未发送领取")
        def reread(until):
            fresh,actual=_stable_offer(ctx,quota,minimum,switched=amount,renew=True,deadline=min(until,deadline))
            if (intent()!=original or actual!=amount or not ctx.same_window_after_shift(scope.game,scope.epoch)
                    or ctx.energy_session is not scope.session or ctx.ledger is not scope.ledger
                    or scope.owner!=ctx.energy_session.key or scope.owner!=ctx.ledger.owner):
                incidents.signal(ctx,"receipt",frame=ctx._frame)
                raise RuntimeError("重新读价时原关、份数或账号变化，未提交")
            return fresh[1],actual,fresh
        token,(_,_,result)=begin_quote(ctx,token.name,reread(deadline),reread)


@dataclass(eq=False,repr=False)
class _Settlement:
    """仅在原票的同步 finish 调用内有效。每次换代只能从上一次已核对的成功页继续。"""
    owner:object
    ticket:receipts.Ticket
    after:int|None
    action:object
    delivery:tuple
    dungeon:object
    budget:list
    deadline:float
    result:tuple


_SETTLING=ContextVar("dungeon_settling",default=None)


def refresh_result(ctx,token,after,old):
    """由公共结账在写事务前调用。只重取本次成功页，返回新帧后仍须由公共层独立核号。"""
    game,epoch,phase,sent,action,source=old
    state=vars(ctx)
    scope=_SETTLING.get()

    def bound():
        return (scope is not None and scope.owner is ctx and scope.ticket is token and scope.after==after
                and scope.result is state.get("_reward_result") and scope.result[0] is source
                and scope.action is action is state.get("_last_click") and action.finished
                and scope.delivery is state.get("_reward_delivery") and scope.dungeon==state.get("last_dungeon")
                and scope.budget is state.get("_read_budget") and phase==ctx.phase=="reward_claim"
                and sent==ctx.delivered and ctx.same_read_scope(game,epoch)
                and state.get("_payment") is token and state.get("_reward_success") is token
                and ctx.energy_session._pending_ticket is token and not ctx.energy_session.book._observing
                and not ctx._committing and not ctx._watch.held.active)

    if ctx.game is game or ctx.focus_epoch==epoch or not bound():
        incidents.signal(ctx,"receipt",frame=source,pending=True)
        raise RuntimeError("未核实本次原票、成功页或同窗平移，保留待核")
    incidents.signal(ctx,"motion",frame=source,pending=True,sent_count=1,expected="结算")
    seen_balance=False

    def probe(frame):
        nonlocal seen_balance
        if not bound() or not receipts._payment_current(ctx,token,frame) or not receipts.same_delivery(ctx,token):
            if ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
                # confirmed 会核实换代原因，旧图不能提供本轮的任何余额证据。
                return None
            raise RuntimeError("成功页复读期间原票、原号或送达已变，保留待核")
        page=result_page(frame,expanded=True)
        if ctx.frame_epoch!=ctx.focus_epoch:
            return None
        tip=_instruction(page)
        checked=page.without_controls(*tip) if tip else page
        if checked.blocking_notice():
            raise RuntimeError("历练回执出现其他询问，保留待核")
        if tip:
            # 只等原说明退场，不用它的领前值核账，也不在此页执行任何输入。
            return None
        button=result_button(frame,page,"book_exit",receipt=True)
        if not button:
            incidents.signal(ctx,"read",frame=frame,pending=True,expected="结算",target_valid=False)
            return None
        value,conflict,present=offer.result_balance(frame)
        if ctx.frame_epoch!=ctx.focus_epoch:
            return None
        # 旧值可能尚未更新。原本有实读（含零）绝不降成估算，原本无余额也不能改签实读。
        if conflict or value is not None and value!=token.before and value!=after:
            raise RuntimeError("平移后成功页实读与本笔回执矛盾，保留待核")
        seen_balance=seen_balance or present
        if value!=after or value is None and seen_balance:
            reading.evidence(ctx,frame,"结算",BALANCE_BOX,pending=True,wallet_read=False,
                             missing="成功页余额尚未更新、读数不全或与原回执类型不符")
            return None
        if not page.has(button.text):
            page=vision.Page((*page.labels,button))
        return frame,page

    # failed 使本轮从第一次补读起计数。核号期间再次平移也沿用原时限和同一份剩余额度。
    fresh=reading.confirmed(ctx,probe,code="receipt",failed=True,pause=.095,
                            same=lambda a,b:a[0] is not b[0],deadline=min(scope.deadline,ctx.end))
    if (not fresh or fresh[0] is source or not bound() or not receipts._payment_current(ctx,token,fresh[0])
            or not receipts.same_delivery(ctx,token)):
        incidents.signal(ctx,"receipt",frame=ctx._frame,pending=True)
        raise RuntimeError("平移后未核清本场成功页与原回执，保留待核")
    receipts.check_day(ctx,token)
    ctx._reward_result=scope.result=fresh
    return fresh[0]


def finish_claim(ctx,token,after,*,settle_plan=False,receipt_budget=None):
    """只提交一次原票，只返回本次同步结账验过的成功页，不能取外部替换的缓存。"""
    state=vars(ctx)
    source=state.get("_reward_result")
    action=state.get("_last_click")
    delivery=state.get("_reward_delivery")
    outer=state.get("_read_budget")
    if (not isinstance(token,receipts.Ticket) or not token.owner or token.name!=("repeat" if settle_plan else "single")
            or not source or source[0] is not ctx._frame or not action or not action.finished
            or not delivery or delivery[0] is not token or state.get("_reward_success") is not token
            or state.get("_payment") is not token
            or after is not None and not energy.reconcile(token.before,after,token.cost)
            or receipt_budget is None and outer is None
            or receipt_budget is not None and outer is not None and receipt_budget is not outer):
        incidents.signal(ctx,"receipt",frame=source[0] if source else ctx._frame,pending=True)
        raise RuntimeError("原票、成功页、送达或补读额度未核实，保留待核")
    # 不先 check，避免清掉原帧。由 finish 在核窗前保存该帧代次，复读后再核号。
    with quote_budget(ctx,receipt_budget) as budget:
        scope=_Settlement(ctx,token,after,action,delivery,state.get("last_dungeon"),budget,ctx.end,source)
        binding=_SETTLING.set(scope)
        try:
            if after is None:
                receipts.finish(ctx,token,settle_plan=settle_plan)
            else:
                receipts.finish(ctx,token,after,settle_plan=settle_plan)
            return scope.result
        finally:
            _SETTLING.reset(binding)


def single(ctx, *, quota=None, receipt_budget=None):
    """只提交一次领取。正式连刷返回领后独立实读或 None，单份任务返回说明。"""
    minimum = 140 if quota is None else quota.reserve
    if quota is not None and vars(ctx).get("paid") is True and (
            not quota.tier or vars(ctx).get("last_dungeon")!=(quota.stage,quota.tier)
            or vars(ctx).get("_reward_opened") is not True):
        incidents.signal(ctx,"wrong_view")
        raise RuntimeError("未确认本场奖励来自原副本和实选档位，未领取")
    with click_result.outcome(ctx,"receipt") as outcome:
        with quote_budget(ctx):
            token,result,amount,had_instruction=_send_claim(ctx,quota,minimum)
        if vars(ctx).get("_reward_quote") is not None:
            outcome.fail(frame=ctx._frame)
            record_reward(ctx,"rw_unsent")
            raise RuntimeError("未发出领奖按键，未扣减计划")
        if vars(ctx).get("paid") is True and (not isinstance(token,receipts.Ticket)
                or vars(ctx).get("_payment") is not token or vars(ctx).get("_sent") is not True
                or token.owner!=ctx.ledger.owner or token.owner!=ctx.energy_session.key):
            outcome.fail()
            raise RuntimeError("领奖已提交但本次凭据或账号不符，保留收据，不重发")
        record_reward(ctx,"rw_sent")
        from modules.management.resources import energy_clock
        # Session.read 在写待核前核对实际送达。若期间发生纯平移，由其在原窗取新帧，不另开一轮。
        # 本模块在成功页仍须再核同一票和连续的两帧回执。
        energy_clock.observe(ctx,result[1],pending=True)
        ctx.log(f"已按下{'双份' if amount==60 else '单份'}领取，精力 {result[1]}/240，预计领取后 {result[1]-amount}/240")
        # 只观察本次左键的结果，不再调用选行或报价。标题和退出按钮须在同一前台连续两帧都成立。
        ctx._reward_result=None
        paid=vars(ctx).get("paid") is True
        paid_repeat=paid and quota is not None
        claim=vars(ctx).get("_last_click")
        def delivered():
            """核实同一已发原票。读号或成功页标题均不能替代该次左键的送达。"""
            return (claim is not None and vars(ctx).get("_last_click") is claim
                    and receipts.same_delivery(ctx,token) and ctx.phase=="reward_claim"
                    and token.name==("repeat" if paid_repeat else "single")
                    and ctx.claim_attempted and token.before==result[1] and token.cost==amount
                    and ctx.energy_session._pending_ticket is token and token.stamp in ctx.run_record.pending
                    and any(t is token for t in ctx.ledger.pending())
                    and (not paid_repeat or vars(ctx).get("cost_token") is token))

        # 实机领后原场光圈会短暂重现，随后显示成功页。已发期间只读回执。
        settling_until=(getattr(claim,"sent_at",None) or time.monotonic())+1.65
        seen_success=seen_balance=checked_missing=False
        deducted_epoch=None
        fading=None
        def received(frame):
            nonlocal seen_success,seen_balance,checked_missing,deducted_epoch,fading
            fading=None
            # 过场按本帧进入识别的时间判断，避免识字耗时让原帧越过送达后的观察期限。
            observed_at=time.monotonic()
            page=result_page(frame,expanded=True)
            ctx.check()
            if frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
                return None
            old=_instruction(page)
            if not old and had_instruction and paid and page.blocking_notice() and delivered():
                old=_retiring_instruction(page,frame,token)
            checked=page
            if old and ctx.phase=="reward_claim":
                # 原按钮可先于说明淡出。送达证明仅允许等原说明退场，不允许操作或核销这张图。
                if paid and delivered():
                    checked=page.without_controls(*old)
                    fading=frame
                elif not paid:
                    panel=offer.read(frame)
                    if panel.selected==amount and panel.balance==result[1]:
                        checked=_quote_page(page,panel)
            ctx.check()
            # 识字期间同窗平移会清空旧帧。交还 confirmed 核对原任务、同号及原票，
            # 在本轮剩余额度内重取相邻两帧，不能先把缺少新帧误判成送达凭据丢失。
            if frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
                return None
            if checked.blocking_notice():
                outcome.fail(frame=frame)
                record_reward(ctx,"rw_notice")
                raise RuntimeError("历练结算出现其他提示，保留本次收据，不重发领取")
            if checked.has("确认","取消","点击空白区域关闭"):
                return None
            # 说明、领取键与成功标题可能分帧退场。只能观察已送达原票的扣差，
            # 遗留控件本身永远不能签回执，也不能用它授权下一次输入。
            retiring=bool(old or _quote_visible(page) or checked.has("领取奖励","放弃奖励"))
            if (retiring and paid and delivered()
                    and locating.measured(locating.unique(checked,("领取奖励",),CLAIM_BOX))):
                fading=frame
            # 标题可能先于退出按钮出现。仅同票、同代、实测成功标题可保留扣差依据。
            # 原说明未退或按钮未到时不能签发成功页，更不能把暂存金额带到下一帧。
            # result_page 已排除安全提示，上面已检查本帧的退场和遮挡，不对同一页再查一遍。
            title=locating.unique(checked,("历练成功",),(800,188,1120,270)) if paid else None
            button=None
            if not retiring:
                if not paid:
                    button=result_button(frame,page,"book_exit")
                elif title:
                    button=_visible_result_button(frame,page,"book_exit",False)
            if not button and not (paid and locating.measured(title)):
                # 已获得、成功标题与尚未消失的原报价优先按原单读后继。只有未定页才需要轮廓提示。
                if (paid and observed_at<settling_until and not seen_success and delivered()
                        and not checked.has("购买","补充","支付","重试","失败")):
                    fading=frame
                    return None
                if not retiring and not checked_missing and not page.has("历练成功"):
                    from modules.recovery import overlay
                    checked_missing=True
                    overlay.diagnose(ctx,frame,"确认收据",page=page)
                return None
            first_title=not seen_success
            seen_success=True
            after=None
            if paid:
                if not delivered():
                    ctx.check()
                    if frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
                        return None
                    outcome.fail(frame=frame)
                    raise RuntimeError("成功页与本次领取窗口、代次或原票不符，保留待核记录")
                observed_epoch=ctx.frame_epoch
                after,conflict,present=offer.result_balance(frame)
                if frame is not ctx._frame or observed_epoch!=ctx.focus_epoch:
                    return None
                # 残字和仍未更新的旧值均不结算。只有原票在本代成功页实读过正确扣差，
                # 才可在余额完全退场后重新收齐两张无余额成功页，仅记 received，不复用旧金额。
                # 仍在淡出的原报价本就显示领前值，不把它误算作成功页曾经显示过余额。
                # 退出已出现后的残字和领前值仍然否决，先出现的真实扣差始终绑定本代次。
                if deducted_epoch is not None and deducted_epoch!=observed_epoch:
                    # confirmed 已核实同号原票及纯平移。旧代已读清的扣差既不能给新代结账，
                    # 也不该当成新代的残字。此前只有未读全的余额时仍保留待核约束。
                    seen_balance=False
                    deducted_epoch=None
                seen_balance=seen_balance or bool(button and present)
                if conflict or after is not None and after!=token.before and not energy.reconcile(token.before,after,token.cost):
                    outcome.fail(frame=frame)
                    raise RuntimeError("领后实读精力与本笔费用矛盾，保留待核记录")
                if after is not None and after!=token.before:
                    deducted_epoch=observed_epoch
                    seen_balance=True
                elif after==token.before and not retiring:
                    deducted_epoch=None
                if not button:
                    # 先出现「历练成功」，随后奖励和出口才淡入。只把首次半页交给原过场观察，
                    # 原票尚未核销，读到真实矛盾或下一帧仍缺按钮时继续用原纠错与收据流程。
                    if (deducted_epoch==observed_epoch and after is not None
                            or first_title and not retiring and not present and after is None
                            and not checked.has("退出历练","再来一次","重试","失败","购买","补充","支付")):
                        fading=frame
                    return None
                if after==token.before or (after is None and (present or seen_balance and deducted_epoch!=observed_epoch)):
                    reading.evidence(ctx,frame,"结算",BALANCE_BOX,
                                     missing="成功页精力仍是领前值或数字未读全",quote_read=False)
                    return None
            if not page.has(button.text):
                page=vision.Page((*page.labels,button))
            return frame,page,after

        def same_success(first,last):
            """只在相邻两帧同态时核销点击资格。看护在最后一刻撤销旧帧则回原预算复读。"""
            if first[0] is last[0] or first[2]!=last[2]:
                return False
            if not paid:
                return True
            if delivered() and clicks.confirm(ctx,frame=last[0]):
                return True
            ctx._check_stop()
            if ctx.focus_pending.is_set() or ctx.frame_epoch!=ctx.focus_epoch:
                # 下一轮 confirmed 仍须核实同任务、同号、同窗纯平移与原票。仅续读，不再发领取。
                incidents.signal(ctx,"motion",frame=last[0],pending=True,sent_count=1)
                return False
            outcome.fail(frame=last[0])
            raise RuntimeError("成功页与本次领取送达不符，保留原票待核")

        # 两帧都已核实原票、成功标题与退出按钮，余额恰好退场时从无余额的这帧起再核一次。
        # 不拿先前读数补空，也不允许把两个不同金额归成过场。
        ctx.wait(.095)
        # 原票签收和事务前平移复核共用同一组五轮。报价阶段的额度已经随送达结束。
        with quote_budget(ctx,receipt_budget) as used:
            found=reading.confirmed(ctx,received,code="receipt",same=same_success,pause=.095,
                                    deadline=ctx.end,waiting=lambda frame:frame is fading,
                                    handoff=lambda a,b:paid and (a[2] is None)!=(b[2] is None))
        if not found:
            outcome.fail(frame=ctx._frame)
            record_reward(ctx,"rw_unconfirmed")
            detail="已见成功页，领后读数或退出控件尚未核清" if seen_success else "未核实历练成功页"
            raise RuntimeError(detail+"，保留原票，不重发领取")
        # 领取已在同态双帧中确认。此后再移窗由公共结账按原帧代次复核。
        ctx._reward_result=found[:2]
        outcome.confirm(found[0])
        if paid and not getattr(vars(ctx).get("_last_click"),"finished",False):
            incidents.signal(ctx,"receipt",frame=found[0],pending=True)
            raise RuntimeError("成功页与领取输入未对应，原票待核")
        record_reward(ctx,"rw_received")
    if paid:
        ctx._reward_success=token
    if paid_repeat:
        return found[2]
    if quota is None:
        # 单领停在成功页。没有余额时只报回执，不能用领前减费用冒充实读。
        if paid:
            finish_claim(ctx,token,found[2],receipt_budget=used)
        elif found[2] is None:
            receipts.finish(ctx,token)
        else:
            receipts.finish(ctx,token,found[2])
        if found[2] is not None:
            return "已核实单份领取成功页和实读精力扣差，未点击再来一次"
    return "已核实历练成功回执，未复读精力差值，未点击再来一次"
