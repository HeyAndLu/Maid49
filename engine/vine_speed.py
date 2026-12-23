"""红藤牌桌倍速。每轮只在首次完整牌桌上核对，同号连续牌局可复用。"""
from dataclasses import dataclass

import numpy as np
import vision
from engine import vine_ui


@dataclass(repr=False)
class _SpeedCheck:
    """保存本轮窗口和账号绑定，以及是否已核对、是否未读清、是否已给过一次教学后补读机会。"""
    key:tuple
    checked:bool=False
    unread:bool=False
    deferred:bool=False


def reset(ctx):
    """清除当前控制器的倍速记录。断线后不能沿用上一次登录的动画设置。"""
    ctx._vine_speed_check=None


def _state(ctx):
    """按本轮窗口和已有的账号绑定返回检查状态，绑定不足时不得发出切速操作。"""
    game=getattr(ctx,"game",None)
    window=getattr(game,"pid",None),getattr(game,"hwnd",None)
    if not all(type(n) is int and n>0 for n in window):
        reset(ctx)
        return None
    # 普通局不额外读号。若本轮已为行程核账或构筑存档识别账号，身份变化后重新检查。
    session=getattr(ctx,"energy_session",None)
    book=getattr(ctx,"vine_book",None)
    key=(window,session,getattr(session,"key",None),getattr(book,"owner",None))
    state=getattr(ctx,"_vine_speed_check",None)
    if state is None or state.key!=key:
        state=ctx._vine_speed_check=_SpeedCheck(key)
    return state


def read(frame):
    """读取 1080p 左上角倍速，两份局部裁切须完整一致，缺少小数点绝不猜测。"""
    if frame is None or frame.shape[:2]!=(1080,1920):
        return None
    # 第二包厢实机中心 (205,59)，大框会把边线识别为标点。两种小框分别实测约 0.78 和 0.77。
    tiles=[frame[52:66,193:217],frame[50:68,191:219]]
    if min(float(np.std(t)) for t in tiles)<12:
        return None
    reads,_=vision.reader().text_recognizer(tiles)
    words={w.strip().lower().replace("×","x") for w,q in reads}
    if len(reads)!=2 or len(words)!=1 or min(q for _,q in reads)<.65:
        return None
    return {"1.0x":1,"1.5x":1.5,"2.0x":2}.get(words.pop())


def _active(page):
    """仅接收普通牌桌，排除教学、结算、付费、换店和待确认操作。"""
    return page.safe().vine() and not page.has("点击","引导","结算","确认","取消","行程","桌边服务",
                                            "领取","消耗","回合开始","放弃","重试","退出","竞秘成功")


def after_guide(ctx):
    """仅释放被首次图文教学打断且从未点过的检查。已确认过二倍或已切速的窗口保持原样。"""
    state=_state(ctx)
    if state and state.checked and state.unread and not state.deferred:
        state.checked=state.unread=False
        state.deferred=True
        ctx.log("首次倍速核对被教学遮住，等牌桌恢复后再核实一次")


def ensure(ctx,page,frame):
    """首次完整牌桌核实二倍，返回是否因切速或新遮罩而需丢弃原图。"""
    state=_state(ctx)
    if state is None or state.checked:
        return False
    ctx.check()
    if not _active(page):
        return False
    # 读取时若因失焦抛错可在归焦后重新检查。一旦尝试切速，本轮不再从头发起。
    value=read(frame)
    # 牌桌刚展开时倍速角标可能比手牌晚绘制。只在初次检查内追加只读采样。
    # 即使画面没有恢复也不能让后面的每手牌反复进入本段逻辑。
    for number in range(1,vision.MAX_RETRIES+1):
        if value:
            break
        vision.wait_retry(ctx,number)
        other=vision.observe(ctx)
        if other is None:
            continue
        check=vision.scan(other)
        if vine_ui.guide_topic(check.safe()):
            state.checked=state.unread=True
            after_guide(ctx)
            return True
        if not _active(check):
            break
        value=read(other)
    button=vision.Label("倍速",205,59)
    sent=False
    # 允许 1→2 或 1→1.5→2。只接受新的已核实档位，停在旧档绝不重复点击。
    misses=0
    for _ in range(3+vision.MAX_RETRIES):
        ctx.check()
        if not value:
            break
        if misses and not vision.wait_retry(ctx,misses):
            break
        other=vision.observe(ctx)
        if other is None:
            misses+=1
            continue
        check=vision.scan(other)
        if vine_ui.guide_topic(check.safe()):
            if not sent:
                state.checked=state.unread=True
                after_guide(ctx)
            return True
        observed=read(other) if _active(check) else None
        if observed!=value:
            # 玩家已手动切到另一档时，以最新候选重新取证。已发切速不得倒回旧档。
            if observed and (not sent or observed>before):
                value=observed
            misses+=1
            continue
        if value==2:
            state.checked=True
            ctx.log("本次运行已核实红藤 2 倍速，后续牌局直接复用")
            return sent
        if sent and value!=1.5:
            break
        try:
            fresh=vision.unchanged(ctx,other,button)
        except vision.FrameChanged:
            # 还未发出本次切速，放弃旧按钮。失焦、急停和账户提示继续向上报告。
            misses+=1
            continue
        if read(fresh)!=value:
            misses+=1
            continue
        ctx.check()
        # 只使用本轮同一绑定下的读数。发出点击前先记下本次尝试，失焦打断不能重复补点。
        if _state(ctx) is not state:
            raise RuntimeError("红藤窗口或账号发生变化，未继续切换倍速")
        state.checked=True
        ctx.click(button.x,button.y)
        sent=True
        misses=0
        ctx.log(f"红藤当前 {value:g} 倍，已点击一次，等待倍速变化")
        before=value
        value=None
        # 最多等待约两秒的刷新，切走、F9 和未见变化均不得继续轮点。
        for _ in range(12):
            ctx.wait(.07)
            newer=vision.observe(ctx)
            if newer is None:
                continue
            current=read(newer)
            if current and current>before:
                value=current
                break
    state.checked=True
    if not sent and not value:
        state.unread=True
    ctx.log("本次未读清红藤 2 倍速，保持当前速度继续，不再重复点击")
    return sent
