"""普通材料与手法挑战，共用周本的免费导航。入场资格、战斗和领奖按玩法分别处理。"""
import re
import time

import cv2

import vision
from devtools import beacon,combat,duel,field,gear,lineup,material_cards as cards,panels,supplies,tiers
from devtools.feedback import reward as record_reward
from devtools import menu_recovery


def _gate_name(frame,page,name):
    """读沙漏标题。浅色天空遮住白字时从分类行上移一行，只加强局部笔画，不匹配背景。"""
    title=next((t for t in page.labels if t.text==name and 432<=t.x<=1366 and 36<=t.y<=518),None)
    if title or frame is None:
        return title
    # 1080p 传送落点首行常在 (816,365)。分类名完整或只剩前三字时以其实际列、行补读。
    group=cards.tab_for(name)
    centers=[(t.x,t.y-29) for t in page.labels if 540<t.x<1160 and 65<t.y<540
             and (cards.section_word(t)==group or t.text.startswith(group[:3]))]
    centers.append((816,365))
    tiles=[]
    for x,y in centers:
        # 四字材料名保持原取景框。手法、周本是五字，向两边各多留一个半字宽。
        half=60 if len(name)==5 else 47
        crop=frame[y-14:y+14,x-half:x+half]
        if crop.size and crop.std()>7:
            light=crop.min(axis=2)
            edge=cv2.subtract(light,cv2.GaussianBlur(light,(9,9),2))
            tiles.extend(((x,y,crop),(x,y,cv2.cvtColor(cv2.normalize(edge,None,0,255,cv2.NORM_MINMAX),cv2.COLOR_GRAY2BGR))))
    if tiles:
        rows,_=vision.reader().text_recognizer([tile for _,_,tile in tiles])
        for (word,score),(x,y,_) in zip(rows,tiles):
            if word.strip()==name and score>=.55:
                return vision.Label(name,x,y,float(score))
    return None


def _empty_interaction(page,frame):
    """无 F 时允许一条完整米数穿过交互区，其他任何文字或 F 键都要留给专门的交互检测。"""
    rows=[t for t in page.labels if 1000<t.x<1540 and 475<t.y<705]
    if not rows:
        return True
    return (len(rows)==1 and rows[0].confidence>=.65 and re.fullmatch(r"[1-9][0-9]{0,3}m",rows[0].text)
            and frame is not None and not beacon._key_visible(frame))


def landing(page,name,frame=None):
    """检查本次材料沙漏的名称、类型、探索快捷键和其他交互。返回同一关卡的标题或空。"""
    section=cards.tab_for(name)
    if (not section or not page or not page.safe().world() or page.indoors()
            or page.has("领取","确认","取消","放弃","挑战中","击败所有敌人","进入历练","暂停","交谈",
                        "对话","是否","挑战失败","消耗精力","重新挑战","点击空白")):
        return None
    title=_gate_name(frame,page,name)
    if not title or any(t.text in (*cards.DESTINATIONS,*gear.NAMES,panels.HERO) and t.text!=name for t in page.labels):
        return None
    # 动机分析实拍落点为 (816,330)，下方分类相距 30 像素，向前走后相距 40 像素。
    if any(abs(t.x-title.x)<70 and 12<t.y-title.y<77 and cards.other_section(t,section) for t in page.labels):
        return None
    # 关名在各入口间唯一。分类描述被场景高光盖住时，不以缺字否决已读到的副本名。
    if not _empty_interaction(page,frame) and not gear.prompt(page):
        return None
    return title


