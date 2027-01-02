"""体力与行程页面。"""
from contextlib import closing
from dataclasses import replace
import sqlite3
import time
from ui import desk_theme as theme
from ui.widgets import label, set_text, fit_wrap, INK, TEAL, DIM, PAPER
from modules.management.daily_plan import daily_plan as dp
from modules.management.resources import energy_clock as ec
from modules.management.energy import travel_clock
from modules.recovery import retrying


SOFT="#f6f9fc"
GOLD="#b57a25"
_REFRESH="energy_local_read"


def _record_busy(error):
    """仅 SQLite 忙、锁定及 Windows 共享冲突可再读。损坏、权限和账号错误不重试。"""
    if isinstance(error,sqlite3.Error):
        code=getattr(error,"sqlite_errorcode",None)
        if code is not None:
            return (code&255) in (sqlite3.SQLITE_BUSY,sqlite3.SQLITE_LOCKED)
        return isinstance(error,sqlite3.OperationalError) and str(error) in (
            "database is locked","database table is locked","database is busy")
    return isinstance(error,OSError) and getattr(error,"winerror",None) in (32,33)


class EnergyEditorPage:
    """管理体力与行程读数，并同步首页显示。"""

    def _weekly(self,page):
        """只展示首页同一账号的读数和本周进度。刷新记录只读本机，不触发游戏同步。"""
        ui=self.owner
        card=ui._card(page,"体力与行程记录")
        row=ui._row(card)
        ui._btn(row," 刷新记录",self.read_local,symbol="refresh").pack(side="right")
        self.history=fit_wrap(label(row,"自动识别",10,theme.SLATE,True))
        self.history.pack(side="left",fill="x",expand=True)
        self.reading=ui._note(card,"",INK)
        self.remaining_box=ui._row(card)
        self.remaining_box.pack_forget()
        ui._btn(self.remaining_box,"载入今日余项",self.load_remaining).pack(side="right")
        self.remaining_text=fit_wrap(label(self.remaining_box,"",9,TEAL,True))
        self.remaining_text.pack(side="left",fill="x",expand=True)
        # 两行分别说明估算和同步，避免中文整段换行把“1 点”拆开，也避免误以为后台会主动读屏。
        ui._note(card,"体力每 6 分钟恢复 1 点，行程每 24 分钟恢复 1 点。\n"
                 "这里只刷新本机记录。要核对游戏中的数值，请回到今日计划更新体力或行程。")
        card=ui._card(page,"侦探行令  ·  本周纪事")
        self.weekly_rows={}
        for enabled,title in ((True,"随日常推进"),(False,"需自行完成")):
            label(card,title,10,TEAL if enabled else DIM,True).pack(fill="x",pady=(7,4))
            for name,xp,follow in dp.WEEKLY:
                if follow!=enabled:
                    continue
                row=ui._row(card)
                row.configure(bg=SOFT if len(self.weekly_rows)%2==0 else PAPER,padx=8,pady=4)
                label(row,f"{xp} 经验",9,DIM,width=10).pack(side="right")
                counter=label(row,"",9,theme.SLATE,True)
                counter.pack(side="right",padx=10)
                fit_wrap(label(row,name,10,INK)).pack(side="left",fill="x",expand=True)
                self.weekly_rows[name]=counter
        ui._note(card,"仅统计本机助手核实过的登录日、房产领取和精力扣减。周一 04:00 换周，账号实际进度以游戏为准。")
        ui._btn(card,"回到今日计划  ›",lambda:ui.select_page("today")).pack(anchor="w",pady=(4,0))

    def paint_readings(self,event=None):
        """窗口布局只更新事件所属轨道。实读变化时复用图元，仅提交尺寸或读数有变的轨道。"""
        if self.owner.current_page!="today":
            self._tracks_dirty=True
            return
        activity=self.last_activity
        columns=(self._track_columns[event.widget],) if event is not None else range(len(self.tracks))
        for column in columns:
            track=self.tracks[column]
            width=event.width if event is not None else track.winfo_width()
            if width<=6:
                continue  # 首次映射前只有一个像素，真正有空间后 Configure 会再绘制。
            if column==3:
                # 五档足迹分别显示已领、可领和未达。开档不能根据分数猜测已领。
                colors=tuple(GOLD if activity and level in activity.opened else
                             TEAL if activity and level in activity.ready else theme.TRACK
                             for level in (20,40,60,80,100))
                state=width,colors
            else:
                # 活跃可超过 100，数字如实显示，轨道只填到第五档。
                value,limit,color=((self.display_amount,ec.MAX_ENERGY,TEAL),
                                   (self.travel_amount,travel_clock.CAPACITY,theme.JADE),
                                   (activity.score if activity else None,100,"#c5803f"))[column]
                state=width,value
            if self._track_state.get(column)==state:
                continue
            if column not in self._track_items:
                self._track_items[column]=tuple(
                    track.create_line(3,3,3,3,width=5,capstyle="round",fill=theme.TRACK)
                    for _ in range(5 if column==3 else 2))
            items=self._track_items[column]
            if column==3:
                for i,(line,fill) in enumerate(zip(items,colors)):
                    start=round(i*width/5)+3
                    track.coords(line,start,3,max(start,round((i+1)*width/5)-6),3)
                    track.itemconfigure(line,fill=fill)
            else:
                end=3+round(min(1,(value or 0)/limit)*(width-6))
                track.coords(items[0],3,3,width-3,3)
                track.coords(items[1],3,3,max(4,end),3)
                track.itemconfigure(items[1],fill=color,state="normal" if value else "hidden")
            self._track_state[column]=state
        if event is None:
            self._tracks_dirty=False

    def clear_activity(self,*,redraw=True):
        """切换账号或换日时清掉过期的分数、步骤和旧完成提示，不覆盖仍在执行的任务状态。"""
        self.activity(None,redraw=redraw)
        ui=self.owner
        if not ui.busy or ui.active!="daily_plan":
            self.progress(0)
        if not ui.busy and getattr(ui,"active",None)=="daily_plan":
            ui.status.configure(text="请重新核对本账号今日进度",fg=DIM)

    def activity(self,state,*,day=None,redraw=True):
        """按原读数所属的游戏日显示五档。跨日到达的旧消息不能成为今日成绩。"""
        today=ec.day(int(time.time()))
        if day is None and state is not None and not self.owner.desk.background:
            day=getattr(getattr(self.owner,"stop",None),"_maid49_day",None)
        if day is not None and day!=today:
            state=None
        self.last_activity=state
        self.activity_day=(day or today) if state is not None else None
        set_text(self.score,f"{state.score}/100" if state is not None else "— / 100")
        set_text(self.checks,f"{len(state.opened)}/5" if state is not None else "— / 5")
        set_text(self.score_hint,"待核对" if state is None else "已达标" if state.score>=100 else f"还差 {100-state.score} 分")
        set_text(self.checks_hint,"待核对" if state is None else "已领完" if len(state.opened)==5 else
                 f"可领 {len(state.ready)} 档" if state.ready else "暂无可领")
        if redraw:
            self.paint_readings()

    def _cancel_local_read(self):
        """新消息和切号都撤掉旧定时器，不接受上一个账号迟到的显示结果。"""
        self._local_notice=None
        token=self.owner.timers.pop(_REFRESH,None)
        if token is not None:
            self.owner.root.after_cancel(token)

    def read_local(self,preferred=None,live=None):
        """按本轮实读的完整账号键 preferred 刷新；live 为同次体力读数。普通刷新不改变账号归属。"""
        if preferred is None and live is None and self.live_key is None and not self.allow_cached and not self.switch_account:
            # 未核号时没有可用的历史目标。切页只更新临时读数，不再读遍各账号后丢弃。
            self.update_time()
            if self.owner.current_page=="weekly":
                self.history_info()
            return
        self._cancel_local_read()
        # 只有任务回传且与当前方式相符的记录键可成为本次归属。缓存只用于显示。
        if preferred is not None:
            self.allow_cached=False
            try:
                ec.verify_slot(self.profile.get(),preferred)
            except ValueError:
                # 非自动键不能进入界面，也不能让异常打断接收急停和任务结束消息的主线程。
                self.sync(None)
                return
            if self.profile.get() not in ec.TRACKED:
                self.sync(None)
                return
            if self.switch_account and self.switch_account.owner!=preferred:
                # 在其他功能实读了不同角色时撤下旧目标，避免把一个号的读数放到另一个号名下。
                self.switch_account=None
                if self.scope.get()=="指定账号":
                    self.scope.set("当前账号")
                self.account_line.pack_forget()
                self.stabilizers.set("0")
            self.live_key=preferred
            if self.expected is not None and self.expected!=preferred:
                # 换号只释放编辑中的旧余项，旧号存档原样保留，不能变成新号的普通付费方案。
                self.plans.leave_remainder()
        # 先结清旧日的界面状态，避免恰好 04:00 到达的第一条新回执被清掉。
        if self.local_day!=ec.day(int(time.time())):
            self.update_time()
        self._read_records(preferred,live,0)

    def _read_records(self,preferred,live,attempt):
        """同一份只读快照全部成功后才显示。定时重读不重放账号绑定、草稿处理或任务消息。"""
        profile=self.profile.get()
        target=self.switch_account.owner if self.switch_account else self.live_key
        self.hotel_record=None
        recent,today,remainders,cases,travels=[],{},{},{},{}
        display=live
        try:
            try:
                ec.book_path(profile).stat()
            except FileNotFoundError:
                pass  # 新用户还没有账本，按无历史显示，不创建文件。
            else:
                now=int(time.time())
                with (closing(ec.Book(readonly=True,profile=profile,nowait=True)) as book,
                      book.dashboard_snapshot(now,with_display=True,target=target) as snapshot):
                    rows,daily,remaining,cached=snapshot
                    if self.allow_cached and target is None:
                        # 仅恢复显示，不设置 live_key。缓存没有载入余项或执行任务的权限。
                        target,display=cached
                        if target is None and display is None:
                            matches=[k for k,_,_ in rows if ec.owner_mode(k)==profile]
                            if len(matches)==1:
                                target=matches[0]
                    recent=[row for row in rows if row[0]==target and ec.owner_mode(row[0])==profile]
                    today={target:daily[target]} if target in daily else {}
                    remainders={target:remaining[target]} if target in remaining else {}
                    # 周次和行程也只查同一个自动号，不给其他号的历史记录提供选择或执行入口。
                    cases={k:row for k,_,_ in recent if (row:=book.last_case(k,now))}
                    travels=travel_clock.snapshot(book,(k for k,_,_ in recent))
                    if target and profile==ec.AUTO:
                        from modules.weekly import weekly_plan
                        points=weekly_plan.hotel_week(target,now,book=book)
                        if points is not None:
                            self.hotel_record=(target,now,points)
        except (ValueError,TypeError,OverflowError,OSError,sqlite3.Error,RuntimeError) as error:
            # 连接已关闭。只保留实读，不把部分结果、缓存键或异常原文带入重试和日志。
            self.recent,self.today,self.remainders,self.cases,self.travels=[],{},{},{},{}
            self.fill_accounts(preferred,live)
            busy=_record_busy(error)
            if not attempt or not busy:
                code=getattr(error,"sqlite_errorcode",None) or getattr(error,"winerror",None)
                self.owner.log(f"本地记录读取失败（{type(error).__name__}，代码 {code or '无'}），未写入。",
                               problem=True,local_only=True)
            if busy and self._schedule_read(profile,preferred,live,attempt+1):
                self._local_notice="本地记录正忙，正在重新读取"
            else:
                self._local_notice="本地记录仍在占用，请稍后刷新" if busy else "本地记录不可读，原文件已保留"
                if busy and attempt:
                    self.owner.log(f"本地记录重读 {attempt} 次后仍在占用，未写入。",problem=True,local_only=True)
            self.reading.configure(text=self._local_notice)
            return
        self._local_notice=None
        self.recent,self.today,self.remainders,self.cases,self.travels=recent,today,remainders,cases,travels
        self.fill_accounts(preferred,display)
        if attempt:
            self.owner.log(f"本地记录第 {attempt} 次重读成功，已刷新显示。",local_only=True)

    def _schedule_read(self,profile,preferred,live,number):
        """借主窗口消息定时器在锁外重开只读连接。设置、任务、日期或归属变更即弃用。"""
        delay=retrying.retry_delay(number)
        ui=self.owner
        stop=getattr(ui,"stop",None)
        saved=getattr(getattr(ui,"privacy",None),"saved",None)
        origin=self.live_key,self.allow_cached,self.local_day
        if (delay is None or ui.closing or ui.offline or saved is None or (stop and stop.is_set())
                or profile not in ec.TRACKED or ec.mode(saved)!=profile):
            return False
        # 分身消息的签名和临时标记已在 Host._balance 核过。只校验原连接仍有效，不重放消息。
        host=ui.desk.host if ui.desk.background else None
        bus=host.bus if host else None
        command=host.command if host else None
        activity=self.last_activity

        def reread():
            if (ui.closing or ui.offline or ui.privacy.saved is not saved or profile!=self.profile.get()
                    or (self.live_key,self.allow_cached,ec.day(int(time.time())))!=origin
                    or self.last_activity is not activity or (ui.desk.host if ui.desk.background else None) is not host
                    or host and (not host.synced or host.leaving or host.bus is not bus or host.command is not command)
                    or getattr(ui,"stop",None) is not stop or (stop and stop.is_set())):
                self._local_notice=None
                if not ui.closing:
                    self.history_clock()
                    ui.log("本地记录刷新条件已变化，已取消旧的补读。",local_only=True)
                return
            ui.log(f"本地记录第 {number} 次重读，计划间隔 {delay} 秒。",local_only=True)
            self._read_records(preferred,live,number)

        ui._schedule(_REFRESH,delay*1000,reread)
        return True

    def fill_accounts(self,preferred=None,live=None):
        """用任务实读 preferred、live 或唯一的本机记录刷新显示。缓存不代表本次已经核号。"""
        key=preferred or (self.switch_account.owner if self.switch_account else self.live_key)
        if not key and self.allow_cached and len(self.recent)==1:
            key=self.recent[0][0]
        reading=next((r for owner,r,_ in self.recent if owner==key),None)
        # 同一条记录在本次进程里保留“实读/按回执扣减”来源，旧库重开只称“记录”。
        original=live if live is not None else self.current if key==self.current_key else None
        # 未核号的实读也能在切换页面时留在当前卡片，不能因此恢复之前的已核号档案。
        # 实时回传属于当前账号时优先展示，历史状态不影响本次余额。
        plan=self.remainders.get(key)
        def display(value):
            # 只在本机提示同日余项的预计恢复时间，不能把草稿带回执行器或修改本次实读。
            if value and plan and not value.pending and not value.need and ec.day(value.stamp)==self.local_day:
                return replace(value,need=plan.next_target,reserve=value.reserve or plan.reserve)
            return value
        reading,original=display(reading),display(original)
        if original and (reading==replace(original,by_receipt=None)
                         or reading is None and (live is not None or key is None)):
            reading=original
        self.show_energy(key,reading)
        self.plans.follow()

    def sync(self,key,*,reading=None,meter=None,progress=None,day=None):
        """分身已核对的原日和账号一起生效。有归属时从同号账本取整组成绩，拒绝过期消息。"""
        if day is None and (meter is not None or progress is not None) and not self.owner.desk.background:
            day=getattr(getattr(self.owner,"stop",None),"_maid49_day",None)
        if day is not None and day!=ec.day(int(time.time())):
            self.sync(None)
            return
        if key:
            if self.owner.current_page=="accounts" and self.owner.active=="rotation":
                self.owner.rotation_panel.readings(key,reading,meter)
            self.read_local(key,reading)
            return
        # 读号失败后仅展示无归属实读，不能因切页或刷新把上个号的记录带回来。
        self._cancel_local_read()
        self.allow_cached=False
        self.live_key=None
        self.hotel_record=None
        self.show_energy(None,reading)
        self.plans.follow()
        if meter is not None:
            self.activity(meter,day=day)
        if progress is not None and (day is None or day==ec.day(int(time.time()))):
            self.usage.configure(text=f"本次漫游任务 {progress}/150 · 未记录账号")

    def show_energy(self,key,reading):
        """整组切换账号数据，允许只有活跃或只有余额。推算绝不回写实读。"""
        changed=key!=self.current_key or key is None
        if changed and self.last_activity:
            self.clear_activity(redraw=False)
        reset=changed or reading!=self.current
        self.current=reading
        self.current_key=key
        if self.owner.current_page=="today":
            self._hotel_options()
        elif self.owner.current_page=="hotel":
            self.owner._hotel_change()
        if self.owner.current_page=="cases":
            self.paint_case()
        # 读数来源和本轮登录状态分开显示。历史值只用来给玩家看倒计时。
        if key:
            source=self.profile.get()+(" · 本次记录" if key==self.live_key else " · 上次记录")
            if self.switch_account and key==self.switch_account.owner and key!=self.live_key:
                source="所选账号 · 本机记录" if reading else "所选账号 · 待读取"
        elif self.profile.get()==ec.SINGLE:
            source="本机单号 · 不读 UID"
        elif reading:
            source="未核号 · 仅供参考"
        else:
            source="运行时自动识别" if self.allow_cached else "待核实账号"
        set_text(self.user,source)
        set_text(self.history,source)
        if self.owner.current_page=="weekly":
            self.history_info()
        status=self.today.get(key)
        source_day=ec.day(status.stamp) if status else None
        self.current_status=status if source_day==ec.day(int(time.time())) else None
        self.activity(self.current_status.meter if self.current_status else None,day=source_day,redraw=False)
        set_text(self.usage,self.current_status.usage() if self.current_status else
                 "今日助手消耗 —    ·    漫游任务 —/150")
        self.update_time(reset=reset,redraw=True)

    def update_time(self,*,reset=False,redraw=False):
        """只更新本机时间推算，绝不修改实际余额、访问游戏或在到点时自动开局。"""
        now=int(time.time())
        self.displayed_second=now
        current_day=ec.day(now)
        if self.last_activity and self.activity_day!=current_day:
            self.clear_activity()
        if self.expected and self.source_day!=current_day and self.unlocked():
            # 只释放昨天载入的临时行。已保存的常用草稿、精力读数和领取凭据全部保留。
            self.plans.leave_remainder()
            self.plans.follow()
            self.alert("已换游戏日，昨天的余项已过期。")
        if self.local_day!=current_day:
            # 换日时保留精力时间基准，清空旧活跃、消耗与余项。周一同步清除上一周统计。
            new_week=current_day.isocalendar()[:2]!=self.local_day.isocalendar()[:2]
            self.local_day=current_day
            if self.stabilizers.get()!="0":
                self.stabilizers.set("0")
            self.remainders={}
            self.today={}
            self.current_status=None
            self.usage.configure(text="今日助手消耗 —    ·    漫游任务 —/150")
            if new_week:
                self.hotel_record=None
                self._hotel_options()
                self.owner._hotel_change()
                self.recent=[(key,r,(0,0,0)) for key,r,_ in self.recent]
                self.cases={}
                if self.owner.current_page=="cases":
                    self.paint_case()
            if self.owner.current_page=="weekly":
                self.history_info()
        reading=self.current
        amount,left=reading.projection(now) if reading else (None,None)
        travel,uncertain=self.travels.get(self.current_key,(None,False))
        value,seconds=travel.projection(now) if travel and not uncertain else (None,None)
        redraw=redraw or value!=self.travel_amount
        self.travel_amount=value
        if redraw:
            set_text(self.travel,"待校准" if uncertain else f"{value}/300" if value is not None else "— / 300")
        # 两种计时周期和起点彼此独立。余额不明确时隐藏倒计时，绝不推算消费。
        for item,current,delay,step in ((self.next_energy,amount,left,6),(self.next_travel,value,seconds,24)):
            set_text(item,f"每 {step} 分钟" if current is None else
                     f"+1 约 {delay//60:02d}:{delay%60:02d}" if delay is not None else "预计已满")
        if reset or amount!=self.display_amount:
            # 用户手改过试算框时保留输入。其余时候余额和进度条按同一秒的估算一起刷新。
            follow=reset or self.example.get()==str(self.display_amount)
            self.display_amount=amount
            set_text(self.energy,f"{amount}/240" if amount is not None else
                     "待刷新" if reading and reading.pending else "— / 240")
            if follow:
                sample=str(amount) if amount is not None else "180"
                if self.example.get()!=sample:
                    self.example.set(sample)
            if self.rows:
                self._queue_preview()
            redraw=True
        if not redraw:
            return
        self.paint_readings()
        info=[]
        if amount is not None and amount<ec.MAX_ENERGY:
            info.append("体力约 "+ec._date(reading.window(ec.MAX_ENERGY)[1])+" 满")
        if value is not None and seconds is not None:
            info.append("行程约 "+ec._date(travel.full_at())+" 满")
        if amount is None or value is None:
            missing="体力和行程" if amount is None and value is None else "体力" if amount is None else "行程"
            if uncertain and amount is not None:
                # 营业到账只能确认本次扣点，不能据旧的恢复起点报出当前行程。
                info.append("营业后点「更新行程」校准恢复时间")
            else:
                info.append(f"请在上方更新{missing}")
        set_text(self.eta,"   ·   ".join(info) if info else "体力和行程预计已满")
