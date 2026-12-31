"""红藤只读步骤。延迟和首次取证使用公共层，本模块只绑定本局、同号与相邻帧。"""
import time

from modules.recovery import clicks, incidents, retrying


def deadline(ctx,until=None):
    """阶段时限、整局时限和任务时限取最早者。重读和同关重开均不能延长它。"""
    return min(t for t in (ctx.end,vars(ctx).get("_vine_deadline"),until) if t is not None)


def scope(ctx):
    """同一次读取不得跨任务、换窗、换号、换页或拼接不同输入前后的读数。"""
    return (ctx.game,ctx.task_id,ctx.phase,ctx.focus_epoch,ctx.delivered,
            vars(ctx).get("_menu_owner"),vars(ctx).get("cycle_owner"))


def same_scope(ctx,bound):
    """只确认本步身份和送达序号。纯平移必须另取新帧，不能以此复用截图、报价或输入。"""
    now=scope(ctx)
    if bound is None or now[1:3]!=bound[1:3] or now[4:]!=bound[4:] or ctx.focus_pending.is_set():
        return False
    return (now[0] is bound[0] and now[3]==bound[3] or ctx.same_read_scope(bound[0],bound[3]))


class Step:
    """只读一项目标。每轮可由调用方取相邻确认帧，首次未命中后才交公共层安排下一轮。"""

    def __init__(self,ctx,*,until=None,pending=False):
        self.ctx=ctx
        self.bound=scope(ctx)
        self.epoch=ctx.focus_epoch
        self._needs_frame=False
        self.until=deadline(ctx,until)
        self.pending=pending
        self.frame=None
        self._reported_incomplete=False

    def check(self,*,reading=False):
        ctx=self.ctx
        ctx.check()
        if not same_scope(ctx,self.bound):
            incidents.signal(ctx,"blocked",pending=self.pending)
            raise RuntimeError("红藤补读期间原窗口、账号或动作已改变")
        if self.epoch!=ctx.focus_epoch:
            # 允许进入下一次取证，调用者即将使用的旧按钮和同组第一帧都不得通过。
            self.epoch=ctx.focus_epoch
            self.frame=None
            self._incomplete=True
            self._needs_frame=True
        return time.monotonic()<self.until and (reading or not self._needs_frame)

    def take(self,pause=0.):
        """只取一个新帧。短暂停顿只用于同组动效或双帧核对，不消耗公共补读次数。"""
        if not self.check(reading=True) or time.monotonic()+pause>=self.until:
            return None
        if pause:
            self.ctx.wait(pause)
            if not self.check(reading=True):
                return None
        current=retrying.observe(self.ctx)
        if not self.check(reading=True):
            return None
        if current is not None and (current is not self.ctx._frame or self.ctx.frame_epoch!=self.ctx.focus_epoch
                or not self.ctx.same_window_after_shift(self.bound[0],self.bound[3])):
            if self._needs_frame:
                return None
            incidents.signal(self.ctx,"blocked",pending=self.pending)
            raise RuntimeError("红藤临时帧不属于当前步骤")
        self.frame=current
        if current is not None:
            self._needs_frame=False
        return self.frame

    def frames(self,*,initial=None):
        """先交付初读。循环继续即表示该组未读清，按最后一次实际判断帧留证，最多补五组。"""
        if not self.check(reading=True):
            return
        if initial is None or self._needs_frame or (
                self.ctx._frame is None and self.ctx.frame_epoch!=self.ctx.focus_epoch
                and any(stamp==self.ctx.frame_epoch and self.ctx.same_read_scope(game,stamp)
                        for game,stamp in vars(self.ctx).get("_shift_chain",()))):
            self.frame=self.take()
        elif initial is self.ctx._frame and self.ctx.frame_epoch==self.ctx.focus_epoch:
            self.frame=initial
        else:
            incidents.signal(self.ctx,"blocked",pending=self.pending)
            raise RuntimeError("红藤初读已过期")
        yield self.frame
        yield from self.after(self.frame)

    def watch(self,*,initial=None):
        """已发导航或静态结果页补读后只等后继。不会重新开放补点或延长原截止时间。"""
        end=retrying.static_window(self.ctx,self.until)
        yield from self.frames(initial=initial)
        for _ in retrying.observations(self.ctx,0,end):
            if not self.check(reading=True):
                return
            yield self.take()

    def after(self,frame):
        """已有一次失败判定时从第 1 轮开始，不能另外增加一次初读。"""
        self.frame=frame
        if self.pending:
            if not self._reported_incomplete:
                clicks.failed(self.ctx,"read",frame=self.frame,pending=True)
            self._reported_incomplete=False
        else:
            incidents.signal(self.ctx,"read",frame=self.frame,attempt=1,limit=retrying.MAX_RETRIES)
        if not self.check(reading=True):
            return
        for _ in retrying.read_rounds(self.ctx,deadline=self.until,report=False):
            if not self.check(reading=True):
                return
            yield self.take()
            self.check(reading=True)

    def incomplete(self,*,reported=False):
        """缺项即结束本组。业务已交付原判定帧时，延迟重读只调度，不再上报同一问题。"""
        self._reported_incomplete=reported
        self._incomplete=True

    def pairs(self,*,initial=None,pause=.10,watch=False):
        """产出组内序号及画面。遇暗帧或新一轮时，前一组的首帧不得用来凑连续结果。"""
        # 已发开局或领取的慢回执可以在原时限内继续只读。跨组、平移和暗帧一律重新配对。
        source=self.watch if watch else self.frames
        for first in source(initial=initial):
            if first is None:
                continue
            self._incomplete=False
            self._reported_incomplete=False
            epoch=self.ctx.frame_epoch
            yield False,first
            if self._incomplete:
                continue
            second=self.take(pause)
            if second is not None and epoch==self.ctx.frame_epoch and not self._incomplete:
                yield True,second
