"""主桌面和分身共用的 1080p 窗口启动选项。只有阿芙新开游戏前可写入已核实的显示字段。"""
from contextlib import contextmanager
import ctypes as ct
from ctypes import wintypes
import json
import msvcrt
import os
from pathlib import Path
import re
import stat

from modules.control import safety
from modules.management.resources import state_paths


_SECTION=b"[/Script/Engine.GameUserSettings]"
_TARGET={b"ResolutionSizeX":b"1920",b"ResolutionSizeY":b"1080",b"FullscreenMode":b"2"}
# 国服图像菜单实测，窗口 1920×1080 对应 12，1280×800 对应 21。全屏分辨率另存，不改。
_WINDOW_INDEX=12
_MAX=256*1024  # 三个本地配置各自的读取上限，避免把异常大文件当设置。


class Busy(OSError):
    """游戏配置被占用，尚未开始写入，允许稍后从头读取。"""


class Unavailable(ValueError):
    """游戏未生成可核实的显示字段，保留原值，沿用官方启动和真实客户区检查。"""


def preference():
    """启动时重新读取同一本机偏好，未勾选过时关闭。两端不依赖对方进程的旧快照。"""
    return safety._switch(state_paths.preference_path(state_paths.WINDOW_PREF),False)


def save_preference(enabled):
    """只持久化界面开关，和游戏启动互斥。取消勾选不会改回以前的游戏分辨率。"""
    from modules.control import desktop
    if type(enabled) is not bool:
        raise ValueError("窗口偏好只能为开或关")
    with desktop.exclusive():
        if preference()!=enabled:
            path=state_paths.preference_path(state_paths.WINDOW_PREF)
            state_paths.append(path,b"true\n" if enabled else b"false\n",safety.LIMIT)
        if preference()!=enabled:
            raise RuntimeError("未确认保存 1080p 启动偏好")
    return enabled


def _file(client):
    """从正式进程路径向上找到 SilverPalace 目录，不接受配置文件路径或其它游戏。"""
    client=Path(client)
    if (not client.is_absolute() or len(client.parts)<5 or client.resolve(strict=True)!=client
            or tuple(part.casefold() for part in client.parts[-4:])!=
            ("silverpalace","binaries","win64","silverpalaceclient-win64-shipping.exe")):
        raise RuntimeError("无法确认原游戏安装位置，未更改显示设置")
    return client.parents[2]/"Saved"/"Config"/"WindowsClient"/"GameUserSettings.ini"


def _ini(source):
    """仅替换引擎设置节中唯一的宽、高、模式数值。其它节、确认值、HDR、编码和空格保持不变。"""
    if not 0<len(source)<=_MAX or b"\0" in source:
        raise ValueError("游戏显示配置格式不受支持")
    lines=source.splitlines(keepends=True)
    found=set()
    active=seen=False
    for index,line in enumerate(lines):
        heading=line.removeprefix(b"\xef\xbb\xbf").strip()
        if heading.startswith(b"["):
            active=heading==_SECTION
            if active and seen:
                raise ValueError("游戏显示设置节重复")
            seen=seen or active
            continue
        if not active:
            continue
        key=line.split(b"=",1)[0].strip()
        if key.lower() not in {k.lower() for k in _TARGET}:
            continue
        hit=re.fullmatch(rb"([ \t]*\w+[ \t]*=[ \t]*)([0-9]{1,5})([ \t]*(?:\r?\n)?)",line)
        if key not in _TARGET or key in found or not hit or (key==b"FullscreenMode" and hit[2] not in (b"0",b"1",b"2")):
            raise ValueError("游戏窗口字段重复或值无效")
        found.add(key)
        lines[index]=hit[1]+_TARGET[key]+hit[3]
    if found!=_TARGET.keys():
        raise ValueError("游戏尚未生成完整的窗口设置，未修改")
    return b"".join(lines)


@contextmanager
def _exclusive(path):
    """只打开现存的本地普通文件，不跟随链接；读、比对、写和回读共享同一独占句柄。"""
    try:
        if not path.is_absolute() or path.resolve(strict=True)!=path or path.drive.startswith("\\"):
            raise RuntimeError("游戏配置路径被重定向")
        meta=path.lstat()
    except FileNotFoundError:
        raise Unavailable("请先由游戏生成显示设置") from None
    if not stat.S_ISREG(meta.st_mode) or meta.st_nlink!=1 or meta.st_file_attributes&stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise RuntimeError("游戏配置文件身份异常")
    # 仅可选的显示适配需要这份内容。未动文件时与 apply 的长度复核走同一保留原值分支。
    if not 0<meta.st_size<=_MAX:
        raise Unavailable("游戏显示配置长度异常")
    kernel=ct.WinDLL("kernel32",use_last_error=True)
    create=kernel.CreateFileW
    create.argtypes=(wintypes.LPCWSTR,wintypes.DWORD,wintypes.DWORD,wintypes.LPVOID,
                     wintypes.DWORD,wintypes.DWORD,wintypes.HANDLE)
    create.restype=wintypes.HANDLE
    # GENERIC_READ | GENERIC_WRITE，无共享，OPEN_EXISTING，禁止解析最终目标的重解析点。
    h=create(str(path),wintypes.DWORD(0xC0000000),0,None,3,0x00200000,None)
    if h==ct.c_void_p(-1).value:
        error=ct.get_last_error()
        if error in (32,33):  # Windows 共享冲突、区域锁冲突，仅在尚未写入时重试。
            raise Busy("游戏正在保存显示设置")
        raise Unavailable("无法独占读取游戏窗口设置")
    try:
        fd=msvcrt.open_osfhandle(h,os.O_RDWR|os.O_BINARY)
    except BaseException:
        kernel.CloseHandle(wintypes.HANDLE(h))
        raise
    with os.fdopen(fd,"r+b",buffering=0) as f:
        current=os.fstat(fd)
        if not os.path.samestat(meta,current) or current.st_nlink!=1:
            raise RuntimeError("游戏配置在打开期间变化")
        if not 0<current.st_size<=_MAX:
            raise Unavailable("游戏显示配置长度异常")
        yield f


