"""红藤角色与逐关模式。操作只跨本角色的新关，不包含行程领取或加赛。"""
from modules.recovery import incidents, retrying, clicks
from modules.vine import click_result, reading
import math
import time
import re
import unicodedata

import cv2
from modules.control.vision import vision, position
from modules.vine import geometry
from modules.vine.geometry import inside
from modules.session.navigation import activities
from modules.management.orchestration import feedback
from modules.session.navigation import field
from modules.vine.strategy import vine_ui
from modules.vine.strategy.gambit_rules import DECKS

# 展开页和列表页各有两处编号，只有姓名位置准确时才允许姓名补读。
ROLE_NAMES=tuple((number,deck.role) for number,deck in DECKS.items())
# OCR 接口以大于等于比较，使用紧邻公共页名阈值的更大浮点数。
_WORD_MIN=math.nextafter(vision.PAGE_SCORE,1.)



def room_id(page,frame):
    """兼容单独读取包厢编号。复用列表的局部证据，若姓名或编号冲突则返回未确认。"""
    state=vine_ui.read_rows(frame,None)
    return state.chapter if vine_ui.same_role(page,state) else 0


# 大厅当前角色展开在左，其他三张竖牌的顶部编号与下方通关进度固定相距约 600 像素。
# 1080p 红蔷薇实测，第二张小牌比两侧低 44 像素。只点竖牌中部，不触碰右下的挑战和解锁位置。
COLUMNS=((1252,746),(1475,790),(1699,746))

# 大厅展开位的两个原有编号框。右侧小牌顶部沿用进度锚点的偏移，内圈各收窄约四像素避开牌框。
_LEFT=((127,294,277,424),(144,302,264,418))
# 左侧姓名沿用 _current 的原位范围，两圈稍微外扩，以容纳不同长度的角色名。
_ROLE_BOXES=((239,358,427,417),(248,364,418,412))
_TOP=tuple((x-80,y-600) for x,y in COLUMNS)
_SIDES=tuple((x-w,y-h,x+w,y+h) for x,y in _TOP for w,h in ((41,35),(37,31)))


def _number(text):
    """解析角色号 text，统一全角数字与边线尾点。不是完整 01 至 06 时返回零。"""
    digits=unicodedata.normalize("NFKC",text).strip()
    match=re.fullmatch(r"(0[1-6])[.。]?",digits)
    return int(match[1]) if match else 0


def _progress_text(text):
    """归一全角数字和斜杠，不拼接相邻栏。"""
    return vision.decimal_text(text).replace("／","/")


def _left_anchor(page,frame):
    """当前角色只从展开卡自身取证。未读到编号可跟随本卡唯一姓名，不能借用右侧编号。"""
    names={role for _,role in ROLE_NAMES}
    def markers(source):
        return ([a for a in source.labels if inside(a,_LEFT[0]) and _number(a.text)],
                [a for a in source.labels if inside(a,_ROLE_BOXES[0]) and a.text in names])
    ids,roles=markers(page)
    if not ids or not roles:
        extra,more=markers(geometry.sections(frame,(_LEFT[0],_ROLE_BOXES[0])))
        ids,roles=ids or extra,roles or more
    if len(ids)>1 or len(roles)>1:
        return None,None
    number=geometry.delta(ids[0],202,359) if ids else None
    name=geometry.delta(roles[0],333,388) if roles else None
    return number or name,name or number


def _number_words(frame,boxes,pattern,*,minimum=_WORD_MIN):
    """只向补读器提供字段格式。保留原双框里的编号、进度和锁定条件冲突。"""
    values=vision.words_at(frame,*boxes)
    for i,(text,q) in enumerate(values):
        raw=unicodedata.normalize("NFKC",text)
        complete=re.fullmatch(pattern,raw)
        if complete and q>=minimum:
            continue
        # 数字框只接受同一完整值，或 v3 未读出数字的残笔。不能从目标角色补齐丢失位。
        if not complete and not re.fullmatch(r"[OoIl丨./。]*",raw):
            continue
        word,score=vision.ocr_review.reconsider(frame,boxes[i],(text,q),pattern=pattern,minimum=minimum)
        if minimum<=score<=1 and (not complete or unicodedata.normalize("NFKC",word)==raw):
            values[i]=word,score
    return values


def _read_at(frame,boxes,offset,*,pattern=r"0[1-6][.。]?",names=(),minimum=_WORD_MIN,anchor=None):
    if offset is None or not position.near(*offset,0,0):
        return []
    dx,dy=offset
    shifted=[]
    for box in boxes:
        region=position.shift(box,dx,dy)
        if region is None or anchor is not None and anchor.bounds:
            l,t,r,b=box
            measured=anchor
            if measured is None:
                # 左上角的完整大号编号可以贴近客户区，取景越界时只裁实测同一字行外的空白。
                hits=[a for a in vision.measured_labels(frame,box)
                      if l+dx<=a.x<r+dx and t+dy<=a.y<b+dy
                      and (a.text in names if names else re.fullmatch(pattern,unicodedata.normalize("NFKC",a.text)))]
                measured=hits[0] if len(hits)==1 else None
            region=geometry.read_box((l+dx,t+dy,r+dx,b+dy),measured)
        if not region or region in shifted:
            continue
        shifted.append(region)
    if not shifted:
        return []
    if not names:
        return _number_words(frame,shifted,pattern,minimum=minimum)
    # 姓名只允许在本卡复核，首读已有完整角色名时不能被第二个角色覆盖。
    values=vision.words_at(frame,*shifted)
    for i,first in enumerate(values):
        allowed=(first[0],) if first[0] in names else names
        values[i]=vision.ocr_review.reconsider(frame,shifted[i],first,names=allowed,minimum=minimum)
    return values


