"""可从主菜单进入的独立免费日常。每个项目只能走自己登记的菜单入口。"""
from dataclasses import dataclass
import time
import numpy as np
import vision
from devtools import activity_marks,affairs,field,panels


# 起始页与路径分开登记，支持直接从对应的任务页接手，不能从别的页面按通用返回键。
PATHS={"estate":("activity_hub","estate_card"),"passbook":("pass_menu",),"stages":("stage_menu",)}
PREVIEWS={"estate_preview":"estate","pass_preview":"passbook","stage_preview":"stages"}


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
    """识别已在目标界面的标题，不用菜单中的同名按钮代替。后续模块仍需核对该页完整上下文。"""
    if kind=="estate":
        return bool(page.only(("城市地产",),(90,28,243,102)))
    if kind=="passbook":
        return bool(page.only(("侦探行令",),(99,25,219,65)))
    if kind=="stages":
        return bool(page.only(("阶段计划",),(90,30,235,100)))
    return False


def enter(ctx,kind):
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
        raise RuntimeError("请从空闲城市、主菜单或对应日常页开始")
    if candidate:
        steps=steps[steps.index(candidate[0]):]
        for step in steps:
            ctx.check()
            action,target,data=affairs.wait(ctx,(step,),candidate=candidate)
            affairs.send(ctx,action,target,data)
            candidate=None
        return None
    initial=(p,f)
    if p.world():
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
            check=ctx.frame()
            if not vision.exploration(check) or not beacon.interaction(check):
                raise RuntimeError("战后奖励点已变化，未打开菜单")
            ctx.log("已核实战后交互，只打开主菜单，不领取副本奖励")
        # 只有打开主菜单这一步使用城市动态背景检查，后续领取不得复用这里的阶段。
        ctx.phase="menu"
        ctx.key("esc",.065)
        initial=None
    for step in steps:
        ctx.check()
        action,target,data=affairs.wait(ctx,(step,),initial=initial)
        affairs.send(ctx,action,target,data)
        initial=None
    return None


def home(ctx,*,via_hub=False):
    """从已核实的日常顶层返回后等待城市或菜单，其他交互与奖励提示不算成功。"""
    from devtools.sequence import _home
    if via_hub:
        # 城中动向打开的子页可能返回棋盘。只有地产入口主动声明这一步，不给其他任务追加返回键。
        page,_=panels.wait_page(ctx,lambda p:_home(p) or affairs.target(p,"hub_back"),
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
    timeout,limit,pause=18.,24,.055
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
                    and not vision.fixed_page(frame,(probe[1],)).has(probe[0])):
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
            state=chores._receipt(ctx,chores._View(frame,page),receipt,closed)
            if state is not None:
                closed=state
                last=None
                continue
        elif page.obtained():
            raise RuntimeError(f"已存在奖励提示，未处理{title}")
        info=read(page,frame)
        if info is None or receipt and not closed or accept and not accept(info):
            last=None
            continue
        # 只有首次读页才能凭已点亮的目标提前返回。领后即使另一个按钮亮起，也须两帧确认原项变化。
        # 协助重派只比较右上角的席位数，左侧普通收益就绪不会让它提前通过。
        signature=info.occupied if stable_slots else info.signature()
        immediate=(not stable_slots and not receipt and accept is None
                   and (getattr(info,"ready",False) or getattr(info,"assist",False)))
        ctx.check()
        if (immediate or last is not None and signature==last) and time.monotonic()<end:
            return View(page,frame,info)
        last=signature
    raise RuntimeError(f"{title}页面或回执没有连续核实，未重复操作")


def verify(ctx,view,label,read):
    """在操作前复用业务识别的当前帧，输入层统一核对落点图案，不再读第三次整页。"""
    ctx.check()
    if label is not None and view.frame is vars(ctx).get("_frame") and ctx.frame_epoch==ctx.focus_epoch:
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
            break
    raise RuntimeError("未读清日常目标，未操作")