def _list(ctx,name,page,frame,preview):
    """从空闲城市、主菜单或历练列表进入材料分区。模式仅在首次正式战斗前检查。"""
    section=cards.tab_for(name)
    prepare=not preview and not combat.confirmed(ctx)
    if prepare:
        page,frame=lineup.leave_agenda(ctx,page,frame)
    if page.world():
        anchor=field.target(page,"menu",frame)
        # 结算窗口不能被 Esc 关掉。世界中的奖励图标只允许离开，不按 F。
        if (not anchor or page.has("对话","交谈","确定","是否","击败所有敌人","放弃","重新挑战","进入历练")
                or page.has("领取奖励") and not beacon.prompt(frame,page)
                or not (panels._gate_switch(ctx,page,frame,anchor) if page.has("开启历练")
                        else panels.menu_ready(ctx,frame,anchor))):
            raise RuntimeError("未确认可打开菜单的空闲探索界面")
        ctx.check()
        ctx.phase="menu"
        ctx.key("esc",.06)
    if page.world() or page.main_menu():
        if prepare:
            panels.simple(ctx)
        panels.wait_click(ctx,"agenda")
        panels.wait_click(ctx,"training")
    elif prepare:
        raise RuntimeError("首次战斗需要从城市、主菜单或历练列表核实设置")
    elif not field.target(page,"agenda_back"):
        # 已在历练页时顶栏仍有同名页签。只有从其他待办页切入才需要点击。
        if not field.target(page,"training"):
            raise RuntimeError("未确认材料列表或同名副本，未操作")
        panels.wait_click(ctx,"training")
    # 切页后立即结束页签动作，后面的分类和卡片不应沿用历练固定点击位置。
    ctx.phase="material_list"
    # 不沿用固定的第几行。新增行装和重案回顾后左栏可滚动，标题与说明成对核实。
    previous=page if field.target(page,"agenda_back") else None
    chosen=scrolled=False
    changes=0
    until=time.monotonic()+14
    # 最快的扫光重读间隔为 45 毫秒，不能让快速空帧提前耗尽十四秒的列表观察期。
    for i in range(int(14/.045)+2):
        ctx.check()
        if time.monotonic()>until:
            break
        if not i and previous:
            current=previous
        else:
            frame=duel.sample(ctx)
            if frame is None:
                ctx.wait(.08)
                continue
            # 周本的前往在竖卡最下方。普通三列的第二排按钮也要完整纳入局部识别。
            current=cards.list_page(frame,name)
        if current.has("领取奖励","取消","是否","确认","放弃","进入历练","消耗精力"):
            raise RuntimeError("材料列表遇到其他操作，未继续")
        tab=cards.category(frame,current,section)
        ctx._material_read=(frame,current)
        if tab and not cards._active(frame,tab) and not chosen:
            ctx.check()
            from devtools import screen_guard
            sent=ctx.delivered
            ctx._material_target=(name,tab)
            try:
                ctx.click(tab.x,tab.y)
            except screen_guard.NavChanged:
                changes+=1
                if ctx.delivered!=sent or not vision.wait_retry(ctx,changes,deadline=until):
                    break
                continue
            finally:
                ctx._material_target=None
            chosen=True
            changes=0
            ctx.wait(.18)
            continue
        if tab and cards._active(frame,tab):
            if (not scrolled and name==cards.POTENTIAL[-1] and current.only((name,),(790,675,940,810))):
                # 首屏第三行只有标题。确认这不是别的界面后，向下滚一次，再依实际文字核对价框和按钮。
                ctx.check()
                ctx.scroll_materials()
                scrolled=True
                ctx.wait(.22)
                continue
            if button:=cards.card(frame,current,name):
                # 卡名和右下方前往出自当前同一张图，地图会显示完整目的地。
                ctx.check()
                from devtools import screen_guard
                sent=ctx.delivered
                ctx._material_target=(name,button)
                try:
                    ctx.click(button.x,button.y)
                except screen_guard.NavChanged:
                    changes+=1
                    if ctx.delivered!=sent or not vision.wait_retry(ctx,changes,deadline=until):
                        break
                    continue
                finally:
                    ctx._material_target=None
                ctx.log(f"{section} · {name} · 已点击前往")
                return
        ctx.wait(.09)
    raise menu_recovery.Unreadable("未读清"+section+"中的"+name+"，没有点击其他副本")


