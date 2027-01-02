"""独立旅馆的动作登记、同号验证与回读记录。与日常领取、组队、月卡和任何收费入口隔离。"""
import json
import time
from contextlib import contextmanager
from dataclasses import dataclass
from collections.abc import Callable
from modules.control import desktop
from modules.control.evidence import DefensePriority
from modules.control.vision import vision
from modules.recovery import clicks,incidents,retrying
from modules.hotel.hotel_session import insist,report
from modules.hotel.hotel_layout import Control
from modules.hotel.hotel_routes import THEMES,LEVELS
from modules.hotel.progress import RecordFile
# 仅在原城、旅馆大厅和已核到原档的层级之间导航。排除登记、终止、收费、奖励和房内输入。
DURING_LOOKUP=frozenset(('city_item','city_tab','city_card','city_f','weekly_back',
                         'city_lookup','city_rejoin'))
# 手动核实因中断未结的补位。只去原档看阵容，连补选和登记都不开放。
JOIN_LOOKUP=frozenset(('city_item','city_tab','city_card','city_f','weekly_back','browse_open','tier','team'))

# 只可收束离开后自然失效的界面导航。登记、续订、交易、选择、移动和终局不得按菜单推断结果。
MENU_ONLY=frozenset(('city_item','city_tab','city_card','city_f','weekly_open','weekly_back','city_lookup','browse_open',
                     'browse_back','browse_tier','browse_lock','theme','tier','wish_open','team','partners','team_exit','team_close','back_lobby','lobby_exit'))
# 普通导航已发后，先给界面原有的响应时间。过场和实际后继不受该时间限制。
NAV_RESPONSE=1.6

def retryable_navigation(name):
    """业务、临按和输入看护共用相同的可逆步骤分类。"""
    from modules.control.screen_guard import hotel_reversible
    return hotel_reversible(name)

@dataclass(frozen=True)
class Action:
    """不可变动作由代码内的检查函数和当前页语义决定。参数包括名称、限位函数与固定落点。"""
    name:str
    check:Callable
    point:tuple|None
    code:int=desktop.wc.VK_LBUTTON
    kind:str='旅馆导航'
    caption:str|None=None
    recheck_of:int|None=None  # 补按绑定原发出号，与新请求、事件选项和战后续订分开。

    @classmethod
    def located(cls,name,check,target):
        """原点交给公共看护，另绑实测文字。无字形证据的按钮、滚轮与手势不扩大范围。"""
        if isinstance(target,Control):
            return cls(name,check,target.point,caption=target.text)
        return cls(name,check,target)

    @property
    def static_panel(self):
        """非计时页面公用静态观察预算。帧失效、实际提交和临按检查仍由控制器独立处理。"""
        if self.kind!='旅馆导航':
            return False
        if self.name=='city_f':
            return True
        # 货架、预览滚动和局内临时券面板均为静态页。提交时的独立新图仍有原有短时限。
        if self.code==-1:
            return self.point is not None and self.name.startswith(('shelf_','view_'))
        return bool(self.point is not None and self.code==desktop.wc.VK_LBUTTON
                    and self.name!='start' and not self.name.startswith('fight_'))

    @property
    def phase(self):
        """根据动作名返回看护独立阶段，不进入共用菜单及收费分支。"""
        return 'hotel_'+self.name

def direct_rematch(j,index):
    """重试后已自动进战时，旧沙漏和旧场 F 都不再是本次启动凭据。"""
    retry=j.receipt('rematch_'+str(index))
    if not retry:
        return False
    if retry['result']==f'第{index}房 · 已进入战斗':
        return True
    row=j.prior
    return bool(row and row['state']=='观察' and row['step']=='battle_resume_'+str(index)
                and row['result']=='同房恢复 '+str(retry['n']))


def current_fights(j,index):
    """同房重试确实回到开战任务，才以新场重新计数。旧送达记录从不抹除。"""
    records=j.issued('fight_'+str(index))
    resumed=j.receipt('rematch_'+str(index))
    if resumed and resumed['result'] in (f'重新挑战 · 第{index}房 · 沙漏',f'重新挑战 · 第{index}房 · 进场'):
        return tuple(r for r in records if r['n']>resumed['n'])
    return records


def fight_available(j,index):
    """新沙漏只开一次。实际重试或保存后回原房，另核本场的开战入口。"""
    key='fight_'+str(index)
    if direct_rematch(j,index):
        return False
    records=current_fights(j,index)
    if not records:
        return True
    if len(records)!=1:
        return False
    fight=j.receipt(key)
    pause=j.receipt('result_pause_'+str(index))
    saved=j.receipt('preserve_'+str(index))
    again=j.receipt('city_rejoin')
    return bool(fight and pause and saved and again and fight['result']==f'第{index}房 · 已进入战斗'
                and records[0]['n']<fight['n']<pause['n']<saved['n']<again['n']
                and f' 第{index}/' in again['result'] and again['result'].endswith(('房 · 沙漏','房 · 进场')))


def validate(ctx,frame):
    """按下及定位前核实新帧、凭据、目标和运行模式，返回同一不可变动作。"""
    a=ctx.hotel_action
    ctx.check()
    if (a is not None and ctx.hotel_action_epoch!=ctx.focus_epoch and ctx.hotel_window_ok()
            and ctx.same_read_scope(ctx.hotel_action_game,ctx.hotel_action_epoch)):
        from modules.control import screen_guard
        if a.kind=='实战':
            raise screen_guard.CombatChanged('同窗平移，重新读取战斗')
        if a.name=='door_view':
            raise screen_guard.SeekChanged('同窗平移，重新定位门牌')
        raise screen_guard.NavChanged('同窗平移，撤销本次未发意图')
    insist(isinstance(a,Action) and ctx.phase==a.phase and frame.shape==(1080,1920,3)
           and ctx.task_id=='hotel' and ctx.hotel_window_ok() and ctx.hotel_action_epoch==ctx.focus_epoch,
           '动作、账号或原窗口已变化')
    insist(ctx.hotel_mode in ('单局','自动推关') and ctx.hotel_permit==ctx.hotel_mode,
           '没有本次旅馆任务许可')
    if a.name.startswith('retire_'):
        goal=getattr(ctx,'hotel_retire_goal',None)
        insist(goal is not None and getattr(ctx,'hotel_retire_used',False) and getattr(ctx,'_round_owner',None)
               and not ctx.journal.broken and not ctx.journal.deferred() and not ctx.journal.interposed,
               '原局终止与本次许可不一致')
    if a.name in ('weekly_open','weekly_take','weekly_received','weekly_close'):
        insist(ctx.hotel_weekly_claim and not ctx.journal.active and not ctx.journal.deferred(),
               '未勾选每周奖励或仍有局内任务')
    insist(not ctx.paid and not ctx.claim_attempted and not ctx._combat and not any(
        vars(ctx).get(k) for k in ('_payment','_monthly','_brewing','story_allowed','auto_monthly')),
        '禁止混用旅馆与正式任务')
    # 确认同号首房以前，原登记仍待查。看护和账本共用同一份允许的导航步骤。
    j=getattr(ctx,'journal',None)
    insist(j is not None and not j.broken,'旅馆动作缺少有效步骤记录')
    if a.name.endswith('_住宿激励') and a.name.startswith(('walk_','back_','side_')):
        # 中途与末房找激励的移动只接受原定方向，交互与领取另行绑定。
        from modules.hotel.hotel_reward_route import selected
        key={'walk':'forward','back':'backward','side':'right'}[a.name.split('_',1)[0]]
        insist(selected(ctx) and j.active and a.point is None and a.code==desktop.KEYS[key]
               and not j.issued('checkout'),'只允许本次指定单局按原方向靠近或退开礼盒')
    if a.name.startswith('rematch_'):
        from modules.hotel.hotel_defeat import can_rematch,rematch_room
        index=rematch_room(j)
        page=getattr(ctx,'hotel_dispatch',None)
        insist(page and page.kind=='失败' and ctx.hotel_dispatch_epoch==ctx.focus_epoch
               and a.caption=='重新挑战' and a.point is not None and a.code==desktop.wc.VK_LBUTTON
               and a.name=='rematch_'+str(index) and can_rematch(j,index),
               '仅在本房已战败且重试尚未送达时允许右侧免费重新挑战')
    if a.name.startswith('offer_refresh_'):
        # 刷新仅属于正在进行的三选一，不能借用未预选页面的确认，也不受普通补点控制。
        page=getattr(ctx,'hotel_dispatch',None)
        insist(j.active and page and page.kind in ('礼宾卡','催化剂','纪念品') and j.prior
               and a.name==f"offer_refresh_{page.kind}_{j.prior['n']}" and a.caption=='刷新'
               and ctx.hotel_dispatch_epoch==ctx.focus_epoch and not j.issued(a.name) and not j.pending_send
               and j.pending in (None,a.name) and not j.interposed and not j.deferred(),
               '当前选卡与刷新来源有变，不重复发送')
    if a.name.startswith('buy_'):
        # 单独查看商品、预览报价或手动入口均无独立购买许可。只有整局分派中的原补给房
        # 可继续本局招待券交易。已点商品与右栏同名即定位购买按钮。
        from modules.hotel.hotel_trip import supply_room
        _,room,old,price,title=a.name.split('_',4)
        insist(j.active and ctx.hotel_mode in ('单局','自动推关')
               and getattr(ctx,'hotel_dispatch',None) and ctx.hotel_dispatch_epoch==ctx.focus_epoch
               and room.isdecimal() and supply_room(j,int(room)) and j.receipt('shop_open_'+room)
               and not j.in_room(int(room),'shopdone') and not j.issued(a.name)
               and not j.pending_send and j.pending in (None,a.name) and a.caption=='购买'
               and title and price.isdecimal() and old.isdecimal() and 0<int(price)<=int(old),
               '未核实本局同房招待券订单，查看与独立操作不授权购买')
    if a.name=='start':
        # 准备后 active 已置真，只能接受当前第一次提交，不能借旧记录再登记。
        preparing=(j.active and j.pending=='start' and not j.pending_send and j.entry is j.last
                   and j.last and j.last['state']=='准备' and j.begin>j.loaded)
        insist(not j.continuing and not j.deferred() and not j.interposed and
               (preparing or not j.active and not j.pending),'原局或原登记未核清，不重复入住')
    if a.recheck_of is not None:
        # 首按在「准备」之后送达。原页纠错只引用旧发出号，由公共看护在按下前复核同一动作。
        from modules.hotel.hotel_recheck import allowed_key
        key=allowed_key(a.name,j.origin(a.name,current=False))
        ticket=j.relocation
        insist(key and a.kind=='旅馆导航' and a.point is None and a.code==desktop.KEYS[key]
               and j.pending_send and j.pending_send['n']==a.recheck_of and not j.interposed
               and ticket and ticket is j.history[-1] and ticket['n']>j.loaded
               and ticket['step']==a.name and ticket['result']==str(a.recheck_of),
               '原操作与本次纠错不符，保留原请求')
    elif a.name.startswith('fight_'):
        repeat=bool(a.point is None and a.code==desktop.KEYS['interact'] and a.name[6:].isdecimal()
                    and fight_available(j,int(a.name[6:])))
        insist(j.active and not j.pending_send and (not j.issued(a.name) or repeat)
               and j.pending in (None,a.name),'开战已发或单据不符，保留本房原动作')
        if j.pending:
            source='沙漏 F · ' if a.point is None and a.code==desktop.KEYS['interact'] else (
                '事件选项 · ' if a.point is not None and a.code==desktop.wc.VK_LBUTTON else None)
            insist(source and j.last and j.last['state']=='准备' and j.last['step']==a.name
                   and j.last['result'].startswith(source),'开战意图与本房交互方式不符')
    if j is not None and j.deferred():
        allowed=JOIN_LOOKUP if j.deferred_join else DURING_LOOKUP
        if j.deferred_settle:
            insist(j.continuing and j.closing_round(),'原档退房续查凭据失效')
            allowed=DURING_LOOKUP-{'city_rejoin'}
        if j.observing_rejoin:
            insist(j.continuing and j.rejoin_for_pick(),'原档续订的观察凭据失效')
            allowed=DURING_LOOKUP-{'city_rejoin'}
        insist(a.kind=='旅馆导航' and a.name in allowed,'原单只允许核实同档，不操作其他入口')
        if j.deferred_join:
            from modules.hotel.hotel_party import join_goal
            insist(j.continuing and not j.active and join_goal(j)==ctx.hotel_goal,
                   '本次未授权核实原档阵容')
    try:
        result=a.check(frame)
    except DefensePriority:
        # 临按新帧已改招，交输入看护和公共纠错识别送达状态。
        raise
    except Exception as error:
        # 看护的临按新图和上一次观察图不是同一张。在让出目标、松手或清理之前保留原判定。
        report(ctx,error,frame=frame)
        raise
    if a.kind=='实战' and not result:
        from modules.control import screen_guard
        raise screen_guard.CombatChanged('当前战斗画面已变化')
    if (a.name=='door_view' or a.name.startswith('course_')) and not result:
        from modules.control import screen_guard
        raise screen_guard.SeekChanged('转镜提示已变化，作废本段剩余偏移')
    if a.kind=='旅馆导航' and a.point is None and result is not True:
        if a.name.startswith('sprint_') and ctx._watch.held.active:
            # W 已发、Shift 未发。保留这一帧供公共看护松键后上报，不用后续巡路帧代替。
            ctx._watch.note_block('motion',frame,sent_count=0,target_valid=False)
        from modules.control import screen_guard
        raise screen_guard.NavChanged('交互标志或对准关系变化，当前动作撤销')
    if a.point is None:
        insist(result is True,'本帧不再支持原动作')
    elif a.caption is not None:
        # 读不到控件与光标实测越界是两件事。仅第二种情况才记录坐标关系，不打印账号或原文。
        from modules.control import screen_guard
        if not isinstance(result,Control):
            raise screen_guard.NavChanged('临按未核全原控件或所属页面，重新读当前帧')
        if a.code!=desktop.wc.VK_LBUTTON or result.text!=a.caption:
            raise screen_guard.NavChanged('当前控件内容与原动作不同，重新定位')
        if not result.covers(a.point):
            raise screen_guard.NavChanged(f'原落点 {a.point} 不在当前实测按钮 {result.bounds} 内，重新定位')
    elif result!=a.point:
        from modules.control import screen_guard
        raise screen_guard.NavChanged('原目标未读清，撤销本次点击' if result is None else '实测目标已变化，撤销本次点击')
    return a

