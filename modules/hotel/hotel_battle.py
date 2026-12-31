"""旅馆固定主控战斗。没有普通换人、自动领奖、再战、吃药或复苏入口。"""
from modules.hotel import hotel_layout as layout
from modules.hotel import hotel_pointer
from collections import Counter
from dataclasses import replace
import time
import weakref
import re
from modules.control import desktop
from modules.hotel import hotel_vision as vision
from modules.combat import combat_tool
from modules.combat import duel
from modules.combat import battle_hud as hud
from modules.control import screen_guard
from modules.control.evidence import DefensePriority
from modules.recovery import incidents,retrying
from modules.control.vision import vision as common_vision
from modules.control.vision import position
from modules.hotel.hotel_actions import Action, confirm
from modules.hotel.hotel_session import insist,report
from modules.hotel.hotel_room import first_room, activate, conflicts
from modules.hotel.hotel_support import Wheel,observed_hp,life_bar
from modules.hotel.hotel_routes import DETECTIVES
from modules.hotel.hotel_detective import DetectiveCombo

# 主控出招及战斗红环专用 F。普通交互、沙漏和换人不借战斗字形发键。
NAMES={'strike':'普攻','skill':'技能','ultimate':'绝技','parry':'化解','dodge':'闪避','interact':'红圈 F'}
MODES=combat_tool.MODES
# 旅馆击败数和具名首领任务独立判断。任何一项都不能由未开战的沙漏提示代替。
# 两位数分母在 x279 才结束。完整行保留余量，窄框不能用截断分母否决原文。
COUNTER_FIELDS=((74,249,317,293),(70,246,310,293))
GOALS=(*COUNTER_FIELDS,(71,288,340,326),(73,287,307,325),(74,254,305,290),(74,325,342,365),
       (74,249,322,292))  # 经理和总监双目标完整显示的宽框。

@vision.frame_value
def _visible_skills(frame):
    """同一张只读图只做一次两套布局的技能判断，选招和输入共用这一帧。"""
    e,q=duel.layout_skills(frame,observe_dark=True)
    # 简化界面紧凑布局的完整绝技发光，外环与粒子重合时沿本帧橙槽 E 键补定位。
    if q is None:
        from modules.hotel.hotel_gauges import fire_label
        anchor=fire_label(frame)
        if anchor is not None:
            for _,_,qbox in duel.SKILL_LAYOUTS:
                area=position.shift(qbox,*anchor)
                if area:
                    x,y,r,b=area
                    if duel._ultimate(frame[y:b,x:r]):
                        q=True
                        break
    return e,q


def readiness(frame,mode):
    """两套布局都要检查。模式字不能限制技能框的平移方向。"""
    return _visible_skills(frame)


def fire_skill(frame,skill):
    """灰姑满条时才补认分离的键帽。蓄到一半是真实回落，整条缺失、闪白不解锁已发动作。"""
    from modules.hotel.hotel_gauges import fire_ready,fire_gauge,fire_label
    if not fire_ready(frame):
        width,ink=fire_gauge(frame)
        return False if skill is False or (55<=width<=205 and 50<=ink<=208 and abs(ink-width)<=12) else None
    if skill is not None:
        return skill
    # 绝技后，右下技能亮而 Q 键帽被光效遮住。中央完整 E 字、真实满条和实测亮技能共同放行。
    # 中央提示与右下图标不在同一偏移时，仍在本张判定图分别定位。
    delta=fire_label(frame)
    if delta is not None:
        for _,ebox,_ in duel.SKILL_LAYOUTS:
            rect=position.shift(ebox,*delta)
            if not rect:
                continue
            x,y,r,b=rect
            icon=frame[y:b,x:r]
            if (duel._skill(icon) and (icon.max(axis=2)<140).sum()>=250
                    and (icon[8:-8,8:-8].min(axis=2)>176).sum()>=110):
                return True
    # 满条时 E 圆环一直断开。复用双键帽和各自技能图形，不用单个白点代替 E。
    for offset,_,_ in duel.SKILL_LAYOUTS:
        light,_=duel.ready(frame,offset=offset,observe_dark=True,check_caps=True)
        if light is not None:
            return light
    return None


def prefer_skill(actor,owned):
    """实收专属卡改变两招同时亮起时的顺序，不额外开技能，也不猜测未装备的催化剂。"""
    if actor=='雷可司':
        return '公正裁决' in owned and '雨夜追凶' not in owned
    if actor=='阿芙':
        return '女仆的尝试' in owned and '再看一次烟火' not in owned
    return False


def goal_box(frame,box):
    """击败任务、首领名称和倒计时分别按当前局部锚点换算，不复用绝对位置。"""
    x,y=layout.center(box)
    key='任务首行' if x<560 else '首领名' if y<115 else '倒计时'
    delta=layout.offset(frame,key)
    return layout.shifted(box,delta or (0,0))

def read_goals(frame,boxes):
    """任务 OCR 与对应图形必须取自同一帧。"""
    areas=tuple(goal_box(frame,b) for b in boxes)
    # 上沿宽框有时先越界，保留完整窄框和原下标，不能整组作废。
    valid=[area for area in areas if area]
    if not valid:
        return ('',)*len(areas)
    words=iter(duel.read(frame,valid))
    return tuple(next(words) if area else '' for area in areas)

@vision.frame_value
def sword(frame):
    """独立战斗标志无绑定时只作辅助，必须再有未完成任务或同名证据。"""
    tile=layout.crop(frame,(42,259,65,283),'任务首行')
    return combat_tool.crossed(tile)

@vision.frame_value
def central_prompt(frame):
    """战斗提示同帧读取一次。无重击手法的角色不为每次普攻额外启动重击文字检测。"""
    return duel.prompt(frame,allow_interact=False)


@vision.frame_value
def combat_ring(frame):
    """只匹配实战红环、暗心和 F 字形。钩索、沙漏等普通交互另走房内分派。"""
    return duel.red_f(frame)


def finisher(frame):
    """当前有普通交互行时不借红圈发 F，也不把普通交互遮挡计成处决提示消退。"""
    from modules.hotel.hotel_motion import moving_prompt
    return bool(combat_ring(frame) and not moving_prompt(frame))


@vision.frame_value
def room_prompt(frame):
    """这里只取防御与技能提示，处决在战斗目标核实后独立检查。"""
    # 防御和技能键共用战斗模块的动态提示搜索。重击额外核实本玩法双框。
    signal=central_prompt(frame)
    if signal in ('parry','dodge','skill','ultimate'):
        return signal
    # 没有双行提示也没有动作笔画时不启动文字引擎，独立白剑蓄力检测照常进行。
    import cv2
    l,t,r,b=position.expand((914,710,1005,758))
    bright=cv2.inRange(frame[t:b,l:r],(118,118,118),(255,255,255))
    if cv2.countNonZero(bright)<24:
        return ''
    label=layout.one(frame,('重击','强化重击','强化蓄力'),(914,710,1005,758))
    if not label:
        return ''
    delta=int(label.x-960),int(label.y-734)
    boxes=[layout.shifted(b,delta) for b in ((918,686,1002,721),(925,714,994,752),(930,718,990,752))]
    if all(boxes):
        key,a,b=duel.read(frame,boxes,keycap=True)
        if a==b==label.text and key not in ('Q','E','F'):
            return 'charge'
    return ''

def dual_goal(text):
    """只按实机完整双目标判断。允许引号和全半角变化，不能将任意击败字样当成活怪。"""
    return text.translate(str.maketrans('＆','&','“”「」" '))=='击败经理&总监'

COUNT=re.compile(r'(?:击败|消灭)(?:所有|全部)?(?:敌人|敌方目标|怪物)[:：;；]?(\d{1,2})/(\d{1,2})')


def goal_counts(labels):
    """合并同一帧的完整分子和分母，保留读数冲突以区分正常过场。"""
    return {tuple(map(int,m.groups())) for text in labels if (m:=COUNT.fullmatch(layout.word(text)))}


def count_state(labels):
    """同一帧所有完整分子分母一致且未满才准入。False 明确否决，None 表示没有数字证据。"""
    values=goal_counts(labels)
    if not values:
        return None
    if len(values)!=1:
        return False
    done,total=values.pop()
    return 0<=done<total<=99

@vision.frame_value
def split_goal(frame):
    """只在红剑、击败文字及完整分数同在时补证，保留已满及冲突结果给上层否决。"""
    # 左上的敌人属性盖住“敌人：”。剑标中心 (52,271)，文字从 80 开始，数字起点约 220。
    b,g,r=layout.crop(frame,(38,256,68,286),'任务首行').astype('int16').transpose(2,0,1)
    if ((r>g+42)&(r>b+38)&(r>125)).sum()<35:
        return None
    parts=read_goals(frame,((75,252,165,289),(74,254,166,285),(215,251,304,288),(216,254,298,285)))
    if '击败所有' not in parts[:2] and '消灭所有' not in parts[:2]:
        return None
    return tuple('击败所有敌人'+s for s in parts[2:] if re.fullmatch(r'[0-9]{1,2}/[0-9]{1,2}',s))


def named_goal(labels):
    """具名战斗没有击败数。不再反复尝试切分无数字的任务行。"""
    names={layout.word(t)[2:] for t in labels if re.fullmatch(r'(?:击败|消灭)[一-龥·]{2,14}',layout.word(t))}
    names.difference_update(('所有敌人','所有怪物','所有敌方目标','全部敌人','全部怪物'))
    return names.pop() if len(names)==1 and not goal_counts(labels) else None


