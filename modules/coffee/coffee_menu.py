"""营业列表、页签、讲解与解锁状态的画面识别。"""

import re
import numpy as np
from modules.control.vision import vision,position
from modules.coffee import coffee_locate as locate

from modules.coffee.coffee_modes import (
    DAILY,
    PEAK,
    PEAK_LOCKED,
    _valid,
    _read,
)


# 首次教学的整句和第二张的正文关键词来自自采教学画面与调用方。标题与正文必须分属两个区域。
GUIDES = {DAILY: "通过左侧的订单需求，正确添加配料，制作出令顾客满意的咖啡。", "特殊小游戏": "特殊步骤"}
# 峰值右栏的三行玩法说明会出现购买、兑换。逐行看位置与文意，不要求淡入中的三行同时读全。
_DESCRIPTION = (
    ("在传声管咖啡厅，购买部分饮品（基本为当季新品）可获得积", 412),
    ("分，用于兑换传声管咖啡厅的特色茶具。但在某些时间段，会", 442),
    ("特许购买所有饮品都能获得积分，因此许多顾客会特意挑这个", 470),
)
# 国服「首关」「满行程」「峰值锁定」标题中心分别为 (160,66)、(180,124)、(422,124)。
# 对照四种宽度，标题留 61 像素半宽可剔除左侧标点，页签留 58 像素可把遮挡时的残字识别为缺项。
_TABS = ((99,43,221,89), (122,104,238,144), (364,104,480,144))
_TAB_REGIONS=((75,26,252,103),(80,92,262,164),(330,91,520,158))
_MENU_PRIMARY=(*_TABS,(1600,908,1732,958))
_MENU_WIDE=((91,36,230,96),(112,97,248,153),(352,97,492,153),(1588,901,1744,965))
_PEAK_START=(1530,897,1770,982)
_START_NAMES=("开始制作","开始营业")
_DIALOG = ("是否", "重置", "取消", "确认", "补充", "消耗", "结算", "领取", "放弃", "暂停", "退出", "失败")


@locate.memo_frame
def _menu_words(frame):
    """原位快读与页签判色共用同一批文字。只在两张页签原文均在位时使用固定底色。"""
    return _menu_read(frame,_MENU_PRIMARY)


def _menu_read(frame,boxes):
    """页签和开始文字这里只是列表线索，核价开局另查控件原文和实际边界。"""
    rows=_read(frame,boxes)
    fields=(("咖啡工坊",),(DAILY,),(PEAK,),_START_NAMES)
    return tuple(locate.review_word(frame,box,row,names)
                 for box,row,names in zip(boxes,rows,fields))


@locate.memo_frame
def _active_tab(frame):
    """检查日常、峰值页签的一亮一暗关系，返回已选中的模式。"""
    if not _valid(frame):
        return False
    # 选中页签白底约占 88%，未选中页签黑底。对调后沿用相同限制，弹窗暗罩不算选中。
    daily = np.mean(frame[100:144, 100:251, 1] > 181)
    busy = np.mean(frame[99:145, 332:511, 1] > 181)
    if busy>.72 and daily<.12 or daily>.72 and busy<.12:
        words=_menu_words(frame)
        if len(words)==4 and all(s==name and vision.literal_score(name,q) for (s,q),name in zip(words[1:3],(DAILY,PEAK))):
            return PEAK if busy>.72 else DAILY
    # 页签独立移动时，原位置的其他高亮无效。按同帧各自的实测文字重新确认一亮一暗。
    lights=[]
    previous=None
    for name,region,cx,box in ((DAILY,_TAB_REGIONS[1],180,(100,100,251,144)),
                               (PEAK,_TAB_REGIONS[2],422,(332,99,511,145))):
        label=vision.local_label(frame,(name,),region,heading=name in vision.PAGE_WORDS)
        if not label or not label.bounds or previous and previous.bounds[2]>=label.bounds[0]:
            return None
        previous=label
        offset=locate.offset(label,cx,124)
        patch=locate.area(frame,box,offset)
        if patch is None:
            # 页签外侧留白可能越界。仍须有完整实测原文，不能在旧位置取背景色。
            clipped=locate.word_boxes(label,(box,),offset)
            if not clipped:
                return None
            x,y,r,b=clipped[0]
            patch=frame[y:b,x:r]
        lights.append(np.mean(patch[:,:,1]>181))
    daily,busy=lights
    if busy>.72 and daily<.12:
        return PEAK
    return DAILY if daily>.72 and busy<.12 else None


