"""仅向本机界面与可选运行日志发送登记过的任务、阶段、结果和耗时。"""
from collections import deque
from contextlib import contextmanager
from datetime import datetime
import json
from time import monotonic

from devtools import job_catalog


# 内部使用固定代号，显示时只从表中取中文，绝不回显调用者或文件提供的任意文本。
RESULTS={"started":"已开始","step":"进行中","ok":"已完成","skipped":"已处理，有跳过","stopped":"已停止",
         "failed":"未完成","locked":"本次结果未读清",
         "release_warning":"松键或看护退出待核实，请检查键鼠",
         "release_pending":"请检查键鼠，本次操作未重复提交"}
# 兼容旧日志代号。未读清的结果不作为下一次运行的拦截条件。
TERMINAL=frozenset(("ok","skipped","stopped","failed","locked","release_warning","release_pending"))
EXTRA={"estimate":"精力估算","field":"单步操作"}
# 与异常记录相同的 4 MiB 本机容量上限。超过时保留旧记录并向主程序报告。
LIMIT=4*1024**2
# 阶段可能由高频动作触发。每秒最多发八次，开始与结束不受该限制。
STEPS_PER_SECOND=8
# 每轮最多 128 行，包含起止两行。额度耗尽后界面仍能接收新阶段。
RUN_LIMIT=128
# 只读最近 60 行。固定五字段记录通常不足 200 字节，单行最多接受 512 字节。
RECENT_LINES=60
LINE_BYTES=512
# 按非负 32 位有符号整数限制耗时，阻止伪造超长数字进入界面。
MAX_SECONDS=2**31-1
# 设置页和材料本都沿用 battle 操作代号。只细分展示名称，保持输入看护及本地历史代号不变。
BATTLE_SETTINGS="战斗设置"


def task_name(key, *, history=False):
    """通过代号返回固定任务名，未知时返回空。只有只读历史查询可以解释已退役项目。"""
    from devtools import recovery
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
    from devtools import recovery
    if type(key) is str and (key in recovery.STAGES or history and key in recovery.HISTORY_STAGES):
        return key
    return "other"


def stage_name(key):
    """将已过滤的阶段代号转换为固定中文，无单独名称时尝试使用同名任务。"""
    from devtools import recovery
    if key=="other":
        return "其他阶段"
    return recovery.STAGE_NAMES.get(key) or task_name(key) or "其他步骤"


def mark_skipped(ctx):
    """按控制器 ctx 标记本轮有计划项实际跳过，无返回值。未记录或已结束的任务不受影响。"""
    # 多次跳过也只标记一次，不保存关名、账号或原因原文，不代替任务本身的回执。
    history=getattr(ctx,"run_record",None)
    if isinstance(history,Run) and not history._ended:
        history._skipped=True


@contextmanager
def managed(task,active,paid,notify,log,stop):
    """在桌面互斥锁内管理任务。返回已核对的设置与记录器，释放结果和收据状态决定最终结论。"""
    if not active:
        # 纯识别与离线检查不读取用户历史或设置。
        yield None,None
        return
    import desktop
    from devtools import safety
    prefs=safety.load()
    history=Run(task,prefs,notify)
    try:
        prefs.require(paid)
        try:
            yield prefs,history
        finally:
            # 先停看护再记成功，覆盖最后一帧与释放回执之间的短暂时间窗口。
            reason=desktop.finish_protection()
        if stop.is_set():
            # 最后一帧之后才收到 F9 或失焦时也保留首因。纯界面取消没有独立按键来源。
            raise desktop.Stopped(desktop.STOP_MESSAGES[reason or "cancelled"])
        if history.pending:
            raise RuntimeError("本次操作结果未读清，未重复点击")
    except BaseException as error:
        # 反馈写入失败不覆盖原故障，更不能妨碍看护释放按键。
        try:
            from devtools import feedback
            feedback.failure(history,error)
        except Exception:
            history.failed=True
        if desktop.release_warning(error):
            history.finish("release_pending" if history.pending else "release_warning")
        else:
            result="stopped" if isinstance(error,desktop.Stopped) else "failed"
            history.finish("locked" if history.pending else result)
        raise
    else:
        # 退出失败页只证明未扣行程，不能把未达标写成过关。这里仅改记录，不发起重打或中断队列。
        if history._task in ("coffee","fast","peak") and history._stage=="coffee_failure":
            history._feedback_cause="brew_failed"
            history.finish("failed")
        else:
            history.finish("skipped" if history._skipped else "ok")
    finally:
        if history.failed or getattr(history,"_feedback_warning",False):
            try:
                log("本次运行记录没有完整写入，原记录已保留，请检查日志容量")
            except Exception:
                # 日志回调可能随窗口一起关闭，不能让日志容量提示掩盖原来的停机或松键异常。
                pass


class Run:
    """单轮任务的进度与记录。只接收任务代号、隐私偏好和可选本机通知回调。"""

    def __init__(self,task,prefs,notify=None):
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
        # 仅在本轮内存中保存未结清的凭据时间戳，日志和进度通知不包含账号或交易数值。
        self.pending=set()
        # 只在本轮累计，由业务层确认确实跳过选中的计划项后设置。
        self._skipped=False
        self._ended=False
        self._emit("started",self._start)

    def stage(self,key):
        """推进到已登记阶段，忽略连续相同的阶段和结束后的回调。"""
        if self._ended:
            return
        # 最新阶段始终保留给结束通知。按上次实际送出的阶段去重，限频过后允许补发。
        current=stage_key(key)
        if current!=self._stage:
            self._settings_step=current=="battle" and self._stage=="settings"
        self._stage=current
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
            from devtools import feedback
            feedback.event(self,result,now)
        except Exception:
            # 导出材料不可用时仍照常写入原有运行记录。
            pass
        seconds=min(MAX_SECONDS,max(0,int(now-self._start)))
        if self._notify is not None:
            try:
                stage=BATTLE_SETTINGS if self._settings_step else stage_name(self._stage)
                self._notify("progress",(task_name(self._task),stage,RESULTS[result],seconds))
            except Exception:
                # 界面关闭或通知队列已满时丢弃该条提示，不阻塞任务。
                pass
        if self.failed or (result not in TERMINAL and self._written>=RUN_LIMIT-1):
            return
        try:
            # 只接受明确的布尔开关。未启用时连记录路径都不访问。
            if getattr(self._prefs,"save_runs",False) is not True:
                return
            from devtools import state_paths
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
    """从受限本机文件尾部只读最近六十个完整行，按原顺序返回过滤后的诊断字段。"""
    from devtools import state_paths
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
