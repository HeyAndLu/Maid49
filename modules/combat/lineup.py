"""从国服 PC 的搭档界面读取当前出战名单。这里不编队、不更改出场顺序。"""
from modules.recovery import incidents, retrying
import time
import threading
import weakref
import cv2
from modules.control.vision import position, vision
from modules.combat import combat
from modules.combat.profiles import Formation, ROSTER


# 主菜单的搭档字样位于第一行。沿用原 81 像素文字框，
# 纵向以内外两行菜单的第一行范围为界，隔离下方的阶段计划。
PARTY_BOX=(737,440,818,510)


def _party_menu(page):
    """只有主菜单锚点完整、没有风险提示和异地同名项时才可读搭档。"""
    if (not page.safe().main_menu() or page.blocking_notice()
            or page.has("确认","取消","放弃","领取奖励","点击空白区域")):
        return False
    labels=[t for t in page.labels if t.text=="搭档"]
    if not labels:
        return True
    return len(labels)==1 and position.inside(labels[0].x,labels[0].y,PARTY_BOX)


def party_button(page,frame):
    """主菜单已核实后在同一格补读，返回本帧的文字中心。相邻行或多目标均拒绝。"""
    if not _party_menu(page):
        return None
    label=next((t for t in page.labels if t.text=="搭档"),None)
    # 主菜单两排、同名唯一和本帧完整字框已经互证，不再用敏感按钮的高分裁剪重复否决。
    if label and label.bounds and vision.PAGE_SCORE<label.confidence<=1:
        l,t,r,b=label.bounds
        if 0<l<=label.x<r<1920 and 0<t<=label.y<b<1080:
            return label
    measured=combat.local_text(frame,("搭档",),PARTY_BOX)
    if measured and label and label.bounds and not measured.same_detection(label):
        return None
    return measured


def open_menu(ctx, initial=None):
    """从主菜单打开搭档，动作前用新帧核对周围文字和按钮，回读启用阵容后才确认。"""
    from modules.session.navigation import panels
    page,frame=initial if initial is not None else panels.start(ctx)
    # 实测从历练折返时左侧标签能早于搭档出现。缺字只重读，不重放点击。
    initial_frame=frame
    for frame in retrying.samples(ctx,initial=initial_frame,observe_only=True):
        if frame is not initial_frame:
            if frame is None:
                continue
            page=panels.fixed(frame,"agenda")
            if page is None or not page.main_menu():
                # 固定菜单缺字时仍用同帧实际两行定位，不重复取一张同样的窄框。
                page=panels.regions(frame,"agenda")
        if page.safe().blocking_notice() or page.has("确认","取消","放弃","领取奖励","点击空白区域"):
            incidents.signal(ctx,"blocked",frame=frame)
            raise RuntimeError("搭档入口出现其他提示，未点击")
        target=party_button(page,frame)
        if target:
            def identify(view,image):
                if not view.main_menu() and _active_page(ctx,image):
                    return True
                if party_button(view,image):
                    return False
                return None

            def send(check):
                # 入口随文字重定位，以本帧目标交给控制器。既不比较两张背景，也不沿用固定框心。
                for fresh in retrying.samples(ctx,observe_only=True,deadline=ctx.end):
                    if fresh is None:
                        continue
                    check()
                    try:
                        view=vision.clear_navigation(vision.recognized(fresh))
                        if view.has("确认","取消","放弃","领取奖励","点击空白区域"):
                            raise retrying.FrameChanged("已离开原搭档入口或出现弹窗")
                        if _active_page(ctx,fresh):
                            if view.main_menu():
                                raise retrying.FrameChanged("搭档页与主菜单重叠，未补点")
                            return (view,fresh),fresh
                        button=party_button(view,fresh)
                    except vision.TimedOverlay as error:
                        incidents.signal(ctx,"read",frame=fresh,error=error)
                        continue
                    if button:
                        check()
                        if fresh is not ctx._frame:
                            continue
                        ctx.click(button.x,button.y)
                        return
                    incidents.signal(ctx,"read",frame=fresh)
                raise retrying.FrameChanged("临按未确认同一搭档按钮")

            # 主菜单两行及中央确认区，搭档页的职业框和三个页内标志由 inspect 独立读取。
            regions=(position.expand((370,270,1455,858)),)
            # 首次读到启用页的这一帧也参与名单核对，不能掠过它上面的手填冲突。
            # 搭档标题先于人物和四个名牌出现。名牌只决定何时开始识别，绝不用于确认编队。
            _,active=combat.click_result(ctx,"open",send,lambda:combat.read_transition(
                ctx,identify,.75,regions=regions,ready=frames))
            return active
        if not _party_menu(page):
            incidents.signal(ctx,"wrong_view",frame=frame)
            continue
        l,t,r,b=position.expand(PARTY_BOX)
        incidents.signal(ctx,"read",frame=frame,region_x=l,region_y=t,region_w=r-l,region_h=b-t,
                         expected_marks=1,unique_count=sum(v.text=="搭档" for v in page.labels))
    incidents.signal(ctx,"wrong_view",frame=ctx._frame)
    raise RuntimeError("尚未核实主菜单搭档入口，未点击")


