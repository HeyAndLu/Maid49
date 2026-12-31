"""精力与行程执行入口。由任务运行器校验后调用，沿用本次控制器和授权。"""
from modules.recovery import incidents, retrying
from modules.control.vision import vision
from modules.management.energy import energy
from modules.dungeon.repeat import supplies, repeat


def estimate(ctx, plan):
    """试算没有输入看护。只读重定位与相邻帧核实合用原来的五次补读。"""
    import time
    from modules.control import desktop,safety
    original=ctx.game
    identity=getattr(ctx.stop,"_maid49_window_identity",None)
    if identity is None:
        try:
            # 原点可变，创建时间和客户端文件不能变。只为平移留依据，权限不足不影响原地试算。
            identity=safety.version_client(original,hash_file=False).identity
        except desktop.Stopped:
            raise
        except (RuntimeError,OSError,desktop.pywintypes.error) as error:
            incidents.signal(ctx,"exception",error=error,text_only=True)
    outer=vars(ctx).get("_read_budget")
    budget=outer if outer is not None else [0]
    ctx._read_budget=budget
    seen_cards=False
    step=ctx.phase,ctx.delivered
    def require_price():
        nonlocal seen_cards
        seen_cards=True
    try:
        for attempt in range(retrying.MAX_RETRIES+1-budget[0]):
            try:
                if attempt:
                    # wait_retry 在等待前会核对旧原点，这里已知原点失效。借公共节拍，
                    # 在锁外等同一只读窗口稳定。独立停止事件和看护仍响应 F9。
                    delay=retrying.retry_delay(budget[0]+1)
                    if delay is None or time.monotonic()+delay>=ctx.end:
                        break
                    budget[0]+=1
                    ctx._check_stop()
                    ctx.log(f"原窗口移动 · 第 {budget[0]} 次重新定位，只读试算")
                    if delay:
                        ctx.stop.wait(delay)
                    ctx._check_stop()
                    latest=desktop.locate(stop=ctx.stop,expected_game=original)
                    latest.verify()
                    if (latest.size!=original.size or safety.client(latest,hash_file=False).identity!=identity
                            or (ctx.phase,ctx.delivered)!=step or ctx.focus_pending.is_set()):
                        raise retrying.FrameChanged("试算窗口、客户端或任务已变化，未采用旧图")
                    ctx.game=latest
                    ctx.focus_epoch+=1
                    ctx._frame=None
                    ctx.last_frame=0.
                    ctx.check()
                # 只重建本页数值证据。曾经见过材料卡就不能再退回填写价。
                return _read_estimate(ctx,plan,seen_cards,require_price)
            except desktop.WindowMoved as error:
                ctx._check_stop()
                incidents.signal(ctx,"motion",error=error,frame=ctx._frame)
                if (not identity or ctx.task_id!="estimate" or ctx.writable or ctx._watch is not None
                        or ctx.focus_pending.is_set() or (ctx.phase,ctx.delivered)!=step):
                    raise
                ctx._frame=None
                ctx.last_frame=0.
        raise retrying.FrameChanged("试算原窗口未稳定，未使用移动前的读数")
    finally:
        ctx._read_budget=outer


