"""核对红藤入口、牌桌与教学。教学换序及提交复核沿用控制器与公共纠错。"""
from modules.recovery import retrying, clicks, restart, incidents
from modules.vine import click_result, reading
from dataclasses import dataclass
import re
import unicodedata

import cv2
import numpy as np

from modules.control.vision import vision, position
from modules.vine import geometry, shelf
from modules.vine.geometry import inside
from . import table_fields
from .gambit_rules import CHAPTERS, DECKS

# 页面标题的末字常被本机 OCR 读成“奔”，要求整串文字、不同区域与位置同时吻合。
NAMES=("红藤秘弈","红藤秘奔")
# 关卡选择页实际有八个等级，左侧数字主体宽度来自实机第一关样本，I 和 VIII 分别为 7、39 像素。
DIFFICULTIES=("I","II","III","IV","V","VI","VII","VIII")
# 最高档只从完整八行的连续解锁范围推导，不把最高已通过或当前高亮当成上限。
HIGHEST="最高已解锁"
ADVANCE="自动推关"
ROOM_CHOICES=(HIGHEST,ADVANCE,*DIFFICULTIES)


def wanted_room(selection,room):
    """从已识别的列表确定档位，已通关整组时自动推关返回空，不再开旧局。"""
    if selection==ADVANCE:
        if room.progress:
            return room.selected
        return room.cleared+1 if room.cleared<room.total else None
    if selection==HIGHEST:
        return room.available
    return DIFFICULTIES.index(selection)+1 if selection else room.selected


WIDTHS=(7,15,23,25,17,25,31,39)
# 图文教学的已知标题与正文锚点。五阶的教学会介绍古董币功能，但本页没有购买行为。
GUIDES={"难度":("设有8个等级的包厢","即可进入更高级的包厢"),
        "内幕交换":("随着难度的增加","解锁更强力的知情者","在桌边服务中被收买")}
# 只允许说明横幅底部唯一的教学按钮。行程报价页的“跳过”在左下方，不在此区域。
GUIDE_BUTTONS=("确定","跳过","确定跳过","跳过教学","跳过引导")
GUIDE_STEP="教学·内幕交换说明"


# 同页两次判读时按实际控件所在的独占区核对，不把固定小框中心当作前一帧按钮的实测位置。
# 坐标来自下方列表、回合横幅和统计页面已有的 1080p 识别区。报价、购买、领取不借用这些区域。
_START=(1594,958,1740,1021)
_CONTINUE=(1705,961,1856,1023)
_BANNER=(870,929,1050,1002)
_REPORT=(863,981,1051,1027)


def same_control(kind,previous,current):
    """供公共看护复核已绑定的点。观察阶段另用 same_observation，永不把搜索范围当点击许可。"""
    if not same_observation(kind,previous,current):
        return False
    if kind in ("开始竞秘","包厢说明",GUIDE_STEP):
        return geometry.at_target(current,previous.x,previous.y)
    return True


def same_observation(kind,previous,current):
    """调用方已分别确认页面、角色及唯一控件。仅允许同一个独立文字区内的中心漂移。"""
    if not previous or not current or previous.text!=current.text:
        return False
    region=None
    if kind=="开始竞秘":
        region={"开始竞秘":_START,"继续游戏":_CONTINUE}.get(current.text)
    elif kind in ("胜利奖励","回合开始") and current.text=="点击空白处继续":
        region=_BANNER
    elif kind in ("回合开始","胜利奖励") and current.text==kind:
        region=(295,108,1640,700)
    elif kind=="下一回合" and current.text==kind:
        region=table_fields.NEXT_ROUND
    elif kind in ("vine_result","vine_report") and current.text=="点击空白处继续":
        region=_REPORT
    elif kind=="关卡说明" and current.text=="点击开始竞秘":
        region=(1130,945,1360,1025)
    elif kind in ("包厢说明",GUIDE_STEP) and current.text in GUIDE_BUTTONS:
        region=(909,987,1011,1035)
    elif kind in ("出牌","弃牌") and current.text==kind:
        region=table_fields.PLAY if kind=="出牌" else table_fields.DROP
    elif current.text=="挑战":
        region=table_fields.CHALLENGE
    elif current.text=="倍速":
        region=(191,50,219,68)
    elif kind=="查看牌型" and current.text==kind:
        region=(119,37,168,79)
    elif kind=="收起牌型" and current.text==kind:
        region=(872,938,1048,1000)
    elif current.text=="退出":
        region=(608,955,778,1025)
    elif current.text in ("跳过","跳过并退出","结算"):
        region=(529,936,821,1023)
    if region:
        return all(inside(t,region) for t in (previous,current))
    # 选档、竖牌、教学分别由整列序号、原角色与完整步骤核实。两帧可处于搜索带的相反端。
    return (kind.startswith("教学") or current.text.startswith(("难度","角色"))
            or current.text in ("上一个角色","查看条件")
            or position.near(previous.x,previous.y,current.x,current.y))


def aligned_text(source,original,fresh,current):
    """同页同名控件先按各自实读中心对齐，再比较内部笔画，允许背景扫光。"""
    if source is None or not current or current.text!=original.text:
        return False
    # 取现有普通按钮复核区的中心一半，避开外侧按钮边线与相邻计数。
    def tile(image,button):
        x,y=button.x,button.y
        l,t,r,b=button.bounds or (x-36,y-14,x+36,y+14)
        # 实测字框的中心会随留白变化。同时保留原中心小块和按字形对齐的第二种判据。
        return geometry.crop(image,(x-36,y-14,x+36,y+14),(0,0)),geometry.crop(image,(l,t,r,b),(0,0))
    for before,after in zip(tile(source,original),tile(fresh,current)):
        if before is None or after is None:
            continue
        if before.shape!=after.shape:
            after=cv2.resize(after,(before.shape[1],before.shape[0]),interpolation=cv2.INTER_AREA)
        if vision.same_feature(before,after,(0,0,before.shape[1],before.shape[0]),.65):
            return True
    return False


def round_token(page):
    """同一回合的完整编号只用来排除新回合，不由提示位置推测回合。"""
    values={table_fields.clean(t) for t in page.labels if vision.PAGE_SCORE<t.confidence<=1
            and re.fullmatch(r"回合[1-9][0-9]?/[1-9][0-9]?",table_fields.clean(t))}
    return next(iter(values)) if len(values)==1 else None


def _heading(page,names,box,*,frame=None):
    """普通页名按公共词表判读，同一搜索区内的异位同名不靠原框优先消歧。"""
    hits=[t for t in page.labels if inside(t,box) and
          (t.text in names or vision.page_word(t.text,t.confidence,names))]
    if len(hits)>1 and any(not hits[0].same_detection(t) for t in hits[1:]):
        return None
    label=page.only(names,box)
    if label and not label.bounds and page.source is not None:
        frame=page.source()
    if (not label or not label.bounds) and frame is not None:
        label=vision.local_label(frame,names,box,heading=True)
    return label if label and label.bounds else None


def _caption(page,names,box):
    """只收本帧唯一的普通原文。补缺仍用检测框，不从固定位置生成目标。"""
    hits=[t for t in page.labels if t.text in names and inside(t,box)]
    if len(hits)>1:
        return None
    frame=page.source() if page.source is not None else None
    if frame is not None and not frame.flags.writeable:
        if not hits or not hits[0].bounds:
            hits=[t for t in vision.measured_labels(frame,box) if t.text in names]
        if len(hits)==1 and hits[0].confidence<=vision.PAGE_SCORE:
            hits=[vision.ocr_review.measured(frame,hits[0],(hits[0].text,),minimum=np.nextafter(vision.PAGE_SCORE,1.))]
    if len(hits)!=1 or not hits[0].bounds or not vision.PAGE_SCORE<hits[0].confidence<=1:
        return None
    return hits[0]


def guide_topic(page):
    """按 1080p 教学标题栏返回唯一主题。仅供分流与等待，不能据此点击。"""
    names=[name for t in page.labels if inside(t,(538,139,799,213))
           for name in GUIDES if t.text in (title+"-"+name for title in NAMES)]
    return names[0] if len(names)==1 else None


def _guide_body(page,name):
    """核实正文和操作提示。仅接受五阶现场说明中的完整费用介绍，其他任何消耗字样均拒绝。"""
    body=[t for t in page.labels if inside(t,(500,740,1420,928)) and vision.PAGE_SCORE<t.confidence<=1 and t.text not in GUIDE_BUTTONS]
    text="".join("".join(t.text.split()) for t in sorted(body,key=lambda t:(t.y,t.x)))
    if not all(word in text for word in GUIDES[name]):
        return False
    # 同一行追加费用或用交易弹窗覆盖说明时，都不能借用原有的“消耗古董币”字样。
    if name=="内幕交换":
        compact=re.sub(r"[,。.;]","",unicodedata.normalize("NFKC",text))
        if compact!=("随着难度的增加可以前往内幕交换消耗古董币解锁更强力的知情者来助力对局"
                     "解锁后的知情者将有概率在桌边服务中被收买"):
            return False
        return not any(("消耗" in t.text or "古董币" in t.text) and t not in body for t in page.labels)
    return not page.has("消耗","古董币")


def difficulty_pending(page):
    """只认难度教学正在展开，绝不凭此返回按钮、确认翻页或发出输入。"""
    if (guide_topic(page)!="难度" or not _caption(page.safe(),tuple(s+"-难度" for s in NAMES),(538,139,799,213))
            or page.has("取消","是否","确认","领取","退出","放弃","解锁条件","行程","花费","结算","红藤尽头",
                        "重开","支付","兑换","立刻解锁","立即解锁","奖励","重新挑战","前往商店","消耗","古董币")
            or _guide_body(page,"难度")):
        return False
    actions=[t for t in page.labels if "确定" in t.text or "跳过" in t.text]
    if not actions:
        return not page.blocking_notice()
    if len(actions)!=1:
        return False
    close=actions[0]
    # 此分支只允许等待。完整正文、实测按钮和排他检查仍由 guide 在后续新帧独立完成。
    return bool(close.text in GUIDE_BUTTONS and close.bounds and inside(close,(909,987,1011,1035))
                and not page.without_controls(close).safe().blocking_notice())


def guide(page,frame=None):
    """返回已核实的图文说明按钮。仅在标题、正文、排他性和底部位置全部通过后使用局部补读。"""
    name=guide_topic(page)
    if page.has("购买"):
        page=shop_content(page) if name else stable_shop_content(page)
        if page is None:
            return None
    page.safe()
    if (not name or not _caption(page,tuple(title+"-"+name for title in NAMES),(538,139,799,213))
            or page.has("取消","是否","确认","领取","退出","放弃","解锁条件","行程","花费","结算",
                        "红藤尽头","重开","支付","兑换","立刻解锁","立即解锁","奖励","重新挑战","前往商店")
            or not _guide_body(page,name)):
        return None
    # 全页只准出现一个关闭意图。低分文字也参与冲突检查，不能由局部读数覆盖相反的文字。
    actions=[t for t in page.labels if "确定" in t.text or "跳过" in t.text]
    if len(actions)>1 or any(t.text not in GUIDE_BUTTONS or not inside(t,(909,987,1011,1035)) for t in actions):
        return None
    def verified(control):
        # 整页、正文及唯一关闭意图已核实。只去掉本帧这一个动作，重叠的其它提示仍拦截。
        if not control or not control.bounds or page.without_controls(control).safe().blocking_notice():
            return None
        return control
    if actions and vision.PAGE_SCORE<actions[0].confidence<=1 and actions[0].bounds:
        return verified(actions[0])
    # 两字按钮的框取自难度和内幕交换实机位置。整页漏字时只允许补读已实测的“确定”。
    word=actions[0].text if actions else "确定"
    if len(word)==2 and frame is not None:
        # 以真实弱标签或局部检测位置重读，不能把裁剪框的中心当成真实文字的中心。
        target=actions[0] if actions and actions[0].bounds else vision.local_label(frame,(word,),(909,987,1011,1035))
        if target and inside(target,(909,987,1011,1035)):
            score=_reread_score(frame,[(target.x,target.y,w,h,(word,)) for w,h in ((39,18),(48,21))])
            if score is not None:
                return verified(vision.Label(word,target.x,target.y,score,bounds=target.bounds))
    return None


def reread(frame,items):
    """付款、奖励和教学等调用仍返回布尔值，不能从文字分数获得输入资格。"""
    return _reread_score(frame,items) is not None


def _reread_score(frame,items):
    """按实读中心复核各个裁框，成功返回实得最低分。只有普通标题参与局部补字。"""
    if frame is None or frame.shape[:2]!=(1080,1920) or not items:
        return None
    boxes=[(x-w,y-h,x+w,y+h) for x,y,w,h,_ in items]
    if any(not position.shift(box,0,0) for box in boxes):
        return None
    words,_=vision.reader().text_recognizer([frame[t:b,l:r] for l,t,r,b in boxes])
    if words is None or len(words)!=len(items):
        return None
    scores=[]
    for (raw,q),box,item in zip(words,boxes,items):
        text=vision.decimal_text(raw)
        choices=item[-1]
        if (text in _COUNTS or text in ("开始竞秘","继续游戏")) and text in choices and vision.PAGE_SCORE<q<=1:
            scores.append(float(q))
            continue
        if not vision.page_word(text,q,choices):
            if (not choices or not all(name in vision.PAGE_WORDS for name in choices)
                    or text in vision.PAGE_WORDS and text not in choices):
                return None
            # 原文是另一个页名、操作提示或数字时不能按期望页名换字。
            # 仅借用公共页名的字形和风险词判别。最终分数取自原框的识别结果。
            if text and not vision.page_word(text,1.,choices):
                return None
            text,q=vision.ocr_review.reconsider(frame,box,(text,q),names=choices,
                                               minimum=np.nextafter(vision.PAGE_SCORE,1.))
            if not vision.page_word(text,q,choices):
                return None
        scores.append(float(q))
    return min(scores)


# 四阶统计中“竞”会被全页识别成“竟”。只把实测的完整房名和进度作为同一处读数。
SALON_RESULTS=("竞秘者沙龙12/12","竟秘者沙龙12/12")


def final_choice(page):
    """读取打满回合后的分支选择页，返回只读提示。此处仍未进入统计，不生成领取或继续的按钮。"""
    # 四阶实测胜局标题和回合在左侧，两个选项位于底部。左侧“结算”受扫光影响只有 0.56，
    # 仅在右侧完整选项和左侧胜局均明确时把它用于说明，不降低可点击按钮的识别阈值。
    if (page.has("领取","确认","取消","消耗","行程","竞秘失败","购买","放弃","重新挑战")
            or not _caption(page,("竞秘成功",),(361,483,548,558))
            or not _caption(page,("红藤尽头",),(1094,936,1345,1005))):
        return None
    left=[t for t in page.labels if inside(t,(582,936,821,1005)) and t.text=='结算']
    rounds=[t for t in page.labels if inside(t,(364,542,530,613)) and "回合" in t.text]
    if (len(left)!=1 or left[0].text!="结算" or left[0].confidence<.5
            or len(rounds)!=1 or not vision.PAGE_SCORE<rounds[0].confidence<=1
            or not re.fullmatch(r"回合([1-9][0-9]?)/\1",rounds[0].text)):
        return None
    return f"竞秘成功 · {rounds[0].text} · 已停在「结算 / 红藤尽头」选择页，未领取奖励"


def finish_button(page,frame):
    """从满回合分叉页只取左下结算。调用方必须已选择逐关模式，绝不点击右侧加赛。"""
    if not final_choice(page.safe()) or page.blocking_notice():
        return None
    # 四阶、六阶同一分叉的两个按钮相距约 520 像素，扫光时仅补读左侧的文字。
    return geometry.one(page,("结算",),(582,936,821,1005),minimum=.50)


