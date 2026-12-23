"""历练的六档难度。先读标题、锁和选中行，再交给独立的费用与入口校验。"""
from dataclasses import dataclass
import time
import cv2
import numpy as np
import vision
from devtools import menu_recovery


# 1080p 英雄的道路实测六行，首行中心 145，相邻行差 81。0 表示选择最高已解锁。
LEVELS=tuple(word+"阶" for word in "一二三四五六")
CHOICES=("最高已解锁",*LEVELS)
CENTERS=tuple(145+i*81 for i in range(6))


def centers(name):
    """按同名副本的真实排版返回六行中心。周本的次数提示占一行，实测首行从 145 下移至 175。"""
    from devtools import material_cards
    return tuple(y+30 for y in CENTERS) if name in material_cards.CASES else CENTERS


def entry_page(frame,name):
    """为目标副本取同帧选阶文字，周本额外要求完整的次数标题。"""
    from devtools import material_cards,panels
    if name in material_cards.CASES:
        from devtools import case_review
        return case_review.entry_page(frame,name)
    # 沙漏首次开页有时只有分区读字能认全标题。复核时沿用相同的五个局部区域，仍由 inspect 检查
    # 同帧左上关名、右侧关名及阶数和唯一高亮；没有任何一项能靠上一张图补齐。
    page=panels.fixed(frame,"entry")
    return page if page else panels.regions(frame,"entry")


def validate(tier):
    """验证整数档位，避免勾选框 True 被当作一阶。"""
    if type(tier) is not int or not 0<=tier<=6:
        raise ValueError("历练难度须为 1 至 6，或 0 代表最高已解锁")
    return tier


def title(tier):
    """按一基阶数或 0 返回界面文字。"""
    return CHOICES[validate(tier)]


@dataclass(frozen=True)
class State:
    """选中的一阶到六阶、确定开放的行、确定有锁的行。无法判断的行不进两个列表。"""
    selected: int
    available: tuple
    locked: tuple

    def choose(self,requested):
        """解析希望进入的难度，禁止自动降档、猜测越过灰色行或改选其他关卡。"""
        validate(requested)
        if requested in self.locked:
            raise RuntimeError(title(requested)+"尚未解锁，未点击，也未改选其他难度")
        if not requested:
            if len(self.available)+len(self.locked)!=len(LEVELS) or self.available!=tuple(range(1,len(self.available)+1)):
                raise RuntimeError("不能确认最高已解锁难度，请指定已开放的阶数")
            return max(self.available)
        if requested not in self.available:
            raise RuntimeError(title(requested)+"开放状态不明，未点击")
        return requested

    def describe(self):
        """返回可直接显示的选阶结果，未知与未解锁分开显示。"""
        parts=["已选"+title(self.selected)]
        for word,rows in (("已开放",self.available),("锁定",self.locked),
                          ("未读清",tuple(i for i in range(1,7) if i not in self.locked+self.available))):
            if rows:
                parts.append(word+" "+"、".join(title(i) for i in rows))
        return "  ·  ".join(parts)


def _locked(frame,y):
    """由锁梁、锁体和暗色锁孔确认锁。灰底而无明确锁型的行不会据此判定已开放。"""
    # 实拍锁体位于 x=319..339，锁梁高 10 像素。模板仅以基本几何图形描述，不含客户端资源。
    key=np.zeros((35,31),np.uint8)
    cv2.ellipse(key,(15,17),(7,10),0,180,360,255,2)
    key[15:29,5:26]=255
    cv2.circle(key,(15,20),3,0,-1)
    key[21:27,14:17]=0
    patch=cv2.cvtColor(frame[y-23:y+23,307:352],cv2.COLOR_BGR2GRAY)
    if patch.std()<8:
        return False
    score=cv2.matchTemplate(cv2.GaussianBlur(patch,(3,3),.8),cv2.GaussianBlur(key,(3,3),.8),cv2.TM_CCOEFF_NORMED)
    return float(score.max())>.74


def _matches(value,name,idx):
    """只在行装八个名字内校正一次错字，阶数仍须精确。其余副本保持原有规则。"""
    from devtools import gear
    raw,score=value
    word="".join(raw.split())
    if name in gear.NAMES:
        suffix=title(idx)
        return bool(score>=.60 and word.endswith(suffix)
                    and gear.closest(word[:-len(suffix)].rstrip("·-"))==name)
    return bool(score>=.65 and word in (name+"·"+title(idx),name+title(idx)))


