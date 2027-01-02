"""可从主菜单进入的独立免费日常。每个项目只能走自己登记的菜单入口。"""
from modules.daily_rewards.click_result import checking, observed_step, relocate
from modules.recovery import clicks, incidents, retrying
from dataclasses import dataclass
import time
import cv2
import numpy as np
from modules.control.vision import position, vision
from modules.session.navigation import activity_marks, affairs, field, panels
from modules.recovery import menu_recovery


# 起始页与路径分开登记，支持直接从对应的任务页接手，不能从别的页面按通用返回键。
PATHS={"estate":("activity_hub","estate_card"),"passbook":("pass_menu",),"stages":("stage_menu",)}
PREVIEWS={"estate_preview":"estate","pass_preview":"passbook","stage_preview":"stages"}


class MenuUnavailable(RuntimeError):
    """完整回读仍停在主菜单，交由上层决定是否跳过本项。"""


@observed_step
def run(ctx,task_id):
    """将城市任务及对应的预览交给同一个处理器，只有正式任务可以收取奖励。"""
    kind=PREVIEWS.get(task_id,task_id)
    if kind=="estate":
        from modules.daily_rewards import estate
        return estate.run(ctx,preview=task_id in PREVIEWS)
    if kind=="passbook":
        from modules.daily_rewards import passbook
        return passbook.run(ctx,preview=task_id in PREVIEWS)
    if kind=="stages":
        from modules.daily_rewards import stages
        return stages.run(ctx,preview=task_id in PREVIEWS)
    raise ValueError("未知的城市日常")


def _is_current(page,kind,frame=None):
    """决定是否交给目标页继续只读观察。菜单里的同名按钮不足为证，实际输入前须由业务核对完整页。"""
    if kind=="estate":
        from modules.daily_rewards import estate
        return estate.home_hint(page)
    if kind=="passbook":
        # 纪事的标题可能比常驻的等级入口后出现。只交给行令读页器，不从此提示取得操作资格。
        from modules.daily_rewards import passbook
        return passbook.list_hint(page,frame)
    if kind=="stages":
        from modules.daily_rewards import stages
        return bool(stages.heading(page,frame))
    return False


def _menu_click(ctx,kind,action,button,data):
    """晚到的目标页、失焦或控件变化会终止本轮。未用的补点不能转给下一步骤。"""
    try:
        return _open_menu(ctx,kind,action,button,data)
    finally:
        if getattr(vars(ctx).get("_last_click"),"phase",None)==action:
            clicks.cancel_retry(ctx)


