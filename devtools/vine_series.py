"""红藤角色与逐关模式。操作只跨本角色的新关，不包含行程领取或加赛。"""
import time
import re
import unicodedata

import cv2
import vision
from devtools import activities, duel, feedback, field
from engine import vine_ui
from engine.gambit_rules import DECKS

# 展开页和列表页各有两处编号，只有姓名位置准确时才允许姓名补读。
ROLE_NAMES=tuple((number,deck.role) for number,deck in DECKS.items())


def room_id(page,frame):
    """兼容单独读取包厢编号。复用列表的局部证据，若姓名或编号冲突则返回未确认。"""
    state=vine_ui.read_rows(frame,None)
    return state.chapter if vine_ui.same_role(page,state) else 0


# 大厅当前角色展开在左，其他三张竖牌的顶部编号与下方通关进度固定相距约 600 像素。
# 1080p 红蔷薇实测，第二张小牌比两侧低 44 像素。只点竖牌中部，不触碰右下的挑战和解锁位置。
COLUMNS=((1252,746),(1475,790),(1699,746))

# 大厅展开位的两个原有编号框。右侧小牌顶部沿用进度锚点的偏移，内圈各收窄约四像素避开牌框。
_LEFT=((127,294,277,424),(144,302,264,418))
# 左侧姓名沿用 _current 的原位范围，两圈稍微外扩，以容纳不同长度的角色名。
_ROLE_BOXES=((239,358,427,417),(248,364,418,412))
_TOP=tuple((x-80,y-600) for x,y in COLUMNS)
_SIDES=tuple((x-w,y-h,x+w,y+h) for x,y in _TOP for w,h in ((41,35),(37,31)))


def _number(text):
    """解析角色号 text，统一全角数字与边线尾点。不是完整 01 至 06 时返回零。"""
    digits=unicodedata.normalize("NFKC",text).strip()
    match=re.fullmatch(r"(0[1-6])[.。]?",digits)
    return int(match[1]) if match else 0


def _current(page,words):
    """合并 page 中原位姓名、编号及两个左框 words。返回可信角色号、缺字零或读数冲突负一。"""
    ids={key for key,name in ROLE_NAMES if any(a.text==name and a.confidence>=.55
         and 248<=a.x<=417 and 365<a.y<411 for a in page.labels)}
    ids.update(_number(a.text) for a in page.labels if a.confidence>=.55 and 144<=a.x<=264 and 302<=a.y<=418)
    # 清晰框沿用 0.54。阿芙花瓣遮挡时，两个不同框曾同读到约 0.36，低分必须双框一致。
    values=[(_number(t),q) for t,q in words]
    ids.update(n for n,q in values if q>=.54)
    if len(values)==2 and values[0][0]==values[1][0] and min(q for _,q in values)>=.35:
        ids.add(values[0][0])
    ids.discard(0)
    if len(ids)>1:
        return -1
    return next(iter(ids),0)


def _expanded(page,frame,left):
    """合并左侧编号和姓名。缺字只在原位置补读两圈，冲突返回负一，不能用想去的角色填空。"""
    direct=_current(page,left)
    if direct<0:
        return -1
    if direct and any(t.text==DECKS[direct].role and t.confidence>=.65 and
                      248<=t.x<=417 and 365<t.y<411 for t in page.labels):
        return direct
    names={name:key for key,name in ROLE_NAMES}
    pair=vision.words_at(frame,*_ROLE_BOXES)
    hits=[names[t] for t,q in pair if q>=.65 and t in names]
    # 单圈姓名只作否决证据。已有完整读数、不同裁剪间任何冲突都要等新帧。
    if len(set(hits))>1 or direct and any(key!=direct for key in hits):
        return -1
    if not direct and len(hits)==1 and hits[0]!=2:
        # 只有一圈清楚时不能据此切换，更不能在实际姓名为别的角色时借邻牌进入阿芙列表。
        return -1
    if direct or len(hits)!=2:
        return direct
    if any(q>=.35 and _number(t) not in (0,hits[0]) for t,q in left):
        return -1
    return hits[0]


