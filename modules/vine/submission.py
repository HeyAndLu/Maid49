"""比对同一手牌，选择、提交与回读均经统一控制器。"""
from modules.recovery import restart, incidents, clicks, retrying
from modules.vine import click_result, geometry
from modules.vine.reading import Step, scope
from modules.vine.strategy.submission import current_table, remember_turn, selecting_table, submission_matches
import cv2
import time
from modules.control.vision import vision
from modules.control import screen_guard
from modules.vine.strategy import table_fields, vine_ui, gambit_rules, bonus_rules, growth, hand_policy as strategy
from modules.vine.strategy.table_fields import ChangingTable, PLAY, DROP
from modules.recovery.retrying import observe, unchanged, FrameChanged
from modules.vine.table import (UnsentHand, TURN_PAGES, decision, selected_cards, status,
                                hand, signature, _hand_count, _matching_plan, counters)


def _selection(ctx, original, selected, last=None, *, expected=None,prior=None,until=None):
    """核实这一张是否抬起。原手、原抬牌集合持续未变才可补选，出弃牌没有这份许可。"""
    # 动画期间允许看到上一组抬牌。暗场、缺牌角或动画窗口结束后，用同一个只读步骤核实。
    step=Step(ctx,until=until if until is not None else time.monotonic()+15,pending=last is not None)
    # 补选后送达号已变，原只读迭代器必须作废。沿用原截止时间，只等回执，不再领五轮补读。
    frames=step.watch() if until is None else (step.take() for _ in retrying.observations(ctx,1,step.until))
    before=selected-{last} if last is not None else None
    steady=0
    for attempt,frame in enumerate(frames):
        # 抬起期间牌角会暂时被邻牌遮住。只取新帧看动画，未确认本张之前不按下一张。
        moving_until=time.monotonic()+.42
        for index in range(16 if not attempt else 1):
            if index:
                frame=step.take(.035)
            if frame is None:
                steady=0
                break
            seen=selected_cards(frame,original,refresh=True,
                                lifting=last is not None and not attempt and index<3)
            if seen==selected:
                prior=None  # 已见抬起。即使弹窗暂时挡住计分栏，也不能再点回去。
                if last is not None:
                    # 抬牌正确但弹窗盖住原桌时只等新画面，不给后续选牌或提交确认成功。
                    try:
                        if not selecting_table(ctx,frame,original,expected):
                            clicks.failed(ctx,"wrong_view",frame=frame,pending=True,expected="牌局")
                            break
                    except (ChangingTable,table_fields.ConflictingTable,vine_ui.Moving,vision.TimedOverlay) as exc:
                        clicks.failed(ctx,"read",frame=frame,error=exc,pending=True,expected="牌局")
                        break
                if not step.check() or frame is not ctx._frame:
                    break
                if last is not None and not clicks.confirm(ctx,frame=frame):
                    clicks.failed(ctx,"receipt",frame=frame,pending=True,expected="牌局")
                    break
                return frame
            if seen is None:
                steady=0
                # 边沁在抬牌过程中截到纸面半高，首帧完整牌列分析恰好耗完了动画窗口。
                # 截图时间早于分析结束，至少用一张后继新图判断是否已经抬起；不能原地等旧帧。
                if last is not None and not attempt and (index==0 or time.monotonic()<moving_until):
                    continue
                if last is None and not selected:
                    # 第一张还没按下，只允许同一组未抬起的牌在发牌结束后更新坐标。
                    try:
                        settled=hand(frame,pure=True) if original[0].get("pure") else hand(frame)
                    except ChangingTable:
                        break
                    if (signature(settled)==signature(original) and selected_cards(frame,settled)==set()
                            and step.check() and frame is ctx._frame):
                        original[:]=settled
                        return frame
                break
            if last is None or seen!=before:
                # 抬起动画中读到第三种集合，只重读原手。绝不把这张牌再点一次或改按邻牌。
                prior=None
                clicks.failed(ctx,"wrong_view",frame=frame,pending=last is not None,action="交互")
                break
            # 第一组只观察抬牌动画。之后沿用公共补读的帧，不额外抓图或等待。
            if not attempt or prior is None:
                continue
            if (not step.check() or frame is not ctx._frame or prior is not vars(ctx).get("_last_click")
                    or prior.epoch!=ctx.focus_epoch or prior.game is not ctx.game or not click_result.returned(ctx,prior)):
                prior=None
                break
            try:
                if not selecting_table(ctx,frame,original,expected):
                    prior=None
                    clicks.failed(ctx,"wrong_view",frame=frame,pending=True,expected="牌局")
                    break
            except (ChangingTable,table_fields.ConflictingTable,vine_ui.Moving,vision.TimedOverlay) as exc:
                steady=0
                clicks.failed(ctx,"read",frame=frame,error=exc,pending=True,expected="牌局")
                break
            steady+=1
            if steady>=2:
                if _pick(ctx,frame,original,before,last,expected=expected,prior=prior,until=step.until):
                    return _selection(ctx,original,selected,last,expected=expected,until=step.until)
                prior=None
    if last is None and not selected:
        raise UnsentHand("发牌动画未稳定，尚未选牌",exhausted=True)
    if last is not None:
        clicks.failed(ctx,"receipt",frame=step.frame,pending=True)
    restart.fail(ctx,"vine",frame=step.frame,error=RuntimeError("未确认手牌变化，保留原手待核"),action="交互")


