"""本机按次反馈。只接收已过滤的阶段和当前游戏帧中的固定控件，不主动截图或外发。"""
import base64
from collections import deque
import ctypes
from dataclasses import dataclass
from datetime import datetime
import io
import json
import os
from pathlib import Path
import re
import stat
import struct
import time
import zipfile
import zlib

from devtools import state_paths,version_info


# 对齐现有运行日志的单行追加策略。每轮保留起点及最近 256 条阶段和结果，单轮不超过 256 KiB。
# 总计至多 16 MiB，预览只取末尾 60 轮，旧记录满额时不轮换、不删除。
_FILE=state_paths.ROOT/"问题反馈.jsonl"
_STEPS=256
_EACH=256*1024
_TOTAL=16*1024**2
_RECENT=60
_TIME="%Y-%m-%d %H:%M:%S"
# 仅保存固定中文分类对应的代号，异常文本和脚本输出不进入缓冲区、日志或导出包。
_REASONS={
    "none":"无异常","other":"未能确认本次运行结果","local":"本机文件或系统访问失败",
    "manual":"需要本人处理登录、验证或客户端更新","focus":"游戏窗口、焦点或遮挡状态变化",
    "guard":"输入看护或松键状态待核实","cancel":"用户已停止任务","owner":"账号归属未核实",
    "receipt":"回执尚未核实，请勿重复操作","cost":"报价、余额或消费限制未通过",
    "limit":"任务等待或动作次数达到上限","version":"客户端版本或运行权限未核实",
    "exit":"游戏未能正常退出或仍在后台","launch":"游戏启动或开始页未就绪",
    "screen":"当前页面与预期目标不一致","loading":"场景加载或连接未完成",
}
# 按优先级映射常见中文提示。一次只保留一个固定类别，不保存命中的词或其他异常参数。
_GROUPS=(
    ("manual",("登录","验证","游戏更新","手动启动","本人")),
    ("guard",("松键","看护","释放","热键","锁屏","休眠")),
    ("cancel",("F9","取消任务","已停止任务")),
    ("focus",("失焦","前台","焦点","遮挡","游戏窗口","切窗","最小化")),
    ("owner",("账号","匿名","UID","编号")),
    ("receipt",("待核对","回执","收据","核账","到账")),
    ("cost",("报价","余额","消费","行程不足","保护","额度","精力不足")),
    ("version",("版本","权限","只读","客户端")),
    ("exit",("确认原进程退出","结束原游戏进程","仍在后台","退出状态","退出前核对","游戏退出")),
    ("launch",("启动器","游戏停在开始页","游戏启动后","官方入口","重复启动")),
    ("loading",("加载","断线","断开","网络","连接")),
    ("limit",("超时","时限","上限","等待")),
    ("screen",("识别","画面","目标","按钮","页面","未确认","未核实","读清","弹窗")),
)
_FAULTS=frozenset(("failed","locked","release_warning","release_pending"))
# 这些代号只属于单轮反馈的中间步骤。它们不作为控制器阶段、任务或任何输入的许可。
# 等待、准备发送、已发出和实际回执各自有明确的来源，不从按钮文字或按键意图推断成功。
_REWARD={
    "rw_wait":"等待战后宝箱或领奖交互",
    "rw_reuse":"沿用同场刚核实的战后奖励证据",
    "rw_unseen":"未核实战后标记，未继续寻路",
    "rw_scene":"等待战后场景稳定",
    "rw_missing":"未见宝箱或领奖交互，停步补读",
    "rw_ambiguous":"多个相似标记，原地重新辨认",
    "rw_moving":"候选标记仍在变化，等待连续两帧确认",
    "rw_chest":"已连续确认宝箱标记",
    "rw_ring":"已连续确认奖励光圈",
    "rw_ring_wait":"等待周本光圈或领奖交互",
    "rw_focus":"前台变化，放弃旧方向并重新定位",
    "rw_turn":"准备原地转镜",
    "rw_fine":"多次扫到同一方向或仍未对准，缩短本次转镜",
    "rw_turned":"转镜完成，重新观察",
    "rw_recheck":"转镜中目标或视角变化，重新观察",
    "rw_move":"准备短步靠近奖励，发送待核实",
    "rw_moved":"靠近动作已发出，停步复核",
    "rw_move_retry":"本次移动未发出，重新定位",
    "rw_stalled":"靠近无进展，重新确认方向",
    "rw_turn_limit":"转镜次数已达上限，未对准奖励",
    "rw_step_limit":"靠近已达步数上限，未交互",
    "rw_time_limit":"寻找奖励已达时间上限，停止移动",
    "rw_back":"已短步退开，重新观察光圈",
    "rw_prompt_wait":"停步等待领奖交互稳定",
    "rw_prompt":"已核实唯一的领奖交互",
    "rw_arrived":"已到奖励点，未打开选项、未领取",
    "rw_shift":"未确认稳定的领奖提示，交互未发出",
    "rw_retry":"交互未发出，重新核实目标",
    "rw_retry_stop":"不再符合原地重试条件，停止交互",
    "rw_lost":"未找到原标记，停止移动",
    "rw_check":"重新核对原副本和未领奖励",
    "rw_blocked":"原场次或重进条件未通过，未重进",
    "rw_obstructed":"未核实原战后场景，未重进",
    "rw_budget":"剩余时间或动作次数不足，未重进",
    "rw_found":"原标记已重新出现，继续定位",
    "rw_return":"返回原关原阶，优先找回原奖励",
    "rw_resumed":"原奖励仍在，接回寻路、未重打",
    "rw_replayed":"原关重打结束，重新核实奖励",
    "trial_resume":"奖励点已核实，返回试跑流程",
    "estate_recheck":"地产说明缺字，等待完整页面，不重复收取",
    "estate_wait_title":"地产栏已出现，等左上标题读稳，暂不操作",
    "rw_open":"准备打开奖励选项，发送待核实",
    "rw_opened":"交互已发出，等待奖励选项",
    "rw_offer":"已读到奖励选项，尚未领取",
    "rw_price":"等待核实本次领取报价",
    "rw_submit":"准备提交领取，发送待核实",
    "rw_unsent":"领取未发出",
    "rw_sent":"领取已发出，等待成功回执",
    "rw_received":"已核实本次成功回执",
    "rw_unconfirmed":"回执未核实，保留待核记录、未重复领取",
    "rw_notice":"结算出现其他提示，保留待核记录、未重复领取",
}
# 采用两条实际控件截图，每条只保留已确认标签中心周围的 44 像素高窄带。
# 280 像素宽足够完整显示阶段标题。始终从全黑底开始，杜绝保存聊天、玩家名或编号所在的整页。
_WIDTH,_STRIP=280,44
_HEIGHT=2*_STRIP
_SIZE=_WIDTH*_HEIGHT*3
# 区域均是国服 1920×1080 客户区现有页面判定框。第一条为标题，第二条为页签或动作。
# 框只用于检查标签中心，实际保存的范围还受文字长度、其他文字和页面类型限制。
_DAILY=((("待办事项",),(65,20,245,65)),(("城中漫游",),(65,66,245,125)))  # field.daily_back
_STAGE=((("阶段计划",),(90,30,235,100)),(("已完成阶段事项",),(611,128,819,184)))  # stages.read
_COFFEE=((("咖啡工坊",),(75,26,252,103)),(("日常营业",),(80,92,252,164)))  # barista._listing
_ORDER=((("选择咖啡豆","添加咖啡豆","选择配料","添加配料","选择调料","咖啡豆","基础配料选择"),(1260,55,1880,236)),
        (("下一步",),(1525,944,1720,1022)))  # barista._stage
