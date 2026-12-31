"""实读末房出口和本次结算。局内结算与外部周奖励、下一局完全分开。"""
from modules.hotel import hotel_layout as layout
from modules.control.vision import position
from modules.hotel import hotel_pointer
from modules.hotel import hotel_vision as vision
from modules.combat import combat_tool
from modules.management.tools import story_skip
from modules.hotel.hotel_session import insist
from modules.hotel.hotel_lobby import page_label,readable
from modules.hotel.hotel_actions import stable,press,confirm,click
from modules.hotel.hotel_room import location,KEY,HOURGLASS

# 仅从现有右栏、交互行和结算内容区查找明确的文字证据。无实测的图标、灰度和金额不作推断。
# 这里只生成核对摘要，不返回可以传给 click 的点或 Control。
REWARD_AREA=((1000,236,1886,1025),)
REWARD_TEXT=(r'住宿激励|通关奖励',r'可领取|奖励可领取|已满足领取条件|领取条件已达成',
             r'消耗:?[1-9][0-9]{0,3}点?精力|(?:消耗精力|精力消耗):?[1-9][0-9]{0,3}|免费|无需消耗',
             r'领取|领取奖励|领取住宿激励|领取通关奖励')
UNAVAILABLE=('已领取','已领完','未达成','不可领取','无法领取','不足','未解锁','次数已满')


def compatible(title,button):
    return button in ('领取','领取奖励') or button=='领取'+title


def valid_summary(value):
    """由回执倒查本局实读字段，截断摘要、任意备注和面板外坐标不计胜。"""
    import re
    hit=re.fullmatch(r'(末房|结算) (\S+) (\S+) (\S+) (\S+)\(([0-9]{1,4}),([0-9]{1,4})\)',value)
    if not hit:
        return False
    labels=tuple(layout.word(v) for v in hit.groups()[1:5])
    x,y=map(int,hit.groups()[-2:])
    return (0<x<1920 and 0<y<1080 and position.inside(x,y,REWARD_AREA[0])
            and compatible(labels[0],labels[3])
            and all(re.fullmatch(rule,item) for rule,item in zip(REWARD_TEXT,labels)))


@vision.frame_value
def reward_fields(frame):
    """同一张图里的一组奖励标题、可领状态、完整精力报价和按钮。多组、已领、缺字都保持待核。"""
    import re
    from modules.hotel.hotel_reward_route import without_marker
    panel=without_marker(frame,layout.expanded(frame,REWARD_AREA))
    if panel.has('积分兑换'):
        # 右栏扩展后可能扫到结算积分。仅排除本帧完整列组中的同一实测标签，其他兑换仍阻断。
        from modules.hotel.hotel_defeat import result_header,metric_columns
        head=result_header(frame)
        columns=metric_columns(frame) if head and head[0]=='退房离店' else None
        if columns:
            panel=panel.without_controls(columns[2])
    if (panel.blocking_notice() or panel.has(*UNAVAILABLE,'是否','确认','取消','购买','支付','补充','兑换','放弃','充值')):
        return None,'遮挡、已领、不可领或其他资源提示'
    def unique(rule):
        hits=[t for t in panel.labels if t.bounds and t.sample is None and re.fullmatch(rule,layout.word(t.text))]
        if len(hits)!=1:
            return None
        hit=hits[0]
        if hit.confidence>=.65 and layout.reread(frame,hit,rule,score=.60):
            return hit
    title,ready,price,button=(unique(rule) for rule in REWARD_TEXT)
    absent=[name for name,value in (('标题',title),('可领条件',ready),('消耗与单位',price),
                                     ('独立按钮',layout.measured(button))) if not value]
    if absent:
        return None,'、'.join(absent)
    # 只接受同一列的独立文字控件。横向按一列搜索余量核归属，
    # 行内价签可紧邻按钮；相互重叠、标题下有多组操作时不拼接。
    if not (title.bounds[3]<=min(ready.bounds[1],price.bounds[1],button.bounds[1])
            and ready.bounds[3]<=button.bounds[1] and abs(price.y-button.y)<=position.RADIUS
            and max(abs(v.x-button.x) for v in (title,ready,price))<=position.RADIUS):
        return None,'奖励栏归属或控件顺序'
    for a,other in ((button,price),(button,ready),(ready,price)):
        l,t,r,b=other.bounds
        if max(l,a.bounds[0])<min(r,a.bounds[2]) and max(t,a.bounds[1])<min(b,a.bounds[3]):
            return None,'奖励控件边界重叠'
    if panel.without_controls(price).has('消耗','免费','花费','扣除'):
        return None,'存在其他费用提示'
    if not compatible(layout.word(title.text),layout.word(button.text)):
        return None,'奖励标题与按钮冲突'
    return (title,ready,price,button),''

