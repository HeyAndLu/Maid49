"""同帧文字补读。主识别先找实际位置，这里只认一个局部，不发输入、不自行取屏。"""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from time import monotonic,perf_counter
import hashlib
import math
import os
import re
import threading
import unicodedata
import weakref

import cv2
import numpy as np


# 随附 RapidOCR 模型声明列出的 v6 small 中文识别器。只读一个离线文件。
MODEL="PP-OCRv6_rec_small.onnx"
DIGEST="6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884"
_PATH=Path(__file__).resolve().parents[2]/"assets"/"ocr"/MODEL
_guard=threading.Lock()
_state=ContextVar("same_frame_ocr",default=None)
_local=threading.local()
_suspended=ContextVar("ocr_privacy_check",default=False)


@contextmanager
def privacy_check():
    """现场隐私检查沿用原识别。禁止为诊断副本再次启用补读器或把它记成业务调用。"""
    token=_suspended.set(True)
    try:
        yield
    finally:
        _suspended.reset(token)


def _notice(ctx,message):
    """通知失败只交公共文字入口，不能覆盖原故障或把停止改写成模型缺失。"""
    from modules.recovery import incidents
    try:
        ctx.log(message)
    except Exception as error:
        stopped=incidents.stopping(error)
        if stopped is not None:
            raise stopped
        incidents.signal(ctx,"exception",error=error,text_only=True)


@contextmanager
def observe(ctx):
    """每次真实推理至多记一次采纳。只记数量和用时，不记识别原文、账号、余额或图片。"""
    current=dict(ctx=ctx,calls=0,accepted=0,hits=0,failures=0,ms=0.,problem=False,primary=0,backup=0,primary_ms=0.,reused=0)
    token=_state.set(current)
    _local.memo=None
    try:
        yield
    finally:
        _state.reset(token)
        _local.memo=None
        if current["calls"] or current["failures"] or current["primary"] or current["backup"]:
            from modules.recovery import run_trace
            run_trace.event(ctx,"识别",{"识别分组":"v6 主读","主读框数":current["primary"],
                "备用框数":current["backup"],"缓存命中":current["reused"],"实际耗时毫秒":round(current["primary_ms"])})
            run_trace.event(ctx,"识别",{"识别分组":"局部识字","补读框数":current["calls"],
                "采纳框数":current["accepted"],"缓存命中":current["hits"],
                "补读故障":current["failures"],"实际耗时毫秒":round(current["ms"])})
            if not ctx.stop.is_set():
                _notice(ctx,f"本地识字 · v6 主读 {current['primary']} 框，同图文字复用 {current['reused']} 框，v3 备用 {current['backup']} 框，补读 {current['calls']} 框，符合字段 {current['accepted']} 框，"
                        f"缓存命中 {current['hits']} 次，异常 {current['failures']} 次，主读 {current['primary_ms']:.0f} 毫秒，补读 {current['ms']:.0f} 毫秒")


