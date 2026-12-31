"""核对选阶时的页面状态与点击区域。"""
from modules.control.vision import vision
from modules.control.evidence import NavChanged, _require


def _choice_page(ctx,frame,point):
    """从原画面和目标行复核关名、当前选中行及可选难度，返回可供点击看护复用的局部识别结果。"""
    from modules.dungeon import tiers
    name,tier,requested,before=ctx._tier_choice
    # 坐标与 tiers.select 同源。周本的选阶列表偏移由 centers 统一提供。
    _require(point==before.point(tier) and before.choose(requested)==tier)
    vision.require_frame(frame)
    page=tiers.entry_page(frame,name)
    state=tiers.inspect(frame,page,name,requested=requested)
    # 不把光标悬停造成的缺字误作切号或换关。未能复核时让上层补读，不发鼠标事件。
    _require(state and state.selected==before.selected and state.point(tier))
    if not requested:
        _require(state==before)
    if not state.accepts(tier,point):
        error=NavChanged("目标阶数已移出原落点，未按下，需重认本行")
        error.frame=frame
        raise error
    return page
