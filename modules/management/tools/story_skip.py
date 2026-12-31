"""剧情快进。只依据跳过按钮本身，识别与真正按下分别核验。"""
from contextlib import ExitStack
from math import nextafter
import threading
import time

import cv2
import numpy as np

from modules.recovery import clicks, incidents, retrying, run_trace
from modules.control import desktop
from modules.control.vision import position
from modules.management import frame_value

# 国服简中 1920×1080 实测，双箭头覆盖 x=1823..1863、y=62..93。
# 原框仅提供基准，实测笔画须完整落在客户区内。搜索窗口裁去屏幕外部分。
REGION=(1810,56,1876,100)
SIZE=(66,44)
CENTER=(1843,78)
_SEARCH=position.expand(REGION)
_SEARCH_SIZE=(_SEARCH[2]-_SEARCH[0],_SEARCH[3]-_SEARCH[1])
PHASE="story_skip"
# 本地指定的双击节拍，按两次左键按下的起点计时。沿用控制器普通点击的 45 毫秒按住时长。
DOUBLE_CLICK_INTERVAL=.075
ICON_HOLD=.045


def _geometry():
    """返回各段亮笔画和相邻空隙的采样点。按实测尖角斜率还原边线，容纳悬停放大与缩放取整。"""
    # 左边的竖线、实心箭头下半部，以及斜线之间的镂空是三处不同的几何特征。
    pairs=[[(1824,y,1820,y) for y in range(65,92,2)],
           [(1826,77,1828,72),(1828,78,1830,73),(1830,80,1832,74),(1832,81,1836,77),
            (1834,82,1838,78),(1836,83,1840,79),(1828,87,1831,90),(1827,88,1833,91)],
           [(1831+1.76*(y-69),y,1827+1.76*(y-69),y+1) for y in range(69,79)]]
    # 右箭头是空心折线；尖端回退约 1.75 像素对应一行，分别检查上、下两支，避免单个播放三角误触。
    for rows in (range(68,78),range(78,90)):
        pairs.append([(1861.6-1.75*abs(y-77.5),y,1855.6-1.75*abs(y-77.5),y) for y in rows])
    lengths=np.array([len(part) for part in pairs])
    marks=np.array([pair for part in pairs for pair in part],dtype=np.float32)
    # 只保存图标内部相对位置。搜索时用第一段竖线筛选所有整数位移，再核完整左右箭头。
    center=np.array([1843,77.5]*2)
    for scale in (1.,1.05,1.1,.95,1.15):
        offsets=np.rint((marks-center)*scale+center).astype(np.intp)-np.array(CENTER*2)
        yield offsets.T,lengths


_GEOMETRY=tuple(_geometry())


def _arrow(tile,area):
    """在整个允许范围找唯一双箭头。返回实测中心及笔画包围框，无完整目标或多目标返回空。"""
    left,top,right,bottom=area
    if tile.shape!=(bottom-top,right-left,3):
        return None
    light=tile.max(axis=2).astype(np.int16)
    height,width=light.shape
    best=None
    for (ix,iy,gx,gy),lengths in _GEOMETRY:
        # 候选必须装下每一条亮笔和暗缝。紧贴屏幕时只裁搜索范围，绝不裁模板。
        l=max(-min(ix.min(),gx.min()),CENTER[0]-position.RADIUS-left)
        r=min(width-max(ix.max(),gx.max()),CENTER[0]+position.RADIUS-left+1)
        t=max(-min(iy.min(),gy.min()),CENTER[1]-position.RADIUS-top)
        b=min(height-max(iy.max(),gy.max()),CENTER[1]+position.RADIUS-top+1)
        if l>=r or t>=b:
            continue
        gap=ix[0]-gx[0]
        vertical=(light[:,gap:]>=160)&(light[:,gap:]-light[:,:-gap]>=48)
        counts=np.zeros((b-t,r-l),dtype=np.uint8)
        for dy in iy[:lengths[0]]:
            counts+=vertical[t+dy:b+dy,l+gx[0]:r+gx[0]]
        ys,xs=np.nonzero(counts>=lengths[0]*.48)
        if not len(xs):
            continue
        xs+=l
        ys+=t
        ink=light[ys[:,None]+iy,xs[:,None]+ix]
        gaps=light[ys[:,None]+gy,xs[:,None]+gx]
        hits=(ink>=160)&(ink-gaps>=48)
        ratios=np.add.reduceat(hits,np.r_[0,lengths.cumsum()[:-1]],axis=1)/lengths
        quality=hits.mean(axis=1)
        for index in np.flatnonzero((ratios.min(axis=1)>=.48)&(quality>=.78)):
            x,y=int(xs[index]+left),int(ys[index]+top)
            box=(x+int(ix.min()),y+int(iy.min()),x+int(ix.max())+1,y+int(iy.max())+1)
            if best is not None:
                # 不同缩放的同一图样通常重合。两个分开的完整双箭头禁止择高分点击。
                a,c,u,v=best[1]
                if (2*(min(u,box[2])-max(a,box[0]))<=min(u-a,box[2]-box[0])
                        or 2*(min(v,box[3])-max(c,box[1]))<=min(v-c,box[3]-box[1])):
                    return None
            if best is None or quality[index]>best[2]:
                best=((x,y),box,quality[index])
    return best


def icon(tile):
    """识别现有局部帧。仅原区域和展开区域有确定的客户区原点。"""
    area=REGION if tile.shape[:2]==SIZE[::-1] else _SEARCH
    return _arrow(tile,area) is not None


@frame_value
def _arrow_in(frame):
    if frame is None:
        return None
    l,t,r,b=_SEARCH
    return _arrow(frame[t:b,l:r],_SEARCH)


def shown(frame):
    """只在右上角展开区定位，不使用上次识别位置。"""
    return _arrow_in(frame) is not None