def reward_reading(frame):
    return reward_fields(frame)[0]


def observed_reward(ctx):
    """凭据只属于本局登记，原档接手与另一个新局不能继承。"""
    proof=getattr(ctx,'hotel_reward_proof',None)
    return proof[1] if proof and proof[0]==ctx.journal.begin else None

def bound_exit(ctx):
    """已核末房任务只沿用本局进度，退房、换局和新执行器不沿用。"""
    j=getattr(ctx,'journal',None)
    bound=getattr(ctx,'hotel_checkout_site',None)
    from modules.hotel.hotel_room import bound_room
    if (bound and j and j.active and bound[:2]==(j.begin,j.rounds) and not j.issued('checkout')
            and bound_room()==bound[2]):
        return bound[2]


def objective(frame):
    """末房胜利后继续查当前结算指引，不再逐步重读不会变化的进度。"""
    at=bound_exit(vision.controller()) or location(frame)
    # 在出口前实见满血，发光的门挡住了血条左端，末房指引与交互仍完全可读。
    # 已结束战斗，用本房进度、场上操控和“交互后结算本局”判定，退房仍须复核专属 F 行。
    if not at or at[2]!=at[3] or not hotel_pointer.captured(frame) or not combat_tool.clear(frame):
        return False
    return _checkout_objective(frame)


@vision.frame_value
def _checkout_objective(frame):
    """同一结算图只读一次任务文字。原局、操控、遮挡和实际交互由调用者另验。"""
    from modules.hotel.hotel_room import field_goal
    goal=field_goal(frame)
    if goal:
        return goal=='交互后结算本局'
    if any(t=='交互后结算本局' and readable(q) for t,q in
           vision.words_at(vision.panel(frame,'房内'),(71,284,241,324),(74,289,238,325),(74,289,222,325))):
        return True
    # 横转时指引末尾会粘连成省略号。整行区域仍能核清七个字和原来位置。
    return bool(page_label(frame,'交互后结算本局',(71,284,241,324)))

def battle_history(ctx):
    """返回本局登记后的记录。只认同局已确认进战，供失败回厅和末房离店分别判断。"""
    j=ctx.journal
    insist(j.active,'本局已结清或未登记')
    history=j.history[j.begin:]
    insist(any(battle_room(row) for row in history),'缺少本局的战斗回读')
    return history

def restored_candidate(row):
    """同局续订、原生脱困后若稍晚才出现战斗 HUD，只提供候选房号，实战首帧再登记。"""
    import re
    if not row or row['state']!='确认':
        return None
    step=row['step']
    if step=='city_rejoin':
        restored=re.fullmatch(r'同局恢复 \S+ [IV]+ 第([1-9]\d?)/[1-9]\d?房 · (?:沙漏|进场)',row['result'])
        return int(restored[1]) if restored else None
    if step.startswith('rematch_') and step[8:].isdecimal():
        index=int(step[8:])
        if row['result'] in (f'重新挑战 · 第{index}房 · 沙漏',f'重新挑战 · 第{index}房 · 进场'):
            return index
    if step.startswith('unstick_') and step[8:].isdecimal() and row['result'].startswith('脱困后已回同房 · '):
        parts=row['result'].split('|')
        if len(parts)>=4 and parts[2]==step[8:]:
            return int(parts[2])
    return None


