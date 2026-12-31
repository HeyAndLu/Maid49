"""从历练页读取精力、核对预算和扣减。唯一输入入口只打开补充预览。"""
from modules.recovery import clicks, incidents, retrying
from modules.control.vision import position
from modules.management import frame_value

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    # 运行时只读取传入的标签，计算预算时无需加载视觉库。
    from modules.control.vision.vision import Page


# tasks.report 将上限 240 判作精力，300 判作空闲行程。后者只读，不能并入精力预算。
MAX_ENERGY = 240
# 普通本和重案回顾共用三框接口。首框保留原快读，另外两框向首位数字各留不同宽度，
# 右边仍止于原余额栏。只扩大纵向会让三个框同时把百位裁掉，短数仍可能取得高分。
ENTRY_BALANCE=((1625,41,1724,84),(1614,37,1724,88),(1619,43,1725,83))
# 1920×1080 历练页签图案的旧参考点，仅供外部布局定义。当前落点由 training_control 实测。
TAB_POINT = (628, 240)
# 国服 1920×1080 历练右上角精力数字后的圆形加号。此按钮只展示补充方式。
REFILL_BUTTON = (1682, 61)


def open_refill(ctx):
    """只打开补充预览。用药任务取本次面板实读，预览校时仍由原读取器核实返回。"""
    from modules.dungeon.repeat import refill
    from modules.management.energy import panel_click
    from modules.control.vision import vision
    ctx.phase="refill_open"
    game,epoch,sent=ctx.game,ctx.focus_epoch,ctx.delivered
    for frame in retrying.samples(ctx,observe_only=True,deadline=ctx.end):
        if ctx.phase!="refill_open" or ctx.delivered!=sent or not ctx.same_read_scope(game,epoch):
            raise retrying.FrameChanged("历练页读取期间发生切换，未打开补充面板")
        if frame is not None and (frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch):
            continue
        details={}
        try:
            point=refill_point(frame,details=details) if frame is not None else None
        except vision.TimedOverlay as error:
            incidents.signal(ctx,"wrong_view",frame=frame,error=error)
            continue
        if point is not None:
            # 由输入看护把实际按下前最后一次读数带回来，不复用移动前的旧值。
            ctx._refill_opening=None

            def unchanged(current):
                """重读同一历练余额。自然恢复、报价失效或出现补充面板均作废补点资格。"""
                latest=ctx._refill_opening
                return (latest is not None and latest[0] is ctx.game and latest[1]==ctx.focus_epoch
                        and not refill.preview_title(current) and not refill.can_cancel(current)
                        and followup(current)==latest[2])

            def opened(current):
                """重定位原面板只核对已经送达的打开动作，不延续原加号、报价或用药许可。"""
                if not refill.can_cancel(current):
                    return None
                latest=ctx._refill_opening
                if not latest or not ctx.same_window_after_shift(latest[0],latest[1]):
                    clicks.failed(ctx,"wrong_view",frame=current)
                    raise RuntimeError("没有核实本次补充窗口的体力，未确认稳定剂")
                if ctx.task_id=="energy_read" and not ctx.paid:
                    return latest[2]
                # 核对加号与确认之间可能恰逢自然恢复。此时还没有用药报价，只用同一张
                # 补充面板上的完整 /240 实读交还业务重算。余额不清仅等原页，不能重开加号。
                value=refill.panel_balance(current)
                if value is None:
                    clicks.failed(ctx,"read",frame=current,wallet_read=False,quote_read=False)
                    return None
                if (ctx.task_id not in ("repeat","daily_plan") or not ctx.paid or ctx.phase!="refill_open"
                        or current is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch
                        or vars(ctx).get("_payment") is not None or vars(ctx).get("_reward_quote") is not None
                        or ctx._refill_opening is not latest or not ctx.same_window_after_shift(latest[0],latest[1])
                        or value not in (latest[2],latest[2]+1)):
                    clicks.failed(ctx,"receipt",frame=current,quote_read=True,target_valid=False)
                    raise RuntimeError("补充面板、当前精力或原任务已变化，未用药")
                return value

            actual,before=panel_click.operate(ctx,point,frame,kind="open",original=unchanged,result=opened,
                                             locate=refill_point)
            # 原加号临按值在确认前保持不变，不能把已作废的补读当成下一次自然恢复的起点。
            if ctx.paid and actual is ctx._frame and ctx.frame_epoch==ctx.focus_epoch:
                ctx._refill_opening=(ctx.game,ctx.focus_epoch,before)
            return before
        incidents.signal(ctx,"read",frame=frame,expected="待办事项",title_found=details.get("title",False),
                         hud_valid=details.get("balance",False),unique_count=details.get("count",0),
                         target_valid=False,first_x=REFILL_BUTTON[0],first_y=REFILL_BUTTON[1],probe_only=True)
    raise RuntimeError("没有读到历练页的精力，未打开补充面板")


