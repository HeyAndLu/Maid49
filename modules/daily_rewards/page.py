"""免费日常由今日计划统一配置。"""
from tkinter import messagebox
from modules.management.orchestration import tasks


class DailyRewardsPage:
    """保存自动领取的玩家偏好。"""

    def save_monthly_choice(self):
        """保存玩家这次的明确选择。异常时保持未勾选，不能把未写入的选择提示为已保存。"""
        if self.offline:
            self.auto_monthly.set(False)
            return
        try:
            enabled=tasks.monthly.save_preference(self.auto_monthly.get())
        except (OSError,ValueError,RuntimeError) as error:
            self.auto_monthly.set(False)
            self.ui_fault("月卡偏好",error,"未确认月卡设置已保存，本次不代领。")
            messagebox.showwarning("未能保存月卡设置",
                                   "本次已关闭自动领取。重开后请重新核对开关，并检查记录目录和其他运行中的助手。",
                                   parent=self.root)
            return
        self.log("月卡自动领取已"+("开启" if enabled else "关闭")+"，下次启动沿用。")
