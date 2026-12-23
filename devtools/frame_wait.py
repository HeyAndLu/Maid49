"""回城、结算和日常导航共用的前台读屏与有限等待。"""
import vision


def read(ctx):
    """通过当前控制器读取一帧，返回已经排除登录、付费和补充弹窗的页面。"""
    page=vision.scan(ctx.frame())
    if ctx.phase=="training":
        # 从旅馆切到历练后可能短暂保留旧卡片。只在待办导航阶段沿用两枚页签和房名齐全时的静态说明过滤。
        from devtools import energy
        page=energy.navigation(page)
    return page.safe()


def wait_for(ctx, match, description, attempts=8,*,missing=RuntimeError):
    """最多观察 attempts 帧。只有明确的未完成导航可以指定 missing，回执和结算超时不触发重进。"""
    # 普通切页默认八帧。首帧提前至 100 毫秒，剩余次数均分省下的 350 毫秒，保留原转场等待总量。
    later=.45+.35/(attempts-1) if attempts>1 else .45
    for index in range(attempts):
        if missing is not RuntimeError and index>=attempts-vision.MAX_RETRIES:
            vision.wait_retry(ctx,index-attempts+vision.MAX_RETRIES+1)
        else:
            ctx.wait(.10 if index==0 and attempts>1 else later)
        # 黑帧只消耗当前观察机会。急停、失焦和其他识别错误直接向上传递，等待期间不重发动作。
        try:
            page = read(ctx)
        except RuntimeError as exc:
            if not vision.dark_frame(exc) and not isinstance(exc,vision.TimedOverlay):
                raise
            ctx.check()
            continue
        # 识别期间可能短暂切走，回到原游戏后要用新帧确认，不能把旧页面作为下一步入口。
        ctx.check()
        if ctx.frame_epoch==ctx.focus_epoch and match(page):
            return page
    raise missing("未确认" + description + "，停止在当前画面")
