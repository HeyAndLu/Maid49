"""国服 1080p 事务入口。固定标定只限定搜索范围，输入点由本帧文字与所属控件决定。"""
from dataclasses import replace
from functools import wraps
import math
import threading
import weakref
from modules.control.vision import position, vision


# 每行是实机标签中心、两个半径和允许的完整读数。本机文字模型经常把弈读成奔，仅在红藤原位允许。
VINE=("红藤秘弈","红藤秘奔")
CAFE=("咖啡工坊",)
MENU=((558,482,58,20,("待办事项",)),(451,600,58,21,("城中动向",)),
      (778,600,58,20,("阶段计划",)),(1578,600,49,14,("线索板",)),(451,482,55,20,("城中大事",)))
HUB=((159,66,58,22,("城中动向",)),(962,404,59,18,("万能事务",)),(517,588,44,24,("地产",)),
     (1402,588,76,19,("内幕交换",)),(960,990,51,14,("知名度",)))
CARDS=((148,51,50,14,("城中动向",)),(159,80,58,17,("万能事务",)),(184,785,72,28,CAFE),
       (488,785,116,28,("皇家骑术竞技赛",)),(790,785,72,28,VINE),(1094,785,106,27,("侦破高危人员",)))
# 场地 HUD：咖啡是室内，右侧有抓取和观察。牌桌在爵区，右侧为观察、冲刺与轮盘。
INDOOR=((1838,106,20,14,("Alt",)),(1826,912,22,14,("抓取",)),(1826,953,22,14,("观察",)))
OUTDOOR=((1838,106,20,14,("Alt",)),(1826,910,22,14,("观察",)),(1792,955,20,17,("冲刺",)),
         (1778,1037,41,14,("功能轮盘",)))


def _travel(names):
    """地图右侧地名按文字宽度分别取框，左侧列表必须为同名，且都要读到奖励预览和快速移动。"""
    title=(1464,64,70,23) if names==VINE else (1480,64,66,23)
    return ((*title,names),(150,157,78,21,("相关活动地点",)),(172,272,60,25,names),
            (1432,802,57,19,("奖励预览",)),(1618,990,63,24,("快速移动",)))


# 只给固定、有多处互相独立标志的导航加速，不用于开局、结算或任何领取操作。
PLAN={
    # 日常从同一张菜单或棋盘打开。预读只加快导航，领取始终由目标页复核。
    "pass_menu":(5,(*MENU,(1466,482,62,18,("侦探行令",)))),
    "stage_menu":(2,MENU),"news_menu":(4,MENU),"estate_card":(2,HUB),
    "activity_hub":(1,MENU),"affairs":(1,HUB),"coffee_card":(2,CARDS),"vine_card":(4,CARDS),
    "coffee_travel":(4,_travel(CAFE)),"vine_travel":(4,_travel(VINE)),
    "coffee_walk":(0,((841,424,63,25,CAFE),*INDOOR)),
    "vine_walk":(0,((943,305,64,22,VINE),*OUTDOOR)),
    "coffee_open":(0,((1102,564,48,20,CAFE),*INDOOR,(1778,1037,41,14,("功能轮盘",)))),
    "vine_open":(0,((1102,564,48,20,VINE),*OUTDOOR)),
}


# 这些入口只打开页面，标定只用于搜索控件。进本、交互、领取和购买不走菜单路径。
FIXED=frozenset(("activity_hub","estate_card","pass_menu","stage_menu","news_menu","affairs","coffee_card","vine_card"))


def _box(row):
    x,y,w,h,_=row
    return x-w,y-h,x+w,y+h


# 公共补读接受“至少”，普通页实际要求“大于”。取下一个浮点数，使恰好六十分仍可补读。
READ_MIN=math.nextafter(vision.PAGE_SCORE,1.)


