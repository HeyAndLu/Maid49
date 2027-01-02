"""进度条只占用游戏外的空白区域。空间不足时由助手右栏和任务栏标题继续显示。"""
import os
import time

import win32api as api
import win32con as wc
import win32gui as gui

from modules.control import desktop
from modules.management.orchestration.live_messages import Feed, describe


# 两行中文与右侧 F9 提示所需的窗口像素，边缘预留 8 像素，避免挤到游戏边框或系统任务栏。
WIDTH,HEIGHT,GAP=328,64,8
# 三行实机消息各 23 像素，上下间隔与分隔线共 11 像素。窄空位沿用原两行高度。
DETAIL=HEIGHT+3*23+11
# 更新间隔仅影响显示。独立输入监视器的反应时间不依赖 Tk 消息循环。
TICK=300


def position(origin,size,areas,height=HEIGHT):
    """从游戏左上角、尺寸和工作区矩形集合中找最近的完整空位，返回坐标或 None。支持副屏负坐标。"""
    if not origin or not size or min(size)<=0:
        return None
    x,y=origin
    right,bottom=x+size[0],y+size[1]
    candidates=[]
    for a,b,c,d in areas:
        # 只接受全部落在同一可用工作区的窗口。先考虑游戏左下角外侧，再考虑侧边和上方。
        xmax,ymax=c-GAP-WIDTH,d-GAP-height
        if xmax<a+GAP or ymax<b+GAP:
            continue
        for u,v in ((x,bottom+GAP),(x-WIDTH-GAP,bottom-height),(right+GAP,bottom-height),(x,y-height-GAP)):
            u,v=max(a+GAP,min(xmax,u)),max(b+GAP,min(ymax,v))
            if u+WIDTH+GAP<=x or u>=right+GAP or v+height+GAP<=y or v>=bottom+GAP:
                candidates.append((abs(u-x)+abs(v+height-bottom),u,v))
    return min(candidates)[1:] if candidates else None


def available():
    """只读枚举显示器工作区，系统任务栏所在区域由系统排除。"""
    return [api.GetMonitorInfo(monitor)["Work"] for monitor,_,_ in api.EnumDisplayMonitors()]


