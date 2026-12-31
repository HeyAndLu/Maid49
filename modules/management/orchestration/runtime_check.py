"""在导入图像和文字识别模块之前检查 Windows 依赖，不启动游戏或安装组件。"""
import ctypes
import os
import sys
import sysconfig


# 与 Launcher.cs 的 RuntimeNoticeShown 一致。只有具体修复提示已经送达才返回此码。
EXIT_MISSING = 78
# Win32 的 LOAD_LIBRARY_SEARCH_SYSTEM32。只从系统目录解析这些固定的组件及其依赖，
# 避免把解压目录、当前工作目录或 PATH 中的同名文件当成系统组件。
SYSTEM32 = 0x00000800

# 按当前锁定版本的原生导入表分组。识字引擎还会用到 MSVCP140_1，
# 仅凭随包 Python 的 vcruntime140.dll 无法判断识字组件是否可用。
REQUIRED = (
    (
        ("msvcp140.dll", "msvcp140_1.dll"),
        "请从微软官网安装或修复 Visual C++ v14 可再发行组件，选择 x64 版。\n"
        "https://learn.microsoft.com/zh-cn/cpp/windows/latest-supported-vc-redist",
    ),
    (
        ("mf.dll", "mfplat.dll", "mfreadwrite.dll"),
        "图像识别需要 Windows 媒体组件。使用 N/KN 版 Windows 时，请在系统设置的"
        "“可选功能”中添加媒体功能包（Media Feature Pack）。其他版本请检查媒体功能是否已启用。\n"
        "\nhttps://support.microsoft.com/zh-cn/windows/experience/platform-variants/media-feature-pack-for-windows-n",
    ),
)


def _unavailable(name):
    """检查一份指定的系统 DLL。缺失、架构不匹配或依赖无法加载时返回真。"""
    try:
        # 按实际进程位数验证能否加载。只核对文件是否存在会漏掉损坏或缺少依赖的情况。
        ctypes.WinDLL(name, winmode=SYSTEM32)
    except OSError:
        return True
    return False


def _notify(message):
    """把中文修复说明发给源码终端或便携版窗口。无法显示时抛错，交由启动器报告。"""
    # 便携启动器可能继承一个不可见的标准错误句柄。它已传入自己的进程号，
    # 此时始终显示窗口，避免错误被写入不可见终端后启动器也不再提示。
    if sys.stderr is not None and not os.environ.get("MAID49_LAUNCHER_PID"):
        print(message, file=sys.stderr)
        return
    # pythonw.exe 没有控制台。独立显示错误，不依赖尚未导入的 Tk 和图像库。
    dialog = ctypes.WinDLL("user32.dll", winmode=SYSTEM32).MessageBoxW
    dialog.argtypes = (ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint)
    dialog.restype = ctypes.c_int
    # MB_ICONERROR，默认只显示“确定”。返回零表示系统未成功显示提示。
    if not dialog(None, message, "49号女仆 · 启动检查", 0x10):
        raise OSError("无法显示运行库修复提示")


def ready(*,notify=True):
    """在入口检查必要组件。仅自动投递由查看器报告失败，子桌面不阻塞在无人处理的提示框。"""
    # 按实际解释器的 Windows 架构核对，避免把 64 位 ARM 解释器当成 x64 版。
    if sys.platform != "win32" or sysconfig.get_platform() != "win-amd64":
        if notify:
            _notify("请使用 Windows x64 版系统和 x64 版 Python 解释器。")
        return False
    issues = []
    for names, advice in REQUIRED:
        missing = [name for name in names if _unavailable(name)]
        if missing:
            # 只显示本程序的固定文件名，不收集用户路径、账号和本机异常详情。
            issues.append("无法加载 " + "、".join(missing) + "。\n" + advice)
    if not issues:
        return True
    if notify:
        _notify("运行组件不完整，助手未启动。\n\n" + "\n\n".join(issues)
                + "\n\n请按系统提示完成修复后重新打开助手。请勿从第三方网站单独下载 DLL。")
    return False
