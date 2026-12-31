"""只复核已登录标题页上本次允许进入游戏的按钮。"""
import numpy as np
from modules.control.vision import position, vision
from modules.control.evidence import _require, TitleChanged, entering


def _title_ink(frame,title):
    """断线重进才复核中央四字。按真实字框取景，漏字时仅在标题区找独立的四段白字。"""
    import cv2
    # 简中 1080p 的题字区约 380×117，中心 (960,497)。首选文字实测边界，
    # 每一段仍须有原有的白色笔画比例，不能由下方开始英文的位置代算标题位置。
    def strokes(l,t,r,b):
        if not (0<=l<r<=1920 and 0<=t<b<=1080 and r-l>=4):
            return False
        mark=frame[t:b,l:r].min(axis=2)>220
        return all(.10<part.mean()<.33 for part in np.array_split(mark,4,axis=1))

    if title and title.bounds:
        x,y=title.x,title.y
        if strokes(x-190,y-63,x+190,y+54):
            return True
        l,t,r,b=title.bounds
        pad=max(1,(b-t)//10)
        return strokes(l-pad,t-pad,r+pad,b+pad)
    # 字样漏检时从白色笔画的外包框重建中心。仅合并同一题字内的笔画，
    # 不在整幅画面滑动寻找恰好满足亮度的任意区域。
    area=vision.text_area((770,434,1150,551))
    l,t,r,b=area
    white=(frame[t:b,l:r].min(axis=2)>220).astype(np.uint8)
    joined=cv2.morphologyEx(white,cv2.MORPH_CLOSE,
                            cv2.getStructuringElement(cv2.MORPH_RECT,(39,13)))
    found=[]
    for a,c,w,h,_ in cv2.connectedComponentsWithStats(joined)[2][1:]:
        if not (0<a and 0<c and a+w<r-l and c+h<b-t and 3*380//4<=w<=5*380//4
                and 117//2<=h<=117*5//4):
            continue
        x,y=int(l+a+w//2),int(t+c+h//2)
        if position.near(x,y,960,497) and strokes(x-190,y-58,x+190,y+59):
            found.append((x,y))
    return len(found)==1


def _confirm_enter(ctx,fresh,point):
    """按下前区分开局右栏和断线重进按钮，不把断线或验证页面交给开局。"""
    from modules.session.navigation import field
    from modules.session.launcher import city_entry
    _require(point is not None and point==city_entry.entry_point(ctx))

    def retained(label):
        """重新定位后必须仍能覆盖原按点，搜索范围没有点击权限。"""
        if label is None:
            return False
        if label.bounds:
            l,t,r,b=label.bounds
            return l<=point[0]<r and t<=point[1]<b
        return bool(label.sample and label.sample[0]<=point[0]<label.sample[2]
                    and label.sample[1]<=point[1]<label.sample[3])
    # 标题动画和正常开始使用同一落点。指针状态变化需要新的证据，不能复用唤醒许可。
    from modules.management.tools import story_skip

    def confirm_cursor():
        """就在按下前检查本次预检的指针状态、原焦点和第二步时限，变化时不发送。"""
        if "_title_cursor" in vars(ctx):
            if vars(ctx).get("_title_epoch")!=ctx.focus_epoch:
                raise TitleChanged("标题页焦点已变化，尚未按下")
            if story_skip.clickable()!=ctx._title_cursor:
                raise TitleChanged("标题页指针状态已改变，尚未按下")

    if vars(ctx).get("_title_wake") is not None:
        # 右栏是唯一正向依据。中央区域仅检查会挡住本次点击的登录、更新、弹窗等风险。
        vision.require_frame(fresh)
        page=vision.sections(fresh,(position.expand((1755,175,1919,625)),position.expand((360,171,1561,921))))
        _require(not field.title_blocked(page))
        menu=field._wake_menu(ctx,page,fresh)
        if not menu:
            full=vision.recognized(fresh)
            _require(not field.title_blocked(full))
            menu=field._wake_menu(ctx,full,fresh)
            if not menu:
                raise TitleChanged("临按时右侧登录菜单变化，未点击")
            page=full
        actual=field._wake_from_menu(page,fresh,menu)
        if vars(ctx).get("_entry_measured") and (not actual or not actual.bounds):
            # 首帧是实测英文。临按字样淡出时只撤回，不能退化成右栏推导的无字唤醒。
            raise TitleChanged("开始按钮暂未读清，撤回本次落点",button=True)
        if not retained(actual):
            raise TitleChanged("开始位置已变化，重新定位后再按")
        confirm_cursor()
        return
    # 每份凭据只检查公共看护传入的这张新帧。首次未命中立即交还原进城循环，
    # 由 _read_control 保存真正的否决帧，撤销凭据后才能重读，禁止临按内换图。
    vision.require_frame(fresh)
    page=vision.recognized(fresh)
    _require(not field.title_blocked(page))
    current=field.target(page,"enter",fresh)
    if not retained(current):
        reason="开始按钮未覆盖本次落点"
    else:
        titles=[t for t in page.labels if position.inside(t.x,t.y,(908,473,1012,522)) and field._title_text(t,fresh)]
        if not titles:
            # 题字和英文按钮分别定位，英文可以独立漂移。
            local=vision.local_label(fresh,("白银之城",),(770,434,1150,551),heading=True)
            if local and position.inside(local.x,local.y,(908,473,1012,522)):
                titles.append(local)
        if len(titles)>1:
            reason="中央标题不唯一"
        elif titles and titles[0].y>=current.bounds[1]:
            reason="中央标题与开始行次序不符"
        elif _title_ink(fresh,titles[0] if titles else None):
            confirm_cursor()
            return
        else:
            reason="中央标题分段笔画未通过"
    if entering(ctx):
        raise TitleChanged(reason+"，尚未按下",button=True)
    raise RuntimeError(reason+"，未点击")
