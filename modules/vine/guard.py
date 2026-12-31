"""牌桌、红藤大厅与翻页操作的最后一帧校验。"""
from modules.vine.geometry import at_target, one
from modules.control.vision import vision
from modules.control.evidence import _require, _overlay, NavChanged


def _cards(page,frame,phase):
    """复用牌局已有的回合、牌桌、商店和包厢锚点；购买标签仅允许出现在局内商店的固定位置。"""
    from modules.vine import vine
    from modules.vine.strategy import vine_ui
    # 教学说明出现后不会沿用被盖住的普通牌桌。只有独立的已核对引导状态能处理它。
    if vine_ui.guide_topic(page):
        return None
    if phase=="vine_exit":
        # 本笔金额和核销证明只在有控制器的 exit_for 中核对，不能仅凭结算标题给出退出许可。
        return None
    if vine_ui.shop_heading(page):
        from modules.vine.table import shop_overlap
        from modules.vine.strategy import table_fields
        normalized=vine_ui.shop_labels(page,frame)
        content=vine_ui.stable_shop_content(normalized)
        if content is None:
            return None
        content.safe()
        if shop_overlap(normalized):
            return None
        if (not page.has("充值","支付","领取奖励","空闲行程")
                and normalized.exact(("桌边服务",),(435,206,590,287))
                and (one(normalized,("下一回合",),table_fields.NEXT_ROUND)
                     or normalized.exact(("下一回合",),table_fields.NEXT_ROUND))):
            return "桌边服务"
    if phase=="vine_select" and vine_ui.room_title(page) and page.has("当前进度","继续游戏"):
        return "竞秘续局" if vine_ui.ongoing_room(page,frame) else None
    if (page.has("竞秘规则","红藤秘弈","红藤秘奔","开始竞秘") or vine_ui.lobby_title(page)
            or vine_ui.room_title(page) or page.only(("秘密交易",),(105,940,235,1015))):
        if vine_ui.room(page,frame) or vine_ui.opponent(vine_ui.lobby_page(page,frame),frame):
            return "竞秘入口"
        # 入口缺少关卡页或大厅原位标记时不得按旧式三档文字放行，等待当前角色和完整列表。
    if phase in ("vine","vine_hand","vine_submit","vine_score") and vine_ui.teaching_step(page,frame):
        return "竞秘教学"
    if page.has("回合","对手得分","出牌","弃牌","胜利奖励","竞秘成功","竞秘失败","红藤尽头","结算"):
        kind,_=vine.decision(vine.review_banner(page,frame))
        # 终局和残页均不向通用输入层出证。统计、分叉、报价与退出各走其独立阶段。
        if kind=="结算" or page.has("结算","点击任意处继续","红藤尽头","重新挑战","获得道具","已领取"):
            return None
        if kind!="等待":
            return kind
        if (not page.has("竞秘成功","竞秘失败","胜利奖励","领取奖励") and page.has("出牌")
                and page.has("弃牌") and page.has("知情者","回合","对手得分")):
            return "牌桌"
    return None


