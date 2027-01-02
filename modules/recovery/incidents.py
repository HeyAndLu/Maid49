"""所有执行端共用的首次异常入口。只有原控制器提供的已遮号画面可成为现场，不做额外取屏。"""
from collections import deque
from dataclasses import dataclass,replace
from datetime import datetime
from numbers import Integral
import sys
import time
import weakref

# 原因和期待目标只使用代码登记的中文，不接受 OCR 文本、账号、键值、窗口标题或任意异常消息。
REASONS={
    "read":"当前步骤首次需要补读",
    "wrong_view":"当前画面未通过目标复核",
    "unstable":"相邻两帧读数不同",
    "motion":"目标或画面发生变化，按原动作核对送达",
    "nav_pointer":"实鼠偏离导航目标，未按下，重新定位",
    "same_page":"操作后仍在已核实的原页面",
    "route":"入口未确认，准备逐层返回主菜单",
    "back":"退层后未确认下一层",
    "disconnected":"任务出现异常，尚未尝试断线恢复",
    "exception":"执行中抛错，已交公共纠错",
    "unclassified":"未登记的异常类型，按当前阶段留证",
    "uid":"本轮账号读数或归属冲突，未交接账号",
    "uid_blank":"当前账号编号未读清，需要重新核对",
    "coffee_quote":"已到咖啡营业列表，票价或行程还需补读",
    "coffee_order":"首单材料或勾选未能确认",
    "coffee_marks":"订单与已选材料不一致",
    "coffee_revenue":"咖啡翻页营收未能核实",
    "coffee_next":"制作工序尚未切换，核对本杯空格送达和后继页面",
    "coffee_transition":"未读到预期制作步骤",
    "coffee_stall":"本步持续未推进，开始补读订单",
    "coffee_wait":"停止选料，等待本局结算",
    "coffee_pause":"制作中出现暂停或离店询问",
    "coffee_failed":"识别到营业失败页",
    "coffee_claim":"领取结果未按本局报价核实",
    "coffee_previous":"上局营业完成，仍有未处理的奖励",
    "dungeon_return":"战后奖励入口未确认，准备副本专用纠错",
    "battle":"战斗状态或目标发生变化，重新判断",
    "fight_pause":"战斗暂停或出现退出确认",
    "vine":"牌局画面未推进，正在核对原局",
    "vine_score":"计分阶段未推进，准备牌局纠错",
    "vine_shop":"商店状态与预期不一致",
    "daily":"日常待操作控件未确认",
    "weekly":"重案回顾的关卡或领奖状态未确认",
    "receipt":"操作结果尚未确认，正在核对这笔操作",
    "blocked":"控制器拒绝当前输入",
    "timeout":"超过本步骤观察时限",
    "terminal":"任务异常",
    "channel":"分身连接或执行回执异常",
    "panel_front":"系统尚未将启动器切到前台，正在复核原窗口",
    "launcher_input":"启动器状态变化，未点击「开始游戏」，正在重新定位",
    "launcher_button":"「开始游戏」按钮尚未核实，未点击，正在重读原窗口",
    "client_front":"系统尚未将游戏切到前台，正在复核原窗口",
    "launcher_client":"客户端窗口尚未稳定，正在核实原游戏",
    "picture_capture":"分身原窗采集或现场核验异常，仅保留脱敏步骤",
}
# 日志仅接收有限整数和固定状态名。即使传入了额外业务数据也不写原值。
NUMBERS={"attempt":"重试序号","limit":"次数上限","cup":"当前杯次","round":"回合",
         "selected":"已勾选数","wanted":"应选数","elapsed_ms":"本步耗时毫秒","level":"关卡",
         "matches":"已核实标志数","expected_marks":"需要的标志数","sent_count":"本步已发输入数",
         "slot":"材料槽位","match_pct":"最高匹配分（百分制）","gap_pct":"前两项分差（百分制）",
         "revenue_before":"选豆翻页前营收","revenue_now":"当前实读营收",
         "first_x":"首个中心横坐标","first_y":"首个中心纵坐标","next_x":"复核中心横坐标","next_y":"复核中心纵坐标",
         "offset_x":"横向差值","offset_y":"纵向差值","first_score":"首次读字千分值","next_score":"复核读字千分值",
         "required_score":"要求千分值","unique_count":"唯一候选数量","region_x":"区域左边","region_y":"区域上边",
         "region_w":"区域宽度","region_h":"区域高度","wait_ms":"等待毫秒","budget_ms":"观察时限毫秒"}
FLAGS={"panel_outline":"未定页轮廓提示","menu_ready":"主菜单两排已核实","menu_top":"上排待办已识别",
       "menu_bottom":"下排菜单已识别","notice_checked":"已复核上层提示","advanced":"已发下一步","lit":"下一步点亮","order_same":"首单图案一致",
       "checked":"勾选齐全","same_page":"原页已核实","can_repeat":"可补点原目标",
       "pending":"有待核回执","delivery_unknown":"已交系统但送达不明","paused":"画面暂停","recovered":"已经恢复","cached":"有本局配料架缓存",
       "recipe_same":"材料及勾选一致","avatar_same":"首位顾客头像一致","strip_same":"订单条一致",
       "revenue_same":"营收一致","revenue_read":"当前营收可读","original_read":"翻页前营收可读",
       "probe_only":"首个中心为固定框","cup_mark":"杯子图标","diamond":"机身菱形","indoor":"室内特征",
       "wallet_read":"本页余额读清","ticket_found":"识别到对应票券","quote_read":"价签数字读清",
       "target_same":"同一业务目标","key_visible":"交互键可见","title_found":"目标名称可见","is_loading":"确认加载中",
       "alt_visible":"Alt 提示","grab_visible":"抓取提示","observe_visible":"观察提示","move_visible":"移动提示",
       "ctrl_visible":"Ctrl 提示","wheel_visible":"功能轮盘提示","tab_visible":"Tab 提示","interaction_name":"同行交互名",
       "marker_found":"定位标志可见","no_conflict":"无冲突项","hud_valid":"局部环境核实","dialog":"有对话",
       "full_indoor":"完整室内特征","blocked_notice":"提示遮挡","target_valid":"业务目标成立",
       "attempted":"最近点击已交系统","pressed":"最近点击收到按下回报",
       "panel_focus_lost":"启动器曾失去前台","panel_busy":"点击前键鼠占用",
       "panel_input_changed":"桌面输入时刻变化","panel_window_ready":"原启动器布局与可见性通过",
       "panel_pointer_ready":"启动器指针定位通过","panel_target_clear":"启动器前台及落点归属通过"}