class Journal:
    """保留所有分段的同一本账，局号只增不清。上一局未结算时禁止第二次登记。"""
    def __init__(self,ctx,*,preview=False):
        """只使用本次核实账号的旅馆记录。查看入口全程只在内存中记导航。"""
        self.storage=None if preview else RecordFile(ctx)
        self.pending=None
        # 首房载入退出时把已发登记留在独立位置。外层只许原城至续订，禁止发起任何新登记。
        self.deferred_start=None
        # 只允许把已核实收的“关通知”挂起；原购买仍按原号、原房计入，不会因重新启动丢失或重复。
        self.deferred_close=None
        self.deferred_pick=None
        self.deferred_settle=None
        self.deferred_join=None
        self.observing_rejoin=None
        self.interposed=None
        self.relocation=None
        # 仅保存本次购买实发序号。出现完整原件通知才填，通用空白提示本身不能成为实收凭据。
        self._received_send=None
        self.rounds=0
        self.active=False
        self.seq=0
        self.last=None
        self.history=[]
        # 这些索引随同一追加流推进。准备登记临时占局，明确未发时撤回，保留之前的真实边界。
        # 每条发出行都能追到同名准备。未发、提示、协战和货架不会覆盖已经提交的来源。
        self._origins={}
        self._receipts={}
        # 发出和确认分别建索引，按登记边界重置。索引只引用原行，不修改或补写历史凭据。
        # 旁列后来才读清时只用原预选发出号补齐。不会替换正文凭据、亮边或原操作。
        self._choice_groups={}
        self._issued={}
        self._by_room={}
        # 只索引真实过门和本次开店的货架。补给各阶段共用同一条来路，不在巡路热循环倒扫整局。
        self._arrivals={}
        # 只计本局已实见原房的免费开店尝试。既不冒充入店，也不改写交易和已发凭据。
        self._shop_ground={}
        # 仅本次会话使用，实发过门、重置、续订和离店立即作废。没有坐标、画面或操作权限。
        self.room_binding=None
        self._shelves={}
        self.before_prior=None
        self.entry=None
        self._previous_entry=None
        self.prior=None
        self.confirmed=None
        self.pending_send=None
        self.broken=False
        if self.storage is not None:
            for row in self.storage.read():
                self.apply(row)
        self.loaded=self.seq
    @property
    def begin(self):
        """本局登记准备行的序号，恰为后续记录在列表里的起始下标。未登记时不能拿全历史当本局。"""
        insist(self.entry is not None,'尚无本局登记边界')
        return self.entry['n']

    def origin(self,step,*,current=True):
        """取最近一次已交付操作的准备凭据。默认限本局，登记前阵容可显式查当前待核原单。"""
        row=self._origins.get(step)
        if not current:
            return row if self.pending==step and self.pending_send and row and row['n']+1==self.pending_send['n'] else None
        return row if self.active and row and row['n']>=self.begin else None

    def receipt(self,step):
        """返回仍在进行的这一局里某一步的最新确认。只用于精确步骤名，不代替逐笔金额或次数核对。"""
        row=self._receipts.get(step)
        return row if self.active and row and row['n']>=self.begin else None

    def issued(self,step):
        """返回本局指定步骤所有实际已发的准备行。只读使用，未发、提示和上局同名动作均不算。"""
        return self._issued.get(step,()) if self.active else ()

    def in_room(self,index,prefix):
        """按“业务_房号_详情”查询同一局的全部确认，原行顺序保留，数字房号不做前缀匹配。"""
        return self._by_room.get((prefix,str(index)),()) if self.active else ()

    def arrival(self,index):
        """返回本局进入该房间的最后一笔真实过门记录。延迟看到新房时仍指向原移动。"""
        return self._arrivals.get(index) if self.active else None

    def shelf(self,step,opening):
        """只取该步在本次开店回执之后记录的最新清单，进店前或同房上次清单均作废。"""
        row=self._shelves.get(step)
        return row if self.active and row and row['n']>opening['n']>=self.begin else None

    def shop_ground(self,index):
        """开店按键后仍见地面的累计次数。已打开柜台时清零，换局不继承。"""
        return self._shop_ground.get(index,0) if self.active else 0

    def shop_finished(self,index):
        """采购完成或同房两次开店均未生效，后者只跳过本房可选采购，不提供任何成交凭据。"""
        return bool(self.in_room(index,'shopdone') or self.shop_ground(index)>=2)

    def shop_navigation(self,index):
        """只接受同房、已发的免费开店动作。选品、购买、收货和离店绝不转为这个分支。"""
        from modules.hotel.hotel_trip import supply_room
        from modules.hotel.hotel_counter import unsettled
        name='shop_open_'+str(index)
        send=self.pending_send
        return bool(self.active and self.pending==name and send and send is self.last
                    and self.origin(name,current=False) and self.origin(name)
                    and not self.deferred() and not self.interposed and not self.shop_finished(index)
                    and supply_room(self,index) and not unsettled(self,index))

    def late_shop(self):
        """只找紧邻“原页”的开店送达号。走动、换房、下一次准备及其他动作都会撤销这一关联。"""
        last=self.last
        if (not self.active or self.pending or self.interposed or self.deferred() or not last
                or last is not self.history[-1] or last['state']!='原页' or not last['step'].startswith('shop_open_')):
            return None
        source=self.origin(last['step'])
        if source and source['n']<self.seq-1:
            sent=self.history[source['n']]
            if (sent['state']=='发出' and sent['step']==last['step'] and last['result']==str(sent['n'])):
                return sent
        return None

    def before_entry(self,steps):
        """倒查登记前的最近有效准备结果，碰到上局边界即返回空，不复制历局记录。"""
        for pos in range(self.begin-2,-1,-1):
            row=self.history[pos]
            if row['state'] in ('观察','确认'):
                if row['step'] in ('start','settle','lost'):
                    break
                if row['step'] in steps:
                    return row
        return None

    def start_sent(self):
        """只认本局有提交凭据的登记。中间提示不改变归属，准备态不能冒充已按下。"""
        return bool(self.active and self.pending=='start' and self.pending_send and
                    self.pending_send['step']=='start' and self.entry and self.entry['step']=='start')

    def received_close(self):
        """返回一笔已实收且只差核对扣券的原通知信息；不接只有购买意图或未见实收的交易。"""
        key=self.pending or ''
        if not (self.active and self.pending_send and self.pending_send['step']==key and key.startswith(('till_','buy_'))):
            return None
        fields=key.split('_',4)
        if len(fields)!=5 or not all(s.isdecimal() for s in fields[1:4]):
            return None
        _,room,old,charge,title=fields
        buy=key.replace('till_','buy_',1)
        order=self.receipt(buy)
        opened=self.receipt('shop_open_'+room)
        if (not opened or not title or self.in_room(int(room),'shopdone') or not 0<int(charge)<=int(old)
                or len(self.issued(key))!=1 or len(self.issued(buy))!=1 or self.receipt(key)
                or opened['n']>=self.origin(buy)['n']):
            return None
        if key==buy:
            # 立即关窗版本保留原买入待核。通知必须来自该笔实发，不能只靠关过空白或余额估计。
            if self._received_send!=self.pending_send['n']:
                return None
        elif (not order or not self.origin(buy)['n']<order['n']<self.origin(key)['n']
              or order['result']!=f'已实收 {title} · 等待金额回读'):
            return None
        return int(room),int(old)-int(charge),title

    def deferred(self):
        """续查外层记录不能被本次城市导航替换，也不能跨局使用。"""
        return self.deferred_start or self.deferred_close or self.deferred_pick or self.deferred_join or self.deferred_settle

    def closing_round(self):
        """仅追溯已有计分、唯一退出送达但未见后继的同一局。不能把看见主菜单当作成功。"""
        if not self.active or self.interposed or not self.entry or not self.receipt('start'):
            return None
        sent=self.deferred_settle or self.pending_send
        paid=self.receipt('checkout')
        origin=self.origin('settle')
        if not (sent and sent['step']=='settle' and origin and origin['n']+1==sent['n']
                and paid and self.begin<paid['n']<origin['n'] and not self.receipt('settle')
                and len(self.issued('checkout'))==len(self.issued('settle'))==1):
            return None
        from modules.hotel.hotel_routes import active_goal
        goal=active_goal(self)
        head='难度 '+goal.rank+' '
        numbers=paid['result'].removeprefix(head).split(' 结算 ',1)
        if not paid['result'].startswith(head) or len(numbers)!=2 or not numbers[1]:
            return None
        room,sep,total=numbers[0].partition('/')
        checkout=self.origin('checkout')
        if (not sep or not room.isdecimal() or room!=total or int(room)<1 or not checkout or
                checkout['result']!=goal.name+' '+numbers[0]):
            return None
        return sent

    def choice_detail(self,source):
        """同一原预选的完整名称优先。没有补证时使用不可变的原始记录。"""
        return self._choice_groups.get(source['n']+1,source['result'])

    def selected_source(self):
        """识别本局已发的真实预选。三项名称、适用效果及是否能续查由卡页分别核实。"""
        key=self.pending or ''
        if not self.active or not self.pending_send or not key.startswith(('pick_','bless_','relic_')) or key.startswith('relic_accept_'):
            return None
        source=self.origin(key)
        if source and source['n']+1==self.pending_send['n'] and source['result']:
            return source

    def checked_selection(self):
        """预选已实读亮边但正式提交尚未发出。仅原预选或本次刚核回的同一列可继续提交。"""
        if not self.active or self.pending or self.interposed or self.deferred() or not self.prior:
            return None
        receipt=self.prior
        if receipt['step']=='city_rejoin':
            prefix='续订已见原三列与唯一选中 · '
            value=receipt['result'].removeprefix(prefix)
            if not receipt['result'].startswith(prefix) or not value.isdecimal():
                return None
            n=int(value)
            if not self.begin<n<receipt['n']:
                return None
            sent=self.history[n-1]
            receipt=self.receipt(sent['step'])
            if sent['state']!='发出' or not receipt or not n<receipt['n']<self.prior['n']:
                return None
        key=receipt['step']
        if (not key.startswith(('pick_','bless_','relic_')) or key.startswith('relic_accept_')
                or receipt['state']!='确认' or not receipt['result'].startswith(('已选中','确认选中纪念品'))):
            return None
        source=self.origin(key)
        if source and source['result'] and source['n']+1<receipt['n']:
            sent=self.history[source['n']]
            if sent['step']==key and sent['state']=='发出':
                return receipt

    def selected_send(self):
        """无论亮边是否已经确认，只引用预选本身的发出号。绝不重发预选。"""
        if self.selected_source():
            return self.pending_send
        checked=self.checked_selection()
        if checked:
            return self.history[self.origin(checked['step'])['n']]

    def rejoin_for_pick(self):
        """找回已经送达、后继被打断的一笔续订。不是新续订许可。"""
        sent=self.observing_rejoin or self.pending_send
        pick=self.deferred_pick
        if (not self.active or not pick or self.interposed or not sent or sent['step']!='city_rejoin'
                or sent['state']!='发出' or not self.begin<pick['n']<sent['n']):
            return None
        from modules.hotel.hotel_routes import active_goal
        goal=active_goal(self)
        origin=self.origin('city_rejoin')
        choice=self.origin(pick['step'])
        if (not origin or not choice or choice['n']+1!=pick['n'] or origin['n']+1!=sent['n']
                or not choice['result']):
            return None
        # 新记录绑定真实选择的发出号和档位。旧空详情仅由该次续订前实读的同主题查看记录补足。
        detail=goal.label+' · 原预选 '+str(pick['n'])
        if origin['result']==detail:
            return sent
        if not origin['result']:
            for i in range(origin['n']-2,pick['n']-1,-1):
                prior=self.history[i]
                if prior['state'] in ('确认','观察'):
                    if prior['step']=='city_lookup' and prior['result']=='查看原局所在层级 '+goal.theme:
                        return sent
                    break
        return None


    def navigation_only(self):
        key=self.pending or ''
        return bool((key in MENU_ONLY or key.startswith('view_')) and self.pending_send
                    and self.origin(key,current=False) and (not self.active or key in DURING_LOOKUP-{'city_rejoin'}))

    def restartable(self):
        """原局无悬账、已发登记，或已明确实收只待复核余额时允许读官方标题。无权重购或新登记。"""
        return bool(self.active and not self.interposed and (not self.pending or self.start_sent() or self.received_close()
                                     or self.selected_source() or self.navigation_only()))

    def apply(self,row):
        """消费一条内部记录，验证序号和前后关系。暂时不明的提交也占用局数。"""
        number,kind,name=row['n'],row['state'],row['step']
        insist(number==self.seq+1,'旅馆步骤不连续')
        if 'target' in row:
            # 直接从层级详情开始时只记所选任务目标，不能把画面默认高亮误作实际任务档位。
            insist(kind=='观察' and name=='theme' and type(row['target']) is int and row['result'] in THEMES
                   and 1<=row['target']<=len(LEVELS[row['result']]),
                   '未核实主题的目标档位')
        if name.startswith('rematch_'):
            # 本次战败是一个房内步骤。原进战号绑定准备、发送及实际后继，旧局不提供新场许可。
            from modules.hotel.hotel_defeat import can_rematch,rematch_room
            index=rematch_room(self)
            insist(index and name=='rematch_'+str(index) and kind in ('准备','发出','未发','确认'),
                   '重试动作不属于本局最后一场战斗')
            if kind=='准备':
                insist(can_rematch(self,index) and row['result']=='原战斗 '+str(self.prior['n']),
                       '同一场重试已发或来源变化')
            if kind=='确认':
                origin=self.origin(name,current=False)
                insist(origin and origin['result']=='原战斗 '+str(self.prior['n']) and
                       row['result'] in (f'重新挑战 · 第{index}房 · 沙漏',f'重新挑战 · 第{index}房 · 进场',
                                         f'第{index}房 · 已进入战斗'),'重新挑战后未实见同房后继')
        if name.startswith('retire_'):
            from modules.hotel.hotel_routes import BY_LABEL,active_goal
            kinds={'retire_open','retire_confirm','retire_points','retire_exit'}
            stages={'retire_confirm':'旧档终止确认页 · ','retire_points':'旧档免费结算页 · ',
                    'retire_exit':'旧档住宿中止 · '}
            insist(name in kinds and not self.deferred() and not self.interposed and not self.relocation,
                   '旧档结算动作不属于当前进度')
            if kind=='准备':
                goal=BY_LABEL.get(row['result'])
                insist(goal and (not self.active or active_goal(self)==goal),'旧档的主题、档位或登记不一致')
                if name!='retire_open':
                    insist(self.prior and self.prior['step'] in kinds and self.prior['state']=='确认'
                           and self.prior['result']==stages[name]+goal.label,'旧档结算未读到这一步的确认页面')
            if kind=='确认':
                origin=self.origin(name,current=False)
                insist(origin and origin['result'] in BY_LABEL and self.pending==name
                       and self.last is self.pending_send,'原局结束缺少原档送达凭据')
                tag=origin['result']
                if row['result'] in ('旧档已终止 · '+tag+' · 大厅','旧档已终止 · '+tag+' · 可登记'):
                    self.active=False
                    self.room_binding=None
                else:
                    insist(row['result'] in {s+tag for s in stages.values()},'旧局进度的后继未知')
        if kind=='插入准备':
            # 同步保存上层已发单。子步有独立准备号，不得通过改写原交易获得第二次提交机会。
            root=self.pending_send or self.prior
            insist(self.active and root and not self.interposed and not self.deferred() and
                   row['result']==str(root['n']) and (not self.pending or
                   self.pending_send and self.pending_send['step']==self.pending and self.origin(self.pending)),
                   '插入动作缺少本局明确来源')
            if name=='resume_battle':
                from modules.hotel.hotel_checkout import battle_room
                insist(not self.pending and root['step']=='city_rejoin' and battle_room(root),
                       '继续缺少本人本次续订的同房暂停')
            elif name!='dismiss_blank':
                insist(self.pending==name and name.startswith(('talk_fast_','talk_free_','event_end_fast_'))
                       and self.pending_send and self.origin(name)['n']+1==root['n'],
                       '对白继续按钮与本段原操作不符')
            self.interposed=(self.pending,self.pending_send,row)
            self.pending,self.pending_send=name,None
            self.seq=number
            self.history.append(row)
            return
        if self.interposed:
            previous,sent,sub=self.interposed
            insist(kind in ('插入发出','插入未发') and self.pending==name==sub['step'] and
                   self.pending_send is None and sub['n']+1==number and row['result']==str(sub['n']),
                   '插入动作尚未核实，不得推进原单')
            self.pending,self.pending_send=previous,sent
            self.interposed=None
            self.seq=number
            self.history.append(row)
            return
        if kind=='回到菜单':
            # 新一单本人主动核查，原操作此前确已发出。只记导航已经离开，不倒填原页面成功。
            insist(self.navigation_only() and self.pending==name and row['result']==str(self.pending_send['n']),
                   '只有已核实离开的界面导航能收束')
            # 回到菜单只结清刚核实离开的原导航，连同它本次的按键纠错一起收束。
            self.relocation=None
            self.pending=self.pending_send=None
            self.last=row
            self.seq=number
            self.history.append(row)
            return
        if kind in ('退房续查','退房后继'):
            # 只把原送达暂挂在本局。查完原主题后归回同一发出号，任何情况下都不能再按退出。
            sent=self.closing_round()
            insist(name=='settle' and sent and row['result']==str(sent['n']),'缺少结算和退出凭据')
            if kind=='退房续查':
                insist(not self.deferred() and self.pending=='settle' and self.pending_send is sent,
                       '退房检查与原操作不符')
                self.deferred_settle=sent
                self.pending=self.pending_send=None
            else:
                insist(self.deferred_settle is sent and not self.pending and self.prior
                       and self.prior['step']=='city_lookup' and self.prior['state']=='确认'
                       and self.prior['n']>sent['n'],'未回读原主题，保留退房待核')
                self.pending,self.pending_send='settle',sent
                self.deferred_settle=None
            self.last=row
            self.seq=number
            self.history.append(row)
            return
        if kind in ('续订待查','续订后继'):
            # 旧续订已经送达。本人只可导航回原主题查看后继，不能点击第二次续订或新登记。
            sent=self.rejoin_for_pick()
            insist(name=='city_rejoin' and sent,'缺少原预选的续订发出凭据')
            if kind=='续订待查':
                insist(not self.observing_rejoin and self.pending==name and row['result']==str(sent['n']),
                       '原续订已经进入查验或送达号不符')
                self.observing_rejoin=sent
                self.pending=self.pending_send=None
            else:
                prior=self.prior
                insist(self.observing_rejoin is sent and not self.pending and prior and prior['n']>sent['n']
                       and prior['step'] in ('city_f','weekly_back','city_lookup') and (
                           prior['result']=='实见原预选' and row['result']==str(sent['n'])
                           or prior['step'] in ('city_f','weekly_back') and prior['result']=='旅馆大厅'
                           and row['result']==f"{sent['n']} · 迟到原选 {prior['n']}"),'续订查验缺少新读出的三列')
                self.pending=name
                self.pending_send=sent
                self.observing_rejoin=None
            self.seq=number
            self.last=row
            self.history.append(row)
            return
        if kind in ('续核补位','补位核实'):
            from modules.hotel.hotel_party import join_goal
            target=join_goal(self)
            insist(target and not self.interposed,'原补位没有真实选档与角色凭据')
            if kind=='续核补位':
                insist(not self.deferred() and name==self.pending and self.origin(name,current=False)
                       and row['result']==str(self.pending_send['n']),'原补位没有同一笔发出凭据')
                self.deferred_join=self.pending_send
                self.pending=self.pending_send=None
            else:
                old=self.deferred_join
                insist(old and name==old['step'] and not self.pending and row['result']==str(old['n'])
                       and self.prior and self.prior['step']=='team' and self.prior['state']=='确认'
                       and self.before_prior and self.before_prior['step']=='tier'
                       and self.before_prior['result']==target.label and self.before_prior['n']>old['n'],
                       '原补位缺少同档重新查看和角色回读')
                self.deferred_join=None
            self.last=row
            self.seq=number
            self.history.append(row)
            return
        if kind=='旁列补全':
            from modules.hotel.hotel_rewards import complete_detail
            sent=self.selected_send()
            insist(sent and name==sent['step'] and sent['n'] not in self._choice_groups,
                   '旁列补证没有唯一原预选')
            seq,names=json.loads(row['result'])
            insist(type(seq) is int and seq==sent['n'],'旁列补证序号与预选不符')
            self._choice_groups[seq]=complete_detail(self.origin(name)['result'],names)
            self.seq=number
            self.history.append(row)
            return
        if kind=='续核选卡':
            sent=self.selected_send()
            insist(not self.deferred() and sent and name==sent['step']
                   and row['result']==str(sent['n']),'原选卡没有发送凭据')
            self.deferred_pick=sent
            self.pending=self.pending_send=None
            self.last=row
            self.seq=number
            self.history.append(row)
            return
        if kind=='续核实收':
            # 当前账号已回到原城市，通知关闭无法在城市里结清。保存真实发出行，下一步只能走原档续订。
            info=self.received_close()
            insist(info and not self.deferred() and name==self.pending
                   and row['result']==f'原城续查第{info[0]}房 · 实收未核余额','续查没有原实收凭据')
            self.deferred_close=self.pending_send
            self.pending=self.pending_send=None
            self.last=row
            self.seq=number
            self.history.append(row)
            return
        if kind=='续查':
            # 登记发出后客户端可能在沙漏出现前退出。保留原步骤号和局号，不能标成已确认。
            insist(self.start_sent() and not self.deferred() and name=='start'
                   and row['result']=='原城已核实 · 保留登记待核','原登记不符合续查条件')
            self.deferred_start=self.pending_send
            self.pending_send=None
            self.pending=None
            self.seq=number
            self.last=row
            self.history.append(row)
            return
        # 续查保留外层原单，只允许同一内层马车 F 或周报 Esc 原地纠错。
        lookup_action=(kind in ('准备','发出','未发','确认')
                       or name in ('city_f','weekly_back') and kind in ('导航再定位','再定位未发'))
        if self.deferred_join:
            insist(not self.active and name in JOIN_LOOKUP and (lookup_action
                   or kind=='观察' and name=='tier'),'原补位未核，禁止补选、登记和其他操作')
        elif self.deferred():
            # 只有原号导航步骤可写内层回执。回到同一首房且任务已读到后再恢复外层登记的待核状态。
            insist(self.active and name in DURING_LOOKUP and not ((self.observing_rejoin or self.deferred_settle) and name=='city_rejoin')
                   and lookup_action,
                   '原登记仍未核实，禁止房内操作或新开')

        if kind=='失败转场':
            # 本局战败后有“战斗失败 → 客房寻珍 → 结算结果”三步。前两步只关闭对应待查，
            # 不改变本局活跃状态和战败证据；最后仍须明确回到大厅或层级，绝不写成通关。
            prior=self.prior
            insist(self.active and prior and prior['step']=='defeat' and prior['state']=='观察'
                   and self.pending==name and self.pending_send and self.last is self.pending_send,
                   '失败转场没有同局战败和已发动作')
            insist((name=='fall_open' and row['result']=='客房寻珍') or
                   (name=='fall_points' and row['result'] in ('住宿中止','已返回')),'未知失败转场')
            self.pending=self.pending_send=None
            self._receipts[name]=row
            self.last=row
            self.seq=number
            self.history.append(row)
            return
        if kind=='旧单核券':
            from modules.hotel.hotel_counter import legacy_bill
            _,room,serial=name.split('_')
            insist(room.isdecimal() and serial.isdecimal() and row['result'].isdecimal()
                   and name==legacy_bill(self,int(room),row['result']),'旧单余额旁证与原号不符')
            self._by_room.setdefault(('oldbill',room),[]).append(row)
            self.seq=number
            self.history.append(row)
            return
        if kind=='实读余券':
            # 同号同房已核清以后，才可另记当前余额。此行不结清动作，也不能替代到账和扣券回执。
            from modules.hotel.hotel_counter import unsettled
            _,room,opened=name.split('_')
            source=self.receipt('shop_open_'+room)
            insist(self.active and not self.pending and not self.deferred() and source
                   and room.isdecimal() and name==f'wallet_{int(room)}_{source["n"]}'
                   and row['result'].isdecimal() and not self.in_room(int(room),'shopdone')
                   and not unsettled(self,int(room)),'余券观察没有同房已结清的柜台')
            self._by_room.setdefault(('wallet',room),[]).append(row)
            self.seq=number
            self.history.append(row)
            return
        if kind=='货架':
            # 同局只读清单不能清账或作为输入。保留最后一个已执行步骤。
            insist(self.active and not self.pending and name.startswith('supply_'),'本房货架状态异常')
            self._shelves[name]=row
            self.seq=number
            self.history.append(row)
            return
        if kind in ('强化','赠卡'):
            # 只在刚刚关闭同一原件提示时附记实读结果。原确认和后继判断不被赠品替代。
            insist(self.active and self.pending==name and self.history[-1]['state']=='提示'
                   and self.history[-1]['result']==name,'附记缺少原件通知')
            if kind=='强化':
                insist(name.startswith('equip_') and row['result'] in
                       ('额外强化 '+name[6:]+' Lv'+str(i) for i in (1,2,3)),'强化提示与原催化剂不符')
            else:
                labels=row['result'].removeprefix('实收礼宾卡 ').split('、')
                insist(name=='relic_accept_秘密雪克杯' and row['result'].startswith('实收礼宾卡 ')
                       and 1<=len(labels)<=2 and all(labels),'赠卡与原纪念品不符')
            self.seq=number
            self.history.append(row)
            return
        if kind=='实收旁证':
            # 只能紧随本次空白关闭。保留原买入为待核，绝不替代余额核实，也不生成第二次购买。
            prev=self.history[-1] if self.history else None
            insist(self.active and self.pending==name and self.pending_send and self.pending_send['step']==name
                   and name.startswith('buy_') and len(self.issued(name))==1 and self.origin(name)
                   and self.origin(name)['n']+1==self.pending_send['n'] and not self.receipt(name)
                   and prev and prev['state']=='提示' and prev['result']==name and prev['n']>self.pending_send['n']
                   and len(name.split('_',4))==5 and row['result']==name.split('_',4)[4] and row['result']
                   and self._received_send!=self.pending_send['n'],'实收旁证不属于当前购买或已经记过')
            self._received_send=self.pending_send['n']
            self.seq=number
            self.history.append(row)
            return
        if kind=='提示':
            # 弹出层不改变操作归属、启动计数和上一个提交状态。只在本次局内操作中保存，不登记物品推测。
            insist(self.active and name=='dismiss_blank' and row['result']==(self.pending or ''),'空白提示与原动作不符')
            self.seq=number
            self.history.append(row)
            return
        if kind=='再定位未发':
            insist(self.relocation and self.relocation is self.history[-1] and self.pending_send
                   and name==self.pending and self.relocation['step']==name
                   and row['result']==str(self.pending_send['n']),'再定位撤销与本次原单不一致')
            self.relocation=None
            self.seq=number
            self.history.append(row)
            return
        if kind=='导航再定位':
            # 原房沙漏重定位保留原请求与待核号。旧版本记录仍可读，事件开战不新签再定位。
            from modules.hotel.hotel_recheck import allowed_key
            source=self.navigation_only() if name in ('city_f','lobby_exit','weekly_back') else self.active
            insist(source and self.pending==name and (allowed_key(name,self.origin(name,current=False)) or (not hasattr(self,'loaded') and name.startswith('fight_') and name[6:].isdigit())) and self.pending_send and
                   row['result']==str(self.pending_send['n']) and
                   not self.relocation,
                   '导航纠错没有原始凭据或已经重复')
            self.relocation=row
            self.seq=number
            self.history.append(row)
            return
        if kind=='原页' and name=='city_card':
            # 两次点击共用原导航序号。只记仍在原卡，既不倒填传送成功，也不冒认已经回到菜单。
            insist(not self.active and not self.deferred() and not self.relocation and self.pending==name
                   and self.navigation_only() and self.last is self.pending_send and self.prior
                   and self.prior['state']=='确认' and self.prior['step'] in ('city_item','city_tab')
                   and self.prior['result']=='待办事项 · 希尔伯特旅馆'
                   and row['result']==str(self.pending_send['n']),'原卡复核与本次待办导航不符')
            self.pending=self.pending_send=None
            self.last=row
            self.seq=number
            self.history.append(row)
            return
        if kind=='原页' and name=='team_exit':
            # 原选人页未关。保留先前 Esc 的真实送达，不把原页写成已退回层级。
            insist(not self.active and self.pending==name and self.navigation_only() and not self.deferred()
                   and self.prior and self.prior['step'].startswith('join_') and self.prior['state']=='确认'
                   and self.prior['n']+2==self.pending_send['n'] and row['result']==str(self.pending_send['n']),
                   '未核到原选人页的那次退出')
            self.pending=self.pending_send=None
            self.seq=number
            self.last=row
            self.history.append(row)
            return
        if kind=='柜台后继':
            # 不写第二笔发出，柜台已经在后继帧出现。仅恢复原单，金额和货架仍由 opened 读回。
            sent=self.late_shop()
            insist(sent and name==sent['step'] and row['result']==str(sent['n']),
                   '迟到柜台没有相邻的原房开店动作')
            self.pending,self.pending_send=name,sent
            self.seq=number
            self.last=row
            self.history.append(row)
            return
        if kind=='原页' and name.startswith('shop_open_'):
            from modules.hotel.hotel_counter import shop_index
            index=shop_index(name)
            insist(self.shop_navigation(index) and name==self.pending
                   and row['result']==str(self.pending_send['n']),'补给原页没有对应的免费开店送达号')
            # 旧版原地补过的 F 也占同一次补试。明确未发的撤回没有送达号，不消耗机会。
            self._shop_ground[index]=2 if self.relocation else self.shop_ground(index)+1
            self.relocation=self.pending=self.pending_send=None
            self.seq=number
            self.last=row
            self.history.append(row)
            return
        if kind=='原页':
            # 已按 B 但场内可操作页始终在；保留按下事实，不冒记已打开、不影响前一笔装备或交易。
            src=self.origin('bag_open')
            insist(self.active and name==self.pending=='bag_open' and self.pending_send and src and
                   self.pending_send['n']==src['n']+1 and row['result']==src['result'] and
                   row['result'].endswith('|选择一扇门进入下一房间'),'原场复核不属于开包')
            self.pending=self.pending_send=None
            self.seq=number
            self.last=row
            self.history.append(row)
            return
        if kind=='续战':
            # 暂停只给本房恢复一次的旁注，不替换进战回执、协战或任何待核输入。
            from modules.hotel.hotel_checkout import battle_room
            number_in_room=battle_room(self.prior) if self.prior else None
            insist(self.active and not self.pending and number_in_room and name=='continue_'+str(number_in_room)
                   and row['result']=='同房暂停已点继续 · 等待页面回读','原房继续没有进战回执')
            self.seq=number
            self.history.append(row)
            return
        if kind=='协战':
            # 分房记录共享能量动作。中断后保留上次房内已发信号，不从新建轮盘推算补发。
            insist(self.active and self.pending is None and name.startswith('assist_'),'协战进度异常')
            self.seq=number
            self.history.append(row)
            return
        if kind=='观察':
            # 自行返回大厅也能记录，但必须先有本局明确战败证据，不能清理任何待确认输入。
            insist(self.pending is None,'有待确认动作，禁止用观察结清')
            if name=='lost':
                proof=self.prior
                insist(self.active and proof and proof['step']=='defeat' and proof['state']=='观察'
                       and (row['result']=='希尔伯特旅馆大厅' or any(
                           row['result'].startswith(t+' · 默认难度') or row['result']==t+' · 可登记' for t in THEMES)),
                       '缺少明确失败和返回证据')
                self.active=False
            elif name.startswith('battle_resume_'):
                # 在本房恢复后延迟出现战斗，不重复记过门，不覆盖进房来源。
                from modules.hotel.hotel_checkout import restored_candidate
                previous=self.prior
                index=restored_candidate(previous)
                insist(self.active and index and previous['n']>self.begin and name==f'battle_resume_{index}'
                       and row['result']=='同房恢复 '+str(previous['n']),'原房恢复与当前战斗不符')
            elif name.startswith(('battle_entry_','supply_entry_','event_entry_')):
                # 先回读了旧门，再读到新任务或战斗。单独记观察，不改写原移动，也不能借它消掉待确认动作。
                from modules.hotel.hotel_doors import door_arrival,FIGHTS,SERVICES,EVENTS
                prefix=name.rsplit('_',1)[0]
                previous=self.prior
                index=door_arrival(previous,{'battle_entry':FIGHTS,'supply_entry':SERVICES,'event_entry':EVENTS}[prefix])
                expected=prefix+'_'+str(index)
                insist(self.active and index and previous['n']>self.begin and name==expected
                       and row['result']=='关联过门 '+str(previous['n']) and self.origin(previous['step']),
                       '穿门后继与本局原移动不符')
                self._arrivals[index]=previous
            elif name=='defeat':
                insist(self.active and row['result'] in ('挑战失败','战斗失败','入住失败'),'未核实战败标题')
            elif name=='partners':
                # 中段已打开。上滚未发时动画也可能自行回顶，只认同一预览和完整首屏，不代结在途滚轮。
                marker=self._receipts.get('partners')
                insist(not self.active and marker and marker['result']=='已见预览中段'
                       and self.prior and self.prior['state']=='确认'
                       and (self.prior is marker or self.prior['n']>marker['n']
                            and self.prior['step'].startswith('view_up_'))
                       and row['result'].count(' · ')==2,'首屏没有原预览或上滚凭据')
            else:
                # 从实际层级页直接开始时如实登记“观察”，不伪造一次从大厅点入的动作。
                insist(not self.active and (name=='tier' or name=='theme' and row['result'] in THEMES),
                       '无效的难度或主题观察')
        elif kind=='准备':
            insist(self.pending is None,'先核实上次已经发出的操作')
            if name=='start':
                insist(not self.active,'原局尚未结束')
                self._previous_entry=self.entry
                self.entry=row
                self._issued.clear()
                self._choice_groups.clear()
                self._by_room.clear()
                self._arrivals.clear()
                self._shop_ground.clear()
                self._shelves.clear()
                self.rounds+=1
                self.active=True
            self.pending=name
            self.pending_send=None
        else:
            insist(kind in ('发出','确认','未发') and self.pending==name,'回读和上一步不一致')
            # 同一准备只能提交或撤销一次。旧记录中的无输入接手不能沿用到新局。
            if kind in ('发出','未发'):
                insist(self.last and self.last['state']=='准备' and self.last['step']==name
                       and not self.pending_send,'已交付的动作不可重复提交或改写为未发')
                if kind=='发出':
                    if name in ('start','city_rejoin','checkout','settle','lost') or name.startswith(
                            ('walk_','back_','side_','unstick_','rematch_','preserve_')):
                        # 末房只剩退房或激励交互，走到门边不会自动穿门。其他移动须实读后继。
                        final_move=(self.room_binding and self.room_binding[-1][2]==self.room_binding[-1][3]
                                    and name.startswith(('walk_','side_','back_'))
                                    and name.endswith(('_退房离店','_住宿激励')))
                        if not final_move:
                            self.room_binding=None
                    self._origins[name]=self.last
                    if self.active:
                        self._issued.setdefault(name,[]).append(self.last)
                    self.pending_send=row
            else:
                insist(self.pending_send and self.pending_send['step']==name,
                       '缺少原动作的发出记录，保留现场待核')
            if kind=='未发':
                if name=='start':
                    self.entry=self._previous_entry
                    self.rounds-=1
                    self.active=False
            if kind=='确认' and name in ('settle','lost'):
                insist(self.active,'未登记原局')
                if name=='lost':
                    # 临按位置变化时可能有“准备、未发”成对记录，须追溯最近的有效观察。
                    proof=self.prior
                    insist(self.last['state']=='发出' and proof and proof['step']=='defeat'
                           and proof['state']=='观察','缺少本局失败标志或返回记录')
                self.active=False
            if kind!='发出':
                self.relocation=None
                self.pending=None
                self.pending_send=None
            if self.deferred_pick and kind=='确认' and name=='city_rejoin':
                original=self.deferred_pick
                reset=row['result']=='续订已见原三列且选择重置 · '+str(original['n'])
                insist(reset or row['result']=='续订已见原三列与唯一选中 · '+str(original['n']),'未核原预选列')
                checked=self.receipt(original['step'])
                # 旧预选确实已发。只有续订后实见灰键、无亮列和完整原组三列，才允许重新定位。
                if not reset and (not checked or checked['n']<original['n']):
                    self.pending_send=original
                    self.pending=original['step']
                # 已记录亮边的旧预选不再写第二次确认。checked_selection 只在当前续订凭据下找回它。
                self.deferred_pick=None
            if self.deferred_close and kind=='确认' and name=='city_rejoin':
                # 续订不是付款回执。独立恢复之前的关单步骤，随后必须用原房或当前卡面实读余额核实。
                self.pending_send=self.deferred_close
                self.pending=self.pending_send['step']
                self.deferred_close=None
                info=self.received_close()
                # 重塑或商店遮住左侧 HUD 时仅证明进入了同一原档，房号仍待下层页面复核。
                insist(self.last['state']=='发出' and info and
                       (('第'+str(info[0])+'/') in row['result'] or
                        row['result'] in (f'续订见{kind} · 待查第{info[0]}房' for kind in ('重塑','商店'))),
                       '续订位置与待核实收房号不符')
            if self.deferred_start and kind=='确认' and name=='city_rejoin':
                insist(self.last['state']=='发出' and '第1/' in row['result'] and '沙漏' in row['result'],
                       '续订仍需同一首房沙漏任务')
                self.pending_send=self.deferred_start
                self.deferred_start=None
                self.pending='start'
        if kind in ('确认','观察'):
            self.before_prior,self.prior=self.prior,row
        if kind=='确认':
            if name.startswith('shop_open_'):
                from modules.hotel.hotel_counter import shop_index
                self._shop_ground.pop(shop_index(name),None)
            self._receipts[name]=row
            self.confirmed=row
            parts=name.split('_',2)
            if self.active and len(parts)==3 and parts[1].isdecimal():
                self._by_room.setdefault((parts[0],parts[1]),[]).append(row)
                if parts[0] in ('walk','back','side'):
                    next_room=int(parts[1])+1
                    # 原位置仍在选门、后撤和服务移动本身都不能证明换房。后到的新房由上方观察补证。
                    if row['result'] in (f'步行后第{next_room}房，已换房',f'穿门直接开战 · 第{next_room}房待战后复核'):
                        self._arrivals[next_room]=row
        self.last=row
        self.seq=number
        self.history.append(row)

    def record(self,kind,name,result='',*,target=None):
        """仅追加内部阶段名和已核实结果，回执落盘后才可进入下一阶段。"""
        insist(not self.broken,'步骤写入曾失败，本次运行禁止继续')
        row=dict(n=self.seq+1,state=kind,step=name,result=result,time=int(time.time()))
        if target is not None:
            row['target']=target
        # 内存索引与落盘只有全部成功才允许下一步。磁盘、序列化或同步出错时不能按普通漏读重试。
        self.broken=True
        self.apply(row)
        if self.storage is not None:
            nested=bool(kind=='插入准备' and self.interposed and self.interposed[1])
            self.storage.append(row,nested=nested)
        self.broken=False

