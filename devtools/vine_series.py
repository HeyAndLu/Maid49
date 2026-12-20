"""红藤角色与逐关模式。操作只跨本角色的新关，不包含行程领取或加赛。"""
import time
import re

import cv2
import vision
from devtools import activities, duel, field
from engine import vine_ui
from engine.gambit_rules import DECKS

# 展开页和列表页各有两处编号，只有姓名位置准确时才允许姓名补读。
ROLE_NAMES=tuple((number,deck.role) for number,deck in DECKS.items())


def room_id(page,frame):
    """兼容单独读取包厢编号。复用列表的局部证据，若姓名或编号冲突则返回未确认。"""
    state=vine_ui.read_rows(frame,None)
    return state.chapter if vine_ui.same_role(page,state) else 0


# 大厅当前角色展开在左，其他三张竖牌的顶部编号与下方通关进度固定相距约 600 像素。
# 1080p 红蔷薇实测，第二张小牌比两侧低 44 像素。只点竖牌中部，不触碰右下的挑战和解锁位置。
COLUMNS=((1252,746),(1475,790),(1699,746))


class LockedRole(RuntimeError):
    """仅代表实读到目标卡下方的锁。未得到条件时不能猜测可解锁或可购买。"""


def requirement(page,frame):
    """识别展开角色的锁定条件。返回实读编号与知名度要求，不把漫游等级当成账号知名度。"""
    if (not page.has(*vine_ui.NAMES) or not page.has("红藤漫游") or not page.has("秘密交易")
            or page.has("挑战","是否","取消","支付","使用道具") or page.blocking_notice()):
        return None
    # 劳伦实机右下条件中心在 1678,950。动效有时把左框识别成【，仅去掉这一处边框。
    values=[t.text for t in page.labels if 1540<=t.x<=1796 and 923<t.y<978 and t.confidence>=.58]
    condition=r"知名度([0-9]{1,2})级且通关红蔷薇难度[VⅤ]"
    matched={int(m[1]) for raw in values if (m:=re.fullmatch(condition,raw.strip(" 【")))}
    if not matched:
        words,_=vision.reader().text_recognizer([frame[y-h:y+h,x-w:x+w] for x,y,w,h in
                                                ((1679,950,156,17),(1677,949,162,24))])
        matched={int(m[1]) for raw,q in words if q>=.64 and (m:=re.fullmatch(condition,raw.strip(" 【")))}
    if len(matched)!=1:
        return None
    # 用与角色切换相同的编号识别。查找小于当前角色的目标，只取已展开编号，不发出点击。
    info=_chapter_step(page,frame,1)
    if not info or info[0] not in (3,4,5,6):
        return None
    return info[0],matched.pop()


def lock_text(number,rank):
    """从已实际展开的卡片生成可展示说明，不填写账户的当前等级。"""
    return f"{number:02d} {DECKS[number].role} · 需要知名度 {rank} 级且通关红蔷薇 V，未开局"


