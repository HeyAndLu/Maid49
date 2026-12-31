"""旅馆三选一。先选适配项，只有整组都不适配才尝试用本局招待券刷新一次。"""
import json
import re

from modules.hotel import hotel_layout as layout, hotel_loot as loot
from modules.hotel.hotel_actions import send_located,confirm
from modules.hotel.hotel_session import insist


PREFIX='offer_refresh_'


def wallet(frame):
    """券额与重塑一样在右上。数字栏漏检时按全部字形识别，不能把空白当零。"""
    from modules.hotel.hotel_rewards import _reshape_balance
    value=_reshape_balance(frame)
    if value is not None:
        return value
    from modules.control.vision import vision
    from modules.hotel.hotel_counter import MONEY
    # 只取券标与圆形加号之间的完整数字栏。多框不一致时不提交。
    area=layout.shifted((1697,37,1773,85),layout.offset(frame,'重塑券') or (0,0))
    bounds=vision.light_number_bounds(frame,area) if area else None
    if bounds:
        text=vision.local_value(frame,(area,*vision.digit_crops(frame,bounds)),MONEY)
        if text is not None:
            return int(text.replace(',',''))


def quoted(frame):
    """读取刷新按钮自己的券价、可用次数、上限及实测点；不猜费用，不把无按钮当成免费。"""
    controls=loot.refresh_controls(frame)
    if not controls:
        return None
    key,row=controls
    if row is None:
        return None
    hit=layout.measured(key)
    # 上层已按位置和同类标题消歧。字可错，券价、次数、分母不能补猜。
    shown=re.fullmatch(r'(\d{1,4})[一-鿿]{2,6}:?(\d{1,2})/(\d{1,2})',layout.word(row.text))
    if not hit or not shown:
        return None
    price,left,total=map(int,shown.groups())
    if left>total:
        return None
    return price,left,total,layout.Control('刷新',hit.point,hit.bounds)


def reroll_if_unmatched(ctx,kind,items,options):
    """已知增益直接选。排序的兜底分不表示匹配，缺字或候选尚未读全也不代表三项全差。"""
    if len(options)!=len(items) or any(set(reasons)-{'其余可用增益'} for _,_,reasons in options):
        return False
    return request(ctx,kind,items)


def request(ctx,kind,items):
    """调用方已经评估过整组，只有三项都已读清且没有适配项时才来；刷新不明时优先选现有卡。"""
    from modules.hotel.hotel_rewards import same_free_columns
    from modules.hotel import hotel_vision as vision
    j=ctx.journal
    last=j.prior or {}
    # 同一组三选一最多刷新一次。切回、重读、亮边动画均不产生第二次机会。
    if (not j.active or j.pending or j.interposed or j.deferred() or j.broken or not last
            or last['step'].startswith(PREFIX) or not getattr(ctx,'hotel_dispatch',None)
            or len(items)!=3 or any(not c.description or not ctx.catalog.contains(kind,c.name) for c in items)):
        return False
    frame=ctx.hotel_last_frame
    quote=quoted(frame) if frame is not None else None
    if not quote or not quote[1] or loot.button_brightness(frame)>=91:
        return False
    price,left,total,_=quote
    funds=wallet(frame)
    if funds is None or funds<price:
        ctx.log(f'{kind} · 无适配，余券不足或读数不全，直接取本组可用项')
        return False
    group=tuple((c.x,c.name) for c in items)
    key=PREFIX+kind+'_'+str(last['n'])
    if j.issued(key):
        return False
    def target(f):
        # 同一原组、未选择、当前报价与当前余额。临按只认这一枚按钮，不按快捷键、不猜旧坐标。
        if loot.button_brightness(f)>=91 or not same_free_columns(f,kind,group):
            return None
        now=quoted(f)
        if now and now[:3]==(price,left,total) and wallet(f)==funds:
            return now[3]
    if not same_free_columns(frame,kind,group):
        return False
    proof=json.dumps([j.begin,kind,funds,price,left,total,[c.name for c in items]],ensure_ascii=False,separators=(',',':'))
    send_located(ctx,key,target,f'{kind} · 三项均无匹配收益，刷新一次 · 本局券 {price}/{funds}，次数 {left}/{total}',
                 proof,quote[3] if frame is vision.current_frame(ctx) else None,ctx.hotel_read_epoch)
    return True


def source(j):
    """原登记、原组和一次实际发出构成刷新回执范围。移回现场时只准核这笔。"""
    key=j.pending or ''
    sent=j.pending_send
    origin=j.origin(key) if j.active and key.startswith(PREFIX) else None
    if not (origin and sent and sent['step']==key and origin['n']+1==sent['n'] and len(j.issued(key))==1
            and j.prior and not j.interposed and not j.deferred() and not j.broken):
        return None
    begin,kind,funds,price,left,total,names=json.loads(origin['result'])
    if (begin==j.begin and key==PREFIX+kind+'_'+str(j.prior['n']) and 0<=price<=funds
            and 0<left<=total and len(names)==3):
        return kind,funds,price,left,total,names


def receive(ctx,page,frame):
    """实读新组与券额变化；余额或次数未对上时只重读，不能补发刷新。"""
    from modules.hotel.hotel_pages import wait_missing
    from modules.hotel.hotel_rewards import offer_cards
    j=ctx.journal
    record=source(j)
    insist(record,'原刷新凭据未核，不能重发')
    kind,funds,price,left,total,names=record
    if page.kind==kind and loot.button_brightness(frame)<91 and loot.free_row(frame):
        amount=wallet(frame)
        offer=quoted(frame)
        if amount==funds-price and (not offer or offer[1:3]==(left-1,total)):
            items=offer_cards(frame,kind)
            fresh=[c.name for c in items or ()]
            if len(fresh)==3 and (offer or price>0 and fresh!=names):
                confirm(ctx,j.pending,f'{kind} 已刷新一次 · 本局招待券 {funds} - {price} = {amount} · 新组直接选')
                return True
    return wait_missing(ctx,frame,'刷新已发，等新卡和实际券额，绝不重复刷新')
