"""城中动向、万能事务与小游戏入口。只沿实测页面导航，不进行购买、补充或结算。"""
from modules.recovery import clicks, retrying, run_trace
from dataclasses import dataclass, replace
import time

from modules.control.vision import position, vision
from modules.session.navigation import activity_marks
from modules.combat import combat, duel
from modules.recovery import menu_recovery


# 仅供已知的菜单和活动入口。开局及活动内制作、出牌均有各自的独立入口。
ACTIONS=("activity_hub","affairs","hub_back","affairs_back","coffee_card","vine_card",
         "estate_card","pass_menu","stage_menu","news_menu",
         "coffee_travel","vine_travel","affairs_map_back","coffee_walk","coffee_open","coffee_guide",
         "coffee_info","coffee_info_read","coffee_info_back","coffee_back","coffee_to_peak","coffee_to_daily",
         "vine_walk","vine_open","vine_intro","vine_guide",
         "vine_first","vine_tip","vine_pass","vine_finish","vine_report","vine_skip","vine_exit","vine_leave_offer","vine_room_back","vine_lobby_back",
         "vine_lesson_seal","vine_lesson_lager","vine_lesson_crown","vine_lesson_moon")
LABELS={"activity_hub":"城中动向","affairs":"万能事务","coffee_card":"咖啡工坊",
        "estate_card":"地产","pass_menu":"侦探行令","stage_menu":"阶段计划","news_menu":"城中大事",
        "vine_card":"红藤秘弈","coffee_travel":"咖啡工坊地点","vine_travel":"红藤秘弈地点",
        "coffee_open":"咖啡机交互","coffee_walk":"咖啡工坊柜台","coffee_guide":"咖啡工坊教学",
        "vine_walk":"红藤秘弈牌桌","vine_open":"牌桌交互","coffee_back":"退出营业列表",
        "vine_room_back":"返回竞秘角色","vine_lobby_back":"退出角色选择"}
# 样例 1080p 的活动列表和同名场景标记均把“弈”识别为“奔”，仅在核实位置和完整标题时接纳。
VINE_NAMES=("红藤秘弈","红藤秘奔")
# 从固定传送落点向前的一小步。每次传送只走一次，不循环按键找人。
WALK_SECONDS={"coffee_walk":.52,"vine_walk":.48}


def _menu_neighbors(page,frame):
    """同排地图和委托只认唯一原文。首读不足时在原实测框内补证。"""
    for word,x,y in (("地图",1576,482),("委托",670,600)):
        area=(x-36,y-24,x+36,y+25)
        near=[t for t in page.labels if t.text==word and position.inside(t.x,t.y,area)]
        if len(near)>1 or not near and frame is None:
            return False
        if activity_marks.plain_label(page if near else None,(word,),area,frame=frame):
            continue
        if not near or frame is None or not activity_marks.confirm_plain(frame,near[0]):
            return False
    return True


@dataclass(frozen=True,kw_only=True)
class ActivityTarget(vision.Label):
    """只用于柜台、牌桌的键盘动作。坐标保留真实字心供诊断，不提供点击落点。

    入口、发送与 screen_guard.classify 每次都要由 target 重建同一种凭据。
    镜头会移动，同一地点的同类交互以完整证据匹配，不拿漂移量代替证据。
    """
    action:str

    def near(self,other):
        if type(other) is not type(self) or self.action!=other.action:
            return False
        if self.action in ("vine_walk","vine_open"):
            return self.text in VINE_NAMES and other.text in VINE_NAMES
        if self.action=="coffee_walk":
            # 同一固定传送落点有时先显示店招，再露出机器菱形。两帧都已排除交互才允许互认。
            signs=("咖啡工坊","咖啡机菱形标记")
            return self.text in signs and other.text in signs
        return self.text==other.text=="咖啡工坊"


@dataclass(frozen=True,kw_only=True)
class CounterTarget(ActivityTarget):
    """杯标只用于店招补读和诊断，授权仍由完整室内环境与柜台目标共同决定。"""
    cup_mark:bool=False