STATES={"expected":"期待界面","observed":"实读界面","action":"最近动作","receipt_issues":"桌边回执缺项"}
TAGS=frozenset(("轮廓待核","操作提示","奖励提示","月卡提示","咖啡豆","配料","加热","奶泡","制作步骤","结算","未识别","待办事项","主菜单","活动地图",
                "咖啡卡片","营业列表","红藤大厅","牌局","下一步","普通翻页","点击","交互","退出","暂停","战斗",
                # 只放行脚本定义的缺项。持有栏与余额可能同时缺读，不记录页面任意原文。
                "教学或操作提示","商店导航尚未稳定","货架价签过场","胜利奖励遮挡","桌边服务标题",
                "下一回合按钮","未获得新帧","货架或金额","成交浮字与价签重叠","持有数与容量",
                "余额读数冲突","左上票根与秘密线索余额","持有数与容量、余额读数冲突",
                "持有数与容量、左上票根与秘密线索余额",
                "回合结束","计分","确认收据","选择材料","自动号","领取","关卡列表","切换关卡","切换角色","工坊离店确认","咖啡柜台","咖啡机交互","红藤牌桌","红藤交互","自动导航","教学","已切页","加载中"))


@dataclass(frozen=True,eq=False)
class Sample:
    """关联原始判定帧与取图时的窗口、焦点和最后一次输入。控制器从不向这里传未遮号画面。"""
    image:object
    at:float
    game:object
    epoch:int
    delivered:int
    phase:str
    diagnostic_only:bool=False
    clear_at_capture:bool=False
    camera:int=0
    # 只供延后写入的原图核对，永不作为点击、送达或复发凭证。
    flush_input:int|None=None
    # 与原帧一起冻结，只保留内部枚举、相交尺寸和系统错误号。
    capture_issue:str=""


@dataclass(frozen=True,eq=False)
class _PictureCapture:
    """分身只读核图的一次完整客户区采集。没有业务 Run、输入许可或其他桌面的画面。"""
    desk:object
    identity:object
    game:object
    epoch:int
    stop:object
    at:float

    def current(self,ctx):
        from modules.control import session_guard
        return bool(session_guard.desk is self.desk and self.desk is not None
                    and vars(ctx).get("_picture_only") is True and not ctx.writable
                    and ctx.run_record is None and ctx._watch is None and not ctx._committing
                    and ctx.stop is self.stop and not self.stop.is_set() and not ctx.focus_pending.is_set()
                    and ctx.game is self.game and ctx.focus_epoch==self.epoch and not ctx.delivered
                    and getattr(self.stop,"_maid49_window_identity",None)==self.identity)


def _picture_start(ctx,bounds):
    """仅完整核图进入观察。局部快读和连续运动采样不绑定、不保存。"""
    from modules.control import desktop,session_guard,safety
    from types import SimpleNamespace
    from modules.recovery import failure_scene
    ctx._picture_source=None
    x,y=ctx.game.origin
    w,h=ctx.game.size
    identity=getattr(ctx.stop,"_maid49_window_identity",None)
    if (not identity or vars(ctx).get("_picture_reported") or bounds!=(x,y,x+w,y+h)
            or type(ctx) is not desktop.Controller):
        return None
    token=_PictureCapture(session_guard.desk,identity,ctx.game,ctx.focus_epoch,ctx.stop,time.monotonic())
    if (token.current(ctx) and failure_scene.enabled(SimpleNamespace(_prefs=safety.load()))
            and failure_scene.capture_visible(ctx,ctx.game)):
        return token
    return None


def picture_bound(history,ctx):
    """核图只持有本次原图的短期关联，不能借用试算或可写执行器身份。"""
    token=getattr(history,"_picture_capture",None)
    return bool(isinstance(token,_PictureCapture) and history._scene_controller is ctx
                and token.current(ctx))


def _contrast_error(frame):
    """整帧按 normalize 的 16 像素间隔采样，排除左下遮罩。标准差不足 3 时只作补读依据。"""
    from modules.control import desktop
    from modules.control.vision import position
    _,top,right,_=position.UID_MASK
    samples=desktop.np.concatenate((frame[:top:16,::16].reshape(-1,3),
                                    frame[top::16,right::16].reshape(-1,3)))
    if samples.std()>=3:
        return None
    return RuntimeError("遮号后原窗口全帧仍无可辨画面")


def picture_error(ctx,frame):
    """核图端只消费一次本帧的判定。换图或未启用采集时仍从当前遮号图核实。"""
    checked=vars(ctx).pop("_picture_contrast",None)
    if checked and checked[0]() is frame:
        return checked[1]
    return _contrast_error(frame)


