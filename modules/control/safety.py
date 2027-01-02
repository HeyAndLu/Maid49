"""全程序共用的输入授权、游戏版本核实和离线诊断。此模块不会主动启动、聚焦或截图。"""
from collections import Counter
import ctypes as ct
from dataclasses import asdict,dataclass,fields,replace
import hashlib
import json
import os
from pathlib import Path
import re

from modules.management.resources import state_paths
from modules.management.orchestration import version_info


# 与发布标签一致。设置与旧游戏记录分开，只在用户明确保存时追加到独立的选项文件。
VERSION=version_info.WINDOWS
FILE=state_paths.preference_path(state_paths.SAFETY_FILE)
UID_FILE=state_paths.preference_path(state_paths.UID_PREF)
IMAGE_FILE=state_paths.preference_path(state_paths.IMAGE_PREF)
SCENE_FILE=state_paths.preference_path(state_paths.SCENE_PREF)
SEPARATE={"save_feedback_image","recognize_uid","save_failure_scene"}
LIMIT=512*1024  # 每行最多 512 字节，至少可保留 1024 次设置变更。
DIGEST=re.compile(r"[a-f0-9]{64}")


@dataclass(frozen=True)
class Preferences:
    """每次任务取不可变快照。approved 是本人确认的客户端文件摘要，其他字段只能是布尔值。"""
    read_only:bool=False
    # 新配置按用户逐次确认的副本预算执行。已手动打开的总保护仍按存档生效。
    # 此默认值不包含任何可复用的消费授权，也不会跳过账号、价格或扣减核对。
    block_costs:bool=False
    save_events:bool=True
    save_runs:bool=True
    save_vine:bool=False
    show_progress:bool=True
    approved:str|None=None
    # 截图需要玩家主动选择。单独保存，便于旧版继续读取原有的安全设置。
    save_feedback_image:bool=False
    # 只有本人明确关闭才启用独立的单号资料。旧设置及首次启动仍按 UID 区分账号。
    recognize_uid:bool=True
    # 本机故障现场另有独立开关，不能沿用旧版仅保存小块控件的授权。
    save_failure_scene:bool=True

    def __post_init__(self):
        """拒绝把字符串、数字和空摘要当作开关或许可，避免错误配置静默放宽权限。"""
        if any(type(value) is not bool for key,value in vars(self).items() if key!="approved"):
            raise ValueError("安全开关类型不符，未启用操作")
        if self.approved is not None and (type(self.approved) is not str or not DIGEST.fullmatch(self.approved)):
            raise ValueError("游戏版本记录损坏，未启用操作")

    def require(self,paid):
        """按是否涉及消费检查本次输入许可。只读模式、未确认的版本与资源保护均不能被单项参数绕过。"""
        if self.read_only:
            raise RuntimeError("已启用只读模式，请在「安全与隐私」检查设置")
        if not self.approved:
            raise RuntimeError("尚未确认游戏版本，请在「安全与隐私」核对当前客户端")
        if type(paid) is not bool or paid and self.block_costs:
            raise RuntimeError("资源保护已开启，不会消耗精力或空闲行程")


def encode(prefs):
    """只序列化本模块声明的字段，一条声明对应一整行 ASCII 字节。"""
    if type(prefs) is not Preferences:
        raise ValueError("不是有效的设置")
    base=asdict(prefs)
    for key in SEPARATE:
        base.pop(key)
    return (json.dumps(base,separators=(",",":"))+"\n").encode("ascii")


def _unique(pairs):
    """保留原始键值对直到检查结束，拒绝同名开关被后出现的字段覆盖。"""
    obj=dict(pairs)
    if len(obj)!=len(pairs) or set(obj)!={field.name for field in fields(Preferences) if field.name not in SEPARATE}:
        raise ValueError("设置字段有重复、缺失或未知项")
    return obj


def decode(data):
    """校验全部历史行并返回最新快照。不能回退到一条更宽松的旧许可。"""
    if type(data) is not bytes or not data.endswith(b"\n") or len(data)>LIMIT:
        raise ValueError("设置写入不完整或超出容量")
    current=None
    try:
        for line in data[:-1].split(b"\n"):
            if not 2<=len(line)<=512:
                raise ValueError("设置行长度异常")
            row=json.loads(line.decode("ascii"),object_pairs_hook=_unique)
            if type(row) is not dict:
                raise ValueError("设置格式错误")
            current=Preferences(**row)
    except (TypeError,UnicodeError,RecursionError,ValueError) as exc:
        raise ValueError("安全设置格式异常，已禁用输入") from exc
    return current