def _arrival(ctx,name):
    """刚发出快速移动后等待同名沙漏。只允许使用本次传送确定的地点，未到达前不移动。"""
    start=time.monotonic()
    # 无探索快捷键的传送过程只读小区域，避免过场重复跑整页文字模型。
    for _ in range(320):
        ctx.check()
        if time.monotonic()-start>40:
            break
        frame=duel.sample(ctx)
        if frame is not None and (world:=vision.exploration(frame)):
            page=gear.gate_page(panels.regions(frame,"hourglass"),frame)
            if not page.world():
                page=vision.Page((*page.labels,*(t for t in world.labels if not any(
                    t.near(label) and label.confidence>=.65 for label in page.labels))))
            if page.has("取消","是否","确认","交谈","对话","放弃","进入历练","挑战失败","击败所有敌人"):
                raise RuntimeError("材料传送后出现其他交互，未移动")
            if landing(page,name,frame):
                ctx.log(f"{name} · 传送落点耗时 {time.monotonic()-start:.1f} 秒")
                return page,frame
            # 实战锻炼个别落点仅显示书形四米标记。该证据只能用于刚刚确认过同名传送的场次。
            if panels.check_earlier_reward(ctx,frame,distant=name!=panels.BOOK):
                ctx.wait(.13)
                continue
            if name==panels.BOOK and panels.tracked(panels.distance_book(frame,world)):
                fresh=duel.sample(ctx)
                if fresh is not None and panels.tracked(panels.distance_book(fresh,vision.exploration(fresh))):
                    return page,fresh
        ctx.wait(.13)
    raise menu_recovery.Unreadable("未核实"+name+"对应的沙漏落点，未自动移动")


def _move_marker(ctx,name,page,frame):
    """识别任务距离与“开启历练”重叠的实拍特征。只允许转动视角，不赋予按 F 的资格。"""
    if not frame.shape==(1080,1920,3) or not beacon._key_visible(frame):
        return False
    def obscured(p):
        """只接受唯一同名近处沙漏和实测“开启m”残字，任何其他动作都不能引发视角变化。"""
        if (not p.safe().world() or p.indoors() or p.battle_objective() or p.has("对话","交谈","放弃","领取","取消","确认","是否",
                "进入历练","宝箱","点击空白","暂停","调查","购买","兑换")):
            return False
        words=[v for v in p.labels if 1000<v.x<1540 and 475<v.y<705]
        return bool(p.only((name,),(560,104,1060,356)) and len(words)==1
                    and p.only(("开启m",),(1088,548,1142,581)))
    if not obscured(page):
        return False
    ctx.check()
    fresh=duel.sample(ctx)
    if fresh is None:
        return False
    if not beacon._key_visible(fresh) or not vision.exploration(fresh) or not obscured(panels.regions(fresh,"hourglass")):
        return False
    # 辐射实验 960m 路标实测，水平 480 + 460 计数使路标从 x=1138 移至 884，露出完整提示。
    # 仅在实际遮住文字时执行一次，随后必须重新读清同名标题、完整动作与 F，不按距离值猜交互。
    ctx.log(name+" · 任务距离挡住开启文字，转动视角后复读")
    ctx.turn(940)
    ctx.wait(.4)
    return True


def _after_walk(ctx,name):
    """松开方向键后先看交互条，再核对当前沙漏。未出现可读文字时只等画面，不连续移动。"""
    # 电激实验松键后仍有滑步，首帧标题从 y=302 继续移至 266 才会出现 F。
    ctx.wait(.29)
    turned=False
    for frame in vision.samples(ctx,notify_after=2):
        if frame is None:
            continue
        page=gear.gate_page(panels.regions(frame,"hourglass"),frame)
        if page.check_update().blocking_notice() or page.has("领取","确认","取消","交谈","对话","开启宝箱","放弃","进入历练","击败所有敌人"):
            raise RuntimeError("靠近沙漏后出现其他操作，已停止移动")
        page=panels._gate_shortcuts(page,frame)
        if not turned and not gear.prompt(page) and page.has("开启") and _move_marker(ctx,name,page,frame):
            turned=True
            continue
        if turned and not (page.only((name,),(432,36,1366,518)) and gear.prompt(page)):
            # 视角变化后只等待目标完整重新出现，不能按原方向继续移动。
            continue
        if gear.prompt(page) or (not beacon._key_visible(frame) and landing(page,name,frame)):
            return page,frame
    raise menu_recovery.Unreadable("靠近后未读清同名沙漏或开启提示，已停步")


