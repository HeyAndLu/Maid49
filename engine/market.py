"""红藤秘弈普通桌边服务。只使用本局秘密线索购买、换货，不访问行程奖励。"""
from collections import Counter
from dataclasses import dataclass,field
import re
import unicodedata
import time

import cv2
import numpy as np

import vision
from . import bonus_rules, build, catalog, gambit_rules, growth, vine_ui, shop_budget


# 保持既有导入名。每一屏最多两件，只有已复核余额差与货架变化才算下一屏。
CAP=shop_budget.CAP
PER_VISIT=shop_budget.PER_SHELF


class Mismatch(RuntimeError):
    """记录不是当前游戏中的同一手或同一家店，只能跳过后续购买。与失焦、急停、弹窗分开处理。"""


def same_store(frame,store):
    """按已核实的本局货架快照复读钱包、持有数、原商品或换货价，不能从按钮形状推定交易相同。"""
    shelf,item,price,pictures=store
    page=vision.scan(frame)
    if page.check_update().blocking_notice() or page.has("确认","取消","是否","行程不足","重新登录"):
        raise vision.ResourcePrompt("桌边服务出现其他操作或账号提示，未继续交易")
    try:
        page=vine_ui.shop_labels(page,frame)
    except vine_ui.Moving:
        return False
    if vine_ui.shop_transition(page):
        return False
    vine_ui.shop_content(page).safe()
    now=read(page,frame,slots=(item.slot,) if item else ())
    if not now or (now.money,now.count,now.capacity)!=(shelf.money,shelf.count,shelf.capacity):
        return False
    if any(d>18 for d in _differences(pictures,_pictures(frame))):
        return False
    return now.stock==(item,) if item else change_price(page,frame,now.money)==price


def _confirm_pair(ctx,read,reason):
    """在原前台按组重读，两帧须连续满足同一个只读条件。未核实则抛出 Mismatch，不重放输入。"""
    from . import table_fields
    epoch=ctx.focus_epoch
    def matches(frame):
        """仅原前台的同一店或同一手可以核实，临时漏字时整组作废。"""
        if ctx.focus_epoch!=epoch or ctx.frame_epoch!=epoch:
            raise Mismatch(reason)
        try:
            valid=read(frame)
        except (table_fields.ChangingTable,table_fields.ConflictingTable,vine_ui.Moving):
            valid=False
        return True if valid else None
    if not vision.steady_value(ctx,matches):
        raise Mismatch(reason)


@dataclass(frozen=True)
class Listing:
    """识别到的单个商品，包含只供图鉴查看的火漆、成长型知情者以及可参与构筑的商品。"""
    slot:int
    name:str
    price:int
    trait:str
    source:str

    def offer(self):
        """仅把已实现计分或牌型升级的商品交给策略，其余保留图鉴记录。"""
        if self.source=="词条待核":
            return None
        if self.name in build.KNOWERS or self.name in build.LAGER:
            return build.Offer(self.slot,self.name,self.price,self.trait)
        return None


@dataclass(frozen=True)
class Shelf:
    """记录同一帧上可用的秘密线索余额、知情者数和通过复核的货位。"""
    money:int
    count:int
    stock:tuple[build.Offer,...]
    # 复核交易只比较钱包、持有数、目标货位和实际价。其余展示文字与 OCR 来源不影响交易一致性。
    listings:tuple[Listing,...]=field(default=(),compare=False)
    # 读取桌边现有分母，阿芙六个槽位，不能套用红蔷薇的五位。
    capacity:int=build.SLOTS

    def summary(self):
        """只显示已核实的局内数值与商品名，供单帧只读检查和正常选购日志共用。"""
        goods="  ".join(f"{x.slot+1}·{x.trait}{x.name} {x.price}（{x.source}）" for x in self.listings)
        return (f"桌边服务 · 秘密线索 {self.money} 则 · 知情者 {self.count}/{self.capacity} · "
                +(goods or "没有核实到可辨认商品"))


def hand_money(page,frame):
    """只读牌桌左上角的本局线索。用于保存进度，不能调用商店或开通消费。"""
    labels=[t.text for t in page.labels if abs(t.x-400)<24 and abs(t.y-58)<18]
    pattern=r"0|[1-9][0-9]{0,2}"
    if labels:
        return int(labels[0]) if len(labels)==1 and re.fullmatch(pattern,labels[0]) else None
    if frame is None or frame.shape!=(1080,1920,3):
        return None
    # 第六回合实拍 18 则，原识别框常只得 0.53。四个框中至少两个过线，有不同数字则拒绝。
    rows,_=vision.reader().text_recognizer([frame[43:74,400-w:400+w] for w in (16,18,24,26)])
    # 牌桌左上的余额和商店一样可能只剩一位。三种宽度同字且无反例才作为补核依据。
    small=[t.strip() for t,q in rows if q>=.44]
    if len(small)>=3 and len(set(small))==1 and re.fullmatch("[0-9]",small[0]):
        return int(small[0])
    candidates=[(word.strip(),q) for word,q in rows if q>=.55 and re.fullmatch(pattern,word.strip())]
    if len(rows)==4 and len({word for word,_ in candidates})==1 and sum(q>=.65 for _,q in candidates)>=2:
        return int(candidates[0][0])
    return None


def hand_holder(page,count):
    """从牌桌原位核对知情者数量与分母，持有数超过五时只接受六槽。"""
    return page.only(tuple(f"知情者{count}/{n}" for n in build.CAPACITIES
                           if count<=n),(243,109,414,176))


def badges(frame,count):
    """将国服 1080p 牌桌从上到下的知情者徽记转为短的灰度差异指纹。只保存摘要，不保存图像。"""
    if (frame is None or frame.shape!=(1080,1920,3) or type(count) is not int
            or not 2<=count<=build.MAX_SLOTS):
        return ()
    result=[]
    # 实机四阶满槽的图案中心依次为 (339,188)、(339,252) 等，排除左侧票根与右侧计分飘字。
    for y in (188,252,315,379,443,507)[:count]:
        tile=cv2.cvtColor(frame[y-20:y+20,307:371],cv2.COLOR_BGR2GRAY)
        if tile.std()<12:
            return ()
        small=cv2.resize(tile,(17,8),interpolation=cv2.INTER_AREA)
        bits=np.packbits(small[:,1:]>small[:,:-1]).tobytes().hex()
        if not 20<=int(bits,16).bit_count()<=108:
            return ()
        result.append(bits)
    return tuple(result) if len(set(result))==count else ()


def same_badges(expected,actual):
    """按槽位逐一比对 128 位图案。最多允许八位受光照影响，缺图、重复或调换位置均拒绝。"""
    return bool(2<=len(expected)==len(actual)<=build.MAX_SLOTS and len(set(expected))==len(expected)
                and all((int(x,16)^int(y,16)).bit_count()<=8 for x,y in zip(expected,actual)))