def delivered_once(ctx,j,a,watch,before,game,epoch,owner,route=None):
    """急停后只记实际交付、已松键的点击或单次按键。仅原门路线可多出一次已托管的疾跑。"""
    if not a or (a.point is not None and a.code!=desktop.wc.VK_LBUTTON) or (
            a.point is None and a.code not in desktop.KEYS.values()):
        return False
    if route is not None and (route.ctx is not ctx or a.code!=desktop.KEYS['forward']
                              or a.name!=f'walk_{route.index}_{route.door.name}'):
        return False
    extra=int(route is not None and route.sprint_sent)
    # 已平移重绑后急停，公共只读许可也会撤回。仅核看护已存的平移链作送达记录，绝不延续输入权。
    stopped_shift=(ctx.stop.is_set() and ctx.game is not game and ctx.game is vars(ctx).get('_guard_game')
                   and not ctx.focus_pending.is_set() and vars(ctx).get('_shift_start') is None
                   and (game.hwnd,game.pid,game.size)==(ctx.game.hwnd,ctx.game.pid,ctx.game.size)
                   and ctx.cycle_owner==owner and ctx._menu_window==(game.pid,game.hwnd)
                   and any(item is game and at==epoch for item,at in vars(ctx).get('_shift_chain',())))
    return bool(ctx.hotel_sent and ctx.delivered==before+1+extra and not ctx._committing
                and ctx._watch is watch and not watch.held.active and not watch.held.channel_failed
                and watch.release_error is None and ctx.journal is j and not j.broken
                and (ctx.game is game or ctx.same_read_scope(game,epoch) or stopped_shift) and ctx._menu_owner==owner
                and ctx.hotel_action is a and ctx.phase==a.phase)