_AREAS={"daily_claim":_DAILY,"daily_back":_DAILY,"training":_DAILY,
        "stage_claim":_STAGE,"stage_back":_STAGE,"coffee_select":_COFFEE,
        "coffee_back":_COFFEE,"coffee_play":_ORDER}
# 即使底层仍有旧页面，也不接收敏感界面、对话框、支付、输入、社交和邮件。
_DENY=("登录","登出","验证","密码","隐私","账号","实名","扫码","二维码","短信","手机","充值",
       "购买","支付","付款","结算","是否","确认","确定","取消","补充","兑换","重试","断线","更新资源",
       "月卡","通行证","订单号","好友","聊天","私信","私聊","邮箱","邮政","昵称","个人资料","UID")


def _enabled(history):
    """仅当当前运行 history 明确允许两类本机记录、具备已确认的输入版本时返回真。"""
    prefs=history._prefs
    return (prefs.save_runs is True and prefs.save_events is True and prefs.read_only is False
            and bool(prefs.approved))


def failure(history,error):
    """根据本轮异常 error 更新 history 的固定分类，无返回值。屏蔽隐私相关错误时一并放弃局部图。"""
    try:
        if not _enabled(history):
            return
        # 绝不转写整个异常或调用自定义格式化方法，外部系统错误也不检查路径和文件名。
        code="local" if isinstance(error,OSError) else "other"
        if code=="other" and error.args and type(error.args[0]) is str:
            message=error.args[0][:512]
            code=next((key for key,words in _GROUPS if any(w in message for w in words)),"other")
        history._feedback_cause=code
        if code not in ("screen","limit","loading"):
            history._feedback_image=None
    except Exception:
        # 不能让诊断过程替换业务首因，更不能因分类失败而留下图像。
        history._feedback_image=None