def _switch(path,default):
    """只接受本机保存的完整布尔行。仅文件从未建立时采用默认值，坏记录不能放宽保护。"""
    state_paths.prepare(path,write=False)
    try:
        info=path.stat()
    except FileNotFoundError:
        return default
    with path.open("rb") as src:
        if not os.path.samestat(info,os.fstat(src.fileno())) or info.st_size>LIMIT:
            raise OSError("独立偏好文件有变化")
        raw=src.read(LIMIT+1)
    if not raw.endswith(b"\n") or len(raw)>LIMIT or any(line not in (b"true",b"false") for line in raw[:-1].split(b"\n")):
        raise ValueError("独立偏好无效，请核对原设置")
    return raw.endswith(b"true\n")


def load():
    """只读本机设置，首次使用默认版本未确认。访问出错或中途消失时不接受旧许可。"""
    state_paths.prepare(FILE,write=False)
    # 先尊重已明确保存的开关；关闭基础日志后不会单独保留游戏画面。
    extra=dict(save_feedback_image=_switch(IMAGE_FILE,False),recognize_uid=_switch(UID_FILE,True),
               save_failure_scene=_switch(SCENE_FILE,Preferences.save_failure_scene))
    try:
        info=FILE.stat()
    except FileNotFoundError:
        return Preferences(**extra)
    if info.st_size>LIMIT:
        raise ValueError("安全设置超过容量，已禁用输入")
    with FILE.open("rb") as src:
        if not os.path.samestat(info,os.fstat(src.fileno())):
            raise OSError("设置文件已发生变化")
        prefs=replace(decode(src.read(LIMIT+1)),**extra)
        if not (prefs.save_runs and prefs.save_events):
            prefs=replace(prefs,save_failure_scene=False,save_feedback_image=False)
        return prefs


def save(prefs,previous):
    """在桌面互斥范围内保存本人确认的变化，拒绝旧窗口覆盖后来保存的限制。返回核实后的快照。"""
    from modules.control import desktop
    with desktop.exclusive():
        if load()!=previous:
            raise RuntimeError("安全设置已由其他窗口修改，请重新读取")
        if prefs.recognize_uid!=previous.recognize_uid:
            raise ValueError("请在「今日计划」切换账号记录方式")
        if (prefs.save_failure_scene or prefs.save_feedback_image) and not (prefs.save_runs and prefs.save_events):
            raise ValueError("报错留图需要启用运行日志和异常摘要")
        # 日志关闭时 previous 是有效值，并不代表独立开关也已关闭。先写撤销，才能安全地重开日志。
        # 若旧记录此前被隐藏，开启时也先撤销隐藏的许可，防止基础设置写好、独立开关写失败时提前生效。
        if (not previous.save_failure_scene or not prefs.save_failure_scene) and _switch(SCENE_FILE,Preferences.save_failure_scene):
            state_paths.append(SCENE_FILE,b"false\n",LIMIT)
        if (not previous.save_feedback_image or not prefs.save_feedback_image) and _switch(IMAGE_FILE,False):
            state_paths.append(IMAGE_FILE,b"false\n",LIMIT)
        if encode(prefs)!=encode(previous):
            state_paths.append(FILE,encode(prefs),LIMIT)
        if prefs.save_feedback_image and not previous.save_feedback_image:
            state_paths.append(IMAGE_FILE,b"true\n",LIMIT)
        if prefs.save_failure_scene and not previous.save_failure_scene:
            state_paths.append(SCENE_FILE,b"true\n",LIMIT)
        if load()!=prefs:
            raise RuntimeError("安全设置保存后核对失败")
    return prefs


def save_account_mode(previous,enabled):
    """只更新首页的分号记录偏好。与任务互斥，不改输入、消费、版本或诊断设置。"""
    from modules.control import desktop
    if type(previous) is not Preferences or type(enabled) is not bool:
        raise ValueError("账号记录方式无效")
    expected=replace(previous,recognize_uid=enabled)
    with desktop.exclusive():
        if load()!=previous:
            raise RuntimeError("记录已由其他窗口更新，请重新读取")
        if expected!=previous:
            state_paths.append(UID_FILE,b"true\n" if enabled else b"false\n",LIMIT)
        if load()!=expected:
            raise RuntimeError("未核实账号记录方式")
    return expected


@dataclass(frozen=True)
class Client:
    """identity 只在内存存在，区分进程、文件身份及内容元数据。digest 仅用于首次绑定与比较。"""
    identity:tuple
    digest:str|None


