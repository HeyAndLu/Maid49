"""局内免费催化剂。卡名、标签、效果和本局主控均需成立，任何付费或有损选择保持原状。"""
from modules.hotel import hotel_layout as layout
from dataclasses import dataclass
from modules.hotel import hotel_vision as vision
from modules.hotel.hotel_session import insist
import re
from modules.control.vision import position
from modules.hotel.hotel_actions import click,confirm,stable

# 原窗三列卡片，宽约 360，中心相距 463。独立取名、效果、下方两行可能的标签与右下确认区。
CENTERS=(497,960,1423)
BOXES=[(38,30,365,108),(1282,23,1564,100),(1650,22,1817,95),(1550,944,1890,1033)]+[(x-131,388,x+131,494) for x in CENTERS]+[(x-161,501,x+165,619) for x in CENTERS]+[(x-154,637,x+148,738) for x in CENTERS]
DANGER=('消耗','售价','支付','重置','刷新','购买','兑换','替换','覆盖','失去','扣除','精力','放弃','是否','取消','需要支付','销毁','丢弃','招待券不足')

@dataclass(frozen=True)
class Card:
    """从实机卡片同列读到的卡名、标签、正文和中心，不能按编号猜未显示效果。"""
    name:str
    tags:tuple
    description:str
    x:int
    upgrade:bool=False

INCOMPLETE='旁列待核'

# 只在已确认的免费卡正文中区分效果与控制项。购买按钮、价签、支付提示不能借卡面文字放行。
EFFECT_WORDS=('购买','消耗','刷新','兑换','补充','使用道具','抽取')

def descriptive(line):
    text=layout.word(line.text)
    return (line.bounds and text not in EFFECT_WORDS and any(w in text for w in EFFECT_WORDS)
            and not re.search(r'是否|确认|确定|取消|支付|充值|扣除|标价|售价|不足|余额|体力|精力|立即购买|[￥¥$]',text))

def effect_line(line,body):
    """同列语境允许换行、标点和末尾漏字。单独的购买价签或扣券数不当作被动。"""
    text=layout.word(line.text)
    if not descriptive(line):
        return False
    if '购买' in text:
        # 原图可在“购买”和“价格”之间换行，短句只在本列连续的折价说明中成立。
        return bool(body.count('购买')==1 and re.search(r'购买价(?:格)?.{0,2}(?:降低|下调|减少|折扣)',body)
                    and ('购买价' in text or text.endswith('购买')) and not re.search(r'购买\d|元|招待券',text))
    if '刷新' in text:
        return body.count('刷新')==1 and '额外刷新' in body and '奖励' in body
    if '消耗' in text and body.count('消耗')==1:
        return bool(re.search(r'累[计积]消耗\d+张(?:入住)?招待券后.*触发.*纪念品',body)
                    or re.search(r'消耗(?:该)?目标\d+层持续伤害|消耗[【\[]?复仇之火',body))
    return False


def offer_controls(page):
    """不明确的说明和弹层交原页重读，真实验证仍交本人。"""
    page.check_update()
    if page.blocking_notice() or page.has(*DANGER,*EFFECT_WORDS):
        return False
    page.safe()
    return True