def _afu_columns(page,words):
    """在右边三张牌逐列核对局部 words 和整页 page 的真实编号。仅接受有两处读数支持的 03、04、05。"""
    if len(words)!=len(_SIDES):
        return False
    for index,(x,y) in enumerate(_TOP):
        expected=index+3
        # 每一列内外框和原位整行取二。至少一票来自局部，整页同区即使重复检测也最多计一票。
        # 普通控件的可信线为 0.65。出现其他可辨识编号时先等下一帧，不能用高分压过冲突。
        pair=words[2*index:2*index+2]
        here=[a for a in page.labels if abs(a.x-x)<=41 and abs(a.y-y)<=35 and _number(a.text)]
        if (len(here)>1 or any(_number(a.text)!=expected for a in here)
                or any(q>=.54 and _number(t) not in (0,expected) for t,q in pair)):
            return False
        count=sum(q>=.65 and _number(t)==expected for t,q in pair)
        if count+int(bool(here and here[0].confidence>=.65))<2:
            return False
    return True


def lobby_role(page,frame,wanted):
    """仅在挑战入口已完整核实后调用。按 page、frame 和期望角色 wanted 返回大厅编号及是否借助邻牌。"""
    left=vision.words_at(frame,*_LEFT)
    current=_expanded(page,frame,left)
    three=page.only(tuple(f"已通关{n}/3" for n in range(4)),(1586,970,1773,1020))
    eight=page.only(tuple(f"已通关{n}/8" for n in range(9)),(1586,970,1773,1020))
    # 大号字、姓名或关数相互矛盾，整帧作废。首组八关，其他角色三关，三关本身不能证明是阿芙。
    if current<0 or (current==1 and three) or (current>1 and eight):
        return 0,False
    if current:
        return current,False
    # 左侧无字且确实选了阿芙才允许借邻牌进入列表。已有进度、教学、锁定页和其他角色均不走此路。
    # 原位单个低分框若读成另一角色也先等下一帧，不用期望值覆盖实读。
    if (wanted!=2 or not three or page.has("进行中","进入红藤","知名度","解锁")
            or any(q>=.35 and _number(t) not in (0,2) for t,q in left)):
        return 0,False
    if _afu_columns(page,vision.words_at(frame,*_SIDES)):
        return 2,True
    return 0,False


def unfolding(frame,target):
    """动画期用 frame 的固定小块寻找目标 target 的线索。仅决定是否立即重读整页，不能授权任何点击。"""
    boxes=_LEFT+(_SIDES if target==2 else ())
    words=vision.words_at(frame,*boxes)
    if any(_number(t)==target and q>=.35 for t,q in words[:2]):
        return True
    return target==2 and _afu_columns(vision.Page(()),words[2:])


class LockedRole(RuntimeError):
    """仅代表实读到目标卡下方的锁。未得到条件时不能猜测可解锁或可购买。"""


def requirement(page,frame):
    """识别展开角色的锁定条件。返回实读编号与知名度要求，不把漫游等级当成账号知名度。"""
    if (not vine_ui.lobby_titles(page,frame)
            or page.has("挑战","是否","取消","支付","使用道具") or page.blocking_notice()):
        return None
    # 劳伦实机右下条件中心在 1678,950。动效有时把左框识别成【，仅去掉这一处边框。
    values=[t.text for t in page.labels if 1540<=t.x<=1796 and 923<t.y<978 and t.confidence>=.58]
    condition=r"知名度([0-9]{1,2})级且通关红蔷薇难度[VⅤ]"
    matched={int(m[1]) for raw in values if (m:=re.fullmatch(condition,raw.strip(" 【")))}
    if not matched:
        words,_=vision.reader().text_recognizer([frame[y-h:y+h,x-w:x+w] for x,y,w,h in
                                                ((1679,950,156,17),(1677,949,162,24))])
        matched={int(m[1]) for raw,q in words if q>=.64 and (m:=re.fullmatch(condition,raw.strip(" 【")))}
    if len(matched)!=1:
        return None
    # 锁定页只认原位编号和姓名，不能通过邻牌反推解锁情况。
    number=_expanded(page.safe(),frame,vision.words_at(frame,*_LEFT))
    if number not in (3,4,5,6):
        return None
    return number,matched.pop()


def lock_text(number,rank):
    """从已实际展开的卡片生成可展示说明，不填写账户的当前等级。"""
    return f"{number:02d} {DECKS[number].role} · 需要知名度 {rank} 级且通关红蔷薇 V，未开局"


