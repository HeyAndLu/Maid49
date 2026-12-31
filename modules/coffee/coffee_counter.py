"""制作台、杯数、制作阶段及结算标志的画面识别。"""

import re
import time
from modules.control.vision import vision,position
from modules.coffee import coffee_locate as locate,coffee_station as station

from modules.coffee.coffee_modes import (
    REWARD,
    SETTLING,
    _valid,
)
from modules.coffee.coffee_menu import (
    _DIALOG,
    menu_page,
)


def _read_frame(ctx, *, transition=False):
    """按当前阶段读取新画面。普通暗帧最多五次，已知转场沿用原等待上限；急停和权限错误直接传回。"""
    # 标准截图的明确定义见 desktop.normalize。最多观察约 2.4 秒，全程不补发点击。
    limit=33 if transition else 5
    for attempt in range(limit):
        ctx.check()
        try:
            frame=ctx.frame()
            break
        except RuntimeError as exc:
            if attempt+1==limit or not vision.dark_frame(exc):
                raise
            ctx.wait(.075)
    if not _valid(frame):
        raise RuntimeError("咖啡工坊未读到标准画面，未继续操作")
    return frame


@locate.memo_frame
def _bean_caption(frame):
    """左下仍为选豆步骤时否决配料输入。先读原框，字缘受裁切时在原步骤条内补读。"""
    names=("咖啡豆&杯型","咖啡豆＆杯型")
    others=("牛奶打发","布粉","基础配料选择","配料")
    for boxes in (((37,855,192,903),(43,858,187,900)),((34,846,203,914),(40,852,198,907))):
        words=[locate.review_word(frame,box,v,names) for box,v in zip(boxes,vision.words_at(frame,*boxes))]
        if any(word in names and locate.readable(score) for word,score in words):
            return True
        if any(word in others and locate.readable(score) for word,score in words):
            return False
    return bool(locate.local_text(frame,names,(34,846,203,914)))


@locate.memo_frame
def _counter(frame):
    """先走原局部快读。货架、计时器、工序标题可分别移动，漏字时用实测中心恢复完整工位。"""
    quick=_fixed_counter(frame)
    if quick:
        return quick
    clock=station.timer(frame)
    if clock is None:
        return None
    # 没有实际竖槽时两种工序都不可能成立，直接定位货架，跳过左下工序补字。
    if station.rail(frame) is not None:
        word=locate.local_text(frame,("牛奶打发","布粉"),(32,845,165,913))
        if word and word.text=="牛奶打发":
            return vision.Page((word,))
    top=locate.local_text(frame,station.BEAN,(1430,137,1608,194))
    bottom=locate.local_text(frame,station.LOW,(1430,360,1524,420))
    if not top or not bottom or top.y>=bottom.y or station.BEAN.index(top.text)!=station.LOW.index(bottom.text):
        return None
    return vision.Page((top,bottom,vision.Label(clock,960,52,sample=station.TIMER[0])))


