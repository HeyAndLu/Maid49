"""固定主控支援决策。保存现场读到的奇袭技，不用普通副本的换人判据。"""
from modules.hotel import hotel_layout as layout
from dataclasses import dataclass
from collections import deque
import time
import weakref
from functools import lru_cache
import numpy as np
import re
from modules.hotel import hotel_vision as vision
from modules.combat import battle_hud as hud

# 数值是开发策略，不是游戏固定门槛。接近满血使用增益，明显缺血时优先盾奶。
LOW=.72
URGENT=.40
# 12 月 21 日首房的左下轮盘，按当前窗口实读的头像位置。数字键仍需战斗中单独核对。
PORTRAITS=((119,912),(223,988),(296,884))
# 头像半径按原 77×77 裁片内的 31～38 像素圆环，索引在模块加载时只计算一遍。
_Y,_X=np.ogrid[-38:39,-38:39]
_RING=(_X*_X+_Y*_Y>=31**2)&(_X*_X+_Y*_Y<=38**2)
_RING.setflags(write=False)

@dataclass(frozen=True)
class Skill:
    """一项已读到的技能。表中角色可能不唯一，保留所有同名候选。"""
    slot:int
    title:str
    actors:tuple
    role:str
    shown_cost:int
    effect:str=''
    span:int=0
    weights:tuple=()
    trigger:str=''

@lru_cache(maxsize=1)
def support_table():
    """只读独立专题的副 C 表。按编号检索，两个侦探的同名档案保持分离。没有扩展表时沿用目录职责。"""
    from modules.hotel.hotel_data import table
    rows=table('副C奇袭技')
    records={r['编号']:r for r in rows}
    # 重复编号无法判断哪份正确时只使用原协战职责。扩展资料不定义谁可作为主控。
    return records if len(records)==len(rows) else {}

def support_detail(rows):
    """只按本局预览和旅馆编号取用途、建议错开时间、主控偏好与额外效果触发条件。"""
    records=support_table()
    values=set()
    for r in rows:
        data=records.get(r['编号'])
        if not data or any(data[key]!=r[field] for key,field in (
                ('名称','名称'),('协战标签','协战标签'),('旅馆奇袭技','奇袭技'),('表列能量','表列基础费用'))):
            return '',0,(),''
        delay=data['优先错开秒']
        points=tuple(data[lead] for lead in ('厄什栗','侦探','雷可司','阿芙'))
        if (delay!='战斗' and not delay.isdecimal()) or not all(v.isdecimal() and 0<=int(v)<=100 for v in points):
            return '',0,(),''
        # 战斗表示只在这一场给重复增益降序，换房新建轮盘即清空。实际生效时间没有从资料反推。
        values.add((data['技能用途'],-1 if delay=='战斗' else int(delay),tuple(map(int,points)),data['额外效果触发']))
    return values.pop() if len(values)==1 else ('',0,(),'')

def resolve(catalog,slot,title,cost):
    """将本轮预览技能与表中用途对齐。参数为资料库、槽号、实读技能及预览费用。"""
    rows=catalog.assists(title)
    roles={r['协战标签'].split('/')[-1] for r in rows}
    if not rows or len(roles)!=1 or type(cost) is not int or cost<0 or slot not in (2,3,4):
        return None
    return Skill(slot,title,tuple(r['名称'] for r in rows),roles.pop(),cost,*support_detail(rows))

def life_scope(ctx):
    """同一房且本次战斗仍有效。离开本局、失焦或换房就不再使用旧字样。"""
    fight=getattr(ctx,'hotel_encounter',None)
    journal=getattr(ctx,'journal',None)
    if (fight is not None and journal and journal.active and not ctx.focus_pending.is_set()
            and fight.entered==journal.begin and ctx.focus_epoch==fight.epoch):
        return journal.begin,fight.index,ctx.focus_epoch


