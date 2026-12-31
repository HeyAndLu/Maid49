"""行装整顿的横向列表、同名地图和套装索引。仅读取游戏画面，不调用网络服务。"""
from modules.dungeon import click_result, reading, locating
from modules.recovery import clicks
from modules.recovery import incidents, retrying
from contextvars import ContextVar
from dataclasses import dataclass
import re
import time

import cv2
import numpy as np
from modules.control.vision import position, vision
from modules.recovery import menu_recovery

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
# 公共看护在同步按下路径只传画面。当前调用的关名仅用于否决异关，绝不代替本帧实测。
_GATE_STAGE=ContextVar("dungeon_gate_stage",default=None)
_GATE_WALK=ContextVar("dungeon_gate_walk",default=None)
NAMES=tuple(DROPS)
vision.ocr_review.register_terms(NAMES)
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
        if position.inside(t.x,t.y,(1430,96,1695,155)) and word.endswith("阶"):
            level=re.fullmatch(r"(.{4,6}?)[·]?([一二三四五六]阶)",word)
            if level and (name:=closest(level[1])):
                word=name+"·"+level[2]
        elif position.inside(t.x,t.y,(80,20,231,92)) or position.inside(t.x,t.y,(1390,30,1600,101)):
            word=closest(t.text) or t.text
        labels.append(t if word==t.text else vision.Label(word,t.x,t.y,t.confidence,bounds=t.bounds,sample=t.sample))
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


CARD_BOX=(658,815,1542,864)


def list_page(frame):
    """按行合并横滑列表，标题与按钮区域均保留整字。"""
    # 为候选区端点的标题、分类和前往保留半字以上的取景。实际命中仍由 cards 按原列裁决。
    return locating.regions(frame,(12,0,301,149),(207,258,519,842),
                            (460,274,1756,374),(539,790,1677,889))


def cards(page):
    """横向滚动中，以当前列真实名称和前往按钮双向配对。错序、重名、跨列均不给落点。"""
    from modules.session.navigation import field
    if (not page or not field.target(page,"gear_list") or page.blocking_notice()
            or page.has("取消","确认","领取","补充","购买","进入历练","挑战失败","兑换","放弃")):
        return ()
    words=[(t,closest(t.text)) for t in page.labels if position.inside(t.x,t.y,(540,301,1676,347))
           and t.confidence>=.55 and closest(t.text) and locating.measured(t)]
    buttons=[t for t in page.labels if t.text=="前往" and position.inside(t.x,t.y,CARD_BOX)
             and locating.measured(t)]
    result=[]
    # 标题比按钮左偏约 59，同一列距约 283。相邻候选的扩展区相交时禁止替换。
    def linked(label,button):
        column=label.x+59
        # 按钮全字必须在本列两条中线内。邻列标题漏读时也不借用越界的“前往”。
        return (position.near(button.x,button.y,column,label.y+514)
                and (column-button.bounds[0])*2<283 and (button.bounds[2]-column)*2<283)
    for label,name in sorted(words,key=lambda row:row[0].x):
        peers=[b for b in buttons if linked(label,b)]
        if len(peers)>1 or sum(other==name for _,other in words)!=1:
            return ()
        if not peers or not locating.ordinary(label) or not locating.ordinary(peers[0]):
            continue
        button=peers[0]
        if sum(linked(t,button) for t,_ in words)!=1:
            return ()
        if result:
            gap=NAMES.index(name)-NAMES.index(result[-1].name)
            if gap<1 or not position.near(button.x,button.y,result[-1].x+283*gap,result[-1].y):
                return ()
        result.append(Card(name,button.x,button.y))
    return tuple(result)


def verify_card(frame,card):
    """临按复核原点仍被原卡的前往文字覆盖。位置变化只重新定位，不点推算点。"""
    if not isinstance(card,Card) or card.name not in NAMES or not position.inside(card.x,card.y,CARD_BOX):
        return None
    page=list_page(frame)
    matches=[c for c in cards(page) if c.name==card.name]
    if len(matches)!=1:
        return None
    current=matches[0]
    actual=[t for t in page.labels if t.text=="前往" and (t.x,t.y)==(current.x,current.y)]
    if len(actual)==1 and locating.contains(actual[0],(card.x,card.y)):
        return actual[0]
    return None


def read_cards(ctx,*,wanted=None,visited=()):
    """等待滑动停稳后读取上下横条和左栏。局部缺行时换一次取景，弹窗和错页不输入。"""
    on_page=False
    expanded=False
    def probe(frame):
        nonlocal on_page,expanded
        # 列表已到、局部标题与按钮仍未配齐时，只给下一张新图一次整页取景。
        if on_page and not expanded:
            expanded=True
            page=vision.recognized(frame).safe()
        else:
            page=list_page(frame)
        if page.check_update().blocking_notice() or page.has("确认","取消","领取奖励","进入历练","购买","消耗"):
            incidents.signal(vars(ctx).get("_source",ctx),"wrong_view",frame=frame)
            raise RuntimeError("行装列表出现其他提示，未翻页或前往")
        row=cards(page)
        if not on_page and page.has("行装整顿") and page.has("历练"):
            on_page=True
            if not row:
                reading.evidence(ctx,frame,"关卡列表",CARD_BOX,title_found=True,unique_count=0,
                                 missing="行装列表已确认，卡名与同列前往尚未唯一配对")
        if not row:
            return None
        clipped=False
        if wanted is not None:
            ids=tuple(NAMES.index(card.name) for card in row)
            if wanted not in ids:
                if ids in visited or min(ids)<wanted<max(ids):
                    return None
                titles=[t for t in page.labels if closest(t.text)==NAMES[wanted]
                        and position.inside(t.x,t.y,(540,301,1676,347))]
                if titles:
                    # 横滑边缘可能只出现标题。仅当实际列序与相邻列相符且整列按钮中心已在
                    # 可见候选区以外时才再翻一段。投影只判方向，绝不产生前往落点。
                    edge=titles[0]
                    right=wanted>max(ids)
                    peer=row[-1] if right else row[0]
                    cx=edge.x+59
                    l,_,r,_=position.expand(CARD_BOX)
                    if (len(titles)!=1 or not locating.measured(edge) or edge.text!=NAMES[wanted]
                            or not locating.ordinary(edge) or (cx<=r if right else cx>=l)
                            or not position.near(cx,edge.y+514,peer.x+283*(wanted-NAMES.index(peer.name)),peer.y)
                            or any(t.text=="前往" and abs(t.x-cx)*2<283 for t in page.labels)):
                        return None
                    # 确认裁边需要相邻两帧，不为这个正常等待切换为整页识别。
                    clipped=True
                    expanded=True
        return row,frame,page,clipped

    found=reading.confirmed(ctx,probe,ready=lambda item:not item[3],
                            same=lambda a,b:tuple(t.name for t in a[0])==tuple(t.name for t in b[0]))
    if found:
        row,frame,page,_=found
        ctx._gear_read=(frame,page)
        return row,frame
    if on_page:
        raise RuntimeError("仍在行装列表，指定列或前往未稳定，未重复翻动或返回主菜单")
    incidents.signal(vars(ctx).get("_source",ctx),"wrong_view")
    raise menu_recovery.Unreadable("未能读到行装列表的卡名和前往")


