"""国服 1080p 事务入口。普通菜单只读固定文字，不对着活动背景匹配整页。"""
import vision


# 每行是实机标签中心、两个半径和允许的完整读数。本机文字模型经常把弈读成奔，仅在红藤原位允许。
VINE=("红藤秘弈","红藤秘奔")
CAFE=("咖啡工坊",)
MENU=((558,482,58,20,("待办事项",)),(451,600,58,21,("城中动向",)),
      (778,600,58,20,("阶段计划",)),(1578,600,49,14,("线索板",)),(451,482,55,20,("城中大事",)))
HUB=((159,66,58,22,("城中动向",)),(962,404,59,18,("万能事务",)),(517,588,44,24,("地产",)),
     (1402,588,76,19,("内幕交换",)),(960,990,51,14,("知名度",)))
CARDS=((148,51,50,14,("城中动向",)),(159,80,58,17,("万能事务",)),(184,785,72,28,CAFE),
       (488,785,116,28,("皇家骑术竞技赛",)),(790,785,72,28,VINE),(1094,785,106,27,("侦破高危人员",)))
# 场地 HUD：咖啡是室内，右侧有抓取和观察。牌桌在爵区，右侧为观察、冲刺与轮盘。
INDOOR=((1838,106,20,14,("Alt",)),(1826,912,22,14,("抓取",)),(1826,953,22,14,("观察",)))
OUTDOOR=((1838,106,20,14,("Alt",)),(1826,910,22,14,("观察",)),(1792,955,20,17,("冲刺",)),
         (1778,1037,41,14,("功能轮盘",)))


def _travel(names):
    """地图右侧地名按文字宽度分别取框，左侧列表必须为同名，且都要读到奖励预览和快速移动。"""
    title=(1464,64,70,23) if names==VINE else (1480,64,66,23)
    return ((*title,names),(150,157,78,21,("相关活动地点",)),(172,272,60,25,names),
            (1432,802,57,19,("奖励预览",)),(1618,990,63,24,("快速移动",)))


# 只给固定、有多处互相独立标志的导航加速，不用于开局、结算或任何领取操作。
PLAN={
    # 日常从同一张菜单或棋盘打开。预读只加快导航，领取始终由目标页复核。
    "pass_menu":(5,(*MENU,(1466,482,62,18,("侦探行令",)))),
    "stage_menu":(2,MENU),"news_menu":(4,MENU),"estate_card":(2,HUB),
    "activity_hub":(1,MENU),"affairs":(1,HUB),"coffee_card":(2,CARDS),"vine_card":(4,CARDS),
    "coffee_travel":(4,_travel(CAFE)),"vine_travel":(4,_travel(VINE)),
    "coffee_walk":(0,((841,424,63,25,CAFE),(176,439,88,24,("白果·咖啡师",)),*INDOOR)),
    "vine_walk":(0,((943,305,64,22,VINE),*OUTDOOR)),
    "coffee_open":(0,((1102,564,48,20,CAFE),*INDOOR,(1778,1037,41,14,("功能轮盘",)))),
    "vine_open":(0,((1102,564,48,20,VINE),*OUTDOOR)),
}


# 这些入口只打开页面，均有实机标定的固定落点。进本、交互、领取和购买不走菜单路径。
FIXED=frozenset(("activity_hub","estate_card","pass_menu","stage_menu","news_menu","affairs","coffee_card","vine_card"))


def probe(frame,actions):
    """只读首帧。所有区域均清晰且只有一个动作匹配时返回动作名与文字，任何歧义都不生成候选。"""
    if frame is None or frame.shape[:2]!=(1080,1920):
        return None
    hits=[]
    for action in actions:
        if action not in PLAN:
            continue
        index,rows=PLAN[action]
        if action in FIXED:
            # 一个页面特征加目标文字即可定位。主菜单的另一处特征为待办，棋盘页为标题。
            anchor=0 if index else 1
            rows=(rows[anchor],rows[index])
            index=1
        parts=[frame[y-h:y+h,x-w:x+w] for x,y,w,h,_ in rows]
        # 九个真实页面中各目标文字的灰度对比标准差最低约 41。仅用它过滤黑场和过渡页。
        if any(image.std()<23 for image in parts):
            continue
        result,_=vision.reader().text_recognizer(parts)
        if len(result)!=len(rows):
            continue
        # 仅放宽普通标题。固定导航还要核对另一处锚点，按键、交互和移动仍用本身的完整标识。
        words=[]
        for i,((raw,score),row) in enumerate(zip(result,rows)):
            word=raw.strip()
            if action in FIXED and (i!=index or word in row[-1]):
                word=vision.page_word(word,score,row[-1])
                if word is None and raw.strip() in row[-1] and vision.PAGE_SCORE<score<=1:
                    word=raw.strip()
            elif word not in row[-1] or not .65<=score<=1:
                word=None
            words.append(word)
        if not all(words):
            continue
        x,y=rows[index][:2]
        hits.append((action,vision.Label(words[index],x,y,float(result[index][1]))))
    return hits[0] if len(hits)==1 else None


# 棋盘上方黑色标题条实测横跨 838 至 1083，文字从 924 开始。指针落在文字左侧，避开中央笔画。
AFFAIRS_POINT=(885,404)


def affairs_bar(frame):
    """读取当前棋盘黑色入口条的两侧，返回指针落点附近是否仍是完整按钮。"""
    if frame is None or frame.shape!=(1080,1920,3):
        return False
    # 838 至 1083 是标题条，924 起为文字。两小块避开落点和指针，允许边线和光标阴影占不到四分之一。
    # 亮度上限取黑底和浅底中间偏暗位置。只给已同时核实标题和三个棋子的棋盘作附加检查。
    return all((frame[396:411,left:right].mean(axis=2)<110).mean()>=.75
               for left,right in ((850,875),(906,920)))


def hub(frame):
    """接收一帧国服棋盘，核实标题、正中入口和左右地标，返回是否能确认城中动向。"""
    if frame is None or frame.shape[:2]!=(1080,1920):
        return False
    vision.check_timed_panel(frame)
    # 四个固定标志相互印证。中央目标仍须完整出现，其他普通标题允许一个汉字的差异。
    fields=HUB[:4]
    rows=vision.words_at(frame,*[(x-w,y-h,x+w,y+h) for x,y,w,h,_ in fields])
    return len(rows)==len(fields) and all(
        word in entry[-1] and vision.PAGE_SCORE<q<=1 or i!=1 and vision.page_word(word,q,entry[-1])
        for i,(entry,(word,q)) in enumerate(zip(fields,rows)))