def _previous(page,frame):
    """大厅及当前角色已确认。上一位是左栏固定控件，切换后由原流程核对实际展开的编号。"""
    # 1080p 原窗左上标题中心 (159,66)，上一位圆钮中心 (71,531)。装饰箭头会和圆环连在一起。
    title=next((t for t in page.labels if t.bounds and inside(t,(124,45,194,87))
                and (vision.page_word(t.text,t.confidence,vine_ui.NAMES) or t.text in ("7红藤秘奔","7红藤秘弈"))),None)
    if title is None:
        return None
    x,y=title.x-88,title.y+465
    if not (0<x<frame.shape[1] and 0<y<frame.shape[0]):
        x,y=71,531
    return vision.Label("上一个角色",x,y,bounds=(x-18,y-18,x+19,y+19))


def _cards(page,frame):
    """按本帧竖牌编号从左到右配列。搜索带重叠时只接受唯一的有序分配。"""
    from itertools import combinations
    def headings(source):
        return sorted((t for t in source.labels if _number(t.text)
                       and any(position.near(t.x,t.y,x,y) for x,y in _TOP)),key=lambda t:t.x)
    hits=headings(page)
    # 01 展开时实测整页和大框都可能漏掉花体 02、03、04。先用同帧每张竖牌的真实进度
    # 找顶部编号，不从目标角色、列次或相邻编号猜。多种列分配都成立时不使用该组证据。
    anchored={}
    if len(hits)<3:
        marks=sorted((t for t in page.labels if re.fullmatch(r"[0-3]/3",_progress_text(t.text))
                      and any(position.near(t.x,t.y,x,y) for x,y in COLUMNS)),key=lambda t:t.x)
        layouts=[ids for ids in combinations(range(3),len(marks))
                 if all(position.near(t.x,t.y,*COLUMNS[i]) for i,t in zip(ids,marks))]
        if marks and len(layouts)==1:
            for i,mark in zip(layouts[0],marks):
                shift=geometry.delta(mark,*COLUMNS[i])
                pair=_read_at(frame,_SIDES[2*i:2*i+2],shift)
                # 进度只给读号方向。裁剪不全时交独立检测，不把预设取样框心登记成实测标题。
                sample=position.shift(_SIDES[2*i],*shift) if shift is not None else None
                if len(pair)!=2 or sample is None:
                    continue
                values={_number(text) for text,q in pair if q>=.54 and _number(text)}
                if len(values)>1:
                    return {}
                if not values:
                    continue
                number=values.pop()
                prior=[t for t in hits if abs(t.x+80-mark.x)<=55 and abs(t.y+600-mark.y)<=48]
                if prior:
                    if len(prior)>1 or _number(prior[0].text)!=number:
                        return {}
                    continue
                score=max(q for text,q in pair if _number(text)==number)
                tag=vision.Label(f"{number:02d}",mark.x-80,mark.y-600,score,
                                 sample=sample)
                anchored[tag]=(i,pair)
                hits.append(tag)
            hits.sort(key=lambda t:t.x)
    if len(hits)<3:
        for t in headings(geometry.sections(frame,(_SIDES[0],_SIDES[2],_SIDES[4]))):
            if not any(t.same_detection(a) or a.same_detection(t) for a in hits):
                hits.append(t)
        hits.sort(key=lambda t:t.x)
    options=[choice for choice in combinations(range(3),len(hits))
             if all(position.near(t.x,t.y,*_TOP[i]) and (t not in anchored or anchored[t][0]==i)
                    for t,i in zip(hits,choice))]
    if len(options)!=1 or len({_number(t.text) for t in hits})!=len(hits):
        return {}
    result={}
    for t,i in zip(hits,options[0]):
        shift=geometry.delta(t,*_TOP[i])
        pair=anchored[t][1] if t in anchored else _read_at(frame,_SIDES[2*i:2*i+2],shift,anchor=t)
        if len(pair)!=2 and not (len(pair)==1 and t.bounds and vision.PAGE_SCORE<t.confidence<=1):
            continue
        number=_number(t.text)
        if any(q>=.54 and _number(w) not in (0,number) for w,q in pair):
            return {}
        if not any(q>=.54 and _number(w)==number for w,q in pair):
            continue
        result[i]=(t,pair,(t.x+80,t.y+600))
    return result


