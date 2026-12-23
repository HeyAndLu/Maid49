"""地产普通收益和免费协助。两处领取独立核对，不投资、不选人、不加速。"""
from dataclasses import dataclass
import cv2
import numpy as np
import re
import vision
from devtools import city, receipts, menu_recovery


# 实机 1920×1080 左上角。只取“当前可领取”文字中心，不碰投资、指派或左侧的里程碑。
TITLE=(90,28,243,102)
CLAIM=vision.Label("当前可领取",367,114)
# 右上圆钮、右下确认入口均为已核实的国服 1080p 落点，不随识别到的提示文字移动。
ASSIST=vision.Label("协助完成",1839,164)
DISPATCH=vision.Label("一键协助",1218,989)
# 同一份报告上的左侧黑色关闭按钮中心。实机仅在已确认本次领取后允许使用，不能借此确认其它弹窗。
CLOSE=vision.Label("关闭",706,989)
TOPICS=("estate_assist","estate_dispatch")


@dataclass(frozen=True)
class Income:
    """分别记录左侧收益及右侧协助的可领状态，不记录数额和倒计时。"""
    ready:bool
    assist:bool=False
    occupied:tuple[int,int]|None=None

    def signature(self):
        """同一按钮状态保持一致即可，金额、产量和倒计时可以随时间变化。"""
        return self.ready,self.assist,self.occupied

    def summary(self):
        """只陈述界面状态，不把预告数值当成已获得的收益。"""
        label=" · 协助可领取" if self.assist else ""
        if self.occupied:
            label+=" · "+slot_label(self.occupied)
        return "地产普通收益 · "+("当前可领取" if self.ready else "冷却中")+label


class EstateChoice(RuntimeError):
    """原始地产页含选择或交易字样。仅允许等待器区分固定任务说明，其他调用者仍按错误拦截。"""


class SlotDrift(RuntimeError):
    """协助人数行暂缺或相互矛盾。整帧不能用于操作，交给原观察时限重新读数。"""


def safe(page):
    """仅排除已确认区域的固定说明，任何购买弹窗或其他收费内容仍然阻止本次操作。"""
    # 普通标题允许容错，豁免右下购买率和里程碑说明仍要用原文原位，不凭近似标题过滤价格。
    title=page.exact(("城市地产",),TITLE) and page.exact(("计划阶段",),(886,115,1033,188))
    milestone=title and page.exact(("里程碑",),(62,244,176,292))
    if title or page.exact(("里程碑",),(62,244,176,292)) or page.exact(("可获得奖励",),(69,420,194,469)):
        # 交易字样在场景过渡时仍可见。过滤后 read 还会强制核对三个页眉，缺一项都不能进行操作。
        def static(t):
            """仅接受已知地标全名，不能用地标前缀排除其他交易或购买确认。"""
            # 左侧里程碑是任务描述，地点、人员和行序随解锁改变，不按具体名称写白名单。
            return ((milestone and 75<t.x<384 and 292<t.y<409 and t.text.startswith(("购买","指派")))
                    or (1590<t.x<1722 and 965<t.y<1014 and re.fullmatch(r"购买率:([0-9]{1,2}|100)%",t.text)))
        page=vision.Page(tuple(t for t in page.labels if not static(t)))
    page.safe()
    if page.blocking_notice() or page.has("确认","取消","是否","选择","点击空白","花费","投资","消耗","立即指派",
                "加速","选人","交易","付费","费用","价格","售价","扣除","派遣","指派","选取","充值",
                "断开连接","重试连接","已获得","确定","请选择","使用","重置","前往","领取全部"):
        raise EstateChoice("地产界面存在其他选择或交易，未操作")
    return page


