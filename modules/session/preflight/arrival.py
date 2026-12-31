"""开局画面标记及普通场景文字定位。这里只判定场景，不授予输入权限。"""
from math import nextafter

from modules.recovery import incidents, retrying
from modules.control.vision import position, vision


# 1920×1080 客户区。第 14 页的 A 框含键帽外沿，内框来自同一版探索 HUD 的固定字形。
ALT_AREA=(1750,55,1900,150)
ALT_TEXT=(1818,92,1858,120)


# 公共补读的 minimum 是闭区间。恰好 60% 仍需补读，不另设更高的业务门槛。
SCENE_MIN=nextafter(vision.PAGE_SCORE,1.)


def scene_label(frame,names,region):
    """普通场景原文须唯一、完整。只对存疑的实测小框补字，不用于账号、金额或领奖凭据。"""
    rows=vision.measured_labels(frame,region)
    hits=[row for row in rows if row.text in names]
    if len(hits)==1:
        # 已有原文不可改成另一首领、按键或目标。清楚的首读由公共层直接返回。
        hits=[vision.ocr_review.measured(frame,hits[0],(hits[0].text,),SCENE_MIN)]
    elif not hits:
        for row in rows:
            item=vision.ocr_review.measured(frame,row,names,SCENE_MIN)
            if item.text in names:
                hits.append(item)
    if len(hits)!=1 or not vision.PAGE_SCORE<hits[0].confidence<=1:
        return None
    item=hits[0]
    l,t,r,b=vision.text_area(region)
    x,y,u,v=item.bounds
    return item if l<x<=item.x<u<r and t<y<=item.y<v<b else None


def has_alt(frame,page=None):
    """只认 A 框内实际读出的 Alt。漏字可在原位置补读，不把 Esc、右下动作或角色当作 Alt。"""
    if frame is None or frame.shape!=(1080,1920,3):
        return False
    x,y,r,b=position.expand(ALT_AREA)
    if page is not None:
        keys=[t for t in page.labels if t.text in ("Alt","Esc") and position.inside(t.x,t.y,ALT_AREA)]
        if len(keys)>1 or keys and keys[0].text=="Esc":
            return False
        if keys and vision.PAGE_SCORE<keys[0].confidence<=1:
            return True
        if keys:
            # 弱读不能直接否决。仍须在同一区唯一定位完整 Alt，混入 Esc 则拒绝。
            current=scene_label(frame,("Alt","Esc"),ALT_AREA)
            return bool(current and current.text=="Alt")
    # 判断真实空白，不能把小字方差摊薄到整个扩区后当成无字。
    band=frame[y:b,x:r]
    if band.min()==band.max():
        return False
    text,score=vision.words_at(frame,ALT_TEXT)[0]
    if text=="Alt" and vision.PAGE_SCORE<score<=1:
        return True
    if text=="Esc":
        return False
    label=scene_label(frame,("Alt","Esc"),ALT_AREA)
    return bool(label and label.text=="Alt")


_AGENDA=(460,420,650,533)
_LOWER=(("城中动向",(364,545,540,647)),("阶段计划",(685,545,872,647)))


def _menu_rows(page):
    """要求本帧上排待办和下排任一菜单项，实测标签不再套另一组较窄的中心框。"""
    top=page.only(("待办事项",),_AGENDA)
    bottom=None
    for name,box in _LOWER:
        item=page.only((name,),box)
        if item and (not top or top.y<item.y):
            bottom=item
            break
    return top,bottom


def menu_labels(frame):
    """同帧补读主菜单两行，返回实测标签。仅供判页，齿轮和待办落点仍由各自入口复核。"""
    # 待办在上排，城中动向和阶段计划分属下排两格。留出字缘，不扩到相邻菜单行。
    if frame is None or frame.shape!=(1080,1920,3):
        return None
    title=vision.local_label(frame,("待办事项",),_AGENDA,heading=True)
    if not title:
        return None
    for name,box in _LOWER:
        below=vision.local_label(frame,(name,),box,heading=True)
        if below and title.y<below.y:
            return vision.Page((title,below))
    return None


