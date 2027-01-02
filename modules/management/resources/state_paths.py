"""用户资料和程序分开存放，升级时能沿用领取锁和账号精力，解压目录可以只读。"""
import os
from pathlib import Path


# 从已有数据判定归属。只因安装包新建了空目录，不得换到一套空记录。
SINGLE_BOOK="单号计划.sqlite3"
BOOKS=("日常计划.sqlite3",SINGLE_BOOK,"消费核对.jsonl","双份核对.jsonl","稳定剂核对.jsonl","领取核对.jsonl","协助核对.jsonl",
       "周本核对.jsonl","咖啡核对.jsonl","月卡核对.jsonl")
# 安全设置和月卡偏好都需要跨重开保留。它们不属于消费凭据，不能当成两处账本的冲突。
SAFETY_FILE="安全与隐私.jsonl"
MONTHLY_PREF="月卡偏好.jsonl"
UID_PREF="UID识别偏好.jsonl"
WINDOW_PREF="固定1080p启动.jsonl"
EXIT_PREF="游戏退出清理.jsonl"
PREFERENCES=(SAFETY_FILE,MONTHLY_PREF,UID_PREF,WINDOW_PREF,EXIT_PREF)
# 留图选择不参与账本根目录选择，但要沿用本人在另一数据根已经保存的关闭选择。
IMAGE_PREF="反馈偏好.jsonl"
SCENE_PREF="报错留图偏好.jsonl"
RADIUS_PREF="全局识别范围.jsonl"
STORED_PREFERENCES=(*PREFERENCES,IMAGE_PREF,SCENE_PREF,RADIUS_PREF)
LOCAL=Path(os.environ.get("LOCALAPPDATA",str(Path.home()/"AppData"/"Local")))


# 沿用早期公开版本在 D 卷约定的旧资料目录。未挂载该卷时沿用当前用户目录。
LEGACY=next((Path(root)/"银城助手" for root in os.listdrives()
             if Path(root).drive.upper()=="D:"), LOCAL/"Maid49")


def _exists(path):
    """区分文件缺失和不可访问，权限无法判断时保留原路径供后续报告。"""
    try:
        path.stat(follow_symlinks=False)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


def _has_book(folder):
    """只检查现有记录文件的存在性，不打开或复制账号数据。"""
    return _exists(folder) and any(_exists(folder/name) for name in BOOKS)


def choose(legacy,local):
    """返回唯一账本目录。没有账本时首选保存过设置的目录，各项偏好另按各自来源核实。"""
    current=local/"Maid49"
    if not _exists(legacy):
        return current
    # 老版本有账时固定沿用原路径。两边都有账时仍由 confirm_source 拒绝新消费，不在此合并。
    if _has_book(legacy):
        return legacy
    if _has_book(current):
        return current
    # 仅设置过只读、资源保护或窗外日志的玩家可能还没有账本。后来新建空目录不得冲掉原选择。
    # 同类设置有两个副本时仅以此决定账本位置，设置读写时另行拒绝冲突。
    for name in PREFERENCES:
        if _exists(legacy/name):
            return legacy
        if _exists(current/name):
            return current
    # 新用户把数据放在本机应用目录，避免将未使用的同名目录误当成旧安装。
    return current


def confirm_source():
    """收费前核实另一数据根无分叉记录。只阻止新收费，不迁移数据或影响免费任务。"""
    other=_other_root()
    if other is not None and _has_book(other):
        raise RuntimeError("发现两处账号记录，请先核对原数据目录，未提交资源消费")


ROOT=choose(LEGACY,LOCAL)
# 账号绑定与登录资料是本机独立加密库，不参与日志、配置快照、导出或新旧根目录的选择。
ACCOUNT_FILE="账号绑定.sqlite3"
NAMES=frozenset((*BOOKS,*STORED_PREFERENCES,ACCOUNT_FILE,"异常记录.jsonl","运行日志.jsonl","竞秘进度.jsonl","问题反馈.jsonl"))


def preference_path(name):
    """按文件名找到原安全设置或独立偏好。首次保存使用账本目录，不迁移文件，也不在导入时写盘。"""
    if name not in STORED_PREFERENCES:
        raise ValueError("不是受支持的本机偏好")
    other=_other_root()
    if other is not None and not _exists(ROOT/name) and _exists(other/name):
        return other/name
    return ROOT/name


def _other_root():
    """只对实际的两个内置数据目录返回另一处路径。两者重合时不重复检查。"""
    current=LOCAL/"Maid49"
    if LEGACY!=current and ROOT in (LEGACY,current):
        return current if ROOT==LEGACY else LEGACY
    return None


def prepare(path,*,write):
    """限定记录文件的直接父目录，拒绝重定向或多重链接。仅第一次实际写入时建目录。"""
    root=ROOT
    if path.name in STORED_PREFERENCES:
        # 每次重新核对绑定。设置与账本分开保留时可读写原设置，两处都有或归属改变则交还玩家。
        other=_other_root()
        if other is not None and _exists(ROOT/path.name) and _exists(other/path.name):
            raise OSError("两处目录都有同名偏好，请先核实本机记录")
        if path!=preference_path(path.name):
            raise OSError("偏好文件位置发生变化，请重新核实")
        root=path.parent
    if (path.parent!=root or path.name not in NAMES or not root.is_absolute() or root.resolve()!=root
            or root.is_symlink() or root.is_junction() or path.is_symlink() or path.resolve()!=path):
        raise OSError("本机记录目录已改变，未读写")
    if write and not root.exists():
        root.mkdir(exist_ok=True)
    if root.exists() and (not root.is_dir() or root.is_junction() or root.is_symlink() or root.resolve()!=root):
        raise OSError("记录目录不可用")
    if path.exists() and (not path.is_file() or path.stat().st_nlink!=1):
        raise OSError("本机记录不是独立的普通文件")


def append(path,data,limit,*,durable=True):
    """向受限本地文件追加一条字节记录。limit 为总字节上限，durable 指定是否要求落盘后返回。"""
    if type(data) is not bytes or not data or not data.endswith(b"\n"):
        raise ValueError("缺少整行记录")
    prepare(path,write=True)
    # 打开后重新检查文件身份和容量。只追加，不截断；任一短写均由上层按用途决定如何停止。
    with path.open("ab") as out:
        info=os.fstat(out.fileno())
        if info.st_nlink!=1 or not os.path.samestat(info,path.stat()) or info.st_size+len(data)>limit:
            raise OSError("记录容量或链接异常")
        if out.write(data)!=len(data):
            raise OSError("记录写入不完整")
        out.flush()
        if durable:
            os.fsync(out.fileno())
