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
from build_tools import build_checks, portable_runtime as rt
from modules.management.orchestration import version_info


# 旧版曾加载的模块不能再经任何直接、间接或延迟导入回到运行包。
# 即使正式模块误导入本机验收脚本，也要在依赖检查阶段拒绝，不能随便携包发出。
EXCLUDED={"build_tools","devtools.bridge","coffee","dpi","engine.recog","engine.score","engine.advise","engine.strategy",
          "devtools.case_trial","devtools.trial","devtools.ui_test","devtools.crash",
          # 退役模块即使经函数内部的延迟导入，也不能重新进入正式包。
          "devtools.studio","devtools.route","devtools.route_data","devtools.route_files","devtools.minimap",
          "devtools.locator","devtools.danger","devtools.training","devtools.yellow","devtools.red",
          "devtools.package_portable","devtools.portable_runtime","devtools.build_checks"}
EXTERNAL={"PIL","cv2","numpy","mss","rapidocr_onnxruntime","onnxruntime","win32api","win32con",
          "win32crypt","win32gui","win32process","win32security","win32event","pywintypes"}
SOURCES={path.relative_to(SRC).with_suffix("").as_posix().replace("/",".").removesuffix(".__init__"):path
         for path in (*SRC.glob("*.py"), *(p for root in ("modules","ui","build_tools")
                                                for p in (SRC/root).rglob("*.py")))}
PACKAGES={m for m,p in SOURCES.items() if p.name=="__init__.py"}
EXE=rt.DEST/"49号女仆.exe"
# 构建时由固定画板生成，不读取角色美术。
ICON="assets/maid49.ico"
ICON_SHA="e6aeb4a1511904f1c9ac62805398ecc0170154b468244d55e844f6e558926795"
# 分身只引入以下固定源码，不能把本地核查、框架样例或额外命令行程序带入候选。
DESK_SOURCE=("Afu.cs","Channel.cs","Login.cs","Program.cs","Surface.cs","Version.cs","Viewer.cs","Windows.cs","app.manifest")
DESK_EXE="桌面分身.exe"
DESK_HASH="程序/分身校验.txt"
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
            # 与调用签名检查使用同一个包基准，包自身的相对导入不能落到上一级。
            parent=build_checks._parent(module,node,module in PACKAGES)
            names.add(parent)
            for field in node.names:
                child=parent+"."+field.name
                # from 包 import 名称 也可指向 __init__.py 的函数。只有真实子模块才加入文件依赖。
                # 父包已由 names.add(parent) 纳入。后面的 check_sources 还会逐项检查导出或缺失成员。
                if child in SOURCES or child in EXCLUDED or (
                        parent in PACKAGES and (excluded_module(child) or field.name=="*")):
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
            # 保留每一级父包，包括三级目录里的策略子包。
            ancestor=name.rpartition(".")[0]
            while ancestor:
                if ancestor not in PACKAGES:
                    raise ValueError(f"缺少父包 {ancestor}")
                result.add(ancestor)
                ancestor=ancestor.rpartition(".")[0]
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
        if module=="modules.session.navigation.field" and ("def main(" in source or "def step(" not in source):
            raise ValueError("导航模块包含开发入口或缺少正式入口")
        if any(mark in source for mark in ("coffee.npz","engine/templates")):
            raise ValueError("检测到未授权素材")
        todo.update(links(module,source)-visited)
        # 下方 check_sources 对这份原始字节逐件编译，此处只组装依赖表。
        output[key]=data
    # 直接执行本构建器、经独立成包入口组装、复核已存在的归档都核对相同的正式依赖闭包。
    # 检查的就是下面要编译的 bytes，不能检查工作目录中的另一份同名源码。
    counts=build_checks.check_sources(output)
    print("玩家模块静态检查通过",counts,flush=True)
    return dict(sorted(output.items()))


V6_NAME="assets/ocr/PP-OCRv6_rec_small.onnx"
V6_SHA="6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884"
V6_FILE=SRC/V6_NAME


def model_bytes():
    """外部文件和源码旁的模型采用相同校验，始终按包内相对名留证。"""
    return rt.local_material(V6_FILE,21_234_383,V6_SHA)


