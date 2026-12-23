"""剧情快进。只依据跳过按钮本身，识别与真正按下分别核验。"""
import threading
import time

import numpy as np

import desktop

# 国服简中 1920×1080 实测，双箭头覆盖 x=1823..1863、y=62..93。
# 这里只取按钮及其少量边距。人物、环境、文本和左侧圆形控件都不在采样区里。
REGION=(1810,56,1876,100)
SIZE=(66,44)
CENTER=(1843,78)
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
    # 容差只覆盖图标边缘的缩放与抗锯齿，不能扩到同一排其他控件。
    sizes=np.array([1.,1.05,1.1,.95,1.15],np.float32)
    offsets=np.array([(x,y,x,y) for y in (0,-1,1) for x in (0,-1,1)])
    center=np.array([1843,77.5]*2)
    points=(marks-center)[None,None,:,:]*sizes[:,None,None,None]+center+offsets[None,:,None,:]
    values=np.rint(points-[1810,56,1810,56]).astype(np.intp).reshape(-1,len(marks),4)
    return (*values.transpose(2,0,1),lengths)


_LIGHT_X,_LIGHT_Y,_GAP_X,_GAP_Y,_LENGTHS=_geometry()


def icon(tile):
    """接收按钮区域的 BGR 像素，返回是否有同一尺寸的双箭头。只比较笔画与紧邻的暗缝。"""
    if tile.shape!=(SIZE[1],SIZE[0],3):
        return False
    # 悬停可能改变色相。取最亮通道并转为有符号数，禁止暗色差下溢后把反向边缘当作亮线。
    light=tile.max(axis=2).astype(np.int16)
    ink=light[_LIGHT_Y,_LIGHT_X]
    gaps=light[_GAP_Y,_GAP_X]
    # 单条线允许光标挡去一部分；缺任一侧箭头或只出现连续亮色矩形，都不发起动作。
    hits=(ink>=160)&(ink-gaps>=48)
    ratios=np.add.reduceat(hits,np.r_[0,_LENGTHS.cumsum()[:-1]],axis=1)/_LENGTHS
    return bool(np.any((ratios.min(axis=1)>=.48)&(hits.mean(axis=1)>=.78)))


def shown(frame):
    """对已有客户区画面只切出跳过控件，返回可见状态。"""
    left,top,right,bottom=REGION
    return icon(frame[top:bottom,left:right])


def visible(ctx):
    """主动等剧情时只截右上角 66×44 小块，不经过整屏读字或教学处理。"""
    return icon(ctx._strip(REGION,SIZE))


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


def _edges(strip):
    """实测按钮高度约 56 像素。上下边都要跨过 2/3 宽度，至少一侧有明显的明暗反差。"""
    # 原边线 y=817、872；以 y=814 为原点各放宽两行，容纳缩放和抗锯齿。
    red=strip[:,::4,2].astype(np.int16)
    for pos in (3,58):
        edge=red[pos-2:pos+3].max(axis=0)
        dark=red[pos-3:pos+4].min(axis=0)
        if ((edge>151)&(edge-dark>46)).sum()<38:
            return False
    return True


def bars(frame):
    """核实两个按钮的框线。只能排除无关画面，不产生点击许可。"""
    return frame is not None and all(_edges(frame[814:876,x:x+229]) for x in (533,1140))


def summary(frame):
    """只有在当前图同时读准标题和两种选择时返回真，不读取对话和正文。"""
    if not bars(frame):
        return False
    import vision
    words=vision.words_at(frame,*LABELS)
    # 实机三个短标题的模型分数约 0.78～0.80。要求逐字相同且每项至少 0.67。
    return len(words)==3 and all(text==want and score>=.67 for (text,score),want in zip(words,WORDS))


def current_summary(ctx,frame):
    """只在三个字框的原始像素逐字节相同且边框还在时，复用本次已读结果。变化就重读。"""
    source=vars(ctx).get("_story_summary")
    if source is None or source.flags.writeable or not bars(frame):
        return False
    if all(np.array_equal(frame[y:b,x:r],source[y:b,x:r]) for x,y,r,b in LABELS):
        return True
    return summary(frame)