def visible(ctx):
    """独立工具只捕获受原窗口保护的右上局部区域。"""
    return icon(ctx._strip(_SEARCH,_SEARCH_SIZE))


# 主任务只允许普通日常、进入副本和活动流程使用。读数、检查、单领与纯寻路不附带剧情点击。
TASKS=frozenset(("daily_plan","sequence","chores","daily","mail","estate","stages","passbook",
                 "hero","books","gear","case_run","repeat","coffee","fast","peak","vine"))


def permitted(task):
    """回传此任务是否具备剧情处理入口，供主窗口和实际执行器使用同一份清单。"""
    return task in TASKS


def bind(ctx,task):
    """给当前可写任务绑定开关，命令行没有界面时按任务默认开启，预览和核账不附加操作。"""
    ctx.story_allowed=bool(ctx.writable and permitted(task))
    if ctx.story_allowed and not hasattr(ctx.stop,"_maid49_story"):
        ctx.stop._maid49_story=threading.Event()
        ctx.stop._maid49_story.set()


def enabled(ctx):
    """核对本次明确开启的权限、前台代次和无冲突状态，任何关闭请求都优先于旧帧。"""
    flag=getattr(ctx.stop,"_maid49_story",None)
    return (flag is not None and flag.is_set() and not ctx.stop.is_set() and ctx.writable
            and ctx._watch is not None and not ctx._watch.held.active and not ctx.focus_pending.is_set()
            and ctx.focus_epoch==ctx.frame_epoch and not any(vars(ctx).get(name) is not None for name in
            ("_payment","_monthly","_brewing","_reward_quote","_combat")) and not vars(ctx).get("_reconnecting"))



# 实机「剧情梗概」页的标题和两个按钮。只读这三个小框，剧情正文不会进入文字识别。
LABELS=((870,276,1032,328),(598,829,698,861),(1205,829,1305,861))
WORDS=("剧情梗概","继续观看","跳过剧情")
# 右按钮的文字右侧留白，避开光标遮字。绝不向左边按钮和对白分支签发许可。
SKIP=(1344,845)


# 1080p 两个按钮的上下边缘相距 55，原宽 229。每侧单独平移，不能把左键文字套到右键。
_BAR_WIDTH=229
_BAR_HEIGHT=55
_BAR_BASE=((533,814,762,876),(1140,814,1369,876))
_BAR_SEARCH=tuple(position.expand(box) for box in _BAR_BASE)
_BAR_CENTERS=((647,845),(1254,845))


def _bar_centers(strip,index):
    """以两条横边的相对距离搜索整枚按钮。只合并同一控件的连续边缘峰。"""
    l,t,r,b=_BAR_SEARCH[index]
    if strip.shape!=(b-t,r-l,3):
        return ()
    red=strip[:,:,2]
    bright=cv2.dilate(red,np.ones((5,1),np.uint8))
    dark=cv2.erode(red,np.ones((7,1),np.uint8))
    # 原每四列抽一列，58 列有 38 列同时亮且有暗边。滑动整行保留相同比例。
    ink=(bright>151)&(cv2.subtract(bright,dark)>46)
    total=np.cumsum(np.pad(ink,((0,0),(1,0))),axis=1,dtype=np.int32)
    count=total[:,_BAR_WIDTH:]-total[:,:-_BAR_WIDTH]
    # 亮边已有上下两行的抗锯齿余量。边高还会随悬停与缩放发生取整，
    # 以实测中心为索引，在原半高附近各找上下边。中心范围在选峰前裁定，含两端。
    half=(_BAR_HEIGHT+1)//2
    centers=np.arange(len(count))
    radius=position.RADIUS
    ys=centers[(abs(centers+t-_BAR_CENTERS[index][1])<=radius)
               &(centers>=half+3)&(centers+_BAR_HEIGHT-half+3<len(count))]
    if not len(ys):
        return ()
    # 3 行来自现有 7 行暗边取样的半高，仅用于找边，不扩大可点击的按钮。
    if count.max()*58<38*_BAR_WIDTH:
        return ()
    band=cv2.dilate(count.astype(np.float32),np.ones((7,1),np.uint8))
    scores=np.minimum(band[ys-half],band[ys+_BAR_HEIGHT-half])
    valid=(scores*58>=38*_BAR_WIDTH).astype(np.uint8)
    if not valid.any():
        return ()
    groups,labels,stats,_=cv2.connectedComponentsWithStats(valid,connectivity=8)
    hits=[]
    for group in range(1,groups):
        x,y,w,h,_=stats[group]
        block=scores[y:y+h,x:x+w]
        mask=labels[y:y+h,x:x+w]==group
        py,px=np.nonzero(mask&(block==block[mask].max()))
        # 非矩形峰的横纵中位数可能拼出一个根本不存在的按钮，取同一对实测边缘。
        pick=int(np.argmin(abs(px-np.median(px))+abs(py-np.median(py))))
        start=int(x+px[pick])
        mid=int(ys[y+py[pick]])
        upper=mid-half
        lower=upper+_BAR_HEIGHT
        top=upper-3+int(np.argmax(count[upper-3:upper+4,start]))
        bottom=lower-3+int(np.argmax(count[lower-3:lower+4,start]))
        # 仅采用上下缘同时覆盖的列。按钮变窄或取景贴边时不能把名义宽度当作落点许可。
        shared=np.flatnonzero(ink[top,start:start+_BAR_WIDTH]&ink[bottom,start:start+_BAR_WIDTH])
        if not len(shared):
            continue
        cx,cy=l+start+_BAR_WIDTH//2,t+mid
        bounds=(l+start+int(shared[0]),t+top+1,l+start+int(shared[-1])+1,t+bottom)
        if position.near(cx,cy,*_BAR_CENTERS[index]) and _within((cx,cy),bounds):
            hits.append((cx,cy,bounds))
    return hits


