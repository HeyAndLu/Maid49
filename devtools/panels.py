"""历练界面导航。每个动作只发一次，随后只等待下一页的标志。"""
import time
import re

import numpy as np

import vision
from devtools import combat, duel, energy, field, supplies, tiers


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
    "training": ((TODO,(103,63,232,103,"城中漫游"),(655,218,727,259,"历练")),energy.TAB_POINT),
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
ZONES={
    "agenda": ((470,430,644,523),(370,546,539,638),(685,546,872,638),(1475,546,1670,638)),
    "battle": ((50,27,240,132),(30,229,292,515)),
    "mode": ((58,20,258,122),(32,334,310,808),(1450,330,1820,783)),
    "training": ((57,17,244,122),(273,178,804,298)),
    "gear_list": ((58,16,260,136),(246,562,490,778)),
    # 行装卡使用水平滚动列表，标题与底部按钮逐帧重新配对，不能固定使用第 n 列。
    "gear_cards": ((56,11,241,128),(251,548,480,785),(539,289,1677,354),(539,814,1677,876)),
    "hero_list": ((58,16,260,136),(246,562,490,778)),
    "hero_card": ((58,16,260,136),(246,562,490,778),(717,278,967,394),
                  (1100,285,1325,380),(1470,285,1702,380),(735,408,940,504),(1520,24,1745,103)),
    "supplies": ((58,16,260,136),(246,355,495,509)),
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
ZONES["materials"]=((62,17,254,122),(270,317,482,800),(716,275,1710,397),
                    (717,422,958,510),(1490,18,1740,110))
ZONES["map"]=((1350,15,1706,130),(1339,719,1582,818),(1360,870,1862,1052))
ZONES["mode"]=((57,19,260,127),(36,310,336,843),(1430,313,1820,824))
ZONES["back"]=ZONES["mode"]


def fixed_open(frame,world):
    """临近沙漏后交互框和标题分别取双框。任何一框读到领取、交谈或其他副本都不发送 F。"""
    if not world:
        return None
    # 国服本机传送再走至开启范围时，实战锻炼的标题中心为 (825,223)。
    # 分类首字常被金光读成白、百或自，改为独立重读完整副本名，不给相似错字放行。
    boxes=((755,201,895,245),(761,200,889,246),(1051,546,1153,584),(1052,544,1152,582))
    rows,_=vision.reader().text_recognizer([frame[t:b,l:r] for l,t,r,b in boxes])
    if len(rows)!=4 or min(q for _,q in rows)<.65:
        return None
    words=tuple(w.strip() for w,_ in rows)
    if words!=(BOOK,BOOK,"开启历练","开启历练"):
        return None
    return vision.Page((*world.labels,vision.Label(BOOK,825,223,min(q for _,q in rows[:2])),
                        vision.Label("开启历练",1102,564,min(q for _,q in rows[2:])))).safe()


def left_hero(frame,world):
    """核对靠近偏左英雄沙漏的 1080p 帧和探索栏，返回原坐标交互页，证据不全时返回空。"""
    from devtools import hero
    if (frame.shape!=(1080,1920,3) or not world or not world.safe().world()
            or world.indoors()):
        return None
    # 角色向前走一步后标题偏至 (708,196)。浮动标题和分类均用大小两框独立读取。
    boxes=((641,178,781,212),(636,173,786,217),(646,202,766,253),(650,205,762,250),
           (1051,546,1153,584),(1052,544,1152,582))
    rows,_=vision.reader().text_recognizer([frame[t:b,l:r] for l,t,r,b in boxes])
    if (tuple("".join(word.split()) for word,_ in rows)!=(HERO,HERO,"手法积累","手法积累","开启历练","开启历练")
            or any(score<.65 for _,score in rows)):
        return None
    # 在原图中保留整列交互的其他选项。只读两个固定框会漏掉第二行的“调查”等按钮。
    interaction=vision.scan(frame[475:705,978:1540])
    labels=tuple(vision.Label(t.text,t.x+978,t.y+475,t.confidence) for t in interaction.labels)
    title=vision.Label(HERO,708,196,float(min(rows[0][1],rows[1][1])))
    category=vision.Label("手法积累",710,240,float(min(rows[2][1],rows[3][1])))
    result=vision.Page((*world.labels,title,category,*labels)).safe()
    # 除了六个框，原交互列内也必须只有一个可用动作，且与实测中心相差不超过八像素。
    if vision.Label("开启历练",1102,564).near(hero.hourglass(result,"hero_open")):
        return result
    return None


def fixed_gate(frame,world):
    """传送落点只查四组实测标题与分类。两行必须同位、同本，F 交互另行读两框。"""
    from devtools import beacon
    # 1080p 实测，前两组是两类历练的快速移动落点，后一组是靠近英雄沙漏后的通常位置。
    # 实战锻炼传送靠近后，标题实测中心约 (823,224)，与初始落点的高度不同。
    anchors=((816,334,HERO,"手法积累"),(833,280,BOOK,"日常筹备"),(880,306,HERO,"手法积累"),
             (823,224,BOOK,"日常筹备"))
    tiles=[]
    for x,y,_,_ in anchors:
        tiles.extend((frame[y-19:y+19,x-68:x+68],frame[y+12:y+52,x-56:x+56]))
    rows,_=vision.reader().text_recognizer(tiles)
    if len(rows)!=len(tiles):
        return None
    good=[]
    for index,(x,y,name,category) in enumerate(anchors):
        pair=rows[2*index:2*index+2]
        if (tuple("".join(word.split()) for word,_ in pair)==(name,category)
                and min(q for _,q in pair)>=.65):
            good.extend((vision.Label(name,x,y,float(pair[0][1])),vision.Label(category,x,y+32,float(pair[1][1]))))
    if len(good)!=2:
        return None
    # 亮底键帽和路灯不能代替交互文字。若只有键帽而读不到文字，交给分区识别而不前进。
    from devtools import gear
    if gear.opening_text(frame):
        good.append(vision.Label("开启历练",1102,564))
    elif beacon._key_visible(frame):
        return None
    return vision.Page((*world.labels,*good)).safe()


def distance_book(frame,world):
    """只识别材料历练落点上方的书形四米路标。返回带实际距离的探索页，不推断关卡名称或 F 键。"""
    from devtools import beacon
    if not world or not world.world() or beacon._key_visible(frame):
        return None
    # 传送后有时只出现 x=834 的白色书形和 4m。书页、下沿和深色中缝都要存在。
    # 区域取自实机 1920×1080，仅确认一次前进；全白光效和独立距离均不能替代图案。
    for y,b,lefts,width in ((210,216,(825,837),7),(223,226,(821,837),10)):
        if any((frame[y:b,x:x+width].min(2)>175).mean()<.65 for x in lefts):
            return None
    if ((frame[211:216,833:836].max(2)<118).mean()<.64
            or (frame[217:218,824:830].max(2)<132).mean()<.60):
        return None
    rows,_=vision.reader().text_recognizer([frame[231:259,811:859],frame[226:261,814:858]])
    if len(rows)!=2 or any("".join(word.split())!="4m" or score<.63 for word,score in rows):
        return None
    return vision.Page((*world.labels,vision.Label("4m",835,246,float(min(q for _,q in rows))))).safe()


def tracked(page):
    """从已读页面找正前方唯一的四米提示，任何已有交互、费用和不同关卡文字都拒绝。"""
    if (not page or not page.safe().world() or page.has("确认","取消","放弃","领取","开启历练","对话","交谈",
                "挑战中","击败所有敌人",HERO,BOOK)
            or any(1000<t.x<1540 and 475<t.y<705 for t in page.labels)):
        return None
    return page.only(("4m",),(824,235,845,256))


def regions(frame,kind):
    """按页面裁出一组区域拼成窄图做一次文字检测，将每个命中还原成原客户区坐标。"""
    parts=ZONES[kind]
    # 沙漏画面用预设快捷键组合确认探索状态，加载中没有快捷键时无需检测大块场景。
    world=vision.exploration(frame) if kind=="hourglass" else None
    if kind=="hourglass" and not world:
        return vision.Page(())
    if world and (gate:=fixed_open(frame,world) or left_hero(frame,world) or fixed_gate(frame,world) or distance_book(frame,world)):
        return gate
    return vision.sections(frame,parts,world).safe()


def scene(frame,*,gate=True):
    """识别历练入口的几种常用页面。优先快捷栏、主菜单和左上页签，缺字再看对应的局部区域。"""
    from devtools import gear
    world=vision.exploration(frame)
    if world:
        # 地点名称会随视角改变，只在沙漏附近需要。战后交接只读交互与目标。
        boxes=((43,218,403,324),(942,475,1485,688))
        if gate:
            boxes+=((476,9,1283,463),)
        page=vision.sections(frame,boxes,world).safe()
        return gear.gate_page(page,frame) if gate else page
    menu=vision.fixed_page(frame,BOXES["agenda"][:3])
    if menu.main_menu():
        vision.check_timed_panel(frame)
        return menu
    # 主菜单转场、地图、选阶及其他待办均从相应标签判别，不把无关区域送给文字模型。
    header=vision.sections(frame,((54,10,368,145),(1357,17,1752,139),(451,431,658,517),
                                  (379,550,850,652),(1376,946,1855,1040),(636,373,1293,725))).safe()
    if header.main_menu() or header.blocking_notice():
        return header
    if header.has("进入历练"):
        return gear.clean_page(regions(frame,"entry"))
    if header.has("快速移动","追踪"):
        return gear.clean_page(regions(frame,"map"))
    if header.has("待办事项","历练","城中漫游"):
        return vision.sections(frame,((68,18,256,132),(240,169,899,270),(249,320,488,856),
                                      (521,278,1701,384),(538,420,957,504),(514,807,1679,872),
                                      (1457,27,1745,102))).safe()
    # 右上 Esc 漏字或某一个键帽过暗时，保留底部动作栏的另一套识别机会。
    keys=vision.sections(frame,((1771,49,1905,161),(1707,798,1907,1065)),header).safe()
    if keys.world():
        return vision.sections(frame,((450,9,1283,456),(934,495,1471,681)),keys).safe()
    return header


def fixed(frame, kind):
    """从预设区域批量读标签，保留原始分数。只返回文字，具体内容由当前页面的校验器负责。"""
    boxes=BOXES[kind]
    # 免费传送只需同名地图和快速移动，标价在进本与领奖页由计划单独处理。
    if kind=="map":
        return vision.fixed_page(frame,(boxes[0],boxes[-1])).safe()
    pieces=[frame[t:b,l:r] for l,t,r,b in boxes]
    # 无按钮文字的纯色过场避开模型调用。亮度变化不作为文字识别成功的证据。
    if any(part.std()<8 and not (kind=="entry" and i in (2,3)) for i,part in enumerate(pieces)):
        return None
    rows,_=vision.reader().text_recognizer(pieces)
    if kind=="materials" and len(rows)==9:
        # 两处读数均须达到原有整行阈值。余额分歧直接停止，不允许在整页回退时只保留其中一项。
        a,b=(word.strip() for word,_ in rows[-2:])
        if re.fullmatch(r"\d{1,3}/240",a) and re.fullmatch(r"\d{1,3}/240",b) and a!=b:
            raise RuntimeError("实战锻炼余额裁切读数冲突，未点击前往")
        if not re.fullmatch(r"\d{1,3}/240",a) or a!=b or min(score for _,score in rows[-2:])<.8:
            return None
    from devtools import gear,material_cards
    if (kind=="entry" and len(rows)==5 and
            (rows[0][0].strip().removeprefix("》") in material_cards.DESTINATIONS or gear.closest(rows[0][0]))):
        # 说明的每一行约 29 像素。日常三本的敌方情报在 355，燃烧实验实拍在 384。
        # 无论哪种排版，仍须读到完整标题。只把同一行的真实坐标传给选阶和入场核对。
        candidates=((1425,332,1571,378),(1425,361,1571,407))
        alternate,_=vision.reader().text_recognizer([frame[t:b,l:r] for l,t,r,b in candidates])
        valid=[(value,box) for value,box in zip(alternate,candidates)
               if value[0].strip()=="敌方情报" and value[1]>=.65]
        if valid:
            value,adjusted=max(valid,key=lambda item:item[0][1])
            rows=(*rows[:2],value,*rows[3:])
            boxes=(*boxes[:2],adjusted,*boxes[3:])
    if kind=="entry" and len(rows)==5 and rows[-1][0].strip()=="【进入历练":
        # 资金筹集实拍把按钮左侧装饰读成括号。收窄到文字本身，两个独立裁切都须读出原文。
        labels,_=vision.reader().text_recognizer([frame[973:1007,1616:1724],frame[969:1011,1611:1729]])
        if len(labels)==2 and all(w.strip()=="进入历练" and v>=.65 for w,v in labels):
            rows=(*rows[:-1],min(labels,key=lambda item:item[1]))
    # 选阶页装饰性的敌人和奖励说明可能变行、缺字，保留关卡名、右栏档位和实际入口。
    if len(rows)!=len(boxes) or any((score<.65 or not word.strip()) and not (kind=="entry" and i in (2,3))
                                    for i,(word,score) in enumerate(rows)):
        return None
    labels=[]
    for (l,t,r,b),(word,score) in zip(boxes,rows):
        text="".join(word.split()).replace("：",":")
        # 实机选阶页左上角偶尔把返回箭头读成书名号。仅允许完整关卡名加一个已知前缀。
        if kind=="entry" and not labels and text.startswith("》") and text[1:] in (HERO,*material_cards.DESTINATIONS,*gear.NAMES):
            text=text[1:]
        if score>=.55 and text:
            labels.append(vision.Label(text,(l+r)//2,(t+b)//2,float(score)))
    result=vision.Page(tuple(labels)).safe()
    return gear.clean_page(result) if kind in ("map","entry") else result


def shifted(action):
    """返回行装解锁后的手法区域。仅移动左栏两行文字，不能改变右侧副本名、价格及前往按钮。"""
    rows,(x,y)=PANELS[action]
    # 新版标题 716 对旧版 619，说明 744 对旧版 647。由整页实拍的两处相同差值确定。
    delta=97
    # 行装解锁后说明左侧多出图案，1080p 的文字实际在 289 到 459，原框会连读成“三手法钻研材料”。
    boxes=tuple((289,t+delta,459,b+delta,name) if name=="手法钻研材料"
                else (l,t+delta,r,b+delta,name) if name=="手法积累"
                else (l,t,r,b,name) for l,t,r,b,name in rows)
    return boxes,(x,y+delta if action=="hero_list" else y)


def match(frame, action):
    """通过关键标题与图标识别固定界面。淡入时等待，缺字时只扩大相关位置。"""
    rows,(x,y)=PANELS[action]
    left,top,right,bottom,_=rows[0]
    if frame[top:bottom,left:right].std()<8:
        return None
    # 左上角已写明城中漫游就能直达历练，图标不再作为第三个前置条件。
    if action=="training":
        rows=rows[:2]
    if action=="battle":
        # 图像页标题和质量选项足以确认设置页，帧率与分辨率不参与识别。
        rows=rows[:2]
    values=duel.read(frame,[box[:4] for box in rows])
    if len(values)!=len(rows) or any(text.replace("·","-")!=row[4] for row,text in zip(rows,values)):
        if action not in ("hero_list","hero_card"):
            return None
        rows,(x,y)=shifted(action)
        # 旧版不匹配才读新框。先确认完整的行装整顿，再用同一帧复读下方标题、说明及对应卡片。
        boxes=[(287,600,420,639)]+[row[:4] for row in rows]
        values=duel.read(frame,boxes)
        if (len(values)!=len(boxes) or values[0]!="行装整顿"
                or any(text.replace("·","-")!=row[4] for row,text in zip(rows,values[1:]))):
            return None
    # 主菜单齿轮右边是退出按钮。单独复核实际齿轮图案，不能仅根据附近文字点击。
    if action=="settings":
        labels=tuple(vision.Label(name,(l+r)//2,(t+b)//2) for l,t,r,b,name in rows)
        return vision.settings_gear(vision.Page(labels),frame)
    return vision.Label(action,x,y)


def _indoor_menu(frame,fresh,anchor):
    """给历练入口核对两帧室内快捷栏及原菜单锚点，返回本次是否允许用 Esc 打开菜单。"""
    # 国服 1080p 咖啡机前没有骑马和跳跃。这里的证据只在已确认空闲探索、准备打开菜单时使用。
    # 不加入通用 exploration，防止把室内当作战斗目标、沙漏入口或奖励交互。
    if (anchor.text not in ("功能轮盘","Alt") or frame is fresh or frame is None or fresh is None
            or frame.shape!=(1080,1920,3) or fresh.shape!=frame.shape):
        return False
    # 对照柜台与事务入口的原快捷栏。人物待机不影响这两块，复核其中一帧淡出时不能按键。
    if not (vision.same_feature(frame,fresh,(1792,890,1864,969),.43)
            and vision.same_feature(frame,fresh,(1716,1016,1876,1057),.43)):
        return False
    # 同帧七处键位必须齐全，抓取要有两个独立裁剪达到 0.65。Ctrl 右侧偶尔缺一个笔画，
    # 其余沿用 indoors 的原门槛。数字均为国服 1080p 客户区实测区域。
    areas=(((1818,92,1858,120),("Alt",),.59),((1802,893,1852,929),("抓取",),.65),
           ((1804,895,1850,927),("抓取",),.65),((1804,939,1848,967),("观察",),.59),
           ((1774,982,1818,1010),("奔跑","缓行"),.59),((1823,982,1866,1011),("Ctrl","Ctr","Ctr]"),.59),
           ((1737,1023,1819,1051),("功能轮盘",),.59),((1824,1023,1865,1051),("Tab",),.59))
    for sample in (frame,fresh):
        vision.check_timed_panel(sample)
        rows=vision.words_at(sample,*(box for box,_,_ in areas))
        if len(rows)!=len(areas):
            return False
        for number,((word,score),(_,expected,minimum)) in enumerate(zip(rows,areas)):
            if word.strip() in expected and minimum<=score<=1:
                continue
            # 咖啡柜台前四帧中第一框都读为“抓取”，但受按钮边缘影响仅有 0.640 到 0.647。
            # 只允许这一个位置、原词一致且达到室内识别门槛时补读相同原图的内框。
            # 第二框和内框实测都为 0.666，必须分别达标。禁止借用上帧或给其他输入降低阈值。
            if number!=1 or word.strip()!="抓取" or not .59<=score<minimum:
                return False
            inner=vision.words_at(sample,(1805,899,1848,924))
            if len(inner)!=1 or inner[0][0].strip()!="抓取" or not minimum<=inner[0][1]<=1:
                return False
    return True


def menu_ready(ctx,frame,anchor):
    """接收空闲探索的起始帧和菜单锚点。仅对下一步为打开主菜单的 Esc 复核，不授权发键。"""
    if (not anchor or anchor.text not in ("功能轮盘","Alt") or frame is None
            or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set()):
        return False
    # 专门给材料、行装、活动和普通历练入口。搭档、战斗、收费、寻路和领取仍用各自原有的校验。
    epoch=ctx.focus_epoch
    previous=frame
    # 最多观察五帧，淡入和空帧不作为成功证据。只在第一次识别失败时追加观察，不重发任何输入。
    for current in vision.samples(ctx,attempts=5,pause=.085,notify_after=3):
        if ctx.focus_epoch!=epoch or ctx.frame_epoch!=epoch or ctx.focus_pending.is_set():
            return False
        if current is None:
            previous=None
            continue
        if previous is None:
            previous=current
            continue
        # 第一组沿用原室外核对。换过基准帧后，必须重新查菜单锚点及交互，不能借旧帧绕过新出现的确认。
        exterior=bool(vision.exploration(current))
        indoor=not exterior and _indoor_menu(previous,current,anchor)
        if not (exterior or indoor):
            previous=current
            continue
        if previous is not frame:
            page=scene(current,gate=False)
            # 重新找菜单仅适用于空闲，原本会单独处理的领奖或沙漏不继承旧证据。
            if (page.blocking_notice() or page.has("对话","交谈","确认","确定","取消","是否","击败","挑战中",
                    "领取","点击空白","放弃","重新挑战","进入历练","开启历练","消耗","暂停")
                    or not page.world() or not field.target(page,"menu",current)):
                return False
            if exterior and not vision.exploration(previous):
                previous=current
                continue
        ctx.check()
        if ctx.focus_epoch!=epoch or ctx.frame_epoch!=epoch or ctx.focus_pending.is_set():
            return False
        if indoor:
            ctx.log("室内快捷栏已核实，从当前位置打开主菜单")
        return True
    return False


def verify(ctx, frame, target, action, *, fresh=None):
    """只复核目标附近的笔画，允许亮度和光影变化。成功后按下仍由控制器核对。"""
    if not target:
        return False
    x,y=target.x,target.y
    if fresh is None:
        fresh=ctx.frame()
    if action=="menu":
        # 探索时菜单锚点可能是透明图标，识别右下角实际快捷栏即可。
        return bool(vision.exploration(fresh))
    box=(max(0,x-62),max(0,y-20),min(1920,x+62),min(1080,y+21))
    return vision.same_feature(frame,fresh,box,.48) or bool(
        action in PANELS and target.near(match(fresh,action)))


def _polls(timeout):
    """按最短的 12 毫秒等待折算循环上界，防止模拟钟停住，也避免帧数先于指定秒数用完。"""
    # 这里的上限只防止时间源异常。实际结束仍以 monotonic 的截止时间、成功信号和急停为准。
    return range(int(timeout/.012)+2)


def wait_click(ctx, action, *, timeout=9):
    """等待固定页首次可用即操作一次。超时、错页和弹窗不能触发重复点击。"""
    ctx.phase=action
    start=time.monotonic()
    local_at=start+.46
    slow_at=start+2.1
    # 返回主菜单时文字会早于输入开放。只允许本次刚点过待办、页面仍为原菜单时纠正一次。
    agenda=vars(ctx).get("_agenda_pending") if action=="training" else None
    ctx._agenda_pending=None
    for _ in _polls(timeout):
        ctx.check()
        now=time.monotonic()
        if now-start>timeout:
            break
        frame=duel.sample(ctx)
        if frame is not None:
            # 城中漫游已领完时，待办默认打开历练。此时不再强制先识别漫游或重复点击。
            if action=="training" and energy.training_header(frame):
                ctx.log("已在历练，跳过切页")
                return
            if agenda and now-start>1.05:
                menu=fixed(frame,"agenda")
                if menu and menu.main_menu() and menu_stable(ctx,menu,frame):
                    # 连续两个独立画面核实菜单标题和同一按钮，不能从其他页面补点，更不重启整个流程。
                    ctx.wait(.10)
                    fresh=ctx.frame()
                    check=fixed(fresh,"agenda")
                    if check and check.main_menu() and menu_stable(ctx,check,fresh):
                        ctx.log("待办尚未打开，已核实原主菜单，补点一次")
                        wait_click(ctx,"agenda",timeout=1.6)
                        ctx.phase="training"
                        ctx._agenda_pending=None
                        agenda=None
                        continue
                agenda=None
            button=match(frame,action)
            if not button and now>=local_at and action in ZONES:
                subset=regions(frame,action)
                button=field.target(subset,action,frame)
                if action=="back" and (not button or button.text!="简化模式"):
                    button=None
                local_at=time.monotonic()+.32
            if not button and now>=slow_at:
                # 只放宽本页标题、按钮附近的识别范围，缺少无关标签无需全屏复检。
                boxes=ZONES.get(action,()) or tuple(b[:4] for b in PANELS[action][0])
                page=vision.sections(frame,tuple((max(0,l-24),max(0,t-18),min(1920,r+24),min(1080,b+18))
                                                 for l,t,r,b in boxes)).safe()
                button=field.target(page,action,frame)
                if action=="back" and (not button or button.text!="简化模式"):
                    button=None
                slow_at=time.monotonic()+1.4
            if button:
                # 凭据只对应当前源图、当前操作和本次命中的落点。未按下时才允许重新取图。
                from devtools import screen_guard
                point=None if action=="back" else energy.TAB_POINT if action=="training" else (button.x,button.y)
                ctx._local_nav=(frame,action,point)
                try:
                    if point is None:
                        ctx.key("esc",.06)
                    else:
                        ctx.click(*point)
                except screen_guard.NavChanged:
                    ctx.wait(.04)
                    continue
                finally:
                    ctx._local_nav=None
                if action=="agenda":
                    ctx._agenda_pending=True
                ctx.log(f"{STAGES[action]}  ·  等待及操作 {(time.monotonic()-start)*1000:.0f} 毫秒")
                return
        ctx.wait(.012)
    raise RuntimeError(f"等待{STAGES[action]}超时，未重复点击")


def wait_page(ctx, detect, label, *, timeout=14, region=None):
    """对文字位置不固定的页面至多识别一次成功帧。返回页面和原帧供下一步复用。"""
    started=time.monotonic()
    until=started+timeout
    fallback=started+(2.8 if region=="hourglass" else 1.65)
    local_at=started+.18
    for _ in _polls(timeout):
        ctx.check()
        if time.monotonic()>until:
            break
        frame=duel.sample(ctx)
        if frame is not None:
            if region:
                if region=="hourglass":
                    check_earlier_reward(ctx,frame)
                if region in ("agenda","estate_hub") and (world:=vision.exploration(frame)) and detect(world):
                    ctx.log(f"{label}  ·  快捷键核对 {(time.monotonic()-started)*1000:.0f} 毫秒")
                    return world,frame
                page=fixed(frame,region) if region in BOXES else None
                # 只快速确认已经开启的简化模式。实际更改仍要确认完整页面及下拉菜单。
                if page and (region!="mode" or page.has("简化模式")) and detect(page):
                    ctx.log(f"{label}  ·  局部核对 {(time.monotonic()-started)*1000:.0f} 毫秒")
                    return page,frame
                if region in ZONES and time.monotonic()>=local_at:
                    # 沙漏在加载时也会出现半透明图标，只有角色操作栏和关卡名称同时可见才允许接近。
                    subset=regions(frame,region)
                    if subset.has("确认","取消","领取奖励","放弃奖励","补充精力","重新挑战"):
                        raise RuntimeError("历练导航遇到其他交互")
                    if detect(subset) and (region!="mode" or subset.has("简化模式")):
                        ctx.log(f"{label}  ·  分区核对 {(time.monotonic()-started)*1000:.0f} 毫秒")
                        return subset,frame
                    local_at=time.monotonic()+.3
                if time.monotonic()<fallback:
                    ctx.wait(.012)
                    continue
                fallback=time.monotonic()+1.2
            if region in ZONES:
                # 文字移位仅扩大本页位置。地图、选阶和沙漏都不再整屏兜底。
                spans=tuple((max(0,l-23),max(0,t-20),min(1920,r+23),min(1080,b+20)) for l,t,r,b in ZONES[region])
                page=vision.sections(frame,spans,vision.exploration(frame) if region in ("hourglass","agenda") else None).safe()
                if region=="hourglass":
                    from devtools import gear
                    page=gear.gate_page(page,frame)
            else:
                page=regions(frame,"mode") if ctx.phase=="battle" else scene(frame)
            if page.has("取消","请确认","领取奖励","放弃奖励","补充精力","重新挑战"):
                raise RuntimeError("历练导航遇到其他交互")
            if detect(page):
                ctx.log(f"{label}  ·  扩大局部范围 {(time.monotonic()-started)*1000:.0f} 毫秒")
                return page,frame
        ctx.wait(.025)
    raise RuntimeError("未识别到"+label+"，停在当前页面")


def simple(ctx):
    """从主菜单核对并选择简化模式。已经开启时跳过下拉菜单，设置值不明确时禁止继续。"""
    # 本轮同号、同窗口的菜单、连刷和混搭计划只核对一次设置。
    if combat.confirmed(ctx):
        ctx.log("沿用本次战斗设置")
        return False
    wait_click(ctx,"settings")
    wait_click(ctx,"battle")
    return battle_settings(ctx)


def battle_settings(ctx):
    """从已打开的战斗页继续确认本次模式，支持接手中途滚动的列表。"""
    ctx.phase="battle"
    page,frame=wait_page(ctx,combat.mode_row,"操作模式",region="mode")
    current=combat.mode_row(page)
    changed=current.text=="经典模式"
    if changed:
        # 仅允许从经典改为简化。下拉菜单选项位置跟随实际行高，不用固定坐标点开关。
        vision.unchanged(ctx,frame,current)
        ctx.click(current.x,current.y)
        found,frame=wait_page(ctx,lambda p: combat.menu_option(p,current),"简化模式选项")
        option=combat.menu_option(found,current)
        vision.unchanged(ctx,frame,option)
        ctx.click(option.x,option.y)
        ctx.log("已选择简化模式，保留该模式")
        page,frame=wait_page(ctx,lambda p:(m:=combat.mode_row(p)) and m.text=="简化模式",
                             "复查简化模式",region="mode")
    # 辅助化解、进攻辅助和处决保持用户原偏好，不用这些开关阻断进本。
    precise=combat.precise(ctx)
    if precise:
        # 配队模式只在本轮首次需要时检查两项自动操作。下滚后不能再用顶部的旧坐标退出。
        from devtools import precision
        # 模式文字有时先于开关完成淡入，只有缺字时才在原位置补读。
        ctx.check()
        updated=precision.configure(ctx,page,ctx.frame())
        ctx.log("配队设置 · "+("已关闭"+"、".join(updated) if updated else "自动切人和自动大招均已关闭"))
        ctx.check()
        ctx.key("esc",.06)
        ctx._precision_read=None
    else:
        wait_click(ctx,"back")
    combat.remember(ctx,precision=precise)
    ctx.log("本轮已确认简化模式，仅同一账号和窗口复用")
    return changed


def _gate_shortcuts(page,frame):
    """整页漏掉探索快捷键时，只给带有唯一开启提示的城市页补读原位快捷键。"""
    from devtools import hero
    # 辐射实验浅金背景下，整页虽读到完整“开启历练”，分数却低至 0.56。仅修正同一行同一词，
    # 不能从缺字、其他交互、多个候选或部分被路标覆盖的提示生成一个新按钮。
    weak=[t for t in page.labels if t.text=="开启历练" and abs(t.x-1102)<=8 and abs(t.y-564)<=7]
    if (len(weak)==1 and .5<=weak[0].confidence<.65 and frame.shape==(1080,1920,3)
            and not page.has("领取","交谈","确认","取消","放弃","击败","对话")):
        crops=(frame[546:584,1051:1153],frame[544:582,1052:1152])
        words,_=vision.reader().text_recognizer(list(crops))
        if len(words)==2 and all(w.strip()=="开启历练" and v>=.65 for w,v in words):
            old=weak[0]
            label=vision.Label(old.text,old.x,old.y,float(min(v for _,v in words)))
            page=vision.Page(tuple(label if t is old else t for t in page.labels)).safe()
    if (frame.shape!=(1080,1920,3) or page.world() or not hero.opening_prompt(page)
            or page.has("交谈","领取","取消","确认","奖励","战斗","是否","放弃",
            "进入历练","挑战中","击败所有敌人","对话","退出","消耗","暂停","点击空白")):
        return page
    # 不替换整页读数，保留原有的冲突提示。坐标有微小差异时也不要往同一个位置补入两个 Alt。
    world=vision.exploration(frame)
    if not world or not world.world() or world.indoors():
        return page
    missing=tuple(t for t in world.labels if not any(t.near(old) and old.confidence>=.65 for old in page.labels))
    return vision.Page((*page.labels,*missing)).safe()


class EarlierReward(RuntimeError):
    """同一落点仍是前一场的领奖点，不属于本轮的入场或结算。"""


def check_earlier_reward(ctx,frame,*,distant=False):
    """核实快速移动后仍占着沙漏的旧奖励。distant 只在确认没有同名沙漏后检查远处光圈，不按键。"""
    from devtools import beacon
    if (vars(ctx).get("_replay_stage") or vars(ctx).get("_reward_opened")
            or vars(ctx).get("task_id") not in ("sequence","hero","books","gear","repeat","single","daily_plan")
            or frame is None or not vision.exploration(frame)):
        return
    epoch=ctx.frame_epoch
    label=beacon.interaction(frame) if beacon._key_visible(frame) else None
    # 实机传回旧奖励可能在五米以外，还没有 F。双帧核对同位置标记与下方光圈，不能误认普通任务路标。
    old=beacon.locate(frame) if distant and not label else None
    if not label and (not old or beacon.ring_center(frame,old) is None):
        return
    ctx.wait(.12)
    fresh=duel.sample(ctx)
    if fresh is None or epoch!=ctx.frame_epoch or epoch!=ctx.focus_epoch or not vision.exploration(fresh):
        return
    current=beacon.locate(fresh) if old else None
    if (label and label.near(beacon.interaction(fresh)) or old and old.close(current,radius=10)
            and beacon.ring_center(fresh,current) is not None):
        ctx.check()
        raise EarlierReward("落点仍有上一场奖励，未代领或重新入场")


class TravelUnavailable(RuntimeError):
    """同名地图仅可追踪且已经安全退回。调用者可跳过这一行，不能据此换本消费。"""


def _no_travel(page,frame):
    """只在地图右上唯一关名和右下两个被动按钮均匹配时返回关名。未识别时返回空。"""
    from devtools import gear,material_cards
    if not page or page.has("快速移动") or not page.has("追踪","前往"):
        return None
    labels=[t.text for t in page.labels if 1390<t.x<1585 and 35<t.y<100]
    if len(labels)==1 and labels[0] in material_cards.NAMES+material_cards.METHODS:
        return labels[0] if supplies.guidance_map(page,labels[0],frame) else None
    state=gear.current_map(page,frame)
    return state.name if state and not state.ready else None


def leave_map(ctx,name):
    """只从无快速移动的同名地图返回。重读标题和按钮，返回历练列表、菜单或探索页及对应帧。"""
    from devtools import gear
    ctx.check()
    if any(vars(ctx).get(k) for k in ("_payment","cost_token","_reward_opened","_replay_stage")):
        raise RuntimeError("正在核对原场奖励，未退出地图")
    # 首帧已经识别地图。在新帧再核对一次，读不清只补图，不按返回。
    sent=0
    for _ in range(6):
        ctx.wait(.075)
        frame=duel.sample(ctx)
        if frame is None:
            continue
        vision.check_timed_panel(frame)
        page=regions(frame,"map")
        if _no_travel(page,frame)!=name:
            continue
        ctx.phase="gear_back" if name in gear.NAMES else "material_back"
        ctx._guidance_name=name
        if name in gear.NAMES:
            ctx._gear_read=(frame,page)
        else:
            ctx._material_read=(frame,page)
        try:
            ctx.key("esc",.055)
        finally:
            ctx._guidance_name=ctx._material_read=ctx._gear_read=None
        sent+=1
        ctx.log(name+" · 未开通快速移动，核对返回位置" if sent==1 else name+" · 仍在同一地图，已补按一次返回")
        # 实机从材料图返回的是历练列表。先看左上两行，再看菜单和探索，不能只读主菜单的四个图标。
        until=time.monotonic()+5
        for _ in range(48):
            ctx.wait(.10)
            if time.monotonic()>until:
                break
            returned=duel.sample(ctx)
            if returned is None:
                continue
            vision.check_timed_panel(returned)
            title=vision.fixed_page(returned,(TODO[:4],TRAIN[:4])).safe()
            if field.target(title,"agenda_back"):
                ctx.log("已返回历练列表，未点追踪")
                return title,returned
            if (world:=vision.exploration(returned)) or (world:=fixed(returned,"agenda")) and world.main_menu():
                return scene(returned),returned
            if sent<2 and time.monotonic()>until-3.8 and _no_travel(regions(returned,"map"),returned)==name:
                break
        else:
            break
        if sent>=2 or time.monotonic()>until:
            break
    raise RuntimeError(name+"地图返回后未能确认位置，未继续按键")


def start(ctx):
    """识别起始页面，不从战斗、领取、消费、暂停或对话弹窗继续导航。"""
    for frame in vision.samples(ctx):
        if frame is None:
            continue
        page=scene(frame,gate=ctx.phase!="seek")
        ctx.check()
        if page.blocking_notice() or page.has("确认","取消","放弃奖励","击败所有敌人","挑战失败","暂停中","补充精力","开启对话"):
            raise RuntimeError("有未结束的交互，未进行历练导航")
        if page.world() or page.main_menu() or page.has("待办事项","历练","快速移动","追踪","设置","操作模式"):
            break
    else:
        raise RuntimeError("历练起点仍未读清，未操作")
    # 上次停在未开通的地图时先返回，不能把“追踪”当成“快速移动”。
    if ctx.task_id in ("hero","books","gear","sequence","repeat","single","daily_plan") and (name:=_no_travel(page,frame)):
        return leave_map(ctx,name)
    from devtools import beacon
    if page.has("领取奖励"):
        # 探索态 F 的文字会随背景变化。低分时只接受同一帧两组独立裁剪的精确结果。
        # 该结果只供按 Esc 导航使用，实际领取依然经过独立的选项、预算、回执核对。
        labels=[t for t in page.labels if "领取奖励" in t.text]
        if (len(labels)!=1 or not page.world() or page.has("消耗","花费","点击空白区域","对话","交谈",
                "重新挑战","历练成功","开启历练","进入历练","暂停","是否")):
            raise RuntimeError("有未结束的奖励交互，未进行历练导航")
        if not beacon.prompt(frame,page):
            label=beacon.interaction(frame)
            if not labels[0].near(label):
                raise RuntimeError("奖励提示无法复核，未进行历练导航")
            page=vision.Page(tuple(label if t is labels[0] else t for t in page.labels))
            if not beacon.prompt(frame,page):
                raise RuntimeError("未确认探索中的奖励提示，未进行历练导航")
    return _gate_shortcuts(page,frame),frame


def material_card(ctx,*,quota=None):
    """进入实战锻炼地图。第一张卡的标题和前往按钮已定位，只有付费计划才需要余额。"""
    ctx.phase="books"
    page,frame=wait_page(ctx,supplies.cards,"日常筹备列表",region="materials")
    button=supplies.books(frame,page,quota=quota)
    if not button:
        raise RuntimeError("实战锻炼卡片或本次预算不符，未前往")
    ctx._list_read=(frame,page)
    ctx.click(button.x,button.y)
    ctx.log("已打开实战锻炼地图")


def _menu_gate(page,frame):
    """仅供城市沙漏旁按 Esc。要求唯一开启提示和探索栏，不把此判据用于按 F 或进本。"""
    from devtools import gear
    if (frame.shape!=(1080,1920,3) or not page.safe().world() or page.indoors()
            or page.has("奖励","放弃","是否","确定","点击空白","已获得","再来一次","退出历练",
                        "历练成功","历练失败","战斗","击败","花费","挑战成功")
            or sum("开启历练" in t.text for t in page.labels)!=1):
        return None
    # 复用沙漏的唯一交互核对，包括左侧叠加任务距离时的判定，不按副本名称猜测交互。
    return gear.prompt(page)


def _gate_switch(ctx,page,frame,anchor):
    """沙漏旁只按菜单快捷键。当前页已有唯一交互时，复用探索栏，避免再扫整张场景。"""
    ctx.check()
    return bool(anchor and _menu_gate(page,frame) and verify(ctx,frame,anchor,"menu"))


def to_map(ctx, name, *, settings=True, initial=None, quota=None):
    """从城市、菜单或待办到指定卡片。绝不在错页重复点击，返回是否已更改模式。"""
    if name not in (HERO,BOOK):
        raise ValueError("不支持的历练名称")
    if quota is not None and quota.stage!=name:
        raise ValueError("本次预算不适用于当前副本")
    page,frame=initial if initial is not None else start(ctx)
    changed=False
    if page.world() or page.main_menu():
        if page.world():
            anchor=field.target(page,"menu",frame)
            from devtools import beacon
            if (not anchor or page.has("对话","交谈") or page.has("领取奖励") and not beacon.prompt(frame,page)
                    or not (_gate_switch(ctx,page,frame,anchor) if page.has("开启历练")
                            else menu_ready(ctx,frame,anchor))):
                raise RuntimeError("请先回到空闲探索画面")
            ctx.phase="menu"
            ctx.check()
            ctx.key("esc",.06)
        if settings and not combat.confirmed(ctx):
            changed=simple(ctx)
        elif settings:
            ctx.log("沿用本次战斗设置，直接进入待办")
        wait_click(ctx,"agenda")
        wait_click(ctx,"training")
    elif not field.target(page,"agenda_back"):
        if not field.target(page,"training"):
            raise RuntimeError("请从城市、主菜单或待办开始")
        wait_click(ctx,"training")
    if name==HERO:
        wait_click(ctx,"hero_list")
        wait_click(ctx,"hero_card")
    else:
        if not supplies.cards(page):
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
    transfer(ctx,name,page,frame)


def transfer(ctx,name,page,frame):
    """免费传送优先直接点。只在同名地图仍显示同一个快速移动按钮时补点，不把加载慢当成漏点。"""
    from devtools import dungeon_recovery
    for attempt in range(3):
        button=supplies.teleport(page,stage=name)
        if not button:
            return
        ctx._travel_read=(frame,page,name)
        ctx.click(button.x,button.y)
        # 实机地图的按钮可能在开场动画结束前已能读到，首次点击没有生效。离开地图后不再发出输入。
        ctx.wait(.78 if not attempt else 1.2)
        frame=duel.sample(ctx)
        if frame is None:
            return dungeon_recovery.check_return(ctx,name)
        page=fixed(frame,"map")
        if not page or not supplies.teleport(page,stage=name):
            return dungeon_recovery.check_return(ctx,name)
        if attempt<2:
            ctx.log(f"传送纠错 · {name}仍在地图，补点快速移动 {attempt+1} 次")
    raise RuntimeError(name+"的快速移动未响应，未在地图上按移动键")


def menu_stable(ctx,menu,image):
    """给设置返回时的主菜单最多六次短暂重读。核对四组标签和新帧，按键仍由调用者只发一次。"""
    for attempt in range(7):
        if attempt:
            ctx.wait(.04)
            image=ctx.frame()
            menu=fixed(image,"agenda")
            if menu is None:
                continue
        if not menu.safe().main_menu() or menu.has("确认","取消","领取","放弃","点击空白区域"):
            return False
        target=menu.only(("待办事项",),(480,440,615,510))
        if target and verify(ctx,image,target,"agenda"):
            return True
    return False


def gate_mode(ctx,page,frame,name):
    """本次运行直接从沙漏或地图接手时，开战前同样只检查一次简化模式。返回重新核实的沙漏帧。"""
    if not combat._identity(ctx) or combat.confirmed(ctx):
        return page,frame
    walk,activate=("hero_walk","hero_open") if name==HERO else ("book_walk","book_open")
    if not (field.target(page,walk) or field.target(page,activate)):
        raise RuntimeError("当前不是已确认的历练沙漏，未打开设置")
    # 只有完整的空闲探索界面及同名沙漏可以离开。检查前后不传送，也不改动编队。
    anchor=field.target(page,"menu",frame)
    if not anchor or not verify(ctx,frame,anchor,"menu"):
        raise RuntimeError("未确认沙漏附近的探索快捷键，未输入")
    ctx.phase="menu"
    ctx.key("esc",.06)
    simple(ctx)
    menu,image=wait_page(ctx,lambda p:p.main_menu(),"设置返回主菜单",region="agenda")
    if not menu_stable(ctx,menu,image):
        raise RuntimeError("主菜单标志发生变化，未继续")
    ctx.key("esc",.06)
    return wait_page(ctx,lambda p:field.target(p,walk) or field.target(p,activate),
                     name+"沙漏复查",region="hourglass")


def reach(ctx, name, initial=None,*,preview=False):
    """从地图或刚传送的实测沙漏起点到选择页。传送、前进与交互均最多各一次。"""
    walk,activate=("hero_walk","hero_open") if name==HERO else ("book_walk","book_open")
    advanced=False
    page,frame=initial if initial is not None else start(ctx)
    if page is not None and name==HERO and field.target(page,"hero_list") and page.only((HERO,), (780,300,890,347)):
        wait_click(ctx,"hero_card")
        page=None
    if page is None or supplies.teleport(page,stage=name):
        travel(ctx,name)
        # 只有当前函数刚刚复核过实战锻炼和快速移动，才允许用替代路标走一步。外部传入的四米提示无效。
        allow_track=name==BOOK and (preview or combat.confirmed(ctx))
        page,frame=wait_page(ctx,lambda p: field.target(p,walk) or field.target(p,activate) or allow_track and tracked(p),
                             name+"沙漏",timeout=35,region="hourglass")
        if allow_track and tracked(page):
            current=ctx.frame()
            if not (tracked(distance_book(frame,vision.exploration(frame))) and
                    tracked(distance_book(current,vision.exploration(current)))):
                raise RuntimeError("四米材料指示与探索栏未能双帧核实，未移动")
            ctx.phase=walk
            ctx.log("实战锻炼落点只显示四米书形标记，已双帧核对，靠近后复读名称")
            ctx.key("forward",.72)
            advanced=True
            page,frame=wait_page(ctx,lambda p:field.target(p,activate),"实战锻炼名称和开启提示",timeout=8,region="hourglass")
    if not preview:
        page,frame=gate_mode(ctx,page,frame,name)
    if not advanced and field.target(page,walk):
        ctx.phase=walk
        vision.unchanged(ctx,frame,field.target(page,walk))
        ctx.key("forward",.72)
        page,frame=wait_page(ctx,lambda p:field.target(p,activate),"开启历练",timeout=8,region="hourglass")
    button=field.target(page,activate)
    if not button:
        raise RuntimeError("沙漏名称不符，未按交互键")
    # 手法和实战锻炼使用与其他副本相同的「开启历练」文字，不再要求 F 键帽颜色稳定。
    from devtools import gear
    return gear.open_gate(ctx,name,page,frame)


def navigate(ctx, name, *, from_city=False, tier=None, quota=None, preview=False):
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
    page,frame=start(ctx)
    # 试跑或单次挑战可能紧接日常，从待办返回后仍核对本轮简化模式。
    if not preview and not combat.confirmed(ctx) and tier is not None:
        from devtools import lineup
        page,frame=lineup.leave_agenda(ctx,page,frame)
    entry="hero_enter" if name==HERO else "book_enter"
    if (not preview and not from_city and tier is not None and page.has("进入历练")
            and combat._identity(ctx) and not combat.confirmed(ctx)):
        # 独立进程接手已选页面，若首次启动还没核实简化模式，先回同一沙漏，之后重新选择目标档。
        from devtools import lineup
        page,frame=lineup.leave_preview(ctx,name,page,frame)
    if from_city:
        # 完整演示只允许从未开战的一阶选择页返回一次，或从城市/主菜单开始。绝不退出战斗和结算。
        if name!=HERO:
            raise RuntimeError("完整演示仅用于英雄的道路")
        if page.has("进入历练"):
            old=field.target(page,entry,frame)
            if not old or page.has("放弃","再来一次","退出历练","领取"):
                raise RuntimeError("不在可返回的一阶选择页，未退出")
            vision.unchanged(ctx,frame,old)
            # 从上次演示留下的选阶页接手时，按同一选阶页复核，随后才回到主菜单。
            ctx.phase=entry
            ctx.key("esc",.06)
            ctx.log("已退出上次未点击的一阶选阶页，重新从城市开始")
            page,frame=wait_page(ctx,lambda p:p.world() or p.main_menu(),"城市探索",timeout=12,region="hourglass")
        if not (page.world() or page.main_menu()):
            raise RuntimeError("请从城市或主菜单开始完整演示")
        # 只看难度时不读取或修改操作模式。正式运行只复用本轮同号、同窗口的首次核验。
        to_map(ctx,name,settings=not preview,initial=(page,frame),quota=quota)
        page,frame=reach(ctx,name,(None,None),preview=preview)
    elif not page.has("进入历练"):
        walk,activate=("hero_walk","hero_open") if name==HERO else ("book_walk","book_open")
        if not (supplies.teleport(page,stage=name) or field.target(page,walk) or field.target(page,activate)
                or (name==HERO and field.target(page,"hero_list") and page.only((HERO,), (780,300,890,347)))):
            to_map(ctx,name,settings=not preview,initial=(page,frame),quota=quota)
            page,frame=None,None
        page,frame=reach(ctx,name,(page,frame),preview=preview)
    ctx.phase=entry
    # 未指定参数的旧开发入口保持严格一阶。正式入口总传入显式难度，从左侧读锁后再复查。
    if tier is not None:
        # 动画期间可能先出现标题，锁图标由 select 的局部轮询确认，不重复整页读取。
        if not page.has(name):
            raise RuntimeError("当前历练与所选副本不同，没有进入")
        page,frame,tier=tiers.select(ctx,name,tier,page,frame)
    else:
        tier=1
    if preview:
        return tier
    if quota is not None:
        quota.pin(name,tier)
    # 实战锻炼和英雄的道路同样会先出现标题、后显示标价。复用同名同阶局部补读，避免再从整页起点查找。
    # 旧的一阶入口也须左侧确实高亮一阶；不会因右侧仍残留旧文字就按下。周本有其独立入口。
    from devtools import materials
    frame,button=materials._entry_button(ctx,name,tier,page,frame,quota)
    _enter(ctx,entry,frame,button,quota=quota,tier=tier)
    # 仅在实际入场操作发出后报告具体档位。最高已解锁是用户偏好，不能当作实测结果。
    ctx.log(f"已选择{name}{tiers.title(tier)}，已发出进本操作")
    return tier


# 低精力时的免费进本提示与付费面板不同，位置取自实测 18/240 的二阶实战锻炼。
PRACTICE_POINT=(1132,640)
PRACTICE_TEXT="当前精力不足，结束后无法获得奖励，是否开启历练"


def practice_offer(frame):
    """只有无奖励的明确说明和右侧确认文字同时出现才允许单场进本。"""
    if frame is None or frame[614:654,1029:1082].mean()<130:
        return False
    labels=vision.words_at(frame,(672,508,1247,548),(1094,616,1174,663))
    return [s.strip().replace(",", "，") for s,_ in labels]==[PRACTICE_TEXT,"确认"]


def start_unpaid(ctx):
    """根据本轮单场任务和当前弹窗开启不领奖的历练。消费计划即使余额不足也不得走此路。"""
    if (vars(ctx).get("paid") or vars(ctx).get("task_id") not in ("books","hero","gear","sequence")
            or vars(ctx).get("_payment") or not practice_offer(ctx._frame)):
        return False
    ctx.phase="practice_unpaid"
    ctx.check_unpaid=False
    ctx.click(*PRACTICE_POINT)
    ctx.log("已确认精力不足时仅挑战，不使用药剂、不领取")
    return True


def _enter(ctx,entry,frame,button,*,quota=None,tier=1):
    """选阶页已识别目标和具体阶数，直接点击右下进入。精力不足时只处理单场免领奖提示。"""
    ctx.check()
    if frame is not ctx._frame or not button or not 1490<=button.x<=1810 or not 956<=button.y<=1025:
        raise RuntimeError("所选历练入口已变化")
    # 缺队伍或首次设置未完成时在选阶页停下，不能等战斗计时开始才发现轮切不可用。
    if combat.precise(ctx):
        from devtools import profiles
        # 周本点进入后另有强制备战页，在该页读取真正上场的四人，开始前仍须具备确认阵容。
        from devtools import material_cards
        staged=entry in material_cards.CASES and vars(ctx).get("task_id")=="case_run"
        if not combat.confirmed(ctx) or not staged and not isinstance(vars(ctx).get("formation"),profiles.Formation):
            raise RuntimeError("配队轮切需要先核实当前四位搭档及简化模式的自动切人与大招，未进本")
    # 固定避开按钮边缘和扫光。单价在领奖页独立检查，入场不消耗精力。
    # 仅绑定本次进入，不影响上一步在左侧列表切换等阶。切窗后也必须是同一副本同一阶。
    stage={"hero_enter":HERO,"book_enter":BOOK}.get(entry,entry)
    ctx._dungeon_entry=(frame,stage,tier,quota)
    try:
        ctx.click(1650,990)
    finally:
        ctx._dungeon_entry=None
    # 从已实际按下的入口记录本轮关卡与具体阶数，仅供战后失去奖励时重进原本。
    ctx.last_dungeon=(stage,tier)
    ctx._reward_opened=False
    ctx.log("已点击进入历练一次")
    # 只允许紧跟该次真实进本动作的询问。在等待战斗期间持续轮询，第一帧转场不会使弹窗丢失。
    ctx.check_unpaid=quota is None and not vars(ctx).get("paid")
