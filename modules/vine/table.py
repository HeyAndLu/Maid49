"""单帧牌局识别与判定，不持有执行器。"""
from dataclasses import replace
import threading
import weakref
import math
import cv2
import re
from modules.vine.strategy import table_fields, vine_ui, hand_vision as recog
from modules.vine.geometry import inside, one, sections
from modules.vine.strategy.table_fields import ChangingTable, NEXT_ROUND, clean as _text
from modules.control.vision import vision
from modules.control.vision.vision import Label, Page, PAGE_SCORE


# 国服实机有八级包厢。旧版三档文本仍可识别，不自动跨角色、解锁、购买或进入红藤尽头。
DIFFICULTIES = vine_ui.DIFFICULTIES


ROOM_CHOICES = vine_ui.ROOM_CHOICES


# 这三类动作都不提交手牌，不花线索或行程。教学、商店交易、领奖和重开不借这条路径重试。
TURN_PAGES={"胜利奖励":"vt_win","下一回合":"vt_next","回合开始":"vt_start"}


class TablePrompt(RuntimeError):
    """红藤明确出现资源或确认选项。只报告给玩家，不尝试关闭或继续。"""


class FadingGuide(vine_ui.Moving):
    """只有原教学区的孤立文字。禁止点它，也不能点击下层牌桌。"""


class UnsentHand(RuntimeError):
    """尚未做出手牌操作，重新读取发牌结果并重新计算整手。不得用于点击后的异常。"""
    def __init__(self,message,*,exhausted=False):
        super().__init__(message)
        self.exhausted=exhausted


def hand(frame, *, pure=False):
    """返回带位置、选中状态的有序手牌。少牌、模糊、重复或未确认花色时拒绝操作。"""
    last_count = recog.LAST_N[0]
    rgb=cv2.cvtColor(frame,cv2.COLOR_BGR2RGB)
    cards=recog.read_hand(rgb,pure=True) if pure else recog.read_hand(rgb)
    # 新识别器已经一次性处理抬高和重叠。拒识时保留上次张数，避免连续重复读相同画面。
    if (not 5 <= len(cards) <= 12 or not pure and len({c["card"] for c in cards}) != len(cards)
            or any(c["rank_conf"] < .8 or c["suit_conf"] < .60 for c in cards)):
        # 发牌动画只露出几张牌时不能用这次的错误张数覆盖上一帧的基准。
        recog.LAST_N[0] = last_count
        raise ChangingTable("无法可靠识别全部手牌，未操作")
    if pure:
        for card in cards:
            card["pure"]=True
    return cards


def resume_hand(page,frame,state):
    """普通整手拒识后才查两色同码。角色冲突不能靠牌面覆盖，无文字时另核每张重牌的两角。"""
    if state.get("chapter") or state.get("pure") or state.get("selecting") or not page.vine() or page.blocking_notice():
        return None
    from modules.control.vision import vision
    from modules.vine.strategy.gambit_rules import DECKS
    # 只收完整角色名或牌组名，说明中的子串、同色或同码本身都不能确定牌组。
    labels={name:number for number,deck in DECKS.items()
            for name in (deck.role,deck.name,"角色:"+deck.role,"牌组:"+deck.name)}
    seen=[t for t in page.labels if _text(t) in labels]
    if seen and (any(labels[_text(t)]!=6 for t in seen)
                 or not any(t.bounds and vision.confirm_word(frame,t) for t in seen)):
        raise ChangingTable("角色或牌组文字冲突或未核清，未启用两色同码")
    # 牌桌可能只有头像。仍由完整读牌器核唯一布局、逐格点色和限两份规则。
    # 没有角色名时必须有独立的牌数栏，具体分子和分母由 _session 紧接着统一核对。
    if not seen and not any(t.bounds and inside(t,table_fields.SIZE) and "/" in _text(t) for t in page.labels):
        raise ChangingTable("无牌组文字且未定位手牌计数栏")
    last_count=recog.LAST_N[0]
    try:
        cards=hand(frame,pure=True)
    except ChangingTable as exc:
        raise ChangingTable("普通和两色布局均未读到唯一完整牌列") from exc
    if len({c["card"] for c in cards})==len(cards):
        recog.LAST_N[0]=last_count
        raise ChangingTable("两色补读没有独立同码牌位")
    if not seen and (issue:=recog.duplicate_issue(frame[:,:,::-1],cards)):
        recog.LAST_N[0]=last_count
        raise ChangingTable(issue)
    return cards