def _summary_label(frame,index):
    """梗概三处原文不在公共页名词表。只补读本帧可疑实测框，不用通用动作的分数筛选。"""
    from modules.control.vision import vision
    region,name=LABELS[index],WORDS[index]
    labels=vision.measured_labels(frame,region)
    hits=[item for item in labels if item.text==name]
    # measured 的 minimum 是闭区间。恰好 60 分仍需补读，补读后也只认完整原文。
    minimum=nextafter(vision.PAGE_SCORE,1.)
    if not hits:
        for item in labels:
            if item.text in WORDS or item.text.startswith(("不","未","取消","确认")):
                continue
            other=vision.ocr_review.measured(frame,item,(name,),minimum=minimum)
            if other.text==name:
                hits.append(other)
    if len(hits)!=1:
        return None
    label=vision.ocr_review.measured(frame,hits[0],(name,),minimum=minimum)
    x,y,u,v=vision.text_area(region)
    l,t,r,b=label.bounds
    if label.text==name and vision.PAGE_SCORE<label.confidence<=1 and x<l<r<u and y<t<b<v:
        return label
    return None


@frame_value
def _edges(frame):
    """同一不可写帧只提取一次两侧按钮边缘，不缓存核准或投递状态。"""
    if frame is None:
        return False
    found=[]
    for i,(x,t,r,b) in enumerate(_BAR_SEARCH):
        choices=_bar_centers(frame[t:b,x:r],i)
        if not choices:
            return False
        found.append(tuple(choices))
    return tuple(found)


def _buttons(frame,*,probe=False):
    """双边都在但有歧义时仍挡住后面的箭头，不能当成已经离开梗概。"""
    found=_edges(frame)
    if not found:
        return False
    if probe:
        return True
    controls=[]
    for i,choices in enumerate(found):
        if len(choices)>1:
            word=_summary_label(frame,i+1)
            if not word:
                return None
            choices=[bar for bar in choices if _within((word.x,word.y),bar[2])]
        if len(choices)!=1:
            return None
        controls.append(choices[0])
    return controls if controls[0][2][2]<=controls[1][2][0] else None


def bars(frame):
    """边框只提供观察和撤销依据，文字与实际控件核实后才能输入。"""
    return _buttons(frame,probe=True)


@frame_value
def _summary_control(frame):
    """双框、标题、两个动作原文必须属于同一帧。返回右按钮中心及实测范围，空为待核，假为非梗概。"""
    centers=_buttons(frame)
    if not centers:
        return centers
    from modules.control.vision import vision
    boxes=[LABELS[0]]
    for i,(cx,cy,bounds) in enumerate(centers):
        x,y=_BAR_CENTERS[i]
        moved=position.shift(LABELS[i+1],cx-x,cy-y)
        if moved is None:
            return None
        boxes.append(moved)
    # 快读小框若不再完整落在实测横边之间，改查真实字框，不能采信越界的背景文字。
    missing={i for i,(_,_,bounds) in enumerate(centers,1)
             if not (bounds[0]<=boxes[i][0] and boxes[i][2]<=bounds[2]
                     and bounds[1]<=boxes[i][1] and boxes[i][3]<=bounds[3])}
    words=vision.words_at(frame,*boxes)
    # 两个按钮都明确写着不同操作时让出本帧。一字残缺或错识仍交本帧局部补读。
    if not missing and len(words)==3 and all(vision.PAGE_SCORE<q<=1 and len(text)>=2 and text not in expected
                              and expected not in text and len(set(text).intersection(expected))<len(expected)-1
                              for (text,q),expected in zip(words[1:],WORDS[1:])):
        return False
    for i,(text,score) in enumerate(words):
        if (text in WORDS and text!=WORDS[i]) or (score>vision.PAGE_SCORE and text in ("确认","领取","购买","取消")):
            return False
        if text!=WORDS[i] or not vision.PAGE_SCORE<score<=1:
            missing.add(i)
    for i in sorted(missing):
        label=_summary_label(frame,i)
        if label is None:
            return None
        if i:
            # 独立重定位文字仍须处于实际按钮内。不可拿剧情正文的同名短句补位。
            if not _within((label.x,label.y),centers[i-1][2]):
                return None
    return centers[1]


def _summary_status(frame):
    result=_summary_control(frame)
    return True if result else result


def summary(frame):
    """只返回是否能确认梗概。临按复核不在按键锁里等待。"""
    return bool(_summary_control(frame))


def _within(point,box):
    """当前落点在实测控件内部才可使用。搜索余量不能充当点击范围。"""
    return box[0]<=point[0]<box[2] and box[1]<=point[1]<box[3]


def current_summary(ctx,frame):
    """临按用这次的完整新证据，旧帧只能说明本次请求的来源。"""
    source=vars(ctx).get("_story_summary")
    point=vars(ctx).get("_story_point")
    if source is None or source.flags.writeable or frame is None or point is None:
        return False
    center=_summary_control(frame)
    if not center:
        return False
    return _within(point,center[2])


def is_icon(point):
    """供看护区分双箭头和梗概。仅区分类型，不能提供点击许可。"""
    return bool(point and position.near(*point,*CENTER))


def allowed_point(ctx,point):
    """最后握手只接受同段、同一实际落点和未撤销的请求。"""
    return bool(point and point==vars(ctx).get("_story_point") and ctx.phase==PHASE
                and vars(ctx).get("_story_frame") is ctx._frame and enabled(ctx)
                and (is_icon(point) if vars(ctx).get("_story_kind")==CENTER else
                     vars(ctx).get("_story_kind")==SKIP and vars(ctx).get("_story_box")
                     and _within(point,ctx._story_box)))


