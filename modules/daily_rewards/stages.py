"""阶段计划。领取本页可领单项和完成后的阶段总奖，不点「前往」或翻页。"""
from modules.daily_rewards.click_result import ClaimScope, checking, claim_click, missed, retry_claim
from modules.recovery import clicks, incidents
from dataclasses import dataclass
import re
import time
import unicodedata
import cv2
import numpy as np
from modules.control.vision import position, vision
from modules.daily_rewards import locate
from modules.daily_rewards import city
from modules.management.resources import receipts
from modules.recovery import menu_recovery


# 1080p 国服实机第一排五张完整卡片的横向中心，最右侧露出的第六张卡片不参与点击。
CENTERS=(236,582,927,1273,1619)
TITLE=(90,30,235,100)
DETAIL=("完成阶段所有事项即可领取阶段奖励",)
DETAIL_BOX=(479,174,809,222)
# 1080p 阶段 7 实拍，顶部黄键位于三件总奖右侧。区域只用于查找，落点取实测文字中心。
BONUS_BOX=(1322,137,1470,207)
BONUS_NAME="阶段总奖励"
BONUS_COL=-1
BONUS_STATES=("已领取","奖励已领取","已领取奖励")


# 阶段 8 首次获得四星卡时，1080p 底部先显示「点击空白处继续」，下一层才是「已获得」。
CONTINUE_BOX=(847,966,1074,1040)
CONTINUE_TEXT="点击空白处继续"


def card_continue(page,frame):
    """仅供本笔阶段奖励的展示层。卡名和星数可变，不用它们决定是否继续。"""
    if (page.has("已获得","点击空白区域关闭","领取","取消","确认","是否","选择奖励","消耗","花费","付费")
            or page.safe().blocking_notice()):
        return None
    prompt=locate.one(page,frame,(CONTINUE_TEXT,),CONTINUE_BOX)
    return prompt if prompt and prompt.bounds else None


def result_frame(ctx,scope,closed,deadline):
    """按转场在小区域等首个可用画面。超时照常进入公共识别和补点，不凭亮度判定成败。"""
    # 本机首个原页帧距按下约 60 毫秒，约 1.2 秒时回执已齐。用已有 1.45 秒漏点观察期选帧。
    left=min(1.45,deadline-time.monotonic())
    if left<=0:
        return None
    if closed:
        ready=lambda frame:city.lettering(frame,TITLE,44) and city.lettering(frame,(812,132,926,216),30)
    elif scope.showing_card:
        # 原卡面的底部提示和到账页重合。此时改等上方「已获得」，避免连续点到下一层。
        ready=lambda frame:city.lettering(frame,(888,192,1032,278),55) and city.lettering(frame,CONTINUE_BOX,25)
    else:
        ready=lambda frame:city.lettering(frame,CONTINUE_BOX,25)
    return city.arrival_frame(ctx,ctx.phase,ready,left,"阶段计划")


def _bonus_mark(mark):
    return mark.text in ("领取奖励",*BONUS_STATES) and position.inside(mark.x,mark.y,BONUS_BOX)


@dataclass(frozen=True)
class Plan:
    """当前进度、可领卡片和未完成说明。卡片以标题及所在列区分，避免列表刷新后重复点击。"""
    done:int
    total:int
    ready:tuple
    remaining:tuple
    states:tuple=()

    def signature(self):
        """补点只匹配同一进度、同一目标。正常到账不再比较两次卡片列表。"""
        return self.done,self.total,tuple((i,name) for i,name,_ in self.ready),self.states if not self.ready else ()

    def summary(self):
        """展示可见项，不把屏幕外卡片算作已领。"""
        if any(i==BONUS_COL for i,_,_ in self.ready):
            return f"阶段计划 · {self.done}/{self.total}，阶段总奖励可领"
        items=("。未完成的任务有 "+"、".join(self.remaining)) if self.remaining else ""
        return f"阶段计划 · 已完成 {self.done}/{self.total}，当前可领 {len(self.ready)} 项"+items