def _unique(pairs):
    """拒绝重名 JSON 字段，避免读到一种含义写入另一处。"""
    obj=dict(pairs)
    if len(obj)!=len(pairs):
        raise ValueError("本地显示设置存在重复项")
    return obj


def _number(raw,pattern,value,wanted):
    """只替换已按 JSON 层级确认的唯一十进制数，不重排文件，不创建不存在的字段。"""
    hits=list(re.finditer(pattern,raw))
    if (type(value) is not int or len(hits)!=1 or int(hits[0][1])!=value
            or not 0<=value<=99):
        raise ValueError("游戏显示档位无法唯一核对")
    start,end=hits[0].span(1)
    return raw[:start]+str(wanted).encode("ascii")+raw[end:]


def _common(raw):
    """只认 GameSetting 的本机显示模式及可选窗口档位。全屏切回后游戏可能省去 100003。"""
    data=json.loads(raw,object_pairs_hook=_unique)
    controls=[]
    for area in data:
        if area.get("system")!="GameSetting":
            continue
        for rev in area["versions"]:
            for block in rev["params"]:
                if block.get("param")!="LocalCommonSetting":
                    continue
                for group in block["paramValue"]:
                    options=group.get("setting_list")
                    if type(options) is dict and "100002" in options:
                        controls.append(options)
    if len(controls)!=1:
        raise ValueError("无法定位唯一的游戏显示模式")
    options=controls[0]
    mode=options["100002"]["value"]
    if mode not in (1,2):
        raise ValueError("未识别游戏显示模式")
    changed=_number(raw,rb'"100002"\s*:\s*\{\s*"value"\s*:\s*([12])\s*\}',mode,2)
    if "100003" in options:
        changed=_number(changed,rb'"100003"\s*:\s*\{\s*"value"\s*:\s*([0-9]{1,2})\s*\}',
                        options["100003"]["value"],_WINDOW_INDEX)
    return changed


def _graphics(raw):
    """只更新根对象的窗口分辨率。游戏会在退出图像设置页之前单独保存这一项。"""
    doc=json.loads(raw,object_pairs_hook=_unique)
    return _number(raw,rb'"WindowedResolution"\s*:\s*([0-9]{1,2})(?=\s*[,}])',
                   doc["WindowedResolution"],_WINDOW_INDEX)


def _write(file,before,after):
    """等长时仅写有变化的字节段。长度改变时从首个差异处写到尾部，原句柄逐字节回读。"""
    if len(before)==len(after):
        spans=[]
        for index,(old,new) in enumerate(zip(before,after)):
            if old!=new:
                if spans and spans[-1][1]==index:
                    spans[-1]=(spans[-1][0],index+1)
                else:
                    spans.append((index,index+1))
    else:
        start=next((i for i,(a,b) in enumerate(zip(before,after)) if a!=b),min(len(before),len(after)))
        spans=[(start,len(after))]
    for start,end in spans:
        file.seek(start)
        if file.write(after[start:end])!=end-start:
            raise OSError("显示设置写入不完整")
    if len(before)!=len(after):
        file.truncate(len(after))
    os.fsync(file.fileno())
    file.seek(0)
    if file.read(_MAX+1)!=after:
        raise OSError("显示设置回读不一致")


def _commit(changes):
    """三文件都已锁定并校验。写入失败时在释放句柄前撤回本次已尝试的字段。"""
    attempted=[]
    try:
        for file,old,new in changes:
            attempted.append((file,old,new))
            _write(file,old,new)
    except BaseException as cause:
        failed=False
        for file,old,new in reversed(attempted):
            try:
                _write(file,new,old)
            except Exception:
                # 句柄失效也可能抛 ValueError。单份还原失败不能阻断其他已改文件的恢复。
                failed=True
        if failed:
            raise RuntimeError("显示设置未能完整恢复，请在游戏中核对显示模式和分辨率") from cause
        if not isinstance(cause,Exception):
            raise
        raise RuntimeError("固定 1080p 写入失败，已核实本次涉及的配置仍为原值") from cause


def apply(client,ready):
    """仅在调用方已核实新启动、安装位置和偏好后执行。返回是否写过，已有引导时不动配置。"""
    ini=_file(client)
    cache=ini.parents[2]/"LocalCache"
    with (_exclusive(ini) as engine, _exclusive(cache/"Common.json") as common,
          _exclusive(cache/"GraphicsQuality.json") as graphics):
        changes=[]
        for file,convert in ((engine,_ini),(graphics,_graphics),(common,_common)):
            raw=file.read(_MAX+1)
            if not 0<len(raw)<=_MAX or len(raw)!=os.fstat(file.fileno()).st_size:
                raise Unavailable("游戏显示配置长度异常")
            try:
                updated=convert(raw)
                if convert(updated)!=updated:
                    raise ValueError("窗口配置回读不一致")
            except (AttributeError,KeyError,TypeError,ValueError,RecursionError):
                raise Unavailable("未能核实当前版本的窗口设置") from None
            if updated!=raw:
                changes.append((file,raw,updated))
        if not ready():
            return None
        _commit(changes)
        return bool(changes)
