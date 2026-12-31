"""旅馆专用的同帧局部读字。只复用识别结果，页面关系、窗口、授权、回执仍逐次独立核实。"""
from functools import wraps
from math import nextafter
import re
import threading
import weakref

import numpy as np
from modules.control.vision import vision as _base
from modules.control.vision.vision import Page

# 一张图常用不到十组区域。上限容纳多门和货架补读，防止动态图形产生无界的框组合。
CAPACITY=192
_state=threading.local()

# 仅在旅馆局部判页使用。公共词表以外的原文也按普通页分数，不能全局放宽确认、消费和领取。
PAGE_SCORE=_base.PAGE_SCORE
PAGE_MIN=nextafter(PAGE_SCORE,1.)  # 公共补读比较 >=，取严格超过 60% 的首个浮点数。
PAGE_LABELS=frozenset((
    '会员特权','每周报酬','规则说明','进度','难度','积分兑换','希尔伯特旅馆','辉煌岁月层级','窃语与秘辛层级','摩登时代层级','配置阵容','登记入住',
    '继续入住','继续探索','续订客房','搭档预览','选择角色','主控角色','战斗失败','入住失败','挑战失败',
    '住宿中止','退房离店','继续','保留进度','退出战斗','脱离卡死','点击空白处关闭','点击空白区域关闭',
    '与目标交互后开启战斗','选择一扇门进入下一房间','与目标交互后进行随机事件','交互后结算本局',
    '与目标交','随机事','随机事件','开启事件','开启战斗','补给商店','商店','恢复生命值',
    '缓行','奔跑','行走','步行','走路','重击','强化重击','强化蓄力','手动装备','智能装配','催化剂','催化剂选择','礼宾卡选择',
    '纪念品选择','催化剂重塑','请选择1个催化剂进行重塑','查看催化剂','查看礼宾卡','查看纪念品','Bonus','额外强化'))

# 只供普通页面和引导文字。领取、付费、存档选择及不可逆分支不参与相似名消歧。
FUZZY_TITLES=PAGE_LABELS.difference({
    '积分兑换','登记入住','继续入住','继续探索','续订客房','退出战斗','保留进度','脱离卡死','退房离店',
    '请选择1个催化剂进行重塑','选择角色','主控角色','手动装备','智能装配','挑战失败','战斗失败','入住失败',
    '住宿中止','开启事件','开启战斗'})


def page_score(score):
    """仅用于普通文字，分数等于 60% 仍需补证。"""
    return PAGE_SCORE<score<=1

def page_review(frame,box,first,names):
    """只处理有实测文字的原框。可唯一归属的普通长标题优先，歧义或低分再补读。"""
    if not names or not PAGE_LABELS.issuperset(names):
        return first
    text,score=first
    if text in names:
        if page_score(score):
            return first
        choices=(text,)
    else:
        # 不拿另一个已知控件、数字或风险提示去猜页名，低分的风险词也保留。
        if (text in PAGE_LABELS or text in _base.PAGE_WORDS or not re.fullmatch('[一-鿿]{2,}',text)
            or any(w in text for w in ('支付','付费','确认','购买','领取','兑换','充值','扣除','消耗',
                '费用','花费','售价','不足','取消','登录','验证','放弃','重置','退出','终止','是否','未',
                '确定','密码','补充','重试','解锁',
                '已领','已获','已售','返还','收取','付出','失去','刷新','删除','出售','回收','替换','扣减'))):
            return first
        if page_score(score):
            near=_base.ocr_review.nearest_heading(text,names,FUZZY_TITLES)
            if near:
                return near,score
        choices=tuple(n for n in names if n not in ('积分兑换','退出战斗','请选择1个催化剂进行重塑')
            and ((len(text)==len(n)==2 and _base.ocr_review._close(text,n))
                 or (len(n)>=3 and abs(len(text)-len(n))<=1
                     and len(set(text)&set(n))>=max(2,len(set(n))-1))))
        if not choices:
            return first
    return _base.ocr_review.reconsider(frame,box,first,names=choices,minimum=PAGE_MIN)

def reset():
    """丢弃本线程的图像弱引用、只读文字结果和计数。新会话与收尾各调用一次。"""
    _state.frame=None
    _state.values={}
    _state.hits=0
    _state.misses=0

def _cache(frame):
    """只为独立执行器的一张只读原图分配结果表。图像释放后按对象身份作废，避免地址复用。"""
    if not isinstance(frame,np.ndarray) or frame.shape!=(1080,1920,3) or frame.flags.writeable:
        return None
    if not hasattr(_state,'frame'):
        reset()
    if _state.frame is None or _state.frame() is not frame:
        _state.frame=weakref.ref(frame)
        # 嵌套补读另一张图时，不能把外图的结果写进新图的缓存。
        _state.values={}
    return _state.values

