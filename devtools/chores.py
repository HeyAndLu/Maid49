"""串联城中漫游与雀鸟邮政。只领取已完成任务的足迹和已启用的邮箱附件。"""
from dataclasses import dataclass
import time

import numpy as np

import routine
import vision
from devtools import field,footprints as rewards,receipts,menu_recovery


@dataclass(frozen=True)
class _View:
    """绑定同一帧的像素和文字，只保留在当前日常任务中，不记录邮件正文。"""
    frame: np.ndarray
    page: vision.Page
    epoch: int | None = None


# 日常任务页面有加载和扫光动画。每 25 毫秒允许下一次等候，抓图时间另算。
# 时间和帧数双重限界，低帧率时最多 12 秒，恒定画面最多 48 帧。
POLL = .025
TIMEOUT = 12.
FRAMES = 48


class _Fading(RuntimeError):
    """仅用于日常按钮处于淡入淡出时通知上层再看一帧，不能用来吞掉失焦或风险提示。"""


def enabled(frame, button):
    """检查文字周围是否同时存在亮底与暗笔画，排除灰色、空白和加载中的按钮。"""
    x, y = button.x, button.y
    if button.text == "领取全部":
        return mail_state(frame) == "active"
    # 国服漫游两行“领取”实测白底占比约 55% 和 62%，未完成的“前往”均为 0。
    tile = frame[y-16:y+17, x-41:x+42].mean(axis=2)
    return (tile.shape == (33, 83) and (tile > 185).mean() >= .38 and
            .025 <= (tile < 110).mean() <= .40 and tile.std() >= 35)


def mail_state(frame):
    """读实机第二个按钮的金底黑字、黑底灰字或黑底亮字，不读信件内容。"""
    # 灰色领取全部实测背景 34、文字峰值 119，已启用的相邻黑底按钮文字峰值为 245。
    # 相邻的删除按钮只用于标定，任何执行目标都必须是领取全部。
    tile = frame[968:1001, 331:430].mean(axis=2)
    if tile.shape != (33, 99):
        return "unknown"
    # 有新附件时，实机亮底约占 70%、暗字约占 16%。与右侧单封邮件的操作无关。
    if (tile>165).mean()>.48 and .04<(tile<110).mean()<.36 and tile.std()>32:
        return "active"
    if tile.max() <= 145 and .035 < (tile > 85).mean() < .35 and (tile < 65).mean() > .60:
        return "disabled"
    if .045 < (tile > 165).mean() < .35 and (tile < 65).mean() > .55:
        return "active"
    return "unknown"


def _fixed_text(page,local,name,box):
    """同帧同框唯一的高分读数可以补空或替换同文弱读。多项冲突、框外同名一律不合并。"""
    word=local.only((name,),box)
    if not word:
        return page
    original=[t for t in page.labels if t.text==name]
    if not original:
        return vision.Page(page.labels+(word,))
    left,top,right,bottom=box
    old=original[0]
    if (len(original)==1 and old.confidence<.65 and left<=old.x<=right and top<=old.y<=bottom
            and abs(old.x-word.x)<50 and abs(old.y-word.y)<24):
        return vision.Page(tuple(word if t is old else t for t in page.labels))
    return page


class _MailChanging(vision.TimedOverlay):
    """只能等待的邮箱残帧。没有页面、点击、退出或结清资格。"""

    def __init__(self,code):
        super().__init__("邮箱页眉或批量按钮未读全，等待原页")
        self.code=code


def mail_hint(page):
    """只决定是否值得补读，不能直接用来授权输入。四个框与下面 MAIL_HEADER 相同。"""
    return any((t.text=="邮件" and 80<=t.x<=210 and 30<=t.y<=100)
               or ("邮件数" in t.text and 1480<t.x<1735 and 35<t.y<96)
               or (t.text in ("领取全部","删除已读") and 65<t.x<460 and 934<t.y<1028)
               for t in page.labels)


def _mail_subject(label):
    """左栏的兑换邮件可被拆成两三个短词。只排除列表里的标题，不豁免弹窗、交易或删除按钮。"""
    # 1920×1080 收件箱首列，标题在信封右边。右界刻意不进入 blocking_notice 的中央操作区。
    return (145<=label.x<420 and 135<=label.y<=925 and "兑换" in label.text
            and not any(s in label.text for s in ("确认","取消","是否","登录","验证","购买","支付","充值",
                                                   "立即兑换","确定","消耗","删除","输入","错误","补充")))


def mail_page(frame,page=None,*,header=None,expected=False,ctx=None):
    """同帧核实标题、容量和批量按钮。仅在收件箱内区分左侧标题与真实操作，缺字帧只允许等待。"""
    deleted=("删除已读",)
    box=(65,934,251,1028)
    if page is not None and not expected and not mail_hint(page):
        return page
    if header is None:
        header=vision.fixed_page(frame,MAIL_HEADER)
    if page is None:
        # 四个固定框均清楚时不扫描整列信件。仍读取中央完整提示区、上下提示条和右下单封操作区。
        # 避免长信全文识别使返回键在临按时超过五秒新鲜度。缺字时仍用同帧整页补证。
        if header.local_mail() and header.only(deleted,box):
            page=vision.sections(frame,MAIL_WARNINGS,header)
        else:
            page=vision.recognized(frame)
    page.check_update()
    for name,region in (("邮件",(80,30,210,100)),("领取全部",(321,958,436,1014)),(deleted[0],box)):
        page=_fixed_text(page,header,name,region)
    if not any("邮件数" in t.text and 1480<t.x<1735 and 35<t.y<96 for t in page.labels):
        page=vision.Page(page.labels+tuple(t for t in header.labels if "邮件数" in t.text))
    if not (mail_hint(page) or mail_hint(header) or expected and any(_mail_subject(t) for t in page.labels)):
        return page
    # 在整页风控前区分左栏的信件标题。仅有标题、遮挡或残页绝不能授权领取或按 Esc。
    visible=tuple(t for t in page.labels if not _mail_subject(t))
    if len(visible)!=len(page.labels):
        if ctx is not None:
            from devtools import feedback
            feedback.detail(ctx,"mail_subject")
        page=vision.Page(visible)
    page.safe()
    if page.blocking_notice() or page.has("确认删除","是否删除","确定删除","一键删除","点击空白区域关闭"):
        raise vision.ResourcePrompt("收件箱出现确认弹窗，未点击或退出")
    vision.check_timed_panel(frame)
    if not page.local_mail():
        if page.mail():
            return page
        code="mail_bulk_gap" if not page.only(("领取全部",),(321,958,436,1014)) else "mail_header_gap"
        raise _MailChanging(code)
    # 信件列表和正文不能单靠“是否/确认”构成弹窗。保留中央操作区、所有短按钮、
    # 标题底栏和跨区域的系统提示。问卷、正文、删除与单封操作均不会成为目标。
    kept=[]
    survey=page.has("问卷") and page.only(deleted,box)
    for t in page.labels:
        # 只剔除带问卷特征的长句。弹窗题头、问句开头、操作词和短按钮不享受正文豁免。
        if (survey and 505<=t.x<=1765 and 125<=t.y<=855 and len(t.text)>14 and "问卷" in t.text
                and not t.text.startswith(("是否","请确认","确认","提示","注意"))
                and not any(word in t.text for word in ("删除","消耗","兑换","购买","确定","取消",
                    "请确认","放弃","领取","错误","登录","验证","异常","同意","下载","跳转"))):
            continue
        # 右侧单封邮件的固定删除键与左下角删除已读均不操作，遮挡、删除询问仍交给弹窗保护。
        if t.text=="删除" and 1455<t.x<1880 and 858<t.y<1040:
            continue
        if (t.y<125 or t.y>930 or 465<=t.x<=1455 and 270<=t.y<=858
                or len(t.text)<=6 or any(w in t.text for w in
                  ("请确认","错误","系统提示","提示框","异常","已获得","暂无邮件","暂无可领取",
                   "点击空白","公告","登录","确认删除","选择奖励","断开","维护中"))):
            kept.append(t)
    return vision.Page(tuple(kept))


