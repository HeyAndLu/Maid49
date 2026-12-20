"""49号女仆的可复核便携构建。默认只检查组成，正式发布需明确传入 --assemble。"""
import argparse
import ast
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from zipfile import ZIP_DEFLATED,ZipFile

SRC=Path(__file__).resolve().parents[1]
if str(SRC) not in sys.path:
    sys.path.insert(0,str(SRC))
from devtools import portable_runtime as rt,version_info


# 旧版曾加载的模块不能再经任何直接、间接或延迟导入回到运行包。
# 即使正式模块误导入本机验收脚本，也要在依赖检查阶段拒绝，不能随便携包发出。
EXCLUDED={"devtools.bridge","coffee","dpi","engine.recog","engine.score","engine.advise","engine.strategy",
          "devtools.case_trial","devtools.trial","devtools.ui_test","devtools.crash",
          # 退役模块即使经函数内部的延迟导入，也不能重新进入正式包。
          "devtools.studio","devtools.route","devtools.route_data","devtools.route_files","devtools.minimap",
          "devtools.locator","devtools.danger","devtools.training","devtools.yellow","devtools.red",
          "devtools.package_portable","devtools.portable_runtime"}
EXTERNAL={"PIL","cv2","numpy","mss","rapidocr_onnxruntime","onnxruntime","win32api","win32con",
          "win32crypt","win32gui","win32process","win32security","win32event","pywintypes"}
SOURCES={path.relative_to(SRC).with_suffix("").as_posix().replace("/",".").removesuffix(".__init__"):path
         for folder in (SRC,SRC/"devtools",SRC/"engine") for path in folder.glob("*.py")}
EXE=rt.DEST/"49号女仆.exe"
# 归档和外置验收清单使用同一版本前缀。验收清单只供构建者复核，不放入玩家包。
ARCHIVE=rt.BASE/version_info.PLAYER
RECEIPT=rt.EVIDENCE/(rt.NAME+"-清单.json")
PAPERS=("红藤秘弈实战手册.html","requirements.txt","LICENSE","notices/来源.md","notices/silverpalace-auto-MIT.txt",
        "notices/0.7.0-独立实现.md","notices/运行库说明.md","notices/变更.md","notices/MODEL_LICENSES.md","notices/LICENSE-APACHE.txt","notices/第三方组件.md")


PAPERS += ('notices/原生许可/Expat-2.8.2.txt', 'notices/原生许可/LibTomMath.txt', 'notices/原生许可/mpdecimal-4.0.0.txt', 'notices/原生许可/OpenSSL-3.5.7.txt', 'notices/原生许可/OpenSSL-AUTHORS.txt', 'notices/原生许可/Tcl-9.0.4.txt', 'notices/原生许可/Tk-9.0.4.txt', 'notices/原生许可/XZ-5.2.5.txt', 'notices/原生许可/zlib-1.3.2.txt', 'notices/原生许可/zlib-ng-2.2.4.txt')


def digest(blob):
    """返回字节内容的 SHA-256，供程序和整个压缩包使用。"""
    return hashlib.sha256(blob).hexdigest()


def valid_digest(value):
    """检查值是否为完整的小写 SHA-256 十六进制串，每字节占两位。"""
    return isinstance(value,str) and len(value)==64 and all(c in "0123456789abcdef" for c in value)


def tree_folders(names):
    """按文件名推导唯一的目录树，拒绝同一路径的大小写别名以及文件与目录冲突。"""
    entries={}
    folders=set()
    for name in names:
        rt.check_name(name)
        parts=name.split("/")
        for depth in range(1,len(parts)+1):
            path="/".join(parts[:depth])
            is_folder=depth<len(parts)
            # 同一路径只能作为相同拼写的公共父目录重复出现。
            key=path.casefold()
            if key in entries and (not is_folder or entries[key]!=(path,True)):
                raise ValueError("便携包路径重复或冲突")
            entries[key]=(path,is_folder)
            if is_folder:
                folders.add(path)
    return folders


def excluded_module(name):
    """按完整模块名和各级包名判断是否属于历史实现、内部验收、回放或构建工具。"""
    # 除明确登记的旧模块外，同时限制常见的测试模块前缀和后缀，
    # 防止以后换一个文件名又被函数内的延迟导入带进便携版。
    name=name.casefold()
    if any(name==key or name.startswith(key+".") for key in EXCLUDED):
        return True
    return any(part in ("test","tests","trial","smoke","replay")
               or part.startswith(("test_","smoke_","replay_"))
               or part.endswith(("_test","_tests","_trial","_smoke","_replay"))
               for part in name.split("."))


