"""桌面分身。"""



class BackgroundPage:
    """桌面分身。沿用主窗口的任务状态与回调。"""

    def _background_panel(self, page):
        """在独立页面只建一份分身面板。自动登录、查看器和右栏共用原控制器。"""
        from modules.background import desk_ui
        first = len(page.pack_slaves())
        self.desk = desk_ui.Panel(self, page)
        return page.pack_slaves()[first]

    def _mount_desk(self, rail):
        """只挂载当前桌面角色对应的运行栏。"""
        if self.desk.host:
            self.desk.host.mount(rail)
        elif self.desk.executor:
            self.desk.mount_local(rail)
