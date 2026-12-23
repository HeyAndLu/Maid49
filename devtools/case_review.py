"""重案回顾。两张周本竖卡只共用历练列表，选阶、周次数和单次领奖单独核对。"""
from dataclasses import dataclass
import re
import time

import cv2
import numpy as np

import vision
from devtools import combat,duel,material_cards as cards,materials,panels,tiers,menu_recovery
from devtools.feedback import reward as record_reward


# 1080p 国服周本选阶页实测，左侧比普通历练多出 30 像素的本周次数，右侧消耗固定 60。
NAMES=cards.CASES
# 关卡和首领一一对应。灰姑娘为本机实战观测，生与死来自二阶敌人资料，仍须双位置同名才开战。
BOSSES={"告别与焚毁":"灰姑娘","永恒与瞬息":"生与死"}
FINISHED="周本历练完成，仍在场内"
PRICE=60
LIMIT=3
_COUNT=(28,94,276,139)
_COUNT_CHECK=(28,96,277,134)
_PRICE=(1704,918,1738,949)
# 精确裁去返回箭头和右栏装饰，否则「焚」会被识别为「樊」。不对相似字做宽松替换。
_LABELS=((110,48,235,84),(1447,105,1661,140),(1611,969,1729,1011))
_SECOND=((102,43,256,92),(1443,98,1667,149),(1616,973,1724,1007))


@dataclass(frozen=True)
class Entry:
    """同帧核实的周本关卡、阶数、本周剩余次数和可用精力。"""
    name:str
    tier:int
    remaining:int
    energy:int

    def describe(self):
        """向玩家显示当前同名、同阶页面上的预算，不用历史数字决定是否开战。"""
        return (f"{self.name} · {tiers.title(self.tier)} · 本周可收取 {self.remaining}/{LIMIT} 次"
                f" · 精力 {self.energy}/240 · 单次 {PRICE} 点")


def _remaining(value):
    """从完整次数栏解析剩余次数，缺标题、缺分母、超过三次或低置信一律返回空值。"""
    word,score=value
    match=re.fullmatch(r"本周可收取奖励次数[:：]([0-3])/3",word)
    return int(match[1]) if match and score>=.76 else None


def entry_page(frame,name):
    """只在已指定周本时读取两栏关名、进入和周次。返回同一帧的实测标签或空值。"""
    if name not in NAMES or frame is None:
        return None
    # 逐个取景框检查，不从两个不匹配的页面拼接证据，普通历练看不到这个标题。
    for boxes in (_LABELS,_SECOND):
        page=vision.fixed_page(frame,(*boxes,_COUNT)).safe()
        if not page.only((name,),(80,20,231,92)) or not page.only(("进入历练",),(1490,956,1810,1025)):
            continue
        if (any(_remaining((label.text,label.confidence)) is not None for label in page.labels)
                and any(tiers._matches((row.text,row.confidence),name,idx)
                        for row in page.labels if 1430<=row.x<=1695 and 96<=row.y<=155 for idx in range(1,7))):
            return page
    return None


def inspect(frame,name,*,tier=None):
    """读取当帧选阶、多框精力、单价与周次。任何明确读数不一致都不给出可消费的报价。"""
    from devtools import energy
    page=entry_page(frame,name)
    state=tiers.inspect(frame,page,name)
    if not state or tier is not None and tier!=state.selected:
        return None
    counts=[_remaining((item.text,item.confidence)) for item in page.labels if 90<=item.y<=141 and item.x<305]
    other,price,*amounts=vision.words_at(frame,_COUNT_CHECK,_PRICE,*energy.ENTRY_BALANCE)
    balance=energy.entry_balance(amounts)
    if (len(counts)!=1 or counts[0] is None or counts[0]!=_remaining(other)
            or price[0]!=str(PRICE) or price[1]<.60 or balance is None):
        return None
    return Entry(name,state.selected,counts[0],balance)


def wait_entry(ctx,name):
    """前往周本后只等同名选阶页。周本省去普通材料的地图、移动和沙漏步骤。"""
    until=time.monotonic()+24
    for _ in range(240):
        ctx.check()
        if time.monotonic()>=until:
            break
        frame=duel.sample(ctx)
        if frame is not None and (page:=entry_page(frame,name)):
            return page,frame
        ctx.wait(.10)
    raise menu_recovery.Unreadable("未核实"+name+"的选阶和周次，未进入历练")


def select(ctx,name,tier,*,preview):
    """只允许重新定位同名周本的选阶页。进入、开战、领取和周次扣减不在可重试的片段内。"""
    return menu_recovery.route(ctx,lambda:_select(ctx,name,tier,preview=preview),stage=name)


def _select(ctx,name,tier,*,preview):
    """从空闲城市、主菜单、历练列表或同名选阶开始。选好后返回本帧报价，不点击进入。"""
    if name not in NAMES:
        raise ValueError("请选择重案回顾中的一个周本")
    tiers.validate(tier)
    ctx.phase="material_list"
    # 从备战返回时标题会先于页面动画出现。先核对这一张已知布局，避免全屏描述混入副本名。
    frame=duel.sample(ctx)
    page=entry_page(frame,name)
    if not page:
        page,frame=panels.start(ctx)
    if page.has("进入历练"):
        if any(t.text in NAMES and t.text!=name and 80<=t.x<=231 and 20<=t.y<=92 for t in page.labels):
            raise RuntimeError("当前选阶页与本次周本不符，未切换")
        page=entry_page(frame,name)
        if not page:
            page,frame=wait_entry(ctx,name)
        if not preview and not combat.confirmed(ctx):
            from devtools import lineup
            page,frame=lineup.leave_preview(ctx,name,page,frame)
    if not page.has("进入历练"):
        materials._list(ctx,name,page,frame,preview)
        page,frame=wait_entry(ctx,name)
    ctx.phase="material_enter"
    page,frame,chosen=tiers.select(ctx,name,tier,page,frame)
    # 选阶动画可能先显示标题，随后才显示次数和精力。只补读同一关同一档，绝不重新选阶或入场。
    for image in vision.samples(ctx,initial=frame):
        if image is None:
            continue
        result=inspect(image,name,tier=chosen)
        if result:
            current=entry_page(image,name)
            if current:
                ctx.log(result.describe())
                return result,current,image
    raise RuntimeError("多次核对后仍未读清周本次数、单价或精力，未开始挑战")