def _entry(ctx,name,page,frame,*,just_arrived=False):
    """走向已验证的同名沙漏。按每次松键后的距离缩短步长，确认唯一提示后只到选阶。"""
    # 已核实名字后交互圈内直接按 F。仅在尚未到达时按前进，不能为等标题重复走过。
    ctx.phase="material_walk"
    title=landing(page,name,frame)
    if not title and not (just_arrived and name==panels.BOOK):
        raise RuntimeError("沙漏未对应"+name+"，没有靠近")
    # 电激实验实测 0.72 秒时已经越过交互圈，0.48 秒能在圈内停步。最多两次补步，不能一直走。
    for step in range(3):
        if gear.prompt(page):
            break
        if step and not title:
            raise RuntimeError("无法核实同一处沙漏，未继续移动")
        if title:
            # 只捕获动作前的画面变化。滑步期间先按同一副本名重新定位，出现 F 就直接停步交接。
            for attempt in range(3):
                try:
                    vision.unchanged(ctx,frame,title)
                    break
                except vision.FrameChanged:
                    if attempt==2:
                        raise menu_recovery.Unreadable("靠近前多次未核实同名沙漏，未继续移动") from None
                    vision.wait_retry(ctx,attempt+1)
                    page,frame=_after_walk(ctx,name)
                    title=landing(page,name,frame)
                    if gear.prompt(page) or not title:
                        break
            if gear.prompt(page):
                break
            if not title:
                raise RuntimeError("移动前沙漏名称变化，已停步")
        # 走近前先排除其他交互。图标有时会被背景高光误判，不能只因像 F 就一直等在原地。
        if not _empty_interaction(page,frame):
            raise RuntimeError("前方有其他交互，没有移动")
        short=step>0 or title and title.y<200
        duration=.16 if short else .48
        ctx.log(f"{name} · 靠近第 {step+1} 步，最长 {duration:.2f} 秒")
        beacon.advance(ctx,"forward",duration)
        page,frame=_after_walk(ctx,name)
        title=landing(page,name,frame)
    if not gear.prompt(page):
        raise menu_recovery.Unreadable("三次短步仍未出现唯一的开启历练，已停步")
    if any(t.text in (*cards.DESTINATIONS,*gear.NAMES,panels.HERO) and t.text!=name for t in page.labels):
        raise RuntimeError("已到达另一处沙漏，没有按 F")
    return gear.open_gate(ctx,name,page,frame)


def select_stage(ctx,name,*,tier=0,preview=False):
    """按完整名称走到选阶页，返回同帧的文字页、画面和实际阶数。此函数绝不点击入场。"""
    if name not in cards.NAVIGABLE or name==panels.BOOK:
        raise ValueError("请选择有同名沙漏的材料或手法本")
    tiers.validate(tier)
    page,frame=panels.start(ctx)
    page=gear.gate_page(page,frame)
    if page.has("进入历练"):
        if not page.only((name,),(80,20,231,92)):
            raise RuntimeError("当前选阶页与本次材料目标不同")
        if not preview and not combat.confirmed(ctx):
            page,frame=lineup.leave_preview(ctx,name,page,frame)
    if not page.has("进入历练"):
        here=landing(page,name,frame)
        can_move=supplies.teleport(page,stage=name)
        if not preview and not combat.confirmed(ctx) and can_move:
            raise RuntimeError("首次战斗请从城市或历练列表开始以核实战斗开关")
        if here and not preview and not combat.confirmed(ctx):
            # 从同名沙漏接手时只需在原位检查一次简化设置，不必再传送一遍。
            ctx.phase="menu"
            ctx.key("esc",.055)
            panels.simple(ctx)
            page,frame=panels.wait_page(ctx,lambda p:p.main_menu(),"主菜单",region="agenda")
            ctx.phase="back"
            ctx.key("esc",.055)
            page,frame=_arrival(ctx,name)
        if not here:
            if not can_move:
                _list(ctx,name,page,frame,preview)
            panels.travel(ctx,name)
            page,frame=_arrival(ctx,name)
            page,frame=_entry(ctx,name,page,frame,just_arrived=True)
        else:
            page,frame=_entry(ctx,name,page,frame)
    ctx.phase="material_enter"
    return tiers.select(ctx,name,tier,page,frame)


