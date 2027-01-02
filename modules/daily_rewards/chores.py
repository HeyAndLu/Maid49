"""串联城中漫游与雀鸟邮政。只领取已完成任务的足迹和已启用的邮箱附件。"""
from modules.daily_rewards.click_result import (ClaimScope, cancel_point, checking, claim_click, exhausted_read,
                                               missed, observed_step, relocate, retry_claim)
from modules.recovery import clicks, incidents, retrying
from dataclasses import dataclass, replace
import re
import time

import cv2
import numpy as np

from modules.daily_rewards import routine
from modules.control.vision import position, vision
from modules.daily_rewards import locate
from modules.session.navigation import field
from modules.daily_rewards import footprints as rewards
from modules.management.resources import receipts
from modules.recovery import menu_recovery


@dataclass(frozen=True)
class _View:
    """绑定同一帧的像素和文字，只保留在当前日常任务中，不记录邮件正文。"""
    frame: np.ndarray
    page: vision.Page
    epoch: int | None = None
    game: object | None = None
    deadline: float | None = None
    gift_checked: bool = False

    def current(self,ctx):
        """识别耗时跨越焦点或换帧时，作废本组，不能用旧结果结清回执。"""
        return (self.epoch==ctx.focus_epoch==ctx.frame_epoch and self.frame is ctx._frame
                and not ctx.focus_pending.is_set())


# 相邻样本只确认同一状态。初读未通过才调用公共延迟，仍受原阶段时限限制。
POLL=.025
TIMEOUT=30.

# 与 Page.local_mail、_same_mail_claim 共用原区。固定取样框只做快读。
MAIL_TITLE=(80,30,210,100)
MAIL_COUNT=(1480,35,1735,96)
MAIL_BULK=(321,958,436,1014)
MAIL_DELETE=(65,934,251,1028)


class _Fading(RuntimeError):
    """仅用于日常按钮处于淡入淡出时通知上层再看一帧，不能用来吞掉失焦或风险提示。"""


def enabled(frame, button):
    """检查文字周围是否同时存在亮底与暗笔画，排除灰色、空白和加载中的按钮。"""
    x, y = button.x, button.y
    if button.text == "领取全部":
        return mail_state(frame,button) == "active"
    # 国服漫游两行“领取”实测白底占比约 55% 和 62%，未完成的“前往”均为 0。
    if not 41<=x<1879 or not 16<=y<1064:
        return False
    tile = frame[y-16:y+17, x-41:x+42].mean(axis=2)
    return (tile.shape == (33, 83) and (tile > 185).mean() >= .38 and
            .025 <= (tile < 110).mean() <= .40 and tile.std() >= 35)


def mail_state(frame,button=None):
    """读第二个按钮的金底黑字、黑底灰字或黑底亮字，不读信件内容。"""
    # 灰色领取全部实测背景 34、文字峰值 119，已启用的相邻黑底按钮文字峰值为 245。
    # 相邻的删除按钮只用于标定，任何执行目标都必须是领取全部。
    if button is None:
        button=vision.local_label(frame,("领取全部",),MAIL_BULK)
    if (not button or button.text!="领取全部" or not button.bounds
            or not position.inside(button.x,button.y,MAIL_BULK)):
        return "unknown"
    # 原 99×33 亮暗笔画样本相对实测字心取，不借相邻单封邮件或删除键。
    tile=locate.around(frame,button.x,button.y,(-49,-16,50,17))
    if tile is None:
        return "unknown"
    tile=tile.mean(axis=2)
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
    old=original[0]
    if (len(original)==1 and not vision.literal_score(name,old.confidence)
            and position.inside(old.x,old.y,box) and old.same_detection(word)):
        # 只补同一格内同文的分数。保留整页测得的中心，不能拿固定裁框的中心判漂移或替换真实位置。
        confirmed=replace(old,confidence=word.confidence)
        return vision.Page(tuple(confirmed if t is old else t for t in page.labels))
    return page


class _MailChanging(vision.TimedOverlay):
    """只能等待的邮箱残帧。没有页面、点击、退出或结清资格。"""

    def __init__(self,code):
        super().__init__("邮箱页眉或批量按钮未读全，等待原页")
        self.code=code


def mail_hint(page):
    """只决定是否值得补读，不能直接用来授权输入。四个框与下面 MAIL_HEADER 相同。"""
    return any((t.text=="邮件" and position.inside(t.x,t.y,(80,30,210,100)))
               or ("邮件数" in t.text and position.inside(t.x,t.y,(1480,35,1735,96)))
               or (t.text in ("领取全部","删除已读") and position.inside(t.x,t.y,(65,934,460,1028)))
               for t in page.labels)


def _mail_subjects(frame,page,button=None):
    """以本帧收件箱左栏批量键定位标题列。只有完整页的实际标题才可排除，绝不按兑换二字放行。"""
    if not page.has("兑换") or not page.local_mail():
        return ()
    button=button or locate.one(page,frame,("领取全部",),MAIL_BULK)
    if not button or not button.bounds or not position.inside(button.x,button.y,MAIL_BULK):
        return ()
    dx,dy=button.x-380,button.y-984
    result=[]
    for label in page.labels:
        if (not label.bounds or "兑换" not in label.text or not 145<=label.x-dx<420
                or not 135<=label.y-dy<=925 or label.bounds[2]>505+dx
                or any(s in label.text for s in ("确认","取消","是否","登录","验证","购买","支付","充值",
                    "立即兑换","确定","消耗","删除","输入","错误","补充","花费","价格","扣除","￥","¥"))):
            continue
        # 裸短词还须有同一标题行的相邻文字。孤立按钮、正文及中央弹窗保留给通用风控。
        if label.text=="兑换" and not any(
                t is not label and t.bounds and vision.PAGE_SCORE<t.confidence<=1 and 145<=t.x-dx<420
                and t.bounds[1]<=label.y<t.bounds[3] and len(t.text)>=2 for t in page.labels):
            continue
        result.append(label)
    return tuple(result)


def _survey_body(frame,page):
    """问卷正文会含“是否”。只认完整实测收件箱中的长句，保留任何短按钮、独立询问及风险词。"""
    if not page.local_mail() or not page.has("问卷"):
        return page
    bulk=locate.one(page,frame,("领取全部",),MAIL_BULK)
    delete=locate.one(page,frame,("删除已读",),MAIL_DELETE)
    counts=[t for t in page.labels if t.bounds and t.confidence>=.65 and position.inside(t.x,t.y,MAIL_COUNT)
            and re.fullmatch(r"邮件数[:：][0-9]{1,4}/1000",t.text)]
    if not (bulk and delete and bulk.bounds and delete.bounds and delete.bounds[2]<=bulk.bounds[0]
            and len(counts)==1 and position.inside(bulk.x,bulk.y,MAIL_BULK)):
        return page
    lines=[t for t in page.labels if t.bounds and vision.PAGE_SCORE<t.confidence<=1 and "问卷" in t.text
           and position.inside(t.x,t.y,(505,125,1765,855)) and len(t.text)>14
           and position.near(t.bounds[0],t.y,654,t.y)
           and not t.text.startswith(("是否","请确认","确认","提示","注意","请问"))
           and not any(word in t.text for word in ("删除","消耗","兑换","购买","支付","充值","确认","确定","取消",
                   "选择","价格","付费","费用","补充","抽取","放弃","领取","错误","登录","验证","异常","同意",
                   "下载","跳转","断开","维护","公告","提示","重试","背包","连接","使用","更新","￥","¥"))]
    return page.without_controls(*lines) if lines else page


