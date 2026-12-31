"""旅馆剧情读字索引与决策。仅题面和事件进度能触发，对话不进入通用跳过器。"""

import re
import secrets
from functools import lru_cache
from modules.hotel.hotel_data import table,NODES,LINES
from modules.hotel.hotel_catalog import _normalized
from modules.hotel.hotel_session import insist

# 社区导出 41 个编号、45 个选择节点。索引只存对话关系和字符校验值，不含玩家名或整篇原文。
# 校验值是字符索引，不能用于授权。实际页面、当前事件、选项、局内状态都要分别验证。
@lru_cache(maxsize=1)
def source():
    """读取比对表、下一个对白或选择节点。缺文件时不可将资料加载错误解释成未知收益。"""
    rows=table('事件决策')
    policies={int(r['选择节点']):r for r in rows}
    nodes,lines=NODES,LINES
    insist(len(policies)==len(rows)==45 and len(lines)==402 and len(nodes)==150,'事件资料版本不一致')
    owners={}
    for node,(first,_) in nodes.items():
        current=first
        for _ in range(8):
            if not current:
                break
            owners.setdefault(current,[]).append(node)
            current=lines[current][0]
        insist(not current,'事件资料对白环路异常')
    return policies,nodes,lines,owners

def normalized(s):
    """仅忽略空白、标点和拉丁大小写。纯省略号保留原符号，不能把空行变成对白。"""
    return re.sub(r'[^a-z0-9\u3400-\u9fff]','',s.lower()) or re.sub(r'\s','',s)

def signature(s):
    """使用相同的逐字 32 位索引，在内存核对发言者和正文。匿名题头不作签名。"""
    value=2166136261
    for ch in s:
        value=((value*16777619)^ord(ch))&0xffffffff
    return value