def _metadata(info):
    """返回固定盘文件的身份、长度及最后写入时刻，忽略因读取而变化的访问时间。"""
    return info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns


def client(game,*,hash_file=True):
    """输入保护与看护校验保留原点、大小和窗口完整绑定。"""
    return _read_client(game,hash_file,lambda:game.verify(False))


def before_restore(game,identity):
    """最小化时只核实原进程、句柄与文件，不能用系统占位尺寸或原点签发输入许可。"""
    from modules.control import desktop
    def current():
        if (not desktop.gui.IsWindow(game.hwnd) or not desktop.gui.IsIconic(game.hwnd)
                or desktop.win32process.GetWindowThreadProcessId(game.hwnd)[1]!=game.pid):
            raise RuntimeError("还原前原游戏窗口已变化")
    if (desktop.session_guard.desk is None or _read_client(game,False,current).identity!=identity):
        raise RuntimeError("待还原的分身窗口与原先核实的实例不一致")


def version_client(game,*,hash_file=True):
    """仅供用户主动的版本查询。此操作没有输入能力，读取程序摘要期间允许原窗口平移。"""
    from modules.control import desktop
    def current():
        found=desktop.Game.inspect(game.hwnd)
        if (game.pid,game.hwnd,game.size)!=(found.pid,found.hwnd,found.size):
            raise RuntimeError("核对版本期间游戏窗口或尺寸变化")
        found.verify(False)
    return _read_client(game,hash_file,current)


def _read_client(game,hash_file,verify):
    """只使用进程有限查询权限定位游戏文件，禁止读取进程内存。可选地对同一文件句柄计算摘要。"""
    from modules.control import desktop
    verify()
    proc=desktop.win32api.OpenProcess(desktop.wc.PROCESS_QUERY_LIMITED_INFORMATION,False,game.pid)
    try:
        # Windows 映像路径最大长度为 32767 个宽字符，进程创建时间能区分复用相同 PID 的不同进程。
        handle=ct.c_void_p(int(proc))
        name=ct.create_unicode_buffer(32768)
        length=ct.c_ulong(len(name))
        from modules.control import session_guard
        created=session_guard.creation_time(proc)
        kernel=ct.windll.kernel32
        if not kernel.QueryFullProcessImageNameW(handle,0,name,ct.byref(length)):
            raise RuntimeError("无法核实客户端文件或进程身份")
        path=Path(name.value)
        if (path.name.casefold()!=desktop.PROCESS or not path.is_absolute() or str(path).startswith("\\\\")
                or not path.drive or kernel.GetDriveTypeW(path.anchor)!=3 or path.is_symlink()
                or path.is_junction() or not path.is_file() or path.resolve()!=path):
            raise RuntimeError("游戏程序位置无法核实，未启用操作")
        meta=_metadata(path.stat())
        if not all(meta[1:]):
            raise RuntimeError("客户端文件信息不完整")
        digest=None
        if hash_file:
            with path.open("rb") as src:
                if _metadata(os.fstat(src.fileno()))!=meta:
                    raise RuntimeError("客户端文件正在变化")
                digest=hashlib.file_digest(src,"sha256").hexdigest()
                if _metadata(os.fstat(src.fileno()))!=meta or _metadata(path.stat())!=meta:
                    raise RuntimeError("核对期间客户端已变化")
        verify()
        return Client((game.pid,game.hwnd,created,*meta),digest)
    finally:
        proc.Close()


class Seal:
    """输入会话开始时对照用户核准的文件，每个动作再核对运行实例及文件是否变化。"""

    def __init__(self,game,prefs):
        """仅在游戏窗口已经唯一绑定后计算一次摘要，不自动接受新版本。"""
        prefs.require(False)
        found=client(game)
        if found.digest!=prefs.approved:
            raise RuntimeError("客户端版本与上次确认不符，请检查游戏更新后再确认")
        self.identity=found.identity

    def verify(self,game):
        """每次发送输入之前重查实例及文件身份，不复用上个窗口的许可。"""
        if client(game,hash_file=False).identity!=self.identity:
            raise RuntimeError("客户端或文件已变化，已停止操作")


_REFILL_MESSAGES={
    "open":"体力补充面板尚未打开，没有选择道具。",
    "pick":"已选稳定剂，尚未确认数量页。未发出兑换。",
    "check":"未核实单瓶数量或体力，未发出兑换。",
    "waiting":"已发出 1 瓶兑换，正在核对实际体力。不会重复兑换。",
    "received":"已看到体力到账提示，等待核实实际余额。不会再用一瓶。",
    "closed":"本瓶体力已到账，返回历练时未确认页面。不会再用一瓶。",
    "cancel":"正在取消补充，尚未确认返回历练。本步没有发送兑换。"
}


