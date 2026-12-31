"""订单配料识别、材料选择与勾选复核。"""
from dataclasses import dataclass

from modules.recovery import clicks, restart
from modules.coffee.coffee_clicks import send

import cv2
import numpy as np
from modules.control.vision import vision,position
from modules.coffee import coffee_station as station, coffee_locate as locate

from modules.coffee.coffee_counter import (
    _counter,
    _same_counter,
    _stage,
)


class RecipeMoving(RuntimeError):
    """材料图案、对勾与按钮处于过渡。仅退回原订单复核，不能代替失焦、急停或资源提示。"""

    def __init__(self,message,*,slot=None,match_pct=None,gap_pct=None,cached=None):
        super().__init__(message)
        # 仅传本帧有依据的整数、布尔值。未参与匹配的空格没有分数，不能伪记为零分。
        self.details={k:v for k,v in (("slot",slot),("match_pct",match_pct),("gap_pct",gap_pct),
                                      ("cached",cached)) if v is not None}


def _mix_tiles(ctx):
    """仅返回当前焦点代次、同一局已经实读的完整九格配料架。"""
    saved=vars(ctx).get("_coffee_mix_tiles")
    return saved[1] if saved and saved[0]==ctx.focus_epoch and len(saved[1])==9 else ()


def _first_card(frame):
    """只取首行头像中央和原有的订单条，不含倒计时外圈或第二位顾客。"""
    # 末格右缘在客户区 x=531，横向头像校正最多再用 10 像素，整格始终保留。
    card=station.order(frame,(68,238,541,300))
    if card is None:
        raise RecipeMoving("首行顾客和订单位置有歧义，等同一行稳定")
    return card


def _same_card(base,current):
    """逐格核实原单。整条边缘相似可能掩盖末格换料或同形糖浆换色。"""
    return all(_bean_card(base,current))


def _bean_card(base,current):
    """单独比头像和每件实物，不把首行右侧透出的动画背景算作材料。"""
    avatar=vision.same_feature(base,current,(0,0,61,62),.80)
    dx=dy=0
    if not avatar:
        # 整排先按顾客和材料在各向 150 范围定位。再在头像内对齐圆心估计偏差和换杯上浮，
        # 只取一次平移，后续所有材料复用，不能把相邻订单、左边一格和右边另一格拼起来。
        face=base[12:50,10:51]
        scores=cv2.matchTemplate(current[:62,:61],face,cv2.TM_CCOEFF_NORMED)
        _,peak,_,(x,y)=cv2.minMaxLoc(scores)
        if peak>=.90 and vision.same_feature(face,current[y:y+38,x:x+41],(0,0,41,38),.80):
            avatar=True
            dx,dy=x-10,y-12
    top,bottom=max(0,-dy),min(57,57-dy)
    # _first_card 从客户区 x=68 起。首件在 200，槽距 101，避开外围圆框及上方顾客计时。
    for slot in range(4):
        x=200+101*slot-68
        a=base[top:bottom,x-28:x+28]
        b=current[top+dy:bottom+dy,x+dx-28:x+dx+28]
        if a.shape!=b.shape or a.shape[1]!=56:
            return avatar,False
        filled=[v.std()>=16 and (slot<2 or np.count_nonzero(v.max(axis=2)>112)>=34) for v in (a,b)]
        if not any(filled) and slot:
            continue
        if (not all(filled) or not vision.same_feature(a,b,(0,0,56,bottom-top),.80)
                or cv2.matchTemplate(b,a,cv2.TM_CCOEFF_NORMED)[0,0]<.80):
            return avatar,False
        if slot:
            first,second=(_syrup_group(v[14:,19:37]) for v in (a,b))
            if first is not None and second is not None and first!=second and (_syrup_shape(a) or _syrup_shape(b)):
                return avatar,False
    return avatar,True


@dataclass
class OrderTurn:
    """原订单及窗口代次只用于区分同一格或同一翻页，不依赖右上角营收。"""
    card:np.ndarray
    epoch:int
    stage:str

    def readings(self,frame):
        avatar,strip=_bean_card(self.card,_first_card(frame))
        return dict(avatar_same=avatar,strip_same=strip,order_same=avatar and strip)