@contextmanager
def submission(ctx,name,detail='',*,route=None):
    """在一次托管动作外围记账。看护放行后即使系统调用报错，也保留准备记录，禁止补发。"""
    j=ctx.journal
    ctx.hotel_sent=False
    before,a,watch=ctx.delivered,ctx.hotel_action,ctx._watch
    game,epoch,owner=ctx.game,ctx.focus_epoch,ctx._menu_owner
    j.record('准备',name,detail)
    try:
        yield
    except Exception as error:
        report(ctx,error)
        if (not ctx.hotel_sent and ctx.delivered==before and not ctx._committing and not ctx._watch.held.active
                and not ctx._watch.held.channel_failed and ctx._watch.release_error is None
                and not clicks.delivery_unknown(ctx)):
            j.record('未发',name)
        elif (delivered_once(ctx,j,a,watch,before,game,epoch,owner,route) and a.name==name
              and j.pending==name and not j.pending_send and j.last['state']=='准备' and j.last['step']==name):
            # 点击或按键确已交付且已松开。只留送达号，保留原异常，不判断走到、交互或购买成功。
            j.record('发出',name)
            ctx.hotel_delivery_scope=(name,j.pending_send['n'],game,epoch,owner)
            ctx.hotel_delivery_at=time.monotonic()
            if a.point is not None:
                ctx.hotel_click_id=(name,j.pending_send['n'],ctx.delivered)
        raise
    # 滚轮不走 Controller._press 的计数，只有正常返回且看护已提交才算送出。
    wheel=(a is not None and a.code==-1 and name.startswith(('view_','shelf_')) and ctx.hotel_sent
           and not ctx._committing and ctx._watch is watch and not watch.held.active
           and not watch.held.channel_failed and watch.release_error is None)
    insist(wheel or delivered_once(ctx,j,a,watch,before,game,epoch,owner,route),
           '动作送达或松键未核实，保留准备状态')
    j.record('发出',name)
    ctx.hotel_delivery_scope=(name,j.pending_send['n'],game,epoch,owner)
    ctx.hotel_delivery_at=time.monotonic()