def skip_button(page,frame):
    """胜局首通与复打使用两种左侧跳过按钮。只按胜局布局识别，不进入行程领取。"""
    # 阿芙 III 复打胜利，中央多了“重新挑战”，左侧变成“跳过并退出”。
    # 左侧、中央与领取各核实本帧唯一文字，绝不以旧坐标跳过。
    if page.has("跳过并退出"):
        if (page.safe().blocking_notice() or page.vine_result()!="竞秘成功"
                or page.has("取消","确认","确定","是否","放弃","失败","购买","充值","再来一次")
                or not page.has("空闲行程","消耗")
                or not (retry:=geometry.one(page,("重新挑战",),(884,959,1034,1022)))
                or not (claim:=geometry.one(page,("领取奖励",),(1224,959,1374,1022)))
                or not (skip:=geometry.one(page,("跳过并退出",),(529,959,711,1022)))
                or not skip.x<retry.x<claim.x
                or sum("退出" in t.text or "跳过" in t.text for t in page.labels)!=1):
            return None
        return skip
    if (page.safe().blocking_notice() or page.has("取消","确认","确定","是否","放弃","失败","重新挑战","退出")
            or page.vine_result()!="竞秘成功"
            or not page.only(("领取奖励",),(1112,955,1320,1026))
            or not page.has("空闲行程","消耗") or sum(t.text=="领取奖励" for t in page.labels)!=1):
        return None
    # 只跳过已展示的额外行程奖励，不会点击右侧对应的消费区。动画期间等待完整标签。
    return geometry.locate(page,frame,("跳过",),(634,955,778,1023),minimum=float(np.nextafter(vision.PAGE_SCORE,1.)))


def report(page):
    """仅从最终统计栏读出本局输赢。新局不能使用上次值，缺少分数时仅报告已确认项。"""
    title=_caption(page,("竞秘成功","竞秘失败"),(850,157,1070,248))
    # 末行的知情者组合偶尔被头像遮挡。仅在同一胜局标题、满进度、完整分数和常用牌型下补证。
    # 仅用本帧唯一的满进度及正增量补证，关闭条件仍由 report_close 独立核准。
    rooms=[t for t in page.labels if "/" in t.text and inside(t,(905,347,1154,406))]
    gains=[t for t in page.labels if "窥秘度" in t.text and inside(t,(902,408,1152,455))]
    alternative=(len(rooms)==len(gains)==1 and all(vision.PAGE_SCORE<t.confidence<=1 for t in (rooms[0],gains[0]))
                 and re.fullmatch(r"[\u4e00-\u9fff]{2,12}([1-9]\d?)/\1",rooms[0].text)
                 and re.fullmatch(r"窥秘度[+＋][1-9]\d{0,5}",gains[0].text)
                 and _caption(page,("点击空白处继续",),(863,981,1051,1027))
                 # 常用牌型只作非按钮锚点。保留完整词及坐标，双发实机读数约 0.648。
                 and sum(t.text in ("散证","成对","双发","三方","连环","同族","三二互证","四家族","族中秘闻")
                         and vision.PAGE_SCORE<t.confidence<=1 and inside(t,(1095,541,1301,609)) for t in page.labels)==1
                 and sum(bool(re.fullmatch(r"[0-9]{1,9}",t.text)) and vision.PAGE_SCORE<t.confidence<=1
                         and inside(t,(622,551,853,608)) for t in page.labels)==1)
    if (not title or sum(t.text in ("竞秘成功","竞秘失败") for t in page.labels)!=1
            or not _heading(page,("最高传闻价值",),(594,478,864,550))
            or not _heading(page,("常用牌型",),(1081,478,1324,550))
            or not (_caption(page,("知情者组合",),(800,612,1135,678)) or title.text=="竞秘成功" and alternative)):
        return None
    result=[title.text]
    # 依次保留实机标题“门外人大厅6/6”、窥秘度和分数。仅显示有唯一读数且无冲突的项。
    for left,top,right,bottom,pattern,name in (
            (905,347,1154,406,r"[\u4e00-\u9fff]{2,12}[1-9]\d?/[1-9]\d?",""),
            (902,408,1152,455,r"窥秘度\+\d{1,6}",""),
            (622,551,853,608,r"[0-9]{1,9}","最高传闻价值 ")):
        # 阿芙败局实际读到全角“＋40”。只在统计栏归一化，保留原始数字，购买价格不受影响。
        values=[t.text.replace("＋","+") for t in page.labels if inside(t,(left,top,right,bottom)) and vision.PAGE_SCORE<t.confidence<=1
                and re.fullmatch(pattern,t.text.replace("＋","+"))]
        if len(values)==1:
            result.append(name+(SALON_RESULTS[0] if values[0] in SALON_RESULTS else values[0]))
    return " · ".join(result)


def chart_title(page):
    """只区分统计页的胜负，翻页时不依赖房间编号、得分和窥秘度。"""
    return _heading(page,("竞秘成功","竞秘失败"),(850,157,1070,248))


def chart_navigation(page):
    """统计页只读胜负、一项统计栏标题和底部继续。报价、实领另按本次授权核对。"""
    if (not page or page.blocking_notice()
            or page.safe().has("行程","领取","是否","放弃","消耗","取消","确认","已获得","确定","退出",
                               "重置","结算","挑战","再次","购买","奖励","跳过")):
        return None
    title=chart_title(page)
    if not title:
        return None
    if not (_heading(page,("常用牌型",),(1081,478,1324,550))
            or _heading(page,("最高传闻价值",),(594,478,864,550))
            or _heading(page,("知情者组合",),(800,612,1135,678))):
        return None
    button=_caption(page,("点击空白处继续",),_REPORT)
    return (title.text,button) if button else None


def chart_next(page):
    """原页导航共用同一份统计页条件，不把继续提示当成领取按钮。"""
    state=chart_navigation(page)
    return state[1] if state else None


def report_close(page):
    """仅供独立入口关闭已经核实的统计，不关闭任何领奖、扣费与放弃提示。"""
    if (not report(page) or page.safe().has("行程","领取","是否","放弃","消耗","取消","确认","已获得","确定","退出",
                                          "重置","结算","挑战","再次","购买","奖励")):
        return None
    cleared=page.has("竞秘成功")
    # 失败也能打满 12 回合。先核实胜负，再逐组校验房名和对应窥秘度，不允许不同统计串用。
    if cleared:
        titles,score=("门外人大厅6/6","公共休息室8/8","静默廊道10/10"),"窥秘度+100"
    elif _caption(page,SALON_RESULTS,(905,347,1154,406)):
        titles,score=SALON_RESULTS,"窥秘度+110"
    else:
        titles,score=("门外人大厅5/6",),"窥秘度+60"
    if sum(inside(t,(905,347,1154,406)) and "/" in t.text for t in page.labels)!=1 or sum(
            inside(t,(902,408,1152,455)) and "窥秘度" in t.text for t in page.labels)!=1:
        return None
    scores=(score,score.replace("+","＋"))
    if not _caption(page,titles,(905,347,1154,406)) or not _caption(page,scores,(902,408,1152,455)):
        return None
    return _caption(page,("点击空白处继续",),_REPORT)


# 1080p 大厅固定标题、两个左下入口与右下通关数。沿用下方大厅校验框，交易框取原位文字的内外两圈。
# 每项包含整页搜索范围、中心、两种半宽高与可接受的完整文字。局部结果只补原区域，不代替挑战按钮。
_COUNTS=tuple(f"已通关{n}/{total}" for total in (8,3) for n in range(total+1))
_LOBBY_TEXT=(
    ((124,45,194,87),159,66,((55,18),(58,22)),NAMES),
    ((87,831,223,912),155,873,((42,16),(45,18)),("红藤漫游",)),
    ((105,940,235,1015),155,975,((45,17),(49,20)),("秘密交易",)),
    ((1586,970,1773,1020),1684,992,((51,22),(58,22)),_COUNTS),
)


def room_title(page):
    """仅用于引导补读，不能代替包厢角色、金框和档位。"""
    return bool(page.has("关卡选择") or page.only(("关卡选择",),(94,66,224,106)))


def lobby_title(page,*,guide=False):
    """只核实大厅左上活动标题。进度和挑战按钮由各自的控件判断。"""
    titles=[t for t in page.labels if inside(t,(124,45,194,87))
            and (t.text in NAMES or vision.page_word(t.text,t.confidence,NAMES) or t.text in ("7红藤秘奔","7红藤秘弈"))]
    if len(titles)!=1 or not titles[0].bounds:
        return False
    title=titles[0]
    return bool(vision.page_word(title.text,title.confidence,NAMES)
                or not guide and title.text in ("7红藤秘奔","7红藤秘弈")
                and title.bounds and vision.literal_score(title.text[1:],title.confidence))


def lobby_titles(page,frame):
    """挑战和已通关进度齐全即可确认普通大厅，锁定卡及其他状态仍由左下入口互证。"""
    return bool(frame is not None and lobby_title(page) and not room_title(page)
                and ((cleared_label(page) and geometry.one(page,("挑战",),table_fields.CHALLENGE))
                     or _roaming(page,frame) or _heading(page,("秘密交易",),(105,940,235,1015))))


def _lobby_word(text,score,names):
    """活动标题沿用公共词表。通关行只认整串原文和本页合法分母，不作模糊匹配。"""
    if names is _COUNTS:
        return text if text in names and vision.PAGE_SCORE<score<=1 else None
    word=vision.page_word(text,score,names)
    return NAMES[0] if names is NAMES and word else word


def lobby_page(page,frame):
    """按原页 page 与同一帧 frame 补读普通大厅。返回带实读标签的新页，位置冲突或证据不足时保留原页。"""
    if (frame is None or frame.shape[:2]!=(1080,1920) or page.blocking_notice()
            or room_title(page) or page.has("进入红藤","是否","取消","放弃","领取","退出","结算","确认","确定","消耗")):
        return page
    # 至少两个不同区域已有大厅文字才尝试补读。其他页面上的单个「挑战」不构成候选。
    if lobby_title(page) and cleared_label(page) and geometry.one(page,("挑战",),table_fields.CHALLENGE):
        return page
    hints=0
    missing=[]
    for (left,top,right,bottom),x,y,sizes,names in _LOBBY_TEXT:
        here=[a for a in page.labels if inside(a,(left,top,right,bottom))]
        matches=[a for a in here if a.text in names or _lobby_word(a.text,a.confidence,names)
                 or (names is NAMES and a.text in ("7红藤秘奔","7红藤秘弈"))
                 or (y==873 and re.fullmatch(r"红藤漫游[0-9]{1,2}",a.text))]
        if len(matches)==1:
            hints+=1
            if matches[0].bounds and (matches[0].text not in names or _lobby_word(matches[0].text,matches[0].confidence,names)):
                continue
        # 不改变原位有其他文字、同名重复或旧局显示进行中的区域，避免将两种页面拼在一起。
        if (len(matches)>1
                or any(a.text in names and a not in here for a in page.labels)
                or names is _COUNTS and page.has("进行中","难度","重新开始")):
            continue
        weak=matches[0] if matches else None
        missing.append(((left,top,right,bottom),sizes,names,weak))
    if geometry.one(page,("挑战",),table_fields.CHALLENGE):
        hints+=1
    if hints<2 or not missing:
        return page
    page.safe()
    labels=list(page.labels)
    for box,sizes,names,weak in missing:
        heading=all(word in vision.PAGE_WORDS for word in names)
        if names is _COUNTS:
            found=_caption(page,names,box)
            if not found and not page.source:
                found=_caption(vision.Page(tuple(vision.measured_labels(frame,box))),names,box)
            found=found or weak
        else:
            found=vision.local_label(frame,names,box,heading=heading) or weak
        if not found or not found.bounds:
            continue
        if weak and (not found.same_detection(weak) or weak.text!=found.text):
            continue
        x,y=found.x,found.y
        choices=names if heading else (found.text,)
        score=(found.confidence if names is _COUNTS and _lobby_word(found.text,found.confidence,names)
               else _reread_score(frame,[(x,y,w,h,choices) for w,h in sizes]))
        if score is None:
            continue
        if weak:
            labels.remove(weak)
        title=_lobby_word(found.text,score,names)
        labels.append(vision.Label(title or found.text,x,y,score,bounds=found.bounds))
    return vision.Page(tuple(labels))