class Strip:
    """独立的只展示窗口，使用当前线程已有消息循环，不接收输入、不激活、不附着游戏。"""

    def __init__(self):
        """延迟创建窗口及字体，仅在找到合适空位后分配资源。"""
        self.hwnd=None
        self.at=None
        self.lines=("","")
        self.height=HEIGHT
        self.face=None
        self.name=None
        self.paint_error=None
        self.closing=False

    def _paint(self,hwnd):
        """使用助手的墨紫底和玫瑰配色，标题和阶段单行省略长文本，F9 始终可见。"""
        dc,paint=gui.BeginPaint(hwnd)
        try:
            gui.SetBkMode(dc,wc.TRANSPARENT)
            original=gui.SelectObject(dc,self.face)
            try:
                # 背景、左边高亮条和急停标记以固定色块绘制，画完释放各自的画刷。
                for rect,rgb in (((0,0,WIDTH,self.height),(40,37,54)),((0,0,4,self.height),(214,122,143)),
                                  ((254,16,316,48),(83,65,84))):
                    brush=gui.CreateSolidBrush(api.RGB(*rgb))
                    try:
                        gui.FillRect(dc,rect,brush)
                    finally:
                        gui.DeleteObject(brush)
                flags=wc.DT_SINGLELINE|wc.DT_VCENTER|wc.DT_NOPREFIX|wc.DT_END_ELLIPSIS
                # 扩展面板由上至下按时间排列。任务栏名称和 F9 不随滚动消失。
                if self.height>HEIGHT:
                    for i,(stamp,message) in enumerate(self.lines[2:]):
                        y=64+i*23
                        gui.SetTextColor(dc,api.RGB(184,177,200))
                        gui.DrawText(dc,stamp,-1,(15,y,72,y+23),flags)
                        gui.SetTextColor(dc,api.RGB(*( (154,232,212) if i==len(self.lines)-3 else (227,224,236) )))
                        gui.DrawText(dc,message,-1,(75,y,317,y+23),flags)
                for line,rect,color in ((self.lines[0],(15,6,247,31),(255,247,243)),
                                        (self.lines[1],(15,31,247,57),(245,202,211)),
                                        ("F9 停止",(254,16,316,48),(255,227,205))):
                    gui.SetTextColor(dc,api.RGB(*color))
                    gui.DrawText(dc,line,-1,rect,flags|(wc.DT_CENTER if rect[0]==254 else 0))
            finally:
                gui.SelectObject(dc,original)
        finally:
            gui.EndPaint(hwnd,paint)

    def _event(self,hwnd,msg,wparam,lparam):
        """响应绘制和显示器变化，鼠标与系统焦点不交给提示条。"""
        if msg==wc.WM_PAINT:
            # 系统绘制回调可能晚于 render，错误不能从 Win32 回调跨回 Tk 栈。
            try:
                self._paint(hwnd)
            except Exception as error:
                if self.paint_error is None:
                    self.paint_error=error
            return 0
        if msg==wc.WM_NCHITTEST:
            return wc.HTTRANSPARENT
        if msg==wc.WM_MOUSEACTIVATE:
            return wc.MA_NOACTIVATEANDEAT
        if msg==wc.WM_DISPLAYCHANGE:
            self.at=None
            try:
                gui.ShowWindow(hwnd,wc.SW_HIDE)
            except Exception as error:
                # 与 WM_PAINT 共用首错槽，下一次 Tk 轮询先销毁旧窗并报告。
                if self.paint_error is None:
                    self.paint_error=error
            return 0
        return gui.DefWindowProc(hwnd,msg,wparam,lparam)

    def render(self,at,lines):
        """显示任务、阶段及可选的三条历史。尺寸和位置变化均不得取得焦点。"""
        target_height=DETAIL if len(lines)>2 else HEIGHT
        if not self.hwnd:
            instance=api.GetModuleHandle(None)
            wcdef=gui.WNDCLASS()
            wcdef.hInstance=instance
            wcdef.lpszClassName=f"MaidProgress_{os.getpid()}_{id(self)}"
            wcdef.lpfnWndProc=self._event
            gui.RegisterClass(wcdef)
            self.name=wcdef.lpszClassName
            face=gui.LOGFONT()
            face.lfFaceName="Microsoft YaHei UI"
            face.lfHeight=-14
            self.face=gui.CreateFontIndirect(face)
            extra=wc.WS_EX_NOACTIVATE|wc.WS_EX_TOOLWINDOW|wc.WS_EX_TOPMOST|wc.WS_EX_TRANSPARENT
            self.hwnd=gui.CreateWindowEx(extra,self.name,"",wc.WS_POPUP|wc.WS_DISABLED,
                                         *at,WIDTH,target_height,0,0,instance,None)
        if self.at!=at or target_height!=self.height:
            self.height=target_height
            gui.SetWindowPos(self.hwnd,wc.HWND_TOPMOST,*at,WIDTH,target_height,wc.SWP_NOACTIVATE|wc.SWP_SHOWWINDOW)
            self.at=at
        if self.lines!=lines:
            self.lines=lines
            gui.InvalidateRect(self.hwnd,None,False)
            gui.UpdateWindow(self.hwnd)

    def close(self):
        """只销毁本实例创建的窗口、窗口类和字体，允许重复关闭。"""
        self.closing=True
        if self.hwnd:
            if gui.IsWindow(self.hwnd):
                try:
                    gui.ShowWindow(self.hwnd,wc.SW_HIDE)
                finally:
                    gui.DestroyWindow(self.hwnd)
            self.hwnd=None
        if self.face:
            gui.DeleteObject(self.face)
            self.face=None
        if self.name:
            gui.UnregisterClass(self.name,api.GetModuleHandle(None))
            self.name=None
        self.at=None