def inspect(frame,page,name):
    """输入同一帧、五处右栏及标题文本和关卡名，输出六行的选中和锁定信息，未知页返回空。"""
    from devtools import gear
    # 过场暗帧和需要重新采集的首帧没有文字页。先等有效页，不把空值送进行装标题修正。
    if frame is None or page is None:
        return None
    if name in gear.NAMES:
        page=gear.clean_page(page)
    if (frame is None or not page or not page.safe().only((name,),(80,20,231,92))
            or not page.only(("进入历练",),(1490,956,1810,1025))
            or page.has("取消","确认","领取","行程","重新挑战")):
        return None
    right=[t for t in page.labels if 1430<=t.x<=1695 and 96<=t.y<=155]
    if len(right)!=1:
        return None
    positions=centers(name)
    selected=[i for i,y in enumerate(positions,1) if np.median(frame[y-21:y+22,54:302:3])>118]
    if len(selected)!=1 or not _matches((right[0].text,right[0].confidence),name,selected[0]):
        return None
    # 右栏已读到关卡及当前阶数，左边按六个固定行中心读锁和亮字，不让未选行漏字阻断整页。
    # 点击另一行后还必须在右栏再次读到目标关卡和所选阶数，不能凭行号直接进入。
    available=[]
    locked=[]
    for idx,y in enumerate(positions,1):
        if _locked(frame,y):
            locked.append(idx)
        elif (idx==selected[0] or np.count_nonzero(frame[y-15:y+15,102:249].min(2)>119)>=62
              or np.count_nonzero(frame[y-15:y+15,102:249].min(2)>90)>=250
              and np.median(frame[y-15:y+15,102:249].min(2))<55):
            # 实测开二阶后非选中一阶有 531 个笔画像素高于 90，暗锁行最大 54。
            available.append(idx)
    return State(selected[0],tuple(available),tuple(locked)) if selected[0] in available else None


class TrialRefocus(RuntimeError):
    """仅表示免费试跑的原选阶证据因前台代次递增而过期，不表示账号、入口或费用已核实。"""


def check_trial_frame(ctx,frame,epoch):
    """检查试跑控制器 ctx 的原帧 frame 和前台代次 epoch。只对可自动切回的失焦单独报错。"""
    # 看护先递增代次再松键。这里只标记旧证据作废，由调用方在事务外检查 F9 和原窗口。
    if ctx.focus_epoch>epoch and ctx.auto_focus:
        raise TrialRefocus("试跑选阶期间切窗，原画面已作废")
    if frame is not ctx._frame or ctx.frame_epoch!=epoch or ctx.focus_epoch!=epoch or ctx.focus_pending.is_set():
        raise RuntimeError("试跑选阶画面已变化，未继续记录或入场")


def stable(ctx,name,requested,page,frame,*,trial_epoch=None):
    """按关名和请求阶数返回双帧确认的状态、页面和新帧。试跑传入 trial_epoch 时，切窗需连同账号重读。"""
    from devtools import duel
    previous=None
    epoch=ctx.focus_epoch
    end=time.monotonic()+6.
    # 获取首帧后按实际时间轮询，不能因设备刷新率高而提前用完次数。
    for index in range(174):
        ctx.check()
        # 验号后的试跑不跨前台拼接证据。切回耗时即使超过本页六秒，也只撤销本次未发出的入场。
        if trial_epoch is not None and ctx.focus_epoch>trial_epoch and ctx.auto_focus:
            raise TrialRefocus("试跑选阶期间切窗，原画面已作废")
        if time.monotonic()>end:
            break
        if index:
            ctx.wait(.035)
            frame=duel.sample(ctx)
            page=entry_page(frame,name) if frame is not None else None
        state=inspect(frame,page,name)
        ctx.check()
        # 首帧可能是切窗前由上一步传入的旧图。失焦或暗场会打断连续判读，从当前窗口重新积累。
        if epoch!=ctx.focus_epoch:
            epoch=ctx.focus_epoch
            previous=None
        if state is None or frame is not ctx._frame or ctx.frame_epoch!=epoch:
            previous=None
            continue
        if requested:
            # 只要求目标行的锁定或开放状态与已选行连续相同，避免其他行扫光导致指定档失效。
            certain=bool(previous and previous.selected==state.selected and (
                requested in previous.available and requested in state.available
                or requested in previous.locked and requested in state.locked))
        else:
            # 最高档要连续两帧读清全部六行，且开放行从一阶起连续。未知行不能当作锁定或开放。
            certain=(previous==state and len(state.available)+len(state.locked)==len(LEVELS)
                     and state.available==tuple(range(1,len(state.available)+1)))
        if certain:
            ctx._tier_read=(frame,page)
            return state,page,frame
        previous=state
    if not requested:
        raise menu_recovery.Unreadable("未能连续读清最高已解锁难度，未选阶或进本")
    raise menu_recovery.Unreadable("未读清"+name+"的"+title(requested)+"与选中行，未进入历练")


