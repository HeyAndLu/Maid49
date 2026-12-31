"""旅馆局内购物。只计算实读货架的单次组合，优先本局成形流派、升阶和首领前有效输出。"""
from modules.hotel.hotel_strategy import current,holdings,support_traits
from dataclasses import dataclass

from functools import lru_cache
from modules.hotel.hotel_data import table
from modules.hotel.hotel_session import insist

@lru_cache(maxsize=1)
def rules():
    """只读本机四主控的商店取舍表。由名称、实际类型、编号联查，不让另一形态或同名物品冒充。"""
    rows=table('商店取舍')
    indexed={(r['类别'],r['名称']):r for r in rows}
    insist(len(rows)==len(indexed) and all(r['编号'].isdecimal() for r in rows),'商店资料未对齐')
    return indexed

@dataclass(frozen=True)
class Build:
    """同一轮报价共享的本局构筑。只含实收名称、类别标签、明确进化来源、强化与支援数量。"""
    owned:frozenset
    tags:frozenset
    evolved:frozenset
    enhanced:dict
    assists:int
    shield:bool
    healing:bool
    aid_tags:frozenset
    gem_ids:frozenset

def confirmed_ids(ctx,upgrades):
    """按每笔真正确认的免费装配或进化找目录编号。同名的主控专用和协战石不能冒充升级。"""
    import json
    j=ctx.journal
    known,enhanced={},{}
    pending={}
    for row in j.history[j.begin:]:
        key=row['step']
        if not key.startswith(('equip_','reshape_')):
            continue
        if row['state']=='准备':
            pending[key]=row['n'],row['result']
            continue
        if row['state']!='确认' or key not in pending:
            continue
        serial,payload=pending.pop(key)
        name=key.rsplit('_',1)[-1]
        rows=ctx.catalog.lookup('催化剂',name)
        if key.startswith('reshape_') and payload.startswith('进化 '):
            pair=payload.split()[1:]
            ids={r['编号'] for r in rows if r['形态']=='进化' and [r['来源编号'],r['编号']]==pair}
        elif key.startswith('equip_') and payload.startswith('['):
            try:
                choice=json.loads(payload)
                # 旧装备的附加编号只服务排序。损坏时不把未知编号算作满级，也不丢掉其余已核商品。
                from modules.hotel.hotel_loot import CENTERS
                if (not isinstance(choice,list) or len(choice) not in (3,4,5) or choice[0]!='催化剂'
                        or type(choice[1]) is not int or choice[1] not in CENTERS
                        or not isinstance(choice[2],list) or len(choice[2])!=3
                        or choice[2][CENTERS.index(choice[1])]!=name
                        or len(choice)==5 and not any(r['编号']==choice[4] and r['形态']=='基础' for r in rows)):
                    raise ValueError('原装配列或编号与商品不一致')
            except (ValueError,RecursionError) as error:
                from modules.recovery import incidents
                incidents.signal(ctx,'exception',text_only=True,error=error)
                ctx.log(f'构筑补证 · 装配准备号 {serial} 的编号或原列无法核对，仅略过该条升级依据')
                continue
            # 老装配无编号时只接受唯一基础条目，不能让同名主控石和协战石共享等级。
            ids={r['编号'] for r in rows if r['形态']=='基础' and (len(choice)<5 or r['编号']==choice[4])}
        else:
            continue
        if len(ids)==1:
            known.setdefault(name,set()).update(ids)
            if serial in upgrades:
                number=next(iter(ids))
                enhanced[number]=max(enhanced.get(number,0),upgrades[serial])
    return known,enhanced


def build(ctx):
    """一次采购计划仅读一遍本局凭据和每种催化剂。下一笔成交必须按新构筑重新决定。"""
    owned,upgrades=holdings(ctx.journal)
    tags=set()
    evolved=set()
    aid_tags,effects=support_traits(ctx)
    # 实收不等于已装。仅按本局最近实读的六槽计数作择优依据，未知时不封掉协战商品。
    last=getattr(ctx,'hotel_loadout',None)
    assists=0
    if last and last[0]==ctx.journal.begin:
        assists=sum(s not in ('-','?') for s in last[1][3:])
    verified,enhanced=confirmed_ids(ctx,upgrades)
    gem_ids=set()
    bought={r['step'].split('_',4)[-1] for r in ctx.journal.history[ctx.journal.begin:]
            if r['state']=='确认' and r['step'].startswith('buy_')
            and (ctx.journal.origin(r['step']) or {}).get('result')=='催化剂'}
    for name in owned:
        rows=ctx.catalog.lookup('催化剂',name)
        if not rows:
            continue
        known=set(verified.get(name,()))
        if name in bought:
            shelf=[r for r in rows if '@' in r['综合货架']]
            if len(shelf)==1:
                known.add(shelf[0]['编号'])
        if known:
            rows=[r for r in rows if r['编号'] in known]
        elif len(rows)!=1:
            continue
        if not rows:
            continue
        gem_ids.update(r['编号'] for r in rows)
        for row in rows:
            if row['形态'] in ('基础','进化','重塑'):
                tags.update(row['标签'].split('/'))
            if row['形态'] in ('进化','重塑'):
                evolved.add(row['来源编号'])
    # 盾与意志、生长祝福是受益者。只认主控实有的来源和本局预览中的实际支援用途。
    shield=bool(effects.intersection(('大盾','护盾谐振')) or owned.intersection(('奖励小圆饼','青铜圆盾','以身化盾')))
    healing=bool('治疗' in aid_tags or '药用铃兰' in owned)
    return Build(owned,frozenset(tags),frozenset(evolved),enhanced,assists,shield,healing,
                 aid_tags,frozenset(gem_ids))

