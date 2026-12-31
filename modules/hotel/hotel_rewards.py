"""独立旅馆的免费礼宾卡选择。逐列核实名称、触发、代价、选中态和后继页。"""
from modules.hotel import hotel_layout as layout
from modules.control.vision import position
import json
import re
from modules.hotel import hotel_vision as vision
from modules.hotel.hotel_session import insist
from modules.hotel.hotel_actions import stable,click,confirm,click_after
from modules.hotel.hotel_loot import Card,side_card,INCOMPLETE,button_brightness,DANGER,gem_edges,free_row,button_center,clear_offer,free_panel
from modules.hotel.hotel_strategy import rank

# 实测的三列礼宾卡。下半部是亮底，不能沿用催化剂整条边缘亮度。
COLUMNS=(515,964,1413)
HEADER=((29,25,352,110),(1283,29,1493,92),(1558,937,1886,1034))
# 快速复用时保留中列首行和弹窗可能覆盖的位置。发生变化即交回本帧重新定位。
CENTER_TEXT=(844,478,1076,612)

def no_choice_dialog(frame):
    """已有原列和亮键时只补查中部弹窗按钮，不复读三张卡的正文。"""
    return layout.remember(frame,'中屏免费选卡无遮挡',
                           lambda:not layout.expanded(frame,[(540,650,1380,834)]).blocking_notice())

# 危险描述一并排除，数值降低可能指敌方，需要另取证后再接通这种文案。
BLOCK=DANGER+('减少','降低','无法','牺牲','扣除','以此为代价','给予招待券','换取','上限变为')

def fiery_column(name,body):
    """识别金色卡面火海流淌，只有充能射击、短按和角色资源三个条件同列才归一漏偏旁的淌字。"""
    return (name in ('火海流淌','火海流尚') and re.search(r'(?:普攻|普通攻击)后短按',body) and '充能射击' in body and
            '再次短按技能' in body and '复仇之火' in body and '更加强力' in body)

def card_name(kind,name,body):
    """同一列实读卡名和效果共同消歧。评分、预选与提交共用，返回原名或有唯一效果支持的正式名。"""
    if kind!='礼宾卡':
        return name
    # 连选第二组第三列同时读到“开幕鸣”、45% 与 60 秒。只校正同一列且效果完整的专名。
    if (kind=='礼宾卡' and name in ('开幕鸣','开幕鸣筑','开幕鸣铣') and
            re.fullmatch(r'进入战斗时暴击率提升45[%％][，,]持续60秒[。.]?',body)):
        return '开幕鸣铳'
    if kind=='礼宾卡' and fiery_column(name,body):
        name='火海流淌'
    if name.endswith('大醉') and all(word in body for word in ('造成暴击伤害时','目标最大生命值1%','冷却时间3秒')):
        name='酩酊大醉'
    if name=='挥金如士' and '每拥有10张入住招待券' in body and '最终伤害提升1%' in body:
        name='挥金如土'
    # 金色卡面把胄读成胃或宵，仅在目标、百分比、秒数与层数全吻合时可消歧。
    if name in ('甲胃洞穿','甲宵洞穿') and body=='造成伤害时，降低目标18%防御力。该效果持续10秒，最多可以获得5层。':
        name='甲胄洞穿'
    return name

def rewards(frame,kind='礼宾卡',*,focus=None):
    """输入免费卡种和可选原列，返回原列或三列卡面。整页的标价、弹窗、预览标题始终独立核查。"""
    raw=free_panel(frame,kind)
    if raw is None:
        return None
    items=[]
    for x in COLUMNS:
        # 切回原页只读已选那张。仍保留上面对报价、覆盖与弹窗的全组排除。
        if focus is not None and x!=focus:
            continue
        if layout.offset(frame,('卡',kind,x)) is None:
            unknown=side_card(frame,kind,COLUMNS,x)
            if not unknown:
                return None
            items.append(unknown)
            continue
        group=[t for t in raw.labels if abs(t.x-x)<164 and 398<t.y<706 and t.confidence>.53]
        body=''.join(t.text for t in sorted(group,key=lambda t:(t.y,t.x)) if 463<=t.y<705)
        # 同一帧的卡名已经定位，优先沿用，避免标题在大框内被拆成两段。
        measured=layout.card_title(frame,('卡',kind,x))
        if not measured:
            unknown=side_card(frame,kind,COLUMNS,x)
            if not unknown:
                return None
            items.append(unknown)
            continue
        if len(body)<5:
            body=''
        tags=tuple(t for t in ('高频','低频','破韧','持续','异常','直伤') if t+'增势' in body)
        name=card_name(kind,measured.text,body)
        catalog=getattr(vision.controller(),'catalog',None)
        if catalog:
            name=catalog.item_name(name,kind=kind) or name
        # 方括号会被扫光识成数字 1。仅改已闭合语义的属性名右括号，实际百分比保持原读数。
        body=re.sub(r'\[(暴击伤害|暴击率|护盾获取效率)1已提升',r'[\1]已提升',body)
        items.append(Card(name,tags,body,x))
    return tuple(items)

def effect_id(item):
    """保留本次实际效果的比较摘要，不保存正文或图片。关键数字、正负号、百分号均参与比较。"""
    import hashlib
    text=layout.word(item.description).rstrip('。')
    return hashlib.sha256(json.dumps((item.name,item.tags,text,item.upgrade),ensure_ascii=False,
                                    separators=(',',':')).encode('utf8')).hexdigest()


def original_choice(detail):
    """兼容旧三字段预选。旧档没有效果摘要时，不能用缓存或同名一列跳过原整组回读。"""
    values=json.loads(detail)
    insist(type(values) is list and len(values) in (3,4,5),'原预选记录不完整')
    kind,column,names=values[:3]
    stamp=values[3] if len(values)>=4 else None
    if len(values)==5:
        insist(kind=='催化剂' and type(values[4]) is str and values[4].isdecimal(),'催化剂预选编号异常')
    insist(type(kind) is str and type(column) is int and type(names) is list and len(names)==3
           and all(type(n) is str and n for n in names)
           and (len(values)==3 or type(stamp) is str and re.fullmatch('[0-9a-f]{64}',stamp)),
           '原预选记录类型不符')
    return kind,column,names,stamp

def complete_detail(detail,names):
    """只补同一笔预选的一张旁列。原列、已有两名、完整效果及催化剂编号均不可变。"""
    from modules.hotel.hotel_loot import CENTERS
    from modules.hotel.hotel_pages import OFFERS
    kind,column,old,stamp=original_choice(detail)
    cols=CENTERS if kind=='催化剂' else COLUMNS
    missing=[i for i,n in enumerate(old) if n==INCOMPLETE+str(i+1)]
    insist(kind in OFFERS and stamp and column in cols and len(missing)==1 and cols[missing[0]]!=column
           and type(names) is list and len(names)==3 and all(type(n) is str and n and not n.startswith(INCOMPLETE) for n in names)
           and all(n==names[i] for i,n in enumerate(old) if i!=missing[0]),'补齐候选必须保留原列、原名及选中效果')
    values=json.loads(detail)
    values[2]=names
    return json.dumps(values,ensure_ascii=False,separators=(',',':'))


def check_rejoin_choice(ctx,sent):
    """原单可能在亮边出现前中断。缺失两侧身份时不发注定无法核清的跨次续订。"""
    from modules.hotel.hotel_loot import CENTERS
    from modules.hotel.hotel_pages import OFFERS
    j=ctx.journal
    source=j.origin(sent['step'])
    insist(j.continuing and source and source['n']+1==sent['n']<=j.loaded and sent['state']=='发出',
           '续订未找到同一原预选发出号')
    kind,column,names,_=original_choice(j.choice_detail(source))
    cols=CENTERS if kind=='催化剂' else COLUMNS
    insist(kind in OFFERS and column in cols and sent['step']==OFFERS[kind][0]+names[cols.index(column)]
           and all(not n.startswith(INCOMPLETE) for n in names),'原预选三列未留齐，保留原单，不再次选择或续订')


def old_effect(ctx,kind,item):
    """旧三字段记录没有效果摘要。只接本局主控适用、原列标签对应唯一资料的免费选项。"""
    from modules.hotel.hotel_strategy import current,exact,RISK
    if not sensible(item):
        return False
    profile=current(ctx)
    if kind=='纪念品':
        from modules.hotel.hotel_relic import EFFECTS,same_effect
        spec=EFFECTS.get(item.name)
        if spec:
            if not same_effect(item.description,spec):
                return False
            # 同一纪念品的可选版、商店版可有不同编号。仅在限制与完整效果一致时共用。
            rows=ctx.catalog.lookup(kind,item.name)
            return bool(rows and all(row['限制对象'] in ('',profile.actor) for row in rows)
                        and len({(row['限制对象'],row['效果检索']) for row in rows})==1)
    return bool(exact(ctx,profile,kind,item.name,item.tags) and not any(word in item.description for word in RISK))


def offer_cards(frame,kind,focus=None):
    """同一张图的原列与整组为不同读取，不跨帧保存文字。"""
    from modules.hotel.hotel_loot import cards
    def read():
        return cards(frame,focus=focus) if kind=='催化剂' else rewards(frame,kind,focus=focus)
    return layout.remember(frame,('原卡全文',kind,focus),read)


