"""本地文字识别与页面判定。只读取内存中的标准画面，不向日志输出整页文字。"""
import math
import os
import re
import threading
import weakref
from pathlib import Path
from dataclasses import dataclass,field
from functools import lru_cache, cached_property

import cv2
import numpy as np
from modules.management.orchestration import task_timing
from modules.control.vision import position
from modules.recovery import ocr_review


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
    """业务识字直接复用本线程已有的模型，不与后台留图共用可变状态。"""
    return _create_reader(os.cpu_count() or 2)


@lru_cache(maxsize=1)
def _evidence_reader():
    """输入前可先构造。仅独立留证线程推理，沿用整图检测和旧识字权重。"""
    return _create_reader(min(4,os.cpu_count() or 2),audit=True)


def preload_evidence():
    """只初始化独立引擎，不取屏、不推理。缓存命中时不重复记录启动耗时。"""
    if _evidence_reader.cache_info().currsize:
        return False
    _evidence_reader()
    return True


def _create_reader(cores,*,audit=False):
    """按需加载随包的 RapidOCR。本机预处理、分辨率、词表、置信度和备选模型保持一致。"""
    from rapidocr_onnxruntime import RapidOCR
    # 原默认将局部拼图的短边放大到 736，菜单小块会被放大数倍。短边下限设为 192，
    # 保持 1080p 整页和原图文字分辨率，避免在辅助小图里对大量空白做推断。
    engine=RapidOCR(use_angle_cls=False,det_model_path=None,det_limit_side_len=192)
    if not _cpu_sessions(engine,cores) and audit:
        raise RuntimeError("留图专用的 CPU 并发参数不可用")
    # 取框与读字分工。保留原定位器，所有小框、整页和直接调用都由同一份 v6 先读。
    engine.text_recognizer=ocr_review.PrimaryRecognizer(engine.text_recognizer)
    return engine


@dataclass(frozen=True)
class Label:
    """一行去空白文字及其在基准客户区内的中心像素、识别分数。"""
    text: str
    x: int
    y: int
    confidence: float = 1.0
    # 检测器返回实测框。固定框只标明取样范围，二者均不参与旧业务的标签相等判断。
    bounds: tuple|None=field(default=None,compare=False,repr=False,kw_only=True)
    sample: tuple|None=field(default=None,compare=False,repr=False,kw_only=True)

    def same_detection(self,other):
        """同一张图的重叠小框只合并同一行实测文字。此方法不用于跨帧点击。"""
        if not other or self.text!=other.text or self.bounds is None:
            return False
        x,y,r,b=self.bounds
        if other.bounds is not None:
            l,t,u,v=other.bounds
            # 两个实测文本须横纵都覆盖较小文字框的一半以上。同行不同控件仍各自保留。
            return (2*(min(r,u)-max(x,l))>min(r-x,u-l)
                    and 2*(min(b,v)-max(y,t))>min(b-y,v-t))
        if other.sample is not None:
            l,t,u,v=other.sample
            return (l<=self.x<u and t<=self.y<v
                    and 2*(min(r,u)-max(x,l))>r-x and 2*(min(b,v)-max(y,t))>b-y)
        return False

    def near(self, other):
        """候选各自按原锚点定位。跨帧只问旧点是否仍在同名实测控件内，不能用两个字心重新限位。"""
        if not other or self.text!=other.text:
            return False
        if other.bounds is not None:
            l,t,r,b=other.bounds
            return l<=self.x<r and t<=self.y<b
        # 没有实测轮廓时不可用扩大的搜索区作为点击依据。
        return other.sample is None and (self.x,self.y)==(other.x,other.y)

# 普通页面只在原调用指定的区域辨字。阈值来自玩家的 60 分要求，OCR 提供的是 0～1 的小数。
# 白名单不含领取、开始、消费、验证、角色、难度及任何数字。短页名只接受原文。
PAGE_SCORE=.60
# 局部补读接口的 minimum 包含端点。用相邻浮点数表达严格大于，不把 60.01% 舍入成 60%。
_PAGE_MIN=math.nextafter(PAGE_SCORE,1.)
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
# 这些是实际菜单、行名、键帽或普通说明。仍须逐字相同，不能加入可错一字的标题表。
# 例如换页时「经典模式」与「简化模式」必须分开。角色、难度值、收据和收费控件不借用本表。
_PAGE_TEXT=PAGE_WORDS|frozenset((
    "地产","地图","委托","搭档","搭档预览","快速编队","键鼠","重置为默认","暂停中",
    "层级","功绩进度","已通关","催化剂","商店","补给商店","恢复生命值","手动装备","智能装配","首通",
    "经典模式","简化模式","辅助化解","进攻辅助","自动释放处决","自动释放大招","自动释放切人",
    "Alt","Esc","Shift","Ctrl","Tab","跳跃","冲刺","缓行","奔跑","抓取","召唤马匹","观察",
    "冲刺Shift","缓行Ctrl","奔跑Ctrl","功能轮盘Tab","前往","快速移动","敌方情报","历练地点","进入历练",
    "行装","手法钻研材料","手法钻研材料-英雄","手法钻研核心材料","常用材料与盎司","常用材料与益司",
    "潜质突破材料","阅历提升材料","道具详情","《万物研究》精通篇","真相的行迹","真理的通途","协助报告",
    "实战锻炼","动机分析","资金筹集","燃烧实验","凝结实验","电激实验","重力实验","辐射实验","纯化实验","腐化实验",
    "英雄的道路","护卫的刚韧","凶手的执意","亡者的谕示","救星的援手","证人的裁决","永恒与瞬息","告别与焚毁",
    "狼王的狩猎","督察的管制","乱党的骚动","滚石的炮火","异国的挑战","骑士的决斗","飞驰的灯影","逃犯的计谋",
    "咖啡豆","杯型","糖浆","咖啡豆&杯型","咖啡豆＆杯型","配料","布粉","加热","拉花","经营评分",
    "按下空格","按住空格","空格","空格键","Space","SPACE","HOLD","Hold","hold",
    "下一步","下一回合","进入下一回合","点击进入下一回合","点击任意处继续","点击空白处继续",
    "红藤尽头","门外人大厅","丝绒耳室","点数","花色","知情者组合","连环类型","竞秘成功","竞秘失败",
    "营业完成","营业结束","营业失败","完成订单数量","完成时间","历练成功","战斗失败","住宿中止","退房离店",
    # 旅馆卡内的「积分兑换」仅供原文定位。safe 仍拦兑换，只有业务能核对并排除本帧进度行。
    "规则说明","会员特权","每周报酬","积分兑换","摩登时代层级","窃语与秘辛层级","辉煌岁月层级","难度",
    "配置阵容","进度","随机事件","催化剂选择","催化剂重塑","礼宾卡选择","纪念品选择",
    "选择一扇门进入下一房间","与目标交互后开启战斗","与目标交互后进行随机事件","交互后结算本局"))
# 同一活动在国服整页与窄框中分别读作弈和奔。仅合并这两个标题，不合并相邻选项。
_VINE_TITLES=frozenset(("红藤秘弈","红藤秘奔"))
_PROTECTED_WORDS=("领取","消耗","支付","确认","确定","取消","登录","购买","删除","放弃","验证","退出","重试",
                  "解锁","兑换","充值","扣除","补充","花费","付费","重置","密码","是否","已获得")
ocr_review.register_terms(PAGE_WORDS)
# 公共导航、已确认玩法的常见目标和特有词。仅提示复读，候选本身不授予点击。
ocr_review.register_terms((
    "打开菜单","下一步","继续制作","退出经营","开始营业","领取奖励","放弃奖励","确认领取",
    "周功绩","探险记录","累计消耗","前往挑战","调整队伍","进入战斗","任务完成",
    "退出战斗","继续挑战","简化模式","作战设置","自动切换","自动释放","挑战完成",
    "登记入住","配置阵容","续订客房","退房离店","住宿激励","交互后结算本局","通关奖励",
    "辉煌岁月","窃语与秘辛","摩登时代","选择一扇门","礼宾卡","催化剂","强化敌人",
    "红蔷薇","阿芙","劳伦","边沁","尔阁","库拉蒂","开始竞秘","竞秘成功","竞秘失败",
    "下一回合","继续游戏","丝绒耳室","连环类型","已获得","经典香草","馥郁榛果","琥珀焦糖"))


def _similar_title(text,name):
    """输入原始文字和单个普通页名，判断是否仅差一个汉字。三字以下不猜，数字与标点不容错。"""
    if (name not in PAGE_WORDS or len(name)<3 or abs(len(text)-len(name))>1
            or not re.fullmatch(r"[一-鿿]+",text) or text in _PAGE_TEXT):
        return False
    # 字数相同仅接受一字误识。长短相差一字时，删去多出的那一字后必须完全一致。
    if len(text)==len(name):
        return sum(a!=b for a,b in zip(text,name))==1
    long,short=(text,name) if len(text)>len(name) else (name,text)
    return any(long[:i]+long[i+1:]==short for i in range(len(long)))


def literal_score(text,score):
    """普通页面原文与模糊页名共用严格大于 60% 的规则。字段专用判据不在这里放宽。"""
    return PAGE_SCORE<score<=1 if text in _PAGE_TEXT else .65<=score<=1


def _plain_heading(text):
    """显式判页可提供新标题。表外只接受完整中文原文，不给数字、交易、身份或选择动作借用。"""
    return text in _PAGE_TEXT or bool(re.fullmatch(r"[一-鿿]{2,}",text) and not any(
        mark in text for mark in (*_PROTECTED_WORDS,"账号","扫码","实名","协议","使用","开始","提交",
                        "挑战","接受","同意","重开","继续","关闭","返回","装备","获得","更换","出售",
                        "收买","购买","放弃","出牌","弃牌","抽取","续费","扣款","身份","授权")))


def page_word(text,score,names):
    """根据一条局部实读、分数和允许的页面标题，返回唯一页名或空。普通页名以外仍须完整匹配。"""
    if not PAGE_SCORE<score<=1:
        return None
    if text in names:
        # 此入口只供页名判断。未登记的新页名也可用严格大于 60% 的完整原文，不能推断相似字。
        return text if _plain_heading(text) or literal_score(text,score) else None
    # 同字出现在确认、购买或登录指令中时不能靠删字变成一个导航目标。
    if any(mark in text for mark in _PROTECTED_WORDS):
        return None
    hits={name for name in names if _similar_title(text,name)}
    if hits==_VINE_TITLES:
        return "红藤秘弈"
    if hits:
        return next(iter(hits)) if len(hits)==1 else None
    if text in _PAGE_TEXT:
        return None
    # 长标题同样容纳两处误字。同组候选相同距离不按列表顺序猜。
    return ocr_review.nearest_heading(text,names,PAGE_WORDS)


def tab_word(label,names):
    """标签左边偶有分隔线或图标。只去除开头的装饰字符，不截去动作、风险文字或数字。"""
    raw=label.text.lstrip("·•◇◆|丨★☆-—_")
    return page_word(raw,label.confidence,names)


# 每个线程只保存一张图的只读结果。弱引用不延长帧寿命，判页和按下许可仍由各业务核实。
_latest=threading.local()


def _same_batch(frame,key,read):
    """同一执行段只复用完全相同的取景组合。区域、顺序或主读分组不同，缩放和留白也可能不同。"""
    state=ocr_review._state.get()
    if (not state or state["problem"] or ocr_review._suspended.get() or frame.flags.writeable
            or frame.shape!=(position.HEIGHT,position.WIDTH,3) or frame.dtype!=np.uint8):
        return read()
    ctx=state["ctx"]
    scope=(id(state),id(ctx.game),ctx.focus_epoch,ctx.delivered,state["failures"])
    last=getattr(_latest,"batches",None)
    if not last or last[0]() is not frame or last[1]!=scope:
        cache={}
        _latest.batches=(weakref.ref(frame,lambda _:cache.clear()),scope,cache)
    else:
        cache=last[2]
        if key in cache and ocr_review._available(state,frame):
            return cache[key]
    result=read()
    # 模型失败、停机或取景期间换窗时不留下失效的空结果。补读器独立维护其原字段口径。
    if (result is not None and len(cache)<32 and not state["problem"] and not ctx.stop.is_set()
            and not ctx.focus_pending.is_set() and scope[1:]==(id(ctx.game),ctx.focus_epoch,ctx.delivered,state["failures"])
            and not (frame is ctx._frame and ctx.frame_epoch!=ctx.focus_epoch)):
        if key[0]=="words":
            texts=(s for s,_ in result)
        elif key[0]=="sections":
            texts=(label.text for label,_,_ in result[1])
        else:
            texts=(label.text for label in result.labels)
        if not any(ocr_review._private("".join(s.split())) for s in texts):
            cache[key]=result
    return result