def links(module,source):
    """扫描模块的全部导入节点，解析相对导入和函数内延迟导入，返回本地依赖集合。"""
    names=set()
    tree=ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node,ast.Import):
            names.update(item.name for item in node.names)
        elif isinstance(node,ast.ImportFrom):
            if node.level>1:
                raise ValueError("暂不允许跨包相对导入")
            prefix=module.rpartition(".")[0]+"." if node.level else ""
            parent=(prefix+(node.module or "")).strip(".")
            names.add(parent)
            for field in node.names:
                child=parent+"."+field.name
                # 本项目两个包的顶层只导入子模块。即使验收脚本已被移走，
                # 也要核对残留的 from ... import，不能到玩家启动时才发现依赖缺失。
                if parent in ("devtools","engine") or child in SOURCES or child in EXCLUDED:
                    names.add(child)
        elif isinstance(node,ast.Call):
            # 业务源码的导入可静态证明。动态执行或新的装载入口应先人工核对。
            target=getattr(node.func,"id",getattr(node.func,"attr",""))
            if target in ("__import__","import_module","exec","eval","run_path","run_module"):
                raise ValueError(f"检测到动态装载 {module} {target}")
    result=set()
    for name in names:
        first=name.partition(".")[0]
        if excluded_module(name):
            raise ValueError(f"禁止打包历史、测试或构建模块 {name}")
        if name in SOURCES:
            result.add(name)
            if "." in name:
                result.add(first)
        elif first not in sys.stdlib_module_names and first not in EXTERNAL:
            raise ValueError(f"出现未验收的模块 {module} → {name}")
    return result


def program():
    """从正式入口遍历依赖，仅保留用户可执行的代码。拒绝额外采样入口。"""
    output={}
    todo={"main"}
    visited=set()
    while todo:
        module=todo.pop()
        if module in visited:
            continue
        visited.add(module)
        path=SOURCES[module]
        key=path.relative_to(SRC).as_posix()
        data=rt.secure_bytes(path,SRC)
        source=data.decode("utf-8-sig")
        if module=="devtools.field" and ("def main(" in source or "def step(" not in source):
            raise ValueError("导航模块包含开发入口或缺少正式入口")
        if any(mark in source for mark in ("coffee.npz","engine/templates")):
            raise ValueError("检测到未授权素材")
        todo.update(links(module,source)-visited)
        compile(data,key,"exec")
        output[key]=data
    return dict(sorted(output.items()))


def package_sources():
    """编译无源码模块，打包声明和使用说明，不封装程序源码。"""
    import importlib.util
    from importlib._bootstrap_external import _code_to_hash_pyc
    for name,data in program().items():
        code=compile(data,name,"exec",dont_inherit=True,optimize=0)
        # 与随包解释器使用同版字节码。保留断言，路径只写公开树内的相对文件名。
        yield "程序/"+name+"c",bytes(_code_to_hash_pyc(code,importlib.util.source_hash(data),checked=False))
    for paper in PAPERS:
        yield "程序/"+paper,rt.secure_bytes(SRC/paper,SRC)
    yield "使用说明.md",rt.secure_bytes(SRC/"使用说明.md",SRC)