def practice_target(ctx):
    """无奖励战斗只接手已在场的指定首领。没有选阶、开战、付费或事后领用的权限。"""
    data=vars(ctx)
    name=data.get("practice_stage")
    if (data.get("task_id")!="case_practice" or name not in NAMES or ctx.paid or ctx.claim_attempted
            or any(data.get(k) is not None for k in ("case_entry","case_order","last_dungeon",
                   "_dungeon_entry","_reward_quote","_payment","_reward_delivery","_monthly"))
            or data.get("_sent") or data.get("_reward_opened")):
        return None
    return name


def in_battle(frame,name):
    """已由本局选阶绑定名称后，核实限时目标和对应首领，拒绝串关和无倒计时的过场。"""
    target=BOSSES.get(name)
    if frame is None or not target:
        return False
    clock,objective,boss=duel.read(frame,(duel.CLOCK,(74,252,223,288),duel.BOSS))
    # 时间按分、秒、百分秒的游戏格式，最多九分五十九秒。
    if not re.fullmatch(r"0[0-9]:[0-5][0-9][.．:][0-9]{2}",clock) or not any(ch in "123456789" for ch in clock):
        return False
    # 周本目标为「击败」和带引号的首领名。上下两处必须指向同一首领。
    return boss.strip('“”"')==target and objective.startswith("击败") and target in objective


def completed(frame):
    """判断左侧历练完成标题。只认同一帧两个局部框的完整文字，不以战斗目标消失代替胜利。"""
    if frame is None:
        return False
    # 永恒与瞬息一阶的火光经过左栏，原两框偶尔只读出三个字。固定文字向内和向外各补一框。
    # 两个补框在场内实测置信度 0.79。常规一对成功就不再读，失败也须另一整对一致才通过。
    for pair in (((73,252,170,291),(76,256,166,285)),((77,253,168,289),(70,249,175,293))):
        a,b=vision.words_at(frame,*pair)
        if a[0]==b[0]=="历练完成" and min(a[1],b[1])>=.65:
            return True
    return False


def practice_exit_ready(ctx,frame):
    """无奖励周本胜场只可按 Esc 查看离场询问。正式掉落、未完成战斗及已有弹窗均不适用。"""
    if (not practice_target(ctx) or frame is None or not completed(frame)
            or vars(ctx).get("_practice_exit_sent") or possible_prompt(frame) or prompt(frame)
            or not vision.clear_frame(frame)):
        return False
    # 国服 1080p 胜场左上退出图标下方的 Esc 键帽。两次不同裁切都要读全。
    keys=vision.words_at(frame,(48,80,97,107),(51,81,91,103))
    if len(keys)!=2 or not all(text=="Esc" and conf>=.65 for text,conf in keys):
        return False
    overlay=vision.sections(frame,((692,368,1278,708),(985,482,1435,658))).safe()
    return not overlay.has("确认","是否","奖励","消耗","退出","暂停","取消","战斗","复苏")