def _current(page,words):
    """合并 page 中原位姓名、编号及两个左框 words。返回可信角色号、缺字零或读数冲突负一。"""
    ids={key for key,name in ROLE_NAMES if any(a.text==name and a.confidence>=.55
         and inside(a,(248,365,417,411)) for a in page.labels)}
    ids.update(_number(a.text) for a in page.labels if a.confidence>=.55 and inside(a,(144,302,264,418)))
    # 清晰框沿用 0.54。阿芙花瓣遮挡时，两个不同框曾同读到约 0.36，低分必须双框一致。
    values=[(_number(t),q) for t,q in words]
    ids.update(n for n,q in values if q>=.54)
    if len(values)==2 and values[0][0]==values[1][0] and min(q for _,q in values)>=.35:
        ids.add(values[0][0])
    ids.discard(0)
    if len(ids)>1:
        return -1
    return next(iter(ids),0)


def _expanded(page,frame,left,*,anchor=None):
    """合并左侧编号和姓名。缺字只在原位置补读两圈，冲突返回负一，不能用想去的角色填空。"""
    direct=_current(page,left)
    if direct<0:
        return -1
    if direct and any(t.text==DECKS[direct].role and vision.PAGE_SCORE<t.confidence<=1 and
                      inside(t,(248,365,417,411)) for t in page.labels):
        return direct
    names={name:key for key,name in ROLE_NAMES}
    pair=_read_at(frame,_ROLE_BOXES,anchor,names=tuple(names))
    hits=[names[t] for t,q in pair if vision.PAGE_SCORE<q<=1 and t in names]
    # 单圈姓名只作否决证据。已有完整读数、不同裁剪间任何冲突都要等新帧。
    if len(set(hits))>1 or direct and any(key!=direct for key in hits):
        return -1
    if not direct and len(hits)==1 and hits[0]!=2:
        # 只有一圈清楚时不能据此切换，更不能在实际姓名为别的角色时借邻牌进入阿芙列表。
        return -1
    if direct or len(hits)!=2:
        return direct
    if any(q>=.35 and _number(t) not in (0,hits[0]) for t,q in left):
        return -1
    return hits[0]


def _afu_columns(page,frame,*,cards=None):
    """三张小牌均须有独立的编号证据。只证明原大厅展开状态，不签发挑战、解锁或开局。"""
    if cards is None:
        cards=_cards(page,frame)
    if len(cards)!=3:
        return False
    for i,(label,pair,_) in cards.items():
        if _number(label.text)!=i+3:
            return False
        # 用实际进度锚点派生的标签复用了局部编号的置信度，不能将它当成又一次识别。
        # 三张不同卡片都要有清楚且不冲突的独立编号，才能共同补足左侧缺字。
        heading=label.bounds is not None and vision.PAGE_SCORE<label.confidence<=1
        if not heading and not any(vision.PAGE_SCORE<q<=1 and _number(t)==i+3 for t,q in pair):
            return False
    return True


def _cleared(page,total):
    """大厅进度只作本卡佐证。实测完整文字可直接用，漏字时仍走原页面局部检测。"""
    area=(1586,970,1773,1020)
    names=tuple(f"已通关{n}/{total}" for n in range(total+1))
    hits=[a for a in page.labels if a.text in names and inside(a,area)]
    if len(hits)>1:
        return None
    if hits and hits[0].bounds and vision.PAGE_SCORE<hits[0].confidence<=1:
        return hits[0]
    return page.only(names,area)


def _active_card(page,frame):
    """本帧姓名与关数已能确定当前展开卡时，保留所有冲突校验，不再重复检测左侧整个区域。"""
    current=_current(page,())
    if current>0:
        name=DECKS[current].role
        total=8 if current==1 else 3
        status=_cleared(page,total)
        named=any(t.text==name and t.confidence>=(.55 if current==1 else _WORD_MIN)
                  and inside(t,(248,365,417,411)) for t in page.labels)
        if status and named:
            return current,()
    offsets=_left_anchor(page,frame)
    words=_read_at(frame,_LEFT,offsets[0])
    return _expanded(page,frame,words,anchor=offsets[1]),words


def lobby_role(page,frame,wanted):
    """仅在挑战入口已完整核实后调用。按 page、frame 和期望角色 wanted 返回大厅编号及是否借助邻牌。"""
    current,left=_active_card(page,frame)
    three=_cleared(page,3)
    eight=_cleared(page,8)
    # 大号字、姓名或关数相互矛盾，整帧作废。首组八关，其他角色三关，三关本身不能证明是阿芙。
    if current<0 or (current==1 and three) or (current>1 and eight):
        return 0,False
    if current:
        return current,False
    # 在展开卡缺字时，右三列和列表都证实了原角色。只允许进入 02 列表复查
    # 或选中本帧可独立确认的后续小牌，进入新列表前仍须另读展开结果和列表编号。
    if wanted in DECKS and wanted>=2 and _confirmed_afu(page,frame,left):
        return 2,True
    return 0,False


def _confirmed_afu(page,frame,left,*,cards=None):
    """左侧没有冲突、当前三关挑战明确且小牌逐列为 03、04、05 才能补足原角色。"""
    if (page.has("进行中","进入红藤","知名度","解锁")
            or not _cleared(page,3)
            or _cleared(page,8)
            or any(q>=.35 and _number(t) not in (0,2) for t,q in left)):
        return False
    return _afu_columns(page,frame,cards=cards)


