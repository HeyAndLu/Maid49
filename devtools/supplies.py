"""日常筹备的实战锻炼一阶。导航、战斗与领取分别核验，单局不自动调用领取。"""
import re
import time

import cv2
import numpy as np
import vision
from devtools import energy,receipts
from devtools.feedback import reward as record_reward


def observe(frame):
    """取十敌目标、倒计时和中央化解图标。目标或时间不可靠时不下战斗指令。"""
    rows, _ = vision.reader().text_recognizer([frame[251:293,70:273],frame[154:194,926:1020],
                                                frame[714:752,925:994],frame[718:752,930:990]])
    if len(rows) != 4 or min(v for _, v in rows[:2]) < .61:
        return None, False
    count = re.fullmatch(r"击败所有敌人[:：;；]?([0-9])/10", "".join(rows[0][0].split()))
    timer = re.fullmatch(r"0[0-2][:：][0-5]\d[.．:]\d{2}", rows[1][0])
    # 下方提示和常驻快捷键不同。裁剪双读时两字置信度最高约 0.667。
    parry = any(text == "化解" and score >= .54 for text,score in rows[2:])
    return (int(count[1]), parry) if count and timer else (None, False)


def goal(frame):
    """返回当前击败数量，未知、战斗结束或弹窗返回空。"""
    return observe(frame)[0]


def run(ctx, *, quota=None, seek_reward=False, tier=None):
    """按单场或原预算完成实战锻炼。入口核实实选阶数，离场后由公共流程核实本场奖励。"""
    from devtools import duel,materials,panels,frame_wait
    if quota is not None and (quota.stage!=panels.BOOK or seek_reward):
        raise ValueError("实战锻炼预算和单场寻路不能混用")
    # 实选档位与入场记录由 panels 同时写入。未指定难度时仍只选一阶，不继承上一场的记录。
    chosen=panels.navigate(ctx,panels.BOOK,tier=1 if tier is None else tier,quota=quota)
    # 十敌本不设材料本的首领标志，仍走原倒计时和十敌进度的判定。
    done,feedback=duel.run(ctx,boss=False)
    if not done or not feedback or "失败" in feedback:
        raise RuntimeError("实战锻炼未确认正常离场，未领取")
    ctx.log(f"实战锻炼本段输入 {done} 次，正在核对结果")
    if quota is not None:
        # 首帧也可能是战斗淡出时的暗场。沿用同一段战后等待，只观察，不重新进入或寻找奖励。
        def returned(page):
            """检查本场的结束页。明确失败或其他操作立即停止，旧目标尚未淡出时等待新帧。"""
            if page.blocking_notice() or page.has("失败","放弃奖励","历练成功","暂停中"):
                raise RuntimeError("未核实本局战斗已结束并回到探索画面，未寻找奖励")
            return page.world() and not page.has("击败所有敌人")
        frame_wait.wait_for(ctx,returned,"战后探索画面")
    return materials.finish_battle(ctx,panels.BOOK,chosen,quota=quota,seek_reward=seek_reward)


# 三张卡片同高，中心横向间隔 380 像素。坐标均由国服 1080p 桌面客户区实测。
NAMES = ("实战锻炼", "动机分析", "资金筹集")


def cards(page):
    """三个材料名均在其卡片右上角且无弹窗时才接受本页，其他材料分类不套用。"""
    return (page.safe().only(("待办事项",), (65, 20, 245, 65))
            and page.only(("历练",), (65, 66, 245, 125))
            and not page.has("取消", "确认", "点击空白区域关闭", "开始挑战")
            # 第二张的“新”图标有扫光，标题实测最低 0.596。只用于确认分类，不操作该卡。
            and all(sum(t.text == name and abs(t.x-x) <= 48 and 304 <= t.y <= 343
                        and t.confidence >= (.59 if name == "动机分析" else .65) for t in page.labels) == 1
                    for x, name in zip((850, 1230, 1610), NAMES)))