def full_gem(rows,state):
    """只有实收并已进化或同一编号实读满级才排除。商品的 Lv1 不等于已持有等级。"""
    return any(r['形态']=='基础' and (r['编号'] in state.evolved or
               r['编号'] in state.gem_ids and r['最高级'].isdecimal()
               and state.enhanced.get(r['编号'])==int(r['最高级'])) for r in rows)

def value(ctx,p,item,state):
    """看主控、已装构筑及实际触发门槛，返回该商品的当前收益分和需在详情中复核的关键词。"""
    name=item.name
    owned,tags=state.owned,state.tags
    guide=rules().get((item.kind,name))
    if not guide or name in owned and item.kind!='催化剂':
        return 0,()
    all_rows=ctx.catalog.lookup(item.kind,name)
    rows=[r for r in all_rows if r['编号']==guide['编号'] and '@' in r['综合货架']]
    if len(rows)!=1 or rows[0].get('限制对象') and rows[0]['限制对象']!=p.actor:
        return 0,()
    column='侦探' if p.actor in ('雾宁','海基') else p.actor
    score=int(guide[column]) if column in ('侦探','厄什栗','雷可司','阿芙') else min(
          int(guide[c]) for c in ('侦探','厄什栗','雷可司','阿芙'))
    cond=guide['条件']
    proof=tuple(guide['触发词'].split('/'))
    # 本局实际拥有的基础和重塑物品只对流派计分。等级和是否可再升仍以当前货架和背包为准。
    shield,healing=state.shield,state.healing
    if item.kind=='催化剂':
        # 同名升级比换掉同属性的低阶装备实际收益更稳定。满装备时保留当前组合，低收益不占用备用栏。
        if full_gem(rows,state):
            return 0,()
        if rows[0]['编号'] in state.gem_ids:
            score+=72
        elif cond=='协战':
            effects=rows[0]['效果检索'].split('/')
            if any(t in state.aid_tags for t in effects):
                score+=20
            if ('护盾' in effects and not shield) or ('治疗' in effects and not healing):
                score+=24
            if state.assists>=3:
                score//=3
        elif cond not in p.tags and cond not in tags and score<53:
            return 0,()
        elif cond in tags and cond in p.tags:
            score+=19
        return score,proof
    if cond in ('高频','低频','破韧','持续'):
        supported=cond in state.aid_tags and '奇袭' in proof
        if cond not in tags and cond not in p.tags and not supported:
            return 0,()
        if cond in tags or supported:
            score+=24
    # 仅有理论机制、负面交换、改变本笔到账券数、需要特殊事件的条目不参加普通单件扣券流程。
    if cond in ('返券','消费选物','任务','处决','敌人回血','代价','转换','随机卡'):
        return 0,()
    if (cond=='已护盾' and not shield or cond=='已治疗' and not healing
            or cond=='鸢盾' and '秘银鸢盾' not in owned
            or cond=='低血' and (getattr(ctx,'hotel_life',None) or 1)>.55
            or cond=='无晕' and ('破韧' in p.tags or '破韧' in tags)
            or cond=='禁谐振' and ('异常' in p.tags or '异常' in tags)
            or cond=='谐振代价' and '异常' not in p.tags
            or cond=='触发' and not {'灵性增幅','强运纸牌'}.intersection(owned)
            or cond=='溢出' and not {'狩猎的骑士','地窖陈酿','双重灼烧'}.intersection(owned)
            or cond=='谐振溢出' and '狩猎的弓箭手' not in owned):
        return 0,()
    if name=='奇袭的回声' and state.aid_tags:
        score+=18
    if (cond=='暴击率' and '冰镇潘趣' in owned and '点燃苦艾' not in owned
            or cond.startswith('谐振') and '异常' not in p.tags and '异常' not in tags):
        return 0,()
    if cond=='暴伤' and '冰镇潘趣' in owned:
        score+=72
    if name=='双重灼烧' and '点燃苦艾' in owned:
        score+=76
    if cond=='防护' and shield:
        score//=3
    if cond in ('防护','治疗') and (getattr(ctx,'hotel_life',None) or 1)<.65:
        score+=66
    if cond in ('经济','刷新','折扣','余券'):
        # 本房结束后的剩余消费机会不保证存在，不把未验证的未来收益当做本局增伤。
        return 0,()
    return score,proof

def best(ctx,index,goods,funds):
    """每件最多一份的背包选择。相同收益时先取便宜组合，按效果分数排序，每次只提交一笔。"""
    profile=current(ctx)
    state=build(ctx)
    bought={r['step'].split('_')[-1] for r in ctx.journal.in_room(index,'buy')}
    plans={0:(0,())}
    for item in goods:
        if item.price>funds or item.name in bought:
            continue
        score,proof=value(ctx,profile,item,state)
        if score<=0 or not proof:
            continue
        for used,(points,items) in list(plans.items()):
            cost=used+item.price
            if cost<=funds and plans.get(cost,(-1,()))[0]<points+score:
                plans[cost]=(points+score,items+((score,item,proof),))
    cost=max(plans,key=lambda c:(plans[c][0],-c))
    order=sorted(plans[cost][1],key=lambda v:-v[0])
    ctx.log('本局选购 '+str([(v.name,v.price,q) for q,v,_ in order])+' 合计 '+str(cost)+' / '+str(funds))
    return [v for _,v,_ in order]