def _open_menu(ctx,kind,action,button,data):
    """按原路径发送主菜单入口。参数为控制器、项目、动作及原读数，切页后返回，由下一步照常认页。"""
    from modules.control import desktop
    from modules.management.resources import receipts
    from modules.session.preflight import arrival
    # 这里只发主菜单的三个无消费入口。地产卡由下一层的完整棋盘证据单独核对。
    if action not in ("activity_hub","pass_menu","stage_menu") or action!=PATHS[kind][0]:
        raise ValueError("不是该项目的主菜单入口")
    index,rows=activity_marks.PLAN[action]
    x,y,w,h,names=rows[index]
    # 下排与 affairs.target、activity_marks._read_mark 共用菜单原区。预读框只用于加速。
    region=dict(arrival._LOWER).get(names[0],(x-w,y-h,x+w,y+h))
    game,epoch,actions=ctx.game,ctx.focus_epoch,ctx.actions
    history,ledger,claimed=ctx.run_record,ctx.ledger,ctx.claim_attempted
    # 普通收益防重不禁用独立的协助入口。若防重状态在本次导航期间变化，仍撤销补点。
    income_sent=kind=="estate" and ctx.estate_sent.is_set()
    owner=ledger.owner if ledger is not None else None
    # 只读预览的 topics 为空，执行器不创建账本。只允许本次原预览重核其菜单入口。
    preview=ledger is None and PREVIEWS.get(ctx.task_id)==kind

    def clear():
        if ledger is not None:
            ledger.require_clear(receipts.topics(kind))
    # 与控制器 _park_click 的 1080p 空白点共用位置。仅用于核对本次停靠，绝不点击此处。
    rest=game.point(760,852)
    # 上排待办事项、城中大事和下排另一个入口不受指针遮挡。阶段计划被点时下排改看城中动向。
    anchors=(rows[0],rows[4],rows[1 if action=="stage_menu" else 2],rows[index])
    boxes=tuple((a-u,b-v,a+u,b+v) for a,b,u,v,_ in anchors)

    def bound(frame,count):
        """核对原窗口、原动作和看护，不把悬停、夜景或背景变化当作控件移动。"""
        ctx.check()
        # claim_attempted 是整轮标记，前项已结清的领取不属于本项。动作计数同时排除插入的月卡和教学。
        if (frame is None or frame is not ctx._frame or ctx.game is not game or ctx.phase!=action
                or ctx.focus_pending.is_set() or ctx.frame_epoch!=epoch or ctx.focus_epoch!=epoch
                or not ctx.writable or ctx.actions!=actions+count or ctx.claim_attempted!=claimed
                or history is None or history is not ctx.run_record or history.pending
                or ledger is not ctx.ledger or (ledger is None and (not preview or PREVIEWS.get(ctx.task_id)!=kind))
                or ledger is not None and (ledger.owner!=owner or ledger.pending())
                or kind=="estate" and ctx.estate_sent.is_set()!=income_sent
                or any(vars(ctx).get(k) for k in ("_payment","cost_token","_reward_quote","_monthly","_again","_stage_reward"))
                or vars(ctx).get("_menu_park")!=parked
                or desktop.win32api.GetCursorPos()!=(rest if parked else origin)):
            return False
        return True

    def menu_visible(frame):
        """只用于判断是否仍值得等菜单转场。输入资格还须由完整页面与原入口独立给出。"""
        # 一处目标加待办锚点即可提示原页。若指针遮字，另看未被点击的三处标题中的两处。
        words=vision.words_at(frame,*boxes)
        hits=[bool(vision.page_word(word,score,row[-1])) for (word,score),row in zip(words,anchors)]
        if len(hits)==4 and (hits[0] and hits[3] or sum(hits[:3])>=2):
            return True
        return bool(activity_marks.probe(frame,(action,)))

    def conflict(page):
        """排除同一格里与原入口矛盾的高分读数，初次判定和补点前使用同一规则。"""
        labels=[t for t in page.labels if position.inside(t.x,t.y,region)
                and vision.page_word(t.text,t.confidence,names)==button.text]
        if len(labels)!=1 or not labels[0].bounds:
            return True
        left,top,right,bottom=labels[0].bounds
        return any(t is not labels[0] and left<=t.x<=right and top<=t.y<=bottom
                   and vision.literal_score(t.text,t.confidence) and t.text not in button.text for t in page.labels)

    # 地产沿用 PageTurn，另两个无副作用的菜单走普通打开许可。
    gate=retrying.PageTurn(ctx) if kind=="estate" else None
    for count in (1,2):
        # affairs.send 内部会重测控件并仅在未发时重定位。不要用更早的字心猜实际送达点。
        before=ctx.delivered
        with checking(ctx):
            if affairs.send(ctx,action,button,data) is False:
                return
        # 首次发送后立即核对输入序号，切窗或其他动作插入时停止。
        if count==1 and gate is not None:
            ctx.check()
            if (game,epoch)!=(ctx.game,ctx.focus_epoch) and ctx.delivered==gate.start[3]+1:
                # 原入口已发，窗口平移后只能等本次目标页，不能续签原补点。
                fresh=retrying.observe(ctx)
                if fresh is not None and ctx.same_window_after_shift(game,epoch):
                    return
            gate.sent(ctx)
        # 只有本次实际送达的坐标才可与桌面停靠记录核对。异常时只观察后继，不能沿用补点。
        act=vars(ctx).get("_last_click")
        if (not act or act.game is not game or act.epoch!=epoch or act.task!=ctx.task_id
                or act.phase!=action or not act.point or not act.sent_at or act.uncertain
                or act.before!=before or ctx.delivered!=before+1):
            return
        origin=game.point(*act.point)
        parked=vars(ctx).get("_menu_park")
        if parked is not None and parked!=(action,epoch,actions+count,origin,rest):
            return
        # 切页时尽早把控制交还原读页器。停在原页才等满 1.2 秒，沿用地图导航的较长动画等待。
        for delay in (.16,.32,.72):
            ctx.wait(delay)
            frame=retrying.observe(ctx)
            if frame is None:
                incidents.signal(ctx,"read")
                return
            if not bound(frame,count) or not menu_visible(frame):
                return
        # 两张相邻新图核对菜单身份，不要求同一组背景笔画或所有装饰同时可读。
        # 原入口必须在下方整页中重新定位，切页或失焦立即取消。
        matched=0
        visible=frame
        for frame in retrying.pairs(ctx,initial=visible,pause=.12):
            if frame is None:
                matched=0
                continue
            if not bound(frame,count):
                return
            if not vision.clear_frame(frame):
                incidents.signal(ctx,"daily",frame=frame)
                matched=0
                continue
            if (frame is not visible or frame.flags.writeable) and not menu_visible(frame):
                # 可能已经离开，交给目标页等待器核对，不能据此授权补点。
                return
            matched+=1
            if matched==2:
                break
        else:
            return
        # 仅局部连续成立后检查一次整页。行令页的正常商品陈列留给原模块判断，不能套用菜单规则。
        page=vision.recognized(frame).check_update()
        if _is_current(page,kind,frame) or kind=="estate" and page.only(("城中动向",),(80,32,220,102)):
            # 标题只说明页面可能已切换，实际成功交目标页完整证据确认。
            return
        if (vision.clear_navigation(page).obtained() or page.has(
                "领取","是否","取消","确认","放弃","点击空白","消耗","派遣","暂停中","交谈","对话","进入历练","击败所有敌人")):
            clicks.failed(ctx,"daily",frame=frame)
            raise RuntimeError("日常入口出现提示或未结束的交互，未补点")
        if not page.main_menu() or button.text not in names:
            clicks.failed(ctx,"daily",frame=frame)
            return
        # 预读框心只标识候选区域，整页仍须命中同一菜单格内的唯一入口。
        if conflict(page):
            clicks.failed(ctx,"daily",frame=frame)
            return
        original=affairs.target(page,action,frame)
        if not original or original.text!=button.text:
            clicks.failed(ctx,"daily",frame=frame)
            return
        if count==2:
            clicks.failed(ctx,"same_page",frame=frame,same_page=True,attempt=count)
            clear()
            raise MenuUnavailable("日常入口补点后仍在主菜单，停止原地点击")
        # 地产入口的 PageTurn 自带公共点击许可，其他普通菜单直接申请，二者互斥。
        if gate is not None:
            allowed=gate.allow_repeat(ctx,frame)
        else:
            allowed=clicks.retry_once(ctx,frame,kind="open",same_page=True,same_target=True,unchanged=True)
        if allowed is not True:
            clicks.failed(ctx,"same_page",frame=frame,same_page=True,attempt=count)
            clear()
            raise RuntimeError("未获普通入口补点许可，停止原地点击")
        # 整页识别和查账可能耗时。重新取图排除迟到的切页，空帧、失焦或未知页一律不再发原导航。
        clear()
        for fresh in retrying.samples(ctx,observe_only=True):
            if fresh is None:
                incidents.signal(ctx,"read")
                continue
            if not vision.clear_frame(fresh):
                clicks.failed(ctx,"daily",frame=fresh)
                continue
            if not bound(fresh,count):
                clicks.failed(ctx,"daily",frame=fresh)
                return
            # 补点必须由新帧重新定位。遮字时宁可只观察，也不用首帧按钮。
            # 固定框缺字时允许整页的区域唯一命中，也要排除未完成交互和同格矛盾。
            final=vision.recognized(fresh).check_update()
            if (final.blocking_notice() or final.obtained() or final.dialog()
                    or final.has("领取","确认","取消","消耗","派遣","暂停中","交谈","对话","放弃")):
                clicks.failed(ctx,"blocked",frame=fresh)
                return
            if not final.main_menu():
                return
            if conflict(final):
                clicks.failed(ctx,"daily",frame=fresh)
                return
            current=affairs.target(final,action,fresh)
            if not current:
                clicks.failed(ctx,"read",frame=fresh)
                continue
            if current.text!=button.text or not bound(fresh,count):
                clicks.failed(ctx,"motion",frame=fresh)
                return
            # 发送层根据菜单格使用登记的安全落点，不把候选框心冒充当帧读数。
            button=current
            data=(final,fresh)
            break
        else:
            return