def cost(frame, page):
    """只在三张常用材料卡均标同一数额时返回单次精力，不把行程、奖励数当作成本。"""
    if not cards(page):
        return None
    # 避开左侧资源图案。中文识别器两位数字的分数上限约为 0.667，三处实测约 0.665。
    crops = [frame[446:478, x-19:x+18] for x in (776, 1156, 1536)]
    result, _ = vision.reader().text_recognizer(crops)
    if len(result) != 3 or any(conf < .60 or not re.fullmatch(r"[1-9][0-9]", text) for text, conf in result):
        return None
    values = {int(text) for text, _ in result}
    return values.pop() if len(values) == 1 else None


def lens(frame, page):
    """验证实战锻炼左下角的放大镜与三张材料卡。仅返回查看详情的落点。"""
    if frame is None or not cards(page) or not page.only(("阅历提升材料",), (755, 344, 905, 379)):
        return None
    # 实测中心亮点 1、放大镜金线 118、间隙 6、外框 145。仅放宽边缘抗锯齿造成的波动。
    blue, green, red = cv2.split(frame[428:483, 554:609].astype(np.int16))
    y, x = np.ogrid[-27:28, -27:28]
    radius = np.hypot(x, y)
    gold = (red > 150) & (green > 120) & (red-blue > 15)
    if (gold[radius < 5].sum() < 15 and gold[(radius >= 5) & (radius < 12)].sum() >= 65
            and gold[(radius >= 13) & (radius < 20)].sum() <= 40
            and gold[(radius >= 20) & (radius < 25)].sum() >= 85):
        return vision.Label("查看实战锻炼详情", 581, 455)
    return None


def _allowed(balance, quota):
    """临按只按本帧余额试算能否入场，剩余份数仍由选阶页的两帧核对提交。"""
    # 切回和高亮特效会触发这里的重读。单帧余额只可否决这一次按下，不能永久缩掉原预算。
    return quota is None or balance is not None and quota.preview(balance)>0


def books(frame, page, *, quota=None):
    """进入第一张卡片前检查当前余额、标价和副标题，连刷时同时检查预算。"""
    if quota is not None and quota.stage!="实战锻炼":
        return None
    balance = energy.on_page(frame, page) if quota is not None else None
    # 卡片只是导航候选，低余额的错读不能永久缩掉原额度。入场双帧核实后才提交缩额。
    if (frame is None or cost(frame, page) != 30
            or quota is not None and (balance is None or not quota.preview(balance))
            or not page.only(("阅历提升材料",), (755, 344, 905, 379))):
        return None
    return page.only(("前往",), (830, 432, 913, 484))


def guidance_map(page,stage,frame=None):
    """在同名普通历练地图识别只有前往、追踪的状态。仅用于提示和安全退出，没有可点击目标。"""
    from devtools import gear,material_cards
    if (stage not in material_cards.NAMES+material_cards.METHODS or not page
            or not page.safe().only((stage,),(1390,35,1585,100))
            or page.has("确认","取消","补充","行程","领取","进入历练","快速移动","是否","放弃","购买")
            or sum(1390<t.x<1585 and 35<t.y<100 for t in page.labels)!=1):
        return False
    # 亡者的谕示和行装的地图双按钮使用同一排版。两个按钮都存在才判定无法直接传送。
    return gear._passive_word(page,frame,"前往",1492) and gear._passive_word(page,frame,"追踪",1754)


def teleport(page, *, stage="实战锻炼"):
    """只接受指定历练的同名地图及明确的快速移动按钮。这里不会领取或扣费。"""
    from devtools import gear,material_cards
    if stage in gear.NAMES:
        # 行装存在「前往 / 追踪」双按钮，必须单独识别锁定状态，不能按固定位置误点。
        result=gear.map_state(page,stage)
        return result.button if result else None
    if (stage not in (*material_cards.DESTINATIONS,"英雄的道路")
            or not page.safe().only((stage,), (1390, 35, 1585, 100))
            or page.has("确认", "取消", "补充", "行程", "领取","追踪","前往","进入历练")):
        return None
    return page.only(("快速移动",), (1480, 958, 1750, 1025))


