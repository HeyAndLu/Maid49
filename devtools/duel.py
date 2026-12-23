"""材料、行装和手法历练共用的战斗循环。进本后分别按配队轮切或快速打法实时决策。"""
from dataclasses import dataclass, field
import math
import re
import time

import cv2
import numpy as np

import vision
from devtools import combat,feedback
from devtools.rotation import Rotation


# 所有区域使用 desktop.normalize 的 1920×1080 坐标。取角标文字，不把整张图交给文字模型。
CLOCK = (926,154,1020,194)
OBJECTIVE = (70,246,285,293)
BOSS = (897,28,1024,62)
SIMPLE = (1808,487,1888,531)
# 时钟图标、左侧目标固定部分及右边操作提示在动画外稳定。变化的计时数字不参与模板匹配。
ANCHORS = ((899,163,928,191),(74,252,208,289),(1806,492,1889,527))
# 实测时间按 02:56.78 显示。仅允许两种历练最长三分钟和补零时间。
TIME = re.compile(r"0[0-3][:：][0-5]\d[.．:]\d{2}")


def read(frame, boxes, *, keycap=False):
    """批量读取固定位置的文字。仅中央推荐提示的第一个框允许按单字键帽判定。"""
    rows,_ = vision.reader().text_recognizer([frame[y:b,x:r] for x,y,r,b in boxes])
    if len(rows)!=len(boxes):
        return [""]*len(boxes)
    result=[]
    for i,(raw,score) in enumerate(rows):
        word="".join(raw.split()).replace("：",":")
        # 本机合成键帽的 E 约 0.42，Q 约 0.50，完整中文另行核对。禁止放宽金额、模式或页签。
        if keycap and i==0 and word in ("E","Ｅ","Q","Ｑ") and score>=.40:
            result.append("E" if word in ("E","Ｅ") else "Q")
        else:
            result.append(word if score>=.52 else "")
    return result


def admission(frame, boss, *, known=False):
    """总是确认限时目标和关卡。只在从未核对模式的起点，额外识别右边的模式文字。"""
    boxes=(CLOCK,OBJECTIVE,BOSS)
    if known:
        timer,objective,name=read(frame,boxes)
        mode="简化模式"
    else:
        timer,objective,name,mode=read(frame,boxes+(SIMPLE,))
    if not TIME.fullmatch(timer):
        return False
    if boss:
        if name!="暴力讨债者" or not objective.endswith("0/1"):
            return False
        if mode=="简化模式" and objective in ("击败所有敌人:0/1","击败所有敌人0/1"):
            return True
        # 实测紫光覆盖时“敌”容易误读，分别核对任务动词、完整计数和缩窄后的模式行。
        # 已明确读到经典模式时禁止补认。必须仍有单敌标题及正确的活动倒计时。
        if mode=="经典模式":
            return False
        detail_boxes=((72,252,164,290),(210,251,270,293))
        if known:
            return read(frame,detail_boxes)==["击败所有","0/1"]
        return read(frame,detail_boxes+((1808,490,1888,528),))==["击败所有","0/1","简化模式"]
    if not re.fullmatch(r"击败所有敌人:?([0-9])/10",objective) or mode=="经典模式":
        return False
    if mode=="简化模式":
        return True
    # 十敌本实测模式行中心移至 x 1786。接手战斗时两套裁切均须为简化，同进程已核实则不再读。
    return read(frame,((1740,490,1830,528),(1744,489,1831,530)))==["简化模式","简化模式"]


def detail(frame, box):
    """将小块转为高频灰度，降低天空、爆炸和场地亮度变化对固定文字的影响。"""
    x,y,r,b = box
    gray = cv2.cvtColor(frame[y:b,x:r],cv2.COLOR_BGR2GRAY)
    return cv2.subtract(gray, cv2.GaussianBlur(gray,(7,7),1.8))


def similar(frame, box, base):
    """对比同一位置的标志笔画。常量图像或空白块不能作为正匹配。"""
    tile=detail(frame,box)
    if tile.std()<=3:
        return False
    if cv2.matchTemplate(tile,base,cv2.TM_CCORR_NORMED)[0,0]>.61:
        return True
    # 任务逐帧左右摆动，10:21 的实测相对基准为 -3 至 +4，两端相差七像素。
    # 仅该区域向水平扩八像素，其他文字只容忍两个像素的错位。搜索后的字形要求更高。
    x,y,r,b=box
    dx=8 if box==ANCHORS[1] else 2
    expanded=detail(frame,(x-dx,y-2,r+dx,b+2))
    return cv2.minMaxLoc(cv2.matchTemplate(expanded,base,cv2.TM_CCORR_NORMED))[1]>.75


def red_f(frame):
    """在敌人附近寻找红色圆形操作提示。必须同时具备环形轮廓和亮色 F 字形。"""
    # 实战提示跟随处决位置，中心并不固定。搜索中间区域，避开右下技能、任务与探索交互栏。
    area=frame[255:774,485:1440]
    blue,green,red=cv2.split(area)
    mask=((red>150) & (cv2.subtract(red,green)>58) & (cv2.subtract(red,blue)>36)).astype(np.uint8)
    if cv2.countNonZero(mask)<95:
        return False
    # 1080p 中内环直径约 60 像素。只对近似圆形的区域检查中心，不把红光当作按键。
    contours,_=cv2.findContours(cv2.morphologyEx(mask,cv2.MORPH_CLOSE,np.ones((5,5),np.uint8)),
                                cv2.RETR_LIST,cv2.CHAIN_APPROX_SIMPLE)
    for contour in sorted(contours,key=cv2.contourArea,reverse=True)[:32]:
        x,y,w,h=cv2.boundingRect(contour)
        if not (39<=w<=119 and .78*w<=h<=1.23*w and cv2.contourArea(contour)>.45*w*h):
            continue
        cx,cy=x+w//2,y+h//2
        # 排除整片红光。环带必须有足够的红色像素，避免红色武器与伤害数字的叠加。
        radius=(w+h)/4
        rows,cols=np.ogrid[y:y+h,x:x+w]
        rr=np.hypot(rows-cy,cols-cx)/radius
        patch=mask[y:y+h,x:x+w]
        if patch[rr<.41].mean()>.72 or patch[(rr>.79)&(rr<1.08)].mean()<.12:
            continue
        # 贴边的红色特效可能通过轮廓判据，但 31×33 的 F 字形框不完整。
        # 不把负切片交给 OpenCV，也不拿残缺笔画按键。继续查本帧其他候选和下一帧。
        if cy<16 or cx<15 or cy+17>area.shape[0] or cx+16>area.shape[1]:
            continue
        tile=area[cy-16:cy+17,cx-15:cx+16]
        gray=cv2.cvtColor(tile,cv2.COLOR_BGR2GRAY)
        # 处决键是亮色衬线 F。先取笔画，再比较上横、中横和竖笔的占比，拒绝 E、十字与空圈。
        ink=(gray>max(142,float(np.median(gray))+43)).astype(np.uint8)
        for a,b,u,v,n in cv2.connectedComponentsWithStats(ink)[2][1:]:
            if not (10<=v<=30 and .33*v<=u<=1.12*v and n>=23 and abs(a+u/2-15)<6 and abs(b+v/2-16)<6):
                continue
            glyph=cv2.resize(ink[b:b+v,a:a+u].astype(np.float32),(12,16))
            if (glyph[:4].mean(1).max()>.66 and glyph[5:11].mean(1).max()>.46 and
                    glyph[:,:6].mean(0).max()>.78 and glyph[11:,7:].mean()<.15):
                return True
    return False


