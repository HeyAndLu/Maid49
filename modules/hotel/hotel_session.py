"""旅馆条件判断与公共首错上报。窗口、账号和停止仍由当前控制器维护。"""

def insist(condition,reason):
    """检查必要条件，失败抛出不含账号的固定原因。"""
    if not condition:
        raise RuntimeError(reason)


def report(ctx,error,*,code='exception',frame=None):
    """在局部补救或抛给公共任务层前登记原判定，绝不为留证重拍。急停直接交看护。"""
    from modules.control import desktop
    from modules.recovery import clicks,incidents,supervisor
    if ctx.stop.is_set() or incidents.stopping(error) is not None:
        return 'stopped'
    # 同一个异常逐层上传仍沿用首次分类。不保留异常栈或原图。
    if vars(error).get('_hotel_signal_owner')==id(ctx):
        return vars(error)['_hotel_category']
    # 看护已用临按原帧报告本次未发的对白点击。插入准备尚未撤回，不据此误报送达不明。
    if (code in ('exception','motion') and clicks.reported_unsent_motion(ctx,error)
            and not ctx.hotel_sent and not ctx.journal.broken):
        category=supervisor._classify(ctx,error)
        vars(error).update(_hotel_signal_owner=id(ctx),_hotel_category=category)
        return category
    if frame is None:
        frame=getattr(ctx,'hotel_judgment_frame',getattr(ctx,'hotel_last_frame',None))
    # 判定图确实缺失时不能让公共层以同阶段上一张业务图代填。
    if frame is None:
        frame=desktop._NO_CAPTURE
    j=getattr(ctx,'journal',None)
    details={}
    if j is not None:
        details.update(pending=bool(j.pending or j.deferred() or j.interposed or j.broken or j.relocation),
                       round=j.rounds,delivery_unknown=bool(clicks.delivery_unknown(ctx) or
                       j.pending and not j.pending_send and (getattr(ctx,'hotel_sent',False) or ctx._committing)))
    # 移动看护握键时先让公共看护锁存这一帧，松键后再由控制器写图。
    watch=getattr(ctx,'_watch',None)
    if watch and (ctx._committing or watch.held and watch.held.active):
        watch.note_block(code,frame,error,**details)
    elif j is None:
        incidents.signal(ctx,code,frame=frame,error=error,**details)
    else:
        clicks.failed(ctx,code,frame=frame,error=error,**details)
    # 原业务尚在时只做公共分类，核账与重读由原步骤执行。
    category=supervisor._hotel_event(ctx,error) or supervisor._classify(ctx,error)
    vars(error).update(_hotel_signal_owner=id(ctx),_hotel_category=category)
    return category