def _tab(frame,peak):
    return _valid(frame) and _active_tab(frame)==(PEAK if peak else DAILY)


def _row(i):
    """将从零开始的行号换成点击中心纵坐标，七行之间相隔 320/3 像素。"""
    return round(248 + 320 * i / 3)


def _border(frame,i,move=(0,0)):
    """已定位到这一行后只读它的上下两条白边。不能把相邻行的上边当作本行下边。"""
    y=_row(i)
    for a,b in ((-49,-42),(44,52)):
        strip=locate.area(frame,(260,y+a,345,y+b),move)
        if strip is None or (strip[:,:,1]>222).mean(axis=1).max()<=.82:
            return False
    return True


def _marks_of_rows(frame,move):
    """整组列表允许平移，选择动画还需上下边具有共同的相对位移和原卡片高度。"""
    marked=[]
    for i in range(7):
        if _border(frame,i,move):
            marked.append(i)
            continue
        # 末行靠近边缘时可能只有搜索留白越界。上下边仍须分别可见且间距符合这一枚框。
        cx,cy=230+move[0],_row(i)+move[1]
        top=max(0,cy-60)
        strip=frame[top:min(cy+62,frame.shape[0]),cx+9:cx+121]
        if strip.shape[1]!=112:
            continue
        bright=strip[:,:,1]>222
        edges=np.flatnonzero((bright[:,:52].mean(axis=1)>.82)&(bright[:,52:].mean(axis=1)>.82))+top-cy
        if any(90<=b-a<=97 for a in edges if -59<=a<=-33 for b in edges if 34<=b<=60):
            marked.append(i)
    return marked


def _levels_at(frame,move):
    opened=[]
    locked=False
    for i in range(7):
        y=_row(i)
        light=locate.area(frame,(300,y-16,335,y+31),move)
        if light is None:
            return ()
        if (light[:,:,1]>165).mean()<.90:
            lock=locate.area(frame,(410,y-16,437,y+17),move)
            if (lock is None or not 70<=np.median(light[:,:,1])<=140
                    or not .30<=(lock[:,:,1]>175).mean()<=.79 or _border(frame,i,move)):
                return ()
            locked=True
            continue
        if locked:
            return ()
        earned=[]
        for x in (98,133,168):
            icon=locate.area(frame,(x-12,y+10,x+12,y+35),move)
            if icon is None:
                return ()
            dark=(icon[:,:,1]<110).mean()
            if dark>.18 and (icon[:,:,1]>150).mean()>.12:
                earned.append(True)
            elif dark<.06 and .11<(icon[:,:,1]<173).mean()<.78:
                earned.append(False)
            else:
                return ()
        opened.append(sum(earned))
    return tuple(opened)


