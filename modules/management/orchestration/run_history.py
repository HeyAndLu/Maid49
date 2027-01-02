"""仅向本机界面与可选运行日志发送登记过的任务、阶段、结果和耗时。"""
from collections import deque
from contextlib import contextmanager
from datetime import datetime
import json
from time import monotonic

from modules.management.orchestration import job_catalog
from modules.recovery import incidents,run_trace


# 内部使用固定代号，显示时只从表中取中文，绝不回显调用者或文件提供的任意文本。
RESULTS={"started":"已开始","step":"进行中","ok":"已完成","skipped":"已处理，有跳过","stopped":"已停止",
         "remaining":"本轮结束，有余项","remaining_skipped":"本轮结束，有余项和跳过",
         "failed":"未完成","locked":"本次结果未读清",
         "release_warning":"松键或看护退出待核实，请检查键鼠",
         "release_pending":"请检查键鼠，本次操作未重复提交"}
# 兼容旧日志代号。未读清的结果不作为下一次运行的拦截条件。
TERMINAL=frozenset(("ok","skipped","remaining","remaining_skipped","stopped","failed","locked",
                    "release_warning","release_pending"))
EXTRA={"estimate":"精力估算","field":"单步操作"}
# 阶段索引最多 32 MiB，逐条输入和异常另存本机排查明细。超过时保留旧记录并向主程序报告。
LIMIT=32*1024**2
# 阶段可能由高频动作触发。每秒最多发八次，开始与结束不受该限制。
STEPS_PER_SECOND=8
# 每轮最多 8192 行，包含起止两行。额度耗尽后界面仍能接收新阶段。
RUN_LIMIT=8192
# 只读最近 300 行。固定五字段记录通常不足 200 字节，单行最多接受 512 字节。
RECENT_LINES=300
LINE_BYTES=512
# 按非负 32 位有符号整数限制耗时，阻止伪造超长数字进入界面。
MAX_SECONDS=2**31-1
# 设置页和材料本都沿用 battle 操作代号。只细分展示名称，保持输入看护及本地历史代号不变。
BATTLE_SETTINGS="战斗设置"


def task_name(key, *, history=False):
    """通过代号返回固定任务名，未知时返回空。只有只读历史查询可以解释已退役项目。"""
    from modules.recovery import supervisor as recovery
    if type(key) is not str:
        return None
    if key=="other":
        return "其他任务"
    try:
        return job_catalog.lookup(key).name
    except KeyError:
        if key in recovery.TASKS:
            return recovery.STAGE_NAMES.get(key,EXTRA.get(key,"其他任务"))
        return recovery.HISTORY_TASKS.get(key) if history else None


def stage_key(key, *, history=False):
    """将未知阶段统一归入其他。只读旧记录额外承认当年的固定阶段名。"""
    from modules.recovery import supervisor as recovery
    if type(key) is str and key not in recovery.STAGES:
        key=recovery.hotel_stage(key)
    if type(key) is str and (key in recovery.STAGES or history and key in recovery.HISTORY_STAGES):
        return key
    return "other"


def stage_name(key):
    """将已过滤的阶段代号转换为固定中文，无单独名称时尝试使用同名任务。"""
    from modules.recovery import supervisor as recovery
    if key=="other":
        return "其他阶段"
    return recovery.STAGE_NAMES.get(key) or task_name(key) or "其他步骤"


def mark_skipped(ctx):
    """按控制器 ctx 标记本轮有计划项实际跳过，无返回值。未记录或已结束的任务不受影响。"""
    # 多次跳过也只标记一次，不保存关名、账号或原因原文，不代替任务本身的回执。
    history=getattr(ctx,"run_record",None)
    if isinstance(history,Run) and not history._ended:
        history._skipped=True


def mark_remaining(ctx):
    """记录当轮仍有目标未完成，只影响结果提示，不授予续跑或额外消费。"""
    history=vars(ctx).get("run_record")
    if isinstance(history,Run) and history._task=="daily_plan" and not history._ended:
        history._remaining=True


