"""旅馆战败与同号旧档终止分别核账。战败不借旧档按钮，主动终止不写成通关或战败。"""
from modules.hotel import hotel_layout as layout
from modules.control.vision import position
from modules.hotel import hotel_vision as vision
from modules.hotel.hotel_actions import stable,click,confirm
from modules.hotel.hotel_session import insist
from modules.hotel.hotel_lobby import page_label,page_button,page_word,readable,PAGE_MIN

# 从已校验的 1080p 结算布局取标题、说明、提示和操作区。仅限制搜字范围，不是失败页固定按钮。
BLOCKS=((32,22,540,143),(594,22,1328,318),(387,321,1538,845),(352,850,1568,1053))

from modules.hotel.hotel_routes import THEMES

# 末房战败时可见该布局。标题在画面中央偏上，不在胜利“退房离店”所在的顶部。
FAIL_TITLE=(873,213,1048,267)
FAIL_LEFT=(627,963,787,1014)
FAIL_RIGHT=(1139,963,1289,1014)

@vision.frame_value
def failed_title(frame):
    """仅作页面分流，读取战斗失败标题。实际结清前仍须同局战斗、旅馆说明、双按钮和无费用。"""
    # 仅在标题行可能有亮字时运行短行识别，避免给每帧战斗和选项添一次文字检测。
    return page_label(frame,'战斗失败',FAIL_TITLE) is not None

@vision.frame_value
def failure_heading(frame):
    """与完整判败共用可见标题区域。只作分流和退出残留否决，不能单凭标题结清本局。"""
    area=(640,27,1280,400)
    names=('挑战失败','入住失败','战斗失败')
    hits=[hit for t in layout.expanded(frame,[area]).labels if position.inside(t.x,t.y,area)
          and (hit:=page_word(frame,t,names))]
    if len(hits)>1:
        return '失败标题冲突'
    if hits:
        return hits[0].text
    return '战斗失败' if failed_title(frame) else None


def other_theme(panel):
    """可见的其它旅馆主题不能替本次失败作证。没有主题时仍由各自的整页证据判定。"""
    from modules.hotel.hotel_routes import active_goal
    j=getattr(vision.controller(),'journal',None)
    if not j or not j.active:
        return False
    theme=active_goal(j).theme
    return any(readable(t.confidence) and t.text.removesuffix('层级') in THEMES
               and t.text.removesuffix('层级')!=theme and position.inside(t.x,t.y,(0,0,1920,422))
               for t in panel.labels)


@vision.frame_value
def battle_panel(frame):
    """同一张战败图核实标题、旅馆说明、双按钮和无费用。只交实测控件，指针及本局凭据另核。"""
    if failure_heading(frame)!='战斗失败':
        return None
    # 原图的“提示”是两行战斗建议的标题，落在原提示框扩大后的上沿。
    # 只排除这一个实测标签，不能让通用弹窗判断否决该页，也不能让它遮蔽真正的询问。
    tips=(594,290,1328,414)
    buttons=(525,936,1402,1041)
    words=layout.expanded(frame,[tips,buttons,(491,412,1429,935)]).safe()
    if words.has('续订','放弃','消耗','支付','购买','精力','复苏','领取','确认','取消','是否','体力','复活','扣除','付费'):
        return None
    evidence=[t for t in words.labels if t.bounds and readable(t.confidence) and
              position.inside(t.x,t.y,tips) and any(k in t.text for k in ('催化剂','礼宾卡','纪念品'))]
    if not evidence:
        return None
    def button(name,box):
        # 优先用整行实测字框，漏字才补对应按钮。按钮原文不按相似字改写。
        hits=[t for t in words.labels if t.bounds and t.text==name and position.inside(t.x,t.y,box)]
        if len(hits)==1 and readable(hits[0].confidence):
            return layout.measured(hits[0])
        return page_button(frame,name,box) if len(hits)<2 else None
    left=button('终止并结算',FAIL_LEFT)
    right=button('重新挑战',FAIL_RIGHT)
    if not left or not right or left.bounds[2]>=right.bounds[0]:
        return None
    advice=[t for t in words.labels if t.bounds and t.text=='提示' and readable(t.confidence)
            and position.inside(t.x,t.y,(920,289,1000,330)) and any(t.y<item.y for item in evidence)]
    if (words.without_controls(*advice) if len(advice)==1 else words).blocking_notice():
        return None
    return left,right


def failure_controls(frame):
    """点击前单独核指针和当前登记。分流只看图，不能从缓存继承点击权限。"""
    from modules.management.tools import story_skip
    controls=battle_panel(frame)
    if (controls and story_skip.clickable()
            and not other_theme(layout.expanded(frame,[(32,22,540,143),(1415,93,1684,170)]))):
        return controls