def _controls(page,frame,areas):
    """在已核实 page 的同一帧 frame 中按 areas 抠出两条控件，返回不可变 RGB 字节或空。"""
    if (page.safe().blocking_notice() or page.has(*_DENY)
            or any(re.search(r"\d{6,}|@|https?://",label.text,re.I) for label in page.labels)):
        return None
    # 页面标签来自本帧已有识别，绝不为反馈调用识字器、等待新帧或发送输入。
    import numpy as np
    strip=np.zeros((_HEIGHT,_WIDTH,3),dtype=np.uint8)
    for index,(names,box) in enumerate(areas):
        item=page.only(names,box)
        if not item or item.confidence<.80:
            return None
        # 比操作层的 0.65 更保守。按每字约 26 像素另留 8 像素边距，区域不足或混有邻字整张放弃。
        half=min(_WIDTH//2,13*len(item.text)+8)
        left,right=item.x-half,item.x+half
        top,bottom=item.y-_STRIP//2,item.y+_STRIP//2
        if (left<0 or top<0 or right>1920 or bottom>1035 or any(
                other is not item and left-12<=other.x<=right+12 and top-6<=other.y<=bottom+6
                for other in page.labels)):
            return None
        x=_WIDTH//2-half
        y=index*_STRIP
        strip[y:y+_STRIP,x:x+2*half]=frame[top:bottom,left:right,::-1]
    return strip.tobytes()


def observe(ctx,frame,page):
    """接收输入看护已核实的同帧页面 page 和游戏帧 frame。ctx 只作来源验证，至多暂存一张局部图。"""
    history=vars(ctx).get("run_record")
    if history is None:
        return
    # 先作废上一次候选。新页不在白名单或开关关闭时不截取任何像素。
    history._feedback_image=None
    try:
        if (not _enabled(history) or history._prefs.save_feedback_image is not True
                or history._prefs is not ctx.preferences or ctx.phase not in _AREAS
                or history._stage!=ctx.phase or ctx.stop.is_set() or not ctx.writable
                or vars(ctx).get("_watch") is None or vars(ctx).get("_monthly") is not None
                or ctx.focus_pending.is_set() or ctx.frame_epoch!=ctx.focus_epoch
                or ctx._frame is not frame or frame.flags.writeable or frame.shape!=(1080,1920,3)
                or frame.dtype.name!="uint8" or frame[1035:,:420].any()):
            return
        # Controller._pixels 已屏蔽左下角账号区。再要求当前帧只读且来自同一前台代次。
        # 有待结凭据只允许制作中的固定订单控件，禁止经过任何报价、确认或领奖页。
        if vars(ctx).get("_payment") is not None and ctx.phase!="coffee_play":
            return
        rgb=_controls(page,frame,_AREAS[ctx.phase])
        if (rgb and ctx._frame is frame and not ctx.stop.is_set()
                and ctx.frame_epoch==ctx.focus_epoch and not ctx.focus_pending.is_set()):
            history._feedback_image=(ctx.phase,time.monotonic(),rgb)
    except Exception:
        # 控件缺失或数据类型不确定时不给图，绝不能干扰已有输入看护。
        history._feedback_image=None


def _directory(path,*,missing=False):
    """核验 path 所在目录及全部父目录，拒绝重定向、网络盘或设备路径。仅首次存档可缺最后一级。"""
    if (not path.is_absolute() or not re.fullmatch(r"[A-Za-z]:",path.drive)
            or ".." in path.parts or os.path.isreserved(path)
            or ctypes.windll.kernel32.GetDriveTypeW(path.anchor)!=3):
        raise ValueError("请选择本机固定磁盘的普通目录")
    # 3 即 Windows 固定磁盘。逐层拒绝重解析点，避免祖先目录把本地文件引到其他位置。
    for folder in (*reversed(path.parents),path):
        try:
            info=folder.lstat()
        except FileNotFoundError:
            if missing and folder==path:
                continue
            raise
        if not stat.S_ISDIR(info.st_mode) or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("目录存在重定向，未使用")
    if path.resolve()!=path:
        raise ValueError("记录路径已变化")


def _save(row):
    """把通过校验的单轮 row 追加到固定文件，拒绝过长行、缺尾、链接及超额文件，不覆盖旧数据。"""
    data=(json.dumps(row,ensure_ascii=True,separators=(",",":"))+"\n").encode("ascii")
    if len(data)>_EACH:
        raise ValueError("反馈记录过长")
    _directory(_FILE.parent,missing=True)
    state_paths.prepare(_FILE,write=True)
    _directory(_FILE.parent)
    try:
        info=_FILE.lstat()
    except FileNotFoundError:
        info=None
    if info is not None:
        if (not stat.S_ISREG(info.st_mode) or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or info.st_nlink!=1 or info.st_size+len(data)>_TOTAL):
            raise ValueError("反馈文件已满或不可用")
        if info.st_size:
            with _FILE.open("rb") as src:
                if not os.path.samestat(info,os.fstat(src.fileno())):
                    raise ValueError("反馈记录变化")
                src.seek(-1,os.SEEK_END)
                if src.read(1)!=b"\n":
                    raise ValueError("旧记录不完整")
    # 调用点在桌面任务互斥内、看护释放后。统一追加函数会再次检查路径、文件句柄和容量。
    state_paths.append(_FILE,data,_TOTAL,durable=False)


def reward(ctx,code):
    """按控制器 ctx 和固定代号 code 暂存奖励进度，无返回值。不截屏、不发输入、不单独写盘。"""
    try:
        history=vars(ctx).get("run_record")
        if (history is None or history._ended or type(code) is not str or code not in _REWARD
                or not _enabled(history)):
            return
        # 与原阶段共用同一时钟和有上限的队列。轮询期间连续相同的状态只保留开始时刻。
        steps=history._feedback_steps
        if steps and steps[-1][1]==code:
            return
        from devtools import run_history
        elapsed=min(run_history.MAX_SECONDS*1000,max(0,int((time.monotonic()-history._start)*1000)))
        steps.append([elapsed,code])
        history._feedback_count+=1
    except Exception:
        # 反馈不可用时仍按原有看护、松键和回执路径继续，不把诊断错误传播给游戏动作。
        return


def event(history,result,now):
    """接入 Run._emit。用单调时刻 now 保存 history 的固定阶段和结果 result，仅结束时落盘，无返回值。"""
    from devtools import run_history
    try:
        if not _enabled(history):
            return
        if result=="started":
            # 只存当前任务标识和一份本地起点，列表装满后继续记录最新的故障过程。
            history._feedback_start=datetime.now().strftime(_TIME)
            history._feedback_steps=deque(maxlen=_STEPS)
            history._feedback_first=history._stage
            history._feedback_count=0
            return
        stage=run_history.stage_key(history._stage)
        elapsed=min(run_history.MAX_SECONDS*1000,max(0,int((now-history._start)*1000)))
        history._feedback_steps.append([elapsed,stage])
        history._feedback_count+=1
        if result not in run_history.TERMINAL:
            return
        # 每轮只有一个终态，原始图只在内存中按固定区域裁过一次。过期、阶段变化或正常停止均不附图。
        image=None
        snap=vars(history).get("_feedback_image")
        history._feedback_image=None
        # 有计划项跳过也可以正常结束。跳过已在运行结果中单列，不误报异常或附上控件图。
        reason="none" if result in ("ok","skipped") else vars(history).get("_feedback_cause","other")
        # 20 秒覆盖常用的页面切换等待。图案不作为故障发生瞬间的证据，预览标明它是最近的安全控件。
        if (result in _FAULTS and reason in ("screen","limit","loading") and snap
                and history._prefs.save_feedback_image is True and stage==snap[0]
                and 0<=now-snap[1]<=20 and len(snap[2])==_SIZE):
            image=base64.b64encode(snap[2]).decode("ascii")
        row=dict(version=version_info.PRODUCT,started=history._feedback_start,task=history._task,
                 first=history._feedback_first,omitted=history._feedback_count-len(history._feedback_steps),
                 steps=list(history._feedback_steps),result=result,reason=reason,image=image)
        _validate(row)
        _save(row)
    except Exception:
        # 独立的失败提示不得改变看护结论或原运行日志的写入条件。
        history._feedback_warning=True


@dataclass(frozen=True,repr=False)
class Report:
    """一份只供手动预览和导出的内存快照。caption 为列表标题，text 为全文，pixels 为可选的定长局部图。"""
    caption:str
    text:str
    pixels:bytes|None


def _validate(row):
    """复核 row 的全部结构、枚举和长度。返回固定尺寸 RGB 字节或空；不接受额外字段。"""
    from devtools import run_history
    if (type(row) is not dict or set(row)!={"version","started","task","first","omitted","steps",
                                          "result","reason","image"}
            or type(row["version"]) is not str or not re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,3}){2}(?:-beta\.[0-9]{1,3})?",row["version"])
            or type(row["started"]) is not str or len(row["started"])!=19
            or datetime.strptime(row["started"],_TIME).strftime(_TIME)!=row["started"]
            or not run_history.task_name(row["task"]) or run_history.stage_key(row["first"])!=row["first"]
            or type(row["steps"]) is not list or not 1<=len(row["steps"])<=_STEPS
            or type(row["omitted"]) is not int or not 0<=row["omitted"]<=run_history.MAX_SECONDS
            or row["result"] not in run_history.TERMINAL or row["reason"] not in _REASONS):
        raise ValueError("反馈字段不匹配")
    previous=0
    # 只扩展中间步骤的固定名单。首末始终是真实任务阶段，图片与终态仍按原来的条件校验。
    for index,step in enumerate(row["steps"]):
        if (type(step) is not list or len(step)!=2 or type(step[0]) is not int
                or not previous<=step[0]<=run_history.MAX_SECONDS*1000
                or type(step[1]) is not str
                or (run_history.stage_key(step[1])!=step[1]
                    and (index==len(row["steps"])-1 or step[1] not in _REWARD))):
            raise ValueError("反馈步骤不可用")
        previous=step[0]
    image=row["image"]
    if image is None:
        return None
    if (row["result"] not in _FAULTS or row["reason"] not in ("screen","limit","loading")
            or row["steps"][-1][1] not in _AREAS or type(image) is not str):
        raise ValueError("反馈截图与任务不符")
    pixels=base64.b64decode(image,validate=True)
    if len(pixels)!=_SIZE:
        raise ValueError("反馈截图尺寸不符")
    return pixels


