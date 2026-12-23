"""行装整顿的横向列表、同名地图和套装索引。仅读取游戏画面，不调用网络服务。"""
from dataclasses import dataclass
import re
import time

import cv2
import numpy as np
import vision
from devtools import menu_recovery

# 国服实机从左到右逐卡核对，包含右端界面重复滚动的回执。名称和套装不能互换。
DROPS={
    "狼王的狩猎":("火与烬","城市的螺丝"),
    "督察的管制":("嗨，方块杰克","狩猎与被猎"),
    "乱党的骚动":("服务与保护","精英主义"),
    "滚石的炮火":("天授君权","生命伪像"),
    "异国的挑战":("街头泥土联盟","侍从的准则"),
    "骑士的决斗":("比银河更早的光","医者的宣誓"),
    "飞驰的灯影":("百年学术积累","降灵的私语"),
    "逃犯的计谋":("群花与命运","天生银汤匙"),
}
NAMES=tuple(DROPS)
SETS={item:name for name,pair in DROPS.items() for item in pair}
# 列表按卡片顺序排，不以关卡编号代替套装。用户可直接看每个副本对应的两套行装。
OPTIONS=tuple(f"{stage}   ·   {left} / {right}" for stage,(left,right) in DROPS.items())


def closest(raw):
    """在八张五字卡中寻找唯一相似名。只允许一次替换、漏读或多读，返回原始副本名或空。"""
    if not isinstance(raw,str):
        return None
    word="".join(raw.split()).strip("·。.，,》")
    if word in NAMES:
        return word
    if not 4<=len(word)<=6 or any(c.isdigit() for c in word):
        return None
    def near(name):
        """在字符数仅相差一时枚举一次删除。等长只接受一个不同位置，避免混淆相近名字。"""
        if len(word)==len(name):
            return sum(a!=b for a,b in zip(word,name))<=1
        short,long=sorted((word,name),key=len)
        return any(short==long[:i]+long[i+1:] for i in range(len(long)))
    choices=[name for name in NAMES if near(name)]
    return choices[0] if len(choices)==1 else None


def clean_page(page):
    """只校正实测标题区的关卡名。保留右栏完整阶数、金额、按钮、提示和原坐标，绝不润色它们。"""
    if not page:
        return page
    labels=[]
    for t in page.labels:
        word=t.text
        if (80<=t.x<=231 or 1390<=t.x<=1600) and 20<=t.y<=101:
            word=closest(t.text) or t.text
        elif 1430<=t.x<=1695 and 96<=t.y<=155:
            level=re.fullmatch(r"(.{4,6}?)[·]?([一二三四五六]阶)",word)
            if level and (name:=closest(level[1])):
                word=name+"·"+level[2]
        labels.append(t if word==t.text else vision.Label(word,t.x,t.y,t.confidence))
    return vision.Page(tuple(labels))


def resolve(target):
    """接收确切副本或对应套装名，返回真实关卡名。未知内容不回退到首张。"""
    if type(target) is not str or target not in NAMES and target not in SETS:
        raise ValueError("请选择已适配的行装副本或套装")
    return SETS.get(target,target)


@dataclass(frozen=True)
class Card:
    """完整卡片及其本帧前往按钮的实际坐标，横向滚动后必须重新生成。"""
    name:str
    x:int
    y:int


@dataclass(frozen=True)
class Destination:
    """地图详情的同名状态。未开放时没有可供输入的按钮。"""
    name:str
    button:vision.Label|None

    @property
    def ready(self):
        """只有快速移动按钮代表本次可直达，不把前往或追踪当作传送。"""
        return self.button is not None


def cards(page):
    """核对行装栏目、标题、按钮和横向顺序，仅返回整张露出的卡片。"""
    from devtools import field
    if (not page or not field.target(page,"gear_list")
            or page.has("取消","确认","领取","补充","购买","进入历练","挑战失败","兑换","放弃")):
        return ()
    words=[vision.Label(title,t.x,t.y,t.confidence) for t in page.labels
           if 540<=t.x<=1676 and 301<=t.y<=347 and t.confidence>=.55 and (title:=closest(t.text))]
    buttons=page.buttons(("前往",),(540,815,1676,864))
    # 国服实测每列间距 283，五字标题的中心比按钮向左约 59。要求横向唯一并排除重复、错序。
    result=[]
    for label in sorted(words,key=lambda t:t.x):
        peers=[b for b in buttons if abs(b.x-label.x-59)<=9]
        if len(peers)>1:
            return ()
        if not peers or not 658<=peers[0].x<=1542:
            continue
        b=peers[0]
        if result:
            gap=NAMES.index(label.text)-NAMES.index(result[-1].name)
            if gap<1 or abs(b.x-result[-1].x-283*gap)>9:
                return ()
        result.append(Card(label.text,b.x,b.y))
    # 一组完整的卡名和同列前往即可定位，多列同时出现时仍需保证方向一致。
    return tuple(result) if 1<=len(result)<=4 else ()


