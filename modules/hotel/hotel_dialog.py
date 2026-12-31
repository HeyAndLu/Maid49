"""根据当前房内的交互和后继证据推进事件，绝不按住跳过或重复选项。"""
from modules.hotel import hotel_layout as layout
from modules.control.vision import position
import re
from dataclasses import replace
import unicodedata
import time
import cv2
import numpy as np
from modules.hotel import hotel_vision as vision
from modules.management.tools import story_skip
from modules.hotel.hotel_session import insist
from modules.hotel.hotel_actions import confirm,stable,send_located
from modules.hotel.hotel_event import event_stage,gain_exit
from modules.hotel.hotel_decision import source,match_line,next_ids,decision,normalized,menu_nodes,unlisted_choice,prior_answer

def dialogue_rows(page,choices):
    """只认实测称呼及其后的连续正文，优先保留独立菜单行、代价和弹窗控件。"""
    lines=[t for t in page.labels if t.bounds and t not in choices and t.confidence>.52
           and position.inside(t.x,t.y,(530,820,1420,973))]
    heads=[t for t in lines if position.inside(t.x,t.y,(530,828,1032,870))
           and any(28<=other.y-t.y<=64 for other in lines)]
    if not heads:
        return None
    sy=min(t.y for t in heads)
    title=[t for t in heads if abs(t.y-sy)<=12]
    body=[t for t in lines if 24<=t.y-sy<=125]
    if not title or not body:
        return None
    return sy,title,body

# 部分费用只写在问题正文，选项可能仅写“开启战斗”。保留普通叙事及正向奖励中的数字。
_LOSS=re.compile(
    r'[￥¥$]|(?:消耗|支付|花费|耗费|扣除|扣减|缴纳|献出|失去|损失|付出|售价|标价|费用|代价)'
    r'.{0,8}?(?:\d|招待券|生命|体力|精力|血量|金币|代币|礼宾卡|催化剂|纪念品)'
    r'|(?:生命(?:值)?(?:上限)?|血量|体力|精力|招待券|金币|代币|HP)'
    r'(?:[:：]|将|会|被|直接|当前|立即|永久|额外|暂时){0,5}'
    r'(?:[-−﹣–—↓]|降低|下降|减少|损失|扣除|扣减|削减)'
    r'(?:了|至|为|到|原来|原有|原先|当前|初始|剩余|最大|上限|的|[:：]){0,6}\d'
    r'|(?:降低|下降|减少|损失|扣除|扣减|削减)(?:了|至|为|到|原来|原有|当前|自身|最大|剩余|的){0,5}'
    r'\d+(?:\.\d+)?(?:%|个|张|点|枚)?(?:的)?(?:当前|自身|最大|剩余|入住)?(?:招待券|生命|血量|体力|精力|金币|代币|HP)'
    r'|\d+(?:\.\d+)?(?:%|个|张|点|枚)?(?:的)?(?:生命值?|血量|招待券|体力|精力|代币|金币|HP)'
    r'(?:将|会|被|直接|立即){0,4}(?:降低|减少|损失|扣除|扣减|削减)'
    r'|[-−﹣–—↓]\d+(?:\.\d+)?(?:%|(?:个|张|点|枚)?(?:招待券|生命|血量|体力|精力|金币|代币|HP))',
    re.IGNORECASE)

# 简中选项「减脂沙拉」实机读成「減脂沙拉」。仅统一无歧义字形，费用、选项和题干共用。
# 不改字框、概率、选项顺序和题意。数值、符号、缺字和不同词一律不由此补全。
SAME_WORDS=str.maketrans({'減':'减','費':'费','價':'价','體':'体','幣':'币','損':'损','購':'购',
                          '買':'买','換':'换','擊':'击','戰':'战','鬥':'斗','獎':'奖','領':'领',
                          '復':'复','數':'数','確':'确','認':'认','選':'选','擇':'择','歡':'欢',
                          # 右栏实读「特別满意」。三项同样先作字形归一，再校对本题分支。
                          '別':'别','滿':'满','當':'当','項':'项','獲':'获','給':'给','應':'应',
                          '開':'开','啟':'启','繼':'继','續':'续','離':'离','進':'进','對':'对',
                          '這':'这','個':'个','過':'过','問':'问','題':'题','幫':'帮','點':'点'})

def stated_cost(text):
    """仅检查当前题干或一项完整选项，保留负号，避免规范化菜单时抹掉实际扣减。"""
    return bool(_LOSS.search(''.join(unicodedata.normalize('NFKC',text.translate(SAME_WORDS)).split())))


