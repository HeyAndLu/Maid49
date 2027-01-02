"""国服历练卡片。仅接受一张已脱敏的标准 BGR 画面及其文字页，绝不发送输入。"""

import cv2
import numpy as np

from modules.control.vision import position, vision
from modules.dungeon import locating


# 国服 1080p 实测的三列顺序。末张腐化实验在第三行，打开分类时下半张会被视口裁掉。
DAILY = ("实战锻炼", "动机分析", "资金筹集")
POTENTIAL = ("燃烧实验", "凝结实验", "电激实验", "重力实验", "辐射实验", "纯化实验", "腐化实验")
NAMES = DAILY + POTENTIAL
# 国服手法积累按实机画面从左到右、从上到下排列。保留英雄原专用入口和材料下拉框的旧顺序。
METHODS = ("英雄的道路", "护卫的刚韧", "凶手的执意", "亡者的谕示", "救星的援手", "证人的裁决")
NAVIGABLE = NAMES + METHODS[1:]
# 周本只共享看图和免费传送。独立保留名称集合，不能混入普通材料、日常计划或连刷名单。
CASES = ("永恒与瞬息", "告别与焚毁")
DESTINATIONS = NAVIGABLE + CASES

# 只登记关名与普通导航词，供 scan 在同帧可疑小字框内复读。词表不赋予输入权限。
vision.ocr_review.register_terms((*NAMES,*METHODS,*CASES,"手法钻研材料-英雄","阅历提升材料",
                                  "快速移动","前往","追踪","开启历练","进入历练","退出历练"))

# 实测左栏标题下方约 27 像素为单行说明。仅“盎”有在不同活动页上被读成“益”的已知误识别。
_HINTS = {"日常筹备": ("常用材料与盎司", "常用材料与益司"),
          "潜质探索": ("潜质突破材料",), "行装整顿": ("行装",), "手法积累": ("手法钻研材料",),
          "重案回顾": ("手法钻研核心材料",)}


def tab_for(name):
    """按完整材料名返回分类名。其他关卡由各自的导航入口负责。"""
    if name in DAILY:
        return "日常筹备"
    if name in POTENTIAL:
        return "潜质探索"
    if name in METHODS:
        return "手法积累"
    if name in CASES:
        return "重案回顾"
    return None


# 保留任务内部的原始关卡名。界面把同类选项排在一起，一眼能区分日常筹备与潜质探索。
OPTIONS = tuple(f"{tab_for(name)} · {name}" for name in NAMES)


def first_row(page,names,centers):
    """三列首行的页面判据。首卡必须完整，另有至少一个正确旁列。重名、错列或不同组标题均拒绝。"""
    if len(names)!=3 or len(centers)!=3:
        return False
    anchors=[t for t in page.labels if t.text==names[0]
             and position.inside(t.x,t.y,(centers[0]-48,300,centers[0]+48,349))]
    if len(anchors)!=1 or not locating.ordinary(anchors[0]):
        return False
    first=anchors[0]
    # 先选首行，再去掉上下排。同列行距约 207，跨过中线不属于首行。
    seen=set()
    found=set()
    for item in page.labels:
        if item.text not in (*NAMES,*METHODS):
            continue
        # 首行每个完整名称只出现一次，分别在自己的区域重定位。其他组才需用相邻行中线排除。
        if item.text not in names:
            if abs(item.y-first.y)<103:
                return False
            continue
        if item.text in seen:
            return False
        seen.add(item.text)
        index=names.index(item.text)
        if not position.inside(item.x,item.y,(centers[index]-48,300,centers[index]+48,349)):
            return False
        if locating.ordinary(item):
            found.add(item.text)
    return names[0] in found and len(found)>=2



def _training(frame, page):
    """要求当前确为历练分类页。对话或资源提示、遮挡、错页都不产生点击目标。"""
    if (not isinstance(frame, np.ndarray) or frame.dtype != np.uint8
            or frame.shape != (1080, 1920, 3) or not isinstance(page, vision.Page)):
        return False
    page.safe()
    if page.has("确认", "取消", "领取奖励", "放弃奖励", "进入历练", "重新挑战",
                "点击空白区域关闭", "开启对话", "暂停中", "请登录"):
        return False
    return bool(page.only(("待办事项",), (65, 20, 245, 65))
                and page.only(("历练",), (65, 66, 245, 125)))


def section_word(label):
    """按五类左栏标题统一辨字，保留原始文本供落点复核。"""
    return vision.tab_word(label,tuple(_HINTS))


