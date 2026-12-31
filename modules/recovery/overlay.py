"""只在当前阶段已丢失证据时辅助分流。只看原判定帧，不发送输入，也不认定交易。"""
import cv2
import numpy as np
from modules.control.vision import position,vision


def _outline(frame):
    """用原有的对边算法寻找可能的面板。一个矩形只提示补读，不是弹窗或按钮凭据。"""
    if not isinstance(frame,np.ndarray) or frame.shape!=(1080,1920,3) or frame.dtype!=np.uint8:
        return False

    def edges(strip,gap,window):
        """每个像素都作起点。跨三像素测亮差，避免单像素细线落在固定采样间隙。"""
        gray=cv2.cvtColor(strip,cv2.COLOR_BGR2GRAY).astype(np.int16)
        diff=gray[3:]-gray[:-3]
        shifts=position.RADIUS*2
        half=(len(strip)-1-shifts)//2
        length=half-gap
        if length<3 or diff.shape[1]!=window+shifts:
            return None
        # 滑动累积一次覆盖所有候选，不为每个位移重复取图或运行 OCR。
        def lines(mask):
            scores=cv2.boxFilter(mask.astype(np.uint8),cv2.CV_16U,(window,1),
                                 anchor=(0,0),normalize=False,borderType=cv2.BORDER_CONSTANT)
            return (scores[:,:shifts+1]>=window*.78).astype(np.uint8)
        up,down=lines(diff>24),lines(diff< -24)
        if not up.any() or not down.any():
            return None
        def spans(values):
            # 每个方向都计入最远端最后一个完整的三像素差分。
            return cv2.dilate(values,np.ones((length-2,1),np.uint8),anchor=(0,0),
                              borderType=cv2.BORDER_CONSTANT,borderValue=0)
        up,down=spans(up),spans(down)
        first=slice(0,shifts+1)
        last=slice(half+gap,half+gap+shifts+1)
        return (up[first]&down[last])|(down[first]&up[last])

    # 以中心留白 300×120 为探针。上下和左右边必须支持同一组偏移，不能把不同组件拼成遮罩。
    d=position.RADIUS
    left,top,right,bottom=810,480,1110,600
    width,height=right-left,bottom-top
    horizontal=edges(frame[180-d:901+d,left-d:right+d],height//2,width)
    if horizontal is not None and horizontal.any():
        vertical=edges(frame[top-d:bottom+d,360-d:1561+d].transpose(1,0,2),width//2,height)
        if vertical is not None and (horizontal&vertical.T).any():
            return True
    return False


def hint(frame,*,page=None):
    """返回同帧可信的已知后继或疑似轮廓。只在业务核实不了当前步骤时调用。

    标签仅决定下一步补读的位置。暂停、成功、领取、重开各自还要走原业务检查。
    """
    if frame is None:
        return None
    if page is None:
        page=vision.frame_page(frame)
    if page is not None:
        if page.has("暂停中","返回战斗","是否退出当前战斗","将退出当前历练","继续制作"):
            return "暂停"
        if page.blocking_notice():
            return "操作提示"
        if page.has("已获得","获得奖励","获得道具","点击空白区域关闭","点击空白处关闭"):
            return "奖励提示"
        if page.has("历练成功","挑战成功","挑战失败","历练失败","战斗失败","营业完成","营业失败"):
            return "结算"
        if page.main_menu():
            return "主菜单"
    return "轮廓待核" if _outline(frame) else None


def diagnose(ctx,frame,expected,*,page=None):
    """正常识别未交接时才调用。先用明确的上层决定补读方向，模糊边框只能建议看一眼。

    不保存图像，不换页，不在持键中做二次扫描。失焦或上一帧的信息不参与判断。
    """
    if (frame is None or frame is not getattr(ctx,"_frame",None)
            or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set() or ctx.stop.is_set()
            or getattr(getattr(getattr(ctx,"_watch",None),"held",None),"active",False)):
        return None
    from modules.recovery import run_trace
    state=hint(frame,page=page)
    if (frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set()
            or ctx.stop.is_set()):
        return None
    token=(ctx.phase,ctx.focus_epoch,ctx.delivered,expected,state)
    if getattr(ctx,"_last_overlay_detail",None)!=token:
        ctx._last_overlay_detail=token
        run_trace.observation(ctx,expected=expected,observed=state or "未识别",
                              panel_outline=state=="轮廓待核",blocked_notice=state=="操作提示")
        if state=="轮廓待核":
            ctx.log("原页面未确认，发现疑似边框，只补读当前提示")
        elif state in ("暂停","奖励提示","结算","操作提示"):
            ctx.log("正在核对"+state+"，未重复操作")
    return state
