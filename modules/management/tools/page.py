"""小工具与设置。"""
from modules.management.orchestration import tasks


class ToolsPage:
    """小工具与设置。沿用主窗口的任务状态与回调。"""

    def _tools(self, page):
        """保留两个独立工具和启动设置。分身卡片已在主窗单独挂载。"""
        from modules.management.tools import tool_panel
        # 小工具有两张卡片，使用首张的外框定位，不另加嵌套层或修改焦点。
        first = len(page.pack_slaves())
        self.tools = tool_panel.Panel(self, page)
        self.module_anchors["tools"] = page.pack_slaves()[first]
        self.module_anchors["launcher"] = self._launcher_panel(page)

    def show_errors(self):
        """只向当前面板展示异常摘要，历史记录和读取故障均不作为分身实时消息。"""
        try:
            self.log("\n".join(tasks.recovery.history()),local_only=True)
        except tasks.desktop.Stopped:
            raise
        except Exception as error:
            self.ui_fault("最近异常",error,"异常记录无法读取，请检查本机日志路径和文件大小")
