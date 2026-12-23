"""依次查看八个行装副本地图，报告快速移动状态。没有传送、战斗和领取权限。"""
import cv2

import vision
from devtools import gear,panels,field


class Navigation:
    """对一次地图轮查开放最少的输入。仅能在固定入口和卡片上点击，地图上只能返回。"""

    def __init__(self,source):
        """接收正式控制器，沿用同一窗口的 F9、前台、超时、限次和遮挡检查。"""
        self._source=source
        self.check=source.check
        self.log=source.log
        self.wait=source.wait
        self.phase="gear_survey"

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
        # 文字检测框可能浮动几像素。只允许原入口中心附近，不含右下地图按钮和选阶按钮。
        allowed=False
        if self.phase=="gear_list":
            # 行装入口可能随滚动在 y=582、620 或 646。只接受这三处实测行，不放行下方的手法。
            allowed=abs(x-352)<=14 and min(abs(y-cy) for cy in (582,620,646))<=12
        elif self.phase in ("agenda","training"):
            cx,cy=panels.PANELS[self.phase][1]
            allowed=abs(x-cx)<=14 and abs(y-cy)<=12
        elif self.phase=="gear_catalog":
            allowed=658<=x<=1542 and abs(y-839)<=12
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
    """单独复查同名标题、按钮与中央提示，返回稳定的当前帧。只查路线，不能用于核价。"""
    # 只在原图的标题、按钮和中央提示区连续一致后返回。空白帧会打断计数，不能切到其他关卡。
    before=None
    epoch=ctx.focus_epoch
    regions=((1383,27,1606,103),(1410,893,1840,1024),(646,433,1280,701))
    for frame in vision.pairs(ctx):
        if not vision.clear_frame(frame) or epoch!=ctx.focus_epoch or epoch!=ctx.frame_epoch:
            epoch=ctx.focus_epoch
            before=None
            continue
        page=vision.sections(frame,((1358,20,1768,144),(1328,886,1884,1044),(595,362,1325,732))).safe()
        current=gear.map_state(page,state.name,frame)
        if page.has("对话","点击空白","退出","暂停中") or current and current.ready!=state.ready:
            raise RuntimeError(state.name+"地图出现其他操作或条件变化，未返回")
        if not current or current.ready and not state.button.near(current.button):
            before=None
            continue
        if before is not None and all(cv2.absdiff(before[t:b,l:r],frame[t:b,l:r]).mean()<=14
                                      for l,t,r,b in regions):
            ctx.check()
            if epoch==ctx.focus_epoch and not ctx.focus_pending.is_set():
                return frame
            before=None
            continue
        before=frame
    raise RuntimeError(state.name+"地图多次双帧核对仍未核实原按钮与标题，未返回或传送")


def _back(ctx):
    """只发一次 Esc，等待出现卡片、历练页、探索或菜单。未知地图不再发第二次返回。"""
    from devtools import screen_guard
    ctx.phase="gear_back"
    # 1080p 地图的右侧标题、下方导航键及中央弹窗。复用本帧读数，避免重复全屏识字超过按键有效期。
    for frame in vision.samples(ctx,notify_after=2):
        if frame is None:
            continue
        page=vision.sections(frame,((1358,20,1768,144),(1328,886,1884,1044),(692,421,1234,699))).safe()
        if gear.current_map(page,frame):
            ctx._source._gear_read=(frame,page)
            try:
                ctx.key("esc")
                break
            except screen_guard.NavChanged:
                # 仅在尚未按下时重取画面，一旦 Esc 成功发送就转为等待列表。
                pass
    else:
        raise RuntimeError("当前行装详情未稳定，未发送返回键")
    def returned(page):
        """判断当前页面能否从安全入口重新定位行装列表，不凭底部坐标猜测。"""
        # 卡片淡入前左上标题先出现。此时不能把“已回历练”当成“需要再点行装整顿”。
        # 优先等到同帧卡名与前往成对。返回其他页时，仍只接受核实过的起点或历练页签。
        return bool(gear.cards(page) or page.main_menu() or page.world() or
                    not field.target(page,"agenda_back") and field.target(page,"training"))
    return panels.wait_page(ctx,returned,"行装列表或主菜单",timeout=9,region="gear_cards")


def run(source):
    """读完当前地图后按名称核对八个行装本。逐个写入本次界面日志，终点停在最后一张地图。"""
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
                raise RuntimeError("行装详情不是本次指定的副本，未操作")
            _confirm(ctx,state)
            results[name]=state.ready
            ctx.log(f"行装轮查 {i}/{len(order)} · "+gear.map_text(state))
            if i<len(order):
                page,frame=_back(ctx)
    finally:
        # 中断保留已经证实的结果。未完成的副本不能算作未解锁，也不自动补点。
        remaining=[name for name in order if name not in results]
        if remaining:
            ctx.log("行装轮查中止 · 尚未确认 "+"、".join(remaining))
    unavailable=[name for name,ready in results.items() if not ready]
    detail=" · 仅前往和追踪 "+"、".join(unavailable) if unavailable else ""
    return f"可快速移动 {sum(results.values())}/{len(order)}"+detail+" · 未传送，未进本"
