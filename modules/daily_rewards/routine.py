"""城中漫游及邮箱。仅点击明确标为领取的免费按钮，不靠绝对坐标猜宝箱。"""
import re
from modules.control.vision import position, vision
from modules.daily_rewards import locate

import cv2
import numpy as np


# 既有图文资料显示任务列表在右，奖励进度在左。未标文字的图标留给实测标定。
ROWS = (975, 125, 1890, 1035)
MILESTONES = (50, 160, 940, 1030)
FOOTER = (45, 790, 1880, 1050)
NAV = (35, 55, 1850, 1025)
BULK = ("一键领取", "全部领取")

# 国服实测菱形图标随分辨率可能读成中点或货币符。总进度和任务领取必须采用同一规则。
PROGRESS = re.compile(r"[·¥￥]?进度[:：]?([0-9]{1,5})[/／]([0-9]{1,5})")
USAGE_AREA=(480,295,980,900)


def progress_title(page,frame=None):
    """只取漫游列表这一条完整任务名，不以标题中的数字核销任何消费。"""
    if not page.has("累计消耗150点精力"):
        return None
    return locate.caption(page,("累计消耗150点精力",),USAGE_AREA,frame=frame)


def progress_clipped(page,title):
    """第四行只露出标题时，缺失的进度不在列表视口内。已有同一行进度时仍按实读优先。"""
    if not title:
        return False
    top=page.only(("待办事项",),(65,20,245,65))
    # 实机列表底边约在页眉中心下方 816，进度上沿至少低于标题 50。随本帧页眉一起平移。
    return bool(top and title.y+50>top.y+816 and not any(
        title.y+50<=item.y<=title.y+95 and position.inside(item.x,item.y,USAGE_AREA)
        and ("进度" in item.text or "/" in item.text or "／" in item.text) for item in page.labels))


def energy_progress(page,frame=None,*,title=None):
    """从漫游任务的同一行读取累计消耗，缺失或有歧义时返回空。此值不参与余额和扣费核账。"""
    if not page.daily() or not page.only(("待办事项",), (65, 20, 245, 65)):
        return None
    # 实测标题下约 74 像素为本行进度。位移后仍只核标题所属的这一行。
    if title is None:
        title=progress_title(page,frame)
    if not title:
        return None
    def belongs(mark):
        if not position.inside(mark.x,mark.y,USAGE_AREA):
            return False
        if 50<=mark.y-title.y<=95:
            return True
        # 标题到进度约 74，下一张任务卡相隔 168。框心抖动时以实际行高和上下次序确认同一卡。
        if not mark.bounds or not title.bounds or not title.bounds[3]<=mark.y<title.y+168:
            return False
        return mark.bounds[1]<title.y+95 and mark.bounds[3]>title.y+50
    rows = [t for t in page.labels if belongs(t) and ("进度" in t.text or "/" in t.text or "／" in t.text)]
    if len(rows)==1 and rows[0].bounds and vision.PAGE_SCORE<rows[0].confidence<=1:
        reading = PROGRESS.fullmatch(rows[0].text)
        if reading and reading[2] == "150" and len(reading[1]) <= 3 and int(reading[1]) <= 150:
            return int(reading[1])
    if frame is None or len(rows)>1 or title.sample is not None:
        return None
    # 仅由本行标题引导补读。不能从其他行借用同一分母，旧数字与新读数相悖时不写入。
    if rows and rows[0].bounds:
        l,t,r,b=rows[0].bounds
        boxes=tuple((l-d,t-d,r+d,b+d) for d in (4,8,12))
    else:
        l=title.bounds[0] if title.bounds else title.x-100
        boxes=((l-8,title.y+49,l+232,title.y+99),(l-16,title.y+44,l+250,title.y+102))
    word=vision.local_value(frame,boxes,PROGRESS,min_score=locate.PAGE_MIN,require_bounds=True)
    match=PROGRESS.fullmatch(word or "")
    if not match or match[2]!="150" or len(match[1])>3 or int(match[1])>150:
        return None
    if rows and PROGRESS.fullmatch(rows[0].text) and re.findall(r"\d+",rows[0].text)!=[match[1],match[2]]:
        return None
    # 仍按实测进度行定位，不能在最后一步用按钮默认分数拒绝已经互证的展示数字。
    variants=tuple(dict.fromkeys((word,word.replace(":","："))))
    label=locate.caption(vision.Page(()),variants,boxes[0],frame=frame)
    if (not label or not belongs(label) or rows and rows[0].bounds
            and max(rows[0].bounds[1],label.bounds[1])>=min(rows[0].bounds[3],label.bounds[3])):
        return None
    return int(match[1])