def lettering(frame,area,contrast):
    """仅供转场选帧。看成行细笔画，忽略大块亮底、斜带和物品图标；超时仍按原页面判据读。"""
    l,t,r,b=position.expand(area)
    gray=cv2.cvtColor(frame[t:b,l:r],cv2.COLOR_BGR2GRAY)
    ink=cv2.morphologyEx(gray,cv2.MORPH_TOPHAT,np.ones((5,5),np.uint8))>=contrast
    return np.count_nonzero(ink.sum(axis=0)>=3)>=35 and np.count_nonzero(ink.sum(axis=1)>=10)>=9


def arrival_frame(ctx,action,ready,limit,title):
    """已送达普通切页时，先以小区域等候实际内容。首个可读帧原样交接，超时交还正式判页，不能凭提示点按。"""
    ticket=vars(ctx).get("_last_click")
    if (not ticket or ticket.phase!=action or not ticket.sent_at or ticket.uncertain
            or ticket.task!=ctx.task_id or ticket.before+1!=ctx.delivered):
        return None
    until=min(ctx.end,ticket.sent_at+limit)
    while time.monotonic()<until:
        ctx.check()
        if (ticket is not vars(ctx).get("_last_click") or ticket.game is not ctx.game
                or ticket.epoch!=ctx.focus_epoch or ticket.before+1!=ctx.delivered or ctx.focus_pending.is_set()):
            return None
        frame=retrying.observe(ctx)
        if frame is None:
            return None
        if ready(frame):
            ctx.check()
            if (frame is ctx._frame and ticket.game is ctx.game and ctx.frame_epoch==ticket.epoch==ctx.focus_epoch
                    and ticket.before+1==ctx.delivered and not ctx.focus_pending.is_set()):
                ctx.log(f"{title} · 实际内容已出现，沿用到达帧，距点击 {time.monotonic()-ticket.sent_at:.2f} 秒")
                return frame
            return None
        ctx.wait(.09)
    return None