class Meter:
    """在 Tk 主线程接收已过滤的阶段，不把定位信息、窗口名称或 OCR 原文写进任何日志。"""

    def __init__(self,owner):
        """记录主窗口、原始标题和空的本轮状态。无界面调用时不创建进度条。"""
        self.owner=owner
        self.title=owner.root.title()
        self.panel=None
        self.bound=None
        self.state=None
        self.tick=None
        self.feed=Feed()

    def message(self,text):
        """接收工作线程已送到界面的提示，下一次计时刷新再绘制，绝不阻塞按键。"""
        if self.state and self.bound and self.owner.busy:
            self.feed.push(time.monotonic()-self.state[3],describe(text))

    def progress(self,value):
        """任务、阶段、状态和已用秒数均来自运行记录白名单，界面在两次通知间本地计时。"""
        task,stage,status,seconds=value
        self.state=(task,stage,status,time.monotonic()-seconds)
        self.feed.push(seconds,stage+"  ·  "+status)
        self._paint()
        if self.tick is None:
            self.tick=self.owner.root.after(TICK,self._loop)

    def window(self,game):
        """只以本轮已经核实的游戏快照定位，禁用显示时任务线程不会发这个事件。"""
        self.bound=game
        if game is None:
            self.feed.recent.clear()
            if not self.owner.desk.background:
                self.owner.root.title(self.title)
        self._paint()

    def _loop(self):
        """进度表和计时器不负责运行任务，结束、取消或关闭时都不再安排刷新。"""
        self.tick=None
        if self.state and self.owner.busy and not self.owner.stop.is_set():
            self._paint()
            self.tick=self.owner.root.after(TICK,self._loop)
        else:
            self.finish()

    def _hide(self):
        """移除窗外进度，保留原有侧栏。图形组件异常不能传到任务线程。"""
        if self.panel is not None:
            error=self.panel.paint_error
            self.panel.paint_error=None
            try:
                self.panel.close()
            except Exception as failure:
                # 不丢唯一句柄。后续清理成功前不能另建提示条。
                self.owner.ui_fault("窗外进度释放",failure,"窗外进度条关闭未核实，请查看助手侧栏。")
            else:
                self.panel=None
            if error is not None:
                self.owner.ui_fault("窗外进度绘制",error,"窗外进度暂不可用，运行记录仍显示在助手侧栏。")

    def _paint(self):
        """先显示侧栏。核实位置、尺寸、进程和前台后才允许弹出窗外状态条。"""
        if (not self.state or not self.owner.busy or self.owner.stop.is_set()
                or self.panel is not None and (self.panel.closing or self.panel.paint_error is not None)):
            self._hide()
            return
        task,stage,status,start=self.state
        elapsed=max(0,int(time.monotonic()-start))
        clock=f"{elapsed//60:02d}:{elapsed%60:02d}"
        line=f"{stage}  ·  {status}  {clock}"
        try:
            self.owner.status.configure(text=line)
            if not self.bound or self.owner.offline:
                self._hide()
                return
            # 只有开了窗外进度才会把任务名写入任务栏标题。
            self.owner.root.title(f"{stage}  {clock}  ·  49号女仆")
        except Exception as error:
            # Tk 标题或侧栏异常不能让旧提示条停在未再核实的位置，也不能中断下轮刷新。
            self._hide()
            self.owner.ui_fault("窗外进度绘制",error,"进度显示异常，当前任务仍以运行记录为准。")
            return
        try:
            self.bound.verify()
        except (desktop.FocusLost,desktop.WindowMoved):
            # 位置变化后等控制器重新发送 window。旧图和旧位置不能拿来显示进度。
            self._hide()
            return
        except Exception as error:
            self._hide()
            self.owner.ui_fault("窗外进度核窗",error,"窗外进度未核实，运行记录仍显示在助手侧栏。")
            return
        try:
            areas=available()
            at=position(self.bound.origin,self.bound.size,areas,DETAIL)
            rows=tuple(self.feed.recent) if at else ()
            if not at:
                at=position(self.bound.origin,self.bound.size,areas)
            if at:
                self.panel=self.panel or Strip()
                self.panel.render(at,(task,line,*rows))
                if self.panel.paint_error is not None:
                    self._hide()
            else:
                self._hide()
        except Exception as error:
            self._hide()
            self.owner.ui_fault("窗外进度绘制",error,"窗外进度暂不可用，运行记录仍显示在助手侧栏。")

    def detach(self):
        """注销进度定时器和独立提示条。宿主窗口正在销毁时不再向它写入标题。"""
        tick,self.tick=self.tick,None
        try:
            if tick is not None:
                self.owner.root.after_cancel(tick)
        finally:
            self.state=self.bound=None
            self.feed.recent.clear()
            self._hide()

    def finish(self):
        """任务结束时回收进度展示。后台主窗口的标题归连接状态管理，不能冲掉停止和释放回执。"""
        self.detach()
        if not self.owner.desk.background:
            self.owner.root.title(self.title)