def _find_grid(frame):
    """用七行重复结构定位整列。相邻卡片间距约 107，小于搜索范围，不能按最近一行猜关号。"""
    import cv2
    # 在各轴全部候选中筛掉无法同时覆盖三颗星、行底色及连续锁定状态的位移。
    radius=position.RADIUS
    green=frame[:,:437+radius,1]
    def integral(mask):
        return cv2.integral(mask.astype(np.uint8))
    dark=integral(green<110)
    light=integral(green>165)
    mid=integral(green<173)
    lock=integral(green>175)
    # 先覆盖两个端点。只排除第一颗星已被客户区切掉的候选，不能以残星判断零星关。
    xs=np.arange(-radius,radius+1,dtype=np.int32)
    xs=xs[xs+98-12>=0]
    bright=integral(green>150)
    low=integral(green<70)
    high=integral(green>140)
    ys=np.arange(-radius,radius+1,dtype=np.int32)
    dx,dy=np.meshgrid(xs,ys)
    dx,dy=dx.ravel(),dy.ravel()
    def ratio(image,x,y,w,h):
        a,b=dx+x,dy+y
        return (image[b+h,a+w]-image[b,a+w]-image[b+h,a]+image[b,a])/(w*h)
    tail=np.zeros(len(dx),dtype=bool)
    # 每行记录实测星数，-1 表示锁。后面以整组真实结果区分候选，不按接近原位打分。
    states=np.empty((len(dx),7),dtype=np.int8)
    for i in range(7):
        y=_row(i)
        bg=ratio(light,300,y-16,35,47)
        open_row=(bg>=.90)&~tail
        pad=ratio(lock,410,y-16,27,33)
        # 35×47 为奇数块，过半像素低于 70 或高于 140 等价于锁行中位数越界。
        closed=((bg<.90)&(pad>=.30)&(pad<=.79)&(ratio(low,300,y-16,35,47)<.5)
                &(ratio(high,300,y-16,35,47)<.5)) if i else np.zeros_like(tail)
        stars=np.zeros(len(dx),dtype=np.int8)
        for x in (98,133,168):
            d=ratio(dark,x-12,y+10,24,25)
            m=ratio(mid,x-12,y+10,24,25)
            earned=(d>.18)&(ratio(bright,x-12,y+10,24,25)>.12)
            stars+=earned
            open_row&=earned|((d<.06)&(m>.11)&(m<.78))
        ok=open_row|closed
        states[:,i]=np.where(open_row,stars,-1)
        states=states[ok]
        dx,dy,tail=dx[ok],dy[ok],closed[ok]
        if not len(dx):
            return None
    # 在全部候选上投影白边，不能用排序前 32 个代替完整验证。
    edge=integral(green>222)
    lines=edge[1:]-edge[:-1]
    def edge_rows(width):
        return (lines[:,width:]-lines[:,:-width])>.82*width
    narrow=edge_rows(85)
    # 左右亮边分别占 52 和 60 列。必须是同一行上的同一条横线。
    broad=edge_rows(52)[:,:green.shape[1]-112+1]&edge_rows(60)[:,52:]
    def bands(mask,cy,left,start,end):
        rows=cy[:,None]+np.arange(start,end)
        return ((rows>=0)&(rows<mask.shape[0])
                &mask[rows.clip(0,mask.shape[0]-1),(dx+left)[:,None]])
    marked=np.zeros_like(states,dtype=bool)
    for i in range(7):
        cy=dy+_row(i)
        # 与 _border 和 _marks_of_rows 同步，完整窄框优先，动画帧按上下横边的真实间距配对。
        direct=((cy+52<=len(green))&bands(narrow,cy,260,-49,-42).any(axis=1)
                &bands(narrow,cy,260,44,52).any(axis=1))
        upper=bands(broad,cy,239,-59,-32)
        lower=bands(broad,cy,239,34,61)
        marked[:,i]=direct
        for distance in range(90,98):
            # 下沿起点 34 与上沿起点 -59 相隔 93，按两侧共同可见的列切片。
            delta=distance-93
            left=max(0,-delta)
            right=min(upper.shape[1],lower.shape[1]-delta)
            marked[:,i]|=(upper[:,left:right]&lower[:,left+delta:right+delta]).any(axis=1)
    ok=(marked.sum(axis=1)==1)&~((states<0)&marked).any(axis=1)
    dx,dy=dx[ok],dy[ok]
    if not len(dx):
        return None
    states,marked=states[ok],marked[ok]
    # 只比较通过全套结构验证的结果。不同关、不同星数或间隔一整星/半行的另一解均不授权。
    if (np.any(states!=states[0]) or np.any(marked!=marked[0])
            or np.ptp(dx)>=35 or 2*np.ptp(dy)>=_row(1)-_row(0)):
        return None
    index=int(np.argmin(abs(dx-np.median(dx))+abs(dy-np.median(dy))))
    move=int(dx[index]),int(dy[index])
    levels=_levels_at(frame,move)
    expected=tuple(int(n) for n in states[index] if n>=0)
    selected=np.flatnonzero(marked[index]).tolist()
    if levels and levels==expected and _marks_of_rows(frame,move)==selected:
        return move,levels,selected[0]
    return None


