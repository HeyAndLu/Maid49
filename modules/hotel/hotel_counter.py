"""旅馆补给商店。开店、逐屏核价、查看详情与以本局入住招待券结算各有独立回读。"""
from modules.hotel import hotel_layout as layout
from modules.control.vision import position
from dataclasses import dataclass,replace
import re
import cv2
import numpy as np
from modules.hotel import hotel_vision as vision
from modules.hotel.hotel_actions import scroll_panel,click,confirm,stable,press
from modules.hotel.hotel_session import insist
from modules.recovery import incidents

# 本服 1080p 货架从 x121 起，每列相距 174，第一屏七列。价格的券标在各格中心左边约 23 像素。
COLS=tuple(121+174*i for i in range(7))
KINDS=('催化剂','礼宾卡','纪念品')
MONEY=r'[0-9]{1,5}|[0-9]{1,2},[0-9]{3}'
BUY_BUTTON=(1605,965,1718,1021)
BUY_PANEL=(1490,881,1790,1033)
# 房号紧跟在动作前缀后。开店、店内重塑的前缀本身有下划线，不能按第几个字段硬拆。
SHOP_STEPS=('shop_open_','goods_','shelf_','buy_','till_','reshape_shop_')
# 首次实机中同一格的徽及矢各被误读。统一商品别名，扣券前仍要核右栏同件和实测购买键。
ALIASES={'盾上家微':'盾上家徽','淬火的箭失':'淬火的箭矢','祈梦之署':'祈梦之罟','挥金如士':'挥金如土',
         # 货架实读“开幕鸣筑”，与礼宾卡 11101 同行匹配。仅补全字纠错，缺末字“开幕鸣”无效。
         '开幕鸣筑':'开幕鸣铳',
         # 右栏与原单为 2018，实收标题下六种边距都把「鸩」误读为「鸠」。
         '饮鸠之鞭':'饮鸩之鞭'}
# 同格出现振钻华、墨梦侵蚀。只用于小格候选，右侧大标题仍需独立核对目录原文。
# 珊梦侵蚀与实际相差较远，不采用该读法单独定名。噩梦侵蚀再遇首字误读仍须详情原文。
SHELF_SPELLING={'振钻华':'振钴华','墨梦侵蚀':'噩梦侵蚀','珊梦侵蚀':'噩梦侵蚀'}

@dataclass(frozen=True)
class Offer:
    """本店货架实读的商品和单价。翻页重找位置，右栏同名用于确认已选。"""
    kind:str
    name:str
    price:int
    x:int
    y:int
    level:str=''

@dataclass(frozen=True)
class UnsentQuote:
    """只在进入购买流程前有明确冲突时返回。改价交回规划，售罄或不足只暂缓本件。"""
    amount:int|None
    info:tuple

@dataclass(frozen=True)
class CounterPanel:
    """右侧购买区域一次读出的可见内容。金额可以缺读，券标仅用于定位货架。"""
    button:layout.Control|None
    anchor:tuple|None
    amount:int|None
    warning:str

def shop_index(step):
    """在整局、单步调查和离店处理中统一解出本次商店房号。非商店动作或损坏的记录不返回房号。"""
    prefix=next((p for p in (*SHOP_STEPS,'shopdone_') if step.startswith(p)),None)
    room=step[len(prefix):].partition('_')[0] if prefix else ''
    insist(re.fullmatch(r'[1-9][0-9]?',room),'没有可核实的商店房号')
    return int(room)

def number(votes):
    """同一值至少两框完全相同，禁止跳过冲突的数字或修补末位。"""
    reads=[s.replace(',','') for t,q in votes if q>.56 and re.fullmatch(MONEY,(s:=layout.word(t)))]
    return int(reads[0]) if len(reads)>=2 and len(set(reads))==1 else None