@vision.frame_value
def goals(frame):
    """穿门判战和实际出招共用。公共三框、房内多排和分段读数只在本帧合并。"""
    # 当前完整行已明确时，不用其他截断窗口重复投票。动态跟踪仍逐帧读取当前进度。
    full=read_goals(frame,COUNTER_FIELDS)
    pairs=goal_counts(full)
    if len(pairs)==1:
        done,total=next(iter(pairs))
        if 0<=done<=total and total>0 and sword(frame):
            return done<total,True,COUNTER_FIELDS,full,(),done==total
    # 当前行已完整写明双首领时，不再回到多排数字、分段数字和旧版任务裁片。
    dual=tuple(t for t in full if dual_goal(t))
    if not pairs and dual and sword(frame):
        return None,True,COUNTER_FIELDS,full,dual,False
    if named_goal(full) and sword(frame):
        return None,True,COUNTER_FIELDS,full,(),False
    # 完整行无结论才补其他裁边，保留上面两个原读数参与冲突否决。
    extra=tuple(b for b in dict.fromkeys((*GOALS,(66,244,302,295)))
                if b not in COUNTER_FIELDS and goal_box(frame,b) is not None)
    boxes=COUNTER_FIELDS+extra
    labels=full+read_goals(frame,extra)
    crossed=sword(frame)
    # 进度完整行读数清楚时，低分裁片仍可能触发冲突。整行清楚时不再切读半行。
    direct=goal_counts(labels)
    if crossed and len(direct)==1:
        done,total=next(iter(direct))
        if 0<=done<=total and total>0:
            return done<total,True,boxes,labels,(),done==total
    split=split_goal(frame) if crossed and not direct else ()
    # 定位任务行时已经做过局部文字检测，连同漏读后的实际字界一并核对。
    x,y,w,h,pattern=layout.SPECS['任务首行']
    matches=layout.matches(frame,(x-12,y-h,x+w,y+h),pattern,score=.54)
    evidence=labels+tuple(split or ())+tuple(m.text for m in matches if vision.page_score(m.confidence))
    state=count_state(evidence)
    # 弱框单独出现不授权出招，但若完整读出已满或与强框冲突，不能被第一份未满读数盖掉。
    # 弱文字只用于定位，不得推翻已达普通文字标准的实读，完整冲突保留给下一帧。
    all_counts=goal_counts(evidence)
    complete=len(all_counts)==1 and all(0<done==total<=99 for done,total in all_counts)
    if len(all_counts)>1 or any(not 0<=done<total<=99 for done,total in all_counts):
        state=False
    return state,crossed,boxes,evidence,tuple(t for t in evidence if dual_goal(t)),complete


@vision.frame_value
def boss_bar(frame):
    """首领条只给无倒计时的目标判断、重击准备和定期战况显示使用。同帧只取一次。"""
    return hud._progress(frame,75,83,672,1248,cutoff=152,margin=6,gap=8)


@vision.frame_value
def fight_clock(frame):
    """只读本帧上方战斗倒计时。计数满不代表战斗结束，须结合仍在显示的倒计时和化解提示。"""
    return bool(clock_reading(frame)[0])


@vision.frame_value
def clock_reading(frame):
    """时间只作在战证据。返回实际文字和是否由标准时钟栏读得，扩展搜索的命中不强行绑定原位。"""
    def parse(text):
        t=text.replace('：',':').replace(' ','').replace('。','.')
        if re.fullmatch(r'[0-9]{1,2}:[0-5][0-9](?:[.,][0-9]{1,2})?',t) and re.search('[1-9]',t):
            return t
    for raw in duel.read(frame,((929,159,1021,197),(932,163,1017,194))):
        value=parse(raw)
        if value:
            return value,True
    for item in layout.matches(frame,(929,159,1021,197),r'[0-9]{1,2}[:：][0-5][0-9].*'):
        value=parse(item.text)
        if value:
            return value,False
    return None,False


def active_mission(frame):
    """这里只判战斗目标。独立首领条仍由调用方核实，不用红剑或任意一个少数读数代替。"""
    if fight_clock(frame):
        return True
    state,crossed,_,labels,dual,_=goals(frame)
    if state is not None:
        return state
    if not crossed:
        return False
    if dual:
        return True
    goal=named_goal(labels)
    return bool(goal and goal in read_goals(frame,((885,22,1033,65),(823,20,1097,66))))