def release_icon():
    """按 256 单位画板生成各档 Windows 图标。字形由折线和圆弧组成，不依赖字体或外部素材。"""
    if rt.PRIOR_ICON is not None:
        return rt.PRIOR_ICON
    from PIL import Image, ImageDraw
    # 整数倍绘制，最后一次缩放完成抗锯齿。底色、蝴蝶结与界面配色一致。
    art=Image.new("RGBA",(1024,1024))
    pen=ImageDraw.Draw(art)
    def points(*xy):
        return tuple(4*v for v in xy)
    pen.rounded_rectangle(points(4,4,251,251),radius=216,fill="#291C29")
    pen.rounded_rectangle(points(13,13,242,242),radius=176,outline="#E5B982",width=14)
    ivory="#FFF2D9"
    pen.polygon(points(80,36,124,49,124,61,80,73),fill="#DF5268")
    pen.polygon(points(176,36,132,49,132,61,176,73),fill="#DF5268")
    pen.ellipse(points(116,43,140,67),fill="#FFD292")
    pen.polygon(points(75,87,100,87,62,151,87,151,87,128,109,128,109,151,
                       122,151,122,171,109,171,109,197,87,197,87,171,37,171,37,153),fill=ivory)
    pen.rectangle(points(194,126,216,149),fill=ivory)
    pen.arc(points(112,100,216,198),0,90,fill=ivory,width=88)
    pen.ellipse(points(131,85,216,166),outline=ivory,width=86)
    out=BytesIO()
    art.save(out,format="ICO",bitmap_format="bmp",
             sizes=[(side,side) for side in (16,20,24,32,40,48,64,96,128,256)])
    return out.getvalue()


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
    raw=release_icon()
    if digest(raw)!=ICON_SHA:
        raise ValueError("生成的 49 图标与公开摘要不符，请核对 Pillow 版本")
    yield "程序/"+ICON,raw
    # v6 读字与核号共用这一份权重。试读目录里的其他检测器、模型、照片及结果都不进入交付。
    secondary=V6_NAME
    weights=model_bytes()
    if digest(weights)!="6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884":
        raise ValueError("识字权重与核定版本不符")
    yield "程序/"+secondary,weights
    yield "使用说明.md",rt.secure_bytes(SRC/"使用说明.md",SRC)


def _compiler():
    return Path(os.environ["SystemRoot"])/"Microsoft.NET"/"Framework64"/"v4.0.30319"/"csc.exe"


def _arguments(*,desk):
    """编译和复核都从此处取得参数。只收固定源码，不接受目录外的临时响应文件。"""
    args=[str(_compiler()),"/noconfig","/nologo","/codepage:65001","/utf8output","/target:winexe","/platform:x64"]
    icon="/win32icon:"+str(rt.DEST/"程序"/ICON)
    if not desk:
        return [*args,"/reference:System.Core.dll","/optimize+","/reference:System.dll",
                "/reference:System.Windows.Forms.dll",icon,"/out:"+str(EXE),str(SRC/"Launcher.cs")]
    known=SRC/"modules"/"background"/"native"
    refs=("System","System.Core","System.Drawing","System.Windows.Forms","System.Security",
          "System.ServiceProcess","Microsoft.CSharp")
    return [*args,"/optimize+","/warnaserror+","/win32manifest:"+str(known/"app.manifest"),icon,
            *("/reference:"+name+".dll" for name in refs),"/out:"+str(rt.DEST/DESK_EXE),
            str(rt.EVIDENCE/"BundlePins.cs"),*(str(known/name) for name in DESK_SOURCE if name.endswith(".cs"))]


def native_inputs():
    """冻结原生源码、清单、编译器与两套命令行。外置记录仅含相对文件名和摘要。"""
    folder=SRC/"modules"/"background"/"native"
    if {p.name for p in folder.iterdir()}!=set(DESK_SOURCE):
        raise ValueError("原生源码清单有变化")
    paths=("Launcher.cs","modules/management/orchestration/version_info.py",
           "build_tools/package_portable.py","build_tools/portable_runtime.py","build_tools/build_checks.py",
           *("modules/background/native/"+item for item in DESK_SOURCE))
    manifest={p:digest(rt.secure_bytes(SRC/p,SRC)) for p in paths}
    manifest[ICON]=digest(release_icon())
    manifest[V6_NAME]=digest(model_bytes())
    if rt.PRIOR_PIL is not None:
        manifest["pillow_bundle_sha256"]=rt.PUBLIC_ZIP_SHA
        manifest["pillow_members_sha256"]=rt.PUBLIC_PIL_SHA
    compiler=_compiler()
    manifest["compiler"]=digest(rt.secure_bytes(compiler,compiler.parent))
    for name,desk in (("launcher_args",False),("viewer_args",True)):
        args=_arguments(desk=desk)
        # 绝对路径不写出。顺序、名称、目标类型和编译选项的变更都需要重新构建。
        for path,sub in ((compiler,"<CSC>"),(rt.DEST,"<DEST>"),(rt.EVIDENCE,"<EVIDENCE>"),(SRC,"<SRC>")):
            args=[arg.replace(str(path),sub) for arg in args]
        manifest[name]=digest(json.dumps(args,ensure_ascii=False,separators=(",",":")).encode("utf-8"))
    return manifest


