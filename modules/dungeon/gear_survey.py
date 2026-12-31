"""依次查看八个行装副本地图，报告快速移动状态。没有传送、战斗和领取权限。"""
from modules.dungeon import click_result, reading, locating
from modules.recovery import incidents, retrying

from modules.control.vision import position, vision
from modules.dungeon import gear
from modules.session.navigation import panels, field


class Navigation:
    """对一次地图轮查开放最少的输入。仅能在固定入口和卡片上点击，地图上只能返回。"""

    def __init__(self,source):
        """接收正式控制器，沿用同一窗口的 F9、前台、超时和遮挡检查。"""
        self._source=source
        self.check=source.check
        self.log=source.log
        self.wait=source.wait
        self.phase="gear_survey"

    @property
    def game(self):
        """公共只读重试只用来核对原窗口身份，无传送或消费入口。"""
        return self._source.game

    @property
    def end(self):
        """沿用原任务截止时间，轮查不得另开等待额度。"""
        return self._source.end

    @property
    def task_id(self):
        """入口识别需要分辨轮查，不继承正式任务的传送或重打权限。"""
        return self._source.task_id

    @property
    def focus_epoch(self):
        """读取本次实际前台代次，不缓存切窗前的结果。"""
        return self._source.focus_epoch

    @property
    def frame_epoch(self):
        """读取最近一帧的前台代次。"""
        return self._source.frame_epoch

    @property
    def focus_pending(self):
        """沿用控制器切窗通知，只核对状态。"""
        return self._source.focus_pending

    @property
    def delivered(self):
        """用实际发送数区分未按下与已经打开地图的操作。"""
        return self._source.delivered

    @property
    def phase(self):
        """返回当前步骤，供限制输入和排错使用。"""
        return self._source.phase

    @phase.setter
    def phase(self,value):
        """将当前步骤同步给控制器，以便中止时指出停在哪一页。"""
        self._source.phase=value

    @property
    def _frame(self):
        """双帧复核只比较源控制器最新画面的身份，不能缓存或替换它。"""
        return self._source._frame

    def can_reuse(self,frame):
        """只转交原窗采集的有效性，轮查代理不继承新的输入操作。"""
        return self._source.can_reuse(frame)

    def same_read_scope(self,game,epoch):
        """地图轮查只转交原控制器的同窗证明，重读时不保留旧点。"""
        return self._source.same_read_scope(game,epoch)

    def same_window_after_shift(self,game,epoch):
        """回读仍要求原控制器的新帧和已验证的平移，不产生轮查以外的操作许可。"""
        return self._source.same_window_after_shift(game,epoch)

    def _fresh_frame(self,*,observe_only):
        """供同一地图的只读补帧使用，不给轮查增加教学处理或额外输入。"""
        if observe_only is not True:
            raise RuntimeError("行装地图复查只接受观察请求")
        self.check()
        frame=self._source._fresh_frame(observe_only=True)
        if frame.shape!=(1080,1920,3):
            raise RuntimeError("行装轮查需要 1920×1080 的游戏画面")
        return frame

    def frame(self):
        """沿用控制器的原始帧，不主动聚焦或切换窗口。轮查仅按 1080p 实测布局处理。"""
        self.check()
        frame=self._source.frame()
        if frame.shape!=(1080,1920,3):
            raise RuntimeError("行装轮查需要 1920×1080 的游戏画面")
        return frame

    def click(self,x,y):
        """只放行对应步骤的待办、历练、行装栏目和已核价卡片。坐标来自国服 1080p 实测。"""
        # 代理只接收当前面板已经证实的动作及原点。可滚动的名称靠栏位确认，不能靠三个固定纵坐标。
        nav=vars(self).get("_local_nav")
        aligned=bool(nav and nav[0] is self._frame and nav[1]==self.phase and nav[2]==(x,y)
                     and self.focus_epoch==self.frame_epoch and not self.focus_pending.is_set())
        allowed=False
        if self.phase=="gear_list" and aligned:
            page=gear.list_page(self._frame)
            found=field.target(page,"gear_list",self._frame)
            allowed=bool(found and position.inside(x,y,(269,283,458,817)) and locating.contains(found,(x,y)))
        elif self.phase in ("agenda","training") and aligned:
            # 与签发和临按共用同一帧的菜单两排或历练页签。只转发实测字框覆盖的原点。
            allowed=locating.contains(panels.match(self._frame,self.phase),(x,y))
        elif self.phase=="gear_catalog":
            card=vars(self).get("_gear_card")
            seen=vars(self).get("_gear_read")
            allowed=bool(isinstance(card,gear.Card) and card.name in gear.NAMES and seen
                         and seen[0] is self._frame and self.focus_epoch==self.frame_epoch
                         and (x,y)==(card.x,card.y) and position.inside(x,y,gear.CARD_BOX)
                         and not self.focus_pending.is_set())
        if not allowed:
            raise RuntimeError("轮查只允许打开待办、历练和行装卡片，未点击")
        self.check()
        # 代理只转发本次允许的入口读数。原控制器据此复用同一帧，避免在点击前退回全图重读。
        source=self._source
        old_nav=vars(source).get("_local_nav")
        old_cards=vars(source).get("_gear_read")
        old_card=vars(source).get("_gear_card")
        try:
            source._local_nav=vars(self).get("_local_nav")
            source._gear_read=vars(self).get("_gear_read")
            source._gear_card=vars(self).get("_gear_card")
            source.click(x,y)
        finally:
            source._local_nav=old_nav
            source._gear_read=old_cards
            source._gear_card=old_card
        # 每次打开地图后立即撤销卡片权限，直到按名称确认已返回列表。
        if self.phase=="gear_catalog":
            self.phase="gear_detail"

    def key(self,name,seconds=.055):
        """仅允许在探索界面打开菜单，或从确认过的行装详情短按一次返回。"""
        # 城区入口经 gear._menu 核对后阶段为 menu，地图核对后才是 gear_back。
        if name!="esc" or self.phase not in ("menu","gear_back") or not .03<=seconds<=.1:
            raise RuntimeError("行装轮查只允许从城市打开菜单或从地图返回")
        self.check()
        self._source.key(name,seconds)
        self.phase="gear_wait"

    def slide_gear(self,direction):
        """仅在卡片已识别时向左或向右滚动，不操作地图缩放。"""
        if self.phase!="gear_catalog" or type(direction) is not int or direction not in (-1,1):
            raise RuntimeError("尚未确认行装列表，没有翻页")
        self.check()
        self._source.slide_gear(direction)


