"""本地文字识别与页面判定。只读取内存中的标准画面，不向日志输出整页文字。"""
import os
import re
import threading
import time
import weakref
from pathlib import Path
from dataclasses import dataclass
from functools import lru_cache

import cv2
import numpy as np
from devtools import task_timing


def _cpu_sessions(engine,cores):
    """在当前 OCR 实例上限制 CPU 工作线程。返回是否同时替换成功，失败时原模型仍能使用。"""
    import onnxruntime as ort
    try:
        # RapidOCR 1.2.3 不向构造参数暴露线程数，只使用当前已加载的两个本机模型路径。
        # 其他版本、内存模型或非 CPU 实例保持默认，绝不改包文件、系统设置或其他程序。
        owners=(engine.text_detector.infer,engine.text_recognizer.session)
        sessions=[]
        for owner in owners:
            old=owner.session
            if old.get_providers()!=["CPUExecutionProvider"] or not Path(old._model_path).is_file():
                return False
            options=ort.SessionOptions()
            # 实测 12 逻辑核上 4～6 线程较快，保留一半给游戏，识别间隙不让线程持续忙等。
            options.intra_op_num_threads=max(1,min(6,cores//2))
            options.inter_op_num_threads=1
            options.add_session_config_entry("session.intra_op.allow_spinning","0")
            sessions.append(ort.InferenceSession(old._model_path,sess_options=options,
                            providers=[("CPUExecutionProvider",{"arena_extend_strategy":"kSameAsRequested"})]))
    except (AttributeError,TypeError,OSError,ValueError,RuntimeError):
        return False
    # 等两份推理器都加载好才替换。识别器字典、阈值、模型内容和调用接口均不变。
    for owner,session in zip(owners,sessions):
        owner.session=session
    return True


@lru_cache(maxsize=1)
def reader():
    """按需加载本机已有的中文 RapidOCR 模型，游戏为横排文字，关闭转向推断。"""
    from rapidocr_onnxruntime import RapidOCR
    # 原默认将局部拼图的短边放大到 736，菜单小块会被放大数倍。短边下限设为 192，
    # 保持 1080p 整页和原图文字分辨率，避免在辅助小图里对大量空白做推断。
    engine=RapidOCR(use_angle_cls=False,det_model_path=None,det_limit_side_len=192)
    _cpu_sessions(engine,os.cpu_count() or 2)
    return engine


@dataclass(frozen=True)
class Label:
    """一行去空白文字及其在基准客户区内的中心像素、识别分数。"""
    text: str
    x: int
    y: int
    confidence: float = 1.0

    def near(self, other):
        """按钮两帧允许八像素轻微漂移，文字必须相同。"""
        return bool(other and self.text == other.text and abs(self.x-other.x) <= 8 and abs(self.y-other.y) <= 8)

# 普通页面只在原调用指定的区域辨字。阈值来自玩家的 60 分要求，OCR 提供的是 0～1 的小数。
# 白名单不含领取、开始、消费、验证、角色、难度及任何数字。短页名只接受原文。
PAGE_SCORE=.60
PAGE_WORDS=frozenset((
    "待办事项","城中动向","城中大事","阶段计划","侦探行令","线索板","城中漫游","历练","作战范式","假想实验",
    "图像","图像质量","显示模式","分辨率","行装整顿","日常筹备","功能轮盘","万能事务","内幕交换","知名度",
    "皇家骑术竞技赛","侦破高危人员","相关活动地点","奖励预览","咖啡工坊","日常营业","峰值营业",
    "历史最高营收额","营业奖励","红藤秘弈","红藤秘奔","秘密交易","红藤漫游","关卡选择","常规回合数",
    "竞秘奖励","首通奖励","白银之城","行录","纪事","当日纪事","本周纪事","本期纪事",
    "希尔伯特旅馆","潜质探索","手法积累","重案回顾","操作模式","操作模式选择","战斗","设置",
    "雀鸟邮政","邮件箱","收件箱","邮箱","邮件","已完成阶段事项","城市地产","计划阶段","里程碑","可获得奖励",
    "咖啡工坊规则说明","特殊小游戏","入门指南","基础配料选择","牛奶打发","精确火候","火候控制",
    "选择咖啡豆","添加咖啡豆","选择配料","添加配料","选择调料","咖啡加热","控制火候","加热咖啡",
    "制作奶泡","打奶泡","咖啡拉花","桌边服务","常用牌型","出牌次数","回合开始","对手得分","最高传闻价值"))
# 同一活动在国服整页与窄框中分别读作弈和奔。仅合并这两个标题，不合并相邻选项。
_VINE_TITLES=frozenset(("红藤秘弈","红藤秘奔"))


def _similar_title(text,name):
    """输入原始文字和单个普通页名，判断是否仅差一个汉字。三字以下不猜，数字与标点不容错。"""
    if (name not in PAGE_WORDS or len(name)<3 or abs(len(text)-len(name))>1
            or not re.fullmatch(r"[一-鿿]+",text) or text in PAGE_WORDS):
        return False
    # 字数相同仅接受一字误识。长短相差一字时，删去多出的那一字后必须完全一致。
    if len(text)==len(name):
        return sum(a!=b for a,b in zip(text,name))==1
    long,short=(text,name) if len(text)>len(name) else (name,text)
    return any(long[:i]+long[i+1:]==short for i in range(len(long)))


def page_word(text,score,names):
    """根据一条局部实读、分数和允许的页面标题，返回唯一页名或空。普通页名以外仍须完整匹配。"""
    if not PAGE_SCORE<score<=1:
        return None
    if text in names:
        return text if text in PAGE_WORDS or score>=.65 else None
    # 同字出现在确认、购买或登录指令中时不能靠删字变成一个导航目标。
    if any(mark in text for mark in ("领取","消耗","支付","确认","取消","登录","购买","删除","放弃","验证","退出","重试",
                                    "解锁","兑换","充值","扣除","补充","花费","付费","重置","密码","是否","已获得")):
        return None
    hits={name for name in names if _similar_title(text,name)}
    if hits==_VINE_TITLES:
        return "红藤秘弈"
    return next(iter(hits)) if len(hits)==1 else None


def tab_word(label,names):
    """标签左边偶有分隔线或图标。只去除开头的装饰字符，不截去动作、风险文字或数字。"""
    raw=label.text.lstrip("·•◇◆|丨★☆-—_")
    return page_word(raw,label.confidence,names)


# 每个工作线程仅保留最近一次整页识别。使用弱引用，不延长图片寿命，也不缓存个人区域。
_latest=threading.local()


def words_at(frame, *boxes):
    """按 1080p 客户区的矩形批量读字，按输入顺序返回文字和分数，不检测全屏文字位置。"""
    # 小块文字直接送入识别器，跳过整幅画面的文本检测、方向分类和分行。
    values,_=reader().text_recognizer([frame[y:b,x:r] for x,y,r,b in boxes])
    # 批量结果缺行时无法证明漏的是哪一格。整组按未读清返回，避免错位套价或拆包异常中断观察。
    if values is None or len(values)!=len(boxes):
        return [("",0.) for _ in boxes]
    return [(re.sub(r"\s+","",s).replace("／","/"),float(q)) for s,q in values]


def fixed_page(frame,boxes):
    """将指定小框中实际读出的文字放在预设中心点上，供已有页面判定共用。"""
    rows=words_at(frame,*boxes)
    return Page(tuple(Label(text,(x+r)//2,(y+b)//2,score)
                      for (x,y,r,b),(text,score) in zip(boxes,rows) if score>=.55 and text))


def lesson_card(frame):
    """只看 1080p 游戏内金边视频教学。未命中返回空，命中返回当前页签位置与可见的下一步按钮。"""
    # 蓝光攻击实机教学有两条金色边线，左 x520、右 x1397、底 y703。先抽稀采样底线，
    # 正常战斗每帧只比较 40 个像素，不对演示视频做模板匹配或文字扫描。
    def border(line):
        """允许金色光效变暗与抗锯齿，用通道差排除白边。"""
        b,g,r=line.astype(np.int16).T
        return np.count_nonzero((r>115)&(r-b>27)&(g-b>12))>=len(line)*.72

    if not border(frame[703,560:1360:20]):
        return None
    if not border(frame[250:650:10,520]) or not border(frame[250:650:10,1397]):
        return None
    # 大招有整屏金色闪光。视频边框在暗底上仅数像素宽，向外八像素仍一片金色就忽略本帧。
    if border(frame[711,560:1360:20]) or border(frame[250:650:10,512]):
        return None
    # 下方当前页是亮色长点。页签既防误判，也用于阻止动画中重复点击同一页。
    dots=frame[942:955,780:1140].min(axis=2)>151
    bright=np.flatnonzero(dots.sum(axis=0)>=3)
    # 多页教学最末页右侧箭头变灰，只认底部金色长按钮中的“确定”。单页教学可没有分页圆点。
    tab=int(np.median(bright))+780 if 18<=bright.size<=51 and bright[-1]-bright[0]<=50 else None
    if frame[994:1024,850:890].min(axis=2).mean()>125:
        message,score=words_at(frame,(915,986,1005,1034))[0]
        if message=="确定" and score>=.59:
            return (tab or 960),(960,1011)
    if tab is None:
        return None
    # 右侧圆形箭头与 E 键提示同时亮起才向前翻。左侧上一张按钮永不点击。
    arrow=frame[438:483,1505:1550].min(axis=2)>133
    key=frame[448:476,1557:1586].min(axis=2)>130
    if 58<arrow.sum()<440 and 26<key.sum()<340:
        return tab,(1527,461)
    return tab,None


def same_feature(base,fresh,box,threshold=.62):
    """比较小块中的笔画边缘，返回是否仍为同一图标或文字。颜色、扫光和背景无需相同。"""
    x,y,r,b=box
    def edges(frame):
        """只提取横纵亮度梯度，忽略整块高亮或反色。"""
        gray=cv2.cvtColor(frame[y:b,x:r],cv2.COLOR_BGR2GRAY)
        return cv2.magnitude(cv2.Sobel(gray,cv2.CV_32F,1,0),cv2.Sobel(gray,cv2.CV_32F,0,1))
    a,c=edges(base),edges(fresh)
    # CCOEFF 对整体亮度和对比度不敏感。空白区域不算特征，默认容许部分笔画被光标挡住。
    return bool(a.std()>8 and cv2.matchTemplate(c,a,cv2.TM_CCOEFF_NORMED)[0,0]>=threshold)


def recognized(frame):
    """仅允许复用同一对象且图像未被写入的整页结果。其他情况必须重新判读。"""
    previous=getattr(_latest,"last",None)
    if previous and previous[0]() is frame and not frame.flags.writeable:
        return previous[1]
    return scan(frame)


def recent(ctx):
    """取当前控制器尚未换帧的只读整页结果。空值表示需要重取，不作为发送许可。"""
    frame=vars(ctx).get("_frame")
    previous=getattr(_latest,"last",None)
    if (previous and isinstance(frame,np.ndarray) and previous[0]() is frame
            and not frame.flags.writeable and frame.shape==(1080,1920,3)):
        return frame,previous[1]
    return None


# 通用重读仅覆盖普通菜单。付费、领取、放弃、交互、移动、出牌和实时战斗都由专用流程处理。
NAVIGATION=frozenset(("menu","todo","agenda","training","roam","settings","back","book_exit",
                      "daily_back","mail_back","agenda_back","hub_back","estate_back","stage_back",
                      "pass_back","postal","activity_hub","estate_card","stage_menu","pass_menu","news_menu",
                      "affairs","coffee_card","vine_card",
                      # 工坊说明淡入的首帧可能只有标题。沿用普通导航的多帧等待，不复发滚轮或返回键。
                      "coffee_info","coffee_info_read","coffee_info_back",
                      "coffee_back","vine_room_back","vine_lobby_back","affairs_back","affairs_map_back"))


def clear_navigation(page):
    """判断是否允许继续观察普通入口。明确的警告会立即抛出，文字暂时不足可由上层重读。"""
    page.safe()
    if page.blocking_notice() or page.has("放弃奖励","领取奖励","请确认是否","确认退出","点击空白区域关闭",
                                         "重新挑战","确认跳过","选择服务器","已获得"):
        raise ResourcePrompt("出现其他操作提示，未继续导航")
    return page


def dark_frame(error):
    """只把截屏器明确报告的临时无图视为转场。急停、焦点或其他检查失败都不能吞掉。"""
    return type(error) is RuntimeError and str(error) in ("截图为空或过暗", "截图为空或过暗，未执行操作")


def observe(ctx):
    """原阶段仅取一帧，不插入教学、剧情或月卡动作。暗场返回空，供外层中断连续计数而不重复操作。"""
    try:
        return ctx._fresh_frame(observe_only=True)
    except RuntimeError as error:
        if not dark_frame(error):
            raise
        return None


# 玩家指定首个重试立即进行，之后每轮多等一秒。五次重试共等待 0+1+2+3+4 秒，不含识别用时。
# 一次完整判定中的双帧比对、定时战斗和持键观察继续沿用各自的采样间隔，不能按秒延迟松键。
MAX_RETRIES=5


def wait_retry(ctx,number,*,deadline=None):
    """为第 number 次重试等待，不执行动作。超出次数或给定阶段截止时间返回假，急停和任务时限照常上抛。"""
    ctx.check()
    if type(number) is not int or not 1<=number<=MAX_RETRIES:
        return False
    seconds=number-1
    if deadline is not None and time.monotonic()+seconds>=deadline:
        return False
    if seconds:
        # 控制器会在等待中持续检查停止、原窗口和前台。无论是否需要等待，返回后都要重新取证。
        ctx.log(f"重试等待 · 第 {number} 次，等 {seconds} 秒后重读")
        ctx.wait(seconds)
    ctx.check()
    return deadline is None or time.monotonic()<deadline


def samples(ctx,*,attempts=MAX_RETRIES+1,pause=None,initial=None,notify_after=1,observe_only=False,deadline=None):
    """按初读加重试产生画面。显式 pause 只用于连续帧采样，observe_only 禁止补读时插入其他动作。"""
    if (type(attempts) is not int or not 1<=attempts<=MAX_RETRIES+1
            or pause is not None and not 0<=pause<=.3):
        raise ValueError("识别观察次数或等待超出范围")
    for index in range(attempts):
        ctx.check()
        if deadline is not None and time.monotonic()>=deadline:
            return
        if index==notify_after:
            ctx.log("画面尚未稳定，正在重新识别，未重复操作")
        if index and pause is None:
            if not wait_retry(ctx,index,deadline=deadline):
                return
        elif index:
            if deadline is not None and time.monotonic()+pause>=deadline:
                return
            ctx.wait(pause)
            ctx.check()
        try:
            frame=initial if not index and initial is not None else (
                ctx._fresh_frame(observe_only=True) if observe_only else ctx.frame())
        except RuntimeError as error:
            if not dark_frame(error):
                raise
            frame=None
        ctx.check()
        if deadline is not None and time.monotonic()>=deadline:
            return
        yield frame


def pairs(ctx,*,initial=None,pause=.10,deadline=None):
    """成组读取相邻双帧。空值分开不同组，单帧跨焦点、跨阶段或跨动作不可拼成成功。"""
    phase,sent=ctx.phase,ctx.delivered
    for number in range(MAX_RETRIES+1):
        if number:
            yield None
            if not wait_retry(ctx,number,deadline=deadline):
                return
        epoch=ctx.focus_epoch
        for frame in samples(ctx,attempts=2,pause=pause,initial=None if number else initial,
                             notify_after=2,observe_only=True,deadline=deadline):
            if ctx.phase!=phase or ctx.delivered!=sent:
                raise FrameChanged("双帧核实期间原步骤已变化")
            if (frame is None or frame is not ctx._frame or ctx.frame_epoch!=epoch
                    or ctx.focus_epoch!=epoch or ctx.focus_pending.is_set()):
                break
            yield frame


def steady_value(ctx,read,*,initial=None,pause=.10):
    """用只读函数 read 核实相邻两帧的同一标量，返回一致的值或空。零是有效值，不能当作缺字。"""
    # 组内短间隔确认，整组失败后才按秒退避。任一帧缺失或切窗都作废这一组，不跨轮拼接。
    phase,sent=ctx.phase,ctx.delivered
    for number in range(MAX_RETRIES+1):
        if number and not wait_retry(ctx,number):
            break
        previous=None
        epoch=ctx.focus_epoch
        for frame in samples(ctx,attempts=2,pause=pause,initial=initial if not number else None,
                             notify_after=2,observe_only=True):
            if (frame is None or frame is not ctx._frame or ctx.frame_epoch!=epoch
                    or ctx.focus_epoch!=epoch or ctx.focus_pending.is_set()):
                break
            try:
                value=read(frame)
            except TimedOverlay:
                break
            ctx.check()
            if ctx.phase!=phase or ctx.delivered!=sent:
                raise FrameChanged("复核读数时原步骤已经变化，未沿用旧值")
            if (value is None or ctx.focus_epoch!=epoch or frame is not ctx._frame
                    or ctx.focus_pending.is_set()):
                break
            if previous is not None and previous==value:
                return value
            previous=value
    return None


def require_view(ctx,accept,title,*,initial=None,attempts=MAX_RETRIES+1,pause=None):
    """对已经选定的步骤做有限次只读复核。accept 只认同帧目标，返回命中帧，不代发动作。"""
    phase,epoch,delivered=ctx.phase,ctx.focus_epoch,ctx.delivered
    for frame in samples(ctx,attempts=attempts,pause=pause,initial=initial,notify_after=2,observe_only=True):
        if phase!=ctx.phase or epoch!=ctx.focus_epoch or delivered!=ctx.delivered:
            raise FrameChanged(title+"期间窗口或步骤变化，未复用旧画面")
        if frame is None or frame is not ctx._frame or ctx.frame_epoch!=epoch:
            continue
        try:
            if not accept(frame):
                continue
        except TimedOverlay:
            # 只有没有文字依据的几何轮廓允许在原处重读。真实弹窗、账号和费用异常必须直接传递。
            continue
        ctx.check()
        if (ctx.focus_epoch==epoch and frame is ctx._frame and phase==ctx.phase
                and delivered==ctx.delivered and not ctx.focus_pending.is_set()):
            return frame
    raise FrameChanged(f"{title} · 连续 {attempts} 次未核实同一目标，未重复操作")


@task_timing.measure("scan")
def scan(frame):
    """返回可信文字行。屏蔽账号区域，过滤低置信和疑似标识符，不存储截图。"""
    # 小块中坐标已重排，不能在其第 1035 行误擦掉另一块标签。只对完整客户区遮住账号。
    work=frame
    if frame.shape==(1080,1920,3):
        work=frame.copy()
        work[1035:, :420]=0
    rows, _ = reader()(work)
    labels = []
    for box, raw, score in rows or []:
        text = re.sub(r"\s+", "", raw).replace("／", "/").replace("：", ":")
        x, y = np.rint(np.mean(box, axis=0)).astype(int)
        if float(score) < .55 or "UID" in text.upper() or re.search(r"\d{9,}", text):
            continue
        labels.append(Label(text, int(x), int(y), float(score)))
    page=Page(tuple(labels))
    if not frame.flags.writeable and frame.shape==(1080,1920,3):
        _latest.last=(weakref.ref(frame),page)
    return page


def sections(frame,boxes,base=None):
    """只识别指定的按钮、标题或提示区域，返回原坐标的文字页。可并入同一帧已识别的固定标签。"""
    # 窄图按行排列相邻的小块，空出 12 像素分隔，防止文字模型把两块误合成一句。
    # 一次批量调用即可处理多个位置，大块空白或角色动画不进入文字检测。
    found=list(base.labels) if base else []
    areas=[]
    for l,t,r,b in boxes:
        region=frame[t:b,l:r]
        if not region.size or region[::4,::4].std()<6:
            continue
        areas.append((l,t,r,b))
    if not areas:
        return Page(tuple(found))
    width=max(520,max(r-l+24 for l,t,r,b in areas))
    at_x=at_y=12
    bottom=0
    tiles=[]
    for l,t,r,b in sorted(areas,key=lambda box:box[3]-box[1],reverse=True):
        if at_x+r-l+12>width:
            at_x,at_y=12,bottom+24
        tiles.append((l,t,r,b,at_x,at_y))
        bottom=max(bottom,at_y+b-t)
        at_x+=r-l+24
    strip=np.zeros((bottom+12,width,3),np.uint8)
    for l,t,r,b,x,y in tiles:
        strip[y:y+b-t,x:x+r-l]=frame[t:b,l:r]
        # 任何区域跨越个人信息区时，在送入文字模型之前即遮挡。
        if l<420 and b>1035:
            strip[y+max(0,1035-t):y+b-t,x:x+min(420,r)-l]=0
    for item in scan(strip).labels:
        for l,t,r,b,x,y in tiles:
            if x<=item.x<x+r-l and y<=item.y<y+b-t:
                candidate=Label(item.text,item.x-x+l,item.y-y+t,item.confidence)
                if not any(candidate.near(old) for old in found):
                    found.append(candidate)
                break
    return Page(tuple(found))


class ResourcePrompt(RuntimeError):
    """界面含资源、账号或确认信息。与超时、急停、窗口变化、识别故障区分。"""


class TimedOverlay(ResourcePrompt):
    """只说明实时画面的中央有疑似面板轮廓。尚未取到文字证据时，允许战斗停手观察新帧。"""


class ManualNotice(ResourcePrompt):
    """更新、协议或身份验证须本人处理。保护层仅传播固定类别，不引用画面文字。"""


def login_emblem(tile):
    """核实换日卡片标题左侧的蓝色花章。输入为 48×48 的 BGR 原图小块，只用作进一步核查的条件。"""
    if not isinstance(tile,np.ndarray) or tile.shape!=(48,48,3):
        return False
    # 实机约 1200 个蓝点。保留一半以上，允许动效、边缘和亮度变化。
    b,g,r=tile.astype(np.int16).transpose(2,0,1)
    return np.count_nonzero((b>120)&(b-g>45)&(g-r>24))>=650


def login_title_days(frame,title):
    """解析同一帧月卡领前或领后标题。title 为固定框文字与置信度，缺字时仅缩窄右沿补读。"""
    if title[1]>=.72 and (found:=re.fullmatch(r"剩余天数[:：]([0-9]{1,3})\.?",title[0])):
        return int(found[1])
    # 新框保留三位数字的位置，65 帧实机标题最低 0.867。保留原来的文字分数下限。
    (text,score),=words_at(frame,(875,280,1100,335))
    found=re.fullmatch(r"剩余天数[:：]([0-9]{1,3})",text)
    return int(found[1]) if found and score>=.72 else None


def login_reward_days(frame):
    """从简中 1080p 月卡局部特征读出剩余天数，缺任一证据返回空。只供两帧比对，不写日志。"""
    if not isinstance(frame,np.ndarray) or frame.shape!=(1080,1920,3):
        return None
    # 画面中部 y=532 有一条贯穿卡片两侧的细白线。实机左右各抽 19 点，分别有 18、16 点亮。
    # 非卡片画面先看左侧 19 个点就能退出，不为普通战斗、选阶和移动重复读字。
    for x in (150,1420):
        line=frame[532,x:x+380:20]
        if np.count_nonzero(line.min(axis=1)>170)<14:
            return None
    if not login_emblem(frame[282:330,814:862]):
        return None
    # 花章两侧有动效。实机连续 56 帧中有 7 帧在天数后多识别出一个英文句点。
    # 先查完整标题和两个按钮框，只有按钮清晰、标题不完整时才在同一帧缩窄标题右沿。
    # 本函数只读。是否允许点击还要核对本次任务、花框、落点、回执及前台状态。
    title,*buttons=words_at(frame,(875,277,1116,337),(904,829,1018,870),(899,826,1021,873))
    if not any(text=="点击领取" and score>=.68 for text,score in buttons):
        return None
    return login_title_days(frame,title)


def login_reward_card(frame):
    """只读识别和诊断共用的布尔判定。即使最后一天为零，也能识别卡片并保留原页。"""
    return login_reward_days(frame) is not None


def check_timed_panel(frame):
    """在战斗或咖啡的实时帧中检查居中遮挡。只增加否决条件，不能用它证明当前任务有效。"""
    if not isinstance(frame,np.ndarray) or frame.shape!=(1080,1920,3):
        raise ResourcePrompt("实时画面尺寸有变，停止输入")

    def edges(strip,gap):
        """在中心线两侧查找相反的长边。离散的伤害数字与火花不能单独触发。"""
        # 每三像素采样一次。至少 78% 的横截面同时跳变 24 级亮度，方向相反才视为同一面板。
        diff=np.diff(cv2.cvtColor(strip,cv2.COLOR_BGR2GRAY).astype(np.int16),axis=0)
        half=len(diff)//2
        left,right=diff[:half-gap],diff[half+gap:]
        required=diff.shape[1]*.78
        return ((np.count_nonzero(left>24,axis=1).max()>=required and np.count_nonzero(right< -24,axis=1).max()>=required)
                or (np.count_nonzero(left< -24,axis=1).max()>=required and np.count_nonzero(right>24,axis=1).max()>=required))

    # 1080p 中心为 (960,540)。把 300×120 的中心留给提示文字，先找上下边，再找左右边。
    # 合成用例覆盖 455×351 的小框和与已见断线窗口相近的 820×465 框，保留外侧的计时与仪表。
    if (edges(frame[180:901:3,810:1110:3],20)
            and edges(frame[480:600:3,360:1561:3].transpose(1,0,2),50)):
        raise TimedOverlay("计时画面出现中央弹窗，已停止输入")


def clear_frame(frame):
    """只在有重取机会的观察循环中排除空帧或暂时的中央轮廓，返回真仍须核对原页面及目标。"""
    if frame is None:
        return False
    try:
        check_timed_panel(frame)
    except TimedOverlay:
        return False
    return True


@dataclass(frozen=True)
class Page:
    """封装单帧文字。页面可以用关键词定位，点击必须另做完整标签与位置匹配。"""
    labels: tuple

    @property
    def text(self):
        """合并本帧的有效标签，保留行界，避免跨行误匹配。"""
        return "|".join(label.text for label in self.labels)

    def has(self, *words):
        """检查页面中是否至少存在一个目标关键词。"""
        return any(word in self.text for word in words)

    def battle_objective(self):
        """判定“击败”是否为战斗目标。仅排除已核实的探索页任务说明，不修改原始文字或其他风险词。"""
        hits=[t for t in self.labels if "击败" in t.text]
        if not hits:
            return False
        # 国服 1080p 的任务标题中心约 y=256，第二行约 y=296。战斗目标另含计数或单独以“击败”起头。
        # 只有同帧室外快捷栏、独立标题和唯一说明行都存在时，才将行内动词判为追踪文字。
        if (len(hits)!=1 or not self.world() or self.indoors() or self.has("击败所有敌人","战斗中","挑战中","暂停","重新挑战")
                or not any(90<=t.x<=325 and 238<=t.y<=272 and t.confidence>=.60
                           and "击败" not in t.text and len(t.text)>=3 for t in self.labels)):
            return True
        line=hits[0]
        return not (112<=line.x<=415 and 281<=line.y<=319 and line.confidence>=.65
                    and re.fullmatch(r"[^,，。！？:：/0-9]{3,18}[，,]击败[^,，。！？:：/0-9]{2,15}",line.text))

    def heading(self,*names,region=None):
        """有限页名提示，供确认应当补读哪个版面。原文、否决条件和动作名称仍通过 has、exact 检查。"""
        left,top,right,bottom=region or (0,0,1919,1079)
        return any(left<=t.x<=right and top<=t.y<=bottom and page_word(t.text,t.confidence,names)
                   for t in self.labels)

    def exact(self,names,region):
        """必须原文和位置同时唯一的静态豁免、开关或敏感控件。不会因普通标题词表变化自动放宽。"""
        matches=self.buttons(names,region)
        return matches[0] if len(matches)==1 else None

    def buttons(self, names, region):
        """在指定矩形内返回完整同名、高置信的候选按钮，按从上到下排序。"""
        left, top, right, bottom = region
        return sorted((item for item in self.labels if item.text in names and item.confidence >= .65
                       and left <= item.x <= right and top <= item.y <= bottom),
                      key=lambda item: (item.y, item.x))

    def only(self, names, region):
        """返回指定位置的唯一标签。只有列明的普通页面使用模糊识别，按钮、数值和风险词仍按原文检查。"""
        if not any(name in PAGE_WORDS for name in names):
            return self.exact(names,region)
        # 不改写原始页，风险词、准确数值和后续复查仍能看到每一行原文。保留实际中心和原始分数。
        left,top,right,bottom=region
        found=None
        for item in self.labels:
            if not (left<=item.x<=right and top<=item.y<=bottom):
                continue
            name=page_word(item.text,item.confidence,names)
            if name is None:
                continue
            if found is not None:
                return None
            found=item if name==item.text else Label(name,item.x,item.y,item.confidence)
        return found

    def at_start(self):
        """用国服 1.0.0.31 开始页右侧菜单确定起始画面，兼容闪烁的英文开始提示。"""
        # 1080p 实测菜单列 x=1858，设置和登出分别位于 y=377、477，辅助锚点允许低分。
        # 两字的“登出”实测会降至 0.61。这里仅用于辨认、阻止任务，点击阈值保持原值。
        menu = {t.text for t in self.labels if 1770 <= t.x < 1920 and t.confidence >= .55
                and abs(t.y - {"公告": 276, "设置": 377, "登出": 477, "修复": 577,
                               "退出": 998}.get(t.text, -100)) <= 40}
        return {"设置", "登出"} <= menu and len(menu) >= 3

    def check_update(self):
        """即使底层仍有正常菜单，也要拦住客户端更新、安装与账号验证。返回原页供调用方继续核对。"""
        # 不用单独的“更新”截断日常的“任务更新”一类正文。短按钮和完整更新提示单独处理。
        if (self.has("版本更新","游戏更新","下载更新","游戏版本已","客户端版本过","更新游戏","版本过低",
                     "资源更新","资源校验","校验资源","检查资源完整性","验证资源完整性","更新资源",
                     "检查更新","立即更新","更新完成","更新已完成","重新启动游戏",
                     "安装补丁","立即安装","更新补丁","点击更新","客户端更新","重启游戏","重启客户端","重新启动客户端","新版本","版本不一致","热更新",
                     "重新下载","修复客户端","同意协议","用户协议","隐私政策","确认此设备","安全验证",
                     "短信验证","扫码登录","实名认证","输入密码","账号异常","切换账号确认")
                or any(mark.text in ("更新","安装","立即重启","重新启动","开始下载") for mark in self.labels)):
            raise ManualNotice("出现更新或身份验证页面，已停止，未确认或继续输入")
        return self

    def safe(self):
        """遇到付费、物品使用、补充、登录及其他高风险弹窗时停止。"""
        self.check_update()
        if self.at_start():
            raise RuntimeError("仍在游戏开始画面，请先进入游戏")
        if self.has("背包已满", "背包空间不足", "网络异常", "网络连接失败", "重新连接", "连接已断开",
                    "重新登录", "连接中断", "服务器维护"):
            raise RuntimeError("检测到背包、网络或登录异常，已停止操作")
        # 邮件主题与正文会提到兑换。只有完整的五处邮箱锚点齐备，才排除弹窗区外的长句。
        # 任意中央兑换操作、短按钮、付费或账号提示仍旧中止。
        exchange = self.has("兑换") and (not self.local_mail() or any(
            "兑换" in t.text and (len(t.text) <= 4 or 505 <= t.x <= 1415 and 412 <= t.y <= 815)
            for t in self.labels))
        if exchange or self.has("补充", "购买", "充值", "支付", "消耗确认", "确定消耗",
                    "行程不足", "体力不足", "使用道具", "抽取", "删除确认", "退出登录", "登录账号",
                    "账号登录", "扫码登录", "验证码", "确认使用", "确认购买"):
            raise ResourcePrompt("发现资源、账号或确认提示，已停下，请手动检查")
        return self

    def vine_result(self):
        """区分红藤和咖啡共用的领取、退出图标。只在实机结算标题和获得道具两行同时出现时返回标题。"""
        title=self.only(("竞秘成功","竞秘失败"),(850,157,1070,248))
        if title and self.only(("获得道具",),(840,369,1075,451)):
            return title.text
        return None

    def dialog(self):
        """读取屏幕中央的通用弹窗动作。只作为否决证据，不把通用按钮当作可操作目标。"""
        return any(465<=label.x<=1455 and 270<=label.y<=858 and
                   (label.text in ("确定","确认","取消","重试","同意","继续","关闭","稍后","知道了","我知道了")
                    or any(word in label.text for word in ("是否","请确认","错误码","系统提示","网络异常")))
                   for label in self.labels)

    def blocking_notice(self):
        """识别中屏阻断提示。仅作否决依据，不把普通确认、更新或错误文字当成可点击按钮。"""
        # 1080p 页中弹窗的最宽实测范围，并保留上、下浮动空间。任务列表中的普通文字不参与。
        return self.dialog() or any(420<=t.x<=1490 and 210<=t.y<=900 and (
            t.text in ("提示","公告","警告","错误","确定","确认","取消","同意","稍后再说","暂不","知道了")
            or any(w in t.text for w in ("官方公告","系统公告","未知异常","系统异常","操作失败","发生错误",
                                          "网络错误","接受协议","断开连接","前往下载","出现异常","维护中",
                                          "确认使用","尚未登录"))) for t in self.labels)

    def world(self):
        """用国服探索画面的上下两组快捷键核对自由行动状态，不靠人物和任务名称。"""
        if self.dialog():
            return False
        if self.indoors():
            return True
        keys = {t.text for t in self.labels if 1690 < t.x < 1895 and 740 < t.y < 1060}
        # 横排识别会将动作名和键帽合为一行。只拆分固定位置完全对应的三对文字。
        pairs=(("冲刺","Shift",953),("缓行","Ctrl",996),("功能轮盘","Tab",1037))
        for action,key,y in pairs:
            if any(t.text==action+key and 1740<t.x<1860 and abs(t.y-y)<16 and t.confidence>=.65
                   for t in self.labels):
                keys.update((action,key))
        count = len(keys & {"跳跃", "冲刺", "缓行", "召唤马匹", "功能轮盘", "观察"})
        # 右上 Esc/Alt 和右下探索动作是相互独立的特征。允许漏掉一个键帽或几条动作。
        # 右上被光照盖住时，仍需四个动作或三个动作加两个实际读出的键帽。
        top=any(t.text in ("Esc","Alt") and 1750<t.x<1900 and 55<t.y<150 and t.confidence>=.57
                for t in self.labels)
        return bool((top and count>=2) or count>=4 or (count>=3 and len(keys & {"Shift","Ctrl","Tab"})>=2))

    def indoors(self):
        """核实室内探索七个快捷键。实机在咖啡机前没有跳跃和骑马，“缓行”也可能切为“奔跑”。"""
        # 1080p 右侧快捷键固定在四行。识别器有时将文字和键帽合成一个框，合并时仍要求整行完全相同。
        def single(words,x,y):
            """按原实机中心及 20×14 像素容差查唯一标签，低于探索锚点阈值的字不作依据。"""
            return sum(t.text in words and t.confidence>=.59 and abs(t.x-x)<=20 and abs(t.y-y)<=14
                       for t in self.labels)==1
        # 保留右上 Alt 与抓取、观察，不能只凭右下的两个通用键帽确认室内。
        if not (single(("Alt",),1838,104) and single(("抓取",),1826,911) and single(("观察",),1826,952)):
            return False
        # Ctrl 末笔在屏幕右侧偶尔被截断。两组分行和合行独立核对，任一组缺失即等待新帧。
        movement=(single(("奔跑","缓行"),1796,996) and single(("Ctrl","Ctr","Ctr]"),1844,996)
                  or single(("奔跑Ctrl","缓行Ctrl"),1820,996))
        wheel=(single(("功能轮盘",),1778,1037) and single(("Tab",),1844,1037)
               or single(("功能轮盘Tab",),1810,1037))
        return movement and wheel

    def main_menu(self):
        """只认上下两行的主菜单特征，不依赖远端的线索板是否同时显示。"""
        return bool(self.only(("待办事项",), (480,440,615,510))
                    and (self.only(("城中动向",),(388,558,514,633))
                         or self.only(("阶段计划",),(705,558,850,633))))

    def graphics(self):
        """用图像页标题与实际三行选项校验设置首页，排除其他同名文字。"""
        return bool(self.only(("图像",), (65, 40, 200, 120))
                    and self.only(("图像质量",), (40, 245, 270, 320))
                    and self.only(("显示模式",), (40, 340, 270, 410))
                    and self.only(("分辨率",), (40, 440, 270, 515)))

    def obtained(self):
        """只辨认已经发放的物品提示，排除领取、兑换或消费确认。"""
        return bool(any(t.text == "已获得" and abs(t.x-960) < 50 and abs(t.y-236) < 35
                        for t in self.labels)
                    and self.only(("点击空白区域关闭",), (700, 930, 1220, 1040))
                    and not self.has("领取", "兑换", "消耗", "确认", "购买", "取消", "返回战斗", "重新挑战"))

    def daily(self):
        """用页名和第二个独立特征共同确认城中漫游，避免点到其他任务页。"""
        if (self.only(("待办事项",), (65, 20, 245, 65))
                and self.only(("城中漫游",), (65, 66, 245, 125))):
            # 只需要按钮列或左侧档位已经出现。任务标题和进度显示方式会随任务变化。
            return any(290<t.y<900 and (abs(t.x-1544)<65 and t.text in
                       ("领取","可领取","领取足迹","前往","进行中","已完成") or
                       350<=t.x<=435 and t.text.strip(".。") in ("20","40","60","80","100") or
                       480<=t.x<980 and "进度" in t.text) for t in self.labels)
        return (self.has("城中漫游") or self.heading("城中漫游",region=(65,66,245,125))) and self.has(
            "足迹", "漫游任务", "登录游戏", "当日步数", "累计获得")

    def local_mail(self):
        """只识别收件箱本身。右侧单封邮件会在“领取”和“删除”间切换，不参与批量操作。"""
        return bool(any(t.text=="邮件" and 80<=t.x<=210 and 30<=t.y<=100 for t in self.labels)
                    and any(1480<t.x<1735 and 35<t.y<96 and re.search(r"邮件数[:：]\d{1,4}/1000$",t.text)
                            for t in self.labels)
                    and self.only(("领取全部",), (321,958,436,1014)))

    def mail(self):
        """标题须独立出现于左侧，正文里提到邮箱或附件不能作为页面依据。"""
        return self.local_mail() or bool(self.only(("雀鸟邮政", "邮件箱", "邮箱", "收件箱"), (20, 15, 480, 130))
                    and self.has("附件", "一键领取", "全部领取", "暂无邮件", "暂无可领取"))

    def vine(self):
        """仅对带有成套战斗信息的牌桌给出肯定判断。"""
        return self.has("回合") and self.has("对方", "火漆") and self.has("出牌") and self.has("弃牌")

    def describe(self):
        """仅向用户返回预定义页面名及操作提示，不暴露邮件和账号信息。"""
        if self.at_start():
            return "游戏开始画面 · 请先进入游戏"
        if self.has("编译着色器", "着色器编译"):
            return "游戏加载中"
        if self.has("账号登录", "扫码登录", "验证码", "登录账号"):
            return "请由本人登录游戏"
        if self.main_menu():
            return "主菜单"
        if self.graphics():
            return "设置 · 图像"
        if self.obtained():
            return "已获得 · 奖励提示"
        if self.only(("待办事项",), (65, 20, 245, 65)):
            if self.only(("作战范式",), (65, 66, 245, 125)):
                return "待办事项 · 作战范式"
            if self.only(("历练",), (65, 66, 245, 125)):
                return "待办事项 · 历练"
        if self.daily():
            return "城中漫游"
        if self.mail():
            return "雀鸟邮政"
        if self.vine():
            return "红藤秘弈 · 牌桌"
        if self.has("红藤秘弈", "开始竞秘", "红藤尽头", "竞秘失败"):
            return "红藤秘弈"
        if self.has("桌边服务") and self.has("下一回合"):
            return "红藤秘弈 · 桌边服务"
        if self.has("待办事项") and self.has("城中漫游"):
            return "待办事项"
        if self.world():
            return "城市探索"
        return "暂未识别，请打开对应的游戏页面"


# 标准 1080p 探索 HUD，元组为期望文字、中心横纵坐标、半宽和半高。边界避开相邻按键外框。
EXPLORATION=(("Alt",1838,106,20,14),("观察",1826,827,21,14),("召唤马匹",1808,869,39,14),
             ("跳跃",1796,910,22,14),("冲刺",1791,953,22,14),("缓行",1796,996,22,14),
             ("功能轮盘",1778,1036,41,14))


def exploration(frame):
    """只读固定快捷键，返回可用于独立组合核验的探索标签。无纹理或缺少多个特征时返回空。"""
    # 寻路、菜单和输入层常持有同一个不可写的截图。只在对象相同时复用，不缓存下一帧。
    previous=getattr(_latest,"exploration",None)
    if previous and previous[0]() is frame and not frame.flags.writeable:
        return previous[1]
    parts=[frame[y-h:y+h,x-d:x+d] for _,x,y,d,h in EXPLORATION]
    # 允许上方按键在转场末尾晚出现；只有下方两个动作区都有笔画时才启动识别。
    if sum(part.std()>9 for part in parts[1:])<2:
        return None
    values,_=reader().text_recognizer(parts)
    # 实测固定框读为 Esc，保留读到的真实按钮名，不把其他按键一律映射为 Alt。
    labels=[Label(clean,x,y,float(score)) for (word,x,y,_,_),(raw,score) in zip(EXPLORATION,values)
            if (clean:="".join(raw.split())) in (("Alt","Esc") if word=="Alt" else (word,)) and score>=.59]
    page=Page(tuple(labels))
    result=page if page.world() else None
    if not frame.flags.writeable:
        _latest.exploration=(weakref.ref(frame),result)
    return result


def envelope(page, frame):
    """从主菜单的两条折线及信封外框定位雀鸟邮政，返回图案中心或空。"""
    if (frame is None or not page.safe().main_menu()
            or page.has("取消", "确认", "领取奖励", "放弃", "点击空白区域关闭")):
        return None
    # 1080p 下信封中心约为 (1415,326)。用线条构造几何模板，不复用旁边的齿轮和离开游戏图标。
    template = np.zeros((43, 55), np.uint8)
    cv2.rectangle(template, (7, 7), (47, 35), 235, 2)
    for top, bottom in ((9, 21), (14, 28)):
        cv2.polylines(template, [np.array([(8, top), (27, bottom), (46, top)])], False, 225, 3)
    template = cv2.GaussianBlur(template, (5, 5), 1.4)
    # 两张旧菜单样本轮廓分约 0.70，线条比背景亮约 62 级。低亮度相似边框也要拒绝。
    gray = cv2.cvtColor(frame[297:356, 1378:1451], cv2.COLOR_BGR2GRAY)
    scores = cv2.matchTemplate(cv2.GaussianBlur(gray, (5, 5), 1.3), template, cv2.TM_CCOEFF_NORMED)
    _, score, _, (x, y) = cv2.minMaxLoc(scores)
    tile = gray[y:y+43, x:x+55]
    if (abs(x-10) > 5 or abs(y-8) > 5 or tile[template > 125].mean() < 75
            or tile[template > 125].mean() - tile[template < 20].mean() < 40):
        return None
    if score<.62:
        # 国服夜景中带红点的信封轮廓约 .60。只在原位、相邻金色齿轮和信封四处笔画都匹配时接纳。
        # 实测底边、左右边、中央交叠分别有 113、46、46、97 个亮像素，用上下界排除整片亮底。
        if (score<.57 or abs(x-10)>2 or abs(y-7)>2 or not settings_gear(page,frame)
                or tile[template>125].mean()-tile[template<20].mean()<58
                or not 85<=(tile[31:38,7:48]>140).sum()<=146
                or not 30<=(tile[12:34,4:11]>140).sum()<=65
                or not 30<=(tile[12:34,44:51]>140).sum()<=65
                or not 70<=(tile[19:31,15:39]>140).sum()<=128):
            return None
    return Label("雀鸟邮政入口", 1378+x+27, 297+y+21)


def settings_gear(page, frame):
    """检查主菜单设置齿轮的深色中心与内外金环。位置和像素范围来自国服 1080p 实测。"""
    if not page.safe().main_menu() or frame is None:
        return None
    # 取 49 像素正方形，远离右侧的退出按钮。内环约 63 个金色像素，外环约 268 个。
    tile = frame[303:352, 1535:1584].astype(np.int16)
    yy, xx = np.ogrid[-24:25, -24:25]
    radius = np.hypot(yy, xx)
    blue, green, red = cv2.split(tile)
    gold = (red > 150) & (green > 115) & (red-blue > 28)
    if (gold[radius < 5].sum() <= 4 and gold[(radius >= 5) & (radius < 10)].sum() >= 40
            and gold[(radius >= 14) & (radius < 21)].sum() >= 155):
        return Label("设置齿轮", 1559, 327)
    return None


class FrameChanged(RuntimeError):
    """两帧按钮不同且尚未输入。仅允许无消耗的导航调用方重新识别整页。"""


def unchanged(ctx,frame,button,*,accept=None,progressive=False):
    """只确认同一按钮。普通独立步骤按秒补读，外层已有观察循环或要求相邻帧时只取一组短帧。"""
    x,y=button.x,button.y
    box=(max(0,x-72),max(0,y-24),min(1920,x+73),min(1080,y+25))
    def same(fresh):
        """同一帧先比按钮轮廓，再核对该业务的附加证据。"""
        return bool(same_feature(frame,fresh,box,.48) and (accept is None or accept(fresh)))
    if progressive:
        return require_view(ctx,same,"原位置的同一按钮")
    return require_view(ctx,same,"原位置的同一按钮",attempts=3,pause=.06)