def _picture_result(ctx,frame,source,error=None):
    """在原判定帧离开采集器前保留一次明确失败。没有有效来源时由原核图调用者只报文字。"""
    from modules.control import desktop,safety
    from modules.control.vision import position,vision
    from modules.recovery import failure_scene
    capture=vars(ctx).pop("_picture_source",None)
    # 上一次可能在核验焦点时退出，未消费的结果不交给下一帧。
    vars(ctx).pop("_picture_contrast",None)
    if vars(ctx).get("_picture_reported"):
        return
    try:
        if frame.shape!=(1080,1920,3):
            if error is not None and vision.dark_frame(error):
                ctx._picture_reported=True
            return
        left,top,right,bottom=position.UID_MASK
        if error is None:
            # 与 picture.confirm_picture 共用全图掩码外的 16 像素采样。单个暗条不能触发留图。
            if frame[top:bottom,left:right].any():
                return
            error=_contrast_error(frame)
            ctx._picture_contrast=(weakref.ref(frame),error)
            if error is None:
                return
        elif not vision.dark_frame(error):
            return
        ctx._picture_reported=True
        # 首次完整读数失败后即占用本次故障位置。即使没有合格来源，也不能改存后来的帧。
        if not capture or source is None:
            return
        token,reference=capture
        if reference() is not source or not token.current(ctx):
            return
        when,wall=time.monotonic(),datetime.now()
        ctx._check_stop()
        from types import SimpleNamespace
        history=SimpleNamespace(_prefs=safety.load(),_stage="foreground",_task="other",_start=token.at,
                                pending=set(),_picture_capture=token)
        if not failure_scene.enabled(history) or not token.current(ctx):
            return
        masked=frame.copy()
        masked[top:bottom,left:right]=0
        masked.setflags(write=False)
        open_run(history)
        history._scene_controller=ctx
        try:
            history._scene_frames.append(Sample(masked,when,token.game,token.epoch,0,ctx.phase,True,True))
            # 本地附件和编号只留在子端，外层仍按原通道通知核图状态。
            def notice(_line):
                if getattr(history,"_feedback_warning",False):
                    ctx.log("分身原帧记录未写完整，未另取画面")
            report(history,"read",notice,ctx.stop,frame=masked,error=error,when=when,wall=wall,
                   origin="分身原窗口全帧核验")
        finally:
            close_run(history)
    except desktop.Stopped:
        raise
    except Exception as failure:
        # 不允许诊断失败代替原读数或令分身重启。通道只报告文字，不再取图。
        channel_error(failure,ctx.log,stage="picture_capture")


def _capture_fault(stage,error):
    """现场取图异常只输出固定类别和系统错误号，不落异常原文或第三方窗口信息。"""
    value=getattr(error,"winerror",None)
    number=f"（系统错误 {value}）" if type(value) is int and 0<=value<=0xffffffff else ""
    return stage+"核对窗口时发生异常"+number


def before_capture(ctx,bounds):
    """仅留图开启时，核本次整幅客户区取景的上层遮挡。账号专用窄条不登记，失败不影响急停。"""
    ctx._capture_evidence=None
    ctx._capture_issue="未绑定本轮取图"
    history=getattr(ctx,"run_record",None)
    if history is None:
        if vars(ctx).get("_picture_only") is True:
            from modules.control import desktop
            try:
                return _picture_start(ctx,bounds)
            except desktop.Stopped:
                raise
            except Exception as failure:
                ctx._picture_source=None
                channel_error(failure,ctx.log,stage="picture_capture")
        return None
    try:
        prefs=history._prefs
        if (history._ended or not prefs or not (getattr(history,"_scene_controller",None) is ctx
                or prefs.save_feedback_image and prefs.save_runs and prefs.save_events and not prefs.read_only
                and prefs.approved and ctx.writable and prefs is ctx.preferences)):
            return None
        game=ctx.game
        x,y=game.origin
        w,h=game.size
        if bounds!=(x,y,x+w,y+h):
            ctx._capture_issue="本次取图仅包含局部"
            return None
        from modules.recovery import failure_scene
        reason=failure_scene.capture_obstacle(ctx,game)
        if not reason:
            ctx._capture_issue="尚未返回本次图像"
            return history,game,ctx.focus_epoch,ctx.delivered
        ctx._capture_issue="采图前："+reason
    except Exception as failure:
        stop=stopping(failure)
        if stop is not None:
            raise stop
        ctx._capture_issue=_capture_fault("采图前",failure)
        return None
    return None


def after_capture(ctx,token,pixels):
    """把采集前后同一窗口的遮挡证据绑定在这张图上，弱引用不会保留还未脱敏的图像。"""
    if token is None:
        return
    try:
        from modules.recovery import failure_scene
        if isinstance(token,_PictureCapture):
            if token.current(ctx) and failure_scene.capture_visible(ctx,token.game):
                ctx._picture_source=(token,weakref.ref(pixels))
            return
        history,game,epoch,count=token
        if (history is not ctx.run_record or game is not ctx.game or epoch!=ctx.focus_epoch
                or count!=ctx.delivered):
            ctx._capture_issue="采图后原窗、焦点或输入代次已变化"
            return
        reason=failure_scene.capture_obstacle(ctx,game)
        if reason:
            ctx._capture_issue="采图后："+reason
            return
        ctx._capture_evidence=(weakref.ref(pixels),game,epoch,count,history)
        ctx._capture_issue=""
    except Exception as failure:
        ctx._capture_evidence=None
        ctx._capture_issue=_capture_fault("采图后",failure)
        stop=stopping(failure)
        if stop is not None:
            raise stop
        if isinstance(token,_PictureCapture):
            channel_error(failure,ctx.log,stage="picture_capture")


def _capture_issue(ctx,frame):
    """保留这张判定帧的失配位置。局部补读和后来的全屏帧不得覆盖已有样本。"""
    reason=vars(ctx).get("_capture_issue")
    if reason:
        return reason
    proof=vars(ctx).get("_capture_evidence")
    if not proof:
        return "未关联本次物理取图"
    if proof[0]() is not frame:
        return "登记原图时对象已变化"
    if proof[1] is not ctx.game or proof[4] is not ctx.run_record:
        return "登记原图时执行器或原窗已变化"
    return "登记原图时焦点或输入代次已变化"