def column_step(current,target):
    """仅支持从 02 展开页切向当前可见的三张小牌，目标锁和进度还须独立核验。"""
    return current==2 and target in (3,4,5)


def unfolding(frame,target):
    """动画只重读展开卡和相邻三列，不能据此点击。"""
    page=geometry.sections(frame,(_LEFT[0],_ROLE_BOXES[0]))
    words=_read_at(frame,_LEFT,_left_anchor(page,frame)[0])
    return any(_number(t)==target and q>=.35 for t,q in words) or target==2 and _afu_columns(page,frame)


class LockedRole(RuntimeError):
    """仅代表实读到目标卡下方的锁。未得到条件时不能猜测可解锁或可购买。"""


def requirement(page,frame):
    """识别展开角色的锁定条件。返回实读编号与知名度要求，不把漫游等级当成账号知名度。"""
    if (not vine_ui.lobby_titles(page,frame)
            or page.has("挑战","是否","取消","支付","使用道具") or page.blocking_notice()):
        return None
    # 劳伦实机右下条件中心在 1678,950。动效有时把左框识别成【，仅去掉这一处边框。
    values=[t.text for t in page.labels if inside(t,(1540,923,1796,978)) and t.confidence>=.58]
    condition=r"知名度([0-9]{1,2})级且通关红蔷薇难度[VⅤ]"
    matched={int(m[1]) for raw in values if (m:=re.fullmatch(condition,raw.strip(" 【")))}
    if not matched:
        local=geometry.sections(frame,((1515,925,1839,973),))
        marks=[a for a in local.labels if "知名度" in a.text]
        if len(marks)!=1:
            return None
        words=_read_at(frame,((1523,933,1835,967),(1515,925,1839,973)),geometry.delta(marks[0],1678,950),
                       pattern="【?"+condition,minimum=_WORD_MIN,anchor=marks[0])
        matched={int(m[1]) for raw,q in (words or ()) if vision.PAGE_SCORE<q<=1 and (m:=re.fullmatch(condition,raw.strip(" 【")))}
    if len(matched)!=1:
        return None
    # 锁定页只认原位编号和姓名，不能通过邻牌反推解锁情况。
    offsets=_left_anchor(page,frame)
    number=_expanded(page.safe(),frame,_read_at(frame,_LEFT,offsets[0]),anchor=offsets[1])
    if number not in (3,4,5,6):
        return None
    return number,matched.pop()


def lock_text(number,rank):
    """从已实际展开的卡片生成可展示说明，不填写账户的当前等级。"""
    return f"{number:02d} {DECKS[number].role} · 需要知名度 {rank} 级且通关红蔷薇 V，未开局"


def _progress_marks(page,cards,index):
    """从实际小牌的整列取进度。先按 ±150 搜索，重叠区按各列实测中心归属，不借邻牌。"""
    x,y=cards[index][2]
    candidates=[]
    for mark in page.labels:
        if not (re.fullmatch(r"[0-3]/3",_progress_text(mark.text)) and position.near(mark.x,mark.y,*COLUMNS[index])
                and mark.bounds and mark.confidence>=.5):
            continue
        # 整列共同移动，先比较实际卡位，再核对最新进度。距离相等的文字不归给任一列。
        if any(j!=index and abs(mark.x-other[2][0])<=abs(mark.x-x) for j,other in cards.items()):
            continue
        # 缺邻列编号时，若进度也可能属于另一列，则交由本卡原位补读和金锁核实。
        if any(j not in cards and position.near(mark.x,mark.y,*col)
               and abs(mark.x-col[0])<=abs(mark.x-x) for j,col in enumerate(COLUMNS)):
            continue
        candidates.append(mark)
    return candidates


def _gold_lock(frame,cards,index):
    """进度和原位锁均缺失时，在本列的完整偏移区寻找独立金锁。只供预览与否决，绝不授权挑战。"""
    if frame is None or frame.shape!=(position.HEIGHT,position.WIDTH,3):
        return None
    cx,cy=COLUMNS[index]
    l,t,r,b=position.expand((cx-29,cy-21,cx+29,cy+21))
    h,s,v=cv2.split(cv2.cvtColor(frame[t:b,l:r],cv2.COLOR_BGR2HSV))
    gold=(v>148)&(s>30)&(s<170)&(h>10)&(h<41)
    integral=cv2.integral(gold.astype("uint8"))
    span=2*position.RADIUS+1
    def area(x0,y0,x1,y1):
        return (integral[y0:y0+span,x0:x0+span]-integral[y1:y1+span,x0:x0+span]
                -integral[y0:y0+span,x1:x1+span]+integral[y1:y1+span,x1:x1+span])
    # 三列的 58×42 取景和四角均在客户区内，中心区随整个候选移动，沿用同一锁形证据。
    total=area(0,0,58,42)
    core=area(19,16,39,33)
    # 扩区还包括大面积的金色卡面。锁芯的着色密度应明显高于外围，均匀底色不算锁。
    mask=(total>345)&(core>150)&(core*(58*42-20*17)>2*(total-core)*20*17)
    found=[]
    base_x,base_y=cards[index][2]
    for dx,dy in geometry.offsets(mask,core*2+total):
        x,y=cx+dx,cy+dy
        # 只接受落在实际卡宽内且相对上下锚点有共同安全内区的候选。跨列重叠不按最近锁猜。
        if abs(x-base_x)>=90 or abs(y-base_y)>=180:
            continue
        if any(j!=index and (abs(x-cards[j][2][0])<90 if j in cards
                             else position.near(x,y,*col)) for j,col in enumerate(COLUMNS)):
            continue
        found.append((x,y))
    return found[0] if len(found)==1 else None