def _pins(hashes):
    """只有本批入口与同包解释器的实际摘要可以进入分身编译常量。"""
    entry,python=hashes[EXE.name],hashes["运行环境/pythonw.exe"]
    if not valid_digest(entry) or not valid_digest(python):
        raise ValueError("分身入口缺少有效摘要")
    text=("// 本批构建读取实际入口及解释器，固定同包投递的文件身份。\n"
          "namespace LocalDesk { internal static class BundlePins {\n"
          f'    internal const string Launcher = "{entry}";\n'
          f'    internal const string Python = "{python}";\n'
          "} }\n")
    return text.encode("utf-8")


def _verify_native(hashes,inputs):
    """复核输入与现有二进制的构建记录；生成的常量和三项分身校验也必须与本包一致。"""
    if inputs!=native_inputs() or rt.secure_bytes(rt.EVIDENCE/"BundlePins.cs",rt.EVIDENCE)!=_pins(hashes):
        raise ValueError("原生输入、编译参数或配套入口已变化，不能复用本批成品")
    manifest="".join(hashes[name]+"\n" for name in (EXE.name,"运行环境/pythonw.exe",DESK_EXE)).encode("ascii")
    if hashes.get(DESK_HASH)!=digest(manifest):
        raise ValueError("分身校验记录与当前成品不符")


