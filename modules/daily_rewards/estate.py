"""地产普通收益、免费协助报告与空位派遣。普通领取和协助分别核对，不投资、不加速。"""
from modules.daily_rewards.click_result import ClaimScope, checking, claim_click, missed, relocate, retry_claim
from modules.recovery import clicks, incidents, retrying
from dataclasses import dataclass,field
import time
import cv2
import numpy as np
import re
from modules.control.vision import position, vision
from modules.daily_rewards import locate
from modules.daily_rewards import city
from modules.management.resources import receipts
from modules.recovery import menu_recovery


# 实机 1920×1080 左上收益条。可领和满仓共用按钮，冷却说明更长，三者都以实测文字为准。
TITLE=(90,28,243,102)
INCOME_AREA=(315,95,431,133)
AVAILABLE="当前可领取"
FULL="已达上限"
# 左边的楼形图标有时与文字合框。残缺的“上限”只在同条金底和右上红点都在时使用。
INCOME_TEXT=re.compile(r"[Mm个↑]?(当前可领取|[已己巳]?达上限|上限)")
# 右上圆钮和报告底部按钮的基准中心。实测蓝钮、红点或分别校准的文字与底色才决定落点。
ASSIST=vision.Label("协助完成",1839,164)
SLOT_AREA=(1817,194,1861,222)
REPORT_TITLE=(874,211,1043,269)
DISPATCH=vision.Label("一键协助",1218,989)
# 同一份报告上的左侧黑色关闭按钮中心。实机仅在已确认本次领取后允许使用，不能借此确认其它弹窗。
CLOSE=vision.Label("关闭",706,989)
TOPICS=("estate_assist","estate_dispatch")


@dataclass(frozen=True)
class Income:
    """分别记录左侧收益及右侧协助的可领状态，不记录数额和倒计时。"""
    ready:bool|None
    assist:bool|None=False
    occupied:tuple[int,int]|None=None
    claim_point:tuple|None=None
    assist_point:tuple|None=None
    # 供临按时核对同一张图上的实际文字框，不跨帧作证，也不参与领前状态比较。
    claim_label:vision.Label|None=field(default=None,compare=False,repr=False,kw_only=True)

    def signature(self):
        """协助可领时保留实读的领前席位。普通主页的席位只供显示，派遣结果单独核对。"""
        return self.ready,self.assist,self.occupied if self.assist else None

    def summary(self):
        """只陈述界面状态，不把预告数值当成已获得的收益。"""
        label=" · 协助状态待补读" if self.assist is None else " · 协助可领取" if self.assist else ""
        if self.occupied:
            label+=" · "+slot_label(self.occupied)
        state=self.claim_label.text if self.claim_label else "冷却中" if self.ready is False else "待补读"
        return "地产普通收益 · "+state+label


class EstateChoice(RuntimeError):
    """原始地产页含选择或交易字样。仅允许等待器区分固定任务说明，其他调用者仍按错误拦截。"""


class SlotDrift(RuntimeError):
    """席位未能定位或比例不完整。不能当作派遣依据，独立的普通收益仍可单独核实。"""


def _without_notes(page,frame=None):
    """仅排除已确认区域的固定说明，任何购买弹窗或其他收费内容仍然阻止本次操作。"""
    if not page.has("购买","指派"):
        return page
    # 普通标题允许容错，豁免右下购买率和里程碑说明仍要用原文原位，不凭近似标题过滤价格。
    title=page.exact(("城市地产",),TITLE) and page.exact(("计划阶段",),(886,115,1033,188))
    # 两处页眉和任务栏位置共同作证。里程碑仍须完整原文，不再按点击按钮的分数复筛。
    milestone=title and locate.one(page,frame,("里程碑",),(62,244,176,292))
    if title or page.exact(("里程碑",),(62,244,176,292)) or page.exact(("可获得奖励",),(69,420,194,469)):
        # 转场中说明可能先出现。是否能操作仍由 returnable 根据双标题和遮挡判断。
        def static(t):
            """只排除里程碑正文和右下购买率，不排除按钮、其他位置的同名文字或确认提示。"""
            if not t.bounds:
                return False
            if position.inside(t.x,t.y,(1590,965,1722,1014)):
                return bool(re.fullmatch(r"购买率[:：](?:[0-9]{1,2}|100)[%％]",t.text))
            if not (milestone and position.inside(t.x,t.y,(75,292,384,409)) and 0<t.y-milestone.y<170):
                return False
            # 完成行实拍为“指派1名角色参与流动沙龙-古塔”。勾圈可与正文合框，地点间可有短横或间隔号。
            task=t.text.lstrip("√✓✔☑○〇●")
            if re.fullmatch(r"[一-鿿]{2,8}区购买率达到(?:[0-9]{1,2}|100)[%％]",task):
                return True
            if len(task)<5 or not re.fullmatch(r"购买[一-鿿0-9０-９]+|指派[一-鿿0-9０-９]+(?:[-‐‑–—－·・][一-鿿0-9０-９]+)*",task):
                return False
            return not re.search(r"确认|是否|立即|价格|支付|花费|购买成功|消耗|扣除|充值|费用|付费|选择|取消|验证"
                                 r"|售价|交易|使用|投资|加速|选人|确定|派遣|选取|重置|前往|删除|领取|放弃"
                                 r"|兑换|补充|抽取|登录|提示|同意|异常|不足|重试|续费|点击|关闭|断开|错误",task)
        notes=[t for t in page.labels if static(t)]
        if notes:
            return page.without_controls(*notes)
    return page


def safe(page,frame=None):
    """主页独立核对交易、选择和额外弹层。"""
    page=_without_notes(page,frame)
    page.safe()
    if page.blocking_notice() or page.has("确认","取消","是否","选择","点击空白","花费","投资","消耗","立即指派",
                "加速","选人","交易","付费","费用","价格","售价","扣除","派遣","指派","选取","充值",
                "断开连接","重试连接","已获得","确定","请选择","使用","重置","前往","领取全部"):
        raise EstateChoice("地产界面存在其他选择或交易，未操作")
    return page


def _slot_row(mark,x,y):
    """领前比例须归属实测蓝钮下沿。宽分母可覆盖中线，不能按变长文字的框心否决。"""
    if not position.inside(mark.x,mark.y,SLOT_AREA):
        return False
    if abs(mark.x-x)<=22 and 30<=mark.y-y<=58:
        return True
    if not mark.bounds or not re.fullmatch(r"[0-9]{1,2}[/／][0-9]{1,2}",mark.text):
        return False
    l,t,r,b=mark.bounds
    # 直径 58 的蓝钮和原席位行高 28。仅允许位于按钮下方、覆盖原中线的完整同一栏。
    return l<=x<r and abs(mark.x-x)<=29 and t>y and t<=y+44<b and mark.y>=y+29