def frame_clear(ctx,frame):
    """仅同次物理采集有效。定位后得到的相同形状或相同像素不能继承这份依据。"""
    proof=vars(ctx).get("_capture_evidence")
    return bool(proof and proof[0]() is frame and proof[1] is ctx.game and proof[2]==ctx.focus_epoch
                and proof[3]==ctx.delivered and proof[4] is ctx.run_record and not ctx.focus_pending.is_set())


@dataclass(frozen=True,eq=False)
class _DeferredFrame:
    """持键或提交中第一次遇到异常时绑定，必须与当时的同一张原图、原执行器和原序号一致。"""
    run:object
    sample:Sample
    original:object
    stamp:float
    wall:object
    origin:str


def pin_at_rejection(ctx,frame,error):
    """取已登记且经过采集前后遮挡检查的原帧。可写缓冲只复制第一次，不取屏、不读盘。"""
    history=getattr(ctx,"run_record",None)
    if (not history or getattr(history,"_scene_controller",None) is not ctx or frame is None
            or not ctx.writable or ctx.stop.is_set() or ctx.focus_pending.is_set()):
        return None
    try:
        now=time.monotonic()
        sample=next((s for s in reversed((*history._scene_pins,*history._scene_frames)) if s.image is frame),None)
        if (not sample or not sample.clear_at_capture or sample.game is not ctx.game
                or sample.epoch!=ctx.focus_epoch or sample.delivered!=ctx.delivered
                or sample.phase!=ctx.phase or sample.camera!=vars(ctx).get("camera_segments",0)
                or sample.at>now):
            return None
        caller=_location(sys._getframe(2))
        if frame.flags.writeable:
            pixels=frame.copy()
            pixels.setflags(write=False)
            sample=replace(sample,image=pixels)
        return _DeferredFrame(history._scene_run,sample,frame,now,datetime.now(),caller)
    except (AttributeError,IndexError,KeyError,ValueError,RuntimeError,TypeError,MemoryError):
        return None


def _keep_rejected(ctx,history):
    """仅延长看护首拒和控制器仍持有的原判定图的关联，不复制图片，也不延长动作时效。"""
    # 连续临按或转镜使用 _pixels，不更新业务 _frame。两帧队列滚动后仍须能按对象交回
    # 原判定帧。这里只保留仍由控制器指向的至多两项，不能拿它们替代本次未取得的图。
    decision=vars(ctx).get("_frame")
    last=vars(ctx).get("hotel_last_frame")
    samples=(*history._scene_pins,*history._scene_frames)
    history._scene_pins=tuple({id(s.image):s for s in samples if (s.image is decision or s.image is last)
                               and s.game is ctx.game and s.epoch==ctx.focus_epoch
                               and s.delivered==ctx.delivered}.values())
    pending=getattr(vars(ctx).get("_watch"),"pending_scene",None)
    frame=_original_frame(history,pending[1],pending[2]) if pending else None
    previous=history._scene_held
    if previous is not None and previous.image is frame:
        return
    history._scene_held=next((s for s in samples if s.image is frame),None) if frame is not None else None


def unreadable(ctx,pixels,error):
    """只有标准尺寸的真暗帧可以作为当前步骤的失败证据，绝不创建普通点击的确认标志。"""
    history=getattr(ctx,"run_record",None)
    if history is None and vars(ctx).get("_picture_only") is True:
        _picture_result(ctx,pixels,pixels,error)
        return
    if getattr(history,"_scene_controller",None) is not ctx or getattr(history,"_private_login",False):
        return
    _keep_rejected(ctx,history)
    history._scene_frames.clear()
    try:
        from modules.control.vision import vision
        if (not vision.dark_frame(error) or pixels.shape!=(1080,1920,3) or ctx.focus_pending.is_set()
                or ctx.stop.is_set()):
            return
        from modules.control.vision import position
        left,top,right,bottom=position.UID_MASK
        pixels[top:bottom,left:right]=0
        pixels.setflags(write=False)
        clear=frame_clear(ctx,pixels)
        sample=Sample(pixels,time.monotonic(),ctx.game,ctx.focus_epoch,
                      ctx.delivered,ctx.phase,True,clear,vars(ctx).get("camera_segments",0),
                      capture_issue="" if clear else _capture_issue(ctx,pixels))
        history._scene_frames.append(sample)
        # 观察阶段也要给本次错误绑定真正的暗帧。只保留同轮弱引用，不作业务图、点击凭据或补拍。
        vars(error)["_maid_dark_sample"]=(history._scene_run,weakref.ref(pixels),sample.at,datetime.now())
        _first_time(history,error,sample.at)
    except Exception:
        history._feedback_warning=True


def observed(ctx,frame,*,source=None):
    """滚动保存最近两帧并维持原判定关联。分身核图走独立诊断，不能取得业务凭据。"""
    from modules.recovery import clicks
    history=getattr(ctx,"run_record",None)
    if history is None and vars(ctx).get("_picture_only") is True:
        _picture_result(ctx,frame,source)
        return
    clicks.observed(ctx,frame)
    ctx._trace_frames=vars(ctx).get("_trace_frames",0)+1
    try:
        # 仅 Controller.normalize 会在同一次采集上做等比例缩放，绑定到这份实际供业务使用的图。
        if source is not None and source is not frame and frame_clear(ctx,source):
            ctx._capture_evidence=(weakref.ref(frame),ctx.game,ctx.focus_epoch,ctx.delivered,history)
        if getattr(history,"_scene_controller",None) is not ctx or getattr(history,"_private_login",False):
            return
        _keep_rejected(ctx,history)
        clear=frame_clear(ctx,frame)
        history._scene_frames.append(Sample(frame,time.monotonic(),ctx.game,ctx.focus_epoch,
                                           ctx.delivered,ctx.phase,clear_at_capture=clear,
                                           camera=vars(ctx).get("camera_segments",0),
                                           capture_issue="" if clear else _capture_issue(ctx,frame)))
    except Exception:
        history._feedback_warning=True