def _verify_submit(ctx,frame,button):
    """原图笔画仅作快读。控件变化交给调用方在本帧重新核本手、实际按钮、数字和抬起集合。"""
    if button.text!="出牌":
        return unchanged(ctx,frame,button)
    fresh=observe(ctx)
    if fresh is None:
        raise FrameChanged("出牌复核遇到暗帧，保留已选手牌")
    if vine_ui.ink(frame,fresh,button):
        return fresh
    # 暗底旧版和离线回放不一定有金底黑字，但不能让文字变化通过。均按同一对画面判断。
    x,y=button.x,button.y
    roi=(slice(y-24,y+25),slice(x-72,x+73))
    if (frame[roi].mean(2)<105).mean()>.55 and cv2.absdiff(frame[roi],fresh[roi]).mean()<=14:
        return fresh
    raise FrameChanged("出牌按钮的笔画发生变化，未提交")


def _confirm_hand(ctx,expected,first,region,original,chosen,*,frame=None,held=None,failed=None,
                  fields_verified=False):
    """复核本手牌的操作。选牌前确认全手，提交前只重读已抬起的组合，重读期间绝不发送键鼠。"""
    submitting=frame is not None
    # 只在当前同一手内重复识别。分数和牌面确实变化时不重选、不自动重置。
    step=Step(ctx)
    frames=step.after(failed) if failed is not None else step.frames(initial=frame)
    seen_reasons=set()
    for current in frames:
        try:
            if current is None:
                raise ChangingTable("手牌画面受过场遮挡，等同一手新帧")
            page=counters(vision.recognized(current),current)
            # 发牌和说明有先后顺序。还没有选任何牌时丢弃旧计划，完整教学由主循环重新核对。
            if not submitting and not chosen and vine_ui.guide_topic(page):
                vine_ui.shop_content(page).safe()
                raise UnsentHand("发牌后出现红藤教学，尚未选牌")
            next_kind=decision(page)[0]
            if next_kind!="牌桌":
                # 算牌期间又翻页时，只有尚未选择第一张才允许放弃旧计划，回到整页判断。
                if not submitting and not chosen and next_kind in (*TURN_PAGES,"结算"):
                    raise UnsentHand("选牌前已换页")
                if next_kind=="等待":
                    raise ChangingTable("本手的抬牌动画或分数仍在变化")
                restart.fail(ctx,"vine",frame=current,error=RuntimeError("已离开牌桌，未继续选牌或提交"),action="交互")
            label=first.text if first else ("出牌" if region==PLAY else "弃牌")
            button=geometry.one(page,(label,),region)
            if not button:
                raise ChangingTable("等待本手按钮出现")
            if (first and not vine_ui.same_control(label,first,button)) or status(page)!=expected:
                if not submitting and not chosen:
                    raise UnsentHand("选牌前分数或按钮变化")
                restart.fail(ctx,"vine",frame=current,error=RuntimeError("牌面、分数或按钮不一致，未选牌或提交"),action="交互")
            _hand_count(page,original)
            if held and not _matching_plan(page,held[0],chosen,held[1],len(original),
                                           require_fields=True,verified=fields_verified):
                restart.fail(ctx,"vine",frame=current,error=RuntimeError("已选牌型与本手计划不符，未提交"),action="交互")
            if not submitting:
                latest=hand(current,pure=True) if original[0].get("pure") else hand(current)
                actual=signature(latest)
                if actual!=([c["card"] for c in original],chosen):
                    if not chosen and not actual[1]:
                        # 第三包厢发牌时相同的位置可能先读成临时点数。两次均无抬牌才可丢弃旧方案。
                        raise UnsentHand("发牌过程中点数或花色有变化")
                    restart.fail(ctx,"vine",frame=current,error=RuntimeError("手牌内容或选中状态已改变，未选牌"),action="交互")
                # 平移撤销的是这一帧，原手和原预算不变。通过本代次核验后才更新未选牌的位置。
                if not step.check() or current is not ctx._frame:
                    incidents.signal(ctx,"motion",frame=current,action="交互")
                    continue
                # 同一新帧已经核过整手及全部抬牌。保留未抬牌的实际位置，接手时也不另截一张。
                original[:]=latest
                remember_turn(ctx,current,page,original,expected)
                return button
            try:
                # 实测字框、原手、出弃次数已齐。真正按下前 same_submission 另取独立新帧核全桌。
                # 仅无边界的旧版文字需要额外比对相邻帧笔画。
                fresh=current if button.bounds else _verify_submit(ctx,current,button)
            except FrameChanged:
                # 同一手的按钮扫光会改变旧位置的笔画像素。改用当前帧的精确文字、原行和本手计数重认。
                fresh=ctx._frame
                if fresh is None or fresh is current or not step.check():
                    raise
                step.frame=fresh
                # 由 decision 先区分桌边价签与真正的支付提示，不能透过商店提交。
                visible=counters(vision.recognized(fresh),fresh)
                latest=geometry.one(visible,(label,),region)
                if (decision(visible)[0]!="牌桌" or visible.blocking_notice()
                        or not vine_ui.same_control(label,button,latest)):
                    raise
                if status(visible)!=expected:
                    restart.fail(ctx,"wrong_view",frame=fresh,expected="牌局")
                _hand_count(visible,original)
                if held and not _matching_plan(visible,held[0],chosen,held[1],len(original),
                                               require_fields=True,verified=True):
                    restart.fail(ctx,"vine",frame=fresh,action="交互")
                # 两帧均核过动作、牌桌和次数。实测按钮无需再匹配背景，旧版没有边界才比笔画。
                if latest.bounds:
                    if not geometry.at_target(latest,latest.x,latest.y):
                        raise
                elif not vine_ui.aligned_text(current,button,fresh,latest):
                    raise
                button=latest
            step.frame=fresh
            if not step.check() or fresh is not ctx._frame:
                incidents.signal(ctx,"motion",frame=fresh,action="交互")
                continue
            # 首次提交的回执帧刚由 _selection 核完原牌序与抬起集合。补图仍须重新核牌。
            if fresh is frame:
                return button
            raised=selected_cards(fresh,original)
            if raised is None:
                # 阿芙首关实机抬起的 J 在扫光时图形会变化。漏读只重看，不重选这五张牌。
                raise ChangingTable("牌角被扫光短暂遮住，等原组合稳定")
            if raised!=chosen:
                restart.fail(ctx,"vine",frame=fresh,error=RuntimeError("提交前已选位置改变，未出牌"),action="交互")
            if not step.check() or fresh is not ctx._frame:
                incidents.signal(ctx,"motion",frame=fresh,action="交互")
                continue
            return button
        except (ChangingTable,table_fields.ConflictingTable,vine_ui.Moving,FrameChanged,vision.TimedOverlay) as exc:
            # 同帧有两种读数时仅补读。明确读到另一手、另一分数或抬牌集合仍由上方拒绝。
            if isinstance(exc,FrameChanged):
                step.frame=ctx._frame if ctx._frame is not current else None
            incidents.signal(ctx,"unstable",frame=step.frame,error=exc,action="交互")
            if type(exc) is ChangingTable and str(exc) not in seen_reasons:
                seen_reasons.add(str(exc))
                if str(exc)=="无法可靠识别全部手牌，未操作":
                    ctx.log(f"手牌复核 · 本手 {len(original)} 张，未同时读清点数、花色与抬起状态，保持原选择重新定位")
                else:
                    ctx.log("手牌复核 · 计数或按钮仍在变化，保留当前选牌，等待原手新帧")
    if not submitting and not chosen:
        raise UnsentHand("选牌前读数仍在变化",exhausted=True)
    restart.fail(ctx,"vine",frame=step.frame,action="交互")


