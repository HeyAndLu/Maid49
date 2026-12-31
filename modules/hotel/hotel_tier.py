"""旅馆各主题难度与阵容。用右侧详情、左上层级和同一行的亮度一起判读，禁止借同名近邻。"""
from modules.hotel import hotel_layout as layout
import cv2
import re
from dataclasses import replace
from modules.control.vision import position,vision as shared
from modules.hotel.hotel_lobby import page_label,page_button,page_word,readable,PAGE_MIN
import numpy as np
from modules.hotel import hotel_vision as vision
from modules.hotel.hotel_actions import click, click_displayed, confirm, stable
from modules.hotel.hotel_session import insist
from modules.hotel.hotel_routes import FIRST, LEVELS as RECOMMENDED, THEMES, Goal, requested_goal

def roman_lines(source):
    """仅在进关前核实第一档，识别完整金字行的独立竖画。"""
    # 实见字高 11～22，含抗锯齿与缩放余量。多出斜画、截断或两组文字都交整字核实。
    if not source.size:
        return None
    parts=sorted((x,y,w,h) for x,y,w,h,n in cv2.connectedComponentsWithStats(source)[2][1:].tolist()
                 if h>=8 and n>=8)
    if not 1<=len(parts)<=3:
        return None
    height=max(p[3] for p in parts)
    if any(x<=0 or y<=0 or x+w>=source.shape[1] or y+h>=source.shape[0]
           or not 9<=h<=27 or w>h*.37 or h<height*.72 for x,y,w,h in parts):
        return None
    if min(y+h for x,y,w,h in parts)-max(y for x,y,w,h in parts)<height*.62:
        return None
    if not all(.20*height<=b[0]-a[0]<=.78*height for a,b in zip(parts,parts[1:])):
        return None
    return 'I'*len(parts)


# 1920×1080 国服 12/21 主题详情原窗，左上标题、右栏等级与奖励、首通、阵容、入住及底部三档。
BOXES=[(46,20,336,115),(1415,93,1684,170),(1420,177,1638,313),(1768,176,1885,319),(1410,310,1625,355),(1400,774,1874,837),(1431,899,1555,955),(1454,950,1817,1026),(36,910,300,1020),(310,920,590,1020),(608,920,865,1020),(890,908,1396,1024)]
CENTER=(635,342,1280,740)
# 实机宽栏可以同时保留小字 I 和难度，紧裁把三档都漏了。识别与实际点选共用边界。
# 右侧可能出现后续标签。覆盖底栏全宽，实际可见的唯一文字与锁状态决定是否可选。
TAB_AREA=(26,877,1920,1047)
SIDE_AREA=(1396,83,1892,439)
BUTTON_AREA=(1408,748,1895,1030)
# 周功绩到上限后，实机三档只剩两种收益。收益行既不判定页面，也不用于推算档位。

def tidy(s):
    """只正规化罗马数字的表现形式，不能用前缀 I 匹配 II 或 III。"""
    return layout.word(s)

THEME_LABELS=tuple(t+'层级' for t in THEMES)
THEME_BOXES=((26,18,564,112),(1415,90,1707,172))
RANK_PATTERN=r'难度(?:I{1,3}|IV|VI?)'


@vision.frame_value
def theme_title(frame):
    """题头和右栏只有一个主题时即可判页。冲突不借更高分的一行消除。"""
    data=layout.expanded(frame,[*THEME_BOXES,(643,375,1279,708)]).safe()
    if data.dialog() or data.blocking_notice():
        return None
    names={hit.text[:-2] for t in data.labels if any(position.inside(t.x,t.y,box) for box in THEME_BOXES)
           and (hit:=page_word(frame,t,THEME_LABELS))}
    return names.pop() if len(names)==1 else None