def battle_room(row):
    """由已回读的沙漏、事件或穿门开战记录取真实房号，未发和同房移动一律不计。"""
    step=row['step']
    if row['state']=='观察' and step.startswith('battle_resume_') and row['result'].startswith('同房恢复 '):
        return int(step.rsplit('_',1)[1])
    if row['state']=='观察' and step.startswith('battle_entry_') and row['result'].startswith('关联过门 '):
        return int(step.rsplit('_',1)[1])
    if row['state']!='确认':
        return None
    if step=='city_rejoin' and row['result'].endswith((' · 战斗暂停',' · 战斗')):
        import re
        found=re.fullmatch(r'同局恢复 \S+ [IV]+ 第([1-9]\d?)/[1-9]\d?房 · 战斗(?:暂停)?',row['result'])
        return int(found[1]) if found else None
    if step.startswith('unstick_') and step[8:].isdecimal():
        n=int(step[8:])
        return n if row['result']==f'脱困后进入战斗 · 第{n}房' else None
    if step.startswith(('fight_','zone_','rematch_')) and step.split('_',1)[1].isdigit():
        n=int(step.split('_',1)[1])
        return n if row['result']==f'第{n}房 · 已进入战斗' else None
    if step.startswith(('walk_','back_','side_')):
        # back_lobby 是回大厅，不属于 back_房号_门名。
        parts=step.split('_',2)
        if len(parts)!=3 or not parts[1].isdecimal():
            return None
        idx=int(parts[1])+1
        if row['result']==f'穿门直接开战 · 第{idx}房待战后复核':
            return idx
    return None

def terminal(ctx,index):
    """本轮最后一场已进战房号必须与当前实读末房一致，普通房战斗和历史通关不能替代。"""
    history=battle_history(ctx)
    latest=next((number for row in reversed(history) if (number:=battle_room(row))),None)
    insist(index and latest==index and not any(r['step']=='defeat' for r in history),
           '末房房号与本局最后一次进战不符')
    return history

def registered_exit(ctx,frame):
    """退房移动和临按共用相同的登记、已知总房数及本帧末房校验。"""
    from modules.hotel.hotel_routes import active_goal
    from modules.hotel.hotel_city import known_room
    j=ctx.journal
    if not j.active:
        return None
    bound=bound_exit(ctx)
    if bound:
        return bound if objective(frame) else None
    goal=active_goal(j)
    at=location(frame)
    if not at or at[:2]!=(goal.theme,goal.rank) or at[2]!=at[3]:
        return None
    total=known_room(j,*at[:3],whole_run=True)
    if total is not None and total!=at[3]:
        return None
    start=j.origin('fight_'+str(at[2]))
    if start and start['result'].startswith(('沙漏 F · ','事件选项 · ')):
        if start['result'].rsplit(' ',1)[1]!=f'{at[2]}/{at[3]}':
            return None
    if objective(frame):
        from modules.hotel.hotel_room import remember_room
        remember_room(at)
        ctx.hotel_checkout_site=(j.begin,j.rounds,at)
        return at


def prompt(frame):
    """仅接受目标栏、F 键帽和退房离店完整名称。其他交互不在此处理。"""
    return interaction_label(frame) if objective(frame) else None

@vision.frame_value
def interaction_label(frame):
    """只在调用方已核同帧结算指引后查交互条，避免在同帧重读任务和房号。"""
    if layout.interaction_row(frame,'退房离店') is None:
        # 蓝门竖框穿过 F 右侧图标，长行 OCR 隔一帧才恢复。按实际 F 与字界单独读，
        # 只供退房行，后面的结算指引和同排领取等冲突仍需核对。
        hit=layout.one(frame,'退房离店',(1044,543,1176,586))
        if not hit or not hit.bounds:
            return None
        band=layout.expanded(frame,((891,530,1354,602),))
        if not layout.interaction_key(frame,hit,band):
            return None
        if any(t.bounds and t.confidence>.46 and t.bounds[0]>=hit.bounds[2]
               and abs(t.y-hit.y)<=max(10,hit.bounds[3]-hit.bounds[1])
               and any(c.isdigit() or c in '¥￥$' for c in t.text) for t in band.labels):
            return None
    # 整行只负责否决另一种交互、费用或确认。无需在透明底上再次认出完全相同的四个字。
    view=layout.expanded(frame,[(995,524,1320,608),(684,627,1240,772)]).safe()
    from modules.hotel.hotel_reward_route import without_marker
    view=without_marker(frame,view)
    proof=reward_reading(frame) if view.has('领取','消耗','住宿激励') else None
    if proof:
        # 只有完全位于 F 行右侧的独立说明才可排除，重叠时保留原风险。
        line=layout.interaction_label(frame,'退房离店')
        if line and all(t.bounds[0]>line.bounds[2] for t in proof):
            view=view.without_controls(*proof)
    if not view.blocking_notice() and not view.has('放弃','继续','是否','确认','重试','精力','消耗','领取','购买','住宿激励'):
        return True
    return None