@locate.memo_frame
def _grid(frame):
    if not _tab(frame,False):
        return None
    levels=_levels_at(frame,(0,0))
    marked=_marks_of_rows(frame,(0,0)) if levels else ()
    if len(marked)==1 and marked[0]<len(levels):
        return (0,0),levels,marked[0]
    return _find_grid(frame)


def row_point(frame,index):
    """返回当前帧确实已解锁的指定行落点。实际输入还须核实名字、行序、高亮和原票。"""
    grid=_grid(frame)
    if not grid or type(index) is not int or not 0<=index<len(grid[1]):
        return None
    return locate.point(230,_row(index),grid[0])


def row_covers(frame,index,point):
    """看护用同帧整列实测行序核对原点。仅取星图右缘和明暗采样带之间的行内区域。"""
    center=row_point(frame,index)
    if not center or point is None:
        return False
    x,y=center
    return x+(168+12-230)<=point[0]<x+(300-230) and y-16<=point[1]<y+31


def selectable_row(frame,source,levels,index,point):
    """左栏切行只看行序和解锁状态。悬停时旧选中行和目标行可以同时发亮。"""
    grid=_grid(source)
    if not grid or grid[1]!=levels or not row_covers(source,index,point):
        return False
    # 先在上帧实测偏移处读新图的七行结构。列表有位移时重新定位，原点仍须在同一行内。
    if len(_levels_at(frame,grid[0]))==len(levels):
        return True
    current=_grid(frame)
    return bool(current and len(current[1])==len(levels) and row_covers(frame,index,point))


def highlighted(frame,levels):
    grid=_grid(frame)
    if not grid or not levels or grid[1]!=levels:
        return None
    # 原位和重定位两条路径都已验证整列且只有一个开放行高亮。
    return grid[2]


def inspect_levels(frame):
    grid=_grid(frame)
    return grid[1] if grid else ()


def _menu_titles(words):
    """同一帧固定的工坊标题与两个页签均须存在。允许一字误差，不为开局、数值或退出提供证据。"""
    return len(words)==3 and all(vision.page_word(word,q,(name,))
                                  for (word,q),name in zip(words,("咖啡工坊",DAILY,PEAK)))


def _heading(page,frame,name,area):
    return locate.unique(page,frame,(name,),area,heading=True)


def _tabs_readable(frame,words):
    if _menu_titles(words):
        return True
    for i,(name,box) in enumerate(zip(("咖啡工坊",DAILY,PEAK),_TAB_REGIONS)):
        if len(words)==3 and vision.page_word(*words[i],(name,)):
            continue
        if not vision.local_label(frame,(name,),box,heading=name in vision.PAGE_WORDS):
            return False
    return True


@locate.one_read
@locate.memo_frame
def menu_label(frame):
    """原框快速证明列表完整。此入口只识别页面，开局须另取实际文字中心及同帧报价。"""
    if not _tab(frame,False):
        return None
    for boxes in (_MENU_PRIMARY,_MENU_WIDE):
        words=_menu_words(frame) if boxes is _MENU_PRIMARY else _menu_read(frame,boxes)
        if len(words)==4 and _menu_titles(words[:3]) and words[-1][0]=="开始制作" and locate.readable(words[-1][1]):
            return vision.Label("开始制作",1666,933,words[-1][1],sample=boxes[-1])
    if _tabs_readable(frame,words[:3]):
        measured=locate.local_text(frame,_START_NAMES,(1564,888,1768,980),similar=False)
        if measured and measured.text=="开始制作":
            return measured
    return None


