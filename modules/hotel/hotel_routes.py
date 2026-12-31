"""旅馆的主题、档位及推荐等级。候选范围来自本地入口对照表，能否开局一律由当前游戏判定。"""
from dataclasses import dataclass
from modules.hotel.hotel_session import insist

# 推荐等级只用于显示和识别旧记录。实测主题、右侧档位和操作状态分别决定能否进入。
FIRST='辉煌岁月'
RANKS=('I','II','III','IV','V','VI')
LEVELS={FIRST:(20,30,40,50,60,80),'窃语与秘辛':(30,40,50,60,80),'摩登时代':(30,40,50,60,80)}
THEMES=tuple(LEVELS)

# 玩家只选职业。具体是哪一位侦探由游戏内阵容决定，不能跨形态套用专属卡。
KEEP_LEAD,DETECTIVE='沿用阵容','侦探'
LEADS=(KEEP_LEAD,DETECTIVE)
DETECTIVES=('雾宁','海基')

def lead_notice(lead):
    """独立任务和今日计划使用同一段确认文案，续局从不改队。"""
    return ('旅馆新局将侦探调到主控位，续局保留原主控。' if lead==DETECTIVE
            else '旅馆沿用游戏阵容，空位自动补齐。')

@dataclass(frozen=True)
class Goal:
    """同一个主题名和从 1 开始的难度组成唯一目标，跨主题相同推荐等级不混用。"""
    theme:str
    index:int

    def __post_init__(self):
        """仅允许入口对照表中的主题和档数，禁止布尔值、负索引和未识别的编号。"""
        insist(self.theme in LEVELS and type(self.index) is int and 1<=self.index<=len(LEVELS[self.theme]),
               '旅馆目标主题或难度超出已知范围')

    @property
    def rank(self):
        """按实用罗马字返回难度。IV、V、VI 永远不能按字符数推断档位。"""
        return RANKS[self.index-1]

    @property
    def level(self):
        """返回该主题相应档位的推荐等级，仅供核对详情，不限制出战。"""
        return LEVELS[self.theme][self.index-1]

    @property
    def name(self):
        """给进度展示和首房确认证据返回带主题的简称。"""
        return f'{self.theme} {self.rank}'

    @property
    def label(self):
        """新记录只写本次确认的档位，旧记录的资料推荐值由 BY_LABEL 兼容。"""
        return f'{self.theme} 难度 {self.rank}'

    @property
    def legacy_label(self):
        prefix='' if self.theme==FIRST else self.theme+' '
        return f'{prefix}难度 {self.rank} 推荐等级 {self.level}'

    def selected(self,info):
        """当帧右栏主题、难度及可登记状态都属于本次目标。"""
        return bool(info and info[0]==self.index and info[3] in ('登记入住','配置阵容')
                    and info[4]==self.theme)

GOALS=tuple(Goal(name,i) for name,items in LEVELS.items() for i in range(1,len(items)+1))
BY_LABEL={label:g for g in GOALS for label in (g.label,g.legacy_label)}
BY_NAME={g.name:g for g in GOALS}

def active_goal(j):
    """从本局登记前各自实读的主题和档位恢复目标，缺了任一项不采用高亮或本机默认值。"""
    cached=getattr(j,'_hotel_goal',None)
    if cached and cached[0] is j.entry:
        return cached[1]
    theme=j.before_entry(('theme',))
    tier=j.before_entry(('tier',))
    goal=BY_LABEL.get(tier['result']) if tier else None
    insist(goal and theme and theme['n']<tier['n'] and theme['result']==goal.theme
           and theme.get('target',goal.index)==goal.index,'本局主题与难度登记不一致')
    j._hotel_goal=(j.entry,goal)
    return goal

def proposed(j):
    """从还没有进入本局的选择中取出唯一目标。未发、已结清及上一轮的浏览不算本轮选择。"""
    # 未登记的选择只属于本次任务。已登记的同号原局另走 active_goal，绝不从这里换档。
    for pos in range(j.seq-1,j.loaded-1,-1):
        row=j.history[pos]
        step,state=row['step'],row['state']
        if state=='回到菜单':
            break
        if step in ('start','resume','back_lobby','settle','lost') and state in ('发出','确认','观察'):
            break
        if step.startswith('browse_') and state=='确认':
            break
        if state=='准备':
            after=j.history[row['n']] if row['n']<j.seq else None
            if after and after['state']=='未发' and after['step']==step:
                continue
        if step=='theme' and state=='观察' and 'target' in row:
            return Goal(row['result'],row['target'])
        if (step=='tier' and state in ('观察','确认') or
                step in ('tier','theme') and state=='准备' and row['result']):
            goal=BY_LABEL.get(row['result'])
            insist(goal,'未能识别本次准备的旅馆档位')
            return goal
    return None

def requested_goal(ctx):
    """返回当前准备、已登记或显式任务的目标。进度优先，不能借恢复更改原任务。"""
    j=ctx.journal
    if j.active:
        return active_goal(j)
    selected=proposed(j)
    intended=getattr(ctx,'hotel_goal',None)
    desired=getattr(ctx,'hotel_target',None)
    if selected:
        insist(intended in (None,selected) and desired in (None,selected.index),'任务目标与本次已读主题档位冲突')
        return selected
    insist(isinstance(intended,Goal) and desired in (None,intended.index),'缺少本次明确指定的主题档位')
    return intended