def _fixed_counter(frame):
    """只读制作台双标题和计时。选料完成由空格推进。"""
    from modules.coffee import coffee_targets
    guided=coffee_targets.heat_page(frame)
    if guided:
        return guided
    # 牛奶打发和布粉使用同一条竖槽。左下的真实步骤名与上方倒计时共同确认。
    column=locate.area(frame,(1271,310,1286,756),station.rail(frame))
    if column is not None and (column[::4,::3,:].max(axis=2)<65).mean()>.64:
        boxes=((38,856,160,902),(910,26,1009,78),(42,862,154,897),(44,860,141,897))
        result=vision.words_at(frame,*boxes)
        if (len(result)==4 and any(vision.page_word(
                *locate.review_word(frame,boxes[k],result[k],("牛奶打发",)),("牛奶打发",)) for k in (0,2,3))
                and re.fullmatch(r"[0-9][:：][0-5][0-9]",vision.decimal_text(result[1][0]))):
            return vision.Page((vision.Label("牛奶打发",97,878,sample=(38,856,160,902)),))
    # 根据国服首单固定货架核对页签和订单阶段；弹窗遮挡时不采用本快速路径。
    boxes=(*station.SHELF,station.TIMER[0])
    data=list(station.shelf_words(frame))
    if vision.page_word(*data[0],("基础配料选择",)) and data[1][0]=="糖浆":
        data[0]=("基础配料选择",data[0][1])
    if data[0][0] not in ("咖啡豆","基础配料选择"):
        crop=(1438,145,1518,187)
        data=[locate.review_word(frame,crop,vision.words_at(frame,crop)[0],station.BEAN),*data[1:]]
        boxes=(crop,*boxes[1:])
    shelves=(("咖啡豆","杯型"),("基础配料选择","糖浆"))
    titles=tuple(v for v,q in data[:2])
    if titles not in shelves or not all(locate.readable(q) for _,q in data[:2]):
        # 一处裁切或扫光时，按另一行标题限定同一货架。两行明确冲突不得跨货架拼字。
        candidates=[pair for pair in shelves if any(v==pair[i] for i,v in enumerate(titles))]
        if len(candidates)!=1:
            return None
        pair=candidates[0]
        wide=((1431,136,1526 if pair==shelves[0] else 1606,193),(1430,364,1524,420))
        retry=station.titles(frame,wide,vision.words_at(frame,*wide))
        if len(retry)!=2 or tuple(v for v,q in retry)!=pair or not all(locate.readable(q) for _,q in retry):
            return None
        boxes=(*wide,*boxes[2:])
        data=retry
    clock=station.timer(frame)
    if not clock:
        return None
    data.append((clock,1.))
    return vision.Page(tuple(vision.Label(v,(a+c)//2,(b+d)//2,q,sample=(a,b,c,d))
                             for (v,q),(a,b,c,d) in zip(data,boxes)))


def _same_counter(base,fresh):
    """只比较当前货架的双标题与计时。画面有变化就重读工序，不检测右下角按钮。"""
    rows=station.rack(base)
    if not rows or station.rack(fresh)!=rows:
        return False
    top=position.shift((1435,144,1607,188),*rows[0])
    lower=position.shift((1435,370,1520,414),*rows[1])
    if not (top and lower and vision.same_feature(base,fresh,top,.93)
            and vision.same_feature(base,fresh,lower,.91)):
        return False
    # 不能因旧时钟位置只剩相同的背景而复用工位。移位计时交给同帧整串识别。
    clock=station.timer(fresh)
    return bool(clock and clock not in ("0:00","0：00"))


def _workbench(ctx,transition,*,changing_cup=False,submitted=None,review=False,opening=False):
    """换杯时还要看首行。两秒内只观察局部，仍在出杯时交回外层按原时限等待。"""
    from modules.coffee import coffee_targets
    from modules.coffee.coffee_recipe import _first_card, _same_card, _unselected_bean
    # 交杯后 1.3 秒货架已返回，但首行仍是成品和点赞。不能复用上杯的货架证据。
    until=time.monotonic()+(.35 if review else 2.0 if changing_cup else .49 if transition else .15)
    saved=None if changing_cup or transition else vars(ctx).get("_coffee_panel")
    candidate=None
    while True:
        frame=_read_frame(ctx,transition=transition)
        if opening and coffee_targets.workshop_loading(frame):
            # 本次开局已经送达。让主循环按原时限继续读新图，禁止对读盘插画重发开局。
            return None,frame
        if not vision.clear_frame(frame):
            # 结算与暂停确认都可能盖在计时器上。先分离弹层，不能复用下方货架或把它当成一帧黑屏。
            ctx._coffee_panel=None
            saved=candidate=None
            if changing_cup and time.monotonic()<until:
                ctx.wait(.055)
                continue
            page=vision.recognized(frame).safe()
            if _paused(page) or page.has("营业失败","营业完成","营业结束","领取奖励","确定"):
                return page,frame
            raise vision.TimedOverlay("制作台被临时面板遮挡，等待新帧")
        if saved and saved[0]==ctx.focus_epoch and _same_counter(saved[1],frame) and station.order_move(frame) is not None:
            return saved[2],frame
        page=_counter(frame)
        if page is None:
            candidate=None
            if time.monotonic()<until:
                ctx.wait(.025)
                continue
            page=menu_page(vision.recognized(frame),frame).safe()
            if not changing_cup or _paused(page) or _finish(page) or page.has("确定"):
                return page,frame
        stage=_stage(page)
        if stage in ("咖啡豆","配料") and (station.order_move(frame) is None or station.rack(frame) is None):
            ctx._coffee_panel=None
            return None,frame
        if changing_cup and stage=="咖啡豆":
            ctx._coffee_panel=None
            prior,candidate=candidate,None
            bean=_unselected_bean(frame)
            if bean is not None and _bean_caption(frame):
                card=_first_card(frame)
                # 同顾客同配方不能靠货架返回推定交杯。与提交时画面一致时另要求实读营收上升。
                # 单格弱读会撤销选料许可，却不能反向证明已经换客。整条仍相似时继续核实营收。
                changed=submitted is None or (not _same_card(submitted[0],card) and not (
                    vision.same_feature(submitted[0],card,(0,0,61,62),.80)
                    and vision.same_feature(submitted[0],card,(92,0,469,62),.80)))
                if not changed and submitted[1] is not None:
                    prior_score=coffee_targets.revenue(submitted[1])
                    score=coffee_targets.revenue(frame)
                    changed=prior_score is not None and score is not None and score>prior_score
                if changed:
                    candidate=(ctx.focus_epoch,bean,card.copy())
                    if (prior and prior[:2]==candidate[:2] and _same_card(prior[2],card)
                            and ctx.frame_epoch==ctx.focus_epoch and frame is ctx._frame):
                        ctx._coffee_panel=(ctx.focus_epoch,frame,page)
                        return page,frame
            if time.monotonic()>=until:
                return None,frame
            # 第七关递杯时，新单与选豆架会先出现。用两次原有取样之间的时间覆盖交接动画，
            # 耗时已由识别消化时不再等待。只影响换杯后的首击，不延迟取料和交单。
            if candidate is not None and prior is None:
                left=.52-(time.monotonic()-ctx.last_frame)
                if left>0:
                    ctx.wait(left)
            else:
                ctx.wait(.075)
            continue
        ctx._coffee_panel=(ctx.focus_epoch,frame,page) if stage in ("咖啡豆","配料") else None
        return page,frame

def _read_page(ctx, *, transition=False, ready=None):
    """读取并检查菜单。可选局部条件只用来跳过转场，条件不满足返回空页面，不能据此操作。"""
    frame=_read_frame(ctx,transition=transition)
    if ready is not None and not ready(frame):
        ctx.check()
        return None,frame
    from modules.coffee import coffee_targets
    local=(_counter(frame) if ctx.phase=="coffee_play" else
           coffee_targets.closing_page(frame) if ctx.phase=="coffee_end" else None)
    page=local or menu_page(vision.recognized(frame),frame).safe()
    ctx.check()
    return page, frame


def _finish(page):
    """只读取营业结果，返回停留提示。奖励、失败、重置和补充页面都没有可执行操作。"""
    if page.has("竞秘","桌边服务","重置","重新开始"):
        raise RuntimeError("遇到重置或其他活动，未再次操作")
    if page.has("营业失败"):
        # 失败页必须由 failed 按完整布局核实。标题先于其它元素出现时不能借用成功页。
        return SETTLING
    if page.has("营业完成") and page.has("经营评分","获得道具"):
        if page.has("领取奖励") or (page.has("消耗") and page.has("跳过")):
            return REWARD
        return "营业完成"
    if page.has("失败"):
        raise RuntimeError("遇到失败、重置或其他活动，未再次操作")
    if page.has("重新挑战","跳过并退出") and not page.has("营业完成","营业结束"):
        return SETTLING
    if page.has("领取奖励", "领取全部", "领取行程", "立即领取"):
        if not page.has("营业完成","营业结束","营业评分","营业评价"):
            return SETTLING
        return REWARD
    if page.has("营业完成", "营业结束") and page.has("营业评分", "营收额", "营业评价"):
        return "营业完成"
    return None


def _stage(page):
    """根据两行货架标题和计时判工序。加热和奶泡按各自界面识别。"""
    if page.has(*_DIALOG, "确定", "重开", "行程不足", "规则说明"):
        raise RuntimeError("制作中遇到确认、退出或资源提示，未继续")
    def title(names,region):
        # 只对白名单页名启用一字容差，短词和计时工序的空格提示仍须原文。
        return locate.caption(page,names,region,heading=True)
    # 本项目的 1080p 操作约定中，制作选项位于右半屏。
    # 国服营业台在右侧直接使用“咖啡豆”“杯型”作标题，左下角给出当前步骤。
    beans = title(("选择咖啡豆", "添加咖啡豆","咖啡豆"), (1260, 55, 1880, 236))
    mix = title(("选择配料", "添加配料", "选择调料","配料","基础配料选择"), (1260, 55, 1880, 236))
    # 计时操作必须同时有专用标题和空格提示，不能凭红色或金色图案向其他程序发空格。
    if not (beans or mix):
        if title(("精确火候",),(1300,298,1468,780)):
            return "加热"
        if title(("布粉",),(36,855,131,907)):
            return "加热"
        if title(("牛奶打发",),(32,850,170,910)):
            return "奶泡"
    hot = title(("加热", "咖啡加热", "控制火候", "加热咖啡"), (544, 40, 1816, 410))
    milk = title(("制作奶泡", "打奶泡", "拉花", "咖啡拉花"), (544, 40, 1816, 410))
    if sum(bool(t) for t in (beans, mix, hot, milk)) != 1:
        return None
    if hot or milk:
        return "加热" if hot else "奶泡"
    if (beans or mix) and any(position.inside(t.x,t.y,(907,26,1017,80))
                             and re.fullmatch(station.CLOCK,vision.decimal_text(t.text)) for t in page.labels):
        if beans and title(("杯型",),(1410,351,1530,430)):
            return "咖啡豆"
        if mix and title(("糖浆",),(1410,351,1530,430)):
            return "配料"
    return None


def _paused(page):
    """标志只供补读。真正操作还要重新核实完整布局、同局凭据和临按新帧。"""
    return page.has("暂停中","继续制作","退出经营","结束经营","是否结束当前")