class Encounter:
    """一个房间的固定主控控制器，模板只在此次实战内存活，任何新房间重新核验。"""
    def __init__(self,ctx,index):
        """绑定主控制器和本次房号，保留一场战斗的计数和短期模板。"""
        self.ctx=ctx
        self.index=index
        self.entered=ctx.journal.begin
        self.entry_row=None
        self.spent=0.
        self.resume_at=None
        self.epoch=ctx.focus_epoch
        from modules.hotel.hotel_strategy import current,holdings
        self.main=current(ctx)
        ctx.hotel_life=None
        self.detective=DetectiveCombo() if self.main.actor in DETECTIVES else None
        self.e_first=(self.main.actor in ('雷可司','阿芙') and prefer_skill(self.main.actor,holdings(ctx.journal)[0]))
        if self.detective:
            ctx.log(f'第{index}房 · 主控 {self.main.actor} · {self.detective.mode}')
        self.wheel=Wheel(ctx,self.main.actor)
        self.wheel.restore(index)
        self.q_block=0.
        # 仅防同一个缓速提示被重复提交。提示一换立即响应，完全消失后释放本次锁。
        self.defense=''
        self.defended_at=0.
        self.quiet_since=0.
        self.charge_latched=False
        self.charge_quiet=0

        # 恢复时轮盘不继承旧冷却。仅由新帧就绪、槽位和当前能量重新评估。
        self.mode=None
        self.goal=None
        self.source=self.noted=''
        self.observed=None
        self.next_gap=self.last_progress=0.
        self.gap_count=self.last_total=0
        self.plan=duel.Planner()
        self.detector=None
        self.sent=Counter()
        # 分开统计真正放行与放行前撤销。计数不储存游戏画面，便于定位低帧下的长空档。
        self.missed_inputs=Counter()
        self.missed_aid=None
        self.missed_charge=False
        self.last_read=0.
        self.last_verified=0.
        self.clock_stamp=self.timer_shape=None
        self.clock_shape=0
        self.decisions=self.thought_ms=0
        self.clock_fast=self.clock_full=self.mode_reused=0
        self.life_hits=self.life_reads=0
        self.clock_fast_time=self.clock_full_time=0.
        self.cue_at=self.skill_at=self.wheel_at=None
        self.visible=0
        self.strike_after_miss=False
        self.engaged=False
        self.reason=''
        self.probe=0.
        # 同房只在失去目标后留一次现场证据。每八秒给出真实血量、条长和支援状态，方便核对消耗和伤害。
        self.next_status=0.
        self.missed=False
        self.gap_reported=False
        self.conflict_reported=False
        self.last_count=None
        self.retry_count=False
        self.changed_count=None
        self.counter_attempt=0

    def alive(self,frame):
        """锁鼠、无遮挡与简化模式仍在时，原战斗可由本帧倒计时补足遮挡的血条。"""
        if not hotel_pointer.locked(self.ctx,frame):
            self.reason='战斗锁鼠暂失'
            return False
        if not hotel_pointer.clear_view(frame):
            self.reason='战斗遮挡'
            return False
        # 防御路径只需确认仍存活，无盾白条清楚时不对同一帧反复识别四组血量数字。盾和残血仍补数值。
        # 已进战且计时器仍在，护盾遮住主角白条无需每次普攻都补读血量。
        # 低血、明确空条、首帧及未清动作仍查数字。协战决策另取当前血量。
        # 已确认本场后，计时条和右侧控件都在就继续。被特效遮住只走局部目标兜底。
        timed=bool(self.entry_seen and self.mode is not None and self.engaged
                   and not self.ctx.journal.pending and self.timer_visible(frame))
        actual=hotel_pointer.mode_location(frame,self.mode) if self.mode else None
        if timed and (actual or any(value is not None for value in _visible_skills(frame))):
            self.mode_reused+=1
            return True
        clock_only=timed and self.visible and life_bar(frame) is None
        life=None if clock_only else observed_hp(frame)
        if life is not None and life<=0:
            self.reason='主控生命值已为零'
            return False
        covered=life is None
        if covered and not timed:
            self.reason='血条与计时器均暂不可见'
            return False
        if timed:
            self.mode_reused+=1
            if covered and not getattr(self,'clock_life_noted',False):
                self.ctx.log(f'第{self.index}房 · 血条遮挡，按实读倒计时继续本场简化战斗')
                self.clock_life_noted=True
            return True
        if actual and position.inside(*layout.center(actual),duel.MODE_AREA):
            return True
        now=time.monotonic()
        if now<self.probe:
            self.reason='未核实简化模式'
            return False
        self.probe=now+.16
        box=duel._mode_box(frame,duel.read(frame,MODES))
        if not box:
            self.reason='未核实简化模式'
            return False
        self.mode=hotel_pointer.mode_sample(frame,box)
        return True

    def mission(self,frame,now,*,observed=None):
        """从本帧红色交叉剑、未完成计数或具名目标识别敌人。首领条空白时也能独立判断。"""
        # 复用单人剧情战的红剑和计数框。具名目标与计数目标分别核实，不强求精英显示倒计时。
        state,crossed,boxes,labels,dual,_=observed if observed is not None else goals(frame)
        if state is not None:
            self.goal=None
            return '未完成击败数' if state else ''
        if crossed and dual:
            return '红剑双目标'
        # 多管血条换层会暂时变黑。当前帧仍有红剑、完整具名目标、简化模式和活动战况时继续出招。
        # 首次进战已由本局沙漏发送，或通过同号原房和同名首领接回。
        if crossed and named_goal(labels):
            return '红剑具名目标'
        prior=self.goal
        if prior is not None and '击败数' not in prior[0] and now-self.last_read<.46:
            # 只复用同一房内刚刚识别的固定文字。数值区、红剑与标题仍须在本帧原位，不能沿用倒计时。
            kind,need_icon,marks=self.goal
            if (not need_icon or crossed) and all(duel.locate(frame,base,mark,previous=box)
                                                  for base,box,mark in marks):
                return kind
        self.goal=None
        def record(kind,boxes,icon=False):
            """把核准依据和局部笔画绑在一起，供同帧看护及紧邻两次普攻复读，返回识别类别。"""
            self.last_read=time.monotonic()
            shifted=tuple(goal_box(frame,b) for b in boxes)
            self.goal=(kind,icon,tuple((base,b,duel.detail(frame,b)) for base,b in zip(boxes,shifted))) if all(shifted) else None
            return kind
        # 有实际完成数或计数冲突时上方已经撤销，不再走同名、缓存或弱读分支。
        title_visible=bool(layout.matches(frame,(823,20,1097,66),r'[一-龥·]{2,15}'))
        clock_visible=bool(layout.matches(frame,(929,159,1021,197),r'[0-9]{1,2}:[0-5][0-9].*'))
        def clean(t):
            """只归一化实际可见的间隔点，保留姓名汉字。"""
            return re.sub('[·•.・]','',t.strip(' <>◇◆✦'))
        titles=((885,22,1033,65),(823,20,1097,66))
        names=read_goals(frame,titles) if title_visible else ()
        matches={clean(t):b for b,t in zip(titles,names) if re.fullmatch(r'[一-龥]{2,13}',clean(t))}
        # 只有完整击败任务与中央姓名相同才走同名分支。红剑或有效时钟任选一项作战斗标志。
        for b,t in zip(boxes,labels):
            name=clean(t[2:])
            if not t.startswith(('击败','消灭')) or name not in matches:
                continue
            if crossed:
                return record('红剑与同名目标',(b,matches[name]),True)
            if clock_visible:
                clocks=read_goals(frame,((929,159,1021,197),(932,163,1017,194)))
                if any(re.fullmatch(r'[0-9]{1,2}:[0-5][0-9](?:[.][0-9]{1,2})?',c) and
                       re.search('[1-9]',c) for c in clocks):
                    return '同名目标和倒计时'
        if crossed:
            # 战斗特效挡住目标后半句时，红剑、击败动词、当前首领文字或防御指示共同证明还在战斗。
            # 仅对本局已登记并且能重新核实简化、主角存活、锁鼠和场地动态的控制器有效。
            verb=(76,252,124,290)
            verbs=read_goals(frame,(verb,(75,254,121,286)))
            if any(t in ('击败','消灭') for t in verbs) or any(t.startswith(('击败','消灭')) for t in labels):
                if matches:
                    return record('红剑击败与首领栏',(verb,next(iter(matches.values()))),True)
                if central_prompt(frame) in ('parry','dodge'):
                    return '红剑击败与即时防御'
        return ''

    def target_counts(self,frame):
        """动态完整行快读。前后倒退、分母突变、越界和多框矛盾均交给下一张真实画面。"""
        offset=getattr(self,'count_offset',None)
        observed=None
        if self.retry_count:
            # 重试不再裁同一个旧框。重找左上任务行的实际字界，按检测框保留完整分母。
            area=layout.expanded(frame,((28,203,363,326),))
            labels=tuple(t.text for t in area.labels if t.bounds and vision.page_score(t.confidence)
                         and position.inside(t.bounds[0],t.y,(70,253,91,292))
                         and COUNT.fullmatch(layout.word(t.text)))
            pairs=goal_counts(labels)
            if len(pairs)==1 and sword(frame):
                done,total=next(iter(pairs))
                observed=(0<=done<total,True,COUNTER_FIELDS,labels,(),0<done==total)
        elif self.engaged and offset is not None and self.epoch==self.ctx.focus_epoch:
            boxes=[layout.shifted(box,offset) for box in COUNTER_FIELDS]
            icon=layout.shifted((42,259,65,283),offset)
            if icon and all(boxes) and combat_tool.crossed(layout.crop(frame,icon)):
                # 同一房短时间内同一行反复出现在决策、临按两处。数字、分隔符和标题分段比对；
                # 任何字符变化、红剑消失、背景遮挡或超过半秒，都走下方原 OCR 和矛盾纠错。
                import cv2
                import numpy as np
                x,y=boxes[0][:2]
                current=cv2.inRange(frame[y+8:y+38,x+3:x+236],(155,155,155),(255,255,255))
                prev=self.count_sample
                if prev is not None and time.monotonic()-prev[0]<.48 and prev[1]==offset and prev[4]==self.last_count:
                    diff=cv2.absdiff(prev[2],current)
                    if (cv2.countNonZero(diff[:,:134])<26 and
                            cv2.countNonZero(diff[:,134:])<=6 and not self.changed_count):
                        return prev[3]
                labels=tuple(duel.read(frame,boxes))
                values=goal_counts(labels)
                dual=tuple(t for t in labels if dual_goal(t))
                if not values and dual:
                    return None,True,COUNTER_FIELDS,labels,dual,False
                if not values and named_goal(labels):
                    return None,True,COUNTER_FIELDS,labels,(),False
                if values:
                    full=len(values)==1 and all(0<a==b<=99 for a,b in values)
                    observed=(count_state(labels),True,COUNTER_FIELDS,labels,(),full)
                    self.count_sample=None
                    if (observed[0] is True and not self.changed_count and len(values)==1
                            and self.last_count in (None,next(iter(values))) and
                            92<=np.count_nonzero(current[:,134:])<=880):
                        self.count_sample=(time.monotonic(),offset,current,observed,next(iter(values)))
        if observed is None:
            observed=goals(frame)
            offset=None
        pairs=goal_counts(observed[3])
        pair=next(iter(pairs)) if len(pairs)==1 else None
        error=observed[0] is False and not observed[-1]
        if pair and not error and self.last_count:
            n,total=pair
            old,limit=self.last_count
            if (n<old or total!=limit) and self.changed_count!=pair:
                # 同房可能真的换波次。第一次反常不采信，另一张完整实图证实后就接受新的计数。
                self.changed_count=pair
                error=True
            else:
                self.changed_count=None
        elif not pair or error:
            self.changed_count=None
        if error:
            self.count_sample=None
            self.count_offset=None
            if not self.retry_count:
                self.ctx._watch.note_block('read',frame,attempt=1,expected='战斗')
                self.ctx.log(f'第{self.index}房击败数不一致 · 上次 {self.last_count} · 本帧 {sorted(pairs)} · 立即换帧扩大区域复读')
            self.retry_count=True
            self.counter_attempt+=1
            return False,observed[1],observed[2],observed[3],(),False
        if pair and observed[0] is not None:
            if self.retry_count:
                self.ctx.log(f'第{self.index}房击败数已复核 {pair[0]}/{pair[1]} · 补读 {self.counter_attempt} 次')
            self.last_count=pair
            self.retry_count=False
            self.counter_attempt=0
        self.count_offset=None
        if observed[1] and ((observed[0] is True and pair) or observed[4] or named_goal(observed[3])):
            self.count_offset=offset if offset is not None else layout.offset(frame,'任务首行')
        return observed

    def timer_texture(self,frame,now):
        """用本场钟标和分钟、冒号笔画跟随实测偏移。临近归零和失配不使用旧形状。"""
        if not self.timer_shape:
            return False
        until,base,head,previous=self.timer_shape
        icon=duel.ANCHORS[0]
        if now<until and (here:=duel.locate(frame,icon,base,previous)):
            aligned=position.shift((933,162,963,191),here[0]-icon[0],here[1]-icon[1])
            if aligned and duel._whole(duel.detail(frame,aligned),head,.82):
                self.timer_shape=(until,base,head,here)
                return True
        return False

    def timer_visible(self,frame):
        """优先比对本场时钟和稳定字形。出入战、遮挡和接近零时才补读实际数字。"""
        # 遮挡补证、当前目标和恢复首拍共用同一张图的结果。换帧、重入立即失效。
        cached=getattr(self,'clock_sample',None)
        if cached and cached[0]() is frame:
            return cached[1]
        value=self.read_timer(frame)
        self.clock_sample=(weakref.ref(frame),value) if not frame.flags.writeable else None
        return value

    def read_timer(self,frame):
        start=time.monotonic()
        # 国服计时行：大字中心 y177。框含分、秒、冒号，不含右侧百分秒。
        box=(933,162,989,191)
        ongoing=self.engaged and self.visible and not self.ctx.journal.pending
        icon=duel.ANCHORS[0]
        prefix=(933,162,963,191)
        if ongoing and self.timer_texture(frame,start):
            self.clock_shape+=1
            self.clock_fast_time+=time.monotonic()-start
            return True
        self.timer_shape=None
        if ongoing and self.clock_stamp is not None:
            at,stamp=self.clock_stamp
            # 仅作快速通路。没通过的画面仍用当前帧识字，不降低原有容差或间隔一帧才出招。
            if start-at<.9 and duel.locate(frame,box,stamp,minimum=.92):
                self.clock_fast+=1
                self.clock_fast_time+=time.monotonic()-start
                return True
        self.clock_stamp=None
        value,direct=clock_reading(frame)
        if ongoing and direct and re.search('[1-9]',re.split('[.,]',value)[0]):
            stamp=duel.detail(frame,box)
            if stamp.std()>3:
                self.clock_stamp=start,stamp
            minute,second=map(int,re.split('[.,]',value)[0].split(':'))
            left=minute*60+second
            if left>2:
                base=duel.detail(frame,icon)
                head=duel.detail(frame,prefix)
                if base.std()>3 and head.std()>3:
                    self.timer_shape=(start+left-2,base,head,icon)
        self.clock_full+=1
        self.clock_full_time+=time.monotonic()-start
        return bool(value)

    def target(self,frame):
        """首领条和任务目标各自是战斗证据，任一缺失不代表战斗结束。返回当前帧是否仍能出招。"""
        now=time.monotonic()
        # 房内、存活、原窗口和简化模式由 allowed 单独核实。倒计时仍在时不能让击败数否决出招。
        if self.timer_visible(frame):
            self.source='战斗倒计时'
            if self.source!=self.noted:
                self.ctx.log(f'第{self.index}房 · 战斗倒计时可见，持续交战')
                self.noted=self.source
            return True
        observed=self.target_counts(frame)
        if observed[0] is False:
            self.goal=None
            self.source=''
            self.reason='击败数已满，等待后继' if observed[-1] else '战斗计数冲突'
            return False
        # 未满计数、红剑双目标或具名任务独立成立，不为同一次出招再扫描首领栏。
        if observed[0] is True or observed[1] and (observed[4] or named_goal(observed[3])):
            self.source=self.mission(frame,now,observed=observed)
            return bool(self.source)
        bar=boss_bar(frame)
        self.source='首领条' if bar is not None else self.mission(frame,now,observed=observed)
        if not self.source:
            self.reason='待核实未完成的战斗目标'
            return False
        if bar is None and self.source!=self.noted:
            self.ctx.log(f'第{self.index}房 · 无首领条 · 本帧目标 {self.source}')
            self.noted=self.source
        return True

    def allowed(self,frame,*,observe=False):
        """首次观察只取样。实际出招只用当前决策帧，同一代次核实动态和目标。"""
        if self.epoch!=self.ctx.focus_epoch or self.ctx.focus_pending.is_set():
            self.reason='前台变化'
            return False
        # 同一张业务图只判一次。未发意图不能跨到下一帧，换窗口和重入会作废。
        if self.observed is not None and self.observed() is frame:
            return hotel_pointer.locked(self.ctx,frame) and self.detector.moving(frame,time.monotonic())
        # 入战、回到同房和已发过门的首次回读不能用简化标志覆盖明确冲突。持续实战不反复读角标。
        if (not self.entry_seen or self.ctx.journal.pending) and conflicts(frame,self.index):
            self.reason='战斗房号或层级与本局不符'
            if not self.conflict_reported:
                self.ctx._watch.note_block('wrong_view',frame,attempt=1,round=self.ctx.journal.rounds)
                self.conflict_reported=True
            return False
        self.conflict_reported=False
        if not self.alive(frame):
            return False
        previous=self.detector.sample
        moving=self.detector.moving(frame,time.monotonic())
        if previous is not None and self.detector.sample is not previous:
            self.await_motion=False
        if not moving or self.await_motion and not (observe and previous is None):
            self.reason='战斗画面静止'
            return False
        ok=self.target(frame)
        self.observed=weakref.ref(frame) if ok and not self.await_motion and not frame.flags.writeable else None
        return ok

    def decision(self,name,code):
        """一个已通过动态战斗判断的真实画面只对应一次按键。输入层只比对原对象和窗口，不再截第二张图。"""
        ctx=self.ctx
        image=ctx._frame
        self.decisions+=1
        picked=time.monotonic()
        self.thought_ms+=round(max(0,picked-ctx.last_frame)*1000)
        # 仅给耗时较长的帧记分段，日志不参与放行。
        if picked-ctx.last_frame>=.19:
            from modules.recovery import run_trace
            a=max(ctx.last_frame,self.cue_at or picked)
            b=max(a,self.skill_at or picked)
            c=max(b,self.wheel_at or picked)
            run_trace.event(ctx,'流程',{'具体阶段':f'第{self.index}房 · 选招耗时',
                '检查结果':f'在战判断 {(a-ctx.last_frame)*1000:.1f} · 提示 {(b-a)*1000:.1f} · 技能 {(c-b)*1000:.1f} · 协战及规划 {(picked-c)*1000:.1f} 毫秒'})
        prior=ctx.journal.prior
        sent=ctx.delivered
        def current(f):
            return bool(f is image is ctx._frame is ctx.hotel_last_frame and not image.flags.writeable
                        and self.observed and self.observed() is image and self.engaged
                        and self is ctx.hotel_encounter and self.epoch==ctx.focus_epoch==ctx.frame_epoch
                        and self.entered==ctx.journal.begin and ctx.journal.active and not ctx.journal.pending
                        and prior is ctx.journal.prior and ctx.delivered==sent)
        return Action(name,current,None,code,'实战')

    def report_gap(self,frame,now,*,active,reported_missing):
        """超过约八个普通攻击周期未放行时记下本房的实际阻点。只记录局部任务文字和内部计数。"""
        total=sum(self.sent.values())
        if self.last_total!=total:
            self.gap_reported=False
            self.last_progress=now
            self.last_total=total
            self.gap_count=0
        # 实见绝技特写持续约 3.6 秒。血条和计时器同时隐去只在无控间隔内
        # 按表现动画观察，画面恢复时立即决策。超出四秒仍照常交公共纠错并关联现场。
        transition=self.reason in ('战斗锁鼠暂失','击败数已满，等待后继','血条与计时器均暂不可见')
        # 入场白光中简化图标、血条和倒计时都未出现。无出招、无计时的短过场
        # 使用已有的四秒入场窗口，不提前报卡住。出现战斗证据则立即按原逻辑分派。
        if (not self.engaged and not total and self.reason=='未核实简化模式'
                and now-self.last_verified<4. and (self.ctx.journal.pending or '').startswith('fight_')
                and (now-self.last_progress<1.55 or (not fight_clock(frame) and not life_bar(frame)))):
            return
        # 绝技画面距上一动作 4.06 秒，但控制消失约3秒。分开记录这两段；
        # 从首张无操控帧计演出时间，恢复后按现场立即出招，持续遮挡仍交公共纠错。
        if transition and self.engaged and total:
            if self.transition_at is None:
                self.transition_at=now
            hidden=now-self.transition_at
            if hidden<4. and now-self.last_verified<6. and self.transition_at-self.last_progress<1.55:
                if not self.in_transition and hidden>=.55:
                    self.in_transition=True
                    self.ctx.log(f'第{self.index}房 · 演出或转场中 · {self.reason}')
                return
        elif self.transition_at is not None:
            started=self.transition_at
            self.transition_at=None
            logged=self.in_transition
            self.in_transition=False
            if logged and not self.reason:
                self.ctx.log(f'第{self.index}房 · 演出或转场用时 {now-started:.2f} 秒 · 战斗画面恢复')
                # 仅扣除实际不可操作时段，不掩盖动画前的延迟，也不推迟原有无进展保护。
                self.last_progress+=max(0.,now-max(self.last_progress,started))
        if now-self.last_progress<(4. if transition else 1.55) or now<self.next_gap:
            return
        # 两次判定帧已是「催化剂选择」。只在出招间隔到期且战斗证据消失时
        # 复用本帧的正常后继判断，不让出招诊断抢先。未知页仍立即由公共入口留原图。
        if not active and not self.ctx._watch.held.active:
            from modules.hotel.hotel_pages import offer_overlay
            if offer_overlay(frame) is not None:
                return
        if not self.gap_reported:
            if not reported_missing:
                incidents.signal(self.ctx,'battle',frame=frame,attempt=1,round=self.ctx.journal.rounds)
            self.gap_reported=True
        self.next_gap=now+1.7
        self.gap_count+=1
        from modules.recovery import run_trace
        elapsed=now-self.last_progress
        why=self.reason or self.source
        run_trace.event(self.ctx,'流程',{'具体阶段':f'第{self.index}房 · 出招间隔',
            '实际耗时毫秒':round(elapsed*1000),'检查结果':f'{self.reason or "目标仍可见"} · 防御 {self.defense} · 未发意图 {sum(self.missed_inputs.values())} 次'})
        self.ctx.log(f'第{self.index}房 · 出招间隔 {elapsed:.2f} 秒 · {why}')
        if self.gap_count==1 and self.mode and self.reason=='待核实未完成的战斗目标':
            boxes=((74,249,322,292),(75,252,317,289),(74,288,343,327),(823,20,1097,66),(929,159,1021,197))
            self.ctx.log('战斗目标 · 红剑 '+str(sword(frame))+' · 可读标志数 '+str(sum(bool(t) for t in read_goals(frame,boxes))))

    def saved_refusal(self,error,before):
        """只认公共纠错已保存原图、文字和索引的这一笔战斗拒绝。没有凭据仍照常上报。"""
        ctx=self.ctx
        watch=ctx._watch
        if (type(error) is not screen_guard.CombatChanged or ctx.stop.is_set() or ctx.focus_pending.is_set()
                or watch.held.active or watch.held.channel_failed or watch.release_error is not None
                or ctx.journal.broken):
            return False
        history=getattr(ctx,'run_record',None)
        saved=getattr(history,'_saved_error_frame',None)
        trace=getattr(history,'_trace',None)
        # failure_scene.record 写完现场才把同一令牌交给异常和本轮记录，不沿原因链借用旧图。
        return bool(saved and saved[0] is not None and saved[0] is vars(error).get('_maid_scene_token')
                    and saved[1]==(ctx.phase,ctx.focus_epoch,before,vars(ctx).get('camera_segments',0))
                    and saved[3]==history._scene_seq and history._scene_controller is ctx
                    and trace and not (trace['broken'] or trace['closed'] or trace['lost'])
                    and not getattr(history,'_feedback_warning',False))

    def changed(self,error,before,check=''):
        """向公共看护交还原临按帧。只有确实未发的动态意图可以作废后重判。"""
        ctx=self.ctx
        watch=ctx._watch
        frame=watch.review_frame if watch.review_frame is not None else ctx.hotel_judgment_frame
        delivered=ctx.hotel_sent and ctx.delivered==before+1
        unsent=not ctx.hotel_sent and ctx.delivered==before
        uncertain=ctx._committing or not (delivered or unsent)
        reason='blocked' if uncertain else 'battle' if delivered else 'motion'
        if uncertain or not unsent or not self.saved_refusal(error,before):
            watch.note_block(reason,frame,error,delivery_unknown=uncertain)
        if (uncertain or ctx.stop.is_set() or watch.held.active or watch.held.channel_failed
                or watch.release_error is not None or ctx.journal.broken):
            raise error
        # 已送达的动作在 finally 记冷却或锁槽。后续只能据新画面决策，不重放原键。
        ctx.check()
        if unsent and check:
            # 只记战斗动作和校验器的固定原因，不把异常原文或屏幕读数写入导出明细。
            from modules.recovery import run_trace
            run_trace.event(ctx,'流程',{'具体阶段':f'第{self.index}房 · 战斗动作未发出','检查结果':check})
        # 拒绝横幅出现在普攻临按被撤销的原图。公共看护先留证，复用原图，不新取帧或重报。
        if (unsent and self.wheel.last_request is not None and frame is not None and self.epoch==ctx.focus_epoch
                and type(error) is not DefensePriority
                and incidents.frame_clear(ctx,frame)):
            self.wheel.read_refusal(frame,reported=True)

    def authorize(self):
        """每段快速战斗前核实原窗口和焦点代次，不重复读取账号。"""
        ctx=self.ctx
        insist(ctx.journal.active and ctx.hotel_window_ok(),'战斗窗口有变化，松手')
        ctx.hotel_checked=time.monotonic()
        ctx.hotel_epoch=ctx.focus_epoch

    def reset_view(self):
        """进入新观察段时抛弃画面推断。保留同房已按技能、长按去重和轮盘真实待核动作。"""
        if self.detector is None or self.epoch!=self.ctx.focus_epoch:
            # 同房短暂退回分流不能刷新冻结计时。真正换代只用新帧重新建立动态证据。
            self.detector=combat_tool.Fight(self.ctx.stop)
            self.await_motion=True
        self.epoch=self.ctx.focus_epoch
        self.mode=self.goal=None
        self.clock_stamp=self.timer_shape=None
        self.noted=self.source=''
        self.observed=None
        self.next_gap=0.
        self.last_progress=time.monotonic()
        self.last_total=sum(self.sent.values())
        self.gap_count=0
        self.gap_reported=self.conflict_reported=False
        self.clock_sample=None
        self.entry_seen=False
        self.in_transition=False
        self.transition_at=None
        self.probe=self.last_read=self.quiet_since=0.
        self.visible=self.charge_quiet=0
        self.strike_after_miss=False
        self.engaged=False
        self.count_offset=None
        self.count_sample=None
        self.reason=''
        self.plan.hidden()
        self.wheel.clear_samples()
        self.last_verified=time.monotonic()

    def tick(self):
        """一张业务图只决策一次，未发送的意图不消耗冷却。"""
        ctx=self.ctx
        self.inactive=None
        now=time.monotonic()
        if self.epoch!=ctx.focus_epoch or ctx.hotel_epoch!=ctx.focus_epoch:
            self.authorize()
            self.reset_view()
            return False
        if now-ctx.hotel_checked>=3.8:
            self.authorize()
            now=time.monotonic()
        frame=ctx._fresh_frame()
        # 战斗用业务帧，外层分派通常只留观察帧。异常时交出这一帧，不回退到入战前的分派图。
        ctx.hotel_last_frame=frame
        self.cue_at=self.skill_at=self.wheel_at=None
        ok=self.allowed(frame,observe=True)
        if (not ok and self.reason=='战斗计数冲突' and self.counter_attempt==1
                and not ctx._watch.held.active and not ctx._committing):
            # 只在业务循环取新图。按键看护内遇到矛盾必须先撤回未发意图，不允许递归抓图。
            ctx.check()
            frame=ctx._fresh_frame()
            ctx.hotel_last_frame=frame
            ok=self.allowed(frame,observe=True)
            now=time.monotonic()
        if ok:
            self.reason=''
        # 首领战开始横幅尚在，第一张有效战斗帧到达时倒计时还未出现。此帧只建立动态基准，
        # 不能把等待战斗开始的时间误报为出招卡住。后续没有变化仍由原冻结与无进展检测处理。
        # 击败数矛盾后立即换帧，倒计时已出现且动态已确认。首次有效帧只计一次，
        # 等待横幅的时间不能导致刚找到目标便退出战斗；后续静帧或间歇误读不延期。
        reported_missing=False
        if (not ok and self.mode and self.reason=='待核实未完成的战斗目标' and not self.missed
                and self.engaged and not ctx._watch.held.active):
            # 首个漏读当帧处理，不等外层复查，也不用后续新图代替。
            from modules.hotel.hotel_pages import offer_overlay
            if offer_overlay(frame) is None:
                self.missed=True
                incidents.signal(ctx,'read',frame=frame,attempt=1,expected='战斗')
                reported_missing=True
        if ok and not self.engaged and not self.entry_seen:
            self.entry_seen=True
            self.last_verified=self.last_progress=time.monotonic()
        else:
            self.report_gap(frame,now,active=ok,reported_missing=reported_missing)
        if not ok:
            self.inactive=weakref.ref(frame)
            self.visible=0
            self.quiet_since=0.
            self.plan.hidden()
            # 结束或演出首帧仍可能留着上一笔协战的拒绝横幅。复用现帧，不阻挡防御。
            if self.wheel.last_request is not None and self.epoch==ctx.focus_epoch:
                self.wheel.read_refusal(frame,reported=reported_missing)
            self.wheel.clear_samples()
            return False
        if self.await_motion:
            # 第一张完整战斗帧同时作为动态基准。此帧只记录观察，下一张真实变化后才结清入战。
            self.visible=1
            return True
        self.visible+=1
        # 已确认同房、动态画面和目标倒计时仍在，短暂遮字后首张可操作新帧直接恢复出招。
        # 首次入战或窗口变化后先恢复动态判断，已确认的本房不再为每次出招另截一帧。
        if self.visible<2 and not (self.engaged and not ctx.journal.pending and self.timer_visible(frame)):
            # 非倒计时分支中，原房突然出现防御信号也尽可能及时响应。
            if self.engaged and now-self.last_verified<.65 and not ctx.journal.pending:
                cue=central_prompt(frame)
                if cue in ('parry','dodge'):
                    self.defend(cue,now)
            return True
        self.last_verified=time.monotonic()
        self.reason=''
        self.missed=False
        if ctx.journal.pending and ctx.journal.pending.startswith(('walk_','side_','back_')):
            # 实测第一扇战斗门往前走即开战，不再展示沙漏或房间进度。
            from modules.hotel.hotel_doors import FIGHTS
            _,previous,label=ctx.journal.pending.split('_',2)
            insist(label in FIGHTS and int(previous)+1==self.index,'战斗门与房序不符')
            confirm(ctx,ctx.journal.pending,'穿门直接开战 · 第'+str(self.index)+'房待战后复核')
            # 已确认新房的首帧就结束过门计时，不能让整段战斗耗时混进寻路总时长。
            from modules.hotel.hotel_doors import log_passage
            log_passage(ctx,self.index-1,'已核穿门进战')
            return True
        if ctx.journal.pending in ('rematch_'+str(self.index),'fight_'+str(self.index),'zone_'+str(self.index)):
            confirm(ctx,ctx.journal.pending,'第'+str(self.index)+'房 · 已进入战斗')
            return True
        j=ctx.journal
        insist(j.pending is None,'未知战斗前置状态')
        # 四百多次普攻。只在同局首次入战或实际回执换行时检查原门与房序；
        # 伤害、协战、计时器、输入前的当前战斗画面仍按本帧判定。
        if j.prior is not self.entry_row:
            from modules.hotel.hotel_checkout import restored_candidate
            if restored_candidate(j.prior)==self.index:
                j.record('观察','battle_resume_'+str(self.index),'同房恢复 '+str(j.prior['n']))
                self.entry_row=j.prior
                return True
            if (j.prior or {}).get('step','').startswith(('walk_','side_','back_','zone_')):
                from modules.hotel.hotel_doors import door_arrival,FIGHTS,log_passage
                from modules.hotel.hotel_checkout import battle_room
                if not battle_room(j.prior):
                    insist(door_arrival(j.prior,FIGHTS)==self.index,'战斗门后继与当前房序不符')
                    j.record('观察','battle_entry_'+str(self.index),'关联过门 '+str(j.prior['n']))
                    log_passage(ctx,self.index-1,'延迟见战斗目标')
                    self.entry_row=j.prior
                    return True
            self.entry_row=j.prior
        self.engaged=True
        self.cue_at=time.monotonic()
        cue=room_prompt(frame) if self.main.actor=='厄什栗' else central_prompt(frame)
        # 出现化解或闪避提示时优先交给防御处理，避免继续普攻错过响应。
        # 剧情单人战规划器的同提示滞留阈值为 0.38 秒。已响应过的旧提示不能永久占住主控。
        if cue in ('parry','dodge'):
            self.quiet_since=0.
            if cue!=self.defense or now-self.defended_at<.38:
                self.defend(cue,now)
                return True
        elif self.defense:
            if not self.quiet_since:
                self.quiet_since=now
            # 约半个普攻周期消除图标闪动。连续两次敌人提示不同则无需等待。
            if now-self.quiet_since<.10:
                return True
            self.defense=''
        # 防御优先。只在非防御帧处理较慢的协战血量、技能和调试输出。
        # 临按时橙条降落，连续取消两次 E 和一次 Q。已确定未发且画面
        # 仍在战斗时，让一拍给普通攻击，保持攻势。只持续到下一次规划，不改变技能冷却。
        self.skill_at=time.monotonic()
        filler,self.strike_after_miss=self.strike_after_miss,False
        if self.detective:
            # 本帧资源是侦探唯一的 E 依据，枪形图标可以一直亮，不表示已满弹。
            self.detective.observe(ctx,self.index,frame)
            skill=None
            # E 由资源独立判定。仅等候绝技暗态时才需要配对，平时只寻找 Q 光环。
            if filler:
                ultimate=None
            elif (1,'ultimate') in self.plan.used:
                ultimate=readiness(frame,self.mode)[1]
            else:
                ultimate=duel.layout_skills(frame,only_q=True,observe_dark=True)[1]
        elif filler:
            skill=ultimate=None
        else:
            skill,ultimate=readiness(frame,self.mode)
            if self.main.actor=='厄什栗':
                skill=fire_skill(frame,skill)
        # 协战或重击占用这次出手机会时，也要保留本帧真正观察到的冷却边沿。
        for key,state in (('skill',skill),('ultimate',ultimate)):
            if state is False:
                self.plan.used.discard((1,key))

        self.wheel_at=time.monotonic()
        self.wheel.observe(frame)
        if now>=self.next_status:
            self.next_status=now+8
            life=round(self.wheel.life[-1],3) if self.wheel.life else None
            bar=boss_bar(frame)
            ratio=round(bar,3) if bar is not None else None
            pending=sorted(self.wheel.waiting)
            extra=''
            if self.main.actor=='厄什栗':
                from modules.hotel.hotel_gauges import fire_gauge
                extra=f' · 橙条 {fire_gauge(frame)} · E {skill} · Q {ultimate}'
            elif self.detective:
                extra=f' · {self.main.actor} · {self.detective.reading.summary()} · Q {ultimate}'
            from modules.recovery import run_trace
            run_trace.event(ctx,'流程',{'具体阶段':f'第{self.index}房 · 战况',
                '检查结果':f'生命 {life} · 首领条 {ratio} · 蓝区 {self.wheel.blue} · 待回读 {pending} · 发出 {dict(self.sent)}{extra}'})
            status=[f'第{self.index}房',f'已出招 {sum(self.sent.values())} 次']
            if life is not None:
                status.append(f'生命 {life:.0%}')
            if ratio is not None:
                status.append(f'首领血量 {ratio:.0%}')
            ctx.log(' · '.join(status))
        # 外圈可能亮起而中央文字尚未出现。只对厄什栗和专属白剑格启用。
        # 锁定战斗目标、按键托管、低血救急和防御提示仍然优先。旧闪标不可向下一帧传递。
        if not cue and self.main.actor=='厄什栗':
            from modules.hotel.hotel_gauges import charge_mark
            if charge_mark(frame,self.mode):
                cue='charge'

        if cue!='charge':
            self.charge_quiet+=1
            if self.charge_quiet>=3:
                self.charge_latched=False
        else:
            self.charge_quiet=0
        if self.main.actor=='厄什栗':
            # 淬火期间再按会提前收尾。Q 实际持续亮起逾百秒，不能因没采到灭灯帧锁整房。
            # 已过本角色原有的淬火保护期且实见亮态才重新参与决策，沿用这一拍的实测结果。
            if ultimate and now<self.q_block:
                ultimate=None
            elif ultimate and self.q_block and (1,'ultimate') in self.plan.used:
                self.plan.used.discard((1,'ultimate'))
                self.q_block=0.
                ctx.log(f'第{self.index}房 · 淬火保护结束，绝技仍亮，重新参与判断')
        aid=self.wheel.candidate(frame)
        urgent=self.wheel.urgent(frame,aid)
        # 只有本房已实战、无需防御或救急才考虑红圈 F。没观察红圈的帧不能解锁同一提示。
        checked=not urgent and cue not in ('parry','dodge') and not j.pending and j.prior is self.entry_row
        showing=bool(checked and combat_ring(frame))
        finish=bool(showing and self.plan.held!='interact' and now-self.plan.last.get('interact',-10)>1.
                    and finisher(frame))
        if finish:
            from modules.hotel.hotel_checkout import battle_room
            finish=battle_room(j.prior)==self.index
        # 同一提示留在屏幕上时不影响其他技能，只有首个可响应的红圈先出手。
        last_aid,self.missed_aid=self.missed_aid,None
        last_charge,self.missed_charge=self.missed_charge,False
        failures=last_aid[2] if last_aid and last_aid[:2]==(aid,urgent) else 0
        charge=self.main.actor=='厄什栗' and cue=='charge' and not self.charge_latched and not last_charge
        if (not finish and aid and (urgent or not filler) and cue not in ('parry','dodge') and failures<(2 if urgent else 1)
                and (urgent or not charge and not (self.detective and self.detective.can_charge(time.monotonic())))):
            self.assist(aid,now)
            if not ctx.hotel_sent:
                self.missed_inputs['协战 · 原帧或输入状态变化']+=1
                ctx.log(f'第{self.index}房 · 未发 协战{aid.slot}，按新图继续')
                self.missed_aid=(aid,urgent,failures+1)
                if not urgent:
                    self.strike_after_miss=True
            return True
        if not finish and charge and not urgent and not filler:
            self.try_charge(now)
            return True
        # 只复制规划器会原地写入的两个小集合。未送出的意图不消耗技能冷却，避免每次普攻深拷贝。
        plan=replace(self.plan,last=self.plan.last.copy(),used=self.plan.used.copy())
        # 中央推荐不能替代按钮就绪，未知也不能把同一图标当成重新亮起。
        # 防御和救急优先的帧没看过红圈，不能算一次消退；同一红圈持续时也不压住其他出招。
        ring_held=plan.held=='interact' and (not checked or showing)
        sight=duel.Sight('interact' if finish or ring_held else '',skill,ultimate,slot=1)
        if self.detective:
            move=self.detective.choose(plan,sight,time.monotonic(),filler=filler)
            if move=='charge_skill':
                self.try_charge(now,skill=True)
                return True
        elif self.e_first and skill and ultimate:
            # 复用公共规划器的冷却和去重，E 暂不可用时不压住已就绪的 Q。
            trial=replace(plan,last=plan.last.copy(),used=plan.used.copy())
            if trial.choose(replace(sight,ultimate=None),now)=='skill':
                plan,move=trial,'skill'
            else:
                move=plan.choose(sight,now)
        else:
            move=plan.choose(sight,now)
        if move not in NAMES:
            self.plan=plan
            return True
        # 选招已经使用本轮目标、红圈、冷却、技能和防御信息，不再换帧后重复决策。
        code=desktop.KEYS['interact'] if move=='interact' else combat_tool.BASE[move]
        action=self.decision('battle_'+move,code)
        ctx.hotel_action=action
        ctx.phase=action.phase
        ctx.hotel_sent=False
        before=ctx.delivered
        try:
            if ctx._watch.busy(action.code):
                raise screen_guard.CombatChanged('按键占用')
            duel.send(ctx,move)
        except (screen_guard.CombatChanged,retrying.FrameChanged) as error:
            self.changed(error,before,NAMES[move]+' · 原帧或输入状态变化')
            if not ctx.hotel_sent:
                self.missed_inputs[move+' 帧或输入状态变化']+=1
                self.strike_after_miss=move in ('skill','ultimate')
                ctx.log(f'第{self.index}房 · 未发 {NAMES[move]}，下一张图重新选招')
        except Exception as error:
            report(ctx,error)
            raise
        finally:
            ctx.hotel_action=None
            try:
                ctx._watch.discard()
            finally:
                if ctx.hotel_sent and ctx.delivered==before+1:
                    # 计数与冷却始终按同一份按下凭据推进。画面变化发生在放行之后，也不能当作未发。
                    self.plan=plan
                    self.sent[move]+=1
                    if self.detective:
                        self.detective.delivered(ctx,self.index,move,plan.last[move])
                    if move=='interact':
                        from modules.recovery import run_trace
                        run_trace.event(ctx,'流程',{'具体阶段':f'第{self.index}房 · 战斗红环',
                            '检查结果':'红圈 F 已送达，等提示消退，不据此判断伤害'})
                    if filler and move=='strike':
                        ctx.log(f'第{self.index}房 · 未发技能后衔接普攻')
                    if move=='ultimate':
                        self.q_block=time.monotonic()+12.4
                    if move=='skill' and self.main.actor=='厄什栗':
                        from modules.hotel.hotel_gauges import fire_gauge
                        ctx.log('厄什栗满条 E · 橙条 '+str(fire_gauge(frame)))
                    if sum(self.sent.values())==1 or move!='strike' or self.sent[move]%15==0:
                        ctx.note(f'第{self.index}房 · {NAMES[move]} {self.sent[move]}')
        return True

    def defend(self,cue,now):
        """仅响应当前简化模式的实际推荐。闪避短按 Shift、化解短按右键，不重复响应未消失的同一标志。"""
        ctx=self.ctx
        if cue==self.defense or not self.defense and now-self.defended_at<.16:
            return
        action=self.decision('battle_'+cue,combat_tool.BASE[cue])
        ctx.hotel_action=action
        ctx.phase=action.phase
        ctx.hotel_sent=False
        before=ctx.delivered
        try:
            if ctx._watch.busy(action.code):
                ctx._watch.note_block('blocked',ctx._frame,sent_count=0)
                return
            duel.send(ctx,cue)
        except (screen_guard.CombatChanged,retrying.FrameChanged) as error:
            self.changed(error,before,NAMES[cue]+' · 防御信号或时效变化')
            if not ctx.hotel_sent:
                self.missed_inputs[cue+' '+str(error)[:20]]+=1
            return
        except Exception as error:
            report(ctx,error)
            raise
        finally:
            ctx.hotel_action=None
            try:
                ctx._watch.discard()
            finally:
                if ctx.hotel_sent and ctx.delivered==before+1:
                    self.sent[cue]+=1
                    self.defense=cue
                    self.defended_at=time.monotonic()
                    ctx.log(f'第{self.index}房 · {NAMES[cue]} {self.sent[cue]} · 提示到按键收尾 {self.defended_at-now:.2f}秒')

    def try_charge(self,now,*,skill=False):
        """同一套持键看护处理左键重击和侦探长 E，松开后优先看新出现的防御提示。"""
        ctx=self.ctx
        guard=self.charge(now,skill=skill)
        if not ctx.hotel_sent:
            self.missed_inputs['长按技能' if skill else '蓄力']+=1
            if skill:
                self.strike_after_miss=True
            else:
                self.missed_charge=True
        elif guard:
            ctx.check()
            if (self.epoch==ctx.focus_epoch and not ctx.focus_pending.is_set()
                    and not ctx._watch.held.active and ctx.hotel_action is None):
                fresh=ctx._fresh_frame()
                ctx.hotel_last_frame=fresh
                if self.allowed(fresh):
                    defense=central_prompt(fresh)
                    if defense in ('parry','dodge'):
                        self.defend(defense,guard)

    def charge(self,now,*,skill=False):
        """侦探托管 E，厄什栗托管左键。出现防御、失焦或急停先松手，不额外重复输入。"""
        title='满势能长 E' if skill else '重击'
        ctx=self.ctx
        guard=None
        basis=cue_stamp=None
        ended='达到蓄力时间'
        held_seconds=charge_view=None
        from modules.hotel.hotel_support import life_match
        # 保留开始蓄力时已有的任务和键帽笔画，只用于按住以后的提前松键。
        frame=ctx._frame
        if not (self.source=='战斗倒计时' and self.timer_shape) and boss_bar(frame) is None:
            _,_,boxes,labels,_,_=goals(frame)
            ref=next((b for b,t in zip(boxes,labels) if COUNT.fullmatch(layout.word(t)) or dual_goal(t)),GOALS[-1])
            area=goal_box(frame,ref)
            if area:
                basis=ref,area,duel.detail(frame,area)
        shift=duel._cue_position(frame)
        cap=layout.shifted(duel.CUE_BOXES[1],shift)
        cue_stamp=duel.detail(frame,cap) if cap else None
        action=self.decision('battle_skill' if skill else 'battle_charge',combat_tool.BASE['skill' if skill else 'strike'])
        ctx.hotel_action=action
        ctx.phase=action.phase
        ctx.hotel_sent=False
        before=ctx.delivered
        epoch=ctx.focus_epoch
        try:
            if ctx._watch.busy(action.code):
                ctx._watch.note_block('blocked',ctx._frame,sent_count=0)
                return
            # 沿用常规副本对这两种蓄力的 0.58 秒窗口，识别到新提示立即松手。
            with (ctx.hold('skill') if skill else ctx.hold_strike()):
                start=time.monotonic()
                end=start+.58
                while time.monotonic()<end:
                    ctx.check()
                    if ctx.focus_epoch!=epoch or not ctx._watch.held.active:
                        ended='控制状态变化'
                        break
                    f=ctx.diagnostic_frame()
                    if time.monotonic()>=end:
                        break
                    # 护盾遮住白条时，复用本房刚识别的数字笔画核当前画面，不在持键内读 OCR。
                    if ctx.focus_pending.is_set() or not hotel_pointer.locked(ctx,f,quick=True) or not hotel_pointer.moving_clear(f):
                        ended='控制状态变化'
                        break
                    now_hold=time.monotonic()
                    if not self.detector.moving(f,now_hold):
                        ended='画面静止'
                        break
                    mode=hotel_pointer.mode_location(f,self.mode)
                    clock=self.timer_texture(f,now_hold)
                    fighting=clock and (mode or any(value is not None for value in duel.layout_skills(f,observe_dark=True)))
                    if not fighting and (not mode or not life_bar(f) and not life_match(f)):
                        ended='计时、生命或模式已变化'
                        break
                    # 同一提示仍在就继续，出现新双行字形先松开，再从新图读防御类型。
                    cap=layout.shifted(duel.CUE_BOXES[1],duel._cue_position(f))
                    if cap and (cue_stamp is None or not duel._whole(duel.detail(f,cap),cue_stamp,.61)):
                        guard=time.monotonic()
                        ended='新提示优先'
                        break
                    if fighting:
                        visible=True
                    elif basis:
                        base,previous,stamp=basis
                        visible=duel.locate(f,base,stamp,previous=previous) is not None
                    else:
                        visible=hud.enemy_hp(f) is not None
                    if not visible:
                        ctx._watch.note_block('battle',f,attempt=1)
                        ended='目标变化'
                        guard=time.monotonic()
                        break
                    # 只借用已确认仍在战斗的画面。等松键后再看最后一张，不增加按住时长。
                    if skill:
                        charge_view=f
                    remaining=end-time.monotonic()
                    if remaining>0:
                        ctx.wait(min(.023,remaining))
            held_seconds=time.monotonic()-start
            if not skill:
                ctx.note(f'第{self.index}房 · {title}按住 {held_seconds:.2f} 秒 · {ended}')
        except (screen_guard.CombatChanged,retrying.FrameChanged) as error:
            self.changed(error,before,title+' · 原帧或输入状态变化')
            return
        except Exception as error:
            report(ctx,error)
            raise
        finally:
            delivered=ctx.hotel_sent and ctx.delivered==before+1
            ctx.hotel_action=None
            try:
                ctx._watch.discard()
            finally:
                if delivered and skill:
                    complete=held_seconds is not None and held_seconds>=.58 and ended=='达到蓄力时间'
                    self.sent['charge_skill' if complete else 'skill_released']+=1
                    self.plan.last['skill']=time.monotonic()
                    self.detective.held(ctx,self.index,self.plan.last['skill'],held_seconds,ended,complete)
                elif delivered:
                    self.sent['charge']+=1
                    self.plan.last['strike']=time.monotonic()
                    self.charge_latched=True
        if skill and delivered and complete and charge_view is not None and epoch==ctx.focus_epoch:
            self.detective.held_view(ctx,self.index,charge_view)
        return guard

    def assist(self,skill,now):
        """只走旅馆协战的单键证明，不运行切人补按、切人冷却或换人失败恢复。"""
        ctx=self.ctx
        key='slot'+str(skill.slot)
        action=self.decision('assist_'+key,desktop.KEYS[key])
        ctx.hotel_action=action
        ctx.phase=action.phase
        ctx.hotel_sent=False
        before=ctx.delivered
        try:
            if ctx._watch.busy(action.code):
                ctx._watch.note_block('blocked',ctx._frame,sent_count=0)
                return
            duel.send(ctx,key)
        except (screen_guard.CombatChanged,retrying.FrameChanged) as error:
            self.changed(error,before,f'协战 {skill.slot} · 原帧或输入状态变化')
            return
        except Exception as error:
            report(ctx,error)
            raise
        finally:
            ctx.hotel_action=None
            try:
                ctx._watch.discard()
            finally:
                # 急停仍向上传递。按下后看护收尾失败也要留下原槽待核，不能解释为未发。
                if ctx.hotel_sent:
                    # 看护放行先锁槽。系统调用抛错时只能写待核，不能给实发计数加一。
                    if ctx.delivered==before+1:
                        self.sent['assist'+str(skill.slot)]+=1
                    ctx.journal.record('协战','assist_'+str(self.index),str(skill.slot)+' '+skill.title+' 已放行待回读')
                    self.wheel.submitted(skill)

    def interrupted(self,frame):
        """在暂时看不清战斗目标时检查本帧原任务、暂停、失败或出口，只返回页名，不确认任何按键。"""
        from modules.hotel.hotel_room import exit_status,start_hint
        from modules.hotel.hotel_checkout import objective,battle_room
        from modules.hotel.hotel_pause import details
        ctx=self.ctx
        j=ctx.journal
        # 若本人打开菜单，只让战斗器交还控制；本轮没有明确继续凭据时不按任何菜单键。
        if details(frame):
            return '战斗暂停'
        if j.pending:
            # 沙漏或过门尚未核清时，允许回到原任务重新判页。是否需要纠偏仍由原房的回执处理器判断。
            if j.pending=='fight_'+str(self.index) and start_hint(frame)==self.index:
                return '原沙漏'
            if j.pending.startswith(('walk_','side_','back_')):
                old=exit_status(frame,numbers=False)
                if old and old[0]==self.index-1:
                    return '原门前'
            return None
        # 战斗曾经取得双帧凭据后，即使来不及打出第一次普攻，也允许核对后继。
        # 不拿上一房的战斗、血条丢失或空血作为胜负证据。
        if not j.prior or battle_room(j.prior)!=self.index:
            return None
        if hotel_pointer.locked(ctx,frame):
            if objective(frame) and not conflicts(frame,self.index):
                return '退房目标'
            state=exit_status(frame,numbers=False)
            if state and state[0]==self.index:
                return '已见出口'
        else:
            # 有完整失败提示时才核对本局失败的具体页面。未读到就由外层取新帧，不能在此点重试。
            from modules.hotel.hotel_defeat import failed_title,explicit
            if failed_title(frame) or layout.expanded(frame,[(636,29,1284,401)]).has('挑战失败','战斗失败','入住失败'):
                loss=explicit(frame)
                if loss:
                    return loss[0]
        return None

    def run(self,seconds=125):
        """正常交回、临时遮挡或异常均结束本段回读。内层已先松键并撤销动作，日志不再触发输入。"""
        try:
            return self._run_segment(seconds)
        finally:
            if self.detective:
                self.detective.close_observation(self.ctx,self.index)

    def _run_segment(self,seconds):
        """限时处理一房，战斗提示消失不推算已胜，不发送普通副本交互。"""
        ctx=self.ctx
        self.authorize()
        # 每段开头都要求新画面的两次进战证据。同房连续段保留出手计数和待核协战，不沿用旧识别。
        insist(ctx.journal.active and self.entered==ctx.journal.begin,'战斗与本次登记不符')
        self.reset_view()
        self.successor=None
        self.resume_at=None
        ctx.hotel_encounter=self
        start=time.monotonic()
        paused=ctx.focus_waited
        seen=None
        next_check=start
        checkpoint=seconds
        while True:
            ctx.check()
            now=time.monotonic()
            if now-start-(ctx.focus_waited-paused)>=checkpoint:
                # 这是分派复查时间，不是战斗结束。末房 180 秒时仍有倒计时和实战输入。
                if (not self.engaged or self.source!='战斗倒计时' or now-self.last_verified>=6
                        or self.epoch!=ctx.focus_epoch or ctx.focus_pending.is_set() or ctx.journal.pending):
                    break
                checkpoint+=seconds
                ctx.log(f'第{self.index}房 · 倒计时持续，保留本场状态继续交战')
            try:
                active=self.tick()
            except RuntimeError as error:
                # 公共采集层已保留首张暗帧。只补取真实过场，不吞急停、失焦或未松键异常。
                if (not common_vision.dark_frame(error) or ctx._watch.held.active or ctx._committing
                        or ctx.focus_pending.is_set()):
                    raise
                ctx.check()
                self.observed=None
                self.visible=0
                self.plan.hidden()
                self.wheel.clear_samples()
                self.reason='过场暗帧'
                seen=None
                if time.monotonic()-self.last_verified>(6 if self.sent else 4):
                    break
                ctx.wait(.08)
                continue
            now=time.monotonic()
            if active:
                seen=None
            elif now>=next_check and not ctx._watch.held.active:
                # 战斗失去目标后，当前页的选卡或空白关闭提示立即接手，退房与失败另核。
                # 交接只结束战斗控制，后续仍在全新的画面上验证选中、房号和确认位置。
                next_check=now+.26
                epoch=ctx.focus_epoch
                try:
                    # 只有本轮未发出动作的那张原图能交给判页。下一轮失败复核仍来自独立新图。
                    frame=vision.current_frame(ctx)
                    if not self.inactive or frame is None or frame is not self.inactive():
                        frame=ctx.diagnostic_frame()
                except RuntimeError as error:
                    if not common_vision.dark_frame(error) or ctx.focus_pending.is_set():
                        raise
                    ctx.check()
                    seen=None
                    if time.monotonic()-self.last_verified>(6 if self.sent else 4):
                        break
                    ctx.wait(.08)
                    continue
                from modules.hotel.hotel_pages import offer_overlay
                # 与地面、事件、背包和开局共用同一个选卡入口。不能因为游戏仍锁鼠而留在作战分支。
                shown=offer_overlay(frame)
                # 过去首发之前和仍有待核动作时会直接 continue，慢帧可连续绕过下方重判时限。
                # 动画宽限只限制进一步识别，不绕过退出判定。选卡与空白提示立即接手，无需等待宽限。
                page=shown.kind if shown else self.interrupted(frame) if now-self.last_verified>.65 else None
                # 选卡标题和空白关闭单锚点直接交接，下一次输入仍由自己的控件校对。战败仍双帧。
                if page and (shown is not None or seen==(page,epoch)) and ctx.focus_epoch==epoch:
                    if page in ('挑战失败','战斗失败','入住失败'):
                        from modules.hotel.hotel_checkout import battle_history
                        battle_history(ctx)
                        from modules.hotel.hotel_defeat import record_failure
                        record_failure(ctx,frame,page)
                    # 提示只是临时遮挡，返回同一战斗时保留已发 Q、蓄力、协战待核与防御去重。
                    # 出口、退房和真实结算仍会结束这一房的战斗上下文。
                    temporary=page in ('空白关闭','战斗暂停','原沙漏','原门前')
                    self.reason=('临时插入' if temporary else '实见后继')+page
                    self.successor=page
                    break
                seen=(page,epoch) if page else None
            if time.monotonic()-self.last_verified>(6 if self.sent else 4):
                break
            ctx.wait(.025 if active else .08)
        self.spent+=max(0.,time.monotonic()-start-(ctx.focus_waited-paused))
        ctx.hotel_slow=self.spent>55
        # 只有下次仍是相同的一笔战斗、相同房号，才可继续本控制器。菜单、过门及结算后必定重建。
        if self.reason.startswith('实见后继'):
            ctx.hotel_encounter=None
        else:
            j=ctx.journal
            self.resume_at=(j.prior or {}).get('n'),(j.pending_send or {}).get('n')
        labels={**NAMES,'charge':'蓄力','charge_skill':'技能蓄力','skill_released':'技能提前松开','assist2':'协战 2','assist3':'协战 3','assist4':'协战 4'}
        actions='、'.join(f'{labels.get(k,k)} {n} 次' for k,n in self.sent.items() if n)
        ctx.log(f'第{self.index}房 · 本房累计 {self.spent:.2f} 秒 · {actions or "尚未出招"} · {self.reason}')
        ctx.log(f'本房生命取证 · 字形复用 {self.life_hits} 次 · 实际读字 {self.life_reads} 次')
        from modules.recovery import run_trace
        run_trace.event(ctx,'流程',{'具体阶段':f'第{self.index}房 · 计时器判定',
            '检查结果':f'钟标 {self.clock_shape} · 同秒 {self.clock_fast} · 读字 {self.clock_full} · '
                       f'比图 {self.clock_fast_time*1000:.0f} 毫秒 · 读字 {self.clock_full_time*1000:.0f} 毫秒'})
        run_trace.event(ctx,'流程',{'具体阶段':f'第{self.index}房 · 单帧出招',
            '检查结果':f'生成意图 {self.decisions} · 决策用时合计 {self.thought_ms} 毫秒 · 按键送达 {sum(self.sent.values())}'})
        ctx.log(f'本房计时 · 钟标 {self.clock_shape} 次 · 同秒字形 {self.clock_fast} 次 · 比图共 {self.clock_fast_time*1000:.0f} 毫秒 · '
                f'实际读字 {self.clock_full} 次 {self.clock_full_time*1000:.0f} 毫秒 · 同场沿用模式 {self.mode_reused} 次')
        if self.missed_inputs:
            ctx.log('本房意图撤回 · 未发 '+str(dict(self.missed_inputs)))
        if len(self.wheel.life)>=2:
            # 仅用于本次战斗后紧邻的免费选择，不从别的房间或旧日志读取生命值。
            ctx.hotel_life=min(self.wheel.life[-1],self.wheel.life[-2])
            ctx.log('战斗末两次生命下界 '+str(round(ctx.hotel_life,3)))
        return sum(self.sent.values())

