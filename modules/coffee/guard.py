"""咖啡柜台和计时步骤的按键前复核，结果交还统一看护。"""
from modules.control.vision import vision
from modules.control.evidence import BrewMoving


def _at_counter(frame):
    """核对国服营业台和倒计时，过滤结算、加载和提示遮挡。"""
    from modules.coffee import barista
    return barista._counter(frame) is not None


def _brew(ctx,frame):
    """持键依据本帧火候刻度，奶泡依据实际指针时机。"""
    from modules.coffee import barista
    from modules.coffee import coffee_targets
    stage,base=ctx._brewing
    if ctx.phase!="coffee_play" or stage not in ("加热","奶泡"):
        return False
    # 只比较不该动的步骤文字。动态滑条上有指针、金光和进度动画，整条相减会误报换页。
    try:
        vision.require_frame(frame)
    except vision.TimedOverlay as exc:
        # 尚未发送空格，撤销这一帧的许可。明确的系统或资源提示不在此捕获。
        raise BrewMoving("计时区域有遮挡，未触发本次输入") from exc
    from modules.coffee import coffee_station as station
    if stage=="奶泡" and base is not frame and not station.moved_caption(base,frame,"牛奶打发"):
        raise BrewMoving("奶泡工序过渡，重新对准")
    if ctx.task_id=="peak" and base is not frame:
        from modules.coffee import coffee_peak
        if coffee_peak.stopped(frame):
            raise BrewMoving("本局计时已结束，未再按空格")
    if stage=="加热":
        try:
            before,_=barista._temperature(base)
            current,_=barista._temperature(frame)
        except coffee_targets.HeatMoving as exc:
            raise BrewMoving("等待火候刻度稳定") from exc
        # 两个数均是相对于各自槽口的目标高度。按实际提前松键带的一半判同一目标。
        if abs(current-before)*2>coffee_targets.HEAT_LEAD:
            raise BrewMoving("火候目标已经移动，重读本步")
    else:
        # 金条本身会滑动，临按只看这一帧的真实槽、指针和未满的进度环。
        from modules.coffee.coffee_brewing import PointerMoving
        try:
            target,margin,tip=barista._pointer(frame)
        except PointerMoving as exc:
            raise BrewMoving("重新等候奶泡指针") from exc
        ring=barista._foam_ring(frame)
        if ring is None or ring>=94 or abs(tip-target)>margin:
            raise BrewMoving("指针错过当前窗口，等下一次经过")
    return True
