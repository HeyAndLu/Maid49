"""历练页面导航。原地重新定位目标，传送只有仍在同一可用地图时才可补点。"""
from dataclasses import dataclass
from contextvars import ContextVar
from contextlib import contextmanager
from modules.recovery import clicks, incidents, retrying
import time
import re

import weakref
from threading import local

import numpy as np

from modules.control.vision import position, vision
from modules.combat import combat, duel
from modules.management.energy import energy
from modules.session.navigation import activity_marks, affairs, field
from modules.dungeon.repeat import supplies
from modules.dungeon import tiers
from modules.recovery import menu_recovery


# 用标准 1080p 客户区的实测文字外框。每行是左、上、右、下、完整目标文字。
TODO = (98,26,204,63,"待办事项")
TRAIN = (103,64,173,101,"历练")
# 线索板与城中动向共用相同菜单页。缩去图标下方的阴影后，两张实图均从约 0.64 提升至 0.73。
AGENDA = ((500,464,615,502,"待办事项"),(390,579,511,618,"城中动向"),
          (720,579,836,618,"阶段计划"),(1529,586,1627,614,"线索板"))
HERO = "英雄的道路"
BOOK = "实战锻炼"
# 只向用户展示阶段名和本次等待耗时，便于区分加载、漏识别和动作延迟。
STAGES={"agenda":"打开待办","settings":"打开设置","battle":"战斗设置","back":"返回主菜单",
        "training":"切到历练","hero_list":"手法积累","hero_card":"英雄的道路","supplies":"日常筹备",
        "gear_list":"行装整顿"}
# 简化模式只在菜单闭合后识别。其余开关不由此模块改变。
BATTLE = ((91,61,178,101,"战斗"),(62,524,180,568,"操作模式"),
          (61,619,180,665,"辅助化解"),(61,720,180,765,"进攻辅助"))
PANELS = {
    "agenda": (AGENDA,(558,482)),
    "settings": (AGENDA,(1559,327)),
    "training": ((TODO,(103,63,232,103,"城中漫游"),(655,218,727,259,"历练")),(691,239)),
    "hero_list": ((TODO,TRAIN,(287,596,426,637,"手法积累"),(277,632,465,662,"手法钻研材料")),(352,619)),
    "gear_list": ((TODO,TRAIN,(287,600,420,639,"行装整顿"),(290,632,363,665,"行装")),(352,620)),
    "supplies": ((TODO,TRAIN,(288,402,424,440,"日常筹备"),(275,436,480,471,"常用材料与盎司")),(352,419)),
    "hero_card": (((770,303,898,342,HERO),(747,337,903,373,"手法钻研材料-英雄"),
                   (838,440,909,482,"前往"),(757,446,794,478,"30"),
                   (276,599,418,637,"手法积累"),(277,632,465,662,"手法钻研材料"),TODO),(872,460)),
    "battle": (((97,61,174,105,"图像"),(62,252,214,299,"图像质量"),
                (62,349,214,396,"显示模式"),(62,444,202,496,"分辨率")),(1224,64)),
    "back": (BATTLE+((1550,519,1710,570,"简化模式"),),(1632,546)),
}


# 地图右侧预览和选阶页标题的中心来自一阶样本。数值标签由原有费用与余额判定单独复核。
# 操作模式仅在默认滚动位置使用局部读数，其他位置回退到按行寻找当前值。
BOXES={
    "agenda":tuple(row[:4] for row in AGENDA),
    # 日常筹备实测三个标题在 x≈850、1230、1610。前往只取实战锻炼卡，余额保留两种独立裁切。
    "materials":(TODO[:4],TRAIN[:4],(792,302,902,344),(1170,302,1282,344),(1550,302,1662,344),
                 (742,337,905,375),(834,441,910,481),energy.BALANCE_BOX,(1563,42,1670,84)),
    "map": ((1410,39,1587,87),(1360,750,1536,796),(1514,901,1738,947),(1550,967,1704,1013)),
    "entry": ((98,41,258,87),(1440,97,1664,147),(1425,303,1571,349),
              (1421,763,1593,809),(1606,968,1734,1011)),
    "mode": tuple(row[:4] for row in PANELS["back"][0]),
}

# 每项都是 1080p 客户区预期标签的实测范围。主菜单和沙漏文字会浮动，
# 第二条识别路径只在这些小块里找字，避免每次把背景、场景和说明全部送进检测器。
# 与 gear.list_page 的左列一致。真实分类仍由 field.target 按同一列和同行冲突裁决。
_CATEGORY=(207,258,519,842)
ZONES={
    "agenda": ((396,394,714,559),(306,520,598,672),(627,520,930,672),(1475,546,1670,638)),
    "battle": ((50,27,240,132),(30,229,292,515)),
    "mode": ((58,20,258,122),(32,334,310,808),(1450,330,1820,783)),
    "training": ((57,17,244,122),(273,178,804,298)),
    "gear_list": ((12,0,301,149),_CATEGORY),
    # 行装卡使用水平滚动列表，标题与底部按钮逐帧重新配对，不能固定使用第 n 列。
    "gear_cards": ((12,0,301,149),_CATEGORY,(460,274,1756,374),(539,790,1677,889)),
    "hero_list": ((58,16,260,136),_CATEGORY),
    "hero_card": ((58,16,260,136),_CATEGORY,(717,278,967,394),
                  (1100,285,1325,380),(1470,285,1702,380),(735,408,940,504),(1520,24,1745,103)),
    "supplies": ((58,16,260,136),_CATEGORY),
    "map": ((1355,13,1636,124),(1320,700,1610,834),(1455,876,1816,1045)),
    "hourglass": ((313,35,1608,196),(510,175,1354,462),(974,473,1542,702)),
}
ZONES["settings"]=ZONES["agenda"]
# 城市地产返回后常停在城中动向棋盘。三个标题不在主菜单四格里，单独扩展此路径的区域。
ZONES["estate_hub"]=((72,18,242,111),(356,522,628,651),(740,330,1224,477),
                     (652,487,1268,779),ZONES["agenda"][0],ZONES["agenda"][3])

# 这些框用于固定框未读到或界面滚动时的局部搜索，不包括角色、地图背景和奖励展示区。
ZONES["entry"]=((65,20,344,102),(1370,54,1860,161),(1380,230,1730,478),
                (1360,699,1780,835),(1420,923,1870,1039))
ZONES["materials"]=((62,17,254,122),_CATEGORY,(716,275,1710,397),
                    (717,422,958,510),(1490,18,1740,110))
ZONES["map"]=((1350,15,1706,130),(1339,719,1582,818),(1360,870,1862,1052))
# 操作模式可在滚动后的整列出现。与战斗模块同一纵向范围，左栏只取真实设置项所在列。
ZONES["mode"]=((57,19,260,127),(36,combat.LEFT[1],336,combat.LEFT[3]),combat.RIGHT)
ZONES["back"]=ZONES["mode"]


def _gate_scene(frame,world):
    """同一幅场景同时定位两类沙漏和完整交互列。新位置交给各关卡的分类与唯一提示判定。"""
    from modules.dungeon.repeat import beacon
    from modules.dungeon import hero
    if not world or not world.safe().world() or world.indoors():
        return None
    # 同一个沙漏名称和分类会同时跨过两块扩展区的边界。合并后一次检测，避免将截断的
    # “戈锻炼”“常筹备”当成另一项交互。保留全部原覆盖范围和对话、奖励、键帽检查。
    areas=((313,35,1608,705),)
    page=_gate_shortcuts(_sections(frame,areas,world).safe(),frame)
    if page.conversation_prompt() or page.has("领取","是否","确认","取消","挑战中","击败所有敌人"):
        return page
    if hero.opening_prompt(page):
        return page
    # 已见 F 但未读清名称，绝不把它当作需要继续前进的沙漏。
    if beacon._key_visible(frame):
        return vision.Page(())
    return page


def _book_icon(frame,label):
    """4m 上方的白色双书页、两段下沿、深色书缝与阴影必须同时命中同一图案。"""
    import cv2
    l,t,r,b=position.expand((821,210,847,226))
    tile=frame[t:b,l:r]
    masks=(tile.min(2)>175,tile.max(2)<118,tile.max(2)<132)
    integrals=[cv2.integral(mask.astype(np.uint8)) for mask in masks]
    # 各个模板内的小块均使用同一个位移。积分图一次枚举实际可见的二维位置，包含边界与对角。
    height,width=tile.shape[:2]
    rows,cols=height-16+1,width-26+1
    good=np.ones((rows,cols),dtype=bool)
    for n,x,y,w,h,minimum in ((0,4,0,7,6,.65),(0,16,0,7,6,.65),(0,0,13,10,3,.65),
                               (0,16,13,10,3,.65),(1,12,1,3,5,.64),(2,3,7,6,1,.60)):
        sums=integrals[n]
        def at(a,b):
            return sums[b:b+rows,a:a+cols]
        good&=(at(x+w,y+h)-at(x,y+h)-at(x+w,y)+at(x,y))>=minimum*w*h
    ys,xs=np.where(good)
    # 四米文字与书页同列。比较实际宽高和投影，字心挪到图标边缘时仍须有足够重叠。
    left,top,right,bottom=label.bounds
    overlap=np.minimum(right,xs+l+26)-np.maximum(left,xs+l)
    keep=((2*overlap>=min(26,right-left)) & (ys+t+16<=label.y)
          & (top-ys-t-16<=max(2*16,2*(bottom-top))))
    # 相邻检测峰至少覆盖同一书形的一半。另一枚独立图标不可择近。
    return bool(keep.any() and 2*np.ptp(xs[keep])<26 and 2*np.ptp(ys[keep])<16)