def failed_room(frame):
    controls=failure_controls(frame)
    if controls:
        return '战斗失败',controls[0]

def explicit(frame,*,direct=False):
    """只识别带旅馆或本主题的明确失败标题，不由残血、目标丢失、断线或大厅出现倒推死亡。"""
    if failure_heading(frame)=='失败标题冲突':
        return None
    if not direct:
        fixed=failed_room(frame)
        if fixed:
            return fixed
    p=layout.expanded(frame,BLOCKS)
    title=failure_heading(frame)
    if title not in ('挑战失败','入住失败','战斗失败') or other_theme(p) or not any(
            t.bounds and t.text in ('希尔伯特旅馆',*THEMES,*(t+'层级' for t in THEMES))
            and readable(t.confidence) and position.inside(t.x,t.y,(0,0,1920,422)) for t in p.labels):
        return None
    p.safe()
    if p.dialog() or p.blocking_notice() or p.has('放弃','复活','复苏','支付','是否','使用','精力','终止','消耗',
                                                   '补充','购买','确认','取消','兑换','领取','重试','续订','断线'):
        return None
    # 只匹配完整目的地，绝不把“重新挑战”、“确定”或仅有“退出”的按钮视为返回大厅。
    t=page_label(frame,('返回旅馆大厅','返回希尔伯特旅馆'),(390,875,1530,1032))
    point=None
    if t:
        # 按本帧实测字界检查相邻操作。透出的另一按钮不与当前文字合并。
        l,top,r,b=t.bounds
        if not any(not t.same_detection(a) and l-30<a.x<r+30 and top-15<a.y<b+15 for a in p.labels):
            point=layout.measured(t)
    return title,point

@vision.frame_value
def points_header(frame):
    """仅以左上独立的“客房寻珍”识别页面，不把标题本身当作结算授权。"""
    boxes=((470,264,618,319),(479,266,612,314))
    return (any(t=='客房寻珍' and readable(q) for t,q in vision.words_at(vision.panel(frame,'寻珍'),*boxes))
            or bool(page_label(frame,'客房寻珍',boxes[0])))

# 本函数还依赖当前指针状态，只复用内部固定框，不能缓存整项结算资格。
def points(frame):
    """只读寻珍两枚印记和按钮状态。只返回实读数量，不向调用者交付领取控件。"""
    import re
    from modules.management.tools import story_skip
    if not story_skip.clickable() or not points_header(frame):
        return None
    body=(535,321,1391,810)
    items=layout.expanded(frame,[body]).safe()
    if items.has('精力','体力','消耗','领取','使用','支付','购买','兑换','激励','重试','复活','补充','是否花费'):
        return None
    # 战败后两枚印记在 x888、1032，金额 120、75 只是本次读数，任何数量均来自当帧。
    question,cancel,yes=vision.words_at(vision.panel(frame,'寻珍'),
        (752,555,1154,605),(750,737,827,789),(1081,740,1178,788))
    if (layout.word(question[0]).rstrip('?')!='当前进度可获得以上奖励,是否结算' or not readable(question[1]) or
            cancel[0]!='取消' or yes[0]!='确认' or min(cancel[1],yes[1])<.58):
        return None
    # 两列数值之间仅 144 像素，两次各自扩框会把相邻数量也读进来。按整排实测列序配对。
    amounts=sorted((a for a in items.labels if a.bounds and a.confidence>=.59
                    and re.fullmatch('[0-9]{1,4}',layout.word(a.text))
                    and position.inside(a.x,a.y,(842,498,1076,532))),key=lambda a:a.x)
    if len(amounts)!=2 or amounts[0].bounds[2]>=amounts[1].bounds[0]:
        return None
    confirm_at=layout.button(frame,'确认',(1081,740,1178,788))
    cancel_at=layout.button(frame,'取消',(750,737,827,789))
    if not confirm_at or not cancel_at or confirm_at.bounds[0]<=cancel_at.bounds[2]:
        return None
    # 黄色、红色印记与各自数量相隔约 78。按每个实际数字中心分别核上方印记。
    values=[]
    for i,(entry,x) in enumerate(zip(amounts,(888,1032))):
        if not position.near(entry.x,entry.y,x,515):
            return None
        value=layout.reread(frame,entry,r'[0-9]{1,4}',score=.59)
        if not value:
            return None
        area=layout.shifted((x-38,399,x+38,476),(entry.x-x,entry.y-515))
        if not area:
            return None
        b,g,r=layout.crop(frame,area).astype('int16').transpose(2,0,1)
        ink=((r>155)&(g>105)&(r-b>65)) if not i else ((r>120)&(r-g>75)&(r-b>68))
        if ink.mean()<.16:
            return None
        values.append(value)
    return tuple(values)