@contextmanager
def held_move(ctx,key,*,route=None):
    """只接已实际进入托管的移动。原窗平移中断观察时，先松键，再让原 submission 记一次发出。"""
    from modules.control import screen_guard
    action,watch,j=ctx.hotel_action,ctx._watch,ctx.journal
    row=j.last
    game,epoch,owner,before=ctx.game,ctx.focus_epoch,ctx._menu_owner,ctx.delivered
    insist(key in ('forward','backward','left','right') and action and action.point is None
           and action.code==desktop.KEYS[key] and action.phase==ctx.phase and j.active
           and row and row['state']=='准备' and row['step']==action.name==j.pending and not j.pending_send,
           '移动缺少本次原房准备记录')
    dark=reviewed=False
    token=None
    try:
        with ctx.hold(key):
            # 只有原走门动作完成系统按下与登记后才托管。临时冲刺、点击和其它按键不借用此资格。
            if route is not None:
                token=watch.watch_walk(action.code)
            try:
                yield
            except desktop.WalkReleased as error:
                if token is None or error.token is not token or not token.interrupted:
                    raise
            except screen_guard.NavChanged as error:
                # 已进入托管，方向键已实际发出。此处只等松开后核同房后继。
                report(ctx,error,code='receipt')
                if ctx.focus_epoch==epoch or not ctx.same_read_scope(game,epoch):
                    raise
            except RuntimeError as error:
                # W 已送达后的暗帧只意味着先松键、查后继。采集层已保留该帧，其他异常仍原样传出。
                if not vision.dark_frame(error):
                    raise
                dark=True
    finally:
        if token is not None:
            # 已发生收步时，即使其它异常正在向外传递也要完成本次复核，原异常继续向外传。
            reviewed=watch.finish_walk(token)
    if reviewed or dark or ctx.focus_epoch!=epoch:
        ctx.check()
        insist(delivered_once(ctx,j,action,watch,before,game,epoch,owner,route)
               and j.last is row and j.pending==action.name and not j.pending_send
               and ctx.hotel_window_ok() and ctx.same_read_scope(game,epoch),
               '移动送达或松键状态待核，保留原准备，不补按')
        if route is not None:
            route.reason=('监视延迟后已复核' if reviewed else '过场暗帧' if dark else '原窗平移')+'，已松键，只核后继'
        # 旧帧绝不作为本次移动成功依据。由相应的门、服务或交互分支在新代次核房号。
        ctx.hotel_last_frame=None
        ctx.hotel_read_epoch=None


@contextmanager
def interposed_click(ctx,name,*,after_sent=None):
    """为关提示、明确续战和同房对白的后续每击建立独立待发记录。子步永远不结清原单。"""
    j=ctx.journal
    root=j.pending_send or j.prior
    a=ctx.hotel_action
    insist(root and a and a.name==name and a.point and a.code==desktop.wc.VK_LBUTTON
           and not ctx.hotel_sent and not ctx._watch.held.active and ctx.hotel_window_ok(),
           '插入动作缺少本帧或原号许可')
    before,watch=ctx.delivered,ctx._watch
    game,epoch,owner=ctx.game,ctx.focus_epoch,ctx._menu_owner
    j.record('插入准备',name,str(root['n']))
    sub=j.interposed
    serial=str(j.seq)
    def attach():
        """先归还原单，再附上按下前已经取得的凭据。急停期间也绝不取图或补按。"""
        insist(j.interposed is sub and (sub[1] or j.prior) is root,'插入送达与原笔不符')
        j.record('插入发出',name,serial)
        if after_sent is not None:
            after_sent()
    try:
        yield
    except Exception as error:
        report(ctx,error)
        # 只在明确没有看护送达、无提交在途时恢复父单。情况不清则连同子步一起留存。
        if (not ctx.hotel_sent and before==ctx.delivered and not ctx._committing and not ctx._watch.held.active
                and not ctx._watch.held.channel_failed and ctx._watch.release_error is None
                and not clicks.delivery_unknown(ctx)):
            j.record('插入未发',name,serial)
        elif delivered_once(ctx,j,a,watch,before,game,epoch,owner) and j.interposed is sub:
            attach()
        raise
    insist(delivered_once(ctx,j,a,watch,before,game,epoch,owner),'插入动作送达或松键不明，保留本局原单')
    attach()

def preview_source(j,before):
    """返回同段已核选档、队伍和预览的行号。只为追溯原滚轮，不能用于跨次登记。"""
    found={}
    for i in range(before-2,-1,-1):
        row=j.history[i]
        if row['state']=='回到菜单':
            break
        if row['state'] not in ('确认','观察'):
            continue
        key=row['step']
        if key in ('partners','team','tier','theme'):
            found.setdefault(key,row)
        elif not key.startswith(('join_','view_')):
            break
        if key=='theme':
            break
    if len(found)!=4:
        return None
    from modules.hotel.hotel_routes import BY_LABEL
    theme,tier,team,preview=(found[key] for key in ('theme','tier','team','partners'))
    goal=BY_LABEL.get(tier['result'])
    if (goal and goal.theme==theme['result'] and theme.get('target',goal.index)==goal.index
            and theme['n']<tier['n']<team['n']<preview['n']<before):
        return goal,[theme['n'],tier['n'],team['n'],preview['n']]


def preview_detail(ctx,name,direction):
    """仅存同一原轨道的方向、相对位置、槽号和步骤引用，不存画面、玩家身份或操作权限。"""
    j=ctx.journal
    source=getattr(ctx,'hotel_scroll_source',None)
    if not source or source[0]!=name or source[2]!=direction:
        return ''
    (top,bottom),rows=source[1]
    refs=preview_source(j,j.seq+1)
    if not refs or refs[1][0]<=j.loaded:
        return ''
    slots=[(key,int(y)) for key,y in rows if key in ('01','02','03','04')]
    return json.dumps(['预览轨道',refs[1],direction,int(top),int(bottom),slots],ensure_ascii=False,separators=(',',':'))


def previous_preview(ctx):
    """只在本人明确查旧导航时核同一发出号及来源，不推定滑动成功，不重新开启已离开的页面。"""
    j=ctx.journal
    step=j.pending or ''
    original=j.origin(step,current=False)
    if not original or not step.startswith('view_') or not original['result'].startswith('["预览轨道",'):
        return None
    source=preview_source(j,original['n'])
    try:
        record=json.loads(original['result'])
    except (ValueError,RecursionError) as error:
        from modules.recovery import incidents
        incidents.signal(ctx,'exception',error=error,text_only=True)
        return None
    if source and isinstance(record,list) and len(record)==6:
        _,refs,direction,top,bottom,rows=record
        if (refs==source[1] and direction in (-1,1) and type(top) is int and type(bottom) is int
                and top<bottom and step==('view_up_' if direction==1 else 'view_down_')+str(top)
                and isinstance(rows,list) and all(isinstance(row,list) and len(row)==2
                and row[0] in ('01','02','03','04') and type(row[1]) is int for row in rows)):
            return source[0]
    return None


def panel_ticks(ctx,name,direction):
    """滚动量来自已核对的预览或货架。短货架滑柄覆盖近八成时，两段合为一次。"""
    shelf=getattr(ctx,'hotel_shelf_span',None)
    if name.startswith('shelf_') and shelf and shelf[0]==name and shelf[1]>=690:
        return 12*direction
    origin=getattr(ctx,'hotel_scroll_source',None)
    if direction==-1 and name.startswith('view_down_') and origin and origin[0]==name and origin[2]==direction:
        bar,_=origin[1]
        prior=ctx.journal.prior
        # 实测四次六格：滑块约 111→178→246→307→372，目标槽 03、04 均完整。
        # 以实测滑道剩余空间和刚确认的首屏为准。滚后仍检查新槽、能量和实际登记行。
        if (prior and prior['n']>ctx.journal.loaded and prior['step']=='partners'
                and prior['result']!='已见预览中段' and 928-bar[1]>=240):
            return -24
    return 6*direction


def scroll_panel(ctx,name,check,direction,*,detail=''):
    """货架和搭档各用各自的来源。兼容未显式传递详情的本轮预览调用方。"""
    if name.startswith('view_') and not detail:
        detail=preview_detail(ctx,name,direction)
    return retry_unsent(ctx,name,lambda:_scroll_panel(ctx,name,check,direction,detail=detail))

def _scroll_panel(ctx,name,check,direction,*,detail=''):
    insist(name.startswith(('view_','shelf_')) and direction in (-1,1) and not ctx.journal.pending
           and ctx.hotel_window_ok(),'不允许滚动当前页面')
    point=stable(ctx,check,seconds=2,frames=1)
    insist(point is not None,'未定位当前列表的滚轮区域')
    ctx.hotel_action=Action(name,check,point,-1)
    ctx.phase=ctx.hotel_action.phase
    try:
        validate(ctx,ctx._fresh_frame())
        with submission(ctx,name,detail):
            ticks=panel_ticks(ctx,name,direction)
            if name.startswith('view_'):
                ctx.log(f'预览滚动 {ticks} 格 · 滚后实读末槽')
            ctx.scroll_at(*point,ticks)
    finally:
        ctx.hotel_action=None
        ctx._watch.discard()

def navigation_source(name,frame):
    """绑定可逆导航的原页身份，不保存原坐标或原图。具体目标另由本次的 check 独立判定。"""
    from modules.hotel import hotel_city as city,hotel_lobby as lobby,hotel_party as party
    from modules.hotel import hotel_vision as view
    if name=='join_lead_back':
        return '搭档预览' if party.pane(frame) else None
    if name.startswith('join_lead_'):
        seats=party.team_slots(frame)
        return seats[:2] if seats else None
    if name.startswith('goods_'):
        # 只认实见的其它商品标题。查看后标题已经换成目标、没有读到或已离开柜台都不补点。
        from modules.hotel.hotel_counter import detail_labels
        titles=detail_labels(frame)
        return titles[0][0] if len(titles)==1 and titles[0][0]!=name.split('_',3)[3] else None
    if name=='city_tab':
        title=city.header(frame)
        # 到达旅馆卡片时中央可能已露出积分说明。此时原页已离开，不能再授予补点。
        if title not in ('城中漫游','历练','假想实验','作战范式'):
            return None
        return title if view.clear(frame) else None
    if name=='city_card':
        # card 已在本帧核实待办页名、唯一实测卡名和遮挡。积分兑换说明由卡片独立消歧。
        target=city.card(frame)
        return target.text if target else None
    if not view.clear(frame):
        return None
    if name=='city_item':
        return '主菜单' if city.menu_card(frame) and not city.header(frame) else None
    if name in ('tier','wish_open'):
        from modules.hotel.hotel_tier import details
        data=details(frame)
        return (data[4],data[0],data[3]) if data and data[3] in ('登记入住','配置阵容','自选奖励') else None
    if name=='partners':
        return party.full_roster(frame) if not party.pane(frame) else None
    if name in ('browse_open','theme') and city.lobby_title(frame) and lobby.theme_mark(frame):
        return '希尔伯特旅馆大厅'
    return None

def remember_navigation(ctx,name,check,source):
    """仅记普通导航或原单尚未选中的免费三选一。确认、付款和登记没有这份意图。"""
    from modules.control import screen_guard
    ctx.hotel_navigation=None
    j=ctx.journal
    if source and j.pending_send and (retryable_navigation(name) or screen_guard.hotel_preview(name)):
        ctx.hotel_navigation=(name,j.pending_send['n'],ctx.focus_epoch,ctx.delivered,check,time.monotonic(),source)

