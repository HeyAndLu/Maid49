"""游戏启动与异常恢复。"""
from modules.recovery import clicks
from modules.session.lifecycle import exit_cleanup
from modules.session.preflight import startup_window


class LauncherPage:
    """游戏启动与异常恢复。沿用主窗口的任务状态与回调。"""

    def _launch_notice(self):
        """主动新任务才可核对前台残留。长期唤醒、接手和分身不会触发这项处置。"""
        if self.waiting is not None:
            return "沿用长期计划的游戏窗口与启动设置。"
        note="游戏未开时通过官方启动器打开。"
        if self.desk.lease is None and not self.desk.background:
            note+="原游戏连续两分钟无主窗、无活动，核实为残留后最多强制结束一次再启动，未保存的进度可能丢失。"
        return note

    def _focus_notice(self,settings):
        """说明原游戏的切回方式，分身始终允许直接操作。"""
        if self.desk.lease is None and not self.desk.background:
            return "会自动切回游戏。" if settings.focus_game else "请在 20 秒内切回游戏。"
        entry=("会在分身内切回原游戏。" if settings.focus_game else
               "请在 20 秒内从分身任务栏切回原游戏。")
        if settings.vine_focus:
            entry+="红藤失焦暂停时，可点分身工具栏「切回游戏」。"
        return entry

    def _window_mode_pending(self,pending):
        """偏好尚未同步时只暂锁两个共享开关，读取后按当前任务占用恢复。"""
        self._window_loading=pending
        state="disabled" if pending or self._form_locked() else "normal"
        for item in self._window_inputs:
            if pending:
                item.configure(text=self._window_titles[item]+"  ·  正在核对")
            if str(item.cget("state"))!=state:
                item.configure(state=state)

    def _window_mode_focused(self,event):
        """本端重新获得焦点时合并读请求，切页已安排补读就不再排第二次。"""
        if (event.widget is not self.root or self.offline or self.current_page!="tools"
                or self.closing or self._window_loading):
            return
        self._window_mode_pending(True)
        self._schedule("window_mode",None,self._refresh_window_mode)

    def _refresh_window_mode(self):
        """只读两端共享的开关，采用完成时的任务状态，不访问游戏配置。"""
        if self.offline or self.current_page!="tools" or self.closing:
            return
        for item,variable,read,warning in (
                (self._window_inputs[0],self.fixed_1080,startup_window.preference,"无法读取 1080p 启动偏好，请核对本机记录。"),
                (self._window_inputs[1],self.clean_on_exit,exit_cleanup.preference,"无法读取退出清理偏好，请核对本机记录。")):
            title=self._window_titles[item]
            try:
                value=read()
            except Exception as error:
                clicks.channel_failed(error,self.log)
                value=False
                title+="  ·  已存状态未核实"
                self.log(warning,True)
            if variable.get()!=value:
                variable.set(value)
            item.configure(text=title)
        self._window_mode_pending(False)

    def _save_exit_cleanup(self):
        """勾选只授权今后看见原窗口后处理的残留，不扫描或结束从未见过的旧进程。"""
        if self.offline:
            self.clean_on_exit.set(False)
            return
        try:
            enabled=exit_cleanup.save_preference(self.clean_on_exit.get())
        except Exception as error:
            clicks.channel_failed(error,self.log)
            self._refresh_window_mode()
            self.log("退出清理选项未能保存，请在任务空闲后核对。",True)
            return
        clean=self._window_inputs[1]
        clean.configure(text=self._window_titles[clean])
        if enabled:
            self.exit_monitor.dismissed=None
            self.detect()
        else:
            self.exit_monitor.cancel()
        self.log("游戏退出后将核对无窗口、无活动的原游戏残留。按 F9 可取消。" if enabled else
                 "已关闭退出后自动清理，启动前和长期计划原有的两分钟选项不变。")

    def _save_window_mode(self):
        """点击时只保存选择。当前游戏继续运行，下一次新启动才会写显示配置。"""
        if self.offline:
            self.fixed_1080.set(False)
            return
        try:
            enabled=startup_window.save_preference(self.fixed_1080.get())
        except Exception as error:
            clicks.channel_failed(error,self.log)
            self._refresh_window_mode()
            self.log("未能确认 1080p 启动偏好，请在任务空闲后重新核对。",True)
            return
        fixed=self._window_inputs[0]
        fixed.configure(text=self._window_titles[fixed])
        self.log("下次由阿芙启动游戏时使用 1920×1080 窗口，前台和分身共用。" if enabled else
                 "已关闭固定 1080p，后续启动沿用游戏保存的显示设置。")

    def _launcher_panel(self, page):
        """复用设置页，返回启动与恢复卡片的外框供定位。"""
        card = self._card(page, "启动与异常恢复")
        fixed=self._toggle(card,self.fixed_1080,"固定以 1080p 启动")
        fixed.configure(command=self._save_window_mode)
        fixed.pack(fill="x")
        self._note(card,"前台和分身共用。新启动时写入 1920×1080 窗口，关闭开关后沿用游戏保存的设置。")
        clean=self._toggle(card,self.clean_on_exit,"游戏退出后清理残留")
        self._window_inputs=(fixed,clean)
        self._window_titles={item:item.cget("text") for item in self._window_inputs}
        self._window_loading=False
        clean.configure(command=self._save_exit_cleanup)
        clean.pack(fill="x")
        self._note(card,"手动退出和阿芙关窗均生效。原窗销毁并持续无活动后，可能强制结束残留，未保存的进度可能丢失。")
        self._toggle(card, self.focus_game, "启动或失焦时自动切回游戏（普通牌局可单独选择）").pack(fill="x")
        self._toggle(card, self.recover, "仅断线 80 时尝试回城一次").pack(fill="x")
        self._note(card,"本机任务按 F9 停止。分身任务请先切到分身窗口再按 F9，或直接点「停止分身」。")
        row = self._row(card)
        self._btn(row, "最近 20 条异常", self.show_errors).pack(side="left")
        self._btn(row, "战败复苏", lambda: self.begin_check("revive")).pack(side="right")
        self._note(card,"反馈 QQ 群  809778002")
        return card.master
