"""本机任务分段计时。默认关闭，显式启用后只统计程序自己的阶段、耗时和两种输入次数。"""
from contextvars import ContextVar
from functools import wraps
from time import perf_counter


# 限制诊断样本的内存占用。样本写满只影响统计，不影响游戏操作。
MAX_INPUTS=12000
MAX_STEPS=1200
# 只允许执行器登记过的阶段以及以下启动、领奖核账节点。不能把日志原文当作阶段名。
EXTRA=frozenset(("exit_game","verify_bundle","initialize","open_launcher","start_client","wait_client",
                 "login_screen","enter_city","verify_account","observe_activity","read_energy",
                 "begin_round","finish_round","settle_balance","free_finish","idle","other"))
_current=ContextVar("maid49_timing",default=None)


class Session:
    """每个工作线程独立创建一份。clock 为可替换的单调秒表，退出后读取 summary，不自动写盘。"""

    def __init__(self,clock=perf_counter):
        """保存时钟与有界计数容器。只接受程序生成的时间，不接收窗口、姓名、账号或画面。"""
        self.clock=clock
        self.steps=[]
        self.inputs=[]
        self.truncated=False
        self.end=None
        self.start=None
        self.round=0

    def __enter__(self):
        """绑定本轮上下文，不能在相同线程内交叠统计两次任务。"""
        if _current.get() is not None or self.start is not None:
            raise RuntimeError("每次任务只使用一个新的计时器")
        self.start=self.clock()
        self.token=_current.set(self)
        return self

    def __exit__(self,*error):
        """先停止记录再记终点。不拦截任务的异常、急停或核账失败。"""
        _current.reset(self.token)
        self.end=self.elapsed()

    def elapsed(self):
        """返回距本次开始的毫秒数。按时间轴取整，分段相加等于总耗时。"""
        return max(0,round(1000*(self.clock()-self.start)))

    def change(self,step):
        """切换到可信阶段。相同阶段连续赋值不重新计时，阶段上限之外只标明截断。"""
        from modules.recovery import supervisor as recovery
        if type(step) is not str or step not in EXTRA and step not in recovery.STAGES:
            step="other"
        if self.steps and self.steps[-1]["step"]==step:
            return
        if len(self.steps)>=MAX_STEPS:
            self.truncated=True
            return
        if step=="begin_round":
            self.round+=1
        elif step=="free_finish":
            self.round=0
        self.steps.append(dict(step=step,start_ms=self.elapsed() if self.steps else 0,round=self.round,
                               mouse=0,key=0,scan_ms=0,wait_ms=0,capture_ms=0,scans=0,frames=0))

    def row(self):
        """取得当前统计行。如第一条记录就是采样，使用固定的准备阶段。"""
        if not self.steps:
            self.change("initialize")
        return self.steps[-1]

    def summary(self):
        """返回只包含白名单阶段和匿名时间的独立快照，可在执行中查看，不会结束本次统计。"""
        final=self.end if self.end is not None else self.elapsed()
        rows=[dict(v) for v in self.steps]
        for index,item in enumerate(rows):
            bound=rows[index+1]["start_ms"] if index+1<len(rows) else final
            item["ms"]=bound-item["start_ms"]
        return dict(total_ms=final,steps=rows,presses=[list(p) for p in self.inputs],truncated=self.truncated)


def mark(step):
    """仅在本次工作线程已启动计时时切换阶段。调用方传内部标识，返回值为空。"""
    view=_current.get()
    if view is not None:
        view.change(step)


def sent(mouse):
    """只在脚本成功发出按下动作后记录类别和时间。不传键码、坐标，也不监听外部按键。"""
    view=_current.get()
    if view is not None:
        kind="mouse" if mouse else "key"
        view.row()[kind]+=1
        if len(view.inputs)<MAX_INPUTS:
            view.inputs.append((view.elapsed(),kind))
        else:
            view.truncated=True


def measure(kind):
    """为互不嵌套的截图、整页识别和控制器等待打点，返回保留原函数签名信息的装饰器。"""
    if kind not in ("wait","scan","capture"):
        raise ValueError("未知计时项目")

    def decorate(function):
        """传入原操作，返回只计时、不检查实参也不改写结果的包装函数。"""
        @wraps(function)
        def call(*args,**kwargs):
            """没有统计请求时直接执行原函数。失败也计时，原始异常按原路径向上抛出。"""
            view=_current.get()
            if view is None:
                return function(*args,**kwargs)
            row=view.row()
            before=view.elapsed()
            try:
                return function(*args,**kwargs)
            finally:
                row[kind+"_ms"]+=view.elapsed()-before
                if kind=="scan":
                    row["scans"]+=1
                if kind=="capture":
                    row["frames"]+=1
        return call
    return decorate
