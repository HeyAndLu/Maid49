"""阶段计划。只收取当前页上有独立通知、明确标为领取的卡片，不触发「前往」或滑动换阶段。"""
from dataclasses import dataclass
import re
import cv2
import numpy as np
import vision
from devtools import city,receipts,menu_recovery


# 1080p 国服实机第一排五张完整卡片的横向中心，最右侧露出的第六张卡片不参与点击。
CENTERS=(236,582,927,1273,1619)
TITLE=(90,30,235,100)


@dataclass(frozen=True)
class Plan:
    """当前进度、可领卡片和未完成说明。卡片以标题及所在列区分，避免列表刷新后重复点击。"""
    done:int
    total:int
    ready:tuple
    remaining:tuple

    def signature(self):
        """标题与列需连续相同，不要求文字中心和置信度逐帧完全一致。"""
        return self.done,self.total,tuple((i,name) for i,name,_ in self.ready),self.remaining

    def summary(self):
        """展示可见项，不把屏幕外卡片算作已领。"""
        items=("。未完成的任务有 "+"、".join(self.remaining)) if self.remaining else ""
        return f"阶段计划 · 已完成 {self.done}/{self.total}，当前可领 {len(self.ready)} 项"+items


def _light(frame,x):
    """识别卡片右侧的独立红色圆点，屏蔽串列、大片插画和文字。"""
    if frame is None:
        return False
    # 国服卡宽约 310。限于边框右上四分之一的窄条，含阶段奖励通知出现的进度行。
    b,g,r=cv2.split(frame[322:471,x+125:x+174].astype(np.int16))
    mask=np.uint8((r>=175)&(r-g>=82)&(r-b>=102))
    _,_,stats,_=cv2.connectedComponentsWithStats(mask)
    dots=[1 for left,top,w,h,n in stats[1:] if 11<=w<=24 and 11<=h<=24 and abs(w-h)<=5
          and 90<=n<=340 and .57*w*h<=n<=.94*w*h and 1<left and left+w<48 and 1<top and top+h<148]
    return len(dots)==1


def _name(page,x):
    """只拼接任务说明区域内一到两行中文，排除卡片奖励、顶部阶段说明与侧边残影。"""
    parts=sorted((t for t in page.labels if abs(x-t.x)<97 and 507<=t.y<=595 and t.confidence>=.62),
                 key=lambda t:t.y)
    if not 1<=len(parts)<=2 or any(not re.search(r"[\u4e00-\u9fff]",t.text) for t in parts):
        return ""
    return "".join(t.text for t in parts)


def read(page,frame):
    """读取物理位置、完成度与卡片信息。任何不完整的领取线索都不能被当作无需领取。"""
    if not page.safe().only(("阶段计划",),TITLE):
        return None
    if page.has("是否","取消","请选择","选择奖励","消耗","重试连接","已获得","放弃","点击空白区域"):
        raise RuntimeError("阶段计划有未处理的提示，未操作")
    # 实机 4/6 的两字短题整页只有 .58。先要求两处高置信长标题，再在原位置双框核实短题。
    if (not page.only(("已完成阶段事项",),(611,128,819,184))
            or not page.only(("完成阶段所有事项即可领取阶段奖励",),(479,174,809,222))):
        return None
    labels=[t for t in page.labels if t.text=="阶段" and 881<t.x<1036 and 68<t.y<138]
    if len(labels)>1:
        return None
    if not labels or labels[0].confidence<.59:
        if frame is None:
            return None
        # 识别器漏回任何一块都应等下一帧，不能把空结果或单框结果当成双框一致。
        titles=vision.words_at(frame,(929,85,993,126),(912,81,1012,130))
        if len(titles)!=2 or not all(t=="阶段" and q>=.64 for t,q in titles):
            return None
    # 实机首阶段为 5/7，其余阶段允许不同总数，只接受独立的单个分数和合理分母。
    count=[t for t in page.labels if 829<=t.x<=906 and 133<=t.y<=209 and "/" in t.text]
    if len(count)!=1 or count[0].confidence<.56 or not re.fullmatch(r"\d{1,2}/\d{1,2}",count[0].text):
        return None
    if count[0].confidence<.65:
        # 样例第二次从菜单打开时 5/7 只有 0.64，两个偏移小框分别为 0.73 和 0.74。
        rows,_=vision.reader().text_recognizer([frame[152:192,824:894],frame[151:193,828:900]])
        if len(rows)!=2 or any(t.strip()!=count[0].text or score<.65 for t,score in rows):
            return None
    done,total=map(int,count[0].text.split("/"))
    if not 0<=done<=total<=20 or total==0:
        return None
    ready=[]
    todo=[]
    # 卡片领取只在 y=844 附近，单列发现两个按钮、短句粘连或中断弹窗一律不点。
    if any("领取" in t.text and t.y>235 and (t.text!="领取" or abs(t.y-844)>28
            or not any(abs(t.x-x)<=34 for x in CENTERS)) for t in page.labels):
        return None
    for i,x in enumerate(CENTERS):
        labels=[t for t in page.labels if abs(t.x-x)<100 and abs(t.y-844)<37 and t.text in ("领取","前往")]
        dot=_light(frame,x)
        if len(labels)>1:
            return None
        text=_name(page,x)
        if labels and labels[0].text=="领取":
            if (not dot or not text or labels[0].confidence<.65 or any(abs(x-t.x)<78 and 434<t.y<493
                    and "/" in t.text and not re.fullmatch(r"([1-9]\d*)/\1",t.text) for t in page.labels)):
                return None
            ready.append((i,text,labels[0]))
        elif dot:
            return None
        elif labels and text:
            todo.append(text)
    if len(ready)>done or len({name for _,name,_ in ready})!=len(ready):
        return None
    return Plan(done,total,tuple(ready),tuple(todo))