def prompt(frame):
    """只处理战斗中央的短时推荐提示，优先闪避和化解。常驻快捷键绝不作为推荐。"""
    # Shift 在实测中心 y≈704，中文动作名在 y≈733。多一组窄裁剪用于对白边抗锯齿补读。
    center=frame[685:752,911:1009]
    # 无文字对比度时跳过文字模型。即使中心没有按键也需检查偏离中心的红色 F。
    if np.count_nonzero(center.min(axis=2)>130)>=18:
        top,a,b = read(frame, ((918,686,1002,721),(925,714,994,752),(930,718,990,752)),keycap=True)
        if "闪避" in (a,b) or top.lower()=="shift":
            return "dodge"
        if "化解" in (a,b):
            return "parry"
        if top=="E" and any(v in ("技能","战技") for v in (a,b)):
            return "skill"
        if top=="Q" and any(v in ("绝技","大招") for v in (a,b)):
            return "ultimate"
    return "interact" if red_f(frame) else ""


def _thin_skill(tile,ink):
    """检查梭闪特有的三组窄亮笔画。输入 E 图标小图和白色掩码，只有三束都清晰才算亮起。"""
    # 40 张实战梭闪图里，亮起但面积不足原标准的 16 张有 222 至 263 个亮点。
    # 顶部不该大面积发白。去掉光晕后再检查三个竖向笔画和中间两道暗隙。
    if ink[:15].sum()>14:
        return False
    gray=cv2.cvtColor(tile,cv2.COLOR_BGR2GRAY)
    strong=ink&(cv2.subtract(gray,cv2.GaussianBlur(gray,(7,7),1.8))>32)
    if strong.sum()<165:
        return False
    # 箭头中心约在第 17、29、43 列。移动中整组会左右漂移，不能单独挪动其中一束。
    cols=strong.sum(0)
    for d in range(-6,7):
        if (cols[22+d:24+d].sum()+cols[35+d:37+d].sum()<=8 and
                cols[10+d:22+d].sum()>=38 and cols[24+d:35+d].sum()>=70 and cols[37+d:49+d].sum()>=38):
            return True
    return False


def _ring_bins():
    """按原生 Q 图标的 95×95 裁片预先标出外环和 16 个等角区域，不在战斗循环重复算三角函数。"""
    y,x=np.ogrid[-47:48,-47:48]
    radius=x*x+y*y
    ring=(33**2<=radius)&(radius<44**2)
    bins=(np.floor((np.arctan2(y,x)+np.pi)*8/np.pi).astype(np.uint8)%16)
    return ring,bins[ring]


Q_RING,Q_SECTORS=_ring_bins()


def _lit_ring(hsv):
    """核对绝技环整体是否亮起。局部伤害闪光遮住冷却数字时仍须有连续的角色色环。"""
    # 12 月 18 日劳伦还剩 3.0 秒时右下出现爆炸，只有 13 个区有色。其余历史 51 张亮态至少 14 区。
    # 允许两个区被键帽或光粒遮挡，避免漏掉库拉蒂较细的蓝环。亮点阈值只用于排除零散反光。
    colored=(hsv[:,:,1]>=65)&(hsv[:,:,2]>=145)
    counts=np.bincount(Q_SECTORS[colored[Q_RING]],minlength=16)
    return np.count_nonzero(counts>=14)>=14


def ready(frame,*,offset=(0,0)):
    """检查技能图标是否亮起。灰色冷却、数字倒数和空槽不以固定按键次数替代。"""
    # 侦探为紫环，库拉蒂为蓝环。饱和亮色必须有足够面积且带白色技能图案，排除冷却数字。
    # 剧情战可使用实测窄栏偏移，默认副本原有坐标不变。仅平移三个采样框，不做整帧复制。
    x,y=offset
    q=frame[939+y:1003+y,1720+x:1784+x]
    e=frame[846+y:906+y,1834+x:1894+x]
    hsv=cv2.cvtColor(frame[924+y:1019+y,1704+x:1799+x],cv2.COLOR_BGR2HSV)
    colored=(hsv[:,:,1]>100)&(hsv[:,:,2]>170)
    purple=(q[:,:,0]>160)&(q[:,:,2]>124)&(q[:,:,1]<117)
    # 过曝时只有整块白光，没有有效图标。窄亮区域不得直接降低通用白色面积门槛。
    ink=e.min(axis=2)>176
    size=np.count_nonzero(ink)
    skill=270<=size<2700 or 190<=size<270 and _thin_skill(e,ink)
    return (bool(skill),
            bool((np.count_nonzero(purple)>235 or np.count_nonzero(colored)>1200)
                 and 180<np.count_nonzero(q.min(axis=2)>176)<3200 and _lit_ring(hsv)))