def rail_segment(frame,cx,top,stop,width):
    """在滑块两端沿同一条暗槽追踪。按实测轨道归一，避免把商品卡边缘当第二根滚动条。"""
    # 真实亮柄下端接 156 行暗槽。两侧背景随页面变亮，槽在同一行始终更暗。
    pad=max(5,width+1)
    if cx-pad-4<0 or cx+pad+4>frame.shape[1]:
        return None
    gray=cv2.cvtColor(frame[:,cx-pad-4:cx+pad+4],cv2.COLOR_BGR2GRAY).astype('int16')
    half=max(0,width//3)
    core=gray[:,pad+4-half:pad+5+half].mean(1)
    sides=np.minimum(gray[:,:4].mean(1),gray[:,-4:].mean(1))
    dark=cv2.morphologyEx((sides-core>4).astype('uint8').reshape(-1,1),
                          cv2.MORPH_CLOSE,np.ones((5,1),'uint8'))[:,0]
    gap=max(3,width)
    def contact(track):
        # 顶端和尾端处于抗锯齿过渡时容纳一个柄宽，之后必须有连续的暗轨。
        where=np.flatnonzero(track[:gap+1])
        if not where.size:
            return 0
        start=int(where[0])
        end=np.flatnonzero(track[start:]==0)
        return start+int(end[0]) if end.size else len(track)
    above,below=contact(dark[:top][::-1]),contact(dark[stop:])
    a,b=top-above,stop+below
    if (max(above,below)<max(12,width*3) or b<=a
            or not position.inside(cx,a,(1365,118,1365,127))
            or not position.inside(cx,b-1,(1365,997,1365,1010))):
        return None
    # 货架顶端、底端按本次实际轨道比例回填。旧进度中的格号与方向可以继续核实。
    return 127+round(above*871/(b-a)),997-round(below*871/(b-a))


@vision.frame_value
def bar(frame):
    """取货架独立滚动条的首尾。没有足够长的手柄时先按无滚动页处理。"""
    # 在商店标题标定的列表内搜索细长滑块。宽度、两侧暗边和连贯长度用于排除列分隔线。
    delta=layout.offset(frame,'列表')
    if delta is None:
        return None
    return bar_at(frame,delta)


def bar_at(frame,delta):
    """列表锚点已知时只看轨道本身，滚动中不重新识字。"""
    _,dy=delta
    l,t,r,b=position.expand((1356,118,1376,1010))
    tile=frame[t:b,l:r].min(2)
    mask=((tile>65)&(np.roll(tile,5,axis=1)<64)&(np.roll(tile,-5,axis=1)<64)).astype('uint8')
    mask[:,:5]=mask[:,-5:]=0
    # 奇数核居中，避免闭运算把手柄移下一行、令上沿自身变成下方查轨时的亮点。
    mask=cv2.morphologyEx(mask,cv2.MORPH_CLOSE,np.ones((5,1),'uint8'))
    candidates=[]
    tracks=[]
    uncertain=False
    for x,y,w,h,n in cv2.connectedComponentsWithStats(mask)[2][1:].tolist():
        if not (1<=w<=9 and 54<=h<=881 and n>=h*.78 and position.near(x+l+w//2,0,1365,0)):
            continue
        if y==0 or y+h>=b-t:
            continue
        rail=rail_segment(frame,x+l+w//2,y+t,y+t+h,w)
        if rail:
            tracks.append(rail)
            continue
        # 细边无实测暗轨时仍保留原有单候选路径。
        col=tile[:,x+w//2]
        high=np.flatnonzero(col[:y]>65)
        low=np.flatnonzero(col[y+h:]>65)
        start=int(high[-1])+1 if high.size else 0
        stop=y+h+int(low[0]) if low.size else len(col)
        origin=dy
        if abs(stop-start-(1010-118))<=max(8,w*2) and position.near(0,t+start,0,118):
            origin=t+start-118
        elif start==0 and low.size and position.near(0,t+stop,0,1010) and stop-start<892:
            origin=t+stop-1010
        elif stop==len(col) and high.size and position.near(0,t+start,0,118) and stop-start<892:
            origin=t+start-118
        top,bot=t+y-origin,t+y+h-1-origin
        if top<116 or bot>1013:
            # 轨道端部看不清时不能把真实滑柄当作无滚动条。
            if position.inside(x+l+w//2,y+t,(1356,118,1376,1010)):
                uncertain=True
            continue
        candidates.append((top,bot))
    if tracks:
        return tracks[0] if len(tracks)==1 else None
    if len(candidates)>1 or uncertain and not candidates:
        return None
    return candidates[0] if candidates else (0,0)

@vision.frame_value
def shop_title(frame):
    """离店和开店共用同一帧的商店标题与查看商品，不因券数和滚动条阻断离店。"""
    viewers=tuple('查看'+k for k in KINDS)
    # 原路径先为两处各读一遍实测行，再在已定位位置读三框。只补缺失的那一栏。
    for key,names,boxes in (
        ('列表',('商店',),((99,39,176,95),(99,46,173,89))),
        ('查看商品',viewers,((1446,34,1586,91),))):
        hit=layout.text_anchor(frame,key)
        if hit and hit.text in names and vision.page_score(hit.confidence):
            continue
        values=vision.words_at(vision.panel(frame,'开店'),*boxes,names=names)
        if not any(t in names and vision.page_score(q) for t,q in values):
            return None
    return True


@vision.frame_value
def header(frame):
    """开店及交易读取实际余额、货币图标与滚动位置。"""
    if not shop_title(frame):
        return None
    boxes=((1647,29,1720,94),(1640,34,1721,91),(1641,37,1725,84))
    funds=layout.number(frame,boxes,MONEY)
    amount=int(funds.replace(',','')) if funds else None
    if amount is None:
        return None
    slider=bar(frame)
    if slider is None:
        return None
    # local_value 已读完整的余额外框，复用公共层同帧同区域的检测，缺失才重找钱包。
    from modules.control.vision import vision as shared
    labels=[t for t in shared.measured_labels(frame,(1640,29,1725,94))
            if layout.word(t.text)==funds and position.near(t.x,t.y,1684,61)]
    wallet=((int(labels[0].x-1684),int(labels[0].y-61)) if len(labels)==1
            else layout.offset(frame,'钱包'))
    if wallet is None:
        return None
    emblem=layout.crop(frame,(1597,44,1640,87),('偏移',*wallet),required=True)
    if np.count_nonzero(emblem.max(2)>=191)<4 or emblem.std()<8:
        return None
    # 变长栏已由数值层核完整笔画和多框读数。检测框可含右侧加号的留白，不能再要求落入窄框。
    return amount,slider

def competing_action(panel):
    """图鉴查看、原格售罄与卖出确认是不同状态。仅识别实际交易控件和弹层，不据说明文字判操作。"""
    return any(t.bounds and re.fullmatch(r'(?:确认|批量|立即)?(?:出售|卖出|回收|变卖|换购)(?:商品|物品|所选)?',layout.word(t.text))
               for t in panel.labels)

def counter_overlay(frame):
    """标题与空白提示可能先后淡出。重塑说明仍在时也不能凭下层余额确认回店或回房。"""
    from modules.hotel.hotel_pages import offer_overlay
    return bool(offer_overlay(frame) or layout.offset(frame,'提示') is not None
                or layout.offset(frame,'重塑说明') is not None)


@vision.frame_value
def shell(frame):
    """商店外框与本次货币图标。即使选中商品售罄，滚动条和可售商品仍可用于核对。"""
    info=header(frame)
    if not info:
        return None
    # 柜台可能仍从获得页后方透出。标题或空白提示在时只核回执，不能把底页当作已返回。
    if counter_overlay(frame):
        return None
    panel=layout.expanded(frame,[(585,359,1317,725),(1401,760,1881,1033)])
    if (panel.dialog() or panel.blocking_notice() or competing_action(panel)
            or panel.has('确认购买','是否','取消','兑换','支付','精力','通关奖励','数量','合计','充值','确认消耗')):
        return None
    # 柜台排险已经读过购买区域。后续找货和购买共用原字，不重新识别这一块。
    purchase_labels(frame,panel)
    return info

def same_shelf(now,before):
    """余额严格相符，滑块只比较轨道内相对位置。进度小幅闪动不替代商品名、价格及格位。"""
    if not now or not before or now[0]!=before[0]:
        return False
    if not now[1][0] or not before[1][0]:
        return now[1]==before[1]
    return max(abs(a-b) for a,b in zip(now[1],before[1]))<=max(2,(before[1][1]-before[1][0])//150)


def price_boxes(x,y):
    """返回货架实测券标右侧同一价格的宽、紧、偏移三框，供规划和同帧补读。"""
    return (x-9,y-20,x+51,y+19),(x-14,y-16,x+48,y+16),(x-12,y-18,x+54,y+19)

def title_boxes(x,y):
    """以卡名中心为基准返回三种裁边，仅覆盖当前列。"""
    return (x-74,y-21,x+75,y+19),(x-63,y-15,x+67,y+18),(x-72,y-16,x+76,y+16)

def price(frame,x,y,*,votes=None):
    """读取券图标旁的本行单价，不从资料表或其他同价格补值。"""
    if votes is None:
        votes=vision.words_at(frame,*price_boxes(x,y))
    amount=number(votes)
    if amount is None:
        # 商品标价为图标右侧一行，先按同基线收窄，首组三框出现的数字冲突仍然保留。
        extra=vision.words_at(frame,(x-10,y-13,x+46,y+14),(x-7,y-14,x+43,y+15),(x-13,y-15,x+47,y+16))
        amount=number((*votes,*extra))
    if amount is None:
        return None
    # 三种裁边若已有两份相同数字且没有不同读数就采用。只读局内券，
    # 商品名、券标与盘点已齐，再检测数字框会切掉字边。实收和余券仍独立核账。
    return amount

def identity(votes,catalog,*,shelf=False):
    """同一实测框原文优先。只有原文都未命中时才从全部相近名里选唯一项。"""
    options=set()
    near=set()
    corrected=[]
    for t,q in votes:
        if q>.57:
            name=title_text(t)
            if shelf and name in SHELF_SPELLING:
                corrected.append(name)
            exact={(k,name) for k in KINDS if catalog.contains(k,name)}
            options.update(exact)
            if not exact and vision.page_score(q):
                similar=catalog.item_name(name)
                if similar:
                    near.update((k,similar) for k in KINDS if catalog.contains(k,similar))
    # 至少两个同格读数，不与任何完整目录名冲突。保留原始名参与否决，不能在多候选时任选。
    for raw in set(corrected)-{'珊梦侵蚀'}:
        name=SHELF_SPELLING[raw]
        if sum(SHELF_SPELLING[t]==name for t in corrected)>=2:
            options.update((kind,name) for kind in KINDS if catalog.contains(kind,name))
    result=options or near
    return next(iter(result)) if len(result)==1 else None

def title(frame,x,y,catalog,*,votes=None):
    """只读当前列的三种卡名框，不使用批量盘点的推断作为交易许可。"""
    if votes is None:
        votes=vision.words_at(frame,*title_boxes(x,y))
    item=identity(votes,catalog,shelf=True)
    if not item:
        # 金色和紫色格子在固定框下可能断笔，先在原格调整左右边界，再读去底窄行。
        more=vision.words_at(frame,(x-56,y-17,x+56,y+16),(x-50,y-14,x+50,y+13),(x-77,y-13,x+77,y+14))
        item=identity((*votes,*more),catalog,shelf=True)
        if not item:
            l,t,r,b=layout.clip(frame,(x-77,y-15,x+77,y+15))
            if r-l<32 or b-t<16:
                return None
            strip=frame[t:b,l:r].min(2)
            band=cv2.cvtColor(np.clip((strip.astype('int16')-139)*3,0,255).astype('uint8'),cv2.COLOR_GRAY2BGR)
            edges=vision.words_at(band,(1,0,r-l-1,b-t),(19,1,r-l-19,b-t-1),(29,0,r-l-29,b-t))
            item=identity((*votes,*more,*edges),catalog,shelf=True)
    return item

def ticket_center(frame,zone,anchor=None):
    """只从本帧右栏找独立券标。已读出价签行时按同行筛选，标志本身不授予付款许可。"""
    # 右栏整行实读为 180，文字检测框中心在 1639，券标实际为 1604..1623。
    # 券标外形约 20×18，上半白亮、下半偏金。只从同行实际票面截模板，数字位数变化不影响原点。
    if anchor:
        x,y=anchor
        l,t,r,b=layout.clip(frame,(x-105,y-23,x+12,y+24))
    else:
        # 取景留半个最大券宽和高度，边缘目标也要完整入镜。
        l,t,r,b=position.search_area(zone,padding=(15,14,15,14))
    strip=frame[t:b,l:r]
    if not strip.size:
        return None
    for threshold in (70,110,50):
        ink=(strip.max(2)>threshold).astype('uint8')
        ink=cv2.morphologyEx(ink,cv2.MORPH_CLOSE,np.ones((3,3),'uint8'))
        hits=[]
        for u,v,w,h,n in cv2.connectedComponentsWithStats(ink)[2][1:].tolist():
            cx,cy=l+u+w//2,t+v+h//2
            if (not 11<=w<=28 or not 10<=h<=26 or not .78<=w/h<=1.65 or not 0<n<.94*w*h
                    or not position.inside(cx,cy,zone)
                    or anchor and (not t+v<=y<=t+v+h or cx>=x)):
                continue
            icon=strip[v:v+h,u:u+w].astype('int16')
            blue,green,red=icon.transpose(2,0,1)
            if (np.count_nonzero(icon.max(2)>=155)<4 or
                    np.count_nonzero((red>blue+9)&(green>blue+3))<max(5,n//20)):
                continue
            hits.append((cx,cy))
        if len(hits)==1:
            return hits[0]


def purchase_labels(frame,panel=None):
    """原帧已判定柜台时直接用其文字。查看后的新帧只读实际购买区域。"""
    return layout.remember(frame,'商店购买区原字',lambda:(
        panel if panel is not None else layout.expanded(frame,(BUY_PANEL,))).labels)


@vision.frame_value
def counter_panel(frame):
    """购买键与同区提示共用一次局部检测。缺价不补读，只记录已有的清晰冲突。"""
    from modules.control.vision import vision as shared
    labels=purchase_labels(frame)
    buttons=[]
    amounts=[]
    warning=''
    anchor=None
    left,top,right,bottom=position.expand(BUY_PANEL)
    for label in labels:
        if not label.bounds:
            continue
        if label.text=='购买' and position.inside(label.x,label.y,BUY_BUTTON):
            buttons.append(label)
            continue
        l,t,r,b=label.bounds
        if not (left<l<r<right and top<t<b<bottom and vision.page_score(label.confidence)):
            continue
        text=layout.word(label.text)
        if '不足' in text:
            warning='招待券不足'
        elif '售罄' in text:
            warning='售罄'
            anchor=int(label.x),int(label.y)
        elif re.fullmatch(MONEY,text) and position.inside(label.x,label.y,(1622,899,1688,927)):
            amounts.append((int(text.replace(',','')),(int(label.x),int(label.y))))
    amount=None
    if not warning and amounts:
        values={value for value,_ in amounts}
        if len(values)==1:
            amount=amounts[0][0]
            if len(amounts)==1:
                anchor=amounts[0][1]
        else:
            warning='同栏价格冲突'
    button=None
    if len(buttons)==1:
        hit=buttons[0]
        l,t,r,b=hit.bounds
        if left<l<r<right and top<t<b<bottom and shared.literal_score(hit.text,hit.confidence):
            button=layout.measured(hit)
    return CounterPanel(button,anchor,amount,warning)


@vision.frame_value
def ticket_mark(frame):
    """只给左侧货架提供模板，付款不依赖右栏券标。"""
    # 「180 入住招待券不足」使券标从约 x1614 左移到 x1532。
    # 两种布局分别按全局范围定位，右侧上一件买不起时仍可继续查看左侧商品。
    regular=(1592,899,1622,927)
    shortage=(1511,899,1541,927)
    panel=counter_panel(frame)
    if panel.anchor:
        mark=ticket_center(frame,regular,panel.anchor)
        if mark:
            return mark
    return ticket_center(frame,shortage) or ticket_center(frame,regular)


def ticket(frame):
    """按该帧实际券心截取货架匹配模板，未找到时沿用无纹理空模板。"""
    mark=ticket_mark(frame)
    if not mark:
        return np.zeros((1,1,3),'uint8')
    cx,cy=mark
    return frame[cy-11:cy+10,cx-11:cx+11]

# 原匹配器用纵向 35 像素合并同一券标的局部峰，内核在所有列间复用。

@vision.frame_value
def sale_marks(frame):
    """提取当前可见的亮券标。暗色售罄格不读价，找到了券标却没认出字的格子不能消失。"""
    if not header(frame):
        return ()
    temp=ticket(frame)
    if temp.std()<8:
        return ()
    # 价格前的券标取自本帧。按整个货架找峰值，使用实际中心恢复行、名称和价格区域。
    l,t,r,b=position.expand((54,119,1304,1003))
    area=frame[t:b,l:r]
    peaks=cv2.matchTemplate(area,temp,cv2.TM_CCOEFF_NORMED)
    high=cv2.dilate(peaks,np.ones((35,35),'uint8'))
    ys,xs=np.where(np.isfinite(peaks)&(peaks>.605)&(peaks==high))
    found=[]
    for j in np.argsort(peaks[ys,xs])[::-1]:
        # 实测券标中心在格心左侧约 20，模板左侧留 11。四周留足名称、价格和选中框的空间。
        x,y=l+int(xs[j])+31,t+int(ys[j])+10
        # 同时容纳实际窄标题、单价、点击内区和至少一侧亮边。无需给首格强留 82 像素左边距。
        if not (x>=63 and x+67<=1920 and 63<=y<=1080-21 and any(position.near(x,0,c,0) for c in COLS)):
            continue
        if np.count_nonzero(frame[y-13:y+11,x-31:x-9].max(2)>=155)<4 or (frame[y-9:y+9,x-5:x+37].min(2)>164).sum()<10:
            continue
        if any(abs(u-x)<18 and abs(v-y)<17 for u,v in found):
            continue
        found.append((x,y))
    return tuple(sorted(found,key=lambda pair:(pair[1]//6,pair[0])))

def read_cells(frame,catalog,cells,known,check=None):
    """按位置成组读价与卡名。失败仅留空该格，价格与名称必须在同一画面同时读清。"""
    missing=[pair for pair in cells if pair not in known]
    # 每组最多四件，分别批读十二个同类小框。组间给急停和焦点检查机会。
    for start in range(0,len(missing),4):
        if check:
            check()
        part=missing[start:start+4]
        costs=vision.words_at(frame,*(b for x,y in part for b in price_boxes(x,y)))
        names=vision.words_at(frame,*(b for x,y in part for b in title_boxes(x,y-42)))
        for col,(x,y) in enumerate(part):
            sl=slice(col*3,col*3+3)
            cost=price(frame,x,y,votes=costs[sl])
            # 无可辨单价的候选不再做逐个去底识字。当前帧不清，交给下一帧同格复查。
            item=title(frame,x,y-42,catalog,votes=names[sl]) if cost else None
            if cost and item:
                # 商品角标的 Lv 既非已持有等级，也不参与预算，保留旧清单的空级别字段以兼容旧批。
                known[x,y]=Offer(*item,cost,x,y)

def cell(frame,item,catalog,*,check=None):
    """先在原格找亮券标和同类同名，货架移位再看原列余下位置。不用金额挑相邻格。"""
    local=[]
    rest=[]
    for x,y in sale_marks(frame):
        if not position.near(x,0,item.x,0):
            continue
        group=local if position.near(x,y,item.x,item.y) else rest
        group.append((x,y))
    for group in (local,rest):
        hits=[]
        for x,y in group:
            if check:
                check()
            if title(frame,x,y-42,catalog)==(item.kind,item.name):
                hits.append((x,y))
        if hits:
            return hits[0] if len(hits)==1 else None


def read_shelf(ctx,info):
    """按当前屏实读，缺格才比较第二帧的业务身份。"""
    last=None
    noted=set()
    def view(frame):
        """同屏第二帧仍有缺项，分开列明不可辨位置。不准把略过的格写成售罄或推断定价。"""
        nonlocal last
        cells=sale_marks(frame) if same_shelf(shell(frame),info) else ()
        if not cells:
            last=None
            return None
        known={}
        read_cells(frame,ctx.catalog,cells,known,ctx.check)
        missing=[p for p in cells if p not in known]
        # 价签位置漂移不产生一件新货。同屏同价的两格仍各占一项，绝不按价格合并。
        proof=ctx.focus_epoch,len(cells),tuple(sorted((v.kind,v.name,v.price) for v in known.values()))
        repeated=last==proof
        last=proof
        if missing and not noted:
            incidents.signal(ctx,'read',frame=frame,attempt=1,expected_marks=len(cells),matches=len(known))
        for x,y in missing:
            if any(abs(x-u)<24 and abs(y-v)<24 for u,v in noted):
                continue
            noted.add((x,y))
            ctx.log('货架待复读 · 格位 '+str((x,y)))
        if not missing:
            return tuple(known[p] for p in cells)
        if repeated and known and not ctx.journal.pending:
            ctx.log('本屏有 '+str(len(missing))+' 格信息未全，略过 '+str(missing)+' · 不作为售罄或交易依据')
            return tuple(known[p] for p in cells if p in known)
    # 整屏首次已逐格核实，残缺时由 view 在同屏补第二帧。后续逐单核右栏名称和实际扣券。
    # 旧实现要在 3.8 秒内读完四次，慢帧时每次超时都丢弃已核过的商品，导致整店反复识别。
    frame=vision.current_frame(ctx)
    offers=view(frame) if frame is not None else None
    if offers is None:
        offers=stable(ctx,view,seconds=8,frames=1)
    insist(offers,'未读清本屏货架，不把缺项判作售罄')
    return offers

def opened(ctx,index,*,expected=None):
    """开店只认同房 F 购买的后继。读取余额与券标后才能结清，无论是否有货架，都不补发开店键。"""
    j=ctx.journal
    key='shop_open_'+str(index)
    source=j.origin(key) if j.pending==key else None
    quoted=source['result'] if source else ''
    conflict=False
    def current(f):
        nonlocal conflict
        info=shell(f)
        if info and expected is not None and info[0]!=expected:
            if not conflict:
                from modules.recovery import clicks
                clicks.failed(ctx,'receipt',frame=f,pending=True,can_repeat=False)
                ctx.log('重塑后柜台余券与原实扣不符 · 仅补读，不重购')
                conflict=True
            return None
        if info and quoted and str(info[0])!=quoted and not conflict:
            # F 只打开商店，门外数字不是交易凭据。保留首张冲突帧，重新核实柜台完整余额。
            from modules.recovery import clicks
            conflict=True
            clicks.failed(ctx,'read',frame=f)
            ctx.log('开店前单帧券数与柜台不同 · 同柜补读，不重发 F')
            return None
        return info
    first=None
    frame=vision.current_frame(ctx)
    if (frame is not None and getattr(ctx,'hotel_dispatch_epoch',None)==ctx.focus_epoch
            and getattr(getattr(ctx,'hotel_dispatch',None),'kind',None)=='商店'):
        first=current(frame)
    # 分派已用完整柜台、双框余额及币标排险。开店本身不扣券，冲突由 current 留证后换帧。
    info=first or stable(ctx,current,seconds=5,frames=1)
    insist(info,'未核实本局商店及余额')
    if j.pending==key:
        insist(source and not unsettled(j,index),'本房开店或原单回执未核清')
        confirm(ctx,j.pending,'本局商店已打开 · 余额 '+str(info[0]),counter_room=index)
    return info

def turn(ctx,index,direction,before=None):
    """按本屏滑柄覆盖率滚动，收尾核方向和位置。滚轮不改变价格或余额。"""
    j=ctx.journal
    if not j.pending:
        before=before or stable(ctx,shell,identity=lambda v:v[0])
        insist(before and direction in (-1,1),'需先核对商店货架')
        first,last=before[1]
        if not first or (last>=994 if direction<0 else first<=135):
            return before
        name=f'shelf_{index}_{first}_{before[0]}_{direction}'
        proof=None
        def panel(f):
            """首次确认柜台，临滚复用同屏实测图块，只在变化时重读文字。"""
            nonlocal proof
            if proof and proof[0]==ctx.focus_epoch:
                _,delta,patches=proof
                slider=bar_at(f,delta)
                if (slider and same_shelf((before[0],slider),before)
                        and all(same_patch(f,rect,img) for rect,img in patches)):
                    return 520+delta[0],535+delta[1]
            if not same_shelf(shell(f),before):
                return None
            delta=layout.offset(f,'列表')
            if delta:
                patches=mark_patches(f,((38,28,202,94),(1436,30,1754,102),(1394,143,1862,358)))
                if patches:
                    proof=(ctx.focus_epoch,delta,patches)
            area=layout.shifted((428,431,614,638),delta)
            if not area:
                return None
            action=ctx.hotel_action
            if action and action.name==name and action.point:
                x,y=action.point
                return action.point if area[0]<=x<area[2] and area[1]<=y<area[3] else None
            return 520+delta[0],535+delta[1]
        # 同店 6 格移动 89，128 至 284 全高 869。短货架翻到底仍有重叠行。
        ctx.hotel_shelf_span=(name,last-first)
        try:
            scroll_panel(ctx,name,panel,direction)
        finally:
            ctx.hotel_shelf_span=None
    insist(j.pending and j.pending.startswith('shelf_') and j.pending_send,'上次货架滚动待回读')
    _,room,old,bal,way=j.pending.split('_')
    insist(int(room)==index and int(way)==direction and direction in (-1,1),'核对原房的滚动方向')
    def moved(frame):
        """按实际轨道确认同向位移。第一张已核实凭据后仅看手柄是否到位，不伪造一帧失败。"""
        epoch=ctx.focus_epoch
        info=shell(frame)
        if not info or info[0]!=int(bal) or not info[1][0] or (info[1][0]-int(old))*direction>=-2:
            return None
        # 保留动画期间的防错，余额来自真实柜台；下一次读货架也会核实同一屏。
        settled=bar(ctx.diagnostic_frame())
        if settled and epoch==ctx.focus_epoch and same_shelf(info,(info[0],settled)):
            return info
    now=stable(ctx,moved,frames=1)
    insist(now,'上次货架滚动待回读')
    confirm(ctx,j.pending,'列表已滚动 '+str(now),counter_room=index)
    return now

def read_scroll(ctx,index):
    """重进货架先核实已发滚轮的结果。按原房、原方向和原余额回读一次，不把旧手柄当一次新滚动。"""
    pending=ctx.journal.pending
    if pending and pending.startswith('shelf_'):
        return turn(ctx,index,int(pending.rsplit('_',1)[1]))
    return opened(ctx,index)


@vision.frame_value
def selected_border(frame):
    """在本帧货架上找浅金选中外框。滚动、点击时的自动定位可以改变整张卡的纵坐标。"""
    # 本人标的边框约 163×233，滚动后从 y246 到 y447。查整片货架，只看边的连续性和形状。
    l,t,r,b=position.expand((35,113,1295,1004))
    tile=frame[t:b,l:r]
    light=cv2.inRange(tile,(135,135,135),(255,255,255))
    ink=cv2.morphologyEx(light,cv2.MORPH_CLOSE,np.ones((5,3),'uint8'))
    found=[]
    for u,v,w,h,n in cv2.connectedComponentsWithStats(ink)[2][1:].tolist():
        if not (124<=w<=201 and 38<=h<=294):
            continue
        # 只剩部分卡面时，仍用同一个连通轮廓上的两侧与一条横边确定所选格。
        edges=ink[v:v+h,u:u+w]
        k=max(5,w//18)
        side=min((edges[:,:k].max(1)>0).mean(),(edges[:,-k:].max(1)>0).mean())
        across=max((edges[:k].max(0)>0).mean(),(edges[-k:].max(0)>0).mean())
        if side>.53 and across>.68:
            found.append((l+u,t+v,l+u+w,t+v+h))
    return found[0] if len(found)==1 else None


def title_text(text):
    value=layout.word(text).strip('·、.，。．|')
    return ALIASES.get(value,value)

def detail_labels(frame):
    """在标题整行找当前商品名。保留长名称左右余量，滚动和换行都不使用原商品坐标。"""
    page=layout.expanded(frame,((1358,112,1886,232),))
    return [(text,tuple(map(int,a.bounds))) for a in page.labels
            if a.bounds and position.inside(a.bounds[0],a.y,(1376,138,1465,194))
            and vision.page_score(a.confidence) and (text:=title_text(a.text))]

def detail_title(frame,name):
    """核对右侧展开商品名，读漏才用金色标题区域补读。"""
    def read():
        catalog=getattr(vision.controller(),'catalog',None)
        def matches(text):
            return bool(text==name or catalog and catalog.item_name(text,expected=name)==name)
        rows=detail_labels(frame)
        # 切换前已明确显示另一件商品时，不再反复裁金字试图读成目标。
        # 短名也可能是长名的前半截，留给本帧完整笔画补读。
        if catalog:
            known={s for s,_ in rows if any(catalog.contains(k,s) for k in KINDS)}
            if len(known)>1 or any(s!=name and not name.startswith(s) for s in known):
                return None
        exact=[bounds for title,bounds in rows if title==name]
        if len(exact)==1:
            return exact[0]
        if len(rows)==1 and matches(rows[0][0]):
            return rows[0][1]
        # 检测器漏掉金字、把首字切开时，从当前标题行实际笔画另取一框。
        l,t,r,b=position.expand((1358,128,1886,206))
        blue,green,red=frame[t:b,l:r].astype('int16').transpose(2,0,1)
        ink=((red>=162)&(green>=131)&(red>blue+17)).astype('uint8')
        bands=cv2.morphologyEx(ink,cv2.MORPH_CLOSE,np.ones((9,15),'uint8'))
        for u,v,w,h,n in cv2.connectedComponentsWithStats(bands)[2][1:].tolist():
            if not (w>24 and 14<h<79 and position.inside(l+u,t+v+h//2,(1376,138,1465,194))):
                continue
            # 烟黄晶的紧框把黄读作黃。检测名不一致时以实测笔画为中心按字高扩大，
            # 用同一张图批量补读，在重新选择或等待下一帧之前处理。
            margin=max(12,round(h*.60))
            areas=[layout.clip(frame,(l+u-dx,t+v-dy,l+u+w+dx,t+v+h+dy))
                   for dx,dy in ((margin,max(5,h//6)),(max(7,margin-4),7),(4,4))]
            for area,(text,score) in zip(areas,vision.words_at(frame,*areas)):
                if vision.page_score(score) and matches(title_text(text)):
                    return area
        return None
    return layout.remember(frame,('右栏商品',name),read)


def focused(frame,name):
    """普通选货、接回、临按使用同一个判据。货架自动滚动后不得用旧坐标否定选中态。"""
    return bool(detail_title(frame,name))


def inspect_offer(ctx,index,item,*,resuming=False,located=None):
    """当前商店以本次商品名和右侧展开的名称一致作为唯一选中判据。"""
    j=ctx.journal
    name=f'goods_{index}_{item.price}_{item.name}'
    from modules.hotel.hotel_actions import send_located
    catalog=ctx.catalog
    # 选货仅打开详情。原格、券标和列表标题未变时不再扫全屏券标。
    basis=source=None
    if located and located[0]==ctx.focus_epoch and not ctx.focus_pending.is_set():
        epoch,source=located
        dxdy=layout.offset(source,'列表')
        x,y=item.x,item.y
        if dxdy is not None and x>=70 and y>=65:
            tiles=mark_patches(source,((38,28,202,94),(x-69,y-61,x+69,y-24),(x-36,y-17,x+54,y+17)))
            if tiles:
                basis=(epoch,dxdy,tiles)
    def target(f):
        """只打开详情。滑动或动画后按原列实物定位，不用原位置、原价格拦住普通查看。"""
        if (basis and basis[0]==ctx.focus_epoch and not ctx.focus_pending.is_set()
                and (f is source or all(cv2.norm(cv2.cvtColor(f[t:b,l:r],cv2.COLOR_BGR2GRAY),tile,cv2.NORM_L1)
                                         /tile.size<1.25 for (l,t,r,b),tile in basis[2]))):
            mark,offset=(item.x,item.y),basis[1]
        else:
            mark=cell(f,item,catalog,check=ctx.check)
            offset=layout.offset(f,'列表')
        if mark and offset is not None:
            # 已读清的标题在同格券标上方 42 像素。标题栏独立移动时不能把旧列表底当作当前可见边界。
            # 靠近上沿时仅保留本格标题内部，未验证的上一行及右栏从不作为查看热区。
            x,base=mark
            top=max(0,130+offset[1])
            y=base-85 if base-85>top else base-42
            upper=max(top+1,base-129) if y>top else base-56
            rect=(x-60,upper,x+61,base-23)
            control=layout.Control(item.name,(x,y),rect)
            return control if control.covers(control.point) else None
    def selection(f):
        return detail_title(f,item.name)
    insist(j.pending in (None,name),'上一次选择尚未核实')
    if not j.pending:
        frame=source if source is not None else ctx.diagnostic_frame()
        hit=selection(frame)
        if not hit:
            point=target(frame)
            send_located(ctx,name,target,'查看 '+item.name+' · '+str(item.price)+' 券',
                         item.kind,point,ctx.focus_epoch)
            if point and basis:
                ctx.log('复用原格名称和券标 · '+item.name)
    # 只要目标名出现在右栏就结束等待。已按查看时绝不使用点击前的旧图。
    if j.pending:
        # 接回查看时分派已取过新柜台，先看这一帧。缺字交 stable 及公共导航的原格一次补点。
        visible=vision.current_frame(ctx) if resuming else None
        hit=(selection(visible) if visible is not None else None) or stable(ctx,selection,seconds=5,frames=1)
    if not hit:
        last=ctx.hotel_last_frame
        incidents.signal(ctx,'read',frame=last,pending=bool(j.pending),target_valid=False)
        ctx.log('等待右栏商品名 · '+item.name+' · 左框仅供诊断 '+str(selected_border(last) if last is not None else None))
    insist(hit,'右栏尚未显示所选商品名')
    selected=ctx.hotel_last_frame if j.pending else frame
    if j.pending:
        confirm(ctx,name,'详情 '+item.name,counter_room=index)
    ctx.log(('原单接回' if resuming else '已选商品')+' · '+item.name+' 与右栏同名，定位购买键')
    return selected,hit


def purchase_button(frame,item):
    """使用已读的货架价。定位购买键时顺带看明确冲突，不另找右栏价签或券标。"""
    panel=counter_panel(frame)
    if panel.warning or panel.amount is not None and panel.amount!=item.price:
        return None,panel
    return panel.button or layout.button(frame,'购买',BUY_BUTTON),None


def evidence(ctx,kind,raw,name):
    """仅在实收名称已对到同一件物品时记录错字，去重到当前已发订单，不输出 UID 或账号信息。"""
    j=getattr(ctx,'journal',None)
    if j and j.active and raw!=name and re.fullmatch(r'[一-鿿·]{2,26}',raw):
        marker=(j.begin,kind,raw,name)
        if getattr(ctx,'hotel_item_correction',None)!=marker:
            ctx.hotel_item_correction=marker
            method='已知错字' if ALIASES.get(raw)==name else '同类唯一近似'
            ctx.log(f'实收名称近似匹配 · {kind} · {raw} → {name} · {method} · 只核原单')


def received_name(text):
    """到账图标旁的左括号是已知识别残字。单件计数、原单比对与空白提示共用相同名称。"""
    word=text.lstrip('(（')
    return ALIASES.get(word,word)


def notice_heading(label,*,bonus=False):
    """实收顶部只对照三个物品类。正文、否定、费用与其他页面按钮不能当作实收标题。"""
    raw=label.text.lstrip('(（')
    names=tuple('获得'+kind for kind in KINDS)+(('额外强化',) if bonus else ())
    if raw in names:
        return raw
    if (not label.bounds or not vision.page_score(label.confidence)
            or not position.near(label.x,label.y,960,62)
            or any(w in raw for w in ('未','需','暂无','不','消耗','支付','是否','领取','购买','退出'))):
        return None
    from modules.recovery.ocr_review import closest_text
    return closest_text(raw,names)


def notice_panel(frame,panel,kind):
    """调用者已在此帧核实空白提示。仅同窗原单、实收标题和底层柜台同时成立时排除一枚透出的购买字框。"""
    if panel.has('购买'):
        ctx=vision.controller()
        j=getattr(ctx,'journal',None)
        scope=getattr(ctx,'hotel_delivery_scope',None)
        if j and j.active and scope:
            key,sent=j.interposed[:2] if j.interposed else (j.pending,j.pending_send)
            origin=j.origin(key) if key and key.startswith('buy_') else None
            if (origin and sent and origin['result']==kind and origin['n']+1==sent['n']
                    and scope[:2]==(key,sent['n']) and scope[4]==ctx._menu_owner
                    and ctx.same_window_after_shift(scope[2],scope[3]) and ctx.hotel_window_ok()):
                headings=[t for t in panel.labels if t.bounds and t.confidence>.56
                          and notice_heading(t)=='获得'+kind and position.near(t.x,t.y,960,62)]
                buy=layout.one(frame,'购买',(1605,965,1718,1021))
                if (len(headings)==1 and buy and buy.bounds and position.near(buy.x,buy.y,1663,990)
                        and sum(bool(t.bounds and buy.same_detection(t)) for t in panel.labels)==1
                        and header(frame)):
                    panel=panel.without_controls(buy)
    panel.safe()
    if (panel.dialog() or panel.blocking_notice() or competing_action(panel) or panel.has('取消','购买','是否','确认','消耗','兑换',
                                                               '再来一次','数量','合计','精力')):
        return None
    return panel


@vision.frame_value
def single_notice(frame):
    """本局商店只需匹配同笔购买的居中单件，名称和横幅不清再看正文与多列。"""
    # 礼宾卡名称约 y429，催化剂约 y463。检查整排名称，排除双卡及相邻列。
    parts=layout.expanded(frame,((784,27,1136,95),(591,399,1329,482)))
    headings=[(t,notice_heading(t)) for t in parts.labels
              if t.bounds and vision.page_score(t.confidence) and position.near(t.x,t.y,960,62)]
    if len(headings)!=1 or not headings[0][1]:
        return None
    kind=headings[0][1][2:]
    if kind not in KINDS:
        return None
    panel=notice_panel(frame,parts,kind)
    catalog=getattr(vision.controller(),'catalog',None)
    if panel is None or not catalog:
        return None
    names=[]
    for hit in panel.labels:
        if not hit.bounds or not position.inside(hit.x,hit.y,(630,409,1290,480)):
            continue
        name=received_name(hit.text)
        if vision.page_score(hit.confidence) and catalog.contains(kind,name):
            names.append((hit,name))
    if len(names)!=1:
        return None
    hit,name=names[0]
    if position.inside(hit.x,hit.y,(912,410,1008,481)):
        return kind,name


def receipt(frame,kind,name):
    """关闭前识别同一原单的单件通知，不能只凭同价、奖励标题或空白提示通过。"""
    from modules.hotel.hotel_pages import blank_hint
    if not blank_hint(frame):
        return None
    if single_notice(frame)==(kind,name):
        return name
    if kind=='礼宾卡':
        from modules.hotel.hotel_relic import card_notice
        labels=card_notice(frame,expected=name)
        if labels and len(labels)==1 and ALIASES.get(labels[0],labels[0])==name:
            return name
    if kind in ('催化剂','纪念品'):
        # 单件通知的标题、中央物品名和下方独立关闭说明必须同时出现。不能在装配、确认或兑换页点空白。
        page=layout.expanded(frame,[(759,15,1178,100),(493,364,1427,662),(760,837,1165,944),
                               (1477,900,1881,1032)])
        page=notice_panel(frame,page,kind)
        if page is None:
            return None
        catalog=getattr(vision.controller(),'catalog',None)
        if not catalog:
            return None
        region=(910,421,1010,546) if kind=='催化剂' else (910,394,1010,493)
        # 先找物品标题实测行，忽略背景说明文字。类别、大标题、空白关闭和原单都在同一帧核实。
        labels=[]
        for t in page.labels:
            if not t.bounds or not position.inside(t.x,t.y,region) or t.confidence<=.56:
                continue
            raw=received_name(t.text)
            value=raw if catalog.contains(kind,raw) else (
                catalog.item_name(raw,kind=kind,expected=name) if vision.page_score(t.confidence) else None)
            if value:
                labels.append((t,value))
        headings=[t for t in page.labels if t.bounds and notice_heading(t) in ('获得'+k for k in KINDS)]
        if (len(labels)==len(headings)==1 and headings[0].confidence>.56
                and notice_heading(headings[0])=='获得'+kind and position.near(headings[0].x,headings[0].y,960,62)
                and labels[0][1]==name and catalog.contains(kind,name)):
            evidence(ctx=vision.controller(),kind=kind,raw=labels[0][0].text,name=name)
            return name
    return None

def mark_patches(frame,boxes):
    """只存本次动作首次核准的文字或图案。无纹理时回退原有的全读。"""
    parts=[]
    for box in boxes:
        l,t,r,b=box
        tile=cv2.cvtColor(frame[t:b,l:r],cv2.COLOR_BGR2GRAY)
        if tile.std()<6:
            return None
        parts.append((box,tile))
    return parts


def same_patch(frame,box,tile):
    """原物位置优先，局部移动则按全局偏差找回，不一致才补读。"""
    l,t,r,b=box
    actual=cv2.cvtColor(frame[t:b,l:r],cv2.COLOR_BGR2GRAY)
    if cv2.norm(actual,tile,cv2.NORM_L1)/tile.size<1.25:
        return True
    l,t,r,b=position.expand(box)
    live=cv2.cvtColor(frame[t:b,l:r],cv2.COLOR_BGR2GRAY)
    return cv2.minMaxLoc(cv2.matchTemplate(live,tile,cv2.TM_CCOEFF_NORMED))[1]>.94


def delivery(ctx,frame,key,sent,*,patches=None):
    """取本单实收凭据。看护临按时，原购买暂存于插入步骤，必须仍然是同一份送达记录。"""
    j=ctx.journal
    pending,root=j.interposed[:2] if j.interposed else (j.pending,j.pending_send)
    scope=getattr(ctx,'hotel_delivery_scope',None)
    if (pending!=key or not sent or sent is not root or not key.startswith('buy_')
            or not scope or scope[:2]!=(key,sent['n']) or scope[4]!=ctx._menu_owner
            or not ctx.same_window_after_shift(scope[2],scope[3]) or not ctx.hotel_window_ok()
            or j._received_send==sent['n']):
        return None
    _,room,old,price,title=key.split('_',4)
    source=j.origin(key)
    opening=j.receipt('shop_open_'+room)
    if (not source or source['result'] not in KINDS or not opening or source['n']<=opening['n']
            or source['n']+1!=sent['n'] or len(j.issued(key))!=1 or j.in_room(int(room),'shopdone')
            or not 0<int(price)<=int(old) or expected_funds(j,int(room))!=int(old)):
        return None
    if (patches and all(same_patch(frame,box,image) for box,image in patches)
            or receipt(frame,source['result'],title)==title):
        return sent['n'],key,source['result'],title


def remember_delivery(ctx,proof):
    """仅记录临按所核实的单件实物。原购买仍为待核，必须另用新帧核实余券。"""
    n,key,kind,title=proof
    j=ctx.journal
    insist(j.pending==key and j.pending_send and j.pending_send['n']==n and j.origin(key)['result']==kind,
           '实收通知与原购买序号不一致，保留待核')
    j.record('实收旁证',key,title)
    ctx.log('已见单件通知 '+title+' · 原购买仍待核券数')

def expected_funds(j,index):
    """计算同一房最近一次开店后的原单余额。购买只计一次，单件关闭和重塑均不再次扣券。"""
    opening=j.receipt('shop_open_'+str(index))
    prefix='本局商店已打开 · 余额 '
    insist(opening and opening['result'].startswith(prefix) and opening['result'][len(prefix):].isdecimal()
           and not j.in_room(index,'shopdone'),'核对本次有效开店与离店记录')
    expected=int(opening['result'][len(prefix):])
    history=(*j.in_room(index,'buy'),*j.in_room(index,'wallet'))
    for order in sorted(history,key=lambda row:row['n']):
        if order['n']<=opening['n']:
            continue
        if order['state']=='实读余券':
            insist(order['step']==f'wallet_{index}_{opening["n"]}','余券观察不属于本次开店')
            expected=int(order['result'])
            continue
        key=order['step']
        _,_,funds,charge,title=key.split('_',4)
        insist(funds==str(expected) and charge.isdecimal() and 0<int(charge)<=expected
               and len(j.issued(key))==1 and j.origin(key)['n']>opening['n'],'本房购入凭据不连续')
        expected-=int(charge)
        result=f'{title} · 本局招待券 {funds} - {charge} = {expected}'
        if order['result']==f'已实收 {title} · 等待金额回读':
            # 旧版有独立关闭回执。若通知已自行退去，原柜台的精确余额仍必须与整串订单对平。
            close=j.receipt(key.replace('buy_','till_',1))
            insist(not close or close['n']>order['n'] and close['result']==result,'关单金额与原购买不符')
        else:
            insist(order['result']==result,'商品回执与原单不符')
    return expected

def old_balance(j,index,order):
    """独立关通知旧单的补读只认对应购买回执行号。不能据同价或同名替另一单核销。"""
    key=f'oldbill_{index}_{order["n"]}'
    return next((r['result'] for r in j.in_room(index,'oldbill') if r['step']==key and r['n']>order['n']),None)

def waiting_bills(j,index):
    """原购买已见实物，但旧批的关通知未发或未读回。新单仍由 pending 与 deferred 守住。"""
    for row in j.in_room(index,'buy'):
        if row['result'].endswith(' · 等待金额回读'):
            close=j.receipt(row['step'].replace('buy_','till_',1))
            if (not close or close['n']<=row['n']) and old_balance(j,index,row) is None:
                yield row

def unsettled(j,index):
    return any(waiting_bills(j,index))

def legacy_order(j,index):
    """无在途关单的旧实收须唯一、在本次店末且金额连续。只找原件，不据此认定已扣券。"""
    from modules.hotel.hotel_trip import supply_room
    pending=list(waiting_bills(j,index))
    insist(j.active and not j.pending and not j.deferred() and not j.interposed and supply_room(j,index)
           and len(pending)==1 and pending[0] is j.in_room(index,'buy')[-1],'旧实收缺少唯一同房尾单')
    order=pending[0]
    key=order['step']
    _,_,old,charge,title=key.split('_',4)
    opened=j.receipt('shop_open_'+str(index))
    insist(opened and j.origin(key) and j.origin(key)['n']>opened['n'] and j.receipt(key) is order
           and not j.issued(key.replace('buy_','till_',1))
           and order['result']==f'已实收 {title} · 等待金额回读'
           and expected_funds(j,index)==int(old)-int(charge),'旧实收来源或本局券额不连续')
    return order


def legacy_bill(j,index,balance):
    """兼容 Journal.apply 读取旧旁证。新续订写入和取用时另核本局完整房间。"""
    order=legacy_order(j,index)
    prior=j.prior
    if prior is not order:
        seat=j.origin('city_rejoin')
        insist(prior and prior['step']=='city_rejoin' and seat and prior['n']>seat['n']>order['n']
               and seat['result']=='核旧实收 '+str(order['n']) and (
                   f'第{index}/' in prior['result'] and prior['result'].endswith('房 · 门')
                   or prior['result'] in (f'续订见{where} · 待查第{index}房' for where in ('商店','重塑'))),
               '旧实收与本次同房续订不符')
    insist(str(expected_funds(j,index))==balance,'旧实收待查券数与本次同房实读不符')
    return f'oldbill_{index}_{order["n"]}'


def _shop_rejoin(j,seat,index):
    """只接受同一补给房的三种续订回执。原房选门要连同本局主题、档位和完整分数核实。"""
    from modules.hotel.hotel_city import original,known_room
    from modules.hotel.hotel_trip import supply_room
    if not (seat and seat is j.receipt('city_rejoin') and supply_room(j,index)
            and not j.in_room(index,'shopdone')):
        return False
    theme,rank,room=original(j)
    if room!=index:
        return False
    if seat['result'] in (f'续订见{where} · 待查第{index}房' for where in ('商店','重塑')):
        return True
    total=known_room(j,theme,rank,index,whole_run=True)
    return bool(total and index<=total and
                seat['result']==f'同局恢复 {theme} {rank} 第{index}/{total}房 · 门')


def shop_source(j):
    """恢复紧邻续订的柜台原单。只核已有记录，不把续订、关闭或重塑当作新的购买。"""
    prior=j.prior or {}
    seat=j.receipt('city_rejoin')
    if not seat:
        return prior
    request=j.origin('city_rejoin')
    bill=None
    if prior is seat:
        # 旧单核券只追加旁证，不改 prior。必须紧挨同次续订，不能搜索任意同价旧收据。
        proof=j.history[seat['n']] if seat['n']<j.seq else None
        if not proof or proof['state']!='旧单核券':
            insist(not (request and request['result'].startswith('核旧实收 ')),
                   '续订旧实收缺少原核券行，保留原单')
            return prior
        bill=proof
        mark=re.fullmatch(r'oldbill_([1-9][0-9]?)_([1-9][0-9]*)',bill['step'])
        insist(mark and j.begin<int(mark[2])<seat['n'],'续订旧实收的房号或原购买号不符')
        order=j.history[int(mark[2])-1]
    elif prior.get('step','').startswith(('buy_','till_')):
        order=prior
        source=j.origin(order['step'].replace('till_','buy_',1))
        if source and source['n']>seat['n']:
            return prior  # 续订之后真正新买的一件，按本局正常订单核实。
    else:
        return prior
    key=order['step']
    insist(key.startswith(('buy_','till_')) and order is j.receipt(key),'未核到续订原购买或关单回执')
    _,room,old,charge,title=key.split('_',4)
    index=int(room)
    buy=key.replace('till_','buy_',1)
    opened=j.receipt('shop_open_'+room)
    source=j.origin(buy)
    issued=j.origin(key)
    bought=j.receipt(buy)
    insist(request and opened and source and issued and bought and len(j.issued(buy))==len(j.issued(key))==1
           and opened['n']<source['n']<=issued['n'] and issued['n']+1<request['n']<seat['n']-1
           and _shop_rejoin(j,seat,index),'续订未关联同档同房的原开店及唯一购买')
    due=int(old)-int(charge)
    insist(0<int(charge)<=int(old) and expected_funds(j,index)==due,'本次续订与原购买扣券不连续')
    waiting=f'已实收 {title} · 等待金额回读'
    if bill:
        insist(order is bought and order['n']<request['n'] and request['result']=='核旧实收 '+str(order['n'])
               and order['result']==waiting and mark[1]==room and bill['n']==seat['n']+1
               and old_balance(j,index,order)==bill['result']==str(due),'续订柜台缺少本次旧实收凭据')
    else:
        # 暂挂 buy/till 在 city_rejoin 确认时恢复；其原发送号早于续订，实扣确认晚于续订。
        insist(j.before_prior is seat and order['n']>seat['n']
               and order['result']==f'{title} · 本局招待券 {old} - {charge} = {due}'
               and (key==buy or bought['result']==waiting and source['n']<bought['n']<issued['n']),
               '续订后的购买或关单与原实收不符')
    return order


def settle_legacy(j,index,balance):
    """余额来自原房、原柜台或原重塑的实读值，另留旁证，不补写关窗也不再扣一次。"""
    if unsettled(j,index):
        if (j.prior or {}).get('step')=='city_rejoin':
            insist(_shop_rejoin(j,j.prior,index),'旧单核券与原房续订不一致，保留原购买')
        j.record('旧单核券',legacy_bill(j,index,balance),balance)


def checked_funds(j,index,balance):
    """同一柜台有未决成交先查原单。已结清后实读余额优先，不用旧流水推翻新的清晰读数。"""
    insist(not j.pending and not j.deferred() and not j.interposed and type(balance) is int and balance>=0,
           '本房仍有未核操作或实读余额不清，不追加交易')
    # 口算恰好相符也不能越过仍未核清的旧实收。
    insist(not unsettled(j,index),'旧实收尚未结清，不能用新余额覆盖')
    expected=expected_funds(j,index)
    if balance==expected:
        return
    # 仅记切换后续预算的实读值，不能据此补写某一笔购买、改写旧收据或证明消费成功。
    opened=j.receipt('shop_open_'+str(index))
    j.record('实读余券',f'wallet_{index}_{opened["n"]}',str(balance))


def due_after_notice(j,index):
    """核实已收货待核的预计余额，分别处理旧版独立关单和新版仅关提示两种记录，不修改余额。"""
    total=expected_funds(j,index)
    outer=j.deferred_close or j.pending_send
    if outer and outer['step'].startswith('buy_'):
        # 原买入尚未结清，账上仍是购买前的金额。旧版 till 则已将原买入计入，不能再减。
        key=outer['step']
        _,room,old,charge,_=key.split('_',4)
        source=j.origin(key)
        insist(room==str(index) and source and source['n']+1==outer['n'] and len(j.issued(key))==1
               and not j.receipt(key) and old==str(total) and 0<int(charge)<=total
               and (j.deferred_close or j.received_close()),'实收通知与此前余额不连续')
        total-=int(charge)
    return total

def settle_room_balance(ctx,index,amount):
    """只结清同一补给房已收货的关单。amount 是原房任务旁双帧实读的招待券，不从历史补出。"""
    from modules.hotel.hotel_trip import supply_room
    j=ctx.journal
    info=j.received_close()
    insist(info and info[0]==index and supply_room(j,index) and info[1]==due_after_notice(j,index)
           and amount==str(info[1]),'补给房实收与原单金额不符，不重购')
    _,_,old,charge,title=j.pending.split('_',4)
    confirm(ctx,j.pending,f'{title} · 本局招待券 {old} - {charge} = {amount}')

def ledger(ctx,index,*,visible=None):
    """按同一提示关闭当前通知。柜台回读须与该单精确对平，待核时拒绝后续购买。"""
    j=ctx.journal
    key=j.pending or (j.prior or {}).get('step','')
    insist(key.startswith(('buy_'+str(index)+'_','till_'+str(index)+'_')),'查账缺少本房记录')
    _,_,funds,charge,title0=key.split('_',4)
    expect=int(funds)-int(charge)
    buy=key.replace('till_','buy_',1)
    source=j.origin(buy)
    opening=j.receipt('shop_open_'+str(index))
    insist(source and opening and source['n']>opening['n'] and len(j.issued(buy))==1
           and source['result'] in KINDS and 0<int(charge)<=int(funds)
           and not j.in_room(index,'shopdone'),'本房原单或价格缺失')
    seen_debit=False
    def after(f):
        """扣券可能先于实物弹层。先留判定帧，继续看原件或重塑，不因金额先到就结束。"""
        nonlocal seen_debit
        info=header(f)
        if info and info[0]==expect and shell(f)==info:
            if j.pending and j.received_close()!=(index,expect,title0):
                if not seen_debit:
                    from modules.recovery import clicks
                    seen_debit=True
                    clicks.failed(ctx,'read',frame=f)
                    ctx.log('已核扣券 '+charge+' · 只补读同一件到账提示或重塑，不重复购买')
                return None
            return info
    def successor(f):
        """实收可在柜台之上插入。有分派器时让它接手，单步入口才自行关闭。"""
        from modules.hotel.hotel_pages import blank_prompt,dismiss_blank,intercept
        if blank_prompt(f):
            # 账目读取函数不能先点掉提示，再把动作前的画面交给稳定判页继续处理。
            if getattr(ctx,'hotel_dispatch',None):
                intercept(ctx,f)
            else:
                dismiss_blank(ctx,f)
            return None
        if getattr(ctx,'hotel_dispatch',None) and source['result']=='催化剂':
            from modules.hotel.hotel_pages import offer_title
            if offer_title(f)=='重塑':
                intercept(ctx,f)
                return None
        return after(f)
    # 兼容已有 till 回执。两条路径只等同一柜台的实际余额，绝不重新付款。
    # 收货后首次分派的柜台就是后继，不重新采两帧。旧独立入口或缺项才取新图补读。
    paid=None
    if (visible is not None and getattr(ctx,'hotel_dispatch_epoch',None)==ctx.focus_epoch
            and getattr(getattr(ctx,'hotel_dispatch',None),'kind',None)=='商店'
            and j.received_close()==(index,expect,title0)):
        paid=after(visible)
    if not paid:
        paid=stable(ctx,successor,seconds=6,frames=1,identity=lambda v:v[0])
    insist(paid,'等待商品到账或余额回读，绝不补按' if seen_debit else '购买后余额未确认，严禁补点')
    if j.pending:
        insist(j.received_close()==(index,expect,title0) and due_after_notice(j,index)==paid[0],
               '扣券回读与实收原单不连续')
        confirm(ctx,j.pending,title0+' · 本局招待券 '+funds+' - '+charge+' = '+str(expect),counter_room=index)
    else:
        settle_legacy(j,index,str(paid[0]))
    return paid

def purchase(ctx,index,item,funds,*,once=False,resuming=False,located=None):
    """本局临时券购买。货架已核价，右栏同名且购买键可用即提交，发出后只查原单。"""
    from modules.hotel.hotel_trip import supply_room
    from modules.hotel.hotel_actions import send_located
    j=ctx.journal
    insist(j.active and supply_room(j,index) and not j.in_room(index,'shopdone')
           and j.receipt('shop_open_'+str(index)),'本次没有同房有效的招待券商店')
    insist(item.name not in {r['step'].split('_')[-1] for r in j.in_room(index,'buy')},'同房已购此件')
    selected,origin=inspect_offer(ctx,index,item,resuming=resuming,located=located)
    known,conflict=purchase_button(selected,item)
    if conflict:
        incidents.signal(ctx,'read',frame=selected,target_valid=False)
        # 仅在明确冲突时立即换帧一次，容纳切换详情时上一件的提示尚未退去。
        ctx.check()
        latest=ctx.diagnostic_frame()
        title=detail_title(latest,item.name)
        if title:
            selected,origin=latest,title
            known,conflict=purchase_button(selected,item)
        if conflict:
            insist(not j.pending and not j.interposed and not j.deferred(),'原查看或交易未结清')
            # 查看可能引起自动滚动。先核原柜台实读余券及新滑块，未知账或离店不能暂缓后继续。
            info=opened(ctx,index)
            insist(info[0]==funds,'仅查看后本房余券已变，保留原账')
            reason=conflict.warning or f'货架 {item.price} 券，右栏 {conflict.amount} 券'
            ctx.log('未发购买 · '+item.name+' · '+reason)
            return UnsentQuote(conflict.amount,info)
    epoch=ctx.hotel_read_epoch
    l,t,r,b=origin
    # 「追猎」和「追猎的印记」等共享前缀，留出后一字的笔画。只比前两字会漏掉后缀变化。
    if ctx.catalog.needs_full_title(item.name):
        r=min(selected.shape[1],r+b-t)
    heading=selected[t:b,l:r].copy()
    key=f'buy_{index}_{funds}_{item.price}_{item.name}'
    def target(f):
        if (ctx.focus_epoch!=epoch or not np.array_equal(f[t:b,l:r],heading)) and not focused(f,item.name):
            return None
        return purchase_button(f,item)[0]
    send_located(ctx,key,target,'本局招待券 · '+item.name+' · '+str(item.price)+' / '+str(funds),
                 item.kind,known,epoch)
    if once:
        # 整局 observe 已按本次送达时刻给实收动画留余量，不叠加固定等待。
        return True
    return ledger(ctx,index)

def listing(ctx,index,info,*,refresh=False):
    """按原柜台及本局读取完整亮券标清单，返回定位参考和最后实读手柄。旧版半屏清单不作为全集。"""
    import json
    j=ctx.journal
    key=f'supply_{index}_marks'
    opened_here=j.receipt('shop_open_'+str(index))
    insist(opened_here and not j.pending,'未核实本房有效开店记录')
    saved=None if refresh else j.shelf(key,opened_here)
    if saved:
        # 只复用本次开店的清单。损坏时从本店实读重建，不动实收、余额及已经发出的记录。
        try:
            if not isinstance(saved['result'],str):
                raise ValueError('原货架不是文本')
            rows=json.loads(saved['result'])
            if not isinstance(rows,list) or not rows:
                raise ValueError('原货架没有可核的商品列表')
            restored=[]
            names=set()
            for entry in rows:
                if not isinstance(entry,list) or len(entry)!=2:
                    raise ValueError('原货架位置不完整')
                values,pos=entry
                if not isinstance(values,list) or len(values) not in (5,6):
                    raise ValueError('原货架字段不完整')
                offer=Offer(*values)
                if (offer.kind not in KINDS or not isinstance(offer.name,str) or offer.name in names
                        or not ctx.catalog.contains(offer.kind,offer.name) or not isinstance(offer.level,str)
                        or any(type(v) is not int for v in (offer.price,offer.x,offer.y,pos))
                        or not (0<offer.price and 0<=offer.x<1920 and 0<=offer.y<1080 and 0<=pos<1080)):
                    raise ValueError('原货架商品或位置不符')
                names.add(offer.name)
                restored.append((offer,pos))
            return restored,info
        except (ValueError,RecursionError) as error:
            incidents.signal(ctx,'exception',text_only=True,error=error)
            ctx.log('货架记录无法核实 · 同房重新盘点，原交易记录保留')
    # 每次都要看到同向位移才继续。以真实轨道端点为止，不假设所有版本一共七屏。
    while info[1][0]>135:
        ctx.check()
        info=turn(ctx,index,1,info)
    found={}
    ambiguous=set()
    while True:
        ctx.check()
        offers=read_shelf(ctx,info)
        for row in offers:
            # 只排除有歧义的同名格。不同屏有重叠，同名同列同价只能合并一次。
            if row.name in ambiguous:
                continue
            if row.name in found:
                previous,prior_top=found[row.name]
                if (prior_top==info[1][0] or (previous.kind,previous.price)!=(row.kind,row.price)
                        or not position.near(previous.x,0,row.x,0)):
                    ambiguous.add(row.name)
                    found.pop(row.name)
                    ctx.log('本店同名格或单价不唯一，略过 '+row.name)
                continue
            found[row.name]=(row,info[1][0])
        if not info[1][0] or info[1][1]>=994:
            break
        info=turn(ctx,index,-1,info)
    insist(not j.pending and (found or ambiguous),'仍在核对滚动')
    payload=[[[v.kind,v.name,v.price,v.x,v.y,v.level],top] for v,top in found.values()]
    j.record('货架',key,json.dumps(payload,ensure_ascii=False,separators=(',',':')))
    ctx.log('本房在售 '+str([(v.name,v.price) for v,_ in found.values()]))
    return list(found.values()),info

def relocate(ctx,index,row,top,info):
    """返回本帧同列同名亮券格的位置。查看不扣券，不重读盘点时已核实的单价。"""
    def live_cell(frame):
        return cell(frame,row,ctx.catalog,check=ctx.check)
    visited=set()
    while info[1] not in visited:
        visited.add(info[1])
        ctx.check()
        # 单件通知退回柜台时，右上余额已经恢复，第一帧的下一格仍在渐显。
        # 这帧只负责结清原单。选下一件直接取当前图，避免用淡出中的货架反复报缺字。
        epoch=ctx.focus_epoch
        frame=vision.current_frame(ctx)
        prior=ctx.journal.prior or {}
        closing=(prior.get('state')=='确认' and prior['step'].startswith(('buy_', 'till_'))
                 and prior['n']==ctx.journal.seq)
        view=None if closing or frame is None else shell(frame)
        if view is None or view[0]!=info[0] or ctx.focus_epoch!=epoch:
            epoch=ctx.focus_epoch
            frame=ctx.diagnostic_frame()
            view=shell(frame)
        if not view or view[0]!=info[0] or ctx.focus_epoch!=epoch:
            incidents.signal(ctx,'read',frame=frame,attempt=1)
            view=stable(ctx,shell,seconds=1.25,frames=1)
            if not view or view[0]!=info[0]:
                break
            epoch,frame=ctx.hotel_read_epoch,ctx.hotel_last_frame
        # 实收退层后滚条会自行回弹。未选下一件时用同柜台当前轨道重新定位，不拿旧手柄拦交易。
        if not same_shelf(view,info):
            ctx.log(f'柜台滚动位置更新 {info[1]} → {view[1]} · 依同列实物重定位')
        info=view
        visited.add(info[1])
        now=info[1][0]
        insist(not ctx.journal.pending,'原单尚未结清，不能重定位下一件商品')
        live=live_cell(frame)
        if live:
            return live,info,(epoch,frame)
        # 上一件实收刚退，余券已亮而货架还在渐显。若未滚动、同一列缺字，
        # 原帧先交公共纠错，直接换一张读目标格，不把这张淡出图的其他十五格全部重读。
        if abs(now-top)<=max(2,(info[1][1]-now)//150):
            incidents.signal(ctx,'read',frame=frame,attempt=1)
            marks=sale_marks(frame)
            reason=('右栏券标未定位' if not ticket_mark(frame) else
                    '原列无亮券标' if not any(position.near(x,0,row.x,0) for x,_ in marks)
                    else '原列未核实唯一同类同名格')
            ctx.log('柜台待补读 · '+row.name+' · '+reason+' · 查看未发')
            ctx.check()
            frame=ctx.diagnostic_frame()
            current=shell(frame)
            if ctx.focus_epoch!=epoch or not current or current[0]!=info[0]:
                current=stable(ctx,shell,seconds=1.25,frames=1)
                if not current or current[0]!=info[0]:
                    break
                frame=ctx.hotel_last_frame
                epoch=ctx.hotel_read_epoch
            info=current
            now=info[1][0]
            visited.add(info[1])
            live=live_cell(frame)
            if live:
                ctx.log('原柜台补读目标格 · '+row.name+' · 未重扫整屏')
                return live,info,(epoch,frame)
        # 原帧已找过同列余下格，不再用整列价签批读一次、再把同一格单独读第三次。
        if abs(now-top)<=max(2,(info[1][1]-now)//150):
            incidents.signal(ctx,'read',frame=frame,attempt=1)
            def original(f):
                view=shell(f)
                if view and view[0]==info[0]:
                    mark=live_cell(f)
                    if mark:
                        return mark,view
            match=stable(ctx,original,seconds=1.25,frames=1)
            if match:
                mark,current=match
                return mark,current,(ctx.hotel_read_epoch,ctx.hotel_last_frame)
            break
        moved=turn(ctx,index,1 if now>top else -1,info)
        if moved==info:
            break
        info=moved
    # 只搁置本轮尚未选择的单件。已发送或柜台、余额不明时绝不借此继续。
    current=stable(ctx,shell,seconds=2,frames=1)
    insist(current and not ctx.journal.pending and current[0]==info[0],
           '当前柜台或余额未读清，重新读取当前在售列表')
    checked_funds(ctx.journal,index,current[0])
    ctx.log('暂缓未发送商品 '+row.name+' · 原格未核实，不计售罄')
    return None,current,None

def check_reshape_order(j,step,*,ctx):
    """对照本房已实收的催化剂原单与重塑页实扣，返回原始买入凭据、房号和金额。"""
    _,_,room,amount,new=step.split('_',4)
    # 原单可能先经过实收通知。只承认对应买入记录，不把通知当作第二笔购买。
    prior=shop_source(j)
    previous=prior.get('step','')
    buy=previous.replace('till_','buy_',1)
    origin=j.origin(buy)
    paid=prior.get('result','').endswith(' = '+amount) or (previous==buy and buy.startswith('buy_')
          and old_balance(j,int(room),prior)==amount)
    insist(j.pending==step and j.pending_send and j.origin(step) and buy.startswith('buy_'+room+'_')
           and paid and (origin or {}).get('result')=='催化剂'
           and j.receipt(buy) and expected_funds(j,int(room))==int(amount),'没有可核对的重塑原单')
    from modules.hotel.hotel_rewards import shop_evolution
    parent=buy.split('_',4)[-1]
    matched=shop_evolution(ctx,parent,new)
    seat=j.receipt('city_rejoin')
    # shop_source 已核同房续订及原单。旧单旁证或新版关单均须先于本笔重塑准备。
    settled=prior['n']
    if seat and seat['n']>origin['n']:
        settled=max(settled,seat['n']+1)
    detail=j.origin(step)['result']
    insist(matched and detail in ('','进化 '+matched[0]['编号']+' '+matched[1]['编号'])
           and settled<j.origin(step)['n'] and j.origin(step)['n']+1==j.pending_send['n']
           and j.pending_send['step']==step,'商店重塑缺少原件与进化编号的对应关系')
    return origin,int(room),amount

def reshape_room(ctx,index):
    """商店重塑后若直接见到原房，核实同一原单、房号及实扣余额。续订和未断线都不能补点。"""
    from modules.hotel.hotel_city import original,known_room
    from modules.hotel.hotel_room import location,exit_status
    from modules.hotel.hotel_trip import supply_room
    j=ctx.journal
    step=j.pending
    origin,room,amount=check_reshape_order(j,step,ctx=ctx)
    seat=j.receipt('city_rejoin')
    target=original(j)
    total=known_room(j,*target)
    # 同一来源校验已在 check_reshape_order → shop_source 执行，回柜台和回房共用。
    from_seat=bool(seat and seat['n']>origin['n'])
    insist(index==room==target[2] and supply_room(j,room) and origin['n']<j.origin(step)['n'],
           '重塑后回房缺同一笔原单或续订凭据')
    conflict=False
    def returned(frame):
        """原房透出不能销单。首张明确余券冲突立即留图，随后只补读本房本笔。"""
        nonlocal conflict
        at=location(frame)
        if (at and at[:3]==target and (total is None or at[3]==total)
                and not counter_overlay(frame) and header(frame) is None):
            status=exit_status(frame)
            if status and status[0]==room and status[1] is not None:
                if status[1]==amount:
                    return at,status[1]
                if not conflict:
                    from modules.recovery import clicks
                    clicks.failed(ctx,'receipt',frame=frame,pending=True,can_repeat=False)
                    ctx.log('重塑后原房余券与已扣金额不符 · 保留原单补读')
                    conflict=True
    first=None
    if (getattr(ctx,'hotel_dispatch_epoch',None)==ctx.focus_epoch
            and getattr(getattr(ctx,'hotel_dispatch',None),'kind',None)=='门' and ctx.hotel_last_frame is not None):
        first=returned(ctx.hotel_last_frame)
    found=stable(ctx,returned,seconds=2.5,first=first)
    if not found:
        from modules.hotel.hotel_pages import wait_missing
        return wait_missing(ctx,ctx.hotel_last_frame,'重塑后原房任务或余额待核，不重购')
    insist(found[1]==amount,'重塑后回房与已扣金额不一致，保留待核')
    label='续订重塑' if from_seat else '商店重塑'
    confirm(ctx,step,f'{label}后已回第{room}/{found[0][3]}房 · 余 {amount} 券')
    ctx.hotel_life=None

def next_order(ctx,*,once=False,visible=None):
    """先读全店再组合，逐单精确对平。实机已售首格会把票标和右栏挤偏，不能从空识别推定全部售完。"""
    from modules.hotel.hotel_basket import best
    j=ctx.journal
    step=j.pending or shop_source(j).get('step','')
    insist(j.active and step.startswith(SHOP_STEPS),'等待已核实的商店')
    index=shop_index(step)
    info=None
    refreshed=False
    deferred_name=None
    if step.startswith('reshape_shop_'):
        # 已在重塑页读到实扣数。回到原柜台必须保持相同余额，不能再次计扣或假定免费变换成功。
        _,_,room,amount,name=step.split('_',4)
        from modules.hotel.hotel_trip import supply_room
        insist(supply_room(j,index) and not j.in_room(index,'shopdone'),'重塑后不是同一间补给房')
        info=opened(ctx,index,expected=int(amount))
        insist(info and info[0]==int(amount),'重塑后柜台余额变化，停止后续购买')
        if j.pending:
            check_reshape_order(j,step,ctx=ctx)
            confirm(ctx,step,'重塑后已回商店 · '+name+' · 余 '+amount+' 券',counter_room=index)
    if j.pending and step.startswith(('buy_','till_')) or step.startswith('buy_') and unsettled(j,index):
        info=ledger(ctx,index,visible=visible)
    if j.pending and step.startswith('goods_'):
        # 上次只发了查看。按原选择查同名详情，不再翻回旧滚动位置。
        _,_,price0,name=step.split('_',3)
        source=j.origin(step)
        insist(source and j.pending_send and source['n']+1==j.pending_send['n'],'原商品选择缺少送达证据')
        kind=source['result']
        if kind not in KINDS:
            kind=next((k for k in KINDS if ctx.catalog.contains(k,name)),None)
        insist(kind in KINDS,'原选择未核实商品类别')
        item=Offer(kind,name,int(price0),0,0)
        result=purchase(ctx,index,item,expected_funds(j,index),once=once,resuming=True)
        if isinstance(result,UnsentQuote):
            info=result.info
            refreshed=result.amount is not None
            if not refreshed:
                deferred_name=item.name
        elif once:
            return None
        else:
            info=result
    if info is None:
        info=read_scroll(ctx,index)
    checked_funds(j,index,info[0])
    # 先核清实际送达及原件。余额为零时没有可支付的正价商品，货架空白也能正常离店。
    if info[0]==0:
        ctx.log('本房实读零券 · 无未结购买，直接离店')
        return info
    catalog,info=listing(ctx,index,info,refresh=refreshed)
    rows={v.name:(v,y) for v,y in catalog}
    # 未定位商品只影响本店，不能写入“整关未解锁”的交接状态。换店或换局即清。
    scope=(j.begin,index,j.receipt('shop_open_'+str(index))['n'],
           tuple((v.kind,v.name,v.price) for v,_ in catalog))
    if getattr(ctx,'hotel_skip_scope',None)!=scope:
        ctx.hotel_skip_scope=scope
        ctx.hotel_postponed_goods=set()
    postponed=ctx.hotel_postponed_goods
    if deferred_name:
        postponed.add(deferred_name)
    # 最多复盘一轮已证实的改价。每一轮只从有限的当前清单中取下一件，不重发任何在途订单。
    remaining_steps=len(catalog)+1
    while remaining_steps:
        remaining_steps-=1
        ctx.check()
        remaining=[r for r,_ in catalog if r.name not in postponed]
        plan=best(ctx,index,remaining,info[0])
        if not plan:
            bought={r['step'].split('_')[-1] for r in j.in_room(index,'buy')}
            rest=[v.name for v,_ in catalog if v.name not in bought]
            ctx.log('本店已核 '+str(len(bought))+' 笔 · 其余 '+str(rest)+' · 本店暂缓 '+str(sorted(postponed)))
            return info
        item=plan[0]
        mark,info,located=relocate(ctx,index,*rows[item.name],info)
        if mark is None:
            postponed.add(item.name)
            continue
        # 只更新随滚动改变的实际坐标。本次开店核实过的单价不因查看重读。
        current=replace(item,x=mark[0],y=mark[1])
        result=purchase(ctx,index,current,info[0],once=once,located=located)
        if isinstance(result,UnsentQuote):
            info=result.info
            checked_funds(j,index,info[0])
            if result.amount is None or refreshed:
                postponed.add(item.name)
                continue
            refreshed=True
            catalog,info=listing(ctx,index,info,refresh=True)
            rows={v.name:(v,y) for v,y in catalog}
            ctx.hotel_skip_scope=(*scope[:3],tuple((v.kind,v.name,v.price) for v,_ in catalog))
            postponed=ctx.hotel_postponed_goods=set()
            remaining_steps=len(catalog)+1
            continue
        if once:
            # 动作发出后立即交还分派，重塑、实收、原柜台可任意插入。
            return None
        info=result
    insist(False,'店内交易步数与商品数不符')


@vision.frame_value
def can_depart(frame):
    """已结清，Esc 不再全读货架。实际商店双标题仍在且没有独立弹窗即可返回。"""
    if not shop_title(frame) or counter_overlay(frame):
        return False
    window=layout.expanded(frame,[(590,349,1321,737)])
    return not (window.dialog() or window.blocking_notice() or competing_action(window)
                or window.has('确认购买','是否','取消','兑换','支付','充值','确认消耗'))


def depart(ctx,index,info=None,*,visible=None):
    """柜台已核清实收和余券。离店只确认同房选门，不让地面装饰挡住已经办结的订单。"""
    from modules.hotel.hotel_room import exit_status
    j=ctx.journal
    if not j.pending:
        insist(info and j.active and j.receipt('shop_open_'+str(index)) and not j.in_room(index,'shopdone'),
               '未读到结清的货架')
        checked_funds(j,index,info[0])
        name='shopdone_'+str(index)+'_'+str(info[0])
        press(ctx,name,can_depart,'esc')
    name=j.pending
    insist(name.startswith('shopdone_'+str(index)+'_'),'上一笔待结')
    def returned(f):
        """只认原房和选门任务。柜台或独立通知还在就继续等，不向地面重发 Esc。"""
        now=exit_status(f,numbers=False)
        # 按 Esc 后第一帧保留柜台。等待器仅以 None 表示还要换帧，False 是已读数据。
        if now and now[0]==index and not shop_title(f) and not counter_overlay(f):
            return True
        return None
    # 只有已发离柜后新分派的同代次选门帧可复用。最初按 Esc 使用的柜台图没有这个资格。
    seen=(visible is not None and j.pending_send and getattr(ctx,'hotel_dispatch_epoch',None)==ctx.focus_epoch
          and getattr(getattr(ctx,'hotel_dispatch',None),'kind',None)=='门' and returned(visible))
    if not seen:
        seen=stable(ctx,returned,seconds=7,frames=1)
    insist(seen,'离店后等待原房选门任务')
    confirm(ctx,name,'已离店 · 第'+str(index)+'房 · 柜台余 '+name.rsplit('_',1)[1]+' 券')