@contextmanager
def managed(task,active,paid,notify,log,stop):
    """在桌面互斥锁内管理任务。返回已核对的设置与记录器，释放结果和收据状态决定最终结论。"""
    if not active:
        # 非活动入口不创建输入会话。实际触发的精力试算在取得原窗后接入受控诊断。
        yield None,None
        return
    from modules.control import desktop
    from modules.control import safety
    prefs=safety.load()
    history=Run(task,prefs,notify,stop=stop)
    try:
        try:
            prefs.require(paid)
            yield prefs,history
        except Exception as error:
            history.failure(error,log,stop)
            raise
        finally:
            # 先停看护再记成功，覆盖最后一帧与释放回执之间的短暂时间窗口。
            reason=desktop.finish_protection()
        if stop.is_set():
            # 最后一帧之后才收到 F9 或失焦时也保留首因。纯界面取消没有独立按键来源。
            raise desktop.Stopped(desktop.STOP_MESSAGES[reason or "cancelled"])
        if history.pending or history._unresolved:
            error=RuntimeError("本次操作结果未读清，未重复点击")
            history.failure(error,log,stop)
            raise error
    except BaseException as error:
        # 已先完成松键。这里只记录终态和冻结的判定帧，不重新截图或派发业务。
        history.finish_failure(error,log,stop)
        raise
    else:
        # 退出失败页只证明未扣行程，不能把未达标写成过关。这里仅改记录，不发起重打或中断队列。
        if history._task in ("coffee","fast","peak") and history._coffee_unmet:
            history._feedback_cause="brew_failed"
            # 失败首次发现时已有判定帧。回菜单后的终态只记结果，不能再拿菜单当失败现场。
            run_trace.put(history,"流程",{"检查结果":"营业未达标，已核实末局未领取并退出"})
            history.finish("failed")
        elif history._task=="vine" and history._vine_lost:
            # 正常落败不触发纠错重开，仍须与主端及分身一致，不能把返回终页写为已完成。
            history._feedback_cause="vine_lost"
            history.finish("failed")
        elif history._remaining:
            history.finish("remaining_skipped" if history._skipped else "remaining")
        else:
            history.finish("skipped" if history._skipped else "ok")
    finally:
        history._controller=history._reported=None
        incidents.close_run(history)
        if history.failed or getattr(history,"_feedback_warning",False):
            try:
                log("本次运行记录没有完整写入，原记录已保留，请检查日志容量")
            except Exception:
                # 日志回调可能随窗口一起关闭，不能让日志容量提示掩盖原来的停机或松键异常。
                pass


@contextmanager
def observe_estimate(ctx):
    """只跟随本次用户主动点击的试算，不给只读执行器增加输入、前台、月卡或账本权限。"""
    from modules.control import desktop,safety
    if (ctx.writable or ctx.task_id!="estimate" or ctx.run_record is not None
            or ctx.auto_focus or ctx.auto_monthly):
        yield
        return
    try:
        prefs=safety.load()
    except desktop.Stopped:
        raise
    except (OSError,ValueError,RuntimeError):
        prefs=None
    if (not prefs or prefs.read_only or not prefs.approved or not prefs.save_events or not prefs.save_runs):
        try:
            yield
        except Exception as error:
            # 只读模式不为分类创建日志、抓图或打开写权限。
            from modules.recovery import supervisor
            supervisor.report_failure(ctx,"estimate",error)
            raise
        return
    history=Run("estimate",prefs,stop=ctx.stop)
    original=ctx.log
    history._estimate_observer=ctx
    ctx.run_record=history
    try:
        history.bind_scene(ctx)
        history.stage("estimate")
        yield
    except BaseException as error:
        history.finish_failure(error,original,ctx.stop,observe=True)
        raise
    else:
        history.finish("ok")
    finally:
        ctx.log=original
        ctx.run_record=None
        history._estimate_observer=None
        history._controller=history._reported=None
        incidents.close_run(history)
        if history.failed or getattr(history,"_feedback_warning",False):
            try:
                original("本次试算记录未完整写入，原记录已保留")
            except Exception:
                pass