def _assist(page,frame):
    """返回右侧可领、无提示或证据不一致。文本、蓝圆钮和红点必须在同一画面。"""
    notices=[t for t in page.labels if "协助完成" in t.text or "可领取奖励" in t.text]
    # 由独立的右上红点定位蓝色圆钮。红点与圆钮之间的相对偏移来自同一个图标。
    # 最大直径 32 的红点要能完整落入检测区，即使中心位于各轴搜索范围的端点。
    l,t,r,b=position.expand((1851,119,1886,154))
    blue,green,red=cv2.split(frame[t:b,l:r].astype(np.int16))
    mask=np.uint8((red>145)&(red-green>40)&(red-blue>40))
    stats=cv2.connectedComponentsWithStats(mask)[2][1:]
    candidates=[]
    for a,c,w,h,n in stats:
        if n<42 or not 7<=w<=32 or not 7<=h<=32 or abs(w-h)>7:
            continue
        dx,dy=int(l+a+w//2)-1868,int(t+c+h//2)-136
        if not position.near(1868+dx,136+dy,1868,136):
            continue
        spot=locate.tile(frame,(1862,130,1875,143),dx,dy)
        ring=locate.tile(frame,(1799,124,1880,205),dx,dy)
        if spot is None or ring is None:
            continue
        sb,sg,sr=cv2.split(spot.astype(np.int16))
        coverage=((sr>145)&(sr-sg>40)&(sr-sb>40)).mean()
        if coverage>=.25 and _assist_icon(ring,coverage):
            candidates.append((ASSIST.x+dx,ASSIST.y+dy))
    if not notices and len(candidates)==1:
        # 红点与蓝钮已实测，浮字仍可独立移动。缺字只补本栏，不从图标本身推定已完成。
        notices=[t for t in vision.measured_labels(frame,(1630,152,1720,188))
                 if "协助完成" in t.text or "可领取奖励" in t.text]
    if not notices:
        return None if candidates else False
    if len(notices)!=1 or len(candidates)!=1:
        return None
    note=notices[0]
    if (not re.fullmatch("协助完成[，,]?可领取奖励",note.text) or not vision.PAGE_SCORE<note.confidence<=1
            or not position.inside(note.x,note.y,(1630,152,1720,188))):
        return None
    x,y=candidates[0]
    extra=[m for m in page.labels if m is not note and x-79<=m.x<=x+61 and y-44<=m.y<=y+63]
    # 红点下可能只显示完成数。完整席位供报告重派参考，单数不代表容量。
    if len(extra)>1 or any(not _slot_row(m,x,y)
                           or not (re.fullmatch(r"[1-9][0-9]?|(?:0|[1-9][0-9]?)[/／](?:0|[1-9][0-9]?)",m.text)
                                   or m.bounds and position.inside(m.x,m.y,SLOT_AREA)
                                   and re.fullmatch(r"0|[0-9]{1,2}[/／]|[/／][0-9]{1,2}",m.text))
                           for m in extra):
        raise RuntimeError("协助领取入口附近出现额外文字或金额，未操作")
    return x,y


def _assist_icon(ring,red):
    """从候选本身核实蓝钮轮廓和夜间金纹，不凭红点单独领取。"""
    # 以蓝色内圈覆盖率容纳白色图标，比较外围四角，排除整片蓝色背景。
    b,g,r=cv2.split(ring.astype(np.int16))
    blue=(b>110)&(b-r>28)&(b-g>5)
    y,x=np.ogrid[-40:41,-40:41]
    radius=x*x+y*y
    if blue[radius<=29**2].mean()>.28 and blue[radius>=43**2].mean()<.2:
        return True
    # 丰草区夜间地图的协助钮随背景变暗，原亮蓝仅约 15%。补查深蓝内圈和独立金色房屋纹样。
    # 实测深蓝内圈约 36%，外角约 12%，金纹 446 像素。仍要求同帧红点、完整领取提示及无额外费用。
    deep=(b>90)&(b-r>28)&(b-g>5)
    gold=(r>160)&(g>133)&(r-b>20)&(radius<29**2)
    # 夜景灯光可使图标外角也呈蓝色。此时要求内圈的金色上饰与下部两翼同时出现，
    # 另有实测红点、蓝底和唯一协助完成说明；外角不再单独决定否决。
    crest=gold[:36,25:56].sum()>=36 and gold[39:67,13:40].sum()>=55 and gold[39:67,41:68].sum()>=55
    if (deep[radius<=29**2].mean()>.30 and (deep[radius>=43**2].mean()<.2 or crest)
            and 240<=gold.sum()<=720 and red>.50):
        return True
    return None


def slot_label(occupied):
    """显示用户所见的实际分数，不把单个数字、无提示或部分派出写成满员。"""
    used,total=occupied
    return f"协助位 {used}/{total}"+(" 暂无可用位置" if total==0 else " 已满" if used==total else " 未满")


def slots(page,frame):
    """在圆钮下方读动态协助位，优先整行，其次两个实测紧框。金额、奖励行数不用于推断容量。"""
    def parse(text):
        """最多接受两位自然数。仅 0/0 允许零分母，拒绝缺斜线、前导零和分子大于分母。"""
        # 福荣区实机显示 0/0，没有协助位时照常领取左侧收益，不把 0/0 当满员。
        found=re.fullmatch(r"(0|[1-9]\d?)/(0|[1-9]\d?)",text.strip().replace("／","/"),flags=re.ASCII)
        if found is None:
            return None
        used,total=map(int,found.groups())
        if used>total:
            raise SlotDrift("协助人数大于总位数，重新核对")
        return used,total
    full=[mark for mark in page.labels if position.inside(mark.x,mark.y,SLOT_AREA)
          and ("/" in mark.text or "／" in mark.text)]
    if len(full)>1:
        # 同屏多份完整且相互矛盾的比例属于明确冲突，不能用后续缺字覆盖。
        confirmed={parse(mark.text) for mark in full if vision.PAGE_SCORE<mark.confidence<=1}
        if len(confirmed-{None})>1:
            raise RuntimeError("地产协助位存在不同的完整读数，未操作")
        raise SlotDrift("协助位读数重复，未继续操作")
    value=parse(full[0].text) if full else None
    if value and full[0].bounds and vision.PAGE_SCORE<full[0].confidence<=1:
        return value
    if full and not value and (vision.PAGE_SCORE<full[0].confidence<=1 or not re.fullmatch(r"[0-9/／]+",full[0].text)):
        raise SlotDrift("协助位比例不完整，未继续操作")
    # 1920×1080 实机整页漏掉 2/2，三个像素倍数下的窄框和宽框分别得到约 .72 和 .75。
    # 扩容后若第一组因位数增多而截断，只接收两种宽框一致的完整比例。没有斜线绝不自行补齐。
    boxes=((1819,197,1860,219),(1814,193,1864,225),(1805,194,1874,226),(1810,195,1870,222))
    # 优先原有三倍字形。整行实测移动时按行重定位，完全漏读再由公共同帧宽框查唯一的比例。
    if full:
        dx,dy=full[0].x-1839,full[0].y-208
        shifted=[position.shift(box,dx,dy) for box in boxes]
        if None in shifted:
            # 分数按整栏搜索。检测框仍完整时，不用栏中心再次裁掉边缘的实测读数。
            if not full[0].bounds:
                raise SlotDrift("协助位区域不完整")
            l,t,r,b=full[0].bounds
            boxes=tuple((l-d,t-d,r+d,b+d) for d in (1,2,4,6) if d<=min(l,t,1920-r,1080-b))
            if len(boxes)<2:
                raise SlotDrift("协助位区域不完整")
        else:
            boxes=shifted
    tiles=[cv2.resize(frame[y:b,x:r],None,fx=3,fy=3,interpolation=cv2.INTER_CUBIC) for x,y,r,b in boxes]
    rows,_=vision.reader().text_recognizer(tiles)
    if rows is None or len(rows)!=len(boxes):
        raise SlotDrift("局部协助位读数不完整，等待原页")
    good=[reading for text,score in rows if vision.PAGE_SCORE<score<=1 and (reading:=parse(text))]
    if len(good)<2 and value and full[0].bounds:
        # 三倍字形走 v3 专用入口。只补这枚实测比例的弱读原框，不让别行或预设人数参与投票。
        for box,(text,score) in zip(boxes,rows):
            if vision.PAGE_SCORE<score<=1 or not re.fullmatch(r"[0-9]{1,2}[/／][0-9]{1,2}",text):
                continue
            word,q=vision.ocr_review.reconsider(frame,box,(text,score),
                                               pattern=r"[0-9]{1,2}[/／][0-9]{1,2}",minimum=vision.PAGE_SCORE)
            if vision.PAGE_SCORE<q<=1 and (reading:=parse(word)):
                if reading!=parse(text) or reading!=value:
                    raise SlotDrift("协助位同框读数不符，等待原页复核")
                good.append(reading)
                if len(good)>=2:
                    break
    if len(set(good))>1:
        raise RuntimeError("局部协助位读数冲突，未继续操作")
    if len(good)>=2 and full and full[0].bounds:
        if value and value!=good[0]:
            raise SlotDrift("协助位整行与局部读数不符，等待原位复核")
        return good[0]
    if full and not value:
        raise SlotDrift("协助位比例不完整，未继续操作")
    if not full:
        raw=vision.local_value(frame,boxes,r"[0-9]{1,2}[/／][0-9]{1,2}",min_score=vision.PAGE_SCORE,require_bounds=True)
        if raw:
            checked=parse(raw)
            if good and checked!=good[0]:
                raise SlotDrift("协助位补读出现不同数字")
            return checked
    return None


def _before_slots(page,frame,button):
    """仅用同帧蓝钮下方的完整分数作基线。单个红点数字、报告行数都不能代表派遣人数。"""
    x,y=button
    def matches(labels):
        # 只接受本轮搜索范围内、实测蓝钮下方同一行的完整比例。
        return [m for m in labels if _slot_row(m,x,y) and ("/" in m.text or "／" in m.text)]
    marks=matches(page.labels)
    # 协助完成时，右上实机显示单数 3。缺省比例不影响领取，不反复裁这行找斜线。
    if not marks:
        return None
    if len(marks)!=1 or not marks[0].bounds:
        raise SlotDrift("协助完成图标下的席位尚未读清")
    return slots(vision.Page(tuple(marks)),frame)


def _gold(frame,point,*,full=False):
    """实测字心周围的收益条。满仓为红字金底，不能再用普通按钮的深色字占比否决。"""
    tile=locate.around(frame,*point,(-90,-11,67,12))
    if tile is None:
        return False
    b,g,r=cv2.split(tile.astype(np.int16))
    coverage=((r>=175)&(g>=142)&(r-b>36)).mean()
    return coverage>.49 if full else .49<coverage<.91 and (r<120).mean()>=.08


def _income_dot(frame,right,y):
    """满仓字样被遮住时，找文字右上方的红点。实拍圆心距字框右沿约 26、向上约 11 像素。"""
    tile=locate.around(frame,right,y,(-5,-32,55,12))
    if tile is None:
        return False
    blue,g,red=cv2.split(tile.astype(np.int16))
    dots=cv2.connectedComponentsWithStats(np.uint8((red>145)&(red-g>58)&(red-blue>64)))[2][1:]
    return any(8<=w<=26 and 8<=h<=26 and 45<=n<=440 and abs(w-h)<=7 for _,_,w,h,n in dots)


def income_label(page,frame):
    """完整字样和金底即可定位。弱读只补当前收益条，不先找普通按钮再单独找满仓。"""
    def marks(labels):
        return [(item,hit[1]) for item in labels if item.bounds and position.inside(item.x,item.y,INCOME_AREA)
                and (hit:=INCOME_TEXT.fullmatch(item.text))]

    found=marks(page.labels)
    if not found:
        found=marks(vision.measured_labels(frame,INCOME_AREA))
    if len(found)!=1:
        return None
    item,word=found[0]
    name=AVAILABLE if word==AVAILABLE else FULL
    l,t,r,b=item.bounds
    if not (0<l<r<1920 and 0<t<b<1080):
        return None
    # 楼形图标合框时保留右边文字，实机五个字约 116 像素，四个字约 91 像素。
    width=116 if name==AVAILABLE else 91
    left=max(l,r-width)
    point=((left+r)//2,(t+b)//2)
    if not _gold(frame,point,full=name==FULL):
        return None
    score=item.confidence
    if not (vision.PAGE_SCORE<score<=1 and (word==name or _income_dot(frame,r,point[1]))):
        # 只有缺字且没有红点佐证或读数偏弱才复读。实测落点始终留在原文字框内。
        if t<3 or b+3>=1080 or r+3>=1920:
            return None
        boxes=((r-width,t-2,r+3,b+2),(max(l,r-width-4),t-3,r+2,b+3))
        scores=[]
        for text,q in vision.words_at(frame,*boxes):
            if not vision.PAGE_SCORE<q<=1:
                continue
            hit=INCOME_TEXT.fullmatch(text)
            if "后可领取" in text or hit and (hit[1]==AVAILABLE)!=(name==AVAILABLE):
                return None
            if hit and hit[1]==name:
                scores.append(q)
        if not scores:
            return None
        score=max(scores)
    return vision.Label(name,*point,score,bounds=(left,t,r,b))


def returnable(page,frame):
    """只认同帧地产双标题和无遮挡的主页。不能据此领取、派遣或结清任何票。"""
    return bool(safe(page,frame).only(("城市地产",),TITLE) and frame is not None
                and page.only(("计划阶段",),(886,115,1033,188))
                and not page.has("协助报告","一键协助","关闭"))


def _read_assist(page,frame,ctx=None):
    """只读右侧。协助提示未齐时保留未知，不把缺字判成已满或无事可做。"""
    assist=_assist(page,frame)
    if assist is None:
        return Income(None,None)
    try:
        occupied=_before_slots(page,frame,assist) if assist else slots(page,frame)
    except SlotDrift:
        if ctx is not None:
            locate.missing(ctx,frame,SLOT_AREA,pending=ctx.phase=="estate_dispatch")
        occupied=None
    return Income(None,bool(assist),occupied,assist_point=assist or None)


def read(page,frame,*,ctx=None,side=None):
    """共用页眉和遮挡检查。按动作分别核实普通收益与协助，预览才同时返回两栏。"""
    if not returnable(page,frame):
        return None
    if side=="estate_assist":
        return _read_assist(page,frame,ctx)
    # 同一收益条只取一种状态。右上协助独立，左上出现倒计时和满仓的叠影则等待新帧。
    labels=[t for t in page.labels if ("可领取" in t.text or
            position.inside(t.x,t.y,INCOME_AREA) and INCOME_TEXT.fullmatch(t.text)) and not (
            position.inside(t.x,t.y,(1630,152,1720,188))
            and ("协助完成" in t.text or "可领取奖励" in t.text))]
    if len(labels)>1:
        return None
    cooling=False
    if labels:
        badge=labels[0]
        if not position.inside(badge.x,badge.y,(174,85,INCOME_AREA[2],137)):
            return None
        cooling="后可领取收益" in badge.text
        if cooling and _gold(frame,(badge.x,badge.y)):
            return None
        if not cooling and not (badge.text in ("可领取","前可领取") or "当前可领取" in badge.text
                                or INCOME_TEXT.fullmatch(badge.text)):
            return None
    button=None if cooling else income_label(page,frame)
    if not cooling and not button:
        return None
    right=Income(None,None) if side=="estate_claim" else _read_assist(page,frame,ctx)
    return Income(not cooling,right.assist,right.occupied,(button.x,button.y) if button else None,
                  right.assist_point,claim_label=button)


def _right_view(ctx,view):
    """左边核实完才读协助。正常复用刚才的地产图，缺证时只补右侧，不再判断收益。"""
    from modules.management.orchestration import run_history
    latest=view
    for image in retrying.samples(ctx,initial=view.frame,observe_only=True):
        if image is None:
            incidents.signal(ctx,"read")
            continue
        try:
            if image is view.frame:
                page=view.page
                item=_read_assist(page,image,ctx)
            else:
                page=vision.recognized(image).check_update()
                item=read(page,image,ctx=ctx,side="estate_assist")
        except vision.TimedOverlay as error:
            incidents.signal(ctx,"read",frame=image,error=error)
            continue
        if item and image is ctx._frame and ctx.frame_epoch==ctx.focus_epoch and not ctx.focus_pending.is_set():
            latest=city.View(page,image,item)
            if item.assist is True or item.assist is False and item.occupied is not None:
                return latest
        locate.missing(ctx,image,SLOT_AREA)
    run_history.mark_skipped(ctx)
    ctx.log("地产协助提示或席位未读清，保留普通收益结果，跳过本次协助")
    return latest


@dataclass(frozen=True)
class Report:
    """仅保存本次报告中已辨认的奖励行，用于比对相邻帧。"""
    rows:tuple
    free:bool
    close_point:tuple|None=None
    send_point:tuple|None=None

    def signature(self):
        """金额允许因报告不同而变化，同一张报告的行和金额须保持稳定。"""
        return self.rows


def _close_hint(page):
    """只有一枚处在报告底栏的关闭残字时，只等过渡结束，不能凭它确认报告或点击。"""
    controls=[t for t in page.labels if "关闭" in t.text]
    return (len(controls)==1 and controls[0].text=="关闭" and controls[0].bounds
            and position.inside(controls[0].x,controls[0].y,(661,968,751,1011))
            and not page.has("确认","取消","是否","确定","同意","费用","选择","支付","花费","充值",
                             "消耗","购买","兑换","登录","验证","提示","错误","警告","重试","继续"))


def received(page,frame):
    """只核已经发出的协助领取。返回本次报告和独立的免费派遣判断，派遣资格不能替代领取回执。"""
    # 完整“关闭”位于公共弹窗区内。先验证当前报告，只有通过下方奖励行、按钮底色
    # 和位置核实后，才能从风险副本中剔除这一枚按钮。正文和其他同名控件均保留。
    page.check_update()
    # 报告与主页交叠时只等下一帧，绝不从剔除说明后的背景签发关闭、派遣或到账。
    # 仍先查原页外的收费、账号与其它弹层。没有原页说明时沿用完整报告逐行检查。
    rest=_without_notes(page,frame)
    if rest is not page and (rest.has("协助报告","一键协助") or _close_hint(rest)):
        rest.safe()
        if not rest.has("是否","确定","确认","取消","支付","收费","交易","消耗","费用","选择","指派"):
            return None
    heading=locate.caption(page,("协助报告",),REPORT_TITLE,frame=frame)
    if frame is None or not heading:
        if _close_hint(page):
            page.safe()
            return None
        safe(page,frame)
        return None
    page.safe()
    close=locate.one(page,frame,("关闭",),(661,968,751,1011))
    if not close or not heading.bounds or not close.bounds or close.y<=heading.y:
        return None
    if any("关闭" in t.text and not close.same_detection(t) for t in page.labels):
        return None
    labels=[t for t in page.labels if t.text=="一键协助" and position.inside(t.x,t.y,(1160,968,1275,1011))]
    if len(labels)>1:
        return None
    option=labels[0] if labels else None
    send=locate.one(page,frame,("一键协助",),(1160,968,1275,1011))
    # 报告按实测行排序。金额左侧可能另有数量，两个数字须同一行且各自落在所属列中。
    numbers=[]
    places=[]
    for mark in page.labels:
        if mark in (close,option,heading) or close.same_detection(mark) or heading.same_detection(mark):
            continue
        if position.inside(mark.x,mark.y,(1850,12,1919,38)) and re.fullmatch(r"(?:[0-9]{1,3}[fr]ps|[fr]ps)",mark.text,re.I):
            continue
        if (position.inside(mark.x,mark.y,(555,295,741,809))
                and re.fullmatch(r"M?[\u4e00-\u9fff]{2,12}",mark.text)
                and not any(w in mark.text for w in ("获得","协助","领取","付款","派出","需要","奖励","购买","兑换"))):
            places.append(mark)
        elif (position.inside(mark.x,mark.y,(504,378,709,912))
              and re.fullmatch(r"[1-9][0-9]{0,7}",mark.text)):
            numbers.append(mark)
        else:
            return None
    groups=[]
    for mark in sorted(numbers,key=lambda t:t.y):
        # 原实测数量和金额在同一行。字号不同造成字心差时只允许实测框上下交叠，不能拼邻行。
        first=groups[-1][0] if groups else None
        if first and (abs(mark.y-first.y)<=24 or first.bounds and mark.bounds
                      and max(first.bounds[1],mark.bounds[1])<min(first.bounds[3],mark.bounds[3])):
            groups[-1].append(mark)
        else:
            groups.append([mark])
    if not 1<=len(groups)<=4 or len(places)>len(groups):
        return None
    rows=[]
    for i,group in enumerate(groups):
        if len(group)>2:
            return None
        group.sort(key=lambda t:t.x)
        mark=group[-1]
        cy=402+162*i
        if (not mark.bounds or not 0<mark.bounds[0]<mark.bounds[2]<1920
                or not 0<mark.bounds[1]<mark.bounds[3]<1080
                or not position.inside(mark.x,mark.y,(619,cy-24,709,cy+24))):
            return None
        count=None
        if len(group)==2:
            left=group[0]
            if (not position.inside(left.x,left.y,(504,cy-24,590,cy+24)) or left.confidence<.70
                    or len(left.text)>2 or not left.bounds or not mark.bounds or left.bounds[2]>=mark.bounds[0]):
                return None
            count=left.text
        if mark.confidence<.65:
            # 归属来自本行实测金额边界。相邻数量也在 150 范围内，不能借旁列的读数补足本栏。
            l,t,r,b=mark.bounds
            limit=group[0].bounds[2] if len(group)==2 else 0
            boxes=tuple(dict.fromkeys((max(limit,l-pad),max(0,t-pad),min(1920,r+pad),min(1080,b+pad))
                                      for pad in (4,8,12)))
            words=[w for w,q in vision.words_at(frame,*boxes) if w and .70<=q<=1]
            if len(words)<2 or any(w!=mark.text for w in words):
                return None
        rows.append((count,mark.text))
    seen=set()
    for place in places:
        # 地点是金额上方的建筑行。图标与金额共用横向位移，不能从别行挪用建筑图案。
        matches=[i for i,g in enumerate(groups) if 0<g[-1].y-place.y<162]
        if len(matches)!=1 or matches[0] in seen:
            return None
        i=matches[0]
        seen.add(i)
        # 左侧图案按本行实测金额横坐标和地点行的纵坐标取样，金额自身按栏定位而非固定宽度。
        # 原建筑图案横向为 514…555，同一行金额参考中心为 664。
        glyph=locate.around(frame,groups[i][-1].x,place.y,(514-664,-19,555-664,18))
        if glyph is None or not 220<=(glyph.min(2)>155).sum()<=640:
            return None
        # 两份奖励数值可能相同。可见的建筑名也属于原报告行，不可借同价的另一行。
        rows[i]=(*rows[i],place.text)
    left=locate.around(frame,close.x,close.y,(-125,-25,125,21))
    if left is None or left.mean(axis=(0,1)).max()>38:
        return None
    if (groups[0][-1].y<=heading.y or groups[-1][-1].y>=close.y
            or send and (send.x<=close.x or send.y<=groups[-1][-1].y)):
        return None
    rest=page.without_controls(close)
    if rest.has("关闭"):
        return None
    safe(rest)
    free=bool(send and _free_dispatch(frame,send))
    return Report(tuple(rows),free,(close.x,close.y),(send.x,send.y) if free else None)


def _free_dispatch(frame,button):
    """仅在实测右按钮两侧无货币、数字或额外图标时才给出免费派遣证据。"""
    right=locate.around(frame,button.x,button.y,(-128,-25,122,21))
    if right is None:
        return False
    if np.abs(right.mean(axis=(0,1))-(163,202,217)).max()>22:
        return False
    sides=np.concatenate((right[:,4:62],right[:,193:246]),axis=1).astype(np.int16)
    # 夜间界面的金色底有横向扫光，不能全框减一个常量。按各列中位数核对局部异常，
    # 并检查整体底色，以防贯穿整列的额外图标被抵消。普通字不在两侧的判定区。
    b,g,r=cv2.split(right.astype(np.int16))
    icon=(b-r>22)|(g-r>22)|(r-b>120)|(r-g>58)|(b-g>22)
    # 夜间扫光会产生红蓝差 98 至 116 的分散亮点，实测每块最多三个像素。
    # 连片色块仍作为未知图标拦截，其他颜色和文字两侧保留独立检查。
    warm=((r-b>98)&(r-b<=120)).astype(np.uint8)
    patches=cv2.connectedComponentsWithStats(warm)[2][1:,4]
    edge=(np.abs(sides-np.median(sides,axis=0)).max(axis=2)>48)
    dim=(sides[:,:,1]<148)|(sides[:,:,2]<168)
    return not (icon.sum()>12 or (patches>3).any() or (edge|dim).sum()>12)


def report(page,frame):
    """仅返回派遣按钮本帧已确认为免费的报告。无报告和仅允许关闭都不授予派遣许可。"""
    result=received(page,frame)
    return result if result and result.free else None


def current_report(ctx,page,frame):
    """在操作前和临按时核实本次报告的行及本阶段唯一按钮，返回是否仍允许当前动作。"""
    origin=vars(ctx).get("_assist_origin")
    if not origin or not origin.same_run(ctx):
        return False
    item=report(page,frame) if ctx.phase=="estate_dispatch" else received(page,frame)
    return bool(item and ctx.phase in ("estate_dispatch","assist_close")
                and vars(ctx).get("_assist_rows")==item.rows and _matches_input(ctx,item))


def _point(info,phase):
    if isinstance(info,Income):
        return {"estate_claim":info.claim_point,"estate_assist":info.assist_point}.get(phase)
    if isinstance(info,Report):
        return {"estate_dispatch":info.send_point,"assist_close":info.close_point}.get(phase)
    return None


def action_point(frame,phase):
    """供公共看护在移动和按下前独立复核实际点，不从名义常量发放凭据。"""
    page=vision.recognized(frame)
    info=received(page,frame) if phase in ("estate_dispatch","assist_close") else read(page,frame,side=phase)
    return _point(info,phase)


def _identity(info,phase=None):
    """左右两组操作独立。普通收益只看金条，协助看完成标记和本次席位。"""
    if isinstance(info,Report):
        return info.rows,info.free
    if phase=="estate_claim":
        return info.ready,getattr(info.claim_label,"text",None)
    if phase=="estate_assist":
        return info.assist,info.occupied
    return info.signature()


def _has_vacancy(origin):
    """只用本次协助领取前已核实的完整人数和容量。0/0、满员和未读清都不能证明增量。"""
    before=getattr(origin,"before_slots",None)
    return before is not None and 0<=before[0]<before[1]


def _matches_input(ctx,info):
    if isinstance(info,Report) and ctx.phase=="estate_dispatch" and not _has_vacancy(vars(ctx).get("_assist_origin")):
        return False
    expected=vars(ctx).get("_estate_expected")
    if expected is None:
        return True
    if len(expected)==3:
        # 只有领取报告的首发在这里携带原票。数字缺失只撤销一键重派，绝不给补点放宽条件。
        phase,identity,scope=expected
        if (ctx.phase!=phase or phase!="estate_assist" or scope.issued is not None
                or scope.claim_changed or not isinstance(info,Income)
                or identity[0] is not True or info.assist is not True or not info.assist_point):
            return False
        if info.occupied is None:
            scope.before_slots=None
        elif scope.seen_slots is None:
            scope.seen_slots=info.occupied
        elif info.occupied!=scope.seen_slots:
            return False
        return True
    return expected==(ctx.phase,_identity(info,ctx.phase))


def _issue(ctx,scope,view):
    """首发时保留实际目标的身份，不保存用于补点的旧位置。"""
    phase=ctx.phase
    identity=scope.estate_identity=_identity(view.info,phase)
    original=vars(ctx).get("_assist_origin")
    rows=vars(ctx).get("_assist_rows")
    report_step=isinstance(view.info,Report)
    expected=(phase,identity,scope) if phase=="estate_assist" else (phase,identity)

    def valid():
        if vars(ctx).get("_estate_expected") is not expected:
            return False
        if report_step:
            return (original is not None and original is vars(ctx).get("_assist_origin")
                    and original.same_context(ctx) and original.ticket.name=="estate_assist"
                    and original.issued is not None and original.issued.phase=="estate_assist"
                    and original.issued.sent_at and not original.issued.uncertain
                    and original.issued.before+1==ctx.delivered
                    and rows is vars(ctx).get("_assist_rows") and rows==view.info.rows
                    and (phase!="estate_dispatch" or view.info.free and _has_vacancy(original)))
        return phase!="estate_claim" or not income_sent(ctx)

    def rebuild(frame):
        page=vision.recognized(frame)
        info=received(page,frame) if report_step else _observe(ctx,side=phase)(page,frame)
        if not info:
            return None
        if not _matches_input(ctx,info) or report_step and not original.same_run(ctx):
            clicks.failed(ctx,"receipt",frame=frame,pending=True)
            raise RuntimeError("地产收益、报告或免费状态已经变化，未再次操作")
        target=_point(info,phase)
        return (identity,target,original) if target else None

    ctx._estate_expected=expected
    try:
        claim_click(ctx,scope,_point(view.info,phase),rebuild,frame=view.frame,valid=valid)
    finally:
        ctx._estate_expected=None


def income_sent(ctx):
    """同一轮指令防重。主页的跨任务发送历史只用于展示，不代表今天已无收益。"""
    return getattr(ctx.stop,"_maid49_income_issued",False)


def _record_income(ctx):
    ctx.stop._maid49_income_issued=True
    ctx.estate_sent.set()


def _retry_original(ctx,scope,frame,info):
    """只在两次读到相同的可用控件时再试，绝不拿旧位置去点新出现的报告或选人页。"""
    phase=ctx.phase
    target=_point(info,phase)
    if not target or _identity(info,phase)!=scope.estate_identity:
        scope.miss_sample=None
        if info is not None and not (phase=="estate_assist" and info.occupied is None):
            scope.claim_changed=True
        return False
    if not missed(ctx,scope,frame):
        return False
    if phase=="estate_dispatch":
        original=vars(ctx).get("_assist_origin")
        if (not info.free or not _has_vacancy(original) or not original.same_run(ctx)
                or original.issued.before+1!=scope.issued.before or info.rows!=vars(ctx).get("_assist_rows")):
            return False
    expected=phase,scope.estate_identity
    ctx._estate_expected=expected
    try:
        def current(image):
            # _DailyProof 刚刚在这张新图上核过本次目标、文字框、遮挡、免费状态和 expected。
            return (ctx._watch.review_frame is image and vars(ctx).get("_estate_expected") is expected
                    and ctx.phase==phase and not scope.claim_changed)
        return retry_claim(ctx,scope,frame,target,verify=current)
    finally:
        ctx._estate_expected=None


def _click(ctx,view,label,reader,topic,*,before_slots=None):
    """第三帧复核后持久登记指定动作，确认待核对记录可读才输入，返回本次凭据。"""
    ctx.phase=topic
    ledger=vars(ctx).get("ledger")
    if ledger is None:
        incidents.signal(ctx,"receipt",frame=view.frame,pending=True)
        raise RuntimeError("缺少地产协助核对账本，未点击")
    ledger.require_clear(TOPICS)
    if topic=="estate_assist":
        reader=lambda page,image:read(page,image,side="estate_assist")
    active=city.verify(ctx,view,label,reader)
    point=_point(active.info,topic)
    origin=vars(ctx).get("_assist_origin")
    if (topic=="estate_assist" and before_slots is not None and active.info.occupied is not None
            and active.info.occupied!=before_slots):
        incidents.signal(ctx,"unstable",frame=active.frame)
        raise RuntimeError("领前协助位变化，未登记领取")
    if topic=="estate_dispatch" and (not _has_vacancy(origin) or not origin.same_run(ctx) or active.frame is not ctx._frame
            or not active.info.free or active.info.rows!=vars(ctx).get("_assist_rows")):
        incidents.signal(ctx,"receipt",frame=active.frame)
        raise RuntimeError("原协助报告、领前空位或免费资格未确认，未登记派遣")
    if not point:
        incidents.signal(ctx,"motion",frame=active.frame)
        raise RuntimeError("地产协助实际位置未核实，未点击")
    token=receipts.begin(ctx,topic)
    if token is None or token not in ledger.pending():
        incidents.signal(ctx,"receipt",frame=active.frame,pending=True)
        raise RuntimeError("地产协助记录未能回读，未点击")
    scope=ClaimScope(ctx,token)
    ctx.claim_attempted=True
    if topic=="estate_assist":
        scope.seen_slots=before_slots if before_slots is not None else active.info.occupied
        scope.before_slots=before_slots if active.info.occupied==before_slots else None
    _issue(ctx,scope,active)
    return scope


def _assist_once(ctx,view):
    """协助完成才开报告，空位本身不代表已经完成。领取和重派分别只核实原笔。"""
    ctx.phase="estate_assist"
    with checking(ctx):
        # 本帧已有完整比例才沿用。可领标志与派遣容量分开，报告关闭后重新读实际空位。
        before=view.info.occupied
        if before is None:
            ctx.log("地产协助 · 先领报告，返回后查看空位")
        scope=_click(ctx,view,ASSIST,read,"estate_assist",before_slots=before)
        def read_report(page,frame):
            # 旧入口仍带红点、蓝钮、完成提示且人数没有改变，才允许补开这一次报告。
            if page.has("协助报告","一键协助","关闭"):
                scope.claim_changed=True
            if not scope.claim_changed and page.only(("城市地产",),TITLE):
                info=read(page,frame,ctx=ctx,side="estate_assist")
                if info is not None:
                    _retry_original(ctx,scope,frame,info)
                    return None
                scope.miss_sample=None
            item=received(page,frame)
            if item:
                scope.claim_changed=True
            return item
        dialog=city.stable(ctx,read_report,"协助报告",heading=("协助报告",REPORT_TITLE),scope=scope)
        clicks.confirm(ctx,frame=dialog.frame)
    scope.require(ctx,dialog.frame)
    receipts.finish(ctx,scope.ticket)
    # 协助领取已经结清。后续只保留其来源，重新核实原窗、本号、实测报告与派遣是否免费。
    ctx._assist_origin=scope
    ctx._assist_rows=dialog.info.rows
    try:
        available=_has_vacancy(scope)
        ctx.phase="estate_dispatch" if available else "assist_close"
        epoch=ctx.focus_epoch
        consecutive=0
        # stable 已对原报告的奖励行做过双帧核对。无空位时直接交给关闭前复核，
        # 只有确实可能派遣才补验两帧免费状态。换帧、平移时仍重新取证。
        reuse=(not available and dialog.frame is ctx._frame and ctx.frame_epoch==epoch
               and not ctx.focus_pending.is_set() and scope.same_run(ctx))
        current=dialog if reuse else None
        matched=2 if reuse else 0
        for image in (() if reuse else retrying.pairs(ctx,initial=dialog.frame)):
            current=None
            if (image is None or ctx.focus_epoch!=epoch or image is not ctx._frame
                    or ctx.frame_epoch!=epoch or ctx.focus_pending.is_set()):
                epoch=ctx.focus_epoch
                matched=0
                consecutive=0
                continue
            if not scope.same_run(ctx):
                incidents.signal(ctx,"blocked",frame=image)
                raise RuntimeError("协助报告原窗口或账号变化，未派遣或关闭")
            try:
                if image is dialog.frame and not image.flags.writeable:
                    page,item=dialog.page,dialog.info
                else:
                    page=vision.recognized(image)
                    item=received(page,image)
            except vision.TimedOverlay as error:
                incidents.signal(ctx,"read",frame=image,error=error)
                matched=consecutive=0
                continue
            if not item:
                incidents.signal(ctx,"daily",frame=image)
                matched=0
                consecutive=0
                continue
            if item.rows!=ctx._assist_rows:
                incidents.signal(ctx,"daily",frame=image)
                raise RuntimeError("协助报告奖励行变化，未派遣或关闭")
            matched+=1
            if available and not item.free:
                incidents.signal(ctx,"daily",frame=image,checked=False)
            current=city.View(page,image,item)
            if not available and matched>=2:
                break
            consecutive=consecutive+1 if item.free else 0
            if available and consecutive>=2:
                return _dispatch(ctx,current),True,""
        if (matched<2 or current is None or ctx.focus_epoch!=epoch or current.frame is not ctx._frame
                or ctx.frame_epoch!=epoch or ctx.focus_pending.is_set()):
            # 公共双帧重读已耗尽。读不清报告时无权关闭或再次申请同一动作。
            incidents.signal(ctx,"daily",frame=ctx._frame)
            raise RuntimeError("原协助报告未能连续核实，未派遣或关闭")
        ctx.phase="assist_close"
        with checking(ctx):
            checked=city.verify(ctx,current,CLOSE,received)
            close_scope=ClaimScope(ctx,None)
            if not scope.same_run(ctx) or _identity(checked.info)!=_identity(current.info):
                clicks.failed(ctx,"receipt",frame=checked.frame)
                raise RuntimeError("协助报告原状态变化，未关闭")
            _issue(ctx,close_scope,checked)

            def same_close(frame):
                """仅允许原报告的关闭键，报告行或免费派遣状态变化即放弃。"""
                page=vision.recognized(frame)
                # received 同时核实标题、原奖励行、关闭键与免费状态，补点不另套较窄的旧页名框。
                item=received(page,frame)
                if (item and vars(ctx).get("_assist_origin") is scope and scope.same_run(ctx)
                        and item.rows==ctx._assist_rows and _identity(item)==_identity(current.info)):
                    return city.View(page,frame,item)
                return None

            fresh=relocate(ctx,"dismiss",same_close)
            if fresh is not None:
                checked=city.verify(ctx,fresh,CLOSE,received)
                # 补点的请求已由公共层签发。再遇未发撤销也不能伪装成首次关闭。
                if not scope.same_run(ctx) or _identity(checked.info)!=_identity(current.info):
                    clicks.failed(ctx,"receipt",frame=checked.frame)
                    raise RuntimeError("补点前协助报告已经变化，未操作")
                close_scope.require_input(ctx,checked.frame)
                ctx._estate_expected=ctx.phase,_identity(current.info)
                try:
                    ctx.click(*checked.info.close_point)
                finally:
                    ctx._estate_expected=None
            home=city.stable(ctx,_observe(ctx,side="estate_assist"),"关闭协助报告后的地产主页",heading=("城市地产",TITLE))
            if not scope.same_run(ctx) or not close_scope.same_run(ctx) or home.frame is not ctx._frame:
                clicks.failed(ctx,"receipt",frame=home.frame)
                raise RuntimeError("协助报告关闭后原窗口或账号变化，未继续")
            clicks.confirm(ctx,frame=home.frame)
        # 关闭回执已经核实。单个完成数和报告行数均不换算容量，不重开这笔报告。
        if home.info.assist is None or home.info.assist is False and home.info.occupied is None:
            ctx.phase="estate_assist"
            home=_right_view(ctx,home)
        if home.info.assist is False and home.info.occupied is not None:
            return home,False,None
        return home,False,"已核实协助领取并关闭报告，后续状态未确认"
    finally:
        ctx._assist_rows=ctx._assist_origin=None


def _dispatch(ctx,dialog):
    """仅从已核对的免费协助报告重派一次。传入同一帧的报告，返回重新派出后的地产主页。"""
    with checking(ctx):
        scope=_click(ctx,dialog,DISPATCH,report,"estate_dispatch")
        return confirm_dispatch(ctx,scope.ticket,scope=scope)


def confirm_dispatch(ctx,token,*,scope=None):
    """仅验收本次免费协助的席位。报告落下时可能先透出地产的购买任务，等页眉完整后再判定。"""
    if token.name!="estate_dispatch" or token not in ctx.ledger.pending():
        raise RuntimeError("没有对应的一键协助记录，未继续")
    original=vars(ctx).get("_assist_origin")
    if (not scope or scope.ticket is not token or not scope.issued or scope.issued.phase!="estate_dispatch"
            or scope.issued.before+1!=ctx.delivered or not scope.issued.sent_at or scope.issued.uncertain
            or not original or not original.same_context(ctx) or not original.issued
            or original.issued.before+1!=scope.issued.before):
        clicks.failed(ctx,"receipt",pending=True)
        raise RuntimeError("协助领取或派遣原票与送达序号不符，未结清")
    before=original.before_slots
    observe=_observe(ctx,check_report=False,side="estate_assist")
    def returned(page,frame):
        """报告未消失时只观察，不能把后方的地产或余额作为派遣成功凭据。"""
        page.check_update()
        if _waiting_report(ctx,page,frame,scope=scope):
            return None
        if page.blocking_notice() or page.at_start():
            incidents.signal(ctx,"receipt",frame=frame,pending=True)
            raise RuntimeError("协助结束时出现其他提示，未再派遣")
        # 与进入地产时使用同一套页眉、里程碑说明和交易拦截。里程碑弱读不替代席位增量。
        info=observe(page,frame)
        scope.miss_sample=None
        if info is not None:
            scope.claim_changed=True
        return info
    # 旧的 1/2 仍为 1/2 不能证明本次派遣。基线未知时仅陈述当前事实，不核销待核票。
    last=None
    def increased(info):
        nonlocal last
        if info.assist is not False or not info.occupied:
            return False
        if last!=info.occupied:
            last=info.occupied
            status="领前没有可靠席位基线，保留待核" if before is None else "正在核对本次变化"
            ctx.log("一键协助已点击 · "+slot_label(last)+"，"+status)
        return bool(before is not None and last[1]==before[1] and last[0]>before[0])

    home=city.stable(ctx,returned,"本次派遣前后的协助位变化",stable_slots=True,heading=("城市地产",TITLE),
                     accept=increased,scope=scope)
    scope.require(ctx,home.frame)
    clicks.confirm(ctx,frame=home.frame)
    receipts.finish(ctx,token)
    return home


def home_hint(page):
    """判断 page 是否适合交给地产等待器。只用于观察和停止菜单补点，绝不替代领取或返回前的确认。"""
    if page.only(("城市地产",),TITLE):
        return True
    # 国服 1080p 转场实测。顶部计划阶段、左侧里程碑、左侧奖励栏可能比左上标题先到。
    # 任意两处固定位置相符时就地等候，实际操作仍须原始完整页通过 read 和输入层的再次核对。
    regions=(("计划阶段",(886,115,1033,188)),("里程碑",(62,244,176,292)),("可获得奖励",(69,420,194,469)))
    return sum(bool(page.only((word,),box)) for word,box in regions)>=2


def _moving_text(page):
    """仅判断是否值得丢弃这一帧重读，返回布尔值。不能把这里的判断或过滤后的文字作为任何操作许可。"""
    if (not home_hint(page) or page.blocking_notice() or page.obtained()
            or page.has("是否","确定","取消","确认","支付","消耗","兑换","补充","续费","充值","花费",
                        "登录","账号","验证码","使用","购买成功","立即购买","立即指派","价格","费用","抽取",
                        "选择","投资","加速","选人","交易","付费","售价","扣除","派遣","选取","前往","点击空白")):
        return False
    # 左侧任务条淡入时会合并圆点与文字，购买二字不一定在开头。右下购买率有时粘连相邻的席位数。
    # 限于 1080p 上这两处说明所在的原矩形，其余位置的任一购买或指派都立即拦截。
    notes=[t for t in page.labels if "购买" in t.text or "指派" in t.text]
    if not notes or not all(
            (position.inside(t.x,t.y,(75,292,384,409)) and len(t.text)>=5)
            or (position.inside(t.x,t.y,(1590,965,1722,1014)) and "购买率" in t.text)
            for t in notes):
        return False
    # 再交给原来的全局风险检查，其他告警和账号验证不能因同帧出现地产说明而被掩盖。
    # 只移除这两个误读词，保留所在行其余内容以检查行程不足等独立提示，绝不回传这张页面。
    from dataclasses import replace
    rest=tuple(replace(t,text=t.text.replace("购买","").replace("指派","")) if t in notes else t
               for t in page.labels)
    vision.Page(rest).safe()
    return True


def _waiting_report(ctx,page,frame,*,scope=None):
    """残存画面不作派遣成功依据。只有原报告、免费重派键、原票都还成立才允许补点。"""
    rows=vars(ctx).get("_assist_rows")
    if not rows or ctx.phase not in ("estate_dispatch","assist_close"):
        return False
    if not (page.has("协助报告","一键协助") or page.has("关闭") and _close_hint(_without_notes(page,frame))):
        return False
    item=received(page,frame)
    if item and item.rows!=rows:
        incidents.signal(ctx,"receipt",frame=frame,pending=True)
        raise RuntimeError("原协助报告的奖励行已变化，未继续操作")
    if item is None:
        if scope:
            scope.miss_sample=None
        incidents.signal(ctx,"read",frame=frame,pending=True)
    elif scope is not None and ctx.phase=="estate_dispatch":
        _retry_original(ctx,scope,frame,item)
    return True


def _observe(ctx,*,check_report=True,side=None):
    """给地产等待过程返回只读判定器。单帧里程碑缺字只作废该帧，绝不把未通过安全检查的页面交给输入层。"""
    def observe(page,frame):
        """读取城市地产当前帧。标题、里程碑和购买率在转场中异步出现，必须等到新的完整页面。"""
        try:
            if check_report and _waiting_report(ctx,page,frame):
                return None
            info=read(page,frame,ctx=ctx,side=side)
            if info and not _matches_input(ctx,info):
                clicks.failed(ctx,"receipt",frame=frame,pending=True)
                raise RuntimeError("原地产收益或协助状态已变化，未按下")
            return info
        except vision.ManualNotice:
            # 版本、验证和登录提示保留在原处，不重试也不自动关闭。
            incidents.signal(ctx,"blocked",frame=frame)
            raise
        except (vision.ResourcePrompt,EstateChoice):
            # 实机中“购买福荣区3号至福荣区9号”和“购买率”是常驻说明，原页仍可能弹出真实交易。
            # 只在地产主页且疑义来自固定说明栏时等新帧。居中按钮、其他位置的交易和登录提示一律不放行。
            incidents.signal(ctx,"daily",frame=frame)
            ctx.check()
            if not _moving_text(page):
                raise
            from modules.management.orchestration import feedback
            if page.only(("城市地产",),TITLE):
                feedback.reward(ctx,"estate_recheck")
                ctx.log("地产说明尚未读全，等待下一帧，不重复领取")
            else:
                feedback.reward(ctx,"estate_wait_title")
                ctx.log("已见地产栏目，等待左上标题和完整画面，本帧不操作")
            return None
    return observe


def run(ctx,*,preview=False):
    """分别处理普通收益及免费协助；预览只读取主页，不领取、不派出。"""
    # 先处理本轮收益，随后用同一幅画面核对协助位，不反复读另一栏。
    sent=income_sent(ctx) if not preview else False
    observe=_observe(ctx,side=None if preview else "estate_claim")
    def open_estate():
        """只重做领取前的入口识别，返回已确认的地产画面。"""
        initial=city.enter(ctx,"estate")
        if initial is not None:
            return city.stable(ctx,observe,"城市地产",initial=initial,heading=("城市地产",TITLE),preview=preview)
        with checking(ctx):
            opened=city.stable(ctx,observe,"城市地产",heading=("城市地产",TITLE),preview=preview,opening=True)
            clicks.confirm(ctx,frame=opened.frame)
            return opened
    view=menu_recovery.route(ctx,open_estate)
    if preview:
        return view.info.summary()+"，未收取"
    if sent:
        if view.info.ready:
            from modules.management.orchestration import run_history
            run_history.mark_skipped(ctx)
            result="跳过地产普通收益 · 本轮已处理过这一笔，仍可领取，未另起一笔"
        else:
            result="本轮已处理普通收益，当前处于冷却"
    elif view.info.ready:
        view=city.verify(ctx,view,view.info.claim_label,lambda page,image:read(page,image,side="estate_claim"))
        ctx.phase="estate_claim"
        ctx.check()
        if view.info.claim_label.text==FULL:
            ctx.log("城市地产 · 普通收益已达上限，准备领取左上收益")
        # 只有明确尚未发出时可以撤销首发意图。之后的纠错始终绑定同一领取，不再新建。
        from modules.control import desktop
        origin=ClaimScope(ctx,None)
        sent_before=ctx.delivered
        attempted=ctx.claim_attempted
        prior=vars(ctx).get("_last_click")
        ctx.claim_attempted=True
        with checking(ctx):
            try:
                _issue(ctx,origin,view)
            except Exception as error:
                act=vars(ctx).get("_last_click")
                # 拒绝前未到系统调用才撤回本次冻结。待核、不明、已按下和松键异常继续防重。
                known_unsent=(act is prior or act is not None and act.phase=="estate_claim"
                              and act.before==sent_before and not (act.attempted or act.sent_at or act.uncertain))
                if (known_unsent and ctx.delivered==sent_before and not isinstance(error,desktop.ReleaseUnconfirmed)
                        and not ctx._committing and not ctx._watch.held.active):
                    ctx.claim_attempted=attempted
                else:
                    _record_income(ctx)
                raise
            _record_income(ctx)
            if ctx.delivered!=sent_before+1:
                clicks.failed(ctx,"receipt",pending=True)
                raise RuntimeError("普通收益发送状态不明，未再次领取")
            # 已经送入系统不等于游戏收到了。冷却可直接确认，仍是同一金条才交公共纠错。
            def after_income(page,frame):
                info=observe(page,frame)
                if info is None:
                    origin.miss_sample=None
                elif not info.ready:
                    origin.claim_changed=True
                else:
                    _retry_original(ctx,origin,frame,info)
                return info
            issued_at=origin.issued.sent_at
            if (left:=.65-(time.monotonic()-issued_at))>0:
                ctx.wait(left)
            view=city.stable(ctx,after_income,"地产领取状态",heading=("城市地产",TITLE),accept=lambda info:not info.ready)
            if not origin.same_run(ctx) or view.frame is not ctx._frame:
                clicks.failed(ctx,"receipt",frame=view.frame,pending=True)
                raise RuntimeError("地产普通收益原窗口或账号已变化，未记入周常")
            clicks.confirm(ctx,frame=view.frame)
        # 只有本次真的按过且进入冷却才计入本机周常，不把已冷却的跳过算成领取。
        session=vars(ctx).get("energy_session")
        if session is not None:
            session.property_received(ctx)
        result="补点后普通收益进入冷却" if origin.issued.retries else "普通收益已领取并进入冷却"
    else:
        result="普通收益正在冷却，已跳过"
    view=_right_view(ctx,view)
    if view.info.assist is None:
        result+=" · 协助提示未读清，本项跳过"
    elif view.info.assist:
        view,dispatched,reason=_assist_once(ctx,view)
        if dispatched:
            # 报告本身只派一次。核销后剩余空位由独立总览处理。
            label=slot_label(view.info.occupied)
            result+=" · 已点一键协助，"+label
            ctx.log("地产协助 · "+label)
        elif reason is None:
            # 确认有空位就由总览接手。是否漏派以实际补位后的结果为准。
            result+=" · 已核实协助领取并关闭报告"
            if view.info.occupied[0]<view.info.occupied[1]:
                ctx.log("地产协助 · 报告已领取，继续补位")
        else:
            from modules.management.orchestration import run_history
            run_history.mark_skipped(ctx)
            ctx.log("地产协助 · "+reason)
            result+=" · "+reason
    count=view.info.occupied
    if view.info.assist is False and count and count[0]<count[1]:
        from modules.daily_rewards import estate_vacancy
        view,summary=estate_vacancy.fill(ctx,view)
        if summary:
            result+=" · "+summary
    elif count and not view.info.assist and slot_label(count) not in result:
        result+=" · "+slot_label(count)
    elif view.info.assist is False and count is None:
        result+=" · 协助位未读清，未派遣"
    city.back(ctx,view,"estate_back",returnable,via_hub=True)
    return result
