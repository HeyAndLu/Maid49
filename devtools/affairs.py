"""城中动向、万能事务与小游戏入口。只沿实测页面导航，不进行购买、补充或结算。"""
import time

import vision
from devtools import activity_marks,duel,menu_recovery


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
    """地图和委托整页仅约 0.59 与 0.63。仅当已有唯一原字时用两组独立紧框补读，不覆盖异名。"""
    extra=[]
    for word,x,y in (("地图",1576,482),("委托",670,600)):
        area=(x-36,y-24,x+36,y+25)
        if page.only((word,),area):
            continue
        near=[t for t in page.labels if abs(t.x-x)<=36 and abs(t.y-y)<=24]
        if frame is None or len(near)!=1 or near[0].text!=word or near[0].confidence<.53:
            return False
        extra.append((word,x,y))
    if not extra:
        return True
    parts=[frame[y-h:y+h,x-w:x+w]for _,x,y in extra for w,h in ((30,15),(35,19))]
    rows,_=vision.reader().text_recognizer(parts)
    return len(rows)==len(parts) and all(t.strip()==extra[i//2][0] and q>=.65 for i,(t,q) in enumerate(rows))


def _static_word(page,frame,word):
    """复核城中动向和柜台的固定文字。返回已有的清晰读数，或两种窄框都读对的同位置文字。"""
    # 1080p 实图中整页分别为 0.63 和 0.59。本机两组原图窄框均超过 0.71。
    # 底部知名度不用于点击，柜台标题仅用于限定一次短走，不能用此分支识别开局或收取按钮。
    if word=="知名度":
        area=(896,963,1035,1016)
        x,y=960,990
        crops=((51,14),(42,16))
    elif word=="咖啡工坊":
        area=(750,363,941,480)
        x,y=841,424
        crops=((63,25),(78,26))
    else:
        return None
    left,top,right,bottom=area
    same=[t for t in page.labels if left<=t.x<=right and top<=t.y<=bottom and t.text==word]
    if len(same)!=1:
        return None
    label=same[0]
    if label.confidence>=.65:
        return label
    # 保留整页识别和原位置要求。八像素为同目标的跨帧漂移上限，冲突读数不能用高分覆盖。
    if (frame is None or frame.shape[:2]!=(1080,1920) or label.confidence<.55
            or abs(label.x-x)>8 or abs(label.y-y)>8
            or any(t is not label and abs(t.x-x)<=32 and abs(t.y-y)<=15 for t in page.labels)):
        return None
    values,_=vision.reader().text_recognizer([frame[y-h:y+h,x-w:x+w] for w,h in crops])
    if len(values)==2 and all(raw.strip()==word and .65<=score<=1 for raw,score in values):
        return vision.Label(word,label.x,label.y,min(float(q) for _,q in values))
    return None


def _table_hud(page):
    """辨认牌桌附近的外场快捷键。仅接受整组国服固定位置，不能单凭活动名称触发移动。"""
    # 实机牌桌前的 Alt 会降到 .60，Ctrl 右侧的键帽会连读成 Ctr]。这里不降低可点击按钮阈值。
    keys=((('Alt',),1837,105),(('Shift',),1841,954),(('Ctrl','Ctr]','Ctr'),1843,996),
          (('冲刺','冲刺[','冲刺【'),1796,953),(('缓行',),1796,996))
    if not all(sum(abs(t.x-x)<18 and abs(t.y-y)<12 and t.text in words and t.confidence>=.59
                   for t in page.labels)==1 for words,x,y in keys):
        return False
    # 抓取和观察共用白色的鼠标图案，有一行可能漏字。另一行必须出现在对应的原位置。
    if not (page.only(("抓取",),(1800,852,1865,887)) or page.only(("观察",),(1800,894,1858,928))):
        return False
    # 底行整块连读或左右两个词分开读，两种版式都要有轮盘名和键名。
    return bool(page.only(("功能轮盘Tab",),(1770,1020,1840,1052)) or
                (page.only(("功能轮盘",),(1751,1020,1812,1052)) and page.only(("Tab",),(1820,1020,1863,1052))))


def _counter_shortcuts(page,frame):
    """由柜台原图复核室内“抓取”弱读数。返回仅供事务导航使用的页面，不补造缺字。"""
    # 1080p 实测柜台前抓取为 0.576，窄框分别为 0.666 和 0.665。只在上下键位吻合时补读。
    if (frame is None or frame.shape[:2]!=(1080,1920) or page.indoors()
            or not any(t.text=="Alt" and abs(t.x-1838)<=20 and abs(t.y-104)<=14
                       and t.confidence>=.59 for t in page.labels)
            or not any(t.text in ("Ctrl","Ctr","Ctr]") and abs(t.x-1844)<=20 and abs(t.y-996)<=14
                       and t.confidence>=.59 for t in page.labels)):
        return page
    weak=[t for t in page.labels if abs(t.x-1826)<=12 and abs(t.y-911)<=8]
    if len(weak)!=1 or weak[0].text!="抓取" or not .55<=weak[0].confidence<.59:
        return page
    # 两个取样范围均为该快捷键在固定分辨率下的文字外框，任一读数冲突都沿用原页。
    words,_=vision.reader().text_recognizer([frame[893:929,1802:1852],frame[895:927,1804:1850]])
    if len(words)!=2 or not all(w.strip()=="抓取" and .65<=q<=1 for w,q in words):
        return page
    old=weak[0]
    fixed=vision.Label(old.text,old.x,old.y,min(float(q) for _,q in words))
    reread=vision.Page(tuple(fixed if t is old else t for t in page.labels))
    return reread if reread.indoors() else page


def _interaction_key(frame):
    """检查活动交互栏 F 键帽的外框。传入 1080p 原帧，返回是否应先停步，不单凭边框授权按 F。"""
    if frame is None or frame.shape!=(1080,1920,3):
        return False
    # 柜台原帧中，边框左右在 x=932、958，上下在 y=550、577。避开四角，只找金色长边。
    # 原先只看键帽内的明暗，机器的反光也能命中。四边至少三条各有过半亮线才认为已经到达。
    tile=frame[548:581,929:962].mean(axis=2)>127
    edges=(tile[1:5,6:27].any(0),tile[27:31,6:27].any(0),
           tile[6:27,1:5].any(1),tile[6:27,27:31].any(1))
    return sum(int(line.sum())>=12 for line in edges)>=3


def _counter_marker(page,frame):
    """核对咖啡机前无浮字的固定落点。输入当前页和同帧原图，返回移步标记或空，不能用于交互。"""
    import cv2
    import numpy as np
    # 仅用于画面中没有活动名称的传送落点，当前位置已有其他交互、对话或多个同名地标时不迈步。
    if (frame is None or frame.shape!=(1080,1920,3) or not page.indoors() or page.blocking_notice()
            or page.has("咖啡工坊","重试","领取","暂停","已获得","交互","进入","进行中","结算","开始营业")
            or any(965<t.x<1460 and 450<t.y<706 for t in page.labels)):
        return None
    # 现场店员的姓名在 (176,450)，餐饮在 (176,488)，仅容许同一柜台的相机轻微变化。
    clerk=page.only(("白果·咖啡师",),(153,424,199,474))
    shop=page.only(("餐饮",),(153,460,199,516))
    if (not clerk or not shop or min(clerk.confidence,shop.confidence)<.65
            or abs(clerk.x-shop.x)>8 or not 30<=shop.y-clerk.y<=46):
        return None
    vision.check_timed_panel(frame)
    # 国服 1080p 无浮字帧的机身中心标记位于 (1210,494)。金色扫光周期性消失，不能靠金色判定。
    # 连续三次实读菱形亮边 31×22、151 至 153 像素，内芯 6×9、26 至 27 像素。两者必须嵌套居中。
    tile=frame[445:546,1160:1260]
    white=((tile.min(axis=2)>216)&(np.ptp(tile,axis=2)<52)).astype(np.uint8)
    parts=cv2.connectedComponentsWithStats(white,8)[2][1:]
    borders=[(x,y,w,h) for x,y,w,h,n in parts if 27<=w<=35 and 19<=h<=26 and 119<=n<=190]
    if len(borders)!=1:
        return None
    x,y,w,h=map(int,borders[0])
    cx,cy=x+w//2,y+h//2
    if abs(cx-50)>18 or abs(cy-49)>24:
        return None
    cores=[1 for u,v,a,b,n in parts if 4<=a<=10 and 7<=b<=13 and 16<=n<=46
           and abs(u+a//2-cx)<=2 and abs(v+b//2-cy)<=2]
    if len(cores)!=1:
        return None
    # 四个尖端发亮、四角留暗，排除矩形图标和背景光斑。仅返回真实标记中心供两帧及临按复核。
    patch=white[y:y+h,x:x+w]
    if (any(block.sum()<2 for block in (patch[:3,w//2-4:w//2+5],patch[-3:,w//2-4:w//2+5],
            patch[h//2-4:h//2+5,:3],patch[h//2-4:h//2+5,-3:]))
            or any(block.sum()>2 for block in (patch[:4,:5],patch[:4,-5:],patch[-4:,:5],patch[-4:,-5:]))):
        return None
    return vision.Label("咖啡机菱形标记",1160+cx,445+cy,min(clerk.confidence,shop.confidence))


def target(page,action,frame=None):
    """核对整页、目标文字与位置，返回活动中唯一的操作目标，无法确认时返回空。"""
    if action in ("pass_menu","stage_menu","news_menu"):
        # 国服菜单中侦探行令在商城和地图之间，阶段计划在委托右侧。核对完整菜单和两处同排邻居。
        if not page.safe().main_menu() or page.has("领取","是否","取消","确认","放弃","点击空白区域"):
            return None
        kinds={"pass_menu":(1411,459,1518,507),"stage_menu":(718,579,838,623),"news_menu":(389,454,509,507)}
        return page.only((LABELS[action],),kinds[action])
    if action=="estate_card":
        # 只有完整的三个棋子和知名度能确定城中动向首页。操作范围限定在最左侧的地产入口。
        return page.only(("地产",),(455,550,585,622)) if target(page,"affairs",frame) else None
    if action=="activity_hub":
        # 国服主菜单左下首格。上方是城中大事，右侧是背包，只允许在四处主菜单锚点齐全时点文字。
        if (page.safe().main_menu() and not page.has("领取奖励","取消","确认","是否","点击空白区域","放弃")
                and page.only(("城中大事",),(390,452,510,506))):
            return page.only(("城中动向",),(390,578,510,620))
        return None
    if action in ("affairs","hub_back"):
        # 进入中央列表仍要求原整页的地产和万能事务同时清晰。只有返回上层可补读棋盘。
        if (page.safe().only(("城中动向",),(80,32,220,102))
                and not page.has("是否","消耗","放弃","开始","领取","确认","取消","关闭")):
            center=page.only(("万能事务",),(864,372,1056,441))
            if center and page.only(("地产",),(437,550,607,629)):
                return center
            # 1080p 实机指针盖字时，整页可能缺“地产”，但原固定小框能读齐三个棋子。
            # 要求整页另有右侧标题、底部知名度，局部核实本帧四个原锚点。仅允许退一次，不点棋子。
            if (action=="hub_back" and center and frame is not None and not page.blocking_notice()
                    and page.only(("内幕交换",),(1320,558,1480,620))
                    and page.only(("知名度",),(895,958,1025,1022)) and activity_marks.hub(frame)):
                return center
        return None
    if action in ("affairs_back","coffee_card","vine_card"):
        # 实机 1080p 的四张事务卡。第二项始终是骑术，不能把咖啡和竞秘当成相邻两项。
        if (page.safe().has("是否","取消","确认","选择难度","消耗","领奖","领取","未解锁","前往","开始")
                or not page.only(("城中动向",),(92,26,213,66))
                or not page.only(("万能事务",),(91,67,220,107))
                or not page.only(("皇家骑术竞技赛",),(388,757,586,814))
                or not page.only(("侦破高危人员",),(993,757,1196,814))):
            return None
        coffee=page.only(("咖啡工坊",),(124,757,246,813))
        # 国服样例完整卡组第三格“弈”整页与 77 种局部裁剪全读为“奔”，别名仅用于列表标题。
        vine=page.only(VINE_NAMES,(728,757,850,813))
        if not coffee or not vine:
            return None
        return vine if action=="vine_card" else coffee
    if action in ("coffee_travel","vine_travel","affairs_map_back"):
        # 只接受由万能事务打开的活动专页。活动地点和历练地图的快速移动图案不同。
        if (page.safe().has("消耗","精力","行程","确认","是否","取消","购买","领取","未解锁")
                or not page.only(("相关活动地点",),(86,116,258,205))
                or not page.only(("奖励预览",),(1370,770,1510,837))):
            return None
        names=("咖啡工坊",) if action=="coffee_travel" else VINE_NAMES
        if action=="affairs_map_back":
            names+=("咖啡工坊",)
        right=page.only(names,(1410,31,1576,101))
        left=page.only(names,(120,239,265,302))
        if not right or not left or (right.text=="咖啡工坊")!=(left.text=="咖啡工坊"):
            return None
        return page.only(("快速移动",),(1522,947,1718,1020))
    # 键帽先于活动文字出现时原地等下一帧。传送后的反光不构成交互证明。
    if action in WALK_SECONDS and _interaction_key(frame):
        return None
    if action in ("coffee_walk","coffee_open") and not page.indoors():
        # 业务层与输入看护可能分别持有补读页和原始页，均以本帧两份窄框的真实结果为准。
        page=_counter_shortcuts(page,frame)
    if action=="vine_walk":
        # 牌桌顶标实测中心 (943,305)。两个大小不同的矩形单独读字，右侧任何交互选项均禁止前进。
        if (frame is None or not (page.safe().world() or _table_hud(page)) or page.has("领取","交谈","是否","消耗","对话","确认","取消","购买")
                or any(965<t.x<1460 and 450<t.y<706 for t in page.labels)):
            return None
        label=page.only(VINE_NAMES,(908,270,978,340))
        if not label:
            return None
        # 同一落点相机高度不同，牌桌顶标中心由 y=305 变为 324。复核框跟随已识别的顶标。
        x,y=label.x,label.y
        words,_=vision.reader().text_recognizer([frame[y-24:y+23,x-74:x+77],frame[y-20:y+20,x-63:x+61]])
        return label if len(words)==2 and all(t.strip() in VINE_NAMES and q>=.65 for t,q in words) else None
    if action in ("coffee_walk","coffee_open","vine_open"):
        # 从咖啡工坊的固定落点正对机器，左侧是白果的餐饮对话，不能当作营业入口。
        if (not (page.safe().world() or action=="vine_open" and _table_hud(page))
                or page.has("领取","交谈","是否","消耗","对话","确认","取消","购买")):
            return None
        if action=="coffee_walk":
            if not page.only(("白果·咖啡师",),(80,330,285,584)):
                return None
            label=_static_word(page,frame,"咖啡工坊")
            if any(965<t.x<1460 and 450<t.y<706 for t in page.labels):
                return None
            # 只有原路径没读到浮字，且同一帧有完整店员、室内和菱形证据时，才允许沿用原先的一步。
            return label or _counter_marker(page,frame)
        from devtools import beacon
        if (not _interaction_key(frame) or not beacon._key_visible(frame)
                or sum(1010<t.x<1360 and 478<t.y<656 for t in page.labels)!=1):
            return None
        names=VINE_NAMES if action=="vine_open" else ("咖啡工坊",)
        # 咖啡机前整屏同名字样会因扫光降为 .599。仍需唯一候选、F 图形及下方两次完整的高分读字。
        candidates=[t for t in page.labels if 1077<=t.x<=1125 and 545<=t.y<=586 and t.text in names and t.confidence>=.55]
        if len(candidates)!=1:
            return None
        label=candidates[0]
        # 按 F 前复核两份完整活动名称。不能用人物名、桌面上方的远处标记或位置本身代替。
        words,_=vision.reader().text_recognizer([frame[546:582,1059:1145],frame[544:584,1054:1150]])
        if len(words)==2 and all(t.strip() in names and q>=.65 for t,q in words):
            return vision.Label(label.text,label.x,label.y,min(float(q) for _,q in words))
        return None
    if action in ("vine_room_back","vine_lobby_back"):
        # 只从未开始的新关卡或普通角色选择页返回。初次指引、继续对局或统计页面都要交给专用入口。
        from engine import vine_ui
        if page.safe().has("继续","暂停","进入红藤","点击","确定","取消","确认","是否","放弃","领取","消耗","退出","重开","结算"):
            return None
        if action=="vine_room_back":
            room=vine_ui.room(page,frame)
            return page.only(("关卡选择",),(94,66,224,106)) if room and not room.progress else None
        # 已核实的锁定条件页没有挑战按钮。只允许按 Esc 退回城市，绝不点条件、交易或解锁。
        from devtools import vine_series
        page=vine_ui.lobby_page(page,frame)
        if vine_ui.opponent(page,frame) or vine_series.requirement(page,frame):
            return page.only(("秘密交易",),(105,940,235,1015))
        return None
    if action=="vine_report":
        from engine import vine_ui
        return vine_ui.chart_next(page)
    if action in ("vine_finish","vine_skip"):
        # 这两个入口均不会领取行程，单局的默认策略也不会触发它们。
        from engine import vine_ui
        return (vine_ui.finish_button if action=="vine_finish" else vine_ui.skip_button)(page,frame)
    if action=="vine_leave_offer":
        # 普通局额外行程页为三个按钮，退出在最左侧。与首通两按钮支付页、领取重开与确认框完全隔离。
        from engine import vine_ui
        from devtools import vine_reward
        # 各档位与局内进度有不同份数。只退出已经在三按钮版面核对过的报价，不按费用枚举界面。
        if vine_reward.lost_quote(page,frame) is None:
            return None
        if vine_ui.reread(frame,[(624,990,29,16,("退出",)),(624,990,47,19,("退出",))]):
            return vision.Label("退出",627,990)
        return None
    if action=="vine_exit":
        # 与正式结算共享核验，调试入口也只能从已到账页面退出，绝不点击右侧的重新挑战。
        from devtools import vine_reward
        return vine_reward.exit_target(page,frame)
    if action=="vine_intro":
        from engine import vine_ui
        return vine_ui.opponent(page,frame)
    if action=="vine_tip":
        from engine import vine_ui
        tip=vine_ui.lesson(page) or vine_ui.directed(page,frame)
        # 需要持续移动并核对回执的教学不能走单次点击入口。
        return tip[1] if tip and tip[0]!="教学·调整顺序" else None
    if action=="vine_pass":
        from engine import vine_ui
        return vine_ui.tutorial_shop(page)
    if action in ("vine_lesson_seal","vine_lesson_lager","vine_lesson_crown","vine_lesson_moon"):
        from engine import vine_ui
        return vine_ui.lesson_item(page,frame,action.rsplit("_",1)[1])
    if action=="vine_guide":
        from engine import vine_ui
        return vine_ui.guide(page,frame)
    if action=="vine_first":
        # 仅限样例第一次教学入口。行程只在右侧竞秘奖励一栏显示，不能点击奖励或任何确认。
        from engine import vine_ui
        room=vine_ui.room(page,frame)
        if (room and room.selected==room.available==1 and not page.has("点击开始","任意处继续")
                and not vine_ui.instruction(page)
                and page.only(("门外人大厅",),(1438,87,1591,154))
                and page.only(("5/次",),(1820,744,1906,816))
                and page.only(("300/300","300/300+","300/300(+"),(1596,34,1749,89))):
            return room.start
        return None
    if action=="coffee_guide":
        import barista as coffee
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
        import barista as coffee
        return coffee.daily_tab(page,frame)
    if action=="coffee_to_peak":
        # 日常营业右侧的模式页签。只切页，不点击制作按钮。低分候选还须通过四个独立文字裁剪。
        import barista as coffee
        if (frame is None or page.safe().has("确认","取消","重置","是否","领取","消耗","退出","未解锁","规则说明")
                or not page.only(("日常营业",),(80,92,252,164))
                or not coffee.peak_tab(page,frame,from_daily=True)
                or not coffee.menu_label(frame)):
            return None
        return vision.Label("峰值营业",422,124)
    if action=="coffee_back":
        # 咖啡列表确认左、右两端的标签，结算、确认与暂停画面一律不返回。
        import barista as coffee
        if frame is not None and coffee.peak_page(page,frame):
            clean=coffee.menu_page(page,frame).safe()
            if coffee.peak_state(clean,frame):
                return clean.only(("历史最高营收额",),(1253,343,1475,405))
            return None
        # 暗色的峰值页签在整页为 0.64，固定区域可到 0.795，完整标签交给 menu_label 严格核实。
        if (frame is not None and page.safe().only(("日常营业",),(80,92,252,164))
                and coffee.peak_tab(page,frame)
                and not page.has("是否","取消","确认","关闭","重置","领取","规则说明")):
            return coffee.menu_label(frame)
        return None
    if action=="coffee_info":
        # 只读规则入口在行程票左侧，补充加号在右侧 x=1740。只在首关列表核实圆环与 i 的笔画后打开。
        import barista as coffee
        import cv2,numpy as np
        if (frame is None or coffee.describe(frame,page)!=coffee.DAILY or not page.safe().only(("咖啡工坊",),(80,30,240,99))
                or not page.only(("入门指南",),(552,190,754,296)) or not page.only(("开始制作",),(1572,876,1760,994))
                or not page.only(("日常营业",),(82,91,244,166)) or page.has("取消","确认","行程不足","领取")):
            return None
        # 实机圆心 (1549,60)，半径 14 像素左右，内外留有暗色间隙。
        tile=cv2.cvtColor(frame[40:81,1529:1570],cv2.COLOR_BGR2GRAY)
        yy,xx=np.ogrid[-20:21,-20:21]
        r=np.hypot(xx,yy)
        if (.10<(tile[r<5]>131).mean()<.5 and .26<(tile[(r>=13)&(r<16)]>131).mean()<.61
                and (tile[(r>9)&(r<12)]>131).mean()<.05 and (tile[r>17]>131).mean()<.08):
            return vision.Label("咖啡规则",1549,60)
        return None
    return None

def _scan(ctx,frame=None):
    """只从前台读取一张可用画面。临时过暗的转场可以再等一帧，其他异常均交给调用者。"""
    if frame is None:
        frame=duel.sample(ctx)
    if frame is None:
        return None
    import barista as coffee
    page=coffee.menu_page(vision.scan(frame),frame)
    # 切到峰值时有一帧先出说明，随后才出现标题和亮页签。只等新帧，不据此执行任何操作。
    if (any(coffee.peak_description(t) for t in page.labels) and page.has("峰值营业")
            and not page.dialog() and not page.check_update().blocking_notice()
            and not page.has("确定消耗","行程不足","支付","充值","确认购买","重新登录")):
        return None
    page=_counter_shortcuts(page.safe(),frame)
    ctx.check()
    if vars(ctx).get("_opening_route") and page.has("结束经营","是否退出咖啡工坊","咖啡工坊规则说明"):
        from devtools import coffee_targets,menu_recovery
        if (menu_recovery._ready(ctx) and (coffee_targets.shop_exit(frame)
                or not page.blocking_notice() and target(page,"coffee_info_back",frame))):
            raise menu_recovery.Unreadable("工坊退出或规则页尚未关闭，重新核对原入口")
    if page.has("是否","请确认","取消","重置确认","领取奖励","击败所有敌人","挑战失败","放弃奖励",
                "暂停中","点击空白区域","重新挑战","进入历练","已获得","确定消耗","退出经营"):
        raise RuntimeError("活动导航遇到未结束的交互，已停止")
    return page,frame


def wait(ctx,actions,*,initial=None,timeout=12.,candidate=None):
    """固定菜单读到页名与目标就返回，交互及移动按原流程处理。"""
    if not actions or any(a not in LABELS for a in actions):
        raise ValueError("活动入口不在可导航的范围内")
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
        # 外层已在未操作的同一窗口读了首帧。这里只认当前动作自己的局部候选，必须再取一帧整页复核。
        if not fixed or initial is not None or candidate[0] not in actions:
            raise ValueError("首帧识别不属于目标入口")
        if candidate[0] in activity_marks.FIXED:
            return (*candidate,(None,ctx._frame))
        old=(*candidate,LABELS[candidate[0]])
    # 切页后的前 0.32 秒只找固定锚点，避免第一张上个菜单的画面就触发慢速识别。
    fallback=start+.32
    # 读条和等待交互时每十五秒提示一次，不额外抓取画面，不改变两分钟内的核实上限。
    place={("coffee_open","coffee_walk"):"咖啡柜台",("vine_open","vine_walk"):"红藤牌桌"}.get(tuple(actions))
    progress=15
    # 一次预读成功后可以不休眠直接复核，最短每两轮等待 35 毫秒。黑场不能先用完四十秒的预算。
    for i in range(2*(int(timeout/.035)+2)):
        ctx.check()
        if ctx.focus_epoch!=epoch:
            # 切回后重新定位这一层，不沿用先前的第二帧，也不回头重复点开已发出的上一层。
            epoch=ctx.focus_epoch
            initial=old=None
        seconds=elapsed()
        if seconds>timeout:
            break
        if place and seconds>=progress:
            ctx.log(f"正在核对{place} · 已等 {int(seconds)} 秒")
            progress=int(seconds)+15
        if not i and initial is not None:
            data=initial
        elif fixed and not old:
            sample=duel.sample(ctx)
            candidate=activity_marks.probe(sample,actions)
            if epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
                old=None
                continue
            if candidate:
                if candidate[0] in activity_marks.FIXED:
                    return (*candidate,(None,sample))
                old=(*candidate,LABELS[candidate[0]])
                ctx.check()
                continue
            # 最多连续七个快速探测帧没有结果就看一次整页，避免高帧率下先耗尽观察次数。
            if (time.monotonic()<fallback and (i+1)%8) or sample is None:
                ctx.wait(.038)
                continue
            data=_scan(ctx,sample)
            fallback=time.monotonic()+.38
        else:
            # 第二帧仍查整页，网络错误、购买、领取和场景中出现的额外交互都不能被小块读字绕过。
            data=_scan(ctx)
        if epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
            old=None
            continue
        if data:
            page,frame=data
            choices=[(a,button) for a in actions if (button:=target(page,a,frame))]
            if len(choices)>1:
                raise RuntimeError("活动入口有多个候选，未操作")
            if choices:
                action,button=choices[0]
                if action in activity_marks.FIXED:
                    return action,button,data
                # 同一地点只认一次。若图文说明已自动翻到下一页，同名“确定”不算同一目标。
                tag=page.only(("日常营业","特殊小游戏"),(532,147,735,209)) if action=="coffee_guide" else None
                name=tag.text if tag else LABELS[action]
                if (old and old[0]==action and button.near(old[1]) and name==old[2]
                        and elapsed()<=timeout):
                    ctx.log(f"{name}  ·  两帧核对 {elapsed()*1000:.0f} 毫秒")
                    return action,button,data
                old=action,button,name
            else:
                old=None
        else:
            old=None
        ctx.wait(.035)
    raise menu_recovery.Unreadable("未确认"+"或".join(LABELS[a] for a in actions)+"，没有重复操作")


def send(ctx,action,button,data):
    """固定入口点预设中心，移动和交互仍随人物位置读取。"""
    if action in activity_marks.FIXED:
        index,rows=activity_marks.PLAN[action]
        x,y,_,_,names=rows[index]
        if button.text not in names or data[1] is not ctx._frame:
            raise RuntimeError("菜单入口已变化，未点击")
        ctx.phase=action
        ctx._menu_mark=(data[1],action,vision.Label(button.text,x,y))
        try:
            # 只给本机复核过的中央棋子使用文字左侧的同一按钮。其他入口仍沿用原中心。
            point=activity_marks.AFFAIRS_POINT if action=="affairs" else (x,y)
            ctx.click(*point)
        finally:
            ctx._menu_mark=None
        return
    if action not in LABELS or not button.near(target(data[0],action,data[1])):
        raise RuntimeError("活动目标不匹配，未输入")
    ctx.phase=action
    if action in WALK_SECONDS or action in ("coffee_open","vine_open"):
        # 只接管走近柜台或牌桌、按 F 这四种动作。收费、领取和菜单点击不进入重试。
        from devtools import screen_guard
        walk=action in WALK_SECONDS
        options=(action.replace("_walk","_open"),action) if walk else (action,)
        sent=ctx.delivered
        for attempt in range(vision.MAX_RETRIES+1):
            try:
                # 焦点变过就重新核对两帧。目标文字、位置与前台代次一直绑定到实际按下前。
                epoch=ctx.frame_epoch
                if data[1] is not ctx._frame or ctx.focus_epoch!=epoch or ctx.focus_pending.is_set():
                    raise screen_guard.CounterChanged("活动入口画面已换，重新识别")
                vision.unchanged(ctx,data[1],button)
                ctx.check()
                ctx._activity_anchor=(action,button,epoch)
                try:
                    if walk:
                        if action=="coffee_walk" and button.text=="咖啡机菱形标记":
                            ctx.log("柜台没有浮字，已核实店员和咖啡机标记，向前一步")
                        ctx.key("forward",WALK_SECONDS[action])
                    else:
                        ctx.key("interact",.065)
                finally:
                    ctx._activity_anchor=None
                return
            except (vision.FrameChanged,screen_guard.CounterChanged):
                # 两类异常只在按下前抛出。已送达的 W、F 及任何账目不明的动作均不能重发。
                if ctx.delivered!=sent:
                    return
                if not vision.wait_retry(ctx,attempt+1):
                    raise menu_recovery.Unreadable("活动目标多次变化，未交互") from None
                ctx.check()
                ctx.log("停步复核 · 重新读取"+LABELS[action])
                selected,button,data=wait(ctx,options,timeout=6)
                if selected!=action:
                    # 待机或切回后已出现同名交互，跳过尚未发出的 W。由原调用者重新核实 F。
                    return
        return
    if action in ("coffee_back","vine_room_back","vine_lobby_back"):
        from devtools import screen_guard
        before=ctx.delivered
        for attempt in range(vision.MAX_RETRIES+1):
            if attempt:
                vision.wait_retry(ctx,attempt)
                _,button,data=wait(ctx,(action,),timeout=6)
            try:
                vision.unchanged(ctx,data[1],button)
                ctx.check()
                ctx.key("esc",.065)
                return
            except (vision.FrameChanged,screen_guard.NavChanged,screen_guard.FrameUnclear,vision.TimedOverlay) as exc:
                ctx.check()
                if ctx.delivered!=before:
                    raise
                if attempt==vision.MAX_RETRIES:
                    raise menu_recovery.Unreadable("活动退出按钮多次变化，尚未按下 Esc") from exc
    vision.unchanged(ctx,data[1],button,progressive=True)
    ctx.check()
    ctx.click(button.x,button.y)


def map_page(ctx,kind,*,initial=None):
    """从空闲城市、主菜单、城中动向、万能事务或同名地图打开目标活动，停在快速移动前。"""
    from devtools import field,panels
    if kind not in ("coffee","vine"):
        raise ValueError("活动地点不在可导航的范围内")
    first=initial if initial is not None else _scan(ctx)
    if not first:
        raise RuntimeError("未确认活动起点，未操作")
    page,frame=first
    steps=("activity_hub","affairs",kind+"_card",kind+"_travel")
    if page.world():
        # 从材料本选阶退回后仍在沙漏旁。只有完整开启提示与快捷键在第二帧一致时才按 Esc 打开主菜单。
        if page.has("开启历练"):
            page=panels._gate_shortcuts(page,frame)
        menu=field.target(page,"menu",frame)
        # 室内和室外均由菜单入口核实相邻帧和前台代次。沙漏仍需独立核实“开启历练”。
        ready=(panels._gate_switch(ctx,page,frame,menu) if page.has("开启历练") and menu
               else panels.menu_ready(ctx,frame,menu))
        if (not menu or not ready or page.battle_objective()
                or page.has("交谈","对话","领取奖励","确认","已获得","领取","取消","消耗","放弃")):
            raise RuntimeError("请先返回空闲探索画面，未导航")
        # 最后一次验证的是探索快捷键，不能让前一个任务的阶段名称沿用到这次 Esc。
        ctx.phase="menu"
        ctx.key("esc",.06)
        first=None
        index=0
    elif (page.main_menu() or activity_marks.probe(frame,("activity_hub",))) and not target(page,"activity_hub",frame):
        # 历练返回只核对了“待办事项”一带，菜单尚未展开时缺少城中动向。废弃这张局部图，
        # 交给下方原有的双帧识别等待完整入口，不补按 Esc，也不据旧坐标点击。
        first=None
        index=0
    else:
        valid=[i for i,a in enumerate(steps) if target(page,a,frame)]
        if (not valid and page.only(("城中动向",),(80,32,220,102))
                and not page.has("是否","消耗","放弃","开始","领取","确认","取消","关闭")
                and activity_marks.hub(frame)):
            # 整页漏掉某个棋子时，仅已同时看到四处独立标签的棋盘可重新定位中央入口。
            # 不单凭城中动向标题跳层，后续仍会取得新的完整核对画面。
            first=None
            index=steps.index("affairs")
        elif len(valid)==1:
            index=valid[0]
        else:
            raise RuntimeError("请从空闲城市、主菜单、万能事务或对应活动地点开始")
    for step in steps[index:]:
        ctx.phase=step
        action,button,data=wait(ctx,(step,),initial=first)
        if step==steps[-1]:
            return data
        send(ctx,action,button,data)
        first=None
    raise RuntimeError("未找到目标活动地图")