def _confirm(ctx,state):
    """核实同名详情和开通状态。只将本图交给紧接着的 _back，临按仍由控制器独立采样。"""
    # 单张地图由原控制器导航，八图轮查由代理导航。两者都只读当前原图上的地图页。
    observed=vars(ctx).get("_gear_read") or vars(ctx._source).get("_gear_read")
    initial=observed[0] if observed and observed[0] is ctx._frame else None
    def probe(frame):
        if not vision.clear_frame(frame):
            return None
        page=observed[1] if frame is initial else gear.map_page(frame)
        current=gear.current_map(page,frame)
        if (page.blocking_notice() or page.has("对话","点击空白","退出","暂停中")
                or current and (current.name!=state.name or current.ready!=state.ready)):
            incidents.signal(ctx._source,"wrong_view",frame=frame)
            raise RuntimeError(state.name+"地图出现其他操作或条件变化，未返回")
        return (frame,page,current) if current is not None else None

    checked=reading.confirmed(ctx,probe,initial=initial)
    if checked:
        ctx._survey_map=(*checked,ctx.game,ctx.focus_epoch,ctx.delivered)
        return checked[0]
    incidents.signal(ctx._source,"wrong_view")
    raise RuntimeError(state.name+"地图仍未核实同名标题和开通状态，未返回或传送")


