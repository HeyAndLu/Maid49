"""共用空白关闭。仅看本帧提示，给当前任务返回可复核的空白点，不持有键鼠、窗口或业务进度。"""
from dataclasses import dataclass
import time

# 国服 1080p 实见的两种完整提示。区域只决定复读范围和留白，不限制该处可出现哪种文案。
CAPTIONS=frozenset(('点击空白处关闭','点击空白区域关闭'))
# 普通弹层和自动到账展示共用布局。按提示高度下移约一行，落在空白处，避开物品行。
# 各行先读高命中框，紧邻补框仅作边界纠错。灰字阈值 110 低于首次通关的灰色提示亮度。
ROWS=(((960,925),((870,873,1053,907),(866,872,1054,907),(852,869,1068,910),(856,856,1063,919))),
      ((960,1019),((863,971,1059,1011),(869,976,1051,1009),(855,973,1065,1013))))

@dataclass(frozen=True)
class Hint:
    """某帧命中的原文及空白点。输入前须在独立新帧重新取得完全相同的提示。"""
    caption:str
    point:tuple

    def target(self,frame,probe):
        """给任务看护提供的单次落点。probe 是调用方的当帧识别函数，换字、换行、消失都撤销。"""
        hit=probe(frame)
        if hit and hit.caption==self.caption and hit.contains(self.point):
            return self.point
        return None

    def contains(self,point):
        """仍在本条提示下已复核的留白内部才可沿用光标位置。"""
        return abs(self.point[0]-point[0])<=34 and abs(self.point[1]-point[1])<=5

def locate(frame,words_at,*,min_score=.60):
    """按本帧和局部读字函数返回关闭提示。特殊入口可提高置信度下限，不能降低常用提示的下限。"""
    if frame.shape!=(1080,1920,3):
        return None
    from modules.hotel import hotel_layout as layout
    from modules.hotel.hotel_lobby import page_label
    # 两种文案与两种高度均可能出现，只认实际字界。两个参考区重叠时同一检测只计一次。
    area=(843,856,1077,1017)
    label=page_label(frame,CAPTIONS,area)
    if not label or label.confidence<min_score:
        return None
    l,t,r,b=label.bounds
    # 先在提示下方取原来的 71×11 留白。靠近底缘只缩短与字框的间距，不能把落点夹进文字。
    x,y=int(label.x),min(int(b+14),frame.shape[0]-6)
    if not (0<l<r<1920 and b<=y-5 and 35<=x<=frame.shape[1]-36):
        return None
    # 留白中若有其他文字或明亮按钮图形则不点。边缘截断不能夹回画面内。
    patch=frame[y-5:y+6,x-35:x+36]
    if patch.shape[:2]!=(11,71) or (patch.min(2)>186).mean()>.33:
        return None
    # 透景时即使提示仍在，领奖、确认或其他有字按钮也不能当空白。
    panel=layout.expanded(frame,[area])
    if any(t.bounds and t.confidence>=.5 and t.bounds[0]<x+36 and t.bounds[2]>x-35
           and t.bounds[1]<y+6 and t.bounds[3]>y-5 for t in panel.labels):
        return None
    return Hint(label.text,(x,y))

def bound_target(probe,verify):
    """为单项关闭返回临按复核函数。probe 识别当前提示，verify 只核同一物品或标题，二者都不发输入。"""
    fixed=None
    def target(frame):
        """第一次同时成立后绑定文字和行。后续换字、换行、业务内容不符都不能沿用原点。"""
        nonlocal fixed
        hint=probe(frame)
        if not hint or fixed is not None and fixed.caption!=hint.caption or not verify(frame):
            return None
        fixed=hint
        return hint.point
    return target

@dataclass(frozen=True)
class Recent:
    """保存上一次真实发出的提示、任务阶段及时间。没有图片、业务收据和全局状态。"""
    token:object
    hint:Hint
    when:float
    count:int
    identities:tuple=()

def ready(last,token,hint,identity=None):
    """同一父单只有明确换成另一件完整奖励才可再关，提示行或位置变化不算新奖励。"""
    if hint is None:
        return False
    if not last or last.token!=token:
        return True
    if not identity or not last.identities or identity in last.identities:
        return False
    # 首次获得和额外强化是两种结果。后者已有 Bonus 横幅、独立等级和实物名，
    # 无须因为是同一颗催化剂而等它自行消失。重复的同层仍按原次数防重。
    if identity[0]=='额外强化' and last.identities[-1]==('催化剂',*identity[1:]):
        return True
    return not any(set(identity[1:])&set(old[1:]) for old in last.identities)


def sent(last,token,hint,identity=None):
    """只在实际发出后登记。保留本父单所有已关闭身份，A→B→A 也不能误关两次 A。"""
    same=last and last.token==token
    known=last.identities if same else ()
    return Recent(token,hint,time.monotonic(),last.count+1 if same else 1,
                  known+((identity,) if identity else ()))