def distance_book(frame,world):
    """只允许同帧完整书形和唯一实测距离用于原材料传送后的单次前进。"""
    from modules.dungeon.repeat import beacon
    if not world or not world.world() or beacon._key_visible(frame):
        return None
    label=activity_marks.plain_label(None,("4m",),(795,209,880,284),frame=frame)
    if not label or not _book_icon(frame,label):
        return None
    # 从完整米数字框向外留边，避免固定宽度截掉十位，把 14m 读成 4m。
    l,t,r,b=label.bounds
    pad=max(2,(b-t)//6)
    boxes=tuple((max(0,l-d),max(0,t-d),min(1920,r+d),min(1080,b+d)) for d in (pad,pad*2))
    rows=vision.words_at(frame,*boxes,pattern=r"[0-9]+m",minimum=activity_marks.READ_MIN)
    if len(rows)!=2 or any(word!="4m" or not vision.PAGE_SCORE<score<=1 for word,score in rows):
        return None
    return vision.Page((*world.labels,label)).safe()


def tracked(page):
    """从已读页面找正前方唯一的四米提示，任何已有交互、费用和不同关卡文字都拒绝。"""
    if (not page or not page.safe().world() or page.conversation_prompt()
            or page.has("确认","取消","放弃","领取","开启历练",
                "挑战中","击败所有敌人",HERO,BOOK)
            or any(position.inside(t.x,t.y,(1000,475,1540,705)) and t.text!="4m" for t in page.labels)):
        return None
    return activity_marks.plain_label(page,("4m",),(795,209,880,284))


def _search_areas(boxes):
    """按本轮容差扩区。相邻且高度相似的矩形合并，避免重复检测同一行。"""
    result=[]
    for box in boxes:
        l,t,r,b=position.expand(box)
        for i,(x,y,u,v) in enumerate(result):
            if min(u,r)>=max(x,l) and 2*(min(b,v)-max(t,y))>=max(v-y,b-t):
                result[i]=(min(x,l),min(y,t),max(r,u),max(b,v))
                break
        else:
            result.append((l,t,r,b))
    return tuple(result)


def _sections(frame,boxes,base=None):
    return vision.sections(frame,_search_areas(boxes),base)


def regions(frame,kind):
    """按页面裁出一组区域拼成窄图做一次文字检测，将每个命中还原成原客户区坐标。"""
    parts=_search_areas(ZONES[kind])
    # 沙漏画面用预设快捷键组合确认探索状态，加载中没有快捷键时无需检测大块场景。
    world=vision.exploration(frame) if kind=="hourglass" else None
    if kind=="hourglass" and not world:
        return vision.Page(())
    if world:
        gate=_gate_scene(frame,world)
        if gate is not None:
            if not gate.labels or gate.has(HERO,BOOK,"开启历练","领取","交谈","是否","确认","取消","对话"):
                return gate
            # 不丢弃本帧其他交互。四米书形只补证所在的原材料传送落点。
            if distance:=distance_book(frame,world):
                marker=tracked(distance)
                if marker and not gate.has("4m"):
                    return vision.Page((*gate.labels,marker)).safe()
            return gate
    page=vision.sections(frame,parts,world).safe()
    if kind in ("hero_card","hero_list","supplies","gear_list","training") and not page.blocking_notice():
        # 历练左上页名在大块合图中可能只有 0.55。只补同一帧、同一实测字框，不拿常驻页签当标题。
        heading=page.only(("待办事项",),(65,20,245,65))
        weak=[t for t in page.labels if heading and t.bounds and t.text=="历练" and t.confidence<=vision.PAGE_SCORE
              and heading.y<t.y and position.inside(t.x,t.y,(65,66,245,125))
              and heading.bounds and max(t.bounds[0],heading.bounds[0])<min(t.bounds[2],heading.bounds[2])]
        if len(weak)==1:
            checked=vision.ocr_review.measured(frame,weak[0],("历练",),minimum=activity_marks.READ_MIN)
            checked=activity_marks.confirm_plain(frame,checked)
            if checked:
                page=vision.Page(tuple(checked if item is weak[0] else item for item in page.labels)).safe()
    return _map_title(frame,page) if kind=="map" else page


def _map_title(frame,page):
    """只校正右栏关名前的图标串字。保留同帧真实按钮、费用和提示，供定位、临按和菜单退层共用。"""
    from modules.dungeon import gear, material_cards
    names=(*material_cards.DESTINATIONS,HERO,*gear.NAMES)
    titles=[t for t in page.labels if position.inside(t.x,t.y,(1390,30,1600,101))
            and (t.text in names or t.text[1:] in names)]
    if len(titles)!=1:
        return page
    header=titles[0]
    # 实战锻炼图标位于文字左侧。整区会将图标连成“彩实战锻炼”，原标题框可读到完整原文。
    # 仅允许一个多余前缀字，不能按相似度把其他关卡、错字或重复标题改成本次目标。
    if header.text in names or header.text[1:] not in names:
        return page
    if not header.bounds:
        return page
    # 根据实际串字框去除左端图标。只对已知一字前缀复核原文，不能把其他地图标题改成所求关卡。
    l,t,r,b=header.bounds
    cut=l+(r-l)//len(header.text)
    boxes=((cut,max(0,t-3),min(1920,r+3),min(1080,b+3)),
           (cut-2,max(0,t-5),min(1920,r+5),min(1080,b+5)))
    words=vision.words_at(frame,*boxes,names=names,minimum=activity_marks.READ_MIN)
    if len(words)!=2 or not all(w==header.text[1:] and vision.PAGE_SCORE<q<=1 for w,q in words):
        return page
    # 复核的是本帧带装饰的整条关名。保留检测器的实测外框和中心，只改已读清的原文，
    # 不让下游 page_label 把它当作固定取样或用取样框心当关名。只有快速移动按钮提供按点。
    from dataclasses import replace
    exact=replace(header,text=header.text[1:],confidence=min(q for _,q in words))
    return vision.Page(tuple(exact if t is header else t for t in page.labels)).safe()


def scene(frame,*,gate=True):
    """识别历练入口的几种常用页面。优先快捷栏、主菜单和左上页签，缺字再看对应的局部区域。"""
    from modules.dungeon import gear
    world=vision.exploration(frame)
    if world:
        # 地点名称会随视角改变，只在沙漏附近需要。战后交接只读交互与目标。
        boxes=((43,218,403,324),(942,475,1485,688))
        if gate:
            boxes+=((476,9,1283,463),)
        page=_sections(frame,boxes,world).safe()
        return gear.gate_page(page,frame) if gate else page
    menu=vision.fixed_page(frame,BOXES["agenda"][:3])
    if field.menu_title(menu):
        from modules.session.preflight import arrival
        if arrival.menu_blocker(frame):
            raise vision.TimedOverlay("主菜单上有待处理提示，等待重新判页")
        return menu
    # 主菜单转场、地图、选阶及其他待办均从相应标签判别，不把无关区域送给文字模型。
    header=_sections(frame,((54,10,368,145),(1357,17,1752,139),*ZONES["agenda"][:3],
                            (1376,946,1855,1040),(636,373,1293,725))).safe()
    if field.menu_title(header):
        from modules.session.preflight import arrival
        if arrival.menu_blocker(frame):
            raise vision.TimedOverlay("主菜单上有待处理提示，等待重新判页")
        return header
    if header.blocking_notice():
        return header
    if header.has("进入历练"):
        return gear.clean_page(regions(frame,"entry"))
    if header.has("快速移动","追踪"):
        return gear.clean_page(regions(frame,"map"))
    if (header.has("待办事项","历练","城中漫游")
            or header.heading("待办事项","历练","城中漫游",region=(65,20,255,125))):
        return _sections(frame,((54,10,300,145),(240,169,899,299),_CATEGORY,
                                      (521,278,1701,384),(538,420,957,504),(514,807,1679,872),
                                      (1457,27,1745,102))).safe()
    # 右上 Esc 漏字或某一个键帽过暗时，保留底部动作栏的另一套识别机会。
    keys=_sections(frame,((1750,55,1900,150),(1690,740,1907,1065)),header).safe()
    if keys.world():
        return _sections(frame,((313,9,1608,705),),keys).safe()
    return header


def fixed(frame, kind,*,list_only=False):
    """从预设区域批量读标签，保留原始分数。只返回文字，具体内容由当前页面的校验器负责。"""
    boxes=BOXES[kind]
    # 免费传送只需同名地图和快速移动，标价在进本与领奖页由计划单独处理。
    if kind=="map":
        return vision.fixed_page(frame,(boxes[0],boxes[-1])).safe()
    # 待办只要求上排和任一下排，模式页由同行的当前值裁决。线索板、辅助化解等可独立淡出。
    if kind=="agenda":
        menu=vision.fixed_page(frame,boxes).safe()
        return menu if field.menu_title(menu) else None
    if kind=="mode":
        return vision.fixed_page(frame,boxes).safe()
    # 无字过场先看必需的标题。旁卡、说明或另一个余额框没有笔画，不能阻止同帧其他项的核实。
    l,t,r,b=boxes[0]
    if frame[t:b,l:r].std()<8:
        return None
    rows=vision.words_at(frame,*boxes)
    if kind=="materials" and len(rows)==9:
        # 两处读数均须达到原有整行阈值。余额分歧直接停止，不允许在整页回退时只保留其中一项。
        a,b=(word.strip() for word,_ in rows[-2:])
        if re.fullmatch(r"\d{1,3}/240",a) and re.fullmatch(r"\d{1,3}/240",b) and a!=b:
            raise supplies.PriceConflict("实战锻炼余额裁切读数冲突，未点击前往")
        if not re.fullmatch(r"\d{1,3}/240",a) or a!=b or min(score for _,score in rows[-2:])<.8:
            if not list_only:
                return None
            # 只读列表不依赖余额。缺读或低分余额不能传给额度判断，收费路径仍要求原阈值。
            rows,boxes=rows[:-2],boxes[:-2]
    from modules.dungeon import gear, material_cards
    if (kind=="entry" and len(rows)==5
            and not (rows[2][0]=="敌方情报" and vision.PAGE_SCORE<rows[2][1]<=1) and
            (rows[0][0].strip().removeprefix("》") in material_cards.DESTINATIONS or gear.closest(rows[0][0]))):
        # 说明的每一行约 29 像素。日常三本的敌方情报在 355，燃烧实验实拍在 384。
        # 无论哪种排版，仍须读到完整标题。只把同一行的真实坐标传给选阶和入场核对。
        candidates=((1425,332,1571,378),(1425,361,1571,407))
        alternate=vision.words_at(frame,*candidates)
        valid=[(value,box) for value,box in zip(alternate,candidates)
               if value[0]=="敌方情报" and vision.PAGE_SCORE<value[1]<=1]
        if valid:
            value,adjusted=max(valid,key=lambda item:item[0][1])
            rows=(*rows[:2],value,*rows[3:])
            boxes=(*boxes[:2],adjusted,*boxes[3:])
    if kind=="entry" and len(rows)==5 and rows[-1][0].strip()=="【进入历练":
        # 资金筹集实拍把按钮左侧装饰读成括号。收窄到文字本身，两个独立裁切都须读出原文。
        labels=vision.words_at(frame,(1616,973,1724,1007),(1611,969,1729,1011),
                               names=("进入历练",),minimum=activity_marks.READ_MIN)
        if len(labels)==2 and all(w=="进入历练" and vision.PAGE_SCORE<v<=1 for w,v in labels):
            rows=(*rows[:-1],min(labels,key=lambda item:item[1]))
    # 首卡和至少一张旁卡由 supplies.cards 判归属。保留弱读和异名供排歧，不强求三张标题都亮。
    required=(0,1) if kind=="materials" else (0,1,4)
    for i in required:
        word,score=rows[i]
        if kind=="entry" and i==1:
            # 右侧的实际阶数与进本目标有关，不能当普通页名猜读。
            if not word or not .65<=score<=1:
                return None
        elif not word or not vision.PAGE_SCORE<score<=1:
            return None
    labels=[]
    for (l,t,r,b),(word,score) in zip(boxes,rows):
        text="".join(word.split()).replace("：",":")
        # 实机选阶页左上角偶尔把返回箭头读成书名号。仅允许完整关卡名加一个已知前缀。
        if kind=="entry" and not labels and text.startswith("》") and text[1:] in (HERO,*material_cards.DESTINATIONS,*gear.NAMES):
            text=text[1:]
        if score>=.55 and text:
            labels.append(vision.Label(text,(l+r)//2,(t+b)//2,float(score),sample=(l,t,r,b)))
    result=vision.Page(tuple(labels)).safe()
    return gear.clean_page(result) if kind in ("map","entry") else result


_agenda_cache=local()


def agenda_header(frame):
    """待办核号、切页和返回共用页名判据。扩区同时保留并列页签，不能拿它们当子标题。"""
    # 同一只读帧还会经过菜单保护和漫游返回。只复用标题区域，不缓存原图、号码或动作许可。
    cached=getattr(_agenda_cache,"last",None)
    if cached and cached[0]() is frame and not frame.flags.writeable:
        return cached[1]
    core=(64,18,284,127)
    title=vision.sections(frame,(core,))
    tab=energy.agenda_title(title)
    # 快读框边缘可能只剩半个标题。扩大取景保留笔画，中心与页签排歧仍由 agenda_title 核实。
    names=("待办事项",*energy._AGENDA_NAMES)
    # 城中漫游常驻页签向左上移时可能完全落进原快读框。带上实测页签行辨别归属。
    overlaps=any(t.bounds and vision.page_word(t.text,t.confidence,("城中漫游",))
                 and position.inside(t.x,t.y,(300,210,1520,270)) for t in title.labels)
    if not tab or overlaps or any(t.bounds and vision.page_word(t.text,t.confidence,names)
            and (t.bounds[0]<=core[0] or t.bounds[1]<=core[1] or t.bounds[2]>=core[2]
                 or t.bounds[3]>=core[3]) for t in title.labels):
        # 两块扩区重叠时只检测一次，避免同一页签被切成短词后误认为另一行。
        title=vision.Page(vision.measured_labels(frame,(64,18,735,269)))
        tab=energy.agenda_title(title)
        if not tab:
            # 仅复核已见的局部页名。保留同帧的其他页签、重复候选和所有遮挡文字。
            corrected=tuple(vision.ocr_review.measured(frame,t,(t.text,),minimum=activity_marks.READ_MIN)
                            if t.text in names and t.confidence<=vision.PAGE_SCORE
                            and position.inside(t.x,t.y,core) else t for t in title.labels)
            if corrected!=title.labels:
                title=vision.Page(corrected)
                tab=energy.agenda_title(title)
    if tab and not frame.flags.writeable:
        _agenda_cache.last=(weakref.ref(frame),(title,tab))
    return title,tab


def match(frame,action):
    """快读标题判页；导航取同帧实测文字或已知页签行内的实际按钮。"""
    from modules.session.preflight import arrival
    if getattr(frame,"shape",None)!=(1080,1920,3):
        return None
    if action=="training":
        if energy.roam_tabs(frame) is not None:
            # 同帧漫游已由双行标题确认，直接复用控制器定位结果。
            return energy.training_control(frame)
        # 从其他待办子页接手时仍须在原帧定位上方实际历练页签。
        view=regions(frame,action)
        if view.blocking_notice() or view.has("确认","取消","放弃","领取奖励","进入历练"):
            return None
        button=field.target(view,action,frame)
        if button:
            return button
        header,tab=agenda_header(frame)
        return energy.training_tab(frame,header) if tab else None
    if action in ("agenda","settings"):
        menu=arrival.menu_labels(frame)
        title=field.menu_title(menu,control=action=="agenda") if menu else None
        if not title:
            # 与临按共用分区回退。两行必须来自同一帧，不能只读到待办就绕过中央遮挡。
            menu=regions(frame,"agenda")
            title=field.menu_title(menu,control=action=="agenda")
        if not title or arrival.menu_blocker(frame):
            return None
        return vision.settings_gear(menu,frame) if action=="settings" else title
    # 英雄卡复用关卡模块的整排标题、同列前往、随动价格和余额核实。
    # 分类页和战斗页各自由自己的标题组合定位，不再以首格纹理或取样框心拦截。
    button=_panel_button(regions(frame,action),action,frame)
    if action=="gear_list" and (source:=_gear_retry.get()) is not None:
        # 同步临按同样复查旧分类，不能在新卡刚出现时只凭常驻栏继续补点。
        if not button or _gear_source(frame,button)!=source:
            return None
    return button


def _panel_button(page,action,frame):
    """分区和慢读共用同一组遮挡条件，补字不能忽略本层的冲突。"""
    if page.blocking_notice() or page.has("确认","取消","放弃","购买","领取奖励","进入历练"):
        return None
    button=field.target(page,action,frame)
    if action=="back":
        return button if button and button.text=="简化模式" else None
    return button


def _indoor_menu(frame,fresh,anchor):
    """给历练入口核对两帧室内快捷栏及原菜单锚点，返回本次是否允许用 Esc 打开菜单。"""
    # 国服 1080p 咖啡机前没有骑马和跳跃。这里的证据只在已确认空闲探索、准备打开菜单时使用。
    # 不加入通用 exploration，防止把室内当作战斗目标、沙漏入口或奖励交互。
    if (anchor.text not in ("功能轮盘","功能轮盘Tab","Alt") or frame is fresh or frame is None or fresh is None
            or frame.shape!=(1080,1920,3) or fresh.shape!=frame.shape):
        return False
    from modules.session.navigation import affairs
    # 室内不要求七处 HUD 全亮。只复用快捷键结构和冲突判断，不借用柜台交互的移动许可。
    for sample in (frame,fresh):
        vision.require_frame(sample)
        view=_sections(sample,((1750,55,1900,150),(1690,838,1906,1065),(570,310,1470,752))).safe()
        view=affairs._counter_shortcuts(view,sample)
        state,_=affairs._counter_state(view,sample,"coffee_open")
        if (not state["hud_valid"] or not state["no_conflict"]
                or not (state["alt_visible"] or state["wheel_visible"] and state["tab_visible"])):
            return False
    return True


def menu_ready(ctx,frame,anchor):
    """接收空闲探索的起始帧和菜单锚点。仅对下一步为打开主菜单的 Esc 复核，不授权发键。"""
    ctrl=_evidence_controller(ctx)
    if frame is None or ctx.focus_pending.is_set():
        return False
    # 纯平移时上次菜单锚点与旧图一起作废。每一组都从当前代次取得两帧。
    for current in _navigation_samples(ctx,initial=frame):
        epoch=ctx.focus_epoch
        if current is None or not vision.clear_frame(current) or ctx.frame_epoch!=epoch:
            continue
        try:
            if current is not frame or not anchor:
                page=scene(current,gate=False)
                if (page.blocking_notice() or page.battle_objective() or page.conversation_prompt()
                        or page.has("确认","确定","取消","是否","挑战中","领取","点击空白",
                                    "放弃","重新挑战","进入历练","开启历练","消耗","暂停")):
                    return False
                anchor=field.target(page,"menu",current) if page.world() else None
            if not anchor or anchor.text not in ("功能轮盘","功能轮盘Tab","Alt"):
                continue
            fresh=retrying.observe(ctx)
            if (fresh is None or ctx.frame_epoch!=epoch or not vision.clear_frame(fresh)
                    or fresh is not ctx._frame):
                incidents.signal(ctrl,"read",frame=fresh)
                continue
            exterior=bool(vision.exploration(fresh))
            indoor=not exterior and _indoor_menu(current,fresh,anchor)
            if not (indoor or exterior and (current is frame or vision.exploration(current))):
                incidents.signal(ctrl,"unstable",frame=fresh)
                continue
        except vision.TimedOverlay as error:
            incidents.signal(ctrl,"read",error=error)
            continue
        ctx.check()
        if (fresh is not ctx._frame or ctx.focus_epoch!=epoch or ctx.frame_epoch!=epoch
                or ctx.focus_pending.is_set()):
            continue
        if indoor:
            ctx.log("室内快捷栏已核实，从当前位置打开主菜单")
        return True
    return False


def verify(ctx, frame, target, action, *, fresh=None):
    """只复核目标附近的笔画，允许亮度和光影变化。成功后按下仍由控制器核对。"""
    if not target:
        return False
    if fresh is None:
        # 原图只用于比对，输入看护仍绑定本次新取的帧。切窗则让上层从原页重新定位。
        game,epoch=ctx.game,ctx.focus_epoch
        for latest in _navigation_samples(ctx):
            if latest is None:
                continue
            if ctx.game is not game or epoch!=ctx.focus_epoch:
                # 原帧仅说明要核实哪一个入口，平移后不能用它和新图拼成相邻两帧。
                if action=="menu":
                    return menu_ready(ctx,latest,None)
                if action=="agenda":
                    return menu_stable(ctx,regions(latest,"agenda"),latest)
                return False
            if verify(ctx,frame,target,action,fresh=latest):
                return True
        return False
    if action=="menu":
        # 探索时菜单锚点可能是透明图标，识别右下角实际快捷栏即可。
        return vision.clear_frame(fresh) and bool(vision.exploration(fresh))
    if action=="agenda":
        return target.text in ("待办事项","agenda") and match(fresh,"agenda") is not None
    # 这里只核页面和唯一入口。发送时仍须在最新图重建该入口并核准拟按点。
    current=match(fresh,action) if action in PANELS else None
    return bool(current and current.text==target.text)


def _polls(timeout):
    """按最短的 12 毫秒等待折算循环上界，防止模拟钟停住，也避免帧数先于指定秒数用完。"""
    # 这里的上限只防止时间源异常。实际结束仍以 monotonic 的截止时间、成功信号和急停为准。
    return range(int(timeout/.012)+2)

def _navigation_samples(ctx,*,initial=None,observe_only=True):
    """代理取图继续经过轮查的尺寸和权限检查，仅把首次未命中送交真实诊断记录。"""
    ctrl=_evidence_controller(ctx)
    scope=combat.ReadScope(ctrl) if observe_only else None
    if initial is not None and (initial is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch):
        initial=None
    for index,frame in enumerate(retrying.samples(ctx,initial=initial,observe_only=observe_only,deadline=ctx.end)):
        if scope:
            scope.check(ctrl)
            if frame is not None and (frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch):
                incidents.signal(ctrl,"motion",frame=frame)
                continue
            if frame is not None:
                scope.check(ctrl,frame)
        yield frame
        if index==0 and ctrl is not ctx:
            incidents.signal(ctrl,"read",frame=frame)


def _evidence_controller(ctx):
    """行装轮查只把证据交给真实控制器。取图、点击、按键与临按凭据始终走受限代理。"""
    if "_source" in vars(ctx):
        from modules.dungeon import gear_survey
        if isinstance(ctx,gear_survey.Navigation):
            return ctx._source
    return ctx


def _send_panel_retry(ctx,button,deadline):
    """公共层已签一次补点。临按撤销后只交回原观察者，尝试投递而回执不清时不能继续。"""
    from modules.control.evidence import NavChanged
    prior=vars(ctx).get("_last_click")
    sent=ctx.delivered
    if not prior or not prior.requested or time.monotonic()>=deadline:
        clicks.failed(ctx,"motion")
        return False
    try:
        ctx.click(button.x,button.y)
    except (NavChanged,retrying.FrameChanged,vision.TimedOverlay) as error:
        clicks.failed(ctx,"motion",error=error)
        ctx.check()
        act=vars(ctx).get("_last_click")
        if (ctx.delivered==sent and ctx.phase==prior.phase and ctx.task_id==prior.task
                and ctx.same_read_scope(prior.game,prior.epoch)
                and (act is prior or act and act.retries==1 and act.before==sent
                     and not (act.attempted or act.uncertain or act.sent_at))):
            return False
        raise
    if ctx.delivered!=sent+1:
        clicks.failed(ctx,"receipt",pending=True)
        raise RuntimeError("面板补点未取得唯一送达记录，未重复操作")
    return True


def _open_dropdown_again(ctx,anchor,frame,deadline):
    """已知模式行仍为先前值，目标选项也未展开时才允许补开下拉。修改模式本身不重放。"""
    def original(page):
        # 选项已展开时直接交回外层。一次原图只读一次展开项和当前父行。
        row=combat.mode_row(page)
        if (not combat.same_mode_row(anchor,row) or not row.bounds
                or page.dialog() or page.blocking_notice()
                or page.has("登录","验证","充值","消费","领取","取消","购买")):
            return None
        return row

    if frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
        return
    page=vision.recognized(frame).safe()
    if combat.menu_option(page,anchor) or not original(page):
        return
    clicks.failed(ctx,"same_page",frame=frame,same_page=True)
    fresh=retrying.observe(ctx)
    page=vision.recognized(fresh).safe() if fresh is not None else None
    if page is not None and combat.menu_option(page,anchor):
        # 下拉已经展开，原操作迟到。交回外层按目标选项继续观察。
        return
    row=original(page) if page is not None else None
    if (not row or fresh is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch
            or ctx.focus_pending.is_set()):
        clicks.failed(ctx,"read",frame=fresh)
        return
    if not clicks.retry_once(ctx,fresh,kind="open",same_page=True,same_target=True,unchanged=True):
        return
    try:
        with clicks.mode_row(ctx,row):
            _send_panel_retry(ctx,row,deadline)
    finally:
        clicks.cancel_retry(ctx)



def _agenda_clear(frame):
    page=vision.recognized(frame).safe()
    return not (page.blocking_notice() or page.dialog() or page.has("登录","验证","扫码","密码","确认","取消","领取","放弃","是否","点击空白"))


def repeat_agenda(ctx,gate,frame,deadline):
    """调用方已确认原菜单与待办落点。只给新一帧重新定位的机会，不沿用旧点击坐标。"""
    ctrl=_evidence_controller(ctx)
    if not _agenda_clear(frame):
        clicks.failed(ctrl,"blocked",frame=frame)
        raise RuntimeError("待办入口前有遮挡，未重按")
    if gate.used or time.monotonic()>=deadline or not gate.allow_repeat(ctrl,frame):
        clicks.failed(ctrl,"same_page",frame=frame,same_page=True,can_repeat=False)
        # 原窗移动、超时或本次资格已用尽。交回核号或历练的原观察窗，绝不再次签发。
        return
    ctx.log("仍在原主菜单，重新定位待办入口一次")
    try:
        wait_click(ctx,"agenda",timeout=min(9,deadline-time.monotonic()),repeat=gate)
    finally:
        clicks.cancel_retry(ctrl)


@dataclass(frozen=True)
class _BookRequest:
    """第一张实战锻炼卡的原始导航意图。只保存业务归属和本次送达，不保存可复用的位置。"""
    stage:str
    caption:str
    quota:object
    budget:tuple
    click:object


def _book_budget(quota):
    return () if quota is None else (quota.stage,quota.tier,quota.reserve,quota.limit,
                                     quota.planned,quota.completed,quota.pending)


def _book_target(ctx,frame,quota,page=None):
    """核实本帧原关、副标题、三卡价格、可用额度和同列前往。价格冲突必须指向本次取图。"""
    from modules.dungeon import locating
    try:
        if page is None or not supplies.cards(page):
            page=regions(frame,"materials")
        vision.clear_navigation(page)
        button=supplies.books(frame,page,quota=quota)
        if button and button.text=="前往" and locating.measured(button):
            return page,button
    except supplies.PriceConflict as error:
        incidents.signal(_evidence_controller(ctx),"wrong_view",frame=frame,error=error)
        raise
    return None


def _recover_books(ctx,request,frame,deadline):
    """只在等待本关地图时识别原列表。两帧仍是同一张卡后才向公共层申请一次补点。"""
    ctrl=_evidence_controller(ctx)
    if (not isinstance(request,_BookRequest) or request.stage!=BOOK or request.caption!="前往"
            or ctx.phase!="teleport" or ctrl is not ctx):
        return
    game,epoch,sent,task=ctx.game,ctx.focus_epoch,ctx.delivered,ctx.task_id
    def on_source(image):
        ctx.check()
        return bool(image is not None and image is ctx._frame and game is ctx.game
                    and epoch==ctx.focus_epoch==ctx.frame_epoch and task==ctx.task_id
                    and sent==ctx.delivered and not ctx.focus_pending.is_set()
                    and request.click is not None and request.click is vars(ctrl).get("_last_click")
                    and request.budget==_book_budget(request.quota) and time.monotonic()<deadline)
    def original(image):
        if not on_source(image):
            return None
        page=vision.recognized(image)
        if (not _agenda_clear(image) or not supplies.cards(page)
                or page.has("快速移动","追踪","进入历练","确认消耗","支付","消耗确认")
                or page.only((BOOK,),(1390,35,1585,100))):
            return None
        return _book_target(ctx,image,request.quota,page)

    if not original(frame):
        return
    clicks.failed(ctrl,"same_page",frame=frame,same_page=True,action="点击")
    phase=ctx.phase
    try:
        ctx.phase="books"
        fresh=retrying.observe(ctx)
        found=original(fresh)
        if not found or not on_source(fresh):
            if on_source(fresh):
                # 原前往已到地图时交还这一帧给 wait_page，不把新页面判成旧列表漏读。
                current=regions(fresh,"map")
                if supplies.teleport(current,stage=BOOK) or supplies.guidance_map(current,BOOK,fresh):
                    return
            clicks.failed(ctrl,"read",frame=fresh)
            return
        page,button=found
        if not clicks.retry_once(ctrl,fresh,kind="open",same_page=True,same_target=True,unchanged=True):
            return
        if not on_source(fresh):
            raise RuntimeError("实战锻炼原列表或额度已变化，撤销补点")
        ctx._list_read=(fresh,page)
        try:
            if not _send_panel_retry(ctx,button,deadline):
                return
        finally:
            ctx._list_read=None
        ctx.log("实战锻炼仍在原卡，已按同列前往补点一次，只等地图")
    finally:
        clicks.cancel_retry(ctrl)
        ctx.phase=phase


@dataclass(frozen=True)
class _TrainingTab:
    """历练页签始终可见，补点还须证明仍在首次点击时的同一待办子页。"""
    text:str
    page:str|None


@dataclass(frozen=True)
class _GearTab:
    """保留行装栏目名给 gear._retry_category。分类与卡名只供仍由 wait_page 持有的原请求复查。"""
    text:str
    origin:tuple|None



# 仅存在于获得公共许可后的这次同步调用中，初次定位不依赖旧分类或历史凭据。
_gear_retry=ContextVar("gear_list_retry",default=None)


def _gear_source(frame,button):
    """只为行装补点保存原分类及右栏卡名，不以常驻的行装标题证明点击未生效。"""
    from modules.dungeon import gear, material_cards, locating
    if not locating.measured(button) or material_cards._active(frame,button) is not False:
        return None
    page=gear.list_page(frame)
    if (page.blocking_notice() or page.has("快速移动","追踪","进入历练","领取","确认","取消")
            or not button.same_detection(field.target(page,"gear_list",frame))):
        return None
    # 滚动后仍须实读另一个选中色带及其所属卡。缺色、串列、待机过场都只等待。
    names=[]
    for item in page.labels:
        if position.inside(item.x,item.y,(540,301,1676,347)):
            if gear.closest(item.text):
                return None
            if vision.PAGE_SCORE<item.confidence<=1 and locating.measured(item) and material_cards.tab_for(item.text):
                names.append(item.text)
    if not names or len(set(names))!=len(names):
        return None
    section=material_cards.tab_for(names[0])
    if any(material_cards.tab_for(name)!=section for name in names):
        return None
    active=material_cards.section_title(page,section,(269,283,458,830))
    if not active or material_cards._active(frame,active) is not True:
        return None
    return section,tuple(sorted(names))



def _recover_panel(ctx,source,anchor,frame,deadline):
    """动画后旧页的完整标志和原控件仍在时，才申请本次入口的唯一重读机会。"""
    ctrl=_evidence_controller(ctx)
    if source=="books":
        return _recover_books(ctx,anchor,frame,deadline)
    # 常驻侧栏标题在切换成功后仍然可见，不能据此判定原页未变。
    if (source not in ("settings","battle","training","hero_card","gear_list") or time.monotonic()>=deadline
            or frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set()):
        return
    if source=="training":
        try:
            if energy.training_header(frame):
                clicks.confirm(ctrl,frame=frame)
                return
            if not isinstance(anchor,_TrainingTab) or not anchor.page or agenda_header(frame)[1]!=anchor.page:
                return
        except vision.TimedOverlay as error:
            clicks.failed(ctrl,"read",frame=frame,error=error)
            return
    button=match(frame,source)
    if source=="gear_list":
        if (not isinstance(anchor,_GearTab) or not anchor.origin or not button
            or button.text!=anchor.text or _gear_source(frame,button)!=anchor.origin):
            return
    elif not button or anchor.text!=button.text:
        return
    if not _agenda_clear(frame):
        return
    phase=ctx.phase
    ctx.phase=source
    try:
        kind="tab" if source in ("training","battle","gear_list") else "open"
        if not clicks.retry_once(ctrl,frame,kind=kind,same_page=True,same_target=True,unchanged=True):
            return
        # 许可只对应这一轮。复用原导航的新帧定位和临按前看护，不从此处传坐标。
        marker=_gear_retry.set(anchor.origin) if source=="gear_list" else None
        try:
            wait_click(ctx,source,timeout=min(9,deadline-time.monotonic()),
                       retry_target=anchor if source=="training" else button)
        finally:
            if marker is not None:
                _gear_retry.reset(marker)
    finally:
        clicks.cancel_retry(ctrl)
        ctx.phase=phase



def wait_click(ctx, action, *, timeout=None, repeat=None, retry_target=None):
    """普通入口须先确认未翻页，获准后仍走独立新帧查找和发送前看护。"""
    ctrl=_evidence_controller(ctx)
    if timeout is None:
        timeout=affairs.static_limit()
    pending=vars(ctx).pop("_panel_source",None)
    ctx.phase=action
    start=time.monotonic()
    slow_at=start+2.1
    # 返回主菜单时文字会早于输入开放。只允许本次刚点过待办、页面仍为原菜单时纠正一次。
    agenda=vars(ctx).get("_agenda_pending") if action=="training" and retry_target is None else None
    ctx._agenda_pending=None
    until=min(start+timeout,ctx.end)
    misses=0
    again=repeat is not None or retry_target is not None
    awaiting=False
    late=None
    # 实机历练标签从 206 滑到 240，手法行从 752 滑到 716。只在本次打开的标签或分类滑入时
    # 用稀疏采样等局部稳定。沿用最后一张图找目标，不重读标题，也不影响原页补点。
    zone=None
    if not again and agenda is not None:
        sent=getattr(vars(ctrl).get("_last_click"),"sent_at",0.)
        zone=ZONES["training"][-1]
    elif not again and pending and pending[0]=="training" and action in ("hero_list","gear_list","supplies"):
        sent=pending[2]
        zone=_CATEGORY
    if zone and sent:
        now=time.monotonic()
        end=min(sent+1.35,until)
        if now<min(sent+.39,end):
            ctx.wait(min(sent+.39,end)-now)
        if (left:=end-time.monotonic())>0:
            late=retrying.after_fade(ctx,seconds=left,ready=retrying.region_settled(zone))
    for _ in _polls(timeout):
        ctx.check()
        now=time.monotonic()
        if now>=until:
            break
        # 首次切页沿用局部轮询；确定漏读后的每轮仅观察，不能插入其他按键。
        if (late is not None and late is ctx._frame and ctx.frame_epoch==ctx.focus_epoch
                and not ctx.focus_pending.is_set()):
            frame=late
        else:
            frame=retrying.observe(ctx) if misses or again else duel.sample(ctx)
        late=None
        if frame is None and again:
            # 这次资格由调用方 finally 注销。漏帧不证明原点击无效，只能回原等待器查结果。
            clicks.failed(ctrl,"read")
            return
        if frame is not None:
            try:
                if frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
                    clicks.failed(ctrl,"motion",frame=frame)
                    if again:
                        return
                    continue
                if action=="training" and energy.training_header(frame):
                    ctx.check()
                    if frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
                        clicks.failed(ctrl,"motion",frame=frame)
                        if again:
                            return
                        continue
                    clicks.confirm(ctrl,frame=frame)
                    ctx.log("已在历练，跳过切页")
                    return
                original=False
                if agenda is not None and now-start>=1.5:
                    from modules.session.account import menu_identity
                    if menu_identity._agenda(frame):
                        clicks.confirm(ctrl,frame=frame)
                        agenda=None
                    else:
                        original=menu_identity._menu(frame) and match(frame,"agenda")
                # match 已查本帧标题、扩区定位和弱字补证，临按也只认这个入口。
                # 不在同一帧再从相同分区逐层重读，尤其不能以裸分区绕过行装原分类。
                button=match(frame,action)
                tab=agenda_header(frame)[1] if action=="training" and button else None
                gear_source=(_gear_source(frame,button) if action=="gear_list" and button and not again
                             else None)
                if retry_target is not None:
                    if (not button or retry_target.text!=button.text or not _agenda_clear(frame)
                            or action=="training" and (not tab or not isinstance(retry_target,_TrainingTab)
                                                       or retry_target.page!=tab)
                            or frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch
                            or ctx.focus_pending.is_set() or time.monotonic()>=until):
                        clicks.failed(ctrl,"wrong_view",frame=frame)
                        return
                if repeat is not None:
                    from modules.session.account import menu_identity
                    if (not repeat.used or action!="agenda" or not button or not menu_identity._menu(frame)
                            or not _agenda_clear(frame)
                            or (ctx.game,ctx.focus_epoch,ctx.task_id,ctx.delivered-1)!=repeat.start
                            or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set() or frame is not ctx._frame
                            or time.monotonic()>=until):
                        clicks.failed(ctrl,"wrong_view",frame=frame)
                        return
            except vision.TimedOverlay as error:
                clicks.failed(ctrl,"read",frame=frame,error=error)
                if again:
                    return
                if not misses and time.monotonic()<slow_at:
                    ctx.wait(.035)
                    continue
                misses+=1
                if not affairs.wait_read(ctrl,misses,static=not again,deadline=until,report=False):
                    break
                continue
            if original and not button:
                ctx.phase="agenda"
                try:
                    sent=ctx.delivered
                    repeat_agenda(ctx,agenda,frame,until)
                    awaiting=True
                    if ctx.delivered==sent+1:
                        slow_at=time.monotonic()+2.1
                        misses=0
                    elif ctx.delivered!=sent:
                        clicks.failed(ctrl,"receipt",pending=True)
                        raise RuntimeError("待办补点投递不唯一，未继续导航")
                    elif frame is not ctx._frame:
                        # 原点击迟到时补点入口会先读到待办。只交回新图，不继承许可和落点。
                        late=ctx._frame
                finally:
                    ctx.phase=action
                agenda=None
                continue
            if pending is not None and pending[0]=="training" and button:
                pending=None
            if not button and pending is not None and now-pending[2]>=1.6:
                source,anchor,pending_at,sent,game,epoch,task=pending
                pending=None
                if (sent==ctx.delivered and time.monotonic()-pending_at<8
                        and (game,epoch,task)==(ctx.game,ctx.focus_epoch,ctx.task_id)):
                    try:
                        awaiting=True
                        _recover_panel(ctx,source,anchor,frame,until)
                    except vision.TimedOverlay as error:
                        clicks.failed(ctrl,"read",error=error)
                        if ctx.delivered!=sent:
                            raise
                        misses+=1
                        if not affairs.wait_read(ctrl,misses,static=not again,deadline=until,report=False):
                            break
                        continue
                    if ctx.delivered!=sent:
                        slow_at=time.monotonic()+2.1
                        misses=0
                        continue
                    if frame is not ctx._frame:
                        # 未发出补点但已经读到新页，不能拿旧页报告本轮缺字。
                        late=ctx._frame
                        continue
            if button:
                ctx.check()
                if time.monotonic()>=until:
                    break
                if frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
                    clicks.failed(ctrl,"motion",frame=frame)
                    if again:
                        return
                    continue
                # 凭据只对应当前源图、当前操作和本次命中的落点。未按下时才允许重新取图。
                from modules.control import screen_guard
                point=None if action=="back" else (button.x,button.y)
                # 当前页的历练页签能证明已打开待办，不能证明刚发出的切页已经生效。
                # 补点许可须原样留给 clicks.delivery，只有真实到达历练才结清这次切页。
                if repeat is None and retry_target is None:
                    last=vars(ctrl).get("_last_click")
                    if action!="training" or last and last.phase=="agenda":
                        if clicks.confirm(ctrl,frame=frame) and action=="training":
                            # 实测历练页签已证明待办打开。切页未发时只重定位页签，不再整页检查上一步。
                            agenda=None
                turn=retrying.PageTurn(ctrl) if action=="agenda" and repeat is None else None
                ctx._local_nav=(frame,action,point)
                prior=vars(ctrl).get("_last_click")
                sent=ctx.delivered
                try:
                    if point is None:
                        # 战斗设置退出键跨过低帧率下的输入间隔，仍由可急停的按键器负责释放。
                        ctx.key("esc",.12)
                    else:
                        ctx.click(*point)
                except screen_guard.NavChanged as error:
                    # 临按拒绝帧已经交给看护。原业务图不能顶替它，尝试过投递的左键不能重建。
                    if not clicks.reported_unsent_motion(ctrl,error):
                        clicks.failed(ctrl,"motion",error=error,attempt=misses+1)
                    issued=vars(ctrl).get("_last_click")
                    if again:
                        # 已经是在复核唯一补点，撤销后只回原观察窗；不再从这里派发。
                        if ctx.delivered==sent and issued is not prior and issued and not (
                                issued.attempted or issued.uncertain or issued.sent_at):
                            return
                        raise
                    if point is None and ctx.delivered==sent+1:
                        # 已发 Esc 只交给外层结果回读。
                        incidents.signal(ctrl,"back",error=error,expected="主菜单")
                    else:
                        if ctx.delivered!=sent or point is not None and (
                                issued is prior or not clicks.unsent(ctrl,issued)):
                            raise
                        button=None
                finally:
                    ctx._local_nav=None
                if button is None:
                    # 按下前的看护凭据已经撤销。与漏字共用本次定位额度。
                    misses+=1
                    if not retrying.wait_retry(ctrl,misses,deadline=until,report=False):
                        break
                    continue
                if ctx.delivered!=sent+1:
                    clicks.failed(ctrl,"blocked")
                    raise RuntimeError("页面输入送达记录不唯一，停止导航")
                if turn is not None:
                    turn.sent(ctrl)
                    if not vars(ctx).get("_account_pages"):
                        ctx._agenda_pending=turn if (ctx.game,ctx.focus_epoch)==turn.start[:2] else None
                elif point is not None and repeat is None and retry_target is None:
                    source=_TrainingTab(button.text,tab) if action=="training" else button
                    if action=="gear_list":
                        # 行装模块先取这份凭据并移除。未被接走时才交给 wait_page，不能另发一轮。
                        source=_GearTab(button.text,gear_source)
                    ctx._panel_source=(action,source,time.monotonic(),ctx.delivered,ctx.game,ctx.focus_epoch,ctx.task_id)
                label="已请求退出战斗设置，等待主菜单" if action=="back" else STAGES[action]
                ctx.log(f"{label}  ·  等待及操作 {(time.monotonic()-start)*1000:.0f} 毫秒")
                return turn
        if not misses and time.monotonic()<slow_at:
            ctx.wait(.012)
            continue
        misses+=1
        if not affairs.wait_read(ctrl,misses,static=not again,frame=frame,deadline=until):
            break
    clicks.failed(ctrl,"timeout")
    if again:
        return
    last=vars(ctrl).get("_last_click")
    if awaiting or (last and last.task==ctx.task_id and last.phase in PANELS and last.sent_at
                    and last.before+1==ctx.delivered and not last.finished):
        raise RuntimeError(f"上一步已发，尚未核实{STAGES[action]}，不重走原入口")
    raise menu_recovery.Unreadable(f"等待{STAGES[action]}超时，停止导航")


def wait_page(ctx, detect, label, *, timeout=None, region=None, missing=menu_recovery.Unreadable, initial=None):
    """按给定检测器观察局部页面。只有耗尽观察次数才抛出 missing，冲突、急停和其他错误原样传递。"""
    ctrl=_evidence_controller(ctx)
    static=region!="hourglass" and timeout is None
    if timeout is None:
        timeout=affairs.static_limit() if static else 14
    pending=vars(ctx).pop("_panel_source",None)
    if pending and (pending[0]=="books" and region!="map" or pending[0]=="gear_list" and region!="gear_cards"):
        pending=None
    dropdown=vars(ctx).pop("_mode_dropdown",None)
    started=time.monotonic()
    until=min(ctx.end,started+timeout)
    fallback=started+(2.8 if region=="hourglass" else 1.65)
    # 沙漏加载期间保留原等待。已确认进入探索后，才把交互文字缺失判为需要补读。
    ready_at=fallback
    misses=0
    local_at=started+.18
    awaiting=False
    # 重开落点的同一张新图可直接用作首次观察。失效时沿用原来的等待流程。
    late=initial
    idle=0.
    def waiting(call,*args,**kwargs):
        """只计已有的取帧、等待和补读间隔。重试与输入仍由原调用控制。"""
        nonlocal idle
        then=time.monotonic()
        try:
            return call(*args,**kwargs)
        finally:
            idle+=time.monotonic()-then

    def report(method):
        elapsed=round((time.monotonic()-started)*1000)
        paused=round(idle*1000)
        # 其余耗时含检测、识字和业务判定，不能统称为识字引擎耗时。
        ctx.log(f"{label}  ·  {method} 共 {elapsed} 毫秒，取图与等待 {paused}，判读等 {elapsed-paused}")

    def confirmed(page):
        """初读、补读及代理只交还本次原图。菜单正文和上层提示须分别通过。"""
        if not detect(page):
            return False
        if page.blocking_notice():
            raise vision.TimedOverlay("目标页面仍有其他提示，等待本层重新核实")
        if region in ("agenda","estate_hub",None) and field.menu_title(page):
            from modules.session.preflight import arrival
            if arrival.menu_blocker(frame):
                raise vision.TimedOverlay("主菜单尚有其他提示，未确认切页")
        ctx.check()
        if ctx.delivered!=previous_sent:
            clicks.failed(ctrl,"blocked")
            raise RuntimeError("判页期间出现其他输入，未确认原操作")
        if frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
            raise vision.TimedOverlay("窗口移动后重新识别目标页")
        return True

    for _ in _polls(timeout):
        ctx.check()
        if time.monotonic()>=until:
            break
        if late is not None and late is ctx._frame and ctx.frame_epoch==ctx.focus_epoch:
            frame=late
        else:
            frame=waiting(retrying.observe if misses or late is not None else duel.sample,ctx)
        late=None
        previous_sent=ctx.delivered
        # 判断这张图是否仍属于切页过程时用取帧时刻，OCR 耗时不能把旧画面变成超时证据。
        # 整步截止时间仍用实时时钟，实际送达、遮挡和交互冲突的处理不变。
        observed=time.monotonic()
        if frame is not None and frame is getattr(ctrl,"_frame",None):
            observed=min(observed,max(started,getattr(ctrl,"last_frame",0.) or 0.))
        try:
            if frame is None:
                if region=="hourglass" or not misses and observed<ready_at:
                    waiting(ctx.wait,.025)
                    continue
                misses+=1
                if not waiting(affairs.wait_read,ctrl,misses,static=static,deadline=until):
                    break
                continue
            subset=None
            world=None
            if region:
                if region=="hourglass":
                    # 刚传送时常只显示整屏插画。探索栏缺席时，沙漏目标和旧奖励都无法成立。
                    # 沿用原有进场观察期，末段仍照常检查冲突、重试和纠错。
                    if (not misses and observed<until-11 and vars(ctrl).get("_travel_read")
                            and not vision.exploration(frame)):
                        vision.require_frame(frame)
                        waiting(ctx.wait,.10)
                        continue
                    if check_earlier_reward(ctx,frame,observe_only=True):
                        misses+=1
                        if not waiting(affairs.wait_read,ctrl,misses,deadline=until,report=False):
                            break
                        continue
                if region in ("agenda","estate_hub") and (world:=vision.exploration(frame)) and confirmed(world):
                    report("快捷键核对")
                    clicks.confirm(ctrl,frame=frame)
                    return world,frame
                page=(fixed(frame,region,list_only=region=="materials" and not ctrl.paid)
                      if region in BOXES else None)
                # 固定框有时只取到展开菜单中的简化模式。读到目标值时仍核右列是否已经收起。
                if region=="mode":
                    page=_simple_settings(frame,direct=page) if page and page.has("简化模式") else None
                if page and confirmed(page):
                    report("局部核对")
                    clicks.confirm(ctrl,frame=frame)
                    return page,frame
                if region in ZONES and (misses or observed>=min(local_at,fallback)):
                    # 沙漏在加载时也会出现半透明图标，只有角色操作栏和关卡名称同时可见才允许接近。
                    subset=regions(frame,region)
                    if subset.has("确认","取消","领取奖励","放弃奖励","补充精力","重新挑战"):
                        clicks.failed(ctrl,"blocked",frame=frame)
                        raise RuntimeError("历练导航遇到其他交互")
                    # 模式行由检测器按标题、同行和唯一值核实，经典模式也是有效的初始读数。
                    if confirmed(subset):
                        report("分区核对")
                        clicks.confirm(ctrl,frame=frame)
                        return subset,frame
                    local_at=time.monotonic()+.3
                if not misses and observed<fallback:
                    waiting(ctx.wait,.012)
                    continue
                fallback=time.monotonic()+1.2
            if region=="hourglass":
                # 沙漏分块与整片查找不同，仍用原分块补看。待办只有合并了探索栏才有新证据。
                from modules.dungeon import gear
                page=gear.gate_page(_sections(frame,ZONES[region],vision.exploration(frame)).safe(),frame)
            elif region=="agenda" and world:
                page=_sections(frame,ZONES[region],world).safe()
            elif region in ZONES:
                # 以当前帧校正过的关名和页眉为准，不能重扫相同分区再用残字推翻。
                page=subset
            else:
                page=regions(frame,"mode") if ctx.phase=="battle" else scene(frame)
            if page is not subset and page.has("取消","请确认","领取奖励","放弃奖励","补充精力","重新挑战"):
                clicks.failed(ctrl,"blocked",frame=frame)
                raise RuntimeError("历练导航遇到其他交互")
            if page is not subset and confirmed(page):
                report("扩大局部范围")
                clicks.confirm(ctrl,frame=frame)
                return page,frame
            if dropdown and observed-dropdown[1]>=1.6:
                anchor,_,total=dropdown
                dropdown=None
                if total==ctx.delivered and time.monotonic()<until:
                    awaiting=True
                    _open_dropdown_again(ctx,anchor,frame,until)
            if (pending is not None and frame is ctx._frame and ctx.delivered==previous_sent
                    and observed-pending[2]>=1.6):
                source,anchor,pending_at,sent,game,epoch,task=pending
                pending=None
                if (sent==ctx.delivered and time.monotonic()-pending_at<8
                        and (game,epoch,task)==(ctx.game,ctx.focus_epoch,ctx.task_id)):
                    awaiting=True
                    _recover_panel(ctx,source,anchor,frame,until)
        except supplies.PriceConflict as error:
            # fixed 的余额冲突发生在进入 material_card 之前，保留发生冲突的原图。
            if region=="materials":
                incidents.signal(ctrl,"wrong_view",frame=frame,error=error)
            raise
        except vision.TimedOverlay as error:
            incidents.signal(ctrl,"read",frame=frame if frame is ctx._frame else None,error=error)
            if (ctx.delivered==previous_sent and not misses and
                    (observed<ready_at or region=="hourglass" and not vision.exploration(frame))):
                waiting(ctx.wait,.035)
                continue
            if ctx.delivered!=previous_sent:
                raise
        else:
            if ctx.delivered!=previous_sent:
                ready_at=time.monotonic()+1.65
                misses=0
                continue
            if frame is not ctx._frame and ctx._frame is not None:
                # 临补观察恰好遇到下拉展开或地图到达，按同一次请求处理新图，绝不把旧图当作首错。
                late=ctx._frame
                continue
            if region=="hourglass" and (not vision.exploration(frame) or observed<until-11):
                waiting(ctx.wait,.035)
                continue
            if not misses and observed<ready_at:
                waiting(ctx.wait,.025)
                continue
        misses+=1
        if not waiting(affairs.wait_read,ctrl,misses,static=static,frame=frame,deadline=until):
            break
    clicks.failed(ctrl,"timeout")
    last=vars(ctrl).get("_last_click")
    if missing is menu_recovery.Unreadable and (awaiting or (
            last and last.task==ctx.task_id and (last.phase in PANELS or last.phase=="books")
            and last.sent_at and last.before+1==ctx.delivered and not last.finished)):
        raise RuntimeError("上一入口已发送，仍未确认"+label+"，不重复导航")
    raise missing("未识别到"+label+"，停在当前页面")


def simple(ctx):
    """从主菜单核对并选择简化模式。已经开启时跳过下拉菜单，设置值不明确时禁止继续。"""
    # 本轮同号、同窗口的菜单、连刷和混搭计划只核对一次设置。
    if combat.confirmed(ctx):
        ctx.log("沿用本次战斗设置")
        return False
    return _open_battle(ctx)[0]


def _open_battle(ctx,*,inspect_only=False):
    """调用处已核实确需进入设置。返回更改标志和退出后本轮实读的菜单。"""
    wait_click(ctx,"settings")
    wait_click(ctx,"battle")
    return _battle_settings(ctx,inspect_only=inspect_only)


def _simple_settings(frame,*,direct=None):
    """只读当前帧，返回没有弹窗且唯一选中简化模式的战斗设置页，其他页面返回空。"""
    # 设置页左上角两行细字可能被合并。先用战斗设置固定框单独读标题及同一行的模式名。
    if direct is None:
        direct=vision.fixed_page(frame,BOXES["mode"])
    mode=combat.mode_row(direct)
    if mode and mode.text=="简化模式":
        # 行文字完整也要看下拉区域与中央交互。展开的其他模式、重复项及冲突不允许当作收起状态。
        check=_sections(frame,(combat.RIGHT,(636,373,1293,725))).safe()
        choices=[item for item in check.labels if item.text.endswith("模式")
                 and position.inside(item.x,item.y,combat.RIGHT)]
        if len(choices)>1 or any(item.text!="简化模式" for item in choices):
            return None
        # 取样标签的框心不与滚动后的文字作坐标比较。实读到当前值就重建同帧左右行归属。
        if choices:
            page=regions(frame,"mode")
            mode=combat.mode_row(page)
        else:
            page=direct
    else:
        # 列表滚动后重新定位左右两列，避免拿默认行高去操作滚动过的页面。
        check=page=_sections(frame,ZONES["mode"]+((636,373,1293,725),)).safe()
        mode=combat.mode_row(page)
    if check.blocking_notice() or check.has("确认","取消","放弃","领取","补充精力","重新挑战"):
        return None
    if mode and mode.text=="简化模式":
        vision.require_frame(frame)
        return page
    return None


def collect_monthly_on_return(ctx,error,*,delivered):
    """只在返回键已松开、旧观察已退出后交给正式月卡入口。返回真时调用方须重新判页，不能补旧键。"""
    # _fresh_frame 只有认出领前花章、天数和领取提示才抛此异常。其他资源、本人验证及领后页不接管。
    if not isinstance(error,vision.MonthlyArrival):
        return False
    stopped=incidents.stopping(error)
    if stopped is not None:
        raise stopped
    from modules.daily_rewards import monthly
    from modules.session.account import corner_identity,profiles
    state=vars(ctx)
    frame=state.get("_frame")
    if ("_source" in state or frame is None or state.get("auto_monthly") is not True
            or state.get("task_id") not in monthly.STARTS or state.get("_opening_menu")
            or state.get("_trial_row") is not None or ctx.phase not in ("back","battle","menu_return","agenda_back")):
        return False
    ctx.check()
    stop=ctx.stop
    day=getattr(stop,"_maid49_day",None)
    owner=state.get("_menu_owner")
    # _ready 核对原看护、持键及在途票据。正式入口另查当日偏好、原账号、原票和整张新卡。
    if (day is None or getattr(stop,"monthly_attempted",False) or getattr(stop,"monthly_day",None)==day
            or ctx.claim_attempted or ctx.delivered!=delivered or frame is not ctx._frame
            or ctx.frame_epoch!=ctx.focus_epoch or not menu_recovery._ready(ctx)
            or getattr(ctx.run_record,"_unresolved",False) or incidents.pending_failure(ctx,error)
            or ctx._watch.pending_click() or ctx._watch._result_pending()
            or any(state.get(key) is not None for key in ("_local_nav","_menu_escape","_precision_exit",
                                                        "_precision_scroll","_precision_target","_replay_stage"))
            or not owner or state.get("cycle_owner")!=owner or state.get("_menu_window")!=(ctx.game.pid,ctx.game.hwnd)
            or profiles.owner_mode(owner)!=profiles.mode(ctx.preferences)
            or owner!=profiles.SINGLE and corner_identity.known(ctx)!=owner):
        return False
    origin=menu_recovery._scope(ctx)
    game,epoch,phase,setting=ctx.game,ctx.focus_epoch,ctx.phase,state.get("battle")
    incidents.signal(ctx,"exception",error=error,text_only=True,expected="主菜单")
    # 不带旧菜单、下拉或切页凭据进入领取。保留原动作和账目，不能清掉任何待核记录。
    ctx._panel_source=ctx._agenda_pending=ctx._mode_dropdown=ctx._verified_menu_frame=None
    ctx.log("返回途中出现月卡 · 不再补按返回，按本轮设置核对当天领取页")
    ctx._check_stop()
    if not ctx.guard_login_reward(frame):
        return False
    ctx.check()
    # 正式任务已核号，不走开局导航。只有领取和关闭本次单件回执两次投递，原入口已完成领后核号。
    if (ctx.stop is not stop or getattr(stop,"monthly_day",None)!=day or not getattr(stop,"monthly_attempted",False)
            or ctx.delivered!=delivered+2 or ctx.phase!=phase or state.get("battle") is not setting
            or state.get("cycle_owner")!=owner or not ctx.same_read_scope(game,epoch)
            or menu_recovery._scope(ctx)!=origin or not menu_recovery._ready(ctx)):
        incidents.signal(ctx,"blocked",text_only=True,expected="主菜单")
        raise vision.ResourcePrompt("月卡领后原任务或返回状态发生变化，未沿用旧操作")
    return True


def menu_after_monthly(ctx):
    """领后只从实际返回位置建立菜单证据。旧设置退出次数、按键许可和原图均不参与。"""
    from modules.daily_rewards import monthly
    from modules.session.preflight import arrival
    scope=combat.ReadScope(ctx)
    menu=None
    allow_route=True

    def ready(image):
        nonlocal menu
        page=vision.frame_page(image)
        menu=page if page and field.menu_title(page) else arrival.menu_labels(image)
        if menu:
            return not arrival.menu_blocker(image,page)
        if not allow_route:
            return False
        # 仅补查月卡回执流程认可的其他落点。交给公共导航后不再重启导航。
        return monthly._returned(image,vision.recognized(image).safe()) in ("城市","城中漫游","历练")

    def observe_return():
        initial=ctx._frame if ctx.can_reuse(ctx._frame) else None
        return retrying.require_view(ctx,ready,"月卡领后主菜单",initial=initial,static_until=retrying.static_window(ctx))

    image=observe_return()
    scope.check(ctx,image)
    if not menu:
        allow_route=False
        if not menu_recovery.to_menu(ctx,handoff=True):
            raise RuntimeError("月卡返回后尚未确认主菜单，未继续原导航")
        sent=ctx.delivered
        image=observe_return()
        scope.check(ctx,image,sent=sent)
    return menu,image


def _confirm_settings_exit(ctx,precise,*,first_exit=None):
    """为本轮控制器复核战斗设置的退出结果。配队模式另核两项开关，读到主菜单才返回。"""
    from modules.control import screen_guard
    # 首按后至少等 1.2 秒，且连续两帧仍处于原设置才允许再按。原十秒期限不随补发延长。
    if precise:
        from modules.combat import precision
        if not first_exit or first_exit[0] is not ctx:
            raise RuntimeError("配队返回的控制器已变化，未补发")
        _,origin,setting=first_exit

        def check_return(frame):
            # 只保留首次发送的来处和数量。旧图、开关值和按键许可都不交给下一次按键。
            try:
                origin.check(ctx,frame,sent=origin.sent+attempts)
                if (ctx.phase!="battle" or ctx.battle is not setting or not combat.precise(ctx)
                        or vars(ctx).get("_local_nav") is not None):
                    raise retrying.FrameChanged("配队设置任务发生变化，未沿用返回凭据")
            except retrying.FrameChanged as error:
                clicks.failed(ctx,"blocked",frame=frame,error=error)
                raise
    sent=time.monotonic()
    until=min(ctx.end,sent+affairs.static_limit())
    repeat_until=min(until,sent+10)  # 延长的只有只读返回，第二次 Esc 不得借此延期。
    local_at=sent+.45
    attempts=1
    previous=None
    epoch=origin.epoch if precise else ctx.focus_epoch
    delivered=origin.sent+1 if precise else ctx.delivered
    misses=0
    reread=False
    for _ in _polls(affairs.static_limit()):
        if reread:
            misses+=1
            if not affairs.wait_read(ctx,misses,deadline=until,report=False):
                break
            reread=False
        else:
            ctx.wait(.09)
        ctx.check()
        now=time.monotonic()
        if now>=until:
            break
        try:
            frame=retrying.observe(ctx)
        except vision.ResourcePrompt as error:
            if precise and isinstance(error,vision.MonthlyArrival):
                check_return(ctx._frame)
            if not collect_monthly_on_return(ctx,error,delivered=delivered):
                raise
            # 直接离开原 Esc 的补按循环，不把月卡两次送达改记成设置返回。
            return menu_after_monthly(ctx)
        if precise:
            check_return(frame)
        # 返回过场只等 1.2 秒。退出成功须取得菜单标题和第二行，缺字不能授权第二次 Esc。
        try:
            mode=None
            if frame is not None and ctx.frame_epoch==ctx.focus_epoch and vision.clear_frame(frame):
                menu=vision.fixed_page(frame,BOXES["agenda"][:3])
                title=field.menu_title(menu.safe())
                if not title and (misses or now>=local_at):
                    menu=regions(frame,"agenda")
                    title=field.menu_title(menu.safe())
                    local_at=time.monotonic()+.4
                if title:
                    from modules.session.preflight import arrival
                    if arrival.menu_blocker(frame):
                        raise vision.TimedOverlay("设置返回后的主菜单仍有提示")
                    ctx.check()
                    if frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
                        previous=None
                        continue
                    if ctx.delivered!=delivered:
                        clicks.failed(ctx,"blocked",frame=frame)
                        raise RuntimeError("设置返回期间出现其他投递，未确认主菜单")
                    if precise:
                        check_return(frame)
                    clicks.confirm(ctx,frame=frame)
                    ctx.log(f"已核实返回主菜单  ·  返回键共 {attempts} 次")
                    return menu,frame
                if now<repeat_until and now-sent>=1.2 and attempts==1 and epoch==ctx.focus_epoch and ctx.delivered==delivered:
                    page=_simple_settings(frame)
                    mode=combat.mode_row(page) if page else None
            if not mode:
                previous=None
                if misses or now-sent>=1.2:
                    clicks.failed(ctx,"read",frame=frame)
                    reread=True
                continue
            if previous is None:
                previous=mode
                continue
            if not combat.same_mode_row(previous,mode):
                clicks.failed(ctx,"unstable",frame=frame)
                previous=None
                reread=True
                continue
            if precise:
                try:
                    # 与 same_exit 使用同一布局，重新定位当帧的完整两行，不借滚动时的坐标。
                    values,_=precision._read(frame,rows=precision.ROWS)
                except precision.SettingsUnreadable as error:
                    clicks.failed(ctx,"read",frame=frame,error=error)
                    previous=None
                    reread=True
                    continue
                if not all(values.get(name)=="关" for name in precision.TARGETS):
                    clicks.failed(ctx,"wrong_view",frame=frame)
                    raise RuntimeError("战斗设置开关状态变化，未再次退出")
        except vision.TimedOverlay as error:
            clicks.failed(ctx,"read",frame=frame,error=error)
            previous=None
            reread=True
            continue
        ctx.check()
        previous=None
        if precise and origin.moved(ctx):
            # 原 Esc 已发送，平移后只允许按新帧确认菜单，旧页的补发机会失效。
            check_return(None)
            continue
        if ctx.delivered!=delivered:
            break
        if time.monotonic()>=repeat_until:
            continue
        if epoch!=ctx.focus_epoch or ctx.focus_pending.is_set() or frame is not ctx._frame:
            clicks.failed(ctx,"motion",frame=frame)
            continue
        clicks.failed(ctx,"same_page",frame=frame,same_page=True,can_repeat=False)
        if precise:
            ctx.check()
            if origin.moved(ctx) or time.monotonic()>=repeat_until:
                continue
            check_return(frame)
        try:
            if precise:
                # 提交层也要遵守首次退出后的原期限，不能因临按识别耗时而延长。
                ctx._precision_exit_deadline=repeat_until
                precision.bind_exit(ctx,frame,values)
                if not precision.exit_bound(ctx,frame) or time.monotonic()>=repeat_until:
                    raise retrying.FrameChanged("本次配队返回的原画面或时限已失效")
            else:
                ctx._local_nav=(frame,"back",None)
            # 使用原有按键前复核与松键机制，延长到 120 毫秒，跨过低帧率时的短输入间隙。
            ctx.key("esc",.12)
        except retrying.FrameChanged as error:
            # 绑定失败在按键前发生，其他投递不能当作本次返回的回执。
            clicks.failed(ctx,"motion",frame=frame,error=error)
            if not precise or ctx.delivered!=delivered:
                raise
            reread=True
            continue
        except screen_guard.NavChanged as error:
            clicks.failed(ctx,"motion",error=error)
            if ctx.delivered==delivered:
                reread=True
                continue
            # 已送达时只看退出结果，禁止把异常当成未按下。
        finally:
            ctx._local_nav=None
            if precise:
                ctx._precision_exit=ctx._precision_exit_deadline=None
            ctx._precision_read=None
        if ctx.delivered!=delivered+1:
            clicks.failed(ctx,"blocked")
            raise RuntimeError("设置补发返回没有取得唯一送达记录")
        delivered=ctx.delivered
        sent=time.monotonic()
        attempts+=1
        misses=0
        ctx.log(f"连续两帧仍在战斗设置，已第 {attempts} 次请求返回")
    clicks.failed(ctx,"timeout")
    raise menu_recovery.Unreadable("战斗设置返回连续复核后仍未确认主菜单，未打开待办")


def _first_settings_exit(ctx):
    """两项已关闭后只恢复未发的首次 Esc，不重跑滚动和配置。已发交给独立的退出回读。"""
    from modules.control import screen_guard
    from modules.combat import precision
    ticket=vars(ctx).get("_precision_exit")
    if type(ticket) is not tuple or len(ticket)!=3 or not isinstance(ticket[1],combat.ReadScope):
        incidents.signal(ctx,"blocked",frame=ctx._frame)
        raise retrying.FrameChanged("配队设置缺少本次返回依据，未按下")
    origin,setting=ticket[1],ctx.battle
    ctx._precision_exit_deadline=ctx.end
    for attempt in range(retrying.MAX_RETRIES+1):
        ctx.check()
        origin.check(ctx)
        if (ctx.phase!="battle" or ctx.battle is not setting or not combat.precise(ctx)
                or ctx._committing or ctx._watch.held.active or vars(ctx).get("_local_nav") is not None):
            raise retrying.FrameChanged("配队设置或操作阶段发生变化，未按返回")
        if attempt:
            if not retrying.wait_retry(ctx,attempt,deadline=ctx.end,report=False):
                break
            frame=retrying.observe(ctx)
            origin.check(ctx)
            if frame is None or frame is not ctx._frame:
                incidents.signal(ctx,"read",frame=frame,attempt=attempt)
                continue
            origin.check(ctx,frame)
            try:
                values,_=precision._read(frame,rows=precision.ROWS)
            except (precision.SettingsUnreadable,vision.TimedOverlay) as error:
                incidents.signal(ctx,"read",frame=frame,error=error,attempt=attempt)
                continue
            if any(values.get(name)!="关" for name in precision.TARGETS):
                incidents.signal(ctx,"wrong_view",frame=frame)
                raise RuntimeError("配队两项关闭状态已变化，未重新配置或退出")
            ctx.check()
            origin.check(ctx)
            if frame is not ctx._frame:
                incidents.signal(ctx,"motion",frame=frame)
                continue
            try:
                precision.bind_exit(ctx,frame,values)
            except retrying.FrameChanged as error:
                incidents.signal(ctx,"motion",frame=frame,error=error)
                ctx.check()
                origin.check(ctx)
                if frame is ctx._frame or not origin.moved(ctx):
                    raise
                continue
        if not precision.exit_bound(ctx,ctx._frame):
            incidents.signal(ctx,"motion",frame=ctx._frame,attempt=attempt+1)
            continue
        first_exit=(ctx,combat.ReadScope(ctx),setting)
        try:
            ctx.key("esc",.12)
        except screen_guard.NavChanged as error:
            # 看护已交出真正的临按判定帧。这里只检查本次尚未送达的按键，不用旧设置图代替。
            ctx.check()
            if ctx.delivered==origin.sent+1 and not ctx._committing and not ctx._watch.held.active:
                incidents.signal(ctx,"back",error=error,expected="主菜单")
                return first_exit
            incidents.signal(ctx,"motion",error=error,attempt=attempt+1)
            if ctx.delivered!=origin.sent or ctx._committing or ctx._watch.held.active:
                raise
            ctx._precision_exit=ctx._precision_read=None
            continue
        if ctx.delivered!=origin.sent+1:
            incidents.signal(ctx,"blocked")
            raise RuntimeError("配队设置首次返回没有取得唯一送达记录")
        return first_exit
    raise retrying.FrameChanged("配队设置首次返回多次未核实，未重发配置")


def battle_settings(ctx):
    """从已打开的战斗页继续确认本次模式，支持接手中途滚动的列表。"""
    return _battle_settings(ctx)[0]


def _battle_settings(ctx,*,inspect_only=False):
    ctx.phase="battle"
    page,frame=wait_page(ctx,combat.mode_row,"操作模式",region="mode")
    current=combat.mode_row(page)
    changed=current.text=="经典模式"
    if inspect_only and (changed or combat.precise(ctx)):
        # 尚未分配体力，不能为可能跳过的一行修改原本的操作模式或自动开关。
        menu_recovery.to_menu(ctx,handoff=True)
        return False,None
    if changed:
        # 仅允许从经典改为简化。下拉菜单选项位置跟随实际行高，不用固定坐标点开关。
        def classic(image):
            # 同页标题、操作模式和同行唯一经典模式均成立，禁止点已展开的选项或其他设置行。
            view=regions(image,"mode")
            row=combat.mode_row(view)
            if not row or not row.bounds or row.text!="经典模式" or view.dialog() or view.blocking_notice():
                return None
            return row if not combat.menu_option(view,row) else None
        def expand():
            row=None
            def locate(image):
                nonlocal row
                row=classic(image)
                return row
            image=retrying.require_view(ctx,locate,"经典模式行")
            if not row or image is not ctx._frame:
                clicks.failed(ctx,"read",frame=image)
                raise menu_recovery.Unreadable("模式下拉入口发生变化，未展开")
            with clicks.mode_row(ctx,row):
                ctx.click(row.x,row.y)
            return row
        current=combat.send_current(ctx,expand)
        ctx._mode_dropdown=(current,time.monotonic(),ctx.delivered)
        wait_page(ctx,lambda p: combat.menu_option(p,current),"简化模式选项")
        def select():
            # 只保留原模式名。每次未发重定位时都由同一张新图重新选出父行、展开项和实际字框。
            option=None
            def locate(image):
                nonlocal option
                view=vision.clear_navigation(regions(image,"mode"))
                option=combat.menu_option(view,current)
                return option
            image=retrying.require_view(ctx,locate,"简化模式选项")
            if not option or not option.bounds or image is not ctx._frame:
                clicks.failed(ctx,"read",frame=image)
                raise RuntimeError("简化模式选项已变化，未再次操作")
            ctx.click(option.x,option.y)
        combat.send_current(ctx,select)
        page,frame=wait_page(ctx,lambda p:(m:=combat.mode_row(p)) and m.text=="简化模式",
                             "复查简化模式",region="mode")
        ctx.log("已回读目标操作模式，保留该模式")
    # 辅助化解、进攻辅助和处决保持用户原偏好，不用这些开关阻断进本。
    precise=combat.precise(ctx)
    first_exit=None
    if precise:
        # 配队模式只在本轮首次需要时检查两项自动操作。下滚后不能再用顶部的旧坐标退出。
        from modules.combat import precision
        # configure 以本次实读帧为起点，自己核实模式、开关和移位，无需先无条件再拍一张。
        ctx.check()
        try:
            updated=precision.configure(ctx,page,frame)
            ctx.log("配队设置 · "+("已关闭"+"、".join(updated) if updated else "自动切人和自动大招均已关闭"))
            first_exit=_first_settings_exit(ctx)
        finally:
            ctx._precision_exit=ctx._precision_read=ctx._precision_exit_deadline=None
    else:
        wait_click(ctx,"back")
    # 只有看见目标页面后才能缓存这次设置，不能让下一阶段在错误页面上空等。
    returned=_confirm_settings_exit(ctx,precise,first_exit=first_exit)
    combat.remember(ctx,precision=precise)
    ctx.log("本轮已确认简化模式，仅同一账号和窗口复用")
    return changed,returned


def _gate_shortcuts(page,frame):
    """整页漏掉探索快捷键时，只给带有唯一开启提示的城市页补读原位快捷键。"""
    from modules.dungeon import hero
    # 辐射实验浅金背景下，整页虽读到完整“开启历练”，分数却低至 0.56。仅修正同一行同一词，
    # 不能从缺字、其他交互、多个候选或部分被路标覆盖的提示生成一个新按钮。
    weak=[t for t in page.labels if t.text=="开启历练" and position.inside(t.x,t.y,(1050,520,1235,610))]
    if (len(weak)==1 and weak[0].bounds and .5<=weak[0].confidence<=vision.PAGE_SCORE and frame.shape==(1080,1920,3)
            and not page.battle_objective() and not page.conversation_prompt() and not page.has("领取","确认","取消","放弃")):
        old=weak[0]
        # 首先补本帧实测字框，其次按同一完整文字更换留白，绝不截取固定字宽。
        label=vision.ocr_review.measured(frame,old,("开启历练",),minimum=activity_marks.READ_MIN)
        label=activity_marks.confirm_plain(frame,label)
        if label:
            page=vision.Page(tuple(label if t is old else t for t in page.labels)).safe()
    if (frame.shape!=(1080,1920,3) or page.world() or not hero.opening_prompt(page)
            or page.has("交谈","领取","取消","确认","奖励","战斗","是否","放弃",
            "进入历练","挑战中","击败所有敌人","对话","退出","消耗","暂停","点击空白")):
        return page
    # 不替换整页读数，保留原有的冲突提示。坐标有微小差异时也不要往同一个位置补入两个 Alt。
    world=vision.exploration(frame)
    if not world or not world.world() or world.indoors():
        return page
    missing=tuple(t for t in world.labels if not any(
            (t.same_detection(old) or old.same_detection(t) or t==old)
            and vision.PAGE_SCORE<old.confidence<=1 for old in page.labels))
    return vision.Page((*page.labels,*missing)).safe()


_ORDINARY_LANDINGS=frozenset(("sequence","hero","books","gear","hero_preview","book_preview",
                              "gear_preview","repeat","daily_plan"))


class EarlierReward(RuntimeError):
    """同一落点仍是前一场的领奖点，不属于本轮的入场或结算。"""


def check_earlier_reward(ctx,frame,*,distant=False,observe_only=False,waiting=False):
    """检查上一场奖励。返回真表示交互仍有漂移，调用方须丢掉本帧；确认旧奖励时仍抛出专用信号。"""
    from modules.dungeon.repeat import beacon
    try:
        if _probe_earlier_reward(ctx,frame,distant=distant,observe_only=observe_only):
            # 未领的奖励还占着原副本是正常的等待状态。只有无法留在原场等待时才交给纠错。
            if not waiting:
                incidents.signal(ctx,"wrong_view",frame=ctx._frame)
            raise EarlierReward("落点仍有上一场奖励，未代领或重新入场")
    except (beacon.PromptDrift,vision.TimedOverlay) as error:
        incidents.signal(ctx,"unstable",frame=getattr(ctx,"_frame",None),error=error)
        # 候选消失不会授权继续，调用方按传送或等沙漏的原时限重新观察。
        return True
    return False


def _probe_earlier_reward(ctx,frame,*,distant,observe_only):
    """核实快速移动后仍占着沙漏的旧奖励。distant 只在确认没有同名沙漏后检查远处光圈，不按键。"""
    from modules.dungeon.repeat import beacon
    if (vars(ctx).get("_replay_stage") or vars(ctx).get("_reward_opened")
            or (vars(ctx).get("task_id") not in _ORDINARY_LANDINGS and vars(ctx).get("task_id")!="single")
            or frame is None or not vision.exploration(frame)):
        return
    trip=vars(ctx).get("_travel_read")
    trial=vars(ctx).get("_trial_row")
    def scope():
        return ctx.game,ctx.focus_epoch,ctx.delivered,ctx.task_id,ctx.phase,vars(ctx).get("last_dungeon")
    stamp=scope()
    def unchanged(image):
        return (stamp[0] is ctx.game and stamp==scope() and image is ctx._frame
                and trip is vars(ctx).get("_travel_read") and trial is vars(ctx).get("_trial_row")
                and not vars(ctx).get("_replay_stage") and not vars(ctx).get("_reward_opened")
                and ctx.frame_epoch==ctx.focus_epoch and not ctx.focus_pending.is_set())
    if frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
        raise beacon.PromptDrift("旧奖励原帧已失效，重新观察")
    # 此处只识别旧奖励。键帽缺笔时仍由交互模块复核同行文字，本分支不发送 F。
    label=beacon.interaction(frame)
    # 实机传回旧奖励可能在五米以外，还没有 F。双帧核对同位置标记与下方光圈，不能误认普通任务路标。
    old=beacon.locate(frame) if distant and not label else None
    if not label and (not old or beacon.ring_center(frame,old) is None):
        return
    ctx.wait(.12)
    # 试跑等待期间仅补一张当前帧，不能触发教学、跳过、月卡或任何操作。
    fresh=retrying.observe(ctx) if observe_only else duel.sample(ctx)
    if fresh is None or not unchanged(fresh) or not vision.exploration(fresh):
        raise beacon.PromptDrift("旧奖励复核帧失效，丢弃原交互")
    current=beacon.locate(fresh) if old else None
    if (label and beacon.same_prompt(label,beacon.interaction(fresh)) or old and old.same_marker(current)
            and beacon.ring_center(fresh,current) is not None):
        ctx.check()
        if not unchanged(fresh):
            raise beacon.PromptDrift("旧奖励复核期间窗口变化，重新观察")
        return True
    raise beacon.PromptDrift("旧奖励标记尚未稳定，丢弃原交互")


def _same_trial_gate(frame,name):
    """在当前探索画面核对原关卡沙漏。只用于结束原地等待，不能直接据此走路、按键或选择难度。"""
    from modules.dungeon import gear, materials
    page=regions(frame,"hourglass")
    if (not page or not page.safe().world() or page.conversation_prompt()
            or page.has("领取","确认","取消","放弃","挑战失败","进入历练")):
        return False
    if name in (HERO,BOOK):
        walk,enter=("hero_walk","hero_open") if name==HERO else ("book_walk","book_open")
        return bool(field.target(page,walk) or field.target(page,enter))
    if name in gear.NAMES:
        return bool(gear._front(frame,name))
    return bool(materials.landing(page,name,frame))


def _wait_trial_gate(ctx,name):
    """普通本传送共用旧奖等待，返回可复用的落地图。只观察，不按 F、不代领、不重传。"""
    from modules.dungeon.repeat import beacon
    data=vars(ctx)
    row=data.get("_trial_row")
    trip=data.get("_travel_read")
    if (not trip or trip[2]!=name or row is not None and (row.stage!=name or ctx.task_id!="sequence")
            or ctx.task_id not in _ORDINARY_LANDINGS
            or data.get("_replay_stage") or data.get("_committing") or not clicks.navigation_clear(ctx)):
        return
    # 传送后先等探索快捷键和标志淡入。40 秒沿用材料落点的加载区间，超时仍由原导航复核。
    until=min(ctx.end,time.monotonic()+40)
    visible=None
    held=None
    next_note=None
    phase=ctx.phase
    epoch=ctx.focus_epoch
    delivered=ctx.delivered
    stable=0
    misses=0
    try:
        # 首局实测上次战斗结束后约五分钟才恢复入口，额外十五秒覆盖淡入和两次复读。
        # 只在双帧确认旧奖励后延长观察一次，不延长整单时限。每次等待仍立即响应停止与 F9。
        for _ in _polls(40+315):
            ctx.check()
            now=time.monotonic()
            if now>=until:
                break
            if trip is not ctx._travel_read or trip[2]!=name or ctx.delivered!=delivered:
                raise RuntimeError("等待沙漏时原传送状态改变，未自动移动")
            frame=retrying.observe(ctx)
            if epoch!=ctx.focus_epoch:
                epoch=ctx.focus_epoch
                stable=0
                visible=None
            if frame is not None and vision.exploration(frame):
                if visible is None:
                    visible=now
                try:
                    if held is not None and (beacon.interaction(frame) or (
                            (marker:=beacon.locate(frame)) and beacon.ring_center(frame,marker) is not None)):
                        # 之前已经是相邻帧确认的旧奖。未消失时每轮只看一次，原沙漏另行复核。
                        stable=misses=0
                        if next_note is not None and now>=next_note:
                            ctx.log(f"{name} · 旧奖励仍在，已等 {int(now-held)} 秒，继续观察入口")
                            next_note=now+30
                        ctx.wait(.8)
                        continue
                    if held is None and check_earlier_reward(ctx,frame,distant=True,observe_only=True,waiting=True):
                        stable=0
                        visible=None
                        misses+=1
                        if not affairs.wait_read(ctx,misses,deadline=until,report=False):
                            raise RuntimeError("旧奖励交互连续漂移，未自动移动")
                        continue
                except (beacon.PromptDrift,vision.TimedOverlay) as error:
                    # 横幅或 F 字样淡出时可能短暂缺笔，只补读同一落点，不重走传送。
                    incidents.signal(ctx,"read",frame=frame,error=error)
                    stable=0
                    misses+=1
                    if not affairs.wait_read(ctx,misses,deadline=until,report=False):
                        break
                    continue
                except EarlierReward:
                    misses=0
                    if held is None:
                        held=now
                        next_note=now+30
                        until=min(ctx.end,now+315)
                        ctx.phase="trial_gate_wait"
                        ctx.log(name+" · 上一场奖励还在，原地等沙漏恢复，不领取、不重传")
                    stable=0
                else:
                    # 仅同名入口的临时遮挡可留在本窗口补读。不能靠一次缺字清掉前一场奖励。
                    try:
                        # 普通入口尚未见到旧奖时，把新图直接交给原落点判据，不额外重复读关名。
                        ready=held is None and (row is None or now-visible>=2) or _same_trial_gate(frame,name)
                    except (beacon.PromptDrift,vision.TimedOverlay) as error:
                        incidents.signal(ctx,"read",frame=frame,error=error)
                        stable=0
                        misses+=1
                        if not affairs.wait_read(ctx,misses,deadline=until,report=False):
                            break
                        continue
                    ctx.check()
                    if (frame is not ctx._frame or ctx.focus_pending.is_set()
                            or epoch!=ctx.frame_epoch or epoch!=ctx.focus_epoch):
                        stable=0
                        visible=None
                        continue
                    misses=0
                    if held is None:
                        if ready:
                            return frame
                    else:
                        stable=stable+1 if ready else 0
                        if stable>=2:
                            ctx.check()
                            if (epoch==ctx.focus_epoch==ctx.frame_epoch and frame is ctx._frame
                                    and not ctx.focus_pending.is_set()):
                                ctx.log(f"{name} · 等待 {int(now-held)} 秒后已连续核实同名沙漏，继续本项")
                                return frame
                            stable=0
            else:
                stable=0
                if visible is not None and (held is not None or now-visible>=2):
                    incidents.signal(ctx,"read",frame=frame)
                visible=None
                # HUD 一度露出后可能仍有完整加载段。保留本次传送或旧奖自然消失的总时限。
                if now>=until-12:
                    misses+=1
                    if not affairs.wait_read(ctx,misses,frame=frame,deadline=until):
                        break
                    continue
            # 正常传送每 130 毫秒看一次。已确定在等旧奖励时降频到每秒约一次。
            ctx.wait(.8 if held is not None else .13)
        clicks.failed(ctx,"timeout")
        if held is not None and time.monotonic()>=until:
            # 等待期满重新核实；只有旧奖励确实仍在时才走原有的“上次奖励仍在”跳过分支。
            frame=retrying.observe(ctx)
            check_earlier_reward(ctx,frame,distant=True,observe_only=True)
        raise RuntimeError("多次观察仍未核实沙漏恢复，未自动移动")
    finally:
        if ctx.phase=="trial_gate_wait":
            ctx.phase=phase


# 导航与任务层共用同一种正常跳过结果，保留原有导入入口。
TravelUnavailable=menu_recovery.TravelUnavailable


def _no_travel(page,frame):
    """只在地图右上唯一关名和右下两个被动按钮均匹配时返回关名。未识别时返回空。"""
    from modules.dungeon import gear, material_cards
    if not page or page.has("快速移动") or not page.has("追踪","前往"):
        return None
    labels=[t.text for t in page.labels if position.inside(t.x,t.y,(1390,35,1585,100))
            and t.text in (*material_cards.NAMES,*material_cards.METHODS,*gear.NAMES)]
    if len(labels)==1 and labels[0] in material_cards.NAMES+material_cards.METHODS:
        return labels[0] if supplies.guidance_map(page,labels[0],frame) else None
    state=gear.current_map(page,frame)
    return state.name if state and not state.ready else None


def leave_map(ctx,name):
    """只从无快速移动的同名地图返回。重读标题和按钮，返回历练列表、菜单或探索页及对应帧。"""
    from modules.dungeon import gear
    ctx.check()
    if any(vars(ctx).get(k) for k in ("_payment","cost_token","_reward_opened","_replay_stage")):
        raise RuntimeError("正在核对原场奖励，未退出地图")
    # 只给未发出的返回补证。已发后若原图滞留，沿用下面的等待窗口，不再按键。
    from modules.control import screen_guard
    sent=ctx.delivered
    for frame in retrying.samples(ctx,observe_only=True):
        if frame is None or not vision.clear_frame(frame):
            continue
        try:
            page=regions(frame,"map")
            if _no_travel(page,frame)!=name:
                continue
        except vision.TimedOverlay as error:
            incidents.signal(ctx,"read",frame=frame,error=error)
            continue
        ctx.phase="gear_back" if name in gear.NAMES else "material_back"
        ctx._guidance_name=name
        if name in gear.NAMES:
            ctx._gear_read=(frame,page)
        else:
            ctx._material_read=(frame,page)
        try:
            ctx.key("esc",.055)
        except screen_guard.NavChanged as error:
            ctx.check()
            if ctx.delivered==sent:
                clicks.failed(ctx,"motion",error=error)
                continue
            clicks.failed(ctx,"back",error=error)
        finally:
            ctx._guidance_name=ctx._material_read=ctx._gear_read=None
        if ctx.delivered!=sent+1:
            raise RuntimeError("地图返回是否送达不明，未再次按键")
        ctx.log(name+" · 未开通快速移动，核对返回位置")
        # 实机从材料图返回的是历练列表。先看左上两行，再看菜单和探索，不能只读主菜单的四个图标。
        started=time.monotonic()
        until=min(ctx.end,started+affairs.static_limit())
        misses=0
        def result(view,image):
            ctx.check()
            if ctx.delivered!=sent+1:
                clicks.failed(ctx,"receipt",frame=image,pending=True)
                raise RuntimeError("地图返回期间投递已改变，未沿用返回结果")
            if image is not ctx._frame or ctx.focus_pending.is_set() or ctx.frame_epoch!=ctx.focus_epoch:
                raise vision.TimedOverlay("地图返回画面已变化，重新定位")
            return view,image
        for _ in _polls(affairs.static_limit()):
            if not misses:
                ctx.wait(.10)
            if time.monotonic()>=until:
                break
            returned=retrying.observe(ctx)
            try:
                if returned is not None and vision.clear_frame(returned):
                    title=vision.fixed_page(returned,(TODO[:4],TRAIN[:4])).safe()
                    observed=energy.agenda_title(title)
                    if not observed:
                        title,observed=agenda_header(returned)
                    # agenda_title 已区分左上两行与常驻页签并排除冲突，此处只回读，不按返回。
                    if observed=="历练":
                        energy.check_agenda_panel(returned)
                        observed=result(title,returned)
                        ctx.log("已返回历练列表，未点追踪")
                        return observed
                    from modules.session.preflight import arrival
                    menu=fixed(returned,"agenda") or arrival.menu_labels(returned)
                    if menu and not arrival.menu_blocker(returned):
                        vision.require_frame(returned)
                        return result(menu,returned)
                    if vision.exploration(returned):
                        view=scene(returned)
                        if view.world() and not view.blocking_notice():
                            return result(view,returned)
            except vision.TimedOverlay as error:
                incidents.signal(ctx,"read",frame=returned,error=error)
            else:
                if not misses and time.monotonic()-started<1.2:
                    continue
            misses+=1
            if not affairs.wait_read(ctx,misses,deadline=until,frame=returned):
                break
        break
    clicks.failed(ctx,"timeout")
    raise RuntimeError(name+"地图返回后未能确认位置，未继续按键")


def start(ctx,*,resume_settings=False):
    """识别控制器的起点并返回页面和帧。只有明确允许的试跑可识别上次保留的简化模式页。"""
    from modules.dungeon.repeat import beacon
    # 普通起点与接续都保留初读和五次渐进补读。选阶页先出现按钮时不把缺失的左上关名当作错关。
    for frame in _navigation_samples(ctx,observe_only=False):
        if frame is None:
            continue
        try:
            page=scene(frame,gate=ctx.phase!="seek")
            ctx.check()
            if frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
                incidents.signal(_evidence_controller(ctx),"motion",frame=frame)
                continue
            if page.blocking_notice() or page.has("确认","取消","放弃奖励","击败所有敌人","挑战失败","暂停中","补充精力","开启对话"):
                raise RuntimeError("有未结束的交互，未进行历练导航")
            agenda=page.heading("待办事项","历练","城中漫游",region=(65,20,255,125))
            settings_hint=page.heading("设置","操作模式","操作模式选择",region=(30,20,325,810))
            known=page.world() or field.menu_title(page) or agenda
            if resume_settings and not (known or page.has("待办事项","进入历练","快速移动","追踪")):
                # 未读到大区标题也可直接核实固定小框。仅有“设置”二字不能作为起点送给地图导航。
                settings=_simple_settings(frame)
                if settings:
                    return settings,frame
                if combat.battle_header(page) or settings_hint or page.has("设置","操作模式"):
                    continue
            if not (known or settings_hint
                    or page.has("待办事项","历练","快速移动","追踪","设置","操作模式")):
                continue
            if page.has("进入历练"):
                from modules.dungeon import material_cards, gear
                names=(HERO,BOOK,*material_cards.DESTINATIONS,*gear.NAMES,*material_cards.CASES)
                if not any(t.text in names and position.inside(t.x,t.y,(65,20,344,110)) for t in page.labels):
                    continue
            name=_no_travel(page,frame) if ctx.task_id in ("hero","books","gear","sequence","repeat","single","daily_plan") else None
            if not name:
                return _reward_page(page,frame),frame
        except (beacon.PromptDrift,vision.TimedOverlay) as error:
            incidents.signal(_evidence_controller(ctx),"read",frame=frame,error=error)
            # 仅未发送输入的读图阶段允许补帧。已决定返回地图的动作在本异常处理之外执行。
            continue
        return leave_map(ctx,name)
    incidents.signal(_evidence_controller(ctx),"route")
    raise menu_recovery.Unreadable("历练起点仍未读清，未操作")


def _reward_page(page,frame):
    """复核探索中的奖励提示，返回同帧页面。文字或位置暂未稳定时抛出可补读的提示。"""
    from modules.dungeon.repeat import beacon
    if page.has("领取奖励"):
        # 只借用探索页的 F 行判断能否开菜单。用同一帧的局部判据，避免整页残字否决已经读清的提示。
        if (not page.world() or page.conversation_prompt() or page.has("消耗","花费","点击空白区域",
                "重新挑战","历练成功","开启历练","进入历练","暂停","是否")):
            raise RuntimeError("有未结束的奖励交互，未进行历练导航")
        if not beacon.prompt(frame,page):
            raise beacon.PromptDrift("奖励提示正在显现，未打开菜单")
    return _gate_shortcuts(page,frame)


def reward_exit_ready(ctx,frame):
    """在外层战后返回的五轮额度内只核实本帧。真实确认、战斗或费用立即上交。"""
    from modules.dungeon.repeat import beacon
    if frame is None or frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
        return False
    epoch=ctx.frame_epoch
    try:
        page=scene(frame,gate=False)
        if page.blocking_notice() or page.conversation_prompt() or page.has("确认","取消","放弃奖励","击败所有敌人","挑战失败",
                "暂停中","补充精力","开启对话","进入历练","历练成功","重新挑战","点击空白区域","消耗"):
            incidents.signal(ctx,"blocked",frame=frame)
            raise RuntimeError("前一场结束状态不清，未进入下一场")
        if not page.world():
            return False
        vision.require_frame(frame)
        page=_reward_page(page,frame)
        if not field.target(page,"menu",frame):
            return False
        if not (beacon.prompt(frame,page) or beacon.locate(frame) and vision.exploration(frame)):
            return False
    except (beacon.PromptDrift,vision.TimedOverlay) as error:
        incidents.signal(ctx,"read",frame=frame,error=error)
        return False
    ctx.check()
    return epoch==ctx.focus_epoch and not ctx.focus_pending.is_set() and frame is ctx._frame


def material_card(ctx,*,quota=None):
    """进入实战锻炼地图。第一张卡的标题和前往按钮已定位，只有付费计划才需要余额。"""
    ctx.phase="books"
    from modules.control import screen_guard
    ctrl=_evidence_controller(ctx)
    page,frame=wait_page(ctx,supplies.cards,"日常筹备列表",region="materials")
    budget=_book_budget(quota)
    sent=ctx.delivered
    for current in retrying.samples(ctx,initial=frame,observe_only=True,deadline=ctx.end):
        if current is None:
            continue
        prior=vars(ctrl).get("_last_click")
        try:
            found=_book_target(ctx,current,quota,page if current is frame else None)
            if not found:
                clicks.failed(ctrl,"read",frame=current)
                continue
            view,button=found
            ctx.check()
            if budget!=_book_budget(quota) or sent!=ctx.delivered:
                raise RuntimeError("实战锻炼额度或操作已变化，未前往")
            if current is not ctx._frame or ctx.focus_epoch!=ctx.frame_epoch or ctx.focus_pending.is_set():
                continue
            game,epoch,task=ctx.game,ctx.focus_epoch,ctx.task_id
            clicks.confirm(ctrl,frame=current)
            ctx._list_read=(current,view)
            ctx.click(button.x,button.y)
        except (vision.TimedOverlay,screen_guard.NavChanged,retrying.FrameChanged) as error:
            clicks.failed(ctrl,"motion",frame=current if isinstance(error,vision.TimedOverlay) else None,error=error)
            action=vars(ctrl).get("_last_click")
            if ctx.delivered!=sent or action is not prior and not clicks.unsent(ctrl,action):
                clicks.failed(ctrl,"receipt",error=error,pending=True)
                raise RuntimeError("前往实战锻炼的投递未确认撤销，未重发") from error
            continue
        finally:
            ctx._list_read=None
        if ctx.delivered!=sent+1:
            clicks.failed(ctrl,"blocked")
            raise RuntimeError("前往实战锻炼的送达记录不唯一")
        request=_BookRequest(BOOK,button.text,quota,budget,vars(ctrl).get("_last_click"))
        ctx._panel_source=("books",request,time.monotonic(),ctx.delivered,game,epoch,task)
        ctx.log("已请求打开实战锻炼地图")
        return
    raise RuntimeError("实战锻炼卡片或本次预算不符，未前往")


def _menu_gate(page,frame):
    """仅供城市沙漏旁按 Esc。要求唯一开启提示和探索栏，不把此判据用于按 F 或进本。"""
    from modules.dungeon import gear
    if (frame.shape!=(1080,1920,3) or not page.safe().world() or page.indoors()
            or page.has("奖励","放弃","是否","确定","点击空白","已获得","再来一次","退出历练",
                        "历练成功","历练失败","战斗","花费","挑战成功") or page.battle_objective()
            or sum("开启历练" in t.text for t in page.labels)!=1):
        return None
    # 复用沙漏的唯一交互核对，包括左侧叠加任务距离时的判定，不按副本名称猜测交互。
    return gear.prompt(page)


def _gate_switch(ctx,page,frame,anchor):
    """沙漏旁只按菜单快捷键。当前页已有唯一交互时，复用探索栏，避免再扫整张场景。"""
    ctx.check()
    ctrl=_evidence_controller(ctx)
    # 复查阶段允许换到本次原窗的新位置。进入每一组后仍须在同一位置读到两帧。
    for current in _navigation_samples(ctx,initial=frame):
        epoch=ctx.focus_epoch
        if current is None or not vision.clear_frame(current):
            continue
        try:
            view=page if current is frame else scene(current,gate=False)
            if view.blocking_notice() or view.conversation_prompt() or view.has("领取","取消","确认","消耗","挑战中","放弃"):
                return False
            anchor=anchor if current is frame else field.target(view,"menu",current)
            if not anchor or not _menu_gate(view,current):
                continue
            fresh=retrying.observe(ctx)
            if (fresh is not None and vision.clear_frame(fresh) and ctx.frame_epoch==ctx.focus_epoch==epoch
                    and _menu_gate(scene(fresh,gate=False),fresh) and verify(ctx,current,anchor,"menu",fresh=fresh)):
                ctx.check()
                if (fresh is ctx._frame and ctx.frame_epoch==ctx.focus_epoch==epoch
                        and not ctx.focus_pending.is_set()):
                    return True
            incidents.signal(ctrl,"unstable",frame=fresh)
        except vision.TimedOverlay as error:
            incidents.signal(ctrl,"read",error=error)
    return False


def to_map(ctx, name, *, settings=True, initial=None, quota=None):
    """从城市、菜单或待办到指定卡片。绝不在错页重复点击，返回是否已更改模式。"""
    if name not in (HERO,BOOK):
        raise ValueError("不支持的历练名称")
    if quota is not None and quota.stage!=name:
        raise ValueError("本次预算不适用于当前副本")
    page,frame=initial if initial is not None else start(ctx)
    changed=False
    world=page.world()
    on_training=False
    if world or field.menu_title(page):
        if world:
            anchor=field.target(page,"menu",frame)
            from modules.dungeon.repeat import beacon
            if (page.conversation_prompt() or page.has("领取奖励") and not beacon.prompt(frame,page)
                    or not (_gate_switch(ctx,page,frame,anchor) if page.has("开启历练")
                            else menu_ready(ctx,frame,anchor))):
                raise RuntimeError("请先回到空闲探索画面")
            ctx.phase="menu"
            ctx.check()
            ctx.key("esc",.06)
        if settings:
            changed=simple(ctx)
        wait_click(ctx,"agenda")
        wait_click(ctx,"training")
    else:
        # 待办当前页名与可按页签是两项证据。已定位待办时让 wait_click 自己等页签，
        # 不用转场图上暂未显现的“历练”拦住后续补读。历练已展开则不再切页。
        tab=energy.agenda_title(page)
        on_training=tab=="历练"
        if not on_training:
            if not tab and not page.heading("待办事项",*energy._AGENDA_NAMES,region=(65,20,255,125)):
                incidents.signal(_evidence_controller(ctx),"wrong_view",frame=frame)
                raise menu_recovery.Unreadable("历练起点未确认城市、主菜单或待办入口")
            wait_click(ctx,"training")
    if name==HERO:
        wait_click(ctx,"hero_list")
        wait_click(ctx,"hero_card")
    else:
        if not (on_training and frame is ctx._frame and ctx.frame_epoch==ctx.focus_epoch
                and supplies.cards(page)):
            wait_click(ctx,"supplies")
        material_card(ctx,quota=quota)
    return changed


def travel(ctx, name):
    """目标名称和快速移动已在同一地图页匹配，直接点击右下按钮。未开通地点不会变成追踪。"""
    ctx.phase="hero_travel" if name==HERO else "teleport"
    def visible(page):
        """快速移动和仅可追踪都是明确的地图结果。后者不等到超时再报成缺字。"""
        return supplies.teleport(page,stage=name) or supplies.guidance_map(page,name,vars(ctx).get("_frame"))
    page,frame=wait_page(ctx,visible,name+"地图",region="map")
    if supplies.guidance_map(page,name,frame):
        leave_map(ctx,name)
        raise TravelUnavailable(name+"地图只有前往和追踪，已返回，未进本")
    return transfer(ctx,name,page,frame)


def transfer_target(frame,name):
    """仅从这帧的历练地图重建原关卡和快速移动按钮。返回同帧页面及按钮，缺字、错页或遮挡时返回空。"""
    from modules.dungeon import gear
    try:
        vision.require_frame(frame)
    except vision.TimedOverlay:
        return None
    # 地图右栏可能透过中央提示。初读和临按用同一张图补查确认、取消或登录，不拿背景按钮放行。
    from modules.session.navigation import activity_marks
    if not activity_marks._entry_clear(frame):
        return None
    page=gear.clean_page(regions(frame,"map"))
    if page is None or page.has("确认","取消","领取","前往","追踪","是否","放弃","进入历练","重新挑战"):
        return None
    # 过场可能同时残留两张地图的关名。快读也必须按整组标题排他，不能先按所求名字过滤。
    from modules.dungeon import material_cards
    names=(*material_cards.DESTINATIONS,HERO,*gear.NAMES)
    titles=[t for t in page.labels if position.inside(t.x,t.y,(1390,35,1585,100)) and t.text in names]
    controls=[t for t in page.labels if t.text=="快速移动" and position.inside(t.x,t.y,(1480,958,1750,1025))]
    if len(titles)>1 or len(controls)>1 or any(t.text!=name for t in titles):
        return None
    button=supplies.teleport(page,stage=name)
    if button and button.bounds:
        return page,button
    # 分区漏字时仅补读非行装地图，行装自有地图核实。
    if name in gear.NAMES:
        return None
    title=activity_marks.plain_label(None,names,(1360,17,1630,127),frame=frame)
    button=activity_marks.plain_label(None,("快速移动",),(1480,942,1750,1041),frame=frame)
    if not title or title.text!=name or not button:
        return None
    rest=tuple(t for t in page.labels if t not in titles and t not in controls)
    page=vision.Page((*rest,title,button)).safe()
    return (page,button) if supplies.teleport(page,stage=name) else None


def _locate_transfer(ctx,name,previous=None):
    """每轮只核实一组同名地图。失配后丢掉两帧，外层撤销临按凭据后再决定是否补读。"""
    from modules.control import screen_guard
    game,epoch=ctx.game,ctx.focus_epoch
    for _ in range(2 if previous is None else 1):
        if not screen_guard.pending_transfer(ctx):
            raise RuntimeError("传送目标或发送状态已变，未再次点击")
        frame=retrying.observe(ctx)
        try:
            found=transfer_target(frame,name) if frame is not None else None
        except vision.TimedOverlay as error:
            clicks.failed(ctx,"read",frame=frame,error=error)
            return None
        ctx.check()
        if epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
            if ctx.same_read_scope(game,epoch):
                clicks.failed(ctx,"motion",frame=frame)
                return None
            clicks.failed(ctx,"blocked",frame=frame)
            raise RuntimeError("传送前焦点改变，未再次点击")
        if not found or frame is not ctx._frame or ctx.frame_epoch!=epoch:
            clicks.failed(ctx,"read",frame=frame)
            return None
        page,button=found
        if previous is not None:
            # 两张地图均已在各自同名详情栏核准唯一快速移动键，只采用第二帧落点。
            # 真正按下前仍由控制器检查当前落点是否落在同一按钮上。
            if button.text==previous.text:
                return frame,page,button
            clicks.failed(ctx,"unstable",frame=frame)
            return None
        previous=button
    return None


def _repeat_transfer(ctx,name,prior,frame,found):
    """原地图已连续核准。只给本张地图的实测按钮一次机会，不重新选卡或切换目的地。"""
    from modules.control import screen_guard
    page,button=found
    point=button.x,button.y
    travel=ctx._travel_read=(frame,page,name)
    ctx._map_pending=(ctx.game.hwnd,ctx.game.pid,ctx.phase,name,ctx.delivered)
    try:
        def verify(image):
            # 看护在本帧已用 transfer_target 核过原关、唯一按钮和实测落点，再排除读盘过渡。
            proof=ctx._watch.proof
            return bool(proof and proof.kind=="快速移动" and proof.frame is frame and proof.target==point
                        and image is ctx._watch.review_frame and image is not frame and ctx._travel_read is travel
                        and screen_guard.pending_transfer(ctx) and not vision.loading_card(image,name))
        if screen_guard.pending_transfer(ctx):
            return clicks.retry_missed(ctx,frame,point,prior=prior,verify=verify)
        return False
    finally:
        ctx._map_pending=None


def transfer(ctx,name,page,frame):
    """仅处理同名地图上的免费传送。未发则重定位，已发仍在原图才核实一次补点。"""
    from modules.dungeon.repeat import dungeon_recovery
    from modules.control import screen_guard
    button=supplies.teleport(page,stage=name)
    if not button:
        # 上游已负责等待地图。缺少同帧同名按钮不能当作完成传送。
        clicks.failed(ctx,"wrong_view",frame=frame)
        raise menu_recovery.Unreadable("未确认同名地图与快速移动按钮，未传送")
    clicks.confirm(ctx,frame=frame)
    pending=ctx.game.hwnd,ctx.game.pid,ctx.phase,name,ctx.delivered
    origin=combat.ReadScope(ctx)
    owner=menu_recovery._scope(ctx)
    travel=ctx._travel_read=(frame,page,name)
    for attempt in range(retrying.MAX_RETRIES+1):
        ctx.check()
        if attempt and not retrying.wait_retry(ctx,attempt,deadline=ctx.end,report=False):
            raise menu_recovery.Unreadable("快速移动定位超时，未发送")
        origin.check(ctx)
        if (owner!=menu_recovery._scope(ctx) or travel is not ctx._travel_read
                or pending!=(ctx.game.hwnd,ctx.game.pid,ctx.phase,name,ctx.delivered)):
            clicks.failed(ctx,"blocked")
            raise RuntimeError("传送目标、窗口或发送状态已变，未再次点击")
        if attempt or origin.moved(ctx) or frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
            # 名称只约束重新查找的原关，不能让旧图、按钮或上一组的首帧参与定位。
            frame=page=button=None
            travel=ctx._travel_read=(None,None,name)
        ctx._map_pending=pending
        try:
            if screen_guard.pending_transfer(ctx):
                located=_locate_transfer(ctx,name,previous=button if button and button.bounds else None)
                if not located:
                    continue
                frame,page,button=located
            elif not button or not button.bounds:
                raise RuntimeError("传送阶段不再允许重定位，未发送")
            origin.check(ctx,frame)
            travel=ctx._travel_read=(frame,page,name)
            previous=vars(ctx).get("_last_click")
            try:
                ctx.click(button.x,button.y)
            except screen_guard.NavChanged as error:
                clicks.failed(ctx,"motion",error=error,attempt=attempt+1)
                ctx.check()
                action=vars(ctx).get("_last_click")
                if (action is previous or not clicks.unsent(ctx,action) or action.point!=(button.x,button.y)
                        or ctx.delivered!=pending[-1] or not screen_guard.pending_transfer(ctx)):
                    raise
                continue
            if ctx.delivered!=pending[-1]+1:
                clicks.failed(ctx,"blocked")
                raise RuntimeError("快速移动发送状态不明，未重复点击")
            break
        finally:
            ctx._map_pending=None
    else:
        clicks.failed(ctx,"timeout")
        raise menu_recovery.Unreadable("快速移动连续核对未稳定，未发送")

    # 复用原三张观察及渐进回读。暗场、读盘、缺字、弹窗和切窗都令补点失效，抵达另由沙漏或落点核实。
    prior=vars(ctx).get("_last_click")
    retry=bool(prior and prior is not previous and prior.phase==ctx.phase and prior.before==pending[-1]
               and prior.sent_at and not prior.retries and not clicks.delivery_unknown(ctx))
    same_map=None
    misses=0
    for index in range(3+retrying.MAX_RETRIES):
        if not misses:
            ctx.wait(.78 if not index else .30)
        elif not retrying.wait_retry(ctx,misses,deadline=ctx.end,report=False):
            break
        frame=retrying.observe(ctx)
        found=None
        try:
            page=fixed(frame,"map") if frame is not None else None
            still_here=page and supplies.teleport(page,stage=name)
            if frame is not None and not still_here:
                page=regions(frame,"map")
                still_here=supplies.teleport(page,stage=name)
            if retry and still_here:
                if (ctx._travel_read is not travel or prior is not vars(ctx).get("_last_click")
                        or origin.moved(ctx) or owner!=menu_recovery._scope(ctx) or prior.before+1!=ctx.delivered
                        or frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set()
                        or vision.loading_card(frame,name)):
                    retry=False
                elif ctx.last_frame>=prior.sent_at+1.2:
                    found=transfer_target(frame,name)
                    if not found:
                        retry=False
        except vision.TimedOverlay as error:
            retry=False
            clicks.failed(ctx,"read",frame=frame,error=error)
            misses+=1
            continue
        if not still_here:
            try:
                dungeon_recovery.check_return(ctx,name,initial=frame)
                landed=_wait_trial_gate(ctx,name)
                action=vars(ctx).get("_last_click")
                if (landed is not None and action and action.sent_at and action.phase==ctx.phase):
                    ctx.log(f"{name} · 从快速移动到入口可用共 {time.monotonic()-action.sent_at:.1f} 秒")
                return landed
            except menu_recovery.Unreadable as error:
                clicks.failed(ctx,"read",error=error,pending=True)
                raise RuntimeError("已发送快速移动，原落点仍未核实，不重传") from error
        if found:
            if same_map is not None and same_map is not frame:
                retry=False
                same_map=None
                if _repeat_transfer(ctx,name,prior,frame,found):
                    ctx.log(f"{name} · 原地图快速移动已补点，核实落点")
            else:
                same_map=frame
        if index>=2 or misses:
            if not misses:
                if vars(ctx).get("_last_click") is prior and not getattr(prior,"failed",False):
                    # 仍在等待完整双帧，是否能补点由本次重定位和公共层最终裁定。
                    clicks.failed(ctx,"same_page",frame=frame,same_page=True)
                ctx.log(f"{name} · 快速移动已送达，正在核实地图和落点")
            misses+=1
    clicks.failed(ctx,"timeout")
    raise RuntimeError(name+"的快速移动已发送，仍未核实离图，保留现场")


def menu_stable(ctx,menu,image,*,returning=False):
    """同一组只取菜单和一张相邻帧，整组不清才分轮补读。"""
    from modules.session.preflight import arrival
    for current in _navigation_samples(ctx,initial=image):
        epoch=ctx.focus_epoch
        if current is None:
            continue
        try:
            view=menu if current is image else fixed(current,"agenda") or regions(current,"agenda")
            if not view:
                continue
            if view.safe().blocking_notice() or view.has("确认","取消","领取","放弃","点击空白区域"):
                return False
            target=field.menu_title(view)
            if not target:
                view=arrival.menu_labels(current)
                target=field.menu_title(view) if view else None
            if target:
                fresh=retrying.observe(ctx)
                # 设置退层只发 Esc，不点击待办。复核两排菜单与遮挡，无需待办按钮的可点击字框。
                if (fresh is not None and epoch==ctx.frame_epoch==ctx.focus_epoch
                        and (arrival.verified_menu(fresh) if returning
                             else verify(ctx,current,target,"agenda",fresh=fresh))):
                    ctx.check()
                    if (fresh is ctx._frame and ctx.frame_epoch==ctx.focus_epoch==epoch
                            and not ctx.focus_pending.is_set()):
                        return True
                incidents.signal(_evidence_controller(ctx),"unstable",frame=fresh)
        except vision.TimedOverlay as error:
            incidents.signal(_evidence_controller(ctx),"read",error=error)
    return False


def gate_mode(ctx,page,frame,name):
    """本次运行直接从沙漏或地图接手时，开战前同样只检查一次简化模式。返回重新核实的沙漏帧。"""
    if not combat._identity(ctx) or combat.confirmed(ctx):
        return page,frame
    walk,activate=("hero_walk","hero_open") if name==HERO else ("book_walk","book_open")
    # 只读补齐同名沙漏和菜单快捷栏。不得把别的关名、领奖交互或战斗视作临时漏字。
    for current in _navigation_samples(ctx,initial=frame):
        epoch=ctx.focus_epoch
        if current is None:
            continue
        try:
            view=page if current is frame else scene(current)
            if view.blocking_notice() or view.has("领取","确定","取消","对话","消耗","击败所有敌人"):
                incidents.signal(ctx,"blocked",frame=current)
                raise RuntimeError("沙漏附近有其他交互，未打开设置")
            if not (field.target(view,walk) or field.target(view,activate)):
                continue
            anchor=field.target(view,"menu",current)
            if not anchor:
                continue
            fresh=retrying.observe(ctx)
            if (fresh is not None and fresh is ctx._frame and epoch==ctx.frame_epoch==ctx.focus_epoch
                    and not ctx.focus_pending.is_set() and verify(ctx,current,anchor,"menu",fresh=fresh)):
                break
            incidents.signal(ctx,"unstable",frame=fresh)
        except vision.TimedOverlay as error:
            incidents.signal(ctx,"read",error=error)
    else:
        raise RuntimeError("未确认同名沙漏与探索快捷键，未输入")
    ctx.phase="menu"
    ctx.key("esc",.06)
    _,(menu,image)=_open_battle(ctx)
    sent=ctx.delivered
    try:
        stable=menu_stable(ctx,menu,image,returning=True)
    except vision.ResourcePrompt as error:
        if not collect_monthly_on_return(ctx,error,delivered=sent):
            raise
        # 两帧复核若被新卡打断，丢弃整组，不能拿领前菜单和领后画面拼成稳定证据。
        menu,image=menu_after_monthly(ctx)
        stable=menu_stable(ctx,menu,image,returning=True)
    if not stable:
        raise RuntimeError("主菜单标志发生变化，未继续")
    # 配队核实后阶段还可能是 battle。回沙漏必须按主菜单返回，再由看护复读本帧菜单。
    ctx.phase="back"
    ctx.key("esc",.06)
    return wait_page(ctx,lambda p:field.target(p,walk) or field.target(p,activate),
                     name+"沙漏复查",region="hourglass")


def book_marker(frame):
    """双框核对四米书形，并检查实测交互列。出现新 F、关名或其它提示时禁止按旧方向移动。"""
    vision.require_frame(frame)
    page=distance_book(frame,vision.exploration(frame))
    marker=tracked(page)
    if not marker:
        return False
    # 书形偏到右下角时，四米本身会进入交互排除区。仅排除同一实测框，保留其它字和重名项。
    column=vision.Page(vision.measured_labels(frame,(1000,475,1540,705))).safe()
    return not column.without_controls(marker).labels


def _book_step(ctx,frame,travel,epoch,*,origin=None):
    """核实本次传送后的沙漏，最多走一次。提示先出现就交给开启逻辑，未发的旧意图才可再判断。"""
    from modules.control.screen_guard import NavChanged
    seen=0
    sent=ctx.delivered
    # 只沿用同一笔已发传送。纯平移后书形必须从两张新图重建，真实换焦仍只认明确关名。
    observed_epoch=epoch
    for current in retrying.samples(ctx,initial=frame,observe_only=True,notify_after=2):
        if current is None or ctx.frame_epoch!=ctx.focus_epoch or current is not ctx._frame:
            incidents.signal(ctx,"read",frame=current)
            seen=0
            continue
        try:
            view=regions(current,"hourglass")
            if field.target(view,"book_open"):
                return view,current
            named=field.target(view,"book_walk")
            if observed_epoch!=ctx.focus_epoch:
                seen=0
                observed_epoch=ctx.focus_epoch
            valid=(not named and travel is not None and travel is vars(ctx).get("_travel_read")
                   and travel[2]==BOOK and (ctx.focus_epoch==epoch or origin is not None
                   and ctx.same_window_after_shift(origin,epoch)) and book_marker(current))
            seen=seen+1 if valid else 0
            if not named and seen<2:
                if not valid:
                    incidents.signal(ctx,"read",frame=current)
                continue
            # 标志只覆盖这一次按键，看护会在临按时独立复核，禁止走普通探索兜底。
            ctx.phase="book_walk"
            ctx._book_step=(current,ctx.focus_epoch,None if named else travel)
            ctx.log("实战锻炼 · 已核对沙漏名称" if named else "实战锻炼 · 已双帧核对四米书形")
            ctx.key("forward",.72)
            break
        except (NavChanged,vision.TimedOverlay) as error:
            clicks.failed(ctx,"motion",frame=current if isinstance(error,vision.TimedOverlay) else None,error=error)
            if ctx.delivered!=sent:
                break
            seen=0
        finally:
            ctx._book_step=None
    else:
        clicks.failed(ctx,"timeout")
        raise menu_recovery.Unreadable("多次核对仍未找到实战锻炼书形、名称或开启提示，未移动")
    if ctx.delivered!=sent+1:
        clicks.failed(ctx,"receipt",pending=True)
        raise RuntimeError("未核实实战锻炼前进的唯一送达，未重走")
    # 已前进的结果只能等本次同名提示，不能由 route 再传送、再走一次。
    return wait_page(ctx,lambda p:field.target(p,"book_open"),"实战锻炼名称和开启提示",
                     timeout=8,region="hourglass",missing=RuntimeError)


def reach(ctx,name,initial=None,*,preview=False):
    """从当前页面到选阶。仅英雄入口没有发出 F 时，允许从已核实的城市重新定位一次。"""
    from modules.dungeon import gear
    try:
        return _reach_once(ctx,name,initial,preview=preview)
    except gear.GatePromptMissing as error:
        if name!=HERO:
            clicks.failed(ctx,"read",error=error)
            raise RuntimeError("已到原沙漏，未确认开启提示，未重复传送或前进") from error
    try:
        return _relocate_hero(ctx,name,preview)
    except menu_recovery.Unreadable as error:
        clicks.failed(ctx,"read",error=error)
        raise RuntimeError("英雄沙漏已尝试重新定位，未再次退回待办") from error


def _relocate_hero(ctx,name,preview):
    """仅在英雄未按 F 时接一次原地重定位，失败不交整段导航重试。"""
    from modules.dungeon import gear, locating
    # 走到圈边、角色滑过沙漏等情况，都放弃旧方向。必须从实时探索页重新确认，不能重发已按过的交互。
    page,frame=start(ctx)
    if (not page.world() or page.conversation_prompt() or page.has("领取","消耗","挑战中","放弃")
            or locating.other_gate_action(page)):
        raise RuntimeError("当前不在空闲探索页，未再次前进")
    if field.target(page,"hero_open") and gear.opening_text(frame):
        return gear.open_gate(ctx,name,page,frame)
    ctx.log("英雄沙漏未等到开启提示，正在从待办重新定位，不重复按 F")
    to_map(ctx,name,settings=not preview,initial=(page,frame))
    return _reach_once(ctx,name,(None,None),preview=preview)


def _reach_once(ctx,name,initial,*,preview):
    """执行一段明确的历练导航。前进只按一次，等待开启和等待选阶严格分开。"""
    from modules.dungeon import gear
    from modules.control import screen_guard
    walk,activate=("hero_walk","hero_open") if name==HERO else ("book_walk","book_open")
    advanced=False
    page,frame=initial if initial is not None else start(ctx)
    # 战斗返回或中断后人物可能站在圈外，标题可见不代表方向和距离与传送落点相同。
    # 仅在同名交互已出现时直接使用。否则从待办核实目标，传送到已测起点再走。
    if (name==HERO and page is not None and page.world() and field.target(page,walk)
            and not field.target(page,activate)):
        ctx.log("已看见英雄的道路，未在交互范围，从待办重新定位")
        to_map(ctx,name,settings=not preview,initial=(page,frame))
        page=None
    if (page is not None and name==HERO and field.target(page,"hero_list")
            and activity_marks.plain_label(page,(HERO,),(780,300,890,347),frame=frame)):
        wait_click(ctx,"hero_card")
        page=None
    transferred=page is None or bool(supplies.teleport(page,stage=name))
    if transferred:
        origin,epoch=ctx.game,ctx.focus_epoch
        previous_trip=vars(ctx).get("_travel_read")
        landed=travel(ctx,name)
        trip=vars(ctx).get("_travel_read")
        # 只有当前函数刚刚复核过实战锻炼和快速移动，才允许用替代路标走一步。外部传入的四米提示无效。
        allow_track=(name==BOOK and trip is not None and trip is not previous_trip and trip[2]==BOOK
                     and ctx.same_read_scope(origin,epoch) and (preview or combat.confirmed(ctx)))
        from modules.dungeon.repeat import dungeon_recovery
        page,frame=wait_page(ctx,lambda p: field.target(p,walk) or field.target(p,activate)
                             or allow_track and ctx.same_window_after_shift(origin,epoch) and tracked(p),
                             name+"沙漏",timeout=35,region="hourglass",missing=RuntimeError,
                             initial=dungeon_recovery.landing_frame(ctx,name) if vars(ctx).get("_replay_stage") else landed)
    try:
        if transferred and allow_track and tracked(page):
            page,frame=_book_step(ctx,frame,trip,epoch,origin=origin)
            advanced=True
        if not preview:
            page,frame=gate_mode(ctx,page,frame,name)
        if not advanced and name==BOOK and field.target(page,walk):
            page,frame=_book_step(ctx,frame,None,ctx.focus_epoch)
            advanced=True
    except menu_recovery.Unreadable as error:
        if not transferred and not advanced:
            raise
        clicks.failed(ctx,"read",error=error,pending=True)
        raise RuntimeError("已传送或前进，未读清原沙漏，不重走导航") from error
    if not advanced and field.target(page,walk):
        ctx.phase=walk
        sent=ctx.delivered
        # 未按下前只重读同名沙漏。发过 W 后只等新提示，不再套一组页面等待。
        for current in retrying.samples(ctx,initial=frame,observe_only=True):
            if current is None:
                continue
            try:
                if current is not frame:
                    if check_earlier_reward(ctx,current,observe_only=True):
                        continue
                    page=gear.gate_page(regions(current,"hourglass"),current)
                if field.target(page,activate):
                    frame=current
                    break
                marker=field.target(page,walk)
                if not marker:
                    continue
                # 同名沙漏临按重读。若开启提示先出现，直接交回交互阶段，不能再补走一步。
                latest=retrying.observe(ctx)
                view=gear.gate_page(regions(latest,"hourglass"),latest) if latest is not None else None
                if not view or latest is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
                    clicks.failed(ctx,"read",frame=latest)
                    continue
                if field.target(view,activate):
                    page,frame=view,latest
                    break
                found=field.target(view,walk)
                if not found or found.text!=marker.text:
                    clicks.failed(ctx,"motion",frame=latest)
                    continue
                ctx.key("forward",.72)  # 仅本次传送落点，沿用已实测的前进时长。
                break
            except (screen_guard.NavChanged,retrying.FrameChanged,vision.TimedOverlay) as error:
                clicks.failed(ctx,"motion",error=error)
                if ctx.delivered!=sent:
                    break
        else:
            raise gear.GatePromptMissing(name+"重新定位失败，未移动")
        if ctx.delivered not in (sent,sent+1):
            clicks.failed(ctx,"receipt",pending=True)
            raise RuntimeError("英雄沙漏前进送达数异常，未重复移动")
        if ctx.delivered!=sent or not field.target(page,activate):
            page,frame=wait_page(ctx,lambda p:field.target(p,activate),"开启历练",timeout=8,
                                 region="hourglass",missing=gear.GatePromptMissing)
    button=field.target(page,activate)
    if not button:
        raise RuntimeError("沙漏名称不符，未按交互键")
    # 手法和实战锻炼使用与其他副本相同的「开启历练」文字，不再要求 F 键帽颜色稳定。
    return gear.open_gate(ctx,name,page,frame)


def navigate(ctx, name, *, from_city=False, tier=None, quota=None, preview=False):
    """仅对入场前的当前关卡重找入口。已入场的战斗和奖励由上层接管，沿用原预算和指定阶数。"""
    return menu_recovery.route(ctx,lambda:_navigate(ctx,name,from_city=from_city,tier=tier,
                                quota=quota,preview=preview),stage=name)


def _navigate(ctx, name, *, from_city=False, tier=None, quota=None, preview=False):
    """支持从城市、地图、沙漏或选阶页接入。预览到选阶即停，实际进本复查阶数与余额。"""
    if name not in (HERO,BOOK):
        raise ValueError("不支持的历练")
    if tier is not None:
        tiers.validate(tier)
    if quota is not None and (name!=quota.stage or preview or tier not in (None,0,quota.tier) and quota.tier is not None):
        raise ValueError("本次预算与目标副本、阶数或预览不符")
    if quota is not None and quota.tier is not None:
        tier=quota.tier
    ctx.log("正在定位"+name+"  ·  "+tiers.title(1 if tier is None else tier))
    # 仅不领奖的简化试跑可从先前保留的原设置页继续。重新核对模式，既不接管战局也不重复进本。
    resume=(not preview and quota is None and not ctx.paid and not combat.precise(ctx)
            and ctx.task_id in ("sequence","hero","books") and bool(combat._identity(ctx)))
    page,frame=start(ctx,resume_settings=resume)
    if resume and (mode:=combat.mode_row(page)) and mode.text=="简化模式":
        ctx.log("试跑从原战斗设置页继续，先重新核对简化模式和主菜单")
        _,(page,frame)=_battle_settings(ctx)
    # 试跑或单次挑战可能紧接日常，从待办返回后仍核对本轮简化模式。
    if not preview and not combat.confirmed(ctx) and tier is not None:
        from modules.combat import lineup
        page,frame=lineup.leave_agenda(ctx,page,frame)
    entry="hero_enter" if name==HERO else "book_enter"
    if (not preview and not from_city and tier is not None and page.has("进入历练")
            and combat._identity(ctx) and not combat.confirmed(ctx)):
        # 独立进程接手已选页面，若首次启动还没核实简化模式，先回同一沙漏，之后重新选择目标档。
        from modules.combat import lineup
        page,frame=lineup.leave_preview(ctx,name,page,frame)
    if from_city:
        # 完整演示只允许从未开战的一阶选择页返回一次，或从城市/主菜单开始。绝不退出战斗和结算。
        if name!=HERO:
            raise RuntimeError("完整演示仅用于英雄的道路")
        if page.has("进入历练"):
            old=field.target(page,entry,frame)
            if not old or page.has("放弃","再来一次","退出历练","领取"):
                raise RuntimeError("不在可返回的一阶选择页，未退出")
            def same_entry(fresh):
                current=tiers.entry_page(fresh,name)
                return bool(current and not current.has("放弃","再来一次","退出历练","领取")
                            and field.target(current,entry,fresh))
            retrying.require_view(ctx,same_entry,"一阶历练选阶页")
            # 从上次演示留下的选阶页接手时，按同一选阶页复核，随后才回到主菜单。
            ctx.phase=entry
            ctx.key("esc",.06)
            ctx.log("已退出上次未点击的一阶选阶页，重新从城市开始")
            page,frame=wait_page(ctx,lambda p:p.world() or field.menu_title(p),"城市探索",region="agenda")
        if not (page.world() or field.menu_title(page)):
            raise RuntimeError("请从城市或主菜单开始完整演示")
        # 只看难度时不读取或修改操作模式。正式运行只复用本轮同号、同窗口的首次核验。
        to_map(ctx,name,settings=not preview,initial=(page,frame),quota=quota)
        page,frame=reach(ctx,name,(None,None),preview=preview)
    elif not page.has("进入历练"):
        walk,activate=("hero_walk","hero_open") if name==HERO else ("book_walk","book_open")
        if not (supplies.teleport(page,stage=name) or field.target(page,walk) or field.target(page,activate)
                or (name==HERO and field.target(page,"hero_list")
                    and activity_marks.plain_label(page,(HERO,),(780,300,890,347),frame=frame))):
            to_map(ctx,name,settings=not preview,initial=(page,frame),quota=quota)
            page,frame=None,None
        page,frame=reach(ctx,name,(page,frame),preview=preview)
    ctx.phase=entry
    # 未指定参数的旧接口保持严格一阶。正式入口总传入显式难度，从左侧读锁后再复查。
    if tier is not None:
        # 动画期间可能先出现标题，锁图标由 select 的局部轮询确认，不重复整页读取。
        from modules.dungeon import gear, material_cards
        names=(*material_cards.DESTINATIONS,HERO,*gear.NAMES)
        if any(t.text in names and t.text!=name and position.inside(t.x,t.y,(80,20,231,92))
               for t in page.labels):
            clicks.failed(ctx,"wrong_view",frame=frame)
            raise RuntimeError("当前历练与所选副本不同，没有进入")
        # 标题尚未出现时沿用 tiers.stable 的原额度。它会在选阶前核实原关名、阶数与入场按钮。
        page,frame,tier=tiers.select(ctx,name,tier,page,frame)
    else:
        tier=1
    if preview:
        return tier
    if quota is not None:
        quota.pin(name,tier)
    # 实战锻炼和英雄的道路同样会先出现标题、后显示标价。复用同名同阶局部补读，避免再从整页起点查找。
    # 旧的一阶入口也须左侧确实高亮一阶；不会因右侧仍残留旧文字就按下。周本有其独立入口。
    from modules.dungeon import materials
    # 与材料、行装共用同一份入场补读额度，_enter 只将明确未发的撤销交还原关。
    materials.enter_selected(ctx,name,tier,page,frame,quota)
    # 仅在实际入场操作发出后报告具体档位。最高已解锁是用户偏好，不能当作实测结果。
    ctx.log(f"已选择{name}{tiers.title(tier)}，已发出进本操作")
    return tier


# 低精力时的免费进本提示与付费面板不同，位置取自实测 18/240 的二阶实战锻炼。
PRACTICE_POINT=(1132,640)
PRACTICE_TEXT="当前精力不足，结束后无法获得奖励，是否开启历练"
# 只有本次同步 click 可用这份入场截止。重定位会更换原帧和请求，不能续期。
_practice_request=ContextVar("practice_request",default=None)


@dataclass(frozen=True,eq=False)
class _PracticeRequest:
    controller:object
    frame:object
    point:tuple
    sent:int
    until:float

    def current(self,ctx,action):
        """末次发送检查只读本次调用的内存标记，不重读画面。"""
        return (_practice_request.get() is self and ctx is self.controller and ctx._frame is self.frame
                and action is not None and action is vars(ctx).get("_last_click")
                and action.phase==ctx.phase=="practice_unpaid" and action.point==self.point
                and action.before==ctx.delivered==self.sent)


def practice_request(ctx,action):
    """移动前只给同一控制器的本次未发确认提供原截止，读页本身无需凭据。"""
    request=_practice_request.get()
    if request is None or not request.current(ctx,action) or not time.monotonic()<request.until:
        from modules.control.evidence import NavChanged
        raise NavChanged("无奖励挑战的原画面或入场时限已变化，未确认")
    return request


def practice_point(frame,point=None):
    """仅认完整无奖声明与同层唯一右侧确认。按钮底色随实测确认文字移动。"""
    if getattr(frame,"shape",None)!=(1080,1920,3):
        return None
    prompt=vision.local_label(frame,(PRACTICE_TEXT,PRACTICE_TEXT.replace("，",",")),(644,493,1275,568))
    if not prompt:
        return None
    accept=vision.local_label(frame,("确认",),(1085,603,1186,674))
    if not accept or not (accept.x>prompt.x and accept.y>prompt.y):
        return None
    # 同一对话框的右键位于说明右半侧下方，不能拿层外或下面一行的确认替代。
    l,t,r,b=prompt.bounds
    if not (prompt.x<accept.x<r and b<accept.y<=b+max(130,4*(b-t))):
        return None
    # 底层的无奖声明可能在另一层提示后仍可见。只扣除同一正文、实测右键及属于本层的标题和左键。
    layer=vision.Page(vision.measured_labels(frame,(420,210,1490,900))).safe()
    # 两次同帧检测的逗号可能分别为全、半角。必须仍是完整原文和相交的实测字框。
    from dataclasses import replace
    body=[item for item in layer.labels if item.text.replace(",","，")==PRACTICE_TEXT
          and prompt.same_detection(replace(item,text=prompt.text))]
    if len(body)>1:
        return None
    own=[body[0] if body else prompt,accept]
    for item in layer.labels:
        if (item.text=="取消" and vision.PAGE_SCORE<item.confidence<=1 and l<item.x<prompt.x
                and item.bounds[2]<accept.bounds[0]
                and max(item.bounds[1],accept.bounds[1])<min(item.bounds[3],accept.bounds[3])):
            own.append(item)
        elif (item.text=="提示" and vision.PAGE_SCORE<item.confidence<=1 and item.bounds[3]<=t
                and item.bounds[0]<=prompt.x<item.bounds[2]):
            own.append(item)
    if len({v.text for v in own})!=len(own):
        return None
    rest=layer.without_controls(*own)
    if (rest.blocking_notice() or rest.has("是否","请确认","支付","购买","领取奖励","消耗精力","放弃奖励",
                                          "使用药剂","补充精力","重新挑战","登录","验证")):
        return None
    # 实测浅色按钮的左半侧取底色，避开确认文字。字框随字号变化时按实际左缘截取。
    # 按钮已在原区域内独立定位，不再对字心套第二个固定点平移门槛。
    left=accept.bounds[0]
    l=max(0,accept.x-(PRACTICE_POINT[0]-1029))
    r=min(left,accept.x-(PRACTICE_POINT[0]-1082))
    t=max(0,accept.y-(PRACTICE_POINT[1]-614))
    b=min(frame.shape[0],accept.y+(654-PRACTICE_POINT[1]))
    if r-l<(1082-1029)//2 or b<=t:
        return None
    if frame[t:b,l:r].mean()<130:
        return None
    if point is None:
        return accept.x,accept.y
    # 临按只检查原物理点仍在当前同一确认文字内，不能把搜索区当作许可区。
    request=_practice_request.get()
    if request is not None and not time.monotonic()<request.until:
        return None
    l,t,r,b=accept.bounds
    return point if l<=point[0]<r and t<=point[1]<b else None


def practice_offer(frame):
    """无奖励进本的只读判页，实际点击和看护复用同一定位。"""
    return practice_point(frame) is not None


def _watch_unpaid(ctx,until):
    """只观察这一次已送达的无奖励确认。不能退回选阶或变成有奖挑战。"""
    from modules.dungeon import click_result
    def valid():
        return (not ctx.paid and not ctx.claim_attempted and not vars(ctx).get("check_unpaid")
                and not vars(ctx).get("_payment") and not vars(ctx).get("cost_token")
                and not getattr(ctx.run_record,"pending",None) and time.monotonic()<until)

    def locate(image):
        return practice_point(image) if valid() else False

    @contextmanager
    def bind(controller,frame,point,deadline):
        request=_PracticeRequest(controller,frame,point,controller.delivered,min(until,deadline))
        token=_practice_request.set(request)
        try:
            def verify(image):
                # 公共看护刚用这张图核过完整无奖声明与实测按钮，不必再识一次。
                proof=controller._watch.proof
                return bool(valid() and request.current(controller,controller._watch.pending_click())
                            and proof and proof.target==point and getattr(proof,"request",None) is request
                            and image is controller._watch.review_frame and time.monotonic()<request.until)
            yield point,verify
        finally:
            _practice_request.reset(token)

    ctx._admission_review=click_result.AdmissionReview(ctx,locate,bind)


def entry_point(frame,button=None,*,point=None):
    """本函数只给进入历练定位，原关、选择阶数和预算仍由上游与临按看护确认。"""
    if frame is None or button is not None and button.text!="进入历练":
        return None
    # 与 supplies.entry_offer 和临按 ENTRY_BOX 使用同一原区，复核不能截短左右两端。
    region=(1490,956,1810,1025)
    label=activity_marks.plain_label(None,("进入历练",),region,frame=frame)
    if not label:
        if sum(t.text=="进入历练" for t in vision.measured_labels(frame,region))>1:
            return None
        # 局部检测把装饰并入按钮时，用同帧整页的唯一完整原文和边界补证。
        label=activity_marks.plain_label(vision.recognized(frame).safe(),("进入历练",),region,frame=frame)
    if not label or not label.bounds or (button is not None and button.bounds and not label.same_detection(button)):
        return None
    if point is None:
        if not button or not button.bounds:
            return label.x,label.y
        # 字框抖动时共同内区才同时属于这两次同帧检测，不能直接取其中任意一框的中心。
        l,t,r,b=label.bounds
        x,y,u,v=button.bounds
        point=((max(l,x)+min(r,u))//2,(max(t,y)+min(b,v))//2)
    # 周本原读与公共局部读可能有轻微框心差异。原点须仍同时落在本帧实际检测的两份文字内。
    for actual in (label,button):
        if actual is not None:
            if not actual.bounds:
                return None
            l,t,r,b=actual.bounds
            if not (l<=point[0]<r and t<=point[1]<b):
                return None
    return point


def start_unpaid(ctx,*,deadline=None):
    """进本已经发出。仅在本次无奖励声明仍成立时重定位未发确认，绝不重走进本。"""
    from modules.control.evidence import NavChanged
    until=ctx.end if deadline is None else min(deadline,ctx.end)
    if (vars(ctx).get("paid") or vars(ctx).get("task_id") not in ("books","hero","gear","sequence")
            or not vars(ctx).get("check_unpaid") or vars(ctx).get("_payment") or time.monotonic()>=until):
        return False
    initial=ctx._frame
    try:
        point=practice_point(initial)
    except vision.TimedOverlay as error:
        # 仍在原入场观察窗，交还下一张战斗或声明图，不提前消耗确认机会。
        incidents.signal(ctx,"read",frame=initial,error=error)
        return False
    if not point:
        return False
    ctx.check()
    if time.monotonic()>=until:
        incidents.signal(ctx,"timeout",frame=initial,sent_count=0)
        return False
    if initial is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
        incidents.signal(ctx,"motion",frame=initial)
        return False
    entry=vars(ctx).get("_last_click")
    if entry and not entry.finished:
        # 先核上一步进入的真实送达。已核销或没有在途点击时不能凭空要求一张新回执。
        if (entry.phase not in ("gear_enter","material_enter","book_enter","hero_enter","book_again")
                or clicks.delivery_unknown(ctx) or not clicks.confirm(ctx,frame=initial)):
            clicks.failed(ctx,"receipt",frame=initial,pending=True,can_repeat=False)
            return False
    ctx.phase="practice_unpaid"
    ctx.check_unpaid=False
    scope=combat.ReadScope(ctx)
    original=menu_recovery._scope(ctx)
    for attempt in range(retrying.MAX_RETRIES+1):
        if time.monotonic()>=until or attempt and not retrying.wait_retry(ctx,attempt,deadline=until,report=False):
            break
        ctx.check()
        scope.check(ctx)
        if (ctx.paid or menu_recovery._scope(ctx)!=original or vars(ctx).get("_payment") is not None
                or vars(ctx).get("cost_token") is not None or getattr(ctx.run_record,"pending",None)
                or vars(ctx).get("ledger") and ctx.ledger.pending()):
            raise RuntimeError("无奖励挑战的原任务或凭据已变化，未继续确认")
        if time.monotonic()>=until:
            break
        frame=retrying.observe(ctx) if attempt else initial
        if frame is None or frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
            incidents.signal(ctx,"read",frame=frame)
            continue
        scope.check(ctx,frame)
        if attempt:
            try:
                point=practice_point(frame)
            except vision.TimedOverlay as error:
                incidents.signal(ctx,"read",frame=frame,error=error)
                continue
        if not point:
            incidents.signal(ctx,"wrong_view",frame=frame)
            continue
        ctx.check()
        scope.check(ctx)
        if time.monotonic()>=until:
            break
        if frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
            incidents.signal(ctx,"motion",frame=frame)
            continue
        previous=vars(ctx).get("_last_click")
        limit=_practice_request.set(_PracticeRequest(ctx,frame,point,scope.sent,until))
        try:
            ctx.click(*point)
        except NavChanged as error:
            ctx.check()
            action=vars(ctx).get("_last_click")
            if (action is previous or not clicks.unsent(ctx,action) or action.point!=point
                    or ctx.delivered!=scope.sent):
                raise
            clicks.failed(ctx,"motion",error=error,first_x=point[0],first_y=point[1])
            continue
        finally:
            _practice_request.reset(limit)
        if ctx.delivered!=scope.sent+1:
            raise RuntimeError("无奖励挑战确认送达不明，未再确认")
        _watch_unpaid(ctx,until)
        ctx.log("已提交精力不足时仅挑战，不使用药剂、不领取")
        return True
    clicks.failed(ctx,"timeout",sent_count=0)
    raise RuntimeError("原无奖励挑战提示未核实，未重复进本")


def _watch_entry(ctx,stage,tier,quota):
    """普通本仅观察本人已选的原关、原阶和本行额度。周本由独立报价与队伍路径处理。"""
    from modules.dungeon import click_result
    budget=_book_budget(quota)
    formation=vars(ctx).get("formation")
    settings=vars(ctx).get("_combat_settings")
    def valid():
        return (vars(ctx).get("last_dungeon")== (stage,tier) and not vars(ctx).get("_reward_opened")
                and _book_budget(quota)==budget and vars(ctx).get("formation") is formation
                and vars(ctx).get("_combat_settings") is settings and not (quota is not None and quota.pending)
                and not vars(ctx).get("_payment") and not vars(ctx).get("cost_token") and not vars(ctx).get("_reward_quote"))
    def locate(image):
        if not valid():
            return False
        page=tiers.entry_page(image,stage)
        selected=page and tiers.inspect(image,page,stage)
        if not selected:
            return None
        if selected.selected!=tier or tier not in selected.available:
            return False
        button=supplies.entrance(image,page,stage=stage,tier=tier,quota=quota)
        return (button,page) if button else None

    @contextmanager
    def bind(controller,image,target,deadline):
        button,page=target
        point=entry_point(image,button)
        if not point or vars(controller).get("_dungeon_entry") or vars(controller).get("_case_request"):
            raise retrying.FrameChanged("进本原关控件已移开或另有请求，未补点")
        controller._tier_read=(image,page)
        controller._dungeon_entry=(image,stage,tier,quota)
        controller._dungeon_entry_point=point
        try:
            def verify(fresh):
                return valid() and click_result.checked_entry(controller,fresh,point)
            yield point,verify
        finally:
            vars(controller).pop("_entry_review",None)
            controller._dungeon_entry_point=controller._dungeon_entry=controller._tier_read=None

    ctx._admission_review=click_result.AdmissionReview(ctx,locate,bind)


def _enter(ctx,entry,frame,button,*,quota=None,tier=1):
    """选阶页已识别目标和具体阶数，直接点击右下进入。精力不足时只处理单场免领奖提示。"""
    from modules.control.evidence import NavChanged
    origin=combat.ReadScope(ctx)
    owner=menu_recovery._scope(ctx)
    budget=_book_budget(quota)
    previous=vars(ctx).get("_last_click")

    def unsent():
        # 登记点击前没有本次动作对象，登记后须再由公共交付层证明系统调用未尝试。
        action=vars(ctx).get("_last_click")
        return (origin.task==ctx.task_id and origin.phase==ctx.phase and origin.sent==ctx.delivered
                and ctx.same_read_scope(origin.game,origin.epoch) and owner==menu_recovery._scope(ctx)
                and budget==_book_budget(quota) and not ctx._committing and not ctx._watch.held.active
                and not getattr(ctx.run_record,"pending",None) and not (vars(ctx).get("ledger") and ctx.ledger.pending())
                and all(vars(ctx).get(k) is None for k in ("_payment","cost_token","_reward_quote"))
                and (action is previous and not getattr(action,"requested",False) and not getattr(action,"uncertain",False)
                     or action is not previous and clicks.unsent(ctx,action) and action.point==point))

    ctx.check()
    locked=vars(ctx).get("_case_entry_point")
    point=entry_point(frame,button,point=locked) if button and frame is ctx._frame else None
    ctx.check()
    if (not point or frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set()
            or vars(ctx).get("_case_entry_point")!=locked):
        incidents.signal(ctx,"motion" if point or frame is not ctx._frame else "read",frame=frame,sent_count=0)
        if unsent():
            raise NavChanged("所选历练入口已变化，撤回本次未发请求")
        raise RuntimeError("所选历练入口或原任务已变化，未再次进入")
    # 缺队伍或首次设置未完成时在选阶页停下，不能等战斗计时开始才发现轮切不可用。
    if combat.precise(ctx):
        from modules.combat import profiles
        # 周本点进入后另有强制备战页，在该页读取真正上场的四人，开始前仍须具备确认阵容。
        from modules.dungeon import material_cards
        staged=entry in material_cards.CASES and vars(ctx).get("task_id")=="case_run"
        if not combat.confirmed(ctx) or not staged and not isinstance(vars(ctx).get("formation"),profiles.Formation):
            raise RuntimeError("配队轮切需要先核实当前四位搭档及简化模式的自动切人与大招，未进本")
    # 使用本帧实测文字中心或已经由原关锁定并仍在该控件内的按点。入场不消耗精力。
    # 仅绑定本次进入，不影响上一步在左侧列表切换等阶。切窗后也必须是同一副本同一阶。
    stage={"hero_enter":HERO,"book_enter":BOOK}.get(entry,entry)
    clicks.confirm(ctx,frame=frame)
    ctx._dungeon_entry=(frame,stage,tier,quota)
    ctx._dungeon_entry_point=point
    try:
        ctx.click(*point)
    except NavChanged as error:
        ctx.check()
        if not unsent():
            clicks.failed(ctx,"receipt",error=error)
            raise RuntimeError("进本送达或任务归属不明，未重新入场") from error
        raise
    finally:
        vars(ctx).pop("_entry_review",None)
        ctx._dungeon_entry_point=None
        ctx._dungeon_entry=None
    # 从已实际按下的入口记录本轮关卡与具体阶数，仅供战后失去奖励时重进原本。
    if ctx.delivered!=origin.sent+1:
        clicks.failed(ctx,"receipt")
        raise RuntimeError("进本没有唯一送达回执，未再次入场")
    ctx.last_dungeon=(stage,tier)
    ctx._reward_opened=False
    ctx.log("已点击进入历练一次")
    # 只允许紧跟该次真实进本动作的询问。在等待战斗期间持续轮询，第一帧转场不会使弹窗丢失。
    ctx.check_unpaid=quota is None and not vars(ctx).get("paid")
    if locked is None and not vars(ctx).get("_replay_stage"):
        _watch_entry(ctx,stage,tier,quota)