def finished(page, frame):
    """输入漫游页及标准画面。总分达到 100 且五个圆形图标均有对勾才判已领完。"""
    # 实机静态数字 100 的读数浮动到 0.64，不能复用可点击按钮的筛选阈值。
    # 这里的数字仅用于拒绝重复领取，必须另外满足五档图形和页名校验。
    from modules.daily_rewards import footprints
    meter=footprints.read(frame,page)
    return bool(meter and meter.complete)


def checked(frame,y,*,x=328):
    """核对 1080p 漫游页给定纵坐标上的双线对勾。仅供判断领取回执，不用于点击定位。"""
    # 国服 1080p 对勾位于 x=328，实测亮度均值 121 至 136，圆底约 48。
    # 用双线与周围的亮度差排除纯色圆、宝箱和未渲染完的动画。
    mask = np.zeros((52, 52), np.uint8)
    cv2.polylines(mask, [np.array([(12, 24), (23, 34), (41, 16)], np.int32)], False, 1, 2)
    if not (26<=x<=1894 and 26<=y<=1054):
        return False
    region=frame[y-26:y+26,x-26:x+26]
    tile=cv2.cvtColor(region,cv2.COLOR_BGR2GRAY)
    if tile.shape!=mask.shape:
        return False
    # 看当前实测勾选框上下两端是否都有蓝色圆底。100 分进度箭头只在中部发亮，
    # 上下两段蓝色覆盖实测 3% 和 0%；已领取的三个圆章两段都超过 75%。
    blue=region[:,:,0].astype(np.int16)-region[:,:,2]
    if any((edge>12).mean()<.35 for edge in (blue[:13],blue[-13:])):
        return False
    marks = tile[mask != 0]
    if marks.mean()-tile[mask==0].mean()>=50 and (marks>90).mean()>=.55:
        return True
    # 只在本档图标内部对齐双线。原笔宽为 2，给两倍笔宽的位移空间，不能分别平移两臂。
    margin=4
    core=mask[margin:-margin,margin:-margin]
    _,_,_,(x0,y0)=cv2.minMaxLoc(cv2.matchTemplate(tile,core,cv2.TM_CCOEFF_NORMED))
    if (x0,y0)==(margin,margin):
        return False
    ys,xs=np.nonzero(core)
    shifted=tile[ys+y0,xs+x0]
    background=(float(tile.sum())-float(shifted.sum()))/(tile.size-shifted.size)
    if background>=90:  # 偏移时另核暗圆底，不从尚在发亮的礼物图案中找勾。
        return False
    # 以实测转折点 x=23 分臂。偏移补证时两臂必须各自达到原有的亮度差和覆盖率。
    left=xs+margin<=23
    return all(arm.mean()-background>=50 and (arm>90).mean()>=.55
               for arm in (shifted[left],shifted[~left]))


def candidates(page, kind):
    """按任务返回允许点击的按钮与动作类型，遇到其他页面一律报错。"""
    page.safe()
    if kind == "mail":
        if not page.mail():
            raise RuntimeError("请打开雀鸟邮政的收件箱，未识别到邮箱")
        if page.local_mail():
            # 旧入口只看文字，不能判断实机按钮是否灰色。领取交由带像素校验的日常模块。
            return "邮件", []
        bulk = page.only(BULK, FOOTER)
        return ("领取邮件附件", [bulk]) if bulk else ("邮件", [])
    if kind != "daily":
        raise RuntimeError("未知日常任务")
    if page.main_menu():
        from modules.session.navigation import field
        title=field.menu_title(page,control=True)
        return "进入待办事项", [title] if title else []
    if not page.daily():
        entry = page.only(("城中漫游",), NAV)
        if entry and (page.has("待办事项") or page.only(("待办事项",),(65,20,245,65))):
            return "进入城中漫游", [entry]
        raise RuntimeError("请打开待办事项中的城中漫游，未确认任务页")
    bulk = page.only(BULK, FOOTER)
    if bulk:
        return "领取漫游奖励", [bulk]
    rows = [t for t in page.buttons(("领取", "领取足迹", "可领取"),position.expand(ROWS))
            if any(position.near(t.x,t.y,1544,y) for y in (366,534,702))]
    if rows:
        return "领取任务足迹", rows
    return "领取档位奖励", page.buttons(("领取奖励", "领取", "可领取"),position.expand(MILESTONES))


def run(ctx,kind):
    """旧单项调用沿用正式任务的日常控制器，统一补读与回执。旧参数不含足迹选项，不自动扩大领取。"""
    from modules.daily_rewards import chores
    if kind not in ("mail","daily") or ctx.task_id!=kind or not ctx.writable:
        raise ValueError("旧日常入口与当前任务不符，未操作")
    return chores.run(ctx,kind,footprints=False)
