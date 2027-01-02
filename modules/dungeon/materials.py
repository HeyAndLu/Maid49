"""普通材料与手法挑战，共用周本的免费导航。入场资格、战斗和领奖按玩法分别处理。"""
from modules.dungeon import click_result, reading
from modules.recovery import clicks
from modules.recovery import incidents, retrying
import re
import time

import cv2

from modules.control.evidence import NavChanged
from modules.control.vision import position, vision
from modules.dungeon import locating
from modules.dungeon.repeat import beacon
from modules.combat import combat
from modules.session.navigation import field
from modules.dungeon import gear
from modules.combat import lineup
from modules.dungeon import material_cards as cards
from modules.session.navigation import panels
from modules.dungeon.repeat import supplies
from modules.dungeon import tiers
from modules.management.orchestration.feedback import reward as record_reward
from modules.recovery import menu_recovery


def _gate_name(frame,page,name):
    """读沙漏标题。浅色天空遮住白字时从分类行上移一行，只加强局部笔画，不匹配背景。"""
    # 手法首关和实战锻炼的侧向落点与 hero.gate 同域，临按时不能退回较窄的材料框。
    box=(314,36,1608,535) if name in (panels.HERO,panels.BOOK) else (432,36,1366,518)
    title=locating.page_label(page,(name,),box,frame=frame)
    if title or frame is None:
        return title
    if sum(t.text==name and position.inside(t.x,t.y,box) for t in page.labels)>1:
        return None
    group=cards.tab_for(name)
    groups=[t for t in page.labels if position.inside(t.x,t.y,(box[0],box[1]+29,box[2],box[3]+52))
            and group and (cards.section_word(t)==group or t.text.startswith(group[:3]))]
    if len(groups)!=1 or not locating.measured(groups[0]):
        return None
    anchor=groups[0]
    # 分类上一行只给出查找起点。浅色背景先增强笔画，再由检测器量出完整关名，不能回填推算的中心。
    x,y=anchor.x,anchor.y-29
    l,t,r,b=position.expand((x-72,y-22,x+72,y+22))
    crop=frame[t:b,l:r]
    if not crop.size or crop.std()<=7:
        return None
    light=crop.min(axis=2)
    edge=cv2.subtract(light,cv2.GaussianBlur(light,(9,9),2))
    view=vision.scan(cv2.cvtColor(cv2.normalize(edge,None,0,255,cv2.NORM_MINMAX),cv2.COLOR_GRAY2BGR))
    titles=[item for item in view.labels if item.text in (*cards.DESTINATIONS,*gear.NAMES,panels.HERO)]
    if len(titles)!=1 or titles[0].text!=name or not locating.ordinary(titles[0]):
        return None
    item=titles[0]
    x1,y1,x2,y2=item.bounds
    if (x2>=r-l or y2>=b-t or item.y+t>=anchor.y or not position.inside(item.x+l,item.y+t,box)
            or not position.near(item.x+l,item.y+t,x,y)):
        return None
    return vision.Label(name,item.x+l,item.y+t,item.confidence,bounds=(x1+l,y1+t,x2+l,y2+t))


def _empty_interaction(page,frame):
    """无 F 时允许一条完整米数穿过交互区，其他任何文字或 F 键都要留给专门的交互检测。"""
    rows=[t for t in page.labels if position.inside(t.x,t.y,(1000,475,1540,705))
          and t.text not in (*cards.DESTINATIONS,*gear.NAMES,panels.HERO)
          and not cards.section_word(t)]
    if not rows:
        return frame is not None and not beacon._key_visible(frame)
    return (len(rows)==1 and locating.ordinary(rows[0]) and re.fullmatch(r"[1-9][0-9]{0,3}m",rows[0].text)
            and frame is not None and not beacon._key_visible(frame))


def landing(page,name,frame=None):
    """检查本次材料沙漏的名称、类型、探索快捷键和其他交互。返回同一关卡的标题或空。"""
    section=cards.tab_for(name)
    if (not section or not page or not page.safe().world() or page.indoors()
            or page.conversation_prompt() or page.has("领取","确认","取消","放弃","挑战中","击败所有敌人","进入历练","暂停",
                        "是否","挑战失败","消耗精力","重新挑战","点击空白")):
        return None
    title=_gate_name(frame,page,name)
    if not title or any(t.text in (*cards.DESTINATIONS,*gear.NAMES,panels.HERO) and t.text!=name for t in page.labels):
        return None
    # 动机分析实拍落点为 (816,330)，下方分类相距 30 像素，向前走后相距 40 像素。
    if any(locating.caption_pair(title,t) and cards.other_section(t,section) for t in page.labels):
        return None
    # 关名在各入口间唯一。分类描述被场景高光盖住时，不以缺字否决已读到的副本名。
    if not _empty_interaction(page,frame) and not gear.prompt(page):
        return None
    return title


