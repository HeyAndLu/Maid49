"""可从主菜单进入的独立免费日常。每个项目只能走自己登记的菜单入口。"""
from dataclasses import dataclass
import time
import numpy as np
import vision
from devtools import activity_marks,affairs,field,panels,menu_recovery


# 起始页与路径分开登记，支持直接从对应的任务页接手，不能从别的页面按通用返回键。
PATHS={"estate":("activity_hub","estate_card"),"passbook":("pass_menu",),"stages":("stage_menu",)}
PREVIEWS={"estate_preview":"estate","pass_preview":"passbook","stage_preview":"stages"}


class MenuUnavailable(RuntimeError):
    """连续三次只点过主菜单同一入口，最终仍在该菜单。上层可跳过本项，不需要再按返回。"""


def run(ctx,task_id):
    """将城市任务及对应的预览交给同一个处理器，只有正式任务可以收取奖励。"""
    kind=PREVIEWS.get(task_id,task_id)
    if kind=="estate":
        from devtools import estate
        return estate.run(ctx,preview=task_id in PREVIEWS)
    if kind=="passbook":
        from devtools import passbook
        return passbook.run(ctx,preview=task_id in PREVIEWS)
    if kind=="stages":
        from devtools import stages
        return stages.run(ctx,preview=task_id in PREVIEWS)
    raise ValueError("未知的城市日常")


def _is_current(page,kind):
    """决定是否交给目标页继续只读观察。菜单里的同名按钮不足为证，实际输入前须由业务核对完整页。"""
    if kind=="estate":
        from devtools import estate
        return estate.home_hint(page)
    if kind=="passbook":
        return bool(page.only(("侦探行令",),(99,25,219,65)))
    if kind=="stages":
        return bool(page.only(("阶段计划",),(90,30,235,100)))
    return False