@lru_cache(maxsize=1)
def _load():
    """校验同一份内存字节再交付 CPU，字典随权重读取，不依赖外部服务或额外环境。"""
    import onnxruntime as ort
    payload=_PATH.read_bytes()
    if hashlib.sha256(payload).hexdigest()!=DIGEST:
        raise ValueError("局部识字资源与候选不符")
    config=ort.SessionOptions()
    config.intra_op_num_threads=max(1,min(6,(os.cpu_count() or 2)//2))
    config.inter_op_num_threads=1
    config.add_session_config_entry("session.intra_op.allow_spinning","0")
    model=ort.InferenceSession(payload,sess_options=config,providers=["CPUExecutionProvider"])
    alphabet=[""]+model.get_modelmeta().custom_metadata_map["character"].splitlines()+[" "]
    if model.get_outputs()[0].shape[-1]!=len(alphabet):
        raise ValueError("局部识字字表与输出维度不符")
    return model,model.get_inputs()[0].name,alphabet


def _decode(output,alphabet):
    """只折叠连续重复的 CTC 位置。保留原始空格给核号和数值调用方，不在模型层改写文字。"""
    ids=output.argmax(axis=1)
    use=np.flatnonzero((ids!=0)&np.r_[True,ids[1:]!=ids[:-1]])
    if not len(use):
        return "",0.
    value="".join(alphabet[int(i)] for i in ids[use])
    return value,float(output[use,ids[use]].mean())


@lru_cache(maxsize=1)
def _simplified_map():
    """国服统一简体读数。只转换汉字区，每进程一张系统字形表，不缓存实际识别原文。"""
    import ctypes
    chars=''.join(map(chr,range(0x3400,0xa000)))
    mapper=ctypes.WinDLL('kernel32',use_last_error=True).LCMapStringEx
    mapper.argtypes=(ctypes.c_wchar_p,ctypes.c_ulong,ctypes.c_wchar_p,ctypes.c_int,ctypes.c_wchar_p,
                     ctypes.c_int,ctypes.c_void_p,ctypes.c_void_p,ctypes.c_ssize_t)
    mapper.restype=ctypes.c_int
    result=ctypes.create_unicode_buffer(len(chars)+1)
    # LCMAP_SIMPLIFIED_CHINESE，范围内全为单个 UTF-16 码元。长度不符时不得错位套表。
    n=mapper('zh-CN',0x02000000,chars,len(chars),result,len(result),None,None,0)
    if n!=len(chars):
        raise OSError('系统字形表长度不符')
    return {ord(old):new for old,new in zip(chars,result[:n]) if old!=new}


def simplified(text):
    """业务读数统一等价简繁字形，不重写数字、坐标、分隔符、字数或模型置信度。"""
    if not text or text.isascii() or os.name!='nt':
        return text
    state=_state.get()
    # 本轮系统字形表已确认不可用时，不对每个字框重新生成整张表。新任务照常重试。
    if state and state.get('script_warning'):
        return text
    try:
        return text.translate(_simplified_map())
    except (OSError,AttributeError) as error:
        # 系统区域服务不可用时，原文仍可交原有局部补读。只在本轮首次异常时报告。
        if state and not state.get('script_warning'):
            state['script_warning']=True
            ctx=state['ctx']
            from modules.recovery import incidents
            incidents.signal(ctx,'read',error=error,text_only=True)
            _notice(ctx,'本机简繁归一暂不可用，继续用原图识别')
        return text


@contextmanager
def masked_page(frame):
    """本次整页已遮号。只复用相邻两次检测中完全相同的普通字形，不复用位置或操作依据。"""
    state=_state.get()
    if (state is None or state["problem"] or _suspended.get() or frame.flags.writeable
            or frame.dtype!=np.uint8 or frame.shape!=(1080,1920,3)):
        yield
        return
    ctx=state["ctx"]
    def scope():
        return (id(ctx.game),ctx.task_id,ctx.phase,ctx.focus_epoch,ctx.delivered,state["failures"])
    bound=scope()
    last,old=state.pop("prior_page",(None,None))
    new={}
    state["page_lines"]=(old if last==bound else {},new)
    try:
        yield
        if (bound==scope() and not ctx.focus_pending.is_set() and not ctx.stop.is_set()
                and not state["problem"] and new):
            state["prior_page"]=(bound,new)
    finally:
        state.pop("page_lines",None)


class PrimaryRecognizer:
    """RapidOCR 的识别阶段。整页检测后的小块和所有直接取图入口都首先使用同一份 v6。"""

    def __init__(self,legacy):
        self.legacy=legacy

    def __call__(self,images):
        start=perf_counter()
        if not images:
            return [],0.
        # 错误现场保存的隐私复核走独立旧引擎，避免补读器异常时递归进入故障留图。
        if _suspended.get():
            return self.legacy(images)
        state=_state.get()
        if state and state["problem"] or (not state and hasattr(_local,"unavailable")
                                          and _local.unavailable==_resource_stamp()):
            return self.fallback(images,state)
        rows=[("",0.) for _ in images]
        if not _available(state,images[0]):
            return rows,0.
        engine=None
        try:
            engine=_engine(state,images[0])
            if engine is None:
                return self.fallback(images,state)
            model,key,alphabet=engine
            # 按实际宽高比分组，避免短词被长句拉伸。160 是 94 个实标小框和混排验证过的最小留白宽度。
            sizes={i:max(1,math.ceil(48*tile.shape[1]/tile.shape[0]))
                   for i,tile in enumerate(images) if tile is not None and tile.size and tile.ndim==3 and tile.shape[2]==3}
            order=sorted(sizes,key=sizes.get)
            cache=state.get("page_lines") if state else None
            if cache:
                from modules.control.vision import vision
            reused=0
            index=0
            while index<len(order):
                if not _available(state,images[0]):
                    return [("",0.) for _ in images],perf_counter()-start
                # 一批最多六行。限制单批总宽度，不截短一条完整长句。
                count=min(6,len(order)-index)
                while count>1 and count*sizes[order[index+count-1]]>3072:
                    count-=1
                indices=order[index:index+count]
                index+=count
                width=max(160,sizes[indices[-1]])
                # 先确定原批次与留白宽度，再剔除模型输入字节完全相同的行。任何像素变化
                # 都只意味着要照常推理，不影响文字容错。只保留散列和普通标签，不保留截图。
                todo=[]
                for i in indices:
                    size=sizes[i]
                    resized=cv2.resize(images[i],(size,48))
                    glyph=None
                    if cache and resized.dtype==np.uint8 and width<=768:
                        glyph=(width,size,hashlib.sha256(resized).digest())
                        value=cache[0].get(glyph)
                        if value is not None:
                            rows[i]=value
                            reused+=1
                            if len(cache[1])<128:
                                cache[1][glyph]=value
                            continue
                    todo.append((i,glyph,resized))
                if not todo:
                    continue
                data=np.zeros((len(todo),3,48,width),np.float32)
                for slot,(i,_,resized) in enumerate(todo):
                    data[slot,:,:,:sizes[i]]=(resized.astype(np.float32)/127.5-1.).transpose(2,0,1)
                scores=model.run(None,{key:data})[0]
                if len(scores)!=len(todo):
                    raise RuntimeError("v6 识字返回行数与取景数不同")
                for (i,glyph,_),output in zip(todo,scores):
                    text,score=_decode(output,alphabet)
                    word=simplified(text)
                    rows[i]=word,score
                    if (glyph is not None and len(cache[1])<128 and score>.60
                            and (word in _terms or word in vision._PAGE_TEXT)
                            and re.fullmatch("[一-鿿]{2,16}",word) and vision._plain_heading(word)
                            and not any(part in word for part in _PROTECTED+vision._PROTECTED_WORDS)):
                        cache[1][glyph]=rows[i]
                del scores
        except Exception as error:
            _failure(state,images[0],error,loading=engine is None)
            return self.fallback(images,state)
        elapsed=perf_counter()-start
        if state:
            state["primary"]+=len(sizes)-reused
            state["reused"]+=reused
            state["primary_ms"]+=elapsed*1000
        return rows,elapsed

    def fallback(self,images,state):
        """模型或运行环境临时不可用时沿用同一批原图。不得借用其他帧或记录识别原文。"""
        if state:
            state["backup"]+=len(images)
            state["ctx"]._check_stop()
        rows,elapsed=self.legacy(images)
        return [(simplified(text),score) for text,score in rows],elapsed


def _infer(image,engine):
    # 官方识别宽度至少 320。实图若只补到 96 会把“库拉蒂”认成别字。
    h,w=image.shape[:2]
    ratio=48*w/h
    # 单行右缘保留最后一个采样列，避免长于 320 的实测字框被向下取整。
    run=math.ceil(ratio)
    width=max(320,run)
    batch=np.zeros((1,3,48,width),np.float32)
    data=cv2.resize(image,(run,48)).astype(np.float32)/127.5-1.
    batch[0,:,:,:run]=data.transpose(2,0,1)
    model,key,alphabet=engine
    out=model.run(None,{key:batch})[0][0]
    raw,score=_decode(out,alphabet)
    raw=simplified(raw)
    text=re.sub(r"\s+","",raw).replace("／","/").replace("：",":")
    return ("",0.) if _private(text) else (text,score)

def _match(text,names,pattern):
    return bool(text and (not names or text in names) and
                (pattern is None or re.fullmatch(pattern,unicodedata.normalize("NFKC",text))))


def closest_text(text,choices,*,expected=None):
    """已确定区域的文字消歧。短名允许一处错漏，完整长名允许两处；仅取同组唯一最佳候选。
    expected 只表示已有本单或同列的独立证据，不能从空白推断或改写另一个实读的完整选项。
    分数、范围、控件和业务回读由原识别入口负责，不把结果用于账号、数值或付费按钮。
    """
    if not isinstance(text,str) or not text:
        return None
    names=tuple(dict.fromkeys(choices)) if not isinstance(choices,str) else (choices,)
    if text in names:
        return text
    def clean(s):
        return re.sub(r"[\s·•、，。,.|《》()（）]","",s)
    raw=clean(text)
    if not 2<=len(raw)<=42 or not re.fullmatch("[一-鿿]+",raw):
        return None
    winner=None
    best=None
    for name in names:
        if not isinstance(name,str) or not name or abs(len(name)-len(text))>5:
            continue
        word=clean(name)
        if len(word)<2 or not re.fullmatch("[一-鿿]+",word):
            continue
        size=max(len(word),len(raw))
        # 有原单和固定列可对照时，四字商品也允许错两字。数字和其他完整商品从不模糊覆盖。
        # 有原单时对照组内所有竞争项也使用相同误差，不给预期名额外的分数或消歧优势。
        errors=2 if size>=5 or size>=4 and expected else 1
        minimum=1 if expected and size==2 else 2
        if abs(len(word)-len(raw))>errors or set(raw).isdisjoint(word):
            continue
        if word==raw:
            cost=0
        elif _close(raw,word):
            cost=1
        elif errors==2:
            if len(set(raw)&set(word))<2:
                continue
            # 两行编辑距离同时覆盖多字、缺字和错别字。早停只在任何对齐都超过允许差异时触发。
            last=list(range(len(word)+1))
            for i,a in enumerate(raw,1):
                row=[i]
                for j,b in enumerate(word,1):
                    row.append(min(last[j]+1,row[-1]+1,last[j-1]+(a!=b)))
                last=row
                if min(row)>errors:
                    break
            cost=last[-1]
        else:
            continue
        if cost>errors or size-cost<minimum:
            continue
        score=(cost,-(size-cost)/size)
        if best is None or score<best:
            best,winner=score,name
        elif score==best and winner!=name:
            winner=None
    return winner


def nearest_heading(text,requested,family):
    """已知标题栏允许四字标题错两处，仍须在整个题名组内胜出。明确的其他标题和并列不改写。"""
    choices=tuple(dict.fromkeys(n for n in requested if n in family and len(n)>=3))
    if not choices:
        return None
    if text in family:
        return text if text in choices else None
    # 全部候选都参与比较，短标题没有独立上下文时按原有单字容错。
    hit=closest_text(text,family,expected=choices[0] if len(choices)==1 and len(choices[0])>=4 else None)
    return hit if hit in choices else None


def _close(a,b):
    """仅判断一次编辑差异。允许归一还是触发补读，由字段对应的识别入口判断。"""
    if not a or not b or abs(len(a)-len(b))>1:
        return False
    if len(a)==len(b):
        return sum(x!=y for x,y in zip(a,b))<=1
    longer,shorter=(a,b) if len(a)>len(b) else (b,a)
    return any(longer[:i]+longer[i+1:]==shorter for i in range(len(longer)))


@dataclass
class _Reading:
    value:tuple
    accepted:bool=False
    backup:tuple|None=None


def _private(text):
    clean=unicodedata.normalize("NFKC",text)
    return "UID" in clean.upper() or re.search(r"\d{9,}",clean) is not None


def _available(state,frame):
    """先查停止，再查补读资源和画面。不能从缓存绕过急停，也不在这里申请焦点。"""
    if not state:
        return True
    ctx=state["ctx"]
    ctx._check_stop()
    return not (state["problem"] or ctx.focus_pending.is_set() or monotonic()>=ctx.end
                or frame is ctx._frame and ctx.frame_epoch!=ctx.focus_epoch)


def _engine(state,frame):
    """其他线程首次加载期间按短间隔检查停止。无控制器的调用不会无限等锁。"""
    while not _guard.acquire(timeout=.05):
        if not state or not _available(state,frame):
            return None
    try:
        engine=_load()
        if hasattr(_local,"unavailable"):
            del _local.unavailable
        return engine
    finally:
        _guard.release()


def _failure(state,frame,error,*,loading):
    """可选资源失败只影响本次补读。只交真实入参原图，局部拼图或副本不得借另一帧补位。"""
    from modules.control import desktop
    from modules.recovery import incidents
    stopped=incidents.stopping(error)
    if stopped is not None:
        raise stopped
    if isinstance(error,(desktop.Obscured,desktop.WindowMoved,desktop.FocusChange,desktop.InputPending)):
        raise error
    if not state:
        import logging
        if loading:
            _local.unavailable=_resource_stamp()
        incidents.channel_error(error,logging.getLogger(__name__).warning)
        return
    ctx=state["ctx"]
    ctx._check_stop()
    state["failures"]+=1
    state["problem"]=loading
    # 原图是否属于本轮由公共留证层按对象、代次和送达次数复核。不能传 None 借用上一张图。
    original=frame if getattr(frame,"shape",None)==(1080,1920,3) else desktop._NO_CAPTURE
    incidents.signal(ctx,"exception",error=error,frame=original)
    held=getattr(getattr(ctx,"_watch",None),"held",None)
    if state["failures"]==1 and not (ctx.stop.is_set() or ctx._committing or held and held.active):
        _notice(ctx,"本地识字遇到异常，保留同帧备用识别和公共重试")


def _resource_stamp():
    """无任务上下文时避免每个可疑字都重载同一缺失文件。资源变化后可重新加载。"""
    try:
        info=_PATH.stat()
        return info.st_size,info.st_mtime_ns
    except OSError:
        return ()


def _read(frame,box):
    if _suspended.get() or not isinstance(frame,np.ndarray) or frame.ndim!=3 or frame.shape[2]!=3:
        return None
    l,t,r,b=box
    w,h=r-l,b-t
    if (not (0<=l<r<=frame.shape[1] and 0<=t<b<=frame.shape[0])
            or frame.shape[:2]==(1080,1920) and l<420 and b>1035):
        return None
    # 沿用原有单行补读上限。限制的是可疑小框及按 48 行缩放后的模型输入，
    # 不是框心坐标。大搜索区先回到实测字框，不把整片搜索范围送给补读器。
    from modules.control.vision import position
    if min(w,h)<3 or 48*w>position.WIDTH*h:
        return None
    state=_state.get()
    if not _available(state,frame):
        return None
    if not state and hasattr(_local,"unavailable"):
        if _local.unavailable==_resource_stamp():
            return None
        del _local.unavailable
    ctx=state["ctx"] if state else None
    scope=(ctx.game,ctx.focus_epoch,ctx.delivered) if ctx is not None else None
    cache=None
    if not frame.flags.writeable:
        last=getattr(_local,"memo",None)
        if last is None or last[0]() is not frame:
            cache={}
            last=_local.memo=(weakref.ref(frame,lambda _:cache.clear()),cache,scope)
        elif scope is not None and (last[2] is None or last[2][0] is not ctx.game or last[2][1:]!=scope[1:]):
            # 同一旧图即使尚有引用，也不能在平移、切窗或新输入后复用补读结果。
            return None
        cache=last[1]
        if box in cache:
            if state:
                state["hits"]+=1
            return cache[box]
    piece=frame[t:b,l:r]
    # 纯色区域即使三个通道数值不同也没有文字，不能据通道间差异触发补读。
    if not piece.size or not np.ptp(piece,axis=(0,1)).any():
        return None
    start=perf_counter()
    try:
        engine=_engine(state,frame)
    except Exception as error:
        if state:
            state["ms"]+=(perf_counter()-start)*1000
        _failure(state,frame,error,loading=True)
        return None
    if engine is None or not _available(state,frame) or ctx is not None and (
            ctx.game is not scope[0] or (ctx.focus_epoch,ctx.delivered)!=scope[1:]):
        return None
    if state:
        state["calls"]+=1
    try:
        result=_Reading(_infer(piece,engine))
    except Exception as error:
        if state:
            state["ms"]+=(perf_counter()-start)*1000
        _failure(state,frame,error,loading=False)
        result=None
    else:
        if state:
            state["ms"]+=(perf_counter()-start)*1000
    if not _available(state,frame) or ctx is not None and (
            ctx.game is not scope[0] or (ctx.focus_epoch,ctx.delivered)!=scope[1:]):
        return None
    if cache is not None and len(cache)<96:
        cache[box]=result
    return result


def _qualified(text,score,minimum,pattern):
    if not 0<=score<=1:
        return False
    if pattern is None and minimum==.60:
        return score>.60
    # 复用公共原文字表，含经典模式等不可模糊匹配的普通文字。专用数字、金额和
    # 回执的字段门槛仍由调用处给出，不按普通标题放宽。
    if minimum==.65 or minimum==.60 and pattern is not None:
        from modules.control.vision import vision
        if minimum==.65 or text in vision._PAGE_TEXT:
            return vision.literal_score(text,score)
    return score>=minimum


_PROTECTED=("领取","消耗","购买","确认","确定","未","不足","已领","取消","放弃","登录","验证",
            "支付","扣除","兑换","删除","充值","付费","花费","补充","密码","扫码","账号","重置",
            "是否","退出","重新挑战","重新登录","不可","禁用","锁定","已获得","￥","¥")


def _contradicts(raw,word,clear):
    """对照原文字义。低分也不能把支付、否定或身份提示消成普通选项。"""
    a,b=(unicodedata.normalize("NFKC",s) for s in (raw,word))
    if any(a.count(s)!=b.count(s) for s in _PROTECTED):
        return True
    if clear:
        digits=re.findall(r"\d+",a)
        if digits!=re.findall(r"\d+",b):
            return True
        # 原笔数字相同，单位、正负号或小数点不同也不能把它改成期望价。
        if digits and any(a.count(s)!=b.count(s) for s in ("精力","行程","稳定剂","元","则","点","份","%","+","-",".")):
            return True
        if raw in _terms and (raw,word)!=("红藤秘奔","红藤秘弈"):
            return True
    return False


def _alternate(frame,box,reading):
    """在同一小框仅补一次旧引擎。识别原串不进入统计，不能供另一帧使用。"""
    if reading.backup is not None:
        return reading.backup
    state=_state.get()
    if not _available(state,frame):
        return "",0.
    from modules.control.vision import vision
    reader=vision.reader().text_recognizer
    if not isinstance(reader,PrimaryRecognizer):
        return "",0.
    l,t,r,b=box
    try:
        rows,_=reader.fallback([frame[t:b,l:r]],state)
        raw,q=rows[0] if rows else ("",0.)
        text=re.sub(r"\s+","",raw).replace("／","/").replace("：",":")
        reading.backup=("",0.) if _private(text) else (text,float(q))
    except Exception as error:
        _failure(state,frame,error,loading=False)
        # 同一不可写帧的该框已经尝试过备用识别。新帧另读，不让每个调用点重复启动故障引擎。
        reading.backup=("",0.)
        return reading.backup
    return reading.backup if _available(state,frame) else ("",0.)


def reconsider(frame,box,first,*,names=(),pattern=None,minimum=.60):
    """同帧复核指定字段。补读没有满足原字段和保护要求时，保留本帧主读的真实读数。"""
    if not names and pattern is None:
        return first
    if isinstance(names,str):
        names=(names,)
    raw,q=first
    clear=_qualified(raw,q,minimum,pattern)
    if (clear and _match(raw,names,pattern)) or _private(raw):
        return first
    reading=_read(frame,tuple(map(int,box)))
    if reading is None:
        return first
    word,score=reading.value
    qualified=_qualified(word,score,minimum,pattern)
    if not qualified or not _match(word,names,pattern):
        # 两次 v6 都不符，才尝试备用识别。本来就清楚的数字、文字和否定词不接受另一个答案。
        if qualified and (word in _terms or any(c.isdecimal() for c in word)):
            return first
        other,quality=_alternate(frame,box,reading)
        if (not _qualified(other,quality,minimum,pattern) or not _match(other,names,pattern)
                or word and _contradicts(word,other,qualified)):
            return first
        word,score=other,quality
    if raw and raw!=word and _contradicts(raw,word,clear):
        return first
    if not reading.accepted:
        reading.accepted=True
        state=_state.get()
        if state:
            state["accepted"]+=1
    return word,score

# 高频短标签只在业务明确给出候选时复读。公共入口按真实候选建立缺一字索引，
# 能发现高分错字，避免对清楚的字、空白或整页逐行跑第二遍。
_terms=frozenset()
_neighbors={}
_longest=0


def _keys(word):
    yield word
    for i in range(len(word)):
        yield word[:i]+word[i+1:]


def register_terms(words):
    """各玩法交入现有标题。全表原子更新，不从模型错误中学习新词。"""
    global _terms,_neighbors,_longest
    additions=frozenset(w for w in words if isinstance(w,str) and w)
    with _guard:
        terms=_terms|additions
        if terms==_terms:
            return
        index={}
        for word in terms:
            # 两字普通标签也可能只错一个字。索引只触发原图复读，不能用字典直接改结果。
            if len(word)>=3 or len(word)==2 and word not in _PROTECTED and re.fullmatch("[一-鿿]{2}",word):
                for key in _keys(word):
                    index.setdefault(key,set()).add(word)
        _terms=terms
        _longest=max(map(len,terms),default=0)
        _neighbors=index



def suggest(frame,box,first):
    """依赖原始字形与当前词表决定是否补读，绝不输出根据编辑距离猜出的字。"""
    text,q=first
    if not text or len(text)<2 or not re.search("[一-鿿]",text):
        return first
    if text=="红藤秘奔":
        return reconsider(frame,box,first,names=("红藤秘弈",))
    if text in _terms:
        return first if .60<q<=1 else reconsider(frame,box,first,names=(text,))
    if "传间" in text:
        return reconsider(frame,box,first,names=(text.replace("传间","传闻"),))
    if len(text)>_longest+1:
        return first
    matches={s for key in _keys(text) for s in _neighbors.get(key,())
             if (len(s)>2 or len(text)==2 and not any(k in text for k in _PROTECTED)) and _close(text,s)}
    if not matches:
        return first
    return reconsider(frame,box,first,names=matches)


def measured(frame,item,names,minimum=.65):
    """仅补读已有实测文字，不以参考坐标、金额或横向相邻控件代替漏检目标。"""
    if not item.bounds or not names or not item.text:
        return item
    if isinstance(names,str):
        names=(names,)
    if item.text in names and _qualified(item.text,item.confidence,minimum,None):
        return item
    if item.text not in names and (item.text in _terms or not any(
            len(n)>1 and _close(item.text,n) for n in names)):
        return item
    old=item.text,item.confidence
    value=reconsider(frame,item.bounds,old,names=names,minimum=minimum)
    if value==old:
        return item
    from dataclasses import replace
    return replace(item,text=value[0],confidence=value[1])