def _maybe_repeat(ctx,name,control,kind):
    """材料栏和前往卡分别复读原分类、完整名称及原按钮。切换或滚动后不得借用旧许可。"""
    def unchanged(fresh):
        page=cards.list_page(fresh,name)
        if (kind=="open")!=(control.text=="前往"):
            return False
        if not page or page.has("确认","取消","领取奖励","购买","消耗精力","进入历练"):
            return None
        target=cards.retarget(fresh,page,name,control)
        return (page,target) if target else None

    active=None
    def arrived(image):
        nonlocal active
        if not vision.clear_frame(image):
            return False
        page=cards.list_page(image,name)
        if page.blocking_notice() or page.has("确认","取消","领取奖励","购买","消耗精力","进入历练"):
            return False
        tab=cards.category(image,page,cards.tab_for(name))
        if tab and tab.text==control.text and cards._active(image,tab) is True:
            active=image,page,tab
            return True
        return False
    retry=click_result.retry_target(ctx,kind,unchanged,arrived=arrived if kind=="tab" else None)
    if not retry:
        return active
    fresh,(current,control)=retry
    ctx._material_read=(fresh,current)
    ctx._material_target=(name,control)
    try:
        with click_result.sending(ctx):
            ctx.click(control.x,control.y)
    finally:
        ctx._material_target=None


def _list_body(ctx,frame,name,until,*,selected_page=None):
    """仅在已确认切页的首帧为空底时观察新图。返回的帧仍须按原流程确认分类、卡名和按钮。"""
    action=vars(ctx).get("_last_click")
    cards_only=selected_page is not None
    phase="material_list" if cards_only else "training"
    if (not action or action.phase!=phase or not action.finished or not action.sent_at or action.uncertain
            or action.restricted or frame is None
            or action.before+1!=ctx.delivered or action.game is not ctx.game or action.epoch!=ctx.focus_epoch
            or action.task!=ctx.task_id or frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch
            or ctx.focus_pending.is_set()):
        return frame
    # 沿用 wait_page 的 1.65 秒切页窗口，从本次送达起算。只看列表内部，避开上排常驻页签。
    end=min(until,ctx.end,action.sent_at+1.65)
    if time.monotonic()>=end:
        return frame
    # 30d35930 周本原帧 28 左右均空，31 左栏已蓝、右侧仅有暗花底纹。
    # 沿用 material_cards 的分类及首排卡片位置，浅色笔画门槛取自 vision.light_number_bounds。
    # 见到少量笔画就交回正式判读，不用亮度判断文字是否正确，也不据此确认点击。
    left,right=(574,1095) if name in cards.CASES else (741,1715)
    # 入场时培养目标先绘，不能据第一行判断下方分类已有内容。分类已选时才看右侧卡片。
    # 周本实测依次绘制到最后一行。前五行能看到时，重案回顾仍可能没出现。
    # 此处只决定是否在已有的短观察窗内多取新图，实际点击仍由 category 搜索整个可见列表。
    if cards_only:
        # 标题先于前往和价格绘制。卡面中部可能只有鼠标，不能据此把空底当成列表。
        body=(left,307,right,365)
    elif name in cards.CASES:
        body=(287,794,449,846)
    else:
        # 左侧分类逐行出现。只用对应标题一带判动画，找字仍搜全栏。
        row={"日常筹备":426,"潜质探索":522,"手法积累":717}.get(cards.tab_for(name),522)
        body=(287,row-12,415,row+18)
    l,t,r,b=position.expand(body)
    if cards_only and any(l<=v.x<r and t<=v.y<b for v in selected_page.labels):
        # 有卡面文字但缺关名或价格属于真实缺项，不能当空底跳过。
        return frame
    def empty(image):
        light=cv2.inRange(image[t:b,l:r],(106,106,106),(255,255,255))
        return cv2.countNonZero(light)<4
    if not empty(frame):
        return frame
    scope=combat.ReadScope(ctx)
    # 第一次立即取图。仅空底持续时按 reading.confirmed 的短采样节奏继续，不占用缺字补读。
    probes=retrying.MAX_RETRIES+1
    for fresh in retrying.samples(ctx,attempts=probes,pause=.09,notify_after=probes,observe_only=True,deadline=end):
        scope.check(ctx,fresh)
        frame=fresh
        if (frame is None or scope.moved(ctx) or action is not vars(ctx).get("_last_click")
                or not empty(frame)):
            break
    return frame


