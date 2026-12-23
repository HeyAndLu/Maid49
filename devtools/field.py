"""正式任务的单步导航与目标核对。每次仅操作当前前台游戏内已识别的控件。"""
import unicodedata

import vision
from devtools import affairs,passbook

# 供输入保护和进度记录使用。training 是历练页签，dismiss 是日常领取后的提示。
ACTIONS = (*affairs.ACTIONS,*passbook.ACTIONS,"coffee_map","vine_map","party_view","hero_tiers","hero_party","book_party",
           "enter","menu","todo","settings","battle","back","mode","lower","upper",
           "disconnect", "daily_back", "agenda_back", "postal", "mail_back", "square_back", "daily_pair",
           "agenda","roam","training","dismiss","supplies","preview","book_close","books","teleport","world",
           "book_walk","book_open",
           "book_enter", "book_fight", "book_map", "book_cards", "reach", "book_run",
           "reward_menu","reward_reach","reward_face","audit","book_exit",
           "roster_view","bindings","bindings_scroll","bindings_back",
           "hero_list", "hero_prepare", "hero_card", "hero_map", "hero_select",
           "hero_travel", "hero_walk", "hero_open", "hero_reach","hero_enter","hero_fight","hero_demo","hero_run","hero_full")


# 1.0.0.33 国服 1080p 图像设置顶栏，键鼠图标中心。限单步核对使用，不替用户修改任何键位。
KEYBOARD_TAB=(866,64)
# 与说明面板共用列表中部的空白滚动位。远离右列按键和右下角的重置入口。
KEYBOARD_SCROLL=(953,561)


def keyboard_header(page):
    """在完整设置页识别键鼠分类。返回固定标题作为观察锚点，识别不完整时返回空。"""
    vision.clear_navigation(page)
    # 实测标题的第二行“键鼠”在 .62 左右。用两行完整标题、右下角固定按钮和列表共同消除歧义。
    headings={t.text for t in page.labels if t.confidence>=.59 and abs(t.x-132)<=18
              and abs(t.y-{"设置":52,"键鼠":78}.get(t.text,-100))<=9}
    if (headings=={"设置","键鼠"} and page.only(("重置为默认",),(1580,955,1870,1023))
            and sum(42<=t.x<=480 and 147<=t.y<940 for t in page.labels)>=3
            and not page.has("重新绑定","按下任意","按下新的","请按下","是否重置")):
        return vision.Label("键鼠",134,78)
    return None


# 1080p 历练成功页按钮中心。再战只由连刷行内部发起，不暴露成可单独点击的命令。
RESULT_POINTS={"book_exit":vision.Label("退出历练",710,989),"book_again":vision.Label("再来一次",1224,989)}
RESULT_BOXES=((839,195,1080,261),(620,961,800,1016),(1134,961,1314,1016))


