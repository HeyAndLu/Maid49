"""按玩家选择展开游戏登录列表，仅在确认缺少记录时进入本机账密分支。"""
from dataclasses import dataclass
import time

import cv2
import numpy as np

from modules.control import evidence
from modules.control.vision import position, vision
from modules.recovery import clicks, incidents, retrying
from modules.session.account import corner_identity, login_form, login_list
from modules.session.account.login_list import Step,single as _single
from modules.session.navigation import field as navigation

# 2027-01-02 国服 1920×1080。右列和官方中间面板各读一次，连续几步共用同张图上的实测锚点。
_PANEL=(605,220,1315,890)
_SIDE=(1780,230,1919,620)
_ACTIONS={"leave":"打开登出选项","keep":"选择保留登录记录","logout":"保留记录并登出",
          "list":"展开游戏账号列表","row":"按登录号选中已保存的记录","signin":"使用选中记录一键登录",
          "fold":"列表没有匹配，收起列表","use_current":"目标已在当前行，收起列表",
          "other":"打开其他账号入口","method":"切到密码登录",
          "account_field":"定位账号输入框","password_field":"定位密码输入框","submit":"提交所选账号登录"}
_CONTINUE="请在游戏内完成本人验证或检查当前页面。"
_VERIFICATION=("身份验证","验证身份","实名认证","滑块","密码登录失败",
               "需要验证","请验证","安全验证","请先同意","人脸识别","登录风险","登录异常",
               "网络错误","维护公告","选择服务器","隐私政策更新","请重新登录","本次登录失败")


class PreferCurrent(Exception):
    """首号已在城内时把原窗口交给同批的目标角色，避免额外注销一次。"""
    def __init__(self,game,owner):
        super().__init__("当前账号已经在轮换名单内")
        self.game,self.owner=game,owner


@dataclass(frozen=True,repr=False)
class ReturnToTitle:
    """原号主菜单且没有待处理收据，交给现有正常关窗与官方启动器。不持有游戏原图。"""
    game:object
    owner:str
    identity:tuple