def _chapter_step(page,frame,wanted,*,inspect=False):
    """读取已展开编号、单步目标位置和实际要展开的编号。只走向目标，不触发角色解锁。"""
    if (wanted not in DECKS or not vine_ui.lobby_titles(page,frame) or page.blocking_notice()
            or page.safe().has("确认","放弃","充值","是否","消耗","取消","退出")):
        return None
    number,left=_active_card(page,frame)
    if number<0:
        return None
    # 展开卡本人、向左切换均不依赖右侧三列的进度和锁位。
    if number==wanted:
        return number,None,number
    if wanted<number:
        arrow=_previous(page,frame)
        return (number,arrow,number-1) if arrow else None
    if not number and (wanted<=2 or not vine_ui.opponent(page,frame)):
        return None
    cards=_cards(page,frame)
    if not number:
        if not _confirmed_afu(page,frame,left,cards=cards):
            return None
        number=2
    ids=[_number(cards[i][0].text) if i in cards else 0 for i in range(3)]
    # 01 页面只能看到后面三张竖牌。远处目标先经过一个更近的、确有通关进度的角色。
    # 只走当前编号与目标之间的可见项，下一步必须读回那一张展开后的编号。
    candidates=sorted({i for i in ids if number<i<=wanted},reverse=True)
    intermediate=None
    for target in candidates:
        if ids.count(target)!=1:
            continue
        index=ids.index(target)
        visible=_progress_marks(page,cards,index)
        if not visible:
            # 整页漏读时在进度栏自己的完整偏移范围重新检测。不能把花体编号的位移强加给下方文字。
            px,py=COLUMNS[index]
            local=geometry.sections(frame,((px-44,py-24,px+44,py+24),))
            visible=_progress_marks(local,cards,index)
        if len(visible)>1:
            return None
        x,y=(visible[0].x,visible[0].y) if visible else cards[index][2]
        # 进度只能证实这一列，不能把另一张竖牌边上的进度用作本列中点。
        # 两个锚点各自的 90 像素内区须相交，临按只用交集。
        center,base_y=cards[index][2]
        l,r=max(x,center)-45,min(x,center)+45
        top,bottom=max(y,base_y)-390,min(y,base_y)-210
        if l>=r or top>=bottom or not position.shift((x-39,y-21,x+39,y+21),0,0):
            return None
        middle,cy=(l+r)//2,(top+bottom)//2
        # 锁位中央实拍约 530 个金色像素，未锁的 0/3 约 153。中间的锁可以略过，目标锁不点。
        h,s,v=cv2.split(cv2.cvtColor(frame[y-21:y+21,x-29:x+29],cv2.COLOR_BGR2HSV))
        gold=(v>148)&(s>30)&(s<170)&(h>10)&(h<41)
        locked=gold.sum()>345 and gold[16:33,19:39].sum()>150
        progress,confidence="",0
        if not locked:
            readings=_number_words(frame,((x-39,y-21,x+39,y+21),),r"[0-3]/3",minimum=.58)
            progress,confidence=readings[0] if len(readings)==1 else ("",0)
            if not visible and not re.fullmatch(r"[0-3]/3",_progress_text(progress)):
                lock=_gold_lock(frame,cards,index)
                if lock:
                    lx,ly=lock
                    l,r=max(lx,center)-45,min(lx,center)+45
                    top,bottom=max(ly,base_y)-390,min(ly,base_y)-210
                    middle,cy=(l+r)//2,(top+bottom)//2
                    locked=True
        # 两个号码读区靠拢时，只可按到本张约 180 像素宽卡片的独占部分。
        if any(j!=index and abs(other[2][0]-middle)<90 for j,other in cards.items()):
            return None
        if locked:
            if target==wanted:
                # 独立预览仅展开竖牌中央查看条件，绝不点击锁、右下解锁、兑换或挑战按钮。
                if inspect:
                    return number,vision.Label("查看条件",middle,cy,bounds=(l,top,r,bottom)),target
                raise LockedRole(f"红藤角色 {wanted:02d} 尚未解锁，未点击或购买")
            if inspect and intermediate is None and wanted not in ids:
                # 预览更远的角色且中段都显示锁时，只查看牌面。仍需两帧核实实际条件才能向后移动。
                intermediate=number,vision.Label("查看条件",middle,cy,bounds=(l,top,r,bottom)),target
            continue
        # 进度随竖卡浮动，原小框漏读时按本列唯一的实测文字居中复核。目标编号和金锁仍独立核验。
        progress=_progress_text(progress)
        if visible and re.fullmatch(r"[0-3]/3",progress) and _progress_text(visible[0].text)!=progress:
            return None
        if visible and (confidence<.58 or not re.fullmatch(r"[0-3]/3",progress.strip())):
            mark=visible[0]
            checks=_number_words(frame,((mark.x-39,mark.y-21,mark.x+39,mark.y+21),
                                        (mark.x-44,mark.y-24,mark.x+44,mark.y+24)),r"[0-3]/3")
            if len(checks)==2 and all(_progress_text(t)==_progress_text(mark.text) and vision.PAGE_SCORE<q<=1 for t,q in checks):
                progress,confidence=_progress_text(checks[0][0]),checks[0][1]
        if confidence>=.58 and re.fullmatch(r"[0-3]/3",progress.strip()):
            # 实拍卡宽约 180，高度超过 600。只用随卡移动的中部内区核实临按，避免要求同一像素。
            return number,vision.Label(f"角色{target:02d}",middle,cy,bounds=(l,top,r,bottom)),target
        if target==wanted:
            return None
    return intermediate