def fill_side(ctx,source,kind,item,frame):
    """本轮原预选出现亮边后若旁卡补清，另附同一发出号的实读三列，不延迟或重发点选。"""
    j=ctx.journal
    detail=j.choice_detail(source)
    if (INCOMPLETE not in detail or source['n']<=j.loaded or frame is None
            or getattr(ctx,'hotel_dispatch_epoch',None)!=ctx.focus_epoch or not ctx.hotel_window_ok()):
        return detail
    from modules.hotel.hotel_loot import CENTERS
    old=original_choice(detail)[2]
    cols=CENTERS if kind=='催化剂' else COLUMNS
    group=tuple(zip(cols,old))
    if quick_mark(frame,item,kind,selected_now=True,group=group):
        # 刚验证本笔选中态，两张已知卡的身份不变。缺项仅需真实题名，不重算候选效果。
        names=list(old)
        for i,name in enumerate(names):
            if name.startswith(INCOMPLETE):
                hit=layout.card_title(frame,('卡',kind,cols[i]))
                if not hit or not vision.page_score(hit.confidence) or not ctx.catalog.contains(kind,hit.text):
                    return detail
                names[i]=hit.text
        if all(not n.startswith(INCOMPLETE) for n in names) and all(
                ctx.catalog.contains(kind,names[i]) for i,n in enumerate(old) if n.startswith(INCOMPLETE)):
            seq=source['n']+1
            j.record('旁列补全',source['step'],json.dumps([seq,names],ensure_ascii=False,separators=(',',':')))
            return j.choice_detail(source)
    return detail

def refine_confirmation(ctx,name,detail,frame):
    """按已核亮的原列发出号吸收晚到的旁卡。不能借正式确认定位补一个新的预选。"""
    from modules.hotel.hotel_pages import OFFERS
    j=ctx.journal
    if INCOMPLETE not in detail:
        return detail
    receipt=j.checked_selection()
    if frame is None or not receipt or getattr(ctx,'hotel_read_epoch',None)!=ctx.focus_epoch:
        return detail
    source=j.origin(receipt['step'])
    if not source or source['result']!=detail:
        return detail
    kind,column,_,stamp=original_choice(detail)
    if kind not in OFFERS or not stamp:
        return detail
    current=getattr(ctx,'hotel_choice',None)
    if current and current[:3]==(ctx.focus_epoch,j.begin,receipt['step']) and current[4]==source['n']+1:
        card=current[3]
        if card.x==column and effect_id(card)==stamp and name==OFFERS[kind][1]+card.name:
            return fill_side(ctx,source,kind,card,frame)
    matches=[v for v in offer_cards(frame,kind) or () if v.x==column and effect_id(v)==stamp
             and receipt['step']==OFFERS[kind][0]+v.name and name==OFFERS[kind][1]+v.name]
    if len(matches)==1:
        return fill_side(ctx,source,kind,matches[0],frame)
    return detail


def sensible(item):
    """仅接受完整文本、实读无条件强化或带正向触发的增势，避免按名字猜效果。"""
    body=item.description
    if item.name=='甲胄洞穿' and body=='造成伤害时，降低目标18%防御力。该效果持续10秒，最多可以获得5层。':
        return True
    # 这是已核实的三选一界面。被动增减、刷新次数和折扣是卡面效果，不能把它们误当成交费按钮。
    return len(body)>=5 and not any(x in body for x in ('要求支付','确认购买','精力不足','放弃挑战'))

@vision.frame_value
def confirm_target(frame):
    """只按本帧实测唯一的完整确认文字。任何价格、按钮过渡或独立确认弹层都不给落点。"""
    center=button_center(frame)
    if center and center[2] is not None and button_brightness(frame)>=145 and free_row(frame):
        # 字样左右已经双侧验亮。用其左侧的空白内区，避开文字与 F 键帽的再次识别。
        x,y,_=center
        return layout.Control('确认',(x-96,y),(x-124,y-13,x-69,y+13))


def same_group(group,visible):
    """同轮已判明的原列不能换人。最多一张旁卡暂缺文字，原选卡本身仍须全文核实。"""
    if len(group)!=3 or len(visible)!=3:
        return False
    exact=0
    for (x,name),(other,actual) in zip(group,visible):
        if x!=other:
            return False
        if name.startswith(INCOMPLETE) or actual.startswith(INCOMPLETE):
            continue
        if name!=actual:
            return False
        exact+=1
    return exact>=2


def quick_mark(frame,item,kind,*,selected_now=False,group=None,strict=False,marks=None):
    """选卡先读效果做决策，临按按当帧免费行、实际选中态和原卡身份定位。"""
    from modules.hotel.hotel_loot import CENTERS
    from modules.hotel.hotel_pages import offer_title,blank_hint
    cols=CENTERS if kind=='催化剂' else COLUMNS
    if (not item.description or item.x not in cols or offer_title(frame)!=kind or blank_hint(frame)
            or not free_row(frame) or not no_choice_dialog(frame) or not layout.card_grid(frame,kind,cols)):
        return None
    level=button_brightness(frame)
    if not (level>=145 if selected_now else level<91):
        return None
    marked=gem_edges(frame) if kind=='催化剂' else lit(frame)
    if marked!=((item.x,) if selected_now else ()):
        return None
    from modules.hotel import hotel_choice_marks
    # 免费礼宾卡刚出现时正文仍在扫光。完整同组名称已定位，无需全文逐字再比一次。
    if group and not strict and same_free_columns(frame,kind,group):
        return confirm_target(frame) if selected_now else hotel_choice_marks.artwork(frame,kind,item)
    if (marks and not strict and hotel_choice_marks.same(frame,kind,marks,group)
            and layout.one(frame,'查看'+kind,HEADER[1])
            and (kind!='催化剂' or clear_offer(frame))):
        return confirm_target(frame) if selected_now else hotel_choice_marks.artwork(frame,kind,item)
    focus=item.x if group is None else None
    active=offer_cards(frame,kind,focus)
    actual=tuple((v.x,v.name) for v in active or ())
    if not active or group is not None and (actual!=group if strict else not same_group(group,actual)):
        return None
    same=[v for v in active if v.x==item.x]
    if len(same)!=1 or effect_id(same[0])!=effect_id(item):
        return None
    if selected_now:
        return confirm_target(frame)
    return hotel_choice_marks.artwork(frame,kind,item)

def choice_origin(j,key,kind,item):
    """恢复已提交预选的原列。旧记录没有列号时沿用完整识别，新记录不允许同名换列。"""
    row=j.origin(key)
    insist(row,'缺少本局预选凭据')
    detail=j.choice_detail(row)
    if detail:
        label,column,names,stamp=original_choice(detail)
        from modules.hotel.hotel_loot import CENTERS
        columns=CENTERS if kind=='催化剂' else COLUMNS
        insist(label==kind and column==item.x and column in columns and len(names)==len(columns)
               and names[columns.index(column)]==item.name and (stamp is None or stamp==effect_id(item)),
               '候选位置、名称或完整效果与原预选不符')
    return detail

def next_group(ctx,step,kind,items,frame):
    """沿用分派页已读的免费行、三列和灰色确认键。旁卡变清不必与过渡帧逐字相等。"""
    previous=ctx.journal.origin(step)
    current=tuple(item.name for item in items)
    if not previous or len(set(current))!=3:
        return False
    # 界面已实读为新的一组三列且确认键灰。两张新卡足以证明换组，不能让无关的第三张漏字卡住。
    # 若有重复卡，保留原来三列全读且新旧不同的判断。只通过此检查不代表未知候选可被选中。
    known={v for v in current if ctx.catalog.contains(kind,v)}
    if previous['result']:
        label,_,names,_=original_choice(previous['result'])
        partial=len(known)<3 or any(name.startswith(INCOMPLETE) for name in names)
        if label!=kind or sorted(names)==sorted(current) or (partial and len(known-set(names))<2):
            return False
    elif len(known)<3 or step.rsplit('_',1)[-1] in current:
        return False
    # 卡片淡入期间已有两张新卡就能区分新组，当前帧仍有选中边框则交原页补读。
    # 不把旧帧的缺字交给第二个轮询器等待，更不能用后续帧确认旧候选。
    if (getattr(ctx,'hotel_dispatch_epoch',None)!=ctx.focus_epoch
            or ctx.focus_pending.is_set() or frame is not vision.current_frame(ctx)):
        return False
    from modules.hotel.hotel_loot import CENTERS
    cols=CENTERS if kind=='催化剂' else COLUMNS
    if not layout.card_grid(frame,kind,cols):
        return False
    return not (gem_edges(frame) if kind=='催化剂' else lit(frame))

def choice_scope(ctx,game,epoch):
    """同窗平移须抛掉整组旧定位。临按中的动作由看护撤销，未发时立即按当前页重新分派。"""
    if epoch==ctx.focus_epoch and not ctx.focus_pending.is_set():
        return True
    if not ctx.hotel_action and ctx.same_read_scope(game,epoch) and getattr(ctx,'hotel_dispatch',None):
        from modules.hotel.hotel_pages import Switched
        raise Switched('原窗平移，按原预选回执重读当前三列')
    return False