def target(page, action, frame=None, *, quota=None, tier=1):
    """核对页面并返回唯一操作目标。只有材料连刷的入口使用本次预算 quota。"""
    from devtools import gear,material_cards
    try:
        page.check_update()
    except vision.ResourcePrompt:
        # 恢复器把此查询用作只读错误码分类。其他弹窗绝不能被识别为断网 80。
        if action=="disconnect":
            return None
        raise
    if action in (*gear.NAMES,*material_cards.NAVIGABLE):
        # 保留确切的副本名称，二次验证时不能从当前页面改用另一张同价卡。
        from devtools import supplies
        return supplies.entrance(frame,page,stage=action,tier=tier,quota=quota)
    if action in affairs.ACTIONS:
        return affairs.target(page,action,frame)
    if action in passbook.ACTIONS:
        return passbook.target(page,action,frame)
    if action == "disconnect":
        # 仅一次性恢复允许关闭实机见过的错误码 80，其余阶段仍由 Page.safe 停止。
        # 单个“确认”实测约 0.56，必须同时复核完整提示、错误码和各行位置，禁止套用其他询问。
        expected = (("提示", 608, 338, .60), ("网络波动，连接已断开，请重新登录", 960, 516, .84),
                    ("错误码:80", 960, 544, .72), ("确认", 960, 720, .55))
        labels = sorted((t for t in page.labels if 540 <= t.x <= 1380 and 310 <= t.y <= 765),
                        key=lambda t: t.y)
        if (len(labels) == 4 and not page.has("验证码", "扫码", "登录账号", "同意", "购买", "支付", "取消")
                and all(t.text == word and abs(t.x-x) <= 16 and abs(t.y-y) <= 9 and t.confidence >= score
                        for t, (word, x, y, score) in zip(labels, expected))):
            return labels[-1]
        return None
    if action == "mail_back":
        # 不触碰任何附件、删除或写信按钮，只有正确的邮箱标题和空闲收件箱才允许按 Esc。
        if page.safe().mail() and not page.has("确认", "取消", "点击空白区域关闭", "是否"):
            if page.local_mail():
                return vision.Label("邮件",136,67)
            return page.only(("邮件", "雀鸟邮政", "邮箱", "邮件箱", "收件箱"), (20, 15, 480, 130))
        return None
    # 弹窗后仍可能读到列表和探索快捷键，不能沿用这些位置。
    if (action in ("menu", "agenda")
            and page.has("取消", "请确认", "确认消耗", "重新挑战", "点击空白区域关闭")):
        return None
    if action == "settings":
        return vision.settings_gear(page, frame)
    if action == "postal":
        return vision.envelope(page, frame)
    if action == "daily_back":
        # 仅从待办事项的城中漫游顶层返回，不代替用户取消或确认任何弹窗。
        if (page.safe().daily() and page.only(("待办事项",), (65, 20, 245, 65))
                and not page.has("确认", "取消", "点击空白区域关闭", "已获得", "放弃")):
            return page.only(("城中漫游",), (65, 66, 245, 125))
        return None
    if action == "preview":
        from devtools import supplies
        return supplies.lens(frame, page)
    if action == "book_close" and page.only(("道具详情",), (450, 210, 640, 280)):
        # 只按 Esc 离开材料说明，不操作下方思绪兑换或来源链接。
        return page.only(("《万物研究》精通篇",), (820, 275, 1115, 349))
    if action == "books":
        from devtools import supplies
        return supplies.books(frame, page, quota=quota)
    if action == "agenda_back":
        # 只从历练顶层返回，用标题复查 Esc 前后状态，不关闭领取、放弃或耗费弹窗。
        if (page.safe().only(("待办事项",), (65, 20, 245, 65))
                and not page.has("确认", "取消", "放弃", "点击空白区域关闭", "领取奖励", "进入历练")):
            return page.only(("历练",), (65, 66, 245, 125))
    if (action in RESULT_POINTS and page.safe().only(("历练成功",), (800, 188, 1120, 270))
            and not page.has("确认", "取消", "放弃奖励", "点击空白区域关闭")):
        # 成功标题和对应按钮即可区分左右，不等掉落物动画或“获得”字样。
        button=RESULT_POINTS[action]
        if page.only((button.text,), (button.x-114,952,button.x+114,1022)):
            return button
    if action == "hero_enter":
        from devtools import hero, supplies
        return supplies.entrance(frame,page,stage=hero.NAME,tier=tier,quota=quota)
    if action == "book_enter":
        from devtools import supplies
        return supplies.entrance(frame, page, quota=quota,tier=tier)
    if action == "hero_travel":
        from devtools import supplies, hero
        return supplies.teleport(page,stage=hero.NAME)
    if action in ("hero_walk","hero_open"):
        from devtools import hero
        return hero.hourglass(page,action)
    if action == "teleport":
        from devtools import supplies
        return supplies.teleport(page)
    if action == "book_walk" and page.safe().world():
        # 快速移动到材料本后，沙漏正前方有“实战锻炼 / 日常筹备”双行文字。
        name = page.only(("实战锻炼",), (575, 156, 1130, 475))
        if (name and page.only(("日常筹备",), (name.x-50, name.y+12, name.x+50, name.y+52))
                and not any(1000 < t.x < 1540 and 475 < t.y < 705 for t in page.labels)):
            return name
    if action == "book_open" and page.safe().world():
        from devtools import hero
        return hero.gate(page,"实战锻炼","日常筹备",(570,110,1140,445))
    if action == "reward_menu" and page.safe().world() and not page.has("确认", "取消", "花费"):
        # 只识别战后奖励入口，不在此处确认费用。
        return page.only(("领取奖励",), (1050, 520, 1235, 610))
    if action == "dismiss" and page.safe().obtained():
        return page.only(("点击空白区域关闭",), (700, 930, 1220, 1040))
    if action == "agenda" and page.safe().main_menu():
        # 入口由两行菜单共同确认，点击对应文字所在的整张功能卡。
        return page.only(("待办事项",), (480, 440, 615, 510))
    if action == "hero_card":
        from devtools import hero
        return hero.card(frame,page)
    if action in ("hero_list","gear_list","supplies"):
        # 新增行装后左栏可滚动，标题及说明必须出现在同一行。整列平移不改变分类的实际含义。
        if (not page.safe().only(("待办事项",), (65,20,245,65))
                or not page.only(("历练",), (65,66,245,125))
                or page.has("确认","取消","领取","进入历练","点击空白区域关闭","放弃","弹窗","重新挑战")):
            return None
        # 分类列表随账号进度上下移位。四字标题在左栏唯一即可定位，副标题和其他栏目不参与。
        title={"supplies":"日常筹备","gear_list":"行装整顿","hero_list":"手法积累"}[action]
        return material_cards.section_title(page,title,(269,283,458,817))
    if action in ("roam", "training") and page.safe().only(("待办事项",), (60, 15, 230, 65)):
        # 不同解锁进度下有三至五个页签。只认同一行完整名称，不触碰右侧的“前往”。
        if action == "roam":
            # 页签图标常被识别成“给”。只取固定框的后缀，实际点击文字中心，不跟着图标漂移。
            if sum(1 for t in page.labels if 300<t.x<470 and abs(t.y-240)<22
                   and vision.tab_word(t,("城中漫游",)))==1:
                return vision.Label("城中漫游",400,240)
            return None
        # 图标可能并入文字。按固定页签位置与完整后缀双重核对，两字“历练”得分约 0.64。
        name, positions = "历练", (664,)
        # 漫游页读作“通历练”最低约 0.56。识别完整后缀且处于页签行时只允许切页。
        found = [t for t in page.labels if vision.tab_word(t,(name,)) and any(abs(t.x-x)<52 for x in positions)
                 and abs(t.y-240) < 20]
        if len(found) == 1:
            # 忽略页签前面的图标误字，保留读出的位置供两帧检查。
            return vision.Label(name, found[0].x, found[0].y, found[0].confidence)
    if action in ("bindings_scroll","bindings_back"):
        return keyboard_header(page)
    if action=="bindings":
        # 只在图像设置首页进入键鼠页，不依赖战斗设置开关，也不触碰下方可编辑的绑定。
        return vision.Label("键鼠标签",*KEYBOARD_TAB) if (vision.clear_navigation(page).graphics()
                    and page.only(("设置",),(60,24,205,68)) and not page.dialog()) else None
    if action == "battle" and page.safe().graphics():
        # 国服 1.0.0.31 的 PC 版横排战斗标签，位于 E 键标记左侧。
        return vision.Label("战斗标签", 1224, 64)
    if action in ("back", "mode", "lower", "upper"):
        from devtools import combat
        if action == "back" and page.safe().main_menu():
            return page.only(("待办事项",), (480, 440, 615, 510))
        return combat.mode_row(page)
    if action in ("menu","todo") and page.safe().dialog():
        raise RuntimeError("探索界面上还有未核实的弹窗，未打开菜单")
    if action in ("menu", "todo") and page.safe().world():
        # 键盘导航使用右上角稳定的 Alt 标记作为复查位置，绝不点击这个图标。
        # 实机深色背景会漏掉 Alt。统一使用稳定的下方探索快捷键核对前后帧。
        return (page.only(("功能轮盘",), (1650, 1010, 1880, 1060))
                or page.only(("Alt",), (1750, 55, 1900, 150)))
    if action == "enter":
        # 仅限账号已由本人登录的开始页。单独用右栏辨认页面不足以确认中心按钮。
        if (not page.at_start() or page.blocking_notice()
                or page.has("验证码", "扫码", "登录", "同意", "更新", "购买", "领取", "协议",
                            "充值", "确认", "取消", "重试", "断开", "支付", "选择服务器")):
            return None
        # 实机中部只有标题和渐变英文。中央出现第三种文字时，不得借后面的开始页继续操作。
        for t in page.labels:
            if 360 <= t.x <= 1560 and 180 <= t.y <= 920:
                # 动画亮部穿过「白」字时会漏字或把它读成其他偏旁，只允许标题原处这一个字变化。
                if 908 <= t.x <= 1012 and 473 <= t.y <= 522 and _title_text(t):
                    continue
                # 1.0.0.33 实测白色标题下有一行细小的 SILVER PALACE，会被读成零散片段。
                # 只接受标题正下方这条窄行，必须同时有完整的英文按钮，发送前另核对白色标题笔画。
                if 852 <= t.x <= 1068 and 551 <= t.y <= 568 and len(t.text)<=13 and not any(
                        "\u4e00"<=ch<="\u9fff" for ch in t.text):
                    continue
                piece=unicodedata.normalize("NFKC",t.text)
                if not (695 < t.x < 1220 and 738 <= t.y <= 788 and piece.isascii()
                        and len(piece)<=16 and piece.strip("()[]-.").isalpha()):
                    return None
        # 开始字样会渐变，OCR 可能返回三个分词或整行。坐标由国服 1.0.0.31 实机标定。
        words = "".join(unicodedata.normalize("NFKC", t.text.upper()) for t in sorted(page.labels, key=lambda t: t.x)
                        if 695 < t.x < 1220 and 738 <= t.y <= 788)
        if frame is not None and words not in ("CLICKTOSTART", "CLICKSTART"):
            # 文字渐变时检测器实测会只读到 START，按实测边框单独复查整行。
            words = start_words(frame)
        if words in ("CLICKTOSTART", "CLICKSTART"):
            return vision.Label("已登录开始", 960, 763)
    return None


