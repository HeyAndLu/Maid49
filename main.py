"""49号女仆入口。命令行不开放精力领取，竞秘定额行程与免费日常须分别显式指定。"""
import sys
import os
from pathlib import Path

# 与 Launcher.cs 一致。手动失败已提示本人，投递失败交主端提示。两者都保留非零状态。
EXIT_DESK_NOTICE=79
# 只决定启动失败的提示去向。不能据此接单，后续必须经启动器、桌面与本次管道各自验证。
_AUTOMATIC_DESK=bool(len(sys.argv)==1 and os.environ.get("MAID49_LAUNCHER_PID")
                     and os.environ.get("MAID49_DESK_DELIVERY"))

# 支持从快捷方式以隔离模式启动，只显式添加脚本自身目录。
sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main():
    """解析命令行并返回本次任务的退出状态。没有参数时打开图形界面。"""
    import argparse
    import threading
    # OpenCV 在导入桌面模块时就会载入。先说明系统组件缺项，避免玩家只看到通用退出码。
    from modules.management.orchestration import runtime_check
    if not runtime_check.ready(notify=not _AUTOMATIC_DESK):
        return EXIT_DESK_NOTICE if _AUTOMATIC_DESK else runtime_check.EXIT_MISSING
    from modules.control import desktop
    from modules.management.orchestration import tasks
    from modules.control import safety

    parser = argparse.ArgumentParser(description="49号女仆 · 白银之城",allow_abbrev=False)
    from modules import registry
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--module", choices=tuple(registry.PAGES), help="只打开对应功能页，不启动任务")
    mode.add_argument("--list", action="store_true", help="显示任务名称与起始界面")
    mode.add_argument("--status", action="store_true", help="只读检查游戏窗口")
    mode.add_argument("--diagnostics",action="store_true",help="仅输出脱敏诊断统计，不连接游戏")
    mode.add_argument("--history",action="store_true",help="只读查看最近运行与异常记录，不连接游戏")
    # 任务名采用白名单，不向命令行暴露精力领取、连刷或任意键鼠。没有 --run 不可以携带操作设置。
    mode.add_argument("--run",choices=("hero","books","gear","gear_map","gear_survey","gear_preview","hero_preview","book_preview","party","seek","reward_reach","revive",
                                     "energy_read","case_preview","daily","mail","chores",*tasks.city.PATHS,*tasks.city.PREVIEWS,
                                     "sequence","vine","vine_preview","vine_reward","coffee_preview","peak_preview","coffee","fast","peak"),
                      help="执行单项任务。energy_read 更新精力和漫游进度，正式任务和更新沿用本机月卡偏好，预览和红藤首局教学不领。F9 停止，可用 --focus-game 切回")
    parser.add_argument("--skip-monthly",action="store_true",help="本轮不领取已生效月卡，遇到领取页停下，不自动续费")
    parser.add_argument("--steps",nargs="+",choices=tasks.sequence.ORDER,
                        help="仅用于 sequence，先打所选单场，再处理免费领取，单场后会离开未领取的奖励点")
    parser.add_argument("--claim-free",action="store_true",help="同意领取所选日常的免费奖励，不含副本奖励或活动消费")
    parser.add_argument("--footprints",action="store_true",help="仅配合漫游和 --claim-free，追加领取左侧亮灯的免费足迹档位")
    activity=parser.add_mutually_exclusive_group()
    activity.add_argument("--resume",action="store_true",help="只接手局内进度，禁止发起新局")
    activity.add_argument("--start-activity",action="store_true",help="导航并开局。咖啡按本次指定的单局价格或推关上限领取奖励，随后核对到账，行程不足不补充")
    # 单局明确标价，推关明确整趟上限。两者互斥且不允许混入免费任务或预览。
    coffee=parser.add_mutually_exclusive_group()
    coffee.add_argument("--coffee-cost",type=int,metavar="行程",help="单次开局，须与画面核实的报价相同")
    coffee.add_argument("--coffee-budget",type=int,metavar="总上限",
                        help=f"日常营业逐关推进，1 至 {tasks.coffee.MAX_BUDGET} 点，只打未得星关卡")
    parser.add_argument("--chapter",type=int,choices=range(1,len(tasks.vine.vine_ui.CHAPTERS)),help="红藤大厅的角色编号，省略时沿用当前")
    parser.add_argument("--room",choices=tasks.vine.ROOM_CHOICES,help="当前角色的最高已解锁、自动推关或包厢 I 至 VIII")
    parser.add_argument("--tutorial-clues",action="store_true",help="仅红藤首局教学，允许使用最多 22 则当局临时线索")
    parser.add_argument("--build",action="store_true",help="红藤普通局新开、续局和接手均可用本局线索选购、刷新货架，也可核价出售旧知情者再换入新卡")
    parser.add_argument("--build-for",choices=tasks.direction.OPTIONS,help="配合 --build 选构筑方向，默认自动择优")
    parser.add_argument("--itinerary",type=int,choices=tuple(tasks.receipts.VINE_TOPICS),
                        help="只限 vine 或 vine_reward。仅在胜局报价与所选空闲行程完全相同时领取一次")
    parser.add_argument("--level",type=int,choices=range(1,8),help="选择日常营业 1 至 7 关，省略时选择首个未通关")
    parser.add_argument("--tier",type=int,choices=range(7),help="选择 1 至 6 阶，0 为最高已解锁，默认最高已解锁")
    parser.add_argument("--gear",metavar="副本或套装",help="行装整顿副本名或套装名，省略时为狼王的狩猎")
    # 保留 hero 和 hero_preview 的命令名，未指定时仍挑战英雄的道路。
    parser.add_argument("--method",choices=tasks.material_cards.METHODS,
                        help="手法积累单场、hero_preview 选阶或含 hero 的联动。默认英雄的道路")
    parser.add_argument("--case",choices=tasks.material_cards.CASES,help="只配合 case_preview 核对周本选阶与剩余次数")
    parser.add_argument("--material",choices=tasks.material_cards.NAMES,
                        help="仅用于材料单场、联动中的 books 或 book_preview 选阶。默认实战锻炼")
    parser.add_argument("--mode",choices=("quick","team"),help="quick 简化，team 配队，单场默认简化")
    parser.add_argument("--party",nargs=4,metavar="角色",help="手动指定四个位置，自动位填 -")
    parser.add_argument("--roles",nargs=4,metavar="职责",help="可手填辅助、破盾、主C，默认位填 -")
    parser.add_argument("--threshold",type=int,choices=range(20,66),metavar="百分比",help="配队模式紧急保护比例，默认 35")
    parser.add_argument("--focus-game",action="store_true",help="请求原游戏前台。红藤须另加 --vine-focus 才允许失焦续局。F9 停止")
    parser.add_argument("--vine-focus",action="store_true",help="不领行程的普通红藤局失焦暂停，手动切回后复核续打。加 --focus-game 可自动切回")
    parser.add_argument("--recover",action="store_true",help="仅断线 80 尝试回城一次，核实同一自动账号才续跑免费日常。发起领取后禁用。闪退或更新请手动处理")
    parser.add_argument("--no-seek",action="store_true",help="单场结束不自动走向奖励点")
    flags = parser.parse_args()
    if flags.module is not None and sys.argv[1:] not in (
            ["--module",flags.module], ["--module="+flags.module]):
        parser.error("--module 只打开一个功能页，不能同时传入操作参数")
    try:
        options=execution_settings(flags,parser,tasks)
        # 原生入口只会启动图形界面。先确认父进程，命令行直启没有此绑定标记。
        from modules.control import session_guard
        session_guard.bind_launcher()
        if flags.list:
            for key, task in (tasks.AVAILABLE_TASKS|tasks.CHECKS).items():
                print(key, task.name, task.entry, sep="\t")
        elif flags.run:
            # 行程预算只对本次明确授权的竞秘任务有效，预览和队列均不可继承。
            plan=tasks.sequence.ordered(tasks.queue(flags.steps)) if flags.run=="sequence" else flags.itinerary
            if flags.run=="sequence":
                selected={"hero":options.method_stage,"books":options.material_stage,"gear":options.gear_stage}
                print("本次按顺序执行  "+" → ".join(selected.get(k,tasks.task(k).name) for k in plan))
            if tasks.monthly.enabled(flags.run,options,plan):
                print(tasks.monthly.NOTICE)
            # --run 与主页共用贯穿预检、战斗、回程的急停。只读查询和主页不经此分支。
            stop=threading.Event()
            watch=session_guard.Emergency(stop)
            try:
                try:
                    watch.start()
                except RuntimeError as error:
                    if watch.pressed:
                        raise desktop.Stopped(desktop.STOP_MESSAGES["f9"]) from error
                    raise
                result=tasks.execute(flags.run,stop,print,settings=options,plan=plan,recover=flags.recover)
            finally:
                # 注销时还会排空最后的按键。看护或松键告警须优先于普通的主动停止。
                watch.close()
            if watch.pressed:
                raise desktop.Stopped(desktop.STOP_MESSAGES["f9"])
            print(result)
            if registry.coffee_unmet(flags.run,result) or registry.vine_lost(flags.run,result):
                return tasks.EXIT_FAILED
        elif flags.diagnostics:
            print(safety.local_report(),end="")
        elif flags.history:
            from modules.management.orchestration import run_history
            for item in run_history.history():
                print(item)
            for item in tasks.recovery.history():
                print(item)
        elif flags.status:
            game = desktop.locate()
            print("游戏窗口", *game.size, "前台" if desktop.gui.GetForegroundWindow() == game.hwnd else "后台")
            if desktop.input_mismatch(game):
                print("权限不匹配或无法核实，仅可识别")
        else:
            from app import Assistant, tk
            from modules.background import desk_link, desk_lease
            # 交接前父进程可能已经结束。迟到投递仍须无界面退出，不转成手动打开。
            delivery=_AUTOMATIC_DESK
            # 先核实真实桌面。外部会话若没有本包主端许可，不能回落到可输入的普通模式。
            try:
                if flags.module:
                    if not desk_lease.is_console():
                        raise RuntimeError("请在主桌面打开功能页。分身内请使用原窗口。")
                    if os.environ.get("MAID49_DESK_ACTION") or os.environ.get("MAID49_DESK_DELIVERY"):
                        raise RuntimeError("功能入口不能带有桌面分身操作")
                action=desk_link.activation()
                if action is None:
                    return tasks.EXIT_OK
                existing=desk_link.attach()
            except RuntimeError as exc:
                if delivery:
                    # 已撤销的迟到投递不能以隐藏弹窗占住子端互斥。主端已有握手回执，保留本机诊断。
                    desk_lease.startup_error(exc)
                    return EXIT_DESK_NOTICE
                import ctypes
                already=isinstance(exc,desk_link.AlreadyRunning)
                ctypes.windll.user32.MessageBoxW(None,str(exc),"49号女仆 · 桌面分身",64 if already else 48)
                return tasks.EXIT_OK if already else EXIT_DESK_NOTICE
            try:
                window = tk.Tk()
                # 组装主题和导航后再显示窗口，避免启动时逐层展示未完成的控件。
                window.withdraw()
                assistant=Assistant(window)
                # 只在用户明确请求时显示已有分身界面，后台启动不遮挡游戏或另开第二个执行器。
                if session_guard.desk is None:
                    # 主界面重开只接回已核对的查看器。子端保留原进程、原任务和本地看护。
                    assistant.desk.viewer=existing
                    if flags.module:
                        registry.open_page(assistant,flags.module)
                    window.deiconify()
                assistant.desk.ready(action)
                window.mainloop()
            finally:
                if session_guard.desk is not None:
                    session_guard.desk.close()
    except Exception as exc:
        # 看护或松键异常优先于 F9 和外层的普通停止。只显示白名单原因及固定警告。
        warning=desktop.release_warning(exc)
        if warning:
            if not getattr(exc,"_maid_scene_token",None):
                if not registry.report_error(exc,lambda _line:None):
                    warning+="本机异常记录未能核实。"
            if _AUTOMATIC_DESK:
                # 自动投递没有可接手弹窗的本地用户。分身释放标记由底层保留，主端按非零状态处理。
                return EXIT_DESK_NOTICE
            if sys.stderr is None:
                import ctypes
                ctypes.windll.user32.MessageBoxW(None,warning,"49号女仆 · 请检查键鼠",16)
            else:
                print(warning,file=sys.stderr)
            return tasks.EXIT_FAILED
        if isinstance(exc,desktop.Stopped):
            print(safety.error_text(exc))
            return tasks.EXIT_STOPPED
        # 无控制台时也先交公共层。业务已有原图时不用另一个无图上下文替代。
        if not getattr(exc,"_maid_scene_token",None):
            notes=[]
            if not registry.report_error(exc,notes.append):
                notes.append("本机异常记录未能核实。")
            if sys.stderr is not None:
                for note in notes:
                    print(note,file=sys.stderr)
        if sys.stderr is None:
            raise
        if not isinstance(exc,(RuntimeError,OSError,ValueError)):
            # 未知故障同样给出运行失败。不得把已发任务说成启动失败或重复执行。
            print("本次执行出现异常，请核对原任务记录，未自动重试。",file=sys.stderr)
            return tasks.EXIT_FAILED
        print(registry.task_error(exc),file=sys.stderr)
        return tasks.EXIT_FAILED
    return tasks.EXIT_OK