def _chapter_step(page,frame,wanted,*,inspect=False):
    """读取已展开编号、单步目标位置和实际要展开的编号。只走向目标，不触发角色解锁。"""
    if (wanted not in DECKS or not page.has("秘密交易") or not page.has("红藤漫游") or page.blocking_notice()
            or not page.has(*vine_ui.NAMES) or page.safe().has("确认","放弃","充值","是否","消耗","取消","退出")):
        return None
    # 只认大号字的头两位，紧邻的细横线会被读成小数点。
    boxes=[(202,359,75,65),(204,360,60,58)]
    boxes.extend((x-80,y-600,41,35) for x,y in COLUMNS)
    boxes.extend((x,y,39,21) for x,y in COLUMNS)
    words,_=vision.reader().text_recognizer([frame[y-h:y+h,x-w:x+w] for x,y,w,h in boxes])
    ids=[int(t[:2]) if q>=.54 and re.fullmatch(r"0[1-6][.。]?",t.strip()) else 0 for t,q in words[:5]]
    # 阿芙的 02 有花瓣穿过，实机两个框同时读到 02，单框最低约 0.36。
    # 仅在两个框完全一致或原位姓名也一致时接纳，其他角色仍按清晰的编号核对。
    current=set(ids[:2])-{0}
    raw=[t.strip() for t,q in words[:2]]
    if len(set(raw))==1 and re.fullmatch(r"0[1-6]",raw[0]):
        current.add(int(raw[0]))
    for key,title in ROLE_NAMES:
        if any(t.text==title and 248<=t.x<=417 and 365<t.y<411 for t in page.labels):
            current.add(key)
    if len(current)!=1:
        return None
    number=current.pop()
    if number==wanted:
        return number,None,number
    if wanted<number:
        # 选中阿芙后红蔷薇移到左侧屏外，点击原 Q 图标正上方的左箭头逐个回退。
        # 切换后必须先读到前一个编号，才能继续操作。
        return number,vision.Label("上一个角色",71,531),number-1
    # 01 页面只能看到后面三张竖牌。远处目标先经过一个更近的、确有通关进度的角色。
    # 只走当前编号与目标之间的可见项，下一步必须读回那一张展开后的编号。
    candidates=sorted({i for i in ids[2:] if number<i<=wanted},reverse=True)
    for target in candidates:
        if ids[2:].count(target)!=1:
            continue
        index=ids[2:].index(target)
        x,y=COLUMNS[index]
        progress,confidence=words[5+index]
        # 锁位中央实拍约 530 个金色像素，未锁的 0/3 约 153。中间的锁可以略过，目标锁不点。
        h,s,v=cv2.split(cv2.cvtColor(frame[y-21:y+21,x-29:x+29],cv2.COLOR_BGR2HSV))
        gold=(v>148)&(s>30)&(s<170)&(h>10)&(h<41)
        if gold.sum()>345 and gold[16:33,19:39].sum()>150:
            if target==wanted:
                # 独立预览仅展开竖牌中央查看条件，绝不点击锁、右下解锁、兑换或挑战按钮。
                if inspect:
                    return number,vision.Label("查看条件",x,y-300),target
                raise LockedRole(f"红藤角色 {wanted:02d} 尚未解锁，未点击或购买")
            continue
        if confidence>=.58 and re.fullmatch(r"[0-3]/3",progress.strip()):
            return number,vision.Label(f"角色{target:02d}",x,y-300),target
        if target==wanted:
            return None
    return None


def chapter_target(page,frame,wanted,*,inspect=False):
    """向末次输入核对仅提供当前编号和下一步落点；实际目标仍由角色选择过程读回。"""
    step=_chapter_step(page,frame,wanted,inspect=inspect)
    return step[:2] if step else None


def select(ctx,page,frame,wanted,*,already=False):
    """仅在角色大厅切换到目标竖牌，切换后读回展开编号。没有变更返回假。"""
    marker=_chapter_step(page,frame,wanted,inspect=ctx.task_id=="vine_preview")
    if not marker:
        raise RuntimeError("未读清角色编号和解锁进度，未开始挑战")
    current,button,target=marker
    if current==wanted:
        return False
    if already:
        raise RuntimeError("上次切换后仍未到指定角色，没有重复点击")
    ctx.phase="vine_chapter"
    ctx.vine_chapter_target=target
    try:
        ctx.click(button.x,button.y)
    finally:
        ctx.vine_chapter_target=None
    # 预览锁定卡片与切换可用角色都必须等编号展开，不能把点击当成已达到目标。
    ctx.log(f"红藤角色 · 从 {current:02d} 切换到 {target:02d}")
    until=time.monotonic()+12
    while time.monotonic()<until:
        ctx.check()
        fresh=duel.sample(ctx)
        if fresh is not None:
            view=vision.scan(fresh).safe()
            # 动画第一帧可能仍显示旧角色。仅读展开位，不能把旧竖牌上的锁当作切换失败。
            # 取目标 01 会走“当前编号相等”或“只返回左箭头”分支，不会检测将要切换的牌。
            expanded=_chapter_step(view,fresh,1)
            if expanded and expanded[0]==target:
                ctx.log(f"红藤角色 · 已展开 {target:02d}")
                if target!=wanted:
                    return select(ctx,view,fresh,wanted)
                return True
        ctx.wait(.07)
    raise RuntimeError("未确认角色展开，已保留页面")


