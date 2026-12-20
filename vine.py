"""红藤秘弈单局控制器。根据当前帧的牌面、实机标定和本局收据判断，输入须经过前台复核。"""
import re
import time
from engine import table_fields
from engine.table_fields import ChangingTable, PLAY, DROP, NEXT_ROUND, clean as _text

import cv2

import desktop
from engine import bonus_rules,gambit_roles,gambit_rules,direction,growth,hand_vision as recog,hand_policy as strategy, vine_ui,tutorial,market,vine_speed
from vision import FrameChanged, Label, Page, scan, unchanged


# 国服实机有八级包厢。旧版三档文本仍可识别，不自动跨角色、解锁、购买或进入红藤尽头。
DIFFICULTIES = vine_ui.DIFFICULTIES
ROOM_CHOICES = vine_ui.ROOM_CHOICES
# 四阶 12 回合约需 11 分钟。为更长的包厢、计分和加载预留整局上限，单步等待仍单独计时。
SESSION_SECONDS = 36 * 60



class UnsentHand(RuntimeError):
    """尚未做出手牌操作，重新读取发牌结果并重新计算整手。不得用于点击后的异常。"""





def hand(frame, *, pure=False):
    """返回带位置、选中状态的有序手牌。少牌、模糊、重复或未确认花色时拒绝操作。"""
    last_count = recog.LAST_N[0]
    rgb=cv2.cvtColor(frame,cv2.COLOR_BGR2RGB)
    cards=recog.read_hand(rgb,pure=True) if pure else recog.read_hand(rgb)
    # 新识别器已经一次性处理抬高和重叠。拒识时保留上次张数，避免连续重复读相同画面。
    if (not 5 <= len(cards) <= 12 or not pure and len({c["card"] for c in cards}) != len(cards)
            or any(c["rank_conf"] < .8 or c["suit_conf"] < .60 for c in cards)):
        # 发牌动画只露出几张牌时不能用这次的错误张数覆盖上一帧的基准。
        recog.LAST_N[0] = last_count
        raise ChangingTable("无法可靠识别全部手牌，未操作")
    if pure:
        for card in cards:
            card["pure"]=True
    return cards


def signature(cards):
    """返回从左到右的牌面和从 1 起算的选中序号，以便在新截图上复核。"""
    return ([c["card"] for c in cards],
            {i for i, card in enumerate(cards, 1) if card["selected"]})


def selected_cards(frame, original):
    """返回当前画面相对原手牌抬起的序号，牌角、花色或位置有疑问时返回 None。"""
    return recog.checked_selection(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB), original)


def _hand_count(page, cards):
    """根据当前光学计数核验整手识别的数量，页面不含牌面时不推测手牌。"""
    table_fields.check_size(page,len(cards))


def decision(page):
    """识别牌局内可执行的唯一操作，返回类别及对应按钮。未知页面不发输入。"""
    if page.has("补充", "行程不足", "购买铁币", "铁币不足", "充值", "兑换", "确认", "取消", "支付",
                "登录", "是否使用", "是否购买", "解锁条件", "未解锁", "锁定中", "不可用"):
        raise RuntimeError("牌局出现资源、锁定或确认提示，已停止")
    # 普通商店会同时列出商品的购买按钮。只忽略这些价格标签，断网、登录与付费弹窗仍须拦截。
    shop = page.has("桌边服务") and page.has("下一回合")
    if shop:
        vine_ui.shop_content(page).safe()
    else:
        page.safe()
    # 结算字样也可能透过网络弹窗显示。先做异常检查，避免把中断错误报告为正常完局。
    if page.has("领取奖励", "竞秘失败", "重新挑战", "红藤尽头", "竞秘胜利", "结算") or vine_ui.report(page):
        return "结算", None
    if (shop and page.has("领取")) or any(_text(item) == "确定" for item in page.labels):
        raise RuntimeError("画面仍有领取或确认提示，未继续")

    # 切换回合时横幅会短暂覆盖牌桌和上一页的商店。命中两处完整文字才按已标定的空白位置。
    if page.has("回合开始") and page.has("对手得分"):
        # 国服中央人物会摆动，直接核对下方继续文字与回合编号，不能把人物当静止按钮复查。
        if page.has("点击空白处继续") or page.has("胜利奖励"):
            close=page.only(("点击空白处继续",),(870,929,1050,1002))
            numbers=[i for i in page.labels if re.fullmatch(r"回合[0-9]{1,2}/[0-9]{1,2}",_text(i))
                     and i.confidence>=.65 and 364<i.x<530 and 542<i.y<613]
            if close and len(numbers)==1 and not page.has("行程","领取","放弃"):
                return "回合开始",close
            return "等待",None
        return "回合开始", Label("回合开始", 960, 300)
    if page.has("胜利奖励") and page.has("秘密线索"):
        if page.has("竞秘成功","点击空白处继续"):
            # 国服实机局内小回合只显示局内线索。剩余行程、领取、放弃或未结束教学不能按空白处。
            if page.has("行程","领取","放弃","消耗","点击任意处继续"):
                raise RuntimeError("胜利页还有其他操作，未继续")
            close=page.only(("点击空白处继续",),(870,929,1050,1002))
            # 第四次出牌取胜时少了剩余次数行。只凭同一回合、左侧胜利、右侧线索及奖励区核实。
            # 右上有费用或只有残缺文字时不能回落到旧版中间的空白位置。
            rounds=[t for t in page.labels if 364<t.x<530 and 542<t.y<613 and t.confidence>=.65
                    and re.fullmatch(r"回合[1-9][0-9]?/[1-9][0-9]?",_text(t))]
            # 线索栏目左侧的“+”在闪光时会和文字合并，括号则可能单侧读成半角。先统一全半角。
            bonus=Page(tuple(Label(_text(t).lstrip("+→"),t.x,t.y,t.confidence)
                             for t in page.labels if 1250<t.x<1495 and 415<t.y<589))
            # 最后一次出牌取胜的现场，左侧箭头有时与“胜利奖励”合并。仍要求同位奖励栏、回合和继续提示。
            last=(len(rounds)==1 and bonus.only(("胜利奖励","→胜利奖励"),(1252,474,1395,526))
                  and bonus.only(("[秘密线索]获得","【秘密线索】获得","[秘密线索获得"),(1273,416,1492,483))
                  and bonus.only(("额外线索(最高5)",),(1258,519,1449,587)))
            passed=page.only(("竞秘成功",),(361,483,548,558))
            return ("胜利奖励",close) if close and passed and (last or page.has("剩余出牌次数")) else ("等待",None)
        return "胜利奖励", Label("胜利奖励", 960, 250)
    if page.has("难度", "红藤秘弈", "竞秘规则"):
        start = page.only(("开始竞秘",), table_fields.START)
        if start:
            return "开始竞秘", start
        # 角色选择只接受「已通关 n/3」和唯一挑战按钮。不得把其他副本的挑战入口当成竞秘。
        challenge = page.only(("挑战",), table_fields.CHALLENGE)
        if (challenge and page.has("红藤秘弈", "竞秘规则")
                and any(re.fullmatch(r"已通关:?[0-3]/3", _text(item))
                        and item.confidence >= .65 for item in page.labels)):
            return "进入难度页", challenge
    if shop:
        # 这里只定位下一回合，不从整页识别结果直接购买或刷新。
        button = page.only(("下一回合",), NEXT_ROUND)
        if button:
            return "下一回合", button
        raise RuntimeError("桌边服务界面未确认，未操作")
    if page.vine():
        return "牌桌", None
    return "等待", None