def entry_offer(frame,page,*,quota,stage,tier):
    """只读本帧的关名、实选阶、按钮和连刷价签，返回按钮及余额或空。单场不读取精力。"""
    from devtools import gear,tiers,material_cards
    if stage in gear.NAMES:
        page=gear.clean_page(page)
    if (not tiers.validate(tier) or stage not in (*material_cards.NAVIGABLE,"英雄的道路",*gear.NAMES)
            or quota is not None and (quota.stage!=stage or quota.tier not in (None,tier))
            or not page.safe().only((stage,), (80, 20, 231, 92))
            or not page.only((stage+"·"+tiers.title(tier), stage+tiers.title(tier)), (1430, 96, 1695, 155))
            or sum(1430<=t.x<=1695 and 96<=t.y<=155 for t in page.labels)!=1
            or page.has("取消", "确认", "领取", "兑换", "行程")):
        return None
    # 明确看见入场按钮后才读余额。先不调用会收紧份数的 quota.remaining，留给双帧核对使用。
    button=page.only(("进入历练",), (1490, 956, 1810, 1025))
    if not button:
        return None
    if quota is None:
        return button,None
    # 连刷只在所选档位按计划访问余额。
    data, _ = vision.reader().text_recognizer(
        [frame[41:84,1625:1724], frame[40:85,1624:1724], frame[916:951,1700:1745]])
    if (len(data) != 3 or data[0][0] != data[1][0]
            or data[2][0] != "30" or data[2][1] < .60):
        return None
    if min(data[0][1],data[1][1])<.80:
        # 仅在同值低分时单独读两次，避免和短单价同组推断造成字符变形。四个值必须都一致。
        again,_=vision.reader().text_recognizer([frame[43:82,1626:1724],frame[42:84,1626:1726]])
        if len(again)!=2 or any(word!=data[0][0] or score<.80 for word,score in again):
            return None
    amount = re.fullmatch(r"([1-9]\d{0,2})/240", data[0][0])
    if amount and int(amount[1]) <= 240:
        return button,int(amount[1])
    return None


def entrance(frame, page, *, quota=None, stage="实战锻炼", tier=1):
    """供输入看护等调用。仅同名、同阶且符合本次保留线和剩余份数时返回入场按钮。"""
    offer=entry_offer(frame,page,quota=quota,stage=stage,tier=tier)
    return offer[0] if offer and _allowed(offer[1],quota) else None


def reward(page, frame, amount, minimum, *, quota=None):
    """校验选中行和余额，返回目标及余额。只有明确给定连刷预算才采用其保留量。"""
    page.safe()
    if quota is not None:
        if amount not in (30,60) or minimum != quota.reserve or quota.pending:
            return None
        if amount==60 and (quota.tier is None or quota.planned is None or quota.planned-quota.completed<2):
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
BALANCE_BOX=(1742,45,1836,78)
PRICES={30:(774,461,913,496),60:(774,596,951,631)}
CLAIM_BOX=(1063,741,1201,784)
OFFER_BOXES=(BALANCE_BOX,*PRICES.values(),CLAIM_BOX)
CLAIM=vision.Label("领取奖励",1132,764)
OPTIONS={30:vision.Label("消耗×30获取奖励",803,480),60:vision.Label("消耗×60获取2倍奖励",819,614)}


def _price_row(page,frame,double):
    """读实际价签上的数字和倍数，行前图标和文字前缀不作为定位依据。"""
    amount=60 if double else 30
    label=OPTIONS[amount]
    lines=[item for item in page.labels if 700<=item.x<=950 and abs(item.y-label.y)<=35
           and "奖励" in item.text and item.confidence>=.62]
    if len(lines)!=1 or re.findall(r"\d+",lines[0].text)!=re.findall(r"\d+",label.text):
        return None
    return label