def _safe(page):
    """过滤通用资源对话框和页面背后透出的旧领取按钮，不点击其他确认。"""
    if (page.safe().has("确认", "取消", "放弃", "是否", "点击空白区域关闭", "已获得",
                        "重新挑战", "进入历练", "领取奖励需要", "领取奖励后","选择奖励")
            or page.blocking_notice()
            or any("删除" in t.text and not (page.local_mail() and t.y > 950
                   and t.text in ("删除", "删除已读")) for t in page.labels)):
        raise RuntimeError("存在未处理的日常提示，已停止")
    return page


# 1080p 漫游任务前三行的领取中心，第四行在底栏后面，不向看不见的位置点击。
DAILY_ROWS=(366,534,702)
DAILY_BOXES=((95,30,207,64),(103,63,232,103),(329,777,421,851),
             *((1490,y-25,1598,y+25) for y in DAILY_ROWS))
# 邮箱淡入时先出现信件列表，页眉和领取全部随后才完整。此处只确认三个位置已出现，不授予领取权限。
MAIL_HEADER=((103,47,171,85),(1507,40,1734,86),(325,959,440,1008),(96,960,212,1009))
# 标题、容量和左下两个批量按钮已逐框取字。警告区覆盖通用弹窗及操作行，不从邮件主题推断消费。
MAIL_WARNINGS=((238,15,1470,125),(402,125,1878,933),(462,933,1880,1030))
# 沿用 _name 与 _row 的标题、进度区域。小框只作显示补读，不能给领取按钮提供依据。
USAGE_BOXES=tuple(box for y in DAILY_ROWS for box in ((492,y-59,965,y-5),(492,y+15,965,y+67)))


def _sync_daily(ctx,view,meter,*,stable=False):
    """提交本帧已读的活跃和任务行。meter 为空只更新独立的精力进度，不能再读已被否决的末帧。"""
    session=vars(ctx).get("energy_session")
    if session is None or not view.page.daily():
        return
    progress=routine.energy_progress(view.page)
    if progress is None:
        extra=vision.fixed_page(view.frame,USAGE_BOXES)
        # 同一行仅保留一组识别结果，避免重复标题被误认为两项不同的任务。
        base=tuple(t for t in view.page.labels if not (480<=t.x<=980 and 295<=t.y<=900))
        progress=routine.energy_progress(vision.Page(base+extra.labels))
    if meter is not None or progress is not None:
        # 同一漫游页只验一次号、提交一次。只有总分和档位做过连续帧复核，精力任务仍为单次观察。
        session.activity(ctx,meter,progress,confirmed=stable and meter is not None,source=view.frame)


# 取自 Page.obtained 的标题和底部单行关闭提示中心。只接受原文，不推断奖品或数量。
GIFT_BOXES=((890,204,1030,270),(814,954,1106,1018))


def gift_title(frame,page,*,local=None):
    """用同帧小框补齐遗漏的唯一标题或关闭文字。所有冲突、背景操作和重复按钮仍保留。"""
    if page.obtained():
        return page
    local=vision.fixed_page(frame,GIFT_BOXES) if local is None else local
    for title,box in zip(("已获得","点击空白区域关闭"),GIFT_BOXES):
        page=_fixed_text(page,local,title,box)
    return page


def _read(frame,*,agenda=False):
    """读同一帧的菜单。仅在前往漫游时沿用待办导航的旅馆卡片判定，返回已排除风险的页面。"""
    page=vision.recognized(frame)
    if agenda:
        from devtools import energy
        # F2 可能恢复上次的旅馆页。只过滤待办标题、房名和两个页签齐全时卡片上的固定积分说明。
        page=energy.navigation(page)
    return mail_page(frame,page).safe()