def clickable():
    """游戏捕获鼠标时左击可能仅推进当前对白；图标仍照常识别，待指针可以操作界面再按下。"""
    return bool(desktop.gui.GetCursorInfo()[0]&1)


def target(ctx,frame):
    """用即将发送的实际点复核本帧图形，禁止把原坐标当成实测按钮。"""
    point=vars(ctx).get("_story_point")
    if not allowed_point(ctx,point) or vars(ctx).get("_story_frame") is not frame:
        return None
    if is_icon(point):
        hit=_arrow_in(frame)
        return point if hit and _within(point,hit[1]) and not bars(frame) else None
    if vars(ctx).get("_story_summary") is frame and not frame.flags.writeable:
        return point if current_summary(ctx,frame) else None
    return None


def confirm(ctx,point,*,moving=False,pixels=None):
    """移动及临按重新定位。新图中原点已离开控件时撤销本次输入。"""
    if not allowed_point(ctx,point) or not clickable():
        return False
    # 空闲探测仍只读局部。出现真实点击意图时从本次受保护画面裁同一区域，拒绝时留这张图。
    # 公共看护持有临按采集和首错样本。暗帧由原回调上抛，不用先前通过的决策图替代。
    fresh=pixels() if pixels is not None else _pixels(ctx)
    if is_icon(point):
        hit=_arrow_in(fresh)
        # 右上图标可能透过梗概。第二击的局部探针与临按之间也可能新出现两枚按钮。
        valid=bool(hit and _within(point,hit[1]) and not bars(fresh))
    else:
        valid=fresh is not None and current_summary(ctx,fresh)
    if not valid and pixels is None:
        ctx._watch.note_block("motion",fresh,click=True,target_valid=False,first_x=point[0],first_y=point[1])
    return valid and enabled(ctx) and (moving or clickable())


def _click_icon(ctx,point):
    """只为右上双箭头安排两次独立左击。返回实际发出的次数，第二下撤销时保留第一下的结果。"""
    from modules.control import screen_guard
    ctx._menu_park=None
    epoch=ctx.focus_epoch
    # 每次都走原控制器的定位、按下前复核、松键登记和释放。首击成功后才开始计算复点时间。
    with ctx._press(desktop.wc.VK_LBUTTON,point):
        first=time.monotonic()
        ctx.wait(ICON_HOLD)
    first_sent=ctx.delivered
    due=first+DOUBLE_CLICK_INTERVAL
    try:
        # 清除首击的落点和一次性许可。补读当前按钮，弹框、关闭开关、切窗或人工占键都撤销复点。
        ctx._watch.discard()
        # 按普通点击的节拍给界面 12 毫秒响应，计入 75 毫秒总间隔。再通过小块重读判断是否仍可点。
        ctx.wait(.012)
        if not enabled(ctx) or ctx.focus_epoch!=epoch or not clickable() or ctx._watch.busy():
            return 1
        # 只在梗概左右两个按钮同时有边框时让给确认流程，避免背景亮线让第二下误取消。
        if _summary_hint(ctx) and _summary_hint(ctx,left=True):
            return 1
        # 过期的复点交给下一轮识别，不把旧动作带进下一段；第二下仍走移动前和按下前两次图标复核。
        if ctx.focus_epoch!=epoch or not enabled(ctx) or time.monotonic()>=due+DOUBLE_CLICK_INTERVAL:
            return 1
        with ctx._press(desktop.wc.VK_LBUTTON,point,repeat_at=due):
            gap=(time.monotonic()-first)*1000
            ctx.wait(ICON_HOLD)
        ctx.wait(.012)
        ctx.log(f"已点跳过两次 · 间隔 {gap:.1f} 毫秒")
        return 2
    except screen_guard.NavChanged:
        # 第二下的图标消失或鼠标移开时，首击已经发出，不能在下一帧立即重放整组。
        act=vars(ctx).get("_last_click")
        if act and (act.uncertain or act.attempted and not act.sent_at):
            raise
        if ctx.delivered not in (first_sent,first_sent+1):
            raise
        return 2 if ctx.delivered==first_sent+1 else 1