def signature(cards):
    """返回从左到右的牌面和从 1 起算的选中序号，以便在新截图上复核。"""
    return ([c["card"] for c in cards],
            {i for i, card in enumerate(cards, 1) if card["selected"]})


def selected_cards(frame, original, *, refresh=False, lifting=False):
    """返回当前画面相对原手牌抬起的序号，牌角、花色或位置有疑问时返回 None。"""
    return recog.checked_selection(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB), original,
                                   refresh=refresh,lifting=lifting)


def _counter_pattern(item,text):
    """只选牌桌已有位置的完整数字，掌中分子、容量和出弃次数均不从预期手牌推算。"""
    if inside(item,(911,983,1011,1028)):
        size=re.fullmatch(r"([0-9]{1,2})/([0-9]{1,2})",text)
        if size and 5<=int(size[1])<=int(size[2])<=12:
            return r"[0-9]{1,2}/[0-9]{1,2}"
    for key,box in (("出牌",table_fields.PLAY),("弃牌",table_fields.DROP)):
        if text.startswith(key) and inside(item,box):
            return key+r"(?:\([0-7]\)|(?:次数)?:?[0-7])"
    if text.startswith("回合"):
        return r"回合:?[0-9]{1,2}/[0-9]{1,2}"
    if inside(item,(1480,138,1900,179)):
        return r"(?:(?:我方|对方)(?:得分)?:?)?[0-9][0-9,]{0,9}"
    if inside(item,(823,85,1094,134)) and text.endswith("级"):
        return r"[一-鿿]{2,8}[1-9][0-9]?级"
    return None


def _review_numbers(page,frame,items):
    """同一框只算原标签的一票。补读只能确认原文，不能更改列名、位数、位置或相邻读数。"""
    labels=None
    # 下游仍核同栏冲突。首读已过普通门槛的文字不必逐项做格式匹配和局部补读。
    minimum=math.nextafter(PAGE_SCORE,1.)
    for index,item in items:
        if not item.bounds or item.confidence>=minimum:
            continue
        word=_text(item)
        pattern=_counter_pattern(item,word)
        if not pattern or not re.fullmatch(pattern,word):
            continue
        text,score=vision.ocr_review.reconsider(frame,item.bounds,(word,item.confidence),
                                               pattern=pattern,minimum=minimum)
        if minimum<=score<=1 and _text(replace(item,text=text))==word:
            if labels is None:
                labels=list(page.labels)
            labels[index]=replace(item,confidence=score)
    return page if labels is None else replace(page,labels=tuple(labels))


def round_token(page):
    """左栏完整编号可与现场横幅互证。不同回合的实读不因其中之一较弱而丢失冲突。"""
    turns=[t for t in page.labels if re.fullmatch(r"回合[1-9][0-9]?/[1-9][0-9]?",_text(t))]
    values={_text(t) for t in turns}
    if len(values)!=1:
        return None
    token=next(iter(values))
    first,total=map(int,token[2:].split("/"))
    if first>total:
        return None
    if any(t.bounds and PAGE_SCORE<t.confidence<=1 and inside(t,(364,542,530,613)) for t in turns):
        return token
    return vine_ui.round_token(page)


def review_banner(page,frame):
    """横幅没有出弃按钮，不能等到牌桌才补回合号。左栏整行唯一且同帧有横幅才复核。"""
    hits=[(i,t) for i,t in enumerate(page.labels) if t.text.startswith("回合") and "/" in _text(t)
          and inside(t,(364,542,530,613))]
    if (frame is None or len(hits)!=1 or hits[0][1].confidence>PAGE_SCORE
            or not page.has("对手得分","胜利奖励") or page.blocking_notice()
            or page.has("领取","行程","消耗","支付","确认","放弃","结算","重新挑战")):
        return page
    return _review_numbers(page,frame,hits)


_turn_read=threading.local()


def _table_controls(page):
    """回合栏漏字时只提名牌桌供局部复查，不凭按钮推断回合或签发点击。"""
    return (page.has("对方","火漆") and
            all(any(t.bounds and inside(t,box) and _text(t).startswith(key) for t in page.labels)
                for key,box in (("出牌",table_fields.PLAY),("弃牌",table_fields.DROP))))


