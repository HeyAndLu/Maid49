"""核实本次执行桌面和原面板后，从系统任务栏切回唯一已运行的国服启动器。"""
import ctypes as ct
from ctypes import wintypes as wt
import os
import threading
import time
from modules.recovery import clicks
from uuid import UUID

from modules.control import desktop
from modules.background import desk_lease
from modules.control import session_guard


# 微软 UIAutomationClient.h 中 CUIAutomation8 和 IUIAutomation2。只访问本次执行桌面的任务栏。
_CLSID=UUID("e22ad333-b25f-460c-83d0-0581107395c9").bytes_le
_IID=UUID("34723aff-0c9d-49d0-9896-7ab52df8cd8a").bytes_le
# 必须取得明确的 IUIAutomationInvokePattern，不能把任意 IUnknown 指针当成可调用的按钮。
_INVOKE=UUID("fb377fbe-8ea6-46d5-9c73-6499642d3059").bytes_le
_PTR=ct.c_void_p
_OUT=ct.POINTER(_PTR)
# 本机简体系统实见的单一运行窗口，不以固定图标、分组或相似名称代替。
_RUNNING="SilverPalace Launcher - 1 个运行窗口"
_APP_ID="silverpalacelauncher"
# 预备阶段最多核对本分身运行列表的 128 个元素，等待上限 5 秒。最终交接保留 300 毫秒。
_LIMIT=128
_PREPARE=5.
_HANDOFF=.3
# 有些系统提供方会在调用或释放接口时停顿。未结束前本执行端不再开第二个查询线程。
_IN_FLIGHT=threading.Lock()


class _Unavailable(Exception):
    """没有唯一合格的运行按钮或系统查询失败。只退出本次申请。"""


def _method(obj,index,*params):
    """按微软接口声明返回本模块固定的调用。index 从 IUnknown 第 0 项起算，params 指定其余参数类型。"""
    if not obj.value:
        raise _Unavailable
    address=ct.cast(obj,ct.POINTER(ct.POINTER(_PTR))).contents[index]
    if not address:
        raise _Unavailable
    # 第 2 项 Release 返回 ULONG 引用数，其余使用的接口方法均返回 HRESULT。
    return ct.WINFUNCTYPE(ct.c_ulong if index==2 else ct.c_long,_PTR,*params)(address)


def _number(item,index,kind=ct.c_int):
    """从指定接口读取整数。按 SDK 的 kind 区分属性与无符号超时值，失败时禁止使用默认值。"""
    result=kind()
    if _method(item,index,ct.POINTER(kind))(item,ct.byref(result))!=0:
        raise _Unavailable
    return result.value


def _label(item,index):
    """仅读取运行按钮的标识或匹配项目的名称，用完释放 BSTR，不写入日志。"""
    value=_PTR()
    try:
        if _method(item,index,_OUT)(item,ct.byref(value))!=0:
            raise _Unavailable
        return ct.wstring_at(value) if value.value else ""
    finally:
        if value.value:
            free=ct.WinDLL("oleaut32").SysFreeString
            free.argtypes=(_PTR,)
            free.restype=None
            free(value)


def _listing(pid):
    """返回同一外壳进程的唯一可见运行列表句柄。排除通知区、菜单和其他任务栏。"""
    gui=desktop.gui
    bar=gui.FindWindow("Shell_TrayWnd",None)
    if (not bar or not gui.IsWindowVisible(bar) or
            desktop.win32process.GetWindowThreadProcessId(bar)[1]!=pid):
        raise _Unavailable
    found=[]

    def collect(hwnd,unused):
        """按类名、可见性和进程筛选，不读取其他窗口标题。"""
        if (gui.GetClassName(hwnd)=="MSTaskListWClass" and gui.IsWindowVisible(hwnd)
                and desktop.win32process.GetWindowThreadProcessId(hwnd)[1]==pid):
            found.append(hwnd)
        return True

    gui.EnumChildWindows(bar,collect,None)
    if len(found)!=1:
        raise _Unavailable
    return found[0]