def _report(row):
    """从读回的 row 重建中文 Report。全部说明查固定表，不直接展示文件原文。"""
    from devtools import run_history
    pixels=_validate(row)
    task=run_history.task_name(row["task"])
    result=run_history.RESULTS[row["result"]]
    stamp=row["started"]
    ms,stage=row["steps"][-1]
    caption=f"{stamp}    {task} · {result}"
    lines=[f"49号女仆  {row['version']}    {task}",f"开始时间  {stamp}（本机时间）",
           f"运行结果  {result}    用时 {ms/1000:.3f} 秒",f"最后阶段  {run_history.stage_name(stage)}",
           f"异常分类  {_REASONS[row['reason']]}","","运行步骤（从任务开始计时）",
           f"  0.000 秒    {run_history.stage_name(row['first'])} · 开始"]
    if row["omitted"]:
        lines.append(f"  早期有 {row['omitted']} 条阶段变化未保留")
    for index,(tick,key) in enumerate(row["steps"][:-1]):
        # 只计算相邻两条的时间差，包含期间的画面复查与等待，不能当成按键持续时间。
        name=_REWARD.get(key) or run_history.stage_name(key)
        interval=row["steps"][index+1][0]-tick
        suffix=f"（至下一条 {interval/1000:.3f} 秒）" if key in _REWARD else ""
        lines.append(f"  {tick/1000:.3f} 秒    {name}{suffix}")
    lines.append(f"  {ms/1000:.3f} 秒    {run_history.stage_name(stage)} · {result}")
    return Report(caption,"\n".join(lines)+"\n",pixels)


