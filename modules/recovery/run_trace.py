"""本地任务明细。只记录脚本事件，不记录玩家按键、账号输入、识别原文或桌面内容。"""
from datetime import datetime, timedelta
from numbers import Integral
import hashlib
import json
import os
import re
import stat
import sys
from time import monotonic
import uuid

from modules.management.resources import state_paths

# 启动和任务共享组号，单项另有独立编号。同一秒、同名任务也不靠时间猜归属。
TOTAL=512*1024**2
PER_RUN=24*1024**2
FILES=4096
MAX_EVENTS=100000
LINE=8192
ID=re.compile(r"[a-f0-9]{32}")
DIGEST=re.compile(r"[a-f0-9]{64}")
SCENE=re.compile(r"[0-9]{8}-[0-9]{6}-[0-9]{6}-[a-f0-9]{8}")
KINDS=("开始","结束","阶段","识别","取帧","准备输入","已发出","松开","结果确认","点击未确认","补点许可",
       "等待重读","重新读屏","异常","现场","步骤","绑定窗口","重开","账目","输入保护","进度","识别恢复","流程","菜单重新定位","取消补点","资源控件复核",
       "资源控件重新取景","剧情控件复核")
# 预览和归档都使用这些固定字段。详情只接受代码登记过的文字和数值。
FIELDS={"焦点代次","画面代次","输入序号","操作次数","待核笔数","位置","热键","类型","识别依据","具体阶段",
        "读帧数","读帧耗时","当前帧序号","原控件一致","未见生效","本步编号","本轮顺序","同页证据","已发至当前毫秒","宽度","高度","脚本模式","限时秒数","最大动作数","是否补点","目标","异常类别",
        "原因","回执","帧龄毫秒","步骤已用毫秒","关卡","杯次","调用位置","业务位置","实际耗时毫秒",
        "补读框数","采纳框数","主读框数","备用框数","缓存命中","补读故障","转镜分段数",
        "序号","输入序号范围","检查结果","间隔秒","剩余毫秒","识别分组","用户界面","程序版本",
        "读屏","报错留图","系统","编号","来源","本局状态","凭据状态","重试上限","受限动作","上次输入后毫秒","原位置","已送达",
        "实测横坐标","实测纵坐标","基准横坐标","基准纵坐标","横向偏移","纵向偏移","双箭头","原号已绑定","补点","重定位次数"}
# 任何原始日志都不直接写文件。优先使用项目已有的固定显示词表，再补充业务上的少量完整句式。
_SAFE_MESSAGES=(
    r"咖啡制作 · 第 [1-9][0-9]? 杯 · (?:咖啡豆|配料|加热|奶泡)",
    r"已点击一次开始，票价 [0-9]{1,2} 点行程",
    r"营业完成 · 点击一次领取 · 费用 [0-9]{1,2} 点",
    r"营业奖励已核账 · 已确认到账",
    r"牛奶打发进度 [0-9]{1,3}% · 继续对准金色区域",
    r"牛奶打发 · 第 [1-4] 次命中窗口，按前进度 [0-9]{1,3}%",
    r"奶泡指针已移动 · 等下一次经过",
    r"牛奶打发 · 进度仍为 [0-9]{1,3}% · 等指针重新经过亮区，剩余 [1-4] 次",
    r"牛奶打发 · 本次释放后仍在等结果",
    r"已看到上局营业失败，复核零道具及左侧退出，不点重新挑战",
    r"旧局左侧退出已发出，等待原窗口的营业列表",
    r"已确认待办事项 · 城中漫游，开始核对左下角 UID",
    r"已点击咖啡卡，正在核对是否进入地点地图",
    r"火候读数未确认，已松开空格，等本局下一步",
    r"已核实四张卡，点击第一张的咖啡杯",
    r"已看到工坊地图，核对左右地名、奖励预览和快速移动",
    r"快速移动已发出，等待室内画面和咖啡机标记",
    r"(?:咖啡工坊地点|咖啡机交互|咖啡工坊柜台)  ·  (?:两帧核对|同页核对) [0-9]{1,6} 毫秒",
    r"停步复核 · 重新读取咖啡工坊柜台",
    r"已复核原窗口主菜单 · 待办事项与下排菜单标志一致",
    r"火候控制 · 目标 [0-9]{1,4}",
    r"咖啡豆 · 原单和全部对勾复核一致，已补一次下一步，等配料标题",
    r"已确认第二格为配料，切到配料页重新核实",
    r"已核实营业列表，原局未发出领奖或重开操作",
    r"本局已报错，核实安全退出入口，不在局内继续尝试",
    r"已核实退出和原局记录，只重新进入本次原目标一次",
    r"同一目标重开后再次报错，已经保留本轮记录，停止追加开局",
    r"本局已开始，未确认领奖，不自动重开。行程以下次刷新为准。",
    r"已核实游戏主菜单，准备交给本次任务",
    r"已从待办返回原窗口主菜单，继续核对任务归属",
    r"待办 UID 连续两帧一致，正在返回主菜单",
    r"已确认主菜单，打开待办事项核对 UID",
    r"已复核原窗口主菜单[，。]?",
    r"已按离开工坊，等待城市画面",
    r"已核实活动名称与交互位置，等待列表",
    r"鼠标已移开(?:菜单文字|按钮和提示)",
    r"原地多次识别仍未确认入口，正尝试返回主菜单",
    r"已核实主菜单，重新尝试当前未完成项",
)
_MESSAGE=re.compile("(?:"+"|".join(_SAFE_MESSAGES)+")")
_PRIVATE=re.compile(r"[\r\n\x00-\x1f]|[a-z]:[\\/]|\\\\|@|https?://|[0-9]{7,}|[0-9a-f]{24,}|(?:UID|编号|账号)\s*[：:=]?\s*[0-9]",re.I)