def next_card(page,frame,wanted,*,inspect=False):
    """在原页 page 与帧 frame 选择通往 wanted 的下一张卡。inspect 仅供查看锁定条件，返回单步或空。"""
    return _chapter_step(vine_ui.lobby_page(page,frame),frame,wanted,inspect=inspect)


def send_lobby(ctx,current,target,button):
    """返回导航结果及本次目标的原帧读数。只有公共核销成功后，调用方才可把它当作首帧。"""
    arrival=None
    def inspect(frame):
        try:
            return destination(frame)
        except (vine_ui.Moving,vision.TimedOverlay) as exc:
            incidents.signal(ctx,"read",frame=frame,error=exc,expected="关卡列表")
            return None

    def destination(frame):
        nonlocal arrival
        arrival=None
        page=vision.recognized(frame).safe()
        # 本次同角色挑战已发。先验明难度专页和唯一关闭控件，不能让通用弹窗抢先否决它。
        if current==target and vine_ui.guide_topic(page)=="难度":
            if vine_ui.guide(page,frame):
                return True
            if not page.blocking_notice():
                return None
        if page.blocking_notice():
            raise RuntimeError("红藤角色导航出现未确认提示")
        if vine_ui.room_title(page):
            room=vine_ui.room(page,frame)
            if room and (current!=target or room.chapter!=target):
                raise RuntimeError("红藤挑战到达了其他角色的关卡列表")
            if room and not room.progress:
                arrival=frame,room
            return True if room else None
        page=vine_ui.lobby_page(page,frame)
        if not vine_ui.lobby_titles(page,frame):
            return None
        view=activities._view("vine",page,frame,chapter=target)
        if not view:
            return None
        if current!=target and view.selected==target:
            # 锁定、邻牌推认等特殊情形仍由大厅重新观察。
            if view.tag=="牌组挑战" and not view.by_columns:
                arrival=frame,view
            # 只有 02 可凭完整邻卡和关数确认展开。其他角色另读自身信息。
            return True if not view.by_columns or target==2 and view.tag=="牌组挑战" else None
        if view.selected!=current or view.by_columns and current!=target and not column_step(current,target):
            return None
        if current==target:
            return view.button if view.tag=="牌组挑战" else None
        step=next_card(page,frame,target,inspect=ctx.task_id=="vine_preview")
        if step and step[0]==current and step[2]==target:
            return step[1]
        return None

    ctx.phase="vine_chapter" if current!=target else "vine_intro"
    def send(frame,control):
        return _send_verified(ctx,current,target,control)
    sent=click_result.ordinary(ctx,button,"select" if current!=target else "open",inspect,send)
    return sent,arrival if sent else None


def _send_verified(ctx,current,target,button):
    """用 ctx 发送一次大厅导航。绑定原角色 current、实际目标 target 与按钮 button，返回是否已发送。"""
    # 仅在公共层批准后重新进入；厅内仍重新检查角色、任务、阶段和按钮。
    ctx.phase="vine_chapter" if current!=target else "vine_intro"
    from modules.control import screen_guard
    before=ctx.delivered
    bound=reading.scope(ctx)
    ctx.vine_lobby_order=(current,target,button)
    try:
        ctx.check()
        click_result.once(ctx,button.x,button.y)
    except screen_guard.NavChanged as exc:
        if ctx.delivered!=before or not click_result.unsent(ctx,bound):
            clicks.failed(ctx,"motion",error=exc,pending=True)
            raise
        incidents.signal(ctx,"motion",error=exc,action="切换角色",level=target)
        feedback.detail(ctx,"vl_retry")
        return False
    finally:
        ctx.vine_lobby_order=None
    if current!=target:
        feedback.detail(ctx,"vl_switch")
        ctx.log(f"红藤角色 · 已点 {current:02d} → {target:02d}，核对展开结果")
    else:
        feedback.detail(ctx,"vl_enter")
    return True