def reward_target(ctx,page,frame):
    """核对本次阶段奖励的列、名称、完成数、原位红点和领取按钮，返回仍匹配的唯一标签。"""
    bound=vars(ctx).get("_stage_reward")
    if not bound:
        return None
    column,name,done,total,button=bound
    current=read(page,frame)
    if not current or (current.done,current.total)!=(done,total):
        return None
    return next((target for col,text,target in current.ready
                 if col==column and text==name and button.near(target)),None)


def run(ctx,*,preview=False):
    """从菜单或阶段页开始，处理初次核实可领的可见卡片，再返回菜单。预览不点击任何卡片。"""
    current=menu_recovery.route(ctx,lambda:city.stable(ctx,read,"阶段计划",initial=city.enter(ctx,"stages"),
                                                        heading=("阶段计划",TITLE)))
    initial=current.info
    if preview:
        return initial.summary()+"，未领取"
    ctx.log(initial.summary())
    claimed=set()
    # 初始可领数有上限。后出现的卡片须下次运行重新识别，当前任务不翻页也不切阶段。
    allowed={name for _,name,_ in initial.ready}
    for _ in range(len(allowed)):
        row=next((item for item in current.info.ready if item[1] in allowed-claimed),None)
        if not row:
            break
        i,name,label=row
        now=city.verify(ctx,current,label,read)
        button=next((target for col,text,target in now.info.ready if col==i and text==name),None)
        if not label.near(button):
            raise RuntimeError("阶段奖励位置已改变，未收取")
        ctx.phase="stage_claim"
        ticket=receipts.begin(ctx,"stages")
        ctx.check()
        ctx.claim_attempted=True
        # 收据只记免费任务类别。原卡片列、名称、阶段进度及按钮仅在本次按下前短暂持有。
        ctx._stage_reward=(i,name,now.info.done,now.info.total,button)
        try:
            ctx.click(button.x,button.y)
        finally:
            ctx._stage_reward=None
        claimed.add(name)
        # 发奖弹窗和原卡片的消失缺一不可，不能用同一口令连续点两次。
        current=city.stable(ctx,read,"阶段计划",receipt=True,heading=("阶段计划",TITLE),accept=lambda plan:
            plan.total==initial.total and plan.done>=initial.done and not any(t in claimed for _,t,_ in plan.ready))
        receipts.finish(ctx,ticket)
        ctx.log(f"阶段计划 · 已核对 {len(claimed)} 项")
    city.verify(ctx,current,current.page.only(("阶段计划",),TITLE),read)
    ctx.phase="stage_back"
    ctx.key("esc",.065)
    city.home(ctx)
    return (f"领取 {len(claimed)} 项" if claimed else "当前页无可领卡片，已跳过")+f"，已完成 {current.info.done}/{current.info.total}"