def _pick(ctx,frame,original,selected,index,*,expected=None,prior=None,until=None):
    """点击尚未抬起的一张牌。整手方案已核实，每次只绑定本张，点击后的确认由 _selection 完成。"""
    if expected is None or index in selected or not 1<=index<=len(original):
        raise RuntimeError("待选牌缺少原手或已被选中，未点击")
    ctx.check()
    sent=ctx.delivered
    bound=scope(ctx)
    def bind(image):
        # 只绑定待按的一张，重定位后原点与旧帧同步作废。
        # 卡面中心是花色读区，游戏内指针的蓝光会改变主色。选择同一牌纸中下部的空白处，
        # 从本帧实测牌边换算，只改本次按点，不挪动识别基线，也不按到邻牌的可见区域。
        proof=tuple(dict(item,press=n==index,y=min(1058,item["y"]+45) if n==index else item["y"])
                    for n,item in enumerate(original,1))
        ctx._hand_step=(image,proof,frozenset(selected),index)
        # 与看护的四元组绑定同一个对象。重定位只能重建本帧的实际点，不能更换原回合和分数。
        ctx._vine_hand_proof=(ctx._hand_step,expected,scope(ctx))
        return proof[index-1]["x"],proof[index-1]["y"]
    def locate(image):
        try:
            if current_table(image,original,expected) is None:
                return None
            marked=selected_cards(image,original,refresh=True)
            if marked is not None and marked!=selected:
                raise RuntimeError("原牌选中状态已变，未继续选牌")
            return bind(image) if marked==selected else None
        except (ChangingTable,table_fields.ConflictingTable,vine_ui.Moving,vision.TimedOverlay) as exc:
            incidents.signal(ctx,"unstable",frame=image,error=exc,action="交互",sent_count=0)
            return None
    try:
        point=bind(frame)
        if prior is not None:
            proof=ctx._vine_hand_proof
            def verify(image):
                # 临按新图已经由 screen_guard.confirm → same_hand 逐张核原牌序、实际落点、抬牌集合和本回合。
                # 仅复用这一次同一图、同一核牌凭据，不在临按后再做一遍整桌识别。
                return (image is not None and image is ctx._watch.review_frame and image is not frame
                        and ctx._vine_hand_proof is proof and ctx._hand_step is proof[0] and scope(ctx)==bound
                        and time.monotonic()<until)
            return clicks.retry_missed(ctx,frame,point,prior=prior,verify=verify)
        click_result.once(ctx,*point,pending=True,relocate=locate)
        return vars(ctx).get("_last_click")
    except screen_guard.NavChanged as exc:
        if prior is not None:
            # 公共层只会退回明确未发的补选。其余异常保留首击待核，不能转成尚未选牌。
            clicks.failed(ctx,"motion",error=exc,pending=True,expected="牌局")
            raise
        if ctx.delivered!=sent:
            incidents.signal(ctx,"receipt",error=exc,pending=True)
            raise
        if not selected and click_result.unsent(ctx,bound):
            raise UnsentHand("首张手牌临按复核耗尽，未发出选牌",exhausted=True) from exc
        restart.fail(ctx,"motion",error=exc,action="交互")
    finally:
        ctx._vine_hand_proof=None
        ctx._hand_step=None