def _assist(page,frame):
    """返回右侧可领、无提示或证据不一致。文本、蓝圆钮和红点必须在同一画面。"""
    notices=[t for t in page.labels if "协助完成" in t.text or "可领取奖励" in t.text]
    # 红点中心 (1868,136)，取中心周围 13 像素方框。覆盖不足 5% 当作噪点，5% 到 25% 停止。
    b,g,r=cv2.split(frame[130:143,1862:1875].astype(np.int16))
    red=((r>145)&(r-g>40)&(r-b>40)).mean()
    if not notices:
        return False if red<.05 else None
    if len(notices)!=1 or red<.25:
        return None
    note=notices[0]
    if (not re.fullmatch("协助完成[，,]可领取奖励",note.text) or note.confidence<.65
            or abs(note.x-1675)>45 or abs(note.y-170)>18):
        return None
    # 圆钮下方仅接收一处正整数计数，保留两位扩容空间。附近冒出标价或其他操作名时不能视作免费领取。
    extra=[t for t in page.labels if 1760<=t.x<=1900 and 120<=t.y<=227]
    if len(extra)>1 or any(abs(t.x-1839)>14 or abs(t.y-208)>11 or not re.fullmatch("[1-9][0-9]?",t.text)
                           for t in extra):
        raise RuntimeError("协助领取入口附近出现额外文字或金额，未操作")
    # 以蓝色内圈覆盖率容纳白色图标，比较外围四角，排除整片蓝色背景。
    b,g,r=cv2.split(frame[124:205,1799:1880].astype(np.int16))
    blue=(b>110)&(b-r>28)&(b-g>5)
    y,x=np.ogrid[-40:41,-40:41]
    radius=x*x+y*y
    if blue[radius<=29**2].mean()>.28 and blue[radius>=43**2].mean()<.2:
        return True
    # 丰草区夜间地图的协助钮随背景变暗，原亮蓝仅约 15%。补查深蓝内圈和独立金色房屋纹样。
    # 实测深蓝内圈约 36%，外角约 12%，金纹 446 像素。仍要求同帧红点、完整领取提示及无额外费用。
    deep=(b>90)&(b-r>28)&(b-g>5)
    gold=(r>160)&(g>133)&(r-b>20)&(radius<29**2)
    if (deep[radius<=29**2].mean()>.30 and deep[radius>=43**2].mean()<.2
            and 240<=gold.sum()<=720 and red>.50):
        return True
    return None


def slot_label(occupied):
    """显示用户所见的实际分数，不把单个数字、无提示或部分派出写成满员。"""
    used,total=occupied
    return f"协助位 {used}/{total}"+(" 暂无可用位置" if total==0 else " 已满" if used==total else " 未满，未追加派遣")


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
    full=[mark for mark in page.labels if abs(mark.x-1839)<=22 and abs(mark.y-208)<=14
          and ("/" in mark.text or "／" in mark.text)]
    if len(full)>1:
        raise SlotDrift("协助位读数重复，未继续操作")
    if full:
        value=parse(full[0].text)
        if not value:
            raise SlotDrift("协助位比例不完整，未继续操作")
        return value if full[0].confidence>=.65 else None
    # 1920×1080 实机整页漏掉 2/2，三个像素倍数下的窄框和宽框分别得到约 .72 和 .75。
    # 扩容后若第一组因位数增多而截断，只接收两种宽框一致的完整比例。没有斜线绝不自行补齐。
    boxes=((1819,197,1860,219),(1814,193,1864,225),(1805,194,1874,226),(1810,195,1870,222))
    tiles=[cv2.resize(frame[y:b,x:r],None,fx=3,fy=3,interpolation=cv2.INTER_CUBIC) for x,y,r,b in boxes]
    rows,_=vision.reader().text_recognizer(tiles)
    good=[value for text,score in rows if .65<=score<=1 and (value:=parse(text))]
    if len(set(good))>1:
        raise SlotDrift("局部协助位读数冲突，未继续操作")
    return good[0] if len(good)>=2 else None


def _gold(frame):
    """金色底条必须包住一整行深色字，背景全亮或冷却阶段都不能点击。"""
    b,g,r=cv2.split(frame[103:126,277:434].astype(np.int16))
    coverage=((r>=175)&(g>=142)&(r-b>36)).mean()
    return .49<coverage<.91 and (r<120).mean()>=.08


def _button(frame):
    """整页可能把左侧小图标带进文字。用两种紧框确认金色按钮完整原文，约几十毫秒。"""
    if not _gold(frame):
        return False
    rows,_=vision.reader().text_recognizer([frame[95:133,315:431],frame[100:129,318:426]])
    return len(rows)==2 and all(t.strip()=="当前可领取" and q>=.68 for t,q in rows)


def read(page,frame):
    """页面标题和计划阶段一同出现时才读左上角。重复按钮、别的入口与不明状态不做操作。"""
    if (not safe(page).only(("城市地产",),TITLE) or frame is None
            or not page.only(("计划阶段",),(886,115,1033,188))):
        return None
    if page.has("协助报告","一键协助","关闭"):
        return None
    assist=_assist(page,frame)
    if assist is None:
        return None
    try:
        occupied=None if assist else slots(page,frame)
    except SlotDrift:
        return None
    # 只排除已独立验证的右上提示，其他位置的重复领取目标仍须阻断。
    labels=[t for t in page.labels if "可领取" in t.text and not (assist and "协助完成" in t.text)]
    if len(labels)>1:
        return None
    if labels:
        badge=labels[0]
        if not (174<badge.x<426 and 85<badge.y<137):
            return None
        if "后可领取收益" in badge.text:
            return Income(False,assist,occupied) if not _gold(frame) else None
        if "当前可领取" not in badge.text:
            return None
        # 本轮只点一次，完整“当前可领取”已经命中固定位置时无需额外识别。
        return Income(True,assist,occupied)
    return Income(True,assist,occupied) if _button(frame) else None