def scenery(frame,label):
    """事件对白右侧可能保留场景中的随机事件牌。仅排除与真实气泡同排的路标，不把其他文字当背景。"""
    if not label.bounds or layout.word(label.text) not in ('随机事件','机事件','随机事'):
        return False
    from modules.hotel.hotel_event import event_target
    sign=event_target(frame)
    return bool(sign and sign.name=='随机事件' and
                position.inside(label.x,label.y,(sign.x-sign.size//2,sign.y-sign.size//3,
                                                 sign.x+sign.size//2,sign.y+sign.size//3)))


@vision.frame_value
def event_panel(frame):
    """事件进行中只看实际题面、选项和遮挡，左上角进度与对白操作无关。"""
    raw=layout.expanded(frame,[(525,811,1426,973),(1220,337,1883,812),
                               (608,362,1207,789),(1444,821,1888,970)])
    if any(t.text.translate(SAME_WORDS)!=t.text for t in raw.labels):
        raw=replace(raw,labels=tuple(replace(t,text=t.text.translate(SAME_WORDS)) for t in raw.labels))
    choices=[t for t in raw.labels if t.bounds and t.confidence>.51
             and position.inside(t.x,t.y,(1221,399,1882,737))
             and position.inside(t.bounds[0],t.y,(1260,399,1347,737)) and not scenery(frame,t)]
    measured=dialogue_rows(raw,choices)
    lines=(measured[0],tuple(measured[1]),tuple(measured[2])) if measured else None
    return raw,tuple(choices),lines


def dialogue_visible(frame):
    """来路由本局事件凭据确定，这里只回答当前是否有对白或选项，不能决定点哪一项。"""
    if not story_skip.clickable():
        return False
    raw,choices,lines=event_panel(frame)
    # 在已打开事件的上下文里，称呼和下方正文足以识别本页。箭头可能被光标遮住或正在闪烁。
    return bool(lines and not raw.blocking_notice() and not raw.dialog())


def display(frame,targets):
    """按本帧分辨菜单和对白。targets 仅用于查实对白编号，不能决定这一帧有没有菜单。"""
    if not story_skip.clickable():
        return None
    # 右侧选项、费用与弹窗仍按实景判断。
    # 左下对白和右侧选项独立搜索，用题头与首行的相对关系分行。重叠时先让完整选项占位。
    raw,choices,measured=event_panel(frame)
    if (not measured or raw.blocking_notice() or
            raw.has('确认购买','支付','精力','充值','兑换','代价','售价','扣除','花费','招待券不足')):
        return None
    sy,speakers,lines=measured
    bottom=[*speakers,*lines]
    shell=raw.without_controls(*bottom).safe()
    if (shell.dialog() or shell.blocking_notice()
            or shell.has('确定','确认','取消','是否','失去','支付','剩余','标价','消耗','精力','代价','售价',
                         '付费','放弃','删除','花费','扣除','重试','重置','投入','替换','招待券不足')):
        return None
    title=''.join(t.text for t in sorted(speakers,key=lambda u:u.x))
    body=''.join(t.text for t in sorted(lines,key=lambda l:(l.y//13,l.x)))
    ordered=sorted(choices,key=lambda t:(t.y,t.x))
    blocks=[(t.y,t.x,t.text,t.confidence) for t in ordered]
    if blocks:
        # 两行事件现场纵距 70。研判每一行左缘和完整文字，同列价码或缺行均不能自动选择。
        if not title or not body or not 1<=len(blocks)<=3 or stated_cost(title+body):
            return None
        # 独立价格或损耗有时与题干分行。剔除正文前采到的原文字仍须检查，资料内战斗也不例外。
        if any(stated_cost(t.text) for t in raw.labels if t.bounds and t.confidence>=.48):
            return None
        if any(not position.inside(x,y,(1221,399,1882,737)) or not vision.page_score(q) for y,x,t,q in blocks):
            return None
        # 动效会改变行距。按实测字框的上下顺序分行，同一行中的残字不能当作另一个选项。
        if not all(u.bounds[3]<=v.bounds[1] for u,v in zip(ordered,ordered[1:])):
            return None
        # 逐行核价与身份，已收录的事件也要检查新增的标价、货币符号和单字费用。
        for item in choices:
            l,t,r,b=item.bounds
            row=layout.clip(frame,(l-65,t-10,r+440,b+10))
            if (not l<item.x<r or not t<item.y<b or r>=1919 or
                    re.search(r'[￥¥$]|[0-9]+(?:券|元)|支付|消耗|充值|售价|扣除|购买|花费|兑换|体力|精力',item.text)):
                return None
            if any(a is not item and a.confidence>=.48 and row[0]<=a.x<row[2] and row[1]<=a.y<row[3]
                   and re.search(r'[\w￥¥$]',layout.word(a.text)) for a in raw.labels):
                return None
        # 临按比较同一题面、实际选项及落点，不将题面写入日志。
        question=normalized(title),normalized(body)
        # 仅对资料外菜单加一道限定。段落要读齐，首尾两行对齐，选项均为完整短句，
        # 没有数量、货币、确认、战斗或离场字样。已知菜单仍由原始资料逐行验选与排除。
        unknown=(len(blocks) in (2,3) and len(question[1])>=4 and
                 all(re.fullmatch(r'[一-龥]{2,16}[！!？?。]?',t) for y,x,t,q in blocks)
                 and not raw.has('支付','售价','扣除','消耗','招待券','精力','体力','花费','代价','购买',
                    '兑换','失去','损失','刷新','放弃','确认','继续挑战','重试','复活','退出','开启战斗',
                    '领取','充值','重置','丢弃','替换','销毁','重新','挑战','战斗','费用','付费','代币','回收',
                    '券','金币','货币','付出','献出','出售','交易','扣减','缴纳','补充','回购','耗费'))
        controls=tuple(layout.measured(t) for t in ordered)
        if not all(controls):
            return None
        return 'menu',tuple(t for y,x,t,q in blocks),question,controls,unknown
    number=match_line(targets,title,body)
    if not number:
        # 总厨最后一句，整块识别漏掉句首横画“一”。重读实际行框，不猜字也不放宽对白签名。
        lines=sorted((t for t in bottom if 24<=t.y-sy<=125),key=lambda t:t.y)
        if 1<=len(lines)<=3:
            l,y,r,b=lines[0].bounds
            first=vision.words_at(frame,layout.clip(frame,(l-8,y-4,r+5,b+4)))[0]
            if vision.page_score(first[1]) and len(first[0])>=5:
                number=match_line(targets,title,first[0]+''.join(t.text for t in lines[1:]))
    if number:
        return 'line',number
    # 打字中或未收录的对白只能推进底部箭头，不从残句猜选项。
    if title and len(normalized(body))>=4 and pulse_state(frame)=='对白':
        return 'unlisted',0
    return None

def observed_end(j,frame):
    """后继由实际叠层或本次事件的完整选门指引决定，不能用透出的底页结清。"""
    from modules.hotel.hotel_pages import offer_overlay
    shown=offer_overlay(frame)
    if shown:
        return shown.kind,None
    state=gain_exit(j,frame,event=True)
    return ('出口',state) if state else None


def finish(ctx):
    """识别事件后的免费分支。已发的奖励交由各自回执处理，不能重开原事件。"""
    j=ctx.journal
    after=stable(ctx,lambda frame:observed_end(j,frame),seconds=7,identity=lambda v:v[0])
    insist(after,'事件结尾已发送，需确认后继类型')
    if after[0]=='出口':
        state=after[1]
        confirm(ctx,j.pending,'事件结束实读第'+str(state[0])+'房选门')
        ctx.hotel_menu_choice=ctx.hotel_pulse=None
        return state
    # 纪念品与另两类同走整组识别和原单确认，避免带着事件尾单直接预选。
    from modules.hotel.hotel_flow import clear_reward
    return clear_reward(ctx)

# 事件对白的持续动作只用于底部小箭头。坐标来自本机 1920×1080，右侧选项与底部落点相隔数百像素。


def segment(line,rows):
    """入参为本次确实读到的起句和事件表。找出这段对白能通往的选项，绝不把预期末句记成已读。"""
    _,_,lines,_=source()
    allowed=set()
    # 资料单段最长七句，第八次仅作损坏或环路保护，不按台词数量预排游戏点击。
    for _ in range(8):
        insist(line in lines and line not in allowed,'事件对白线路不完整')
        allowed.add(line)
        if not lines[line][0]:
            _,menus,end=next_ids('talk_'+str(line),rows)
            return allowed,menus,end
        line=lines[line][0]
    insist(False,'事件对白线路超出本批资料')


def dialogue_obstacle(frame,arrow):
    """先识别右侧菜单。中央亮块只用于定位，必须识别到实际弹窗、按钮或收费文案才算遮挡。"""
    menu=(1250,363,1380,775)
    center=(673,405,1204,778)
    x,y,r,b=position.expand((520,363,1572,974))
    marks=cv2.inRange(frame[y:b,x:r],(204,204,204),(255,255,255))
    joins=cv2.dilate(marks,np.ones((3,12),'uint8'))
    rows=[]
    dialogue=None
    for u,v,w,h,area in cv2.connectedComponentsWithStats(joins)[2][1:].tolist():
        if w<35 or not 10<=h<=51 or area<120:
            continue
        left,cy=x+u+5,y+v+h//2
        if position.inside(left,cy,menu):
            # 正文半句从 1109 起，恰落入菜单扩展边带。先查此段是否属于同帧完整正文。
            # 选项与正文同屏时，只有被实际整行覆盖的碎片才可排除。支付等词始终单独拦截。
            if arrow is None:
                return '菜单'
            if not position.inside(left,cy,(525,811,1426,973)):
                # 右侧家具的高光和两三个字一样宽。亮条只引导读真正的选项行，
                # 暂无可见文字且同房箭头还在时继续底部对白，不能凭高光操作选项。
                zone=layout.clip(frame,(min(1206,left-56),cy-h-12,1880,cy+h+12))
                options=vision.sections(frame,(zone,))
                if (options.blocking_notice() or options.dialog() or
                        any(a.bounds and re.search(r'[一-龥0-9￥¥$]',a.text) and not scenery(frame,a)
                            for a in options.labels)):
                    return '菜单'
                continue
            if dialogue is None:
                dialogue=measured_dialogue(frame)
            def same_line(item):
                l,t,r,b=item.bounds
                # 正文从菜单左侧开始，白字连通块经水平膨胀各多出约半个卷积核。
                return (not position.inside(l,item.y,menu) and t<=cy<b and l<=left and x+u+w-6<=r+(b-t)//2
                        and not stated_cost(item.text))
            if sum(same_line(item) for item in dialogue)!=1:
                return '菜单'
        if position.inside(x+u+w//2,cy,center):
            rows.append((x+u,y+v,w,h))
    if not rows or arrow is None:
        return None
    # 继续箭头仍在时，背景人物、浮标残字及封门红光也可能跨入中央。
    # 交叉光中部 44×16 被判遮挡，根因是把所有非正文亮条当成弹窗。
    # 批量读可疑控件的实际行，不再猜背景是什么，也不逐帧重新识别事件浮标。
    checks=tuple(dict.fromkeys(layout.clip(frame,(l-24,t-9,l+w+24,t+h+9)) for l,t,w,h in rows))
    labels=vision.sections(frame,checks)
    if (labels.blocking_notice() or labels.dialog() or
            labels.has('确认','确定','取消','支付','购买','兑换','消耗','是否','充值','费用','扣除',
                       '放弃','退出','领取','中止','重新登录','账号验证','连接中断') or
            any(t.bounds and stated_cost(t.text) for t in labels.labels)):
        return '遮挡'
    return None


@vision.frame_value
def measured_dialogue(frame):
    """只用于正文与继续标志分别移位时的局部回读。"""
    page=layout.expanded(frame,[(525,811,1426,973)])
    if page.blocking_notice() or page.dialog() or page.has('是否','确认','支付','取消','兑换','购买','领取'):
        return ()
    rows=dialogue_rows(page,())
    return tuple(rows[1]+rows[2]) if rows else ()

@vision.frame_value
def dialogue_strip(frame):
    """已经确认本段后，用标题下的金色长线与两侧白字认出下一句，不再每击全读题面。"""
    # 电话对白，换说话人后长线仍横跨大半个对白框。找整段而非某个金色像素。
    l,t,r,b=position.expand((585,850,1378,886))
    blue,green,red=frame[t:b,l:r].astype('int16').transpose(2,0,1)
    gold=((red>148)&(green>121)&(red-blue>16)).astype('uint8')
    joined=cv2.morphologyEx(gold,cv2.MORPH_CLOSE,np.ones((1,11),'uint8'))
    runs=cv2.morphologyEx(joined,cv2.MORPH_OPEN,np.ones((1,60),'uint8'))
    span=runs.sum(axis=1)
    if int(span.max())<203:
        return False
    y=t+int(span.argmax())
    def visible(box):
        x1,y1,x2,y2=layout.clip(frame,box)
        white=cv2.inRange(frame[y1:y2,x1:x2],(161,161,161),(255,255,255))
        return cv2.countNonZero(white)>=24
    return visible((l,y-34,min(r,1080+position.RADIUS),y-3)) and visible((l,y+5,r,y+92))


def pulse_state(frame):
    """每击仅看底部箭头、正文、菜单和可疑遮挡。过门或退房将使事件凭据失效。"""
    if not story_skip.clickable():
        return '离开'
    arrow=layout.offset(frame,'连续对白')
    if arrow is None and dialogue_strip(frame):
        # 与有箭头的路径共用菜单和弹窗判定。没有选项时只点击客户端底部继续区。
        return dialogue_obstacle(frame,(0,0)) or '对白'
    if arrow is None:
        # 电话事件，底部箭头缺失但标题、两行正文都清晰。只取当前对白和选项区，
        # 不重看房号。菜单、遮挡出现时退回相应分支，不连点选项。
        raw,choices,rows=event_panel(frame)
        if choices:
            return '菜单'
        if not rows:
            return '空隙'
        if (raw.blocking_notice() or raw.dialog() or
                raw.without_controls(*rows[1],*rows[2]).has('确认','确定','取消','支付','购买',
                        '消费','扣除','代价','重试','放弃','退出','连接中断','账号验证')):
            return '遮挡'
        return '对白'
    obstacle=dialogue_obstacle(frame,arrow)
    if obstacle:
        return obstacle
    # 正文打字时允许句子不同。保留位置和白字，单个汉字也能通过。
    text=cv2.inRange(layout.crop(frame,(574,875,1398,967),'连续对白',required=True),(164,164,164),(255,255,255))
    return '对白' if cv2.countNonZero(text)>=24 or measured_dialogue(frame) else '空隙'

def fast_lines(ctx,line,rows,stage,*,verified,resume=False,unlisted=False):
    """一组已确认的旅馆对白只登记一次，持续点底部。菜单、赠品、战斗和退房均交由外层独立判断。"""
    from modules.control import screen_guard
    from modules.recovery import clicks,retrying
    from modules.hotel.hotel_actions import Action,validate,submission,interposed_click
    j=ctx.journal
    if unlisted:
        # 未收录段落只绑定原事件房号和原发出序号，不落盘来历不明的文字，不把它编成已知节点。
        name=f'talk_free_{stage[0]}_{stage[1]}'
    else:
        _,_,end=segment(line,rows)
        name=('event_end_fast_' if end else 'talk_fast_')+str(line)
    epoch=ctx.focus_epoch
    insist(j.active and ctx.hotel_window_ok(),'缺少当前事件许可')
    # 同一句的继续只属于原段。只有仍是同房同句、同一份已发记录时，才可继续点底部箭头。
    # 绝不能用这个入口再点选项、重新开事件或把同一句写成新进度。
    detail='本段底部继续 '+str(stage[0])+'/'+str(stage[1])
    remaining=26
    if resume:
        source_row=j.origin(name)
        insist(j.pending==name and j.pending_send and source_row and source_row['result']==detail,
               '原段对白与本房进度不符')
        # 首击用发出号，其余继续键由插入准备/插入发出逐笔绑定到它。
        # 发生切页、异常或恢复时，以已经送达的实际笔数为准，不重领整段预算。
        serial=j.pending_send['n']
        used=1
        for row in j.history[serial:]:
            if row['state']=='插入发出' and row['step']==name:
                sub=j.history[row['n']-2]
                if sub['state']=='插入准备' and sub['step']==name and sub['result']==str(serial):
                    used+=1
        record=getattr(ctx,'hotel_pulse',None)
        remaining-=max(used,record[1] if record and record[0]==serial else 0)
        if remaining<=0:
            from modules.hotel.hotel_pages import wait_missing
            return wait_missing(ctx,ctx.hotel_last_frame,'本段对白快进已达上限，等待真实后继')
    else:
        insist(not j.pending,'原段对白仍有未核动作')
    # 同一段事件从开启至结尾没有换房操作；焦点变化时由外层重新判当前页面。
    insist(verified==epoch,'读取事件对白后焦点已变化')
    pulse=None
    def point(frame):
        """同一不可写对白帧只提取一次局部标志，移动及按下前的看护新帧仍逐次校验。"""
        if (epoch==ctx.focus_epoch and not ctx.focus_pending.is_set() and
                (story_skip.clickable() if frame is pulse else pulse_state(frame)=='对白')):
            return layout.dialogue_target(frame)
        return None
    ctx.note('事件对白 · 连点到底部提示退出或出现选项')
    old=ctx.phase
    ctx.hotel_action=None
    count=0
    since=last=time.monotonic()
    reason='本段上限'
    try:
        # 七句每句可能需要出字与换句两次。留出动画空隙，绝不预排输入。打字和焦点变化中可以即时收手。
        while count<remaining and time.monotonic()-since<10:
            ctx.check()
            if epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
                reason='焦点变化'
                break
            # 底部箭头在末句抬起后短暂残留，移动途中才出现选项。给界面约五帧刷新，
            # 下一次先看右侧菜单和继续标记，碰到选项立刻交回分派，不预排下一击。
            left=.085-(time.monotonic()-last)
            if count and left>0:
                ctx.wait(left)
            frame=ctx._fresh_frame()
            ctx.hotel_last_frame=frame
            state=pulse_state(frame)
            if state!='对白':
                if state=='空隙' and time.monotonic()-last<.76:
                    ctx.wait(.029)
                    continue
                if state=='遮挡':
                    ctx._watch.note_block('wrong_view',frame,attempt=1)
                reason=state
                break
            pulse=frame
            target=layout.dialogue_target(frame)
            if not count:
                ctx.log('事件对白 · 无选项，直接点底部继续区')
            ctx.hotel_action=Action.located(name,point,target)
            ctx.phase=ctx.hotel_action.phase
            ctx.hotel_sent=False
            before=ctx.delivered
            try:
                validate(ctx,frame)
                # 第一击登记业务段，后续每击只在原段看到箭头时登记子步，保留同一份房号和原发出记录。
                if not count and not resume:
                    with submission(ctx,name,detail):
                        ctx.click(*target.point)
                else:
                    with interposed_click(ctx,name):
                        ctx.click(*target.point)
            except (screen_guard.NavChanged,retrying.FrameChanged) as error:
                uncertain=(ctx.hotel_sent or before!=ctx.delivered or ctx._committing or j.interposed
                           or clicks.delivery_unknown(ctx))
                from modules.hotel.hotel_session import report
                report(ctx,error,code='receipt' if uncertain else 'motion')
                if (uncertain
                        or j.broken or ctx._watch.held.active or ctx.stop.is_set()
                        or ctx._watch.held.channel_failed or ctx._watch.release_error is not None):
                    raise
                # 已发原段的后续点击在临按变页时撤销。直接交回当前页判定，不再等旧箭头或补按。
                if (count or resume) and clicks.reported_unsent_motion(ctx,error):
                    reason='临按目标变化，未发本击，回读当前页'
                    break
                ctx._watch.discard()
                # 交接过程中箭头暂隐。只在本次有界连点中继续观察，不允许追到选项行。
                if time.monotonic()-last>.76:
                    reason='标志变化'
                    break
                ctx.wait(.022)
                continue
            insist(ctx.hotel_sent,'事件连点未取得提交回执')
            count+=1
            ctx.hotel_pulse=j.pending_send['n'],26-remaining+count
            last=time.monotonic()
    except Exception as error:
        from modules.hotel.hotel_session import report
        report(ctx,error)
        raise
    finally:
        ctx.hotel_action=None
        ctx.phase=old
        ctx._watch.discard()
    ctx.log(f'事件底部连点 {count} 次，用时 {time.monotonic()-since:.2f} 秒 · {reason}')
    if not count and not resume:
        if reason=='菜单' and event_panel(ctx.hotel_last_frame)[1]:
            from modules.hotel.hotel_pages import Switched
            raise Switched('对白已转选项，按新图直接分派')
        raise screen_guard.NavChanged('对白区域转场，重新判断当前页')
    # 选项出现即交给判页，过渡空隙由下一帧的识别逻辑处理。

def preferred_option(scene,menus,rows):
    """前段对白已唯一指向本题时，只在当前菜单内查找无代价的首选行，不要求旁行逐字相同。"""
    if len(menus)!=1 or scene[0]!='menu':
        return None
    node=next(iter(menus))
    policy=source()[0].get(node)
    key=policy and policy['优先选项号']
    row=rows.get(key)
    if (not row or int(row['选择节点'])!=node or key in policy['排除选项号'].split('|')
            or row['战斗编号'] or row['失败节点'] or row['风险']=='有代价'):
        return None
    # 仅忽略问号、句号、叹号和空白。保留金额、否定词和数字，不能从行号推断选项。
    def canonical(text):
        text=unicodedata.normalize('NFKC',text.translate(SAME_WORDS))
        return ''.join(text.split()).rstrip('。.!?')
    labels={}
    for entry in rows.values():
        if int(entry['选择节点'])!=node:
            continue
        for field in ('原表选项','简中站异文'):
            if entry[field]:
                labels.setdefault(canonical(entry[field]),set()).add(entry['选项号'])
    observed=tuple(canonical(t) for t in scene[1])
    exact=[i for i,t in enumerate(observed) if t and labels.get(t)=={key}]
    if exact:
        return (exact[0],key,policy['策略']) if len(exact)==1 else None
    # 与同题所有异文竞争，只有唯一最佳答案可用。金额、代价和带方向的词不模糊替换。
    from modules.recovery.ocr_review import closest_text
    hits=[]
    for i,t in enumerate(observed):
        if not t or t in labels or not re.fullmatch(r'[一-龥]+',t):
            continue
        candidate=closest_text(t,labels)
        if not candidate or labels.get(candidate)!={key}:
            continue
        def polarity(s):
            return tuple(c for c in s if c in '不未勿无别否拒弃没莫禁')
        if polarity(t)==polarity(candidate):
            hits.append(i)
    if len(hits)==1:
        return hits[0],key,policy['策略']


def resolve_menu_text(ctx,frame,scene,menus,rows):
    """唯一已知题仅补读差异行。无价选项可以归一唯一近似名，歧义只作题目线索。"""
    original=scene[1]
    if len(menus)!=1 or not 2<=len(original)<=3 or ctx.catalog.events(original):
        return original,None
    from modules.hotel.hotel_catalog import _normalized
    node=next(iter(menus))
    table=[r for r in rows.values() if int(r['选择节点'])==node]
    if len(table)!=len(original):
        return original,None
    variants=[{_normalized(r[key]) for key in ('原表选项','简中站异文') if r[key]} for r in table]
    unknown=[]
    unused=set(range(len(table)))
    for i,name in enumerate(original):
        hit=[k for k,names in enumerate(variants) if _normalized(name) in names]
        if not hit:
            unknown.append(i)
        elif len(hit)==1 and hit[0] in unused:
            unused.remove(hit[0])
        else:
            return original,None
    if len(unknown)!=1 or len(unused)!=1:
        return original,None
    bad=unknown[0]
    missing=unused.pop()
    l,t,r,b=scene[3][bad].bounds
    height=b-t
    areas=[layout.clip(frame,(l-x,t-y,r+x,b+y)) for x,y in
           ((max(7,height//3),4),(height,7))]
    seen={_normalized(word.translate(SAME_WORDS)) for word,q in vision.words_at(frame,*areas)
          if vision.page_score(q) and word}
    direct=bool(seen & variants[missing])
    if any(seen & group for k,group in enumerate(variants) if k!=missing):
        return original,None
    if not direct:
        # 当前题和其他行已确认。保留原数字、费用提示和否定，不能靠删字把拒绝改为同意。
        if not scene[4]:
            return original,None
        from difflib import SequenceMatcher
        from modules.recovery.ocr_review import closest_text
        word=_normalized(original[bad])
        choices=set().union(*variants)
        matches=set()
        def signs(s):
            return tuple(x for x in s if x in '不未勿无别否拒弃')
        for raw in seen|{word}:
            match=closest_text(raw,choices)
            if match and signs(match)==signs(raw)==signs(word):
                matches.add(match)
        if matches and matches.issubset(variants[missing]) and not any(
                matches & group for k,group in enumerate(variants) if k!=missing):
            direct=True
        elif matches:
            return original,None
        if not direct and not any(min(len(word),len(name))>=2 and abs(len(word)-len(name))<=1
                   and SequenceMatcher(None,word,name).ratio()>=.60 for name in variants[missing]):
            return original,None
    result=list(original)
    result[bad]=table[missing]['原表选项']
    return tuple(result),None if direct else bad


def resolve_event(ctx,*,once=False,visible=None):
    """本房事件的独立入口。确认本段对白后连续点底部，选项与后继仍单独识别。"""
    from modules.hotel.hotel_battle import Encounter
    from modules.hotel.hotel_flow import clear_reward
    j=ctx.journal
    # 同一份资料随会话初始化一次，分段进入对白不复制整张选项表。
    rows=getattr(ctx,'hotel_event_rows',None)
    if rows is None:
        rows=ctx.hotel_event_rows=ctx.catalog.event_rows()
    insist(j.active,'缺少进行中的旅馆进度')
    # 画面已经是对白时绝不能倒回地面重按 F。用本局同房的原开启记录核对身份。
    # 过门、离场或换局会使 event_stage 返回空。
    stage=event_stage(j)
    insist(stage,'缺少本房事件的开启凭据')
    for _ in range(21):
        # 公开单段最多 7 句，21 次覆盖两段、选项和可能的战斗。超出即保留进度。
        ctx.check()
        prev=j.confirmed
        action=j.pending or (prev or {}).get('step','')
        insist(action.startswith(('open_event','talk_','answer_','event_end_')),'未在本次随机事件的可恢复阶段')
        rapid=action.startswith(('talk_fast_','event_end_fast_'))
        loose=action.startswith(('talk_free_','answer_free_'))
        if loose:
            # 新对话可回到任何有明确特征的已知菜单，不能拿未知行号查询旧资料。
            targets,menus,end=set(),set(),False
            anchor=getattr(ctx,'hotel_dialog_anchor',None)
            if action.startswith('talk_free_') and j.pending_send and anchor and anchor[0]==j.pending_send['n']:
                targets,menus,_=segment(anchor[1],rows)
        elif rapid:
            # 一段对应一笔，断点只认实读后继。如果仍在对话，重新确认本段身份，不能重发选项。
            targets,menus,end=segment(int(action.rsplit('_',1)[1]),rows)
        else:
            targets,menus,end=next_ids(action,rows)
        if end and not rapid:
            insist(j.pending and action.startswith('event_end_'),'上一段已发，保留实际后继')
            if once:
                return
            return finish(ctx)
        verified=None
        fallback=vars(ctx).pop('hotel_line_relocated',None)
        def view(frame):
            """读取此帧事件选项，保存这一次菜单印记，下一段或另一帧失效后重新建档。"""
            nonlocal verified
            owner=ctx.focus_epoch
            shown=display(frame,targets)
            # 实际对白能定位标题、正文和箭头时允许略过缺字的整句匹配，不替用户猜回答。
            if (not shown and frame is fallback and pulse_state(frame)=='对白'
                    and measured_dialogue(frame) and not event_panel(frame)[1]):
                shown='unlisted',0
            if shown:
                verified=owner
                return shown
            if rapid and end and observed_end(j,frame):
                return 'finish',0,()
        # 对白第一句以唯一线路为锚点，选项在后续临按时还要完整重读。普通句间不等待整屏 OCR。
        # 已有原房说话行和右侧菜单，之前又取一张新图重读才进入决策。
        # 只给本次分派的第一步复用，任何临按仍取新图，变化按旧路径完整定位。
        scene=None
        if once and visible is not None and getattr(ctx,'hotel_dispatch_epoch',None)==ctx.focus_epoch:
            scene=view(visible)
        visible=None
        if scene is None:
            scene=stable(ctx,view,seconds=1.8 if once else 9,frames=1)
        insist(scene,'事件文字或选项仍待复核，未重复选择')
        if scene[0]=='finish':
            # 整局入口回到分派器，下一张新帧独立决定选卡、弹层或同房出口。单步入口保留原回读。
            if once:
                return
            insist(rapid and end and j.pending==action,'未核清对白结尾')
            return finish(ctx)
        if scene[0]=='unlisted':
            # 已核实的快进段偶尔漏字，仍使用同一段的余量，不能通过识别漂移重领连点次数。
            if rapid and j.pending:
                fast_lines(ctx,int(action.rsplit('_',1)[1]),rows,stage,verified=verified,resume=True)
            else:
                same=bool(j.pending and action.startswith('talk_free_'))
                if j.pending and not same:
                    confirm(ctx,j.pending,'本房实读普通事件对白 '+str(stage[0]))
                fast_lines(ctx,0,rows,stage,verified=verified,resume=same,unlisted=True)
            if once:
                return
            continue
        if scene[0]=='line':
            line=scene[1]
            if j.pending and action.startswith('talk_free_'):
                # 文字由模糊变清晰仍是同一份底部继续，不能先结清再开第二段。
                ctx.hotel_dialog_anchor=j.pending_send['n'],line
                fast_lines(ctx,0,rows,stage,verified=verified,resume=True,unlisted=True)
                if once:
                    return
                continue
            if rapid and line in targets and j.pending:
                # 当前编号仍在原段内。跨句、短暂漏读均不能获得另一笔整段连点次数。
                fast_lines(ctx,int(action.rsplit('_',1)[1]),rows,stage,verified=verified,resume=True)
                if once:
                    return
                continue
            if j.pending:
                confirm(ctx,j.pending,'已回读事件对白 '+str(line))
            fast_lines(ctx,line,rows,stage,verified=verified)
            if once:
                return
            continue
        menu_frame=ctx.hotel_last_frame
        from modules.hotel.hotel_decision import NARRATIVE,branch_after_answer
        from modules.hotel.hotel_pages import wait_missing
        # 原本整组不匹配便反复补读。已知题不依赖其它行的逐字拼写。
        preferred=preferred_option(scene,menus,rows)
        if preferred:
            options,uncertain,actual=scene[1],None,set(menus)
            ctx.log(f'事件菜单 · 节点 {next(iter(menus))} · 实读 {len(options)} 行 · 首选行 {preferred[0]+1}')
        else:
            options,uncertain=resolve_menu_text(ctx,menu_frame,scene,menus,rows)
            if options!=scene[1]:
                ctx.log('事件菜单 · 同题行对照 · '+('只用读清的选项' if uncertain is not None else '同题唯一选项已匹配'))
            if loose and not menus and options==('开启战斗',):
                targets=branch_after_answer(j,rows)
            actual=menu_nodes(ctx.catalog,options,menus,targets,action,rows)
        if actual and actual.intersection(NARRATIVE) and not scene[4]:
            return wait_missing(ctx,ctx.hotel_last_frame,'事件叙事选项或无价依据未读清')
        if actual is None or not actual and not scene[4]:
            # 刚按过上一题时先让退场动画消失。其余歧义立即记首帧并补读，不能把残字当未知选项。
            # 比较实际取图时刻。退场帧在 0.6 秒内，OCR 用了1.1秒，不能拿识别完成时间判旧题超时。
            if action.startswith('answer_') and j.pending_send and 0<=ctx.last_frame-getattr(ctx,'hotel_delivery_at',0)<.6:
                return ctx.wait(.09)
            ctx.log(f'事件菜单未定位 · 候选节点 {sorted(menus)} · 实读 {len(options)} 行 · '
                    f'组别未明 {int(actual is None)} · 普通无价 {int(scene[4])}')
            return wait_missing(ctx,ctx.hotel_last_frame,'事件当前选项组、后继或无价条件待核')
        # 各种菜单都按本次真实开启边界查重。对白闪回、焦点变化或恢复后不再抽一次。
        repeated,mark=prior_answer(j,j.origin('open_event'),actual,options,rows)
        if repeated:
            if j.pending_send and 0<=ctx.last_frame-getattr(ctx,'hotel_delivery_at',0)<.6:
                return ctx.wait(.09)
            return wait_missing(ctx,ctx.hotel_last_frame,'已答题目仍在，等待同房后继，不重选')
        if j.pending:
            # 先给确已抵达的完整菜单留下回执；本题策略缺口不能挂回上一句对白。
            confirm(ctx,j.pending,'已回读事件选项节点 '+(','.join(map(str,sorted(actual))) or '资料外无价选项'))
        question=tuple(sorted(actual)) if actual else scene[2]
        token=(ctx.focus_epoch,j.begin,stage,tuple(sorted(actual)),options,question,scene[4])
        cached=getattr(ctx,'hotel_menu_choice',None)
        if preferred:
            index,ids,kind=preferred
        elif cached and cached[0]==token:
            index,ids,kind=cached[1]
        else:
            index,ids,kind=decision(ctx.catalog,options,actual,plain=scene[4]) if actual else unlisted_choice(options)
            ctx.hotel_menu_choice=token,(index,ids,kind)
        def option(frame):
            """同一题、同一组字和同一行。只点本次决策的行，不更换相邻按钮。"""
            if ctx.focus_epoch!=verified or verified!=token[0]:
                return None
            # 当前题有明确分支时，非目标行不要求每一帧原字符完全一致。只点已读清的实际行。
            same=frame is menu_frame and not frame.flags.writeable and story_skip.clickable()
            live=scene if same else display(frame,targets)
            if not live or live[0]!='menu':
                return None
            if preferred:
                # 不能用原来第几行替代本帧的文字。换序时交给现有落点检查重定位，不按旧行。
                hit=preferred if same else preferred_option(live,menus,rows)
                if not hit or hit[1]!=ids:
                    return None
                return replace(live[3][hit[0]],text=rows[ids]['原表选项'])
            if not actual:
                if live[1]==options and live[2]==scene[2] and live[4]:
                    return live[3][index]
                return None
            current,unread=(options,uncertain) if same else resolve_menu_text(ctx,frame,live,menus,rows)
            if (current!=options or index==unread or len(set(current))!=len(current)
                    or len(actual)!=1 and live[2]!=scene[2]
                    or actual.intersection(NARRATIVE) and not live[4]):
                return None
            return replace(live[3][index],text=options[index])
        point=option(menu_frame) if menu_frame is vision.current_frame(ctx) else None
        if kind=='战斗复核':
            insist(len(options)==1 and options==('开启战斗',) and ids in rows and rows[ids]['战斗编号'] in ('901','902','903','904'),
                   '事件战斗与指定后继不符')
            # 关联本局打开事件时绑定的进度，题面无需再次出现进度显示。
            idx=stage[0]
            insist(not j.issued('fight_'+str(idx)),'事件战斗已经发出，等待战斗回读')
            send_located(ctx,'fight_'+str(idx),option,'事件内免费战斗 · 复核后开启',
                         f'事件选项 · {idx}/{stage[1]}',point,verified)
            if once:
                return
            battle=Encounter(ctx,idx)
            battle.run()
            # run 的返回值是发招数。原菜单、暂停、失败或暂时失去目标时不得误入增益流程。
            from modules.hotel.hotel_pages import REWARD_PAGES
            if battle.successor in REWARD_PAGES or battle.successor in ('空白关闭','已见出口'):
                return clear_reward(ctx)
            if not battle.successor:
                return wait_missing(ctx,ctx.hotel_last_frame,'事件战斗尚未见到明确后继，保留原房和已发动作')
            return
        name='answer_'+ids
        # 未收录时日志只写选项行号。原文和题面仅在本次临按核实，未读实不会按下。
        label=rows[ids.split('-')[0]]['原表选项'] if actual else '无价选项第'+str(index+1)+'行'
        send_located(ctx,name,option,'事件 · '+kind+' · '+label,mark,point,verified)
        if once:
            return
    insist(False,'事件步数达到本轮上限，保留最后一次已发操作')