def mail_page(frame,page=None,*,header=None,expected=False,ctx=None):
    """同帧核实标题、容量和批量按钮。仅在收件箱内区分左侧标题与真实操作，缺字帧只允许等待。"""
    deleted=("删除已读",)
    box=MAIL_DELETE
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
    # 正文和底栏可能不同步。版本检查先合入同帧已有页眉，不能把缺一个按钮当成更新提示。
    for name,region in (("邮件",MAIL_TITLE),("领取全部",MAIL_BULK),(deleted[0],box)):
        page=_fixed_text(page,header,name,region)
    if page.has("更新") and not page._mail_story() and header._mail_story():
        # 只有固定框认到邮件数时，该线索只可辨别正文。保留原帧的其它风险，未齐页交回已有补读。
        vision.Page(page.labels+header.labels).check_update()
        raise _MailChanging("mail_header_gap")
    page.check_update()
    if (ctx is not None and ctx.phase=="mail_claim" and vars(ctx).get("_missed_target") is not None
            and page.has("已获得","点击空白")):
        from modules.control.evidence import NavChanged
        raise NavChanged("刚收到邮件奖励，撤销补点，交回原领取流程")
    limits=[t for t in page.labels if "邮件数" in t.text and position.inside(t.x,t.y,MAIL_COUNT)]
    if len(limits)==2:
        # 宽区看护也会读入容量。只合并同一固定框和实测行的全半角冒号差异，数字冲突仍否决。
        measured=[t for t in limits if t.bounds and t.confidence>=.65]
        probes=[t for t in limits if t.sample==MAIL_HEADER[1]]
        if (len(measured)==len(probes)==1
                and re.fullmatch(r"邮件数[:：][0-9]{1,4}/1000",measured[0].text)
                and measured[0].text.replace("：",":")==probes[0].text.replace("：",":")
                and measured[0].same_detection(replace(probes[0],text=measured[0].text))):
            page=vision.Page(tuple(t for t in page.labels if t is not probes[0]))
            limits=measured
    if len(limits)>1:
        raise _MailChanging("mail_header_gap")
    # 页眉小框与实测行可能分别输出全角、半角冒号。仅归一这个标点，完整数量和上限逐字一致。
    # 独立搜索只认唯一有实测边界的容量栏，不取右侧图标，数字矛盾时禁止挑一个继续。
    if (limits and not limits[0].bounds and limits[0].confidence>=.65
            and re.fullmatch(r"邮件数[:：][0-9]{1,4}/1000",limits[0].text)):
        rows=[t for t in vision.measured_labels(frame,MAIL_COUNT)
              if t.bounds and re.fullmatch(r"邮件数[:：][0-9]{1,4}/[0-9]{1,4}",t.text)]
        if len(rows)>1 or rows and rows[0].text.replace("：",":")!=limits[0].text.replace("：",":"):
            raise _MailChanging("mail_header_gap")
        if rows and rows[0].confidence>=.65:
            page=vision.Page(tuple(rows[0] if t is limits[0] else t for t in page.labels))
            limits=rows
    if (not limits or not limits[0].bounds or limits[0].confidence<.65
            or not re.search(r"邮件数[:：][0-9]{1,4}/1000$",limits[0].text)):
        # 容量可由一位变四位。无法完整读到分子和分母时，只接受同一栏独立宽框的相同值。
        pattern=r"邮件数[:：][0-9]{1,4}/[0-9]{1,4}"
        hit=None
        value=vision.local_value(frame,(MAIL_HEADER[1],(1480,35,1750,96),(1470,32,1760,99)),
                                 pattern,min_score=.65,require_bounds=True)
        if value and value.endswith("/1000"):
            before=re.findall(r"[0-9]+",limits[0].text) if limits else []
            if (before and re.fullmatch(pattern,limits[0].text)
                    and before!=re.findall(r"[0-9]+",value)):
                raise _MailChanging("mail_header_gap")
            # local_value 规范化冒号，实测标签仍可能是全角。两个写法共用唯一性检查，数字不变。
            hit=vision.local_label(frame,(value,value.replace(":","：")),MAIL_COUNT)
            if hit:
                page=vision.Page(tuple(t for t in page.labels if t not in limits)+(hit,))
        if limits and not hit:
            raise _MailChanging("mail_header_gap")
    if not (mail_hint(page) or mail_hint(header) or expected and page.has("兑换")):
        return page
    # 在整页风控前区分左栏的信件标题。仅有标题、遮挡或残页绝不能授权领取或按 Esc。
    subjects=_mail_subjects(frame,page)
    if subjects:
        if ctx is not None:
            from modules.management.orchestration import feedback
            feedback.detail(ctx,"mail_subject")
        page=page.without_controls(*subjects)
    elif (expected and not page.local_mail() and page.has("兑换") and not page.blocking_notice()
          and all(t.bounds and position.inside(t.x,t.y,(145,135,419,925))
                  for t in page.labels if "兑换" in t.text)):
        # 列表先滑入且页眉未齐时没有输入资格。保留其他任何收费、身份风险。
        # 同行其它交易词照常参与检查，不能因一个主题词抹掉整行。
        vision.Page(tuple(replace(t,text=t.text.replace("兑换","")) for t in page.labels)).safe()
        raise _MailChanging("mail_header_gap")
    # 先核查所有收费和身份风险，再区分实测的长问卷正文和中央弹窗。
    page=_survey_body(frame,page.safe())
    if page.blocking_notice() or page.has("确认删除","是否删除","确定删除","一键删除","点击空白区域关闭"):
        raise vision.ResourcePrompt("收件箱出现确认弹窗，未点击或退出")
    vision.require_frame(frame)
    if not page.local_mail() and mail_hint(page):
        # 只补当前邮件版式真实页眉与批量按钮，无法定位时仍交原等待器。
        for word,region in (("邮件",MAIL_TITLE),("领取全部",MAIL_BULK)):
            if not any(t.text==word and position.inside(t.x,t.y,region) for t in page.labels):
                hit=vision.local_label(frame,(word,),region)
                if hit:
                    page=vision.Page((*page.labels,hit))
    if not page.local_mail():
        if page.mail():
            return page
        code="mail_bulk_gap" if not page.only(("领取全部",),MAIL_BULK) else "mail_header_gap"
        raise _MailChanging(code)
    # local_mail 只按“邮件”字样提示版式。低分原字先补当前标题，不把实际批量按钮按页名处理。
    if not page.exact(("邮件",),MAIL_TITLE):
        if not locate.caption(page,("邮件",),MAIL_TITLE,frame=frame):
            raise _MailChanging("mail_header_gap")
    # 信件列表和正文不能单靠“是否/确认”构成弹窗。保留中央操作区、所有短按钮、
    # 标题底栏和跨区域的系统提示。问卷、正文、删除与单封操作均不会成为目标。
    kept=[]
    capacity=next((t for t in page.labels if position.inside(t.x,t.y,MAIL_COUNT)
                   and re.search(r"邮件数[:：][0-9]{1,4}/1000$",t.text)),None)
    for t in page.labels:
        # 容量标题可随页眉下移到正文带。仅保留本帧已核实的这一项。
        if t is capacity:
            kept.append(t)
            continue
        # 右侧单封邮件的固定删除键与左下角删除已读均不操作，遮挡、删除询问仍交给弹窗保护。
        if t.text=="删除" and position.inside(t.x,t.y,(1455,858,1880,1040)):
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
            or any("删除" in t.text and not (page.local_mail() and t.text=="删除已读"
                   and position.inside(t.x,t.y,(65,934,251,1028))) for t in page.labels)):
        raise RuntimeError("存在未处理的日常提示，已停止")
    return page


# 1080p 漫游任务前三行的领取中心，第四行在底栏后面，不向看不见的位置点击。
DAILY_ROWS=(366,534,702)
# 漫游整页只读一次，缺字时单独补该行，不能再拼入同一标题的右半截。
TASK_COLUMN=(305,195,1290,872)
ROW_WORDS=("领取","领取足迹","可领取","已领取","前往","进行中","已完成")
# 邮箱淡入时先出现信件列表，页眉和领取全部随后才完整。此处只确认三个位置已出现，不授予领取权限。
MAIL_HEADER=((103,47,171,85),(1507,40,1734,86),(325,959,440,1008),(96,960,212,1009))
# 标题、容量和左下两个批量按钮已逐框取字。警告区覆盖通用弹窗及操作行，不从邮件主题推断消费。
# 合并扩展后重叠的中央与底部区域，左上单独补齐。不能让上条警告框在容量数字中间截断。
MAIL_WARNINGS=(position.expand((402,125,1878,933)),position.expand((238,15,402,125)))
# 沿用 _name 与 _row 的标题、进度区域。小框只作显示补读，不能给领取按钮提供依据。
USAGE_BOXES=tuple(box for y in DAILY_ROWS for box in ((492,y-59,965,y-5),(492,y+15,965,y+67)))


def _progress_page(view):
    """同帧只重识别一次任务列，整页已有的标题不能和窄框重复计数。"""
    extra=vision.sections(view.frame,(vision.text_area(routine.USAGE_AREA),))
    base=tuple(t for t in view.page.labels if not position.inside(t.x,t.y,routine.USAGE_AREA))
    # 扩出的笔画留白不再带入页签等已有旁证，避免同帧标题被重复计数。
    return vision.Page(base+tuple(t for t in extra.labels if position.inside(t.x,t.y,routine.USAGE_AREA)))


def _sync_daily(ctx,view,meter,*,stable=False,overview=False):
    """只回写同帧确认的状态。展示用消耗进度不触发换帧，不参与足迹到账和余额核对。"""
    session=vars(ctx).get("energy_session")
    if session is None or not view.page.daily():
        return view
    progress=None
    # 还有本轮可领奖励时，后继页会给出新读数。只在收尾或单独更新时补任务列。
    if overview or not stable or meter is None or not meter.ready:
        title=routine.progress_title(view.page,view.frame)
        clipped=routine.progress_clipped(view.page,title)
        if title and not clipped:
            progress=routine.energy_progress(view.page,view.frame,title=title)
        if progress is None and not clipped:
            page=_progress_page(view)
            found=routine.progress_title(page,view.frame)
            clipped=routine.progress_clipped(page,found or title)
            if found and not clipped:
                progress=routine.energy_progress(page,view.frame,title=found)
            if progress is None and (found or title) and not clipped:
                incidents.signal(ctx,"read",frame=view.frame)
    if view.frame is ctx._frame and (meter is not None or progress is not None):
        session.activity(ctx,meter,progress,confirmed=stable and meter is not None,source=view.frame)
    return view


# 取自 Page.obtained 的标题和底部单行关闭提示中心。只接受原文，不推断奖品或数量。
GIFT_BOXES=((890,204,1030,270),(814,954,1106,1018))


def _gift_source(ctx,scope):
    """只允许本次已送达的免费原票解释透明背景。当前步骤不能有另一笔在途输入。"""
    if not ctx or not scope or not scope.ticket or not scope.same_run(ctx):
        return False
    original=scope.gift_source
    last=vars(ctx).get("_last_click")
    pending=ctx.ledger.pending()
    if (not original or not original.restricted or not original.attempted or not original.sent_at
            or original.uncertain or original.task!=ctx.task_id or not ctx.claim_attempted
            or len(pending)!=1 or pending[0] is not scope.ticket
            or not ctx.same_window_after_shift(original.game,original.epoch)):
        return False
    if ctx.delivered==original.before+1:
        return ((last is original and ctx.phase==original.phase)
                or (ctx.phase=="dismiss" and vars(ctx).get("_daily_gift") is scope
                    and (last is original or clicks.daily_relocation(ctx))))
    closed=scope.gift_close
    if (not closed or closed.phase!="dismiss" or not closed.sent_at or closed.uncertain
            or closed.before!=original.before+1+closed.retries or ctx.delivered!=closed.before+1):
        return False
    # 关闭补点也只能解释这张原票的透明背景，不产生领取许可。
    return bool(last is closed or (last and last.retry_of is closed and ctx.phase=="dismiss"
                and vars(ctx).get("_daily_gift") is scope and clicks.missed_retry(ctx,last)))


def _mail_identity(page,button):
    """只保留批量入口、邮箱版式和容量，不保存主题、正文或单封附件。"""
    limits=[match[0].replace("：",":") for m in page.labels if position.inside(m.x,m.y,MAIL_COUNT)
            and (match:=re.search(r"邮件数[:：][0-9]{1,4}/1000$",m.text))]
    return page.local_mail(),button.text,tuple(limits)


def _mail_background(frame,page,scope):
    """完整发奖层下只排除原邮箱的灰色批量领取和左侧唯一删除已读。"""
    if not scope.mail_source[0] or page.has("是否","确认","取消","确定","一键删除","删除确认"):
        return page
    deleted=[m for m in page.labels if "删除" in m.text]
    if len(deleted)>1 or not page.local_mail():
        return page
    if any(m.text=="领取全部" and not position.inside(m.x,m.y,MAIL_BULK) for m in page.labels):
        return page
    button=locate.one(page,frame,("领取全部",),MAIL_BULK)
    if (not button or not button.bounds or not position.inside(button.x,button.y,MAIL_BULK)
            or _mail_identity(page,button)!=scope.mail_source or len(scope.mail_source[2])!=1
            or mail_state(frame,button)!="disabled"):
        return page
    if deleted:
        item=deleted[0]
        if (not scope.mail_delete or item.text!="删除已读" or not item.bounds or item.confidence<.65
                or not position.inside(item.x,item.y,(65,934,251,1028)) or item.bounds[2]>button.bounds[0]):
            return page
    return page.without_controls(button,*deleted,*_mail_subjects(frame,page,button))