def preselect(ctx,kind,item,key,items):
    """仅用于已读明的免费候选。候选记到本次窗口代次，选中之前不会替代按钮或后续页判定。"""
    import time
    group=tuple((v.x,v.name) for v in items)
    from modules.hotel import hotel_choice_marks
    start=time.monotonic()
    marks=hotel_choice_marks.snapshot(getattr(ctx,'hotel_last_frame',None),kind,items)
    game,epoch=ctx.game,ctx.focus_epoch
    proof=None
    reused=checked=0
    def target(frame):
        """同一张卡已找到直接预选。初次定位发生矛盾就换帧重新选，不让动画首帧冻结整组。"""
        nonlocal reused,checked
        if choice_scope(ctx,game,epoch):
            checked+=1
            if proof:
                point=hotel_choice_marks.follow_artwork(frame,kind,item,marks,proof)
                if point:
                    reused+=1
                    return point
            point=quick_mark(frame,item,kind,group=group,marks=marks)
            if (point is None and ctx.hotel_action is None and not ctx.journal.pending
                    and getattr(ctx,'hotel_dispatch',None) and not ctx._watch.held.active):
                from modules.hotel.hotel_pages import UnknownPageRead
                raise UnknownPageRead('免费'+kind+'预选目标已变化，重新读取当前候选')
            return point
    insist(item in items and item.description and not item.name.startswith(INCOMPLETE)
           and len({v.x for v in items})==3 and same_group(group,group),'预选缺少原列及可核实的同组旁卡')
    # 不持久化卡片原文。按同一列的名称、标签、效果与升级态摘要比对跨帧及跨次续订。
    payload=[kind,item.x,[v.name for v in items],effect_id(item)]
    if kind=='催化剂':
        from modules.hotel.hotel_strategy import current,exact
        gem=exact(ctx,current(ctx),kind,item.name,item.tags)
        if gem:
            payload.append(gem['编号'])
    detail=json.dumps(payload,ensure_ascii=False,separators=(',',':'))
    # 当帧三列、未选状态与唯一目标已经匹配时，直接交看护。避免在同一动作前又取一次定位图。
    # 新图临按仍核免费行、勾选、图标及目标，重试总是重新定位。
    from modules.hotel.hotel_actions import send_located
    current_frame=getattr(ctx,'hotel_last_frame',None)
    point=None
    if (current_frame is not None and marks and getattr(ctx,'hotel_dispatch_epoch',None)==epoch and
            ctx.hotel_read_epoch==epoch and not ctx.focus_pending.is_set()):
        point=quick_mark(current_frame,item,kind,group=group,marks=marks)
        if isinstance(point,layout.Control) and point.text==item.name:
            # 临按再读三列耗时 1～2 秒。保留已核实的标题和下方灰键，跨页变化仍走完整读取。
            from modules.hotel.hotel_counter import mark_patches
            proof=mark_patches(current_frame,(HEADER[0],HEADER[2],CENTER_TEXT))
    send_located(ctx,key,target,'选择免费'+kind+' '+item.name,detail,point,epoch)
    ctx.hotel_choice=(epoch,ctx.journal.begin,key,item,ctx.journal.pending_send['n'])
    ctx.hotel_choice_marks=(ctx.hotel_choice,marks)
    # 只留本次原单、原组和预选目标。补点必须重新实见免费灰键和全列未选，不走首击的贴图快读。
    from modules.hotel.hotel_actions import remember_navigation
    def unselected(frame):
        if choice_scope(ctx,game,epoch):
            return quick_mark(frame,item,kind,group=group)
    remember_navigation(ctx,key,unselected,ctx.hotel_choice)
    ctx.log(f'{kind}预选至按下 {time.monotonic()-start:.2f} 秒 · {item.name} · 原列复用 {reused}/{checked}')
    # 下一帧按实际选中态决定是否进入确认分支，不固定等待高亮动画。