def trial_balance(ctx,name,tier,frame,epoch):
    """收到原关卡和选阶帧，只从同一前台的右上小框读取同名同阶精力。数字不稳就保留旧记录。"""
    from devtools import energy
    import vision
    # 1080p 的相对位置来自 Controller.tier_strip。标题和精力都要属于同一帧，禁止按历史值回填。
    boxes=tuple((l-1430,t-36,r-1430,b-36) for l,t,r,b in energy.ENTRY_BALANCE)
    for attempt in range(3):
        if attempt:
            ctx.wait(.065)
        rows=vision.words_at(ctx.tier_strip(),(13,62,237,113),*boxes)
        ctx.check()
        check_trial_frame(ctx,frame,epoch)
        if len(rows)==1+len(boxes) and _matches(rows[0],name,tier):
            if (value:=energy.entry_balance(rows[1:])) is not None:
                return value
    return None


def _sync_trial(ctx,session,row,tier,frame,epoch):
    """在控制器 ctx 上核对已绑定会话 session 的试跑行 row、原阶 tier 和代次 epoch 的原帧 frame。

    返回新页面、画面和原阶，不执行选阶或入场。
    """
    game,owner,phase=ctx.game,session.key,ctx.phase
    # 与免费导航的补读次数一致，首次观察之外最多重新取证两次，仍受控制器总时限和急停约束。
    for attempt in range(3):
        ctx.check()
        if attempt:
            vision.wait_retry(ctx,attempt)
            # 窗口、账号、行和阶段必须仍是原对象。已发过入场或有任何收费、领奖凭据时不能重试。
            if (not ctx.auto_focus or ctx.focus_pending.is_set() or ctx.game is not game or ctx.phase!=phase
                    or ctx.energy_session is not session or session.key!=owner or ctx._trial_row is not row
                    or ctx.paid or ctx.claim_attempted or ctx.run_record.pending or ctx._committing
                    or any(vars(ctx).get(k) is not None for k in
                           ("last_dungeon","_tier_choice","_dungeon_entry","_payment","cost_token","_reward_quote",
                            "_again","_replay_stage")) or vars(ctx).get("_reward_opened")):
                raise RuntimeError("试跑条件已有变化，未重新选阶或入场")
            # 选择动作已经完成。只从新帧确认同名同阶，最高档照常要求六行齐全，旧余额不复用。
            ctx.log(row.stage+" · 已切回原游戏，重新核对选阶和账号")
            epoch=ctx.focus_epoch
        try:
            if attempt:
                state,_,frame=stable(ctx,row.stage,row.tier,None,None,trial_epoch=epoch)
                if state.selected!=tier or state.choose(row.tier)!=tier:
                    raise RuntimeError("切回后选中档位已有变化，未重新点击或入场")
            # 不传旧余额。试跑专用分支只取读号后同一前台的右上小框，读号失败或冲突直接停止。
            session.read(ctx,None,trial_entry=(row.stage,tier,frame,epoch))
            state,page,frame=stable(ctx,row.stage,row.tier,None,None,trial_epoch=epoch)
            if state.selected!=tier or state.choose(row.tier)!=tier:
                raise RuntimeError("核实账号后选阶画面已有变化，未进入历练")
            ctx.check()
            check_trial_frame(ctx,frame,epoch)
            ctx.log(row.stage+" · 账号与选阶已重新核实")
            return page,frame,tier
        except TrialRefocus:
            # 不捕获 F9、身份不明、读号冲突、未知弹窗或窗口核验失败。原整帧交给控制器下次采集替换。
            ctx._tier_read=None
            frame=None
            ctx.check()
            if attempt==2:
                raise


