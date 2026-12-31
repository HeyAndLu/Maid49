"""启动阶段只读核对游戏更新提示及本地资源检查进度。任何更新操作交还玩家。"""
import re

from modules.control.vision import position, vision
from modules.session.preflight import arrival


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
# 进度行在动画中可能缺前缀或与数字合并。只有下方进度栏里的这些字可用于申请补读。
# 不把局部匹配当作有效进度，不从中获得点击、验证、安装或延长期限的许可。
VERIFY_WORDS=re.compile(r"(?:检查|校验|验证)资源完整性|资源校验|校验资源")
# 首帧标题和进度可能挤在一起，或只剩底部标题。整行仅允许这些已知检查文字和百分数。
# 此匹配只让读图循环继续，任何其余正文仍交给全页风险检查；不得用它更新百分数或延长时限。
ROW=re.compile(r"(?:正在)?(?:"+VERIFY_WORDS.pattern+r")[.。·…⋯]*(?:"+NUMBER.pattern+r")?")
# 等待读数的帧不算作 0%，也不能更新进度时刻或延长截止时间。
READING=-1
# 同一帧已在资源栏内复读过，仅供调用方显示提示。不能作为进度送进等待计时。
RECHECK=-2


def _blocked(page):
    """检查当前完整页面或底部小块的干预提示，返回是否必须放弃自动进度识别。"""
    return (page.blocking_notice()
            or page.has("扫码","登录","密码","同意","验证码","验证身份","实名认证","协议","选择服务器",
                        "安装","购买","支付","下载","取消","确认","更新","重启","重新启动","重新连接",
                        "检查失败","校验失败","验证失败","维护","重试","开始修复","手动修复"))


def _values(page,*,minimum=.60):
    """百分数有独立位移。只收底部检查带内的完整百分数，保留不同位置的冲突。"""
    return [(item,parts) for item in page.labels
            if position.inside(item.x,item.y,(815,938,1105,986))
            and item.confidence>=minimum and (parts:=NUMBER.fullmatch(item.text))]


def compiling(page):
    """只供启动分流。国服底部进度行可带“正在”和“请耐心等待”，也可拆成多个文字框。"""
    parts=[t for t in page.labels if vision.PAGE_SCORE<t.confidence<=1 and position.inside(t.x,t.y,(682,856,1238,1016))]
    if not parts:
        return False
    # 允许拆词、空格和提示后缀。区域内其余文字仍原样交给整页阻断检查。
    line="".join(re.sub(r"[^一-鿿]","",t.text) for t in sorted(parts,key=lambda t:t.x))
    return ("编译着色器" in line or "着色器编译" in line or
            any(vision.page_word(re.sub(r"[^一-鿿]","",t.text),t.confidence,
                                 ("正在编译着色器请耐心等待","正在编译着色器","编译着色器"))
                for t in parts if "编译" in t.text or "着色器" in t.text)) and not _blocked(page)


def compile_percent(page):
    """只显示本帧底部完整且唯一的读数，不用它延长等待或签发输入。调用前须先确认编译页。"""
    values=_values(page,minimum=vision.PAGE_SCORE)
    if len(values)==1:
        item,match=values[0]
        number=int(match[1])*100+int((match[2] or "0").ljust(2,"0"))
        if item.confidence>vision.PAGE_SCORE and number<=10000:
            return number
    return None


def _progress_word(frame,item):
    """只给已命中完整格式的弱字框补分，同一原文才有效，不允许换数字或改写验证提示。"""
    if vision.PAGE_SCORE<item.confidence<=1:
        return True
    if frame is None or not item.bounds:
        return False
    checked=vision.ocr_review.measured(frame,item,(item.text,),arrival.SCENE_MIN)
    return checked.text==item.text and vision.PAGE_SCORE<checked.confidence<=1


