"""独立旅馆步态回读。先看右下角快捷动作，只有已核实的原房自由行动页才可单独按 Ctrl。"""
from modules.hotel import hotel_layout as layout
from modules.control.vision import position
from modules.hotel import hotel_pointer
import time
from modules.control import desktop
from modules.hotel import hotel_vision as vision
from modules.combat import combat_tool
from modules.hotel.hotel_actions import Action,validate,stable,confirm,press
from modules.hotel.hotel_motion import interaction
from modules.hotel.hotel_room import exit_status
from modules.hotel.hotel_session import insist

# 分身右下 Ctrl 的最后一笔读成右方括号。先看左侧完整动作和键帽，优先在本地换裁边复读。
STEP_BOXES=((1758,1019,1823,1055),(1762,1026,1817,1051),(1770,1021,1818,1052))
CAP_BOXES=((1819,1024,1867,1050),(1815,1019,1871,1055),(1821,1026,1866,1049))

@vision.frame_value
def paired_action(frame):
    """按本帧右下提示读动作与键帽。相邻行的 Ctrl 不得补作步态键。"""
    from collections import Counter
    names=('缓行','奔跑','行走','走路','步行')
    page=layout.expanded(frame,[(1739,1005,1896,1077)])
    caps=[t for t in page.labels if t.bounds and layout.word(t.text).lower() in ('ctrl','ctr]')
          and position.near(t.x,t.y,1843,1037) and t.confidence>=.45]
    labels=[t for t in page.labels if t.bounds and t.text in names
            and position.near(t.x,t.y,1790,1037) and t.confidence>.52]
    if len(caps)>1 or len(labels)>1:
        return None
    if caps and labels:
        a,b=labels[0],caps[0]
        # 按两枚字框的实际行高检查相交，不能因为 Ctrl 字框多包一圈就错过同行。
        overlap=min(a.bounds[3],b.bounds[3])-max(a.bounds[1],b.bounds[1])
        if a.x>=b.x or overlap<.4*min(a.bounds[3]-a.bounds[1],b.bounds[3]-b.bounds[1]):
            return None
        # 唯一实测动作和完整 Ctrl 已在同一行，六次窄框只用于缺字、弱字或 Ctr]。
        if (vision.page_score(a.confidence) and vision.page_score(b.confidence)
                and layout.word(b.text).lower()=='ctrl'):
            return a.text
    # 有一处漏检时，以另一处的实际位移重新截取同排。没读出完整动作和键帽就不作判断。
    step=(int(labels[0].x)-1790,int(labels[0].y)-1037) if labels else None
    cap=(int(caps[0].x)-1843,int(caps[0].y)-1037) if caps else None
    if not step and not cap:
        step=layout.offset(frame,'步态')
        cap=layout.offset(frame,'步态键')
        if step and cap and (1790+step[0]>=1843+cap[0] or abs(step[1]-cap[1])>15):
            return None
    action_boxes=[layout.shifted(box,step or cap or (0,0)) for box in STEP_BOXES]
    key_boxes=[layout.shifted(box,cap or step or (0,0)) for box in CAP_BOXES]
    boxes=action_boxes+key_boxes
    reads=iter(vision.words_at(frame,*(box for box in boxes if box),names=names))
    words=[next(reads) if box else ('',0.) for box in boxes]
    acts=Counter(t for t,q in words[:3] if t in names and vision.page_score(q))
    if labels and acts and set(acts)!={labels[0].text}:
        return None
    keys=[t.lower() for t,q in words[3:] if q>=.45]
    if len(acts)==1:
        action,count=next(iter(acts.items()))
        if count>=2 and 'ctrl' in keys:
            return action
        # 缓存只含这一帧的文字识别，实时锁鼠由调用方在同房核验与临按时独立检查。
        # 最后一竖实机出现 ]。至少两个键帽读数同错、三框同一动作才纠正。
        if (count==3 and keys.count('ctr]')>=2
                and all(t in ('ctrl','ctr]') for t in keys)):
            return action
        # 退出商店看到「奔跑 Ctr]」，某个裁边只读到一次末字。两框动作与三枚其他键帽
        # 同时命中时只纠正这一种尾竖，仍须当前帧处于游戏探索状态。不会把两种相反动作混为一类。
        if (count>=2 and keys and set(keys)=={'ctr]'}
                and all(k in hotel_pointer.labels(frame) for k in hotel_pointer.KEYS[:3])):
            return action
    if (labels and vision.page_score(labels[0].confidence) and caps and caps[0].confidence>.49 and layout.word(caps[0].text).lower()=='ctrl'
            and len(acts)<=1):
        return labels[0].text
    return None


def prompt(frame):
    """切步与恢复只接受已核对过方向的两个提示，其他同义字仅用于估计步长。"""
    action=paired_action(frame)
    return action if action in ('缓行','奔跑') else None