def enter(ctx,kind):
    """只重试城市入口，不把已经领取、协助或核过的其他日常放回执行队列。"""
    return menu_recovery.route(ctx,lambda:_enter(ctx,kind))


def _enter(ctx,kind):
    """从城市、主菜单或对应奖励页接入。已在目标页时返回同帧文字和图片，完成导航则由模块重读。"""
    if kind not in PATHS:
        raise ValueError("未知的城市日常")
    ctx.phase=kind
    # 预设区域只提供候选。完整页面、原入口和实际落点仍由 affairs.wait 及控制器核对。
    steps=PATHS[kind]
    for f in retrying.samples(ctx):
        if f is None:
            incidents.signal(ctx,"read")
            continue
        candidate=activity_marks.probe(f,steps)
        if candidate:
            break
        p=vision.recognized(f).check_update()
        ctx.check()
        if p.blocking_notice() or p.obtained():
            incidents.signal(ctx,"daily",frame=f)
            raise RuntimeError("日常入口有未处理的提示，未操作")
        if _is_current(p,kind,f):
            return p,f
        p.safe()
        # 上一轮日常或试跑会停在漫游页。只退出已经核实的待办页，不靠反复按 Esc 猜层级。
        if p.only(("待办事项",),(65,20,245,65)):
            from modules.combat import lineup
            p,f=lineup.leave_agenda(ctx,p,f)
            ctx.phase=kind
            if p.world():
                p,f=panels.start(ctx)
        # 已确认是城市但 Alt 和轮盘都漏读时，按同一入口的剩余轮数取新帧。
        world=p.world()
        anchor=field.target(p,"menu",f) if world else None
        if (world and not p.has("交谈","对话","已获得","确认","取消","消耗","击败所有敌人",
                                   "放弃","重新挑战","领取") and not anchor):
            incidents.signal(ctx,"daily",frame=f)
            continue
        if world or p.main_menu():
            break
        # 途中接手只认单个已核实的下一步。有多个有效入口时不能用再读覆盖歧义。
        matches=[i for i,item in enumerate(steps) if i and affairs.target(p,item,f)]
        if len(matches)>1:
            incidents.signal(ctx,"daily",frame=f)
            raise RuntimeError("日常入口有多个候选，未操作")
        if matches:
            steps=steps[matches[0]:]
            break
        incidents.signal(ctx,"daily",frame=f)
    else:
        raise menu_recovery.Unreadable("请从空闲城市、主菜单或对应日常页开始")
    if candidate:
        steps=steps[steps.index(candidate[0]):]
    initial=None if candidate else (p,f)
    if not candidate and world:
        # 实机单场寻路结束会停在白色光柱旁，只允许 Esc 打开主菜单。已打开的领取面板、已报价
        # 或其他含领取字样的场景不得走这里，不能为进入日常误按 F 或接受放弃。
        from modules.dungeon.repeat import beacon
        reward=(p.has("领取奖励") and not vars(ctx).get("_reward_opened") and not vars(ctx).get("_payment")
                and not vars(ctx).get("cost_token") and beacon.prompt(f,p) and vision.exploration(f))
        if (not anchor or p.has("交谈","对话","已获得","确认","取消","消耗","击败所有敌人","放弃","重新挑战")
                or p.has("领取") and not reward):
            incidents.signal(ctx,"daily",frame=f)
            raise RuntimeError("请先返回空闲城市或主菜单，未进入日常")
        if reward:
            retrying.require_view(ctx,lambda current:vision.exploration(current) and beacon.interaction(current),
                                 "战后交互与菜单")
            ctx.log("已核实战后交互，只打开主菜单，不领取副本奖励")
        # 只有打开主菜单这一步使用城市动态背景检查，后续领取不得复用这里的阶段。
        ctx.phase="menu"
        ctx.key("esc",.065)
        initial=None
    for step in steps:
        ctx.check()
        if step!=steps[0]:
            with checking(ctx):
                action,target,data=affairs.wait(ctx,(step,),initial=initial,candidate=candidate)
                clicks.confirm(ctx,frame=data[1])
        else:
            action,target,data=affairs.wait(ctx,(step,),initial=initial,candidate=candidate)
        if action==PATHS[kind][0]:
            _menu_click(ctx,kind,action,target,data)
        else:
            # 城市活动页上的地产卡以主标题和原卡片为证。这里只负责打开主页。

            def locate(frame):
                """要求棋盘完整、原卡片唯一、同一文字与落点，同时还没有进入地产。"""
                page=vision.recognized(frame).check_update()
                if page.blocking_notice() or page.obtained() or page.dialog() or _is_current(page,kind,frame):
                    return None
                button=affairs.target(page,action,frame)
                return button if button and button.text==target.text else None

            with checking(ctx):
                affairs.send(ctx,action,target,data)
                fresh=relocate(ctx,"open",locate)
                if fresh is not None:
                    affairs.send(ctx,action,fresh,(vision.recognized(ctx._frame),ctx._frame))
        initial=candidate=None
    return None


