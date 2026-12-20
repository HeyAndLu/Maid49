"""启动阶段只读核对游戏更新提示及本地资源检查进度。任何更新操作交还玩家。"""
import re

import vision


# 本机完整性检查 70.83 秒时仍在约六成。保留三分钟普通加载和额外十分钟的有进展检查，
# 单一百分比停滞 90 秒即退出。该时限不能超过外层控制器剩余时间。
NORMAL=180
# 实机多次重启后，已登录标题页超过三分钟仍未出现进入提示。只在首次确认标题时多等，
# 最多八分钟，且不延长外层总上限、不补点登录按钮。
TITLE_WAIT=480
VERIFY=600
STALL=90
# 外层再留 30 秒申请前台与核对任务交接。进度只认 0～100 的百分数，最多两位小数。
START_LIMIT=NORMAL+VERIFY+30
# 国服 1.0.0.36 的检查标题会带动画省略号。只允许三个固定标题和尾部标点。
# 行末的分数为当前文件和总文件，例如 1055/2523。它本身不代表进度，也不能触发延时。
TITLE=re.compile(r"正在(?:检查|校验|验证)资源完整性[.。·…⋯]*")
NUMBER=re.compile(r"(0|[1-9][0-9]?|100)(?:[.](\d{1,2}))?[%％](?:[(（]?\d{1,7}/\d{1,7}[)）]?)?")
# 仅标题清楚的帧允许原地等待，不能把漏读的进度算成 0% 或让它刷新截止时间。
READING=-1


def _percent(page):
    """检查底部资源提示。返回百分之一百分点、等待读数的 READING 或无匹配的 None。"""
    if (page.blocking_notice()
            or page.has("扫码","登录账号","账号登录","同意","验证码","验证身份","实名认证","协议",
                        "选择服务器","安装","购买","支付","下载","取消","确认","更新","重启","重新启动")):
        return None
    # 1920×1080 实测标题在 (950,920)，百分数在 (960,952)。标题只允许被动等候，
    # 沿用整页识别的最低置信度 0.55，绝不凭资源检查画面取得输入许可。
    titles=[item for item in page.labels if 815<=item.x<=1105 and 886<=item.y<=938
            and item.confidence>=.55 and TITLE.fullmatch(item.text)]
    if len(titles)!=1:
        return None
    heading,=titles
    # 只排除这一条纯进度标题。同屏有版本、下载或身份提示时仍然立即交给玩家。
    vision.Page(tuple(item for item in page.labels if item is not heading)).check_update()
    values=[parts for item in page.labels if 815<=item.x<=1105 and 938<=item.y<=986
            and item.confidence>=.60 and (parts:=NUMBER.fullmatch(item.text))]
    if len(values)!=1:
        return READING
    parts,=values
    value=int(parts[1])*100+int((parts[2] or "0").ljust(2,"0"))
    return value if value<=10000 else READING


def check(page,*,allow_progress=False):
    """检查当前游戏页面。仅首次进城前可返回资源检查进度，普通页面返回空，更新提示抛错停下。"""
    # 这里只负责否决，既不定位确认按钮，也不等待第二次提示。底层菜单或残留进度不构成许可。
    if (page.has("更新已完成","更新完成","重新启动游戏","重新启动客户端","重启游戏","重启客户端",
                 "游戏更新","版本更新","资源更新","热更新","客户端更新","下载更新","更新补丁","更新资源")
            or any(item.text in ("更新","立即更新","立即重启","重新启动","开始下载","立即安装")
                   for item in page.labels)):
        raise vision.ManualNotice("游戏更新需手动处理，已停止。请处理后核对游戏版本并重新发起任务")
    # 检查资源完整性是客户端自己的只读加载过程。其他文字继续交给通用版本和身份验证检查。
    if allow_progress:
        progress=_percent(page)
        if progress is not None:
            return progress
    page.check_update()
    return None


class Loading:
    """按时间与实际进展管理等待，避免仅因台式机识别速度快、帧数先用完而停止。"""

    def __init__(self,now,deadline):
        """now 为开始时刻，deadline 为上层绝对时限，两个值均取自单调时钟。"""
        self.hard=min(now+NORMAL+VERIFY,deadline)
        self.until=min(now+NORMAL,self.hard)
        self.latest=-1
        self.progress_at=now
        self.checking=False
        self.announced=-1

    def available(self,now):
        """检查当前单调时刻，不能用进度重复刷新整个任务的截止时间。"""
        return now<self.until

    def observe(self,value,now):
        """观察百分比或暂缺的读数。只有真实前进才延长等待，首次漏读只提示一次。"""
        if value>self.latest:
            self.latest=value
            self.progress_at=now
            self.until=min(self.hard,now+NORMAL)
        elif self.latest>=0 and now-self.progress_at>=STALL:
            raise RuntimeError("客户端资源完整性检查长时间没有进展，已停止等待")
        initial=not self.checking
        self.checking=True
        if value==READING:
            return initial and self.latest<0
        if self.latest//1000>self.announced:
            self.announced=self.latest//1000
            return True
        return False
