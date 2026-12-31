"""精确配队仅关闭简化模式中的自动切人和大招，始终保留原有辅助项与处决设置。"""
from modules.recovery import incidents, retrying
import cv2
import numpy as np

from modules.control.vision import position, vision
from modules.combat import combat


# 国服 PC 原生 1080p 脱敏实图。首项为操作模式，接着依次为辅助化解、进攻辅助、
# 自动释放处决、自动释放大招、自动释放切人。开关文字都在右列同一中心。
TOP = (546, 644, 741, 838, 935)
ROWS = (470, 567, 664, 761, 860, 956)
X = 1632
NAMES = ("操作模式", *combat.SWITCHES)
TARGETS = ("自动释放切人", "自动释放大招")


class SettingsUnreadable(ValueError):
    """仅此类缺字或尚未稳定的布局可当作等待。内部算法异常留给公共诊断。"""


def _surface(frame):
    """验证标准战斗设置帧，返回灰度图。中央留白出现新的弹窗文字时立即停止。"""
    if frame.shape != (1080, 1920, 3) or frame.dtype != np.uint8:
        raise RuntimeError("配队设置缺少标准化的 1920×1080 战斗画面")
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    # 设置页插画和扫光会变化，共用已有弹窗检查，避免整片背景的亮点触发误停。
    vision.require_frame(frame)
    return gray


