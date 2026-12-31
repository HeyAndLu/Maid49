"""用当前帧找旅馆各面板的独立锚点。只把同一控件的内部几何关系换回局部坐标。"""
from dataclasses import dataclass,replace
import re
import unicodedata

import cv2
import numpy as np
from modules.control.vision import position, vision
from modules.hotel import hotel_vision as local


def remember(frame,key,compute):
    """同张不可变原图只定位一次。不得缓存跨帧的权限、点击或游戏身份。"""
    cache=local._cache(frame)
    token=('旅馆局部',key)
    if cache is not None and token in cache:
        return cache[token]
    value=compute()
    if cache is not None and len(cache)<local.CAPACITY:
        cache[token]=value
    return value


def clip(frame,box):
    """局部读数只用可见部分，避免负索引卷回。"""
    x,y,r,b=map(int,box)
    w,h=frame.shape[1],frame.shape[0]
    return max(0,min(w,x)),max(0,min(h,y)),max(0,min(w,r)),max(0,min(h,b))


def shifted(box,delta):
    """真实偏移只加一次。完整目标出界时返回空，不把按钮夹在边缘。"""
    return position.shift(tuple(map(int,box)),*delta) if delta is not None else None


def rank_word(s):
    """仅用于已经分离的难度栏。把 IV 认成 1V，保留竖画数量，绝不改价格和账号数字。"""
    raw=''.join(unicodedata.normalize('NFKC',s).split())
    if not re.fullmatch(r'[Iil1|Vv]{1,3}',raw):
        return raw
    rank=re.sub(r'[il1|]','I',raw).upper()
    return rank if rank in ('I','II','III','IV','V','VI') else raw


def word(s):
    value=''.join(unicodedata.normalize('NFKC',s).split())
    if '难度' in value:
        return re.sub(r'(难度[.·]?)([Iil1|Vv]{1,3})$',lambda m:m[1]+rank_word(m[2]),value)
    return value


def center(box):
    return (box[0]+box[2])//2,(box[1]+box[3])//2


def expanded(frame,boxes):
    """只在调用方指定的局部候选区做文字检测，保留实测边界及完整位置。"""
    areas=tuple(dict.fromkeys(position.expand(tuple(map(int,b))) for b in boxes))
    return remember(frame,('实测',areas),lambda:vision.sections(frame,areas))


def _page_label(frame,item,names):
    """仅在原帧实测文字边界上补读，保留原中心与重复项。"""
    first=item.text,item.confidence
    value=local.page_review(frame,item.bounds,first,names)
    return item if value==first else replace(item,text=value[0],confidence=value[1])