def _read_round(page,frame):
    """仅在有真实牌桌控件、缺完整回合行时补右上角；绝不把上手编号填进本手。"""
    pattern=r"回合:?[1-9][0-9]?/[1-9][0-9]?"
    if any(re.fullmatch(pattern,_text(t)) for t in page.labels) or not _table_controls(page):
        return page
    # 与教学牌桌的实测回合栏相同，只接纳一个完整值。存在残缺数字时须与补出的原文相容。
    box=(1620,56,1756,112)
    local=sections(frame,(box,))
    hits=[t for t in local.labels if t.bounds and re.fullmatch(pattern,_text(t))]
    if len(hits)!=1 or not PAGE_SCORE<hits[0].confidence<=1:
        return page
    word=_text(hits[0]).replace(":","")
    fragments=[_text(t).replace(":","") for t in page.labels if inside(t,box) and "回合" in _text(t)]
    if any(any(c.isdigit() for c in part) and part not in word for part in fragments):
        return page
    return replace(page,labels=page.labels+(hits[0],))


def counters(page,frame):
    """同一不可写整帧只拆一次次数与张数。局部补字产生的不同页面不能复用原结果。"""
    reusable=frame is not None and not frame.flags.writeable
    previous=getattr(_turn_read,"last",None) if reusable else None
    if previous and previous[0]() is frame and (page is previous[1] or page is previous[2]):
        return previous[2]
    source=page
    if frame is not None and not page.blocking_notice():
        page=_read_round(page,frame)
        if page.vine():
            page=_review_numbers(page,frame,enumerate(page.labels))
    result=vine_ui.counters(page,frame)
    if reusable:
        _turn_read.last=weakref.ref(frame),source,result
    return result


def _hand_count(page,cards):
    """牌桌、选牌与恢复都以同一实牌数核分子、容量和残字。"""
    table_fields.check_size(page,len(cards))


def _terminal_result(page):
    """只读终局类型与说明。独立的统计、分叉、报价、实收展示都不提供输入或到账凭据。"""
    if (page.blocking_notice() or vine_ui.guide_topic(page)
            or page.has("点击任意处继续","在结算时","放弃","确认","取消","确定","是否","下一回合","回合开始")
            or sum(t.text in ("竞秘成功","竞秘失败") for t in page.labels)!=1
            or page.has("竞秘成功") and page.has("竞秘失败")):
        return None
    # 分叉的“结算”会被扫光压暗，必须由左侧胜局、满回合和另一枚完整选项共同证明。
    if choice:=vine_ui.final_choice(page):
        if (sum(t.text=="红藤尽头" for t in page.labels)==1 and sum(t.text=="结算" for t in page.labels)==1
                and round_token(page) and not page.has("点击空白处继续","获得道具")):
            return "分叉",choice
        return None
    if page.has("红藤尽头","结算","胜利奖励","剩余出牌次数","桌边服务") or page.vine():
        return None
    title=one(page,("竞秘成功","竞秘失败"),(850,157,1070,248))
    if not title:
        return None
    if report:=vine_ui.report(page):
        if not page.has("获得道具","领取奖励","重新挑战","消耗","跳过","退出"):
            return "统计",report
        return None
    # 中间小回合的胜利在左栏。终页必须有居中胜负、道具栏和本版式的完整底栏，次序按实测位置。
    goods=one(page,("获得道具",),(840,367,1075,451))
    if not goods or goods.y<=title.y or page.has("点击空白处继续","出牌次数"):
        return None
    controls=("跳过","跳过并退出","退出","重新挑战","领取奖励")
    buttons=sorted((t for t in page.labels if t.text in controls),key=lambda t:t.x)
    names=tuple(t.text for t in buttons)
    if any(t.y<=goods.y or not t.bounds for t in buttons) or any(
            a.bounds[2]>b.bounds[0] for a,b in zip(buttons,buttons[1:])):
        return None
    won=title.text=="竞秘成功"
    # 公共休息室主动结束在 2/8 时没有可领奖励，只有退出和重开，不能当成领后的双按钮页。
    if not won and names==("退出","重新挑战"):
        empty=one(page,("无可领取的竞秘奖励",),(849,635,1075,695))
        if (empty and title.y<goods.y<empty.y<buttons[0].y and not page.has("消耗","领取奖励","已领取","跳过","支付")
                and one(page,("退出",),(666,966,751,1015),minimum=.55)
                and one(page,("重新挑战",),(1120,959,1308,1025))):
            return "无奖励",title.text
        return None
    if won and names==("退出","重新挑战"):
        # “已领取”只可作为被动状态，不能由它推算到账金额或认领另一笔奖励。
        if (page.has("消耗","跳过") or any("领取" in t.text and t.text!="已领取" for t in page.labels)
                or not one(page,("退出",),(682,975,730,1005),minimum=.55)
                or not one(page,("重新挑战",),(1140,966,1295,1015))):
            return None
        return "展示",title.text
    if (page.has("已领取") or not page.has("空闲行程","消耗")
            or not one(page,("领取奖励",),(1112,955,1374,1026))):
        return None
    if won and names==("跳过","领取奖励") and one(page,("跳过",),(634,955,778,1024),minimum=.55):
        return "报价",title.text
    # 复打胜局是“跳过并退出”，败局是“退出”。这两种三按钮布局不与领后双按钮互借。
    first="跳过并退出" if won else "退出"
    if (names==(first,"重新挑战","领取奖励") and one(page,(first,),(529,959,711,1022),minimum=.55)
            and one(page,("重新挑战",),(884,959,1049,1022))):
        return "报价",title.text
    return None


