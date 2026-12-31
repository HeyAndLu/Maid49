"""从本机已验收的 Windows Python 组装便携运行环境。不联网、不安装、不修改系统目录。"""
from __future__ import annotations

import base64
import hashlib
from importlib import metadata
import ntpath
from pathlib import Path
import platform
import sys

from modules.management.orchestration import version_info


# 从本次使用的解释器及其安装记录核实。仅在开发构建时读取，运行时不接触开发环境。
VERSION=version_info.WINDOWS
BASE=Path(__file__).resolve().parents[1]/"dist"
NAME=f"49号女仆-{VERSION}"
DEST=BASE/NAME
EVIDENCE=BASE/"验收"
RUNTIME=DEST/"运行环境"
PYTHON=Path(sys.base_prefix)
SITE=PYTHON/"Lib"/"site-packages"
# 仅限实际加载的库和声明依赖，绝不扫描用户的个人脚本、环境文件或其他站点目录。
PIN={"numpy":"2.5.2","Pillow":"12.3.0","opencv-python":"5.0.0.93","mss":"10.2.0",
     "pywin32":"312","rapidocr-onnxruntime":"1.2.3","onnxruntime":"1.28.0",
     "pyclipper":"1.4.0","shapely":"2.1.2","PyYAML":"6.0.3","six":"1.17.0",
     "packaging":"26.3","flatbuffers":"25.12.19","protobuf":"7.35.1"}
# 路径由 python314._pth 限定。不开启 site，不解释外部 .pth、用户定制模块或 PYTHONPATH。
SEARCH=(".", "DLLs", "Lib", r"Lib\site-packages", r"Lib\site-packages\win32",
        r"Lib\site-packages\win32\lib", r"Lib\site-packages\pywin32_system32")
# 保留启动器看护、窗口互斥所需的事件对象接口。公开版不再读取 Windows 事件日志。
WIN_EXT={"win32api","win32crypt","win32event","win32security","win32process",
         "win32gui","_win32sysloader","win32con","pywintypes","winerror","servicemanager"}
META={"metadata","wheel","authors","authors.txt","copyright","notice","copying"}
SKIP={"__pycache__","tests","test","testing_data","benchmarks","examples","samples","demo","demos"}


def check_name(name):
    """检查清单中的原始相对文件名，禁止 Windows 保留名、路径跳转和隐式规范化。"""
    if (not isinstance(name,str) or "\\" in name or ":" in name
            or any(part in ("",".","..") or ntpath.isreserved(part) for part in name.split("/"))):
        raise ValueError("便携包包含无效文件名")


def secure_bytes(path,base):
    """仅从已核实目录读普通文件，返回原始字节，拒绝链接、跳转或范围外来源。"""
    if (not path.is_absolute() or not path.is_relative_to(base) or ".." in path.parts or path.resolve()!=path
            or path.is_symlink() or not path.is_file()):
        raise ValueError(f"来源路径异常 {path}")
    return path.read_bytes()


def create(path,content):
    """只新增指定版本目录内的文件或验收证据。重复执行只复核相同字节，绝不覆盖已有成果。"""
    if (not path.is_absolute() or ".." in path.parts or path.resolve()!=path or path.is_symlink()
            or not (path.is_relative_to(DEST) or path.parent in (BASE,EVIDENCE))):
        raise ValueError(f"目标不在本版目录 {path}")
    path.parent.mkdir(exist_ok=True,parents=True)
    if path.exists():
        if path.stat().st_nlink!=1 or secure_bytes(path,BASE)!=content:
            raise FileExistsError(f"已有不同内容，保留原文件 {path}")
    else:
        with path.open("xb") as out:
            if out.write(content)!=len(content):
                raise IOError(f"未完整写入 {path}")
    return len(content)


def keep(name,file):
    """按 wheel 中的相对路径选择必要文件和许可原文。排除控制台入口、视频编解码与测试文件。"""
    folders=file.parts
    low=file.name.lower()
    if not folders or ".." in folders or file.anchor or low.endswith((".pyc",".pyo")):
        return False
    if folders[0].endswith(".dist-info"):
        return "licenses" in folders or low.startswith("license") or low in META
    if SKIP.intersection(folders):
        return False
    if low.startswith(("license","thirdparty","notice","copying","copyright")):
        return True
    if name=="pywin32":
        if folders[0]=="pywin32_system32":
            return low=="pywintypes314.dll"
        return (folders[0]=="win32" and file.stem in WIN_EXT and file.suffix in (".py",".pyd")
                and (len(folders)==2 or folders[1]=="lib"))
    if name=="onnxruntime" and len(folders)>=3 and folders[1]!="capi":
        return False
    if name=="opencv-python" and ("ffmpeg" in low or "data" in folders):
        return False
    # 数据只接受当前模型和库的资源文件，不包含任何会执行的批处理或构建产物。
    return file.suffix.lower() in {".py",".pyd",".dll",".onnx",".yaml",".yml",".txt",".json",".pem",".dat"}