def _next(ctx,used,allowed,timeout):
    """等待已结算的真实页面，返回动作名或大厅。只读动画帧，不复用旧的按钮坐标。"""
    until=time.monotonic()+timeout
    while time.monotonic()<until:
        ctx.check()
        # 普通地图导航会拒绝所有带“领取奖励”的页。此处只识别结算出路，取独立原帧，
        # 下方只会匹配跳过或退出；没有领取、消耗、再来一次等操作。
        frame=duel.sample(ctx)
        if frame is not None:
            page=vision.scan(frame).safe()
            if page.blocking_notice():
                raise RuntimeError("竞秘结算有未识别的提示，保留当前页")
            if page.has("秘密交易") and vine_ui.opponent(page,frame):
                return "lobby",None
            if page.has("关卡选择") and vine_ui.room(page,frame):
                return "room",None
            for name in allowed:
                if name not in used and (button:=field.target(page,name,frame)):
                    return name,button
        ctx.wait(.085)
    raise RuntimeError("未看到下一步的结算选项或角色页，保留当前画面")


def conclude(ctx,*,won=True):
    """按实际分叉、统计、报价、首通展示顺序回到列表。每页各执行一次，绝不使用行程。"""
    # 普通局会缺少加赛分叉，败局仅允许关闭统计并退出报价，不自动重新挑战。
    allowed=(("vine_finish","vine_report","vine_skip","vine_exit") if won else
             ("vine_report","vine_leave_offer"))
    labels={"vine_finish":"结算常规回合","vine_report":"查看本局结果","vine_skip":"跳过额外行程奖励",
            "vine_exit":"离开结算展示","vine_leave_offer":"退出本局报价"}
    used=set()
    for _ in range(len(allowed)+1):
        name,button=_next(ctx,used,allowed,30)
        if name in ("lobby","room"):
            return name
        ctx.check()
        # 使用刚读到的同帧文字，发送前仍由输入层核实阶段、落点和新帧按钮轮廓。
        # 分叉按钮有持续扫光，连续三次整图识别只会扩大漏字概率。
        ctx.phase=name
        ctx.click(button.x,button.y)
        used.add(name)
        ctx.log("红藤推关 · "+labels[name])
    raise RuntimeError("本局结算未返回角色页，未再开局")


def progress(ctx,view,settings):
    """从已选择角色的列表开始，依绿勾前进，保留旧局或续打旧局，不重复挑战已通关的档。"""
    import vine
    room=view.room
    chapter=vars(ctx).get("vine_chapter_id",0)
    start=room.cleared
    total=room.total
    label=vine_ui.CHAPTERS[chapter]
    # 最多执行该角色的剩余关数。每次下一关必须由游戏中的实际绿勾证明，不能用估分判断。
    for expected in range(start+1,total+1):
        ctx.check()
        name=vine_ui.DIFFICULTIES[expected-1]
        if room.progress and room.selected!=expected:
            return f"{label} · 有其他难度正在进行，已保留原局"
        if expected>room.available:
            return f"{label} · 已通过 {room.cleared}/{total}，下一档尚未开放"
        ctx.log(f"红藤推关 · {label} · 包厢 {name} · 第 {expected}/{total} 关")
        outcome=vine.run(ctx,difficulty=name,build_deck=settings.build_deck)
        ctx.vine_focus=None
        ctx.log("红藤推关 · "+outcome)
        if not outcome.startswith("竞秘成功"):
            # 失败不主动重开，更不能把结算当成已经通关。
            return f"{label} · 已通过 {expected-1}/{total} · {outcome}"
        conclude(ctx)
        # 首通的展示动画可能回到角色大厅，也可能直接停在包厢列表。
        view,_=activities.prepare(ctx,"vine",chapter=chapter)
        room=view.room
        if room.total!=total or room.cleared!=expected or room.progress:
            raise RuntimeError("结算后关卡进度未更新，保留当前列表，不重复挑战")
        ctx.log(f"红藤推关 · {label} · 已通关 {expected}/{total}")
    return f"{label} · 已通关 {total}/{total} · 本次新增 {total-start} 关，未消费行程"
