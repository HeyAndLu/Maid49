"""只有同一笔奖励点交互才可继续寻路。"""
from modules.control.vision import vision
from modules.control.evidence import _require, SeekChanged


def _seek_prompt(frame):
    """在原帧核实奖励提示，只有尚未判清的中央轮廓可交回寻路预算，明确弹窗照常拦截。"""
    from modules.dungeon.repeat import beacon
    try:
        vision.require_frame(frame)
        return beacon.interaction(frame)
    except vision.TimedOverlay as exc:
        error=SeekChanged("奖励交互暂时遮挡，未按键")
        error.frame=frame
        raise error from exc
    except SeekChanged as error:
        error.frame=frame
        raise


def _confirm_seek(proof,fresh,point,moving):
    """临按判据抛出前携带真实复核图。看护撤销 review_frame 后仍能交回首错。"""
    try:
        _review_seek(proof,fresh,point,moving)
    except (SeekChanged,vision.TimedOverlay) as error:
        error.frame=fresh
        raise


def _review_seek(proof,fresh,point,moving):
    """转向、短步或交互前重查同一奖励点。方向、交互和真实对准均需另行判断。"""
    from modules.dungeon.repeat import beacon
    _require(point is None)
    vision.require_frame(fresh)
    if proof.kind in ("寻找视角","俯仰回正"):
        _require(moving)
        if not vision.exploration(fresh) or proof.kind=="寻找视角" and beacon.interaction(fresh):
            raise SeekChanged("发现新提示，停止转镜重新识别")
        # 只在寻找丢失的白标时截断大转向。绕障本来就看得见白标，仍可按原方向小转。
        if proof.kind=="寻找视角" and not beacon.locate(proof.frame) and beacon.locate(fresh):
            raise SeekChanged("已找回白标，重新对准")
        return
    if proof.kind=="奖励交互":
        # 真正按 F 之前必须重新读两个裁剪框，移动和开启奖励不能互借凭据。
        _require(not moving)
        if not beacon.interaction(fresh):
            raise SeekChanged("奖励文字暂时消失，未按 F")
        return
    _require(proof.kind=="奖励标记")
    hud=vision.exploration(fresh)
    if not hud or not hud.world() or beacon.interaction(fresh):
        # 快捷栏被特效遮住或刚进入 F 的范围，取消步行，不能借用移动许可交互。
        raise SeekChanged("探索提示变化，重新观察")
    current=beacon.locate(fresh)
    if not current:
        raise SeekChanged("暂时失去奖励标记，原地重新定位")
    # 转向时图标自然会位移，步行前偏离旧目标超过其小图定位误差时重新计算方向。
    previous=beacon.locate(proof.frame)
    # 目标已转到画面中央或越过中线，撤销剩余角度。只读下一帧，再决定是否需要细调。
    # 从屏外进入有米数的实标时立即刹车。外圈背向标志的横坐标会先增大，不以单次增大反向。
    if moving and previous and not previous.meters and current.meters:
        raise SeekChanged("奖励距离已可读，先核实位置")
    if moving and previous and not current.meters and abs(current.x-356)<118:
        # 背后箭头可能几乎不横移。光圈转到画面中央即截断大转向，让上层重看两帧再决定走路。
        aligned=beacon.ring_center(fresh,current)
        if aligned is not None and abs(aligned-356)<=46:
            raise SeekChanged("光圈已转入视野，重新定位")
    if moving and previous and abs(previous.x-360)>56 and (
            abs(current.x-360)<=46 or (current.x-360)*(previous.x-360)<0):
        raise SeekChanged("标记已接近中心，重读方向")
    if not moving:
        if not previous or not previous.same_marker(current):
            raise SeekChanged("当前目标或方向已变化，取消这一步")
        # 跨过方向分界或超过原标记自身半宽时按新图复核光圈与方向，不能凭旧步长继续。
        if not previous.close(current,radius=9):
            view=beacon._in_view(proof.frame,fresh,previous,current)
            if not view or abs(view[0]-356)>(54 if current.meters else 46):
                raise SeekChanged("奖励仍可见但当前朝向未对准，取消这一步")
