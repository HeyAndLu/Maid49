"""红藤无旧档接手时从本局牌桌查阅等级。查阅与选牌、倍速、提交、交易各有独立的输入凭据。"""
from dataclasses import dataclass
import re

import cv2
import numpy as np

from modules.control.vision import position, vision
from modules.recovery import incidents
from modules.vine import click_result, geometry, reading, table
from . import hand_rules, table_fields, vine_speed, vine_ui


@dataclass(frozen=True,eq=False)
class PanelRequest:
    """只存当前帧、读图范围、回合与一个已定位的查看目标。"""
    source: object
    bound: tuple
    turn: tuple
    button: object


def _fan(frame):
    """在牌组工具区内独立找扇形图标。实拍顺序为退出、牌组、倍速。"""
    # 指针移上相邻工具后，倍率小数点容易被漏读。倍率只给右侧的锚点，不在这里改倍速。
    labels=[t for t in vision.recognized(frame).labels
            if re.fullmatch(r"[12][.]?[05][xX×]",t.text)
            and position.inside(t.x,t.y,(191,50,219,68))]
    speed=labels[0] if len(labels)==1 and labels[0].bounds else vine_speed.speed_target(frame)[1]
    # 独立检测整块扇形和圆形说明标记，四角再留半个最大图形与闭运算的边距。
    box=(119,37,168,79)
    l,t,r,b=position.expand((89,13,198,103))
    area=frame[t:b,l:r]
    blue,green,red=cv2.split(area)
    mask=np.uint8((red>176)&(green>150)&(blue>88)&((red.astype(np.int16)-blue>20)|(blue>179)))
    candidates=cv2.morphologyEx(mask,cv2.MORPH_CLOSE,np.ones((5,5),np.uint8))
    shapes=cv2.connectedComponentsWithStats(candidates)[2][1:]
    hits=[]
    nearby=[]
    for a,c,w,h,n in shapes:
        a,c,w,h,n=map(int,(a,c,w,h,n))
        if not (24<=w<=52 and 17<=h<=39 and n>235):
            continue
        cx,cy=l+a+w//2,t+c+h//2
        if (not position.inside(cx,cy,box) or a<=0 or c<=0 or a+w>=r-l or c+h>=b-t
                or not .85<=w/h<=1.85):
            continue
        patch=mask[c:c+h,a:a+w]
        if patch[:h//2].mean()<.23 or patch[h//2:,w//4:3*w//4].mean()<.2:
            continue
        icon=vision.Label("查看牌型",cx,cy,bounds=(l+a,t+c,l+a+w,t+c+h))
        if speed and speed.bounds:
            left,top,right,bottom=speed.bounds
            if l+a<right and l+a+w>left and t+c<bottom and t+c+h>top:
                continue
            if 40<=speed.x-cx<=82 and t+c<=speed.y<t+c+h:
                nearby.append(icon)
        hits.append(icon)
    if nearby:
        return nearby[0] if len(nearby)==1 else None
    # 倍速缺字或图标单独平移时，仍须另一种亮边和暗心判定指向同一实体，不能点击退出。
    other=vine_ui._hand_icon(frame) if hits else None
    options=[item for item in hits if other and geometry.at_target(item,other.x,other.y)]
    return options[0] if len(options)==1 else None


def _table(frame,turn):
    """用真实回合、分数、出弃次数和牌桌特征验证归属，不参与出牌判断。"""
    page=vision.recognized(frame)
    if page.blocking_notice() or shown(page) or not vine_speed._active(page):
        return False
    try:
        return table.status(table.counters(page,frame))==turn
    except (table_fields.ChangingTable,table_fields.ConflictingTable,vine_ui.Moving):
        return False


def target(ctx,frame):
    """向原帧和临按新帧分别索取同一项操作的证明，任一失效都不传递给其他动作。"""
    mark=vars(ctx).get("_vine_panel_target")
    if (not isinstance(mark,PanelRequest) or ctx.phase!="vine_hand" or ctx.task_id!="vine"
            or mark.source is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch or ctx.focus_pending.is_set()
            or mark.bound!=reading.scope(ctx) or ctx.game is not mark.bound[0] or ctx.paid or ctx.claim_attempted
            or any(vars(ctx).get(k) is not None for k in ("_payment","_hand_step","_vine_submit",
                      "_vine_speed_target","_vine_store","_vine_turn_target","_vine_room_target"))
            or getattr(ctx.run_record,"pending",None) or ctx.ledger and ctx.ledger.pending()):
        return None
    try:
        if mark.button.text=="查看牌型":
            current=_fan(frame) if _table(frame,mark.turn) else None
        else:
            current=close_target(frame)
    except Exception as exc:
        ctx._watch.note_block("exception",frame,exc,click=True,expected="牌局")
        raise
    if (not current or current.text!=mark.button.text
            or not geometry.at_target(current,mark.button.x,mark.button.y)):
        ctx._watch.note_block("motion",frame,click=True,expected="牌局",sent_count=0)
        return None
    return mark.button


def issue(ctx,frame,turn,button):
    """未发重定位和已发补点都由外层 ordinary 分流，此处只允许本帧一次发送。"""
    from modules.control import screen_guard
    ctx._vine_panel_review=None
    if frame is None or frame is not ctx._frame or not button:
        raise screen_guard.NavChanged("查阅原帧或控件已失效，未按下")
    try:
        ctx._vine_panel_target=PanelRequest(frame,reading.scope(ctx),turn,button)
        click_result.once(ctx,button.x,button.y)
        ctx.log("牌桌 · "+button.text+" · 已发送，等新画面")
        return True
    finally:
        ctx._vine_panel_target=None
        ctx._vine_panel_review=None


def _family_count(page):
    return sum(page.has(name) for name in hand_rules.BASE)


def shown(page):
    """多个具体牌名和牌型列头共同出现才是牌型表，不能把正常桌面某一手当成查阅页。"""
    return (not page.blocking_notice() and not page.has("消耗","充值","购买","结算","放弃","登录","是否","取消")
            and _family_count(page)>=4 and page.has("出牌次数","牌型","基础传闻","可信度")
            and page.safe() is page)


def close_target(frame):
    """跟随界面底部的空白处关闭提示。打开旧对局或任何支付页都不能命中。"""
    page=vision.recognized(frame)
    if not shown(page):
        return None
    return _close_shown(frame,page)


def _close_shown(frame,page):
    """页面已由同帧 shown 核实，只定位底部实际提示。"""
    names=("点击空白处继续","点击空白处关闭","点击空白区域关闭","点击空白处返回")
    box=(872,938,1048,1000)
    # 牌型表的空白提示只作普通导航。唯一实测框随面板移动，不能凭同名背景关闭。
    hits=[t for t in page.labels if t.text in names and geometry.inside(t,box)]
    minimum=np.nextafter(vision.PAGE_SCORE,1.)
    if not hits:
        local=vision.measured_labels(frame,box)
        hits=[t for t in local if t.text in names]
        if not hits:
            hits=[found for t in local
                  if (found:=vision.ocr_review.measured(frame,t,names,minimum=minimum)).text in names]
    if len(hits)!=1:
        return None
    target=hits[0]
    if target.bounds and target.confidence<=vision.PAGE_SCORE:
        target=vision.ocr_review.measured(frame,target,(target.text,),minimum=minimum)
    if not target or not target.bounds or not vision.PAGE_SCORE<target.confidence<=1:
        return None
    return vision.Label("收起牌型",target.x,target.y,target.confidence,bounds=target.bounds)


def _move(ctx,turn,button,*,opening):
    """以真正出现的面板或回到同手确认导航。确认原页未变时由公共层决定是否补点。"""
    def observe(image):
        page=vision.recognized(image)
        if shown(page):
            return True if opening else _close_shown(image,page)
        if _table(image,turn):
            return _fan(image) if opening else True
        return None
    def send(image,chosen):
        return issue(ctx,image,turn,chosen)
    from modules.control import screen_guard
    bound=reading.scope(ctx)
    try:
        return click_result.ordinary(ctx,button,"open" if opening else "dismiss",observe,send,
                                     playing=True,control_kind=button.text)
    except screen_guard.NavChanged as exc:
        # 只有首次查看明确未按下可放弃查阅。已打开的表必须确认关闭，已发动作不重进。
        if not opening or not click_result.unsent(ctx,bound):
            raise
        incidents.signal(ctx,"motion",frame=ctx._frame,error=exc,sent_count=0)
        return False


def read_ranks(frame,page):
    """以实测牌型行定位左侧等级和右侧两列，用当前帧两列的独立读数求等级。"""
    if not shown(page):
        return {}
    return _read_shown(frame,page)


def _read_shown(frame,page):
    """只供同一帧的公开读表入口和 inspect 已确认的牌型页。"""
    # 查阅页。每行中轴在牌型名，蓝、红数值相对名字中心分别向右约 158 和 334。
    # 入场时整张表上移约一行字的高度，跟随各行实际字框读，不使用固定的九个纵坐标。
    order=tuple(reversed(hand_rules.BASE))
    labels={}
    duplicates=set()
    for name in order:
        found=[t for t in page.labels if table_fields.clean(t)==name and t.bounds
               and position.inside(t.x,t.y,(638,312,794,826))]
        if len(found)>1:
            duplicates.add(name)
        elif found:
            labels[name]=found[0]
    if len(labels)<3:
        return {}
    cx=int(np.median([t.x for t in labels.values()]))
    located=sorted((order.index(name),label.y) for name,label in labels.items())
    # 相邻行约 55 像素。优先采用本帧实测行距，漏行按序号差归一。
    gaps=[(b-a)/(j-i) for (i,a),(j,b) in zip(located,located[1:]) if b>a]
    pitch=float(np.median(gaps)) if gaps else 55.1
    if not 40<=pitch<=70:
        pitch=55.1
    top=int(np.median([y-round(i*pitch) for i,y in located]))
    for index,name in enumerate(order):
        if name in duplicates:
            continue
        anchor=labels.get(name)
        y=anchor.y if anchor else top+round(index*pitch)
        center=anchor.x if anchor else cx
        if anchor and vision.PAGE_SCORE<anchor.confidence<=1:
            continue
        # 弱文字只给出基线，不能用预期行号在两个同名或另一个牌型之间挑选。
        labels.pop(name,None)
        if not position.inside(center,y,(638,312,794,826)):
            continue
        half=int(pitch//2)
        found=vision.sections(frame,((center-90,y-half,center+90,y+half),))
        hits=[t for t in found.labels if table_fields.clean(t) in order and abs(t.y-y)<half]
        if len(hits)>1 or hits and table_fields.clean(hits[0])!=name:
            continue
        if hits and vision.PAGE_SCORE<hits[0].confidence<=1:
            labels[name]=hits[0]
            continue
        # 双发整行漏检。只读缺行的两圈，任何清楚的其他牌型保留为反例。
        regions=[(center-w,y-17,center+w,y+17) for w in (12*len(name)+6,13*len(name)+11)
                 if 0<=center-w<center+w<=frame.shape[1] and 0<=y-17<y+17<=frame.shape[0]]
        rows=vision.words_at(frame,*regions)
        valid={s:q for s,q in rows if s in order and vision.PAGE_SCORE<q<=1}
        if not valid:
            # 已按表内行距定位。纯空白行不调用第二模型，非候选先保留实读，不能据行号指定答案。
            for box,first in zip(regions,rows):
                if not first[0] and not vision.light_number_bounds(frame,box):
                    continue
                text,q=vision.ocr_review.reconsider(frame,box,first,names=order,
                                                     minimum=np.nextafter(vision.PAGE_SCORE,1.))
                if text in order and vision.PAGE_SCORE<q<=1:
                    valid[text]=q
        if set(valid)=={name}:
            labels[name]=vision.Label(name,center,y,valid[name],sample=regions[0])
    boxes=[]
    fields=[]
    reads={}
    def record(name,field,word,score):
        if score>=(.41 if len(word)==1 else .51) and re.fullmatch(r"[1-9][0-9]{0,3}",word):
            by_name=reads.setdefault((name,field),{})
            by_name[int(word)]=max(float(score),by_name.get(int(word),0))
    steps={name:(blue,red) for name,blue,red in hand_rules.LAGER.values()}
    for index,name in enumerate(order):
        anchor=labels.get(name)
        if not anchor:
            continue
        # 已读到本行全名时用本行实际位置，行距只约束邻行归属，不再按首行预估值否决。
        above=max((a.y for other,a in labels.items() if order.index(other)<index),default=anchor.y-pitch)
        below=min((a.y for other,a in labels.items() if order.index(other)>index),default=anchor.y+pitch)
        if not above<anchor.y<below:
            continue
        y=anchor.y-1
        half=min(pitch,anchor.y-above,below-anchor.y)/2
        # 三列分别按真实等级、传闻和可信度反算。已有两栏同级才跳过该两栏的重复裁读。
        a,b=hand_rules.BASE[name]
        delta,factor=steps[name]
        columns=((1,1),(a,delta),(b,factor))
        clear={}
        regions=[]
        for idx,(offset,width) in enumerate(((-141,11),(158,31),(334,25))):
            x=anchor.x+offset
            # 本栏与最近相邻列相隔至少 141。限在本栏半距内用真字框校正多位数中心。
            numbers=[t for t in page.labels if t.bounds and abs(t.x-x)<70 and abs(t.y-y)<half
                     and re.fullmatch(r"[1-9][0-9]{0,3}",table_fields.clean(t))]
            if len(numbers)>1:
                continue
            cy=y
            if numbers:
                t=numbers[0]
                word=table_fields.clean(t)
                record(name,idx,word,t.confidence)
                if vision.PAGE_SCORE<t.confidence<=1:
                    base,step=columns[idx]
                    level,rest=divmod(int(word)-base,step)
                    if level>=0 and not rest:
                        clear[idx]=level
                x,cy=t.x,t.y
                width=max(width,(t.bounds[2]-t.bounds[0]+1)//2+2)
            regions.append((idx,x,cy,width))
        agreed=len(clear)>=2 and len(set(clear.values()))==1
        for idx,x,cy,width in regions:
            if agreed and idx in clear:
                continue
            for w,h in ((width,14),(width+4,16)):
                if not (0<=x-w<x+w<=frame.shape[1] and 0<=cy-h<cy+h<=frame.shape[0]):
                    continue
                boxes.append((x-w,cy-h,x+w,cy+h))
                fields.append((name,idx))
    local=vision.words_at(frame,*boxes) if fields else ()
    for (name,field),(word,confidence) in zip(fields,local):
        record(name,field,vision.decimal_text(word),confidence)
    # 整页能读清 80、60 等两位数，却漏掉可信度一列的 8、6 等单字。
    # 每个物理栏最多投一次。单数字在自己的裁取区排三遍，只有三组完整相同的字才采信。
    tiles=[]
    owners=[]
    for (name,field),(l,t,r,b) in zip(fields,boxes):
        if max(reads.get((name,field),{}).values(),default=0)>vision.PAGE_SCORE:
            continue
        zone=frame[t:b,l:r]
        if field:
            gray=zone.min(axis=2).astype(np.uint8)
            # 蓝、红栏高约三十二，双边框不属于数字。居中窄裁剪需保留完整的多位数。
            mid=gray[max(0,len(gray)//2-13):len(gray)//2+13,:]
            _,ink=cv2.threshold(mid,0,255,cv2.THRESH_BINARY+cv2.THRESH_OTSU)
            parts=cv2.connectedComponentsWithStats(ink)[2][1:]
            digits=[(x,y,x+w,y+h) for x,y,w,h,area in parts if 8<=h<=24 and w>=2 and area>=10]
            if digits:
                x0=min(z[0] for z in digits)
                x1=max(z[2] for z in digits)
                px=(x0+x1)//2
                radius=max(12,(x1-x0+1)//2+4)
                zone=zone[:,max(0,px-radius):px+radius]
        if zone.size:
            tiles.append(np.hstack((zone,zone,zone)))
            owners.append((name,field))
    if tiles:
        combined,_=vision.reader().text_recognizer(tiles)
        if combined and len(combined)==len(owners):
            for (name,field),(raw,score) in zip(owners,combined):
                digits="".join(raw.split())
                if digits.isdecimal() and len(digits)%3==0:
                    group=digits[:len(digits)//3]
                    if group*3==digits:
                        record(name,field,group,score)
    # 先消化已有的实读。仅当缺一栏佐证时，按该栏的原框补读，不按预估等级筛答案。
    widest={field:(box,first) for field,box,first in zip(fields,boxes,local)}
    known={}
    for name in labels:
        a,b=hand_rules.BASE[name]
        delta,factor=steps[name]
        columns=((1,1),(a,delta),(b,factor))
        reports={}
        for field,(base,step) in enumerate(columns):
            # 只排除同栏能解释为不同等级的冲突。残缺且不可能的数值不抹去本栏完整读数。
            valid=set()
            for value in reads.get((name,field),{}):
                count,remainder=divmod(value-base,step)
                if count>=0 and not remainder:
                    valid.add(count)
            if len(valid)==1:
                reports.setdefault(valid.pop(),set()).add(field)
        if len(reports)==1 and len(next(iter(reports.values())))==1:
            for field,(base,step) in enumerate(columns):
                key=(name,field)
                if key in reads or key not in widest:
                    continue
                box,first=widest[key]
                if not vision.light_number_bounds(frame,box):
                    continue
                raw,q=vision.ocr_review.reconsider(frame,box,first,pattern=r"[1-9][0-9]{0,3}",
                                                    minimum=np.nextafter(vision.PAGE_SCORE,1.))
                word=vision.decimal_text(raw)
                if not (vision.PAGE_SCORE<q<=1 and re.fullmatch(r"[1-9][0-9]{0,3}",word)):
                    continue
                count,remainder=divmod(int(word)-base,step)
                if count>=0 and not remainder:
                    reports.setdefault(count,set()).add(field)
                    break
        candidates=[k for k,fields_read in reports.items() if len(fields_read)>=2]
        if len(candidates)==1:
            n=candidates[0]
            known[name]=(a+n*delta,b+n*factor)
    return known


def recover(ctx,frame,turn,state,*,observer=None):
    """只对接手无完整构筑的一局查一次。补读只影响真实识别出的牌型，不代领任何资源。"""
    recovered={}
    disputed=set()
    def take(image,page):
        ctx.check()
        read=_read_shown(image,page)
        ctx.check()
        # 同一次查阅最多读两帧。每行仍须在单帧内独立核准，跨帧冲突只放弃该行。
        for name,pair in read.items():
            if name in recovered and recovered[name]!=pair:
                incidents.signal(ctx,"unstable",frame=image,expected="牌局")
                disputed.add(name)
                recovered.pop(name)
            elif name not in disputed:
                recovered[name]=pair
        if observer:
            observer(image,page,read)
        return len(recovered)==len(hand_rules.BASE)
    visited=inspect(ctx,frame,turn,take)
    if not visited:
        return False
    if recovered:
        seen={kind:hand_rules.hand_level(recovered,kind) for kind in recovered}
        # 已在本局确认的拉格和偏爱升级不会倒退，漏读或低于现有等级的行不能抹去它们。
        if state.get("live_shop"):
            restored=0
            for name,level in seen.items():
                old=hand_rules.hand_level(state["levels"],name)
                if level>old:
                    state["levels"][name]=recovered[name]
                    restored+=level-old
            # 面板只证明等级，不能据此认作实际饮用拉格。
            state["panel_upgrades"]=state.get("panel_upgrades",0)+restored
            # 公信面板内已包含旧等级。部分行恢复也要扣除重叠增量，随后购买的等级仍由模型计算。
            for item in state.get("knowers",()):
                if item["name"]=="公信之冠" and "panel_red" in item:
                    remaining=max(0,item.get("panel_adjustment",0)-2*restored)
                    item["panel_adjustment"]=0 if len(recovered)==len(hand_rules.BASE) else remaining
        ctx.log(f"牌桌 · 已实读牌型 {len(seen)}/{len(hand_rules.BASE)} · "+
                "、".join(f"{k}{v}级" for k,v in seen.items()))
    else:
        ctx.log("牌桌 · 牌型表未提供足够的等级依据，已回本手，按已知项继续")
    return True


def inspect(ctx,frame,turn,observe):
    """进入本手牌型表并返回原牌桌，读取函数仅对当前帧生效。"""
    if ctx._frame is not frame:
        incidents.signal(ctx,"motion",frame=frame,expected="牌局",sent_count=0)
        return False
    button=_fan(frame) if _table(frame,turn) else None
    if button is None:
        incidents.signal(ctx,"read",frame=frame,expected="牌局",sent_count=0)
        # 接手只查看一次。首帧图标缺失可立即补一张，原手未确认前不产生输入。
        step=reading.Step(ctx)
        frame=step.take()
        if frame is None or not _table(frame,turn):
            return False
        button=_fan(frame)
        if not button or not step.check() or ctx._frame is not frame:
            return False
    if not _move(ctx,turn,button,opening=True):
        return False
    # 打开回执若已是完整牌型表，直接读这张图。只露出表头或底部操作还未到位时，
    # 才给入场动画留一点时间。关闭仍用实际按下前的新图，不沿用旧手的等级。
    initial=close=None
    recent=vision.recent(ctx)
    if recent and ctx.frame_epoch==ctx.focus_epoch and not ctx.focus_pending.is_set():
        image,page=recent
        rows=[table_fields.clean(t) for t in page.labels if t.bounds and position.inside(t.x,t.y,(638,312,794,826))]
        if all(rows.count(name)==1 for name in hand_rules.BASE) and shown(page):
            close=_close_shown(image,page)
            if close:
                initial=image
    if initial is None:
        ctx.wait(.18)
    reads=0
    complete=False
    step=reading.Step(ctx)
    for fresh in step.frames(initial=initial):
        if fresh is None:
            continue
        page=vision.recognized(fresh)
        if not shown(page):
            if _table(fresh,turn):
                return True
            continue
        if not complete and reads<2:
            reads+=1
            complete=observe(fresh,page)
            if not step.check() or fresh is not ctx._frame:
                continue
            if not complete and reads<2:
                continue
        button=close if fresh is initial else _close_shown(fresh,page)
        if button and _move(ctx,turn,button,opening=False):
            ctx.log("牌桌 · 已从牌型表返回原手，回合、双方分数及出弃次数一致")
            return True
    incidents.signal(ctx,"read",frame=ctx._frame,expected="牌局")
    raise RuntimeError("已打开牌型表，未能确认回到原手牌")