def execution_settings(flags,parser,tasks):
    """根据选定的任务构造单次配置。与任务无关的选项直接报错，不允许静默丢弃用户设置。"""
    from modules.combat import profiles
    from modules.control import safety
    if ((flags.run=="vine_reward" and flags.itinerary is None) or
            flags.itinerary is not None and (flags.run not in ("vine","vine_reward") or flags.recover or flags.tutorial_clues)):
        parser.error("只有普通竞秘或单独领奖可加 --itinerary，需关闭教学及自动恢复")
    if bool(flags.steps)!=(flags.run=="sequence"):
        parser.error("仅 --run sequence 可用且必须指定 --steps")
    if flags.steps:
        if len(set(flags.steps))!=len(flags.steps) or not tasks.sequence.ordered(tasks.queue(flags.steps)):
            parser.error("请指定至少两个可衔接项目，不能重复指定。漫游与邮件合并为 chores")
    # 单场只核对本项，联动按已校验的步骤核对免费领取和副本参数。
    steps=flags.steps or (flags.run,)
    if (flags.run in ("vine","coffee","fast","peak"))!=(flags.resume or flags.start_activity):
        parser.error("仅小游戏需要并允许指定 --resume 接手或 --start-activity 开始一局，预览不加这两项")
    if flags.run=="fast" and flags.resume:
        parser.error("五杯速刷必须从第一杯计数，不能接手")
    # 开局与接手拆开，不能仅凭一个活动开关花费行程。命令行不跨任务继承额度。
    opening=flags.run in ("coffee","peak","fast") and flags.start_activity
    if flags.coffee_budget is not None and (not opening or flags.run!="coffee" or flags.level is not None):
        parser.error("--coffee-budget 仅用于 --run coffee --start-activity，按星数选关，不能另加 --level")
    if opening!=(flags.coffee_cost is not None or flags.coffee_budget is not None):
        parser.error("咖啡开局请选择 --coffee-cost 单价或 --coffee-budget 推关上限。预览和接手不带金额")
    if flags.tutorial_clues and (flags.run!="vine" or flags.room not in (None,"I")):
        parser.error("首局教学的临时线索仅适用于红藤第一包厢及当前教学，预览不可用")
    if flags.build_for and not flags.build:
        parser.error("--build-for 必须同时启用 --build，单独选方向不会授权购买")
    if flags.build and (flags.run!="vine" or flags.tutorial_clues):
        parser.error("普通构筑仅适用于红藤正式局，不与首局教学混用")
    if flags.vine_focus and (flags.run!="vine" or flags.itinerary is not None or flags.tutorial_clues):
        parser.error("--vine-focus 只适用于不领行程的普通红藤牌局")
    if flags.room==tasks.vine.vine_ui.ADVANCE and flags.itinerary is not None:
        parser.error("自动推关跳过额外行程奖励，不能合用 --itinerary")
    if (flags.chapter is not None or flags.room is not None) and (flags.run not in ("vine","vine_preview") or flags.resume):
        parser.error("指定包厢仅用于竞秘选关或开局，局内不能改难度")
    if flags.level is not None and (flags.run not in ("coffee","coffee_preview") or flags.resume):
        parser.error("指定关卡仅用于日常营业选关或开局，接手不重新选关")
    if flags.claim_free!=any(k in tasks.sequence.DAILY+tasks.sequence.CITY for k in steps):
        parser.error("仅选择免费日常时须同时指定 --claim-free")
    if flags.footprints and not any(k in ("daily","chores") for k in steps):
        parser.error("足迹档位必须和漫游任务一起选择")
    fighting=any(k in tasks.sequence.DUNGEONS for k in steps)
    if flags.focus_game and not flags.run:
        parser.error("切回游戏仅用于显式 --run")
    if getattr(flags,"skip_monthly",False) and (flags.run not in tasks.monthly.STARTS or flags.resume):
        parser.error("--skip-monthly 仅用于可能出现自动领取的正式任务和更新精力")
    if flags.recover and (not flags.run or flags.run in tasks.CHECKS):
        parser.error("故障恢复仅用于执行任务，不适用于只读、预览和单独核对")
    if flags.gear is not None and "gear" not in steps and flags.run not in ("gear_preview","gear_map"):
        parser.error("行装名只用于行装整顿、行装看地图与选阶")
    # 兼容没有新增字段的旧参数对象，其他任务不得夹带手法副本选择。
    method=getattr(flags,"method",None)
    if method is not None and "hero" not in steps and flags.run!="hero_preview":
        parser.error("手法副本名只用于手法积累的单场、选阶或包含该项的联动")
    if flags.material is not None and "books" not in steps and flags.run!="book_preview":
        parser.error("材料名只用于日常筹备、潜质探索的单场和选阶")
    case=getattr(flags,"case",None)
    if (case is not None)!=(flags.run=="case_preview"):
        parser.error("周本选阶需同时指定 --run case_preview 和 --case 完整关名")
    if flags.tier is not None and not fighting and flags.run not in ("hero_preview","book_preview","gear_preview","case_preview"):
        parser.error("选阶仅用于历练和选阶预览")
    if (flags.no_seek or flags.mode) and not fighting:
        parser.error("战斗模式与战后接近仅用于单场历练")
    if (flags.party or flags.roles or flags.threshold is not None) and (not fighting or flags.mode=="quick"):
        parser.error("指定角色、职责或血线请使用 --mode team")
    if not flags.run:
        return None
    # 窗口和源码命令行共用本人已保存的选择。本次跳过只收紧领取范围，不能反向开启。
    auto_monthly=False
    if flags.run in tasks.monthly.STARTS and not flags.skip_monthly and not flags.resume and not flags.tutorial_clues:
        try:
            auto_monthly=tasks.monthly.preference()
        except (OSError,ValueError) as error:
            from modules import registry
            if not registry.report_error(error,lambda line:print(line,file=sys.stderr)):
                print("月卡偏好异常记录未能核实。",file=sys.stderr)
            print("月卡偏好无法核实，本次不代领。",file=sys.stderr)
    try:
        names,roles=(tuple("" if n=="-" else n for n in group) if group else profiles.BLANK
                     for group in (flags.party,flags.roles))
        # 默认为简化打法。显式选择配队或提供队员、职责、血线时才启用轮切。
        team=flags.mode=="team" or flags.party or flags.roles or flags.threshold is not None
        battle=profiles.Battle(style=profiles.TEAM if fighting and team else profiles.FAST,
                               threshold=flags.threshold or 35,names=names,roles=roles)
        # 命令行沿用已保存的账号方式，不增加临时关闭 UID 的参数。
        records=tasks.needs_profile(flags.run,flags.recover)
        profile=tasks.energy_clock.mode(safety.load())
        settings=tasks.Settings(battle=battle,tier=0 if flags.tier is None else flags.tier,
                              auto_monthly=auto_monthly,
                              profile=profile if records or profile==tasks.energy_clock.SINGLE else "",
                              case_stage=case or "",
                              gear_stage=tasks.gear.NAMES[0] if flags.gear is None else flags.gear,
                              material_stage=flags.material or tasks.panels.BOOK,
                              method_stage=tasks.panels.HERO if method is None else method,
                              vine_level=flags.room,vine_chapter=flags.chapter or 0,resume=flags.resume,level=flags.level,tutorial_clues=flags.tutorial_clues,
                              approach=not flags.no_seek,focus_game=flags.focus_game,footprints=flags.footprints,
                              build_deck=flags.build,build_direction=flags.build_for or tasks.direction.AUTO,
                              vine_focus=flags.vine_focus,coffee_cost=flags.coffee_cost,coffee_budget=flags.coffee_budget)
        # 免费预览等入口同样先核原页左下角。原地接手不因核号新增回菜单步骤。
        if not settings.profile and not tasks.catalog.needs_scene(flags.run,settings):
            from dataclasses import replace
            return replace(settings,profile=profile)
        return settings
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    try:
        code = main()
    except Exception as exc:
        # 导入失败或界面创建失败也不能把被撤销的自动入口悬在子桌面。主端按握手失败处理。
        if _AUTOMATIC_DESK:
            # 身份握手前没有可用界面。先交本机公共诊断，缺依赖时仍保留原来的静默退出码。
            if not getattr(exc,"_maid_scene_token",None):
                try:
                    from modules.background import desk_lease
                    desk_lease.startup_error(exc)
                except Exception:
                    sys.exit(EXIT_DESK_NOTICE)
            sys.exit(EXIT_DESK_NOTICE)
        # 无控制台入口也必须显示可操作的错误，避免双击后看似没有反应。
        # 控制台与无控制台都不泄漏启动异常中的用户名、目录或其他外部文本。
        message="启动失败，请核对使用说明和完整运行目录。"
        if sys.stderr is not None:
            print(message,file=sys.stderr)
        else:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None,message,"49号女仆",16)
        code = EXIT_DESK_NOTICE if sys.stderr is None else 1
    sys.exit(code)