def error_text(exc):
    """把外部异常收敛到固定提示。内部的简短中文错误也不能包含路径、账号、链接或未过滤原文。"""
    if isinstance(exc,OSError):
        return "系统或本机记录无法访问，操作已停止"
    key=getattr(exc,"_refill_hint",None)
    if isinstance(key,str) and key in _REFILL_MESSAGES:
        return _REFILL_MESSAGES[key]
    msg=str(exc)
    err=re.fullmatch(r"无法注册 F9（Windows ([0-9]{1,10})）",msg)
    if err:
        if err[1]=="1409":
            return "F9 已被占用（Windows 1409）。请先释放此热键再开始，本次未向游戏输入。"
        return f"未能登记 F9 急停键（Windows {err[1]}），本次未向游戏输入。"
    # 通用提示同时列出几类歧义。不能仅凭其中的“账号”两字断言换号或读号失败。
    if msg in ("游戏原窗仍有关联弹窗","还原时前台暂未启用","还原时前台有系统菜单或对话框",
               "还原时前台仍指向隐藏窗口","还原时前台仍有置顶窗口","还原时前台有附属窗口",
               "还原时附属窗口的上级已禁用",
               "还原时鼠标按键或修饰键未松开","还原前窗口状态已变化","原游戏窗口暂未接受还原请求",
               "正在等待原游戏窗口还原","等待手动还原原游戏超时，未激活窗口"):
        return msg
    if msg=="发现资源、账号或确认提示，已停下，请手动检查":
        return "当前页面出现额外的确认提示，未点击。可在运行记录查看具体步骤和首张现场图。"
    # 禁止直接复印原始异常。对常用故障只映射到明确的本地说明，保留用户可自行处理的原因。
    groups=(
        (("列表里没找到唯一对应记录",),"登录列表中没有唯一匹配项。请在账号管理核对游戏里显示的遮挡号码，或自行登录目标角色。"),
        (("登录已提交",),"已经提交登录，尚未看到登录成功的标题页。请查看游戏提示，助手没有再次提交。"),
        (("当前只关联了角色 UID","填写目标手机号"),"请在「账号管理」填写这个角色的手机号，再开始自动切换。"),
        (("游戏列表未找到对应记录","没有本次账号的完整登录资料"),"列表中没有目标账号。可在「账号管理」保存完整账号和密码，或先在游戏中登录一次。"),
        (("暂时未读清登录记录","登录控件已变化","暂未确认“展开游戏账号列表”"),"登录列表没有读清，未改选其他账号，也没有尝试密码。"),
        (("本机账号资料不可用","本机账号资料保存失败"),"请在当前 Windows 用户的「账号管理」里重新保存登录资料。"),
        (("输入框焦点","输入框没有保持","原游戏或焦点","输入送达不完整","输入框的点击"),"游戏输入框失去焦点或未收到完整输入，保留现场，不重复填写。"),
        (("未读到刚填写","未读清密码登录","未定位账号输入框","密码页已变化","未确认表单已就绪"),"当前登录表单不完整或已变化，没有继续提交。请在游戏里检查。"),
        (("请在游戏内选好对应账号","请在游戏内完成本人验证","游戏需要本人确认"),"请在游戏内完成验证或查看登录提示，处理后再运行。登录画面不保存截图。"),
        (("当前 UID 与所选角色不同","当前角色与所选 UID 尚未匹配"),"当前角色和目标 UID 不同。请检查「账号管理」中的登录记录，或进入目标角色后再运行。"),
        (("本机账号资料已变化","无法读取所选账号","未找到唯一对应的账号","分身无法读取本机账号绑定"),
         "本机的账号绑定有变化。请重新打开「账号管理」，选择要运行的角色。"),
        (("账号记录方式已变化",),"UID 识别设置已变化。请在「安全与隐私」重新读取，再确认任务。"),
        # 只把固定的补读结果映射为中文短句。不回显原始异常或屏幕文字。
        (("快速移动连续六帧","快速移动连续四轮"),"多次核对后仍未看清同名地图和快速移动按钮，未点击。"),
        (("多次观察仍未核实沙漏恢复","等待沙漏时原传送状态改变"),"等待后仍未核实原关卡沙漏，未移动、未领取。"),
        (("传送目标或发送状态已变",),"无法确认原地图或本次传送状态，未再次点击。"),
        (("连续复核仍未核实同一控件","连续四轮仍未核实同一控件","连续六次未找回原入口"),"已多次重新定位，仍未找回原入口。请查看日志中最后一步，未点击旧位置。"),
        (("开始页已连续四轮","断线恢复后连续四轮"),"开始页连续四轮未核实同一标题或按钮，未重复进入。"),
        (("营业列表行程图标","行程页左侧取消","行程补充弹窗","行程起点"),"已反复核对行程页，仍未读清原目标。未补充行程。"),
        (("精力预览取消","精力补充页左侧取消"),"多次核实后仍未找到精力页左侧取消按钮，未补充精力。"),
        (("预览关卡连续六次","连续六帧未识别出城市"),"活动入口或选关页多次重读仍未稳定，未开局。"),
        (("交单后连续六帧",),"已交单，几次补读仍未确认下单或结算界面，没有重复交单。"),
        (("连续六帧未读清同一目标副本",),"多次读取仍未确认原副本和档位，已保留选阶页。"),
        (("十次观察仍在原地图",),"已请求传送，十次查看仍未离开地图。没有重复点击。"),
        # 更新或退出不授权重启。先匹配可执行的处理建议，再处理普通页面、版本或停止原因。
        (("另一个桌面",),"另一个桌面仍有游戏或官方启动器。请在原桌面继续，或正常退出后再切换。"),
        (("无法确定唯一安装目录","请选择本机原安装目录","未找到游戏本体","手动选择其安装目录"),
         "没有核实原安装路径。可在「小工具与设置 → 桌面分身」选择官方启动器和游戏目录。"),
        (("前台残留核对不一致",),"未能核实同一桌面的原游戏和引导，已保留原进程，未重开。"),
        (("游戏进程仍有活动或窗口",),"游戏进程仍有活动、窗口或无法确认已退出，未强制结束。"),
        (("尚未确认旧游戏和引导退出",),"旧游戏或引导程序尚未退出，没有重复启动。"),
        (("启动器前台未就绪",),"多次尝试后启动器仍未到前台或被遮挡，未点击开始游戏。"),
        (("新游戏前台未就绪",),"游戏已打开，原窗口未能回到前台。未重复启动或点击。"),
        (("游戏引导进程","等待游戏启动超时","官方启动器尚未稳定"),"正在启动的游戏或官方面板尚未就绪，没有重复启动。"),
        (("请先手动打开游戏","请手动启动游戏","请先打开游戏","未找到游戏窗口","没有可见的游戏窗口"),"未找到本桌面可接手的原游戏窗口，请先核实当前画面。"),
        (("等待桌面空闲超时","无法核实桌面空闲或已锁屏，未启动游戏"),"桌面仍在使用或已锁定，尚未启动游戏。"),
        (("启动交接时游戏实例或客户区已变化","无法确认启动交接时的桌面状态"),"启动期间窗口或桌面状态有变化，请检查游戏后继续。"),
        (("桌面仍在使用","无法核实桌面空闲"),"桌面仍有人使用或已锁定，保留了原游戏进程。"),
        (("游戏关窗两分钟","未能结束原游戏","尚未核实原进程退出"),"游戏仍在后台。请先确认原进程退出，再重新运行。"),
        (("游戏窗口仍在","游戏又出现窗口","原进程出现新窗口"),"游戏仍有窗口，请检查退出提示。没有强制结束游戏。"),
        (("启动器未显示","启动器按钮","无法正常启动或核实","启动游戏超时"),"请检查官方启动器的网络、登录和更新提示。没有重复启动。"),
        (("出现更新或身份验证页面","出现验证、更新"),"请本人处理登录、更新或验证。处理后再核对游戏版本。"),
        (("游戏停在开始页",),"开始提示一直没出现。请检查连接，看到开始提示后可继续。"),
        (("资源完整性检查长时间",),"游戏资源检查已停滞，请查看客户端是否有提示。"),
        (("游戏超出屏幕","工作区放不下","游戏窗口位置未稳定"),"请把游戏窗口完整放在屏幕内，再开始任务。"),
        (("多个游戏窗口","多个游戏进程"),"检测到多个游戏窗口或进程。请只保留本次要操作的游戏，再重新开始。"),
        (("游戏更新需手动处理",),"游戏更新需手动处理。更新后请核对游戏版本和上次操作，再重新开始。"),
        (("游戏已退出，请手动重开",),"游戏已退出，请手动重开并核对上次操作结果。"),
        (("月卡偏好",),"月卡偏好无法核实，本次未代领。请检查本机记录后重开助手。"),
        (("F9 已注销","F9 注销未确认","无法复用本轮 F9 看护"),"急停看护状态未确认，已禁止输入。"),
        (("热键","注册 F9","F9 已被占用"),"急停键不可用，已禁止输入。请检查 F9 占用情况"),
        (("已按 F9 停止","子桌面 F9"),"已按 F9 停止"),
        (("已从主菜单纠错两次",),"两次返回主菜单后仍未完成当前项，请查看最后一个运行阶段。"),
        (("主菜单纠错",),"未能核实下一层返回入口，保留当前画面，没有连续按 Esc。"),
        (("行令中有额外",),"侦探行令出现额外选择或确认，未继续操作。"),
        (("行令一键收取",),"侦探行令的免费按钮、任务红点或档位多次未核实，未点击。"),
        (("行令领取回执",),"已发出行令领取，未核实经验变化或奖励回执，没有补点。"),
        (("行令切页","行令页","行令入口"),"侦探行令多次未核实页签、栏目或周经验，没有重复领取。"),
        (("月卡已领取，返回后账号未核实",),"月卡已领取，返回后未能核实账号。请核对游戏中的账号，不要重复领取。"),
        (("已显示月卡奖励回执",),"已看到月卡奖励，不会再点领取。"),
        (("月卡领取结果待核对","月卡回执","当日月卡奖励"),"月卡奖励结果没有读清，本次不会再点领取。"),
        (("月卡领取页","月卡领取窗口","月卡领取状态","月卡自动领取未启用"),"月卡自动领取未启用或画面未核实。请查看游戏，或在「今日计划」开启后更新精力。"),
        (("落点仍有上一场奖励",),"上次的奖励仍在，已保留。待沙漏重新出现后再挑战。"),
        (("奖励原地复核五次",),"战后已原地复核 5 次，奖励和探索画面仍不稳定。本场未重进、未领取。"),
        (("寻找奖励剩余时间","寻找奖励已到时间上限","本场寻路已到","回到原奖励后仍无法对准"),
         "战后寻找奖励已到本场上限。未重复入场或领取。"),
        (("未核实本场战后奖励","未核实战后奖励","宝箱和领取提示均已离开视野","奖励交互已移出范围"),
         "战后多次未能确认本场奖励，已保留现场，未领取。"),
        (("领取处出现其它提示","复核本场奖励时操作状态已变","本场奖励来源或剩余份数未核实"),
         "战后交互或本场状态有变化，未继续靠近或领取。"),
        (("未看到奖励选项",),"本场已按过交互键，未读到领取选项，没有重复按键。"),
        (("地图只有前往和追踪",),"当前副本地图只有前往和追踪。请先在游戏里开通快速移动，未进入副本。"),
        # 同一设备的不同账号可能只显示一个周本，不能把同价重案替换为玩家没选的目标。
        (("未读清重案回顾中的告别与焚毁",),"这个号没找到「告别与焚毁」。请在重案回顾确认已开放的周本。"),
        (("未读清重案回顾中的永恒与瞬息",),"这个号没找到「永恒与瞬息」。请在重案回顾确认已开放的周本。"),
        (("周次数已用完",),"本周可收取次数为零或精力不足 60 点，未进入周本。"),
        # “未重复点击”同样可能发生在免费导航。用具体阶段说明失败，不把普通超时误报为扣款。
        (("战斗设置返回连续复核","未识别到接续主菜单","等待返回主菜单超时"),"战斗设置返回后多次未读到主菜单，尚未打开待办。"),
        (("等待打开待办超时",),"多次未在主菜单找到待办入口，尚未进入历练。"),
        (("历练起点仍未读清","历练起点未确认城市"),"未确认历练起点。请查看当前页面，尚未进入副本。"),
        (("待核对","领取核对","消费记录","核账","还在等结果"),"本次结果没有读清，未重复操作。余额以下次刷新为准。"),
        (("版本","客户端文件"),"请在「安全与隐私」核对游戏版本，当前未继续操作"),
        (("只读模式",),"当前为只读模式，未发送游戏输入"),
        (("资源保护",),"资源保护已开启，未消耗精力或空闲行程"),
        (("保存更改","安全设置","安全与隐私"),"请先到「安全与隐私」保存更改或重新读取设置"),
        # 咖啡退出未获回执时要区分识别超时与真实失焦，不能把含有“前台”的复合条件当作诊断。
        (("请先处理上局咖啡奖励",),"上一局咖啡还可领奖，已保留原页，未开始新一局。"),
        (("异常退出期间本局凭据或前台","本次重开权限失效"),"未能确认这局的退出条件，已保留原局，未重开。"),
        (("缺少原局可安全暂停","未读到日常退出控件"),"没有核实本局可安全退出的位置和状态，未重开。"),
        (("等待可暂停的选豆制作台超时",),"未在时限内核实可暂停的制作台，未发出退出。"),
        (("等待暂停页的退出经营按钮超时",),"已请求暂停，未在时限内核实退出经营按钮，未重开。"),
        (("等待结束经营确认按钮超时",),"退出请求已发出，未确认结束经营提示，未重开。"),
        (("等待营业失败回执超时",),"结束经营已确认，未在时限内核实失败回执，未重开。"),
        (("失去焦点","前台","遮挡","最小化"),"游戏不在前台或被遮挡，已停止"),
        (("锁屏","休眠","监视","释放","松键"),"桌面状态或输入保护已变化，请检查安全记录"),
        (("权限","提权"),"无法确认双方权限匹配，仅可识别"),
        (("两处账号记录",),"软件目录和本机数据目录都有记录，请核对原数据目录。两处记录均已保留"),
        (("搭档","编队","配队轮切","主C"),"未读清搭档或职责，请查看配队页显示的四个位置"),
        (("自动切人","自动大招","轮切开关"),"未核实简化模式的自动切人和大招，未继续进本"),
        (("稳定剂",),"稳定剂或补充结果尚未核实，未自动再用一瓶"),
        # 只展示固定的处理建议。漏读、换号、映射异常有不同的处理方式，不回显 UID 或本机代号。
        (("多次核对仍未读清账号编号",),"多次补读仍没看清左下角 UID。请检查遮挡。只玩一个号可在「今日计划」关闭 UID 识别。"),
        (("本页账号编号暂未读清",),"当前页没看清左下角 UID，未确认操作归属。请先核对本轮记录。"),
        (("连续核对时读到不同账号",),"前后读到的账号不一致，未改绑。请确认游戏仍是同一个号。"),
        (("当前账号与原计划不符","本轮账号已变化","和计划中核对的账号不同"),"当前账号与原计划不一致。请核对游戏账号与计划。"),
        (("本机账号映射","匿名账号映射","缺少原匿名映射","无法核验本机匿名编号"),
         "本机账号记录无法核实。请保留原文件，核对 Windows 用户和原数据目录。"),
        (("本机账号槽位已满",),"本机账号记录已满。原记录已保留，请先导出故障反馈包。"),
        (("账号","匿名","UID"),"尚未确认账号归属。请到「安全与隐私」查看本轮记录。"),
        (("未读清历练页右上角",),"已到历练页，右上角精力数字未读清。可在本页再次更新"),
        (("精力读数冲突","整行与裁剪读数冲突"),"当前精力读数不一致，未沿用旧值。请在历练页重新核对"),
        (("未确认城中漫游","待办页面发生变化","未确认历练页"),"待办页签未确认，未重复点击。可从城中漫游或历练页重试"),
        (("咖啡结算读数未稳定","本局咖啡份数或标价冲突","本局咖啡标价与开局不一致"),"咖啡结算未读清，已保留本局。没有点击领取或重开。"),
        (("本次操作结果未读清","本次结果未读清","仍有待核回执"),
         "操作结果还没读清，已保留原现场，未重复点击。请看运行记录中最后一笔操作。"),
        (("消耗","余额","精力","行程"),"未核实余额或本次用量，已停下"),
        # 这些提示只说明红藤当前阻塞的原因，不回显游戏文字，也不暗示已经领取或退出原局。
        (("牌局出现资源、锁定或确认提示","画面仍有领取或确认提示","胜利页还有其他操作","红藤出现未确认的弹窗"),
         "红藤有需要你确认的提示。已保留原局，没有代选。"),
        (("已达到单局时间上限",),"红藤已到单局时限。回到牌桌后可选「接手当前牌局」，不会自动重开。"),
        (("牌局未确认进展，等待开局载入","牌局未确认进展，等待牌桌或入口稳定"),
         "红藤入口或开局还没显示完整。请核对当前页面，未重复开局。"),
        # 大厅角色、挑战按钮和真实列表是三个阶段。只输出固定说明，不显示画面原文。
        (("红藤切卡后仍未核实展开","未确认角色展开"),"红藤已点角色，仍没看清展开结果。可手动进入对应的关卡选择页再运行。"),
        (("红藤角色与挑战入口仍未核实","红藤切换方向未核实"),"红藤没看清角色或挑战入口。可从对应角色的关卡选择页再运行。"),
        (("红藤挑战后未核实关卡列表",),"红藤已点挑战，关卡列表还没读全。请留在关卡选择页再运行。"),
        (("红藤关卡角色与目标不符","角色编号未和目标对应"),"关卡列表的角色与选择不符，没有开局。请核对角色。"),
        (("当前角色有未结束的牌局",),"当前角色还有一局没打完，已保留进度。"),
        (("尚未解锁，未点击或购买","级且通关红蔷薇"),"目标角色尚未解锁，请先查看角色条件。"),
        (("未选","找不到","识别","页面","画面","按钮","未知","弹窗"),"画面或目标未能核实，已停止输入"),
        (("停止","取消"),"任务已停止"),
    )
    return next((hint for words,hint in groups if any(w in msg for w in words)),"任务未完成，请查看运行阶段及异常摘要")


