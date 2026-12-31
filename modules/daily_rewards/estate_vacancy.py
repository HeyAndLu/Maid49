"""城市地产空位协助。只选空岗和空闲角色，按新倒计时与实际席位增量确认派出。"""
from dataclasses import dataclass, replace
import re
import time

import cv2
import numpy as np

from modules.control.vision import position, vision
from modules.daily_rewards import city, estate, locate
from modules.daily_rewards.click_result import ClaimScope, checking, claim_click, missed, retry_claim
from modules.management.resources import receipts
from modules.recovery import clicks, incidents, retrying


# 1920×1080 客户区实测基准。右栏与角色卡分别重定位，不拿搜索框中心当作实测落点。
OVERVIEW=(86,56,230,99)
LIMIT=(1670,118,1864,179)
JOBS=(1655,294,1744,957)
LIST=(66,34,212,88)
MEMBERS=(1380,135,1596,207)
START=(1514,943,1750,1033)
ACTIONS={"estate_overview":"打开协助总览","estate_choose":"选择空岗","estate_pick":"选择空闲角色",
         "estate_first_start":"开始免费协助","estate_return":"返回上一页"}


def _word(frame,area,name,*,title=False):
    """普通页名结合流程与布局允许错一个字，协助和召回等短按钮须区分原义。"""
    items=vision.measured_labels(frame,area)
    matches=[t for t in items if t.confidence>vision.PAGE_SCORE and t.text==name]
    if title and not matches:
        matches=[t for t in items if t.confidence>vision.PAGE_SCORE and abs(len(t.text)-len(name))<=1
                 and len(name)>=4 and sum(c in t.text for c in name)>=len(name)-1]
    return matches[0] if len(matches)==1 else None


def _tile(frame,x,y,w,h):
    """截取实测中心内部的区域，避免负索引回卷到另一行。"""
    if x>=w and y>=h and x+w<=1920 and y+h<=1080:
        return frame[y-h:y+h,x-w:x+w]
    return None