def _start_proof(frame,boxes,label,*,view_only):
    """只读列表用普通文字门槛。实际开局会登记原票，实测按钮和独立复读都保留原门槛。"""
    # 只读切关或返回已经有唯一完整原文和对应页签，不另拿两张裁片复读同一个按钮。
    if view_only:
        return bool(label.bounds and not label.sample and locate.readable(label.confidence))
    minimum=.65
    reads=vision.words_at(frame,*boxes)
    if any(s and s!=label.text and q>=minimum for s,q in reads):
        return False
    if any(s==label.text and minimum<=q<=1 for s,q in reads):
        return True
    return any(s==label.text and minimum<=q<=1 for s,q in (
        locate.review_word(frame,box,row,(label.text,),minimum=minimum) for box,row in zip(boxes,reads)))


def daily_start(page,frame,*,view_only=False):
    """日常开始必须有唯一真实原文字心。标题、页签与当前高亮分别核验。"""
    # _listing 在同一张整页逐项验证工坊、双页签、行和关名。此处不再要求原框同时读全。
    if not _tab(frame,False):
        return None
    measured=_start_label(page,frame,view_only=view_only,region=(1564,888,1768,980))
    if not measured or measured.text!="开始制作":
        return None
    boxes=locate.word_boxes(measured,((1600,908,1732,958),(1590,904,1742,962)),
                            locate.offset(measured,1666,933))
    if not boxes:
        return None
    if not _start_proof(frame,boxes,measured,view_only=view_only):
        return None
    return measured,measured


def peak_tab(page,frame,*,from_daily=False):
    """只返回实测峰值页签，换页前还要有日常选中和三处菜单文字。"""
    tab=_heading(page,frame,PEAK,_TAB_REGIONS[2])
    if not tab:
        return None
    if from_daily and (not _tab(frame,False) or any(t.text==PEAK and not position.inside(
            t.x,t.y,_TAB_REGIONS[2]) for t in page.labels) or not _tabs_readable(frame,_menu_words(frame)[:3])):
        return None
    return tab


@locate.memo_page
def peak_page(page,frame):
    """历史营收、营业奖励和峰值说明位于独立区域，不能由顶栏同名页签代替。"""
    return bool(_tab(frame,True) and _heading(page,frame,"咖啡工坊",_TAB_REGIONS[0])
                and _heading(page,frame,DAILY,_TAB_REGIONS[1]) and peak_tab(page,frame)
                and _heading(page,frame,PEAK,(1275,206,1493,287))
                and _heading(page,frame,"历史最高营收额",(1253,343,1475,405))
                and _heading(page,frame,"营业奖励",(1249,520,1430,590)))


def daily_tab(page,frame):
    """从峰值返回日常只用本帧实测日常页签。"""
    if not _valid(frame):
        return None
    clean=menu_page(page,frame).safe()
    # peak_state 已在同帧核过工坊标题、双页签和峰值右栏。
    if peak_state(clean,frame,view_only=True):
        return _heading(clean,frame,DAILY,_TAB_REGIONS[1])
    return None


def _peak_start(frame,label,*,view_only=False):
    """跟随实测文字重读整行。任何动作名称冲突、跨屏截字均不授予开局。"""
    if not label or label.text not in _START_NAMES or not _tab(frame,True):
        return False
    move=locate.offset(label,1645,940)
    if move is None:
        return False
    boxes=locate.word_boxes(label,((1596,918,1697,962),(1580,914,1711,966),(1573,912,1717,968)),move)
    if not boxes:
        return False
    return _start_proof(frame,boxes,label,view_only=view_only)