def _suggest(frame,box,first):
    """已读清的普通原文不跑第二个模型。只有同一小框的弱读才补证，不改成近义词。"""
    text,score=first
    if text in _PAGE_TEXT and score<=PAGE_SCORE:
        names=_VINE_TITLES if text in _VINE_TITLES else (text,)
        return ocr_review.reconsider(frame,box,first,names=names,minimum=_PAGE_MIN)
    if text in _PAGE_TEXT and text!="红藤秘奔":
        return first
    result=ocr_review.suggest(frame,box,first)
    if result[0]!=text and result[0] in _PAGE_TEXT and any(mark in text for mark in _PROTECTED_WORDS):
        return first
    return result


def words_at(frame, *boxes, names=(), pattern=None, minimum=.60):
    """按 1080p 客户区的矩形批量读字，按输入顺序返回文字和分数，不检测全屏文字位置。"""
    # 相邻候选落到画面边缘时，负索引会回卷到另一侧，超出右下的裁框也可能只剩价格尾数。
    # 快读框必须完整。缺项保留原下标，随后由所属页面在可见搜索区重定位，不能把后格读数前移。
    height,width=frame.shape[:2]
    valid=[]
    result=[("",0.) for _ in boxes]
    for i,(x,y,r,b) in enumerate(boxes):
        if 0<=x<r<=width and 0<=y<b<=height:
            valid.append((i,frame[y:b,x:r]))
    if not valid:
        return result
    def primary():
        values,_=reader().text_recognizer([part for _,part in valid])
        # 返回缺行时不能推断漏掉的是哪一格，也不能用整组空白覆盖下一次有效读取。
        if values is None or len(values)!=len(valid):
            return None
        return tuple((s,float(q)) for s,q in values)
    regions=tuple(tuple(boxes[i]) for i,_ in valid)
    # 不缓存账号保护区。只共享主读，调用方限定词、正则、收费分数仍逐项复核。
    private=any(l<position.UID_MASK[2] and b>position.UID_MASK[1] for l,t,r,b in regions)
    values=primary() if private else _same_batch(frame,("words",regions),primary)
    if values is None:
        values=[("",0.)]*len(valid)
    if isinstance(names,str):
        names=(names,)
    elif names:
        names=tuple(names)
    ordinary=bool(names) and pattern is None and all(n in _PAGE_TEXT for n in names)
    if minimum==PAGE_SCORE and ordinary:
        minimum=_PAGE_MIN
    for (i,_),(s,q) in zip(valid,values):
        first=(re.sub(r"\s+","",s).replace("／","/"),float(q))
        if ordinary and first[0] not in names and any(mark in first[0] for mark in _PROTECTED_WORDS):
            result[i]=first
        elif names or pattern is not None:
            result[i]=ocr_review.reconsider(frame,boxes[i],first,names=names,pattern=pattern,minimum=minimum)
        else:
            result[i]=_suggest(frame,boxes[i],first)
    return result


def _local_box(frame,region):
    """校验客户区内的局部框。越界、倒置、整屏或穿过账号区时不裁图。"""
    if not isinstance(frame,np.ndarray) or frame.shape!=(1080,1920,3) or frame.dtype!=np.uint8:
        return None
    if not isinstance(region,(tuple,list)) or len(region)!=4:
        return None
    if not all(isinstance(i,(int,np.integer)) and not isinstance(i,(bool,np.bool_)) for i in region):
        return None
    x,y,r,b=map(int,region)
    if not (0<=x<r<=1920 and 0<=y<b<=1080):
        return None
    if (x<420 and b>1035) or (x,y,r,b)==(0,0,1920,1080):
        return None
    return x,y,r,b


def _search_box(frame,region):
    """参考区只定搜索起点，不能因为外侧留白越界丢掉完整可见的移位文字。"""
    if (not isinstance(frame,np.ndarray) or frame.shape!=(1080,1920,3) or frame.dtype!=np.uint8
            or not isinstance(region,(tuple,list)) or len(region)!=4
            or not all(isinstance(i,(int,np.integer)) and not isinstance(i,(bool,np.bool_)) for i in region)):
        return None
    l,t,r,b=map(int,region)
    if l>r or t>b or r<0 or b<0 or l>=position.WIDTH or t>=position.HEIGHT:
        return None
    if l<=0 and t<=0 and r>=position.WIDTH-1 and b>=position.HEIGHT-1:
        return None
    # 只读公开区域；拼图逐块遮号，外部仍按原参考坐标判断候选中心。
    if r<=420 and t>=1035:
        return None
    return l,t,r,b


def _region_page(frame,area):
    """局部标签与直接分区调用共用一次检测。"""
    return sections(frame,(area,))


def text_area(core):
    """给边界上的字留出完整笔画。额外取景只提供上下文，中心仍必须在本轮允许的搜索区内。"""
    return position.text_area(core)


def measured_labels(frame,region):
    """只返回同一当前帧中中心落在允许范围内的实测标签，保留重复字供调用方排除歧义。"""
    core=_search_box(frame,region)
    if core is None:
        return ()
    return tuple(item for item in _region_page(frame,text_area(core)).labels
                 if item.bounds is not None and not (item.bounds[0]<420 and item.bounds[3]>1035)
                 and position.inside(item.x,item.y,core))


def confirm_word(frame,label,*,alternatives=()):
    """在同一实测文字框边缘取数种留白。只支持原文，保留实测中心、边界与身份，不生成新坐标。"""
    from dataclasses import replace
    if not label or not label.bounds or not label.text:
        return None
    l,t,r,b=label.bounds
    if not (0<l<r<frame.shape[1] and 0<t<b<frame.shape[0]):
        return None
    # 两种以上取景互证，弱框不能靠自己达标。测得搭档与领取受相邻图案、留白影响会交替漏读。
    boxes=[(l-d,t-d,r+d,b+d) for d in (1,2,4,5,6,8) if d<=min(l,t,frame.shape[1]-r,frame.shape[0]-b)]
    if not boxes:
        return None
    rows=words_at(frame,*boxes)
    ordinary=label.text in _PAGE_TEXT
    if any(word!=label.text and (q>=.65 or word in alternatives or ordinary and q>PAGE_SCORE
            and (word in _PAGE_TEXT or any(mark in word for mark in _PROTECTED_WORDS))) for word,q in rows):
        return None
    scores=[q for word,q in rows if word==label.text and literal_score(word,q)]
    # 检测已定位原字，留白小框漏读才补一处。不能把六个空框全部交给第二个模型。
    original_ok=literal_score(label.text,label.confidence)
    if ordinary and len(scores)==(0 if original_ok else 1):
        for box,first in zip(boxes,rows):
            if not first[0]:
                word,q=ocr_review.reconsider(frame,box,first,names=(label.text,),minimum=_PAGE_MIN)
                if word==label.text and literal_score(word,q):
                    scores.append(q)
                break
    if original_ok and scores:
        return label
    return replace(label,confidence=min(scores)) if len(scores)>=2 else None


def local_label(frame,names,region,*,heading=False):
    """快读缺字时，在调用方限定的同一控件内找唯一实测文字。默认原文，仅普通页名允许有限容错。

    返回原始文字、实测中心和分数。它不提供点击许可。调用方仍须确认所在行、当前阶段和按钮状态。
    """
    core=_search_box(frame,region)
    area=text_area(core) if core else None
    if isinstance(names,str):
        names=(names,)
    elif names:
        names=tuple(names)
    if not area or not names or not all(isinstance(n,str) and n for n in names):
        return None
    if heading and not all(_plain_heading(n) for n in names):
        return None
    # 局部检测保留真实位置，避免把固定框的中心当成目标。若两项同名，低分的一项也不能忽略。
    labels=measured_labels(frame,core)
    hits=[t for t in labels if t.text in names or (heading and page_word(t.text,t.confidence,names))]
    # 模糊标题已由 page_word 判过；不能再把原图上的错别字当成非标题并强求 65%。
    # 混合候选按本条原文选择补读门槛，补读后仍按返回的实际字段分别验分。
    def review(item):
        if item.text not in names and (item.text in _PAGE_TEXT
                or any(mark in item.text for mark in _PROTECTED_WORDS)):
            return item
        ordinary=heading or (item.text in _PAGE_TEXT if item.text in names else any(n in _PAGE_TEXT for n in names))
        return ocr_review.measured(frame,item,names,_PAGE_MIN if ordinary else .65)

    def readable(item):
        return PAGE_SCORE<item.confidence<=1 if heading else literal_score(item.text,item.confidence)

    if len(hits)==1 and hits[0].text in names and not readable(hits[0]):
        hits=[review(hits[0])]
    elif not hits:
        for item in labels:
            value=review(item)
            if value.text in names:
                hits.append(value)
    if len(hits)!=1:
        return None
    found=hits[0]
    if not readable(found) or (found.text not in names and not page_word(found.text,found.confidence,names)):
        return None
    if found.bounds is None:
        return None
    x,y,r,b=found.bounds
    left,top,right,bottom=area
    # 文字检测框触边时可能只剩半行或数字尾部。不能把截断结果当作完整控件。
    if x<=left or y<=top or r>=right or b>=bottom:
        return None
    return found


_DECIMAL_DIGITS=str.maketrans("０１２３４５６７８９","0123456789")


def loading_card(frame,title):
    """仅在已触发切换时，以左下场景名或右下进度环确认仍在读盘，不提供输入许可。"""
    # 咖啡开局、退场与旅馆退房实测的 1080p 文字带。主读一次，缺项才在全局偏移范围重定位。
    pattern=r"(?:100|[1-9]?[0-9])[%％]"
    words=words_at(frame,(38,922,203,967),(43,927,199,964),
                   (1824,969,1879,1002),(1829,973,1875,999))
    # 读盘时「生与死」的两个字在标题上分开加引号。仅在这张过场卡上合并字间标点。
    if title=="生与死":
        marks=str.maketrans("","","“”‘’「」『』﹁﹂\"'· ")
        if any(page_word(s.translate(marks),q,(title,)) for s,q in words[:2]):
            return True
    elif any(page_word(s,q,(title,)) for s,q in words[:2]):
        return True
    if any(q>=.55 and re.fullmatch(pattern,decimal_text(s)) for s,q in words[2:]):
        return True
    return bool(local_label(frame,(title,),(38,922,203,967),heading=True)
                or local_value(frame,((1818,965,1885,1006),(1823,970,1880,1003)),pattern,min_score=.55))


def decimal_text(raw):
    """只折叠全角阿拉伯数字，单位、符号和分隔符仍参与各字段的格式检查。"""
    return raw.strip().translate(_DECIMAL_DIGITS)


def light_number_bounds(frame,area,*,floor=105):
    """在已定位的深色数字栏内包住整组浅色笔画，不按固定字数或旧中心裁图。

    area 是来自本帧图标或控件的完整数字栏，不能直接传入邻格重叠的搜索区。
    无字、多行、笔画触边时返回空，交给原字段重新定位，不在这里猜数字。
    """
    box=_local_box(frame,area)
    if box is None:
        return None
    l,t,r,b=box
    ink=(frame[t:b,l:r].min(axis=2)>floor).astype(np.uint8)
    # 过滤单个发亮的尘粒。所有有效笔画一起包围，不能只取最亮或最大的一个字符。
    _,_,stats,_=cv2.connectedComponentsWithStats(ink)
    strokes=stats[1:][stats[1:,cv2.CC_STAT_AREA]>=4]
    if not len(strokes):
        return None
    left,top=strokes[:,:2].min(axis=0)
    right,bottom=(strokes[:,:2]+strokes[:,2:4]).max(axis=0)
    if (left<=0 or top<=0 or right>=r-l or bottom>=b-t or bottom-top<6 or
            right-left>5*(bottom-top) or (bottom-top)>1.8*strokes[:,3].max()):
        return None
    return tuple(map(int,(l+left,t+top,l+right,t+bottom)))