def number_allowed(key,value):
    """只接收已登记的诊断整数。左移和上移保留方向，不把负数当缺项或把布尔值当坐标。"""
    if key not in NUMBERS or not isinstance(value,Integral) or isinstance(value,bool):
        return False
    if key in ("offset_x","offset_y"):
        return -1920<=int(value)<=1920
    return 0<=int(value)<=999999


def _details(values):
    lines=[]
    for key,v in values.items():
        if number_allowed(key,v):
            lines.append(NUMBERS[key]+"  "+str(int(v)))
        elif key in FLAGS and type(v) is bool:
            lines.append(FLAGS[key]+"  "+("是" if v else "否"))
        elif key in STATES and type(v) is str and v in TAGS:
            lines.append(STATES[key]+"  "+v)
    return lines


def _location(caller):
    """提供没有抛异常的业务分支所在位置。限制到项目模块及 Python 代码行，不保存局部变量。"""
    from modules.recovery.failure_scene import location
    return location(caller,caller.f_lineno)


def open_run(history):
    history._scene_controller=None
    history._scene_frames=deque(maxlen=2)
    history._scene_pins=()
    history._scene_held=None
    history._saved_error_frame=None
    history._battle_scan=history._battle_receipt=None
    history._disable_battle_scan=False
    history._scene_inputs=deque(maxlen=256)
    history._scene_seen=deque(maxlen=64)
    history._scene_run=object()
    history._scene_first=None
    history._scene_seq=0


def estimate_observer(history,ctx):
    """专供已进入读屏阶段的精力试算。自动待机、预览及全局只读设置均不能借用。"""
    return bool(ctx is not None and not ctx.writable and ctx.task_id=="estimate"
                and getattr(history,"_estimate_observer",None) is ctx and history._task=="estimate"
                and ctx.run_record is history and not history._prefs.read_only)


def attach(history,ctx):
    from modules.recovery import failure_scene
    if failure_scene.enabled(history) and ctx.run_record is history and (ctx.writable or estimate_observer(history,ctx)):
        if history._scene_controller is not ctx:
            history._scene_frames.clear()
            history._scene_pins=()
            history._scene_held=None
            history._scene_seen.clear()
            history._saved_error_frame=None
        history._scene_controller=ctx


def close_run(history):
    if getattr(history,"_battle_scan",None):
        from modules.recovery import failure_scene,run_trace
        failure_scene.settle_frame(history,wait=True)
        run_trace.flush(history,force=True)
    history._scene_controller=None
    history._scene_frames.clear()
    history._scene_pins=()
    history._scene_held=None
    history._saved_error_frame=None
    history._scene_inputs.clear()


def causes(error,*,context=False):
    """票据、首帧只沿显式原因。急停和保护还要识别清理过程中被新异常遮住的首因。"""
    seen=set()
    remaining=[error]
    while remaining:
        item=remaining.pop()
        if not isinstance(item,Exception) or id(item) in seen:
            continue
        seen.add(id(item))
        yield item
        if context:
            # from None 只抑制显示。显式改写原因、清理失败和并发异常均不能隐藏急停或接管。
            remaining.append(item.__context__)
            if isinstance(item,ExceptionGroup):
                remaining.extend(reversed(item.exceptions))
        remaining.append(item.__cause__)


def stopping(error):
    """优先交回未确认松键的告警，再交回原停止异常。调用者负责立即撤销输入。"""
    from modules.control import desktop
    stopped=None
    for item in causes(error,context=True):
        if isinstance(item,desktop.ReleaseUnconfirmed):
            return item
        if stopped is None and isinstance(item,desktop.Stopped):
            stopped=item
    return stopped


def _original_frame(history,frame,error):
    """已明确交图或禁止取图时尊重看护。否则只回看同一异常的原图，是否可信仍由 report 核实。"""
    if frame is not None:
        return frame
    for item in causes(error):
        mark=vars(item).get("_maid_dark_sample")
        if mark and mark[0] is history._scene_run:
            image=mark[1]()
            if image is None:
                from modules.control import desktop
                return desktop._NO_CAPTURE
            return image
        image=vars(item).get("frame")
        if image is not None:
            return image
    return None


def capture_source(ctx,previous,error):
    """取图中断只认这次异常绑定的拒绝帧、暗帧或已更新的业务帧。无图不能沿用上次成功结果。"""
    from modules.control import desktop
    history=getattr(ctx,"run_record",None)
    if getattr(history,"_scene_controller",None) is ctx:
        original=_original_frame(history,None,error)
        if original is not None:
            return original
    current=vars(ctx).get("_frame")
    return current if current is not None and current is not previous else desktop._NO_CAPTURE


def pending_failure(ctx,error):
    """只把本轮明确报过待核的异常传给外层。包装时只承认显式原因，不把旁支旧错当成原单。"""
    run=getattr(getattr(ctx,"run_record",None),"_scene_run",None)
    if run is None:
        return False
    return any(vars(item).get("_maid_pending_run") is run for item in causes(error))


def _first_time(history,error,now):
    """持键延报和显式包装都保留最早的判定时刻，不给晚到的帧补签。"""
    if not isinstance(error,Exception):
        return now
    first=now
    for item in causes(error):
        mark=vars(item).get("_maid_first_incident")
        if isinstance(mark,tuple) and len(mark)==2 and mark[0] is history._scene_run:
            first=min(first,mark[1])
    vars(error)["_maid_first_incident"]=(history._scene_run,first)
    return first