def free_panel(frame,kind):
    """本帧仅做一次标题、原列和免费操作区判定，原卡文字完整保留给评分。"""
    def read():
        from modules.hotel.hotel_rewards import COLUMNS,HEADER
        if kind=='催化剂':
            cols,boxes,top,bottom=CENTERS,BOXES,500,619
        else:
            cols,boxes,top,bottom=COLUMNS,[*HEADER,*[(x-159,399,x+159,705) for x in COLUMNS]],463,705
        page=vision.sections(vision.panel(frame,kind),boxes)
        if not all(layout.page_text(frame,page,t,box) for t,box in zip((kind+'选择','查看'+kind),boxes)):
            return None
        if page.blocking_notice() or not free_row(frame):
            return None
        verified=[]
        physical=[]
        from dataclasses import replace
        for x in cols:
            group=[t for t in page.labels if abs(t.x-x)<164 and top<=t.y<bottom]
            if not any(descriptive(t) for t in group):
                continue
            delta=layout.offset(frame,('卡',kind,x))
            if delta is None:
                continue
            body=layout.word(''.join(t.text for t in sorted(group,key=lambda t:(t.y,t.x))))
            for t in group:
                if effect_line(t,body) and (bounds:=layout.shifted(t.bounds,delta)):
                    verified.append(t)
                    physical.append(replace(t,x=t.x+delta[0],y=t.y+delta[1],bounds=bounds))
        controls=page.without_controls(*verified) if verified else page
        if offer_controls(controls) and clear_offer(frame,physical):
            layout.remember(frame,'中屏免费选卡无遮挡',lambda:True)
            return page
        return None
    return layout.remember(frame,('免费选择页面',kind),read)


def side_card(frame,kind,cols,x):
    """一张旁卡漏字只参与列边界与免费排险，不提供名称、收益、点击或跨次确认资格。"""
    grid=layout.card_grid(frame,kind,cols)
    if not grid:
        return None
    side=grid[cols.index(x)][1:]
    box=layout.shifted((x-158,388,x+158,738),side)
    if not box:
        return None
    panel=vision.sections(frame,(box,))
    if offer_controls(panel) and not panel.has('标价','费用','确认'):
        return Card(INCOMPLETE+str(cols.index(x)+1),(),'',x)


def cards(frame,focus=None):
    """仅解析一次性三选一，返回同一页的候选元组。报价与覆盖弹窗不属于免费奖励。"""
    p=free_panel(frame,'催化剂')
    if p is None:
        return None
    def col(cx,top,bottom):
        """筛选同列同一段文字，避免读到相邻卡。"""
        return [t for t in p.labels if abs(t.x-cx)<164 and top<=t.y<bottom and t.confidence>.56]
    items=[]
    for x in CENTERS:
        # 选后只复核当前列。其他列不再参与打分，但仍纳入上面的弹框和价格筛查。
        if focus is not None and x!=focus:
            continue
        if layout.offset(frame,('卡','催化剂',x)) is None:
            unknown=side_card(frame,'催化剂',CENTERS,x)
            if not unknown:
                return None
            items.append(unknown)
            continue
        title=col(x,439,485)
        tags=tuple(t.text for t in sorted(col(x,639,730),key=lambda t:t.x))
        desc=''.join(t.text for t in sorted(col(x,500,618),key=lambda t:t.y))
        if len(title)!=1:
            # 等级箭头或高亮闪光会使卡名与上方文字合框，只补同一列标题窄行。
            labels=vision.words_at(vision.panel(frame,'催化剂'),(x-84,439,x+85,476),(x-83,439,x+82,484))
            if labels[0][0]!=labels[1][0] or min(q for _,q in labels)<.58:
                unknown=side_card(frame,'催化剂',CENTERS,x)
                if not unknown:
                    return None
                items.append(unknown)
                continue
            name=labels[0][0]
        else:
            name=title[0].text
        catalog=getattr(vision.controller(),'catalog',None)
        if catalog and vision.page_score(title[0].confidence if len(title)==1 else max(q for _,q in labels)):
            name=catalog.item_name(name,kind='催化剂') or name
        single=bool(len(tags)==1 and catalog and any(t['形态']=='基础' and t['标签']==tags[0]
                    for t in catalog.lookup('催化剂',name)))
        if len(tags)!=2 and not single:
            # 斜长晶左侧“高频”在整块检测中漏字。两枚徽标只在同一高度配对，禁止跨卡拼接。
            for y in (666,712):
                left,right=vision.words_at(vision.panel(frame,'催化剂'),(x-118,y-26,x-10,y+14),(x+4,y-26,x+122,y+13))
                if (min(left[1],right[1])>.54 and left[0] in ('高频','低频','破韧','持续','协战','主控')
                        and right[0] in ('异常','直伤','真伤','生存','增益','恢复','晕眩','处决')):
                    tags=left[0],right[0]
                    break
        # 旁卡只缺说明或等级不阻塞另一列。缺失说明者不入选，单标签必须与目录相符。
        if not name:
            return None
        if (len(tags)!=2 and not single) or len(desc)<8:
            desc=''
        level=col(x,396,438)
        upgrade=len(level)==1 and level[0].text.replace(' ','') in ('Lv1>Lv2','Lv2>Lv3')
        items.append(Card(name,tags,desc,x,upgrade))
    return tuple(items)