def _title_text(label):
    """对中央原位的国服标题做容错。沿用原先实测缺首字的证据，其余错一字必须超过六十分。"""
    return bool(len(label.text) in (3,4) and label.text.endswith("银之城") and label.confidence>=.54
                or vision.page_word(label.text,label.confidence,("白银之城",)))


def title_blocked(page):
    """从本帧局部或完整文字页查找阻断提示。返回真时禁止唤醒，更新与身份验证按原规则直接交还。"""
    page.check_update()
    return page.blocking_notice() or page.has(
        "验证码","验证身份","扫码","登录","密码","同意","协议","确认","取消","更新","充值","支付",
        "购买","重试","断开","连接失败","选择服务器","维护","修复游戏","是否退出","领取","实名","公告详情")


def signed_title(page,frame):
    """分身中已登录但英文未显示的国服开始页。只核对四个菜单、标题笔画、中央空白与风险提示。"""
    if frame is None or frame.shape!=(1080,1920,3) or not page.at_start() or title_blocked(page):
        return False
    # 国服 1080p 实测。右侧四项横向误差至多 17、纵向至多 13 像素。只识别，不点击该列。
    for name,y in (("公告",274),("设置",374),("登出",473),("退出",998)):
        if not any(t.text==name and abs(t.x-1858)<=17 and abs(t.y-y)<=13 and t.confidence>=.54
                   for t in page.labels):
            return False
    # 标题正常约 9300 个近白像素，亮部可能遮掉第一字。中央有其他文字时，不能用背景标题放行。
    middle=[t for t in page.labels if 360<=t.x<=1560 and 171<=t.y<=920]
    title=[t for t in middle if 908<=t.x<=1012 and 472<=t.y<=522 and _title_text(t)]
    if len(title)!=1 or (frame[445:560,750:1170].min(2)>218).sum()<4300:
        return False
    return all(t is title[0] or (852<=t.x<=1068 and 551<=t.y<=568 and len(t.text)<=13
                                 and t.text.isascii()) for t in middle)