def other_section(label,expected):
    """同一标志下读到另一类别时拒绝，不能把低分的完整冲突当成缺字。"""
    actual=label.text if label.text in _HINTS else section_word(label)
    return bool(actual and actual!=expected)


def section_title(page,section,box):
    """在原列内区分五种分类。只允许同一位置有唯一分类，真实关名和前往按钮另行核对。"""
    labels=[(t,section_word(t)) for t in page.labels if position.inside(t.x,t.y,box)]
    found=[t for t,name in labels if name==section]
    if len(found)!=1 or any(abs(other.y-found[0].y)<22 and other_section(other,section) for other,_ in labels):
        return None
    t=found[0]
    return vision.Label(section,t.x,t.y,t.confidence,bounds=t.bounds,sample=t.sample)


def category(frame, page, section):
    """传入同一帧的图像和文字页、左栏完整分类名，返回对应的真实标题位置或 None。"""
    if section not in _HINTS or not _training(frame, page):
        return None
    # 新左栏包含培养目标，重案回顾在未滚动时中心约为 813。只读列表可见范围内的完整分类名。
    box=(287,340,415,830)
    found=section_title(page,section,box)
    if locating.measured(found):
        return found
    if any(section_word(t)==section and position.inside(t.x,t.y,box) and t.bounds for t in page.labels):
        return None
    actual=vision.local_label(frame,(section,),box,heading=section in vision.PAGE_WORDS)
    if not actual or any(other_section(t,section) and abs(t.y-actual.y)<22
                         and position.inside(t.x,t.y,box) for t in page.labels):
        return None
    return vision.Label(section,actual.x,actual.y,actual.confidence,bounds=actual.bounds)


def category_button(title):
    """左栏同名分类的可点击内区。保留实测中心，分类未稳定时也不把搜索容差加进点击区。"""
    if (not locating.measured(title) or title.sample is not None or title.text not in _HINTS):
        return title
    # 1080p 的左栏每张卡约 264×78，行距约 97。标题中心距顶约 27，
    # 副标题约在其下 27。仅使用两行所在的卡片内部，不碰上下分隔带或右边的「前往」。
    left,top,right,bottom=title.bounds
    bounds=(max(1,left-32),max(1,min(top,title.y-21)),
            min(position.WIDTH-1,right+32),min(position.HEIGHT-1,max(bottom,title.y+44)))
    return vision.Label(title.text,title.x,title.y,title.confidence,bounds=bounds)