def main_menu(frame,page=None):
    """沿用主菜单上排待办和下排动向或阶段计划的锚点。不会根据菜单底色猜测账号。"""
    from modules.session.navigation import panels
    if frame is None:
        return False
    if page is not None and all(_menu_rows(page)):
        return True
    boxes=panels.BOXES["agenda"][:3]
    x,y,r,b=boxes[0]
    if frame[y:b,x:r].std()>=6 and vision.fixed_page(frame,boxes).main_menu():
        return True
    return menu_labels(frame) is not None


def menu_evidence(frame):
    """只在菜单异常时汇报各排是否实读，不记录识别原文或昵称。"""
    labels=vision.frame_page(frame)
    if labels is None:
        labels=vision.sections(frame,(vision.text_area((364,420,872,647)),))
    top,bottom=_menu_rows(labels)
    return dict(menu_top=bool(top),menu_bottom=bool(bottom),menu_ready=bool(top and bottom and top.y<bottom.y),
                blocked_notice=bool(labels.blocking_notice()))


def menu_blocker(frame,page=None):
    """只在两排主菜单证据齐全后核实上层。单独的装饰边框不能否定菜单。

    先查本帧有名的弹层，再看实际文字。保留待处理提示与账号、费用的专门异常，
    不用识别出菜单替代入口、输入许可、操作结果或 UID 核验。
    """
    if not vision.clear_frame(frame):
        return "操作提示"
    if vision.login_reward_days(frame) is not None:
        return "月卡提示"
    if vision.lesson_card(frame):
        return "教学"
    if page is None:
        page=vision.frame_page(frame)
    if page is None:
        # 避开左上账号，覆盖原开局使用的提示区与按钮区。只读这次真实菜单上的文字。
        # 提示正文与按钮可能跨过原两块之间的缝隙，合并取景后只扩一次。
        page=vision.sections(frame,(position.expand((40,190,465,345)),
                                    position.expand((420,210,1490,1029))))
    page.safe()
    if page.blocking_notice() or page.has("确认","取消","是否","放弃","消耗","进入历练","暂停",
                                         "重新挑战","退出战斗","战斗中","挑战中","挑战失败","历练成功"):
        return "操作提示"
    if page.has("已获得","领取奖励","选择奖励","点击空白"):
        return "奖励提示"
    return ""


def verified_menu(frame,page=None):
    """公共交接和补点前只承认这张图上的主菜单及无冲突证据。"""
    return bool(main_menu(frame,page) and not menu_blocker(frame,page))


def require_menu(ctx,*,observe_only=False,reuse=False):
    """确认当前主菜单。只读交接允许一次消费刚核实的同一帧，不将它当作输入凭据。"""
    import weakref
    proof=vars(ctx).pop("_verified_menu_frame",None)
    if observe_only and reuse and proof:
        ctx.check()
        frame=proof[0]()
        if (ctx.can_reuse(frame) and not frame.flags.writeable and ctx.game is proof[1]
                and proof[2:]==(ctx.focus_epoch,ctx.delivered,ctx.task_id)):
            return
    for frame in retrying.samples(ctx,observe_only=observe_only,deadline=ctx.end,static=True):
        if frame is None or frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
            continue
        if not vision.clear_frame(frame):
            incidents.signal(ctx,"read",frame=frame,expected="主菜单",blocked_notice=True)
            continue
        try:
            page=vision.recognized(frame)
            if not main_menu(frame,page):
                page.safe()
                if page.blocking_notice():
                    incidents.signal(ctx,"blocked",frame=frame)
                    raise RuntimeError("主菜单出现待处理提示，未进入任务")
                incidents.signal(ctx,"read",frame=frame,expected="主菜单")
                continue
            blocked=menu_blocker(frame,page)
        except vision.TimedOverlay as error:
            incidents.signal(ctx,"read",frame=frame,error=error,expected="主菜单")
            continue
        if blocked:
            incidents.signal(ctx,"blocked",frame=frame,expected="主菜单",observed=blocked,
                             menu_ready=True,blocked_notice=True)
            continue
        ctx.check()
        if frame is ctx._frame and ctx.frame_epoch==ctx.focus_epoch and not ctx.focus_pending.is_set():
            if not frame.flags.writeable:
                ctx._verified_menu_frame=(weakref.ref(frame),ctx.game,ctx.focus_epoch,ctx.delivered,ctx.task_id)
            return
    incidents.signal(ctx,"timeout",expected="主菜单")
    raise RuntimeError("未核实开局主菜单，未从其他页面读取账号")