def _leaving_list(ctx,first):
    """只观察卡片页有没有开始退出。始终不变时才把原按钮交回普通补点流程。"""
    sent=getattr(vars(ctx).get("_last_click"),"sent_at",0.)
    if not sent or first is None:
        return None
    # 燃烧实验实测松手 0.7 秒后仍是历练原卡，下一帧已切地图。分类区远离按钮悬停特效，
    # 等它一变就查地图，免去正常跳转时整页重读一次旧卡。不凭图像变化判定到达。
    steady=retrying.region_settled((258,299,515,821),first=first)
    until=min(ctx.end,sent+1.35)
    while time.monotonic()<until:
        image=retrying.observe(ctx)
        if image is not None and not steady(image):
            heading=vision.sections(image,(position.expand((65,20,245,125)),))
            if not cards._training(image,heading):
                return image
        ctx.wait(.09)
    return None


def _list(ctx,name,page,frame,preview):
    """从空闲城市、主菜单或历练列表进入材料分区。模式仅在首次正式战斗前检查。"""
    section=cards.tab_for(name)
    prepare=not preview and not combat.confirmed(ctx)
    if prepare:
        page,frame=lineup.leave_agenda(ctx,page,frame)
    page,frame=reading.navigation(ctx,page,frame)
    if page.world():
        anchor=field.target(page,"menu",frame)
        # 结算窗口不能被 Esc 关掉。世界中的奖励图标只允许离开，不按 F。
        if (not anchor or page.conversation_prompt() or page.has("确定","是否","击败所有敌人","放弃","重新挑战","进入历练")
                or page.has("领取奖励") and not beacon.prompt(frame,page)
                or not (panels._gate_switch(ctx,page,frame,anchor) if page.has("开启历练")
                        else panels.menu_ready(ctx,frame,anchor))):
            incidents.signal(ctx,"wrong_view")
            raise RuntimeError("未确认可打开菜单的空闲探索界面")
        ctx.check()
        ctx.phase="menu"
        ctx.key("esc",.06)
    requested=False
    if page.world() or page.main_menu():
        if prepare:
            panels.simple(ctx)
        with click_result.sending(ctx):
            panels.wait_click(ctx,"agenda")
            panels.wait_click(ctx,"training")
        requested=True
    elif prepare:
        incidents.signal(ctx,"wrong_view")
        raise RuntimeError("首次战斗需要从城市、主菜单或历练列表核实设置")
    elif not field.target(page,"agenda_back"):
        # 已在历练页时顶栏仍有同名页签。只有从其他待办页切入才需要点击。
        if not (field.target(page,"training") or field.target(page,"training",frame)):
            incidents.signal(ctx,"wrong_view")
            raise RuntimeError("未确认材料列表或同名副本，未操作")
        with click_result.sending(ctx):
            panels.wait_click(ctx,"training")
        requested=True
    until=time.monotonic()+14
    pending=vars(ctx).get("_panel_source")
    arrived_frame=False
    if requested and pending and pending[0]=="training":
        # 由原导航消化本次页签凭据。只在原待办子页仍未切换时由公共层复核补点。
        with click_result.outcome(ctx) as outcome:
            _,frame=panels.wait_page(ctx,lambda current:field.target(current,"agenda_back"),
                                     "历练页",region="training",missing=RuntimeError)
            outcome.confirm(frame)
        frame=_list_body(ctx,frame,name,until)
        arrived_frame=True
    # 切页后立即结束页签动作，后面的分类和卡片不应沿用历练固定点击位置。
    ctx.phase="material_list"
    # 不沿用固定的第几行。新增行装和重案回顾后左栏可滚动，标题与说明成对核实。
    previous=page if not arrived_frame and frame is ctx._frame and field.target(page,"agenda_back") else None
    chosen=scrolled=False
    pending_tab=None
    on_list=False
    changes=0
    active_tab=None
    expanded=False
    # 未送达的位移和缺字共享本次定位的五轮。页签切换、实际滚动才进入下一步。
    while time.monotonic()<until:
        ctx.check()
        if previous is not None and (frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch):
            previous=active_tab=None
        if previous is not None:
            current,previous=previous,None
        else:
            if not arrived_frame or frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
                frame=retrying.observe(ctx)
            arrived_frame=False
            current=None
            if vision.clear_frame(frame):
                if changes and on_list and not expanded:
                    expanded=True
                    current=vision.recognized(frame).safe()
                else:
                    current=cards.list_page(frame,name)
            if current is None:
                changes+=1
                if not retrying.wait_retry(ctx,changes,deadline=until,frame=frame):
                    break
                continue
        if current.blocking_notice() or current.has("领取奖励","取消","是否","确认","放弃","进入历练","消耗精力"):
            if chosen:
                clicks.failed(ctx,"wrong_view",frame=frame)
            incidents.signal(ctx,"wrong_view")
            raise RuntimeError("材料列表遇到其他操作，未继续")
        tab=active_tab or cards.category(frame,current,section)
        ctx._material_read=(frame,current)
        active=True if active_tab is not None else cards._active(frame,tab) if tab else None
        active_tab=None
        on_list=on_list or bool(tab) or cards._training(frame,current)
        if tab and active is False and not chosen:
            ctx.check()
            from modules.control import screen_guard
            sent=ctx.delivered
            prior=vars(ctx).get("_last_click")
            ctx._material_target=(name,tab)
            try:
                with click_result.sending(ctx):
                    ctx.click(tab.x,tab.y)
            except screen_guard.NavChanged:
                ctx._material_target=None
                changes+=1
                if not click_result.unissued_click(ctx,sent,(tab.x,tab.y),prior=prior):
                    raise
                if not retrying.wait_retry(ctx,changes,deadline=until,report=False):
                    break
                continue
            finally:
                ctx._material_target=None
            chosen=True
            pending_tab=tab
            with click_result.sending(ctx):
                arrived=_maybe_repeat(ctx,name,tab,"tab")
            changes=0
            expanded=False
            if arrived:
                frame,previous,active_tab=arrived
            continue
        if tab and active is True:
            if pending_tab is not None:
                confirmed=clicks.confirm(ctx,frame=frame)
                pending_tab=None
                if confirmed:
                    # 已从分类选择进入卡片定位，上一页识别用时不占用新页的补读时间。
                    until=min(ctx.end,time.monotonic()+14)
                    fresh=_list_body(ctx,frame,name,until,selected_page=current)
                    if fresh is not frame:
                        # 只交接新图。旧分类框、选中态及点击许可都不跨帧。
                        frame=fresh
                        arrived_frame=True
                        continue
            try:
                button=cards._active_card(frame,current,name,section)
            except supplies.PriceConflict as error:
                incidents.signal(ctx,"wrong_view",frame=frame,error=error,quote_read=True)
                raise
            if (not button and not scrolled and name==cards.POTENTIAL[-1]
                    and locating.page_label(current,(name,),(790,675,940,810))):
                # 首屏第三行只有标题。确认这不是别的界面后，向下滚一次，再依实际文字核对价框和按钮。
                ctx.check()
                ctx.scroll_materials()
                # 唯一一次下滚完成。必须看滚后的实际卡片，不能用翻页前的计时跳过结果。
                until=min(ctx.end,time.monotonic()+14)
                scrolled=True
                changes=0
                expanded=False
                ctx.wait(.22)
                continue
            if button:
                # 卡名和右下方前往出自当前同一张图，地图会显示完整目的地。
                ctx.check()
                from modules.control import screen_guard
                sent=ctx.delivered
                prior=vars(ctx).get("_last_click")
                ctx._material_target=(name,button)
                try:
                    with click_result.sending(ctx):
                        ctx.click(button.x,button.y)
                except screen_guard.NavChanged:
                    ctx._material_target=None
                    changes+=1
                    if not click_result.unissued_click(ctx,sent,(button.x,button.y),prior=prior):
                        raise
                    if not retrying.wait_retry(ctx,changes,deadline=until,report=False):
                        break
                    continue
                finally:
                    ctx._material_target=None
                with click_result.sending(ctx):
                    transition=_leaving_list(ctx,frame)
                    if transition is None:
                        _maybe_repeat(ctx,name,button,"open")
                ctx.log(f"{section} · {name} · 已点击前往")
                return transition
        if changes==0:
            missing=("分类或历练页标题未读全" if not tab else "分类选中动画未稳定" if active is None
                     else "切栏已请求，原分类仍未选中" if not active else "分类已选中，缺少同卡关名、价格或前往")
            reading.evidence(ctx,frame,"关卡列表",(255,300,492,856),target=tab,
                             missing=missing if pending_tab is None else None,
                             title_found=bool(tab),lit=active is True,target_valid=False)
            if pending_tab is not None:
                clicks.failed(ctx,"read",frame=frame,expected="关卡列表",title_found=bool(tab),
                              lit=active is True,target_valid=False)
                ctx.log("副本复核 · "+missing+"，保留当前页，未追加输入")
        changes+=1
        # 首次缺读已经由 evidence 或仍在途的分类点击上报，等待器不能再报一次同一帧。
        if not retrying.wait_retry(ctx,changes,deadline=until,frame=frame,report=False):
            break
    if pending_tab is not None:
        clicks.failed(ctx,"wrong_view")
        raise RuntimeError("已切换材料页签，落点不明，未重放分类点击")
    else:
        incidents.signal(ctx,"wrong_view",frame=frame if frame is ctx._frame else None)
    if on_list:
        raise RuntimeError("仍在已识别的材料列表，未核实同名目标，没有返回主菜单或替换副本")
    raise menu_recovery.Unreadable("未读清"+section+"中的"+name+"，没有点击其他副本")


