"""公共视频教学。按实际亮点和可用控件推进，不依赖动画内容或固定的像素漂移量。"""
import time
from modules.control.vision import vision
from modules.recovery import clicks,incidents,retrying


def handle(ctx,frame,card):
    """从教学初图开始，交回教学消失后的新鲜画面。用户接管、费用变化及已发不明均沿用看护。"""
    from modules.control import screen_guard
    start=ctx.phase
    ctx.phase="lesson_card"
    until=retrying.static_window(ctx)
    count=misses=0
    previous=None
    retry_at=time.monotonic()+1.25

    def reread(image,code="read",*,reported=False):
        nonlocal misses
        if not reported:
            clicks.failed(ctx,code,frame=image,expected="教学",attempt=misses+1)
        misses+=1
        if misses<=retrying.MAX_RETRIES:
            if retrying.wait_retry(ctx,misses,deadline=until,report=False):
                return
        # 标志暂缺或补点后迟到的画面仍可恢复。剩余时限只等新画面，不重置补点资格。
        left=until-time.monotonic()
        if left>0:
            ctx.wait(min(1.,left))

    try:
        while time.monotonic()<until:
            ctx.check()
            if frame is not None and (frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch
                                      or ctx.focus_pending.is_set()):
                # 平移或原窗切回后，绝不沿用旧按钮。已发点击仍须等本步后继。
                frame=retrying.observe(ctx)
                card=vision.lesson_card(frame) if frame is not None else None
                continue
            if frame is None:
                reread(None)
            elif not card:
                # 视频在页间可能短暂消失。再看一帧，不能把黑场当作关闭成功。
                epoch=ctx.focus_epoch
                ctx.wait(.09)
                fresh=retrying.observe(ctx)
                if fresh is None:
                    frame=card=None
                    continue
                card=vision.lesson_card(fresh)
                frame=fresh
                if epoch!=ctx.focus_epoch or fresh is not ctx._frame or ctx.focus_pending.is_set():
                    continue
                if not card:
                    # 控件暂缺也会返回空。金色视频框仍在时不能将透出的背景登记成关闭回执。
                    if vision._lesson_offset(fresh) is not None:
                        reread(fresh)
                        frame=retrying.observe(ctx)
                        card=vision.lesson_card(frame) if frame is not None else None
                        continue
                    if previous is not None:
                        if not clicks.confirm(ctx,frame=frame):
                            reread(frame,"unstable")
                            continue
                        ctx.log(f"教学已关闭 · 共处理 {count} 步，恢复原任务")
                    return frame
                continue
            elif card[1] is None:
                if time.monotonic()>=retry_at:
                    reread(frame)
                else:
                    ctx.wait(.06)
            else:
                point=card[1]
                same=previous is not None and vision.same_lesson(previous,frame)
                if same and time.monotonic()<retry_at:
                    ctx.wait(.06)
                else:
                    # 页数不是失败证据。每个已发送动作只核同页或真实后继，总时限和动作数由控制器约束。
                    if previous is not None:
                        # 比较的是金色视频框、实亮分页和同一个按钮。换页或关闭优先，旧页未变才申请一次补点。
                        epoch=ctx.focus_epoch
                        ctx.wait(.075)
                        fresh=retrying.observe(ctx)
                        if (fresh is None or epoch!=ctx.focus_epoch or fresh is not ctx._frame
                                or ctx.focus_pending.is_set() or not vision.same_lesson(frame,fresh)):
                            frame=fresh
                            card=vision.lesson_card(fresh) if fresh is not None else None
                            continue
                        frame=fresh
                        card=vision.lesson_card(frame)
                        if not card or not card[1]:
                            continue
                        point=card[1]
                        if time.monotonic()>=until:
                            break
                        if vision.same_lesson(previous,frame):
                            current=vars(ctx).get("_last_click")
                            if (current and current.retries or not clicks.retry_once(ctx,frame,
                                    kind="dismiss" if vision.lesson_dismiss(point) else "next",
                                    same_page=True,same_target=True,unchanged=True)):
                                reread(frame,"same_page")
                                frame=retrying.observe(ctx)
                                card=vision.lesson_card(frame) if frame is not None else None
                                continue
                        elif not clicks.confirm(ctx,frame=frame):
                            reread(frame,"unstable")
                            continue
                        else:
                            previous=None
                    before=ctx.delivered
                    prior=vars(ctx).get("_last_click") if previous is not None else None
                    try:
                        ctx.click(*point)
                    except screen_guard.LessonChanged:
                        if ctx.delivered!=before or clicks.delivery_unknown(ctx):
                            raise
                        if prior is not None and not clicks._withdraw_lesson(ctx,prior):
                            raise
                        # 首次拒绝图已由临按看护登记。新图优先确认迟到的翻页或关闭，不能复用旧落点。
                        # 普通临按撤权不截断本页剩余时间。补读次数耗尽后仍可用新页或关闭回执接回。
                        reread(None,reported=True)
                    else:
                        if ctx.delivered!=before+1:
                            clicks.failed(ctx,"blocked",expected="教学")
                            raise RuntimeError("教学点击没有唯一回执，未重复按下")
                        previous=frame
                        retry_at=time.monotonic()+1.25
                        until=retrying.static_window(ctx)
                        count+=1
                        misses=0
                        ctx.log("教学纠错 · "+("关闭最后一页" if vision.lesson_dismiss(point) else "下一页"))
                        ctx.wait(.16)
            frame=retrying.observe(ctx)
            card=vision.lesson_card(frame) if frame is not None else None
        incidents.signal(ctx,"timeout",frame=frame,expected="教学")
        raise RuntimeError("教学仍在展示，未确认下一步")
    except Exception as error:
        if not ctx.stop.is_set():
            incidents.signal(ctx,"exception",error=error,expected="教学")
        raise
    finally:
        ctx.phase=start