def gift_title(frame,page,*,local=None,ctx=None,scope=None):
    """用同帧小框补齐遗漏的唯一标题或关闭文字。所有冲突、背景操作和重复按钮仍保留。"""
    for title,box in zip(("已获得","点击空白区域关闭"),GIFT_BOXES):
        labels=[t for t in page.labels if t.text==title]
        if len(labels)>1:
            return page
        if labels and labels[0].bounds and labels[0].confidence>=.65:
            continue
        hit=vision.local_label(frame,(title,),box)
        if hit and (not labels or hit.same_detection(labels[0])):
            page=vision.Page(tuple(t for t in page.labels if t not in labels)+(hit,))
    scope=scope or (vars(ctx).get("_daily_gift") if ctx is not None else None)
    if (scope and scope.ticket and scope.ticket.name=="mail" and page.has("问卷")
            and _gift_source(ctx,scope) and _complete_gift(page)):
        page=_survey_body(frame,page)
    if page.has("领取","删除","累计消耗150点精力") and not page.blocking_notice() and _gift_source(ctx,scope):
        if scope.ticket.name=="mail" and scope.issued.phase=="mail_claim":
            if _complete_gift(page):
                page=_mail_background(frame,page,scope)
            # 灰色批量键尚未读齐时，已知的左栏残影只可等待，不能据此豁免删除或直接关闭。
            # 初次识别和看护临按共用这一分支。额外选择、付款或删除询问仍由安全层阻断。
            deletes=[t for t in page.labels if "删除" in t.text]
            if (scope.mail_delete and page.has("已获得","点击空白区域关闭") and len(deletes)==1
                    and deletes[0].text=="删除已读" and position.inside(deletes[0].x,deletes[0].y,(65,934,251,1028))
                    and not page.safe().has("放弃","是否","确认","取消","确定","选择奖励","消耗","支付","扣除",
                                             "花费","付费","￥","¥","进入历练","重新挑战")):
                raise _MailChanging("mail_bulk_gap")
        elif not _complete_gift(page):
            return page
        elif scope.ticket.name=="stages" and scope.issued.phase=="stage_claim":
            from modules.daily_rewards import stages
            page=stages.gift_background(page,scope.stage_identity,frame=frame,ready=scope.stage_ready)
        elif (scope.ticket.name in ("daily","footprints") and scope.issued.phase=="daily_claim"
                and page.exact(("待办事项",),(65,20,245,65)) and page.exact(("城中漫游",),(65,66,245,125))):
            states=[m for m in page.labels if m.text in ROW_WORDS and m.bounds and _row_readable(m)
                    and any(position.near(m.x,m.y,1544,slot) for slot in DAILY_ROWS)]
            assigned=locate.series(states,[(1544,y) for y in DAILY_ROWS])
            if assigned:
                # 只认已发本票的原任务列。相邻未领行必须保留原题、原状态和唯一归属，不能删掉新弹窗按钮。
                passive=[m for m in states if m.text=="已领取"]
                if scope.ticket.name=="daily" and any(m.text in ROW_WORDS[:3] for m in states):
                    marks={DAILY_ROWS[i]:m for i,m in assigned.items()}
                    try:
                        rows=_task_rows(frame,page,marks)
                    except _Fading:
                        return page
                    # 领奖后列表可重排。_task_rows 已核本帧唯一标题与实测行，只匹配原票的其他任务。
                    # 不排除刚领的任务、新来的任务、状态变化或同名歧义项。
                    passive.extend(marks[slot] for slot,name,status in rows.ready
                                   if any((name,status)==row[1:] for row in scope.other_rows))
                title=routine.progress_title(page)
                if title and title.bounds and any(0<m.y-title.y<84 for m in states):
                    passive.append(title)
                page=page.without_controls(*passive)
    return page


def _complete_gift(page):
    """必须分别见到唯一实测标题和底部关闭提示，第二枚相同按钮也不能豁免。"""
    for title,box in zip(("已获得","点击空白区域关闭"),GIFT_BOXES):
        hits=[t for t in page.labels if t.text==title]
        if (len(hits)!=1 or hits[0].confidence<.65 or not hits[0].bounds
                or not position.inside(hits[0].x,hits[0].y,box)):
            return False
        if title=="点击空白区域关闭":
            # 先在原帧核实实际关闭点，不能靠移除背景文字把遮住的领取按钮变成空白。
            point=hits[0].x,hits[0].y
            if any(t is not hits[0] and t.bounds and locate.covers(t,point) for t in page.labels):
                return False
    return True


def _read(frame,*,agenda=False):
    """读同一帧的菜单。仅在前往漫游时沿用待办导航的旅馆卡片判定，返回已排除风险的页面。"""
    page=vision.recognized(frame)
    if agenda:
        from modules.management.energy import energy
        # F2 可能恢复上次的旅馆页。只过滤待办标题、房名和两个页签齐全时卡片上的固定积分说明。
        page=energy.navigation(page)
    return mail_page(frame,page).safe()


_PASSIVE_STATES=("前往","进行中","已完成")


def _row_readable(mark):
    """仅非领取的导航与进度提示使用页面阈值。可领按钮和已领取终态保留原校验。"""
    if mark.text in _PASSIVE_STATES:
        return vision.PAGE_SCORE<mark.confidence<=1
    return .65<=mark.confidence<=1