def _chapter_step(page,frame,wanted,*,inspect=False):
    """读取已展开编号、单步目标位置和实际要展开的编号。只走向目标，不触发角色解锁。"""
    if (wanted not in DECKS or not vine_ui.lobby_titles(page,frame) or page.blocking_notice()
            or page.safe().has("确认","放弃","充值","是否","消耗","取消","退出")):
        return None
    # 切卡仍须直接读到原角色，不能用推断结果切走。小牌编号和进度在同一帧读取。
    boxes=(*_LEFT,*_SIDES[::2],*((x-39,y-21,x+39,y+21) for x,y in COLUMNS))
    words=vision.words_at(frame,*boxes)
    if len(words)!=len(boxes):
        return None
    number=_expanded(page,frame,words[:2])
    if number<=0:
        return None
    ids=[_number(t) if q>=.54 else 0 for t,q in words[2:5]]
    # 竖牌扫光时外圈会掉字。只补同一列的内圈和整页编号，读到两种不同的编号不给切换许可。
    for index,(x,y) in enumerate(_TOP):
        marked={_number(a.text) for a in page.labels if a.confidence>=.65 and
                abs(a.x-x)<=41 and abs(a.y-y)<=35 and _number(a.text)}
        if ids[index]:
            marked.add(ids[index])
        else:
            pair=vision.words_at(frame,_SIDES[2*index+1])
            if pair and pair[0][1]>=.65 and _number(pair[0][0]):
                marked.add(_number(pair[0][0]))
            else:
                # 只有整页编号，缺少该列原位复核。留空等待下一帧。
                marked.clear()
        if len(marked)>1:
            return None
        ids[index]=next(iter(marked),0)
    if number==wanted:
        return number,None,number
    if wanted<number:
        # 选中阿芙后红蔷薇移到左侧屏外，点击原 Q 图标正上方的左箭头逐个回退。
        # 切换后必须先读到前一个编号，才能继续操作。
        return number,vision.Label("上一个角色",71,531),number-1
    # 01 页面只能看到后面三张竖牌。远处目标先经过一个更近的、确有通关进度的角色。
    # 只走当前编号与目标之间的可见项，下一步必须读回那一张展开后的编号。
    candidates=sorted({i for i in ids if number<i<=wanted},reverse=True)
    intermediate=None
    for target in candidates:
        if ids.count(target)!=1:
            continue
        index=ids.index(target)
        x,y=COLUMNS[index]
        progress,confidence=words[5+index]
        # 锁位中央实拍约 530 个金色像素，未锁的 0/3 约 153。中间的锁可以略过，目标锁不点。
        h,s,v=cv2.split(cv2.cvtColor(frame[y-21:y+21,x-29:x+29],cv2.COLOR_BGR2HSV))
        gold=(v>148)&(s>30)&(s<170)&(h>10)&(h<41)
        if gold.sum()>345 and gold[16:33,19:39].sum()>150:
            if target==wanted:
                # 独立预览仅展开竖牌中央查看条件，绝不点击锁、右下解锁、兑换或挑战按钮。
                if inspect:
                    return number,vision.Label("查看条件",x,y-300),target
                raise LockedRole(f"红藤角色 {wanted:02d} 尚未解锁，未点击或购买")
            if inspect and intermediate is None and wanted not in ids:
                # 预览更远的角色且中段都显示锁时，只查看牌面。仍需两帧核实实际条件才能向后移动。
                intermediate=number,vision.Label("查看条件",x,y-300),target
            continue
        if confidence>=.58 and re.fullmatch(r"[0-3]/3",progress.strip()):
            return number,vision.Label(f"角色{target:02d}",x,y-300),target
        if target==wanted:
            return None
    return intermediate


def next_card(page,frame,wanted,*,inspect=False):
    """在原页 page 与帧 frame 选择通往 wanted 的下一张卡。inspect 仅供查看锁定条件，返回单步或空。"""
    return _chapter_step(vine_ui.lobby_page(page,frame),frame,wanted,inspect=inspect)


def send_lobby(ctx,current,target,button):
    """用 ctx 发送一次大厅导航。绑定原角色 current、实际目标 target 与按钮 button，返回是否已发送。"""
    # 选择角色和点挑战都不是开局。控制器发出按下后只读结果，未发的过期帧才交还大厅重读。
    ctx.phase="vine_chapter" if current!=target else "vine_intro"
    from devtools import screen_guard
    ctx.vine_lobby_order=(current,target,button)
    try:
        ctx.check()
        # 识别慢到原帧已近有效期时直接丢弃。只接收输入前专用的 NavChanged，任何已发动作都不重试。
        if not ctx.last_frame or time.monotonic()-ctx.last_frame>=screen_guard.MAX_AGE-.1:
            raise screen_guard.NavChanged("红藤大厅帧已过期")
        ctx.click(button.x,button.y)
    except screen_guard.NavChanged:
        feedback.detail(ctx,"vl_retry")
        return False
    finally:
        ctx.vine_lobby_order=None
    if current!=target:
        feedback.detail(ctx,"vl_switch")
        ctx.log(f"红藤角色 · 已点 {current:02d} → {target:02d}，核对展开结果")
    else:
        feedback.detail(ctx,"vl_enter")
    return True