def _terminal(page):
    """仅为牌桌分类提供布尔值。实际输入仍由独立业务确认。"""
    return _terminal_result(page) is not None


def same_navigation(kind,first,current):
    """两次独立读齐的免费横幅按本页和各自实测锚点比较，不能用两帧中心互减代替各自搜索。"""
    if (kind=="胜利奖励" and first and current and first.text==current.text==kind):
        return all(t.bounds and inside(t,(295,108,1640,700)) for t in (first,current))
    return vine_ui.same_observation(kind,first,current)


def _round_won(page):
    """左侧小回合横幅只作翻页或遮挡依据，不影响居中终局、领取和实收判断。"""
    box=(361,483,548,558)
    hits=[t for t in page.labels if t.text=="竞秘成功" and inside(t,box)]
    if len(hits)==1 and hits[0].bounds and PAGE_SCORE<hits[0].confidence<=1:
        return True
    return len(hits)<=1 and bool(page.only(("竞秘成功",),box))


def shop_overlap(page):
    """已见商店导航时，横幅仍在会盖住控件。这里只判等待，不证明购买或翻页。"""
    return bool(_round_won(page) or vine_ui.round_banner(page)
                or page.has("秘密线索") and any(
                    PAGE_SCORE<t.confidence<=1 and inside(t,(1252,474,1395,526)) and _text(t).lstrip("+→")=="胜利奖励"
                    for t in page.labels))


