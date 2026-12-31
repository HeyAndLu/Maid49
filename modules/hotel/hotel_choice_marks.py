"""免费卡临按时核对本次实读的三列。只为本次同窗动作保存局部字形，切页或效果变化立即丢弃。"""
import cv2
from modules.control.vision import position
from modules.hotel import hotel_layout as layout


def snapshot(frame,kind,items):
    """只缓存当页有完整说明的列。旁卡还在淡入时，目标卡仍可单独跟踪，不签发整组三列一致。"""
    from modules.hotel.hotel_rewards import offer_cards, COLUMNS
    from modules.hotel.hotel_loot import CENTERS
    cols=CENTERS if kind=='催化剂' else COLUMNS
    if (frame is None or kind not in ('礼宾卡','纪念品','催化剂') or not items
            or tuple(i.x for i in items)!=cols or not any(i.description for i in items)
            or tuple(items)!=offer_cards(frame,kind)):
        return None
    rows=[]
    for card in items:
        if not card.description:
            continue
        delta=layout.offset(frame,('卡',kind,card.x))
        if delta is None:
            return None
        x=card.x
        # 原图标题中心在 y429，说明区首行 493，底行不超过 705，匹配始终以实测位置为准。
        parts=[]
        # 催化剂名称居中于 461，等级在上方，效果下还有两枚可变标签，和礼宾卡分开取。
        boxes=(((x-111,393,x+111,485),(x-142,504,x+142,732)) if kind=='催化剂'
               else ((x-106,410,x+106,446),(x-141,471,x+141,702)))
        for box in boxes:
            rect=layout.shifted(box,delta)
            if not rect:
                return None
            l,t,r,b=rect
            patch=cv2.cvtColor(frame[t:b,l:r],cv2.COLOR_BGR2GRAY)
            if patch.std()<5:
                return None
            parts.append((box,patch))
        rows.append((card.x,card.name,parts))
    return rows


def same(frame,kind,rows,group):
    """三列都可用时各自按全局容差复核。缺一列即交原有单列或文字路径。"""
    if not rows or tuple((x,name) for x,name,_ in rows)!=group:
        return False
    cols=tuple(x for x,_,_ in rows)
    grid=layout.card_grid(frame,kind,cols)
    if not grid:
        return False
    for (_,xdelta,ydelta),(x,name,parts) in zip(grid,rows):
        for index,(box,patch) in enumerate(parts):
            l,t,r,b=position.expand(box)
            area=cv2.cvtColor(frame[t:b,l:r],cv2.COLOR_BGR2GRAY)
            if area.shape[0]<patch.shape[0] or area.shape[1]<patch.shape[1]:
                return False
            _,score,_,at=cv2.minMaxLoc(cv2.matchTemplate(area,patch,cv2.TM_CCOEFF_NORMED))
            if not score>=(.76 if index==0 else .93):
                return False
            # 实测标题中心必须落在本列字形内，且其下紧接同一列正文，不能认另一张卡。
            px,py=l+at[0],t+at[1]
            if not position.near(px,py,box[0],box[1]):
                return False
            tx,ty=x+xdelta,(461 if kind=='催化剂' else 429)+ydelta
            if not px<=tx<px+patch.shape[1]:
                return False
            if index==0 and not py<=ty<py+patch.shape[0]:
                return False
            if index==1 and not ty<py<ty+patch.shape[0]//2:
                return False
    return True


def column_delta(frame,item,rows,*,body=False):
    """仅追踪本次决策的这一列。按原列名重新找实测位置，预选前还要求正文跟着同一列。"""
    parts=next((parts for x,name,parts in rows or () if x==item.x and name==item.name),None)
    if not parts:
        return None
    offset=None
    for area,patch in parts if body else parts[:1]:
        l,t,r,b=position.expand(area)
        gray=cv2.cvtColor(frame[t:b,l:r],cv2.COLOR_BGR2GRAY)
        if gray.shape[0]<patch.shape[0] or gray.shape[1]<patch.shape[1]:
            return None
        _,score,_,at=cv2.minMaxLoc(cv2.matchTemplate(gray,patch,cv2.TM_CCOEFF_NORMED))
        dx,dy=l+at[0]-area[0],t+at[1]-area[1]
        if score<=.60 or not position.near(dx,dy,0,0):
            return None
        if offset is None:
            offset=dx,dy
        elif not position.near(dx,dy,*offset):
            return None
    return offset


def follow_artwork(frame,kind,item,rows,proof):
    """只复用当次已核免费三选一的策略。标题、灰键或本列不再对应，即回原有整页重定位。"""
    from modules.hotel.hotel_counter import same_patch
    if not proof or not all(same_patch(frame,*part) for part in proof):
        return None
    offset=column_delta(frame,item,rows,body=True)
    if offset is None:
        return None
    dx,dy=offset
    return portrait(item.name,item.x+dx,(461 if kind=='催化剂' else 429)+dy)


def portrait(name,x,y):
    """用这一帧标题的实际中心换算卡图安全区，位移搜索区不参与点击。"""
    if y>=159:
        return layout.Control(name,(x,y-101),(x-72,y-159,x+72,y-55))


def artwork(frame,kind,item):
    """指针避开卡名。只点已核实这一列中标题正上方的图案，不占正文、邻列或底部确认键。"""
    point=layout.card_title(frame,('卡',kind,item.x))
    if point is None or kind not in ('礼宾卡','纪念品','催化剂'):
        return layout.measured(point)
    return portrait(item.name,int(point.x),int(point.y))
