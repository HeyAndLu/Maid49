"""从国服 PC 的搭档界面读取当前出战名单。这里不编队、不更改出场顺序。"""
import time
import cv2
import vision
from devtools.profiles import ROSTER


def _party_menu(page):
    """确认本帧是主菜单且没有确认对话框、其他位置的同名按钮。拒绝时不能靠等待忽略提示。"""
    if not page.safe().main_menu() or page.has("确认","取消","放弃","领取奖励","点击空白区域"):
        return False
    return not any(t.text=="搭档" and (abs(t.x-778)>12 or abs(t.y-482)>12) for t in page.labels)


def party_button(page, frame):
    """输入同帧文字与图像，返回菜单中唯一的搭档入口；错页、弹窗或文字冲突返回空。"""
    if not _party_menu(page):
        return None
    # 实拍 1080p 菜单整页识别搭档只有 0.552，裁切 81 和 66 像素宽均超过 0.65。
    # 保留四个菜单锚点与原点击阈值，同时排除位于其他位置的同名文字。
    words,_=vision.reader().text_recognizer([frame[464:501,737:818],frame[465:500,746:812]])
    if len(words)==2 and all("".join(word.split())=="搭档" and score>=.65 for word,score in words):
        return vision.Label("搭档",778,482,float(min(row[1] for row in words)))
    return None


def open_menu(ctx, initial=None):
    """从主菜单打开搭档，动作前用新帧核对周围文字和按钮，至多点击一次。"""
    from devtools import panels
    page,frame=initial if initial is not None else panels.start(ctx)
    # 实测从历练折返时左侧标签能早于搭档出现。缺字只重读，不重放点击。
    initial_frame=frame
    for frame in vision.samples(ctx,initial=initial_frame,observe_only=True):
        if frame is not initial_frame:
            if frame is None:
                continue
            page=panels.fixed(frame,"agenda")
            if page is None:
                continue
        if not _party_menu(page):
            continue
        target=party_button(page,frame)
        if target:
            if not panels.verify(ctx,frame,target,"agenda"):
                break
            ctx.click(target.x,target.y)
            return
    raise RuntimeError("尚未核实主菜单搭档入口，未点击")


# 实测四块姓名底板与角色站位透视相关，纵坐标不相同。先找金色职业框，再按列归位。
SLOTS=((355,691),(737,1012),(1035,1316),(1346,1680))
HEADER=((109,42,171,88,"搭档"),(1274,960,1465,1018,"快速编队"),(1650,966,1785,1012,"已启用"))


def columns(points):
    """把发现的职业框按屏幕四个栏位归类。少框、重复或动画遮挡时没有可靠的槽位。"""
    groups=[[p for p in points if a<=p[0]<=b] for a,b in SLOTS]
    return tuple(col[0] for col in groups) if all(len(col)==1 for col in groups) else ()