def choose(ctx,items,*,ranked=False):
    """先核对本局阵容再按实读卡名、标签、触发条件与升级排序。"""
    from modules.hotel.hotel_strategy import rank
    supported=rank(ctx,'催化剂',items,life=getattr(ctx,'hotel_life',None))
    insist(supported,'没有核实可直接使用的免费增益')
    return supported if ranked else supported[0][1]

@vision.frame_value
def footer(frame):
    """同帧合读选卡页底部两组按钮。旧框切过独立刷新，OCR 只剩「川新」和「次数:1/1」。"""
    return layout.expanded(frame,[(1173,889,1919,1067)])


@vision.frame_value
def refresh_controls(frame):
    """从实测的左右按钮和左侧次数行判断归属。这里只分栏，不发操作。"""
    center=button_center(frame)
    if not center:
        return None
    x,y,_=center
    from modules.recovery.ocr_review import closest_text
    controls=footer(frame)
    def refresh(t):
        if not t.bounds or not vision.page_score(t.confidence) or not position.near(t.x,t.y,1380,989):
            return False
        word=layout.word(t.text)
        if word in ('刷新','R刷新'):
            return True
        return bool(word.startswith('R') and len(word) in (3,4)
                    and closest_text(word[1:],('刷新',),expected='刷新')=='刷新')
    keys=[t for t in controls.labels if refresh(t)]
    if len(keys)!=1:
        return None
    key=keys[0]
    # 同栏两行中心约 (1380,989) 与 (1380,937)。只要能认到左侧独立按钮，
    # 右边免费选卡就不必等待刷新次数的每个字。只有真要刷新才读出完整数值。
    mid=(key.x+x)/2
    if key.bounds[2]>=mid or abs(key.y-y)>max(32,position.RADIUS):
        return None
    counts=[]
    for t in controls.labels:
        if not t.bounds or t.bounds[2]>=mid or t.bounds[3]>=key.bounds[1]:
            continue
        if not (vision.page_score(t.confidence) and position.near(t.x,t.y,key.x,key.y-52)):
            continue
        label=layout.word(t.text)
        title=re.sub(r'[\d/：:]+','',label)
        if title=='次数' or closest_text(title,('剩余次数',),expected='剩余次数'):
            counts.append(t)
    return key,counts[0] if len(counts)==1 else None


def without_refresh(frame,page,x,y):
    """只移除已归属左侧刷新的控件。即使次数、费用分成独立框，也不让左栏拦右栏。"""
    controls=refresh_controls(frame)
    if not controls:
        return page
    key,count=controls
    mid=(key.x+x)/2
    def belongs(t):
        if not t.bounds or t.bounds[2]>=mid:
            return False
        if t is key or t is count or t.same_detection(key) or count is not None and t.same_detection(count):
            return True
        word=layout.word(t.text)
        # 中屏遮挡检查偶尔把左键的 R 或次数行切开。从本帧键中心确定左栏，不按原图猜价格。
        if abs(t.x-key.x)>(x-key.x)/2:
            return False
        if key.bounds[1]<=t.y<=key.bounds[3]:
            return bool(re.fullmatch(r'R?刷新|R',word))
        if t.y<key.bounds[1] and abs(t.y-key.y+52)<=position.RADIUS:
            return bool(re.fullmatch(r'(?:\d{1,4})?(?:剩余|余)?(?:次数)?[:：]?\d{1,2}/\d{1,2}',word)
                        or count and re.fullmatch(r'\d{1,4}',word) and t.bounds[2]<=count.bounds[0])
        return False
    return page.without_controls(*(t for t in page.labels if belongs(t)))