def signal(ctx,code,*,frame=None,error=None,text_only=False,_deferred=None,_pinned=None,**values):
    """在异常判定分支内调用，早于等待、翻页、纠错和重发。只传待核事实和诊断，不授予输入权限。"""
    when=time.monotonic()
    wall=datetime.now()
    history=getattr(ctx,"run_record",None)
    if history is None:
        return
    if getattr(history,"_private_login",False):
        # 账号交接仍报告步骤及原因，连延迟上报也不携带登录画面。
        text_only=True
        frame=_pinned=None
    try:
        # 玩法 finally 会撤掉临时凭据。即使关闭本机日志，仍要让同一异常带回待核事实。
        if (isinstance(error,Exception) and values.get("pending") is True
                and getattr(history,"_scene_run",None) is not None):
            vars(error)["_maid_pending_run"]=history._scene_run
        if (vars(ctx).get("task_id")=="hotel" and code=="exception" and isinstance(error,Exception)
                and not ctx.stop.is_set() and not ctx._committing):
            # 旅馆先留原异常分类，不能等 dispatch 撤销本局标记后用清理结果重新解释。
            from modules.recovery import supervisor
            supervisor.note_hotel_failure(ctx,error)
        if getattr(history,"_scene_controller",None) is not ctx and not getattr(history,"_trace",None):
            return
        if history._ended:
            return
        if type(code) is not str or code not in REASONS:
            code="unclassified"
        if _deferred is None:
            # 不用 delivered 差值猜测发否。计数不变也可能已经进入系统调用。
            action=vars(ctx).get("_last_click")
            if action is not None and action.task==getattr(ctx,"task_id",None):
                values.update(attempted=action.attempted,pressed=bool(action.sent_at))
            from modules.recovery import clicks
            if clicks.delivery_unknown(ctx):
                values["delivery_unknown"]=True
                if vars(ctx).get("_sent",False) is None or action and action.attempted and not action.sent_at:
                    values.pop("sent_count",None)
        # 既留统一入口，也保留最接近异常的业务位置。没有抛异常也能查到具体判定行。
        # 临按前防御提示取代尚未发出的进攻属于正常换招。真正的拒绝、送达不明照常留首图。
        if (_deferred is None and code in ("motion","battle","blocked") and error is not None
                and not values.get("delivery_unknown") and not values.get("pending")
                and not values.get("sent_count")):
            from modules.control.evidence import DefensePriority, SkillDimmed
            if type(error) is SkillDimmed:
                if frame_clear(ctx,frame) and error.current(ctx,frame,time.monotonic()):
                    # 同槽短技能已转暗。保留每次撤回的实际时序，不把正常冷却当作识别异常。
                    from modules.recovery import run_trace
                    run_trace.event(ctx,"流程",{"类型":"战斗临按","检查结果":error.reason,"已送达":False},origin=True)
                    return
                code="battle"
            if type(error) is DefensePriority and error.current(ctx):
                if not error.routed:
                    ctx.log("旅馆 · 临按防御优先，未发进攻让位于"+("化解" if error.cue=="parry" else "闪避"))
                    error.routed=True
                return
        frame_info=sys._getframe(1)
        locations=[]
        for _ in range(8):
            if frame_info is None:
                break
            location=_location(frame_info)
            if location:
                locations.append(location)
                if not location.startswith("modules/recovery/"):
                    break
            frame_info=frame_info.f_back
        caller="\n调用位置  ".join(locations)
        from modules.recovery import run_trace
        if getattr(history,"_scene_controller",None) is not ctx:
            # 此时没有可用的原控制器图像。换绑后也不能把新控制器上取得的图当成此前首错。
            _first_time(history,error,when)
            run_trace.incident(history,ctx,code,error,values,caller)
            run_trace.put(history,"流程",{"检查结果":"本次未绑定现场采集，只有脱敏事件"},ctx=ctx,now=when)
            return
        if not text_only:
            frame=_original_frame(history,frame,error)
            dark=vars(error).get("_maid_dark_sample") if isinstance(error,Exception) else None
            if dark and dark[0] is history._scene_run and dark[1]() is frame:
                when,wall=dark[2:]
        watch=vars(ctx).get("_watch")
        if _deferred is not None:
            when,wall,caller=_deferred
        elif (_pinned is not None and _pinned.run is history._scene_run
                and _pinned.original is frame and not text_only):
            when,wall,caller=_pinned.stamp,_pinned.wall,_pinned.origin or caller
        elif (ctx.stop.is_set() or ctx._committing or watch and watch.held and watch.held.active):
            # 持键期间只登记脱敏事件和原图引用，复用看护的首个待报槽，绝不在松键前扫描目录或编码。
            _first_time(history,error,when)
            run_trace.incident(history,ctx,code,error,values,caller)
            if not ctx.stop.is_set() and watch and watch.ctx is ctx and watch.pending_scene is None:
                original=frame if frame is not None else getattr(ctx,"_frame",None)
                watch.note_block(code,original,error,text_only=text_only,
                                 _deferred=(when,wall,caller),**values)
            else:
                run_trace.put(history,"现场",{"检查结果":"已停止或正在保留首个拒绝帧，本条只记明细"},ctx=ctx)
            return
        report(history,code,ctx.log,ctx.stop,frame=frame,error=error,origin=caller,values=values,
               when=when,wall=wall,text_only=text_only,traced=_deferred is not None,pinned=_pinned)
    except Exception as failure:
        stop=stopping(failure)
        if stop is not None:
            raise stop
        history._feedback_warning=True