_TRAVEL_CAPACITY = 300
# 同 report 的右上角范围和圆形加号写法，兼容 vision.scan 归一化之前的全角斜杠。
_READING = re.compile(r"(0|[1-9][0-9]{0,2})[/／](240|300)(?:[（(]?[+＋][）)]?)?")
# 1.0.0.33 实机有时只读到圆形加号的左半边。它仅提示重读数字，不能用于通用预算或行程。
_LEFT_EDGE = re.compile(r"([0-9]{1,3})[/／](240)[（(]")
# 预算取决于完整数字，保守地要求整行识别分数至少 0.80，低分时不给出余额。
_MIN_CONFIDENCE = 0.80
# 历练右上角余额，避开左图案和右侧加号。实机满精力时旧框约 0.799，保留数字上下边缘后约 0.874。
BALANCE_BOX = (1568,42,1665,83)
# 第二个实测区域上下略窄，两侧略宽，完整保留分子、斜线和分母，不含右侧加号。
CHECK_BOX = (1567,44,1667,82)
# 右边保留与加号的空隙。两种不同的左边界覆盖一至三位数字，扩大范围只用于同一行的读数。
_METER_WIDE=((1556,37,1666,87),(1561,40,1668,85))
_AGENDA_NAMES=("城中漫游","历练","作战范式","希尔伯特旅馆","假想实验")
_TITLE_REGION=(65,66,275,125)
_METER=re.compile(r"(0|[1-9][0-9]{0,2})[/／](240|300)(?:[（(]?[+＋][）)]?|[（(])?")


def navigation(page):
    """仅在待办页签切换时剥离旅馆卡片上的固定文字。其余资源、登录和确认提示原样保留。"""
    from modules.control.vision import vision
    # 1920×1080 国服待办实读：旅馆名称在左上角，下方积分兑换只是一张卡片的进度标签。
    # 同一帧核实待办、当前旅馆页名和卡片。仅作待办层判断，不提供进入旅馆或兑换的点击权限。
    menu=page.only(("待办事项",),(65,20,245,65))
    hotel=page.only(("希尔伯特旅馆",),(65,61,272,125))
    if menu and hotel and menu.y<hotel.y and not _tab_member(hotel,page):
        roam=[t for t in page.labels if position.inside(t.x,t.y,(300,218,470,262))
              and t.y>hotel.y and vision.tab_word(t,("城中漫游",))]
        train=[t for t in page.labels if position.inside(t.x,t.y,(610,218,728,262))
               and t.y>hotel.y and vision.tab_word(t,("历练",))]
        exchange=[t for t in page.labels if t.text=="积分兑换" and position.inside(t.x,t.y,(370,740,484,800))]
        if len(exchange)!=1 or page.blocking_notice():
            return page
        hint=exchange[0]
        # 积分兑换是卡片的常驻进度行。高亮页签拖影会使旁边的“历练”漏字，
        # 此时直接用本卡标题和上方周积分定位，不要求邻页也能识别。
        card=page.only(("希尔伯特旅馆",),(455,665,786,732))
        weekly=[t for t in page.labels if position.inside(t.x,t.y,(284,314,614,402))
                and t.bounds and vision.PAGE_SCORE<t.confidence<=1
                and re.fullmatch(r"每周积分[0-9]+/[0-9]+",vision.decimal_text(t.text))]
        local=(card and card.bounds and hint.bounds and vision.PAGE_SCORE<hint.confidence<=1
               and len(weekly)==1 and hotel.y<weekly[0].y<card.y<hint.y and hint.x<card.x)
        tabs=(len(roam)==len(train)==1 and roam[0].x<train[0].x
              and hint.x<(roam[0].x+train[0].x)/2 and hint.y>max(roam[0].y,train[0].y))
        if local or tabs:
            return vision.Page(tuple(t for t in page.labels if t is not hint))
    return page