@dataclass(frozen=True)
class Sight:
    """单个已核实的战斗帧。推荐键为空时才考虑图标和普攻。"""
    cue: str = ""
    skill: bool = False
    ultimate: bool = False
    health: int | None = None
    # 仅配队模式读取。slot 是已显示的在场角色，life 和 stagger 均为 0 到 1 比例。
    slot: int | None = None
    life: float | None = None
    stagger: float | None = None
    full: bool = False
    # 仅本场已确认法索在场时读取。未知与真实消耗清空严格分开。
    injectors: float | None = None
    injecting: bool = False


class Reader:
    """一次战斗只持有它自己的小块模板。没有确认目标的画面不能产生战斗动作。"""

    def __init__(self, frame, boss, *, mode_verified=False,healer_slot=None):
        """从已确认目标的帧建立模板。已核对模式时，右侧按键说明的显隐不参与战斗门槛。"""
        self.boss=boss
        self.healer_slot=healer_slot
        boxes=ANCHORS[:2] if mode_verified else ANCHORS
        self.parts=tuple((box,detail(frame,box)) for box in boxes)
        self.name=detail(frame,BOSS) if boss else None
        self.digits=None
        self.changed=0.
        self.miss=""
        self.hp_tile=None
        self.hp_value=None
        self.hp_slot=None
        self.hp_time=0.
        # 只记录最近一次完整通过任务、计时和弹窗识别的只读截图。更换画面即作废。
        self.accepted=None

    def visible(self,frame):
        """已明确进本后，用局部战斗特征判断是否仍可操作，允许特效暂时挡住一个标志。"""
        # 二阶实机有 188 帧先在时钟小图标处失败。目标和首领名清楚时不再要求时钟图案。
        # 两者之一短时被挡时可以用时钟图案补足，计时数字仍在下方独立检查。
        task=similar(frame,*self.parts[1])
        if self.boss:
            name=similar(frame,BOSS,self.name)
            if task and name or (task or name) and similar(frame,*self.parts[0]):
                return True
            self.miss="任务目标" if not task else "首领名"
            return False
        if not task:
            self.miss="任务目标"
            return False
        if len(self.parts)>2 and not similar(frame,*self.parts[0]) and not similar(frame,*self.parts[2]):
            self.miss="按键说明"
            return False
        return True

    def see(self, frame, *, coordinated=False):
        """先认当前战斗特征，再读动态数字和推荐操作。记录缺失原因方便对照实际出手间隔。"""
        self.accepted=None
        self.miss=""
        if not self.visible(frame):
            return None
        # 时间数字必须仍在时钟右侧。避免只剩静态边框时持续点击。
        digits=detail(frame,CLOCK)
        if np.count_nonzero(digits>22)<52:
            self.miss="计时不清"
            return None
        # 时钟精确到百分之一秒。截图或客户端冻结时，静态按钮和血条仍可能匹配。
        # 给卡顿留 0.75 秒余量，超过后在数字重新变化前不再输入。
        now=time.monotonic()
        if self.digits is None or cv2.absdiff(digits,self.digits).mean()>1.15:
            self.digits=digits
            self.changed=now
        elif now-self.changed>.75:
            self.miss="计时不动"
            return None
        # 被弹窗盖住时外围目标可能仍在。长按期间也逐帧核对，异常由战斗外层 finally 立即松开。
        try:
            vision.check_timed_panel(frame)
        except vision.TimedOverlay:
            # 轮廓也可能来自短促的战斗特效。即刻停手，外层用新帧辨认暂停、真实弹窗和结算。
            self.miss="中央遮挡"
            return None
        if not frame.flags.writeable:
            self.accepted=frame
        health=None
        if self.boss:
            # 白色首领血条实测在 y≈78。用连续白列数来观察伤害，血条不可读时不做追击。
            band=frame[75:84,672:1248].min(axis=2)
            cols=(band>162).sum(axis=0)>=3
            if cols[:12].sum()>=7:
                health=int(cols.sum())
        skill,ultimate=ready(frame)
        cue=prompt(frame)
        if coordinated:
            # 配队才需要轮盘和资源。使用刚核实的同一帧，不再截屏或调用全页 OCR。
            from devtools import battle_hud as hud
            slot=hud.active(frame)
            life=hud.player_hp(frame)
            # 有盾时只读血量，文字图案连续稳定时限时复用，切人和伤害变化会马上废弃旧值。
            # 防御和处决提示不能被 OCR 推断阻塞。
            if life is None and slot and cue not in ("parry","dodge","interact"):
                tile=detail(frame,(919,995,1003,1016))
                if (self.hp_tile is not None and slot==self.hp_slot and now-self.hp_time<.32
                        and cv2.absdiff(tile,self.hp_tile).mean()<3.5):
                    life=self.hp_value
                else:
                    life=hud.numbers(frame)
                    self.hp_tile,self.hp_value,self.hp_slot,self.hp_time=tile,life,slot,now
            # 法索必须使用专属资源提示，不接受青色消耗动画。防御帧不等待针剂文字。
            injectors=None
            if slot and slot==self.healer_slot:
                injectors=hud.injector_level(frame)
                full=skill and cue not in ("parry","dodge","interact") and hud.injectors_ready(frame)
            else:
                full=hud.full(frame)
            return Sight(cue,skill,ultimate,health,slot,life,
                         hud.stagger(frame) if self.boss else None,full,injectors,
                         bool(slot and slot==self.healer_slot and hud.injecting(frame)))
        return Sight(cue,skill,ultimate,health)