def _arrival(ctx,name,*,landed=None):
    """刚发出快速移动后等待同名沙漏。只允许使用本次传送确定的地点，未到达前不移动。"""
    from modules.dungeon.repeat import dungeon_recovery
    start=time.monotonic()
    end=start+40
    frame=dungeon_recovery.landing_frame(ctx,name)
    if frame is None and landed is ctx._frame and ctx.frame_epoch==ctx.focus_epoch:
        frame=landed
    # 正常传送先等探索标记。世界已出现或进入最后的核实区间后，只能补读同一落点。
    while frame is None and time.monotonic()<end-11:
        ctx.check()
        image=retrying.observe(ctx)
        if image is not None and vision.exploration(image):
            frame=image
            break
        ctx.wait(.13)

    def probe(frame):
        world=vision.exploration(frame)
        if not world:
            return None
        page=dungeon_recovery.landing_page(ctx,name,frame) or gear.gate_scene(frame)
        # gate_scene 已用本帧 exploration 作底页并由 sections 按真实交叠合并，不能再按快捷键旧框心补造标签。
        if page.conversation_prompt() or page.has("取消","是否","确认","放弃","进入历练","挑战失败","击败所有敌人"):
            incidents.signal(ctx,"wrong_view",frame=frame)
            raise RuntimeError("材料传送后出现其他交互，未移动")
        if not page.world():
            return None
        if landing(page,name,frame):
            return page,frame,True
        if panels.check_earlier_reward(ctx,frame,distant=name!=panels.BOOK,observe_only=True):
            return None
        if name==panels.BOOK and panels.tracked(panels.distance_book(frame,world)):
            return page,frame,False
        return None

    found=reading.confirmed(ctx,probe,initial=frame,deadline=end,ready=lambda item:item[2],
                            same=lambda first,last:not first[2] and not last[2],pause=.13)
    if found:
        if vars(ctx).get("_replay_stage")==name:
            ctx.log(f"{name} · 已核实原关沙漏，准备靠近")
        else:
            ctx.log(f"{name} · 传送落点核对耗时 {time.monotonic()-start:.1f} 秒")
        return found[:2]
    incidents.signal(ctx,"wrong_view")
    raise menu_recovery.Unreadable("未核实"+name+"对应的沙漏落点，未自动移动")


