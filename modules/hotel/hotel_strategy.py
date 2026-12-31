"""旅馆主控、构筑与免费选项。权重是本地偏好，所有实际提交仍需各页面的授权与读回。"""
from dataclasses import dataclass
import re
from modules.hotel.hotel_session import insist

@dataclass(frozen=True)
class Profile:
    """编号与姓名来自角色协战表。首、次标签分别用于触发频率及伤害类型，专属按先后排序。"""
    actor:str
    number:str
    tags:tuple
    element:str
    weights:tuple
    unique:tuple

# 普攻、技能、绝技、谐振、击晕五项的相对分。优先能反复触发的选项，不代入官方伤害公式。
PROFILES={p.actor:p for p in (
    Profile('厄什栗','1501',('高频','直伤'),'燃烧',(19,12,7,3,4),('火海流淌','火中锻剑')),
    Profile('雾宁','1001',('低频','直伤'),'重力',(8,20,14,3,4),('猎鹿时节','猎狼时节')),
    Profile('海基','1002',('低频','直伤'),'重力',(8,20,14,3,4),('猎鹿时节','猎狼时节')),
    Profile('雷可司','1503',('高频','异常'),'电激',(11,18,12,21,6),('公正裁决','雨夜追凶')),
    Profile('阿芙','1004',('破韧','异常'),'燃烧',(13,19,12,16,22),('女仆的尝试','再看一次烟火')),
)}
# 无条件优先排除购买、不可逆变更、以生命作代价和未识别的二次确认。效果中的角色资源另审。
RISK=('支付','购买','付费','花费','置换','需要消耗','扣除','失去','放弃','替换','销毁','损失','消耗生命','舍弃','招待券不足','减少当前生命')
CHANNELS=(('普攻','普通攻击'),('技能伤害','战技'),('绝技',),('谐振',),('晕眩','击晕','破韧值'))

def current(ctx):
    """仅按本局登记前确认的预览选主控，跨局不借用。两种侦探严格保留各自编号。"""
    j=ctx.journal
    insist(j.active and j.entry,'没有本局登记证据')
    # 接手进度缺少实读搭档预览，不套用旧阵容、费用或专属权重。

    # 预览和本次选定的主控在一次登记内不可变。只复用同一条登记关联的角色资料。
    known=getattr(ctx,'hotel_profile',None)
    if known and known[0] is j.entry:
        return known[1]
    from modules.hotel.hotel_support import matches_preview
    team=j.before_entry(('partners','team','theme'))
    insist(matches_preview(team,j.entry['result'].split(' · ')),
           '没有本局实读的主控证据')
    name,tags=team['result'].split(' · ')[0].split()
    p=PROFILES.get(name)
    insist(p and tags==''.join(p.tags),'主控名称与实读标签不符')
    rows=ctx.catalog.lookup('角色协战',name)
    insist(len(rows)==1 and rows[0]['编号']==p.number and rows[0]['主控标签']=='/'.join(p.tags),
           '主控资料与编队不一致')
    ctx.hotel_profile=(j.entry,p)
    return p

def support_traits(ctx):
    """从本局确认过的旅馆预览取协战用途。共用招式只接受所有对应角色一致的协战标签。"""
    from modules.hotel.hotel_support import load_team
    known=getattr(ctx,'hotel_traits',None)
    entry=ctx.journal.entry
    if known and known[0] is entry:
        return known[1]
    skills=load_team(ctx)
    tags=set()
    for skill in skills:
        actual={r['协战标签'] for r in ctx.catalog.assists(skill.title)}
        if len(actual)==1:
            tags.update(actual.pop().split('/'))
    result=frozenset(tags),frozenset(s.effect for s in skills if s.effect)
    ctx.hotel_traits=(entry,result)
    return result


def benefit(text,labels):
    """正负分句分开。技能增强但绝技伤害降低时，不给被削弱的通道计算正收益。"""
    for clause in re.split(r'[，,。；;\n]',text):
        if not any(label in clause for label in labels):
            continue
        if re.search(r'(?:伤害|攻击力|暴击率|倍率|效率|威力|上限)(?:将|额外)?(?:降低|减少|下降|削减)',clause):
            continue
        if re.search(r'(?:降低|减少|削减)(?!.*(?:目标|敌人|冷却)).{0,8}(?:伤害|攻击力|暴击率|倍率)',clause):
            continue
        return True
    return False