class Run:
    """单轮任务的进度与记录。只接收任务代号、隐私偏好和可选本机通知回调。"""

    def __init__(self,task,prefs,notify=None,*,stop=None):
        """记录单调时钟起点，开始事件的耗时始终为零。"""
        self.failed=False
        self._start=monotonic()
        self._task=task if task_name(task) else "other"
        self._stage=stage_key(self._task)
        self._settings_step=False
        self._sent=self._stage
        self._updates=deque(maxlen=STEPS_PER_SECOND)
        self._written=0
        self._notify=notify
        self._prefs=prefs
        self._controller=self._reported=None
        self._unresolved=False
        incidents.open_run(self)
        # 仅在本轮内存中保存未结清的凭据时间戳，日志和进度通知不包含账号或交易数值。
        self.pending=set()
        # 只在本轮累计，由业务层确认确实跳过选中的计划项后设置。
        self._skipped=False
        self._coffee_unmet=False
        self._vine_lost=False
        self._remaining=task=="daily_plan" and getattr(stop,"_maid49_weekly_remaining",False) is True
        self._ended=False
        run_trace.begin(self,stop)
        self._emit("started",self._start)

    def bind_scene(self,ctx):
        """仅在本轮任务或明确发起的试算中关联控制器，退出时断开。"""
        # 归口分类不依赖是否授权保存图片。现场图的开关和清理由 incidents 单独管理。
        self._controller=ctx
        incidents.attach(self,ctx)
        if self._trace and ctx.run_record is self and (ctx.writable or incidents.estimate_observer(self,ctx)):
            run_trace.event(ctx,"绑定窗口",{"宽度":ctx.game.size[0],"高度":ctx.game.size[1],
                "限时秒数":max(0,int(ctx.end-monotonic()))})
            if not getattr(ctx,"_trace_bound",False):
                raw=ctx.log
                def report(line,*args,**kwargs):
                    run_trace.message(ctx,line)
                    return raw(line,*args,**kwargs)
                ctx.log=report
                ctx._trace_bound=True

    def unbind_scene(self,ctx):
        """独立工具已松键等待原窗。保留任务和明细，不给下一段错误配上一段的图。"""
        if self._controller is ctx:
            self._controller=None
            incidents.close_run(self)

    def input_event(self,ctx,point,sent,*,code=None):
        """输入期间只写有界内存，不做磁盘操作。绝不记录用户输入、按键原值或识别原文。"""
        try:
            if self._ended:
                return
            target=(int(point[0]),int(point[1])) if point is not None else None
            action=vars(ctx).get("_last_click") if target else None
            matched=bool(action and action.point==target)
            offset=None
            if (sent and matched and getattr(action,"nav_landing",None) and action.attempted and action.sent_at
                    and action.before+1==ctx.delivered and action.phase==ctx.phase and action.task==ctx.task_id):
                # 准备行保留请求。成功行及现场正文使用末次短锁确认的真实点，不记录桌面绝对位置。
                target,offset,overlap=action.nav_landing
            if self._trace:
                from modules.control.input_release import KEYS
                key=next((name for name,n in KEYS.items() if code==n),None)
                label=key or {1:"鼠标左键",2:"鼠标右键",4:"鼠标中键"}.get(code,"脚本按键")
                fields={"类型":label,"本步编号":ctx.delivered if sent else ctx.delivered+1}
                if target:
                    fields["位置"]=f"{target[0]}, {target[1]}"
                if matched:
                    fields.update({"是否补点":bool(action.retries),"受限动作":bool(action.restricted)})
                if offset is not None:
                    left,top,right,bottom=overlap
                    fields.update({"横向差值":offset[0],"纵向差值":offset[1],"区域左边":left,
                                   "区域上边":top,"区域宽度":right-left,"区域高度":bottom-top})
                run_trace.event(ctx,"已发出" if sent else "准备输入",fields,origin=not sent)
            if ctx is not self._scene_controller:
                return
            self._scene_inputs.append((int((monotonic()-self._start)*1000),
                                       self._stage,ctx.delivered,target,sent))
        except Exception:
            # 仍保留松键和原异常。明细导出必须能看出这次输入记录存在缺口。
            run_trace.gap(self)

    def failure(self,error,log,stop,*,protected=False):
        """处理业务保护外的异常。原错误只交一次，不重入业务，停机及松键异常原样交还。"""
        from modules.control import desktop
        if self._reported is error or self._reported is not None and error.__cause__ is self._reported:
            return
        self._reported=error
        ctx=self._controller
        if ctx is None or getattr(ctx,"run_record",None) is not self:
            if not stop.is_set() and not isinstance(error,desktop.Stopped):
                self.scene(error,log,stop,kind="执行异常")
            return
        state=vars(ctx)
        stopped=stop.is_set() or isinstance(error,desktop.Stopped)
        try:
            if not stopped and not protected:
                if state.get("_committing"):
                    # 提交锁内只能暂存首错。锁外持键异常由公共层先松键、冲刷现场再分类。
                    incidents.signal(ctx,"exception",error=error)
                else:
                    from modules.recovery import supervisor
                    _,pending=supervisor.report_failure(ctx,self._task,error)
                    self._unresolved|=pending
        finally:
            # protect 已作分类，或分类期间发生停止。仅保留本轮待核结论，不再重进纠错或业务。
            self._remember_pending(ctx,error,stopped or stop.is_set())

    def _remember_pending(self,ctx,error,stopped):
        """和公共分类共用实时判据。临时状态已由业务撤销时，只认本轮异常及其显式原因。"""
        from modules.control import desktop
        try:
            from modules.management.resources import receipts
            from modules.recovery import supervisor,restart
            self._unresolved|=bool(receipts._delivery_uncertain(ctx) or supervisor._pending(ctx)
                                   or incidents.pending_failure(ctx,error)
                                   or any(isinstance(item,restart.PlayError) and (item.pending or item.delivery_unknown)
                                          for item in incidents.causes(error))
                                   or supervisor.pending_claim(ctx))
        except desktop.Stopped:
            raise
        except Exception as check_error:
            # 辅助核单出错不能遮住首因，也不能让队列把未核实判成已结清。
            self._unresolved=True
            if not stopped:
                incidents.signal(ctx,"receipt",error=check_error,pending=True)

    def scene(self,error,log,stop,*,kind="任务异常"):
        """故障和导航纠错共用记录入口。明细只保存附件索引，图片独立授权导出。"""
        from modules.control import desktop
        try:
            code={"导航纠错前":"route","执行异常":"exception","回执待核":"receipt"}.get(kind,"terminal")
            incidents.report(self,code,log,stop,error=error,
                             text_only=stop.is_set() or self._controller is None)
        except desktop.Stopped:
            raise
        except Exception:
            self._feedback_warning=True

    def finish_failure(self,error,log,stop,*,observe=False):
        """先保留原异常及松键告警。补记现场时新到的停止也必须上抛，且终态只发一次。"""
        from modules.control import desktop
        terminal=error
        try:
            if observe and isinstance(error,Exception) and not isinstance(error,desktop.Stopped):
                self.failure(error,log,stop)
            try:
                from modules.management.orchestration import feedback
                feedback.failure(self,error)
            except desktop.Stopped:
                raise
            except Exception:
                self._feedback_warning=True
            # 本轮同一异常已成功写入原图、文字和索引时，不把收尾再记成第二个缺图故障。
            # 新的松键异常、包装错误及未保存成功的首报仍由公共入口处理。
            saved=self._saved_error_frame
            ctx=self._controller
            if (saved and self._reported is error and not stop.is_set() and not isinstance(error,desktop.Stopped)
                    and ctx is not None and ctx is self._scene_controller and vars(error).get("_maid_scene_token") is saved[0]
                    and saved[1]==(ctx.phase,ctx.focus_epoch,ctx.delivered,vars(ctx).get("camera_segments",0))
                    and self._trace and self._trace["images"] and not self._trace["lost"] and not self._trace["broken"]):
                run_trace.put(self,"流程",{"检查结果":"本次收尾沿用已保存的原判定现场","序号":saved[3]})
            else:
                self.scene(error,log,stop)
        except desktop.Stopped as stopped:
            self._feedback_warning=True
            if not desktop.release_warning(error) and (
                    not isinstance(error,desktop.Stopped) or desktop.release_warning(stopped)):
                terminal=stopped
                raise
        finally:
            # finish_protection 本身可能抛出带未清标志的松键告警，尚未来得及经过 protect。
            cause=incidents.stopping(terminal)
            unsettled=(self.pending or self._unresolved
                       or isinstance(cause,desktop.ReleaseUnconfirmed) and cause.pending)
            if hasattr(stop,"_maid49_rotation_pending"):
                state=vars(self._controller) if self._controller is not None else {}
                if unsettled or state.get("_menu_denied") or state.get("_menu_preserved"):
                    stop._maid49_rotation_pending=True
            if desktop.release_warning(terminal):
                self.finish("release_pending" if unsettled else "release_warning")
            else:
                result="stopped" if cause is not None else "failed"
                self.finish("locked" if unsettled else result)

    def stage(self,key):
        """推进到已登记阶段，忽略连续相同的阶段和结束后的回调。"""
        if self._ended:
            return
        # 最新阶段始终保留给结束通知。按上次实际送出的阶段去重，限频过后允许补发。
        current=stage_key(key)
        if current!=self._stage:
            self._settings_step=current=="battle" and self._stage=="settings"
            self._stage=current
            run_trace.put(self,"阶段",{"具体阶段":stage_name(current)},origin=True)
        if self._stage==self._sent:
            return
        now=monotonic()
        if len(self._updates)==STEPS_PER_SECOND and now-self._updates[0]<1:
            return
        self._updates.append(now)
        self._sent=self._stage
        self._emit("step",now)

    def finish(self,result):
        """以固定结果代号结束一次任务，未知结果只能表示失败。"""
        if self._ended:
            return
        self._ended=True
        self._emit(result if type(result) is str and result in TERMINAL else "failed",monotonic())

    def _emit(self,result,now):
        """根据内部结果和单调时间发送中文进度，回调异常不能影响任务停止。"""
        try:
            from modules.management.orchestration import feedback
            feedback.event(self,result,now)
        except Exception:
            # 导出材料不可用时仍照常写入原有运行记录，并标明记录缺口。
            self._feedback_warning=True
        seconds=min(MAX_SECONDS,max(0,int(now-self._start)))
        if self._notify is not None:
            from modules.control import desktop
            try:
                stage=BATTLE_SETTINGS if self._settings_step else stage_name(self._stage)
                self._notify("progress",(task_name(self._task),stage,RESULTS[result],seconds))
            except desktop.Stopped:
                # 任务中的通知也可能由上游撤销。失败收尾不得以通知异常替换原松键告警。
                if result not in ("failed","stopped","locked","release_warning","release_pending"):
                    raise
                self._feedback_warning=True
            except Exception:
                # 不重投旧进度，标记缺口，避免跳过或余项通知丢失后仍称记录完整。
                run_trace.gap(self)
                self._feedback_warning=True
        if self.failed or (result not in TERMINAL and self._written>=RUN_LIMIT-1):
            return
        try:
            # 只接受明确的布尔开关。未启用时连记录路径都不访问。
            if getattr(self._prefs,"save_runs",False) is not True:
                return
            from modules.management.resources import state_paths
            row={"time":datetime.now().astimezone().isoformat(timespec="seconds"),
                 "task":self._task,"stage":self._stage,"result":result,"seconds":seconds}
            line=(json.dumps(row,ensure_ascii=False,separators=(",",":"))+"\n").encode("utf-8")
            state_paths.append(state_paths.ROOT/"运行日志.jsonl",line,LIMIT,durable=False)
            self._written+=1
        except Exception:
            # 仅告知本轮日志不可用，避免重复写失败拖慢急停。任何异常文本都不进入通知。
            self.failed=True