def _move_marker(ctx,name,page,frame):
    """识别任务距离与“开启历练”重叠的实拍特征。只允许转动视角，不赋予按 F 的资格。"""
    if not frame.shape==(1080,1920,3) or not beacon._key_visible(frame):
        return False
    def obscured(p):
        """只接受唯一同名近处沙漏和实测“开启m”残字，任何其他动作都不能引发视角变化。"""
        if (not p.safe().world() or p.indoors() or p.battle_objective() or p.conversation_prompt() or p.has("放弃","领取","取消","确认","是否",
                "进入历练","点击空白","暂停","购买","兑换") or locating.other_gate_action(p)):
            return False
        words=[v for v in p.labels if position.inside(v.x,v.y,(1000,475,1540,705))
               and v.text!=name and not cards.section_word(v)]
        return bool(locating.page_label(p,(name,),(560,104,1060,356)) and len(words)==1
                    and locating.page_label(p,("开启m",),(1088,548,1142,581)))
    if not obscured(page):
        return False
    incidents.signal(ctx,"read",frame=frame)
    ctx.check()
    fresh=retrying.observe(ctx)
    if fresh is None:
        incidents.signal(ctx,"read",frame=fresh)
        return False
    if not beacon._key_visible(fresh) or not vision.exploration(fresh) or not obscured(gear.gate_scene(fresh)):
        incidents.signal(ctx,"unstable",frame=fresh)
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
    for frame in retrying.samples(ctx,observe_only=True):
        if not vision.clear_frame(frame):
            continue
        page=gear.gate_scene(frame)
        if (page.check_update().blocking_notice() or page.conversation_prompt()
                or page.has("领取","确认","取消","放弃","进入历练","击败所有敌人") or locating.other_gate_action(page)):
            incidents.signal(ctx,"wrong_view",frame=frame)
            raise RuntimeError("靠近沙漏后出现其他操作，已停止移动")
        page=panels._gate_shortcuts(page,frame)
        if not turned and not gear.prompt(page) and page.has("开启") and _move_marker(ctx,name,page,frame):
            turned=True
            continue
        if turned and not (_gate_name(frame,page,name) and gear.prompt(page)):
            # 视角变化后只等待目标完整重新出现，不能按原方向继续移动。
            continue
        if gear.prompt(page) or (not beacon._key_visible(frame) and landing(page,name,frame)):
            return page,frame
    incidents.signal(ctx,"wrong_view")
    raise menu_recovery.Unreadable("靠近后未读清同名沙漏或开启提示，已停步")