def diagnostic(prefs,rows,runs=()):
    """返回仅含固定选项、异常类别和数量的离线文本。绝不回显时间、参数、原始文字或匿名编号。"""
    from modules.recovery import supervisor as recovery
    from modules.management.orchestration import run_history
    counts=Counter()
    for row in rows or ():
        if type(row) is dict and type(row.get("event")) is str and row["event"] in recovery.EVENTS:
            counts[row["event"]]+=1
    lines=[f"49号女仆 {VERSION}  简要诊断报告","仅汇总设置、类别和数量，不含单次运行步骤。",
           "反馈具体故障请在「安全与隐私」选择「导出最近一次失败…」，保存 ZIP。"]
    for label,value in (("只读模式",prefs.read_only),("资源保护",prefs.block_costs),("已确认客户端",bool(prefs.approved)),
                        ("异常摘要",prefs.save_events),("运行记录",prefs.save_runs),("牌局进度",prefs.save_vine),
                        ("窗外进度",prefs.show_progress),("UID 识别",prefs.recognize_uid)):
        lines.append(f"{label}  {'是' if value else '否'}")
    # 运行明细可能包含本机时间和单轮耗时。这里只汇总最近窗口内的最终回执，绝不回显原值。
    results=Counter(row["result"] for row in (runs or ()) if type(row) is dict and type(row.get("result")) is str
                    and row["result"] in run_history.TERMINAL)
    lines.append("近期任务结果（最近 300 条日志中的结束记录）")
    lines.extend(f"{hint}  {results[key]}" for key,hint in run_history.RESULTS.items() if results[key])
    if runs is None:
        lines.append("运行日志无法核实")
    elif not results:
        lines.append("没有可用记录" if prefs.save_runs else "未读取，已关闭运行日志")
    lines.append("近期异常摘要")
    lines.extend(f"{hint}  {counts[key]}" for key,hint in recovery.EVENTS.items() if counts[key])
    if rows is None:
        lines.append("异常摘要无法核实")
    elif not counts:
        lines.append("没有可用记录" if prefs.save_events else "未读取，已关闭异常摘要")
    return "\n".join(lines)+"\n"