def _fields(pairs):
    """从 JSON 键值对构造记录，任何一层有重复键都拒绝。"""
    result=dict(pairs)
    if len(result)!=len(pairs):
        raise ValueError("运行日志字段重复")
    return result


def _row(raw):
    """核对完整行的类型、枚举和带时区时间，返回重建的五字段字典或空值。"""
    if not raw or len(raw)>LINE_BYTES:
        return None
    try:
        row=json.loads(raw.decode("utf-8"),object_pairs_hook=_fields)
        if type(row) is not dict or set(row)!={"task","stage","result","seconds","time"}:
            return None
        task,stage,result=row["task"],row["stage"],row["result"]
        seconds=row["seconds"]
        if (not task_name(task,history=True) or stage_key(stage,history=True)!=stage or type(result) is not str or result not in RESULTS
                or type(seconds) is not int or not 0<=seconds<=MAX_SECONDS):
            return None
        # fromisoformat 也允许非标准分隔符，须与本机写出格式回比后才展示。
        stamp=datetime.fromisoformat(row["time"])
        if stamp.tzinfo is None or stamp.isoformat(timespec="seconds")!=row["time"]:
            return None
        return dict(task=task,stage=stage,result=result,seconds=seconds,time=stamp.strftime("%m-%d %H:%M:%S"))
    except (TypeError,ValueError,OverflowError,RecursionError):
        return None