# 实测四块姓名底板与角色站位透视相关，纵坐标不相同。先找金色职业框，再按列归位。
SLOTS=((355,691),(737,1012),(1035,1316),(1346,1680))
HEADER=((109,42,171,88,"搭档"),(1274,960,1465,1018,"快速编队"),(1650,966,1785,1012,"已启用"))


PLATES=(335,546,1720,858)


def columns(points):
    """按四栏顺序和各自原域归位，四枚实测职业框无需共享唯一的横移量。"""
    if len(points)!=4:
        return ()
    ordered=sorted(points,key=lambda p:p[0])
    for (x,y),(a,b) in zip(ordered,SLOTS):
        if not position.inside(x,y,(a,PLATES[1],b,PLATES[3])):
            return ()
    # 相邻两栏须容纳一枚职业框、右侧留白和最短的双字姓名，不能共用一个名牌。
    if any(b[0]-a[0]<105 for a,b in zip(ordered,ordered[1:])):
        return ()
    return tuple(ordered)


def _plates(frame):
    """在整组名牌允许的区域内找职业框。方框的宽、高、金色和边线仍按图标本身判断。"""
    # PLATES 约束中心。搜索片另留最大职业框半宽/半高，避免端点上的完整职业框被裁去一半。
    a,c,u,v=PLATES
    l,t,r,b=position.expand((a-13,c-13,u+13,v+13))
    view=cv2.cvtColor(frame[t:b,l:r],cv2.COLOR_BGR2HSV)
    mask=cv2.inRange(view,(14,63,135),(36,190,255))
    found={}
    solid=[]
    for x,y,w,h,size in cv2.connectedComponentsWithStats(mask)[2][1:]:
        # 实机 21×19，720p 还原后约 22×17。衣裙金饰可能同色，歧义时再核对左右及底边。
        if not (18<=w<=25 and 15<=h<=24 and 130<=size<=360):
            continue
        point=(int(l+x+w//2),int(t+y+h//2))
        if not any(position.inside(*point,(a,546,z,858)) for a,z in SLOTS):
            continue
        found[point]=(l+x,t+y,l+x+w,t+y+h)
        patch=mask[y:y+h,x:x+w]>0
        if patch[-2:,:].mean()>=.50 and min(patch[:,:2].mean(),patch[:,-2:].mean())>=.40:
            solid.append(point)
    points=columns(found) or columns(solid)
    return {p:found[p] for p in points}


def frames(frame):
    """返回当前画面四个职业框的实测中心。"""
    return tuple(_plates(frame))


def detective(frame,x,y,box=None):
    """按实测职业框归一四角星，宽高不同不再裁掉边线。侦探昵称不参与文字匹配。"""
    l,t,r,b=box or (x-10,y-9,x+11,y+10)
    gray=cv2.cvtColor(frame[t:b,l:r],cv2.COLOR_BGR2GRAY)
    if gray.shape!=(19,21):
        gray=cv2.resize(gray,(21,19),interpolation=cv2.INTER_LINEAR)
    return bool(gray[2:5,5:16].mean()-gray[7:10,5:16].mean()>42
                and gray[7:10,5:16].mean()<64 and gray[6:12,8:12].mean()<74
                and gray[2:12,:2].mean()>126 and gray[2:12,-2:].mean()>126)


class _SlotConflict(RuntimeError):
    """同槽出现不同角色名，不能作为缺字交给手填补位。"""

    def __init__(self,slot=None):
        self.slot=slot
        place=f"{slot} 号位" if slot else "同一位置"
        super().__init__(place+"读到不同搭档，未用手填覆盖")


_NAMES=(*ROSTER,"厄什栗")


def _known(rows):
    # 国服本名和旧配置的称号归为同一角色，局部补读也参与冲突核对。
    aliases={"厄什栗":"灰姑娘"}
    known=[]
    for text,score in rows:
        if not .57<=score<=1 or not isinstance(text,str):
            continue
        word="".join(text.split())
        name=aliases.get(word,word)
        if name in ROSTER:
            known.append((name,float(score)))
    if len({name for name,_ in known})>1:
        raise _SlotConflict()
    return known


def resolve_name(rows):
    """只接受两个裁剪读到的相同完整角色名，至少一次可靠且无其他可能角色。"""
    known=_known(rows)
    if len(known)>=2 and max(q for _,q in known)>vision.PAGE_SCORE:
        return known[0][0]
    return None


def recognize_slot(frame,point,rows,*,right=1920,slot=None):
    """只补缺失或互证不足的本槽。保留首读冲突，不按手填名单或期望队伍筛候选。"""
    initial=resolve_name(rows)
    if initial:
        return initial
    # 国服五字名的末字在 120 像素处被裁掉，158 像素又易带入后景。只复读当前槽位的长名字。
    wide=()
    if point[0]+174<=right and any("".join(word.split()).startswith("馨西亚") and score>=.57 for word,score in rows):
        x,y=point
        wide=vision.words_at(frame,(x+40,y-17,x+166,y+18),(x+40,y-16,x+163,y+17),(x+40,y-16,x+174,y+17))
        result=resolve_name([*rows,*wide])
        if result=="馨西亚二世" and resolve_name(wide)==result:
            return result
    candidates=[name for name,_ in _known(rows)]
    if len(candidates)>=2 and len(candidates[0])==2:
        # 窄框不足或两次弱读时仍有机会从实测名牌找回两字名，保留所有冲突。
        x,y=point
        narrow=[(x+40,y-h,x+40+w,y+h+1) for h,w in ((17,65),(17,59),(18,60),(15,62))
                if x+40+w<=right]
        extra=vision.words_at(frame,*narrow) if narrow else []
        _known([*rows,*wide,*extra])
        if len(extra)>=2 and not resolve_name(extra):
            doubtful=[i for i,(word,q) in enumerate(extra) if word not in _NAMES or q<=vision.PAGE_SCORE]
            if doubtful:
                index=max(doubtful,key=lambda i:extra[i][1])
                checked=vision.ocr_review.reconsider(frame,narrow[index],extra[index],names=_NAMES,minimum=combat.TEXT_MIN)
                _known([*rows,*wide,*extra,checked])
                extra[index]=checked
        if resolve_name(extra)==candidates[0]:
            return candidates[0]
        wide=(*wide,*extra)
    x,y=point
    # 右止于下一张实测职业框。姓名可以独立移动，但不能从已偏移的框再向原槽之外多搜一次。
    _,top,end,bottom=position.expand((x+14,y-38,x+220,y+39))
    if slot is not None:
        a,b=SLOTS[slot]
        _,start,limit,last=position.expand((a+14,PLATES[1]-38,b+220,PLATES[3]+39))
        top,end,bottom=max(start,top),min(limit,end),min(last,bottom)
    area=(x+14,top,min(right,end),min(bottom,1035 if x+14<420 else 1080))
    labels=vision.sections(frame,(area,)).labels
    hits=[v for v in labels if v.text in _NAMES]
    if not hits:
        # 限本槽实测短字行。只有字形接近的疑难项才送 v6，仍须准确读出完整姓名。
        for item in labels:
            if not item.bounds or not 2<=len(item.text)<=6:
                continue
            checked=vision.ocr_review.measured(frame,item,_NAMES,combat.TEXT_MIN)
            if checked.text in _NAMES:
                hits.append(checked)
    local=[(v.text,v.confidence) for v in hits]
    _known([*rows,*wide,*local])
    if len(hits)!=1 or not hits[0].bounds:
        return None
    label=hits[0]
    l,t,r,b=label.bounds
    if l<=area[0] or r>=area[2] or t<=area[1] or b>=area[3]:
        return None
    crop=(max(area[0],l-5),max(area[1],t-3),min(area[2],r+5),min(area[3],b+3))
    extra=vision.words_at(frame,crop)[0]
    _known([*rows,*wide,*local,extra])
    result=resolve_name([*rows,*local,extra])
    if result:
        return result
    # 已有名牌位置，但另一份裁剪缺字。只替换这个框的低质量读数，不增加独立票数。
    checked=vision.ocr_review.reconsider(frame,crop,extra,names=_NAMES,minimum=combat.TEXT_MIN)
    _known([*rows,*wide,*local,extra,checked])
    return resolve_name([*rows,*local,checked])


def inspect(frame,*,staging=False):
    """默认只读已启用队伍。周本备战必须明确指定 staging，防止两种阵容互借。"""
    plates=_plates(frame)
    points=tuple(plates)
    if not points:
        return ()
    # 周本的阵容单独保存，第三个按钮是开始战斗。两个页面不能共用确认结果。
    header=(*HEADER[:2],(1654,967,1782,1016,"开始战斗")) if staging else HEADER
    # 四个职业框和两枚底栏文字确定版式。标题受动画影响时仅复查自己的区域。
    rows=vision.words_at(frame,*(box[:4] for box in header))
    if len(rows)!=len(header):
        return ()
    for i,((word,score),(left,top,right,bottom,label)) in enumerate(zip(rows,header)):
        # 这里只辨认版式，绝不交付开局位置。周本实际开始另由 start_point 和 ready 核实。
        if word==label and vision.PAGE_SCORE<score<=1:
            continue
        if word in ("开始战斗","已启用","未启用","启用") and word!=header[2][4]:
            return ()
        # 周本与启用阵容的末项互斥。扩大查找但不把旁边的启用、未启用或开始战斗混入。
        names=(label,) if i!=2 else ("已启用","未启用","启用","开始战斗")
        region=(left,top,right,bottom)
        hit=combat.local_text(frame,names,region,exact_only=i==2)
        if not hit or hit.text!=label:
            return ()
    # 不定长的角色名使用短、中、长三种裁剪。固定框起点在职业框右侧约 40 像素。
    names=[None]*4
    indexes=[]
    pieces=[]
    for index,(x,y) in enumerate(points):
        if detective(frame,x,y,plates[(x,y)]):
            names[index]="侦探"
            continue
        # 一组裁剪若被下一列截到同一边界，只能计一份读数。
        end=plates[points[index+1]][0] if index<3 else 1920
        crops=dict.fromkeys((h,min(end,x+40+w)) for h,w in ((17,65),(16,86),(18,120),(18,158)))
        indexes.append((index,len(pieces),len(crops)))
        pieces.extend(frame[y-h:y+h+1,x+40:r] for h,r in crops)
    if pieces:
        values,_=vision.reader().text_recognizer(pieces)
        if values is None or len(values)!=len(pieces):
            return ()
        for slot,start,count in indexes:
            right=plates[points[slot+1]][0] if slot<3 else 1920
            rows=values[start:start+count]
            try:
                names[slot]=recognize_slot(frame,points[slot],rows,right=right,slot=slot)
            except _SlotConflict as error:
                raise _SlotConflict(slot+1) from error
    return tuple(names)


_roster=threading.local()


def _active_page(ctx,frame,*,guard=False):
    """冲突首次成立时保留启用页原帧，不记录识别原文。"""
    try:
        # 打开回执、首张名单和返回准备可能用同一张只读图。仅共用这张启用页的四槽，
        # 周本备战不走这里。遮挡、手填冲突和临按新图各自再核，不把同帧计成两次。
        last=getattr(_roster,"active",None)
        if last and last[0]() is frame and not frame.flags.writeable:
            seen=last[1]
        else:
            seen=inspect(frame)
            if not frame.flags.writeable:
                _roster.active=(weakref.ref(frame),seen)
        if seen:
            # 启用页四栏也可能透过确认层。采用同帧已读的整页，缺时只查中央交互区。
            page=vision.frame_page(frame)
            if page is None:
                page=vision.sections(frame,(position.expand((465,270,1455,858)),))
            vision.clear_navigation(page)
        return seen
    except vision.TimedOverlay as error:
        if not guard:
            incidents.signal(ctx,"read",frame=frame,error=error,expected_marks=4)
        else:
            ctx._watch.note_block("read",frame,error,expected_marks=4)
        return ()
    except _SlotConflict as error:
        if not guard:
            incidents.signal(ctx,"unstable",frame=frame,error=error,slot=error.slot,expected_marks=4)
        else:
            ctx._watch.note_block("unstable",frame,error,slot=error.slot,expected_marks=4)
        raise


def read_active(ctx, timeout=None, *, actual_only=False, initial=None):
    """启用队伍按槽实读。独立读取必须确认全部四人，战前配队才允许手填补位。"""
    if timeout is None:
        # 在原有七秒取帧及辨字预算之外，给即时、1、2、3、4 秒五轮重读留出完整等待时间。
        timeout=7.+sum(retrying.retry_delay(i) for i in range(1,retrying.MAX_RETRIES+1))
    deadline=min(ctx.end,time.monotonic()+timeout)
    manual=getattr(getattr(ctx,"battle",None),"names",None)
    if actual_only or not isinstance(manual,tuple) or len(manual)!=4:
        manual=("",)*4
    stable=[None]*4
    matches=[0]*4
    scope=combat.ReadScope(ctx)
    epoch=scope.epoch
    seen=()
    ctx._party_read=None
    for frame in retrying.pairs(ctx,initial=initial,pause=.05,deadline=deadline):
        if frame is None:
            # 一组内只见过一次的姓名，不能隔着黑帧与下一组拼成双读。已核实的同队槽仍保留。
            matches=[n if n>=2 else 0 for n in matches]
            continue
        scope.check(ctx,frame)
        if ctx.focus_epoch!=epoch:
            # 只保留读取任务。纯平移前后的槽位及连续次数不能合并。
            epoch=ctx.focus_epoch
            stable=[None]*4
            matches=[0]*4
            ctx._party_read=None
        seen=_active_page(ctx,frame)
        if not seen:
            incidents.signal(ctx,"read",frame=frame,expected_marks=4)
            matches=[0]*4
            ctx._party_read=None
            continue
        ctx._party_read=frame
        for i,name in enumerate(seen):
            if not name:
                continue
            if (stable[i] and stable[i]!=name) or (manual[i] and manual[i]!=name):
                incidents.signal(ctx,"unstable",frame=frame,slot=i+1,matches=sum(n>=2 for n in matches),
                                 expected_marks=4)
                raise RuntimeError(f"{i+1} 号位实读搭档与原阵容或指定角色冲突，未继续配队")
            stable[i]=name
            matches[i]+=1
        # 至少有一个槽在本次启用页复核通过。全空的四栏不能直接生成一支手填队伍。
        if any(n>=2 and seen[i] for i,n in enumerate(matches)) and all(
                n>=2 or manual[i] for i,n in enumerate(matches)):
            ctx.check()
            if epoch!=ctx.focus_epoch:
                ctx._party_read=None
                continue
            scope.check(ctx,frame)
            if actual_only and len(set(stable))!=4:
                incidents.signal(ctx,"unstable",frame=frame,expected_marks=4,matches=len(set(stable)))
                raise RuntimeError("搭档页出现重复角色，未回传阵容")
            # 手填槽的一次同名弱读不应拖完五轮，也不能把手填或单帧结果回传为实读。
            return tuple(name if n>=2 else None for name,n in zip(stable,matches))
        if not any(seen) or any(not name and not manual[i] for i,name in enumerate(seen)):
            incidents.signal(ctx,"read",frame=frame,matches=sum(n>=2 for n in matches),expected_marks=4)
    # 手填可以补全未读清的位置。其余槽位返回空，交给上层明确指出所缺位置。
    incidents.signal(ctx,"timeout",frame=ctx._frame,matches=sum(n>=2 for n in matches),expected_marks=4)
    if actual_only:
        ctx._party_read=None
        raise RuntimeError("未实读确认已启用的四个搭档，未用手填名单代替")
    if (ctx._party_read is not None and ctx._party_read is ctx._frame and epoch==ctx.focus_epoch
            and not ctx.focus_pending.is_set() and any(n>=2 and seen[i] for i,n in enumerate(matches))):
        scope.check(ctx,ctx._party_read)
        if any(manual[i] and name and manual[i]!=name for i,name in enumerate(stable)):
            incidents.signal(ctx,"unstable",frame=ctx._party_read,expected_marks=4)
            raise RuntimeError("搭档回读与手填位置存在冲突，未使用手填覆盖")
        return tuple(name if n>=2 else None for name,n in zip(stable,matches))
    raise RuntimeError("未能确认已启用的四人搭档页，没有切换或保存队伍")


def leave_preview(ctx,name,page,frame):
    """选阶预览后启动配队，先核对同一副本的左右栏，再返回沙漏旁读取阵容。"""
    from modules.session.navigation import panels
    from modules.dungeon import tiers, gear, material_cards
    if (name not in (*material_cards.DESTINATIONS,panels.HERO,*gear.NAMES) or
            page.has("确认","取消","放弃","领取","再来一次","退出历练","挑战中","挑战失败","暂停中")):
        incidents.signal(ctx,"wrong_view",frame=frame)
        raise RuntimeError("当前页不是本局的选阶预览，未返回")
    # 记录已读到的原关卡与选阶。只给漏字、黑场补帧，不在真的换关、换档后按返回。
    state=None
    original=None
    scope=combat.ReadScope(ctx)
    epoch=scope.epoch
    for check in retrying.pairs(ctx,initial=frame,deadline=ctx.end):
        if check is None:
            state=None
            continue
        scope.check(ctx,check)
        if epoch!=ctx.focus_epoch:
            # 原目的关卡和档位仍须匹配，重新读取本代次的两张选阶页。
            state=None
            epoch=ctx.focus_epoch
        try:
            fresh=page if check is frame and name not in material_cards.CASES else tiers.entry_page(check,name)
        except vision.TimedOverlay as error:
            incidents.signal(ctx,"read",frame=check,error=error)
            state=None
            continue
        if fresh is None:
            incidents.signal(ctx,"read",frame=check)
            state=None
            continue
        if fresh.safe().blocking_notice() or fresh.has("确认","取消","放弃","领取","再来一次","退出历练","挑战中","挑战失败","暂停中"):
            incidents.signal(ctx,"blocked",frame=check)
            raise RuntimeError("副本预览出现其他提示，未发送返回")
        try:
            current=tiers.inspect(check,fresh,name)
        except vision.TimedOverlay as error:
            incidents.signal(ctx,"read",frame=check,error=error)
            state=None
            continue
        if not current:
            incidents.signal(ctx,"read",frame=check)
        elif original is None:
            # 本步只从选阶预览返回。未选行的金边、锁图标和扫光不代表当前难度改变。
            original=current.selected
        elif current.selected!=original:
            incidents.signal(ctx,"unstable",frame=check)
            raise RuntimeError("选阶页发生变化，未发送返回")
        if current and current.selected==state:
            break
        state=current.selected if current else None
    else:
        incidents.signal(ctx,"timeout")
        raise RuntimeError("多次双帧复核仍未读清同一目标副本和档位，不退出当前页面")
    if name in material_cards.CASES:
        ctx.phase="material_enter"
        ctx._tier_read=(check,fresh)
    ctx.key("esc")
    ctx.log("已从"+name+"选阶页返回，未进入战斗")
    if name in material_cards.CASES:
        return case_exit_result(ctx)
    return panels.wait_page(ctx,lambda p:p.world(),"回到沙漏附近",region="hourglass")


def case_exit_result(ctx):
    """周本预览和已核账的周本都只看 Esc 后的城市、菜单或历练列表。"""
    from modules.session.navigation import field,panels
    page,frame=panels.wait_page(ctx,lambda p:p.world() or p.main_menu() or field.target(p,"agenda_back"),
                                "周本选阶返回")
    return leave_training(ctx,page) if field.target(page,"agenda_back") else (page,frame)


def leave_agenda(ctx,page,frame):
    """首次打本从待办退回城市或主菜单，返回核实后的页面和同帧图像。城市、选阶等其他起点原样交还。"""
    from modules.management.energy import energy
    from modules.session.navigation import field, panels
    from modules.dungeon.repeat import repeat
    # 只看原待办标题区域。普通任务栏、主菜单的待办按钮都不能当成已经打开的页签。
    if not page.only(("待办事项",),(65,20,245,65)):
        return page,frame
    page=energy.navigation(page)
    title=energy.agenda_title(page)
    if title=="城中漫游":
        # 今日计划以足迹页结束，下一次连刷或试跑从同一页直接退回，不碰漫游任务行。
        # field.step 自带公共重读。不能因首帧返回锚点缺字就改开别的页签。
        field.step(ctx,"daily_back")
        ctx.log("已从城中漫游返回，继续本轮安排")
        return panels.wait_page(ctx,lambda p:p.main_menu() or p.world(),"漫游返回",region="agenda")
    if title=="历练":
        return leave_training(ctx,page)
    # 其余已知待办页签及漫游标题局部缺字复用历练导航。先核实历练标题，再按一次返回。
    repeat.open_training(ctx)
    return leave_training(ctx)


def leave_training(ctx,page=None):
    """从未开战的历练顶层返回。复用当前页，交回实际到达的主菜单或城市和同一帧。"""
    from modules.control.evidence import NavChanged
    from modules.dungeon import click_result
    from modules.management.energy import energy
    from modules.recovery import menu_recovery
    from modules.session.navigation import field,panels

    ctx.phase="agenda_back"
    if page is None:
        page=vision.frame_page(ctx._frame)
    if not page or not field.target(page,"agenda_back"):
        def training(image):
            current=vision.frame_page(image)
            if current and (current.has("进入历练","领取奖励","放弃","挑战中","确认","取消")
                            or current.world() or current.main_menu()):
                raise retrying.FrameChanged("已离开历练顶层，未发送返回")
            return energy.training_header(image)

        retrying.require_view(ctx,training,"历练列表标题",initial=ctx._frame)

    # 普通 Esc 不登记鼠标回执。只认本次按键正常松开，且上一笔点击已结束的同一控制器。
    # 实机首按 75 毫秒后原列表持续不变。两次均沿用主菜单退层的 120 毫秒稳按。
    ctx.check()
    origin=menu_recovery._scope(ctx)
    game,epoch,before,source=ctx.game,ctx.focus_epoch,ctx.delivered,ctx._frame
    last=vars(ctx).get("_last_click")
    with click_result.sending(ctx):
        ctx.key("esc",.12)
    released=time.monotonic()
    deadline=retrying.static_window(ctx)
    if ctx.delivered!=before+1:
        incidents.signal(ctx,"blocked",frame=ctx._frame,action="退出")
        raise retrying.FrameChanged("历练返回的按键送达不明，未补按")

    def same_step(frame):
        # 与主菜单退层同用 1.2 秒响应期。按新帧采集时刻判断，识图慢不能让过渡帧获得补按资格。
        return (frame is not None and frame is ctx._frame and frame is not source
                and released+1.2<=ctx.last_frame and time.monotonic()<deadline
                and ctx.game is game and ctx.frame_epoch==ctx.focus_epoch==epoch
                and ctx.phase=="agenda_back" and ctx.delivered==before+1
                and vars(ctx).get("_last_click") is last and (last is None or last.finished)
                and menu_recovery._scope(ctx)==origin and menu_recovery._ready(ctx))

    def arrived(view):
        return view.main_menu() or view.world()

    def result_or_unchanged(view):
        # 先认后继。只在仍为原列表时把判断交回外层，识图回调内不发键。
        if arrived(view):
            return True
        frame=ctx._frame
        return (not view.blocking_notice() and same_step(frame) and menu_recovery._training_list(frame)
                and not vision.lesson_card(frame) and vision.login_reward_days(frame) is None)

    # 普通取帧保留控制器对月卡和教学的原有处理。期间一旦有其他送达，旧 Esc 就不能再补。
    def returned(detect,title,*,timeout=None):
        # 正常首帧可能已在原控制器领完并关闭月卡，补读帧则由 MonthlyArrival 交接。
        # 两条路径都必须取消旧 Esc，按领后实际落点重新导航。
        day=getattr(ctx.stop,"_maid49_day",None)
        available=day is not None and not getattr(ctx.stop,"monthly_attempted",False)

        def settled():
            return (available and ctx.delivered==delivered+2 and getattr(ctx.stop,"monthly_attempted",False)
                    and getattr(ctx.stop,"monthly_day",None)==day and menu_recovery._scope(ctx)==origin
                    and ctx.same_read_scope(game,epoch) and menu_recovery._ready(ctx))

        try:
            page,image=panels.wait_page(ctx,lambda view:detect(view) or settled(),title,
                                        timeout=timeout,region="agenda",missing=RuntimeError)
            if not arrived(page) and settled():
                return panels.menu_after_monthly(ctx)
            return page,image
        except vision.MonthlyArrival as error:
            if not panels.collect_monthly_on_return(ctx,error,delivered=delivered):
                raise
            return panels.menu_after_monthly(ctx)

    delivered=before+1
    view,frame=returned(result_or_unchanged,"核对历练返回页")
    if not arrived(view):
        incidents.signal(ctx,"same_page",frame=frame,action="退出",same_page=True,can_repeat=True,sent_count=1)
        ctx.check()
        if same_step(frame):
            # 重新走 agenda_back 的整页与独立临按看护，不能用退层检测或旧鼠标点击直接放行。
            try:
                with click_result.sending(ctx):
                    ctx.key("esc",.12)
            except NavChanged:
                # 首次返回迟到时，临按撤权后仅观察。已交系统或送达不明仍由公共纠错核对。
                ctx.check()
                if ctx.delivered!=before+1 or not menu_recovery._ready(ctx):
                    raise
            else:
                if ctx.delivered!=before+2:
                    incidents.signal(ctx,"blocked",frame=ctx._frame,action="退出")
                    raise retrying.FrameChanged("历练补按的送达不明，未再次返回")
                delivered=before+2
                ctx.log("历练列表 · 原页仍在，已补按一次 Esc，正在核实返回结果")
        # 补按后或原凭据变化后只认后继，不再接受原页，也不延长本次退层的截止。
        view,frame=returned(arrived,"历练列表返回",timeout=max(0.,deadline-time.monotonic()))
    ctx.log("已从历练列表返回，未进入战斗")
    return view,frame


def open_city(ctx,page,frame):
    """渐进补读搭档快捷键，再核实新帧。成功只按一次，遇到冲突立即停止。"""
    from modules.session.navigation import panels, field
    from modules.dungeon.repeat import beacon
    # 选阶返回时组合键文字先亮，Alt 和功能轮盘稍后独立出现。仅在未发任何按键时补读。
    initial=frame
    for frame in retrying.samples(ctx,initial=initial,observe_only=True):
        if not vision.clear_frame(frame):
            continue
        if frame is not initial:
            try:
                page=panels.scene(frame,gate=False)
            except vision.TimedOverlay as error:
                incidents.signal(ctx,"read",frame=frame,error=error)
                continue
        if page.safe().blocking_notice() or page.has("确认","取消","放弃","暂停中","挑战中","挑战失败"):
            incidents.signal(ctx,"blocked",frame=frame)
            raise RuntimeError("打开搭档前出现暂停或其他交互")
        if not page.world():
            continue
        if page.battle_objective() or page.conversation_prompt() or page.has("击败所有敌人",
                    "进入历练","重新挑战","点击空白","开启宝箱","是否","确定"):
            break
        try:
            if page.has("领取") and not beacon.prompt(frame,page):
                break
        except (beacon.PromptDrift,vision.TimedOverlay) as error:
            incidents.signal(ctx,"read",frame=frame,error=error)
            continue
        anchor=field.target(page,"menu",frame)
        if not anchor:
            continue
        if page.has("开启历练"):
            # 原沙漏的提示发生变化时不再套用空闲城市的快捷键条件，防止把其他交互当成淡入。
            verified=panels._gate_switch(ctx,page,frame,anchor)
        else:
            verified=panels.verify(ctx,frame,anchor,"menu")
        if not verified:
            incidents.signal(ctx,"unstable",frame=ctx._frame)
            # 下层已完成整组补读，避免嵌套重试把时限放大。
            break
        ctx.check()
        ctx.key("party")
        return
    incidents.signal(ctx,"wrong_view",frame=frame)
    raise RuntimeError("城市画面不稳定或有其他交互，未按搭档键")


def _matching(ctx,fresh,names,observed,*,guard=False):
    current=_active_page(ctx,fresh,guard=guard)
    if not current:
        return False
    for index,name in enumerate(current):
        if name and name!=names[index]:
            if not guard:
                incidents.signal(ctx,"unstable",frame=fresh,slot=index+1,expected_marks=4)
            else:
                ctx._watch.note_block("unstable",fresh,slot=index+1,expected_marks=4)
            raise _SlotConflict(index+1)
    return all(name or not observed[i] for i,name in enumerate(current))


def same_active(ctx,before,fresh):
    """业务及临按共用。启用页必须仍是原队，允许既有手填缺位，任何新识别冲突都阻断。"""
    ticket=vars(ctx).get("_party_expected")
    if (not ticket or before is None or fresh is None or before is fresh or ctx.phase!="party_back"
            or before is not vars(ctx).get("_party_read") or before is not ctx._frame):
        return False
    scope,names,observed=ticket
    if scope.moved(ctx):
        return False
    scope.check(ctx,before)
    if not _matching(ctx,fresh,names,observed,guard=True):
        ctx._watch.note_block("read",fresh,expected_marks=sum(bool(n) for n in observed))
        return False
    return ticket is vars(ctx).get("_party_expected") and before is ctx._frame and not scope.moved(ctx)


def _party_return(ctx,team,seen):
    """末次名单页可作返回准备图。临按同队复核独立取图，平移后不沿用旧名单图。"""
    from modules.control.evidence import NavChanged
    scope=combat.ReadScope(ctx)
    initial=vars(ctx).get("_party_read")
    if initial is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
        initial=None
    for fresh in retrying.samples(ctx,initial=initial,observe_only=True,deadline=ctx.end):
        if fresh is None:
            continue
        scope.check(ctx,fresh)
        current=combat.ReadScope(ctx)
        if not _matching(ctx,fresh,team.names,seen):
            incidents.signal(ctx,"read",frame=fresh,expected_marks=sum(bool(n) for n in seen))
            continue
        ctx.check()
        if fresh is not ctx._frame or current.moved(ctx):
            continue
        scope.check(ctx,fresh)
        ctx._party_read=fresh
        ctx._party_expected=(current,team.names,seen)
        try:
            ctx.key("esc")
        except NavChanged as error:
            # 仅看护明确撤销且送达序号不变。下一次使用原五轮的新帧，不重按已经发出的返回。
            ctx._party_read=ctx._party_expected=None
            if ctx.delivered!=scope.sent or ctx._committing or ctx._watch.held.active:
                raise
            ctx.check()
            scope.check(ctx)
            incidents.signal(ctx,"motion",error=error,sent_count=0)
            continue
        return
    raise retrying.FrameChanged("搭档返回前仍未核实原队，未按返回")


def prepare(ctx,options):
    """在城市、菜单或搭档页组建本次队伍。返回核对后的队伍并回到原入口，不改变任何成员。"""
    try:
        with combat.report_failures(ctx):
            return _prepare(ctx,options)
    finally:
        # 读取、回调或组队校验提前失败也不得给后续步骤留下启用页许可。
        ctx._party_read=ctx._party_expected=None


def _prepare(ctx,options):
    from modules.session.navigation import panels, field
    from modules.management.energy import energy
    from modules.recovery import menu_recovery
    from modules.dungeon import gear, material_cards
    ctx.phase="party"
    actual_only=ctx.task_id=="party"
    # 手填只补实读缺项。无论已填写几人，普通入口都必须进入当前已启用的搭档页。
    # 淡入期间只读补帧，不能因孤立的历练文字就认定已在列表或选阶。
    for frame in retrying.samples(ctx,observe_only=True):
        if frame is None:
            continue
        seen=_active_page(ctx,frame)
        if seen:
            break
        try:
            page=panels.scene(frame,gate=False)
            if page.safe().blocking_notice():
                incidents.signal(ctx,"blocked",frame=frame)
                raise RuntimeError("搭档导航前发现其他交互，未操作")
            if page.has("暂停中","返回战斗","挑战失败","战斗失败","确认","取消","放弃奖励"):
                incidents.signal(ctx,"blocked",frame=frame)
                raise RuntimeError("配队起点有暂停、失败或其他操作提示，已停止")
            if page.world() or page.main_menu():
                break
            if page.has("进入历练"):
                stage=getattr(ctx,"party_stage",None)
                titles={panels.HERO,panels.BOOK,*material_cards.DESTINATIONS,*gear.NAMES}
                seen_stages={t.text for t in page.labels if t.text in titles
                             and position.inside(t.x,t.y,(65,20,344,110))}
                if seen_stages and stage and seen_stages!={stage}:
                    incidents.signal(ctx,"wrong_view",frame=frame)
                    raise RuntimeError("当前选阶页与本次配队目标不符")
                if len(seen_stages)==1 and stage:
                    break
            elif energy.agenda_title(energy.navigation(page)):
                break
        except vision.TimedOverlay as error:
            incidents.signal(ctx,"read",frame=frame,error=error,expected_marks=4)
            continue
    else:
        incidents.signal(ctx,"wrong_view")
        raise menu_recovery.Unreadable("配队起点多次重读仍未核实，未操作")
    initial=frame if seen else None
    if not seen:
        if page.has("进入历练"):
            page,frame=leave_preview(ctx,getattr(ctx,"party_stage",None),page,frame)
        else:
            page,frame=leave_agenda(ctx,page,frame)
        # 之前返回步骤只允许 Esc。打开搭档必须切回搭档阶段，不能继承上个页面的限制。
        ctx.phase="party"
        if page.has("开启历练"):
            page=panels._gate_shortcuts(page,frame)
        if page.main_menu():
            initial=open_menu(ctx,(page,frame))
        elif page.world() and not page.has("击败所有敌人"):
            open_city(ctx,page,frame)
        else:
            incidents.signal(ctx,"wrong_view",frame=frame)
            raise RuntimeError("需要从城市、主菜单、待办或已启用搭档页核对本次阵容，未进本")
    seen=read_active(ctx,actual_only=actual_only,initial=initial)
    # 先回传实测结果，再处理手动补位和冲突。回执不代表其他位置验证通过。
    callback=getattr(ctx,"on_roster",None)
    if callable(callback):
        callback(seen)
    try:
        # 独立读取只报告真实槽位和资料默认职责。没有主 C 也可查看，战前 resolve 仍严格校验。
        team=Formation(seen,tuple(ROSTER[n].role for n in seen)) if actual_only else options.resolve(seen)
    except RuntimeError as error:
        # 只交付槽位数量，手填姓名和识别文本均留在业务层。
        incidents.signal(ctx,"wrong_view",frame=getattr(ctx,"_party_read",None),error=error,
                         matches=sum(bool(name) for name in seen),expected_marks=4)
        raise
    ctx.log(("实读搭档（默认职责）  " if actual_only else "搭档  ")+team.describe())
    if not actual_only and not team.index("治疗") and team.index("护盾"):
        ctx.log("本队没有治疗，低血量时尝试护盾，不将护盾计作回血")
    # 复用已核对的四个槽位。Esc 仅用于返回，不点击快速编队或启用。
    ctx.phase="party_back"
    try:
        with combat.report_failures(ctx):
            _party_return(ctx,team,seen)
    finally:
        ctx._party_read=ctx._party_expected=None
        ctx.phase="party"
    from modules.session.preflight import arrival
    first=retrying.after_fade(ctx,seconds=2.6,ready=lambda f:arrival.main_menu(f) or arrival.has_alt(f))
    panels.wait_page(ctx,lambda p:p.main_menu() or p.world(),"搭档页返回",region="agenda",initial=first)
    return team