def clickable():
    """游戏捕获鼠标时左击可能仅推进当前对白；图标仍照常识别，待指针可以操作界面再按下。"""
    return bool(desktop.gui.GetCursorInfo()[0]&1)


def target(ctx,frame):
    """依据这次的实际按钮类型和同一帧确认唯一落点。"""
    if not enabled(ctx) or vars(ctx).get("_story_frame") is not frame or ctx.phase!=PHASE:
        return None
    point=vars(ctx).get("_story_point")
    if point==CENTER and shown(frame):
        return CENTER
    if point==SKIP and vars(ctx).get("_story_summary") is frame and not frame.flags.writeable:
        return SKIP
    return None


def confirm(ctx,point,*,moving=False):
    """移动前和按下前复读当前图标或梗概，关闭后不继续。移动鼠标不构成停止条件。"""
    if (not enabled(ctx) or point!=vars(ctx).get("_story_point") or ctx.phase!=PHASE
            or not clickable()):
        return False
    valid=visible(ctx) if point==CENTER else (point==SKIP and current_summary(ctx,_pixels(ctx)))
    return valid and enabled(ctx) and (moving or clickable())


def _click_icon(ctx):
    """只为右上双箭头安排两次独立左击。返回实际发出的次数，第二下撤销时保留第一下的结果。"""
    from devtools import screen_guard
    ctx._menu_park=None
    epoch=ctx.focus_epoch
    # 每次都走原控制器的定位、按下前复核、松键登记和释放。首击成功后才开始计算复点时间。
    with ctx._press(desktop.wc.VK_LBUTTON,CENTER):
        first=time.monotonic()
        ctx.wait(ICON_HOLD)
    due=first+DOUBLE_CLICK_INTERVAL
    try:
        # 清除首击的落点和一次性许可。补读当前按钮，弹框、关闭开关、切窗或人工占键都撤销复点。
        ctx._watch.discard()
        # 按普通点击的节拍给界面 12 毫秒响应，计入 75 毫秒总间隔。再通过小块重读判断是否仍可点。
        ctx.wait(.012)
        if (not enabled(ctx) or ctx.focus_epoch!=epoch or not clickable() or ctx._watch.busy()
                or ctx.actions>=ctx.action_limit):
            return 1
        # 只在梗概左右两个按钮同时有边框时让给确认流程，避免背景亮线让第二下误取消。
        if _summary_hint(ctx) and _edges(ctx._strip((533,814,762,876),(229,62))):
            return 1
        # 过期的复点交给下一轮识别，不把旧动作带进下一段；第二下仍走移动前和按下前两次图标复核。
        if ctx.focus_epoch!=epoch or not enabled(ctx) or time.monotonic()>=due+DOUBLE_CLICK_INTERVAL:
            return 1
        with ctx._press(desktop.wc.VK_LBUTTON,CENTER,repeat_at=due):
            gap=(time.monotonic()-first)*1000
            ctx.wait(ICON_HOLD)
        ctx.wait(.012)
        ctx.log(f"已点跳过两次 · 间隔 {gap:.1f} 毫秒")
        return 2
    except screen_guard.NavChanged:
        # 第二下的图标消失或鼠标移开时，首击已经发出，不能在下一帧立即重放整组。
        return 1


def press(ctx,frame,point=CENTER):
    """双箭头按 75 毫秒节拍连点，梗概里的确认只按一次。返回是否至少发出过一次点击。"""
    from devtools import screen_guard
    if not enabled(ctx) or ctx._frame is not frame or point not in (CENTER,SKIP):
        return False
    original=ctx.phase
    ctx.phase=PHASE
    ctx._story_frame=frame
    ctx._story_point=point
    try:
        if point==CENTER:
            if _click_icon(ctx)==1:
                ctx.log("已点跳过一次 · 未补点")
        else:
            ctx.click(*SKIP)
            ctx.log("已确认跳过剧情")
        return True
    except screen_guard.NavChanged:
        return False
    finally:
        ctx._story_frame=ctx._story_point=None
        ctx.phase=original
        ctx._watch.discard()