def _entry_button(ctx,name,chosen,page,frame,quota):
    """按原窗口、材料名、实选阶、同帧文字和预算核实入场，返回最后一帧及按钮。本函数只观察，不点击。"""
    # 实测指定档位比右上余额和右下标价先出现。按最短 55 毫秒一次折算上限，快速空帧也留足两秒。
    timeout,interval=2.,.055
    deadline=time.monotonic()+timeout
    previous=None
    if quota is not None and (quota.stage!=name or quota.tier!=chosen):
        raise RuntimeError("本次连刷尚未锁定同名同阶，未进本")
    for index in range(int(timeout/interval)+2):
        ctx.check()
        if index:
            ctx.wait(interval)
        if time.monotonic()>deadline:
            break
        if index:
            frame=duel.sample(ctx)
            page=tiers.entry_page(frame,name) if frame is not None else None
        # 返回原游戏时，调用者传入的首帧也可能已经过期。旧图不能作为新一对画面的第一张。
        if frame is None or frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
            previous=None
            continue
        if not vision.clear_frame(frame):
            previous=None
            continue
        state=tiers.inspect(frame,page,name)
        if state and (state.selected!=chosen or chosen not in state.available):
            raise RuntimeError("选中档位已变化，未点击进入历练")
        offer=supplies.entry_offer(frame,page,stage=name,tier=chosen,quota=quota) if state else None
        ctx.check()
        if not offer or frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
            previous=None
            continue
        # 两帧都通过同名、同阶和固定单价后还要比较实际余额。只有一致时才让预算据此缩减。
        button,balance=offer
        if quota is not None:
            observation=(ctx.frame_epoch,balance)
            if observation!=previous:
                previous=observation
                continue
            if not quota.remaining(balance):
                raise RuntimeError("当前精力不足以在保留线以上领取本行奖励，未进本")
        ctx._tier_read=(frame,page)
        if index>1:
            ctx.log("已补读选阶页并核实原关卡、档位和入场条件")
        return frame,button
    raise RuntimeError("未确认材料名、档位、标价和精力余额，未进本")


def navigate(ctx,name,*,tier=0,preview=False,quota=None):
    """只把入场前的同名材料导航交给两轮纠错。战斗、领取和预算控制仍在各自原入口。"""
    return menu_recovery.route(ctx,lambda:_navigate(ctx,name,tier=tier,preview=preview,quota=quota),stage=name)


def _navigate(ctx,name,*,tier=0,preview=False,quota=None):
    """仅普通副本可按份进入。有预算时固定首次读到的实际阶数，周本禁止从这里进入。"""
    if name not in cards.NAVIGABLE:
        raise ValueError("请选择已适配的材料或手法副本")
    tiers.validate(tier)
    if quota is not None and (preview or quota.stage!=name or quota.tier not in (None,tier)):
        raise ValueError("材料本与本次预算不符，不能带额度预览或中途换本换阶")
    # 实战锻炼另有无标题的书形距离标记，复用已验证的接手与靠近流程。
    if name==panels.BOOK:
        return panels.navigate(ctx,name,tier=tier,preview=preview,quota=quota)
    page,frame,chosen=select_stage(ctx,name,tier=tier,preview=preview)
    if preview:
        return chosen
    if not combat.confirmed(ctx):
        raise RuntimeError("未在本窗口核实战斗模式，未进本")
    # 由双栏选阶页锁定目标。入场按钮与点击前的最后一帧均沿用同一份余额下限。
    if quota is not None:
        quota.pin(name,chosen)
    frame,button=_entry_button(ctx,name,chosen,page,frame,quota)
    panels._enter(ctx,name,frame,button,tier=chosen,quota=quota)
    return chosen