def _candidate(handles,client,listing,active):
    """在已核实的列表里只查一个启动器项。handles 记录要释放的接口，active 在每轮复核时限和停止。"""
    root,condition,items=_PTR(),_PTR(),_PTR()
    handles.extend((root,condition,items))
    # IUIAutomation 前 3 项为 IUnknown。第 6、21 项为 ElementFromHandle 和 CreateTrueCondition。
    if (_method(client,6,wt.HWND,_OUT)(client,listing,ct.byref(root))!=0 or
            _method(client,21,_OUT)(client,ct.byref(condition))!=0 or not condition.value):
        raise _Unavailable
    active()
    # IUIAutomationElement.FindAll 第 6 项。TreeScope_Descendants=4，只遍历列表的子孙控件。
    if _method(root,6,ct.c_int,_PTR,_OUT)(root,4,condition,ct.byref(items))!=0:
        raise _Unavailable
    count=_number(items,3)  # IUIAutomationElementArray 第 3、4 项为长度和按序号取元素。
    if not 0<count<=_LIMIT:
        raise _Unavailable
    result=None
    for index in range(count):
        active()
        item=_PTR()
        handles.append(item)
        if _method(items,4,ct.c_int,_OUT)(items,index,ct.byref(item))!=0:
            raise _Unavailable
        # 第 29 项为 CurrentAutomationId。其它项目的标题与内容都不读取。
        if _APP_ID in _label(item,29).casefold():
            if result is not None:
                raise _Unavailable
            result=item
    if result is None:
        raise _Unavailable
    return result


def _same(item,pid):
    """核实同一外壳、单一运行窗口、启用且未离屏。编号依次对应进程、名称、标识、可用和离屏属性。"""
    return (_number(item,20)==pid and _label(item,23)==_RUNNING and
            _APP_ID in _label(item,29).casefold() and _number(item,28)==1 and _number(item,38)==0)