class RewardConfirmationRequired(RuntimeError):
    """已读清发奖确认页，不可把明确未授权的结算当作缺字反复重试。"""


def score(ctx):
    """只核失败页的原单和奖励明细，不确认可能发放奖励的结算。旧版已发送的先查后继。"""
    from modules.hotel.hotel_checkout import battle_history
    j=ctx.journal
    battle_history(ctx)
    insist(not ctx.claim_attempted and j.prior['step']=='defeat' and j.prior['result']=='战斗失败',
           '没有本局战败，不处理结算对话')
    if j.pending=='fall_points':
        from modules.hotel.hotel_pages import previous_page
        return previous_page(ctx,ctx.hotel_dispatch,ctx.hotel_last_frame)
    state=stable(ctx,points,seconds=1.8,frames=1)
    insist(state,'战败结算项目待核')
    if j.pending=='fall_open':
        j.record('失败转场','fall_open','客房寻珍')
    proof=j.receipt('fall_open')
    insist(proof and proof['n']>j.prior['n'] and proof['result']=='客房寻珍' and not j.pending,
           '本局没有失败结算来路')
    ctx.note('战败 · 客房寻珍显示可获奖励 '+state[0]+' / '+state[1]+' · 未确认、未重开')
    raise RewardConfirmationRequired('本次仅核奖励，失败结算可能发放奖励，保留原进度和页面')

# 同一个结算界面有双栏、三栏两种排版。先读全部栏目，再给每栏找本列的增量。
RESULT_BOXES=((871,29,1049,85),(870,85,958,124),(954,85,1040,125),(752,964,839,1013),(1049,964,1204,1014))

def result_guard(frame,panel,heading):
    """独立于退出键的本局使用明细、激励说明不作弹窗。保留新价格、确认框和其它控件。"""
    if heading=='退房离店' and panel.has('消耗'):
        # 左侧圆盘每个节点有「消耗」和下方用量，右侧同排为获得的道具。
        # 仅排除实见成对的旧明细。扩大识别框时这些字也可能进入中央弹窗的观察区。
        details=[t for t in panel.labels if t.text=='消耗' and t.bounds
                 and position.inside(t.x,t.y,(351,292,846,590))
                 and any(n.text.isdecimal() and n.bounds and n.y>t.y
                         and n.bounds[1]<=t.bounds[3]+(t.bounds[3]-t.bounds[1])
                         and n.bounds[0]<t.bounds[2] and n.bounds[2]>t.bounds[0] for n in panel.labels)]
        if details and any('获得'+name in t.text for t in panel.labels for name in ('礼宾卡','纪念品','催化剂')):
            panel=panel.without_controls(*details)
    if heading=='退房离店' and panel.has('领取','消耗'):
        from modules.hotel.hotel_checkout import reward_reading
        proof=reward_reading(frame)
        if proof:
            exit_label=page_label(frame,'退出',RESULT_BOXES[-2])
            if exit_label and all(t.bounds[0]>exit_label.bounds[2] for t in proof):
                return panel.without_controls(*proof)
    return panel

def exit_control(frame,heading):
    """同页核左右按钮，返回实测退出文字，永不以另一边的重新挑战代替。"""
    head=page_label(frame,heading,RESULT_BOXES[0])
    left=page_label(frame,'退出',RESULT_BOXES[-2])
    right=page_label(frame,'重新挑战',RESULT_BOXES[-1])
    if not all(t and t.bounds for t in (head,left,right)):
        return None
    if left.bounds[2]>=right.bounds[0]:
        return None
    cover=result_guard(frame,layout.expanded(frame,((697,406,1223,664),)),heading)
    # 兑换可能是本页的计分栏，须由 result_metrics 先验证且只排除该控件。
    if cover.blocking_notice() or cover.has('是否','支付','重试','放弃','领取','使用','充值','购买','消耗'):
        return None
    return layout.measured(left)