def _locked_card(base,frame):
    """跨步骤仍须是原单。沿用第二格已有的上浮范围，两块证据必须在同一纵向偏移处吻合。"""
    if _same_card(base,_first_card(frame)):
        return True
    found=position.find_template(frame,(68,238,541,300),base,min_score=.90,gap=.06)
    if not found:
        return False
    x,y,_=found
    # 真正匹配到的整单仍须属于当下第一行。不能把第二位顾客的同款配方当作原单。
    move=station.order_move(frame)
    if move is None or abs(y-(269+move[1]))>=31 or abs(x-(304+move[0]))>=50:
        return False
    return _same_card(base,frame[y-31:y+31,x-236:x+237])


@locate.memo_frame
def _first_bean(frame):
    """新单就绪和配方比较使用同一帧首格。只保存逻辑格号，临按新图仍须重新比实物。"""
    return _match(frame,station.slot(frame,0),264)


def _unselected_bean(frame):
    """换杯只认首行第一格与现有豆袋唯一匹配，成品杯、空位、下行候单均无效。"""
    image=station.slot(frame,0)
    if image is None or image.std()<16:
        return None
    try:
        if _marks(frame,"咖啡豆"):
            return None
        return _first_bean(frame)
    except RecipeMoving:
        return None


def _syrup_group(tile):
    """沿用配料架的蓝、黄、红三组色相。液体像素太少或颜色接近时不分组。"""
    if tile is None or not tile.size:
        return None
    h,s,v=cv2.split(cv2.cvtColor(tile,cv2.COLOR_BGR2HSV))
    # 蓝瓶在浅色台面上会透光。先看高饱和液体，再用瓶身区域内的主色，忽略白色反光。
    for ok in ((s>123)&(v>110),(s>64)&(v>82)):
        groups=[int(np.sum(ok&m)) for m in ((h>=88)&(h<=124),(h>=17)&(h<38),(h<=13)|(h>=172))]
        a,b=sorted(groups)[-2:]
        if b>=max(12,tile.shape[0]*tile.shape[1]//33) and b>2*a:
            return groups.index(b)
    return None


def _complete_item(frame,tiles,x,y):
    """图案贴边时在原位四周重新找整件。三列间距 145，落入相邻行列的同款图样不能替换原格。"""
    move=station.cell_move(frame,y,x)
    center=locate.point(x,y,move)
    if center is None:
        return False
    cx,cy=center
    hits=[]
    for tile in tiles:
        hit=position.find_template(frame,(x-61,y-77,x+61,y+72),tile,min_score=.72,gap=.08)
        if not hit:
            continue
        px,py,_=hit
        # 位移限制作用在实际卡心。图样在卡内偏心不再叠加到整张卡的 150 范围。
        if not position.near(cx,cy,x,y) or not (cx-61<=px<cx+61 and cy-77<=py<cy+72):
            return False
        hits.append((px,py))
    return (len(hits)>=2 and all(abs(a-hits[0][0])<tiles[0].shape[1]//2
                                and abs(b-hits[0][1])<tiles[0].shape[0]//2 for a,b in hits))


def _match(frame, sample, row=None, *, direct_mix=False):
    """在当前帧的货架内比较订单图案。row 限制豆子和杯型行，成功返回格子中心。"""
    # 同一订单进入首位会短暂上浮。先定位材料中心，再按格子比较，避免把圆框误当成糖浆。
    if sample is None or sample.shape[:2]!=(58,56):
        raise RecipeMoving("订单图案没有完整显示")
    tiles=[cv2.resize(sample,None,fx=s,fy=s) for s in (1.26,1.30,1.34,1.38)]
    results=[]
    clipped=set()
    for x in (1507,1652,1797):
        for y in ((row,) if row else (264,490,716)):
            area=station.cell(frame,x,y)
            if area is None:
                raise RecipeMoving("货架移出完整范围，不能跨列匹配")
            candidates=[]
            for tile in tiles:
                response=cv2.matchTemplate(area,tile,cv2.TM_CCOEFF_NORMED)
                _,value,_,(u,v)=cv2.minMaxLoc(response)
                candidates.append((value,0<u<response.shape[1]-1 and 0<v<response.shape[0]-1))
            score,complete=max(candidates)
            if not complete:
                clipped.add((x,y))
            results.append((score,x,y))
    results.sort(reverse=True)
    score,x,y=results[0]
    if (x,y) in clipped and not _complete_item(frame,tiles,x,y):
        raise RecipeMoving("材料图案贴边，未核实完整原格",match_pct=round(100*max(0.,min(1.,score))),
                           gap_pct=round(100*min(1.,score-results[1][0])))
    # 三种糖浆共用细颈玻璃瓶。外轮廓相同，以瓶中央液体的饱和色区分香草、榛果和焦糖。
    if row is None and y==490 and (not direct_mix or _syrup_shape(sample)):
        group=_syrup_group(sample[14:,19:37])
        if group is not None:
            col=(1507,1652,1797)[group]
            actual=_syrup_group(station.cell(frame,col,490,-10,-23,11,32))
            # 同形糖浆用订单与实物的颜色消歧，无须再要求它比另一种同形瓶高八个百分点。
            if (actual==group and ((col,490) not in clipped or _complete_item(frame,tiles,col,490))
                    and any(s>.60 and sx==col and sy==490 for s,sx,sy in results)):
                return col,490
            # 轮廓最高分不能压过已经读到的异色。缺少颜色证据时同列仍走下面的独立匹配。
            if col!=x or actual is not None and actual!=group:
                raise RecipeMoving("糖浆颜色与实测材料列冲突，等待原格读清")
    # 接手第二格没有选豆页的杯型排除证据。沿用 _mix_in_second 的更高整架分数和领先幅度。
    minimum,gap=(.72,.10) if direct_mix else (.67,.08)
    if direct_mix and score<minimum and not _first_mix_shape(sample):
        # 只有接手时才可能需要分辨第二格是已选杯型还是配料。货架缺失、截断等错误仍走纠错。
        return None
    if score<minimum or score-results[1][0]<gap:
        raise RecipeMoving(f"材料匹配未分清，最高 {score:.2f}、其次 {results[1][0]:.2f}",
                           match_pct=round(100*max(0.,min(1.,score))),
                           gap_pct=round(100*min(1.,score-results[1][0])))
    return x,y


def _read_marks(frame,rows):
    """返回当前货架的全部实读对勾。1080p 实测三列，咖啡豆两排、配料三排，右上角绿色亮点为勾。"""
    # 沿用原 18 像素方框的亮点阈值，既看订单要求的格子，也看同排可能残留的其它勾。
    checked=set()
    for x in (1507,1652,1797):
        for y in rows:
            corner=station.cell(frame,x,y,33,-49,51,-31)
            if corner is None:
                raise RecipeMoving("货架勾选区不完整，未沿用旧勾选")
            if np.count_nonzero(corner[:,:,1]>145)>=25:
                checked.add((x,y))
    return frozenset(checked)


@locate.memo_frame
def _bean_marks(frame):
    return _read_marks(frame,(264,490))


@locate.memo_frame
def _mix_marks(frame):
    return _read_marks(frame,(264,490,716))


def _marks(frame,stage):
    # 同帧就绪、配方和诊断共用不可变集合。不同货架独立，切步不会继承上一页的勾。
    return _bean_marks(frame) if stage=="咖啡豆" else _mix_marks(frame)


def marks_seen(frame,stage):
    """仅补充诊断字段。勾选区域缺失不当作零勾，也不使另一个判断的异常处理失败。"""
    try:
        return {"selected":len(_marks(frame,stage))}
    except RecipeMoving:
        return {"target_valid":False}


def _syrup_shape(sample):
    """首杯没有配料架时仅辨认细颈瓶，不能据此选择糖浆列或提交。"""
    # 第 4 关首行第二格。白瓶盖位于中央，肩部有色，瓶身约 20 像素宽。
    # 只看格子内部，避开两侧圆框。按已有上浮范围找肩线，颈、肩、身必须在同一位置连续成立。
    _,sat,value=cv2.split(cv2.cvtColor(sample,cv2.COLOR_BGR2HSV))
    cap=(value>155)&(sat<75)
    lit=value>90
    for shoulder in range(14,31,2):
        neck=lit[shoulder-14:shoulder]
        top=cap[shoulder-14:shoulder,23:35]
        if (np.count_nonzero(top.sum(axis=1)>=3)<4
                or np.count_nonzero(neck[:,22:36].sum(axis=1)>=4)<7
                or neck[:,13:21].sum()+neck[:,37:45].sum()>18):
            continue
        # 杯口反光不能代替有色肩部，宽杯肚和两侧把手也不能代替直瓶身。
        if _syrup_group(sample[shoulder:shoulder+16,19:37]) is None:
            continue
        body=lit[shoulder+8:shoulder+27]
        sides=(body[:,18:25].sum(axis=1)>=2)&(body[:,33:40].sum(axis=1)>=2)
        if (np.count_nonzero(sides)>=10 and np.count_nonzero(body[:,18:40].sum(axis=1)>=12)>=10
                and body[:,9:15].sum()+body[:,42:48].sum()<=20):
            return True
    return False


def _first_mix_shape(sample):
    """未见配料架时，辨认首单奶瓶、冰盘及三色糖浆，不凭没匹配上杯型推断配料。"""
    # 1080p 第二格是 56×58。奶瓶居中、两边暗，冰盘横跨两侧且有连续的浅蓝色冰块。
    # 取通道共同亮度排除橙色糖浆和棕色杯液，忽略圆框最外两列。门限仅用于分流，不能授权选料。
    if sample.shape!=(58,56,3):
        return False
    b,g,r=cv2.split(sample.astype(np.int16))
    bright=(np.minimum(np.minimum(b,g),r)>132)&(np.abs(b-r)<86)&(np.abs(b-g)<66)
    center=bright[:,14:42]
    sides=bright[:,2:11].sum()+bright[:,45:54].sum()
    bottle=(np.count_nonzero(center.sum(axis=1)>=9)>=23 and center.sum()>=370
            and sides<70 and bright[:25,21:35].sum()>=40)
    ice=(np.count_nonzero(bright[:,2:54].sum(axis=1)>=29)>=9
         and np.count_nonzero((b>r+13)&(b>147)&(g>116)&(r>90))>=110
         and bright[:,2:13].sum()>=54 and bright[:,43:54].sum()>=54)
    return bool(bottle or ice or _syrup_shape(sample))


def _mix_in_second(ctx,sample):
    """杯型没有唯一匹配时，先用同局货架，再核对形状。只分流，换页后必须重新匹配。"""
    saved=_mix_tiles(ctx)
    if sample.std()<16:
        return False
    if not saved:
        return _first_mix_shape(sample)
    # 只在现有杯型行无唯一匹配时使用。沿用原菜单的四个图标倍率，并要求比基础匹配更大的领先幅度。
    tiles=[cv2.resize(sample,None,fx=s,fy=s) for s in (1.26,1.30,1.34,1.38)]
    scores=sorted((max(cv2.minMaxLoc(cv2.matchTemplate(area,tile,cv2.TM_CCOEFF_NORMED))[1]
                       for tile in tiles) for area in saved),reverse=True)
    return (scores[0]>=.72 and scores[0]-scores[1]>=.10) or _first_mix_shape(sample)


def same_second(frame,original,visible):
    """第二格复读只在已定位的本单圆内对齐，移窗前后和正常切步使用同一个判据。"""
    if visible is None or original.shape!=visible.shape:
        return False
    if cv2.absdiff(original,visible).mean()<7 or vision.same_feature(original,visible,(0,0,56,58),.90):
        return True
    # 槽距 101。只在本格内以原物模板重新定位，不能取左右相邻材料或下一位顾客。
    strip=station.order(frame,(254,221,348,311))
    if strip is None:
        return False
    _,score,_,(x,y)=cv2.minMaxLoc(cv2.matchTemplate(strip,original,cv2.TM_CCOEFF_NORMED))
    if score<.90:
        return False
    aligned=strip[y:y+58,x:x+56]
    if _syrup_shape(original):
        group=_syrup_group(original[14:,19:37])
        if group is not None and _syrup_group(aligned[14:,19:37])!=group:
            return False
    return vision.same_feature(original,aligned,(0,0,56,58),.80)


def _recipe(ctx, frame, stage, *, cup=None, sent_count=None, prior=None, settling=False, same_order=False):
    """工序首帧匹配原单。已确认仍为同一位顾客和相同各槽时，只更新动态勾选。"""
    if same_order and prior:
        current=_marks(frame,stage)
        if current.issubset(prior):
            return tuple(prior),current
    wanted=[]
    # 左侧订单每个槽间隔约 101 像素，豆子必选，杯型和其余配料按真实订单识别。
    # 先限定本步骤的槽位。配料列不能因为前一阶段的豆子图案短暂缺失就提前读成空单。
    gap=None
    # 直接接手配料没有杯型页证据。第二格有实物时必须在本帧九格内唯一匹配，不能由漏读推断杯型。
    direct=stage=="配料" and vars(ctx).get("_coffee_direct_mix") is True
    second=vars(ctx).get("_coffee_second_mix") if stage=="配料" else None
    if second is not None:
        # 工坊背景在转动。明暗改变时复核同一格的图案边缘，仍须在当前货架独立匹配材料。
        visible=station.slot(frame,1)
        if visible is None:
            raise RecipeMoving("第二格未完整显示",slot=2,cached=bool(_mix_tiles(ctx)))
        if second[0]!=ctx.focus_epoch:
            raise RecipeMoving("第二格配料的焦点已变化，等待原局核实",slot=2,cached=bool(_mix_tiles(ctx)))
        if not same_second(frame,second[1],visible):
            raise RecipeMoving("第二格配料正在切换，等待原单稳定",slot=2,cached=bool(_mix_tiles(ctx)))
    for slot in (range(2) if stage=="咖啡豆" else range(1 if direct or second is not None else 2,4)):
        ctx.check()
        image=station.slot(frame,slot)
        if image is None:
            raise RecipeMoving("订单槽位未完整显示",slot=slot+1,cached=bool(_mix_tiles(ctx)))
        if image.std()<16 or slot>=2 and np.count_nonzero(image.max(axis=2)>112)<34:
            gap=gap or slot+1
            continue
        if gap:
            raise RecipeMoving("订单中间有空格，暂不选择材料",slot=gap,cached=bool(_mix_tiles(ctx)))
        try:
            # 同一张订单内复用已核过的材料，仅限订单图案和目标格未变。换步骤、失焦或换单重新识别。
            cache=vars(ctx).get("_coffee_parts")
            entry=cache.get(slot) if cache is not None else None
            hit=None
            if (entry and not (direct and slot==1) and entry[0]==ctx.focus_epoch
                    and entry[1]==stage and cv2.absdiff(entry[2],image).mean()<3.5
                    and (stage!="配料" or entry[3][1]!=490
                         or _syrup_group(entry[2][14:,19:37])==_syrup_group(image[14:,19:37]))):
                sx,sy=entry[3]
                caption=station.cell(frame,sx,sy,-51,58,51,85)
                if caption is not None and cv2.absdiff(entry[4],caption).mean()<7:
                    hit=entry[3]
            if hit is None:
                if stage=="咖啡豆" and slot==0:
                    hit=_first_bean(frame)
                else:
                    if direct and slot==1:
                        # 从配料页接手时，第二格通常仍是上一页选好的杯型。
                        # 只有能对应本页货架，或确有配料特征时，才把它当待选项。
                        hit=_match(frame,image,direct_mix=True)
                        if hit is None:
                            # 仅接手后第二格有实物、当前货架又无对应项时才补一张。不能因一次低分认定杯型。
                            guessed=vars(ctx).get("_coffee_unknown_second")
                            if (not guessed or guessed[0]!=ctx.focus_epoch or guessed[1]==ctx.last_frame
                                    or not same_second(frame,guessed[2],image)):
                                ctx._coffee_unknown_second=ctx.focus_epoch,ctx.last_frame,image.copy()
                                raise RecipeMoving("接手配料的第二格待补读",slot=2)
                            continue
                    else:
                        hit=_match(frame,image,490 if stage=="咖啡豆" else None)
                if cache is not None:
                    sx,sy=hit
                    caption=station.cell(frame,sx,sy,-51,58,51,85)
                    if caption is not None:
                        cache[slot]=(ctx.focus_epoch,stage,image.copy(),hit,caption.copy())
        except RecipeMoving as exc:
            # 杯型缺失时核实第二格是否已经是配料。
            if stage=="咖啡豆" and slot==1 and len(wanted)==1 and _mix_in_second(ctx,image):
                continue
            raise RecipeMoving(f"第 {slot+1} 格未确认 · {exc}",slot=slot+1,
                               cached=bool(_mix_tiles(ctx)),**exc.details) from exc
        if hit in wanted:
            raise RecipeMoving("材料槽重复，未提交订单",slot=slot+1,cached=bool(_mix_tiles(ctx)))
        wanted.append(hit)
    if not wanted and stage=="咖啡豆":
        raise RecipeMoving("没有读到订单所需的咖啡材料，未点击",slot=1,cached=bool(_mix_tiles(ctx)))
    if not wanted and stage=="配料":
        # 空配料仍要有本杯订单。首格与原单相符时可直接交杯。
        first=station.slot(frame,0)
        if first is None or first.std()<16:
            raise RecipeMoving("订单或空配料步骤尚未显示完整")
    try:
        selected=_marks(frame,stage)
    except RecipeMoving as exc:
        exc.details.update(target_valid=False,wanted=len(wanted))
        raise
    # 每个卡片右上角是独立圆形勾选区，未选中为黑色。仅允许已确认订单中的选中项。
    if not selected.issubset(wanted):
        if settling:
            raise RecipeMoving("勾选与货架尚未同步")
        restart.fail(ctx,"coffee_marks",frame=frame,expected=stage,cup=cup,sent_count=sent_count,
                     selected=len(selected),wanted=len(wanted),order_same=tuple(wanted)==prior if prior is not None else None)
    return tuple(wanted),selected


def _ready_choice(ctx,frame,stage,order,missing,*,cup,sent_count,repeat,turn=None,checks=None):
    """主循环和补点入口已经读完整订单，直接复用。本次输入仍由控制器核对原单和勾选。"""
    import time
    if (ctx.phase!="coffee_play" or frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch
            or ctx.focus_pending.is_set()):
        raise RecipeMoving("材料画面已更新，重新读取本杯")
    wanted,marked=order
    if turn is not None and (stage!=turn.stage or stage not in ("咖啡豆","配料") or missing is not None
                             or ctx.focus_epoch!=turn.epoch or not wanted and stage!="配料"
                             or marked!=frozenset(wanted)):
        raise RecipeMoving("当前工序的原单或勾选已变")
    if checks is not None:
        checks.verify(ctx)
        if time.monotonic()>=checks.deadline:
            restart.fail(ctx,"timeout",frame=frame,expected=stage,cup=cup,sent_count=sent_count)
    return frame


def _click_order(ctx,page,frame,stage,order,missing,*,cup=None,sent_count=None,repeat=False,turn=None,checks=None,
                 material_base=None,prepared=None):
    """临按前核对原订单。过场已到下一步时返回空，不登记本次输入。"""
    try:
        if repeat and ((missing is None and (turn is None or stage!=turn.stage))
                       or (missing is not None and (material_base is None or turn is not None))):
            raise RuntimeError("缺少原杯补点凭据，未再次点击")
        current=_ready_choice(ctx,frame,stage,order,missing,cup=cup,sent_count=sent_count,
                              repeat=repeat,turn=turn,checks=checks)
        if current is None:
            return None
        if repeat and missing is not None:
            card,epoch=material_base
            turn=OrderTurn(card,epoch,stage)
            if epoch!=ctx.focus_epoch or not turn.readings(current)["order_same"]:
                raise RecipeMoving("选料补点前原订单已变化")
        epoch=ctx.focus_epoch
        ctx._coffee_choice=(current,stage,order,missing,epoch)
        ctx._coffee_repeat_turn=turn if repeat else None
        try:
            if missing is None:
                # 选豆结束与配料交杯统一短按空格。无坐标，不移鼠标，不再寻找右下角文字或描边。
                send(ctx,None)
                ctx.log(f"咖啡制作 · 第 {cup} 杯 · {stage}已选齐，{'补按' if repeat else '按下'}空格")
            else:
                point=choice_point(ctx,current)
                if not point:
                    raise RecipeMoving("当前材料格的位置还未稳定")
                send(ctx,point)
        finally:
            ctx._coffee_choice=None
            ctx._coffee_repeat_turn=None
        if prepared is not None:
            # 只交回本次按下前已经复核的就绪图和代次，用于本杯后继核对，不用于后续落点。
            prepared.append((current,epoch))
        return missing if missing is not None else 'space'
    finally:
        # 迟到的原点击、切阶段、顾客变化和峰值终局均不把未用的许可送给下一次输入。
        if repeat:
            clicks.cancel_retry(ctx)


@locate.one_read
def choice_point(ctx,frame):
    """供原请求和看护共用。五元组中的逻辑格不变，仅有待选材料时返回实际货架落点。"""
    choice=vars(ctx).get("_coffee_choice")
    if not choice or frame is None or ctx.phase!="coffee_play":
        return None
    source,stage,order,missing,epoch=choice
    if epoch!=ctx.focus_epoch or ctx.focus_pending.is_set() or stage not in ("咖啡豆","配料"):
        return None
    if missing is None:
        return None
    if missing not in order[0] or missing in order[1] or station.cell(frame,*missing) is None:
        return None
    return locate.point(*missing,station.cell_move(frame,missing[1],missing[0]))


def _choice_covers(ctx,frame,point):
    """同一逻辑格在新帧仍完整显示才核原点，不把搜索半径当成可点击范围。"""
    center=choice_point(ctx,frame)
    if center is None or point is None:
        return False
    x,y=center
    # 卡片的内部图案区，避开右上勾选框、下方标题和相邻材料。
    return x-51<=point[0]<x+51 and y-31<=point[1]<y+58


@locate.one_read
def check_choice(ctx,base,fresh,point):
    try:
        return _choice_current(ctx,base,fresh,point)
    except RecipeMoving:
        return False


def _choice_current(ctx,base,fresh,point):
    """按下瞬间核对原始货架、订单与勾选。只点击一项待选材料，或全部选中后发空格。"""
    source,stage,order,missing,epoch=ctx._coffee_choice
    wanted,marked=order
    if (base is not source or epoch!=ctx.focus_epoch or ctx.focus_pending.is_set()
            or station.order_move(fresh) is None):
        return False
    if missing is None:
        if point is not None or set(wanted)!=marked:
            return False
    elif (point is None or point!=choice_point(ctx,base) or not _choice_covers(ctx,fresh,point)
            or missing not in wanted or missing in marked):
        return False
    vision.require_frame(fresh)
    if ctx.task_id=="peak":
        from modules.coffee import coffee_peak
        if coffee_peak.stopped(fresh):
            return False
    if station.timer(fresh) in ("0:00","0：00"):
        return False
    if not _same_counter(base,fresh):
        page=_counter(fresh)
        if not page or _stage(page)!=stage:
            return False
    # 首单四格和本工序的勾选会在下方从按前图重核。货架没有换页时，不再把已选材料
    # 逐个拿去和九宫格重新排名；一枚同形糖浆瓶的次高分也不应撤销整杯的空格。
    turn=vars(ctx).get("_coffee_repeat_turn")
    if turn is not None:
        # 顾客、原订单和工序必须同时匹配，已进入加热、打发、下一杯或结算都不可补按。
        if turn.epoch!=epoch or stage!=turn.stage or stage not in ("咖啡豆","配料"):
            return False
        proof=turn.readings(fresh)
        if not proof["order_same"]:
            return False
    if (turn is None or missing is not None) and not _same_card(_first_card(base),_first_card(fresh)):
        return False
    return _marks(fresh,stage)==marked