def _active(frame,title):
    """同一实测标题行左侧的选中色带。中心和外带不一致属于切换动画，不得当成未选中。"""
    if not locating.measured(title):
        return None
    # 实测标题中心 x=352，色带 x=270..296，中心约在标题下方 19px。
    # 用同行实测左沿和字高确定留白，整块 26×38 和内芯 18×22 均须变蓝。
    l,t,r,b=title.bounds
    jitter=max(6,(b-t)//2)
    x0=max(283-position.RADIUS,min(title.x-69,l-26)-jitter)
    x1=min(283+position.RADIUS,l-13,max(title.x-69,l-26)+jitter)
    y0=max(19,title.y+19-jitter)
    y1=min(frame.shape[0]-19,title.y+19+jitter)
    if x0>x1 or y0>y1:
        return None
    band=frame[y0-19:y1+19,x0-13:x1+13].astype(np.float32)
    diff=band[:,:,0]-band[:,:,2]
    # 只在当前分类的色带里找完整窗口，其他分类的高亮不得跨行补证。
    means=cv2.boxFilter(diff,-1,(26,38))[19:20+y1-y0,13:14+x1-x0]
    y,x=np.unravel_index(means.argmax(),means.shape)
    full=float(means[y,x])
    middle=float(np.median(diff[y+8:y+30,x+4:x+22]))
    if full>=55 and middle>=55:
        return True
    if max(full,middle)<=45:
        return False
    return None


def scroll_ready(base,page,fresh):
    """第三行翻页只跟踪左栏和历练标题。滚动中的卡片不参与判断，也不授权点击。"""
    if page is not None:
        tab=category(base,page,"潜质探索")
        heading=page.only(("历练",),(65,66,245,125))
        if (tab and locating.measured(heading) and _active(base,tab) is True
                and _active(fresh,tab) is True and vision.same_feature(base,fresh,tab.bounds)
                and vision.same_feature(base,fresh,heading.bounds)):
            return True
    # 标题平移或动画改变时，按公共容差只找不随右栏滚动的部分。
    left=vision.sections(fresh,(position.expand((66,17,260,125)),position.expand((255,300,492,856)))).safe()
    tab=category(fresh,left,"潜质探索")
    return bool(not left.blocking_notice() and tab and _active(fresh,tab) is True)


def list_page(frame,name):
    """按三列或周本竖卡的总区域扩展，避免按列切断横滑文字。标题和前往须在同张卡上。"""
    zone=(531,292,1095,862) if name in CASES else (741,272,1715,825)
    return vision.sections(frame,(position.expand((66,17,260,125)),position.expand((255,300,492,856)),
                                  vision.text_area(zone))).safe()


def retarget(frame,page,name,old):
    """复认原分类或原卡。未生效的同一操作补点时从当前帧返回实际控件。"""
    if not old or name not in DESTINATIONS or not page or page.blocking_notice():
        return None
    section=tab_for(name)
    if old.text=="前往":
        current=card(frame,page,name)
        return current if locating.measured(current) and current.text==old.text else None
    current=category(frame,page,section)
    # 左栏说明文字约低 27 像素，按本帧标题行排除相邻分类。
    if (locating.measured(current) and current.text==old.text==section and _active(frame,current) is False
            and not any(position.inside(t.x,t.y,(269,283,458,830)) and abs(t.y-current.y)<=22
                        and other_section(t,section) for t in page.labels)):
        return current
    return None


def original_target(frame,page,name,old):
    """原点仍在同一分类按钮内即可。单张关卡的前往仍按原列、关名和实际按钮判定。"""
    current=retarget(frame,page,name,old)
    return bool(current and locating.contains(category_button(current),(old.x,old.y)))


def same_choice(frame,choice,point):
    """临按仍须对应原动作点。再次识别本张图，不能凭旧按钮的几何位置授权。"""
    if not choice:
        return False
    name,old=choice
    return bool(old and point==(old.x,old.y) and name in DESTINATIONS
                and original_target(frame,list_page(frame,name),name,old))


def card(frame,page,name):
    """按唯一卡名、同栏状态和本帧实际按钮确认前往。投影坐标只用作搜索提示。"""
    section=tab_for(name)
    tab=category(frame,page,section) if section else None
    if not tab or _active(frame,tab) is not True:
        return None
    return _active_card(frame,page,name,section)


def _active_card(frame,page,name,section):
    """只接同帧已确认的分类和高亮。重试、看护从 card 重新取证。"""
    if name not in DESTINATIONS or section!=tab_for(name):
        return None
    if name in CASES:
        offset=283*CASES.index(name)
        box=(574+offset,307,656+offset,344)
        center=(675+offset,835)
        group=CASES
    elif name in METHODS:
        row,col=divmod(METHODS.index(name),3)
        x,y=(838,1218,1596)[col],(325,532)[row]
        box=(x-44,y-24,x+44,y+24)
        center=((872,1251,1630)[col],y+135)
        group=METHODS
    else:
        group=DAILY if section=="日常筹备" else POTENTIAL
        x=(850,1228,1608)[group.index(name)%3]
        box=(x-48,270,x+48,825)
        center=None
    owners=[t for t in page.labels if t.text in (*NAMES,*METHODS,*CASES)]
    if sum(t.text==name for t in owners)>1 or any(t.text not in group for t in owners):
        return None
    title=locating.page_label(page,(name,),box,frame=frame)
    if not title:
        return None
    base=None
    if center is None:
        center=(title.x+22,title.y+135)
        # 标题已移动过，按钮的独立复核仍须回到原列区域，不能把两份偏移相加。
        base=(x-32,405,x+76,825)
    button=locating.forward(frame,page,title,center,owners=owners,base=base,grid=name not in CASES)
    if not button:
        return None
    if name in CASES:
        dx,dy=title.x-(615+offset),title.y-325
        price_box=position.shift((755+offset,305,797+offset,340),dx,dy)
        if locating.price(frame,price_box,reference=(755+offset,305,797+offset,340),card_icon=True,
                belongs=lambda item:title.x<item.x and abs(item.y-title.y)<100 and item.x<title.x+282)!="60":
            return None
    elif name in METHODS:
        # 手法卡原价签在实际按钮左侧，必须仍为两位 30。
        px,py=button.x,button.y
        bx,by=center
        if locating.price(frame,(px-113,py-14,px-82,py+17),
                          reference=(bx-113,by-14,bx-82,by+17),light_card=True,
                          belongs=lambda item:px-190<item.x<px and item.y>title.y
                          and max(item.bounds[1],button.bounds[1])<min(item.bounds[3],button.bounds[3]))!="30":
            return None
    return button
