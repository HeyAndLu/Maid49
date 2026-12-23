"""国服历练卡片。仅接受一张已脱敏的标准 BGR 画面及其文字页，绝不发送输入。"""

import numpy as np

import vision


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


def _training(frame, page):
    """要求当前确为历练分类页。对话或资源提示、遮挡、错页都不产生点击目标。"""
    if (not isinstance(frame, np.ndarray) or frame.dtype != np.uint8
            or frame.shape != (1080, 1920, 3) or not isinstance(page, vision.Page)):
        return False
    try:
        page.safe()
    except RuntimeError:
        return False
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
    left,top,right,bottom=box
    labels=[(t,section_word(t)) for t in page.labels
            if left<=t.x<=right and top<=t.y<=bottom]
    found=[t for t,name in labels if name==section]
    if len(found)!=1 or any(abs(other.y-found[0].y)<22 and other_section(other,section) for other,_ in labels):
        return None
    t=found[0]
    return vision.Label(section,t.x,t.y,t.confidence)


def category(frame, page, section):
    """传入同一帧的图像和文字页、左栏完整分类名，返回对应的真实标题位置或 None。"""
    if section not in _HINTS or not _training(frame, page):
        return None
    # 新左栏包含培养目标，重案回顾在未滚动时中心约为 813。只读列表可见范围内的完整分类名。
    return section_title(page,section,(287,340,415,830))


def _active(frame, title):
    """在左栏分类标题同一行的图标外侧取样，返回该行是否已经高亮。"""
    # 1080p 样本中左栏蓝红通道差均值选中约 86，未选中约 30。取两者之间的 55 作为分界。
    band = frame[title.y:title.y+38, 270:296].astype(np.int16)
    return np.mean(band[:, :, 0] - band[:, :, 2]) >= 55


def list_page(frame,name):
    """用本关真实列读取分类、卡名和按钮。周本在竖卡底部，其余三列包括滚动后的第二排。"""
    zones=(((531,292,1095,380),(540,803,1094,862)) if name in CASES else
           ((741,272,949,825),(1119,272,1345,715),(1498,272,1715,715)))
    return vision.sections(frame,((66,17,260,125),(255,300,492,856),*zones)).safe()


def same_choice(frame,choice,point):
    """临按时按原任务名、栏目和前往位置复核。仅返回布尔值，不凭上一帧的按钮轮廓授权。"""
    if not choice:
        return False
    name,old=choice
    if point!=(old.x,old.y) or name not in DESTINATIONS:
        return False
    page=list_page(frame,name)
    if old.text=="前往":
        return old.near(card(frame,page,name))
    tab=category(frame,page,tab_for(name))
    return old.near(tab) and not _active(frame,tab)


def card(frame, page, name):
    """用已选分类和完整卡名定位前往，截断或存在歧义的卡片返回空值。"""
    section = tab_for(name)
    tab = category(frame, page, section) if section else None
    if tab is None or not _active(frame, tab):
        return None
    if name in METHODS:
        return _method(frame,page,name)
    if name in CASES:
        return _case(frame,page,name)
    # 三列标题中心横坐标固定，纵坐标随滚动改变。腐化实验首屏 y=740，滚到底后 y=638。
    group = DAILY if section == "日常筹备" else POTENTIAL
    column = (850, 1228, 1608)[group.index(name) % 3]
    titles = [t for t in page.labels if t.text == name and 540 <= t.x <= 1690 and 270 <= t.y <= 825]
    if len(titles) != 1:
        return None
    x, y = titles[0].x, titles[0].y
    # 825 是列表下沿，155 是最下方价格裁剪边界。哪怕下方其他面板恰好有前往，也不跨界借用。
    if abs(x - column) > 30 or y + 155 > 825:
        return None
    # 前往中心相对标题约为 (+22,+135)。整页若已有其他按钮或出现重名，不允许通过复读覆盖歧义。
    bx, by = x + 22, y + 135
    # 偏移量只定位读字框。原处出现其他按钮即否决，漏字时复用手法卡同尺寸的两组局部裁切。
    actual=[t for t in page.labels if abs(t.x-bx)<=32 and abs(t.y-by)<=22]
    if actual:
        if len(actual)!=1 or actual[0].text!="前往":
            return None
        if actual[0].confidence>=.65:
            return actual[0]
    words=vision.words_at(frame,(bx-25,by-16,bx+25,by+18),(bx-30,by-19,bx+30,by+20))
    if all(text=="前往" and .60<score<=1 for text,score in words):
        return vision.Label("前往",bx,by,min(score for _,score in words))
    return None


def _method(frame,page,name):
    """核实所选手法卡的完整名称、位置、单价与前往按钮，返回目标标签或空值。"""
    # 1920×1080 客户区实测共两行三列，按钮位于每张卡的右下角，下一张的价格不能借用。
    row,col=divmod(METHODS.index(name),3)
    x,y=(838,1218,1596)[col],(325,532)[row]
    if (not page.only((name,),(x-34,y-18,x+34,y+18))
            or sum(t.text==name for t in page.labels)!=1):
        return None
    bx,by=(872,1251,1630)[col],y+135
    # 普通历练同价。整页读到的标题和局部复读的价签、动作必须来自同一帧。
    # 精力不足时首列红色 30 的左侧会贴住图标。实测向内收两侧后六张卡都能独立读清，不降低置信阈值。
    price,button=vision.words_at(frame,(bx-113,by-14,bx-82,by+17),(bx-25,by-16,bx+25,by+18))
    if price[0]!="30" or price[1]<.60 or button[0]!="前往" or button[1]<.60:
        return None
    return vision.Label("前往",bx,by,float(button[1]))


def _case(frame,page,name):
    """检查同一张周本竖卡的关名、60 点价签和底部前往，返回按钮或空值。"""
    # 国服 1080p 当前两张竖卡宽 264 像素，中心间距约 283。防止另一张同价卡替代目标。
    offset=283*CASES.index(name)
    title=page.only((name,),(574+offset,307,656+offset,344))
    button=page.only(("前往",),(635+offset,814,715+offset,856))
    if not title or not button or sum(t.text==name for t in page.labels)!=1:
        return None
    price,=vision.words_at(frame,(755+offset,305,797+offset,340))
    return button if price[0]=="60" and price[1]>=.60 else None
