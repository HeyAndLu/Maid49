"""独立自动战斗。玩家负责进战和离场，助手仅在目标和战斗栏同时可见时出招。"""
import time
import weakref

import cv2
import numpy as np

from modules.recovery import incidents
from modules.control import desktop
from modules.control.vision import position, vision
from modules.combat import battle_hud as hud, combat, duel
from modules.control import screen_guard
from modules.management.tools import story_skip


PHASE="combat_tool"
# 国服 1080p 右侧简化提示有长短两种排版，各有一组紧贴文字的补读框。
MODES=duel.MODE_BOXES
SWORDS=(42,259,65,283)
COUNT=duel.COUNT
# 不开放交互、行走、锁敌和坐标点击。独立战斗不触碰关卡入口、道具和奖励。
BASE={"strike":desktop.wc.VK_LBUTTON,"parry":desktop.wc.VK_RBUTTON,
      **{key:desktop.KEYS[key] for key in ("skill","ultimate","dodge")}}


def locked(ctx):
    """核对当前前台游戏仍捕获鼠标，菜单指针出现时绝不以普攻代替菜单点击。"""
    return (not story_skip.clickable() and desktop.gui.GetForegroundWindow()==ctx.game.hwnd
            and desktop.gui.WindowFromPoint(desktop.win32api.GetCursorPos())==ctx.game.hwnd)


def crossed(icon):
    """实机交叉剑为深底红色图案。需要足够红色笔画，仍须独立核实剩余敌人数量。"""
    b,g,r=cv2.split(icon)
    return cv2.countNonZero(cv2.inRange(cv2.subtract(r,cv2.max(b,g)),38,255))>=25


def _swords(area):
    """只在同一个键图大小的区域内累计红色笔画，不能把全区零散红光相加。"""
    b,g,r=cv2.split(area)
    red=(cv2.subtract(r,cv2.max(b,g))>=38).astype(np.uint8)
    return cv2.boxFilter(red,cv2.CV_32F,(23,24),normalize=False,borderType=cv2.BORDER_CONSTANT).max()>=25


def possible(ctx):
    """待命只取目标栏和首领条起点的小区域。每轴各扩 150，这一步不授予攻击权限。"""
    def strip(box):
        l,t,r,b=position.expand(box)
        return ctx._strip((l,t,r,b),(r-l,b-t))
    if _swords(strip(SWORDS)):
        return True
    mask=(strip((672,75,704,83)).min(2)>=145).astype(np.uint8)
    # 仅唤醒候选。真正验入仍需整条、角色状态、操作模式和前台。
    return bool(cv2.morphologyEx(mask,cv2.MORPH_OPEN,np.ones((3,3),np.uint8)).any())


_uncompleted=duel.uncompleted