def plain_crit(text):
    """普通暴击与谐振暴击分别评分，避免把后者从普通必暴路线误删。"""
    return re.sub(r'谐振(?:伤害的?|的)?暴击(?:伤害|率)?','谐振',text)



def score(p,tags,description,*,title='',upgrade=False,life=None):
    """对已证明安全而且可选的同类选项计分。返回总分及理由，资料不明不会在这里换取授权。"""
    reasons={}
    for tag,value in zip(p.tags,(31,26)):
        if tag in tags:
            reasons[tag]=value
    if p.actor in tags:
        reasons['本人专用']=55
    if title in p.unique:
        reasons['专属']=78-7*p.unique.index(title)
    if p.element in description:
        reasons[p.element]=9
    plain=plain_crit(description)
    for labels,points in zip(CHANNELS,p.weights):
        if benefit(description,labels):
            reasons[labels[0]]=points
    if benefit(plain,('攻击力','暴击')):
        reasons['通用增伤']=8
    if title=='冰镇潘趣' and re.search(r'所有伤害均(?:被)?视为暴击',description):
        # 资料没有单独证明谐振暴击也被覆盖，异常路线只给次选分。
        reasons['全程暴击']=81 if p.tags[1]=='直伤' else 34
    # 只给完整的无条件攻击提升额外分。直伤主控更常直接受益，异常主控优先积累谐振和破韧。
    fixed=re.fullmatch(r'攻击力提升(\d{1,2})[%％]。?',description)
    if fixed:
        reasons['稳定攻击']=min(45,round(int(fixed[1])*(.95 if p.tags[1]=='直伤' else .53)))
    if upgrade:
        reasons['同卡升级']=37 if any(t in tags for t in p.tags) or p.element in description else 12
    if title=='狩猎的骑士' and '击败' in description and '暴击' in description:
        reasons['击败叠双暴']=97 if p.tags[1] in ('直伤','通用') else 36
    if p.actor=='厄什栗' and benefit(plain,('暴击伤害',)):
        reasons['普攻暴伤']=24
    if p.actor in ('雷可司','阿芙') and ('异常' in description or '谐振' in description):
        reasons['异常连锁']=40
    if p.actor in ('雾宁','海基') and benefit(description,('技能',)):
        reasons['侦探技能']=32
    if '降低目标' in description or '易伤' in description:
        reasons['敌方减益']=26
    if any(token in description for token in ('护盾','回复生命','恢复生命','治疗')):
        reasons['保命']=92 if life is not None and life<=.40 else 52 if life is not None and life<=.72 else 2
    return sum(reasons.values()),reasons

def exact(ctx,p,kind,name,tags=()):
    """对照原始名称、限制和标签。多解保持未知，区分侦探同名专属与异名同号条目。"""
    choices=[]
    for row in ctx.catalog.lookup(kind,name):
        if kind=='催化剂':
            # 图鉴的共用条目标作雾宁，游戏可能随实际主控显示海基。只对明列两种形态的条目等价。
            tag='/'.join(tags)
            shared=(row['限制参数']=='1001/1002' and row['标签']=='雾宁' and p.actor=='海基' and tag=='海基')
            if row['形态']!='基础' or row['附费列']!='0' or (tag!=row['标签'] and not shared):
                continue
            if row['限制参数'] and p.number not in row['限制参数'].split('/'):
                continue
        elif kind in ('礼宾卡','纪念品'):
            if row['限制对象'] and row['限制对象']!=p.actor:
                continue
        else:
            return None
        choices.append(row)
    return choices[0] if len(choices)==1 else None

def holdings(j):
    """按本局从登记起的实收行合并免费选择、商店单和赠卡，返回已有名称与按装配准备号绑定的强化等级。"""
    insist(j.active,'构筑仅限当前已登记局')
    owned=set()
    enhanced={}
    equip={}
    for pos in range(j.begin,j.seq):
        row=j.history[pos]
        state,step,result=row['state'],row['step'],row['result']
        if state=='准备' and step.startswith('equip_'):
            equip[step]=row['n']
        if state=='确认' and step.startswith(('equip_','accept_','reshape_','buy_','relic_accept_')):
            owned.add(step.rsplit('_',1)[-1])
        if state in ('确认','赠卡') and result.startswith('实收礼宾卡 '):
            owned.update(result.split(' ',1)[1].split('、'))
        if state in ('确认','强化') and step.startswith('equip_') and result.startswith('额外强化 '):
            name=step[6:]
            serial=equip.get(step)
            if serial and result in (f'额外强化 {name} Lv{n}' for n in (1,2,3)):
                enhanced[serial]=max(enhanced.get(serial,0),int(result[-1]))
    return frozenset(owned),enhanced

