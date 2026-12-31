"""咖啡工坊的营业结果和退出。只在当前游戏窗口读取结算，不从历史截图决定交易。"""
from __future__ import annotations
from modules.recovery import clicks, incidents, retrying
from modules.coffee.coffee_clicks import Press, ReadChecks, confirm_press, send, send_payment, sync_round, same_window
from dataclasses import dataclass
import time

from modules.control.vision import position,vision
from modules.coffee import coffee_locate as locate, coffee_station as station


# 国服 1920×1080 结算页的余额比列表向右多约 114 像素。两个略有差别的裁框必须一致。
WALLET=((1741,40,1837,84),(1740,43,1838,80))
LEAVE=(706,990)


@locate.memo_frame
def _ticket_balance(frame):
    """同一不可写帧只定位一次票根和余额。整页的冲突否决在 balance 内随当下证据重核。"""
    import cv2
    from modules.coffee import coffee_modes
    icons=coffee_modes._icons(cv2.cvtColor(frame,cv2.COLOR_BGR2GRAY),settlement=True)
    if len(icons)>1:
        return True,None
    return coffee_modes._ticket_value(frame,*icons[0]) if icons else (False,None)


def balance(frame):
    """余额须有唯一实测完整行和两份同帧笔画证据，缺百位或分母冲突时拒绝核账。"""
    import re
    if frame is None:
        return None
    anchored,value=_ticket_balance(frame)
    if anchored and value is None:
        return None
    pattern=r"[0-9]+/[0-9]+"
    # 有票根和加号时已独立检查整行，仍须否决本帧已有整页上的另一份完整读数。
    page=vision.frame_page(frame) if anchored else vision.recognized(frame)
    seen=[raw for t in (page.labels if page else ())
          if position.inside(t.x,t.y,(1736,38,1841,85)) and t.confidence>=.71
          and re.fullmatch(pattern,(raw:=vision._field_text(t.text.replace("／","/"),pattern,True)))]
    if len(seen)>1:
        return None
    if not anchored:
        value=_wallet(frame)
    return value if value is not None and (not seen or seen[0]==f"{value}/300") else None


@locate.memo_frame
def _wallet(frame):
    """从真实字框定位一至三位余额。票根右移不能让同样被裁短的两框自行作证。"""
    text=vision.local_value(frame,(*WALLET,(1736,40,1841,81),(1739,44,1841,78)),
                            r"[0-9]+[/／][0-9]+",min_score=.71,require_bounds=True,meter_icon=True)
    if not text:
        return None
    number,limit=text.replace("／","/").split("/")
    if limit!="300" or len(number)>3 or str(int(number))!=number or int(number)>300:
        return None
    return int(number)