def frames(frame):
    """由框的色相、宽高和实心像素数检测姓名底板。返回四个金色方框的中心坐标。"""
    # 实机职业框为 21×19，720p 降采样还原后约 22×17，金色像素数 202 至 238。
    # 下方区域只包括名牌高度，绝不扫描个人账号区。
    view=cv2.cvtColor(frame[546:858,335:1720],cv2.COLOR_BGR2HSV)
    mask=cv2.inRange(view,(14,63,135),(36,190,255))
    points=[(335+int(x+w//2),546+int(y+h//2))
            for x,y,w,h,size in cv2.connectedComponentsWithStats(mask)[2][1:]
            if 18<=w<=25 and 15<=h<=24 and 130<=size<=360]
    complete=columns(points)
    if complete:
        return complete
    # 厄什栗衣裙的金色装饰可能与职业框同尺寸。仅在同栏重复时检查底边和左右边的金色覆盖率。
    # 国服四个职业框下边两行最少 66%，两侧最少 53%。保留抗锯齿余量，缺框仍不推测槽位。
    solid=[]
    for x,y,w,h,size in cv2.connectedComponentsWithStats(mask)[2][1:]:
        if 18<=w<=25 and 15<=h<=24 and 130<=size<=360:
            patch=mask[y:y+h,x:x+w]>0
            if patch[-2:,:].mean()>=.50 and min(patch[:,:2].mean(),patch[:,-2:].mean())>=.40:
                solid.append((335+int(x+w//2),546+int(y+h//2)))
    return columns(solid)


def detective(frame,x,y):
    """用主角职业框的暗色四角星确认侦探。用户自取的昵称不读入名单。"""
    gray=cv2.cvtColor(frame[y-9:y+10,x-10:x+11],cv2.COLOR_BGR2GRAY)
    # 四角星上部比中段宽线明亮，盾图案上下两处近似等亮。加边沿金色和中心暗部约束。
    return bool(gray[2:5,5:16].mean()-gray[7:10,5:16].mean()>42
                and gray[7:10,5:16].mean()<64 and gray[6:12,8:12].mean()<74
                and gray[2:12,:2].mean()>126 and gray[2:12,-2:].mean()>126)


def resolve_name(rows):
    """只接受两个裁剪读到的相同完整角色名，至少一次可靠且无其他可能角色。"""
    # 国服搭档卡显示角色本名，旧配置与战斗循环使用称号。仅映射两个已确认的全名，不做模糊匹配。
    aliases={"厄什栗":"灰姑娘"}
    names=[(aliases.get(word,word),float(score)) for text,score in rows if score>=.57
           for word in ("".join(text.split()),)]
    known=[(n,q) for n,q in names if n in ROSTER]
    if len(known)>=2 and len({n for n,_ in known})==1 and max(q for _,q in known)>=.65:
        return known[0][0]
    return None


def recognize_slot(frame,point,rows):
    """先用整组姓名结果，只有两个以上相同的低分短名才单独重读本槽，不放宽置信度。"""
    initial=resolve_name(rows)
    if initial:
        return initial
    # 国服五字名的末字在 120 像素处被裁掉，158 像素又易带入后景。只复读当前槽位的长名字。
    if any("".join(word.split()).startswith("馨西亚") and score>=.57 for word,score in rows):
        x,y=point
        extra=vision.words_at(frame,(x+40,y-17,x+166,y+18),(x+40,y-16,x+163,y+17),(x+40,y-16,x+174,y+17))
        if resolve_name(extra)=="馨西亚二世" and not any(
                word in ROSTER and word!="馨西亚二世" and score>=.57 for word,score in rows):
            return "馨西亚二世"
    candidates=["".join(word.split()) for word,q in rows if q>=.57 and "".join(word.split()) in ROSTER]
    if len(candidates)<2 or len(set(candidates))!=1 or len(candidates[0])!=2:
        return None
    # 三号位法索实拍，混合长名时单框最高 0.641，独立分批为 0.658 至 0.664。
    x,y=point
    narrow=[frame[y-h:y+h+1,x+40:x+40+w] for h,w in ((17,65),(17,59),(18,60),(15,62))]
    extra,_=vision.reader().text_recognizer(narrow)
    return candidates[0] if resolve_name(extra)==candidates[0] else None


def inspect(frame,*,staging=False):
    """默认只读已启用队伍。周本备战必须明确指定 staging，防止两种阵容互借。"""
    points=frames(frame)
    if not points:
        return ()
    # 周本的阵容单独保存，第三个按钮是开始战斗。两个页面不能共用确认结果。
    header=(*HEADER[:2],(1654,967,1782,1016,"开始战斗")) if staging else HEADER
    tiles=[frame[t:b,l:r] for l,t,r,b,_ in header]
    rows,_=vision.reader().text_recognizer(tiles)
    # 标题只用于只读分类，不能据此点启用。底部两个按钮均必须完整匹配。
    if len(rows)!=len(header) or any("".join(word.split())!=box[-1] or score<(.58 if i==0 else .65)
                                    for i,((word,score),box) in enumerate(zip(rows,header))):
        return ()
    # 不定长的角色名使用短、中、长三种裁剪。固定框起点在职业框右侧约 40 像素。
    names=[None]*4
    indexes=[]
    pieces=[]
    for index,(x,y) in enumerate(points):
        if detective(frame,x,y):
            names[index]="侦探"
            continue
        indexes.append(index)
        for h,w in ((17,65),(16,86),(18,120),(18,158)):
            pieces.append(frame[y-h:y+h+1,x+40:x+40+w])
    if pieces:
        values,_=vision.reader().text_recognizer(pieces)
        if len(values)!=len(pieces):
            return ()
        for i,slot in enumerate(indexes):
            names[slot]=recognize_slot(frame,points[slot],values[4*i:4*i+4])
    return tuple(names)


def read_active(ctx, timeout=7):
    """从启用队伍读取四个槽位。重读缺字的槽位，其他槽位的有效结果可以跨帧保留。"""
    from devtools import duel
    deadline=time.monotonic()+timeout
    manual=getattr(getattr(ctx,"battle",None),"names",None)
    if not isinstance(manual,tuple) or len(manual)!=4:
        manual=("",)*4
    stable=[None]*4
    matches=[0]*4
    epoch=getattr(ctx,"focus_epoch",0)
    for _ in range(80):
        ctx.check()
        if time.monotonic()>=deadline:
            break
        frame=duel.sample(ctx)
        seen=inspect(frame) if frame is not None else ()
        if epoch!=getattr(ctx,"focus_epoch",0):
            # 切出期间用户可能更换阵容，回到游戏只能使用新一轮读数。
            epoch=ctx.focus_epoch
            stable=[None]*4
            matches=[0]*4
        if seen:
            # 记住刚读到四列和已启用标志的同一帧，仅供退出搭档页使用。
            ctx._party_read=frame
            for i,name in enumerate(seen):
                if not name:
                    continue
                if stable[i] and stable[i]!=name:
                    # 编队有明确变化时从本帧重新采集所有槽，不能把两队成员拼在一起。
                    stable=[None]*4
                    matches=[0]*4
                    break
            for i,name in enumerate(seen):
                if name:
                    stable[i]=name
                    matches[i]+=1
            if all(n>=2 or manual[i] and not stable[i] for i,n in enumerate(matches)):
                ctx.check()
                return tuple(stable)
        ctx.wait(.05)
    # 手填可以补全未读清的位置。其余槽位返回空，交给上层明确指出所缺位置。
    if any(matches):
        return tuple(name if n>=2 else None for name,n in zip(stable,matches))
    raise RuntimeError("未能确认已启用的四人搭档页，没有切换或保存队伍")


def leave_preview(ctx,name,page,frame):
    """选阶预览后启动配队，先核对同一副本的左右栏，再返回沙漏旁读取阵容。"""
    from devtools import panels,tiers,gear,material_cards
    if (name not in (*material_cards.DESTINATIONS,panels.HERO,*gear.NAMES) or
            page.has("确认","取消","放弃","领取","再来一次","退出历练","挑战中","挑战失败","暂停中")):
        raise RuntimeError("当前页不是本局的选阶预览，未返回")
    # 记录已读到的原关卡与选阶。只给漏字、黑场补帧，不在真的换关、换档后按返回。
    state=None
    epoch=ctx.focus_epoch
    for check in vision.pairs(ctx,initial=frame):
        if check is None or ctx.focus_epoch!=epoch or ctx.frame_epoch!=epoch:
            state=None
            epoch=ctx.focus_epoch
            continue
        fresh=page if check is frame and name not in material_cards.CASES else tiers.entry_page(check,name)
        if fresh is None:
            state=None
            continue
        if fresh.has("确认","取消","放弃","领取","再来一次","退出历练","挑战中","挑战失败","暂停中"):
            raise RuntimeError("副本预览出现其他提示，未发送返回")
        current=tiers.inspect(check,fresh,name)
        if current and state and current!=state:
            raise RuntimeError("选阶页发生变化，未发送返回")
        if current and current==state:
            break
        state=current
    else:
        raise RuntimeError("多次双帧复核仍未读清同一目标副本和档位，不退出当前页面")
    if name in material_cards.CASES:
        ctx.phase="material_enter"
        ctx._tier_read=(check,fresh)
    ctx.key("esc")
    ctx.log("已从"+name+"选阶页返回，未进入战斗")
    if name in material_cards.CASES:
        # 周本直接从列表进选阶，返回后可能是历练列表、城市或菜单，不能按普通沙漏盲走。
        from devtools import field
        page,frame=panels.wait_page(ctx,lambda p:p.world() or p.main_menu() or field.target(p,"agenda_back"),
                                    "周本选阶返回")
        return leave_training(ctx,page) if field.target(page,"agenda_back") else (page,frame)
    return panels.wait_page(ctx,lambda p:p.world(),"回到沙漏附近",region="hourglass")


def leave_agenda(ctx,page,frame):
    """首次打本从待办退回城市或主菜单，返回核实后的页面和同帧图像。城市、选阶等其他起点原样交还。"""
    from devtools import energy,field,panels,repeat
    # 只看原待办标题区域。普通任务栏、主菜单的待办按钮都不能当成已经打开的页签。
    if not page.only(("待办事项",),(65,20,245,65)):
        return page,frame
    page=energy.navigation(page)
    title=energy.agenda_title(page)
    if title=="城中漫游" and field.target(page,"daily_back"):
        # 今日计划以足迹页结束，下一次连刷或试跑从同一页直接退回，不碰漫游任务行。
        field.step(ctx,"daily_back")
        ctx.log("已从城中漫游返回，继续本轮安排")
        return panels.wait_page(ctx,lambda p:p.main_menu() or p.world(),"漫游返回",region="agenda")
    if title=="历练" and field.target(page,"agenda_back"):
        return leave_training(ctx,page)
    # 其余已知待办页签及漫游标题局部缺字复用历练导航。先核实历练标题，再按一次返回。
    repeat.open_training(ctx)
    page,frame=panels.wait_page(ctx,lambda p:field.target(p,"agenda_back"),"核对历练页",region="materials")
    return leave_training(ctx,page)


def leave_training(ctx,page):
    """从未开战的历练列表返回以核对搭档。传入完整初帧文字，返回菜单或城市的页面和图像。"""
    from devtools import field,panels
    first=field.target(page,"agenda_back")
    if not first:
        raise RuntimeError("当前不是历练顶层，未退出或修改编队")
    # 首帧已经核对顶层标题，输入看护会在 Esc 前检查标题与弹窗，不用重复全屏识别。
    ctx.phase="agenda_back"
    ctx.check()
    ctx.key("esc")
    ctx.log("已从历练列表返回，未进入战斗")
    return panels.wait_page(ctx,lambda p:p.main_menu() or p.world(),"历练列表返回",region="agenda")


def open_city(ctx,page,frame):
    """渐进补读搭档快捷键，再核实新帧。成功只按一次，遇到冲突立即停止。"""
    from devtools import panels,field,beacon
    # 选阶返回时组合键文字先亮，Alt 和功能轮盘稍后独立出现。仅在未发任何按键时补读。
    initial=frame
    for frame in vision.samples(ctx,initial=initial):
        if not vision.clear_frame(frame):
            continue
        if frame is not initial:
            try:
                page=panels.scene(frame,gate=False)
            except vision.TimedOverlay:
                continue
        if not page.safe().world():
            continue
        if (page.has("击败所有敌人","确认","取消","放弃","对话","交谈","暂停中",
                                              "进入历练","重新挑战","点击空白","开启宝箱","是否","确定")
                or page.has("领取") and not beacon.prompt(frame,page)):
            break
        anchor=field.target(page,"menu",frame)
        if not anchor:
            continue
        if page.has("开启历练"):
            # 原沙漏的提示发生变化时不再套用空闲城市的快捷键条件，防止把其他交互当成淡入。
            verified=panels._gate_switch(ctx,page,frame,anchor)
        else:
            verified=panels.verify(ctx,frame,anchor,"menu")
        if not verified:
            # 下层已完成整组补读，避免嵌套重试把时限放大。
            break
        ctx.check()
        ctx.key("party")
        return
    raise RuntimeError("城市画面不稳定或有其他交互，未按搭档键")


def prepare(ctx,options):
    """在城市、菜单或搭档页组建本次队伍。返回核对后的队伍并回到原入口，不改变任何成员。"""
    from devtools import panels,field,energy,menu_recovery
    ctx.phase="party"
    # 淡入期间只读补帧，不能因孤立的历练文字就认定已在列表或选阶。
    for frame in vision.samples(ctx):
        if frame is None:
            continue
        seen=inspect(frame)
        if seen:
            break
        try:
            page=panels.scene(frame,gate=False)
            if page.safe().blocking_notice():
                raise RuntimeError("搭档导航前发现其他交互，未操作")
            if all(options.names) or page.world() or page.main_menu():
                break
            if page.has("进入历练"):
                name=getattr(ctx,"party_stage",None)
                if name and any(t.text==name and 65<=t.x<=344 and 20<=t.y<=110 for t in page.labels):
                    break
            elif energy.agenda_title(energy.navigation(page)):
                break
        except vision.TimedOverlay:
            continue
    else:
        raise menu_recovery.Unreadable("配队起点多次重读仍未核实，未操作")
    if not seen:
        if page.has("进入历练") and not all(options.names):
            page,frame=leave_preview(ctx,getattr(ctx,"party_stage",None),page,frame)
        elif not all(options.names):
            page,frame=leave_agenda(ctx,page,frame)
        # 之前返回步骤只允许 Esc。打开搭档必须切回搭档阶段，不能继承上个页面的限制。
        ctx.phase="party"
        if page.has("开启历练"):
            page=panels._gate_shortcuts(page,frame)
        if page.main_menu():
            open_menu(ctx,(page,frame))
        elif page.world() and not page.has("击败所有敌人"):
            open_city(ctx,page,frame)
        elif all(options.names):
            # 从已核实的选阶页或战斗中途启动时，只有用户明确填写全部位置才允许跳过搭档页。
            team=options.resolve((None,)*4)
            ctx.log("沿用手动指定阵容  "+team.describe())
            return team
        else:
            raise RuntimeError("自动配队请从城市、主菜单、历练列表或已启用的搭档页启动。当前页面请手填四个位置")
    seen=read_active(ctx)
    # 先回传实测结果，再处理手动补位和冲突。回执不代表其他位置验证通过。
    callback=getattr(ctx,"on_roster",None)
    if callable(callback):
        callback(seen)
    team=options.resolve(seen)
    ctx.log("搭档  "+team.describe())
    if not team.index("治疗") and team.index("护盾"):
        ctx.log("本队没有治疗，低血量时尝试护盾，不将护盾计作回血")
    # 复用已核对的四个槽位。Esc 仅用于返回，不点击快速编队或启用。
    ctx.phase="party_back"
    try:
        ctx.key("esc")
    finally:
        ctx._party_read=None
        ctx.phase="party"
    panels.wait_page(ctx,lambda p:p.main_menu() or p.world(),"搭档页返回",region="agenda")
    return team