def home(ctx,*,via_hub=False):
    """从已核实的日常顶层返回后等待城市或菜单，其他交互与奖励提示不算成功。"""
    from modules.management.daily_plan.sequence import _home
    if via_hub:
        # 城中动向打开的子页可能返回棋盘。只有地产入口主动声明这一步，不给其他任务追加返回键。
        direct=None
        def arrived(page):
            """只决定是否结束转场等待。两个标题可引导复读，不授权返回键。"""
            nonlocal direct
            if _home(page):
                direct=page
                return True
            # 实机地产卡指针可能遮掉一个字，分区只读到顶部和中央标题。
            # 交给下面的 field.step 在新原图上核实全部返回依据。不得沿用分区读数按键。
            return bool(page.only(("城中动向",),(80,32,220,102))
                        and page.only(("万能事务",),(864,372,1056,441))
                        and not page.blocking_notice() and not page.has("确认","取消","是否","放弃","领取","消耗"))
        page,_=panels.wait_page(ctx,arrived,
                                "地产已回到上一级",region="estate_hub")
        # 只复用 wait_page 实际交回的那一页。棋盘仍由 field.step 完整核实后才可退出。
        if page is direct:
            return
        field.step(ctx,"hub_back")
    panels.wait_page(ctx,_home,"日常已返回主菜单或城市",region="agenda")