def _result_target(ctx,page,name,frame):
    """败局左侧退出按本帧三按钮顺序定位，输入仍交公共退出看护临按复查。"""
    if name=="vine_leave_offer":
        from modules.vine import vine_reward
        page.check_update()
        return vine_reward.leave_offer(page,frame)
    if name=="vine_exit":
        from modules.vine import vine_reward
        # 选下一页时阶段仍可能是“跳过”。只读识别免费首通展示，真正出证始终由 exit_for 复核。
        return (vine_reward.exit_for(ctx,page,frame) if ctx.phase=="vine_exit"
                else vine_reward.free_exit(ctx,page,frame))
    return field.target(page,name,frame,ctx=ctx)


def _destination(ctx,page,frame):
    """只认可空闲的本角色列表或完整大厅。过场残留的进行中列表不是退出回执。"""
    # opponent 自行核实交易标题、通关行及挑战入口，局部补字后不再另卡一次原文。
    if vine_ui.opponent(page,frame):
        return "lobby"
    if vine_ui.room_title(page):
        room=vine_ui.room(page,frame)
        chapter=vars(ctx).get("vine_chapter_id")
        if room and not room.progress and (not chapter or room.chapter==chapter):
            return "room"
    return None


def _matches(ctx,page,frame,used,allowed):
    # 仅向前查找或核实本次未变的原页。胜负统计共用“继续”，必须先对照本局胜负。
    first=max((allowed.index(stage)+1 for stage in used),default=0)
    if "vine_report" in allowed[first:] and (chart:=vine_ui.chart_navigation(page)):
        expected="竞秘成功" if "vine_skip" in allowed else "竞秘失败"
        if chart[0]!=expected:
            incidents.signal(ctx,"wrong_view",frame=frame,expected="结算")
            raise RuntimeError("本局统计胜负不符，保留当前页")
        return [("vine_report",chart[1])]
    return [(name,button) for name in allowed[first:]
            if name!="vine_report" and (button:=_result_target(ctx,page,name,frame))]


def _result_view(frame):
    """只在已进入结算链时等待合法桌边残影。丢弃整帧，不能借它签发退出或领取。"""
    page=vision.recognized(frame)
    page.check_update()
    if page.blocking_notice():
        raise RuntimeError("竞秘结算出现未确认的弹窗")
    if page.has("购买") and vine_ui.table_view(page) is None:
        return None
    plain=page.safe()
    if plain.has("竞秘成功","竞秘失败","点击空白处继续"):
        return plain
    return vine_ui.lobby_page(plain,frame)


def _next(ctx,used,allowed,timeout,*,initial=None):
    """等待已结算的真实页面，返回动作名或大厅。只读动画帧，不复用旧的按钮坐标。"""
    began=time.monotonic()
    step=reading.Step(ctx,until=began+timeout,pending=bool(used))
    for frame in step.watch(initial=initial):
        if frame is None:
            continue
        try:
            page=_result_view(frame)
            if page is None:
                continue
            if destination:=_destination(ctx,page,frame):
                if step.check() and frame is ctx._frame:
                    return destination,None
                continue
            matches=_matches(ctx,page,frame,used,allowed)
        except (vine_ui.Moving,vision.TimedOverlay) as exc:
            incidents.signal(ctx,"unstable",frame=frame,error=exc,expected="结算")
            continue
        except RuntimeError as exc:
            incidents.signal(ctx,"blocked",frame=frame,error=exc,expected="结算")
            raise
        if len(matches)>1:
            incidents.signal(ctx,"unstable",frame=frame,expected="结算",pending=bool(used))
            continue
        if matches and step.check() and frame is ctx._frame:
            return matches[0]
    if used:
        clicks.failed(ctx,"timeout",expected="结算")
    incidents.signal(ctx,"timeout",frame=step.frame,expected="结算",elapsed_ms=int((time.monotonic()-began)*1000))
    raise RuntimeError("未看到下一步的结算选项或角色页，保留当前画面")


def _transition(ctx,name,button,used,allowed):
    """同一结算步骤的原控件持续未变时申请一次公共补点。任何后继页、其他选项或遮挡均不沿用。"""
    def inspect(frame):
        try:
            page=_result_view(frame)
            if page is None:
                return None
            if _destination(ctx,page,frame):
                return True
            matches=_matches(ctx,page,frame,used,allowed)
        except (vine_ui.Moving,vision.TimedOverlay) as exc:
            incidents.signal(ctx,"unstable",frame=frame,error=exc,expected="结算")
            return None
        if len(matches)!=1:
            return None
        stage,control=matches[0]
        if stage==name:
            return control
        return True if allowed.index(stage)>allowed.index(name) else None

    return click_result.go_back(ctx,button,inspect,kind="exit" if name=="vine_exit" else "next")