def _read_estimate(ctx,plan,materials,require_price):
    """同帧整页和局部余额互证后立即试算。只有单一来源时才等相邻帧，不进入关卡。"""
    cost, reserve, limit = plan
    # 漏一帧只清空连续计数。已读到的另一份真实余额、行程或遮挡，不能用后来的多数覆盖。
    before=previous=None
    game,epoch=ctx.game,ctx.focus_epoch
    for fresh in retrying.pairs(ctx,pause=.12,deadline=ctx.end):
        if ctx.game is not game or ctx.focus_epoch!=epoch or ctx.focus_pending.is_set():
            raise retrying.FrameChanged("试算时窗口或前台已变化，未沿用原读数")
        if fresh is None:
            previous=None
            continue
        try:
            page=vision.scan(fresh).safe()
        except vision.TimedOverlay as error:
            incidents.signal(ctx,"wrong_view",frame=fresh,error=error)
            previous=None
            continue
        except RuntimeError as error:
            incidents.signal(ctx,"wrong_view",frame=fresh,error=error)
            raise
        if page.blocking_notice():
            incidents.signal(ctx,"wrong_view",frame=fresh)
            previous=None
            continue
        # 一旦识别过材料卡，后续缺字也必须补齐三张卡的同一单价，不能退回填写值。
        cards=supplies.cards(page)
        if cards:
            require_price()
            materials=True
        after,direct=energy.page_evidence(fresh,page,strict=True)
        if after is None:
            # 同一帧的完整余额冲突、读到了行程或数额越界时拒绝。单独的残缺尾缀可以等新帧。
            amounts={value for value,score in energy._readings(page,energy.MAX_ENERGY) if score>=.72}
            if (energy.available(page,300) is not None or len(amounts)>1
                    or any(value>energy.MAX_ENERGY for value in amounts)):
                incidents.signal(ctx,"wrong_view",frame=fresh)
                raise RuntimeError("精力读数不明确，未试算")
            incidents.signal(ctx,"read",frame=fresh)
            previous=None
            continue
        if before is not None and after!=before:
            incidents.signal(ctx,"unstable",frame=fresh)
            raise RuntimeError("前后精力读数冲突，未试算")
        before=after
        if materials:
            try:
                price=supplies.cost(fresh,page) if cards else None
            except supplies.PriceConflict as error:
                incidents.signal(ctx,"wrong_view",frame=fresh,error=error)
                raise
            if price is None:
                incidents.signal(ctx,"read",frame=fresh)
                previous=None
                continue
            if price!=cost:
                incidents.signal(ctx,"wrong_view",frame=fresh)
                raise RuntimeError(f"游戏显示单次 {price} 点，和填写值不符，未试算")
        # 只有确认三卡同价且与填写值一致时，才从材料页提前结束。其它页面沿用相邻帧，
        # 避免第一帧只读到余额却漏掉下一帧能确认的材料标价。
        if cards and direct==after:
            local=energy.local_meter(fresh)
            if local==after:
                break
            if local is not None:
                incidents.signal(ctx,"unstable",frame=fresh)
                raise RuntimeError("同一画面的整页和局部精力冲突，未试算")
        if previous is not None and previous==materials:
            break
        previous=materials
    else:
        if materials:
            raise RuntimeError("材料本单次精力或余额未连续核实，未试算")
        raise RuntimeError("未连续读到相同的精力。请打开待办事项的历练页，露出右上角精力")
    source = "日常筹备 · 画面已核价" if materials else "按填写值试算"
    ctx.check()
    if ctx.game is not game or ctx.focus_epoch!=epoch or ctx.focus_pending.is_set():
        raise retrying.FrameChanged("试算时窗口或前台已变化，未沿用原读数")
    # 试算只使用核实过的余额，不识别账号、不写余额、计时或登录进度。
    runs = energy.budget(before, cost, reserve, limit)
    return (f"{source} · 当前精力 {before}/240，每次按 {cost} 点，保留 {reserve} 点，"
            f"上限 {limit} 次，可打 {runs} 次，预计剩余 {before-runs*cost} 点。未进本")


def read_travel(ctx):
    """读取当前行程，返回任务摘要。"""
    from modules.management.energy import travel_clock
    result=travel_clock.inspect(ctx)
    return result


def read_energy(ctx,*,balance_only=False):
    """仅复核当前余额时直达历练。完整更新仍按原偏好附带漫游和恢复时间。"""
    repeat.open_training(ctx,sync=not balance_only)
    # 独立读取任务不涉及消费，将读数与导航阶段分别写入脱敏进度。
    ctx.phase="energy_meter"
    current=repeat.balance(ctx,clock_sync=not balance_only)
    repeat._leave_training(ctx)
    result=f"精力 {current}/240 · 未进入副本或使用资源"
    return result