def confirm_plain(frame,item):
    """仅补已定位的普通弱字。原文已清楚时不要求第二种裁剪也能完整读出。"""
    if not item or not item.bounds or not item.text:
        return None
    if vision.PAGE_SCORE<item.confidence<=1:
        return item
    l,t,r,b=item.bounds
    if not (0<l<r<frame.shape[1] and 0<t<b<frame.shape[0]):
        return None
    # 靠右或底边时只裁去额外留白，不因外侧缺几像素而同时丢失另外三边的笔画。
    boxes=tuple(dict.fromkeys((max(0,l-d),max(0,t-d),min(frame.shape[1],r+d),min(frame.shape[0],b+d))
                              for d in (1,2,4,5,6,8)))
    if len(boxes)<2:
        return None
    # v6 已在实测框补读过。附加留白只交公共批读，不能给每种留白强制再跑一次。
    readings=vision.words_at(frame,*boxes)
    if any(text and text!=item.text and q>vision.PAGE_SCORE for text,q in readings):
        return None
    scores=[q for text,q in readings if text==item.text and vision.PAGE_SCORE<q<=1]
    return replace(item,confidence=min(scores)) if len(scores)>=2 else None


def plain_label(page,names,area,*,frame=None):
    """仅供导航原文。页面及同栏证据由调用处核实，不能用于金额、领取、登录或确认。"""
    # 未登记为模糊页名的短词也可复核完整原文，不能放宽为相似词。弱的同名项仍计入歧义。
    labels=page.labels if page is not None else vision.measured_labels(frame,area)
    hits=[v for v in labels if v.text in names and position.inside(v.x,v.y,area)]
    if page is None and not hits:
        # 保留既有的错字重定位。只在已检测到、与原词接近的小框内重认，必须读回原文。
        hits=[checked for v in labels if
              (checked:=vision.ocr_review.measured(frame,v,names,minimum=READ_MIN)).text in names]
    if len(hits)!=1 or not hits[0].bounds:
        return None
    item=hits[0]
    if page is None:
        l,t,r,b=vision.text_area(area)
        x,y,u,v=item.bounds
        if not (l<x<u<r and t<y<v<b):
            return None
    if frame is not None and item.confidence<=vision.PAGE_SCORE:
        item=vision.ocr_review.measured(frame,item,names,minimum=READ_MIN)
    return item if vision.PAGE_SCORE<item.confidence<=1 else None


def _read_mark(frame,row,*,heading=False):
    """从原区两轴各 150 像素内取唯一实测标签。普通标题可以容错，活动、行名和按钮须原文。"""
    names=row[-1]
    core=_box(row)
    if row in MENU[:3]:
        # 固定框只做快读。重新定位时和待办核号共用两行实测范围，不能再裁掉端点。
        from modules.session.preflight import arrival
        core=arrival._AGENDA if row==MENU[0] else dict(arrival._LOWER)[names[0]]
    initial=(vision.local_label(frame,names,core,heading=True)
             if heading and all(n in vision.PAGE_WORDS for n in names)
             else plain_label(None,names,core,frame=frame))
    if initial or row not in HUB:
        return initial
    # 城中动向棋子有扫光。首读缺笔时按实际标题和周围留白重新查找。
    # 先保留完整搜索区的弱候选，再按原字条和相邻带补定位，取景不提供按点。
    candidates=[v for v in vision.measured_labels(frame,core) if v.text in names]
    if len(candidates)>1:
        return None
    if candidates:
        a,c,x,y=candidates[0].bounds
        outer=vision.text_area(core)
        if not outer[0]<a<x<outer[2] or not outer[1]<c<y<outer[3]:
            return None
    l,t,r,b=core
    areas=((l-64,t-56,r+64,b+56),position.expand(core))
    for left,top,right,bottom in areas:
        box=max(0,left),max(0,top),min(1920,right),min(1080,bottom)
        for mark in vision.sections(frame,(box,)).labels:
            if mark.text not in names or not mark.bounds or not position.inside(mark.x,mark.y,core):
                continue
            a,c,x,y=mark.bounds
            if not box[0]<a<x<box[2] or not box[1]<c<y<box[3]:
                continue
            if candidates and not mark.same_detection(candidates[0]):
                return None
            if not candidates or mark.confidence>candidates[0].confidence:
                candidates=[mark]
        if candidates:
            checked=vision.ocr_review.measured(frame,candidates[0],names,minimum=READ_MIN)
            if vision.PAGE_SCORE<checked.confidence<=1:
                return checked
    if candidates:
        # 局部模型未补齐时保留原有 v3 留白互证，只校正已经看见的同一实测词。
        return confirm_plain(frame,candidates[0])
    return None


