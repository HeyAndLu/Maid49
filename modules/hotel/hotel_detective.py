"""旅馆侦探。用画面里的六格弹药和下方能量条决定 E 的按法，普攻、绝技沿用公共规划。"""
from dataclasses import dataclass,replace
from functools import lru_cache
import cv2
import numpy as np
from modules.control.vision import position
from modules.combat import battle_hud as hud
from modules.combat.rotation import GAPS
from modules.hotel import hotel_vision as vision
from modules.hotel.hotel_gauges import fire_label


# 1080p 实机海基：首颗中心约 (811,966)，末颗约 (900,966)，六格共宽 108。
# 下方细能量槽与血条相隔约 21 像素。靠同一排 E 键帽或斜格阵列定位，不看单个亮点。
AMMO=(802,959,910,974)


@lru_cache(maxsize=1)
def stencil():
    """把斜格和两格间隙做成同一行模板，避免将大面积白光算作满弹。"""
    y,x=np.ogrid[-7:8,-9:9]
    pattern=((abs(x+y)<=3)&(abs(x-y)<=12)).astype('uint8')
    stamp=np.tile(pattern,(1,6))
    stamp.setflags(write=False)
    return stamp


def shots(frame,anchor):
    """在当前全局容差内对齐整排。取六个斜形内芯与两侧的对比度，逐格判断最后一颗是否真的点亮。"""
    l,t,r,b=position.expand(AMMO)
    ink=cv2.inRange(frame[t:b,l:r],(178,152,153),(255,255,255))
    pattern=stencil()
    if ink.shape[0]<pattern.shape[0] or ink.shape[1]<pattern.shape[1]:
        return None,anchor
    peaks=cv2.matchTemplate(ink,pattern,cv2.TM_CCOEFF_NORMED)
    _,quality,_,(x,y)=cv2.minMaxLoc(peaks)
    delta=l+x-AMMO[0],t+y-AMMO[1]
    # 只亮几颗时，重复图案可能对齐到相邻格。此时用同一栏的 E 键帽分辨列首。
    if anchor is not None and (quality<.55 or abs(delta[0]-anchor[0])>8 or abs(delta[1]-anchor[1])>6):
        ax,ay=AMMO[0]+anchor[0]-l,AMMO[1]+anchor[1]-t
        x0,y0=max(0,ax-4),max(0,ay-4)
        small=peaks[y0:ay+5,x0:ax+5]
        if small.size:
            _,local,_,(u,v)=cv2.minMaxLoc(small)
            # 键帽只能用来在相似候选中消歧，不能用它旁边的弱图案盖掉独立定位的整排亮弹。
            if local>=quality-.035 or quality<.55 and local>=.20:
                quality=local
                x,y=x0+u,y0+v
                delta=l+x-AMMO[0],t+y-AMMO[1]
    if quality<.20:
        return None,anchor
    area=ink[y:y+15,x:x+108]>0
    slots=(area&(pattern>0)).reshape(15,6,18).sum(axis=(0,2))
    gaps=(area&(pattern==0)).reshape(15,6,18).sum(axis=(0,2))
    lit=(slots>=34)&(gaps<=slots*1.45)
    count=int(lit.sum())
    if count and lit[:count].all() and (count==6 or anchor is not None):
        return count,delta if quality>=.55 else anchor
    return None,anchor


def energy(frame,delta):
    """槽右端也连续充满才算满条。键帽或弹药已定位时复用位移，缺图才走共享条形定位。"""
    if delta is not None:
        rect=position.shift((799,978,1121,990),*delta)
        if rect:
            l,t,r,b=rect
            band=frame[t:b,l:r]
            bright=cv2.inRange(band,(140,98,98),(255,255,255))>0
            # 条芯跨多行。使用同时贯穿左中右的行，连到末端；下缘生命栏和短促扫光不能补齐空条。
            rows=bright[:,:46].sum(1)>=36
            if 2<=int(rows.sum())<=10:
                line=bright[rows].mean(axis=0)>=.5
                # 对齐共享资源条判据，填平细小字缝；不让分离的右端反光替中间空槽补长度。
                joined=cv2.morphologyEx(line.astype('uint8')[None,:],cv2.MORPH_CLOSE,np.ones((1,7),'uint8'))[0]
                dark=np.flatnonzero(joined==0)
                length=int(dark[0]) if dark.size else len(joined)
                if length>=len(joined)*.985 and line[-9:].sum()>=5:
                    return True
                if line[:24].mean()>.75 and line[-12:].sum()<4:
                    return False
    return hud.resource_full(frame)


def empty_gauge(frame,delta):
    """只给已发出的长 E 补证。左右和中间都有空槽、上下有边缘，才记为清空。"""
    if delta is None:
        return False
    # 辉煌岁月 I 第二房，斜弹格下面为深蓝色势能槽。避开两端斜角，按弹列或键帽定位。
    # 退场、蓝色背景与只剩一小段的亮条都不能代替可见的完整槽底。
    rect=position.shift((805,973,1115,994),*delta)
    if not rect:
        return False
    l,t,r,b=rect
    tile=frame[t:b,l:r].astype('int16')
    blue,green,red=cv2.split(tile)
    navy=(blue>=16)&(blue<112)&(blue>red+4)&(blue>green+2)&(green<86)&(red<90)
    interior=navy[5:17]
    core=(interior.mean(1)>.86)&(interior[:,:28].mean(1)>.8)&(interior[:,-28:].mean(1)>.8)
    centers=np.flatnonzero(core[:-2]&core[1:-1]&core[2:])+6
    if not centers.size:
        return False
    y=int(centers[np.argmin(abs(centers-10))])
    contrast=(np.abs(tile-tile[y]).max(2)>16).mean(1)>.65
    return bool(contrast[:y-3].any() and contrast[y+4:].any())