def same_submission(ctx,frame,point):
    """临按复核同一回合的分数、次数、牌角与已抬集合。不能只凭同位置的出牌或弃牌按钮提交。"""
    claim=vars(ctx).get("_vine_submit")
    if not claim:
        ctx._watch.note_block("motion",frame,click=True,expected="牌局")
        return False
    source,expected,original,selected,button,sent,epoch=claim
    if (source is not ctx._frame or point!=(button.x,button.y) or ctx.delivered!=sent or ctx.focus_epoch!=epoch
            or ctx.frame_epoch!=epoch or ctx.focus_pending.is_set()):
        ctx._watch.note_block("motion",frame,click=True,expected="牌局")
        return False
    try:
        if submission_matches(ctx,frame,claim):
            current=button
        else:
            ctx._vine_submit_view=None
            page=current_table(frame,original,expected)
            region=PLAY if button.text=="出牌" else DROP
            current=geometry.one(page,(button.text,),region) if page is not None else None
        if (current and vine_ui.same_control(button.text,button,current) and geometry.at_target(current,*point)
                and selected_cards(frame,original)==selected):
            return True
        ctx._watch.note_block("motion",frame,click=True,expected="牌局",sent_count=0)
        return False
    except (ChangingTable,table_fields.ConflictingTable,vine_ui.Moving,vision.TimedOverlay) as exc:
        ctx._watch.note_block("motion",frame,exc,click=True,expected="牌局",sent_count=0)
        return False
    except Exception as exc:
        ctx._watch.note_block("exception",frame,exc,click=True,expected="牌局")
        raise


