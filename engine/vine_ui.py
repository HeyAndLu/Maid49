"""对照国服 1080p 实际画面核对红藤入口与教学。仅负责识别，不在这里输入。"""
from dataclasses import dataclass
import re
import unicodedata

import cv2
import numpy as np

import vision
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


def guide_topic(page):
    """按 1080p 教学标题栏返回唯一主题。仅供分流与等待，不能据此点击。"""
    names=[name for t in page.labels if 538<=t.x<=799 and 139<=t.y<=213
           for name in GUIDES if t.text in (title+"-"+name for title in NAMES)]
    return names[0] if len(names)==1 else None


def _guide_body(page,name):
    """核实正文和操作提示。仅接受五阶现场说明中的完整费用介绍，其他任何消耗字样均拒绝。"""
    body=[t for t in page.labels if 500<t.x<1420 and 740<t.y<928 and t.confidence>=.65]
    text="".join(t.text for t in sorted(body,key=lambda t:(t.y,t.x)))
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


def guide(page,frame=None):
    """返回已核实的图文说明按钮。仅在标题、正文、排他性和底部位置全部通过后使用局部补读。"""
    page.safe()
    name=guide_topic(page)
    if (not name or not page.only(tuple(title+"-"+name for title in NAMES),(538,139,799,213))
            or page.has("取消","是否","确认","领取","退出","放弃","解锁条件","行程","花费","结算",
                        "红藤尽头","重开","支付","兑换","立刻解锁","立即解锁","奖励","重新挑战","前往商店")
            or not _guide_body(page,name)):
        return None
    # 全页只准出现一个关闭意图。低分文字也参与冲突检查，不能由局部读数覆盖相反的文字。
    actions=[t for t in page.labels if "确定" in t.text or "跳过" in t.text]
    if (len(actions)>1 or any(t.text not in GUIDE_BUTTONS or abs(t.x-960)>51 or abs(t.y-1011)>24 for t in actions)
            or any(t not in actions and abs(t.x-960)<70 and abs(t.y-1011)<24 for t in page.labels)):
        return None
    if actions and actions[0].confidence>=.65:
        return actions[0]
    # 两字按钮的框取自难度和内幕交换实机位置。整页漏字时只允许补读已实测的“确定”。
    word=actions[0].text if actions else "确定"
    if len(word)==2 and reread(frame,[(960,1011,39,18,(word,)),(960,1011,48,21,(word,))]):
        return vision.Label(word,960,1011)
    return None


def reread(frame,items):
    """按 (中心横坐标、纵坐标、半宽、半高、允许的文字) 的序列批量独立识别，逐条完整比对。"""
    if frame is None or frame.shape[:2]!=(1080,1920) or not items:
        return False
    words,_=vision.reader().text_recognizer([frame[y-h:y+h,x-w:x+w] for x,y,w,h,_ in items])
    # 大厅页名可模糊识别。回合数、角色、挑战及结算按钮仍要求相同文字和原分数。
    return words is not None and len(words)==len(items) and all(
        vision.page_word(t.strip(),q,choices) for (t,q),(*_,choices) in zip(words,items))


# 四阶统计中“竞”会被全页识别成“竟”。只把实测的完整房名和进度作为同一处读数。
SALON_RESULTS=("竞秘者沙龙12/12","竟秘者沙龙12/12")


def final_choice(page):
    """读取打满回合后的分支选择页，返回只读提示。此处仍未进入统计，不生成领取或继续的按钮。"""
    # 四阶实测胜局标题和回合在左侧，两个选项位于底部。左侧“结算”受扫光影响只有 0.56，
    # 仅在右侧完整选项和左侧胜局均明确时把它用于说明，不降低可点击按钮的识别阈值。
    if (page.has("领取","确认","取消","消耗","行程","竞秘失败","购买","放弃","重新挑战")
            or not page.only(("竞秘成功",),(361,483,548,558))
            or not page.only(("红藤尽头",),(1094,936,1345,1005))):
        return None
    left=[t for t in page.labels if 582<t.x<821 and 936<t.y<1005]
    rounds=[t for t in page.labels if 364<t.x<530 and 542<t.y<613 and "回合" in t.text]
    if (len(left)!=1 or left[0].text!="结算" or left[0].confidence<.5
            or len(rounds)!=1 or rounds[0].confidence<.65
            or not re.fullmatch(r"回合([1-9][0-9]?)/\1",rounds[0].text)):
        return None
    return f"竞秘成功 · {rounds[0].text} · 已停在「结算 / 红藤尽头」选择页，未领取奖励"


def finish_button(page,frame):
    """从满回合分叉页只取左下结算。调用方必须已选择逐关模式，绝不点击右侧加赛。"""
    if not final_choice(page.safe()) or page.blocking_notice():
        return None
    # 四阶、六阶同一分叉的两个按钮相距约 520 像素，扫光时仅补读左侧的文字。
    hit=next(t for t in page.labels if 582<t.x<821 and 936<t.y<1005 and t.text=="结算")
    # 该屏胜利标题、满回合数和加赛入口都已确认。左侧完整同名扫光会落到 0.55。
    return hit if abs(hit.x-700)<44 and abs(hit.y-970)<20 else None


def skip_button(page,frame):
    """胜局首通与复打使用两种左侧跳过按钮。只按胜局布局识别，不进入行程领取。"""
    # 阿芙 III 复打胜利，中央多了“重新挑战”，左侧变成“跳过并退出”。
    # 只开放左侧固定点，不依赖份数或金额，败局的“退出”仍由另一分支处理。
    if page.has("跳过并退出"):
        if (page.safe().blocking_notice() or page.vine_result()!="竞秘成功"
                or page.has("取消","确认","确定","是否","放弃","失败","购买","充值","再来一次")
                or not page.has("空闲行程","消耗")
                or not page.only(("重新挑战",),(884,959,1034,1022))
                or not page.only(("领取奖励",),(1224,959,1374,1022))
                or not page.only(("跳过并退出",),(529,959,711,1022))
                or sum("退出" in t.text or "跳过" in t.text for t in page.labels)!=1):
            return None
        return vision.Label("跳过并退出",620,990)
    if (page.safe().blocking_notice() or page.has("取消","确认","确定","是否","放弃","失败","重新挑战","退出")
            or page.vine_result()!="竞秘成功"
            or not page.only(("领取奖励",),(1112,955,1320,1026))
            or not page.has("空闲行程","消耗") or sum(t.text=="领取奖励" for t in page.labels)!=1):
        return None
    # 只跳过已展示的额外行程奖励，不会点击右侧对应的消费区。动画期间等待完整标签。
    targets=[t for t in page.labels if 634<t.x<778 and 955<t.y<1023]
    if len(targets)==1 and targets[0].text=="跳过" and targets[0].confidence>=.60:
        return vision.Label("跳过",706,990)
    if (not targets or len(targets)==1 and targets[0].text=="跳过") and reread(
            frame,[(706,990,32,18,("跳过",)),(706,990,40,23,("跳过",))]):
        return vision.Label("跳过",706,990)
    return None


def report(page):
    """仅从最终统计栏读出本局输赢。新局不能使用上次值，缺少分数时仅报告已确认项。"""
    title=page.only(("竞秘成功","竞秘失败"),(850,157,1070,248))
    # 末行的知情者组合偶尔被头像遮挡。仅在同一胜局标题、满进度、完整分数和常用牌型下补证。
    alternative=(page.only(("公共休息室8/8",),(905,347,1154,406))
                 and page.only(("窥秘度+100","窥秘度＋100"),(902,408,1152,455))
                 and page.only(("点击空白处继续",),(863,981,1051,1027))
                 # 常用牌型只作非按钮锚点。保留完整词及坐标，双发实机读数约 0.648。
                 and sum(t.text in ("散证","成对","双发","三方","连环","同族","三二互证","四家族","族中秘闻")
                         and t.confidence>=.6 and 1095<t.x<1301 and 541<t.y<609 for t in page.labels)==1
                 and sum(bool(re.fullmatch(r"[0-9]{1,9}",t.text)) and t.confidence>=.65
                         and 622<t.x<853 and 551<t.y<608 for t in page.labels)==1)
    if (not title or sum(t.text in ("竞秘成功","竞秘失败") for t in page.labels)!=1
            or not page.only(("最高传闻价值",),(594,478,864,550))
            or not page.only(("常用牌型",),(1081,478,1324,550))
            or not (page.only(("知情者组合",),(800,612,1135,678)) or title.text=="竞秘成功" and alternative)):
        return None
    result=[title.text]
    # 依次保留实机标题“门外人大厅6/6”、窥秘度和分数。仅显示有唯一读数且无冲突的项。
    for left,top,right,bottom,pattern,name in (
            (905,347,1154,406,r"[\u4e00-\u9fff]{2,12}[1-9]\d?/[1-9]\d?",""),
            (902,408,1152,455,r"窥秘度\+\d{1,6}",""),
            (622,551,853,608,r"[0-9]{1,9}","最高传闻价值 ")):
        # 阿芙败局实际读到全角“＋40”。只在统计栏归一化，保留原始数字，购买价格不受影响。
        values=[t.text.replace("＋","+") for t in page.labels if left<t.x<right and top<t.y<bottom and t.confidence>=.65
                and re.fullmatch(pattern,t.text.replace("＋","+"))]
        if len(values)==1:
            result.append(name+(SALON_RESULTS[0] if values[0] in SALON_RESULTS else values[0]))
    return " · ".join(result)