@vision.frame_value
def metric_columns(frame):
    """根据整组列名区分排版。金额只认同列实测边界与独立笔画，禁止把漏读的周栏并入会员栏。"""
    import re
    panel=layout.expanded(frame,((342,630,892,848),))
    names=('每周报酬','会员特权','积分兑换')
    titles=sorted((a for a in panel.labels if a.text in names),key=lambda a:a.x)
    labels=tuple(a.text for a in titles)
    if labels not in (names,names[1:]):
        return None
    cols=(471,625,783) if labels==names else (540,703)
    if not all(a.bounds and readable(a.confidence) and position.near(a.x,a.y,x,685)
               for a,x in zip(titles,cols)):
        return None
    if any(u.bounds[2]>=v.bounds[0] for u,v in zip(titles,titles[1:])):
        return None
    amount=r'(?:\+[0-9]{1,5}|\+[0-9]{1,2},[0-9]{3}|0)'
    rule=rf'(?:{amount}|\({amount}\))'
    values=sorted((a for a in panel.labels if a.bounds and re.fullmatch(rule,layout.word(a.text))
                   and any(position.near(a.x,a.y,x,793) for x in cols)
                   and any(a.bounds[1]>t.bounds[3] for t in titles)),key=lambda a:a.x)
    if len(values)!=len(cols) or any(u.bounds[2]>=v.bounds[0] for u,v in zip(values,values[1:])):
        return None
    result=[]
    # 同列以实测标题及数字的横向投影相交、数字位于下方和完整列序判断，不再限制两列必须同高。
    for label,entry,x in zip(titles,values,cols):
        if (not position.near(entry.x,entry.y,x,793) or entry.bounds[1]<=label.bounds[3]
                or max(entry.bounds[0],label.bounds[0])>=min(entry.bounds[2],label.bounds[2])):
            return None
        v=layout.reread(frame,entry,rule)
        if not v:
            return None
        result.append(v.strip('()'))
    return panel,tuple(result),titles[-1]


@vision.frame_value
def result_metrics(frame):
    """列归属先于奖励与弹窗核验，只有本帧这一条积分栏可排除。"""
    columns=metric_columns(frame)
    if not columns:
        return None
    panel,result,credit=columns
    head=result_header(frame)
    guard=result_guard(frame,panel.without_controls(credit),head[0] if head else '').safe()
    if guard.blocking_notice() or guard.has('是否','取消','支付','重试','放弃','领取','消耗'):
        return None
    return result,credit