def _reference(history,ctx,code,error,values,stop,now):
    """上层已逐一登记调用栈。只对同一异常的普通复报引用首件，终态分类仍写入本轮明细。"""
    from modules.recovery import failure_scene,run_trace
    note=failure_scene.recorded(error)
    trace=getattr(history,"_trace",None)
    if (not note or note.run is not history._scene_run or note.code!="exception"
            or not trace or trace["closed"] or trace["lost"] or trace["broken"]
            or stop.is_set() or stopping(error) is not None or history.pending
            or getattr(history,"_unresolved",False) or pending_failure(ctx,error)
            or values and (values.get("pending") or values.get("delivery_unknown"))):
        return False
    data={"序号":note.number,"检查结果":"同一异常，沿用本轮首次现场"}
    if code=="terminal":
        category,prompt=failure_scene.terminal_info(history,error)
        data.update({"原因":category,"回执":prompt})
    run_trace.put(history,"流程",data,ctx=ctx,now=now)
    if code=="terminal":
        # 终态提示只存一份，写入未确认时退回独立文字现场。
        run_trace.flush(history,ctx=ctx,force=True)
        if trace["queued"]:
            return False
    return not (trace["lost"] or trace["broken"])


def _outer_locations():
    """异常尚未向外抛到计划层。把当前业务调用链写入首报，只保留白名单相对位置。"""
    frame=sys._getframe(2)
    lines=[]
    for _ in range(18):
        if frame is None:
            break
        where=_location(frame)
        if where and not where.startswith("modules/recovery/incidents.py "):
            lines.append("上层调用位置  "+where)
        frame=frame.f_back
    return reversed(lines)


def report(history,code,log,stop,*,frame=None,error=None,origin="",values=None,when=None,wall=None,
           text_only=False,traced=False,pinned=None):
    """在第一条判定处固定时间。按动作、阶段和原因合并重读，不用后到的帧替换首错。"""
    now=time.monotonic() if when is None else when
    if getattr(history,"_private_login",False):
        frame=pinned=None
        text_only=True
    wall=wall or datetime.now()
    from modules.recovery import failure_scene,run_trace
    if type(code) is not str or code not in REASONS:
        code="unclassified"
    if not traced:
        run_trace.incident(history,history._scene_controller,code,error,values,origin)
    if not failure_scene.enabled(history):
        return
    ctx=history._scene_controller
    if ctx is not None and getattr(ctx,"run_record",None) is not history and not picture_bound(history,ctx):
        return
    # 独立诊断器不向业务提供图像凭证。其异常不可借用控制器上一次的业务图。
    # 同一异常经过多层 finally 后阶段、帧甚至控制器都可能已变。只携带本轮匿名标记和
    # 首次报告时刻，不持有异常或图片。再次上报时只准明确补交原来已取得的那张图。
    first=_first_time(history,error,now)
    if (code in ("exception","terminal") and frame is None and pinned is None
            and _reference(history,ctx,code,error,values,stop,now)):
        return
    epoch=getattr(ctx,"focus_epoch",0)
    sent=getattr(ctx,"delivered",0)
    phase=history._stage
    # 连续漏读合并，两个不同的业务异常即使同一阶段、同一发送数也需各自留证。
    separate=error is not None and code in ("exception","terminal","blocked","motion","nav_pointer","receipt")
    # 视角位移不增加 delivered。旅馆的转镜、步行还会映射到同一日志阶段，不能合并不同段的首拒。
    camera=getattr(ctx,"camera_segments",0)
    # 按判定时而非落盘时的动作去重。新增 Shift 等输入不改变之前已发生的异常。
    original_sample=None
    if (isinstance(pinned,_DeferredFrame) and pinned.run is history._scene_run
            and pinned.original is frame and not text_only and ctx is not None
            and pinned.sample.game is ctx.game and pinned.sample.epoch==epoch
            and pinned.sample.at<=first<=pinned.stamp and pinned.sample.delivered<=sent):
        original_sample=pinned.sample
    # 同一输入序号之间可有多次未发指令。实战按实际判定帧区分首报，同一帧的层间复报仍合并。
    distinct=first if separate else None
    if code=="battle" and error is not None and frame is not None and not text_only:
        from modules.control.evidence import COMBAT
        if getattr(ctx,"phase",None) in COMBAT:
            observed=original_sample or next((v for v in (history._scene_held,*history._scene_frames,*history._scene_pins)
                                              if v is not None and v.image is frame),None)
            if observed is not None:
                distinct=(observed.at,id(frame))
    key=(phase,original_sample.phase if original_sample else getattr(ctx,"phase",None),epoch,
         original_sample.delivered if original_sample else sent,original_sample.camera if original_sample else camera,
         code,distinct)
    if (code=="battle" and getattr(ctx,"task_id",None)=="hotel"
            and str(key[1]).startswith(("hotel_battle_","hotel_assist_"))):
        # 同一步的临按撤销和协战拒绝可能先后出现。只在两者各有不同的登记原帧时分开。
        # read_refusal 明确报告目标未成立，间隔提示和重击观察均不带这项判定。
        from modules.control.evidence import CombatChanged
        source=None
        if type(error) is CombatChanged:
            # 旅馆临按时同一次未发指令可能先超期，再因判定改变撤回。
            # 只用末端抛错位置区分原因，不保存栈帧、路径或原始文字。相同原图仍合并。
            site=error.__traceback__
            while site and site.tb_next:
                site=site.tb_next
            source=("临按",id(site.tb_frame.f_code),site.tb_lineno) if site else "临按"
        elif error is None and values and values.get("target_valid") is False:
            source="协战拒绝"
        if source and frame is not None and not text_only:
            observed=original_sample or next((v for v in (history._scene_held,*history._scene_frames,*history._scene_pins)
                                              if v is not None and v.image is frame),None)
            if (observed and observed.game is ctx.game and observed.epoch==epoch and observed.at<=first
                    and observed.delivered==key[3] and observed.camera==key[4]):
                distinct=(source,observed.at,id(frame))
                key=(*key[:-1],distinct)
        # 同类连报、同帧复报和未提供独立证据的出招间隔沿用原件，不按每次换帧留图。
        previous=None
        for entry in reversed(history._scene_seen):
            if entry[0][:-1]!=key[:-1]:
                continue
            prior=entry[0][-1]
            if not distinct or not prior or prior[0]==distinct[0] or prior[1:]==distinct[1:]:
                previous=entry
                break
    else:
        previous=next((v for v in reversed(history._scene_seen) if v[0]==key),None)
    if (previous and frame is None and isinstance(error,Exception)
            and code in ("exception","terminal") and not failure_scene.recorded(error)):
        # _scene_seen 早于写盘，不能拿未写成的记录挡住外层文字兜底。明确补交的图仍须核对首帧。
        previous=None
    if previous and (frame is None or not previous[3]):
        run_trace.put(history,"流程",{"原因":REASONS[code],"检查结果":"同一步重复上报，沿用首次判定",
                                      "序号":previous[2]},ctx=ctx,now=now)
        return
    samples=(*history._scene_pins,*history._scene_frames)
    # 显式交回的原图只按对象认领。未交图时不能拿转镜前的业务图或后来的补读图顶替。
    sample=None
    absence=""
    if text_only:
        absence="本次仅登记文字，未取用业务画面"
    elif ctx is None:
        absence="未绑定业务采集器，未取用其他窗口画面"
    elif frame is not None:
        from modules.control import desktop
        sample=next((v for v in reversed(samples) if v.image is frame),None)
        if sample is None:
            absence=("调用处没有可用原图或明确禁止取图" if frame is desktop._NO_CAPTURE
                     else "指定判定帧不在本次原窗采集记录内，未另取画面")
    elif first!=now:
        absence="同一异常已在更早时刻判定，本层没有明确交回原图"
    else:
        sample=next((v for v in reversed(history._scene_frames) if v.diagnostic_only or v.image is ctx._frame),None)
        if sample is None:
            absence="当前步骤没有已登记的业务帧，未借用临按图或补拍"
    held=history._scene_held
    if not text_only and frame is not None and held is not None and held.image is frame:
        sample=held
        history._scene_held=None
    if original_sample is not None:
        # 写入时仍须同一窗口、同一代次、同一实际原图。保留两种序号，不把旧画面改签为新图。
        sample=replace(original_sample,flush_input=sent)
    if ctx is not None and sample:
        if sample.at>first:
            absence="指定画面晚于首次判定，未使用后补图"
        elif sample.game is not ctx.game or sample.epoch!=epoch:
            absence="原图窗口或焦点代次已变化"
        elif sample.delivered!=sent and sample.flush_input!=sent:
            absence="原图与当前输入次序不一致"
        elif frame is None and (sample.phase!=ctx.phase or sample.camera!=camera or now-sample.at>2.5):
            absence="未明确交图，现有业务帧的步骤、视角或时效不符"
        else:
            absence=""
        if absence:
            sample=None
    # 第一次只报文字时，记下在那个时刻已经采集的候选引用标识。只准调用方再次明确交出
    # 同一次判定的原图。后拍的新图即使阶段、编号和原因相同也不能作为该异常的附件。
    original=()
    if previous:
        if (not sample or sample.at>previous[1] or (id(sample.image),sample.at) not in previous[3]
                or ctx is None or sample.phase!=ctx.phase):
            return
    elif not text_only and sample is None and ctx is not None and frame is None:
        original=tuple((id(v.image),v.at) for v in samples
                       if v.at<=first and v.phase==ctx.phase and v.game is ctx.game
                       and v.epoch==epoch and v.delivered==sent and v.camera==camera and now-v.at<=2.5)
    history._scene_seq+=1
    history._scene_seen.append((key,now,history._scene_seq,original))
    details=_details(values or {})
    if text_only:
        details.append("本次仅记录脱敏信息，不使用业务画面，也不补拍")
    if previous:
        details.append(f"补充原始判定帧  对应本轮异常序号 {previous[2]}，取帧早于第一次报告，没有重新取图")
    if sample and sample.flush_input is not None:
        details.append(f"原帧输入序号  {sample.delivered}    松键后写入序号  {sample.flush_input}    转镜分段  {sample.camera}")
    if sample and sample.diagnostic_only:
        details.append("截图类别  规范尺寸的原始暗帧，未作为可用输入画面")
    if origin:
        details.append("发现位置  "+origin)
    if code=="exception" and isinstance(error,Exception) and not failure_scene.recorded(error):
        details.extend(_outer_locations())
    failure_scene.record(history,error,log,stop,kind=REASONS[code],code=code,
                         sample=sample,details=details,wall=wall,when=now,absence=absence)