def request(pid,stop,check,authorize,eligible,*,console=None,log=None):
    """按外壳 pid 核对已运行的启动器。原线程检查 stop、check 和 authorize，提交线程再查 eligible。

    返回含实际提交刻度的元组或假。提交不代表已切回，迟到的查询不能在撤销后获得许可。
    """
    lease=session_guard.desk
    def current():
        """主端只接受本次主动发起的新任务。分身仍要求原连接和执行桌面，绝不回落到主端。"""
        if session_guard.desk is not lease:
            return False
        if console is None:
            return lease is not None and lease.alive() and not desk_lease.is_console()
        return (lease is None and desk_lease.is_console() and desk_lease._session(os.getpid())==console
                and session_guard.emergency_ready(stop))

    if not current():
        return False
    if lease is not None:
        lease.check()
    desk_lease.require_here(pid)
    ready,allow,ended=threading.Event(),threading.Event(),threading.Event()
    revoked,submitted=threading.Event(),threading.Event()
    # 只记录本次提交的系统毫秒刻度。与输入时间同源，调用线程用它限制切换交接区间。
    issued=[]
    failed=threading.Event()
    gate=threading.Lock()
    until=time.monotonic()+_PREPARE
    expires=0.

    def active():
        """每组系统查询前核对同一执行桌面、原停止事件及准备时限。"""
        if revoked.is_set() or stop.is_set() or not current() or time.monotonic()>=until:
            raise _Unavailable

    def worker():
        """在独立的多线程单元中准备一次切换。系统回调延迟不阻塞界面、原启动看护或 F9。"""
        handles=[]
        initialized=False
        try:
            active()
            listing=_listing(pid)
            ole=ct.WinDLL("ole32")
            ole.CoInitializeEx.argtypes=(_PTR,wt.DWORD)
            ole.CoInitializeEx.restype=ct.c_long
            ole.CoCreateInstance.argtypes=(_PTR,_PTR,wt.DWORD,_PTR,_OUT)
            ole.CoCreateInstance.restype=ct.c_long
            ole.CoUninitialize.argtypes=()
            ole.CoUninitialize.restype=None
            # COINIT_MULTITHREADED=0。S_OK 或 S_FALSE 都需要配对执行一次 CoUninitialize。
            if ole.CoInitializeEx(None,0) not in (0,1):
                raise _Unavailable
            initialized=True
            clsid=ct.create_string_buffer(_CLSID)
            iid=ct.create_string_buffer(_IID)
            client=_PTR()
            handles.append(client)
            # CLSCTX_INPROC_SERVER=1。只接受可配置超时的系统接口。
            if ole.CoCreateInstance(ct.byref(clsid),None,1,ct.byref(iid),ct.byref(client))!=0:
                raise _Unavailable
            # IUIAutomation2 第 61、63 项限制连接和单次调用为 1、2 秒。主线程另有总准备时限。
            # 第 60、62 项读回实际毫秒数。不可设置或系统未采用时保留原界面，不提交切换。
            if (_method(client,61,wt.DWORD)(client,1000)!=0 or _method(client,63,wt.DWORD)(client,2000)!=0
                    or _number(client,60,wt.DWORD)!=1000 or _number(client,62,wt.DWORD)!=2000):
                raise _Unavailable
            item=_candidate(handles,client,listing,active)
            if not _same(item,pid):
                return
            active()
            # 第 14 项 GetCurrentPatternAs，10000 对应 UIA_InvokePatternId。接口类型不匹配时不调用。
            iid_invoke=ct.create_string_buffer(_INVOKE)
            invoke=_PTR()
            handles.append(invoke)
            if _method(item,14,ct.c_int,_PTR,_OUT)(item,10000,ct.byref(iid_invoke),ct.byref(invoke))!=0:
                raise _Unavailable
            call=_method(invoke,3)  # IUIAutomationInvokePattern.Invoke，只提交一次。
            if not _same(item,pid) or listing!=_listing(pid):
                return
            active()
            ready.set()
            if not allow.wait(max(0.,until-time.monotonic())):
                return
            active()
            # 在交接时再确认唯一项目、分身前台和实际输入。耗时的系统调用全留在锁外。
            if time.monotonic()>=expires or not _same(item,pid):
                return
            try:
                if not eligible():
                    return
            except Exception:
                # 这里已经进入实际窗口、桌面和进程资格检查。系统异常不能降格成按钮没找到。
                failed.set()
                raise
            with gate:
                active()
                if time.monotonic()>=expires:
                    return
                # 与撤销互斥。从此处起即使系统没有回报也按已提交处理，不允许补发。
                issued.append(desk_lease._ticks())
                submitted.set()
            # 交接后仅记录调用结果。异步回执失败也必须保留已提交标志。
            if call(invoke)!=0 and log is not None:
                clicks.channel_failed(RuntimeError("任务栏入口未回报成功"),log)
        except Exception as error:
            # 线程内的未知故障不能变成“没找到按钮”。已提交时只能交由原看护核实结果。
            if not isinstance(error,(_Unavailable,OSError,desktop.pywintypes.error)):
                failed.set()
            if log is not None:
                clicks.channel_failed(error,log)
            # 不会凭系统返回值认定成功，也不因回执延迟重发动作。
            return
        finally:
            try:
                for obj in reversed(handles):
                    if obj.value:
                        try:
                            _method(obj,2)(obj)  # IUnknown.Release 在原线程逆序释放。
                        except Exception as error:
                            if log is not None:
                                clicks.channel_failed(error,log)
            finally:
                try:
                    if initialized:
                        ole.CoUninitialize()
                except Exception as error:
                    if log is not None:
                        clicks.channel_failed(error,log)
                finally:
                    ended.set()
                    _IN_FLIGHT.release()

    thread=threading.Thread(target=worker,daemon=True,name="阿芙 · 切回已运行的启动器")
    if not _IN_FLIGHT.acquire(blocking=False):
        return False
    try:
        thread.start()
    except Exception as error:
        _IN_FLIGHT.release()
        if log is not None:
            clicks.channel_failed(error,log)
        if not isinstance(error,RuntimeError):
            raise
        return False
    try:
        # 最多每 25 毫秒复查启动看护。超时、抛错和提前返回都必须经过同一个撤销点。
        while not ready.wait(.025):
            check()
            if ended.is_set() or time.monotonic()>=until:
                if failed.is_set():
                    raise RuntimeError("任务栏查询异常，未授权切换")
                return False
        check()
        if ended.is_set() or time.monotonic()>=until or not authorize():
            return False
        check()
        expires=min(until,time.monotonic()+_HANDOFF)
        allow.set()
        while not submitted.wait(.025):
            # 尚未交付时维持原输入看护。提交与这次核对互斥，避免系统切换的输入变化早于调用方接棒。
            with gate:
                if submitted.is_set():
                    break
                check()
            if ended.is_set() or time.monotonic()>=expires:
                break
    finally:
        # 不等 Invoke 返回。撤回尚未交付的许可，同时唤醒正在等候的查询线程。
        with gate:
            revoked.set()
            allow.set()
    if submitted.is_set():
        return tuple(issued)
    if failed.is_set():
        raise RuntimeError("任务栏切换核实异常，未提交")
    return False