def life_match(frame):
    """复读当前生命字形。只在当前战斗中比对实读数字，任何一位变化都退回原文字识别。"""
    import cv2
    from modules.combat import duel
    ctx=vision.controller()
    stored=getattr(ctx,'hotel_life_stamp',None)
    if not stored or stored[0]!=life_scope(ctx):
        return None
    _,stamp,box,mark,value=stored
    if time.monotonic()-stamp>1.55:
        return None
    w,h=box[2]-box[0],box[3]-box[1]
    base=(960-w//2,1006-h//2,960-w//2+w,1006-h//2+h)
    found=duel.locate(frame,base,mark,previous=box,minimum=.94)
    if not found:
        return None
    actual=duel.detail(frame,found)
    # 每列数字都有独立的笔画检查，避免相同分母掩盖分子变化。
    for a,b in zip(np.array_split(actual,9,1),np.array_split(mark,9,1)):
        if cv2.matchTemplate(a,b,cv2.TM_CCORR_NORMED)[0,0]<.88:
            return None
    return value


@vision.frame_value
def health_numbers(frame):
    """保留完整生命分数及两侧留白。上限突变、分子越界或位数变化时重新定位复读。"""
    from modules.control.vision import position
    rule=r'(?:0|[1-9][0-9]{0,5})/[1-9][0-9]{2,5}'
    fast=life_match(frame)
    encounter=getattr(vision.controller(),'hotel_encounter',None)
    if fast is not None:
        if encounter is not None:
            encounter.life_hits+=1
        return fast
    if encounter is not None:
        encounter.life_reads+=1
    # 中央生命条实测字框 (919,999,1001,1014)，紧贴背景竖线会把 9969 读成 99691。
    # 固定面板先整行留白读一次，偏移、残血位数不同或白条冲突再交下方全局定位。
    box=(902,991,1018,1021)
    word,score=vision.words_at(frame,box)[0]
    value=layout.word(word)
    if vision.page_score(score) and re.fullmatch(rule,value):
        left,right=value.split('/')
        now,maximum=int(left),int(right)
        ctx=vision.controller()
        last=getattr(ctx,'hotel_life_limit',None)
        bar=life_bar(frame) if encounter is not None else None
        if (len(left)==len(right) and 0<now<=maximum and (not last or maximum==last)
                and (bar is None or abs(bar-now/maximum)<=.20)):
            if ctx is not None:
                ctx.hotel_life_limit=maximum
                scope=life_scope(ctx)
                if scope:
                    from modules.combat import duel
                    ctx.hotel_life_stamp=(scope,time.monotonic(),box,duel.detail(frame,box),(now,maximum))
            return now,maximum
    fields=layout.expanded(frame,((855,972,1070,1033),))
    anchors=[a for a in fields.labels if a.bounds and vision.page_score(a.confidence)
             and position.inside(a.x,a.y,(923,987,1006,1024)) and re.fullmatch(rule,layout.word(a.text))]
    if len(anchors)==1:
        hit=anchors[0]
        value=layout.word(hit.text)
        left,_,right=value.partition('/')
        # 紧裁 9969/99691 仍有 0.995，增大整行余量后四次均为 9969/9969。
        ctx=vision.controller()
        last=getattr(ctx,'hotel_life_limit',None)
        # 首领战中战况曾报约 15%，相邻实图为 7536/9969，位数没变，旧检查没有复读。
        # 只把同帧白条和实读分数明显冲突当成放大数字行的信号，不用白条或历史值回填数字。
        bar=life_bar(frame) if getattr(ctx,'hotel_encounter',None) else None
        conflict=bar is not None and abs(bar-int(left)/int(right))>.20
        if (conflict or len(left)!=len(right) or int(left)>int(right) or last and int(right)!=last):
            l,t,r,b=hit.bounds
            large=[layout.clip(frame,(l-a,t-d,r+a,b+d)) for a,d in ((7,4),(13,5))]
            readings=vision.words_at(frame,*large)
            wider=[layout.word(k) for k,q in readings if vision.page_score(q) and re.fullmatch(rule,layout.word(k))]
            if len(wider)==2 and len(set(wider))==1:
                if wider[0]!=value and getattr(ctx,'journal',None):
                    key=(ctx.journal.begin,value,wider[0]) if ctx.journal.active else None
                    if key and getattr(ctx,'hotel_health_issue',None)!=key:
                        ctx.hotel_health_issue=key
                        # 公共入口在持键时暂存首张异常图，其它时间立即保存，避免普通观察后看护槽被清空。
                        from modules.recovery import incidents
                        incidents.signal(ctx,'read',frame=frame,attempt=1,target_valid=False)
                        ctx.log(f'生命分数不一致 · 原读 {value} · 扩大数字行复核 {wider[0]}')
                value=wider[0]
            else:
                value=None
        if value:
            now,maximum=map(int,value.split('/'))
            if now<=maximum:
                if ctx is not None:
                    ctx.hotel_life_limit=maximum
                    scope=life_scope(ctx)
                    # 读数扩大后两框同意 9683/9969，旧图形却仍被初读的 99691 否决。
                    # 只在战斗内保存本帧最终实读的文字区域，任意数字变化仍完整重读。
                    if scope and now>0 and len(str(now))==len(str(maximum)):
                        from modules.combat import duel
                        box=layout.clip(frame,hit.bounds if value==layout.word(hit.text) else large[0])
                        if box[2]-box[0]>=45 and box[3]-box[1]>=10:
                            ctx.hotel_life_stamp=(scope,time.monotonic(),box,duel.detail(frame,box),(now,maximum))
                return now,maximum
    # 缺字、冲突仍走本帧多框重查，不能把上一帧或登记的上限填进结果。
    boxes=((912,992,1010,1021),(913,990,1008,1022),(916,992,1007,1020),(914,993,1006,1020))
    text=layout.number(frame,(*boxes,(901,985,1035,1027),(908,990,1020,1024)),rule,score=.645)
    if text:
        now,maximum=map(int,text.split('/'))
        if now<=maximum:
            return now,maximum
    return None

@vision.frame_value
def life_bar(frame):
    """给操控判定、战斗与协战共享这一帧的主控白条。低血及盾遮挡仍须各自核实可读数字。"""
    return hud.player_hp(frame)

@vision.frame_value
def combat_hp(frame):
    """先看主控白条，不可确定时读取本帧完整的实际生命值和上限。"""
    life=life_bar(frame)
    if life is not None and life>=.985:
        return life
    pair=health_numbers(frame)
    if pair is not None:
        return pair[0]/pair[1]
    direct=hud.numbers(frame)
    return direct if direct is not None else life if life and life>0 else None

def observed_hp(frame):
    """场上只查存活或趋势。沿用战斗存活判据，盾和残血补数字，协战决策与服务读数另核。"""
    life=life_bar(frame)
    return combat_hp(frame) if life is None or life<=.04 else life


def supply_hp(frame):
    """服务点和装配页无战斗读频压力。优先用精确分数，防止反光导致反复试果盘。"""
    pair=health_numbers(frame)
    return pair[0]/pair[1] if pair is not None else combat_hp(frame)

def preference(ready,life,falling=False,*,lead='',recent=()):
    """仅对本次亮起的技能排序。先看伤势与突降，再比较主控收益、可能仍在持续的加成和实际费用。"""
    if life is None or not 0<life<=1:
        return None
    index={'厄什栗':0,'雾宁':1,'海基':1,'雷可司':2,'阿芙':3}.get(lead)
    need=life<=LOW or (life<.92 and falling)
    urgent=life<=URGENT
    def priority(item):
        """按急救组、技能特性和同级择优排序。使用低下标表示高优先。费用只作同分破平。"""
        instant=item.effect=='瞬疗' or item.title=='终末降临于此'
        rescue=item.role in ('治疗','生存')
        # 急救不因可能的上次持续效果而放弃。法索回血分五次，急危时优先瞬疗，再盾，最后持续治疗。
        if need and rescue:
            if urgent:
                kind=0 if instant else 1 if item.role=='生存' else 2
            else:
                kind=0 if item.role=='治疗' else 1
            return 0,kind,0 if item.effect in ('大盾','瞬疗') else 1,item.shown_cost,item.slot
        if item.role=='治疗':
            # 法索另有施放减伤。满血且其他增益都未就绪时，本战首次仍有用途，绝不为此连发。
            if item.effect=='持续治疗' and item.title not in recent:
                return (2 if life<.90 else 4),0,0,item.shown_cost,item.slot
            return (2 if life<.90 else 9),0,0,item.shown_cost,item.slot
        # 本地相对权重，不换算伤害。接手局没有主控信息时只保留协战原有职能，不增加可选主控。
        fallback={'增益':78,'直伤':60,'异常':54,'生存':38,'通用':30}
        score=item.weights[index] if index is not None and len(item.weights)==4 else fallback.get(item.role,0)
        # 施放即可触发的效果按持续时间错开。依赖命中的只轻微降序，不从扣能认定整场已增益。
        if item.title in recent:
            score-=52 if item.trigger in ('施放','施放后留场') else 14
        tier=1 if score>=69 or life>=.90 else 3
        return tier,-score,0,item.shown_cost,item.slot
    best=min(ready,key=priority,default=None)
    return best if best and priority(best)[0]<9 else None

def same_preview_slot(stored,seen):
    """只允许费用待核的同名技能继续保持停用，清楚的原费用不得由其他槽或新读数替代。"""
    name,sep,cost=stored.partition(' ')
    actual,space,value=seen.partition(' ')
    return bool(name and name==actual and sep and space and (value=='?' or value.isdecimal())
                and (cost=='?' or cost==value))


def matches_preview(preview,group):
    """登记必须对应首屏主控和二号位。三号位是上下屏唯一重叠槽，只可降为待核。"""
    if not preview or preview['step']!='partners' or len(group)!=4:
        return False
    top=preview['result'].split(' · ')
    return len(top)==3 and top[:2]==group[:2] and same_preview_slot(group[2],top[2])


def load_team(ctx):
    """只取与本局登记一致的预览。部分技能无资料时保留其原槽号，绝不让后一位前移。"""
    j=ctx.journal
    start=j.entry

    if not j.active or not start or start['step']!='start' or not j.receipt('start'):
        return ()
    preview=j.before_entry(('partners','team','theme'))
    group=start['result'].split(' · ')
    if not matches_preview(preview,group):
        return ()
    slots=[]
    for idx,row in enumerate(group[1:],2):
        name,sep,cost=row.partition(' ')
        if sep!=' ' or not cost.isdecimal():
            # 槽号由位置确定，单槽缺读不能挪动后续技能，亦不应停用其余已核槽。
            continue
        skill=resolve(ctx.catalog,idx,name,int(cost))
        if skill:
            slots.append(skill)
    return tuple(slots)

@vision.frame_value
def energy_area(frame):
    """返回左下角反应釜蓝色区域的面积。按轮盘已见颜色取样，不把像素面积换算成能量点。"""
    rect=layout.shifted((170,858,251,935),layout.offset(frame,'轮盘'))
    if not rect:
        return None
    b,g,r=layout.crop(frame,rect).astype('int16').transpose(2,0,1)
    return int(((b-r>35)&(g-r>18)&(b>85)).sum())

@vision.frame_value
def energy_refused(frame):
    """实见上方白字横幅，倒计时在下面。仅作拒绝回执，不签发输入。"""
    import cv2
    from modules.control.vision import position
    # 脱敏原图正文 x757～1173、y149～169。按全局范围找整行，普通计时器没有这么宽的字带。
    box=(743,139,1187,180)
    white=cv2.inRange(layout.crop(frame,position.expand(box)),(175,175,175),(255,255,255))
    # 约 19 个字的横排，至少六行各有约三个笔画点/字，才值得交给局部识字。
    # 明确的能量不足横幅会挡住计时器。先沿白字实际行直接看整句，没读出仍按全局范围定位和拼行。
    # 这里只读拒绝回执，不能据此安排额外按键。常见的 1080p 白字行约 20 像素高。
    row=np.flatnonzero(np.count_nonzero(white,axis=1)>=57)
    if len(row)<6:
        return False
    bands=np.split(row,np.flatnonzero(np.diff(row)>3)+1)
    if len(bands)==1:
        from modules.combat import duel
        x,y,u,v=position.expand(box)
        band=(x,max(y,y+int(row[0])-5),u,min(v,y+int(row[-1])+6))
        message=layout.word(duel.read(frame,(band,))[0])
        if '能量不足' in message and ('反应釜' in message or '奇袭技' in message):
            return True
    # 横幅可能按词拆框。只拼同行有重叠的字框，不能将下一行计时或另一行提示拼进来。
    parts=[t for t in layout.expanded(frame,(box,)).labels if t.bounds and
           vision.page_score(t.confidence) and position.inside(t.x,t.y,box)]
    parts.sort(key=lambda t:t.x)
    for item in parts:
        text=''.join(layout.word(t.text) for t in parts if t.bounds[1]<=item.y<t.bounds[3])
        if '能量不足' in text and ('反应' in text or '奇袭技' in text):
            return True
    return False


@vision.frame_value
def badges_at(frame):
    """一次取三个原位支援键帽。只复用本帧序号，不据此单独断定主控仍在场。"""
    return layout.wheel_read(frame)[2][1:]

@vision.frame_value
def active_slot(frame):
    """复用依赖按整套数字键帽得到的槽号，保留两套布局与弱字形判据。"""
    return layout.wheel(frame)[0]

@vision.frame_value
def rings(frame):
    """按本次决策帧的头像光圈测量，某格不完整只排除该格。"""
    delta=layout.offset(frame,'轮盘')
    values=[]
    # 仅采头像外缘的白光和金光比例。轮盘背景光效会变化，必须与按键及效果交叉确认。
    for x,y in PORTRAITS:
        area=layout.shifted((x-38,y-38,x+39,y+39),delta)
        if not area:
            values.append((-1,-1))
            continue
        b,g,r=layout.crop(frame,area)[_RING].astype('int16').T
        values.append((int((np.minimum(np.minimum(b,g),r)>183).mean()*100),
                       int(((r>195)&(g>150)&(r-b>36)).mean()*100)))
    return tuple(values)



@dataclass
class PendingAssist:
    """独立保存每槽的已发动作。只有最后一次送达能与随后一次共享液位下降关联。"""
    skill:Skill
    at:float
    before:int=0
    dark:int=0
    released:bool=False
    latest:bool=True

    def discard_samples(self):
        self.before=self.dark=0



class Wheel:
    """实战期间采集三个协战槽的就绪提示。独立观察端不发出任何键。"""
    def __init__(self,ctx,lead=''):
        """使用登记前已实读的原阵容，建立当场观测。未见到对应预览不能凭位置推定可用。"""
        self.ctx=ctx
        self.lead=lead
        self.recent={}
        self.skills=load_team(ctx)
        # 仅供本房战况和紧邻选卡评分。协战候选按本决策帧取生命值。
        self.life=deque(maxlen=2)
        self.last_trend=0.
        self.last=0.
        self.reported=None
        self.log_count=0
        self.history=deque(maxlen=8)
        self.sent_at=0.
        self.sample_frame=None
        self.waiting={}
        self.last_request=None
        self.shortage=None
        self.blue=0
        self.planned_blue=None
        # 同一开发批的 50 点协战，已证实的扣能前轮盘最少 1908 个蓝色像素。
        # 592 和 917 时提前按下没有下降。取 1780 给动画留余量，只作可用筛查，不折算实际能量。
        self.floor=1780
        # 预览中按次序实读的原阵容。本轮如改变协战则必须重新建立三个槽位的映射。
        self.known=bool(self.skills)
        if self.known:
            self.ctx.log('本局协战 · '+'、'.join(f'{s.slot} 号 {s.title}（{s.role}，{s.shown_cost} 能量）' for s in self.skills))

    def restore(self,index):
        """从本局本场实战边界倒查各槽，续订和暂停不抹掉中断前的已放行记录。"""
        from modules.hotel.hotel_checkout import battle_room
        j=self.ctx.journal
        self.index=index
        if not self.known or j.pending or not j.prior:
            return
        slots=set()
        latest_send=None
        now=time.monotonic()
        for row in reversed(j.history[j.begin:]):
            if row['state'] in ('观察','确认') and not row['step'].startswith('city_'):
                # 首次实战的沙漏、过门或延迟入战观察均建立边界。不得越过另一场或奖励阶段。
                if battle_room(row)!=index:
                    self.waiting.clear()
                break
            if row['state']!='协战':
                continue
            if row['step']!='assist_'+str(index):
                break
            skill=next((s for s in self.skills if row['result'] in
                        (f'{s.slot} {s.title} 已放行待回读',f'{s.slot} {s.title} 已见新就绪')),None)
            sent=row['result'].endswith(' 已放行待回读')
            if sent and latest_send is None:
                latest_send=row['n']
            if not skill:
                # 只停用无法关联的这个旧槽。即使未知槽也是最后一笔，前面的槽也不能冒领共享扣能。
                from modules.recovery import incidents
                incidents.signal(self.ctx,'receipt',text_only=True,pending=True)
                self.ctx.log('协战记录与本局预览不符 · 原记录号 '+str(row['n'])+'，不推断施放效果')
                raw=row['result'].partition(' ')[0]
                if raw not in ('2','3','4'):
                    self.known=False
                    self.ctx.log('本房旧协战记录缺少槽号 · 仅由主控出招')
                    return
                index_slot=int(raw)
                # 逆查到更旧的同槽异文时，已核清的最新槽位不能被前一笔覆盖。
                if index_slot in slots:
                    continue
                slots.add(index_slot)
                self.skills=tuple(item for item in self.skills if item.slot!=index_slot)
                self.waiting.pop(index_slot,None)
                self.known=bool(self.skills)
                continue
            if skill.slot in slots:
                continue
            slots.add(skill.slot)
            if sent:
                # “已见新就绪”不是新的按下凭据。只给倒序遇到的最后一笔实发关联共享液位。
                self.waiting[skill.slot]=PendingAssist(skill,now,latest=row['n']==latest_send)
        if self.waiting:
            self.sent_at=now
            self.ctx.log('接回原战斗 · 待查协战槽 '+str(sorted(self.waiting)))

    def clear_samples(self):
        """本房切回或战斗分段时作废旧图与液位。已发槽、实际扣能证据和增益时限仍属原战斗。"""
        self.history.clear()
        # 暗帧和轮盘遮挡只打断光圈连续性。末两次生命留在本房，新的 Encounter 会重新建轮盘。
        self.last=0.
        self.sample_frame=None
        self.planned_blue=None
        self.blue=0
        for pending in self.waiting.values():
            pending.discard_samples()

    def main_field(self,frame):
        """按整套实测键帽确认一号在场。资料齐全程度不改变真实轮盘的在场判定。"""
        return bool(self.skills) and active_slot(frame)==1

    def refusal_visible(self,frame):
        """只跟踪最近一笔本场放行，沿用扣能观察窗。上一槽刚解锁时仍接受迟到的拒绝。"""
        pending=self.last_request
        return bool(pending and pending.skill.shown_cost
                    and 0<self.ctx.last_frame-pending.at<3.8 and energy_refused(frame))

    def read_refusal(self,frame,*,reported=False):
        """公共看护已报告同一次临按时，复用原图和判词，不重复留证。"""
        if not self.refusal_visible(frame):
            return
        pending=self.last_request
        if not reported:
            from modules.recovery import incidents
            incidents.signal(self.ctx,'battle',frame=frame,target_valid=False)
        # 已拒绝的技能不再认领后续扣能。重置扫光历史，保持原槽已发送记录和普通出招。
        self.last_request=None
        pending.latest=False
        if pending.released:
            # 拒绝原文优先于此前的扣能迹象，不把闪光当作增益生效。
            self.recent.pop(pending.skill.title,None)
        self.history.clear()
        cost=pending.skill.shown_cost
        blue=energy_area(frame)
        self.shortage=(cost,blue if blue is not None else pending.before or None)
        from modules.recovery import run_trace
        # 选招蓝区与上一张规划图分开记录。相邻动作可能共用能量，提示不直接证明技能是否命中。
        before=pending.before or '未保留'
        readback=blue if blue is not None else '不可见'
        message=f'最近槽 {pending.skill.slot} · 反应釜能量不足 · 预览 {cost} · 选招蓝区 {before} · 回读 {readback}'
        run_trace.event(self.ctx,'流程',{'具体阶段':f'第{self.index}房 · 协战回读','检查结果':message})
        self.ctx.log(message)

    def enough(self,skill,blue):
        """1780 仅用于 50 点槽。明确拒绝后按预览费用区分，保留更低费用和零耗槽。"""
        if self.shortage and skill.shown_cost>=self.shortage[0]:
            return False
        return blue is not None and (skill.shown_cost==0 or blue>0 and
                                    (skill.shown_cost!=50 or blue>=self.floor))

    def pulse(self,skill,now,*,rearming=False,current=None):
        """同槽由暗转亮，当前按键另核。跨低液位、轮盘缺失、前次已发和上次观察段的特效不拼接。"""
        i=skill.slot-2
        frames=[]
        stream=tuple(self.history)+(current,) if current is not None else self.history
        for sample in reversed(stream):
            stamp,_,badges,values,blue=sample
            if now-stamp>=1.45 or values[i][1]<0 or not self.enough(skill,blue):
                break
            if badges[i] not in (None,skill.slot):
                break
            frames.append((badges[i],values[i][1],stamp))
        if len(frames)<2 or sum(key==skill.slot for key,_,_ in frames)<2:
            return False
        # 首次亮起需要上升沿。旧槽还要求本次送达后至少两次暗态，再见一次独立扫光。
        dark=0
        low=100
        peak=None
        for key,gold,stamp in reversed(frames):
            if gold>=12 and gold-low>=7 and (not rearming or dark>=2):
                peak=stamp,key
            if gold<9:
                # 协战请求可能在临按时撤销。扫光峰值和按键不一定同帧，
                # 当前仍为同槽、液位足够，只容许一次极短回落。已发过的槽重新就绪仍按原证据。
                if peak and not (stamp==frames[0][2] and (peak[1] is None or not rearming)
                                 and key==skill.slot and now-peak[0]<=.22):
                    peak=None
                dark+=1
            elif rearming:
                dark=0
                low=100
            low=min(low,gold)
        if not peak:
            return False
        # 只有最新一帧原键可见且峰值仍在本次短窗口内，才允许一次明暗变化。
        key,light,_=frames[0]
        return light>=9 or ((peak[1] is None or not rearming) and key==skill.slot and now-peak[0]<=.22)


    def observe(self,frame):
        """只从当前画面提取轮盘按钮、血条及光圈强度。缺少动画与费用证据时仅记录，不把亮点当就绪。"""
        now=time.monotonic()
        # 拒绝横幅可能只有一帧。只要有本场协战在途，就先处理，不受轮盘 100 毫秒采样间隔影响。
        if self.last_request is not None:
            self.read_refusal(frame)
        if now-self.last<.10 or self.sample_frame is not None and self.sample_frame() is frame:
            return
        self.last=now
        # 只记录趋势时优先读白条。护盾持续遮挡不为每一次普攻识别血量数字。
        # 无趋势、刚进入低血、已低血或半秒没看清时仍补读，真有协战候选在 candidate 当帧精读。
        hp=life_bar(frame)
        if hp is None:
            if not self.life or self.life[-1]<=URGENT or now-self.last_trend>=.5:
                hp=combat_hp(frame)
        elif hp<=.04 or hp<=URGENT and (not self.life or self.life[-1]>URGENT):
            hp=combat_hp(frame)
        if hp is not None:
            self.life.append(hp)
            self.last_trend=now
        if not self.known:
            return
        blue=energy_area(frame)
        if blue is None or not self.main_field(frame):
            # 漏帧打断连续样本，保留实际已发的槽和扣能回执。不能把空白图像换成零液位。
            self.clear_samples()
            return
        if self.shortage:
            cost,low=self.shortage
            low=blue if low is None else min(low,blue)
            # 仅拦同价及更高费用。回穿原可用线或明显回升后，重新找原槽脉冲，绝不自动补发。
            # .84 和 570 沿用下方液位变化幅度，方向反过来，只筛变化，不换算能量。
            if (cost==50 and low<self.floor<=blue) or (low<blue*.84 and blue-low>570):
                self.shortage=None
                self.history.clear()
                self.ctx.log(f'反应釜蓝区回升 {low}→{blue} · 重新观察协战')
            else:
                self.shortage=(cost,low)
                if all(skill.shown_cost>=cost for skill in self.skills):
                    self.blue=blue
                    return
        badges=badges_at(frame)
        values=rings(frame)
        # 轮盘中央蓝色液滴与数字键帽共同作为支援读回。绝不把像素数换算成真实费用。
        self.blue=blue
        self.sample_frame=weakref.ref(frame)
        self.history.append((now,hp,badges,values,blue))
        for slot,pending in tuple(self.waiting.items()):
            skill=pending.skill
            elapsed=now-pending.at
            if pending.latest and not pending.released and pending.before:
                # 共享液位下降仅作最后一次施放的旁证。命中/普通伤害命中类不据它写入长效增益。
                dropped=.10<elapsed<3.8 and blue<pending.before*.84 and pending.before-blue>570
                pending.dark=pending.dark+1 if dropped else 0
                if pending.dark>=2:
                    pending.released=True
                    if skill.span and skill.trigger in ('施放','施放后留场'):
                        until=float('inf') if skill.effect=='持续治疗' else pending.at+skill.span
                        self.recent[skill.title]=until
                    elif skill.span:
                        # 命中未证实，最多让开下一次选技，不假设永久增益已生效。
                        self.recent[skill.title]=now+1.65
                    self.ctx.log('协战扣能迹象 '+skill.title+' · '+(skill.trigger or '触发待核'))
            if badges[slot-2]==slot and self.pulse(skill,now,rearming=True):
                self.ctx.journal.record('协战','assist_'+str(self.index),f'{slot} {skill.title} 已见新就绪')
                del self.waiting[slot]
                self.ctx.log('原槽 '+str(slot)+' 实见新就绪 · 不推断上次命中')
        # 轮盘变化留给可导出的排查明细，避免每房最多 24 行原始数组挤掉界面上的动作和结果。
        # 上方 main_field 已核实主控为 1 号，沿用这一帧的结论，不再查一次槽位。
        state=(badges,tuple((w//12,g//12) for w,g in values))
        if state!=self.reported and self.log_count<24:
            from modules.recovery import run_trace
            run_trace.event(self.ctx,'流程',{'具体阶段':f'第{self.index}房 · 协战观测',
                '检查结果':f'主控 1 · 键帽 {badges} · 白金光圈 {values} · 血量比例 {round(hp,2) if hp is not None else "未读清"} · 蓝区 {self.blue}'})
            self.reported=state
            self.log_count+=1

    def candidate(self,frame):
        """选招只看本帧轮盘。省略同一槽的第二遍排序，保留所有低血救急和能量回执。"""
        self.planned_blue=None
        if not self.known or not self.history:
            return None
        sampled=not frame.flags.writeable and self.sample_frame is not None and self.sample_frame() is frame
        if not sampled and not self.main_field(frame):
            self.clear_samples()
            return None
        now=time.monotonic()
        blue=self.history[-1][4] if sampled else energy_area(frame)
        possible=[skill for skill in self.skills if skill.slot not in self.waiting and self.enough(skill,blue)]
        if not possible:
            return None
        badges=self.history[-1][2] if sampled else badges_at(frame)
        extra=None if sampled else (now,None,badges,rings(frame),blue)
        eligible=[skill for skill in possible if badges[skill.slot-2]==skill.slot
                  and self.pulse(skill,now,current=extra)]
        if not eligible:
            return None
        life=combat_hp(frame)
        if life is None or life<=0:
            return None
        self.planned_blue=blue
        earlier=next((hp for ts,hp,*_ in self.history if now-ts<1.45 and hp is not None),life)
        return preference(eligible,life,falling=life<earlier-.09,lead=self.lead,
                          recent={name for name,until in self.recent.items() if until>now})

    def urgent(self,frame,skill):
        """与候选排序共用当前帧生命值。上次协战失败不能压住新出现的救急技能。"""
        if not skill or skill.role not in ('治疗','生存'):
            return False
        life=combat_hp(frame)
        now=time.monotonic()
        earlier=next((hp for ts,hp,*_ in self.history if now-ts<1.45 and hp is not None),life)
        return life is not None and (life<=LOW or life<.92 and life<earlier-.09)



    def submitted(self,skill):
        """本次动作只锁原槽。所有槽必须重新观察就绪，不能沿用提交前的共享液位或扫光。"""
        self.sent_at=time.monotonic()
        for pending in self.waiting.values():
            pending.latest=False
            pending.discard_samples()
        before=self.planned_blue if self.planned_blue is not None else self.blue
        self.last_request=PendingAssist(skill,self.sent_at,before=before)
        self.waiting[skill.slot]=self.last_request
        self.planned_blue=None
        self.history.clear()
        role=skill.effect or skill.role
        from modules.recovery import run_trace
        run_trace.event(self.ctx,'流程',{'具体阶段':f'第{self.index}房 · 协战放行',
            '检查结果':f'槽 {skill.slot} · 预览 {skill.shown_cost} · 选招蓝区 {before}'})
        self.ctx.note('协战已放行待回读 '+str(skill.slot)+' · '+skill.title+' · '+role)