def _retained(frame,keep):
    """只认保留下方单选圆点。以保留文字的左边界为参照，在局部找圆及其填充，不试探清除选项。"""
    origin=keep.bounds[0] if keep.bounds else keep.x-100
    l,t,r,b=position.expand((origin-62,keep.y+12,origin-5,keep.y+65))
    gray=cv2.cvtColor(frame[t:b,l:r],cv2.COLOR_BGR2GRAY)
    if not gray.size:
        return None
    # 只在实测保留行的左侧找圆。容差很大时可跨行，按与实测行的相对距离择近。
    _,mask=cv2.threshold(gray,0,255,cv2.THRESH_BINARY+cv2.THRESH_OTSU)
    marks=[]
    for contour in cv2.findContours(mask,cv2.RETR_LIST,cv2.CHAIN_APPROX_SIMPLE)[0]:
        x,y,w,h=cv2.boundingRect(contour)
        if not (10<=min(w,h) and max(w,h)<=48 and min(w,h)>=.70*max(w,h)):
            continue
        area=cv2.contourArea(contour)
        if area<.5*w*h:
            continue
        cx,cy=x+w//2,y+h//2
        if l+cx>=origin or t+cy<keep.y:
            continue
        d=max(2,min(w,h)//6)
        central=gray[cy-d:cy+d+1,cx-d:cx+d+1]
        if central.size:
            gap=abs(l+cx-origin+37)+abs(t+cy-keep.y-38)
            marks.append((gap,(l+cx,t+cy),float(np.median(central))>158))
    if not marks:
        return None
    _,point,selected=min(marks,key=lambda mark:mark[0])
    return point,selected


def _title(page):
    logout=_single(page,("登出",),(1820,447,1896,505))
    settings=_single(page,("设置",),(1820,349,1896,404))
    if logout and settings and logout.y>settings.y and not navigation.title_blocked(page):
        # 实机右栏图标中心在登出文字上方约 45 像素；点击图标而非下方说明。
        return Step("leave",(logout.x,logout.y-45))
    return None


def controls(frame,page,item,previous="",*,opened_at=None,retried=False):
    """先认前景弹窗；右列登出始终比前景对话框靠后。缺字时只让调用方补读。"""
    if previous in ("other","method"):
        # 只在已经确认列表缺少目标后识别密码入口。备选短信标签不会触发短信输入。
        next_form=login_form.method(page)
        if next_form:
            return next_form
        if previous=="other":
            other=login_list.other_button(page)
            if other:
                return Step("other",(other.x,other.y))
        return None
    if previous in ("signin","submit"):
        if login_form.challenge(page):
            raise vision.ManualNotice(login_form._STOP)
        if page.has("一键登录","一键登陆",*login_list.OTHER,"登录密码","请输入密码","密码登录"):
            return None
        return Step("ready") if _title(page) else None
    if page.has(*_VERIFICATION) or login_form.challenge(page):
        raise vision.ManualNotice("游戏需要本人验证或确认。"+_CONTINUE)
    if page.has("退出登录","保留登录","清除登录"):
        keep=_single(page,("退出并保留登录记录","保留登录记录","退出并保留登陆记录"),(700,525,1100,653),
                     alternatives=("退出并清除登录记录","清除登录记录"))
        if not keep or "保留" not in keep.text or "清除" in keep.text:
            return None
        radio=_retained(frame,keep)
        if not radio:
            return None
        point,selected=radio
        if not selected:
            return Step("keep",point)
        leave=_single(page,("退出",),(1020,711,1197,817))
        return Step("logout",(leave.x,leave.y)) if leave else None
    next_record=login_list.select(page,item,previous,opened_at=opened_at,retried=retried)
    if next_record:
        return next_record
    if previous in ("list","row","fold","use_current") or page.has("一键登录","一键登陆",*login_list.OTHER):
        if previous=="row" and not page.has("一键登录","一键登陆",*login_list.OTHER) and _title(page):
            return Step("ready")
        return None
    return _title(page)


def _panel(frame):
    return vision.sections(frame,(position.expand(_PANEL),position.expand(_SIDE)))


def proof(ctx):
    """公用输入看护复用同帧已定位结果。账号切换只签发已选条目、当前动作、当前客户区的一个落点。"""
    state=getattr(ctx,"_account_intent",None)
    if state:
        action,mark,game,epoch,before,chosen=state
        if (ctx.task_id=="preflight" and ctx.phase=="account_switch" and ctx.run_record._private_login
                and mark.frame is ctx._frame and action.key in _ACTIONS and action.point==mark.target
                and game is ctx.game and epoch==ctx.focus_epoch==ctx.frame_epoch and before==ctx.delivered
                and chosen is getattr(ctx.stop,"_maid49_requested_account",None)
                and chosen is getattr(ctx,"_switch_choice",None) and not ctx.claim_attempted
                and not ctx.run_record.pending and not clicks.delivery_unknown(ctx)):
            return mark
    raise evidence.NavChanged("登录页已变化，重新定位原控件")


def _click(ctx,item,action):
    ctx.check()
    ctx.log("切换账号 · "+_ACTIONS[action.key])
    mark=evidence.Proof(ctx.phase,ctx._frame,"账号切换",action.point)
    ctx._account_intent=(action,mark,ctx.game,ctx.focus_epoch,ctx.delivered,item)
    try:
        ctx.click(*action.point)
    finally:
        vars(ctx).pop("_account_intent",None)


def _settled(ctx,item,action):
    """普通点击同页且确实未生效才补一次。提交登录或登出后只观察结果，验证不碰。"""
    submitted=action.key in ("logout","signin","submit")
    deadline=min(ctx.end,time.monotonic()+(30 if submitted else 14))
    previous=action.key
    allowed={"leave":("keep","logout"),"keep":("logout",),"logout":("list","row","use_current","absent","other"),
             "list":("row","use_current","absent","other","signin"),"row":("signin","ready"),"use_current":("signin",),
             "fold":("other",),"other":("method","form"),"method":("form",),
             "signin":("ready",),"submit":("ready",)}[previous]
    before=ctx.delivered
    try:
        _click(ctx,item,action)
    except (evidence.NavChanged,evidence.FrameUnclear,retrying.FrameChanged,vision.TimedOverlay) as error:
        incidents.signal(ctx,"motion",text_only=True,error=error)
        act=vars(ctx).get("_last_click")
        if ctx.delivered!=before or clicks.delivery_unknown(ctx) or not clicks.unsent(ctx,act):
            raise
        # 未发出时只查原目标。刚进入下拉列表时标题按钮可能被列表遮住。
        for fresh in retrying.samples(ctx,observe_only=True,deadline=deadline):
            if fresh is None:
                continue
            if previous=="submit":
                raise vision.ManualNotice("密码页已变化，保留原页，不盲目提交。") from None
            route={"row":"list","signin":"row","fold":"list","use_current":"list",
                   "other":"fold","method":"other"}.get(previous,"")
            new=controls(fresh,_panel(fresh),item,route,opened_at=action.point if previous in ("fold","use_current") else None)
            if previous=="fold" and new and new.key=="absent":
                new=Step("fold",new.point)
            if new and new.key==action.key:
                _click(ctx,item,new)
                break
        else:
            raise vision.ManualNotice("原控件已移动，未找到同一目标。"+_CONTINUE) from None
    retried=False
    due=time.monotonic()+.75
    misses=0
    while time.monotonic()<deadline:
        ctx.wait(.25 if submitted else .18)
        frame=retrying.observe(ctx)
        if frame is not None:
            page=_panel(frame)
            step=controls(frame,page,item,previous,opened_at=action.point if previous in ("list","fold","use_current") else None,retried=retried)
            if previous=="fold" and step and step.key=="absent":
                step=Step("fold",step.point)
            ctx.check()
            if step and step.key in allowed:
                clicks.confirm(ctx,frame=frame)
                return step,frame
            if step and step.key==previous and not submitted and not retried:
                if time.monotonic()<due:
                    continue
                kind="open" if previous in ("list","leave") else "select"
                if clicks.retry_once(ctx,frame,kind=kind,same_page=True,same_target=True,unchanged=True):
                    retried=True
                    misses=0
                    _click(ctx,item,step)
                    continue
        if misses==0:
            incidents.signal(ctx,"read",text_only=True)
        misses+=1
        if misses<=retrying.MAX_RETRIES:
            if not retrying.wait_retry(ctx,misses,deadline=deadline,report=False):
                break
        elif submitted:
            ctx.wait(.7)
        else:
            break
    if previous=="list":
        raise vision.ManualNotice("列表里没找到唯一对应记录，未选择其他账号。"+_CONTINUE)
    if previous in ("signin","submit"):
        raise vision.ManualNotice("登录已提交，尚未看到登录后的标题页，未重复提交。"+_CONTINUE)
    raise vision.ManualNotice("暂未确认“"+_ACTIONS[previous]+"”的结果。"+_CONTINUE)


def _check_missing(ctx,item,action):
    """命中直接选。仅在展开后仍没找到时补一次局部新帧，排除下拉列表尚在动画中。"""
    ctx.log("切换账号 · 列表未见目标，补看展开后的账号区域")
    ctx.wait(.2)
    for frame in retrying.samples(ctx,observe_only=True,deadline=ctx.end):
        if frame is None:
            continue
        page=vision.sections(frame,(position.expand(_PANEL),))
        new=controls(frame,page,item,"list",opened_at=action.point)
        if not new:
            continue
        if new.key=="absent":
            return Step("fold",new.point),frame
        if new.key in ("row","use_current","other"):
            return new,frame
    raise vision.ManualNotice("暂时未读清登录记录，未使用密码。")


def at_entry(ctx,frame,page):
    """只在本人选择的本轮入口处理一次，加载中的其余帧沿用进城流程。"""
    if page is None:
        return None
    item=vars(ctx).get("_switch_choice")
    # 仅看登录面板区域的字，避免公告或城内消息里的“登录”覆盖已确认页面。
    panel=False
    private=False
    for line in page.labels:
        if line.confidence<=vision.PAGE_SCORE or not position.inside(line.x,line.y,_PANEL):
            continue
        panel=panel or any(w in line.text for w in ("一键登录","一键登陆","退出登录","保留登录",*login_list.OTHER,*login_list.EMPTY))
        private=private or any(w in line.text for w in ("验证码","扫码登录","密码登录","登录密码","账号登录","输入密码","验证身份"))
        if panel:
            break
    if panel or private:
        ctx.run_record._private_login=True
        if panel and (not item or not item.label or vars(ctx).get("_login_done")):
            incidents.signal(ctx,"blocked",text_only=True)
            if item and not item.label:
                raise vision.ManualNotice("当前只关联了角色 UID，请先在账号管理填写目标手机号。")
            raise vision.ManualNotice(_CONTINUE)
        if private and not panel:
            # 专用验证、更新提示由原有启动模块交还本人，不引入第二套拦截。
            return None
    if not item or not item.label or vars(ctx).get("_login_done"):
        return None
    if not panel and not navigation.title_hint(page):
        return None
    action=controls(frame,page,item)
    if not action:
        action=controls(frame,_panel(frame),item)
    if not action:
        if not page.has("登出",*login_list.OTHER,"一键登录","一键登陆","退出登录"):
            return None
        for fresh in retrying.samples(ctx,initial=None,observe_only=True,deadline=ctx.end):
            if fresh is None:
                continue
            frame=fresh
            page=_panel(frame)
            action=controls(frame,page,item)
            if action:
                break
        if not action:
            raise vision.ManualNotice("暂时未读清登录记录，没有猜测列表位置。"+_CONTINUE)
    old=ctx.phase
    ctx.phase="account_switch"
    ctx.run_record.stage(ctx.phase)
    try:
        # 转移图没有返回边，每步单独处理未发和原页补点，不重复登出或重复提交。
        corner_identity.invalidate(ctx)
        while action.key!="ready":
            if action.key=="absent":
                action,frame=_check_missing(ctx,item,action)
            if action.key in ("fold","other"):
                if not item.saved:
                    raise vision.ManualNotice("游戏列表未找到对应记录。可在助手账号管理填完整账号和密码，再运行。")
                ctx._switch_list_missed=True
            if action.key=="form":
                action=login_form.fill(ctx,item,frame,_click)
            action,frame=_settled(ctx,item,action)
        ctx._login_done=True
        ctx.cycle_owner=item.owner
        ctx.auto_monthly=ctx._requested_monthly
        ctx.log("切换账号 · 已返回标题页，进城后按角色 UID 交接")
        return frame
    except Exception as error:
        incidents.signal(ctx,"blocked",text_only=True,error=error)
        raise
    finally:
        # 补点验证只需使用当前动作后的观察帧。离开登录阶段不保留账号列表的强引用。
        for name in ("_click_observation","_switch_form_used","_switch_list_missed",
                     "_filled_account_field","_filled_password_field"):
            vars(ctx).pop(name,None)
        ctx.phase=old
        ctx.run_record.stage(old)


def bind(ctx,settings):
    """一次选择只在本次预检生效。同一轮后续任务直接使用已核过的所属信息。"""
    if not settings.switch_id or getattr(ctx.stop,"_maid49_switch_verified",None)==settings.switch_id:
        return
    chosen=ctx.stop._maid49_requested_account
    if chosen.token!=settings.switch_id or chosen.owner!=ctx.cycle_owner:
        raise ValueError("选择的账号与本轮计划不一致。")
    if not chosen.label:
        return
    ctx._switch_choice=chosen
    ctx._requested_monthly=ctx.auto_monthly
    # 只在切号前读当前城市归属时允许遇到不同 UID，此时不会领取，其他任务的身份门不改。
    ctx.auto_monthly=False
    ctx.run_record._private_login=True


def prefer_current(ctx):
    """已在城市时先按本轮实读归属走捷径。仅为识别初始账号移除尚未核实的目标，绝不改账本。"""
    if vars(ctx).get("_switch_choice") and not vars(ctx).get("_login_done"):
        ctx.cycle_owner=None


def handover(ctx,current):
    """当前角色与目标不同才回标题。已执行过一键登录时不再重复登出。"""
    item=vars(ctx).get("_switch_choice")
    if not item:
        return None
    if current and getattr(ctx.stop,"_maid49_rotation_first",False) is None:
        ctx.stop._maid49_rotation_first=current
    if current==item.owner:
        ctx.cycle_owner=current
        ctx.auto_monthly=ctx._requested_monthly
        ctx.run_record._private_login=False
        ctx.log("切换账号 · 游戏内 UID 已匹配"+("，无需重复登录" if not vars(ctx).get("_login_done") else ""))
        return None
    if not current or vars(ctx).get("_login_done") or getattr(ctx.stop,"_maid49_switch_reopened",False):
        incidents.signal(ctx,"uid" if current else "uid_blank",text_only=True)
        raise vision.ManualNotice("当前角色与所选 UID 尚未匹配，保留原计划，未领取或消费。")
    seal=getattr(ctx.stop,"_maid49_window_identity",None)
    if (ctx.claim_attempted or ctx.run_record.pending or not seal or clicks.delivery_unknown(ctx)
            or getattr(ctx.stop,"_maid49_manual",None) is not None):
        raise RuntimeError("原任务尚有未完成交接，已保留游戏。")
    ctx.check()
    corner_identity.invalidate(ctx)
    return ReturnToTitle(ctx.game,current,seal)


def return_to_title(request,stop,log,settings,notify):
    """已在其他角色的主菜单，从已核实的官方入口正常重开一次。复用原有正常退出，不强杀。"""
    from modules.management.daily_plan import routine_cycle,standby
    from modules.management.resources import energy_clock
    from modules.session.preflight import game_launcher
    day=getattr(stop,"_maid49_day",None) or energy_clock.day(int(time.time()))
    routine_cycle._guard(stop,day)
    source=request.game
    binding=game_launcher.prepare(source,stop,log,chosen=getattr(stop,"_maid49_boot",None))
    stop._maid49_switch_reopened=True
    log("切换账号 · 当前角色不同，将从主菜单正常退出并用官方启动器打开登录页")
    standby._close(binding,source,request.owner,stop,log,identity=request.identity,notify=notify)
    # 只有原实例已正常退出才释放这次已有窗口的交接标记。
    if getattr(stop,"_maid49_scene_window",None) is not None:
        vars(stop).pop("_maid49_scene_window",None)
    vars(stop).pop("_maid49_read_window",None)
    opened=standby.reopen(binding,request.owner,settings,stop,log,day=day,notify=notify)
    if hasattr(stop,"_maid49_rotation_first"):
        stop._maid49_rotation_window=opened
    stop._maid49_switch_windows=(source,opened)
    return opened