def decision(page,*,observed=None):
    """识别牌局内可执行的唯一操作，返回类别及对应按钮。未知页面不发输入。"""
    if page.has("补充", "行程不足", "购买铁币", "铁币不足", "充值", "兑换", "确认", "取消", "支付",
                "登录", "是否使用", "是否购买", "解锁条件", "未解锁", "锁定中", "不可用"):
        raise TablePrompt("牌局出现资源、锁定或确认提示，已停止")
    # 普通商店会同时列出商品的购买按钮。只忽略这些价格标签，断网、登录与付费弹窗仍须拦截。
    content=None
    if page.has("购买"):
        content=vine_ui.stable_shop_content(page)
        if content is None:
            return "等待",None
    store_title=page.exact(("桌边服务",),(435,206,590,287))
    next_round=one(page,("下一回合",),NEXT_ROUND) if store_title else None
    shop = store_title and (next_round or page.exact(("下一回合",),NEXT_ROUND))
    if shop:
        (vine_ui.shop_content(page) if content is None else content).safe()
    else:
        page.safe()
    # 教学正文也有“在结算时”。残缺提示只支持继续读图，不能清掉原手回执或结束本局记录。
    if page.has("在结算时","点击任意处继续"):
        return "等待",None
    if not shop and (result:=_terminal_result(page)):
        if observed is not None:
            observed["terminal"]=result
        return "结算",None
    if not shop and (page.has("领取奖励","竞秘失败","重新挑战","红藤尽头","竞秘胜利","结算","已领取","获得道具")
                     or page.only(("竞秘成功",),(850,157,1070,248))):
        return "等待",None
    if (shop and page.has("领取")) or any(_text(item) == "确定" for item in page.labels):
        raise TablePrompt("画面仍有领取或确认提示，未继续")
    if shop and shop_overlap(page):
        return "等待",None

    # 横幅有继续提示时只按本帧唯一提示。旧版无提示时仍须找到标题，不使用固定空白点。
    if vine_ui.round_banner(page):
        # 国服中央人物会摆动，直接核对下方继续文字与回合编号，不能把人物当静止按钮复查。
        if page.has("点击空白处继续") or page.has("胜利奖励"):
            close=one(page,("点击空白处继续",),(870,929,1050,1002))
            numbers=[i for i in page.labels if re.fullmatch(r"回合[0-9]{1,2}/[0-9]{1,2}",_text(i))
                     and PAGE_SCORE<i.confidence<=1 and inside(i,(364,542,530,613))]
            if close and len(numbers)==1 and round_token(page) and not page.has("行程","领取","放弃"):
                return "回合开始",close
            return "等待",None
        anchor=one(page,("回合开始",),(295,108,1640,700))
        return ("回合开始",anchor) if anchor else ("等待",None)
    if page.has("胜利奖励") and page.has("秘密线索"):
        if page.has("竞秘成功","点击空白处继续"):
            # 国服实机局内小回合只显示局内线索。剩余行程、领取、放弃或未结束教学不能按空白处。
            if page.has("行程","领取","放弃","消耗","点击任意处继续"):
                raise TablePrompt("胜利页还有其他操作，未继续")
            close=one(page,("点击空白处继续",),(870,929,1050,1002))
            # 第四次出牌取胜时少了剩余次数行。只凭同一回合、左侧胜利、右侧线索及奖励区核实。
            # 右上有费用或只有残缺文字时不能回落到旧版中间的空白位置。
            rounds=[t for t in page.labels if inside(t,(364,542,530,613)) and PAGE_SCORE<t.confidence<=1
                    and re.fullmatch(r"回合[1-9][0-9]?/[1-9][0-9]?",_text(t))]
            # 线索栏目左侧的“+”在闪光时会和文字合并，括号则可能单侧读成半角。先统一全半角。
            bonus=Page(tuple(Label(_text(t).lstrip("+→"),t.x,t.y,t.confidence,bounds=t.bounds,sample=t.sample)
                             for t in page.labels if inside(t,(1250,415,1495,589))))
            # 最后一次出牌取胜的现场，左侧箭头有时与“胜利奖励”合并。仍要求同位奖励栏、回合和继续提示。
            title=one(bonus,("胜利奖励",),(1252,474,1395,526))
            clues=one(bonus,("[秘密线索]获得","【秘密线索】获得","[秘密线索获得"),(1273,416,1492,483))
            # Ⅶ 第 12/14 回合最后一手获胜、没有额外线索时，只展示合计和基础奖励两行。
            # 核实实际左右栏与上下关系即可。附加奖励不参与翻页，也不从省略的项目推算收入。
            last=(len(rounds)==1 and title and clues and clues.y<title.y
                  and all(t.x>rounds[0].x for t in (clues,title)))
            passed=_round_won(page)
            return ("胜利奖励",close) if close and passed and (last or page.has("剩余出牌次数")) else ("等待",None)
        anchor=one(page,("胜利奖励",),(295,108,1640,700))
        return ("胜利奖励",anchor) if anchor else ("等待",None)
    if page.has("难度", "红藤秘弈", "竞秘规则"):
        start = one(page,("开始竞秘",), table_fields.START)
        if start:
            return "开始竞秘", start
        # 角色选择只接受「已通关 n/3」和唯一挑战按钮。不得把其他副本的挑战入口当成竞秘。
        challenge = one(page,("挑战",), table_fields.CHALLENGE)
        if (challenge and page.has("红藤秘弈", "竞秘规则")
                and any(re.fullmatch(r"已通关:?[0-3]/3", _text(item))
                        and PAGE_SCORE<item.confidence<=1 for item in page.labels)):
            return "进入难度页", challenge
    if shop:
        # 这里只定位下一回合，不从整页识别结果直接购买或刷新。
        if next_round:
            return "下一回合",next_round
        # 桌边标题先到、按钮仍在滑动。安全检查已通过，但仅凭标题不能向商店或下一回合输入。
        return "等待",None
    if page.vine() or _table_controls(page):
        return "牌桌", None
    return "等待", None