def _vine_lobby(ctx,page,frame):
    """按 ctx 的原角色、目标和按钮复核同一页 page 与帧 frame。只返回大厅动作类型，不能签发开局或消费。"""
    from modules.session.navigation import activities
    from modules.vine import vine_series
    order=vars(ctx).get("vine_lobby_order")
    _require(ctx.task_id in ("vine","vine_preview") and order)
    current,target,button=order
    _require(current in vine_series.DECKS and target in vine_series.DECKS)
    # 风险提示直接交回正式保护。仅未按下之前的角色、解锁状态和入口动画允许原地重读。
    if page.safe().blocking_notice() or page.has("是否","取消","放弃","消耗","退出","领取","结算","确认"):
        raise RuntimeError("红藤出现未确认的弹窗")
    if ctx.phase=="vine_chapter":
        _require(current!=target)
        # 切卡前不仅要认得原编号，还须仍能证明原大厅的挑战或已锁条件，防止把半张动画当作可选卡。
        source=activities._view("vine",page,frame,chapter=current)
        if (not source or source.tag not in ("牌组挑战","角色条件")
                or source.selected!=current or source.by_columns and not (
                    source.tag=="牌组挑战" and vine_series.column_step(current,target)
                    and (button.text==f"角色{target:02d}"
                         or ctx.task_id=="vine_preview" and button.text=="查看条件"))):
            raise NavChanged("原角色尚未稳定，未点击")
        try:
            step=vine_series.next_card(page,frame,target,inspect=ctx.task_id=="vine_preview")
        except vine_series.LockedRole as error:
            # 在按下前才看见锁，取消动作，让大厅按最新卡片报告锁定原因。
            raise NavChanged("目标卡出现锁，未点击") from error
        if (not step or step[0]!=current or step[2]!=target or button.text!=step[1].text
                or not at_target(step[1],button.x,button.y)):
            raise NavChanged("角色、目标卡或解锁进度变化，未点击")
        return f"竞秘角色{button.x}"
    _require(ctx.phase=="vine_intro" and current==target and button.text=="挑战")
    item=activities._view("vine",page,frame,chapter=target)
    if (not item or item.tag!="牌组挑战" or item.selected!=target or not item.button
            or item.button.text!=button.text or not at_target(item.button,button.x,button.y)):
        raise NavChanged("已展开角色或挑战入口变化，未点击")
    return "红藤大厅挑战"


def _vine_turn(ctx,frame,expected,button):
    """对传入帧核实红藤免费换页的类别和同一按钮，无返回值。只允许撤回尚未按下的导航。"""
    from modules.control import desktop
    from modules.vine import vine
    from modules.vine.strategy import vine_ui
    # 不接受手牌、商店购买、教学、开局、领奖、报价或跨任务借用。输入层原有的前台和时效检查照常执行。
    _require(type(ctx.game) is desktop.Game and ctx.task_id=="vine"
             and ctx.phase in ("vine_select","vine_score","vine_hand","vine_shop","vine_restore")
             and expected in vine.TURN_PAGES and isinstance(button,vision.Label)
             and not ctx._committing and vars(ctx).get("_payment") is None
             and vars(ctx).get("_hand_step") is None and vars(ctx).get("_vine_room_target") is None)
    page=vine.review_banner(vision.recognized(frame),frame)
    page.check_update()
    if vine_ui.guide_topic(page):
        raise NavChanged("回合提示已变化，未点击")
    if _overlay(page):
        from modules.management.orchestration import feedback
        feedback.detail(ctx,"vt_prompt")
        raise vine.TablePrompt("红藤出现未确认的弹窗")
    # 与两张观察帧共用入场、教程和结算的排除顺序，防止一处认作回合按钮、另一处认作商店商品。
    try:
        observed={}
        kind,current=vine._lobby(page,None,frame=frame,chapter=ctx.vine_chapter_id,observed=observed)
        page=observed.get("page",page)
    except (vine.TablePrompt,vision.ResourcePrompt):
        # 输入看护必须撤销危险动作。提前保留固定原因，避免被通用看护提示覆盖。
        from modules.management.orchestration import feedback
        feedback.detail(ctx,"vt_prompt")
        raise
    except vine_ui.Moving as exc:
        raise NavChanged("回合控件暂时不清楚，未点击") from exc
    if expected=="下一回合":
        from modules.vine.strategy import holdings, market
        if holdings.panel_visible(page):
            raise NavChanged("知情者详情仍在，未按下一回合")
        if not market._store_identity(page,ctx.vine_chapter_id,vars(ctx).get("vine_round")):
            raise NavChanged("当前商店的角色或回合与原局不符，未离店")
    marker=vars(ctx).get("_vine_turn_round")
    current_round=vine.round_token(page)
    if marker and current_round and marker!=current_round:
        raise NavChanged("回合编号已变化，未继续原换页")
    if kind!=expected or not vine_ui.same_control(expected,button,current) or not at_target(current,button.x,button.y):
        raise NavChanged("回合页面或落点已变化，未点击")