def selected_amount(frame):
    """按两行右侧圆点判定选中的精力数，悬停导致底色变亮不影响未选中的空心圆。"""
    def selected(y):
        """用实测的金色实心和黑色空心区分两行，过渡色返回未知。"""
        center=frame[y-3:y+4,1311:1318].mean(axis=(0,1))
        if center[2]>155 and center[1]>125:
            return True
        return False if center.max()<74 else None
    return {(True,False):30,(False,True):60}.get((selected(477),selected(613)))


def same_offer(base,fresh,amount=None):
    """仅在按下时比较价签和按钮的笔画。光标、过场背景和选中行底色均不参与。"""
    return (vision.same_feature(base,fresh,CLAIM_BOX)
            and vision.same_feature(base,fresh,PRICES[amount or 60])
            and vision.same_feature(base,fresh,BALANCE_BOX,.91))


def recheck_offer(ctx,base,fresh):
    """淡入或悬停造成笔画位移时，重新核对实际两行文字、金额、余额和圆点，不降低图像相似度要求。"""
    # 这里仅验证尚未发出的原动作。选号与付费分别使用自己的预算验证，不允许临时换份数。
    if ctx.phase not in ("reward_select","reward_claim") or not ctx.paid:
        return False
    selected=selected_amount(fresh)
    if not selected or selected!=selected_amount(base):
        return False
    vision.check_timed_panel(fresh)
    page=vision.fixed_page(fresh,OFFER_BOXES)
    if ctx.phase=="reward_select":
        return bool(option(ctx,page,fresh))
    token=vars(ctx).get("_payment")
    if (not token or token is not vars(ctx).get("_reward_quote") or token.name not in receipts.PAID
            or token.owner!=ctx.ledger.owner or vars(ctx).get("_sent") or token.cost!=selected):
        return False
    return bool(confirmed_reward(page,fresh,token.before,token.cost))


def _reward_rows(page,frame,amount,minimum):
    """根据四个固定框与两行圆点返回固定按钮及余额。不再对同一余额做第二次整页识别。"""
    if (not page.only(("领取奖励",), (1010,730,1255,805))
            or page.has("行程","补充","不足","购买","兑换","道具","支付")
            or not _price_row(page,frame,False) or not _price_row(page,frame,True)):
        return None
    current=[t for t in page.labels if 1720<t.x<1880 and 29<t.y<98 and "/240" in t.text]
    if len(current)!=1 or current[0].confidence<.65:
        return None
    digits=re.fullmatch(r"([1-9]\d{0,2})/240[（(+＋）)]{0,3}",current[0].text)
    if not digits:
        return None
    balance=int(digits[1])
    chosen=selected_amount(frame)
    if chosen is None or balance>240 or balance-amount<minimum:
        return None
    return (CLAIM if chosen==amount else OPTIONS[amount]),balance


def option(ctx,page,frame):
    """只允许根据当前任务的剩余份数切换到对应行，不涉及确认消费。"""
    from devtools.quota import Quota
    choice=vars(ctx).get("reward_option")
    if not choice or vars(ctx).get("paid") is not True or vars(ctx).get("_payment") is not None:
        return None
    quota,amount,balance=choice
    if not isinstance(quota,Quota) or quota.price(balance)!=amount:
        return None
    current=reward(page,frame,amount,quota.reserve,quota=quota)
    if current and current[1]==balance and current[0] is OPTIONS[amount]:
        return current[0]
    return None


def wait_offer(ctx):
    """按 F 后只轮询两个价签、领取按钮和右上余额。首次明确识别后直接交给领取步骤。"""
    until=time.monotonic()+8
    while time.monotonic()<until:
        ctx.wait(.075)
        try:
            frame=ctx.frame()
        except RuntimeError as error:
            if not vision.dark_frame(error):
                raise
            continue
        # 选择圆点是本页独有特征，加载动画没有圆点时不调用文字识别。
        if selected_amount(frame) is None:
            continue
        page=vision.fixed_page(frame,OFFER_BOXES)
        if _price_row(page,frame,False) and _price_row(page,frame,True) and page.has("领取奖励","不足"):
            ctx._reward_panel=(frame,page)
            return
    raise RuntimeError("未看到奖励选项，未重复按 F")