def card_name(label):
    """只归一已知红藤卡的弈、奔两种整词，保留本次实测框、置信度和同列复核。"""
    return replace(label,text=VINE[0]) if label and label.text==VINE[1] else label


def probe(frame,actions):
    """普通菜单快读页名，真实落点必须取本帧的实测标签。移动和快传只提示整页识别。"""
    if frame is None or frame.shape!=(1080,1920,3):
        return None
    hits=[]
    for action in actions:
        if action not in PLAN:
            continue
        index,rows=PLAN[action]
        if action in FIXED:
            if action=="affairs":
                label,_=_affairs_entry(frame)
            elif action in ("coffee_card","vine_card"):
                label=card_label(frame,action)
            else:
                anchor=rows[0 if index else 1]
                text,q=vision.words_at(frame,_box(anchor))[0]
                if not vision.page_word(text,q,anchor[-1]) and not _read_mark(frame,anchor,heading=True):
                    continue
                label=_read_mark(frame,rows[index])
            if label is not None:
                hits.append((action,card_name(label) if action=="vine_card" else label))
            continue
        # 非固定项只用于决定本帧是否值得立即复查。光效或半框漏字仍由 wait 的同帧整页路径处理。
        boxes=tuple(_box(row) for row in rows)
        if any(frame[t:b,l:r].std()<23 for l,t,r,b in boxes):
            continue
        # 原框只作预读，不指定每一格必须出现的词，避免过场底纹逐块触发补读。
        result=vision.words_at(frame,*boxes)
        if len(result)==len(rows) and all(text in row[-1] and vision.PAGE_SCORE<q<=1
                                          for (text,q),row in zip(result,rows)):
            hits.append((action,None))
    return hits[0] if len(hits)==1 else None


def _entry_clear(frame):
    """菜单文字可透过确认层。仅有目标时才补查同帧中央提示，不为此另取图或授权。"""
    page=vision.frame_page(frame)
    if page is None:
        # 覆盖 1080p 的确认正文和按钮。局部读取复用公共本帧缓存，临按新图仍须重核。
        page=vision.Page(vision.measured_labels(frame,(420,210,1490,900)))
    return not (page.safe().blocking_notice() or page.has("确认","取消","是否","点击空白","登录","验证","放弃"))


# 棋盘黑色标题条原位置约 x=838…1083，文字从 924 开始。左侧内区由 _bar_area 逐帧实测。
# 1920×1080 实机黑色名称条中心约 (184,785)。其上方是同一张首卡，点击中部，不依赖杯子装饰图。
COFFEE_BODY=(145,495,269,621)


def same_frame(measure):
    """同线程只共享最后一张只读原图的纯定位结果。附加参数只允许来自同帧的不可变标签元组。"""
    last=threading.local()
    @wraps(measure)
    def read(frame,*args):
        if frame is None or frame.flags.writeable:
            return measure(frame,*args)
        saved=getattr(last,"sample",None)
        if (saved and saved[0]() is frame and saved[1]==position.RADIUS
                and len(args)==len(saved[2]) and all(a is b for a,b in zip(args,saved[2]))):
            return saved[3]
        value=measure(frame,*args)
        last.sample=weakref.ref(frame),position.RADIUS,args,value
        return value
    return read