def _pixels(ctx):
    """过场黑帧只使本次图标失效。会话、焦点、F9 及其他采集故障仍沿原路径报告。"""
    import vision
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


def _summary_hint(ctx):
    """整屏比较前，只读右按钮上下两条金边和附近阴影，排除场景中的亮色区域。"""
    strip=ctx._strip((1140,814,1369,876),(229,62))
    return _edges(strip)


class Skip:
    """每次任务各自保存一次请求的阶段。坐标和识别结果不能跨帧续用。"""

    def __init__(self):
        """两个按钮各算各的冷却。只有确实看到梗概离开，才允许下一段再次确认。"""
        self.retry_icon=0.
        self.icon_misses=0
        self.probe=0.
        self.wait_until=0.
        self.told=False
        self.in_prompt=False
        self.sent=False
        self.absent=0
        self.recheck=0.

    def _prompt(self,ctx,frame,now):
        """先读按钮边线，命中才核对三个短标题；已确认的同一页只观察，绝不补按。"""
        hint=bars(frame) if frame is not None else _summary_hint(ctx)
        if not hint:
            if self.in_prompt:
                self.absent+=1
                # 动画淡出或单帧漏读只增加观察次数。连续三次明确未见按钮才能结束本页。
                if self.absent<3:
                    return True
                self.in_prompt=self.sent=False
                self.retry_icon=0.
                self.wait_until=now+.15
            return False
        if self.in_prompt and self.sent and now<self.recheck:
            return True
        fresh=frame if frame is not None else _get_frame(ctx)
        if fresh is None:
            return now<self.wait_until or self.in_prompt
        # 先核金边和标题，再读两个选项。不把背景中的一条亮线当作梗概，也不把识别中的空读当成退出。
        if not summary(fresh):
            if self.in_prompt:
                # 单独右侧有金边不能证明旧页仍在。只要原来的双按钮都在就保留防重。
                self.absent=0 if bars(fresh) else self.absent+1
                if self.absent>=3:
                    self.in_prompt=self.sent=False
                    self.retry_icon=0.
            return self.in_prompt or now<self.wait_until
        self.in_prompt=True
        self.absent=0
        if self.sent:
            self.recheck=now+.42
            return True
        if clickable() and not ctx._watch.busy():
            # 缓存只跟随这个不可写原帧。移动前与真正按下前还各有独立新帧复核。
            ctx._story_summary=fresh
            try:
                self.sent=press(ctx,fresh,SKIP)
            finally:
                ctx._story_summary=None
            if self.sent:
                self.recheck=self.wait_until=time.monotonic()+.36
        return True

    def tick(self,ctx,frame=None):
        """已有任务直接复用原图，独立工具先取小块。返回是否仍有剧情要处理。"""
        from devtools import screen_guard
        if not enabled(ctx) or ctx._committing or ctx.phase in screen_guard.PAID:
            return False
        now=time.monotonic()
        seen=shown(frame) if frame is not None else visible(ctx)
        # 弹框出现就可以确认，不继承右上角按钮的重试间隔。无剧情时只低频扫一次按钮金边。
        pending=self.in_prompt or now<self.wait_until
        if pending or not seen and now>=self.probe:
            self.probe=now+.65
            if self._prompt(ctx,frame,now):
                return True
        if not seen:
            if now<self.wait_until:
                return True
            self.told=False
            self.retry_icon=0.
            self.icon_misses=0
            return False
        if now<self.retry_icon or ctx._watch.busy():
            return True
        if not clickable():
            # 锁鼠状态的左键可能选中第一句对白。等玩家轻动鼠标后直接点，不要求停下。
            if not self.told:
                ctx.log("已看到跳过，轻动鼠标即可")
                self.told=True
            return True
        fresh=frame if frame is not None else _get_frame(ctx)
        sent=ctx.delivered
        if fresh is not None and shown(fresh) and press(ctx,fresh,CENTER):
            # 按钮连续可见才允许在一秒后重新尝试。若出现梗概，下一帧就核对右侧选项。
            self.wait_until=time.monotonic()+1.
            self.retry_icon=self.wait_until
            self.icon_misses=0
            self.told=False
        elif ctx.delivered==sent and enabled(ctx):
            # 尚未按下时给短闪的图标一次立即复查，随后按秒退避。只影响再找图标，不改变双击和梗概节拍。
            self.icon_misses=min(self.icon_misses+1,5)
            self.retry_icon=time.monotonic()+self.icon_misses-1
            self.wait_until=self.retry_icon+.25
        return True