def _menu_click(ctx,kind,action,button,data):
    """按原路径发送主菜单入口。参数为控制器、项目、动作及原读数，切页后返回，由下一步照常认页。"""
    import desktop
    from devtools import duel,receipts
    # 只允许这三个主菜单的无消费入口。棋盘上的地产卡和进入任务后的操作都不在补点范围内。
    if action not in ("activity_hub","pass_menu","stage_menu") or action!=PATHS[kind][0]:
        raise ValueError("不是该项目的主菜单入口")
    index,rows=activity_marks.PLAN[action]
    x,y,w,h,names=rows[index]
    source=data[1]
    game,epoch,actions=ctx.game,ctx.focus_epoch,ctx.actions
    history,ledger,claimed=ctx.run_record,ctx.ledger,ctx.claim_attempted
    owner=ledger.owner if ledger is not None else None
    # 与控制器 _park_click 的 1080p 空白点共用位置。仅用于核对本次停靠，绝不点击此处。
    origin,rest=game.point(x,y),game.point(760,852)
    # 上排待办事项、城中大事和下排另一个入口不受指针遮挡。阶段计划被点时下排改看城中动向。
    anchors=(rows[0],rows[4],rows[1 if action=="stage_menu" else 2])
    boxes=tuple((a-u,b-v,a+u,b+v) for a,b,u,v,_ in anchors)

    def unchanged(frame,count):
        """核对本轮已发菜单点击数 count 和当前帧。任何切窗、接管、插入动作或未结账都撤销补点。"""
        ctx.check()
        # claim_attempted 是整轮标记，前项已结清的领取不属于本项。动作计数同时排除插入的月卡和教学。
        if (frame is None or frame is not ctx._frame or ctx.game is not game or ctx.phase!=action
                or ctx.focus_pending.is_set() or ctx.frame_epoch!=epoch or ctx.focus_epoch!=epoch
                or not ctx.writable or ctx.actions!=actions+count or ctx.claim_attempted!=claimed
                or history is None or history is not ctx.run_record or history.pending
                or ledger is None or ledger is not ctx.ledger or ledger.owner!=owner
                or kind=="estate" and ctx.estate_sent.is_set()
                or any(vars(ctx).get(k) for k in ("_payment","cost_token","_reward_quote","_monthly","_again","_stage_reward"))
                or vars(ctx).get("_menu_park")!=parked
                or desktop.win32api.GetCursorPos()!=(rest if parked else origin)):
            return False
        # 先比原位三处独立笔画。目标整框沿用输入看护的 0.48 下限，左半框避开指针中心四像素，
        # 另用 same_feature 默认较严的文字阈值。初次认出的名字不能只靠相邻按钮或旧坐标延用。
        return (all(vision.same_feature(source,frame,box) for box in boxes)
                and vision.same_feature(source,frame,(x-w,y-h,x+w,y+h),.48)
                and vision.same_feature(source,frame,(x-w,y-h,x-4,y+h)))

    # 含首次最多三次。每次发送仍经原有同帧点击、授权、F9、临按前按钮轮廓与输入看护检查。
    for count in range(1,4):
        affairs.send(ctx,action,button,data)
        # 移动成功必须对应本次菜单、前台代次、动作序号、原落点和空白点。玩家移到相同位置不算停靠。
        parked=vars(ctx).get("_menu_park")
        if parked is not None and parked!=(action,epoch,actions+count,origin,rest):
            return
        # 切页时尽早把控制交还原读页器。停在原页才等满 1.2 秒，沿用地图导航的较长动画等待。
        for delay in (.16,.32,.72):
            ctx.wait(delay)
            frame=duel.sample(ctx)
            if not unchanged(frame,count):
                return
        # 相隔 120 毫秒的连续两张新帧均需读全三个原位菜单名，阈值同固定入口预读。
        # 额外留两帧给局部漏字，遇到切页、暗帧或失焦仍立即撤销，不拼接前后不连续的读数。
        # 停靠后文字无遮挡，两次都要完整读到目标本名。未停靠只接受指针仍压着原位置的情况。
        marks=anchors+(rows[index],) if parked else anchors
        regions=boxes+((x-w,y-h,x+w,y+h),) if parked else boxes
        matched=0
        for i in range(4):
            if i:
                ctx.wait(.12)
                frame=duel.sample(ctx)
                if not unchanged(frame,count):
                    return
            if not vision.clear_frame(frame):
                matched=0
                continue
            words=vision.words_at(frame,*regions)
            valid=len(words)==len(marks) and all(
                (s in names and q>vision.PAGE_SCORE) if row is rows[index] else vision.page_word(s,q,row[-1])
                for (s,q),row in zip(words,marks))
            matched=matched+1 if valid else 0
            if matched==2:
                break
        else:
            return
        # 仅局部连续成立后检查一次整页。行令页的正常商品陈列留给原模块判断，不能套用菜单规则。
        page=vision.scan(frame).check_update()
        if _is_current(page,kind) or page.only(("城中动向",),(80,32,220,102)):
            return
        if (vision.clear_navigation(page).obtained() or page.has(
                "领取","是否","取消","确认","放弃","点击空白","消耗","派遣","暂停中","交谈","对话","进入历练","击败所有敌人")):
            raise RuntimeError("日常入口出现提示或未结束的交互，未补点")
        if not page.main_menu() or button.text not in names:
            return
        # 指针恰在落点且遮字时允许凭原标签的可见笔画复核。若读到明确的其他按钮，不用旧名称替代。
        if any(abs(t.x-x)<=w and abs(t.y-y)<=h and t.confidence>=.65 and t.text not in names
               and t.text not in button.text for t in page.labels):
            return
        ledger.require_clear(receipts.topics(kind))
        if count<3:
            ctx.log(f"{button.text}仍在主菜单 · 核对补点 {count}/2")
            vision.wait_retry(ctx,count)
        # 整页识别和查账可能耗时。重新取图排除迟到的切页，空帧、失焦或未知页一律不再发原导航。
        for fresh in vision.samples(ctx,observe_only=True):
            if not vision.clear_frame(fresh):
                continue
            if not unchanged(fresh,count):
                return
            if parked:
                current=activity_marks.probe(fresh,(action,))
                if not current or current[1].text!=button.text:
                    continue
                button=current[1]
            break
        else:
            return
        ctx.check()
        # 最后一次 check 也可能等过切窗。旧代次既不能点击，也不能让上层据此跳过本项。
        if (ctx.focus_epoch!=epoch or ctx.focus_pending.is_set() or fresh is not ctx._frame
                or desktop.win32api.GetCursorPos()!=(rest if parked else origin)):
            return
        if count==3:
            raise MenuUnavailable(f"{button.text}两次补点后仍在主菜单，未进入任务")
        data=(None,fresh)


def enter(ctx,kind):
    """只重试城市入口，不把已经领取、协助或核过的其他日常放回执行队列。"""
    return menu_recovery.route(ctx,lambda:_enter(ctx,kind))