def recent():
    """从受限本机文件尾部只读最近三百个完整行，按原顺序返回过滤后的诊断字段。"""
    from modules.management.resources import state_paths
    path=state_paths.ROOT/"运行日志.jsonl"
    try:
        state_paths.prepare(path,write=False)
        size=path.stat().st_size
        if size>LIMIT:
            raise ValueError("运行日志容量异常")
        # 额外预留首尾各一行，丢弃跨越窗口起点的残片与未写完的最后一行。
        start=max(0,size-(RECENT_LINES+2)*(LINE_BYTES+1))
        with path.open("rb") as stream:
            stream.seek(start)
            lines=stream.read(size-start).split(b"\n")
    except FileNotFoundError:
        return []
    except OSError:
        raise ValueError("无法读取本机运行日志") from None
    complete=lines[1 if start else 0:-1]
    return [row for raw in complete[-RECENT_LINES:] if (row:=_row(raw)) is not None]


def history():
    """将已过滤记录映射为本机可直接显示的中文时间、任务、阶段、结果和耗时。"""
    lines=[f"{row['time']}  {task_name(row['task'],history=True)} · {stage_name(row['stage'])} · "
           f"{RESULTS[row['result']]} · {row['seconds']} 秒" for row in recent()]
    return lines or ["没有可读取的运行日志"]