def agenda_title(page):
    """从待办左上角读取唯一的当前页名，过渡帧返回空，有危险提示时立即停止。"""
    if page.safe().blocking_notice() or page.has("取消", "确认", "放弃", "领取奖励", "进入历练",
                                        "点击空白", "挑战失败", "暂停中", "已获得"):
        raise RuntimeError("读取精力时出现其他操作提示")
    return _agenda_name(page)


def _agenda_name(page):
    """仅定位两行标题。试算也要排除同名常驻页签，不能把它当作另一个标题。"""
    from modules.control.vision import vision
    first=page.only(("待办事项",), (65, 20, 245, 65))
    if not first:
        return None
    title=page.only(_AGENDA_NAMES,_TITLE_REGION)
    if title and first.y<title.y and not _tab_member(title,page):
        return vision.page_word(title.text,title.confidence,_AGENDA_NAMES)
    # 扩区可能同时包含标题和下方常驻的同名页签，只在实测框能证明行归属时消歧。
    found=[name for item in page.labels if item.bounds and first.y<item.y
           and position.inside(item.x,item.y,_TITLE_REGION) and not _tab_member(item,page)
           and (name:=vision.page_word(item.text,item.confidence,_AGENDA_NAMES))]
    return found[0] if len(found)==1 else None


def _tab_member(label,page):
    """同一行有另一枚分开的已知页签时，不把该行的标签当成左上页名。"""
    from modules.control.vision import vision
    if not label.bounds or not position.inside(label.x,label.y,(300,210,1520,270)):
        return False
    l,t,r,b=label.bounds
    for other in page.labels:
        if (not other.bounds or not position.inside(other.x,other.y,(300,210,1520,270))
                or not vision.tab_word(other,_AGENDA_NAMES)):
            continue
        x,y,u,v=other.bounds
        if (u<=l or x>=r) and max(t,y)<min(b,v):
            return True
    return False


_TRAINING_TAB=(610,210,735,269)