def locate(ctx,target):
    """从任意横向位置找到目标副本，返回卡片和原帧。移动方向由已确认的首末卡决定。"""
    name=resolve(target)
    wanted=NAMES.index(name)
    visited=set()
    for turn in range(6):
        row,frame=read_cards(ctx,wanted=wanted,visited=visited)
        for card in row:
            if card.name==name:
                return card,frame
        ids=tuple(NAMES.index(card.name) for card in row)
        if len(visited)>=5:
            break
        visited.add(ids)
        direction=-1 if wanted<min(ids) else 1
        ctx.log(f"行装整顿  ·  已见{row[0].name}至{row[-1].name}，向{'右' if direction>0 else '左'}翻页")
        ctx.slide_gear(direction)
    incidents.signal(vars(ctx).get("_source",ctx),"wrong_view")
    raise menu_recovery.Unreadable("行装列表翻页达到上限，未找到"+name)


def _passive_word(page,frame,word,x):
    """只在未解锁地图复核“前往”和“追踪”，即使通过也不会生成可点击目标。"""
    near=[t for t in page.labels if t.text==word and position.near(t.x,t.y,x,990)]
    if len(near)!=1 or near[0].text!=word:
        return False
    if locating.ordinary(near[0]):
        return True
    if not locating.measured(near[0]) or frame is None or frame.shape!=(1080,1920,3):
        return False
    # 地图未开通时仅报告状态。双裁切跟随各自列内的唯一实读文字。
    cx,cy=near[0].x,near[0].y
    rows=vision.words_at(frame,(cx-31,cy-17,cx+31,cy+17),(cx-34,cy-20,cx+34,cy+20))
    return len(rows)==2 and all(t.strip()==word and vision.PAGE_SCORE<q<=1 for t,q in rows)


def map_state(page,target,frame=None):
    """核验地图右栏的关卡名称和可用按钮，返回传送状态或空。"""
    name=resolve(target)
    page=clean_page(page)
    from modules.dungeon.repeat import supplies
    if (not page or not supplies._map_title(page.safe(),name)
            or page.has("确认","取消","领取","行程","购买","补充","解锁提示","进入历练","是否","放弃","重新挑战")):
        return None
    # 快速移动不消费精力，奖励描述、数字闪动不影响这次传送。
    travel=locating.page_label(page,("快速移动",),(1480,958,1750,1025))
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
    names=[name for t in page.labels if position.inside(t.x,t.y,(1390,30,1600,101)) and (name:=closest(t.text))]
    return map_state(page,names[0],frame) if len(names)==1 else None


def map_text(state):
    """将可见的地图状态转为文字，不由缺少按钮推断账号等级或剧情进度。"""
    return state.name+(" · 可快速移动" if state.ready else " · 仅有前往和追踪")


def open_map(ctx,target):
    """在行装列表选择指定副本。只有同卡未生效可申请一次补点，不在地图上输入。"""
    name=resolve(target)
    ctx.phase="gear_catalog"
    from modules.control import screen_guard
    # 翻页惯性导致按钮在按下前发生变化时，当前点击尚未发送。只重找原名，不补点旧位置。
    for attempt in range(retrying.MAX_RETRIES+1):
        if attempt and not retrying.wait_retry(ctx,attempt,report=False):
            raise menu_recovery.Unreadable("行装原卡重读额度已用尽，未再次点击")
        card,frame=locate(ctx,name)
        sent=ctx.delivered
        prior=vars(vars(ctx).get("_source",ctx)).get("_last_click")
        ctx._gear_card=card
        try:
            with click_result.sending(ctx):
                ctx.click(card.x,card.y)
            break
        except screen_guard.NavChanged:
            if not click_result.unissued_click(ctx,sent,(card.x,card.y),prior=prior):
                raise
        finally:
            ctx._gear_card=None
    else:
        incidents.signal(vars(ctx).get("_source",ctx),"wrong_view")
        raise RuntimeError("行装列表仍在移动，未重复点击")
    ctx.log("行装整顿  ·  "+name+"  ·  "+"/".join(DROPS[name]))
    # 轮查代理点完即撤权。只有在新图核实原列表未变后才申请同一张卡的普通补点。
    with click_result.outcome(ctx) as outcome:
        result=wait_map(ctx,name,original=card)
        outcome.confirm(result[1])
        return result


def wait_map(ctx,target,*,original=None):
    """等待指定地图详情的完整回执，加载中不重复点，未开通时也返回实际状态。"""
    from modules.session.navigation import panels
    source=vars(ctx).get("_source",ctx)
    until=time.monotonic()+28
    retry_at=time.monotonic()+1.2

    def probe(frame,*,observed=None):
        page=observed if observed is not None else map_page(frame)
        if page.blocking_notice():
            clicks.failed(source,"blocked",frame=frame,blocked_notice=True)
            raise RuntimeError("行装地图出现额外提示，未传送")
        state=map_state(page,target,frame)
        if state:
            return state,frame,page
        if (page.has("确认","取消","购买","补充","是否","领取","进入历练")
                or current_map(page,frame)):
            clicks.failed(source,"wrong_view",frame=frame)
            raise RuntimeError("行装地图出现其他操作或关卡，没有传送")
        return None

    def unchanged(image,*,observed=None):
        if original is None or original.name!=resolve(target):
            return None
        detail=observed if observed is not None else map_page(image)
        if (detail.blocking_notice() or detail.has("快速移动","追踪","进入历练","领取","取消","确认")
                or current_map(detail,image)):
            return None
        page=list_page(image)
        matched=[c for c in cards(page) if c.name==original.name]
        return (page,matched[0]) if len(matched)==1 else None

    # 原卡片清晰且持续未变才允许复核普通前往。暗场或中间页一律转只读。
    while True:
        ctx.check()
        frame=retrying.observe(ctx)
        try:
            detail=map_page(frame) if frame is not None else None
            found=probe(frame,observed=detail) if frame is not None else None
            if found:
                break
            same=frame is not None and original is not None and vision.clear_frame(frame) and unchanged(frame,observed=detail)
        except vision.TimedOverlay as error:
            clicks.failed(source,"read",frame=frame,error=error)
            same=False
        if same and time.monotonic()<retry_at:
            ctx.wait(.09)
            continue
        if same:
            survey=source is not ctx and ctx.phase=="gear_detail"
            if survey:
                ctx.phase="gear_catalog"
            action=vars(source).get("_last_click")
            try:
                retry=click_result.retry_target(ctx,"open",unchanged,failed_frame=frame)
                if retry:
                    fresh,(page_now,current)=retry
                    if time.monotonic()>=until or fresh is not ctx._frame:
                        clicks.failed(source,"motion",frame=fresh)
                        raise RuntimeError("行装前往的复核已经过期，未再次点击")
                    ctx._gear_read=(fresh,page_now)
                    ctx._gear_card=current
                    with click_result.sending(ctx):
                        ctx.click(current.x,current.y)
            finally:
                ctx._gear_card=None
                if vars(source).get("_last_click") is action:
                    clicks.cancel_retry(source)
                if survey and ctx.phase=="gear_catalog":
                    ctx.phase="gear_detail"
        else:
            clicks.failed(source,"read",frame=frame)
        found=reading.confirmed(ctx,probe,initial=frame,deadline=until,failed=True)
        break
    if found:
        state,frame,page=found
        ctx._gear_read=(frame,page)
        return state,frame
    clicks.failed(vars(ctx).get("_source",ctx),"timeout")
    raise RuntimeError("未读到与行装目标一致的地图和按钮，没有传送")


