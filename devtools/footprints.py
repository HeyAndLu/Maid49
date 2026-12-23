"""城中漫游五档足迹的只读判定。只分析国服 1080p 待办页左栏，绝不向游戏发输入。"""
from dataclasses import dataclass

import cv2

import routine
import vision
from devtools import field


# 本机国服五档礼物中心 x=328。实测按 20、40、60、80、100 分从下往上排列。
LEVELS=((20,688),(40,602),(60,516),(80,429),(100,342))
# 顺序与礼物中心完全一致，最终验收要求每一档都有勾，不能仅检查个数。
TARGETS=tuple(level for level,_ in LEVELS)
# GOAL 只表示末档门槛。总分按左下实读数字的三位宽度校验，达到末档后仍可继续累积。
GOAL=TARGETS[-1]
MAX_SCORE=999


@dataclass(frozen=True)
class Meter:
    """由总分、漫游页签和五档图案确认的分数、已领档位和亮灯档位。"""
    score:int
    opened:tuple
    ready:tuple

    @property
    def complete(self):
        """仅当总分达到五档上限、五处对勾完整且没有红点时返回真。"""
        return self.score>=GOAL and self.opened==TARGETS and not self.ready

    def describe(self):
        """给界面和日志同一份实测结果。缺分和满分漏领分别提示，绝不推算到账。"""
        title=f"活跃 {self.score} · 足迹已领 {len(self.opened)}/{len(TARGETS)}"
        if self.complete:
            return title+" · 五档已核实"
        if self.score<GOAL:
            return title+f" · 还差 {GOAL-self.score} 分"
        return title+" · 奖励待核对"

    def button(self):
        """每次只处理最低一档。返回该档中心或空，绝不按列表下标越过已领档。"""
        if self.ready:
            value=self.ready[0]
            return vision.Label(f"足迹{value}",328,dict(LEVELS)[value])


def checked_meter(meter):
    """检查本机账本或分身传回的分数和两组档位，返回原值。未读到的空值由调用方另行处理。"""
    if (type(meter) is not Meter or type(meter.score) is not int or not 0<=meter.score<=MAX_SCORE
            or any(type(row) is not tuple or len(row)>len(TARGETS) or any(type(n) is not int for n in row)
                   for row in (meter.opened,meter.ready))):
        raise ValueError("活跃和足迹记录不符")
    # 已到门槛的礼物须按顺序恰好出现在两组中的一组。不补全漏读、不把分数折算成勾。
    earned=tuple(n for n in TARGETS if n<=meter.score)
    if (meter.opened!=tuple(n for n in earned if n in meter.opened)
            or meter.ready!=tuple(n for n in earned if n not in meter.opened)):
        raise ValueError("活跃和足迹记录不符")
    return meter


def _numbers(frame,page):
    """只读真实总分。五档刻度是固定常量，图案与分数是否对应统一交给 read 判断。"""
    # 左下实机偶尔把装饰读成“.70”或“80.”。只去掉首尾点，不猜改数字。
    totals=[t.text.strip(".。") for t in page.labels if 335<=t.x<=430 and 775<=t.y<=860]
    def score(text):
        """实机可累积到 130 以上。100 是最后一档门槛，显示保留游戏的实际分数。"""
        text=text.strip(".。")
        if text.isascii() and text.isdigit() and 1<=len(text)<=len(str(MAX_SCORE)):
            return int(text)
        return None
    if len(totals)==1 and (value:=score(totals[0])) is not None:
        return value
    # 标准 1080p 总分中心 (375,814)。整页漏字时只补读一次大号数字。
    for text,confidence in vision.words_at(frame,(329,777,421,851)):
        if confidence>=.47:
            return score(text)
    return None


def _light(frame,y):
    """识别指定礼物右上角的正圆红点和亮底。返回亮灯、对勾、锁定或未知。"""
    # 样例 40 分和 100 分的实拍红点约 143 像素，位于 (352, y-20)。色块过大、偏离或多处都忽略。
    tag=frame[y-30:y-9,340:362]
    red=cv2.inRange(tag,(1,2,150),(107,110,255))
    tile=cv2.cvtColor(frame[y-20:y+20,309:347],cv2.COLOR_BGR2GRAY)
    count=cv2.countNonZero(red)
    if count==0:
        if routine.checked(frame,y):
            return "checked"
        # 未解锁礼物的实测均值为 70，亮灯后的图标均值为 185 至 225。
        return "locked" if 24<tile.mean()<103 and tile.std()>8 else None
    if not 85<=count<=198:
        return None
    components,_,stats,centers=cv2.connectedComponentsWithStats(red)
    # 红色外晕在 100 分实机图中偶发 1 个孤立像素，不得形成第二个独立红点。
    large=[i for i in range(1,components) if stats[i,4]>=85]
    if len(large)!=1 or count-stats[large[0],4]>2:
        return None
    cx,cy=centers[large[0]]
    _,_,w,h,_=stats[large[0]]
    if (abs(cx-12)>3 or abs(cy-10)>3 or not (10<=w<=18 and 10<=h<=18 and abs(w-h)<=4)
            or not 145<=tile.mean()<=249 or (tile>156).mean()<.47 or tile.std()<10):
        return None
    return "ready"


def read(frame,page):
    """从同一帧验证五处数字和图标。已解锁的档位必须为红点或对勾，未解锁的必须是暗色。"""
    if (frame.shape!=(1080,1920,3) or not field.target(page,"daily_back")
            or page.has("删除","消耗确认","进入历练","领取奖励","已获得","是否","支付","选择奖励","点击空白")):
        return None
    score=_numbers(frame,page)
    if score is None:
        return None
    opened=[]
    ready=[]
    for level,y in LEVELS:
        state=_light(frame,y)
        if state is None or (state=="locked")!=(level>score):
            return None
        if state=="checked":
            opened.append(level)
        elif state=="ready":
            ready.append(level)
    return Meter(score,tuple(opened),tuple(ready))


def consistent(frame,state):
    """在最后一帧核对五档图案，必须与已读分数和各档状态完全相符。"""
    for value,y in LEVELS:
        expected="checked" if value in state.opened else "ready" if value in state.ready else "locked"
        if _light(frame,y)!=expected:
            return False
    return True