def reward_visible(ctx):
    """在战后动画消退时复查两帧白色标记或唯一的领取提示，始终不按 F。"""
    # 记录开始等待的时刻。下面只复用已有识别结论，绝不为了写反馈另取画面。
    record_reward(ctx,"rw_wait")
    start=time.monotonic()
    previous=None
    epoch=vars(ctx).get("focus_epoch",0)
    # 只允许从当前战斗向寻路直接交接一次。转场、换窗口或超过两秒时退回原有现场核对，
    # 有记录也只能开始观察，按键前仍须新帧复查，不能据此靠近、打开选项或扣费。
    marker=vars(ctx).pop("_victory_marker",None)
    if (marker and marker[:2]==(vars(ctx).get("last_dungeon"),epoch)
            and 0<=start-marker[2]<=2 and not vars(ctx).get("_reward_opened")):
        ctx.check()
        if epoch==ctx.focus_epoch==ctx.frame_epoch:
            # 战斗模块只在两帧宝箱相符时传递此标记，交互提示不使用这份缓存。
            record_reward(ctx,"rw_chest")
            record_reward(ctx,"rw_reuse")
            return True
    for _ in range(int(7/.11)+2):
        ctx.check()
        if time.monotonic()-start>7:
            break
        frame=duel.sample(ctx)
        # 切回原窗口后丢弃旧白标，不能把切窗前后两个图标拼成同一次双帧确认。
        if epoch!=vars(ctx).get("focus_epoch",0):
            epoch=ctx.focus_epoch
            previous=None
            record_reward(ctx,"rw_focus")
        if frame is not None and vars(ctx).get("frame_epoch",epoch)==epoch and vision.exploration(frame):
            # 交互栏只有完整的领取文字才可直接通过，否则仍需相邻两帧白标方向一致、位置相近。
            try:
                target=beacon.interaction(frame)
            except (beacon.PromptDrift,vision.TimedOverlay):
                # F 文字刚显现或中央轮廓一闪时，先断开白标连续计数。仍用本次七秒窗口，绝不改成按 F。
                # 明确的其他交互、资源弹窗、账号异常和手动接管保持原异常，不能按遮挡处理。
                previous=None
                ctx.wait(.11)
                continue
            current=None if target else beacon.locate(frame)
            if target or (current and previous and current.close(previous,radius=12)):
                ctx.check()
                if epoch==vars(ctx).get("focus_epoch",0) and time.monotonic()-start<=7:
                    record_reward(ctx,"rw_prompt" if target else "rw_chest")
                    return True
                current=None
            previous=current
        else:
            previous=None
        ctx.wait(.11)
    record_reward(ctx,"rw_unseen")
    return False


def run(ctx,name,*,tier=0,seek_reward=False,quota=None):
    """完成一场材料挑战，只核对战后标记。连刷的寻路与领取由外层逐笔核账。"""
    if quota is not None and (quota.stage!=name or seek_reward):
        raise ValueError("材料预算不能跨本或与单场寻路混用")
    # 实战锻炼的固定十敌目标可读出准确进度，仍交给原专用战斗入口。
    if name==panels.BOOK:
        return supplies.run(ctx,quota=quota,tier=tier,seek_reward=seek_reward)
    chosen=navigate(ctx,name,tier=tier,quota=quota)
    ctx.material_stage=name
    try:
        # 手法挑战启用首领战策略，入战目标仍取本场实际敌人数，不能套用英雄本的敌人名称。
        actions,feedback=duel.run(ctx,boss=name in cards.METHODS)
    finally:
        # 退出、急停、识别中断都清空入口标记，防止别的战斗借用本局核对结果。
        ctx.material_stage=None
    if not actions or not feedback or "失败" in feedback:
        raise RuntimeError(f"{name} · 未确认正常离场，未领取")
    return finish_battle(ctx,name,chosen,quota=quota,seek_reward=seek_reward)


def finish_battle(ctx,name,tier,*,quota,seek_reward):
    """按本场关卡与实选档位分流。单场驻留在此核实，需寻路的流程只在公共入口核实一次。"""
    label=f"{name} · {tiers.title(tier)}"
    # 原档重打由上一层寻路接续，连刷由 repeat 按固定份数接续。此处只说明已经离场。
    if quota is not None or vars(ctx).get("_replay_stage")==name:
        return label+" · 战斗结束，等待核实本场奖励"
    if seek_reward:
        from devtools import dungeon_recovery
        return label+" · "+dungeon_recovery.after_win(ctx,name,tier)
    if not reward_visible(ctx):
        raise RuntimeError(label+" · 未核实战后奖励，未领取")
    return label+" · 已确认战后奖励 · 未领取"