def conclude(ctx,*,won=True,initial=None):
    """按实际分叉、统计、报价、首通展示顺序回到列表。每页各执行一次，绝不使用行程。"""
    # 普通局会缺少加赛分叉，败局仅允许关闭统计并退出报价，不自动重新挑战。
    allowed=(("vine_finish","vine_report","vine_skip","vine_exit") if won else
             ("vine_report","vine_leave_offer"))
    labels={"vine_finish":"结算常规回合","vine_report":"查看本局结果","vine_skip":"跳过额外行程奖励",
            "vine_exit":"离开结算展示","vine_leave_offer":"退出本局报价"}
    used=set()
    changes=0
    for _ in range(len(allowed)+1+retrying.MAX_RETRIES):
        name,button=_next(ctx,used,allowed,30,initial=initial)
        initial=None
        if name in ("lobby","room"):
            return name
        source=ctx._frame
        ctx.check()
        ctx.phase=name
        # 未发重定位可以更新落点，不能把另一间包厢的同名统计作为第一次看到的结果。
        ready=source is not None and source is ctx._frame and ctx.frame_epoch==ctx.focus_epoch
        if not ready:
            clicks.failed(ctx,"motion",expected="结算",attempt=changes+1)
        if not ready or not _transition(ctx,name,button,used,allowed):
            changes+=1
            if not retrying.wait_retry(ctx,changes,deadline=reading.deadline(ctx),report=False):
                raise RuntimeError("竞秘结算多次变化，未继续切换角色或领取")
            continue
        used.add(name)
        # 后继刚由 go_back 核实。沿用该帧整页再按新阶段筛选，不继承旧动作或坐标。
        if ctx.frame_epoch==ctx.focus_epoch:
            initial=ctx._frame
        ctx.log("红藤结算 · "+labels[name])
    clicks.failed(ctx,"wrong_view",expected="关卡列表")
    incidents.signal(ctx,"wrong_view",expected="关卡列表")
    raise RuntimeError("本局结算未返回角色页，未再开局")


def _settled_room(ctx,room,frame,chapter,total,expected):
    """结算后绿勾仍是上一档时，只补读原列表。不能重新进大厅、点挑战或开局。"""
    def same_list(item):
        return item.chapter==chapter and item.total==total and not item.progress

    if same_list(room) and room.cleared==expected:
        return room
    stale=same_list(room) and room.cleared==expected-1
    incidents.signal(ctx,"same_page" if stale else "wrong_view",frame=frame,
                     expected="关卡列表",level=expected,same_page=stale)
    if stale:
        step=reading.Step(ctx)
        prior=None
        for second,image in step.pairs(initial=frame):
            if not second:
                prior=None
            if image is frame:
                step.incomplete()
                continue
            page=vision.recognized(image).safe()
            if page.blocking_notice():
                incidents.signal(ctx,"blocked",frame=image,expected="关卡列表")
                break
            view=activities._view("vine",page,image,chapter=chapter) if vine_ui.room_title(page) else None
            if not view or not view.room or view.button:
                step.incomplete()
                continue
            current=view.room
            if not same_list(current) or current.cleared not in (expected-1,expected):
                incidents.signal(ctx,"wrong_view",frame=image,expected="关卡列表")
                break
            if current.cleared!=expected:
                step.incomplete()
                continue
            if second and view.same(prior) and step.check() and image is ctx._frame:
                return current
            prior=view
    raise RuntimeError("结算后未核实本角色关卡进度，保留当前列表，不重复挑战")


def progress(ctx,view,settings):
    """从已选择角色的列表开始，依绿勾前进，保留旧局或续打旧局，不重复挑战已通关的档。"""
    from modules.vine import vine
    room=view.room
    chapter=vars(ctx).get("vine_chapter_id",0)
    start=room.cleared
    total=room.total
    label=vine_ui.CHAPTERS[chapter]
    # 最多执行该角色的剩余关数。每次下一关必须由游戏中的实际绿勾证明，不能用估分判断。
    for expected in range(start+1,total+1):
        ctx.check()
        name=vine_ui.DIFFICULTIES[expected-1]
        if room.progress and room.selected!=expected:
            ctx._menu_preserved="竞秘另有进行中的难度"
            return f"{label} · 有其他难度正在进行，已保留原局"
        if expected>room.available:
            return f"{label} · 已通过 {room.cleared}/{total}，下一档尚未开放"
        ctx.log(f"红藤推关 · {label} · 包厢 {name} · 第 {expected}/{total} 关")
        outcome=vine.run(ctx,difficulty=name,build_deck=settings.build_deck)
        ctx.vine_focus=None
        ctx.log("红藤推关 · "+outcome)
        if not outcome.startswith("竞秘成功"):
            # 失败不主动重开，更不能把结算当成已经通关。
            lost=outcome.startswith("竞秘失败")
            ctx._menu_preserved=("竞秘推关本局失败，未领取行程奖励，未返回空闲列表" if lost
                                 else "竞秘推关未确认回到可退出的空闲列表")
            return f"{label} · 已通过 {expected-1}/{total} · {outcome}"
        conclude(ctx)
        # 首通的展示动画可能回到角色大厅，也可能直接停在包厢列表。
        view,frame=activities.prepare(ctx,"vine",chapter=chapter)
        room=_settled_room(ctx,view.room,frame,chapter or room.chapter,total,expected)
        ctx.log(f"红藤推关 · {label} · 已通关 {expected}/{total}")
    return f"{label} · 已通关 {total}/{total} · 本次新增 {total-start} 关，未消费行程"