def recent():
    """只读最近 60 条完整记录，返回从新到旧的反馈清单、文件是否接近容量、是否有条目跳过。"""
    from devtools import run_history
    try:
        _directory(_FILE.parent)
        state_paths.prepare(_FILE,write=False)
        info=_FILE.lstat()
    except FileNotFoundError:
        return [],False,False
    if (info.st_size>_TOTAL or not stat.S_ISREG(info.st_mode) or info.st_nlink!=1
            or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("反馈文件无法核实")
    # 从末尾向前分块寻找换行，限制内存。只读取普通本机文件，不访问账本、旧截图目录或其他文件。
    with _FILE.open("rb") as src:
        if not os.path.samestat(info,os.fstat(src.fileno())):
            raise ValueError("记录文件发生变化")
        start=info.st_size
        chunks=[]
        breaks=0
        # 每次至多读 64 KiB，至少覆盖最近的完整记录以及遇到的部分首行。
        while start and breaks<=_RECENT:
            count=min(start,64*1024)
            start-=count
            src.seek(start)
            chunk=src.read(count)
            if len(chunk)!=count:
                raise ValueError("读取反馈时发生变化")
            chunks.append(chunk)
            breaks+=chunk.count(b"\n")
        if os.fstat(src.fileno()).st_size!=info.st_size:
            raise ValueError("反馈容量发生变化")
    lines=b"".join(reversed(chunks)).rsplit(b"\n",_RECENT+1)
    skipped=bool(lines[-1])
    reports=[]
    for raw in reversed(lines[:-1][- _RECENT:]):
        try:
            if not raw or len(raw)>=_EACH:
                raise ValueError("反馈记录行过长")
            reports.append(_report(json.loads(raw.decode("ascii"),object_pairs_hook=run_history._fields)))
        except (TypeError,ValueError,RecursionError,OverflowError):
            skipped=True
    return reports,info.st_size+_EACH>_TOTAL,skipped


def png(report):
    """将 report 的定长 RGB 控件截图写成无元数据 PNG 内存字节。预览和导出共用这一实现。"""
    if type(report) is not Report or type(report.pixels) is not bytes or len(report.pixels)!=_SIZE:
        raise ValueError("当前记录没有可预览的局部图")

    def chunk(kind,data):
        """按 PNG 标准封装 kind 和 data，返回长度、类型、内容以及完整性校验值。"""
        return struct.pack(">I",len(data))+kind+data+struct.pack(">I",zlib.crc32(kind+data))

    # 固定 RGB 三通道，每通道 8 位；无隔行，每个扫描行使用 0 号过滤器。
    header=struct.pack(">IIBBBBB",_WIDTH,_HEIGHT,8,2,0,0,0)
    stride=_WIDTH*3
    raw=b"".join(b"\0"+report.pixels[i:i+stride] for i in range(0,_SIZE,stride))
    return (b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR",header)+chunk(b"IDAT",zlib.compress(raw))+chunk(b"IEND",b""))


def export(target,report,*,image=False):
    """将玩家预览并选择的单份 report 写入本机新文件 target。image 仅表示这次是否附控件图，无返回值。"""
    if type(report) is not Report or type(image) is not bool:
        raise ValueError("必须先选择反馈记录")
    path=Path(target)
    if path.suffix.lower()!=".zip" or os.path.isreserved(path) or not path.stem:
        raise ValueError("请选择本机 ZIP 新文件")
    _directory(path.parent)
    if path.is_symlink() or path.resolve()!=path or os.path.lexists(path):
        raise ValueError("目标已存在或发生重定向")
    # ZIP 只来自内存预览，绝不打包原始日志、用户目录或完整截图。固定包内名称，不带本地文件属性。
    payload=io.BytesIO()
    with zipfile.ZipFile(payload,"w",allowZip64=False) as archive:
        archive.writestr(zipfile.ZipInfo("运行步骤.txt"),report.text.encode("utf-8-sig"))
        if image:
            archive.writestr(zipfile.ZipInfo("控件局部.png"),png(report))
    data=payload.getvalue()
    if len(data)>_EACH:
        raise ValueError("当前导出超出单次限制")
    # 独占新建，禁止覆盖。写入前再次核实直接父目录、句柄及链接数，出错也不删除任何文件。
    with path.open("xb") as dest:
        _directory(path.parent)
        info=os.fstat(dest.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or not os.path.samestat(info,path.lstat())
                or path.resolve()!=path or dest.write(data)!=len(data)):
            raise OSError("反馈文件未完整写入")
        dest.flush()
        if os.fstat(dest.fileno()).st_size!=len(data):
            raise OSError("反馈文件大小核对失败")