def press(ctx,frame,point=CENTER,*,retry=None):
    """双箭头按原节拍。梗概首次确认与原页未生效补点共用实际按钮定位。"""
    from modules.control import screen_guard
    if not enabled(ctx) or ctx._frame is not frame or point not in (CENTER,SKIP):
        return False
    # CENTER 和 SKIP 在状态机里只是动作类别。每次请求都从本帧重建实际坐标。
    story_box=None
    if point==CENTER:
        hit=_arrow_in(frame)
        if not hit:
            return False
        actual=hit[0]
    else:
        center=_summary_control(frame)
        if not center:
            return False
        cx,cy,story_box=center
        # 原版向右留白 90 像素。只在当帧已核准的按钮内取点，缩短时保留右侧余量。
        inset=min(SKIP[0]-_BAR_CENTERS[1][0],(story_box[2]-cx)*4//5)
        actual=(cx+inset,cy)
    before=ctx.delivered
    original=ctx.phase
    ctx.phase=PHASE
    ctx._story_frame=frame
    ctx._story_kind=point
    ctx._story_point=actual
    ctx._story_box=story_box
    try:
        run_trace.event(ctx,"剧情控件复核",{"双箭头":point==CENTER,"实测横坐标":actual[0],
                                          "实测纵坐标":actual[1],"基准横坐标":point[0],"基准纵坐标":point[1],
                                          "横向偏移":actual[0]-point[0],"纵向偏移":actual[1]-point[1]},origin=True)
        if retry is not None:
            if point!=SKIP or retry.phase!=PHASE:
                return False
            def unchanged(image):
                # 临按已复核同一张图的梗概标题、继续观看、跳过剧情及原点，不能误点对白。
                return (ctx._watch.review_frame is image and ctx._story_kind==SKIP
                        and allowed_point(ctx,actual) and clickable())
            return clicks.retry_missed(ctx,frame,actual,prior=retry,verify=unchanged)
        if point==CENTER:
            if _click_icon(ctx,actual)==1:
                ctx.log("已点跳过一次 · 未补点")
        else:
            ctx.click(*actual)
            ctx.log("已按下剧情确认，等待读回")
        return True
    except screen_guard.NavChanged as error:
        act=vars(ctx).get("_last_click")
        if act and (act.uncertain or act.attempted and not act.sent_at):
            # delivery 已留首个失败现场。交系统后缺回报既不能当作未发，也不能重排双击。
            raise
        if enabled(ctx) and ctx.frame_epoch==ctx.focus_epoch and ctx.delivered==before:
            # 原取景只证明曾经有按钮，不能把它作为临按拒绝的判定图。
            clicks.failed(ctx,"motion",error=error,sent_count=0)
        # 看护可能在发出后才报告变化。沿用防重状态，绝不把这次算作未按下。
        return ctx.delivered!=before
    except desktop.Stopped:
        raise
    except Exception as error:
        if not ctx.stop.is_set():
            incidents.signal(ctx,"exception",error=error)
        raise
    finally:
        ctx._story_frame=ctx._story_point=ctx._story_kind=ctx._story_box=None
        ctx.phase=original
        ctx._watch.discard()


def _pixels(ctx):
    """过场黑帧只使本次图标失效。会话、焦点、F9 及其他采集故障仍沿原路径报告。"""
    from modules.control.vision import vision
    try:
        return ctx._pixels()
    except RuntimeError as exc:
        if not vision.dark_frame(exc):
            raise
        return None


def _get_frame(ctx):
    """只在图标命中或核对梗概时取完整的已遮号帧。这里绝不执行任务教学、领取或导航。"""
    epoch=ctx.focus_epoch
    frame=_pixels(ctx)
    if frame is None or epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
        return None
    frame.setflags(write=False)
    ctx._frame=frame
    ctx._combat=ctx._menu_mark=ctx._seek_marker=ctx._seek_prompt=None
    ctx.frame_epoch=epoch
    ctx.last_frame=time.monotonic()
    return frame


def _summary_hint(ctx,*,left=False):
    """只看指定按钮的边框，在扩大范围内定位，不能提供点击许可。"""
    i=0 if left else 1
    box=_BAR_SEARCH[i]
    size=(box[2]-box[0],box[3]-box[1])
    return bool(_bar_centers(ctx._strip(box,size),i))


class Skip:
    """每次任务各自保存一次请求的阶段。坐标和识别结果不能跨帧续用。"""

    def __init__(self):
        """两个按钮各算各的冷却。只有确实看到梗概离开，才允许下一段再次确认。"""
        self.retry_icon=0.
        self.read_step=None
        self.misses=0
        self.unavailable=None
        self.probe=0.
        self.wait_until=0.
        self.told=False
        self.in_prompt=False
        self.absent=0
        self.icon_absent=0
        self.recheck=0.
        self.pending=None
        self.yielded=False
        self.reported=False
        self.clear_frames=0

    def _wait_read(self,ctx,step,reason,frame,*,first_only=False):
        """一次异常只消耗同一步的五轮。等完交回外层取新图，禁止在这里按键或恢复前台。"""
        if not enabled(ctx) or ctx._committing:
            return False
        if self.read_step!=step:
            self.read_step=step
            self.misses=0
            if step=="prompt" and reason=="read":
                incidents.signal(ctx,reason,frame=frame,expected_marks=3,target_valid=False,
                                 first_x=SKIP[0],first_y=SKIP[1],probe_only=True)
            elif step=="icon" and reason=="read":
                incidents.signal(ctx,reason,frame=frame,expected_marks=1,target_valid=False,sent_count=0,
                                 first_x=CENTER[0],first_y=CENTER[1],probe_only=True)
            elif first_only:
                # 首击已送，末次临按被撤销。只报整组实际发出一次，不把结果归到未发的末次点击。
                incidents.signal(ctx,reason,frame=frame,sent_count=1)
            elif reason!="motion":
                # 移位的真实判定图已由 confirm 交给看护，不能再把点击前的图当成本次拒绝图。
                clicks.failed(ctx,reason,frame=frame)
        if self.misses>=retrying.MAX_RETRIES:
            return False
        self.misses+=1
        return retrying.wait_retry(ctx,self.misses,deadline=ctx.end,frame=frame,report=False)

    def _track(self,ctx,point,delay):
        """标记已送达的一组动作。节拍双击按一个业务结果核对，最后一笔受公共控制器约束。"""
        self.pending=(ctx.game,ctx.focus_epoch,ctx.delivered,point,vars(ctx).get("_last_click"))
        self.yielded=False
        self.read_step=None
        self.reported=False
        self.clear_scope=(id(ctx),id(ctx.game),ctx.focus_epoch,ctx.delivered)
        self.clear_at=None
        self.clear_frames=0
        self.same_prompt_at=None
        self.recheck=time.monotonic()+delay

    def _send(self,ctx,frame,point,delay,*,retry=None):
        """松键或切窗打断正常返回时，按送达计数保留本次防重，原急停或异常继续上抛。"""
        before=ctx.delivered
        try:
            return press(ctx,frame,point,retry=retry)
        finally:
            if ctx.delivered!=before:
                self._track(ctx,point,delay)

    def _outcome(self,ctx,frame,now):
        """梗概确认可按原控件补一次。双箭头已走原节拍，黑场、动画、缺字都不补按。"""
        game,epoch,sent,point,action=self.pending
        if self.yielded and now<self.recheck:
            return False
        if now<self.recheck:
            # 图标允许快速进入梗概，冷却期间只检查提示边框，避免拖延确认动作。
            if point!=CENTER or not (bars(frame) if frame is not None else _summary_hint(ctx)):
                return True
        fresh=frame if frame is not None else _get_frame(ctx)
        scope=(id(ctx),id(ctx.game),ctx.focus_epoch,ctx.delivered)
        if self.clear_scope!=scope or ctx.focus_pending.is_set():
            self.clear_frames=0
            self.clear_at=None
            self.clear_scope=scope
        # 节拍第二击可能在 delivery 建档后、交系统前被撤销。整组仍防重，只观察新页面，
        # 不得把第一击的结果挂到这笔未发动作上。切窗后同样不能用旧点击作确认。
        same_group=(ctx.same_window_after_shift(game,epoch) and ctx.frame_epoch==ctx.focus_epoch
                    and not ctx.focus_pending.is_set() and ctx.delivered==sent
                    and action is not None and vars(ctx).get("_last_click") is action)
        bound=same_group and action.sent_at and action.before+1==sent and not action.uncertain
        first_only=(same_group and point==CENTER and action.phase==PHASE and action.before==sent
                    and not action.attempted and not action.sent_at and not action.uncertain)
        if ctx.focus_pending.is_set() or ctx.frame_epoch!=ctx.focus_epoch:
            self.clear_frames=0
            return True
        prompt=_summary_status(fresh) if fresh is not None else None
        if (point==SKIP and prompt is True and bound and not self.yielded and not action.retries
                and not action.observe_only and clicks.observed_on(ctx,action,fresh)):
            if self.same_prompt_at is None:
                self.same_prompt_at=ctx.last_frame
            elif (ctx.last_frame>self.same_prompt_at and now>=action.sent_at+1.45
                  and clickable() and not ctx._watch.busy()):
                ctx._story_summary=fresh
                try:
                    if self._send(ctx,fresh,SKIP,.85,retry=action):
                        self.wait_until=self.recheck
                        return True
                finally:
                    ctx._story_summary=None
        else:
            self.same_prompt_at=None
        if point==CENTER and prompt is True:
            if bound and not clicks.confirm(ctx,frame=fresh):
                if not self.reported:
                    clicks.failed(ctx,"wrong_view",frame=fresh)
                self.reported=True
                # 后继图已失效时保留原组防重。下一帧只观察，不能拿被拒绝的图转发梗概确认。
                self.yielded=True
                self.recheck=now+.42
                return False
            self.pending=None
            self.read_step=None
            return self._prompt(ctx,fresh,now)
        if now<self.recheck:
            return True
        # 同形按钮不代表同一页。明确的其他操作直接让出本帧，不点击、也不凭切页推断跳过成功。
        other=fresh is not None and prompt is False and bars(fresh)
        if other:
            if bound and not self.reported:
                clicks.failed(ctx,"wrong_view",frame=fresh,same_page=False,target_valid=False)
            self.reported=self.yielded=True
            self.clear_frames=0
            self.recheck=now+.42
            return False
        if fresh is None or prompt is None or prompt is True or shown(fresh):
            self.clear_frames=0
            if (bound or first_only) and not self.yielded:
                waiting=self._wait_read(ctx,"outcome","read" if prompt is None else "same_page",fresh,
                                        first_only=first_only)
                self.reported=True
                if waiting:
                    return True
            # 五次补读耗尽或原动作已失去绑定。保留防重，仅在后续外层取帧时观察，不占住主任务。
            if not self.yielded:
                ctx.log("剧情跳过已发，后继尚未核实，交回当前任务，不重复点击")
            self.yielded=True
            self.recheck=time.monotonic()+.42
            return False
        # 同一前台连续三次明确离开原控件，才允许把后面的剧情算作新段。
        if fresh is not ctx._frame or ctx.last_frame==self.clear_at:
            return not self.yielded
        self.clear_at=ctx.last_frame
        self.clear_frames+=1
        if self.clear_frames<3:
            return not self.yielded
        if bound and not self.yielded and not clicks.confirm(ctx,frame=fresh) and not self.reported:
            clicks.failed(ctx,"wrong_view",frame=fresh)
        self.pending=None
        self.read_step=None
        self.in_prompt=False
        self.yielded=False
        self.retry_icon=0.
        self.wait_until=now+.15
        return False

    def _prompt(self,ctx,frame,now):
        """先读按钮边线，命中才核对三个短标题。已发后的原页处理统一交给 _outcome。"""
        hint=bars(frame) if frame is not None else _summary_hint(ctx)
        if not hint:
            if self.in_prompt or self.read_step=="prompt":
                self.absent+=1
                # 首次补字时也保留本页额度。单帧漏掉边框不能把下一轮重置为第一次。
                if self.absent<3:
                    self.probe=0.
                    return True
                self.in_prompt=False
                self.read_step=None
                self.unavailable=None
                self.retry_icon=0.
                self.wait_until=now+.15
            return False
        if self.unavailable==SKIP:
            self.absent=0
            return False
        fresh=frame if frame is not None else _get_frame(ctx)
        status=_summary_status(fresh) if fresh is not None else None
        if status is None:
            # 黑场或残字不是一次明确的离页证据，不和之前的缺框样本拼成连续三帧。
            self.absent=0
            if self._wait_read(ctx,"prompt","read",fresh):
                self.probe=0.
                return True
            self.probe=time.monotonic()+.65
            return False
        if not status:
            if self.in_prompt:
                incidents.signal(ctx,"wrong_view",frame=fresh,target_valid=False)
            self.in_prompt=False
            self.read_step=None
            self.absent=0
            self.wait_until=0.
            return False
        self.in_prompt=True
        self.absent=0
        if clickable() and not ctx._watch.busy():
            # 缓存只跟随这个不可写原帧。移动前与真正按下前还各有独立新帧复核。
            ctx._story_summary=fresh
            try:
                sent=self._send(ctx,fresh,SKIP,.85)
            finally:
                ctx._story_summary=None
            if sent:
                self.wait_until=self.recheck
            elif enabled(ctx) and not self._wait_read(ctx,"prompt","motion",fresh):
                # 未送达的同一确认控件也有上限。只在原提示消失后重置资格。
                self.unavailable=SKIP
        return True

    def tick(self,ctx,frame=None):
        """已有任务直接复用原图，独立工具先取小块。返回是否仍有剧情要处理。"""
        if not _can_probe(ctx):
            return False
        now=time.monotonic()
        if self.pending is not None:
            return self._outcome(ctx,frame,now)
        seen=shown(frame) if frame is not None else visible(ctx)
        # 弹框出现就可以确认，不继承右上角按钮的重试间隔。无剧情时只低频扫一次按钮金边。
        pending=self.in_prompt or now<self.wait_until or (self.read_step=="prompt" and now>=self.probe)
        if pending or not seen and now>=self.probe:
            self.probe=now+.65
            if self._prompt(ctx,frame,now):
                return True
        if not seen:
            if now<self.wait_until:
                return True
            if self.read_step=="icon":
                self.icon_absent+=1
                if self.icon_absent<3:
                    return True
                self.read_step=None
            self.told=False
            self.retry_icon=0.
            # 梗概出现后右上角的图标通常已消失。只有 _prompt 确认离页才恢复梗概的额度。
            if self.unavailable==CENTER:
                self.unavailable=None
            return False
        self.icon_absent=0
        if self.unavailable==CENTER:
            return False
        if now<self.retry_icon or ctx._watch.busy():
            return True
        if not clickable():
            # 锁鼠状态的左键可能选中第一句对白。等玩家轻动鼠标后直接点，不要求停下。
            if not self.told:
                ctx.log("已看到跳过，轻动鼠标即可")
                self.told=True
            return True
        epoch=ctx.focus_epoch
        fresh=frame if frame is not None else _get_frame(ctx)
        if fresh is not None and bars(fresh):
            # 梗概淡入时旧箭头仍可能透出。优先核实这组按钮，绝不穿过弹窗重放箭头点击。
            return self._prompt(ctx,fresh,now)
        sent=ctx.delivered
        # 局部探针之后，完整原图可能已经没有图标。此时尚未进入看护，需要在这里留第一张拒绝帧。
        located=fresh is not None and shown(fresh)
        if located and self._send(ctx,fresh,CENTER,1.):
            # 保留首组的连续双击节拍。发送后锁住同一图标，只核实页面变化和梗概。
            self.wait_until=self.recheck
            self.retry_icon=self.wait_until
            self.probe=0.
            self.told=False
        elif ctx.delivered==sent and enabled(ctx):
            # 原意图未送达。等待后由下一轮重读图标和梗概，绝不直接重放按键。
            if ctx.focus_epoch!=epoch or ctx.focus_pending.is_set():
                return True
            if not self._wait_read(ctx,"icon","motion" if located else "read",fresh):
                self.unavailable=CENTER
            self.wait_until=time.monotonic()+.25
        return True


def _can_probe(ctx):
    """在看图前让出收费和待核操作，剧情不能替换原点击。独立工具每轮同样复核。"""
    from modules.control import screen_guard
    return (enabled(ctx) and not ctx._committing and ctx.phase not in screen_guard.PAID
            and not clicks.delivery_unknown(ctx) and not clicks.pending_store(ctx)
            and not getattr(vars(ctx).get("_last_click"),"requested",False))


def handle(ctx,frame):
    """任务内使用同一执行器，处理剧情后再交回全新帧。受本轮时限、动作数和 F9 统一约束。"""
    state=vars(ctx).get("_story_state")
    if (not vars(ctx).get("story_allowed") or ctx.phase==PHASE
            or vars(ctx).get("vine_focus") is not None or not _can_probe(ctx)
            or not ((state is not None and state.pending is not None) or shown(frame) or bars(frame))):
        return frame
    if state is None:
        state=ctx._story_state=Skip()
    while enabled(ctx):
        ctx.check()
        if not state.tick(ctx,frame):
            if (frame is not None and frame is ctx._frame and ctx.frame_epoch==ctx.focus_epoch
                    and not ctx.focus_pending.is_set()):
                return frame
            break
        # 首次直接使用现成的任务画面。等待只读小块，不持键，不重复整屏扫描。
        frame=None
        ctx.wait(.055)
    return ctx._fresh_frame()


def _waiting_for_restore(error,game=None):
    """只解释 Game.verify 的不可见窗口拒绝，不能让同时发生的缩放、权限或身份错误被吞掉。"""
    if type(error) is not RuntimeError or error.args!=("游戏已关闭、最小化或所在窗口有变，请重新检测",):
        return False
    if not desktop.DPI_READY or not desktop.physical_pixels():
        return False
    pids=desktop.game_pids()
    if len(pids)!=1:
        return False
    windows=[]
    def collect(hwnd,_):
        try:
            if (desktop.gui.IsWindowVisible(hwnd) and desktop.gui.GetClassName(hwnd)=="UnrealWindow"
                    and desktop.win32process.GetWindowThreadProcessId(hwnd)[1] in pids):
                windows.append(hwnd)
        except desktop.pywintypes.error as error:
            if error.winerror!=1400 or desktop.gui.IsWindow(hwnd):
                raise
    desktop.gui.EnumWindows(collect,None)
    return (len(windows)==1 and desktop.gui.IsIconic(windows[0])
            and (game is None or windows[0]==game.hwnd and game.pid in pids))


def watch(stop,log,*,expected_game=None,fight=None):
    """独立入口。只跟随玩家当前的唯一游戏前台，开关关闭、F9 或原进程退出时释放看护。"""
    from modules.control import session_guard
    from modules.management.orchestration import run_history
    flag=stop._maid49_story
    hot=session_guard.Emergency(stop)
    hot.start()
    try:
        # 互斥锁覆盖整轮，先由任务记录器结束输入看护，再释放独占权和急停热键。
        with desktop.exclusive(),ExitStack() as observations,run_history.managed(
                PHASE,active=True,paid=False,notify=None,log=log,stop=stop) as (prefs,history):
            game=expected_game
            ctx=None
            state=Skip()
            scene=getattr(stop,"_maid49_scene_window",None)
            identity=scene[1] if scene is not None else None
            if scene is not None and (game is not scene[0] or session_guard.desk is None
                                      or getattr(stop,"_maid49_window_identity",None)!=identity):
                raise RuntimeError("独立工具与核图原窗不符，未启用输入")
            found=False
            # 预载公共文字引擎。v6 在第一个实际文字框到来时启用，与其他功能共用。
            from modules.control.vision import vision
            vision.reader()
            log("小工具已就绪 · 切回游戏即可，F9 停止")
            while (flag.is_set() or fight is not None and fight.flag.is_set()) and not stop.is_set():
                # 等待期间不激活游戏。原进程关闭后不自动接管其他窗口，F9 在检测间隔内仍即时生效。
                if game is None:
                    try:
                        game=desktop.locate(stop=stop)
                    except (desktop.WindowPending,desktop.WindowMoved):
                        # 尚无可见主窗或首次定位正逢拖动，仍未授予输入。
                        stop.wait(.62)
                        continue
                    except desktop.Stopped:
                        raise
                    except RuntimeError as error:
                        if stop.is_set() or not _waiting_for_restore(error):
                            raise
                        stop.wait(.62)
                        continue
                if not desktop.gui.IsWindow(game.hwnd):
                    log("原游戏已退出")
                    return
                if desktop.gui.GetForegroundWindow()!=game.hwnd or desktop.gui.IsIconic(game.hwnd):
                    if ctx is not None:
                        ctx._watch.pause_focus()
                        observations.close()
                        history.unbind_scene(ctx)
                        ctx=None
                    stop.wait(.14)
                    continue
                if ctx is None:
                    try:
                        current=desktop.locate(stop=stop,expected_game=game)
                        current.verify(False)
                    except (desktop.WindowPending,desktop.WindowMoved,desktop.FocusLost):
                        # 原窗拖动或定位时恰好切走，只在松键状态等本人切回。没有可重发的按键。
                        if stop.is_set():
                            raise
                        stop.wait(.14)
                        continue
                    except desktop.Stopped:
                        raise
                    except RuntimeError as error:
                        if stop.is_set() or not _waiting_for_restore(error,game):
                            raise
                        stop.wait(.14)
                        continue
                    if (current.pid,current.hwnd,current.size)!=(game.pid,game.hwnd,game.size):
                        raise RuntimeError("独立工具的原游戏窗口或尺寸已变化，未继续输入")
                    game=current
                    ctx=desktop.Controller(game,stop,log,writable=True,timeout=180)
                    ctx.task_id=PHASE
                    ctx.story_wait=True
                    ctx.preferences=prefs
                    ctx.auto_monthly=False
                    # 先查原窗有无遮挡。被聊天框挡住时只等用户自行切回，不反复读整份客户端文件。
                    if ctx._cover() is not None:
                        ctx=None
                        stop.wait(.22)
                        continue
                    try:
                        guard=desktop.protect(ctx)
                    except (desktop.FocusChange,desktop.WindowMoved):
                        # 附加看护时还没有持键和动作许可，只从原句柄重新定位并验身份。
                        if stop.is_set():
                            raise
                        ctx=None
                        stop.wait(.15)
                        continue
                    # 同一 PID 和句柄也可能被重用，始终比对首次核实的进程创建时刻和文件身份。
                    if identity is None:
                        identity=guard.seal.identity
                    elif guard.seal.identity!=identity:
                        raise RuntimeError("原游戏进程或客户端有变化，请重新开启小工具")
                    # 只给通过原进程核验的本段绑定现场。失焦等待不重建任务记录。
                    ctx.run_record=history
                    history.bind_scene(ctx)
                    # 只绑定已经核实原窗的这一段。失焦时先松键，随后清除本段补读缓存和计数。
                    observations.enter_context(vision.ocr_review.observe(ctx))
                    history.stage(PHASE)
                    if not found:
                        log("已连接游戏 · F9 停止小工具")
                        found=True
                try:
                    if not guard.armed.is_set():
                        guard.acquire()
                    ctx.check()
                    if ctx._cover() is not None:
                        ctx._obscured()
                    handled=flag.is_set() and state.tick(ctx)
                    playing=False
                    if fight is not None:
                        if handled or not fight.flag.is_set():
                            # 离开剧情、关闭再开启或失焦后都要重新确认两帧目标，不能继承上一场的判定。
                            if vars(ctx).get("_tool_fight") is not None:
                                ctx._tool_fight=None
                                fight.reset()
                        else:
                            playing=fight.tick(ctx)
                    # 独立开关可跨多个片段。仅在本段观察时间接近结束时重建上下文。
                    if time.monotonic()>ctx.end-10:
                        guard.pause_focus()
                        observations.close()
                        history.unbind_scene(ctx)
                        ctx=None
                    stop.wait(.016 if playing else .035 if handled else .085)
                except (desktop.FocusChange,desktop.Obscured) as error:
                    # 暂停只失效旧图。由玩家切回游戏，不能用这里的权限切换用户窗口。
                    source=ctx._frame
                    guard.pause_focus()
                    if not stop.is_set():
                        incidents.signal(ctx,"blocked",frame=source,error=error)
                    source=None
                    observations.close()
                    history.unbind_scene(ctx)
                    ctx=None
                    stop.wait(.14)
    finally:
        hot.close()