@vision.frame_value
def free_choice_button(frame):
    """只定位已确认的免费三选一右下亮键。单独看到亮键不能触发选卡或重塑。"""
    import cv2
    # 三列免费选择的确认键在右下，实测亮底约 320×58。按全局容差查轮廓，
    # 只在按钮内落点。文字和 F 键帽在中部，固定偏左 80 像素即可避开。
    l,t,r,b=position.expand((1540,938,1903,1047))
    bright=cv2.inRange(frame[t:b,l:r],(137,161,168),(255,255,255))
    targets=[]
    for u,v,w,h,n in cv2.connectedComponentsWithStats(bright)[2][1:]:
        x,y=int(l+u+w//2),int(t+v+h//2)
        if 232<=w<=385 and 30<=h<=93 and n>.50*w*h and position.near(x,y,1716,990):
            targets.append((x,y))
    if len(targets)!=1:
        return None
    x,y=targets[0]
    return layout.Control('确认',(x-80,y),(x-125,y-20,x+120,y+20))


def selected_target(frame,kind,item,marks):
    """仅用于这一次已选择的免费列。正文和策略已经读过，确认只查选中列和右下亮键。"""
    from modules.hotel.hotel_pages import offer_title
    if not marks or kind not in ('催化剂','纪念品','礼宾卡') or offer_title(frame)!=kind:
        return None
    def locate():
        from modules.hotel import hotel_choice_marks
        button=free_choice_button(frame)
        if not button or not no_choice_dialog(frame):
            return None
        # 只在预选前同一列标题附近找原图字形。若文字已变化，退回完整读卡。
        delta=hotel_choice_marks.column_delta(frame,item,marks)
        if delta is None:
            return None
        # 本房只有这一笔预选。蓝边、金边或亮键在扫光时弱读，交原有路径补定位。
        marked=gem_edges(frame) if kind=='催化剂' else lit(frame)
        if marked!=(item.x,):
            return None
        return button,delta
    return layout.remember(frame,('同组已选确认',kind,item.name,item.x),locate)


def confirm_cached(ctx,kind,prefix,action,*,frame=None):
    """只复用同轮同窗同一张预选的策略。首帧核选中，临按核同卡和亮键。"""
    import time
    key=getattr(ctx,'hotel_choice',None)
    j=ctx.journal
    if not key or not j.active or key[:2]!=(ctx.focus_epoch,j.begin):
        return False
    game=ctx.game
    epoch,_,expected,item,seq=key
    if expected!=prefix+item.name:
        return False
    # 原选只算一次。核查同一组三个身份与选中列全文，不重复计算选卡分数。
    # 同名卡可在后续房再出现。旧列缓存只对应当时那一笔准备和紧随其后的实际发出。
    source=j.origin(expected)
    if not source or source['n']+1!=seq:
        return False
    repeat=not j.pending and j.receipt(expected) and j.receipt(expected)==j.prior and j.prior['n']>seq
    if not repeat and (j.pending!=expected or not j.pending_send or j.pending_send['n']!=seq):
        return False
    detail=choice_origin(j,expected,kind,item)
    if INCOMPLETE in detail:
        detail=fill_side(ctx,source,kind,item,frame)
    from modules.hotel.hotel_loot import CENTERS
    columns=CENTERS if kind=='催化剂' else COLUMNS
    group=tuple(zip(columns,original_choice(detail)[2]))
    proof=None
    reused=False
    def submit(frame):
        """本次原预选已由亮框、卡名和亮键确认后，只查对应图案和亮键，页面变化再读卡。"""
        from modules.hotel.hotel_counter import mark_patches,same_patch
        nonlocal proof,reused
        if not choice_scope(ctx,game,epoch):
            return None
        if (proof and ctx.hotel_choice is key and j.receipt(expected) is j.prior
                and j.prior and j.prior['n']>seq):
            button=free_choice_button(frame)
            if button and all(same_patch(frame,*part) for part in proof):
                reused=True
                return button
        current=tuple(zip(columns,original_choice(j.choice_detail(source))[2])) if INCOMPLETE in detail else group
        previous=getattr(ctx,'hotel_choice_marks',None)
        marks=previous[1] if previous and previous[0] is key else None
        located=selected_target(frame,kind,item,marks)
        if located:
            button,delta=located
        else:
            button=quick_mark(frame,item,kind,selected_now=True,group=current,marks=marks)
            delta=layout.offset(frame,('卡',kind,item.x)) if button else None
        if button:
            # 金色中列火海流淌，确认时扫光两度遮住白边。记录当前所选列的图标、标题与正文，
            # 不缓存整页或落点。卡面和页签仍在且按钮仍亮就立即确认，不为扫光重复查三张卡。
            x=item.x
            top=layout.shifted((x-105,302,x+105,473),delta)
            # 授勋仪式等短卡只有 y493 附近一行。原 y500 起点只采到白底，
            # 导致临按又读三列。含首行的局部与同列标题、亮键一并复用，变化时才回到定位。
            first_line=500 if kind=='催化剂' else 475
            body=layout.shifted((x-133,first_line,x+133,623),delta)
            proof=mark_patches(frame,(HEADER[0],top,body,CENTER_TEXT)) if top and body else None
        return button
    start=time.monotonic()
    if repeat:
        initial=submit(frame) if frame is not None else None
        if not initial:
            return False
        from modules.hotel.hotel_actions import send_located
        send_located(ctx,action+item.name,submit,'确认原选'+kind+' '+item.name,detail,
                     initial if frame is vision.current_frame(ctx) else None,epoch)
    elif not click_after(ctx,expected,'已选中'+kind+' '+item.name,action+item.name,
                         submit,'确认'+kind+' '+item.name,detail=detail,visible=frame):
        return False
    ctx.hotel_choice=ctx.hotel_choice_marks=None
    via='原列图文和亮键' if reused else '重新定位'
    ctx.log(f'{kind}选中至确认 {time.monotonic()-start:.2f} 秒 · {item.name} · {via}')
    return True

def reset_receipt(j):
    """由相同原单的续订回执恢复已证实被清空的免费预选。后续已发或已经确认均不能重放。"""
    row=j.prior
    prefix='续订已见原三列且选择重置 · '
    if (not j.active or not j.continuing or j.pending or j.deferred() or not row
            or row is not j.receipt('city_rejoin') or not row['result'].startswith(prefix)):
        return None
    number=row['result'][len(prefix):]
    if not number.isdecimal() or not j.begin<int(number)<row['n']<=j.loaded:
        return None
    sent=j.history[int(number)-1]
    if (sent['state']!='发出' or not sent['step'].startswith(('bless_','pick_','relic_'))
            or not j.origin(sent['step']) or j.origin(sent['step'])['n']+1!=sent['n']
            or any(r['state'] in ('发出','插入发出','确认') for r in j.history[row['n']:])):
        return None
    return sent


def reset_selection(ctx,frame):
    """续订会清空本地高亮。只处理尚未提交的免费预选，灰键和三列都用当前原帧。"""
    from modules.hotel.hotel_pages import offer_title,OFFERS,blank_hint
    from modules.hotel.hotel_loot import CENTERS
    j=ctx.journal
    sent=j.deferred_pick if j.rejoin_for_pick() else reset_receipt(j)
    if (not sent or not j.continuing or j.interposed or not button_center(frame)
            or button_brightness(frame)>=91 or not free_row(frame) or blank_hint(frame)):
        return None
    origin=j.origin(sent['step'])
    if not origin or origin['n']+1!=sent['n']:
        return None
    kind,column,names,stamp=original_choice(j.choice_detail(origin))
    if kind not in OFFERS or offer_title(frame)!=kind:
        return None
    cols=CENTERS if kind=='催化剂' else COLUMNS
    if (column not in cols or not isinstance(names,list) or len(names)!=len(cols)
            or not layout.card_grid(frame,kind,cols) or (gem_edges(frame) if kind=='催化剂' else lit(frame))
            or sent['step']!=OFFERS[kind][0]+names[cols.index(column)]):
        return None
    items=offer_cards(frame,kind)
    if not items or [(v.x,v.name) for v in items]!=list(zip(cols,names)):
        return None
    item=items[cols.index(column)]
    if item.description and (old_effect(ctx,kind,item) if stamp is None else effect_id(item)==stamp):
        return kind,item,items
    return None


def same_free_columns(frame,kind,group):
    """预选与确认共用实测同组卡名和免费行，不比较正文标点或扫光。"""
    from modules.hotel.hotel_pages import offer_title,blank_hint
    # “云母铀”预选和确认分别 5.97/5.76 秒。相同三列、实际卡名与亮边
    # 足以辨别仍在同一组。初次选卡和跨次恢复保留全文读取，不在每次临按都重新排分。
    from modules.hotel.hotel_loot import CENTERS,BOXES
    cols,box=(CENTERS,BOXES[1]) if kind=='催化剂' else (COLUMNS,HEADER[1])
    if (kind not in ('礼宾卡','纪念品','催化剂') or not group or tuple(x for x,_ in group)!=cols
            or offer_title(frame)!=kind or blank_hint(frame) or not free_row(frame)
            or not layout.one(frame,'查看'+kind,box)):
        return False
    catalog=getattr(vision.controller(),'catalog',None)
    # 钴华晶已选定，旁列说明暂缺，旧路径在每次预选重新读三张卡共7.22秒。
    # 已知两列仍按原名核对。第三列只作边界和排险，不能替代已选商品、赋值或给跨次恢复使用。
    missing=[i for i,(_,n) in enumerate(group) if n.startswith(INCOMPLETE)]
    if missing and (len(missing)!=1 or group[missing[0]][1]!=INCOMPLETE+str(missing[0]+1)
                    or not layout.card_grid(frame,kind,cols)):
        return False
    if kind=='催化剂' and (not catalog or len(set(v for _,v in group))!=3 or
            not all(catalog.contains(kind,n) for _,n in group if not n.startswith(INCOMPLETE))):
        return False
    for x,name in group:
        if name.startswith(INCOMPLETE):
            if not layout.card_title(frame,('卡',kind,x)) and not side_card(frame,kind,cols,x):
                return False
            continue
        hit=layout.card_title(frame,('卡',kind,x))
        if not hit or not vision.page_score(hit.confidence):
            return False
        if hit.text!=name and not (catalog and catalog.item_name(hit.text,kind=kind,expected=name)==name):
            return False
    return True


def verified_selection(ctx,frame):
    """仅在已明确选择续玩、原登记及原档续订已核实时，双帧核对原三列和唯一亮列。"""
    from modules.hotel.hotel_pages import offer_title,OFFERS
    from modules.hotel.hotel_loot import CENTERS
    j=ctx.journal
    onsite=(vars(ctx).get('hotel_choice_here') and j.active and not j.deferred() and j.selected_send())
    sent=onsite or j.deferred_pick
    # F 已见大厅和主题按钮实际送出之间，原卡也可能插入。只核实际三列，不补发导航或续订。
    between=(not j.pending and j.prior and j.prior['n']>j.loaded and j.prior['step']=='city_f'
             and j.prior['result']=='旅馆大厅')
    observing=(j.observing_rejoin and j.rejoin_for_pick()
               and (between or j.pending in ('city_f','city_lookup') and j.pending_send))
    if not sent or not j.continuing or not (onsite or j.pending=='city_rejoin' and j.pending_send or observing):
        return False
    row=j.origin(sent['step'])
    if not row or row['n']+1!=sent['n']:
        return False
    kind,column,names,stamp=original_choice(j.choice_detail(row))
    if (not isinstance(names,list) or not all(type(name) is str and not name.startswith(INCOMPLETE) for name in names)
            or kind not in OFFERS or offer_title(frame)!=kind or not confirm_target(frame)):
        return False
    cols=CENTERS if kind=='催化剂' else COLUMNS
    selected=gem_edges(frame) if kind=='催化剂' else lit(frame)
    if selected!=(column,) or column not in cols or len(names)!=len(cols) or sent['step']!=OFFERS[kind][0]+names[cols.index(column)]:
        return False
    if onsite and stamp and same_free_columns(frame,kind,tuple(zip(cols,names))):
        return True
    # 续订回执写的是整组三列。摘要只证明原选列的效果，不能替代左右两张卡的本帧名称。
    actual=offer_cards(frame,kind)
    if not actual or [(v.x,v.name) for v in actual]!=list(zip(cols,names)):
        return False
    chosen=actual[cols.index(column)]
    return bool(chosen.description and (old_effect(ctx,kind,chosen) if stamp is None else effect_id(chosen)==stamp))

def recover_selected(ctx):
    """从已发出的免费预选接回。只核实真实亮列与原单，后继交给正常确认逻辑，不再按预选。"""
    from modules.hotel import hotel_choice_marks
    j=ctx.journal
    sent=j.selected_send()
    def selected(frame):
        return True if verified_selection(ctx,frame) else None
    insist(sent and sent['n']<=j.loaded and stable(ctx,selected,seconds=30,frames=1),
           '同号原局选卡的三列、效果或高亮仍待核')
    source=j.origin(sent['step'])
    kind,column,names,stamp=original_choice(j.choice_detail(source))
    if stamp and kind in ('礼宾卡','纪念品'):
        from modules.hotel.hotel_pages import OFFERS
        name=names[COLUMNS.index(column)]
        def verified_button(frame):
            if (confirm_target(frame) and lit(frame)==(column,)
                    and same_free_columns(frame,kind,tuple(zip(COLUMNS,names)))):
                return confirm_target(frame)
        ctx.note('确认原预选 · '+name+' · 原三列与高亮一致，确认行免费')
        action=OFFERS[kind][1]+name
        detail=j.choice_detail(source)
        if j.pending:
            insist(click_after(ctx,sent['step'],'已选中'+kind+' '+name,action,
                               verified_button,'确认原选'+kind+' '+name,detail=detail),
                   '原卡确认尚未发出，继续核实当前亮列')
        else:
            click(ctx,action,verified_button,'确认原选'+kind+' '+name,detail=detail)
        return
    items=offer_cards(ctx.hotel_last_frame,kind)
    item=next(v for v in items if v.x==column)
    ctx.hotel_choice=(ctx.focus_epoch,j.begin,sent['step'],item,sent['n'])
    ctx.hotel_choice_marks=(ctx.hotel_choice,hotel_choice_marks.snapshot(ctx.hotel_last_frame,kind,items))
    ctx.note('原预选已送达，当前亮列和确认键已核实 · '+item.name)


def submit_visible(ctx,kind,prefix,action,frame,reader):
    """重入时由当前按钮和唯一亮列恢复确认。不重复预选，也不把别的列当作已选项。"""
    j=ctx.journal
    from modules.hotel.hotel_pages import wait_missing
    marked=gem_edges(frame) if kind=='催化剂' else lit(frame)
    if len(marked)!=1:
        return wait_missing(ctx,frame,'原预选的亮边、列号或名称待核')
    # 同轮缓存失效或跨次续订均重新核齐三列。临按仍按列号、卡名及选中列效果检查，不能跨组。
    prev=j.checked_selection() or j.prior or {}
    expected=j.pending or prev.get('step','')
    if j.pending and not expected.startswith(prefix):
        return wait_missing(ctx,frame,'原预选的亮边、列号或名称待核')
    source=j.origin(expected) if expected.startswith(prefix) and not expected.startswith(action) else None
    original=source and (j.pending_send if j.pending else j.receipt(expected))
    group=stamp=None
    if source and source['result'] and original and (j.pending or original==prev):
        from modules.hotel.hotel_loot import CENTERS
        label,column,names,stamp=original_choice(j.choice_detail(source))
        cols=CENTERS if kind=='催化剂' else COLUMNS
        insist(label==kind and column in cols and isinstance(names,list) and len(names)==len(cols)
               and expected==prefix+names[cols.index(column)] and original['step']==expected
               and original['n']>source['n'],'原预选列或卡名记录不完整')
        if column!=marked[0]:
            # 连续选卡的亮边可能还在向新卡移动。等实际高亮，不靠换列或重复点预选来纠错。
            return wait_missing(ctx,frame,'原预选的亮边、列号或名称待核')
        group=tuple(zip(cols,names))
    found=reader(frame)
    if not found or len(found)!=3:
        return wait_missing(ctx,frame,'原预选的亮边、列号或名称待核')
    visible=tuple((v.x,v.name) for v in found)
    if group is not None and (not same_group(group,visible) or source['n']<=j.loaded and visible!=group):
        return wait_missing(ctx,frame,'原预选整组三列仍待核')
    match=[i for i in found if i.x==marked[0]]
    if len(match)!=1:
        return wait_missing(ctx,frame,'原预选的亮边、列号或名称待核')
    item=match[0]
    key=prefix+item.name
    if not item.description or stamp is not None and effect_id(item)!=stamp:
        return wait_missing(ctx,frame,'原选卡正文、数值或升级状态不一致')
    if expected!=key:
        return wait_missing(ctx,frame,'原预选的亮边、列号或名称待核')
    if j.pending or j.receipt(key) and prev==j.receipt(key):
        detail=choice_origin(j,key,kind,item)
        if stamp is None and not old_effect(ctx,kind,item):
            return wait_missing(ctx,frame,'旧预选缺少完整效果，主控、标签或无代价条件尚未消歧')
        if INCOMPLETE in detail:
            detail=fill_side(ctx,source,kind,item,frame)
            group=tuple(zip(cols,original_choice(detail)[2]))
    else:
        return wait_missing(ctx,frame,'当前高亮缺少原预选凭据')
    def point(f):
        """仅在完整效果、价格、亮边及当前确认文字全部有效时提交。"""
        current=tuple(zip(cols,original_choice(j.choice_detail(source))[2])) if INCOMPLETE in detail else group
        return quick_mark(f,item,kind,selected_now=True,group=current or visible,strict=bool(source and source['n']<=j.loaded))
    if j.pending:
        if click_after(ctx,key,'已选中'+kind+' '+item.name,action+item.name,point,
                       '确认'+kind+' '+item.name,detail=detail,visible=frame):
            return True
        return wait_missing(ctx,frame,'原选项确认按钮临按前变化')
    from modules.hotel.hotel_actions import click_displayed
    return click_displayed(ctx,action+item.name,point,'确认当前'+kind+' '+item.name,frame,detail=detail)

def choose_bless(ctx,items=None):
    """根据当前本局主控及三列实际文案，选择一次已核实的免费礼宾卡。"""
    j=ctx.journal
    insist(j.active and not j.pending,'免费选择前仍有未核账目')
    items=items or stable(ctx,rewards,seconds=6,frames=1)
    insist(items,'尚未辨清礼宾卡与免费选择条件')
    options=rank(ctx,'礼宾卡',[item for item in items if sensible(item)],life=getattr(ctx,'hotel_life',None))
    insist(options,'无已核准的礼宾卡')
    from modules.hotel.hotel_refresh import reroll_if_unmatched
    if reroll_if_unmatched(ctx,'礼宾卡',items,options):
        return
    best=options[0][1]
    ctx.log('礼宾卡 · 直接选 '+best.name+' · '+ '、'.join(options[0][2]))
    preselect(ctx,'礼宾卡',best,'bless_'+best.name,items)

@vision.frame_value
def lit(frame):
    """按列识别蓝色选中光或三边高光与纸面同时提亮。品质颜色和单边亮度均不算选中。"""
    result=[]
    paper={}
    from modules.hotel.hotel_pages import offer_title
    kind=offer_title(frame)
    if kind not in ('礼宾卡','纪念品'):
        return ()
    keys=layout.card_grid(frame,kind,COLUMNS)
    if not keys:
        return ()
    columns=dict(zip(COLUMNS,keys))
    for x in COLUMNS:
        values=[]
        for u in (x-166,x+146):
            b,g,r=layout.crop(frame,(u,256,u+20,440),columns[x]).astype('int16').transpose(2,0,1)
            # 实测被选中卡两侧蓝光 79% 和 37%，高亮蓝白色至少 7%，相邻金卡均为 0。
            values.append((((b-r>12)&(b>140)).mean(),((b-r>16)&(b>185)&(g>122)).mean()))
        blue=min(v[0] for v in values)>.18 and min(v[1] for v in values)>.035
        if blue:
            result.append(x)
            continue
        # 「冰镇潘趣」实测为白金三边，蓝光不足 3%。高亮笔画占比均超过 15%，
        # 描述下的空白纸面均值 244，另两张 218，三边均不足 1%。增加同页亮度差避免品质误判。
        edges=(layout.crop(frame,(x-172,256,x-146,425),columns[x]),
               layout.crop(frame,(x+142,256,x+177,425),columns[x]),
               layout.crop(frame,(x-139,211,x+138,253),columns[x]))
        # 同卡上边扫光只占 9.3%～10.1%，但整条横线仍覆盖 75% 以上，两侧竖线超过 90%。
        # 结合三个方向的最长亮线和两侧高光面积，拒绝只闪过局部的粒子、金卡原始边框。
        minima=tuple(edge.min(2) for edge in edges)
        coverage=[(low>185).mean(axis=axis).max() for low,axis in zip(minima,(0,0,1))]
        white=(min(coverage[:2])>.76 and coverage[2]>.61 and min((low>218).mean() for low in minima[:2])>.109)
        if white:
            # 只有具备白金亮边的列需要比较纸面。三列各取一次，避免重复遍历彩色像素。
            if not paper:
                paper={u:layout.crop(frame,(u-101,563,u+114,664),columns[u]).min(2).mean() for u in COLUMNS}
            if paper[x]>235 and paper[x]>max(paper[u] for u in COLUMNS if u!=x)+13:
                result.append(x)
                continue
        if button_brightness(frame)<145 or max(coverage[:2])<=.76:
            continue
        # III 精英三张同金，未选空白纸面反而更亮。白金上框和两侧外蓝色光带在标题外，
        # 配合确认键亮底与唯一同名定位，扫光不再要求全文同一行同时亮起。
        outer=[layout.crop(frame,(x+k,280,x+k+14,650),columns[x]).mean(axis=(0,1)) for k in (-185,177)]
        floor=min(c[0] for c in outer)
        tint=min(c[0]-c[2] for c in outer)
        halo=coverage[2]>.59 and floor>87 and tint>1
        # 蓝/紫卡扫光会只亮一侧，另一侧纸边亮线仍覆盖超过一半。两侧外圈均须偏蓝，
        # 还要有独立的亮确认按钮和全页唯一列，未选金框不能凭亮度单独成立。
        # 右列三边均亮，左右外蓝光最小差约 10；未选同金色卡的两侧均偏红。
        side_glow=min(coverage[:2])>.50 and (tint>14 and floor>65 or tint>7 and floor>86 and coverage[2]>.46)
        if halo or side_glow:
            result.append(x)
    return tuple(result)

@vision.frame_value
def reshape_menu(frame):
    """识别多组重塑左侧列表，返回每组成对的实际卡名与中心行。普通两张大卡的页面不具备该列表。"""
    # 右侧大卡正中 1085、1500，左表首行 y402，行距 151。只采用真实 Lv3 → Lv1 的同一行。
    import cv2
    if button_brightness(frame)<144 or cv2.countNonZero(cv2.inRange(
            layout.crop(frame,(1050,400,1114,442),('重塑列',1085),required=True),(158,158,158),(255,255,255)))<28:
        return ()
    seen=layout.expanded(frame,[(249,199,876,820)]).safe()
    if seen.dialog() or seen.blocking_notice() or seen.has(*DANGER):
        return ()
    labels=[t for t in seen.labels if t.confidence>.53]
    pairs=[]
    for t in labels:
        if not (position.inside(t.x,t.y,(335,212,489,792)) and t.text=='Lv3'):
            continue
        # 左右等级应在同一排，名称跟随各自的等级。原排距 151，用半排隔开上下两组。
        rhs=[a for a in labels if position.inside(a.x,a.y,(654,212,787,792)) and a.text=='Lv1'
             and 235<a.x-t.x<425 and a.bounds and t.bounds
             and max(a.bounds[1],t.bounds[1])<min(a.bounds[3],t.bounds[3])]
        def under(mark):
            return [a.text for a in labels if abs(a.x-mark.x)<92 and 0<a.y-mark.y<151/2
                    and len(a.text)>=2 and a.bounds and a.bounds[1]>=mark.y]
        before=under(t)
        after=under(rhs[0]) if len(rhs)==1 else []
        if len(rhs)==len(before)==len(after)==1:
            control=layout.measured(t)
            if control:
                pairs.append((before[0],after[0],int(t.y),control))
    return tuple(sorted(pairs,key=lambda a:a[2]))

@vision.frame_value
def reshape_layout(frame):
    """以两个大卡等级的实际位置选择裁边。左边出现列表时大卡一起向右移约 332 像素。"""
    import cv2
    # 取 Lv 字芯，不以左侧候选名单是否读全决定大卡位置。单列右卡与多列左卡相距 83。
    def letters(x):
        """统计黑带上白字的实际亮点，背景和卡片纹理不构成确认。"""
        return cv2.countNonZero(cv2.inRange(layout.crop(frame,(x-35,407,x+35,438),('重塑列',x),required=True),(175,175,175),(255,255,255)))
    return bool(min(letters(1085),letters(1500))>45 and letters(753)<40)

@vision.frame_value
def reshape_text(frame):
    """按等级字芯划定重塑双列。仅缓存当前帧局部读数，诊断与选卡共用。"""
    cols=((898,201,1266,775),(1316,199,1694,776)) if reshape_layout(frame) else ((551,210,930,779),(975,207,1382,784))
    return vision.sections(vision.panel(frame,'重塑'),[(36,20,340,107),(796,31,1160,101),(1280,26,1543,92),
            (1639,28,1824,93),(1541,944,1878,1037),*cols,(502,803,1471,942)]).safe()

def reshape_words(frame,center,boxes):
    """两种布局的内侧列只差 83 像素。标签跟随已核实的大卡，不按标签自身横坐标重选布局。"""
    delta=layout.offset(frame,('重塑列',center))
    actual=[area for box in boxes if (area:=layout.shifted(box,delta))]
    return vision.words_at(frame,*actual)


def evolution_line(frame,center,y,widths):
    """对同一行按三种内边距复读。两份文字一致才填补漏字，不把卡名当作正文。"""
    reads=reshape_words(frame,center,[(center-w,y-h,center+w,y+h) for w,h in widths])
    text=[s for s,q in reads if len(s)>=2 and vision.page_score(q)]
    repeated={s for s in text if text.count(s)>=2}
    return repeated.pop() if len(repeated)==1 else ''

@vision.frame_value
def reshape_view(frame):
    """读取唯一基础满级到重塑的卡面、实读效果、题头和无价确认键。圆形刷新键永远不点。"""
    if layout.offset(frame,'重塑说明') is None:
        return None
    shifted=reshape_layout(frame)
    page=reshape_text(frame)
    if (not confirm_target(frame) or page.has(*DANGER) or page.dialog() or page.blocking_notice() or
            not all(layout.page_text(frame,page,s,box) for s,box in (
                ('催化剂重塑',(36,20,340,107)),('请选择1个催化剂进行重塑',(796,31,1160,101)),
                ('查看催化剂',(1280,26,1543,92))))):
        return None
    pair=[]
    centers=(1085,1500) if shifted else (753,1168)
    for center,level in zip(centers,('Lv3','Lv1')):
        if layout.offset(frame,('重塑列',center)) is None:
            return None
        words=[t for t in page.labels if abs(t.x-center)<179 and t.confidence>.56 and 219<t.y<776]
        # 实机左蓝卡文字整栏分行漏掉“红石髓”，相同卡面的窄框仍读出了名称。
        # 卡名与标签分开裁读，当前帧至少两种边距一致，只允许修复本列；不能从订单填字。
        line=713 if shifted else 721
        cy=459 if shifted else 468
        names=[t.text for t in words if abs(t.y-cy)<16 and abs(t.x-center)<43]
        if not names:
            name=evolution_line(frame,center,cy,((43,17),(51,18),(57,19),(65,20),(79,20),(95,21)))
            if name:
                names=[name]
        tags=tuple(t.text for t in sorted(words,key=lambda t:t.x) if abs(t.y-line)<15)
        body=''.join(t.text for t in sorted(words,key=lambda t:t.y) if 508<t.y<664)
        # 蓝色协战卡漏掉首行时只剩第二行。按实际印刷行距 30 像素局部补读，
        # 单行漏读时只补本列，整段效果按同对卡片的描述作模糊核对。
        if not any(514<t.y<550 for t in words):
            y=530 if shifted else 538
            first=evolution_line(frame,center,y,((134,14),(138,15),(142,16)))
            if len(first)>=6:
                body=first+body
        # 当前两列各自实读标签。专属石只有一枚角色名，不能猜另一枚，也不从原单补字。
        catalog=getattr(vision.controller(),'catalog',None)
        if len(names)==1 and catalog:
            names=[catalog.item_name(names[0],kind='催化剂') or names[0]]
        single=bool(len(names)==len(tags)==1 and catalog and any(
            r['形态']==('基础' if level=='Lv3' else '进化') and r['标签']==tags[0] and r['限制参数']
            for r in catalog.lookup('催化剂',names[0])))
        if len(tags)!=2 and not single:
            # 协战、生存标签在蓝底检测时有时只读出右侧一个。三裁边中取一致的两个。
            # 标题和两行效果齐全，但“低频”在蓝底和紫底会分别漏字。每个标签独立补读，
            # 不能因一个框缺字丢弃已经在该位置核准的另一个，亦不能从另一张卡拷贝标签。
            restored=[]
            for x in (center-71,center+74):
                direct={t.text for t in words if abs(t.y-line)<15 and abs(t.x-x)<23}
                if len(direct)==1:
                    restored.append(direct.pop())
                    continue
                boxes=tuple((x-w,line-h,x+w,line+h) for w,h in ((26,15),(29,16),(34,17),(41,18),(50,20)))
                reads=[t for t,q in reshape_words(frame,center,boxes) if q>.52 and len(t)==2]
                votes={t for t in reads if reads.count(t)>=2}
                if len(votes)!=1 or direct:
                    return None
                restored.append(votes.pop())
            if any(t not in restored for t in tags):
                return None
            tags=tuple(restored)
        if (len(names)!=1 or not (len(tags)==2 or single)
                or not all(any(t.text==word for t in words) for word in ('Max',level))
                or len(body)<12 or evolution_risk(body)):
            return None
        # 左右相同的蓝字“高频”末尾方括号会与“造”粘连。仅去掉括号和空白，保留字词、数字及符号。
        pair.append((names[0],tags,body.translate(str.maketrans('','','【】[] '))))
    return tuple(pair)

@vision.frame_value
def _reshape_balance(frame):
    """只读重塑标题右侧招待券余额。实测该页币标右移，不能借商店页或加号旁的数字。"""
    from modules.hotel.hotel_counter import MONEY
    value=layout.number(frame,((1698,34,1779,88),(1702,32,1778,89),(1701,39,1773,83)),MONEY)
    if value is not None and layout.offset(frame,'重塑券') is not None:
        return int(value.replace(',',''))
    return None

def evolution_risk(body):
    """仅把明确的技能冷却缩短视为增益，不豁免费用、生命或其他属性的降低。"""
    from modules.hotel.hotel_strategy import RISK
    text=re.sub(r'(?:技能|绝技)(?:的)?冷却(?:时间)?(?:降低|减少)', '冷却缩短',layout.word(body))
    return any(k in text for k in BLOCK+RISK)

def related_effects(left,right):
    """两张重塑卡的说明在动效中漏字。仅对普通技能说明模糊匹配，费用与卡名另核。"""
    from difflib import SequenceMatcher
    if not left or not right or evolution_risk(left) or evolution_risk(right):
        return False
    return left==right or SequenceMatcher(None,left,right,autojunk=False).ratio()>.60


def same_evolution(actual,expected):
    """临按看卡名、各自标签与效果关系。图块变化时允许说明错字，不将文字相同当作实收。"""
    return bool(actual and expected and len(actual)==len(expected)==2
                and all(a[:2]==b[:2] for a,b in zip(actual,expected))
                and related_effects(actual[0][2],actual[1][2]))


def evolution_options(ctx,p,base,new):
    """按两侧名称、来源、角色编号、形态、等级和无附费列关联，列表和大卡共用。"""
    def applicable(row):
        return row['附费列']=='0' and (not row['限制参数'] or p.number in row['限制参数'].split('/'))
    # 目录负责核对来源和适用角色。两列效果均取本帧，不拿目录内容补写。
    return [(a,b) for a in ctx.catalog.lookup('催化剂',base) for b in ctx.catalog.lookup('催化剂',new)
            if a['形态']=='基础' and a['最高级']=='3' and applicable(a)
            and b['形态']=='进化' and b['最高级']=='1' and applicable(b)
            and b['来源编号']==a['编号']]

def reshape_pair(ctx,p,base,new,tags,changed):
    """两张卡各核自己的实读标签。火彩晶进化为榴尖晶时，目录的直伤变为真伤。"""
    choices=[(a,b) for a,b in evolution_options(ctx,p,base,new)
             if a['标签']=='/'.join(tags) and b['标签']=='/'.join(changed)]
    return choices[0] if len(choices)==1 else None

def shop_evolution(ctx,base,new):
    """本店只出售目录中有货架标记的基础形态。同名同进化名仍按编号、主控和来源区分。"""
    from modules.hotel.hotel_strategy import current
    options=[(a,b) for a,b in evolution_options(ctx,current(ctx),base,new) if '@' in a['综合货架']]
    return options[0] if len(options)==1 else None


def _shop_reshape_amount(ctx,frame,order):
    """只读同一件原单的重塑余额。order 是暂挂发出行、当前发出行或最近的旧买入确认行。"""
    from modules.hotel.hotel_counter import expected_funds,shop_source
    from modules.hotel.hotel_trip import supply_room
    j=ctx.journal
    if not (order and j.active and order['step'].startswith(('buy_','till_'))):
        return None
    key=order['step']
    _,room,old,charge,title=key.split('_',4)
    index=int(room)
    buy=key.replace('till_','buy_',1)
    source=j.origin(buy)
    bought=j.receipt(buy)
    opening=j.receipt('shop_open_'+room)
    if not (source and source['result']=='催化剂' and opening and opening['n']<source['n']
            and len(j.issued(buy))==1 and supply_room(j,index) and not j.in_room(index,'shopdone')
            and 0<int(charge)<=int(old)):
        return None
    if j.pending=='city_rejoin':
        # 本次续订仍待确认。旧实收按准备行指定的原购买序号核对，不能借别的同名订单。
        seat=j.origin(j.pending)
        if not (seat and j.pending_send and seat['n']+1==j.pending_send['n'] and order['n']<seat['n']):
            return None
        if j.deferred_close:
            if order is not j.deferred_close:
                return None
        elif (order is not bought or seat['result']!='核旧实收 '+str(order['n'])
              or order['result']!=f'已实收 {title} · 等待金额回读'):
            return None
    elif order is not (j.pending_send if j.pending else shop_source(j)):
        return None
    prep=j.origin(key)
    if not (prep and len(j.issued(key))==1):
        return None
    if order['state']=='发出':
        if prep['n']+1!=order['n'] or j.receipt(key):
            return None
    elif order is not j.receipt(key) or order['n']<=prep['n']+1:
        return None
    if key!=buy and not (bought and bought['result']==f'已实收 {title} · 等待金额回读'
                         and source['n']<bought['n']<prep['n']):
        return None
    due=int(old)-int(charge)
    if expected_funds(j,index)!=(due if bought else int(old)):
        return None
    pair=reshape_view(frame)
    if not pair:
        return None
    (base,tags,body),(new,changed,effect)=pair
    if base!=title or not related_effects(body,effect):
        return None
    matched=shop_evolution(ctx,base,new)
    if not matched or (matched[0]['标签'],matched[1]['标签'])!=('/'.join(tags),'/'.join(changed)):
        return None
    amount=_reshape_balance(frame)
    return amount if amount==due else None


def shop_reshape_balance(ctx,frame,order):
    """返回同房同件的实读余额或 None。完整重塑页与原单不合时在首帧报告，不改账、不发操作。"""
    amount=_shop_reshape_amount(ctx,frame,order)
    if amount is None and order and ctx.journal.active and reshape_view(frame):
        # 续订载入观察可长达 47 秒，不能等页面换掉后才报告原单冲突。
        stamp=(ctx.journal.begin,order['n'],ctx.focus_epoch)
        if getattr(ctx,'hotel_reshape_gap',None)!=stamp:
            from modules.recovery import incidents
            incidents.signal(ctx,'receipt',frame=frame,pending=True,can_repeat=False)
            ctx.hotel_reshape_gap=stamp
            ctx.log('重塑原单、可售形态、两侧效果或实扣余券待核 · 仅补读，不重购')
    return amount


def reshape_balance(frame):
    """兼容续订的单帧调用。像素读数可缓存，订单与当局状态必须逐次判断。"""
    ctx=vision.controller()
    j=getattr(ctx,'journal',None)
    if j and j.pending=='city_rejoin':
        order=j.deferred_close
        if not order:
            seat=j.origin('city_rejoin')
            raw=(seat or {}).get('result','')
            match=re.fullmatch(r'核旧实收 ([1-9][0-9]*)',raw)
            if not match or not j.begin<int(match[1])<seat['n']:
                return None
            order=j.history[int(match[1])-1]
        return shop_reshape_balance(ctx,frame,order)
    return _reshape_balance(frame)


def paid_reshape(ctx,key,base,*,expected_pair,first_frame=None):
    """核清原柜台购买后直接出现的重塑页，只返回原房与已核的成交后余额，不发购买。"""
    from modules.hotel.hotel_counter import shop_source
    j=ctx.journal
    _,room,old,charge,name=key.split('_',4)
    index=int(room)
    expected=int(old)-int(charge)
    order=j.pending_send if j.pending else shop_source(j)
    insist(order and order['step']==key and base==name,'重塑与原商品不符')
    def same_order(frame):
        if same_evolution(reshape_view(frame),expected_pair):
            return shop_reshape_balance(ctx,frame,order)
    # 卡面已经完整时先查原分派帧的实扣，不能等下一张图才发现同名或余额冲突。
    first=same_order(first_frame) if first_frame is not None else None
    # 只在原分派帧缺失时再取新图。本单已同时核对商品、免费进化对和实际余券，临按还会核实同一余额。
    amount=first if first is not None else stable(ctx,same_order,seconds=3,frames=1)
    insist(amount==expected,'重塑页的原单金额待核，禁止补买')
    result=f'{base} · 本局招待券 {old} - {charge} = {expected}'
    if j.pending:
        insist(j.pending==key and j.pending_send and j.pending_send['step']==key,'重塑前原单未发或另有未结操作')
        confirm(ctx,key,result)
    else:
        from modules.hotel.hotel_counter import old_balance,settle_legacy
        old_order=shop_source(j)
        insist(old_order and old_order['step']==key,'重塑前原单未核实')
        if old_order['result']!=result:
            settle_legacy(j,index,str(amount))
            insist(old_balance(j,index,old_order)==str(amount),'重塑前旧单实收金额未核实')
    return index,expected

def preferred_evolution(ctx,f,current_pair,profile):
    """对实际读到的多组 Lv3 → Lv1 比较主控匹配度，无法确定其他卡时保留完整可查的现有高亮。"""
    from modules.hotel.hotel_strategy import score
    options=reshape_menu(f) if reshape_layout(f) else ()
    if len(options)<2:
        return None
    scores=[]
    for base,new,y,x in options:
        # 列表只供排序。实际提交时还要在大卡逐侧核对标签与完整效果。
        matched=[a for a,b in evolution_options(ctx,profile,base,new) if a['效果检索']==b['效果检索']]
        if len(matched)!=1:
            return None
        row=matched[0]
        points,_=score(profile,row['标签'].split('/'),row['效果检索'],title=base)
        scores.append((points,(base,new)==current_pair,base,new,y))
    if not any(s[1] for s in scores):
        return None
    ctx.log('重塑可选 '+str([(a,b,c) for c,_,a,b,_ in scores]))
    best=max(scores)
    return best[2:] if not best[1] else None

def evolution_marks(frame):
    """仅从已经完整核过的重塑页截取实测字行。扫光、卡面背景及相邻刷新键不作同卡依据。"""
    from modules.hotel.hotel_counter import mark_patches
    page=reshape_text(frame)
    boxes=[]
    for key,name,box in (('主框','催化剂重塑',(36,20,340,107)),
                        ('重塑说明','请选择1个催化剂进行重塑',(796,31,1160,101))):
        hit=layout.text_anchor(frame,key)
        if not hit or not hit.bounds or hit.text!=name or not vision.page_score(hit.confidence):
            hit=layout.one(frame,name,box)
            if not hit or not hit.bounds:
                return None
        boxes.append(tuple(map(int,hit.bounds)))
    shifted=reshape_layout(frame)
    centers=(1085,1500) if shifted else (753,1168)
    cy=459 if shifted else 468
    for center,level in zip(centers,('Lv3','Lv1')):
        delta=layout.offset(frame,('重塑列',center))
        # reshape_text 已把两张卡分别还原到各自局部坐标。只回加本列一次。
        labels=[t for t in page.labels if t.bounds and abs(t.x-center)<179 and t.confidence>.56]
        levels=[t for t in labels if t.text==level and 219<t.y<cy]
        names=[t for t in labels if abs(t.y-cy)<16 and abs(t.x-center)<43]
        lines=[t for t in labels if 508<t.y<664]
        if len(levels)!=1 or len(names)>1 or not lines or delta is None:
            return None
        # reshape_view 可由两份窄框补齐漏检的名称。沿同列实测名心取字，不能因此丢掉整组图文。
        title=names[0].bounds if names else (center-95,cy-20,center+95,cy+20)
        # 两侧都有同名、同级但类型不同的催化剂。补读过的标签也须按原列和印刷行高一同复核。
        y=713 if shifted else 721
        tags=sorted((t for t in labels if abs(t.y-y)<15),key=lambda t:t.x)
        tag_boxes=([t.bounds for t in tags] if len(tags)==2 else [(center-114,y-17,center+114,y+17)])
        for box in (levels[0].bounds,title,min(lines,key=lambda t:t.y).bounds,*tag_boxes):
            area=layout.shifted(box,delta)
            if not area:
                return None
            boxes.append(area)
    return mark_patches(frame,boxes)


def reshape(ctx,frame=None):
    """核实本次左右两列和免费确认。商城插入重塑时把买入和免费变换分成两笔处理。"""
    from modules.hotel.hotel_strategy import current
    j=ctx.journal
    frame=frame if frame is not None else ctx.diagnostic_frame()
    from modules.hotel.hotel_pages import wait_missing
    # 重塑后双卡合为一张，立刻重读原两列既浪费时间，又把结果动画当作漏字。
    # 仅同窗本笔已发后的短过渡看有无成对卡片，出现新组合即按现画面处理；超时回公共纠错。
    import time
    if (j.pending_send and (j.pending or '').startswith('reshape_')
            and (getattr(ctx,'hotel_delivery_scope',None) or ())[:2]==(j.pending,j.pending_send['n'])
            and 0<=time.monotonic()-getattr(ctx,'hotel_delivery_at',0.)<4.6):
        if j.pending.startswith('reshape_shop_'):
            # 该单只等柜台，商店代币余额由柜台的新帧核实，重塑页无需重复看两列。
            return ctx.wait(.20)
        columns=(1085,1500) if reshape_layout(frame) else (753,1168)
        if (not all(layout.offset(frame,('重塑列',x)) is not None for x in columns)
                or not confirm_target(frame)):
            return ctx.wait(.12)
    if (j.pending or '').startswith('reshape_shop_'):
        return wait_missing(ctx,frame,'商店重塑已发，等原柜台或房间回读')
    # 进入重塑时上沿标题和按钮先亮，牌面仍为冰片。按同一笔、本页起始时刻
    # 限定动画期，卡名一旦可读就复用实测定位，不能叠加多轮等待。
    key=j.begin,j.seq,ctx.focus_epoch
    opening=getattr(ctx,'hotel_shape_enter',None)
    now=time.monotonic()
    if not opening or opening[0]!=key:
        opening=ctx.hotel_shape_enter=(key,now)
    if now-opening[1]<1.65:
        # 冰片退场时左列先露字，另一列尚未清楚。只在两列题名已出现时提前读全文。
        cols=(1085,1500) if reshape_layout(frame) else (753,1168)
        if not all(layout.offset(frame,('重塑列',x)) is not None for x in cols):
            return ctx.wait(.12)
    pair=reshape_view(frame)
    if not pair:
        if now-opening[1]<1.65:
            return ctx.wait(.09)
        return wait_missing(ctx,frame,'重塑左右候选待核')
    insist(j.active,'免费重塑缺少原局')
    (base,tags,body),(new,changed,effect)=pair
    if not related_effects(body,effect):
        return wait_missing(ctx,frame,'重塑前后完整效果或免费条件待核')
    profile=current(ctx)
    matched=reshape_pair(ctx,profile,base,new,tags,changed)
    if not matched:
        return wait_missing(ctx,frame,'重塑实读标签、主控与进化来源待核')
    row,choice=matched
    from modules.hotel.hotel_counter import shop_source
    key=j.pending or shop_source(j).get('step','')
    funds=None
    name='reshape_'+new
    if key.startswith(('buy_','till_')):
        # 同名专属石不一定在售。不能用另一形态的重塑页核销本单。
        if '@' not in row['综合货架'] or key.split('_',4)[-1]!=base:
            return wait_missing(ctx,frame,'重塑原件与货架形态不符，保留原购买')
        index,funds=paid_reshape(ctx,key,base,expected_pair=pair,first_frame=frame)
        name=f'reshape_shop_{index}_{funds}_{new}'
    else:
        # 满级原件与进化关系已经从当前页核对。可由普通战斗、赠送、连选或事件进入，不追溯排队来源。
        if j.pending and j.pending.startswith('evo_pick_'):
            source=j.origin(j.pending)
            insist(j.pending_send and j.pending_send['step']==j.pending and source
                   and source['n']+1==j.pending_send['n'],'原重塑预选没有对应的发出凭据')
            # 旧版准备行没有详情，仍按已核实的唯一目录来源确认。新预选还必须是原来那一对。
            if j.pending!='evo_pick_'+new or source['result'] not in ('',base+' → '+new):
                return wait_missing(ctx,frame,'重塑预选与当前高亮不符')
            confirm(ctx,j.pending,'已选重塑 '+base+' → '+new)
        elif j.pending and j.pending.startswith('reshape_'):
            from modules.hotel.hotel_pages import free_successor
            insist(free_successor(j),'商店重塑须按原房余额核实')
            if j.pending==name:
                return wait_missing(ctx,frame,'已提交的免费重塑仍在原页')
            if reshape_layout(frame):
                # 列表换了高亮不代表原任务完成。目录中有多个同名进化，已知原编号时逐对核。
                prior=j.origin(j.pending)['result']
                for old,after,_,_ in reshape_menu(frame):
                    if 'reshape_'+after!=j.pending:
                        continue
                    pairs=evolution_options(ctx,profile,old,after)
                    if not prior or not pairs or any(prior=='进化 '+a['编号']+' '+b['编号'] for a,b in pairs):
                        return wait_missing(ctx,frame,'已提交的原重塑仍在候选列表，保留原单')
            confirm(ctx,j.pending,'下一组免费重塑 '+base+' → '+new)
        elif j.pending:
            from modules.hotel.hotel_pages import free_successor
            insist(free_successor(j),
                   '免费重塑仍有未结账目')
            confirm(ctx,j.pending,'进入免费催化剂重塑 '+base+' → '+new)
        best=preferred_evolution(ctx,frame,(base,new),profile)
        if best:
            def change(f):
                """切换左侧一行，点击范围避开右侧刷新和最终确认。只对同一对、同一行生效。"""
                if same_evolution(reshape_view(f),pair):
                    hits=[item for item in reshape_menu(f) if item[:2]==best[:2]]
                    if len(hits)==1:
                        return hits[0][3]
            detail=best[0]+' → '+best[1]
            from modules.hotel.hotel_actions import click_displayed
            return click_displayed(ctx,'evo_pick_'+best[1],change,'选择重塑 '+detail,frame,detail=detail)
    from modules.hotel.hotel_counter import same_patch
    marks=evolution_marks(frame)
    # 临按仍在本张新图核实余券。金额只允许原数字栏逐像素相同，变化后用完整数值入口。
    current_funds=funds is None or reshape_balance(frame)==funds
    money=None
    if funds is not None and current_funds:
        # 只保留确实包含本次数字的原行，两侧留一字高，防止位数变化落在旧框外。
        hit=layout.text_anchor(frame,'重塑券')
        if hit and hit.bounds and layout.word(hit.text).replace(',','')==str(funds):
            l,t,r,b=map(int,hit.bounds)
            pad=max(6,b-t)
            l,t,r,b=layout.clip(frame,(l-pad,t-4,r+pad,b+4))
            if l<r and t<b and frame[t:b,l:r].std()>=6:
                money=frame[t:b,l:r].copy()
    first_button=confirm_target(frame)
    from modules.hotel.hotel_counter import mark_patches
    # 原行已确认免费。同一组重塑图文仍在时，右下亮键可直接沿用，不重复作四次全行识字。
    footer=mark_patches(frame,(HEADER[2],)) if first_button else None
    epoch=ctx.focus_epoch
    reused=checked=quick=0
    def target(frame):
        """本动作只对照本次字行。免费确认行独立核实，鼠标悬停改变底色不连带重读两张卡。"""
        nonlocal reused,checked,marks,quick
        import numpy as np
        checked+=1
        if funds is not None and not (money is not None and ctx.focus_epoch==epoch
                                      and np.array_equal(frame[t:b,l:r],money)):
            if reshape_balance(frame)!=funds:
                return None
        if marks and ctx.focus_epoch==epoch and all(same_patch(frame,*v) for v in marks):
            reused+=1
            if footer and same_patch(frame,*footer[0]):
                button=free_choice_button(frame)
                if button:
                    quick+=1
                    return button
            return confirm_target(frame)
        if same_evolution(reshape_view(frame),pair):
            # 初次动画合框或某行被遮挡后，沿用本次新核清的原卡；不把第一次缺证带入全部临按。
            if ctx.focus_epoch==epoch:
                marks=evolution_marks(frame)
            return confirm_target(frame)
        return None
    ctx.log('实读重塑 '+base+' '+row['编号']+' → '+new+' '+choice['编号'])
    detail='进化 '+row['编号']+' '+choice['编号']
    # 已核实的本次整页只提供首次定位，正式送出仍会重取独立新图核两列。未发重试不能复用此定位。
    from modules.hotel.hotel_actions import send_located
    initial=(first_button if current_funds and frame is vision.current_frame(ctx)
             and ctx.focus_epoch==getattr(ctx,'hotel_dispatch_epoch',None) else None)
    start=time.monotonic()
    send_located(ctx,name,target,'免费重塑 '+new,detail,initial,ctx.focus_epoch)
    ctx.log(f'重塑核实至按下 {time.monotonic()-start:.2f} 秒 · {new} · 图文复用 {reused}/{checked} · 确认行复用 {quick}')