def _state(frame, kind, page=None):
    """按所在页面与固定按钮决定领取。只读任务文字，不以任务名、进度数字或旁边的图案为门槛。"""
    page=_safe(_read(frame) if page is None else page)
    if kind not in ("daily","mail"):
        raise ValueError("未知领取任务")
    if kind=="daily":
        if not page.daily():
            raise _Fading("漫游列表加载中")
        # 单独核对每行，避免下一行亮着时把上一行的漏字当成已领取。按钮框沿用 DAILY_BOXES。
        names=("领取","领取足迹","可领取")
        other=("已领取","前往","进行中","已完成")
        rows=[]
        for y in DAILY_ROWS:
            labels=[t for t in page.labels if abs(t.x-1544)<=58 and abs(t.y-y)<38 and t.text in names+other]
            if len(labels)>1:
                raise _Fading("漫游任务行重叠，等待列表停稳")
            if labels and labels[0].text in other:
                continue
            # 实机领取按钮是亮底暗字。文字先于按钮淡入时暂缓，不能依据列中的单个字或底色点击。
            if not enabled(frame,vision.Label("领取",1544,y)):
                if labels:
                    raise _Fading("漫游领取按钮尚未亮起")
                continue
            if not labels or labels[0].confidence<.65:
                # 沿用 Page.only 的按钮置信度下限。亮底却看不清原文时继续观察，不能算空行。
                words=vision.words_at(frame,(1490,y-25,1598,y+25))
                if len(words)!=1 or words[0][0] not in names or words[0][1]<.65:
                    raise _Fading("漫游亮色按钮文字暂未读清")
            rows.append(y)
        if not rows:
            return "当前可见行没有领取按钮",None
        # 行号只用于定位。是否换项由刚点击的任务及发奖结果判定，不能拿相邻行作回执。
        return tuple(rows),vision.Label("领取",1544,rows[0])
    elif page.local_mail():
        button = vision.Label("领取全部",380,984)
        state = mail_state(frame)
        if state == "disabled":
            return "领取全部为灰色", None
        if state == "unknown":
            raise _Fading("收件箱领取按钮暂时不清晰")
        if page.has("暂无邮件", "暂无可领取"):
            raise RuntimeError("收件箱为空但领取状态冲突，未点击")
        identity = "邮件附件"
    else:
        if not page.mail():
            raise RuntimeError("未确认雀鸟邮政的收件箱")
        buttons = page.buttons(routine.BULK, routine.FOOTER)
        if page.has("暂无邮件", "暂无可领取") and not buttons:
            return "暂无附件", None
        if len(buttons)>1 or page.has("暂无邮件", "暂无可领取"):
            raise RuntimeError("未确认唯一的附件领取按钮")
        if not buttons or not page.has("附件"):
            # 邮箱标题可能先于附件栏淡入。只允许等待原处出字，多个按钮和矛盾的空箱提示仍直接拒绝。
            raise _Fading("等待收件箱附件栏和领取按钮")
        identity, button = "邮件附件", buttons[0]
    if not enabled(frame, button):
        raise _Fading("领取按钮为灰色或状态不清，未点击")
    return identity, button


def _observe(ctx,*,mail=False):
    """读未缓存的新画面。漫游只认两个页名、总分和按钮列，动画与装饰变化不影响判断。"""
    frame=ctx.frame()
    if ctx.phase in ("daily_claim","mail_claim","dismiss"):
        # 先看本次回执。底层列表即使仍可读也不能盖过已出现的标题或关闭提示。
        local=vision.fixed_page(frame,GIFT_BOXES)
        if local.has("已获得","点击空白区域关闭"):
            page=gift_title(frame,vision.recognized(frame).safe(),local=local)
            return _View(frame,page)
    if mail or ctx.phase=="mail_open":
        # 等待收件箱和检查领取结果都不能把正在滑入的邮件主题当成交易操作。
        return _View(frame,mail_page(frame,expected=True,ctx=ctx).safe())
    if ctx.phase=="postal":
        # 菜单图标会受背景和红点影响。只补读主菜单四个锚点及信封局部，不扫描邮件正文。
        from devtools import panels
        page=panels.fixed(frame,"agenda")
        if page and page.main_menu():
            vision.check_timed_panel(frame)
            return _View(frame,page)
    if ctx.phase in ("daily","daily_claim","roam","todo","agenda","dismiss"):
        page=vision.fixed_page(frame,DAILY_BOXES)
        if (page.daily() and any(t.text in ("前往","进行中","领取","领取足迹","可领取","已完成")
                                 and abs(t.x-1544)<50 for t in page.labels)):
            # 新弹窗不使用下面列表的旧按钮。只有这个页面会用小框结果，不改变其他模块的全页缓存。
            try:
                vision.check_timed_panel(frame)
            except vision.ResourcePrompt:
                pass
            else:
                ctx._daily_panel=(frame,page)
                return _View(frame,page)
    page=_read(frame,agenda=ctx.phase in ("daily","todo","agenda","roam"))
    ctx.check()
    return _View(frame,page)