def match_line(ids,title,text):
    """据当前题头、正文和可能的对白编号找唯一编号。没有前序线索时只认资料中唯一整句。"""
    _,_,lines,_=source()
    clean=normalized(text)
    if not clean:
        return None
    full=signature(clean)
    chunks=None
    matches=set()
    # 同一题头与候选说话人比较时无需逐条重算。匿名题头仍只检查是否存在，不保存原文。
    head=signature(normalized(title)) if title else None
    # 过场后接手或刚才遇到未收录文字时，当前帧仍可能已经回到已知节点。
    # 不拿缺字的长句在所有节点里猜后继，同名同句仍保留歧义。
    for i in ids or lines:
        _,speaker,n,entire,parts=lines[i]
        if speaker==-1:
            if not title:
                continue
        elif speaker and speaker!=head:
            continue
        elif speaker==0 and title:
            continue
        if full==entire and n==len(clean):
            matches.add(i)
            continue
        # 仅长度至少 16 字时允许少量错字。四字一组，须有起止锚点，命中四分之三且长度接近。
        if not ids or n<16 or abs(len(clean)-n)>max(1,n//15):
            continue
        # 只有确实需要比对长句残字时才构造四字集合，多候选共享，仍保留歧义检查。
        if chunks is None:
            chunks={signature(clean[k:k+4]) for k in range(len(clean)-3)}
        if (parts[0] in chunks and parts[-1] in chunks and
                4*sum(h in chunks for h in parts)>=3*len(parts)):
            matches.add(i)
    return next(iter(matches)) if len(matches)==1 else None

def next_ids(action,rows):
    """依据本局已发步骤给出后续允许的对白、选项节点和是否允许离开事件。"""
    _,nodes,lines,owners=source()
    if action=='open_event':
        return {pair[0] for node,pair in nodes.items() if node%100==1},set(),False
    if action.startswith(('talk_','event_end_')):
        prev=int(action.rsplit('_',1)[-1])
        onward=lines[prev][0]
        if onward:
            return {onward},set(),False
        menus={nodes[n][1] for n in owners[prev] if nodes[n][1]}
        return set(),menus,not menus
    if action.startswith('answer_'):
        options=action[7:].split('-')
        ids={int(rows[k][field]) for k in options for field in ('成功节点','失败节点') if rows[k][field]}
        return {nodes[i][0] for i in ids},set(),not ids
    return set(),set(),False

def branch_after_answer(j,rows):
    """未知过渡句不抹去同房已答的分支。只给完全同名的战斗菜单消歧，不预测页面。"""
    opening=j.origin('open_event')
    if not opening:
        return set()
    for pos in range(j.seq-1,opening['n']-1,-1):
        row=j.history[pos]
        if row['state']!='发出':
            continue
        step=row['step']
        if step.startswith(('walk_','side_','back_','fight_','answer_free_')):
            break
        if step.startswith('answer_'):
            if j.receipt(step) is None or j.receipt(step)['n']<=row['n']:
                break
            keys=step[7:].split('-')
            if not all(key in rows for key in keys):
                break
            targets,_,_=next_ids(step,rows)
            return targets
    return set()


def menu_nodes(catalog,options,menus,targets,action,rows):
    """从完整实读选项反查节点，返回候选集合、空集或尚不可决定的空值。空集只表示真正的资料外菜单。"""
    groups=catalog.events(options)
    actual={int(g[0]['选择节点']) for g in groups}
    # 动画会把已点过的菜单多留几帧。沿用已发选项所属节点去重，不能把旧选项当下一道题。
    if action.startswith('answer_') and not action.startswith('answer_free_'):
        previous={int(rows[key]['选择节点']) for key in action[7:].split('-')}
        if actual&previous:
            return None
    if actual:
        if menus:
            # 前面的对白已能定位时只能交叉取交集，不能据错认的一行跳到另一条已知线路。
            actual=actual&menus
        elif targets:
            # 进入事件或选择之后，游戏可能直接显示下一道完整菜单，省略能识别的过渡句。
            # 只用这些节点消除歧义，不要求已读完每一句。资料外对白不强行推定战斗编号。
            _,nodes,_,owners=source()
            next_menus={nodes[n][1] for t in targets for n in owners.get(t,()) if nodes[n][1]}
            if next_menus:
                actual=actual&next_menus
        if not actual or options==('开启战斗',) and len(actual)!=1:
            return None
        return actual
    # 已有资料对应当前节点、上一菜单还在退场、选项缺行或疑似少了一个字时绝不能落入随机。
    if menus or len(options) not in (2,3):
        return None
    from difflib import SequenceMatcher
    known={normalized(r[k]) for r in rows.values() for k in ('原表选项','简中站异文') if r[k]}
    titles=tuple(normalized(t) for t in options)
    if len(set(titles))!=len(options) or any(not t or any(
            t==k or t in k or k in t or (abs(len(t)-len(k))<=1 and SequenceMatcher(None,t,k).ratio()>=.72)
            for k in known) for t in titles):
        return None
    return set()

def prior_answer(j,opening,actual,options,rows):
    """本次开启后，检查实际选项组或已知节点是否已提交。返回重复标志和不含正文的选项组标识。"""
    # 未收录菜单也可能在一帧对白后重新出现。以完整选项集合去重，不依赖动画中的题干和行序。
    # 仅用校验值阻止重选，不能据此判页、授权点击或代替游戏回执。旧版已知项仍按节点核查。
    key='同组选项 '+str(signature('|'.join(sorted(normalized(t) for t in options))))
    for row in j.history[opening['n']:]:
        step=row['step']
        if row['state']!='发出' or not step.startswith('answer_'):
            continue
        # 发出前必须是同名准备。中途撤销、未发和其他房间的同名选项不消耗这一次选择。
        origin=j.history[row['n']-2]
        if origin['state']=='准备' and origin['step']==step and origin['result']==key:
            return True,key
        if actual and not step.startswith('answer_free_') and any(
                int(rows[k]['选择节点']) in actual for k in step[7:].split('-') if k in rows):
            return True,key
    return False,key

def unlisted_choice(options):
    """只供清晰无价且不在资料库的普通事件选项调用。返回实读行号、内部行号标记和类别，不记对白文本。"""
    index=secrets.randbelow(len(options))
    return index,'free_'+str(index+1),'未收录随机'

# 这两组都是必选叙事分支。资料仅写惊吓或不利结果，无可比较的具体数额。
# 仍按现场整组文本核无标价、无明示损耗；任何新增操作、战斗或不同选项均不适用。
NARRATIVE={11002:frozenset(('躲在窗帘后','钻进床底')),21302:frozenset(('安抚工人','尽快离开'))}


def decision(catalog,options,allowed,*,plain=False):
    """返回现场行号、对应的全部选项号和取舍依据。同名合并只限各表的决策一致时。"""
    policies,_,_,_=source()
    groups=[g for g in catalog.events(options) if int(g[0]['选择节点']) in allowed]
    insist(groups and {int(g[0]['选择节点']) for g in groups}==allowed,'选项缺失、异文或实际事件线路不一致')
    choices=set(range(len(options)))
    preferred=set()
    collected=[[] for _ in options]
    kinds=set()
    narrative=(plain and len(allowed)==1 and len(options)==2
               and NARRATIVE.get(next(iter(allowed)))==frozenset(options))
    for group in groups:
        rule=policies[int(group[0]['选择节点'])]
        kinds.add(rule['策略'])
        veto=set(rule['排除选项号'].split('|'))
        for i,text in enumerate(options):
            # 与整组检索使用相同的空白和罗马数字规范化，不把近似字当作资料别名。
            matched=[r for r in group if any(_normalized(text)==_normalized(r[k])
                     for k in ('原表选项','简中站异文') if r[k])]
            insist(len(matched)==1,'当前行无法在候选节点唯一定位')
            row=matched[0]
            collected[i].append(row['选项号'])
            if (row['选项号'] in veto or row['失败节点'] or
                    row['风险']=='有代价' and not (narrative and rule['策略']=='随机' and not row['战斗编号'])):
                choices.discard(i)
            if row['选项号']==rule['优先选项号']:
                preferred.add(i)
    insist(choices,'本题没有已核无代价选项，保留事件及原局，未提交选择')
    insist(len(kinds)==1 and len(preferred)<=1 and preferred<=choices,'同名节点取舍冲突')
    kind=kinds.pop()
    if preferred:
        i=next(iter(preferred))
    else:
        insist(kind=='随机','没有本次完整决策')
        # 没有可比较的资料时等概率随机选择，避免偏向排序首项。
        i=secrets.choice(sorted(choices))
    return i,'-'.join(sorted(collected[i])),'无实价叙事随机' if narrative else kind