def _sync_balance(ctx,name,page,frame,tier):
    """只在已确认的普通副本选阶同步可见精力，原样返回页面和档位，不能提供任何消费授权。"""
    from devtools import energy,energy_clock,material_cards
    import vision
    # 有预算的队列和周本拥有独立的双帧验证与账本。不能让选阶页的展示覆盖正在核账的余额。
    if (not vars(ctx).get("paid") and vars(ctx).get("energy_session") and name not in material_cards.CASES
            and not vars(ctx).get("_payment") and vars(ctx).get("_frame") is frame):
        # 以原选阶帧的前台序号为准。核对期间切回游戏时，旧余额不得写入刚恢复的账号。
        epoch=ctx.frame_epoch
        # 实机选阶页与周本共用右上 /240 栏，与历练列表的加号坐标不同。至少两处吻合才更新。
        value=energy.entry_balance(vision.words_at(frame,*energy.ENTRY_BALANCE))
        if value is None:
            # 选阶动画的数字与背景会一起变亮。两次局部补读仍须属于同名同阶，不能据此给领取定价。
            boxes=tuple((l-1430,t-36,r-1430,b-36) for l,t,r,b in energy.ENTRY_BALANCE)
            for _ in range(2):
                ctx.wait(.045)
                band=ctx.tier_strip()
                rows=vision.words_at(band,(13,62,237,113),*boxes)
                if ctx.focus_epoch!=epoch:
                    break
                if len(rows)!=1+len(boxes):
                    continue
                label,*amounts=rows
                if not _matches(label,name,tier):
                    continue
                value=energy.entry_balance(amounts)
                if value is not None:
                    break
        ctx.check()
        session=ctx.energy_session
        row=vars(ctx).get("_trial_row")
        # 只有已绑定的免费试跑可以在切回后重取证据。初读余额时失焦也必须重新验号，不能直接交给入场。
        if ((value is not None or ctx.focus_epoch!=epoch) and ctx.task_id=="sequence"
                and row is not None and row.stage==name and row.tier in (0,tier)
                and ctx.phase in ("material_enter","gear_enter","hero_enter","book_enter")
                and isinstance(session,energy_clock.Session) and session.profile==energy_clock.AUTO
                and session.key and not session.payment and session.expected is None and session.plan is None
                and not any(vars(ctx).get(k) for k in ("cost_token","_reward_opened","_replay_stage"))):
            return _sync_trial(ctx,session,row,tier,frame,epoch)
        if value is not None and ctx.focus_epoch==epoch and frame is ctx._frame:
            energy_clock.observe(ctx,value)
        else:
            ctx.log("选阶页精力数字暂未对齐，保留原记录")
        ctx.check()
    return page,frame,tier


def select(ctx,name,requested,page,frame):
    """至多单击一次左侧档位，右栏与左侧选中一致才返回新页面、帧和精确阶数。"""
    from devtools import duel
    validate(requested)
    before,page,frame=stable(ctx,name,requested,page,frame)
    tier=before.choose(requested)
    ctx.log(name+"  ·  "+before.describe())
    if tier==before.selected:
        return _sync_balance(ctx,name,page,frame,tier)
    # 只在点击左侧档位的过程中向看护提供原副本、目标阶、用户偏好和确认过的整栏状态。
    # 切窗后可据此对照新帧；无论是否按下都不能把选阶许可带到右下入场或下一次战斗。
    ctx._tier_choice=(name,tier,requested,before)
    try:
        ctx.click(176,centers(name)[tier-1])
    finally:
        ctx._tier_choice=None
    end=time.monotonic()+5
    for _ in range(145):
        ctx.check()
        if time.monotonic()>end:
            break
        latest=duel.sample(ctx)
        if latest is not None:
            current=entry_page(latest,name)
            state=inspect(latest,current,name)
            # 选阶已经按过。读字期间若切窗，只等原游戏再次显示目标高亮和同名标题，不回放点击。
            ctx.check()
            if (state and latest is ctx._frame and ctx.frame_epoch==ctx.focus_epoch
                    and state.selected==tier and tier in state.available):
                if requested==0:
                    # 仅对最高档要求全栏读齐。动画中的空白锁继续等，开放列表真变了不能进旧档或擅自补点。
                    if len(state.available)+len(state.locked)!=len(LEVELS):
                        ctx.wait(.035)
                        continue
                    if state.available!=before.available or state.locked!=before.locked:
                        raise RuntimeError(name+"选阶期间开放状态变化，未重复点击或进入历练")
                ctx._tier_read=(latest,current)
                ctx.log("选阶复查通过  "+name+" · "+title(tier))
                return _sync_balance(ctx,name,current,latest,tier)
        ctx.wait(.035)
    raise RuntimeError("选阶后没有读到"+title(tier)+"高亮与对应标题，未重复点击或进本")
