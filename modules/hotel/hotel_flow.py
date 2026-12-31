"""按实机可辨认的页面执行独立旅馆步骤，不从未知页推测输入。"""
from modules.hotel import hotel_vision as vision
from modules.hotel import hotel_lobby as lobby
from modules.hotel.hotel_session import insist
from modules.hotel.hotel_actions import stable,click,confirm

def first_theme(frame,name='辉煌岁月'):
    """大厅只按即将进入的主题行定位。中央有弹窗不点，难度和阵容稍后按各自页面判断。"""
    from modules.management.tools import story_skip
    if not story_skip.clickable():
        return None
    target=lobby.named_mark(frame,name)
    from modules.hotel.hotel_city import lobby_title
    if not target or not lobby_title(frame):
        return None
    from modules.hotel import hotel_layout as layout
    notice=layout.expanded(frame,[(670,349,1249,763)]).safe()
    if notice.dialog() or notice.blocking_notice() or notice.has('是否','放弃','确认','取消','领取','消耗'):
        return None
    return target

def theme(ctx,*,once=False):
    """从大厅按完整名称打开指定主题。未识别具体难度前只观察，不做二次选择。"""
    insist(not ctx.journal.active,'已有原局，不选择新主题')
    from modules.hotel.hotel_routes import requested_goal
    target=requested_goal(ctx)
    click(ctx,'theme',lambda f:first_theme(f,target.theme),'查看'+target.theme+'层级',detail=target.label)
    if once:
        return
    def changed(frame):
        """用原窗口的左上标题变化观察转场，离开大厅不自动视作到达目标。"""
        from modules.hotel.hotel_push import visible_theme
        if visible_theme(frame)==target.theme:
            return target.theme
        return None
    insist(stable(ctx,changed,seconds=2,frames=1),'本次主题已发，等原目标层级回读')
    confirm(ctx,'theme',target.theme)

def clear_reward(ctx):
    """单步只处理实读免费页，沿用整局分派和回执，出现完整选门标志后立即交还。"""
    from modules.hotel.hotel_pages import drive
    return drive(ctx,allow_new=False,stop_at_door=True,rewards_only=True)