def _lobby(page, difficulty, *, switched=False,frame=None,chapter=0):
    """用户明确要求难度时，只点有唯一文字的选项，只有画面能确认选中项才允许开始。"""
    # 五阶首局的说明在发牌后才出现，底层仍可能露出商店或出牌按钮。先处理遮罩，未读齐只等待。
    if topic:=vine_ui.guide_topic(page):
        if not (close:=vine_ui.guide(page,frame)):
            return "等待",None
        return ("包厢说明" if topic=="难度" else vine_ui.GUIDE_STEP),close
    page=vine_ui.shop_labels(page,frame)
    if vine_ui.shop_transition(page):
        return "等待",None
    # 实机关卡页必须通过当前角色的三行或八行检测，不能回落到旧版的通用开始按钮。首次挑战只打开难度选择。
    if page.has("关卡选择"):
        state=vine_ui.room(page,frame)
        if not state or chapter and state.chapter!=chapter:
            # 角色切换时数字与角色名不一定同时出现。沿用入口的短暂轮询，绝不照原位置按开始。
            return "等待",None
        wanted=vine_ui.wanted_room(difficulty,state)
        if wanted is None:
            raise RuntimeError("当前角色已全部通关，未重开")
        if wanted>state.available:
            raise RuntimeError(f"包厢 {difficulty} 未解锁，未降级或开局")
        if state.progress and state.selected!=wanted:
            raise RuntimeError("该角色已有其他难度的进度，未结束原局")
        if (hint:=vine_ui.instruction(page)):
            return "关卡说明",hint
        if state.selected==wanted:
            return "开始竞秘",state.start
        if switched:
            # 实机点击后旧金框可能仍停留一帧，回到有时限的只读等待，绝不第二次点击。
            raise vine_ui.Moving("难度切换尚未确认，未重复操作")
        return "选择难度",Label("难度"+DIFFICULTIES[wanted-1],164,vine_ui.center(wanted))
    if frame is not None and page.has("秘密交易") and (button:=vine_ui.opponent(page,frame)):
        return "进入难度页",button
    if (tip:=vine_ui.lesson(page)):
        return tip
    if (step:=vine_ui.directed(page,frame)):
        return step
    kind, button = decision(page)
    if kind != "开始竞秘" or difficulty is None:
        return kind, button
    if difficulty==vine_ui.HIGHEST:
        raise RuntimeError("未读齐当前角色的包厢，不能确认最高已解锁难度，未开局")
    active, options = [], []
    for item in page.labels:
        word = _text(item)
        marked = re.fullmatch(r"(?:当前|已选|已选择|选中)难度:?(I{1,3})", word)
        option = re.fullmatch(r"(?:难度:?)(I{1,3})", word)
        if marked or option:
            if item.confidence < .65:
                raise RuntimeError("难度文字置信度不足，未开局")
            if marked:
                active.append(marked[1])
            else:
                options.append((option[1], item))
    # 初次打开且只有一个难度标题时可直接读取。刚切换过的多档页面可能出现文字缺失，
    # 此时哪怕只剩目标一项，仍必须等到明确的选中标记，不能把残留选项当作回执。
    if len(active) > 1 or len(set(k for k, _ in options)) != len(options):
        raise RuntimeError("难度选择不唯一，未开局")
    current = active[0] if active else (options[0][0] if len(options) == 1 and not switched else None)
    if current == difficulty:
        return kind, button
    candidates = [item for value, item in options if value == difficulty]
    if len(options) >= 2 and len(candidates) == 1:
        return "选择难度", candidates[0]
    raise RuntimeError(f"未能核实难度 {difficulty}，未开局")


def status(page):
    """读取回合、双方分数和剩余机会。冲突的同名数据、零回合或非法数字不能作为目标。"""
    def unique(pattern, message):
        """同名数字必须一致，低分或无法核实的字段不能覆盖另一个候选。"""
        values = []
        for item in page.labels:
            found = re.fullmatch(pattern, _text(item))
            if found:
                if item.confidence < .65:
                    raise ChangingTable(message)
                values.append(found.groups())
        if not values:
            raise ChangingTable(message)
        if len(set(values)) != 1:
            raise RuntimeError(message)
        return values[0]



    current, total = unique(r"回合:?([0-9]{1,2})/([0-9]{1,2})", "未读清回合，未出牌")
    if not 1 <= int(current) <= int(total):
        raise RuntimeError("回合数冲突，未出牌")
    plays = int(unique(r"出牌(?:次数)?:?([0-7])", "未读清剩余出牌次数，未出牌")[0])
    drops = int(unique(r"弃牌(?:次数)?:?([0-7])", "未读清剩余弃牌次数，未出牌")[0])
    me, target = table_fields.scores(page)
    if target < 100:
        raise RuntimeError("目标分尚未确认，未出牌")
    if not plays or me >= target:
        raise ChangingTable("等待本回合结算，未出牌")
    return f"{int(current)}/{int(total)}", me, target, plays, drops