def _entry(ctx,name,page,frame,*,just_arrived=False):
    """走向已验证的同名沙漏。按每次松键后的距离缩短步长，确认唯一提示后只到选阶。"""
    # 已核实名字后交互圈内直接按 F。仅在尚未到达时按前进，不能为等标题重复走过。
    ctx.phase="material_walk"
    title=landing(page,name,frame)
    if not title and not (just_arrived and name==panels.BOOK):
        incidents.signal(ctx,"wrong_view")
        raise RuntimeError("沙漏未对应"+name+"，没有靠近")
    # 电激实验实测 0.72 秒时已经越过交互圈，0.48 秒能在圈内停步。最多两次补步，不能一直走。
    for step in range(3):
        if gear.prompt(page):
            break
        if step and not title:
            incidents.signal(ctx,"wrong_view")
            raise RuntimeError("无法核实同一处沙漏，未继续移动")
        if title:
            # 漂浮标题下的天空与人物会动。重新确认同名、同一行带和空交互，不要求背景纹理一致。
            def gate_now(image):
                current=gear.gate_scene(image)
                current=panels._gate_shortcuts(current,image)
                if (current.blocking_notice() or current.conversation_prompt() or current.has("领取","取消","确认","放弃","进入历练")
                        or any(t.text in (*cards.DESTINATIONS,*gear.NAMES,panels.HERO)
                               and t.text!=name for t in current.labels)):
                    incidents.signal(ctx,"wrong_view",frame=image)
                    raise RuntimeError("沙漏交互已变化，未继续靠近")
                fresh=landing(current,name,image)
                # 独立漂移的标题重新核对同关和本帧探索交互，不能借上帧决定方向。
                if fresh and fresh.text==title.text:
                    return current,image,fresh
                return None

            found=reading.confirmed(ctx,gate_now)
            if not found:
                raise menu_recovery.Unreadable("移动前未核实同名沙漏，未继续移动")
            page,frame,title=found
            if gear.prompt(page):
                break
        # 走近前先排除其他交互。图标有时会被背景高光误判，不能只因像 F 就一直等在原地。
        if not _empty_interaction(page,frame):
            incidents.signal(ctx,"wrong_view")
            raise RuntimeError("前方有其他交互，没有移动")
        short=step>0 or title and title.y<200
        duration=.16 if short else .48
        ctx.log(f"{name} · 靠近第 {step+1} 步，最长 {duration:.2f} 秒")
        beacon.advance(ctx,"forward",duration)
        page,frame=_after_walk(ctx,name)
        title=landing(page,name,frame)
    if not gear.prompt(page):
        incidents.signal(ctx,"wrong_view")
        raise menu_recovery.Unreadable("三次短步仍未出现唯一的开启历练，已停步")
    if any(t.text in (*cards.DESTINATIONS,*gear.NAMES,panels.HERO) and t.text!=name for t in page.labels):
        incidents.signal(ctx,"wrong_view")
        raise RuntimeError("已到达另一处沙漏，没有按 F")
    return gear.open_gate(ctx,name,page,frame)


