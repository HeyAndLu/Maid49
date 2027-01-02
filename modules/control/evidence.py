"""页面证据、阶段与撤销原因。此文件没有任何输入接口。"""
from dataclasses import dataclass
import numpy as np
from modules.control.vision import vision


COMBAT=frozenset(("battle","hero_fight","gear_fight"))


def entering(ctx):
    """已登录标题和断线返回各自有一条限次重读路径。仅检查上下文，不据此点击。"""
    return bool(ctx.phase=="enter" and ("_reentry_epoch" in vars(ctx) or vars(ctx).get("_city_series")
                or ctx.task_id=="preflight" and "_title_cursor" in vars(ctx)))


class OrderChanged(RuntimeError):
    """按下之前发现咖啡订单移位。丢弃旧证据，只重读页面，不重复已经发出的动作。"""


class BrewMoving(OrderChanged):
    """计时指针偏离或刻度短暂模糊。只在按键尚未发出时丢弃证据，回到当前步骤重读。"""


class CombatChanged(RuntimeError):
    """战斗已建立但按下前目标消失。只撤销未发出的动作，下一帧交回原战斗识别器。"""


class SkillDimmed(CombatChanged):
    """仅指同槽短按 E/Q 的明确亮转暗，沿用原撤权和策略回退，不代表本招已经发送。"""
    def __init__(self,action):
        self.action=action
        self.reason="临按 E 图标已暗" if action=="skill" else "临按 Q 绝技环已暗"
        super().__init__(self.reason)

    def current(self,ctx,frame,now):
        """只在原指令仍有效、临按新图未换且尚未托管按键时，按正常战斗变化记录。"""
        watch=getattr(ctx,"_watch",None)
        proof=getattr(watch,"proof",None)
        return (isinstance(proof,CombatProof) and proof.bound(ctx,now)
                and self.action in ("skill","ultimate") and proof.intent[1]==self.action
                and frame is not None and frame is watch.review_frame and frame is not proof.frame
                and not frame.flags.writeable and watch.ctx is ctx and not vars(ctx).get("_combat_recenter")
                and not ctx.stop.is_set() and not ctx._committing and not watch.held.active and not watch.held.registered
                and not watch.held.channel_failed and watch.release_error is None and not ctx.run_record.pending)


class DefensePriority(CombatChanged):
    """临按时真实出现化解或闪避。只传递换招意图，不携带图片，不授权按键。"""
    def __init__(self,ctx,cue,at):
        super().__init__('临按防御优先')
        self.cue,self.at=cue,at
        self.game,self.epoch,self.sent=ctx.game,ctx.focus_epoch,ctx.delivered
        self.action=ctx.hotel_action
        self.routed=False

    def current(self,ctx):
        """仅匹配同窗同一未发出进攻，任何送达歧义或失焦均按原故障留证。"""
        return (ctx.task_id=='hotel' and self.cue in ('dodge','parry') and self.action is not None
                and self.action is ctx.hotel_action and self.action.kind=='实战'
                and self.action.name in ('battle_strike','battle_skill','battle_ultimate')
                and ctx.phase==self.action.phase and ctx.game is self.game and self.epoch==ctx.focus_epoch
                and self.sent==ctx.delivered and not ctx.hotel_sent and not ctx._committing
                and not ctx.focus_pending.is_set() and not ctx.stop.is_set() and not ctx.journal.pending
                and not ctx._watch.held.active and not ctx._watch.held.channel_failed
                and ctx._watch.release_error is None and not ctx.journal.broken)


class SeekChanged(RuntimeError):
    """寻路标记在输入前消失或换位。撤销本次移动意图，交回已有双帧定位循环。"""


class RewardInView(SeekChanged):
    """普通本或周本转镜已有明确进展。只停止本次转镜，不能凭此继续走动或交互。"""


class SeekRefocus(SeekChanged):
    """尚未移动就被切窗或人工按键打断，本次不占用定位偏移次数。"""


@dataclass(frozen=True,eq=False)
class Proof:
    """本次动作绑定的阶段、具体帧、类型以及实际识别出的唯一落点或空值。"""
    phase:str
    frame:np.ndarray
    kind:str
    target:tuple|None=None
    # 局内教学和说明单独约束文字与位置，不允许拿它们替代精力或行程的消费目标。
    control:vision.Label|None=None


@dataclass(frozen=True,eq=False,kw_only=True)
class CombatProof(Proof):
    """一次实战决定只属于原阅读器、原帧和原按键。末次核对只访问内存，不能借设置页续签。"""
    binding:tuple
    intent:tuple
    game:object
    epoch:int
    sent:int
    code:int
    until:float

    def bound(self,ctx,now):
        return (ctx.phase==self.phase and self.phase in COMBAT and self.kind=="实战"
                and self.binding is vars(ctx).get("_combat") and self.binding[0] is self.frame is ctx._frame
                and self.binding[1].accepted is self.frame and self.binding[1].intent is self.intent
                and self.intent[0] is self.frame and not self.binding[1].rejected
                and self.game is ctx.game and self.epoch==ctx.frame_epoch==ctx.focus_epoch
                and self.sent==ctx.delivered and not ctx.focus_pending.is_set() and now<self.until)


class NavChanged(CombatChanged):
    """导航尚未按下时目标变化，仅允许重新定位原按钮。"""


class TransferChanged(NavChanged):
    """地图快速移动尚未按下，交还给同一关卡重新读取名称、按钮和本帧落点。"""


class TitleChanged(NavChanged):
    """登录后的标题在按下前发生变化。沿用导航撤销流程，丢弃本帧和按下许可。"""

    def __init__(self,message,*,button=False):
        """保留变化原因。button 表示已看见开始按钮，此后即使渐暗也不能改为点击空白标题。"""
        super().__init__(message)
        self.button=button


class CounterChanged(NavChanged):
    """只在到达咖啡柜台或红藤牌桌且尚未发键时使用。原活动可重新定位，不能重放已发输入。"""


class LessonChanged(CombatChanged):
    """教学翻页动画或人工协同使旧按钮失效。仅用于丢弃本次未发点击。"""


class FrameUnclear(RuntimeError):
    """当前帧没有证明预期控件。只有按下前的同目标复查可以短暂补读，不能代替授权或输入。"""


def _require(value):
    """缺少任一必要条件就拒绝该帧。保留独立类型供尚未发出输入的同目标复查。"""
    if not value:
        raise FrameUnclear("未核实当前操作界面或动作已过期")


def _overlay(page):
    """专用确认页先核对明确的业务提示，其他页面共用中心弹窗的否决检查。"""
    return page.blocking_notice()