def _selection(ctx, original, selected, last=None):
    """等待本次点击抬起目标牌，返回核对后的画面。只等上一帧过渡，不补点或自动重置。"""
    # 本机合成扩展牌单帧识别通常小于 100 毫秒。动画过渡最多留 1.8 秒并限制截图次数。
    deadline = time.monotonic() + 1.8
    for _ in range(16):
        ctx.check()
        frame = ctx.frame()
        seen = selected_cards(frame, original)
        if seen == selected:
            return frame
        if seen is None and last is None and not selected:
            # 发牌时八个点数和花色可能已经可读，牌列仍在滑动。仅第一张尚未点击时才更新整手坐标。
            # 全手牌顺序、抬起状态与新牌角检查必须都相同。已经发过选择动作时绝不这样重算。
            try:
                settled=hand(frame,pure=True) if original[0].get("pure") else hand(frame)
            except ChangingTable:
                settled=None
            if (settled and signature(settled)==signature(original) and selected_cards(frame,settled)==set()):
                original[:]=settled
                return frame
        if seen is not None and (last is None or seen != selected-{last}):
            raise RuntimeError("选中手牌与计划不一致，已停止选择")
        if time.monotonic() >= deadline:
            break
        # 截图已经会推进一帧，短等只用于避免在同一渲染帧内忙轮询。
        ctx.wait(.035)
    if last is None and not selected:
        raise UnsentHand("发牌动画未稳定，尚未选牌")
    raise RuntimeError("未确认手牌变化，未重复点击")


def _verify_submit(ctx,frame,button):
    """返回同一次按钮检查的新帧。金色出牌按钮核对笔画，弃牌和普通页面保留完整像素检查。"""
    if button.text!="出牌":
        return unchanged(ctx,frame,button)
    fresh=ctx.frame()
    if vine_ui.ink(frame,fresh,button):
        return fresh
    # 暗底旧版和离线回放不一定有金底黑字，但不能让文字变化通过。均按同一对画面判断。
    x,y=button.x,button.y
    roi=(slice(y-24,y+25),slice(x-72,x+73))
    if (frame[roi].mean(2)<105).mean()>.55 and cv2.absdiff(frame[roi],fresh[roi]).mean()<=14:
        return fresh
    raise FrameChanged("出牌按钮的笔画发生变化，未提交")


def _matching_plan(page,best,selected,indices,count):
    """只接手张数清楚的完整手牌，中央牌型、实际数量、容量和已抬起位置都要吻合本次计算。"""
    names=[t for t in page.labels if 823<t.x<1094 and 85<t.y<134 and "级" in t.text]
    return (8<=count<=12 and selected==set(indices) and len(names)==1 and names[0].confidence>=.65
            and re.fullmatch(re.escape(best["牌型"])+r"[1-9][0-9]?级",_text(names[0]))
            and page.only((f"{count}/{count}",),(925,983,1005,1028)) is not None)


def _confirm_hand(ctx,expected,first,region,original,chosen,*,frame=None,held=None):
    """复核本手牌的操作。选牌前确认全手，提交前只重读已抬起的组合，重读期间绝不发送键鼠。"""
    submitting=frame is not None
    # 一次遮罩、按钮扫光或单帧漏字最多追加四张新画面。分数和牌面确实变化时不重选、不自动重置。
    for attempt in range(5):
        ctx.check()
        if attempt:
            ctx.wait(.065)
        current=frame if not attempt and submitting else ctx.frame()
        try:
            page=vine_ui.counters(scan(current),current)
            # 发牌和说明有先后顺序。还没有选任何牌时丢弃旧计划，完整教学由主循环重新核对。
            if not submitting and not chosen and vine_ui.guide_topic(page):
                page.safe()
                raise UnsentHand("发牌后出现红藤教学，尚未选牌")
            if decision(page)[0]!="牌桌":
                raise RuntimeError("已离开牌桌，未继续选牌或提交")
            button=page.only((first.text,),region)
            if not button:
                raise ChangingTable("等待本手按钮出现")
            if not first.near(button) or status(page)!=expected:
                raise RuntimeError("牌面、分数或按钮不一致，未选牌或提交")
            _hand_count(page,original)
            if held and not _matching_plan(page,held[0],chosen,held[1],len(original)):
                raise RuntimeError("已选牌型与本手计划不符，未提交")
            if not submitting:
                latest=hand(current,pure=True) if original[0].get("pure") else hand(current)
                if signature(latest)!=([c["card"] for c in original],chosen):
                    if not chosen and not signature(latest)[1]:
                        # 第三包厢发牌时相同的位置可能先读成临时点数。两次均无抬牌才可丢弃旧方案。
                        raise UnsentHand("发牌过程中点数或花色有变化")
                    raise RuntimeError("手牌内容或选中状态已改变，未选牌")
                if not chosen:
                    original[:]=latest
                return button
            fresh=_verify_submit(ctx,current,button)
            raised=selected_cards(fresh,original)
            if raised is None:
                # 阿芙首关实机抬起的 J 在扫光时图形会变化。漏读只重看，不重选这五张牌。
                raise ChangingTable("牌角被扫光短暂遮住，等原组合稳定")
            if raised!=chosen:
                raise RuntimeError("提交前已选位置改变，未出牌")
            return button
        except (ChangingTable,vine_ui.Moving,FrameChanged) as exc:
            # 只重读已按步骤的结果。支付、未知弹窗、F9、失焦、重复目标等异常继续向上抛出。
            if attempt==4:
                raise RuntimeError(f"本手多次重读仍不一致，未重复点击。{exc}") from exc
            if not attempt:
                ctx.log("提交前保留已选手牌，重读次数和按钮" if submitting else "牌桌文字正在变化，重新核对本手")


def _pick(ctx,frame,original,selected,index):
    """点击尚未抬起的一张牌。整手方案已核实，每次只绑定本张，点击后的确认由 _selection 完成。"""
    from devtools import screen_guard
    card=original[index-1]
    target=(card["x"],card["y"])
    if not isinstance(ctx,desktop.Controller):
        ctx.click(*target)
        return
    # 发牌动画可能覆盖一瞬间的牌角。只有还没按下时能重新看这一手，已抬起的位置不再点击。
    for attempt in range(4):
        ctx.check()
        ctx._hand_step=(frame,tuple(original),frozenset(selected),index)
        try:
            ctx.click(*target)
            return
        except screen_guard.NavChanged:
            if attempt==3:
                break
        finally:
            ctx._hand_step=None
        frame=_selection(ctx,original,selected)
    raise RuntimeError("牌桌没有回到原手牌，已保留已选组合")