def _row_marks(frame,page):
    """用实测状态列与行序解出原三行。行距 168 小于两倍偏移范围，归属不唯一时不能选最近行。"""
    def measured(source):
        return [t for t in source.labels if t.text in ROW_WORDS and t.bounds
                and any(position.near(t.x,t.y,1544,y) for y in DAILY_ROWS)]
    hits=measured(page)
    if len(hits)<len(DAILY_ROWS):
        local=vision.sections(frame,(position.expand((1458,296,1632,773)),))
        for hit in measured(local):
            if not any(t.same_detection(hit) for t in hits):
                hits.append(hit)
    if len(hits)<len(DAILY_ROWS):
        # 局部漏掉一行时补查亮底。只有图形但没有唯一完整文字时不能宣布空行，也不借下一行。
        l,t,r,b=position.expand((1458,296,1632,773))
        light=np.uint8(frame[t:b,l:r].mean(axis=2)>185)
        for a,c,w,h,n in cv2.connectedComponentsWithStats(light)[2][1:]:
            if w<60 or h<24 or n<.38*83*33:
                continue
            x,y=int(l+a+w//2),int(t+c+h//2)
            if (any(position.near(x,y,1544,base) for base in DAILY_ROWS)
                    and not any(l+a<=m.x<l+a+w and t+c<=m.y<t+c+h for m in hits)
                    and enabled(frame,vision.Label("领取",x,y))):
                raise _Fading("漫游出现未能核实原文的亮色按钮")
    assigned=locate.series(hits,[(1544,y) for y in DAILY_ROWS])
    if not assigned:
        raise _Fading("漫游行的归属不唯一，等待列表稳定")
    result={}
    for index,mark in assigned.items():
        if not _row_readable(mark):
            l,t,r,b=mark.bounds
            if l<=8 or t<=8 or r+8>=1920 or b+8>=1080:
                raise _Fading("任务按钮文字不完整")
            # 首行“领取”实测同一字框外留 4 像素只有 0.58，外留 1、2、5、8 像素均超过 0.65。
            # 只复读这枚实测按钮，至少两个独立取景同字达标，任何清晰的异文或其他状态均否决。
            confirm=locate.confirm_caption if mark.text in _PASSIVE_STATES else vision.confirm_word
            mark=confirm(frame,mark,alternatives=ROW_WORDS)
            if mark is None:
                raise _Fading("任务按钮弱读与当前行不符")
        result[DAILY_ROWS[index]]=mark
    return result


def _state(frame, kind, page=None, *, need_titles=True):
    """按当前页和实测按钮决定领取。旧行号只作身份，不能作为落点。"""
    page=_safe(_read(frame) if page is None else page)
    if kind not in ("daily","mail"):
        raise ValueError("未知领取任务")
    if kind=="daily":
        if not page.daily():
            raise _Fading("漫游列表加载中")
        marks=_row_marks(frame,page)
        rows=[]
        for slot,mark in marks.items():
            if mark.text in ROW_WORDS[:3]:
                if not enabled(frame,mark):
                    raise _Fading("漫游领取按钮尚未亮起")
                rows.append(slot)
        # 首次空页只需核实三行实际状态。领后即使已无可领项也要追原题，不能省略。
        tasks=(_task_rows(frame,page,marks) if rows or need_titles else
               _Tasks(tuple((slot,"",mark.text) for slot,mark in marks.items())))
        return tasks,marks[rows[0]] if rows else None
    elif page.local_mail():
        button=locate.one(page,frame,("领取全部",),MAIL_BULK)
        if not button or not position.inside(button.x,button.y,MAIL_BULK):
            raise _Fading("收件箱实际批量按钮尚未读清")
        if any(t.text in ("删除已读","删除") and locate.covers(t,(button.x,button.y)) for t in page.labels):
            raise _Fading("批量领取与删除操作重叠")
        state=mail_state(frame,button)
        if state == "disabled":
            return "领取全部为灰色", None
        if state != "active":
            raise _Fading("收件箱领取按钮暂时不清晰")
        if page.has("暂无邮件", "暂无可领取"):
            raise RuntimeError("收件箱为空但领取状态冲突，未点击")
        return "邮件附件",button
    else:
        if not page.mail():
            raise RuntimeError("未确认雀鸟邮政的收件箱")
        buttons = page.buttons(routine.BULK,position.expand(routine.FOOTER))
        empty=page.has("暂无邮件", "暂无可领取")
        if empty and not buttons:
            return "暂无附件", None
        if len(buttons)>1 or empty:
            raise RuntimeError("未确认唯一的附件领取按钮")
        if not buttons or not page.has("附件"):
            # 邮箱标题可能先于附件栏淡入。只允许等待原处出字，多个按钮和矛盾的空箱提示仍直接拒绝。
            raise _Fading("等待收件箱附件栏和领取按钮")
        identity, button = "邮件附件", buttons[0]
    if not enabled(frame, button):
        raise _Fading("领取按钮为灰色或状态不清，未点击")
    return identity, button


def _observe(ctx,*,mail=False,observe_only=False,scope=None):
    """漫游新页面只做一次完整读取，交给任务选择、领前看护与结果判断共用。"""
    frame=ctx._fresh_frame(observe_only=True) if observe_only else ctx.frame()
    if ctx.phase in ("mail_claim","dismiss"):
        # 先看本次回执。底层列表即使仍可读也不能盖过已出现的标题或关闭提示。
        local=vision.fixed_page(frame,GIFT_BOXES)
        if (local.has("已获得","点击空白区域关闭") or vision.local_label(frame,("已获得",),GIFT_BOXES[0])
                or vision.local_label(frame,("点击空白区域关闭",),GIFT_BOXES[1])):
            if scope:
                scope.claim_changed=True
            page=gift_title(frame,vision.recognized(frame),local=local,ctx=ctx,scope=scope).safe()
            return _View(frame,page,gift_checked=True)
    if mail or ctx.phase=="mail_open":
        # 等待收件箱和检查领取结果都不能把正在滑入的邮件主题当成交易操作。
        return _View(frame,mail_page(frame,expected=True,ctx=ctx).safe())
    if ctx.phase=="postal":
        # 菜单图标会受背景和红点影响。只补读主菜单四个锚点及信封局部，不扫描邮件正文。
        from modules.session.navigation import panels
        page=panels.fixed(frame,"agenda")
        if page and page.main_menu():
            vision.require_frame(frame)
            return _View(frame,page)
    if ctx.phase in ("daily","daily_claim","roam","todo","agenda","dismiss"):
        page=vision.recognized(frame)
        if page.daily() or page.has("已获得","点击空白区域关闭"):
            ctx._daily_panel=(frame,page)
            return _View(frame,page)
    page=_read(frame,agenda=ctx.phase in ("daily","todo","agenda","roam"))
    ctx.check()
    return _View(frame,page)


def _poll(ctx,description,*,initial=None,report_gaps=False,mail=False,pending=False,observe_only=False,scope=None):
    """导航每轮读一次，回执或快捷键每轮给相邻双帧。轮间隔断计数，禁止拼接跨轮证据。"""
    from modules.control import desktop
    from modules.management.orchestration import feedback
    deadline=min(ctx.end,time.monotonic()+(48. if mail and pending else TIMEOUT))
    report=clicks.failed if pending else incidents.signal
    last_frame=None
    for number in range(retrying.MAX_RETRIES+1):
        if number:
            if report_gaps:
                yield None
            if not retrying.wait_retry(ctx,number,deadline=deadline,frame=last_frame):
                break
            if mail:
                feedback.detail(ctx,"mail_retry_"+str(number))
        epoch=ctx.focus_epoch
        remaining=2 if report_gaps else 1
        # 领取补点、关闭和关闭补点各至多一次。只有实际送达才在原时限内补足返回帧。
        for index in range(8 if pending else remaining):
            if not remaining:
                break
            remaining-=1
            ctx.check()
            if index:
                ctx.wait(POLL)
            if time.monotonic()>=deadline:
                break
            last_frame=None
            prior_frame=ctx._frame
            try:
                if not number and not index and initial is not None:
                    current=initial
                else:
                    # 已提交后只等原结果。补读不插入月卡、剧情或教学输入。
                    current=_observe(ctx,mail=mail,observe_only=observe_only or pending or number>0,scope=scope)
            except (desktop.Stopped,desktop.InputPending,desktop.Obscured):
                raise
            except Exception as exc:
                # 只交出异常携带的判定帧或本次新图。暗帧由公共采集器留证，不能借上次成功页。
                source=getattr(exc,"frame",None)
                if source is None and ctx._frame is not prior_frame:
                    source=ctx._frame
                if vision.dark_frame(exc):
                    report(ctx,"read",error=exc,pending=pending)
                elif isinstance(exc,vision.TimedOverlay):
                    report(ctx,"daily",frame=source,error=exc,pending=pending,text_only=source is None)
                else:
                    code="blocked" if isinstance(exc,RuntimeError) else "exception"
                    report(ctx,code,frame=source,error=exc,pending=pending,text_only=source is None)
                    if mail and isinstance(exc,vision.ResourcePrompt):
                        feedback.detail(ctx,"mail_blocked")
                    raise
                if mail:
                    feedback.detail(ctx,exc.code if isinstance(exc,_MailChanging) else "mail_cover")
                break
            ctx.check()
            if time.monotonic()>=deadline:
                break
            if (epoch!=ctx.focus_epoch or ctx.frame_epoch!=epoch or current.frame is not ctx._frame
                    or ctx.focus_pending.is_set()):
                report(ctx,"motion",frame=current.frame,pending=pending)
                break
            last_frame=current.frame
            delivered=ctx.delivered
            yield replace(current,epoch=epoch,game=ctx.game,deadline=deadline)
            if ctx.delivered!=delivered:
                act=vars(ctx).get("_last_click")
                if (not pending or not scope or ctx.delivered!=delivered+1 or not act
                        or act.before!=delivered or act.phase!=ctx.phase
                        or not (act is scope.gift_close and ctx.phase=="dismiss"
                                or act is scope.issued and act.retries==1)):
                    raise retrying.FrameChanged("补读时原动作发生变化，未继续日常")
                last_frame=None
                remaining=2
    report(ctx,"timeout",pending=pending,limit=retrying.MAX_RETRIES)
    if pending:
        raise RuntimeError("领取回执未核实，保留本次记录，停止本笔操作")
    raise menu_recovery.Unreadable(f"未确认{description}，停止在当前画面，没有重复操作")


def _until(ctx, predicate, description):
    """等待导航后的首次正确页面。成功帧交给下一步，避免再扫相同的整页。"""
    for view in _poll(ctx, description,mail=ctx.phase=="mail_open"):
        if predicate(_safe(view.page)):
            return view
        incidents.signal(ctx,"daily",frame=view.frame)


def _start_view(ctx,kind):
    """等到所选任务的有效起点。漏字允许重读，确认框或身份提示立即拒绝。"""
    from modules.management.energy import energy
    agenda=kind in ("daily","chores")
    for frame in retrying.samples(ctx):
        if frame is None:
            incidents.signal(ctx,"read")
            continue
        try:
            page=_safe(_read(frame,agenda=agenda))
        except vision.TimedOverlay:
            incidents.signal(ctx,"daily",frame=frame)
            continue
        ctx.check()
        if page.blocking_notice():
            incidents.signal(ctx,"daily",frame=frame)
            raise RuntimeError("日常入口有其他提示，未操作")
        # 不把普通正文当作页面。空闲城市、菜单可导航，已到达的任务页直接把同一帧交下游。
        # 仅领邮件也可以从上次日常的漫游页接着开始。回到菜单后才允许定位邮箱。
        if kind=="mail" and page.only(("待办事项",),(65,20,245,65)):
            from modules.combat import lineup
            from modules.session.navigation import panels
            page,frame=lineup.leave_agenda(ctx,page,frame)
            ctx.phase=kind
            if page.world():
                page,frame=panels.start(ctx)
        if (page.world() or page.main_menu() or kind=="mail" and page.mail()
                or agenda and (page.daily() or energy.agenda_title(page) or _roam(page,frame))):
            return _View(frame,page)
        incidents.signal(ctx,"daily",frame=frame)
    raise menu_recovery.Unreadable("请从空闲城市、主菜单或对应日常页开始")


def _roam(page,frame=None):
    """只作待办过渡提示。实际切页与补点均由 field.target 核对当前子页和实测页签。"""
    if not page.safe().only(("待办事项",),(65,20,245,65)) or page.daily():
        return None
    return field.roam_tab(page,frame)


def _target(view, action, *, allow_missing=False):
    """按已知页面和作用范围获取唯一目标。发奖框必须有完整标题、关闭指引且无其他选择。"""
    page = view.page
    if action == "dismiss":
        if (not page.obtained() or page.blocking_notice() or not _complete_gift(page)
                or page.has("删除","放弃","是否","确定","进入历练","选择奖励","重新挑战","扣除","花费","付费","￥","¥")):
            raise RuntimeError("未确认唯一的日常发奖弹窗，不代选其他操作")
    else:
        _safe(page)
        if action == "menu" and page.has("领取奖励", "暂停中", "击败所有敌人", "对话"):
            raise RuntimeError("当前还有副本、战斗或对话，未打开日常入口")
    target = field.target(page,action,view.frame)
    if not target and not allow_missing:
        raise RuntimeError("日常导航未确认目标，未操作")
    return target


def _navigation_point(action,button,frame):
    """菜单标题和漫游页签都以实际可见目标为准，不能把固定框中心当成实测点。"""
    if action in ("agenda","roam"):
        # field.target 已按整行范围定位。只核实点仍在该字框内，不再按旧框心缩窄搜索区。
        if not button.bounds or not locate.covers(button,(button.x,button.y)):
            return None
    elif action=="dismiss" and not button.bounds:
        button=vision.local_label(frame,("点击空白区域关闭",),GIFT_BOXES[1])
    return (button.x,button.y) if button else None


def _navigate(ctx,view,action):
    """已到达的页签直接放行，其他操作只取一次有效特征，淡入漏帧时只看下一帧。"""
    ctx.phase=action
    from modules.control import screen_guard
    from modules.management.energy import energy
    origin=ClaimScope(ctx,None)
    sent=ctx.delivered
    refused=original=heading=None
    for other in _poll(ctx,"日常入口",initial=view):
        if refused is not None:
            if (not clicks.unsent(ctx,refused) or ctx.delivered!=sent or not origin.same_run(ctx)
                    or ctx.phase!=action or ctx.ledger and ctx.ledger.pending()):
                clicks.failed(ctx,"blocked",frame=other.frame)
                raise RuntimeError("重读日常入口期间原窗口、任务或送达状态已变化，未再操作")
            if ((action=="roam" and not other.page.daily() and (not heading or energy.agenda_title(other.page)!=heading))
                    or (action in ("postal","agenda") and not other.page.main_menu())):
                clicks.failed(ctx,"wrong_view",frame=other.frame)
                continue
        if action=="roam" and other.page.daily():
            return
        target=_target(other,action,allow_missing=True)
        point=_navigation_point(action,target,other.frame) if target else None
        if point is None or (refused is not None and target.text!=original):
            incidents.signal(ctx,"daily",frame=other.frame)
            continue
        if action in ("menu","daily_back"):
            ctx.key("esc",.075)
            return
        # 只有初次按下前明确撤销，才在原 _poll 的剩余轮次中重定位。已发补点不回到这里。
        heading=energy.agenda_title(other.page) if action=="roam" else None
        original=target.text
        prior=vars(ctx).get("_last_click")
        try:
            with checking(ctx):
                ctx.click(*point)
        except screen_guard.NavChanged:
            refused=vars(ctx).get("_last_click")
            if (refused is prior or not clicks.unsent(ctx,refused) or refused.restricted
                    or refused.point!=point or ctx.delivered!=sent or action not in ("agenda","postal","roam")):
                raise
            # delivery 和 checking 已记录临按拒绝现场，本处只继续原步骤的下一轮取证。
            continue
        else:
            break
    with checking(ctx):
        def same_entry(frame):
            """主菜单与待办页签各有独立原页证据，目标页出现后不再输入。"""
            if action in ("postal","agenda"):
                # 只在原菜单还明确存在时核对补点。邮件正文先于底栏淡入时，不拿残页判断版本或领取。
                # 原菜单消失即撤销重发许可，由目标页等待器检查完整标题、提示与操作状态。
                from modules.session.preflight import arrival
                if not arrival.main_menu(frame):
                    return None
            page=_safe(_read(frame,agenda=action!="postal"))
            if page.blocking_notice() or page.obtained() or page.dialog():
                return None
            if action in ("postal","agenda"):
                if not page.main_menu() or page.mail() or page.daily() or energy.agenda_title(page):
                    return None
            elif action=="roam":
                if not heading or page.daily() or energy.agenda_title(page)!=heading:
                    return None
            else:
                return None
            button=field.target(page,action,frame)
            # 信封由同一处图案、漫游由唯一页签、待办由同一功能卡独立定位。
            if button and button.text==target.text:
                return _navigation_point(action,button,frame)
            return None

        fresh=relocate(ctx,"tab" if action=="roam" else "open",same_entry)
        if fresh is not None:
            ctx.click(*fresh)


def _dismiss(ctx,view,scope,*,card=None):
    """领取与关闭分别核实。首次完整发奖即撤销领取补点，仍在原发奖层时只核实关闭。"""
    if not _gift_source(ctx,scope):
        clicks.failed(ctx,"receipt",frame=view.frame,pending=True)
        raise RuntimeError("发奖层未对应本次已发原票，未关闭")
    target=card or _target(view,"dismiss")
    point=_navigation_point("dismiss",target,view.frame)
    if not point:
        clicks.failed(ctx,"read",frame=view.frame,pending=True)
        raise RuntimeError("发奖层关闭文字没有实际位置，未点击")
    prior=scope.gift_close
    if not prior:
        clicks.confirm(ctx,frame=view.frame)
    ctx.phase="dismiss"
    ctx._daily_gift=scope
    def close_target(frame):
        source=vision.recognized(frame)
        if card is not None:
            from modules.daily_rewards import stages
            return stages.card_continue(source,frame) if _gift_source(ctx,scope) else None
        if scope.ticket.name=="passbook":
            from modules.daily_rewards import passbook
            page=passbook.receipt_page(ctx,frame,source)
        else:
            page=gift_title(frame,source,ctx=ctx,scope=scope)
        if not _gift_source(ctx,scope) or page.safe().blocking_notice():
            clicks.failed(ctx,"blocked",frame=frame,pending=True)
            raise RuntimeError("日常回执来源或遮挡已变化，未关闭")
        if not _complete_gift(page) or not page.obtained():
            return None
        button=_target(_View(frame,page),"dismiss")
        if not button or button.text!=target.text:
            return None
        return button

    def rebuild(frame):
        button=close_target(frame)
        return (button.text,(button.x,button.y),scope) if button else None

    try:
        if prior:
            def verify(image):
                # _gift_page 已在此临按新图复核完整发奖、原票背景和关闭文字覆盖点。
                proof=ctx._watch.proof
                return bool(proof and proof.phase=="dismiss" and proof.target==point
                            and proof.frame is view.frame and ctx._watch.review_frame is image
                            and scope.gift_close is prior and _gift_source(ctx,scope))
            retry_claim(ctx,scope,view.frame,point,verify=verify,mark=scope,prior=prior)
        else:
            claim_click(ctx,scope,point,rebuild,frame=view.frame,deadline=view.deadline)
            scope.gift_close=ctx._last_click
    finally:
        ctx._daily_gift=None


def _receipt(ctx,view,previous,dismissed,*,scope=None):
    """日常、阶段、足迹和附件共用一次性回执。返回是否已关闭，空值表示这一帧不含发奖提示。"""
    page=view.page
    try:
        if (not view.gift_checked and scope and scope.ticket.name!="passbook"
                and page.has("已获得","点击空白区域关闭")):
            page=gift_title(view.frame,page,ctx=ctx,scope=scope)
            view=replace(view,page=page)
        page.safe()
    except _MailChanging as error:
        if scope:
            scope.claim_changed=True
            scope.miss_sample=None
        clicks.failed(ctx,"read",frame=view.frame,error=error,pending=True)
        return dismissed
    except RuntimeError as error:
        clicks.failed(ctx,"blocked",frame=view.frame,error=error)
        raise
    if page.blocking_notice():
        clicks.failed(ctx,"blocked",frame=view.frame)
        raise RuntimeError("日常回执中出现其他提示，未继续操作")
    if (previous is not None and not dismissed and scope and scope.ticket.name=="stages"
            and scope.issued and scope.issued.phase=="stage_claim" and scope.card_continue is None):
        # 「继续」只推进已经送达的本笔奖励。它既不是到账凭证，也不授权重按单项。
        if scope.showing_card and page.obtained() and _complete_gift(page):
            if not scope.gift_close or not _gift_source(ctx,scope):
                clicks.failed(ctx,"receipt",frame=view.frame,pending=True)
                return False
            scope.card_continue=scope.gift_close
            scope.gift_close=None
            scope.showing_card=False
            scope.miss_sample=None
        elif not page.has("已获得","阶段计划"):
            from modules.daily_rewards import stages
            card=stages.card_continue(page,view.frame)
            if card:
                scope.claim_changed=True
                if not scope.showing_card:
                    ctx.log("阶段计划 · 展示新卡，继续查看到账提示")
                    scope.showing_card=True
                if not scope.gift_close or missed(ctx,scope,view.frame,scope.gift_close):
                    _dismiss(ctx,view,scope,card=card)
                return False
    if page.obtained():
        if previous is None:
            incidents.signal(ctx,"blocked",frame=view.frame)
            raise RuntimeError("本次日常尚未领取，不关闭已有奖励提示")
        scope.claim_changed=True
        if not _complete_gift(page):
            scope.miss_sample=None
            clicks.failed(ctx,"read",frame=view.frame,pending=True)
            return dismissed
        if not dismissed or (scope.gift_close and missed(ctx,scope,view.frame,scope.gift_close)
                              and (view.deadline is None or time.monotonic()<view.deadline)):
            _dismiss(ctx,view,scope)
        return True
    # 页中标题沿用 Page.obtained 的位置。低分文字只能否决当前帧，不能授权关闭或结清。
    if previous is not None and any(
            t.text=="已获得" and position.inside(t.x,t.y,GIFT_BOXES[0])
            or t.text=="点击空白区域关闭" and position.inside(t.x,t.y,GIFT_BOXES[1]) for t in page.labels):
        scope.claim_changed=True
        scope.miss_sample=None
        if page.has("删除","放弃","是否","确认","取消","进入历练","重新挑战","选择奖励"):
            clicks.failed(ctx,"blocked",frame=view.frame)
            raise RuntimeError("日常回执中出现了其他选择，已停止")
        incidents.signal(ctx,"read",frame=view.frame,pending=True)
        return dismissed
    if dismissed and scope:
        scope.miss_sample=None
    return None


@dataclass(frozen=True)
class _Tasks:
    """只在内存关联实测行、完整标题和状态。行号用于排歧，不能单独认领任务。"""
    rows:tuple

    @property
    def ready(self):
        return tuple(row for row in self.rows if row[2] in ROW_WORDS[:3])


def _task_rows(frame,page,marks):
    """按本帧状态列分行核对标题。邻行有同名、缺失可领标题或状态归属不明时只补读。"""
    # 标题在按钮同行上半部，进度文字在下半部。先一次搜索全部标题，再用本帧的行间隔
    # 限定归属，不能把同一个标题借给两行。只保留原文，不对任务名做容错或截断匹配。
    # 上下三行的字心带和标题的完整取景是两件事。覆盖 ±150 的边界后还须给两端笔画留白。
    area=(480,DAILY_ROWS[0]-32,1110,DAILY_ROWS[-1]-32)
    wide_area=vision.text_area(area)
    narrow=position.expand(TASK_COLUMN)
    def candidates(source):
        return [t for t in source.labels if t.bounds and any(
                position.inside(t.x,t.y,(480,slot-32,1110,slot-32)) for slot in DAILY_ROWS)
                and re.search(r"[\u4e00-\u9fff]",t.text) and "进度" not in t.text
                and t.text not in (*ROW_WORDS,"城中漫游","待办事项","历练","足迹")]
    titles=candidates(page)
    def clipped(item):
        # 中央风险区与任务列重叠。前半句落在拼图外时，sections 会将左沿裁在中央区起点。
        return item.bounds[0]<=narrow[0] or item.bounds[2]>=narrow[2]

    def whole_line(old,wide):
        return [m for m in wide if m.bounds[1]<=old.y<m.bounds[3]
                and wide_area[0]<m.bounds[0]<=old.x<m.bounds[2]<wide_area[2]
                and (m.text.startswith(old.text) or m.text.endswith(old.text))]

    def same_row(t,slot,mark):
        return (0<mark.y-t.y<84 and position.inside(t.x,t.y,(480,slot-32,1110,slot-32))
                and sum(0<m.y-t.y<84 for m in marks.values())==1)
    measured=[]
    if (any(clipped(t) for t in titles)
            or any(not any(same_row(t,slot,m) for t in titles) for slot,m in marks.items())):
        measured=candidates(vision.sections(frame,(wide_area,)))
        # 只移除宽框中有唯一同位置、同前缀或同后缀完整原文的裁断副本。
        titles=[old for old in titles if not clipped(old) or len(whole_line(old,measured))!=1]
        for t in measured:
            if not any(t.same_detection(old) for old in titles):
                titles.append(t)
    # 标题列和按钮列可能分别平移。三行齐全时依照各自的顺序和基准区一一配对，
    # 不齐时仅采用实际卡片上半行的唯一对应。不能把名次靠前的残行冒充目标任务。
    ordered=sorted(titles,key=lambda t:t.y)
    complete=(len(ordered)==len(marks)==len(DAILY_ROWS)
              and all(a.bounds[3]<=b.bounds[1] for a,b in zip(ordered,ordered[1:]))
              and all(position.inside(t.x,t.y,(480,slot-32,1110,slot-32))
                      for slot,t in zip(DAILY_ROWS,ordered)))
    rows=[]
    for slot,mark in marks.items():
        local=([ordered[DAILY_ROWS.index(slot)]] if complete else
               [t for t in titles if same_row(t,slot,mark)])
        title=""
        if len(local)==1:
            item=local[0]
            l,t,r,b=item.bounds
            # 部分区域拼图恰好截在任务末字时，再从同一帧的宽任务列确认完整标题。
            if clipped(item):
                matches=whole_line(item,measured)
                if len(matches)!=1:
                    raise _Fading("任务标题边缘不完整，未确认本行")
                item=matches[0]
                l,t,r,b=item.bounds
            if (len(item.text)>=3 and 0<l<r<1920 and 0<t<b<1080 and vision.PAGE_SCORE<item.confidence<=1):
                title=item.text
            elif len(item.text)>=3 and l>8 and t>8 and r+8<1920 and b+8<1080:
                if locate.confirm_caption(frame,item):
                    title=item.text
        if mark.text in ROW_WORDS[:3] and not title:
            raise _Fading("漫游可领取任务标题缺字或同行不唯一")
        rows.append((slot,title,mark.text))
    for _,name,status in rows:
        if status in ROW_WORDS[:3] and sum(name==other for _,other,_ in rows)!=1:
            raise _Fading("漫游任务同名，无法确认领取归属")
    return _Tasks(tuple(rows))


def _task_receipt(left,old,view,current,dismissed):
    """旧行变成前往、进行中或另一任务均不能独立结清。移位后必须有实际发奖或同号积分增长。"""
    slot,name,_=old
    same=[row for row in current.rows if row[1]==name]
    if len(same)>1 or any(state in ROW_WORDS[:3] for _,_,state in same):
        return None
    if any(other!=name and (name in other or other in name) for _,other,_ in current.ready):
        return None
    if same and same[0][2]=="已领取":
        return current.ready,"原任务已领取",same[0]
    if dismissed:
        return current.ready,"本次已发奖",tuple(same)
    if left is None:
        return None
    right=rewards._numbers(view.frame,view.page)
    if left is rewards.FIRST_LOCKED:
        # 首次从零开始，游戏可能一次收取多行，旧行直接消失。独立核对新亮首档和实际大字积分。
        after=rewards.read(view.frame,view.page)
        if (after and right==after.score and rewards.TARGETS[0] in after.ready):
            return current.ready,"首档从锁定到可领",right,after.ready,tuple(same)
        return None
    if right is not None and right>left:
        return current.ready,"积分增加",right,tuple(same)
    return None


def _retry_mail(ctx,scope,view,button):
    """同版、同容量、同一批量入口仍亮才可补点。灰键、换版或附件变化不借用旧凭据。"""
    if _mail_identity(view.page,button)!=scope.mail_source:
        scope.claim_changed=True
        return
    if not missed(ctx,scope,view.frame) or time.monotonic()>=view.deadline:
        return
    point=button.x,button.y
    mark=(view.frame,view.page)
    def verify(image):
        # 看护的 _same_mail_claim 刚核实同一批量按钮、容量、亮态及删除键不重叠。
        proof=ctx._watch.proof
        return bool(proof and proof.phase=="mail_claim" and proof.frame is view.frame
                    and ctx._watch.review_frame is image and ctx._mail_read is mark
                    and _mail_identity(view.page,button)==scope.mail_source)
    try:
        retry_claim(ctx,scope,view.frame,point,verify=verify,mark=mark)
    finally:
        ctx._mail_read=None


def _retry_daily(ctx,scope,view,identity,button,*,baseline=None):
    """按原行及领前积分或五档原状态复核，临按继续校验按下处，不借相邻行。"""
    if not button or scope.issued.retries or scope.claim_changed:
        return
    meter=isinstance(identity,rewards.Meter)
    if not meter:
        left,old=baseline
        if identity.ready!=(old,*scope.other_rows):
            scope.miss_sample=None
            return
        # 首档仍锁只能说明总分低于门槛，不能证明积分没变化。
        if type(left) is not int:
            return
        score=rewards._numbers(view.frame,view.page)
        if score!=left:
            scope.miss_sample=None
            if score is not None:
                scope.claim_changed=True
            return
    if not missed(ctx,scope,view.frame) or time.monotonic()>=view.deadline:
        return
    point=button.x,button.y
    def verify(image):
        if not vision.clear_frame(image):
            return False
        page=vision.recognized(image).check_update()
        if page.has("已获得","点击空白"):
            scope.claim_changed=True
            return False
        _safe(page)
        if meter:
            fresh=rewards.read(image,page)
            target=fresh.button(image) if identity.same_gifts(fresh) else None
            # 除了同档实测图标内区，还要核原落点确实位于本帧亮灯礼物上。
            return bool(target and target.x-19<=point[0]<target.x+19 and target.y-20<=point[1]<target.y+20
                        and rewards._light(image,point[1],x=point[0])=="ready")
        try:
            current,target=_state(image,"daily",page)
        except _Fading:
            return False
        return (current.ready==identity.ready and locate.covers(target,point)
                and rewards._numbers(image,page)==left)
    mark=(view.frame,identity,button,ctx.delivered,scope.ticket,ctx.frame_epoch,scope)
    try:
        retry_claim(ctx,scope,view.frame,point,verify=verify,mark=mark)
    finally:
        ctx._daily_row=None


def _stable(ctx,kind,*,initial=None,previous=None,scope=None,claimed=()):
    """漫游明确的可领行、无奖励或本次领取结果，均立即交接。邮箱仍按独立回执处理。"""
    dismissed=False
    last=None
    last_frame_issue=False
    reported_change=False
    for view in _poll(ctx,"收件箱回执" if kind=="mail" else "漫游回执",initial=initial,
                      report_gaps=True,mail=kind=="mail",pending=previous is not None,scope=scope):
        if view is None:
            if scope:
                scope.miss_sample=None
            last=None
            continue
        if scope is not None:
            scope.require(ctx,view.frame)
        page=view.page
        receipt=_receipt(ctx,view,previous,dismissed,scope=scope)
        if receipt is not None:
            dismissed=receipt
            last=None
            continue
        if not (page.daily() if kind=="daily" else page.mail()):
            if scope:
                scope.miss_sample=None
            incidents.signal(ctx,"daily",frame=view.frame)
            last=None
            continue
        try:
            identity,button=_state(view.frame,kind,page,need_titles=previous is not None)
        except (_Fading,vision.TimedOverlay) as error:
            if scope:
                scope.miss_sample=None
            names=("领取全部",*routine.BULK) if kind=="mail" else ROW_WORDS
            region=MAIL_BULK if kind=="mail" else (1458,296,1632,773)
            locate.missing(ctx,view.frame,region,marks=[t for t in page.labels if t.text in names],
                           pending=previous is not None)
            if isinstance(error,_Fading) and not last_frame_issue:
                ctx.log("日常补读 · "+str(error))
                last_frame_issue=True
            if kind=="mail":
                from modules.management.orchestration import feedback
                feedback.detail(ctx,"mail_bulk_gap")
            last=None
            continue
        except RuntimeError as error:
            clicks.failed(ctx,"blocked",frame=view.frame,error=error)
            raise
        if kind=="mail" and previous is not None:
            # 批量领取不删除邮件。没有独立发奖回执时，不能拿另一个版式或容量变化后的灰键结清。
            same_inbox=page.local_mail()==scope.mail_source[0]
            if same_inbox and page.local_mail() and not dismissed and button is None:
                bulk=locate.one(page,view.frame,("领取全部",),MAIL_BULK)
                same_inbox=bool(bulk and _mail_identity(page,bulk)==scope.mail_source)
            if not button or not same_inbox:
                scope.claim_changed=True
            if button is not None or not same_inbox:
                clicks.failed(ctx,"receipt",frame=view.frame,pending=True)
                if button is not None and same_inbox and not dismissed:
                    _retry_mail(ctx,scope,view,button)
                last=None
                continue
        # 非可领行的暂时缺字不重置已核准的目标标题，领后单独核实原任务去向。
        evidence=identity.ready if kind=="daily" else identity
        if kind=="daily" and previous is not None:
            left,old=previous
            # 不能把原行的“前往”当作任务到账。即使有弹窗，只要原题或已发的其他
            # 任务在任一可领行重新出现，就保留凭据观察，不能签发第二张票。
            evidence=_task_receipt(left,old,view,identity,dismissed)
            if evidence is None or any(name in claimed for _,name,_ in identity.ready):
                clicks.failed(ctx,"receipt",frame=view.frame,pending=True,target_valid=False,
                              unique_count=len(identity.ready))
                if not reported_change:
                    reported_change=True
                    baseline="首档锁定" if left is rewards.FIRST_LOCKED else str(left) if left is not None else "总分未读清"
                    ctx.log(f"漫游领后复核 · 领前 {baseline}，当前可领 {len(identity.ready)} 行，原行仍可领 "
                            +("是" if old in identity.ready else "否"))
                if not dismissed and old in identity.ready:
                    _retry_daily(ctx,scope,view,identity,button,baseline=previous)
                else:
                    scope.miss_sample=None
                    if dismissed or evidence or any(slot==old[0] or name==old[1] for slot,name,_ in identity.rows):
                        scope.claim_changed=True
                last=None
                continue
        if kind=="daily" and not identity.ready:
            # 两次空集合不能证明漏读的行没有奖励。只在即将结束时核齐三行实际状态。
            states=tuple(sorted((slot,status) for slot,_,status in identity.rows))
            if tuple(slot for slot,_ in states)!=DAILY_ROWS:
                locate.missing(ctx,view.frame,(1458,296,1632,773),pending=previous is not None)
                last=None
                continue
            evidence=(evidence,states)
        ctx.check()
        if not view.current(ctx):
            incidents.signal(ctx,"motion",frame=view.frame)
            last=None
            continue
        # 漫游和邮箱入口已核实名称、控件与状态。只有邮件批量发奖后才需要确认回执稳定。
        if kind=="daily" or previous is None or last==evidence:
            if kind=="mail":
                from modules.management.orchestration import feedback
                feedback.detail(ctx,"mail_ready" if button else "mail_empty")
            return view,identity,button
        if last is not None:
            incidents.signal(ctx,"unstable",frame=view.frame)
        last=evidence


def _prepare_read(ctx,operation,*,paired):
    """只恢复本段首笔登记前的无消费读页。联领的两项独立，未发且无待核才可安全跳过。"""
    origin=menu_recovery._scope(ctx) if paired else None
    try:
        return menu_recovery.route(ctx,operation)
    except RuntimeError as error:
        if not paired or not exhausted_read(ctx,error,origin):
            raise
        from modules.management.orchestration import run_history
        run_history.mark_skipped(ctx)
        return None


def _score_animation(page,rows):
    """只用本页已读到的加分提示估计动画时长，不以预估值替代实际积分或领取回执。"""
    # 增加 30 点的动画约 0.6 秒，增加 60 点约 1.2 秒。另留点击到起跳的时间。
    points=0
    for slot,_,_ in rows:
        hints=[int(m[1]) for t in page.labels if position.inside(t.x,t.y,(1260,slot-12,1415,slot+12))
               and (m:=re.fullmatch(r"[+＋]\s*([1-9][0-9]?)",t.text.strip()))]
        points+=hints[0] if len(hints)==1 else 60
    return min(3.6,max(.65,.32+points/50))


def _collect_views(ctx, kind, *, paired=False,footprints=False):
    """逐项领取，返回已核实的次数与最后一帧。任一次结果不明都不切到下一任务。"""
    count=0
    previous = None
    token = scope = None
    claimed=set()
    # 漫游至多十条，邮件整批一次。最后一次只核对结果，不能再次领取。
    limit = 10 if kind == "daily" else 1
    for _ in range(limit+1):
        if previous is None and token is None:
            def prepare():
                """只重建第一笔领取前的导航证据，任何已登记或已点击的动作都不在菜单纠错范围。"""
                current=_open_mail(ctx) if kind=="mail" else _activity_page(ctx,_start_view(ctx,kind))
                return _stable(ctx,kind,initial=current)
            ready=_prepare_read(ctx,prepare,paired=paired)
            if ready is None:
                return None,None
            view,identity,button=ready
        else:
            with checking(ctx):
                view,identity,button=_stable(ctx,kind,previous=previous,scope=scope,claimed=claimed)
                clicks.confirm(ctx,frame=view.frame)
        # 只有可领按钮已变化，或附件按钮置灰才关闭本次领取记录。
        if token is not None:
            scope.require(ctx,view.frame)
            receipts.finish(ctx,token)
            token=scope=None
        session=vars(ctx).get("energy_session")
        if kind=="daily" and button is not None and session is not None and session.key is None:
            # 开局尚未绑定时，保留首次在漫游页辨认原号的机会。已绑定不重复跑展示同步。
            _sync_daily(ctx,view,rewards.read(view.frame,view.page))
        if button is None:
            # 勾选足迹时由下一步复用本帧核实五档。文字任务领前只取本笔所需的积分基线。
            if kind=="daily" and not footprints and session is not None:
                _sync_daily(ctx,view,rewards.read(view.frame,view.page))
            ctx.log("城中漫游 · 当前可见行没有领取按钮" if kind=="daily" else "雀鸟邮政 · "+identity)
            return count,view
        if count>=limit:
            raise RuntimeError("已达到本轮领取上限，没有重复点击")
        ctx.check()
        ctx.phase = "daily_claim" if kind == "daily" else "mail_claim"
        if kind=="daily":
            name=identity.ready[0][1]
            if name in claimed:
                clicks.failed(ctx,"receipt",frame=view.frame)
                raise RuntimeError("漫游已发任务再次出现，未重复领取")
            scope,baseline=_claim_daily(ctx,view,identity,button)
            token=scope.ticket
            claimed.add(name)
            # 使用原页文字，不再截屏读分。游戏可能合领可见的多行。
            animation=_score_animation(view.page,identity.ready)
            remaining=animation-(time.monotonic()-scope.issued.sent_at)
            ctx.log(f"漫游 · 积分动画预计 {animation:.2f} 秒，领后按实读值结清")
            if remaining>0:
                ctx.wait(remaining)
        else:
            token=receipts.begin(ctx,kind)
            if token is None or token not in ctx.ledger.pending():
                incidents.signal(ctx,"receipt",frame=view.frame,pending=True)
                raise RuntimeError("邮件领取记录未核实，未点击")
            scope=ClaimScope(ctx,token)
            ctx.claim_attempted=True
            ctx._mail_read=(view.frame,view.page)
            scope.mail_source=_mail_identity(view.page,button)
            scope.mail_delete=bool(view.page.exact(("删除已读",),(65,934,251,1028)))

            def rebuild(frame):
                page=mail_page(frame,expected=True,ctx=ctx)
                try:
                    task,target=_state(frame,"mail",page)
                except _Fading:
                    return None
                if not target:
                    return None
                key=_mail_identity(page,target)
                if task!=identity or key!=scope.mail_source:
                    clicks.failed(ctx,"receipt",frame=frame,pending=True)
                    raise RuntimeError("原邮箱批量入口或容量变化，未再次操作")
                scope.mail_delete=bool(page.exact(("删除已读",),(65,934,251,1028)))
                return key,(target.x,target.y),(frame,page)
            try:
                with checking(ctx):
                    claim_click(ctx,scope,(button.x,button.y),rebuild,frame=view.frame)
            finally:
                ctx._mail_read=None
        count+=1
        previous=baseline if kind=="daily" else (view,identity)
    raise RuntimeError("日常领取超过次数上限")


def _reward_target(frame,identity,button):
    """仅重建原任务或原足迹档位。按钮坐标不参与任务身份，实际发送前仍须覆盖目标。"""
    if not vision.clear_frame(frame):
        return None
    page=_safe(vision.recognized(frame))
    if not page.daily():
        return None
    if isinstance(identity,rewards.Meter):
        current=rewards.read(frame,page)
        # 明确未发才走这里。重定位比较同一档礼盒，不让滚动中的总分成为按钮身份。
        target=current.button(frame) if current and current.ready[:1]==identity.ready[:1] else None
        return (current.ready[0],target) if target and target.text==button.text else None
    try:
        marks=_row_marks(frame,page)
        current=_task_rows(frame,page,marks)
    except _Fading:
        return None
    _,name,word=identity.ready[0]
    matches=[row for row in current.ready if row[1:]==(name,word)]
    if len(matches)!=1:
        return None
    target=marks[matches[0][0]]
    if target.text!=button.text or not enabled(frame,target):
        return None
    return matches[0],target



def _daily_owner(ctx,view):
    """原窗平移只允许重读，真实失焦仍须先复核原账号，不沿用任何旧帧输入许可。"""
    if view.epoch==ctx.focus_epoch and not ctx.focus_pending.is_set():
        return
    if view.game is not None and ctx.same_read_scope(view.game,view.epoch):
        return
    from modules.management.resources import energy_clock
    session=vars(ctx).get("energy_session")
    owner=getattr(session,"key",None)
    if not owner or session.profile not in energy_clock.TRACKED or session.verify_account(ctx)!=owner:
        incidents.signal(ctx,"daily",frame=ctx._frame)
        raise RuntimeError("切回后没有核实漫游原账号，未领取")


def _claim_daily(ctx,view,identity,button):
    """按原任务标题或原档位登记一次免费领取。按前重定位与领后纠错都复用本票。"""
    topic="footprints" if isinstance(identity,rewards.Meter) else "daily"
    _daily_owner(ctx,view)
    origin=ctx.game,ctx.focus_epoch
    sent=ctx.delivered
    key=identity.ready[0] if topic=="daily" else None
    proof_frame=view.frame
    if not view.current(ctx):
        latest=None
        def read(frame):
            nonlocal latest,proof_frame
            proof_frame=frame
            latest=_reward_target(frame,identity,button)
            if not latest:
                incidents.signal(ctx,"read",frame=frame)
                return None
            return latest[0]
        if retrying.steady_value(ctx,read) is None or not latest:
            raise RuntimeError("漫游原任务或档位多次复核仍未确认，未点击")
        key,button=latest
    ctx.check()
    if (not ctx.same_window_after_shift(*origin) or ctx.focus_epoch!=ctx.frame_epoch or proof_frame is not ctx._frame
            or ctx.delivered!=sent or ctx.phase!="daily_claim"):
        incidents.signal(ctx,"daily",frame=ctx._frame)
        raise RuntimeError("复核漫游行时焦点或步骤已变化，未登记领取")
    # 仅保留最后一次实际绑定的领前积分与任务身份。重定位成功后不再比较旧帧积分。
    if proof_frame is view.frame:
        ctx._daily_panel=(proof_frame,view.page)
    # 积分只在领后没有明确发奖回执时需要，正常路径直接复用整页大字。
    baseline=(rewards.task_baseline(proof_frame),key) if topic=="daily" else None
    token=receipts.begin(ctx,topic)
    if not token or token not in ctx.ledger.pending():
        incidents.signal(ctx,"receipt",frame=ctx._frame,pending=True)
        raise RuntimeError("漫游本次领取记录未核实，未点击")
    scope=ClaimScope(ctx,token)
    if topic=="daily":
        scope.other_rows=identity.ready[1:]
    ctx.claim_attempted=True
    ctx._daily_row=(proof_frame,identity,button,sent,token,ctx.frame_epoch,scope)
    if topic=="daily":
        ctx.log("城中漫游 · 任务行已读清，核对本次领取")
    def rebuild(frame):
        nonlocal baseline
        found=_reward_target(frame,identity,button)
        if not found:
            return None
        key,target=found
        if topic=="daily":
            baseline=(rewards.task_baseline(frame),key)
        return key,(target.x,target.y),(frame,identity,target,sent,token,ctx.frame_epoch,scope)
    try:
        with checking(ctx):
            claim_click(ctx,scope,(button.x,button.y),rebuild,frame=proof_frame)
    finally:
        ctx._daily_row=None
    return scope,baseline


def restore_reward(ctx,point):
    """控制器确认尚未按下才到这里，撤销旧点，由原票的 claim_click 取相邻新帧定位。"""
    proof=vars(ctx).get("_daily_row")
    expected=(proof[2].x,proof[2].y) if proof and ctx.phase=="daily_claim" else None
    cancel_point(ctx,proof,expected,point)


def same_reward(ctx,point):
    """核实原帧、落点和这次请求尚未发送。补点另由公共临按看护复核新图与业务读数。"""
    proof=vars(ctx).get("_daily_row")
    if (not proof or proof[0] is not ctx._frame or point!=(proof[2].x,proof[2].y)
            or proof[3]!=ctx.delivered or proof[5]!=ctx.frame_epoch or proof[5]!=ctx.focus_epoch
            or proof[6].ticket is not proof[4] or not proof[6].same_run(ctx)
            or not any(ticket is proof[4] for ticket in ctx.ledger.pending())):
        return False
    receipts.check_day(ctx,proof[4])
    return True


def _main(ctx, view):
    """仅从空闲城市或已打开的主菜单导航。保留成功帧供入口复核。"""
    if view.page.world():
        _navigate(ctx, view, "menu")
        view = _until(ctx, lambda page: page.main_menu(), "主菜单")
    if not _safe(view.page).main_menu():
        incidents.signal(ctx,"daily",frame=view.frame)
        raise RuntimeError("请从空闲城市或主菜单启动日常任务")
    return view


def _meter(ctx,initial,previous,*,scope=None,observe_only=False):
    """首帧已有完整五档就交接。领后只看目标已点亮、原有进度未丢失。"""
    last_gap=None
    dismissed=False
    for view in _poll(ctx,"足迹进度和五档图标",initial=initial,report_gaps=True,
                      pending=previous is not None,observe_only=observe_only,scope=scope):
        if view is None:
            if scope:
                scope.miss_sample=None
            continue
        if scope is not None:
            scope.require(ctx,view.frame)
        page=view.page
        receipt=_receipt(ctx,view,previous,dismissed,scope=scope)
        if receipt is not None:
            dismissed=receipt
            continue
        _safe(page)
        if page.mail() or page.world() or page.main_menu():
            incidents.signal(ctx,"daily",frame=view.frame)
            raise RuntimeError("足迹页面已变化，没有继续领取")
        current=rewards.read(view.frame,page)
        ctx.check()
        if not view.current(ctx):
            incidents.signal(ctx,"motion",frame=view.frame)
            continue
        if current is None:
            if scope:
                scope.miss_sample=None
            locate.missing(ctx,view.frame,(302,312,435,860),pending=previous is not None)
            gap=rewards.explain_gap(view.frame,page)
            if gap!=last_gap:
                ctx.log("足迹局部补读 · "+gap)
                last_gap=gap
            continue
        if previous is not None:
            # 实机一次合领五档时，总分仍从 107 滚到 210。只有原档变勾才结清。
            if current.received_from(previous):
                scope.claim_changed=True
                if current.score!=previous.score:
                    ctx.log(f"足迹 · 第 {previous.ready[0]} 分档已打勾，活跃 {previous.score} → {current.score}，按当前画面同步")
                return view,current
            if not current.same_gifts(previous):
                scope.claim_changed=True
            clicks.failed(ctx,"receipt",frame=view.frame,pending=True)
            if not dismissed and not scope.claim_changed:
                _retry_daily(ctx,scope,view,current,current.button(view.frame))
            continue
        return view,current


def _sync_meter(ctx,view,meter):
    """同步时若原帧已失效，只重核五档，不重走任务领取。"""
    owner=ClaimScope(ctx,None)
    sent=ctx.delivered
    source=_sync_daily(ctx,view,meter,stable=True)
    # activity 允许本轮首次认清原号。它已核初始绑定和预期账号，不能把从空到已知当成换号。
    if (source is not None and source.current(ctx) and sent==ctx.delivered
            and ctx.same_window_after_shift(owner.game,owner.epoch)):
        return source,meter
    ctx.check()
    if not owner.same_context(ctx) or sent!=ctx.delivered:
        incidents.signal(ctx,"blocked",frame=ctx._frame)
        raise RuntimeError("同步足迹时原窗口、账号或动作已变化，未沿用旧积分")
    fresh,current=_meter(ctx,None,None,observe_only=True)
    if (not owner.same_run(ctx) or ctx.delivered!=sent or current.score<meter.score
            or current.opened!=meter.opened):
        incidents.signal(ctx,"unstable",frame=fresh.frame)
        raise RuntimeError("补读时原足迹或已领记录已变化，未重发或安排营业")
    _sync_daily(ctx,fresh,current,stable=True)
    if (not fresh.current(ctx) or ctx.delivered!=sent
            or not ctx.same_window_after_shift(owner.game,owner.epoch)):
        incidents.signal(ctx,"motion",frame=fresh.frame)
        raise RuntimeError("补读的足迹画面已失效，未沿用旧积分")
    return fresh,current


def _footprints(ctx,initial,*,paired=False):
    """领取本次明确勾选的免费档位，返回新增对勾数和原页。首击可能由游戏一次发放多档。"""
    def read_initial():
        # 只允许重新进入本页读取第一份五档状态，文字任务已经结清，不能重走领取。
        if initial.current(ctx):
            source=initial
        else:
            ctx.phase="daily"
            source=_activity_page(ctx,_start_view(ctx,"daily"))
        return _meter(ctx,source,None)

    ready=_prepare_read(ctx,read_initial,paired=paired)
    if ready is None:
        return None,None,None
    view,current=ready
    view,current=_sync_meter(ctx,view,current)
    before=len(current.opened)
    for _ in rewards.LEVELS:
        button=current.button(view.frame)
        if not button:
            if current.ready:
                incidents.signal(ctx,"daily",frame=view.frame)
                raise RuntimeError("足迹原档的实际落点未确认，未点击")
            break
        # 正常用本帧核过的亮灯档。只有明确未发或原档未变时才重定位。
        ctx.check()
        ctx.log(f"漫游 {current.score} 分，核实第 {current.ready[0]} 分档亮灯")
        ctx.phase="daily_claim"
        scope,_=_claim_daily(ctx,view,current,button)
        # 五档和积分都未改变且原灯仍亮，才可能在本票内修正未生效的点击。
        with checking(ctx):
            view,current=_meter(ctx,None,current,scope=scope)
            clicks.confirm(ctx,frame=view.frame)
        scope.require(ctx,view.frame)
        receipts.finish(ctx,scope.ticket)
        view,current=_sync_meter(ctx,view,current)
    # 复用最后两帧已核对的画面。积分不足时也保留准确进度，不能凭没有红点报全部完成。
    return len(current.opened)-before,view,current


def _shortcut(ctx):
    """只发送一次已核实的 F2。返回打开的待办，或者两次确认仍停留的原页，绝不重复按键。"""
    from modules.management.energy import energy
    from modules.dungeon.repeat import repeat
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
            incidents.signal(ctx,"same_page",frame=candidate.frame,same_page=True,can_repeat=False)
            ctx.log("待办快捷键未打开页面，已核实原页")
            return candidate
        if not origin:
            incidents.signal(ctx,"daily",frame=candidate.frame)
        elif previous and previous!=origin:
            incidents.signal(ctx,"unstable",frame=candidate.frame)
        previous=origin


# 账号入口统一由 identity_gate 在主菜单核实。本模块只在已进入漫游业务后打开待办。
def _activity_page(ctx,view):
    """从当前安全页进入城中漫游，返回首个可读页面，不触碰任务行或礼物。"""
    from modules.management.energy import energy
    if vars(ctx).get("task_id")=="daily_plan" and view.page.world() and not view.page.indoors():
        view=_shortcut(ctx)
    # F2 后当前标题有时早于页签和列表。只在仍处于城市或主菜单时走菜单，不重复打开待办。
    if not view.page.daily() and not energy.agenda_title(view.page) and not _roam(view.page,view.frame):
        view = _main(ctx, view)
        with checking(ctx):
            _navigate(ctx, view, "agenda")
            view = _until(ctx, lambda p: p.daily() or energy.agenda_title(p) or _roam(p,ctx._frame), "待办事项")
            clicks.confirm(ctx,frame=view.frame)
    if not view.page.daily() and energy.agenda_title(view.page)!="城中漫游" and not _roam(view.page,view.frame):
        # 另一个待办页已打开，此时再按 Esc 会退回城市。仅等原位页签出现，后续仍由导航层核对落点。
        ctx.phase="roam"
        view=_until(ctx,lambda p:p.daily() or energy.agenda_title(p)=="城中漫游" or _roam(p,ctx._frame),"漫游页签")
    if not view.page.daily() and energy.agenda_title(view.page)=="城中漫游":
        return _until(ctx,lambda p:p.daily(),"城中漫游内容")
    if not view.page.daily():
        with checking(ctx):
            _navigate(ctx, view, "roam")
            view = _until(ctx, lambda p: p.daily(), "城中漫游")
            clicks.confirm(ctx,frame=view.frame)
    return view


@observed_step
def inspect_activity(ctx):
    """已有完整漫游读数就返回，确实缺项再补读。"""
    view=menu_recovery.route(ctx,lambda:_activity_page(ctx,_start_view(ctx,"daily")))
    return _overview_meter(ctx,view.frame,first_page=_safe(view.page))


@observed_step
def sync_overview(ctx,frame,page,title):
    """单独更新时只浏览漫游。已在历练则须先确认漫游页签，无法定位时保留原精力读取流程。"""
    from modules.management.energy import energy
    if title!="城中漫游":
        # 首帧可能只有标题，沿用公共延迟，仅核实原页的漫游页签。
        for sample in retrying.samples(ctx,initial=frame):
            if sample is None or ctx.frame_epoch!=ctx.focus_epoch or sample is not ctx._frame:
                continue
            current=page if sample is frame and page is not None else vision.recognized(sample)
            current=_safe(energy.navigation(current))
            heading=energy.agenda_title(current)
            if heading=="城中漫游":
                frame,page=sample,current
                break
            if heading==title and _roam(current,sample):
                with checking(ctx):
                    _navigate(ctx,_View(sample,current),"roam")
                    arrived=_until(ctx,lambda p:p.daily(),"城中漫游")
                    clicks.confirm(ctx,frame=arrived.frame)
                    frame,page=arrived.frame,arrived.page
                break
            incidents.signal(ctx,"daily",frame=sample)
        else:
            ctx.log("未读清城中漫游页签，本次只更新精力")
            # 已换帧时让上层重新取得当前历练标题，不能凭最早那张图宣布已到达。
            return frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch
    ctx.phase="roam"
    first=page if page is not None and page.daily() else None
    # 实机标题与大字先出现，五档图标随即滑入。只在刚打开且尚未识别过正文时看左栏，
    # 过渡中比较稀疏采样，稳定就读一次。超出展开时间直接交原读数和缺项重试。
    sent=getattr(vars(ctx).get("_last_click"),"sent_at",0.)
    if first is None and frame is not None and sent and (left:=sent+1.65-time.monotonic())>0:
        frame=retrying.after_fade(ctx,seconds=left,ready=rewards.column_ready(frame))
    meter=_overview_meter(ctx,frame,first_page=first)
    ctx.log("更新漫游 · "+meter.describe() if meter is not None else "未读清本次活跃和足迹，保留已有记录")
    return True


def _overview_meter(ctx,frame,*,first_page=None):
    """在任务 ctx 内复核漫游首帧 frame 和可选的开局页 first_page，返回稳定的活跃与五档读数或空值。"""
    from modules.management.energy import energy
    def current(sample):
        """检查样本 sample 是否仍是本轮前台区间的最新画面，切窗或换帧时返回假。"""
        return (sample is not None and sample is ctx._frame and epoch==ctx.focus_epoch==ctx.frame_epoch
                and not ctx.focus_pending.is_set())

    # 同帧总分与五档对应就返回，缺项才取邻帧。切窗时不拼接先前进度。
    last=None
    last_gap=None
    epoch=ctx.focus_epoch
    for sample in retrying.pairs(ctx,initial=frame):
        if not current(sample):
            # 黑帧、失焦和切回均隔断计数，不能用切窗前的进度补齐新画面。
            epoch=ctx.focus_epoch
            last=None
            continue
        if not vision.clear_frame(sample):
            incidents.signal(ctx,"read",frame=sample)
            last=None
            continue
        local=first_page if sample is frame and first_page is not None else energy.navigation(vision.recognized(sample))
        if energy.agenda_title(_safe(local))!="城中漫游" or not local.daily():
            incidents.signal(ctx,"daily",frame=sample)
            last=None
            continue
        meter=rewards.read(sample,local)
        ctx.check()
        # 读字期间也可能切回游戏。第二帧必须仍是当前前台的新画面，不能将同一张图计两次。
        if not current(sample):
            epoch=ctx.focus_epoch
            last=None
            continue
        last=_View(sample,local,epoch)
        if meter is not None:
            source=_sync_daily(ctx,last,meter,stable=True,overview=True)
            return meter if source is not None and current(source.frame) else None
        locate.missing(ctx,sample,(302,312,435,860))
        gap=rewards.explain_gap(sample,local)
        if gap!=last_gap:
            ctx.log("漫游概览补读 · "+gap)
            last_gap=gap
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
    with checking(ctx):
        _navigate(ctx,view,"postal")
        ctx.phase="mail_open"
        # 收件箱从右侧滑入，首个可读标题常早于附件栏出现。
        sent=getattr(vars(ctx).get("_last_click"),"sent_at",0.)
        if sent and (left:=.66-(time.monotonic()-sent))>0:
            ctx.wait(left)
        opened=_until(ctx,lambda p:p.mail(),"邮件")
        clicks.confirm(ctx,frame=opened.frame)
        return opened


@observed_step
def run(ctx, kind, *, footprints=False):
    """按选择处理漫游、邮件或两者。联领仅在前项回执已清或未发安全跳过时进入邮箱。"""
    if (kind not in ("chores", "daily", "mail") or type(footprints) is not bool
            or footprints and kind=="mail"):
        raise ValueError("未知日常任务")
    summary = []
    paired=kind=="chores"
    if kind in ("chores", "daily"):
        # 每轮从空回执开始。未勾选、停止或读数不明时不能沿用上轮的五勾。
        ctx.activity_result=None
        count,view=_collect_views(ctx,"daily",paired=paired,footprints=footprints)
        if count is None:
            summary.append("跳过漫游 · 入口或任务列未核实，未领取")
            ctx.log(summary[-1])
        else:
            summary.append(f"漫游 {count} 次")
            ctx.log(f"文字任务领取 {count} 次，一次可能同时完成多项")
            if footprints:
                added,view,current=_footprints(ctx,view,paired=paired)
                if current is None:
                    summary.insert(0,"跳过足迹 · 档位补读未确认，未点礼物")
                    ctx.log(summary[0])
                else:
                    ctx.activity_result=current
                    summary.append(f"足迹 {added} 档")
                    summary.append(current.describe())
                    ctx.log(f"新增 {added} 档对勾 · "+current.describe())
            else:
                ctx.log("未勾选足迹档位，不点左侧礼物")
        if paired:
            # 漫游和邮件是两次独立领取。丢弃漫游帧，不能以背景邮箱为下一项入口。
            from modules.session.navigation import menu_return
            menu_return.handoff(ctx)
    if kind in ("chores", "mail"):
        count,_=_collect_views(ctx,"mail",paired=paired)
        if count is None:
            summary.insert(0,"跳过邮件 · 收件箱或附件入口未核实，未领取")
        else:
            summary.append(f"邮件 {count} 次")
    return " · ".join(summary) + "，未操作副本与精力"