def card_label(frame,action):
    """活动页只定位本次要点的一张卡。其他卡可锁定、遮挡或缺字，不参与此卡判定。"""
    if action not in ("coffee_card","vine_card") or frame is None:
        return None
    mark=_card_label(frame,PLAN[action][0])
    return mark if mark and _card_clear(frame) else None


@same_frame
def _card_clear(frame):
    """卡片定位与按前确认共用本张原图的弹窗检查。"""
    return _entry_clear(frame)


@same_frame
def _card_label(frame,index):
    """共用实测页眉与本卡字框。完整页已读过就复用，缺哪项才局部补哪项。"""
    page=vision.frame_page(frame)
    if page is not None and (page.safe().dialog() or page.blocking_notice()
                             or page.has("确认","领取","是否","选择难度")):
        return None
    title,section,card=CARDS[0],CARDS[1],CARDS[index]
    def find(row):
        if page is not None:
            matches=[t for t in page.labels if position.inside(t.x,t.y,_box(row))
                     and vision.page_word(t.text,t.confidence,row[-1])]
            if len(matches)>1:
                return None
            if matches and matches[0].bounds:
                mark=matches[0]
                word=vision.page_word(mark.text,mark.confidence,row[-1])
                return mark if mark.text==word else replace(mark,text=word)
        return _read_mark(frame,row,heading=True)

    category=find(section)
    if not category:
        return None
    name=find(card)
    if not name or not name.bounds or name.y<=category.y:
        return None
    header=find(title)
    if not header or header.y>=category.y:
        return None
    return card_name(name)


@same_frame
def _coffee_body(frame,title):
    """页面标题、栏目和咖啡工坊字框已实测，按黑色名称条平移卡片内区。"""
    if not title or not title.bounds or title.text not in CAFE:
        return None
    dx,dy=title.x-CARDS[2][0],title.y-CARDS[2][1]
    l,t,r,b=COFFEE_BODY
    area=max(0,l+dx),max(0,t+dy),min(frame.shape[1],r+dx),min(frame.shape[0],b+dy)
    return area if area[0]<area[2] and area[1]<area[3] else None


def coffee_body(frame):
    """从本帧的工坊卡标题取得同一张卡的点击内区。"""
    if frame is None or frame.shape!=(1080,1920,3):
        return None
    return _coffee_body(frame,card_label(frame,"coffee_card"))


def control_point(frame,action,label=None):
    """复核本帧所属控件，返回实际按点或 None。棋盘点黑栏，咖啡点首卡实测内区。"""
    if action not in FIXED or frame is None or frame.shape!=(1080,1920,3):
        return None
    index,rows=PLAN[action]
    row=rows[index]
    vision.require_frame(frame)
    if action=="affairs":
        found,area=_affairs_entry(frame)
        if not found or not area or label and label.text!=found.text:
            return None
        l,t,r,b=area
        return (l+r)//2,(t+b)//2
    if action in ("coffee_card","vine_card"):
        found=card_label(frame,action)
    else:
        found=_read_mark(frame,row)
    if not found or label and card_name(label).text!=found.text:
        return None
    if action!="coffee_card":
        if action=="estate_card":
            if not hub(frame):
                return None
        elif action!="vine_card":
            if not _entry_clear(frame):
                return None
            # 临按重新核对本帧的另一行菜单锚点，同名按钮在别页不生效。
            anchor=_read_mark(frame,rows[0],heading=True)
            if not anchor or action in ("activity_hub","stage_menu") and anchor.y>=found.y:
                return None
        if label and label.bounds and found.bounds:
            l,t,r,b=found.bounds
            if l<=label.x<r and t<=label.y<b:
                return label.x,label.y
        return found.x,found.y
    area=_coffee_body(frame,found)
    if not area:
        return None
    l,t,r,b=area
    return (l+r)//2,(t+b)//2