def play(ctx, frame, page, state, *, original=None,reading=None):
    """计算一次出牌或弃牌。允许复用同一帧已识别的未选手牌，每一帧新图都重新核对。"""
    if original is None:
        original = hand(frame,pure=True) if state.get("pure") else hand(frame)
    _hand_count(page, original)
    cards, selected = signature(original)
    # 同一进程切回时核对上次已经按过的位置。用户自行选牌时仍只允许显式接手完整组合。
    interrupted=state.get("selecting")
    if selected and not interrupted and not state.get("resume_selection"):
        raise RuntimeError("已有选中的手牌，请先取消选择")
    # 主循环已经从同一张核实过的界面读过一次轮次和次数，不重复解析旧帧。
    round_no, me, target, plays, disc = status(page) if reading is None else reading
    if round_no != state.get("round"):
        gambit_rules.observe(state,round_no,target,plays,disc,len(cards))
        state.update(round=round_no, seen=[])
        # 只记录回合与统计量。用实局核实牌组分布，不输出牌面顺序、游戏账号或画面原文。
        faces=sum(card[0] in "JQK" for card in cards)
        suits=len({card[1] for card in cards})
        copies=len(cards)-len(set(cards))
        ctx.log(f"起手记录 · {round_no} · {len(cards)} 张 · 人物 {faces} 张 · {suits} 色 · "
                f"同码额外 {copies} 张 · 可出 {plays} 可弃 {disc}")
        ctx.vine_round=round_no
    state.update(plays=plays, disc=disc, last_play=plays == 1, check=ctx.check)
    # 只有玩家预先选过的完整手牌需要保留原选择。没有抬牌的接手照常择优，切窗后会得到同一方案。
    if not selected:
        state["resume_selection"]=False
    action, indices, best = strategy.plan(cards, state, target-me)
    if (action not in ("play", "discard") or not 1 <= len(indices) <= 5
            or any(type(i) is not int or not 1 <= i <= len(cards) for i in indices)
            or len(set(indices)) != len(indices) or (action == "discard" and disc == 0)):
        raise RuntimeError("选牌结果异常")
    label, region = ("出牌", PLAY) if action == "play" else ("弃牌", DROP)
    expected=(round_no,me,target,plays,disc)
    if interrupted:
        # 按最新一帧重新算牌。牌序、剩余次数、当前已抬起的集合和动作有一个变化即停止。
        stamp,previous_cards,previous_action,positions,raised=interrupted
        if (stamp!=expected or tuple(cards)!=previous_cards or previous_action!=action
                or tuple(indices)!=positions or selected!=raised or not selected.issubset(indices)):
            raise RuntimeError("切回后手牌或已选位置变化，未重选或提交")
        ctx.log(f"已核实同一手，保留 {len(selected)} 张已选牌，只继续尚未发送的操作")
    # 主动接手时允许补足未选完的同一组牌。特别是扩容后第九张挡住牌角时，
    # 已抬起的四张若全在本次重算的五张里，只补第五张。分数、回合或牌序变化仍走原校验。
    partial=(bool(selected) and not interrupted and state.get("resume_selection")
             and selected<set(indices) and len(cards)>=8)
    held=bool(selected) and not interrupted and not partial
    if partial:
        ctx.log(f"原有 {len(selected)} 张均符合新计划，仅补选 {len(indices)-len(selected)} 张")
    if held:
        if action!="play" or not _matching_plan(page,best,selected,indices,len(original)):
            raise RuntimeError("已有选中的手牌与当前出牌计划不符，未重置或代弃")
        # 仅明确接手的第一帧允许保留原来的选牌，后续均要求未选择的牌面。不得再点一遍已抬起的牌。
        base=max(t["y"] for t in original)
        original=[dict(t,y=base,selected=False) for t in original]
        ctx.log("已选手牌与重算牌型完全一致，复核后只提交一次")
    elif (partial or interrupted) and selected:
        # 仍用新图的横坐标。纵向基线取未抬起的手牌，不能沿用切窗前的鼠标位置。
        base=max(t["y"] for t in original)
        original=[dict(t,y=base,selected=False) for t in original]
    state["resume_selection"]=False
    # 算法运行后再读一帧，避免动画、切页或数值误读。每次选择复用第一帧未选牌的几何基准。
    ctx.check()
    first_button = page.only((label,), region)
    if not first_button:
        raise RuntimeError("当前手牌没有唯一的操作按钮，未选牌")
    proof=(best,indices) if held else None
    _confirm_hand(ctx,expected,first_button,region,original,selected,held=proof)
    final_frame=_selection(ctx, original, selected)
    # 记录可复核的分差和选择理由，不把本地预估当成实际得分。弃牌时另列补牌后估计。
    detail=best.get("理由","")
    if "补牌估分" in best:
        hits,samples=best["达标样本"]
        detail+=f" · 补牌均值 {best['补牌估分']} · {hits}/{samples} 个样本达到 {best['补牌目标']}"
    ctx.log(f"第 {round_no} 回合 · {label} {indices} · {best['牌型']}估分 {best.get('分数','?')} "
            f"· 差 {target-me} · 可出 {plays} 可弃 {disc} · {detail}")
    if vars(ctx).get("vine_focus") is not None and not held:
        # selected 是同一个集合。点击已送出后先登记位置，切回时只用它核对，不作盲点依据。
        state["selecting"]=(expected,tuple(cards),action,tuple(indices),selected)
    for idx in (() if held else indices):
        if idx in selected:
            continue
        ctx.check()
        _pick(ctx,final_frame,original,selected,idx)
        selected.add(idx)
        final_frame = _selection(ctx, original, selected, idx)
    button=_confirm_hand(ctx,expected,first_button,region,original,selected,frame=final_frame,held=proof)
    ctx.check()
    ctx.click(button.x, button.y)
    state.pop("selecting",None)
    state["seen"].extend(cards[i-1] for i in indices)
    state["last_action"] = action
    if action=="play":
        # 仅在真正提交出牌后累计熟用牌型。重新识别、预估和弃牌都不作为商店升级依据。
        played=state.setdefault("played",{})
        played[best["牌型"]]=played.get(best["牌型"],0)+1
        # 只保留最近六次实际出牌，相当于阿芙打满两轮。换路线后，不再一直按开局的牌型花钱。
        state["recent_hands"]=(*state.get("recent_hands",()),best["牌型"])[-6:]
        state["estimate"]=best.get("分数")
        state["estimate_kind"]=best.get("牌型")
        # 按钮发出仍不保证计分完成，保留一次待核标记。F9 中断和原手牌重读均不会增加次数。
        # 按出牌当时的牌型、弃数、槽位记录可能的得分。弃牌不进入成长计算。
        bonus_rules.pending(state,best)
        if effect:=growth.effect(state,best):
            state["pending_stack"]=effect
    return round_no, me, target, plays, disc, tuple(cards)