def _folder(create=False):
    from modules.management.orchestration import feedback
    folder=state_paths.ROOT/"排查明细"
    feedback._directory(state_paths.ROOT,missing=create)
    if create and not state_paths.ROOT.exists():
        state_paths.ROOT.mkdir(exist_ok=True)
    feedback._directory(state_paths.ROOT)
    if create and not folder.exists():
        folder.mkdir(exist_ok=True)
    feedback._directory(folder)
    return folder


def _quota(folder):
    used=0
    with os.scandir(folder) as entries:
        for index,entry in enumerate(entries,1):
            if index>=FILES or entry.is_symlink():
                return 0
            info=os.stat(entry.path,follow_symlinks=False)
            if (info.st_nlink!=1 or not stat.S_ISREG(info.st_mode)
                    or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                return 0
            used+=info.st_size
            if used>=TOTAL:
                return 0
    return min(PER_RUN,TOTAL-used)


def _text(value):
    return type(value) is str and len(value)<=360 and not _PRIVATE.search(value)


def _value_allowed(key,value):
    """写入和导出使用相同的校验。位置变化可以朝左、朝上，其他计数保持原有界限。"""
    if key in ("横向偏移","纵向偏移","横向差值","纵向差值"):
        return type(value) is int and -1920<=value<=1920
    return _text(value) or type(value) is bool or type(value) is int and -1<=value<=2147483647000


def _warning(history):
    if history is not None:
        history._feedback_warning=True


# 长任务普通进度不能挤掉现场索引和终态。总上限不变，按事件重要程度逐级预留。
# 256 个异常位置约占十万条的 0.26%，按每条 1 KiB 预留，磁盘不足时最多占本轮额度的 1/16。
_PRIORITY=frozenset(("开始","异常","点击未确认","账目","输入保护","现场","结束"))


def _reserve(kind,limit):
    """给最终回执单独保留一行空间。其他阶段可用的剩余字节和条数随当前容量收缩。"""
    if kind=="结束":
        return 0,0
    if kind=="现场":
        return 1,min(LINE,limit//64)
    if kind in _PRIORITY:
        return 17,min(24*1024,limit//32)
    return 256,min(256*1024,limit//16)


def gap(history):
    """诊断失败不打断看护。没有启用逐条日志时不创建新记录或改变本机偏好。"""
    trace=getattr(history,"_trace",None)
    if trace and not trace["closed"]:
        trace["lost"]+=1
        _warning(history)


def begin(history,stop):
    """按真实的本次启动事件分组，不写入受理版本摘要或用户资料。不可用时仅提示日志缺口。"""
    history._trace=None
    try:
        from modules.management.orchestration import feedback,version_info
        if not feedback._enabled(history):
            return
        group=getattr(stop,"_maid49_diag_group",None)
        if type(group) is not str or not ID.fullmatch(group):
            group=uuid.uuid4().hex
            if stop is not None:
                stop._maid49_diag_group=group
        folder=_folder(True)
        capacity=_quota(folder)
        if capacity<LINE:
            raise OSError("排查日志容量已满")
        key=uuid.uuid4().hex
        history._trace=dict(key=key,group=group,limit=capacity,queued=[],written=0,bytes=0,lost=0,
                            notes=0,images=0,hash=hashlib.sha256(),last=monotonic(),closed=False,broken=False)
        p=history._prefs
        put(history,"开始",{"程序版本":version_info.PRODUCT,"脚本模式":"自动核号" if p.recognize_uid else "单号",
                            "报错留图":p.save_failure_scene,"系统":sys.platform+" / Python "+sys.version.split()[0]})
        flush(history,force=True)
    except Exception:
        _warning(history)
        history._trace=None


def _origin(depth):
    """栈上只提取项目模块名、函数和行号，不记录绝对路径、参数或变量。"""
    from modules.recovery.failure_scene import location
    f=sys._getframe(depth)
    for _ in range(12):
        if f is None:
            break
        module=f.f_globals.get("__name__","")
        if module not in ("modules.recovery.run_trace","modules.recovery.clicks","modules.recovery.incidents",
                          "modules.control.desktop","modules.management.orchestration.run_history","modules.recovery.retrying"):
            origin=location(f,f.f_lineno)
            if origin:
                return origin
        f=f.f_back
    return ""


def payment_state(ctx,history):
    """仅解释当前操作绑定的票。上一笔结清后可能仍有送达标记，不据此推断下一笔付款。"""
    state=vars(ctx)
    payment,ticket=state.get("_payment"),state.get("coffee_ticket")
    if payment is None:
        if ticket is not None and history is not None and not history.pending:
            return "保留本局页面信息，当前无在途票据"
        return ""
    if payment is state.get("_reward_quote"):
        return "开局报价未提交" if payment is ticket else "本次报价未提交"
    sent=state.get("_sent")
    status="系统已接收，待核实" if sent is True else "尚未发送" if sent is False else "送达未确认"
    if ticket is not payment:
        return "本笔已登记，"+status
    prepared=state.get("_coffee_prepared")
    if state.get("_coffee_delivered") is ticket or (prepared and prepared[0] is ticket):
        return "本局领取已登记，"+status
    opened=state.get("_coffee_opened")
    if opened and opened[0] is ticket:
        return "已有开局回执，尚未确认领取"
    return "本局开局已登记，"+status


def put(history,kind,values=None,*,ctx=None,origin=False,now=None,scene=None):
    """输入看护内只登记整数和受限文字。文件写入在普通阶段、已松键的异常点及结束时进行。"""
    trace=getattr(history,"_trace",None)
    if not trace or trace["closed"]:
        return
    try:
        from modules.recovery import incidents
        from modules.management.orchestration import run_history
        # 未在清单登记的新事件要明确报缺口，不能让一条未知事件导致整批已保存的明细无法导出。
        reserved,_=_reserve(kind,trace["limit"])
        if kind not in KINDS or trace["written"]+len(trace["queued"])>=MAX_EVENTS-reserved or trace["broken"]:
            gap(history)
            return
        moment=now if now is not None else monotonic()
        data={}
        for k,v in (values or {}).items():
            if k not in FIELDS and k not in incidents.NUMBERS.values() and k not in incidents.FLAGS.values() and k not in incidents.STATES.values():
                continue
            if isinstance(v,Integral) and type(v) is not bool:
                v=int(v)
            if _value_allowed(k,v):
                data[k]=v
        if ctx is not None:
            data.update({"焦点代次":ctx.focus_epoch,"画面代次":ctx.frame_epoch,
                         "输入序号":ctx.delivered,"操作次数":ctx.actions,"待核笔数":len(history.pending)})
            data["当前帧序号"]=getattr(ctx,"_trace_frames",0)
            if vars(ctx).get("camera_segments"):
                data["转镜分段数"]=ctx.camera_segments
            if ctx.last_frame:
                data["帧龄毫秒"]=max(0,int(1000*(moment-ctx.last_frame)))
            if status:=payment_state(ctx,history):
                data["凭据状态" if "本局状态" in data else "本局状态"]=status
            if getattr(ctx,"coffee_ticket",None) is not None:
                level=getattr(ctx.coffee_ticket,"level",None)
                if type(level) is int:
                    data["关卡"]=level
        if origin and (where:=_origin(2)):
            data["业务位置"]=where
        tick=max(0,int(1000*(moment-history._start)))
        item=[tick,kind,run_history.stage_key(history._stage),data,scene]
        trace["queued"].append(item)
    except Exception:
        gap(history)


def event(ctx,kind,values=None,*,origin=False):
    put(getattr(ctx,"run_record",None),kind,values,ctx=ctx,origin=origin)


# 只允许固定事件，不接收编号、匿名代号、原始读数、账本对象或截图。
_IDENTITY={
    "direct":("原页核号","左下角两帧一致，归属另核"),
    "fallback":("备用待办","原页未读清，准备转待办"),
    "agenda":("待办核号","已核实待办页，开始读号"),
    "pair":("待办核号","待办两帧一致，返回主菜单"),
    "returned":("待办核号","已回主菜单，归属另核"),
    "reuse":("同轮核号","原窗及本轮归属一致，沿用已核结果"),
}
_IDENTITY_LINES={
    "左下角未读清，转待办核号":"fallback",
    "待办 UID 连续两帧一致，正在返回主菜单":"pair",
    "已从待办返回原窗口主菜单，继续核对任务归属":"returned",
}


def identity(ctx,code):
    """仅记录已经发生的核号步骤。沿用由 known 成功分支显式报告，不能凭缓存存在推断。"""
    if type(code) is not str or code not in _IDENTITY:
        return
    group,result=_IDENTITY[code]
    event(ctx,"识别",{"识别分组":group,"检查结果":result},origin=True)


def message(ctx,text):
    """只复用经过产品显示词表约束的短句，未知字符串丢弃，不导出游戏识别原文。"""
    history=getattr(ctx,"run_record",None)
    if not getattr(history,"_trace",None) or type(text) is not str or len(text)>512:
        return
    try:
        from modules.management.orchestration import live_messages
        # 日志回调转成枚举。耗时、页签及外来字符串都不原样写入身份事件。
        step=_IDENTITY_LINES.get(text)
        if re.fullmatch(r"左下角核号 · v6 两帧一致 · [0-9]+ 毫秒",text):
            step="direct"
        elif text.startswith("已确认待办事项 · ") and text.endswith("，开始核对左下角 UID"):
            step="agenda"
        if step:
            identity(ctx,step)
            flush(history,ctx=ctx)
            return
        if re.fullmatch(r"营业奖励已核账 · 已到账，费用 [0-9]{1,2} 点",text):
            line="营业奖励已核账 · 已确认到账"
        elif re.fullmatch(r"已点击一次开始，票价 [0-9]{1,2} 点行程",text):
            line="已点击一次开始，票价已核实"
        elif re.fullmatch(r"营业完成 · 点击一次领取 · 费用 [0-9]{1,2} 点",text):
            line="营业完成 · 点击一次领取，等待到账"
        else:
            line=text if _MESSAGE.fullmatch(text) else live_messages.describe(text)
        if line and _text(line):
            put(history,"进度",{"具体阶段":line},ctx=ctx)
        flush(history,ctx=ctx)
    except Exception:
        _warning(history)


def flush(history,*,ctx=None,force=False):
    trace=getattr(history,"_trace",None)
    if not trace or trace["closed"] or trace["broken"] or not trace["queued"]:
        return
    try:
        if ctx is not None:
            held=getattr(getattr(ctx,"_watch",None),"held",None)
            if getattr(ctx,"_committing",False) or getattr(ctx,"_brewing",None) or held and held.active:
                return
        # 同批可有多张原帧。只写到首个未完成附件之前，按对象认行，绝不把排队中的现场写成缺图。
        count=len(trace["queued"])
        if getattr(history,"_battle_scan",None):
            from modules.recovery import failure_scene
            if not failure_scene.settle_frame(history):
                first=history._battle_scan[0].row
                count=next(i for i,row in enumerate(trace["queued"]) if row is first)
                if not count:
                    return
            force=True
        if not force and count<100 and monotonic()-trace["last"]<4.:
            return
        folder=_folder()
        file=folder/(trace["key"]+".jsonl")
        blob=bytearray()
        good=notes=images=0
        for event_row in trace["queued"][:count]:
            data=(json.dumps(event_row,ensure_ascii=False,separators=(",",":"))+"\n").encode("utf8")
            _,reserve=_reserve(event_row[1],trace["limit"])
            if len(data)>LINE or trace["bytes"]+len(blob)+len(data)>trace["limit"]-reserve:
                gap(history)
                continue
            blob.extend(data)
            good+=1
            if event_row[4]:
                notes+=1
                images+=int(bool(event_row[4][2]))
        if not blob:
            history._battle_receipt=None
            del trace["queued"][:count]
            return
        if file.is_symlink() or file.resolve()!=file:
            raise OSError("明细位置改变")
        with file.open("ab" if trace["bytes"] else "xb") as out:
            info=os.fstat(out.fileno())
            if (not stat.S_ISREG(info.st_mode) or file.is_symlink() or not os.path.samestat(info,file.lstat())
                    or info.st_nlink!=1 or info.st_size!=trace["bytes"] or file.parent!=_folder() or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                raise OSError("明细文件已变化")
            if out.write(blob)!=len(blob):
                raise OSError("明细写入不完整")
            out.flush()
            if os.fstat(out.fileno()).st_size!=info.st_size+len(blob):
                raise OSError("明细文件大小不符")
        trace["hash"].update(blob)
        trace["bytes"]+=len(blob)
        trace["written"]+=good
        # 只把成功写入且核过长度的索引计入导出清单。被容量拒绝的事件已经记入缺口。
        trace["notes"]+=notes
        trace["images"]+=images
        trace["last"]=monotonic()
        if getattr(history,"_battle_receipt",None):
            from modules.recovery import failure_scene
            # 容量不够时也要释放本批回执引用，不能拿下一批的写入冒充本批成功。
            failure_scene.confirm_index(history,trace["queued"][:count] if good==count and not trace["lost"] else ())
        del trace["queued"][:count]
    except Exception:
        trace["broken"]=True
        history._battle_receipt=None
        trace["lost"]+=len(trace["queued"])
        trace["queued"].clear()
        _warning(history)


def finish(history,result):
    trace=getattr(history,"_trace",None)
    if not trace or trace["closed"]:
        return None
    from modules.management.orchestration import run_history
    if getattr(history,"_battle_scan",None):
        from modules.recovery import failure_scene
        failure_scene.settle_frame(history,wait=True)
    put(history,"结束",{"回执":run_history.RESULTS[result],"待核笔数":len(history.pending)})
    flush(history,force=True)
    trace["closed"]=True
    if not trace["written"]:
        return None
    return dict(id=trace["key"],group=trace["group"],events=trace["written"],lost=trace["lost"],
                images=trace["images"],notes=trace["notes"],size=trace["bytes"],digest=trace["hash"].hexdigest())


def valid_meta(meta):
    return (type(meta) is dict and set(meta)=={"id","group","events","lost","images","notes","size","digest"}
            and all(type(meta[k]) is str and ID.fullmatch(meta[k]) for k in ("id","group"))
            and type(meta["digest"]) is str and DIGEST.fullmatch(meta["digest"])
            and all(type(meta[k]) is int and 0<=meta[k]<=2147483647 for k in ("events","lost","images","notes","size"))
            and 1<=meta["events"]<=MAX_EVENTS and 1<=meta["size"]<=PER_RUN
            and meta["images"]<=meta["notes"]<=meta["events"])


def _verified(file,digest,limit):
    """只读本轮清单中已登记的本机原件。文件名、句柄、大小和内容摘要须一致。"""
    if type(digest) is not str or not DIGEST.fullmatch(digest):
        raise ValueError("明细指纹无效")
    info=file.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or not 0<info.st_size<=limit
            or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT or file.resolve()!=file):
        raise ValueError("明细文件不可用")
    with file.open("rb") as stream:
        if not os.path.samestat(info,os.fstat(stream.fileno())):
            raise ValueError("明细文件变化")
        data=stream.read(info.st_size+1)
        if (len(data)!=info.st_size or not os.path.samestat(info,file.lstat())
                or hashlib.sha256(data).hexdigest()!=digest):
            raise ValueError("明细记录或附件与原记录不符")
    return data



def _observed_fields(values):
    from modules.recovery import incidents
    data={}
    for k,v in (values or {}).items():
        if incidents.number_allowed(k,v):
            data[incidents.NUMBERS[k]]=int(v)
        elif k in incidents.FLAGS and type(v) is bool:
            data[incidents.FLAGS[k]]=v
        elif k in incidents.STATES and type(v) is str and v in incidents.TAGS:
            data[incidents.STATES[k]]=v
    return data


def observation(ctx,**values):
    """记录实际定位值，不保留用户、订单、聊天或画面上其他可识别的字符串。"""
    h=getattr(ctx,"run_record",None)
    if not getattr(h,"_trace",None):
        return
    try:
        data=_observed_fields(values)
        if data:
            put(h,"识别",data,ctx=ctx,origin=True)
    except Exception:
        _warning(h)


def incident(history,ctx,code,error,values,origin):
    """业务上报先登记数据和代码行。截图开关关闭时仍可定位读错、补点、终止的先后。"""
    if not getattr(history,"_trace",None):
        return
    try:
        from modules.recovery import incidents,failure_scene
        if code not in incidents.REASONS:
            return
        data={"原因":incidents.REASONS[code],"编号":code}
        data.update(_observed_fields(values))
        if origin:
            # 关闭现场图时也记录最接近业务的调用位置，避免只剩公共包装函数。
            data["调用位置"]=origin.splitlines()[-1].removeprefix("调用位置  ")
        if code in ("uid","uid_blank") or (values or {}).get("expected")=="自动号":
            location=data.get("调用位置","")
            if location.startswith("modules/session/account/corner_identity.py "):
                data["识别分组"]="原页核号" if location.endswith("  direct") else "同轮核号"
            elif location.startswith("modules/session/account/menu_identity.py "):
                data["识别分组"]="待办核号"
            else:
                data["识别分组"]="核对账号归属"
        lines=failure_scene._stack(error) if error is not None else []
        if lines:
            data["异常类别"]=lines[0]
        put(history,"异常",data,ctx=ctx,origin=True)
        for number,line in enumerate(lines,1):
            put(history,"流程",{"调用位置":line.strip(),"序号":number},ctx=ctx)
    except Exception:
        _warning(history)


def read(meta,started):
    """校验一轮完整的结构、顺序、长度及摘要，再生成可读文本所用的逐条事件及附件标识。"""
    from modules.management.orchestration import run_history
    from modules.recovery import incidents
    if not valid_meta(meta):
        raise ValueError("缺少本轮排查编号")
    blob=_verified(_folder()/(meta["id"]+".jsonl"),meta["digest"],meta["size"])
    if len(blob)!=meta["size"] or blob.count(b"\n")!=meta["events"] or not blob.endswith(b"\n"):
        raise ValueError("明细行数不符")
    allowed=FIELDS|set(incidents.NUMBERS.values())|set(incidents.FLAGS.values())|set(incidents.STATES.values())
    start=datetime.strptime(started,"%Y%m%d-%H%M%S")
    seen=set()
    # 先验证内容再交给导出方，损坏的日志不能冒充已完整导出的任务。
    for number,raw in enumerate(blob.split(b"\n")[:-1],1):
        if len(raw)>LINE:
            raise ValueError("单条明细过长")
        value=json.loads(raw.decode("utf-8"),object_pairs_hook=run_history._fields)
        if type(value) is not list or len(value)!=5:
            raise ValueError("明细内容有误")
        tick,kind,stage,data,ref=value
        if (type(tick) is not int or not 0<=tick<=run_history.MAX_SECONDS*1000 or kind not in KINDS
                or type(stage) is not str or run_history.stage_key(stage,history=True)!=stage
                or type(data) is not dict or not set(data)<=allowed
                or any(not _value_allowed(k,v) for k,v in data.items())):
            raise ValueError("明细字段无法核实")
        if ref is not None:
            if (kind!="现场" or type(ref) is not list or len(ref)!=3 or not all(type(k) is str for k in ref)
                    or not SCENE.fullmatch(ref[0]) or not DIGEST.fullmatch(ref[1])
                    or ref[2] and not DIGEST.fullmatch(ref[2]) or ref[0] in seen):
                raise ValueError("现场索引不能确认")
            seen.add(ref[0])
        when=start+timedelta(milliseconds=tick)
        yield ({"顺序":number,"相对毫秒":tick,"本机估时":when.isoformat(" ",timespec="milliseconds"),
                "事件":kind,"阶段":run_history.stage_name(stage),"阶段代号":stage,
                "详情":data,"关联现场":ref[0] if ref else None},ref)


def attachment(ref,image=False):
    """仅在本轮明确的文件清单内按摘要读取，绝不搜集相邻时间的其他玩家记录。"""
    from modules.recovery import failure_scene
    from modules.management.orchestration import feedback
    stamp,notice,photo=ref
    if not SCENE.fullmatch(stamp):
        raise ValueError("异常现场编号无效")
    folder=failure_scene.directory(create=False)
    feedback._directory(folder)
    if image:
        data=_verified(folder/(stamp+".jpg"),photo,failure_scene.MAX_IMAGE)
        if not data.startswith(b"\xff\xd8") or not data.endswith(b"\xff\xd9"):
            raise ValueError("图片格式异常")
    else:
        data=_verified(folder/(stamp+".txt"),notice,failure_scene.MAX_TEXT)
        if not data.decode("utf-8-sig").startswith("49号女仆  "):
            raise ValueError("不能确认现场记录格式")
    return data