def _stable_offer(ctx,quota,minimum,*,switched=None):
    """观察本号当前报价，返回实际按钮、余额和本行费用。已切换时只等指定行，不在这里发出输入。"""
    from devtools import duel
    # 沿用每 55 毫秒补读的间隔。切换份数前后各有三秒观察时间，切换只可能发生一次。
    # 原先共用固定帧数，若最后一帧才切换，根本没有机会核实圆点。每次观察仍受任务时限和 F9 约束。
    interval=.055
    timeout=3.
    end=time.monotonic()+timeout
    previous=None
    # 按 F 后的首张图可以用一次。切换后的观察从新帧开始，不沿用点选前的文字、圆点或余额。
    panel=vars(ctx).get("_reward_panel") if switched is None else None
    ctx._reward_panel=None
    for attempt in range(int(timeout/interval)+2):
        ctx.check()
        if attempt:
            ctx.wait(interval)
        if time.monotonic()>=end:
            break
        if not attempt and panel and panel[0] is ctx._frame and ctx.frame_epoch==ctx.focus_epoch:
            frame,page=panel
        else:
            frame=duel.sample(ctx)
            if frame is None or selected_amount(frame) is None:
                previous=None
                continue
            # 两帧都独立读四个固定框，不能因为双份行轮廓相似而借用上一帧的单份价格或余额。
            page=vision.fixed_page(frame,OFFER_BOXES)
        result=reward(page,frame,30,minimum,quota=quota)
        ctx.check()
        if not result or frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
            previous=None
            continue
        observation=(result[1],selected_amount(frame),ctx.frame_epoch)
        if observation!=previous:
            previous=observation
            continue
        if switched is not None and observation[1]!=switched:
            # 刚切换时旧行可能还会亮几帧。未看到原定行选中前，不再根据动画中的余额调整预算。
            continue
        # price 会永久收紧当前预算。只在两帧同一前台、同一余额、两行报价及圆点均一致后核算。
        amount=quota.price(result[1]) if quota is not None and vars(ctx).get("paid") is True else 30
        if not amount:
            raise RuntimeError("本行没有可用份数，未领取")
        if switched is not None and switched!=amount:
            raise RuntimeError("切换后本行可领份数变化，未改领其他份数")
        if amount==60:
            result=reward(page,frame,amount,minimum,quota=quota)
        if not result or switched is not None and result[0] is not CLAIM:
            continue
        ctx._reward_panel=(frame,page)
        return result,amount
    raise RuntimeError("没有读到已选中的有效奖励，未领取")


def result_page(frame,*,expanded=False):
    """从当前画面读取历练成功标题及左右按钮。扩大范围时同时检查中部提示，不扫描整张画面。"""
    from devtools import field
    if not expanded:
        return vision.fixed_page(frame,field.RESULT_BOXES)
    # 在实测三个固定框外各多留一个字宽，供滑入动画和窄框漏字时使用。实际按钮仍由 field.target 定位。
    boxes=tuple((l-32,t-22,r+32,b+22) for l,t,r,b in field.RESULT_BOXES)
    return vision.sections(frame,(*boxes,(550,335,1370,752))).safe()