def _home(frame,info):
    """右栏无报告但有空位时，按实读比例和带房屋纹的蓝钮定位入口。"""
    if not info or info.assist is not False or not info.occupied or info.occupied[0]>=info.occupied[1]:
        return None
    expected="%d/%d"%info.occupied
    marks=[t for t in vision.measured_labels(frame,estate.SLOT_AREA) if t.text.replace("／","/")==expected]
    centers=[(marks[0].x,marks[0].y-44)] if len(marks)==1 else []
    area=(1824,149,1854,179)
    l,t,r,b=position.search_area(area,padding=(42,42,42,42))
    blue,green,red=cv2.split(frame[t:b,l:r].astype(np.int16))
    dark=np.uint8((blue>68)&(blue-red>21)&(blue-green>4))
    mask=cv2.morphologyEx(dark,cv2.MORPH_CLOSE,np.ones((9,9),np.uint8))
    for x,y,w,h,n in cv2.connectedComponentsWithStats(mask)[2][1:]:
        if 37<=w<=89 and 37<=h<=89 and n>=740:
            centers.append((int(l+x+w//2),int(t+y+h//2)))
    for x,y in centers:
        if not position.inside(x,y,area):
            continue
        ring=frame[y-40:y+41,x-40:x+41]
        if ring.shape[:2]!=(81,81):
            continue
        b0,g0,r0=cv2.split(ring.astype(np.int16))
        core=(b0>68)&(b0-r0>21)&(b0-g0>4)
        if (estate._assist_icon(ring,0.) or
                core[19:62,19:62].mean()>.21 and (g0[18:63,18:63]>135).mean()>.05):
            return vision.Label("协助总览",x,y,bounds=(x-18,y-18,x+19,y+19))
    return None


def _ratio(frame):
    """协助上限可能拆成前缀与比例，只接受同栏唯一的完整读数。"""
    values=set()
    for item in vision.measured_labels(frame,LIMIT):
        match=re.search(r"(?<!\d)(\d{1,2})[/／](\d{1,2})(?!\d)",item.text)
        if match and item.confidence>vision.PAGE_SCORE:
            values.add(tuple(map(int,match.groups())))
    if len(values)==1:
        used,total=values.pop()
        if 0<=used<=total:
            return used,total
    return None


@dataclass(frozen=True)
class Row:
    """总览中的实测按钮和同一行的工作状态。"""
    x:int
    y:int
    active:bool
    free:bool

    def button(self):
        # 在黑色按钮内靠左，避开下一次回读的「协助 / 召回」文字。
        return vision.Label("协助",self.x-56,self.y,bounds=(self.x-96,self.y-19,self.x+97,self.y+20))


def _rows(frame):
    """在白色行卡上定位深色胶囊。计时条、在岗头像、召回字样任一出现即排除。"""
    area=JOBS
    l,t,r,b=position.search_area(area,padding=(146,46,146,46))
    gray=cv2.cvtColor(frame[t:b,l:r],cv2.COLOR_BGR2GRAY)
    mask=cv2.morphologyEx(np.uint8(gray<109),cv2.MORPH_CLOSE,np.ones((5,9),np.uint8))
    found=[]
    for a,c,w,h,n in cv2.connectedComponentsWithStats(mask)[2][1:]:
        if not (175<=w<=294 and 34<=h<=86 and n>.48*w*h):
            continue
        x,y=int(l+a+w//2),int(t+c+h//2)
        if not position.inside(x,y,area):
            continue
        timer=_tile(frame,x,y-62,90,12)
        photos=_tile(frame,x-393,y-27,104,32)
        if timer is None or photos is None:
            continue
        blue,g,red=cv2.split(timer.astype(np.int16))
        clock=((red-blue>22)&(g-blue>12)&(red>77)).mean()>.22
        portraits=cv2.cvtColor(photos,cv2.COLOR_BGR2GRAY).std()>27
        found.append((x,y,clock,portraits))
    found.sort(key=lambda z:z[1])
    if not found:
        return ()
    txt=vision.words_at(frame,*[(x-42,y-18,x+42,y+18) for x,y,*_ in found],names=("协助","召回"))
    rows=[]
    for (x,y,clock,photos),(word,score) in zip(found,txt):
        if not clock and not photos and (score<=vision.PAGE_SCORE or word not in ("协助","召回")):
            label=_word(frame,(x-35,y-17,x+35,y+17),"协助")
            if label and abs(label.y-y)<32:
                word,score=label.text,label.confidence
        active=bool(clock and (photos or word=="召回"))
        free=bool(not clock and not photos and word=="协助" and score>vision.PAGE_SCORE)
        rows.append(Row(x,y,active,free))
    return tuple(rows)


@dataclass(frozen=True)
class Board:
    """总览。记录原画面所属行，选择页回到总览后只用同一行核对。"""
    count:tuple
    rows:tuple

    def row_at(self,original):
        near=[row for row in self.rows if abs(row.y-original.y)<88]
        return near[0] if len(near)==1 else None


def _board(frame):
    """协助总览由自身标题、同栏容量及实际岗位共同限定。"""
    if _word(frame,OVERVIEW,"协助总览",title=True):
        count=_ratio(frame)
        if count:
            rows=_rows(frame)
            if rows:
                return Board(count,rows)
    return None


def _back(frame):
    """实机右上金色返回箭头。主菜单房屋在左邻位置，取右侧箭头而非整组中心。"""
    l,t,r,b=position.search_area((1833,48,1860,76),padding=(39,28,39,28))
    blue,g,red=cv2.split(frame[t:b,l:r].astype(np.int16))
    # 悬停时金纹转白。图形宽约 52、高约 41，排除宽阔白底和横向标题。
    bright=np.uint8((g>116)&(red>123)&(blue>62))
    merged=cv2.morphologyEx(bright,cv2.MORPH_CLOSE,np.ones((7,9),np.uint8))
    hits=[]
    for a,c,w,h,n in cv2.connectedComponentsWithStats(merged)[2][1:]:
        x,y=int(l+a+w//2),int(t+c+h//2)
        if 29<=w<=74 and 20<=h<=71 and n>=135 and position.inside(x,y,(1833,48,1860,76)):
            hits.append(vision.Label("返回",x,y,bounds=(int(l+a),int(t+c),int(l+a+w),int(t+c+h))))
    if hits:
        return max(hits,key=lambda item:item.x)
    return None


def _enabled(frame):
    """仅取底部完整的大金色按钮。灰色未选满、按钮内价格或额外文字均不提交。"""
    l,t,r,b=position.search_area(START,padding=(245,43,245,43))
    blue,g,red=cv2.split(frame[t:b,l:r].astype(np.int16))
    gold=np.uint8((red>161)&(g>139)&(red-blue>=11)&(g-blue>=5))
    mask=cv2.morphologyEx(gold,cv2.MORPH_CLOSE,np.ones((7,17),np.uint8))
    targets=[]
    for a,c,w,h,n in cv2.connectedComponentsWithStats(mask)[2][1:]:
        if not (314<=w<=514 and 32<=h<=94 and n>.51*w*h):
            continue
        x,y=int(l+a+w//2),int(t+c+h//2)
        if not position.inside(x,y,START):
            continue
        labels=vision.measured_labels(frame,(x-188,y-22,x+188,y+22))
        inside=[item for item in labels if abs(item.x-x)<w//2 and abs(item.y-y)<h//2]
        if len(inside)==1 and inside[0].text=="开始协助" and inside[0].confidence>vision.PAGE_SCORE:
            targets.append(vision.Label("开始协助",x-96,y,bounds=(int(l+a+32),int(t+c+6),
                                                               int(l+a+w-32),int(t+c+h-6))))
    return targets[0] if len(targets)==1 else None


@dataclass(frozen=True)
class Roster:
    """选人页的实测空闲卡、带编号的选中卡、右侧头像和开始按钮。"""
    available:tuple
    selected:tuple
    portraits:int
    start:vision.Label|None


def _cards(frame,heading):
    """卡片宽约 405、高约 242。按左上角栏定位，逐行排除写有「参与中」和已有金色编号的卡。"""
    dx,dy=heading.x-135,heading.y-61
    available=[]
    selected=[]
    visible=0
    for row in range(3):
        for col in range(3):
            index=row*3+col
            x,y=84+422*col+dx,108+256*row+dy
            # 分隔线和人物头像同时出现才当作角色卡，文字区与头像避开鼠标停靠点。
            header=_tile(frame,x+108,y+21,65,14)
            portrait=_tile(frame,x+82,y+129,47,49)
            corner=_tile(frame,x+397,y+7,20,20)
            if header is None or portrait is None or corner is None:
                continue
            if cv2.cvtColor(portrait,cv2.COLOR_BGR2GRAY).std()<14:
                continue
            visible+=1
            top=cv2.cvtColor(header,cv2.COLOR_BGR2GRAY)
            # 在岗栏会显示白色楼宇标志和参与中。空闲条只有左端的灰色人形。
            busy=(top>158).mean()>.035
            blue,g,red=cv2.split(corner.astype(np.int16))
            badge=(red>187)&(g>173)&(blue>102)&(red>blue+5)
            if badge.sum()>=144:
                selected.append(index)
            elif not busy and np.median(top)>23:
                available.append((index,vision.Label("空闲角色",x+323,y+194,
                                                       bounds=(x+14,y+47,x+388,y+227))))
    return tuple(available),tuple(selected),visible


def _roster(frame):
    """两处空位是单色加号，选中后替换为有纹理的角色头像。名单与头像不符时等待动画。"""
    heading=_word(frame,LIST,"角色列表",title=True)
    if not heading:
        return None
    title=_word(frame,MEMBERS,"请选择参与角色",title=True)
    if not title:
        return None
    available,selected,visible=_cards(frame,heading)
    if not visible:
        return None
    portraits=0
    for cx in (1572,1690):
        face=_tile(frame,cx+title.x-1477,322+title.y-171,28,28)
        if face is None:
            return None
        portraits+=int(cv2.cvtColor(face,cv2.COLOR_BGR2GRAY).std()>17)
    if portraits!=len(selected) or portraits>2:
        return None
    start=_enabled(frame) if portraits==2 else None
    if portraits==2 and not start:
        return None
    return Roster(available,selected,portraits,start)


def _estate_view(ctx,frame):
    """只在返回地产主页时读取完整页，并交原校验排除浮层、投资和领取变化。"""
    if not _word(frame,estate.TITLE,"城市地产",title=True) or _word(frame,OVERVIEW,"协助总览",title=True):
        return None
    page=vision.recognized(frame).check_update()
    info=estate._observe(ctx,check_report=False,side="estate_assist")(page,frame)
    if info and info.occupied:
        return city.View(page,frame,info)
    return None


@dataclass(frozen=True,eq=False)
class Choice:
    """一笔点击的当前实测落点与业务范围。局部重定位只更新画面和按钮，不换原票或角色。"""
    phase:str
    scope:ClaimScope
    frame:np.ndarray
    button:vision.Label
    count:tuple
    row:Row|None=None
    selected:tuple=()
    card:int|None=None
    leave_list:bool=False

    def point(self):
        return self.button.x,self.button.y

    def target_on(self,ctx,frame):
        """临按新图只复核所属页及原动作，不调用其他玩法识别或读取角色姓名。"""
        if self.phase!=ctx.phase or self.scope.claim_changed:
            return None
        if frame is self.frame:
            return self.button
        if self.phase=="estate_overview":
            if not _word(frame,estate.TITLE,"城市地产",title=True) or _word(frame,OVERVIEW,"协助总览",title=True):
                return None
            if not _word(frame,(877,112,1043,192),"计划阶段",title=True):
                return None
            page=vision.Page(vision.measured_labels(frame,(1610,91,1894,225)))
            info=estate._read_assist(page,frame)
            if info.occupied==self.count:
                return _home(frame,info)
        elif self.phase=="estate_choose" or self.phase=="estate_return" and not self.leave_list:
            board=_board(frame)
            if board and board.count==self.count:
                if self.phase=="estate_return":
                    return _back(frame)
                row=board.row_at(self.row)
                if row and row.free:
                    return row.button()
        else:
            roster=_roster(frame)
            if roster and roster.selected==self.selected:
                if self.leave_list:
                    return _back(frame)
                if self.phase=="estate_pick":
                    return dict(roster.available).get(self.card)
                if self.phase=="estate_first_start" and len(self.selected)==2:
                    return roster.start
        return None


def _response(ctx,choice,frame,roster):
    """每步只看下一页或本次选择变化。见到结果页，即使比例还在动画中，也不重发开始。"""
    phase=choice.phase
    if phase=="estate_return" and not choice.leave_list:
        home=_estate_view(ctx,frame)
        if home:
            choice.scope.claim_changed=True
            if home.info.occupied==choice.count:
                return home
        return None
    if phase in ("estate_choose","estate_pick"):
        if roster:
            if phase=="estate_choose" and roster.portraits==0:
                return roster
            if phase=="estate_pick" and roster.selected==tuple(sorted((*choice.selected,choice.card))):
                return roster
            if roster.selected!=choice.selected:
                choice.scope.claim_changed=True
        return None
    board=_board(frame)
    if board is None:
        return None
    choice.scope.claim_changed=True
    if phase=="estate_first_start":
        used,total=choice.count
        row=board.row_at(choice.row)
        if row and row.active and board.count==(used+1,total):
            return board
    elif board.count==choice.count:
        return board
    return None


def _send(ctx,choice,deadline):
    """统一发出目标。明确未交给系统的意图允许在本步时限内用原票重定位。"""
    def rebuild(image):
        label=choice.target_on(ctx,image)
        if label:
            changed=replace(choice,frame=image,button=label)
            return (choice.phase,choice.count,choice.card,choice.selected),changed.point(),changed
        return None

    ctx._estate_choice=choice
    try:
        claim_click(ctx,choice.scope,choice.point(),rebuild,frame=choice.frame,deadline=deadline)
    finally:
        ctx._estate_choice=None


def _after(ctx,choice,deadline):
    """正常跳转首个可用回执即走。仅当同一目标仍未生效时才补一次，选中不能再按成取消。"""
    scope=choice.scope
    registered=scope.ticket is not None
    reported=False
    ctx.wait(.19 if choice.phase=="estate_pick" else .48)
    # 先短读动画，再进入所有日常共用的延迟补读，两个阶段合用本次截止时间。
    for fast in (True,False):
        for frame in retrying.samples(ctx,pause=.19 if fast else None,observe_only=True,deadline=deadline,
                                      notify_after=6,static=False):
            if frame is None:
                scope.miss_sample=None
                continue
            if not scope.same_run(ctx):
                clicks.failed(ctx,"receipt",frame=frame,pending=registered)
                raise RuntimeError("协助窗口或原操作已变化，未重复点击")
            try:
                # 本帧选人状态只读一次，成功判断和仍未选中的补点证据共用。
                roster=_roster(frame) if choice.phase in ("estate_choose","estate_pick") else None
                result=_response(ctx,choice,frame,roster)
                if result is not None:
                    scope.claim_changed=True
                    if registered:
                        scope.require(ctx,frame)
                        if (scope.issued is not vars(ctx).get("_last_click") or scope.issued.phase!=ctx.phase
                                or scope.issued.before+1!=ctx.delivered or scope.issued.uncertain):
                            clicks.failed(ctx,"receipt",frame=frame,pending=True)
                            raise RuntimeError("本次派遣回执与刚才按下的操作不符，未重新派遣")
                    if not clicks.confirm(ctx,frame=frame):
                        continue
                    if registered:
                        receipts.finish(ctx,scope.ticket)
                    return result
                if not scope.claim_changed and not scope.issued.retries:
                    if choice.phase=="estate_pick":
                        button=(dict(roster.available).get(choice.card)
                                if roster and roster.selected==choice.selected else None)
                    else:
                        button=choice.target_on(ctx,frame)
                    if button is not None:
                        if missed(ctx,scope,frame):
                            new=replace(choice,frame=frame,button=button)
                            def checked(image):
                                # 看护已在这一张独立新画面上复核本次 Choice 的实际控件。
                                return ctx._watch.review_frame is image and not scope.claim_changed
                            if retry_claim(ctx,scope,frame,new.point(),verify=checked,mark=new):
                                ctx.wait(.35)
                        continue
                scope.miss_sample=None
                if not reported:
                    area={"estate_overview":OVERVIEW,"estate_choose":MEMBERS,"estate_pick":(1504,242,1766,396),
                          "estate_first_start":LIMIT,"estate_return":OVERVIEW if choice.leave_list else estate.TITLE}
                    l,t,r,b=position.expand(area[choice.phase])
                    clicks.failed(ctx,"read",frame=frame,pending=registered,region_x=l,region_y=t,region_w=r-l,region_h=b-t)
                    reported=True
            except vision.TimedOverlay as error:
                scope.miss_sample=None
                incidents.signal(ctx,"read",frame=frame,error=error,pending=registered)
    clicks.failed(ctx,"timeout",frame=vars(ctx).get("_frame"),pending=registered)
    raise RuntimeError(ACTIONS[choice.phase]+"未核实结果，保留现场交公共纠错")


def _step(ctx,phase,button,count,**items):
    """最后一步才登记独立派遣凭据。选人与返回均不继承已领取票据。"""
    ctx.phase=phase
    ctx.check()
    if not button:
        clicks.failed(ctx,"read",frame=ctx._frame)
        raise RuntimeError(ACTIONS[phase]+"未定位到实际控件")
    deadline=min(ctx.end,time.monotonic()+30.)
    ticket=None
    if phase=="estate_first_start":
        receipts.require_settled(ctx)
        ctx.ledger.require_clear(estate.TOPICS)
        ticket=receipts.begin(ctx,"estate_dispatch")
        if ticket is None or not any(t is ticket for t in ctx.ledger.pending()):
            incidents.signal(ctx,"receipt",frame=ctx._frame,pending=True)
            raise RuntimeError("本次协助记录未能回读，未发送")
        ctx.claim_attempted=True
    choice=Choice(phase,ClaimScope(ctx,ticket),ctx._frame,button,count,**items)
    with checking(ctx):
        _send(ctx,choice,deadline)
        return _after(ctx,choice,deadline)


def _return(ctx,count,*,roster=None,verified=True):
    """只在有明确页面的情况下按该页的退出控件，补读只找右上角和当前页。"""
    leaving=roster is not None
    selected=roster.selected if leaving else ()
    original=ctx._frame
    for image in retrying.samples(ctx,initial=original,observe_only=True):
        if image is None:
            continue
        if image is original and verified:
            # 仅复用已核过的选人页或总览。缺行补读的最后一帧可能仍处于过渡。
            valid=True
        elif leaving:
            state=_roster(image)
            valid=state and state.selected==selected
        else:
            state=_board(image)
            valid=state and state.count==count
        if valid and (target:=_back(image)):
            return _step(ctx,"estate_return",target,count,selected=selected,leave_list=leaving)
    incidents.signal(ctx,"timeout",frame=ctx._frame)
    raise RuntimeError("协助右上返回控件尚未读清，未切换到其他页面")


def fill(ctx,view):
    """只要主页面明确有空位就逐项协助。来自报告的原票须已结清，预览不会调用。"""
    baseline=view.info.occupied
    if not baseline or baseline[0]>=baseline[1] or view.info.assist is not False:
        return view,""
    receipts.require_settled(ctx)
    ctx.log("地产协助 · 已用 %d/%d，查看空闲岗位"%baseline)
    target=_home(view.frame,view.info)
    if target is None:
        for frame in retrying.samples(ctx,observe_only=True):
            if frame is not None:
                actual=_estate_view(ctx,frame)
                if actual and actual.info.occupied==baseline:
                    target=_home(frame,actual.info)
                    if target:
                        break
    board=_step(ctx,"estate_overview",target,baseline)
    sent=0
    reason=""
    for _ in range(baseline[1]-baseline[0]):
        ctx.check()
        job=next((item for item in board.rows if item.free),None)
        if job is None:
            # 已派行的倒计时可以结清上一笔，却不能证明下面的空行已经画完。
            # 只有剩余容量明确且未见空岗才等新图。按同一总览和当前席位找下一行。
            ctx.phase="estate_choose"
            locate.missing(ctx,ctx._frame,JOBS)
            ctx.log("地产协助 · 仍有空位，等候岗位显示")
            deadline=min(ctx.end,time.monotonic()+30.)
            for image in retrying.samples(ctx,observe_only=True,static=False,
                                          notify_after=retrying.MAX_RETRIES+1,deadline=deadline):
                if image is None:
                    continue
                fresh=_board(image)
                if not fresh or fresh.count!=board.count:
                    continue
                board=fresh
                job=next((item for item in board.rows if item.free),None)
                if job is not None:
                    break
            if job is None:
                reason="容量未满，复查后未见可用空岗"
                break
        ctx.log("地产协助 · 已跳过在岗人员，选择第 %d 行"%(1+board.rows.index(job)))
        roster=_step(ctx,"estate_choose",job.button(),board.count,row=job)
        for _slot in range(2):
            if not roster.available:
                break
            card,button=roster.available[0]
            roster=_step(ctx,"estate_pick",button,board.count,row=job,selected=roster.selected,card=card)
            ctx.log("地产协助 · 当前已选 %d/2 人"%roster.portraits)
        if roster.portraits!=2:
            reason="当前空闲角色不足两人"
            board=_return(ctx,board.count,roster=roster)
            break
        board=_step(ctx,"estate_first_start",roster.start,board.count,row=job,selected=roster.selected)
        sent+=1
        ctx.log("地产协助 · 新倒计时已出现，已用 %d/%d"%board.count)
    home=_return(ctx,board.count,verified=not reason)
    desc="新派 %d 组，协助位 %d/%d"%(sent,*home.info.occupied)
    if reason:
        from modules.management.orchestration import run_history
        run_history.mark_skipped(ctx)
        desc+=" · "+reason
    ctx.log("地产协助 · "+desc)
    return home,desc