# 可选的离线材料。只接受已公开并固定摘要的旧发行包，不安装或导入其中的库。
PUBLIC_ZIP_SHA = "e83eea912018746ae1a5e93a50425b4f30959d0488155fea46b53532467ad3cf"
PUBLIC_PIL_SHA = "b278431cbaa3101b42ed0a5cfd251fd4d5ab42ceadb5a87757afb447b36796a2"
PUBLIC_ICON_SHA = "e6aeb4a1511904f1c9ac62805398ecc0170154b468244d55e844f6e558926795"
PRIOR_PIL = None
PRIOR_ICON = None


def local_material(path, size, expected):
    """读取用户明确指定的普通文件。先限固定盘和字节数，再核对同一份内存数据。"""
    import ctypes
    import os
    import stat
    if (not path.is_absolute() or len(path.drive)!=2 or path.drive[1]!=":" or
            ctypes.windll.kernel32.GetDriveTypeW(str(path.anchor))!=3 or
            any(os.path.isreserved(x) or x in (".","..") for x in path.parts[1:])):
        raise ValueError("构建材料必须为本机固定盘绝对路径")
    for folder in reversed(path.parents):
        state=folder.lstat()
        if not stat.S_ISDIR(state.st_mode) or state.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("构建材料目录不可重定向")
    info=path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or info.st_size!=size or
            info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT or path.resolve()!=path):
        raise ValueError("构建材料类型、链接或大小不符")
    with path.open("rb") as stream:
        if not os.path.samestat(info,os.fstat(stream.fileno())):
            raise ValueError("构建材料已被替换")
        data=stream.read(size+1)
    if len(data)!=size or hashlib.sha256(data).hexdigest()!=expected:
        raise ValueError("构建材料摘要不符")
    return data