@dataclass
class Planner:
    """依据单调时间和新画面选择至多一个动作。不会排队旧按键，提示一出现即可抢占普攻。"""
    last: dict = field(default_factory=dict)
    held: str = ""
    quiet: int = 0
    hp: int | None = None
    since: float = 0.
    approaches: int = 0
    locked: bool = False
    used: set = field(default_factory=set)

    def hidden(self):
        """画面暂时丢失后废弃上次的敌人距离判断，恢复时重新测量进度。"""
        self.hp=None

    def choose(self, sight, now):
        """根据当前帧和秒数返回允许的动作；返回空串表示等下一帧。"""
        if sight.health is None:
            self.hp=None
        elif self.hp is None or abs(self.hp-sight.health)>8:
            # 8 像素约为完整血条的 1.4%，忽略闪光与插值抖动。
            self.hp,self.since,self.approaches=sight.health,now,0
        action=""
        # 施放后的动画可能仍保留亮图标。等它进入冷却并再次点亮，才按下一次。
        for key,bright in (("skill",sight.skill),("ultimate",sight.ultimate)):
            if not bright:
                self.used.discard(key)
        # 推荐提示滞留时仅保护约两个普攻周期，之后恢复常规调度，不能等图标彻底消失才动。
        lingering=bool(sight.cue and sight.cue==self.held and now-self.last[sight.cue]>=.38)
        if sight.cue:
            self.quiet=0
            # 同一提示持续多帧只响应一次。单次识别漏字不能重新触发处决。
            gap=1.0 if sight.cue=="interact" else .29
            if sight.cue!=self.held and now-self.last.get(sight.cue,-10)>gap:
                action=self.held=sight.cue
        else:
            self.quiet+=1
            if self.quiet>=2:
                self.held=""
        if not sight.cue or lingering:
            # 同一技能的图标在施放开始会滞留，限频只用于去重。持续普攻以每秒约五次为上限。
            if sight.ultimate and self.held!="ultimate" and "ultimate" not in self.used and now-self.last.get("ultimate",-10)>2.0:
                action="ultimate"
            elif sight.skill and self.held!="skill" and "skill" not in self.used and now-self.last.get("skill",-10)>1.35:
                action="skill"
            elif self.hp is not None and now-self.since>=2.3 and self.approaches<2:
                # 首领血量长时间不变，先尝试一次锁定，再按短步接近，出现有效伤害即重置短步次数。
                self.since=now
                if not self.locked:
                    action="lock"
                    self.locked=True
                else:
                    action="forward"
                    self.approaches+=1
            elif now-self.last.get("strike",-10)>=.19:
                action="strike"
        if action:
            self.last[action]=now
            if action in ("skill","ultimate"):
                self.used.add(action)
        return action


def send(ctx, action):
    """只分发战斗允许的键。不会点击坐标、关闭窗口或执行消费。每种输入沿用松键保护。"""
    if action=="strike":
        ctx.strike()
    elif action=="parry":
        ctx.parry()
    elif action=="lock":
        ctx.lock_target()
    elif action in ("slot1","slot2","slot3","slot4"):
        ctx.key(action,.055)
    elif action in ("skill","ultimate","dodge","interact","forward"):
        # 接近只走 150 毫秒，最多两次。短按约 50 毫秒，方向键与鼠标都不跨帧占用。
        ctx.key(action,.15 if action=="forward" else .05)
    else:
        raise ValueError("未识别的战斗动作")


class Press:
    """持有一个正在蓄力的按键。周期间检测新提示，避免用长等待挡住闪避与急停。"""

    def __init__(self,ctx):
        """保存本场控制器，不在初始化时按键。"""
        self.ctx=ctx
        self.held=None
        self.until=0.
        self.slot=None
        self.self_cost=False
        self.down_at=None
        self.epoch=None

    def send(self,action,sight,now,plan):
        """派发单个动作。长按由下一帧检查是否释放，不同时保留两次长按。"""
        if action not in ("charge_skill","charge_strike"):
            send(self.ctx,action)
            return
        self.close()
        self.slot=sight.slot
        # 法索每 0.2 秒一层，先留出约七层时间。生命不清、需紧急防御或本人失血过快立即松开。
        name=plan.team.names[self.slot-1]
        self.self_cost=name=="法索" and action=="charge_skill"
        duration=1.4 if self.self_cost else .58
        hold=self.ctx.hold("skill") if action=="charge_skill" else self.ctx.hold_strike()
        hold.__enter__()
        self.held=hold
        self.down_at=time.monotonic()
        self.epoch=vars(self.ctx).get("focus_epoch",0)
        self.until=self.down_at+duration

    def busy(self,sight,now):
        """无新目标、换人、低血或急需防御时先松开，再处理同一帧的推荐操作。"""
        if self.held and (not sight or now>=self.until or self.slot!=sight.slot
                          or sight.cue in ("dodge","parry","interact")
                          or self.self_cost and sight.life is None
                          or sight.life is not None and sight.life<.42):
            self.close()
        return self.held is not None

    def close(self):
        """释放唯一按住的键。允许在异常清理时多次调用。"""
        if self.held is not None:
            manager,self.held=self.held,None
            manager.__exit__(None,None,None)
            # 以实际松键时间计，不把一次短促打断写成已治疗或已放完技能。
            if self.epoch!=vars(self.ctx).get("focus_epoch",0):
                self.ctx.log("切窗时已松开蓄力，按新画面继续")
            elif self.self_cost and self.down_at is not None:
                elapsed=round((time.monotonic()-self.down_at)*1000)
                self.ctx.log(f"法索  ·  粉条与 HOLD 双帧确认，实际按住 E {elapsed} 毫秒")
            self.down_at=None


def sample(ctx):
    """只允许临时暗场作为无效帧。切窗、F9、超时、窗口遮挡一律交给外层中止。"""
    try:
        return ctx.frame()
    except RuntimeError as exc:
        if not vision.dark_frame(exc):
            raise
        return None


# 只取暂停标题、继续、退出提示以及返回战斗按钮。临时动画不会触发全屏识别。
PAUSE_AREAS=((48,36,314,144),(88,742,290,937),(716,370,1214,576),(643,587,1262,697))
# 普通本和周本的离场询问正文不同。片段只唤醒复查，不能授权按下按钮。
PAUSE_HINTS=("暂停中","返回战斗","是否退出当前战斗","将退出当前历练")
# 探索快捷键、结算标题和操作条分开判断，提示缺字只在原区域重读。
RESULT_AREAS=((48,35,310,141),(38,222,384,310),(680,146,1254,325),(694,373,1268,688),
              (957,509,1329,611),(91,740,301,875),(625,899,1328,1030))