def repair_navigation(ctx,*,observed=None):
    """原页、原控件、按钮状态和当前用户任务都相同才请求公共补点。看护不支持时保持待核。"""
    from modules.control import screen_guard
    original=getattr(ctx,'hotel_navigation',None)
    if not original or not getattr(screen_guard,'HOTEL_NAV_RETRY',False):
        return False
    name,seq,epoch,sent,check,at,source=original
    j=ctx.journal
    # 传送只接受业务判明仍在原卡的那一帧。通用超时、暗帧和城市缺 F 均不构成补点依据。
    card=name=='city_card'
    preview=screen_guard.hotel_preview(name)
    if preview:
        # 免费卡不是普通页签，须由原三选一分派给出本轮未选帧。旧档和新一组同名卡均不能沿用。
        from modules.hotel.hotel_pages import delivery_age
        if (observed is None or observed is not ctx._frame or delivery_age(ctx,observed)<NAV_RESPONSE
                or not j.active or j.relocation or seq<=j.loaded or source is not getattr(ctx,'hotel_choice',None)
                or source[:3]!=(epoch,j.begin,name) or source[4]!=seq
                or ctx.hotel_delivery_scope!=(name,seq,ctx.game,epoch,ctx._menu_owner)):
            return False
    if card and (observed is None or observed is not ctx._frame or j.relocation or seq<=j.loaded
                 or not j.navigation_only() or j.active and not j.receipt('start')
                 or ctx.hotel_delivery_scope!=(name,seq,ctx.game,epoch,ctx._menu_owner)):
        return False
    if (j.deferred() or j.interposed or not j.pending_send or j.pending!=name or j.pending_send['n']!=seq or ctx.delivered!=sent
            or epoch!=ctx.focus_epoch or ctx.hotel_action or ctx._watch.held.active
            or time.monotonic()-at<NAV_RESPONSE or ctx.phase!='hotel_'+name or not ctx.hotel_window_ok()):
        return False
    if getattr(ctx,'hotel_click_id',None)!=(name,seq,sent):
        return False
    def unchanged(f):
        if (ctx.focus_epoch!=epoch or j.pending!=name or not j.pending_send or j.pending_send['n']!=seq
                or ctx.delivered!=sent):
            return None
        if card:
            target=check(f)
            return target if target and target.text==source else None
        if preview:
            if (source is not getattr(ctx,'hotel_choice',None) or not j.active or j.begin!=source[1]
                    or j.deferred() or j.interposed or j.relocation):
                return None
            target=check(f)
            return target if isinstance(target,Control) and target.text==source[3].name else None
        if name=='city_item':
            # menu_card 本身已确定主菜单和待办入口，同一张图不再定位第二次。
            return check(f)
        fresh=navigation_source(name,f)
        if name=='partners':
            from modules.hotel.hotel_party import same_face
            if not fresh or len(fresh)!=len(source) or not all(same_face(a,b) for a,b in zip(fresh,source)):
                return None
        elif fresh!=source:
            return None
        return check(f)
    # 后继缺失时沿用本次业务回读图。公共补点许可仍绑定本次送达后、本窗实际采集的画面。
    f=observed if observed is not None else ctx._fresh_frame(observe_only=True)
    if f is not ctx._frame or unchanged(f) is None:
        return False
    ctx.check()
    ctx.hotel_navigation=None
    if not clicks.retry_once(ctx,f,kind='select' if preview else 'tab' if name=='city_tab' else 'open',
                             same_page=True,same_target=True,unchanged=True):
        return False
    ctx.hotel_sent=False
    try:
        # 留证后重新定位，原落点不沿用。移动和临按仍由公共看护核实本次实际控件。
        point=unchanged(ctx._fresh_frame(observe_only=True))
        if point is None:
            raise screen_guard.NavChanged('旅馆原页或目标已变化，撤销补点')
        action=Action.located(name,unchanged,point)
        ctx.hotel_action=ctx.hotel_retrying=action
        ctx.click(*action.point)
        insist(ctx.hotel_sent and ctx.delivered==sent+1 and not ctx._committing
               and not ctx._watch.held.active and not ctx._watch.held.channel_failed
               and ctx._watch.release_error is None and j.pending_send and j.pending_send['n']==seq,
               '原导航补点未收到看护送达回执')
        ctx.hotel_click_id=(name,seq,ctx.delivered)
        ctx.hotel_delivery_at=time.monotonic()
        ctx.log(('本次免费卡预选' if preview else '本次普通导航')+'已补点一次，等待后继 · '+name)
        return True
    except (screen_guard.NavChanged,retrying.FrameChanged) as error:
        uncertain=ctx.hotel_sent or ctx.delivered!=sent or ctx._committing or ctx._watch.held.active
        report(ctx,error,code='receipt' if uncertain else 'motion')
        if (uncertain or ctx.stop.is_set() or ctx._watch.held.channel_failed
                or ctx._watch.release_error is not None or j.broken or j.interposed):
            raise
        ctx.log('原页已变化，撤销未用补点，只认原动作回执')
        return False
    finally:
        clicks.cancel_retry(ctx)
        ctx.hotel_action=ctx.hotel_retrying=None
        ctx._watch.discard()

def stable(ctx,read,*,seconds=5,frames=2,first=None,identity=None,probe=False,transition=False,for_click=False):
    """缺项、转场返回 None 才继续等待。False、0 等是有效读数，不当成缺字。
    多帧核同一业务身份，返回末帧实测结果。唯一同名控件允许平移，临按仍核真实落点。
    """
    def equivalent(left,right):
        if identity is None:
            if isinstance(left,Control) and isinstance(right,Control):
                # 同名唯一控件在两帧内可移动，返回末帧实测目标。临按仍须覆盖真实光标。
                from modules.control.vision import position
                return left.text==right.text and position.near(*left.point,*right.point)
            return left==right
        return left is not None and right is not None and identity(left)==identity(right)
    until=time.monotonic()+seconds
    epoch=ctx.focus_epoch
    original_game=ctx.game
    # 可把本次分派帧已识别的原房状态作为第一帧，缺字或焦点变化照常清空。
    seeded=bool(first is not None and frames==2 and getattr(ctx,'hotel_dispatch_epoch',None)==epoch)
    count=1 if seeded else 0
    last=first if seeded else None
    # 第六局结算在失焦中等待了 98 秒。看护已实际松键的暂停时间不耗费读数时限。
    # 保留控制器本次运行的绝对截止，切回后丢弃旧计数，只为新鲜帧恢复余量。
    waited=ctx.focus_waited
    # 当前分派的局部检查若超过约一秒仍没有目标，再认一次实际页面。切页不等旧动作的整段超时。
    # 不在按住、提交或失焦时插入判页。只读工具和独立单步没有分派上下文，仍按原规则运行。
    next_page=time.monotonic()+.9
    next_retry=time.monotonic()+NAV_RESPONSE
    signal_key=None
    stage=getattr(read,'__qualname__',type(read).__name__)
    # 短探测可能连一次识读都来不及。确实要求两帧时，首帧已对就给一次真实复核机会，
    # 不让 0.55 秒等短预算把已确认的第一帧强制当成缺字；不续静态总时限和输入许可。
    second_until=min(ctx.end,until-seconds+30.)
    extra_used=False
    while True:
        tick=time.monotonic()
        if tick>=until+max(0.,ctx.focus_waited-waited):
            if (frames!=2 or count!=1 or extra_used or tick>=second_until or ctx.hotel_action
                    or ctx._watch.held.active or ctx._committing or ctx.focus_pending.is_set()
                    or ctx.focus_epoch!=epoch):
                break
            extra_used=True
        ctx.check()
        frame=None
        inspected=False
        try:
            frame=ctx.diagnostic_frame(for_click=True) if for_click else ctx.diagnostic_frame()
            now=read(frame)
            if (now is None and getattr(ctx,'hotel_dispatch',None) and time.monotonic()>=next_page
                    and ctx.focus_epoch==epoch):
                from modules.hotel.hotel_pages import intercept
                actual_page=intercept(ctx,frame)
                inspected=True
                next_page=time.monotonic()+.9
        except RuntimeError as error:
            # 只允许项目已识别的过场黑帧重新取图。急停、身份、失焦、风险提示照常向外抛。
            if isinstance(error,desktop.Stopped) or not vision.dark_frame(error):
                raise
            now=None
        # 不允许两次不同焦点代次的单帧拼成一次双帧确认。
        if epoch!=ctx.focus_epoch or ctx.focus_pending.is_set():
            epoch=ctx.focus_epoch
            original_game=ctx.game
            count=0
            last=None
            now=None
            frame=None
        if not probe and now is None and seconds>=1.5 and not ctx._watch.held.active and not ctx.hotel_action:
            # 观察器记录首个异常所用的原帧。动画尚在切页时只观察，不把过场时间记成补点许可。
            from modules.hotel.hotel_pages import read_page
            reference=getattr(ctx,'hotel_dispatch',None)
            j=ctx.journal
            seq=(j.pending_send or j.prior or {}).get('n')
            code=(j.rounds,seq,epoch,stage)
            if (ctx.focus_epoch==epoch and not ctx.focus_pending.is_set() and frame is not None
                    and getattr(ctx,'hotel_missing',None)!=code
                    and (not j.pending or tick>=next_retry)):
                # 明确的同页缺项或稳定入口漏读就在判定帧上报告。刚发出动作的正常载入不冒充故障。
                same=not j.pending and reference and (actual_page if inspected else read_page(ctx,frame))==reference
                # 以取帧时刻判转场。H149 入房的第一帧读完耗时 2.57 秒，不能把它当成两秒后仍未进房。
                entry=not reference and not j.pending and seconds<30 and (not transition or tick>=next_retry)
                # 等转场时先留正常动画时间。仍在原页或本次动作已过宽限才记缺项。
                overdue=j.pending_send and tick>=next_retry and (seconds<30 or retryable_navigation(j.pending))
                if same or entry or overdue:
                    signal_key=ctx.hotel_missing=code
                    clicks.failed(ctx,'read',frame=frame,pending=bool(j.pending),round=j.rounds)
                    ctx.log('旅馆待补读 · '+(reference.kind if reference else ctx.phase)+' · '+stage)
                    # 确定同页、没有转场负担时直接进入公共补读，避免原地重复整段识别。
                    if not j.pending and (seconds<=9 or same and not transition):
                        break
            if (getattr(ctx,'hotel_navigation',None) and tick>=next_retry
                    and frame is not None and retryable_navigation(j.pending) and not j.deferred()):
                next_retry=time.monotonic()+NAV_RESPONSE
                if j.pending!='city_card' and repair_navigation(ctx,observed=frame):
                    count=0
                    last=None
                    continue
        if now is not None:
            count=count+1 if frames==1 or equivalent(now,last) else 1
            if count>=frames:
                return now
        else:
            count=0
        last=now
        ctx.wait(.13)
    # 只在实际观察超时后补证，不给正常动画套入秒级等待。不重复登记已送达动作。
    if not probe and seconds<1.5 and not ctx.hotel_action and not ctx._watch.held.active:
        # 短时动态窗口过期只留原图，不把转镜、贴门和选卡套进十秒等待。
        picture=getattr(ctx,'hotel_judgment_frame',None)
        incidents.signal(ctx,'timeout',frame=picture if picture is not None else desktop._NO_CAPTURE,
                         budget_ms=round(seconds*1000),pending=bool(ctx.journal.pending))
    if not probe and seconds>=1.5 and not ctx.hotel_action and not ctx._watch.held.active:
        pending=getattr(ctx,'journal',None)
        token=(pending.rounds,(pending.pending_send or pending.prior or {}).get('n'),ctx.focus_epoch) if pending else None
        if getattr(ctx,'hotel_read_issue',None)!=token:
            ctx.hotel_read_issue=token
            ctx.hotel_read_try=0
            ctx.hotel_read_stage=None
        if getattr(ctx,'hotel_read_stage',None)!=stage:
            ctx.hotel_read_stage=stage
            if not signal_key or signal_key[:3]!=token:
                picture=getattr(ctx,'hotel_judgment_frame',None)
                clicks.failed(ctx,'read',frame=picture if picture is not None else desktop._NO_CAPTURE,pending=bool(pending and pending.pending))
            ctx.log('旅馆补证 · '+ctx.phase+' · 缺少 '+stage+' · '+('已发送，先查后继' if pending and pending.pending_send else '只补读'))
        if pending and pending.pending!='city_card':
            repair_navigation(ctx)
        while getattr(ctx,'hotel_read_try',0)<retrying.MAX_RETRIES:
            ctx.hotel_read_try=getattr(ctx,'hotel_read_try',0)+1
            if not retrying.wait_retry(ctx,ctx.hotel_read_try,deadline=ctx.end,report=False):
                break
            # 补证和首轮共用业务身份比较，任一帧缺项都不能把前一次的位置带到下一轮。
            previous=None
            for i in range(frames):
                ctx.check()
                try:
                    fresh=ctx.diagnostic_frame(for_click=True) if for_click else ctx.diagnostic_frame()
                    if epoch!=ctx.focus_epoch:
                        from modules.control import screen_guard
                        if not ctx.same_read_scope(original_game,epoch):
                            raise screen_guard.NavChanged('旅馆补证期间窗口变化')
                        epoch,original_game=ctx.focus_epoch,ctx.game
                        break
                    value=read(fresh)
                except RuntimeError as error:
                    if isinstance(error,desktop.Stopped) or not vision.dark_frame(error):
                        raise
                    break
                if ctx.focus_pending.is_set() or epoch!=ctx.focus_epoch:
                    break
                if value is None:
                    if getattr(ctx,'hotel_dispatch',None):
                        from modules.hotel.hotel_pages import intercept
                        intercept(ctx,fresh)
                    break
                if i and not equivalent(value,previous):
                    break
                if i+1==frames:
                    return value
                previous=value
    return None

def click(ctx,name,check,caption,*,detail=''):
    """只对控制器证实尚未发出的导航重新核实，沿用公共五轮补证上限。原有选择和落点语义不变。"""
    return retry_unsent(ctx,name,lambda:_click(ctx,name,check,caption,detail))

def click_displayed(ctx,name,check,caption,frame,*,detail=''):
    """复用本次分派已读清的层级或阵容原图，复用范围仅为第一次定位。实际按下仍看新帧。"""
    epoch=ctx.focus_epoch
    point=None
    if (frame is not None and frame is getattr(ctx,'hotel_last_frame',None)
            and epoch==getattr(ctx,'hotel_dispatch_epoch',None) and not ctx.focus_pending.is_set()
            and frame is ctx._frame and ctx.frame_epoch==ctx.hotel_read_epoch==epoch):
        # 本次分派的定位沿用同一张图，按下前仍核实原目标。
        point=check(frame)
        if point is not None:
            ctx.log('复用当前页定位 · '+name+' · 临按仍取新图')
    return send_located(ctx,name,check,caption,detail,point,epoch)