def _start_label(page,frame,*,view_only=False,region=_PEAK_START):
    if sum(t.text in _START_NAMES for t in page.labels)>1:
        return None
    if view_only:
        return locate.caption(page,_START_NAMES,region,frame=frame)
    return locate.unique(page,frame,_START_NAMES,region)


def peak_state(page,frame,*,view_only=True):
    """保持导航接口。开局另取同一次判页的真实按钮，不重复识别。"""
    return _peak_details(page,frame,view_only=view_only)[0]


@locate.one_read
def _peak_details(page,frame,*,view_only):
    """导航默认只认页面和红条。开局由 _listing 明确要求更严格的实际按钮复核。"""
    if not peak_page(page,frame) or page.safe().has(*_DIALOG,"确定"):
        return None,None
    locked=locate.caption(page,("需要通关经典模式",),(1500,898,1780,986),frame=frame)
    start=_start_label(page,frame,view_only=view_only)
    if bool(locked)==bool(start):
        return None,None
    anchor=locked or start
    move=locate.offset(anchor,1645,940)
    strip=locate.area(frame,(1490,926,1544,955),move)
    if strip is None:
        return None,None
    red=np.mean(strip[:,:,2].astype(np.int16)-strip[:,:,1]>28)
    if locked and red>.70:
        return PEAK_LOCKED,None
    if start and red<.08 and not page.has("需要通关","未解锁") and _peak_start(frame,start,view_only=view_only):
        return PEAK,start
    return None,None


def guide_loading(page):
    """只在教学标题和底部原位确定同框时允许等正文。没有完整说明时不给点击资格。"""
    buttons=[t for t in page.labels if t.text=="确定"]
    return bool(len(buttons)==1 and position.inside(buttons[0].x,buttons[0].y,(928,994,994,1033))
                and page.safe().only(tuple(GUIDES),(532,147,735,209))
                and not page.has(*_DIALOG,"价格","行程","协议","登录"))


def _guide_title(page):
    """只认实拍教学框的唯一标题。原文低分时仍交给窄框复读，不把正文或按钮改写成标题。"""
    found=[]
    for t in page.labels:
        if position.inside(t.x,t.y,(532,147,735,209)):
            name=t.text if t.text in GUIDES else vision.page_word(t.text,t.confidence,tuple(GUIDES))
            if name:
                found.append(vision.Label(name,t.x,t.y,t.confidence,bounds=t.bounds,sample=t.sample))
    return found[0] if len(found)==1 else None


def _guide_body(page,title):
    """教学正文单独定位。标题相同也不能把另一段说明当成原页的补点依据。"""
    lines=[t.text for t in page.labels if GUIDES[title.text] in t.text and t.bounds and not t.sample
           and position.inside(t.x,t.y,(626,705,1293,889)) and locate.readable(t.confidence)]
    return lines[0] if len(lines)==1 else None


def _guide_id(page,note):
    """仅接受 _guide 已核实的原教学与唯一底部确定区，不用固定点击位置比较字心。"""
    if not note:
        return None
    title,button=note
    body=_guide_body(page,title)
    if not body or button.text!="确定":
        return None
    return title.text,body,button.text