def title_wake_allowed(ctx,page,frame):
    """仅限首次预检、原焦点代次和临时授权。按钮在按下前出现就取消唤醒，另取两帧确认。"""
    if (ctx.task_id!="preflight" or ctx.phase!="enter" or
            vars(ctx).get("_title_wake")!=ctx.focus_epoch or not page.at_start()):
        return False
    if target(page,"enter",frame):
        from devtools import screen_guard
        raise screen_guard.TitleChanged("原标题已显示开始按钮，未发送唤醒",button=True)
    return signed_title(page,frame)


def start_words(frame):
    """返回已登录首页单独识别出的英文，其他内容或低分结果均不能用作进入依据。"""
    # 1080p 实测最暗阶段原裁剪缺 K。上下保留字缘，取完整一行，不能仅用 START 或部分单词。
    # 仅当第一次没有读全时，按实机暗帧边框在同一图片上重裁一次，绝不延用前一帧的结果。
    for part in (frame[734:792,736:1185],frame[738:789,729:1190]):
        results, _ = vision.reader().text_recognizer([part])
        if len(results)==1 and vision.PAGE_SCORE < results[0][1] <= 1:
            words="".join(unicodedata.normalize("NFKC",results[0][0].upper()).split())
            if words=="CLICKTOSTART":
                return words
    return ""


