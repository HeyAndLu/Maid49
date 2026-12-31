"""一次开始运行中的自动号绑定。只保留本机匿名代号与原进程身份，绝不把截图或号码存入缓存。"""
import re
import time
import unicodedata

import cv2
import numpy as np

from modules.recovery import incidents, ocr_review, retrying, run_trace
from modules.control.vision import vision
from modules.session.account import uid_reader
from modules.session.account.profiles import AUTO, mode, owner_mode


def invalidate(ctx):
    """本人接管、重连或实际换号后，原凭据不能继承到下一次核对。"""
    vars(ctx.stop).pop("_maid49_checked_owner",None)
    vars(ctx.stop).pop("_maid49_reuse_traced",None)


def _stamp(ctx):
    current=vars(ctx)
    if (ctx.stop.is_set() or current.get("_menu_denied") or current.get("_account_pages")
            or current.get("_reconnecting") or current.get("_monthly") or ctx.focus_pending.is_set()):
        return None
    seal=getattr(ctx.stop,"_maid49_window_identity",None)
    watch=current.get("_watch")
    if (seal is None or seal[:2]!=(ctx.game.pid,ctx.game.hwnd) or not watch
            or not watch.armed.is_set() or watch.ctx is not ctx or watch.seal is None
            or watch.seal.identity!=seal or mode(ctx.preferences)!=AUTO):
        return None
    # 同一轮控制器可更换，原窗平移不改变绑定。仅沿用同一个停止事件、实例与游戏日。
    return (seal,ctx.game.size,getattr(ctx.stop,"_maid49_day",None))


def _bound_owner(ctx):
    """核对原窗和原归属。新读数登记时只作冲突检查，不算复用。"""
    record=vars(ctx.stop).get("_maid49_checked_owner")
    if not record:
        return None
    stamp,current=record
    if stamp is None or stamp!=_stamp(ctx) or owner_mode(current)!=AUTO:
        invalidate(ctx)
        return None
    _check_owner(ctx,current)
    return current


def known(ctx):
    """同一份有效绑定第一次实际复用时只记一次事件，不传出账号或窗口标识。"""
    current=_bound_owner(ctx)
    if current is not None and not vars(ctx.stop).get("_maid49_reuse_traced"):
        run_trace.identity(ctx,"reuse")
        ctx.stop._maid49_reuse_traced=True
    return current


def _check_owner(ctx,current):
    """核实名下业务的所有实际归属。仅供手动记账的别名不参与自动号映射。"""
    state=vars(ctx)
    session=state.get("energy_session")
    owners=(state.get("_menu_owner"),state.get("cycle_owner"),getattr(state.get("ledger"),"owner",None),
            getattr(state.get("vine_book"),"owner",None),getattr(ctx.stop,"_maid49_owner",None))
    if session is not None and session.profile==AUTO:
        owners+=session.key,session.expected,session._first_key
    if owner_mode(current)!=AUTO or any(x not in (None,current) for x in owners):
        invalidate(ctx)
        ctx._menu_denied=True
        incidents.signal(ctx,"uid",text_only=True)
        raise RuntimeError("本轮已核账号与当前业务归属冲突")


def bind(ctx,current):
    """新读数与旧绑定只能相同。换号、失效和停止后不保留旧值作为默认身份。"""
    stamp=_stamp(ctx)
    if stamp is None:
        invalidate(ctx)
        return
    _check_owner(ctx,current)
    # 刚已核实本轮窗口、游戏日与全部业务归属。只比较同一绑定中的旧代号。
    previous=vars(ctx.stop).get("_maid49_checked_owner")
    if previous and previous[0]==stamp and owner_mode(previous[1])==AUTO:
        if previous[1]!=current:
            _conflict(ctx)
        return
    vars(ctx.stop).pop("_maid49_reuse_traced",None)
    ctx.stop._maid49_checked_owner=(stamp,current)


def _conflict(ctx):
    invalidate(ctx)
    ctx._menu_denied=True
    incidents.signal(ctx,"uid",text_only=True,expected="自动号")
    raise RuntimeError("当前窗口的账号读数相互矛盾，未沿用本轮绑定")


def _token(image,ctx):
    """只由已授权的左下角读取调用。与普通识字共用权重，完整原串不进入通用结果和日志。"""
    height,width=image.shape[:2]
    if min(height,width)<3:
        return "",0.
    if ctx is not None:
        ctx._check_stop()
    size=max(1,int(48*width/height))
    data=np.zeros((1,3,48,max(size,320)),dtype=np.float32)
    data[0,:,:,:size]=(cv2.resize(image,(size,48)).astype(np.float32)/127.5-1.).transpose(2,0,1)
    # 同一份模型可能正在由普通文字入口首次装入。等锁时也要响应急停、失焦和原时限。
    while not ocr_review._guard.acquire(timeout=.05):
        if ctx is None:
            return "",0.
        ctx._check_stop()
        if time.monotonic()>=ctx.end or ctx.focus_pending.is_set():
            return "",0.
    try:
        if ctx is not None:
            ctx._check_stop()
        model,key,chars=ocr_review._load()
    finally:
        ocr_review._guard.release()
    if ctx is not None:
        ctx._check_stop()
        if time.monotonic()>=ctx.end or ctx.focus_pending.is_set():
            return "",0.
    out=model.run(None,{key:data})[0][0]
    if ctx is not None:
        ctx._check_stop()
    codes=out.argmax(axis=1)
    take=[i for i,n in enumerate(codes) if n and (not i or n!=codes[i-1])]
    if not take:
        return "",0.
    value="".join(chars[codes[i]] for i in take)
    # 保留数字之间的空隙。不能把被隔开的延迟值或另一串数字接到编号后面。
    text=uid_reader._token(unicodedata.normalize("NFKC",value))
    return text,min(float(out[i,codes[i]]) for i in take)