@dataclass(frozen=True)
class HandRecord:
    """上次下手前的回合和分数、手牌顺序、局内余额及实际入账清单，无游戏账号和输入指令。"""
    turn:tuple
    cards:tuple
    money:int
    items:tuple
    # 老版没有图案，只能使用下方的精确同一手恢复，不开放计分中断恢复。
    badges:tuple=()
    # 只记录已经过关或已看到下一手后的累计值，不记录待核或可重放的输入。
    stacks:int=0
    # 饱和集与稳定结构分开计；换货支出只算一次，不能混入已购商品清单。
    saturated:int=0
    fees:int=0
    # 只对已核实的纯心牌组允许两份相同的牌码。旧档沿用普通限制。
    chapter:int=0
    bonus:tuple=bonus_rules.EMPTY

    def matches(self,frame):
        """在一张新牌桌图上核对身份及持有数。牌桌余额横坐标 400，和桌边服务的 364 不同。"""
        import vine
        page=vision.scan(frame)
        # 用户重新接手时有可能已经来到下一家店。四格价签不是手牌，也不应让普通出牌误停。
        # 和主循环一样仅排除原位货架文字，发现其他收费或确认项仍然中止。
        if vine_ui.shop_heading(page):
            _check_resources(page)
            page=vine_ui.shop_labels(page,frame)
            if not vine_ui.shop_transition(page):
                vine_ui.shop_content(page).safe()
            return False
        page=vine_ui.counters(page.safe(),frame)
        count=sum(o.is_knower for o in self.items)
        holder=hand_holder(page,count)
        if (not holder or not page.vine() or vine.status(page)!=self.turn
                or self.chapter in gambit_rules.DECKS and holder.text!=f"知情者{count}/{gambit_rules.DECKS[self.chapter].slots}"
                or any(t.text!=str(self.money) for t in page.labels if abs(t.x-400)<24 and abs(t.y-58)<18)):
            return False
        cards=vine.hand(frame,pure=True) if self.chapter==6 else vine.hand(frame)
        vine._hand_count(page,cards)
        return (tuple(vine.signature(cards)[0])==self.cards
                and (not self.badges or same_badges(self.badges,badges(frame,count)))
                and vine_ui.reread(frame,[(400,58,w,h,(str(self.money),)) for w,h in ((19,14),(21,12))]))


@dataclass(frozen=True)
class Carry:
    """上一屏已核实的两种累计次数、全局换货费和本店刷新次数。没有点击坐标或授权。"""
    stable:int=0
    saturated:int=0
    fees:int=0
    rolls:int=0
    # 额外成长只恢复已确认的次数与加成时点，不保存任何交易指令。
    bonus:tuple=bonus_rules.EMPTY

    def check(self,held):
        """输入原先持有的商品，核实成长来源与换货次数的最低费用，返回自身。"""
        bonus_rules.validate(self.bonus,{o.name for o in held},self.fees)
        growth.validate(self.stable,any(o.name==growth.STABLE for o in held))
        growth.validate(self.saturated,any(o.name==growth.FULL for o in held))
        # 本店的每次更换须包含首次 4 则及后续逐次增加的价差。不能恢复出虚假的余额。
        if (type(self.rolls) is not int or not 0<=self.rolls<=shop_budget.MAX_CHANGES
                or type(self.fees) is not int or (self.fees!=0 and not shop_budget.FIRST_PRICE<=self.fees<=CAP)
                or self.fees<self.rolls*shop_budget.FIRST_PRICE+self.rolls*(self.rolls-1)//2
                or self.fees+sum(o.price for o in held)>CAP):
            raise ValueError("货架更换费或次数不符")
        return self

    def record(self,original):
        """输入原三段商店记录，仅在有新增进度时附带扩展字段，记录写盘时另存明确的换货总额和次数。"""
        if self.saturated or self.fees or self.rolls or self.bonus!=bonus_rules.EMPTY:
            return original+(self,)
        return original+(self.stable,) if self.stable else original


@dataclass(frozen=True)
class Changing:
    """一笔已经发出的换货。只供焦点恢复后查询结果，不含任何重发指令。"""
    balance:int
    count:int
    fee:int
    pictures:tuple=field(compare=False,repr=False)


def money(page,frame):
    """交叉核对画面左上方两份余额数字，并拒绝和整页文本冲突的识别。"""
    if frame is None or frame.shape[:2]!=(1080,1920):
        return None
    # 国服桌边余额中心 (364,65)，横向保留足够识别三位数的区域，避开票据和邻近图标。
    # 第二包厢实拍“12”最窄框分数仅 0.619，另两种宽裁切均为 0.666。至少两个同值高分框。
    fields=[frame[51:79,345:383],frame[49:81,347:381],frame[47:83,342:386],frame[50:80,344:384]]
    # 七阶后几店余额可能超过两位。整屏已有三位数时扩大四个读框，避免把 119 裁成 19。
    if any(336<t.x<394 and 41<t.y<86 and re.fullmatch(r"[1-9][0-9]{2}",t.text) for t in page.labels):
        fields=[frame[65-h:65+h,364-w:364+w] for w,h in ((24,14),(25,16),(27,18),(26,15))]
    reads,_=vision.reader().text_recognizer(fields)
    # 单字分数受识别器末尾空位影响，实测上限约 0.50。仅接受至少三框同一数字且无相反读数。
    digits=[word.strip() for word,q in reads if q>=.44 and re.fullmatch("[0-9]",word.strip())]
    if (len(reads)==len(fields) and len(digits)>=3 and len(set(digits))==1
            and all(word.strip()==digits[0] for word,q in reads if q>=.44)
            and not any(t.text!=digits[0] for t in page.labels if 336<t.x<394 and 41<t.y<86)):
        return int(digits[0])
    if len(reads)!=len(fields) or sum(q>=.65 for _,q in reads)<2:
        return None
    value=next(t.strip() for t,q in reads if q>=.65)
    if (not re.fullmatch(r"0|[1-9][0-9]{0,2}",value) or any(t.strip()!=value for t,q in reads if q>=.55)
            or any(t.text!=value for t in page.labels if 336<t.x<394 and 41<t.y<86)):
        return None
    return int(value)