@dataclass(frozen=True)
class Report:
    """仅保存本次报告中已辨认的奖励行，用于比对相邻帧。"""
    rows:tuple
    free:bool

    def signature(self):
        """金额允许因报告不同而变化，同一张报告的行和金额须保持稳定。"""
        return self.rows


def received(page,frame):
    """只核已经发出的协助领取。返回本次报告和独立的免费派遣判断，派遣资格不能替代领取回执。"""
    safe(page)
    heading=page.only(("协助报告",),(893,215,1020,265))
    if frame is None or not heading:
        return None
    close=page.only(("关闭",),(661,968,751,1011))
    # 同一实测区域只有一项且文字准确时，可以把它从左侧奖励行中排除。
    # 弱读只证明这是右侧标签，绝不据此授权派遣。重复或框外同名仍交由下方拒绝。
    labels=[t for t in page.labels if t.text=="一键协助" and 1160<=t.x<=1275 and 968<=t.y<=1011]
    option=labels[0] if len(labels)==1 else None
    send=option if option and option.confidence>=.65 else None
    # 右侧是另一个尚未授权的动作。缺字只能撤下派遣资格，不能掩盖已到的奖励。
    if not close or page.blocking_notice():
        return None
    # 已观察到奖励列在 x=664，前两行中心 y=402、564。允许行数和金额变化，不放行其他数字。
    rewards={}
    counts={}
    places=set()
    for mark in page.labels:
        if mark in (close,option,heading):
            continue
        # 右上角帧率可分成两段，客户端会把小字号 F 误作 r。只排除最上方的纯帧率区域。
        if (1850<=mark.x<1920 and 12<=mark.y<=38 and
                re.fullmatch(r"(?:[0-9]{1,3}(?:[fr]ps)?|[fr]ps)",mark.text,re.I)):
            continue
        # 实机列出「仲夏夜宴会厅」「滨河公园」等地点，地标轮廓可能读成前导 M。
        # 每行只允许一个紧靠建筑图标的纯中文地名，数字、额外选项和上面的费用检查均不放行。
        place=round((mark.y-309)/162)
        if (0<=place<=3 and abs(mark.y-309-162*place)<=14 and 555<=mark.x<=741
                and re.fullmatch(r"M?[\u4e00-\u9fff]{2,12}",mark.text) and place not in places
                and not any(word in mark.text for word in ("获得","协助","领取","付款","派出","需要","奖励","购买","兑换"))):
            cy=309+162*place
            glyph=frame[cy-19:cy+18,514:555]
            if 220<=(glyph.min(2)>155).sum()<=640:
                places.add(place)
                continue
        row=round((mark.y-402)/162)
        # 双奖励报告在金额左侧还可能有一项整数数量。限同一奖励行、建筑图标列和唯一正数，
        # 位于派遣按钮、标题或其它栏的数字一律不能借用。下面还会逐行检查右侧实读金额。
        if (0<=row<=3 and abs(mark.y-402-162*row)<=24 and 504<=mark.x<=590
                and re.fullmatch(r"[1-9][0-9]?",mark.text) and mark.confidence>=.70 and row not in counts):
            counts[row]=mark.text
            continue
        if (not 0<=row<=3 or row in rewards or abs(mark.x-664)>45 or abs(mark.y-402-162*row)>24
                or not re.fullmatch(r"[1-9][0-9]{0,7}",mark.text)):
            # 多一个数字、图标误识别或其它文字时作废本帧，由原限时循环再读，不允许输入。
            return None
        if mark.confidence<.65:
            # 地产收益图标会压住数字左上角。只补读同一行的原数字，冲突不接受。
            cy=402+162*row
            value,score=vision.words_at(frame,(623,cy-17,699,cy+21))[0]
            if value!=mark.text or score<.70:
                return None
        rewards[row]=mark.text
    if (not rewards or sorted(rewards)!=list(range(len(rewards))) or not places<=rewards.keys()
            or not counts.keys()<=rewards.keys()):
        return None
    rows=tuple((counts.get(i),rewards[i]) for i in range(len(rewards)))
    if frame[964:1010,581:831].mean(axis=(0,1)).max()>38:
        return None
    return Report(rows,bool(send and _free_dispatch(frame)))