def click_located(ctx,name,check,caption,detail,point,epoch):
    """仅在预览末端两帧已定位登记按钮后使用。点位不产生授权，任何重试都须重新定位。"""
    insist(name=='start' and not ctx.journal.active and not ctx.journal.pending and bool(detail),
           '登记前队伍或原局不符')
    return send_located(ctx,name,check,caption,detail,point,epoch)


def send_located(ctx,name,check,caption,detail,point,epoch):
    """仅首个未发意图可用同次定位结果，临按重核。重定位必须丢弃旧坐标。"""
    first=True
    def send():
        """首次且同焦点可复用刚核实的位置，按下前仍调用 check 在新帧核对内容。"""
        nonlocal first
        known=point if first and ctx.focus_epoch==epoch and not ctx.focus_pending.is_set() else None
        first=False
        return _click(ctx,name,check,caption,detail,point=known)
    return retry_unsent(ctx,name,send)

def click_after(ctx,previous,result,name,check,caption,*,detail='',visible=None):
    """在一组双帧证据上结清预选并定位确认键。未见目标返回假，发送失败保留真实的前一笔状态。"""
    j=ctx.journal
    insist(j.pending==previous and j.pending_send and j.origin(previous),'没有可结清的原预选')
    epoch=ctx.focus_epoch
    # 分派帧只负责核实当前预选。确认另取实测画面，未见亮边前不能把缓存当作已选中。
    initial=check(visible) if visible is not None and getattr(ctx,'hotel_dispatch_epoch',None)==epoch else None
    point=initial or stable(ctx,check,seconds=1.05,frames=1)
    if point is None or epoch!=ctx.focus_epoch:
        incidents.signal(ctx,'read',frame=getattr(ctx,'hotel_last_frame',None),pending=True)
        return False
    confirm(ctx,previous,result)
    # 刚才已经定位本卡同一确认控件。仍在新帧核全文、价格、亮边及真实落点，省一次中间定位。
    send_located(ctx,name,check,caption,detail,point,epoch)
    return True

def retry_unsent(ctx,name,send,*,route=None):
    """只给尚未发出的临按重新取证。已发的业务选择和购买由实际后继结清。"""
    from modules.control import screen_guard
    epoch=ctx.focus_epoch
    game=ctx.game
    for attempt in range(retrying.MAX_RETRIES+1):
        ctx.check()
        j=ctx.journal
        seq=j.seq
        before=ctx.delivered
        try:
            return send()
        except (screen_guard.NavChanged,retrying.FrameChanged) as exc:
            if (clicks.delivery_unknown(ctx) or j.broken or j.interposed or ctx._committing or ctx._watch.held.active or ctx.stop.is_set()
                    or ctx._watch.held.channel_failed or ctx._watch.release_error is not None):
                report(ctx,exc,code='blocked')
                raise
            only_evidence=j.seq==seq+1 and j.history[-1]['state']=='旁列补全'
            if ctx.delivered!=before or j.pending or (j.seq>seq and not only_evidence and (j.last['state']!='未发' or j.last['step']!=name)):
                report(ctx,exc,code='receipt')
                raise
            report(ctx,exc,code='motion')
            ctx._watch.discard()
            if ctx.focus_epoch!=epoch:
                # 已登记未发或尚未准备，才可从原窗重新开始。已发动作仍由原来的回执路径处理。
                if not retrying.can_relocate_unsent(ctx,game,epoch,before) or not ctx.hotel_window_ok():
                    raise
                if getattr(ctx,'hotel_dispatch',None):
                    from modules.hotel.hotel_pages import Switched
                    raise Switched('原窗恢复，未发动作重新判页') from exc
                if name not in MENU_ONLY|DURING_LOOKUP:
                    raise
                # 菜单无分流器，下一轮 send 会在 diagnostic_frame 清旧定位并按新画面找目标。
                game,epoch=ctx.game,ctx.focus_epoch
                ctx.log('原窗恢复 · '+name+' 明确未发，按新画面重新定位')
            # 人物惯性越过事件交互圈，F 在临按前消失。已留原帧并立即复核过，
            # 两次均明确未发时直接恢复本房定位，不对过时的交互距离再等一轮 1/2/3/4 秒。
            if (route is not None and getattr(route,'blocked',None)=='末房交互已亮'
                    and isinstance(exc,screen_guard.NavChanged) and j.active):
                from modules.hotel.hotel_pages import Switched
                ctx.note('末房已见交互 · 未发前进，直接重新识别退房或礼盒')
                raise Switched('末房交互待分派') from exc
            if (name=='checkout' and j.active and not j.issued(name)
                    and isinstance(exc,screen_guard.NavChanged)):
                # 角色松开前进后略有滑动，退房行消失。只对已证实未发的 F 交回寻门。
                from modules.hotel.hotel_pages import Switched
                ctx.note('退房 F 未发 · 回看当前交互和门框，不原地重复等旧提示')
                raise Switched('重定位退房交互') from exc
            if (name=='incentive_open' and j.active and attempt>=1
                    and isinstance(exc,screen_guard.NavChanged)):
                # F 还没送达，重读后已不在礼盒范围。继续等同一行不会改变距离，回当前房重新定位。
                from modules.hotel.hotel_pages import Switched
                ctx.note('住宿激励 F 未发 · 交互行已变化，按本房新画面重新定位')
                raise Switched('住宿激励重新定位') from exc
            # 事件 F 已消失且确认未发，重新按当前距离调度；仍在原位重核同一个空键没有收益。
            if ((name=='open_event' or name=='event_step' and attempt>=1)
                    and isinstance(exc,screen_guard.NavChanged)
                    and getattr(getattr(ctx,'hotel_dispatch',None),'kind',None)=='事件'):
                from modules.hotel.hotel_pages import Switched
                ctx.log('事件距离已变 · 未发 '+name+'，立即按本房新标志重定位')
                raise Switched('当前事件需重新靠近') from exc
            if (name=='bag_open' and attempt>=1 and j.active and isinstance(exc,screen_guard.NavChanged)
                    and getattr(getattr(ctx,'hotel_dispatch',None),'kind',None)=='门'):
                # 上方已确认未送达、没有待核，且公共纠错已重取新帧。不能为可选配装卡在原地。
                from modules.hotel.hotel_inventory import postpone_bag
                from modules.hotel.hotel_pages import Switched
                postpone_bag(ctx,ctx.hotel_dispatch.room)
                raise Switched('未发的背包操作延后，重看当前场景') from exc
            # 同一 F 行在临按时已明确两次未发。交还本房换角度实读，不嵌套两轮延迟。
            # 有送达痕迹的动作已在上面交回查收。仅限走到柜台和免费果盘，购买、消费不走此路。
            if (name.startswith(('shop_open_','fruit_')) and attempt>=1 and j.active and j.prior
                    and isinstance(exc,screen_guard.NavChanged)
                    and getattr(getattr(ctx,'hotel_dispatch',None),'kind',None)=='门'):
                from modules.hotel.hotel_pages import Switched
                idx=ctx.hotel_dispatch.room
                if idx and (name=='shop_open_'+str(idx) or name.startswith('fruit_'+str(idx)+'_')):
                    ctx.hotel_service_relocate=(j.begin,idx,j.prior['n'],ctx.focus_epoch)
                    ctx.note('同房交互未发 · 切回补给定位，重新确认实际服务行')
                    raise Switched('重读本房服务') from exc
            # 门口已隔新帧重定位仍未迈步，及时交给上层换视角和脱困，不能在同一张墙前叠乘四轮等待。
            if (name.startswith('walk_') and name.endswith('_住宿激励') and j.active
                    and isinstance(exc,screen_guard.NavChanged) and getattr(ctx,'hotel_dispatch',None)):
                # 末步未发时 F 常已亮起。回当前页优先查交互，比重新执行同一段前进更早看到后继。
                from modules.hotel.hotel_pages import Switched
                ctx.note('礼物靠近条件变化 · 未发前进，按当前交互行继续')
                raise Switched('重定位奖励交互') from exc
            if (name.startswith('side_') and name.endswith('_光幕靠近') and j.active
                    and isinstance(exc,screen_guard.NavChanged)
                    and getattr(getattr(ctx,'hotel_dispatch',None),'kind',None)=='门'):
                # 已经留证且确认未按下。远景变化后重试原坐标只会原地等待，交还选门重新找门牌。
                from modules.hotel.hotel_pages import Switched
                ctx.hotel_far_relocate=(j.rounds,ctx.hotel_dispatch.room,ctx.focus_epoch)
                ctx.note('光幕变化 · 未发前进，改用本房门牌继续搜索')
                raise Switched('远景失效，换门牌重定位') from exc
            if name.startswith('walk_') and attempt>=1 and isinstance(exc,screen_guard.NavChanged):
                raise
            if not retrying.wait_retry(ctx,attempt+1,deadline=ctx.end,report=False):
                raise
            ctx.note('未发出，重新核对 '+name+' · '+type(exc).__name__+' · '+str(exc)[:95])

def _click(ctx,name,check,caption,detail,*,point=None):
    """定位当前目标并发送一次，由业务后继决定是否补点。"""
    j=ctx.journal
    insist(j.pending is None,'已发步骤待核实，禁止重复提交')
    ctx.note(caption)
    ordinary=retryable_navigation(name)
    if point is None:
        # 免费卡预选前已用整组三列选出唯一目标。本次定位只补一帧，随后看护仍逐次核对同一列。
        preselect=name.startswith(('pick_','bless_','relic_')) and not name.startswith('relic_accept_')
        # 已有完整卡面或整组事件选项时，单次缺字交还页面分派，不再困在五秒定位循环里。
        local=preselect or name=='settle' or name.startswith(('answer_','reshape_','evo_pick_'))
        seconds=30 if preselect or name.startswith(('accept_','equip_','relic_accept_')) else .85 if local else 5
        point=stable(ctx,check,seconds=seconds,frames=1,transition=name in ('city_card','city_tab'),
                     for_click=ordinary)
    insist(point is not None and ctx.hotel_window_ok(),'未找到原窗口目标')
    fill=name.startswith(('equip_','accept_','relic_accept_')) and '旁列待核' in detail
    if fill:
        # 分流帧没读齐的旁卡，可能在已核亮的确认定位帧才出现。提交前保存，绝不在看护内另发输入。
        from modules.hotel.hotel_rewards import refine_confirmation
        detail=refine_confirmation(ctx,name,detail,ctx.hotel_last_frame)
    ctx.phase='hotel_'+name
    action=Action.located(name,check,point)
    ctx.hotel_action=action
    try:
        # 同一件货、免费卡或登记末页刚完成定位时直接把原判定帧交给看护。
        # 普通切页用上面已定位的按钮。只有后继没出现时才重新识别原页。
        current=getattr(ctx,'hotel_last_frame',None)
        reuse=(ordinary or name.startswith(('rematch_','pick_','equip_','bless_','accept_','relic_','goods_','buy_','till_','reshape_','join_'))
               or name in ('start','settle','incentive_close','team','browse_lock'))
        if reuse and current is not None and ctx.hotel_read_epoch==ctx.focus_epoch and ctx.can_reuse(current):
            fresh=current
        else:
            fresh=ctx._fresh_frame()
            validate(ctx,fresh)
        if fill and '旁列待核' in detail:
            detail=refine_confirmation(ctx,name,detail,fresh)
        # 打开待办和旅馆卡片时已读出唯一目标，等待后继失败才重新读原页。
        if name=='city_item':
            source='主菜单'
        elif name=='city_card' and action.caption:
            source=action.caption
        else:
            source=navigation_source(name,fresh) if ordinary else None
        with submission(ctx,name,detail):
            ctx.click(*action.point)
        ctx.hotel_click_id=(name,j.pending_send['n'],ctx.delivered)
        # 只对可证明仍在同一入口的可逆导航保留本次意图，不存跨会话点击许可。
        remember_navigation(ctx,name,check,source)
        if name.startswith(('till_','bonus_','notice_close')):
            # 单步入口主动关闭后，主分派即使又见同一张退场提示也不能补点。
            from modules.hotel.hotel_pages import remember_blank
            remember_blank(ctx,fresh)
        ctx.log('已发送 '+name+'，等待页面回读')
    finally:
        ctx.hotel_action=None