def chart_next(page):
    """从已结束的胜负统计前往报价，返回底部空白处。仅做导航，不把统计内容当作行程授权。"""
    if (not report(page) or page.safe().has("行程","领取","是否","放弃","消耗","取消","确认","已获得",
                                         "确定","退出","重置","结算","挑战","再次","购买","奖励")):
        return None
    # 实测八阶失败显示“红藤深处6/14”“窥秘度+50”。档位和加分随房间变化，只看实际分区及进度格式。
    progress=[re.fullmatch(r"[\u4e00-\u9fff]{2,12}([1-9]\d?)/([1-9]\d?)",x.text)
              for x in page.labels if 905<x.x<1154 and 347<x.y<406 and "/" in x.text]
    if (len(progress)!=1 or not progress[0] or int(progress[0][1])>int(progress[0][2])
            or not any(re.fullmatch(r"窥秘度[+＋]\d{1,6}",x.text) and 902<x.x<1152 and 408<x.y<455
                       for x in page.labels)):
        return None
    return page.only(("点击空白处继续",),(863,981,1051,1027))


def report_close(page):
    """仅供独立入口关闭已经核实的统计，不关闭任何领奖、扣费与放弃提示。"""
    if (not report(page) or page.safe().has("行程","领取","是否","放弃","消耗","取消","确认","已获得","确定","退出",
                                          "重置","结算","挑战","再次","购买","奖励")):
        return None
    cleared=page.has("竞秘成功")
    # 失败也能打满 12 回合。先核实胜负，再逐组校验房名和对应窥秘度，不允许不同统计串用。
    if cleared:
        titles,score=("门外人大厅6/6","公共休息室8/8","静默廊道10/10"),"窥秘度+100"
    elif page.only(SALON_RESULTS,(905,347,1154,406)):
        titles,score=SALON_RESULTS,"窥秘度+110"
    else:
        titles,score=("门外人大厅5/6",),"窥秘度+60"
    if sum(905<t.x<1154 and 347<t.y<406 and "/" in t.text for t in page.labels)!=1 or sum(
            902<t.x<1152 and 408<t.y<455 and "窥秘度" in t.text for t in page.labels)!=1:
        return None
    if not page.only(titles,(905,347,1154,406)) or not page.only((score,),(902,408,1152,455)):
        return None
    return page.only(("点击空白处继续",),(863,981,1051,1027))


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
    """大厅的实测标题位置。左侧返回图案连读成 7 时保留原位置及高分限制。"""
    titles=[t for t in page.labels if abs(t.x-159)<35 and abs(t.y-66)<21]
    if len(titles)!=1:
        return False
    title=titles[0]
    return bool(vision.page_word(title.text,title.confidence,NAMES)
                or not guide and title.text in ("7红藤秘奔","7红藤秘弈")
                and abs(title.x-143)<=8 and title.confidence>=.65)


def lobby_titles(page,frame):
    """只有大厅左上与左下两处同时成立才进入角色判断，编号、锁和进度各自实读。"""
    return bool(frame is not None and lobby_title(page) and _roaming(page,frame)
                and page.only(("秘密交易",),(105,940,235,1015)) and not room_title(page))


def _lobby_word(text,score,names):
    """两种实测的同名活动标题归一。通关数不在普通页名集合，必须原文且达到原阈值。"""
    word=vision.page_word(text,score,names)
    return NAMES[0] if names is NAMES and word else word


def lobby_page(page,frame):
    """按原页 page 与同一帧 frame 补读普通大厅。返回带实读标签的新页，位置冲突或证据不足时保留原页。"""
    if (frame is None or frame.shape[:2]!=(1080,1920) or page.blocking_notice()
            or room_title(page) or page.has("进入红藤","是否","取消","放弃","领取","退出","结算","确认","确定","消耗")):
        return page
    # 至少两个不同区域已有大厅文字才尝试补读。其他页面上的单个「挑战」不构成候选。
    hints=0
    missing=[]
    for (left,top,right,bottom),x,y,sizes,names in _LOBBY_TEXT:
        here=[a for a in page.labels if left<=a.x<=right and top<=a.y<=bottom]
        matches=[a for a in here if a.text in names or _lobby_word(a.text,a.confidence,names)
                 or (names is NAMES and a.text in ("7红藤秘奔","7红藤秘弈"))
                 or (y==873 and re.fullmatch(r"红藤漫游[0-9]{1,2}",a.text))]
        if len(matches)==1:
            hints+=1
            if matches[0].confidence>=.65 or matches[0].text not in names:
                continue
        # 不改变原位有其他文字、同名重复或旧局显示进行中的区域，避免将两种页面拼在一起。
        if (here and (len(here)!=1 or len(matches)!=1)
                or any(a.text in names and a not in here for a in page.labels)
                or names is _COUNTS and page.has("进行中","难度","重新开始")):
            continue
        missing.append((x,y,sizes,names,matches[0] if matches else None))
    if page.only(("挑战",),(1610,920,1750,970)):
        hints+=1
    if hints<2 or not missing:
        return page
    page.safe()
    boxes=[(x-w,y-h,x+w,y+h) for x,y,sizes,_,_ in missing for w,h in sizes]
    words=vision.words_at(frame,*boxes)
    if len(words)!=len(boxes):
        return page
    labels=list(page.labels)
    for i,(x,y,_,names,weak) in enumerate(missing):
        # 两圈必须指向同一标题或同一精确数值。低分原文与新读数冲突时不更换原行。
        (a,qa),(b,qb)=words[2*i:2*i+2]
        word=_lobby_word(a,qa,names)
        if (not word or word!=_lobby_word(b,qb,names)
                or weak and word!=_lobby_word(weak.text,1.,names)):
            continue
        if weak:
            labels.remove(weak)
        labels.append(vision.Label(word,x,y,min(qa,qb)))
    return vision.Page(tuple(labels))


def _roaming(page,frame):
    """确认大厅左下漫游标题。通关后，紧邻标题的角标数字偶尔并入整行，裁掉角标再核实。"""
    titles=[t for t in page.labels if abs(t.x-155)<=68 and 831<=t.y<=912
            and ("红藤漫游" in t.text or vision.page_word(t.text,t.confidence,("红藤漫游",)))]
    if len(titles)!=1:
        return False
    title=titles[0]
    if vision.page_word(title.text,title.confidence,("红藤漫游",)):
        return True
    return bool(re.fullmatch(r"红藤漫游[0-9]{0,2}",title.text)
                and reread(frame,[(155,873,42,16,("红藤漫游",)),(155,873,45,18,("红藤漫游",))]))


def _challenge_text(frame):
    """普通大厅整页漏字时额外核对挑战键的亮底、中央文字对比度和两个较窄的文字框。"""
    if frame is None or frame.shape[:2]!=(1080,1920):
        return False
    # 首次通关后实拍两侧灰度均值约 205，中央笔画标准差约 80。暗底、纯色和未展开的按钮禁用。
    roi=cv2.cvtColor(frame[924:970,1610:1750],cv2.COLOR_BGR2GRAY)
    if min(roi[:,:38].mean(),roi[:,-38:].mean())<155 or roi[11:38,44:96].std()<45:
        return False
    # 仅用作大厅按钮补证，外层仍须重新核对标题、漫游、进度和另外两种挑战裁剪。
    return reread(frame,[(1680,948,34,17,("挑战",)),(1680,948,38,19,("挑战",))])