def local_report():
    """在用户请求时读取有限的本地记录。无法完整读取就提示，不能把错误当作零笔。"""
    from modules.recovery import supervisor as recovery
    from modules.management.orchestration import run_history
    def inspect(read):
        """只读报告按来源独立容错。None 特指无法核实，既不输出异常原文，也不降级为零条。"""
        try:
            return read()
        except (OSError,RuntimeError,ValueError):
            return None
    prefs=inspect(load)
    if prefs is None:
        # 隐私开关失效时不能按首次使用处理。此处不触及任何账本，也不会恢复任务权限。
        return (f"49号女仆 {VERSION}  简要诊断报告\n安全设置无法核实，未读取账本或其他记录。"
                "请保留原文件，在安全与隐私中重新读取。\n")
    return diagnostic(prefs,inspect(recovery.recent) if prefs.save_events else (),
                      inspect(run_history.recent) if prefs.save_runs else ())


def export(target,report):
    """只在用户选定的本机普通目录中新建一份 UTF-8 文本，拒绝设备名、网络共享、重定向和覆盖。"""
    path=Path(target)
    if (not path.is_absolute() or path.suffix.lower()!=".txt" or str(path).startswith("\\\\")
            or os.path.isreserved(path) or ct.windll.kernel32.GetDriveTypeW(path.anchor)!=3
            or not path.parent.is_dir() or path.parent.resolve()!=path.parent or path.parent.is_junction()
            or path.is_symlink() or path.resolve()!=path):
        raise ValueError("请选择本地新建的文本文件")
    with path.open("x",encoding="utf-8-sig") as dest:
        dest.write(report)
