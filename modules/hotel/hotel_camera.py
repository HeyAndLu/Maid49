"""在公共控制器上加旅馆动作，禁止直接发送系统输入。"""
import time
from modules.control import desktop
from modules.control import screen_guard
from modules.hotel.hotel_session import insist
from modules.hotel import hotel_vision as vision
from modules.control.vision import position
# 国服当前窗口中，连续看到同一远端门牌的两段水平转向分别估算 60 度约 11900 和 12900 计数。
# 转镜取较保守的 12000，避免跳过相邻视野。只表示相对输入量，不宣称游戏实际角度恒定。
SWEEP=12000
# 六段同向实发计数约为一周。只供无目标寻路计程，不改变单次转镜看护上限。
FULL_SWEEP=6*SWEEP

class HotelController(desktop.Controller):
    """共用主程序控制权、焦点、释放和输入登记，仅在本次旅馆任务内启用扩展。"""

    @property
    def hotel_action(self):
        """临按许可只留在原控制器。"""
        return vars(self).get('hotel_action')

    @hotel_action.setter
    def hotel_action(self,value):
        vars(self)['hotel_action']=value
        self.hotel_action_epoch=self.focus_epoch
        self.hotel_action_game=self.game if value is not None else None

    def hotel_window_ok(self):
        """平移允许重新定位，账号、进程、窗口或分身发生替换则撤权。"""
        from modules.control import session_guard
        owner=getattr(self,'_menu_owner',None)
        return bool(getattr(self,'hotel_bound',None)==(owner,self.game.pid,self.game.hwnd,id(session_guard.desk))
                    and owner and self.cycle_owner==owner and self._menu_window==(self.game.pid,self.game.hwnd)
                    and self.task_id=='hotel' and self.game.size==(1920,1080) and self.writable
                    and not self.stop.is_set() and not self.focus_pending.is_set()
                    and not getattr(self,'_menu_denied',False) and not getattr(self,'_menu_preserved',False))

    def _pixels(self):
        """临按看护也从这里取图。失败时只保留真正参与判定的原图，采集失败不用上次的图。"""
        bound=getattr(self,'hotel_bound',None)
        if bound:
            self.hotel_judgment_frame=None
        capture=super()._pixels
        # 转镜结束后一次直读暗场曾直接中断。所有静止观察共用重取；
        # 转镜、按键和点击的临按取图必须尽快撤权，不能在持键中等待。
        try:
            if bound and not self.hotel_action and not self._committing and not self._watch.held.active:
                from modules.recovery.retrying import readable_capture
                frame=readable_capture(self,capture)
            else:
                frame=capture()
        except Exception:
            if bound:
                self.hotel_last_frame=None
            raise
        if bound and bound==self.hotel_bound:
            self.hotel_judgment_frame=frame
        return frame

    def diagnostic_frame(self,*,for_click=False):
        """普通点击在定位时就登记业务帧。临按检查和持键观察不替换原帧。"""
        if not getattr(self,'hotel_bound',None):
            return super().diagnostic_frame()
        self.check()
        epoch=self.focus_epoch
        changed=getattr(self,'hotel_read_epoch',epoch)!=epoch
        if getattr(self,'hotel_read_epoch',None)!=epoch:
            from modules.hotel.hotel_pointer import reset_controls
            reset_controls()
            vision.reset()
            self._forget_position()
            self.hotel_read_epoch=epoch
        # 使用同一原窗控制器的只取图路径。临时观察器不跟随原窗平移，还会把首错留在另一控制器。
        game=self.game
        # 公共确认需要同一实际回读帧，不论原窗有没有平移。只读取，不插入其他输入，
        # 不把临按看护或持键观察图转成交互凭据。
        previous=vars(self).get('_last_click')
        awaiting=bool(previous and previous.task==self.task_id and previous.sent_at and not previous.finished
                      and previous.before+1==self.delivered and self.same_read_scope(previous.game,previous.epoch))
        if (for_click or changed or awaiting) and not self.hotel_action and not self._watch.held.active:
            frame=self._fresh_frame(observe_only=True)
        else:
            frame=self._pixels()
        if self.focus_epoch!=epoch and self.same_read_scope(game,epoch):
            # 不沿用旧动作和旧报价。仅无托管动作时在新位置重新取得本次观察帧。
            if self.hotel_action or self._watch.held.active:
                raise screen_guard.NavChanged('同窗平移，原动作已撤销')
            from modules.hotel.hotel_pointer import reset_controls
            reset_controls()
            vision.reset()
            self._forget_position()
            self.hotel_read_epoch=epoch=self.focus_epoch
            frame=self._fresh_frame(observe_only=True)
        if getattr(self,'hotel_bound',None):
            self.check()
            if self.focus_epoch!=epoch or self.focus_pending.is_set():
                raise screen_guard.NavChanged('定位变化，重新识别旅馆')
            frame.setflags(write=False)
            self.hotel_last_frame=frame
            # _pixels 已在原控制器登记首错观察和点击回读。
        return frame

    def _forget_position(self):
        """旧位置的目标、价签和转向全部失效，保留已发凭据和本房已完成服务。"""
        self.hotel_judgment_frame=self.hotel_navigation=self.hotel_choice=self.hotel_offer_marks=self.hotel_last_frame=None
        self.hotel_last_track=self.hotel_stationary=self.hotel_blockage=self.hotel_survey=None
        self.hotel_glass_ready=self.hotel_glass_step=self.hotel_destination=None

    def hotel_pan(self,delta,*,reached=None):
        """按约六十度上限找标。每段通过公共 turn 和原输入看护，遇门或切页立即收回剩余量。"""
        from modules.hotel.hotel_actions import Action
        a=self.hotel_action
        insist(isinstance(a,Action) and a.name=='door_view' and a.point is None and a.code==-1
               and a.phase==self.phase and self.hotel_window_ok() and self.journal.active and not self.journal.pending
               and not self._watch.held.active and type(delta) is int and 0<abs(delta)<=SWEEP,'未核实原房转镜')
        epoch=self.focus_epoch
        start=time.monotonic()
        sent=0
        # 只在实发整段扫墙时合并小鼠标步进。每 1500 计数仍用新帧看房间与门牌，方向微调不加速。
        self.hotel_full_sweep=a if abs(delta)==SWEEP else None
        try:
            while abs(sent)<abs(delta):
                self.check()
                if epoch!=self.focus_epoch or not self.hotel_window_ok() or self.hotel_action is not a:
                    break
                # 公共 turn 每段上限 1600。平分原来的 3000 分组以便被新标提前打断。
                part=max(-1500,min(1500,delta-sent))
                self.hotel_sent=False
                self._fresh_frame()
                self.hotel_turn_at=time.monotonic()
                if not a.check(self._frame):
                    break
                # 确认方向只在受控分段之间执行。已见目标是正常收镜，不能进临按失败重试。
                # 真正移动前仍由原动作独立复核房号、任务、锁鼠与焦点。
                if reached is not None and reached(self._frame) and sent:
                    return sent,'已见目标，回读'
                before=self.camera_segments
                # 与实际发出的分段共用同一算法。中途收镜时只累计真实送达部分。
                steps,_=desktop.Controller._look_plan(self,part,0)
                try:
                    self.turn(part)
                finally:
                    done=self.camera_segments-before
                    insist(0<=done<=steps,'转镜分段计数异常，重新确认视角')
                    sent+=round(part*done/steps)
                if done!=steps:
                    break
                if time.monotonic()-start>3.2:
                    break
                self.wait(.025)
        except screen_guard.SeekChanged as error:
            from modules.hotel.hotel_session import report
            from modules.recovery import clicks,failure_scene,incidents,run_trace
            # 同一分段中途见标，公共看护已先落原图和时间线。仅复用本轮同一异常的
            # 成功回执。无回执、存在待核或松手异常仍按原路径报告，不能把转过一段当作到达。
            note=failure_scene.recorded(error)
            def unsafe():
                return (self._committing or self._watch.held.active or self._watch.held.channel_failed
                        or self._watch.release_error is not None)
            if (note and note.code=='motion' and note.run is getattr(getattr(self,'run_record',None),'_scene_run',None)
                    and not unsafe() and not self.journal.pending and not self.journal.broken
                    and not clicks.delivery_unknown(self) and not incidents.pending_failure(self,error)):
                run_trace.event(self,'流程',{'类型':'转镜收回','序号':note.number,
                                '检查结果':f'转镜沿用首报 {note.number} · 已发 {sent} · 取消余量 {delta-sent}'})
            else:
                report(self,error,code='wrong_view' if sent else 'motion')
            self.check()
            if unsafe():
                raise
            return sent,'指引变化'
        finally:
            self.hotel_turn_at=0.
            self.hotel_full_sweep=None
        return sent,'转角完成' if sent==delta else '重读当前画面'

    def scroll_at(self,x,y,ticks):
        """仅在确认货架或搭档预览、所属控件与当前验权点一致时调用公共受控滚轮。"""
        if not self.phase.startswith(('hotel_view_','hotel_shelf_')):
            return super().scroll_at(x,y,ticks)
        from modules.hotel.hotel_actions import panel_ticks
        action=self.hotel_action
        insist(self.hotel_window_ok() and action and action.point==(x,y) and action.code==-1
               and self.journal.pending==action.name and type(ticks) is int
               and ticks==panel_ticks(self,action.name,1 if ticks>0 else -1)
               and position.near(x,y,520,535),'滚轮坐标与本次面板不一致')
        return super().scroll_at(x,y,ticks)