def lobby_progress(page,frame):
    """读取大厅当前角色尚未结算的回合和总回合。只识别进度，不推测紧挨数字的罗马档位。"""
    if (frame is None or not page.has("进行中") or page.dialog() or page.blocking_notice()
            or page.has("已通关","重置","放弃","取消","继续竞秘","领取","重新开始","退出")
            or not page.only(("秘密交易",),(105,940,235,1015))
            or not _roaming(page,frame)):
        return None
    # VIII 在窄字中可被认成 VI，整页只采信回合分数，档位由进入后左侧实际高亮确认。
    lines=[t.text for t in page.labels if 1572<=t.x<=1783 and 975<=t.y<=1010 and "进行中" in t.text]
    if len(lines)!=1 or "难度" not in lines[0]:
        return None
    # 国服 1080p 大厅蓝色进度条最右端。单双位回合居中时文字重心会轻微移动。
    crops=[frame[990-h:990+h,1758-w:1758+w] for w,h in ((30,13),(28,14),(36,15))]
    words,_=vision.reader().text_recognizer(crops)
    for raw,confidence in words:
        parts=re.fullmatch(r"(\d{1,2})/(\d{1,2})",unicodedata.normalize("NFKC",raw).strip())
        if parts and confidence>=.60:
            current,total=map(int,parts.groups())
            if 1<=current<=total and lines[0].endswith(f"{current}/{total}"):
                return current,total
    return None


def opponent(page,frame):
    """核实当前牌组进度。教学以进场标记为准，常规入口检查漫游和挑战按钮。"""
    if (frame is None or page.safe().has("是否","消耗","领取","取消","确认","确定","解锁","放弃","结算","退出","继续竞秘")
            or not page.only(("秘密交易",),(105,940,235,1015))
            or sum(t.text=="挑战" for t in page.labels)>1):
        return None
    # 第一牌组共八关，后续牌组在大厅显示三关。只用进度识别入口，不据此选择档位。
    count=page.only(_COUNTS,(1586,970,1773,1020))
    if not count:
        # 已经进行中的挑战仍可进入对应的大关。这里只允许查看，不重新开局或结束原有进度。
        if (lobby_progress(page,frame) and _challenge_text(frame)
                and lobby_title(page) and reread(frame,[(159,66,58,22,NAMES)])):
            return vision.Label("挑战",1680,948)
        return None
    if sum("已通关" in t.text for t in page.labels)!=1:
        return None
    guide=page.has("进入红藤")
    if guide:
        if count.text!="已通关0/8" or not page.only(("进入红藤秘奔","进入红藤秘弈"),(1080,914,1278,983)):
            return None
    elif (not _roaming(page,frame)
            or not reread(frame,[(1684,992,51,22,(count.text,)),(1684,992,58,22,(count.text,))])):
        return None
    if not lobby_title(page,guide=guide):
        return None
    # 挑战图案缺失和识别到别的按钮分开处理。其他位置的同名按钮或原位冲突始终拦截。
    buttons=[a for a in page.labels if 1610<a.x<1750 and 920<a.y<970]
    if (len(buttons)>1 or any(a.text!="挑战" for a in buttons)
            or not buttons and (page.has("挑战") or not guide and not _challenge_text(frame))):
        return None
    if not reread(frame,[(159,66,55,18,NAMES),(159,66,58,22,NAMES),
                         (1680,948,45,22,("挑战",)),(1680,948,51,22,("挑战",))]):
        return None
    return vision.Label("挑战",1680,948)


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


def same_role(page,state):
    """将列表的局部编号与可见编号、姓名互相核对。缺字不追加限制，读数冲突时丢弃本帧。"""
    if state is None:
        return False
    for t in page.labels:
        if t.confidence<.55:
            continue
        if 375<=t.x<=476 and 798<=t.y<=887 and re.fullmatch(r"0[1-6]",t.text):
            if int(t.text)!=state.chapter:
                return False
        if abs(t.x-571)<=80 and abs(t.y-875)<=32:
            if any(t.text==deck.role and number!=state.chapter for number,deck in DECKS.items()):
                return False
    return True


def center(number):
    """根据样例左栏的首行中心 y=180、末行 y=954，计算从 1 计数的档位中心。"""
    return 180+round(110.5*(number-1))