def verify_card(frame,card):
    """只在列表漏掉目标时局部补读相邻列。地图只按目标名打开，不在卡片上结算。"""
    if not isinstance(card,Card) or card.name not in NAMES or not 658<=card.x<=1542 or abs(card.y-839)>12:
        return None
    x=card.x
    words=vision.words_at(frame,(x-129,304,x+11,344),(x-43,821,x+44,855))
    if (len(words)==2 and closest(words[0][0])==card.name and words[1][0].strip()=="前往"
            and words[0][1]>vision.PAGE_SCORE and words[1][1]>=.65):
        return vision.Label("前往",x,card.y)
    return None


def read_cards(ctx):
    """等待滑动停稳后读取上下横条和左栏。局部缺字只扩大这三处，遇到弹窗或错页不输入。"""
    from devtools import panels
    for attempt,frame in enumerate(vision.samples(ctx,notify_after=2)):
        if frame is None:
            continue
        page=(panels.regions(frame,"gear_cards") if attempt<3 else
              vision.sections(frame,((53,12,258,136),(237,300,499,810),
                                     (516,276,1724,378),(516,789,1724,890))).safe())
        if page.check_update().blocking_notice() or page.has("确认","取消","领取奖励","进入历练","购买","消耗"):
            raise RuntimeError("行装列表出现其他提示，未翻页或前往")
        if row:=cards(page):
            ctx._gear_read=(frame,page)
            return row,frame
    raise menu_recovery.Unreadable("未能读到行装列表的卡名和前往")


