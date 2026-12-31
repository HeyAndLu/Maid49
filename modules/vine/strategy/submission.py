"""手牌临按只读复核。控件随新帧移动，原选择、原回合和本次未发动作不能变。"""
import re

import cv2
import numpy as np

from modules.control.vision import position,vision
from modules.vine import reading, table
from modules.vine.strategy import table_fields, vine_ui


def remember_turn(ctx,frame,page,cards,expected):
    """登记核实过的本手字形。仅用于本手选牌和紧随其后的首次提交，交易和接手不沿用。"""
    ctx._vine_turn_view=None
    if (ctx.task_id!="vine" or ctx.phase!="vine_submit" or frame is not ctx._frame
            or ctx.frame_epoch!=ctx.focus_epoch or not expected or ctx.focus_pending.is_set()
            or vine_ui.table_view(page) is None or not page.vine() or page.blocking_notice() or vine_ui.guide_topic(page)
            or vine_ui.teaching_step(page,frame)):
        return
    regions={}
    for item in page.labels:
        word=table_fields.clean(item)
        if word in ("出牌","弃牌"):
            key=word
        elif (count:=re.fullmatch(r"(出牌|弃牌)(?:次数)?:?([0-7])",word)):
            if int(count[2])!=expected[3 if count[1]=="出牌" else 4]:
                return
            key=count[1]+"次数"
        elif re.fullmatch(r"回合:?"+re.escape(expected[0]),word):
            key="回合"
        elif re.fullmatch(r"\d{1,2}/\d{1,2}",word) and position.inside(item.x,item.y,table_fields.SIZE):
            key="张数"
        elif (position.inside(item.x,item.y,(1480,138,1900,179)) and
              re.fullmatch(r"(?:(?:我方|对方)(?:得分)?:?)?[0-9,]+",word)):
            # 完整得分行或拆出来的数字都须保存。位置由 table.status 在原图上按两列分过组。
            key="分数"+str(item.x)
        else:
            continue
        if not item.bounds or key in regions:
            return
        l,t,r,b=map(int,item.bounds)
        if not (0<l<r<1920 and 0<t<b<1080):
            return
        regions[key]=(l,t,r,b)
    if (not {"出牌","弃牌","出牌次数","弃牌次数","回合","张数"}<=regions.keys()
            or sum(k.startswith("分数") for k in regions)<2):
        return
    # 合并标签共用同一测量框，只再比右侧次数。分离标签保留自己的完整数字框。
    for name in ("出牌","弃牌"):
        l,t,r,b=regions[name]
        if regions[name+"次数"]==regions[name]:
            regions[name+"次数"]=((l+r)//2,t,r,b)
    ctx._vine_turn_view=(ctx.game,ctx.focus_epoch,ctx.delivered,expected,tuple(c["card"] for c in cards),
                         frame,tuple(regions.items()))


def _steady_field(base,frame,kind,box):
    """用当前帧完整字形确认静态栏。原位置不稳定就回到公共范围重定位，绝不据此直接报错。"""
    l,t,r,b=box
    # 出牌和弃牌会随是否选牌改变亮暗，字形梯度可跨越这种变化。
    if kind in ("出牌","弃牌"):
        return vision.same_feature(base,frame,box,.83)
    if kind in ("出牌次数","弃牌次数"):
        return r-l>=3 and vision.same_feature(base,frame,box,.91)
    old=base[t:b,l:r]
    new=frame[t:b,l:r]
    if np.array_equal(old,new):
        return True
    # 计分与回合的最后一位也要看，不能让同一前缀或大块相同背景盖过局部数字变化。
    if not vision.same_feature(base,frame,box,.91):
        return False
    change=cv2.absdiff(old,new).max(axis=2)>46
    return not np.any(cv2.boxFilter(change.astype(np.uint8),cv2.CV_16U,(6,6),normalize=False)>13)


def _same_turn(ctx,frame,cards,expected,*,claim=None):
    """只复用这一手已看清的字段含义。每次都检查本帧图像，牌序、抬起集合仍由调用者逐张重认。"""
    if claim is None:
        registered=vars(ctx).get("_vine_turn_view")
    else:
        binding=vars(ctx).get("_vine_submit_view")
        if not binding or binding[0] is not claim:
            return False
        registered=binding[1]
    if (not registered or not vision.clear_frame(frame) or ctx.stop.is_set() or ctx.focus_pending.is_set()
            or ctx.task_id!="vine" or ctx.phase!="vine_submit" or ctx.frame_epoch!=ctx.focus_epoch
            or vars(ctx).get("_payment") is not None or vars(ctx).get("_vine_submit") is not claim):
        return False
    game,epoch,start,turn,order,base,regions=registered
    if (game is not ctx.game or epoch!=ctx.focus_epoch or not 0<=ctx.delivered-start<=5
            or turn!=expected or tuple(c["card"] for c in cards)!=order):
        return False
    if vision.frame_page(frame) is not None and frame is not base:
        # 如果本帧已有完整识别，必须使用它，包括新出现的对话框和错误提示。
        return False
    if claim is not None:
        # 核实的是出、弃牌控件本身。原图没有实测字框或新图笔画变化时，仍由整桌读数重定位。
        button=claim[4]
        if (frame is base or not button.bounds or button.text not in ("出牌","弃牌")
                or tuple(button.bounds)!=dict(regions).get(button.text)):
            return False
    if not all(_steady_field(base,frame,key,box) for key,box in regions):
        return False
    return True


def submission_matches(ctx,frame,claim):
    """仅核实新帧的同手静态栏及当前送达凭据，不代替逐张认牌和已抬集合的确认。"""
    return _same_turn(ctx,frame,claim[2],claim[1],claim=claim)


def selecting_table(ctx,frame,cards,expected):
    """选牌专用。一次局部变化只触发同帧完整复核，不会令原点获准点击或直接打断牌局。"""
    # 临按帧与上一帧必然是两张图。逐张看实际牌列、抬起集合和本手字段，
    # 仅在牌桌变化或遮挡时重读整桌。提交前仍独立核实最终牌组。
    quick=_same_turn(ctx,frame,cards,expected)
    stats=vars(ctx).get("_vine_select_stats")
    if stats is not None:
        stats[0 if quick else 1]+=1
    if quick:
        return True
    page=current_table(frame,cards,expected)
    if page is None:
        return False
    if frame is ctx._frame:
        remember_turn(ctx,frame,page,cards,expected)
    return True


def current_table(frame,cards,expected):
    """从当前帧核实原轮次、双方分数及次数。已在教学、过场或遮挡中就没有普通选牌资格。"""
    if not expected or not vision.clear_frame(frame):
        return None
    page=vine_ui.table_view(vision.recognized(frame))
    if (page is None or page.blocking_notice() or vine_ui.guide_topic(page) or vine_ui.teaching_step(page,frame)
            or table.decision(page)[0]!="牌桌"):
        return None
    page=table.counters(page,frame)
    if table.status(page)!=expected:
        return None
    table._hand_count(page,cards)
    return page


def same_hand(ctx,frame,*,hovering=False):
    """核对原牌桌和待选位置。悬停变形时先验原牌列，不完整交给同次看护的新图。"""
    step=vars(ctx).get("_hand_step")
    proof=vars(ctx).get("_vine_hand_proof")
    if (not step or not proof or proof[0] is not step or ctx.task_id!="vine" or ctx.phase!="vine_submit"
            or ctx.focus_pending.is_set() or ctx.stop.is_set() or ctx.frame_epoch!=ctx.focus_epoch
            or vars(ctx).get("_payment") is not None or vars(ctx).get("_vine_submit") is not None):
        return False
    source,cards,chosen,index=step
    _,expected,bound=proof
    if (source is not ctx._frame or frame is source or bound[0] is not ctx.game or bound!=reading.scope(ctx)
            or not expected or not 5<=len(cards)<=12 or not 1<=index<=len(cards)
            or index in chosen or len(chosen)>=5 or cards[index-1].get("press") is not True
            or sum(bool(c.get("press")) for c in cards)!=1):
        return False
    try:
        # checked_selection 逐张核牌序、花色、抬升及可见牌纸内的原落点，不写回当前帧坐标。
        # 悬停牌列未成形时等本次看护的后继帧。牌列完整后仍须在该独立帧核全牌桌。
        actual=table.selected_cards(frame,cards,lifting=hovering)
        if actual is None:
            if not hovering:
                ctx._watch.note_block("motion",frame,click=True,expected="牌局",sent_count=0)
            return None
        if actual!=chosen or not selecting_table(ctx,frame,cards,expected):
            ctx._watch.note_block("motion",frame,click=True,expected="牌局",sent_count=0)
            return False
        return True
    except (table_fields.ChangingTable,table_fields.ConflictingTable,vine_ui.Moving,vision.TimedOverlay) as exc:
        ctx._watch.note_block("motion",frame,exc,click=True,expected="牌局",sent_count=0)
        return False
    except Exception as exc:
        ctx._watch.note_block("exception",frame,exc,click=True,expected="牌局")
        raise