def tab_bars(frame,item):
    """用底栏实测难度名左侧的大号徽标区分 I、II、III。其它数字仍按文字，绝不按列号推档。"""
    if not item.bounds or not re.fullmatch('难度I{1,3}',tidy(item.text)):
        return None
    l,t,r,b=item.bounds
    # 实机单竖约 7×46、间距 11，难度文字高约 28。用本帧文字框定位徽标并留出完整轮廓。
    rect=layout.clip(frame,(l-84,t-49,l-4,b+22))
    tile=layout.crop(frame,rect)
    if not tile.size:
        return None
    ink=cv2.inRange(tile,(155,199,206),(255,255,255))
    marks=sorted((x,y,w,h,n) for x,y,w,h,n in cv2.connectedComponentsWithStats(ink)[2][1:].tolist()
                 if h>=(b-t)*.96)
    if not 1<=len(marks)<=3:
        return None
    height=max(row[3] for row in marks)
    if any(x<=0 or y<=0 or x+w>=ink.shape[1] or y+h>=ink.shape[0] or h<height*.8
           or w>h*.33 or n<w*h*.76 or not rect[1]+y<=item.y<rect[1]+y+h for x,y,w,h,n in marks):
        return None
    if not all(.13*height<=v[0]-u[0]<=.48*height for u,v in zip(marks,marks[1:])):
        return None
    return '难度'+'I'*len(marks)

def rank_labels(frame,box):
    """底栏和右栏均用实际完整难度名，弱读仅在本框补核原档，禁止把 II 补成 III。"""
    def locate():
        out=[]
        for item in layout.matches(frame,box,RANK_PATTERN,score=.55):
            if not readable(item.confidence):
                raw,q=shared.ocr_review.reconsider(frame,item.bounds,(item.text,item.confidence),
                                                    pattern=re.escape(tidy(item.text)),minimum=PAGE_MIN)
                # 低分同名项留作歧义检查，不单独当作档位或可点的目标。
                if readable(q) and tidy(raw)==tidy(item.text):
                    item=replace(item,text=raw,confidence=q)
            if box[1]>800:
                actual=tab_bars(frame,item)
                if actual and actual!=tidy(item.text):
                    item=replace(item,text=actual)
            out.append(item)
        return tuple(out)
    return layout.remember(frame,('完整难度名',box),locate)


@vision.frame_value
def entry_button(frame):
    """区分阵容栏标题和底部操作行。绝不按列表序号或点击坐标猜测续订。"""
    labels=('登记入住','配置阵容','继续入住','继续探索','续订客房','自选奖励')
    options=layout.matches(frame,BOXES[7],'|'.join(labels),score=.55,geometry=True)
    choices=[hit for t in options if (hit:=page_word(frame,t,labels))]
    if not choices:
        return None
    # 头像上方同名标题和下方配置按钮可能同时进入搜索区。用实测角色行和上下次序分开。
    role=page_label(frame,'主控角色',BOXES[6])
    if role:
        choices=[t for t in choices if t.text!='配置阵容' or t.y>role.y]
    else:
        config=sorted((t for t in options if t.text=='配置阵容'),key=lambda t:t.y)
        if len(config)==2 and config[0].bounds[3]<config[1].bounds[1]:
            choices=[t for t in choices if t.text!='配置阵容' or t.same_detection(config[1])]
        elif config:
            # 单独的同名文字既可能是上栏也可能是按钮。处于两行交集须有槽行在上方作证。
            def lower(t):
                if t.text!='配置阵容':
                    return True
                if not position.inside(t.x,t.y,BOXES[5]):
                    return True
                return any(y<t.y and x>t.x-2*(t.bounds[2]-t.bounds[0]) for x,y,_ in slot_rings(frame))
            choices=[t for t in choices if lower(t)]
    if len(choices)!=1:
        return None
    chosen=choices[0]
    if any(not x.same_detection(chosen) and x.bounds[1]<chosen.bounds[3] and x.bounds[3]>chosen.bounds[1]
           for x in options):
        return None
    return chosen


@vision.frame_value
def recommendation(frame):
    """推荐等级仅供查看入口时展示，不参与选档、续住或登记。"""
    lv=layout.matches(frame,(1768,176,1885,224),r'等级[0-9]+')
    return int(tidy(lv[0].text)[2:]) if len(lv)==1 else None