def digit_crops(frame,bounds,*,margins=((5,6),(6,7),(7,8),(8,9))):
    """从完整笔画向外留白。供个位与多位数共用，所有框都包含整串数字。"""
    if not bounds:
        return ()
    l,t,r,b=bounds
    return tuple(dict.fromkeys(box for dx,dy in margins
                    if (box:=_local_box(frame,(l-dx,t-dy,r+dx,b+dy))) is not None))


def _digit_consensus(rows,pattern,minimum,agree):
    """返回完整读数、完整候选集合和有无缺笔。缺少分母的短串触发重定位，不能直接给出数值。"""
    complete=[]
    partial=False
    for raw,confidence in rows:
        if not minimum<=confidence<=1 or not raw:
            continue
        if re.fullmatch(pattern,raw):
            complete.append(raw)
        elif any(c.isdecimal() for c in raw):
            partial=True
    unique=set(complete)
    value=complete[0] if len(unique)==1 and len(complete)>=agree and not partial else None
    return value,unique,partial


def _clipped_number(raw,box,label):
    """原框确实切过同一数字，且残片方向与被切掉的边一致，才可用重定位后的完整笔画补足。"""
    left,top,right,bottom=label.bounds
    x,y,r,b=box
    if x>=right or r<=left or y>=bottom or b<=top:
        return False
    if not raw or raw==label.text:
        return False
    # 边缘之外的两个完整金额不能相互覆盖，重叠无关的邻行也不能拼成一笔。
    if left<x and label.text.endswith(raw):
        return True
    if r<right and label.text.startswith(raw):
        return True
    return (left<x and r<right or top<y or b<bottom) and raw in label.text


def _field_text(raw,pattern,meter_icon):
    """只规范字段格式已允许的标点。余额右侧的独立加号不是分母，任何数字和单位均保留。"""
    raw=decimal_text(raw)
    if "：" in raw and re.fullmatch(pattern,raw) and re.fullmatch(pattern,raw.replace("：",":")):
        raw=raw.replace("：",":")
    if meter_icon:
        match=re.fullmatch(r"([0-9]{1,4}[/／][0-9]{1,4})[（(]?[+＋][）)]?",raw)
        if match and re.fullmatch(pattern,match[1]):
            return match[1]
    return raw