def _start_ready(ctx):
    """只在已登录的开始页等待英文渐变稳定。最多观察十二帧，不触碰账号登录或验证。"""
    # 遇到更新或账号验证时交给玩家处理。开始文字渐变时原地等待，不重发已经按过的点击。
    prior=vision.recent(ctx)
    for index in range(12):
        ctx.check()
        if not index and prior and prior[1].at_start():
            frame,page=prior
        else:
            # 标题渐隐时沿用本阶段十二次观察的上限。暗场只消耗一次观察，不复用此前的按钮。
            from devtools import duel
            frame=duel.sample(ctx)
            if frame is None:
                ctx.wait(.12)
                continue
            page=vision.scan(frame)
        page.check_update()
        if page.has("验证码","扫码","登录","同意","更新","购买","充值","确认","取消","重试","断开","支付","协议"):
            raise RuntimeError("未识别到预期的已登录开始页")
        if vars(ctx).get("_title_wake") is not None:
            if title_wake_allowed(ctx,page,frame):
                return frame,vision.Label("已登录标题",960,763)
        elif page.at_start() and (current:=target(page,"enter",frame)):
            return frame,current
        elif "_title_cursor" in vars(ctx) and signed_title(page,frame):
            from devtools import screen_guard
            raise screen_guard.TitleChanged("已登录标题的开始字样正在渐变，尚未按下")
        ctx.wait(.12)
    if "_title_cursor" in vars(ctx) or "_reentry_epoch" in vars(ctx):
        from devtools import screen_guard
        raise screen_guard.TitleChanged("开始页字样尚未稳定，未按下")
    raise RuntimeError("未读清已登录首页的开始文字，未点击")


def _navigation_ready(ctx,action):
    """目标菜单已经出现就直接用，识别不到时先等，再看下一帧。"""
    prior=vision.recent(ctx) if action!="mail_back" else None
    for frame in vision.samples(ctx,attempts=6,initial=prior[0] if prior else None,notify_after=2):
        if frame is None:
            continue
        if action=="mail_back":
            # 长信可能让上次回读过期。用新帧核实收件箱，按下前再看一帧。
            from devtools import chores,feedback
            try:
                page=chores._safe(chores.mail_page(frame,expected=True,ctx=ctx))
            except vision.TimedOverlay as exc:
                feedback.detail(ctx,getattr(exc,"code","mail_cover"))
                continue
            except vision.ResourcePrompt:
                feedback.detail(ctx,"mail_blocked")
                raise
        else:
            page=vision.recognized(frame)
        page=vision.clear_navigation(page)
        current=target(page,action,frame)
        ctx.check()
        if current:
            if action=="mail_back" and not frame.flags.writeable:
                ctx._mail_read=(frame,page)
            return frame,current
    if action=="mail_back":
        from devtools import menu_recovery
        raise menu_recovery.Unreadable("多次重读仍未核实收件箱，未按返回")
    raise RuntimeError("未识别到预期的操作入口，重新读取后仍未确认")


