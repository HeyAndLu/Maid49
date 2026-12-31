"""旅馆战斗暂停页。由本次重新运行的任务决定是否允许恢复，不从查看器或旧队列自动取得输入。"""
from modules.hotel import hotel_layout as layout
import time
from modules.hotel import hotel_vision as vision
from modules.hotel.hotel_routes import active_goal
from modules.hotel.hotel_session import insist
from modules.hotel.hotel_lobby import page_label,page_button

# 战斗暂停实见继续、保留进度、退出战斗，探索时另有“脱离卡死”。两页的点击目标不共用。
MENU=((134,783,201,833),(133,870,252,922),(132,960,260,1012))
LABELS=('继续','保留进度','退出战斗')
# 暂停页单独显示房号。只有跨房后、重进或丢失同房绑定时才需要再看分数。
INFO=((51,199,145,240),(52,199,133,240))
# 左下“继续”文字中心。与保留进度相距约 89 像素，只有三行各在原位时才可作为点击目标。


@vision.frame_value
def menu(frame):
    """用本帧左下三行识别暂停菜单，返回布尔值。先排除无文字的普通页面。"""
    entries=[page_label(frame,name,box) for name,box in zip(LABELS,MENU)]
    return all(entries) and all(a.bounds[3]<b.bounds[1] for a,b in zip(entries,entries[1:]))

def details(frame):
    """只查本次实际暂停菜单。保留第五项接口，原暂停、继续和脱困都不消耗券。"""
    if not menu(frame):
        return None
    from modules.hotel.hotel_room import registered,bound_room
    here=bound_room()
    if here:
        return (*here,None)
    goal=registered()
    if goal:
        positions=layout.progress(frame,INFO,key='暂停房号',score=.55)
        if positions:
            spot,total=map(int,positions.split('/'))
            if 1<=spot<=total:
                return goal.theme,goal.rank,spot,total,None


def observe(ctx,frame):
    """只为启动时已在暂停页且本人重新运行的这一次请求保留同局标志，不跨新房或第二次暂停复用。"""
    from modules.hotel.hotel_checkout import battle_room
    j=ctx.journal
    previous=getattr(ctx,'hotel_pause_token',None)
    if previous and previous[3]!=ctx.focus_epoch and ctx.same_read_scope(previous[4],previous[3]):
        # 纯平移只允许重新读取当前暂停页；旧令牌、标题和落点同时作废。
        ctx.hotel_pause_token=None
    if (not j.continuing or not j.active or j.pending or not j.prior or not battle_room(j.prior)
            or j.prior['step']!='city_rejoin' or j.prior['n']<=j.loaded
            or getattr(ctx,'hotel_pause_used',False) or getattr(ctx,'hotel_pause_token',None)):

        return
    goal=active_goal(j)
    info=details(frame)
    if info and info[:3]==(goal.theme,goal.rank,battle_room(j.prior)):
        from modules.hotel.hotel_city import known_room
        known=known_room(j,*info[:3],whole_run=True)
        if known is None or known==info[3]:
            ctx.hotel_pause_token=(j.begin,j.prior['n'],info[:4],ctx.focus_epoch,ctx.game)
            ctx.log('当前任务可恢复同房暂停 '+str(info[:4]))

def resume(ctx):
    """对已核原局仅点击一次继续。只记录本次弹层操作，保留原战斗和协战的去重依据。"""
    from modules.management.tools import story_skip
    from modules.control import screen_guard
    from modules.hotel.hotel_actions import Action,validate,interposed_click
    j=ctx.journal
    token=getattr(ctx,'hotel_pause_token',None)
    if getattr(ctx,'hotel_pause_used',False):
        if time.monotonic()-ctx.hotel_continued<2:
            return ctx.wait(.06)
        from modules.hotel.hotel_pages import wait_missing
        return wait_missing(ctx,ctx.hotel_last_frame,'继续已送达，等待原房实际战斗，不再按继续')
    insist(token and token[3]==ctx.focus_epoch and j.active and not j.pending and j.prior and token[:2]==(j.begin,j.prior['n']),
           '本次没有同一房战斗的暂停恢复请求')
    def button(f):
        """每次临按核实继续行、本房和无遮挡，无退出或保留进度点击路径。"""
        here=details(f)
        if not story_skip.clickable() or not here or here[:4]!=token[2]:
            return None
        panel=layout.expanded(f,[(617,324,1303,762)]).safe()
        if not panel.dialog() and not panel.blocking_notice() and not any(len(t.text)>=2 for t in panel.labels):
            return page_button(f,'继续',MENU[0])
    insist(ctx.hotel_window_ok(),'原旅馆游戏已经变化')
    from modules.recovery import retrying
    before=ctx.delivered
    old=ctx.phase
    visible=ctx.hotel_last_frame
    point=(button(visible) if visible is not None and getattr(ctx,'hotel_dispatch_epoch',None)==ctx.focus_epoch
           and not ctx.focus_pending.is_set() else None)
    if not point:
        point=button(ctx.diagnostic_frame())
    if not point:
        from modules.hotel.hotel_pages import wait_missing
        return wait_missing(ctx,ctx.hotel_last_frame,'原暂停页继续按钮待核')
    ctx.hotel_action=Action.located('resume_battle',button,point)
    ctx.phase=ctx.hotel_action.phase
    ctx.hotel_sent=False
    def after_sent():
        """只绑定本次暂停的交付，继续后的状态由下一次分流读取。"""
        ctx.hotel_pause_used=True
        ctx.hotel_pause_token=None
        ctx.hotel_continued=time.monotonic()
        j.record('续战','continue_'+str(token[2][2]),'同房暂停已点继续 · 等待页面回读')
    try:
        validate(ctx,ctx._fresh_frame())
        with interposed_click(ctx,'resume_battle',after_sent=after_sent):
            ctx.click(*ctx.hotel_action.point)
        insist(ctx.hotel_sent,'继续未得到按下回执')
        ctx.log('已点原房继续 · 后续按当前页面重新分流')
    except (screen_guard.NavChanged,retrying.FrameChanged) as error:
        from modules.hotel.hotel_session import report
        sent=ctx.hotel_sent or ctx.delivered!=before
        report(ctx,error,code='receipt' if sent else 'motion')
        if (sent or j.broken or j.interposed or ctx._committing or ctx._watch.held.active
                or ctx._watch.held.channel_failed or ctx._watch.release_error is not None):
            raise
        ctx.check()
        ctx.log('原房继续临按前页面有变化 · 未发')
    finally:
        ctx.hotel_action=None
        ctx.phase=old
        ctx._watch.discard()
    ctx.wait(.06)