def _training_from_roam(frame):
    """城中漫游亮起时，以本帧第一栏的实测底板确定右邻历练。缺图或多解交回文字定位。"""
    import cv2
    from modules.control.vision import vision
    # 1080p 客户区实测漫游底板约 263×44，中心 (375,240)，旁边历练中心相距 288。
    # 首屏动画期间页签可从 y202 下移。全局偏移作用于找底板的区域，不扩展按钮或点击范围。
    area=(342,188,410,260)
    left,top,right,bottom=position.search_area(area,padding=(155,44,155,44))
    gray=cv2.cvtColor(frame[top:bottom,left:right],cv2.COLOR_BGR2GRAY)
    _,light=cv2.threshold(gray,129,255,cv2.THRESH_BINARY)
    candidates=[]
    for x,y,w,h,pixels in cv2.connectedComponentsWithStats(light,connectivity=8)[2][1:]:
        x,y,w,h=map(int,(x,y,w,h))
        cx,cy=left+x+w//2,top+y+h//2
        # 只选横向亮底板，排除标题、单字笔画、细装饰线和下方大块任务卡。
        if not (185<=w<=315 and 26<=h<=67 and pixels>=.45*w*h
                and position.inside(cx,cy,area)):
            continue
        tx=cx+288
        # 右邻同排中部是已确认布局中的图标和文字。只看一片亮字与暗底的对比，不强求两个字逐帧一致。
        half=min(21,h//2)
        ink=cv2.cvtColor(frame[cy-half:cy+half+1,tx-80:tx+80],cv2.COLOR_BGR2GRAY)
        if not (.01<=(ink>98).mean()<=.50):
            continue
        # 返回页签的内侧区域。分数是亮底连通域填充率，不把固定中心假报成 OCR 结果。
        bounds=(tx-80,cy-half,tx+80,cy+half+1)
        candidates.append(vision.Label("历练",tx,cy,float(pixels)/(w*h),bounds=bounds))
    return candidates[0] if len(candidates)==1 else None


@frame_value
def training_control(frame):
    """已确认漫游时先看亮底页签。其他页面或动画中未定位时沿用原有文字识别。"""
    from dataclasses import replace
    from modules.control.vision import vision
    from modules.session.navigation import activity_marks
    page=vision.frame_page(frame)
    # 当前页已在原帧展开，先尊重页名和弹窗。只读局部时沿用左上两行已得到的页名。
    if page is not None and page.blocking_notice():
        return None
    title=_agenda_name(page) if page is not None else None
    if title=="城中漫游" or (title is None and _agenda_header(frame,"城中漫游") is not None):
        tab=_training_from_roam(frame)
        if tab is not None:
            return tab
    found=None
    # 右邻历练实测中心约 (686,238)。两格取景只改变文字检测上下文，不扩大目标位置或点击区。
    for region in (None,_TRAINING_TAB,(287,204,804,279)):
        if region is None:
            if page is None:
                continue
            labels=page.labels
            left,top,right,bottom=0,0,1920,1080
        else:
            labels=vision.measured_labels(frame,region)
            left,top,right,bottom=vision.text_area(region)
        for item in labels:
            if not item.bounds or item.sample is not None or not position.inside(item.x,item.y,_TRAINING_TAB):
                continue
            l,t,r,b=item.bounds
            if not (left<l<=item.x<r<right and top<t<=item.y<b<bottom):
                continue
            # 只去公共页签允许的前置装饰。近字仅触发原框补读，两字短词须读回原文。
            if vision.tab_word(item,("历练",)):
                if item.text!="历练":
                    item=replace(item,text="历练")
            else:
                item=vision.ocr_review.measured(frame,item,("历练",),minimum=activity_marks.READ_MIN)
                if item.text!="历练":
                    continue
            if found is not None and not found.same_detection(item):
                return None
            if found is None or item.confidence>found.confidence:
                found=item
        if found and vision.PAGE_SCORE<found.confidence<=1:
            return found
    return activity_marks.confirm_plain(frame,found) if found else None


def training_tab(frame, page):
    """只在已确认的待办非历练页返回真实页签，切页无需把其它栏目先绕回漫游。"""
    if not page or agenda_title(page) not in ("城中漫游","作战范式","希尔伯特旅馆","假想实验"):
        return None
    if frame is not None and frame.shape==(1080,1920,3):
        return training_control(frame)
    # 个别纯读页调用只传页面。无实测边界的裁剪中心不作为替代输入。
    from modules.control.vision import vision
    found=[item for item in page.labels if item.bounds and item.text=="历练"
           and position.inside(item.x,item.y,_TRAINING_TAB) and vision.literal_score(item.text,item.confidence)]
    return found[0] if len(found)==1 else None


@frame_value
def _agenda_current(frame):
    """同一张不可写画面只确定一次实际页名，漫游和历练共用。窄框只在缺字时补读。"""
    from modules.control.vision import vision
    from modules.session.navigation import panels
    if getattr(frame,"shape",None)!=(1080,1920,3):
        return None,None
    # 首先看能装下四字的副标题。已经判明页面后，不再为另一个调用方重读一遍。
    rows=panels.PANELS["training"][0][:2]
    quick=vision.fixed_page(frame,tuple(box[:4] for box in rows))
    page=vision.Page(quick.labels)
    title=agenda_title(page)
    if title is not None:
        return page,title
    measured,actual=panels.agenda_header(frame)
    if actual is not None:
        return measured,actual
    # 左上角短标题被右侧留白干扰时，保留历练原有的两字取景。
    narrow=vision.fixed_page(frame,(panels.TODO[:4],panels.TRAIN[:4]))
    page=vision.Page(narrow.labels)
    return page,agenda_title(page)


def _agenda_header(frame,expected):
    """只返回与本次目标相符的页名证据，不能据此跨栏点击。"""
    page,title=_agenda_current(frame)
    return page if title==expected else None


def roam_tabs(frame):
    """待办和城中漫游已同时确认时，页签扫光或指针遮字不再否定原页。"""
    from modules.control.vision import vision
    page=_agenda_header(frame,"城中漫游")
    if page is not None:
        # 与 panels.match 的两行依据一致。局部证据只允许切历练，不能领取或确认弹窗。
        vision.require_frame(frame)
    return page


def _digits(text):
    """与公共 local_value 同样折叠全角数字，不删单位、分母或多余字符。"""
    if text.isascii():
        return text.strip()
    from modules.control.vision import vision
    return vision.decimal_text(text)


def _readings(page, capacity):
    """逐行返回右上角指定资源的完整数字和置信度，供核账及普通识别共用。"""
    for label in page.labels:
        # 与 tasks.report 对齐，并排除超出 1920×1080 基准画面的中心坐标。
        if not position.inside(label.x,label.y,(1150,0,1919,145)):
            continue
        match = _READING.fullmatch(_digits(label.text))
        if match is None or int(match[2]) != capacity:
            continue

        yield int(match[1]), label.confidence


def available(page: "Page", capacity: int = MAX_ENERGY) -> int | None:
    """读取 page 右上角指定上限的余额，缺失、冲突、不可信或类型未知时返回 None。"""
    if type(capacity) is not int or capacity not in (MAX_ENERGY, _TRAVEL_CAPACITY):
        return None
    balance = None
    for value, confidence in _readings(page, capacity):
        # 同种资源的所有匹配行都要可信且一致，不能按标签顺序或高分覆盖矛盾值。
        if not (_MIN_CONFIDENCE <= confidence <= 1.0) or value > capacity:
            return None
        if balance is not None and value != balance:
            return None
        balance = value
    return balance


def training_balance(frame, page):
    """仅核对当前历练页。漏读或同帧出现矛盾数字时不采信任何一处，调用方须重新取证。"""
    if agenda_title(page) != "历练":
        return None
    # 已由两行标题和常驻页签消歧，不能再按更窄的标题区把同名页签算成第二个标题。
    return _training_meter(frame,page,strict=True)


def check_agenda_panel(frame):
    """已识别的待办可含横排行装卡。只检查实际的确认层，不用卡框形状判断遮挡。"""
    from modules.control.vision import vision
    vision.require_frame(frame)
    page=vision.frame_page(frame)
    if page is not None and page.blocking_notice():
        raise vision.TimedOverlay("待办页出现其他提示，原操作暂缓")


def training_header(frame):
    """只核对待办顶层的两行标题，供免费返回候选使用，真正按下前仍要检查整页。"""
    check_agenda_panel(frame)
    return _agenda_header(frame,"历练") is not None


def followup(frame):
    """临按和初读用同一对标题及同一余额区域，加号和图标都在框外。"""
    return local_meter(frame) if training_header(frame) else None


def _plus_shapes(frame,*,bounds=None):
    """在原加号周围找完整的十字。验证横纵两臂、交叉和四角留空，不用单个亮点定位。"""
    import cv2
    import numpy as np
    l,t,r,b=position.expand((1663,42,1702,81))
    gray=cv2.cvtColor(frame[t:b,l:r],cv2.COLOR_BGR2GRAY)
    hits=[]
    # 圆按钮悬停时可能反色。组件的大小限于一个加号的笔画，不把外圈或整行数字当成十字。
    for plane in (gray,255-gray):
        for level in (145,195):
            _,labels,stats,_=cv2.connectedComponentsWithStats((plane>level).astype(np.uint8),connectivity=8)
            for index,(x,y,w,h,area) in enumerate(stats[1:],1):
                if (not 7<=w<=30 or not 7<=h<=30 or min(w,h)<max(w,h)*.72
                        or not .13*w*h<=area<=.68*w*h or not x or not y or x+w>=r-l or y+h>=b-t):
                    continue
                mark=labels[y:y+h,x:x+w]==index
                rows,columns=mark.sum(axis=1),mark.sum(axis=0)
                # 抗锯齿可能令交点中央缺一像素。两臂仍须贯穿同一连通域的中段，
                # 交汇区域至少有一段连续臂所需的墨量，不能用一个亮点代替十字。
                middle=mark[h//3:h-h//3,w//3:w-w//3]
                if (rows[h//3:h-h//3].max()<round(.84*w) or columns[w//3:w-w//3].max()<round(.84*h)
                        or middle.sum()<min(middle.shape)):
                    continue
                corners=mark[np.r_[:h//4,h-h//4:h]][:,np.r_[:w//4,w-w//4:w]]
                if corners.mean()>.12:
                    continue
                cx,cy=int(l+x+w//2),int(t+y+h//2)
                if (position.near(cx,cy,*REFILL_BUTTON)
                        and not any(l+x<=u<l+x+w and t+y<=v<t+y+h for u,v in hits)):
                    hits.append((cx,cy))
                    if bounds is not None:
                        bounds[cx,cy]=(int(l+x),int(t+y),int(l+x+w),int(t+y+h))
    return hits


@frame_value
def _refill_geometry(frame):
    """业务和看护只共用同一不可写帧的十字中心与边界，临按换帧重新定位。"""
    bounds={}
    points=_plus_shapes(frame,bounds=bounds)
    return tuple(points),bounds


def refill_point(frame,*,details=None,requested=None):
    """只在完整历练页定位体力加号。有相邻加号时必须由实测 /240 的同一行排他确认。"""
    from modules.control.vision import vision
    if frame is None:
        return None
    header=training_header(frame)
    amount=local_meter(frame) if header else None
    if details is not None:
        details.update(title=header,balance=amount is not None)
    if amount is None:
        return None
    points,bounds=_refill_geometry(frame)
    def target(center):
        # 同屏完整十字已绑定实测余额。悬停造成笔画变化时，只核原点仍位于这一枚十字内部。
        if requested is None:
            return center
        x,y,u,v=bounds[center]
        return requested if x<=requested[0]<u and y<=requested[1]<v else None
    if details is not None:
        details["count"]=len(points)
    if not points:
        return None
    # 历练标题和同帧 /240 已核实。唯一十字只核原落点，多枚才按余额行排除相邻按钮。
    if len(points)==1:
        return target(points[0])
    labels=vision.measured_labels(frame,(1556,36,1710,89))
    meters=[(label,m) for label in labels if (m:=_METER.fullmatch(_digits(label.text)))]
    own=[label for label,m in meters if int(m[2])==MAX_ENERGY]
    if len(own)>1 or any(int(m[1])!=amount for _,m in meters if int(m[2])==MAX_ENERGY):
        return None
    if len(own)!=1:
        return None
    label=own[0]
    l,t,r,b=label.bounds
    if not .72<=label.confidence<=1 or not l<r or not t<b:
        return None
    # 取十字实际边界与文字行的交集。小字号和上下抖动下中心可略出行，
    # 但须至少半个短边与该行重合。横向仍须在字尾，不能越过另一项的金额栏。
    def adjacent(item,center):
        left,top,right,bottom=item.bounds
        x,y=center
        a,c,u,v=bounds[center]
        h=bottom-top
        tail=right-h if item.text.endswith(("+","＋",")","）","(","（")) else right
        return (x>max(tail,item.x) and x<=right+2*max(h,v-c)
                and 2*(min(bottom,v)-max(top,c))>=min(h,v-c))

    matches=[]
    for x,y in points:
        if not adjacent(label,(x,y)):
            continue
        if any(other is not label and (adjacent(other,(x,y)) or
               other.bounds[1]<=y<=other.bounds[3] and other.bounds[0]<x<=other.bounds[2])
               for other,_ in meters):
            continue
        matches.append((x,y))
    return target(matches[0]) if len(matches)==1 else None


def located_balance(frame,boxes,rows,capacity,minimum,*,wide=()):
    """固定框仅剩数字尾部时，在本帧找到带分母的唯一整行，再按真实笔画边界双读。"""
    from modules.control.vision import vision
    # 上层样本可能已随页面平移，只参与裁切和冲突核对。搜索范围始终从原栏算一次。
    reference=wide or boxes
    if wide:
        # 公共整行复读若因宽框冲突而失败，不能只拿旧窄框重新投票放行。
        boxes=(*boxes,*wide)
        rows=(*rows,*vision.words_at(frame,*wide))
    l=min(x for x,_,_,_ in reference)
    t=min(y for _,y,_,_ in reference)
    r=max(x for _,_,x,_ in reference)
    b=max(y for _,_,_,y in reference)
    # 与公共 local_value 保持同一候选范围和边界留白，不能让最外侧的完整数字在复读时被截断。
    area=vision.text_area((l,t,r,b))
    found=[(label,m) for label in vision.measured_labels(frame,(l,t,r,b))
           if (m:=_METER.fullmatch(_digits(label.text))) and int(m[2])==capacity]
    if len(found)!=1:
        return None
    item,number=found[0]
    left,top,right,bottom=item.bounds
    if (not area[0]<left<right<area[2] or not area[1]<top<bottom<area[3]
            or not minimum<=item.confidence<=1 or int(number[1])>capacity):
        return None
    for box,(raw,_) in zip(boxes,rows,strict=True):
        match=_METER.fullmatch(_digits(raw))
        if not match:
            continue
        if int(match[2])!=capacity:
            return None
        if match[1]==number[1]:
            continue
        # 完整异值拒绝。只有同一行的实测首位确实在旧框之外，才将旧框的短后缀判作裁切。
        if not (left<box[0]<right and box[1]<=item.y<box[3] and number[1].endswith(match[1])):
            return None
    crops=tuple((left-d,top-d,right+d,bottom+d) for d in (0,2,4)
                if area[0]<=left-d and right+d<=area[2] and area[1]<=top-d and bottom+d<=area[3])
    if len(crops)<2:
        return None
    count=0
    for text,score in vision.words_at(frame,*crops):
        match=_METER.fullmatch(_digits(text))
        if not match:
            continue
        if match.groups()!=number.groups():
            return None
        if minimum<=score<=1:
            count+=1
    return int(number[1]) if count>=2 else None


@frame_value
def local_meter(frame):
    """同帧核实精力。短读数还要在首位留有余量的框内成立，完整矛盾不能用多数票覆盖。"""
    from modules.control.vision import vision
    observed=None
    boxes=(BALANCE_BOX,CHECK_BOX)
    rows=vision.words_at(frame,*boxes)

    def relocated():
        return located_balance(frame,boxes,rows,MAX_ENERGY,.72,wide=_METER_WIDE)

    for text,score in rows:
        match=_METER.fullmatch(_digits(text))
        if not match:
            continue
        value=int(match[1])
        if int(match[2])!=MAX_ENERGY or value>MAX_ENERGY:
            return None
        if observed is not None and observed!=value:
            return relocated()
        observed=value
    # 同帧固定框仅作提示。完整数值需在同一实测字框内再用不同余量交叉读取。
    text=vision.local_value(frame,_METER_WIDE,_METER,min_score=.72,agree=2,require_bounds=True)
    if text is None:
        return relocated()
    match=_METER.fullmatch(text)
    if not match or int(match[2])!=MAX_ENERGY:
        return None
    value=int(match[1])
    if value>MAX_ENERGY:
        return None
    if observed is not None and value!=observed:
        return relocated()
    return value


def entry_balance(rows,*,frame=None):
    """传入同一帧选阶页的三个读数。要求两处高置信且没有相互矛盾的合法余额。"""
    if len(rows)!=len(ENTRY_BALANCE):
        return None
    valid=[]
    strong=[]
    for text,score in rows:
        match=re.fullmatch(r"(0|[1-9][0-9]{0,2})[/／](240|300)",_digits(text))
        if not match:
            continue
        number=int(match[1])
        if int(match[2])!=MAX_ENERGY or number>MAX_ENERGY:
            return None
        valid.append(number)
        if .80<=score<=1:
            strong.append(number)
    if len(set(valid))>1:
        return located_balance(frame,ENTRY_BALANCE,rows,MAX_ENERGY,.80) if frame is not None else None
    if frame is None:
        # 周本调用方另取整行。没有实际图像时不返回可能缺百位的短数。
        return strong[0] if len(strong)>=2 and strong[0]>=100 else None
    from modules.control.vision import vision
    text=vision.local_value(frame,ENTRY_BALANCE,r"(?:0|[1-9][0-9]{0,2})[/／](?:240|300)",
                            min_score=.80,agree=2,require_bounds=True,meter_icon=True)
    if not text:
        return located_balance(frame,ENTRY_BALANCE,rows,MAX_ENERGY,.80)
    if not text.endswith(("/240","／240")):
        return None
    value=int(re.split("[/／]",text)[0])
    if valid and valid[0]!=value:
        return located_balance(frame,ENTRY_BALANCE,rows,MAX_ENERGY,.80)
    return value if value<=MAX_ENERGY else None


def _valid_amount(value: int, minimum: int = 0) -> bool:
    """判断 value 是否为 minimum 到日常精力上限之间的整数，布尔值不能当作点数。"""
    return type(value) is int and minimum <= value <= MAX_ENERGY


def on_page(frame, page, *, strict=False):
    """使用已识别的精力。有加号干扰或低分时，只补读同一余额区。"""
    return page_evidence(frame,page,strict=strict)[0]


def page_evidence(frame,page,*,strict=False):
    """分别返回可采信的余额和整页原读数，供试算核对独立来源。"""
    direct=available(page)
    title=page.only(("历练",),_TITLE_REGION)
    if (not title or _tab_member(title,page)) and _agenda_name(page)!="历练":
        # 非历练页面仅采用真实完整行，不能由孤立旧框的短数授权。
        actual=direct if direct is not None and any(
            label.bounds and position.inside(label.x,label.y,(1150,0,1919,145))
            and (m:=_READING.fullmatch(_digits(label.text))) and int(m[2])==MAX_ENERGY
            and int(m[1])==direct for label in page.labels) else None
        return actual,direct
    return _training_meter(frame,page,strict=strict),direct


def _training_meter(frame,page,*,strict):
    """同一历练画面同时复核整页读数和实测余额，任何完整异值均不可放行。"""
    current=local_meter(frame)
    if current is None:
        return None
    # 下游整页也会包含旧固定取样。只允许同一行有实测切边依据的短后缀被纠正。
    samples=[]
    for item in page.labels:
        match=_READING.fullmatch(_digits(item.text)) or (strict and _LEFT_EDGE.fullmatch(_digits(item.text)))
        if (not match or int(match[2])!=MAX_ENERGY or int(match[1])==current
                or not position.inside(item.x,item.y,(1150,0,1919,145))):
            continue
        if item.bounds or not item.sample or not position.inside(item.x,item.y,BALANCE_BOX):
            return None
        samples.append((item.sample,(item.text,item.confidence)))
    if samples:
        boxes,rows=zip(*samples)
        if located_balance(frame,boxes,rows,MAX_ENERGY,.72,wide=_METER_WIDE)!=current:
            return None
    return current


def budget(before: int, cost: int, reserve: int, limit: int) -> int:
    """根据当前精力、单次成本、保留点数和次数上限，返回最多可完整支付的挑战次数。"""
    # 单次至少消耗一点精力。保留点数可以超过当前余额，此时没有可用预算。
    if not _valid_amount(before) or not _valid_amount(reserve):
        raise ValueError(f"当前精力和保留点数必须是 0 到 {MAX_ENERGY} 的整数")
    if not _valid_amount(cost, 1):
        raise ValueError(f"单次成本必须是 1 到 {MAX_ENERGY} 的整数")
    # 次数与精力单位不同，只有非负整数才可作为用户授予的次数上限。
    if type(limit) is not int or limit < 0:
        raise ValueError("挑战次数上限必须是非负整数")

    # 先扣除保留点数，向下取整只计入可完整支付的场次。
    return min(limit, max(0, before - reserve) // cost)


def reconcile(before: int, after: int, cost: int) -> bool:
    """核对前后精力和单次成本，只有实际扣减与预计成本完全一致时才返回真。"""
    # 缺失、越界或混入布尔值的读数都不能用于核账，也不补算可能发生的恢复。
    return (
        _valid_amount(before)
        and _valid_amount(after)
        and _valid_amount(cost, 1)
        and before - after == cost
    )