def _question(frame,*,shop=False):
    """两种结束经营问句不能互换。分别跟随四项实测原文重读，不能拿裁框中心授权。"""
    from dataclasses import replace
    boxes=((884,393,1034,443),(767,504,1158,557),(751,617,825,664),(1097,615,1164,665))
    expected=("结束经营","是否退出咖啡工坊？" if shop else "是否结束当前的日常营业关卡？",
              "返回" if shop else "取消","退出" if shop else "确认")
    page=vision.recognized(frame).check_update()
    if shop:
        # 峰值列表返回时第一帧还可能留有说明长句，下一帧已到柜台。没有问句或按钮时不申请点击。
        if not page.has("结束经营","是否退出咖啡工坊","返回","退出"):
            return None
        from modules.coffee.coffee_menu import menu_page
        page=menu_page(page,frame)
    page.safe()
    if page.has("消耗","支付","补充","购买","放弃","领取","登录","验证","重置","重新","是否退出咖啡工坊" if not shop
                else "是否结束当前"):
        return None
    # 标题只是版面线索。真正结束营业的问题正文与离店不同，仍须专属整句和原按钮。
    minimum=(locate.PAGE_MIN,locate.PAGE_MIN,.51,.51) if shop else (locate.PAGE_MIN,.68,.49,.49)
    hits=[]
    shifted=[]
    for word,box in zip(expected,boxes):
        labels=[t for t in page.labels if t.text.replace("?","？")==word]
        if len(labels)>1:
            return None
        names=(word,word.replace("？","?"))
        if labels:
            label=labels[0]
        elif word=="结束经营" or shop:
            label=locate.local_text(frame,names,box,similar=False)
        else:
            label=vision.local_label(frame,names,box)
        if not label or not label.bounds or label.sample:
            return None
        x,y,r,b=box
        move=locate.offset(label,(x+r)//2,(y+b)//2)
        if move is None:
            return None
        shifted_boxes=locate.word_boxes(label,(box,),move)
        if not shifted_boxes:
            return None
        shifted.append(shifted_boxes[0])
        hits.append(label)
    if (not hits[0].y<hits[1].y<min(t.y for t in hits[2:])
            or hits[2].bounds[2]>=hits[3].bounds[0]):
        return None
    # 只移除本帧真实定位的四项，不能把同屏的另一层提示、同名控件或费用说明一起丢掉。
    other=page.without_controls(*hits).safe()
    if other.blocking_notice() or other.has("行程","充值","重试","放弃","继续制作","退出经营",
                                          "营业失败","营业完成","结束经营","是否","确认","取消","确定"):
        return None
    # 独立移动的四项只按各自实测范围补字，禁用旧位置截半的字框。
    for sample in (shifted,tuple(t.bounds for t in hits)):
        if not all(a<=t.x<=r and b<=t.y<=v for (a,b,r,v),t in zip(sample,hits)):
            continue
        rows=[locate.review_word(frame,box,row,(word,word.replace("？","?")),minimum=limit)
              for box,row,word,limit in zip(sample,vision.words_at(frame,*sample),expected,minimum)]
        if len(rows)==4 and all(s.replace("?","？")==name and q>=score
                               for (s,q),name,score in zip(rows,expected,minimum)):
            verified=tuple(replace(t,text=name,confidence=max(t.confidence,q))
                           for t,name,(_,q) in zip(hits,expected,rows))
            return vision.Page((*verified,*other.labels))
    if (locate.readable(hits[0].confidence)
            and all((locate.PAGE_MIN if shop else .70)<=t.confidence<=1 for t in hits[1:])):
        # 原框没有完整覆盖时独立核实。真实结束问题和确认按钮仍按专用位置与原文复核。
        extra=[locate.local_text(frame,(word,word.replace("？","?")),box,similar=False)
               if i==0 or shop else vision.local_label(frame,(word,word.replace("？","?")),box)
               for i,(word,box) in enumerate(zip(expected,boxes))]
        if all(a and a.text.replace("?","？")==name and a.same_detection(replace(b,text=a.text))
               for a,b,name in zip(extra,hits,expected)):
            return vision.Page((*hits,*other.labels))
    return None


def closing_page(frame):
    return _question(frame)


# 两版国服 1080p 结算共用标题、宝箱份数、行程说明和右上余额。
_COUNT_BOXES=((923,580,998,619),(926,581,997,623))
_REPORT_HEAD=(("营业完成",(885,173,1036,231),(883,175,1034,223)),
              ("经营评分",(802,215,920,282),(802,223,919,270)),
              ("获得道具",(888,365,1030,453),(908,382,1011,429)))

# 去掉窗口边框后，三按钮的领取中心在 1299，双按钮在 1214。按左侧按钮的原文区分布局。
_THREE_X=1299
_REPORT_LAYOUTS=(
    (_THREE_X,(("跳过并退出",620,72),("重新挑战",960,60),("领取奖励",_THREE_X,60))),
    (1214,(("跳过",706,41),("领取奖励",1214,61))))


@dataclass(frozen=True)
class _Claim:
    """保留布局和实测中心。两帧允许小幅分行抖动，不能在换版式时沿用旧按钮。"""
    layout: int
    x: int
    y: int
    bounds: tuple|None=None

    def stable(self,other):
        # 两帧独立复核了整组按钮、份数、单价和原票。最终鼠标位置另行检查在新控件内。
        return (isinstance(other,_Claim) and self.layout==other.layout
                and all(position.near(t.x,t.y,t.layout,990) for t in (self,other)))

    def covers(self,other):
        if not self.stable(other) or not self.bounds or not other.bounds:
            return False
        x,y,r,b=self.bounds
        return x<=other.x<r and y<=other.y<b


def _claim_layout(page,frame):
    """整页及同帧局部只接受两种完整底栏。用真实文字和左右顺序区分，不按离哪个框心近来猜。"""
    names=("跳过并退出","跳过","重新挑战","领取奖励","退出")
    region=(445,943,1482,1040)
    raw=[t for t in page.labels if t.text in names and position.inside(t.x,t.y,region)]
    if len({t.text for t in raw})!=len(raw) or any(t.text=="退出" for t in raw):
        return None
    found={t.text:t for t in raw if .65<=t.confidence<=1 and not t.sample and t.bounds}
    if not any({s for s,_,_ in buttons}<=found.keys() for _,buttons in _REPORT_LAYOUTS):
        local=vision.sections(frame,(vision.text_area(region),)).safe()
        if local.has("确定","购买","支付","确认","退出经营"):
            return None
        items=[t for t in local.labels if t.text in names and position.inside(t.x,t.y,region)]
        if len({t.text for t in items})!=len(items) or any(t.text=="退出" for t in items):
            return None
        for t in items:
            # 不能把整页的弱读和另一枚异位同名按钮合并，也不能从别的版式借用一个局部按钮。
            if not t.bounds or t.sample or any(a.text==t.text and not t.same_detection(a) for a in raw):
                return None
            if t.text not in found:
                checked=vision.ocr_review.measured(frame,t,(t.text,),.65)
                if .65<=checked.confidence<=1:
                    found[t.text]=checked
        if any(t.text not in found for t in items):
            return None
    for layout,buttons in _REPORT_LAYOUTS:
        if found.keys()!={s for s,_,_ in buttons} or any(t.text not in found for t in raw):
            continue
        controls=[found[s] for s,_,_ in buttons]
        if (not all(position.near(t.x,t.y,x,990) for t,(_,x,_) in zip(controls,buttons))
                or any(a.x>=b.x for a,b in zip(controls,controls[1:]))):
            continue
        if any(a.bounds and b.bounds and a.bounds[2]>=b.bounds[0] for a,b in zip(controls,controls[1:])):
            continue
        reward=controls[-1]
        left,top,right,bottom=reward.bounds
        if left<=reward.x<right and top<=reward.y<bottom:
            return _Claim(layout,reward.x,reward.y,reward.bounds)
    return None


def _price_anchor(page,frame,point):
    """独立定位领取上方的费用行。三按钮和双按钮分别以自己的价签为基准。"""
    base=point.layout-_THREE_X
    region=(1226+base,911,1399+base,961)
    labels=[t for t in page.labels if t.text.startswith("消耗") and position.inside(t.x,t.y,region)]
    if len(labels)>1:
        return None
    # 只含原文时用其真实中心。合行时不能把整行中心当作“消耗”的中心。
    caption=labels[0] if labels and labels[0].text.rstrip("：:")=="消耗" else None
    if not caption:
        caption=vision.local_label(frame,("消耗","消耗：","消耗:"),region)
    if caption:
        # 全页可把白票根并入“消耗:”的框，使其中心偏右。沿同一行找独立票图，
        # 以实测票根位置对齐右侧完整数字。找不到时才沿用文字候选，不根据预期价格试偏移。
        import cv2,numpy as np
        l,top,r,bottom=position.expand((1305+base,916,1345+base,959))
        gray=cv2.cvtColor(frame[top:bottom,l:r],cv2.COLOR_BGR2GRAY)
        shapes=cv2.connectedComponentsWithStats(np.uint8(gray>155))[2][1:]
        tickets=[]
        for a,b,w,h,n in shapes.tolist():
            x,y=l+a,top+b
            if (15<=w<=29 and 18<=h<=31 and n>=.39*w*h and n>=145
                    and x>caption.x and caption.bounds
                    and 2*(min(y+h,caption.bounds[3])-max(y,caption.bounds[1]))>=min(h,caption.bounds[3]-caption.bounds[1])
                    and x-caption.bounds[2]<=2*w
                    and position.near(x+w//2,y+h//2,1325+base,937)):
                tickets.append((x+w//2-1325,y+h//2-937))
        if len(tickets)>1:
            return None
        if tickets:
            return tickets[0]
        move=locate.offset(caption,1272+base,937)
        if move is not None:
            return base+move[0],move[1]
    # 价签与按钮一起平移只是一种候选，后续仍须有前缀和独立数字笔画。
    return point.x-_THREE_X,point.y-990


def _read_price_digits(frame,dx,dy,*,peak=False,evidence=None):
    """单独读出领取按钮上方的标价。返回有独立字形依据的数字和缺失原因，不接受外部期望值。"""
    import cv2,numpy as np,re
    # 白色行程票边缘会进入定宽价格框。只看价格行最右一组白色笔画，
    # 不将图标与「消耗」的文字送进数字识别器。1080p 中一位数中心约 1348，两位数右边界略靠右。
    x0,y0=1328+dx,919+dy
    if x0<0 or y0<2 or 1391+dx>1920 or y0>=frame.shape[0]:
        return None,"价签未完整显示"
    gray=cv2.cvtColor(frame[y0:min(953+dy,frame.shape[0]),x0:1391+dx],cv2.COLOR_BGR2GRAY)
    strokes=(gray>155).sum(axis=0)
    seen=np.flatnonzero(strokes>=2)
    # 笔画宽度和边界相对当前价签左边计算，两种布局用同样的字形约束。
    if not len(seen) or not 16<=int(seen[-1])<=51:
        return None,"标价右边界"
    # 数字内部笔画允许一个空列。价格与左侧票根分开，出现第二个数字时不能只取尾数。
    groups=[part for part in np.split(seen,np.where(np.diff(seen)>2)[0]+1) if len(part)]
    last=groups[-1]
    if len(groups)>=2 and int(groups[-2][-1])>=12 and int(last[0]-groups[-2][-1])<=8:
        last=np.concatenate((groups[-2],last))
    left,right=int(last[0]),int(last[-1])+1
    # 顶底截断后无法判定数字，须重新定位实际数字框，不能凭票根位置猜完整金额。
    if (gray[[0,-1],left:right]>155).sum(axis=1).max()>=2:
        return None,"标价笔画"
    width=right-left
    if (left<6 or strokes[left:right].max()<7 or
            not (5<=width<=16 or 17<=width<=32)):
        return None,"标价笔画"
    length=1 if width<=16 else 2
    # 日常与峰值都要看到图标与完整数字之间的间隔。不能只截取最右一组笔画。
    prior=[int(group[-1]) for group in groups if int(group[-1])<left]
    if prior and (prior[-1]>=12 or left-prior[-1]<3):
        return None,"价签分隔"
    edge=x0+(prior[-1]+1 if prior else 0)
    # 借用日常标价的窄框和略宽框，保留整段字形；还要有不同边界的两份读数一致。
    boxes=tuple((x0+left-pad,top+dy,x0+right+pad,bottom+dy) for pad,top,bottom in
                ((3,918,955),(5,919,954),(4,921,951),(2,917,955),(6,920,953)))
    boxes=tuple((max(a,edge),b,c,d) for a,b,c,d in boxes)
    if peak and length==1 and 10<=left and right<=33:
        # 原位三框与票根分离。实际单份 2 的第三框偏低，仍须有两份可信读数。
        boxes=tuple((max(edge,x+dx),y+dy,r+dx,b+dy) for x,y,r,b in
                    ((1337,919,1363,954),(1338,922,1365,951),(1336,921,1361,951)))
    boxes=tuple(dict.fromkeys((l,t,r,min(b,frame.shape[0])) for l,t,r,b in boxes
                               if l<=x0+left and x0+right<=r and 0<=t<frame.shape[0]))
    if not boxes:
        return None,"价签未完整显示"
    seen=locate.review_numbers(frame,boxes,vision.words_at(frame,*boxes),r"[0-9]+",.60,single=.45)
    # 单个白字在国服价签常只有 0.49，沿用 _quote 的 0.45 最低分；两位数要求 0.60。
    # 不能先按预期位数过滤相反的完整读数，包含零、三位以上或前导零都拒绝。
    values=[value for s,q in seen if q>=(.45 if len(s)==1 else .60)
            and re.fullmatch(r"[0-9]+",value:=vision.decimal_text(s))]
    # 一份可信读数也参加冲突否决。只有缺证可换框，已读到的不同金额不能被新一组覆盖。
    values_seen=set(values)
    if evidence is not None:
        evidence.update(values_seen)
        values_seen=evidence
    if len(values_seen)>1:
        return None,"单价数字冲突"
    if values and (len(values[0])!=length or not re.fullmatch(r"[1-9][0-9]?",values[0])):
        return None,"单价位数或字形冲突"
    if len(values)<2:
        return None,"单价数字"
    return values[0],None


def _charge_digits(page,frame,point,dx,dy,*,peak=False):
    """原费用行快读失效时只定位同一消耗说明右侧的完整数字，任何不同金额都拒绝。"""
    import re
    evidence=set()
    value,reason=_read_price_digits(frame,dx,dy,peak=peak,evidence=evidence)
    if reason in ("单价数字冲突","单价位数或字形冲突"):
        return None,reason
    # 两种布局的独立金额区均按照自己的名义位置扩展。能看到的完整金额应在实际领取文字上方。
    base=point.layout-_THREE_X
    region=(1330+base,917,1379+base,958)
    if 937+dy>=point.y:
        return None,"费用与领取位置冲突"
    def candidates(source):
        return [t for t in source.labels if t.bounds and position.inside(t.x,t.y,region)
                and re.fullmatch(r"[0-9]+",vision.decimal_text(t.text)) and t.confidence>=(.45 if len(t.text)==1 else .60)]
    marks=candidates(page)
    if not marks and not value:
        marks=candidates(vision.Page(vision.measured_labels(frame,region)))
    if len(marks)>1 or marks and evidence and vision.decimal_text(marks[0].text) not in evidence:
        return None,"价格数字不唯一"
    if value or not marks:
        return value,reason
    label=marks[0]
    text=vision.decimal_text(label.text)
    l,t,r,b=label.bounds
    area=vision.text_area(region)
    if not (area[0]<l<r<area[2] and area[1]<t<b<area[3] and b<point.y
            and re.fullmatch(r"[1-9][0-9]?",text)):
        return None,"标价显示不完整"
    # 只能沿本行费用说明重新找金额。旁边另一个同价按钮不能替本次领取作证。
    caption=locate.unique(page,frame,("消耗","消耗：","消耗:"),(1226+base,911,1399+base,961))
    if (not caption or not caption.bounds or caption.bounds[2]>=l
            or min(b,caption.bounds[3])<=max(t,caption.bounds[1])):
        return None,"单价与消耗说明不同栏"
    # 原点与票根不再同时移动时，以独立字框为准，再核票根分隔、完整笔画和两份读数。
    probe,why=_read_price_digits(frame,label.x-1348,label.y-937,peak=peak,evidence=evidence)
    return (probe,None) if probe==text else (None,why or "单价数字冲突")


def _portions(page,frame):
    """只接受宝箱下唯一完整份数。先查不同位数和分母的冲突，再由模式判断是否为一份。"""
    import re
    pattern=r"[0-9]+[/／][0-9]+"
    candidates=[text.replace("／","/") for t in page.labels if t.confidence>=.54
                and position.inside(t.x,t.y,(893,578,1028,626)) and re.fullmatch(pattern,text:=vision.decimal_text(t.text))]
    if len(candidates)>1:
        return None
    value=vision.local_value(frame,_COUNT_BOXES,pattern,min_score=.54,require_bounds=True)
    if not value:
        return None
    value=value.replace("／","/")
    if (candidates and value!=candidates[0]) or not re.fullmatch(r"[1-9][0-9]?/[1-9][0-9]?",value):
        return None
    count,total=map(int,value.split("/"))
    return (count,total) if count<=total else None


def _travel_note(frame):
    """行程说明只认同一行的两段文字。实际消费另核原票、金额、份数和领取控件。"""
    region=(745,623,1174,667)
    rows=[t for t in vision.measured_labels(frame,region) if "空闲行程" in t.text and "领取" in t.text]
    return (len(rows)==1 and
            locate.readable(vision.ocr_review.measured(frame,rows[0],(rows[0].text,),locate.PAGE_MIN).confidence))


def _cost_prefix(frame,boxes,rows):
    """结算费用前缀必须是完整原文。只补同框弱字，金额和领取布局另行核实。"""
    names=("消耗","消耗：","消耗:")
    for box,row in zip(boxes,rows):
        word,q=locate.review_word(frame,box,row,names,minimum=.65)
        if word in names and .65<=q<=1:
            return True
    return False


@locate.memo_page
def _report(page,frame):
    """返回本帧单价、缺失项及相应布局的领取中心。只有缺失项为空才可使用读数。"""
    import re
    from modules.management.resources import receipts
    page.safe()
    if page.blocking_notice() or page.has("营业失败","放弃","确认","不足","充值","补充","再次领取","双倍"):
        return None,("其他提示",),None
    point=_claim_layout(page,frame)
    if point is None:
        return None,("结算按钮布局",),None
    # 所有价签框都相对领取文字定位。版式自身的 85 像素差已经在布局选择时消化。
    anchor=_price_anchor(page,frame,point)
    if anchor is None:
        return None,("重复价格",),None
    dx,dy=anchor
    if not (0<=912+dy and 937+dy<point.y and 0<=1210+dx and 1391+dx<=frame.shape[1]):
        return None,("行程单价",),None
    missing=[]
    # 同一按钮出现两次属于页面叠加，不能用局部框掩盖。仅完全没识别到时允许按位置重读。
    absent=[]
    for name,region,crop in _REPORT_HEAD:
        labels=[t for t in page.labels if t.text==name and position.inside(t.x,t.y,region)]
        if len(labels)>1:
            return None,("重复标题",),None
        if not locate.caption(page,(name,),region,frame=frame):
            absent.append((name,crop))
    wording=any("空闲行程" in t.text and "领取" in t.text and locate.readable(t.confidence)
                and position.inside(t.x,t.y,(865,603,1055,693)) for t in page.labels)
    # 价格中间有行程图标，整行可能拆成「消耗」和数字两块。拆行时必须看到前缀和两份相同的数字。
    line=[t for t in page.labels if 1210+dx<t.x<1390+dx and 912+dy<t.y<962+dy and t.confidence>=.55]
    captions=[t.text for t in line if t.text.startswith("消耗")]
    if len(captions)>1:
        return None,("重复价格",),None
    prefix=bool(captions)
    amounts={s for t in line for s in re.findall(r"[0-9]+",vision.decimal_text(t.text)) if t.text.startswith("消耗") or t.text.isdecimal()}
    # 票图曾被两个整块宽框误读作数字 7，仅对照费用行和已分离票图的实际数字。
    boxes=[box for name,box in absent]
    if not wording:
        boxes.extend(((745,623,1174,667),(753,626,1168,662)))
    if not prefix:
        boxes.append((1234+dx,917+dy,1309+dx,956+dy))
    rows=vision.words_at(frame,*boxes) if boxes else ()
    if len(rows)!=len(boxes):
        return None,("结算文字",),None
    for (name,box),row in zip(absent,rows):
        word,q=locate.review_word(frame,box,row,(name,))
        if word!=name or not locate.readable(q):
            missing.append(name)
    if not wording and not any("空闲行程" in s and "领取" in s and locate.readable(q)
                               for s,q in rows[len(absent):len(absent)+2]) and not _travel_note(frame):
        missing.append("行程说明")
    if not prefix and not _cost_prefix(frame,boxes[-1:],rows[-1:]):
        missing.append("消耗标记")
    portions=_portions(page,frame)
    if portions is None:
        missing.append("份数")
    elif portions!=(1,1):
        raise RuntimeError("日常营业不是单份，未点击领取")
    # 原固定框和整页只做独立冲突检查。无论几份同值，都必须通过实际笔画、位数与票根分隔。
    value,reason=_charge_digits(page,frame,point,dx,dy)
    if len(amounts)>1 or value and amounts-{value}:
        return None,("单价数字冲突",),None
    cost=int(value) if value and receipts.valid_price(int(value)) else None
    if cost is None:
        missing.append(reason or "行程单价")
    return cost,tuple(missing),point if not missing else None


def peak_button(ctx,frame,*,point=None):
    """看护只用传入的实际帧核实本次峰值成绩继续或减号。不能签发领取许可。"""
    from modules.coffee import coffee_peak
    return coffee_peak.button(ctx,frame,point=point)


def offer(page,frame,cost,*,peak_total=None):
    """核对本局唯一的单份价格，返回已确认的右侧领取目标。报价不一致时拒绝提交。"""
    from modules.management.resources import receipts
    if not receipts.valid_price(cost):
        return None
    if peak_total is not None:
        from modules.coffee import coffee_peak
        batch=coffee_peak.single(page,frame,cost,peak_total)
        return batch.point if batch else None
    price,missing,point=_report(page,frame)
    if price is not None and cost!=price:
        raise RuntimeError("本局咖啡标价与开局不一致，未点击领取")
    return None if missing or price!=cost else point


def preview_report(ctx):
    """只选关遇到未退出的营业报告时，双帧核实报价和行程，不保存余额或授予输入。"""
    if ctx.task_id!="coffee_preview" or ctx.paid or vars(ctx).get("_payment"):
        return None
    previous=None
    failures=()
    found=False
    game,epoch=ctx.game,ctx.focus_epoch
    session=vars(ctx).get("energy_session")
    owner=getattr(session,"key",None)
    for frame in retrying.pairs(ctx,deadline=ctx.end):
        if (not ctx.same_read_scope(game,epoch) or vars(ctx).get("energy_session") is not session
                or owner!=getattr(session,"key",None) or ctx.paid or vars(ctx).get("_payment")):
            raise RuntimeError("结算预览已离开原窗口或原账号，未操作")
        if frame is None:
            previous=None
            continue
        if game is not ctx.game or epoch!=ctx.focus_epoch:
            if not ctx.same_window_after_shift(game,epoch):
                raise RuntimeError("预览未取得原窗口的新画面，未操作")
            # pairs 已按代次分组。新位置的第一张图不能与旧位置的报价拼成一对。
            game,epoch=ctx.game,ctx.focus_epoch
            previous=None
        if not found:
            # 不在结果页时只看标题小框，不对普通列表、城市或其他活动发额外输入。
            title=vision.words_at(frame,(883,175,1034,223),(881,172,1040,228))
            if (not any(s=="营业完成" and locate.readable(q) for s,q in title)
                    and not locate.local_text(frame,("营业完成",),_REPORT_HEAD[0][1])):
                # 整张报告有时比页标题先出现。只凭已明确的其他起点提前交回，否则继续查原报告。
                from modules.coffee import barista
                from modules.session.navigation import panels
                intro=vision.fixed_page(frame,panels.BOXES["agenda"][:3])
                if (vision.exploration(frame) or intro.main_menu() or barista.menu_label(frame)):
                    return None
                continue
            found=True
        page=vision.recognized(frame)
        cost,missing,point=_report(page,frame)
        wallet=balance(frame)
        failures=missing+(() if wallet is not None else ("行程余额",))
        ctx.check()
        if not ctx.same_read_scope(game,epoch):
            raise RuntimeError("结算页焦点变化，未操作")
        if frame is not ctx._frame or ctx.focus_epoch!=epoch or ctx.frame_epoch!=epoch:
            previous=None
            continue
        if failures:
            incidents.signal(ctx,"coffee_previous",frame=frame,wallet_read=wallet is not None,
                             quote_read=cost is not None,target_valid=point is not None,sent_count=0)
            previous=None
            continue
        if previous and previous[:2]==(cost,wallet) and point.stable(previous[2]):
            if owner and (session._free_owner(ctx)!=owner or session.key!=owner):
                raise RuntimeError("结算页账号变化，未领取或选关")
            ctx.check()
            if not ctx.same_read_scope(game,epoch) or session is not vars(ctx).get("energy_session"):
                raise RuntimeError("结算页窗口或核号会话变化，未领取或选关")
            if frame is not ctx._frame or ctx.focus_epoch!=epoch or ctx.frame_epoch!=epoch:
                previous=None
                continue
            return f"营业完成 · 1 份 · 需要 {cost} 点 · 只读，未领奖或选关"
        if previous:
            incidents.signal(ctx,"unstable",frame=frame,expected="结算",sent_count=0)
        previous=cost,wallet,point
    if found:
        ctx.log("已保留营业结果，未读清"+("、".join(failures) if failures else "连续两帧报价"))
        raise RuntimeError("咖啡结算读数未稳定，未选关或领取")
    return None


def authorize(ctx,ticket):
    """要求本轮开局回执、同一窗口与账号、未动用的结算机会。拒绝接手局及任何旧账的自动补点。"""
    from modules.coffee import daily_coffee
    from modules.coffee.coffee_modes import DAILY, PEAK
    from modules.management.resources import energy_clock
    from modules.management.resources import receipts
    start=vars(ctx).get("_coffee_opened")
    original=vars(ctx).get("_coffee_original")
    if (not isinstance(ticket,receipts.Ticket) or ticket.name not in receipts.COFFEE or not ctx.paid
            or not start or start[0] is not ticket or start[1] is not ctx.game
            or not original or not original.quote or original.quote[0]!=ticket.cost
            or (original.tag,original.selected)!=((PEAK,None) if ticket.name=="peak" else (DAILY,ticket.level-1))
            or ticket is not vars(ctx).get("coffee_ticket") or ticket is not vars(ctx).get("_payment")
            or not ticket.owner or ctx.ledger.owner!=ticket.owner or ctx.energy_session.key!=ticket.owner
            or vars(ctx).get("_coffee_delivered") is not None or vars(ctx).get("_reward_quote") is not None
            or not any(t is ticket for t in ctx.ledger.pending()) or ctx.focus_pending.is_set()
            or ctx.focus_epoch!=ctx._quote_epoch
            or not 0<=time.time_ns()-ticket.stamp<900*1_000_000_000
            or energy_clock.day(ticket.stamp//1_000_000_000)!=energy_clock.day(int(time.time()))):
        raise RuntimeError("缺少本轮营业的唯一凭据，未领取奖励")
    if ctx.task_id=="daily_plan":
        run=vars(ctx).get("_daily_coffee")
        if (not daily_coffee.active(ctx) or run.ticket is not ticket or run.spent+ticket.cost>run.budget
                or run.prior!=daily_coffee._reservation(run,ticket)
                or daily_coffee._record(run)!=run.prior):
            raise RuntimeError("本次咖啡与今日安排不一致，未领取")
    elif ctx.task_id!=ticket.name:
        raise RuntimeError("本次营业的模式改变，未领取")


def pause_allowed(ctx,frame):
    """仅把本局未领奖、无弹层的选料台交给 Esc。换单或选料不全不影响暂停。"""
    from modules.coffee import coffee_counter, coffee_station
    ticket=vars(ctx).get("coffee_ticket")
    if (not ticket or ticket.name not in ("coffee","fast") or not _unclaimed(ctx)
            or not vision.clear_frame(frame) or ctx.focus_pending.is_set()
            or ctx.focus_epoch!=ctx._quote_epoch or vars(ctx).get("_brewing") is not None):
        return False
    bench=coffee_counter._counter(frame)
    if not bench or coffee_counter._stage(bench) not in ("咖啡豆","配料"):
        return False
    clock=coffee_station.timer(frame)
    if not clock or clock in ("0:00","0：00"):
        return False
    page=vision.recognized(frame).safe()
    return not (page.blocking_notice() or coffee_counter._paused(page)
                or page.has("营业完成","营业失败","领取","购买","消耗","是否","确定","确认","取消","重开","规则说明"))


def check_recovery(ctx,frame,*,fresh):
    """仅为公共退出核对选料台的暂停键。禁止继续、取消和刷新订单。"""
    mark=vars(ctx).get("_coffee_recovery")
    if (not mark or mark[4] is not None or ctx.phase!="coffee_recover" or mark[0] is not ctx._frame or ctx.frame_epoch!=mark[1]
            or ctx.focus_epoch!=mark[1] or ctx.delivered!=mark[2] or time.monotonic()>=mark[5]
            or vars(ctx).get("_sent") is not True or ctx.focus_pending.is_set() or ctx.stop.is_set()
            or any(vars(ctx).get(k) is not None for k in ("_brewing","_coffee_choice","_reward_quote"))):
        return False
    authorize(ctx,mark[3])
    return (mark[3].name in ("coffee","fast") and vars(ctx).get("_coffee_leaving") is mark[3]
            and vars(ctx).get("_round_owner") is not None and ctx.focus_epoch==ctx._quote_epoch
            and (fresh or frame is mark[0]) and pause_allowed(ctx,frame))


def relocate_payment(ctx,point,*,verify,deadline):
    """未下发的同一开局或单份领取重建位置。票号、原关和预算不变，两帧实读均须成立。"""
    from dataclasses import replace
    from modules.coffee import coffee_peak, coffee_selection, daily_coffee
    from modules.management.resources import receipts
    ticket=ctx.coffee_ticket
    starting=ctx.phase=="coffee_start"
    source=ctx._coffee_listing if starting else ctx._coffee_claim_point
    old=source.button if starting else source
    if not old or point!=(old.x,old.y) or not old.bounds:
        raise RuntimeError("咖啡本次原落点缺少完整实测凭据，未发送")
    if starting:
        mode=next(key for key,name in coffee_selection._TOPICS.items() if name==ticket.name)
    else:
        opened=ctx._coffee_opened
        peak=vars(ctx).get("_peak_one")
        if ticket.name=="peak" and (not peak or peak.ticket is not ticket or peak.count!=1
                or peak.step!="单份" or peak.delivered!=ctx.delivered or time.monotonic()>=peak.deadline):
            raise RuntimeError("原峰值单份意图已失效，不重复领取")
    verify()
    receipts.check_day(ctx,ticket)
    if ctx.energy_session.verify_account(ctx)!=ticket.owner:
        raise RuntimeError("重新定位前原账号未核实，未提交")
    verify()
    previous=None
    for frame in retrying.pairs(ctx,pause=.06,deadline=deadline):
        verify()
        if frame is None or frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
            previous=None
            continue
        page=vision.recognized(frame)
        if starting:
            view=coffee_selection.menu_page(page,frame).safe()
            if view.blocking_notice():
                raise RuntimeError("咖啡原关出现额外提示，未提交")
            try:
                fresh=coffee_selection._listing(view,frame,mode)
            except coffee_selection.ListingMoving:
                fresh=None
            if fresh is not None and fresh.quote and not source.agrees(fresh):
                raise RuntimeError("开局关名、星级、模式或价格变化，未发送")
            value=fresh.quote[1] if fresh and fresh.quote else None
            button=fresh.button if fresh else None
        else:
            if page.safe().blocking_notice() or page.has("营业失败","放弃","确认","不足","再次领取","双倍"):
                raise RuntimeError("原奖励出现提示，未提交")
            value=balance(frame)
            button=offer(page,frame,ticket.cost,peak_total=peak.total if ticket.name=="peak" else None)
            if button and not source.stable(button):
                raise RuntimeError("结算按钮布局已变，未发送")
        if value is not None and value<ticket.cost:
            raise RuntimeError("本次实读余额不足，未发送")
        if value is None or not button or not button.bounds:
            clicks.failed(ctx,"coffee_quote" if starting else "coffee_claim",frame=frame,
                          pending=not starting,sent_count=0,wallet_read=value is not None,target_valid=bool(button))
            previous=None
            continue
        if (previous is None or previous[0] is frame or previous[1]!=ctx.focus_epoch
                or previous[2]!=value or (not starting and not button.stable(previous[3]))):
            previous=frame,ctx.focus_epoch,value,button
            continue
        verify()
        if ctx._frame is not frame or ctx.frame_epoch!=ctx.focus_epoch or time.monotonic()>=deadline:
            break
        receipts.check_day(ctx,ticket)
        if starting:
            ctx._coffee_listing=fresh
            ctx._quote_epoch=ctx.focus_epoch
            if ctx.task_id=="daily_plan":
                run=ctx._daily_coffee
                if not daily_coffee.active(ctx) or run.ticket is not ticket or not run.shot.agrees(fresh):
                    raise RuntimeError("今日原关或额度已变化，未发送")
                run.shot,run.epoch=fresh,ctx.focus_epoch
                daily_coffee.check(ctx,ticket)
        else:
            if (ctx._coffee_opened is not opened or not same_window(ctx,opened[1],ctx._quote_epoch)
                    or vars(ctx).get("_peak_adjust") is not None):
                raise RuntimeError("领取原局已变，未发送")
            if ticket.name=="peak":
                if (ctx._peak_one is not peak or not same_window(ctx,peak.game,peak.epoch)
                        or time.monotonic()>=peak.deadline):
                    raise RuntimeError("峰值原局、份数或截止已变化，未提交")
                ctx._peak_one=replace(peak,source=frame,game=ctx.game,epoch=ctx.focus_epoch)
            ctx._coffee_opened=ticket,ctx.game
            ctx._quote_epoch=ctx._coffee_epoch=ctx.focus_epoch
            ctx._coffee_before=value
            ctx._coffee_refresh=None
            ctx._coffee_claim_point=button
            authorize(ctx,ticket)
        return button.x,button.y
    raise RuntimeError("未取得本局连续两张完整报价，不沿用原落点")


def confirm_offer(ctx,page,frame):
    """输入看护在落点前复读本笔余额、原价和领取按钮。返回 1080p 客户区坐标。"""
    from modules.control import screen_guard
    ticket=ctx.coffee_ticket
    authorize(ctx,ticket)
    if (ctx.phase!="coffee_claim" or ctx._sent is not False or ctx._coffee_epoch!=ctx.focus_epoch
            or ctx._coffee_result is not None or type(ctx._coffee_before) is not int):
        raise RuntimeError("营业奖励或行程余额已变化，未领取")
    current=balance(frame)
    if current is not None and current<ticket.cost:
        incidents.signal(ctx,"coffee_claim",frame=frame,pending=True)
        raise RuntimeError("当前实读行程不足本局单价，未领取")
    from modules.coffee import coffee_peak
    button=offer(page,frame,ticket.cost,peak_total=coffee_peak.claim_total(ctx,ticket))
    if button and not button.covers(vars(ctx).get("_coffee_claim_point")):
        if not button.stable(vars(ctx).get("_coffee_claim_point")):
            raise RuntimeError("领取按钮布局改变，未按下")
        raise screen_guard.NavChanged("本局单份领取已离开原点，撤销未发送动作")
    if current is None or not button:
        # 只把本帧的缺字交给临按复读，不能重新进入领取流程。费用与账号每次都按原凭据验证。
        if vars(ctx).get("_coffee_refresh") is not None or current is not None and current!=ctx._coffee_before:
            ctx._coffee_refresh=()
        raise screen_guard.FrameUnclear("本局营业报价或领取位置尚未稳定，未按领取")
    # 临按尚未送出时，行程可能已恢复。先撤销本帧许可，由看护在同一请求内补取另一张原页。
    prior=vars(ctx).get("_coffee_refresh")
    if prior is not None or current!=ctx._coffee_before:
        if (not prior or prior[0] is frame or prior[1]!=current or not button.stable(prior[2])):
            ctx._coffee_refresh=(frame,current,button)
            raise screen_guard.FrameUnclear("领取前行程正在刷新，等待本局奖励页连续确认")
        ctx._coffee_before=current
        ctx._coffee_refresh=None
    # 当前实测领取文字必须覆盖本次请求落点。原点已离开目标时上面已撤权，不能把鼠标转给另一个按钮。
    requested=ctx._coffee_claim_point
    return requested.x,requested.y


def commit(ctx):
    """锁外冻结本次原票的唯一领取机会。仅有冻结标记不能证明已发，还须托管成功及送达数。"""
    ticket=ctx.coffee_ticket
    authorize(ctx,ticket)
    if ticket.name=="peak":
        from modules.coffee import coffee_peak
        coffee_peak.claim_total(ctx,ticket)
    if (ctx._coffee_epoch!=ctx.focus_epoch or ctx.phase!="coffee_claim" or ctx._sent is not False
            or ctx._coffee_refresh is not None or ctx._coffee_result is not None
            or vars(ctx).get("_coffee_prepared") is not None or not vars(ctx).get("_coffee_claim_point")
            or type(ctx._coffee_before) is not int or not ticket.cost<=ctx._coffee_before<=300):
        raise RuntimeError("营业结算时发生切窗，未重试")
    # 与看护最后短校验共享本次占位。_sent=False 为未发，None 为交系统结果不明，
    # 只有 _sent=True 且原点击回报一次才能进入 collect_result；这里绝不报告已发。
    ctx._coffee_prepared=(ticket,ctx.delivered,ctx.game,ctx.focus_epoch,ctx._coffee_before,
                          ctx._coffee_claim_point,ctx._last_click,ctx._watch.review_frame)
    ctx._coffee_opened=None
    ctx._coffee_delivered=ticket


def prepared_target(ctx,frame,point):
    """已登记且仍在首次提交内，只核看护新取的这一帧。绝不写账、改授权、迁移落点或延长时限。"""
    from modules.coffee import coffee_peak, coffee_selection, daily_coffee
    from modules.coffee.coffee_clicks import PaymentIntent
    from modules.management.resources import energy_clock, receipts
    state=vars(ctx)
    intent=state.get("_coffee_intent")
    deadline=state.get("_coffee_payment_deadline")
    if (not isinstance(intent,PaymentIntent) or frame is None or frame is intent.frame or not deadline
            or point!=intent.point or intent.phase not in ("coffee_start","coffee_claim")):
        return False
    ticket=intent.ticket
    source=intent.listing
    action=state.get("_last_click")
    if (not isinstance(ticket,receipts.Ticket) or ticket.name not in receipts.COFFEE
            or not isinstance(source,coffee_selection._Listing) or not source.quote
            or source.quote[0]!=ticket.cost or not ticket.owner or action is None or action is intent.previous
            or intent.task not in (ticket.name,"daily_plan") or not receipts.valid_price(ticket.cost)):
        return False
    peak=ticket.name=="peak"
    if (peak and (ticket.level is not None or source.tag!=coffee_selection.PEAK or source.selected is not None)
            or not peak and (type(ticket.level) is not int or source.tag!=coffee_selection.DAILY
                or source.selected!=ticket.level-1 or not 1<=ticket.level<=len(source.levels))):
        return False
    starting=intent.phase=="coffee_start"
    reserved=state.get("_coffee_prepared")
    def unchanged():
        # 此处不能用“平移后仍是原窗”延续一个未发送动作。实际控件也必须覆盖原点。
        day=energy_clock.day(int(time.time()))
        if (not ctx._committing or ctx.stop.is_set() or ctx.focus_pending.is_set()
                or ctx._watch.review_frame is not frame or ctx._frame is frame
                or state.get("_coffee_payment_deadline")!=deadline or time.monotonic()>=min(ctx.end,deadline)
                or state.get("_coffee_intent") is not intent or ctx.game is not intent.game
                or ctx.focus_epoch!=intent.epoch or ctx.frame_epoch!=intent.epoch or ctx._quote_epoch!=intent.epoch
                or ctx.phase!=intent.phase or ctx.task_id!=intent.task or ctx.delivered!=intent.delivered
                or state.get("_last_click") is not action or action.game is not intent.game
                or action.task!=intent.task or action.epoch!=intent.epoch or action.phase!=intent.phase
                or action.before!=intent.delivered or action.point!=point or not action.restricted
                or action.attempted or action.sent_at or action.uncertain or action.retries or action.requested
                or action.finished or action.failed
                or not ctx.paid or ctx._sent is not False or ctx._reward_quote is not None
                or ctx._payment is not ticket or ctx.coffee_ticket is not ticket or not ctx.claim_attempted
                or ctx.ledger is not intent.ledger or ctx.energy_session is not intent.session
                or ctx.run_record is not intent.record or ticket.owner!=intent.ledger.owner
                or ticket.owner!=intent.session.key or not 0<=time.time_ns()-ticket.stamp<900*1_000_000_000
                or day!=energy_clock.day(ticket.stamp//1_000_000_000)
                or getattr(ctx.stop,"_maid49_day",None) not in (None,day)
                or intent.record is not None and intent.record.pending!={ticket.stamp}):
            return False
        pending=tuple(intent.ledger.pending())
        if len(pending)!=1 or pending[0] is not ticket or state.get("_peak_adjust") is not None:
            return False
        if intent.task=="daily_plan":
            run=intent.daily
            if (not daily_coffee.active(ctx) or state.get("_daily_coffee") is not run
                    or run.ticket is not ticket or run.prior!=daily_coffee._reservation(run,ticket)
                    or run.day!=day or run.spent+ticket.cost>run.budget or run.settled>=len(run.route)
                    or run.route[run.settled]!=ticket.level or not run.shot or not run.shot.agrees(source)):
                return False
        if starting:
            return (state.get("_coffee_listing") is source and state.get("_coffee_prepared") is None
                    and intent.claim is None and state.get("_coffee_claim_point") is None)
        mark=intent.peak
        return (reserved is not None and state.get("_coffee_prepared") is reserved and reserved[0] is ticket
                and reserved[1]==intent.delivered and reserved[2] is intent.game and reserved[3]==intent.epoch
                and reserved[4]==ctx._coffee_before and reserved[5] is intent.claim and reserved[6] is action
                and frame is not reserved[7] and ctx._coffee_epoch==intent.epoch and ctx._coffee_original is source
                and ctx._coffee_opened is None and ctx._coffee_delivered is ticket and ctx._coffee_result is None
                and ctx._coffee_refresh is None and ctx._coffee_claim_point is intent.claim
                and state.get("_peak_one") is mark and (not peak or isinstance(mark,coffee_peak._Mark)
                and mark.ticket is ticket and mark.game is intent.game and mark.epoch==intent.epoch
                and mark.delivered==intent.delivered and mark.step=="单份" and mark.count==1
                and mark.total>=1 and time.monotonic()<mark.deadline))
    if not unchanged():
        return False
    page=vision.recognized(frame)
    if starting:
        page=coffee_selection.menu_page(page,frame)
    if page.safe().blocking_notice():
        return False
    if starting:
        mode=next(key for key,name in coffee_selection._TOPICS.items() if name==ticket.name)
        fresh=coffee_selection._listing(page,frame,mode)
        if not source.agrees(fresh) or fresh.button.text!=source.button.text:
            return False
        original,button=source.button,fresh.button
        current=fresh.quote[1]
    else:
        if page.has("营业失败","放弃","确认","不足","再次领取","双倍"):
            return False
        current=balance(frame)
        original=intent.claim
        button=offer(page,frame,ticket.cost,peak_total=intent.peak.total if peak else None)
        if current!=reserved[4] or not button or not button.covers(original):
            return False
    if (type(current) is not int or not ticket.cost<=current<=300 or not original
            or point!=(original.x,original.y) or not button):
        return False
    for label in (original,button):
        if not label.bounds:
            return False
        left,top,right,bottom=label.bounds
        if not (left<=point[0]<right and top<=point[1]<bottom):
            return False
    return bool(unchanged())


def _stable_offer(ctx,ticket,page,frame,epoch):
    """普通结算按本次完整报价，临按仍核实本笔金额。只有峰值份数调整需要单独等待稳定。"""
    previous=None
    # 此处只读，不发出领取。原账号与开局凭据由 authorize 核实。
    for image in retrying.pairs(ctx,initial=frame):
        # 移动/暗帧产生的组间分隔不携带新图。只断开报价，等真实新帧再核原窗与原号。
        if image is None:
            previous=None
            continue
        if epoch!=ctx.focus_epoch:
            previous=None
            sync_round(ctx)
            epoch=ctx.focus_epoch
        authorize(ctx,ticket)
        if ctx._sent is not True or ctx.focus_epoch!=epoch:
            clicks.failed(ctx,"coffee_claim",frame=image,pending=True)
            raise RuntimeError("营业开局记录或前台已变化，未领取")
        if image is not ctx._frame or ctx.frame_epoch!=epoch:
            previous=None
            continue
        current=page if image is frame else vision.recognized(image)
        if current.safe().blocking_notice() or current.has("营业失败","放弃","确认","不足","再次领取","双倍"):
            clicks.failed(ctx,"coffee_claim",frame=image,pending=True)
            raise RuntimeError("结算提示冲突，保留本局记录，未领取")
        before=balance(image)
        if before is None:
            clicks.failed(ctx,"coffee_claim",frame=image,pending=True,wallet_read=False,action="领取")
            previous=None
            continue
        if before<ticket.cost:
            clicks.failed(ctx,"coffee_claim",frame=image,pending=True)
            raise RuntimeError("当前实读行程不足本次单价，未领取")
        if ticket.name=="peak":
            from modules.coffee import coffee_peak
            batch=coffee_peak.single(current,image,ticket.cost,coffee_peak.read_total(ctx,ticket))
            point=batch.point if batch else None
            price=batch.price if batch else None
            missing=() if point else ("峰值单份实价",)
        else:
            price,missing,point=_report(current,image)
        if price is not None and price!=ticket.cost:
            clicks.failed(ctx,"coffee_claim",frame=image,pending=True)
            raise RuntimeError("本局咖啡标价与开局不一致，未点击领取")
        if missing or price!=ticket.cost:
            clicks.failed(ctx,"coffee_claim",frame=image,pending=True,wallet_read=True,action="领取",
                          quote_read=price is not None,target_valid=bool(point))
            if missing and missing!=vars(ctx).get("_coffee_missing"):
                ctx._coffee_missing=missing
                ctx.log("结算页正在补读"+"、".join(missing))
            previous=None
            continue
        # 同价也可能正从双按钮切换到三按钮，不能把两版各一帧拼成一次确认。
        if ticket.name!="peak":
            return current,image,before,point
        if previous and previous[2] is not image and previous[0]==before and point.stable(previous[1]):
            if ticket.name=="peak":
                coffee_peak.bind_single(ctx,ticket,image)
            return current,image,before,point
        if previous:
            incidents.signal(ctx,"unstable",frame=image,expected="结算",pending=True,action="领取")
        if ctx.energy_session.verify_account(ctx)!=ticket.owner:
            raise RuntimeError("营业结算原账号未核实，保留本次记录")
        if ctx.focus_epoch!=epoch:
            # 与空分隔相同，旧报价和本次核号不能跨代拼接。下一张有效图在循环开头重核原号。
            previous=None
            continue
        previous=before,point,image
    raise RuntimeError("咖啡结算读数未稳定，未按领取")


def claim(ctx,page,frame):
    """核号、核价后只领一次本局奖励。无开局授权的接手制作只报告结果，不操作行程。"""
    ticket=vars(ctx).get("coffee_ticket")
    if ticket is None:
        return "营业完成 · 请自行决定是否领取"
    if sync_round(ctx):
        frame=page=None
    authorize(ctx,ticket)
    epoch=ctx.focus_epoch
    _,latest,before,point=_stable_offer(ctx,ticket,page,frame,epoch)
    epoch=ctx.focus_epoch
    if latest is not ctx._frame or ctx.frame_epoch!=epoch or ctx.focus_pending.is_set():
        raise RuntimeError("营业结算核对后的画面已变化，未领取")
    ctx.phase="coffee_claim"
    ctx._coffee_before=before
    ctx._coffee_result=None
    ctx._coffee_epoch=epoch
    ctx._sent=False
    ctx._coffee_claim_point=point
    ctx._coffee_refresh=None
    try:
        from modules.management.orchestration import feedback
        feedback.detail(ctx,"brew_dual" if point.layout!=_THREE_X else "brew_triple")
        ctx.log("咖啡结算 · "+("双按钮" if point.layout!=_THREE_X else "三按钮")+" · 已核实本局单价、余额与份数")
        # 双帧报价已经确认本次真实中心。看护仍在移动前和临按新帧独立执行 confirm_offer。
        send_payment(ctx,(point.x,point.y))
    finally:
        ctx._coffee_claim_point=ctx._coffee_refresh=None
        # 看护已经预留但托管未确认按下，绝不能将预留票报告成实际送达，也不能恢复领取资格。
        reserved=vars(ctx).get("_coffee_prepared")
        if reserved and reserved[0] is ticket and (ctx._sent is not True or ctx.delivered!=reserved[1]+1):
            ctx._coffee_delivered=None
    action=vars(ctx).get("_last_click")
    if (not reserved or reserved[0] is not ticket or reserved[1]+1!=ctx.delivered
            or ctx._sent is not True or vars(ctx).get("_coffee_delivered") is not ticket or not action
            or action.phase!="coffee_claim" or action.before+1!=ctx.delivered or not action.sent_at
            or action.uncertain or action.retries or action.epoch!=ctx._coffee_epoch
            or action.game is not reserved[2] or action.epoch!=reserved[3]):
        clicks.failed(ctx,"coffee_claim",pending=True)
        raise RuntimeError("没有核实本次领取是否发出，未补点")
    ctx._coffee_prepared=None
    ctx.log(f"营业完成 · 点击一次领取 · 费用 {ticket.cost} 点")
    return collect_result(ctx,ticket)


def collect_result(ctx,ticket):
    """只观察本次领取后的行程，不推算结果，不重复发出领取。"""
    from modules.coffee import coffee_series
    from modules.management.resources import receipts
    ctx.phase="coffee_balance"
    sync_round(ctx)
    before=ctx._coffee_before
    if (not isinstance(ticket,receipts.Ticket) or ticket.name not in receipts.COFFEE
            or type(before) is not int or not ticket.cost<=before<=300
            or ctx._coffee_delivered is not ticket or ctx.coffee_ticket is not ticket
            or not receipts.coffee_delivery(ctx,ticket)):
        clicks.failed(ctx,"receipt",pending=True,action="领取")
        raise RuntimeError("没有本次领取前的完整实读凭据，未再次领取")
    ctx._coffee_result=None
    previous=None
    epoch=ctx.focus_epoch
    end=min(ctx.end,time.monotonic()+18)
    checks=ReadChecks(ctx,end,observe_result=True)
    frame=None
    while time.monotonic()<end:
        checks.verify(ctx)
        if previous is None and time.monotonic()-checks.origin.at>=2.4:
            if not checks.reread(ctx,"coffee_claim",frame,pending=True,action="领取"):
                break
        ctx.wait(.20)
        # 已经点过领取。暗帧只断开两帧一致的证据，绝不重发或替它写入预计余额。
        frame=retrying.observe(ctx)
        checks.verify(ctx)
        if epoch!=ctx.focus_epoch:
            previous=None
            epoch=ctx.focus_epoch
        if frame is None or epoch!=ctx.frame_epoch or frame is not ctx._frame:
            previous=None
            continue
        now=balance(frame)
        if now is None or now==before or not coffee_series.collected(frame,peak=ticket.name=="peak"):
            previous=None
            continue
        if before-now!=ticket.cost:
            # 数字可能仍在跳变。立即交出冲突原图，后面只读到账页，仍须重新得到两张相符的实读。
            previous=None
            clicks.failed(ctx,"coffee_claim",frame=frame,pending=True,action="领取",wallet_read=True,
                          no_conflict=False,can_repeat=False)
            continue
        checks.verify(ctx)
        if epoch!=ctx.focus_epoch or frame is not ctx._frame:
            previous=None
            epoch=ctx.focus_epoch
            continue
        if not previous or previous[0] is frame or previous[1]!=now:
            previous=frame,now
            continue
        # 两张不同到账页实读相同且与领取前实读相差本次单价，才允许原票结清。
        if ctx._coffee_before!=before or ctx._coffee_delivered is not ticket or ctx._sent is not True:
            raise RuntimeError("领取后原票或本次行程凭据变化，保留待核")
        if not clicks.confirm(ctx,frame=frame):
            clicks.failed(ctx,"receipt",frame=frame,pending=True,action="领取",can_repeat=False)
            raise RuntimeError("到账页与本局领取送达凭据不连续，保留待核")
        ctx._coffee_result=now
        receipts.finish(ctx,ticket,now)
        ctx.coffee_ticket=None
        if not receipts.coffee_settled(ctx,ticket):
            raise RuntimeError("本次营业付款凭据未核实，未再次领取")
        return f"营业奖励已核账 · 已到账，费用 {ticket.cost} 点"
    clicks.failed(ctx,"coffee_claim",frame=frame,pending=True,action="领取",can_repeat=False)
    raise RuntimeError("已按一次领取，到账页与实际行程变化未核实，原票待核，未再次领取")


def failed(page):
    """核对营业失败的完整布局。只返回左侧退出按钮，绝不点击右侧重新挑战。"""
    if (page.has("消耗","继续营业","领取","补充","支付","购买","是否","取消")
            or not locate.caption(page,("营业失败",),(891,180,1030,215))
            or not locate.caption(page,("经营评分",),(807,263,918,324))
            or not locate.caption(page,("营业失败，确认后退出","营业失败,确认后退出"),(855,640,1070,689))):
        return None
    button=locate.caption(page,("退出",),(674,966,737,1010))
    retry=locate.caption(page,("重新挑战",),(1154,964,1279,1014))
    return button if (button and retry and button.bounds and retry.bounds
                      and not button.sample and not retry.sample and button.bounds[2]<retry.bounds[0]) else None


@locate.memo_frame
def _zero_move(frame):
    """在完整候选范围内找唯一实测零字。位置可变，轮廓尺寸、内孔和两次原文仍须一致。"""
    import cv2
    x,y,r,b=position.expand((910,605,1010,636))
    white=frame[y:b,x:r].min(axis=2)
    # 两次实读外框约 14×21、13×20，孔约 9×18、10×18。用高宽比、占比和孔位
    # 排除实心、6、8、9 与相邻笔画。保留双阈值及两份独立原字，不再要求面积逐像素相等。
    layers=[]
    for threshold in (150,190):
        contours,tree=cv2.findContours((white>threshold).astype("uint8"),cv2.RETR_CCOMP,cv2.CHAIN_APPROX_SIMPLE)
        if tree is None:
            return None
        found=set()
        for i,contour in enumerate(contours):
            child=int(tree[0,i,2])
            if child<0 or tree[0,i,3]!=-1 or tree[0,child,0]!=-1:
                continue
            l,t,w,h=cv2.boundingRect(contour)
            if not (12<=w<=16 and 18<=h<=23 and .58<=w/h<=.78
                    and .62<=cv2.contourArea(contour)/(w*h)<=.82):
                continue
            inside=contours[child]
            a,c,u,v=cv2.boundingRect(inside)
            if not (.55<=u/w<=.82 and .76<=v/h<=.95
                    and .46<=cv2.contourArea(inside)/cv2.contourArea(contour)<=.71
                    and abs(2*(a-l)+u-w)<=w/4 and abs(2*(c-t)+v-h)<=h/5):
                continue
            found.add((x+l,y+t,w,h))
        layers.append(found)
    # 低阈值外轮廓确定整字。高阈值轮廓必须完全属于同一个低阈值轮廓。
    candidates=[]
    for l,t,w,h in layers[0]:
        move=l+w//2-960,t+(h+1)//2-620
        if not position.near(*move,0,0):
            continue
        peers=[s for s in layers[1] if l<=s[0] and t<=s[1] and s[0]+s[2]<=l+w and s[1]+s[3]<=t+h]
        if len(peers)==1:
            candidates.append((move,l,t,w,h))
    if len(candidates)!=1:
        return None
    move,l,t,w,h=candidates[0]
    # 仍要求字形周围无其它笔画，不能把 10、100 的尾数当成零。
    local=locate.area(frame,(910,605,1010,636),move)
    if local is None:
        return None
    for threshold in (150,190):
        shapes,_=cv2.findContours((local.min(axis=2)>threshold).astype("uint8"),cv2.RETR_CCOMP,cv2.CHAIN_APPROX_SIMPLE)
        if len(shapes)!=2:
            return None
    boxes=[position.shift(box,*move) for box in ((951,608,969,632),(951,607,969,633))]
    if not all(x<=l and y<=t and l+w<=r and t+h<=b for x,y,r,b in boxes):
        return None
    rows=locate.review_numbers(frame,boxes,vision.words_at(frame,*boxes),r"[0-9]+",.49)
    return move if len(rows)==2 and all(vision.decimal_text(s)=="0" and .49<=q<=1 for s,q in rows) else None


def _failure_zero(frame) -> bool:
    return _zero_move(frame) is not None


def failure_button(frame):
    """只提供完整零道具页的唯一实测左键。是否可退出仍须由原票或遗留页专用看护决定。"""
    if frame is not None and getattr(frame,"shape",None)==(1080,1920,3):
        page=vision.recognized(frame).safe()
        return _verified_failure_exit(page,frame)
    return None


def stranded_failure(frame) -> bool:
    """仅识别上次遗留的零道具失败终页。无票据时只提供页面证据，不结算、不授予输入。"""
    if frame is None or getattr(frame,"shape",None)!=(1080,1920,3):
        return False
    return _zero_failure(vision.recognized(frame).safe(),frame)


def _zero_failure(page,frame):
    return bool(_verified_failure_exit(page,frame))


@locate.memo_page
def _verified_failure_exit(page,frame):
    """有原票和无原票共用同一套零道具布局证据。页面识别本身不结账。"""
    button=failed(page)
    if (not button or page.blocking_notice() or page.has("营业完成","跳过","获得奖励","结束经营","确定","确认退出",
                                                         "付费","扣除","花费","充值","兑换","消費","消费")
            or not locate.caption(page,(_REPORT_HEAD[2][0],),_REPORT_HEAD[2][1],frame=frame)
            or not locate.caption(page,("营业失败",),(891,180,1030,215),frame=frame)
            or len([label for label in page.labels if label.text=="退出"])!=1
            or len([label for label in page.labels if label.text=="重新挑战"])!=1):
        return None
    # 只采信道具标题和失败说明之间的唯一零值，排除上方评分和右上的行程数字。
    move=_zero_move(frame)
    if move is None:
        return None
    dx,dy=move
    counts=[label for label in page.labels if 840+dx<label.x<1075+dx and 453+dy<label.y<640+dy
            and any(c.isdigit() for c in label.text)]
    if counts and (len(counts)!=1 or vision.decimal_text(counts[0].text)!="0"):
        return None
    return button



def _unclaimed(ctx):
    """开始已提交不代表领取。保留临按中断和送达不明的原票，绝不拿失败页覆盖。"""
    return all(vars(ctx).get(key) is None for key in (
        "_coffee_claim_point","_coffee_before","_coffee_refresh","_coffee_result","_coffee_prepared",
        "_coffee_delivered","_reward_quote"))


def _failed_balance(ctx,ticket,*,checks=None):
    """本次双帧同时核实零道具失败和可读行程。恢复时重取相邻帧，不用旧余额推断是否付费。"""
    checks=checks or ReadChecks(ctx)
    while time.monotonic()<checks.deadline:
        previous=None
        image=None
        for image in retrying.samples(ctx,attempts=2,pause=.10,notify_after=2,observe_only=True,
                                      deadline=checks.deadline):
            checks.verify(ctx)
            if (ctx.focus_epoch!=ctx._quote_epoch or ticket.owner!=ctx.ledger.owner
                    or ticket.owner!=ctx.energy_session.key or not _unclaimed(ctx)):
                return None
            if checks.origin.ticket is None:
                if (vars(ctx).get("_failed_coffee_ticket") is not ticket
                        or vars(ctx).get("_failed_coffee_balance") is None
                        or ticket in ctx.ledger.pending() or ctx._payment is not None):
                    return None
            elif checks.origin.ticket is not ticket or ctx._payment is not ticket or ctx._sent is not True:
                return None
            if image is None or image is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
                break
            page=vision.recognized(image).safe()
            if page.blocking_notice() or page.has("领取","购买","放弃","消耗","是否","支付","营业完成"):
                incidents.signal(ctx,"receipt",frame=image,pending=True)
                return None
            observed=balance(image)
            if observed is None or not _zero_failure(page,image):
                break
            if (previous and previous[0] is not image and previous[1]==observed
                    and previous[2]==ctx.focus_epoch):
                checks.verify(ctx)
                if image is not ctx._frame or previous[2]!=ctx.focus_epoch or ctx.frame_epoch!=ctx.focus_epoch:
                    break
                return observed if time.monotonic()<checks.deadline else None
            previous=image,observed,ctx.focus_epoch
        if not checks.reread(ctx,"receipt",image,pending=True):
            break
    return None


def exit_failure(ctx,*,settled=None):
    """结清后继续使用同一动作的剩余重读次数。始终只核实左侧退出，重新挑战没有输入权限。"""
    from modules.coffee import coffee_series
    from modules.recovery import menu_recovery
    ticket=vars(ctx).get("_failed_coffee_ticket")
    value=vars(ctx).get("_failed_coffee_balance")
    if ticket is None or value is None:
        raise RuntimeError("没有本次失败结算凭据，未退出")
    if settled is not None:
        original=settled.origin
        ctx.check()
        if (original.ticket is not ticket or original.start[1:]!=(ctx.task_id,ctx.delivered)
                or not ctx.same_read_scope(original.start[0],original.epoch)
                or settled.phase!=ctx.phase or ctx.coffee_ticket is not None or ctx._payment is not None):
            raise RuntimeError("失败回执与当前窗口或原票不符，未退出")
        # 结清后的移动只延续同一未领事实，接下来重新获取两帧余额、零道具与实测左侧按钮。
        sync_round(ctx)
        if not ctx.same_window_after_shift(original.start[0],original.epoch):
            raise RuntimeError("失败页尚未取得原窗新画面，未退出")
    ctx.phase="coffee_failure"
    sent=ctx.delivered
    checks=ReadChecks(ctx,settled.deadline if settled is not None else None)
    if settled is not None:
        # 结清改变了票据与阶段，不是一次游戏输入。保留原截止和已用次数，重新绑定已结清凭据。
        checks.number=settled.number
    while True:
        value=_failed_balance(ctx,ticket,checks=checks)
        if value is None:
            incidents.signal(ctx,"receipt",pending=True,action="退出")
            raise RuntimeError("没有核实失败页及余额，保留现场")
        ctx._failed_coffee_balance=value
        press=Press.before(ctx)
        current=failure_button(ctx._frame)
        if current and menu_recovery.try_exit(ctx,(current.x,current.y)):
            break
        # 公共层仅在确证没有发出输入时返回假，不为临按另开五轮。
        if not checks.reread(ctx,"motion",vars(ctx).get("_frame"),action="退出"):
            raise RuntimeError("失败页退出按钮始终未核实，未再次输入")
    if ctx.delivered!=sent+1 or not coffee_series._back_to_list(ctx,ticket.level,failed=True,press=press):
        raise RuntimeError("本局未达标，已发出退出，尚未确认原营业列表，未重打")
    ctx._failed_coffee_balance=None
    ctx._failed_coffee_ticket=None
    ctx._coffee_failed_closed=ticket
    ctx.log("营业失败，已核实零道具且未领取，已回原列表")
    return value


def settle_failure(ctx,frame,*,checks=None):
    """仅处理本轮开局且游戏明确显示失败、未扣点的收据。接手与历史记录一律不处理。"""
    from modules.management.resources import receipts
    if sync_round(ctx):
        frame=None
    ticket=vars(ctx).get("coffee_ticket")
    if (not isinstance(ticket,receipts.Ticket) or ticket.name not in receipts.COFFEE
            or ticket is not vars(ctx).get("_payment") or vars(ctx).get("_sent") is not True
            or ticket not in ctx.ledger.pending() or ticket.owner!=ctx.ledger.owner
            or ctx.focus_epoch!=vars(ctx).get("_quote_epoch") or not _unclaimed(ctx)):
        return False
    authorize(ctx,ticket)
    checks=checks or ReadChecks(ctx)
    # 平移、暗帧或终页按钮淡入只撤销当前帧，不取代原票。核号后仍须另取两张零道具实读。
    while True:
        checks.verify(ctx)
        if frame is not None and frame is ctx._frame and ctx.frame_epoch==ctx.focus_epoch:
            page=vision.recognized(frame).safe()
            if failed(page):
                break
            if page.blocking_notice() or page.has("营业完成","购买","消耗","领取","支付","放弃"):
                incidents.signal(ctx,"receipt",frame=frame,pending=True)
                return False
        if not checks.reread(ctx,"receipt",frame,pending=True):
            return False
        frame=retrying.observe(ctx)
    if ctx.energy_session.verify_account(ctx)!=ticket.owner:
        return False
    # 核号后重新核对两张零道具失败页。只有本局从未进入领取提交时才能关闭开局占位。
    while True:
        value=_failed_balance(ctx,ticket,checks=checks)
        if value is None or ctx.focus_pending.is_set() or ctx.focus_epoch!=ctx._quote_epoch or not _unclaimed(ctx):
            return False
        current=ctx._frame
        checks.verify(ctx)
        if time.monotonic()>=checks.deadline:
            return False
        if current is ctx._frame and ctx.frame_epoch==ctx.focus_epoch:
            break
        if not checks.reread(ctx,"motion",current,pending=True):
            return False
    authorize(ctx,ticket)
    receipts.check_day(ctx,ticket)
    ctx.ledger.finish(ticket,"failed")
    ctx._failed_coffee_balance=value
    ctx._failed_coffee_ticket=ticket
    ctx._coffee_opened=None
    ctx.coffee_ticket=ctx._payment=ctx._reward_delivery=None
    if (record:=vars(ctx).get("run_record")) is not None:
        record.pending.discard(ticket.stamp)
    ctx.log("营业未达标，已确认本局零道具、未发领取，未扣点")
    return True


def shop_exit(frame,*,point=None):
    """只接离店问句的原文返回和退出，实际右按钮由当前画面决定。"""
    page=_question(frame,shop=True)
    if not page:
        return None
    button=page.labels[3]
    if point is None:
        return button.x,button.y
    # 只认可新图中同一实测退出文字覆盖的原请求点，移出时不得把旧点换成新中心。
    x,y,r,b=button.bounds
    return point if x<=point[0]<r and y<=point[1]<b else None


def _city_loading(frame):
    return vision.loading_card(frame,"重归白银城")


@locate.memo_frame
def workshop_loading(frame):
    """开局慢读盘时只查插画文字或进度环，不在插画上寻找货架，也不耗用订单重试。"""
    return vision.loading_card(frame,"咖啡工坊")


def return_city(ctx):
    """从已按过一次工坊返回的状态接续。仅确认一次离开列表，然后等待真实城市，不多按返回键。"""
    from modules.session.navigation import affairs
    from modules.combat import duel
    from modules.recovery import menu_recovery
    start=time.monotonic()
    deadline=min(ctx.end,start+120)
    sent=False
    press=None
    repeated=False
    pointer_checked=False
    checks=ReadChecks(ctx,deadline)
    loading=False
    last_transition=start

    def sample():
        """只有截屏器明确的暗场和已知加载画面可免耗重读次数。窗口、急停与原总时限始终有效。"""
        nonlocal loading,last_transition
        frame=duel.sample(ctx)
        checks.verify(ctx)
        if frame is None:
            last_transition=time.monotonic()
            return None
        if _city_loading(frame):
            if not loading:
                ctx.log("离店后正在加载白银城，等待城市界面")
            loading=True
            last_transition=time.monotonic()
            return None
        return frame

    while time.monotonic()<deadline:
        checks.verify(ctx)
        sampled_at=time.monotonic()
        frame=sample()
        if frame is None:
            ctx.wait(.20 if loading else .09)
            continue
        # 峰值预览可能直接退到柜台，此时无需离店对话。原游戏的完整探索标志比残留的页面背景优先。
        if not loading and not sent and vision.exploration(frame) and vision.clear_frame(frame):
            data=affairs._scan(ctx,frame)
            if data and data[0].world() and not data[0].blocking_notice():
                checks.verify(ctx)
                if frame is ctx._frame and ctx.frame_epoch==ctx.focus_epoch:
                    # 列表返回是 Esc，送达由导航校验。此处没有离店左键需要核销。
                    ctx.log("已从营业列表回到探索画面，无需再点退出")
                    return data
        # 一旦见到加载页，离店已在进行。后续即使残留旧按钮，也只核实城市，不再申请退出补点。
        if (not loading and sent and press and not repeated and checks.number<=retrying.MAX_RETRIES
                and time.monotonic()-press.at>2.4 and (point:=shop_exit(frame))):
            clicks.failed(ctx,"back",frame=frame,action="退出",same_page=True)
            press.verify(ctx,frame)
            ctx.wait(.09)
            newer=sample()
            if newer is None:
                ctx.wait(.09)
                continue
            press.verify(ctx,newer)
            point=shop_exit(newer)
            if not point:
                if not checks.reread(ctx,"back",newer,action="退出"):
                    break
                continue
            if press.epoch!=ctx.focus_epoch:
                if not checks.reread(ctx,"motion",newer,action="退出",can_repeat=False):
                    break
                continue
            press=press.repeat_navigation(ctx,newer,"exit",point,deadline)
            repeated=True
            checks=ReadChecks(ctx,deadline,observe_result=True)
            ctx.wait(.6)
            continue
        if not loading and not sent and (point:=shop_exit(frame)):
            ctx.phase="coffee_shop_exit"
            if checks.phase!=ctx.phase:
                checks=ReadChecks(ctx,deadline)
            epoch=ctx.frame_epoch
            ctx.wait(.075)
            fresh=sample()
            if fresh is None:
                ctx.wait(.09)
                continue
            point=shop_exit(fresh)
            if ctx.frame_epoch!=epoch or not point:
                # 确认弹窗仍可能正在淡入，此时还没有按退出。放弃这一帧即可。
                if time.monotonic()-checks.origin.at>=1.5 and not checks.reread(ctx,"back",fresh,action="退出"):
                    break
                ctx.wait(.06)
                continue
            press=Press.before(ctx)
            sent=menu_recovery.try_exit(ctx,point)
            if not sent:
                if not checks.reread(ctx,"motion",fresh,action="退出"):
                    raise RuntimeError("离开工坊的提示持续变化，未确认退出")
                continue
            checks=ReadChecks(ctx,deadline,observe_result=True)
            ctx.log("已按离开工坊，等待城市画面")
            ctx.wait(.6)
            continue
        # 列表退出提示淡入后，游戏指针可能仍遮住右侧“退出”。仅在首次点击前让公共层避让一次。
        # 避让不等于确认，丢弃当前帧，下一轮仍须两帧完整四处原文和原控制器临按核验。
        if not loading and not sent and not pointer_checked:
            if sampled_at-start<.6:
                ctx.wait(.08)
                continue
            pointer_checked=True
            if menu_recovery.clear_shop_pointer(ctx,frame) or frame is not ctx._frame:
                ctx.wait(.08)
                continue
        # 第一帧可能只有“是否”，不要把工坊自己的过渡弹窗交给通用导航去否决。
        # 无确认页时只核对城市。已发后的补点须满足公共资格及新弹窗检查。
        if not loading and not sent and time.monotonic()-start<6:
            ctx.wait(.08)
            continue
        # 离店正文已出现但四锚点不全时仍属本步骤，不能将未读全的弹窗交给通用城市导航。
        from modules.coffee.coffee_menu import menu_page
        view=menu_page(vision.recognized(frame),frame).safe() if not loading else None
        if view and (view.has("是否退出咖啡工坊") or
                     any(t.text=="结束经营" and position.inside(t.x,t.y,(884,393,1034,443))
                         for t in view.labels) or
                     locate.local_text(frame,("结束经营",),(884,393,1034,443),similar=False) or
                     locate.local_text(frame,("是否退出咖啡工坊？","是否退出咖啡工坊?"),(767,504,1158,557),similar=False)):
            if view.has("购买","支付","消耗","行程","领取","当前的日常营业关卡","是否结束","重新挑战"):
                clicks.failed(ctx,"blocked",frame=frame,pending=True)
                raise RuntimeError("出现其他经营提示，未继续离店")
            if time.monotonic()-checks.origin.at>=2.4 and not checks.reread(ctx,"back",frame,action="退出"):
                break
            ctx.wait(.1)
            continue
        data=affairs._scan(ctx,frame)
        if data and data[0].world() and not data[0].blocking_notice():
            checks.verify(ctx)
            if frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
                continue
            if sent:
                confirm_press(ctx,frame,"coffee_shop_exit")
            return data
        if time.monotonic()-max(checks.origin.at,last_transition)>=6 and not checks.reread(ctx,"back",frame,action="退出"):
            break
        ctx.wait(.11)
    clicks.failed(ctx,"back",action="退出")
    raise RuntimeError("暂未读到城市画面，未再操作")


_REVENUE_BOX=(1781,40,1873,84)


def _banknote_number(frame):
    """动画背景使全行检测漏掉营收时，由纸币图标定位后面的完整数字。只读营收，不参与结算报价。"""
    import cv2,numpy as np
    # 原窗 1080p 实测两位时纸币前片约 41×24、后片约 42×29，右侧留空再出现整行数字。
    # 图标与数字随位数共同平移，先在所有方向留足查找余量，不能固定在“60”的原点。
    l,t,r,b=position.expand((1704,28,1898,100))
    ink=np.uint8(frame[t:b,l:r].min(axis=2)>148)
    blobs=cv2.connectedComponentsWithStats(ink)[2][1:].tolist()
    found=[]
    for x,y,w,h,n in blobs:
        if not (34<=w<=49 and 19<=h<=32 and .46*w*h<=n<=.86*w*h):
            continue
        backs=[(u,v) for u,v,a,d,size in blobs if 33<=a<=51 and 21<=d<=37
               and 3<=x-u<=15 and 4<=y-v<=17 and .05*a*d<=size<.36*a*d]
        if len(backs)!=1:
            continue
        # 只接受纸币紧邻的一组完整数字。额外百位或与背景粘连的亮块不能被裁掉。
        glyphs=sorted((u,v,a,d) for u,v,a,d,size in blobs if u>=x+w and u<x+w+118
                      and 2*(min(v+d,y+h)-max(v,y))>=min(d,h) and size>=28 and d>=13)
        if not glyphs or len(glyphs)>4 or not 7<=glyphs[0][0]-x-w<=25:
            continue
        if (any(not 4<=a<=23 or not 19<=d<=33 for u,v,a,d in glyphs)
                or any(not 0<=nxt[0]-old[0]-old[2]<=11 for old,nxt in zip(glyphs,glyphs[1:]))):
            continue
        left=l+glyphs[0][0]
        right=l+glyphs[-1][0]+glyphs[-1][2]
        top=t+min(v for u,v,a,d in glyphs)
        bottom=t+max(v+d for u,v,a,d in glyphs)
        if not position.inside((left+right)//2,(top+bottom)//2,_REVENUE_BOX):
            continue
        boxes=tuple((left-d,top-d,right+d,bottom+d) for d in (2,4,6,7)
                    if left-d>0 and top-d>0 and right+d<1920 and bottom+d<1080)
        if len(boxes)<2:
            continue
        words=locate.review_numbers(frame,boxes,vision.words_at(frame,*boxes),r"[0-9]+",.55,single=.49)
        numbers=[text for s,q in words if q>=(.49 if len(glyphs)==1 else .55)
                 and (text:=vision.decimal_text(s)).isascii() and text.isdigit()]
        if (numbers and len(set(numbers))==1 and len(numbers[0])==len(glyphs)
                and str(int(numbers[0]))==numbers[0]):
            found.append(numbers[0])
    return found[0] if len(found)==1 else None


@locate.memo_frame
def revenue(frame):
    """只为记录营收和外观相同的相邻订单读数字，不参与结算行程、消费或票价判定。"""
    found=[]
    for label in vision.measured_labels(frame,_REVENUE_BOX):
        value=vision.decimal_text(label.text)
        if (label.confidence>=.55 and value.isascii() and value.isdigit() and len(value)<=4
                and str(int(value))==value):
            found.append(int(value))
    if len(found)==1:
        return found[0]
    # 纸币与数字被识为一个词，或整行缺失时才补识别纸币右侧的数值。
    text=_banknote_number(frame)
    return int(text) if text else None


def note_cup(ctx,frame,cups,*,handoff):
    """换单已由制作台确认。每次交杯凭据只记一次，营收跳字不清空已核实的杯数。"""
    ticket=vars(ctx).get("coffee_ticket")
    if (not handoff or handoff.ticket is not ticket or ctx.delivered<=handoff.start[2]
            or ticket is None or ticket is not vars(ctx).get("_coffee_first")
            or frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set()):
        return False
    if cups!=vars(ctx).get("_coffee_chain",0)+1:
        return False
    ctx._coffee_chain=cups
    amount=revenue(frame)
    if amount is not None:
        ctx._coffee_score=amount
    ctx.log(f"实读营收 {amount if amount is not None else '暂未读清'} · 已确认换单 {cups} 杯")
    return cups>=5


def streak(ctx,page,frame):
    """本次新开三星第七关已完成五次交单并换到新客，才可进入提前结束面板。"""
    from modules.coffee import barista
    ticket=vars(ctx).get("coffee_ticket")
    return bool(vars(ctx).get("_fast_perfect") is True and ctx.task_id in ("fast","daily_plan")
                and ticket and ticket.name=="fast" and ticket.level==7 and ticket is vars(ctx).get("_payment")
                and ticket is vars(ctx).get("_coffee_first") and vars(ctx).get("_sent") is True
                and vars(ctx).get("_coffee_chain",0)>=5 and barista._stage(page)=="咖啡豆")


@locate.memo_frame
def heat_page(frame):
    """用工序、倒计时和火候刻度判页，不识别或定位空格控件。"""
    import re
    import numpy as np
    # 控制表位于屏幕偏右，加载或切换页面时通常缺少整列深色底。
    move=station.rail(frame)
    column=locate.area(frame,(1271,310,1286,753),move)
    if column is None or np.mean(column[::4,::3].max(axis=2)<65)<.65:
        return None
    # 配料页切到布粉时，左下步骤可能一直保留旧字样。先读槽边的精确火候提示，与横线高度交叉验证。
    try:
        goal,_=heat_level(frame)
    except (HeatMoving,vision.TimedOverlay):
        return None
    if 315<=goal<=756:
        zones=[position.shift(box,*move) for box in ((1325,goal-22,1452,goal+22),(1320,goal-18,1451,goal+20))]
        labels=vision.words_at(frame,*(box for box in zones if box),(910,26,1009,78))
        named=len(labels)==3 and any(vision.page_word(
            *locate.review_word(frame,box,row,("精确火候",)),("精确火候",)) for box,row in zip(zones,labels[:2]))
        if (named and re.fullmatch(station.CLOCK,vision.decimal_text(labels[2][0]))) or station.timer(frame):
            # 已证实计时器。只有原框缺字或实际移动到原视区外才补测一次，取样中心不作落点。
            if named and 1300<=1384+move[0]<=1468 and 298<=goal+move[1]<=780:
                return vision.Page((vision.Label("精确火候",1384+move[0],goal+move[1],sample=zones[0]),))
            exact=locate.local_text(frame,("精确火候",),(1320,goal-26,1456,goal+26))
            if exact:
                return vision.Page((exact,))
    if station.timer(frame):
        title=locate.local_text(frame,("布粉",),(32,845,165,913))
        if title:
            return vision.Page((title,))
    return None


class HeatMoving(RuntimeError):
    """当前帧火候目标尚未出现或有重影。只允许重新观察，不处理任何已经发出的输入。"""


# 1080p 既有持键策略在目标前 26 个槽内像素松键。临按的目标对齐也以此带宽为依据。
HEAT_LEAD=26


@locate.memo_frame
def heat_level(frame):
    """读取温度表上的目标线和加热区上缘。表空时以最低位置返回，弹窗、读数冲突或过暗均停止。"""
    import cv2
    import numpy as np
    vision.require_frame(frame)
    # 国服实机槽口在 280 至 798 行，中央刻度由浅色细线和背景白带组成。
    move=station.rail(frame)
    track=locate.area(frame,(1264,288,1293,786),move)
    flame=locate.area(frame,(1268,286,1288,791),move)
    if track is None or flame is None:
        raise HeatMoving("火候竖槽位置有歧义，未继续按键")
    gray=cv2.cvtColor(track,cv2.COLOR_BGR2GRAY)
    dark=gray.mean(axis=1)
    white=gray.min(axis=1)
    stable=np.flatnonzero((white>68)&(dark>99))
    if not len(stable) or stable[-1]-stable[0]>25:
        raise HeatMoving("火候刻度尚未稳定，已松开")
    goal=288+int(np.median(stable))
    colors=flame.astype(np.int16)
    blue,green,red=cv2.split(colors)
    heated=np.flatnonzero(((red>145)&(red-green>40)&(red-blue>45)).sum(axis=1)>=11)
    return goal,286+int(heated[0]) if len(heated) else 792