def _next(ctx,used,allowed,timeout):
    """等待已结算的真实页面，返回动作名或大厅。只读动画帧，不复用旧的按钮坐标。"""
    until=time.monotonic()+timeout
    while time.monotonic()<until:
        ctx.check()
        # 普通地图导航会拒绝所有带“领取奖励”的页。此处只识别结算出路，取独立原帧，
        # 下方只会匹配跳过或退出；没有领取、消耗、再来一次等操作。
        frame=duel.sample(ctx)
        if frame is not None:
            page=vision.scan(frame).safe()
            if page.blocking_notice():
                raise RuntimeError("竞秘结算有未识别的提示，保留当前页")
            page=vine_ui.lobby_page(page,frame)
            if page.only(("秘密交易",),(105,940,235,1015)) and vine_ui.opponent(page,frame):
                return "lobby",None
            if vine_ui.room_title(page) and vine_ui.room(page,frame):
                return "room",None
            for name in allowed:
                if name not in used and (button:=field.target(page,name,frame)):
                    return name,button
        ctx.wait(.085)
    raise RuntimeError("未看到下一步的结算选项或角色页，保留当前画面")


def conclude(ctx,*,won=True):
    """按实际分叉、统计、报价、首通展示顺序回到列表。每页各执行一次，绝不使用行程。"""
    # 普通局会缺少加赛分叉，败局仅允许关闭统计并退出报价，不自动重新挑战。
    allowed=(("vine_finish","vine_report","vine_skip","vine_exit") if won else
             ("vine_report","vine_leave_offer"))
    labels={"vine_finish":"结算常规回合","vine_report":"查看本局结果","vine_skip":"跳过额外行程奖励",
            "vine_exit":"离开结算展示","vine_leave_offer":"退出本局报价"}
    from devtools import menu_recovery
    used=set()
    changes=0
    for _ in range(len(allowed)+1+vision.MAX_RETRIES):
        name,button=_next(ctx,used,allowed,30)
        if name in ("lobby","room"):
            return name
        ctx.check()
        # 使用刚读到的同帧文字，发送前仍由输入层核实阶段、落点和新帧按钮轮廓。
        # 分叉按钮有持续扫光，连续三次整图识别只会扩大漏字概率。
        ctx.phase=name
        if not menu_recovery.try_exit(ctx,(button.x,button.y)):
            changes+=1
            if not vision.wait_retry(ctx,changes):
                raise RuntimeError("竞秘结算多次变化，未继续切换角色或领取")
            continue
        used.add(name)
        ctx.log("红藤推关 · "+labels[name])
    raise RuntimeError("本局结算未返回角色页，未再开局")


def progress(ctx,view,settings):
    """从已选择角色的列表开始，依绿勾前进，保留旧局或续打旧局，不重复挑战已通关的档。"""
    import vine
    room=view.room
    chapter=vars(ctx).get("vine_chapter_id",0)
    start=room.cleared
    total=room.total
    label=vine_ui.CHAPTERS[chapter]
    # 最多执行该角色的剩余关数。每次下一关必须由游戏中的实际绿勾证明，不能用估分判断。
    for expected in range(start+1,total+1):
        ctx.check()
        name=vine_ui.DIFFICULTIES[expected-1]
        if room.progress and room.selected!=expected:
            return f"{label} · 有其他难度正在进行，已保留原局"
        if expected>room.available:
            return f"{label} · 已通过 {room.cleared}/{total}，下一档尚未开放"
        ctx.log(f"红藤推关 · {label} · 包厢 {name} · 第 {expected}/{total} 关")
        outcome=vine.run(ctx,difficulty=name,build_deck=settings.build_deck)
        ctx.vine_focus=None
        ctx.log("红藤推关 · "+outcome)
        if not outcome.startswith("竞秘成功"):
            # 失败不主动重开，更不能把结算当成已经通关。
            return f"{label} · 已通过 {expected-1}/{total} · {outcome}"
        conclude(ctx)
        # 首通的展示动画可能回到角色大厅，也可能直接停在包厢列表。
        view,_=activities.prepare(ctx,"vine",chapter=chapter)
        room=view.room
        if room.total!=total or room.cleared!=expected or room.progress:
            raise RuntimeError("结算后关卡进度未更新，保留当前列表，不重复挑战")
        ctx.log(f"红藤推关 · {label} · 已通关 {expected}/{total}")
    return f"{label} · 已通关 {total}/{total} · 本次新增 {total-start} 关，未消费行程"