@dataclass(frozen=True,eq=False)
class View:
    """一张原始帧、整页读数及该任务的判定结果，供本次复核使用。"""
    page:vision.Page
    frame:np.ndarray
    info:object


def stable(ctx,read,title,*,initial=None,receipt=False,accept=None,stable_slots=False,heading=None,
           preview=False,scope=None,opening=False):
    """完整的阶段计划、地产首页只读一次，回执与协助席位变化仍单独核实。"""
    from modules.daily_rewards import chores, locate
    from modules.combat import duel
    # 补点复用原步骤的时限。看见明确冷却就直接交还，不等第二次倒计时跳字。
    cooling=ctx.phase=="estate_claim" and accept is not None
    pending=receipt or ctx.phase in ("estate_claim","estate_assist","estate_dispatch")
    timeout,limit,pause=30.,24,.055
    end=min(ctx.end,time.monotonic()+timeout)
    scans=0
    fallback=0.
    epoch=ctx.focus_epoch
    last=None
    closed=False
    retries=0
    unstable=False
    just_closed=False
    if opening and initial is None and heading and not pending:
        # 地产开场有整屏剧情。淡入时可能先读到标题，收益栏仍被叠影遮挡。
        # 沿用行令亮字对比度 82 选帧，暗场每四个原采样间隔仍查标题，不以亮度判页或授权。
        start=time.monotonic()
        until=min(end,start+12)
        probe_at=start
        interval=.18
        name,area=heading
        samples=probes=0
        scan=None
        while time.monotonic()<until:
            ctx.check()
            frame=retrying.observe(ctx)
            if epoch!=ctx.focus_epoch:
                break
            samples+=1
            bright=frame is not None and lettering(frame,area,82)
            if frame is not None and (bright or time.monotonic()>=probe_at):
                probe_at=time.monotonic()+4*interval
                probes+=1
                if vision.local_label(frame,(name,),area,heading=name in vision.PAGE_WORDS):
                    scan=time.monotonic()
                    initial=vision.recognized(frame),frame
                    break
            # 没有标题笔画时合并两个采样间隔。亮字出现就恢复原频率，过场到时交回完整判定。
            left=until-time.monotonic()
            if left>0:
                ctx.wait(min(interval if bright else 2*interval,left))
        elapsed=time.monotonic()
        state=(f"复用到达帧，整页 {(elapsed-scan)*1000:.0f} 毫秒" if scan is not None else "转完整判页")
        ctx.log(f"{title} · 入口转场 {elapsed-start:.1f} 秒，观察 {samples} 次，标题识读 {probes} 次，{state}")
    # 仅复核首张有效读数或刚关闭奖励层时短采样。其余读取失败走限次延迟。
    for i in range(limit):
        ctx.check()
        if i and (last is None or unstable) and not just_closed:
            if retries>=retrying.MAX_RETRIES:
                break
            retries+=1
            if not retrying.wait_retry(ctx,retries,deadline=end,report=False):
                break
        elif i:
            ctx.wait(pause)
        stage_transition=receipt and scope is not None and scope.ticket.name=="stages" and (not i or just_closed)
        just_closed=False
        unstable=False
        if time.monotonic()>=end:
            break
        if not i and initial is not None:
            page,frame=initial
        else:
            frame=None
            if stage_transition:
                from modules.daily_rewards import stages
                frame=stages.result_frame(ctx,scope,closed,end)
            if frame is None:
                frame=retrying.observe(ctx) if pending or i else duel.sample(ctx)
            if frame is None:
                incidents.signal(ctx,"read",pending=pending)
                last=None
                continue
            # 发奖标题按 Page.obtained 的中心和字宽留边。局部预读只跳过转场，不替代整页的费用和遮挡检查。
            # 标题未出现时按原预算平均间隔复查一次整页。已读到有效结果时紧接着复核，不等下个间隔。
            probe=("已获得",(894,198,1026,274)) if receipt and not closed else heading
            # 已发后的原按钮是判断“点击没生效”的依据。不能因新标题没出现就丢掉原页。
            if probe and last is None and time.monotonic()<fallback and not (
                    receipt and not closed or ctx.phase in ("estate_assist","estate_dispatch")):
                name,area=probe
                if name=="协助报告":
                    visible=locate.caption(vision.Page(()),(name,),area,frame=frame)
                else:
                    visible=(vision.fixed_page(frame,(area,)).only((name,),area)
                             or vision.local_label(frame,(name,),area,heading=name in vision.PAGE_WORDS))
                if not visible:
                    incidents.signal(ctx,"daily",frame=frame,attempt=scans,limit=limit)
                    continue
            page=vision.recognized(frame)
        scans+=1
        fallback=time.monotonic()+timeout/limit
        ctx.check()
        # 只在同一次前台停留内累计连续证据。切回后不补发先前的动作，也不重复关闭发奖提示。
        if (epoch!=ctx.focus_epoch or ctx.frame_epoch!=epoch or frame is not ctx._frame
                or ctx.focus_pending.is_set()):
            incidents.signal(ctx,"motion",frame=frame,pending=pending)
            epoch=ctx.focus_epoch
            last=None
            continue
        if time.monotonic()>=end:
            break
        if scope is not None:
            scope.require(ctx,frame)
        sent_before=ctx.delivered
        if receipt:
            # 先检查实际发奖层，缺字只补读。已经看见回执后，永不再用底下的卡片补领。
            gift=chores._View(frame,chores.gift_title(frame,page,ctx=ctx,scope=scope),deadline=end,gift_checked=True)
            state=chores._receipt(ctx,gift,receipt,closed,scope=scope)
            if state is not None:
                just_closed=ctx.delivered!=sent_before or state and not closed
                if not just_closed:
                    incidents.signal(ctx,"read",frame=frame,pending=True)
                closed=state
                last=None
                continue
        elif page.obtained():
            incidents.signal(ctx,"daily",frame=frame)
            raise RuntimeError(f"已存在奖励提示，未处理{title}")
        try:
            if receipt and not closed:
                # 阶段领取的原列、任务、进度都未变时可申请补点，仍不把原卡当作到账。
                if ctx.phase=="stage_claim" and not scope.claim_changed:
                    read(page,frame)
                info=None
            else:
                info=read(page,frame)
            if ctx.delivered!=sent_before:
                action=vars(ctx).get("_last_click")
                if (not action or action.before!=sent_before or action.retries!=1
                        or action.phase!=ctx.phase or ctx.delivered!=sent_before+1):
                    raise RuntimeError("地产或阶段回读时发生其他输入，保留本次记录")
                # 新动作之后只读新图，不能用补点前的旧图再报一次错或作为成功证据。
                last=None
                just_closed=True
                continue
        except vision.TimedOverlay as error:
            incidents.signal(ctx,"daily",frame=frame,error=error)
            last=None
            continue
        except RuntimeError as error:
            incidents.signal(ctx,"blocked",frame=frame,error=error)
            raise
        if info is None or accept and not accept(info):
            report=clicks.failed if pending else incidents.signal
            word,area=(("已获得",(894,198,1026,274)) if receipt and not closed
                       else heading or (title,(0,0,1920,1080)))
            l,t,r,b=position.expand(area)
            found=locate.caption(page,(word,),area) if word=="协助报告" else page.only((word,),area)
            act=vars(ctx).get("_last_click")
            checking_original=bool(act and act.phase==ctx.phase and not act.finished and not act.retries
                                   and ctx.phase in ("estate_claim","estate_assist","estate_dispatch","stage_claim"))
            reason=("same_page" if cooling and info is not None else "read") if checking_original else (
                    "receipt" if pending else "daily")
            report(ctx,reason,frame=frame,region_x=l,region_y=t,region_w=r-l,region_h=b-t,
                   title_found=bool(found),target_valid=info is not None,pending=pending,
                   attempt=retries,limit=retrying.MAX_RETRIES)
            last=None
            continue
        ctx.check()
        if (time.monotonic()>=end or epoch!=ctx.focus_epoch or ctx.frame_epoch!=epoch
                or frame is not ctx._frame or ctx.focus_pending.is_set()):
            incidents.signal(ctx,"motion",frame=frame,pending=pending)
            last=None
            continue
        if (cooling or ctx.phase=="estate_assist" and scope is not None and heading and heading[0]=="协助报告"
                or ctx.phase=="assist_close" and not pending and not stable_slots and scope is None
                or not pending and accept is None and not stable_slots and scope is None
                and (preview or title in ("阶段计划","城市地产"))):
            return View(page,frame,info)
        # 阶段本票已有完整「已获得」、已关闭且回到阶段页。不要再用两帧下方列表核对这笔奖励。
        if receipt and closed and scope is not None and scope.ticket.name=="stages" and scope.gift_close is not None:
            return View(page,frame,info)
        signature=info.occupied if stable_slots else info.signature()
        if last is None:
            last=signature
        elif signature==last:
            return View(page,frame,info)
        else:
            incidents.signal(ctx,"unstable",frame=frame)
            # 本帧读数已完整，保留为下一轮参照。连续变化仍消耗公共补读预算。
            last=signature
            unstable=True
    incidents.signal(ctx,"timeout",attempt=scans,limit=limit,pending=pending)
    if not pending and accept is None and not stable_slots:
        raise menu_recovery.Unreadable(f"{title}页面没有连续核实，未重复操作")
    raise RuntimeError(f"{title}页面或回执没有连续核实，未重复操作")