def channel_error(error,log,*,stage=None):
    """未绑定游戏的宿主只写本地脱敏事件。按固定启动阶段归类，不跨桌面取图。"""
    from modules.control import desktop
    try:
        from threading import Event
        from types import SimpleNamespace
        from modules.control import safety
        from modules.recovery import failure_scene
        if stage in ("panel_front","client_front","launcher_client"):
            code,phase,task=stage,stage,"standby_open"
        elif stage in ("picture","picture_capture"):
            # 只读控制器已绑定同一次暗帧的正文。首次未写成仍补文字，不再拍图。
            if stage=="picture" and failure_scene.recorded(error):
                return
            code="read" if stage=="picture" else "picture_capture"
            phase,task="foreground","other"
        else:
            code,phase,task="channel","other","other"
        history=SimpleNamespace(_prefs=safety.load(),_stage=phase,_task=task,_start=time.monotonic(),pending=set())
        if not failure_scene.enabled(history):
            return
        open_run(history)
        report(history,code,log,Event(),error=error,origin=_location(sys._getframe(1)))
    except desktop.Stopped:
        raise
    except Exception:
        # 连接失败和日志写入失败相互隔离，不能触发第二次连接或覆盖原始错误。
        try:
            log("本机异常记录未写完整，保留原故障")
        except desktop.Stopped:
            raise
        except Exception:
            # 宿主的输出通道也可能已断开。向上层明确返回记录失败，原通道异常仍由调用方抛出。
            return False
        return False