def open_fight(ctx):
    """已登记首房直接按 F 进战，只执行这一次开战，后继仅在双帧核验战斗后出招。"""
    idx=first_room(ctx)
    fighter=Encounter(ctx,idx)
    activate(ctx,idx)
    # 首房实测固定等 1.15 秒时 HUD 还未出现。新一轮从第一帧起等真实提示，不延迟首招。
    fighter.run()

def combat(ctx):
    """从本批已发交互的房间重新识别战斗，禁止重发 F。"""
    j=ctx.journal
    from modules.hotel.hotel_checkout import battle_room,restored_candidate
    from modules.hotel.hotel_doors import FIGHTS,door_arrival
    insist(j.active and (not j.pending or j.pending_send),'当前战斗缺少可核对的原动作')
    action=j.pending_send or j.prior
    step=(action or {}).get('step','')
    index=None
    if j.pending:
        if step.startswith(('fight_','zone_','rematch_')):
            index=int(step.split('_')[1])
        elif step.startswith(('walk_','side_','back_')):
            _,previous,label=step.split('_',2)
            if label in FIGHTS:
                index=int(previous)+1
    elif action:
        index=battle_room(action) or door_arrival(action,FIGHTS) or restored_candidate(action)
    insist(index and 1<=index<=99 and action['n']>j.begin,'不在本批已开启的战斗房')
    current=getattr(ctx,'hotel_encounter',None)
    key=(j.prior or {}).get('n'),(j.pending_send or {}).get('n')
    if not current or current.entered!=j.begin or current.index!=index or current.resume_at!=key:
        current=Encounter(ctx,index)
    current.run(seconds=180)

def boss_fight(ctx,*,visible=None):
    """所有待战沙漏共用任务识别与脚下交互。没有 F 先接近，已发送绝不重复。"""
    from modules.hotel.hotel_targets import approach_hourglass
    idx=approach_hourglass(ctx,visible=visible)
    insist(ctx.journal.active and not ctx.journal.pending,'开战前仍有未核实动作')
    fighter=Encounter(ctx,idx)
    ctx.note(f'第{idx}房 · F 开启战斗')
    activate(ctx,idx)
    fighter.run(seconds=180)