def launcher():
    """用系统自带的 C# 编译器生成 x64 桌面入口，使用本版代码，不启用管理员要求。"""
    # C# 的程序集版本在编译期生效。拒绝把旧启动器标记的新包分发给玩家。
    declaration=rt.secure_bytes(SRC/"Launcher.cs",SRC).decode("utf-8-sig")
    for attr,expected in (("AssemblyVersion",rt.VERSION),("AssemblyFileVersion",rt.VERSION),
                          ("AssemblyInformationalVersion",version_info.PRODUCT)):
        if declaration.count(f'[assembly: {attr}("{expected}")]')!=1:
            raise ValueError("请同步启动器与程序的版本号")
    compiler=Path(os.environ["SystemRoot"])/"Microsoft.NET"/"Framework64"/"v4.0.30319"/"csc.exe"
    if not compiler.is_file() or EXE.exists() or EXE.resolve()!=EXE:
        raise FileExistsError("编译器不可用或此版启动器已经存在，保留原件")
    # 禁用 csc.rsp，显式引用启动子进程和显示中文提示所需的系统程序集。
    args=[str(compiler),"/noconfig","/nologo","/codepage:65001","/utf8output","/target:winexe","/platform:x64",
          "/reference:System.Core.dll","/optimize+","/reference:System.dll","/reference:System.Windows.Forms.dll",
          "/out:"+str(EXE),str(SRC/"Launcher.cs")]
    # 隐藏窗口也必须拿到编译诊断，不能只留下退出码。失败时不继续压缩或生成清单。
    result=subprocess.run(args,cwd=rt.DEST,capture_output=True,timeout=60,creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        detail=(result.stdout+result.stderr).decode("utf-8","replace").strip()
        raise RuntimeError(f"启动器编译未通过，返回 {result.returncode}，{detail[:1200]}")
    return digest(rt.secure_bytes(EXE,rt.DEST))


def verify_tree(expected):
    """遍历正式目录，既核对每份哈希也核对有无额外文件，拒绝链接和未列明内容。"""
    folders=tree_folders(expected)
    pending=dict(expected)
    # 逐层检查再进入，避免递归通配静默跳过无法读取的目录或跟随目录连接。
    root=rt.DEST.lstat()
    if (not stat.S_ISDIR(root.st_mode) or root.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or rt.DEST.resolve()!=rt.DEST):
        raise ValueError("便携包根目录异常")
    todo=[rt.DEST]
    while todo:
        for item in todo.pop().iterdir():
            key=item.relative_to(rt.DEST).as_posix()
            status=item.lstat()
            if status.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError("不接受重解析点")
            if stat.S_ISDIR(status.st_mode):
                if key not in folders:
                    raise ValueError("存在未列入清单的目录")
                folders.remove(key)
                todo.append(item)
            elif (not stat.S_ISREG(status.st_mode) or status.st_nlink!=1 or key not in pending
                  or digest(rt.secure_bytes(item,rt.DEST))!=pending.pop(key)):
                raise ValueError("正式文件与清单不一致或存在链接")
    if pending or folders:
        raise RuntimeError(f"缺少 {len(pending)} 个文件和 {len(folders)} 个目录")


def verify_archive(hashes,expected_digest=None):
    """从同一次读取的字节验证可选整包摘要和全部成员，返回整包 SHA-256。全程不解压到磁盘。"""
    raw=rt.secure_bytes(ARCHIVE,rt.BASE)
    actual=digest(raw)
    if expected_digest is not None and actual!=expected_digest:
        raise ValueError("压缩包已变化")
    # 以原始 ZipInfo 取内容，防止按名称查找时同名成员互相覆盖。
    pending={rt.NAME+"/"+name:value for name,value in hashes.items()}
    with ZipFile(BytesIO(raw),"r") as bundle:
        for member in bundle.infolist():
            name=member.filename
            # 拒绝被库规范化的路径、目录、Windows 重解析点以及非普通的 Unix 条目。
            kind=stat.S_IFMT(member.external_attr >> 16)
            if (member.orig_filename!=name or name not in pending or kind not in (0,stat.S_IFREG)
                    or member.external_attr & (stat.FILE_ATTRIBUTE_DIRECTORY|stat.FILE_ATTRIBUTE_REPARSE_POINT)):
                raise ValueError("压缩包存在异常路径、重复或额外成员")
            if digest(bundle.read(member))!=pending.pop(name):
                raise ValueError("压缩包成员内容不符")
    if pending:
        raise ValueError("压缩包缺少清单成员")
    return actual


def archive(hashes):
    """按清单生成带版本顶层目录的便携包，重读每项 CRC 与 SHA-256，再写外置验收清单。"""
    if ARCHIVE.exists() or ARCHIVE.resolve()!=ARCHIVE or RECEIPT.exists():
        raise FileExistsError("压缩包或清单已存在，保留上一份")
    with ZipFile(ARCHIVE,"x",compression=ZIP_DEFLATED,compresslevel=6) as bundle:
        for name in sorted(hashes):
            bundle.write(rt.DEST/name,rt.NAME+"/"+name)
    output={"version":rt.VERSION,"bundle":ARCHIVE.name,"bundle_sha256":verify_archive(hashes),
            "sha256":hashes}
    rt.create(RECEIPT,json.dumps(output,ensure_ascii=False,indent=2,sort_keys=True).encode("utf-8"))
    print("已核对",len(hashes),"个文件",ARCHIVE,output["bundle_sha256"])


def main():
    """按固定模块和独立运行库生成归档；只读模式复核成品、归档及全部原始成员。"""
    parser=argparse.ArgumentParser(allow_abbrev=False)
    mode=parser.add_mutually_exclusive_group()
    # 组装和复核分开；复核只读现有归档，组装只在全新目标执行。
    mode.add_argument("--assemble",action="store_true")
    mode.add_argument("--verify",action="store_true")
    parser.add_argument("--live-build",action="store_true")
    opts=parser.parse_args()
    if opts.verify:
        rec=json.loads(rt.secure_bytes(RECEIPT,rt.BASE))
        if rec["version"]!=rt.VERSION or rec["bundle"]!=ARCHIVE.name or not valid_digest(rec["bundle_sha256"]):
            raise ValueError("版本或归档记录不符")
        verify_tree(rec["sha256"])
        verify_archive(rec["sha256"],rec["bundle_sha256"])
        print("已复核",len(rec["sha256"]),"项")
        return
    if opts.live_build!=opts.assemble:
        parser.error("构建需要同时指定 --assemble --live-build")
    files=list(package_sources())
    tree_folders([EXE.name,"运行环境",*(name for name,_ in files)])
    if opts.assemble and (rt.DEST.exists() or ARCHIVE.exists() or RECEIPT.exists()):
        raise FileExistsError("已存在此构建，请保留原件")
    hashes={"运行环境/"+name:h for name,h in rt.assemble(verify_only=not opts.assemble).items()}
    for name,data in files:
        hashes[name]=digest(data)
    print("程序及说明",len(files),flush=True)
    if opts.assemble:
        for name,data in files:
            rt.create(rt.DEST/name,data)
        verify_tree(hashes)
        hashes[EXE.name]=launcher()
        verify_tree(hashes)
        archive(hashes)


if __name__=="__main__":
    main()