def after_fight(frame):
    """从同一帧的探索栏、战斗目标与结算区域判定结束状态。短特写没有明确文字时继续观察。"""
    world=vision.exploration(frame)
    if world:
        # 战后直接复用探索快捷键和白色奖励图标，交互条与左侧任务区防止把战斗当成已结束。
        return vision.sections(frame,((40,232,350,304),(980,484,1400,660)),world)
    return vision.sections(frame,RESULT_AREAS)


def resume_target(page):
    """从真实暂停页或误开的退出确认框返回唯一继续按钮和阶段。其他确认框不提供目标。"""
    page.safe()
    if page.has("复苏","挑战失败","历练失败","放弃奖励","领取奖励","消耗","重新挑战"):
        return "",None
    # 国服 1080p 退出提示左边为返回战斗，右边为退出战斗，两者不能共用坐标或模糊匹配。
    if page.has("战斗暂停中") and page.has("是否退出当前战斗"):
        return "pause_return",page.exact(("返回战斗",),(690,590,892,695))
    if (page.exact(("战斗暂停中",),(828,384,1095,459))
            and page.exact(("将退出当前历练，是否确认？","将退出当前历练，是否确认?",
                            "将退出当前历练,是否确认？","将退出当前历练,是否确认?"),(785,486,1135,572))
            and page.exact(("退出战斗",),(1020,590,1240,695))):
        # 右侧仅用来核对周本版式。纠错永远只交出左边的返回按钮。
        return "pause_return",page.exact(("返回战斗",),(690,590,892,695))
    if page.has("暂停中") and not page.has("是否","确认","取消","确定"):
        button=page.exact(("继续",),(115,670,242,925))
        # 胜场少一行教程百科，「继续」下移约 88 像素。只核标题和继续本身，
        # 鼠标常停在下一行的退出按钮上。不得拿那一行补字或影响返回。
        if button and button.y>=866 and not (page.exact(("暂停中",),(90,35,300,155))
                and 138<=button.x<=202 and 877<=button.y<=916):
            return "",None
        return "pause_resume",button
    return "",None


def pause_page(frame):
    """同一场景的识别与临按都取新帧。退出询问需正文、标题、返回战斗同时出现。"""
    boxes=((65,51,286,136),(827,388,1090,451),(132,785,204,831),(714,615,864,669),
           (770,500,1140,560),(1040,611,1215,668),(136,876,198,915))
    quick=vision.fixed_page(frame,boxes)
    if not quick.has("暂停","继续",*PAUSE_HINTS):
        return None
    return quick if resume_target(quick)[1] else vision.sections(frame,PAUSE_AREAS)


class PauseRecovery:
    """限于当前一场的暂停纠错。只在看不见战斗目标时查小框，按下后等画面变化。"""

    def __init__(self):
        """初始化下次检查时刻、最后按钮及连续未恢复次数。"""
        self.next_check=self.retry_after=0.
        self.last=""
        self.count=0
        self.drift=0

    def resume(self,ctx,frame,page=None):
        """只对已绑定的一场执行继续。返回是否还在处理暂停，外层据此丢弃旧目标。"""
        now=time.monotonic()
        if page is None:
            if now<self.next_check:
                return False
            # 真实暂停标题在左上，退出确认标题在中央。动画、受击和短暂丢帧无需整页识别。
            self.next_check=now+.45
            page=pause_page(frame)
            if page is None:
                return False
        phase,button=resume_target(page)
        if not button and page.has(*PAUSE_HINTS):
            page=vision.sections(frame,PAUSE_AREAS)
            phase,button=resume_target(page)
        if not button:
            return False
        ctx.check()
        # 同一按钮持续留在页面上时逐次延长等待。返回战斗和继续均不会授权退出战斗。
        if phase==self.last and now<self.retry_after:
            return True
        if self.count>=vision.MAX_RETRIES:
            raise RuntimeError("战斗暂停连续五次未恢复，已保留当前页面")
        feedback.detail(ctx,"bt_pause")
        from devtools import screen_guard
        previous=ctx.phase
        ctx.phase=phase
        ctx._pause_read=(frame,page)
        delivered=ctx.delivered
        try:
            ctx.click(button.x,button.y)
        except (screen_guard.CombatChanged,screen_guard.FrameUnclear,vision.TimedOverlay):
            # 继续按钮恰好随切窗关闭，回到战斗循环重新决定，不在原位置补点。
            ctx.check()
            if ctx.delivered!=delivered:
                raise
            self.drift+=1
            if not vision.wait_retry(ctx,self.drift):
                raise RuntimeError("暂停页连续复核仍不稳定，未点击退出战斗") from None
            return True
        finally:
            ctx._pause_read=None
            ctx.phase=previous
        self.count+=1
        self.drift=0
        self.last=phase
        # 已经发出的继续先等至少 1.15 秒看回执。第二次仍未生效再多留一秒，绝不改按退出。
        self.retry_after=time.monotonic()+1.15+self.count-1
        self.next_check=time.monotonic()+.22
        ctx.log("已处理战斗暂停 · "+button.text+"，等待目标重新出现")
        ctx.wait(.16)
        return True

    def active(self,ctx):
        """确认重新见到战斗目标才结束此次纠错，后续独立暂停可再次恢复。"""
        self.drift=0
        if self.count:
            ctx.log("暂停恢复 · 已重新识别本场目标，继续战斗")
            self.count=0
            self.last=""


def outcome(page):
    """识别非战斗状态。回到街道不代表已获胜或已领到奖励。"""
    page.safe()
    if page.has("暂停中","放弃挑战","挑战失败","历练失败","重新挑战","复苏","战斗失败","确认","取消"):
        raise RuntimeError("出现暂停、失败或待确认的操作，已停止战斗")
    if page.has("历练成功","挑战成功","领取奖励","放弃奖励"):
        return "已出现结算或奖励提示"
    if page.world() and not page.has("击败所有敌人","挑战中"):
        return "已回到探索画面，胜利未核实"
    return ""