def _guide(page, frame):
    """从首次教学画面核对标题、独立正文、底部按钮两种裁剪，返回标题和按钮或空。"""
    if not _valid(frame) or page.safe().has(*_DIALOG, "价格", "行程"):
        return None
    title=_guide_title(page)
    if not title:
        return None
    if not _guide_body(page,title):
        return None
    # 只恢复漏识别的底部教学按钮，别处已有「确定」或多个同名候选时不得改写。
    buttons = [t for t in page.labels if t.text == "确定"]
    if len(buttons)>1:
        return None
    button=locate.caption(page,("确定",),(924,992,995,1036),frame=frame)
    move=locate.offset(button,960,1011)
    if move is None or title.y>=button.y:
        return None
    boxes=locate.word_boxes(button,((924,992,995,1036),(928,994,994,1033)),move)
    if not boxes:
        return None
    words=[locate.review_word(frame,box,row,("确定",)) for box,row in zip(boxes,_read(frame,boxes))]
    # 只有教学正文、标题和唯一按钮都成立时才用普通页面门槛。收费确认不经过这里。
    scores=[q for w,q in words if w=="确定" and locate.readable(q)]
    if not scores or any(w not in ("","确定") and locate.readable(q) for w,q in words):
        return None
    if len(scores)<2 and not (buttons and locate.readable(buttons[0].confidence)):
        return None
    # 原文低分或错字须另一裁剪证实，不能把正文或确认控件当标题。
    if not page.exact((title.text,),(532,147,735,209)):
        shift=locate.offset(title,622,176)
        crops=locate.word_boxes(title,((541,152,702,201),),shift)
        if not crops:
            return None
        crop=crops[0]
        first=_read(frame,(crop,))
        if not first:
            return None
        check=locate.review_word(frame,crop,first[0],tuple(GUIDES))
        if vision.page_word(*check,tuple(GUIDES))!=title.text:
            return None
        title=vision.Label(title.text,title.x,title.y,check[1],bounds=title.bounds)
    # 只在本帧标题、正文和底部按钮都通过后，豁免这一枚实测确定。其余遮挡与风险原样保留。
    if not button.bounds or buttons and not button.same_detection(buttons[0]):
        return None
    if page.without_controls(button).blocking_notice():
        return None
    return title,button


def introduction(page, frame):
    """传入首次教学页及同帧截图，返回经局部复核的唯一确认按钮，失败时返回空。"""
    result = _guide(page, frame)
    return result[1] if result else None


def peak_description(label):
    """判断一个标签是否属于峰值页右栏的长说明。短操作按钮、中央弹窗从不匹配。"""
    # 1080p 实拍排版中心 x=1568，行距约 29。只接受原句或至少 14 字的原句片段，容许换行裁剪。
    text=re.sub(r"[^\u4e00-\u9fff]","",label.text)
    if len(text)<14:
        return False
    return any(position.inside(label.x,label.y,(1410,y-11,1735,y+11)) and text in re.sub(r"[^\u4e00-\u9fff]","",line)
               for line,y in _DESCRIPTION)


def menu_page(page, frame):
    """对导航传入的整页识别作窄范围修正。其他页面、额外提示、重复文字均原样保留。"""
    if page.has("购买", "兑换") and peak_page(page, frame):
        # 动画中部分行仍在出现。只丢弃属于右侧解释的那一行，其他消费关键词仍交给安全检查。
        return vision.Page(tuple(t for t in page.labels if not peak_description(t)))
    title=_guide_title(page)
    if title:
        # 只对本帧唯一且已有原文的教学正文补证。后续两层看护和补点身份都读取这一条原文。
        body=[t for t in page.labels if t.bounds and not t.sample and GUIDES[title.text] in t.text
              and position.inside(t.x,t.y,(626,705,1293,889))]
        if len(body)==1 and not locate.readable(body[0].confidence) and _valid(frame):
            old=body[0]
            line=vision.ocr_review.measured(frame,old,(old.text,),locate.PAGE_MIN)
            if locate.readable(line.confidence):
                page=vision.Page(tuple(line if t is old else t for t in page.labels),source=page.source)
        found = _guide(page, frame)
        if found:
            title, button = found
            # 只用同帧实测对象替换确定键，保留其它位置的同名项供下一层否决。
            remaining=page.without_controls(button)
            keep=tuple(t for t in remaining.labels if not (
                (t.x,t.y)==(title.x,title.y) and (t.text==title.text
                    or vision.page_word(t.text,t.confidence,tuple(GUIDES))==title.text)))
            return vision.Page((*keep, title, button))
    return page