def leave(ctx,*,visible=None):
    """末房明确指示交互结算，且中央完整键帽文字持续出现，才单独发一次 F。"""
    def destination(frame):
        """一次读取同帧末房与 F，不能用上一张图的键帽拼接另一房的房号。"""
        return registered_exit(ctx,frame) if interaction_label(frame) else None
    current=None
    if (visible is not None and visible is ctx.hotel_last_frame and ctx.hotel_read_epoch==ctx.focus_epoch
            and not ctx.focus_pending.is_set()):
        current=destination(visible)
    if not current:
        current=stable(ctx,destination,seconds=1.2,frames=1)
    insist(current and current[2]==current[3],'还未核实末房退房离店交互')
    terminal(ctx,current[2])
    insist(not ctx.journal.pending and not ctx.journal.issued('checkout'),
           '退房已发，须先核对后继页')
    ctx.note('末房 · F 退房离店')
    total=str(current[3])
    def ready(frame):
        return bool(destination(frame)==current and hotel_pointer.locked(ctx,frame))
    press(ctx,'checkout',ready,
          detail=current[0]+' '+current[1]+' '+total+'/'+total)
    # 结算等待交还页面分派，旧任务仍在时只能观察，不能重新按 F。

def receipt(frame,rank,rooms):
    """退出只依赖本局完整房数和退房页。左下角随周进度可显示一到三列，按实际栏目记日志。"""
    return layout.remember(frame,('本局退房结算',rank,rooms),lambda:_receipt(frame,rank,rooms))


def _receipt(frame,rank,rooms):
    import re
    from modules.hotel.hotel_defeat import result_header,exit_control
    if result_header(frame)!=('退房离店','难度'+rank,rooms) or not exit_control(frame,'退房离店'):
        return None
    fields=[]
    labels=layout.expanded(frame,[(342,630,892,848)]).labels
    for name,short in (('每周报酬','每周'),('会员特权','会员'),('积分兑换','积分')):
        titles=[a for a in labels if a.text==name and a.bounds and vision.page_score(a.confidence)]
        if len(titles)!=1:
            continue
        col=titles[0]
        values=[layout.word(a.text).strip('()') for a in labels if a.bounds and a.y>col.y
                and col.bounds[0]<=a.x<=col.bounds[2] and vision.page_score(a.confidence)
                and re.fullmatch(r'0|\+[0-9]{1,5}|\+[0-9]{1,2},[0-9]{3}',layout.word(a.text).strip('()'))]
        if len(values)==1:
            fields.append(short+values[0])
    return tuple(fields) or ('未读到附加积分',)

def result_visible(frame):
    """退出转场仍见原页时，不把底层层级或大厅当成来自退出动作的回执。"""
    from modules.hotel.hotel_defeat import RESULT_BOXES,failure_heading,points_header
    return bool(layout.matches(frame,RESULT_BOXES[0],r'退房离店|住宿中止')
                or page_label(frame,'重新挑战',RESULT_BOXES[-1])
                or page_label(frame,'退出',RESULT_BOXES[-2]) or failure_heading(frame) or points_header(frame))