def map_page(frame):
    """地图标题、按钮和中屏遮挡同帧读取。合并图标的标题沿用导航层的同框双读，不生成按钮。"""
    from modules.session.navigation import panels
    page=vision.sections(frame,(vision.text_area((1358,20,1768,144)),vision.text_area((1328,886,1884,1044)),
                                 position.expand((692,421,1234,699)))).safe()
    corrected=panels._map_title(frame,page)
    if corrected is page or len(corrected.labels)!=len(page.labels):
        return corrected
    # 旧导航层去图标后只返回复读框。标题归属仍用原图真实检测到的整行，不用采样框心作证。
    labels=[]
    for raw,item in zip(page.labels,corrected.labels):
        if (not item.bounds and item.sample and locating.measured(raw) and raw.text[1:]==item.text
                and locating.contains(raw,(item.x,item.y))):
            item=vision.Label(item.text,raw.x,raw.y,item.confidence,bounds=raw.bounds,sample=item.sample)
        labels.append(item)
    return vision.Page(tuple(labels)).safe()


class _IconMissing(RuntimeError):
    """同名详情仍可核实，只有可选徽记缺图。"""


def map_icon(frame):
    """按实测地图标题起始边缘还原同名徽记。缺边或仅半边有纹理时交给关名路径。"""
    title=locating.page_label(None,NAMES,(1390,30,1600,101),frame=frame)
    if not locating.measured(title):
        raise _IconMissing("未读清地图标题边界")
    cx,cy=title.bounds[0]-25,title.y
    box=position.shift((1369,47,1401,79),cx-1385,cy-63)
    if not box:
        raise _IconMissing("行装徽记超出原地图标题区域")
    l,t,r,b=box
    patch=frame[t:b,l:r]
    if patch.std()<12 or any(part.std()<6 for part in (patch[:16],patch[16:],patch[:,:16],patch[:,16:])):
        raise _IconMissing("地图行装图标未完整显示")
    return cv2.resize(patch,(29,29),interpolation=cv2.INTER_AREA)