def _poll(ctx, description, *, initial=None, report_gaps=False, mail=False):
    """有限次返回可用观察。需要连续证据时通过 report_gaps 把黑帧作为空值交给调用者断开计数。"""
    from devtools import feedback
    # 邮件每组给两帧，供确认灰色按钮或本次回执。额外留出分身内识字时间，控制器总时限不变。
    deadline=time.monotonic()+(48. if mail else TIMEOUT)
    epoch=ctx.focus_epoch
    for index in range(2*(vision.MAX_RETRIES+1) if mail else FRAMES):
        ctx.check()
        if time.monotonic()>deadline:
            break
        if mail and index and not index%2:
            if not vision.wait_retry(ctx,index//2,deadline=deadline):
                break
            feedback.detail(ctx,"mail_retry_"+str(index//2))
        elif index:
            ctx.wait(POLL)
        if not index and initial is not None:
            current = initial
        else:
            try:
                current = _observe(ctx,mail=mail)
            except RuntimeError as exc:
                # 转场黑帧或仅凭几何检测到的遮挡不可操作。身份、费用、失焦和急停不能在这里处理。
                if not (vision.dark_frame(exc) or isinstance(exc,vision.TimedOverlay)):
                    if mail and isinstance(exc,vision.ResourcePrompt):
                        feedback.detail(ctx,"mail_blocked")
                    raise
                if mail:
                    feedback.detail(ctx,exc.code if isinstance(exc,_MailChanging) else "mail_cover")
                ctx.check()
                if report_gaps:
                    yield None
                continue
        ctx.check()
        if time.monotonic() > deadline:
            break
        # 读字途中可能已切回原窗口。废弃跨焦点的候选和连续计数，保留上次已发动作及其待核记录。
        if epoch!=ctx.focus_epoch or ctx.frame_epoch!=ctx.focus_epoch or current.frame is not ctx._frame:
            epoch=ctx.focus_epoch
            if report_gaps:
                yield None
            continue
        yield _View(current.frame,current.page,epoch)
    raise menu_recovery.Unreadable(f"未确认{description}，停止在当前画面，没有重复操作")


def _until(ctx, predicate, description):
    """等待导航后的首次正确页面。成功帧交给下一步，避免再扫相同的整页。"""
    for view in _poll(ctx, description,mail=ctx.phase=="mail_open"):
        if predicate(_safe(view.page)):
            return view


def _start_view(ctx,kind):
    """等到所选任务的有效起点。漏字允许重读，确认框或身份提示立即拒绝。"""
    from devtools import energy
    agenda=kind in ("daily","chores")
    for frame in vision.samples(ctx,attempts=6,notify_after=2):
        if frame is None:
            continue
        try:
            page=_safe(_read(frame,agenda=agenda))
        except vision.TimedOverlay:
            continue
        ctx.check()
        if page.blocking_notice():
            raise RuntimeError("日常入口有其他提示，未操作")
        # 不把普通正文当作页面。空闲城市、菜单可导航，已到达的任务页直接把同一帧交下游。
        # 仅领邮件也可以从上次日常的漫游页接着开始。回到菜单后才允许定位邮箱。
        if kind=="mail" and page.only(("待办事项",),(65,20,245,65)):
            from devtools import lineup,panels
            page,frame=lineup.leave_agenda(ctx,page,frame)
            ctx.phase=kind
            if page.world():
                page,frame=panels.start(ctx)
        if (page.world() or page.main_menu() or kind=="mail" and page.mail()
                or agenda and (page.daily() or field.target(page,"roam") or energy.agenda_title(page))):
            return _View(frame,page)
    raise menu_recovery.Unreadable("请从空闲城市、主菜单或对应日常页开始")


def _target(view, action, *, allow_missing=False):
    """按已知页面和作用范围获取唯一目标。发奖框必须有完整标题、关闭指引且无其他选择。"""
    page = view.page
    if action == "dismiss":
        if (not page.obtained() or page.has("删除", "放弃", "是否", "进入历练","选择奖励","重新挑战")
                or sum(t.text=="已获得" for t in page.labels)!=1):
            raise RuntimeError("未确认唯一的日常发奖弹窗，不代选其他操作")
    else:
        _safe(page)
        if action == "menu" and page.has("领取奖励", "暂停中", "击败所有敌人", "对话"):
            raise RuntimeError("当前还有副本、战斗或对话，未打开日常入口")
    target = field.target(page, action, view.frame)
    if not target and not allow_missing:
        raise RuntimeError("日常导航未确认目标，未操作")
    return target


def _navigate(ctx,view,action):
    """已到达的页签直接放行，其他操作只取一次有效特征，淡入漏帧时只看下一帧。"""
    ctx.phase=action
    for other in _poll(ctx,"日常入口",initial=view):
        if action=="roam" and other.page.daily():
            return
        target=_target(other,action,allow_missing=True)
        if target:
            break
    # 菜单和返回走已绑定的快捷键，成功时直接使用识别帧；按下前的局部校验由控制器统一完成。
    if action in ("menu","daily_back"):
        ctx.key("esc",.075)
    else:
        ctx.click(target.x,target.y)


def _receipt(ctx,view,previous,dismissed):
    """日常、阶段、足迹和附件共用一次性回执。返回是否已关闭，空值表示这一帧不含发奖提示。"""
    page=view.page
    if page.safe().blocking_notice():
        raise RuntimeError("日常回执中出现其他提示，未继续操作")
    if page.obtained():
        if previous is None:
            raise RuntimeError("本次日常尚未领取，不关闭已有奖励提示")
        if not dismissed:
            _navigate(ctx,view,"dismiss")
        return True
    # 页中标题沿用 Page.obtained 的位置。低分文字只能否决当前帧，不能授权关闭或结清。
    if previous is not None and any(
            t.text=="已获得" and abs(t.x-960)<50 and abs(t.y-236)<35
            or t.text=="点击空白区域关闭" and 700<=t.x<=1220 and 930<=t.y<=1040 for t in page.labels):
        if page.has("删除","放弃","是否","确认","取消","进入历练","重新挑战","选择奖励"):
            raise RuntimeError("日常回执中出现了其他选择，已停止")
        return dismissed
    return None


def _name(view,y):
    """只在同一行出现另一条领取时读任务标题。文字不进日志，不参与首次按钮定位。"""
    titles=[item.text for item in view.page.labels if 480<=item.x<1110
            and -56<=item.y-y<=-9 and item.confidence>=.55]
    if len(titles)==1:
        return titles[0]
    # 固定版面快速路径只含按钮列。出现同位换行时才补读左侧任务标题。
    words=vision.words_at(view.frame,(492,y-59,1060,y-5))
    return words[0][0] if words and words[0][1]>=.65 else ""


def _changed_row(before,after,y,dismissed):
    """判断原位的标题是否已换项。分数增长或发奖窗口只能佐证，不能代替实际换行。"""
    old,new=_name(before,y),_name(after,y)
    if old and new:
        # 同名始终不重领。部分缺字造成的名称截断也不视为新条目。
        if old in new or new in old:
            return False
        if dismissed:
            return True
    # 没有发奖弹窗时，只对标题确有变化且进度增加的同位条目继续。只比较任务名，不看背景。
    left,right=rewards._numbers(before.frame,before.page),rewards._numbers(after.frame,after.page)
    box=(497,y-55,965,y-7)
    return bool(left is not None and right is not None and right>left
                and after.frame[y-55:y-7,497:965].std()>8
                and not vision.same_feature(before.frame,after.frame,box))


def _stable(ctx,kind,*,initial=None,previous=None):
    """等待本页按钮或本次领取的回执。连续两帧结论相同时才跳过空页或结束旧凭据。"""
    dismissed=False
    last=None
    for view in _poll(ctx,"收件箱回执" if kind=="mail" else "漫游回执",initial=initial,
                      report_gaps=True,mail=kind=="mail"):
        if view is None:
            last=None
            continue
        page=view.page
        receipt=_receipt(ctx,view,previous,dismissed)
        if receipt is not None:
            dismissed=receipt
            last=None
            continue
        if not (page.daily() if kind=="daily" else page.mail()):
            last=None
            continue
        try:
            identity,button=_state(view.frame,kind,page)
        except _Fading:
            if kind=="mail":
                from devtools import feedback
                feedback.detail(ctx,"mail_bulk_gap")
            last=None
            continue
        if kind=="mail" and previous is not None and button is not None:
            # 已经发出一键领取，仍是可用状态就只等。灰色按钮或明确空箱也需要两次相同结果。
            last=None
            continue
        evidence=identity
        if previous is not None and kind=="daily":
            before,old=previous
            y=old[0]
            if button is not None and y in identity:
                # 同一位置出现新的领取项，需两次确认原条目已换掉。绝不只凭列表仍有可领项就补点。
                if not _changed_row(before,view,y,dismissed):
                    last=None
                    continue
                evidence=(identity,"换项",_name(view,y))
            else:
                changed=tuple(t.text for t in page.labels if abs(t.x-1544)<=58 and abs(t.y-y)<38
                              and t.text in ("已领取","前往","进行中","已完成"))
                if len(changed)==1:
                    evidence=(identity,changed[0])
                elif not changed:
                    # 列表滚动可能暂时把整行遮住。单靠两次缺字不能结清，必须见到本次发奖或积分增加。
                    left=rewards._numbers(before.frame,before.page)
                    right=rewards._numbers(view.frame,page)
                    if not dismissed and (left is None or right is None or right<=left):
                        last=None
                        continue
                    evidence=(identity,"已发奖" if dismissed else "积分增加",right)
                else:
                    raise RuntimeError("漫游原任务行出现多个状态，未继续领取")
        ctx.check()
        if last==evidence:
            if kind=="mail":
                from devtools import feedback
                feedback.detail(ctx,"mail_ready" if button else "mail_empty")
            return view,identity,button
        last=evidence


def _collect_views(ctx, kind, *, initial=None):
    """逐项领取，返回已核实的次数与最后一帧。任一次结果不明都不切到下一任务。"""
    count=0
    previous = None
    token = None
    # 漫游至多十条，邮件整批一次。最后一次只核对结果，不能再次领取。
    limit = 10 if kind == "daily" else 1
    for _ in range(limit+1):
        if previous is None and token is None:
            def prepare():
                """只重建第一笔领取前的导航证据，任何已登记或已点击的动作都不在菜单纠错范围。"""
                current=initial
                if current is None or current.frame is not ctx._frame:
                    current=_open_mail(ctx) if kind=="mail" else _activity_page(ctx,_start_view(ctx,kind))
                return _stable(ctx,kind,initial=current)
            view,identity,button=menu_recovery.route(ctx,prepare)
        else:
            view,identity,button=_stable(ctx,kind,previous=previous)
        # 只有可领按钮已变化，或附件按钮置灰才关闭本次领取记录。
        if token is not None:
            receipts.finish(ctx,token)
            token=None
        # 在首次读页和每笔任务分回执后更新显示，不等所有奖励领完。邮箱不读漫游数据。
        if kind=="daily" and vars(ctx).get("energy_session") is not None:
            _sync_daily(ctx,view,rewards.read(view.frame,view.page))
        if button is None:
            ctx.log(("城中漫游" if kind == "daily" else "雀鸟邮政") + " · " + identity)
            return count,view
        if count>=limit:
            raise RuntimeError("已达到本轮领取上限，没有重复点击")
        ctx.check()
        ctx.phase = "daily_claim" if kind == "daily" else "mail_claim"
        if kind=="daily":
            token=_claim_daily(ctx,view,identity,button)
        else:
            token=receipts.begin(ctx,kind)
            ctx.claim_attempted=True
            ctx._mail_read=(view.frame,view.page)
            try:
                ctx.click(button.x,button.y)
            finally:
                ctx._mail_read=None
        count+=1
        previous=(view,identity)
        initial = None
    raise RuntimeError("日常领取超过次数上限")


def _matches_reward(frame,base,identity,button):
    """用原任务标题区域或原足迹档位复核当前画面。换行、红点消失或变为前往均不能点击。"""
    if not vision.clear_frame(frame):
        return False
    # 实机局部标题和任务列同 DAILY_BOXES。中央及底栏保留完整的风险提示和已获得提示。
    page=_safe(vision.sections(frame,((60,15,268,127),(307,287,468,868),(1458,296,1632,773),
                                       (631,195,1290,808),(685,919,1228,1045))))
    if not page.daily():
        return False
    if isinstance(identity,rewards.Meter):
        current=rewards.read(frame,page)
        return current==identity and button.near(current.button())
    try:
        rows,now=_state(frame,"daily",page)
    except _Fading:
        return False
    # 同一条目的标题不能借用相邻行。只比较原行字形，不记录或对外显示任务名称。
    return (rows==identity and button.near(now)
            and vision.same_feature(base,frame,(497,button.y-55,965,button.y-7)))


def _daily_owner(ctx,epoch):
    """只有切回时复核原自动账号，避免把较早的任务行拿到另一账号上领取。"""
    if epoch==ctx.focus_epoch and not ctx.focus_pending.is_set():
        return
    from devtools import energy_clock
    session=vars(ctx).get("energy_session")
    owner=getattr(session,"key",None)
    if not owner or session.profile!=energy_clock.AUTO or session.verify_account(ctx)!=owner:
        raise RuntimeError("切回后没有核实漫游原账号，未领取")


def _claim_daily(ctx,view,identity,button):
    """仅登记一次免费领取。读号耗时较长时在登记前重建同一行的双帧证据，失败不生成新收据。"""
    from devtools import screen_guard
    topic="footprints" if isinstance(identity,rewards.Meter) else "daily"
    _daily_owner(ctx,view.epoch)
    epoch=ctx.focus_epoch
    sent=ctx.delivered
    if (view.frame is not ctx._frame or view.epoch!=epoch or ctx.frame_epoch!=epoch
            or time.monotonic()-ctx.last_frame>=screen_guard.MAX_AGE/2):
        if not vision.steady_value(ctx,lambda f:_matches_reward(f,view.frame,identity,button) or None):
            raise RuntimeError("漫游原行或档位多次复核仍未确认，未点击")
    ctx.check()
    if (ctx.focus_pending.is_set() or epoch!=ctx.focus_epoch or epoch!=ctx.frame_epoch
            or ctx.delivered!=sent or ctx.phase!="daily_claim"):
        raise RuntimeError("复核漫游行时焦点或步骤已变化，未登记领取")
    token=receipts.begin(ctx,topic)
    if not token or token not in ctx.ledger.pending():
        raise RuntimeError("漫游本次领取记录未核实，未点击")
    ctx.claim_attempted=True
    ctx._daily_row=(ctx._frame,identity,button,ctx.delivered,token,ctx.frame_epoch)
    try:
        ctx.click(button.x,button.y)
    finally:
        ctx._daily_row=None
    return token


def restore_reward(ctx,point):
    """仅在本次左键未发且原登记仍有效时补读原目标。不重开领取，不取另一条记录。"""
    proof=vars(ctx).get("_daily_row")
    if not proof:
        raise RuntimeError("未保留本轮漫游操作，未领取")
    base,identity,button,sent,token,epoch=proof
    if (ctx.phase!="daily_claim" or point!=(button.x,button.y) or sent!=ctx.delivered
            or token not in ctx.ledger.pending() or ctx._watch.held.active or ctx._committing):
        raise RuntimeError("漫游本次操作或记录已有变化，未重复点击")
    _daily_owner(ctx,epoch)
    epoch=ctx.focus_epoch
    if (not vision.steady_value(ctx,lambda f:_matches_reward(f,base,identity,button) or None)
            or ctx.focus_epoch!=epoch or ctx.delivered!=sent or token not in ctx.ledger.pending()):
        raise RuntimeError("未找回原漫游任务行或档位，未重复领取")
    ctx._daily_row=ctx._frame,identity,button,sent,token,epoch


def same_reward(ctx,frame,point):
    """临按只承认同次原位、未发送且仍在本次任务中的免费领取。"""
    proof=vars(ctx).get("_daily_row")
    return bool(proof and proof[0] is ctx._frame and point==(proof[2].x,proof[2].y)
                and proof[3]==ctx.delivered and proof[4] in ctx.ledger.pending()
                and proof[5]==ctx.frame_epoch==ctx.focus_epoch and not ctx.focus_pending.is_set()
                and _matches_reward(frame,*proof[:3]))


def _main(ctx, view):
    """仅从空闲城市或已打开的主菜单导航。保留成功帧供入口复核。"""
    if view.page.world():
        _navigate(ctx, view, "menu")
        view = _until(ctx, lambda page: page.main_menu(), "主菜单")
    if not _safe(view.page).main_menu():
        raise RuntimeError("请从空闲城市或主菜单启动日常任务")
    return view


def _meter(ctx,initial,previous):
    """核实两帧相同的足迹状态。领取后只关闭本次触发的单一发奖提示，并等待新对勾。"""
    last=None
    dismissed=False
    for view in _poll(ctx,"足迹进度和五档图标",initial=initial,report_gaps=True):
        if view is None:
            last=None
            continue
        page=view.page
        receipt=_receipt(ctx,view,previous,dismissed)
        if receipt is not None:
            dismissed=receipt
            last=None
            continue
        _safe(page)
        if page.mail() or page.world() or page.main_menu():
            raise RuntimeError("足迹页面已变化，没有继续领取")
        current=rewards.read(view.frame,page)
        ctx.check()
        if current is None:
            last=None
            continue
        if previous is not None:
            if current.score!=previous.score or not set(previous.opened)<=set(current.opened):
                # 弹窗落下时总分或某个旧勾可能只漏一帧。仅观察原页，连续矛盾就保留凭据并停止。
                # 纠正后也必须重新得到两帧有效读数，不能让冲突帧参与结清或下一档点击。
                if current==last:
                    raise RuntimeError("足迹总分或已领记录发生变化，未继续")
                last=current
                continue
            if previous.ready[0] not in current.opened:
                last=None
                continue
        if current==last:
            return view,current
        last=current


def _footprints(ctx,initial):
    """领取本次明确勾选的免费档位，返回新增对勾数和原页。首击可能由游戏一次发放多档。"""
    view,current=_meter(ctx,initial,None)
    _sync_daily(ctx,view,current,stable=True)
    before=len(current.opened)
    for _ in rewards.LEVELS:
        button=current.button()
        if not button:
            break
        # 只检查静态页名、分数及全部红点状态。图标本身有流动高光，不能简单比较整个图标亮度。
        if rewards._light(view.frame,button.y)!="ready":
            raise RuntimeError("足迹分数或图标已改变，未点击")
        ctx.check()
        ctx.log(f"漫游 {current.score} 分，核实第 {current.ready[0]} 分档亮灯")
        ctx.phase="daily_claim"
        token=_claim_daily(ctx,view,current,button)
        # 一旦按下就只读回执，在本段时限内补读缺帧，不能再点击原档位。
        view,current=_meter(ctx,None,current)
        receipts.finish(ctx,token)
        _sync_daily(ctx,view,current,stable=True)
    # 复用最后两帧已核对的画面。积分不足时也保留准确进度，不能凭没有红点报全部完成。
    return len(current.opened)-before,view,current


def _shortcut(ctx):
    """只发送一次已核实的 F2。返回打开的待办，或者两次确认仍停留的原页，绝不重复按键。"""
    from devtools import energy,repeat
    field.step(ctx,"todo")
    ctx.wait(.24)
    previous=None
    for candidate in _poll(ctx,"待办事项",report_gaps=True):
        if candidate is None:
            previous=None
            continue
        page=_safe(candidate.page)
        # F2 展开时三个页签会先于左上标题出现。不能把过渡中的页签当成需要再次切页的证据。
        if energy.agenda_title(page) or page.daily():
            return candidate
        origin=repeat._shortcut_origin(page)
        if origin and origin==previous:
            ctx.log("待办快捷键未打开页面，已核实原页")
            return candidate
        previous=origin


# 只给任务开始时的账号补读使用。待办顶层、空闲城市和主菜单都能接回正常的日常路线。
# 每个动作都有固定的到达页。只有实际读到目标页才记作已换页，不能因按过键就假定成功。
_ACCOUNT_TABS=frozenset(("城中漫游","历练","作战范式","希尔伯特旅馆","假想实验"))
_ACCOUNT_AFTER={"menu":("主菜单",),"agenda":_ACCOUNT_TABS,"training":("历练",),"roam":("城中漫游",),
                "daily_back":("城市","主菜单"),"agenda_back":("城市","主菜单"),"pass_back":("城市","主菜单")}
_ACCOUNT_MARK={"历练":"ac_training","城中漫游":"ac_roam","主菜单":"ac_menu","城市":"ac_city"}


def _account_idle(ctx):
    """核对任务控制器 ctx 的当前状态。只能在开局核号期间导航，不接手回执、持键或收费步骤。"""
    state=vars(ctx)
    return (state.get("_account_pages") is True and ctx.writable and ctx._watch and not ctx._watch.held.active
            and ctx.task_id in ("preflight","daily_plan","energy_read") and not ctx.claim_attempted
            and not ctx._committing and not state.get("_sent") and not state.get("_reconnecting")
            and all(state.get(key) is None for key in ("_payment","cost_token","_monthly","_brewing")))


def _account_view(ctx,frame):
    """用本轮控制器和当前整帧核实无弹窗的起点，返回固定页名和页面。未知页面不提供入口。"""
    from devtools import energy,passbook
    if (frame is None or frame is not ctx._frame or ctx.focus_epoch!=ctx.frame_epoch
            or ctx.focus_pending.is_set() or not _account_idle(ctx)):
        return None,None
    # 完整风险核验必须发生在点击前。只有待办旅馆卡片上的固定标签沿用原导航白名单。
    raw=vision.recognized(frame)
    if passbook.list_hint(raw,frame):
        # 纪事的白底角标有时只读清一帧。固定「等级购买」不能交给通用菜单判断。
        # 仅原行令页的安全返回判据可交给下一步，未核实、遮挡或存在发奖层均不按键。
        if passbook.returnable(raw,frame) and not vision.lesson_card(frame):
            return "行令",raw
        return None,None
    page=_safe(vision.clear_navigation(energy.navigation(raw)))
    if page.has("对话","挑战中","击败所有敌人","暂停中","正在战斗","领取奖励") or vision.lesson_card(frame):
        return None,None
    title=energy.agenda_title(page)
    if title in _ACCOUNT_TABS:
        return title,page
    if page.only(("待办事项",),(65,20,245,65)):
        # 左上标题已出现而子页还在淡入，禁止借用底下的城市场景按返回。
        return None,None
    if page.main_menu():
        return "主菜单",page
    if page.world() and not page.indoors():
        return "城市",page
    return None,None


def _account_route(title,visited):
    """按已核实页名 title 和本次访问记录 visited 选唯一下一步。相邻页均已试过才回城市或菜单。"""
    # 启动预检可能已发过 F2。在空闲城市只走主菜单，不重复快捷键，更不会在未知页面连按返回。
    if title=="行令":
        return "pass_back" if title not in visited else None
    if title=="城市":
        return "menu" if "主菜单" not in visited else None
    if title=="主菜单":
        return "agenda" if not visited.intersection(_ACCOUNT_TABS) else None
    if title!="历练" and "历练" not in visited:
        return "training"
    if title!="城中漫游" and "城中漫游" not in visited:
        return "roam"
    if "主菜单" not in visited and "城市" not in visited:
        return {"历练":"agenda_back","城中漫游":"daily_back"}.get(title)
    return None


def account_page(ctx,visited):
    """为本次读号最多切一次已核实的页面。更新 visited，返回是否可以在新页继续规划后续导航。"""
    from devtools import energy,feedback,passbook,screen_guard
    previous=None
    # 同组双帧相邻，组间渐进等待。跨焦点、动画或未按下的失效意图不能凑成连续证据。
    phase=ctx.phase
    for frame in vision.pairs(ctx):
        try:
            title,page=_account_view(ctx,frame)
        except vision.TimedOverlay:
            previous=None
            continue
        if not title:
            previous=None
            continue
        action=_account_route(title,visited)
        if not action:
            return False
        button=field.target(page,action,frame)
        if action=="training" and title=="城中漫游":
            button=energy.training_tab(frame,page)
        ctx.check()
        if (not button or frame is not ctx._frame or ctx.focus_epoch!=ctx.frame_epoch
                or ctx.focus_pending.is_set() or not _account_idle(ctx)):
            previous=None
            continue
        # 行录和纪事共用左上标题，翻页前后的两帧不能拼成同一次返回许可。
        tab=passbook.active(frame) if action=="pass_back" else None
        stamp=(title,action,ctx.focus_epoch,tab)
        if previous is None or previous[0]!=stamp or not previous[1].near(button):
            previous=stamp,button
            continue
        # 本帧仍须经过控制器的按下前检查。只发送菜单键、返回键或已核实的待办入口和页签。
        ctx.phase=action
        # 只给这一帧的这个非消费动作标记可撤销意图。看护仍要核实按下权限，不能因此绕过页面验证。
        ctx._account_move=(frame,action)
        try:
            if action in ("menu","daily_back","agenda_back","pass_back"):
                ctx.key("esc",.075)
            elif action=="training":
                ctx.click(*energy.TAB_POINT)
            else:
                ctx.click(button.x,button.y)
        except screen_guard.NavChanged:
            # 只有该异常能证明还没有按下。已发出或结果不清的按键绝不补发。
            ctx.phase=phase
            previous=None
            feedback.detail(ctx,"ac_move")
            continue
        finally:
            ctx._account_move=None
        visited.add(title)
        feedback.detail(ctx,"ac_sent")
        break
    else:
        return False

    # 切页动画期间保留先前见过的编号，只等实际页名，绝不拿旧帧或原页按钮再点一次。
    ctx.wait(.24)
    for frame in vision.samples(ctx,observe_only=True):
        try:
            arrived,_=_account_view(ctx,frame)
        except vision.TimedOverlay:
            continue
        ctx.check()
        if (arrived in _ACCOUNT_AFTER[action] and frame is ctx._frame and ctx.focus_epoch==ctx.frame_epoch
                and not ctx.focus_pending.is_set()):
            feedback.detail(ctx,_ACCOUNT_MARK.get(arrived,"ac_agenda"))
            ctx.log("已到"+arrived+"，正在重新核对账号")
            return True
    feedback.detail(ctx,"ac_transition")
    return False


def prepare_account_page(ctx,page):
    """消费计划在开局空闲城市先打开固定色底的待办，其他起点原位核对。此处不创建消费凭据。"""
    if not page.world() or page.indoors():
        return
    # 二阶领奖退出后仍站在沙漏旁，「开启历练」只是 F 键提示。此处只允许 F2，不会触发该交互。
    if (_safe(page).blocking_notice() or page.has("领取奖励","对话","击败所有敌人","挑战中")
            or vars(ctx).get("_payment") is not None or vars(ctx).get("cost_token") is not None):
        raise RuntimeError("开局存在其他交互，未打开待办")
    # 画面持续有光影会让账号数字与背景粘连。复用之后本来就要打开的页面，无需打开再退出。
    _shortcut(ctx)
    ctx.check()


def _activity_page(ctx,view):
    """从当前安全页进入城中漫游，返回首个可读页面，不触碰任务行或礼物。"""
    from devtools import energy
    if vars(ctx).get("task_id")=="daily_plan" and view.page.world() and not view.page.indoors():
        view=_shortcut(ctx)
    # F2 后当前标题有时早于页签和列表。只在仍处于城市或主菜单时走菜单，不重复打开待办。
    if not view.page.daily() and not field.target(view.page,"roam") and not energy.agenda_title(view.page):
        view = _main(ctx, view)
        _navigate(ctx, view, "agenda")
        view = _until(ctx, lambda p: p.daily() or field.target(p,"roam") or energy.agenda_title(p), "待办事项")
    if not view.page.daily() and not field.target(view.page,"roam") and energy.agenda_title(view.page)!="城中漫游":
        # 另一个待办页已打开，此时再按 Esc 会退回城市。仅等原位页签出现，后续仍由导航层核对落点。
        ctx.phase="roam"
        view=_until(ctx,lambda p:p.daily() or field.target(p,"roam") or energy.agenda_title(p)=="城中漫游","漫游页签")
    if not view.page.daily() and energy.agenda_title(view.page)=="城中漫游":
        return _until(ctx,lambda p:p.daily(),"城中漫游内容")
    if not view.page.daily():
        _navigate(ctx, view, "roam")
        view = _until(ctx, lambda p: p.daily(), "城中漫游")
    return view


def inspect_activity(ctx):
    """从当前任务 ctx 打开漫游，只返回连续两帧确认的开局读数，缺失时仍由收尾核实。"""
    view=menu_recovery.route(ctx,lambda:_activity_page(ctx,_start_view(ctx,"daily")))
    return _overview_meter(ctx,view.frame,first_page=_safe(view.page))


def sync_overview(ctx,frame,page,title):
    """单独更新时只浏览漫游。已在历练则须先确认漫游页签，无法定位时保留原精力读取流程。"""
    from devtools import energy
    if title!="城中漫游":
        # 首帧往往只有标题。限用原导航的三次观察，只在同一待办子页找到漫游页签才切换一次。
        for sample in vision.samples(ctx,initial=frame):
            if sample is None or ctx.frame_epoch!=ctx.focus_epoch or sample is not ctx._frame:
                continue
            current=page if sample is frame and page is not None else vision.recognized(sample)
            current=_safe(energy.navigation(current))
            heading=energy.agenda_title(current)
            if heading=="城中漫游":
                frame=sample
                break
            if heading==title and field.target(current,"roam"):
                _navigate(ctx,_View(sample,current),"roam")
                frame=None
                break
        else:
            ctx.log("未读清城中漫游页签，本次只更新精力")
            # 已换帧时让上层重新取得当前历练标题，不能凭最早那张图宣布已到达。
            return frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch
    ctx.phase="roam"
    meter=_overview_meter(ctx,frame)
    ctx.log("更新漫游 · "+meter.describe() if meter is not None else "未读清本次活跃和足迹，保留已有记录")
    return True


def _overview_meter(ctx,frame,*,first_page=None):
    """在任务 ctx 内复核漫游首帧 frame 和可选的开局页 first_page，返回稳定的活跃与五档读数或空值。"""
    from devtools import energy
    def current(sample):
        """检查样本 sample 是否仍是本轮前台区间的最新画面，切窗或换帧时返回假。"""
        return (sample is not None and sample is ctx._frame and epoch==ctx.focus_epoch==ctx.frame_epoch
                and not ctx.focus_pending.is_set())

    # 双帧相邻，跨组渐进等待。任何漏字或切窗都撤销原组，不能用失效的活跃读数更新进度。
    last=previous=None
    epoch=ctx.focus_epoch
    for sample in vision.pairs(ctx,initial=frame):
        if not current(sample):
            # 黑帧、失焦和切回均隔断计数，不能用切窗前的进度补齐新画面。
            epoch=ctx.focus_epoch
            last=previous=None
            continue
        if not vision.clear_frame(sample):
            last=previous=None
            continue
        local=first_page if sample is frame and first_page is not None else vision.fixed_page(sample,DAILY_BOXES)
        if first_page is None and not local.daily():
            # 主动更新可能还在旅馆页。开局已到达漫游，此时只补读标题、分数和按钮小块。
            local=energy.navigation(vision.recognized(sample))
        if energy.agenda_title(_safe(local))!="城中漫游" or not local.daily():
            last=previous=None
            continue
        meter=rewards.read(sample,local)
        ctx.check()
        # 读字期间也可能切回游戏。第二帧必须仍是当前前台的新画面，不能将同一张图计两次。
        if not current(sample) or last is not None and sample is last.frame:
            epoch=ctx.focus_epoch
            last=previous=None
            continue
        last=_View(sample,local)
        if meter is not None and meter==previous:
            _sync_daily(ctx,last,meter,stable=True)
            return meter if current(sample) else None
        previous=meter
    # 分数或档位不稳时只同步能独立读清的任务行，不能把最后一张单帧当成收尾的比较基准。
    if last is not None and current(last.frame):
        _sync_daily(ctx,last,None)
    return None


def _open_mail(ctx,initial=None):
    """从当前已确认页或重新核实的菜单进入收件箱。确认收件箱后立即返回，不点领取。"""
    view=initial if initial and initial.frame is ctx._frame else _start_view(ctx,"mail")
    if view.page.mail():
        return view
    view=_main(ctx,view)
    _navigate(ctx,view,"postal")
    ctx.phase="mail_open"
    return _until(ctx,lambda p:p.mail(),"雀鸟邮政")


def run(ctx, kind, *, footprints=False):
    """按用户选择领取漫游、邮件或两者。完成漫游回读后才允许进入邮箱。"""
    if (kind not in ("chores", "daily", "mail") or type(footprints) is not bool
            or footprints and kind=="mail"):
        raise ValueError("未知日常任务")
    view=None
    summary = []
    if kind in ("chores", "daily"):
        # 每轮从空回执开始。未勾选、停止或读数不明时不能沿用上轮的五勾。
        ctx.activity_result=None
        view=menu_recovery.route(ctx,lambda:_activity_page(ctx,_start_view(ctx,kind)))
        count, view = _collect_views(ctx, "daily", initial=view)
        summary.append(f"漫游 {count} 次")
        ctx.log(f"文字任务领取 {count} 次，一次可能同时完成多项")
        if footprints:
            added,view,current=_footprints(ctx,view)
            ctx.activity_result=current
            summary.append(f"足迹 {added} 档")
            summary.append(current.describe())
            ctx.log(f"新增 {added} 档对勾 · "+current.describe())
        else:
            ctx.log("未勾选足迹档位，不点左侧礼物")
        if kind == "chores":
            _navigate(ctx, view, "daily_back")
            view = _until(ctx, lambda p: p.main_menu() or p.world(), "退出待办事项")
    if kind in ("chores", "mail"):
        view=menu_recovery.route(ctx,lambda:_open_mail(ctx,view))
        count, view = _collect_views(ctx, "mail", initial=view)
        summary.append(f"邮件 {count} 次")
    return " · ".join(summary) + "，未操作副本与精力"