def returned(frame):
    """退房或明确战败后只定位当前返回页，不在此重复读结算、推荐等级或整套阵容。"""
    # 只有这个阶段才允许以一枚目标判页。层级详情右下「登记入住」与大厅底部主题处于不同列。
    # 核实满进度及三项实际增量后再退出。退出后不再依赖右栏「通关周功绩」等说明。
    from modules.hotel.hotel_lobby import theme_mark
    if not story_skip.clickable() or result_visible(frame):
        return None
    p=layout.expanded(frame,[(1454,950,1817,1026),(684,354,1240,772)]).safe()
    if p.dialog() or p.blocking_notice() or p.has('确认','是否','取消','放弃','重试'):
        return None
    from modules.hotel.hotel_tier import entry_button
    entry=entry_button(frame)
    if entry and entry.text in ('登记入住','配置阵容'):
        from modules.hotel.hotel_routes import active_goal
        from modules.hotel.hotel_push import visible_theme
        owner=vision.controller()
        j=getattr(owner,'journal',None)
        theme=visible_theme(frame)
        if not j or not j.entry or theme!=active_goal(j).theme:
            return None
        return theme+' · 可登记'
    if theme_mark(frame):
        return '希尔伯特旅馆大厅'
    return None

def settle(ctx,*,once=False,visible=None):
    """对本局结算按一次左侧退出。已发退出时仅核实到达目标，不点右侧重开。"""
    j=ctx.journal
    # 取到的是本局已登记的一次 F。只认同一主题、实读总房数及其进战记录。
    proof=j.origin('checkout')
    insist(proof and proof['result'].count(' ')==2 and len(j.issued('checkout'))==1,'未记录本轮唯一离店交互')
    theme,rank,rooms=proof['result'].split()
    index,sep,total=rooms.partition('/')
    from modules.hotel.hotel_routes import active_goal
    insist(active_goal(j).name==theme+' '+rank and sep and index.isdigit() and index==total,
           '未记录本次末房的完整信息')
    terminal(ctx,int(index))
    if j.pending!='settle':
        # 本局登记、末房及实见左右按钮足够决定退出。积分只读一遍，不要求退场动画中数值不变。
        prefix='难度 '+rank+' '+rooms+' 结算 '
        from modules.hotel.hotel_defeat import result_header,exit_control
        def left(frame):
            if story_skip.clickable() and result_header(frame)==('退房离店','难度'+rank,rooms):
                return exit_control(frame,'退房离店')
        epoch=ctx.focus_epoch
        hit=(left(visible) if visible is not None and visible is ctx.hotel_last_frame
             and getattr(ctx,'hotel_dispatch_epoch',None)==ctx.hotel_read_epoch==epoch
             and not ctx.focus_pending.is_set() else None)
        if not hit:
            hit=stable(ctx,left,seconds=1.6,frames=1)
        insist(hit,'尚未确认本局满房结算和左侧退出')
        if j.pending=='checkout':
            info=receipt(ctx.hotel_last_frame,rank,rooms)
            insist(info,'等待本局满房结算')
            confirm(ctx,'checkout',prefix+' '.join(info))
        last=j.receipt('checkout')
        insist(not j.pending and last and last['n']>proof['n'] and last['result'].startswith(prefix),
               '原退房动作和结算不符')
        # 各档单独结算。已经登记的实领只取本局确认行，未开启或没有足额精力都直接退房。
        if j.receipt('incentive_close'):
            from modules.hotel.hotel_incentive import update_summary
            update_summary(ctx)
        else:
            ctx.hotel_prize_summary=None
        detail=ctx.hotel_prize_summary or '本局未领取住宿激励'
        from modules.hotel.hotel_actions import send_located
        send_located(ctx,'settle',left,'退房结算完成 · '+detail+' · 仅退出本局',detail,hit,epoch)
    # 从退出到回读默认详情用了 26 秒。压到旧时限边缘时只延长观察，不再点退出。
    if once:
        # 主流程交回全页分派，看到层级或大厅均能接手。此处不再等待固定返回页。
        return
    # 本局结果已在 checkout 确认。这里的等待只服务于退出转场，不再套外层四次整段重试。
    page=stable(ctx,returned,seconds=38,frames=1)
    insist(page,'已退出结算页，等待核实后继入口')
    confirm(ctx,'settle',page+' · 已退出第'+str(j.rounds)+'局')
    ctx.hotel_destination=(j.seq,ctx.focus_epoch,page)
    return page