def _offset(slot):
    """按实测两列间距 540、两行间距 222，从左上角返回对应货架位移。"""
    if type(slot) is not int or not 0<=slot<=3:
        raise ValueError("桌边服务只有四个货位")
    return (slot%2)*540,(slot//2)*222


def _ticket(frame,dx,y):
    """独立验证该货位付款图标与左上红色秘密线索票据形状相同，排除灰色和无纹理图案。"""
    def red(tile):
        """从局部图像提取红色相对蓝色的亮度，消除纯白价格文字。"""
        return cv2.subtract(tile[:,:,2],tile[:,:,0])
    # 教学实拍相关度约 0.94，102 个高亮像素及 0.86 相关度沿用已通过样例验收的约束。
    wallet=red(frame[49:81,302:335])
    tile=red(frame[y-10:y+10,805+dx:826+dx])
    if min(wallet.std(),tile.std())<12 or np.count_nonzero(tile>27)<102:
        return False
    return cv2.matchTemplate(cv2.resize(wallet,(26,34)),cv2.resize(tile,(26,34)),cv2.TM_CCOEFF_NORMED)[0,0]>=.86


def price(page,frame,slot,*,balance=None):
    """同时验证币种、购买文字、价格和余额。整店检查可传入同一帧复读过的余额，单格独立读取。"""
    dx,dy=_offset(slot)
    x,y=892+dx,477+dy
    if balance is None:
        balance=money(page,frame)
    if balance is None or not _ticket(frame,dx,y):
        return None
    if not vine_ui.reread(frame,[(x,y,27,15,("购买",)),(x,y,25,15,("购买",))]):
        return None
    # 同教学页一样，把单个价格和余额原像素先后拼接读取，只有两次拆出来的数完全一样才能比较。
    wallet=frame[51:79,349:379] if balance<100 else frame[51:79,339:389]
    # 第七店 10 则价格若只取 14 像素，会把 0 裁掉并高分误报 1。两个 28 像素宽框都覆盖两位数。
    tiles=[frame[y-14:y+14,x0+dx:x0+28+dx] for x0 in (822,821)]
    reads,_=vision.reader().text_recognizer([np.hstack(pair) for tile in tiles
                                             for pair in ((tile,wallet),(wallet,tile))])
    # 阿芙首店的线索恰好是 11，两份单价 3 的拼读值为 311、11 3，分数 0.63 到 0.71。
    # 统一全角数字、空格后两种顺序和两种裁切均须准确相符；保留同格价签与按钮检查。
    if len(reads)!=4 or min(q for _,q in reads)<.55 or max(q for _,q in reads)<.62:
        return None
    normalized=[unicodedata.normalize("NFKC","".join(raw.split())) for raw,_ in reads]
    return next((n for n in range(1,build.MAX_PRICE+1)
                 if normalized==[f"{n}{balance}",f"{balance}{n}"]*2),None)


def change_price(page,frame,balance,*,receipt=False,issues=None):
    """读普通桌边更换价。校验左下角票据、文字、完整数字及实读余额，无法交叉核对返回空。"""
    def miss(reason):
        """记录未读清的区域供本局重读，故障报告只写固定短语，不写画面原文。"""
        if issues is not None:
            issues.append(reason)
        return None

    _check_resources(page)
    if (frame is None or frame.shape[:2]!=(1080,1920) or type(balance) is not int or not 0<=balance<=999
            or not page.only(("桌边服务",),(435,206,590,287))
            or not any(t.text=="下一回合" and 1130<t.x<1273 and 928<t.y<996 and t.confidence>.54 for t in page.labels)
            # 店内下一回合始终存在，整图常漏掉左下的更换文字。只排除额外的同名选项，按钮单读。
            or any("更换" in t.text and not (t.text=="更换" and 715<t.x<784 and 943<t.y<992) for t in page.labels)
            or page.has("教学","免费","现在让我们","点击","出售","更换确认")):
        return miss("商店标题或按钮")
    # 1080p 第十一店实图：票据中心 (599,967)，与钱包票据归一化相关度 0.877。
    # 红蓝差滤去价签白字；拒绝灰态、空白以及其他货币，绝不靠坐标点击。
    def red(tile):
        """输入 BGR 票据小图，返回红色相对蓝色的饱和差。"""
        return cv2.subtract(tile[:,:,2],tile[:,:,0])
    badge=red(frame[953:981,585:613])
    original=red(frame[49:81,302:335])
    if (min(badge.std(),original.std())<12 or np.count_nonzero(badge>27)<230
            or cv2.matchTemplate(cv2.resize(original,(26,34)),cv2.resize(badge,(26,34)),
                                 cv2.TM_CCOEFF_NORMED)[0,0]<.84):
        return miss("更换票据图案")
    # 第十一店实机两个窄框读数为 0.653 和 0.666，扫光会导致其中一笔低分。
    # 已有原位同名时只取一次补读，否则要求局部两次一致，费用仍从完整价签识别。
    keys,_=vision.reader().text_recognizer([frame[951:984,720:777],frame[950:985,717:783]])
    good=sum(t.strip()=="更换" and q>=.60 for t,q in keys)
    if good<1 or good<2 and not page.only(("更换",),(715,943,784,992)):
        return miss("更换按钮文字")
    # 单独的 4 只读到 0.50。用两组完整价签与钱包正反拼读，允许拼接缝恰好出现一点，
    # 不删除数字中的标点，不按程序里的预期价格猜测。两个框均覆盖整段数字和右分割线。
    wallet=frame[51:79,349:379] if balance<100 else frame[51:79,339:389]
    tags=[frame[954:982,612:638],frame[953:981,613:637]]
    readings,_=vision.reader().text_recognizer([np.hstack(pair) for tag in tags
                                                for pair in ((tag,wallet),(wallet,tag))])
    # 扫光可能盖住一处边缘。每个方向只要有一次清晰的“余额与费用”组合，且其余清晰读数不冲突即可。
    if len(readings)!=4 or max(q for _,q in readings)<.62:
        return miss("更换数字清晰度")
    useful=[(i,unicodedata.normalize("NFKC",word).replace(" ","")) for i,(word,q) in enumerate(readings) if q>=.55]
    if {i%2 for i,_ in useful}!={0,1}:
        return miss("更换数字拼读方向")
    valid=[]
    # 最后一笔已生效时下一张价签可能达到 14，或余额已低于新价。只读回执可核价，实际换货仍受预算约束。
    for cost in range(shop_budget.FIRST_PRICE,shop_budget.FIRST_PRICE+shop_budget.MAX_CHANGES+int(receipt)):
        pairs=((cost,balance),(balance,cost))*2
        if all(word in (f"{a}{b}",f"{a}.{b}") for i,word in useful for a,b in (pairs[i],)):
            valid.append(cost)
    if len(valid)!=1 or not receipt and valid[0]>balance:
        return miss("更换金额读数不一致")
    if any(t.text!=str(valid[0]) for t in page.labels if 610<=t.x<=641 and abs(t.y-967)<16):
        return miss("更换金额与独立数字不一致")
    return valid[0]


def _pictures(frame):
    """从实测四个商品图案的内侧取小图，排除按钮、价格和说明。只在本次交易的内存中保留。"""
    return tuple(cv2.resize(frame[302+dy:459+dy,464+dx:572+dx],(23,32),interpolation=cv2.INTER_AREA)
                 for dx,dy in map(_offset,range(4)))


def _differences(first,second):
    """对同位置的四张小图计算通道平均绝对差，返回四个变化幅度。"""
    return tuple(float(cv2.absdiff(a,b).mean()) for a,b in zip(first,second))


def exact_name(frame,label,dx,dy):
    """按整页识别出的名字和位置再做一次独立小框核对，剔除邻居道具和持有栏同名。"""
    # 根据标题中文字数量预留每字约 20 像素。上、下行分别在 y=310 和 532 附近。
    half=10*len(label.text)+6
    return (abs(label.x-646-dx)<=54 and abs(label.y-310-dy)<=21
            and vine_ui.reread(frame,[(label.x,label.y,half,15,(label.text,)),
                                       (label.x,label.y,half+3,17,(label.text,))]))


def _trait(page,dx,dy):
    """识别知情者下方的情绪条。没有词条记为空，多个词条或读不明的前缀返回空值视为不可买。"""
    tags=[]
    for text in page.labels:
        # 一到三行商品说明后，词条中心分别为 374、394、414，排除按钮及上一行标题。
        if not (599<=text.x-dx<=945 and min(abs(text.y-dy-base) for base in (374,394,414))<=9):
            continue
        value=text.text.replace("：",":").strip()
        # 中文识别会把“狡猾”的猾认作猬，只对实机完整的“可信度+10”效果进行纠正。
        if value=="狡猬:可信度+10":
            value="狡猾:可信度+10"
        # 火漆印章的括号注释也有冒号，不属于知情者情绪。
        if value.startswith(("(","（")):
            continue
        if ":" not in value and value not in build.TRAITS and not value.startswith(("愉悦","狡猾","恐惧")):
            continue
        prefix=value.split(":")[0]
        if not prefix or prefix not in build.TRAITS or text.confidence<.65:
            return None
        tags.append(prefix)
    return "" if not tags else tags[0] if len(tags)==1 else None


def local_title(frame,dx,dy):
    """整页漏检或出现低分短标题时，用实机左对齐的原位置补读，至少两框同名才返回候选。"""
    if frame is None or frame.shape[:2]!=(1080,1920):
        return None
    # 两字印章在整页最容易丢失。短框和长框分别覆盖 2 至 6 字，不包含右侧的等级。
    measures=((599,57,19),(599,65,21),(602,65,15),(604,83,17),(602,95,15),(604,117,15))
    tiles=[frame[310+dy-h:310+dy+h,x+dx:x+dx+w] for x,w,h in measures]
    if max(tile.std() for tile in tiles)<10:
        return None
    results,_=vision.reader().text_recognizer(tiles)
    words=[(t.strip(),float(q)) for t,q in results if q>=.5 and re.fullmatch(r"[一-鿿]{2,6}",t.strip())]
    counts=Counter(t for t,_ in words)
    options=sorted(((bool(catalog.lookup(t)),count,t) for t,count in counts.items() if count>=2),reverse=True)
    if not options or len(options)>1 and options[0][:2]==options[1][:2]:
        return None
    word=options[0][2]
    # 低分读数只供字形匹配，还要核对图鉴的同格效果、局内币种和标价。
    return vision.Label(word,606+10*len(word)+dx,310+dy,max(q for t,q in words if t==word))


def _item(page,frame,i,balance):
    """用这帧已确认的余额读一格的名称、效果、稀有度、情绪和实际价，模糊时只舍弃该格。"""
    dx,dy=_offset(i)
    # 标题在左上，稀有度在右上。独立读出说明行，排除同店其他商品和持有栏的同名文字。
    titles=[t for t in page.labels if 588<=t.x-dx<=719 and 285<=t.y-dy<=330
            and t.confidence>=.48 and 2<=len(t.text)<=7]
    if len(titles)>1 or any(t.text=="暂无道具" and abs(t.x-695-dx)<40 and abs(t.y-454-dy)<28 for t in page.labels):
        return None
    body=" ".join(t.text for t in page.labels if 595<=t.x-dx<=961 and 331<=t.y-dy<=386 and t.confidence>=.55)
    if not titles and not body:
        return None
    label=titles[0] if titles else local_title(frame,dx,dy)
    if label is None:
        return None
    entry=catalog.lookup(label.text)
    buttons=[t for t in page.labels if abs(t.x-873-dx)<=75 and abs(t.y-477-dy)<=25
             and re.fullmatch(r"(?:[0-9]{1,3}[一|I/]?)?购买",t.text)]
    # 现场连续三家店整页漏读左下按钮，原位的两种独立裁切均读到“购买”。
    # 允许由 price 的购买文字、票据和多框读价补证，不能接受同格多按钮或其他操作。
    if len(buttons)>1 or any(t.text in ("出售","锁定","已售罄","确定","使用","暂无道具")
                              and abs(t.x-873-dx)<=79 and abs(t.y-477-dy)<=25 for t in page.labels):
        return None
    tag=_trait(page,dx,dy)
    if tag is None:
        return None
    value=price(page,frame,i,balance=balance)
    if value is None:
        return None
    # 只有目标单价、币种和余额可复核时才考虑近似文字。数字与图鉴冲突一律跳过该格。
    grade=page.only(catalog.GRADES,(788+dx,282+dy,932+dx,332+dy))
    exact=bool(entry and label.confidence>=.65 and exact_name(frame,label,dx,dy))
    # 直接同名时省去额外图像处理。漏字或小框失败时，同格图案和说明参与候选消歧。
    icon=None if exact else catalog.picture(frame,i)
    actual=catalog.match(label.text,body,value,tag,picture=icon,rarity=grade.text if grade else None,verified=exact)
    if (not actual and exact and not tag and grade and entry.rarity==grade.text
            and value-entry.base in (2,3,5) and sum(word in body for word in entry.terms)>=2):
        # 截图底部遮挡了情绪行时，名称和价签仍可展示，但不得仅由差价反推能力或加入购物候选。
        return Listing(i,entry.name,value,"","词条待核")
    if not actual:
        return None
    source="名称" if exact else "图案" if icon else "效果"
    return Listing(i,actual.name,value,tag,source if titles else "补读·"+source)


def _check_resources(page):
    """对真实弹窗和局外资源始终停机，即使刚发出了购买指令也不能跳过。"""
    if page.has("确认","是否","取消","使用道具","网络异常","补充","支付","行程","精力","体力",
                "铁币","消耗","兑换","古董币","充值","背包","登录","领取奖励","确定","退出","放弃"):
        raise RuntimeError("桌边服务出现账户资源、确认项或异常，已停止选购")


def _receipt_scrap(t):
    """仅标记回执动画里需要丢弃的价签碎片，绝不把它作为收货、付款或导航的凭据。"""
    if re.fullmatch(r"[0-9一|I/丨.· ]{0,5}购买(?:成功)?|已购买",t.text):
        return True
    # 第十一店的正常价签和异常碎片同时存在。只对两列两行原价签区允许数字夹杂票据符号，
    # 名称前后另有汉字、英文字母、费用提示或浮窗位于货架之外，都继续交给全页保护。
    return (min(abs(t.x-873),abs(t.x-1416))<=75 and min(abs(t.y-478),abs(t.y-700))<=25
            and bool(re.fullmatch(r"[0-9]{1,3}[^\w\s]{1,2}购买",t.text)))


def _empty_slot(page,frame,slot):
    """核对同一个已清空的格子。只缺商品文字不能证明购买成功，正向读到暂无道具才能结清。"""
    dx,dy=_offset(slot)
    if any(("购买" in t.text and abs(t.x-873-dx)<=75 and abs(t.y-477-dy)<=25)
           or (588<=t.x-dx<=719 and 285<=t.y-dy<=330 and len(t.text)>=2)
           for t in page.labels):
        return False
    return bool(page.only(("暂无道具",),(650+dx,427+dy,747+dx,476+dy))
                or vine_ui.reread(frame,[(695+dx,453+dy,48,14,("暂无道具",))]))


def _inventory(page,frame,shelf):
    """记录换货前能读清的槽位，陌生物品只标作占位，从不据此买入。"""
    if not shelf:
        return None
    entries={item.slot:item for item in shelf.listings}
    layout=[]
    for slot in range(4):
        item=entries.get(slot)
        if item:
            layout.append((item.name,item.trait,item.price))
        elif _empty_slot(page,frame,slot):
            layout.append(None)
        else:
            layout.append("未识别")
    # 两件已知便能证明货架已展开，仍需检查真实钱包、刷新按钮和前后货架变化。
    return tuple(layout) if layout.count("未识别")<=2 else None


def receipt_frame(ctx,page,frame):
    """仅在已经发出一笔局内交易后读取回执。动画碎片只允许等待，不能作为可点击界面返回。"""
    _check_resources(page)
    try:
        # 到账只看已知商店的余额、持有数和原格。右侧印章与这笔知情者或汽水无关。
        return read(page,frame,slots=(),receipt=True)
    except vision.ResourcePrompt:
        # 实测第 2 店在第二件拉格成交时，价签短暂叠在原空位上，甚至连读成别的字。
        # 此处只等回执，绝不根据残帧购买、走下一回合或验收；真实账号、更新以及
        # 局外费用仍由资源检查和下面的剩余标签识别。七秒后仍不清楚则封存本局选购。
        page.check_update()
        if page.dialog() or page.has("使用道具","验证码","抽取","删除确认","确认购买","购买铁币"):
            raise
        scraps=[t for t in page.labels if _receipt_scrap(t) or
                ("购买" in t.text and len(t.text)<=9 and min(abs(t.x-873),abs(t.x-1416))<=95
                 and min(abs(t.y-478),abs(t.y-700))<=42)]
        remaining=vision.Page(tuple(t for t in page.labels if t not in scraps))
        try:
            remaining.safe()
        except vision.ResourcePrompt:
            # 整页标签中短暂出现“购买成功”浮字时只记录位置，跳过本帧，禁止将它当成扣款证据。
            if not (vine_ui.shop_heading(page) and page.has("下一回合") and remaining.has("购买")
                    and not remaining.has("登录","不足","支付","充值","购买确认","使用","是否")):
                raise
            scraps.extend(t for t in remaining.labels if "购买" in t.text)
        if not scraps:
            raise
        ctx.log("等待交易动画结束 · 价签位置 "+" ".join(f"({t.x},{t.y})" for t in scraps[:5]))
        return None


def read(page,frame,*,slots=range(4),receipt=False):
    """读取已确认的普通桌边服务。教程与过渡帧不选购，遇到账户货币和确认提示立即停止。"""
    _check_resources(page)
    if page.has("点击","进入下一回合","现在让我们","收买","教学","引导"):
        return None
    # 购买后“下一回合”会扫光变淡。复用入口的小框补读，仍不清晰就等下一帧，期间没有输入。
    try:
        page=vine_ui.shop_labels(page,frame)
    except vine_ui.Moving:
        return None
    if vine_ui.shop_transition(page):
        return None
    clean=vine_ui.shop_content(page).safe()
    if (not clean.only(("桌边服务",),(435,206,590,287))
            or not clean.only(("下一回合",),(1130,928,1273,996))
            or not receipt and not clean.only(("火漆印章0/2","火漆印章1/2","火漆印章2/2"),(1510,398,1720,474))):
        return None
    counts=tuple(f"知情者{n}/{total}" for total in build.CAPACITIES for n in range(total+1))
    holder=clean.only(counts,(243,196,414,269))
    balance=money(clean,frame)
    if not holder or balance is None:
        return None
    # 每帧只对同一个钱包做一组四框核对。每格仍双向拼读价签，购买之前还要换一帧重新核对。
    listings=tuple(item for i in slots if (item:=_item(page,frame,i,balance)))
    offers=tuple(offer for item in listings if (offer:=item.offer()))
    return Shelf(balance,int(holder.text[3]),offers,listings,int(holder.text[-1]))


class Visit:
    """一局共用一次额度。买入和更换只在查清上一笔后再决定，失焦或中断不重发。"""

    def __init__(self,enabled=False):
        """只接受用户显式启用的布尔值。重新打开界面不重置本局预算或已发出的请求。"""
        if type(enabled) is not bool:
            raise ValueError("普通局选购开关必须为布尔值")
        self.enabled=enabled
        # 普通构筑开关表示玩家的意愿。仅凭这个开关无法判断接手前已花多少，须由本局入口另行放开。
        self.blocked=True
        self.spent=0
        self.fees=0
        self.rolls=0
        self.picks=0
        self.bought=[]
        self.shown=False
        # 当前已送出的临时线索购买，只保存核价时的货架与商品，绝不保存或重放鼠标动作。
        self.pending=None
        # 仅保留一次已按下的货品与原余额用于下一回合读回，不存点击位置和操作权限。
        self.delivery=None
        # 换货失败时单列原始差额，补核只限紧接着的一轮，不在新店重放旧动作。
        self.delayed_change=None
        # 只记未按下时原货架的核价证据，不持有鼠标落点。恢复购买需另取两帧，不能直接用旧页。
        self.recheck_store=None

    def leave(self):
        """已离开商店进入下一回合，下一次进店才能重新使用每店限额。"""
        self.picks=0
        self.rolls=0
        self.shown=False
        self.recheck_store=None

    def restore(self,ctx,state,record,*,chapter=0):
        """中断接手时核对原余额、本店商品和此前已核对的清单，复核两帧余额、持有数及空位。"""
        if isinstance(record,HandRecord):
            if (not self.enabled or self.spent or self.picks or state["knowers"] or state["levels"]
                    or type(record.money) is not int or not 0<=record.money<=999
                    or not isinstance(record.items,tuple) or len(record.items)>CAP
                    or any(not isinstance(o,build.Offer) or catalog.lookup(o.name).cost(o.trait)!=o.price
                           for o in record.items) or sum(o.price for o in record.items)>CAP):
                raise ValueError("手牌记录的道具或开销无法复核")
            Carry(record.stacks,record.saturated,record.fees,bonus=record.bonus).check(record.items)
            # 比对两帧完全一致的牌面。先在副本中恢复，避免异常导致只有部分记录生效。
            _confirm_pair(ctx,record.matches,"此手的牌面、回合或持有数与记录不符，未恢复构筑")
            rebuilt={"knowers":[],"levels":{},"capacity":build.MAX_SLOTS}
            for item in record.items:
                build.apply(rebuilt,item)
            growth.restore(rebuilt,record.stacks)
            growth.restore(rebuilt,record.saturated,growth.FULL)
            bonus_rules.restore(rebuilt,record.bonus)
            state.update(rebuilt)
            self.bought=list(record.items)
            self.fees=record.fees
            self.spent=self.fees+sum(o.price for o in record.items)
            ctx.log(f"已核对当前手牌和 {len(self.bought)} 件局内商品 · 已用 {self.spent}/{CAP} 则")
            return
        balance,items,*prior=record
        earlier=prior[0] if prior else ()
        extra=prior[1] if len(prior)==2 else 0
        carry=extra if isinstance(extra,Carry) else Carry(extra)
        if (not self.enabled or type(balance) is not int or not 0<balance<=999
                or len(prior)>2 or not isinstance(earlier,tuple) or not isinstance(items,tuple)
                or not (1<=len(items)<=PER_VISIT or not items and carry.rolls)
                or any(not isinstance(o,build.Offer) for o in earlier+items)
                or len({o.slot for o in items})!=len(items) or self.picks or self.spent
                or state["knowers"] or state["levels"]):
            raise ValueError("接手记录不是本局完整的商品列表")
        # 本店刚买的知情者不可能在过关前生效。先核对有旧持有记录，再读取本店。
        carry.check(earlier)
        cost=sum(o.price for o in items)
        total=cost+sum(o.price for o in earlier)+carry.fees
        if not 0<=cost<=balance or total>CAP:
            raise ValueError("本次支出与原余额或本局额度不符")
        expected=sum(o.is_knower for o in earlier+items)
        # 已确认角色用实际牌组槽数，未识别角色只接受连续相同的分母，不猜五格。
        role=gambit_rules.DECKS.get(chapter)
        previous_capacity=None
        def same_store(frame):
            """逐帧从同一货架核实余额、持有数、更换标价与已清空的原货位，不借前一帧补数字。"""
            nonlocal previous_capacity
            page=vision.scan(frame)
            current=read(page,frame)
            if not current or (current.money,current.count)!=(balance-cost,expected):
                return False
            if role is not None and current.capacity!=role.slots:
                return False
            prior,previous_capacity=previous_capacity,current.capacity
            if prior is not None and prior!=current.capacity:
                return False
            # 新货架尚未买入时没有空位可验证，改用增加后的价格佐证这是同一屏。
            if not items and change_price(page,frame,current.money,receipt=True)!=shop_budget.FIRST_PRICE+carry.rolls:
                return False
            for item in items:
                if any(o.slot==item.slot for o in current.stock) or not _empty_slot(page,frame,item.slot):
                    return False
            return True
        _confirm_pair(ctx,same_store,"余额、持有数、换货标价或原货位未连续核实，未恢复购买")
        rebuilt={"knowers":[],"levels":{},"capacity":previous_capacity}
        for item in earlier+items:
            build.apply(rebuilt,item)
        growth.restore(rebuilt,carry.stable)
        growth.restore(rebuilt,carry.saturated,growth.FULL)
        bonus_rules.restore(rebuilt,carry.bonus)
        state.update(rebuilt)
        self.spent,self.picks=total,len(items)
        self.fees,self.rolls=carry.fees,carry.rolls
        self.bought=list(earlier+items)
        ctx.log("复核余额及货位，已恢复 "+ "、".join(o.name for o in earlier+items)+f" · 已用 {total}/{CAP} 则")

    def recover_scoring(self,ctx,state,record,page,frame,turn):
        """在计分过渡后核实相邻手牌和同一组图案，仅还原估分，绝不解除商店封锁或承接奖励授权。"""
        import vine
        if (not self.blocked or not self.enabled or not isinstance(record,HandRecord)
                or not record.badges or state["knowers"] or state["levels"]):
            return False
        number,points,target,plays,drops=turn
        previous,score,goal,left,swaps=record.turn
        current,total=map(int,number.split("/"))
        last,size=map(int,previous.split("/"))
        # 仅接受同回合已经推进，或相邻回合第一手。同一进程后来打开的其他包厢不能复用。
        advanced=(current==last and target==goal and points>=score and plays<=left and drops<=swaps
                  and (plays<left or drops<swaps))
        adjacent=current==last+1 and points==0
        if total!=size or not (advanced or adjacent):
            return False
        count=sum(o.is_knower for o in record.items)
        def same_score(image):
            """只接受与原回合关系相符、持有数和图案均一致的牌桌。历史记录本身没有选购效力。"""
            current=vine_ui.counters(vision.scan(image).safe(),image)
            return bool(current.vine() and hand_holder(current,count) and vine.status(current)==turn
                        and same_badges(record.badges,badges(image,count)))
        _confirm_pair(ctx,same_score,"计分后的回合和知情者未能连续核实，未恢复历史加成")
        rebuilt={"knowers":[],"levels":{},"capacity":build.MAX_SLOTS}
        for item in record.items:
            build.apply(rebuilt,item)
        # 中断前最后一手没有存下计分证据时只承认更早的累计值，绝不根据过场猜测。
        growth.restore(rebuilt,record.stacks)
        growth.restore(rebuilt,record.saturated,growth.FULL)
        bonus_rules.validate(record.bonus,{o.name for o in record.items},record.fees)
        bonus_rules.restore(rebuilt,record.bonus)
        state.update(rebuilt)
        ctx.log(f"计分后核对 {count} 枚知情者图案，已恢复本局估分，后续商店仍跳过")
        return True

    def save_hand(self,ctx,page,turn,cards,frame=None,*,stacks=0,saturated=0,prior_slots=0,bonus=bonus_rules.EMPTY):
        """记录已确认的手牌和成长层数。prior_slots 为未识别的旧局占位数，有占位时不写档。"""
        book=vars(ctx).get("vine_book")
        # 原局接手时未识别的槽位没有可复建的名称。只在当前局使用占位，避免写出不完整的存档。
        if book is None or self.blocked or not self.enabled or prior_slots:
            return
        balance=hand_money(page,frame)
        if balance is None:
            return
        signs=badges(frame,sum(o.is_knower for o in self.bought))
        record=HandRecord(tuple(turn),tuple(c["card"] for c in cards),balance,tuple(self.bought),
                          signs,stacks,saturated,self.fees,getattr(ctx,"vine_chapter_id",0),bonus)
        book.remember(record)

    def purchase(self,ctx,page,frame,state):
        """用当前货架做决定。只有没发出输入、读数不稳定时才补读，返回是否已实际点击。"""
        if self.recheck_store:
            if not self._resume_store(ctx):
                return False
            # 切回核价只恢复原额度。重新获取页面后重新选择，不直接执行上一次的决定。
            frame=None
        # 只有没有提交时才重读原店。已发交易进入原回执流程，不能借机换店或重新付费。
        self.read_issue="钱包或持有数量"
        for attempt in range(vision.MAX_RETRIES+1):
            if attempt or frame is None:
                if attempt:
                    vision.wait_retry(ctx,attempt)
                if self.recheck_store and not self._resume_store(ctx):
                    return False
                frame=next(vision.samples(ctx,attempts=1))
                if frame is None:
                    continue
                page=vision.scan(frame)
            try:
                result=self._purchase_once(ctx,page,frame,state,recheck=attempt<vision.MAX_RETRIES)
            except vine_ui.Moving:
                if self.pending is not None or self.blocked:
                    raise
                continue
            if result is not None:
                return result
        ctx.log(f"本店价签或持有栏未读清，跳过本店选购 · {self.read_issue}")
        return False

    def _purchase_once(self,ctx,page,frame,state,*,recheck=False):
        """在一帧中选出目标并核价。返回真表示已发出，假表示无需买，空值仅表示尚未操作且可以重读。"""
        if (not self.enabled or self.blocked or self.pending is not None or self.spent>=CAP
                or self.picks>=PER_VISIT and not shop_budget.limits(state)):
            return False
        ctx.check()
        # 阿芙第三档第七店实测，过场时按钮已显示但中心仍在 979，稳定后落到 968。
        # 只重看尚在滑动的货架，跳过此帧的四格识别；正常货架照常立刻选购。
        if any(t.text=="下一回合" and abs(t.x-1206)<25 and abs(t.y-968)>5 for t in page.labels):
            self.read_issue="商店仍在滑入"
            return None
        self.read_issue="钱包、页面或持有数量"
        before=read(page,frame)
        if not before:
            return None
        if recheck and not before.listings and not self.picks:
            # 首次进入或刚换货本应有四件。整排漏读先用下一帧补看，已买过的空格不触发等待。
            self.read_issue="新货架尚未显示"
            return None
        # 大厅接手只有恢复整局支出后才会到此。不能只根据可见槽位重建一份空预算。
        if state.get("from_lobby"):
            return False
        role=gambit_rules.DECKS.get(state.get("chapter"))
        if role is not None and before.capacity!=role.slots:
            self.read_issue="实读知情者槽位和原角色不符"
            return None
        state["capacity"]=before.capacity
        if before.count!=build.occupied(state):
            self.read_issue="已持有数量与本局记录不同"
            return None
        # 每次真实成交后重估下轮需求。仅在本局状态内使用，不读取局外行程或奖励。
        state["outlook"]=build.outlook(state)
        if not self.shown:
            # 只输出图鉴中的标准名、已核实的局内线索价及证据来源，不输出未知文本或私密界面信息。
            ctx.log(before.summary())
            estimated,target=state["outlook"]
            if target:
                action="先补分" if build.under_pressure(state) else "择优升级"
                ctx.log(f"下轮目标 {target} · 起手分按出牌次数折算约 {estimated} · {action}")
            self.shown=True
        # 同一屏先选配合现有知识和牌型的物品，没有合适商品才考虑更换。
        selected=shop_budget.choose(state,before.stock,before.money,self.spent,self.picks,self.rolls)
        if not selected:
            return self._change(ctx,page,frame,state,before)
        item=selected.offer
        self.read_issue=f"第{item.slot+1}格复读变化"
        ctx.log(f"选购候选 {item.name} · {selected.reason} · 参考增幅 {selected.gain:.1%}")
        dx,dy=_offset(item.slot)
        button=vision.Label("购买",892+dx,477+dy)
        ctx.check()
        verified=next(vision.samples(ctx,attempts=1))
        if verified is None:
            return None
        # 第二帧只复核选中的货位与总额。其他格亮边扫过或漏字不应否定已看准的目标。
        double=read(vision.scan(verified),verified,slots=(item.slot,))
        if double!=Shelf(before.money,before.count,(item,),capacity=before.capacity):
            return None
        # 重读可能耗时，点击前重新核实同一商品名称、币种、余额以及按钮周围没有发生变化。
        try:
            fresh=vision.unchanged(ctx,verified,button)
        except vision.FrameChanged:
            # 按钮扫光或跳页发生在任何购买指令之前。回到主循环核实导航，不中止牌局或发送补点。
            return None
        if not _same_regions(verified,fresh,dx,dy):
            return None
        ctx.check()
        book=None if state.get("prior_slots") else vars(ctx).get("vine_book")
        prior=book.last if book is not None else None
        if book is not None:
            # 先登记这笔请求再点。下次接手只有看到新余额、持有数、原位清空才承认它，绝不补点。
            split=len(self.bought)-self.picks
            bought_here=tuple(self.bought[split:])
            original_money=before.money+sum(o.price for o in bought_here)
            record=(original_money,bought_here+(item,),tuple(self.bought[:split]))
            if not book.remember(self._carry(state).record(record)):
                self.blocked=True
                return False
        if not self._issue(ctx,button,book,prior,(before,item,None,_pictures(verified))):
            return None if self.recheck_store else False
        self.picks+=1
        self.spent+=item.price
        ctx.log(f"本局秘密线索  ·  {item.name}  ·  {item.price} 则，等待核对")
        self.pending=(before,item)
        self.verify_pending(ctx,state)
        return True

    def _resume_store(self,ctx):
        """按前失焦时只读复核原线索、持有栏、实价和原货位。未核清仍可出牌，禁止继续买。"""
        def unchanged(frame):
            """核对同帧钱包、知情者、商品或换货价。图案变化阈值沿用换货回执的 18 级通道差。"""
            return same_store(frame,self.recheck_store)
        try:
            _confirm_pair(ctx,unchanged,"切回后无法核实原店，保留原预算，只继续出牌")
        except Mismatch as exc:
            self.recheck_store=None
            ctx.log(str(exc))
            return False
        self.recheck_store=None
        self.blocked=False
        return True

    def _issue(self,ctx,button,book,prior,store):
        """提交一次已复查的商店按钮。返回真才记作已发送，未明仍保留锁，未按下须撤回同一笔预登记。"""
        import desktop
        from devtools import screen_guard
        before=ctx.delivered
        self.blocked=True
        ctx._vine_store=(ctx._frame,button,store,ctx.focus_epoch,before)
        try:
            ctx.check()
            ctx.click(button.x,button.y)
            return True
        except screen_guard.NavChanged:
            if ctx.delivered!=before:
                raise
            if book is None or book.unsent(prior):
                self.recheck_store=store
            return False
        except desktop.FocusChange:
            # 控制器已松开托管键。已发时只核账，未发时先撤回本次预登记，下次仍要重读货架并重新选购。
            if ctx.delivered==before:
                if book is None or book.unsent(prior):
                    self.recheck_store=store
                else:
                    ctx.log("原店预登记未能撤回，本局只继续出牌")
            raise
        finally:
            ctx._vine_store=None

    def _carry(self,state):
        """从本局已确认状态提取两种成长、已计入支出的换货费和当前店次数。"""
        return Carry(growth.stacks(state),growth.stacks(state,growth.FULL),self.fees,self.rolls,
                     bonus_rules.snapshot(state))

    def _change(self,ctx,page,frame,state,before):
        """无合适商品时检查本页是否值得更换。每个点击前完整核验两帧，发出后只查收据。"""
        predicted=shop_budget.FIRST_PRICE+self.rolls
        if not shop_budget.can_change(state,before.money,self.spent,self.rolls,predicted):
            return False
        ctx.check()
        self.read_issue="更换前可见货位不足"
        inventory=_inventory(page,frame,before)
        if inventory is None:
            return None
        self.read_issue="更换票据或标价"
        issues=[]
        price=change_price(page,frame,before.money,issues=issues)
        if price is None:
            self.read_issue=issues[-1] if issues else self.read_issue
            return None
        if not shop_budget.can_change(state,before.money,self.spent,self.rolls,price):
            ctx.log("换货价签或票据未核实，本店不更换")
            return False
        ctx.check()
        second=next(vision.samples(ctx,attempts=1))
        if second is None:
            return None
        labels=vision.scan(second)
        # 新读到的可用商品若与已知策略匹配，回主循环重新选购。未知格不否决更换，
        # 同一张图上消失的部分商品也不能让首帧已经通过的读数失效。
        self.read_issue="更换前钱包、货架或标价变化"
        latest_shelf=read(labels,second)
        if (not latest_shelf or latest_shelf.capacity!=before.capacity or (latest_shelf.money,latest_shelf.count)!=(before.money,before.count)
                or change_price(labels,second,before.money,issues=issues)!=price):
            if issues:
                self.read_issue="复读"+issues[-1]
            return None
        if shop_budget.choose(state,latest_shelf.stock,before.money,self.spent,self.picks,self.rolls):
            # 新出现的可用商品应优先按现货购买，不按旧帧刷新。
            return None
        button=vision.Label("更换",749,968)
        try:
            latest=vision.unchanged(ctx,second,button)
        except vision.FrameChanged:
            return None
        # 仅比较钱夹和更换价格，不比较左右的动画或整行按钮颜色。
        old=_pictures(second)
        if (sum(value>18 for value in _differences(old,_pictures(latest)))>=2
                or not vision.same_feature(second,latest,(300,46,394,84),.50)
                or not vision.same_feature(second,latest,(579,945,653,988),.50)):
            ctx.log("换货前货架或价签变化，已保留线索")
            return False
        # 先使上一屏的续接记录失效。断线发生在回执之前失去的只是换货资格，绝不重放旧请求。
        book=vars(ctx).get("vine_book")
        prior=book.last if book is not None else None
        if book is not None and not book.hold_change():
            self.blocked=True
            return False
        if not self._issue(ctx,button,book,prior,(before,None,price,old)):
            return None if self.recheck_store else False
        self.spent+=price
        self.fees+=price
        self.pending=Changing(before.money,before.count,price,old)
        ctx.log(f"桌边更换第 {self.rolls+1} 次 · 标价 {price} 则 · 等待线索和新货架")
        self.verify_pending(ctx,state)
        return True

    @staticmethod
    def _next_hand(state):
        """返回这家店对应的下一轮编号。只处理本局普通回合，没有可靠轮次就返回空。"""
        turn=state.get("round","")
        if isinstance(turn,str) and re.fullmatch(r"[1-9][0-9]?/[1-9][0-9]?",turn):
            now,total=map(int,turn.split("/"))
            if now<total<=24:
                return f"{now+1}/{total}"
        return None

    def _accept_change(self,ctx,state,bill,money,*,hand=False):
        """登记确实发生的换货。原店更新本店次数，回到牌桌的延迟核对不能把次数带进下一家。"""
        self.delayed_change=None
        self.blocked=False
        bonus_rules.advance(state,(bonus_rules.SHOP,))
        if not hand:
            self.rolls+=1
            self.picks=0
            self.shown=False
            if not state.get("prior_slots") and (book:=vars(ctx).get("vine_book")) is not None:
                book.remember(self._carry(state).record((money,(),tuple(self.bought))))
        reason=" · 下一手补核" if hand else ""
        ctx.log(f"已核实换货 · 线索 {bill.balance} → {money} · 本局累计 {self.spent}/{CAP} 则{reason}")

    def _receive_change(self,ctx,state,bill):
        """优先看余额与新价格，次选连续同额和货位变化。动画缺字交给下一手核对，不重放请求。"""
        previous=None
        # 四秒内仍没读清就转到下一手。每次等待均可响应 F9，读取价格不会产生新输入。
        end=time.monotonic()+4.
        for _ in range(10):
            ctx.check()
            if time.monotonic()>=end:
                break
            ctx.wait(.13)
            frame=next(vision.samples(ctx,attempts=1))
            if frame is None:
                previous=None
                continue
            labels=vision.scan(frame)
            current=receipt_frame(ctx,labels,frame)
            if (current is None or current.money!=bill.balance-bill.fee or current.count!=bill.count
                    or current.capacity!=state.get("capacity",current.capacity)):
                previous=None
                continue
            # 每次实付后标价加一。标题、持有数、余额和新价全都吻合，直接采用原格新交易。
            # 若新价暂时漏读，连续两帧足额扣款且至少一格改变也可确认，货架会在下次决策重读。
            new_price=change_price(labels,frame,current.money,receipt=True)
            changed=any(d>18 for d in _differences(bill.pictures,_pictures(frame)))
            if new_price==bill.fee+1 or (previous==current and changed and new_price is None):
                self._accept_change(ctx,state,bill,current.money)
                return
            previous=current
        if turn:=self._next_hand(state):
            self.delayed_change=(turn,bill)
            ctx.log("原店回执未读清，下一手核对换货费，不再次刷新")
        else:
            ctx.log("没有可靠的下一回合，保留现有构筑，不再换货")

    def verify_pending(self,ctx,state):
        """复核一次已经发出的购买。中途失焦保持待核对，正常返回后即使未收货也不再补点。"""
        if isinstance(self.pending,Changing):
            self._receive_change(ctx,state,self.pending)
            self.pending=None
        elif self.pending is not None:
            self._receive(ctx,state,*self.pending)
            self.pending=None

    def _credit(self,ctx,state,before,item,*,via_hand=False,capacity_only=False):
        """把已读到的单件商品计入估分。费用在原点击时已经扣过，此处不再扣款。"""
        build.apply(state,item)
        self.bought.append(item)
        self.blocked=False
        self.delivery=None
        # 扩容与持有栏可以确认道具，但余额缺字时不能把算术推测写成实读扣款。
        if capacity_only:
            ctx.log(f"已核对 {item.name} · 手牌增加且知情者增加，价格 {item.price} 则，牌桌余额未读清")
            return
        suffix=" · 下一手补核" if via_hand else ""
        ctx.log(f"已核对 {item.name}，本局秘密线索 {before.money} → {before.money-item.price}{suffix}")

    def confirm_hand(self,ctx,state,page,frame,turn,cards):
        """用紧接原店的牌桌回合、持有数和实际余额核对旧请求。过了这一轮不再追认。"""
        if self.delayed_change:
            expected,bill=self.delayed_change
            # 只有实读下一手的余额和原知情者数相符才算换货到账，不反推局内收入。
            if turn[0]!=expected:
                self.delayed_change=None
                ctx.log("已过补核回合，不重发换货")
                return
            holder=hand_holder(page,bill.count)
            money=hand_money(page,frame)
            if (holder and holder.text==f"知情者{bill.count}/{state.get('capacity')}"
                    and money==bill.balance-bill.fee):
                self._accept_change(ctx,state,bill,money,hand=True)
            return
        if not self.delivery:
            return
        before,item,expected=self.delivery
        if turn[0]!=expected:
            self.delivery=None
            ctx.log("已过补核回合，保留当前牌面，不重发购买")
            return
        count=before.count+int(item.is_knower)
        holder=hand_holder(page,count)
        if not holder or holder.text!=f"知情者{count}/{before.capacity}":
            return
        # 实机阿芙首店从 0/6 变成 1/6，特权使随后八张手牌变成九张。
        # 单位数余额若仍难识别，只有特权能用新增手牌和新增知情者这两处独立变化补证。
        wallet=hand_money(page,frame)
        larger=(item.name=="特权" and "hand_width" in state and len(cards)==state["hand_width"]+1 and turn[1]==0)
        if wallet!=before.money-item.price and not (wallet is None and larger):
            return
        self._credit(ctx,state,before,item,via_hand=True,capacity_only=wallet is None)

    def _receive(self,ctx,state,before,item):
        """原店核对余额、持有数和货位。漏字时转至下一手，只读补核，全程不重发。"""
        previous=None
        issue="商店或余额"
        # 实机已见九张手牌但一位数余额漏读。店中最多等四秒，随后仍有下一手能补核。
        end=time.monotonic()+4.
        for _ in range(10):
            ctx.check()
            if time.monotonic()>=end:
                break
            ctx.wait(.13)
            frame=next(vision.samples(ctx,attempts=1))
            if frame is None:
                previous=None
                continue
            page=vision.scan(frame)
            current=receipt_frame(ctx,page,frame)
            if current is None:
                previous=None
                continue
            if (current.capacity!=before.capacity or current.money!=before.money-item.price
                    or current.count!=before.count+int(item.is_knower)):
                issue="金额差或知情者数"
                previous=None
                continue
            # 知情者价格和数量同时准确变化时，即使“暂无道具”在闪也可用第二帧确认。
            # 汽水不增加槽位，必须另看原格清空。所有购买都已经在请求前核过名称和单价。
            if _empty_slot(page,frame,item.slot) or item.is_knower and current==previous:
                self._credit(ctx,state,before,item)
                return
            previous=current
            issue="原货格"
        if turn:=self._next_hand(state):
            self.delivery=(before,item,turn)
            ctx.log(f"本店{issue}未读清，到下一手核对{item.name}，不重复购买")
            return
        ctx.log("缺少可核实的下一回合，保留原有构筑，不重复购买")


def _same_regions(before,after,dx,dy):
    """比较余额、商品名称、票据和价签三块图像，扫光或变更过大时不点击。"""
    # 与按钮复核采用一致的平均 14 级容差，整个检查只读图，不修正点击位置。
    areas=(np.s_[46:84,300:389],np.s_[286+dy:334+dy,590+dx:716+dx],
           np.s_[460+dy:494+dy,799+dx:848+dx])
    return all(cv2.absdiff(before[area],after[area]).mean()<=14 for area in areas)