@dataclass(frozen=True)
class Resources:
    bullets:int|None
    charged:bool|None
    offset:tuple[int,int]|None=None

    def summary(self):
        rounds='待辨' if self.bullets is None else str(self.bullets)+'/6'
        bar='待辨' if self.charged is None else '满' if self.charged else '未满'
        return f'子弹 {rounds} · 能量 {bar}'


@vision.frame_value
def resources(frame):
    """锁定一次战斗帧，不用上一次的弹量，也不要求 Q 图标同时识别。"""
    bullets,delta=shots(frame,fire_label(frame))
    return Resources(bullets,energy(frame,delta),delta)


class DetectiveCombo:
    """每个决策帧只看实际资源。满能量长按优先，满弹短按，其余普攻补弹。"""

    mode='满弹短 E · 满能量长 E'

    def __init__(self):
        self.reading=Resources(None,None)
        self.next_skill=0.
        self.next_action=0.
        self.waiting=None
        self.partial=False

    def observe(self,ctx,index,frame):
        """出招只使用当前战斗帧。上一笔动作的回读不会阻塞下一次决策。"""
        self.reading=resources(frame)
        self.follow(ctx,index,self.reading,frame,'后继战斗帧')
        return self.reading

    def follow(self,ctx,index,after,frame,source):
        """观测只更新日志，不把持键期间的画面作为下一次操作依据。"""
        if not self.waiting:
            return
        move,begin=self.waiting
        if move=='charge_skill':
            # 能量是清空，不是仅降低。未满只作过程记录，下一张自然战斗图仍可补证。
            if after.charged is True:
                return
            if not empty_gauge(frame,after.offset):
                if after.charged is False and not self.partial:
                    self.partial=True
                    self.trace(ctx,index,'长按后未满',begin+' → 未见完整空槽 · '+source)
                return
            self.waiting=None
            self.trace(ctx,index,'长按后清空',begin+' → 能量已清空 · '+source)
        elif after.bullets is not None and after.bullets<6:
            self.waiting=None
            self.trace(ctx,index,'短按后回落',begin+' → '+after.summary()+' · '+source)

    def held_view(self,ctx,index,frame):
        """释放后复用最后一张仍在战斗的持键图。没有新取图、按键、等待或回退。"""
        if self.waiting and self.waiting[0]=='charge_skill':
            self.follow(ctx,index,resources(frame),frame,'持键末帧')

    def can_charge(self,now):
        """只有本拍能长按时才让其他普通动作让位。"""
        return bool(self.reading.charged and now>=max(self.next_skill,self.next_action))

    def choose(self,plan,sight,now,*,filler):
        """只让新处决抢占。短 E 无需另一张图里 Q 也可辨，长 E 不依赖满弹或专属卡。"""
        if sight.cue and (sight.cue!=plan.held or now-plan.last.get(sight.cue,-10.)<.38):
            return plan.choose(replace(sight,skill=None),now)
        if now<self.next_action:
            return ''
        if not filler and now>=self.next_skill:
            if self.can_charge(now):
                return 'charge_skill'
            if self.reading.bullets==6:
                plan.quiet=0 if sight.cue else plan.quiet+1
                if plan.quiet>=2:
                    plan.held=''
                plan.last['skill']=now
                return 'skill'
        # Q 仍按公共就绪和去重处理。任何情况下都不能由公共亮态绕过弹量规则。
        return plan.choose(replace(sight,skill=None),now)

    def trace(self,ctx,index,action,begin):
        """出手与回落分别记，避免把一次按键送达当成已命中。"""
        from modules.recovery import run_trace
        result=f'{action} E · {begin}'
        run_trace.event(ctx,'流程',{'具体阶段':f'第{index}房 · 侦探技能','检查结果':result})

    def close_observation(self,ctx,index):
        """新技能或本段结束前保留上一笔回读状态，没看见回落就不写成生效。"""
        if self.waiting:
            move,begin=self.waiting
            self.waiting=None
            outcome='未见完整空槽' if move=='charge_skill' else '本段未观察到回落'
            self.trace(ctx,index,'未核实长按' if move=='charge_skill' else '未核实短按',begin+' · '+outcome)

    def held(self,ctx,index,now,seconds,reason,complete):
        """长按实际送达后单记持键和释放原因，提示打断绝不按完整长按计数。"""
        self.next_action=now+GAPS['strike']
        self.next_skill=now+.95
        self.close_observation(ctx,index)
        self.partial=False
        self.waiting=('charge_skill',self.reading.summary()) if complete else None
        elapsed='时长未明' if seconds is None else f'{seconds:.3f} 秒'
        result=f'{self.reading.summary()} · {elapsed} · {reason if seconds is not None else "中断"}'
        self.trace(ctx,index,'长按' if complete else '提前松开',result)
        ctx.log(f'第{index}房 · 侦探 长按 E · {result}')

    def delivered(self,ctx,index,move,now):
        """送达后给动作留出衔接时间。画面持续满格时仍能再试，不等漏掉的回落帧。"""
        self.next_action=now+GAPS.get(move,0.)
        if move!='skill':
            return
        self.next_skill=now+.70
        self.close_observation(ctx,index)
        self.waiting=move,self.reading.summary()
        self.trace(ctx,index,'短按',self.waiting[1])
        ctx.log(f'第{index}房 · 侦探 {self.waiting[1]} · 短按 E 已送达')