def _back(ctx,expected=None):
    """只发一次 Esc，等待出现卡片、历练页、探索或菜单。未知地图不再发第二次返回。"""
    from modules.control import screen_guard
    ctx.phase="gear_back"
    # 1080p 地图的右侧标题、下方导航键及中央弹窗。复用本帧读数，避免重复全屏识字超过按键有效期。
    source=ctx._source
    game,epoch,delivered=source.game,source.focus_epoch,source.delivered
    checked=vars(ctx).pop("_survey_map",None)
    misses=0
    while True:
        source.check()
        if (source.phase!="gear_back" or source.delivered!=delivered or not source.same_read_scope(game,epoch)):
            incidents.signal(source,"motion",frame=source._frame)
            raise retrying.FrameChanged("行装轮查返回步骤或原窗口变化，未发送返回")
        reuse=(not misses and checked and checked[0] is source._frame and checked[3] is source.game
               and checked[4:]==(source.focus_epoch,source.delivered) and source.frame_epoch==source.focus_epoch)
        frame=checked[0] if reuse else retrying.observe(ctx)
        current=None
        reported=False
        try:
            if frame is not None:
                page=checked[1] if reuse else gear.map_page(frame)
                if page.blocking_notice() or page.has("对话","退出","点击空白","暂停中","确认","取消","是否"):
                    incidents.signal(source,"wrong_view",frame=frame)
                    raise RuntimeError("行装地图出现其他操作，未返回")
                current=checked[2] if reuse else gear.current_map(page,frame)
        except vision.TimedOverlay as error:
            incidents.signal(source,"read",frame=frame,error=error)
            reported=True
        if current:
            if expected and (current.name!=expected.name or current.ready!=expected.ready):
                incidents.signal(ctx._source,"wrong_view",frame=frame)
                raise RuntimeError("行装地图与本次核实的目标不同，未返回")
            ctx._source._gear_read=(frame,page)
            sent=ctx.delivered
            try:
                ctx.key("esc")
                break
            except screen_guard.NavChanged as error:
                incidents.signal(source,"motion",frame=getattr(error,"frame",None),error=error)
                reported=True
                if ctx.delivered!=sent:
                    # Esc 已送达时只核对离图结果。
                    break
        misses+=1
        # 遮挡和按键撤销已在原处留证。只有普通漏读需要由重试入口首次报告。
        if not retrying.wait_retry(source,misses,frame=frame,report=not reported):
            incidents.signal(source,"wrong_view")
            raise RuntimeError("当前行装详情未稳定，未发送返回键")
    def returned(page):
        """判断当前页面能否从安全入口重新定位行装列表，不凭底部坐标猜测。"""
        # 卡片淡入前左上标题先出现。此时不能把“已回历练”当成“需要再点行装整顿”。
        # 优先等到同帧卡名与前往成对。返回其他页时，仍只接受核实过的起点或历练页签。
        if gear.cards(page) or page.main_menu() or page.world():
            return True
        if field.target(page,"agenda_back"):
            # 仅有左上历练标题时，再用同一帧的完整分类列和卡片核实返回。
            return bool(ctx._frame is not None and ctx.frame_epoch==ctx.focus_epoch
                        and gear.cards(gear.list_page(ctx._frame)))
        return bool(field.target(page,"training") or (ctx._frame is not None and ctx.frame_epoch==ctx.focus_epoch
                    and field.target(page,"training",ctx._frame)))
    with click_result.outcome(ctx) as outcome:
        result=panels.wait_page(ctx,returned,"行装列表或主菜单",region="gear_cards")
        outcome.confirm(result[1])
        return result


def run(source):
    """读完当前地图后按名称核对八个行装本。逐个写入本次界面日志，最后一张地图也核实退层。"""
    ctx=Navigation(source)
    page,frame=panels.start(ctx)
    initial=gear.current_map(page,frame)
    order=gear.NAMES
    if initial:
        # 刚看过某个本时，先用它的当前地图，余下的从最左向右查，避免重复访问。
        order=(initial.name,*(name for name in order if name!=initial.name))
    results={}
    try:
        for i,name in enumerate(order,1):
            ctx.check()
            if i==1 and initial:
                state=initial
            else:
                ctx.phase="gear_survey"
                if not gear.cards(page):
                    gear._menu(ctx,page,frame,preview=True)
                ctx.phase="gear_catalog"
                state,_=gear.open_map(ctx,name)
            if not state or state.name!=name:
                incidents.signal(source,"wrong_view",frame=source._frame)
                raise RuntimeError("行装详情不是本次指定的副本，未操作")
            _confirm(ctx,state)
            results[name]=state.ready
            ctx.log(f"行装轮查 {i}/{len(order)} · "+gear.map_text(state))
            page,frame=_back(ctx,state)
    finally:
        # 中断保留已经证实的结果。未完成的副本不能算作未解锁，也不自动补点。
        remaining=[name for name in order if name not in results]
        if remaining:
            ctx.log("行装轮查中止 · 尚未确认 "+"、".join(remaining))
    unavailable=[name for name,ready in results.items() if not ready]
    detail=" · 仅前往和追踪 "+"、".join(unavailable) if unavailable else ""
    return f"可快速移动 {sum(results.values())}/{len(order)}"+detail+" · 未传送，未进本"
