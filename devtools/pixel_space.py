"""在调用线程验证画面坐标，不修改系统缩放、游戏或其他进程的显示设置。"""
from ctypes import WinDLL,c_int,c_void_p


class ThreadPixels:
    """绑定 Windows 用户界面的线程接口。构造时只读函数地址，具体动作由调用方决定。"""

    def __init__(self):
        """声明 Win32 指针大小和返回类型，避免在 64 位系统截断线程感知句柄。"""
        library=WinDLL("user32",use_last_error=True)
        self.get=library.GetThreadDpiAwarenessContext
        self.get.argtypes=[]
        self.get.restype=c_void_p
        self.level=library.GetAwarenessFromDpiAwarenessContext
        self.level.argtypes=[c_void_p]
        self.level.restype=c_int
        self.use=library.SetThreadDpiAwarenessContext
        self.use.argtypes=[c_void_p]
        self.use.restype=c_void_p

    def current(self):
        """将当前线程的感知句柄交给系统解析，返回 DPI_AWARENESS 枚举，失效时返回负值。"""
        return self.level(self.get())

    def use_monitor_space(self):
        """按 Windows SDK 约定请求逐显示器 V2 坐标，只影响当前线程，随后必须实际回读。"""
        self.use(c_void_p(-4))


def physical_pixels(api=None):
    """在 UI 或实际采集线程核对物理坐标。可传入测试替身，未获系统确认时返回假。"""
    try:
        interface=ThreadPixels() if api is None else api
        # Win32 的 DPI_AWARENESS_PER_MONITOR_AWARE 为 2，两代逐屏模式都可取得物理坐标。
        if interface.current()==2:
            return True
        interface.use_monitor_space()
        return interface.current()==2
    except (AttributeError,OSError):
        # 目标是现代 Windows。没有可验证的线程接口时仍可运行离线自检和计划编辑。
        return False