@vision.frame_value
def result_header(frame):
    """结算只读结果标题和实得进度。合框只截白色进度数字，不再识别左侧罗马字。"""
    import re
    head=page_label(frame,('退房离店','住宿中止'),RESULT_BOXES[0])
    if not head or not head.bounds:
        return None
    rule=r'[0-9]{1,2}/[1-9][0-9]?'
    count=layout.number(frame,((954,85,1040,125),(957,88,1045,120),(960,85,1036,120)),rule,score=.54)
    if not count:
        # 结算进度跟随标题居中。只用分隔空隙取右半行，不再逐笔判档。
        import cv2
        hits=[t for t in layout.expanded(frame,((799,77,1124,134),)).labels
              if t.bounds and t.y>head.y and '/' in t.text and readable(t.confidence)]
        if len(hits)!=1:
            return None
        hit=hits[0]
        value=layout.word(hit.text)
        if re.fullmatch(rule,value):
            count=value
        else:
            l,y,r,b=layout.clip(frame,(hit.bounds[0]-5,hit.bounds[1]-4,hit.bounds[2]+5,hit.bounds[3]+4))
            roi=layout.crop(frame,(l,y,r,b))
            cols=(cv2.cvtColor(roi,cv2.COLOR_BGR2HSV)[:,:,2]>=140).any(axis=0).nonzero()[0].tolist()
            gap,edge=max(((z-a,(a+z)//2) for a,z in zip(cols,cols[1:])),default=(0,0))
            if gap<(b-y)*.25:
                return None
            text,q=vision.words_at(frame,(l+edge,y,r,b))[0]
            count=layout.word(text)
            if not readable(q) or not re.fullmatch(rule,count):
                return None
    done,total=map(int,count.split('/'))
    if done>total:
        return None
    from modules.hotel.hotel_room import registered
    goal=registered()
    return head.text,('难度'+goal.rank if goal else None),count

def result_details(frame,heading):
    """只接受同一份完整结果。真实失败仅核实已见过的双栏，胜利可见两栏或三栏。"""
    header=result_header(frame)
    if not header or header[0]!=heading or not exit_control(frame,heading):
        return None
    metrics=result_metrics(frame)
    if not metrics:
        return None
    vals,credit=metrics
    if heading=='住宿中止' and len(vals)!=2:
        return None
    cover=layout.expanded(frame,((621,295,1328,828),(580,890,1345,1035)))
    # 道具是否齐全不影响已核标题、房数、整组积分与退出。独立弹窗和其他收费提示仍否决。
    clean=result_guard(frame,cover.without_controls(credit),heading).safe()
    if clean.blocking_notice() or clean.has('是否','取消','支付','重试','放弃','确定','领取','继续','消耗'):
        return None
    return header,vals

def closing(ctx,frame):
    """本局已经战败且结算按下后，核对真实完成房数与两个增量。退出只作用于失败页左侧。"""
    from modules.hotel.hotel_routes import active_goal
    from modules.hotel.hotel_checkout import battle_history,battle_room
    import re
    j=ctx.journal
    if j.pending=='lost':
        from modules.hotel.hotel_pages import previous_page
        return previous_page(ctx,ctx.hotel_dispatch,frame)
    goal=active_goal(j)
    evidence=j.origin('fall_points')
    insist(j.prior['step']=='defeat' and evidence and evidence['n']>j.prior['n'] and
           (j.pending=='fall_points' or not j.pending and j.receipt('fall_points')),
           '缺少本局战败结算的来源')
    done=next((battle_room(r) for r in reversed(battle_history(ctx)) if battle_room(r)),None)
    from modules.hotel.hotel_city import known_room
    # 只对照本局沙漏、事件、续订和关包时确实见过的总房数，不按难度表推测。
    known=known_room(j,goal.theme,goal.rank,done,whole_run=True) if done else None
    def verify(f):
        """标题、档位、失败前已完成房数及两项积分同页对应才返回原文。"""
        result=result_details(f,'住宿中止')
        if not result:
            return None
        (_,level,rooms),(a,b)=result
        if (level!='难度'+goal.rank
                or not re.fullmatch(r'[0-9]{1,2}/[1-9][0-9]?',rooms)
                or not all(re.fullmatch(r'0|[+](?:[0-9]{1,4}|[0-9],[0-9]{3})',s) for s in (a,b))
                or evidence['result']!='客房寻珍 '+' '.join(s.lstrip('+').replace(',','') for s in (b,a))):
            return None
        n,total=map(int,rooms.split('/'))
        if not done or n+1!=done or n>=total or known is not None and total!=known:
            return None
        return rooms,a,b
    got=verify(frame)
    if not got:
        # 字段尚未淡入时在原判定帧报告，下一帧允许插入已到达的大厅，绝不补按结算。
        from modules.hotel.hotel_pages import wait_missing
        return wait_missing(ctx,frame,'住宿中止页等级、已通过房间数或增量待核')
    if j.pending:
        j.record('失败转场',j.pending,'住宿中止')
    def leave(f):
        """只找原中止页的退出，出现确认框或底栏重排一律重新判断。"""
        from modules.management.tools import story_skip
        if not story_skip.clickable():
            return None
        if verify(f)==got:
            return exit_control(f,'住宿中止')
    report=f'{goal.name} 住宿中止 {got[0]} 会员{got[1]} 积分{got[2]}'
    click(ctx,'lost',leave,report+' · 退出回厅',detail=report)

def rematch_room(j):
    """只认本局最近一次已证实进战。协战数据不是换房，登记、移动或结算都不能冒充战斗。"""
    from modules.hotel.hotel_checkout import battle_room
    if (j.active and j.entry and j.prior and j.prior['n']>j.begin and not j.interposed
            and not j.deferred() and not j.relocation):
        return battle_room(j.prior)


def can_rematch(j,index):
    """每房只重试一场。未发可重定位，实际送达即占用，不从战败页连点。"""
    name='rematch_'+str(index)
    return bool(index and j.pending in (None,name) and not j.pending_send and not j.issued(name)
                and index==rematch_room(j))


def retry_failure(ctx,frame,index):
    """失败优先交公共纠错。额外的现场号与原房进战凭据绑定，不用终局 defeat 冒充单次战败。"""
    from modules.recovery import incidents
    j=ctx.journal
    token=(j.begin,index,j.prior['n'])
    if getattr(ctx,'hotel_retry_failure',None)!=token:
        incidents.signal(ctx,'wrong_view',frame=frame,round=j.rounds,title_found=True,
                         observed='战斗',target_valid=False,can_repeat=True)
        ctx.hotel_retry_failure=token
        ctx.note(f'第{index}房战斗失败 · 检查本房免费重新挑战')


def rematch(ctx,frame,index):
    """只允许当前失败页右侧的免费重新挑战。无需确认体力、领取、终止或重新登记。"""
    from modules.hotel.hotel_actions import click_displayed
    from modules.hotel.hotel_pages import wait_missing
    j=ctx.journal
    battle=j.prior
    def right(f):
        pair=failure_controls(f)
        if pair and j.prior is battle and can_rematch(j,index):
            return pair[1]
    if not right(frame):
        return wait_missing(ctx,frame,'核对原房战败标题、旅馆提示和免费重新挑战')
    retry_failure(ctx,frame,index)
    click_displayed(ctx,'rematch_'+str(index),right,f'第{index}房 · 重新挑战当前战斗',frame,
                    detail='原战斗 '+str(battle['n']))


def after_rematch(ctx,page,frame):
    """只认同一房重新出现的沙漏或进场任务。直接进战由战斗器动态确认，不从静态页推断。"""
    from modules.hotel.hotel_actions import confirm
    from modules.hotel.hotel_pages import previous_page,wait_missing
    from modules.hotel.hotel_room import location,remember_room
    from modules.hotel.hotel_routes import active_goal
    j=ctx.journal
    index=rematch_room(j)
    insist(index and j.pending=='rematch_'+str(index) and j.pending_send,'重新挑战与本房战斗不符')
    if page.kind=='失败':
        return previous_page(ctx,page,frame)
    if page.kind not in ('沙漏','进场') or page.room!=index:
        return wait_missing(ctx,frame,'重新挑战已发，等原房沙漏、进场或动态战斗')
    at=location(frame)
    goal=active_goal(j)
    if not at or at[:3]!=(goal.theme,goal.rank,index):
        return wait_missing(ctx,frame,'重新挑战后原房任务尚未读全')
    confirm(ctx,j.pending,f'重新挑战 · 第{index}房 · {page.kind}')
    remember_room(at)
    ctx.hotel_encounter=None
    ctx.hotel_life=ctx.hotel_glass_ready=None


def record_failure(ctx,frame,title):
    """失败决定成立的原帧立即交公共诊断。只保留当局错误，不把后来大厅的图当战败现场。"""
    from modules.recovery import restart
    j=ctx.journal
    index=rematch_room(j)
    if title=='战斗失败' and can_rematch(j,index):
        retry_failure(ctx,frame,index)
        return
    try:
        restart.fail(ctx,'wrong_view',frame=frame,attempt=1,round=j.rounds,
                     title_found=True,pending=bool(j.pending),observed='战斗',target_valid=False)
    except restart.PlayError as failure:
        # 公共重开要求先退出且所有原单已结清。原异常只供本次本局回厅后交还。
        ctx.hotel_failure=(j.begin,failure.with_traceback(None))
    j.record('观察','defeat',title)


def finish(ctx):
    """只有本局进战证据及两次一致的失败页才登记失败。正常返回或点一次唯一大厅按钮后，核对真实后继。"""
    from modules.hotel.hotel_checkout import battle_history,returned,back_lobby
    j=ctx.journal
    history=battle_history(ctx)
    if j.pending in ('fall_open','fall_points') and j.prior['step']=='defeat':
        state=returned(ctx.diagnostic_frame())
        if not state:
            from modules.hotel.hotel_pages import previous_page
            return previous_page(ctx,ctx.hotel_dispatch,ctx.hotel_last_frame)
        insist(j.pending=='fall_points','左侧失败结算尚未核清')
        j.record('失败转场',j.pending,'已返回')
        j.record('观察','lost',state)
        if state=='希尔伯特旅馆大厅':
            back_lobby(ctx)
            return '结束'
        return
    insist(not ctx.claim_attempted and j.pending in (None,'lost')
           and not any(r['step'] in ('checkout','settle') for r in history),
           '原局已在退房或有未核步骤，禁止改判失败')
    if j.pending=='lost':
        state=returned(ctx.diagnostic_frame())
        if not state:
            from modules.hotel.hotel_pages import previous_page
            return previous_page(ctx,ctx.hotel_dispatch,ctx.hotel_last_frame)
        confirm(ctx,'lost',state)
        if state=='希尔伯特旅馆大厅':
            back_lobby(ctx)
            return '结束'
        return
    index=rematch_room(j)
    if not j.pending and can_rematch(j,index) and ctx.hotel_dispatch.kind=='失败':
        # 分派已确认失败标题，第一张完整页即可定位，临按复核另取当前帧。
        if ctx.hotel_dispatch.anchor in ('战斗失败','失败标题冲突'):
            return rematch(ctx,ctx.hotel_last_frame,index)
    if not j.pending and j.prior['step']!='defeat':
        # 分派原帧和下一帧须一致。失败成立时由公共 restart 记录最终判定帧。
        first=explicit(ctx.hotel_last_frame) if getattr(ctx,'hotel_dispatch_epoch',None)==ctx.focus_epoch else None
        seen=stable(ctx,explicit,seconds=4,first=first,identity=lambda row:(row[0],row[1] is not None))
        insist(seen,'必须看到同一旅馆的失败结果')
        if seen[0]=='战斗失败' and can_rematch(j,index):
            return rematch(ctx,ctx.hotel_last_frame,index)
        record_failure(ctx,ctx.hotel_last_frame,seen[0])
        ctx.note('旅馆失败 · 核实能否直接回厅，未选择重试')
    if not j.pending:
        label=j.prior['result']
        def operation(frame):
            fixed=failed_room(frame)
            if fixed:
                # 接回的旧局从未获得终止权限。新局若已打开过寻珍，也不能在淡出时再按一次。
                if j.continuing or j.issued('fall_open'):
                    return None
                return ('fall_open',fixed[1]) if fixed[0]==label else None
            result=explicit(frame,direct=True)
            if result and result[0]==label and result[1]:
                # 第二类只认完整的返回大厅文字，不能借用上一类终止并结算的落点。
                return 'lost',result[1]
        def destination(frame):
            return operation(frame) or returned(frame)
        state=stable(ctx,destination,seconds=7,identity=lambda v:v[0] if isinstance(v,tuple) else v)
        insist(state,'失败页需要确认返回入口，未点未知按钮')
        if isinstance(state,tuple):
            step,_=state
            def back(frame):
                now=operation(frame)
                return now[1] if now and now[0]==step else None
            caption='战败 · 查看失败结算，未确认奖励' if step=='fall_open' else '战败 · 返回原大厅'
            click(ctx,step,back,caption,detail=label)
            if step=='fall_open':
                return
        else:
            j.record('观察','lost',state)
    if j.pending=='lost':
        state=stable(ctx,returned,seconds=5)
        insist(state,'已发返回旅馆，等待大厅或可登记详情')
        confirm(ctx,'lost',state)
    insist(not j.active and j.prior['step']=='lost','原局失败状态待核')
    back_lobby(ctx)
    # back_lobby 已确认回厅并读取本周进度，外层只校验回执，不再重走一次大厅分派。
    return '结束'


# 在同一层级详情实见“终止并结算 / 续订客房”。此入口不使用战败页的同名左键。
_RETIRE_OPEN='retire_open'
_RETIRE_CONFIRM='retire_confirm'
_RETIRE_POINTS='retire_points'
_RETIRE_EXIT='retire_exit'


def _old_room_button(frame,goal):
    """同帧复用原层级、难度和双键次序。只有右侧确为同档续订时才定位左侧终止。"""
    from modules.hotel.hotel_city import keep_button
    if keep_button(frame,goal.theme,goal.rank):
        return layout.measured(page_label(frame,'终止并结算',(1407,959,1618,1016)))


def _retire_prompt(frame):
    """只按现场终止语义和取消按钮配对，不根据猜测的确认键位置或普通弹窗标题操作。"""
    import re
    from modules.management.tools import story_skip
    if not story_skip.clickable():
        return None
    # 使用公共中屏弹窗范围，正反控件从同一行的完整字框取得。按钮与说明分开核验。
    area=(420,210,1490,900)
    page=layout.expanded(frame,(area,)).safe()
    if page.has('消耗','花费','扣除','支付','使用道具','购买','兑换','充值','补充','领取','奖励','获得',
                '精力','体力','激励','货币','价格','招待券','复活','重试','更换账号','网络异常','验证'):
        return None
    words=[w for w in page.labels if w.bounds and w.sample is None and readable(w.confidence)
           and position.inside(w.x,w.y,area)]
    negatives=[w for w in words if w.text in ('取消','否')]
    if len(negatives)!=1:
        return None
    cancel=negatives[0]
    same_line=[w for w in words if w is not cancel
               and min(w.bounds[3],cancel.bounds[3])>max(w.bounds[1],cancel.bounds[1])
               and (w.bounds[0]>cancel.bounds[2] or w.bounds[2]<cancel.bounds[0])]
    if len(same_line)!=1 or same_line[0].text not in (
            '确认','确定','是','终止','放弃','确认终止','确定终止','确认放弃','确定放弃','终止并结算'):
        return None
    positive=same_line[0]
    top=min(positive.bounds[1],cancel.bounds[1])
    body=''.join(layout.word(w.text) for w in sorted(words,key=lambda w:(w.y,w.x)) if w.bounds[3]<top)
    # “终止后无法恢复”是说明，单独出现的“确认”或后台透出的“终止并结算”均不是本次终止询问。
    if not re.search(r'(?:是否|确定|确认|真的)(?:要|现在|立即|选择|主动|确定|确认|希望|准备|想要)*'
                     r'(?:终止|中止|放弃|结束)(?:并结算)?'
                     r'(?:当前|本次|本局|这次|该次|本轮|此次)的?(?:希尔伯特旅馆|旅馆|客房|住宿|入住|挑战|探索|进度)',body):
        return None
    if re.search(r'(?:取消|不要|不再|无法|不能|不可|不)(?:终止|中止|放弃|结束)',body):
        return None
    return layout.measured(positive)


def _retire_after(frame,goal,previous):
    """一次只接受本步真实后继。其他动作按前和等待时均重新取图，不用旧页按钮继续。"""
    from modules.hotel.hotel_lobby import theme_mark
    from modules.hotel.hotel_tier import details
    from modules.management.tools import story_skip
    if not story_skip.clickable():
        return None
    if points_header(frame):
        # 只认旅馆“当前进度可获得以上奖励，是否结算”及两枚实测印记。金额随本局变化。
        if previous not in (_RETIRE_OPEN,_RETIRE_CONFIRM):
            return None
        cost=layout.expanded(frame,[(535,321,1391,810)]).safe()
        if cost.has('扣除','扣减','花费','付费','补充','消耗','领取','兑换','招待券','行程','体力','精力'):
            return None
        values=points(frame)
        if values:
            control=layout.button(frame,'确认',(1081,740,1178,788))
            if control:
                return _RETIRE_POINTS,control,values
        return None
    if page_label(frame,'住宿中止',RESULT_BOXES[0]):
        if previous==_RETIRE_EXIT:
            return None
        head=result_header(frame)
        control=exit_control(frame,'住宿中止')
        if head and head[0]=='住宿中止' and control:
            return _RETIRE_EXIT,control,head[2]
        return None
    if previous==_RETIRE_OPEN:
        positive=_retire_prompt(frame)
        if positive:
            return _RETIRE_CONFIRM,positive,positive.text
    if (not vision.clear(frame) or failure_heading(frame) or page_label(frame,'退房离店',RESULT_BOXES[0])
            or page_label(frame,('已获得','获得奖励','已领取'),(733,144,1187,315))):
        return None
    # 旧档按钮可能晚一帧消失，实见可重新配置的同主题详情或实际大厅才算退出。
    if page_label(frame,'终止并结算',(1407,959,1618,1016)) or page_label(frame,'续订客房',(1632,958,1844,1018)):
        return None
    if theme_mark(frame):
        return '大厅',None,None
    info=details(frame)
    if info and info[4]==goal.theme and info[3] in ('配置阵容','登记入住','自选奖励'):
        return '可登记',None,info[0]


def retire_guest(ctx,goal):
    """结束已确认无法接手的同号旧档并回大厅。成功返回 True。未核后继只留原单，禁止重复终止。"""
    from modules.hotel import hotel_lobby,hotel_push
    from modules.hotel.hotel_actions import send_located
    from modules.recovery import incidents,restart
    j=ctx.journal
    labels={_RETIRE_CONFIRM:'旧档终止确认页',_RETIRE_POINTS:'旧档免费结算页',_RETIRE_EXIT:'旧档住宿中止'}
    captions={_RETIRE_OPEN:'核准旧档 · 终止并结算',_RETIRE_CONFIRM:'确认结束旧档',
              _RETIRE_POINTS:'核准旅馆本局免费结算',_RETIRE_EXIT:'住宿中止 · 退出回厅'}

    def leave(check):
        def locate(frame):
            return _old_room_button(frame,goal)
        point=stable(ctx,locate,seconds=5,frames=1)
        insist(point,'原档主题、难度与终止续订双键未对应，未操作')
        # 先留无法接手的原档画面，不能等按过终止后再拍替代图。
        incidents.signal(ctx,'wrong_view',frame=ctx.hotel_last_frame,target_valid=False,round=j.rounds)
        key=_RETIRE_OPEN
        sent=set()
        for _ in range(len(captions)):
            check()
            insist(key not in sent,'原终止动作已发，不重复操作')
            def guarded(frame):
                if (ctx.hotel_retire_goal==goal and ctx.journal is j and ctx.hotel_window_ok()
                        and not j.pending_send and j.pending in (None,key) and not j.broken
                        and not j.interposed and not j.deferred() and not j.relocation):
                    return locate(frame)
            send_located(ctx,key,guarded,captions[key],goal.label,point,ctx.focus_epoch)
            sent.add(key)
            origin=j.origin(key,current=False)
            insist(origin and origin['result']==goal.label and origin['n']>j.loaded,
                   '旧档原操作的目标与送达号未对应，保留原单')
            def successor(frame):
                return _retire_after(frame,goal,key)
            # 关键信息包括实际按钮文案、免费结算两列及结果房数。不同后继不得拼接。
            after=stable(ctx,successor,seconds=9,frames=2,transition=True,identity=lambda r:(r[0],r[2]))
            insist(after,'终止旧档已发，等候明确的同档后继，不补按')
            dest,point,identity=after
            if dest in ('大厅','可登记'):
                confirm(ctx,key,'旧档已终止 · '+goal.label+' · '+dest)
                check(ended=True)
                if dest=='大厅':
                    hotel_lobby.progress(ctx,arrived=True,frame=ctx.hotel_last_frame)
                else:
                    hotel_push.return_lobby(ctx,goal.theme)
                return True
            insist(dest in labels and dest not in sent,'原终止页未切换，不能重复确认')
            previous=key
            confirm(ctx,key,labels[dest]+' · '+goal.label)
            key=dest
            def locate(frame):
                now=_retire_after(frame,goal,previous)
                if now and now[0]==key and now[2]==identity:
                    return now[1]
        insist(False,'旧档结束步骤未核清，不追加操作')
    try:
        return restart.retire_hotel(ctx,goal,leave)
    finally:
        # 包括公共绑定之前被拦下的旧请求，不把本次许可带给下一次分派。
        ctx.hotel_retire_goal=None