def _enter(ctx,kind):
    """从城市、主菜单或对应奖励页接入。已在目标页时返回同帧文字和图片，完成导航则由模块重读。"""
    if kind not in PATHS:
        raise ValueError("未知的城市日常")
    ctx.phase=kind
    # 常见起点是上一个任务刚刚确认过的主菜单。先从预设区域识别候选，仍保持第二帧整页核对与落点检查。
    steps=PATHS[kind]
    for f in vision.samples(ctx,attempts=6,notify_after=2):
        if f is None:
            continue
        candidate=activity_marks.probe(f,steps)
        if candidate:
            break
        p=vision.scan(f).check_update()
        ctx.check()
        if p.blocking_notice() or p.obtained():
            raise RuntimeError("日常入口有未处理的提示，未操作")
        if _is_current(p,kind):
            return p,f
        p.safe()
        # 上一轮日常或试跑会停在漫游页。只退出已经核实的待办页，不靠反复按 Esc 猜层级。
        if p.only(("待办事项",),(65,20,245,65)):
            from devtools import lineup
            p,f=lineup.leave_agenda(ctx,p,f)
            ctx.phase=kind
            if p.world():
                p,f=panels.start(ctx)
        if p.world() or p.main_menu():
            break
        # 途中接手只认单个已核实的下一步。有多个有效入口时不能用再读覆盖歧义。
        matches=[i for i,item in enumerate(steps) if i and affairs.target(p,item,f)]
        if len(matches)>1:
            raise RuntimeError("日常入口有多个候选，未操作")
        if matches:
            steps=steps[matches[0]:]
            break
    else:
        raise menu_recovery.Unreadable("请从空闲城市、主菜单或对应日常页开始")
    if candidate:
        steps=steps[steps.index(candidate[0]):]
    initial=None if candidate else (p,f)
    if not candidate and p.world():
        anchor=field.target(p,"menu",f)
        # 实机单场寻路结束会停在白色光柱旁，只允许 Esc 打开主菜单。已打开的领取面板、已报价
        # 或其他含领取字样的场景不得走这里，不能为进入日常误按 F 或接受放弃。
        from devtools import beacon
        reward=(p.has("领取奖励") and not vars(ctx).get("_reward_opened") and not vars(ctx).get("_payment")
                and not vars(ctx).get("cost_token") and beacon.prompt(f,p) and vision.exploration(f))
        if (not anchor or p.has("交谈","对话","已获得","确认","取消","消耗","击败所有敌人","放弃","重新挑战")
                or p.has("领取") and not reward):
            raise RuntimeError("请先返回空闲城市或主菜单，未进入日常")
        if reward:
            vision.require_view(ctx,lambda current:vision.exploration(current) and beacon.interaction(current),
                                "战后交互与菜单",attempts=5)
            ctx.log("已核实战后交互，只打开主菜单，不领取副本奖励")
        # 只有打开主菜单这一步使用城市动态背景检查，后续领取不得复用这里的阶段。
        ctx.phase="menu"
        ctx.key("esc",.065)
        initial=None
    for step in steps:
        ctx.check()
        action,target,data=affairs.wait(ctx,(step,),initial=initial,candidate=candidate)
        if action==PATHS[kind][0]:
            _menu_click(ctx,kind,action,target,data)
        else:
            # 已进城中动向的地产卡仍只按一次，不能将棋盘停留误报为主菜单未进任务。
            affairs.send(ctx,action,target,data)
        initial=candidate=None
    return None


def home(ctx,*,via_hub=False):
    """从已核实的日常顶层返回后等待城市或菜单，其他交互与奖励提示不算成功。"""
    from devtools.sequence import _home
    if via_hub:
        # 城中动向打开的子页可能返回棋盘。只有地产入口主动声明这一步，不给其他任务追加返回键。
        def arrived(page):
            """只决定是否结束转场等待。两个标题可引导复读，不授权返回键。"""
            if _home(page) or affairs.target(page,"hub_back"):
                return True
            # 实机地产卡指针可能遮掉一个字，分区只读到顶部和中央标题。
            # 交给下面的 field.step 在新原图上核实全部返回依据。不得沿用分区读数按键。
            return bool(page.only(("城中动向",),(80,32,220,102))
                        and page.only(("万能事务",),(864,372,1056,441))
                        and not page.blocking_notice() and not page.has("确认","取消","是否","放弃","领取","消耗"))
        page,_=panels.wait_page(ctx,arrived,
                                "地产已回到上一级",region="estate_hub")
        if _home(page):
            return
        field.step(ctx,"hub_back")
    panels.wait_page(ctx,_home,"日常已返回主菜单或城市",region="agenda")


@dataclass(frozen=True,eq=False)
class View:
    """一张原始帧、整页读数及该任务的判定结果，供本次复核使用。"""
    page:vision.Page
    frame:np.ndarray
    info:object