def _guide_tail(page):
    """只供已证实关闭本次教学的路径弃帧。永不返回控件，也不向底层牌桌放行。"""
    marks=[t for t in page.labels if "确定" in t.text]
    if (len(marks)!=1 or marks[0].text!="确定" or not marks[0].bounds
            or not inside(marks[0],(909,987,1011,1035)) or vine_ui.guide_topic(page)
            or vine_ui.shop_content(page).safe().has(
                "领取","行程","是否","取消","确认","购买","支付","消耗","提示","重试",
                "登录","补充","放弃","解锁","结算","重新挑战","红藤尽头","警告","错误")):
        return False
    # 残字仍是遮挡，不从 Page 删掉它。只有完整回合背景允许等待下一帧。
    return bool(round_token(page) and (page.vine() or vine_ui.round_banner(page)
                or page.has("胜利奖励") and page.has("秘密线索")))


def _lobby(page, difficulty, *, switched=False,frame=None,chapter=0,observed=None):
    """已明确选择难度时，只点有唯一文字的选项，只有画面能确认选中项才允许开始。"""
    # 五阶首局的说明在发牌后才出现，底层仍可能露出商店或出牌按钮。先处理遮罩，未读齐只等待。
    if topic:=vine_ui.guide_topic(page):
        if not (close:=vine_ui.guide(page,frame)):
            return "等待",None
        return ("包厢说明" if topic=="难度" else vine_ui.GUIDE_STEP),close
    page=vine_ui.banner_labels(page,frame)
    page=vine_ui.shop_labels(page,frame)
    if vine_ui.shop_transition(page):
        return "等待",None
    # 只向这次调用交回本帧的补字页、包厢和结算结果。其他帧和临按看护各自重建。
    if observed is not None:
        observed["page"]=page
    # 实机关卡页必须通过当前角色的三行或八行检测，不能回落到旧版的通用开始按钮。首次挑战只打开难度选择。
    if vine_ui.room_title(page):
        state=vine_ui.room(page,frame)
        if not state or chapter and state.chapter!=chapter:
            # 角色切换时数字与角色名不一定同时出现。沿用入口的短暂轮询，绝不照原位置按开始。
            return "等待",None
        if observed is not None:
            observed["room"]=state
        wanted=vine_ui.wanted_room(difficulty,state)
        if wanted is None:
            raise RuntimeError("当前角色已全部通关，未重开")
        if wanted>state.available:
            raise RuntimeError(f"包厢 {difficulty} 未解锁，未降级或开局")
        if state.progress and state.selected!=wanted:
            raise RuntimeError("该角色已有其他难度的进度，未结束原局")
        if (hint:=vine_ui.instruction(page)):
            return "关卡说明",hint
        if state.selected==wanted:
            return "开始竞秘",state.start
        if switched:
            # 实机点击后旧金框可能仍停留一帧，回到有时限的只读等待，绝不第二次点击。
            raise vine_ui.Moving("难度切换尚未确认，未重复操作")
        return "选择难度",Label("难度"+DIFFICULTIES[wanted-1],*state.row_point(wanted))
    if (frame is not None and (page.has("秘密交易") or vine_ui.lobby_title(page)
            or page.only(("秘密交易",),(105,940,235,1015)))
            and (button:=vine_ui.opponent(vine_ui.lobby_page(page,frame),frame))):
        # 明确角色的大厅切换已由 activities 逐步确认。若旧卡片又出现在列表前，只等新页。
        if chapter:
            return "等待",None
        return "进入难度页",button
    if (step:=vine_ui.teaching_step(page,frame)):
        return step
    kind, button = decision(page,observed=observed)
    # 实机入口只用上面的完整关卡选择或已核实大厅。标题掉字时，旧式三档描述不能代替角色与档位。
    if frame is not None and kind in ("开始竞秘","进入难度页","选择难度"):
        return "等待",None
    if kind != "开始竞秘" or difficulty is None:
        return kind, button
    if difficulty==vine_ui.HIGHEST:
        raise RuntimeError("未读齐当前角色的包厢，不能确认最高已解锁难度，未开局")
    active, options = [], []
    for item in page.labels:
        word = _text(item)
        marked = re.fullmatch(r"(?:当前|已选|已选择|选中)难度:?(I{1,3})", word)
        option = re.fullmatch(r"(?:难度:?)(I{1,3})", word)
        if marked or option:
            if not PAGE_SCORE<item.confidence<=1:
                raise RuntimeError("难度文字置信度不足，未开局")
            if marked:
                active.append(marked[1])
            else:
                options.append((option[1], item))
    # 初次打开且只有一个难度标题时可直接读取。刚切换过的多档页面可能出现文字缺失，
    # 此时哪怕只剩目标一项，仍必须等到明确的选中标记，不能把残留选项当作回执。
    if len(active) > 1 or len(set(k for k, _ in options)) != len(options):
        raise RuntimeError("难度选择不唯一，未开局")
    current = active[0] if active else (options[0][0] if len(options) == 1 and not switched else None)
    if current == difficulty:
        return kind, button
    candidates = [item for value, item in options if value == difficulty]
    if len(options) >= 2 and len(candidates) == 1:
        return "选择难度", candidates[0]
    raise RuntimeError(f"未能核实难度 {difficulty}，未开局")