def practice_ready(ctx,frame):
    """无奖励单场的 Esc 判据。普通本查未完成计数，重案回顾查本场目标、首领和非零时钟。"""
    from devtools import case_review,gear
    if (frame is None or ctx.paid or ctx.claim_attempted or vars(ctx).get("_payment")
            or vars(ctx).get("_reward_opened") or vars(ctx).get("_sent")):
        return False
    if vars(ctx).get("task_id")=="case_practice":
        name=case_review.practice_target(ctx)
        return bool(name and combat.confirmed(ctx) and case_review.in_battle(frame,name))
    return gear.combat_ready(frame)


def run(ctx, *, boss):
    """运行单场战斗。中断也输出本轮按键间隔，便于区分识别停顿和实际技能时间。"""
    times=[]
    counts={}
    # 仅保留分段峰值和计数。避免每帧刷新界面或写盘影响节奏，在结束或中断时一起输出。
    stats={"capture":0.,"decision":0.,"missing":0.,"stale":0,"full":0,"scan":0.}
    press=Press(ctx)
    # 同名同阶连战也必须重新积累战后证据，上一局的标记不能拿来授权本场重进。
    ctx._victory_marker=None
    try:
        return _loop(ctx,boss,times,counts,stats,press)
    finally:
        press.close()
        ctx._combat=None
        if len(times)>1:
            gap=np.diff(times)*1000
            ctx.log(f"战斗输入 {len(times)} 次，间隔中位 {np.median(gap):.0f} 毫秒，最长 {max(gap):.0f} 毫秒（含动画）")
        if times:
            ctx.log(f"闪避 {counts.get('dodge',0)}，化解 {counts.get('parry',0)}，战斗 F {counts.get('interact',0)}，"
                    f"E {counts.get('skill',0)}，Q {counts.get('ultimate',0)}，普攻 {counts.get('strike',0)}")
            if stats.get("team"):
                plan=stats["team"]
                ctx.log(f"换人发出 {plan.swaps} 次（含补按 {plan.retried} 次），回读到场 {plan.verified} 次，跳过 {plan.lost_switches} 段，"
                        f"长按技能 {counts.get('charge_skill',0)}，蓄力普攻 {counts.get('charge_strike',0)}")
        if stats["capture"] or stats["stale"]:
            ctx.log(f"战斗阶段峰值（毫秒）  抓图 {stats['capture']*1000:.0f}，识别 {stats['decision']*1000:.0f}，"
                    f"战斗标志缺失 {stats['missing']*1000:.0f}。丢弃过期帧 {stats['stale']}，"
                    f"局部结算识别 {stats['full']} 次，最慢 {stats['scan']*1000:.0f} 毫秒")


