"""从 1080p 客户区画面读取咖啡工坊。所有操作均交给带前台检查和 F9 急停的上下文。"""

from dataclasses import dataclass
import re
import time
import cv2
import numpy as np
from modules.control.vision import vision
from modules.management.resources import receipts

from modules.coffee.coffee_modes import (
    _WALLET,
    _TOPICS,
    _funds,
    OBSERVED_PRICES,
    DAILY_LEVELS,
    MAX_BUDGET,
    ADVANCE,
    DAILY,
    PEAK,
    PEAK_LOCKED,
    REWARD,
    UNMET,
    SETTLING,
    _check_plan,
    level_index,
    _valid,
    _read,
    _quote,
    daily_quote,
    peak_quote,
)
from modules.coffee.coffee_menu import (
    GUIDES,
    _DESCRIPTION,
    _TABS,
    _DIALOG,
    _tab,
    _row,
    row_point,
    row_covers,
    _border,
    highlighted,
    inspect_levels,
    _menu_titles,
    menu_label,
    peak_tab,
    peak_page,
    daily_tab,
    _peak_start,
    peak_state,
    guide_loading,
    _guide_title,
    _guide,
    introduction,
    peak_description,
    menu_page,
)
from modules.coffee.coffee_selection import (
    _Listing,
    ListingMoving,
    _listing,
    _fresh,
    _fresh_once,
    _current,
    _listing_route,
    select,
    _select,
    _start,
)
from modules.coffee.coffee_counter import (
    _read_frame,
    _counter,
    _same_counter,
    _workbench,
    _read_page,
    _finish,
    _stage,
    _paused,
)
from modules.coffee.coffee_brewing import (
    _band,
    _temperature,
    _heat,
    _pointer,
    _foam_ring,
    _foam,
)
from modules.coffee.coffee_recipe import (
    RecipeMoving,
    _match,
    _marks,
    _first_mix_shape,
    _mix_in_second,
    _recipe,
    _click_order,
    choice_point,
    check_choice,
)
from modules.coffee.coffee_result import (
    _exit_button,
    _same_exit,
    ending_allowed,
    _after_five,
    _wait_coffee_result,
)
from modules.coffee.coffee_play import (
    _play,
)


def describe(frame,observed=None):
    """只读标准截图，允许复用同一帧的整页文字，返回可确认的咖啡页面名称或空。"""
    if not _valid(frame):
        return None
    page = menu_page(vision.recognized(frame) if observed is None else observed, frame)
    if page.has("竞秘", "桌边服务"):
        return None
    if peak_page(page, frame):
        return peak_state(page, frame,view_only=True)
    if menu_label(frame) and inspect_levels(frame) and not page.has(*_DIALOG, "确定"):
        return DAILY
    # 只有咖啡结果与共享领奖文本同时出现，才把该页交给营业报告。领取动作从未开放。
    if page.has("营业完成", "营业结束", "营业评分", "营业评价"):
        return _finish(page)
    if page.has("暂停营业", "营业暂停") and page.has("结束营业"):
        return "营业暂停"
    if page.has(*_DIALOG, "确定", "重开", "行程不足", "规则说明"):
        return None
    return _stage(page)


def run(ctx, mode, *, level=None, resume=False):
    """运行一局或接手现有订单。新开局只接受已确认的实价模式或明确指定的原价。"""
    _check_plan(mode, level, resume)
    cost = getattr(ctx, "coffee_cost", None)
    if resume:
        if cost is not None or vars(ctx).get("coffee_auto"):
            raise ValueError("接手只能继续制作，不能携带开局行程")
    else:
        result = _start(ctx, mode, level, cost)
        if result:
            return result
    ctx.check()
    ctx.phase = "coffee_play"
    result=_play(ctx, mode, resume)
    # 成功局只在真实领取后按左侧退出。失败局由专用流程核对，接手局不使用本次凭据。
    delivered=vars(ctx).get("_coffee_delivered")
    if not resume and not delivered and vars(ctx).get("coffee_ticket") is None and result!=UNMET:
        from modules.recovery import incidents
        incidents.signal(ctx,"receipt",frame=vars(ctx).get("_frame"),pending=True)
        raise RuntimeError("营业结束时未核实本局领取或未达标回执，未继续")
    if not resume and delivered and vars(ctx).get("coffee_ticket") is None:
        from modules.coffee import coffee_series
        if not receipts.coffee_settled(ctx,delivered):
            raise RuntimeError("本次领取的到账凭据未核实，未重复操作")
        if not coffee_series._back_to_list(ctx,delivered.level):
            raise RuntimeError("营业奖励已核账，尚未确认返回关卡列表")
        if not receipts.coffee_settled(ctx,delivered):
            raise RuntimeError("返回列表后的原票付款凭据未核实，未继续营业")
    if vars(ctx).get("coffee_ticket") is not None and "下次刷新" not in result:
        return result+" · 未重复操作，行程以下次刷新为准"
    return result


def self_check():
    """用匿名内存画布模拟七张解锁卡和一张错页，返回选关、亮框和未知标价保护是否正常。"""
    frame = np.zeros((1080, 1920, 3), np.uint8)
    # 先取没有票和亮框的空图，避免识别器误把未知价格当作免费。
    if inspect_levels(frame) or daily_quote(frame) is not None or peak_quote(frame) is not None:
        return False
    frame[100:144, 100:251] = 255
    for i in range(7):
        # 前两关均通过，其余未得星。第三关为唯一白边，七关都已解锁。
        y = round(248 + 106.67 * i)
        frame[y-40:y+42, 80:356] = 207
        for x in (98, 133, 168):
            frame[y+10:y+23, x-12:x+12] = 61 if i < 2 else 152
    frame[415:418, 239:364] = 239
    frame[508:511, 239:364] = 239
    levels = inspect_levels(frame)
    return bool(levels == (3, 3, 0, 0, 0, 0, 0) and highlighted(frame, levels) == 2
                and level_index(levels, "daily") == 2 and level_index(levels, "fast") == 6)