def back_button(frame,*,contains=None,control=False):
    """旅馆层级详情右上返回符号。核对独立金色左箭头和上下横画，排除规则说明。"""
    import cv2
    # 已按本局返回页确定详情。这里仅复核本次要操作的返回箭头，弹层和指针变化都不点。
    if not story_skip.clickable():
        return None
    p=layout.expanded(frame,[(703,411,1215,741)]).safe()
    if (p.blocking_notice() or p.has('是否','确认','取消','放弃','重试','支付','领取','消耗','返回主菜单',
                                   '终止','覆盖','继续入住','登录','验证','复活','重置')):
        return None
    # 在右上完整搜索区按外形与两条横向笔画找返回图标，不能把近旁关闭或文字当作它。
    box=(1811,33,1879,87)
    # 给位移端点的箭头及发光轮廓留边，额外像素不改变允许的实测中心。
    l,t,r,b=position.expand((box[0]-14,box[1]-14,box[2]+14,box[3]+14))
    blue,green,red=frame[t:b,l:r].astype('int16').transpose(2,0,1)
    # 从选人页关闭标志回到层级，悬停下原金色掩码只剩 22×29 右弯。
    # 无完整候选时加入浅金与白光，只认本帧的完整箭形，绝不借用上次落点。
    def candidates(mask):
        hits=[]
        for x,y,w,h,n in cv2.connectedComponentsWithStats(mask)[2][1:]:
            if not (34<=w<=71 and 27<=h<=58 and .94<=w/h<=1.68 and .15*w*h<n<.46*w*h):
                continue
            cx,cy=int(l+x+w//2),int(t+y+h//2)
            if not position.near(cx,cy,1846,60) or x<=0 or y<=0 or x+w>=r-l or y+h>=b-t:
                continue
            # 以实测包围盒归一回原 52×41 箭头。上横与底边在各自带内找连续亮行，
            # 不要求抗锯齿后仍落在第 10 到 13 行。
            art=cv2.resize(mask[y:y+h,x:x+w]*255,(52,41),interpolation=cv2.INTER_AREA)>110
            rows=art.sum(1)
            def band(lo,hi):
                return max(sum(rows[i:i+4]) for i in range(lo,hi-3))
            if band(5,21)>103 and band(31,41)>119:
                hits.append(((cx,cy),(l+x,t+y,l+x+w,t+y+h)))
        return hits
    hits=candidates(((red>156)&(green>130)&(red-blue>29)&(red-green>2)).astype('uint8'))
    if not hits:
        hits=candidates(((red>151)&(green>118)&(red>=blue-6)).astype('uint8'))
    if len(hits)!=1:
        return None
    center,(left,top,right,bottom)=hits[0]
    if contains is not None and not (left<=contains[0]<right and top<=contains[1]<bottom):
        return None
    if control:
        return layout.Control('旅馆详情返回',center,(left,top,right,bottom))
    return center


def back_lobby(ctx,*,visible=False):
    """从本轮结算确认后的单层详情退回旅馆大厅。没有重开或者点击周报酬。"""
    from modules.hotel import hotel_lobby as lobby
    j=ctx.journal
    insist(not j.active and j.rounds>0,'仅在本局结清后回读大厅')
    if j.pending!='back_lobby':
        last=j.prior
        insist(not j.pending and last and last['step'] in ('settle','lost'),'未确认本局结算或战败后继')
        # 同一进程刚确认去向后不再判页。跨焦点或重启时仅重看当前操作的标志。
        dest=getattr(ctx,'hotel_destination',None)
        from modules.hotel.hotel_routes import active_goal
        name=active_goal(j).theme
        present=(name+' · 已回层级' if visible else
                 dest[2] if dest and dest[:2]==(j.seq,ctx.focus_epoch) else stable(ctx,returned,seconds=7,frames=1))
        if present=='希尔伯特旅馆大厅':
            ctx.note('已在大厅，省略返回')
            return lobby.progress(ctx,arrived=True)
        insist(present and present.startswith(name+' · '),'需要核实主题与入住状态')
        def back(frame):
            from modules.hotel.hotel_push import visible_theme
            return back_button(frame,control=True) if visible_theme(frame)==name else None
        click(ctx,'back_lobby',back,'返回旅馆大厅核对进度')
    if visible:
        return
    insist(stable(ctx,lobby.theme_mark,seconds=9,frames=1),'等待原大厅回读，禁止重复返回')
    confirm(ctx,'back_lobby','已返回旅馆大厅')
    return lobby.progress(ctx,arrived=True)