def status(page):
    """读取回合、双方分数和剩余机会。冲突的同名数据、零回合或非法数字不能作为目标。"""
    def unique(pattern, message):
        """同名数字必须一致，低分或无法核实的字段不能覆盖另一个候选。"""
        values=set()
        readable=set()
        for item in page.labels:
            found=re.fullmatch(pattern,_text(item))
            if found:
                values.add(found.groups())
                if PAGE_SCORE<item.confidence<=1:
                    readable.add(found.groups())
        if len(readable)>1:
            raise table_fields.ConflictingTable(message)
        if not readable or len(values)!=1:
            raise ChangingTable(message)
        return readable.pop()



    current, total = unique(r"回合:?([0-9]{1,2})/([0-9]{1,2})", "未读清回合，未出牌")
    if not 1 <= int(current) <= int(total):
        raise table_fields.ConflictingTable("回合数冲突，未出牌")
    me, target = table_fields.scores(page)
    if target < 100:
        raise ChangingTable("目标分尚未确认，未出牌")
    # 首轮实拍 136/120 达标后，按钮和次数先于奖励横幅淡出。此时只能等结算，
    # 不能按缺失的次数判成卡住。尚未达标时仍需两种次数完整才能继续择牌。
    if me >= target:
        raise table_fields.Settling("已看到分数达标，等待实际结算")
    plays = int(unique(r"出牌(?:次数)?:?([0-7])", "未读清剩余出牌次数，未出牌")[0])
    drops = int(unique(r"弃牌(?:次数)?:?([0-7])", "未读清剩余弃牌次数，未出牌")[0])
    if not plays:
        raise table_fields.Settling("等待本回合结算，未出牌")
    return f"{int(current)}/{int(total)}", me, target, plays, drops


def _matching_plan(page,best,selected,indices,count,*,require_fields=False,verified=False):
    """接手首次要求中央牌型与张数一致。本手已核实时允许提示淡出，实读冲突始终否决。"""
    if not 5<=count<=12 or selected!=set(indices):
        return False
    # 查阅等级或背景“等级”不能占用本手牌型的唯一名额，其他完整牌型仍然否决。
    from modules.vine.strategy.hand_rules import BASE
    names=[t for t in page.labels if inside(t,(823,85,1094,134)) and "级" in t.text
           and _text(t).startswith(tuple(BASE))]
    # 兼容 counters 的双位张数框和原接手区，不把落在取景边沿的完整读数二次截掉。
    counts=[t for t in page.labels if inside(t,(911,983,1011,1028)) and "/" in _text(t)]
    name_ready=bool(len(names)==1 and PAGE_SCORE<names[0].confidence<=1)
    if name_ready and not re.fullmatch(re.escape(best["牌型"])+r"[1-9][0-9]?级",_text(names[0])):
        return False
    # 与上游 check_size 一致。分子是实测牌数，分母是容量，发牌残影仍需复核原牌序和已抬位置。
    size=(re.fullmatch(r"([0-9]{1,2})/([0-9]{1,2})",_text(counts[0]))
          if len(counts)==1 and PAGE_SCORE<counts[0].confidence<=1 else None)
    # 只在本次 play 已核实同一组实牌时允许整栏缺失。重定位仍验原手、抬牌和本帧实际张数。
    if ((not name_ready and (names or not verified))
            or (not size and (counts or not verified))
            or size and not int(size[1])==count<=int(size[2])<=12):
        if require_fields:
            raise ChangingTable("接手牌型、实牌张数或容量未读齐")
        return False
    return True