def locate(ctx,target):
    """从任意横向位置找到目标副本，返回卡片和原帧。移动方向由已确认的首末卡决定。"""
    name=resolve(target)
    wanted=NAMES.index(name)
    visited=set()
    # 一轮最多五次横向滚动。每到新一页重新计丢字次数，复读期间不发滚轮。
    reread=0
    for turn in range(6*(vision.MAX_RETRIES+1)):
        row,frame=read_cards(ctx)
        for card in row:
            if card.name==name:
                return card,frame
        ids=tuple(NAMES.index(card.name) for card in row)
        # 横条有时漏掉单个“前往”。由已见列推算复读区，绝不直接使用推算坐标点击。
        # 实测相邻中心间距 283，用其框出可能漏读的名称和按钮。
        columns=sorted(c.x+283*(wanted-i) for c,i in zip(row,ids))
        center=columns[len(columns)//2]
        if 658<=center<=1542 and columns[-1]-columns[0]<=9:
            local=Card(name,center,839)
            if verify_card(frame,local):
                return local,frame
        if ids in visited or min(ids)<wanted<max(ids):
            reread+=1
            if vision.wait_retry(ctx,reread):
                continue
            raise menu_recovery.Unreadable("行装列表多次未显示同名卡片与前往，未再翻动")
        if len(visited)>=5:
            break
        visited.add(ids)
        reread=0
        direction=-1 if wanted<min(ids) else 1
        ctx.log(f"行装整顿  ·  已见{row[0].name}至{row[-1].name}，向{'右' if direction>0 else '左'}翻页")
        ctx.slide_gear(direction)
    raise menu_recovery.Unreadable("行装列表翻页达到上限，未找到"+name)


def _passive_word(page,frame,word,x):
    """只在未解锁地图复核“前往”和“追踪”，即使通过也不会生成可点击目标。"""
    near=[t for t in page.labels if abs(t.x-x)<65 and abs(t.y-990)<30]
    if len(near)!=1 or near[0].text!=word:
        return False
    if near[0].confidence>=.65:
        return True
    if frame is None or frame.shape!=(1080,1920,3) or abs(near[0].x-x)>12 or abs(near[0].y-990)>10:
        return False
    # 国服未开放的第八处实拍，追踪全页最低 0.61，两个紧框能稳定复读到完整文字。
    rows,_=vision.reader().text_recognizer([frame[990-h:990+h,x-w:x+w] for w,h in ((31,17),(34,20))])
    return len(rows)==2 and all(t.strip()==word and q>=.65 for t,q in rows)


def map_state(page,target,frame=None):
    """核验地图右栏的关卡名称和可用按钮，返回传送状态或空。"""
    name=resolve(target)
    page=clean_page(page)
    if (not page or not page.safe().only((name,),(1390,30,1600,101))
            or sum(t.text in NAMES for t in page.labels if 1390<=t.x<=1600 and 30<=t.y<=101)!=1
            or page.has("确认","取消","领取","行程","购买","补充","解锁提示","进入历练","是否","放弃","重新挑战")):
        return None
    # 快速移动不消费精力，奖励描述、数字闪动不影响这次传送。
    travel=page.only(("快速移动",),(1480,958,1750,1025))
    if travel and not page.has("追踪","前往"):
        return Destination(name,travel)
    if (not page.has("快速移动") and _passive_word(page,frame,"前往",1492)
            and _passive_word(page,frame,"追踪",1754)):
        return Destination(name,None)
    return None


def current_map(page,frame=None):
    """从单帧地图识别唯一行装名称，再复用对应的按钮校验，返回状态或空。不触发输入。"""
    if not page:
        return None
    names=[name for t in page.labels if 1390<=t.x<=1600 and 30<=t.y<=101 and (name:=closest(t.text))]
    return map_state(page,names[0],frame) if len(names)==1 else None


def map_text(state):
    """将可见的地图状态转为文字，不由缺少按钮推断账号等级或剧情进度。"""
    return state.name+(" · 可快速移动" if state.ready else " · 仅有前往和追踪")


def open_map(ctx,target):
    """在已打开的行装列表中选中指定副本，只点一次前往。返回详情，不点击地图。"""
    name=resolve(target)
    ctx.phase="gear_catalog"
    from devtools import screen_guard
    # 翻页惯性导致按钮在按下前发生变化时，当前点击尚未发送。只重找原名，不补点旧位置。
    for attempt in range(vision.MAX_RETRIES+1):
        if attempt:
            vision.wait_retry(ctx,attempt)
        card,frame=locate(ctx,name)
        sent=ctx.delivered
        ctx._gear_card=card
        try:
            ctx.click(card.x,card.y)
            break
        except screen_guard.NavChanged:
            if ctx.delivered!=sent:
                break
        finally:
            ctx._gear_card=None
    else:
        raise menu_recovery.Unreadable("行装列表仍在移动，未重复点击")
    ctx.log("行装整顿  ·  "+name+"  ·  "+"/".join(DROPS[name]))
    return wait_map(ctx,name)


def wait_map(ctx,target):
    """等待指定地图详情的完整回执，加载中不重复点，未开通时也返回实际状态。"""
    from devtools import panels,duel
    # 转场按实际经过时间等待，黑帧和首次加载着色器不消耗重试次数。
    until=time.monotonic()+28
    while time.monotonic()<until:
        ctx.check()
        frame=duel.sample(ctx)
        if frame is not None:
            # 同名和“快速移动”在地图右栏。未解锁时记录前往、追踪两个按钮，不点击。
            page=panels.fixed(frame,"map")
            state=map_state(page,target,frame)
            if not state:
                page=vision.sections(frame,((1358,20,1768,144),(1328,886,1884,1044),
                                            (692,421,1234,699))).safe()
                state=map_state(page,target,frame)
            if state:
                ctx._gear_read=(frame,page)
                return state,frame
            if page.has("确认","取消","购买","补充","是否","领取","进入历练"):
                raise RuntimeError("行装地图出现其他操作提示，没有传送")
        ctx.wait(.09)
    raise menu_recovery.Unreadable("未读到与行装目标一致的地图和按钮，没有传送")


def map_icon(frame):
    """取本次已确认地图中副本徽记的内部图案。仅在内存传递，不跨副本或跨启动缓存。"""
    # 地图上原图标中心 (1385,63)。去掉不同副本共用的六边形亮框，降低同形错配。
    patch=frame[47:79,1369:1401]
    if patch.shape!=(32,32,3) or patch.std()<12:
        raise RuntimeError("地图行装图标未完整显示")
    return cv2.resize(patch,(29,29),interpolation=cv2.INTER_AREA)


def clipped(page):
    """核对 1080p 行装落点裁掉第一行的特例，只许可抬头复读，不代表抵达指定副本。"""
    return bool(page.safe().world() and page.only(("行装整顿",),(748,13,981,56))
                and not page.battle_objective()
                and not page.has("领取","对话","交谈","确认","取消","开启历练","进入历练","挑战中","教学")
                and not any(1000<t.x<1540 and 475<t.y<705 for t in page.labels))


def title_location(page,name,*,at_gate=False):
    """返回唯一同名的正前方行装标题。探索落点全名已匹配时不等金色小字，模糊名才借助分类。"""
    titles=[(t,match) for t in page.labels if 755<t.x<996 and 12<t.y<392 and t.confidence>=.55
            and (match:=closest(t.text))]
    if len(titles)!=1 or titles[0][1]!=name:
        return None
    text=titles[0][0]
    if page.has("手法积累","潜质探索","日常筹备","进入历练","领取奖励"):
        return None
    # 异国拱门常把金字遮到只剩“整顿”。仅探索落点允许完整的五字白名独立命中。
    if at_gate and "".join(text.text.split())==name:
        return text.x,text.y
    if page.only(("行装整顿","行装","整顿"),(text.x-45,text.y+16,text.x+45,text.y+62)):
        return text.x,text.y
    return None


def _front(frame,name):
    """只对落点前方小矩形做文字检测，通过实际坐标返回匹配位置，不使用外部屏幕或旧帧。"""
    if not vision.exploration(frame):
        return None
    region=vision.scan(frame[:460,610:1140])
    page=vision.Page(tuple(vision.Label(t.text,t.x+610,t.y,t.confidence) for t in region.labels))
    return title_location(page,name,at_gate=True)


def _gear_heading(rows):
    """两处局部读数至少一处指向行装，另一处不能指向不同分类。关名和图标另行核实。"""
    from devtools import material_cards
    labels=[vision.Label(w.strip(),0,0,float(q)) for w,q in rows]
    return (any(material_cards.section_word(t)=="行装整顿" for t in labels)
            and not any(material_cards.other_section(t,"行装整顿") for t in labels))


def landing(frame,icon,name=None):
    """用地图中的纹理和行装类别确认正前方落点。成功返回图标中心，偏离路线不推测移动方向。"""
    if not vision.exploration(frame):
        return None
    # 实测狼王落点标题在 (818,165)，会受建筑纹理影响读作狼干。唯一近似名和行装类别足够确认。
    if name in NAMES:
        boxes=((746,145,890,184),(748,147,885,184),(756,176,879,212),(762,174,874,211))
        rows,_=vision.reader().text_recognizer([frame[t:b,l:r] for l,t,r,b in boxes])
        if len(rows)==4:
            found={n for w,q in rows[:2] if q>=.55 and (n:=closest(w))}
            if found and found!={name}:
                return None
            if found and _gear_heading(rows[2:]):
                return 813,130
    if icon is None:
        return None
    # 本机沙漏上方图标中心约 (813,130)。实拍模板匹配 0.978，左侧名字会受建筑纹理干扰。
    area=frame[68:347,690:1150]
    _,value,_,(l,t)=cv2.minMaxLoc(cv2.matchTemplate(area,icon,cv2.TM_CCOEFF_NORMED))
    x,y=l+704,t+82
    if value<.89 or not 767<=x<=991:
        return None
    rows,_=vision.reader().text_recognizer([frame[y+46:y+82,x-57:x+66],frame[y+44:y+81,x-51:x+61]])
    # 徽记已经与本次目标唯一匹配，类别有一框可读即可。若读到另一类则停止。
    if _gear_heading(rows):
        return x,y
    return None


def prompt(page):
    """同时要求探索快捷键、唯一的开启历练交互和非战斗画面，仅限已核实的沙漏落点。"""
    from devtools import hero
    if (not page.safe().world() or page.has("对话","领取","交谈","进入历练","消耗","确认","取消","击败所有敌人",
                                          "挑战中","挑战失败","重新挑战","暂停")):
        return None
    # 行装与材料、手法沙漏共用提示区域，允许左侧出现同一条任务距离。
    return hero.opening_prompt(page) or page.only(("沙漏交互",),(1050,520,1235,610))


def gate_scene(frame):
    """仅定位沙漏名称、左侧战斗目标、右侧交互栏及固定快捷键，返回按图标补充的本帧标签。"""
    boxes=((610,0,1140,460),(54,213,403,307),(949,475,1488,705))
    return gate_page(vision.sections(frame,boxes,vision.exploration(frame)).safe(),frame)


def walk_gate(ctx,name,page,frame):
    """仅在刚刚核实本次传送落点后向前靠近。按 F 单独交给 open_gate，这里不执行交互。"""
    from devtools import beacon,materials,duel
    # 滚石窗格会误中单独的 F 像素条件。异国迈出 0.48 秒后名称已越过上沿，尚未到达交互圈。
    # 行装默认用狼王、督察和乱党已通过的 0.68 秒上限，遇到带文字的交互条会提前松键。
    for step in range(4):
        ctx.check()
        if (not page.safe().world() or page.battle_objective() or page.has("对话","交谈","领取","确认","取消","挑战失败","教学","调查")
                or any(t.text in NAMES and t.text!=name for t in page.labels)):
            raise RuntimeError("行装沙漏旁出现其他交互或目标，已停步")
        if prompt(page) and opening_text(frame):
            return page,frame
        if step==3 or not materials._empty_interaction(page,frame):
            break
        if step and not title_location(page,name):
            # 滚石落点靠近后金色分类与墙面重合，但同名白字仍在 (809,56)。仅已核实到达后允许
            # 使用全名加独立双裁切继续补步，不能把单行标题当成首次传送成功的证据。
            title=page.only((name,),(720,14,1020,396))
            if not title or page.has("潜质探索","日常筹备","手法积累"):
                break
            x,y=title.x,title.y
            clips=[frame[max(0,y-h):y+h,x-w:x+w] for w,h in ((74,18),(70,17))]
            rows,_=vision.reader().text_recognizer(clips)
            if len(rows)!=2 or any(closest(word)!=name or q<.62 for word,q in rows):
                break
        # 滚石实测分两段走 0.48 和 0.16 秒。其余六处已开落点首段沿用 0.68 秒上限。
        duration=.16 if step else .48 if name=="滚石的炮火" else .68
        ctx.log(f"{name} · 靠近第 {step+1} 步，最长 {duration:.2f} 秒")
        beacon.advance(ctx,"forward",duration)
        # 角色有滑步，松键后再读同一帧完整上下文。F 图案只用于提前松键，仍须有交互文字。
        ctx.wait(.31)
        for frame in vision.samples(ctx,observe_only=True):
            if not vision.clear_frame(frame):
                continue
            page=gate_scene(frame)
            if page.blocking_notice() or page.battle_objective() or page.has("对话","交谈","领取","确认","取消","挑战失败","教学","调查"):
                raise RuntimeError("行装沙漏旁出现其他交互，未补步")
            if page.world() and (prompt(page) or title_location(page,name,at_gate=True)):
                break
        else:
            # 未再次核到原名时只等交互，不凭旧方向补步。
            break
    # 滚石第二段松键后标题会先移出画面，交互文字迟一帧出现。此处只观察，不发第三次移动。
    from devtools import panels
    return panels.wait_page(ctx,prompt,"行装开启历练",timeout=4,region="hourglass")


def approach(ctx,name,icon):
    """移动前复核本次传送的同一目标。只往前短走，看到 F 即提前松开，未识别按钮不补按。"""
    from devtools import beacon,materials,duel,panels
    timeout=39.
    until=time.monotonic()+timeout
    ctx.phase="gear_gate"
    raised=False
    landed=False
    checks=0
    next_check=0.
    def locate(frame):
        """优先用本次地图和固定行；偏移或抬头后以两行实测标题确认。"""
        # 图标中心在标题上方 34 像素。两种证据切换时仍用标题位置比较，避免误认成角色移动。
        if result:=_front(frame,name):
            return result
        pos=landing(frame,icon,name)
        return (pos[0],pos[1]+34) if pos else None
    # 无文字的传送帧远快于整页识别。只按 95 毫秒的最小轮询间隔计算保险上界。
    for _ in range(int(timeout/.095)+2):
        ctx.check()
        if time.monotonic()>until:
            break
        # 传送黑场只等下一张，失焦、遮挡和停止信号由 sample 原样抛出，不会自动重新传送。
        frame=duel.sample(ctx)
        if frame is None:
            ctx.wait(.095)
            continue
        if panels.check_earlier_reward(ctx,frame):
            ctx.wait(.12)
            continue
        if location:=locate(frame):
            # 这里只批准走近，不批准进本。沙漏前还有探索栏和交互确认，选阶页再核实关卡全名。
            match=location
            fresh=frame
            break
        elif not raised and vision.exploration(frame):
            # 只有名字被上沿裁掉才需要抬头。两帧都要有空闲快捷栏，且不能有其他交互。
            if not landed:
                landed=True
                ctx.log("已回到探索画面，正核对行装沙漏名称")
            # 完整标题逐帧找，抬头判据按首读及间隔 0、1、2、3、4 秒补查，避免过场刚结束便耗尽。
            if time.monotonic()>=next_check and checks<=vision.MAX_RETRIES:
                checks+=1
                next_check=time.monotonic()+checks-1
                if not clipped(gate_scene(frame)):
                    ctx.wait(.095)
                    continue
                ctx.check()
                again=vision.observe(ctx)
                if again is None:
                    ctx.wait(.085)
                    continue
                if (vision.exploration(again) and clipped(gate_scene(again))
                        and not opening_text(again)):
                    ctx.log("行装标题被屏幕上沿截断，抬头一次后重新核实名称")
                    ctx.raise_view()
                    raised=True
                    ctx.wait(.23)
        ctx.wait(.095)
    else:
        raise menu_recovery.Unreadable("未核对到本次地图对应的行装沙漏，未移动")
    if time.monotonic()>until:
        if landed:
            raise menu_recovery.Unreadable("已回到探索画面，仍未核实"+name+"的沙漏名称，未靠近")
        raise menu_recovery.Unreadable("行装传送后未读到探索画面，未继续")
    ctx.log(f"{name}  ·  已核对行装目标，落点 {match}")
    # 静止落点的快捷键之外须排除其他交互、引导和战斗。每次补步都复核名称。
    page=gate_scene(fresh)
    if (not page.world() or page.has("对话","交谈","领取","确认","取消","击败所有敌人","挑战失败","教学")
            or not (materials._empty_interaction(page,fresh) or prompt(page))):
        raise RuntimeError("行装落点有其他交互，未靠近")
    # 用本帧的快捷栏和交互区一起判断，不要求背景保持静止。
    return walk_gate(ctx,name,page,fresh)


def gate_symbol(frame):
    """检测交互条上的菱形十字和“开启”前缀。路标米数覆盖后半句时也能定位沙漏。"""
    # 实机交互图标中心 (1027,564)，菱形外沿距中心约 12 像素，正中是高亮十字。
    icon=frame[548:581,1011:1044].min(axis=2)>130
    yy,xx=np.ogrid[-16:17,-16:17]
    radius=abs(xx)+abs(yy)
    if (icon[(radius>=11)&(radius<=14)].mean()<.30 or
            icon[(radius>=7)&(radius<=9)].mean()>.32 or icon[15:18,15:18].sum()<4):
        return False
    word,score=vision.words_at(frame,(1059,548,1100,580))[0]
    return word=="开启" and score>=.54


def gate_page(page,frame):
    """仅替换被任务距离遮住的首行提示。保留其他交互和真实标题，选阶时再读完整副本名。"""
    if not page.world() or page.battle_objective() or page.has("领取","交谈","调查","宝箱","确认","取消","挑战中","暂停"):
        return page
    if prompt(page) or not gate_symbol(frame):
        return page
    # 只用图案定位，不伪造被遮住的后半句读数。交互栏第二行出现其他选项时不补。
    items=[t for t in page.labels if 1000<t.x<1540 and 475<t.y<705]
    if any(abs(t.y-564)>28 or not (t.text.startswith("开启") or re.fullmatch(r"[0-9]+m",t.text)) for t in items):
        return page
    return vision.Page((*page.labels,vision.Label("沙漏交互",1102,564)))


def opening_text(frame):
    """实机开启提示位于交互栏第一行，任一完整文字框命中即可，不依赖键帽底色。"""
    if frame is None:
        return False
    labels=vision.words_at(frame,(1051,546,1153,584),(1052,548,1152,580))
    return any(word.strip()=="开启历练" and score>=.55 for word,score in labels) or gate_symbol(frame)


class GatePromptMissing(menu_recovery.Unreadable):
    """没有发送交互且连续补读未恢复同一沙漏。调用方可从当前探索页重新定位。"""


def open_gate(ctx,name,page,frame):
    """到达目标沙漏后按一次交互。标题与开启提示已核实，选阶页还要匹配本次副本名。"""
    from devtools import panels,screen_guard,field
    if not prompt(page):
        raise RuntimeError("没有看到唯一的开启历练，未交互")
    ctx.phase="gate_key"
    sent=ctx.delivered
    # 靠近后可能滑出交互范围。只在没有发过 F 时尝试六帧，入场后仍由选阶页核对原副本名。
    for current in vision.samples(ctx,initial=frame,notify_after=2,observe_only=True):
        if current is None or not opening_text(current):
            continue
        if current is not frame:
            # 未按下的上一帧不再授权新动作。英雄关需复核标题、同一类型与唯一开启项。
            if name==panels.HERO:
                latest=gate_page(panels.regions(current,"hourglass"),current)
                if not field.target(latest,"hero_open"):
                    continue
            elif not prompt(gate_scene(current)):
                continue
        try:
            ctx.key("interact",.055)
            break
        except screen_guard.NavChanged:
            if ctx.delivered!=sent:
                break
    else:
        if ctx.delivered==sent:
            raise GatePromptMissing("多次核对未见同一沙漏的开启提示，未按 F")
    return panels.wait_page(ctx,lambda p:p.has("进入历练") and clean_page(p).only((name,),(80,20,231,92)),
                            name+"选阶",region="entry")


def combat_ready(frame):
    """核实同一材料或行装战斗帧的倒计时和未完成目标。返回是否可建立本场模板。"""
    from devtools import duel
    clock,objective=duel.read(frame,(duel.CLOCK,duel.OBJECTIVE))
    pattern=r"击败所有敌人[:;；]?([0-9]{1,2})/([0-9]{1,2})"
    match=re.fullmatch(pattern,objective)
    if not duel.TIME.fullmatch(clock) or not match:
        # 围绕原 1080p 时钟与敌人数分别收窄上下空白和扩大末位数字区。每次只补读缺失的两块，
        # 读全的零时钟、已完成目标和相互冲突的计数不能被另一套裁切推翻。
        if not duel.TIME.fullmatch(clock):
            clocks=duel.read(frame,((925,157,1023,192),(923,152,1026,197)))
            valid={s for s in clocks if duel.TIME.fullmatch(s)}
            if len(valid)!=1:
                return False
            clock=valid.pop()
        if not match:
            goals=duel.read(frame,((72,251,285,290),(66,244,302,295)))
            values={m.groups() for s in goals if (m:=re.fullmatch(pattern,s))}
            if len(values)!=1:
                return False
            done,total=values.pop()
        else:
            done,total=match.groups()
    else:
        done,total=match.groups()
    return any(ch in "123456789" for ch in clock) and 0<=int(done)<int(total)<=99


def _menu(ctx,page,frame,*,preview):
    """从探索、主菜单或待办进入行装整顿。仅真实开战需要本次首次核对操作模式。"""
    from devtools import field,panels,combat,lineup,beacon
    check=not preview and not combat.confirmed(ctx)
    if check:
        page,frame=lineup.leave_agenda(ctx,page,frame)
    if page.world():
        anchor=field.target(page,"menu",frame)
        if (not anchor or page.has("交谈","对话","取消","确认","挑战中","击败所有敌人")
                or page.has("领取奖励") and not beacon.prompt(frame,page)
                or not (panels._gate_switch(ctx,page,frame,anchor) if page.has("开启历练")
                        else panels.menu_ready(ctx,frame,anchor))):
            raise RuntimeError("当前不在空闲探索界面，未打开行装菜单")
        ctx.check()
        ctx.phase="menu"
        ctx.key("esc",.06)
        main=True
    else:
        main=page.main_menu()
    if main:
        if check:
            panels.simple(ctx)
        panels.wait_click(ctx,"agenda")
        panels.wait_click(ctx,"training")
    elif check:
        raise RuntimeError("首次检查战斗设置请从城市、主菜单或历练开始")
    elif not field.target(page,"agenda_back"):
        if not field.target(page,"training"):
            raise RuntimeError("未确认待办或历练菜单，未选择副本")
        panels.wait_click(ctx,"training")
    elif cards(page) or cards(panels.regions(frame,"gear_cards")):
        # 起点识别只读到历练标题也很常见。同帧卡名与同列“前往”已出现时直接横滑，不点已选栏目。
        ctx.log("已在行装列表，直接定位卡片")
        return
    panels.wait_click(ctx,"gear_list")


def navigate(ctx,target,*,tier=0,preview=False,quota=None,map_only=False):
    """原行装目标、上限与预览模式不变。只从原地无法读清的导航页恢复，不重启战斗。"""
    name=resolve(target)
    return menu_recovery.route(ctx,lambda:_navigate(ctx,name,tier=tier,preview=preview,quota=quota,map_only=map_only),
                               stage=name)


def _navigate(ctx,target,*,tier=0,preview=False,quota=None,map_only=False):
    """导航并选阶，返回实际档位。仅地图预览返回地图状态，未解锁时不代替玩家追踪或开图。"""
    from devtools import panels,tiers,field,combat,lineup
    name=resolve(target)
    tiers.validate(tier)
    if quota is not None and (quota.stage!=name or preview or map_only or quota.tier not in (None,tier)):
        raise ValueError("行装任务与所选副本或预算不一致")
    if map_only and not preview:
        raise ValueError("地图检查不能进入战斗")
    ctx.log(f"行装整顿  ·  {name}  ·  {'只看地图' if map_only else tiers.title(tier)}")
    page,frame=panels.start(ctx)
    page=clean_page(page)
    # 只从同一副本的选阶页退出，绝不从其他副本、未确认的对话框或战斗中全局按 Esc。
    if page.has("进入历练"):
        if not page.only((name,),(80,20,231,92)):
            raise RuntimeError("选阶页面与指定行装不同，未进入")
        if map_only or not preview and not combat.confirmed(ctx):
            page,frame=lineup.leave_preview(ctx,name,page,frame)
    # 从选阶页返回时常已站在目标沙漏旁。仅同名、同类且有开启交互时，跳过列表和传送。
    if not map_only and prompt(page) and title_location(page,name):
        if not preview and not combat.confirmed(ctx):
            ctx.phase="menu"
            ctx.key("esc",.055)
            panels.simple(ctx)
            panels.wait_page(ctx,lambda p:p.main_menu(),"主菜单",region="agenda")
            ctx.phase="back"
            ctx.key("esc",.055)
            page,frame=panels.wait_page(ctx,lambda p:prompt(p) and title_location(p,name),
                                        name+"原地沙漏",region="hourglass")
        ctx.log(name+" · 已在同名行装沙漏旁，直接打开选阶")
        page,frame=open_gate(ctx,name,page,frame)
    elif (not map_only and not page.has("进入历练") and page.world() and not vars(ctx).get("_replay_stage")
          and (preview or combat.confirmed(ctx)) and title_location(page,name,at_gate=True)):
        # 上轮已落地却尚未走进交互圈时，用当前同名沙漏继续，不重新进菜单、翻卡和传送。
        ctx.phase="gear_gate"
        ctx.log(name+" · 已在同名行装落点，直接走近")
        page,frame=walk_gate(ctx,name,gate_scene(frame),frame)
        page,frame=open_gate(ctx,name,page,frame)
    elif not page.has("进入历练"):
        state=map_state(page,name,frame)
        if not state:
            _menu(ctx,page,frame,preview=preview)
            state,frame=open_map(ctx,name)
        if map_only:
            return state
        if not state.ready:
            panels.leave_map(ctx,name)
            raise panels.TravelUnavailable(name+"地图只有前往和追踪，已返回，未进本")
        if not preview and not combat.confirmed(ctx):
            raise RuntimeError("本次运行尚未检查简化模式，请从城市或历练菜单开始")
        try:
            icon=map_icon(frame)
        except RuntimeError:
            # 地图纹理模糊时仍可使用唯一名称与行装整顿两行证明，禁止无目标走动。
            icon=None
        # 地图详情已确认同名及「快速移动」。保留本帧按钮，避免重复走完整地图识别。
        ctx.phase="gear_map"
        observed=vars(ctx).get("_gear_read")
        page=observed[1] if observed and observed[0] is frame else page
        panels.transfer(ctx,name,page,frame)
        page,frame=approach(ctx,name,icon)
        page,frame=open_gate(ctx,name,page,frame)
    # 只看档位和正式进入都在选阶页完成，不能借沙漏上的交互提示授权点选难度。
    ctx.phase="gear_enter"
    page,frame,chosen=tiers.select(ctx,name,tier,page,frame)
    if preview:
        return chosen
    if quota is not None:
        quota.pin(name,chosen)
    # 行装与其他普通副本共用同号同阶的入口核验。连刷时连续核实单价和余额，预览不会走到此处。
    from devtools import materials
    frame,button=materials._entry_button(ctx,name,chosen,page,frame,quota)
    panels._enter(ctx,name,frame,button,quota=quota,tier=chosen)
    # 唯一允许激活行装战斗检测的位置，不能从任意探索画面接手攻击。
    ctx.gear_stage=name
    return chosen


def run(ctx,target,*,tier=0,quota=None,seek_reward=False):
    """从行装列表到战后奖励点。只返回战斗和接近结果，任何实际领取均由预算流程发起。"""
    from devtools import duel
    name=resolve(target)
    if quota is not None and seek_reward:
        raise ValueError("连刷按预算寻找一次奖励，不能与单场接近共用")
    stage=navigate(ctx,name,tier=tier,quota=quota)
    ctx.log(f"{name}  ·  已进入第 {stage} 阶，等待倒计时")
    try:
        done,result=duel.run(ctx,boss=True)
    finally:
        ctx.gear_stage=None
    if not done or not result or "失败" in result:
        raise RuntimeError("未确认本局行装战斗已结束，不领取奖励")
    if quota is not None:
        # 这里只报告离场状态。连刷与单场接近都要在公共入口另行核实本局奖励。
        return result+"。等待核实本场奖励"
    if seek_reward:
        from devtools import dungeon_recovery
        return dungeon_recovery.after_win(ctx,name,stage)
    return result+"。未领取或再战"