def stable(ctx,read,title,*,initial=None,receipt=False,accept=None,stable_slots=False,heading=None):
    """核对同一任务的连续读数。receipt 要求新发奖，heading 可给出转场中预看的标题及范围。"""
    from devtools import chores,duel
    # 保留每段 18 秒、最多 24 次完整识别的原上限。黑场和标题尚未出现的局部预读不占整页次数。
    # 地产收益已按后冷却行可能晚于里程碑淡入，给原回执两倍观察期，不重放领取。
    cooling=ctx.phase=="estate_claim" and accept is not None
    timeout,limit,pause=(36.,48,.055) if cooling else (18.,24,.055)
    end=time.monotonic()+timeout
    scans=0
    fallback=0.
    epoch=ctx.focus_epoch
    last=None
    closed=False
    # 即使只遇到暗帧也受观察次数和单调时钟双重限制，等待仍通过控制器响应 F9。
    for i in range(1+int(timeout/pause)):
        ctx.check()
        if time.monotonic()>=end or scans>=limit:
            break
        if not i and initial is not None:
            page,frame=initial
        else:
            if i:
                ctx.wait(pause)
            frame=duel.sample(ctx)
            if frame is None:
                last=None
                continue
            # 发奖标题按 Page.obtained 的中心和字宽留边。局部预读只跳过转场，不替代整页的费用和遮挡检查。
            # 标题未出现时按原预算平均间隔复查一次整页。已读到有效结果时紧接着复核，不等下个间隔。
            probe=("已获得",(894,198,1026,274)) if receipt and not closed else heading
            if (probe and last is None and time.monotonic()<fallback
                    and not vision.fixed_page(frame,(probe[1],)).only((probe[0],),probe[1])):
                continue
            page=vision.scan(frame)
        scans+=1
        fallback=time.monotonic()+timeout/limit
        ctx.check()
        # 只在同一次前台停留内累计连续证据。切回后不补发先前的动作，也不重复关闭发奖提示。
        if epoch!=ctx.focus_epoch or ctx.frame_epoch!=ctx.focus_epoch or frame is not ctx._frame:
            epoch=ctx.focus_epoch
            last=None
            continue
        if receipt:
            # 阶段奖励有时先出标题后出关闭提示。与邮件共用同一判定，残缺提示只观察，完整提示至多关闭一次。
            gift=chores._View(frame,chores.gift_title(frame,page))
            state=chores._receipt(ctx,gift,receipt,closed)
            if state is not None:
                closed=state
                last=None
                continue
        elif page.obtained():
            raise RuntimeError(f"已存在奖励提示，未处理{title}")
        try:
            info=read(page,frame)
        except vision.TimedOverlay:
            last=None
            continue
        if info is None or receipt and not closed or accept and not accept(info):
            last=None
            # 仅在连续未取证时分组重看。正常的双帧确认不延迟，截止前也不会盲按任何控件。
            if scans%4==0 and scans//4<=vision.MAX_RETRIES:
                vision.wait_retry(ctx,scans//4,deadline=end)
            continue
        # 首次读页也要双帧一致，不能让一条提前亮起的按钮漏掉同页其他可领项。
        # 协助重派只比较右上角的席位数，左侧普通收益就绪不会让它提前通过。
        signature=info.occupied if stable_slots else info.signature()
        ctx.check()
        if (last is not None and signature==last and time.monotonic()<end
                and epoch==ctx.focus_epoch==ctx.frame_epoch and frame is ctx._frame):
            return View(page,frame,info)
        last=signature
    if not receipt and accept is None and not stable_slots:
        raise menu_recovery.Unreadable(f"{title}页面没有连续核实，未重复操作")
    raise RuntimeError(f"{title}页面或回执没有连续核实，未重复操作")


def verify(ctx,view,label,read):
    """在操作前复用业务识别的当前帧，输入层统一核对落点图案，不再读第三次整页。"""
    ctx.check()
    # 写入本号周常或重新核号可能耗去旧图的大部分有效期。预留临按复核时间，慢帧先在原处重读。
    from devtools import screen_guard
    if (label is not None and view.frame is vars(ctx).get("_frame") and ctx.frame_epoch==ctx.focus_epoch
            and time.monotonic()-ctx.last_frame<screen_guard.MAX_AGE/2):
        return view
    # 其他步骤可能已刷新画面。缺字或黑帧只在原位补读，明确变化、其他弹窗、急停都不能重试。
    if label is not None:
        for frame in vision.samples(ctx):
            if frame is None:
                continue
            page=vision.recognized(frame).check_update()
            if page.blocking_notice() or page.obtained():
                break
            value=read(page,frame)
            ctx.check()
            if value is None or ctx.frame_epoch!=ctx.focus_epoch or frame is not ctx._frame:
                continue
            if value.signature()==view.info.signature():
                return View(page,frame,value)
            # 明确的弹窗由上方和业务 read 拦截，读数变化时只重取原目标，绝不改用新卡或新报价。
            continue
    raise RuntimeError("未读清日常目标，未操作")