def _light(frame,x):
    """按五列分别找唯一圆点。原列宽约 310，列距 345，按红点横向中心分列。"""
    if frame is None:
        return False
    # 纵向额外留出最大红点的半径和边缘。中心的许可区域仍由下方 position.inside 限定。
    region=(x+125,309,x+174,485)
    l,t,r,b=position.expand(region)
    blue,g,red=cv2.split(frame[t:b,l:r].astype(np.int16))
    mask=np.uint8((red>=175)&(red-g>=82)&(red-blue>=102))
    stats=cv2.connectedComponentsWithStats(mask)[2]
    dots=[1 for a,c,w,h,n in stats[1:] if 11<=w<=24 and 11<=h<=24 and abs(w-h)<=5
          and 90<=n<=340 and .57*w*h<=n<=.94*w*h and 0<a and a+w<r-l and 0<c and c+h<b-t
          and position.inside(l+a+w//2,t+c+h//2,(x+149,322,x+149,471))]
    return None if len(dots)>1 else bool(dots)


def _checked_card(gray,x,parts):
    """识别卡片上方的灰色对勾，只证明该列没有可点按钮，不能凭此确认本轮已领取。"""
    if not parts or not all(t.bounds for t in parts):
        return False
    # 1080p 阶段 7 的三个已勾选卡片都没有“已领取”字样。对勾是短左笔、长右笔和加粗顶点。
    # 原列距 345；按各列分别向四方扩 150 找完整图案。三处实读 0.86～0.94，未完成圆章不及 0.38。
    shape=np.zeros((47,65),np.uint8)
    cv2.fillPoly(shape,[np.array([(3,20),(9,20),(24,31),(54,5),(61,5),(24,41)])],219)
    shape=cv2.GaussianBlur(shape,(3,3),.8)
    mark=position.find_template(gray,(x-32,356,x+33,403),shape,min_score=.73,gap=.13)
    if not mark:
        return False
    cx,cy,_=mark
    # 模板和标题都已分别归入本列。列距至少 345，两候选带不重叠；不能再用二者差值限掉反向位移。
    if cy+23>=min(row.bounds[1] for row in parts) or not position.near(cx,cy,x,379):
        return False
    tile=gray[cy-23:cy+24,cx-32:cx+33]
    return tile.shape==shape.shape and tile[shape>155].mean()-tile[shape<20].mean()>40


def _parts(page,x):
    """只收该列任务说明。文字须在任务栏内，不能把按钮或进度拼入标题。"""
    lines=sorted((t for t in page.labels if t.bounds and position.near(t.x,t.y,x,t.y)
                  and vision.PAGE_SCORE<t.confidence<=1 and t.text not in ("前往","领取","已领取","已完成")
                  and re.search(r"[\u4e00-\u9fff]",t.text)
                  and t.text not in (*DETAIL,"阶段","已完成阶段事项","阶段计划")),key=lambda t:t.y)
    parts=[t for t in lines if position.near(t.x,t.y,x,551)]
    if len(parts)==1:
        # 两行标题整体到达上下端点时，外侧一行可能越过字心带。按实测行高与共同字列补全。
        anchor=parts[0]
        a,b,c,d=anchor.bounds
        for line in lines:
            if line is anchor:
                continue
            l,t,r,u=line.bounds
            gap=max(t-d,b-u)
            if (-min(d-b,u-t)/2<gap<=max(d-b,u-t) and max(l,a)<min(r,c)
                    and position.near(x,(min(t,b)+max(u,d))//2,x,551)):
                parts.append(line)
        parts.sort(key=lambda m:m.y)
    return tuple(parts) if 1<=len(parts)<=2 else ()


def _name(page,x):
    return "".join(t.text for t in _parts(page,x))


def _in_card(mark,x):
    """已领取可显示在卡片文字带或原按钮带，限本列唯一实测状态。"""
    return bool(mark.bounds and mark.confidence>=.65 and
                (position.near(mark.x,mark.y,x,844) or position.near(mark.x,mark.y,x,551)))


def gift_background(page,identity,*,frame=None,ready=()):
    """本票已出现完整发奖层时，只排除阶段原页透出的已知控件。卡片可能已换列。"""
    detail=locate.caption(page,DETAIL,DETAIL_BOX)
    if not (page.exact(("阶段计划",),TITLE) and
            (page.exact(("已完成阶段事项",),(611,128,819,184)) or detail)):
        return page
    column,name,_,_=identity
    known=[mark for mark in page.labels if _bonus_mark(mark)]
    if detail:
        known.append(detail)
    for x in CENTERS:
        # 卡片可随领取重排。只排除本票中已核过的完整说明，不把同名按钮当说明。
        parts=_parts(page,x)
        title="".join(t.text for t in parts)
        if title and any(text==title for _,text in ready):
            known.extend(t for t in parts if "领取" in t.text and _description(page,t)
                         and not any(w in t.text for w in ("删除","放弃","确定","扣除","付费","兑换","充值","验证")))
        finished=[t for t in page.labels if t.text=="已领取" and _in_card(t,x)]
        if len(finished)==1 and title:
            known.append(finished[0])
        # 其他可领项可换列，只认原题和同列红点。总奖不借用任一卡片列。
        if frame is not None and column!=BONUS_COL and title!=name and not finished:
            buttons=[t for t in page.labels if t.text=="领取" and position.near(t.x,t.y,x,844)]
            if (len(buttons)==1 and buttons[0].bounds and buttons[0].confidence>=.65
                    and any(text==title for _,text in ready) and _light(frame,x)):
                known.append(buttons[0])
    return page.without_controls(*known)


def _description(page,mark):
    """任务说明里可出现“领取”。仅认可本列实测长句，额外操作或收费询问不能当说明。"""
    if (not mark.bounds or len(mark.text)<5 or mark.text.startswith(("点击","立即","请选择","确认","是否","可领取","领取奖励"))
            or any(word in mark.text for word in ("选择奖励","确认","取消","支付","花费","消耗","购买","￥","¥"))):
        return False
    if mark.text in DETAIL:
        return position.inside(mark.x,mark.y,DETAIL_BOX)
    return sum(any(t is mark for t in _parts(page,x))
               and not any(position.near(t.x,t.y,x,844) and t.text in ("领取","前往","已领取")
                           and t.y<=mark.y for t in page.labels) for x in CENTERS)==1


def _progress_heading(page,frame):
    """标题与说明只判页。即使说明含有“领取”，也不提供卡片位置或领取许可。"""
    return (page.only(("已完成阶段事项",),(611,128,819,184))
            or locate.caption(page,DETAIL,DETAIL_BOX,frame=frame))


def _headings(page,frame):
    """阶段标题和进度区相互验证。普通标题允许公共页名容差，不能据此确定领取坐标。"""
    title=page.only(("阶段计划",),TITLE)
    if title or frame is None:
        return title,None
    progress=_progress_heading(page,frame)
    return (locate.one(page,frame,("阶段计划",),TITLE,heading=True) if progress else None),progress


def heading(page,frame):
    return _headings(page,frame)[0]


def _header(page,frame):
    """核阶段页名、短标题、进度区和安全状态。仅在原页返回时可以不读具体数值。"""
    title,progress=_headings(page.safe(),frame)
    if not title or frame is None:
        return None
    if page.blocking_notice() or page.has("是否","确认","取消","请选择","选择奖励","消耗","重试连接","已获得","放弃","点击空白区域"):
        raise RuntimeError("阶段计划有未处理的提示，未操作")
    # 页名补读已取到的同帧进度标题直接使用，卡片进度、红点及到账另核。
    progress=progress or _progress_heading(page,frame)
    if not progress or not locate.caption(page,("阶段",),(881,68,1036,138),frame=frame):
        return None
    # 顶部总奖与下方单项会先后出现。页名和进度足以判页，按钮只在各自区域选取。
    return progress


def returnable(page,frame):
    """只供安全退层，额外的发奖、交易或确认提示仍须保留现场。"""
    if not _header(page,frame) or page.has("获得道具"):
        return False
    # 只排除已核实阶段页上的唯一页首总奖，异位同名按钮、确认框等仍按公共规则判断。
    top=[t for t in page.labels if t.text=="领取奖励" and _bonus_mark(t)]
    usual=page.without_controls(*top) if len(top)==1 else page
    return not menu_recovery.exit_blocked(usual)


def _counts(page,frame,progress):
    """读取页首进度，保留对应标签，避免把它再算到卡片里。"""
    # 实机首阶段为 5/7，其余阶段允许不同总数，只接受独立的单个分数和合理分母。
    area=(829,133,906,209)
    count=[t for t in page.labels if position.inside(t.x,t.y,area) and ("/" in t.text or "／" in t.text)]
    # 第三列向上、页头向下时两带有交集。即使只剩一条，也不能把卡片进度当页头总数。
    def overlaps(mark):
        return position.near(mark.x,mark.y,CENTERS[2],464)
    if not count or len(count)==1 and overlaps(count[0]):
        # 覆盖总数原区与三种补读框的并集。额外的取景留白不扩大可用的中心范围。
        local=[m for m in vision.measured_labels(frame,(813,133,920,209))
               if position.inside(m.x,m.y,area) and ("/" in m.text or "／" in m.text)]
        for mark in local:
            if not any(mark.same_detection(old) for old in count):
                count.append(mark)
    if not count:
        return None
    if len(count)>1 or overlaps(count[0]):
        # 只能凭实测短标题右边的同一行消歧，不能按数值挑选。
        if not progress.bounds or progress.text!="已完成阶段事项":
            progress=vision.local_label(frame,("已完成阶段事项",),(611,128,819,184))
        if not progress or not progress.bounds:
            return None
        _,top,right,bottom=progress.bounds
        aligned=[t for t in count if t.bounds and t.x>=right and max(top,t.bounds[1])<min(bottom,t.bounds[3])]
        if len(aligned)!=1 or any(t is not aligned[0] and (not t.bounds or t.bounds[1]<=bottom
                                  or not overlaps(t)) for t in count):
            return None
        count=aligned
    value=vision.decimal_text(count[0].text).replace("／","/")
    if count[0].confidence<.65 or not count[0].bounds or not re.fullmatch(r"[0-9]{1,2}/[0-9]{1,2}",value):
        # 进度与标题分栏。两位分子、分母可能压到原紧框边缘，同一帧由带留白的完整分数互证。
        boxes=((818,147,914,198),(813,143,920,202),(822,150,908,195))
        checked=vision.local_value(frame,boxes,r"[0-9]{1,2}[/／][0-9]{1,2}",min_score=.65,require_bounds=True)
        checked=checked.replace("／","/") if checked else None
        if not checked or re.fullmatch(r"[0-9]{1,2}/[0-9]{1,2}",value) and checked!=value:
            return None
        value=checked
    if not re.fullmatch(r"\d{1,2}/\d{1,2}",value):
        return None
    done,total=map(int,value.split("/"))
    if not 0<=done<=total<=20 or total==0:
        return None
    return done,total,count


def _bonus(page,frame,done,total):
    """进度已满时只看页首。下方已完成卡片的标题、换列或灰勾不影响总奖。"""
    marks=[m for m in page.labels if _bonus_mark(m)]
    if len(marks)>1:
        return None
    if marks and marks[0].text in BONUS_STATES:
        return Plan(done,total,(),())
    button=locate.one(page,frame,("领取奖励",),BONUS_BOX)
    if button and button.bounds:
        return Plan(done,total,((BONUS_COL,BONUS_NAME,button),),())
    # 进度会早于按钮出现。缺字时交公共补读，不能把刚转场的满进度报成已领。
    return None


def read(page,frame):
    """先读阶段进度。总奖和单项互斥，进度未满时才识别下方单项。"""
    progress=_header(page,frame)
    counts=_counts(page,frame,progress) if progress else None
    return _targets(page,frame,counts) if counts else None


def _targets(page,frame,counts):
    """同一帧只读一次进度：满进度找总奖，否则按列找单项。"""
    done,total,count=counts
    if done==total:
        return _bonus(page,frame,done,total)
    ready=[]
    todo=[]
    states=[]
    # 同名按钮必须按列归属。列距最小 345，中心各轴 ±150 的五个区互不相借。
    controls=("领取","前往","已领取","已完成")
    gray=None
    for i,x in enumerate(CENTERS):
        labels=[t for t in page.labels if (t.text=="已领取" and _in_card(t,x))
                or (t.text in controls and position.near(t.x,t.y,x,844))]
        dot=_light(frame,x)
        if dot is None or len(labels)>1:
            return None
        parts=_parts(page,x)
        text="".join(t.text for t in parts)
        button=labels[0] if labels else None
        # 页头总进度下移可进入第三列分数搜索带。只排除已核实的该枚页头，不忽略其他行分数。
        if text and button is None and not dot and gray is None:
            gray=cv2.cvtColor(frame,cv2.COLOR_BGR2GRAY)
        if (text and button is None and not dot and _checked_card(gray,x,parts)
                and not any(t not in count and position.near(t.x,t.y,x,464) and re.fullmatch(r"[0-9]+[/／][0-9]+",t.text)
                            for t in page.labels)):
            states.append((i,text,"已勾选"))
            continue
        if text and (not button or not button.bounds or not _status_readable(button)):
            # 有任务名但缺状态时在本列补查。无红点时查到“领取”也只能否决报空，绝不授权。
            region=(x-34,816,x+34,872)
            nearby=[m for m in vision.measured_labels(frame,region) if m.text in controls]
            if len(nearby)>1:
                return None
            if nearby and nearby[0].text=="前往" and not dot:
                found=locate.caption(vision.Page(tuple(nearby)),("前往",),region,frame=frame)
            else:
                found=vision.local_label(frame,controls,region)
            if found and position.near(found.x,found.y,x,844):
                if button and found.text!=button.text:
                    return None
                button=found
            elif dot:
                return None
        if button and button.text=="领取":
            fractions=[t.text.replace("／","/") for t in page.labels
                       if position.near(t.x,t.y,x,464) and ("/" in t.text or "／" in t.text)
                       and t not in count]
            if (not dot or not text or not button.bounds or button.confidence<.65 or len(fractions)>1
                    or any(not re.fullmatch(r"([1-9]\d*)/\1",s) for s in fractions)):
                return None
            ready.append((i,text,button))
        elif dot:
            return None
        elif (text and all(t.bounds for t in parts) and button and button.bounds and _status_readable(button)
              and button.text in ("前往","已领取")):
            # “已完成”只说明任务进度，不能替代领过奖励的证明。独立状态必须归属本列实测任务。
            states.append((i,text,button.text))
            if button.text=="前往":
                todo.append(text)
    # 页首进度会在领奖后加一，不能反过来限制领奖前的红点数。
    if len(ready)>total or len({name for _,name,_ in ready})!=len(ready):
        return None
    # 所有可见列均已排查按钮和红点。无可领项时只需有真实展开的卡片状态，
    # 无须把五张卡的灰勾与任务名全部重新认齐，也不拿当前页反推屏外任务数。
    if not ready and not states:
        return None
    return Plan(done,total,tuple(ready),tuple(todo),tuple(states))


def _status_readable(mark):
    """前往是原列的未完成提示。领取与到账仍按各自的按钮、红点或终态核实。"""
    if mark.text=="前往":
        return vision.PAGE_SCORE<mark.confidence<=1
    return .65<=mark.confidence<=1


def reward_target(ctx,page,frame):
    """按本次单项或阶段总奖的进度、身份和真实按钮核对落点。"""
    bound=vars(ctx).get("_stage_reward")
    if not bound:
        return None
    column,name,done,total,button=bound[:5]
    current=read(page,frame)
    if not current or (current.done,current.total)!=(done,total):
        return None
    # 单项需在原卡片，总奖需在满进度的页首。两者的按钮不能互相替用。
    target=next((t for col,text,t in current.ready
                 if col==column and text==name and t.text==button.text),None)
    # 识别允许重定位，已绑定点必须仍在新帧同一列、同一任务的真实按钮上。
    if not locate.covers(target,(button.x,button.y)):
        return None
    if len(bound)==6:
        # 补点先沿用看护刚读完的完整卡片，标记只在本次点击栈存活。
        scope=bound[5]
        if (tuple((i,title) for i,title,_ in current.ready)!=scope.stage_ready
                or any(_title(text)==_title(name) for _,text,_ in current.states)):
            return None
        scope.stage_review=frame
    return target


def _title(text):
    """折叠全半角及换行。关数和难度属于任务名，必须保留。"""
    return re.sub(r"[\W_]+","",unicodedata.normalize("NFKC",text).upper())


def _cards_arrived(frame):
    """从左向右展开时物品先出现，任务文字最后亮起。只在普通入口看末列文字带。"""
    x=CENTERS[-1]
    return city.lettering(frame,(x-144,530,x+144,571),44)


def run(ctx,*,preview=False):
    """从菜单或阶段页开始，领取本页单项及完成后开放的总奖。总奖后直接返回菜单。"""
    def open_plan():
        """只有菜单发过入口时才核销相应点击。"""
        initial=city.enter(ctx,"stages")
        if initial is not None:
            return city.stable(ctx,read,"阶段计划",initial=initial,heading=("阶段计划",TITLE),preview=preview)
        with checking(ctx):
            fresh=city.arrival_frame(ctx,"stage_menu",_cards_arrived,2.0,"阶段计划")
            first=(vision.recognized(fresh),fresh) if fresh is not None else None
            opened=city.stable(ctx,read,"阶段计划",initial=first,heading=("阶段计划",TITLE),preview=preview)
            clicks.confirm(ctx,frame=opened.frame)
            return opened

    current=menu_recovery.route(ctx,open_plan)
    initial=current.info
    if preview:
        return initial.summary()+"，未领取"
    ctx.log(initial.summary())
    claimed=set()
    # 首屏限定可领的任务集合。只在回执已结清后接受下一张卡的新位置和新进度。
    allowed={name for _,name,_ in initial.ready}

    progress=f"，阶段事项进度 {initial.done}/{initial.total}"

    def original_button(plan):
        """按领取前原列、原题、同一进度与亮灯组核实，不能从新卡借按钮。"""
        if (not plan or plan.signature()!=now.info.signature() or name in claimed
                or any(_title(text)==_title(name) for _,text,_ in plan.states)):
            return None
        return next((t for col,text,t in plan.ready if (col,text)==(i,name) and t.text==button.text),None)

    def receipt_plan(page,frame):
        """已见本票完整「已获得」并关闭，只确认回到阶段页。未见发奖才判断是否漏点。"""
        if scope.gift_close is not None:
            if page.has("获得道具","点击空白","退出登录"):
                return None
            return _header(page,frame)
        observed=read(page,frame)
        if observed is None:
            scope.miss_sample=None
            return None
        target=original_button(observed)
        if not target:
            scope.miss_sample=None
            if ((observed.done,observed.total)!=identity[2:]
                    or any(_title(t)==_title(name) for _,t,_ in observed.states)):
                scope.claim_changed=True
            return None
        if missed(ctx,scope,frame):
            point=target.x,target.y
            mark=(*identity,target,scope)
            def verify(image):
                return (ctx._stage_reward is mark and getattr(scope,"stage_review",None) is image
                        and scope.stage_identity==identity and name not in claimed)
            try:
                retry_claim(ctx,scope,frame,point,verify=verify,mark=mark)
            finally:
                scope.stage_review=None
                ctx._stage_reward=None
        return None

    # 只处理最初可领的单项和本阶段最多一份总奖。每笔到账即从待领集合移除。
    while allowed-claimed:
        row=next((item for item in current.info.ready
                  if item[1] in allowed and item[1] not in claimed),None)
        if not row:
            incidents.signal(ctx,"daily",frame=current.frame,target_valid=False)
            break
        i,name,label=row
        now=city.verify(ctx,current,label,read)
        button=next((target for col,text,target in now.info.ready if col==i and text==name),None)
        if (button is None or label.text!=button.text
                or now.info.total!=initial.total or now.info.done!=current.info.done
                or name not in allowed or name in claimed):
            incidents.signal(ctx,"motion",frame=now.frame)
            raise RuntimeError("阶段奖励位置已改变，未收取")
        ctx.log("阶段计划 · 领取阶段总奖励" if i==BONUS_COL else "阶段计划 · 领取单项奖励")
        ctx.phase="stage_claim"
        ticket=receipts.begin(ctx,"stages")
        if ticket is None or ticket not in ctx.ledger.pending():
            incidents.signal(ctx,"receipt",frame=now.frame,pending=True)
            raise RuntimeError("阶段本次领取记录未核实，未点击")
        scope=ClaimScope(ctx,ticket)
        ctx.claim_attempted=True
        # 收据只记免费任务类别。原卡片列、名称、阶段进度及按钮仅在本次按下前短暂持有。
        identity=(i,name,now.info.done,now.info.total)
        ctx._stage_reward=(*identity,button)
        scope.stage_identity=identity
        scope.stage_ready=tuple((col,title) for col,title,_ in now.info.ready)

        def rebuild(frame):
            plan=read(vision.recognized(frame),frame)
            if not plan:
                return None
            if (plan.done,plan.total)!=identity[2:] or name in claimed:
                clicks.failed(ctx,"receipt",frame=frame,pending=True)
                raise RuntimeError("阶段进度或已领取卡片变化，未按下")
            same=[t for col,text,t in plan.ready if col==i and text==name and t.text==button.text]
            if len(same)!=1:
                return None
            target=same[0]
            return identity,(target.x,target.y),(*identity,target)

        with checking(ctx):
            try:
                claim_click(ctx,scope,(button.x,button.y),rebuild,frame=now.frame)
            finally:
                ctx._stage_reward=None
            # 当前任务的业务回执完整后才计入已领，补点沿用本票，不另开一次循环。
            current=city.stable(ctx,receipt_plan,"阶段计划",receipt=True,heading=("阶段计划",TITLE),scope=scope)
            clicks.confirm(ctx,frame=current.frame)
        scope.require(ctx,current.frame)
        receipts.finish(ctx,ticket)
        claimed.add(name)
        if i==BONUS_COL:
            # 总奖可能直接切换至下一阶段，原进度和原任务名都不应再约束回执。
            ctx.log("阶段计划 · 阶段总奖励已到账")
            break
        ctx.log("阶段计划 · 单项奖励已到账")
        # 下一笔与上笔回执分开。复用关闭后同一张画面的进度，不追着换列、移出屏幕的原卡片读。
        page,frame=current.page,current.frame
        counts=_counts(page,frame,current.info)
        progress=""
        if counts:
            done,total,_=counts
            progress=f"，阶段事项进度 {done}/{total}"
            ctx.log(f"阶段计划 · 进度 {identity[2]}→{done}/{total}")
            if total!=initial.total or (done<total and not allowed-claimed and identity[2]+1<total):
                break
        def next_plan(next_page,image):
            # 最后一项关闭后，满进度和总奖有时稍后才画出。此时等新帧，不重发单项。
            if image is frame and counts:
                current_counts=counts
            else:
                heading=_header(next_page,image)
                current_counts=_counts(next_page,image,heading) if heading else None
            if not current_counts:
                return None
            if identity[2]+1==identity[3] and current_counts[:2]==identity[2:]:
                return None
            return _targets(next_page,image,current_counts)
        current=city.stable(ctx,next_plan,"阶段计划",initial=(page,frame),heading=("阶段计划",TITLE))
        progress=f"，阶段事项进度 {current.info.done}/{current.info.total}"
        if current.info.total!=initial.total:
            break
        if any(col==BONUS_COL for col,_,_ in current.info.ready):
            allowed.add(BONUS_NAME)
    city.back(ctx,current,"stage_back",returnable)
    if len(claimed)<len(allowed):
        from modules.management.orchestration import run_history
        run_history.mark_skipped(ctx)
        return f"跳过未能重新核实的原卡片 {len(allowed)-len(claimed)} 项，已核实领取 {len(claimed)} 项"+progress
    return (f"领取 {len(claimed)} 项" if claimed else "当前页无可领奖励，已跳过")+progress