def back(ctx,view,phase,returnable,*,via_hub=False):
    """已核完的页面只在画面或原窗变化时重新定位，不重复读取领取前状态。"""
    from modules.management.resources import receipts
    receipts.require_settled(ctx)
    ctx.check()
    ctx.phase=phase
    if not ctx.can_reuse(view.frame):
        retrying.require_view(ctx,lambda f:returnable(vision.recognized(f).check_update(),f),"日常原页返回")
    ctx.key("esc",.065)
    home(ctx,via_hub=via_hub)


def verify(ctx,view,label,read):
    """在操作前复用业务识别的当前帧，输入层统一核对落点图案，不再读第三次整页。"""
    ctx.check()
    if label is not None and ctx.can_reuse(view.frame):
        return view
    # 其他步骤可能已刷新画面。缺字或黑帧只在原位补读，明确变化、其他弹窗、急停都不能重试。
    if label is not None:
        for frame in retrying.samples(ctx,observe_only=True):
            if frame is None:
                incidents.signal(ctx,"read")
                continue
            page=vision.recognized(frame).check_update()
            # 本次协助报告下方有唯一“关闭”。交由报告读页器完整核实并只排除
            # 该控件后查遮挡，其他业务仍在这里先执行通用拦截。
            from modules.daily_rewards import estate
            report=(isinstance(view.info,estate.Report) and read in (estate.received,estate.report)
                    and ctx.phase=="estate_dispatch" and vars(ctx).get("_assist_origin") is not None)
            if page.obtained() or not report and page.blocking_notice():
                incidents.signal(ctx,"daily",frame=frame)
                break
            try:
                value=read(page,frame)
            except vision.TimedOverlay as error:
                incidents.signal(ctx,"read",frame=frame,error=error)
                continue
            except RuntimeError as error:
                incidents.signal(ctx,"blocked",frame=frame,error=error)
                raise
            ctx.check()
            if (value is None or ctx.frame_epoch!=ctx.focus_epoch or frame is not ctx._frame
                    or ctx.focus_pending.is_set()):
                incidents.signal(ctx,"daily",frame=frame)
                continue
            if value.signature()==view.info.signature():
                return View(page,frame,value)
            # 协助完成时可能只剩单个完成数。首发前仍须是原报告按钮，两个完整比例冲突继续补读。
            if (ctx.phase=="estate_assist" and isinstance(view.info,estate.Income)
                    and isinstance(value,estate.Income) and view.info.assist is True and value.assist is True
                    and view.info.assist_point and value.assist_point and view.info.ready==value.ready
                    and (view.info.occupied is None or value.occupied is None)):
                return View(page,frame,value)
            # 明确的弹窗由上方和业务 read 拦截，读数变化时只重取原目标，绝不改用新卡或新报价。
            incidents.signal(ctx,"unstable",frame=frame)
    incidents.signal(ctx,"daily",frame=vars(ctx).get("_frame"))
    raise RuntimeError("未读清日常目标，未操作")