def select_stage(ctx,name,*,tier=0,preview=False):
    """按完整名称走到选阶页，返回同帧的文字页、画面和实际阶数。此函数绝不点击入场。"""
    if name not in cards.NAVIGABLE or name==panels.BOOK:
        raise ValueError("请选择有同名沙漏的材料或手法本")
    tiers.validate(tier)
    page,frame=panels.start(ctx)
    page=gear.gate_page(page,frame)
    at_entry=page.has("进入历练")
    if at_entry:
        tiers.reject_other(ctx,page,frame,name)
        if not preview and not combat.confirmed(ctx):
            page,frame=lineup.leave_preview(ctx,name,page,frame)
            at_entry=page.has("进入历练")
    if not at_entry:
        here=landing(page,name,frame)
        can_move=supplies.teleport(page,stage=name)
        if not preview and not combat.confirmed(ctx) and can_move:
            incidents.signal(ctx,"wrong_view")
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
                # 只读同名地图，卡片失败时不能让菜单层重新点击原操作。
                with click_result.outcome(ctx) as outcome:
                    transition=_list(ctx,name,page,frame,preview)
                    ctx.phase="teleport"
                    def visible(target):
                        return (supplies.teleport(target,stage=name) or
                                supplies.guidance_map(target,name,vars(ctx).get("_frame")))
                    page,frame=panels.wait_page(ctx,visible,name+"地图",region="map",missing=RuntimeError,
                                                initial=transition)
                    outcome.confirm(frame)
            with click_result.outcome(ctx) as outcome:
                # 固定框只提示已经到地图。传送及未开通判定必须另取本帧实际标题与按钮。
                def real_map(image):
                    actual=gear.map_page(image)
                    move=supplies.teleport(actual,stage=name)
                    if locating.measured(move):
                        return actual,image,False
                    if supplies.guidance_map(actual,name,image):
                        return actual,image,True
                    return None
                ready=reading.confirmed(ctx,real_map,initial=frame,deadline=time.monotonic()+14)
                if not ready:
                    raise RuntimeError("未核实同一材料地图的真实控件，没有传送")
                page,frame,guidance=ready
                if guidance:
                    # 地图已经由当前帧确认，此处没有发出传送。退回失败仍由公共纠错留证。
                    outcome.confirm(frame)
                    panels.leave_map(ctx,name)
                    raise panels.TravelUnavailable(name+"地图仅可追踪，未传送或进本")
                ctx.phase="teleport"
                with reading.travel_result(ctx):
                    landed=panels.transfer(ctx,name,page,frame)
                    page,frame=_arrival(ctx,name,landed=landed)
                    outcome.confirm(frame)
                    page,frame=_entry(ctx,name,page,frame,just_arrived=True)
        else:
            with reading.travel_result(ctx):
                page,frame=_entry(ctx,name,page,frame)
    ctx.phase="material_enter"
    return tiers.select(ctx,name,tier,page,frame)


def _entry_button(ctx,name,chosen,page,frame,quota):
    """按原窗口、材料名、实选阶、同帧文字和预算核实入场，返回最后一帧及按钮。本函数只观察，不点击。"""
    # 指定档位常早于右上余额和右下标价出现。55 毫秒仅用于同组复读，不截短公共补读。
    if quota is not None and (quota.stage!=name or quota.tier!=chosen):
        incidents.signal(ctx,"wrong_view")
        raise RuntimeError("本次连刷尚未锁定同名同阶，未进本")

    def probe(image):
        if not vision.clear_frame(image):
            return None
        current=page if image is frame else tiers.entry_page(image,name)
        state=tiers.inspect(image,current,name,requested=chosen)
        if state and (state.selected!=chosen or chosen not in state.available):
            incidents.signal(ctx,"wrong_view",frame=image)
            raise RuntimeError("选中档位已变化，未点击进入历练")
        try:
            offer=supplies.entry_offer(image,current,stage=name,tier=chosen,quota=quota,strict=True) if state else None
        except vision.TimedOverlay:
            raise
        except RuntimeError as error:
            incidents.signal(ctx,"blocked",frame=image,error=error)
            raise
        button=offer[0] if offer else None
        missing=None if button else ("原关已核实，缺少入场按钮、完整单价或余额" if state else "入场前缺少原关和选中档")
        reading.evidence(ctx,image,"关卡列表",(1490,956,1810,1025),target=button,missing=missing,
                         title_found=bool(state),level=chosen,target_valid=bool(button),
                         quote_read=bool(offer and offer[1] is not None))
        return (*offer,current,image) if offer else None

    same=(lambda a,b:a[1]==b[1]) if quota is not None else None
    seed=frame if ctx.can_reuse(frame) else None
    found=reading.confirmed(ctx,probe,initial=seed,same=same,pause=.055)
    if found:
        button,balance,page,frame=found
        if quota is not None and not quota.remaining(balance):
            incidents.signal(ctx,"wrong_view",frame=frame)
            raise RuntimeError("当前精力不足以在保留线以上领取本行奖励，未进本")
        if vars(ctx).get("_replay_stage") is not None:
            from modules.dungeon.repeat import dungeon_recovery
            dungeon_recovery.require_gate(ctx,name,chosen,quota,frame)
        ctx._tier_read=(frame,page)
        return frame,button
    incidents.signal(ctx,"wrong_view")
    raise RuntimeError("未确认材料名、档位、标价和精力余额，未进本")