def step(ctx, action, *, quota=None):
    """使用同一份可选预算核对两帧目标，并在动作前检查画面变化。只执行一次。"""
    ctx.phase = action
    if action in passbook.ACTIONS:
        passbook.send(ctx,passbook.wait(ctx,action),action)
        return
    if action in affairs.WALK_SECONDS or action in ("coffee_open","vine_open"):
        # 独立的单步入口与完整活动共用同一地标复核，只有在按键前识别到目标才有动作许可。
        return affairs.send(ctx,*affairs.wait(ctx,(action,)))
    if action == "enter":
        frame, second = _start_ready(ctx)
    elif action in vision.NAVIGATION and quota is None:
        frame,second=_navigation_ready(ctx,action)
    else:
        # 每次只核对本次动作、档位与额度。任一帧丢字就重建前后帧，不能把不同场景拼成一组。
        first=None
        epoch=ctx.focus_epoch
        for frame in vision.pairs(ctx,pause=.13):
            if frame is None or epoch!=ctx.focus_epoch or ctx.frame_epoch!=epoch:
                first=None
                epoch=ctx.focus_epoch
                continue
            page=vision.recognized(frame)
            page.check_update()
            try:
                second=target(page,action,frame,quota=quota)
            except vision.TimedOverlay:
                first=None
                continue
            ctx.check()
            if (first and first.near(second) and ctx.focus_epoch==epoch and not ctx.focus_pending.is_set()
                    and frame is ctx._frame):
                break
            first=second
        else:
            raise RuntimeError("多次双帧核对仍未确认同一操作入口，未发送动作")
    # 开始页英文在闪烁，复核同一页右侧固定设置标签。其他按钮直接核对落点。
    anchor = vision.Label("设置", 1858, 377) if action == "enter" else second
    if action == "disconnect":
        # 网络提示的确认按钮有扫光，实测暗字约占 9%，位置不随扫光变化。正文和错误码不得改变。
        import cv2
        old=frame[700:740,916:1004].mean(2)<110
        def unchanged_notice(recent):
            """必须仍为同一 80 提示，且正文与确认原位一致。仅容许扫光，绝不重发。"""
            page=vision.recognized(recent).check_update()
            new=recent[700:740,916:1004].mean(2)<110
            return (second.near(target(page,"disconnect")) and .045<new.mean()<.20
                    and (old!=new).mean()<=.025
                    and cv2.absdiff(frame[496:560,730:1190],recent[496:560,730:1190]).mean()<=4)
        vision.require_view(ctx,unchanged_notice,"断线提示与错误码 80")
        anchor = vision.Label("断线错误码", 960, 544)
    if action in ("teleport","hero_travel"):
        # 地图“快速移动”按钮有扫光，核对深色文字及其上方的固定消耗行，不采信底色。
        before = frame[973:1007, 1571:1682].mean(2) < 110
        # 只等同一按钮的字形恢复，传送本身在这几次读取期间尚未发送。
        def unchanged_move(fresh):
            """对传送键的同名文字、原位置和整行轮廓复核，不在这里点击。"""
            after=fresh[973:1007,1571:1682].mean(2)<110
            return (.03<after.mean()<.5 and (before!=after).mean()<=.05 and
                    second.near(target(vision.recognized(fresh),action,fresh,quota=quota)))
        vision.require_view(ctx,unchanged_move,"快速移动文字")
        anchor = vision.Label("消耗精力", 1626, 924)
    # 普通菜单的落点检查已集中在发送前，避免更换原帧造成相同页面重复 OCR。
    verified=(frame if action in vision.NAVIGATION else
              vision.unchanged(ctx,frame,anchor,progressive=action not in ("enter","disconnect","teleport","hero_travel")))
    if action in ("vine_skip","vine_leave_offer","vine_lesson_seal","vine_lesson_lager","vine_lesson_crown","vine_lesson_moon"):
        # 首局教学仅处理当局产生的线索，必须在落点检查的新帧中再次核对完整教学与数字。
        final=target(vision.scan(verified),action,verified)
        if not second.near(final):
            raise RuntimeError("教学线索、可选行程或提示已改变，未操作")
        ctx.check()
        ctx.click(final.x,final.y)
        return
    if action in ("book_walk","hero_walk"):
        ctx.key("forward", .72)
        return
    if action in ("book_open", "hero_open", "reward_menu"):
        ctx.key("interact", .085)
        return
    if action in ("lower", "upper"):
        # PC 实测每刻度仅约 20 像素，移动六格可看清第五项，落点远离下拉按钮。
        ctx.scroll_at(520,second.y,-6 if action=="lower" else 6)
        return
    if action=="bindings_scroll":
        # 本次只滚一段，不触碰键帽。下一步必须重新确认标题并读取列表。
        ctx.scroll_at(*KEYBOARD_SCROLL,-30)
        return
    if action=="bindings_back":
        # 退出只读核对页，仅按一次 Esc，绝不使用“重置为默认”旁的操作按钮。
        ctx.key("esc",.075)
        return
    if action=="coffee_info_read":
        # 光标落在已核对的说明正文中间，仅滚动这一个窗口，不点击行程或加号。
        ctx.scroll_at(953,561,-5)
        return
    if action in ("coffee_info_back","coffee_back","vine_room_back","vine_lobby_back"):
        ctx.key("esc",.065)
        return
    if action=="mail_back":
        try:
            ctx.key("esc",.075)
        finally:
            ctx._mail_read=None
        return
    if action in ("menu", "todo", "back", "book_close", "agenda_back", "daily_back","hub_back","affairs_back","affairs_map_back"):
        ctx.key("f2" if action == "todo" else "esc", .075)
        return
    if action == "training":
        # 识别用文字中心，实际点击同一页签偏左的图案，避免下次打开时挡住文字。
        from devtools import energy
        ctx.click(*energy.TAB_POINT)
        return
    ctx.click(second.x, second.y)