def _loop(ctx,boss,times,counts,stats,press):
    """接收控制器、目标类型和本次统计表，返回输入次数与停止依据。未知或中断不能作为胜利。"""
    from devtools import gear,material_cards,screen_guard
    # 仅行装专用入口成功后才置入本局标志，普通副本仍按已知首领或十敌目标识别。
    outfit=vars(ctx).get("gear_stage") in gear.NAMES
    # 新增材料本人数不同。必须先通过本局专属名称、阶数和入口的确认，才能接受该场的计时与敌人数。
    material=vars(ctx).get("material_stage") in material_cards.NAVIGABLE
    # 周本的单次入口与普通连刷分开。关名、阶数及刚发出的入场动作要一致。
    case=vars(ctx).get("case_entry")
    weekly=bool(case and vars(ctx).get("case_started") and case.name in material_cards.CASES and vars(ctx).get("task_id")=="case_run"
                and vars(ctx).get("last_dungeon")== (case.name,case.tier) and boss)
    weekly_name=case.name if weekly else None
    if vars(ctx).get("task_id")=="case_practice":
        from devtools import case_review
        weekly_name=case_review.practice_target(ctx)
        if not boss or not weekly_name or not combat.confirmed(ctx):
            raise RuntimeError("未核实本次无奖励周本或简化模式，未接手战斗")
        weekly=True
    ctx.phase="gear_fight" if outfit else ("hero_fight" if boss else "battle")
    feedback.detail(ctx,"bt_entry")
    # 进本动画与战斗计时分别限时。每个循环都调用控制器，急停信号不会被等待吞掉。
    cutoff=time.monotonic()+36
    pause=PauseRecovery()
    pause.next_check=time.monotonic()+.5
    reader=None
    known=combat.confirmed(ctx)
    from devtools.profiles import Formation
    formation=getattr(ctx,"formation",None)
    team=isinstance(formation,Formation)
    if combat.precise(ctx) and not team:
        raise RuntimeError("本轮选择了配队轮切，需要先识别四个位置，不会自动换成快速打法")
    # 按角色而非自定义职责选择针剂判定，重标定不能丢失本场的治疗位。
    healer=formation.names.index("法索")+1 if team and "法索" in formation.names else None
    def accepted(image):
        """首次从选阶页或战斗接入时核实模式一次，经过菜单检查后只识别战斗目标。"""
        if weekly:
            from devtools import case_review
            return known and case_review.in_battle(image,weekly_name)
        if outfit or material:
            # 单场续接低精力提示时，首次可直接从实战右侧读简化模式，后续战斗沿用本次结果。
            return gear.combat_ready(image) and (known or read(image,(SIMPLE,))==["简化模式"])
        return admission(image,boss,known=True) if known else admission(image,boss)

    for _ in range(270):
        frame=sample(ctx)
        admitted_at=time.monotonic()
        # 精力不足的确认可能晚于开场淡入。只接受刚从单场入场按钮转来的无奖励说明。
        if frame is not None and vars(ctx).get("check_unpaid"):
            from devtools import panels
            phase=ctx.phase
            if panels.start_unpaid(ctx):
                ctx.phase=phase
                continue
        if frame is not None and accepted(frame):
            ctx.check_unpaid=False
            if not known:
                # 战斗提示只说明操作模式，不能替代配队对自动切人、自动大招的首次核对。
                if team and combat.precise(ctx):
                    raise RuntimeError("配队轮切尚未核实本次设置，请从城市或菜单开始")
                combat.remember(ctx)
                known=combat.confirmed(ctx)
            reader=Reader(frame,boss,mode_verified=known,healer_slot=healer)
            pause.active(ctx)
            break
        if frame is not None and pause.resume(ctx,frame):
            continue
        if time.monotonic()>=cutoff:
            break
        ctx.wait(.065)
    if not reader:
        raise RuntimeError("未读到匹配的限时目标和简化模式，没有发出战斗输入")
    feedback.detail(ctx,"bt_ready")
    ctx.log("已核对材料本敌人数和倒计时" if material else "已核对行装敌人数和倒计时" if outfit else
            ("已核对首领与倒计时，等待可操作画面" if boss else "已核对十敌目标与倒计时，等待可操作画面"))
    if team:
        plan=Rotation(formation,ctx.battle.threshold,ctx.log)
        stats["team"]=plan
    else:
        plan=Planner()
    started=time.monotonic()
    # 督察一阶实机打到 197 秒仍有 24 秒倒计时。绝技和处决动画不耗游戏时间，
    # 不能把三分钟游戏时钟换算成固定的 210 秒墙钟。平时靠结算或战斗标志消失即时退出。
    # 普通本最多 360 秒，周本最多 760 秒。控制器另有整轮时限、动作总数和 F9 急停。
    duration=760 if weekly else 360
    limit=started+duration
    late_clock=started+190
    # 长战斗中正常出招往往没有单独日志。每半分钟只汇报一次已实际发出的动作，
    # 不为显示进度增加识别或改变输入频率。失焦和剧情停手时不能虚报正在攻击。
    report_at=started+30
    reported=0
    lost=None
    check_at=started
    fallback=started
    # 单独记录两次输入之间最长的一段标志缺失。
    gap_missing=0.
    # 单场采用有界的固定原因集合，不记录游戏文字或截图。
    missing={}
    announced=False
    result=""
    epoch=vars(ctx).get("focus_epoch",0)
    waited=vars(ctx).get("focus_waited",0.)
    # 按原有 33 毫秒的最短采样间隔向上取整，另留一轮检查截止时间，快机器也能用满本场时限。
    # 等待放在下一帧开头，漏帧、暂停和重标定的提前继续也共用间隔，不额外叠加识别耗时。
    interval=.033
    next_frame=started
    for turn in range(math.ceil(duration/interval)+1):
        ctx.check()
        remaining=next_frame-time.monotonic()
        if remaining>0:
            ctx.wait(remaining)
        begin=time.monotonic()
        next_frame=begin+interval
        if epoch!=vars(ctx).get("focus_epoch",0):
            # 看护已在失焦瞬间松开蓄力。清空旧站位和目标判断，保留技能冷却与已发送记录。
            epoch=ctx.focus_epoch
            press.close()
            plan.hidden()
            lost=None
            fallback=check_at=begin
            limit+=ctx.focus_waited-waited
            waited=ctx.focus_waited
            admitted_at=0.
        if begin>=limit:
            break
        # 入场文字本身就是一次完整核验。足够新的帧立即判断开场动作，过期则重新截取。
        # 仅在读下一帧之前写入进度，已经抓到的画面不会因日志等待而过期。
        if begin>=report_at and len(times)>reported and begin-times[-1]<1.5:
            reported=len(times)
            report_at=begin+30
            ctx.log(f"战斗进行中 · 已出招 {reported} 次")
        if turn==0 and begin-admitted_at<.12:
            captured=admitted_at
            begin=admitted_at
        else:
            frame=sample(ctx)
            captured=time.monotonic()
        if epoch!=vars(ctx).get("focus_epoch",0):
            continue
        sight=reader.see(frame,coordinated=team) if frame is not None else None
        now=time.monotonic()
        stats["capture"]=max(stats["capture"],captured-begin)
        stats["decision"]=max(stats["decision"],now-captured)
        # 仅用可见战斗帧估算设备开销，加载、失焦和过场不算正常采样。
        age=screen_guard.fight_age(ctx,now-begin if sight is not None else None)
        if lost is not None:
            stats["missing"]=max(stats["missing"],now-lost)
            gap_missing=max(gap_missing,now-lost)
        if sight is None:
            press.close()
            reason=reader.miss if frame is not None else "画面过暗"
            missing[reason]=missing.get(reason,0)+1
            if not times and not announced and now-started>=.7:
                ctx.log("开场尚未出手，正在重新核对"+reason)
                announced=True
            plan.hidden()
            if lost is None:
                lost=now
                feedback.detail(ctx,"bt_missing")
            if reason=="中央遮挡":
                feedback.detail(ctx,"bt_panel")
            # 一次漏帧绝不打断整局。特效后模板失配时只重读目标，绝不重进、再战或奖励操作。
            if frame is not None and now-lost>(.10 if len(times)<=1 else .26) and now>=fallback:
                fallback=now+.52
                # 失焦或 Esc 可能让游戏停在暂停菜单。先恢复，再让原轮切读取新站位，保留冷却。
                if pause.resume(ctx,frame):
                    lost=None
                    continue
                if reason!="中央遮挡" and accepted(frame):
                    # 同一张冻结画面即使还能读出文字，也不能借重新标定绕过停手判定。
                    if (reader.digits is not None and
                            cv2.absdiff(detail(frame,CLOCK),reader.digits).mean()<=1.15):
                        ctx.wait(.04)
                    else:
                        reader=Reader(frame,boss,mode_verified=known,healer_slot=healer)
                        # OCR 已在此帧确认了关卡和计时，及时消费这一帧，避免恰好下一帧又丢锚点。
                        rebuilt=reader.see(frame,coordinated=team)
                        if rebuilt is not None and time.monotonic()-captured<age:
                            feedback.detail(ctx,"bt_back")
                            lost=None
                            ctx._combat=(frame,reader)
                            if dispatch(ctx,plan,rebuilt,time.monotonic(),started,times,counts,press,gap_missing):
                                gap_missing=0.
                            continue
            # 特效也会满足旧的右下角方差条件。先查探索动作或领取提示，
            # 短特写期间持续等战斗标志，避免整页核对阻塞恢复后的第一个推荐键。
            if frame is not None and now-lost>.50 and now>=check_at:
                check_at=now+.45
                # 周本战后停在原场地，不会出现普通探索快捷栏。两帧专属标题缺一不可。
                if weekly and times:
                    from devtools import case_review
                    if case_review.completed(frame) and case_review.completed(sample(ctx)):
                        result=case_review.FINISHED
                        break
                # 实机有时探索栏和白标已回来，但“跳跃”短暂被遮挡。优先按固定探索快捷键核实，
                # 不让普通本等满 3.2 秒才读目标。周本仍沿用自己的胜利界面。
                outside=now-lost>=3.2 or not weekly and bool(times) and bool(vision.exploration(frame))
                if not outside and frame[810:1008,1750:1870].std()>18:
                    cues=read(frame,((1760,891,1826,929),(1756,934,1829,972),(1040,540,1170,589)))
                    outside=any(w in ("跳跃","冲刺","领取奖励") for w in cues)
                if outside:
                    before_scan=time.monotonic()
                    stats["full"]+=1
                    page=after_fight(frame)
                    if page.has(*PAUSE_HINTS):
                        # 标题先于按钮出现时等下一帧，不能把暂停当失败或胜利。
                        if pause.resume(ctx,frame,page):
                            lost=None
                        elif now-lost>19:
                            raise RuntimeError("已识别暂停，继续按钮一直不可辨认")
                        ctx.wait(.06)
                        continue
                    result=outcome(page)
                    if result and page.world() and "胜利未核实" in result:
                        # 城市本身不作胜利凭据。另行要求战后奖励图形或完整的领取提示出现在两帧。
                        from devtools import beacon
                        aim=beacon.locate(frame)
                        # 胜利淡场不计为第二帧证据，失焦前的方位也不能带进下一次寻路。
                        seen_epoch=ctx.frame_epoch
                        confirmed=sample(ctx) if aim else None
                        if (confirmed is not None and epoch==seen_epoch==ctx.frame_epoch==ctx.focus_epoch
                                and vision.exploration(confirmed) and aim.close(beacon.locate(confirmed),radius=9)):
                            result="已回到探索画面并确认战后奖励标记"
                            if times and not weekly and vars(ctx).get("last_dungeon"):
                                # 只传递同场两帧已核实的事实，不保存画面，也不能替代领取提示。
                                ctx._victory_marker=(ctx.last_dungeon,seen_epoch,time.monotonic())
                            ctx.log(result)
                        else:
                            try:
                                prompt=beacon.prompt(frame,page)
                            except (beacon.PromptDrift,vision.TimedOverlay):
                                # 战斗交接帧的 F 文字也可能被光效短暂盖住，继续核对本场，绝不据此按键。
                                feedback.detail(ctx,"rw_cover")
                                prompt=None
                            if prompt:
                                result="已回到探索画面并看到领取奖励交互"
                    stats["scan"]=max(stats["scan"],time.monotonic()-before_scan)
                    check_at=time.monotonic()+1.2
                    if result:
                        break
            if now-lost>19:
                raise RuntimeError(f"战斗标志持续消失（主要缺失{max(missing,key=missing.get)}），未确认结算，已停止输入")
        elif now-captured<age:
            if now>=late_clock:
                remaining=read(frame,(CLOCK,))[0]
                if TIME.fullmatch(remaining):
                    ctx.log(f"长战斗 · 倒计时还剩 {remaining[:5]}")
                    late_clock=limit
                else:
                    # 过场遮住数字时无需为记日志停手，几秒后才再读。
                    late_clock=now+5
            pause.active(ctx)
            if lost is not None:
                feedback.detail(ctx,"bt_back")
            lost=None
            # 丢弃已经过期的决定。提示的优先级独立于普攻冷却，不为补齐间隔积压输入。
            # 看护只复用这一张目标及计时都核实过的帧。下一次截屏自动使它失效。
            ctx._combat=(frame,reader)
            if dispatch(ctx,plan,sight,now,started,times,counts,press,gap_missing):
                gap_missing=0.
        else:
            press.close()
            # 看得见目标但识别超过一个普攻周期，直接重新截取，防止补按过期提示。
            stats["stale"]+=1
    if missing:
        ctx.log("暂停输入帧数  "+"，".join(f"{name} {number}" for name,number in missing.items()))
    if not result or not times:
        raise RuntimeError("本局未核实离场状态，不进入领取或下一局")
    feedback.detail(ctx,"bt_finished")
    return len(times),result