def current_frame(ctx):
    """只取当前原窗最后一张观察图。输入、平移、失焦后必须重新取图。"""
    frame=getattr(ctx,'hotel_last_frame',None)
    if (frame is None or ctx.focus_pending.is_set() or frame.flags.writeable
        or getattr(ctx,'hotel_read_epoch',None)!=ctx.focus_epoch):
        return None
    # diagnostic_frame 的 _pixels 不替换 _frame。公共采集凭据绑定原图、原窗、送达数和当前执行器。
    from modules.recovery import incidents
    if incidents.frame_clear(ctx,frame):
        return frame
    if (frame is ctx._frame and ctx.frame_epoch==ctx.focus_epoch
        and ctx.last_frame>getattr(ctx,'hotel_delivery_at',0.)):
        return frame


def frame_value(read):
    """仅修饰纯像素的单参函数。返回值须不可变，不得读取指针、窗口或账本，不得返回原图切片。"""
    @wraps(read)
    def once(frame):
        """同帧复用包含漏读在内的识别结果。需要补读时由调用者重新取图。"""
        values=_cache(frame)
        if values is None:
            return read(frame)
        if read in values:
            return values[read]
        result=read(frame)
        if len(values)<CAPACITY:
            values[read]=result
        return result
    return once

def _read(frame,boxes,*,sections_mode):
    """以不可写客户区对象、算法、完整框序列为键。同一对象才可命中，其他图直接走原识别。"""
    areas=tuple(tuple(area) for area in boxes)
    # 单字批处理的输入宽度与其他框有关。不能把不同批次、不同裁边或数量的结果拼成独立证据。
    def compute():
        """原样调用固定依赖，缓存不可变页或文字元组。异常由上层按原规则处理。"""
        if sections_mode:
            return _base.sections(frame,areas)
        return tuple(_base.words_at(frame,*areas))
    values=_cache(frame)
    if values is None or any(left<420 and bottom>1035 for left,_,_,bottom in areas):
        return compute()
    key=(sections_mode,areas)
    if key in values:
        _state.hits+=1
        return values[key]
    value=compute()
    _state.misses+=1
    if len(values)<CAPACITY:
        values[key]=value
    return value

def panel(frame,group):
    """给局部框指定所属面板，动作与公共接口仍拿到原始帧。"""
    return frame,group

def words_at(frame,*boxes,names=(),pattern=None,minimum=PAGE_SCORE):
    """只缓存原批次首读。提示按实测框单独复核，不能把不同候选或门槛的结果互借。"""
    if isinstance(frame,tuple) or any(not (0<=x<r<=frame.shape[1] and 0<=y<b<=frame.shape[0]) for x,y,r,b in boxes):
        from modules.hotel.hotel_layout import read_boxes
        target,group=frame if isinstance(frame,tuple) else (frame,None)
        return read_boxes(target,group,boxes,names=names,pattern=pattern,minimum=minimum)
    return _words(frame,boxes,names=names,pattern=pattern,minimum=minimum)

def _words(frame,boxes,*,names,pattern,minimum):
    """物理框到此为止，不再回算面板。专项格式交公共接口，避免混用另一组候选的缓存。"""
    if not boxes:
        return []
    if not names and pattern is None:
        return list(_read(frame,boxes,sections_mode=False))
    names=(names,) if isinstance(names,str) else tuple(names)
    if pattern is None and minimum==PAGE_SCORE and PAGE_LABELS.issuperset(names):
        values=_read(frame,boxes,sections_mode=False)
        return [page_review(frame,b,v,names) for b,v in zip(boxes,values)]
    return _base.words_at(frame,*boxes,names=names,pattern=pattern,minimum=minimum)

def sections(frame,boxes,base=None):
    if isinstance(frame,tuple):
        from modules.hotel.hotel_layout import read_boxes
        if base is not None:
            raise ValueError("相对区域不可混用未换算的文字位置")
        return read_boxes(*frame,boxes,labels=True)
    """读取完全相同的一组局部区域。需要合并外部页时交给原实现，禁止混用不同来源的标签。"""
    if base is not None:
        return _base.sections(frame,boxes,base)
    from modules.hotel.hotel_layout import clip
    safe=[clip(frame,b) for b in boxes]
    return _read(frame,[b for b in safe if b[0]<b[2] and b[1]<b[3]],sections_mode=True)

from contextvars import ContextVar
_owner=ContextVar('hotel_context',default=None)

def bind(ctx):
    """限制在当前一次旅馆调用中，停用时不存在识别或输入任务。"""
    reset()
    return _owner.set(ctx)

def unbind(token):
    """退出后释放当帧状态，不跨账号保留像素或身份。"""
    reset()
    _owner.reset(token)

def controller():
    return _owner.get()

def clear(frame):
    from modules.control.vision import position
    p=sections(frame,[position.expand((530,281,1390,762))]).safe()
    return not p.blocking_notice() and not p.dialog()