def _roaming(page,frame):
    """确认大厅左下漫游标题。通关后，紧邻标题的角标数字偶尔并入整行，裁掉角标再核实。"""
    titles=[t for t in page.labels if inside(t,(87,831,223,912))
            and ("红藤漫游" in t.text or vision.page_word(t.text,t.confidence,("红藤漫游",)))]
    if len(titles)!=1 or not titles[0].bounds:
        return False
    title=titles[0]
    if vision.page_word(title.text,title.confidence,("红藤漫游",)):
        return True
    if (not re.fullmatch(r"红藤漫游[0-9]{1,2}",title.text) or not title.bounds
            or not vision.literal_score("红藤漫游",title.confidence)):
        return False
    # 角标和正文共框。先按实拍 76 像素读，字号有变化时按当帧字高估计四字宽度。
    left,top,right,bottom=title.bounds
    widths=(76,round(4*(right-left)/(4+.55*(len(title.text)-4))),4*(bottom-top))
    for width in dict.fromkeys(widths):
        if 0<width<=right-left and reread(frame,[(left+width//2,title.y,width//2+p,h,("红藤漫游",))
                                                 for p,h in ((1,15),(4,16))]):
            return True
    return False


def _challenge_text(frame):
    """普通大厅整页漏字时额外核对挑战键实测原文、亮底和中央文字对比度。"""
    if frame is None or frame.shape[:2]!=(1080,1920):
        return False
    # 首次通关后实拍两侧灰度均值约 205，中央笔画标准差约 80。暗底、纯色和未展开的按钮禁用。
    label=geometry.locate(vision.Page(()),frame,("挑战",),table_fields.CHALLENGE)
    if not label:
        return None
    x,y=label.x,label.y
    area=geometry.crop(frame,(x-70,y-24,x+70,y+22),(0,0))
    if area is None:
        return None
    roi=cv2.cvtColor(area,cv2.COLOR_BGR2GRAY)
    if min(roi[:,:38].mean(),roi[:,-38:].mean())<155 or roi[11:38,44:96].std()<45:
        return False
    return label


def lobby_progress(page,frame):
    """读取大厅当前角色尚未结算的回合和总回合。只识别进度，不推测紧挨数字的罗马档位。"""
    if (frame is None or not page.has("进行中") or page.dialog() or page.blocking_notice()
            or page.has("已通关","重置","放弃","取消","继续竞秘","领取","重新开始","退出")
            or not _heading(page,("秘密交易",),(105,940,235,1015))
            or not _roaming(page,frame)):
        return None
    # VIII 在窄字中可被认成 VI，整页只采信回合分数，档位由进入后左侧实际高亮确认。
    lines=[t for t in page.labels if inside(t,(1572,975,1783,1010)) and "进行中" in t.text]
    if len(lines)!=1 or "难度" not in lines[0].text:
        return None
    if not lines[0].bounds:
        return None
    x,y=lines[0].x+80,lines[0].y-2
    # 行首可能含难度徽标，字数改变会移动行中心。并查同行右端仍完整的分子分母。
    right=lines[0].bounds[2]
    boxes=list(dict.fromkeys(area for cx in (x,right-29) for w,h in ((30,13),(28,14),(36,15))
                             if (area:=position.shift((cx-w,y-h,cx+w,y+h),0,0))))
    words=vision.words_at(frame,*boxes) if boxes else ()
    # 大厅进度按完整数字对比对。11/14 的后缀不能替 1/14 作证，局部若有两个有效值也不取首个。
    text=unicodedata.normalize("NFKC",lines[0].text).strip()
    match=re.search(r"(?<![0-9])([0-9]{1,2})/([0-9]{1,2})$",text)
    if not match:
        return None
    expected=tuple(map(int,match.groups()))
    actual=set()
    for raw,confidence in words or ():
        parts=re.fullmatch(r"([0-9]{1,2})/([0-9]{1,2})",unicodedata.normalize("NFKC",raw).strip())
        if parts and vision.PAGE_SCORE<confidence<=1:
            actual.add(tuple(map(int,parts.groups())))
    # 完整进度已由难度、漫游、交易标题及实测位置交叉确认。窄框漏字不否决，完整异值仍否决。
    clear=vision.PAGE_SCORE<lines[0].confidence<=1
    return expected if 1<=expected[0]<=expected[1] and (actual=={expected} or clear and not actual) else None


def cleared_label(page,total=None):
    """按大厅标题区识别唯一通关行。只核实实读分母，不按角色猜通关数。"""
    count=_caption(page,_COUNTS,(1586,970,1773,1020))
    if not count or any("已通关" in t.text and not count.same_detection(t) for t in page.labels):
        return None
    return count if total is None or count.text.endswith(f"/{total}") else None


def opponent(page,frame):
    """普通入口核实标题、通关进度和挑战。只有教学及进行中另读其专属状态。"""
    if (frame is None or page.safe().has("是否","消耗","领取","取消","确认","确定","解锁","放弃","结算","退出","继续竞秘")
            or sum(t.text=="挑战" for t in page.labels)>1):
        return None
    # 第一牌组共八关，后续牌组在大厅显示三关。只用进度识别入口，不据此选择档位。
    count=cleared_label(page)
    if not count:
        # 已经进行中的挑战仍可进入对应的大关。这里只允许查看，不重新开局或结束原有进度。
        if lobby_progress(page,frame) and lobby_title(page):
            return geometry.one(page,("挑战",),table_fields.CHALLENGE) or _challenge_text(frame) or None
        return None
    guide=page.has("进入红藤")
    if guide:
        if (count.text!="已通关0/8"
                or not _caption(page,("进入红藤秘奔","进入红藤秘弈"),(1080,914,1278,983))):
            return None
    if not lobby_title(page,guide=guide):
        return None
    # 挑战图案缺失和识别到别的按钮分开处理。其他位置的同名按钮或原位冲突始终拦截。
    button=geometry.one(page,("挑战",),table_fields.CHALLENGE) or _challenge_text(frame)
    if not button:
        return None
    # 大厅标题、漫游与唯一实测通关行已互证，不要求窄框再次命中。异处完整反例仍由上方排除。
    return button


@dataclass(frozen=True)
class Room:
    """记录当前档、从 1 连续解锁到的最高档、开始按钮及已确认的连续绿勾数。"""
    selected:int
    available:int
    start:vision.Label
    cleared:int=0
    # 从关卡列表“当前进度”取得的实测回合。非空时按钮只能继续该局，不能换难度或重新开局。
    progress:tuple=()
    # 当前角色实际显示的行数。第一组八行，其他组按实际列表读取。
    total:int=8
    # 完整八行只属于红蔷薇。三行角色必须从本帧左下的编号读出，不按剩余关数猜人。
    chapter:int=1
    offset:tuple=(0,0)
    points:tuple=()

    def row_point(self,number):
        if self.points:
            return self.points[number-1]
        return 164+self.offset[0],center(number)+self.offset[1]


def same_role(page,state):
    """将列表的局部编号与可见编号、姓名互相核对。缺字不追加限制，读数冲突时丢弃本帧。"""
    if state is None:
        return False
    for t in page.labels:
        if t.confidence<.55:
            continue
        if inside(t,(357,791,495,896)) and re.fullmatch(r"0[1-6]",vision.decimal_text(t.text)):
            if int(vision.decimal_text(t.text))!=state.chapter:
                return False
        if inside(t,(479,842,662,907)):
            if any(t.text==deck.role and number!=state.chapter for number,deck in DECKS.items()):
                return False
    return True


def center(number):
    """根据样例左栏的首行中心 y=180、末行 y=954，计算从 1 计数的档位中心。"""
    return 180+round(110.5*(number-1))


def _row(frame,number,width,offset,*,points=None):
    """列偏移找到整行后取实测数字中心。只允许装饰出屏，锁位、勾和数字必须全见。"""
    y=center(number)
    dx,dy=offset
    l,t,r,b=55+dx,y-47+dy,190+dx,y+47+dy
    if not position.shift((83,y-21,190,y+22),dx,dy):
        return None
    # 裁取前限制可见部分，缺失的装饰不进入边色投票，更不能被当作黑色空锁。
    tile=frame[max(t,0):min(b,frame.shape[0]),max(l,0):r]
    if l<0 or t<0 or b>frame.shape[0]:
        tile=cv2.copyMakeBorder(tile,max(0,-t),max(0,b-frame.shape[0]),max(0,-l),0,cv2.BORDER_CONSTANT)
    gray=cv2.cvtColor(tile,cv2.COLOR_BGR2GRAY)
    # 实测八码的数字均高约 33 像素，数字中心 (164,y)，与左边锁分开。
    digits=gray[26:69,84:135]
    # 先按整行金框判断是否选中。金框内的蓝色悬停光不应同时冒充罗马数字和左侧灰锁。
    h,s,v=cv2.split(cv2.cvtColor(tile,cv2.COLOR_BGR2HSV))
    gold=(h>7)&(h<38)&(s>=46)&(v>65)
    top,bottom,left=gold[:13,12:129].sum(),gold[-13:,12:129].sum(),gold[:,:14].sum()
    # 常规用两条以上的边互证。若左边和上/下边同时出屏，只余一条横边，
    # 选中态须在数字端、锁端分别超过原整边下限，另核数字、锁勾和整列唯一高亮。
    edges=[ok for visible,ok in ((t>=0,top>212),(b<=frame.shape[0],bottom>205),(l>=0,left>119))
           if visible]
    if len(edges)==1:
        rail,limit=(gold[:13],212) if t>=0 else (gold[-13:],205)
        active=rail[:,12:70].sum()>limit and rail[:,70:129].sum()>limit
    else:
        active=all(edges)
    hover=(digits>65).mean()>.82
    threshold=125 if active or hover else 65
    ink=digits>threshold
    if active or hover:
        # 12 月 27 日第六行实测，指针只在字框底部占 9 像素，VI 仍有 34 像素高。
        # 保留所有完整竖笔，包括 II、III 的分离笔画。无法分开的遮挡留给移开指针后重读。
        _,parts,stats,_=cv2.connectedComponentsWithStats(ink.astype(np.uint8))
        strokes=np.flatnonzero((stats[:,cv2.CC_STAT_HEIGHT]>=29)&(stats[:,cv2.CC_STAT_HEIGHT]<=38))
        ink=np.isin(parts,strokes[strokes!=0])
    ys,xs=np.nonzero(ink)
    if len(xs)<100 or not 29<=np.ptp(ys)+1<=38 or xs.min()==0 or xs.max()==digits.shape[1]-1:
        return None
    x=139+dx+(int(xs.min())+int(xs.max()))//2
    cy=y-21+dy+(int(ys.min())+int(ys.max()))//2
    measured=int(np.ptp(xs))+1
    if abs(measured-width)>4 or abs(x-(164+dx))>3:
        # 边框或字号波动时，必须由同一行两次独立裁框读出完整档位。不能从期望编号反推。
        boxes=tuple((x-w,max(0,cy-h),x+w,min(frame.shape[0],cy+h)) for w,h in ((29,24),(32,26)))
        values=vision.words_at(frame,*boxes)
        if len(values)!=2 or any(not vision.PAGE_SCORE<q<=1 or unicodedata.normalize("NFKC",t)!=DIFFICULTIES[number-1]
                                for t,q in values):
            return None
    # 锁中心 (102,y)，实机灰度高于 65 的轮廓约 170 像素。明确区分暗色空槽与完整锁环和锁身。
    mask=gray[28:67,28:67]>threshold
    count=int(mask.sum())
    locked=118<=count<=315 and mask[10:29,10:29].sum()>22 and (
        mask[:9].sum()>8 and mask[-9:].sum()>8 and mask[:,:9].sum()>8 and mask[:,-9:].sum()>8)
    # 实机首通后，原锁位的绿勾与圆环约 269 个绿色亮点。分别核实环的上下左右和勾的三段笔画，
    # 同时要求左上和内侧下沿留空，不能把绿光、纯色和灰锁错认成已通关。
    green=((h>22)&(h<60)&(s>=77)&(v>124))[28:67,28:67]
    cleared=(162<=int(green.sum())<=551
             and all(part.sum()>=6 for part in (green[:8],green[-8:],green[:,:8],green[:,-8:],
                 green[13:21,7:15],green[21:27,15:22],green[8:16,27:35]))
             and green[10:14,12:20].sum()<=5 and green[26:30,22:27].sum()<=6)
    if cleared:
        locked=False
    elif green.sum()>21 or (not locked and count>21):
        return None
    # 悬停本身不代表选中。已读清目标行数字和首通绿勾时，由原金边及全列唯一选中规则判定。
    # 没有绿勾的未选行仍可能是被悬停遮住的锁位，先让出该行重读。
    if hover and not active and not cleared:
        return None
    # 教学遮罩退去后未选中项的下边沿实测 112～120，远低于选中项的 675～955。
    if not active and (t>=0 and not 65<=top<=206 or b<=frame.shape[0] and bottom>=151 or l>=0 and left>=94):
        return None
    if points is not None:
        points.append((x,cy))
    return bool(active),bool(locked),bool(cleared)


# 2026 年 12 月 18 日国服 1920×1080 第四间。顺序依次为活动名、页面名、难度、回合栏、
# 首通栏、竞秘栏、开始按钮及其内框。最后两框不是两个不同的操作。
ROOM_BOXES=((96,32,200,66),(97,61,224,103),(1421,140,1561,176),(1450,177,1570,211),
            (1455,629,1569,667),(1458,765,1562,803),(1603,964,1733,1016),(1618,970,1718,1010))


def room_candidate(frame):
    """从原生关卡图取第一帧候选，仅供活动预览比较。必须另读整页，不能直接用于点击。"""
    if frame is None or frame.shape!=(1080,1920,3):
        return None
    # 优先看数字、锁和勾。非列表页不会触发额外的文字识别，纯色转场也跳过。
    state=read_rows(frame,None)
    if not state:
        return None
    # 八阶实机右侧的 VIII 常被识成 VII。档位只取左边连续行与唯一金框，
    # 其余只取双页名和开始按钮，档位与角色仍由完整列表及临按帧复核。
    boxes=ROOM_BOXES[:2]
    expected=(NAMES,("关卡选择",))
    page=geometry.sections(frame,(*boxes,_START))
    if not all(_heading(page,names,box) for names,box in zip(expected,boxes)):
        return None
    return page.safe() if _caption(page,("开始竞秘",),_START) else None


def ongoing_room(page,frame):
    """识别已有进度的左右分支，只返回右侧继续游戏。难度采用左边金框，避免 VIII 被读成 VII。"""
    if not page.has("当前进度","继续游戏") or page.dialog() or page.blocking_notice():
        return None
    if (not _heading(page.safe(),("关卡选择",),(94,66,224,106)) or not _heading(page,NAMES,(84,26,205,66))
            or page.has("放弃","领取","重置","是否","返回大厅","开始竞秘","确认","取消")):
        return None
    # 实机 9/12 时继续文字和进度稳定，但左侧的“结算”会漏读。只用其实际冲突否决，不要求出现。
    button=_caption(page,("继续游戏",),_CONTINUE) or geometry.locate(page,frame,("继续游戏",),_CONTINUE)
    settle=geometry.one(page,("结算",),(1510,968,1606,1012),minimum=0.)
    if not button or (settle and settle.x>=button.x):
        return None
    marks=[re.fullmatch(r"当前进度(\d{1,2})/(\d{1,2})",t.text) for t in page.labels
           if inside(t,(1574,899,1762,945)) and "当前进度" in t.text]
    if len(marks)!=1 or not marks[0]:
        return None
    current,total=map(int,marks[0].groups())
    state=read_rows(frame,button,page=page)
    if not same_role(page,state) or not 1<=current<=total:
        return None
    return Room(state.selected,state.available,button,state.cleared,(current,total),state.total,state.chapter,state.offset,state.points)


def regular_rounds(frame):
    """只供已验证的包厢页说明常规回合数。右侧文字漏读或数字冲突返回 0，不作开局许可。"""
    page=vision.frame_page(frame) or vision.Page(())
    label=_heading(page,("常规回合数",),(1445,165,1610,224),frame=frame)
    if not label or not label.bounds:
        return 0
    # 门外人大厅实拍标题中心 (1510,194)，右侧同行为轮数。下行 100 是窥秘度，不参与。
    cells=((1830,177,1881,211),(1842,176,1878,212),(1846,181,1881,207),(1849,178,1879,211))
    # 优先取同一行独立数字。标题和右侧数字可能分别平移，不能按标题位移再裁掉已定位数字。
    hits=[a for a in page.labels if a.bounds and inside(a,(1830,176,1881,212))
          and a.x>label.bounds[2] and a.bounds[1]<label.bounds[3] and a.bounds[3]>label.bounds[1]
          and re.fullmatch(r"[1-9][0-9]?",table_fields.clean(a))]
    if len(hits)>1:
        return 0
    if hits:
        # 已定位到同一行唯一完整数字，仅供提示。实际轮数始终由牌桌分母决定。
        if vision.PAGE_SCORE<hits[0].confidence<=1:
            return int(table_fields.clean(hits[0]))
        boxes=vision.digit_crops(frame,hits[0].bounds,margins=((1,1),(3,3),(5,4)))
    else:
        boxes=[area for cell in cells if (area:=position.shift(cell,label.x-1510,label.y-194))]
    if len(boxes)<2:
        return 0
    votes=[]
    for raw,quality in vision.words_at(frame,*boxes):
        word=unicodedata.normalize("NFKC",raw)
        # 单字 6、8 的实拍多在 0.41 至 0.50。至少两块一致且一块超过 0.45，
        # 两位数按完整字串核对。任何有依据的不同值都交给开局的真实分母裁定。
        if re.fullmatch(r"[1-9][0-9]?",word) and quality>=(.40 if len(word)==1 else .56):
            votes.append((int(word),quality))
    if hits and hits[0].confidence>=.56 and any(n!=int(table_fields.clean(hits[0])) for n,_ in votes):
        return 0
    if len(votes)<2 or len({n for n,_ in votes})!=1 or max(q for _,q in votes)<.45:
        return 0
    return votes[0][0]


def room(page,frame):
    """从关卡页读取当前角色的完整列表和已开放难度，返回可选关或接续的状态。"""
    if frame is None or frame.shape[:2]!=(1080,1920):
        return None
    if page.has("当前进度","继续游戏"):
        return ongoing_room(page,frame)
    if not _heading(page,("关卡选择",),(94,66,224,106)) or not _heading(page,NAMES,(84,26,205,66)):
        return None
    if (page.blocking_notice() or page.safe().has("消耗","领取","确定","取消","是否","确认","退出","放弃","解锁条件","结算")
            or sum(t.text=="开始竞秘" for t in page.labels)>1):
        raise RuntimeError("关卡页有确认、领取或多个目标，未开局")
    # 奖励标题和常规轮数只供说明。实际入口仍要核准本帧按钮、角色编号及三行或八行状态。
    start=_caption(page,("开始竞秘",),_START) or geometry.locate(page,frame,("开始竞秘",),_START)
    if not start:
        # 真实弱标签也可带动两个独立小框，两个原文都清楚才补证。
        weak=geometry.one(page,("开始竞秘",),_START,minimum=0.)
        score=_reread_score(frame,[(weak.x,weak.y,w,h,(weak.text,)) for w,h in ((50,20),(65,26))]) if weak and weak.bounds else None
        if score is None:
            return None
        start=vision.Label(weak.text,weak.x,weak.y,score,bounds=weak.bounds)
    # 档位以固定区域内的金框、勾、锁为准。样例八阶实机右侧标题丢失一个 I，
    # 但左侧数字宽度和金框均明确。后续选择仍会读取选中行，不会点击锁定项。
    state=read_rows(frame,start,page=page)
    return state if same_role(page,state) else None


def read_rows(frame,start,*,page=None):
    """从完整罗马数字主体投票定位首行。行距、字宽、唯一金框和连续解锁排除错行。"""
    if frame is None or frame.shape[:2]!=(1080,1920):
        return None
    l,t,r,b=position.expand((139,155,190,426))
    gray=cv2.cvtColor(frame[t:b,l:r],cv2.COLOR_BGR2GRAY)
    votes={}
    for threshold in (65,125):
        # I、II、III 的独立竖笔高度相同，闭运算只合并同一数字的相邻笔画。
        ink=(gray>threshold).astype(np.uint8)
        strokes=cv2.morphologyEx(ink,cv2.MORPH_CLOSE,np.ones((1,9),np.uint8))
        for x,y,w,h,n in cv2.connectedComponentsWithStats(strokes)[2][1:]:
            if not 29<=h<=38 or n<100:
                continue
            # 宽度只提供快速候选。字号变化时，再按原图中贯穿大半字高的独立竖笔数提名。
            # 仍须通过 _row 的原档字形和整列锁、勾、选中态复查，竖笔数本身不签发档位。
            bars=(ink[y:y+h,x:x+w].sum(axis=0)*2>h)
            stems=np.count_nonzero(bars & ~np.r_[False,bars[:-1]])
            for i,width in enumerate(WIDTHS[:3],1):
                if abs(w-width)>4 and (stems!=i or w>h):
                    continue
                dx,dy=int(l+x+w//2-164),int(t+y+h//2-center(i))
                if max(abs(dx),abs(dy))<=position.RADIUS+3:
                    # 连通域边沿抗锯齿的误差只回收到合法边界，最终仍逐行核验内部笔画。
                    offset=tuple(max(-position.RADIUS,min(position.RADIUS,v)) for v in (dx,dy))
                    votes.setdefault(offset,set()).add(i)
    matches={}
    role_pages=[]
    if page is not None and any(inside(t,(357,791,495,896)) and t.confidence>=.55
                                and re.fullmatch("0[1-6]",vision.decimal_text(t.text)) for t in page.labels):
        role_pages.append(page)
    for offset in sorted(votes,key=lambda v:-len(votes[v])):
        state=_rows_at(frame,start,offset,role_pages,source=page)
        if state:
            identity=(state.chapter,state.total,state.selected,state.available,state.cleared)
            if identity in matches:
                # 相同完整列表可由不同笔画投票命中。核对每行真实数字中心，不再对候选框另限 12 像素。
                prior=matches[identity]
                if any(not position.near(*a,*b) for a,b in zip(prior.points,state.points,strict=True)):
                    return None
            else:
                matches[identity]=state
    return next(iter(matches.values())) if len(matches)==1 else None


def _room_numbers(frame,page,offset,*,source=None):
    """编号与姓名被合成一行时，跟随本帧牌组说明或行框拆读编号，绝不用任务目标代填。"""
    # 库拉蒂的两行说明在实机下半行中心为 (526,952)，随左下卡一起移动。
    # 左侧行框提供另一种位移来源，允许说明换行、贴边截断或缺字。
    shifts={offset}
    # 局部识别可能只保留合并姓名，仍可用同一帧整页中的说明定位，不能借上一帧的偏移。
    labels=page.labels if source is None or source is page else (*page.labels,*source.labels)
    for label in labels:
        if vision.decimal_text(label.text)=="和26张羽毛牌" and label.confidence>=.55:
            delta=geometry.delta(label,526,952)
            if delta is not None:
                shifts.add(delta)
    # 两圈覆盖左下 01–06 的大字，内圈避开紧邻的人名。两个清晰读数冲突时留给上层补读。
    boxes=[position.shift(box,*shift) for shift in sorted(shifts)
           for box in ((357,791,495,896),(366,798,477,887))]
    valid=list(dict.fromkeys(box for box in boxes if box))
    words=vision.words_at(frame,*valid) if valid else ()
    def numbers(rows):
        return sorted({int(vision.decimal_text(word)) for word,score in rows
                       if score>=.55 and re.fullmatch("0[1-6]",vision.decimal_text(word))})
    # 保留原首读编号及所有反例。只在两圈都没有完整编号时才复核，不将期望角色传给模型。
    return numbers(words) or numbers(vision.ocr_review.reconsider(frame,box,first,pattern=r"0[1-6]")
                                    for box,first in zip(valid,words))


def _rows_at(frame,start,offset,role_pages,*,source=None):
    selected=available=cleared=0
    points=[]
    for number,width in enumerate(WIDTHS,1):
        flags=_row(frame,number,width,offset,points=points)
        if flags is None:
            if number==4 and selected and all(_row(frame,k,WIDTHS[k-1],offset) is None for k in range(5,9)):
                names={deck.role:k for k,deck in DECKS.items()}
                # 左下编号不随左侧行框的候选偏移变化。同一帧有清楚编号就复用，否则只做一次局部检测。
                if not role_pages:
                    role_pages.append(geometry.sections(frame,((357,791,495,896),(479,842,662,907))))
                page=role_pages[0]
                ids=[int(vision.decimal_text(t.text)) for t in page.labels if inside(t,(357,791,495,896))
                     and re.fullmatch("0[1-6]",vision.decimal_text(t.text)) and t.confidence>=.52]
                region=(479,842,662,907)
                def titles(view):
                    return [t for t in view.labels if inside(t,region) and t.text in names and t.bounds]
                roles=titles(page)
                if not roles and source is not None and source is not page:
                    roles=titles(source)
                if len(ids)>1 or len(roles)>1:
                    return None
                roles=[t for t in roles if vision.PAGE_SCORE<t.confidence<=1]
                if not ids:
                    # 姓名两次复读缺字时仍可拆读编号。清楚读到另一个角色则整帧作废。
                    role=roles[0] if roles else None
                    words=()
                    if role:
                        boxes=[(role.x-w,role.y-h,role.x+w,role.y+h) for w,h in ((91,32),(80,28))]
                        words=vision.words_at(frame,*boxes,names=tuple(names),minimum=np.nextafter(vision.PAGE_SCORE,1.))
                    if any(vision.PAGE_SCORE<q<=1 and text in names and text!=role.text for text,q in words):
                        return None
                    if not role or len(words)!=2 or not all(text==role.text and vision.PAGE_SCORE<q<=1 for text,q in words):
                        ids=_room_numbers(frame,page,offset,source=source)
                        if not ids:
                            return None
                chapters=set(ids)|{names[t.text] for t in roles}
                if len(chapters)!=1 or 1 in chapters:
                    return None
                return Room(selected,available,start,cleared,total=3,chapter=chapters.pop(),offset=offset,points=tuple(points))
            return None
        active,locked,done=flags
        if done:
            if number!=cleared+1:
                return None
            cleared=number
        if active:
            if locked or selected:
                return None
            selected=number
        if not locked:
            if number!=available+1:
                return None
            available=number
    return Room(selected,available,start,cleared,offset=offset,points=tuple(points)) if selected else None


def instruction(page):
    """核对首次关卡选择的两行教学，收起提示与真正开始是不同动作。"""
    hint=geometry.one(page,("点击开始竞秘",),(1130,945,1360,1025))
    if hint and _caption(page,("点击任意处继续",),(1110,1026,1380,1066)):
        return hint
    if page.has("点击开始","任意处继续"):
        raise Moving("开局提示未完整出现，未开始")
    return None


# 仅接受实机核对过的文字、按钮与上下关系。不能将“继续”当通用跳过键。
TIPS={
    "分数":("本回合对手取得的传闻价值","即可取得胜利",1110,227),
    "成对":("两张点数相同的手牌","成对牌型提供了更高的传闻价值",958,346),
    "同族":("同族牌型需由5张花色相同的手牌组成","2张花色相同的牌",638,654),
    "三张同色":("本轮手牌中，已有3张","花色相同的手牌",694,675),
    "双发":("刚才收买的知情者","对双发牌型有着强化效果",730,380),
    "生效顺序":("知情者的特殊能力会以从上到下的顺序生效","列知情者的位置",751,395),
}


def round_banner(page):
    """横幅标题仅作提示。错字时必须另有原位回合编号和继续原文，不能走无按钮的旧版点击。"""
    opening=page.has("回合开始")
    score=page.has("对手得分")
    if opening and score:
        return True
    return bool(page.has("点击空白处继续")
                and (opening or page.only(("回合开始",),(295,108,1640,700)))
                and (score or page.only(("对手得分",),(280,190,1660,874)))
                and sum(inside(t,(364,542,530,613)) and vision.PAGE_SCORE<t.confidence<=1
                        and bool(re.fullmatch(r"回合[0-9]{1,2}/[0-9]{1,2}",t.text)) for t in page.labels)==1)


def banner_labels(page,frame):
    """在回合横幅上补读同一处低分的继续文字，返回原页或已核实的新页，绝不合成缺失的按钮。"""
    if (frame is None or not page.has("点击空白处继续")
            or not (round_banner(page) or page.has("回合开始","竞秘成功","胜利奖励")
                    and page.has("对手得分","秘密线索"))):
        return page
    # 沿用小回合横幅底部的继续区。最终统计的提示位于更低处，不能只凭同名文字跨页点击。
    hits=[t for t in page.labels if t.text=="点击空白处继续" and inside(t,(870,929,1050,1002))]
    if len(hits)!=1 or not hits[0].bounds or vision.PAGE_SCORE<hits[0].confidence<=1:
        return page
    label=hits[0]
    # 只补原位弱提示，不从“继续”二字猜出整句。仍由调用方独立核对回合和按钮。
    boxes=[(label.x-w,label.y-h,label.x+w,label.y+h) for w,h in ((82,18),(90,22))]
    rows=vision.words_at(frame,*boxes,names=(label.text,),minimum=np.nextafter(vision.PAGE_SCORE,1.))
    if len(rows)!=2 or any(t!=label.text or not vision.PAGE_SCORE<q<=1 for t,q in rows):
        return page
    score=min(q for _,q in rows)
    return vision.Page(tuple(vision.Label(t.text,t.x,t.y,score,bounds=t.bounds) if t is label else t for t in page.labels))


_SHOP_TITLE=(435,206,590,287)


def shop_heading(page):
    """仅作桌边服务的补读线索，不能用作忽略价格或操作的凭据。"""
    return bool(page.has("桌边服务") or page.only(("桌边服务",),_SHOP_TITLE))


def shop_labels(page,frame):
    """标题可由普通页名和同店实物互证。下一回合仍须原文，拒绝同一位置的其他操作。"""
    if frame is None or not shop_heading(page):
        return page
    candidates=[t for t in page.labels if inside(t,_SHOP_TITLE) and
                (t.text=="桌边服务" or vision.page_word(t.text,t.confidence,("桌边服务",)))]
    if len(candidates)>1:
        raise Moving("桌边服务标题位置不唯一")
    title=page.only(("桌边服务",),_SHOP_TITLE)
    if not title:
        # 弱标题只定位原文字，仍须通过店内锚点和下方两个局部框。
        if len(candidates)!=1 or candidates[0].text!="桌边服务":
            return page
        title=candidates[0]
    if not page.exact(("桌边服务",),_SHOP_TITLE):
        # 原位标题有误时先找独立的店内说明。任何资源提示均留在原页给后续校验。
        if not page.has("知情者","火漆印章","更换","收买"):
            return page
        original=[t for t in page.labels if (t.x,t.y)==(title.x,title.y)]
        # 点开知情者详情后，出售按钮压住标题下沿，整页和局部均为“卓边服务”。
        # 持有分数、实际下一回合、火漆栏或本店下方的更换和格内标价联合证明同一商店。
        # 仅归一标题。出售、确认和其它资源提示保留，各动作另核真实目标。
        badge=any(re.fullmatch(r"知情者[0-9]{1,2}/[0-9]{1,2}",table_fields.clean(t))
                  and inside(t,(243,196,414,269)) for t in page.labels)
        known=(len(original)==1 and original[0].bounds and badge
               and vision.page_word(original[0].text,original[0].confidence,("桌边服务",))
               and page.exact(("下一回合",),table_fields.NEXT_ROUND)
               and page.has("火漆印章","更换") and any(_price_tag(t) for t in page.labels))
        score=original[0].confidence if known else _reread_score(
            frame,[(title.x,title.y,w,h,("桌边服务",)) for w,h in ((55,20),(61,23))])
        if score is None:
            return page
        if len(original)!=1 or original[0].text!=title.text and not vision.page_word(
                original[0].text,original[0].confidence,("桌边服务",)):
            return page
        page=vision.Page(tuple(vision.Label("桌边服务",t.x,t.y,score,bounds=t.bounds)
                               if t is original[0] else t for t in page.labels))
    left,top,right,bottom=table_fields.NEXT_ROUND
    hits=[t for t in page.labels if t.text=="下一回合"]
    local=[t for t in hits if inside(t,table_fields.NEXT_ROUND)]
    if len(hits)>1 or len(local)>1 or (local and local!=hits) or (hits and not local):
        raise Moving("桌边服务的下一回合控件尚未定位")
    if hits and hits[0].bounds and vision.literal_score(hits[0].text,hits[0].confidence):
        return page
    if not hits or not hits[0].bounds:
        if not page.has("知情者","火漆印章","更换","收买"):
            return page
        label=geometry.locate(page,frame,("下一回合",),table_fields.NEXT_ROUND)
        if not label:
            raise Moving("桌边服务尚未读到唯一的下一回合")
    else:
        label=hits[0]
    score=label.confidence if label.bounds and vision.literal_score(label.text,label.confidence) else _reread_score(
        frame,[(label.x,label.y,w,h,("下一回合",)) for w,h in ((49,18),(53,21))])
    if not inside(label,table_fields.NEXT_ROUND) or score is None:
        raise Moving("桌边服务的下一回合提示不稳定，未输入")
    button=vision.Label(label.text,label.x,label.y,score,bounds=label.bounds)
    return vision.Page(tuple(t for t in page.labels if not hits or t is not hits[0])+(button,))


def shop_transition(page):
    """仅询问是否处于桌边过场，保留无需清理后文字的调用接口。"""
    return _shop_transition(page,None)


def stable_shop_content(page):
    """一次筛出本帧货架价签。过场返回空，静止帧仍须由调用方检查弹层、资源和目标。"""
    content=shop_content(page)
    return None if _shop_transition(page,content) else content


def _shop_transition(page,content):
    """识别桌边过渡帧。仅货架价签尚在、导航未恢复时原地等待，不据此继续或购买。"""
    if not page.has("购买") or not (shop_heading(page) or page.has("知情者","火漆印章")):
        return False
    # 完整导航出现时仍必须严格核对，弹窗、费项和其他位置的购买不得当成动画。
    others=shop_content(page) if content is None else content
    if not others.has("购买"):
        return False
    prices=[t for t in page.labels if "购买" in t.text]
    # 临按帧会把购买前的票据图案并入短价签。只在桌边标题、导航、持有栏均在时
    # 允许不完整的格内价签交给公共补读，不删除为有效商品，不根据它授权购买。
    full_store=(page.exact(("桌边服务",),_SHOP_TITLE)
                and page.exact(("下一回合",),table_fields.NEXT_ROUND)
                and page.has("知情者","火漆印章") and not page.blocking_notice())
    for t in prices:
        if _price_tag(t,transition=True):
            continue
        if not full_store or not _blurred_ticket(t):
            return False
    retained=vision.Page(tuple(t for t in page.labels if t not in prices)).safe()
    if retained.has("是否","确认","取消","支付","消耗","行程","领取","兑换","确定","补充","登录"):
        raise vision.ResourcePrompt("货架过渡中出现资源或确认提示，未继续")
    return True


def _blurred_ticket(label):
    """只把已确认店面中的格内短价签交给重读。数字、票据和购买字样可能粘在任意一侧。"""
    if not any(inside(label,(x-95,y-42,x+95,y+42)) for x in (873,1416) for y in (478,700)):
        return False
    line=unicodedata.normalize("NFKC","".join(label.text.split()))
    # 与交易回执采用同一格内范围。这里只能使该帧作废，不算识别成功，也不发出输入。
    return ("购买" in line and len(line)<=9 and not any(s in line for s in (
            "确认","确定","是否","立即","支付","充值","兑换","补充","消耗","行程","精力",
            "铁币","取消","登录","元","¥","使用","不足","提示","领取","退出","放弃","验证")))


def _price_tag(label,*,transition=False):
    """只认实测两列两行内的票据和购买文字。过渡帧可容许残缺价签，绝不据此核价或发出购买。"""
    if not any(inside(label,(x-75,y-25,x+75,y+25)) for x in (873,1416) for y in (478,700)):
        return False
    # 5/购买、3一购买、8◆购买等均来自数字和紧邻的票据图案。其他文字留给弹窗检查。
    line=unicodedata.normalize("NFKC","".join(label.text.split()))
    if transition and re.fullmatch(r"[0-9一|I/丨.·]{0,5}购买",line):
        return True
    return bool(re.fullmatch(r"(?:[0-9]{1,3}[一|I/丨.·◆◇]?)?购买",line))


def shop_content(page):
    """仅在桌边服务页排除四件商品下面的价格字样，保留其余购买、确认、支付及异常提示。"""
    if not (page.exact(("桌边服务",),_SHOP_TITLE) and page.exact(("下一回合",),table_fields.NEXT_ROUND)):
        return page
    # 票根可能和邻格价格粘成“自3|购买”。完整货架上把这类格内价签留给各格单独核价。
    # 不改原始标签，更不能从这里推断本格价格或购买成功。
    def shelf_tag(t):
        if _price_tag(t):
            return True
        if not _blurred_ticket(t):
            return False
        word=unicodedata.normalize("NFKC","".join(t.text.split()))
        return bool(re.fullmatch(r".?[0-9]{1,3}[一|I/丨.·◆◇]?购买",word))
    return vision.Page(tuple(t for t in page.labels if not shelf_tag(t)))


def table_view(page):
    """普通牌桌复核专用。桌边或价签淡出只能使本帧作废，不能用去掉价签的页授权输入。"""
    # 教学正文会提到“桌边服务”。只有价签才需要额外分流，无价签仍走原页面判断。
    if not page.has("购买"):
        return page.safe()
    page.check_update()
    content=stable_shop_content(page)
    if content is None:
        return None
    if shop_heading(page):
        # 完整教学的“确定”、费用说明或指定印章文案不属于新支付。仅丢弃本帧，绝不穿透选牌。
        if not page.has("登录") and (guide_topic(page) and guide(page)
                                   or page.has("现在让我们购买火漆印章") and tutorial_shop(page)):
            return None
        # 转场以外仍有购买文字时必须保留完整保护，只在本帧标题和导航实读后排除价签。
        clean=content.safe()
        if clean.has("是否","支付","取消","确认","消耗","行程","领取","确定","登录") or clean.blocking_notice():
            raise vision.ResourcePrompt("桌边服务有其他操作或账户提示，未继续牌桌操作")
        return None
    return page.safe()


def tutorial_shop(page):
    """识别第一次桌边服务的指定教学。只返回被动的下一回合入口，不点商品。"""
    note=_caption(page,("现在让我们购买火漆印章",),(745,358,869,415))
    if (not note or not page.has("趋光") or not page.has("将最多3张选定传闻转换为月牙花色")
            or not _caption(page,("火漆印章0/2",),(1510,398,1720,474))
            or not page.only(("桌边服务",),(435,206,590,287))):
        return None
    clean=shop_content(page).without_controls(note)
    if clean.blocking_notice() or clean.safe().has("是否","消耗","领取","取消","确定","确认","退出","放弃","行程","提交","解锁"):
        return None
    return clean.only(("下一回合",),(1130,928,1273,996))


# 前三回合共有四个强制教学项目，每项在整局内只允许操作一次。数值为本局余额、标价、项目简称。
LESSON_ITEMS={"seal":("24","2","趋光"),"lager":("33","3","双料拉格"),
              "crown":("42","9","默契之冠"),"moon":("33","8","金月之冠")}


def lesson_balance(frame,shift,amount,*,seal=False):
    """教学购买和到账共用同票根实测字形。高分异值优先否决，不从应付额反推。"""
    dx,dy=shift
    wide=(365,65,23,20) if seal else (364,65,19,14)
    fields=[position.shift((x-w,y-h,x+w,y+h),dx,dy) for x,y,w,h in (wide,(364,65,17,16))]
    ink=shelf._balance_bounds(frame,364,65,shift)
    if ink:
        l,t,r,b=ink
        fields=[box for box in fields if box and box[0]<=l and box[1]<=t and r<=box[2] and b<=box[3]]
        if len(fields)<2:
            fields=list(vision.digit_crops(frame,ink))
    if not all(fields) or len(set(fields))<2:
        return False
    rows=vision.words_at(frame,*fields)
    values=[vision.decimal_text(text) for text,q in rows if q>=.65]
    return len(values)>=2 and set(values)=={amount}


def lesson_item(page,frame,item):
    """核对最初三回合的强制教学道具。要求教学指引、指定本局线索余额、标价、图标与格位全对。"""
    if frame is None:
        return None
    if page.blocking_notice():
        return None
    if item not in LESSON_ITEMS:
        raise ValueError("不是已核实的教学道具")
    page=shop_labels(page,frame)
    balance,price,name=LESSON_ITEMS[item]
    # 第三回合第二个知情者位于右侧，相对左列横向平移 540 像素，单独核对名称、效果和顺序。
    slot={"lager":2,"moon":1}.get(item,0)
    from . import market
    place=market._grid(page,frame)[slot]
    wallet_shift=shelf.wallet_offset(page,frame)
    if not place or wallet_shift is None:
        return None
    dx,dy=place
    wx,wy=wallet_shift
    def same_slot(names,box):
        l,t,r,b=box
        # 货架已按独立票根分行。只补同格标题或效果，不在相邻同名拉格中选最近的一格。
        area=(l+dx,t+dy,r+dx,b+dy)
        labels=[a for a in page.labels if a.text in names and area[0]<=a.x<=area[2] and area[1]<=a.y<=area[3]]
        if not labels:
            labels=[a for a in vision.sections(frame,(area,)).labels if a.text in names]
        return len(labels)==1 and labels[0].bounds and vision.PAGE_SCORE<labels[0].confidence<=1
    if item in ("crown","moon"):
        clean=shop_content(page).safe()
        prompts=[t for t in page.labels if "收买" in t.text and vision.PAGE_SCORE<t.confidence<=1
                 and inside(t,(730+540*slot,370,965+540*slot,408))]
        if len(prompts)!=1:
            return None
        guide="".join(t.text for t in sorted(page.labels,key=lambda t:t.x)
                      if inside(t,(730+540*slot,370,965+540*slot,408))
                      and ("收买" in t.text or name in t.text or t.text in ("点击","」","』"))
                      and abs(t.y-prompts[0].y)<=22 and vision.PAGE_SCORE<t.confidence<=1)
        effect="月牙花色传闻计分时" if item=="moon" else "打出的传闻包含双发类型"
        count="知情者1/5" if item=="moon" else "知情者0/5"
        if (guide not in (f"点击收买「{name}」",f"点击收买「{name}』",f"点击收买『{name}』")
                or clean.has("是否","消耗","取消","确认","领取","退出","放弃","提交")
                or not page.only(("桌边服务",),(435,206,590,287))
                or not page.only(("下一回合",),(1130,928,1273,996))
                or not same_slot((name,),(590,285,702,332))
                or not same_slot((effect,),(595,321,805,356))
                or not page.only((count,),(261,202,402,264))):
            return None
    elif item=="lager":
        # 左侧上下两个商品都叫双料拉格，教学箭头只指向第二格，固定价格 3 则局内线索。
        note=_caption(page,("点击购买",),(820,586,902,637))
        if (not note or not (800+dx<=note.x<=930+dx and 343+dy<=note.y<=441+dy)
                or not page.only(("桌边服务",),(435,206,590,287))):
            return None
        clean=shop_content(page).without_controls(note).safe()
        if (clean.has("是否","消耗","取消","确认","领取","退出","放弃","提交")
                or not page.only(("下一回合",),(1130,928,1273,996))
                or not same_slot(("双料拉格",),(596,286,708,331))
                or not same_slot(("提升双发等级，+20传闻+2可信度",),(637,323,844,360))
                or not page.only(("火漆印章0/2",),(1510,398,1720,474))):
            return None
    else:
        if not tutorial_shop(page) or not _caption(page,("「趋光」","「趋光』","「趋光","『趋光』"),(930,354,1021,420)):
            return None
    x,y=892+dx,477+dy
    # 先看原格所有独立数字和合并价签。教学额度是上限，不能按预设数额从冲突中选一个。
    for mark in page.labels:
        if abs(mark.y-y)>25:
            continue
        raw=table_fields.clean(mark)
        if not (820<=mark.x-dx<=854 and raw.isdigit()
                or abs(mark.x-873-dx)<=75 and re.fullmatch(r"[0-9]+[一|I/丨.·◆◇]?购买",raw)):
            continue
        if shelf.printed_price(frame,raw,835+dx,y)!=int(price):
            raise vision.ResourcePrompt("教学本格价签与原额度冲突，未使用线索")
    if (any(vision.decimal_text(t.text)!=balance for t in shelf.wallet_labels(page,frame))
            # 同格合并价签已核数字和分隔线，仍需下方独立双框购买原文和币种。
            or any(not _price_tag(t) for t in page.labels if 859<t.x-dx<928 and abs(t.y-y)<16)
            or page.has("精力","货币","古董币","铁币","商店","支付","补充","确定","解锁","行程","兑换")):
        return None
    if (not lesson_balance(frame,wallet_shift,balance,seal=item=="seal")
            or not reread(frame,[(x,y,27,15,("购买",)),(x,y,25,15,("购买",))])):
        return None

    def same(a,b):
        """以归一化相关度比较同帧同一标志，允许图标尺寸和教学区域亮度不同。"""
        # 纯色模板在 OpenCV 的归一化相关系数模式中可能得到 1，先拒绝无对比度或近纯色的输入。
        if min(float(a.std()),float(b.std()))<12:
            return 0.
        first=cv2.resize(a,(26,34),interpolation=cv2.INTER_LINEAR)
        second=cv2.resize(b,(26,34),interpolation=cv2.INTER_LINEAR)
        return float(cv2.matchTemplate(first,second,cv2.TM_CCOEFF_NORMED)[0,0])

    # 与普通货架一致，两个完整 28 像素价签均含两位数字空间。窄框可能把 10 截成 1。
    wallet=shelf.wallet(frame,wallet_shift,int(balance))
    if wallet is None or not position.shift((302,49,389,81),wx,wy):
        return None
    tags=[frame[y-14:y+14,x0+dx:x0+28+dx] for x0 in (822,821)]
    reads,_=vision.reader().text_recognizer([np.hstack(pair) for tag in tags
            for pair in ((tag,wallet),(wallet,tag))])
    if reads is None or len(reads)!=4:
        return None
    expected=(price+balance,balance+price)*2
    words=[unicodedata.normalize("NFKC","".join(raw.split())) for raw,_ in reads]
    if any(q>=.65 and text.isdigit() and text!=want for text,(_,q),want in zip(words,reads,expected)):
        raise vision.ResourcePrompt("教学价签与余额拼读冲突，未使用线索")
    if (tuple(words)!=expected or any(q<.55 for _,q in reads)
            or any(max(reads[i][1],reads[i+2][1])<.65 for i in (0,1))):
        return None
    # 前两项价格与余额首位一致，实测相关度为 0.92、0.87。第三项为 9，要独立看清上半闭环和右侧笔画。
    # 票据也须与局内红色线索同形，实测相关度 0.94。不能从余额直接猜价格。
    gray=cv2.cvtColor(frame,cv2.COLOR_BGR2GRAY)
    red=cv2.subtract(frame[:,:,2],frame[:,:,0])
    value=gray[y-7:y+7,832+dx:841+dx]
    # 保留原手工笔画判别区。票根和数字有相对抖动时先框整字，再归一到实拍 9×14。
    digit=vision.light_number_bounds(frame,(827+dx,y-12,846+dx,y+12),floor=103)
    if digit:
        l,t,r,b=digit
        if 6<=r-l<=12 and 10<=b-t<=18 and not (832+dx<=l<r<=841+dx and y-7<=t<b<=y+7):
            value=cv2.resize(gray[t:b,l:r],(9,14),interpolation=cv2.INTER_AREA)
    other=same(gray[57+wy:72+wy,365+wx:375+wx],value)
    icon=red[y-10:y+10,805+dx:826+dx]
    if same(red[49+wy:81+wy,302+wx:335+wx],icon)<.86 or np.count_nonzero(icon>27)<102:
        return None
    if item=="crown":
        mask=value>103
        if (not 52<=mask.sum()<=78 or mask[1:6,3:5].sum()>2 or mask[2:7,6:8].sum()<8
                or mask[8:,0:2].sum()>2 or mask[9:,2:6].sum()<5):
            return None
    elif item=="moon":
        # 右侧格子实机价格为 8，要求上下两端各有双侧笔画，低对比度或缺失数字不触发。
        mask=value>145
        if (not 58<=mask.sum()<=82 or value.std()<18
                or any(mask[y0:y0+4,x0:x0+3].sum()<4 for y0 in (1,9) for x0 in (0,6))):
            return None
    elif same(gray[57+wy:72+wy,352+wx:362+wx],value)<.85 or (other<.85 if item=="lager" else other>.45):
        return None
    target=shelf.purchase_text(page,frame,place)
    return (vision.Label(f"教学·{price}则秘密线索换{name}",target.x,target.y,bounds=target.bounds)
            if target else None)


def lesson(page):
    """识别实机牌桌的首次引导。未知提示遮罩必须停在原处，不能把下方牌桌当作可玩状态。"""
    if page.has("不同牌型将提供不同的基础传闻") and page.has("获取更高的传闻价值"):
        if page.safe().has("是否","领取","购买","消耗","取消","确认","重试","结算"):
            raise RuntimeError("牌型表出现其他选项，未继续")
        if (not page.has("族中秘闻") or not page.has("四家族") or not page.has("三二互证")
                or not page.only(("出牌次数",),(1100,270,1315,328))):
            raise Moving("牌型表尚未读齐")
        close=_caption(page,("点击空白处继续",),(872,938,1048,1000))
        if not close:
            raise Moving("牌型表尚未出现继续提示")
        return "教学·关闭牌型",close
    if not page.has("点击任意处继续"):
        return None
    page=shop_content(page)
    # 唯一含“结算”的说明正文在额外线索教学，实际结算操作始终不能通过。
    extra="每拥有5则秘密线索，可在结算时额外获得1则秘密线"
    if (page.safe().has("确定","取消","是否","确认","领取","消耗","退出","放弃","行程")
            or any("结算" in t.text and t.text!=extra for t in page.labels)):
        raise RuntimeError("教学提示与其他选项冲突，未操作")
    if sum(t.text=="点击任意处继续" for t in page.labels)!=1:
        raise Moving("教学的继续提示正在变化")
    # 第二包厢初次开局右上说明会遮挡“回合”二字。逐个核对提示、两侧空槽、完整手牌和首手按钮，
    # 只点下方继续文字，绝不点击被遮住的观察图标或出牌区。
    if (_caption(page,("点击此处可以观察竞秘者",),(1584,102,1644,142))
            and _caption(page,("知情者0/5",),(277,124,369,163))
            and _caption(page,("火漆印章0/2",),(1555,325,1668,366))
            and _caption(page,("8/8",),(930,988,990,1023))
            and _caption(page,("出牌(4)","出牌（4）"),(1195,670,1258,712))
            and _caption(page,("弃牌(4)","弃牌（4）"),(661,670,720,712))):
        hint=_caption(page,("点击任意处继续",),(1584,163,1644,198))
        if hint:
            return "教学·观察竞秘者",hint
    # 第三回合是解释知情者效果的气泡，头像边框压住“桌边服务”底部，另核对两张皇冠与数量。
    if (page.has("桌边服务中，偶尔会出现情绪化的知情者") and page.has("普通知情者拥有更强力的效果")
            and _caption(page,("知情者0/5",),(269,205,394,259))
            and _caption(page,("默契之冠",),(584,287,708,332))
            and _caption(page,("金月之冠",),(1128,287,1254,332))
            and page.only(("下一回合",),(1120,936,1294,1005))):
        hint=_caption(page,("点击任意处继续",),(646,97,746,144))
        if hint:
            return "教学·知情者",hint
    if (page.only(("桌边服务",),(435,206,590,287)) and page.only(("下一回合",),(1130,928,1273,996))
            and (_caption(page,("更换",),(690,930,813,996)) or _caption(page,("52/52",),(1496,987,1609,1041)))):
        hint=_caption(page,("点击任意处继续",),(898,884,1030,938))
        if hint and page.has("回合结束后，将进入桌边服务") and page.has("拉格汽水，强化你的牌组"):
            return "教学·桌边服务",hint
    # 第一小回合只有自动增加的局内线索。屏幕同时有两种“继续”，先处理上层的教学。
    if (_caption(page,("竞秘成功",),(361,483,548,558)) and _caption(page,("回合1/6",),(374,552,527,613))
            and page.has("胜利奖励") and page.has("秘密线索") and page.has("剩余出牌次数")
            and _caption(page,("点击空白处继续",),(869,939,1050,1005))):
        hint=_caption(page,("点击任意处继续",),(744,387,1175,773))
        if hint and page.has("战胜对手后，可获得秘密线索"):
            return "教学·胜利线索",hint
        if (hint and _caption(page,(extra,),(852,529,932,571)) and page.has("最多可额外获得5则")
                and inside(hint,(863,621,909,653))):
            return "教学·额外线索",hint
    if page.has("回合") and page.has("知情者","火漆印章") and page.has("出牌","弃牌"):
        for kind,(first,second,x,y) in TIPS.items():
            button=_caption(page,("点击任意处继续",),(x-34,y-20,x+34,y+20))
            # 同族教程把继续文字放在指引上方，正文可以在其下两行。
            if not button:
                continue
            nearby=vision.Page(tuple(t for t in page.labels if inside(t,(x-358,y-190,x+358,y+142))
                                     and vision.PAGE_SCORE<t.confidence<=1))
            if button and nearby.has(first) and nearby.has(second):
                return "教学·"+kind,button
    raise Moving("尚未核实牌桌引导，未向下方界面输入")


def marked(frame,faces,raised,*,seal=False):
    """逐张核对教学遮罩下的实际牌角、花色和高低。faces 要求与原定牌序完全一致，raised 从 1 起算。"""
    from modules.vine.strategy import hand_vision as recog
    # 只校正实测约 65% 亮度的教学遮罩，普通牌桌不能走此分支。屏幕左右白边分别为 529 和 1409。
    rgb=cv2.cvtColor(cv2.convertScaleAbs(frame,alpha=1.54),cv2.COLOR_BGR2RGB)
    rgb,_,_=recog.teaching(rgb,529,1409,761 if seal else 809,raised=raised)
    band=recog._hand_band(rgb)
    for i,face in enumerate(faces,1):
        x=529+110*(i-1)
        top=recog.card_top(band,x)
        high=i in raised
        if seal and i==8 and face=="7F" and not high:
            # 教学气泡的金边遮住羽毛下半截，只取上方 y=808..845 的完整绿色纹样。
            value,q=recog.rank(recog.glyph(rgb,x,top),recog.templates())
            h,s,v=cv2.split(cv2.cvtColor(rgb[top+47:top+84,x+12:x+98],cv2.COLOR_RGB2HSV))
            color=(s>=77)&(v>60)
            if value!="7" or q<.8 or color.sum()<160 or ((h[color]>=40)&(h[color]<=90)).mean()<.84:
                return False
            continue
        if not any(recog._matches_corner(rgb,x,top,face,recog.templates(),large,raised=high)
                   for large in ((True,False) if high else (False,))):
            return False
    return True


# 首次教学按花色排序后依次为月牙 A、J，蔷薇 K、Q、9，雪花 10、8 及羽毛 7。
ORDERED=("AM","JM","KR","QR","9R","TS","8S","7F")
MOONS=("AM","KM","QM","JM","9M","TS","8S","7F")


def second_lesson(page,frame):
    """在教学的第二回合分辨固定的排序、选牌等提示，未通过回合与计分验证时不输入。"""
    hint=(_caption(page,("刚刚购买的「趋光」火漆印章，能够改变手牌花色，",),(1138,219,1280,277))
          if page.has("刚刚购买","趋光","能够改变手牌花色","尝试点击使用") else None)
    if not (hint or page.has("将手牌按花色排序","点击使用","组成同族牌型")
            or page.has("点击出牌") and page.has("回合2/6")):
        return None
    # 历史描述中的“购买”只排除这一行，其他任何购买字样一律中止。
    if (frame is None or page.has("是否","取消","确认","领取","退出","确定","消耗","行程","结算")
            or not _caption(page,("回合2/6",),(1620,56,1756,112))
            or not _caption(page,("对方:225",),(1739,126,1877,190))
            or not _caption(page,("我方:0",),(1511,131,1658,180))):
        raise Moving("第二回合的教学计分未稳定")
    if not hint:
        page.safe()
    elif not hint.bounds or not _caption(page,("让我们来尝试点击使用它。",),(1000,259,1150,322)):
        raise Moving("第二回合购买说明尚未读全")
    if not hint and page.has("选择5张相同族色的手牌") and page.has("组成同族牌型"):
        # 程序仅在教学点亮的五张月牙牌全部相符后选第一张。实机教学会自行抬起整个组合。
        from modules.vine.strategy import hand_vision as recog
        rgb=cv2.cvtColor(frame,cv2.COLOR_BGR2RGB)
        rgb,dx,dy=recog.teaching(rgb,529,1082)
        band=recog._hand_band(rgb)
        if (_caption(page,("火漆印章0/2",),(1535,310,1694,387))
                and all(recog.teaching_corner(rgb,band,x,face) is not None
                        for x,face in zip(range(529,1039,110),MOONS[:5]))):
            return "教学·五张月牙",vision.Label("月牙A",584+dx,recog.card_top(band,529)+90+dy)
    if (not hint and _caption(page,("点击出牌",),(1160,552,1298,623)) and page.has("同族1级")
            and _caption(page,("出牌(4)",),(1152,660,1304,722))
            and marked(frame,MOONS,{1,2,3,4,5})):
        return "教学·打出同族",_caption(page,("出牌(4)",),table_fields.PLAY)
    if hint and _caption(page,("让我们来尝试点击使用它。",),(1000,259,1150,322)):
        # 图标位于 x=1608 的第一枚印章槽。四周亮框和白纸中央的深红色蜡印须同时存在。
        b,g,red=cv2.split(frame)
        box=(1577,218,1639,316)
        wax=geometry.counts((red>g*1.6)&(red>b*1.5)&(red>74),box)
        white=geometry.counts(frame.min(2)>172,box)
        size=62*98
        valid=(wax>.38*size)&(wax<.65*size)&(white>.22*size)&(white<.50*size)
        offsets=geometry.offsets(valid,wax+white)
        if len(offsets)==1 and marked(frame,ORDERED,set()):
            dx,dy=offsets[0]
            if page.without_controls(hint).safe().blocking_notice():
                raise vision.ResourcePrompt("趋光教学被其他提示遮挡")
            return "教学·打开趋光",vision.Label("趋光",1608+dx,260+dy)
    if hint:
        raise Moving("尚未核实趋光图案和本手牌，未操作")
    # 使用和出售上下相距 55 像素。只认下方的使用字样、指引气泡和转换月牙花色的说明。
    if (_caption(page,("点击使用",),(1556,462,1671,526))
            and _caption(page,("月牙花色",),(1298,446,1424,518))
            and page.has("将最多3张选定") and page.has("转换为")
            and page.only(("使用",),(1580,388,1641,425))
            and (control:=_small_button(page,frame,"使用",1611,405))
            and marked(frame,ORDERED,set())):
        return "教学·使用趋光",control
    # 第一次排序只点左下角点数，出现花色后不能再次触发。
    if (page.has("更罕见的同族牌型") and page.has("点击排序")
            and _caption(page,("火漆印章1/2",),(1535,310,1694,387))
            and page.only(("点数",),(305,872,404,930))
            and (control:=_small_button(page,frame,"点数",354,898))):
        return "教学·花色排序",control
    raise Moving("花色排序教程尚未稳定")


def _small_button(page,frame,text,x,y):
    label=geometry.one(page,(text,),(x-40,y-22,x+40,y+22))
    if text in ("点数","花色") and label and label.bounds and vision.PAGE_SCORE<label.confidence<=1:
        return label
    if label and reread(frame,[(label.x,label.y,w,h,(text,)) for w,h in ((23,18),(26,16))]):
        return label
    return None


def _lit(frame,button,confirm=False):
    if confirm:
        x,y=button.x,button.y
        tile=geometry.crop(frame,(x-119,y-18,x+109,y+13),(0,0))
        return tile is not None and (tile.mean(2)>149).mean()>=.84
    x,y=button.x,button.y
    tile=geometry.crop(frame,(x-109,y-19,x+73,y+20),(0,0))
    return tile is not None and (tile.min(2)>172).mean()>.45


def seal_hand(page,frame):
    """教学印章的专属选牌页不显示双方分数，核实完整说明和亮起的三张蔷薇牌。"""
    if not page.has("月牙花色"):
        return None
    commit=_caption(page,("点击确定",),(1140,865,1278,930))
    if not (page.has("选择3张手牌，将它们变化为月牙花色") or commit):
        return None
    cancel=geometry.one(page,("取消",),(647,966,778,1010))
    confirm=geometry.one(page,("确认",),(1165,969,1255,1009),minimum=.55)
    if (frame is None or page.safe().has("是否","消耗","行程","领取","结算","支付","退出","放弃","出售")
            or any("确定" in t.text and not (commit and commit.same_detection(t)) for t in page.labels)
            or not _caption(page,("将最多3张选定传闻转换为月牙花色",),(851,600,1080,658))
            or not _caption(page,("知情者0/5",),(256,106,406,186))
            or not cancel or not confirm or not cancel.bounds or not confirm.bounds or cancel.x>=confirm.x
            or sum("确认" in t.text or "取消" in t.text for t in page.labels)!=2):
        raise Moving("等待印章教学选牌画面")
    def checked(name,target):
        # 只有已核实的转花或三张指定牌能走到这里。标题、确认、取消与当前亮牌必须是同一页。
        if page.without_controls(cancel,confirm).safe().blocking_notice():
            raise vision.ResourcePrompt("印章选牌页另有提示，未继续")
        return name,target
    if commit:
        # 教学提示叫“点击确定”，但实机按钮写的是“确认”。核对全部八张及三个抬起位置后只允许转花。
        if (page.has("选择3张手牌") or not marked(frame,ORDERED,{3,4,5},seal=True)
                or not (control:=_small_button(page,frame,"确认",1210,989))
                or not _lit(frame,control,True)):
            raise Moving("月牙转花的三张牌还未核实，未确认")
        return checked("教学·转成月牙",control)
    # 这里点中最左侧亮牌，只允许指定的三张蔷薇牌亮起，不能选中其他花色。
    from modules.vine.strategy import hand_vision as recog
    rgb=cv2.cvtColor(frame,cv2.COLOR_BGR2RGB)
    rgb,dx,dy=recog.teaching(rgb,744,1083,761)
    band=recog._hand_band(rgb)
    if all(recog.teaching_corner(rgb,band,x,face,761) is not None
           for x,face in zip((749,859,969),("KR","QR","9R"))):
        return checked("教学·选择转花手牌",vision.Label("蔷薇K",804+dx,recog.card_top(band,749)+90+dy))
    raise Moving("转换牌的顺序或花色不符")


DISCARD_HAND=("AR","KR","QR","JS","TS","9S","8F","7F")
DISCARD_LINE="现在，让我们丢弃其余手牌，重新抽取，尝试凑出同"


def discard_tip(page,frame):
    """第三回合只按固定的弃牌教学操作。这里的“重新抽取”仅指从本副牌补五张，不能泛化为抽卡。"""
    # 现场复读有时漏掉“凑”。只放行这个完整的句子变体，后文、回合和五张真实牌角仍逐一比对。
    if not page.has("丢弃其余","重新抽取","族牌型。","点击弃牌"):
        return None
    hint=_caption(page,(DISCARD_LINE,DISCARD_LINE.replace("凑","")),(1030,682,1239,720))
    if not hint and not page.has("点击弃牌"):
        return None
    # 只剔除位于上方特定矩形的那句完整说明，所有其他资源字样仍留给安全检查。
    if (frame is None or page.has("是否","取消","确认","领取","退出","确定","消耗","行程","结算")
            or not _caption(page,("回合3/6",),(1620,56,1756,112))
            or not _caption(page,("对方:300",),(1739,126,1877,190))
            or not _caption(page,("我方:0",),(1511,131,1658,180))
            or not _caption(page,("弃牌(4)",),(627,662,751,725))):
        raise Moving("等待第三回合的指定教学")
    if hint and _caption(page,("族牌型。",),(824,718,985,756)):
        from modules.vine.strategy import hand_vision as recog
        rgb=cv2.cvtColor(frame,cv2.COLOR_BGR2RGB)
        rgb,dx,dy=recog.teaching(rgb,852,1409)
        band=recog._hand_band(rgb)
        # 只亮起右侧五张，白框左缘比第 4 张的牌角向左 7 像素。
        if all(recog.teaching_corner(rgb,band,x,face) is not None
               for x,face in zip(range(859,1300,110),DISCARD_HAND[3:])):
            if not hint.bounds or page.without_controls(hint).safe().blocking_notice():
                raise vision.ResourcePrompt("弃牌说明被其他提示遮挡")
            return "教学·选中末五张",vision.Label("雪花J",914+dx,recog.card_top(band,859)+90+dy)
    if hint:
        raise Moving("第三回合指引或五张亮牌不完整")
    page.safe()
    if (_caption(page,("点击弃牌",),(635,552,751,625)) and _caption(page,("连环1级",),(910,88,1010,133))
            and marked(frame,DISCARD_HAND,{4,5,6,7,8})):
        return "教学·弃掉末五张",_caption(page,("弃牌(4)",),(627,662,751,725))
    raise Moving("指定弃牌尚未核实")


PAIR_HAND=("AM","AR","KM","KR","TM","9R","8M","7R")
PAIR_AGAIN=("AM","AR","KM","KR","QR","JR","TM","9M")


def pairs_tip(page,frame):
    """第四、五回合双发教学，必须核实两个知情者、目标分与实际牌组，不能跨回合复用。"""
    if not (page.has("现在点击排序，让手牌按点数进行排序","现在让我们打出双发牌型","再次尝试打出双发牌型")
            or page.has("回合4/6","回合5/6") and page.has("点击出牌")):
        return None
    fifth=bool(_caption(page,("回合5/6",),(1620,56,1756,112)))
    if (frame is None or page.safe().has("是否","取消","确认","领取","退出","确定","消耗","行程","结算")
            or not _caption(page,("回合5/6" if fifth else "回合4/6",),(1620,56,1756,112))
            or not _caption(page,("对方:1500" if fifth else "对方:1000",),(1739,126,1877,190))
            or (fifth and crown_order(frame)!="金蓝")
            or not _caption(page,("我方:0",),(1511,131,1658,180))
            or not _caption(page,("知情者2/5",),(266,103,389,183))):
        raise Moving("等待双发教学计分稳定")
    if (_caption(page,("现在点击排序，让手牌按点数进行排序。",),(653,863,787,931))
            and page.only(("花色",),(301,867,411,931))
            and (control:=_small_button(page,frame,"花色",354,898))):
        return "教学·点数排序",control
    text="现在让我们再次尝试打出双发牌型" if fifth else "现在让我们打出双发牌型"
    if _caption(page,(text,text+"。"),(686,701,795,759)):
        # 第四回合只亮起月牙和蔷薇的 A、K 两对。其余手牌仍在教学遮罩下，不参与选择。
        from modules.vine.strategy import hand_vision as recog
        rgb=cv2.cvtColor(frame,cv2.COLOR_BGR2RGB)
        rgb,dx,dy=recog.teaching(rgb,529,978)
        band=recog._hand_band(rgb)
        if all(recog.teaching_corner(rgb,band,x,face) is not None
               for x,face in zip(range(529,860,110),PAIR_HAND[:4])):
            return "教学·两对",vision.Label("月牙A",584+dx,recog.card_top(band,529)+90+dy)
    if (_caption(page,("点击出牌",),(1160,552,1298,623)) and page.has("双发2级")
            and _caption(page,("出牌(4)",),(1152,660,1304,722))
            and marked(frame,PAIR_AGAIN if fifth else PAIR_HAND,{1,2,3,4})):
        return ("教学·再次双发" if fifth else "教学·打出双发"),_caption(page,("出牌(4)",),table_fields.PLAY)
    raise Moving("请等待双发教学提示")


def crowns(frame,*,legacy=False):
    """蓝金核心在同一列，两个窗口相距 62。整对图形唯一才给出顺序和真实拖动端点。"""
    if frame is None or frame.shape[:2]!=(1080,1920):
        return "",None
    h,s,v=cv2.split(cv2.cvtColor(frame,cv2.COLOR_BGR2HSV))
    colors=((h>=93)&(h<135)&(s>63)&(v>77),(h>=12)&(h<35)&(s>54)&(v>120))
    slots=[]
    for y in (190,252):
        blue,gold=(geometry.counts(mask,(313,y-18,367,y+18)) for mask in colors)
        slots.append(((122<=blue)&(blue<460)&(0<=gold)&(gold<58),
                      (270<=gold)&(gold<780)&(0<=blue)&(blue<58),blue,gold))
    found=[]
    for i,order in enumerate(("蓝金","金蓝")):
        first,second=slots
        valid=first[i]&second[1-i]
        for dx,dy in geometry.offsets(valid,first[2+i]+second[3-i]):
            found.append((order,((340+dx,190+dy),(340+dx,268+dy))))
    return found[0] if len(found)==1 else ("",None)


def crown_order(frame):
    return crowns(frame)[0]


def reorder(ctx):
    """只拖一次。平移只允许松手后核实原回合的金蓝顺序，不从中断标记重建手势。"""
    ctx._crown_interrupted=None
    try:
        _reorder(ctx)
    finally:
        ctx._crown_interrupted=None


def _reorder(ctx):
    from modules.control import screen_guard
    before=reading.Step(ctx)
    for frame in before.frames():
        order,points=crowns(frame)
        if order=="金蓝":
            # 提示消失前可能已完成换位。新帧再次证明同一回合的金蓝顺序后直接继续。
            page=table_view(vision.recognized(frame))
            if page is None:
                continue
            token=round_token(page)
            if page.blocking_notice() or token not in (None,"回合5/6"):
                restart.fail(ctx,"wrong_view",frame=frame,expected="牌局")
            if not token:
                continue
            epoch=ctx.frame_epoch
            latest=before.take(.048)
            if latest is not None and ctx.frame_epoch==epoch and crown_order(latest)=="金蓝":
                confirmed=table_view(vision.recognized(latest))
                if (confirmed is not None and not confirmed.blocking_notice()
                        and round_token(confirmed)=="回合5/6" and before.check()):
                    ctx.log("双冠顺序已生效，未再拖动")
                    return
            continue
        if order!="蓝金" or not before.check():
            continue
        page=table_view(vision.recognized(frame))
        if page is None:
            continue
        try:
            step=directed(page,frame,measured=(order,points))
        except Moving:
            continue
        if (page.blocking_notice() or not step or step[0]!="教学·调整顺序"
                or (step[1].x,step[1].y)!=points[0]):
            continue
        try:
            bound=reading.scope(ctx)
            with click_result.sending(ctx,pending=True,crown=True):
                ctx.reorder_crowns_at(*points)
        except screen_guard.NavChanged:
            # 仅临按前的明确拒绝允许重新定位。按下、拖动或松键中断都不能再次拖动。
            if not click_result.unsent(ctx,before.bound):
                raise
            continue
        break
    else:
        restart.fail(ctx,"unstable",frame=before.frame,expected="牌局")
    # 鼠标已释放。只在原窗口等两帧新顺序，不能把不同重读轮次拼成结果。
    receipt=reading.Step(ctx,pending=True)
    act=vars(ctx).get("_last_click")
    prior=False
    for second,frame in receipt.pairs(pause=.048):
        if not second:
            prior=False
        if (not click_result.crown_released(ctx,act,bound) or act.point!=points[0]
                or not ctx.same_window_after_shift(bound[0],bound[3])):
            clicks.failed(ctx,"blocked",frame=frame,pending=True)
            raise RuntimeError("双冠顺序回读与本次手势不符，未重复拖动")
        page=table_view(vision.recognized(frame))
        if page is None:
            receipt.incomplete()
            continue
        token=round_token(page)
        if page.blocking_notice() or token not in (None,"回合5/6"):
            clicks.failed(ctx,"wrong_view",frame=frame,pending=True)
            raise RuntimeError("双冠教学回合已变或有其他提示，未继续")
        matched=token=="回合5/6" and crown_order(frame)=="金蓝"
        if not matched:
            receipt.incomplete()
            continue
        if second and prior and receipt.check():
            if not clicks.confirm(ctx,frame=frame):
                clicks.failed(ctx,"receipt",frame=frame,pending=True)
                raise RuntimeError("双冠换序缺少本次点击回执，未继续")
            ctx.log("已核实金月在前、默契在后")
            return
        prior=matched
    clicks.failed(ctx,"unstable",frame=receipt.frame,pending=True)
    restart.fail(ctx,"unstable",frame=receipt.frame,pending=True)


def teaching_step(page,frame):
    """分类与临按共用。先证明本帧具体教学，只有印章页已在内部核实并排除一对专属按钮。"""
    page.check_update()
    # 指引分列尚未明确时只交回上层补读。不能穿过未完成的收买指引走普通离店。
    if page.has("点击收买","收买「","收买『") and shop_heading(page):
        shop_content(page).safe()
        if page.blocking_notice() or page.has("确认","取消","是否","行程","领取","消耗"):
            raise vision.ResourcePrompt("收买教学中出现其他确认，未继续")
        raise Moving("等待唯一的知情者教学指令")
    step=lesson(page) or directed(page,frame)
    if not step or not step[1]:
        return None
    if step[0] not in ("教学·转成月牙","教学·选择转花手牌") and page.blocking_notice():
        raise vision.ResourcePrompt("红藤教学还有未确认的提示，未输入")
    return step


def directed(page,frame,*,measured=None):
    """核对红蔷薇教学中的指定操作，只在核实对应牌与教学时返回单步动作。"""
    if page.has("默契之冠") and page.has("可信度乘算"):
        if (page.safe().has("购买","是否","取消","确认","领取","退出","确定","消耗","行程","结算")
                or not _caption(page,("回合5/6",),(1620,56,1756,112))
                or not _caption(page,("对方:1500",),(1739,126,1877,190))
                or not _caption(page,("我方:0",),(1511,131,1658,180))
                or not _caption(page,("知情者2/5",),(266,103,389,183))
                or not page.has("放在最后生效以获取更高的可信度")):
            raise Moving("等待两枚知情者顺序稳定")
        order,points=measured if measured is not None else crowns(frame)
        if order!="蓝金" or not points:
            raise Moving("等待两枚知情者顺序稳定")
        return "教学·调整顺序",vision.Label("默契之冠",*points[0])
    if (step:=seal_hand(page,frame)):
        return step
    if (step:=discard_tip(page,frame)):
        return step
    if (step:=pairs_tip(page,frame)):
        return step
    if (step:=second_lesson(page,frame)):
        return step
    if not page.has("打出一张手牌来获取","打出两张手牌","点击出牌","对局中的所有牌型"):
        return None
    if page.safe().has("消耗","确认","领取","购买","是否","取消","确定","结算","放弃","退出"):
        raise RuntimeError("首局教学出现其他选项，未操作")
    if frame is None:
        raise Moving("首局教学画面还未到位")
    if (any(vision.PAGE_SCORE<t.confidence<=1 and re.fullmatch(r"[0-9]+/[0-9]+",t.text) and t.text!="8/8" for t in page.labels if inside(t,table_fields.SIZE))
            or any(vision.PAGE_SCORE<t.confidence<=1 and re.fullmatch(r"回合[0-9]+/[0-9]+",t.text) and t.text!="回合1/6"
                   for t in page.labels if inside(t,(1620,56,1756,112)))
            or any(vision.PAGE_SCORE<t.confidence<=1 and re.fullmatch(r"对方:[0-9]+",t.text) and t.text!="对方:120"
                   for t in page.labels if inside(t,(1739,126,1877,190)))):
        raise table_fields.ConflictingTable("首局教学回合、目标或牌数冲突")
    if (not _caption(page,("回合1/6",),(1620,56,1756,112))
            or not _caption(page,("对方:120",),(1739,126,1877,190))
            or any("/" in t.text and t.text!="8/8" for t in page.labels if inside(t,table_fields.SIZE))
            or not (_caption(page,("8/8",),table_fields.SIZE)
                    or vision.local_value(frame,(table_fields.SIZE,(935,990,987,1022)),r"\d{1,2}/\d{1,2}",
                                          min_score=float(np.nextafter(vision.PAGE_SCORE,1.)),require_bounds=True)=="8/8")):
        raise Moving("首局指定步骤尚未读齐")
    # 左上两个图标相距很近，完整箭头说明、亮起的牌型图标和已选择的两张 K 都吻合才打开。
    if (_caption(page,("点击此处，可以查看对局中的所有牌型。",),(370,25,564,92))
            and _caption(page,("成对1级",),(910,88,1010,133)) and _caption(page,("我方:21",),(1511,131,1658,180))
            # 引导发光动画使亮像素占比实测在 24% 到 46% 之间波动。
            and (icon:=_hand_icon(frame))
            and marked(frame,("KM","KR","QR","JR","TR","9R","8R","7R"),{1,2})):
        return "教学·查看牌型",icon
    # 第二步亮出手牌最左的月牙 K 与蔷薇 K。教学中点最左的 K 会自动抬起这两张，不能再点第二张。
    if (page.has("打出两张手牌") and page.has("单张手牌的传闻价值")
            and _caption(page,("我方:21",),(1509,131,1658,180)) and _caption(page,("出牌(3)",),(1150,660,1304,722))):
        from modules.vine.strategy import hand_vision as recog
        rgb=cv2.cvtColor(frame,cv2.COLOR_BGR2RGB)
        rgb,dx,dy=recog.teaching(rgb,529,752)
        band=recog._hand_band(rgb)
        first=recog.teaching_corner(rgb,band,529,"KM")
        if first is not None and recog.teaching_corner(rgb,band,639,"KR") is not None:
            return "教学·第一张K",vision.Label("月牙K",584+dx,first+90+dy)
        raise Moving("没有看清两张指定手牌的抬起状态")
    # 只有教学提示、指定出牌数和完整牌组都相符，才允许提交被指引的这一张。
    if _caption(page,("点击出牌",),(1164,550,1298,623)):
        pair=_caption(page,("出牌(3)",),(1145,658,1311,730))
        if (pair and _caption(page,("我方:21",),(1511,131,1658,180)) and page.has("成对1级")
                and _lit(frame,pair)
                and marked(frame,("KM","KR","QR","JR","TR","9R","8R","7R"),{1,2})):
            return "教学·打出两张K",pair
        button=_caption(page,("出牌(4)",),(1145,658,1311,730))
        if (button and _caption(page,("我方:0",),(1511,131,1658,180)) and page.has("散证1级")
                and _lit(frame,button)
                and marked(frame,("AR","KM","KR","QR","JR","TR","9R","8R"),{1})):
            return "教学·打出蔷薇A",button
        if (pair and page.has("我方:0") or button and page.has("我方:21") or pair and button):
            raise table_fields.ConflictingTable("首局教学出牌次数与分数冲突")
        raise Moving("教学出牌按钮、牌角或提示尚未读齐")
    # 第一张教学牌实机中心 x=584。仅此牌在教学框内亮起，牌盘其余部分被压暗。
    if (_caption(page,("我方:0",),(1511,131,1658,180)) and page.has("提供11点传闻值")
            and page.has("提供10点传闻值") and _caption(page,("出牌(4)",),(1150,660,1304,722))):
        from modules.vine.strategy import hand_vision as recog
        rgb=cv2.cvtColor(frame,cv2.COLOR_BGR2RGB)
        rgb,dx,dy=recog.teaching(rgb,529,647,808)
        first=recog.teaching_corner(rgb,recog._hand_band(rgb),529,"AR",808)
        if first is not None:
            return "教学·蔷薇A",vision.Label("蔷薇A",584+dx,first+90+dy)
    raise Moving("未看清教学指定牌角，等待原步骤")


def _hand_icon(frame):
    """只返回亮边与暗心均吻合的查看牌型实物，教学和局内查阅各自另核所属页。"""
    from .vine_speed import speed_target
    box=(118,39,168,78)
    # 给最外圈再留闭运算边距，中心是否合格仍按原坐标每轴各 150（含端点）。
    l,t,r,b=position.expand((87,12,199,105))
    gray=frame[t:b,l:r].mean(2)
    bright=(gray>145).astype(np.uint8)
    # 50×39 的牌型图标有成组亮边与暗心。小范围闭运算合并相邻笔画，不连接隔开的倍速字样。
    shapes=cv2.morphologyEx(bright,cv2.MORPH_CLOSE,np.ones((5,5),np.uint8))
    candidates=[]
    for x,y,w,h,area in cv2.connectedComponentsWithStats(shapes)[2][1:]:
        if (x<=0 or y<=0 or x+w>=r-l or y+h>=b-t or not 27<=w<=55 or not 21<=h<=46
                or area<.19*50*39 or not .85<=w/h<=1.85):
            continue
        cx,cy=int(l+x+w//2),int(t+y+h//2)
        if not position.inside(cx,cy,box):
            continue
        # 完整图形已找到，背景留白可以贴边。只归一化内部纹理，落点保留原框。
        tile=frame[max(0,cy-19):cy+20,max(0,cx-25):cx+25]
        if tile.shape[:2]!=(39,50):
            tile=cv2.resize(tile,(50,39),interpolation=cv2.INTER_AREA)
        mask=tile.mean(2)>145
        # 上下和左右都要有可辨笔画。排除实心白块、细字行、竖直暂停条和仅亮一侧的残影。
        if (not .19<mask.mean()<.54 or mask[8:31,10:40].all()
                or min(mask[:19].mean(),mask[19:].mean(),mask[:,:25].mean(),mask[:,25:].mean())<.07
                or not np.any(mask[:,18:32]) or not np.any(~mask[9:30,14:36])):
            continue
        candidates.append(vision.Label("查看牌型",cx,cy,bounds=(int(l+x),int(t+y),int(l+x+w),int(t+y+h))))
    if not candidates:
        return None
    # 可见的倍速字只能排除相邻工具，不据其框心计算落点。独立图案有歧义时不取最近的。
    _,speed=speed_target(frame)
    if speed and speed.bounds:
        left,top,right,bottom=speed.bounds
        candidates=[item for item in candidates
                    if not (item.bounds[0]<right and item.bounds[2]>left
                            and item.bounds[1]<bottom and item.bounds[3]>top)]
    if len(candidates)==1:
        return candidates[0]
    return None


class Moving(RuntimeError):
    """当前帧的普通牌桌仍在过渡，只能重新取图，不能继续点击。"""


def ink(frame,fresh,button):
    """比较亮色出牌按钮上的深色字形，返回连续两帧是否相同。扫光会改变底色而很少改变笔画。"""
    x,y=button.x,button.y
    region=np.s_[y-17:y+18,x-50:x+50]
    before=frame[region].mean(2)<105
    after=fresh[region].mean(2)<105
    # 实机 20 帧出牌字样深色像素占比在 11.3%～12.2%，最远两帧相差约 1%。
    return .055<before.mean()<.25 and .055<after.mean()<.25 and (before!=after).mean()<.035


def guided_submit(ctx,frame,button,kind):
    """按最新教学牌型、完整动作和实际文字位置重新取证。结果只供本次发送。"""
    if kind not in ("教学·打出蔷薇A","教学·打出两张K","教学·打出同族","教学·弃掉末五张",
                    "教学·打出双发","教学·再次双发"):
        return button
    target=None
    def ready(fresh):
        nonlocal target
        page=vision.recognized(fresh)
        step=teaching_step(page,fresh)
        if not step or step[0]!=kind or not step[1] or step[1].text!=button.text:
            return False
        target=step[1]
        return (aligned_text(frame,button,fresh,target) or kind!="教学·弃掉末五张"
                and geometry.at_target(target,button.x,button.y) and ink(frame,fresh,button))
    retrying.require_view(ctx,ready,"教学牌型及提交按钮",attempts=2,pause=.06)
    return target


def _score_strokes(frame,label,digits):
    """在当帧分数标签中按亮笔画列分字。返回可判明的 3、5 或原读数，分栏不明时交局部识读。"""
    if not digits.isdecimal():
        return None
    left,top,right,bottom=label.bounds
    tile=frame[max(0,top):bottom,max(0,left):right]
    if not tile.size:
        return None
    gray=cv2.cvtColor(tile,cv2.COLOR_BGR2GRAY)
    peak=float(np.percentile(gray,96))
    proposals=[]
    # Ⅶ 13/14 实拍，亮笔画约 198、背景大多低于 110。按相对对比分组，排除头像下缘的干扰。
    for ratio in (.69,.74,.79):
        mask=gray>peak*ratio
        edges=np.diff(np.pad(mask.any(axis=0).astype(np.int8),1))
        spans=list(zip(np.flatnonzero(edges==1),np.flatnonzero(edges==-1)))
        if len(spans)<len(digits)+1:
            continue
        # 冒号是两组上下对齐的短笔画，分割与数字数目不合时不用末尾某几列硬凑。
        dot_l,dot_r=spans[-len(digits)-1]
        dots=mask[:,dot_l:dot_r].any(axis=1)
        if np.count_nonzero(np.diff(np.pad(dots.astype(np.int8),1))==1)!=2:
            continue
        chars=list(digits)
        for i,(a,b) in enumerate(spans[-len(digits):]):
            if digits[i]!="3":
                continue
            glyph=mask[:,a:b]
            rows=np.flatnonzero(glyph.any(axis=1))
            glyph=glyph[rows[0]:rows[-1]+1]
            h,w=glyph.shape
            if h<8 or not .38*h<=w<=.92*h:
                break
            # 5 顶部为横笔、右上留白，右下再弯回。3 的上弧右侧有连续笔画。
            # 13 像素高实拍中，5 的顶部覆盖约 75%，右上约 8%，3 的右上约 50%。
            bar=glyph[:max(2,round(h*.17))].mean()
            gap=glyph[round(h*.16):round(h*.38),w//2:].mean()
            bend=glyph[round(h*.5):round(h*.8),w//2:].mean()
            if bar>=.60 and gap<=.17 and bend>=.32:
                chars[i]="5"
            elif gap<.26:
                break
        else:
            proposals.append("".join(chars))
    return proposals[0] if len(proposals)>=2 and len(set(proposals))==1 else None


def _score_digit(frame,label):
    """针对实测我方分数 5 被稳定读成 3 的情况，独立放大原字形；不从估分或旧值推算得分。"""
    word=table_fields.clean(label)
    match=re.fullmatch(r"(我方(?:得分)?:?)([0-9,]+)",word)
    if not (match and "3" in match[2] and label.bounds and inside(label,(1484,139,1664,175))):
        return label
    strokes=_score_strokes(frame,label,match[2])
    if strokes is not None:
        if strokes==match[2]:
            return label
        return vision.Label(match[1]+strokes,label.x,label.y,label.confidence,bounds=label.bounds)
    # Ⅵ 第十二回合的整行在头像下方。相对检测框留出一字和半行背景，避免细笔画被切掉。
    l,t,r,b=label.bounds
    l,t,r,b=max(0,l-16),max(0,t-12),min(frame.shape[1],r+16),min(frame.shape[0],b+12)
    if l>=r or t>=b:
        return label
    gray=cv2.cvtColor(frame[t:b,l:r],cv2.COLOR_BGR2GRAY)
    # 亮笔画实测集中于 110～145 灰度以上，三种增强结果只作同帧补读，不影响原帧和输入区域。
    views=(255-gray,cv2.threshold(gray,110,255,cv2.THRESH_BINARY)[1],
           cv2.threshold(gray,145,255,cv2.THRESH_BINARY_INV)[1])
    crops=[cv2.cvtColor(cv2.resize(tile,None,fx=3,fy=3,interpolation=cv2.INTER_CUBIC),
                        cv2.COLOR_GRAY2BGR) for tile in views]
    texts,_=vision.reader().text_recognizer(crops)
    if not texts:
        return label
    readings=["".join(unicodedata.normalize("NFKC",s).split()) for s,q in texts if vision.PAGE_SCORE<q<=1]
    if len(readings)<2 or len(set(readings))!=1:
        return label
    updated=readings[0]
    if (len(updated)!=len(word) or updated==word
            or any(a!=b and (a,b)!=("3","5") for a,b in zip(word,updated))):
        return label
    return vision.Label(updated,label.x,label.y,min(float(q) for _,q in texts if vision.PAGE_SCORE<q<=1),bounds=label.bounds)


def _hand_meter(frame,fields):
    """尔阁实拍 11/11 在整图和局部检测均缺框。用两枚实测按钮找牌列下方的完整亮字。"""
    if len(fields)!=2 or [f[0] for f in fields]!=["弃牌","出牌"]:
        return None
    # 4/4 按钮中心行到手牌数约 314。区域跟随它们平移，字框以这张图的实际笔画为准。
    x=round((fields[0][1]+fields[1][1])/2)
    y=round((fields[0][2]+fields[1][2])/2)+314
    def read(current):
        if not current:
            return None
        l,t,r,b=current
        cx,cy=(l+r)//2,(t+b)//2
        if not position.inside(cx,cy,table_fields.SIZE):
            return None
        areas=vision.digit_crops(frame,current,margins=((5,5),(8,6),(11,7),(14,9),(2,2)))
        reads={}
        for raw,score in vision.words_at(frame,*areas):
            word=unicodedata.normalize("NFKC","".join(raw.split()))
            match=re.fullmatch(r"([0-9]{1,2})/([0-9]{1,2})",word)
            if match and vision.PAGE_SCORE<score<=1 and 5<=int(match[1])<=int(match[2])<=12:
                reads[word]=max(score,reads.get(word,0))
        if len(reads)>1:
            raise Moving("牌盘张数局部整串读数冲突")
        if not reads:
            return None
        name,score=next(iter(reads.items()))
        return vision.Label(name,cx,cy,score,bounds=current)
    anchored=read(vision.light_number_bounds(frame,(x-61,y-18,x+61,y+18),floor=138))
    if anchored:
        return anchored
    # 张数栏可独立于出弃牌键移动。只在原栏扩区内聚合单行亮字，预留最宽的双位数和字边。
    left,top,right,bottom=table_fields.SIZE
    l,t,r,b=position.expand((left-61,top-18,right+61,bottom+18))
    ink=np.uint8(frame[t:b,l:r].min(axis=2)>138)
    lines=cv2.morphologyEx(ink,cv2.MORPH_CLOSE,np.ones((3,9),np.uint8))
    hits=[]
    for a,c,w,h,n in cv2.connectedComponentsWithStats(lines)[2][1:]:
        if not (8<=h<=32 and h<=w<=min(5*h,122) and n>=h):
            continue
        area=(max(0,l+a-3),max(0,t+c-3),min(1920,l+a+w+3),min(1080,t+c+h+3))
        if not position.inside(l+a+w//2,t+c+h//2,table_fields.SIZE):
            continue
        label=read(vision.light_number_bounds(frame,area,floor=138))
        if label:
            hits.append(label)
            if len(hits)>1:
                return None
    return hits[0] if hits else None


def counters(page,frame):
    """实机同一标签上有“出牌(4)”之类的次数，按原位置回读两次并拆成标准按钮及次数。"""
    # 兼容旧版将按钮与剩余次数分开标注的界面，不将菜单、策略讲解或结果误识别成新牌桌。
    combined=page.has("牌(","牌（")
    if not page.vine() or not (combined or page.has("知情者") and page.has("火漆印章")):
        return page
    # 同一帧已拆出的次数和按钮共用实测框。异处的同名数字不能替代这两次局部读数。
    def split(key,region):
        button=_caption(page,(key,),region)
        return bool(button and button.bounds and any(
            t.bounds==button.bounds and (t.x,t.y)==(button.x,button.y) and vision.PAGE_SCORE<t.confidence<=1
            and re.fullmatch(key+r"[0-7]",table_fields.clean(t)) for t in page.labels))
    if not combined and split("出牌",table_fields.PLAY) and split("弃牌",table_fields.DROP):
        return page
    # 实测上下文含手牌数、出弃牌键及对应次数。手牌数在 0.61 左右波动，双裁剪可达 0.74。
    # 原来的 44 像素框针对 8/8。整页已看到双位容量时两侧各多保留 10 像素，容纳 12/12。
    wide=any(inside(t,table_fields.SIZE) and
             re.fullmatch(r"[0-9]{1,2}/1[0-2]",unicodedata.normalize("NFKC",t.text)) for t in page.labels)
    widths=((32,14),(36,16)) if wide else ((22,14),(26,16))
    fields=[]
    for key,x,y,sizes in (("弃牌",692,692,((42,18),(47,18))),("出牌",1228,692,((42,18),(47,18))),
                          ("",961,1006,widths)):
        box={"弃牌":table_fields.DROP,"出牌":table_fields.PLAY,"":table_fields.SIZE}[key]
        def candidates(source):
            return [t for t in source.labels if inside(t,box)
                    and (table_fields.clean(t).startswith(key) if key else "/" in table_fields.clean(t))]
        hits=candidates(page)
        if not hits or len(hits)==1 and not hits[0].bounds:
            hits=candidates(geometry.sections(frame,(box,)))
        if not key:
            # 同一张 11/11 全图偶尔只看见两边的一个 1。旧框即使分数高也不是
            # 本桌可用张数，回测真实亮笔画，避免用针对个位数的小窗再切掉首尾两个数字。
            def valid_size(label):
                pair=re.fullmatch(r"([0-9]{1,2})/([0-9]{1,2})",table_fields.clean(label))
                return bool(pair and 5<=int(pair[1])<=int(pair[2])<=12)
            sane=[t for t in hits if valid_size(t)]
            # 清晰的原页张数另有逐张实测牌列核对。仅补读弱框、缺字和冲突，出弃次数仍独立核验。
            if (len(hits)==len(sane)==1 and hits[0].bounds and vision.PAGE_SCORE<hits[0].confidence<=1
                    and any(t is hits[0] for t in page.labels)):
                continue
            if not sane:
                measured=_hand_meter(frame,fields)
                if measured:
                    sane=[measured]
            if sane:
                invalid=[t for t in hits if not valid_size(t)]
                if invalid:
                    page=vision.Page(tuple(t for t in page.labels if t not in invalid))
                hits=sane
        if len(hits)!=1 or not hits[0].bounds:
            raise Moving("牌桌"+(key or "手牌张数")+"位置缺失或存在多个标签")
        marker=hits[0]
        x,y=marker.x,marker.y
        if not key and re.fullmatch(r"[0-9]{1,2}/1[0-2]",table_fields.clean(marker)):
            sizes=((32,14),(36,16))
        # 完整字框贴边时仅收窄外部留白。两份实际裁框必须不同，不能切掉首尾数字。
        l,t,r,b=marker.bounds
        areas=[]
        for i,(w,h) in enumerate(sizes):
            area=(max(0,min(x-w,l-i)),max(0,min(y-h,t-i)),
                  min(frame.shape[1],max(x+w,r+i)),min(frame.shape[0],max(y+h,b+i)))
            if area not in areas:
                areas.append(area)
        if len(areas)==1 and marker.bounds!=areas[0]:
            areas.append(marker.bounds)
        if len(areas)!=2 or not position.shift(marker.bounds,0,0):
            raise Moving("次数的取样框未完整显示")
        fields.append((key,x,y,areas,marker))
    tiles=[frame[t:b,l:r] for _,_,_,areas,_ in fields for l,t,r,b in areas]
    result,_=vision.reader().text_recognizer(tiles)
    if result is None or len(result)!=len(tiles):
        raise Moving("牌桌次数未完整显示")
    out=[_score_digit(frame,item) if "我方" in item.text and "3" in table_fields.clean(item) else item
         for item in page.labels]
    for i,(key,x,y,areas,marker) in enumerate(fields):
        # 同一位置只需两份清楚同值，完整异值不能由多数票覆盖。
        local=[(unicodedata.normalize("NFKC",text).replace(" ",""),float(q))
               for text,q in result[2*i:2*i+2]]
        evidence=local+([(table_fields.clean(marker),marker.confidence)] if marker else [])
        pattern=key+r"\([0-7]\)" if key else r"[0-9]{1,2}/[0-9]{1,2}"
        readings={word for word,_ in evidence if re.fullmatch(pattern,word)}
        # 至少已有一份清楚的首读，只补缺的那一票。完整异值绝不覆盖。
        if len(readings)==1 and sum(vision.PAGE_SCORE<q<=1 and t in readings for t,q in evidence)==1:
            for j,((text,q),area) in enumerate(zip(local,areas)):
                if vision.PAGE_SCORE<q<=1 or text and not re.fullmatch(pattern,text) and any(c.isdigit() for c in text):
                    continue
                value,score=vision.ocr_review.reconsider(frame,area,(text,q),pattern=pattern,
                                                          minimum=float(np.nextafter(vision.PAGE_SCORE,1.)))
                value=unicodedata.normalize("NFKC",value)
                if vision.PAGE_SCORE<score<=1 and re.fullmatch(pattern,value):
                    local[j]=(value,float(score))
                    readings.add(value)
                    break
            evidence=local+[(table_fields.clean(marker),marker.confidence)]
        if len(readings)!=1:
            raise Moving("牌桌次数缺失或存在不同读数")
        word=readings.pop()
        scores=[score for text,score in evidence if text==word and vision.PAGE_SCORE<score<=1]
        # 唯一实测标签只缺括号等笔画时可由同帧两框补足。完整异值和残字中相反的数字都否决。
        raw=table_fields.clean(marker)
        if raw!=word:
            fragment=raw[len(key):] if key else raw
            weak=(marker.bounds and len(local)==2
                  and all(text==word and vision.PAGE_SCORE<score<=1 for text,score in local)
                  and (re.fullmatch(r"\(?[0-7]?\)?",fragment) if key else re.fullmatch(r"[0-9]*/[0-9]*",raw))
                  and (not fragment or fragment in word[len(key):]))
            if not weak:
                raise Moving("牌桌原次数与局部读数不符")
        if len(scores)<2 or any(text!=word and vision.PAGE_SCORE<score<=1 for text,score in local):
            raise Moving("牌桌次数未由两处读数核实")
        q=min(scores)
        if marker in out:
            out.remove(marker)
        if key:
            number=re.fullmatch(key+r"\(([0-7])\)",word)
            if not number:
                raise Moving("没有完整识别出牌或弃牌剩余次数")
            out.extend((vision.Label(key,x,y,q,bounds=marker.bounds),vision.Label(key+number[1],x,y,q,bounds=marker.bounds)))
        elif re.fullmatch(r"[0-9]{1,2}/[0-9]{1,2}",word):
            out.append(vision.Label(word,x,y,q,bounds=marker.bounds))
        else:
            raise Moving("牌盘右下的手牌数量不完整")
    return vision.Page(tuple(out))