def _meter_ink(frame,core):
    """找同一行数字的完整浅色笔画。只切除实物之间的空隙，不按预期余额、分母或字数选择。"""
    l,t,r,b=text_area(core)
    if _local_box(frame,(l,t,r,b)) is None:
        return ()
    view=frame[t:b,l:r]
    # 实机余额为浅色字，旁边有彩色资源图标和独立的圆形加号。保留灰白抗锯齿部分。
    low=view.min(axis=2)
    mask=((low>115)&(view.max(axis=2)-low<65)).astype(np.uint8)
    stats=cv2.connectedComponentsWithStats(mask)[2][1:]
    # 1080p 余额字高约 18，斜杠约 23。尺寸只用于聚同行，不限制数值栏的位置。
    strokes=sorted((int(x),int(y),int(x+w),int(y+h)) for x,y,w,h,s in stats
                   if 7<=h<=42 and w<=h*1.5 and s>=7)
    groups=[]
    for x,y,u,v in strokes:
        # 先合并同行首位、斜杠与分母，再判断组宽。另一行的光点不能打断本行。
        for i in range(len(groups)-1,-1,-1):
            a,c,d,e,n=groups[i]
            short=min(v-y,e-c)
            if x-d>max(5,short*.73) or min(v,e)-max(y,c)<short*.65:
                continue
            # 分身实测 70/240 与 71/240，末位右侧还有独立 18×18 十字。
            # 数字与加号之间有一段空白，只分开双臂穿过中心的十字，不能按字数裁去末位。
            if n>=4 and x-d>.35*short and .80<(u-x)/(v-y)<1.25:
                symbol=mask[y:v,x:u]
                h,w=symbol.shape
                if (symbol[h//3:h-h//3].sum(1).max()>=.72*w
                        and symbol[:,w//3:w-w//3].sum(0).max()>=.72*h
                        and symbol.mean()<.68):
                    break
            groups[i]=(a,min(c,y),max(d,u),max(e,v),n+1)
            break
        else:
            groups.append((x,y,u,v,1))
    hits=[]
    for x,y,u,v,n in groups:
        if n<4 or not 1.6*(v-y)<u-x<6.5*(v-y):
            continue
        if x<=0 or y<=0 or u>=r-l or v>=b-t:
            continue
        box=(l+x,t+y,l+u,t+v)
        if position.inside(l+(x+u)//2,t+(y+v)//2,core):
            hits.append(box)
    return tuple(dict.fromkeys(hits))


def _meter_counterexample(text):
    """只作冲突否决。完整数字串后紧接圆形加号的残笔时，不让相反读数被下一次复读覆盖。"""
    raw=decimal_text(text).replace("／","/").rstrip("（(？?十")
    raw=_field_text(raw,r"[0-9]+/[0-9]+",True)
    return raw if re.fullmatch(r"[0-9]+/[0-9]+",raw) else None


def _ink_meter_value(frame,core,boxes,rows,nearby,pattern,minimum,agree):
    """图标和数字粘连时单独核实完整数串。返回数值与冲突标志，缺读可换框，异值须换帧。"""
    options=_meter_ink(frame,core)
    if not options:
        return None,False
    # 若区域内还有装饰文字，按数串格式区分，不能按期望分母排除其他资源。
    def complete(text):
        text=_field_text(text.replace("／","/"),r"[0-9]+/[0-9]+",True)
        return text if re.fullmatch(r"[0-9]+/[0-9]+",text) else None
    batches=[digit_crops(frame,item,margins=((3,4),(5,6),(2,2))) for item in options]
    crops=tuple(dict.fromkeys(box for group in batches for box in group))
    if len(crops)<agree:
        return None,False
    samples=words_at(frame,*crops,pattern=r"[0-9]{1,4}/[0-9]{1,4}",minimum=minimum)
    values={box:complete(text) for box,(text,q) in zip(crops,samples,strict=True) if minimum<=q<=1}
    hits=[]
    for ink,group in zip(options,batches,strict=True):
        votes=[values[box] for box in group if values.get(box)]
        if votes:
            hits.append((ink,votes))
    if not hits:
        # 裁片全带加号残尾时也可能读出相反数值。残尾只能反证，不能成为金额。
        noisy={v for raw,q in samples if minimum<=q<=1 and (v:=_meter_counterexample(raw))}
        known={v for label in nearby if (v:=_meter_counterexample(label.text))}
        return None,len(noisy|known)>1
    if len(hits)>1:
        return None,True
    ink,votes=hits[0]
    value=votes[0]
    if len(set(votes))!=1 or not re.fullmatch(pattern,value):
        return None,True
    for raw,q in samples:
        if minimum<=q<=1 and (other:=_meter_counterexample(raw)) and other!=value:
            return None,True
    # 只有边界真实截掉原数字才接受短后缀，不能忽略同帧另一个清晰的完整数值。
    for box,(raw,q) in zip(boxes,rows,strict=True):
        seen=_meter_counterexample(raw)
        if seen and seen!=value and minimum<=q<=1 and not (
                ink[0]<box[0]<ink[2] and value.endswith(seen) and box[1]<=ink[1]<ink[3]<=box[3]):
            return None,True
    for label in nearby:
        seen=_meter_counterexample(label.text)
        if seen and seen!=value:
            return None,True
    return (value if len(votes)>=agree else None),False


def local_value(frame,boxes,pattern,*,min_score=.60,agree=2,require_bounds=False,meter_icon=False,details=None):
    """同帧交叉读取数字栏。缺读时在本轮搜索范围内定位完整笔画，再以不同裁框复读。

    boxes 是同一栏的不同取景框。pattern 描述格式，不以期望金额筛选。余额和 require_bounds=True
    的变长数值须另查真实边界，不能以多个窄框一致截掉首位后的短数作为证据。
    """
    if (type(agree) is not int or agree<2 or type(min_score) not in (int,float)
            or not 0<min_score<=1 or not isinstance(pattern,(str,re.Pattern)) or type(require_bounds) is not bool):
        return None
    unique={}
    for box in boxes:
        # 候选取景允许外沿留白越界，快读仍不裁残片。无效框不能凑票，须从完整实测边界再取证。
        region=_search_box(frame,box)
        if (region is None or region[0]>=region[2] or region[1]>=region[3]
                or region[0]<420 and region[3]>1035):
            return None
        unique[region]=None
    if len(unique)<agree:
        return None
    from dataclasses import replace
    def samples(areas):
        return [(_field_text(raw,pattern,meter_icon),q) for raw,q in words_at(frame,*areas)]
    rows=samples(unique)
    value,old,partial=_digit_consensus(rows,pattern,min_score,agree)
    # 两个快读框看见不同长度时仍须查原图。后面逐框核实是否确被裁断，
    # 完整且互相矛盾的读数不能用高分、预期值或多数票裁决。
    if (value is not None and not require_bounds and not value.endswith(("/240","/300"))
            and all(_local_box(frame,box) is not None for box in unique)):
        return value
    l=min(a for a,_,_,_ in unique)
    t=min(a for _,a,_,_ in unique)
    r=max(a for _,_,a,_ in unique)
    b=max(a for _,_,_,a in unique)
    area=text_area((l,t,r,b))
    nearby=measured_labels(frame,(l,t,r,b))
    found=[replace(label,text=text) for label in nearby
           if re.fullmatch(pattern,(text:=_field_text(label.text,pattern,meter_icon)))]
    # 原栏两侧的图标可能挤进大框。只有数值栏允许按浅色笔画重定位，其他字段沿用原判断。
    # 不用多个含数字的实测行投票。已读出的异值仍交由原有裁边与冲突检查。
    if details is not None:
        # 仅存候选数量、分数和冲突标志。既不回传识别原文也不补读其它页面。
        details.update(matches=sum(bool(re.fullmatch(pattern,s)) and min_score<=q<=1 for s,q in rows),
                       expected_marks=agree,unique_count=len(found),required_score=round(min_score*1000),
                       first_score=round(max((q for s,q in rows if re.fullmatch(pattern,s)),default=0.)*1000),
                       next_score=round(max((x.confidence for x in found),default=0.)*1000),
                       no_conflict=len(old)<=1 and len(found)<=1)
    def conflict():
        if details is not None:
            details["no_conflict"]=False
        return None
    ink_read=None
    def isolated():
        nonlocal ink_read
        if not (meter_icon and require_bounds and len(found)<=1):
            return None
        if ink_read is None:
            ink_read=_ink_meter_value(frame,(l,t,r,b),unique,rows,nearby,pattern,min_score,agree)
        if ink_read[1] and details is not None:
            details["no_conflict"]=False
        return ink_read[0]
    if len(found)!=1:
        return isolated()
    label=found[0]
    # 余额旁的圆形加号会拉低整个检测框的分数。仅把其实际边框用于定位，
    # 原小框两次读准并与大框一致后，还须以相同分数要求从完整实测边界再次复读。
    def disputed(data):
        return meter_icon and any(min_score<=q<=1 and (v:=_meter_counterexample(s)) and v!=label.text
                                  for s,q in data)
    left,top,right,bottom=label.bounds
    if left<=area[0] or top<=area[1] or right>=area[2] or bottom>=area[3]:
        return None
    # 大框已经读出同一条余额，业务快读也一致时，用剥离图标的实测笔画作最后核实。
    # 不再从含图标的外接矩形重复向外裁六次。相反的完整数值始终交新帧。
    if meter_icon and require_bounds and value==label.text and label.confidence>=.60:
        isolated_value=isolated()
        if isolated_value is not None or ink_read[1]:
            return isolated_value
    if (not min_score<=label.confidence<=1
            and not (meter_icon and .60<=label.confidence<=1 and value==label.text)):
        # 只有一处完整格式但检测分偏弱，先在实测原框复核。不得用预期金额、另一格
        # 或高分异数代替首读，后面仍要求独立留白、完整数串和原始读数冲突检查。
        raw,q=ocr_review.reconsider(frame,label.bounds,(label.text,label.confidence),
                                    pattern=pattern,minimum=min_score)
        result=_field_text(raw,pattern,meter_icon)
        if not min_score<=q<=1 or result!=label.text:
            if min_score<=q<=1 and re.fullmatch(pattern,result) or disputed(((raw,q),)):
                return conflict()
            return isolated()
    # 同帧完整实测栏带加号时，另一框可能把加号认成问号。这种候选只作缺读，
    # 绝不计作一致票；数字、分母或前缀有任何差异仍交给原冲突检查。
    def button_noise(raw):
        # 圆形加号在窄裁切中只剩左括号，宽一点可能读成“十”。它们不能算票，仅排除同值尾部噪声。
        # 实际检测框含加号，或仅一个左括号且原数字与分母都已完整，仍须从实测框重读至少两次。
        return (meter_icon and (raw in (label.text+"(",label.text+"（") or
                raw in tuple(label.text+s for s in ("?","？","十"))
                and any(t.bounds==label.bounds and ("+" in t.text or "＋" in t.text) for t in nearby)))
    if partial or old-{label.text}:
        for box,(raw,q) in zip(unique,rows):
            if button_noise(raw):
                continue
            if not min_score<=q<=1 or not any(c.isdecimal() for c in raw) or raw==label.text:
                continue
            if not _clipped_number(raw,box,label):
                # 加号或图标造成的残字不作为实值。完整异值绝不能凭再投票覆盖。
                return conflict() if re.fullmatch(pattern,raw) else isolated()
    # 只从实测框向外加笔画余量。区域重复或可能越界时不能拿同一份读数当作多次确认。
    margins=((0,0),(1,1),(2,2),(4,4),(5,5),(7,7)) if meter_icon else ((0,0),(2,2),(4,3))
    parts=tuple(dict.fromkeys(box for dx,dy in margins
                     if (box:=_local_box(frame,(left-dx,top-dy,right+dx,bottom+dy))) is not None))
    if len(parts)<agree:
        return None
    # 仅在已定位的数值本体上补读，完整的两笔冲突仍在上面交给新帧处理。
    checked=samples(parts)
    value,candidates,_=_digit_consensus(checked,pattern,min_score,agree)
    if candidates-{label.text} or disputed(checked):
        return conflict()
    if value is None:
        checked=[(_field_text(s,pattern,meter_icon),q) for s,q in (
            ocr_review.reconsider(frame,box,v,pattern=pattern,minimum=min_score)
            for box,v in zip(parts,checked))]
    readings=[(s,q) for s,q in checked if not button_noise(s)]
    value,candidates,_=_digit_consensus(readings,pattern,min_score,agree)
    if candidates-{label.text} or disputed(readings):
        return conflict()
    if value is None:
        return isolated()
    return value if value==label.text else None


def progress_before_title(frame,region,*,titles,minimum=.60):
    """拆分浅色进度和同行标题，返回数字本身的实测框。只供普通进度，绝不修剪金额或账号。"""
    # 宽框中两段可能被识成一行。必须实际见到完整分数与指定标题，再按字芯拆开，不预填任一数字。
    core=_search_box(frame,region)
    if core is None or not titles:
        return None
    l,t,r,b=core
    area=position.search_area(core,padding=(r-l,b-t,(b-t)*(1+max(map(len,titles))),b-t))
    pattern=r'[1-9][0-9]?/[1-9][0-9]?'
    groups=[]
    for hit in _region_page(frame,area).labels:
        if not hit.bounds or not hit.text:
            continue
        raw=decimal_text(hit.text).replace('／','/')
        if re.fullmatch(pattern,raw) and position.inside(hit.x,hit.y,core):
            # 其他完整分数由常规读数处理，不凭已知标题从多行中选答案。
            return None
        # 红剑门名压在进度左侧，整行实际读成“战6/12”。
        # 门名在左只作为拆字线索，按右侧数值的真实笔画再读；不能截掉任何数字或补写房号。
        prefix=re.fullmatch(r'([一-鿿·]+)('+pattern+')',raw)
        match=re.fullmatch('('+pattern+r')([一-鿿·]+)',raw)
        if prefix:
            caption=prefix[1].replace('·','')
            if not caption or not any(name.startswith(caption) for name in titles):
                continue
        elif not match:
            continue
        score=hit.confidence
        if not prefix and (not minimum<=score<=1 or match[2].replace('·','') not in titles):
            # 两行紧贴时偶尔只漏门名中间一个字。按原边界复读，不能补写后缀，更不能改数字。
            terms='|'.join('·?'.join(map(re.escape,name)) for name in titles)
            text,score=ocr_review.reconsider(frame,hit.bounds,(raw,score),
                    pattern=pattern+'(?:'+terms+')',minimum=minimum)
            full=re.fullmatch('('+pattern+r')([一-鿿·]+)',decimal_text(text).replace('／','/'))
            if not full or full[1]!=match[1] or full[2].replace('·','') not in titles:
                continue
        x,y,u,v=map(int,hit.bounds)
        if (not minimum<=score<=1 or not _local_box(frame,hit.bounds)
                or not (area[0]<x<u<area[2] and area[1]<y<v<area[3])):
            continue
        value=prefix[2] if prefix else match[1]
        if not 1<=int(value.split('/')[0])<=int(value.split('/')[1]):
            continue
        # 国服左上角分母比房号暗且字小。按本行字高分离白色笔画，斜线也须有完整投影。
        tile=frame[y:v,x:u]
        low=tile.min(2)
        ink=((low>105)&(tile.max(2)-low<30)).astype(np.uint8)
        rows=cv2.connectedComponentsWithStats(ink)[2][1:].tolist()
        strokes=sorted((a,c,a+w,c+h) for a,c,w,h,n in rows if h>=(v-y)*.36 and n>=4)
        if len(strokes)<len(value):
            continue
        parts=strokes[-len(value):] if prefix else strokes[:len(value)]
        edge=(u-x-parts[-1][2]) if prefix else parts[0][0]
        if (prefix and (len(strokes)<=len(value) or strokes[-len(value)-1][2]>=parts[0][0])):
            continue
        if (parts[0][0]<=0 or edge>(v-y)*.5 or min(a[1] for a in parts)<=0
                or max(a[3] for a in parts)>=v-y or max(a[1] for a in parts)>=min(a[3] for a in parts)
                or any(not 0<=a[0]-prev[2]<=(v-y)*.45 for prev,a in zip(parts,parts[1:]))):
            continue
        end=parts[-1][2]
        if end>=u-x or ink[:,end].any():
            continue
        bounds=(x+parts[0][0],y+min(a[1] for a in parts),x+end,y+max(a[3] for a in parts))
        cx,cy=(bounds[0]+bounds[2])//2,(bounds[1]+bounds[3])//2
        if not position.inside(cx,cy,core):
            continue
        groups.append((value,bounds,cx,cy,score))
    if len(groups)!=1:
        return None
    value,bounds,cx,cy,score=groups[0]
    crops=digit_crops(frame,bounds,margins=((2,3),(4,4),(5,6)))
    if len(crops)<2:
        return None
    rows=words_at(frame,*crops,pattern=pattern,minimum=minimum)
    result,_,_=_digit_consensus([(decimal_text(v),q) for v,q in rows],pattern,minimum,2)
    return Label(value,cx,cy,score,bounds=bounds) if result==value else None


def fixed_page(frame,boxes):
    """将指定小框中实际读出的文字放在预设中心点上，供已有页面判定共用。"""
    boxes=tuple(boxes)
    rows=words_at(frame,*boxes)
    labels=tuple(Label(text,(x+r)//2,(y+b)//2,score,sample=(x,y,r,b))
                 for (x,y,r,b),(text,score) in zip(boxes,rows) if score>=.55 and text)
    # 仅保留同一不可变业务帧的弱引用。临时裁图不可借用完整客户区坐标。
    source=weakref.ref(frame) if frame.shape==(1080,1920,3) and not frame.flags.writeable else None
    return Page(labels,source=source)


def _lesson_offset(frame):
    """用教学边框的三条边共同定位。仅有同色背景、按钮或单条亮线时不建立坐标。"""
    def gold(part):
        b,g,r=cv2.split(part.astype(np.int16))
        return (r>115)&(r-b>27)&(g-b>12)

    margin=position.RADIUS
    # 正常战斗中只用稀疏的水平探针排除没有教学底边的帧，找到底边才扫描左右两侧。
    strip=gold(frame[703-margin:704+margin,560-margin:1360+margin:10])
    candidates=np.flatnonzero(strip.sum(axis=1)>=.72*80)
    if not len(candidates):
        return None
    bands=np.split(candidates,np.flatnonzero(np.diff(candidates)>1)+1)
    # 原金线与视频内容之间有深色分隔。整幅泛金的画面不能解释为教学。
    offsets=[]
    for band in bands:
        if not len(band) or len(band)>=16:
            continue
        dy=int(band[len(band)//2])-margin
        def columns(x):
            seen=gold(frame[250+dy:650+dy:10,x-margin:x+margin+1])
            pixels=np.flatnonzero(seen.mean(axis=0)>=.72)
            return [run for run in np.split(pixels,np.flatnonzero(np.diff(pixels)>1)+1)
                    if 0<len(run)<16]
        # 左右线各取实测带。抗锯齿令两侧线宽不同，按线宽容纳取整差，不强求同一列号。
        left,right=columns(520),columns(1397)
        for first,second in ((a,b) for a in left for b in right):
            if abs(first.mean()-second.mean())>max(len(first),len(second)):
                continue
            dx=round(float((first.mean()+second.mean())/2))-margin
            if (gold(frame[703+dy:704+dy,560+dx:1360+dx:10]).mean()<.72
                    or gold(frame[711+dy:712+dy,560+dx:1360+dx:10]).mean()>=.72
                    or gold(frame[250+dy:650+dy:10,512+dx:513+dx]).mean()>=.72):
                continue
            offsets.append((dx,dy))
            if len(offsets)>1:
                return None
    return offsets[0] if offsets else None


def _lesson_tabs(frame,dx,dy):
    """亮标单独定位。原版 13 行内至少三像素高、18 至 51 个实亮列，保留相对视频框的位置。"""
    anchor=(780,948,1140,948)
    l,t,r,b=position.search_area(anchor,padding=(25,6,25,6))
    dots=frame[t:b,l:r].min(axis=2)>151
    rows={948+dy}
    # 沿亮标取横向投影，不用一条固定水平线，也不让下方整片白色按钮冒充页签。
    for _,top,width,height,n in cv2.connectedComponentsWithStats(dots.astype(np.uint8))[2][1:]:
        if 18<=width<=51 and 3<=height<=18 and n>=3*18:
            rows.add(t+int(top+height//2))
    marks=[]
    for y in rows:
        if not (y-6>=t and y+7<=b and y-6>703+dy and position.near(0,y,0,948)):
            continue
        columns=np.flatnonzero(dots[y-6-t:y+7-t].sum(axis=0)>=3)
        # 只对单个亮标算列宽。保留旧版容许的断笔，旁边另一整组亮标仍须保留为歧义。
        if 18<=columns.size<=51 and columns[-1]-columns[0]<=50:
            runs=(columns,)
        else:
            runs=np.split(columns,np.flatnonzero(np.diff(columns)>1)+1)
        for bright in runs:
            if 18<=bright.size<=51 and position.inside(l+float(np.median(bright)),y,anchor):
                marks.append((y,bright+l))
    if not marks:
        return None,np.empty(0,dtype=int)
    y,active=max(marks,key=lambda hit:len(hit[1]))
    if any(abs(y-row)>=13 or 2*np.intersect1d(active,other).size<=min(active.size,other.size)
           for row,other in marks):
        return None,None
    return int(np.median(active)),active-780-dx


def _lesson_finish(frame):
    """末页文字可独立于金边移动。左侧的亮按钮底须跟着实测‘确定’，不能借通用弹窗的字。"""
    center=(960,1011)
    plate=(850,994,890,1024)
    l,t,r,b=position.expand(plate)
    back=frame[t:b,l:r].min(axis=2)
    if cv2.boxFilter(back,cv2.CV_32F,(40,30),borderType=cv2.BORDER_CONSTANT).max()<=125:
        return None
    region=(*center,*center)
    labels=measured_labels(frame,region)
    if any(v.text in ("取消","确认","领取","购买","重新挑战") for v in labels):
        return None
    words=[v for v in labels if v.text=="确定"]
    if len(words)!=1:
        return None
    item=ocr_review.measured(frame,words[0],("确定",),minimum=_PAGE_MIN)
    x,y,u,v=item.bounds
    l,t,r,b=text_area(region)
    if not (l<x<=item.x<u<r and t<y<=item.y<v<b):
        return None
    delta=position.offset(item.x,item.y,*center)
    box=position.shift(plate,*delta) if delta is not None else None
    if box is None or not PAGE_SCORE<item.confidence<=1:
        return None
    l,t,r,b=box
    if frame[t:b,l:r].min(axis=2).mean()>125:
        return item
    return None


def _lesson_arrow(frame,dx,dy):
    """先按金框找图形，图形错开时用右侧唯一实测 E 键重定位。只认箭头和键帽同时完整的那一组。"""
    def arrow_at(x,y):
        delta=position.offset(x,y,1527,461)
        if delta is None:
            return None
        box=position.shift((1505,438,1550,483),*delta)
        key=position.shift((1557,448,1586,476),*delta)
        l,t,r,b=box
        a,c,d,e=key
        ink=frame[t:b,l:r].min(axis=2)>133
        if not (58<ink.sum()<440 and 26<(frame[c:e,a:d].min(axis=2)>130).sum()<340):
            return None
        # 以箭头实亮笔画的包围框作内区。只有边缘残片或者框外的 E 不能提供下一步落点。
        yy,xx=np.where(ink)
        bounds=(l+int(xx.min()),t+int(yy.min()),l+int(xx.max())+1,t+int(yy.max())+1)
        left,top,right,bottom=bounds
        if not (l<left<=x<right<r and t<top<=y<bottom<b):
            return None
        return Label("下一步",x,y,bounds=bounds)
    found=arrow_at(1527+dx,461+dy)
    if found:
        return found
    keys=[v for v in measured_labels(frame,(1571,462,1571,462)) if v.text=="E"]
    if len(keys)==1 and PAGE_SCORE<keys[0].confidence<=1:
        return arrow_at(keys[0].x-44,keys[0].y-1)
    return None


def _lesson_state(frame):
    """同一张不可写图复用边框、页签和独立按钮。换图重算，教学已出现但控件不清时只许补读。"""
    if not isinstance(frame,np.ndarray) or frame.shape!=(1080,1920,3):
        return None
    saved=getattr(_latest,"lesson",None)
    if not frame.flags.writeable and saved and saved[0]() is frame:
        return saved[1]
    move=_lesson_offset(frame)
    state=None
    if move is not None:
        tab,bright=_lesson_tabs(frame,*move)
        finish=_lesson_finish(frame)
        arrow=_lesson_arrow(frame,*move) if tab is not None else None
        control=(finish or arrow) if bright is not None and not (finish and arrow) else None
        point=(control.x,control.y) if control else None
        state=tab,point,bright,control
    if not frame.flags.writeable:
        _latest.lesson=weakref.ref(frame),state
    return state


def lesson_covers(frame,point):
    """原请求必须落在最新教学页实测字框或箭头笔画内，定位范围不参与命中。"""
    state=_lesson_state(frame)
    if not state or not state[3] or point is None:
        return False
    l,t,r,b=state[3].bounds
    return l<=point[0]<r and t<=point[1]<b


def lesson_dismiss(point):
    """已核准的教学操作分为关闭和下一页，两块区域在全允许位移下仍分离。"""
    return bool(point and position.near(*point,960,1011))


def lesson_card(frame):
    """返回实测教学页签和当前按钮。单页无分页亮点时只返回实测确定按钮横坐标。"""
    state=_lesson_state(frame)
    if state is not None:
        return (state[0] if state[0] is not None or state[1] is None else state[1][0]),state[1]
    return None


def same_lesson(before,after):
    """用同一种控件和框内相对页签判断，实际按下仍须验证最新一帧的有效按钮。"""
    old=_lesson_state(before)
    now=_lesson_state(after)
    if (not old or not now or old[1] is None or now[1] is None
            or lesson_dismiss(old[1])!=lesson_dismiss(now[1])):
        return False
    first,last=old[2],now[2]
    if old[0] is None or now[0] is None:
        return lesson_dismiss(now[1]) and first.size==last.size==0
    overlap=np.intersect1d(first,last,assume_unique=True).size
    return 2*overlap>min(first.size,last.size)


def same_feature(base,fresh,box,threshold=.62):
    """比较小块中的笔画边缘，返回是否仍为同一图标或文字。颜色、扫光和背景无需相同。"""
    x,y,r,b=box
    if not (0<=x<r<=min(base.shape[1],fresh.shape[1]) and 0<=y<b<=min(base.shape[0],fresh.shape[0])):
        return False
    def edges(frame):
        """只提取横纵亮度梯度，忽略整块高亮或反色。"""
        gray=cv2.cvtColor(frame[y:b,x:r],cv2.COLOR_BGR2GRAY)
        return cv2.magnitude(cv2.Sobel(gray,cv2.CV_32F,1,0),cv2.Sobel(gray,cv2.CV_32F,0,1))
    a,c=edges(base),edges(fresh)
    # CCOEFF 对整体亮度和对比度不敏感。空白区域不算特征，默认容许部分笔画被光标挡住。
    return bool(a.std()>8 and cv2.matchTemplate(c,a,cv2.TM_CCOEFF_NORMED)[0,0]>=threshold)


def recognized(frame):
    """仅允许复用同一对象且图像未被写入的整页结果。其他情况必须重新判读。"""
    page=frame_page(frame)
    return page if page is not None else scan(frame)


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
    return type(error) is RuntimeError and str(error) in ("截图为单色空帧，等待新画面", "截图为空或过暗", "截图为空或过暗，未执行操作")


@task_timing.measure("scan")
def _detections(frame,*,audit=None):
    """只做一次区域检测，v6 按原顺序识读。分区的低分行须先投回原图，不能在拼图坐标上补读或留证。"""
    # 小块中坐标已重排，不能在其第 1035 行误擦掉另一块标签。只对完整客户区遮住账号。
    work=frame
    if frame.shape==(1080,1920,3):
        work=frame.copy()
        work[1035:, :420]=0
        with ocr_review.masked_page(frame):
            if audit is None:
                rows,_=reader()(work)
            else:
                if not ocr_review._suspended.get():
                    raise RuntimeError("独立留图引擎仅用于原帧隐私检查")
                rows,times=_evidence_reader()(work)
                if isinstance(times,(tuple,list)) and len(times)==3:
                    for label,value in zip(("检测","方向","读字"),times):
                        if isinstance(value,(int,float)) and math.isfinite(value) and value>=0:
                            audit.append(f"留图{label}耗时  {value*1000:.1f} 毫秒")
    else:
        rows, _ = reader()(work)
    labels = []
    for box, raw, score in rows or []:
        text = re.sub(r"\s+", "", raw).replace("／", "/").replace("：", ":")
        x, y = np.rint(np.mean(box, axis=0)).astype(int)
        if "UID" in text.upper() or re.search(r"\d{9,}", text):
            continue
        pts=np.asarray(box)
        l,t=np.floor(pts.min(axis=0)).astype(int)
        r,b=np.ceil(pts.max(axis=0)).astype(int)
        bounds=(int(l),int(t),int(r),int(b))
        labels.append((text,int(x),int(y),float(score),bounds))
    return labels


def scan(frame):
    """返回可信文字行。遮住账号并过滤疑似编号。只有完整原图可供本线程复用。"""
    page=_same_batch(frame,("page",),lambda:_scan(frame))
    if not frame.flags.writeable and frame.shape==(1080,1920,3) and not ocr_review._suspended.get():
        _latest.last=(weakref.ref(frame),page)
    return page


def _scan(frame,*,audit=None):
    labels=[]
    for text,x,y,score,bounds in _detections(frame,audit=audit):
        # 隐私模式禁止二次识字，直接使用原文，省去无效词表近邻查找。
        if not ocr_review._suspended.get():
            text,score=_suggest(frame,bounds,(text,score))
        if score>=.55:
            labels.append(Label(text,int(x),int(y),float(score),bounds=bounds))
    return Page(tuple(labels))


def audit_frame(masked,details):
    """只读已遮 UID 的本轮独立副本。工作线程不继承操控上下文，不读窗口。"""
    l,t,r,b=position.UID_MASK
    if masked.flags.writeable or masked.shape!=(1080,1920,3) or masked[t:b,l:r].any():
        raise ValueError("未取得已遮号的固定判定图")
    with ocr_review.privacy_check():
        return _scan(masked,audit=details)


def _complete_overlaps(labels,origins,tiles):
    """一个拼块恰好裁断同行文字时，只保留另一个拼块中那一条有真实边界的完整原文。"""
    if len(tiles)<2 or len(labels)<2:
        return labels
    areas={(x,y):(l,t,r,b) for l,t,r,b,x,y in tiles}
    whole=[]
    cut=[]
    for i,item in enumerate(labels):
        if not item.bounds or not origins[i]:
            continue
        l,t,r,b=item.bounds
        if any(a<l and c<t and r<u and b<v for a,c,u,v in (areas[p] for p in origins[i])):
            whole.append((i,item))
        else:
            cut.append((i,item))
    drop=set()
    for i,part in cut:
        l,t,r,b=part.bounds
        # 保留数值、符号、否定和涉及身份/交易的残片，不能为了凑选项消掉风险。
        if (not re.search('[一-鿿]',part.text) or re.search(r'[0-9０-９+%￥¥$−/]',part.text)
                or any(word in part.text for word in _PROTECTED_WORDS)):
            continue
        hits=[]
        for j,item in whole:
            if origins[i]&origins[j] or not PAGE_SCORE<item.confidence<=1:
                continue
            a,c,u,v=item.bounds
            if not (max(t,c)<min(part.y,item.y)<=max(part.y,item.y)<min(b,v)
                    and a<part.x<u and r-l<u-a):
                continue
            # 在全行的字符高度内对应同一笔画，且截断位置确是另一片的取景边。
            slack=max(1,min(b-t,v-c)//4)
            right=abs(l-a)<=slack and r<u and all(r==areas[k][2] for k in origins[i])
            left=abs(r-u)<=slack and l>a and all(l==areas[k][0] for k in origins[i])
            # 边缘常把半个字识成 ≥ 或标点。只移除外侧符号，原来的中文必须逐字吻合。
            clean=re.sub(r'^[^一-鿿]+|[^一-鿿]+$','',part.text)
            if ((right and item.text.startswith(clean) or left and item.text.rstrip('？?!！。').endswith(clean))
                    and clean and len(clean)<len(item.text)
                    and not any(w in item.text and w not in clean for w in _PROTECTED_WORDS)):
                hits.append(j)
        if len(hits)==1:
            drop.add(i)
    return [t for i,t in enumerate(labels) if i not in drop]


def sections(frame,boxes,base=None):
    """只识别指定的按钮、标题或提示区域，返回原坐标的文字页。可并入同一帧已识别的固定标签。"""
    areas=tuple(tuple(box) for box in boxes)
    # 同一拼图只做一次定位、识字和原坐标回投。额外标签可来自当前步骤的不同判据，
    # 每次都按实际原框、来源和冲突重新合并，绝不把别的调用方的标签当成本次证据。
    tiles,rows=_same_batch(frame,("sections",areas),lambda:_section_rows(frame,areas))
    found=list(base.labels) if base else []
    origins=[set() for _ in found]
    for candidate,source,complete in rows:
        repeated=[i for i,old in enumerate(found) if source not in origins[i] and
                  (candidate.same_detection(old) or old.bounds is None and old.sample is None and candidate.near(old))]
        if len(repeated)==1:
            i=repeated[0]
            # 记录曾见此行的每块图，防止后一个区内的两个同名项都被首区同一标签吞掉。
            origins[i].add(source)
            old=found[i]
            # 只用同名同一行的完整检测替换弱读，实测中心和边界一起换。
            if (complete and (old.sample is not None or old.bounds
                    and not literal_score(old.text,old.confidence)
                    and literal_score(candidate.text,candidate.confidence))):
                found[i]=candidate
        else:
            found.append(candidate)
            origins.append({source})
    return Page(tuple(_complete_overlaps(found,origins,tiles)))


def _section_rows(frame,boxes):
    # 窄图按行排列相邻的小块，空出 12 像素分隔，防止文字模型把两块误合成一句。
    # 一次批量调用即可处理多个位置，大块空白或角色动画不进入文字检测。
    areas=[]
    height,width=frame.shape[:2]
    for l,t,r,b in boxes:
        # 只拼入可见区域。裁切与原坐标回投必须使用同一个原点和宽高。
        l,t,r,b=max(0,l),max(0,t),min(width,r),min(height,b)
        if l>=r or t>=b:
            continue
        region=frame[t:b,l:r]
        # 大图里的小字可能被四像素抽样全部跳过，也可能因背景很大使整体方差不足。
        # 只跳过空间上纯色的块，通道间颜色不同不算文字。
        if not region.size or not cv2.meanStdDev(region)[1].any():
            continue
        areas.append((l,t,r,b))
    if not areas:
        return (),()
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
    # 分区定位必须有实测字框。RapidOCR 在过矮或过宽的图上会跳过检测，把整幅图
    # 当成一行。对白旁的座椅亮边在 698×70 中连续三帧被当成 674 像素宽的“众”。
    # 仅补拼图下方的空白使检测器正常工作。原图、裁框、文字大小和坐标投影不变。
    engine=reader()
    height=max(bottom+12,engine.min_height+1)
    if engine.width_height_ratio>0 and width>height*engine.width_height_ratio:
        height=int(width//engine.width_height_ratio)+1
    # 拼图尺寸偶然等于客户区时避免 scan 按整页坐标再遮一次，原区域遮罩在下方逐块执行。
    if (width,height)==(position.WIDTH,position.HEIGHT):
        height+=1
    strip=np.zeros((height,width,3),np.uint8)
    for l,t,r,b,x,y in tiles:
        strip[y:y+b-t,x:x+r-l]=frame[t:b,l:r]
        # 任何区域跨越个人信息区时，在送入文字模型之前即遮挡。
        if l<420 and b>1035:
            strip[y+max(0,1035-t):y+b-t,x:x+min(420,r)-l]=0
    rows=[]
    for text,cx,cy,score,raw_box in _detections(strip):
        for l,t,r,b,x,y in tiles:
            if x<=cx<x+r-l and y<=cy<y+b-t:
                x1,y1,x2,y2=raw_box
                # 检测边框可能伸进两块之间的黑边，不能把留白换算成实际可点的像素。
                bounds=(max(x1,x)-x+l,max(y1,y)-y+t,min(x2,x+r-l)-x+l,min(y2,y+b-t)-y+t)
                if not bounds[0]<=cx-x+l<bounds[2] or not bounds[1]<=cy-y+t<bounds[3]:
                    break
                # 分区之间有黑边。跨入另一块的整行已没有单一来源，不能拿裁剩的一半当实测目标。
                if any((xx,yy)!=(x,y) and x1<xx+rr-ll and x2>xx and y1<yy+bb-tt and y2>yy
                       for ll,tt,rr,bb,xx,yy in tiles):
                    break
                # 触边行保留作遮挡等否决线索，不把缺笔或左下遮号区送给补读器提分。
                complete=l<bounds[0] and t<bounds[1] and bounds[2]<r and bounds[3]<b
                if complete and not (bounds[0]<420 and bounds[3]>1035):
                    text,score=_suggest(frame,bounds,(text,score))
                if score<.55:
                    break
                candidate=Label(text,cx-x+l,cy-y+t,float(score),bounds=bounds)
                rows.append((candidate,(x,y),complete))
                break
    return tuple(tiles),tuple(rows)


class ResourcePrompt(RuntimeError):
    """界面含资源、账号或确认信息。与超时、急停、窗口变化、识别故障区分。"""


class MonthlyArrival(ResourcePrompt):
    """只读观察遇到已核实的月卡领前卡。先撤销旧操作，正式任务再决定是否交接。"""


class TimedOverlay(ResourcePrompt):
    """同帧已出现明确的其他交互。撤回原动作，交由当前页面重新判断。"""


class ManualNotice(ResourcePrompt):
    """更新、协议或身份验证须本人处理。保护层仅传播固定类别，不引用画面文字。"""


def login_emblem(tile):
    """核实换日卡片标题左侧的蓝色花章。输入为 48×48 的 BGR 原图小块，只用作进一步核查的条件。"""
    if not isinstance(tile,np.ndarray) or tile.shape!=(48,48,3):
        return False
    # 实机约 1200 个蓝点。保留一半以上，允许动效、边缘和亮度变化。
    b,g,r=tile.astype(np.int16).transpose(2,0,1)
    return np.count_nonzero((b>120)&(b-g>45)&(g-r>24))>=650


def emblem_center(tile):
    """在月卡花章原框及其四周找唯一高密度蓝色区域。输入为 48×48 加本轮四边留量的搜索图。"""
    if not isinstance(tile,np.ndarray) or tile.shape!=(48+2*position.RADIUS,)*2+(3,):
        return None
    b,g,r=tile.astype(np.int16).transpose(2,0,1)
    blue=((b>120)&(b-g>45)&(g-r>24)).astype(np.uint8)
    if np.count_nonzero(blue)<650:
        return None
    # 一次滑动求和覆盖所有完整的 48×48 窗口。使用同一真实色块的高响应区域中心，避免偏向左上角。
    counts=cv2.boxFilter(blue,cv2.CV_32F,(48,48),anchor=(24,24),normalize=False,
                         borderType=cv2.BORDER_CONSTANT)[24:-23,24:-23]
    top=float(counts.max())
    if top<650:
        return None
    groups,labels,_,_=cv2.connectedComponentsWithStats((counts>=650).astype(np.uint8))
    group=1
    if groups!=2:
        # 换日实拍中花章约 42×42；上方蓝色罗马数字贯穿搜索图上边，也能超过密度阈值。
        # 按实际连通图形排除截断长条。只接受完整且近方形的唯一花章，不能凭颜色峰值挑一个。
        compact=[]
        for l,t,w,h,n in cv2.connectedComponentsWithStats(blue)[2][1:].tolist():
            if not (0<l<l+w<blue.shape[1] and 0<t<t+h<blue.shape[0] and 27<=w<=54 and 27<=h<=54
                    and min(w,h)>=.72*max(w,h) and n>=650 and n>=.36*w*h):
                continue
            x,y=l+w//2-24,t+h//2-24
            if 0<=x<labels.shape[1] and 0<=y<labels.shape[0] and labels[y,x]:
                compact.append(int(labels[y,x]))
        if len(compact)!=1:
            return None
        group=compact[0]
        top=float(counts[labels==group].max())
    ys,xs=np.where((labels==group)&(counts>=max(650,top*.96)))
    x,y=round(float(xs.mean())),round(float(ys.mean()))
    if not login_emblem(tile[y:y+48,x:x+48]):
        return None
    return x-position.RADIUS,y-position.RADIUS


@position.frame_feature
def login_offset(frame):
    """只返回当前帧的月卡蓝花平移量。未同时核实标题、装饰和可领按钮时不能领取。"""
    if not isinstance(frame,np.ndarray) or frame.shape!=(1080,1920,3):
        return None
    l,t,r,b=position.expand((814,282,862,330))
    return emblem_center(frame[t:b,l:r])


def login_title_days(frame,title,*,offset=None):
    """从月卡花章同行解析天数，单个英文句点为实机笔画噪声，不能把前后数字拼接。"""
    pattern=r"剩余天数[:：]([0-9]{1,3})\.?"
    if title[1]>=.72 and (found:=re.fullmatch(pattern,title[0])):
        return int(found[1])
    shift=login_offset(frame) if offset is None else offset
    if shift is None:
        return None
    box=position.shift((875,280,1100,335),*shift)
    if box is None:
        return None
    (text,score),=words_at(frame,box)
    if score>=.72 and (found:=re.fullmatch(pattern,text)):
        return int(found[1])
    # 给最外侧候选整行留白。只有中心在允许范围、未被取景边界切断的天数才可参与判定。
    region=(875,277,1116,337)
    l,t,r,b=text_area(region)
    rows=measured_labels(frame,region)
    days=[found[1] for word in rows if word.confidence>=.72 and l<word.bounds[0] and t<word.bounds[1]
          and word.bounds[2]<r and word.bounds[3]<b and (found:=re.fullmatch(pattern,word.text))]
    return int(days[0]) if len(days)==1 else None


def login_reward_days(frame):
    """先找花章、两侧横线和同卡片的完整按钮，再读天数。界面识别本身没有领取权限。"""
    offset=login_offset(frame)
    if offset is None:
        return None
    dx,dy=offset
    # 花章中心会随扫光小幅变化。两侧必须在同一行各有连续亮线，不能在两个位置分别拼证据。
    rows=frame[532-position.RADIUS:533+position.RADIUS]
    required=[]
    for x in (150,1420):
        line=rows[:,max(0,x+dx):min(1920,x+dx+380):20]
        required.append(np.count_nonzero(line.min(axis=2)>170,axis=1)>=14)
    if not np.any(required[0]&required[1]):
        return None
    boxes=tuple(position.shift(box,dx,dy) for box in
                ((875,277,1116,337),(904,829,1018,870),(899,826,1021,873)))
    if None in boxes:
        return None
    title,*buttons=words_at(frame,*boxes)
    if not any(text=="点击领取" and score>=.68 for text,score in buttons):
        item=local_label(frame,("点击领取",),(899,826,1021,873))
        if not item or item.confidence<.68:
            return None
    return login_title_days(frame,title,offset=offset)


def login_reward_card(frame):
    """只读识别和诊断共用的布尔判定。即使最后一天为零，也能识别卡片并保留原页。"""
    return login_reward_days(frame) is not None


def frame_page(frame):
    """只取本线程刚读过的同一张不可写全图。换帧、局部拼图和可写图都不共用。"""
    previous=getattr(_latest,"last",None)
    if (previous and previous[0]() is frame and isinstance(frame,np.ndarray)
            and not frame.flags.writeable and frame.shape==(1080,1920,3)):
        return previous[1]
    return None


def require_frame(frame):
    """复核标准客户区和本帧已实读的独立确认层。没有读过就让业务核实自己的控件。

    不取图、不启动 OCR、不搜矩形。单个「确认」可能本来就是界面按钮，
    这里只拦同排成对的取消与确认。具体场景仍须检查上层文字、目标与操作回执。
    """
    if not isinstance(frame,np.ndarray) or frame.shape!=(1080,1920,3) or frame.dtype!=np.uint8:
        raise ResourcePrompt("实时画面尺寸或格式有变，停止输入")
    page=frame_page(frame)
    if page is None:
        return
    def buttons(names):
        return [v for v in page.labels if v.text in names and v.bounds and v.confidence>=.65
                and position.inside(v.x,v.y,(465,270,1455,858))]
    cancel=buttons(("取消",))
    if cancel:
        for left in cancel:
            for right in buttons(("确认","确定")):
                if ((left.bounds[2]<right.bounds[0] or right.bounds[2]<left.bounds[0])
                        and max(left.bounds[1],right.bounds[1])<min(left.bounds[3],right.bounds[3])):
                    raise TimedOverlay("同一画面实读到取消及确认按钮，原操作交回当前页复核")


def clear_frame(frame):
    """快速检查图像和已知的上层控件。返回真仍需本帧的业务页面和操作凭据。"""
    if frame is None:
        return False
    try:
        require_frame(frame)
    except TimedOverlay:
        return False
    return True


@dataclass(frozen=True)
class Page:
    """封装单帧文字。页面可以用关键词定位，点击必须另做完整标签与位置匹配。"""
    labels: tuple
    source: object=field(default=None,compare=False,repr=False,kw_only=True)

    @cached_property
    def text(self):
        """同一不可变文字页只拼接一次。补读、过滤、换帧都会新建页面，不继承旧文本。"""
        return "|".join(label.text for label in self.labels)

    def has(self, *words):
        """检查页面中是否至少存在一个目标关键词。"""
        text=self.text
        return any(word in text for word in words)

    def _objective_hits(self,*words):
        """辨别真正的战斗、对话提示。漫游列表会写「击败敌人」或「对话」，包括底部露出的下一行。"""
        hits=[t for t in self.labels if any(word in t.text for word in words)]
        if not hits or not self.daily() or self.blocking_notice():
            return hits
        # 实机漫游标题在左上，任务说明位于足迹列和分值列之间。只排除该列，不抹去 HUD、弹层或其他行外证据。
        return [t for t in hits if not position.inside(t.x,t.y,(480,290,1290,872))]

    def conversation_prompt(self,*,opening_alt=False):
        """探索时只排除小地图下方带任务标题的叙述行。交互框、对话页与独立短按钮仍拦截。"""
        hits=self._objective_hits("对话","交谈")
        if not hits:
            return False
        # 1080p 实机任务标题中心约 (125,256)，首行「与…女仆交谈，根据提示…」约 (270,296)。
        # 仅此判据用于导航。任务文本保留原样，购买、确认、领取和战斗等其它条件继续独立检查。
        # 仅在开局已从同帧读到右上 Alt 时传入 True。其他入口仍需完整探索判据。
        if (not (opening_alt or self.world()) or self.blocking_notice() or len(hits)!=1
                or not any(position.inside(t.x,t.y,(80,234,335,274)) and t.y<hits[0].y and PAGE_SCORE<t.confidence<=1
                           and len(t.text)>=3 and "交谈" not in t.text and "对话" not in t.text
                           for t in self.labels)):
            return True
        line=hits[0]
        if not (position.inside(line.x,line.y,(92,276,445,328)) and PAGE_SCORE<line.confidence<=1):
            return True
        return not re.fullmatch(r"(?:前往.{1,10}[，,]?)?[与和跟向找].{1,18}(?:交谈|对话)(?:[，,。].{0,16})?",line.text.strip())

    def battle_objective(self,*,opening_alt=False):
        """真实战斗目标独立判断，已核实的漫游列表和探索页任务说明不算战斗。"""
        hits=self._objective_hits("击败")
        if not hits:
            return False
        # 国服 1080p 的任务标题中心约 y=256，第二行约 y=296。战斗目标另含计数或单独以“击败”起头。
        # 只有同帧室外快捷栏、独立标题和唯一说明行都存在时，才将行内动词判为追踪文字。
        if (len(hits)!=1 or not (opening_alt or self.world()) or self.indoors() or self.has("击败所有敌人","战斗中","挑战中","暂停","重新挑战")
                or not any(position.inside(t.x,t.y,(90,238,325,272)) and t.y<hits[0].y and PAGE_SCORE<t.confidence<=1
                           and "击败" not in t.text and len(t.text)>=3 for t in self.labels)):
            return True
        line=hits[0]
        return not (position.inside(line.x,line.y,(112,281,415,319)) and PAGE_SCORE<line.confidence<=1
                    and re.fullmatch(r"[^,，。！？:：/0-9]{3,18}[，,]击败[^,，。！？:：/0-9]{2,15}",line.text))

    def heading(self,*names,region=None):
        """页名只供判别阶段。只认原区域或邻近唯一实测标题，不给出按键许可。"""
        area=region or (0,0,1919,1079)
        return bool(self._locate(names,area,heading=True))

    def _locate(self,names,region,*,heading=False):
        """原区给行列线索。要先合并同一行的实测框再排除异位同名，取样框本身不能证明偏移。"""
        if isinstance(names,str):
            names=(names,)
        else:
            names=tuple(names)
        plain=heading and all(_plain_heading(n) for n in names)
        left,top,right,bottom=region
        original=[]
        nearby=[]
        observed=[]
        for item in sorted(self.labels,key=lambda row:row.bounds is None):
            if not position.inside(item.x,item.y,region):
                continue
            exact=left<=item.x<=right and top<=item.y<=bottom
            if item.text in names and (exact or item.bounds):
                observed.append(item)
            if not exact and (item.sample is not None or item.bounds is None):  # 只允许实测框作为公共移位证据
                continue
            name=page_word(item.text,item.confidence,names) if heading else (
                item.text if item.text in names and literal_score(item.text,item.confidence) else None)
            if name is None:
                continue
            hit=item if name==item.text else Label(name,item.x,item.y,item.confidence,
                                                   bounds=item.bounds,sample=item.sample)
            # 同名的固定快读和重新定位必须覆盖同一行。两个不同按钮不能因其中一个恰在原框而消歧。
            same=[(bucket,i,old) for bucket in (original,nearby) for i,old in enumerate(bucket)
                  if old.text==name]
            if same:
                bucket,i,old=same[0]
                if not (hit.same_detection(old) or old.same_detection(hit)):
                    return None
                if hit.bounds and (not old.bounds or hit.confidence>old.confidence):
                    bucket[i]=hit
                continue
            (original if exact else nearby).append(hit)
        if not original and not nearby and self.source is not None:
            frame=self.source()
            if frame is not None and not frame.flags.writeable:
                # 原框读不清才进行扩大取景。不可把上一个画面或此页之外的缓存作为按键许可。
                found=local_label(frame,names,region,heading=plain)
                if found and not any(t.text==found.text and not found.same_detection(t) for t in observed):
                    return found
            return None
        candidates=original or nearby
        if len(candidates)!=1:
            return None
        hit=candidates[0]
        # 同名低分项同样保留歧义。采样标签与同一文字的实测框重合时，绝不返回框心代替实测。
        if any(t is not hit and (t.text==hit.text or not original) and not hit.same_detection(t)
               and not t.same_detection(hit) for t in observed):
            return None
        if hit.sample is not None and any(t.bounds and t.text==hit.text for t in observed):
            return None
        return hit

    def exact(self,names,region):
        """只允许原文一致。候选发生位移时，调用处仍须复核所属行及按钮状态。"""
        return self._locate(names,region)

    def buttons(self,names,region):
        """原矩形内的同名候选，按从上到下排序。用于分行、冲突判断和限定动作落点。"""
        left,top,right,bottom=region
        return sorted((item for item in self.labels if item.text in names and literal_score(item.text,item.confidence)
                       and left<=item.x<=right and top<=item.y<=bottom),
                      key=lambda item:(item.y,item.x))

    def only(self,names,region):
        """白名单标题可有一个汉字偏差，动作、账号和数字仍须完整。"""
        names=(names,) if isinstance(names,str) else tuple(names)
        return self._locate(names,region,heading=any(name in PAGE_WORDS for name in names))

    def at_start(self):
        """用国服 1.0.0.31 开始页右侧菜单确定起始画面，兼容闪烁的英文开始提示。"""
        # 1080p 实测菜单列 x=1858，设置和登出分别位于 y=377、477，辅助锚点允许低分。
        # 两字的“登出”实测会降至 0.61。这里仅用于辨认、阻止任务，点击阈值保持原值。
        rows={"公告":276,"设置":377,"登出":477,"修复":577,"退出":998}
        menu=[t for t in self.labels if t.text in rows and t.confidence>=.55
              and position.near(t.x,t.y,1858,rows[t.text])]
        names={t.text for t in menu}
        return {"设置","登出"}<=names and len(names)>=3

    def _mail_story(self):
        """只取同帧收件箱线索来区分信件和系统提示。正文判别不要求批量按钮先画完，不能授权输入。"""
        # 归一化客户区的左上页名、右上邮件数、右侧发件信息或附件。退层局部图常常不含底部按钮。
        return any((t.text=="邮件" and position.inside(t.x,t.y,(80,30,210,100)))
                   or ("邮件数" in t.text and position.inside(t.x,t.y,(1480,35,1735,96)))
                   or (t.text.startswith("发件人") and position.inside(t.x,t.y,(540,130,1810,350)))
                   or (t.text=="邮件附件" and position.inside(t.x,t.y,(540,630,1810,890)))
                   for t in self.labels)

    def _mail_completion(self,item):
        """只排除本行描述已完成修复的短语。OCR 分框时只连接同一行相邻字框，不跨行拼按钮。"""
        body=(540,190,1850,880)
        if not item.bounds or not position.inside(item.x,item.y,body):
            return False
        l,t,r,b=item.bounds
        line=item.text
        # 只有实际收件箱里已完成修复的叙述可排除。原行有足够证据时不再查相邻文字。
        def describes(text):
            return bool(re.search(r"(?:通过(?:线上|在线)更新已?完成|更新已?完成了?修复)",text))

        if not describes(line):
            # 文字被拆成几个框时，用本行字高判相邻。只使用有实际边界、上下重叠的文字。
            row=sorted((q for q in self.labels if q.bounds and position.inside(q.x,q.y,body)
                        and q.bounds[1]<=item.y<q.bounds[3] and t<=q.y<b),key=lambda q:q.x)
            at=next((i for i,q in enumerate(row) if q is item),None)
            if at is None:
                return False
            first=last=at
            while first and 0<=row[first].bounds[0]-row[first-1].bounds[2]<=b-t:
                first-=1
            while last+1<len(row) and 0<=row[last+1].bounds[0]-row[last].bounds[2]<=b-t:
                last+=1
            line="".join(q.text for q in row[first:last+1])
            if item.text=="更新" and (first==at or at==last or
                    not re.search(r"通过(?:线上|在线)更新已?完成",line)):
                return False
        # 只有带叙述上下文的一次完成说明可通过。裸“更新”、另一个更新提示、重启或验证请求一律保留。
        if (line.count("更新")!=1 or
                re.search("立即|重启|重新启动|下载|安装|点击|确认|登录|验证|客户端|游戏更新|版本更新|资源更新|热更新|请更新",line)):
            return False
        return describes(line)

    def has_update_text(self,*words,buttons=()):
        """按原文检查更新和身份提示。只在命中完成短语时核实收件箱正文，独立控件仍须保留。"""
        text=self.text
        if not any(w in text for w in words) and not any(t.text in buttons for t in self.labels):
            return False
        # 先按原文判断所有其它提示。“检查更新完成了修复”中的“检查更新”也不能被排除。
        done=("更新完成","更新已完成")
        if (any(w in text for w in words if w not in done)
                or any(t.text in buttons and t.text!="更新" for t in self.labels)
                or self.blocking_notice() or not self._mail_story()):
            return True
        # 只忽略匹配的叙述片段，不修改原信件、临按判断或其它标签的文字。
        return any(not self._mail_completion(t) for t in self.labels
                   if t.text in buttons or any(word in t.text for word in words if word in done))

    def check_update(self):
        """即使底层仍有正常菜单，也要拦住客户端更新、安装与账号验证。返回原页供调用方继续核对。"""
        # 不用单独的“更新”截断日常的“任务更新”一类正文。短按钮和完整更新提示单独处理。
        if (self.has_update_text("版本更新","游戏更新","下载更新","游戏版本已","客户端版本过","更新游戏","版本过低",
                     "资源更新","资源校验","校验资源","检查资源完整性","验证资源完整性","更新资源",
                     "检查更新","立即更新","更新完成","更新已完成","重新启动游戏",
                     "安装补丁","立即安装","更新补丁","点击更新","客户端更新","重启游戏","重启客户端","重新启动客户端","新版本","版本不一致","热更新",
                     "重新下载","修复客户端","同意协议","用户协议","隐私政策","确认此设备","安全验证",
                     "短信验证","扫码登录","实名认证","输入密码","账号异常","切换账号确认",
                     buttons=("更新","安装","立即重启","重新启动","开始下载"))):
            raise ManualNotice("出现更新或身份验证页面，已停止，未确认或继续输入")
        return self

    def safe(self):
        """独立确认、验证与仅有资源词的片段分开交给当前任务处理。"""
        self.check_update()
        if self.at_start():
            raise RuntimeError("仍在游戏开始画面，请先进入游戏")
        if self.has("背包已满", "背包空间不足", "网络异常", "网络连接失败", "重新连接", "连接已断开",
                    "重新登录", "连接中断", "服务器维护"):
            raise RuntimeError("检测到背包、网络或登录异常，已停止操作")
        # 邮件主题与正文会提到兑换。只有完整的五处邮箱锚点齐备，才排除弹窗区外的长句。
        # 任意中央兑换操作、短按钮、付费或账号提示仍旧中止。
        exchange = self.has("兑换") and (not self.local_mail() or any(
            "兑换" in t.text and (len(t.text) <= 4 or position.inside(t.x,t.y,(505,412,1415,815)))
            for t in self.labels))
        if self.has("退出登录", "登录账号", "账号登录", "扫码登录", "验证码"):
            raise ManualNotice("出现登录或验证提示，需要本人处理")
        if self.has("充值", "支付", "消耗确认", "确定消耗", "行程不足", "体力不足",
                    "删除确认", "确认使用", "确认购买"):
            raise ResourcePrompt("存在资源或确认提示，先核对当前页，未提交操作")
        if exchange or self.has("补充", "购买", "使用道具", "抽取"):
            if self.blocking_notice():
                raise ResourcePrompt("发现独立确认提示，先核对原操作")
            raise TimedOverlay("资源文字尚未匹配到独立弹窗，重新读取当前页")
        return self

    def vine_result(self):
        """区分红藤和咖啡共用的领取、退出图标。只在实机结算标题和获得道具两行同时出现时返回标题。"""
        title=self.only(("竞秘成功","竞秘失败"),(850,157,1070,248))
        if title and self.only(("获得道具",),(840,369,1075,451)):
            return title.text
        return None

    def without_controls(self,*verified):
        """仅为专用页的遮挡复核排除已独立核准的本帧控件，返回无回查源的页面副本。

        调用方须先核实原步骤、标题、正文和唯一控件。同名异位、其他弹窗和收费文字全部保留。
        这里只认可原标签对象或实际检测框相交的同一段文字，不能用手写坐标、按钮名或整片区域排除。
        """
        omit=set()
        for control in verified:
            if not isinstance(control,Label):
                continue
            matches=[i for i,label in enumerate(self.labels) if label is control or (
                control.bounds is not None and label.bounds is not None and control.same_detection(label))]
            if len(matches)==1:
                omit.add(matches[0])
        return Page(tuple(t for i,t in enumerate(self.labels) if i not in omit))

    def dialog(self):
        """读取屏幕中央的通用弹窗动作。只作为否决证据，不把通用按钮当作可操作目标。"""
        return any(position.inside(label.x,label.y,(465,270,1455,858)) and
                   (label.text in ("确定","确认","取消","重试","同意","继续","关闭","稍后","知道了","我知道了")
                    or any(word in label.text for word in ("是否","请确认","错误码","系统提示","网络异常")))
                   for label in self.labels)

    def blocking_notice(self):
        """识别中屏阻断提示。仅作否决依据，不把普通确认、更新或错误文字当成可点击按钮。"""
        # 1080p 页中弹窗的最宽实测范围，并保留上、下浮动空间。任务列表中的普通文字不参与。
        return self.dialog() or any(position.inside(t.x,t.y,(420,210,1490,900)) and (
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
        keys = {t.text for t in self.labels if position.inside(t.x,t.y,(1690,740,1895,1060))
                and PAGE_SCORE<t.confidence<=1}
        # 横排识别会将动作名和键帽合为一行。只拆分固定位置完全对应的三对文字。
        pairs=(("冲刺","Shift",953),("缓行","Ctrl",996),("功能轮盘","Tab",1037))
        for action,key,y in pairs:
            if any(t.text==action+key and position.inside(t.x,t.y,(1740,y,1860,y)) and PAGE_SCORE<t.confidence<=1
                   for t in self.labels):
                keys.update((action,key))
        count = len(keys & {"跳跃", "冲刺", "缓行", "召唤马匹", "功能轮盘", "观察"})
        # 右上 Esc/Alt 和右下探索动作是相互独立的特征。允许漏掉一个键帽或几条动作。
        # 右上被光照盖住时，仍需四个动作或三个动作加两个实际读出的键帽。
        top=any(t.text in ("Esc","Alt") and position.inside(t.x,t.y,(1750,55,1900,150)) and PAGE_SCORE<t.confidence<=1
                for t in self.labels)
        return bool((top and count>=2) or count>=4 or (count>=3 and len(keys & {"Shift","Ctrl","Tab"})>=2))

    def indoors(self):
        """核实室内探索七个快捷键。实机在咖啡机前没有跳跃和骑马，“缓行”也可能切为“奔跑”。"""
        # 1080p 右侧快捷键固定在四行。识别器有时将文字和键帽合成一个框，合并时仍要求整行完全相同。
        def single(words,x,y):
            """按原锚点周围的唯一标签识别室内操作栏，保留同帧组合证据。"""
            return sum(t.text in words and PAGE_SCORE<t.confidence<=1 and position.near(t.x,t.y,x,y)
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
        """与 arrival.menu_labels 共用两排搜索基准。上下顺序只用于判页，不授予实际落点。"""
        top=self.only(("待办事项",),(460,420,650,533))
        if not top:
            return False
        for name,box in (("城中动向",(364,545,540,647)),("阶段计划",(685,545,872,647))):
            lower=self.only((name,),box)
            if lower and top.y<lower.y:
                return True
        return False

    def graphics(self):
        """图像页的页名、质量行和下方设置互证。切换页签不依赖显示模式和分辨率同时可读。"""
        title=self.only(("图像",),(65,40,200,120))
        if not title:
            return False
        quality=self.only(("图像质量",),(40,245,270,320))
        if not quality:
            return False
        mode=self.only(("显示模式",),(40,340,270,410))
        resolution=self.only(("分辨率",),(40,440,270,515))
        if mode and resolution:
            return True
        # 少一行时只接受有实测边界的三行原文，不能拿固定框心、相似字或弹层底下的文字补齐。
        if not (mode or resolution) or self.blocking_notice():
            return False
        # 局部检测有自己的实测对象，不要求与固定快读对象相同。单独核原文，排除模糊纠字。
        def measured(name,area):
            item=self.exact((name,),area)
            if item and item.bounds:
                return item
            frame=self.source() if self.source is not None else None
            if item and item.sample and frame is not None and not frame.flags.writeable:
                word=local_label(frame,(name,),area)
                if word and word.same_detection(item):
                    return word
            return None
        title=measured("图像",(65,40,200,120))
        quality=measured("图像质量",(40,245,270,320))
        lower=measured("显示模式",(40,340,270,410)) if mode else measured("分辨率",(40,440,270,515))
        return bool(title and quality and lower and title.y<quality.y<lower.y)

    def obtained(self):
        """只辨认已经发放的物品提示，排除领取、兑换或消费确认。"""
        return bool(any(t.text == "已获得" and position.inside(t.x,t.y,(890,204,1030,270))
                        for t in self.labels)
                    and self.only(("点击空白区域关闭","点击空白处关闭"), (700, 930, 1220, 1040))
                    and not self.has("领取", "兑换", "消耗", "确认", "购买", "取消", "返回战斗", "重新挑战"))

    def daily(self):
        """用页名和第二个独立特征共同确认城中漫游，避免点到其他任务页。"""
        if (self.only(("待办事项",), (65, 20, 245, 65))
                and self.only(("城中漫游",), (65, 66, 245, 125))):
            # 只需要按钮列或左侧档位已经出现。任务标题和进度显示方式会随任务变化。
            return any(position.inside(t.x,t.y,(0,290,1919,900)) and (position.near(t.x,t.y,1544,t.y) and t.text in
                       ("领取","可领取","领取足迹","前往","进行中","已完成") or
                       position.inside(t.x,t.y,(350,290,435,900)) and t.text.strip(".。") in ("20","40","60","80","100") or
                       position.inside(t.x,t.y,(480,290,980,900)) and "进度" in t.text) for t in self.labels)
        # 右侧任务正文提到城中漫游不能替代左上区域内单独的标题。
        return self.heading("城中漫游",region=(65,66,245,125)) and self.has(
            "足迹", "漫游任务", "登录游戏", "当日步数", "累计获得")

    def local_mail(self):
        """只识别收件箱本身。右侧单封邮件会在“领取”和“删除”间切换，不参与批量操作。"""
        return bool(any(t.text=="邮件" and position.inside(t.x,t.y,(80,30,210,100)) for t in self.labels)
                    and any(position.inside(t.x,t.y,(1480,35,1735,96)) and re.search(r"邮件数[:：]\d{1,4}/1000$",t.text)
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
        if self.has("桌边服务") and self.has("下一回合"):
            return "红藤秘弈 · 桌边服务"
        if self.vine():
            return "红藤秘弈 · 牌桌"
        if self.has("红藤秘弈", "开始竞秘", "红藤尽头", "竞秘失败"):
            return "红藤秘弈"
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
    """先批读快捷键，组合不全时按本轮范围在两块 HUD 找实际文字和键帽，不扫描整屏。"""
    previous=getattr(_latest,"exploration",None)
    if previous and previous[0]() is frame and not frame.flags.writeable:
        return previous[1]
    boxes=tuple((x-d,y-h,x+d,y+h) for _,x,y,d,h in EXPLORATION)
    values=words_at(frame,*boxes)
    labels=[Label(text,x,y,float(score),sample=box)
            for (word,x,y,_,_),box,(text,score) in zip(EXPLORATION,boxes,values)
            if text in (("Alt","Esc") if word=="Alt" else (word,)) and PAGE_SCORE<score<=1]
    page=Page(tuple(labels))
    ready=page.world()
    if not ready:
        # 上下两组独立偏移。扩区只补本帧漏项，不因下栏偏移就丢掉已读清的上栏键帽。
        page=sections(frame,(text_area((1750,55,1900,150)),text_area((1690,740,1895,1060))),base=page)
    result=page if ready or page.world() else None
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
    # 真实图标的上盖与两侧断开，第二条折线在交点后还会斜向右下。只画外框会同时命中公告牌。
    for line in ([(7,12),(7,35),(47,35),(47,12)],[(9,8),(45,8),(27,18),(9,8)],
                 [(7,12),(27,25),(47,12)],[(27,25),(45,35)]):
        cv2.polylines(template,[np.array(line)],False,230,2)
    template=cv2.GaussianBlur(template,(5,5),1.15)
    # 主菜单现场在同样的搜索范围内由约 0.67 提高到 0.92。仍审查竞争目标和局部明暗。
    gray=cv2.cvtColor(frame,cv2.COLOR_BGR2GRAY)
    box=(1388,305,1443,348)
    found=position.find_template(cv2.GaussianBlur(gray,(5,5),1.15),box,template,min_score=.57,gap=.06)
    if found is None:
        return None
    cx,cy,score=found
    tile=gray[cy-21:cy+22,cx-27:cx+28]
    ink=tile[template>125].mean()
    contrast=ink-tile[template<20].mean()
    if ink<75 or contrast<40:
        return None
    if score<.62:
        # 光照或红点会改变相关分。弱轮廓需要邻近设置齿轮与四段内部笔画共同支持。
        gear=settings_gear(page,frame)
        if (not gear or not cx<gear.x or contrast<58
                or not 85<=(tile[31:38,7:48]>140).sum()<=146
                or not 30<=(tile[12:34,4:11]>140).sum()<=65
                or not 30<=(tile[12:34,44:51]>140).sum()<=65
                or not 70<=(tile[19:31,15:39]>140).sum()<=128):
            return None
    return Label("雀鸟邮政入口",cx,cy,bounds=(cx-27,cy-21,cx+28,cy+22))


def settings_gear(page,frame):
    """在设置区域按本轮范围搜索同心内环、外环、深色中心。两个独立金环同时命中时不猜。"""
    if not page.safe().main_menu() or frame is None:
        return None
    l,t,r,b=position.expand((1535,303,1584,352))
    blue,green,red=cv2.split(frame[t:b,l:r].astype(np.int16))
    gold=((red>150)&(green>115)&(red-blue>28)).astype(np.float32)
    if gold.sum()<195:
        return None
    yy,xx=np.ogrid[-24:25,-24:25]
    radius=np.hypot(yy,xx)
    def counts(mask):
        return np.rint(cv2.matchTemplate(gold,mask.astype(np.float32),cv2.TM_CCORR))
    dark=counts(radius<5)
    inner=counts((radius>=5)&(radius<10))
    outer=counts((radius>=14)&(radius<21))
    valid=(dark<=4)&(inner>=40)&(outer>=155)
    # 信封折角和公告牌横线也会累计足够多的金点，但围不成闭合内圈。按实测圆心的八个方向
    # 检查连续性，每段容许部分笔画缺损。位置仍从完整扩展区查找，不依赖其他按钮的固定间距。
    if np.any(valid):
        sector=(((np.arctan2(yy,xx)+np.pi)*4/np.pi).astype(int)%8)
        ring=(radius>=5)&(radius<10)
        for i in range(8):
            valid&=counts(ring&(sector==i))>=2
    if not np.any(valid):
        return None
    score=np.where(valid,2*inner+outer-4*dark,-1.)
    y,x=map(int,np.unravel_index(score.argmax(),score.shape))
    # 同一图标的宽笔画会产生多个相邻峰。直径范围以外仍有完整结构就保留歧义。
    ys,xs=np.where(valid)
    if np.any((ys-y)**2+(xs-x)**2>24**2):
        return None
    cx,cy=position.from_local((l,t,r,b),x+24,y+24)
    return Label("设置齿轮",cx,cy,bounds=(cx-24,cy-24,cx+25,cy+25))
