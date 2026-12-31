"""战斗模式、队伍职责与 1.0 角色手法。界面和命令行使用同一份数据，不存储账号名称。"""
from dataclasses import dataclass
import re

FAST="简化"
TEAM="配队"
# 可重分配三种进攻职责。护盾和治疗的技能机制不同，不能由手填职责凭空赋予。
ATTACK=("辅助","破盾","主C")
BLANK=("",)*4


@dataclass(frozen=True)
class Profile:
    """角色资料。role 为默认职责，cycle 为候选动作，tip 供界面解释，slug 指向资料页。"""
    role: str
    cycle: str
    tip: str
    slug: str

    @property
    def opening(self):
        """作为辅助上场时，在最后一个技能或蓄力后交棒。保留梭闪等角色的必要前置普攻。"""
        return self.cycle.rstrip("A") or self.cycle

    @property
    def buildup(self):
        """从本角色已有的 E 或长按 E 前置序列读取一组普攻长度，仅用来限制观察时长。"""
        # 实测二阶开场常没有亮图标。库拉蒂 EAAAAAE 最多观察五刀，梭闪 QAAAAEE 最多四刀。
        # 这是出招机会的上限，实际动作仍须看到图标，普攻次数不能代表命中、能量或增益。
        return max((len(group) for group in re.findall(r"A+(?=[EH])",self.cycle)),default=0)

    @property
    def burst(self):
        """返回同一角色的爆发候选序列。仅略过首次短技能前的垫刀，保留角色原有绝技和连段次序。"""
        # 例如侦探常规 QAAAAAEEEAH，机会出现时改为 QEEEAH。E 暗或资源不足仍由决策器逐帧跳过。
        # 法索等没有短 E 的档案沿用原顺序，不能从职责推断出角色没有的招式。
        before,skill,rest=self.cycle.partition("E")
        return before.replace("A","")+skill+rest if skill else self.cycle


# 资料页 https://silverpalace.life/zh-hans/characters/<slug>/ 的技能文本用于判断机制。
# 以下按键顺序是助手的保守策略，非官方连招。A 普攻、C 蓄力普攻、E 技能、H 长按技能、Q 绝技。
# 每个字母只是一个候选。执行时仍需新画面、在场角色、冷却与资源判定，绝不整串发送。
ROSTER={
    "侦探": Profile("主C","QAAAAAEEEAH","普攻补子弹，接技能连段，势能足时再长按技能","detective"),
    "阿芙": Profile("主C","QAAAEAAC","有弹药时开霰弹，普攻连射接蓄力，也可手动改为破盾","alf"),
    "灰姑娘": Profile("主C","QAAEAAA","淬火后继续普攻和技能，避免立刻再次按绝技","cinderella"),
    "雷可司": Profile("主C","QAAAEEA","普攻攒怒意，技能分段获得电能","rex"),
    "边沁": Profile("主C","AAAEEACQ","普攻攒资金，两段技能接普攻和蓄力","bentham"),
    "劳伦": Profile("破盾","AAAEQHAA","普攻攒街头经验，短技能和绝技攒本能后再长按","lorin"),
    "考狄莱": Profile("破盾","EAAQA","骑乘后普攻收尾，接后续普攻和绝技","cordelia"),
    "咯噔队长": Profile("破盾","AAAEQA","气泵就绪后放技能积累压力","captain-kaboom"),
    "汀思黎": Profile("破盾","AAAEQAA","普攻装弹，弹药就绪后进入枪炮形态","tinsley"),
    "梭闪": Profile("辅助","QAAAAEE","优先绝技聚怪，四段普攻后看亮起的技能接两次送递","susan"),
    "尔阁": Profile("辅助","QEAAE","绝技补泡沫后再用技能施加凝结易伤","argos"),
    "红蔷薇": Profile("辅助","QECAA","花瓣就绪时放技能，接蓄力提供增益","red-rose"),
    "馨西亚二世": Profile("辅助","QEAEE","技能启动跃击，后续跟随可用状态和提示","cynthia-ii"),
    "格林": Profile("辅助","EEQAA","先后两段技能积累相机电池","grimm"),
    "古科": Profile("辅助","QHAA","绝技增伤，热忱就绪时长按技能","gucia"),
    "摩戈": Profile("辅助","EAAQ","先施加苦痛，绝技换人后重新辨认在场角色","morgane"),
    "蓝舌": Profile("辅助","QEEEA","绝技提供辐射增益，接短镖连段","skink"),
    "法索": Profile("治疗","AAAH","粉条满且出现 HOLD，确认自身血量安全后长按 E 治疗","firtho"),
    "库拉蒂": Profile("护盾","EAAAAAE","肌肉记忆可用时给全队加盾，不计作回血","gratia"),
    "菲斯": Profile("护盾","ECAAA","技能后持续射击，利用释放压力提供护盾","feys"),
}


@dataclass(frozen=True)
class Formation:
    """已核对的四个角色和各自的有效职责，顺序对应游戏的 1 到 4 号快捷键。"""
    names: tuple
    roles: tuple

    def index(self, role):
        """取指定职责对应的首个一基槽号，没有该职责时返回空。"""
        return next((i for i,v in enumerate(self.roles,1) if v==role),None)

    def describe(self):
        """只输出公开角色和职责，不回显侦探昵称。"""
        return "  ".join(f"{i} {n}·{r}" for i,(n,r) in enumerate(zip(self.names,self.roles),1))


@dataclass(frozen=True)
class Battle:
    """单次运行配置。threshold 是低血量百分比，空名称和空职责由搭档页及资料决定。"""
    style: str=FAST
    threshold: int=35
    names: tuple=BLANK
    roles: tuple=BLANK

    def __post_init__(self):
        """拒绝越界及错拼配置。20% 至 65% 是低血保护可调范围，避免始终召回生存位。"""
        if self.style not in (FAST,TEAM) or type(self.threshold) is not int or not 20<=self.threshold<=65:
            raise ValueError("请选择快速或配队模式，低血量设在 20% 至 65% 之间")
        if (type(self.names) is not tuple or len(self.names)!=4 or
                any(type(n) is not str or n and n not in ROSTER for n in self.names)):
            raise ValueError("请给四个位置选择已收录的角色，或留空自动识别")
        if (type(self.roles) is not tuple or len(self.roles)!=4 or
                any(r and r not in ATTACK or type(r) is not str for r in self.roles)):
            raise ValueError("每个位置可使用默认职责或手动指定辅助、破盾、主C")
        filled=[n for n in self.names if n]
        if len(set(filled))!=len(filled):
            raise ValueError("同一角色不能占据两个位置")

    def resolve(self, detected):
        """把两帧核实的角色和手填的缺位合并。已知冲突、重复或没有主输出均在进本前停止。"""
        if len(detected)!=4 or not any(detected):
            # 普通配队和周本都不得用四个空值签出纯手填阵容。
            raise RuntimeError("未核实当前四人阵容，手填只能补全实读缺位")
        names=[]
        for slot,(seen,manual) in enumerate(zip(detected,self.names),1):
            if seen and manual and seen!=manual:
                raise RuntimeError(f"{slot} 号位识别为{seen}，与指定的{manual}不符，未进本")
            chosen=seen or manual
            if chosen not in ROSTER or chosen in names:
                raise RuntimeError(f"{slot} 号位未识别或重复，请在配队设置补全角色")
            names.append(chosen)
        roles=tuple(r or ROSTER[n].role for n,r in zip(names,self.roles))
        if "主C" not in roles:
            raise RuntimeError("队伍缺少主C，请在配队设置里指定主输出")
        return Formation(tuple(names),roles)
