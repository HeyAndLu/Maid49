"""独立自动战斗。玩家负责进战和离场，助手仅在目标和战斗栏同时可见时出招。"""
import re
import time

import cv2
import numpy as np

import desktop
import vision
from devtools import battle_hud as hud,duel,screen_guard,story_skip


PHASE="combat_tool"
# 国服 1080p 右侧简化提示有长短两种排版，各有一组紧贴文字的补读框。
MODES=(duel.SIMPLE,(1808,490,1888,528),(1740,490,1830,528),(1744,489,1831,530))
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


def possible(ctx):
    """待命时只取两块可能出现目标的区域，避免玩家跑图时反复读整屏。局部命中本身不能授权出招。"""
    if crossed(ctx._strip((42,259,65,283),(23,24))):
        return True
    # 只看首领血条起点前 32 列。主判定要求至少五列连续亮色，此处用三列留出一帧余量。
    band=ctx._strip((672,75,704,83),(32,8))
    return bool(((band.min(2)>=145).sum(0)>=3).sum()>=3)


def objective(frame):
    """独立核对左侧未完成的敌人计数。实机剧情战即使没有计时、首领已空血仍显示红色交叉剑。"""
    # 图标中心 (53,271)，限定红色笔画。只在命中时读左侧六个字及后面的数字，不读取正文。
    icon=frame[259:283,42:65]
    if not crossed(icon):
        return False
    # 兼容一位或两位总数、不同宽度的冒号和空格。三个框均从实际目标行裁出。
    boxes=((75,252,265,289),duel.OBJECTIVE,(78,255,257,286))
    for text in duel.read(frame,boxes):
        value=re.fullmatch(r"击败所有敌人[:;；]?(\d{1,2})/(\d{1,2})",text)
        if value and 0<=int(value[1])<int(value[2])<=99:
            return True
    return False


def target(frame):
    """首领有血条即可据此验入，混战和小怪使用独立的未完成目标。均须再通过简化及角色状态。"""
    # 顶部白条以 x=672 为起点，排除场景里的通栏高光。实机只剩杂兵时不能要求这条仍非空。
    if hud._progress(frame,75,83,672,1248,cutoff=152,margin=6,gap=8) is not None:
        return "首领"
    return "击败所有敌人" if objective(frame) else ""


def skills(frame,mode):
    """剧情战的提示与技能组一起向左偏移约 58 像素。直接在两个实测位置切片。"""
    return duel.ready(frame,offset=(-58,5) if mode and mode[0][0]<1800 else (0,0))