def read_area(area,*,proof=None,ctx=None):
    """原图一次定位，数字和完整前缀分框核对。编号只在核号栈内短暂使用。"""
    l,t,r,b=uid_reader.UID_AREA
    if area is None or area.shape!=(b-t,r-l,3):
        return None
    origins=uid_reader._prefix_origins(area)
    if len(origins)!=1:
        return None
    strip=uid_reader._aligned_strip(area,*origins[0])
    if strip is None:
        return None
    # 延伸到第十六位以外。只按实测字距区分独立的网络图标，不能用十位旧框截短。
    gray=cv2.cvtColor(strip[11:42,31:350],cv2.COLOR_BGR2GRAY)
    strokes=cv2.morphologyEx(gray,cv2.MORPH_TOPHAT,cv2.getStructuringElement(cv2.MORPH_RECT,(7,7)))
    layouts=[v for image,q in ((gray,139),(gray,180),(strokes,75),(strokes,85))
             if (v:=uid_reader._uid_glyphs(image,q,detail=True))]
    if not layouts or len({v[2] for v in layouts})!=1:
        return None
    # 不同背景只合并同一串的外沿，不能从一档取前缀、另一档猜位数。
    count=layouts[0][2]
    left=min(v[0] for v in layouts)
    right=max(v[1] for v in layouts)
    prefix=min(v[3] for v in layouts)
    top=min(v[4] for v in layouts)
    bottom=max(v[5] for v in layouts)
    colon=max(v[6] for v in layouts)
    dx,dy=origins[0]
    if not (0<prefix+dx<left+dx<right+dx<r and t<1035+dy+top<1035+dy+bottom<b):
        return None
    # 两侧留白随实测字高与首末笔移动，数字框左缘须排除冒号。
    pad=max(3,round((bottom-top)/3))
    y0,y1=max(0,top-pad),min(strip.shape[0],bottom+pad)
    start=max(0,prefix-2*pad)
    numeric=max(0,colon+3,left-pad)
    if numeric>left:
        return None
    full,score=_token(strip[y0:y1,start:min(strip.shape[1],right+2*pad)],ctx)
    token=uid_reader._UID.fullmatch(full)
    if not token or not .88<=score<=1:
        return None
    digits,certainty=_token(strip[y0:y1,numeric:min(strip.shape[1],right+pad)],ctx)
    if not .88<=certainty<=1 or not re.fullmatch("[0-9]{6,16}",digits):
        return None
    if digits!=token[1]:
        if proof is not None:
            proof.disputed=True
        return None
    if len(digits)!=count:
        return None
    return digits


def direct(ctx,*,proof=None,agenda_fallback=False):
    """一次原页核号需要相邻双帧。移位后从新位置重新取证，仍用原重读额度。"""
    from modules.session.account.identity import _AccountRead
    proof=proof if proof is not None else _AccountRead()
    start=time.monotonic()
    previous=None
    blank=None
    misses=0
    phase,sent=ctx.phase,ctx.delivered
    while misses<=retrying.MAX_RETRIES:
        if previous is not None:
            ctx.wait(.08)
        elif misses and not retrying.wait_retry(ctx,misses,deadline=ctx.end,report=False):
            break
        ctx.check()
        game,epoch=ctx.game,ctx.focus_epoch
        try:
            area=ctx.account_search_strip()
        except Exception as error:
            if not isinstance(error,RuntimeError) or not vision.dark_frame(error):
                if not ctx.stop.is_set():
                    incidents.signal(ctx,"exception",error=error,text_only=True,expected="自动号")
                raise
            area=None
        captured=area is not None
        try:
            value=read_area(area,proof=proof,ctx=ctx)
        except Exception as error:
            stopped=incidents.stopping(error)
            if stopped is not None:
                raise stopped
            ctx._check_stop()
            # 私有小框和模型异常的原文都不进入日志。模型不可用时允许原有待办分支独立取证。
            incidents.signal(ctx,"exception",text_only=True,expected="自动号")
            return None
        finally:
            area=None
        ctx._check_stop()
        if proof.disputed or value and proof.seen not in (None,value):
            _conflict(ctx)
        if value:
            proof.seen=value
        else:
            incidents.signal(ctx,"uid_blank",text_only=True,attempt=misses+1)
        ctx.check()
        if (ctx.phase,ctx.delivered)!=(phase,sent) or not ctx.same_read_scope(game,epoch):
            invalidate(ctx)
            incidents.signal(ctx,"motion",text_only=True,expected="自动号")
            raise retrying.FrameChanged("核号期间原窗、阶段或送达状态已改变")
        if ctx.game is not game or ctx.focus_epoch!=epoch:
            incidents.signal(ctx,"motion",text_only=True,expected="自动号")
            value=None
            blank=None
        elif agenda_fallback and captured and not value and proof.seen is None:
            # 同一原窗连续两张有效小图都未读清，交既有待办路径。换代、缺帧或有过完整读数时不缩短复核。
            if blank is not None and blank[0] is game and blank[1]==epoch:
                return None
            blank=game,epoch
        else:
            blank=None
        if not value:
            previous=None
            misses+=1
            continue
        if previous is not None and previous[0] is game and previous[1]==epoch:
            ctx.log(f"左下角核号 · v6 两帧一致 · {int((time.monotonic()-start)*1000)} 毫秒")
            return value
        if previous is not None:
            misses+=1
        previous=game,epoch
    return None