def confirm(ctx,name,page,*,counter_room=None):
    """确认原窗口和本次运行仍有效，在业务层核实后继页后结清本步。"""
    insist(ctx.hotel_window_ok(),'回读时原窗口异常，保留原步骤')
    j=ctx.journal
    insist(j.pending==name and j.pending_send,'缺少原送达记录')
    frame=getattr(ctx,'hotel_last_frame',None)
    scope=getattr(ctx,'hotel_delivery_scope',None)
    if scope and scope[:2]==(name,j.pending_send['n']):
        _,_,game,epoch,owner=scope
        # 实战直接取业务帧。同窗平移后的进战确认不再强求额外取一张诊断图。
        encounter=vars(ctx).get('hotel_encounter')
        combat_read=(encounter and j.active and encounter.entered==j.begin and frame is not None
                     and frame is ctx._frame and ctx.frame_epoch==ctx.focus_epoch
                     and name.startswith(('rematch_','fight_','walk_','back_','side_','zone_'))
                     and page in (f'第{encounter.index}房 · 已进入战斗',f'穿门直接开战 · 第{encounter.index}房待战后复核'))
        insist(ctx._menu_owner==owner and ctx.same_window_after_shift(game,epoch) and
               (epoch==ctx.focus_epoch or frame is not None and ctx.hotel_read_epoch==ctx.focus_epoch or combat_read),
               '原操作的窗口或账号发生变化，保留回执')
    elif j.pending_send['n']<=j.loaded:
        # 只允许本人本次续订实际找回的那笔挂起原单。没有本次同档续订记录不借旧动作。
        receipt=j.receipt('city_rejoin')
        if name=='start' and j.continuing and vars(ctx).get('hotel_resuming_start'):
            from modules.hotel.hotel_routes import active_goal
            from modules.hotel.hotel_pages import offer_title
            from modules.hotel.hotel_city import choice_here
            insist(ctx.hotel_resuming_start==(j.begin,j.loaded,j.pending_send['n'])
                   and j.start_sent() and j.origin('start') is j.entry and frame is not None
                   and ctx.hotel_read_epoch==ctx.focus_epoch and offer_title(frame)=='催化剂' and choice_here(frame)
                   and page==active_goal(j).name+' · 已核实开局免费催化剂','未核到原登记后的免费选卡')
            ctx.hotel_resuming_start=None
        elif name.startswith('fight_') and j.continuing and vars(ctx).get('hotel_resuming_glass'):
            # Encounter.tick 只有在本帧已核真实动态战斗后才确认。接回的那笔仍按原沙漏编号结清。
            from modules.hotel.hotel_recheck import allowed_key
            marker=ctx.hotel_resuming_glass
            source=j.origin(name)
            idx=marker[3]
            encounter=vars(ctx).get('hotel_encounter')
            insist(marker[:3]==(j.begin,j.loaded,j.pending_send['n']) and name=='fight_'+str(idx)
                   and source and source['n']+1==j.pending_send['n'] and allowed_key(name,source)=='interact'
                   and encounter and encounter.index==idx and encounter.entered==j.begin
                   and frame is not None and frame is ctx._frame and ctx.frame_epoch==ctx.focus_epoch
                   and page==f'第{idx}房 · 已进入战斗','接回的沙漏与实际进战不符，保留原凭据')
            ctx.hotel_resuming_glass=None
        elif name.startswith('pause_') and j.continuing and vars(ctx).get('hotel_resuming_pause'):
            # 只确认本次已重新找到的同号原房暂停。原 Esc 和再定位都不等于菜单出现。
            marker=ctx.hotel_resuming_pause
            source=j.origin(name)
            insist(source and marker[:3]==(j.begin,j.loaded,j.pending_send['n'])
                   and name=='pause_'+str(marker[3]) and j.pending_send['n']==source['n']+1
                   and frame is not None and ctx.hotel_read_epoch==ctx.focus_epoch
                   and ctx.hotel_dispatch.kind=='暂停' and page=='原房暂停 · '+source['result'],
                   '现场暂停与原局脱困请求不一致')
            ctx.hotel_resuming_pause=None
        elif name=='checkout' and j.continuing and vars(ctx).get('hotel_resuming_checkout'):
            from modules.hotel.hotel_checkout import receipt as checkout_receipt
            proof=j.origin(name)
            marker=ctx.hotel_resuming_checkout
            insist(proof and marker==(j.begin,j.loaded,proof['n']) and j.pending_send['n']==proof['n']+1
                   and frame is not None and ctx.hotel_read_epoch==ctx.focus_epoch,
                   '原局退房送达和当前窗口未对应，不再交互')
            _,rank,rooms=proof['result'].split()
            fields=checkout_receipt(frame,rank,rooms)
            insist(fields and page=='难度 '+rank+' '+rooms+' 结算 '+' '.join(fields),
                   '实际结算与本局待核退房未对应')
            ctx.hotel_resuming_checkout=None
        elif vars(ctx).get('hotel_resuming_counter') and j.continuing and j.pending==name:
            from modules.hotel.hotel_counter import shop_index
            from modules.hotel.hotel_trip import supply_room
            index=shop_index(name)
            marker=ctx.hotel_resuming_counter
            # 原单在柜台业务层核实后才带回房号。购买已核同件实收和扣券，重塑已核原单与新物。
            # 这里仅核接回范围和当前帧，不再按日志措辞筛步骤或重复识别柜台。
            insist(marker==(j.begin,j.loaded,j.pending_send['n'],index) and counter_room==index
                   and supply_room(j,index) and frame is not None and ctx.hotel_read_epoch==ctx.focus_epoch,
                   '原房补给步骤和当前柜台后继未对应，保留原单')
            ctx.hotel_resuming_counter=None
        elif (vars(ctx).get('hotel_resuming_dialog') and j.continuing and j.pending==name):
            from modules.hotel.hotel_event import event_stage
            # 对白、选项、免费卡和本房出口均由对应处理器验本帧。这里只核原段与送达，不重读题面。
            marker=ctx.hotel_resuming_dialog
            stage=event_stage(j)
            insist(marker==(j.begin,j.loaded,j.pending_send['n'],stage) and frame is not None
                   and ctx.hotel_read_epoch==ctx.focus_epoch and stage,
                   '原事件与本房推进记录不符，不重复推进对白')
            ctx.hotel_resuming_dialog=None
        elif (vars(ctx).get('hotel_resuming_walk') and j.continuing and j.pending==name
              and name.startswith(('walk_','side_','back_'))):
            from modules.hotel.hotel_room import location,exit_status
            from modules.hotel.hotel_doors import FIGHTS
            index=int(name.split('_',2)[1])
            marker=ctx.hotel_resuming_walk
            direct=(name.split('_',2)[2] in FIGHTS and page==f'穿门直接开战 · 第{index+1}房待战后复核')
            # 进战后角标已变成小地图，Encounter.tick 已核动态战斗，禁止强求重复显示探索分数。
            current=location(frame) if frame is not None and not direct else None
            from modules.hotel.hotel_checkout import registered_exit
            end=name.endswith(('_退房离店','_住宿激励'))
            from modules.hotel.hotel_reward_route import room_site
            locate=room_site if name.endswith('_住宿激励') else registered_exit
            guide='选门' if current and current[2]!=current[3] else '结算'
            expected=(f'第{index}房{guide}指引仍在 · 激励未交互' if name.endswith('_住宿激励') else
                      '末房后移后结算指引仍在' if name.startswith('back_') else '末房步行后结算指引仍在')
            arrival=(current and current[2]==index+1 and page==f'步行后第{index+1}房，已换房')
            same_site=(current and (marker[3]==current or arrival and marker[3]==(*current[:2],index,current[3])))
            insist(marker[:3]==(j.begin,j.loaded,j.pending_send['n']) and frame is not None
                   and ((direct and ctx.frame_epoch==ctx.focus_epoch and marker[3][2] in (index,index+1)
                         and index<marker[3][3])
                        or (same_site and ctx.hotel_read_epoch==ctx.focus_epoch and
                            ((end and current[2]==index and locate(ctx,frame)==current and page==expected)
                             or (not end and current[2]==index and page==f'步行后第{index}房，仍在选门'
                                 and exit_status(frame,numbers=False))
                             or not end and arrival))),
                   '原局行走和现场房号未对应，不重发原移动')
            ctx.hotel_resuming_walk=None
        elif (vars(ctx).get('hotel_resuming_fruit') and j.continuing and j.pending==name
              and name.startswith('fruit_')):
            from modules.hotel.hotel_room import location
            from modules.hotel.hotel_shop import service_life,service
            current=location(frame) if frame is not None else None
            life=service_life(frame) if current else None
            insist(current and life and ctx.hotel_read_epoch==ctx.focus_epoch
                   and ctx.hotel_resuming_fruit==(j.begin,j.loaded,j.pending_send['n'],current)
                   and life[0]==life[1] and ((service(frame)!='恢复生命值'
                   and page==f'已回满 {life[0]}/{life[1]}，果盘提示退出') or
                   name.endswith('_100') and page=='原为满血，提示仍在，不假定果盘已消耗'),
                   '未得到本房真实的满血与交互后继')
            ctx.hotel_resuming_fruit=None
        elif (vars(ctx).get('hotel_resuming_room') and j.continuing and j.pending==name):
            from modules.hotel.hotel_event import gain_exit
            from modules.hotel.hotel_pages import GAIN_STEPS
            marker=ctx.hotel_resuming_room
            result=gain_exit(j,frame,numbers=False) if frame is not None else None
            insist(marker[:2]==(j.begin,j.loaded) and name.startswith(GAIN_STEPS)
                   and result and result[0]==marker[2][2] and ctx.hotel_read_epoch==ctx.focus_epoch
                   and page.startswith('免费增益后第'+str(result[0])+'房选门 '),
                   '原单尚无本房选门证据，保留原进度')
        elif (vars(ctx).get('hotel_choice_here') and j.continuing and j.selected_send() is j.pending_send
                and j.selected_source() and j.pending==name):
            from modules.hotel.hotel_rewards import verified_selection
            insist(frame is not None and ctx.hotel_read_epoch==ctx.focus_epoch and verified_selection(ctx,frame),
                   '原预选未与实见三列和高亮对应，未继续确认')
        elif name=='city_rejoin':
            from modules.hotel.hotel_rewards import verified_selection,reset_selection
            insist(j.continuing and j.rejoin_for_pick() is j.pending_send and frame is not None
                   and ctx.hotel_read_epoch==ctx.focus_epoch and (
                       page=='续订已见原三列与唯一选中 · '+str(j.deferred_pick['n']) and verified_selection(ctx,frame)
                       or page=='续订已见原三列且选择重置 · '+str(j.deferred_pick['n']) and reset_selection(ctx,frame)),
                   '旧续订尚未实见原三列及选中状态，不重复续订')
        else:
            insist(j.continuing and receipt and receipt['n']>j.loaded and (
                   j.start_sent() or j.selected_source() or j.received_close()),
                   '跨次核单缺少本次同号续订凭据')
    else:
        insist(False,'本次原动作缺少窗口和送达凭据，保留待核')
    if frame is not None and getattr(ctx,'hotel_click_id',None)==(name,j.pending_send['n'],ctx.delivered):
        if not clicks.confirm(ctx,frame=frame):
            # 已有独立的真实后继，公共追踪未绑定时只注销补点，不能反推未送达。
            incidents.signal(ctx,'receipt',frame=frame,pending=True,can_repeat=False)
            clicks.cancel_retry(ctx)
            ctx.log('旅馆实际后继已核实，公共点击跟踪未匹配，不补发')
        ctx.hotel_click_id=None
    ctx.hotel_navigation=ctx.hotel_delivery_scope=None
    j.record('确认',name,page)
    ctx.note('已核实 '+page)

def press(ctx,name,check,key='interact',duration=.06,*,detail=''):
    """键帽闪动时仅重取同一按键的证据，不补发已送出的 F。"""
    return retry_unsent(ctx,name,lambda:_press(ctx,name,check,key,duration,detail=detail))

def follow_door(ctx,name,track):
    """用已核实的单个门牌托管一次前进。途中只允许同目标微调和主动松手。"""
    from modules.hotel.hotel_motion import Route
    insist(type(track) is Route and name=='walk_'+str(track.index)+'_'+track.door.name,'巡路目标异常')
    return retry_unsent(ctx,name,lambda:_press(ctx,name,track.ready,'forward',.06,route=track),route=track)

def _press(ctx,name,check,key,duration,*,route=None,detail=''):
    """只向已核实的交互或短移位置发一个指定键，提交前做持久记录，禁止根据耗时补按。"""
    j=ctx.journal
    welcome=(key,name) in (('esc','lobby_exit'),('interact','city_f'))
    if (key,name)==('esc','weekly_back'):
        # 旧样式没有档位栏。本人从原周报启动已由现场交接核页，临按仍查新图的周报与遮挡。
        onsite=(getattr(ctx,'hotel_weekly_page',None)=='周报' and ctx.hotel_weekly
                and not j.active and not j.deferred() and not j.interposed and not j.pending)
        welcome=bool(onsite or j.prior and j.prior['step']=='city_f' and j.prior['n']>j.loaded
                     and j.prior['result']=='旅馆每周报酬')
        insist(welcome,'只允许从本次到达的每周报酬返回')
    insist(j.pending is None and (j.active or welcome),'尚未确认上一动作或未登记当前局')
    insist((welcome or key in ('interact','forward','backward','left','right','esc','hotel_bag','hotel_walk')) and .04<=duration<=1.25,'按键范围异常')
    insist(ctx.hotel_window_ok(),'交互时原窗口异常')
    ctx.phase='hotel_'+name
    ctx.hotel_action=Action(name,check,None,desktop.KEYS[key])
    try:
        # 走近前的原控制器新帧可能已看见退房行。只复用相同、未失效的业务帧作初判。
        # 观察图与持键图不能顶替。受控输入仍须在临按另取新帧并完整复核。
        current=getattr(ctx,'hotel_last_frame',None)
        if not (name=='checkout' and key=='interact' and route is None
                and ctx.hotel_read_epoch==ctx.focus_epoch and ctx.can_reuse(current)):
            current=ctx._fresh_frame()
        validate(ctx,current)
        with submission(ctx,name,detail,route=route):
            if route is None:
                ctx.key(key,duration)
            else:
                # 仅走向已双帧核实的门使用连续模式，交互、后退及横移仍是独立的限时短按。
                insist(key=='forward' and name.startswith('walk_'),'连续行走只允许前进')
                with held_move(ctx,key,route=route):
                    route.follow()
                    # 找普通门时弱交互令 W 收步。持键只托管停步原图，松键后由公共看护写证。
                    if (route.reason=='交互提示亮起' and route.epoch==ctx.focus_epoch and not ctx.stop.is_set()
                            and route.door.name not in ('退房离店','商店服务','恢复生命值')):
                        ctx._watch.note_block('motion',ctx.hotel_last_frame,pending=True,target_valid=False)
        if route is not None:
            ctx._watch.flush_scene()
            ctx.log(route.report())
            # 只在松键后写固定字段，明确区分整段持键、实际多走的时间和换房回执。
            from modules.recovery import run_trace
            run_trace.event(ctx,'流程',{'检查结果':f'巡路松键 第{route.index}房 · {route.reason}',
                            '实际耗时毫秒':round(route.elapsed*1000),
                            '具体阶段':f'门槛续行 {round(getattr(route,"door_extra",0.)*1000)} 毫秒，'
                                       f'校向续行 {round(getattr(route,"adjust_extra",0.)*1000)} 毫秒，'
                                       f'单次峰值 取图 {round(route.capture_peak*1000)} 毫秒，'
                                       f'门标 {round(route.icon_peak*1000)} 毫秒，校向 {round(route.steer_peak*1000)} 毫秒',
                            '读帧数':route.frames})
        ctx.log('按键已发出 '+name)
    finally:
        ctx.hotel_action=None
