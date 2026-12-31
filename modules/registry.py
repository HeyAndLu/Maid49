"""功能目录。模块名只用于打开对应的页面，不表示操作请求。"""
from types import MappingProxyType

# 原界面的 weekly 是体力页，周本的页签名为 cases。
PAGES = MappingProxyType({
    "daily_plan": ("今日计划", "today"),
    "daily_rewards": ("免费领取", "today"),
    "energy": ("体力与周常", "weekly"),
    "dungeon": ("历练与战斗", "battle"),
    "repeat": ("连续刷本", "repeat"),
    "weekly": ("重案回顾", "cases"),
    "combat": ("搭档与手法", "team"),
    "coffee": ("咖啡工坊", "coffee"),
    "vine": ("红藤秘弈", "games"),
    "hotel": ("希尔伯特旅馆", "hotel"),
    "tools": ("小工具与设置", "tools"),
    "launcher": ("游戏启动与恢复", "tools"),
    "background": ("桌面分身", "background"),
})

def report_error(error,log):
    """无控制器的启动或界面故障经公共现场只报文字，不借用工作线程、其他桌面或上一轮的图。"""
    from threading import Event
    from time import monotonic
    from types import SimpleNamespace
    try:
        from modules.control import safety
        from modules.recovery import failure_scene,incidents
        note=failure_scene.recorded(error)
        if note and incidents.stopping(error) is None:
            # 编排层和界面可能先后收到同一异常。沿用已写成的脱敏正文，不为每层开启空白任务。
            import sys
            caller=sys._getframe(1)
            origin=failure_scene.location(caller,caller.f_lineno) or "界面或启动入口"
            log(origin+" · 同一异常，详见本机现场 "+note.stamp)
            return True
        # 与 incidents.channel_error 同样使用无截图上下文，分类保留为本机执行异常。
        record=SimpleNamespace(_prefs=safety.load(),_stage="other",_task="other",
                               _start=monotonic(),pending=set())
        incidents.open_run(record)
        try:
            incidents.report(record,"exception",log,Event(),error=error)
        finally:
            incidents.close_run(record)
        return not getattr(record,"_feedback_warning",False)
    except Exception:
        # 配置或诊断目录本身不可用时不给予写入许可，由调用方明确显示未核实。
        return False


def task_error(error):
    """保留已知的主动停页原因。仅对照业务层的固定词，不从错误串提取胜负或付款信息。"""
    from modules.control import desktop,safety
    # 只有调度层的完整保留原因和后缀能说明本局停在哪里。单局通用提示不带胜负或领取证明。
    retained={
        "竞秘仍在结算、待选择或尚未确认返回大厅":"请查看竞秘结算或选择页，尚未确认返回大厅。未继续下一项。",
        "竞秘成功，本次未领取行程奖励，尚未确认返回大厅":"竞秘成功。本次未领取行程奖励，尚未确认返回大厅。未继续下一项。",
        "竞秘失败，本次未领取行程奖励，尚未确认返回大厅":"竞秘失败。本次未领取行程奖励，尚未确认返回大厅。未继续下一项。",
        "竞秘推关本局失败，未领取行程奖励，未返回空闲列表":"竞秘推关本局失败。未领取行程奖励，尚未确认返回空闲列表。未继续推关。",
        "竞秘推关未确认回到可退出的空闲列表":"竞秘推关已暂停，尚未确认回到空闲列表。",
        "竞秘另有进行中的难度":"另一难度仍在进行，已保留原局。",
        "竞秘选关遇到进行中的原局":"竞秘选关发现进行中的原局，已保留进度，未继续或结算。"
    }
    # 直接抛出的收尾异常没有保留后缀。共享菜单错误只能说明交接未确认，不能反推上一局。
    direct={
        "未回到主菜单，未交接":"尚未确认返回主菜单，未继续下一项。",
        "未核实原窗口当前的主菜单，未交接":"尚未核实原窗口的主菜单，未继续下一项。",
        "主菜单复核期间任务、窗口或进度变化，未交接":"主菜单复核期间任务、窗口或进度发生变化，未继续下一项。",
        "竞秘领奖未完整核实本次原票和结清，保留当前页，未重复领取":"竞秘领奖结果待核实，已保留当前页，未重复领取。",
        "竞秘原票已核账，尚未核实回厅，未再次领取":"竞秘原票已核账，尚未确认返回大厅。未再次领取。",
        "旅馆已退出并返回主菜单，当次目标未全部达成":"旅馆已退出并返回主菜单，本次目标未全部达成。"
    }
    try:
        message=str(error)
        if message in desktop.STOP_MESSAGES.values():
            return message
        if isinstance(error,RuntimeError) and not isinstance(error,desktop.Stopped):
            for reason,hint in retained.items():
                if message==reason+"，已保留现场，未继续下一项":
                    return hint
            if message in direct:
                return direct[message]
        return safety.error_text(error)
    except Exception as failure:
        # 自定义异常的文字转换也可能出错，不能因此丢掉任务终态。
        notes=[]
        if not report_error(failure,notes.append):
            notes.append("本机异常记录未能核实。")
        return "任务未完成，错误说明无法读取。"+" ".join(notes)


def coffee_unmet(key,text):
    """命令行、主界面与分身共用原流程的未达标终态，不根据过程日志推断扣费。"""
    if key not in ("coffee","peak","fast") or not isinstance(text,str):
        return False
    from modules.coffee import barista
    return text==barista.UNMET or (key=="coffee" and text.startswith("日常营业 · 新通关 ")
                                      and text.endswith(" · "+barista.UNMET))

def vine_lost(key,text):
    """只接受单局终页的首字段。接手落败有完整回执，但不能向主端或命令行报告过关。"""
    return key=="vine" and isinstance(text,str) and text.partition(" · ")[0]=="竞秘失败"


def open_page(app, module):
    """只切换页面。分身有独立页面，工具和启动恢复在共用页面完成布局后各自定位。"""
    _, key = PAGES[module]
    app.select_page(key)
    if key != "tools" and module!="daily_rewards":
        return
    frame = app.pages[key]
    card = app.module_anchors[module]
    epoch = app._page_epoch

    def locate_section():
        """按当前布局计算滚动比例。窗口仍在排版时最多等十次，每次五十毫秒。"""
        if app.closing or app.current_page != key or app._page_epoch != epoch:
            return
        nonlocal attempts
        height = frame.winfo_reqheight()
        if not card.winfo_ismapped() or height <= 1 or card.winfo_height() <= 1:
            if attempts < 10:
                attempts += 1
                app._schedule("module_anchor", 50, locate_section)
            else:
                app.ui_fault("功能页定位",RuntimeError("目标分组尚未就绪"),"已打开对应页面，请在页内选择分组。")
            return
        app._resize()
        app.canvas.yview_moveto(max(0, card.winfo_y() - 8) / height)

    def first_map(event):
        """仅在目标页第一次显示后排队一次。主窗口隐藏期间不消耗重试次数。"""
        if event.widget == frame:
            frame.unbind("<Map>", binding)
            if app.closing or app._page_epoch != epoch or app.current_page != key:
                return
            app._schedule("module_anchor", 0, locate_section)

    attempts = 0
    if frame.winfo_ismapped():
        app._schedule("module_anchor", 0, locate_section)
    else:
        binding = frame.bind("<Map>", first_map, add="+")
