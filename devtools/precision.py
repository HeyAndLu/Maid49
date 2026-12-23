"""精确配队仅关闭简化模式中的自动切人和大招，始终保留原有辅助项与处决设置。"""
import cv2
import numpy as np

import vision
from devtools import combat


# 国服 PC 原生 1080p 脱敏实图。首项为操作模式，接着依次为辅助化解、进攻辅助、
# 自动释放处决、自动释放大招、自动释放切人。开关文字都在右列同一中心。
TOP = (546, 644, 741, 838, 935)
ROWS = (470, 567, 664, 761, 860, 956)
X = 1632
NAMES = ("操作模式", *combat.SWITCHES)
TARGETS = ("自动释放切人", "自动释放大招")


def _surface(frame):
    """验证标准战斗设置帧，返回灰度图。中央留白出现新的弹窗文字时立即停止。"""
    if frame.shape != (1080, 1920, 3) or frame.dtype != np.uint8:
        raise RuntimeError("精确配队只支持原生 1920×1080 战斗设置画面")
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    # 设置页插画和扫光会变化，共用已有弹窗检查，避免整片背景的亮点触发误停。
    vision.check_timed_panel(frame)
    return gray


def _menu_matches(gray, opened, rows=ROWS):
    """核实菜单展开方向和当前选项。opened 为空时要求选择圈整列均无高亮。"""
    # 两张实测展开图里「开」圈分别有 141、123 个灰度高于 160 的像素，「关」均为零。
    # 行箭头的同一区域没有高亮。所有阈值间的模糊状态均不允许给出下一步输入。
    strip = gray[:, 1819:1837] > 160
    if not opened:
        return np.count_nonzero(strip[420:995]) < 8
    y = rows[NAMES.index(opened)]
    on, off = y-167, y-94
    return (np.count_nonzero(strip[on-8:on+8]) > 30
            and np.count_nonzero(strip[off-8:off+8]) < 8
            and np.count_nonzero(strip[420:on-12]) + np.count_nonzero(strip[on+12:995]) < 8)


def _read(frame, opened=None, rows=ROWS):
    """核实简化模式及两个轮切相关开关。已展开时只读本行和菜单，其他辅助项不参与。"""
    if not _menu_matches(_surface(frame), opened, rows):
        raise ValueError("自动释放菜单正在变化")
    # 两项沿用国服实测的行中心，上弹菜单会盖住上面两项，因此展开时只看本项。
    visible={name:y for name,y in zip(NAMES,rows) if name in TARGETS and (not opened or opened==name)}
    if not visible or opened and opened not in visible:
        raise ValueError("未读清轮切项目")
    mode=rows[0]
    boxes=[(91,61,178,101),(1550,mode-24,1710,mode+24)]
    boxes.extend((61,y-24,226,y+24) for y in visible.values())
    expected=("战斗","简化模式",*visible)
    targets=dict(visible)
    if opened:
        y=visible[opened]
        targets.update({"当前选项":y-167,"目标选项":y-94})
    for y in targets.values():
        boxes.extend((X-r,y-r,X+r,y+r) for r in (22,26))
    words=vision.words_at(frame,*boxes)
    if len(words)!=len(boxes) or any(word!=label or score<.60
            for (word,score),label in zip(words,expected)):
        raise ValueError("简化模式或轮切项目名称未读清")
    # 开、关只有一个字，仍用大小两个框核对，避免反向切换原本已经关闭的选项。
    tail=words[len(expected):]
    values={name:combat.agree(tail[2*i:2*i+2]) for i,name in enumerate(targets)}
    if "未知" in values.values():
        raise ValueError("开关文字不清晰")
    if opened and (values.pop("当前选项"),values.pop("目标选项"))!=("开","关"):
        raise ValueError("尚未确认菜单中的开和关")
    return values,boxes


def _confirm(ctx, frame, opened=None, rows=ROWS, *, previous=None):
    """在当前滚动位置获取开关状态。只在缺字时重读，已发出的点击或滚轮不重放。"""
    for attempt in range(6):
        ctx.check()
        if attempt:
            vision.wait_retry(ctx,attempt)
            frame=vision.observe(ctx)
            if frame is None:
                continue
        try:
            values,_=_read(frame,opened,rows)
        except (ValueError,vision.TimedOverlay):
            continue
        ctx.check()
        # 此帧已经读清配队开关，后续滚轮和点击无需整页再识别。
        ctx._precision_read=frame
        return None if previous is not None and values==previous else values
    raise RuntimeError("未读清简化模式或轮切开关，未重复操作")