def _free_dispatch(frame):
    """单独检查右侧派遣按钮与两侧图标。证据不足返回假，不撤销已核实的左侧报告。"""
    # 实测两个按钮的 BGR 均值分别为 (10,10,10)、(163,202,217)。亮度不符或按钮边缘
    # 出现图标、货币、数字时，即使文字识别漏掉这些内容也不点击。
    right=frame[964:1010,1090:1340]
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
    item=report(page,frame) if ctx.phase=="estate_dispatch" else received(page,frame)
    return bool(item and ctx.phase in ("estate_dispatch","assist_close")
                and vars(ctx).get("_assist_rows")==item.rows)


def _click(ctx,view,label,reader,topic):
    """第三帧复核后持久登记指定动作，确认待核对记录可读才输入，返回本次凭据。"""
    ctx.phase=topic
    ledger=vars(ctx).get("ledger")
    if ledger is None:
        raise RuntimeError("缺少地产协助核对账本，未点击")
    ledger.require_clear(TOPICS)
    city.verify(ctx,view,label,reader)
    token=receipts.begin(ctx,topic)
    if token is None or token not in ledger.pending():
        raise RuntimeError("地产协助记录未能回读，未点击")
    ctx.claim_attempted=True
    ctx.check()
    ctx.click(label.x,label.y)
    return token


def _assist_once(ctx,view):
    """领取只核本次报告，派遣另核两张连续新帧。返回当前主页及是否确认派出，任何已发动作都不补点。"""
    token=_click(ctx,view,ASSIST,read,"estate_assist")
    # 标题中心与 report 的复核范围相同，左右各留出边距以容纳整行。
    dialog=city.stable(ctx,received,"协助报告",heading=("协助报告",(874,211,1043,269)))
    ctx.check()
    receipts.finish(ctx,token)
    ctx._assist_rows=dialog.info.rows
    try:
        ctx.phase="estate_dispatch"
        epoch=ctx.focus_epoch
        consecutive=0
        current=None
        # 首张沿用刚确认的报告，再取最多五张。右侧按钮扫光反复干扰时，只接受原报告左侧关闭。
        for image in vision.pairs(ctx,initial=dialog.frame):
            current=None
            if (image is None or ctx.focus_epoch!=epoch or image is not ctx._frame
                    or ctx.frame_epoch!=epoch or ctx.focus_pending.is_set()):
                epoch=ctx.focus_epoch
                consecutive=0
                continue
            page=vision.recognized(image)
            item=received(page,image)
            if not item:
                consecutive=0
                continue
            if item.rows!=ctx._assist_rows:
                raise RuntimeError("协助报告奖励行变化，未派遣或关闭")
            current=city.View(page,image,item)
            consecutive=consecutive+1 if item.free else 0
            if consecutive>=2:
                return _dispatch(ctx,current),True
        if current is None or ctx.focus_epoch!=epoch or current.frame is not ctx._frame:
            # 只有原报告的奖励行连续一致才允许关闭。此处不能恢复派遣，也不重领。
            current=city.stable(ctx,received,"原协助报告",heading=("协助报告",(874,211,1043,269)),
                                accept=lambda item:item.rows==ctx._assist_rows)
        ctx.phase="assist_close"
        city.verify(ctx,current,CLOSE,received)
        ctx.click(CLOSE.x,CLOSE.y)
        home=city.stable(ctx,_observe(ctx),"关闭协助报告后的地产主页",heading=("城市地产",TITLE))
        return home,False
    finally:
        ctx._assist_rows=None


def _dispatch(ctx,dialog):
    """仅从已核对的免费协助报告重派一次。传入同一帧的报告，返回重新派出后的地产主页。"""
    token=_click(ctx,dialog,DISPATCH,report,"estate_dispatch")
    return confirm_dispatch(ctx,token)