def _cropped_clock(frame):
    """只确认镜头需要上抬。国服乱党落点的发光钟楼上方，分类金字有时只剩下沿。"""
    if frame is None or not vision.clear_frame(frame) or not vision.exploration(frame):
        return False
    l,t,r,b=position.expand((636,0,1140,436))
    blue,green,red=cv2.split(frame[t:b,l:r].astype(np.int16))
    # 白蓝沙漏主体在本次实拍中宽 251、顶端约在第 34 行。仅沿同一个竖直结构找顶部金字。
    light=np.uint8((blue>180)&(green>170)&(red>148)&(blue-red>6))
    gold=(red>149)&(green>131)&(red-blue>29)
    hits=[]
    for x,y,w,h,area in cv2.connectedComponentsWithStats(light)[2][1:].tolist():
        cx=x+w//2
        if (not 155<=w<=370 or h<1.32*w or area<.16*w*h or x<=0 or x+w>=r-l
                or not position.inside(l+cx,t+y,(755,0,996,106))):
            continue
        cap=gold[:y,max(0,cx-w//3):min(r-l,cx+w//3)]
        if cap.size==0:
            continue
        # 实测截掉约半行，残余金字在同一窄带内横跨多个字位，必须确实有笔画碰到上边缘。
        yy,xx=np.nonzero(cap)
        if len(xx)<110 or yy.min()>2 or np.ptp(xx)<w*.22:
            continue
        stripe=cap[:min(y,32)]
        if not stripe.size or sum(part.sum()>=18 for part in np.array_split(stripe,4,axis=1))<3:
            continue
        hits.append(cx)
    return len(hits)==1


def clipped(page,frame=None):
    """核对 1080p 行装落点裁掉第一行的特例，只许可抬头复读，不代表抵达指定副本。"""
    if not page.safe().world() or page.has(*NAMES,"手法积累","日常筹备","潜质探索"):
        return False
    heading=page.only(("行装整顿",),(748,13,981,56))
    # 分类与上一行中心最大相距 62，另留半行高度。超过此处继续抬头无助于解除裁边。
    return bool((heading and heading.y<=80 or not heading and _cropped_clock(frame))
                and not page.battle_objective()
                and not page.has("领取","对话","交谈","确认","取消","开启历练","进入历练","挑战中","教学")
                and not any(position.inside(t.x,t.y,(1000,475,1540,705)) and t.text not in NAMES for t in page.labels))


def title_location(page,name,*,at_gate=False):
    """返回唯一同名的正前方行装标题。探索落点全名已匹配时不等金色小字，模糊名才借助分类。"""
    titles=[(t,match) for t in page.labels if position.inside(t.x,t.y,(755,12,996,392)) and t.confidence>=.55
            and (match:=closest(t.text))]
    if len(titles)!=1 or titles[0][1]!=name:
        return None
    text=titles[0][0]
    if not locating.ordinary(text):
        return None
    if page.has("手法积累","潜质探索","日常筹备","进入历练","领取奖励"):
        return None
    # 异国拱门常把金字遮到只剩“整顿”。仅探索落点允许完整的五字白名独立命中。
    if at_gate and "".join(text.text.split())==name:
        return text.x,text.y
    if any(t.text in ("行装整顿","行装","整顿") and locating.ordinary(t)
           and locating.caption_pair(text,t) for t in page.labels):
        return text.x,text.y
    return None


def _front(frame,name):
    """只对落点前方小矩形做文字检测，通过实际坐标返回匹配位置，不使用外部屏幕或旧帧。"""
    if not vision.exploration(frame):
        return None
    page=locating.regions(frame,(610,0,1140,460))
    return title_location(page,name,at_gate=True)


def _gear_heading(rows):
    """两处局部读数至少一处指向行装，另一处不能指向不同分类。关名和图标另行核实。"""
    from modules.dungeon import material_cards
    labels=[vision.Label(w.strip(),0,0,float(q)) for w,q in rows]
    return (any(material_cards.section_word(t)=="行装整顿" for t in labels)
            and not any(material_cards.other_section(t,"行装整顿") for t in labels))


def landing(frame,icon,name=None):
    """用地图中的纹理和行装类别确认正前方落点。成功返回图标中心，偏离路线不推测移动方向。"""
    if not vision.exploration(frame):
        return None
    if name in NAMES:
        actual=locating.page_label(None,NAMES,(746,145,890,184),frame=frame)
        if actual:
            if actual.text!=name:
                return None
            # 锚点是本帧标题。图标与分类行分别位于它的上方和下方。
            return actual.x,actual.y-34
    if icon is None:
        return None
    # 沙漏上方图标中心约 (813,130)。实拍模板匹配 0.978，左侧名字会受建筑纹理干扰。
    # 以同一个中心范围搜索完整徽记。模板留边只补足取景，不再用第二个窄框否决。
    match=position.find_template(frame,(690,68,1150,347),icon,min_score=.89,gap=.06)
    if not match:
        return None
    x,y,_=match
    patch=frame[y-14:y+15,x-14:x+15]
    if patch.shape!=icon.shape:
        return None
    # 整体高分仍需四侧均与同一关的图案吻合，不凭单边亮框通过。
    for part in (np.s_[:14,:],np.s_[15:,:],np.s_[:,:14],np.s_[:,15:]):
        if patch[part].std()<6 or cv2.matchTemplate(patch[part],icon[part],cv2.TM_CCOEFF_NORMED)[0,0]<.60:
            return None
    rows=vision.words_at(frame,(x-57,y+46,x+66,y+82),(x-51,y+44,x+61,y+81))
    # 徽记已经与本次目标唯一匹配，类别有一框可读即可。若读到另一类则停止。
    if _gear_heading(rows):
        return x,y
    # 标题仅被局部遮挡时，从图标下方的实测分类补证。明确看到另一分类时不能覆盖。
    from modules.dungeon import material_cards
    if any(material_cards.other_section(vision.Label(s,0,0,q),"行装整顿") for s,q in rows):
        return None
    category=vision.local_label(frame,("行装整顿",),(690,112,1150,430),heading=True)
    if category and category.y>y and position.near(category.x,category.y,x,y+64):
        return x,y
    return None


def prompt(page):
    """同时要求探索快捷键、唯一的开启历练交互和非战斗画面，仅限已核实的沙漏落点。"""
    from modules.dungeon import hero
    if (not page.safe().world() or page.has("对话","领取","交谈","进入历练","消耗","确认","取消","击败所有敌人",
                                          "挑战中","挑战失败","重新挑战","暂停")):
        return None
    # 行装与材料、手法沙漏共用提示区域，允许左侧出现同一条任务距离。
    action=hero.opening_prompt(page) or locating.page_label(page,("沙漏交互",),(1050,520,1235,610))
    return action if locating.measured(action) else None


def gate_scene(frame):
    """仅定位沙漏名称、左侧战斗目标、右侧交互栏及固定快捷键，返回按图标补充的本帧标签。"""
    boxes=((260,0,1662,738),(54,213,403,307))
    return gate_page(locating.regions(frame,*boxes,base=vision.exploration(frame)),frame)


def _clock_in_front(frame):
    """只决定落点需不需要再观察和缩短首步。实体轮廓不代替关名、朝向或 F 交互。"""
    l,t,r,b=position.expand((548,36,1102,718))
    blue,green,red=cv2.split(frame[t:b,l:r].astype(np.int16))
    light=np.uint8((blue>180)&(green>170)&(red>148)&(blue-red>6))
    return any(115<=w<=420 and h>=1.2*w and n>.13*w*h
               and position.inside(x+l+w//2,y+t,(660,0,975,333))
               for x,y,w,h,n in cv2.connectedComponentsWithStats(light)[2][1:].tolist())


def walk_gate(ctx,name,page,frame):
    """仅在刚刚核实本次传送落点后向前靠近。按 F 单独交给 open_gate，这里不执行交互。"""
    from modules.dungeon.repeat import beacon
    from modules.dungeon import materials
    # 仅将本次已核实同名落点后的连续短步交给紧接着的 F。调镜、换焦点或额外输入均使它失效。
    origin=(ctx.game,ctx.focus_epoch,ctx.delivered,ctx.camera_segments)
    ctx._gear_walk=None
    def handoff(current):
        if (step and origin==(ctx.game,ctx.focus_epoch,ctx.delivered-step,ctx.camera_segments)
                and current is ctx._frame and ctx.frame_epoch==ctx.focus_epoch):
            ctx._gear_walk=(name,current,ctx.game,ctx.focus_epoch,ctx.delivered,ctx.camera_segments)
    # 滚石窗格会误中单独的 F 像素条件。异国迈出 0.48 秒后名称已越过上沿，尚未到达交互圈。
    # 行装默认用狼王、督察和乱党已通过的 0.68 秒上限，遇到带文字的交互条会提前松键。
    for step in range(4):
        ctx.check()
        if (not page.safe().world() or page.battle_objective() or page.has("对话","交谈","领取","确认","取消","挑战失败","教学","调查")
                or any(t.text in NAMES and t.text!=name for t in page.labels)):
            incidents.signal(ctx,"wrong_view")
            raise RuntimeError("行装沙漏旁出现其他交互或目标，已停步")
        if prompt(page) and opening_text(frame):
            handoff(frame)
            return page,frame
        if step==3 or not materials._empty_interaction(page,frame):
            break
        if step and not title_location(page,name,at_gate=True):
            # 当前同名白字已足以交接短步，不强求被墙面遮住的分类和两次同字复读。
            # 侧向偏移仍按实测同名补定位，异类或另一完整关名不会授权前进。
            if (page.has("潜质探索","日常筹备","手法积累")
                    or any((other:=closest(t.text)) and other!=name for t in page.labels)
                    or not locating.page_label(page,(name,),(720,14,1020,396),frame=frame)):
                break
        # 滚石实测分两段走 0.48 和 0.16 秒。其余六处已开落点首段沿用 0.68 秒上限。
        duration=.16 if step else .48 if name=="滚石的炮火" else .68
        if not step and not _clock_in_front(frame):
            # 狼王关名已可读但主体未稳定时，原 .68 秒会走出原目标；分段后每步仍须有同名或交互。
            duration=.34
        ctx.log(f"{name} · 靠近第 {step+1} 步，最长 {duration:.2f} 秒")
        beacon.advance(ctx,"forward",duration)
        # 角色有滑步，松键后再读同一帧完整上下文。F 图案只用于提前松键，仍须有交互文字。
        ctx.wait(.31)
        def next_gate(image):
            current=gate_scene(image)
            if (current.blocking_notice() or current.battle_objective()
                    or current.has("对话","交谈","领取","确认","取消","挑战失败","教学","调查")
                    or any(t.text in NAMES and t.text!=name for t in current.labels)):
                incidents.signal(ctx,"wrong_view",frame=image)
                raise RuntimeError("行装沙漏旁出现其他交互，未补步")
            if current.world() and (prompt(current) or title_location(current,name,at_gate=True)):
                return current,image
            return None

        found=reading.confirmed(ctx,next_gate)
        if not found:
            raise menu_recovery.Unreadable("松键后未重新核实同一行装沙漏，未补步")
        page,frame=found

    incidents.signal(ctx,"read",frame=frame)
    def wait_prompt(image):
        current=gate_scene(image)
        if prompt(current) and opening_text(image):
            handoff(image)
            return current,image
        return None
    found=reading.confirmed(ctx,wait_prompt,failed=True)
    if not found:
        raise GatePromptMissing("未确认同一行装沙漏的开启提示，未进行交互")
    return found


def approach(ctx,name,icon,*,arrival=None):
    """移动前复核本次传送的同一目标。只往前短走，看到 F 即提前松开，未识别按钮不补按。"""
    from modules.dungeon import materials
    from modules.session.navigation import panels
    timeout=39.
    until=time.monotonic()+timeout
    ctx.phase="gear_gate"
    # 长传送保留原载入期限。出现探索页就切入同一落点的有限复核。
    while time.monotonic()<until-11:
        ctx.check()
        frame=retrying.observe(ctx)
        if frame is not None and vision.exploration(frame):
            break
        ctx.wait(.095)
    else:
        frame=None

    def fallback_location(frame):
        """优先用本次地图和固定行；偏移或抬头后以两行实测标题确认。"""
        # 图标中心在标题上方 34 像素。两种证据切换时仍用标题位置比较，避免误认成角色移动。
        if result:=_front(frame,name):
            return result
        pos=landing(frame,icon,name)
        return (pos[0],pos[1]+34) if pos else None
    # 无文字的传送帧远快于整页识别。只按 95 毫秒的最小轮询间隔计算保险上界。
    delayed=False
    def probe(image):
        nonlocal delayed
        if not vision.exploration(image) or panels.check_earlier_reward(ctx,image,observe_only=True):
            return None
        if image is not ctx._frame:
            return None
        page=gate_scene(image)
        # gate_scene 已包括正前方标题。同图有完整同名及探索证据时不再裁前方重跑识别。
        location=title_location(page,name,at_gate=True) or fallback_location(image)
        if (page.has("对话","交谈","领取","确认","取消","击败所有敌人","挑战失败","教学")
                or any(t.text in NAMES and t.text!=name for t in page.labels)):
            incidents.signal(ctx,"wrong_view",frame=image)
            raise RuntimeError("行装落点有其他交互或目标，未靠近")
        action=prompt(page) if location and page.world() else None
        if location and page.world() and (action or materials._empty_interaction(page,image)):
            if not action and not _clock_in_front(image) and not delayed:
                delayed=True
                ctx.log("已见行装关名，沙漏主体尚未确认，等新画面再决定首步")
                return None
            return location,image,page
        if raised<raise_limit and clipped(page,image) and not opening_text(image):
            return None,image,page
        return None

    # 同一关两次传送各抬一段只移出约 16 像素，首次只能见到金字。每次重新核对遮挡和当前页。
    raise_limit=4
    for raised in range(raise_limit+1):
        found=reading.confirmed(ctx,probe,initial=frame,deadline=until,ready=lambda x:x[0] is not None,
                                same=lambda a,b:a[0] is None and b[0] is None,pause=.095)
        if not found:
            incidents.signal(ctx,"wrong_view")
            raise menu_recovery.Unreadable("仍未核实"+name+"的行装沙漏，未靠近")
        match,fresh,page=found
        if match:
            break
        incidents.signal(ctx,"read",frame=fresh)
        ctx.log(f"行装关名仍在画面上沿外，抬头第 {raised+1}/{raise_limit} 段后重新核实")
        ctx.raise_view()
        ctx.wait(.23)
        frame=None
    # 传送的回执属于这张同名落地图。第一步方向键会改变送达计数，不能等走近后再结清。
    if arrival is not None:
        arrival.confirm(fresh)
    ctx.log(f"{name}  ·  已核对行装目标，落点 {match}")
    return walk_gate(ctx,name,page,fresh)


def _gate_icon(frame,page=None):
    """原图定位完整菱形和十字。只有同行实测的“开启历练”及已知距离标志可以共存。"""
    box=(1011,548,1044,581)
    l,t,r,b=position.expand(box)
    white=(frame[t:b,l:r].min(axis=2)>130).astype(np.float32)
    yy,xx=np.ogrid[-16:17,-16:17]
    radius=abs(xx)+abs(yy)
    rim=(radius>=11)&(radius<=14)
    def density(mask):
        return cv2.matchTemplate(white,mask.astype(np.float32),cv2.TM_CCORR)/max(1,int(mask.sum()))
    score=density(rim)
    valid=(score>=.30)&(density((radius>=7)&(radius<=9))<=.32)&(density(radius<=1)>=.79)
    for side in (xx<0,xx>0,yy<0,yy>0):
        valid&=density(rim&side)>=.20
    if not valid.any():
        return None
    scores=np.where(valid,score,0.)
    peaks=(scores==cv2.dilate(scores,np.ones((17,17),np.uint8)))&valid
    candidates=np.argwhere(peaks)
    if not len(candidates):
        return None
    page=page or locating.regions(frame,(995,474,1540,705))
    action=locating.page_label(page,("开启历练",),(1050,520,1235,610),frame=frame)
    if not action or not _opening_words(frame,action):
        return None
    hits=[]
    for py,px in candidates:
        x,y=l+int(px)+16,t+int(py)+16
        # 文字须在图标右侧、同行。用本帧文字边界，不能截取任意“开启”前缀。
        left,top,right,bottom=action.bounds
        overlap=min(bottom,y+17)-max(top,y-16)
        if (left<=x or left-(x+17)>right-left or action.x<=x+16
                or overlap*3<min(33,bottom-top)):
            continue
        peers=[item for item in page.labels if x-27<item.x<x+513 and y-89<item.y<y+141
               and item is not action and not action.same_detection(item)]
        if peers:
            marker=peers[0]
            if (len(peers)!=1 or not locating.ordinary(marker)
                    or not re.fullmatch(r"[1-9][0-9]{0,3}m",marker.text)
                    or marker.x>=action.x or marker.y>action.y or marker.bounds[3]<top):
                continue
        hits.append(((x-16,y-16,x+17,y+17),action))
    return hits[0] if len(hits)==1 else None


def _opening_words(frame,action):
    """仅认同一实测行的完整开启文字，残字“开启m”只能走材料页转镜复核。"""
    if not locating.measured(action) or action.text!="开启历练":
        return False
    return _verified_opening(frame,action) is not None


def _verified_opening(frame,action):
    """核对完整原文与相邻交互。原框不清才要求两次独立裁切支持。"""
    from dataclasses import replace
    if not locating.measured(action) or action.text!="开启历练":
        return None
    l,t,r,b=action.bounds
    # 英雄沙漏与燃烧实验取景不同，左菱形可能紧贴文字框。保留原框和只加上下留白的取景，
    # 宽框保留作冲突核查。不得裁掉文字、删除识别字符，或拿相邻交互代替原按钮。
    pads=((0,0),(1,1),(0,3),(2,4),(3,3),(5,4),(7,5))
    boxes=tuple(dict.fromkeys((max(0,l-x),max(0,t-y),min(1920,r+x),min(1080,b+y)) for x,y in pads))
    rows=vision.words_at(frame,*boxes)
    if any(score>=.55 and word.startswith("开启") and len(word)>=4 and word!="开启历练"
           for word,score in rows):
        return None
    if locating.ordinary(action):
        return action
    scores=sorted((q for w,q in rows if w=="开启历练" and vision.PAGE_SCORE<q<=1),reverse=True)
    return replace(action,confidence=scores[1]) if len(scores)>=2 else None


def gate_symbol(frame):
    """必须确认同一行的完整图标和实测交互文字。"""
    return _gate_icon(frame) is not None


def _recover_opening(page,frame):
    """仅复核实测的唯一弱字框。保留相邻交互，交给原来的关名及歧义判据。"""
    weak=locating.unique(page,("开启历练",),(1050,520,1235,610),minimum=.55)
    if weak and not locating.ordinary(weak) and (checked:=_verified_opening(frame,weak)):
        return vision.Page(tuple(checked if item is weak else item for item in page.labels))
    return page


def gate_page(page,frame):
    """仅替换被任务距离遮住的首行提示。保留其他交互和真实标题，选阶时再读完整副本名。"""
    if not page.world() or page.battle_objective() or page.has("领取","交谈","调查","宝箱","确认","取消","挑战中","暂停"):
        return page
    page=_recover_opening(page,frame)
    if prompt(page):
        return page
    hit=_gate_icon(frame,page)
    if not hit:
        return page
    _,action=hit
    proof=vision.Label("沙漏交互",action.x,action.y,action.confidence,bounds=action.bounds)
    return vision.Page((*page.labels,proof))


def _near_clock(frame,action):
    """靠近后的同帧蓝白沙漏。实拍主体宽 348、高 698，顶部被裁，底座与交互提示同侧相邻。"""
    if not locating.measured(action):
        return False
    l,t,r,b=position.expand((515,0,1130,733))
    blue,green,red=cv2.split(frame[t:b,l:r].astype(np.int16))
    light=np.uint8((blue>180)&(green>170)&(red>148)&(blue-red>6))
    bodies=[]
    for x,y,w,h,n in cv2.connectedComponentsWithStats(light)[2][1:].tolist():
        cx=l+x+w//2
        if (not 235<=w<=500 or not 1.3*w<=h<=3.1*w or not .18*w*h<n<.8*w*h
                or not position.inside(cx,t+y,(639,0,900,54)) or x<=0 or x+w>=r-l
                or not action.x>l+x+w or not t+y<action.y<t+y+h):
            continue
        # 沙漏双柱与宽底座，排除天空、地板光斑或单列光柱。
        body=light[y:y+h,x:x+w]
        left,right=np.array_split(body,2,axis=1)
        if (all(np.count_nonzero(side.any(axis=1))>=.58*h for side in (left,right))
                and body[:h//3].sum(1).max()>=.65*w and body[-h//3:].sum(1).max()>=.33*w):
            bodies.append(cx)
    return len(bodies)==1


def opening_text(frame,*,name=None):
    """交互前重查原沙漏和完整实测提示，未知的开启类操作或相邻关卡均不可放行。"""
    if frame is None:
        return False
    from modules.dungeon import hero, material_cards, materials
    bound=_GATE_STAGE.get()
    if bound is not None:
        if name is not None and name!=bound:
            return False
        name=bound
    page=locating.regions(frame,(995,474,1540,705))
    if (page.blocking_notice() or page.has("领取奖励","开启对话","交谈","宝箱","取消","确认","放弃","调查")
            or any(t.text.startswith("开启") and t.text!="开启历练" for t in page.labels)):
        return False
    # 首次合图常因透明底把完整“开启历练”读成 0.58～0.61。保留原框、米数和其它交互，
    # 原框内多种裁切再次读全后再核唯一性，不因图标边缘断开退回主菜单。
    page=_recover_opening(page,frame)
    action=hero.opening_prompt(page)
    if not _opening_words(frame,action) and not _gate_icon(frame,page):
        return False
    if name is None:
        return True
    base=vision.exploration(frame)
    if not base:
        return False
    stage=locating.regions(frame,(314,12,1608,535),(54,213,403,307),base=base)
    names=(*material_cards.DESTINATIONS,*NAMES,hero.NAME)
    if (not stage.world() or stage.battle_objective() or stage.blocking_notice()
            or any(t.text in names and t.text!=name for t in stage.labels)):
        return False
    if name in NAMES:
        if title_location(stage,name,at_gate=True) or locating.page_label(stage,(name,),(720,14,1020,396),frame=frame):
            return True
        # 已读全的关名在贴近沙漏后会越过上沿。此处只开选阶页，不授权选阶或进入。
        walk=_GATE_WALK.get()
        if not walk or not walk(name) or stage.has("手法积累","潜质探索","日常筹备"):
            return False
        if any((other:=closest(item.text)) and other!=name for item in stage.labels):
            return False
        return _opening_words(frame,action) and _near_clock(frame,action)
    return bool(name in names and materials._gate_name(frame,stage,name))


class GatePromptMissing(menu_recovery.Unreadable):
    """没有发送交互且连续补读未恢复同一沙漏。调用方可从当前探索页重新定位。"""


def open_gate(ctx,name,page,frame):
    """一次性传递同名落点的靠近事实。按下前仍要独立检查新画面的沙漏和开启提示。"""
    link=vars(ctx).pop("_gear_walk",None)
    def valid(target):
        return bool(link and name==target==link[0] and link[1] is frame and link[2] is ctx.game
                    and link[3:]==(ctx.focus_epoch,ctx.delivered,ctx.camera_segments)
                    and ctx.phase=="gate_key" and not ctx.focus_pending.is_set())
    token=_GATE_WALK.set(valid if link and name in NAMES and ctx.phase=="gear_gate" and ctx._frame is frame else None)
    try:
        return _open_gate(ctx,name,page,frame)
    finally:
        _GATE_WALK.reset(token)


def _open_gate(ctx,name,page,frame):
    """到达目标沙漏后按一次交互。标题与开启提示已核实，选阶页还要匹配本次副本名。"""
    from modules.session.navigation import panels
    from modules.control import screen_guard
    from modules.session.navigation import field
    if not prompt(page):
        incidents.signal(ctx,"wrong_view")
        raise RuntimeError("没有看到唯一的开启历练，未交互")
    ctx.phase="gate_key"
    sent=ctx.delivered
    # 靠近后可能滑出交互范围。只在没有发过 F 时尝试六帧，入场后仍由选阶页核对原副本名。
    for current in retrying.samples(ctx,initial=frame,observe_only=True):
        if (not vision.clear_frame(current) or current is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch
                or not opening_text(current,name=name)):
            incidents.signal(ctx,"read",frame=current)
            continue
        if current is not frame:
            # 未按下的上一帧不再授权新动作。英雄关需复核标题、同一类型与唯一开启项。
            if name==panels.HERO:
                latest=gate_page(panels.regions(current,"hourglass"),current)
                if not field.target(latest,"hero_open"):
                    incidents.signal(ctx,"read",frame=current,expected="关卡列表",target_valid=False)
                    continue
            else:
                latest=gate_scene(current)
                if any(t.text in NAMES and t.text!=name for t in latest.labels):
                    incidents.signal(ctx,"wrong_view",frame=current)
                    raise RuntimeError("沙漏已指向其他关卡，未按 F")
                if not prompt(latest):
                    incidents.signal(ctx,"read",frame=current,expected="关卡列表",target_valid=False)
                    continue
        binding=_GATE_STAGE.set(name)
        ctx._gate_name=name
        try:
            ctx.key("interact",.055)
            break
        except screen_guard.NavChanged as error:
            incidents.signal(ctx,"motion",frame=getattr(error,"frame",None),error=error)
            if ctx.delivered!=sent:
                break
        finally:
            _GATE_STAGE.reset(binding)
            ctx._gate_name=None
    else:
        if ctx.delivered==sent:
            raise GatePromptMissing("多次核对未见同一沙漏的开启提示，未按 F")
    if ctx.delivered!=sent+1:
        incidents.signal(ctx,"blocked",frame=ctx._frame)
        raise RuntimeError("未核实开启沙漏的实际送达次数，未重复交互")
    with click_result.outcome(ctx) as outcome:
        result=panels.wait_page(ctx,lambda p:p.has("进入历练") and locating.page_label(clean_page(p),(name,),(80,20,231,92)),
                            name+"选阶",region="entry",missing=RuntimeError)
        outcome.confirm(result[1])
        return result


def combat_ready(frame):
    """核实同一材料或行装战斗帧的倒计时和未完成目标。返回是否可建立本场模板。"""
    from modules.combat import duel
    clock,objective=duel.read(frame,(duel.CLOCK,duel.OBJECTIVE))
    pattern=r"击败所有敌人[:：;；]?([0-9]{1,2})/([0-9]{1,2})"
    match=re.fullmatch(pattern,objective)
    if not duel.TIME.fullmatch(clock) or not match:
        # 围绕原 1080p 时钟与敌人数分别收窄上下空白和扩大末位数字区。每次只补读缺失的两块，
        # 读全的零时钟、已完成目标和相互冲突的计数不能被另一套裁切推翻。
        if not duel.TIME.fullmatch(clock):
            clocks=duel.read(frame,((925,157,1023,192),(923,152,1026,197)))
            valid={s for s in clocks if duel.TIME.fullmatch(s)}
            if len(valid)>1:
                return False
            clock=next(iter(valid),None) or locating.value(frame,
                ((925,157,1023,192),(923,152,1026,197)),duel.TIME)
            if not clock:
                return False
        if not match:
            goals=duel.read(frame,((72,251,285,290),(66,244,302,295)))
            values={m.groups() for s in goals if (m:=re.fullmatch(pattern,s))}
            if len(values)>1:
                return False
            if not values:
                raw=locating.value(frame,((72,251,285,290),(66,244,302,295)),pattern)
                match=re.fullmatch(pattern,raw or "")
                if not match:
                    return False
                values.add(match.groups())
            done,total=values.pop()
        else:
            done,total=match.groups()
    else:
        done,total=match.groups()
    return any(ch in "123456789" for ch in clock) and 0<=int(done)<int(total)<=99


def _menu(ctx,page,frame,*,preview):
    """从探索、主菜单或待办进入行装整顿。仅真实开战需要本次首次核对操作模式。"""
    from modules.session.navigation import field, panels
    from modules.combat import combat, lineup
    from modules.dungeon.repeat import beacon
    check=not preview and not combat.confirmed(ctx)
    if check:
        page,frame=lineup.leave_agenda(ctx,page,frame)
    page,frame=reading.navigation(ctx,page,frame)
    if page.world():
        anchor=field.target(page,"menu",frame)
        if (not anchor or page.has("交谈","对话","取消","确认","挑战中","击败所有敌人")
                or page.has("领取奖励") and not beacon.prompt(frame,page)
                or not (panels._gate_switch(ctx,page,frame,anchor) if page.has("开启历练")
                        else panels.menu_ready(ctx,frame,anchor))):
            incidents.signal(vars(ctx).get("_source",ctx),"wrong_view",frame=frame)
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
        with click_result.sending(ctx):
            panels.wait_click(ctx,"agenda")
        with click_result.sending(ctx):
            panels.wait_click(ctx,"training")
    elif check:
        incidents.signal(vars(ctx).get("_source",ctx),"wrong_view",frame=frame)
        raise RuntimeError("首次检查战斗设置请从城市、主菜单或历练开始")
    elif not field.target(page,"agenda_back"):
        if not (field.target(page,"training") or field.target(page,"training",frame)):
            incidents.signal(vars(ctx).get("_source",ctx),"wrong_view",frame=frame)
            raise RuntimeError("未确认待办或历练菜单，未选择副本")
        with click_result.sending(ctx):
            panels.wait_click(ctx,"training")
    elif cards(page) or cards(list_page(frame)):
        # 起点识别只读到历练标题也很常见。同帧卡名与同列“前往”已出现时直接横滑，不点已选栏目。
        ctx.log("已在行装列表，直接定位卡片")
        return
    pending=vars(ctx).get("_panel_source")
    if pending and pending[0]=="training":
        with click_result.outcome(ctx) as outcome:
            _,frame=panels.wait_page(ctx,lambda current:field.target(current,"agenda_back"),
                                    "历练页",region="training",missing=RuntimeError)
            outcome.confirm(frame)
        if cards(list_page(frame)):
            return
    with click_result.sending(ctx):
        panels.wait_click(ctx,"gear_list")
    # 保留 wait_click 签发的原分类与卡名，交给 wait_page 统一判定是否需要一次补点。
    with click_result.outcome(ctx) as outcome:
        def reached(current):
            # 先认本帧同列卡名和前往，常驻分类标题不能证明切栏成功。
            if current.blocking_notice() or current.has("确认","取消","领取","购买","补充","进入历练"):
                return False
            image=ctx._frame
            return bool(image is not None and ctx.frame_epoch==ctx.focus_epoch
                        and (cards(current) or cards(list_page(image))))
        listing,latest=panels.wait_page(ctx,reached,"行装列表",
                                        region="gear_cards",missing=RuntimeError)
        outcome.confirm(latest)


def navigate(ctx,target,*,tier=0,preview=False,quota=None,map_only=False):
    """原行装目标、上限与预览模式不变。只从原地无法读清的导航页恢复，不重启战斗。"""
    name=resolve(target)
    return menu_recovery.route(ctx,lambda:_navigate(ctx,name,tier=tier,preview=preview,quota=quota,map_only=map_only),
                               stage=name)


def _navigate(ctx,target,*,tier=0,preview=False,quota=None,map_only=False):
    """导航并选阶，返回实际档位。仅地图预览返回地图状态，未解锁时不代替玩家追踪或开图。"""
    from modules.session.navigation import panels
    from modules.dungeon import tiers
    from modules.session.navigation import field
    from modules.combat import combat, lineup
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
    at_entry=page.has("进入历练")
    if at_entry:
        tiers.reject_other(ctx,page,frame,name)
        if map_only or not preview and not combat.confirmed(ctx):
            page,frame=lineup.leave_preview(ctx,name,page,frame)
            at_entry=page.has("进入历练")
    # 从选阶页返回时常已站在目标沙漏旁。仅同名、同类且有开启交互时，跳过列表和传送。
    if not at_entry and not map_only and prompt(page) and title_location(page,name):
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
    elif (not map_only and not at_entry and page.world() and not vars(ctx).get("_replay_stage")
          and (preview or combat.confirmed(ctx)) and title_location(page,name,at_gate=True)):
        # 上轮已落地却尚未走进交互圈时，用当前同名沙漏继续，不重新进菜单、翻卡和传送。
        ctx.phase="gear_gate"
        ctx.log(name+" · 已在同名行装落点，直接走近")
        with reading.travel_result(ctx):
            page,frame=walk_gate(ctx,name,gate_scene(frame),frame)
            page,frame=open_gate(ctx,name,page,frame)
    elif not at_entry:
        state=map_state(page,name,frame)
        if state:
            page=map_page(frame)
            state=map_state(page,name,frame)
            if state:
                ctx._gear_read=(frame,page)
        if not state:
            _menu(ctx,page,frame,preview=preview)
            state,frame=open_map(ctx,name)
        if map_only:
            return state
        if not state.ready:
            panels.leave_map(ctx,name)
            raise panels.TravelUnavailable(name+"地图只有前往和追踪，已返回，未进本")
        if not preview and not combat.confirmed(ctx):
            incidents.signal(ctx,"wrong_view")
            raise RuntimeError("本次运行尚未检查简化模式，请从城市或历练菜单开始")
        try:
            icon=map_icon(frame)
        except _IconMissing as error:
            incidents.signal(ctx,"read",frame=frame,error=error)
            # 地图纹理模糊时仍可使用唯一名称与行装整顿两行证明，禁止无目标走动。
            icon=None
        # 地图详情已确认同名及「快速移动」。保留本帧按钮，避免重复走完整地图识别。
        ctx.phase="gear_map"
        observed=vars(ctx).get("_gear_read")
        page=observed[1] if observed and observed[0] is frame else page
        with reading.travel_result(ctx):
            with click_result.outcome(ctx,"wrong_view") as outcome:
                panels.transfer(ctx,name,page,frame)
                page,frame=approach(ctx,name,icon,arrival=outcome)
            page,frame=open_gate(ctx,name,page,frame)
    # 只看档位和正式进入都在选阶页完成，不能借沙漏上的交互提示授权点选难度。
    ctx.phase="gear_enter"
    page,frame,chosen=tiers.select(ctx,name,tier,page,frame)
    if preview:
        return chosen
    if quota is not None:
        quota.pin(name,chosen)
    # 行装与其他普通副本共用同号同阶的入口核验。连刷时连续核实单价和余额，预览不会走到此处。
    from modules.dungeon import materials
    materials.enter_selected(ctx,name,chosen,page,frame,quota)
    # 唯一允许激活行装战斗检测的位置，不能从任意探索画面接手攻击。
    ctx.gear_stage=name
    return chosen


def run(ctx,target,*,tier=0,quota=None,seek_reward=False):
    """从行装列表到战后奖励点。只返回战斗和接近结果，任何实际领取均由预算流程发起。"""
    name=resolve(target)
    if quota is not None and seek_reward:
        raise ValueError("连刷按预算寻找一次奖励，不能与单场接近共用")
    stage=navigate(ctx,name,tier=tier,quota=quota)
    ctx.log(f"{name}  ·  已进入第 {stage} 阶，等待倒计时")
    try:
        from modules.dungeon.repeat import dungeon_recovery
        done,result=dungeon_recovery.fight(ctx,boss=True)
    finally:
        ctx.gear_stage=None
    if quota is not None:
        # 这里只报告离场状态。连刷与单场接近都要在公共入口另行核实本局奖励。
        return result+"。等待核实本场奖励"
    if seek_reward:
        return dungeon_recovery.after_win(ctx,name,stage)
    return result+"。未领取或再战"
