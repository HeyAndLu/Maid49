"""实战目标、计时器与遮挡检查。"""
import numpy as np
from modules.control.vision import vision
from modules.control.evidence import COMBAT, CombatChanged


def _fight(ctx,frame):
    """用当前画面的目标和计时器复核战斗，停表由战斗观察器判断。"""
    from modules.combat import duel
    proof=vars(ctx).get("_combat")
    if not proof or proof[0] is not ctx._frame or ctx.phase not in COMBAT:
        return False
    reader=proof[1]
    # 先核实这张图及已有的确认层证据。矩形轮廓只在战斗丢失并松键后交给纠错。
    try:
        vision.require_frame(frame)
    except vision.TimedOverlay as exc:
        # 临按出现了另一组操作按钮，原场松键后再判断。
        raise CombatChanged("中央遮挡，未发出本次战斗按键") from exc
    # 发送与决策共用同一组特征，避免决策已放行的动作又被单个时钟图标挡掉。
    if not isinstance(reader,duel.Reader) or not reader.parts or not reader.visible(frame):
        return False
    if np.count_nonzero(reader.clock_detail(frame)>22)<52 or reader.digits is None:
        return False
    if frame is not proof[0]:
        reason=reader.action_change(proof[0],frame)
        if reason:
            # _read_control 持有这张临按新图，在撤销动作前统一交给看护。避免同一帧重复留图。
            reader.rejected=reason
            raise CombatChanged(reason+"，本次按键未发出")
    return True