def confirm_dispatch(ctx,token):
    """仅验收本次免费协助的席位。报告落下时可能先透出地产的购买任务，等页眉完整后再判定。"""
    if token.name!="estate_dispatch" or token not in ctx.ledger.pending():
        raise RuntimeError("没有对应的一键协助记录，未继续")
    def returned(page,frame):
        """不向过渡页面输入。先要求地产三个锚点，出现其他确认或登录提示仍停止。"""
        page.check_update()
        if page.dialog() or page.blocking_notice() or page.at_start():
            raise RuntimeError("协助结束时出现其他提示，未再派遣")
        if (not page.only(("城市地产",),TITLE) or not page.only(("计划阶段",),(886,115,1033,188))
                or not page.only(("里程碑",),(62,244,176,292))):
            return None
        return read(page,frame)
    # 红点消失只证明离开了报告。必须等右上角出现两帧相同的非零席位，不能把过渡时的 0/N 当作派出。
    home=city.stable(ctx,returned,"协助已派出的席位数",stable_slots=True,heading=("城市地产",TITLE),
                     accept=lambda info:not info.assist and info.occupied and info.occupied[0]>0)
    ctx.check()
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
            (75<t.x<384 and 292<t.y<409 and len(t.text)>=5)
            or (1590<t.x<1722 and 965<t.y<1014 and "购买率" in t.text)
            for t in notes):
        return False
    # 再交给原来的全局风险检查，其他告警和账号验证不能因同帧出现地产说明而被掩盖。
    # 只移除这两个误读词，保留所在行其余内容以检查行程不足等独立提示，绝不回传这张页面。
    from dataclasses import replace
    rest=tuple(replace(t,text=t.text.replace("购买","").replace("指派","")) if t in notes else t
               for t in page.labels)
    vision.Page(rest).safe()
    return True


def _observe(ctx):
    """给地产等待过程返回只读判定器。单帧里程碑缺字只作废该帧，绝不把未通过安全检查的页面交给输入层。"""
    def observe(page,frame):
        """读取城市地产当前帧。标题、里程碑和购买率在转场中异步出现，必须等到新的完整页面。"""
        try:
            return read(page,frame)
        except vision.ManualNotice:
            # 版本、验证和登录提示保留在原处，不重试也不自动关闭。
            raise
        except (vision.ResourcePrompt,EstateChoice):
            # 实机中“购买福荣区3号至福荣区9号”和“购买率”是常驻说明，原页仍可能弹出真实交易。
            # 只在地产主页且疑义来自固定说明栏时等新帧。居中按钮、其他位置的交易和登录提示一律不放行。
            ctx.check()
            if not _moving_text(page):
                raise
            from devtools import feedback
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
    # 左边的一次性标记不能跳过右边后续完成的协助。已在地产页面且无事可做时保持原页。
    sent=ctx.estate_sent.is_set() if not preview else False
    observe=_observe(ctx)
    def open_estate():
        """只重做领取前的入口识别，返回已确认的地产画面以及是否在本页直接接手。"""
        initial=city.enter(ctx,"estate")
        return city.stable(ctx,observe,"城市地产",initial=initial,heading=("城市地产",TITLE)),initial is not None
    view,already_open=menu_recovery.route(ctx,open_estate)
    if preview:
        return view.info.summary()+"，未收取"
    if sent:
        result="本次启动已经点击过普通收益，已跳过"
        if already_open and not view.info.assist and vars(ctx).get("task_id","estate")=="estate":
            return result+(" · "+slot_label(view.info.occupied) if view.info.occupied else "")
    elif view.info.ready:
        city.verify(ctx,view,CLAIM,read)
        ctx.phase="estate_claim"
        ctx.check()
        # 各任务持有同一桌面互斥锁。点击前即记作已尝试，防止结果提示延迟时重复发送。
        ctx.estate_sent.set()
        ctx.claim_attempted=True
        ctx.click(CLAIM.x,CLAIM.y)
        # 仅重新读取，已有的 estate_sent 标志保留。需两次同一冷却结论才计入本号周常。
        view=city.stable(ctx,observe,"地产领取状态",heading=("城市地产",TITLE),accept=lambda info:not info.ready)
        # 只有本次真的按过且进入冷却才计入本机周常，不把已冷却的跳过算成领取。
        session=vars(ctx).get("energy_session")
        if session is not None:
            session.property_received(ctx)
        result="已点击一次，普通收益进入冷却"
    else:
        result="普通收益正在冷却，已跳过"
    if view.info.assist:
        view,dispatched=_assist_once(ctx,view)
        if dispatched:
            # 只按实际分母判断满员。部分派出也不再补点或自动选人。
            label=slot_label(view.info.occupied)
            result+=" · 已点一键协助，"+label
            ctx.log("地产协助 · "+label)
        else:
            result="跳过一键协助 · 已核实领取并关闭报告，免费派遣未确认 · "+result
    elif view.info.occupied:
        result+=" · "+slot_label(view.info.occupied)
    city.verify(ctx,view,view.page.only(("城市地产",),TITLE),read)
    ctx.check()
    ctx.phase="estate_back"
    ctx.key("esc",.065)
    city.home(ctx,via_hub=True)
    return result