def clear(frame):
    """中央弹框、教学或跳过按钮出现即交回角色，等待下一张真实战斗画面。"""
    if frame is None or story_skip.shown(frame) or vision.lesson_card(frame):
        return False
    try:
        vision.check_timed_panel(frame)
    except vision.ResourcePrompt:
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
        self.sample=None
        self.changed=0.
        self.probe=0.
        self.active=False
        self.hits=0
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
        tile=cv2.cvtColor(frame[280:800:12,600:1320:12],cv2.COLOR_BGR2GRAY)
        if self.sample is None or cv2.countNonZero(cv2.absdiff(tile,self.sample))>12:
            self.sample=tile
            self.changed=now
        return now-self.changed<.75

    def observe(self,frame,now):
        """当前帧自有战斗提示和自身状态均可信才读敌人。缺一帧就撤销当前动作。"""
        if not clear(frame):
            return ""
        hero=hud.active(frame)
        life=hud.player_hp(frame)
        if not hero and life is None:
            return ""
        if self.mode is None or not duel.similar(frame,*self.mode):
            if now<self.probe:
                return ""
            self.probe=now+.20
            labels=duel.read(frame,MODES)
            if "经典模式" in labels or "简化模式" not in labels:
                return ""
            box=MODES[labels.index("简化模式")]
            self.mode=(box,duel.detail(frame,box))
        return target(frame) if self.moving(frame,now) else ""

    def authorize(self,ctx,frame,code=None):
        """临按时核对战斗按键、原始帧、有效开关和窗口身份，过期仅丢弃这个动作。"""
        return (self.ready(ctx,committing=code is not None) and ctx.phase==PHASE and frame is self.accepted and frame is ctx._frame
                and not frame.flags.writeable and self.active and self.pending in BASE
                and (code is None or BASE[self.pending]==code))

    def confirm(self,ctx,proof):
        """游戏随时可能弹暂停层。临按前用全新的图核对入战标志和仍在场的敌人。"""
        if not self.authorize(ctx,proof.frame):
            return False
        frame=story_skip._pixels(ctx)
        if not clear(frame) or self.mode is None or not duel.similar(frame,*self.mode):
            return False
        return (bool(hud.active(frame) or hud.player_hp(frame) is not None) and bool(target(frame))
                and self.moving(frame,time.monotonic()) and self.authorize(ctx,proof.frame))

    def hidden(self,ctx,now):
        """第一帧无效立刻停招，短暂动画后重新验入，连续五秒未见敌人则清空整场策略。"""
        self.hits=0
        if self.last and now-self.last>=5.:
            if self.active:
                ctx.log(f"已松手 · 本轮出招 {self.actions} 次，等下一场")
            # 卡在实战画面时不能靠重建状态重新获得出招资格。静止判断一直保留到画面变化。
            sample,changed=self.sample,self.changed
            self.reset()
            self.sample,self.changed=sample,changed

    def decide(self,frame,now):
        """优先响应推荐的化解和闪避，空窗期间根据技能图标穿插普攻。不派发通用交互键。"""
        skill,ultimate=skills(frame,self.mode)
        cue=duel.prompt(frame)
        return self.plan.choose(duel.Sight(cue if cue in BASE else "",skill,ultimate),now)

    def tick(self,ctx):
        """单帧最多发一个短按。外部关闭、切窗、玩家正在按键、画面不明均不补发旧指令。"""
        now=time.monotonic()
        if vars(ctx).get("_tool_fight") is not self:
            self.reset()
        ctx._tool_fight=self
        if not self.ready(ctx) or ctx._watch.busy():
            self.hidden(ctx,now)
            return False
        if not self.active and not self.hits and not possible(ctx):
            return False
        frame=story_skip._get_frame(ctx)
        reason=self.observe(frame,now)
        if not reason:
            self.hidden(ctx,now)
            return False
        self.hits=self.hits+1 if now-self.last<.42 else 1
        self.last=now
        if self.hits<2 and not self.active:
            return True
        if not self.active:
            ctx.log("进入战斗 · "+reason+" · 单人简化")
            self.active=True
        # 策略更新了冷却，但玩家输入或角色退场可能否决这一招。撤销时一并还原未发送的决策。
        saved={k:v.copy() if type(v) in (dict,set,list) else v for k,v in vars(self.plan).items()}
        action=self.decide(frame,now)
        # 根据本机实际采集及判定耗时估计单帧有效期，仍保留副本相同的 360 毫秒上限。
        screen_guard.fight_age(ctx,time.monotonic()-now)
        if action not in BASE:
            return True
        phase=ctx.phase
        self.accepted=frame
        self.pending=action
        ctx.phase=PHASE
        try:
            if not self.authorize(ctx,frame) or ctx._watch.busy(BASE[action]):
                raise screen_guard.CombatChanged("玩家正在操作，等新一帧")
            duel.send(ctx,action)
            self.actions+=1
            if self.actions==1 or action!="strike" or self.actions%12==0:
                name={"strike":"普攻","skill":"技能","ultimate":"绝技","parry":"化解","dodge":"闪避"}
                ctx.log(f"出招 {self.actions} · "+name[action])
        except screen_guard.CombatChanged:
            if now>=self.notice:
                self.notice=now+3.
                ctx.log("画面变化，正在重新识别")
            vars(self.plan).update(saved)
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