def light(frame):
    """在周本完成画面查找白蓝色横环。返回唯一目标的中心和宽度，遮挡或歧义时继续观察。"""
    if frame is None:
        return None
    # 国服 1080p 实机，远景横环宽约 150，中央落点随俯仰在 360 到 495 之间。
    # 先分出悬空白蓝区域。第三场镜头偏高，光环下半截超出旧的 507 行，需要留出两翼与光晕。
    top,left=115,35
    view=frame[top:674,left:1885].astype(np.int16)
    blue,green,red=cv2.split(view)
    mask=((blue>199)&(green>185)&(red>170)&(blue>red+5)).astype(np.uint8)
    # 本机战后主角在左侧，帽檐中心 642～666，白发、手套与披肩会连成 500 像素的假目标。
    # 在连通域计算前排除人体，横环藏在角色后面时，优先向左转镜让它从右方露出。
    mask[303-top:,454-left:787-left]=0
    shapes=cv2.connectedComponentsWithStats(cv2.dilate(mask,np.ones((11,19),np.uint8)))[2][1:]
    found=[]
    for x,y,w,h,_ in shapes:
        if not (80<=w<=950 and h>=28 and w>=h*.78):
            continue
        ys,xs=np.nonzero(mask[y:y+h,x:x+w])
        if len(xs)<425:
            continue
        cx,cy=x+int(np.median(xs)),y+int(np.median(ys))
        px,py=int(cx)+left,int(cy)+top
        # 远处的观众席和拱窗会发蓝光，过高的小亮块不应带路。远端贴边时继续转到能看全再判断。
        if (py<245 and w<515) or py>608 or px<155 or px>1795:
            continue
        if px<800 and py>=310 and x+w>=448-left:
            continue
        # 先核对横环交叉点的亮芯。下面的镜面、上面的天窗都不能只凭一片亮色入选。
        central=green[max(0,cy-16):cy+17,max(0,cx-28):cx+29]
        if (central>215).sum()<40:
            continue
        if py>455:
            # 在原搜索带以外加查横向两翼、亮芯及完整下缘。实测第三场远景中心 (901,495)，
            # 光翼从中心向左右延伸约 70 像素。排除水面一字形反光和只有单边的衣袖。
            span=max(13,int(w)//7)
            if (px<796 or y+h>=view.shape[0]-1 or w<h*1.10 or (central>229).sum()<10
                    or (xs+int(x)<cx-span).sum()<30 or (xs+int(x)>cx+span).sum()<30):
                continue
        found.append((px,py,int(w)))
    # 只排除同一光环正下方、宽度不足六成的窄倒影。其余多候选交给转镜继续区分。
    found.sort(key=lambda item:item[1])
    if len(found)>1:
        x,y,w=found[0]
        if all(abs(a-x)<w*.20 and b>max(450,y+65) and c<w*.60 for a,b,c in found[1:]):
            return found[0]
    return found[0] if len(found)==1 else None


def prompt(frame):
    """只在周本历练完成后查右侧交互文字，防止把拾取、离开或人物对话当作领奖。"""
    # 与普通本共用实机核过的窄框组合。这里仅识别文字，后续仍复核完成标志、唯一交互和同一账号。
    from devtools import beacon
    return bool(beacon.reward_text(frame,.60))


def possible_prompt(frame):
    """检查是否应先等交互文字稳定。只作短步与转镜的阻止信号，不作为按 F 的依据。"""
    from devtools import beacon
    # 永恒与瞬息楼梯和火花实机会同时命中键帽和 87～98 个亮点。二者只能触发局部补读。
    if not beacon._key_visible(frame) or (frame[546:584,1051:1153].min(2)>160).sum()<42:
        return False
    rows=vision.words_at(frame,(1051,546,1153,584),(1049,543,1158,587))
    return any(q>=.45 and any(word in text for word in ("领取","奖励","离开","退出","确认")) for text,q in rows)


def _on_field(ctx,frame):
    """验证控制器和当前胜场。只允许同号、原场、还没有打开报价的战后定位。"""
    entry=vars(ctx).get("case_entry")
    if (frame is None or not isinstance(entry,Entry) or ctx.task_id!="case_run" or not ctx.paid
            or not vars(ctx).get("case_started") or vars(ctx).get("last_dungeon")!=(entry.name,entry.tier)
            or ctx.claim_attempted or vars(ctx).get("_payment") or vars(ctx).get("_reward_opened")
            or not ctx.energy_session.key or ctx.energy_session.key!=ctx.ledger.owner):
        return False
    return completed(frame)


def can_scan(ctx,frame):
    """复读原场和交互条。有交互提示、报价或遮挡时不转动。"""
    return _on_field(ctx,frame) and not prompt(frame) and not possible_prompt(frame)


def close_view(ctx,frame):
    """确认仍在光环近处。交互栏已经出现，或角色处于近距亮芯附近时，才有可回退的参照。"""
    if not _on_field(ctx,frame):
        return False
    if prompt(frame):
        return interaction(frame)
    target=light(frame)
    return bool(target and abs(target[0]-925)<=185 and target[2]>=210 and not possible_prompt(frame))


def widen_view(ctx):
    """从已验证近景后退一个短步，让被人物和光效遮挡的奖励重新露出。返回这一步是否已执行。"""
    from devtools import screen_guard
    if ctx.phase!="case_seek":
        return False
    frame=duel.sample(ctx)
    if frame is None or not close_view(ctx,frame):
        return False
    # 只持有这一帧的后退许可。寻路看护在发送前独立复核，绝无开面板或点击权限。
    ctx._case_back=frame
    try:
        ctx.key("backward",.62)
        record_reward(ctx,"rw_back")
    except screen_guard.SeekChanged:
        record_reward(ctx,"rw_move_retry")
        return False
    finally:
        ctx._case_back=None
    ctx.wait(.25)
    return True


def carpet_axis(frame):
    """从永恒与瞬息场地的酒红地毯估计远端中线横坐标。仅提供转镜方向，绝不据此行走或领奖。"""
    # 在末场同一机位下，地毯由第 660 行的 288 像素渐宽到第 900 行的 816 像素。
    # 每条带只取九行，忽略镶边的细缝、角色的红色服装、火光与极暗像素。坐标均为 1080p 客户区。
    bands=[]
    for y in (660,715,800,900):
        b,g,r=cv2.split(frame[y:y+9,30:1890].astype(np.int16))
        floor=((r-g>=10)&(r-b>=-6)&(r>21)&(g<62)&(b<110)).mean(0)>.55
        row=cv2.morphologyEx(floor.reshape(1,-1).astype(np.uint8),cv2.MORPH_CLOSE,np.ones((1,12),np.uint8))
        runs=cv2.connectedComponentsWithStats(row)[2][1:]
        strips=sorted(((int(w),int(x)+30+int(w)//2) for x,_,w,_,_ in runs if 118<=w<=1550),reverse=True)
        # 有两块同宽的色带时，宁可放弃这一行，也不把另一面墙当成红毯。
        if strips and (len(strips)==1 or strips[1][0]<strips[0][0]*.56):
            width,middle=strips[0]
            bands.append((y,width,middle))
    if len(bands)<3:
        return None
    y0,w0,x0=bands[0]
    y1,w1,x1=bands[-1]
    if w1<1.22*w0 or any(n[1]<p[1]*.76 or abs(n[2]-p[2])>230 for p,n in zip(bands,bands[1:])):
        return None
    # 直地毯的中线在不同距离近似共线。外推到楼梯底部上方，仅用于选择找回方向。
    slope=(x1-x0)/(y1-y0)
    if abs(slope)>1.6 or any(abs(x-(x0+slope*(y-y0)))>96 for y,_,x in bands):
        return None
    aim=round(x0+slope*(570-y0))
    return aim if 125<=aim<=1795 else None


def _near(a,b):
    """比较两帧的目标位置和宽度。接受光环呼吸与轻微浮动，排除换到了另一处反光。"""
    return bool(a and b and abs(a[0]-b[0])<=40 and abs(a[1]-b[1])<=38
                and min(a[2],b[2])>=max(a[2],b[2])*.55)


@dataclass
class Route:
    """一场胜利的寻路进度。输入为创建时的控制器，单场内共享原点、搜索方向和实际靠近次数。"""
    ctx:object

    def __post_init__(self):
        """记录焦点和本场时限。首次靠近、短暂丢标与改向不创建新的任务。"""
        self.epoch=self.ctx.focus_epoch
        self.waited=self.ctx.focus_waited
        self.deadline=time.monotonic()+230
        self.scans=self.steps=self.turns=self.missing=self.lane_turns=0
        self.last=None
        self.lane=None
        self.adjust=-1
        self.stalled=0
        self.best=0
        self.last_log=0.
        self.ctx.phase="case_seek"
        record_reward(self.ctx,"rw_ring_wait")

    def check(self):
        """逐帧检查急停。切回原窗口时废弃朝向，重新核号，只允许继续已经结束的这一场。"""
        ctx=self.ctx
        ctx.check()
        if self.epoch!=ctx.focus_epoch:
            record_reward(ctx,"rw_focus")
            self.deadline+=max(0.,ctx.focus_waited-self.waited)
            self.waited=ctx.focus_waited
            self.epoch=ctx.focus_epoch
            self.last=self.lane=None
            self.missing=self.lane_turns=0
            self.adjust=-1
            if ctx.energy_session.verify_account(ctx)!=ctx.ledger.owner:
                raise RuntimeError("周本寻路恢复后账号不一致，未继续")
        # 本场含重找最多 230 秒。正常对准后只需几步。上限只防画面永久失效，不因一两帧失误结束。
        if time.monotonic()>=self.deadline:
            record_reward(ctx,"rw_time_limit")
            raise RuntimeError("本场光环仍被遮挡，保留战后现场和未使用的周次")

    def search(self,frame):
        """只从仍在场内的最新完成帧搜索。红毯仅校正方向，找不到时扫过两侧，光环一出现就收回余量。"""
        from devtools import screen_guard
        ctx=self.ctx
        self.missing+=1
        lane=carpet_axis(frame) if ctx.case_entry.name=="永恒与瞬息" else None
        previous,self.lane=self.lane,lane
        if self.missing<2 or not can_scan(ctx,frame):
            record_reward(ctx,"rw_ring_wait")
            ctx.wait(.08)
            return
        # 红毯需要前后两次同向收窄才有意义。地毯两端可能相似，同一轮只引导两次，防止反复掉头。
        guided=(lane is not None and previous is not None and abs(lane-previous)<=72
                and abs(lane-920)>105 and self.lane_turns<2)
        if guided:
            self.lane_turns+=1
            delta=max(-2600,min(2600,round((lane-920)*5.6)))
            ctx.log(f"周本 · 沿红毯找回方向，远端中线 {lane}")
        elif self.last and self.missing<=3:
            # 刚离开视野先短转，若落在帽檐后面就向左转让目标露到人物右边。
            delta=780*self.adjust
        else:
            # 背向奖励点时扩大到两倍。朝左找时先扫过被角色挡住的部位，完整一圈后换侧并错开半个步幅。
            section=self.scans%32
            delta=(-1 if section<16 else 1)*(1550 if section in (15,31) else 3000)
        self.scans+=1
        if self.scans==1 or self.scans%8==0:
            ctx.log(f"周本 · 原地搜索光环，第 {self.scans} 次转镜")
        ctx._case_camera=frame
        try:
            record_reward(ctx,"rw_turn")
            ctx.turn(delta)
            record_reward(ctx,"rw_turned")
        except screen_guard.SeekChanged:
            # 看护每六段重读。新光环或领取文字出现时放弃本次余量，不在旧方向上再追加一次移动。
            record_reward(ctx,"rw_recheck")
        finally:
            ctx._case_camera=None
        ctx.wait(.12)

    def align(self):
        """寻找并对准同一光环。返回连续两帧确认的目标，已出现唯一交互时返回空值。只转镜不行走。"""
        from devtools import screen_guard
        ctx=self.ctx
        previous=None
        observed_epoch=self.epoch
        while True:
            self.check()
            if self.epoch!=observed_epoch:
                previous=None
                observed_epoch=self.epoch
            frame=duel.sample(ctx)
            if self.epoch!=ctx.focus_epoch or self.epoch!=ctx.frame_epoch or not completed(frame):
                previous=self.lane=None
                record_reward(ctx,"rw_scene")
                ctx.wait(.09)
                continue
            if prompt(frame):
                previous=None
                if interaction(frame):
                    record_reward(ctx,"rw_prompt")
                    return None
                record_reward(ctx,"rw_prompt_wait")
                ctx.wait(.08)
                continue
            if possible_prompt(frame):
                previous=None
                record_reward(ctx,"rw_prompt_wait")
                ctx.wait(.09)
                continue
            target=light(frame)
            if not target:
                previous=None
                self.search(frame)
                continue
            if not _near(previous,target):
                if previous is not None:
                    record_reward(ctx,"rw_moving")
                previous=target
                ctx.wait(.06)
                continue
            previous=self.lane=None
            self.last=target
            self.missing=0
            # 只记录两帧确认的光圈。首帧、红毯和候选提示均不算已定位。
            record_reward(ctx,"rw_ring")
            x,y,width=target
            # 前两场在 x=895～995 连续接近。远处先收至中间一带，近处留出角色偏左和光环旋转的余量。
            dx=x-925
            if abs(dx)<=(90 if width<320 else 118):
                return target
            self.adjust=-1 if dx<0 else 1
            # 实机水平 950 计数约移动 124 像素。靠近中线时保留约三成余量，防止左右来回转。
            delta=max(-1600,min(1600,round(dx*5.4)))
            self.turns+=1
            if self.turns<=3 or time.monotonic()-self.last_log>6:
                ctx.log(f"周本 · 光环 {x},{y}，宽 {width}，转向 {delta}")
                self.last_log=time.monotonic()
            try:
                record_reward(ctx,"rw_turn")
                ctx.turn(delta)
                record_reward(ctx,"rw_turned")
            except screen_guard.SeekChanged:
                record_reward(ctx,"rw_recheck")
            ctx.wait(.13)

    def approach(self):
        """按每次新对准的宽度控制脚步。每步后复读，提示出现立即松键，返回本场交互画面。"""
        from devtools import beacon,screen_guard
        ctx=self.ctx
        while True:
            target=self.align()
            if target is None:
                ctx.log(f"已到奖励点 · 转镜 {self.scans+self.turns} 次，靠近 {self.steps} 步，周本未领取")
                return ctx._frame
            x,y,width=target
            # 固定光环越近越宽。亮度起伏会引起个位数像素误差，累计增长超过 6% 才视为有进展。
            if width>self.best*1.06:
                self.best=width
                self.stalled=0
            else:
                self.stalled+=1
            if self.stalled>=5:
                # 连续五步没有变近时，先让移动动画结束，换一侧看亮芯和地标，不重复向墙行走。
                record_reward(ctx,"rw_stalled")
                ctx.log("周本 · 光环未变近，松键换角度重新定位")
                self.stalled=0
                self.lane_turns=0
                self.best=0
                # 远处从侧面重新取景。近处先退一个短步再认。流程看见唯一交互会在上面直接返回。
                if width>=210 and widen_view(ctx):
                    continue
                try:
                    record_reward(ctx,"rw_turn")
                    ctx.turn(-1300 if self.adjust<0 else 1300)
                    record_reward(ctx,"rw_turned")
                except screen_guard.SeekChanged:
                    record_reward(ctx,"rw_recheck")
                self.adjust=-self.adjust
                ctx.wait(.30)
                continue
            # 保留每 28 毫秒提前松键，最后几步按 540、340 和 170 毫秒缩短，避免穿过触发区。
            length=.54 if width<210 else .34 if width<340 else .17
            try:
                record_reward(ctx,"rw_move")
                beacon.advance(ctx,"forward",length)
            except screen_guard.SeekChanged:
                record_reward(ctx,"rw_move_retry")
                ctx.wait(.08)
                continue
            self.steps+=1
            record_reward(ctx,"rw_moved")
            ctx.log(f"周本 · 靠近 {self.steps} 步，光环 {x},{y}，宽 {width}")
            ctx.wait(.19)


def seek(ctx):
    """从本次确认的胜利现场寻路，返回唯一交互帧。不得在寻找阶段按 F、领取或重进战斗。"""
    return Route(ctx).approach()


def interaction(frame):
    """从当前帧核对胜利提示和整个交互栏。只有唯一的领奖文字允许按 F，识别过渡返回假。"""
    if not completed(frame) or not prompt(frame):
        return False
    page=vision.sections(frame,((915,474,1515,700),)).safe()
    rows=[row for row in page.labels if row.x>995]
    return len(rows)==1 and bool(page.only(("领取奖励",),(1050,535,1185,587)))


def open_offer(ctx):
    """到达光环后，重新核实原号、完成标记和唯一交互，只按一次 F 打开费用页。"""
    if (not ctx.paid or ctx.task_id!="case_run" or ctx.claim_attempted
            or vars(ctx).get("_reward_opened") or vars(ctx).get("_payment")):
        raise RuntimeError("周本奖励已经打开或未获本轮授权，不重复交互")
    ctx.energy_session.authorize(ctx,("case_run",))
    from devtools import screen_guard
    ctx.phase="case_open"
    record_reward(ctx,"rw_prompt_wait")
    # 背景粒子偶尔短暂盖住交互标题。最多等 16 秒、60 次，只有看护明确未按下才可重新取帧。
    opened=False
    retries=0
    deadline=time.monotonic()+16
    for attempt in range(60):
        ctx.check()
        if time.monotonic()>=deadline:
            break
        frame=duel.sample(ctx)
        if attempt==4:
            ctx.log("周本领奖提示正在变化，原地重新确认")
        if frame is None or not interaction(frame):
            ctx.wait(.10)
            continue
        sent=ctx.delivered
        try:
            record_reward(ctx,"rw_open")
            ctx.key("interact",.06)
        except screen_guard.SeekChanged:
            # 如实际已按过则只等结果。只有计数未增加时才重读，不能把已按下当作一次未送达。
            if ctx.delivered!=sent:
                opened=True
                break
            record_reward(ctx,"rw_retry")
            retries+=1
            if not vision.wait_retry(ctx,retries,deadline=deadline):
                break
            continue
        opened=True
        break
    if not opened:
        record_reward(ctx,"rw_shift")
        raise RuntimeError("等待周本领取交互超时，未按 F")
    ctx._reward_opened=True
    ctx._case_epoch=ctx.focus_epoch
    record_reward(ctx,"rw_opened")
    ctx.log("周本已打开领奖面板，等待核对")


# 领奖窗口实测。首行只有一份 60，第二行区域空白。普通副本的 60 位于第二行且为双倍。
_CLAIM=(1132,764)
_QUOTATION=((476,270,617,317),(555,352,994,395),(779,455,922,506),(791,462,820,496),
            (1742,43,1836,79),(1737,39,1838,82),(1076,744,1187,782),(736,744,845,782),
            (596,451,662,509))


def _empty_row(frame):
    """判断单份下方是否为空。仅容忍一枚孤立的指针，第二档价格、文字和选择框无法同时落进小方块。"""
    # 永恒与瞬息实机在 (595,630) 到 (613,649) 有 112 个指针亮点。按包围框判定，
    # 不抬高整行噪声上限。第二行只要出现两个分开的亮块、价签或选择环，即不能视为空行。
    yy,xx=np.nonzero(frame[553:666,568:1351].max(2)>140)
    if len(xx)<=15:
        return True
    return len(xx)<=185 and np.ptp(xx)<25 and np.ptp(yy)<26


def balance(frame):
    """只接受单行一倍 60 的周本面板。按左右按钮、说明、选中点和两个余额框返回实际精力。"""
    if frame is None:
        return None
    # 选中点直径约 10 像素。下方是空行还是双倍档，单独按整行判断。
    dot=frame[474:481,1311:1318].mean(axis=(0,1))
    if dot[2]<155 or dot[1]<125 or not _empty_row(frame):
        return None
    if not vision.clear_frame(frame):
        return None
    title,tip,price,number,a,b,yes,no,multiplier=vision.words_at(frame,*_QUOTATION)
    if (title[0]!=yes[0] or yes[0]!="领取奖励" or no[0]!="放弃奖励"
            or tip[0]!="可消耗精力领取对应奖励，请确认是否领取"
            or not re.fullmatch("[xX×]60获取奖励",price[0]) or number[0]!=str(PRICE)
            or not re.fullmatch("[xX×]1",multiplier[0]) or multiplier[1]<.53
            or min(item[1] for item in (title,tip,price,number,yes,no))<.60
            or a[0]!=b[0] or min(a[1],b[1])<.75):
        return None
    match=re.fullmatch(r"([1-9][0-9]{1,2})/240",a[0])
    return int(match[1]) if match and PRICE<=int(match[1])<=240 else None


def allowed(ctx,entry):
    """将领奖限定到同一单场、同一前台区间、已通过选阶和周次核对的账号。"""
    return bool(isinstance(entry,Entry) and entry is vars(ctx).get("case_entry")
                and entry.name in NAMES and 1<=entry.remaining<=LIMIT and PRICE<=entry.energy<=240
                and ctx.task_id=="case_run" and ctx.paid and not ctx.claim_attempted
                and (vars(ctx).get("case_order") is None or ctx.case_order.match(entry))
                and vars(ctx).get("last_dungeon")== (entry.name,entry.tier)
                and vars(ctx).get("_reward_opened") and vars(ctx).get("_case_epoch")==ctx.focus_epoch
                and ctx.energy_session.case_ready(ctx))


def claim_point(ctx,frame):
    """给输入看护复核内存报价和最新付费帧。仅返回固定的右侧领取按钮，不能命中同价双倍。"""
    from devtools import receipts
    entry=vars(ctx).get("case_entry")
    token=vars(ctx).get("_payment")
    if (allowed(ctx,entry) and isinstance(token,receipts.Ticket) and token is vars(ctx).get("_reward_quote")
            and token.name=="case_run" and token.owner==ctx.ledger.owner and token.level==entry.tier
            and token.cost==PRICE and not vars(ctx).get("_sent") and token.before==balance(frame)):
        return _CLAIM
    return None


def report(frame):
    """周本只有下方居中的「确认」。同时核实成功标题、获得栏和实际掉落，不认普通本的退出或再来。"""
    if frame is None:
        return False
    # 1080p 首场实机三个固定文字区。标题有金色粒子，左右各留不同边距，只接受完整四个字。
    a,b,items,ok=vision.words_at(frame,(889,219,1031,265),(892,218,1029,260),
                                (925,267,997,304),(928,973,992,1009))
    return bool(any(t=="历练成功" and q>=.64 for t,q in (a,b))
                and items[0] in ("获得","获得，") and items[1]>=.56 and ok[0]=="确认" and ok[1]>=.58
                and (frame[548:703,600:1319].min(2)>160).sum()>250)


def exit_allowed(ctx,frame):
    """只允许在已收到成功提示的原窗口关闭一次掉落页。收据保持待核，不能再次领取。"""
    from devtools import receipts
    token=vars(ctx).get("_case_received")
    return bool(ctx.task_id=="case_run" and isinstance(token,receipts.Ticket) and token.name=="case_run"
                and token.owner==ctx.ledger.owner==ctx.energy_session.key and vars(ctx).get("_payment") is token
                and vars(ctx).get("_reward_success") is token and vars(ctx).get("_sent") is True
                and receipts.same_delivery(ctx,token) and token in ctx.ledger.pending()
                and not vars(ctx).get("_case_exited") and report(frame))


def leave(ctx):
    """只点一次已到账页面的确认，返回时保留阶段以便复查是否还在场内。"""
    ctx.phase="case_exit"
    from devtools import menu_recovery
    # 先沿用周本掉落动画的短轮询，动画之后还有完整五次退避。每次都从本场收据与新帧重新定位。
    for attempt in range(16+vision.MAX_RETRIES):
        ctx.check()
        if attempt>=16:
            vision.wait_retry(ctx,attempt-15)
        frame=duel.sample(ctx)
        if frame is not None and exit_allowed(ctx,frame) and menu_recovery.try_exit(ctx,(959,989)):
            ctx._case_exited=True
            ctx.log("已确认周本掉落")
            return
        ctx.wait(.11)
    raise RuntimeError("周本已结算，未见唯一确认按钮，未重复操作")


def claim(ctx,entry):
    """对原场次报价连续取两帧，按一次并等待成功页。没有回执则保留待核对锁，绝不补发。"""
    from devtools import energy_clock,receipts
    if not allowed(ctx,entry) or vars(ctx).get("_payment"):
        raise RuntimeError("周本领奖缺少同号场次凭据，未领取")
    ctx.phase="case_claim"
    record_reward(ctx,"rw_price")
    previous=None
    # 过渡、鼠标短时遮挡或体力刚好恢复时，只复读报价，尚不登记或发送点击。
    until=time.monotonic()+32
    for _ in range(210):
        ctx.check()
        if time.monotonic()>=until:
            break
        current=balance(duel.sample(ctx))
        if current is not None and current==previous and current>=entry.energy:
            break
        previous=current
        ctx.wait(.1)
    else:
        raise RuntimeError("周本未读到连续两帧一致的单份 60 点，未领取")
    if time.monotonic()>=until or not allowed(ctx,entry):
        raise RuntimeError("周本单份报价已过期，未领取")
    token=receipts.begin(ctx,"case_run",current,amount=PRICE,level=entry.tier)
    if token is not vars(ctx).get("_reward_quote") or not token:
        raise RuntimeError("本次周本没有取得单份报价，未领取")
    # 仅在原领取调用正常返回后确认已发送。费用登记、成功回执与周次数核对仍分开处理。
    record_reward(ctx,"rw_submit")
    ctx.click(*_CLAIM)
    record_reward(ctx,"rw_sent")
    energy_clock.observe(ctx,token.before,pending=True,weekly=True)
    ctx.log("已按下周本单份领取，等待成功回执")
    until=time.monotonic()+22
    consecutive=0
    for _ in range(150):
        ctx.wait(.12)
        if time.monotonic()>=until:
            break
        frame=duel.sample(ctx)
        result=report(frame) if frame is not None else None
        consecutive=consecutive+1 if result else 0
        if consecutive>=2 and receipts.same_delivery(ctx,token):
            ctx._reward_success=token
            # 成功页只证明收到掉落。此时不更新周次数或精力锁，保留原票至同关选阶实读。
            ctx._case_received=token
            record_reward(ctx,"rw_received")
            ctx.log("已见周本成功页，正在核对原关阶数、次数和精力")
            return token
    record_reward(ctx,"rw_unconfirmed")
    raise RuntimeError("未核实本场周本成功页，保留待核对记录，不再次领取")


def verify_entry(ctx,frame,offer):
    """按下进入前再认原关名、阶数、周次和足够的余额。已启动的单场绝不允许重新入场。"""
    return bool(isinstance(offer,Entry) and ctx.task_id=="case_run" and ctx.paid and
                vars(ctx).get("case_entry") is offer and not vars(ctx).get("last_dungeon")
                and not ctx.claim_attempted and combat.confirmed(ctx) and offer.remaining>0 and
                offer.energy>=PRICE and inspect(frame,offer.name,tier=offer.tier)==offer)


def staging(ctx,*,back=False):
    """等周本专用搭档页连续两帧一致，依据真实出战队伍计算轮切。只点一次开始或退回选阶。"""
    from devtools import lineup
    ctx.phase="case_party_back" if back else "case_party"
    until=time.monotonic()+16
    previous=None
    epoch=ctx.focus_epoch
    for _ in range(120):
        ctx.check()
        if time.monotonic()>=until:
            break
        frame=duel.sample(ctx)
        seen=lineup.inspect(frame,staging=True) if frame is not None else ()
        if epoch!=ctx.focus_epoch:
            previous=None
            epoch=ctx.focus_epoch
        if seen and all(seen) and seen==previous:
            if not back:
                ctx.formation=ctx.battle.resolve(seen) if combat.precise(ctx) else None
                if ctx.formation:
                    ctx.log("周本出战队伍  "+ctx.formation.describe())
                callback=getattr(ctx,"on_roster",None)
                if callable(callback):
                    callback(seen)
            ctx._case_party=(frame,seen)
            try:
                if back:
                    ctx.key("esc")
                else:
                    ctx.click(1717,990)
                    ctx.case_started=True
                    ctx.log("周本备战确认，已点击开始战斗一次")
                return
            finally:
                ctx._case_party=None
        previous=seen
        ctx.wait(.10)
    raise RuntimeError("未能确认周本备战页的实际阵容，没有开始战斗")


def ready(ctx,frame):
    """验证进入和开始两步对应同一周本，返回仅允许点击的本次阵容或空值。"""
    from devtools import lineup
    proof=vars(ctx).get("_case_party")
    if not proof or ctx.task_id!="case_run" or vars(ctx).get("case_started") or ctx.claim_attempted:
        return False
    if ctx.phase=="case_party":
        offer=vars(ctx).get("case_entry")
        if (not isinstance(offer,Entry) or vars(ctx).get("last_dungeon")!=(offer.name,offer.tier)
                or not ctx.paid or not combat.confirmed(ctx)):
            return False
    vision.check_timed_panel(frame)
    return lineup.inspect(frame,staging=True)==proof[1]


def fight(ctx,name,tier):
    """只验证并开战一次。返回同一场的入场读数与结束提示，不触发重打或付费点击。"""
    from devtools import energy_clock
    if ctx.task_id!="case_run" or not ctx.paid or vars(ctx).get("last_dungeon") or ctx.claim_attempted:
        raise RuntimeError("周本仅允许本轮确认的一次挑战")
    offer,page,frame=select(ctx,name,tier,preview=False)
    # 主菜单和搭档页有时遮住账号。只在已核实的选阶界面做最终双帧绑定，仍须在进本之前。
    ctx.energy_session.authorize(ctx,("case_run",),expected_account=vars(ctx).get("cycle_owner"))
    # 同一笔费用的入场、报价和结账要采用同一份已验证的周本归属。
    if not ctx.energy_session.case_ready(ctx):
        raise RuntimeError("周本计划和账号记录不相符，未进入历练")
    observe_entry(ctx,offer)
    order=vars(ctx).get("case_order")
    if order is not None and not order.match(offer):
        raise RuntimeError("周本剩余次数、体力或关卡有变化，未进本")
    if not offer.remaining or offer.energy<PRICE:
        raise RuntimeError("周次数已用完或精力不足 60，未进本，不补充")
    ctx.case_entry=offer
    # 核号与同步周次可能比旧图有效期长。仅重读原场关联的两个新画面，不能再次授权或记账。
    if not vision.steady_value(ctx,lambda current:verify_entry(ctx,current,offer) or None):
        raise RuntimeError("未能复核周本入场条件，未开战")
    frame=ctx._frame
    page=entry_page(frame,name)
    if page is None:
        raise RuntimeError("周本原报价的关卡或等阶已变化，未开战")
    ctx._tier_read=(frame,page)
    button=page.only(("进入历练",),(1490,956,1810,1025))
    panels._enter(ctx,name,frame,button,tier=offer.tier)
    staging(ctx)
    # 只在确实按过本次的入口后承认限时首领战。即便寻路或回执失败也禁止重开。
    actions,result=duel.run(ctx,boss=True)
    if not actions or result!=FINISHED:
        raise RuntimeError("未确认本场周本战斗结束，未领奖")
    ctx.log(result)
    return offer,result


def observe_entry(ctx,entry):
    """按本次自动识别账号同步选阶页的精力和本周次数。每次写入都重新核对身份。"""
    from devtools import energy_clock
    session=ctx.energy_session
    owner=session.verify_account(ctx)
    energy_clock.observe(ctx,entry.energy)
    if not session.key or owner!=session.key:
        raise RuntimeError("未识别当前账号，周本数据未写入")
    if vars(ctx).get("cycle_owner") not in (None,owner):
        raise RuntimeError("本次重案账号有变化，未继续")
    session.book.save_case(owner,int(time.time()),entry.name,entry.tier,entry.remaining)
    notify=vars(ctx).get("on_update")
    if notify:
        notify("case",(owner,entry))


def verified_return(ctx,token):
    """结算时再检查原票、同场入场信息和离场后的两帧读数。只返回是否可以结清一次周本。"""
    entry=vars(ctx).get("case_entry")
    state=vars(ctx).get("_case_recheck")
    return bool(ctx.task_id=="case_run" and ctx.phase=="case_recheck" and vars(ctx).get("_case_exited")
                and vars(ctx).get("_case_received") is token and vars(ctx).get("_reward_success") is token
                and isinstance(entry,Entry) and isinstance(state,Entry)
                and entry.name==state.name and entry.tier==state.tier==token.level
                and entry.remaining-1==state.remaining and state.energy-token.before+token.cost in (0,1))


def verify_return(ctx,entry,token):
    """确认掉落后会自动回到同名选阶。核对本周少一次及实际余额，不再寻找支付入口。"""
    ctx.phase="case_recheck"
    end=time.monotonic()+42
    previous=None
    from devtools import receipts
    for _ in range(250):
        ctx.check()
        if time.monotonic()>=end:
            break
        frame=duel.sample(ctx)
        # 加载时只找周次数栏附近的字，避免黑场反复调用选阶识别。
        if frame is None or (frame[94:139,28:276].min(2)>160).sum()<80:
            previous=None
            ctx.wait(.16)
            continue
        state=inspect(frame,entry.name,tier=entry.tier)
        if state and state==previous:
            if (state.remaining!=entry.remaining-1 or
                    state.energy-token.before+token.cost not in (0,1)):
                raise RuntimeError("周本已到账，复读次数或余额有变化，停在选阶页，不会重打")
            # 原价整笔扣减与这段时间可能恢复的 1 点分别记录。先认证原号和连续前台，再解除费用锁。
            if (not receipts.same_delivery(ctx,token) or ctx.energy_session.verify_account(ctx)!=token.owner
                    or not receipts.same_delivery(ctx,token)):
                raise RuntimeError("周本回读时窗口或账号有变化，保留待核对记录")
            ctx._case_recheck=state
            receipts.finish(ctx,token,token.before-token.cost)
            # 同号周次数和余额已核清。后续展示快照写入失败不再把本次扣费描述成待核。
            ctx.log("周本本次已核账 · 次数减少一次，当前精力 "+str(state.energy))
            observe_entry(ctx,state)
            ctx.log("周本复核完成 · "+state.describe())
            return state
        previous=state
        ctx.wait(.14)
    raise RuntimeError("周本已到账，未回读到同名选阶页，不会重打")


def run(ctx,name,tier,*,preview=False):
    """预览只选阶。单次挑战独立完成备战、战斗、走向光环、领取与复核，绝不串入日常连刷。"""
    if preview:
        if ctx.task_id!="case_preview" or ctx.paid:
            raise RuntimeError("周本预览不能携带费用")
        entry,_,_=select(ctx,name,tier,preview=True)
        if vars(ctx).get("energy_session"):
            observe_entry(ctx,entry)
        return entry.describe()+(" · 本周查询完成" if vars(ctx).get("case_order") else " · 已停在选阶，未入场")
    entry,_=fight(ctx,name,tier)
    seek(ctx)
    open_offer(ctx)
    token=claim(ctx,entry)
    leave(ctx)
    state=verify_return(ctx,entry,token)
    return f"{entry.name} · 已打赢并领取一次，消耗 {token.cost} 点 · 本周剩余 {state.remaining}/3 · 实读精力 {state.energy}/240"