def _sword_offset(frame,bounds):
    """以实测任务行为归属。交叉剑在行首左侧，图案必须完整落在本身的搜索区。"""
    left,top,_,bottom=bounds
    l,t,r,b=position.expand(SWORDS)
    width,height=SWORDS[2]-SWORDS[0],SWORDS[3]-SWORDS[1]
    # 实测 23×24，剑右侧到首字约十像素。保留一枚图标宽度的间隙，不搜下一行。
    l,t=max(l,left-2*width),max(t,top-height//2)
    r,b=min(r,left),min(b,bottom+height//2)
    if r-l<width or b-t<height:
        return None
    blue,green,red=cv2.split(frame[t:b,l:r])
    mask=(cv2.subtract(red,cv2.max(blue,green))>=38).astype(np.uint8)
    counts=cv2.boxFilter(mask,cv2.CV_32F,(width,height),normalize=False,borderType=cv2.BORDER_CONSTANT)
    scores=counts[height//2:b-t-height+height//2+1,width//2:r-l-width+width//2+1]
    if cv2.connectedComponents((scores>=25).astype(np.uint8))[0]!=2:
        return None
    _,_,_,(x,y)=cv2.minMaxLoc(scores)
    delta=l+x-SWORDS[0],t+y-SWORDS[1]
    return delta if position.shift(SWORDS,*delta) else None


def objective(frame,tracker=None):
    """未完成的实际目标与左侧交叉剑同一行。旧位置仅供当前帧快读，无法定位则停招。"""
    boxes=((75,252,265,289),duel.OBJECTIVE,(66,244,302,295))
    previous=getattr(tracker,"goal_offset",None)
    for shift in dict.fromkeys((previous,(0,0))):
        if shift is None:
            continue
        icon=position.shift(SWORDS,*shift)
        if not icon:
            continue
        x,y,r,b=icon
        if not crossed(frame[y:b,x:r]):
            continue
        samples=[v for box in boxes if (v:=position.shift(box,*shift))]
        if samples:
            state=_uncompleted(duel.read(frame,samples))
            if state is not None:
                return state
    l,t,r,b=position.expand(SWORDS)
    if not _swords(frame[t:b,l:r]):
        return False
    # 只在快读缺字时检测本行。新位置由字框左沿和交叉剑共同定位，纯红背景不提供目标。
    item=duel._anchors(frame)[duel.OBJECTIVE]
    if not item or not _uncompleted((item.text,)):
        return False
    left,top,right,bottom=item.bounds
    shift=_sword_offset(frame,item.bounds)
    if shift is None:
        return False
    crop=(max(0,left-4),max(0,top-4),min(1920,right+4),min(1080,bottom+4))
    text=duel.read(frame,(crop,))[0]
    if not COUNT.fullmatch(text) or not _uncompleted((item.text,text)):
        return False
    if tracker is not None:
        tracker.goal_offset=shift
    return True


def target(frame,tracker=None):
    """首领血条或带交叉剑的未完成目标。均须通过简化模式、角色和交互检查。"""
    if hud.enemy_hp(frame) is not None:
        return "首领"
    return "击败所有敌人" if objective(frame,tracker) else ""


def skills(frame,mode,*,only_q=False,observe_dark=False):
    """模式文字只识别简化状态，战斗控件始终按两种真实布局独立定位。"""
    return duel.layout_skills(frame,only_q=only_q,observe_dark=observe_dark)


def clear(frame,*,ctx=None):
    """中央弹框、教学或跳过按钮出现即交回角色，等待下一张真实战斗画面。"""
    if frame is None or story_skip.shown(frame) or vision.lesson_card(frame):
        return False
    try:
        vision.require_frame(frame)
    except vision.TimedOverlay as error:
        # 决策帧实读出确认层才留证。临按的新帧由看护记录，不能混用决策帧。
        if ctx is not None:
            incidents.signal(ctx,"blocked",frame=frame,error=error,expected="战斗")
        return False
    return True


class Fight:
    """一个独立开关的一场观察循环，前台变化后重新验入。不会切到其他窗口。"""

    def __init__(self,flag):
        """接收玩家单独勾选的战斗开关，只向当前在场角色发出五类动作。"""
        self.flag=flag
        self.accepted=None
        self.pending=""
        self.notice=0.
        self.reset()

    def reset(self):
        """换场后从当前画面重新识别，不复用技能的旧冷却与提示。"""
        self.plan=duel.Planner()
        self.mode=None
        self.goal_offset=None
        self.wheel_offset=None
        self.slot=None
        self.sample=None
        self.motion_frame=None
        self.changed=0.
        self.frozen=False
        self.stale=False
        self.probe=0.
        self.active=False
        self.game=None
        self.epoch=None
        self.hits=0
        self.goal=""
        self.last=0.
        self.actions=0

    def ready(self,ctx,*,committing=False):
        """只接受当前独立会话，处于原前台、未撤销且没有账本操作。"""
        return (self.flag.is_set() and not ctx.stop.is_set() and vars(ctx).get("_tool_fight") is self
                and ctx.task_id==story_skip.PHASE and ctx.story_wait and ctx.writable
                and ctx._committing is committing and not ctx.focus_pending.is_set() and not vars(ctx).get("_payment")
                and ctx._watch and not ctx._watch.held.active and locked(ctx))

    def moving(self,frame,now):
        """只取场地中心的稀疏灰度样本，连续 750 毫秒无动态则等画面恢复，沿用副本冻结阈值。"""
        # 旅馆的原帧会在决定和看护各检查一次。只省去相同样本，冻结时限仍按本次时间算。
        if self.motion_frame is not None and self.motion_frame() is frame and not frame.flags.writeable:
            return now-self.changed<duel.FROZEN_SECONDS
        tile=duel.motion_tile(frame)
        if duel.motion_changed(self.sample,tile):
            self.sample=tile
            self.changed=now
        self.motion_frame=None if frame.flags.writeable else weakref.ref(frame)
        return now-self.changed<duel.FROZEN_SECONDS

    def _mode_visible(self,frame):
        """模式模板定位以初始 HUD 区为界，不能每次以新位置再向外扩 150。"""
        if self.mode is None:
            return False
        box,template=self.mode
        actual=duel.locate(frame,box,template,region=duel.MODE_AREA)
        if actual:
            self.mode=(actual,template)
        return actual is not None

    def observe(self,frame,now,*,ctx=None):
        """当前帧自有战斗提示和自身状态均可信才读敌人。缺一帧就撤销当前动作。"""
        was_frozen=self.frozen
        self.frozen=False
        if not clear(frame,ctx=ctx if self.active else None):
            return ""
        hero,self.wheel_offset=hud.wheel(frame,self.wheel_offset)
        self.slot=hero
        # 本帧轮盘已确认在场时，生命栏不会改变此项判定。仅轮盘不清才用血条补证。
        if not hero and hud.player_hp(frame) is None:
            return ""
        if not self._mode_visible(frame):
            if now<self.probe:
                return ""
            self.probe=now+.20
            box=duel._mode_box(frame,duel.read(frame,MODES))
            if not box:
                return ""
            self.mode=(box,duel.detail(frame,box))
        if not self.moving(frame,now):
            # 已接手且自身战斗栏仍在，中心连续静止超过原阈值才留证。缺帧或离场按原逻辑停招。
            if ctx is not None and self.active and target(frame,self):
                self.frozen=True
                if not was_frozen:
                    incidents.signal(ctx,"battle",frame=frame,expected="战斗",sent_count=self.actions,
                                     elapsed_ms=int((now-self.changed)*1000))
            return ""
        return target(frame,self)

    def authorize(self,ctx,frame,code=None):
        """临按时核对战斗按键、原始帧、有效开关和窗口身份，凭据变化只影响当前动作。"""
        return (self.epoch==ctx.focus_epoch==ctx.frame_epoch and self.ready(ctx,committing=code is not None)
                and ctx.phase==PHASE and frame is self.accepted and frame is ctx._frame
                and not frame.flags.writeable and self.active and self.hits>=2 and bool(self.goal) and self.pending in BASE
                and (code is None or BASE[self.pending]==code))


    def hidden(self,ctx,now):
        """第一帧无效立刻停招，短暂动画后重新验入，连续五秒未见敌人则清空整场策略。"""
        self.hits=0
        self.goal=""
        self.plan.hidden()
        if self.last and now-self.last>=5. and not self.frozen:
            if self.active:
                ctx.log(f"已松手 · 本轮出招 {self.actions} 次，等下一场")
            # 卡在实战画面时不能靠重建状态重新获得出招资格。静止判断一直保留到画面变化。
            sample,changed=self.sample,self.changed
            self.reset()
            self.sample,self.changed=sample,changed
            self.game,self.epoch=ctx.game,ctx.focus_epoch

    def decide(self,frame,now):
        """优先响应推荐的化解和闪避，空窗期间根据技能图标穿插普攻。不派发通用交互键。"""
        # 单人工具不能发 F，不在每次普攻前扫描整片处决区域。防御和槽位不清均不等技能图。
        cue=duel.prompt(frame,allow_interact=False)
        skill=ultimate=None
        if self.slot and cue not in ("parry","dodge"):
            skill,ultimate=skills(frame,self.mode,observe_dark=True)
        return self.plan.choose(duel.quick_sight(cue if cue in BASE else "",skill,ultimate,self.slot),now)

    def tick(self,ctx):
        """单帧最多发一个短按。外部关闭、切窗、玩家正在按键、画面不明均不补发旧指令。"""
        with combat.report_failures(ctx):
            return self._tick(ctx)

    def _tick(self,ctx):
        now=time.monotonic()
        same=vars(ctx).get("_tool_fight") is self
        if not same or self.game is not ctx.game or self.epoch!=ctx.focus_epoch:
            # 纯平移仅保留同场已发次数与去重，旧模板、动作、站位和授权一律重建。
            shifted=same and ctx.same_read_scope(self.game,self.epoch)
            plan,actions=self.plan,self.actions
            self.reset()
            if shifted:
                plan.hidden()
                self.plan,self.actions=plan,actions
            self.game,self.epoch=ctx.game,ctx.focus_epoch
        ctx._tool_fight=self
        if not self.ready(ctx) or ctx._watch.busy():
            self.hidden(ctx,now)
            return False
        if not self.active and not self.hits and not possible(ctx):
            return False
        frame=story_skip._get_frame(ctx)
        reason=self.observe(frame,now,ctx=ctx)
        if not reason:
            self.hidden(ctx,now)
            return False
        # active 只供整场统计。首次、遮挡恢复或目标类别改变都需两帧连续、同类的新证据。
        paired=self.hits and self.goal==reason
        saved=None
        if paired:
            saved={k:v.copy() if type(v) in (dict,set,list) else v for k,v in vars(self.plan).items()}
            action=self.decide(frame,now)
        if (frame is not ctx._frame or self.epoch!=ctx.focus_epoch or ctx.frame_epoch!=self.epoch
                or ctx.focus_pending.is_set()):
            # 没有交给看护的旧决定也不应改动冷却或把一次遮挡算成技能熄灭。
            if saved is not None:
                vars(self.plan).update(saved)
            # 确实失焦或换图，保留已送达的计数和冷却。
            self.last=now
            self.hidden(ctx,now)
            if not self.stale:
                incidents.signal(ctx,"battle",frame=frame,expected="战斗",sent_count=0,
                                 elapsed_ms=int((time.monotonic()-now)*1000))
            self.stale=True
            return True
        self.stale=False
        self.goal,self.last=reason,now
        self.hits=2 if paired else 1
        if not paired:
            self.plan.hidden()
            return True
        if not self.active:
            self.active=True
            ctx.log("进入战斗 · "+reason+" · 单人简化")
        if action not in BASE:
            return True
        phase=ctx.phase
        self.accepted=frame
        self.pending=action
        sent=ctx.delivered
        ctx.phase=PHASE
        try:
            if not self.authorize(ctx,frame) or ctx._watch.busy(BASE[action]):
                raise screen_guard.CombatChanged("玩家正在操作，等新一帧")
            try:
                duel.send(ctx,action)
            finally:
                # 实际送达与后续松手分开计数。即使后继异常，也不能把这次动作当作未发。
                if ctx.delivered==sent+1:
                    self.actions+=1
            if ctx.delivered!=sent+1:
                incidents.signal(ctx,"blocked",expected="战斗",sent_count=max(0,ctx.delivered-sent))
                raise RuntimeError("独立战斗没有唯一送达回执，未补发旧动作")
            if self.actions==1 or action!="strike" or self.actions%12==0:
                name={"strike":"普攻","skill":"技能","ultimate":"绝技","parry":"化解","dodge":"闪避"}
                ctx.log(f"出招 {self.actions} · "+name[action])
        except screen_guard.CombatChanged as error:
            if ctx.delivered!=sent:
                incidents.signal(ctx,"battle",error=error,expected="战斗",sent_count=max(0,ctx.delivered-sent))
                raise RuntimeError("独立战斗按键已送达，结果未核实，已停止出招") from error
            if now>=self.notice:
                self.notice=now+3.
                ctx.log("画面变化，正在重新识别")
            vars(self.plan).update(saved)
            self.hidden(ctx,now)
        finally:
            self.accepted=None
            self.pending=""
            ctx.phase=phase
            ctx._watch.discard()
        return True


def verify(ctx,frame,code=None):
    """输入护栏只接受本轮工具持有的原始凭据，不能靠任务名称或旧图授权。"""
    fight=vars(ctx).get("_tool_fight")
    if type(fight) is not Fight or not fight.authorize(ctx,frame,code):
        raise screen_guard.CombatChanged("当前不再满足自动战斗条件")
    return fight