def matches(frame,box,pattern,*,score=.56,anchor=None,geometry=False):
    """返回完整候选。冲突保留给业务层，不凭距离、预期价或上一次数字取舍。"""
    # 模板中心恰在边缘时仍要容纳字宽和上下留白。留白只参与取景，中心和左锚仍按原框检查。
    dx=min(180,(box[2]-box[0]+1)//2)+6
    dy=min(54,(box[3]-box[1]+1)//2)+6
    padded=(box[0]-dx,box[1]-dy,box[2]+dx,box[3]+dy)
    area=position.expand(padded)
    result=[]
    names=tuple(pattern.split('|')) if isinstance(pattern,str) else ()
    ordinary=names and local.PAGE_LABELS.issuperset(names)
    for t in expanded(frame,(padded,)).labels:
        if ordinary and t.bounds and position.inside(t.x,t.y,box):
            t=_page_label(frame,t,names)
            # 小于普通页门槛的笔画仍可供内部定位，不能直接作为页面结论。
            if not geometry and not local.page_score(t.confidence):
                continue
        if not t.bounds or t.confidence<score or not re.fullmatch(pattern,word(t.text)):
            continue
        l,y,r,b=t.bounds
        if l<=area[0] or y<=area[1] or r>=area[2] or b>=area[3]:
            continue
        if anchor and not position.near(t.x,t.y,*anchor):
            continue
        if position.inside(t.x,t.y,box):
            result.append(t)
    return tuple(result)


def page_labels(frame,names,box):
    """按公共取景保留端点字形和弱同名冲突，仅返回本组实测原文，不提供动作权限。"""
    return tuple(label for item in vision.measured_labels(frame,tuple(box))
                 if (label:=_page_label(frame,item,names)).text in names)

def one(frame,names,box):
    """使用公共文字定位确认唯一的真实行，不把旧小框的中心当文字坐标。"""
    names=(names,) if isinstance(names,str) else tuple(names)
    def locate():
        if not names or not local.PAGE_LABELS.issuperset(names):
            return vision.local_label(frame,names,tuple(box))
        # 公共定位保留完整笔画和各轴 ±150 的实测中心。弱同名仍算冲突，不能靠分数筛掉。
        hits=page_labels(frame,names,box)
        if len(hits)!=1 or not local.page_score(hits[0].confidence):
            return None
        l,t,r,b=hits[0].bounds
        left,top,right,bottom=vision.text_area(tuple(box))
        if left<l<r<right and top<t<b<bottom:
            return hits[0]
    return remember(frame,('唯一',names,tuple(box)),locate)


@dataclass(frozen=True)
class Control:
    """已核实控件的实测文字。边界来自本帧字形，绝不使用扩展后的搜索区。"""
    text:str
    point:tuple
    bounds:tuple

    def covers(self,point):
        l,t,r,b=self.bounds
        return bool(point and 0<=l<=point[0]<r<=1920 and 0<=t<=point[1]<b<=1080)


def measured(hit):
    """仅接收原图内的实测文字，取样框或面板归一后的标签不能当作物理落点。"""
    if hit is None or not hit.text or not hit.bounds or hit.sample is not None:
        return None
    result=Control(hit.text,(int(hit.x),int(hit.y)),tuple(hit.bounds))
    return result if result.covers(result.point) else None


def button(frame,names,box):
    return measured(one(frame,names,box))


def page_text(frame,page,name,box):
    """面板内优先用本栏原文。缺字才从原帧找唯一实测行，不改写送检弹窗和价签的文字。"""
    l,t,r,b=box
    found=[a for a in page.labels if a.bounds and l<=a.x<r and t<=a.y<b and name in a.text]
    if len(found)==1 and local.page_score(found[0].confidence):
        return True
    return len(found)<2 and one(frame,name,box) is not None

def point(frame,key,x,y):
    """将控件内部已复核的位置换回客户区。没有定位证据不能输入。"""
    delta=offset(frame,key)
    if delta is not None and 0<=x+delta[0]<1920 and 0<=y+delta[1]<1080:
        return int(x+delta[0]),int(y+delta[1])
    return None


# 坐标均指简中 1080p 布局中各自标签的参考中心及可容纳完整文字的半宽高。
# 标签之间不共享全屏偏移。房号、任务、交互、余额、标题和正文可以分别重定位。
SPECS={
    '进度':(76,130,60,22,'进度'),
    '房号':(82,165,62,23,r'[1-9]\d?/[1-9]\d?'),
    '层级':(46,256,290,26,r'(辉煌岁月|窃语与秘辛|摩登时代)层级.*难度.*'),
    '任务':(75,306,288,26,'选择一扇门进入下一房间|与目标交互后开启战斗|与目标交互后进行随机事件|交互后结算本局'),
    '场内券':(136,228,47,20,r'\d{1,5}'),
    '生命':(961,1006,90,20,r'\d{1,6}/[1-9]\d{2,5}'),
    '交互':(945,565,21,19,'F'),
    '交互名':(1055,565,231,26,'领取奖励|购买|恢复生命值|退房离店|开启战斗|开启事件|随机事件|希尔伯特旅馆|对话|进入|交互'),
    '背包键':(1803,62,26,27,'B'),
    '菜单键':(71,93,40,21,'Esc|ESC'),
    '冲刺键':(1842,994,42,24,'Shift|Shif'),
    '步态键':(1843,1037,39,21,r'Ctrl|Ctr\]|CTRL'),
    '步态':(1790,1037,38,19,'缓行|奔跑|行走|步行|走路'),
    '模式':(1730,621,90,30,'智能装配'),
    '手动':(1796,621,90,30,'手动装备'),
    '装配':(1414,620,74,33,'催化剂'),
    '选人':(461,68,120,37,'搭档预览'),
    '入队':(1713,990,135,35,'登记入住'),
    '配置':(1638,990,140,35,'配置阵容'),
    '选角':(152,68,120,37,'选择角色'),
    '主框':(142,65,138,45,'希尔伯特旅馆|礼宾卡选择|纪念品选择|催化剂选择|催化剂重塑|商店'),
    '列表':(137,67,60,34,'商店'),
    '查看':(1440,62,155,41,'查看催化剂|查看礼宾卡|查看纪念品'),
    '查看商品':(1516,62,104,36,'查看催化剂|查看礼宾卡|查看纪念品'),
    '钱包':(1684,61,70,34,r'\d{1,2},\d{3}|\d{1,5}'),
    '重塑券':(1740,61,71,36,r'\d{1,2},\d{3}|\d{1,5}'),
    '柜台':(1663,990,96,34,'购买'),
    '票价':(1655,912,66,35,r'\d{1,2},\d{3}|\d{1,5}'),
    '售罄':(1654,913,77,29,'已售罄'),
    '确认':(1737,989,73,33,'确认'),
    '提示':(960,59,173,38,'获得礼宾卡|获得催化剂|获得纪念品|额外强化|退房离店|住宿中止|挑战失败|入住失败'),
    '失败':(960,239,111,43,'战斗失败|挑战失败|入住失败'),
    '失败退出':(706,989,99,34,'终止并结算'),
    '失败确认':(1131,764,76,37,'确认'),
    '失败取消':(789,764,64,37,'取消'),
    '结算问题':(955,580,254,41,'当前进度可获得以上奖励,是否结算.*'),
    '寻珍':(544,292,100,35,'客房寻珍'),
    '退出':(795,989,108,38,'退出'),
    '再战':(1126,989,120,38,'重新挑战'),
    '结算档':(919,104,76,22,'难度[IV]+'),
    '结算房':(997,104,56,22,r'\d{1,2}/\d{1,2}'),
    '继续':(166,808,63,34,'继续'),
    '保留':(194,897,88,33,'保留进度'),
    '退出战斗':(195,987,103,33,'退出战斗'),
    '脱困':(1797,989,94,34,'脱离卡死'),
    '暂停栏':(90,187,65,25,'进度'),
    '暂停房号':(97,219,75,27,r'[1-9]\d?/[1-9]\d?'),
    '暂停券':(152,282,65,30,r'\d{1,6}'),
    '暂停层':(55,332,286,28,'(?:辉煌岁月|窃语与秘辛|摩登时代)层级.*'),
    '首通':(1498,298,103,30,'首通奖励'),
    '详情主题':(1450,127,284,37,'(?:辉煌岁月|窃语与秘辛|摩登时代)层级'),
    '详情难度':(1470,154,72,26,'难度[IV]*'),
    '推荐':(1825,197,85,28,r'等级\d+'),
    '首领名':(960,44,180,37,r'[一-龥·•.]{2,15}'),
    '倒计时':(975,178,73,26,r'\d{1,2}:\d{2}.*'),
    '任务首行':(75,271,315,34,'(?:击败|消灭).+'),

    '强化':(966,296,126,47,'Bonus'),
    '重塑说明':(960,66,231,44,'请选择1个催化剂进行重塑'),
    '简化':(1820,980,105,44,'简化模式|经典模式'),
}
LEFT={'层级','任务','任务首行','交互名','暂停层','详情主题'}


def number(frame,boxes,pattern,*,score=.60):
    """变长数值只采唯一、完整且有边界的原文。检测与笔画复读均交公共层。"""
    return remember(frame,('完整数值',tuple(boxes),pattern,score),lambda:
                    vision.local_value(frame,boxes,pattern,min_score=score,require_bounds=True))

def reread(frame,label,pattern,*,score=.59):
    """只读已经归属到具体行列的完整内容，避免邻格同价数字跑进公共搜索范围。"""
    if not label or not label.bounds or label.confidence<score:
        return None
    l,t,r,b=map(int,label.bounds)
    if not (0<l<r<frame.shape[1] and 0<t<b<frame.shape[0]):
        return None
    # 完整字形靠近可见边界时仅裁去外侧留白。去重，不能把相同裁片算成两票。
    boxes=tuple(dict.fromkeys(clip(frame,(l-x,t-y,r+x,b+y)) for x,y in ((0,0),(2,2),(4,3))))
    # 已有真实控件边界，前两种局部裁切仍未读全才调用公共识字补读。
    reads=local.words_at(frame,*boxes)
    values=[word(v) for v,q in reads if q>=score and re.fullmatch(pattern,word(v))]
    if len(values)<2:
        if pattern in local.PAGE_LABELS:
            reads=[local.page_review(frame,b,v,(pattern,)) for b,v in zip(boxes,reads)]
        else:
            reads=[vision.ocr_review.reconsider(frame,b,v,pattern=pattern,minimum=score)
                   for b,v in zip(boxes,reads)]
        values=[word(v) for v,q in reads if q>=score and re.fullmatch(pattern,word(v))]
    name=word(label.text)
    return name if len(values)>=2 and set(values)=={name} else None

def interaction_key(frame,label,panel):
    """从本帧实际键框定位 F。图形和文字各自查找，不按文字左缘反推一个预设窄框。"""
    def read():
        link=lambda p:position.linked_key(p,label.bounds)
        keys=[k for k in panel.labels if k.bounds and word(k.text)=='F' and k.confidence>=.38
              and position.inside(k.x,k.y,position.INTERACTION_KEY)]
        if len(keys)>1:
            return None
        actual=[p for p in remember(frame,'F字芯',lambda:position.f_glyphs(frame)) if link(p)]
        if len(actual)>1:
            return None
        if actual:
            x,y=actual[0]
            if keys and not position.inside(x,y,keys[0].bounds):
                return None
            return x,y
        # 动画使字芯与边相连时先找独立金框，用实测框中心复读。多个同行候选不借键。
        caps=[p for p in remember(frame,'键框',lambda:position.interaction_caps(frame)) if link(p)]
        if len(caps)>1:
            return None
        center=caps[0] if caps else (int(keys[0].x),int(keys[0].y)) if keys else None
        if center is None or not link(center):
            return None
        x,y=center
        if not position.cap_background(frame[y-10:y+11,x-10:x+11]):
            return None
        boxes=((x-14,y-12,x+13,y+14),(x-11,y-12,x+11,y+12),(x-15,y-14,x+15,y+16))
        if sum(k=='F' and q>=.38 for k,q in local.words_at(frame,*boxes))>=2:
            return center
    return remember(frame,('实测同行键',tuple(label.bounds),label.text,tuple((tuple(a.bounds),a.text) for a in panel.labels if a.text=='F' and a.bounds)),read)


def interaction_label(frame,wanted,*,passage=False):
    """配对实测键帽和同行名称。passage 仅供已办结的服务点步行路过，绝不授权交互。"""
    def read():
        panel=expanded(frame,((891,530,1354,602),))
        # 需要对照原对象排查相邻标价。只对普通提示补字，购买及其他业务动作仍按原文。
        names=[]
        originals={}
        for raw in panel.labels:
            if not raw.bounds or not position.inside(raw.bounds[0],raw.y,position.INTERACTION_TEXT):
                continue
            a=_page_label(frame,raw,(wanted,)) if wanted in local.PAGE_LABELS else raw
            if a.confidence>=.53 and re.fullmatch(SPECS['交互名'][4],word(a.text)):
                names.append(a)
                originals[id(a)]=raw
        if (not names or len(names)>1 and (wanted!='希尔伯特旅馆' or len(names)!=2)
                or any(word(a.text)!=wanted for a in names)):
            return None
        rows=[a for a in names if interaction_key(frame,a,panel) is not None]
        if len(rows)!=1:
            return None
        item=rows[0]
        # 完整名称、实测唯一键帽和同行关系已经匹配，只有可疑的词才需要重复读字。
        minimum=local.PAGE_MIN if wanted in local.PAGE_LABELS else .56
        if not local.page_score(item.confidence) and not reread(frame,item,re.escape(wanted),score=minimum):
            return None
        # 人物站在柜台前，空栏内的桌脚被单独裁切后误读为 RE。已办完服务走向门，
        # 只需认出是原 F 提示，不再尝试对它做可交互、可购买判断。实际按 F 仍读完整栏。
        if passage and wanted in ('购买','恢复生命值','领取奖励','开启战斗','开启事件'):
            return item
        l,t,r,b=map(int,item.bounds)
        dx=l-1055
        tail=(r+2,t-6,1354+dx,b+6)
        if tail[2]<=tail[0] or clip(frame,tail)!=tail:
            return None
        # 同一整行只有 F 和购买，空白尾栏重裁却把柜台读成 DGRN。整行已覆盖时
        # 用下方实际同行检测判有无其他文字、数字及货币。只补画面偏移后未覆盖的部分。
        full=position.expand((891,530,1354,602))
        if not (full[0]<=tail[0] and full[1]<=tail[1] and full[2]>=tail[2] and full[3]>=tail[3]):
            extra=vision.sections(frame,(tail,))
            if any(o.confidence>=.46 and re.search(r'[\w￥¥$]',word(o.text)) for o in extra.labels):
                return None
        key=interaction_key(frame,item,panel)
        def in_icon(o):
            """只区分键帽和标题间实际图标内部的单字符。末尾价格、旁列及图标外数字不变。"""
            text=word(o.text)
            if not (key and o.bounds and len(text)==1 and text.isascii()
                    and key[0]<o.bounds[0]<o.bounds[2]<=l and t-6<=o.y<=b+6):
                return False
            if text.isalpha():
                return True  # 箭头曾被识别为 f。
            # 退房图标 21×21，内部蓝色门洞连续三帧被读成 1。
            # 跟随实测 F 和标题定位，数字的整个检测框必须落在同一蓝白图形内。
            if not text.isdecimal():
                return False
            left=key[0]+19
            top=max(0,min(t-7,key[1]-21))
            tile=frame[top:max(b+7,key[1]+22),left:l]
            if not tile.size:
                return False
            blue,green,red=cv2.split(tile)
            light=((blue>134)&(green>119)&(red>93)).astype('uint8')
            tint=(blue>125)&(green>90)&(cv2.subtract(blue,red)>15)
            shapes=cv2.morphologyEx(light,cv2.MORPH_CLOSE,np.ones((3,3),'uint8'))
            ol,ot,orr,ob=o.bounds
            for x,y,w,h,_ in cv2.connectedComponentsWithStats(shapes)[2][1:].tolist():
                if not (12<=h<=36 and .70*h<=w<=1.4*h and
                        left+x<=ol<orr<=left+x+w and top+y<=ot<ob<=top+y+h):
                    continue
                if tint[y:y+h,x:x+w].mean()>=.08:
                    return True
            return False
        if any(o is not originals[id(item)] and o.confidence>=.46 and t-6<=o.y<=b+6 and
               l-65<=o.x<tail[2] and not in_icon(o) and re.search(r'[\w￥¥$]',word(o.text)) for o in panel.labels):
            return None
        return item
    return remember(frame,('交互同行',wanted,passage),read)

def interaction_row(frame,wanted):
    """交互图标跟随实测键帽，文字框含图标时也不把左边界误当键帽位置。"""
    hit=interaction_label(frame,wanted)
    if hit:
        key=interaction_key(frame,hit,expanded(frame,((891,530,1354,602),)))
        if key:
            return key[0]-945,key[1]-564
    return None

def joined_progress(frame,key):
    """房内和暂停的房号都可与浮在上方的门名挤成一行。按本帧数字取回真实原点。"""
    def split():
        from modules.hotel.hotel_doors import FIGHTS,EVENTS,SERVICES
        x,y,w,h,_=SPECS[key]
        return vision.progress_before_title(frame,(x-w,y-h,x+w,y+h),
                    titles=FIGHTS+EVENTS+SERVICES+('住宿激励',),minimum=.59)
    return remember(frame,('合排进度',key),split)


def progress(frame,boxes,*,key='房号',score=.59):
    """房号处有移动门标时重找完整行，不因紧邻其它笔画放弃可读的分数。"""
    rule=SPECS[key][4]
    value=number(frame,boxes,rule,score=score)
    if value:
        return value

    if key=='房号':
        # 蓝色门牌挤在 2/8 左下，严格外边界检测会失效。先覆盖完整的进度行，
        # 再用实际字框或其上方「进度」定位，不以原房号补字。矛盾的完整分数留给下一帧。
        page=expanded(frame,((16,112,201,202),))
        found=[t for t in page.labels if t.bounds and position.inside(t.x,t.y,(42,147,138,184))
               and t.confidence>=score and re.fullmatch(rule,word(t.text))]
        values={word(t.text) for t in found}
        if len(values)>1:
            return None
        if found:
            return word(found[0].text)
        tops=[t for t in page.labels if t.bounds and word(t.text)=='进度' and t.confidence>=score
              and position.inside(t.x,t.y,(42,111,122,149))]
        if len(tops)==1:
            # 取标题下方完整一行，宽度兼容两位房号和分母，避开下排门名。
            x,y=tops[0].bounds[0],tops[0].y
            crops=[clip(frame,(x-a,y+b,x+u,y+v)) for a,b,u,v in ((14,7,100,57),(7,11,95,52))]
            values={word(t) for t,q in local.words_at(frame,*crops) if q>=score and re.fullmatch(rule,word(t))}
            if values:
                return next(iter(values)) if len(values)==1 else None
    split=joined_progress(frame,key)
    return split.text if split else None

def _text_offset(frame,key):
    hit=text_anchor(frame,key)
    if hit:
        x,y=SPECS[key][:2]
        return int((hit.bounds[0] if key in LEFT else hit.x)-x),int(hit.y-y)


def text_anchor(frame,key):
    """同一面板的位移和原文共享唯一实测行。定位用的弱字不直接授权业务。"""
    return remember(frame,('定位行',key),lambda:_text_anchor(frame,key))


def _text_anchor(frame,key):
    x,y,w,h,pattern=SPECS[key]
    if key=='交互名':
        # 实读 F(945,564)、购买(1059,553,1106,577) 均完整。独立窄框可能切到左侧图案。
        # 优先复用已成对的同行文字，原图标与字迹各算各的偏移；同行冲突不拿窄框任选。
        panel=expanded(frame,((891,530,1354,602),))
        actual=[a for a in panel.labels if a.bounds and local.page_score(a.confidence)
                and re.fullmatch(pattern+'|住宿激励',word(a.text))
                and position.inside(a.bounds[0],a.y,position.INTERACTION_TEXT)
                and interaction_key(frame,a,panel) is not None]
        if len(actual)>1:
            return None
        if actual:
            hit=actual[0]
            if position.near(hit.bounds[0],hit.y,x,y):
                return hit
    left=key in LEFT
    box=(max(0,x-12 if left else x-w),max(0,y-h),min(1920,x+w),min(1080,y+h))
    choices=matches(frame,box,pattern,score=.38 if key in ('交互','背包键') else .54,geometry=True)
    if not choices and key in ('房号','暂停房号'):
        actual=joined_progress(frame,key)
        if actual:
            choices=(actual,)
    offsets=[]
    for label in choices:
        dx=(label.bounds[0] if left else label.x)-x
        dy=label.y-y
        if position.near(dx,dy,0,0):
            offsets.append(label)
    return offsets[0] if len(offsets)==1 else None


def card_title(frame,key):
    """同帧只核一次列名，标题发光时用 v6 复读目录中不存在的实测标题。"""
    return remember(frame,('卡名',key),lambda:_card_title(frame,key))


def _card_title(frame,key):
    """三列各自找唯一标题。格间距大于两倍容差，标题必须属于本类，不能跨列借用。"""
    _,kind,col=key
    catalog=getattr(local.controller(),'catalog',None)
    if not catalog or kind not in ('礼宾卡','纪念品','催化剂'):
        return None
    y=461 if kind=='催化剂' else 429
    box=(col-154,y-29,col+154,y+29)
    variants=('开幕鸣','开幕鸣筑','开幕鸣铣','火海流尚','挥金如士','甲胃洞穿','甲宵洞穿')
    hits=[]
    from modules.recovery import ocr_review
    for t in expanded(frame,(box,)).labels:
        if (not t.bounds or not position.near(t.x,t.y,col,y) or t.bounds[0]<=0 or t.bounds[2]>=1920
                or not 1<=len(t.text)<=16):
            continue
        if not (t.confidence>.60 and catalog.contains(kind,t.text)):
            if (any(ch.isdigit() for ch in t.text) or not re.fullmatch(r'[一-龥·•]+',t.text)
                    or any(k in t.text for k in ('确认','支付','取消','购买','领取','兑换','登录','验证','消耗'))):
                continue
            # 同一张已定位的三列卡面先用当前类别的近似名，只有多解或低分才复读本行。
            name=catalog.item_name(t.text,kind=kind) if local.page_score(t.confidence) else None
            if name:
                t=replace(t,text=name)
            else:
                result=ocr_review._read(frame,tuple(map(int,t.bounds)))
                if result:
                    text,score=result.value
                    name=catalog.item_name(text,kind=kind) if local.page_score(score) else None
                    if name:
                        t=replace(t,text=name,confidence=score)
        if t.confidence>.60 and (catalog.contains(kind,t.text) or kind=='礼宾卡' and t.text in variants):
            hits.append(t)
    if len(hits)==1:
        return hits[0]
    return None

def card_grid(frame,kind,cols):
    """仅为亮边排他检查恢复三列结构。读不出一张旁卡的名字时，须有同排标题、正文与列边界。"""
    def group():
        y=461 if kind=='催化剂' else 429
        offsets={x:offset(frame,('卡',kind,x)) for x in cols}
        fitted=[d for d in offsets.values() if d is not None]
        if not fitted:
            return None
        for x in cols:
            if offsets[x] is not None:
                continue
            # 漏字列不能用于点击。独立寻找未读全的实际标题，并要求其下仍有同列说明。
            region=(x-167,y-35,x+167,y+155)
            labels=expanded(frame,[region]).labels
            choices=[t for t in labels if t.bounds and t.confidence>.42 and 1<=len(word(t.text))<=14
                     and position.near(t.x,t.y,x,y)
                     and (any(abs(t.y-y-dy)<=18 for _,dy in fitted)
                          or local.page_score(t.confidence) and re.fullmatch(r'[一-龥·•]{2,14}',word(t.text))
                          and t.bounds[2]-t.bounds[0]<=308)
                     and any(b.bounds and b.confidence>.50 and len(b.text)>=4 and abs(b.x-t.x)<158
                             and 35<b.y-t.y<143 for b in labels)]
            # 同列正文也可能是短句。已有同排标题时优先沿用它，只有缺字时再查独立位移。
            aligned=[t for t in choices if any(abs(t.y-y-dy)<=18 for _,dy in fitted)]
            choices=aligned or [t for t in choices if not any(
                prior.bounds and abs(prior.x-t.x)<158 and 35<t.y-prior.y<143
                and position.near(prior.x,prior.y,x,y) for prior in labels)]
            if len(choices)==1:
                offsets[x]=(int(choices[0].x-x),int(choices[0].y-y))
                continue
            # 一张旁卡的标题整行漏识时，可由另两张已定位的卡校准同排。此值只供查亮边，
            # 只有整行漏检才借另两列共同位移，且本列实际正文和标题笔画仍须成立。
            if choices or len(fitted)!=2 or any(abs(a-b)>14 for a,b in zip(*fitted)):
                return None
            dx,dy=(round((a+b)/2) for a,b in zip(*fitted))
            if not any(b.bounds and b.confidence>.55 and len(b.text)>=4 and
                       abs(b.x-x-dx)<158 and 35<b.y-y-dy<143 for b in labels):
                return None
            tile=crop(frame,(x-117,y-17,x+117,y+17),('偏移',dx,dy),required=True)
            ink=cv2.Canny(cv2.cvtColor(tile,cv2.COLOR_BGR2GRAY),48,119)
            if min(cv2.countNonZero(part) for part in (ink[:,:117],ink[:,117:]))<24:
                return None
            offsets[x]=(dx,dy)
        # 原列只能与自身的实测位置配对，三列横向重叠或边缘不完整时不猜测高亮。
        centers=[x+offsets[x][0] for x in cols]
        radius=170 if kind=='催化剂' else 191
        if (any(b-a<2*radius for a,b in zip(centers,centers[1:]))
                or any(not shifted((x-radius,211,x+radius,738),offsets[x]) for x in cols)):
            return None
        return tuple(('偏移',*offsets[x]) for x in cols)
    return remember(frame,('三列边框',kind,tuple(cols)),group)

def card_key(frame,kind,x):
    """礼宾卡与纪念品共用边框，须由同帧标题决定具体资料类型。"""
    if kind=='共用':
        from modules.hotel.hotel_pages import offer_title
        kind=offer_title(frame)
    return ('卡',kind,x) if kind in ('纪念品','礼宾卡','催化剂') else None


def _list_offset(frame):
    """依据本排实际等级确定列间距。某一列漏字不影响其它列，左右两种归属都成立时不猜。"""
    labels=matches(frame,(42,222,620,288),r'Lv\.\d{1,3}',score=.56)
    groups={}
    for first in labels:
        for col in range(4):
            dx,dy=first.x-106-col*144,first.y-259
            if not position.near(dx,dy,0,0):
                continue
            group=[]
            for i in range(4):
                cells=[t for t in labels if abs(t.y-first.y)<=10 and abs(t.x-106-dx-i*144)<=21]
                if len(cells)>1:
                    group=[]
                    break
                if cells:
                    group.append((i,cells[0]))
            n=len(group)
            if n>=2:
                move=(round(sum(t.x-106-i*144 for i,t in group)/n),round(sum(t.y-259 for _,t in group)/n))
                if position.near(*move,0,0):
                    groups.setdefault(n,set()).add(move)
    if not groups:
        return None
    best=groups[max(groups)]
    if len(best)==1:
        return next(iter(best))
    # 首列或末列缺字时，相邻三列可能同时解释为 1–3 或 2–4。仅由同一栏真实页签消歧。
    tab=offset(frame,'列表栏')
    aligned=[m for m in best if tab and abs(m[0]-tab[0])<48 and abs(m[1]-tab[1])<48]
    return aligned[0] if len(aligned)==1 else None


@local.frame_value
def wheel_read(frame):
    """同一张静态帧只读一次轮盘。临按新图独立读，不用旧帧补槽。"""
    from modules.combat import battle_hud
    return battle_hud.read_wheel(frame)


def wheel(frame):
    """沿用在场位、轮盘位移两个返回值。"""
    return wheel_read(frame)[:2]



def offset(frame,key):
    """不同面板分别定位。空值代表没有唯一依据，仅允许继续观察。"""
    if not key:
        return (0,0)
    def measure():
        if isinstance(key,tuple):
            if key[0]=='卡':
                hit=card_title(frame,key)
                if hit is None:
                    return None
                return int(hit.x-key[2]),int(hit.y-(461 if key[1]=='催化剂' else 429))
            if key[0]=='重塑列':
                x=key[1]
                y=468 if x in (753,1168) else 459
                words=matches(frame,(x-146,y-30,x+146,y+30),r'[一-龥]{2,12}',anchor=(x,y))
                catalog=getattr(local.controller(),'catalog',None)
                valid=[t for t in words if catalog and (catalog.contains('催化剂',t.text) or
                       local.page_score(t.confidence) and catalog.item_name(t.text,kind='催化剂'))]
                if len(valid)==1:
                    return int(valid[0].x-x),int(valid[0].y-y)
                return None
            if key[0]=='偏移':
                return key[1:]
        if key=='首行':
            return _list_offset(frame)
        if key=='队伍':
            return offset(frame,'入队') or offset(frame,'选人') or offset(frame,'选角')
        if key=='阵容栏':
            return offset(frame,'配置') or offset(frame,'入队')
        if key=='列表栏':
            return offset(frame,'选人') or offset(frame,'选角')
        if key=='装备模式':
            return offset(frame,'手动') or offset(frame,'模式')
        if key=='详情按钮':
            return offset(frame,'柜台') or offset(frame,'售罄')
        if key=='轮盘':
            return wheel(frame)[1]
        if key=='连续对白':
            return arrow_offset(frame)
        if key in SPECS:
            return _text_offset(frame,key)
        return None
    return remember(frame,('位移',key),measure)


def crop(frame,box,key=None,*,required=False):
    """按实测面板换算局部笔画。缺锚点可先读原位，出界用无效块阻止负下标。"""
    l,t,r,b=map(int,box)
    if key=='列表栏':
        # 选角与预览的页签可以分别漂移，沿用同栏偏移仅作漏字时的底色旁证。
        delta=offset(frame,'选角' if (l+r)//2<300 else '选人') or offset(frame,key)
    else:
        delta=offset(frame,key)
    actual=shifted((l,t,r,b),delta if required else delta or (0,0))
    if actual is None:
        return np.zeros((max(1,b-t),max(1,r-l),3),np.uint8)
    x,y,right,bottom=actual
    return frame[y:bottom,x:right]


@local.frame_value
def arrow_control(frame):
    """在对白继续标志周围寻找完整、小型金色箭头。多个相似标志不授权连点。"""
    box=(945,981,976,1025)
    # 给膨胀后的轮廓留出外边，实际中心仍由 position.near 限定到各轴 ±150。
    l,t,r,b=position.expand((box[0]-3,box[1]-3,box[2]+3,box[3]+3))
    blue,green,red=frame[t:b,l:r].astype('int16').transpose(2,0,1)
    gold=((red>155)&(green>130)&(red-blue>20)).astype('uint8')
    hits=[]
    for x,y,w,h,area in cv2.connectedComponentsWithStats(cv2.dilate(gold,np.ones((3,3),'uint8')))[2][1:]:
        if (not (6<=w<=29 and 4<=h<=30 and 26<=area<=390)
                or x<=0 or y<=0 or x+w>=r-l or y+h>=b-t):
            continue
        dx,dy=int(x+w//2+l-960),int(y+h//2+t-998)
        # 以完整金色轮廓为准，按钮下方的空白越界不能否决可见箭头。
        if position.near(dx,dy,0,0) and 15<gold[y:y+h,x:x+w].sum()<235:
            bound=int(l+x+1),int(t+y+1),int(l+x+w-1),int(t+y+h-1)
            hits.append(Control('对白继续',center(bound),bound))
    return hits[0] if len(hits)==1 else None


def arrow_offset(frame):
    hit=arrow_control(frame)
    if hit:
        return hit.point[0]-960,hit.point[1]-998


def gear(frame,group,box):
    """把每个关联区域分配到它自己的当前锚点，原参考位置只用于选结构。"""
    x,y=center(box)
    if group=='收件':
        return '提示'
    if group=='强化':
        return '主框' if x<405 else '强化'
    if group=='房内':
        if y>800:
            return '生命' if x<1490 else '步态键'
        if 500<y<620 and 890<x<1320:
            return '交互' if x<1000 else '交互名'
        if x<370:
            if y<144:
                return '进度'
            if y<195:
                return '房号'
            if y<239:
                return '场内券'
            return '层级' if y<283 else '任务'
    if group=='键帽':
        if x<400:
            return '菜单键'
        if y<175:
            return '背包键'
        if y>1015:
            return '步态' if x<1815 else '步态键'
        return '冲刺键'
    if group=='暂停':
        if y>750:
            if x>1480:
                return '脱困'
            return '继续' if y<853 else '保留' if y<945 else '退出战斗'
        if x<480:
            return '暂停栏' if y<205 else '暂停房号' if y<248 else '暂停券' if y<306 else '暂停层'
    if group=='结算':
        if y<150 and 800<x<1110:
            return '提示' if y<80 else '结算房' if x>970 else '结算档'
        if y>940:
            return '退出' if x<960 else '再战'
    if group=='失败':
        if y<300:
            return '失败'
        if y>940:
            return '失败退出' if x<960 else '再战'
        return '失败'
    if group=='寻珍':
        if y<355:
            return '寻珍'
        if y>709:
            return '失败取消' if x<955 else '失败确认'
        return '结算问题'
    if group in ('催化剂','礼宾卡','纪念品','重塑'):
        if y<128:
            if group=='重塑' and 506<=x<=1210:
                return '重塑说明'
            return '主框' if x<506 else '查看' if 1210<x<1600 else '重塑券' if x>=1600 else '提示'
        if x>1500 and y>900:
            return '确认'
        if group=='重塑':
            if y<800 and box[2]-box[0]<457:
                return ('重塑列',min((753,1085,1168,1500),key=lambda u:abs(u-x)))
            return '主框'
        if 170<y<795 and box[2]-box[0]<400:
            columns=(497,960,1423) if group=='催化剂' else (515,964,1413)
            return ('卡',group,min(columns,key=lambda u:abs(u-x)))
    if group=='选角页':
        if y<114:
            return '列表栏'
        if y>790:
            return '入队' if x>1400 else '队伍'
        if x<650 and y<327:
            return '首行'
    if group=='预览':
        if y>910 and x>1400:
            return '入队'
        if x<650:
            return '列表栏'
    if group=='开店':
        if x<500 and y<116:
            return '列表'
        if y<116:
            return '钱包' if x>1610 else '查看商品'
        if x>1380 and y>780:
            if 866<=y<948:
                return '售罄' if offset(frame,'售罄') is not None else '票价'
            return '详情按钮'
    if group=='回执':
        return '提示'
    if group=='配装':
        if y<110:
            return '背包键'
        if x>1550 and 560<y<675:
            return '模式' if x<1760 else '手动'
        return '装配'
    if group=='对白' and y>966:
        return '连续对白'
    return None


def area(frame,group,box):
    key=gear(frame,group,box)
    if key is None:
        return (0,0)
    return offset(frame,key) or (0,0)


def read_boxes(frame,group,boxes,*,labels=False,names=(),pattern=None,minimum=local.PAGE_SCORE):
    """按各自锚点平移，返回控件内部坐标。每列原框独立对照，缺框保留索引，绝不串行。"""
    inputs=[]
    for i,box in enumerate(boxes):
        box=tuple(map(int,box))
        dx,dy=area(frame,group,box)
        physical=shifted(box,(dx,dy))
        if physical is None and labels:
            l,t,r,b=box
            physical=clip(frame,(l+dx,t+dy,r+dx,b+dy))
        if physical and physical[0]<physical[2] and physical[1]<physical[3]:
            inputs.append((i,physical,dx,dy))
    rectangles=[entry[1] for entry in inputs]
    if not labels:
        result=[('',0.)]*len(boxes)
        # 此时已剔除不可见框。把实际物理坐标交给补读器，核准后再放回原下标。
        values=local._words(frame,rectangles,names=names,pattern=pattern,minimum=minimum)
        if len(values)==len(inputs):
            for (i,_,_,_),value in zip(inputs,values):
                result[i]=value
        return result
    measured=local._read(frame,rectangles,sections_mode=True) if rectangles else vision.Page(())
    normalized=[]
    for t in measured.labels:
        shifts={(dx,dy) for _,(x,y,r,b),dx,dy in inputs if x<=t.x<r and y<=t.y<b}
        if len(shifts)!=1:
            # 重叠区域不得把同一实测目标变成两格。原字保留给风险识别。
            normalized.append(t)
            continue
        dx,dy=shifts.pop()
        bounds=None
        if t.bounds:
            x,y,r,b=t.bounds
            bounds=x-dx,y-dy,r-dx,b-dy
        normalized.append(replace(t,x=t.x-dx,y=t.y-dy,bounds=bounds))
    return vision.Page(tuple(normalized))


def dialogue_target(frame):
    """纯对白点击已实测的底部继续区。小箭头只协助判断页面，浮动或淡出不改变点击区。"""
    return Control('对白继续',(960,998),(945,981,976,1025))
