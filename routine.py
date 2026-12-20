"""城中漫游及邮箱。仅点击明确标为领取的免费按钮，不靠绝对坐标猜宝箱。"""
import re

import cv2
import numpy as np
from vision import scan, unchanged
from devtools import field, frame_wait

# 既有图文资料显示任务列表在右，奖励进度在左。未标文字的图标留给实测标定。
ROWS = (975, 125, 1890, 1035)
MILESTONES = (50, 160, 940, 1030)
FOOTER = (45, 790, 1880, 1050)
NAV = (35, 55, 1850, 1025)
BULK = ("一键领取", "全部领取")

# 国服实测菱形图标随分辨率可能读成中点或货币符。总进度和任务领取必须采用同一规则。
PROGRESS = re.compile(r"[·¥￥]?进度:?([0-9]{1,5})/([0-9]{1,5})")


def energy_progress(page):
    """从漫游任务的同一行读取累计消耗，缺失或有歧义时返回空。此值不参与余额和扣费核账。"""
    if not page.daily() or not page.only(("待办事项",), (65, 20, 245, 65)):
        return None
    # 国服任务行高约 167 像素。标题下 74 像素为进度，左侧的里程档位不在此范围。
    title = page.only(("累计消耗150点精力",), (480, 295, 980, 900))
    if not title:
        return None
    rows = [t for t in page.labels if 480 <= t.x <= 980 and 50 <= t.y-title.y <= 95
            and "/150" in t.text]
    if len(rows) == 1 and rows[0].confidence >= .76:
        reading = PROGRESS.fullmatch(rows[0].text)
        if reading and reading[2] == "150" and len(reading[1]) <= 3 and int(reading[1]) <= 150:
            return int(reading[1])
    return None


def finished(page, frame):
    """输入漫游页及标准画面。总分达到 100 且五个圆形图标均有对勾才判已领完。"""
    # 实机静态数字 100 的读数浮动到 0.64，不能复用可点击按钮的筛选阈值。
    # 这里的数字仅用于拒绝重复领取，必须另外满足五档图形和页名校验。
    totals = [t for t in page.labels if 335 <= t.x <= 430 and 775 <= t.y <= 860]
    # 实机领满后仍可能显示 130。沿用漫游五档核验的得分范围，并要求每一档都已经打勾。
    if (not page.daily() or len(totals)!=1 or totals[0].confidence<.58
            or not re.fullmatch(r"[1-9][0-9]{2}",totals[0].text)):
        return False
    return all(checked(frame,y) for y in (342,429,516,602,688))


def checked(frame,y):
    """核对 1080p 漫游页给定纵坐标上的双线对勾。仅供判断领取回执，不用于点击定位。"""
    # 国服 1080p 对勾位于 x=328，实测亮度均值 121 至 136，圆底约 48。
    # 用双线与周围的亮度差排除纯色圆、宝箱和未渲染完的动画。
    mask = np.zeros((52, 52), np.uint8)
    cv2.polylines(mask, [np.array([(12, 24), (23, 34), (41, 16)], np.int32)], False, 1, 2)
    tile = cv2.cvtColor(frame[y-26:y+26, 302:354], cv2.COLOR_BGR2GRAY)
    marks = tile[mask != 0]
    return bool(marks.mean()-tile[mask==0].mean()>=50 and (marks>90).mean()>=.55)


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
        return "进入待办事项", [page.only(("待办事项",), (480, 440, 615, 510))]
    if not page.daily():
        entry = page.only(("城中漫游",), NAV)
        if entry and page.has("待办事项"):
            return "进入城中漫游", [entry]
        raise RuntimeError("请打开待办事项中的城中漫游，未确认任务页")
    bulk = page.only(BULK, FOOTER)
    if bulk:
        return "领取漫游奖励", [bulk]
    rows = page.buttons(("领取", "领取足迹", "可领取"), ROWS)
    if rows:
        return "领取任务足迹", rows
    return "领取档位奖励", page.buttons(("领取奖励", "领取", "可领取"), MILESTONES)


def run(ctx, kind):
    """最多处理十条任务、五档奖励及三步导航，按钮没有变化时不重复点击。"""
    clicks = 0
    last = None
    for index in range(18):
        ctx.check()
        initial = ctx.frame()
        first = scan(initial).safe()
        if kind == "daily" and first.world():
            # 只在启动的第一步允许从城市按 Esc。弹窗、未完成材料结算和误退后均不能重进。
            if index or first.has("领取奖励", "确认", "取消", "对话", "击败所有敌人", "暂停中"):
                raise RuntimeError("当前不是空闲城市画面，未进入城中漫游")
            field.step(ctx, "menu")
            frame_wait.wait_for(ctx, lambda p: p.main_menu(), "主菜单")
            continue
        if kind == "daily" and finished(first, initial):
            # 已领取状态同样需要另一帧复查，避免把过渡画面当成当天已完成。
            ctx.wait(.18)
            again = ctx.frame()
            if finished(scan(again).safe(), again):
                return "城中漫游已满 100 分，五档均已领取，不再点击"
            raise RuntimeError("漫游档位状态尚未稳定，未点击")
        action, choices = candidates(first, kind)
        if not choices:
            if clicks:
                return f"已点击 {clicks} 次领取，当前未发现可识别的领取按钮，请核对图标奖励"
            return "未找到带文字的领取按钮，没有执行领取"
        target = choices[0]
        if target.near(last):
            raise RuntimeError("领取按钮仍在原位，未重复点击，请检查领取结果")
        ctx.wait(.18)
        frame = ctx.frame()
        second = scan(frame)
        action2, again = candidates(second, kind)
        if action != action2 or not again or not target.near(again[0]):
            raise RuntimeError("两次识别的按钮不一致，未点击")
        unchanged(ctx, frame, again[0])
        ctx.log(action)
        ctx.click(again[0].x, again[0].y)
        ctx.wait(1.1)
        last = target
        if action in ("进入城中漫游", "进入待办事项"):
            continue
        clicks += 1
        # 领取后只做只读核对。弹窗没有明确的安全退出方法时交还用户。
        result = scan(ctx.frame())
        if result.has("获得物品", "获得奖励", "领取成功", "恭喜获得"):
            return f"检测到奖励提示，已点击 {clicks} 次领取，请核对并关闭提示"
        if target.text in BULK:
            _, remaining = candidates(result, kind)
            if any(target.near(other) for other in remaining):
                raise RuntimeError("一键领取仍在原位，未能确认结果，不重复点击")
            return "已点击一次，原领取按钮已消失，请核对奖励"
    raise RuntimeError("已到本轮操作上限，请核对剩余任务")