def dispatch(ctx,plan,sight,now,started,times,counts,press,gap_missing):
    """基于本帧最多发出一次操作。重标定和稳定帧共用去重、按键松开与统计规则。"""
    if press.busy(sight,now):
        # 长按期间也读处决窗口和盾奶资源。确认发生击破才先松键，再用同一帧选择主 C，不叠加按键。
        if not isinstance(plan,Rotation) or not plan.observe_hold(sight,now):
            return False
        press.close()
    # 两种策略都会在选择时更新技能冷却、提示去重及切人进度。只暂存这一步的轻量状态，
    # 跳过截图、日志和队伍对象的深拷贝。取消一条未发指令时不让策略误以为已经出招。
    previous={k:v.copy() if type(v) in (dict,set,list) else v for k,v in vars(plan).items()}
    action=plan.choose(sight,now)
    if not action:
        return False
    ctx.check()
    from devtools import screen_guard
    try:
        press.send(action,sight,now,plan)
    except screen_guard.CombatChanged:
        # 杀敌后的最后一次出招可能正好遇到计时栏消失。此时没有按下，清除决定并松开蓄力。
        # 继续原本有时限的战斗观察，只有新目标或真实战后凭据能驱动下一步。
        press.close()
        vars(plan).update(previous)
        ctx._combat=None
        feedback.detail(ctx,"bt_before")
        ctx.check()
        return False
    if not times:
        feedback.detail(ctx,"bt_first")
        ctx.log(f"已发出首个战斗动作，距目标确认 {(now-started)*1000:.0f} 毫秒")
    if times and now-times[-1]>=.85:
        ctx.log(f"间隔 {(now-times[-1])*1000:.0f} 毫秒，期间战斗标志缺失峰值 {gap_missing*1000:.0f} 毫秒")
    times.append(now)
    counts[action]=counts.get(action,0)+1
    return True