def _row(frame,number,width):
    """返回选中、锁定和已通过三个标志。数字、锁、绿勾或边框残缺时返回空。"""
    y=center(number)
    tile=frame[y-47:y+47,49:256]
    gray=cv2.cvtColor(tile,cv2.COLOR_BGR2GRAY)
    # 实测八码的数字均高约 33 像素，数字中心 (164,y)，与左边锁分开。
    digits=gray[26:69,90:141]
    # 点击后光标仍在行内时，第一行实测原 2193 像素框里有 2190 点超过 65。
    # 仅在背景整体提亮时将灰度阈值移到 125。下面还要核对该行的金框，避免抬高锁定行阈值。
    hover=(digits>65).mean()>.82
    threshold=125 if hover else 65
    ys,xs=np.nonzero(digits>threshold)
    if (len(xs)<100 or abs(int(np.ptp(xs))+1-width)>4 or not 29<=np.ptp(ys)+1<=38
            or abs(int(xs.min())+int(xs.max())-50)>6):
        return None
    # 锁中心 (102,y)，实机灰度高于 65 的轮廓约 170 像素。明确区分暗色空槽与完整锁环和锁身。
    mask=gray[28:67,34:73]>threshold
    count=int(mask.sum())
    locked=118<=count<=315 and mask[10:29,10:29].sum()>22 and (
        mask[:9].sum()>8 and mask[-9:].sum()>8 and mask[:,:9].sum()>8 and mask[:,-9:].sum()>8)
    # 金框高亮行在上、下、左三条边均有宽金线。未选中项上沿只有一条细线。
    h,s,v=cv2.split(cv2.cvtColor(tile,cv2.COLOR_BGR2HSV))
    # 实机首通后，原锁位的绿勾与圆环约 269 个绿色亮点。分别核实环的上下左右和勾的三段笔画，
    # 同时要求左上和内侧下沿留空，不能把绿光、纯色和灰锁错认成已通关。
    green=((h>22)&(h<60)&(s>=77)&(v>124))[28:67,34:73]
    cleared=(162<=int(green.sum())<=551
             and all(part.sum()>=6 for part in (green[:8],green[-8:],green[:,:8],green[:,-8:],
                 green[13:21,7:15],green[21:27,15:22],green[8:16,27:35]))
             and green[10:14,12:20].sum()<=5 and green[26:30,22:27].sum()<=6)
    if cleared:
        locked=False
    elif green.sum()>21 or (not locked and count>21):
        return None
    gold=(h>7)&(h<38)&(s>=46)&(v>65)
    top,bottom,left=gold[:13,18:135].sum(),gold[-13:,18:135].sum(),gold[:,6:20].sum()
    active=top>212 and bottom>205 and left>119
    if hover and not active:
        return None
    # 教学遮罩退去后未选中项的下边沿实测 112～120，远低于选中项的 675～955。
    if not active and not (65<=top<=206 and bottom<151 and left<94):
        return None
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
    # 其余仅取页名、常规回合与开始按钮，避免把装饰文字和奖励数当成进入条件。
    boxes=tuple(ROOM_BOXES[i] for i in (0,1,3,4,5,6))
    tiles=[frame[t:b,l:r] for l,t,r,b in boxes]
    if any(tile.std()<8 for tile in tiles):
        return None
    rows,_=vision.reader().text_recognizer(tiles)
    # 前五框按普通页名和实际位置判别。最后一框仍由 room() 两个独立按钮框精读。
    if rows is None or len(rows)!=len(tiles) or rows[-1][1]<.55:
        return None
    values=tuple(unicodedata.normalize("NFKC","".join(w.split())) for w,_ in rows)
    # 这五条均为关卡列表原位页签，首帧可容错。按钮文字、行数、角色与下一帧完整页仍分别核对。
    expected=(NAMES,("关卡选择",),("常规回合数",),("首通奖励",),("竞秘奖励",))
    titles=tuple(vision.page_word(word,q,names) for word,(_,q),names in zip(values,rows,expected))
    if not all(titles) or values[-1]!="开始竞秘":
        return None
    values=(*titles,values[-1])
    labels=[vision.Label(word,(l+r)//2,(t+b)//2,float(score))
            for word,(_,score),(l,t,r,b) in zip(values[:-1],rows,boxes)]
    button=vision.Label("开始竞秘",1668,990,float(rows[-1][1]))
    return vision.Page((*labels,button)).safe()


def ongoing_room(page,frame):
    """识别已有进度的左右分支，只返回右侧继续游戏。难度采用左边金框，避免 VIII 被读成 VII。"""
    if not page.has("当前进度","继续游戏") or page.dialog() or page.blocking_notice():
        return None
    if (not page.safe().only(("关卡选择",),(94,66,224,106)) or not page.only(NAMES,(84,26,205,66))
            or not page.only(("常规回合数",),(1445,165,1610,224))
            or not page.only(("竞秘奖励",),(1447,743,1595,834))
            or page.has("放弃","领取","重置","是否","返回大厅","开始竞秘","确认","取消")):
        return None
    # 1080p 实测左下“结算”的中心为 (1558,990)，不把它纳入可点击对象。
    button=page.only(("继续游戏",),(1705,961,1856,1023))
    if not button or not any(t.text=="结算" and abs(t.x-1558)<48 and abs(t.y-990)<22 for t in page.labels):
        return None
    marks=[re.fullmatch(r"当前进度(\d{1,2})/(\d{1,2})",t.text) for t in page.labels
           if abs(t.x-1668)<94 and abs(t.y-922)<23 and "当前进度" in t.text]
    if len(marks)!=1 or not marks[0]:
        return None
    current,total=map(int,marks[0].groups())
    state=read_rows(frame,button)
    if not same_role(page,state) or not 1<=current<=total:
        return None
    return Room(state.selected,state.available,button,state.cleared,(current,total),state.total,state.chapter)


def room(page,frame):
    """从关卡页读取当前角色的完整列表和已开放难度，返回可选关或接续的状态。"""
    if (frame is None or frame.shape[:2]!=(1080,1920) or not page.only(("关卡选择",),(94,66,224,106))
            or not page.only(NAMES,(84,26,205,66))):
        return None
    if page.has("当前进度","继续游戏"):
        return ongoing_room(page,frame)
    if (page.safe().has("消耗","领取","确定","取消","是否","确认","退出","放弃","解锁条件","结算")
            or sum(t.text=="开始竞秘" for t in page.labels)>1):
        raise RuntimeError("关卡页有确认、领取或多个目标，未开局")
    if (not page.only(("常规回合数",),(1445,165,1610,224))
            or not page.only(("首通奖励",),(1447,607,1595,684))
            or not page.only(("竞秘奖励",),(1447,743,1595,834))):
        return None
    start=page.only(("开始竞秘",),(1594,958,1740,1021))
    if not start:
        # 右下扫光实测整页识别有 0.649 的临界值。完整同名仍在实测位置时，另以两种裁剪核对。
        if (not any(t.text=="开始竞秘" and abs(t.x-1668)<23 and abs(t.y-990)<13 for t in page.labels)
                or not reread(frame,[(1668,990,50,20,("开始竞秘",)),(1668,990,65,26,("开始竞秘",))])):
            return None
        start=vision.Label("开始竞秘",1668,990)
    # 档位以固定区域内的金框、勾、锁为准。样例八阶实机右侧标题丢失一个 I，
    # 但左侧数字宽度和金框均明确。后续选择仍会读取选中行，不会点击锁定项。
    state=read_rows(frame,start)
    return state if same_role(page,state) else None


def read_rows(frame,start):
    """读取当前角色完整的三行或八行。第四行缺失时须有另一组角色编号，不能把漏帧当成三关。"""
    selected=available=cleared=0
    for number,width in enumerate(WIDTHS,1):
        flags=_row(frame,number,width)
        if flags is None:
            if (number==4 and selected and all(_row(frame,k,WIDTHS[k-1]) is None for k in range(5,9))):
                # 02 阿芙实机左下角编号在 (430,844)，02 至 06 必须出现清楚的数字。
                # 即使 01 的下半栏在加载中也绝不会把第三关误判成它的最高难度。
                values,_=vision.reader().text_recognizer([frame[791:896,357:489],frame[797:896,366:495]])
                ids={int(t) for t,q in values if re.fullmatch("0[1-6]",t) and q>=.52}
                if not ids:
                    # 三档列表只在编号漏读时补读姓名。沿用 same_role 中心和范围，两框高分同名才补号。
                    names={deck.role:k for k,deck in DECKS.items() if k!=1}
                    words=vision.words_at(frame,(479,842,662,907),(491,846,651,903))
                    if (len(words)==2 and words[0][0]==words[1][0] and words[0][0] in names
                            and min(q for _,q in words)>=.65):
                        ids.add(names[words[0][0]])
                if len(ids)==1 and 1 not in ids:
                    return Room(selected,available,start,cleared,total=3,chapter=ids.pop())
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
    return Room(selected,available,start,cleared) if selected else None


def instruction(page):
    """核对首次关卡选择的两行教学，收起提示与真正开始是不同动作。"""
    hint=page.only(("点击开始竞秘",),(1130,945,1360,1025))
    if hint and page.only(("点击任意处继续",),(1110,1026,1380,1066)):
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
    if page.has("回合开始") and page.has("对手得分"):
        return True
    return bool(page.has("点击空白处继续")
                and (page.has("回合开始") or page.only(("回合开始",),(295,108,1640,700)))
                and (page.has("对手得分") or page.only(("对手得分",),(280,190,1660,874)))
                and sum(364<t.x<530 and 542<t.y<613 and t.confidence>=.65
                        and bool(re.fullmatch(r"回合[0-9]{1,2}/[0-9]{1,2}",t.text)) for t in page.labels)==1)


def banner_labels(page,frame):
    """在回合横幅上补读同一处低分的继续文字，返回原页或已核实的新页，绝不合成缺失的按钮。"""
    if (frame is None or not page.has("点击空白处继续")
            or not (round_banner(page) or page.has("回合开始","竞秘成功","胜利奖励")
                    and page.has("对手得分","秘密线索"))):
        return page
    # 沿用小回合横幅底部的继续区。最终统计的提示位于更低处，不能只凭同名文字跨页点击。
    hits=[t for t in page.labels if t.text=="点击空白处继续" and 870<=t.x<=1050 and 929<=t.y<=1002]
    if len(hits)!=1 or hits[0].confidence>=.65:
        return page
    label=hits[0]
    # 在实读中心分别取原按钮宽度的内外框。两个裁剪都须逐字命中并达到原 0.65 门槛。
    if not reread(frame,[(label.x,label.y,w,h,(label.text,)) for w,h in ((82,18),(90,22))]):
        return page
    return vision.Page(tuple(vision.Label(t.text,t.x,t.y,.65) if t is label else t for t in page.labels))


_SHOP_TITLE=(435,206,590,287)


def shop_heading(page):
    """仅作桌边服务的补读线索，不能用作忽略价格或操作的凭据。"""
    return bool(page.has("桌边服务") or page.only(("桌边服务",),_SHOP_TITLE))


def shop_labels(page,frame):
    """标题错字只引导同帧双裁剪。下一回合与标题都要实读原文，拒绝同一位置的其他操作。"""
    if frame is None or not shop_heading(page):
        return page
    title=page.only(("桌边服务",),_SHOP_TITLE)
    if not title:
        return page
    if not page.exact(("桌边服务",),_SHOP_TITLE):
        # 原位标题有误时先找独立的店内说明。任何资源提示均留在原页给后续校验。
        if not page.has("知情者","火漆印章","更换","收买"):
            return page
        checks=vision.words_at(frame,*((title.x-w,title.y-h,title.x+w,title.y+h) for w,h in ((55,20),(61,23))))
        if not all(text=="桌边服务" and q>=.65 for text,q in checks):
            return page
        original=[t for t in page.labels if (t.x,t.y)==(title.x,title.y)]
        if len(original)!=1 or original[0].text!=title.text and not vision.page_word(
                original[0].text,original[0].confidence,("桌边服务",)):
            return page
        page=vision.Page(tuple(vision.Label("桌边服务",t.x,t.y,min(q for _,q in checks))
                               if t is original[0] else t for t in page.labels))
    hits=[t for t in page.labels if t.text=="下一回合"]
    if len(hits)>1 or hits and not (abs(hits[0].x-1206)<25 and abs(hits[0].y-968)<16):
        return page
    if not hits or hits[0].confidence<.65:
        if (any(t.text!="下一回合" and abs(t.x-1206)<=76 and abs(t.y-968)<=25 for t in page.labels)
                or not hits and not page.has("知情者","火漆印章","更换","收买")):
            return page
        if not reread(frame,[(1206,968,49,18,("下一回合",)),(1206,968,53,21,("下一回合",))]):
            raise Moving("桌边服务的下一回合提示不稳定，未输入")
        if not hits:
            return vision.Page((*page.labels,vision.Label("下一回合",1206,968,.65)))
        return vision.Page(tuple(vision.Label(t.text,t.x,t.y,.65) if t is hits[0] else t for t in page.labels))
    return page


def shop_transition(page):
    """识别桌边过渡帧。仅货架价签尚在、导航未恢复时原地等待，不据此继续或购买。"""
    if not page.has("购买") or not (shop_heading(page) or page.has("知情者","火漆印章")):
        return False
    # 完整导航出现时仍必须严格核对，弹窗、费项和其他位置的购买不得当成动画。
    others=shop_content(page)
    if not others.has("购买"):
        return False
    prices=[t for t in page.labels if "购买" in t.text]
    if not all(_price_tag(t,transition=True) for t in prices):
        return False
    retained=vision.Page(tuple(t for t in page.labels if t not in prices)).safe()
    if retained.has("是否","确认","取消","支付","消耗","行程","领取","兑换","确定","补充","登录"):
        raise RuntimeError("货架过渡中出现资源或确认提示，未继续")
    return True


def _price_tag(label,*,transition=False):
    """只认实测两列两行内的票据和购买文字。过渡帧可容许残缺价签，绝不据此核价或发出购买。"""
    if not (min(abs(label.x-873),abs(label.x-1416))<=75 and min(abs(label.y-478),abs(label.y-700))<=25):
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
    return vision.Page(tuple(t for t in page.labels if not _price_tag(t)))


def tutorial_shop(page):
    """识别第一次桌边服务的指定教学。只返回被动的下一回合入口，不点商品。"""
    note=page.only(("现在让我们购买火漆印章",),(745,358,869,415))
    if (not note or not page.has("趋光") or not page.has("将最多3张选定传闻转换为月牙花色")
            or not page.only(("火漆印章0/2",),(1510,398,1720,474))
            or not page.only(("桌边服务",),(435,206,590,287))):
        return None
    clean=vision.Page(tuple(t for t in shop_content(page).labels if t is not note))
    if clean.safe().has("是否","消耗","领取","取消","确定","确认","退出","放弃","行程","提交","解锁"):
        return None
    return clean.only(("下一回合",),(1130,928,1273,996))


# 前三回合共有四个强制教学项目，每项在整局内只允许操作一次。数值为本局余额、标价、项目简称。
LESSON_ITEMS={"seal":("24","2","趋光"),"lager":("33","3","双料拉格"),
              "crown":("42","9","默契之冠"),"moon":("33","8","金月之冠")}


def lesson_item(page,frame,item):
    """核对最初三回合的强制教学道具。要求教学指引、指定本局线索余额、标价、图标与格位全对。"""
    if frame is None:
        return None
    if item not in LESSON_ITEMS:
        raise ValueError("不是已核实的教学道具")
    page=shop_labels(page,frame)
    balance,price,name=LESSON_ITEMS[item]
    # 第三回合第二个知情者位于右侧，相对左列横向平移 540 像素，单独核对名称、效果和顺序。
    dx=540 if item=="moon" else 0
    if item in ("crown","moon"):
        clean=shop_content(page).safe()
        guide="".join(t.text for t in sorted(page.labels,key=lambda t:t.x)
                      if 730<t.x-dx<965 and 370<t.y<408 and t.confidence>=.65)
        effect="月牙花色传闻计分时" if dx else "打出的传闻包含双发类型"
        count="知情者1/5" if dx else "知情者0/5"
        if (guide not in (f"点击收买「{name}」",f"点击收买「{name}』",f"点击收买『{name}』")
                or clean.has("是否","消耗","取消","确认","领取","退出","放弃","提交")
                or not page.only(("桌边服务",),(435,206,590,287))
                or not page.only(("下一回合",),(1130,928,1273,996))
                or not page.only((name,),(590+dx,285,702+dx,332))
                or not page.only((effect,),(595+dx,321,805+dx,356))
                or not page.only((count,),(261,202,402,264))):
            return None
        x,y=892+dx,477
        amount=(364,65,19,14,(balance,))
    elif item=="lager":
        # 左侧上下两个商品都叫双料拉格，教学箭头只指向第二格，固定价格 3 则局内线索。
        note=page.only(("点击购买",),(820,586,902,637))
        if not note or not page.only(("桌边服务",),(435,206,590,287)):
            return None
        clean=vision.Page(tuple(t for t in shop_content(page).labels if t is not note)).safe()
        if (clean.has("是否","消耗","取消","确认","领取","退出","放弃","提交")
                or not page.only(("下一回合",),(1130,928,1273,996))
                or not page.only(("双料拉格",),(596,508,708,553))
                or not page.only(("提升双发等级，+20传闻+2可信度",),(637,545,844,582))
                or not page.only(("火漆印章0/2",),(1510,398,1720,474))):
            return None
        x,y=892,699
        amount=(364,65,19,14,("33",))
    else:
        if not tutorial_shop(page) or not page.only(("「趋光」","「趋光』","「趋光","『趋光』"),(930,354,1021,420)):
            return None
        x,y=892,477
        amount=(365,65,23,20,("24",))
    if (any(t.text!=balance for t in page.labels if 336<t.x<394 and 41<t.y<86)
            or any(t.text!="购买" for t in page.labels if 859<t.x-dx<928 and abs(t.y-y)<16)
            or page.has("精力","货币","古董币","铁币","商店","支付","补充","确定","解锁","行程","兑换")):
        return None
    if not reread(frame,[amount,(364,65,17,16,(balance,)),(x,y,27,15,("购买",)),(x,y,25,15,("购买",))]):
        return None

    def same(a,b):
        """以归一化相关度比较同帧同一标志，允许图标尺寸和教学区域亮度不同。"""
        # 纯色模板在 OpenCV 的归一化相关系数模式中可能得到 1，先拒绝无对比度或近纯色的输入。
        if min(float(a.std()),float(b.std()))<12:
            return 0.
        first=cv2.resize(a,(26,34),interpolation=cv2.INTER_LINEAR)
        second=cv2.resize(b,(26,34),interpolation=cv2.INTER_LINEAR)
        return float(cv2.matchTemplate(first,second,cv2.TM_CCOEFF_NORMED)[0,0])

    # 单个数字识别器置信度上限很低，将价格与余额的原始像素正反拼接读两次，必须与两份独立余额完全一致。
    label=frame[y-14:y+14,829+dx:843+dx]
    wallet=frame[51:79,349:379]
    reads,_=vision.reader().text_recognizer([np.hstack((label,wallet)),np.hstack((wallet,label))])
    if len(reads)!=2 or any(t!=want or q<.65 for (t,q),want in zip(reads,(price+balance,balance+price))):
        return None
    # 前两项价格与余额首位一致，实测相关度为 0.92、0.87。第三项为 9，要独立看清上半闭环和右侧笔画。
    # 票据也须与局内红色线索同形，实测相关度 0.94。不能从余额直接猜价格。
    gray=cv2.cvtColor(frame,cv2.COLOR_BGR2GRAY)
    red=cv2.subtract(frame[:,:,2],frame[:,:,0])
    value=gray[y-7:y+7,832+dx:841+dx]
    other=same(gray[57:72,365:375],value)
    icon=red[y-10:y+10,805+dx:826+dx]
    if same(red[49:81,302:335],icon)<.86 or np.count_nonzero(icon>27)<102:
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
    elif same(gray[57:72,352:362],value)<.85 or (other<.85 if item=="lager" else other>.45):
        return None
    return vision.Label(f"教学·{price}则秘密线索换{name}",x,y)


def lesson(page):
    """识别实机牌桌的首次引导。未知提示遮罩必须停在原处，不能把下方牌桌当作可玩状态。"""
    if page.has("不同牌型将提供不同的基础传闻") and page.has("获取更高的传闻价值"):
        if (page.safe().has("是否","领取","购买","消耗","取消","确认","重试","结算")
                or not page.has("族中秘闻") or not page.has("四家族") or not page.has("三二互证")
                or not page.only(("出牌次数",),(1100,270,1315,328))):
            raise RuntimeError("未核实牌型表，未继续")
        close=page.only(("点击空白处继续",),(872,938,1048,1000))
        if not close:
            raise RuntimeError("牌型表尚未出现继续提示")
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
    if (page.only(("点击此处可以观察竞秘者",),(1584,102,1644,142))
            and page.only(("知情者0/5",),(277,124,369,163))
            and page.only(("火漆印章0/2",),(1555,325,1668,366))
            and page.only(("8/8",),(930,988,990,1023))
            and page.only(("出牌(4)","出牌（4）"),(1195,670,1258,712))
            and page.only(("弃牌(4)","弃牌（4）"),(661,670,720,712))):
        hint=page.only(("点击任意处继续",),(1584,163,1644,198))
        if hint:
            return "教学·观察竞秘者",hint
    # 第三回合是解释知情者效果的气泡，头像边框压住“桌边服务”底部，另核对两张皇冠与数量。
    if (page.has("桌边服务中，偶尔会出现情绪化的知情者") and page.has("普通知情者拥有更强力的效果")
            and page.only(("知情者0/5",),(269,205,394,259))
            and page.only(("默契之冠",),(584,287,708,332))
            and page.only(("金月之冠",),(1128,287,1254,332))
            and page.only(("下一回合",),(1120,936,1294,1005))):
        hint=page.only(("点击任意处继续",),(646,97,746,144))
        if hint:
            return "教学·知情者",hint
    if (page.only(("桌边服务",),(435,206,590,287)) and page.only(("下一回合",),(1130,928,1273,996))
            and (page.only(("更换",),(690,930,813,996)) or page.only(("52/52",),(1496,987,1609,1041)))):
        hint=page.only(("点击任意处继续",),(898,884,1030,938))
        if hint and page.has("回合结束后，将进入桌边服务") and page.has("拉格汽水，强化你的牌组"):
            return "教学·桌边服务",hint
    # 第一小回合只有自动增加的局内线索。屏幕同时有两种“继续”，先处理上层的教学。
    if (page.only(("竞秘成功",),(361,483,548,558)) and page.only(("回合1/6",),(374,552,527,613))
            and page.has("胜利奖励") and page.has("秘密线索") and page.has("剩余出牌次数")
            and page.only(("点击空白处继续",),(869,939,1050,1005))):
        hint=page.only(("点击任意处继续",),(744,387,1175,773))
        if hint and page.has("战胜对手后，可获得秘密线索"):
            return "教学·胜利线索",hint
        if (hint and page.only((extra,),(852,529,932,571)) and page.has("最多可额外获得5则")
                and abs(hint.x-886)<23 and abs(hint.y-637)<16):
            return "教学·额外线索",hint
    if page.has("回合") and page.has("知情者","火漆印章") and page.has("出牌","弃牌"):
        for kind,(first,second,x,y) in TIPS.items():
            button=page.only(("点击任意处继续",),(x-34,y-20,x+34,y+20))
            # 同族教程把继续文字放在指引上方，正文可以在其下两行。
            nearby=vision.Page(tuple(t for t in page.labels if abs(t.x-x)<358 and -142<y-t.y<190
                                     and t.confidence>=.65))
            if button and nearby.has(first) and nearby.has(second):
                return "教学·"+kind,button
    raise Moving("尚未核实牌桌引导，未向下方界面输入")


def marked(frame,faces,raised,*,seal=False):
    """逐张核对教学遮罩下的实际牌角、花色和高低。faces 要求与原定牌序完全一致，raised 从 1 起算。"""
    from engine import hand_vision as recog
    # 只校正实测约 65% 亮度的教学遮罩，普通牌桌不能走此分支。屏幕左右白边分别为 529 和 1409。
    rgb=cv2.cvtColor(cv2.convertScaleAbs(frame,alpha=1.54),cv2.COLOR_BGR2RGB)
    band=recog._hand_band(rgb)
    edges=recog._bounds(band)
    if not edges or abs(edges[0]-529)>13 or abs(edges[1]-1409)>15:
        return False
    for i,face in enumerate(faces,1):
        x=529+110*(i-1)
        top=recog.card_top(band,x)
        high=i in raised
        # 火漆印章选牌时整排比正常牌桌上移 48 像素，指引会覆盖第八张下半部。
        if abs(top-(742 if high else 809)+(48 if seal else 0))>6:
            return False
        if seal and i==8 and face=="7F" and not high:
            # 教学气泡的金边遮住羽毛下半截，只取上方 y=808..845 的完整绿色纹样。
            value,q=recog.rank(recog.glyph(rgb,x,top),recog.templates())
            h,s,v=cv2.split(cv2.cvtColor(rgb[808:845,1311:1397],cv2.COLOR_RGB2HSV))
            color=(s>=77)&(v>60)
            if value!="7" or q<.8 or color.sum()<160 or ((h[color]>=40)&(h[color]<=90)).mean()<.84:
                return False
            continue
        if not any(recog._matches_corner(rgb,x,top,face,recog.templates(),large)
                   for large in ((True,False) if high else (False,))):
            return False
    return True


# 首次教学按花色排序后依次为月牙 A、J，蔷薇 K、Q、9，雪花 10、8 及羽毛 7。
ORDERED=("AM","JM","KR","QR","9R","TS","8S","7F")
MOONS=("AM","KM","QM","JM","9M","TS","8S","7F")


def second_lesson(page,frame):
    """在教学的第二回合分辨固定的排序、选牌等提示，未通过回合与计分验证时不输入。"""
    hint=page.only(("刚刚购买的「趋光」火漆印章，能够改变手牌花色，",),(1138,219,1280,277))
    if not (hint or page.has("将手牌按花色排序","点击使用","组成同族牌型")
            or page.has("点击出牌") and page.has("回合2/6")):
        return None
    # 历史描述中的“购买”只排除这一行，其他任何购买字样一律中止。
    body=vision.Page(tuple(t for t in page.labels if t is not hint))
    if (frame is None or body.safe().has("是否","取消","确认","领取","退出","确定","消耗","行程","结算")
            or not page.only(("回合2/6",),(1620,56,1756,112))
            or not page.only(("对方:225",),(1739,126,1877,190))
            or not page.only(("我方:0",),(1511,131,1658,180))):
        raise Moving("第二回合的教学计分未稳定")
    if page.has("选择5张相同族色的手牌") and page.has("组成同族牌型"):
        # 程序仅在教学点亮的五张月牙牌全部相符后选第一张。实机教学会自行抬起整个组合。
        from engine import hand_vision as recog
        rgb=cv2.cvtColor(frame,cv2.COLOR_BGR2RGB)
        band=recog._hand_band(rgb)
        edges=recog._bounds(band)
        if (edges and abs(edges[0]-529)<=6 and abs(edges[1]-1082)<=7
                and page.only(("火漆印章0/2",),(1535,310,1694,387))
                and all(recog._matches_corner(rgb,x,recog.card_top(band,x),face,recog.templates())
                        for x,face in zip(range(529,1039,110),MOONS[:5]))):
            return "教学·五张月牙",vision.Label("月牙A",584,898)
    if (page.only(("点击出牌",),(1160,552,1298,623)) and page.has("同族1级")
            and page.only(("出牌(4)",),(1152,660,1304,722))
            and marked(frame,MOONS,{1,2,3,4,5})):
        return "教学·打出同族",vision.Label("出牌(4)",1228,692)
    if hint and page.only(("让我们来尝试点击使用它。",),(1000,259,1150,322)):
        # 图标位于 x=1608 的第一枚印章槽。四周亮框和白纸中央的深红色蜡印须同时存在。
        tile=frame[218:316,1577:1639]
        b,g,red=cv2.split(tile)
        wax=((red>g*1.6)&(red>b*1.5)&(red>74)).mean()
        if .38<wax<.65 and .22<(tile.min(2)>172).mean()<.50 and marked(frame,ORDERED,set()):
            return "教学·打开趋光",vision.Label("趋光",1608,260)
    # 使用和出售上下相距 55 像素。只认下方的使用字样、指引气泡和转换月牙花色的说明。
    if (page.only(("点击使用",),(1556,462,1671,526))
            and page.only(("月牙花色",),(1298,446,1424,518))
            and page.has("将最多3张选定") and page.has("转换为")
            and page.only(("使用",),(1580,388,1641,425))
            and reread(frame,[(1611,405,23,18,("使用",)),(1611,405,26,16,("使用",))])
            and marked(frame,ORDERED,set())):
        return "教学·使用趋光",vision.Label("使用",1611,405)
    # 第一次排序只点左下角点数，出现花色后不能再次触发。
    if (page.has("更罕见的同族牌型") and page.has("点击排序")
            and page.only(("火漆印章1/2",),(1535,310,1694,387))
            and page.only(("点数",),(305,872,404,930))
            and reread(frame,[(354,898,23,18,("点数",)),(354,898,26,16,("点数",))])):
        return "教学·花色排序",vision.Label("点数",354,898)
    raise Moving("花色排序教程尚未稳定")


def seal_hand(page,frame):
    """教学印章的专属选牌页不显示双方分数，核实完整说明和亮起的三张蔷薇牌。"""
    commit=page.only(("点击确定",),(1140,865,1278,930))
    if not (page.has("选择3张手牌，将它们变化为月牙花色") or (commit and page.has("月牙花色"))):
        return None
    if (frame is None or page.safe().has("是否","消耗","行程","领取","结算","支付","退出","放弃","出售")
            or any(t is not commit and "确定" in t.text for t in page.labels)
            or not page.only(("将最多3张选定传闻转换为月牙花色",),(851,600,1080,658))
            or not page.only(("知情者0/5",),(256,106,406,186))
            or not page.only(("取消",),(647,966,778,1010))
            or sum(t.text=="确认" and abs(t.x-1210)<45 and abs(t.y-989)<20 for t in page.labels)!=1
            or sum("确认" in t.text or "取消" in t.text for t in page.labels)!=2):
        raise Moving("等待印章教学选牌画面")
    if commit:
        # 教学提示叫“点击确定”，但实机按钮写的是“确认”。核对全部八张及三个抬起位置后只允许转花。
        if (page.has("选择3张手牌") or not marked(frame,ORDERED,{3,4,5},seal=True)
                or not reread(frame,[(1210,989,23,16,("确认",)),(1210,989,26,18,("确认",))])
                # 16 帧实测受金色扫光影响，最低通道亮度波动大。以均值 149 区分启用色，亮区稳定 94%。
                or (frame[971:1002,1091:1319].mean(2)>149).mean()<.84):
            raise Moving("月牙转花的三张牌还未核实，未确认")
        return "教学·转成月牙",vision.Label("确认",1210,989)
    # 这里点中最左侧亮牌，只允许指定的三张蔷薇牌亮起，不能选中其他花色。
    from engine import hand_vision as recog
    rgb=cv2.cvtColor(frame,cv2.COLOR_BGR2RGB)
    band=recog._hand_band(rgb)
    edges=recog._bounds(band)
    if (edges and abs(edges[0]-744)<=7 and abs(edges[1]-1083)<=7
            and all(abs(recog.card_top(band,x)-761)<=4
                    and recog._matches_corner(rgb,x,761,face,recog.templates())
                    for x,face in zip((749,859,969),("KR","QR","9R")))):
        return "教学·选择转花手牌",vision.Label("蔷薇K",804,849)
    raise Moving("转换牌的顺序或花色不符")


DISCARD_HAND=("AR","KR","QR","JS","TS","9S","8F","7F")
DISCARD_LINE="现在，让我们丢弃其余手牌，重新抽取，尝试凑出同"


def discard_tip(page,frame):
    """第三回合只按固定的弃牌教学操作。这里的“重新抽取”仅指从本副牌补五张，不能泛化为抽卡。"""
    # 现场复读有时漏掉“凑”。只放行这个完整的句子变体，后文、回合和五张真实牌角仍逐一比对。
    hint=page.only((DISCARD_LINE,DISCARD_LINE.replace("凑","")),(1030,682,1239,720))
    if not hint and not page.has("点击弃牌"):
        return None
    # 只剔除位于上方特定矩形的那句完整说明，所有其他资源字样仍留给安全检查。
    others=vision.Page(tuple(t for t in page.labels if t is not hint))
    if (frame is None or others.safe().has("是否","取消","确认","领取","退出","确定","消耗","行程","结算")
            or not page.only(("回合3/6",),(1620,56,1756,112))
            or not page.only(("对方:300",),(1739,126,1877,190))
            or not page.only(("我方:0",),(1511,131,1658,180))
            or not page.only(("弃牌(4)",),(627,662,751,725))):
        raise Moving("等待第三回合的指定教学")
    if hint and page.only(("族牌型。",),(824,718,985,756)):
        from engine import hand_vision as recog
        rgb=cv2.cvtColor(frame,cv2.COLOR_BGR2RGB)
        band=recog._hand_band(rgb)
        edges=recog._bounds(band)
        # 只亮起右侧五张，白框左缘比第 4 张的牌角向左 7 像素。使用实际牌角逐一核对。
        if (edges and abs(edges[0]-852)<=8 and abs(edges[1]-1409)<=6
                and all(recog._matches_corner(rgb,x,recog.card_top(band,x),face,recog.templates())
                        for x,face in zip(range(859,1300,110),DISCARD_HAND[3:]))):
            return "教学·选中末五张",vision.Label("雪花J",914,898)
    if (page.only(("点击弃牌",),(635,552,751,625)) and page.only(("连环1级",),(910,88,1010,133))
            and marked(frame,DISCARD_HAND,{4,5,6,7,8})):
        return "教学·弃掉末五张",page.only(("弃牌(4)",),(627,662,751,725))
    raise Moving("指定弃牌尚未核实")


PAIR_HAND=("AM","AR","KM","KR","TM","9R","8M","7R")
PAIR_AGAIN=("AM","AR","KM","KR","QR","JR","TM","9M")


def pairs_tip(page,frame):
    """第四、五回合双发教学，必须核实两个知情者、目标分与实际牌组，不能跨回合复用。"""
    fifth=bool(page.only(("回合5/6",),(1620,56,1756,112)))
    if not (page.has("现在点击排序，让手牌按点数进行排序","现在让我们打出双发牌型","再次尝试打出双发牌型")
            or page.has("回合4/6","回合5/6") and page.has("点击出牌")):
        return None
    if (frame is None or page.safe().has("是否","取消","确认","领取","退出","确定","消耗","行程","结算")
            or not page.only(("回合5/6" if fifth else "回合4/6",),(1620,56,1756,112))
            or not page.only(("对方:1500" if fifth else "对方:1000",),(1739,126,1877,190))
            or (fifth and crown_order(frame)!="金蓝")
            or not page.only(("我方:0",),(1511,131,1658,180))
            or not page.only(("知情者2/5",),(266,103,389,183))):
        raise Moving("等待双发教学计分稳定")
    if (page.only(("现在点击排序，让手牌按点数进行排序。",),(653,863,787,931))
            and page.only(("花色",),(301,867,411,931))
            and reread(frame,[(354,898,23,18,("花色",)),(354,898,26,16,("花色",))])):
        return "教学·点数排序",vision.Label("花色",354,898)
    text="现在让我们再次尝试打出双发牌型" if fifth else "现在让我们打出双发牌型"
    if page.only((text,text+"。"),(686,701,795,759)):
        # 第四回合只亮起月牙和蔷薇的 A、K 两对。其余手牌仍在教学遮罩下，不参与选择。
        from engine import hand_vision as recog
        rgb=cv2.cvtColor(frame,cv2.COLOR_BGR2RGB)
        band=recog._hand_band(rgb)
        edges=recog._bounds(band)
        if (edges and abs(edges[0]-529)<=5 and abs(edges[1]-978)<=6
                and all(recog._matches_corner(rgb,x,recog.card_top(band,x),face,recog.templates())
                        for x,face in zip(range(529,860,110),PAIR_HAND[:4]))):
            return "教学·两对",vision.Label("月牙A",584,898)
    if (page.only(("点击出牌",),(1160,552,1298,623)) and page.has("双发2级")
            and page.only(("出牌(4)",),(1152,660,1304,722))
            and marked(frame,PAIR_AGAIN if fifth else PAIR_HAND,{1,2,3,4})):
        return ("教学·再次双发" if fifth else "教学·打出双发"),vision.Label("出牌(4)",1228,692)
    raise Moving("请等待双发教学提示")


def crown_order(frame):
    """从两格皇冠核心的蓝金色像素返回“蓝金”、“金蓝”或空值，指引手势遮挡时不猜测。"""
    if frame is None or frame.shape[:2]!=(1080,1920):
        return ""
    order=""
    for y in (190,252):
        # 实机蓝色部分约 216 像素，金色约 500 像素。只接纳一种主色，避开卡框和彩色背景。
        h,s,v=cv2.split(cv2.cvtColor(frame[y-18:y+18,313:367],cv2.COLOR_BGR2HSV))
        blue=((h>=93)&(h<135)&(s>63)&(v>77)).sum()
        gold=((h>=12)&(h<35)&(s>54)&(v>120)).sum()
        if 122<=blue<460 and gold<58:
            order+="蓝"
        elif 270<=gold<780 and blue<58:
            order+="金"
        else:
            return ""
    return order if order in ("金蓝","蓝金") else ""


def reorder(ctx):
    """最后核对一次图标。只拖一次，必须读到金蓝顺序的两帧回执才能继续。"""
    vision.require_view(ctx,lambda frame:crown_order(frame)=="蓝金","教学皇冠原始顺序")
    ctx.reorder_crowns()
    stable=0
    for _ in range(42):
        ctx.check()
        frame=vision.observe(ctx)
        stable=stable+1 if frame is not None and crown_order(frame)=="金蓝" else 0
        if stable>=2:
            ctx.log("已核实金月在前、默契在后")
            return
        ctx.wait(.048)
    raise RuntimeError("未核实皇冠交换结果，不重试")


def directed(page,frame):
    """核对红蔷薇教学中的指定操作，只在核实对应牌与教学时返回单步动作。"""
    if page.has("默契之冠") and page.has("可信度乘算"):
        if (page.safe().has("购买","是否","取消","确认","领取","退出","确定","消耗","行程","结算")
                or not page.only(("回合5/6",),(1620,56,1756,112))
                or not page.only(("对方:1500",),(1739,126,1877,190))
                or not page.only(("我方:0",),(1511,131,1658,180))
                or not page.only(("知情者2/5",),(266,103,389,183))
                or not page.has("放在最后生效以获取更高的可信度") or crown_order(frame)!="蓝金"):
            raise Moving("等待两枚知情者顺序稳定")
        return "教学·调整顺序",vision.Label("默契之冠",340,190)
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
    if (frame is None or page.safe().has("消耗","确认","领取","购买","是否","取消","确定","结算","放弃","退出")
            or not page.only(("回合1/6",),(1620,56,1756,112))
            or not page.only(("对方:120",),(1739,126,1877,190))
            or any(t.text!="8/8" for t in page.labels if 926<t.x<1004 and 986<t.y<1027)
            or not (page.only(("8/8",),(926,986,1004,1027))
                    or reread(frame,[(961,1006,22,14,("8/8",)),(961,1006,26,16,("8/8",))]))):
        raise RuntimeError("无法核实首局的指定步骤")
    # 左上两个图标相距很近，完整箭头说明、亮起的牌型图标和已选择的两张 K 都吻合才打开。
    if (page.only(("点击此处，可以查看对局中的所有牌型。",),(370,25,564,92))
            and page.only(("成对1级",),(910,88,1010,133)) and page.only(("我方:21",),(1511,131,1658,180))
            # 引导发光动画使亮像素占比实测在 24% 到 46% 之间波动。
            and .19<(frame[39:78,118:168].mean(2)>145).mean()<.54
            and marked(frame,("KM","KR","QR","JR","TR","9R","8R","7R"),{1,2})):
        return "教学·查看牌型",vision.Label("查看牌型",143,58)
    # 第二步亮出手牌最左的月牙 K 与蔷薇 K。教学中点最左的 K 会自动抬起这两张，不能再点第二张。
    if (page.has("打出两张手牌") and page.has("单张手牌的传闻价值")
            and page.only(("我方:21",),(1509,131,1658,180)) and page.only(("出牌(3)",),(1150,660,1304,722))):
        from engine import hand_vision as recog
        rgb=cv2.cvtColor(frame,cv2.COLOR_BGR2RGB)
        band=recog._hand_band(rgb)
        bounds=recog._bounds(band)
        if bounds and abs(bounds[0]-529)<=12 and abs(bounds[1]-752)<=13:
            first=recog.card_top(band,529)
            second=recog.card_top(band,639)
            if (abs(second-809)<=5 and recog._matches_corner(rgb,639,second,"KR",recog.templates())):
                if abs(first-809)<=5 and recog._matches_corner(rgb,529,first,"KM",recog.templates()):
                    return "教学·第一张K",vision.Label("月牙K",584,898)
        raise RuntimeError("没有看清两张指定手牌的抬起状态")
    # 只有教学提示、指定出牌数和完整牌组都相符，才允许提交被指引的这一张。
    if page.only(("点击出牌",),(1164,550,1298,623)):
        pair=page.only(("出牌(3)",),(1145,658,1311,730))
        if (pair and page.only(("我方:21",),(1511,131,1658,180)) and page.has("成对1级")
                and (frame[673:712,1119:1301].min(2)>172).mean()>.45
                and marked(frame,("KM","KR","QR","JR","TR","9R","8R","7R"),{1,2})):
            return "教学·打出两张K",pair
        button=page.only(("出牌(4)",),(1145,658,1311,730))
        if (button and page.only(("我方:0",),(1511,131,1658,180)) and page.has("散证1级")
                and (frame[673:712,1119:1301].min(2)>172).mean()>.45
                and marked(frame,("AR","KM","KR","QR","JR","TR","9R","8R"),{1})):
            return "教学·打出蔷薇A",button
        raise RuntimeError("教学出牌的牌序、次数或提示不符，未出牌")
    # 第一张教学牌实机中心 x=584。仅此牌在教学框内亮起，牌盘其余部分被压暗。
    if (page.only(("我方:0",),(1511,131,1658,180)) and page.has("提供11点传闻值")
            and page.has("提供10点传闻值") and page.only(("出牌(4)",),(1150,660,1304,722))):
        from engine import hand_vision as recog
        rgb=cv2.cvtColor(frame,cv2.COLOR_BGR2RGB)
        bounds=recog._bounds(recog._hand_band(rgb))
        if (bounds and abs(bounds[0]-529)<=4 and abs(bounds[1]-647)<=6
                and recog._matches_corner(rgb,529,808,"AR",recog.templates())):
            return "教学·蔷薇A",vision.Label("蔷薇A",584,898)
    raise RuntimeError("教学指定的牌与实际亮起的牌不一致，未操作")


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
    """按教学动作复核升起牌组与提交文字，两项均未发生改变才允许点击。"""
    expected={
        "教学·打出蔷薇A":(("AR","KM","KR","QR","JR","TR","9R","8R"),{1}),
        "教学·打出两张K":(("KM","KR","QR","JR","TR","9R","8R","7R"),{1,2}),
        "教学·打出同族":(MOONS,{1,2,3,4,5}),
        "教学·弃掉末五张":(DISCARD_HAND,{4,5,6,7,8}),
        "教学·打出双发":(PAIR_HAND,{1,2,3,4}),
        "教学·再次双发":(PAIR_AGAIN,{1,2,3,4}),
    }
    if kind not in expected:
        return False
    # 弃牌与出牌都只取一次新帧，弃牌看原位按钮，出牌看金色扫光下的深色字形。
    # 只重读当前手牌与同一按钮，不重选已举起的牌或再次出牌。
    if kind=="教学·弃掉末五张":
        vision.unchanged(ctx,frame,button,accept=lambda fresh:marked(fresh,*expected[kind]))
    else:
        vision.require_view(ctx,lambda fresh:ink(frame,fresh,button) and marked(fresh,*expected[kind]),
                            "教学牌型及出牌按钮")
    return True


def counters(page,frame):
    """实机同一标签上有“出牌(4)”之类的次数，按原位置回读两次并拆成标准按钮及次数。"""
    # 兼容旧版将按钮与剩余次数分开标注的界面，不将菜单、策略讲解或结果误识别成新牌桌。
    if not page.vine() or not (page.has("牌(","牌（") or page.has("知情者") and page.has("火漆印章")):
        return page
    # 实测上下文含手牌数、出弃牌键及对应次数。手牌数在 0.61 左右波动，双裁剪可达 0.74。
    # 原来的 44 像素框针对 8/8。整页已看到双位容量时两侧各多保留 10 像素，容纳 12/12。
    wide=any(abs(t.x-961)<50 and abs(t.y-1006)<18 and
             re.fullmatch(r"[0-9]{1,2}/1[0-2]",unicodedata.normalize("NFKC",t.text)) for t in page.labels)
    widths=((32,14),(36,16)) if wide else ((22,14),(26,16))
    fields=(("弃牌",692,692,((42,18),(47,18))),("出牌",1228,692,((42,18),(47,18))),
            ("",961,1006,widths))
    tiles=[frame[y-h:y+h,x-w:x+w] for _,x,y,sizes in fields for w,h in sizes]
    result,_=vision.reader().text_recognizer(tiles)
    if len(result)!=len(tiles):
        raise Moving("牌桌次数未完整显示")
    out=list(page.labels)
    for i,(key,x,y,_) in enumerate(fields):
        both=result[2*i:2*i+2]
        readings={unicodedata.normalize("NFKC",t).replace(" ","") for t,_ in both}
        q=float(min(score for _,score in both))
        if len(readings)!=1 or q<.65:
            raise Moving("牌桌次数的两次读取不符")
        word=readings.pop()
        matches=[t for t in page.labels if abs(t.x-x)<50 and abs(t.y-y)<18]
        if len(matches)>1 or any(unicodedata.normalize("NFKC",t.text)!=word for t in matches):
            raise Moving("牌桌次数与本帧读数不符")
        if matches:
            marker=matches[0]
            out.remove(marker)
            x,y=marker.x,marker.y
        if key:
            number=re.fullmatch(key+r"\(([0-7])\)",word)
            if not number:
                raise Moving("没有完整识别出牌或弃牌剩余次数")
            out.extend((vision.Label(key,x,y,q),vision.Label(key+number[1],x,y,q)))
        elif re.fullmatch(r"[0-9]{1,2}/[0-9]{1,2}",word):
            out.append(vision.Label(word,x,y,q))
        else:
            raise Moving("牌盘右下的手牌数量不完整")
    return vision.Page(tuple(out))