def launcher():
    """用系统自带的 C# 编译器生成 x64 桌面入口，使用本版代码，不启用管理员要求。"""
    # C# 的程序集版本在编译期生效。拒绝把旧启动器标记的新包分发给玩家。
    declaration=rt.secure_bytes(SRC/"Launcher.cs",SRC).decode("utf-8-sig")
    for attr,expected in (("AssemblyVersion",rt.VERSION),("AssemblyFileVersion",rt.VERSION),
                          ("AssemblyInformationalVersion",version_info.PRODUCT)):
        if declaration.count(f'[assembly: {attr}("{expected}")]')!=1:
            raise ValueError("请同步启动器与程序的版本号")
    compiler=_compiler()
    if not compiler.is_file() or EXE.exists() or EXE.resolve()!=EXE:
        raise FileExistsError("编译器不可用或此版启动器已经存在，保留原件")
    # 禁用 csc.rsp，显式引用启动子进程和显示中文提示所需的系统程序集。
    args=_arguments(desk=False)
    # 隐藏窗口也必须拿到编译诊断，不能只留下退出码。失败时不继续压缩或生成清单。
    result=subprocess.run(args,cwd=rt.DEST,capture_output=True,timeout=60,creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        detail=(result.stdout+result.stderr).decode("utf-8","replace").strip()
        raise RuntimeError(f"启动器编译未通过，返回 {result.returncode}，{detail[:1200]}")
    return digest(rt.secure_bytes(EXE,rt.DEST))


def viewer(hashes):
    """使用同一批两个真实入口的 SHA-256 编译控制器，将配套校验值加入原构建清单。"""
    entry,python=hashes[EXE.name],hashes["运行环境/pythonw.exe"]
    if not valid_digest(entry) or not valid_digest(python):
        raise ValueError("分身入口缺少有效摘要")
    compiler=_compiler()
    output=rt.DEST/DESK_EXE
    known=SRC/"modules"/"background"/"native"
    if (not compiler.is_file() or output.exists() or output.resolve()!=output or
            {p.name for p in known.iterdir()}!=set(DESK_SOURCE)):
        raise ValueError("分身构建器、源码白名单或目标目录异常")
    locked={name:digest(rt.secure_bytes(known/name,SRC)) for name in DESK_SOURCE}
    # 独立构建证据放在外置核查目录，两个十六进制常量不接受其他代码或路径。
    pins=rt.EVIDENCE/"BundlePins.cs"
    data=_pins(hashes)
    rt.create(pins,data)
    args=_arguments(desk=True)
    result=subprocess.run(args,cwd=rt.DEST,capture_output=True,timeout=60,creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        raise RuntimeError("分身控制器编译失败 "+(result.stdout+result.stderr).decode("utf-8","replace")[:1600])
    if (any(digest(rt.secure_bytes(known/name,SRC))!=expected for name,expected in locked.items())
            or rt.secure_bytes(pins,rt.EVIDENCE)!=data):
        raise ValueError("分身源码在编译期间发生变化")
    hashes[DESK_EXE]=digest(rt.secure_bytes(output,rt.DEST))
    manifest=(entry+"\n"+python+"\n"+hashes[DESK_EXE]+"\n").encode("ascii")
    rt.create(rt.DEST/DESK_HASH,manifest)
    hashes[DESK_HASH]=digest(manifest)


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


def archive(hashes,inputs):
    """按清单生成带版本顶层目录的便携包，重读每项 CRC 与 SHA-256，再写外置验收清单。"""
    if ARCHIVE.exists() or ARCHIVE.resolve()!=ARCHIVE or RECEIPT.exists():
        raise FileExistsError("压缩包或清单已存在，保留上一份")
    with ZipFile(ARCHIVE,"x",compression=ZIP_DEFLATED,compresslevel=6) as bundle:
        for name in sorted(hashes):
            bundle.write(rt.DEST/name,rt.NAME+"/"+name)
    output={"version":rt.VERSION,"bundle":ARCHIVE.name,"bundle_sha256":verify_archive(hashes),
            "sha256":hashes,"native_inputs":inputs}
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
    parser.add_argument("--pillow-bundle",type=Path,help="可选，已核对的 Beta 7 公开 Windows ZIP 绝对路径")
    parser.add_argument("--ocr-weight",type=Path,help="可选，PP-OCRv6 small 权重绝对路径")
    opts=parser.parse_args()
    global V6_FILE
    if opts.ocr_weight is not None:
        V6_FILE=opts.ocr_weight
    if opts.pillow_bundle is not None:
        rt.use_public_pillow(opts.pillow_bundle)
    if opts.verify:
        rec=json.loads(rt.secure_bytes(RECEIPT,rt.BASE))
        if rec["version"]!=rt.VERSION or rec["bundle"]!=ARCHIVE.name or not valid_digest(rec["bundle_sha256"]):
            raise ValueError("版本或归档记录不符")
        compiled={name:digest(data) for name,data in package_sources()}
        # 目录和归档都可能与同一份旧清单吻合。反向核对程序、说明与原生入口，拒绝多余成员。
        # 运行库按原批清单逐项比对，不因开发机后来换库而改写原批来源。
        members={name for name in rec["sha256"] if not name.startswith("运行环境/")}
        if (members!=set(compiled)|{EXE.name,DESK_EXE,DESK_HASH}
                or any(rec["sha256"].get(name)!=value for name,value in compiled.items())):
            raise ValueError("复核时源码和成品不属于同一批")
        rt.check_public_pillow(rec["sha256"])
        _verify_native(rec["sha256"],rec.get("native_inputs"))
        verify_tree(rec["sha256"])
        verify_archive(rec["sha256"],rec["bundle_sha256"])
        print("已复核",len(rec["sha256"]),"项")
        return
    if opts.live_build!=opts.assemble:
        parser.error("构建需要同时指定 --assemble --live-build")
    files=list(package_sources())
    tree_folders([EXE.name,DESK_EXE,DESK_HASH,"运行环境",*(name for name,_ in files)])
    # 先查旧的配套入口摘要常量，避免原生编译进行到一半才发现该批次已使用。
    if opts.assemble and any(os.path.lexists(p) for p in (rt.DEST,ARCHIVE,RECEIPT,rt.EVIDENCE/"BundlePins.cs")):
        raise FileExistsError("已存在此构建，请保留原件")
    hashes={"运行环境/"+name:h for name,h in rt.assemble(verify_only=not opts.assemble).items()}
    for name,data in files:
        hashes[name]=digest(data)
    rt.check_public_pillow(hashes)
    print("程序及说明",len(files),flush=True)
    if opts.assemble:
        inputs=native_inputs()
        for name,data in files:
            rt.create(rt.DEST/name,data)
        verify_tree(hashes)
        hashes[EXE.name]=launcher()
        viewer(hashes)
        verify_tree(hashes)
        _verify_native(hashes,inputs)
        archive(hashes,inputs)


if __name__=="__main__":
    main()