@vision.frame_value
def shortcut_caption(frame):
    """F 键帽与确认合成一个检测框，OCR 会写成 E确认。按实测方形键帽分开读右侧二字。"""
    import cv2
    from dataclasses import replace
    from modules.control.vision import vision as base
    page=footer(frame)
    # 实测 F 键帽被并成「日确认」。前缀只用来找候选，真正的依据是同框方形键帽
    # 和分离后右侧的实测二字。保留独立数字、价格和其他控件，不按前缀属于哪种文字筛掉按钮。
    rows=[t for t in page.labels if t.bounds and re.fullmatch(r'[^0-9￥¥$]{0,2}确认',layout.word(t.text))
          and position.near(t.x,t.y,1717,989)]
    if len(rows)!=1:
        return None
    row=rows[0]
    # 同页另有独立的 F (1678..1719) 和确认 (1707..1759)。两者有少量框重叠。
    # 用文字本身的高度找相邻键帽，最终还要命中方形轮廓，不能把别处的 F 当成确认的一部分。
    left,top,right,bottom=row.bounds
    height=bottom-top
    caps=[t for t in page.labels if t.bounds and len(layout.word(t.text))==1
          and not any(ch.isdigit() or ch in '￥¥$券元' for ch in layout.word(t.text))
          and top<=t.y<=bottom and left-2*height<=t.x<left and t.bounds[2]<row.x]
    if len(caps)==1:
        left=min(left,caps[0].bounds[0])
        top=min(top,caps[0].bounds[1])
        bottom=max(bottom,caps[0].bounds[3])
    l,t,r,b=layout.clip(frame,(left-4,top-3,right+4,bottom+3))
    gray=cv2.cvtColor(frame[t:b,l:r],cv2.COLOR_BGR2GRAY)
    marks=[(x,y,w,h) for x,y,w,h,n in cv2.connectedComponentsWithStats((gray<120).astype('uint8'))[2][1:]
           if 14<=w<=38 and 14<=h<=38 and .74<=w/h<=1.32 and n>.64*w*h and x+w<(r-l)*.55]
    if len(marks)!=1:
        return None
    x,y,w,h=map(int,marks[0])
    cap_labels=[c for c in caps if len(caps)==1 and l+x<=c.x<l+x+w and t+y<=c.y<t+y+h]
    rect=(l+x+w+max(1,w//5),t+2,r-1,b-2)
    if not rect[2]>rect[0] or not rect[3]>rect[1]:
        return None
    word,score=base.words_at(frame,rect,names=('确认',))[0]
    if word!='确认' or not score>.60:
        return None
    x,y=layout.center(rect)
    hit=replace(row,text='确认',x=int(x),y=int(y),bounds=rect,confidence=score)
    return row,hit,*cap_labels


def surface_level(tile):
    """只取无字底色的中位值。蓝色指针辉光覆盖灰键时，红通道仍保留原底亮度。"""
    import numpy as np
    b,g,r=np.median(tile,axis=(0,1))
    return float(r if b>r+18 and b>g+8 else (r+g+b)/3)


@vision.frame_value
def disabled_center(frame):
    """预选先看按钮两端和轮廓。鼠标遮住灰字时也能选卡，灰键不用于提交。"""
    # 灰字漏读时用按钮轮廓查找两端的暗底，宽度须同时容纳两块无字样本。
    # 轮廓只是预选旁证。实际使用还要有本页完整三列、无选中边及无价行。
    import cv2
    import numpy as np
    left,top,right,bottom=position.expand((1545,922,1919,1053))
    gray=cv2.cvtColor(frame[top:bottom,left:right],cv2.COLOR_BGR2GRAY)
    edges=cv2.morphologyEx(cv2.Canny(gray,26,80),cv2.MORPH_CLOSE,np.ones((3,5),np.uint8))
    # 暗色底纹和按钮边相接，真实内轮廓 317×55。不按外层连通块丢掉按钮。
    hits=[]
    for contour in cv2.findContours(edges,cv2.RETR_LIST,cv2.CHAIN_APPROX_SIMPLE)[0]:
        x,y,w,h=cv2.boundingRect(contour)
        if (not 296<=w<=385 or not 42<=h<=104 or cv2.contourArea(contour)<.70*w*h
                or x<=0 or y<=0 or x+w>=gray.shape[1] or y+h>=gray.shape[0]):
            continue
        cx,cy=left+x+w//2,top+y+h//2
        if not position.near(cx,cy,1716,990):
            continue
        raw=gray[y:y+h,x:x+w]
        # 两端均为禁用灰底，中间仍有文字笔画；不能用一块纯黑区域猜测禁用。
        mid=raw[h//4:3*h//4,w//2-55:w//2+55]
        ends=[surface_level(frame[top+y+h//4:top+y+3*h//4,left+x+a:left+x+a+25]) for a in (30,w-55)]
        if mid.std()>5 and all(5<v<91 for v in ends) and abs(ends[0]-ends[1])<30:
            if not any(abs(cx-a)<w//8 and abs(cy-b)<h//4 for a,b,_ in hits):
                hits.append((cx,cy,None))
    return hits[0] if len(hits)==1 else None


@vision.frame_value
def button_center(frame):
    """返回可定位的确认行中心及文字证据。只读灰键轮廓不会授予正式确认。"""
    inactive=disabled_center(frame)
    if inactive:
        return inactive
    # 主识别有时把含整个键帽的框也写成“确认”，优先使用本帧分割后实测的文字框。
    joined=shortcut_caption(frame)
    hit=joined[1] if joined else layout.one(frame,'确认',(1652,949,1844,1028))
    if not hit:
        # 只给无价选卡行保留已定位的完整原文。拒绝合框残字和重复项，实际确认还须 free_row 复读排价。
        from modules.control.vision import vision as common
        words=[t for t in common.measured_labels(frame,(1652,949,1844,1028)) if '确认' in t.text]
        if (len(words)==1 and words[0].text=='确认' and vision.page_score(words[0].confidence)
                and layout.reread(frame,words[0],'确认',score=vision.PAGE_MIN)):
            hit=words[0]
    if hit and hit.bounds and (joined or position.near(hit.x,hit.y,1737,989)):
        return int(hit.x),int(hit.y),hit
    return None


def clear_offer(frame,passive=()):
    """独立看卡框间的弹窗。只让开本帧已核准的确认控件及已还原到原图的被动说明。"""
    center=button_center(frame)
    if not center or not free_row(frame):
        return False
    # 促销优惠券第三列说明至 x1450，旧弹窗区在 x1420 把「30%。」截成「30」。
    # 先纳入整组实际正文，再分离已经读全的同一段被动，不能由不同宽度的裁剪制造收费提示。
    middle=(290,281,1627,762) if passive else (530,281,1390,762)
    detect=layout.expanded(frame,[middle,(553,829,1485,948)])
    detect=without_refresh(frame,detect,center[0],center[1])
    # 按钮左移 150 后也会进入中屏检测。实际边界须同一枚，仅凭文字相同不能剥离。
    x,y,hit=center
    if hit is not None:
        joined=shortcut_caption(frame)
        if joined and joined[1].same_detection(hit):
            detect=detect.without_controls(joined[0],*joined[2:])
        detect=detect.without_controls(hit)
    else:
        gray=gray_caption(detect,x,y)
        if len(gray)>1:
            return False
        detect=detect.without_controls(*gray)
    if passive:
        from dataclasses import replace
        # 同一张图大小框断行不同，按实测交叠和同一效果词对照，不能用别列说明遮掉弹窗。
        checked=[line for line in detect.labels if descriptive(line)
                 and any(line.same_detection(replace(hint,text=line.text))
                         and any(w in hint.text and w in line.text for w in EFFECT_WORDS)
                         and (effect_line(line,layout.word(line.text)) or
                              layout.word(line.text).rstrip('。.')==layout.word(hint.text).rstrip('。.'))
                         for hint in passive)]
        detect=detect.without_controls(*checked)
    return offer_controls(detect) and not detect.has('二次确认')

def gray_caption(page,x,y):
    """只给已测得禁用轮廓的按钮查灰字，灰字永远不产生确认资格。"""
    return [t for t in page.labels if t.bounds and t.text in ('角认','确认')
            and abs(t.x-x)<48 and abs(t.y-y)<25]

@vision.frame_value
def button_brightness(frame):
    """110 仅用于兼容过渡帧，未定位另由 button_center 区分。灰底和亮底各须双侧一致。"""
    center=button_center(frame)
    if not center:
        return 110
    x,y,hit=center
    # 随实测文字取按钮两端。靠近右边界时只取字框外仍完整可见的底色，不夹回字上。
    boxes=[layout.clip(frame,(x+a,y-11,x+a+30,y+12)) for a in (-147,55)]
    if hit and boxes[1][2]-boxes[1][0]<8:
        boxes[1]=layout.clip(frame,(max(hit.bounds[2]+2,x+24),y-11,x+85,y+12))
    if any(r-l<8 or b-t<12 for l,t,r,b in boxes):
        return 110
    # 左端指针把均值从约 70 拉到 100，右端仍为灰底。双侧统一按同一底色判断。
    levels=[surface_level(frame[t:b,l:r]) for l,t,r,b in boxes]
    if max(levels)<91:
        return max(levels)
    return min(levels) if hit and min(levels)>=145 else 110


def card_keycap(frame,item,button_y):
    """只排除同帧卡片下方有完整边框的 1/2/3 键帽。按钮内或价签行里的数字仍属报价线索。"""
    import cv2
    value=layout.word(item.text)
    if (value not in ('1','2','3') or not item.bounds or not vision.page_score(item.confidence)
            or not position.near(item.x,item.y,CENTERS[int(value)-1],790)):
        return False
    l,t,r,b=map(int,item.bounds)
    # 按钮已测得最外高度 104，独立键帽必须完全在其上方。
    if b>=button_y-52 or b<=t or r<=l:
        return False
    size=max(b-t,r-l)
    x,y,u,v=layout.clip(frame,(item.x-size,item.y-size,item.x+size+1,item.y+size+1))
    tile=frame[y:v,x:u]
    if not tile.size:
        return False
    # 金框约 26×25，内部数字约 10×17。按实测字框比例找闭合边和独立内芯。
    gray=cv2.cvtColor(tile,cv2.COLOR_BGR2GRAY)
    for level in (98,127):
        marks=cv2.connectedComponentsWithStats((gray>level).astype('uint8'))[2][1:].tolist()
        for a,c,w,h,n in marks:
            if not (.70*size<=h<=1.75*size and .78<w/h<1.28 and .08*w*h<n<.48*w*h
                    and a<item.x-x<a+w and c<item.y-y<c+h and y+c+h<button_y-52):
                continue
            if any(a<i and i+dx<a+w and c<j and j+dy<c+h and .40*h<=dy<.91*h
                   and .12*w<=dx<.76*w and pixels>8 for i,j,dx,dy,pixels in marks):
                return True
    return False


@vision.frame_value
def free_row(frame):
    """独立搜右下价签，对实际按钮整行查数字、代价及重叠操作。灰键只为未选三列提供旁证。"""
    center=button_center(frame)
    if not center:
        return False
    x,y,hit=center
    brightness=button_brightness(frame)
    if brightness>=91:
        if brightness<145 or hit is None:
            return False
        caption=shortcut_caption(frame)
        # 该键帽刚在本帧拆分读过。仅未能拆分的测量框再补读，不让另一裁边重新带回 F。
        if not (caption and caption[1].same_detection(hit)) and not layout.reread(frame,hit,'确认',score=.54):
            return False
    # 刷新和确认相邻。整组取景避免只读到「川新」「次数」，再按实际文字框分栏。
    page=without_refresh(frame,footer(frame),x,y)
    if hit is not None:
        # 只移除已拆分核实的同一枚确认键。相邻数量、价格、取消和其他控件仍逐一校验。
        joined=shortcut_caption(frame)
        if joined and joined[1].same_detection(hit):
            page=page.without_controls(joined[0],*joined[2:])
        page=page.without_controls(hit)
    elif brightness<91:
        # 禁用轮廓是独立依据。只排除确在该轮廓内的唯一灰字，不借灰字授权确认。
        words=gray_caption(page,x,y)
        if len(words)>1:
            return False
        page=page.without_controls(*words)
    for t in page.labels:
        if not t.text:
            continue
        value=layout.word(t.text)
        if card_keycap(frame,t,y):
            continue
        if (re.fullmatch(r'[￥¥$]?[0-9,]+(?:券|元)?',value) or
                re.search(r'[￥¥$]|消耗|购买|支付|费用|兑换|确认|取消|精力|体力|价格|需要|扣除|标价|招待券',value)):
            return False
        if abs(t.y-y)>55 or not x-315<=t.x<=x+205:
            continue
        if re.search(r'[\d券]',value):
            return False
        if t.confidence>=.50 and abs(t.y-y)<34 and re.search(r'\w',layout.word(t.text)):
            return False
    return not page.safe().blocking_notice() and not page.has(*DANGER)

def loot(ctx,items=None):
    """当前画面实读到免费三列即可评分，和战斗、事件、入场的顺序无关。"""
    j=ctx.journal
    insist(j.active and not j.pending,'免费选择前仍有未核账目')
    items=items or stable(ctx,cards,seconds=7,frames=1)
    insist(items,'未读清三张免费催化剂')
    options=choose(ctx,items,ranked=True)
    from modules.hotel.hotel_refresh import reroll_if_unmatched
    if reroll_if_unmatched(ctx,'催化剂',items,options):
        return
    best=options[0][1]
    ctx.log('催化剂 '+'、'.join(c.name for c in items)+'，匹配 '+best.name+' '+str(best.tags))
    from modules.hotel.hotel_rewards import preselect
    preselect(ctx,'催化剂',best,'pick_'+best.name,items)

@vision.frame_value
def gem_edges(frame):
    """同一画面只统计一次催化剂左右亮边，实测选中边 25% 与 37%，未选低于 1%。"""
    grid=layout.card_grid(frame,'催化剂',CENTERS)
    if not grid:
        return ()
    return tuple(x for x,key in zip(CENTERS,grid)
                 if min((layout.crop(frame,(u,350,u+14,661),key,required=True).min(2)>165).mean()
                        for u in (x-170,x+154))>.12)

@vision.frame_value
def bonus_view(frame):
    """免费催化剂的独立 Bonus 结果，实测位于三选一后的单列。只认标题、卡名、级别与关闭文字。"""
    import re
    from modules.hotel.hotel_pages import blank_hint
    if not blank_hint(frame):
        return None
    # 显示 3/3 时窄框读作 313，三角形还会粘到 Bonus。按当前控件各自定位，
    # 不把中央卡片的偏移叠给左上标题，也不从 313 猜出等级。独立 Lv 行是本页的实际等级。
    from modules.hotel.hotel_pages import offer_title
    if offer_title(frame)!='催化剂':
        # 商店实收后的同名 Bonus 沿用“获得催化剂”居中标题，未出现左上选卡题头。
        # 此处只识别展示页；单件实收、购买序号和扣券仍各看原单。
        from modules.hotel.hotel_counter import notice_heading
        titles=layout.expanded(frame,[(757,15,1178,100)])
        headers=[notice_heading(t,bonus=True) for t in titles.labels if t.bounds and
                 vision.page_score(t.confidence) and position.near(t.x,t.y,960,62)]
        if headers not in (['获得催化剂'],['额外强化']):
            return None
    view=layout.expanded(frame,[(756,189,1176,713)])
    rows=[v for v in view.labels if v.bounds and vision.page_score(v.confidence)]
    flags=[v for v in rows if position.inside(v.x,v.y,(888,254,1058,335))
           and layout.word(v.text).strip('▲△◆▶►').casefold()=='bonus']
    ranks=[v for v in rows if position.inside(v.x,v.y,(909,468,1019,512))
           and re.fullmatch(r'(?i)lv[.·]?[123]',layout.word(v.text))]
    names=[v for v in rows if position.inside(v.x,v.y,(860,508,1060,558))
           and 2<=len(v.text)<=16 and re.fullmatch(r'[一-鿿·]+',v.text)]
    catalog=getattr(vision.controller(),'catalog',None)
    if len(flags)==len(ranks)==len(names)==1 and ranks[0].y<names[0].y:
        level='Lv'+layout.word(ranks[0].text)[-1]
        name=names[0].text
    else:
        # 字行检测缺一处时再补原单列的局部框，牌名和等级分开判断。
        boxes=((880,263,1053,331),(925,470,1005,519),(868,509,1055,551))
        banner,rank,item=vision.words_at(vision.panel(frame,'强化'),*boxes)
        text=layout.word(banner[0]).strip('▲△◆▶►')
        if (len(flags)>1 or len(ranks)>1 or len(names)>1 or not vision.page_score(banner[1])
                or text.casefold()!='bonus' or not vision.page_score(item[1]) or not vision.page_score(rank[1])
                or not re.fullmatch(r'(?i)lv[.·]?[123]',layout.word(rank[0]))):
            return None
        name,level=item[0],'Lv'+layout.word(rank[0])[-1]
    counts={layout.word(v.text)[0] for v in rows if position.inside(v.x,v.y,(795,221,900,274))
            and re.fullmatch('[123]/3',layout.word(v.text))}
    if counts and counts!={level[-1]}:
        return None
    if catalog:
        key=getattr(getattr(vision.controller(),'journal',None),'pending','') or ''
        name=catalog.item_name(name,kind='催化剂',expected=key[6:] if key.startswith('equip_') else None)
    if not name:
        return None
    # 提示和按钮与 Bonus 分属独立控件。不能沿用强化标题的偏移漏掉另一层确认。
    panel=layout.expanded(frame,[(763,851,1166,930),(1450,910,1880,1030)]).safe()
    if not panel.dialog() and not panel.blocking_notice() and not panel.has('确认','取消','领取','兑换'):
        return name,level
    return None

def bonus(ctx):
    """核准与刚才已选的催化剂完全同名才关闭单卡提示，实际等级按结果记账。"""
    j=ctx.journal
    frame=vision.current_frame(ctx)
    first=bonus_view(frame) if frame is not None else None
    data=stable(ctx,bonus_view,seconds=4,first=first)
    insist(j.active and data,'尚未读清催化剂额外强化')
    name,level=data
    if j.pending:
        insist(j.pending=='equip_'+name,'须先核实原免费催化剂')
        confirm(ctx,j.pending,'额外强化 '+name+' '+level)
    previous=j.confirmed
    insist(previous and previous is j.receipt('equip_'+name) and previous is j.prior
           and previous['step']=='equip_'+name and previous['result']=='额外强化 '+name+' '+level,
           '与原已选卡不符')
    from modules.hotel.blank_close import bound_target
    from modules.hotel.hotel_pages import blank_hint
    target=bound_target(blank_hint,lambda f:bonus_view(f)==data)
    click(ctx,'bonus_'+name,target,'关闭额外强化提示 '+name)