@vision.frame_value
def details(frame):
    """只读当前主题，返回难度、两个兼容空位、入住字样、主题，其他页返回空。"""
    cover=layout.expanded(frame,[CENTER]).safe()
    if cover.dialog() or cover.blocking_notice() or cover.has('放弃','覆盖','支付','确认','重新入住','重置'):
        return None
    theme=theme_title(frame)
    button=entry_button(frame)
    rank=rank_labels(frame,(1415,107,1583,185))
    if not theme or not button or not vision.clear(frame):
        return None
    # 续订左右两键可能先后淡出。仍见终止选项时，不给底层登记或配置阵容授权。
    if (button.text in ('登记入住','配置阵容','自选奖励')
            and layout.matches(frame,(1407,959,1618,1016),'终止并结算')):
        return None
    # 缺 I 时按实测难度行的左缘找金色笔画。不能依据推荐等级反推难度。
    if not rank:
        left=page_label(frame,'难度',(1415,107,1583,185))
        if not left:
            return None
        l,y,r,b=left.bounds
        # 独立的 I 可仅宽两像素。给末字右边缘的检测留白和实际笔画留足空间，拒绝 V 和并竖。
        height=b-y
        margin=max(6,height//3)
        glyph=layout.clip(frame,(r-margin,y-margin,r+max(44,2*height),b+margin))
        tile=layout.crop(frame,glyph)
        mask=cv2.inRange(cv2.cvtColor(tile,cv2.COLOR_BGR2HSV),(10,35,146),(45,207,255))
        if roman_lines(mask)!='I':
            return None
        actual=layout.clip(frame,(l-margin,y-margin,glyph[2],b+margin))
        value,score=vision.words_at(frame,actual)[0]
        if value.startswith('难度') and (tidy(value)!='难度I' or not readable(score)):
            # 同行已见独立单竖，只补该实测框。其他实读档位不得改写为第一档。
            if re.fullmatch(RANK_PATTERN,tidy(value)) and tidy(value)!='难度I':
                return None
            value,score=shared.ocr_review.reconsider(frame,actual,(value,score),pattern='难度I',minimum=PAGE_MIN)
        if tidy(value)!='难度I' or not readable(score):
            return None
        level=1
    elif len(rank)==1 and readable(rank[0].confidence):
        level=('I','II','III','IV','V','VI').index(tidy(rank[0].text)[2:])+1
    else:
        return None
    if level>len(RECOMMENDED[theme]):
        return None
    # 显示数量仅用于详情，绝不拿来代替购买或账户资源读数。
    # 三栏积分不参与进入、续住、选书、首通和退房。保留元组位置，不在每次临按时重读。
    return level,None,(),button.text,theme


def requested(ctx):
    """返回本次指定难度号。发动作时还必须用真实主题复核。"""
    return requested_goal(ctx).index

def choose_level(frame,index,theme=FIRST):
    """只点同一主题下可见的唯一目标难度字样。原局续订、未证明的标签和付费弹框一律不点。"""
    info=details(frame)
    target=Goal(theme,index)
    if not info or info[4]!=theme or info[0]==index or info[3] not in ('登记入住','配置阵容','自选奖励'):
        return None
    return tab_point(frame,target)

def tab_point(frame,target):
    """从当前底栏实际难度名定位。早期三个固定位置仅作文字核对，后续档位不按间距外推。"""
    hits=[t for t in rank_labels(frame,TAB_AREA) if tidy(t.text)=='难度'+target.rank]
    if len(hits)==1 and readable(hits[0].confidence) and vision.clear(frame):
        from modules.hotel.hotel_push import padlocks
        from modules.control.vision import position
        if any(abs(x-hits[0].x)<=position.RADIUS for x in padlocks(frame)):
            return None
        # 同一目标经确认是难度 II，左侧大字与小字可能分别是 Ⅱ 和 II。
        # 看护对比规范化后的名称，仍用本次实测边界，绝不能把 II 和 III 归到一起。
        hit=hits[0]
        return layout.measured(replace(hit,text=tidy(hit.text)))

@vision.frame_value
def first_heading(frame):
    """按实测标题在推荐等级下方定位。不同档的积分行数各异，标题纵坐标从约 233 至 298。"""
    page=layout.expanded(frame,((1419,205,1626,326),))
    hits=[t for t in page.labels if t.bounds and readable(t.confidence) and '首通奖励' in layout.word(t.text)]
    if len(hits)==1:
        return hits[0]
    return page_label(frame,'首通奖励',(1432,209,1564,321))


@vision.frame_value
def reward_listing(frame):
    """同本次实际首通行定位下一栏，未列与明示不提供分开。"""
    if frame is None:
        return ''
    first=first_heading(frame)
    if not first:
        return ''
    x,y=int(first.x),int(first.y)
    title=(x-84,y+104,x+150,y+153)
    if any(t.bounds and readable(t.confidence) and ('住宿激励' in t.text or '住宿奖励' in t.text)
           for t in layout.expanded(frame,(title,)).labels):
        return '已列'
    # 缺字时看首通下一排的实际物品格，只有该区域稳定为空才缩短预览搜寻。
    # 不扩进首通的图标。任一实物或疑似栏都继续到房内查找，绝不据此推断已领取。
    l,t,r,b=position.expand((x-60,y+180,x+292,y+235))
    roi=frame[max(y+145,t):b,l:r]
    if roi.size and (roi.min(axis=2)>143).mean()<.003:
        return '首通下方未列'
    return ''


def tier(ctx,visible=None,*,frame=None):
    """按本局模式选择；出现继续入住或未结登记时只处理原局。"""
    j=ctx.journal
    insist(not j.active and j.pending in (None,'tier','theme'),'已有进度或待核动作，不切档')
    target=requested_goal(ctx)
    index,label=target.index,target.label
    info=visible or stable(ctx,details,seconds=30,frames=1)
    insist(info and info[4]==target.theme,'未知主题、难度或出现遮挡')
    if j.pending=='theme':
        confirm(ctx,'theme',target.theme)
    ctx.log(f'原档 {info[4]} 难度 {info[0]} · {info[3]}')
    def on_target(d):
        # 首次解锁的新档可能要先选奖励种类。只确认选档，不把这个按钮当成登记。
        return target.selected(d) or bool(d and d[0]==index and d[4]==target.theme and d[3]=='自选奖励'
                                          and ctx.hotel_mode in ('单局','自动推关') and not j.continuing)
    if info[0]!=index:
        insist(info[3] in ('登记入住','配置阵容','自选奖励'),'不可切换现有进度')
        if not j.pending:
            click_displayed(ctx,'tier',lambda f:choose_level(f,index,target.theme),'选择 '+target.name,frame,detail=label)
        # 已发时页面可能还显示旧高亮。实读本次档位后再进入配置或入住。
        def selected(frame):
            """只读指定难度的配置或入住详情，旧高亮和载入动画不算成功。"""
            d=details(frame)
            if on_target(d):
                return d
        info=stable(ctx,selected,seconds=7,frames=1)
    insist(on_target(info),'需要核实本次主题、难度与入住状态')
    if j.pending=='tier':
        confirm(ctx,'tier',label)
    else:
        insist(ctx.hotel_window_ok(),'原窗口或日期失效')
        j.record('观察','tier',label)
    ctx.log(f'已选 {info[4]} 难度 {info[0]} · {info[3]}')

def open_wish(ctx,target):
    """新档从自选奖励进入，明确指定两本时才从已配置档的双箭头进入。"""
    j=ctx.journal
    insist(ctx.hotel_mode==ctx.hotel_permit and ctx.hotel_mode in ('单局','自动推关')
           and not j.continuing and not j.active and not j.pending
           and j.prior and j.prior['step']=='tier' and j.prior['result']==target.label and j.prior['n']>j.loaded
           and target==ctx.hotel_goal,'奖励配置未绑定本次单局指定档')
    def setting(frame):
        data=details(frame)
        if not data or data[4]!=target.theme or data[0]!=target.index:
            return None
        if data[3]!='自选奖励':
            if ctx.hotel_books and target.selected(data):
                from modules.hotel.hotel_wish import change_button
                return change_button(frame)
            return None
        item=entry_button(frame)
        return layout.measured(item) if item and item.text=='自选奖励' else None
    from modules.hotel.hotel_wish import payload,order
    click(ctx,'wish_open',setting,'查看入住前自选奖励 · '+target.name+' · 不领取',
          detail=payload(target,order(ctx,target),()))


# 原窗四个圆形槽中心，后两格在 III 显示白加号，在 I 切换成角色。单看亮度无法区分浅色头像。
SLOTS=(1490,1609,1708,1806)

@vision.frame_value
def slot_rings(frame):
    """只在四槽排的可见范围内找圆环。半径由旧头像内框和最小槽距的一半限定。"""
    l,t,r,b=position.expand((SLOTS[0]-54,834,SLOTS[-1]+54,944))
    gray=cv2.cvtColor(frame[t:b,l:r],cv2.COLOR_BGR2GRAY)
    # 原 48×53 内框与最小 98 像素槽距。相邻头像互不占用，内外双环合为一个候选。
    circles=cv2.HoughCircles(cv2.GaussianBlur(gray,(5,5),1.2),cv2.HOUGH_GRADIENT,
                             dp=1,minDist=48,param1=94,param2=27,minRadius=24,maxRadius=49)
    rings=[]
    def add(x,y,radius):
        if (24<=radius<=49 and radius<=x<r-l-radius and radius<=y<b-t-radius
                and any(position.near(x+l,y+t,c,889) for c in SLOTS)
                and not any((x+l-u)**2+(y+t-v)**2<min(radius,k)**2 for u,v,k in rings)):
            rings.append((x+l,y+t,radius))
    if circles is not None:
        for x,y,radius in circles[0]:
            add(round(float(x)),round(float(y)),round(float(radius)))
    # 头像内纹会打断圆投票。再以实测闭环核实近圆边界，排除文字、矩形框与不足半圈的弧。
    edge=cv2.Canny(gray,47,94)
    for contour in cv2.findContours(edge,cv2.RETR_LIST,cv2.CHAIN_APPROX_SIMPLE)[0]:
        _,_,w,h=cv2.boundingRect(contour)
        if not (46<=max(w,h)<=101 and min(w,h)>=.80*max(w,h)):
            continue
        (x,y),radius=cv2.minEnclosingCircle(contour)
        if cv2.contourArea(contour)>.72*np.pi*radius**2:
            add(round(x),round(y),round(radius))
    return tuple(rings)


def portrait(frame):
    """只取主控标记上方的实测头像，标记不清时由同排多个圆槽及左侧顺序消歧。"""
    rings=slot_rings(frame)
    role=page_label(frame,'主控角色',BOXES[6])
    hits=[]
    for x,y,radius in rings:
        if not position.near(x,y,SLOTS[0],889):
            continue
        row=[u for u,v,k in rings if abs(v-y)<min(k,radius) and .65*radius<=k<=1.5*radius]
        if role:
            if not (role.bounds[0]-radius//2<=x<=role.bounds[2]+radius//2 and 0<role.y-y<3*radius):
                continue
        elif not (len(row)==4 and min(row)==x and all(position.near(u,y,c,889) for u,c in zip(sorted(row),SLOTS))):
            continue
        inner=min(24,round(radius*.68))
        tile=frame[y-inner:y+inner,x-inner:x+inner]
        # 横竖投影在整个内圈找，不限加号落在某三列。原 48 像素框中横 27、竖 23。
        mask=tile.min(2)>156
        if (np.count_nonzero(mask.sum(1)>=inner*1.1)>=2 and
                np.count_nonzero(mask.sum(0)>=inner*.94)>=2 and mask.mean()<.30):
            continue
        if tile.mean(axis=2).std()>17:
            safe=min(17,radius//2)
            hits.append(layout.Control('主控头像',(x,y),(x-safe,y-safe,x+safe+1,y+safe+1)))
    return hits[0] if len(hits)==1 else None

def team_button(frame,index=1,theme=FIRST):
    """只查看当前主控头像，防止用未选层级或空阵容开始挑战。"""
    d=details(frame)
    if not Goal(theme,index).selected(d):
        return None
    # 新主题右下是独立的「配置阵容」，不是右上同名栏目。必须实读下方按钮才能进入。
    if d[3]=='配置阵容':
        item=entry_button(frame)
        return layout.measured(item) if item and item.text=='配置阵容' else None
    # 查看主控不依赖第二槽已有人；真实阵容和空位交由选人页另核。
    if d[3]=='登记入住':
        return portrait(frame)
    return None

def inspect_team(ctx,*,visible=None):
    """核实本次主题和档位的主控与协战槽。"""
    target=requested_goal(ctx)
    click_displayed(ctx,'team',lambda f:team_button(f,target.index,target.theme),'查看本次旅馆阵容 · '+target.name,visible)
    ctx.note('等待核实阵容界面')