def _cup_mark(frame,*,interaction=False,label=None):
    """分别核对店招上方或 F 行左侧的杯形线索。图标仅作互证，不能独立授权。"""
    import cv2,numpy as np
    if frame is None or frame.shape!=(1080,1920,3):
        return False
    # 1080p 柜台反馈杯心约 (841,379)。取整片店招上沿，允许视角浮动。
    # 走近后同一行的小杯位于 (1027,564) 左右。它不能替代 F 键帽或同行店名。
    box=(998,535,1056,594) if interaction else (768,333,916,413)
    # 给最大 75×58 的轮廓留边，候选中心仍按原区域逐轴核实。
    l,t,r,b=box
    left,top,right,bottom=position.expand((l-39,t-30,r+39,b+30))
    # 两处搜索范围相交时，同一只杯子须按它与本帧实测字框的排列归属。
    # 上方杯标与店招同列，交互杯在文字左侧同行。只限制同一图标内部的相对布局。
    origin_x=left
    def belongs(cx,cy,w,h):
        if label is None:
            return True
        if not label.bounds:
            return False
        l,t,r,b=label.bounds
        x,y=origin_x+cx,top+cy
        if interaction:
            return (l-(r-l)-w<=x<l and t<=y<=b and x+w/2<label.x)
        return (l-w/2<=x<=r+w/2 and y<t and t-y<=max(r-l,h*2))

    tile=frame[top:bottom,left:right]
    mask=((tile.min(axis=2)>216)&(np.ptp(tile,axis=2)<52)).astype(np.uint8)
    parts=cv2.connectedComponentsWithStats(mask,8)[2][1:]
    cups=0
    for x,y,w,h,n in parts:
        if not (14<=w<=75 and 9<=h<=58 and w>=h and n>=36):
            continue
        if (x==0 or y==0 or x+w>=mask.shape[1] or y+h>=mask.shape[0]
                or not position.inside(left+x+w//2,top+y+h//2,box)
                or not belongs(x+w//2,y+h//2,w,h)):
            continue
        shape=mask[y:y+h,x:x+w]
        rim=shape[:max(2,h//2)].sum(axis=1).max()
        body=shape[h//2:,:3*w//4]
        if rim>=w*.45 and (body.sum(axis=1)>=2).sum()>=h*.25:
            cups+=1
    if cups:
        # 多个图案不能佐证店招；疑似交互时仍要挡住前进。
        return cups==1 or interaction

    # 杯沿、把手、盘底常由黑缝隔开。仅横向跨过小缝找候选，笔画占比和杯身支撑都查原白色掩码。
    # 两个区域沿用上面的 1080p 杯心。F 行图标较小，按各自图框估计杯沿跨度，不拿店招尺寸套小图。
    min_rim,max_rim,gap=(7,34,2) if interaction else (12,68,4)
    # 分裂笔画与连通杯形使用同一原区，不能对碎片重新套更窄的参考中心。
    x_min,y_min,x_max,y_max=position.expand(box)
    height,width=mask.shape
    joined=cv2.morphologyEx(mask,cv2.MORPH_CLOSE,np.ones((1,gap+1),np.uint8))
    # 逐行取白色横段 [left,right)。哪怕杯底和杯身接触，盘底仍拥有独立的横段。
    edges=np.diff(np.pad(joined.astype(np.int8),((0,0),(1,1))),axis=1)
    rows,left=np.nonzero(edges==1)
    _,right=np.nonzero(edges==-1)
    span=right-left
    sums=np.pad(mask.cumsum(axis=1,dtype=np.int32),((0,0),(1,0)))
    solid=sums[rows,right]-sums[rows,left]
    valid=(left>0)&(right<width)&(solid>=span*.55)
    centers=(left+right)*.5
    abs_x=origin_x+centers
    rims=valid&(span>=min_rim)&(span<=max_rim)&(abs_x>=x_min)&(abs_x<=x_max)
    bases=valid&(span>=min_rim*.65)
    for i in np.flatnonzero(rims):
        y,l,r,w=rows[i],left[i],right[i],span[i]
        # 同一杯沿下方寻找居中的短底线或宽盘沿，排除相邻文字和上方蒸汽。
        depth=rows-y
        below=(bases&(depth>=max(5,w*.35))&(depth<=w*1.45)
               &(span>=w*.65)&(span<=w*1.95)&(np.abs(centers-centers[i])<=w*.3)
               &(top+(rows+y)*.5>=y_min)&(top+(rows+y)*.5<=y_max))
        for j in np.flatnonzero(below):
            bottom=rows[j]
            if not belongs(centers[i],(bottom+y)*.5,w,depth[j]):
                continue
            body=mask[y+1:bottom,l:r]
            side=max(2,w//3)
            support=max(2,body.shape[0]*.3)
            if (body[:,:side].any(axis=1).sum()<support
                    or body[:,-side:].any(axis=1).sum()<support):
                continue
            # 两边外伸的盘沿可与杯身互证。底线偏短时还须在杯身侧上方找到独立把手笔画。
            if left[j]<l and right[j]>r and span[j]>=w*1.12:
                return True
            flank=max(3,w//2)
            band=mask[y+1:bottom-max(1,depth[j]//5)]
            for handle in (band[:,max(0,l-flank):l],band[:,r:r+flank]):
                if (handle.any(axis=0).sum()>=max(2,w*.12)
                        and handle.any(axis=1).sum()>=max(2,depth[j]*.22)):
                    return True
    return False


def _mark_score(frame,label,names):
    """目标已按场景、位置和唯一性核实。只给弱读的同一字框做局部补读，不改变目标名称。"""
    if not label.bounds or label.text not in names:
        return None
    if vision.PAGE_SCORE<label.confidence<=1:
        return label.confidence
    if frame is None or label.confidence<.55:
        return None
    checked=vision.ocr_review.measured(frame,label,names,minimum=activity_marks.READ_MIN)
    if checked.text in names:
        verified=activity_marks.confirm_plain(frame,checked)
        if verified:
            return verified.confidence
    return None


def _static_word(page,frame,word):
    """同区唯一店招或知名度。复读跟随本帧实测字心，固定框不提供移动目标。"""
    if word=="知名度":
        area=(896,963,1035,1016)
    elif word=="咖啡工坊":
        area=(750,363,941,480)
    else:
        return None
    same=[t for t in page.labels if position.inside(t.x,t.y,area) and t.text==word]
    if not same:
        return activity_marks.plain_label(None,(word,),area,frame=frame) if frame is not None else None
    if len(same)!=1:
        return None
    label=same[0]
    if label.bounds and label.confidence<=vision.PAGE_SCORE:
        l,t,r,b=label.bounds
        if any(item is not label and l<=item.x<r and t<=item.y<b for item in page.labels):
            return None
    score=_mark_score(frame,label,(word,))
    return replace(label,confidence=score) if score is not None else None


def _table_hud(page,frame=None):
    """外场快捷键用实测分行、左右顺序与完整词互证。仅有活动名不能触发移动。"""
    # Ctrl 的右边缘有已知连读，保留原键帽别名。实测弱字只在本帧原位补读。
    def pair(actions,keys,x,y):
        # 同行键帽可能与动作名被读成一条。分读要求两者实际纵向投影相交，
        # 不再用中心差 20 判断。在同一位置同时读到两种布局时仍保留歧义。
        joined=activity_marks.plain_label(page,(actions[0]+keys[0],),(x-35,y-16,x+65,y+16),frame=frame)
        action=activity_marks.plain_label(page,actions,(x-20,y-16,x+20,y+16),frame=frame)
        key=activity_marks.plain_label(page,keys,(1820,y-16,1865,y+16),frame=frame)
        if joined:
            return joined if not action and not key else None
        if (action and key and action.x<key.x
                and max(action.bounds[1],key.bounds[1])<min(action.bounds[3],key.bounds[3])):
            return action
        return None

    sprint=pair(("冲刺","冲刺[","冲刺【"),("Shift",),1796,953)
    walk=pair(("缓行",),("Ctrl","Ctr]","Ctr"),1796,996)
    if (not sprint or not walk or sprint.y>=walk.y
            or not activity_marks.plain_label(page,("Alt",),(1818,90,1858,120),frame=frame)):
        return False
    # 抓取和观察共用白色的鼠标图案，有一行可能漏字。另一行必须出现在对应的原位置。
    def seen(word,area):
        return activity_marks.plain_label(page,(word,),area,frame=frame)
    if not (seen("抓取",(1800,852,1865,887)) or seen("观察",(1800,894,1858,928))):
        return False
    # 底行合读或分读，均须有轮盘名和键名。
    wheel=pair(("功能轮盘",),("Tab",),1778,1037)
    return bool(wheel and walk.y<wheel.y)


def _counter_shortcuts(page,frame):
    """由柜台原图复核室内“抓取”弱读数。返回仅供事务导航使用的页面，不补造缺字。"""
    # 1080p 实测柜台前抓取为 0.576，窄框分别为 0.666 和 0.665。只在上下键位吻合时补读。
    if frame is None or frame.shape[:2]!=(1080,1920):
        return page
    weak=[t for t in page.labels if t.text=="抓取" and position.inside(t.x,t.y,(1806,897,1846,925))]
    if (len(weak)!=1 or not weak[0].bounds or not .55<=weak[0].confidence<=vision.PAGE_SCORE
            or not activity_marks.plain_label(page,("Alt",),(1838,104,1838,104),frame=frame)
            or not activity_marks.plain_label(page,("Ctrl","Ctr","Ctr]","奔跑Ctrl","缓行Ctrl"),
                                               (1776,982,1864,1010),frame=frame)):
        return page
    old=weak[0]
    verified=vision.ocr_review.measured(frame,old,("抓取",),minimum=activity_marks.READ_MIN)
    fixed=activity_marks.confirm_plain(frame,verified)
    if not fixed:
        return page
    reread=vision.Page(tuple(fixed if t is old else t for t in page.labels))
    # 已读清的本行独立有效。整套快捷栏是否齐全由各自调用者判断。
    return reread

@activity_marks.same_frame
def _interaction_keys(frame):
    """咖啡和红藤共用全局键帽定位。另查原页、实际同行文字及同屏干扰。"""
    return position.interaction_caps(frame)


def _interaction_key(frame):
    """一个或多个真实键帽都须停步。允许按 F 还要在同帧命中唯一同行名称。"""
    return bool(_interaction_keys(frame))


def _counter_marker(page,frame,*,hud_valid):
    """没有店招时以实测机身菱形补证，仍须核实室内并排除交互。"""
    if (frame is None or frame.shape!=(1080,1920,3) or not hud_valid
            or page.blocking_notice()
            or page.has("咖啡工坊","重试","领取","暂停","已获得","交互","进入","进行中","结算","开始营业")
            or _walk_obstructed(page,frame,("咖啡工坊",),(750,363,941,480))):
        return None
    vision.require_frame(frame)
    return _diamond(frame)


def _diamond(frame):
    """只提供图形证据，不能自行允许走近。"""
    import cv2,numpy as np
    if getattr(frame,"shape",None)!=(1080,1920,3):
        return None
    left,top,right,bottom=position.expand((1160,445,1260,546))
    tile=frame[top:bottom,left:right]
    white=((tile.min(axis=2)>216)&(np.ptp(tile,axis=2)<52)).astype(np.uint8)
    parts=cv2.connectedComponentsWithStats(white,8)[2][1:]
    found=[]
    for x,y,w,h,n in parts:
        if not (27<=w<=35 and 19<=h<=26 and 119<=n<=190):
            continue
        cx,cy=int(x+w//2),int(y+h//2)
        if not position.near(left+cx,top+cy,1210,494):
            continue
        # 小芯须在外菱形内并覆盖其中心。允许抗锯齿改变内外框的重心。
        cores=[1 for u,v,a,b,m in parts if 4<=a<=10 and 7<=b<=13 and 16<=m<=46
               and x<u<=cx<u+a<x+w and y<v<=cy<v+b<y+h]
        if len(cores)!=1:
            continue
        patch=white[y:y+h,x:x+w]
        if (any(block.sum()<2 for block in (patch[:3,w//2-4:w//2+5],patch[-3:,w//2-4:w//2+5],
                patch[h//2-4:h//2+5,:3],patch[h//2-4:h//2+5,-3:]))
                or any(block.sum()>2 for block in (patch[:4,:5],patch[:4,-5:],patch[-4:,:5],patch[-4:,-5:]))):
            continue
        found.append(vision.Label("咖啡机菱形标记",left+cx,top+cy,.65,
                                  bounds=(int(left+x),int(top+y),int(left+x+w),int(top+y+h))))
    return found[0] if len(found)==1 else None


def _key_row(page,keys,names,frame=None):
    """以唯一键帽为原点查 F 右侧的整列。同行、同名、无其他交互，不能从远处的店招推断。"""
    if len(keys)!=1:
        return [],[]
    x,y=keys[0]
    box=position.shift((1010,478,1360,656),x-945,y-564)
    if not box:
        return [],[]
    l,t,r,b=box
    # F 与文字可能各自移动。只认键帽右边的实际字框，同行另一项即使移出旧窄列也参与排除。
    column=[item for item in page.labels if t<=item.y<=b and
            (l<=item.x<=r or item.bounds and item.bounds[0]>x+16
             and position.inside(item.x,item.y,(1010,478,1360,656)))]
    def on_line(item):
        return (item.bounds and item.bounds[0]>x+16
                and 2*(min(item.bounds[3],y+16)-max(item.bounds[1],y-16))
                >=min(32,item.bounds[3]-item.bounds[1]))

    def matched(items):
        found=[]
        for item in items:
            if not on_line(item):
                continue
            word=vision.page_word(item.text,item.confidence,names)
            if not word and item.text in names and item.confidence>=.55:
                word=item.text
            if word:
                found.append((item,item if item.text==word else replace(item,text=word)))
        return found

    # 只有图标也属于漏字。跟随实测 F 行补读缺失名称，不再拿固定框心筛一次。
    found=matched(column)
    if not found and frame is not None:
        local=[item for item in vision.measured_labels(frame,(1010,478,1360,656))
               if t<=item.y<=b and item.bounds and item.bounds[0]>x+16]
        found=matched(local)
        if found:
            column=local+[item for item in column
                          if not any(item.same_detection(other) for other in local)]
    if len(found)!=1:
        return column,[mark for _,mark in found]
    raw,title=found[0]
    # 一枚键帽对应一行。杯子、棋牌等图标不是第二个交互；不同选项仍保留为冲突。
    column=[item for item in column if item is raw or not position.interaction_icon(item,raw)]
    return column,[title]


def _walk_obstructed(page,frame,names,sign_box,*,keys=None):
    """任一 F 键或交互文字都要求停步。远处的唯一柜台或牌桌标题不充当 F 行。"""
    if keys is None:
        keys=_interaction_keys(frame)
    if keys:
        return True
    for item in page.labels:
        if item.text.upper()=="F" and position.inside(item.x,item.y,(921,538,969,590)):
            return True
        if not position.inside(item.x,item.y,(965,450,1460,706)):
            continue
        if item.text in names and position.inside(item.x,item.y,sign_box):
            # 店招与交互列的允许位置相交，不能仅凭绝对坐标决定已在 F 行。
            if not position.inside(item.x,item.y,(1077,545,1125,586)):
                continue
            if not item.bounds or sum(t.text in names and position.inside(t.x,t.y,sign_box)
                                      for t in page.labels)!=1:
                return True
            if item.text=="咖啡工坊":
                if _cup_mark(frame,interaction=True,label=item):
                    return True
                if _cup_mark(frame,label=item) or _diamond(frame):
                    continue
            elif item.text in VINE_NAMES:
                # 牌桌顶标没有咖啡杯。疑似键帽或实测交互行仍须停步，单一浮字不授权前进。
                # 唯一实测顶标由外场互证，只有弱读才复核两种留白。
                from modules.dungeon.repeat import beacon
                if not beacon._key_visible(frame) and (page.world() or _table_hud(page,frame)):
                    continue
            return True
        if (item.text in names or any(key in item.text for key in
                ("交谈","对话","领取","开启","调查","进入","确认","白果","互动"))):
            return True
    return False


def _counter_state(page,frame,action):
    """同帧拆分柜台的环境、交互及否决信号。只查现有标签和 F 键图形，不为日志重新识别。"""
    def seen(names,box):
        return bool(activity_marks.plain_label(page,names,box,frame=frame))

    # 仅核各自需要的实测快捷行。保留合行的奔跑 Ctrl、功能轮盘 Tab。
    alt=seen(("Alt",),(1818,90,1858,118))
    grab=seen(("抓取",),(1806,897,1846,925))
    observe=seen(("观察",),(1806,938,1846,966))
    move_pair=seen(("奔跑Ctrl","缓行Ctrl"),(1800,982,1840,1010))
    move=move_pair or seen(("奔跑","缓行"),(1776,982,1816,1010))
    ctrl=move_pair or seen(("Ctrl","Ctr","Ctr]"),(1824,982,1864,1010))
    wheel_pair=seen(("功能轮盘Tab",),(1790,1023,1830,1051))
    wheel=wheel_pair or seen(("功能轮盘",),(1758,1023,1798,1051))
    tab=wheel_pair or seen(("Tab",),(1824,1023,1864,1051))
    run=seen(("奔跑","奔跑Ctrl"),(1776,982,1840,1010))
    outside=any(t.text in ("冲刺","冲刺Shift","跳跃","召唤马匹") and t.confidence>=.59
                and position.inside(t.x,t.y,(1690,730,1900,1060)) for t in page.labels)
    # 两行室内专属提示，或其中一行加独立快捷栏。两行都漏时须读到奔跑和完整的两对底栏。
    hud=bool(not outside and (grab and observe or (grab or observe) and (alt or move and ctrl or wheel and tab)
                             or run and ctrl and wheel and tab))
    dialog=bool(page.dialog() or page.conversation_prompt())
    blocked=bool(page.blocking_notice())
    conflict=bool(dialog or blocked or outside or page.battle_objective() or
                  page.has("领取","是否","消耗","确认","取消","购买","暂停","结算","开始营业","开始制作"))
    keys=_interaction_keys(frame)
    key=len(keys)==1
    column,names=_key_row(page,keys,("咖啡工坊",),frame)
    interaction=len(names)==1 and len(column)==1
    if action=="coffee_walk":
        sign_box=(750,363,941,480)
        conflict=conflict or _walk_obstructed(page,frame,("咖啡工坊",),sign_box,keys=keys)
        names=[t for t in page.labels if position.inside(t.x,t.y,sign_box) and t.text=="咖啡工坊"]
        title=len(names)==1
    else:
        # 右侧唯一的工坊交互足以定位；任何其他交互包括白果对话均否决，左侧店招无需可见。
        conflict=conflict or len(keys)>1 or len(column)>1 or bool(column and not names)
        title=bool(names)
    return dict(alt_visible=alt,grab_visible=grab,observe_visible=observe,move_visible=move,
                ctrl_visible=ctrl,wheel_visible=wheel,tab_visible=tab,full_indoor=bool(page.indoors()),
                indoor=hud,hud_valid=hud,dialog=dialog,blocked_notice=blocked,no_conflict=not conflict,
                key_visible=key,interaction_name=interaction,title_found=title),names


def counter_hint(page,frame):
    """只有当前柜台的局部证据时原地补读。只用于避免再次传送，不提供动作许可。"""
    if frame is None or frame.shape!=(1080,1920,3):
        return False
    state,_=_counter_state(page,frame,"coffee_open")
    if state["interaction_name"] and (state["key_visible"] or state["hud_valid"]):
        return True
    return state["hud_valid"] and any(t.text=="咖啡工坊" and position.inside(t.x,t.y,(750,363,941,480))
                                      for t in page.labels)


def _coffee_target(page,action,frame):
    """整页、补读、发送前和临按共用同一判据。仅返回走近或交互的键盘目标。"""
    if frame is None or frame.shape!=(1080,1920,3):
        return None
    page=_counter_shortcuts(page.safe(),frame)
    state,names=_counter_state(page,frame,action)
    if not state["no_conflict"] or not state["hud_valid"]:
        return None
    if action=="coffee_open":
        if not state["key_visible"] or not state["interaction_name"]:
            return None
        label=names[0]
        score=_mark_score(frame,label,("咖啡工坊",))
        if score is None:
            return None
        return CounterTarget(label.text,label.x,label.y,score,bounds=label.bounds,action=action)
    # 只有键帽和整列交互均未出现时才可走近。杯标可以引导局部重读，不代替店名或机身菱形。
    vision.require_frame(frame)
    sign=_static_word(page,frame,"咖啡工坊")
    cup=_cup_mark(frame,label=sign)
    if not sign and cup and not page.has("咖啡工坊"):
        sign=activity_marks.plain_label(None,("咖啡工坊",),(736,352,958,492),frame=frame)
    if sign and not names and position.inside(sign.x,sign.y,(1077,545,1125,586)):
        # 局部检测补回的店名同样要排除交互行；整页没读到不能绕过同一套排他检查。
        if _walk_obstructed(vision.Page((*page.labels,sign)),frame,("咖啡工坊",),(750,363,941,480)):
            return None
        cup=_cup_mark(frame,label=sign)
    sign=sign or _counter_marker(page,frame,hud_valid=state["hud_valid"])
    if not sign:
        return None
    return CounterTarget(sign.text,sign.x,sign.y,sign.confidence,bounds=sign.bounds,action=action,cup_mark=cup)


def report_identity(page):
    """仅供普通统计页导航比较胜负。已读到翻页提示时无需反复识别分数。"""
    from modules.vine.strategy import vine_ui
    state=vine_ui.chart_navigation(page)
    return state[0] if state else None


def same_report(before,current):
    """普通翻页保留胜负和页面类型。报价与实际领取不从这里取得依据。"""
    known=report_identity(before)
    return bool(known and known==report_identity(current))



def target(page,action,frame=None,*,ctx=None):
    """核对整页、目标文字与位置，返回活动中唯一的操作目标，无法确认时返回空。"""
    from modules.session.navigation import field
    from modules.session.preflight import arrival
    if action in ("pass_menu","stage_menu","news_menu"):
        # 主菜单已由上下两行核实，发送时再核目标本身的实测框。
        if not field.menu_title(page.safe()) or page.has("领取","是否","取消","确认","放弃","点击空白区域"):
            return None
        kinds={"pass_menu":(1411,459,1518,507),"stage_menu":arrival._LOWER[1][1],"news_menu":(389,454,509,507)}
        return page.only((LABELS[action],),kinds[action])
    if action=="estate_card":
        # 本次目标是左侧地产，必须实测原文，其他地标不能提供它的落点。
        return (activity_marks.plain_label(page,("地产",),(455,550,585,622),frame=frame)
                if target(page,"affairs",frame) else None)
    if action=="activity_hub":
        # 上排待办和实际下排目标即可证明归属。旁边的城中大事不参与点击。
        top=field.menu_title(page.safe())
        if top and not page.has("领取奖励","取消","确认","是否","点击空白区域","放弃"):
            lower=page.only(("城中动向",),arrival._LOWER[0][1])
            return lower if lower and lower.y>top.y else None
        return None
    if action in ("affairs","hub_back"):
        # 棋盘标题、中央入口和侧方棋子共同判页。实际进入仍由 hub 核左右棋子及目标黑栏。
        if (page.safe().only(("城中动向",),(80,32,220,102)) and not page.blocking_notice()
                and not page.has("是否","消耗","放弃","开始","领取","确认","取消","关闭")):
            center=page.only(("万能事务",),(864,372,1056,441))
            if center and ((frame is not None and activity_marks.affairs_bar(frame,anchor=center))
                           or activity_marks.plain_label(page,("地产",),(437,550,607,629),frame=frame)):
                return center
        return None
    if action in ("affairs_back","coffee_card","vine_card"):
        # 页眉与本次卡名确认当前层，选卡和临按不要求无关三张卡也读全。
        if (page.safe().has("是否","取消","确认","选择难度","消耗","领奖","领取","前往","开始")
                or page.blocking_notice()):
            return None
        header=page.only(("城中动向",),(92,26,213,66))
        section=page.only(("万能事务",),(91,67,220,107))
        if action=="affairs_back":
            if not header or not section or header.y>=section.y:
                return None
            return next((label for row in activity_marks.CARDS[2:]
                         if (label:=page.only(row[-1],activity_marks._box(row)))),None)
        row=activity_marks.CARDS[activity_marks.PLAN[action][0]]
        target_name=page.only(row[-1],activity_marks._box(row))
        if header and section and header.y<section.y and target_name and target_name.bounds:
            return activity_marks.card_name(target_name)
        if frame is not None and (section or target_name):
            return activity_marks.card_label(frame,action)
        return None
    if action in ("coffee_travel","vine_travel","affairs_map_back"):
        # 只接受由万能事务打开的活动专页。活动地点和历练地图的快速移动图案不同。
        if (page.safe().has("消耗","精力","行程","确认","是否","取消","购买","领取","未解锁")
                or not page.only(("相关活动地点",),(86,116,258,205))
                or not page.only(("奖励预览",),(1370,770,1510,837))):
            return None
        names=("咖啡工坊",) if action=="coffee_travel" else VINE_NAMES
        if action=="affairs_map_back":
            names+=("咖啡工坊",)
        # 左边是地点列表，右边是唯一的当前详情。切页残影不能借旧名和新按钮放行。
        detail=(1394,31,1576,101)
        places=VINE_NAMES+("咖啡工坊",)
        def measured(words,box):
            hits=[v for v in page.labels if v.text in words and position.inside(v.x,v.y,box)]
            if len(hits)>1:
                return None
            if hits:
                return activity_marks.plain_label(page,words,box,frame=frame)
            return activity_marks.plain_label(None,words,box,frame=frame) if frame is not None else None

        right=measured(places,detail)
        left=measured(places,(112,239,265,302))
        if (not right or not left or right.text not in names
                or (right.text=="咖啡工坊")!=(left.text=="咖啡工坊")):
            return None
        # 同名弱字也参与排除；整页漏行时复用同帧局部找到的唯一按钮。
        found=measured(("快速移动",),(1522,947,1718,1020))
        if action=="affairs_map_back":
            return found
        if page.blocking_notice() or page.dialog() or not found or not found.bounds:
            return None
        return found
    if action in ("coffee_walk","coffee_open"):
        return _coffee_target(page,action,frame)
    if action=="vine_walk":
        # 牌桌顶标实测中心 (943,305)。目标须为唯一原文，右侧任何交互选项均禁止前进。
        keys=_interaction_keys(frame)
        if (frame is None or keys or not (page.safe().world() or _table_hud(page,frame)) or page.conversation_prompt()
                or page.blocking_notice() or page.dialog() or page.battle_objective()
                or page.has("领取","是否","消耗","确认","取消","购买")
                or _walk_obstructed(page,frame,VINE_NAMES,(908,270,978,340),keys=keys)):
            return None
        sign_box=(908,270,978,340)
        signs=[t for t in page.labels if t.text in VINE_NAMES and position.inside(t.x,t.y,sign_box)]
        if not signs:
            label=activity_marks.plain_label(None,VINE_NAMES,sign_box,frame=frame)
            if not label or _walk_obstructed(vision.Page((*page.labels,label)),frame,VINE_NAMES,sign_box,keys=keys):
                return None
        elif len(signs)!=1 or not signs[0].bounds:
            return None
        else:
            label=signs[0]
        x,y=label.x,label.y
        score=_mark_score(frame,label,VINE_NAMES)
        if score is not None:
            return ActivityTarget(label.text,x,y,score,bounds=label.bounds,action=action)
        return None
    if action=="vine_open":
        if (not (page.safe().world() or _table_hud(page,frame))
                or page.blocking_notice() or page.dialog() or page.battle_objective()
                or page.conversation_prompt() or page.has("领取","是否","消耗","确认","取消","购买")):
            return None
        column,candidates=_key_row(page,_interaction_keys(frame),VINE_NAMES,frame)
        if len(column)!=1 or len(candidates)!=1:
            return None
        label=candidates[0]
        x,y=label.x,label.y
        score=_mark_score(frame,label,VINE_NAMES)
        if score is not None:
            return ActivityTarget(label.text,x,y,score,bounds=label.bounds,action=action)
        return None
    if action in ("vine_room_back","vine_lobby_back"):
        # 只从未开始的新关卡或普通角色选择页返回。初次指引、继续对局或统计页面都要交给专用入口。
        from modules.vine.strategy import vine_ui
        if page.safe().has("继续","暂停","进入红藤","点击","确定","取消","确认","是否","放弃","领取","消耗","退出","重开","结算"):
            return None
        if action=="vine_room_back":
            room=vine_ui.room(page,frame)
            return page.only(("关卡选择",),(94,66,224,106)) if room and not room.progress else None
        # 已核实的锁定条件页没有挑战按钮。只允许按 Esc 退回城市，绝不点条件、交易或解锁。
        from modules.vine import vine_series
        page=vine_ui.lobby_page(page,frame)
        if vine_ui.opponent(page,frame) or vine_series.requirement(page,frame):
            return page.only(("秘密交易",),(105,940,235,1015))
        return None
    if action=="vine_report":
        from modules.vine.strategy import vine_ui
        return vine_ui.chart_next(page)
    if action in ("vine_finish","vine_skip"):
        # 这两个入口均不会领取行程，单局的默认策略也不会触发它们。
        from modules.vine.strategy import vine_ui
        return (vine_ui.finish_button if action=="vine_finish" else vine_ui.skip_button)(page,frame)
    if action=="vine_leave_offer":
        # 普通局额外行程页为三个按钮，退出在最左侧。与首通两按钮支付页、领取重开与确认框完全隔离。
        from modules.vine import vine_reward
        # 有报价时核实三个按钮及行程提示，无奖励时核实独立提示与双按钮。两者只返回左侧退出。
        return vine_reward.leave_offer(page,frame)
    if action=="vine_exit":
        # 与正式结算共享核验，调试入口也只能从已到账页面退出，绝不点击右侧的重新挑战。
        from modules.vine import vine_reward
        # 退出必须与本次结算的原笔实收匹配，无控制器不得退回默认金额。
        return vine_reward.exit_for(ctx,page,frame) if ctx is not None else None
    if action=="vine_intro":
        from modules.vine.strategy import vine_ui
        return vine_ui.opponent(page,frame)
    if action=="vine_tip":
        from modules.vine.strategy import vine_ui
        tip=vine_ui.lesson(page) or vine_ui.directed(page,frame)
        # 需要持续移动并核对回执的教学不能走单次点击入口。
        return tip[1] if tip and tip[0]!="教学·调整顺序" else None
    if action=="vine_pass":
        from modules.vine.strategy import vine_ui
        return vine_ui.tutorial_shop(page)
    if action in ("vine_lesson_seal","vine_lesson_lager","vine_lesson_crown","vine_lesson_moon"):
        from modules.vine.strategy import vine_ui
        return vine_ui.lesson_item(page,frame,action.rsplit("_",1)[1])
    if action=="vine_guide":
        from modules.vine.strategy import vine_ui
        return vine_ui.guide(page,frame)
    if action=="vine_first":
        # 仅限样例第一次教学入口。行程只在右侧竞秘奖励一栏显示，不能点击奖励或任何确认。
        from modules.vine.strategy import vine_ui
        room=vine_ui.room(page,frame)
        # 行程存量与首次免费进入无关。只认首角色首档的新局，绝不把“继续游戏”当作首次教学。
        if (room and not room.progress and not room.cleared and room.chapter==room.selected==room.available==1
                and room.start.text=="开始竞秘" and room.start.bounds
                and not page.blocking_notice() and not page.has("点击开始","任意处继续","当前进度","继续游戏")
                and not vine_ui.instruction(page)
                and page.only(("门外人大厅",),(1438,87,1591,154))
                and page.only(("5/次",),(1820,744,1906,816))):
            return room.start
        return None
    if action=="coffee_guide":
        from modules.coffee import barista as coffee
        return coffee.introduction(page,frame)
    if action in ("coffee_info_read","coffee_info_back"):
        # 只对图文规则层滚动一次或返回一次，不能在结算或补充界面按下 Esc。
        title=page.safe().only(("咖啡工坊规则说明",),(593,302,818,375))
        if not title or page.has("是否","取消","确定","补充","确认重置","立即领取","挑战失败"):
            return None
        if page.has("基础玩法") and page.has("顾客的需求") and page.has("配料"):
            return title
        # 规则面板实测五个滚轮刻度只翻半页。中段保留“特殊步骤”，可继续向下查阅峰值解锁条件。
        if (page.has("特殊步骤") and page.has("小游戏") and page.has("额外营收")
                and page.has("日常营业","订单","峰值营业")):
            return title
        if action=="coffee_info_back" and page.has("订单") and page.has("特殊步骤","峰值营业","限时的特殊"):
            return title
        return None
    if action=="coffee_to_daily":
        # 从已确认的峰值页返回日常页签，锁定文字只用来说明原因，不点它本身。
        from modules.coffee import barista as coffee
        return coffee.daily_tab(page,frame)
    if action=="coffee_to_peak":
        # 顶栏各自实测。仅切页，不点击右下开始制作。
        from modules.coffee import barista as coffee
        if (frame is None or page.safe().has("确认","取消","重置","是否","领取","消耗","退出","未解锁","规则说明")
                or not (page.only(("日常营业",),(80,92,262,164))
                        or vision.local_label(frame,("日常营业",),(80,92,262,164),heading=True))
                or not (tab:=coffee.peak_tab(page,frame,from_daily=True))
                or not coffee.menu_label(frame)):
            return None
        return tab
    if action=="coffee_back":
        # 咖啡列表确认左、右两端的标签，结算、确认与暂停画面一律不返回。
        from modules.coffee import barista as coffee
        if frame is not None and coffee.peak_page(page,frame):
            clean=coffee.menu_page(page,frame).safe()
            if coffee.peak_state(clean,frame):
                return clean.only(("历史最高营收额",),(1253,343,1475,405))
            return None
        # 日常标题在大区整读中可能漏字，先在本帧局部查回实际页名。
        if (frame is not None and (page.safe().only(("日常营业",),(80,92,262,164))
                                   or vision.local_label(frame,("日常营业",),(80,92,262,164),heading=True))
                and coffee.peak_tab(page,frame)
                and not page.has("是否","取消","确认","关闭","重置","领取","规则说明")):
            return coffee.menu_label(frame)
        return None
    if action=="coffee_info":
        # 只读规则入口在行程票左侧，补充加号在右侧 x=1740。只在首关列表核实圆环与 i 的笔画后打开。
        from modules.coffee import barista as coffee
        import cv2,numpy as np
        if (frame is None or coffee.describe(frame,page)!=coffee.DAILY or not page.safe().only(("咖啡工坊",),(80,30,240,99))
                or not page.only(("入门指南",),(552,190,754,296))
                or not activity_marks.plain_label(page,("开始制作",),(1572,876,1760,994),frame=frame)
                or not page.only(("日常营业",),(82,91,244,166)) or page.has("取消","确认","行程不足","领取")):
            return None
        # 实机圆心 (1549,60)，半径 14 像素左右，内外留有暗色间隙。
        # 同时检验完整外环、中心 i 和内外暗带。积分匹配整块笔画，每个候选都必须完全在客户区内。
        l,t,r,b=position.expand((1529,40,1570,81))
        bright=(cv2.cvtColor(frame[t:b,l:r],cv2.COLOR_BGR2GRAY)>131).astype(np.float32)
        yy,xx=np.ogrid[-20:21,-20:21]
        radius=np.hypot(xx,yy)
        valid=None
        for mask,lower,upper in ((radius<5,.10,.5),((radius>=13)&(radius<16),.26,.61),
                                 ((radius>9)&(radius<12),-1.,.05),(radius>17,-1.,.08)):
            fraction=cv2.matchTemplate(bright,mask.astype(np.float32),cv2.TM_CCORR)/int(mask.sum())
            ok=(fraction>lower)&(fraction<upper)
            valid=ok if valid is None else valid&ok
        ys,xs=np.where(valid)
        if not len(xs) or np.ptp(xs)>8 or np.ptp(ys)>8:
            return None
        # 同一圆心邻近多个采样取其中实际命中的位置。上面的 8 是圆环内部峰宽，不与基准或上一帧比较。
        index=int(np.argmin((xs-np.median(xs))**2+(ys-np.median(ys))**2))
        x,y=int(xs[index])+l+20,int(ys[index])+t+20
        return vision.Label("咖啡规则",x,y,bounds=(x-14,y-14,x+15,y+15))
    return None

def _scan(ctx,frame=None,*,observe_only=False):
    """只从前台读取一张可用画面。临时过暗的转场可以再等一帧，其他异常均交给调用者。"""
    if frame is None:
        frame=retrying.observe(ctx) if observe_only else duel.sample(ctx)
    if frame is None:
        return None
    from modules.coffee import barista as coffee
    page=coffee.menu_page(vision.recognized(frame),frame)
    # 切到峰值时有一帧先出说明，随后才出现标题和亮页签。只等新帧，不据此执行任何操作。
    if (any(coffee.peak_description(t) for t in page.labels) and page.has("峰值营业")
            and not page.dialog() and not page.check_update().blocking_notice()
            and not page.has("确定消耗","行程不足","支付","充值","确认购买","重新登录")):
        return None
    page=_counter_shortcuts(page.safe(),frame)
    ctx.check()
    if frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
        clicks.failed(ctx,"motion",frame=frame)
        return None
    # 工坊关闭层淡入或淡出时，背景仍能读到探索栏。不能当成已经回城，也不能再按退出。
    shop_title=any(t.text=="结束经营" and position.inside(t.x,t.y,(884,393,1034,443)) for t in page.labels)
    shop_body=any("是否退出咖啡工坊" in t.text and position.inside(t.x,t.y,(767,504,1158,557))
                  for t in page.labels)
    if (shop_title or shop_body) and page.has("是否结束","当前的日常营业关卡","消耗","支付","领取","重新挑战",
                                             "购买","重置","放弃","登录","验证","警告","系统提示","取消","确认"):
        clicks.failed(ctx,"blocked",frame=frame)
        raise RuntimeError("经营或其他确认尚未结束，未将背景当作城市")
    if (shop_title or shop_body) and ctx.phase in ("coffee_back","coffee_shop_exit"):
        # 离店动作与结果均由 coffee_targets.return_city 核实，只交回观察权。
        clicks.failed(ctx,"back",frame=frame,action="退出",title_found=shop_title)
        return None
    if vars(ctx).get("_opening_route") and page.has("结束经营","是否退出咖啡工坊","咖啡工坊规则说明"):
        from modules.coffee import coffee_targets
        from modules.recovery import menu_recovery
        if (menu_recovery._ready(ctx) and (coffee_targets.shop_exit(frame)
                or not page.blocking_notice() and target(page,"coffee_info_back",frame))):
            clicks.failed(ctx,"route",frame=frame)
            raise menu_recovery.Unreadable("工坊退出或规则页尚未关闭，重新核对原入口")
    if shop_title or shop_body:
        # 开局误入完整离店询问由上面的专用返回处理。只有部分标题或正文时留在原处补读。
        clicks.failed(ctx,"read",frame=frame,title_found=shop_title)
        return None
    if page.has("是否","请确认","取消","重置确认","领取奖励","击败所有敌人","挑战失败","放弃奖励",
                "暂停中","点击空白区域","重新挑战","进入历练","已获得","确定消耗","退出经营"):
        clicks.failed(ctx,"blocked",frame=frame)
        raise RuntimeError("活动导航遇到未结束的交互，已停止")
    return page,frame


def _location_details(action,first,current,*,data=None,probe=False,same=None,count=None):
    """只记录本次实际观测的坐标、分值和标志。固定探测框另行标注，不参与位置匹配。"""
    info={"expected":{"coffee_walk":"咖啡柜台","coffee_open":"咖啡机交互",
                      "vine_walk":"红藤牌桌","vine_open":"红藤交互"}.get(action,"自动导航")}
    if probe:
        index,rows=activity_marks.PLAN[action]
        x,y=rows[index][:2]
        info.update(probe_only=True,first_x=x,first_y=y)
    elif first is not None:
        info.update(probe_only=False,first_x=int(first.x),first_y=int(first.y))
        if first.text!="咖啡机菱形标记":
            info["first_score"]=int(first.confidence*1000)
    if current is not None:
        info.update(next_x=int(current.x),next_y=int(current.y))
        if current.text!="咖啡机菱形标记":
            info["next_score"]=int(current.confidence*1000)
        if "first_x" in info:
            info.update(offset_x=abs(info["next_x"]-info["first_x"]),
                        offset_y=abs(info["next_y"]-info["first_y"]))
    if count is not None:
        info["unique_count"]=count
    if same is not None:
        info["target_same"]=same
    if data and action in ("coffee_open","coffee_walk","vine_open","vine_walk"):
        from modules.dungeon.repeat import beacon
        page,frame=data
        if action.startswith("coffee_"):
            state,names=_counter_state(page,frame,action)
            info.update(state)
            info["target_valid"]=isinstance(current,CounterTarget) and current.action==action
            info["cup_mark"]=(current.cup_mark if action=="coffee_walk" and isinstance(current,CounterTarget)
                              else _cup_mark(frame,interaction=action=="coffee_open",
                                             label=names[0] if len(names)==1 else None))
            if action=="coffee_walk":
                if current and current.text=="咖啡机菱形标记":
                    info["diamond"]=True
                elif not current and state["hud_valid"] and state["no_conflict"]:
                    info["diamond"]=False
                info["marker_found"]=bool(info["cup_mark"] or info.get("diamond"))
                if current and current.text=="咖啡工坊":
                    info["title_found"]=True
            else:
                info["marker_found"]=info["cup_mark"]
            # 未通过环境或冲突检查时保留实读店招或同行交互的原位置、置信度。
            if current is None and len(names)==1:
                info.update(next_x=int(names[0].x),next_y=int(names[0].y),
                            next_score=int(names[0].confidence*1000))
                if "first_x" in info:
                    info.update(offset_x=abs(info["next_x"]-info["first_x"]),
                                offset_y=abs(info["next_y"]-info["first_y"]))
        else:
            info.update(indoor=bool(page.indoors()),title_found=bool(page.has(*VINE_NAMES)),
                        key_visible=bool(_interaction_key(frame) and beacon._key_visible(frame)))
        if page.has("正在加载","加载中"):
            info["is_loading"]=True
        elif current is not None or info["indoor"] or _table_hud(page):
            info["is_loading"]=False
    return info


def static_limit():
    """与主菜单恢复、受控局部导航共用静态观察上限，避免导入控制器时形成循环。"""
    from modules.control import screen_guard
    return screen_guard.STATIC_NAVIGATION


def wait_read(ctx,number,*,deadline,frame=None,report=True,static=True):
    """先走公共五轮。静态过场剩余时间只观察新帧，不重发、不重置外层补读次数。"""
    if not static or number<=retrying.MAX_RETRIES or getattr(ctx,"_read_budget",None) is not None:
        return retrying.wait_retry(ctx,number,deadline=deadline,frame=frame,report=report)
    ctx.check()
    remaining=min(deadline,ctx.end)-time.monotonic()
    if remaining<=0:
        return False
    ctx.wait(min(1.,remaining))
    return time.monotonic()<min(deadline,ctx.end)


def wait(ctx,actions,*,initial=None,timeout=None,candidate=None,previous=None):
    """固定菜单读到页名与目标就返回，交互及移动按原流程处理。"""
    if not actions or any(a not in LABELS for a in actions):
        raise ValueError("活动入口不在可导航的范围内")
    static=not any(a in WALK_SECONDS or a in ("coffee_open","vine_open") for a in actions)
    if timeout is None:
        timeout=static_limit() if static else 12.
    start=time.monotonic()
    old=None
    fixed=all(a in activity_marks.PLAN for a in actions)
    # 只有实际重新取得原游戏前台的等待能从本步骤观察时间扣除。整轮上限和轮询次数不变。
    epoch=ctx.focus_epoch
    waited=ctx.focus_waited
    def elapsed():
        """返回当前入口的有效观察秒数，排除看护已核实的失焦等待。"""
        return time.monotonic()-start-max(0.,ctx.focus_waited-waited)
    if ctx.frame_epoch!=epoch or ctx.focus_pending.is_set():
        initial=candidate=None
    if candidate is not None:
        # 只有固定菜单的锚点是落点。移动、交互与传送的候选仅要求对当前帧做完整识别。
        if not fixed or initial is not None or candidate[0] not in actions:
            raise ValueError("首帧识别不属于目标入口")
        # 候选只是加速提示，不能继承调用方上一帧的标签。当前图重新核实入口和所属页面。
        if ctx._frame is not None:
            initial=_entry_scan(ctx,ctx._frame)
    # 切页后的前 0.32 秒只找固定锚点，避免第一张上个菜单的画面就触发慢速识别。
    fallback=start+.32
    # 读条和等待交互时每十五秒提示一次，不额外抓取画面，不改变两分钟内的核实上限。
    place={("coffee_open","coffee_walk"):"咖啡柜台",("vine_open","vine_walk"):"红藤牌桌"}.get(tuple(actions))
    progress=15
    misses=0
    # 快传可能先短暂恢复出发地的探索栏。只用目的地特有快捷栏判断落地，不用通用 world()。
    traveling=bool(place and timeout>12)
    landed_since=None
    # 只复用到达等待里已有的地图图像。目标店铺、读条或离图出现后，本次传送不再重发。
    travel_click=vars(ctx).get("_last_click") if traveling else None
    if travel_click and (travel_click.phase!=actions[0].split("_")[0]+"_travel" or not travel_click.sent_at
                   or travel_click.retries or travel_click.finished or ctx.delivered!=travel_click.before+1):
        travel_click=None
    travel_owner=menu_recovery._scope(ctx) if travel_click else None
    map_seen=None
    # 普通菜单、活动翻页和首次标记都允许淡入，目标读全即交回。
    # 从主菜单打开城中动向时有约 3 秒全屏过场。目标一出现即返回，期间继续局部探测。
    ready_at=3.6 if any(a in ("affairs","estate_card") for a in actions) else 1.45
    # 一次预读成功后可以不休眠直接复核，最短每两轮等待 35 毫秒。
    for i in range(2*(int(timeout/.035)+2)):
        ctx.check()
        if ctx.focus_epoch!=epoch:
            # 切回后重新定位这一层，不沿用先前的第二帧，也不回头重复点开已发出的上一层。
            epoch=ctx.focus_epoch
            previous=travel_click=None
            initial=old=None
            landed_since=None
        seconds=elapsed()
        if seconds>=timeout:
            break
        deadline=min(ctx.end,start+timeout+max(0.,ctx.focus_waited-waited))
        if place and seconds>=progress:
            ctx.log(f"正在核对{place} · 已等 {int(seconds)} 秒")
            progress=int(seconds)+15
        probe_action=None
        choices=[]
        try:
            if initial is not None:
                data,initial=initial,None
                if data[1] is not ctx._frame or ctx.frame_epoch!=epoch:
                    old=previous=None
                    continue
            elif fixed and not old:
                sample=retrying.observe(ctx) if misses or traveling else duel.sample(ctx)
                if sample is None:
                    travel_click=None
                candidate=activity_marks.probe(sample,actions)
                if epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
                    old=None
                    continue
                if candidate and candidate[0] in activity_marks.FIXED:
                    # 卡名已定位，卡内按点随同帧黑色名称条移动。
                    step,mark=candidate
                    if step in ("coffee_card","vine_card"):
                        found=mark
                    else:
                        found=activity_marks.control_point(sample,step,mark)
                    ctx.check()
                    if (found and sample is ctx._frame and ctx.frame_epoch==ctx.focus_epoch==epoch
                            and not ctx.focus_pending.is_set()):
                        clicks.confirm(ctx,frame=sample)
                        return step,mark,(None,sample)
                probe_action=candidate[0] if candidate else None
                if sample is None and previous is not None:
                    previous=None
                # 非固定目标只从整页取得真实字心。快速探针命中就读同一帧，不用预设中心参加双帧比较。
                probing=traveling and landed_since is None or not misses and seconds<ready_at
                if not candidate and probing and ((time.monotonic()<fallback and (i+1)%8) or sample is None):
                    ctx.wait(.038)
                    continue
                data=_scan(ctx,sample) if sample is not None else None
                fallback=time.monotonic()+.38
            else:
                # 第二帧仍查整页，网络错误、购买、领取和场景中出现的额外交互都不能被小块读字绕过。
                data=_scan(ctx,observe_only=bool(misses or traveling))
        except vision.TimedOverlay as error:
            old=None
            previous=travel_click=None
            clicks.failed(ctx,"read",error=error)
            if traveling and landed_since is None:
                ctx.wait(.035)
                continue
            misses+=1
            if not wait_read(ctx,misses,static=static,deadline=deadline,report=False):
                break
            continue
        if epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
            old=None
            continue
        if not data:
            previous=travel_click=None
        # 目标页尚未出现时，等动画结束再用整页证明仍在原入口。仅在当前层保留一次机会。
        # 沿用活动页切换动画的观察窗口，补点不重置本层时限。
        if previous is not None and seconds>=1.45 and data:
            gate,source=previous
            page,frame=data
            if page is None:
                data=_scan(ctx,frame)
                if not data:
                    continue
                page,frame=data
            if not _clear_entry(page):
                clicks.failed(ctx,"blocked",frame=frame)
                raise RuntimeError("普通入口出现遮挡或验证提示，停止导航")
            original=target(page,source,frame,ctx=ctx)
            if not original:
                previous=None
            elif (ctx.frame_epoch==ctx.focus_epoch and frame is ctx._frame
                    and not any(target(page,a,frame,ctx=ctx) for a in actions)):
                previous=None
                clicks.failed(ctx,"same_page",frame=frame,same_page=True)
                # 第二张图也必须仍在原入口。地图或列表迟到时直接重新分流，不预留补点许可。
                fresh=_entry_scan(ctx)
                if not fresh:
                    clicks.failed(ctx,"read")
                    misses+=1
                    if not wait_read(ctx,misses,static=static,deadline=deadline,report=False):
                        break
                    continue
                current,image=fresh
                button=target(current,source,image,ctx=ctx)
                if _clear_entry(current) and any(target(current,a,image,ctx=ctx) for a in actions):
                    # 原点击已迟到生效，保留这张目标图，下一次按实际页面分流。
                    initial=fresh
                    old=None
                    continue
                if (not button or original.text!=button.text or not _clear_entry(current)
                        or ctx.focus_epoch!=epoch or ctx.focus_pending.is_set() or ctx.frame_epoch!=epoch
                        or image is not ctx._frame or elapsed()>=timeout):
                    clicks.failed(ctx,"wrong_view",frame=image)
                    old=None
                    continue
                if not gate.allow_repeat(ctx,image):
                    clicks.failed(ctx,"same_page",frame=image,same_page=True,can_repeat=False)
                    old=None
                    continue
                try:
                    if not _repeat_entry(ctx,source,button,fresh,gate):
                        old=None
                        continue
                finally:
                    clicks.cancel_retry(ctx)
                old=None
                misses=0
                continue

        if data:
            page,frame=data
            if ("coffee_open" in actions and (page.blocking_notice() or page.conversation_prompt()
                                               or page.battle_objective())):
                expected="coffee_open" if _interaction_key(frame) else actions[-1]
                clicks.failed(ctx,"blocked",frame=frame,**_location_details(expected,None,None,data=data))
                raise RuntimeError("柜台附近出现对话、战斗或阻挡提示，未移动或交互")
            try:
                if all(a in activity_marks.FIXED for a in actions) and not _clear_entry(page):
                    clicks.failed(ctx,"blocked",frame=frame)
                    raise RuntimeError("菜单上仍有未确认的操作提示，未确认入口")
                choices=[(a,button) for a in actions if (button:=target(page,a,frame,ctx=ctx))]
                if travel_click:
                    # 活动地图没有费用；两侧同名、奖励预览、完整快速移动必须同时保留。
                    hit=None
                    if (not choices and not page.has("正在加载","加载中") and not page.world()
                            and travel_click is vars(ctx).get("_last_click") and travel_click.phase==ctx.phase
                            and menu_recovery._scope(ctx)==travel_owner and _clear_entry(page)):
                        hit=target(page,travel_click.phase,frame,ctx=ctx)
                    if not hit or not hit.bounds:
                        travel_click=None
                    elif ctx.last_frame>=travel_click.sent_at+ready_at:
                        if map_seen is None:
                            map_seen=ctx.last_frame
                            clicks.failed(ctx,"same_page",frame=frame,same_page=True,target_valid=True)
                        elif ctx.last_frame>map_seen and time.monotonic()<deadline:
                            def still_here(image):
                                # 当前临按图已由 _confirm_link 确认同一活动和新按钮内的原点。
                                return (ctx._watch.review_frame is image and menu_recovery._scope(ctx)==travel_owner
                                        and time.monotonic()<deadline and ctx.phase==travel_click.phase)
                            sent=clicks.retry_missed(ctx,frame,(hit.x,hit.y),prior=travel_click,verify=still_here)
                            travel_click=None
                            if sent:
                                continue
                ctx.check()
                if frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
                    old=previous=None
                    continue
            except vision.TimedOverlay as error:
                old=None
                previous=travel_click=None
                clicks.failed(ctx,"read",frame=frame,error=error)
                if traveling and landed_since is None:
                    ctx.wait(.035)
                    continue
                misses+=1
                if not wait_read(ctx,misses,static=static,deadline=deadline,report=False):
                    break
                continue
            if len(choices)>1:
                clicks.failed(ctx,"wrong_view",frame=frame,unique_count=len(choices),
                              wait_ms=int(elapsed()*1000),budget_ms=int(timeout*1000))
                raise RuntimeError("活动入口有多个候选，未操作")
            if choices:
                previous=None
                action,button=choices[0]
                # 地图和 F 行在 send 时有新帧临按复核，首帧已确认的柜台、牌桌不再多读一整页。
                if (action in activity_marks.FIXED or action in ("coffee_travel","vine_travel")
                        # 返回仅发送 Esc，临按有独立的当前页复核，不再先等两张同名文字。
                        or action in ("coffee_back","vine_room_back","vine_lobby_back")
                        or isinstance(button,ActivityTarget)):
                    if isinstance(button,ActivityTarget):
                        ctx.log(f"{LABELS[action]} · 已定位 {button.text}，用时 {elapsed()*1000:.0f} 毫秒")
                    clicks.confirm(ctx,frame=frame)
                    return action,button,data
                # 同一地点只认一次。若图文说明已自动翻到下一页，同名“确定”不算同一目标。
                tag=page.only(("日常营业","特殊小游戏"),(532,147,735,209)) if action=="coffee_guide" else None
                name=tag.text if tag else LABELS[action]
                same=bool(old and old[0]==action and name==old[2] and
                          (button.near(old[1]) if isinstance(button,ActivityTarget) else button.text==old[1].text))
                if probe_action==action and not old:
                    # 诊断对照的是同一帧的预设框和真正字心，绝不作为相邻帧的成功证明。
                    run_trace.observation(ctx,**_location_details(action,None,button,data=data,probe=True,count=len(choices)),
                                          wait_ms=int(elapsed()*1000),budget_ms=int(timeout*1000))
                if same and elapsed()<=timeout:
                    run_trace.observation(ctx,**_location_details(action,old[1],button,data=data,same=True,count=len(choices)),
                                          wait_ms=int(elapsed()*1000),budget_ms=int(timeout*1000))
                    ctx.log(f"{name}  ·  两帧核对 {elapsed()*1000:.0f} 毫秒")
                    clicks.confirm(ctx,frame=frame)
                    return action,button,data
                # 到达时交互提示可能取代前进提示，按新动作重新取证。只保留真实整页目标。
                if not old or old[0]!=action:
                    old=action,button,name
                    ctx.wait(.035)
                    continue
        if traveling:
            # 室外残留、读条、黑场、只有一张候选或半套快捷栏都不是落地失败。
            # 仅在目的地局部快捷提示持续稳定后，才把缺失的交互名或机台标记判为首个异常。
            # HUD 消失就退回原截止内的只读等待，不重发快传，也不重新获得补读次数。
            landed=bool(data and not page.dialog() and not page.blocking_notice() and
                        (_counter_state(page,frame,"coffee_walk")[0]["hud_valid"] if actions[0]=="coffee_open" else _table_hud(page,frame)))
            if not landed:
                landed_since=None
            elif landed_since is None:
                landed_since=seconds
            if landed_since is None or seconds-landed_since<ready_at:
                old=(action,button,name) if data and choices else None
                ctx.wait(.035)
                continue
        elif not misses and seconds<ready_at:
            old=(action,button,name) if data and choices else None
            ctx.wait(.035)
            continue
        failed_frame=data[1] if data else None
        current=(action,button,name) if data and choices else None
        wanted=(current or old or (probe_action or actions[-1],))[0]
        if data and not current and "coffee_open" in actions and _interaction_key(frame):
            wanted="coffee_open"
        details=_location_details(wanted,old[1] if old else None,current[1] if current else None,
                                  data=data,probe=not old and probe_action==wanted,
                                  same=False if old and current else None,count=len(choices) if data else None)
        clicks.failed(ctx,"unstable" if old else "read",frame=failed_frame,attempt=misses+1,
                      wait_ms=int(elapsed()*1000),budget_ms=int(timeout*1000),**details)
        old=current
        misses+=1
        if not wait_read(ctx,misses,static=static,deadline=deadline,report=False):
            break
    clicks.failed(ctx,"timeout",wait_ms=int(elapsed()*1000),budget_ms=int(timeout*1000),
                  expected=place or "自动导航")
    raise menu_recovery.Unreadable("未确认"+"或".join(LABELS[a] for a in actions)+"，没有重复操作")


def _menu_click(ctx,action,button,image):
    """先认页，再核真实控件。已获补点许可时只允许复核这一帧，不能将它改记为新的首次点击。"""
    if not button:
        clicks.failed(ctx,"wrong_view",frame=image)
        raise RuntimeError("缺少原菜单目标，未点击")
    ctx.phase=action
    scope=combat.ReadScope(ctx)
    from modules.control.evidence import NavChanged
    prior=vars(ctx).get("_last_click")
    requested=bool(prior and prior.requested)
    # 首卡已有独立观察时限。重读只交回 _coffee_map，不能在两层各用五次。
    attempts=1 if requested or action=="coffee_card" else retrying.MAX_RETRIES+1
    for attempt in range(attempts):
        if attempt:
            if not retrying.wait_retry(ctx,attempt,deadline=ctx.end,report=False):
                break
            image=retrying.observe(ctx)
        ctx.check()
        scope.check(ctx)
        if image is None or image is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
            clicks.failed(ctx,"motion",frame=image,attempt=attempt+1)
            continue
        scope.check(ctx,image)
        try:
            if action in ("coffee_card","vine_card"):
                current=activity_marks.card_label(image,action)
            else:
                found=activity_marks.probe(image,(action,))
                current=found[1] if found else None
            point=activity_marks.control_point(image,action,current) if current else None
        except vision.TimedOverlay as error:
            clicks.failed(ctx,"read",frame=image,error=error,attempt=attempt+1)
            continue
        if not point or current.text!=button.text:
            clicks.failed(ctx,"read",frame=image,attempt=attempt+1,title_found=bool(current),target_valid=False)
            continue
        ctx.check()
        scope.check(ctx)
        if image is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
            clicks.failed(ctx,"motion",frame=image)
            continue
        outer=vars(ctx).get("_read_budget")
        ctx._read_budget=outer if outer is not None else [attempt]
        ctx._menu_mark=(image,action,current)
        try:
            # 已用的控件补读次数交给控制器。临按移位只能重建同一份意图，不在业务再套一次点击。
            ctx.click(*point)
        except NavChanged:
            # 只有原首击可继续观察。送达不明、停止或原窗口失效仍按原异常上报。
            if requested and clicks.withdraw_menu(ctx,prior):
                return False
            raise
        finally:
            ctx._menu_mark=None
            ctx._read_budget=outer
        if ctx.delivered!=scope.sent+1:
            clicks.failed(ctx,"blocked")
            raise RuntimeError("活动入口发送状态未核实，未重发")
        return
    # 可能在补点登记前已经切页。撤销未消费的许可，由后继读页器判断是否到达。
    if requested and clicks.withdraw_menu(ctx,prior):
        return False
    if action=="vine_card" and not requested:
        raise RuntimeError("已见红藤入口，红藤卡归属或实际落点未核实，留在当前页")
    raise menu_recovery.Unreadable("活动入口未核准本帧唯一落点，未点击")


def _travel_click(ctx,action,button,data):
    """撤回未发请求时重定位。已发后由到达等待判断是否仍是可移动的同一张地图。"""
    from modules.control.evidence import NavChanged
    ctx.phase=action
    scope=combat.ReadScope(ctx)
    owner=menu_recovery._scope(ctx)
    # map_page 已认出本活动、当前详情和实际按钮。悬停后还有独立新帧复核，不在这里再读相邻两帧。
    initial=data[1] if data and data[1] is ctx._frame and button and button.text=="快速移动" else None
    deadline=retrying.static_window(ctx)
    for attempt,image in enumerate(retrying.samples(ctx,initial=initial,observe_only=True,deadline=deadline,
                                                   notify_after=0,static=False),1):
        scope.check(ctx)
        if image is None:
            continue
        scope.check(ctx,image)
        began=time.monotonic()
        try:
            if image is initial:
                found=button
            else:
                view=vision.recognized(image)
                found=target(view,action,image,ctx=ctx)
        except vision.TimedOverlay as error:
            clicks.failed(ctx,"read",frame=image,error=error,attempt=attempt)
            continue
        if not found or found.text!="快速移动" or not found.bounds:
            clicks.failed(ctx,"read",frame=image,target_valid=False,attempt=attempt)
            continue
        seen=time.monotonic()
        ctx.check()
        scope.check(ctx)
        if image is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
            clicks.failed(ctx,"motion",frame=image,attempt=attempt)
            continue
        if (owner!=menu_recovery._scope(ctx) or vars(ctx).get("_payment") is not None
                or getattr(ctx.run_record,"pending",None) or vars(ctx).get("ledger") and ctx.ledger.pending()):
            raise RuntimeError("活动地点或未结操作已变化，未发出传送")
        checked=time.monotonic()
        label="沿用同帧地图" if image is initial else "重读原活动地图"
        run_trace.event(ctx,"流程",{"具体阶段":"快速移动 · 地图定位","重定位次数":attempt-1,
            "检查结果":f"{label} · 取图后至本次定位 {(began-ctx.last_frame)*1000:.1f} 毫秒 · 本次定位 {(seen-began)*1000:.1f} 毫秒 · 核窗与送达状态 {(checked-seen)*1000:.1f} 毫秒"})
        prior=vars(ctx).get("_last_click")
        try:
            ctx.click(found.x,found.y)
        except NavChanged as error:
            ctx.check()
            current=vars(ctx).get("_last_click")
            if (current is prior or not clicks.unsent(ctx,current) or current.point!=(found.x,found.y)
                    or ctx.delivered!=scope.sent):
                raise
            if not clicks.reported_unsent_motion(ctx,error):
                clicks.failed(ctx,"motion",frame=image,error=error,first_x=found.x,first_y=found.y)
            ctx.log("快速移动尚未发出，按当前地图重新找按钮")
            continue
        if ctx.delivered!=scope.sent+1:
            raise RuntimeError("活动快速移动送达不明，未重新提交")
        return
    raise menu_recovery.Unreadable("未重新读到活动地点与快速移动，原请求未发送")


def send(ctx,action,button,data,*,return_prompt=False):
    """普通菜单的 False 表示补点未发、首击待观察。靠近前已出现交互时可交回候选帧。"""
    if action in activity_marks.FIXED:
        return _menu_click(ctx,action,button,data[1])
    if action in ("coffee_travel","vine_travel"):
        return _travel_click(ctx,action,button,data)
    actual=target(data[0],action,data[1],ctx=ctx) if action in LABELS else None
    if not button or not actual or not (button.near(actual) if isinstance(button,ActivityTarget) else button.text==actual.text):
        details=_location_details(action,button,actual,data=data,same=False if button and actual else None)
        clicks.failed(ctx,"wrong_view",frame=data[1],**details)
        raise RuntimeError("活动目标不匹配，未输入")
    ctx.phase=action
    if action in WALK_SECONDS or action in ("coffee_open","vine_open"):
        # 只接管走近柜台或牌桌、按 F 这四种动作。收费、领取和菜单点击不进入重试。
        from modules.control import screen_guard
        walk=action in WALK_SECONDS
        options=(action.replace("_walk","_open"),action) if walk else (action,)
        sent=ctx.delivered
        for attempt in range(retrying.MAX_RETRIES+1):
            image=None
            details={}
            pressing=False
            try:
                if attempt:
                    if not retrying.wait_retry(ctx,attempt,deadline=ctx.end,report=False):
                        break
                    ctx.log("停步复核 · 重新读取"+LABELS[action])
                    data=_scan(ctx,observe_only=True)
                    image=data[1] if data else None
                    hits=[(a,b) for a in options if data and (b:=target(data[0],a,image))]
                    if len(hits)>1:
                        clicks.failed(ctx,"wrong_view",frame=image,unique_count=len(hits))
                        raise RuntimeError("活动地标与交互同时出现，未尝试移动")
                    if not hits:
                        details=_location_details(action,button,None,data=data,count=0 if data else None)
                        raise retrying.FrameChanged("活动入口尚未复核")
                    selected,button=hits[0]
                    if selected!=action:
                        # 交互已经可见，不补发 W。原调用者仍须独立核实 F。
                        return data if return_prompt else None
                epoch=ctx.frame_epoch
                if data[1] is not ctx._frame or ctx.focus_epoch!=epoch or ctx.focus_pending.is_set():
                    raise screen_guard.CounterChanged("活动入口画面已换，重新识别")
                # 仅复核本帧唯一活动目标。临按前仍交原看护重新分类，不按旧字心比较背景。
                image=retrying.observe(ctx)
                view=vision.recognized(image) if image is not None else None
                current=target(view,action,image) if view is not None else None
                if walk and return_prompt and view is not None and not current and target(view,options[0],image):
                    # 未按 W 已走入交互范围。核实同一张图无阻挡后，交还调用方作为 F 的第一帧。
                    prompt=_scan(ctx,image)
                    if prompt and ctx.focus_epoch==epoch and ctx.delivered==sent:
                        return prompt
                if not button.near(current):
                    details=_location_details(action,button,current,data=(view,image) if view is not None else None,
                                              same=False if current else None,count=int(bool(current)) if view is not None else None)
                    raise retrying.FrameChanged("活动地标与交互状态变化")
                ctx.check()
                if (ctx.focus_epoch!=epoch or ctx.frame_epoch!=epoch or ctx.focus_pending.is_set()
                        or image is not ctx._frame or ctx.delivered!=sent):
                    raise screen_guard.CounterChanged("活动入口复核失效，未发送")
                # 看护如有不同的临按帧，让公共层使用看护刚登记的现场，不传上一帧覆盖它。
                image=None
                ctx._activity_anchor=(action,current,epoch)
                try:
                    if walk:
                        if action=="coffee_walk" and current.text=="咖啡机菱形标记":
                            ctx.log("柜台没有浮字，已核实室内快捷键和咖啡机标记，向前一步")
                        pressing=True
                        ctx.key("forward",WALK_SECONDS[action])
                    else:
                        pressing=True
                        ctx.key("interact",.065)
                finally:
                    ctx._activity_anchor=None
                if ctx.delivered!=sent+1:
                    clicks.failed(ctx,"receipt",pending=True)
                    raise RuntimeError("活动按键送达次数不符，未再次发送")
                return
            except (retrying.FrameChanged,screen_guard.CounterChanged,vision.TimedOverlay) as error:
                ctx.check()
                if ctx.delivered!=sent:
                    clicks.failed(ctx,"receipt",error=error,pending=True)
                    if not pressing or ctx.delivered!=sent+1:
                        raise
                    return
                clicks.failed(ctx,"motion",frame=image,error=error,attempt=attempt+1,**details)
        raise menu_recovery.Unreadable("活动目标多次变化，未交互")
    if action in ("coffee_back","vine_room_back","vine_lobby_back"):
        from modules.control import screen_guard
        before=ctx.delivered
        for attempt in range(retrying.MAX_RETRIES+1):
            if attempt and not retrying.wait_retry(ctx,attempt,deadline=ctx.end,report=False):
                break
            try:
                if attempt:
                    data=_scan(ctx,observe_only=True)
                    button=target(data[0],action,data[1]) if data else None
                    if not button:
                        clicks.failed(ctx,"read",frame=data[1] if data else None)
                        continue
                # Esc 只认同一空闲列表的完整退出条件，不以浮字在旧位置的边缘图替代。
                # 首次用上面已核的实测帧，重试用本轮 _scan。实际按键仍经屏幕守卫复核。
                fresh=data[1]
                ctx.check()
                if ctx.delivered!=before:
                    raise RuntimeError("活动返回时投递已经变化，未继续")
                if fresh is not ctx._frame or ctx.focus_epoch!=ctx.frame_epoch or ctx.focus_pending.is_set():
                    clicks.failed(ctx,"motion",frame=fresh)
                    continue
                ctx.key("esc",.065)
                if ctx.delivered!=before+1:
                    clicks.failed(ctx,"receipt",pending=True)
                    raise RuntimeError("活动返回键送达次数不符，未重复按键")
                return
            except (retrying.FrameChanged,screen_guard.NavChanged,screen_guard.FrameUnclear,vision.TimedOverlay) as exc:
                clicks.failed(ctx,"motion",attempt=attempt+1,error=exc)
                ctx.check()
                if ctx.delivered!=before:
                    raise
        raise menu_recovery.Unreadable("活动退出按钮多次变化，尚未按下 Esc")
    # 相同语义仍要由当前页的完整条件证明。临按复核使用最新的真实控件，不返回旧字心。
    def same_target(fresh):
        nonlocal button
        view=vision.recognized(fresh)
        current=target(view,action,fresh,ctx=ctx)
        if not current or current.text!=button.text:
            return False
        if action=="coffee_guide":
            titles=("日常营业","特殊小游戏")
            old=data[0].only(titles,(532,147,735,209))
            new=view.only(titles,(532,147,735,209))
            if not old or not new or old.text!=new.text:
                return False
        button=current
        return True
    retrying.require_view(ctx,same_target,"活动页同一入口")
    ctx.check()
    ctx.click(button.x,button.y)


def _entry_scan(ctx,frame=None,*,observe_only=True,settling=False):
    """仅把短遮挡交还当前入口的既有重试额度。真实提示和本人接管直接上抛。"""
    try:
        return _scan(ctx,frame,observe_only=observe_only)
    except vision.TimedOverlay as error:
        clicks.failed(ctx,"read",frame=frame,error=error,is_loading=settling)
        return None


def _activity_menu(ctx,first):
    """已打开时交回这张菜单。仅在确认可以按菜单键时返回 None，其他状态补读或抛错。"""
    from modules.management.orchestration import feedback
    from modules.session.navigation import field, panels
    for attempt in range(retrying.MAX_RETRIES+1):
        if attempt:
            if not retrying.wait_retry(ctx,attempt,deadline=ctx.end,frame=first[1] if first else None):
                break
            first=_entry_scan(ctx)
        if not first:
            continue
        page,frame=first
        page.check_update()
        if page.blocking_notice():
            clicks.failed(ctx,"blocked",frame=frame)
            raise RuntimeError("活动入口仍有弹窗，未操作")
        if field.menu_title(page):
            return first
        if not page.world():
            continue
        if page.has("开启历练"):
            page=panels._gate_shortcuts(page,frame)
        if (page.battle_objective() or page.has("领取奖励","确认","已获得","领取","取消","消耗","放弃")):
            clicks.failed(ctx,"blocked",frame=frame)
            feedback.detail(ctx,"nav_block")
            raise RuntimeError("活动导航遇到战斗或待处理操作，未打开菜单")
        if page.conversation_prompt():
            clicks.failed(ctx,"wrong_view",frame=frame)
            feedback.detail(ctx,"nav_talk")
            if not attempt:
                ctx.log("正在区分任务追踪与实际交谈提示，尚未按菜单键")
            continue
        menu=field.target(page,"menu",frame)
        if not menu:
            clicks.failed(ctx,"read",frame=frame)
            feedback.detail(ctx,"nav_anchor")
            continue
        # 双帧复核有自己的渐进重试。失败后交还原导航纠错，不再嵌套一组同样的等待。
        ready=(panels._gate_switch(ctx,page,frame,menu) if page.has("开启历练")
               else panels.menu_ready(ctx,frame,menu))
        if ready:
            if page.has("交谈","对话"):
                feedback.detail(ctx,"nav_tracker")
                ctx.log("已核实左侧任务追踪文字和探索快捷栏，打开主菜单")
            return None
        clicks.failed(ctx,"motion",frame=frame)
        feedback.detail(ctx,"nav_changed")
        break
    clicks.failed(ctx,"route")
    raise menu_recovery.Unreadable("活动入口多次未读清探索快捷栏或仍有交谈提示，未按菜单键")


def _clear_entry(page):
    """仅允许在原始普通菜单上重新定位，遮挡、确认层和验证页均不发输入。"""
    return not (page.blocking_notice() or page.dialog() or page.has("验证","登录","扫码","密码","授权","更新"))


def _repeat_entry(ctx,action,button,data,gate):
    """返回真仅指实发了一次补点。撤销后回到原观察窗，不能按未达入口退层重走。"""
    from modules.control import screen_guard
    ctx.check()
    if ((ctx.game,ctx.focus_epoch,ctx.task_id,ctx.delivered-1)!=gate.start
            or ctx.focus_pending.is_set() or ctx.frame_epoch!=ctx.focus_epoch or ctx.phase!=action
            or data[1] is not ctx._frame):
        clicks.failed(ctx,"motion",frame=data[1])
        if (gate.used and gate.start[2:]==(ctx.task_id,ctx.delivered-1) and ctx.phase==action
                and ctx.same_read_scope(*gate.start[:2])):
            return False
        raise RuntimeError("补点前原窗口或动作已变，未点击")
    if not gate.used:
        clicks.failed(ctx,"blocked",frame=data[1])
        raise RuntimeError("尚未取得普通翻页补点许可")
    before=ctx.delivered
    prior=vars(ctx).get("_last_click")
    try:
        if send(ctx,action,button,data) is False:
            return False
    except (menu_recovery.Unreadable,screen_guard.NavChanged,retrying.FrameChanged,vision.TimedOverlay) as error:
        clicks.failed(ctx,"motion",error=error)
        ctx.check()
        issued=vars(ctx).get("_last_click")
        if issued is not prior and (not issued or issued.attempted or issued.sent_at or issued.uncertain):
            clicks.failed(ctx,"receipt",error=error,pending=True)
            raise RuntimeError("入口补点是否送达不明，未重新导航") from error
        if (ctx.delivered==before and ctx.phase==action and ctx.task_id==gate.start[2]
                and ctx.same_read_scope(*gate.start[:2])):
            return False
        raise RuntimeError("补点交接状态改变，未重走入口") from error
    if ctx.delivered!=before+1:
        clicks.failed(ctx,"blocked",frame=data[1])
        raise RuntimeError("入口补点没有唯一发送记录，停止导航")
    return True


def _coffee_map(ctx,first):
    """从卡片到工坊地图。此步骤只处理原工坊卡，传送由地图步骤核实。"""
    from modules.control import screen_guard
    deadline=min(ctx.end,time.monotonic()+static_limit())
    misses=0
    body_seen=False
    gate=None
    repeated=False
    checked_repeat=False
    again=0.
    next_scan=0.
    known=False
    ctx.log("正在核实万能事务标题和咖啡工坊")
    while time.monotonic()<deadline:
        ctx.check()
        if first:
            data,first=first,None
        else:
            # 尚无补点资格要核实（或资格已撤销）时，不在下轮扫描前取一张必丢的图。
            if not misses and (gate is None or checked_repeat) and time.monotonic()<next_scan:
                ctx.wait(.06)
                continue
            frame=retrying.observe(ctx) if misses or gate is not None else duel.sample(ctx)
            now=time.monotonic()
            if gate is not None and (frame is None or (ctx.game,ctx.focus_epoch)!=gate.start[:2]):
                checked_repeat=True
            if not misses and now<next_scan:
                ctx.wait(.06)
                continue
            # 先看固定区域。原页消失后只观察地图，不再按旧卡片坐标。
            probe=activity_marks.probe(frame,("coffee_travel","coffee_card"))
            if probe and probe[0]=="coffee_card" and now<again:
                ctx.wait(.09)
                continue
            # 实测点卡后约两秒仍是空白加载图。只要出现地图或原卡就立即读，没有入口特征时不做整页识字。
            if not misses and not probe and (now<next_scan+.35 or gate is not None and now<again+1.05):
                ctx.wait(.08)
                continue
            data=_entry_scan(ctx,frame,settling=now<again) if frame is not None else None
            next_scan=time.monotonic()+.18
        if data and data[0] is None:
            data=_entry_scan(ctx,data[1],settling=time.monotonic()<again)
        if not data:
            if gate is not None:
                checked_repeat=True
            if time.monotonic()<again:
                ctx.wait(.08)
                continue
            misses+=1
            if not wait_read(ctx,misses,deadline=deadline):
                break
            continue
        page,frame=data
        if frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
            continue
        if target(page,"coffee_travel",frame):
            clicks.confirm(ctx,frame=frame)
            ctx.log("已看到工坊地图，核对左右地名、奖励预览和快速移动")
            ctx.phase="coffee_travel"
            # _travel_click 会从这张图起核实双帧，不在卡片步骤重复等同一对地图。
            return data
        card=target(page,"coffee_card",frame)
        if page.blocking_notice() or (card and not _clear_entry(page)):
            clicks.failed(ctx,"blocked",frame=frame)
            raise RuntimeError("活动卡片有未核实的交互，停止导航")
        if not card:
            if gate is not None:
                # 原卡片已消失，即使后续又出现也无法证明从未切页。
                checked_repeat=True
            if time.monotonic()<again:
                ctx.wait(.08)
                continue
            if not known:
                if activity_marks.probe(frame,("coffee_card",)):
                    clicks.failed(ctx,"read",frame=frame,expected="咖啡卡片")
                    missing=[row[-1][0] for row in activity_marks.CARDS[:3]
                             if not page.only(row[-1],activity_marks._box(row))]
                    ctx.log("卡片页待补读 · "+("、".join(missing) or "核对卡名位置和遮挡"))
                else:
                    ctx.log("正在切换，等待地图或原工坊卡，不按旧位置")
                known=True
            if time.monotonic()>=again:
                misses+=1
                if not wait_read(ctx,misses,frame=frame,deadline=deadline):
                    break
            continue
        if time.monotonic()<again:
            continue
        # 从页眉及本卡名称条换算卡内位置，装饰图动画不阻塞进入。
        if not activity_marks.coffee_body(frame):
            body_seen=True
            if gate is not None:
                checked_repeat=True
            misses+=1
            clicks.failed(ctx,"read",frame=frame,attempt=misses,expected="咖啡卡片",
                          title_found=True,marker_found=False,first_x=int(card.x),first_y=int(card.y))
            ctx.log("工坊卡片正在切换，仅补读本页卡名")
            if not wait_read(ctx,misses,deadline=deadline,report=False):
                break
            continue
        if gate is None:
            ctx.log("已确认工坊标题和首卡，按名称条相对位置点击卡片")
            gate=retrying.PageTurn(ctx)
            sent=ctx.delivered
            prior=vars(ctx).get("_last_click")
            try:
                # 取景和临按重定位共用首卡剩余轮次，临按若已耗尽不可从第一轮开始。
                outer=vars(ctx).get("_read_budget")
                budget=outer if outer is not None else [misses]
                ctx._read_budget=budget
                try:
                    send(ctx,"coffee_card",card,data)
                finally:
                    ctx._read_budget=outer
                    misses=max(misses,budget[0])
            except (screen_guard.NavChanged,screen_guard.FrameUnclear,retrying.FrameChanged,
                    vision.TimedOverlay,menu_recovery.Unreadable) as error:
                clicks.failed(ctx,"motion",error=error,expected="咖啡卡片")
                if ctx.delivered==sent:
                    act=vars(ctx).get("_last_click")
                    if act is not prior and not clicks.unsent(ctx,act):
                        clicks.failed(ctx,"receipt",error=error,pending=True)
                        raise RuntimeError("咖啡卡片是否已按下不明，保留现场不重发") from error
                    gate=None
                    misses+=1
                    if not retrying.wait_retry(ctx,misses,deadline=deadline,report=False):
                        break
                    continue
                if ctx.delivered!=sent+1:
                    raise
                checked_repeat=True
            ctx.check()
            if ctx.delivered!=sent+1:
                raise RuntimeError("咖啡卡片点击发送回执不唯一，未补点")
            if (ctx.game,ctx.focus_epoch,ctx.task_id,ctx.delivered-1)==gate.start:
                gate.sent(ctx)
            else:
                # 原点击已经送达，窗位变化只观察地图，不能移交补点许可。
                checked_repeat=True
        else:
            if checked_repeat:
                if not known:
                    clicks.failed(ctx,"same_page",frame=frame,same_page=True,can_repeat=False)
                    ctx.log("仍为卡片页，继续观察，停止点击")
                    known=True
                misses+=1
                if not wait_read(ctx,misses,frame=frame,deadline=deadline,report=False):
                    break
                continue
            checked_repeat=True
            clicks.failed(ctx,"same_page",frame=frame,same_page=True,expected="咖啡卡片")
            fresh=_entry_scan(ctx)
            if not fresh:
                clicks.failed(ctx,"read")
                misses+=1
                if not wait_read(ctx,misses,deadline=deadline,report=False):
                    break
                continue
            current,image=fresh
            if target(current,"coffee_travel",image):
                first=fresh
                continue
            button=target(current,"coffee_card",image)
            if (not button or card.text!=button.text or not _clear_entry(current)
                    or not activity_marks.coffee_body(image)
                    or ctx.frame_epoch!=ctx.focus_epoch or time.monotonic()>=deadline):
                clicks.failed(ctx,"wrong_view",frame=image)
                continue
            # 先读清新图再申请，避免核到地图后还留有一份未消费的补点请求。
            if not gate.allow_repeat(ctx,image):
                clicks.failed(ctx,"same_page",frame=image,same_page=True,can_repeat=False)
                continue
            try:
                if not _repeat_entry(ctx,"coffee_card",button,fresh,gate):
                    continue
            finally:
                clicks.cancel_retry(ctx)
            repeated=True
        # 给切页动画留时间。地图一旦出现直接核实，不固定等满此间隔。
        again=time.monotonic()+1.45
        known=False
        misses=0
        ctx.log("已点击咖啡卡，正在核对是否进入地点地图")
    clicks.failed(ctx,"timeout",expected="活动地图",sent_count=2 if repeated else int(gate is not None))
    if body_seen and gate is None:
        raise RuntimeError("已在活动列表，但未能确认咖啡首卡可点击区域，未退层或重发")
    if repeated:
        raise RuntimeError("两次已核实的咖啡卡点击后仍未确认地点，未传送")
    if gate is not None:
        raise RuntimeError("咖啡卡片已发，未核实地点地图，未退回重新点击")
    raise menu_recovery.Unreadable("未确认咖啡卡或活动地图，未传送")


def map_page(ctx,kind,*,initial=None,skip_at_hub=None):
    """从空闲城市、主菜单、城中动向、万能事务或同名地图打开目标活动，停在快速移动前。"""
    from modules.session.navigation import field
    from modules.control.evidence import NavChanged
    if kind not in ("coffee","vine"):
        raise ValueError("活动地点不在可导航的范围内")
    steps=("activity_hub","affairs",kind+"_card",kind+"_travel")
    first=initial if initial is not None else _entry_scan(ctx,observe_only=False)
    awaiting=False
    # 有文字的过场也可能缺少入口。与空帧共用原五轮，不为重定位重开导航或按第二次 Esc。
    for attempt in range(retrying.MAX_RETRIES+1):
        ctx.check()
        if attempt:
            if not retrying.wait_retry(ctx,attempt,deadline=ctx.end,report=False):
                raise menu_recovery.Unreadable("活动起点补读已达时限或次数，未操作")
            first=_entry_scan(ctx)
        if (not first or first[1] is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch
                or ctx.focus_pending.is_set()):
            clicks.failed(ctx,"read" if not first else "motion",frame=first[1] if first else None)
            continue
        page,frame=first
        if not _clear_entry(page.safe()):
            clicks.failed(ctx,"blocked",frame=frame)
            raise RuntimeError("活动起点仍有其他提示，未操作")
        if page.world():
            first=_activity_menu(ctx,first)
            if first is None:
                ctx.phase="menu"
                scope=combat.ReadScope(ctx)
                try:
                    ctx.key("esc",.06)
                except NavChanged as error:
                    clicks.failed(ctx,"motion",error=error)
                    ctx.check()
                    if ctx.delivered==scope.sent and not ctx._committing and not ctx._watch.held.active:
                        scope.check(ctx)
                        continue
                    if ctx.delivered!=scope.sent+1 or ctx._committing or ctx._watch.held.active:
                        raise
                if ctx.delivered!=scope.sent+1:
                    clicks.failed(ctx,"receipt",pending=True)
                    raise RuntimeError("活动菜单键未核实唯一送达，未再次按键")
                awaiting=True
            index=0
            break
        hub=target(page,"activity_hub",frame)
        if not hub and (field.menu_title(page) or activity_marks.probe(frame,("activity_hub",))):
            # 历练返回可能只有待办一角，仍在主菜单等完整入口。
            first=None
            index=0
            break
        valid=([0] if hub else [])+[i for i,a in enumerate(steps[1:],1) if target(page,a,frame)]
        if len(valid)>1:
            clicks.failed(ctx,"wrong_view",frame=frame,unique_count=len(valid))
            raise RuntimeError("活动起点同时出现多层入口，未操作")
        if valid:
            index=valid[0]
            break
        if (page.only(("城中动向",),(80,32,220,102))
                and not page.has("是否","消耗","放弃","开始","领取","确认","取消","关闭")
                and activity_marks.affairs_bar(frame)):
            first=None
            index=steps.index("affairs")
            break
        if activity_marks.probe(frame,(kind+"_card",)):
            # 这里只定位当前层，实际按下只看本次活动标题和原卡控件。
            first=None
            index=steps.index(kind+"_card")
            break
        clicks.failed(ctx,"read",frame=frame,attempt=attempt+1)
    else:
        raise menu_recovery.Unreadable("未确认活动起点，未操作")
    previous=None
    for step in steps[index:]:
        if previous is None:
            ctx.phase=step
        try:
            action,button,data=wait(ctx,(step,),initial=first,previous=previous)
        except menu_recovery.Unreadable as error:
            if not awaiting:
                raise
            # 已请求翻页，原页补点只由 wait 使用 PageTurn 裁定，不能交 route 再走一遍。
            clicks.failed(ctx,"read",error=error,pending=True)
            raise RuntimeError("活动入口已经发送，下一页尚未核实，未重复点击") from error
        ctx.phase=step
        # 仅日常清行程使用本次入口图提前结束，手选关卡、预览、红藤不依赖行程。
        if (step=="affairs" and kind=="coffee" and skip_at_hub is not None
                and skip_at_hub(data[1])):
            return None
        if step=="coffee_card":
            before=ctx.delivered
            try:
                return _coffee_map(ctx,data)
            except menu_recovery.Unreadable as error:
                # 地图过场的规则页判定也会要求退层。发过首卡后只保留该次结果，不重新进卡。
                if ctx.delivered==before:
                    raise
                clicks.failed(ctx,"read",error=error,pending=True)
                raise RuntimeError("首卡已发送，未核清地图，未重开入口") from error
        if step==steps[-1]:
            return data
        gate=retrying.PageTurn(ctx)
        send(ctx,action,button,data)
        gate.sent(ctx)
        awaiting=True
        # 原窗平移后可从新图继续核对下一层，不能继承平移前的补点资格。
        previous=(gate,action) if (ctx.game,ctx.focus_epoch)==gate.start[:2] else None
        first=None
    raise RuntimeError("未找到目标活动地图")