def handle(ctx,frame):
    """任务内使用同一执行器，处理剧情后再交回全新帧。受本轮时限、动作数和 F9 统一约束。"""
    if (not vars(ctx).get("story_allowed") or not enabled(ctx) or ctx.phase==PHASE
            or vars(ctx).get("vine_focus") is not None or not (shown(frame) or bars(frame))):
        return frame
    state=vars(ctx).get("_story_state")
    if state is None:
        state=ctx._story_state=Skip()
    while enabled(ctx):
        ctx.check()
        if not state.tick(ctx,frame):
            break
        # 首次直接使用现成的任务画面。等待只读小块，不持键，不重复整屏扫描。
        frame=None
        ctx.wait(.055)
    return ctx._fresh_frame()


def watch(stop,log,*,expected_game=None,fight=None):
    """独立入口。只跟随玩家当前的唯一游戏前台，开关关闭、F9 或原进程退出时释放看护。"""
    from devtools import safety,session_guard
    flag=stop._maid49_story
    hot=session_guard.Emergency(stop)
    hot.start()
    try:
        with desktop.exclusive():
            prefs=safety.load()
            prefs.require(False)
            game=expected_game
            ctx=None
            state=Skip()
            identity=None
            found=False
            # 首次打开时预载已有的本地识别器。梗概弹出时无需临时加载模型。
            import vision
            vision.reader()
            log("小工具已就绪 · 切回游戏即可，F9 停止")
            while (flag.is_set() or fight is not None and fight.flag.is_set()) and not stop.is_set():
                # 等待期间不激活游戏。原进程关闭后不自动接管其他窗口，F9 在检测间隔内仍即时生效。
                if game is None:
                    try:
                        game=desktop.locate()
                    except RuntimeError:
                        stop.wait(.62)
                        continue
                if not desktop.gui.IsWindow(game.hwnd):
                    log("原游戏已退出")
                    return
                if desktop.gui.GetForegroundWindow()!=game.hwnd or desktop.gui.IsIconic(game.hwnd):
                    if ctx is not None:
                        ctx._watch.pause_focus()
                        ctx=None
                    stop.wait(.14)
                    continue
                if ctx is None:
                    try:
                        current=desktop.locate(expected_game=game)
                        current.verify(False)
                    except RuntimeError:
                        stop.wait(.32)
                        continue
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
                    except desktop.FocusChange:
                        ctx=None
                        stop.wait(.15)
                        continue
                    # 同一 PID 和句柄也可能被重用，始终比对首次核实的进程创建时刻和文件身份。
                    if identity is None:
                        identity=guard.seal.identity
                    elif guard.seal.identity!=identity:
                        raise RuntimeError("原游戏进程或客户端有变化，请重新开启小工具")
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
                    # 独立开关可跨多个片段。按段重建上下文，单段动作与系统看护上限照常执行。
                    if time.monotonic()>ctx.end-10 or ctx.actions>=ctx.action_limit-4:
                        guard.pause_focus()
                        ctx=None
                    stop.wait(.016 if playing else .035 if handled else .085)
                except (desktop.FocusChange,desktop.Obscured):
                    # 暂停只失效旧图。由玩家切回游戏，不能用这里的权限切换用户窗口。
                    guard.pause_focus()
                    ctx=None
                    stop.wait(.14)
    finally:
        hot.close()