def single(ctx, *, quota=None):
    """只提交一次领取。独立任务只领单份，已核实副本和档位的连刷按本行份数选择单倍或双倍。"""
    from devtools import duel,field
    minimum = 140 if quota is None else quota.reserve
    if quota is not None and vars(ctx).get("paid") is True and (
            not quota.tier or vars(ctx).get("last_dungeon")!=(quota.stage,quota.tier)
            or vars(ctx).get("_reward_opened") is not True):
        raise RuntimeError("未确认本场奖励来自原副本和实选档位，未领取")
    record_reward(ctx,"rw_price")
    result,amount=_stable_offer(ctx,quota,minimum)
    if result[0] is not CLAIM:
        if quota is None or vars(ctx).get("paid") is not True or quota.tier is None:
            raise RuntimeError("未选中单份奖励，请手动选 ×1。未点击")
        ctx.phase="reward_select"
        ctx.reward_option=(quota,amount,result[1])
        try:
            ctx.click(result[0].x,result[0].y)
            ctx.log(f"切换为 {amount//30} 份奖励，等待选中")
        finally:
            ctx.reward_option=None
        # 已点过的行只核查选中结果。短暂暗场、旧高亮和切窗都不能触发第二次切换。
        result,amount=_stable_offer(ctx,quota,minimum,switched=amount)
    ctx.check()
    token=receipts.begin(ctx,"repeat" if quota is not None else "single",result[1],amount=amount if amount==60 else None)
    if quota is not None:
        quota.begin(result[1],amount)
        ctx.cost_token=token
    # 看护负责在按下前登记收据。按钮悬停失败不污染恢复时间，也不把没按下的动作算作已领。
    ctx.phase = "reward_claim"
    # 不用报价、登记或计划份数推断实际发送。按下调用异常时保留待核实状态，绝不补发。
    record_reward(ctx,"rw_submit")
    try:
        ctx.click(result[0].x, result[0].y)
    finally:
        ctx._reward_panel=None
    if vars(ctx).get("_reward_quote") is not None:
        record_reward(ctx,"rw_unsent")
        raise RuntimeError("未发出领奖按键，未扣减计划")
    record_reward(ctx,"rw_sent")
    from devtools import energy_clock
    energy_clock.observe(ctx,result[1],pending=True)
    ctx.log(f"已按下{'双份' if amount==60 else '单份'}领取，精力 {result[1]}/240，预计领取后 {result[1]-amount}/240")
    # 只观察本次左键的结果，不再调用选行或报价。标题和退出按钮须在同一前台连续两帧都成立。
    ctx._reward_result=None
    until=time.monotonic()+12
    attempt=0
    previous_epoch=None
    while time.monotonic()<until:
        ctx.wait(.095)
        frame=duel.sample(ctx)
        if frame is None:
            previous_epoch=None
            continue
        attempt+=1
        # 有效帧第五次仍没读清时扩大局部，之后每七帧连续补两次，慢加载也保留双帧复查的机会。
        page=result_page(frame,expanded=attempt%7 in (5,6))
        # 费用按下后的旧报价页有固定的“请确认是否领取”。只排除看护已经核准过的这一处完整说明。
        # 若还有其他确认提示立即停下；只有原说明时本帧作废，绝不当作成功依据，更不重新点选。
        old=page.safe().only(("可消耗精力领取对应奖励，请确认是否领取",),(605,342,945,406))
        checked=vision.Page(tuple(t for t in page.labels if t is not old)) if old else page
        if checked.blocking_notice():
            record_reward(ctx,"rw_notice")
            raise RuntimeError("历练结算出现其他提示，保留本次收据，不重发领取")
        ctx.check()
        if old or not field.target(page,"book_exit") or frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
            previous_epoch=None
            continue
        if previous_epoch==ctx.frame_epoch:
            ctx._reward_result=(frame,page)
            # 只说明两帧出现成功回执，余额和份数仍以原有独立核账结果为准。
            record_reward(ctx,"rw_received")
            break
        previous_epoch=ctx.frame_epoch
    else:
        record_reward(ctx,"rw_unconfirmed")
        raise RuntimeError("未看到历练成功，保留本次收据，不重发领取")
    # 实机成功页会隐藏编号。只把本次左键的成功回执交给本轮控制器，不把它跨进程保存为授权。
    if vars(ctx).get("_sent") is True and vars(ctx).get("_payment") is token:
        ctx._reward_success=token
    if quota is None:
        # 单份按约定停在成功页，无后续退出步骤。只登记看到成功页，不能声称精力差值已核对。
        receipts.finish(ctx,token)
    return "已核实历练成功回执，未复读精力差值，未点击再来一次"