def _percent(page,frame=None):
    """仅认清晰的固定标题和同一帧百分数，返回百分之一百分点、等待读数的 READING 或无匹配的 None。"""
    if _blocked(page):
        return None
    # 1920×1080 实测标题在 (950,920)，百分数在 (960,952)。标题只允许被动等候，
    # 0.55 的弱字只保留歧义和等待线索。正式更新进度时标题、百分数均须读清。
    titles=[item for item in page.labels if position.inside(item.x,item.y,(815,886,1105,938))
            and item.confidence>=.55 and TITLE.fullmatch(item.text)]
    if len(titles)!=1:
        return None
    heading,=titles
    # 只排除这一条纯进度标题。同屏有版本、下载或身份提示时仍然立即交给玩家。
    vision.Page(tuple(item for item in page.labels if item is not heading)).check_update()
    # 低分完整百分数可以在原框补读，不能凭弱读延时或改写原页已经看清的不同读数。
    values=_values(page,minimum=.55)
    if len(values)!=1:
        return READING
    item,parts=values[0]
    if not item.bounds or not heading.bounds:
        return READING
    l,t,r,b=item.bounds
    # 数字可以独立于标题移动，不能从标题宽度推导数值横向范围。不能借另一进度或截断行计时。
    if (not 0<l<r<1920 or not 0<t<b<1080
            or any(other is not item and ("%" in other.text or "％" in other.text)
                   and position.inside(other.x,other.y,(815,886,1105,986)) for other in page.labels)):
        return READING
    if not _progress_word(frame,heading) or not _progress_word(frame,item):
        return READING
    value=int(parts[1])*100+int((parts[2] or "0").ljust(2,"0"))
    return value if value<=10000 else READING


def _partial(page,frame,checking):
    """同帧补验标题和完整百分数。缺字或冲突只返回等待标志，不能把当前猜值用于延时。"""
    # 1080p 标题与数值两个原有矩形的并集。即使二者被识别成一行，也不能扩展到页面中的弹窗。
    if frame is None or frame.shape!=(1080,1920,3) or _blocked(page):
        return None
    def is_hint(t):
        """只确认标题或百分数原位置的完整性检查短语，不能单凭字样跳过其他区域。"""
        return (position.inside(t.x,t.y,(815,886,1105,986)) and t.confidence>=.55 and VERIFY_WORDS.search(t.text))

    def remaining(t):
        """只扣除进度栏内的已知片段。其余文字原样交给通用判定，保留同一行里的真实验证信息。"""
        if not is_hint(t):
            return t
        return vision.Label(VERIFY_WORDS.sub("",t.text),t.x,t.y,t.confidence)

    if not any(is_hint(t) for t in page.labels):
        return None
    vision.Page(tuple(remaining(t) for t in page.labels)).check_update()
    # 在标题和数字两侧留出字形边缘。此处图片来自本次启动原客户区，不跨帧拼接进度，不再次整屏扫描。
    local=vision.sections(frame,[position.expand((682,856,1238,1016))])
    if _blocked(local):
        raise vision.ManualNotice("资源检查旁出现需本人处理的提示，未操作")
    vision.Page(tuple(remaining(t) for t in local.labels)).check_update()
    # 局部重新测到完整标题和独立百分数时能正常推进，原图上多个百分数或不同可信读数不可择一。
    actual=_percent(local,frame)
    if actual is not None and actual>=0:
        old=_values(page)
        if (len(old)<=1 and not any(int(m[1])*100+int((m[2] or "0").ljust(2,"0"))!=actual for _,m in old)
                and not any(("%" in item.text or "％" in item.text) and
                            position.inside(item.x,item.y,(815,886,1105,986))
                            and not NUMBER.fullmatch(item.text) for item in page.labels)):
            return actual
    if (checking or actual is not None
            or any(is_hint(t) and ROW.fullmatch(t.text) or
                   position.inside(t.x,t.y,(815,938,1105,986)) and t.confidence>vision.PAGE_SCORE and NUMBER.fullmatch(t.text)
                   for view in (page,local) for t in view.labels)):
        return RECHECK
    return None


def check(page,*,allow_progress=False,frame=None,checking=False):
    """检查文字页。仅进城前可用原始客户区帧和既有检查状态补读。返回进度或空，需本人干预时抛错。"""
    # 这里只负责否决，既不定位确认按钮，也不等待第二次提示。底层菜单或残留进度不构成许可。
    if (page.has_update_text("更新已完成","更新完成","重新启动游戏","重新启动客户端","重启游戏","重启客户端",
                 "游戏更新","版本更新","资源更新","热更新","客户端更新","下载更新","更新补丁","更新资源",
                 buttons=("更新","立即更新","立即重启","重新启动","开始下载","立即安装"))):
        raise vision.ManualNotice("游戏更新需手动处理，已停止。请处理后核对游戏版本并重新发起任务")
    # 检查资源完整性是客户端自己的只读加载过程。其他文字继续交给通用版本和身份验证检查。
    if allow_progress:
        progress=_percent(page,frame)
        if progress is not None and progress>=0:
            return progress
        local=_partial(page,frame,checking)
        if local is not None:
            return local
        if progress==READING:
            return RECHECK if frame is not None else READING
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