def _advanced(old, current, action):
    """提交后必须看到同回合对应次数减少或明确进入下一回合。分数跳动不允许重复提交。"""
    previous, score, target, plays, disc, cards = old
    now, new_score, new_target, new_plays, new_disc, new_cards = current
    if previous != now:
        i, n = map(int, previous.split("/"))
        j, m = map(int, now.split("/"))
        if n != m or j != i+1:
            raise RuntimeError("回合没有按顺序推进，未继续")
        return True
    if new_target != target or new_score < score:
        raise RuntimeError("同回合目标或分数发生异常变化，未继续")
    expected = (plays-1, disc) if action == "play" else (plays, disc-1)
    return (new_plays, new_disc) == expected and new_cards != cards


def run(ctx, *, difficulty=None,resume=False,tutorial_clues=False,build_deck=False):
    """按指定包厢或接手模式打一局，默认跳过普通选购。教学指引与普通构筑分别授权。"""
    if type(resume) is not bool or (resume and difficulty is not None):
        raise ValueError("接手当前牌局时不能更换包厢")
    if difficulty==vine_ui.ADVANCE:
        raise ValueError("自动推关须先从角色列表确定本局难度")
    if difficulty is not None and difficulty not in ROOM_CHOICES:
        raise ValueError("红藤难度仅支持最高已解锁、I 至 VIII 或当前")
    # 控制器可被复用，每次开始必须先清除上一局的胜利报告。
    ctx.vine_won_report=None
    # 两种额度只存在于本局，不能因返回入口或反复识别到商店而再开局、重置预算。
    clues=tutorial.Clues(tutorial_clues)
    shop=market.Visit(build_deck)
    state = {"knowers": [], "levels": {}, "seen": [],"resume_selection":resume,"check":ctx.check,"played":{}}
    def fallback():
        """本局首次遇到加速表索引不符时告知已改用逐手计算，避免重复刷日志。"""
        if not state.get("warned_slow"):
            state["warned_slow"]=True
            ctx.log("估分表需要校正，改用逐手计算，继续当前局")
    state["batch_warning"]=fallback
    # 进度从眼前角色页传入。单独接手不得沿用上一局的人物效果。
    gambit_rules.attach(state,0 if resume else vars(ctx).get("vine_chapter_id",0))
    ctx.vine_chapter_id=state["chapter"]
    ctx.vine_tier_id=0
    ctx.vine_round=""
    if build_deck:
        state["direction"]=vars(ctx).get("build_direction",direction.AUTO)
        direction.active(state)
        ctx.log(f"普通局构筑 · {state['direction']} · 每屏最多两件，买入与更换合计不超过 {market.CAP} 则线索")
    # 进度只含策略数据，没有输入或授权。显式接手续局必须重新勾选普通构筑。
    book=vars(ctx).get("vine_book")
    history=None
    deferred=None
    # 从角色页继续游戏时，到真实牌桌或商店后再核对旧进度，入口动画不能作为恢复依据。
    lobby_record=None
    # 接手的完整支出只能靠逐笔记录核对。新货架、首手零分和空槽都不足以证明整局从未花费。
    if resume:
        ctx.auto_monthly=False
        shop.blocked=True
    if build_deck and resume:
        history=book.latest() if book is not None else None
        if history is None:
            if getattr(book,"change_pending",False):
                # 跨进程无法从旧货架推算换货次数和余额。只保留当前牌局，不从零重开选购预算。
                ctx.log("本局有上次未核实的换货，仅继续出牌，不重复换货或购买")
            else:
                ctx.log("未核实本局累计开支，只继续出牌，不购买或换货")
    if history is not None:
        # 只有同号、同窗的新格式记录可能到达这里。恢复前仍须双帧核对实有牌面或货位。
        ctx.phase="vine_restore"
        try:
            shop.restore(ctx,state,history)
            # 恢复原牌组和刷新预算，不能从历史恢复普通构筑开关或奖励授权。
            profile=book.profile
            gambit_rules.attach(state,profile.get("chapter",0),profile.get("tier",0),8)
            ctx.vine_chapter_id=state["chapter"]
            ctx.vine_tier_id=state["tier"]
            if profile.get("round"):
                state["round"]=ctx.vine_round=profile["round"]
            shop.blocked=False
        except (market.Mismatch,ChangingTable,vine_ui.Moving):
            # 进度与当前牌局不一致时继续按基础牌型打牌，不能从零重新取得选购预算。
            shop.blocked=True
            if isinstance(history,market.HandRecord) and history.badges:
                deferred=history
            ctx.log("构筑记录与当前手牌或货位不同，本局继续出牌，不再购买")
    recog.LAST_N[0] = None
    previous = last_hand = None
    idle = 0
    label_rechecks=0
    replans=0
    progress = time.monotonic()
    started=resume
    switched=character=False
    ctx.phase="vine_hand" if resume else "vine_select"
    notice=0
    # 本局只在核心循环内接管短暂失焦。前台启动、教学、领取和显式接手时的首笔账目核实均不放开。
    if vars(ctx).get("vine_focus_requested") and not tutorial_clues and not ctx.claim_attempted:
        from engine.vine_focus import ReturnToTable
        ctx.vine_focus=ReturnToTable(ctx.game,vars(ctx).get("vine_auto_focus",False))
    # 正常十二回合实测在第十回合就会用完旧的 420 帧。观察次数不能代替真实等待时长。
    deadline=progress+SESSION_SECONDS
    while time.monotonic()<deadline:
        try:
            ctx.check()
            # 焦点中断前已经发出的购买只能读回，不会再次发出。原店看不清时在下一手补核。
            if shop.pending is not None:
                shop.verify_pending(ctx,state)
                previous="构筑"
                progress,idle=time.monotonic(),0
                continue
            frame = ctx.frame()
            page = scan(frame)
            if started and clues.step(ctx,page,frame,state):
                previous="教学·临时线索"
                progress,idle=time.monotonic(),0
                state["resume_selection"]=False
                continue
            # 牌桌与上一步的遮罩淡出时会同时留下两套文字。仅等待完整的新帧，绝不向过渡页补点。
            try:
                kind, button = _lobby(page, difficulty, switched=switched,frame=frame,chapter=state["chapter"])
            except vine_ui.Moving:
                kind,button="等待",None
            if kind=="开始竞秘" and button and button.text=="继续游戏":
                # 首帧识别出旧局就收紧许可，不等确认点击。之后即使换日、切窗或转入下一关也不放开。
                ctx.auto_monthly=False
                shop.blocked=True
            if state.get("selecting") and kind not in ("等待","牌桌","结算"):
                raise RuntimeError("切回时已离开当前手牌，未交互")
            # 仅在核实新界面后更新异常阶段，过渡画面保留前一动作，便于区分等待动画和未出牌。
            if kind=="下一回合":
                ctx.phase="vine_shop"
            elif kind=="回合开始":
                ctx.phase="vine_hand"
            if lobby_record is not None and kind in ("牌桌","下一回合"):
                # 与直接接手复用同一套核对逻辑。读档会刷新画面，循环结束前不得点击本帧落点。
                ctx.phase="vine_restore"
                try:
                    shop.restore(ctx,state,lobby_record)
                except (market.Mismatch,ChangingTable,vine_ui.Moving):
                    if isinstance(lobby_record,market.HandRecord) and lobby_record.badges:
                        deferred=lobby_record
                    ctx.log("继续游戏时记录与当前局面不符，只继续出牌，不重置选购额度")
                else:
                    state.pop("from_lobby",None)
                    shop.blocked=False
                    if book.profile.get("round"):
                        state["round"]=ctx.vine_round=book.profile["round"]
                finally:
                    ctx.phase="vine_shop" if kind=="下一回合" else "vine_hand"
                lobby_record=None
                continue
            # 回合过关通常先到商店，下一轮购买前就要把上一手的成长计入已持有的知情者。
            if last_hand and kind in ("下一回合","回合开始"):
                growth.commit(state)
                # 轮末没有同轮分差，只推进确定的次数，不从胜负推断实际得分。
                for note in bonus_rules.commit(state):
                    ctx.log("成长到账 · "+note)
            # 新局或已完整复核旧支出的续局才有选购额度。教学局不混用普通构筑预算。
            if (kind=="下一回合" and started and previous!="下一回合" and not clues.spent
                    and shop.purchase(ctx,page,frame,state)):
                previous="构筑"
                progress,idle=time.monotonic(),0
                state["resume_selection"]=False
                continue
            if kind == "结算":
                ctx.phase="vine_result"
                if book is not None:
                    book.end()
                # 末轮胜利后会提供两条去向，当前还没有胜局统计或行程报价。
                if choice:=vine_ui.final_choice(page):
                    return choice
                # 五、七阶可能先出现左侧结算，右侧去向和胜利标题还在淡入。
                # 只读三帧补齐完整结果，不代选去向，也不能由此生成可领取凭据。
                if (page.has("结算","红藤尽头") and not page.has("竞秘成功","竞秘失败","领取","取消","消耗","行程")):
                    for _ in range(3):
                        ctx.wait(.08)
                        fresh=scan(ctx.frame()).safe()
                        if not fresh.has("结算","红藤尽头") or fresh.has("竞秘失败","领取","取消","消耗","行程"):
                            break
                        if choice:=vine_ui.final_choice(fresh):
                            return choice
                if (report:=vine_ui.report(page)):
                    if last_hand and page.has("竞秘成功"):
                        ctx.vine_won_report=report
                    return report+" · 已停在结算页，未领取奖励"
                if page.has("竞秘失败","竞秘成功") and not page.has("领取奖励","重新挑战"):
                    # 标题比最终统计先出现时短暂补读，不把失败和成功混成同一个正常结束。
                    title="竞秘失败" if page.has("竞秘失败") else "竞秘成功"
                    for _ in range(3):
                        ctx.wait(.08)
                        fresh=scan(ctx.frame()).safe()
                        if not fresh.has(title) or fresh.has("领取奖励","重新挑战","请确认","取消"):
                            break
                        if choice:=vine_ui.final_choice(fresh):
                            return choice
                        if report:=vine_ui.report(fresh):
                            if last_hand and fresh.has("竞秘成功"):
                                ctx.vine_won_report=report
                            return report+" · 已停在结算页，未领取奖励"
                    return title+" · 已停在结算页，未领取奖励"
                return "已到胜负或结算页面，未领取奖励"
            if kind == "牌桌":
                try:
                    page=vine_ui.counters(page,frame)
                    now = status(page)
                    current_cards = hand(frame,pure=True) if state.get("pure") else hand(frame)
                    _hand_count(page, current_cards)
                    # 一次启动只在首次完整牌桌核实倍速。实际切速后废弃旧帧，不按先前的手牌和按钮操作。
                    if vine_speed.ensure(ctx,page,frame):
                        progress,idle=time.monotonic(),0
                        continue
                    current = (*now, tuple(signature(current_cards)[0]))
                    if last_hand and not _advanced(last_hand, current, state["last_action"]):
                        kind = "等待"
                except (ChangingTable,vine_ui.Moving):
                    # 不完整牌面和胜负过渡页可以再看，但不能再出一次牌。
                    kind = "等待"
            if kind == "等待" or (kind == previous and kind != "牌桌"):
                idle += 1
                # 第 4 回合双发会逐一播放知情者效果，实机结算横幅晚于原 12 秒上限。
                # 初次加载和已提交的出牌分别留出过场时间，正常画面一出现就操作，不加入固定休眠。
                scoring=previous in ("教学·打出双发","教学·再次双发","教学·打出同族") or (
                    previous=="牌桌" and state.get("last_action")=="play")
                # 只在卡顿时解释正在等什么。三秒提示一次，长计分动画十二秒后再提示一次，不增加额外等待。
                elapsed=time.monotonic()-progress
                if idle==1:
                    notice=0
                loading=previous=="开始竞秘"
                reason=("开局载入" if loading else "出牌计分或下一手" if scoring else "弃牌后补牌" if previous=="牌桌"
                        else "下一回合开始" if previous in ("下一回合","构筑")
                        else "发牌完成" if previous=="回合开始" else "牌桌或入口稳定")
                # 读屏越快不应越早超时。只在确认新动作后重置进度，失焦和 F9 仍逐帧检查。
                # 首进四阶曾接近十二秒，允许约三倍载入波动。普通页面依然限十二秒，计分限二十九秒。
                if elapsed > (35 if loading else 29 if scoring else 12):
                    raise RuntimeError(f"牌局未确认进展，等待{reason} {elapsed:.1f} 秒后停止，未重复操作")
                if notice<2 and elapsed>=(3,12)[notice]:
                    ctx.log(f"等待{reason} · {elapsed:.1f} 秒 · 没有补点")
                    notice+=1
                ctx.wait(.065)
                continue
            if difficulty is not None and not started and kind not in ("进入难度页", "包厢说明","关卡说明", "选择难度", "开始竞秘"):
                raise RuntimeError("已在局内，不能更换难度。继续当前牌桌时请选择当前")
            if kind == "牌桌":
                try:
                    ctx.phase="vine_hand"
                    delta=None
                    if (last_hand and last_hand[0]==now[0] and state.get("last_action")=="play"
                            and state.get("estimate") is not None):
                        # 只读同回合已推进的真实分数，结算横幅或下一回合不能被当作这手的实得分。
                        delta=now[1]-last_hand[1]
                        expected=state.pop("estimate")
                        if delta==expected and state.get("estimate_kind"):
                            ctx.log(f"实得分差 · {state['estimate_kind']} · {delta} 分，符合估分")
                        if delta!=expected:
                            ctx.log(f"上手实得 {delta}，模型估分 {expected}，本手按画面分数重算")
                    # 中断点为计分或回合横幅时，等下一手真实牌桌再复核一次，完全不恢复购买权限。
                    if deferred is not None:
                        try:
                            shop.recover_scoring(ctx,state,deferred,page,frame,now)
                        except (ChangingTable,vine_ui.Moving):
                            ctx.log("接手后牌桌仍在变化，未套用历史加成")
                        deferred=None
                    # 这里只能到达已通过 _advanced 的新手牌，重复过场或同一帧不重复记账。
                    growth.commit(state)
                    for note in bonus_rules.commit(state,delta):
                        ctx.log("成长到账 · "+note)
                    # 先补核上一家店的单笔到货，确认后才纳入当前手牌和下一家店的构筑。
                    shop.confirm_hand(ctx,state,page,frame,now,current_cards)
                    shop.save_hand(ctx,page,now,current_cards,frame,stacks=growth.stacks(state),
                                   saturated=growth.stacks(state,growth.FULL),prior_slots=state.get("prior_slots",0),
                                   bonus=bonus_rules.snapshot(state))
                    ctx.phase="vine_submit"
                    last_hand = play(ctx, frame, page, state, original=current_cards,reading=now)
                    ctx.phase="vine_score" if state.get("last_action")=="play" else "vine_hand"
                except UnsentHand as exc:
                    # 只有当本手一个键都没按、且两次识别都没有选中的牌时才可走到这里。
                    # 最多丢弃四份无效计划，不重置原回合进度，不补点任何已经发出的输入。
                    replans+=1
                    if replans>4:
                        raise RuntimeError("手牌持续变化，未按旧计划选牌") from exc
                    ctx.log(f"{exc}，重新识别本手（{replans}/4）")
                    ctx.wait(.08)
                    continue
                replans=0
                started = True
            else:
                if kind in ("开始竞秘", "选择难度", "进入难度页","包厢说明","关卡说明") and started:
                    if resume:
                        raise RuntimeError("仅能接手局内牌桌，未发起新局")
                    raise RuntimeError("已执行过一局，不自动重开")
                if (kind == "选择难度" and switched) or (kind == "进入难度页" and character):
                    raise RuntimeError("入口或难度没有确认变化，不重复点击")
                # 已在最高包厢时没有切换动作，也要把首次确认的具体档位固定下来。按钮扫光后只重看这档。
                if kind=="开始竞秘" and page.has("关卡选择"):
                    chosen=vine_ui.read_rows(frame,button)
                    if not chosen:
                        raise RuntimeError("包厢行变化，未进入牌局")
                    if difficulty in (None,vine_ui.HIGHEST):
                        difficulty=DIFFICULTIES[chosen.selected-1]
                    # 优先使用本张列表实际确认的编号。下一帧及最终按下仍与这一角色绑定。
                    gambit_rules.attach(state,chosen.chapter,chosen.selected,chosen.total)
                    ctx.vine_chapter_id=chosen.chapter
                    ctx.vine_tier_id=state["tier"]
                # 两次页面和落点都一致才操作。下一步立即按画面推进，不再固定等待 1.2 至 2.6 秒。
                ctx.check()
                verify = ctx.frame()
                try:
                    match, again = _lobby(scan(verify), difficulty, switched=switched,frame=verify,chapter=state["chapter"])
                except vine_ui.Moving:
                    # 教学页的扫光会让第二帧部分变淡，等待下一对图像，不往当前帧发任何指令。
                    if time.monotonic()-progress>12:
                        raise RuntimeError("教学画面没有稳定，未继续")
                    ctx.wait(.055)
                    continue
                if (match=="等待" and kind in ("胜利奖励","回合开始","下一回合","包厢说明",vine_ui.GUIDE_STEP)
                        and time.monotonic()-progress<=12):
                    # 第二帧仍在播放计分或光效，只允许从零核验这三种不消耗的导航，不沿用原落点。
                    ctx.wait(.055)
                    continue
                if (kind in ("回合开始","胜利奖励") and match==kind and not button.near(again)
                        and label_rechecks<4):
                    # 第五回合实测可能先读到横幅，再出现底部“点击空白处继续”。两个落点均丢弃，
                    # 取全新的一对画面。只限未发出操作的同类横幅，不扩大其他确认框的点击范围。
                    label_rechecks+=1
                    ctx.log(f"{kind}按钮正在显现，重新核实位置（{label_rechecks}/4）")
                    ctx.wait(.055)
                    continue
                if match != kind or not button.near(again):
                    # 关卡和大厅按钮扫光时，同一处文字可能只缺一帧。输入尚未发送，回到新帧重新识别。
                    if (not started and kind in ("开始竞秘","选择难度","进入难度页","关卡说明")
                            and match in (kind,"等待") and time.monotonic()-progress<=25):
                        if not label_rechecks:
                            ctx.log("入口按钮正在显现，继续识别原档位")
                        label_rechecks+=1
                        ctx.wait(.05)
                        continue
                    raise RuntimeError("牌局页面正在变化，未点击")
                label_rechecks=0
                if kind=="教学·调整顺序":
                    ctx.log(kind)
                    vine_ui.reorder(ctx)
                    # 实际图标双帧确认之后再更新算法。第五轮让加法先于乘法，接手时同样有效。
                    tutorial.reordered(state)
                    started=True
                    previous=kind
                    progress,idle=time.monotonic(),0
                    continue
                if kind=="教学·再次双发":
                    # 接手时若已经完成金蓝换位，此处两次读到了第五轮指引、指定手牌和知情者颜色。
                    tutorial.reordered(state)
                if not vine_ui.guided_submit(ctx,verify,again,kind):
                    try:
                        # 胜利或开局的空白提示已经由两帧同位文字确认。使用刚识别的第二帧供输入层核对，
                        # 避免第三张横幅动画只看笔画通过，随后漏读右侧文字而把已获胜的牌局判成离场。
                        if kind not in ("胜利奖励","回合开始") or again.text!="点击空白处继续":
                            unchanged(ctx, verify, again)
                    except FrameChanged:
                        # 第五回合胜利页淡出后，下一回合按钮会扫光。只对未发送过的无消耗导航
                        # 重新识别两次整页和一次落点，绝不沿用旧位置。出牌、消费、急停等不重试。
                        start_glint=(kind=="开始竞秘" and not started and not resume and page.has("关卡选择"))
                        if (kind not in ("下一回合","回合开始","胜利奖励","包厢说明",vine_ui.GUIDE_STEP) and not start_glint
                                or time.monotonic()-progress>12):
                            raise
                        ctx.wait(.055)
                        continue
                ctx.check()
                # 记录实际识别的关闭方式，便于区分教学的“跳过”和结算页保留奖励。
                detail=f" {difficulty}" if difficulty and kind in ("选择难度", "开始竞秘") else ""
                if kind in ("包厢说明",vine_ui.GUIDE_STEP):
                    detail=f" · {again.text}"
                # 继续旧局不清除原来的构筑记录，也不点击左边的结算。本次商店仍要与实有知情者数量一致。
                ongoing=kind=="开始竞秘" and again.text=="继续游戏"
                if ongoing:
                    ctx.auto_monthly=False
                    shop.blocked=True
                ctx.log(("继续游戏" if ongoing else kind)+detail)
                if kind=="开始竞秘" and state["chapter"]:
                    deck=gambit_rules.deck(state)
                    ctx.log(f"牌组 · {deck.role} · {deck.name} · 基础{deck.plays}出 / {deck.hand}张 / {deck.slots}位")
                    ctx.log("牌组策略 · "+gambit_roles.describe(state["chapter"]))
                if kind in ("包厢说明",vine_ui.GUIDE_STEP):
                    # 说明可能出现在选牌途中。暂时只允许关闭当前说明，不能借牌桌的输入许可点教学。
                    last_phase=ctx.phase
                    ctx.phase="vine_guide"
                    try:
                        ctx.click(again.x,again.y)
                    finally:
                        ctx.phase=last_phase
                elif kind in ("开始竞秘","选择难度") and page.has("关卡选择"):
                    # 临时保存实际角色和经过两次核实的目标，不能在切回以后借用另一位角色的同名按钮。
                    ctx._vine_room_target=(state["chapter"],again,difficulty)
                    try:
                        ctx.click(again.x,again.y)
                    finally:
                        ctx._vine_room_target=None
                else:
                    ctx.click(again.x, again.y)
                if kind=="开始竞秘" and again.text=="开始竞秘":
                    # 点击一经发出，先记已开局。松键后若立刻失焦，恢复时也不能再按开始或误判为局内换难度。
                    started=True
                    previous=kind
                    if book is not None:
                        book.end()
                    # 只有双帧同名的真实新开局才从零计费。此时失焦保留禁止选购，重新看牌后只出牌。
                    ctx.check()
                    shop.blocked=False
                if kind=="下一回合":
                    shop.leave()
                if ongoing:
                    # 原进度可能由玩家手动打出。只有同角色、同包厢且实读货位或手牌吻合的记录才可解锁。
                    state["from_lobby"]=True
                    if build_deck:
                        saved=book.latest() if book is not None else None
                        if getattr(book,"change_pending",False):
                            ctx.log("本局有上次未核实的换货，仅继续出牌")
                        elif saved is None:
                            ctx.log("未核实本局累计开支，只继续出牌，不购买或换货")
                        else:
                            profile=book.profile
                            if (profile.get("chapter",0) in (0,state["chapter"])
                                    and profile.get("tier",0) in (0,state["tier"])):
                                lobby_record=saved
                            else:
                                ctx.log("存档角色或包厢不同，只继续出牌，不套用其他角色的进度")
                state["resume_selection"]=ongoing
                if kind == "选择难度":
                    switched = True
                    # 两帧选中同一目标才会到这里。钉住具体包厢，等待切换期间不因闪烁改打低档。
                    if difficulty==vine_ui.HIGHEST:
                        difficulty=again.text.removeprefix("难度")
                elif kind == "进入难度页":
                    character = True
                elif kind in ("包厢说明","关卡说明"):
                    ctx.log("已确认红藤教学，继续核对关卡")
                elif kind==vine_ui.GUIDE_STEP:
                    # 不重置已选包厢、本局预算或出牌记录。首次倍速检查若被遮住，留到完整牌桌再核实。
                    vine_speed.after_guide(ctx)
                    started=True
                else:
                    started = True
            previous = kind
            progress, idle = time.monotonic(), 0
        except desktop.FocusChange:
            # 重进本轮观察，保留构筑、已出手牌、商店余额与回合次数。暂停只中断旧画面，
            # 不重置整局时限，不重开，不重复已经发出的操作。
            gate=vars(ctx).get("vine_focus")
            if gate is None:
                raise
            gate.resume(ctx)
            recog.LAST_N[0]=None
            progress,idle,notice=time.monotonic(),0,0
    raise RuntimeError("已达到单局时间上限，未自动重开")