def use_public_pillow(bundle):
    """核验 Beta 7 公开 ZIP，仅读同版 Pillow、许可及公开几何图标，不解压执行。"""
    import json
    import stat
    from io import BytesIO
    from zipfile import ZipFile
    global PRIOR_PIL, PRIOR_ICON
    if PIN["Pillow"]!="12.3.0" or PRIOR_PIL is not None:
        raise ValueError("Pillow 版本或材料选择有变化")
    raw=local_material(bundle,95_145_514,PUBLIC_ZIP_SHA)
    prefix="运行环境/Lib/site-packages/"
    allowed=(prefix+"PIL/",prefix+"pillow-12.3.0.dist-info/")
    selected={}
    details={}
    icon=None
    seen=set()
    with ZipFile(BytesIO(raw)) as z:
        for member in z.infolist():
            name=member.filename
            top,_,key=name.partition("/")
            check_name(key)
            if (top!="49号女仆-0.8.0.7" or name!=member.orig_filename or key.casefold() in seen or
                    stat.S_IFMT(member.external_attr >> 16) not in (0,stat.S_IFREG) or
                    member.external_attr & (stat.FILE_ATTRIBUTE_REPARSE_POINT|stat.FILE_ATTRIBUTE_DIRECTORY)):
                raise ValueError("公开 ZIP 成员异常")
            seen.add(key.casefold())
            if key=="程序/assets/maid49.ico":
                icon=z.read(member)
            elif key.startswith(allowed):
                data=z.read(member)
                selected[key]=data
                details[key]=[len(data),hashlib.sha256(data).hexdigest()]
    signature=json.dumps(details,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode("utf-8")
    if (len(seen)!=1344 or len(selected)!=108 or hashlib.sha256(signature).hexdigest()!=PUBLIC_PIL_SHA or
            prefix+"pillow-12.3.0.dist-info/licenses/LICENSE" not in selected or
            not icon or len(icon)!=406134 or hashlib.sha256(icon).hexdigest()!=PUBLIC_ICON_SHA):
        raise ValueError("Pillow、许可或几何图标与公开发行件不一致")
    PRIOR_PIL,PRIOR_ICON=selected,icon


def check_public_pillow(hashes):
    """构建和成品复核均比对所有 Pillow 成员、许可与图标，不信任同包自报的摘要。"""
    if PRIOR_PIL is None:
        return
    pre="运行环境/Lib/site-packages/"
    found={k:v for k,v in hashes.items() if k.startswith((pre+"PIL/",pre+"pillow-"))}
    if (found!={k:hashlib.sha256(v).hexdigest() for k,v in PRIOR_PIL.items()} or
            hashes.get("程序/assets/maid49.ico")!=PUBLIC_ICON_SHA):
        raise ValueError("Pillow 成员、许可或图标与公开发行输入不符")


def wheel_files(name,version):
    """按当前安装记录筛选内容并复核文件校验值，返回打包相对路径和原字节。"""
    if name=="Pillow" and PRIOR_PIL is not None:
        if version!="12.3.0":
            raise ValueError("Pillow 与锁定版本不符")
        for key,data in sorted(PRIOR_PIL.items()):
            yield Path(key.removeprefix("运行环境/")),data
        return
    dist=metadata.distribution(name)
    if dist.version!=version or not dist.files or Path(dist.locate_file("")).resolve()!=SITE:
        raise RuntimeError(f"{name} 版本或位置变化，请重新验收")
    for record in dist.files:
        item=Path(str(record))
        if not keep(name,item):
            continue
        data=secure_bytes(SITE/item,SITE)
        if record.hash is None or record.hash.mode!="sha256":
            raise RuntimeError(f"安装清单没有文件校验值 {item}")
        digest=base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode("ascii").rstrip("=")
        if digest!=record.hash.value or len(data)!=record.size:
            raise RuntimeError(f"安装文件与本地记录不符 {item}")
        # Win32 扩展加载时先查找解释器本身的目录，直接放在同一目录，避免依赖全局 PATH。
        if item.name=="pywintypes314.dll":
            yield Path(item.name),data
        else:
            yield Path("Lib/site-packages")/item,data


def runtime_files():
    """按预先限定的机器架构、解释器版本、标准库和所需包枚举全部运行文件。"""
    if (sys.version_info[:3]!=(3,14,7) or platform.machine()!="AMD64" or sys.platform!="win32"
            or sys.prefix!=sys.base_prefix or not sys.flags.isolated):
        raise RuntimeError("请用已验收的 Windows x64 Python 3.14.7 和 -IB 启动构建")
    # 随包提供解释器自带的运行文件。识字和图像库还需要的微软系统组件由启动时核对，
    # 不从开发电脑的系统目录复制 DLL，也不在玩家电脑自动安装任何组件。
    for filename in ("python.exe","pythonw.exe","python314.dll","python3.dll","vcruntime140.dll",
                     "vcruntime140_1.dll","LICENSE.txt"):
        yield Path(filename),secure_bytes(PYTHON/filename,PYTHON)
    for path in sorted((PYTHON/"DLLs").iterdir()):
        if path.suffix in (".pyd",".dll") and not path.name.startswith("_remote_debugging"):
            yield path.relative_to(PYTHON),secure_bytes(path,PYTHON)
    # Tk/Tcl 9 的初始化脚本保存在上方的两个 DLL 内。保留 tkinter 和编码表的正常目录结构。
    # 排除 pip、教学演示和调试工具，避免把本机开发环境装入成品。
    for folder in sorted((PYTHON/"Lib").iterdir()):
        if folder.name in SKIP|{"site-packages","ensurepip","idlelib","turtledemo","venv","_pyrepl"}:
            continue
        for path in sorted(folder.rglob("*.py")) if folder.is_dir() else (folder,):
            part=path.relative_to(PYTHON)
            if path.suffix==".py" and not SKIP.intersection(part.parts) and path.name not in ("sitecustomize.py","usercustomize.py"):
                yield part,secure_bytes(path,PYTHON)
    for name,version in PIN.items():
        yield from wheel_files(name,version)
    yield Path("python314._pth"),("\n".join(SEARCH)+"\n").encode("ascii")


def assemble(*,verify_only=False):
    """预查所有来源并统计容量。正式组装仅写固定目录，返回相对文件名与 SHA-256。"""
    hashes={}
    total=0
    # 核齐依赖后才落第一份文件。某个后置库变化时，避免留下不完整的解释器目录。
    files=list(runtime_files())
    for name,data in files:
        key=name.as_posix()
        check_name(key)
        if key in hashes or name.is_absolute() or ".." in name.parts:
            raise ValueError(f"重复或无效的运行库路径 {name}")
        hashes[key]=hashlib.sha256(data).hexdigest()
        total+=len(data)
    # 启动检查依赖 ctypes，界面依赖 Tk/Tcl 9，父进程看护依赖 Win32 事件对象。
    # 当前识字引擎使用检测、方向和识别三个模型。任何一项缺失都不能继续出包。
    required={"DLLs/_ctypes.pyd","DLLs/_tkinter.pyd","DLLs/tcl90.dll","DLLs/tcl9tk90.dll",
              "Lib/sysconfig/__init__.py","Lib/ctypes/__init__.py","Lib/tkinter/__init__.py",
              "pywintypes314.dll","Lib/site-packages/win32/win32event.pyd"}
    if not required.issubset(hashes) or len([n for n in hashes if n.endswith(".onnx")])!=3:
        raise RuntimeError("启动组件、文字识别模型或 Win32 运行库不完整")
    if not verify_only:
        for name,data in files:
            create(RUNTIME/name,data)
    print("已核对运行库",len(hashes),"个文件",round(total/1024**2,2),"MiB",RUNTIME)
    return hashes