def coffee_cards_unchanged(source,fresh,point=None):
    """点击位置须仍属于本帧同一张卡，卡名框中心无需重合。"""
    vision.require_frame(fresh)
    original=control_point(source,"coffee_card")
    if not original or point is not None and point!=original:
        return False
    area=coffee_body(fresh)
    return bool(area and area[0]<=original[0]<area[2] and area[1]<=original[1]<area[3])


def _bar_area(frame,anchor):
    """仅测本帧万能事务左侧深色条。坐标随文字移动，不能让取样框心代替实际黑栏。"""
    import numpy as np
    if not anchor or not anchor.bounds:
        return None
    # 实测 1080p 入口黑栏在文字左侧约 86 像素，原上下取样带高 15。
    # 标题已按原区独立定位，不把字框抖动又算成一次整页位移。
    x,y=anchor.x,anchor.y
    l,t,r,b=anchor.bounds
    left=max(0,x-(HUB[1][0]-838))
    right=min(l,x-(HUB[1][0]-924))
    half=max(5,min(10,(b-t)//3))
    top,bottom=max(0,y-half),min(frame.shape[0],y+half+1)
    width=right-left
    if width<3*14 or bottom-top<2*half:
        return None
    dark=frame[top:bottom,left:right].mean(axis=2)<110
    # 原左右两块取样宽 25 和 14，按实际空白宽度调整。中间也须有足够暗底，
    # 允许扫光造成少量断列，不能只看两端就在中间的亮色缺口按下。
    if min(dark[:,:min(25,width//3)].mean(),dark[:,-14:].mean())<.75:
        return None
    span=14
    smooth=np.convolve(dark.mean(0),np.ones(span)/span,mode="valid")
    good=smooth>=.75
    runs=np.flatnonzero(np.diff(np.pad(good.astype(np.int8),1))).reshape(-1,2)
    middle=[(int(a),int(z)) for a,z in runs if a+span//2<2*width/3 and z+span//2>width/3]
    if len(middle)!=1:
        return None
    a,z=middle[0]
    return left+a+span//2,top,left+z+span//2,bottom


@same_frame
def _affairs_entry(frame):
    """只确认城中动向页头、中央万能事务和实际黑栏。左右地标独立淡入，不影响该入口。"""
    vision.require_frame(frame)
    center=_read_mark(frame,HUB[1])
    if center is None:
        return None,None
    title,q=vision.words_at(frame,_box(HUB[0]))[0]
    if not vision.page_word(title,q,HUB[0][-1]) and not _read_mark(frame,HUB[0],heading=True):
        return None,None
    region=_bar_area(frame,center)
    if not region or not _entry_clear(frame):
        return None,None
    return center,region


def affairs_bar(frame,*,anchor=None,point=None):
    """临按再测同一黑栏。旧点离开内区时由原控制器重定位。"""
    if frame is None or frame.shape!=(1080,1920,3):
        return False
    mark,area=_affairs_entry(frame)
    if not mark or anchor is not None and mark.text!=anchor.text:
        return False
    return bool(area and (point is None or area[0]<=point[0]<area[2] and area[1]<=point[1]<area[3]))


def hub(frame):
    """同时供行程核号使用。保留棋盘标题、中央入口与左右两枚地标，缺字逐项在本帧重定位。"""
    if frame is None or frame.shape!=(1080,1920,3):
        return False
    vision.require_frame(frame)
    fields=HUB[:4]
    rows=vision.words_at(frame,*(_box(row) for row in fields))
    if len(rows)!=len(fields):
        return False
    def visible(i):
        word,q=rows[i]
        row=fields[i]
        return bool((word in row[-1] and vision.PAGE_SCORE<q<=1)
                    or (i!=1 and vision.page_word(word,q,row[-1]))
                    or _read_mark(frame,row,heading=i!=1))
    return all(visible(i) for i in range(len(fields))) and _entry_clear(frame)