def play(ctx, frame, page, state, *, original=None,reading=None):
    """计算一次出牌或弃牌。允许复用同一帧已识别的未选手牌，每一帧新图都重新核对。"""
    verified=original is not None and reading is not None
    if original is None:
        original = hand(frame,pure=True) if state.get("pure") else hand(frame)
    if not verified:
        _hand_count(page,original)
    cards, selected = signature(original)
    # 同一进程切回时核对上次已经按过的位置。用户自行选牌时仍只允许显式接手完整组合。
    interrupted=state.get("selecting")
    if selected and not interrupted and not state.get("resume_selection"):
        restart.fail(ctx,"vine",frame=frame,error=RuntimeError("已有选中的手牌，请先取消选择"),action="交互")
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
        turn,total=map(int,round_no.split("/"))
        remaining=total-turn
        # 总回合以本桌分母为准，不用包厢页另读的说明推算。
        goal=gambit_rules.next_target(state)
        after=(f"后面还有 {remaining} 回合" if remaining else "本局最后一回合")
        if goal:
            after+=f" · 下轮参考 {goal}"
        ctx.log(f"牌桌 · 回合 {round_no} · 当前目标 {target} · {after}")
        # 只列本局已确认的图鉴名与入账层数，按实际槽序展示。旧槽不以估分补写身份。
        known=[]
        for item in state.get("knowers",()):
            trait="愉悦" if item.get("joy",1)>1 else "恐惧" if item.get("blue") else "狡猾" if item.get("red") else ""
            layers=item.get("stacks",item.get("earned",0))
            baseline=f"（接手时 +{item['panel_red']} 可信度）" if "panel_red" in item else ""
            known.append(trait+item["name"]+baseline+(f"（已记 {layers} 次）" if layers else ""))
        if known:
            ctx.log("牌桌 · 已知槽位顺序 · "+" → ".join(known))
        ctx.vine_round=round_no
    state.update(plays=plays, disc=disc, last_play=plays == 1, check=ctx.check)
    # 只有玩家预先选过的完整手牌需要保留原选择。没有抬牌的接手照常择优，切窗后会得到同一方案。
    if not selected:
        state["resume_selection"]=False
    initial_scope=scope(ctx)
    planning=time.monotonic()
    action, indices, best = strategy.plan(cards, state, target-me, raised=selected)
    planning_ms=round((time.monotonic()-planning)*1000)
    if (action not in ("play", "discard") or not 1 <= len(indices) <= 5
            or any(type(i) is not int or not 1 <= i <= len(cards) for i in indices)
            or len(set(indices)) != len(indices) or (action == "discard" and disc == 0)):
        restart.fail(ctx,"vine",frame=frame,error=RuntimeError("选牌结果异常"),action="交互")
    label, region = ("出牌", PLAY) if action == "play" else ("弃牌", DROP)
    expected=(round_no,me,target,plays,disc)
    if interrupted:
        # 按最新一帧重新算牌。牌序、剩余次数、当前已抬起的集合和动作有一个变化即停止。
        stamp,previous_cards,previous_action,positions,raised=interrupted
        if (stamp!=expected or tuple(cards)!=previous_cards or previous_action!=action
                or tuple(indices)!=positions or selected!=raised or not selected.issubset(indices)):
            restart.fail(ctx,"vine",frame=frame,error=RuntimeError("切回后手牌或已选位置变化，未重选或提交"),action="交互")
        ctx.log(f"已核实同一手，保留 {len(selected)} 张已选牌，只继续尚未发送的操作")
    # 主动接手时允许补足未选完的同一组牌。特别是扩容后第九张挡住牌角时，
    # 已抬起的四张若全在本次重算的五张里，只补第五张。分数、回合或牌序变化仍走原校验。
    partial=(bool(selected) and not interrupted and state.get("resume_selection")
             and action=="play" and selected<set(indices))
    held=bool(selected) and (not interrupted and not partial or bool(state.get("held_claim")))
    if partial:
        ctx.log(f"原有 {len(selected)} 张均符合新计划，仅补选 {len(indices)-len(selected)} 张")
    failed=None
    fields_verified=False
    if held:
        try:
            matches=action=="play" and _matching_plan(page,best,selected,indices,len(original),require_fields=True)
        except ChangingTable as exc:
            incidents.signal(ctx,"unstable",frame=frame,error=exc,action="交互")
            failed=frame
        else:
            if not matches:
                restart.fail(ctx,"vine",frame=frame,error=RuntimeError("已有选中的手牌与当前出牌计划不符，未重置或代弃"),action="交互")
            fields_verified=True
        ctx.log("保留原选中组合，核对完整牌型后只提交一次")
    state["selecting"]=(expected,tuple(cards),action,tuple(indices),selected)
    state["held_claim"]=held
    if selected and state.get("resume_selection") and not interrupted:
        state["resume_kept"]=frozenset(selected)
    state["resume_selection"]=False
    # 每次选择前都复核整手牌序，按当前帧重定位未抬起的目标。
    ctx.check()
    first_button=geometry.one(page,(label,),region)
    if not first_button:
        incidents.signal(ctx,"read",frame=frame,action="交互")
        failed=frame
    proof=(best,indices) if held else None
    # 正常发牌在上层已经读过牌序、计数和回合。留用同一帧实测位置；每张牌临按仍看新图。
    fresh_read=False
    if (verified and not selected and not interrupted and failed is None and first_button
            and first_button.bounds and frame is ctx._frame and ctx.frame_epoch==ctx.focus_epoch
            and initial_scope==scope(ctx)):
        remember_turn(ctx,frame,page,original,expected)
        fresh_read=ctx._vine_turn_view is not None
    if not fresh_read:
        first_button=_confirm_hand(ctx,expected,first_button,region,original,selected,held=proof,failed=failed,
                                   fields_verified=fields_verified)
    final_frame=ctx._frame
    # 记录可复核的分差和选择理由，不把本地预估当成实际得分。弃牌时另列补牌后估计。
    detail=best.get("理由","")
    if "补牌估分" in best:
        hits,samples=best["达标样本"]
        detail+=f" · 补牌均值 {best['补牌估分']} · {hits}/{samples} 个样本达到 {best['补牌目标']}"
    # 用原计算结果说明估分来源。弃牌时展示当前可出组合，不能把它当成被弃的牌或已经获得的分数。
    if action=="play" and "传闻" in best and "可信度" in best:
        detail+=(f" · 等级 {best.get('等级','?')} · 计分 {len(best.get('计分牌',()))}/{len(indices)} 张"
                 f" · 传闻 {best['传闻']:g} × 可信度 {best['可信度']:.9g}")
        # 分辨储君叠加加冕与重触发的时点，只记计分牌的分组数，不记录单张或原牌序。
        effects={item["name"] for item in state.get("knowers",())}
        if "储君之冠" in effects and effects.intersection(("加冕","奇数至上","偶数至上","安可")):
            counted=best.get("计分牌",())
            detail+=(" · 计分张数分组 "+"/".join(str(sum(c[0] in group for c in counted))
                       for group in ("KQ","A3579","2468T","JQK"))+"（KQ/奇/偶/人物）")
    if state.get("prior_slots"):
        detail+=f" · 未知旧槽 {state['prior_slots']}，仅按已知加成估计"
    detail+=f" · 决策 {planning_ms} 毫秒"
    ctx.log(f"第 {round_no} 回合 · {label} {indices} · {best['牌型']}估分 {best.get('分数','?')} "
            f"· 差 {target-me} · 可出 {plays} 可弃 {disc} · {detail}")
    began=time.monotonic()
    picked=0
    ctx._vine_select_stats=[0,0]
    try:
        for idx in (() if held else indices):
            if idx in selected:
                continue
            ctx.check()
            prior=_pick(ctx,final_frame,original,selected,idx,expected=expected)
            selected.add(idx)
            final_frame=_selection(ctx,original,selected,idx,expected=expected,prior=prior)
            picked+=1
    finally:
        fast,full=ctx._vine_select_stats
        ctx._vine_select_stats=None
        turn=vars(ctx).get("_vine_turn_view") if fresh_read and picked else None
        ctx._vine_turn_view=None
    if picked:
        ctx.log(f"本手选中 {picked} 张 · 用时 {time.monotonic()-began:.2f} 秒 · 局部核实 {fast} 次 · 整桌复核 {full} 次")
    submitted=ctx.delivered
    # 确认后没有再选牌的完整接手可直接交临按看护。其余用最后一张弹起的回执图核按钮。
    # 最后一张的回执已核本回合与抬牌集合，按钮位置沿用本手首次实测。
    # 点击看护在按下前仍用独立新帧核分数、次数、完整选中集合和实际按钮，偏移则重新定位。
    ready_at=time.monotonic()
    located=bool(first_button.bounds and final_frame is ctx._frame and ctx.frame_epoch==ctx.focus_epoch
                 and not ctx.focus_pending.is_set())
    button=first_button if located else _confirm_hand(
        ctx,expected,first_button,region,original,selected,frame=final_frame,held=proof,fields_verified=held)
    ctx.check()
    if ctx.delivered!=submitted:
        incidents.signal(ctx,"blocked",pending=True)
        raise RuntimeError("复核本手期间发生其他输入，未提交")
    def relocate_submit(image):
        try:
            view=current_table(image,original,expected)
            if view is None:
                return None
            latest=geometry.one(view,(label,),region)
            if (not latest or selected_cards(image,original)!=selected
                    or held and not _matching_plan(view,best,selected,indices,len(original),
                                                   require_fields=True,verified=True)):
                return None
            ctx._vine_submit=(image,expected,tuple(original),frozenset(selected),latest,submitted,ctx.frame_epoch)
            return latest.x,latest.y
        except (ChangingTable,table_fields.ConflictingTable,vine_ui.Moving,vision.TimedOverlay) as exc:
            incidents.signal(ctx,"unstable",frame=image,error=exc,action="交互",sent_count=0)
            return None
    ctx._vine_submit=(ctx._frame,expected,tuple(original),frozenset(selected),button,submitted,ctx.frame_epoch)
    # 仅绑定首次提交。重定位会替换凭据，新凭据不得沿用旧栏位。
    ctx._vine_submit_view=(ctx._vine_submit,turn) if located and turn else None
    try:
        click_result.once(ctx,button.x,button.y,pending=True,relocate=relocate_submit)
    except screen_guard.NavChanged as exc:
        if ctx.delivered!=submitted:
            incidents.signal(ctx,"receipt",error=exc,pending=True)
            raise
        restart.fail(ctx,"motion",error=exc,action="交互")
    finally:
        local=ctx._vine_submit_view is not None and ctx._vine_submit_view[0] is ctx._vine_submit
        ctx._vine_submit_view=None
        ctx._vine_submit=None
    ctx.log(f"本手提交 · 起手{'沿用原图' if fresh_read else '另核'} · 按钮{'沿用实测' if located else '重定位'}"
            f" · 末张回读到按下收尾 {time.monotonic()-ready_at:.2f} 秒 · 临按{'局部' if local else '整桌'}")
    state.pop("selecting",None)
    state.pop("held_claim",None)
    state.pop("resume_kept",None)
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
        bonus_rules.pending(state,best,first=me==0)
        if effect:=growth.effect(state,best):
            state["pending_stack"]=effect
    else:
        state["pending_faces"]=bonus_rules.discarded_faces(state,(cards[i-1] for i in indices))
    return round_no, me, target, plays, disc, tuple(cards)
