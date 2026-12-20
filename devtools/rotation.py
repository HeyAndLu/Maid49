"""配队战斗决策。每帧只返回一个候选动作，所有按键仍由战斗循环复查前台和时效后发出。"""
from devtools.profiles import ROSTER

# 轮换时限是保护长时间站场的保守上限。技能未就绪时会提早收尾，不能据时间声称已经击破。
LIMITS={"护盾":2.0,"治疗":1.9,"辅助":2.7,"破盾":5.4,"主C":6.5}
# 单次动作的节奏下限是局部去重，防御和处决随时可以抢占。长按会由外层逐帧看护。
GAPS={"strike":.19,"skill":.34,"ultimate":.58,"charge_skill":.7,"charge_strike":.53}
ACTIONS={"A":"strike","C":"charge_strike","E":"skill","H":"charge_skill","Q":"ultimate"}


class Rotation:
    """保存本场轮换、上次确认角色、资源提示、保护冷却与推荐键状态，不跨战斗复用。"""

    def __init__(self,team,threshold,log):
        """team 为已核实站位，threshold 为紧急插队血线百分比，log 只记录角色及切换依据。"""
        self.team,self.threshold,self.log=team,threshold/100,log
        self.swaps=0
        self.retried=0
        self.verified=0
        self.lost_switches=0
        self.last={}
        self.seen=None
        self.same=0
        self.low=0
        self.bright=0
        self.held=""
        self.clear=0
        self.high=False
        self.rise=0
        self.hidden_from=None
        self.last_sight=None
        self.drop=0
        self.broken=False
        self.returned=False
        # 处决图标可能跨越切人动画。连续两帧不见提示才接受下一次出现，不能每帧重启爆发。
        self.execution_clear=2
        self.hold_frame=None
        self.cool={}
        # 技能不可用时只记录尝试，不把短暂离场当成已经成功给盾或回血。
        self.revisit={}
        # 后排没有可用技能读数。上场仍无起手机会的辅助或盾奶，隔开一轮输出再探测。
        self.round_no=0
        self.next_round={}
        # 实战首次切换 109 次，中位 415 毫秒，九成在 560 毫秒内。各次实测会更新参考值。
        # 它只影响没有回执时的补按时机，看见目标已经到场立即出招。
        self.swap_latency=.42
        self.last_swap=-30.
        self.requested_slot=None
        self.after=""
        self.enemy=None
        self.last_damage=None
        self.locked=False
        self.steps=0
        self.next_attack=-1.
        self.last_live=-1.
        self.last_guard=-100.
        self.skipping=set()
        self.reported_unknown=False
        # 有辅助优先完成首轮增益。无辅助时沿用盾奶起手，血线告急仍可打断辅助。
        self.begin("辅助" if self.team.index("辅助") else self.guard(-1.) or self.offense(),0.,"开场")

    def guard(self,now,*,urgent=False):
        """主动轮换优先护盾，紧急插队优先治疗。施放后留出资源恢复期，禁止在低血时来回切。"""
        order=("治疗","护盾") if urgent else ("护盾","治疗")
        for role in order:
            slot=self.team.index(role)
            if slot is None or slot in self.skipping or now<self.revisit.get(slot,-100.):
                continue
            if not urgent and self.round_no<self.next_round.get(slot,0):
                continue
            # 库拉蒂每秒回复 5 点肌肉记忆。法索保留针剂，每次长按后重新等待治疗周期。
            name=self.team.names[slot-1]
            gap={"库拉蒂":16.,"法索":17.,"菲斯":10.}.get(name,12.)
            if now-self.cool.get(slot,-100.)>=(min(7.,gap) if urgent else gap):
                return role
        return None

    def offense(self):
        """优先上辅助，其次压制，最后主输出。缺少其中某种职责也可以运行。"""
        for role in ("辅助","破盾"):
            slot=self.team.index(role)
            if slot and slot not in self.skipping and self.round_no>=self.next_round.get(slot,0):
                return role
        return "主C"

    def begin(self,role,now,why):
        """更改目标角色。仅更改打算切入的位置，实际在场以新帧回读为准。"""
        self.role=role
        self.target=self.team.index(role)
        self.trigger=why
        self.in_burst=False
        profile=ROSTER[self.team.names[self.target-1]]
        self.sequence=profile.opening if role=="辅助" else profile.cycle
        self.buildup=profile.buildup
        self.entered=None
        self.tries=0
        # 只保留等待换人期间五种读数的计数，0 表示轮盘不清。出场或换目标后重新计。
        self.waiting=[0]*5
        self.index=0
        self.acted=[]
        self.wait_e=self.wait_q=False
        # 2 表示本次上场还没用过 Q，或已看到它连续两帧熄灭。按过 Q 后从 0 重新观察。
        self.q_dark=2
        self.done_at=None
        self.low=0
        self.bright=0
        self.dark=0
        # 只有法索长按进入回读期。按下、实测消耗、等待补按是三个独立事件。
        self.cast_started=None
        self.spent_frames=0
        self.unchanged=0
        self.retry=True
        self.injecting=False
        self.last_spent=None

    def observe_cast(self,s,now):
        """只读取已发起的治疗。两帧低余量且 E 熄灭才能确认消耗，受击中断或证据缺失不补按。"""
        if self.cast_started is None:
            return
        stable=s.slot==self.target and s.life is not None and s.life>0
        # 青色过渡有时会遮住生命数字。此时仍会松键，但读取已完成的消耗无须继续按键。
        self.injecting |= bool(s.slot==self.target and s.injecting and not s.skill and not s.full)
        spent=(s.slot==self.target and not s.skill and not s.full and not s.injecting
               and s.injectors is not None and s.injectors<.24)
        if self.last_spent is not None and now-self.last_spent>.40:
            self.spent_frames=0
        self.last_spent=now if spent else None
        self.spent_frames=self.spent_frames+1 if spent else 0
        if self.spent_frames>=2:
            self.log(f"法索  ·  针剂从满槽降至 {s.injectors:.0%}，两帧确认技能已消耗资源")
            self.cool[self.target]=now
            self.cast_started=None
            self.done_at=now+.18
            return
        # 补按必须看到同一角色仍然满针、HOLD 和 E 仍亮，而且本人一直安全。
        if (not stable or s.life<.58 or s.cue in ("parry","dodge","interact")
                or not s.skill or not s.full or s.injectors is None or s.injectors<.98):
            self.retry=False
        self.unchanged=self.unchanged+1 if self.retry and now-self.cast_started>=1.45 else 0

    def hidden(self):
        """转场、特写和失焦时使站位与生命连续计数失效，保留已发动作冷却。"""
        self.low=self.bright=self.same=self.drop=self.rise=self.dark=0
        self.high=False
        if self.q_dark<2:
            self.q_dark=0
        self.hold_frame=None
        if self.cast_started is not None:
            self.retry=False
            self.spent_frames=0
        if self.hidden_from is None:
            self.hidden_from=self.last_sight
        self.seen=None
        self.enemy=self.last_damage=None

    def _read(self,s,now):
        """读取两帧站位、低血量、资源和敌方细条。单帧闪光与失去信号不算击破或恢复。"""
        if self.hidden_from is not None:
            # 特写不消耗角色可操作的站场时限。技能自身冷却仍按真实时间走，不能重置。
            elapsed=max(0.,now-self.hidden_from)
            if self.entered is not None:
                self.entered+=elapsed
            elif self.tries:
                self.last_swap+=elapsed
            if self.done_at is not None:
                self.done_at+=elapsed
            self.hidden_from=None
        self.last_sight=now
        if self.tries and self.entered is None:
            self.waiting[s.slot or 0]+=1
        self.same=self.same+1 if s.slot and self.seen==s.slot else int(bool(s.slot))
        low=bool(s.slot and s.life is not None and 0<s.life<self.threshold)
        self.low=self.low+1 if low and self.seen==s.slot else int(low)
        self.bright=self.bright+1 if s.slot and s.full and self.seen==s.slot else int(bool(s.slot and s.full))
        # 动机分析实拍中侦探 283 帧仅 14 帧 Q 暗。常亮与单帧失真不能替代新一轮就绪。
        if self.q_dark<2:
            self.q_dark=self.q_dark+1 if s.slot==self.target and not s.ultimate else 0
        self.seen=s.slot
        if s.health is None:
            self.enemy=self.last_damage=None
        elif self.enemy is None or abs(s.health-self.enemy)>8:
            self.enemy=s.health
            self.last_damage=now
            self.steps=0
        self.rise=self.rise+1 if s.stagger is not None and s.stagger>=.96 else 0
        if self.rise>=2:
            self.high=True
            self.drop=0
        elif self.high and s.stagger is not None and s.stagger<.18:
            self.drop+=1
            if self.drop>=2:
                self.high=False
                self.drop=0
                # 普通轮换时主 C 也可能已在场。首次回落要开爆发，只有已在爆发时才作为回收依据。
                self.returned=self.in_burst and self.entered is not None
                self.broken=not self.returned
        else:
            # 未知、遮挡或回到中段都打断高低配对，不能把不同目标的两段读数拼成机会。
            self.high=False
            self.drop=0
        if s.cue=="interact":
            self.returned=False
            if self.execution_clear>=2:
                self.broken=True
            self.execution_clear=0
        else:
            self.execution_clear=min(2,self.execution_clear+1)
        # 真实切人成功才记录。自动换人后回来的旧进度不沿用到新角色。
        if s.slot and self.same>=2 and self.entered is not None and s.slot!=self.target:
            if self.cast_started is not None:
                self.revisit[self.target]=now+5.
                self.log("法索已离场，未核实针剂消耗，跳过本次补按")
                self._next(now,"在场角色改变")
                return
            self.entered=None
            self.tries=0
            self.waiting=[0]*5
            self.index=0
            self.acted=[]
            self.done_at=None

    def _next(self,now,why):
        """按当前段结束原因切换。保护角色用完紧急动作即回主输出，常规开场则继续上辅助。"""
        old=self.role
        if (old in ("护盾","治疗","辅助") and why in ("起手技能未就绪","换人未确认")
                and not any(a in self.acted for a in ("skill","charge_skill","ultimate"))):
            # 二阶实测多次无技能换人。仅常规轮换跳过下一轮，紧急生存仍可按原冷却提前召回。
            self.next_round[self.target]=self.round_no+2
            # 未确认换人时保留调用方已有的分槽统计，不另打印一个缺失动作数的重复提示。
            if why=="起手技能未就绪":
                self.log(f"{self.team.names[self.target-1]}  ·  {why}，本段普攻 {self.acted.count('strike')} 次，隔轮再检查")
        if old in ("护盾","治疗"):
            # 没有发出技能时等四秒再检查，避免浪费整段冷却，也避免马上切回。
            if self.cast_started is not None:
                self.log("法索  ·  未核实针剂消耗，未计作治疗，继续进攻")
                self.revisit[self.target]=now+6.
            elif not any(a in self.acted for a in ("charge_skill","skill")):
                self.revisit[self.target]=now+4.
            else:
                self.last_guard=now
            # 同时有盾奶时按冷却错开，本轮只出一个，避免多段先后抢走击破窗口。
            new="主C" if self.trigger=="低血保护" else self.offense()
        elif old=="辅助":
            new="破盾" if self.team.index("破盾") and self.team.index("破盾") not in self.skipping else "主C"
        elif old=="破盾":
            new="主C"
        else:
            self.round_no+=1
            self.skipping.clear()
            self.returned=False
            new=self.guard(now) or self.offense()
        self.begin(new,now,why)

    def _urgent(self,s,now):
        """推荐防御高于所有轮换。连续同一图标只响应一次，间断一帧不能立即重按。"""
        if s.cue:
            self.clear=0
        else:
            self.clear+=1
            if self.clear>=2:
                self.held=""
        if s.cue in ("parry","dodge") and self.held!=s.cue and now-self.last.get(s.cue,-10.)>.28:
            self.held=s.cue
            self.last[s.cue]=now
            return s.cue
        return ""

    def _strike(self,now):
        """等待换人、亮图标或角色读数时只做限频普攻，不错误套用待切角色的绝技。"""
        if now>=self.next_attack:
            self.next_attack=now+.19
            return "strike"
        return ""

    def _switch(self,s,now):
        """按实际到场响应调整换人节奏。轮盘不清时普攻过渡，确实还在原位置时才允许补切。"""
        if s.slot==self.target and self.same>=2:
            if self.entered is None:
                self.entered=now
                self.verified+=int(self.tries>0)
                if self.tries==1:
                    # 普通切换只采首发回执，忽略特写以外的异常停顿以及已经补过一次的请求。
                    elapsed=now-self.last_swap
                    if .12<=elapsed<=1.2:
                        self.swap_latency=.75*self.swap_latency+.25*elapsed
                # 时间扣除了没有可操作画面的特写，表示最近一次换人到两帧核实的有效等待。
                receipt=(f"（第 {self.tries} 次，{(now-self.last_swap)*1000:.0f} 毫秒）" if self.tries else "（已在场）")
                self.log(f"{self.trigger}  ·  {self.target} 号 {self.team.names[self.target-1]}  ·  {self.role}到场{receipt}")
            return None
        if s.slot==self.target:
            # 键帽刚刚改变时给下一次回读留一帧，避免把待发的护盾挤到普攻冷却之后。
            # 如果反复被特效打断，超过 0.3 秒仍没有连续两帧就保持普攻，不能错放技能。
            if self.last_live<0:
                self.last_live=now
            return self._strike(now) if now-self.last_live>.30 else ""
        if self.entered is not None:
            # 一帧读数缺失不能宣告自动切人。恢复确认之前只普攻。
            return self._strike(now)
        # 首次请求后连续看不到任何槽号时，不盲目重按；也不能永远停在第一次切换等待读数。
        # 慢设备按本局实际到场时间延长等待。快设备留约两次读数的余量再补一次。
        retry_gap=min(1.25,max(.78,self.swap_latency*1.55+.17))
        unreadable=self.tries==1 and s.slot is None and now-self.last_swap>2*retry_gap
        # 乱党实机两次切主输出后连续 20 帧仍是原位，常见于受击或技能未收招。
        # 仅主输出仍有明确旧站位时多给一次机会，其他角色照常交棒。读不到轮盘不增加按键。
        retry_main=(self.role=="主C" and self.tries==2 and s.slot is not None and
                    self.same>=3 and self.waiting[s.slot]>=5 and not self.waiting[self.target])
        if unreadable or self.tries>=2 and not retry_main and now-self.last_swap>retry_gap:
            self.lost_switches+=1
            observations=[f"{n} 号 {count} 帧" for n,count in enumerate(self.waiting) if n and count]
            observations.append(f"不清 {self.waiting[0]} 帧")
            reason="轮盘暂时不清" if unreadable else "两次未确认到场"
            self.log(f"{self.target} 号{reason}，跳过该段，继续防御和普攻。期间读到"+"、".join(observations))
            self.skipping.add(self.target)
            self._next(now,"换人未确认")
            return self._strike(now)
        # 新的处决窗口可立即交主 C。普通切换只在当前槽位仍未变化时补按。
        urgent=self.in_burst and self.same>=2 and s.slot==self.requested_slot
        gap=retry_gap if self.tries else (0. if urgent else .48)
        if ((self.tries<2 or retry_main) and s.slot!=self.target and now-self.last_swap>=gap
                and (s.slot is not None or self.tries==0)):
            self.tries+=1
            self.retried+=int(self.tries>=2)
            if self.tries==3:
                why="处决窗口补切" if self.in_burst else "主输出补切"
                self.log(f"{why} · 仍为 {s.slot} 号，补切 {self.target} 号")
            self.last_swap=now
            self.requested_slot=self.target
            self.swaps+=1
            # 换人前半程不抢发旧角色普攻。防御、处决和新角色回执仍由每帧观察。
            self.next_attack=now+min(.48,self.swap_latency*(.82 if self.tries>1 else .6))
            return "slot"+str(self.target)
        if s.slot is None and now-self.last_swap>1.2 and not self.reported_unknown:
            self.reported_unknown=True
            self.log("轮盘数字暂时未确认，保留防御和普攻，不猜测换人成功")
        return self._strike(now)

    def _ready(self,action,s,name,now):
        """结合本帧图标和本角色资源限制，判断该动作能否列为候选。"""
        last=self.last.get((self.target,action),-100.)
        if action=="ultimate":
            # 灰姑娘开启淬火后不提前打断 12 秒窗口。其他绝技设短去重并等亮起。
            return (s.ultimate and self.q_dark>=2 and now-last>=(12. if name=="灰姑娘" else 2.0)
                    and not (self.role=="辅助" and "ultimate" in self.acted))
        if action=="skill":
            return s.skill and name!="法索" and now-last>=.43
        if action=="charge_skill":
            if not s.skill or now-last<1.5:
                return False
            if name=="法索":
                # 长按会消耗法索本人的生命，低血本人和资源未满时都不冒险。
                return self.bright>=2 and s.life is not None and s.life>=.58
            if name=="劳伦":
                # 按键次数并不能证明有两点本能，必须同时观察到资源已就绪。
                return self.bright>=2 and "skill" in self.acted and "ultimate" in self.acted
            return self.bright>=2
        if action=="charge_strike":
            return "skill" in self.acted
        return True

    def _record(self,action,now):
        """只在选择单个动作后登记冷却。实际按键失败由控制器立即终止整局。"""
        self.last[(self.target,action)]=now
        self.acted.append(action)
        self.next_attack=now+GAPS[action]
        if action=="ultimate":
            self.q_dark=0
        # 侦探和梭闪的连续 E 原本会在 0.34 秒就轮询，早于同一技能 0.43 秒去重期，
        # 导致跳过后续段。只推迟同一候选的判断，若届时已暗则继续普攻，防御仍可打断。
        if action=="skill" and self.sequence[self.index]=="E":
            self.next_attack=now+.44
        if action=="charge_skill" and self.team.names[self.target-1]=="法索":
            self.cast_started=now
            self.injecting=False
            self.last_spent=None
            self.spent_frames=self.unchanged=0
            self.retry=self.acted.count(action)==1
        elif self.role in ("治疗","护盾") and action in ("charge_skill","skill"):
            self.cool[self.target]=now
            self.done_at=now+(1.45 if self.team.names[self.target-1]=="菲斯" else .78)
        return action

    def _unavailable(self,s,now):
        """仅在辅助或生存位到场后判断起手条件。返回真表示两帧无可用技能，当前段可提前结束。"""
        if (self.role not in ("辅助","护盾","治疗") or s.slot!=self.target or self.same<2
                or any(a in self.acted for a in ("skill","charge_skill"))):
            self.dark=0
            return False
        name=self.team.names[self.target-1]
        # 只看该角色档案中的 E、长按 E、Q，不能用其他亮图标或垫刀次数证明可以加盾或治疗。
        ready=any(key in self.sequence and self._ready(ACTIONS[key],s,name,now) for key in "EHQ")
        self.dark=0 if ready else self.dark+1
        # 旧版 0.48 秒就退场，来不及打完梭闪四段和库拉蒂五段。仅无技能时多给一组普攻的机会，
        # 已启动绝技或没有固定前置的角色不拖延交棒。角色原有站场上限继续兜底。
        enough="ultimate" in self.acted or self.acted.count("strike")>=self.buildup
        return enough and self.dark>=2 and now-self.entered>=.48 and now>=self.next_attack

    def _late_icon(self,s,name,now):
        """普攻后新亮的首个短技能或绝技可提前交接；持续常亮、蓄力和已经用过的技能仍按原连段。"""
        # 前一刀时仍暗的图标才允许抢占普攻后摇。给普攻留 100 毫秒，不缩短技能自身的去重期。
        if (self.done_at is not None or not self.acted or self.acted[-1]!="strike" or
                now-self.last[(self.target,"strike")]<.10):
            return ""
        cycle=self.sequence
        if (self.wait_q and "Q" in cycle and "ultimate" not in self.acted
                and (cycle.startswith("Q") or not s.skill and "skill" not in self.acted)
                and self._ready("ultimate",s,name,now)):
            # 起手 Q 迟到时保留已经完成的垫刀数，不能把整段连招倒回开头。
            if not self.index and cycle.startswith("Q"):
                self.index=1%len(cycle)
            return self._record("ultimate",now)
        if (self.wait_e and "E" in cycle and "skill" not in self.acted
                and self._ready("skill",s,name,now)):
            # 例如劳伦第三刀后 E 仍暗，游标已经越过 E。亮起时接回原连段，梭闪仍需先打完四刀。
            pos=cycle.index("E")
            if self.acted.count("strike")>=cycle[:pos].count("A"):
                self.index=(pos+1)%len(cycle)
                return self._record("skill",now)
        return ""

    def _rescue(self,now):
        """依据本场血线连续两帧和原有四秒保护间隔，返回能插队的盾奶职责，没有则为空。"""
        if self.low>=2 and self.role not in ("治疗","护盾") and now-self.last_guard>=4:
            return self.guard(now,urgent=True)
        return None

    def observe_hold(self,sight,now):
        """接收长按中的新观测和单调秒数。返回真时外层先松开按键，再把同一帧交给 choose。"""
        # 只观察资源和时机，不在按键仍被占用时派发输入。紧急化解、闪避、处决由 Press 先行松键。
        self._read(sight,now)
        self.observe_cast(sight,now)
        self.hold_frame=(sight,now)
        return bool(self._rescue(now) or (self.broken and self.trigger!="低血保护") or
                    (self.returned and self.entered is not None and now-self.entered>=.8))

    def choose(self,s,now):
        """接收已确认的战斗观测和单调秒数，依次判断防御、紧急生存、击破、主动轮换和手法。"""
        # 图标亮度、细条、低血和治疗消耗检查只计入一份。连续相同画面仍按各自的采样时间计算。
        held=self.hold_frame
        self.hold_frame=None
        if held is None or held[0] is not s or held[1]!=now:
            self._read(s,now)
            self.observe_cast(s,now)
        defense=self._urgent(s,now)
        if defense:
            return defense
        if guard:=self._rescue(now):
            self.begin(guard,now,"低血保护")
        elif self.broken and self.trigger!="低血保护":
            # 主输出已在场也要给新窗口单独计时，不能被上一轮到期的护盾或普攻延时抢占。
            if self.cast_started is not None:
                # 处决中断法索长按时没有资源回执，沿用未核实针剂的六秒保护，不补按也不报成功。
                self.revisit[self.target]=now+6.
                self.log("法索  ·  爆发切换前未核实针剂消耗，跳过本次补按")
            if self.role!="主C":
                self.begin("主C",now,"处决提示" if s.cue=="interact" else "敌方细条回落")
            elif self.entered is not None:
                self.entered=now
                self.index=0
                self.acted=[]
                self.done_at=None
            self.in_burst=True
            self.sequence=ROSTER[self.team.names[self.target-1]].burst
            self.next_attack=now
            self.broken=False
        elif self.cast_started is not None:
            # 等长按松开后再留约 0.4 秒观察资源。全程没有消费迹象才允许补一次。
            elapsed=now-self.cast_started
            if self.retry and self.unchanged>=2 and elapsed>=1.85 and self._ready("charge_skill",s,"法索",now):
                self.log("法索  ·  松键后仍满针，技能可用，仅补按一次")
                return self._record("charge_skill",now)
            # 治疗者生命条可能先受损、再回满。青光或第一帧低余量只延长这一次，绝不据此续按。
            timeout=3.28 if self.injecting or self.spent_frames else (2.12 if self.retry else 1.83)
            if elapsed<timeout:
                return ""
            self._next(now,"针剂未核实")
        elif self.entered is not None:
            age=now-self.entered
            if self.returned and self.role=="主C" and age>=.8:
                self._next(now,"击破窗口结束")
            elif self._unavailable(s,now):
                self._next(now,"起手技能未就绪")
            elif self.done_at is not None and now<self.done_at and self.team.names[self.target-1]=="法索":
                return ""
            elif age>=LIMITS[self.role] or (self.done_at is not None and now>=self.done_at):
                # 最后一帧刚按出的技能也要保留原本的动作间隔，避免数字键撞上施法动作。
                # 只约束常规交棒，紧急生存、处决和击破分支已在前面处理。
                if self.acted and self.acted[-1]!="strike" and now<self.next_attack:
                    return ""
                self._next(now,"主C一轮结束" if self.role=="主C" else "轮换")
        switch=self._switch(s,now)
        # 急救刚切到盾奶时不截走其首个动作。普通处决和切人超时后的跟进共用一次去重。
        execute=(s.cue=="interact" and self.trigger!="低血保护" and self.held!="interact"
                 and now-self.last.get("interact",-10.)>=1.)
        if switch is not None:
            # 换人键迟迟不生效时，仍允许在确认的战斗提示内及时处决。
            if execute and self.tries and now-self.last_swap>.38:
                self.held="interact"
                self.last["interact"]=now
                return "interact"
            return switch
        self.last_live=now
        if execute:
            self.held="interact"
            self.last["interact"]=now
            return "interact"
        name=self.team.names[self.target-1]
        if name=="法索" and self.done_at is None and now-self.entered<.48 and s.full and s.skill:
            # 换人时先出现轮盘，再解除出场动作锁。满针时不在这半秒内插入普攻或长按。
            return ""
        if s.cue in ("skill","ultimate") and self.held!=s.cue and self._ready(s.cue,s,name,now):
            # 推荐动作提前命中当前连段时，同时推进档案游标。否则实测 0.43 秒的 E 去重会吞掉后两段。
            pos=self.sequence.find("E" if s.cue=="skill" else "Q",self.index)
            if pos>=0:
                self.index=(pos+1)%len(self.sequence)
            self.held=s.cue
            move=self._record(s.cue,now)
            if pos>=0 and not self.index and (self.role=="辅助" or self.in_burst):
                self.done_at=self.next_attack
            return move
        if move:=self._late_icon(s,name,now):
            return move
        if now<self.next_attack:
            return ""
        # 只有本次真正发出普攻后，上面的补接分支才会使用这次决策时的图标状态。
        self.wait_e,self.wait_q=not s.skill,not s.ultimate
        if self.role=="辅助" and "Q" in self.sequence and not s.skill and self._ready("ultimate",s,name,now):
            # 例如摩戈正常先 E。若只亮 Q 则先用它，后续每帧继续看 E，绝技不会在同一段重复。
            return self._record("ultimate",now)
        if self.role=="护盾" and self.done_at is None:
            # 两名盾位都以 E 起手。出场锁结束前可用普攻过渡，不能让这些普攻越过首个 E。
            self.index=0
        # 首领持续未受伤才尝试锁定及小步接近。该判断共用整队的血条进度，不会因切人重置。
        if not self.in_burst and self.last_damage is not None and now-self.last_damage>2.35 and self.steps<2:
            self.last_damage=now
            if not self.locked:
                self.locked=True
                return "lock"
            self.steps+=1
            return "forward"
        if name=="法索" and self._ready("charge_skill",s,name,now):
            return self._record("charge_skill",now)
        # 二阶处决后主 C 可能没有资源。不能把跳过所有暗图标当作一轮爆发已经结束。
        # 保留爆发游标，边普攻边看新帧；若已放 Q 则至多再给档案中的一组垫刀机会。
        if (self.in_burst and "skill" not in self.acted and "charge_skill" not in self.acted
                and ("ultimate" not in self.acted or self.acted.count("strike")<self.buildup)
                and not self._ready("skill",s,name,now) and not self._ready("ultimate",s,name,now)):
            return self._record("strike",now)
        cycle=self.sequence
        # 仅在当前帧选择一个可发动作，跳过无资源或冷却中的条目。循环次数限于本角色短序列。
        for _ in range(len(cycle)):
            action=ACTIONS[cycle[self.index]]
            self.index=(self.index+1)%len(cycle)
            if self.index==0 and (self.role=="辅助" or self.in_burst):
                ready=self._ready(action,s,name,now)
                # 格林等短档案可能在首帧就遍历到结尾。一个技能都没启动时保留到场观察，
                # 由上面的未就绪判断统一交棒并隔轮回访，不能把空转视作已经完成辅助。
                if self.role=="辅助" and not ready and all(a=="strike" for a in self.acted):
                    return self._record("strike",now)
                # 每次辅助与爆发只打一组。尾招不可用就用普攻收尾，不回绕到序列开头再放一段。
                move=self._record(action,now) if ready else self._strike(now)
                self.done_at=self.next_attack
                return move
            if self._ready(action,s,name,now):
                return self._record(action,now)
        return self._strike(now)