def enter_selected(ctx,name,chosen,page,frame,quota):
    """只恢复 _enter 已证明未发的原关入口。共用首次读价的补读额度，不再选关或换阶。"""
    origin=combat.ReadScope(ctx)
    deadline=ctx.end
    with supplies.quote_budget(ctx) as budget:
        while True:
            ctx.check()
            origin.check(ctx)
            frame,button=_entry_button(ctx,name,chosen,page,frame,quota)
            # 读完与临按之间若平移，仍由 _enter 拒绝旧帧，并核实未发后退回本步。
            ctx.check()
            origin.check(ctx)
            previous=vars(ctx).get("_last_click")
            try:
                with click_result.sending(ctx,"blocked"):
                    panels._enter(ctx,name,frame,button,tier=chosen,quota=quota)
                return
            except NavChanged:
                # 导航层已核原页、预算、原号和未送达。再次排除本次确已尝试或送达不明的动作。
                ctx.check()
                origin.check(ctx)
                action=vars(ctx).get("_last_click")
                if (action is not previous and not clicks.unsent(ctx,action)
                        or action and (action.requested or action.uncertain)
                        or quota is not None and (quota.pending or (quota.stage,quota.tier)!=(name,chosen))):
                    raise
                page=frame=ctx._tier_read=None
                if not retrying.wait_retry(ctx,budget[0]+1,deadline=deadline,report=False):
                    raise RuntimeError("本关入场重定位已到上限，未重复进本")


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
        incidents.signal(ctx,"wrong_view")
        raise RuntimeError("未在本窗口核实战斗模式，未进本")
    # 由双栏选阶页锁定目标。入场按钮与点击前的最后一帧均沿用同一份余额下限。
    if quota is not None:
        quota.pin(name,chosen)
    enter_selected(ctx,name,chosen,page,frame,quota)
    return chosen


def battle_marker(ctx):
    """只有同一场原帧且其后没有输入时，才能复用战斗交接的白标或交互证据。"""
    marker=vars(ctx).get("_victory_marker")
    return bool(marker and marker[:2]==(vars(ctx).get("last_dungeon"),ctx.focus_epoch)
                and ctx._frame is not None and ctx.focus_epoch==ctx.frame_epoch
                and not ctx.focus_pending.is_set() and not vars(ctx).get("_reward_opened")
                and marker[2] is ctx._frame and marker[3]==ctx.delivered)


def reward_visible(ctx,*,initial=None):
    """在战后动画消退时复查两帧白色标记或唯一的领取提示，始终不按 F。"""
    record_reward(ctx,"rw_wait")
    ctx.check()
    verified=battle_marker(ctx)
    vars(ctx).pop("_victory_marker",None)
    if verified:
        record_reward(ctx,"rw_chest")
        record_reward(ctx,"rw_reuse")
        return True
    def probe(frame):
        if not vision.exploration(frame):
            return None
        try:
            target=beacon.interaction(frame)
        except beacon.PromptDrift as error:
            # 残字不能授权交互，但本帧还可独立核实白标。
            incidents.signal(ctx,"unstable",frame=frame,error=error,expected="领取")
            target=None
        if target:
            return True,None
        current=beacon.locate(frame)
        return (False,current) if current else None

    try:
        found=reading.confirmed(ctx,probe,initial=initial,code="dungeon_return",pause=.11,
                                ready=lambda item:item[0],same=lambda a,b:b[1].same_marker(a[1]))
    except retrying.FrameChanged:
        record_reward(ctx,"rw_focus")
        raise
    if found:
        record_reward(ctx,"rw_prompt" if found[0] else "rw_chest")
        return True
    incidents.signal(ctx,"dungeon_return")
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
        from modules.dungeon.repeat import dungeon_recovery
        actions,feedback=dungeon_recovery.fight(ctx,boss=name in cards.METHODS,quota=quota)
    finally:
        # 退出、急停、识别中断都清空入口标记，防止别的战斗借用本局核对结果。
        ctx.material_stage=None
    return finish_battle(ctx,name,chosen,quota=quota,seek_reward=seek_reward)


def finish_battle(ctx,name,tier,*,quota,seek_reward):
    """各普通副本共用本场交接。连刷、试跑由其调用者接续，普通单场按设置接近或原地确认。"""
    label=f"{name} · {tiers.title(tier)}"
    if quota is not None or vars(ctx).get("_trial_row") is not None or vars(ctx).get("_replay_stage")==name:
        return label+" · 战斗结束，等待核实本场奖励"
    from modules.dungeon.repeat import dungeon_recovery
    return label+" · "+dungeon_recovery.after_win(ctx,name,tier,approach=seek_reward)