def rank(ctx,kind,items,life=None):
    """每次从实读选项计算分解。筛掉价款、负面效果和同名多解，返回由高到低的元组清单。"""
    p=current(ctx)
    results=[]
    owned=holdings(ctx.journal)[0]
    aid_tags,aid_effects=support_traits(ctx)
    for item in items:
        row=exact(ctx,p,kind,item.name,item.tags)
        if row is None or not item.description or any(w in item.description for w in RISK):
            continue
        # 选择面板已核实同列标题与详情。非直伤卡也按角色、触发条件与生命评分。
        value,reasons=score(p,item.tags,item.description,title=item.name,
                            upgrade=getattr(item,'upgrade',False),life=life)
        # 红玉珠和烟黄晶共用“雾宁”标签，目录明确列出两名侦探编号。只在 exact 核实后补相同专用分。
        if kind=='催化剂' and p.actor=='海基' and row['限制参数']=='1001/1002' and row['标签']=='雾宁':
            reasons['本人专用']=55
        if '奇袭' in item.description and aid_tags:
            reasons['实有协战']=18
            if any(t+'增势' in item.description for t in aid_tags):
                reasons['协战增势']=25
            if item.name=='奇袭的回声' and '恢复' in item.description and '能量' in item.description:
                reasons['奇袭回能']=100
        if '护盾' in item.description and aid_effects.intersection(('大盾','护盾谐振')):
            reasons['协战供盾']=18
        if '治疗' in item.description and '治疗' in aid_tags:
            reasons['协战治疗']=18
        if kind=='礼宾卡':
            plain=plain_crit(item.description)
            if item.name=='点燃苦艾' and '狩猎的骑士' in owned and '暴击率高于' in item.description:
                reasons['叠暴后转暴伤']=96
            if item.name=='挥金如土' and '入住招待券' in item.description:
                # 当前券可临时增伤，商店仍优先换取更有利的永久组合，不为此硬留余额。
                reasons['持券阶段增伤']=49
            if item.name=='甲胄洞穿':
                reasons['命中削防']=61 if p.tags[0]=='高频' else 39
            # 同是暴击，谐振倍率只偏向异常路线。直伤型厄什栗按实际本次短战给 45% 暴击率更高权重。
            if item.name=='开幕鸣铳' and '暴击率提升45%' in plain and '60秒' in plain:
                reasons['开场暴击']=56 if p.actor=='厄什栗' else 38 if p.tags[1]=='直伤' else 12
            if item.name=='无血的加护' and '未受到伤害' in item.description and '攻击力提升50%' in item.description:
                reasons['未受伤增攻']=45 if p.tags[1]=='直伤' else 27
            if item.name=='开幕准备':
                reasons['开局绝技']=35 if p.actor in ('厄什栗','阿芙') else 21
            if '暴击伤害提升' in plain:
                reasons['已有必暴' if '冰镇潘趣' in owned else '暴伤']=84 if '冰镇潘趣' in owned else 24
            if '暴击率提升' in plain and '冰镇潘趣' in owned and '点燃苦艾' not in owned:
                # 只去掉重复暴击率收益，保留同一卡的暴伤、攻击与谐振等不同通道。
                reasons.pop('开场暴击',None)
                if '攻击力' not in plain and '暴击伤害' not in plain:
                    reasons.pop('通用增伤',None)
            if '谐振暴击' in item.description and p.tags[1]=='异常':
                reasons['谐振暴击']=34
        value=sum(reasons.values())
        if not value:
            reasons['其余可用增益']=1
            value=1
        results.append((value,item,reasons))
    results.sort(key=lambda item:-item[0])
    ctx.log(p.actor+' · '+kind+' '+str([(v.name,n,r) for n,v,r in results]))
    return results