def _mode_center(frame, fallback=None):
    """返回简化模式四字实际纵坐标。国服实机中途接手时第一行可在 452、470、528、546 等位置。"""
    # 取白字中线。长标题比单字“开”“关”宽，避免把下一行误当作第一行。
    white=frame[370:568,1560:1704].min(axis=2)>150
    ink=np.flatnonzero(white.sum(axis=1)>=3)
    for group in np.split(ink,np.flatnonzero(np.diff(ink)>4)+1):
        if group.size<9 or group[-1]-group[0]>31:
            continue
        if white[group].any(axis=0).sum()>=54:
            return 370+int((group[0]+group[-1]+1)//2)
    return fallback


def _rows(y):
    """根据操作模式所在行平移其余五行，统一用于文字识别、下拉选项和点击。"""
    return tuple(v+y-ROWS[0] for v in ROWS)


def _scroll(ctx, before):
    """滚动一次，按实际滚动量重定位两行。返回已核实的开关和行中心。"""
    ctx.check()
    ctx.scroll_settings()
    for _ in range(32):
        ctx.check()
        frame=vision.observe(ctx)
        if frame is None:
            ctx.wait(.06)
            continue
        y=_mode_center(frame)
        if y is not None and 382<=y<=490:
            rows=_rows(y)
            try:
                values,_=_read(frame,rows=rows)
            except (ValueError,vision.TimedOverlay):
                ctx.wait(.04)
                continue
            if any(values[name]!=value for name,value in before.items()):
                raise RuntimeError("滚动前后自动大招状态不一致，未点击")
            ctx._precision_read=frame
            return values,rows
        ctx.wait(.04)
    raise RuntimeError("滚动后未确认自动释放切人，未重复滚动")


def _after_click(ctx, opened=None, *, previous=None, rows=ROWS):
    """点击后轮询下拉菜单的出现或消失。旧帧只能等，确认后才读取文字并复核新帧。"""
    # 最多观察 24 次，按国服约 30 帧每秒的间隔等待，正常情况第一帧即进入识别。
    stale = 0
    # 菜单可能先亮圈再显示单字。文字区内至少有一段明亮笔画才值得做双裁切识别。
    if opened:
        y = rows[NAMES.index(opened)]
        needed = (y-167, y-94)
    else:
        needed = rows[-2:]
    for _ in range(24):
        ctx.check()
        frame=vision.observe(ctx)
        if frame is None:
            ctx.wait(.06)
            continue
        try:
            gray = _surface(frame)
        except vision.TimedOverlay:
            ctx.wait(.06)
            continue
        if (_menu_matches(gray, opened, rows) and all(
                np.count_nonzero(gray[y-12:y+12, X-14:X+14] > 160) > 30 for y in needed)):
            values = _confirm(ctx, frame, opened, rows, previous=previous)
            if values is not None:
                return values
            # 仅两个目标均为旧值时可以再等。局部识别比亮点检查慢，连续 6 次已足够确认未变化。
            stale += 1
            if stale >= 6:
                break
        ctx.wait(.033)
    raise RuntimeError("自动释放菜单未按预期变化，未重复点击")


def configure(ctx, page, frame) -> tuple[str, ...]:
    """在已打开的简化设置页核对开关，仅返回本次实际关闭且已读回的项目名。"""
    ctx.check()
    # 控制器会把其他分辨率缩放至标准图。需单独检查实际客户区尺寸。
    if getattr(getattr(ctx, "game", None), "size", None) != (1920, 1080):
        raise RuntimeError("精确配队仅支持原生 1920×1080 客户区")
    page.safe()
    current = combat.mode_row(page)
    if (not current or current.text != "简化模式" or page.has(
            "取消", "确认", "确定", "不可用", "已锁定", "未解锁", "重新挑战", "领取奖励")):
        raise RuntimeError("未确认简化模式或设置页存在弹窗")
    # 列表滚到一半也能接手。首行实测从 546 到 470，中间每格约 19 像素，同行开关等距移动。
    if abs(current.x-X) > 8:
        raise RuntimeError("简化模式设置栏的位置未确认")
    y=_mode_center(frame,current.y)
    if 382<=y<=490:
        rows=_rows(y)
        values = _confirm(ctx, frame, rows=rows)
    elif 490<y<=TOP[0]+8:
        visible=tuple(row+y-TOP[0] for row in TOP)
        values,rows = _scroll(ctx, _confirm(ctx, frame, rows=visible))
    else:
        raise RuntimeError("简化模式设置栏滚动位置未知，未操作")
    ctx._precision_rows=rows
    changed = []
    for name in TARGETS:
        if values[name] == "关":
            continue
        # 只在收起时已确认该行是开才展开；匹配选中圈、两项文字和未遮挡的各行后只点一次关。
        y = rows[NAMES.index(name)]
        ctx.check()
        ctx.click(X, y)
        visible = _after_click(ctx, name, rows=rows)
        if any(values[key] != value for key, value in visible.items()):
            raise RuntimeError("菜单展开时原有设置已变化，未选择关闭")
        ctx.check()
        ctx.click(X, y-94)
        updated = _after_click(ctx, previous=values, rows=rows)
        if updated != {**values, name: "关"}:
            raise RuntimeError(f"{name}未关闭或另一个轮切开关出现变化，已停止")
        values = updated
        changed.append(name)
    return tuple(changed)