def _option_pair(gray,points,rows):
    """没有完整选中圈时也排除上弹的两个单字。以实测开关列为依据。"""
    # 行距约 97，展开两项相隔 73。第一项应更靠近上弹位置而不是上面的常驻行。
    for i,name in enumerate(NAMES[:len(rows)]):
        if name not in TARGETS:
            continue
        (_,y),_=points[name]
        on,off=y-167,y-94
        # 半行距用于分行，额外取景保留边界上的完整单字，不把框边当作字边。
        base=TOP if len(rows)==len(TOP) else ROWS
        l,t,r,b=position.expand((X-48,base[i]-167-48,X+48,base[i]-94+48))
        t,b=max(t,on-60),min(b,off+60)
        if t>=b or l>=r:
            continue
        ink=(gray[t:b,l:r]>150).astype(np.uint8)
        joined=cv2.morphologyEx(ink,cv2.MORPH_CLOSE,np.ones((5,5),np.uint8))
        glyphs=[]
        for a,c,w,h,n in cv2.connectedComponentsWithStats(joined)[2][1:]:
            if (12<=w<=43 and 12<=h<=42 and n>=40 and position.inside(l+a+w//2,t+c+h//2,
                    (X-22,base[i]-167-22,X+22,base[i]-94+22))
                    and a>0 and a+w<r-l and c>0 and c+h<b-t):
                glyphs.append((l+a,l+a+w,t+c+h//2))
        for left,right,cy in glyphs:
            if abs(cy-on)>=min(37,abs(cy-rows[i-2])):
                continue
            if any(abs(other_y-off)<37 and 52<=other_y-cy<=92 and min(right,r2)>max(left,l2)
                   for l2,r2,other_y in glyphs):
                return True
    return False


def _menu_matches(gray,opened,rows,points):
    """圈随弹出菜单移动。用本帧开关、开关选项和唯一选中圈消歧，不查猜测列上的背景亮点。"""
    base=TOP if len(rows)==len(TOP) else ROWS
    bands=[]
    if opened:
        (_,on),first=points["当前选项"]
        (_,off),second=points["目标选项"]
        # 实测两项相隔约 73，同列且上下不重叠。投影的上弹距离只引导单字定位。
        if not (first[3]<=second[1] and second[3]<=points[opened][1][1]
                and max(first[0],second[0])<min(first[2],second[2])):
            return False
        index=NAMES.index(opened)
        bands=[(first[2],on,base[index]-167),(second[2],off,base[index]-94)]
    else:
        for name,((_,y),bounds) in points.items():
            if name in TARGETS:
                bands.extend((bounds[2],y-d,base[NAMES.index(name)]-d) for d in (167,94))
    if not bands:
        return False
    # 实测圈内约 123～141 个亮点。先按各自基准搜索，四边各留最大半径及一圈背景。
    l,top,r,end=position.expand((1800,min(v for _,_,v in bands)-28,1856,max(v for _,_,v in bands)+28))
    mask=(gray[top:end,l:r]>160).astype(np.uint8)
    circles=[]
    for a,c,w,h,n in cv2.connectedComponentsWithStats(mask)[2][1:]:
        if not (7<=w<=25 and 7<=h<=25 and .7*w<=h<=1.4*w and 30<n<=360
                and 0<a and a+w<r-l and 0<c and c+h<end-top):
            continue
        px,py=int(l+a+w//2),int(top+c+h//2)
        # 只认实测字形右侧的完整轮廓。73 像素行距的中点用于区分上下两项。
        matches=[i for i,(edge,cy,origin) in enumerate(bands)
                 if l+a>edge and position.inside(px,py,(1814,origin-14,1842,origin+14)) and abs(py-cy)<37]
        if matches:
            circles.append(matches)
    if opened:
        return circles==[[0]]
    return not circles and not _option_pair(gray,points,rows)


def _mode_region(base):
    return (1550,base[0]-24,1710,base[0]+24)


def _mode(frame):
    """滚动前后共用原域，只有实测唯一的模式字行可用。"""
    # 滚动或左右栏分时到位时，模式名可能处于另一布局。两端只作基准，按唯一实测字框判定。
    current=combat.local_text(frame,combat.MODES,(1550,ROWS[0]-24,1710,TOP[0]+24))
    if not current:
        raise SettingsUnreadable("未定位唯一的操作模式")
    if current.text!="简化模式":
        raise RuntimeError("设置页未处于简化模式")
    return current


def _glyph(frame,gray,x,y,expected,*,origin=None):
    """单字常低于通用文字检测门槛，按行内笔画定位，再对实测字形做两份独立裁剪。

    同一行相邻下拉项相隔 73，纵向使用已定位的行带。横向按原开关列每侧 150 搜索，
    绝不让下一行的同名开关、选中圈或下拉箭头提供落点。
    """
    # 单字快读框半宽 22，另留闭运算与完整笔画边缘，原域端点上的字不截半。
    origin=y if origin is None else origin
    l,t,r,b=position.expand((X-48,origin-48,X+48,origin+48))
    t,b=max(t,y-37-24),min(b,y+37+24)
    if t>=b:
        return None
    ink=(gray[t:b,l:r]>150).astype(np.uint8)
    # 约 26 像素的中文单字可能有断笔，用小尺寸闭运算组合笔画，字宽上下限均不决定开关值。
    joined=cv2.morphologyEx(ink,cv2.MORPH_CLOSE,np.ones((5,5),np.uint8))
    choices=[]
    for a,c,w,h,n in cv2.connectedComponentsWithStats(joined)[2][1:]:
        if not (12<=w<=43 and 12<=h<=42 and n>=40):
            continue
        cx,cy=int(l+a+w//2),int(t+c+h//2)
        if (not position.inside(cx,cy,(X-22,origin-22,X+22,origin+22)) or abs(cy-y)>=37
                or not (26<=cx<=1894 and 26<=cy<=1054)
                or a<=0 or c<=0 or a+w>=r-l or c+h>=b-t):
            continue
        choices.append((cx,cy,(int(l+a),int(t+c),int(l+a+w),int(t+c+h))))
    if not choices:
        return None
    if len(choices)==1 and expected!="未知":
        cx,cy,bounds=choices[0]
        # 原双框已经包含完整字形时复用读数，不再调用 OCR。
        if x-22<=bounds[0] and bounds[2]<=x+22 and y-22<=bounds[1] and bounds[3]<=y+22:
            return expected,(cx,cy),bounds
    boxes=[(cx-d,cy-d,cx+d,cy+d) for cx,cy,_ in choices for d in (22,26)]
    rows=vision.words_at(frame,*boxes)
    hits=[]
    for i,(cx,cy,bounds) in enumerate(choices):
        value=combat.agree(rows[i*2:i*2+2])
        if value=="未知" and len(choices)==1:
            # 只复核已定位的一个字形，不给空白行、多个候选或原有开关冲突投票。
            pair=rows[:2]
            known={word for word,q in pair if word in ("开","关") and q>=.42}
            if len(known)==1:
                pair=[vision.ocr_review.reconsider(frame,box,item,names=("开","关"),minimum=combat.TEXT_MIN)
                      if item[1]<.42 and (item[0] in known or item[0] not in ("开","关")) else item
                      for box,item in zip(boxes,pair)]
                value=combat.agree(pair)
        if value!="未知":
            hits.append((value,(cx,cy),bounds))
    if len(hits)==1 and expected in ("未知",hits[0][0]):
        return hits[0]
    return None


def _inspect(frame,opened=None,rows=ROWS,*,verified=None):
    """返回本帧开关值、取景、实测行及目标点。调用者提供的行只标明滚动前后布局。"""
    gray=_surface(frame)
    base=TOP if len(rows)==len(TOP) else ROWS
    # 只在首次测量时共用同一只读图上已核实的完整模式行。滚动、切换和临按必须各自定位。
    current=verified[1] if verified and verified[0] is frame and not frame.flags.writeable else _mode(frame)
    x=current.x
    # 模式行仅提供快读位置。滚动中左右栏可能独立移动，原行缺字时从各自基准找完整行名。
    rows=[current.y+value-base[0] for value in base]
    visible=[name for name in NAMES[:len(base)] if name in TARGETS and (not opened or opened==name)]
    if not visible:
        raise SettingsUnreadable("未读清轮切项目")
    title=(91,61,178,101)
    left=max(0,61+x-X)
    boxes=[title,(x-80,current.y-24,x+80,current.y+24)]
    for name in visible:
        y=rows[NAMES.index(name)]
        # 不向左下遮号区伸展快读框。投影落在屏外时，仍可在同帧查到实际行。
        boxes.append((left,y-24,left+165,y+24) if 24<=y<=1011 else None)
    def controls():
        targets={name:rows[NAMES.index(name)] for name in visible}
        if opened:
            y=targets[opened]
            targets.update({"当前选项":y-167,"目标选项":y-94})
        pairs=[(x-r,y-r,x+r,y+r) for y in targets.values() for r in (22,26)]
        if any(not (0<=l<r<=1920 and 0<=t<b<=1080) for l,t,r,b in pairs):
            return targets,None
        return targets,pairs

    # 正常页保持标题、行名、双框单字同批快读，只有重定位改变行高才重取字框。
    _,initial=controls()
    available=[i for i,box in enumerate(boxes) if box is not None]
    words=vision.words_at(frame,*(boxes[i] for i in available),*(initial or ()))
    headers=dict(zip(available,words))
    if words[0][0]!="战斗" or not vision.literal_score("战斗",words[0][1]):
        if not vision.local_label(frame,("战斗",),title,heading=True):
            raise SettingsUnreadable("战斗设置标题未读清")
    if words[1][0]=="经典模式" and vision.PAGE_SCORE<words[1][1]<=1:
        raise RuntimeError("设置行标题或模式冲突，未操作")
    for index,name in enumerate(visible,2):
        # 保留本帧已经读清的行。另一行缺字不应迫使它再次经过通用按钮阈值。
        word,score=headers.get(index,("",0.))
        if word==name and vision.PAGE_SCORE<score<=1:
            continue
        i=NAMES.index(name)
        center=base[i]
        label=combat.local_text(frame,(name,),(61,center-24,226,center+24))
        if not label or label.bounds[3]>1035:
            raise SettingsUnreadable("轮切项目名称未读清")
        rows[i]=label.y
        boxes[index]=label.bounds
    targets,pairs=controls()
    rows=tuple(rows)
    heights=[targets[name] for name in visible]
    if heights[0]<=current.y or any(boxes[i][3]>boxes[i+1][1] for i in range(2,len(boxes)-1)):
        raise SettingsUnreadable("配队开关的相邻行无法区分")
    origins={name:base[NAMES.index(name)] for name in visible}
    if opened:
        origins.update({"当前选项":origins[opened]-167,"目标选项":origins[opened]-94})
    # 先以同一行取开关，_glyph 再按实测笔画提供点位；局部取景框本身不提供落点。
    if pairs is None:
        raise SettingsUnreadable("本帧菜单或开关未完整显示")
    tail=words[len(available):] if pairs==initial else vision.words_at(frame,*pairs)
    boxes.extend(pairs)
    values={}
    points={}
    for i,(name,y) in enumerate(targets.items()):
        pair=tail[2*i:2*i+2]
        value=combat.agree(pair)
        if value=="未知":
            # 光标遮住一个字框时以第三种裁剪补足两份证据，不能用多数票盖过反向值。
            readings=[(word,q) for word,q in pair if word in ("开","关") and q>=.42]
            if len(readings)==1:
                readings.extend(vision.words_at(frame,(x-30,y-24,x+30,y+24)))
                value=combat.agree(readings)
            if len({text for text,q in readings if text in ("开","关") and q>=.42})>1:
                raise SettingsUnreadable("开关读数相互矛盾")
        observed=_glyph(frame,gray,x,y,value,origin=origins[name])
        if not observed:
            raise SettingsUnreadable("未定位同一行的唯一开关文字")
        actual,point,bounds=observed
        if value=="未知" and any(text!=actual for text,q in readings if text in ("开","关") and q>=.42):
            raise SettingsUnreadable("开关局部读数与原值冲突")
        values[name]=actual
        points[name]=(point,bounds)
    # 右列自行移动后须与各自的真实行名一一对应，不能借用相邻开关。
    if any(points[a][1][3]>points[b][1][1] for a,b in zip(visible,visible[1:])):
        raise SettingsUnreadable("配队开关的相邻字形发生重叠")
    if not _menu_matches(gray,opened,rows,points):
        raise SettingsUnreadable("自动释放菜单正在变化")
    if opened and (values.pop("当前选项"),values.pop("目标选项"))!=("开","关"):
        raise RuntimeError("开关选项与本次目标冲突，未切换")
    return values,boxes,rows,points


def _read(frame,opened=None,rows=ROWS):
    """兼容导航与控制器的开关读数接口。"""
    return _inspect(frame,opened,rows)[:2]


def same_switch(ctx,before,fresh,point):
    """供输入看护复核原击与新帧的同一控件。落点移动出本次实测字形时必须撤销本击。"""
    ticket=vars(ctx).get("_precision_target")
    if (not ticket or ticket[0] is not before or before is not vars(ctx).get("_precision_read")
            or point!=ticket[3] or ticket[1] not in TARGETS or ticket[2] not in (None,ticket[1])):
        return False
    _,name,opened,_,rows,recorded,original_bounds=ticket
    key="目标选项" if opened else name
    try:
        # 原帧的测量已绑定本次票据，只重读临按新图，避免重复 OCR 使新图过期。
        old=dict(recorded)
        now,_,_,latest=_inspect(fresh,opened,rows)
    except SettingsUnreadable as error:
        ctx._watch.note_block("read",fresh,error,click=True,first_x=point[0],first_y=point[1])
        return False
    l,t,r,b=original_bounds
    if old!=now or old.get(name)!="开" or not (l<=point[0]<r and t<=point[1]<b):
        ctx._watch.note_block("unstable",fresh,click=True,first_x=point[0],first_y=point[1],target_same=False)
        return False
    # 容差用于寻找新目标。原输入落点必须仍在本帧单字的实测笔画边界内。
    l,t,r,b=latest[key][1]
    if l<=point[0]<r and t<=point[1]<b:
        return True
    x,y=latest[key][0]
    ctx._watch.note_block("motion",fresh,click=True,first_x=point[0],first_y=point[1],next_x=x,next_y=y,
                          offset_x=x-point[0],offset_y=y-point[1],target_same=True,sent_count=0)
    return False


def _confirm(ctx, frame, opened=None, rows=ROWS):
    """在当前滚动位置获取开关状态。滚轮只发一次，点击由单独的结果核对处理。"""
    scope=combat.ReadScope(ctx)
    for frame in retrying.samples(ctx,initial=frame,observe_only=True,deadline=ctx.end):
        if frame is None:
            continue
        if frame is not ctx._frame and scope.moved(ctx):
            continue
        scope.check(ctx,frame)
        try:
            values,_=_read(frame,opened,rows)
        except (SettingsUnreadable,vision.TimedOverlay) as error:
            incidents.signal(ctx,"read",frame=frame,error=error,limit=retrying.MAX_RETRIES)
            continue
        ctx.check()
        if frame is not ctx._frame and scope.moved(ctx):
            continue
        scope.check(ctx,frame)
        # 此帧已经读清配队开关，后续滚轮和点击无需整页再识别。
        ctx._precision_read=frame
        return values
    incidents.signal(ctx,"timeout")
    raise RuntimeError("未读清简化模式或轮切开关，未重复操作")


class _ExitScope(combat.ReadScope):
    """首次返回与未发重建都只属于当前控制器、原配队配置以及最近一次确认的送达序号。"""

    def __init__(self,ctx):
        super().__init__(ctx)
        self.controller=ctx
        self.setting=ctx.battle

    def check(self,ctx,frame=None,*,sent=None):
        if ctx is not self.controller or vars(ctx).get("battle") is not self.setting or not combat.precise(ctx):
            raise retrying.FrameChanged("配队设置的控制器或原配置已更换，未按返回")
        super().check(ctx,frame,sent=sent)


def bind_exit(ctx,frame,values):
    """只绑定调用方本帧实读的最终两项。原返回次数及是否允许再按由导航层独立决定。"""
    ctx._precision_exit=None
    if (frame is None or frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch
            or ctx.focus_pending.is_set() or ctx.phase!="battle" or not combat.precise(ctx)
            or not isinstance(values,dict) or set(values)!=set(TARGETS)
            or any(values[name]!="关" for name in TARGETS)):
        incidents.signal(ctx,"unstable",frame=frame)
        raise retrying.FrameChanged("两项配队开关未在当前画面同时核实关闭，未按返回")
    ctx._precision_read=frame
    ctx._precision_exit=(frame,_ExitScope(ctx),tuple((name,values[name]) for name in TARGETS))
    if not exit_bound(ctx,frame):
        ctx._precision_exit=ctx._precision_read=None
        incidents.signal(ctx,"unstable",frame=frame)
        raise retrying.FrameChanged("配队设置回读图已失效，未按返回")


def exit_bound(ctx,before):
    """仅检查已读清两项均关的本次返回意图。托管锁内不取图、不读字，不授予鼠标或滚轮。"""
    ticket=vars(ctx).get("_precision_exit")
    if (not ticket or type(ticket) is not tuple or len(ticket)!=3 or ticket[0] is not before
            or before is None or before is not ctx._frame or before is not vars(ctx).get("_precision_read")
            or ctx.phase!="battle" or vars(ctx).get("_precision_target") is not None
            or vars(ctx).get("_precision_scroll") is not None or vars(ctx).get("_combat") is not None
            or not isinstance(ticket[1],_ExitScope) or ticket[1].moved(ctx)
            or ticket[2]!=tuple((name,"关") for name in TARGETS)):
        return False
    try:
        ticket[1].check(ctx,before)
    except retrying.FrameChanged:
        return False
    return True


def same_exit(ctx,before,fresh):
    """Esc 前重认战斗设置标题、简化模式、收起的值列及两项关闭状态。只返回判定。"""
    ticket=vars(ctx).get("_precision_exit")
    if not exit_bound(ctx,before) or fresh is None or fresh is before:
        return False
    try:
        values,_=_read(fresh,rows=ROWS)
    except (SettingsUnreadable,vision.TimedOverlay):
        return False
    return ticket is vars(ctx).get("_precision_exit") and exit_bound(ctx,before) and values==dict(ticket[2])


def same_scroll(ctx,before,fresh):
    """供看护在每一格滚动前核实当前设置页。行随滚轮移动，不复用原图上的标题像素。"""
    scope=vars(ctx).get("_precision_scroll")
    if (not isinstance(scope,combat.ReadScope) or scope.moved(ctx) or ctx.phase!="battle"
            or before is not ctx._frame or before is not vars(ctx).get("_precision_read")
            or vars(ctx).get("_precision_target") is not None or fresh is None or fresh is before):
        return False
    scope.check(ctx,before)
    # 标题不随列表滚动；模式行会从 TOP 滚至 ROWS。两端都允许横纵各 150，不能把经典模式混入。
    title=vision.local_label(fresh,("战斗",),(89,60,181,105),heading=True)
    mode=combat.local_text(fresh,combat.MODES,(1550,ROWS[0]-24,1710,TOP[0]+24))
    return bool(title and mode and mode.text=="简化模式")


def _scroll(ctx, before):
    """滚动一次，按实际滚动量重定位两行。返回已核实的开关和行中心。"""
    scope=combat.ReadScope(ctx)
    ctx.check()
    if scope.moved(ctx) or ctx._frame is not vars(ctx).get("_precision_read"):
        # 尚无任何滚轮事件，允许从本代次完整页重新核实原值。
        scope.check(ctx)
        values=_confirm(ctx,None,rows=TOP)
        if values!=before:
            incidents.signal(ctx,"unstable",frame=ctx._frame)
            raise retrying.FrameChanged("滚动前配队开关值已变化，未操作")
        scope=combat.ReadScope(ctx)
    from modules.control.evidence import NavChanged
    ctx._precision_scroll=scope
    interrupted=False
    try:
        ctx.scroll_settings()
    except NavChanged:
        # 四格滚动中途可能已发出部分事件，绝不重滚。只在新页完整核出两行时接续。
        scope.check(ctx)
        interrupted=True
    finally:
        ctx._precision_scroll=None
    sent=scope.sent
    # 等一次滚动到位，之后按公共间隔只看行标题与开关。
    ctx.wait(.16)
    for frame in retrying.samples(ctx,observe_only=True,deadline=ctx.end):
        if frame is None:
            continue
        scope.check(ctx,frame,sent=sent)
        try:
            if interrupted:
                vision.clear_navigation(vision.recognized(frame))
            values,_,rows,_=_inspect(frame,rows=ROWS)
        except (SettingsUnreadable,vision.TimedOverlay) as error:
            incidents.signal(ctx,"read",frame=frame,error=error)
            continue
        if any(values[name]!=value for name,value in before.items()):
            incidents.signal(ctx,"unstable",frame=frame)
            raise RuntimeError("滚动前后自动大招状态不一致，未点击")
        ctx.check()
        if frame is not ctx._frame and scope.moved(ctx):
            continue
        scope.check(ctx,frame,sent=sent)
        ctx._precision_read=frame
        return values,rows
    incidents.signal(ctx,"timeout")
    raise RuntimeError("滚动后未确认自动释放切人，未重复滚动")


def _switch(ctx,name,before,rows,*,select):
    """打开该行或明确选择关。两步分别核实，不按坐标猜测当前菜单。"""
    shown={name:before[name]}
    expected={**before,name:"关"} if select else shown
    original=shown if select else before
    source=name if select else None
    destination=None if select else name

    def read_state(image,menu):
        # 标题亮笔画仅用于滚动定位。只要原行标题、开关值及选择圈都在原处，
        # 就不因扫光把亮字中线移走而否决整行。实际落点仍由控制器按原行复核。
        try:
            return _read(image,menu,rows)[0]
        except SettingsUnreadable:
            # _read 用缺行、开关字形和菜单轮廓拒绝未就绪帧。保护异常照常上抛。
            return None

    def send(check):
        # 已有首帧原值。临按前只需在一张新帧上重认标题、开关和选择圈。
        for fresh in retrying.samples(ctx,observe_only=True,deadline=ctx.end):
            if fresh is None:
                continue
            check()
            try:
                page=vision.clear_navigation(vision.recognized(fresh))
                if page.has("不可用","已锁定","未解锁","确认","取消","无法切换"):
                    raise RuntimeError("配队设置出现锁定或提示，已停止")
                try:
                    values,_,actual,points=_inspect(fresh,source,rows)
                except SettingsUnreadable:
                    values=None
                if values is None:
                    after=read_state(fresh,destination)
                    if after==expected:
                        # 原击迟到的展开或已关闭状态交回原点击核实。没有待补点的发件记录不能结清。
                        ctx._precision_read=fresh
                        return after,fresh
                    if after is not None:
                        incidents.signal(ctx,"unstable",frame=fresh,target_same=False)
                        raise retrying.FrameChanged("配队菜单已切换，状态与本次目标不符")
            except vision.TimedOverlay as error:
                incidents.signal(ctx,"read",frame=fresh,error=error)
                continue
            if values is None:
                incidents.signal(ctx,"read",frame=fresh)
                continue
            if values!=original:
                incidents.signal(ctx,"unstable",frame=fresh,target_same=False,sent_count=0)
                raise RuntimeError("当前配队开关值已改变，未按下")
            check()
            if fresh is not ctx._frame:
                continue
            break
        else:
            raise retrying.FrameChanged("未读清同一配队开关或原菜单，未按下")
        ctx._precision_read=fresh
        point,bounds=points["目标选项" if select else name]
        ctx._precision_rows=actual
        ctx._precision_target=(fresh,name,source,point,actual,tuple(values.items()),bounds)
        try:
            ctx.click(*point)
        finally:
            ctx._precision_target=None

    def identify(page,image):
        values=read_state(image,destination)
        if values is not None:
            if values!=expected:
                raise RuntimeError("点击后开关与目标不一致，已停止")
            return True
        values=read_state(image,source)
        if values is not None:
            if values!=original:
                raise RuntimeError("原菜单中的开关值已变化，未重复按下")
            return False
        return None

    def read():
        # 行标题与选项由 _read 逐框判定，另看中央提示，避免在每轮扫描整页。
        result,frame=combat.read_transition(ctx,identify,.35,regions=(position.expand((420,210,1490,900)),))
        if result is None:
            return None,frame
        ctx._precision_read=frame
        return expected,frame

    return combat.click_result(ctx,"select" if select else "open",send,read)


def configure(ctx, page, frame) -> tuple[str, ...]:
    """在已打开的简化设置页核对开关，仅返回本次实际关闭且已读回的项目名。"""
    with combat.report_failures(ctx):
        return _configure(ctx,page,frame)


def _configure(ctx,page,frame):
    ctx._precision_exit=None
    initial=_ExitScope(ctx)
    ctx.check()
    initial.check(ctx)
    # 原窗、尺寸和比例由控制器核实。_surface 只接受已归一的标准帧，实际落点由 Game.point 反算。
    def mode(view):
        vision.clear_navigation(view)
        current=combat.mode_row(view)
        if (view.has("取消","确认","确定","不可用","已锁定","未解锁","重新挑战","领取奖励")
                or current and current.text!="简化模式"):
            raise RuntimeError("未确认简化模式或设置页存在弹窗")
        return current

    original=mode(page)
    verified=None
    # 原页和图均一致时可沿用已核模式。新图仍独立核对标题、同行、冲突和实际字框。
    def measured(image):
        nonlocal verified
        view=vision.recognized(image)
        value=original if image is frame and view is page and not image.flags.writeable else mode(view)
        if not value or not value.bounds:
            return None
        if not any(position.inside(value.x,value.y,_mode_region(layout)) for layout in (ROWS,TOP)):
            return None
        verified=image,value
        return value
    frame=retrying.require_view(ctx,measured,"实际简化模式列",initial=frame)
    # require_view 只交还 measured 已通过的本代次同帧，不再做一次整页标题和模式列判定。
    if frame is not ctx._frame:
        raise retrying.FrameChanged("配队设置页面已变")
    # 首先在同一帧核实真实末项，不以模式字心推算是否已滚至底部。
    rows=ROWS
    try:
        values,_,rows,_=_inspect(frame,rows=rows,verified=verified)
    except (SettingsUnreadable,vision.TimedOverlay) as error:
        # 露出完整左侧末项时，先在原页补读右值。只有末项不在而首屏已核准才请求滚动。
        view=vision.frame_page(frame)
        last=(61,ROWS[-1]-24,226,ROWS[-1]+24)
        visible=view is not None and any(t.text==NAMES[-1] and t.bounds and t.bounds[3]<=1035
                and vision.PAGE_SCORE<t.confidence<=1 and position.inside(t.x,t.y,last) for t in view.labels)
        if visible or isinstance(error,vision.TimedOverlay):
            incidents.signal(ctx,"read",frame=frame,error=error)
            values=_confirm(ctx,None,rows=ROWS)
        else:
            values,rows=_scroll(ctx,_confirm(ctx,frame,rows=TOP))
    else:
        ctx.check()
        if initial.moved(ctx) and frame is not ctx._frame:
            values=_confirm(ctx,None,rows=ROWS)
        else:
            initial.check(ctx,frame)
            ctx._precision_read=frame
    ctx._precision_rows=rows
    changed = []
    for name in TARGETS:
        if values[name] == "关":
            continue
        _switch(ctx,name,values,rows,select=False)
        values=_switch(ctx,name,values,rows,select=True)
        changed.append(name)
    # 配置中的每次输入由 click_result 逐项确认。从最后一项回读开始，送达数不得再改变。
    scope=_ExitScope(ctx)
    ctx.check()
    initial.check(ctx,sent=scope.sent)
    source=vars(ctx).get("_precision_read")
    if scope.moved(ctx) or initial.moved(ctx) and (source is None or source is not ctx._frame):
        # 平移可能早于上方 scope 的创建。只补读新帧的两项关闭结果，绝不重滚或重新切换。
        scope.check(ctx)
        values=_confirm(ctx,None,rows=ROWS)
        source=ctx._precision_read
    scope.check(ctx,source)
    bind_exit(ctx,source,values)
    return tuple(changed)
